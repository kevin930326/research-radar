"""收檔（Story 6.2、ADR-0013「上傳」「傳到一半的檔案」「保存的 PDF」第 8 點、ADR-0078）對真的
PostgreSQL 與假的物件儲存：

- 沒勾聲明：內容在暫存區、寫一列 `received`、排入辨認；勾了聲明：搬到保存的位置、記 `stored_at`、
  刪暫存，**之後**才排入（排入的那一刻檢查）。
- 檢查沒過（太大、不是 PDF、斷線）：收到超過的那一刻就不再讀、不建列、暫存檔刪掉。
- 50 MB 進來時物件儲存每次拿到的一塊都不超過固定的大小。
- 別人的批次：和不存在一樣、一個位元組都不讀。檔名不進日誌。
- 份數上限；配額照 ADR-0013 的表（前四列，含三份同時送出、辨認暫停只收兩份）；沒勾聲明的不查配額；
  通用檢查（三份同時送出、辨認照常跑，用狀態函式與讀不了的辨認推進，6.4 之後用真的辨認再跑一次）。
- 收下之後每一步之間當掉（用 `BaseException` 模擬行程死掉）會留下什麼、sweep 與辨認工作怎麼收拾；
  搬好的那一刻項目已經被放掉時不記 `stored_at`、剛複製的放掉。

資料全是測試自己編的。
"""

import hashlib
import threading
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import replace
from datetime import timedelta
from io import Reader

import pytest
from sqlalchemy import Connection
from structlog.testing import capture_logs

from radar.adapters.fake import FakeObjectStore
from radar.domain.errors import ErrorCode
from radar.domain.jobs import IDENTIFY_UPLOAD
from radar.domain.sweep import SWEEP_REGISTRY, SweepEntry
from radar.domain.uploads import (
    MIB,
    InvalidUploadFilenameError,
    PdfHead,
    PdfReadError,
    PdfReadFailure,
    QuotaUsage,
    UploadStatus,
)
from radar.domain.viewer import MemberViewer, SystemViewer
from radar.entrypoints.logging_config import configure_logging
from radar.ports import ObjectStore
from radar.repo.db import Database
from radar.repo.uploads import count_upload_quota
from radar.services.sweep import sweep
from radar.services.uploads import (
    IdentifySetup,
    InvalidUploadBatchError,
    UploadBatchNotFoundError,
    UploadReceiveSetup,
    UploadRejectedError,
    change_upload_item_status,
    identify_upload,
    start_upload_batch,
)
from tests.database import TestDatabase, migrate
from tests.integration.upload_support import (
    CONFIG,
    PIECE,
    PREFIX,
    Chunks,
    Enqueued,
    app_sql,
    batch,
    counted_item,
    item_count,
    item_row,
    new_member,
    pdf_bytes,
    receive,
    setup_for,
    stored_key,
    tmp_key,
)

S = UploadStatus
SMALL = pdf_bytes(300 * 1024)


@pytest.fixture
def db(fresh_database: TestDatabase) -> TestDatabase:
    migrate(fresh_database)
    return fresh_database


@pytest.fixture
def database(db: TestDatabase) -> Database:
    return Database(db.app_url, connect_timeout=5, pool_size=6)


@pytest.fixture
def alice(db: TestDatabase) -> MemberViewer:
    return new_member(db, "測試甲")


@pytest.fixture
def bob(db: TestDatabase) -> MemberViewer:
    return new_member(db, "測試乙")


# --- 收下的順序 -----------------------------------------------------------------------------


def test_undeclared_upload_waits_in_tmp_and_is_enqueued(
    db: TestDatabase, database: Database, alice: MemberViewer
) -> None:
    store, enqueued = FakeObjectStore(), Enqueued()
    made = batch(database, alice, declared=False)

    item = receive(database, setup_for(store, enqueued), alice, made.id, Chunks(SMALL))

    assert item.status is S.RECEIVED
    assert item.size_bytes == len(SMALL)
    assert item.sha256 == hashlib.sha256(SMALL).hexdigest()
    assert item.original_filename == "paper.pdf"
    assert store.objects == {tmp_key(item.id): SMALL}
    assert store.copies == []
    assert enqueued.calls == [(IDENTIFY_UPLOAD.name, {"upload_item_id": item.id})]
    row = item_row(db, item.id)
    assert (row["status"], row["stored_at"], row["tmp_deleted_at"]) == ("received", None, None)


