"""上傳的狀態函式、兩個查詢、放掉 PDF、只給擁有者（Story 6.1、ADR-0013、ADR-0075）對真的
PostgreSQL：

- `change_upload_item_status`：照表走時寫對 `prior_status`、`status_changed_at`、`released_at`、
  保留期起算；不允許的一步什麼都不寫；別人的項目看不到。
- property-based testing：隨機的轉換序列經狀態函式寫進資料庫，每一步之後資料庫的值和純規則
  （`domain/uploads.apply_transition`）算的一樣。
- 「有沒有人要」：項目沒放掉（不看 `stored_at`）或有還沒刪的 `pdf_file` 指著它。
- 「算不算配額」：兩群、只算勾了聲明的、一個物件只算一次。
- `release_stored_pdf`：有人要不刪；沒人要才刪；刪不存在的物件不算錯；前綴不合規先擋。
- 成員 B 讀不到成員 A 的批次、項目、`pdf_file`（這一輪沒有端點，直接測 repo 與 services）。

資料全是測試自己編的；物件內容是幾個位元組的假資料。
"""

import uuid
from datetime import UTC, datetime
from typing import Any

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from radar.adapters.fake import FakeObjectStore
from radar.domain.storage_keys import stored_pdf_key
from radar.domain.uploads import (
    TRANSITIONS,
    InvalidUploadTransitionError,
    QuotaUsage,
    UploadItemState,
    UploadStatus,
    apply_transition,
    plan_transition,
)
from radar.domain.viewer import MemberViewer, PublicViewer, SystemViewer
from radar.repo.db import Database
from radar.repo.uploads import (
    count_upload_quota,
    create_upload_batch,
    create_upload_item,
    find_object_wanted,
    find_pdf_file,
    find_upload_batch,
    find_upload_item,
    find_upload_item_state,
)
from radar.services.uploads import change_upload_item_status, release_stored_pdf
from tests.database import APP_ROLE, TestDatabase, migrate
from tests.llm_support import create_paper

S = UploadStatus
SHA = "b" * 64
SYSTEM = SystemViewer()


@pytest.fixture
def db(fresh_database: TestDatabase) -> TestDatabase:
    migrate(fresh_database)
    return fresh_database


@pytest.fixture
def database(db: TestDatabase) -> Database:
    return Database(db.app_url, connect_timeout=5, pool_size=2)


def _app(db: TestDatabase, sql: str, *params: object) -> list[tuple[Any, ...]]:
    with db.connect(APP_ROLE) as connection:
        cursor = connection.execute(sql, params)
        return cursor.fetchall() if cursor.description is not None else []


def _member(db: TestDatabase, name: str) -> MemberViewer:
    ((member_id,),) = _app(
        db, "INSERT INTO member (display_name, is_admin) VALUES (%s, false) RETURNING id", name
    )
    return MemberViewer(member_id=uuid.UUID(str(member_id)), is_admin=False)


@pytest.fixture
def alice(db: TestDatabase) -> MemberViewer:
    return _member(db, "測試甲")


@pytest.fixture
def bob(db: TestDatabase) -> MemberViewer:
    return _member(db, "測試乙")


def _item(
    database: Database,
    owner: MemberViewer,
    *,
    declared: bool = True,
    size: int = 100,
    stored: bool = False,
    db: TestDatabase | None = None,
) -> uuid.UUID:
    with database.transaction() as connection:
        batch = create_upload_batch(
            connection, owner_id=owner.member_id, declared=declared, share_out_of_scope=False
        )
        item = create_upload_item(
            connection,
            item_id=uuid.uuid7(),
            batch_id=batch.id,
            owner_id=owner.member_id,
            sha256=SHA,
            size_bytes=size,
            original_filename="測試.pdf",
        )
    if stored:
        assert db is not None
        _app(db, "UPDATE upload_item SET stored_at = now() WHERE id = %s", item.id)
    return item.id


def _walk(owner: MemberViewer, database: Database, item: uuid.UUID, *targets: UploadStatus) -> None:
    for target in targets:
        assert change_upload_item_status(owner, database, item, target) is not None


def _pdf(db: TestDatabase, owner: MemberViewer, item: uuid.UUID, *, size: int = 100) -> uuid.UUID:
    """`item` 已經是 matched（交給 pdf_file）時，照 6.4 會建的樣子新增一筆 pdf_file。"""
    paper = create_paper(
        Database(db.app_url, connect_timeout=5, pool_size=1),
        doi=f"10.1/u{item.hex[:12]}",
        openalex_id=f"W{item.int % 10**9}",
    )
    ((pdf_id,),) = _app(
        db,
        "INSERT INTO pdf_file (owner_id, paper_id, object_id, sha256, size_bytes,"
        " original_filename, uploaded_at, declared_at)"
        " VALUES (%s, %s, %s, %s, %s, '測試.pdf', now(), now()) RETURNING id",
        owner.member_id,
        paper,
        item,
        SHA,
        size,
    )
    return uuid.UUID(str(pdf_id))


