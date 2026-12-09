"""辨認工作讀前幾頁（Story 6.3、ADR-0013「保存的 PDF」第 9 點、FR-49、ADR-0078）對真的 PostgreSQL、
假的物件儲存與真的讀 PDF 子行程：

- 讀好了：存 DOI、標題、頁數，狀態留在 `identifying`；沒勾聲明的立刻刪暫存檔、記刪除時間。
- 讀不了（損壞、記憶體炸彈）：`failed`、暫存檔不刪；下一份照常讀。
- 勾了聲明讀不了而配額放不下：`over_quota`、保存的那一份刪掉。
- 補搬：來源不在、還沒搬好 → `expired`；已經搬好 → 照常讀。
- 重跑不重讀；沒勾聲明而暫存檔不見了 → `expired`。

PDF 都是執行時組出來的。
"""

import uuid

import pytest

from radar.adapters import pdf as pdf_reader
from radar.adapters.fake import FakeObjectStore
from radar.domain.uploads import MIB, PdfHead, PdfReadError, PdfReadFailure, UploadStatus
from radar.domain.viewer import MemberViewer, SystemViewer
from radar.ports import ObjectStore
from radar.repo.db import Database
from radar.services.uploads import IdentifySetup, identify_upload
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
from tests.pdf_samples import broken_pdf, make_pdf, memory_bomb_pdf

GOOD = make_pdf(
    ["Platform Governance And Complementor Behavior\nhttps://doi.org/10.1287/ISRE.2025.0042", "two"]
)
EXPECTED = PdfHead(
    doi="10.1287/isre.2025.0042",
    title="Platform Governance And Complementor Behavior",
    page_count=2,
)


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


def _real(store: ObjectStore) -> IdentifySetup:
    reader = pdf_reader.SubprocessPdfHeadReader(
        max_pages=CONFIG.read_pages,
        memory_limit_bytes=CONFIG.reader_memory_bytes,
        timeout_seconds=CONFIG.reader_timeout_seconds,
    )
    return IdentifySetup(
        config=CONFIG, object_store=store, read_head=reader.read_head, prefix=PREFIX
    )


def _upload(
    database: Database, store: FakeObjectStore, alice: MemberViewer, data: bytes, *, declared: bool
) -> uuid.UUID:
    made = batch(database, alice, declared=declared)
    return receive(database, setup_for(store, Enqueued()), alice, made.id, Chunks(data)).id


def _identify(database: Database, setup: IdentifySetup, item: uuid.UUID) -> None:
    identify_upload(SystemViewer(), database, setup, item)


def test_undeclared_success_deletes_tmp_right_away(
    db: TestDatabase, database: Database, alice: MemberViewer
) -> None:
    store = FakeObjectStore()
    item = _upload(database, store, alice, GOOD, declared=False)

    _identify(database, _real(store), item)

    row = item_row(db, item)
    assert row["status"] == "identifying"
    assert (row["doi"], row["title"], row["page_count"]) == (
        EXPECTED.doi,
        EXPECTED.title,
        EXPECTED.page_count,
    )
    assert row["tmp_deleted_at"] is not None
    assert store.objects == {}


def test_declared_success_reads_the_stored_copy(
    db: TestDatabase, database: Database, alice: MemberViewer
) -> None:
    store = FakeObjectStore()
    item = _upload(database, store, alice, GOOD, declared=True)

    _identify(database, _real(store), item)

    row = item_row(db, item)
    assert (row["status"], row["page_count"], row["doi"]) == ("identifying", 2, EXPECTED.doi)
    assert store.objects == {stored_key(alice, item): GOOD}


@pytest.mark.parametrize("bad", [broken_pdf(), memory_bomb_pdf()], ids=["broken", "memory-bomb"])
def test_unreadable_fails_keeps_tmp_and_next_is_fine(
    db: TestDatabase, database: Database, alice: MemberViewer, bad: bytes
) -> None:
    store = FakeObjectStore()
    failed = _upload(database, store, alice, bad, declared=False)
    good = _upload(database, store, alice, GOOD, declared=False)
    setup = _real(store)

    _identify(database, setup, failed)
    _identify(database, setup, good)

    failed_row = item_row(db, failed)
    assert (failed_row["status"], failed_row["page_count"], failed_row["tmp_deleted_at"]) == (
        "failed",
        None,
        None,
    )
    assert tmp_key(failed) in store.objects
    assert item_row(db, good)["page_count"] == 2