def test_declared_upload_is_stored_before_it_is_enqueued(
    db: TestDatabase, database: Database, alice: MemberViewer
) -> None:
    store = FakeObjectStore()

    def at_enqueue(item_id: uuid.UUID) -> None:
        # 排入的那一刻：已經搬好、記了 stored_at、暫存刪了（ADR-0013「傳到一半的檔案」第 4 點）。
        assert item_row(db, item_id)["stored_at"] is not None
        assert stored_key(alice, item_id) in store.objects
        assert tmp_key(item_id) not in store.objects

    enqueued = Enqueued(check=at_enqueue)
    made = batch(database, alice, declared=True)

    item = receive(database, setup_for(store, enqueued), alice, made.id, Chunks(SMALL))

    assert enqueued.items == [item.id]
    assert store.copies == [(tmp_key(item.id), stored_key(alice, item.id))]
    assert store.discards == [tmp_key(item.id)]
    assert store.objects == {stored_key(alice, item.id): SMALL}


def test_item_ids_are_generated_by_the_api_and_unique(
    database: Database, alice: MemberViewer
) -> None:
    store, enqueued = FakeObjectStore(), Enqueued()
    made = batch(database, alice, declared=False)
    first = receive(database, setup_for(store, enqueued), alice, made.id, Chunks(SMALL))
    second = receive(database, setup_for(store, enqueued), alice, made.id, Chunks(SMALL))
    assert first.id != second.id
    assert first.id.version == second.id.version == 7


# --- 檢查沒過 -------------------------------------------------------------------------------


def _assert_nothing_kept(db: TestDatabase, store: FakeObjectStore, enqueued: Enqueued) -> None:
    assert item_count(db) == 0
    assert store.objects == {}
    assert enqueued.calls == []


def test_oversized_upload_stops_reading_at_the_limit(
    db: TestDatabase, database: Database, alice: MemberViewer
) -> None:
    store, enqueued = FakeObjectStore(), Enqueued()
    made = batch(database, alice, declared=True)
    chunks = Chunks(pdf_bytes(CONFIG.max_file_bytes + 10 * MIB))

    with pytest.raises(UploadRejectedError) as caught:
        receive(database, setup_for(store, enqueued), alice, made.id, chunks)

    assert caught.value.code is ErrorCode.UPLOAD_TOO_LARGE
    # 超過的那一塊就停：不會把後面的 10 MB 也讀完。
    assert chunks.pulls == CONFIG.max_file_bytes // PIECE + 1
    _assert_nothing_kept(db, store, enqueued)
    assert len(store.discards) == 1


def test_one_byte_over_in_odd_chunks_is_too_large(
    db: TestDatabase, database: Database, alice: MemberViewer
) -> None:
    store, enqueued = FakeObjectStore(), Enqueued()
    made = batch(database, alice, declared=False)
    chunks = Chunks(pdf_bytes(CONFIG.max_file_bytes + 1), size=1_000_003)
    with pytest.raises(UploadRejectedError) as caught:
        receive(database, setup_for(store, enqueued), alice, made.id, chunks)
    assert caught.value.code is ErrorCode.UPLOAD_TOO_LARGE
    _assert_nothing_kept(db, store, enqueued)


def test_declared_length_over_the_limit_is_rejected_before_reading(
    db: TestDatabase, database: Database, alice: MemberViewer
) -> None:
    store, enqueued = FakeObjectStore(), Enqueued()
    made = batch(database, alice, declared=False)
    chunks = Chunks(SMALL)
    with pytest.raises(UploadRejectedError) as caught:
        receive(
            database,
            setup_for(store, enqueued),
            alice,
            made.id,
            chunks,
            length=CONFIG.max_file_bytes + 1,
        )
    assert caught.value.code is ErrorCode.UPLOAD_TOO_LARGE
    assert chunks.pulls == 0
    _assert_nothing_kept(db, store, enqueued)


def test_exactly_the_limit_is_accepted_in_bounded_pieces(
    database: Database, alice: MemberViewer
) -> None:
    sizes: list[int] = []
    leads: list[int] = []
    data = pdf_bytes(CONFIG.max_file_bytes)
    chunks = Chunks(data, size=PIECE)

    class RecordingStore(FakeObjectStore):
        def put_stream(self, key: str, stream: Reader[bytes], *, content_type: str) -> None:
            class Recorded:
                def read(self, size: int = -1, /) -> bytes:
                    piece = stream.read(size)
                    sizes.append(len(piece))
                    # 從瀏覽器那一側讀進來、還沒交給物件儲存的量（api 記憶體裡最多放多少）。
                    leads.append(min(chunks.pulls * PIECE, len(data)) - sum(sizes))
                    return piece

            super().put_stream(key, Recorded(), content_type=content_type)

    store, enqueued = RecordingStore(), Enqueued()
    made = batch(database, alice, declared=False)

    item = receive(database, setup_for(store, enqueued), alice, made.id, chunks)

    assert item.size_bytes == CONFIG.max_file_bytes
    assert item.sha256 == hashlib.sha256(data).hexdigest()
    assert sum(sizes) == CONFIG.max_file_bytes
    assert max(sizes) <= PIECE
    # 邊讀邊寫：不會整份先讀進記憶體。
    assert max(leads) <= PIECE


