"""辨認工作讀前幾頁（Story 6.3、ADR-0013「保存的 PDF」第 9 點、FR-49、ADR-0078）對真的 PostgreSQL、
假的物件儲存與真的讀 PDF 子行程：

- 讀好了：存 DOI、標題、頁數，狀態留在 `identifying`；沒勾聲明的立刻刪暫存檔、記刪除時間。沒有
  DOI、沒有標題的也照存。日誌不帶檔名與標題。
- 讀不了（損壞、記憶體炸彈、真的逾時）：`failed`、暫存檔不刪、日誌記原因；下一份照常讀。
- 沒勾聲明、讀完刪暫存失敗：工作丟例外（工作層重試）；重試不重讀、補刪、補記刪除時間。
- 勾了聲明讀不了：配額剛好放得下 → `failed`；多一個位元組 → `over_quota`、保存的那一份刪掉；兩份
  同時讀不了而只放得下一份 → 剛好一份 `failed`。沒勾聲明的不看配額。保存的那一份不見了 → `failed`。
- 補搬：來源不在、還沒搬好 → `expired`，保存的位置之前複製好的那一份放掉；複製時另一邊已經搬好 →
  照常讀；複製時項目已經放掉 → 不動。
- `store_declared_upload` 由別的成員呼叫 → `GONE`、物件儲存一個動作都沒有。
- 讀檔期間項目被放掉：讀好、讀不了都安靜結束、不寫。
- 重跑不重讀；沒勾聲明而暫存檔不見了 → `expired`；物件儲存的其他錯誤往上丟、狀態不動。
- 真的 worker：寫入時資料庫出錯，日誌不帶上傳者 ID、檔名、DOI、標題；工作照樣重試、狀態不動。

PDF 都是執行時組出來的。
"""

import asyncio
import contextlib
import logging
import threading
import time
import uuid
from collections.abc import Callable, MutableMapping
from pathlib import Path
from typing import Any

import procrastinate
import psycopg
import pytest
from structlog.testing import capture_logs

from radar.adapters import pdf as pdf_reader
from radar.adapters.fake import FakeObjectStore
from radar.adapters.jobs import create_job_app, defer_job, is_final_attempt, register_job
from radar.domain.jobs import IDENTIFY_UPLOAD
from radar.domain.settings import Settings
from radar.domain.uploads import MIB, PdfHead, PdfReadError, PdfReadFailure, UploadStatus
from radar.domain.viewer import MemberViewer, SystemViewer
from radar.entrypoints.bootstrap import build_worker
from radar.entrypoints.worker import tasks as worker_tasks
from radar.entrypoints.worker.main import worker_options
from radar.ports import ObjectStore
from radar.repo.db import Database
from radar.repo.uploads import create_upload_batch, create_upload_item, update_upload_item_stored
from radar.services import uploads as upload_service
from radar.services.uploads import (
    IdentifySetup,
    StoreOutcome,
    UploadTmpNotDiscardedError,
    change_upload_item_status,
    identify_upload,
    store_declared_upload,
)
from tests.database import TestDatabase, migrate
from tests.integration.upload_support import (
    CONFIG,
    PREFIX,
    Chunks,
    Enqueued,
    batch,
    counted_item,
    item_row,
    new_member,
    receive,
    setup_for,
    stored_key,
    tmp_key,
)
from tests.pdf_samples import SLOW_PAGES, broken_pdf, make_pdf, memory_bomb_pdf, slow_pdf

ROOT = Path(__file__).resolve().parents[2]
TITLE = "Platform Governance And Complementor Behavior"
GOOD = make_pdf([f"{TITLE}\nhttps://doi.org/10.1287/ISRE.2025.0042", "two"])
EXPECTED = PdfHead(doi="10.1287/isre.2025.0042", title=TITLE, page_count=2)
FILENAME = "canary-filename-7f3a.pdf"


