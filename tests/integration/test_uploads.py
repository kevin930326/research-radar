"""上傳的狀態函式、兩個查詢、放掉 PDF、只給擁有者（Story 6.1、ADR-0013、ADR-0075）對真的
PostgreSQL：

- `change_upload_item_status`：照表走時寫對 `prior_status`、`status_changed_at`、`released_at`、
  保留期起算（重試再失敗會重新起算）；不允許的一步什麼都不寫；別人的項目看不到；兩個交易同時改
  同一項時，後到的等前一個提交、照提交後的狀態判斷。
- property-based testing：隨機的序列（大多沿著允許的邊走、中途才保存好）經狀態函式寫進資料庫，
  每一步之後資料庫的值和照 ADR-0013 那張表算的一樣。
- 「有沒有人要」：項目沒放掉（不看 `stored_at`）或有還沒刪的 `pdf_file` 指著它。
- 「算不算配額」：兩群、只算勾了聲明的、一個物件只算一次。
- `release_stored_pdf`：有人要不刪；沒人要才刪；刪不存在的物件不算錯；前綴不合規先擋；不上鎖
  （別的交易鎖著那一列時也不等）。
- 成員 B 讀不到成員 A 的批次、項目、`pdf_file`（這一輪沒有端點，直接測 repo 與 services）。

資料全是測試自己編的；物件內容是幾個位元組的假資料。
"""

import threading
import uuid
from datetime import UTC, datetime
from typing import Any

import psycopg
import pytest
import sqlalchemy.exc
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from radar.adapters.fake import FakeObjectStore
from radar.domain.storage_keys import stored_pdf_key
from radar.domain.uploads import (
    InvalidUploadTransitionError,
    QuotaUsage,
    UploadStatus,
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
    update_upload_item_outcome,
    update_upload_item_status,
)
from radar.services.uploads import change_upload_item_status, release_stored_pdf
from tests.database import APP_ROLE, TestDatabase, connect_admin, migrate
from tests.llm_support import create_paper
from tests.unit.test_upload_states import ADR_TABLE

S = UploadStatus
TERMINAL = {S.MATCHED, S.DUPLICATE, S.DECLINED, S.EXPIRED, S.OVER_QUOTA}
SHA = "b" * 64
SYSTEM = SystemViewer()
# 遷移 0032 起這三種狀態一定要有對到的論文（`ck_upload_item_paper_when_matched`）。
NEEDS_PAPER = {S.MATCHED, S.DUPLICATE, S.REPLACE_CONFIRM}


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


def _paper_for(db: TestDatabase, item: uuid.UUID) -> uuid.UUID:
    """這個項目專用的一篇論文（同一個項目再叫一次拿到同一篇）。"""
    return create_paper(
        Database(db.app_url, connect_timeout=5, pool_size=1),
        doi=f"10.1/u{item.hex[:12]}",
        openalex_id=f"W{item.int % 10**9}",
    )


def _record_paper(db: TestDatabase, database: Database, item: uuid.UUID) -> None:
    """改成 matched／duplicate／replace_confirm 之前先記下對到的論文（遷移 0032 的 CHECK 要）。"""
    paper = _paper_for(db, item)
    with database.transaction() as connection:
        assert update_upload_item_outcome(connection, item, paper_id=paper, manual_reason=None)


def _pdf(db: TestDatabase, owner: MemberViewer, item: uuid.UUID, *, size: int = 100) -> uuid.UUID:
    """照 6.4 會建的樣子新增一筆 pdf_file：`item` 要已經保存好、還沒放掉（交接的順序是先建
    `pdf_file`、再把項目改成 matched；資料庫的觸發器只准這個順序）。"""
    paper = _paper_for(db, item)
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


def _hand_over(
    db: TestDatabase,
    database: Database,
    owner: MemberViewer,
    item: uuid.UUID,
    *,
    size: int = 100,
) -> uuid.UUID:
    """交接：已保存、還沒放掉的項目先建 `pdf_file`，再改成 matched（放掉）。"""
    pdf = _pdf(db, owner, item, size=size)
    _record_paper(db, database, item)
    _walk(owner, database, item, S.MATCHED)
    return pdf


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

    _walk(alice, database, item, S.IDENTIFYING)
    assert _row(db, item)[3] == failed[3]  # 重試中：起算時間不動
    _walk(alice, database, item, S.FAILED)
    failed_again = _row(db, item)
    assert failed_again[3] > failed[3]  # 重試再失敗：從最後一次失敗重新起算

    _walk(alice, database, item, S.IDENTIFYING, S.NEEDS_MANUAL, S.DECLINED)
    declined = _row(db, item)
    assert declined[:2] == ("declined", "needs_manual")
    assert declined[2] is not None
    assert declined[3] == failed_again[3]  # 保留期只在進 failed／replace_confirm 時重新起算
    assert declined[4] > failed_again[4]