def test_tiny_chunks_are_accepted(
    db: TestDatabase, database: Database, alice: MemberViewer
) -> None:
    store, enqueued = FakeObjectStore(), Enqueued()
    made = batch(database, alice, declared=False)
    item = receive(database, setup_for(store, enqueued), alice, made.id, Chunks(SMALL, size=1))
    assert store.objects == {tmp_key(item.id): SMALL}
    assert item_row(db, item.id)["size_bytes"] == len(SMALL)


@pytest.mark.parametrize(
    "data",
    [b"", b"%PDF", b"%PDX-1.7 not a pdf", b"hello world, this is plain text", b"\x00%PDF-1.7"],
)
def test_non_pdf_is_rejected_without_a_row_or_tmp(
    db: TestDatabase, database: Database, alice: MemberViewer, data: bytes
) -> None:
    store, enqueued = FakeObjectStore(), Enqueued()
    made = batch(database, alice, declared=True)
    with pytest.raises(UploadRejectedError) as caught:
        receive(database, setup_for(store, enqueued), alice, made.id, Chunks(data, size=2))
    assert caught.value.code is ErrorCode.UPLOAD_NOT_PDF
    _assert_nothing_kept(db, store, enqueued)


def test_wrong_header_is_rejected_on_the_first_bytes(
    db: TestDatabase, database: Database, alice: MemberViewer
) -> None:
    store, enqueued = FakeObjectStore(), Enqueued()
    made = batch(database, alice, declared=False)
    chunks = Chunks(b"GIF89a" + b"0" * (5 * PIECE))
    with pytest.raises(UploadRejectedError) as caught:
        receive(database, setup_for(store, enqueued), alice, made.id, chunks)
    assert caught.value.code is ErrorCode.UPLOAD_NOT_PDF
    assert chunks.pulls == 1
    _assert_nothing_kept(db, store, enqueued)


@pytest.mark.parametrize("declared_length", [len(SMALL) - 1, len(SMALL) + 1])
def test_declared_length_must_match_what_arrives(
    db: TestDatabase, database: Database, alice: MemberViewer, declared_length: int
) -> None:
    store, enqueued = FakeObjectStore(), Enqueued()
    made = batch(database, alice, declared=True)
    chunks = Chunks(SMALL)
    with pytest.raises(UploadRejectedError) as caught:
        receive(
            database, setup_for(store, enqueued), alice, made.id, chunks, length=declared_length
        )
    assert caught.value.code is ErrorCode.REQUEST_INVALID
    _assert_nothing_kept(db, store, enqueued)
    assert len(store.discards) == 1


def test_matching_declared_length_is_accepted(database: Database, alice: MemberViewer) -> None:
    store, enqueued = FakeObjectStore(), Enqueued()
    made = batch(database, alice, declared=False)
    item = receive(
        database, setup_for(store, enqueued), alice, made.id, Chunks(SMALL), length=len(SMALL)
    )
    assert item.size_bytes == len(SMALL)


class _DisconnectedError(Exception):
    """模擬瀏覽器中途離開（api 那一側是 starlette 的 ClientDisconnect）。"""


class _KilledError(BaseException):
    """模擬請求被取消（不是一般的 Exception）。"""


@pytest.mark.parametrize(
    ("at", "error"),
    [(0, _DisconnectedError), (5, _DisconnectedError), (5, _KilledError)],
    ids=["first-chunk", "midway", "midway-base-exception"],
)
def test_disconnect_leaves_nothing(
    db: TestDatabase,
    database: Database,
    alice: MemberViewer,
    at: int,
    error: type[BaseException],
) -> None:
    store, enqueued = FakeObjectStore(), Enqueued()
    made = batch(database, alice, declared=True)
    chunks = Chunks(pdf_bytes(2 * MIB))

    def broken() -> bytes:
        if chunks.pulls == at:
            raise error
        return chunks()

    with pytest.raises(error):
        receive(database, setup_for(store, enqueued), alice, made.id, broken)
    _assert_nothing_kept(db, store, enqueued)
    assert len(store.discards) == 1