@pytest.fixture
def db(fresh_database: TestDatabase) -> TestDatabase:
    migrate(fresh_database)
    return fresh_database


@pytest.fixture
def database(db: TestDatabase) -> Database:
    return Database(db.app_url, connect_timeout=5, pool_size=4)


@pytest.fixture
def alice(db: TestDatabase) -> MemberViewer:
    return new_member(db, "測試甲")


@pytest.fixture
def work_dir(tmp_path: Path) -> Path:
    return tmp_path / "work"


# 測試的時間上限不依賴機器速度：讀得完的給足（比正式的 30 秒寬，慢的 CI 也來得及），逾時的那一條給
# 遠小於樣本要的時間（`slow_pdf` 二十頁在開發機要二十幾秒，時限 1 秒）。
ENOUGH_SECONDS = 120.0
TOO_SHORT_SECONDS = 1.0


def _real(
    store: ObjectStore,
    work_dir: Path,
    *,
    timeout_seconds: float = ENOUGH_SECONDS,
    max_pages: int = CONFIG.read_pages,
) -> IdentifySetup:
    reader = pdf_reader.SubprocessPdfHeadReader(
        max_pages=max_pages,
        memory_limit_bytes=CONFIG.reader_memory_bytes,
        timeout_seconds=timeout_seconds,
        max_file_bytes=CONFIG.max_file_bytes,
        work_dir=work_dir,
    )
    return IdentifySetup(
        config=CONFIG, object_store=store, read_head=reader.read_head, prefix=PREFIX
    )


def _with_reader(store: ObjectStore, read: Callable[[ObjectStore, str], PdfHead]) -> IdentifySetup:
    return IdentifySetup(config=CONFIG, object_store=store, read_head=read, prefix=PREFIX)


def _upload(
    database: Database,
    store: FakeObjectStore,
    alice: MemberViewer,
    data: bytes,
    *,
    declared: bool,
    name: str = "paper.pdf",
) -> uuid.UUID:
    made = batch(database, alice, declared=declared)
    return receive(
        database, setup_for(store, Enqueued()), alice, made.id, Chunks(data), name=name
    ).id


def _identify(database: Database, setup: IdentifySetup, item: uuid.UUID) -> None:
    identify_upload(SystemViewer(), database, setup, item)


def _failing(store: ObjectStore) -> IdentifySetup:
    def read(_store: ObjectStore, _key: str) -> PdfHead:
        raise PdfReadError(PdfReadFailure.TIME_LIMIT)

    return _with_reader(store, read)


def _reading_logs(logs: list[MutableMapping[str, Any]]) -> list[MutableMapping[str, Any]]:
    return [entry for entry in logs if entry["event"] == "辨認：讀不了"]


# --- 讀好了 ----------------------------------------------------------------------------------


def test_undeclared_success_deletes_tmp_right_away(
    db: TestDatabase, database: Database, alice: MemberViewer, work_dir: Path
) -> None:
    store = FakeObjectStore()
    with capture_logs() as logs:
        item = _upload(database, store, alice, GOOD, declared=False, name=FILENAME)
        _identify(database, _real(store, work_dir), item)

    row = item_row(db, item)
    assert row["status"] == "identifying"
    assert (row["doi"], row["title"], row["page_count"]) == (
        EXPECTED.doi,
        EXPECTED.title,
        EXPECTED.page_count,
    )
    assert (row["size_bytes"], row["stored_at"], row["released_at"]) == (len(GOOD), None, None)
    assert row["tmp_deleted_at"] is not None
    assert store.objects == {}
    assert store.discards == [tmp_key(item)]
    assert store.copies == []
    assert list(work_dir.iterdir()) == []  # 本機暫存檔刪掉了
    # 日誌不帶檔名與標題（使用者的資料）。
    text = repr(logs)
    assert FILENAME not in text
    assert TITLE not in text