def test_replace_confirm_starts_the_retention_clock(
    db: TestDatabase, database: Database, alice: MemberViewer
) -> None:
    item = _item(database, alice, stored=True, db=db)
    _walk(alice, database, item, S.IDENTIFYING)
    assert _row(db, item)[3] is None

    _record_paper(db, database, item)
    _walk(alice, database, item, S.REPLACE_CONFIRM)

    status, _prior, released_at, retention, changed_at = _row(db, item)
    assert (status, released_at) == ("replace_confirm", None)
    assert retention == changed_at


def test_disallowed_transition_writes_nothing(
    db: TestDatabase, database: Database, alice: MemberViewer
) -> None:
    item = _item(database, alice, db=db)
    before = _row(db, item)

    with pytest.raises(InvalidUploadTransitionError):
        change_upload_item_status(alice, database, item, S.MATCHED)  # received → matched

    assert _row(db, item) == before


@pytest.mark.parametrize("target", [S.MATCHED, S.DUPLICATE, S.REPLACE_CONFIRM])
def test_declared_item_without_stored_at_cannot_be_matched(
    db: TestDatabase, database: Database, alice: MemberViewer, target: UploadStatus
) -> None:
    item = _item(database, alice, declared=True, stored=False)
    _walk(alice, database, item, S.IDENTIFYING)

    with pytest.raises(InvalidUploadTransitionError, match="還沒保存好"):
        change_upload_item_status(alice, database, item, target)
    assert _row(db, item)[0] == "identifying"


@pytest.mark.parametrize("target", [S.DUPLICATE, S.REPLACE_CONFIRM])
def test_undeclared_item_never_becomes_duplicate_or_replace_confirm(
    db: TestDatabase, database: Database, alice: MemberViewer, target: UploadStatus
) -> None:
    item = _item(database, alice, declared=False)
    _walk(alice, database, item, S.IDENTIFYING)

    with pytest.raises(InvalidUploadTransitionError, match="沒勾聲明"):
        change_upload_item_status(alice, database, item, target)
    assert _row(db, item)[0] == "identifying"


def test_stored_item_does_not_expire_while_identifying(
    db: TestDatabase, database: Database, alice: MemberViewer
) -> None:
    item = _item(database, alice, stored=True, db=db)
    with pytest.raises(InvalidUploadTransitionError, match="不會過期"):
        change_upload_item_status(alice, database, item, S.EXPIRED)
    _walk(alice, database, item, S.IDENTIFYING)
    with pytest.raises(InvalidUploadTransitionError, match="不會過期"):
        change_upload_item_status(alice, database, item, S.EXPIRED)
    assert _row(db, item)[:3] == ("identifying", "received", None)


def test_declared_item_cannot_be_matched_before_its_pdf_file_exists(
    db: TestDatabase, database: Database, alice: MemberViewer
) -> None:
    """交接的順序由資料庫守：勾了聲明的項目沒有 `pdf_file` 就改成 matched，被觸發器擋、什麼都
    不改。"""
    item = _item(database, alice, stored=True, db=db)
    _walk(alice, database, item, S.IDENTIFYING)
    before = _row(db, item)

    with pytest.raises(sqlalchemy.exc.IntegrityError) as caught:
        change_upload_item_status(alice, database, item, S.MATCHED)

    assert isinstance(caught.value.orig, psycopg.errors.CheckViolation)
    assert caught.value.orig.diag.constraint_name == "tg_upload_item_release_guard"
    assert _row(db, item) == before


def test_undeclared_item_is_matched_without_stored_at_and_released(
    db: TestDatabase, database: Database, alice: MemberViewer
) -> None:
    item = _item(database, alice, declared=False)
    _record_paper(db, database, item)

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


