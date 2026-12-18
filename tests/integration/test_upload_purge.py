"""定時清理 `purge-tmp`（Story 6.6、ADR-0013「保存的 PDF」第 6 點、「三道防線」、「保留 7 天」、
「2026-12-19 補」）對真的 PostgreSQL、假的物件儲存（`bench/` 前綴；隔離那一組也用空前綴）：

- epics 6.6 每一條：暫存區放滿 60 分鐘的全部刪除、該標的標成 `expired`；沒完成的分段上傳中止；
  FR-49 兩個驗收測試；保留期 7 天（`failed` 從最後一次失敗、`replace_confirm` 從開始等確認起算）；
  `pdf/` 補刪；試用與量測兩個前綴互相看不到。
- ADR-0013「一筆紀錄一個檔多出來的測試情境」表第 2～11 列各一條（名稱照原文寫在註解）。
- 上一輪的已知限制：確認取代之後、放掉舊的之前當掉，舊的物件由補刪清掉。
- 清理中途當掉再跑；和成員同時按重試、不加入、確認取代（`pg_locks` 證明另一邊真的在等）。
- 日誌不帶檔名；心跳只在健康時送。
- 審查後（P1～P17）：資料庫中途出錯整輪停下、一項的狀態改不了接著做下一項；剛標成 `expired` 就當掉
  的那一份重跑時放掉；`tmp/` 底下不合格式的照刪、分段上傳照中止、邊界（剛好 60 分）；`pdf/` 沒人要的
  太多時整輪不放掉任何保存的 PDF；反向的搶鎖；兩個方向各自乾淨的前綴隔離；絕對時間的保留期起算。

論文、DOI、檔名都是測試自己編的；PDF 只是開頭像 PDF 的位元組。
"""

import threading
import time
import uuid
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

import psycopg
import pytest
from sqlalchemy.engine import Connection
from sqlalchemy.exc import OperationalError
from structlog.testing import capture_logs

from radar.adapters.fake import FakeObjectStore
from radar.domain.jobs import IDENTIFY_UPLOAD
from radar.domain.storage_keys import (
    ListedObject,
    ObjectNotFoundError,
    stored_pdf_key,
    upload_tmp_key,
)
from radar.domain.uploads import (
    InvalidUploadTransitionError,
    PdfHead,
    UploadsConfig,
    UploadStatus,
    retention_expired,
    upload_owner_lock_key,
)
from radar.domain.viewer import MemberViewer, SystemViewer
from radar.ports import ObjectStore
from radar.repo.db import Database
from radar.repo.uploads import (
    create_upload_batch,
    create_upload_item,
    find_object_wanted,
    find_upload_item,
    find_upload_item_state,
    list_upload_items_past_retention,
    update_upload_item_stored,
)
from radar.services import upload_purge
from radar.services import uploads as upload_service
from radar.services.upload_purge import PurgeResult, PurgeSetup, purge_uploads
from radar.services.uploads import (
    IdentifySetup,
    MatchOutcome,
    StoreOutcome,
    UploadDecision,
    UploadItemChangedError,
    UploadItemStatusChangedError,
    change_upload_item_status,
    confirm_upload_replace,
    decline_upload_items,
    identify_upload,
    release_stored_pdf,
    retry_upload_item,
    store_declared_upload,
)
from tests.database import TestDatabase, migrate
from tests.integration.test_upload_decide import (
    _decide,
    _to_manual,
    _to_status,
    _while_holding_the_quota_lock,
)
from tests.integration.test_upload_match import (
    FakeLookup,
    _item,
    _match,
    _pdf_files,
    _setup,
    _tracked,
    _waiting_for_advisory,
)
from tests.integration.test_upload_replace import _old_and_new, _opens
from tests.integration.upload_support import (
    CONFIG,
    PREFIX,
    Chunks,
    Enqueued,
    app_sql,
    batch,
    new_member,
    pdf_bytes,
    receive,
    setup_for,
    stored_key,
    tmp_key,
)

FILENAME_CANARY = "canary-filename-5c1e"
PDF = b"%PDF-1.7 purge"
MINUTE = timedelta(minutes=1)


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


@dataclass
class Heartbeats:
    sent: list[str] = field(default_factory=list)

    def __call__(self, check: str) -> None:
        self.sent.append(check)


def _purge(
    database: Database,
    store: FakeObjectStore,
    *,
    later: timedelta = timedelta(0),
    at: datetime | None = None,
    prefix: str = PREFIX,
    config: UploadsConfig = CONFIG,
    heartbeats: Heartbeats | None = None,
) -> PurgeResult:
    """清一輪；「現在」是真的現在再過 `later`（物件的修改時間、保留期的起算時間都是真的現在），或
    給了 `at` 就固定是那一刻（邊界測試用，不受兩次讀時鐘之間的時間影響）。"""
    return purge_uploads(
        SystemViewer(),
        database,
        PurgeSetup(
            config=config,
            object_store=store,
            prefix=prefix,
            clock=(lambda: datetime.now(UTC) + later) if at is None else (lambda: at),
        ),
        Heartbeats() if heartbeats is None else heartbeats,
    )


def _status(db: TestDatabase, item: uuid.UUID) -> tuple[str, str | None, bool]:
    ((status, prior, released),) = app_sql(
        db,
        "SELECT status, prior_status, released_at IS NOT NULL FROM upload_item WHERE id = %s",
        item,
    )
    return status, prior, released


def _raw_item(
    database: Database,
    owner: MemberViewer,
    *,
    declared: bool,
    stored: bool = False,
    statuses: tuple[UploadStatus, ...] = (),
    filename: str = f"{FILENAME_CANARY}.pdf",
) -> uuid.UUID:
    """只有紀錄的一項（`received`），`stored` 為真時記好 `stored_at`，再依序改成 `statuses`。"""
    item_id = uuid.uuid7()
    with database.transaction() as connection:
        made = create_upload_batch(
            connection, owner_id=owner.member_id, declared=declared, share_out_of_scope=False
        )
        create_upload_item(
            connection,
            item_id=item_id,
            batch_id=made.id,
            owner_id=owner.member_id,
            sha256="d" * 64,
            size_bytes=1000,
            original_filename=filename,
        )
        if stored:
            assert update_upload_item_stored(connection, item_id)
    for target in statuses:
        assert change_upload_item_status(SystemViewer(), database, item_id, target) is not None
    return item_id


def _age(store: FakeObjectStore, key: str, minutes: float) -> None:
    """讓物件看起來已經放了 `minutes` 分鐘（物件儲存回報的最後修改時間）。"""
    store.modified[key] = datetime.now(UTC) - timedelta(minutes=minutes)


def _put_tmp(store: FakeObjectStore, item: uuid.UUID, *, minutes: float) -> str:
    key = tmp_key(item)
    store.put(key, PDF, content_type="application/pdf")
    _age(store, key, minutes)
    return key


def _put_stored(
    store: FakeObjectStore, owner: MemberViewer, item: uuid.UUID, *, minutes: float
) -> str:
    key = stored_key(owner, item)
    store.put(key, PDF, content_type="application/pdf")
    _age(store, key, minutes)
    return key


def _orphan(store: FakeObjectStore, owner: MemberViewer, *, minutes: float = 61) -> str:
    """`pdf/` 底下一個根本找不到紀錄的物件（沒人要）。"""
    return _put_stored(store, owner, uuid.uuid7(), minutes=minutes)


# --- epics 6.6：暫存區（三道防線第 2 道） -----------------------------------------------------


@pytest.mark.parametrize(
    ("declared", "statuses"),
    [
        (False, ()),
        (False, (UploadStatus.IDENTIFYING,)),
        (False, (UploadStatus.IDENTIFYING, UploadStatus.FAILED)),
        (True, ()),
        (True, (UploadStatus.IDENTIFYING,)),
    ],
    ids=["received", "identifying", "failed", "declared-received", "declared-identifying"],
)
def test_a_tmp_file_left_61_minutes_is_deleted_and_an_unstored_item_expires(
    db: TestDatabase,
    database: Database,
    alice: MemberViewer,
    declared: bool,
    statuses: tuple[UploadStatus, ...],
) -> None:
    # epics 6.6：tmp/ 底下放滿 60 分鐘的檔案全部刪除；刪之前鎖住那一列重讀，received／identifying／
    # failed 而且 stored_at 是空的標成 expired。
    store = FakeObjectStore()
    item = _raw_item(database, alice, declared=declared, statuses=statuses)
    key = _put_tmp(store, item, minutes=61)
    prior = statuses[-1].value if statuses else "received"
    heartbeats = Heartbeats()

    result = _purge(database, store, heartbeats=heartbeats)

    assert key not in store.objects
    assert store.discards == [key]
    assert _status(db, item) == ("expired", prior, True)
    assert result.expired_unstored == 1
    assert heartbeats.sent == ["purge-tmp"]
    ((tmp_deleted,),) = app_sql(
        db, "SELECT tmp_deleted_at IS NOT NULL FROM upload_item WHERE id = %s", item
    )
    assert tmp_deleted is (not declared)


def test_a_tmp_file_of_a_stored_or_settled_item_is_deleted_without_changing_it(
    db: TestDatabase, database: Database, alice: MemberViewer
) -> None:
    # 已經搬好的（stored_at 有值）不標；已經讀完、不需要檔案的不受影響；找不到紀錄的照刪。
    store = FakeObjectStore()
    stored = _raw_item(database, alice, declared=True, stored=True)
    settled = _to_manual(database, store, alice, declared=False)
    nobody = uuid.uuid7()
    keys = [_put_tmp(store, item, minutes=61) for item in (stored, settled, nobody)]
    stored_copy = _put_stored(store, alice, stored, minutes=61)

    _purge(database, store)

    assert all(key not in store.objects for key in keys)
    assert _status(db, stored) == ("received", None, False)
    assert _status(db, settled) == ("needs_manual", "identifying", False)
    assert stored_copy in store.objects


def test_a_tmp_file_younger_than_60_minutes_is_kept(
    db: TestDatabase, database: Database, alice: MemberViewer
) -> None:
    store = FakeObjectStore()
    item = _raw_item(database, alice, declared=False)
    key = _put_tmp(store, item, minutes=59)

    _purge(database, store)

    assert key in store.objects
    assert store.discards == []
    assert _status(db, item) == ("received", None, False)


def test_a_tmp_file_goes_exactly_when_it_has_stayed_60_minutes(
    db: TestDatabase, database: Database, alice: MemberViewer
) -> None:
    # epics 6.6「放滿 60 分鐘」：剛好 60 分鐘的刪、差一微秒的不刪（固定的「現在」）。
    store = FakeObjectStore()
    item = _raw_item(database, alice, declared=False)
    key = _put_tmp(store, item, minutes=0)
    put_at = store.modified[key]

    _purge(database, store, at=put_at + 60 * MINUTE - timedelta(microseconds=1))
    assert key in store.objects
    assert _status(db, item) == ("received", None, False)

    _purge(database, store, at=put_at + 60 * MINUTE)
    assert key not in store.objects
    assert _status(db, item) == ("expired", "received", True)