def test_declared_success_reads_the_stored_copy(
    db: TestDatabase, database: Database, alice: MemberViewer, work_dir: Path
) -> None:
    store = FakeObjectStore()
    item = _upload(database, store, alice, GOOD, declared=True)

    _identify(database, _real(store, work_dir), item)

    row = item_row(db, item)
    assert (row["status"], row["page_count"], row["doi"], row["title"]) == (
        "identifying",
        2,
        EXPECTED.doi,
        EXPECTED.title,
    )
    assert row["stored_at"] is not None
    assert row["tmp_deleted_at"] is None  # 勾了聲明的暫存檔由搬的那一步刪
    assert store.objects == {stored_key(alice, item): GOOD}


def test_pdf_without_doi_or_title_is_still_read(
    db: TestDatabase, database: Database, alice: MemberViewer, work_dir: Path
) -> None:
    store = FakeObjectStore()
    item = _upload(database, store, alice, make_pdf([""]), declared=False)
    _identify(database, _real(store, work_dir), item)
    row = item_row(db, item)
    assert (row["status"], row["doi"], row["title"], row["page_count"]) == (
        "identifying",
        None,
        None,
        1,
    )
    assert row["tmp_deleted_at"] is not None


# --- 讀不了 ----------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("bad", "reason"),
    [(broken_pdf, "unreadable"), (memory_bomb_pdf, "memory_limit")],
    ids=["broken", "memory-bomb"],
)
def test_unreadable_fails_keeps_tmp_and_next_is_fine(
    db: TestDatabase,
    database: Database,
    alice: MemberViewer,
    work_dir: Path,
    bad: Callable[[], bytes],
    reason: str,
) -> None:
    store = FakeObjectStore()
    failed = _upload(database, store, alice, bad(), declared=False)
    good = _upload(database, store, alice, GOOD, declared=False)
    setup = _real(store, work_dir)

    with capture_logs() as logs:
        _identify(database, setup, failed)
    _identify(database, setup, good)

    failed_row = item_row(db, failed)
    assert (failed_row["status"], failed_row["page_count"], failed_row["tmp_deleted_at"]) == (
        "failed",
        None,
        None,
    )
    assert tmp_key(failed) in store.objects
    assert [(entry["reason"], entry["status"]) for entry in _reading_logs(logs)] == [
        (reason, "failed")
    ]
    assert item_row(db, good)["page_count"] == 2


def test_real_timeout_fails_with_time_limit(
    db: TestDatabase, database: Database, alice: MemberViewer, work_dir: Path
) -> None:
    store = FakeObjectStore()
    item = _upload(database, store, alice, slow_pdf(), declared=False)
    with capture_logs() as logs:
        _identify(
            database,
            _real(store, work_dir, timeout_seconds=TOO_SHORT_SECONDS, max_pages=SLOW_PAGES),
            item,
        )
    assert item_row(db, item)["status"] == "failed"
    assert [entry["reason"] for entry in _reading_logs(logs)] == ["time_limit"]
    assert tmp_key(item) in store.objects
    assert list(work_dir.iterdir()) == []


@pytest.mark.parametrize("reason", [PdfReadFailure.OUTPUT_INVALID, PdfReadFailure.TIME_LIMIT])
def test_reader_failures_fail_and_keep_tmp(
    db: TestDatabase, database: Database, alice: MemberViewer, reason: PdfReadFailure
) -> None:
    store = FakeObjectStore()
    item = _upload(database, store, alice, GOOD, declared=False)

    def read(_store: ObjectStore, _key: str) -> PdfHead:
        raise PdfReadError(reason)

    with capture_logs() as logs:
        _identify(database, _with_reader(store, read), item)
    assert item_row(db, item)["status"] == "failed"
    assert tmp_key(item) in store.objects
    assert [entry["reason"] for entry in _reading_logs(logs)] == [reason.value]