def _row(db: TestDatabase, item: uuid.UUID) -> tuple[Any, ...]:
    ((row),) = _app(
        db,
        "SELECT status, prior_status, released_at, retention_started_at, status_changed_at"
        " FROM upload_item WHERE id = %s",
        item,
    )
    return row


# --- 狀態函式 -----------------------------------------------------------------------------------


def test_transition_records_prior_status_time_release_and_retention(
    db: TestDatabase, database: Database, alice: MemberViewer
) -> None:
    item = _item(database, alice, stored=True, db=db)
    created = _row(db, item)

    _walk(alice, database, item, S.IDENTIFYING, S.FAILED)
    failed = _row(db, item)
    assert failed[:3] == ("failed", "identifying", None)
    assert failed[3] is not None
    assert failed[4] > created[4]

    _walk(alice, database, item, S.IDENTIFYING, S.NEEDS_MANUAL, S.DECLINED)
    declined = _row(db, item)
    assert declined[:2] == ("declined", "needs_manual")
    assert declined[2] is not None
    assert declined[3] == failed[3]  # 保留期只在進 failed／replace_confirm 時重新起算
    assert declined[4] > failed[4]


def test_disallowed_transition_writes_nothing(
    db: TestDatabase, database: Database, alice: MemberViewer
) -> None:
    item = _item(database, alice, db=db)
    before = _row(db, item)

    with pytest.raises(InvalidUploadTransitionError):
        change_upload_item_status(alice, database, item, S.MATCHED)  # received → matched

    assert _row(db, item) == before


def test_declared_item_without_stored_at_cannot_be_matched(
    db: TestDatabase, database: Database, alice: MemberViewer
) -> None:
    item = _item(database, alice, declared=True, stored=False)
    _walk(alice, database, item, S.IDENTIFYING)

    with pytest.raises(InvalidUploadTransitionError, match="還沒保存好"):
        change_upload_item_status(alice, database, item, S.MATCHED)
    assert _row(db, item)[0] == "identifying"


def test_undeclared_item_is_matched_without_stored_at_and_released(
    db: TestDatabase, database: Database, alice: MemberViewer
) -> None:
    item = _item(database, alice, declared=False)

    _walk(alice, database, item, S.IDENTIFYING, S.MATCHED)

    assert _row(db, item)[2] is not None


def test_terminal_item_cannot_change_again(
    db: TestDatabase, database: Database, alice: MemberViewer
) -> None:
    item = _item(database, alice, db=db)
    _walk(alice, database, item, S.EXPIRED)

    for target in UploadStatus:
        with pytest.raises(InvalidUploadTransitionError):
            change_upload_item_status(alice, database, item, target)


def test_other_members_item_cannot_be_changed(
    db: TestDatabase, database: Database, alice: MemberViewer, bob: MemberViewer
) -> None:
    item = _item(database, alice)

    assert change_upload_item_status(bob, database, item, S.IDENTIFYING) is None
    assert _row(db, item)[0] == "received"
    assert change_upload_item_status(SYSTEM, database, item, S.IDENTIFYING) is not None


@settings(
    max_examples=25,
    deadline=None,
    suppress_health_check=[HealthCheck.function_scoped_fixture],
)
@given(
    declared=st.booleans(),
    stored=st.booleans(),
    targets=st.lists(st.sampled_from(sorted(UploadStatus)), max_size=12),
)
def test_random_sequences_through_the_database_match_the_rules(
    db: TestDatabase,
    database: Database,
    alice: MemberViewer,
    declared: bool,
    stored: bool,
    targets: list[UploadStatus],
) -> None:
    # 每個例子自己建一個新的項目，不受前一個例子影響。
    item = _item(database, alice, declared=declared, stored=stored, db=db)
    model = UploadItemState(
        id=item,
        owner_id=alice.member_id,
        declared=declared,
        status=S.RECEIVED,
        prior_status=None,
        stored_at=datetime.now(UTC) if stored else None,
        released_at=None,
    )
    for target in targets:
        before = _row(db, item)
        try:
            plan = plan_transition(model, target)
        except InvalidUploadTransitionError:
            with pytest.raises(InvalidUploadTransitionError):
                change_upload_item_status(alice, database, item, target)
            assert _row(db, item) == before  # 被拒絕：資料庫一個字都沒變
            continue
        changed = change_upload_item_status(alice, database, item, target)
        assert changed is not None
        model = apply_transition(model, plan, now=datetime.now(UTC))
        status, prior, released_at, _retention, _changed_at = _row(db, item)
        assert S(status) in TRANSITIONS[S(before[0])]
        assert (status, prior) == (model.status.value, before[0])
        assert (released_at is None) == (model.released_at is None)
        if before[2] is not None:
            raise AssertionError("已放掉的項目不該還能轉換")