def test_a_tmp_object_with_a_name_out_of_shape_is_deleted_after_60_minutes(
    database: Database, alice: MemberViewer
) -> None:
    # epics 6.6「tmp/ 底下放滿 60 分鐘的檔案全部刪除」：檔名不合格式的也刪（只經
    # discard_upload_tmp），還沒滿 60 分鐘的不刪；pdf/ 底下保存的 PDF 不受影響。日誌不帶那個鍵。
    store = FakeObjectStore()
    odd = [f"{PREFIX}tmp/odd-name-canary.pdf", f"{PREFIX}tmp/{uuid.uuid7()}", f"{PREFIX}tmp/a/b"]
    for key in odd:
        store.put(key, PDF, content_type="application/pdf")
        _age(store, key, 61)
    young = f"{PREFIX}tmp/young-odd.pdf"
    store.put(young, PDF, content_type="application/pdf")
    _age(store, young, 10)
    kept = _put_stored(store, alice, _to_manual(database, store, alice, declared=True), minutes=61)
    heartbeats = Heartbeats()

    with capture_logs() as logs:
        result = _purge(database, store, heartbeats=heartbeats)

    assert all(key not in store.objects for key in odd)
    assert sorted(store.discards) == sorted(odd)
    assert young in store.objects
    assert kept in store.objects
    assert store.deletes == []
    assert result.malformed == len(odd)
    assert result.tmp_deleted == len(odd)
    assert "odd-name-canary" not in repr(logs)
    assert heartbeats.sent == ["purge-tmp"]


def test_a_pending_multipart_upload_started_over_60_minutes_ago_is_aborted(
    database: Database,
) -> None:
    # epics 6.6：開始超過 60 分鐘、還沒完成的分段上傳一律中止；剛開始的不動。
    store = FakeObjectStore()
    old_key, young_key = tmp_key(uuid.uuid7()), tmp_key(uuid.uuid7())
    old = store.start_pending_upload(old_key, initiated=datetime.now(UTC) - 61 * MINUTE)
    young = store.start_pending_upload(young_key, initiated=datetime.now(UTC) - 10 * MINUTE)

    result = _purge(database, store)

    assert store.aborts == [(old_key, old)]
    assert list(store.pending_uploads) == [(young_key, young)]
    assert result.uploads_aborted == 1


def test_a_multipart_upload_started_exactly_60_minutes_ago_waits(database: Database) -> None:
    # epics 6.6「開始超過 60 分鐘」：剛好 60 分鐘的不中止、多一微秒的中止（固定的「現在」）。
    store = FakeObjectStore()
    started = datetime.now(UTC) - 2 * MINUTE
    key = tmp_key(uuid.uuid7())
    upload_id = store.start_pending_upload(key, initiated=started)

    _purge(database, store, at=started + 60 * MINUTE)
    assert store.aborts == []
    assert list(store.pending_uploads) == [(key, upload_id)]

    _purge(database, store, at=started + 60 * MINUTE + timedelta(microseconds=1))
    assert store.aborts == [(key, upload_id)]
    assert store.pending_uploads == {}


def test_a_multipart_upload_with_a_name_out_of_shape_is_aborted_too(database: Database) -> None:
    # epics 6.6「一律中止」：暫存區底下檔名不合格式的分段上傳也中止。
    store = FakeObjectStore()
    odd = f"{PREFIX}tmp/odd-name-canary.bin"
    upload_id = store.start_pending_upload(odd, initiated=datetime.now(UTC) - 61 * MINUTE)

    with capture_logs() as logs:
        result = _purge(database, store)

    assert store.aborts == [(odd, upload_id)]
    assert store.pending_uploads == {}
    assert (result.uploads_aborted, result.malformed) == (1, 1)
    assert "odd-name-canary" not in repr(logs)


def test_fr49_a_job_interrupted_midway_leaves_nothing_after_the_next_purge(
    db: TestDatabase, database: Database, alice: MemberViewer
) -> None:
    # FR-49 的驗收測試（第 2 道）：沒勾聲明的收好了、辨認工作真的開始了（改成 identifying、從暫存檔
    # 讀進第一段 64 KiB），讀到一半整個停掉（沒讀完、沒刪暫存檔）；60 分鐘後的下一次清理找不到
    # 檔案，項目標成 expired（不會永遠停在處理中）。
    store = FakeObjectStore()
    enqueue = Enqueued()
    made = batch(database, alice, declared=False, files=1)
    content = pdf_bytes(200_000)
    item = receive(database, setup_for(store, enqueue), alice, made.id, Chunks(content)).id
    assert enqueue.calls == [(IDENTIFY_UPLOAD.name, {"upload_item_id": item})]
    reads: list[str] = []
    target = _StopsAtTheSecondPiece()

    def interrupted(source: ObjectStore, key: str) -> PdfHead:
        reads.append(key)
        source.get_into(key, target)
        raise AssertionError("讀到第二段就該停掉")

    setup = IdentifySetup(config=CONFIG, object_store=store, read_head=interrupted, prefix=PREFIX)
    with pytest.raises(_Crash):
        identify_upload(SystemViewer(), database, setup, item)
    assert reads == [tmp_key(item)]
    assert 0 < target.received < len(content)
    assert _status(db, item) == ("identifying", "received", False)
    assert tmp_key(item) in store.objects

    _purge(database, store, later=61 * MINUTE)

    assert [key for key in store.objects if key.endswith(".pdf")] == []
    assert _status(db, item) == ("expired", "identifying", True)


class _StopsAtTheSecondPiece:
    """收下第一段、第二段一來就整個停掉（`_Crash`）：讀到一半。"""

    def __init__(self) -> None:
        self.received = 0

    def write(self, data: bytes) -> int:
        if self.received:
            raise _Crash
        self.received += len(data)
        return len(data)


def test_fr49_a_multipart_upload_interrupted_halfway_is_not_listed_after_the_purge(
    database: Database,
) -> None:
    # FR-49：收到一半就中斷的分段上傳（物件沒出現，只留分段），清理後列不到。
    store = FakeObjectStore()
    key = tmp_key(uuid.uuid7())
    store.start_pending_upload(key)
    assert store.list_pending_uploads(f"{PREFIX}tmp/") != []

    _purge(database, store, later=61 * MINUTE)

    assert store.list_pending_uploads(f"{PREFIX}tmp/") == []
    assert key not in store.objects


# --- epics 6.6：保留期 7 天 -------------------------------------------------------------------


def test_seven_days_without_confirming_releases_the_new_pdf_and_keeps_the_old(
    db: TestDatabase, database: Database, alice: MemberViewer
) -> None:
    # epics 6.6：7 天沒有確認，新的在儲存空間找不到、舊的還開得到，項目是 expired、上一個狀態是
    # replace_confirm（讀項目的端點是 PR 4；這裡讀資料庫裡 API 會回的兩欄）。
    store = FakeObjectStore()
    paper, old, new = _old_and_new(database, store, alice)
    six_days = _purge(database, store, later=timedelta(days=6, hours=23))
    assert six_days.expired_retention == 0
    assert stored_key(alice, new) in store.objects

    result = _purge(database, store, later=timedelta(days=7, minutes=1))

    assert result.expired_retention == 1
    assert stored_key(alice, new) not in store.objects
    assert _opens(db, store, alice, old)
    assert _pdf_files(db, alice) == [(paper, old)]
    assert _status(db, new) == ("expired", "replace_confirm", True)
    with database.transaction() as connection:
        found = find_upload_item(alice, connection, new)
    assert found is not None
    assert (found.status, found.prior_status) == (
        UploadStatus.EXPIRED,
        UploadStatus.REPLACE_CONFIRM,
    )


def test_a_failed_stored_pdf_expires_seven_days_after_its_last_failure(
    db: TestDatabase, database: Database, alice: MemberViewer
) -> None:
    # epics 6.6：勾了聲明、已保存的 failed 從「最後一次」失敗起算：重試後再失敗，從第一次失敗算的
    # 7 天到了也不過期；從第二次算滿 7 天才過期、放掉。
    store = FakeObjectStore()
    item = _to_status(database, store, alice, UploadStatus.FAILED, declared=True, read=False)
    ((first,),) = app_sql(db, "SELECT retention_started_at FROM upload_item WHERE id = %s", item)
    retry_upload_item(alice, database, _decide(store), item)
    assert change_upload_item_status(SystemViewer(), database, item, UploadStatus.FAILED)
    ((second,),) = app_sql(db, "SELECT retention_started_at FROM upload_item WHERE id = %s", item)
    assert second > first
    # 固定的「現在」：從第一次失敗算已經滿 7 天、從第二次算還差一微秒 → 不過期；剛好滿 7 天 → 過期。
    almost = second + timedelta(days=7) - timedelta(microseconds=1)
    assert almost >= first + timedelta(days=7)

    _purge(database, store, at=almost)
    assert _status(db, item)[0] == "failed"
    assert stored_key(alice, item) in store.objects

    _purge(database, store, at=second + timedelta(days=7))
    assert _status(db, item) == ("expired", "failed", True)
    assert stored_key(alice, item) not in store.objects


def test_replace_confirm_counts_from_when_it_started_waiting(
    db: TestDatabase, database: Database, alice: MemberViewer
) -> None:
    # epics 6.6：replace_confirm 從開始等確認起算，不是從收檔的時間。
    store = FakeObjectStore()
    _paper, _old, new = _old_and_new(database, store, alice)
    ((created, waiting),) = app_sql(
        db, "SELECT created_at, retention_started_at FROM upload_item WHERE id = %s", new
    )
    assert waiting > created
    # 固定的「現在」：從收檔算已經滿 7 天、從開始等確認算還差一微秒 → 不過期；剛好滿 7 天 → 過期。
    almost = waiting + timedelta(days=7) - timedelta(microseconds=1)
    assert almost >= created + timedelta(days=7)

    _purge(database, store, at=almost)
    assert _status(db, new)[0] == "replace_confirm"

    _purge(database, store, at=waiting + timedelta(days=7))
    assert _status(db, new)[0] == "expired"


def test_the_retention_days_come_from_the_config(
    db: TestDatabase, database: Database, alice: MemberViewer
) -> None:
    store = FakeObjectStore()
    item = _to_status(database, store, alice, UploadStatus.FAILED, declared=True, read=False)
    two_days = CONFIG.model_copy(update={"retention_days": 2})

    _purge(database, store, later=timedelta(days=2, minutes=1), config=two_days)

    assert _status(db, item)[0] == "expired"


def _now() -> datetime:
    return datetime.now(UTC)