def test_declared_stored_copy_missing_is_failed(
    db: TestDatabase, database: Database, alice: MemberViewer, work_dir: Path
) -> None:
    store = FakeObjectStore()
    item = _upload(database, store, alice, GOOD, declared=True)
    del store.objects[stored_key(alice, item)]
    _identify(database, _real(store, work_dir), item)
    assert item_row(db, item)["status"] == "failed"


def test_other_store_errors_propagate_and_leave_the_item(
    db: TestDatabase, database: Database, alice: MemberViewer
) -> None:
    store = FakeObjectStore()
    item = _upload(database, store, alice, GOOD, declared=False)

    def read(_store: ObjectStore, _key: str) -> PdfHead:
        raise OSError("storage down")

    with pytest.raises(OSError, match="storage down"):
        _identify(database, _with_reader(store, read), item)
    row = item_row(db, item)
    assert (row["status"], row["page_count"], row["tmp_deleted_at"]) == ("identifying", None, None)
    assert tmp_key(item) in store.objects


# --- 沒勾聲明、刪暫存失敗（H4） ------------------------------------------------------------------


class _DiscardFailsOnce(FakeObjectStore):
    """第一次刪暫存檔失敗（物件儲存暫時出錯），之後恢復。"""

    failures = 1

    def discard_tmp(self, key: str) -> None:
        if self.failures:
            self.failures -= 1
            raise OSError("storage down")
        super().discard_tmp(key)


def test_undeclared_discard_failure_raises_and_retry_finishes(
    db: TestDatabase, database: Database, alice: MemberViewer
) -> None:
    store = _DiscardFailsOnce()
    item = _upload(database, store, alice, GOOD, declared=False)
    calls: list[str] = []

    def read(_store: ObjectStore, key: str) -> PdfHead:
        calls.append(key)
        return EXPECTED

    setup = _with_reader(store, read)
    with pytest.raises(UploadTmpNotDiscardedError):
        _identify(database, setup, item)
    row = item_row(db, item)
    assert (row["page_count"], row["tmp_deleted_at"]) == (2, None)
    assert tmp_key(item) in store.objects

    _identify(database, setup, item)  # 工作層的重試

    row = item_row(db, item)
    assert row["tmp_deleted_at"] is not None
    assert store.objects == {}
    assert calls == [tmp_key(item)]  # 重試不重讀


# --- 配額（勾了聲明讀不了） ---------------------------------------------------------------------


@pytest.mark.parametrize(("extra", "status"), [(0, "failed"), (1, "over_quota")])
def test_declared_failure_quota_boundary(
    db: TestDatabase, database: Database, alice: MemberViewer, extra: int, status: str
) -> None:
    store = FakeObjectStore()
    item = _upload(database, store, alice, GOOD, declared=True)
    # 收下之後別的項目把配額用到「加上這一份剛好滿」（再多 `extra` 個位元組）。
    counted_item(database, alice, size_bytes=CONFIG.quota_bytes - len(GOOD) + extra)

    _identify(database, _failing(store), item)

    assert item_row(db, item)["status"] == status
    if status == "over_quota":
        assert store.objects == {}
        assert store.deletes == [stored_key(alice, item)]
    else:
        assert store.objects == {stored_key(alice, item): GOOD}
        assert store.deletes == []