# --- 只給擁有者 ---------------------------------------------------------------------------------


def test_members_read_only_their_own_upload_rows(
    db: TestDatabase, database: Database, alice: MemberViewer, bob: MemberViewer
) -> None:
    item = _item(database, alice, stored=True, db=db)
    _walk(alice, database, item, S.IDENTIFYING, S.MATCHED)
    pdf = _pdf(db, alice, item)
    with database.transaction() as connection:
        own = find_upload_item(alice, connection, item)
        assert own is not None
        batch = own.batch_id

        assert find_upload_batch(alice, connection, batch) is not None
        assert find_pdf_file(alice, connection, pdf) is not None
        assert find_upload_item_state(alice, connection, item, lock=False) is not None

        for viewer in (bob, PublicViewer()):
            assert find_upload_batch(viewer, connection, batch) is None
            assert find_upload_item(viewer, connection, item) is None
            assert find_upload_item_state(viewer, connection, item, lock=False) is None
            assert find_pdf_file(viewer, connection, pdf) is None

        assert find_pdf_file(SYSTEM, connection, pdf) is not None
        assert count_upload_quota(bob, connection, owner_id=alice.member_id) == QuotaUsage(0, 0)


def test_admin_member_also_reads_only_their_own(
    db: TestDatabase, database: Database, alice: MemberViewer, bob: MemberViewer
) -> None:
    item = _item(database, alice)
    admin = MemberViewer(member_id=bob.member_id, is_admin=True)
    with database.transaction() as connection:
        assert find_upload_item(admin, connection, item) is None


# --- 有沒有人要 ---------------------------------------------------------------------------------


def _wanted(database: Database, object_id: uuid.UUID) -> bool:
    with database.transaction() as connection:
        return find_object_wanted(SYSTEM, connection, object_id)


def test_unreleased_item_is_wanted_even_before_it_is_stored(
    database: Database, alice: MemberViewer
) -> None:
    item = _item(database, alice, declared=True, stored=False)

    assert _wanted(database, item)


def test_released_item_without_pdf_file_is_not_wanted(
    database: Database, alice: MemberViewer
) -> None:
    item = _item(database, alice)
    _walk(alice, database, item, S.EXPIRED)

    assert not _wanted(database, item)
    assert not _wanted(database, uuid.uuid7())


def test_live_pdf_file_keeps_the_object_wanted_until_it_is_deleted(
    db: TestDatabase, database: Database, alice: MemberViewer
) -> None:
    item = _item(database, alice, stored=True, db=db)
    _walk(alice, database, item, S.IDENTIFYING, S.MATCHED)
    pdf = _pdf(db, alice, item)

    assert _wanted(database, item)

    _app(db, "UPDATE pdf_file SET deleted_at = now() WHERE id = %s", pdf)
    assert not _wanted(database, item)


def test_wanted_query_is_for_the_system_only(database: Database, alice: MemberViewer) -> None:
    item = _item(database, alice)
    with database.transaction() as connection, pytest.raises(TypeError):
        find_object_wanted(alice, connection, item)


# --- 算不算配額 ---------------------------------------------------------------------------------


def _quota(database: Database, owner: MemberViewer) -> QuotaUsage:
    with database.transaction() as connection:
        return count_upload_quota(owner, connection, owner_id=owner.member_id)