def test_bad_filename_is_rejected_before_reading(
    db: TestDatabase, database: Database, alice: MemberViewer
) -> None:
    store, enqueued = FakeObjectStore(), Enqueued()
    made = batch(database, alice, declared=False)
    chunks = Chunks(SMALL)
    with pytest.raises(InvalidUploadFilenameError):
        receive(database, setup_for(store, enqueued), alice, made.id, chunks, name="a%2Fb.pdf")
    assert chunks.pulls == 0
    _assert_nothing_kept(db, store, enqueued)


# --- 權限與日誌 -------------------------------------------------------------------------------


def test_other_members_batch_is_not_found_and_nothing_is_read(
    db: TestDatabase, database: Database, alice: MemberViewer, bob: MemberViewer
) -> None:
    store, enqueued = FakeObjectStore(), Enqueued()
    made = batch(database, alice, declared=False)
    chunks = Chunks(SMALL)
    for batch_id in (made.id, uuid.uuid7()):
        with pytest.raises(UploadBatchNotFoundError):
            receive(database, setup_for(store, enqueued), bob, batch_id, chunks)
    assert chunks.pulls == 0
    _assert_nothing_kept(db, store, enqueued)


def test_filename_never_reaches_the_logs(
    database: Database, alice: MemberViewer, capsys: pytest.CaptureFixture[str]
) -> None:
    configure_logging()
    capsys.readouterr()
    store, enqueued = FakeObjectStore(), Enqueued()
    made = batch(database, alice, declared=True)
    secret = "filename-canary-5c1e"
    receive(database, setup_for(store, enqueued), alice, made.id, Chunks(SMALL), name=secret)
    with pytest.raises(UploadRejectedError):
        receive(database, setup_for(store, enqueued), alice, made.id, Chunks(b"nope"), name=secret)
    logs = capsys.readouterr()
    assert "收下一份" in logs.out + logs.err
    assert secret not in logs.out + logs.err


# --- 份數 -----------------------------------------------------------------------------------


def test_batch_file_count_is_capped(database: Database, alice: MemberViewer) -> None:
    with pytest.raises(UploadRejectedError) as caught:
        start_upload_batch(
            alice,
            database,
            CONFIG,
            declared=False,
            share_out_of_scope=False,
            file_count=CONFIG.max_files_per_batch + 1,
        )
    assert caught.value.code is ErrorCode.UPLOAD_TOO_MANY_FILES


def test_batch_at_the_file_count_cap_is_accepted(
    db: TestDatabase, database: Database, alice: MemberViewer
) -> None:
    made = start_upload_batch(
        alice,
        database,
        CONFIG,
        declared=False,
        share_out_of_scope=True,
        file_count=CONFIG.max_files_per_batch,
    )
    assert (made.declared, made.share_out_of_scope) == (False, True)
    rows = app_sql(
        db, "SELECT owner_id, declared, share_out_of_scope FROM upload_batch WHERE id = %s", made.id
    )
    assert [(uuid.UUID(str(owner)), declared, share) for owner, declared, share in rows] == [
        (alice.member_id, False, True)
    ]


@pytest.mark.parametrize(("declared", "share", "count"), [(True, True, 1), (False, False, 0)])
def test_invalid_batches_are_rejected(
    database: Database, alice: MemberViewer, declared: bool, share: bool, count: int
) -> None:
    with pytest.raises(InvalidUploadBatchError):
        start_upload_batch(
            alice,
            database,
            CONFIG,
            declared=declared,
            share_out_of_scope=share,
            file_count=count,
        )


def test_a_full_batch_takes_no_more_files(
    db: TestDatabase, database: Database, alice: MemberViewer
) -> None:
    config = CONFIG.model_copy(update={"max_files_per_batch": 2})
    store, enqueued = FakeObjectStore(), Enqueued()
    made = batch(database, alice, declared=False, files=2)
    for _ in range(2):
        receive(database, setup_for(store, enqueued, config), alice, made.id, Chunks(SMALL))
    kept = dict(store.objects)
    chunks = Chunks(SMALL)
    with pytest.raises(UploadRejectedError) as caught:
        receive(database, setup_for(store, enqueued, config), alice, made.id, chunks)
    assert caught.value.code is ErrorCode.UPLOAD_TOO_MANY_FILES
    assert chunks.pulls == 0  # 讀內容之前就擋
    assert item_count(db) == 2
    assert store.objects == kept
    assert len(enqueued.calls) == 2