def test_undeclared_failure_ignores_quota(
    db: TestDatabase, database: Database, alice: MemberViewer
) -> None:
    store = FakeObjectStore()
    item = _upload(database, store, alice, GOOD, declared=False)
    counted_item(database, alice, mib=CONFIG.quota_bytes // MIB)
    _identify(database, _failing(store), item)
    assert item_row(db, item)["status"] == "failed"
    assert store.deletes == []


def _stored_waiting_item(
    database: Database, store: FakeObjectStore, owner: MemberViewer, *, mib: int
) -> uuid.UUID:
    """勾了聲明、已經搬好、停在 `identifying` 的項目（大小只有紀錄；保存的那一份是小檔）。"""
    with database.transaction() as connection:
        made = create_upload_batch(
            connection, owner_id=owner.member_id, declared=True, share_out_of_scope=False
        )
        item = create_upload_item(
            connection,
            item_id=uuid.uuid7(),
            batch_id=made.id,
            owner_id=owner.member_id,
            sha256="d" * 64,
            size_bytes=mib * MIB,
            original_filename="同時.pdf",
        ).id
        assert update_upload_item_stored(connection, item)
    assert change_upload_item_status(SystemViewer(), database, item, UploadStatus.IDENTIFYING)
    store.objects[stored_key(owner, item)] = GOOD
    return item


def test_two_failures_at_once_only_one_fits(
    db: TestDatabase, database: Database, alice: MemberViewer
) -> None:
    store = FakeObjectStore()
    counted_item(database, alice, mib=1460)
    first = _stored_waiting_item(database, store, alice, mib=30)
    second = _stored_waiting_item(database, store, alice, mib=30)
    both_reading = threading.Barrier(2, timeout=30)

    def read(_store: ObjectStore, _key: str) -> PdfHead:
        both_reading.wait()
        raise PdfReadError(PdfReadFailure.UNREADABLE)

    setup = _with_reader(store, read)
    errors: list[BaseException] = []

    def run(item: uuid.UUID) -> None:
        try:
            _identify(database, setup, item)
        except BaseException as exc:
            errors.append(exc)

    threads = [threading.Thread(target=run, args=(item,)) for item in (first, second)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=60)
    assert not any(thread.is_alive() for thread in threads)
    assert errors == []
    statuses = sorted(item_row(db, item)["status"] for item in (first, second))
    assert statuses == ["failed", "over_quota"]


# --- 補搬 -----------------------------------------------------------------------------------


class _NoCopyOnReceive(FakeObjectStore):
    """收檔時搬不動（物件儲存暫時不通）；之後恢復。`on_copy` 給了就在複製之前呼叫一次。"""

    broken = True
    on_copy: Callable[[], None] | None = None

    def copy(self, source: str, target: str) -> None:
        if self.broken:
            raise OSError("storage down")
        if self.on_copy is not None:
            hook, self.on_copy = self.on_copy, None
            hook()
        super().copy(source, target)


def test_catch_up_store_then_read(
    db: TestDatabase, database: Database, alice: MemberViewer, work_dir: Path
) -> None:
    store = _NoCopyOnReceive()
    item = _upload(database, store, alice, GOOD, declared=True)
    assert item_row(db, item)["stored_at"] is None
    store.broken = False

    _identify(database, _real(store, work_dir), item)

    row = item_row(db, item)
    assert row["stored_at"] is not None
    assert row["page_count"] == 2
    assert store.objects == {stored_key(alice, item): GOOD}


def test_catch_up_with_missing_source_expires_and_releases_an_earlier_copy(
    db: TestDatabase, database: Database, alice: MemberViewer, work_dir: Path
) -> None:
    store = _NoCopyOnReceive()
    item = _upload(database, store, alice, GOOD, declared=True)
    # 之前複製好、還沒記 `stored_at` 就當掉；暫存檔之後被清掉。
    store.objects = {stored_key(alice, item): GOOD}
    store.broken = False

    _identify(database, _real(store, work_dir), item)

    row = item_row(db, item)
    assert (row["status"], row["stored_at"]) == ("expired", None)
    assert row["released_at"] is not None
    assert store.objects == {}
    assert store.deletes == [stored_key(alice, item)]


def test_catch_up_finds_it_stored_by_the_other_side(
    db: TestDatabase, database: Database, alice: MemberViewer, work_dir: Path
) -> None:
    store = _NoCopyOnReceive()
    item = _upload(database, store, alice, GOOD, declared=True)
    store.broken = False

    def other_side_stored() -> None:
        # 另一邊（收檔的請求）剛好搬好、刪了暫存檔：這邊複製時來源已經不在。
        store.objects[stored_key(alice, item)] = store.objects.pop(tmp_key(item))
        with database.transaction() as connection:
            assert update_upload_item_stored(connection, item)

    store.on_copy = other_side_stored
    _identify(database, _real(store, work_dir), item)

    row = item_row(db, item)
    assert (row["status"], row["page_count"]) == ("identifying", 2)
    assert store.objects == {stored_key(alice, item): GOOD}


def test_catch_up_finds_it_released(
    db: TestDatabase, database: Database, alice: MemberViewer, work_dir: Path
) -> None:
    store = _NoCopyOnReceive()
    item = _upload(database, store, alice, GOOD, declared=True)
    store.broken = False
    reads: list[str] = []

    def released_meanwhile() -> None:
        assert change_upload_item_status(SystemViewer(), database, item, UploadStatus.EXPIRED)
        del store.objects[tmp_key(item)]

    store.on_copy = released_meanwhile

    def read(_store: ObjectStore, key: str) -> PdfHead:
        reads.append(key)
        return EXPECTED

    _identify(database, _with_reader(store, read), item)

    row = item_row(db, item)
    assert (row["status"], row["page_count"]) == ("expired", None)
    assert reads == []
    assert store.deletes == []


def test_another_member_cannot_store_someone_elses_item(
    db: TestDatabase, database: Database, alice: MemberViewer
) -> None:
    store = _NoCopyOnReceive()
    item = _upload(database, store, alice, GOOD, declared=True)
    store.broken = False
    bob = new_member(db, "測試乙")
    before = dict(store.objects)

    outcome = store_declared_upload(bob, database, store, prefix=PREFIX, item_id=item)

    assert outcome is StoreOutcome.GONE
    assert (store.copies, store.deletes, store.discards) == ([], [], [])
    assert store.objects == before
    assert item_row(db, item)["stored_at"] is None


# --- 讀檔期間被改掉、重跑、不在 -----------------------------------------------------------------


@pytest.mark.parametrize("readable", [True, False], ids=["read", "unreadable"])
def test_item_released_while_reading_is_left_quietly(
    db: TestDatabase, database: Database, alice: MemberViewer, readable: bool
) -> None:
    store = FakeObjectStore()
    item = _upload(database, store, alice, GOOD, declared=False)

    def read(_store: ObjectStore, _key: str) -> PdfHead:
        assert change_upload_item_status(SystemViewer(), database, item, UploadStatus.EXPIRED)
        if not readable:
            raise PdfReadError(PdfReadFailure.UNREADABLE)
        return EXPECTED

    _identify(database, _with_reader(store, read), item)

    row = item_row(db, item)
    assert (row["status"], row["page_count"], row["doi"]) == ("expired", None, None)
    assert store.discards == []  # 放掉的暫存檔由 6.6 的清理收拾


def test_rerun_does_not_read_again(
    db: TestDatabase, database: Database, alice: MemberViewer
) -> None:
    store = FakeObjectStore()
    item = _upload(database, store, alice, GOOD, declared=True)
    calls: list[str] = []

    def read(_store: ObjectStore, key: str) -> PdfHead:
        calls.append(key)
        return EXPECTED

    setup = _with_reader(store, read)
    _identify(database, setup, item)
    _identify(database, setup, item)
    assert calls == [stored_key(alice, item)]


def test_undeclared_tmp_gone_before_reading_expires(
    db: TestDatabase, database: Database, alice: MemberViewer, work_dir: Path
) -> None:
    store = FakeObjectStore()
    item = _upload(database, store, alice, GOOD, declared=False)
    store.objects.clear()

    _identify(database, _real(store, work_dir), item)

    assert item_row(db, item)["status"] == "expired"


def test_items_not_waiting_are_left_alone(
    db: TestDatabase, database: Database, alice: MemberViewer, work_dir: Path
) -> None:
    store = FakeObjectStore()
    item = counted_item(database, alice, mib=1, status=UploadStatus.FAILED)
    _identify(database, _real(store, work_dir), item)
    _identify(database, _real(store, work_dir), uuid.uuid7())
    assert item_row(db, item)["status"] == "failed"
    assert (store.copies, store.deletes, store.discards) == ([], [], [])


# --- 真的 worker：工作失敗的日誌不帶使用者的資料 ---------------------------------------------


def _identify_job(db: TestDatabase) -> tuple[str, int] | None:
    with psycopg.connect(db.admin_url, autocommit=True) as connection:
        rows = connection.execute(
            "SELECT status::text, attempts FROM procrastinate_jobs WHERE task_name = %s",
            (IDENTIFY_UPLOAD.name,),
        ).fetchall()
    if not rows:
        return None
    ((status, attempts),) = rows
    return str(status), int(attempts)


def test_through_the_real_worker_a_database_error_is_retried_without_the_row_in_the_logs(
    db: TestDatabase,
    database: Database,
    alice: MemberViewer,
    work_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    # worker 登記的那一個工作函式（`register_tasks` 組的；物件儲存換成假的、讀 PDF 的子行程照正式的
    # 上限，只把本機暫存放到這個測試的資料夾）交給真的 Procrastinate worker 跑：讀好之後寫進資料庫
    # 那一步每次都丟真的 PostgreSQL 例外——check 約束擋下，DETAIL 是 `Failing row contains (…)`，
    # 帶上傳者 ID、原始檔名、讀出的 DOI 與標題。Procrastinate 記失敗時把例外（含 traceback 與串著
    # 的原例外）和工作參數（上傳項目 ID）印在同一行：工作層換成只帶錯誤類別的例外，所以
    # Procrastinate（標準 logging）與 structlog 的日誌裡都沒有這些；工作照樣重試，最後項目照舊留在
    # `identifying`、沒寫入、暫存檔還在（由 sweep 補排）。
    store = FakeObjectStore()
    item = _upload(database, store, alice, GOOD, declared=False, name=FILENAME)
    monkeypatch.setenv("RADAR_CONFIG_DIR", str(ROOT / "config"))
    monkeypatch.setattr(worker_tasks, "LazyObjectStore", lambda _settings: lambda: store)
    monkeypatch.setattr(
        worker_tasks, "build_pdf_head_reader", lambda _config: _real(store, work_dir).read_head
    )
    settings = Settings.model_validate({"database_url": db.app_url, "object_store_prefix": PREFIX})
    parts = build_worker(settings, queue_pool_size=1, app_pool_size=1, heartbeat_urls={})
    worker_tasks.register_tasks(parts.job_app.app, parts, settings)
    task = parts.job_app.app.tasks[IDENTIFY_UPLOAD.name]
    # 換掉的只有重試的次數與等待（重試 2 次、等 1 秒，只為了測試快）；正式的登記照設定。
    defaults = Settings.model_validate({"database_url": db.app_url})
    strategy = task.retry_strategy
    assert isinstance(strategy, procrastinate.RetryStrategy)
    assert (strategy.max_attempts, strategy.linear_wait) == (
        defaults.job_max_retries,
        defaults.job_retry_wait,
    )
    inner: Callable[..., None] = task.func.__wrapped__  # type: ignore[attr-defined]
    assert EXPECTED.doi is not None
    secrets = (FILENAME, EXPECTED.doi, TITLE, str(alice.member_id))
    raised: list[str] = []
    seen: list[tuple[bool, str | None, str]] = []

    def broken(*_args: Any, doi: str | None, title: str | None, **_kwargs: Any) -> bool:
        # 真的 check 約束擋下一列（暫存表，只活在這條連線）：DETAIL 是 PostgreSQL 自己組的整列。
        try:
            with psycopg.connect(db.admin_url, autocommit=True) as connection:
                connection.execute(
                    "CREATE TEMP TABLE upload_item_probe (owner_id uuid, original_filename text,"
                    " doi text, title text, CONSTRAINT probe_rejects CHECK (false))"
                )
                connection.execute(
                    "INSERT INTO upload_item_probe VALUES (%s, %s, %s, %s)",
                    (alice.member_id, FILENAME, doi, title),
                )
        except psycopg.Error as exc:
            raised.append(str(exc))
            raise
        raise AssertionError("沒有丟出資料庫例外")

    monkeypatch.setattr(upload_service, "update_upload_item_reading", broken)

    def identify_upload_job(upload_item_id: uuid.UUID) -> None:
        final = is_final_attempt()
        error: str | None = None
        try:
            inner(upload_item_id=upload_item_id)
        except BaseException as exc:
            error = type(exc).__name__
            raise
        finally:
            seen.append((final, error, item_row(db, upload_item_id)["status"]))

    job_app = create_job_app(db.app_url, max_connections=2, connect_timeout=5)
    register_job(job_app.app, IDENTIFY_UPLOAD, identify_upload_job, max_retries=2, retry_wait=1)
    with job_app.opened() as app:
        assert defer_job(app, IDENTIFY_UPLOAD, {"upload_item_id": item}) is True
    worker_settings = Settings.model_validate({"database_url": db.app_url, "worker_concurrency": 1})
    # 重試排在 1～2 秒之後；worker 預設每 5 秒才再找一次到期的工作，改成 0.1 秒只是讓測試快一點。
    options: dict[str, Any] = {**worker_options(worker_settings), "fetch_job_polling_interval": 0.1}
    caplog.set_level(logging.DEBUG)

    async def run_worker_until_done() -> None:
        async with job_app.opened_async() as app:
            worker = asyncio.create_task(app.run_worker_async(**options))
            deadline = time.monotonic() + 120
            # 工作一結束（succeeded／failed）就停：每一次執行在工作函式裡就記下了，比狀態先寫。
            while (_identify_job(db) or ("todo", 0))[0] not in ("succeeded", "failed"):
                assert time.monotonic() < deadline, (seen, _identify_job(db))
                assert not worker.done(), worker
                await asyncio.sleep(0.1)
            worker.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await worker

    with capture_logs() as logs:
        asyncio.run(run_worker_until_done())

    # 原本的例外訊息真的帶這幾樣（不然這條測試什麼都沒驗到）。
    assert len(raised) == 3
    for message in raised:
        assert "Failing row contains" in message
        for secret in secrets:
            assert secret in message, (secret, message)
    # 先看日誌：Procrastinate（標準 logging，含 traceback 與每一筆的附加欄位）、structlog 都沒有。
    text = "\n".join(
        [caplog.text, *(repr(record.__dict__) for record in caplog.records), repr(logs)]
    )
    assert "Failing row contains" not in text
    for secret in secrets:
        assert secret not in text, secret
    # Procrastinate 真的記了每一次失敗（例外與 traceback 在同一行、帶上傳項目 ID），只有錯誤類別。
    failed = [
        record
        for record in caplog.records
        if record.exc_info is not None and str(item) in record.getMessage()
    ]
    assert len(failed) == 3, [record.getMessage() for record in caplog.records]
    for record in failed:
        assert record.exc_info is not None
        error = record.exc_info[1]
        assert str(error) == "辨認上傳的 PDF 失敗（CheckViolation）"
        assert error is not None
        assert (error.__cause__, error.__context__) == (None, None)
    # 工作照樣重試（重試 2 次，共 3 次）；項目留在 `identifying`、沒寫入、暫存檔還在。
    assert seen == [(False, "UploadIdentifyJobError", "identifying")] * 2 + [
        (True, "UploadIdentifyJobError", "identifying")
    ]
    assert _identify_job(db) == ("failed", 3)
    row = item_row(db, item)
    assert (row["doi"], row["title"], row["page_count"], row["tmp_deleted_at"]) == (
        None,
        None,
        None,
        None,
    )
    assert tmp_key(item) in store.objects