def test_quota_groups_count_each_object_once_and_only_declared_ones(
    db: TestDatabase, database: Database, alice: MemberViewer, bob: MemberViewer
) -> None:
    received = _item(database, alice, size=1)
    deferred = _item(database, alice, size=2)
    _walk(alice, database, deferred, S.IDENTIFYING, S.LOOKUP_DEFERRED)
    manual = _item(database, alice, size=4)
    _walk(alice, database, manual, S.IDENTIFYING, S.NEEDS_MANUAL)
    failed = _item(database, alice, size=8)
    _walk(alice, database, failed, S.IDENTIFYING, S.FAILED)
    replace = _item(database, alice, size=16, stored=True, db=db)
    _walk(alice, database, replace, S.IDENTIFYING, S.REPLACE_CONFIRM)
    handed = _item(database, alice, size=32, stored=True, db=db)
    _walk(alice, database, handed, S.IDENTIFYING, S.MATCHED)
    _pdf(db, alice, handed, size=32)
    gone = _item(database, alice, size=64, stored=True, db=db)
    _walk(alice, database, gone, S.IDENTIFYING, S.MATCHED)
    _app(db, "UPDATE pdf_file SET deleted_at = now() WHERE id = %s", _pdf(db, alice, gone, size=64))
    over = _item(database, alice, size=128)
    _walk(alice, database, over, S.IDENTIFYING, S.OVER_QUOTA)
    undeclared = _item(database, alice, declared=False, size=256)
    _walk(alice, database, undeclared, S.IDENTIFYING, S.NEEDS_MANUAL)
    _item(database, bob, size=512)
    assert received

    assert _quota(database, alice) == QuotaUsage(counted=4 + 8 + 32, pending=1 + 2 + 16)
    assert _quota(database, bob) == QuotaUsage(counted=0, pending=512)


def test_quota_does_not_count_an_item_and_its_pdf_file_twice(
    db: TestDatabase, database: Database, alice: MemberViewer
) -> None:
    item = _item(database, alice, size=30, stored=True, db=db)
    _walk(alice, database, item, S.IDENTIFYING, S.NEEDS_MANUAL)
    assert _quota(database, alice) == QuotaUsage(counted=30, pending=0)

    _walk(alice, database, item, S.MATCHED)  # 交接：項目放掉、交給 pdf_file
    _pdf(db, alice, item, size=30)

    assert _quota(database, alice) == QuotaUsage(counted=30, pending=0)


# --- 放掉保存的 PDF -------------------------------------------------------------------------------


def _stored_object(
    store: FakeObjectStore, owner: MemberViewer, item: uuid.UUID, prefix: str = ""
) -> str:
    key = stored_pdf_key(owner.member_id, item, prefix=prefix)
    store.put(key, b"%PDF-1.7 test", content_type="application/pdf")
    return key


def _release(
    database: Database,
    store: FakeObjectStore,
    owner: MemberViewer,
    item: uuid.UUID,
    prefix: str = "",
) -> bool:
    return release_stored_pdf(
        database, store, prefix=prefix, owner_id=owner.member_id, object_id=item
    )


def test_release_keeps_an_object_that_is_still_wanted(
    db: TestDatabase, database: Database, alice: MemberViewer
) -> None:
    store = FakeObjectStore()
    item = _item(database, alice, stored=True, db=db)
    key = _stored_object(store, alice, item)

    assert not _release(database, store, alice, item)
    assert key in store.objects

    _walk(alice, database, item, S.IDENTIFYING, S.MATCHED)
    _pdf(db, alice, item)
    assert not _release(database, store, alice, item)
    assert key in store.objects
    assert store.deletes == []


def test_release_deletes_an_object_nobody_wants_and_can_be_repeated(
    database: Database, alice: MemberViewer
) -> None:
    store = FakeObjectStore()
    item = _item(database, alice)
    key = _stored_object(store, alice, item, prefix="bench/")
    other = _stored_object(store, alice, uuid.uuid7(), prefix="bench/")
    _walk(alice, database, item, S.EXPIRED)

    assert _release(database, store, alice, item, prefix="bench/")
    assert key not in store.objects
    assert other in store.objects

    # 物件已經不在：再放掉一次不算錯。
    assert _release(database, store, alice, item, prefix="bench/")
    assert store.deletes == [key, key]


def test_release_of_an_object_without_any_record_deletes_it(
    database: Database, alice: MemberViewer
) -> None:
    store = FakeObjectStore()
    orphan = uuid.uuid7()
    key = _stored_object(store, alice, orphan)

    assert _release(database, store, alice, orphan)
    assert key not in store.objects


def test_release_with_a_wrong_owner_cannot_delete_a_wanted_object(
    db: TestDatabase, database: Database, alice: MemberViewer, bob: MemberViewer
) -> None:
    store = FakeObjectStore()
    item = _item(database, alice, stored=True, db=db)
    key = _stored_object(store, alice, item)

    assert not _release(database, store, bob, item)
    assert key in store.objects


def test_release_rejects_a_bad_prefix_before_touching_anything(
    database: Database, alice: MemberViewer
) -> None:
    store = FakeObjectStore()
    item = _item(database, alice)
    _walk(alice, database, item, S.EXPIRED)

    with pytest.raises(ValueError, match="前綴"):
        _release(database, store, alice, item, prefix="Bench")
    assert store.deletes == []