def test_stale_state_changes_nothing(
    db: TestDatabase, database: Database, alice: MemberViewer
) -> None:
    item = _item(database, alice)
    with database.transaction() as connection:
        stale = find_upload_item_state(alice, connection, item, lock=False)
    assert stale is not None
    _walk(alice, database, item, S.IDENTIFYING)
    before = _row(db, item)

    with database.transaction() as connection:
        assert update_upload_item_status(connection, stale, S.IDENTIFYING) is None

    assert _row(db, item) == before


def _wait_until_someone_waits_on_a_lock(db: TestDatabase) -> None:
    """一直查到這個資料庫有一條連線在等鎖（不睡固定的時間；10 秒內沒有就失敗）。"""
    deadline = datetime.now(UTC).timestamp() + 10
    with connect_admin(db.name) as admin:
        while datetime.now(UTC).timestamp() < deadline:
            row = admin.execute(
                "SELECT count(*) FROM pg_stat_activity"
                " WHERE datname = %s AND wait_event_type = 'Lock'",
                (db.name,),
            ).fetchone()
            if row is not None and row[0] > 0:
                return
    pytest.fail("第二個交易沒有等第一個交易的鎖")


def test_concurrent_change_waits_and_decides_on_the_committed_state(
    db: TestDatabase, database: Database, alice: MemberViewer
) -> None:
    """另一個交易已經鎖住並改成 failed、還沒提交：這邊的「改成 needs_manual」要等它提交，重讀到
    failed 再判斷（failed 不能變成 needs_manual），不會拿舊的 identifying 判斷、也不會蓋掉。"""
    item = _item(database, alice)
    _walk(alice, database, item, S.IDENTIFYING)
    outcome: list[BaseException | None] = []

    def change() -> None:
        try:
            change_upload_item_status(alice, database, item, S.NEEDS_MANUAL)
            outcome.append(None)
        except BaseException as error:
            outcome.append(error)

    with db.connect(APP_ROLE, autocommit=False) as other:
        other.execute(
            "UPDATE upload_item SET status = 'failed', prior_status = 'identifying',"
            " retention_started_at = now(), status_changed_at = now() WHERE id = %s",
            (item,),
        )
        worker = threading.Thread(target=change)
        worker.start()
        _wait_until_someone_waits_on_a_lock(db)
        other.commit()
    worker.join(timeout=10)

    assert not worker.is_alive()
    (error,) = outcome
    assert isinstance(error, InvalidUploadTransitionError)
    assert (error.current, error.target) == (S.FAILED, S.NEEDS_MANUAL)
    assert _row(db, item)[:2] == ("failed", "identifying")


STORE = "store"  # 序列裡的「物件搬好了、填 stored_at」這一步（不是狀態轉換）


def _expected_allowed(
    status: UploadStatus, *, declared: bool, stored: bool, released: bool
) -> set[UploadStatus]:
    """照 ADR-0013 的表（`ADR_TABLE` 是照 ADR 抄的）與 ADR-0075 的條件算，不用程式的表。"""
    if released:
        return set()
    allowed = set(ADR_TABLE[status])
    if not declared:
        allowed -= {S.DUPLICATE, S.REPLACE_CONFIRM}
    if declared and not stored:
        allowed -= {S.MATCHED, S.DUPLICATE, S.REPLACE_CONFIRM}
    if stored and status in {S.RECEIVED, S.IDENTIFYING}:
        allowed -= {S.EXPIRED}
    return allowed