def test_a_batch_filled_at_once_takes_only_the_cap(
    db: TestDatabase, database: Database, alice: MemberViewer
) -> None:
    # 沒勾聲明（不查配額）、三份同時送進只收兩份的批次：寫紀錄時鎖住重數，只收兩份。
    config = CONFIG.model_copy(update={"max_files_per_batch": 2})
    store, enqueued = FakeObjectStore(), Enqueued()
    made = batch(database, alice, declared=False, files=2)
    accepted, rejected = _at_once(
        database, alice, setup_for(store, enqueued, config), made.id, SMALL, size=PIECE
    )
    assert len(accepted) == 2
    assert rejected == [ErrorCode.UPLOAD_TOO_MANY_FILES]
    assert item_count(db) == 2
    assert set(store.objects) == {tmp_key(item) for item in accepted}
    assert sorted(enqueued.items) == sorted(accepted)


# --- 配額（ADR-0013「一次傳多份的測試情境」前四列、「配額的另外幾個測試情境」通用檢查）

THIRTY = pdf_bytes(30 * MIB)


def test_quota_rows_one_to_three(db: TestDatabase, database: Database, alice: MemberViewer) -> None:
    counted_item(database, alice, mib=1480)
    store, enqueued = FakeObjectStore(), Enqueued()
    made = batch(database, alice, declared=True)
    setup = setup_for(store, enqueued)

    first = receive(database, setup, alice, made.id, Chunks(THIRTY, size=MIB))
    second = receive(database, setup, alice, made.id, Chunks(THIRTY, size=MIB))
    with pytest.raises(UploadRejectedError) as caught:
        receive(database, setup, alice, made.id, Chunks(THIRTY, size=MIB))

    assert caught.value.code is ErrorCode.UPLOAD_QUOTA_EXCEEDED
    assert set(store.objects) == {stored_key(alice, first.id), stored_key(alice, second.id)}
    assert enqueued.items == [first.id, second.id]
    assert item_count(db) == 3  # 先前那一份＋收下的兩份


def _at_once(
    database: Database,
    alice: MemberViewer,
    setup: UploadReceiveSetup,
    batch_id: uuid.UUID,
    data: bytes,
    *,
    size: int,
) -> tuple[list[uuid.UUID], list[ErrorCode]]:
    """三份同時送出：三份都讀完內容才一起進寫紀錄的那一步（`Barrier`），收下的與被拒的。"""
    barrier = threading.Barrier(3)
    accepted: list[uuid.UUID] = []
    rejected: list[ErrorCode] = []
    errors: list[BaseException] = []

    def all_read() -> None:
        barrier.wait(timeout=60)

    def one() -> None:
        try:
            chunks = Chunks(data, size=size, before_end=all_read)
            accepted.append(receive(database, setup, alice, batch_id, chunks).id)
        except UploadRejectedError as exc:
            rejected.append(exc.code)
        except BaseException as exc:
            errors.append(exc)

    threads = [threading.Thread(target=one) for _ in range(3)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=120)
    assert not any(thread.is_alive() for thread in threads)
    assert errors == []
    assert len(accepted) + len(rejected) == 3
    return accepted, rejected


def _three_at_once(
    database: Database, alice: MemberViewer, setup_store: FakeObjectStore, enqueued: Enqueued
) -> tuple[list[uuid.UUID], list[ErrorCode]]:
    made = batch(database, alice, declared=True)
    return _at_once(database, alice, setup_for(setup_store, enqueued), made.id, THIRTY, size=MIB)


def test_three_at_once_with_identification_paused_accepts_two(
    db: TestDatabase, database: Database, alice: MemberViewer
) -> None:
    counted_item(database, alice, mib=1480)
    store, enqueued = FakeObjectStore(), Enqueued()  # 辨認暫停：排入只記下來

    accepted, rejected = _three_at_once(database, alice, store, enqueued)

    assert len(accepted) == 2
    assert rejected == [ErrorCode.UPLOAD_QUOTA_EXCEEDED]
    assert item_count(db) == 3
    assert set(store.objects) == {stored_key(alice, item) for item in accepted}
    assert sorted(enqueued.items) == sorted(accepted)
    assert len(store.discards) == 3  # 兩份搬完刪暫存、被拒的那份刪暫存


def test_quota_is_per_member(
    db: TestDatabase, database: Database, alice: MemberViewer, bob: MemberViewer
) -> None:
    counted_item(database, bob, mib=1550)  # 別人的配額滿了
    store, enqueued = FakeObjectStore(), Enqueued()
    made = batch(database, alice, declared=True)
    item = receive(database, setup_for(store, enqueued), alice, made.id, Chunks(THIRTY, size=MIB))
    assert item.status is S.RECEIVED
    assert stored_key(alice, item.id) in store.objects