@pytest.mark.parametrize("cutoff_after_start", [timedelta(days=30), -timedelta(hours=1)])
@pytest.mark.parametrize(
    ("declared", "stored", "statuses"),
    [
        (True, True, (UploadStatus.IDENTIFYING, UploadStatus.FAILED)),
        (False, False, (UploadStatus.IDENTIFYING, UploadStatus.FAILED)),
        (False, True, (UploadStatus.IDENTIFYING, UploadStatus.FAILED)),
        (True, False, (UploadStatus.IDENTIFYING, UploadStatus.FAILED)),
        (True, True, (UploadStatus.IDENTIFYING, UploadStatus.NEEDS_MANUAL)),
        (True, True, (UploadStatus.IDENTIFYING, UploadStatus.MISMATCH_CONFIRM)),
        (True, True, (UploadStatus.IDENTIFYING, UploadStatus.LOOKUP_DEFERRED)),
        (True, True, ()),
        (True, True, (UploadStatus.IDENTIFYING,)),
        (True, True, (UploadStatus.IDENTIFYING, UploadStatus.NEEDS_CONFIRM)),
        (True, True, (UploadStatus.IDENTIFYING, UploadStatus.REPLACE_CONFIRM)),
        (True, True, (UploadStatus.IDENTIFYING, UploadStatus.FAILED, UploadStatus.DECLINED)),
    ],
    ids=[
        "declared-failed",
        "undeclared-failed",
        "undeclared-stored-failed",
        "declared-unstored-failed",
        "needs_manual",
        "mismatch_confirm",
        "lookup_deferred",
        "received",
        "identifying",
        "needs_confirm",
        "replace_confirm",
        "released-with-retention-start",
    ],
)
def test_the_retention_query_and_the_rule_agree(
    db: TestDatabase,
    database: Database,
    alice: MemberViewer,
    declared: bool,
    stored: bool,
    statuses: tuple[UploadStatus, ...],
    cutoff_after_start: timedelta,
) -> None:
    # `list_upload_items_past_retention` 和 `domain/uploads.retention_expired` 是同一個條件：狀態、
    # 聲明、已保存、還沒放掉，以及起算時間和 cutoff 的比較（cutoff 在起算之前一小時的不算到）。
    if statuses[-1:] == (UploadStatus.REPLACE_CONFIRM,):
        # 等確認取代要有對到的論文（資料庫的檢查），照真的路做出來。
        _paper, _old, item = _old_and_new(database, FakeObjectStore(), alice)
    else:
        item = _raw_item(database, alice, declared=declared, stored=stored, statuses=statuses)
    if statuses[-1:] == (UploadStatus.DECLINED,):
        ((started, released),) = app_sql(
            db,
            "SELECT retention_started_at IS NOT NULL, released_at IS NOT NULL FROM upload_item"
            " WHERE id = %s",
            item,
        )
        assert started
        assert released
    cutoff = _now() + cutoff_after_start
    with database.transaction() as connection:
        listed = [
            found.id
            for found in list_upload_items_past_retention(
                SystemViewer(), connection, cutoff=cutoff, limit=10
            )
        ]
        state = find_upload_item_state(SystemViewer(), connection, item, lock=False)
        current = find_upload_item(SystemViewer(), connection, item)
    assert state is not None
    assert current is not None
    expected = retention_expired(current, declared=state.declared, cutoff=cutoff)
    assert (item in listed) is expected
    final = statuses[-1] if statuses else UploadStatus.RECEIVED
    assert expected is (
        cutoff_after_start > timedelta(0)
        and (
            final is UploadStatus.REPLACE_CONFIRM
            or (final is UploadStatus.FAILED and declared and stored)
        )
    )


def test_the_retention_query_counts_from_the_retention_start_not_the_upload_time(
    db: TestDatabase, database: Database, alice: MemberViewer
) -> None:
    # 查詢只看 retention_started_at：收檔（created_at）是 30 天前、上一次失敗是剛剛的，cutoff 落在
    # 兩者之間 → 查詢不列、規則也說沒到。（準備資料：把收檔時間往前調。）
    item = _raw_item(
        database,
        alice,
        declared=True,
        stored=True,
        statuses=(UploadStatus.IDENTIFYING, UploadStatus.FAILED),
    )
    app_sql(
        db,
        "UPDATE upload_item SET created_at = created_at - interval '30 days' WHERE id = %s",
        item,
    )
    cutoff = _now() - timedelta(days=1)
    with database.transaction() as connection:
        listed = list_upload_items_past_retention(
            SystemViewer(), connection, cutoff=cutoff, limit=10
        )
        current = find_upload_item(SystemViewer(), connection, item)
    assert current is not None
    assert current.created_at < cutoff < (current.retention_started_at or cutoff)
    assert [found.id for found in listed] == []
    assert not retention_expired(current, declared=True, cutoff=cutoff)


# --- 一筆紀錄一個檔多出來的測試情境（ADR-0013）第 2～11 列 -------------------------------------


def _released_with_object(
    database: Database, store: FakeObjectStore, owner: MemberViewer, *, minutes: float
) -> tuple[uuid.UUID, str]:
    """項目已經放掉（不加入）、物件還在（交易完成、放掉之前當掉）。"""
    item = _to_manual(database, store, owner, declared=True)
    assert change_upload_item_status(SystemViewer(), database, item, UploadStatus.DECLINED)
    key = stored_key(owner, item)
    _age(store, key, minutes)
    return item, key


def test_row2_a_released_item_whose_object_stayed_61_minutes_is_cleaned(
    database: Database, alice: MemberViewer
) -> None:
    # 「項目已經放掉、物件還在，物件放了 61 分鐘」→ 這一輪補刪清掉。
    store = FakeObjectStore()
    _item_id, key = _released_with_object(database, store, alice, minutes=61)

    result = _purge(database, store)

    assert key not in store.objects
    assert store.deletes == [key]
    assert result.pdfs_released == 1


def test_row3_an_object_left_only_10_minutes_waits_for_a_later_round(
    database: Database, alice: MemberViewer
) -> None:
    # 「同上，物件只放了 10 分鐘」→ 這一輪不清；滿 60 分鐘之後的那一輪清掉。
    store = FakeObjectStore()
    _item_id, key = _released_with_object(database, store, alice, minutes=10)

    _purge(database, store)
    assert key in store.objects
    assert store.deletes == []

    _purge(database, store, later=51 * MINUTE)
    assert key not in store.objects


def test_row4_a_received_item_copied_but_not_yet_recorded_is_not_cleaned(
    db: TestDatabase, database: Database, alice: MemberViewer
) -> None:
    # 「項目是 received、物件已經複製進 pdf/、stored_at 還是空的，物件放了 61 分鐘」→ 不清（紀錄還沒
    # 放掉）。這裡只看 pdf/ 補刪那一道：暫存檔不在（暫存區那一道另有測試）。
    store = FakeObjectStore()
    item = _raw_item(database, alice, declared=True)
    key = _put_stored(store, alice, item, minutes=61)

    result = _purge(database, store)

    assert key in store.objects
    assert store.deletes == []
    assert result.unwanted_pdfs == 0
    assert _status(db, item) == ("received", None, False)


def test_row5_an_object_a_live_pdf_file_points_to_is_never_cleaned(
    database: Database, alice: MemberViewer
) -> None:
    # 「pdf_file 還沒刪，物件放了一年」→ 不清。
    store = FakeObjectStore()
    _tracked(database, "10.1/purge-kept")
    item = _item(database, store, alice, declared=True, doi="10.1/purge-kept")
    assert _match(database, _setup(store, FakeLookup()), item) is MatchOutcome.MATCHED
    key = stored_key(alice, item)

    _purge(database, store, later=timedelta(days=366))

    assert key in store.objects
    assert store.deletes == []


@pytest.mark.parametrize(("count", "cleaned"), [(25, False), (21, False), (20, True)])
def test_row6_too_many_unwanted_objects_cleans_none_and_sends_no_heartbeat(
    database: Database, alice: MemberViewer, count: int, cleaned: bool
) -> None:
    # 「pdf/ 底下有 25 個沒人要的物件」→ 一個都不清；寫錯誤日誌、這一輪不送心跳。上限 20 個（含）
    # 以內照清。
    store = FakeObjectStore()
    keys = [_orphan(store, alice) for _ in range(count)]
    heartbeats = Heartbeats()

    with capture_logs() as logs:
        result = _purge(database, store, heartbeats=heartbeats)

    errors = [log for log in logs if log["log_level"] == "error"]
    if cleaned:
        assert all(key not in store.objects for key in keys)
        assert heartbeats.sent == ["purge-tmp"]
        assert errors == []
    else:
        assert all(key in store.objects for key in keys)
        assert store.deletes == []
        assert heartbeats.sent == []
        assert result.refused
        assert [log.get("count") for log in errors] == [count]


def test_row7_objects_with_a_name_out_of_shape_are_kept_with_a_warning(
    database: Database, alice: MemberViewer
) -> None:
    # 「pdf/ 底下有檔名不合格式的物件」→ 不清，記警告（警告裡不帶那個鍵）。tmp/ 底下不合格式的照刪
    # （epics「全部刪除」），另一條測試。
    store = FakeObjectStore()
    owner, item = str(alice.member_id), str(uuid.uuid7())
    odd = [
        f"{PREFIX}pdf/not-a-uuid.pdf",
        f"{PREFIX}pdf/{owner}/{item}.txt",
        f"{PREFIX}pdf/{owner.upper()}/{item}.pdf",
        f"{PREFIX}pdf/{owner}/{item}/extra.pdf",
        f"{PREFIX}pdf/{owner}/odd-name-canary.pdf",
    ]
    for key in odd:
        store.put(key, PDF, content_type="application/pdf")
        _age(store, key, 120)
    heartbeats = Heartbeats()

    with capture_logs() as logs:
        result = _purge(database, store, heartbeats=heartbeats)

    assert all(key in store.objects for key in odd)
    assert store.deletes == []
    assert store.discards == []
    assert result.malformed == len(odd)
    warnings = [log for log in logs if log["log_level"] == "warning"]
    assert len(warnings) == len(odd)
    assert "odd-name-canary" not in repr(logs)
    assert heartbeats.sent == ["purge-tmp"]


def test_row8_when_the_database_cannot_be_reached_nothing_is_cleaned(
    database: Database, db: TestDatabase, alice: MemberViewer
) -> None:
    # 「查資料庫失敗」→ 這一輪什麼都不清（暫存區、保留期、補刪都要先查資料庫）。
    store = FakeObjectStore()
    item, key = _released_with_object(database, store, alice, minutes=61)
    tmp = _put_tmp(store, uuid.uuid7(), minutes=61)
    broken = Database("postgresql://radar_app@127.0.0.1:1/radar_none", connect_timeout=2)
    heartbeats = Heartbeats()

    with pytest.raises(OperationalError):
        _purge(broken, store, heartbeats=heartbeats)

    assert key in store.objects
    assert tmp in store.objects
    assert store.deletes == []
    assert store.discards == []
    assert heartbeats.sent == []
    assert _status(db, item)[0] == "declined"


def test_row8_a_failure_while_asking_who_still_wants_the_objects_cleans_none(
    database: Database, alice: MemberViewer, monkeypatch: pytest.MonkeyPatch
) -> None:
    # 同上，查到一半才失敗：「還有沒有人要」是一個交易裡問完才開始刪，前面問過的也不刪。
    store = FakeObjectStore()
    keys = [_orphan(store, alice) for _ in range(3)]
    real = find_object_wanted
    asked: list[uuid.UUID] = []

    def failing(viewer: Any, connection: Any, object_id: uuid.UUID) -> bool:
        asked.append(object_id)
        if len(asked) == 3:
            raise RuntimeError("資料庫斷線")
        return real(viewer, connection, object_id)

    monkeypatch.setattr(upload_purge, "find_object_wanted", failing)
    heartbeats = Heartbeats()

    with pytest.raises(RuntimeError, match="資料庫斷線"):
        _purge(database, store, heartbeats=heartbeats)

    assert all(key in store.objects for key in keys)
    assert store.deletes == []
    assert heartbeats.sent == []