def _failing(store: ObjectStore) -> IdentifySetup:
    def read(_store: ObjectStore, _key: str) -> PdfHead:
        raise PdfReadError(PdfReadFailure.TIME_LIMIT)

    return IdentifySetup(config=CONFIG, object_store=store, read_head=read, prefix=PREFIX)


def test_declared_failure_over_quota_releases_the_stored_copy(
    db: TestDatabase, database: Database, alice: MemberViewer
) -> None:
    store = FakeObjectStore()
    item = _upload(database, store, alice, GOOD, declared=True)
    # 收下之後別的項目把配額用到剛好滿（收的那一刻還放得下）。
    counted_item(database, alice, mib=CONFIG.quota_bytes // MIB)

    _identify(database, _failing(store), item)

    assert item_row(db, item)["status"] == "over_quota"
    assert store.objects == {}
    assert store.deletes == [stored_key(alice, item)]


def test_declared_failure_within_quota_is_failed(
    db: TestDatabase, database: Database, alice: MemberViewer
) -> None:
    store = FakeObjectStore()
    item = _upload(database, store, alice, GOOD, declared=True)
    _identify(database, _failing(store), item)
    assert item_row(db, item)["status"] == "failed"
    assert stored_key(alice, item) in store.objects


class _NoCopyOnReceive(FakeObjectStore):
    """收檔時搬不動（物件儲存暫時不通）；之後恢復。"""

    broken = True

    def copy(self, source: str, target: str) -> None:
        if self.broken:
            raise OSError("storage down")
        super().copy(source, target)


def test_catch_up_store_then_read(
    db: TestDatabase, database: Database, alice: MemberViewer
) -> None:
    store = _NoCopyOnReceive()
    item = _upload(database, store, alice, GOOD, declared=True)
    assert item_row(db, item)["stored_at"] is None
    store.broken = False

    _identify(database, _real(store), item)

    row = item_row(db, item)
    assert row["stored_at"] is not None
    assert row["page_count"] == 2
    assert store.objects == {stored_key(alice, item): GOOD}


def test_catch_up_with_missing_source_expires(
    db: TestDatabase, database: Database, alice: MemberViewer
) -> None:
    store = _NoCopyOnReceive()
    item = _upload(database, store, alice, GOOD, declared=True)
    store.objects.clear()
    store.broken = False

    _identify(database, _real(store), item)

    row = item_row(db, item)
    assert (row["status"], row["stored_at"]) == ("expired", None)


def test_rerun_does_not_read_again(
    db: TestDatabase, database: Database, alice: MemberViewer
) -> None:
    store = FakeObjectStore()
    item = _upload(database, store, alice, GOOD, declared=True)
    calls: list[str] = []

    def read(_store: ObjectStore, key: str) -> PdfHead:
        calls.append(key)
        return EXPECTED

    setup = IdentifySetup(config=CONFIG, object_store=store, read_head=read, prefix=PREFIX)
    _identify(database, setup, item)
    _identify(database, setup, item)
    assert calls == [stored_key(alice, item)]


def test_undeclared_tmp_gone_before_reading_expires(
    db: TestDatabase, database: Database, alice: MemberViewer
) -> None:
    store = FakeObjectStore()
    item = _upload(database, store, alice, GOOD, declared=False)
    store.objects.clear()

    _identify(database, _real(store), item)

    assert item_row(db, item)["status"] == "expired"


def test_items_not_waiting_are_left_alone(
    db: TestDatabase, database: Database, alice: MemberViewer
) -> None:
    store = FakeObjectStore()
    item = counted_item(database, alice, mib=1, status=UploadStatus.FAILED)
    _identify(database, _real(store), item)
    _identify(database, _real(store), uuid.uuid7())
    assert item_row(db, item)["status"] == "failed"