def test_undeclared_uploads_skip_the_quota(
    db: TestDatabase, database: Database, alice: MemberViewer
) -> None:
    counted_item(database, alice, mib=1550)
    store, enqueued = FakeObjectStore(), Enqueued()
    made = batch(database, alice, declared=False)
    item = receive(database, setup_for(store, enqueued), alice, made.id, Chunks(THIRTY, size=MIB))
    assert item.status is S.RECEIVED


def _usage(database: Database, owner: MemberViewer) -> QuotaUsage:
    with database.transaction() as connection:
        return count_upload_quota(SystemViewer(), connection, owner_id=owner.member_id)


def test_quota_invariant_holds_while_identification_runs(
    db: TestDatabase, database: Database, alice: MemberViewer
) -> None:
    # 通用檢查：三份同時送出、辨認照常跑。這一輪的辨認只做到讀前幾頁：用一個「讀不了」的讀取函式
    # 讓辨認把項目推進到 failed（算進配額、要過配額檢查）或 over_quota；6.4 之後用真的辨認再跑一次。
    counted_item(database, alice, mib=1480)
    store = FakeObjectStore()

    def unreadable(_store: ObjectStore, _key: str) -> PdfHead:
        raise PdfReadError(PdfReadFailure.UNREADABLE)

    identify = IdentifySetup(config=CONFIG, object_store=store, read_head=unreadable, prefix=PREFIX)
    violations: list[QuotaUsage] = []
    watch_errors: list[BaseException] = []
    samples = 0
    stop = threading.Event()

    def watch() -> None:
        nonlocal samples
        try:
            _watch()
        except BaseException as exc:
            watch_errors.append(exc)

    def _watch() -> None:
        nonlocal samples
        while not stop.is_set():
            usage = _usage(database, alice)
            samples += 1
            stop.wait(0.001)  # 讓出一下，不要整個佔住連線池
            if (
                usage.counted + usage.pending > CONFIG.quota_bytes + CONFIG.grace_bytes
                or usage.counted > CONFIG.quota_bytes
            ):
                violations.append(usage)

    class RunningNow(Enqueued):
        def __call__(self, job: object, ids: object) -> bool:
            assert isinstance(ids, dict)
            identify_upload(SystemViewer(), database, identify, ids["upload_item_id"])
            return True

    watcher = threading.Thread(target=watch)
    watcher.start()
    try:
        accepted, _rejected = _three_at_once(database, alice, store, RunningNow())
    finally:
        stop.set()
        watcher.join(timeout=30)

    assert not watcher.is_alive()
    assert watch_errors == []
    assert samples > 0
    assert violations == []
    # 收下兩份；辨認跑得快、第一份已經變 over_quota（放掉、不再佔「等著的」）時第三份也收得下。
    assert len(accepted) in (2, 3)
    final = _usage(database, alice)
    assert final.counted <= CONFIG.quota_bytes
    assert final.counted + final.pending <= CONFIG.quota_bytes + CONFIG.grace_bytes
    statuses = sorted(item_row(db, item)["status"] for item in accepted)
    # 先前的 1480 MiB 已經算進配額，再加 30 MiB 就超過：讀不了的每一份都是 over_quota（保存的那一份
    # 已經刪掉），不會有一份 failed 算進配額。
    assert set(statuses) == {"over_quota"}
    for item in accepted:
        if item_row(db, item)["status"] == "over_quota":
            assert stored_key(alice, item) not in store.objects


# --- 收下之後每一步之間當掉（ADR-0078 的當掉結果表） ---------------------------------------


class _Crash(BaseException):
    """模擬行程在這一步死掉（不是一般的 Exception：收檔不會把它當成可以記警告繼續的錯誤）。"""


class CrashingStore(FakeObjectStore):
    def __init__(self, *, crash_at: str) -> None:
        super().__init__()
        self.crash_at = crash_at

    def copy(self, source: str, target: str) -> None:
        if self.crash_at == "before_copy":
            raise _Crash
        super().copy(source, target)
        if self.crash_at == "after_copy":
            raise _Crash

    def discard_tmp(self, key: str) -> None:
        if self.crash_at == "before_tmp_delete":
            raise _Crash
        super().discard_tmp(key)


class CrashingEnqueue(Enqueued):
    def __call__(self, job: object, ids: object) -> bool:
        raise _Crash