def test_row9_a_purge_while_re_storing_expires_the_item_and_drops_the_copy(
    db: TestDatabase, database: Database, alice: MemberViewer
) -> None:
    # 「補搬的同時，清暫存檔的工作把項目標成 expired」→ stored_at 不會被填上；補搬複製進去的那個物件
    # 被刪掉。補搬讀好來源、還沒寫出目標的那一刻跑完一輪清理（清理放掉 pdf/ 那一份時它還不在），
    # 之後才寫出目標：證明是 store_declared_upload 自己發現已經放掉、刪掉剛複製的那一份。
    item = _raw_item(database, alice, declared=True)
    results: list[PurgeResult] = []

    class PurgeDuringCopy(FakeObjectStore):
        def copy(self, source: str, target: str) -> None:
            if source not in self.objects:
                raise ObjectNotFoundError(source)
            data = self.objects[source]
            if not results:
                results.append(_purge(database, self))
                assert target not in self.objects
            self.copies.append((source, target))
            self.objects[target] = data
            self.content_types[target] = "application/pdf"
            self.modified[target] = self.clock()

    store = PurgeDuringCopy()
    _put_tmp(store, item, minutes=61)

    outcome = store_declared_upload(SystemViewer(), database, store, prefix=PREFIX, item_id=item)

    assert outcome is StoreOutcome.RELEASED
    assert results[0].expired_unstored == 1
    assert store.copies == [(tmp_key(item), stored_key(alice, item))]
    assert store.deletes.count(stored_key(alice, item)) == 2  # 清理放掉不在的一次、補搬自己刪一次
    ((stored_at,),) = app_sql(db, "SELECT stored_at FROM upload_item WHERE id = %s", item)
    assert stored_at is None
    assert _status(db, item) == ("expired", "received", True)
    assert stored_key(alice, item) not in store.objects
    assert tmp_key(item) not in store.objects


def test_a_copy_left_by_a_crash_before_recording_goes_in_the_same_round_as_its_tmp(
    db: TestDatabase, database: Database, alice: MemberViewer
) -> None:
    # 勾了聲明、收下之後補搬：複製進 pdf/ 之後、記 stored_at 之前整個停掉。暫存檔放滿 61 分鐘，
    # 那一份複製才放了 10 分鐘（pdf/ 補刪那一道還不會清）：清暫存區那一步標成 expired 的同時就
    # 放掉它，不用等下一輪。
    store = FakeObjectStore()
    item = _raw_item(database, alice, declared=True)
    tmp = _put_tmp(store, item, minutes=61)
    copy = _put_stored(store, alice, item, minutes=10)

    result = _purge(database, store)

    assert _status(db, item) == ("expired", "received", True)
    assert tmp not in store.objects
    assert copy not in store.objects
    assert result.unwanted_pdfs == 0
    assert result.errors == 0


def test_row10_releasing_the_same_object_twice_is_not_an_error(
    database: Database, alice: MemberViewer
) -> None:
    # 「對同一個物件編號呼叫兩次放掉（物件已經不在）」→ 第二次不算錯。
    store = FakeObjectStore()
    item, key = _released_with_object(database, store, alice, minutes=61)

    for _ in range(2):
        assert release_stored_pdf(
            database, store, prefix=PREFIX, owner_id=alice.member_id, object_id=item
        )
    assert key not in store.objects
    assert _purge(database, store).errors == 0


def test_row11_a_released_record_cannot_be_turned_back(
    db: TestDatabase, database: Database, alice: MemberViewer
) -> None:
    # 「紀錄已經放掉之後，想再把它改回還沒放掉」→ 狀態函式拒絕（清理標成的 expired 也一樣）。
    store = FakeObjectStore()
    item = _raw_item(database, alice, declared=False)
    _put_tmp(store, item, minutes=61)
    _purge(database, store)
    assert _status(db, item) == ("expired", "received", True)

    for target in UploadStatus:
        with pytest.raises(InvalidUploadTransitionError):
            change_upload_item_status(SystemViewer(), database, item, target)
    with pytest.raises(psycopg.errors.CheckViolation, match="released_at 填了不能清空"):
        app_sql(db, "UPDATE upload_item SET released_at = NULL WHERE id = %s", item)
    assert _status(db, item) == ("expired", "received", True)


# --- 上一輪的已知限制：確認取代之後、放掉舊的之前當掉 ------------------------------------------