@settings(
    max_examples=25,
    deadline=None,
    suppress_health_check=[HealthCheck.function_scoped_fixture],
)
@given(declared=st.booleans(), data=st.data())
def test_random_sequences_through_the_database_match_the_rules(
    db: TestDatabase,
    database: Database,
    alice: MemberViewer,
    declared: bool,
    data: st.DataObject,
) -> None:
    # 每個例子自己建一個新的項目。每一步大多從允許的目標裡挑（走得深），偶爾挑任意目標（測拒絕）
    # 或「物件搬好了」（中途才保存好）。
    item = _item(database, alice, declared=declared, db=db)
    stored = False
    for _ in range(data.draw(st.integers(min_value=1, max_value=12), label="steps")):
        status, _prior, released_at, retention, changed_at = before = _row(db, item)
        current = S(status)
        allowed = _expected_allowed(
            current, declared=declared, stored=stored, released=released_at is not None
        )
        choices: list[st.SearchStrategy[UploadStatus | str]] = [
            st.sampled_from(sorted(UploadStatus)),
            st.just(STORE),
        ]
        if allowed:
            choices = [st.sampled_from(sorted(allowed))] * 3 + choices
        step = data.draw(st.one_of(choices), label="step")
        if step == STORE:
            if not stored and released_at is None:
                _app(db, "UPDATE upload_item SET stored_at = now() WHERE id = %s", item)
                stored = True
            continue
        target = UploadStatus(step)
        if target not in allowed:
            with pytest.raises(InvalidUploadTransitionError):
                change_upload_item_status(alice, database, item, target)
            assert _row(db, item) == before  # 被拒絕：資料庫一個字都沒變
            continue
        if target is S.MATCHED and declared:
            _pdf(db, alice, item)  # 交接：勾了聲明的先建 pdf_file 才能變成 matched
        if target in NEEDS_PAPER:
            _record_paper(db, database, item)
        assert change_upload_item_status(alice, database, item, target) is not None
        new_status, new_prior, new_released, new_retention, new_changed = _row(db, item)
        assert (new_status, new_prior) == (target.value, current.value)
        assert (new_released is not None) == (target in TERMINAL)
        assert new_changed > changed_at
        if target in {S.FAILED, S.REPLACE_CONFIRM}:
            assert new_retention == new_changed
        else:
            assert new_retention == retention


# --- 只給擁有者 ---------------------------------------------------------------------------------


def test_members_read_only_their_own_upload_rows(
    db: TestDatabase, database: Database, alice: MemberViewer, bob: MemberViewer
) -> None:
    item = _item(database, alice, stored=True, db=db)
    _walk(alice, database, item, S.IDENTIFYING)
    pdf = _hand_over(db, database, alice, item)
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
    item = _item(database, alice, stored=True, db=db, size=7)
    _walk(alice, database, item, S.IDENTIFYING)
    pdf = _hand_over(db, database, alice, item, size=7)
    admin = MemberViewer(member_id=bob.member_id, is_admin=True)
    with database.transaction() as connection:
        own = find_upload_item(alice, connection, item)
        assert own is not None
        assert find_upload_item(admin, connection, item) is None
        assert find_upload_batch(admin, connection, own.batch_id) is None
        assert find_pdf_file(admin, connection, pdf) is None
        assert count_upload_quota(admin, connection, owner_id=alice.member_id) == QuotaUsage(0, 0)
        assert count_upload_quota(alice, connection, owner_id=alice.member_id) == QuotaUsage(7, 0)
    assert change_upload_item_status(admin, database, item, S.IDENTIFYING) is None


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
    _walk(alice, database, item, S.IDENTIFYING)
    pdf = _hand_over(db, database, alice, item)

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
    # 每一份的大小是 2 的不同次方：加總唯一對得回是哪幾份。
    sizes = iter(1 << n for n in range(20))

    def item_at(*path: UploadStatus, declared: bool = True, stored: bool = True) -> uuid.UUID:
        item = _item(database, alice, declared=declared, size=next(sizes), stored=stored, db=db)
        if NEEDS_PAPER & set(path):
            _record_paper(db, database, item)
        _walk(alice, database, item, *path)
        return item

    pending = [  # 收進來還沒算的
        item_at(),  # received                       1
        item_at(S.IDENTIFYING),  #                   2
        item_at(S.IDENTIFYING, S.NEEDS_CONFIRM),  #  4
        item_at(S.IDENTIFYING, S.LOOKUP_DEFERRED),  # 8
        item_at(S.IDENTIFYING, S.REPLACE_CONFIRM),  # 16
    ]
    counted = [  # 已經算進配額的項目
        item_at(S.IDENTIFYING, S.NEEDS_MANUAL),  #   32
        item_at(S.IDENTIFYING, S.MISMATCH_CONFIRM),  # 64
        item_at(S.IDENTIFYING, S.FAILED),  #          128
    ]
    handed = item_at(S.IDENTIFYING)  #                256：交給 pdf_file，算 pdf_file
    _hand_over(db, database, alice, handed, size=256)
    gone = item_at(S.IDENTIFYING)  #                  512：pdf_file 已刪除，不算
    _app(
        db,
        "UPDATE pdf_file SET deleted_at = now() WHERE id = %s",
        _hand_over(db, database, alice, gone, size=512),
    )
    for path in (  # 終點，不算                       1024～4096
        (S.IDENTIFYING, S.OVER_QUOTA),
        (S.IDENTIFYING, S.DUPLICATE),
        (S.IDENTIFYING, S.NEEDS_MANUAL, S.DECLINED),
    ):
        item_at(*path)
    item_at(S.EXPIRED, stored=False)  #                8192
    item_at(S.IDENTIFYING, S.NEEDS_MANUAL, declared=False, stored=False)  # 16384：沒勾聲明
    _item(database, bob, size=1 << 20)
    assert len(pending) == 5
    assert len(counted) == 3

    assert _quota(database, alice) == QuotaUsage(
        counted=32 + 64 + 128 + 256, pending=1 + 2 + 4 + 8 + 16
    )
    assert _quota(database, bob) == QuotaUsage(counted=0, pending=1 << 20)
    with database.transaction() as connection:
        public = count_upload_quota(PublicViewer(), connection, owner_id=alice.member_id)
    assert public == QuotaUsage(0, 0)