def _sweep_and_identify(database: Database, store: FakeObjectStore) -> list[uuid.UUID]:
    """sweep 一輪（`received` 卡住的時間設成一瞬間），再把排入的辨認工作直接跑完；回排入的項目。"""
    (entry,) = [
        item
        for item in SWEEP_REGISTRY
        if item.table == "upload_item" and item.start_status == "received"
    ]
    enqueued = Enqueued()
    sweep(
        database,
        [replace(entry, stuck_after=timedelta(microseconds=1))],
        enqueued,
        lambda: 0,
        lambda _check: None,
    )
    reader_calls: list[str] = []

    def read(_store: ObjectStore, key: str) -> PdfHead:
        reader_calls.append(key)
        return PdfHead(doi=None, title="Recovered Paper Title", page_count=2)

    setup = IdentifySetup(config=CONFIG, object_store=store, read_head=read, prefix=PREFIX)
    for item_id in enqueued.items:
        identify_upload(SystemViewer(), database, setup, item_id)
    assert len(reader_calls) == len(enqueued.items)
    return enqueued.items


def test_sweep_registers_received_uploads() -> None:
    entries = [
        entry
        for entry in SWEEP_REGISTRY
        if entry.table == "upload_item" and entry.start_status == "received"
    ]
    assert entries == [
        SweepEntry(
            "upload_item",
            "status",
            "received",
            "status_changed_at",
            IDENTIFY_UPLOAD,
            timedelta(minutes=30),
        )
    ]


@pytest.mark.parametrize(
    ("crash_at", "stored", "tmp_left", "pdf_left"),
    [
        ("before_copy", False, True, False),  # 寫好紀錄、還沒搬
        ("after_copy", False, True, True),  # 搬好、還沒記 stored_at
        ("before_tmp_delete", True, True, True),  # 記好 stored_at、還沒刪暫存
        ("before_enqueue", True, False, True),  # 刪好暫存、還沒排入
    ],
)
def test_crash_between_steps_is_recovered_by_sweep(
    db: TestDatabase,
    database: Database,
    alice: MemberViewer,
    crash_at: str,
    stored: bool,
    tmp_left: bool,
    pdf_left: bool,
) -> None:
    store = CrashingStore(crash_at=crash_at)
    enqueue = CrashingEnqueue() if crash_at == "before_enqueue" else Enqueued()
    made = batch(database, alice, declared=True)
    chunks = Chunks(SMALL)

    with pytest.raises(_Crash):
        receive(database, setup_for(store, enqueue), alice, made.id, chunks)

    ((raw_id,),) = app_sql(db, "SELECT id FROM upload_item")
    item_id = uuid.UUID(str(raw_id))
    row = item_row(db, item_id)
    assert row["status"] == "received"
    assert (row["stored_at"] is not None) is stored
    assert (tmp_key(item_id) in store.objects) is tmp_left
    assert (stored_key(alice, item_id) in store.objects) is pdf_left
    assert isinstance(enqueue, CrashingEnqueue) or enqueue.calls == []

    store.crash_at = ""
    assert _sweep_and_identify(database, store) == [item_id]

    row = item_row(db, item_id)
    assert row["status"] == "identifying"
    assert row["stored_at"] is not None
    assert row["page_count"] == 2
    assert store.objects == {stored_key(alice, item_id): SMALL}


def test_item_released_while_storing_does_not_get_stored_at(
    db: TestDatabase, database: Database, alice: MemberViewer
) -> None:
    # 搬的同時被清理標成 expired（ADR-0013「三道防線」）：記 stored_at 之前鎖住重讀，看到已經放掉
    # 就不記，並把剛複製進 pdf/ 的那一份放掉。
    class ExpiringStore(FakeObjectStore):
        def copy(self, source: str, target: str) -> None:
            super().copy(source, target)
            item_id = uuid.UUID(target.rsplit("/", 1)[-1][:-4])
            assert change_upload_item_status(SystemViewer(), database, item_id, S.EXPIRED)

    store, enqueued = ExpiringStore(), Enqueued()
    made = batch(database, alice, declared=True)

    item = receive(database, setup_for(store, enqueued), alice, made.id, Chunks(SMALL))

    row = item_row(db, item.id)
    assert (row["status"], row["stored_at"]) == ("expired", None)
    assert store.objects == {}
    assert store.deletes == [stored_key(alice, item.id)]
    assert enqueued.calls == []


def test_undeclared_crash_before_enqueue_is_recovered_by_sweep(
    db: TestDatabase, database: Database, alice: MemberViewer
) -> None:
    store = FakeObjectStore()
    made = batch(database, alice, declared=False)
    with pytest.raises(_Crash):
        receive(database, setup_for(store, CrashingEnqueue()), alice, made.id, Chunks(SMALL))
    ((raw_id,),) = app_sql(db, "SELECT id FROM upload_item")
    item_id = uuid.UUID(str(raw_id))
    assert item_row(db, item_id)["status"] == "received"
    assert store.objects == {tmp_key(item_id): SMALL}

    assert _sweep_and_identify(database, store) == [item_id]

    row = item_row(db, item_id)
    assert (row["status"], row["page_count"]) == ("identifying", 2)
    assert row["tmp_deleted_at"] is not None
    assert store.objects == {}