def test_an_old_pdf_left_by_a_crash_after_replacing_is_cleaned_by_the_purge(
    db: TestDatabase,
    database: Database,
    alice: MemberViewer,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # epic-6e 的已知限制：舊的物件在交易完成後才刪；中途當掉、成員也沒再按的話，留到 6.6 補刪。
    store = FakeObjectStore()
    paper, old, new = _old_and_new(database, store, alice)

    def crashed(*_args: Any, **_kwargs: Any) -> bool:
        raise RuntimeError("放掉之前當掉")

    with monkeypatch.context() as patched:
        patched.setattr(upload_service, "release_stored_pdf", crashed)
        assert confirm_upload_replace(alice, database, _decide(store), new).status is (
            UploadStatus.MATCHED
        )
    old_key = stored_key(alice, old)
    assert old_key in store.objects
    assert _pdf_files(db, alice) == [(paper, new)]

    _purge(database, store, later=61 * MINUTE)

    assert old_key not in store.objects
    assert _opens(db, store, alice, new)


# --- 試用環境與量測環境的前綴互相看不到 -------------------------------------------------------


@pytest.mark.parametrize(("cleaned", "other"), [("", "bench/"), ("bench/", "")])
def test_the_trial_purge_never_sees_bench_objects_and_the_bench_purge_never_sees_trial_ones(
    database: Database, alice: MemberViewer, cleaned: str, other: str
) -> None:
    # epics 6.6：只列設定的前綴底下的 tmp/ 與 pdf/。每個方向各用一個乾淨的物件儲存：兩邊各放一個放了
    # 很久、沒有紀錄的暫存檔、保存的 PDF、檔名不合格式的暫存物件與沒完成的分段上傳；清其中一邊，
    # 另一邊的全部還在。
    store = FakeObjectStore()
    old = datetime.now(UTC) - timedelta(days=2)
    planted: dict[str, list[str]] = {}
    uploads: dict[str, tuple[str, str]] = {}
    for prefix in ("", "bench/"):
        tmp = upload_tmp_key(uuid.uuid7(), prefix=prefix)
        pdf = stored_pdf_key(alice.member_id, uuid.uuid7(), prefix=prefix)
        odd = f"{upload_tmp_key(uuid.uuid7(), prefix=prefix)}.odd"
        for key in (tmp, pdf, odd):
            store.put(key, PDF, content_type="application/pdf")
            store.modified[key] = old
        pending = upload_tmp_key(uuid.uuid7(), prefix=prefix)
        uploads[prefix] = (pending, store.start_pending_upload(pending, initiated=old))
        planted[prefix] = [tmp, pdf, odd]

    _purge(database, store, prefix=cleaned)

    assert all(key not in store.objects for key in planted[cleaned])
    assert all(key in store.objects for key in planted[other])
    assert list(store.pending_uploads) == [uploads[other]]
    assert store.aborts == [uploads[cleaned]]
    assert store.listings == [f"{cleaned}pdf/", f"{cleaned}tmp/", f"{cleaned}tmp/"]
    assert set(store.discards) | set(store.deletes) == set(planted[cleaned])


# --- 心跳、刪不掉、日誌 -----------------------------------------------------------------------


def test_an_object_that_cannot_be_deleted_is_counted_and_skips_the_heartbeat(
    database: Database, alice: MemberViewer
) -> None:
    # 物件儲存暫時出錯：只記錯誤類別、接著做下一個；這一輪不送心跳。下一輪照常補上。
    bad = _orphan_key(alice)

    class FlakyStore(FakeObjectStore):
        failing: bool = True

        def delete(self, key: str) -> None:
            if key == bad and self.failing:
                raise TimeoutError("暫時連不上")
            super().delete(key)

    store = FlakyStore()
    store.put(bad, PDF, content_type="application/pdf")
    _age(store, bad, 61)
    good = _orphan(store, alice)
    heartbeats = Heartbeats()

    with capture_logs() as logs:
        result = _purge(database, store, heartbeats=heartbeats)

    assert result.errors == 1
    assert bad in store.objects
    assert good not in store.objects
    assert heartbeats.sent == []
    assert [log.get("error_type") for log in logs if log["log_level"] == "warning"] == [
        "TimeoutError"
    ]

    store.failing = False
    _purge(database, store, heartbeats=heartbeats)
    assert bad not in store.objects
    assert heartbeats.sent == ["purge-tmp"]


def _orphan_key(owner: MemberViewer) -> str:
    return stored_pdf_key(owner.member_id, uuid.uuid7(), prefix=PREFIX)


def test_the_logs_never_carry_a_filename(
    db: TestDatabase, database: Database, alice: MemberViewer, bob: MemberViewer
) -> None:
    # 暫存區、保留期、補刪三步的項目都帶金絲雀檔名；三步的清理日誌真的有攔到，裡面都沒有檔名。
    store = FakeObjectStore()
    undeclared = _raw_item(database, alice, declared=False)
    _put_tmp(store, undeclared, minutes=61)
    _paper, _old, new = _old_and_new(database, store, bob)
    released, _ = _released_with_object(database, store, alice, minutes=61)
    names = app_sql(
        db,
        "SELECT original_filename FROM upload_item WHERE id = ANY(%s)",
        [undeclared, new, released],
    )
    assert len(names) == 3
    assert all(FILENAME_CANARY in name for (name,) in names)

    with capture_logs() as logs:
        result = _purge(database, store, later=timedelta(days=8))

    assert result.expired_unstored == 1
    assert result.expired_retention == 1
    assert result.pdfs_released == 1
    events = {(log["event"], log.get("upload_item_id") or log.get("object_id")) for log in logs}
    assert ("清理：暫存檔放太久、也還沒搬好，標成過期", str(undeclared)) in events
    assert ("清理：保留期到了，標成過期", str(new)) in events
    assert ("保存的 PDF 已刪除", str(released)) in events
    assert FILENAME_CANARY not in repr(logs)
    assert _status_of(database, new) is UploadStatus.EXPIRED


def _status_of(database: Database, item: uuid.UUID) -> UploadStatus | None:
    with database.transaction() as connection:
        state = find_upload_item_state(SystemViewer(), connection, item, lock=False)
    return None if state is None else state.status


# --- 清理中途當掉再跑 -------------------------------------------------------------------------


class _Crash(BaseException):
    """模擬行程在那一步之後整個停掉（不是 `Exception`：清理裡「刪不掉只記錯誤」的 except
    接不到）。"""


@dataclass
class _Scene:
    undeclared: uuid.UUID
    failed: uuid.UUID
    released: uuid.UUID
    kept: uuid.UUID
    orphan: str


def _scene(database: Database, store: FakeObjectStore, owner: MemberViewer) -> _Scene:
    """暫存檔放太久的沒勾聲明項目、保留期到了的處理失敗、放掉了物件還在的、還有人要的、沒有紀錄的。"""
    undeclared = _raw_item(database, owner, declared=False)
    _put_tmp(store, undeclared, minutes=24 * 60 * 8)
    failed = _to_status(database, store, owner, UploadStatus.FAILED, declared=True, read=False)
    released, _ = _released_with_object(database, store, owner, minutes=61)
    kept = _to_manual(database, store, owner, declared=True)
    orphan = _orphan(store, owner)
    return _Scene(undeclared, failed, released, kept, orphan)


def _outcome(db: TestDatabase, store: FakeObjectStore) -> tuple[Any, ...]:
    rows = app_sql(
        db,
        "SELECT id, status, prior_status, released_at IS NOT NULL, tmp_deleted_at IS NOT NULL,"
        " stored_at IS NOT NULL FROM upload_item ORDER BY id",
    )
    return (rows, sorted(store.objects))


@pytest.mark.parametrize(
    ("name", "on_call"),
    [
        ("mark_upload_tmp_for_purge", 1),
        ("discard_upload_tmp", 1),
        ("expire_retained_upload_item", 1),
        ("release_stored_pdf", 1),
        ("release_stored_pdf", 2),
        ("find_object_wanted", 1),
    ],
)
def test_a_purge_that_stops_midway_and_runs_again_ends_the_same(
    db: TestDatabase,
    database: Database,
    alice: MemberViewer,
    monkeypatch: pytest.MonkeyPatch,
    name: str,
    on_call: int,
) -> None:
    store = FakeObjectStore()
    scene = _scene(database, store, alice)
    real = getattr(upload_purge, name)
    calls: list[None] = []

    def crashed(*args: Any, **kwargs: Any) -> Any:
        found = real(*args, **kwargs)
        calls.append(None)
        if len(calls) == on_call:
            raise _Crash
        return found

    with monkeypatch.context() as patched:
        patched.setattr(upload_purge, name, crashed)
        with pytest.raises(_Crash):
            _purge(database, store, later=timedelta(days=8))

    rerun = _purge(database, store, later=timedelta(days=8))
    after = _outcome(db, store)
    again = _purge(database, store, later=timedelta(days=8))

    assert rerun.healthy
    assert again.healthy
    assert _outcome(db, store) == after
    assert _status(db, scene.undeclared) == ("expired", "received", True)
    assert _status(db, scene.failed) == ("expired", "failed", True)
    assert _status(db, scene.kept) == ("needs_manual", "identifying", False)
    ((tmp_deleted,),) = app_sql(
        db, "SELECT tmp_deleted_at IS NOT NULL FROM upload_item WHERE id = %s", scene.undeclared
    )
    assert tmp_deleted
    assert sorted(store.objects) == [stored_key(alice, scene.kept)]
    assert again.tmp_deleted == again.expired_retention == again.pdfs_released == 0


def test_a_purge_without_a_crash_ends_like_the_rerun(
    db: TestDatabase, database: Database, alice: MemberViewer
) -> None:
    # 對照組：沒有當掉的一輪，結果和上面每一種「當掉再跑」相同。
    store = FakeObjectStore()
    scene = _scene(database, store, alice)

    first = _purge(database, store, later=timedelta(days=8))

    assert (first.expired_unstored, first.expired_retention, first.tmp_deleted) == (1, 1, 1)
    assert first.pdfs_released == 2  # 放掉了物件還在的、沒有紀錄的（保留期那一份在第 3 步就放掉）
    assert sorted(store.objects) == [stored_key(alice, scene.kept)]
    assert _status(db, scene.failed) == ("expired", "failed", True)


# --- 和成員同時按：重試、不加入、確認取代 -----------------------------------------------------


def _purge_in_thread(
    database: Database, store: FakeObjectStore, later: timedelta
) -> Callable[[], PurgeResult]:
    return lambda: _purge(database, store, later=later)


@pytest.mark.parametrize("first", ["purge", "retry"])
def test_a_retry_and_the_tmp_purge_on_the_same_item_do_one_then_the_other(
    db: TestDatabase,
    database: Database,
    alice: MemberViewer,
    monkeypatch: pytest.MonkeyPatch,
    first: str,
) -> None:
    # 沒勾聲明、處理失敗、暫存檔放了 61 分鐘：成員按「重試」的同時清理在跑。兩邊照同一個順序拿鎖
    # （配額鎖 → 項目那一列），後到的真的在等（pg_locks）。先清理：重試回狀態變了；先重試：重試
    # 成功，清理接著看到 identifying 而 stored_at 空的，一樣標成 expired。兩種最後暫存檔都不在。
    store = FakeObjectStore()
    item = _to_status(database, store, alice, UploadStatus.FAILED, declared=False, read=False)
    key = _put_tmp(store, item, minutes=61)
    enqueue = Enqueued()
    retry = lambda: retry_upload_item(alice, database, _decide(store, enqueue), item)  # noqa: E731
    purge = _purge_in_thread(database, store, timedelta(0))
    first_call, second_call, hook = (
        (purge, retry, "update_upload_item_status")
        if first == "purge"
        else (retry, purge, "_change_locked")
    )
    _results, errors, worker = _while_holding_the_quota_lock(
        monkeypatch, db, alice, hook, second_call
    )

    try:
        first_result = first_call()
    finally:
        worker.join(timeout=60)

    assert not worker.is_alive()
    assert key not in store.objects
    assert _status(db, item) == ("expired", "identifying" if first == "retry" else "failed", True)
    if first == "purge":
        assert [type(error) for error in errors] == [UploadItemStatusChangedError]
        assert enqueue.calls == []
    else:
        assert getattr(first_result, "status", None) is UploadStatus.IDENTIFYING
        assert errors == []
        assert enqueue.calls == [(IDENTIFY_UPLOAD.name, {"upload_item_id": item})]


@pytest.mark.parametrize("first", ["purge", "decline"])
def test_declining_and_the_retention_purge_on_the_same_item_do_only_one(
    db: TestDatabase,
    database: Database,
    alice: MemberViewer,
    monkeypatch: pytest.MonkeyPatch,
    first: str,
) -> None:
    # 勾了聲明、處理失敗、保留期到了：成員按「刪除」（不加入同一個端點）的同時清理在跑。只有先
    # 拿到鎖的那一邊改狀態；PDF 一樣放掉、沒有錯誤。
    store = FakeObjectStore()
    item = _to_status(database, store, alice, UploadStatus.FAILED, declared=True, read=False)
    later = timedelta(days=7, minutes=1)
    decline = lambda: decline_upload_items(alice, database, _decide(store), [item])  # noqa: E731
    purge = _purge_in_thread(database, store, later)
    first_call, second_call, hook = (
        (purge, decline, "update_upload_item_status")
        if first == "purge"
        else (decline, purge, "_change_locked")
    )
    results, errors, worker = _while_holding_the_quota_lock(
        monkeypatch, db, alice, hook, second_call
    )

    try:
        first_result = first_call()
    finally:
        worker.join(timeout=60)

    assert not worker.is_alive()
    assert errors == []
    assert stored_key(alice, item) not in store.objects
    if first == "purge":
        assert _status(db, item) == ("expired", "failed", True)
        assert results == [[]]
    else:
        assert _status(db, item) == ("declined", "failed", True)
        assert first_result == [UploadDecision(item, UploadStatus.DECLINED, UploadStatus.FAILED)]
        assert [getattr(result, "expired_retention", None) for result in results] == [0]


@pytest.mark.parametrize("first", ["purge", "confirm"])
def test_confirming_a_replace_and_the_retention_purge_do_only_one(
    db: TestDatabase,
    database: Database,
    alice: MemberViewer,
    monkeypatch: pytest.MonkeyPatch,
    first: str,
) -> None:
    # 等確認取代滿 7 天的那一刻成員按「確認取代」。先清理：新的放掉、確認回狀態變了、舊的照樣
    # 開得到；先確認：換掉、清理不動（新的照樣開得到）。
    store = FakeObjectStore()
    paper, old, new = _old_and_new(database, store, alice)
    later = timedelta(days=7, minutes=1)
    confirm = lambda: confirm_upload_replace(alice, database, _decide(store), new)  # noqa: E731
    purge = _purge_in_thread(database, store, later)
    first_call, second_call, hook = (
        (purge, confirm, "update_upload_item_status")
        if first == "purge"
        else (confirm, purge, "find_live_pdf_file")
    )
    _results, errors, worker = _while_holding_the_quota_lock(
        monkeypatch, db, alice, hook, second_call
    )

    try:
        first_call()
    finally:
        worker.join(timeout=60)

    assert not worker.is_alive()
    if first == "purge":
        assert [type(error) for error in errors] == [UploadItemStatusChangedError]
        assert _status(db, new) == ("expired", "replace_confirm", True)
        assert stored_key(alice, new) not in store.objects
        assert _opens(db, store, alice, old)
        assert _pdf_files(db, alice) == [(paper, old)]
    else:
        assert errors == []
        assert _status(db, new) == ("matched", "replace_confirm", True)
        assert _opens(db, store, alice, new)
        assert stored_key(alice, old) not in store.objects
        assert _pdf_files(db, alice) == [(paper, new)]


def test_the_purge_waits_for_the_same_owner_lock_the_member_holds(
    db: TestDatabase, database: Database, alice: MemberViewer
) -> None:
    # 鎖的順序：清理先拿上傳者的配額鎖（和成員的決定同一把）才鎖項目那一列。另一個交易拿著那把鎖時，
    # 清理真的在等、沒有改任何東西；放掉之後清理才做完。
    store = FakeObjectStore()
    item = _raw_item(database, alice, declared=False)
    _put_tmp(store, item, minutes=61)
    key = upload_owner_lock_key(alice.member_id)
    done: list[PurgeResult] = []
    holding = threading.Event()
    release = threading.Event()

    def hold() -> None:
        with database.transaction() as connection:
            Database.transaction_lock(connection, key)
            holding.set()
            release.wait(timeout=60)

    holder = threading.Thread(target=hold)
    holder.start()
    worker = threading.Thread(target=lambda: done.append(_purge(database, store)))
    try:
        assert holding.wait(timeout=30)
        worker.start()
        deadline = time.monotonic() + 30
        while not _waiting_for_advisory(db, key):
            assert time.monotonic() < deadline, "清理沒有在等配額鎖"
            time.sleep(0.01)
        assert _status(db, item) == ("received", None, False)
        assert tmp_key(item) in store.objects
    finally:
        release.set()
        holder.join(timeout=60)
        if worker.ident is not None:
            worker.join(timeout=60)

    assert not holder.is_alive(), "持鎖的執行緒沒有結束"
    assert not worker.is_alive(), "清理的執行緒沒有結束"
    assert done
    assert done[0].expired_unstored == 1
    assert _status(db, item) == ("expired", "received", True)


# --- 審查後：資料庫中途出錯、一項的狀態改不了（P1） ---------------------------------------------


@dataclass
class _Events:
    """資料庫交易與物件儲存的改動，照發生的順序。"""

    seen: list[str] = field(default_factory=list)


class _RecordingStore(FakeObjectStore):
    """刪、中止都記進 `events`（和資料庫的交易排在同一條時間線上）。"""

    def __init__(self, events: _Events) -> None:
        super().__init__()
        self.events = events

    def delete(self, key: str) -> None:
        self.events.seen.append("delete")
        super().delete(key)

    def discard_tmp(self, key: str) -> None:
        self.events.seen.append("discard")
        super().discard_tmp(key)

    def discard_tmp_leftover(self, key: str) -> None:
        self.events.seen.append("discard")
        super().discard_tmp_leftover(key)

    def abort_pending_upload(self, key: str, upload_id: str) -> None:
        self.events.seen.append("abort")
        super().abort_pending_upload(key, upload_id)


class _FailingDatabase(Database):
    """第 `fail_on` 個交易（含之後的）開不起來：像是資料庫在這一輪中途斷線。"""

    def __init__(self, url: str, events: _Events, fail_on: int) -> None:
        super().__init__(url, connect_timeout=5, pool_size=6)
        self.events = events
        self.fail_on = fail_on
        self.calls = 0

    @contextmanager
    def transaction(self) -> Iterator[Connection]:
        self.calls += 1
        self.events.seen.append("db")
        if self.calls >= self.fail_on:
            raise OperationalError("SELECT 1", {}, Exception("測試：資料庫斷線"))
        with super().transaction() as connection:
            yield connection


@dataclass
class _MixedRound:
    undeclared: uuid.UUID
    declared: uuid.UUID
    retained: uuid.UUID
    kept: uuid.UUID
    orphan: str
    pending: tuple[str, str]


def _mixed_round(database: Database, store: FakeObjectStore, owner: MemberViewer) -> _MixedRound:
    """同一輪有：沒勾聲明的暫存檔、勾了聲明的暫存檔與複製好的那一份、沒完成的分段上傳、保留期到了的
    處理失敗、還有人要的、沒有紀錄的（清理用 8 天後的時間跑）。"""
    undeclared = _raw_item(database, owner, declared=False)
    _put_tmp(store, undeclared, minutes=24 * 60 * 8)
    declared = _raw_item(database, owner, declared=True)
    _put_tmp(store, declared, minutes=24 * 60 * 8)
    _put_stored(store, owner, declared, minutes=24 * 60 * 8)
    pending_key = tmp_key(uuid.uuid7())
    pending = (pending_key, store.start_pending_upload(pending_key))
    retained = _to_status(database, store, owner, UploadStatus.FAILED, declared=True, read=False)
    kept = _to_manual(database, store, owner, declared=True)
    orphan = _orphan(store, owner)
    return _MixedRound(undeclared, declared, retained, kept, orphan, pending)


@pytest.mark.parametrize("fail_on", range(1, 11))
def test_a_database_failure_midway_stops_the_round_at_once(
    db: TestDatabase, alice: MemberViewer, fail_on: int
) -> None:
    # Codex 1：資料庫在這一輪的第 N 個交易斷線（第二次查詢、刪過一些之後……）→ 立刻停：斷線之後沒有
    # 任何刪除或中止、不送心跳、寫錯誤日誌（只有錯誤類別）；還有人要的都在。連好之後重跑，結果和
    # 沒斷過的一輪一樣。
    events = _Events()
    store = _RecordingStore(events)
    healthy = Database(db.app_url, connect_timeout=5, pool_size=6)
    scene = _mixed_round(healthy, store, alice)
    broken = _FailingDatabase(db.app_url, events, fail_on)
    heartbeats = Heartbeats()

    with capture_logs() as logs, pytest.raises(OperationalError):
        _purge(broken, store, later=timedelta(days=8), heartbeats=heartbeats)

    assert events.seen[-1] == "db"
    assert events.seen.count("db") == fail_on
    assert heartbeats.sent == []
    errors = [log for log in logs if log["log_level"] == "error"]
    assert [log.get("error_type") for log in errors] == ["OperationalError"]
    assert FILENAME_CANARY not in repr(logs)
    assert stored_key(alice, scene.kept) in store.objects
    if fail_on <= 2:
        # 第 0 步（數 pdf/ 沒人要的）與第一個暫存檔的讀都還沒成：什麼都沒刪。
        assert "delete" not in events.seen
        assert "discard" not in events.seen
    # 分段上傳在第 2 步（不查資料庫）：斷線在它之前就沒中止，之後才斷的已經中止過。
    assert (scene.pending in store.pending_uploads) is ("abort" not in events.seen)

    rerun = _purge(healthy, store, later=timedelta(days=8), heartbeats=heartbeats)

    assert rerun.healthy
    assert heartbeats.sent == ["purge-tmp"]
    assert sorted(store.objects) == [stored_key(alice, scene.kept)]
    assert store.pending_uploads == {}
    assert _status(db, scene.undeclared) == ("expired", "received", True)
    assert _status(db, scene.declared) == ("expired", "received", True)
    assert _status(db, scene.retained) == ("expired", "failed", True)
    assert _status(db, scene.kept) == ("needs_manual", "identifying", False)


def test_the_mixed_round_uses_ten_transactions(db: TestDatabase, alice: MemberViewer) -> None:
    # 上一條的 1～10 涵蓋這一輪的每一個交易（第 11 個不存在）：沒斷線的一輪剛好 10 個。
    events = _Events()
    store = _RecordingStore(events)
    healthy = Database(db.app_url, connect_timeout=5, pool_size=6)
    _mixed_round(healthy, store, alice)
    counting = _FailingDatabase(db.app_url, events, fail_on=10**6)

    assert _purge(counting, store, later=timedelta(days=8)).healthy
    assert counting.calls == 10


class _PdfUnlistableStore(_RecordingStore):
    """列 `pdf/` 時丟 `error`（`tmp/` 照常列得出來）；`error` 是 None 就照常。"""

    def __init__(self, events: _Events, error: Exception | None) -> None:
        super().__init__(events)
        self.error = error

    def list_objects(self, area: str) -> list[ListedObject]:
        if self.error is not None and area.endswith("pdf/"):
            raise self.error
        return super().list_objects(area)


def test_when_only_pdf_cannot_be_listed_the_tmp_area_and_uploads_are_still_cleaned(
    db: TestDatabase, alice: MemberViewer
) -> None:
    # Codex R1（第二輪）：物件儲存列不出 pdf/（資料庫好好的）→ 這一輪 pdf/ 一個都不刪（暫存區那一步
    # 的副本、保留期整步、補刪），寫錯誤日誌、不送心跳；暫存區與分段上傳照清（沒勾聲明的一定要在
    # 時間內消失）。列得出來之後的下一輪全部補上。
    events = _Events()
    store = _PdfUnlistableStore(events, TimeoutError("暫時連不上"))
    database = Database(db.app_url, connect_timeout=5, pool_size=6)
    scene = _mixed_round(database, store, alice)
    heartbeats = Heartbeats()

    with capture_logs() as logs:
        result = _purge(database, store, later=timedelta(days=8), heartbeats=heartbeats)

    assert result.pdf_unlisted
    assert not result.healthy
    assert heartbeats.sent == []
    errors = [log for log in logs if log["log_level"] == "error"]
    assert [log.get("error_type") for log in errors] == ["TimeoutError"]
    assert "delete" not in events.seen
    assert tmp_key(scene.undeclared) not in store.objects
    assert tmp_key(scene.declared) not in store.objects
    assert store.pending_uploads == {}
    assert _status(db, scene.undeclared) == ("expired", "received", True)
    assert _status(db, scene.declared) == ("expired", "received", True)
    assert stored_key(alice, scene.declared) in store.objects
    assert _status(db, scene.retained) == ("failed", "identifying", False)
    assert stored_key(alice, scene.retained) in store.objects
    assert scene.orphan in store.objects

    store.error = None
    rerun = _purge(database, store, later=timedelta(days=8), heartbeats=heartbeats)

    assert rerun.healthy
    assert heartbeats.sent == ["purge-tmp"]
    assert sorted(store.objects) == [stored_key(alice, scene.kept)]
    assert _status(db, scene.retained) == ("expired", "failed", True)


def test_a_non_store_error_while_listing_pdf_stops_the_round(
    db: TestDatabase, alice: MemberViewer
) -> None:
    # 同上，但不是物件儲存的錯誤（程式錯誤）：整輪停下、什麼都不刪不中止、不送心跳。
    events = _Events()
    store = _PdfUnlistableStore(events, RuntimeError("程式錯誤"))
    database = Database(db.app_url, connect_timeout=5, pool_size=6)
    scene = _mixed_round(database, store, alice)
    heartbeats = Heartbeats()

    with pytest.raises(RuntimeError, match="程式錯誤"):
        _purge(database, store, later=timedelta(days=8), heartbeats=heartbeats)

    assert [event for event in events.seen if event != "db"] == []
    assert heartbeats.sent == []
    assert scene.pending in store.pending_uploads
    assert tmp_key(scene.undeclared) in store.objects


def test_a_second_query_failing_inside_the_first_transaction_changes_nothing(
    db: TestDatabase, alice: MemberViewer, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Codex R4（第二輪）：第 0 步同一個交易裡的第二次「還有沒有人要」失敗（資料庫的錯誤）→ 整輪停：
    # 沒有刪除、沒有中止、不送心跳。
    events = _Events()
    store = _RecordingStore(events)
    database = Database(db.app_url, connect_timeout=5, pool_size=6)
    scene = _mixed_round(database, store, alice)
    real = find_object_wanted
    asked: list[uuid.UUID] = []

    def failing(viewer: Any, connection: Any, object_id: uuid.UUID) -> bool:
        asked.append(object_id)
        if len(asked) == 2:
            raise OperationalError("SELECT 1", {}, Exception("測試：資料庫斷線"))
        return real(viewer, connection, object_id)

    monkeypatch.setattr(upload_purge, "find_object_wanted", failing)
    heartbeats = Heartbeats()

    counting = _FailingDatabase(db.app_url, events, fail_on=10**6)

    with pytest.raises(OperationalError):
        _purge(counting, store, later=timedelta(days=8), heartbeats=heartbeats)

    assert len(asked) == 2
    assert counting.calls == 1
    assert [event for event in events.seen if event != "db"] == []
    assert heartbeats.sent == []
    assert scene.pending in store.pending_uploads


@pytest.mark.parametrize(
    ("module", "name", "error"),
    [
        (upload_purge, "release_stored_pdf", RuntimeError("程式錯誤")),
        (
            upload_service,
            "find_object_wanted",
            OperationalError("SELECT 1", {}, Exception("測試：資料庫斷線")),
        ),
    ],
    ids=["program-error", "recheck-database-error"],
)
def test_only_object_store_errors_are_counted_when_releasing(
    database: Database,
    alice: MemberViewer,
    monkeypatch: pytest.MonkeyPatch,
    module: Any,
    name: str,
    error: Exception,
) -> None:
    # Codex R4（第二輪）：放掉保存的 PDF 時只有物件儲存的錯誤記一筆、接著做；程式錯誤、最後再查
    # 那一次的資料庫錯誤都原樣往上丟、整輪停：兩個沒人要的都留著、不送心跳。
    store = FakeObjectStore()
    keys = [_orphan(store, alice) for _ in range(2)]

    def failing(*_args: Any, **_kwargs: Any) -> Any:
        raise error

    monkeypatch.setattr(module, name, failing)
    heartbeats = Heartbeats()

    with pytest.raises(type(error)):
        _purge(database, store, heartbeats=heartbeats)

    assert all(key in store.objects for key in keys)
    assert store.deletes == []
    assert heartbeats.sent == []


def test_a_non_store_error_while_aborting_stops_the_round(database: Database) -> None:
    # 中止分段上傳時不是物件儲存的錯誤（程式錯誤）：不算成「中止不了」，整輪停下、不送心跳。
    class BrokenStore(FakeObjectStore):
        def abort_pending_upload(self, key: str, upload_id: str) -> None:
            raise RuntimeError("程式錯誤")

    store = BrokenStore()
    store.start_pending_upload(tmp_key(uuid.uuid7()), initiated=datetime.now(UTC) - 61 * MINUTE)
    heartbeats = Heartbeats()

    with pytest.raises(RuntimeError, match="程式錯誤"):
        _purge(database, store, heartbeats=heartbeats)

    assert heartbeats.sent == []
    assert len(store.pending_uploads) == 1


@pytest.mark.parametrize(
    ("name", "error"),
    [
        ("mark_upload_tmp_for_purge", UploadItemChangedError()),
        (
            "mark_upload_tmp_for_purge",
            InvalidUploadTransitionError(UploadStatus.RECEIVED, UploadStatus.EXPIRED, "測試"),
        ),
        ("expire_retained_upload_item", UploadItemChangedError()),
    ],
)
def test_an_item_whose_status_cannot_change_is_skipped_and_the_rest_go_on(
    db: TestDatabase,
    database: Database,
    alice: MemberViewer,
    monkeypatch: pytest.MonkeyPatch,
    name: str,
    error: Exception,
) -> None:
    # 一項丟「狀態不能轉」「被別人改了」這類項目層級的例外：那一項的狀態不改、算一個錯誤、不送心跳；
    # 同一步後面的項目與後面的步驟照做（一筆壞資料不會讓後面的每輪都輪不到）。暫存區那一步的是沒勾
    # 聲明的：暫存檔照刪（一定要在時間內消失），刪除時間不記（狀態沒改，那個交易退回了）。
    store = FakeObjectStore()
    if name == "mark_upload_tmp_for_purge":
        items = sorted(_raw_item(database, alice, declared=False) for _ in range(3))
        for item in items:
            _put_tmp(store, item, minutes=24 * 60 * 8)
    else:
        items = [
            _to_status(database, store, alice, UploadStatus.FAILED, declared=True, read=False)
            for _ in range(3)
        ]
    bad = items[0]
    orphan = _orphan(store, alice)
    real = getattr(upload_purge, name)

    def flaky(actor: Any, database: Database, item_id: uuid.UUID, **kwargs: Any) -> Any:
        if item_id == bad:
            raise error
        return real(actor, database, item_id, **kwargs)

    monkeypatch.setattr(upload_purge, name, flaky)
    heartbeats = Heartbeats()

    with capture_logs() as logs:
        result = _purge(database, store, later=timedelta(days=8), heartbeats=heartbeats)

    assert result.errors == 1
    assert heartbeats.sent == []
    assert _status(db, bad)[2] is False
    assert all(_status(db, item)[0] == "expired" for item in items[1:])
    assert orphan not in store.objects
    warnings = [log for log in logs if log.get("upload_item_id") == str(bad)]
    assert [log.get("error_type") for log in warnings] == [type(error).__name__]
    if name == "mark_upload_tmp_for_purge":
        assert [key for key in store.objects if "/tmp/" in key] == []
        assert result.tmp_deleted == 3
        # 第三輪（Codex R3）：日誌記的是刪除的結果。
        assert [log.get("tmp_discarded") for log in warnings] == [True]
        assert app_sql(db, "SELECT tmp_deleted_at FROM upload_item WHERE id = %s", bad) == [(None,)]


def test_a_declared_item_whose_status_cannot_change_keeps_its_tmp(
    db: TestDatabase, database: Database, alice: MemberViewer, monkeypatch: pytest.MonkeyPatch
) -> None:
    # 同上，勾了聲明的：暫存檔不刪（保存的那一份可能還要從它補搬），狀態不改、算一個錯誤、
    # 不送心跳。
    store = FakeObjectStore()
    item = _raw_item(database, alice, declared=True)
    tmp = _put_tmp(store, item, minutes=61)

    def flaky(*_args: Any, **_kwargs: Any) -> Any:
        raise UploadItemChangedError

    monkeypatch.setattr(upload_purge, "mark_upload_tmp_for_purge", flaky)
    heartbeats = Heartbeats()

    with capture_logs() as logs:
        result = _purge(database, store, heartbeats=heartbeats)

    assert (result.errors, result.tmp_deleted) == (1, 0)
    assert heartbeats.sent == []
    assert tmp in store.objects
    assert store.discards == []
    assert _status(db, item) == ("received", None, False)
    assert [log.get("tmp_discarded") for log in logs if log.get("upload_item_id") == str(item)] == [
        False
    ]


def test_an_item_whose_status_cannot_change_and_whose_tmp_cannot_be_deleted_logs_it_as_kept(
    db: TestDatabase, database: Database, alice: MemberViewer, monkeypatch: pytest.MonkeyPatch
) -> None:
    # 第三輪（Codex R3）：沒勾聲明、狀態改不了、暫存檔又刪不掉：兩個錯誤、不送心跳，警告記的是
    # 「沒刪掉」（拿到刪除結果才記，不是刪之前就記成刪了）。
    class FlakyStore(FakeObjectStore):
        def discard_tmp(self, key: str) -> None:
            raise TimeoutError("暫時連不上")

    store = FlakyStore()
    item = _raw_item(database, alice, declared=False)
    tmp = _put_tmp(store, item, minutes=61)

    def flaky(*_args: Any, **_kwargs: Any) -> Any:
        raise UploadItemChangedError

    monkeypatch.setattr(upload_purge, "mark_upload_tmp_for_purge", flaky)
    heartbeats = Heartbeats()

    with capture_logs() as logs:
        result = _purge(database, store, heartbeats=heartbeats)

    assert (result.errors, result.tmp_deleted) == (2, 0)
    assert heartbeats.sent == []
    assert tmp in store.objects
    assert _status(db, item) == ("received", None, False)
    skipped = [log for log in logs if "tmp_discarded" in log]
    assert [(log.get("upload_item_id"), log.get("tmp_discarded")) for log in skipped] == [
        (str(item), False)
    ]


# --- 審查後：剛標成 expired 就當掉（P3） -------------------------------------------------------


def test_a_crash_right_after_expiring_still_drops_the_copy_on_the_next_round(
    db: TestDatabase, database: Database, alice: MemberViewer, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Codex 3：勾了聲明、暫存檔 61 分鐘、複製好的那一份才 10 分鐘。狀態交易完成（expired）之後、
    # 刪暫存檔與放掉那一份之前整個停掉；15 分鐘後重跑：那一份才 25 分鐘（補刪那一道還不會清），
    # 一樣在暫存區那一步放掉，而且這一輪健康。
    store = FakeObjectStore()
    item = _raw_item(database, alice, declared=True)
    tmp = _put_tmp(store, item, minutes=61)
    copy = _put_stored(store, alice, item, minutes=10)
    real = vars(upload_purge)["mark_upload_tmp_for_purge"]

    def crashed(*args: Any, **kwargs: Any) -> Any:
        real(*args, **kwargs)
        raise _Crash

    with monkeypatch.context() as patched:
        patched.setattr(upload_purge, "mark_upload_tmp_for_purge", crashed)
        with pytest.raises(_Crash):
            _purge(database, store)
    assert _status(db, item) == ("expired", "received", True)
    assert tmp in store.objects
    assert copy in store.objects

    rerun = _purge(database, store, later=15 * MINUTE)

    assert rerun.healthy
    assert rerun.expired_unstored == 0
    assert rerun.unwanted_pdfs == 0
    assert tmp not in store.objects
    assert copy not in store.objects


def test_the_tmp_goes_before_the_copy_is_released(database: Database, alice: MemberViewer) -> None:
    # 先斷來源：刪暫存檔在放掉 pdf/ 那一份之前（補搬在兩步之間就複製不出新的一份）。
    events = _Events()
    store = _RecordingStore(events)
    item = _raw_item(database, alice, declared=True)
    _put_tmp(store, item, minutes=61)
    _put_stored(store, alice, item, minutes=10)

    _purge(database, store)

    assert [event for event in events.seen if event != "db"] == ["discard", "delete"]


@pytest.mark.parametrize("outcome", [MatchOutcome.MATCHED, MatchOutcome.DUPLICATE])
def test_a_leftover_tmp_of_a_settled_declared_item_never_takes_the_live_pdf(
    db: TestDatabase, database: Database, alice: MemberViewer, outcome: MatchOutcome
) -> None:
    # Opus 確認中 2（第二輪）：勾了聲明、已經對到論文（matched）或是同一篇的第二份（duplicate）的
    # 項目，暫存檔放了 61 分鐘還在。暫存區那一步會把這一項交給 release_stored_pdf（已經放掉的都
    # 交）；pdf_file 指著的那一份還有人要，一個都不刪（duplicate 只會刪它自己那一份，那一份配對時
    # 就刪了）。
    store = FakeObjectStore()
    _tracked(database, "10.1/purge-settled")
    setup = _setup(store, FakeLookup())
    live = _item(database, store, alice, declared=True, doi="10.1/purge-settled")
    assert _match(database, setup, live) is MatchOutcome.MATCHED
    item = live
    if outcome is MatchOutcome.DUPLICATE:
        item = _item(database, store, alice, declared=True, doi="10.1/purge-settled")
        assert _match(database, setup, item) is MatchOutcome.DUPLICATE
    assert _status(db, item) == (outcome.value, "identifying", True)
    _age(store, stored_key(alice, live), 61)
    tmp = _put_tmp(store, item, minutes=61)
    deletes_before = list(store.deletes)

    result = _purge(database, store)

    assert tmp not in store.objects
    assert stored_key(alice, live) in store.objects
    expected = [] if item == live else [stored_key(alice, item)]
    assert store.deletes[len(deletes_before) :] == expected
    assert _status(db, item) == (outcome.value, "identifying", True)
    assert result.healthy


def test_a_crash_after_the_tmp_is_deleted_leaves_the_copy_to_the_pdf_round(
    db: TestDatabase, database: Database, alice: MemberViewer, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Codex R2（第二輪）：勾了聲明、暫存檔 61 分鐘、複製好的那一份 10 分鐘。標好 expired、刪了暫存檔
    # 之後、放掉那一份之前整個停掉：下一輪暫存區那一步已經看不到這一項，那一份留給 pdf/ 補刪，放滿
    # purge_pdf_after_minutes（60 分鐘）那一輪一定清掉；之前的每一輪都健康、不刪它。
    store = FakeObjectStore()
    item = _raw_item(database, alice, declared=True)
    tmp = _put_tmp(store, item, minutes=61)
    copy = _put_stored(store, alice, item, minutes=10)

    def crashed(*_args: Any, **_kwargs: Any) -> bool:
        raise _Crash

    with monkeypatch.context() as patched:
        patched.setattr(upload_purge, "release_stored_pdf", crashed)
        with pytest.raises(_Crash):
            _purge(database, store)
    assert _status(db, item) == ("expired", "received", True)
    assert tmp not in store.objects
    assert copy in store.objects

    for later in (15, 30, 45):
        assert _purge(database, store, later=later * MINUTE).healthy
        assert copy in store.objects
    assert store.deletes == []

    last = _purge(database, store, later=60 * MINUTE)

    assert last.healthy
    assert last.pdfs_released == 1
    assert copy not in store.objects


# --- 審查後：pdf/ 沒人要的太多時，整輪不放掉任何保存的 PDF（P5） -------------------------------


def test_too_many_unwanted_objects_also_stop_the_retention_and_copy_releases(
    db: TestDatabase, database: Database, alice: MemberViewer
) -> None:
    # Opus A 1：沒人要的超過上限（像是資料庫被還原）時，保留期那一步不改狀態、不放掉，暫存區那一步
    # 標成 expired 的勾了聲明項目，複製好的那一份也不放掉；沒勾聲明的暫存檔照樣刪（一定要在時間內
    # 消失）。寫錯誤日誌、不送心跳。上限調高之後的下一輪全部補上。
    store = FakeObjectStore()
    orphans = [_orphan(store, alice) for _ in range(21)]
    undeclared = _raw_item(database, alice, declared=False)
    undeclared_tmp = _put_tmp(store, undeclared, minutes=24 * 60 * 8)
    declared = _raw_item(database, alice, declared=True)
    declared_tmp = _put_tmp(store, declared, minutes=24 * 60 * 8)
    copy = _put_stored(store, alice, declared, minutes=-24 * 60 * 8 + 10)
    retained = _to_status(database, store, alice, UploadStatus.FAILED, declared=True, read=False)
    heartbeats = Heartbeats()

    with capture_logs() as logs:
        result = _purge(database, store, later=timedelta(days=8), heartbeats=heartbeats)

    assert result.refused
    assert heartbeats.sent == []
    assert [log.get("count") for log in logs if log["log_level"] == "error"] == [21]
    assert store.deletes == []
    assert all(key in store.objects for key in orphans)
    assert undeclared_tmp not in store.objects
    assert declared_tmp not in store.objects
    assert _status(db, undeclared) == ("expired", "received", True)
    assert _status(db, declared) == ("expired", "received", True)
    assert copy in store.objects
    assert _status(db, retained) == ("failed", "identifying", False)
    assert result.expired_retention == 0
    assert stored_key(alice, retained) in store.objects

    again = _purge(
        database,
        store,
        later=timedelta(days=8),
        config=CONFIG.model_copy(update={"purge_max_unwanted_pdfs": 100}),
        heartbeats=heartbeats,
    )

    assert again.healthy
    assert heartbeats.sent == ["purge-tmp"]
    assert all(key not in store.objects for key in orphans)
    assert _status(db, retained) == ("expired", "failed", True)
    assert stored_key(alice, retained) not in store.objects
    # Codex R2（第二輪）：被擋下那一輪留著的那一份（項目已經 expired、暫存檔也刪了），下一輪暫存區
    # 那一步看不到；它才放了 10 分鐘，留給 pdf/ 補刪，放滿 60 分鐘那一輪一定清掉。
    assert copy in store.objects

    third = _purge(
        database,
        store,
        later=timedelta(days=8, minutes=50),
        config=CONFIG.model_copy(update={"purge_max_unwanted_pdfs": 100}),
    )

    assert third.healthy
    assert copy not in store.objects


# --- 審查後：反向的搶鎖（P6） -----------------------------------------------------------------


def test_a_store_recorded_while_the_purge_waits_keeps_the_item_and_its_pdf(
    db: TestDatabase, database: Database, alice: MemberViewer
) -> None:
    # Opus C 3：清理先讀到「received、stored_at 空的」（會過期），等配額鎖的時候另一個交易記好
    # stored_at 並 commit；清理鎖住重讀之後看到已經搬好，不標 expired、保存的那一份留著（暫存檔
    # 照刪：已經搬好了）。判斷用的是鎖住之後重讀的值，不是一開始沒上鎖讀到的。
    store = FakeObjectStore()
    item = _raw_item(database, alice, declared=True)
    tmp = _put_tmp(store, item, minutes=61)
    copy = _put_stored(store, alice, item, minutes=61)
    key = upload_owner_lock_key(alice.member_id)
    done: list[PurgeResult] = []
    holding = threading.Event()
    go = threading.Event()

    def hold_then_store() -> None:
        with database.transaction() as connection:
            Database.transaction_lock(connection, key)
            holding.set()
            assert go.wait(timeout=60)
            assert update_upload_item_stored(connection, item)

    holder = threading.Thread(target=hold_then_store)
    holder.start()
    worker = threading.Thread(target=lambda: done.append(_purge(database, store)))
    try:
        assert holding.wait(timeout=30)
        worker.start()
        deadline = time.monotonic() + 30
        while not _waiting_for_advisory(db, key):
            assert time.monotonic() < deadline, "清理沒有在等配額鎖"
            time.sleep(0.01)
    finally:
        go.set()
        holder.join(timeout=60)
        if worker.ident is not None:
            worker.join(timeout=60)

    assert not holder.is_alive(), "持鎖的執行緒沒有結束"
    assert not worker.is_alive(), "清理的執行緒沒有結束"
    assert done
    assert (done[0].expired_unstored, done[0].errors) == (0, 0)
    assert _status(db, item) == ("received", None, False)
    ((stored_at,),) = app_sql(
        db, "SELECT stored_at IS NOT NULL FROM upload_item WHERE id = %s", item
    )
    assert stored_at
    assert copy in store.objects
    assert tmp not in store.objects


# --- 審查後：同時按的另外兩種組合（P16） -------------------------------------------------------


@pytest.mark.parametrize("first", ["purge", "retry"])
def test_a_retry_and_the_retention_purge_on_the_same_item_do_only_one(
    db: TestDatabase,
    database: Database,
    alice: MemberViewer,
    monkeypatch: pytest.MonkeyPatch,
    first: str,
) -> None:
    # 勾了聲明、已保存的 failed 滿 7 天：成員按「重試」的同時保留期那一步在跑。先清理：重試回狀態
    # 變了、沒排工作；先重試：變 identifying，清理鎖住重讀之後不改、PDF 留著。
    store = FakeObjectStore()
    item = _to_status(database, store, alice, UploadStatus.FAILED, declared=True, read=False)
    enqueue = Enqueued()
    retry = lambda: retry_upload_item(alice, database, _decide(store, enqueue), item)  # noqa: E731
    purge = _purge_in_thread(database, store, timedelta(days=7, minutes=1))
    first_call, second_call, hook = (
        (purge, retry, "update_upload_item_status")
        if first == "purge"
        else (retry, purge, "_change_locked")
    )
    results, errors, worker = _while_holding_the_quota_lock(
        monkeypatch, db, alice, hook, second_call
    )

    try:
        first_call()
    finally:
        worker.join(timeout=60)

    assert not worker.is_alive()
    if first == "purge":
        assert [type(error) for error in errors] == [UploadItemStatusChangedError]
        assert enqueue.calls == []
        assert _status(db, item) == ("expired", "failed", True)
        assert stored_key(alice, item) not in store.objects
    else:
        assert errors == []
        assert [getattr(result, "expired_retention", None) for result in results] == [0]
        assert _status(db, item) == ("identifying", "failed", False)
        assert stored_key(alice, item) in store.objects
        assert enqueue.calls == [(IDENTIFY_UPLOAD.name, {"upload_item_id": item})]


@pytest.mark.parametrize("first", ["purge", "decline"])
def test_declining_and_the_tmp_purge_on_the_same_item_do_only_one(
    db: TestDatabase,
    database: Database,
    alice: MemberViewer,
    monkeypatch: pytest.MonkeyPatch,
    first: str,
) -> None:
    # 沒勾聲明的 failed、暫存檔 61 分鐘：成員按「刪除」的同時暫存區那一步在跑。只有先拿到鎖的那一邊
    # 改狀態；兩種最後暫存檔都不在、刪除時間記好了。
    store = FakeObjectStore()
    item = _to_status(database, store, alice, UploadStatus.FAILED, declared=False, read=False)
    tmp = _put_tmp(store, item, minutes=61)
    decline = lambda: decline_upload_items(alice, database, _decide(store), [item])  # noqa: E731
    purge = _purge_in_thread(database, store, timedelta(0))
    first_call, second_call, hook = (
        (purge, decline, "update_upload_item_status")
        if first == "purge"
        else (decline, purge, "_change_locked")
    )
    results, errors, worker = _while_holding_the_quota_lock(
        monkeypatch, db, alice, hook, second_call
    )

    try:
        first_call()
    finally:
        worker.join(timeout=60)

    assert not worker.is_alive()
    assert errors == []
    assert tmp not in store.objects
    ((tmp_deleted,),) = app_sql(
        db, "SELECT tmp_deleted_at IS NOT NULL FROM upload_item WHERE id = %s", item
    )
    assert tmp_deleted
    if first == "purge":
        assert _status(db, item) == ("expired", "failed", True)
        assert results == [[]]
    else:
        assert _status(db, item) == ("declined", "failed", True)
        assert [getattr(result, "expired_unstored", None) for result in results] == [0]


# --- 審查後：刪不掉暫存檔、中止不了分段上傳也不送心跳（P16、P21） -------------------------------


def test_a_tmp_file_that_cannot_be_deleted_is_retried_and_keeps_its_first_record(
    db: TestDatabase, database: Database, alice: MemberViewer
) -> None:
    # agy sec 4：沒勾聲明的 tmp_deleted_at 在刪之前就寫好。刪不掉的那一輪：記錄寫了、物件還在、
    # 算一個錯誤、不送心跳；下一輪照樣列到、照樣刪，記錄停在第一次的時間（不改）、送心跳。
    class FlakyStore(FakeObjectStore):
        failing: bool = True

        def discard_tmp(self, key: str) -> None:
            if self.failing:
                raise TimeoutError("暫時連不上")
            super().discard_tmp(key)

    store = FlakyStore()
    item = _raw_item(database, alice, declared=False)
    tmp = _put_tmp(store, item, minutes=61)
    heartbeats = Heartbeats()

    first = _purge(database, store, heartbeats=heartbeats)

    assert first.errors == 1
    assert heartbeats.sent == []
    assert tmp in store.objects
    ((recorded,),) = app_sql(db, "SELECT tmp_deleted_at FROM upload_item WHERE id = %s", item)
    assert recorded is not None
    assert _status(db, item) == ("expired", "received", True)

    store.failing = False
    second = _purge(database, store, later=15 * MINUTE, heartbeats=heartbeats)

    assert second.healthy
    assert heartbeats.sent == ["purge-tmp"]
    assert tmp not in store.objects
    assert app_sql(db, "SELECT tmp_deleted_at FROM upload_item WHERE id = %s", item) == [
        (recorded,)
    ]


def test_a_multipart_upload_that_cannot_be_aborted_skips_the_heartbeat(
    database: Database,
) -> None:
    class FlakyStore(FakeObjectStore):
        def abort_pending_upload(self, key: str, upload_id: str) -> None:
            raise TimeoutError("暫時連不上")

    store = FlakyStore()
    key = tmp_key(uuid.uuid7())
    store.start_pending_upload(key, initiated=datetime.now(UTC) - 61 * MINUTE)
    heartbeats = Heartbeats()

    with capture_logs() as logs:
        result = _purge(database, store, heartbeats=heartbeats)

    assert (result.errors, result.uploads_aborted) == (1, 0)
    assert heartbeats.sent == []
    assert [log.get("error_type") for log in logs if log["log_level"] == "warning"] == [
        "TimeoutError"
    ]