def test_quota_does_not_count_an_item_and_its_pdf_file_twice(
    db: TestDatabase, database: Database, alice: MemberViewer
) -> None:
    item = _item(database, alice, size=30, stored=True, db=db)
    _walk(alice, database, item, S.IDENTIFYING, S.NEEDS_MANUAL)
    assert _quota(database, alice) == QuotaUsage(counted=30, pending=0)

    # 交接到一半：`pdf_file` 已經建了、項目還在 needs_manual（還沒放掉）。只算一次。
    _pdf(db, alice, item, size=30)
    assert _quota(database, alice) == QuotaUsage(counted=30, pending=0)

    _record_paper(db, database, item)
    _walk(alice, database, item, S.MATCHED)  # 交接完成：項目放掉，只剩 pdf_file
    assert _quota(database, alice) == QuotaUsage(counted=30, pending=0)


def test_quota_ignores_a_pdf_file_whose_upload_was_not_declared(
    db: TestDatabase, database: Database, alice: MemberViewer
) -> None:
    """資料庫的觸發器不讓沒勾聲明的項目建 `pdf_file`；萬一有（關掉觸發器硬寫），配額也不算它。"""
    item = _item(database, alice, declared=False, size=40, stored=True, db=db)
    _walk(alice, database, item, S.IDENTIFYING)
    paper = create_paper(
        Database(db.app_url, connect_timeout=5, pool_size=1),
        doi="10.1/u-undeclared",
        openalex_id="W7",
    )
    with connect_admin(db.name) as admin:
        admin.execute("SET session_replication_role = replica")
        admin.execute(
            "INSERT INTO pdf_file (owner_id, paper_id, object_id, sha256, size_bytes,"
            " original_filename, uploaded_at, declared_at)"
            " VALUES (%s, %s, %s, %s, 40, '測試.pdf', now(), now())",
            (alice.member_id, paper, item, SHA),
        )

    assert _quota(database, alice) == QuotaUsage(counted=0, pending=0)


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

    _walk(alice, database, item, S.IDENTIFYING)
    _hand_over(db, database, alice, item)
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
    assert store.deletes == []


def test_release_does_not_wait_for_a_row_another_transaction_has_locked(
    db: TestDatabase, database: Database, alice: MemberViewer
) -> None:
    """「有沒有人要」只讀、不上鎖：別的交易鎖著那一列（還沒提交）時，馬上回「有人要」，不等。"""
    store = FakeObjectStore()
    item = _item(database, alice, stored=True, db=db)
    key = _stored_object(store, alice, item)
    outcome: list[bool | BaseException] = []

    def release() -> None:
        try:
            outcome.append(_release(database, store, alice, item))
        except BaseException as error:
            outcome.append(error)

    with db.connect(APP_ROLE, autocommit=False) as other:
        other.execute("SELECT 1 FROM upload_item WHERE id = %s FOR UPDATE", (item,))
        worker = threading.Thread(target=release)
        worker.start()
        worker.join(timeout=10)
        finished = not worker.is_alive()
        other.rollback()
    worker.join(timeout=10)

    assert finished, "release_stored_pdf 等了別人的列鎖"
    assert outcome == [False]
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