class _FailingEnqueue(Enqueued):
    def __call__(self, job: object, ids: object) -> bool:
        raise OSError("queue down")


def test_error_after_commit_is_logged_and_left_for_sweep(
    db: TestDatabase, database: Database, alice: MemberViewer
) -> None:
    store = FakeObjectStore()
    made = batch(database, alice, declared=True)
    with capture_logs() as logs:
        item = receive(database, setup_for(store, _FailingEnqueue()), alice, made.id, Chunks(SMALL))
    warnings = [entry for entry in logs if entry["log_level"] == "warning"]
    assert [(entry["step"], entry["error_type"]) for entry in warnings] == [("enqueue", "OSError")]
    row = item_row(db, item.id)
    assert row["status"] == "received"
    assert row["stored_at"] is not None

    assert _sweep_and_identify(database, store) == [item.id]
    assert item_row(db, item.id)["page_count"] == 2


# --- 寫紀錄的交易結果不明（H5） ------------------------------------------------------------------


class _LosesReplyOnSecondTransaction(Database):
    """第 2 個交易（收檔寫紀錄的那一個）：`commit_first` 時提交了才丟（回應沒收到），否則在提交之前
    丟（退回）。`check_fails` 時之後的交易（確認有沒有寫進去）一開始就丟。"""

    def __init__(self, url: str, *, commit_first: bool, check_fails: bool = False) -> None:
        super().__init__(url, connect_timeout=5, pool_size=4)
        self.commit_first = commit_first
        self.check_fails = check_fails
        self.calls = 0

    @contextmanager
    def transaction(self) -> Iterator[Connection]:
        self.calls += 1
        call = self.calls
        if call > 2 and self.check_fails:
            raise OSError("database down")
        if call == 2 and not self.commit_first:
            with super().transaction() as connection:
                yield connection
                raise OSError("connection lost before commit")
        with super().transaction() as connection:
            yield connection
        if call == 2:
            raise OSError("connection lost after commit")


@pytest.mark.parametrize(
    ("commit_first", "check_fails", "row_left", "tmp_left"),
    [(True, False, True, True), (True, True, True, True), (False, False, False, False)],
    ids=["committed", "committed-check-fails", "rolled-back"],
)
def test_unknown_commit_keeps_tmp_unless_surely_absent(
    db: TestDatabase,
    alice: MemberViewer,
    commit_first: bool,
    check_fails: bool,
    row_left: bool,
    tmp_left: bool,
) -> None:
    plain = Database(db.app_url, connect_timeout=5, pool_size=2)
    made = batch(plain, alice, declared=False)
    flaky = _LosesReplyOnSecondTransaction(
        db.app_url, commit_first=commit_first, check_fails=check_fails
    )
    store, enqueued = FakeObjectStore(), Enqueued()

    with pytest.raises(OSError, match="connection lost"):
        receive(flaky, setup_for(store, enqueued), alice, made.id, Chunks(SMALL))

    assert item_count(db) == (1 if row_left else 0)
    assert (len(store.objects) == 1) is tmp_left
    assert enqueued.calls == []
    if row_left:
        ((raw_id,),) = app_sql(db, "SELECT id FROM upload_item")
        assert set(store.objects) == {tmp_key(uuid.UUID(str(raw_id)))}


# --- sweep 的門檻（M10） --------------------------------------------------------------------------


def test_sweep_waits_for_the_real_threshold(
    db: TestDatabase, database: Database, alice: MemberViewer
) -> None:
    (entry,) = [
        item
        for item in SWEEP_REGISTRY
        if item.table == "upload_item" and item.start_status == "received"
    ]
    store = FakeObjectStore()
    made = batch(database, alice, declared=False)
    fresh = receive(database, setup_for(store, Enqueued()), alice, made.id, Chunks(SMALL))
    old = receive(database, setup_for(store, Enqueued()), alice, made.id, Chunks(SMALL))
    almost = receive(database, setup_for(store, Enqueued()), alice, made.id, Chunks(SMALL))
    for item, minutes in ((old, 31), (almost, 29)):
        app_sql(
            db,
            "UPDATE upload_item SET status_changed_at = status_changed_at - %s WHERE id = %s",
            timedelta(minutes=minutes),
            item.id,
        )

    enqueued = Enqueued()
    sweep(database, [entry], enqueued, lambda: 0, lambda _check: None)

    assert enqueued.items == [old.id]
    assert fresh.id not in enqueued.items
