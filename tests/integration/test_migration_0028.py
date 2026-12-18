"""遷移 0028（上傳的三張表，Story 6.1、ADR-0075）對真的 PostgreSQL：降版、升版、權限、CHECK、
複合外鍵、部分唯一索引、觸發器。

資料庫擋的每一條都用應用程式角色「繞過狀態函式直接寫 SQL」證明真的被擋（ADR-0075 的清單）：
- 值：狀態與上一個狀態只收 13 個值；SHA-256 是 64 位小寫十六進位；大小是正數；`share_out_of_scope`
  只有 `declared` 為假時可以是真；`pdf_file` 的取得方式、處理方式、版本只收固定值。
- 擁有者：`upload_item` 的擁有者和批次不同、`pdf_file` 的擁有者和項目不同，都被複合外鍵擋。
- 唯一：物件編號唯一；（擁有者, 論文）只算還沒刪的唯一。
- 放掉了不能變回來：`released_at` 不能清空或改；終點狀態不能再變；改狀態時 `prior_status` 一定是改
  之前的值；放掉 ⇔ 終點狀態；`pdf_file` 標成已刪除不能還原。
- 新增：項目新增時一定是 `received`；`pdf_file` 只能交接還沒放掉、勾了聲明、已經保存好的項目
  （鎖住來源項目，和正在放掉它的交易排隊）。
- 不能改：批次建好之後只能記看過結果的時間；項目的 `stored_at`、`tmp_deleted_at` 填了不能改；
  `pdf_file` 的書目與內容欄位不能改。
- 收檔、辨認中的項目只有 `stored_at` 空的才會過期。
- 應用程式角色沒有 DELETE。

觸發器之外的 CHECK 也要單獨守得住：那幾條用管理員連線關掉觸發器（`session_replication_role =
replica`）直接寫，證明拿掉觸發器時 CHECK 仍然擋。

資料全是測試自己編的（假名字、`10.1/u*` 這種假 DOI、幾個位元組的假內容）。
"""

import threading
import time
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

import psycopg
import pytest

from radar.repo.db import Database
from tests.database import APP_ROLE, TestDatabase, connect_admin, head_revision, migrate
from tests.integration.test_migration_0016 import _alembic
from tests.llm_support import create_paper

TABLES = ("upload_batch", "upload_item", "pdf_file")
SHA = "a" * 64


ITEM_GUARD = "tg_upload_item_release_guard"
PDF_GUARD = "tg_pdf_file_delete_guard"
PDF_INSERT_GUARD = "tg_pdf_file_insert_guard"
BATCH_GUARD = "tg_upload_batch_guard"
GUARD_FUNCTIONS = {
    "upload_item_release_guard",
    "pdf_file_delete_guard",
    "pdf_file_insert_guard",
    "upload_batch_guard",
}
TERMINAL = ("matched", "duplicate", "declined", "expired", "over_quota")


@contextmanager
def _refused_by(constraint: str, message: str | None = None) -> Iterator[None]:
    """這一句要被資料庫的 `constraint`（CHECK 或觸發器）擋下：比對錯誤的 constraint_name（完整
    名稱；CHECK 照專案的命名規則是 `ck_<表>_` 再接遷移裡寫的名稱，同 0022 的測試）；觸發器
    有好幾個分支共用一個名稱，所以另外比對訊息裡的一段字，確定是哪一個分支擋的。"""
    with pytest.raises(psycopg.errors.CheckViolation) as caught:
        yield
    assert caught.value.diag.constraint_name == constraint
    if message is not None:
        assert message in (caught.value.diag.message_primary or "")


@pytest.fixture
def db(fresh_database: TestDatabase) -> TestDatabase:
    migrate(fresh_database)
    return fresh_database


def _app(db: TestDatabase, sql: str, *params: object) -> list[tuple[Any, ...]]:
    with db.connect(APP_ROLE) as connection:
        cursor = connection.execute(sql, params)
        return cursor.fetchall() if cursor.description is not None else []


def _member(db: TestDatabase, name: str = "測試甲") -> uuid.UUID:
    ((member_id,),) = _app(
        db, "INSERT INTO member (display_name, is_admin) VALUES (%s, false) RETURNING id", name
    )
    return uuid.UUID(str(member_id))


def _paper(db: TestDatabase, n: int = 1) -> uuid.UUID:
    database = Database(db.app_url, connect_timeout=5, pool_size=1)
    return create_paper(database, doi=f"10.1/u{n}", openalex_id=f"W{n}")


def _batch(db: TestDatabase, owner: uuid.UUID, *, declared: bool = True) -> uuid.UUID:
    ((batch_id,),) = _app(
        db,
        "INSERT INTO upload_batch (owner_id, declared) VALUES (%s, %s) RETURNING id",
        owner,
        declared,
    )
    return uuid.UUID(str(batch_id))


def _item(db: TestDatabase, batch: uuid.UUID, owner: uuid.UUID, **changes: object) -> uuid.UUID:
    values: dict[str, object] = {
        "batch_id": batch,
        "owner_id": owner,
        "sha256": SHA,
        "size_bytes": 1000,
        "original_filename": "測試.pdf",
    } | changes
    columns = ", ".join(values)
    marks = ", ".join("%s" for _ in values)
    ((item_id,),) = _app(
        db, f"INSERT INTO upload_item ({columns}) VALUES ({marks}) RETURNING id", *values.values()
    )
    return uuid.UUID(str(item_id))


def _pdf(
    db: TestDatabase, owner: uuid.UUID, paper: uuid.UUID, obj: uuid.UUID, **changes: object
) -> uuid.UUID:
    values: dict[str, object] = {
        "owner_id": owner,
        "paper_id": paper,
        "object_id": obj,
        "sha256": SHA,
        "size_bytes": 1000,
        "original_filename": "測試.pdf",
        "uploaded_at": "2026-12-09T00:00:00Z",
        "declared_at": "2026-12-09T00:00:00Z",
    } | changes
    columns = ", ".join(values)
    marks = ", ".join("%s" for _ in values)
    ((pdf_id,),) = _app(
        db, f"INSERT INTO pdf_file ({columns}) VALUES ({marks}) RETURNING id", *values.values()
    )
    return uuid.UUID(str(pdf_id))


def _ready(db: TestDatabase, item: uuid.UUID) -> None:
    """繞過狀態函式、照規則把項目變成「已保存、辨認中」：可以交接給 `pdf_file` 的樣子。"""
    _app(db, "UPDATE upload_item SET stored_at = now() WHERE id = %s", item)
    _app(
        db,
        "UPDATE upload_item SET status = 'identifying', prior_status = 'received' WHERE id = %s",
        item,
    )


def _release_as_matched(db: TestDatabase, item: uuid.UUID, paper: uuid.UUID | None = None) -> None:
    # 遷移 0032 起 matched 一定要有對到的論文（`ck_upload_item_paper_when_matched`）：同一句補上
    # `paper_id`（沒給就保留原本的值）。
    _app(
        db,
        "UPDATE upload_item SET status = 'matched', prior_status = 'identifying',"
        " released_at = now(), paper_id = COALESCE(%s, paper_id) WHERE id = %s",
        paper,
        item,
    )


def _handed_over(
    db: TestDatabase, owner: uuid.UUID, paper: uuid.UUID, item: uuid.UUID, **changes: object
) -> uuid.UUID:
    """照交接的順序：項目已保存、還沒放掉時建 `pdf_file`，再把項目放掉成 `matched`。"""
    _ready(db, item)
    pdf = _pdf(db, owner, paper, item, **changes)
    _release_as_matched(db, item, paper)
    return pdf


def _admin_without_triggers(db: TestDatabase, sql: str, *params: object) -> None:
    """管理員連線、這一個 session 關掉觸發器（只拿來證明 CHECK 自己守得住）。"""
    with connect_admin(db.name) as admin:
        admin.execute("SET session_replication_role = replica")
        admin.execute(sql, params)


@pytest.fixture
def owner(db: TestDatabase) -> uuid.UUID:
    return _member(db)


# --- 降版、升版 ---------------------------------------------------------------------------------


def _relations(db: TestDatabase) -> set[str]:
    with connect_admin(db.name) as admin:
        rows = admin.execute(
            "SELECT table_name FROM information_schema.tables WHERE table_schema = 'public'"
        ).fetchall()
    return {row[0] for row in rows}


def _functions(db: TestDatabase) -> set[str]:
    with connect_admin(db.name) as admin:
        rows = admin.execute(
            "SELECT proname FROM pg_proc WHERE pronamespace = 'public'::regnamespace"
        ).fetchall()
    return {row[0] for row in rows}


def test_downgrade_to_0027_drops_everything_and_upgrade_restores_it(
    db: TestDatabase, owner: uuid.UUID
) -> None:
    item = _item(db, _batch(db, owner), owner)
    _handed_over(db, owner, _paper(db), item)
    guards = GUARD_FUNCTIONS
    assert guards <= _functions(db)
    # 0032 起 `upload_item.paper_id` 有值就拒絕降版（Kevin 2026-12-18 決定 2）。`matched` 是終點
    # 狀態，觸發器不准改成不需要論文的狀態，所以關掉觸發器把這一項與指著它的 `pdf_file` 刪掉，
    # 讓 0032 的三欄都沒有值（批次留著）。
    _admin_without_triggers(db, "DELETE FROM pdf_file WHERE object_id = %s", item)
    _admin_without_triggers(db, "DELETE FROM upload_item WHERE id = %s", item)

    down = _alembic(db, "downgrade", "0027")

    assert down.returncode == 0, down.stdout + down.stderr
    assert db.revisions() == {"0027"}
    assert not set(TABLES) & _relations(db)
    assert not guards & _functions(db)
    assert db.has_table("member")

    migrate(db)

    assert db.revisions() == {head_revision()}
    assert _relations(db) >= set(TABLES)
    assert guards <= _functions(db)
    for table in TABLES:
        assert _app(db, f"SELECT count(*) FROM {table}") == [(0,)]


# --- 權限 ---------------------------------------------------------------------------------------


@pytest.mark.parametrize("table", TABLES)
def test_app_role_can_read_insert_update_but_not_delete(db: TestDatabase, table: str) -> None:
    with connect_admin(db.name) as admin:
        granted = {
            privilege
            for privilege in ("SELECT", "INSERT", "UPDATE", "DELETE", "TRUNCATE")
            if admin.execute(
                "SELECT has_table_privilege(%s, %s, %s)", (APP_ROLE, table, privilege)
            ).fetchone()
            == (True,)
        }
    assert granted == {"SELECT", "INSERT", "UPDATE"}


def test_app_role_delete_is_refused(db: TestDatabase, owner: uuid.UUID) -> None:
    _batch(db, owner)
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        _app(db, "DELETE FROM upload_batch")


# --- 值的 CHECK ---------------------------------------------------------------------------------


def test_declared_batch_cannot_share_out_of_scope(db: TestDatabase, owner: uuid.UUID) -> None:
    _app(
        db,
        "INSERT INTO upload_batch (owner_id, declared, share_out_of_scope)"
        " VALUES (%s, false, true)",
        owner,
    )
    with _refused_by("ck_upload_batch_ck_upload_batch_share_requires_undeclared"):
        _app(
            db,
            "INSERT INTO upload_batch (owner_id, declared, share_out_of_scope)"
            " VALUES (%s, true, true)",
            owner,
        )


@pytest.mark.parametrize(
    ("changes", "constraint"),
    [
        ({"sha256": "A" * 64}, "ck_upload_item_ck_upload_item_sha256_format"),
        ({"sha256": "a" * 63}, "ck_upload_item_ck_upload_item_sha256_format"),
        ({"size_bytes": 0}, "ck_upload_item_ck_upload_item_size_positive"),
        ({"original_filename": ""}, "ck_upload_item_ck_upload_item_original_filename_not_empty"),
        ({"page_count": 0}, "ck_upload_item_ck_upload_item_page_count_positive"),
    ],
)
def test_upload_item_value_checks(
    db: TestDatabase, owner: uuid.UUID, changes: dict[str, object], constraint: str
) -> None:
    batch = _batch(db, owner)
    with _refused_by(constraint):
        _item(db, batch, owner, **changes)


@pytest.mark.parametrize(
    "changes",
    [
        {"status": "identifying", "prior_status": "received"},
        {"status": "expired", "prior_status": "identifying", "released_at": "2026-12-09T00:00:00Z"},
        {"status": "received", "prior_status": "declined"},
        {"released_at": "2026-12-09T00:00:00Z"},
    ],
)
def test_new_item_must_start_received_with_nothing_before(
    db: TestDatabase, owner: uuid.UUID, changes: dict[str, object]
) -> None:
    batch = _batch(db, owner)
    with _refused_by(ITEM_GUARD, "新增時一定是 received"):
        _item(db, batch, owner, **changes)


@pytest.mark.parametrize(
    ("values", "constraint"),
    [
        ("'lost', 'received', NULL, NULL, NULL", "ck_upload_item_ck_upload_item_status_values"),
        (
            "'identifying', 'lost', NULL, NULL, NULL",
            "ck_upload_item_ck_upload_item_prior_status_values",
        ),
        ("'identifying', NULL, NULL, NULL, NULL", "ck_upload_item_ck_upload_item_initial_status"),
        (
            "'identifying', 'identifying', NULL, NULL, NULL",
            "ck_upload_item_ck_upload_item_prior_status_differs",
        ),
        (
            "'identifying', 'received', now(), NULL, NULL",
            "ck_upload_item_ck_upload_item_released_iff_terminal",
        ),
        (
            "'failed', 'identifying', NULL, NULL, NULL",
            "ck_upload_item_ck_upload_item_retention_when_waiting",
        ),
        (
            "'replace_confirm', 'identifying', NULL, now(), NULL",
            "ck_upload_item_ck_upload_item_retention_when_waiting",
        ),
        (
            "'expired', 'received', now(), now(), NULL",
            "ck_upload_item_ck_upload_item_expired_unstored",
        ),
        (
            "'expired', 'identifying', now(), now(), NULL",
            "ck_upload_item_ck_upload_item_expired_unstored",
        ),
    ],
)
def test_status_checks_hold_without_the_trigger(
    db: TestDatabase, owner: uuid.UUID, values: str, constraint: str
) -> None:
    """（狀態, 上一個狀態, released_at, stored_at, retention_started_at）。"""
    batch = _batch(db, owner)
    with _refused_by(constraint):
        _admin_without_triggers(
            db,
            "INSERT INTO upload_item (batch_id, owner_id, sha256, size_bytes, original_filename,"
            " status, prior_status, released_at, stored_at, retention_started_at)"
            f" VALUES (%s, %s, %s, 1000, 'x.pdf', {values})",
            batch,
            owner,
            SHA,
        )


@pytest.mark.parametrize("terminal", TERMINAL)
def test_terminal_item_must_be_released(db: TestDatabase, owner: uuid.UUID, terminal: str) -> None:
    batch = _batch(db, owner)
    with _refused_by("ck_upload_item_ck_upload_item_released_iff_terminal"):
        _admin_without_triggers(
            db,
            "INSERT INTO upload_item (batch_id, owner_id, sha256, size_bytes, original_filename,"
            " status, prior_status) VALUES (%s, %s, %s, 1000, 'x.pdf', %s, 'identifying')",
            batch,
            owner,
            SHA,
            terminal,
        )


@pytest.mark.parametrize("current", ["received", "identifying"])
def test_stored_item_cannot_expire_from_receiving_or_identifying(
    db: TestDatabase, owner: uuid.UUID, current: str
) -> None:
    item = _item(db, _batch(db, owner), owner)
    _app(db, "UPDATE upload_item SET stored_at = now() WHERE id = %s", item)
    if current == "identifying":
        _app(
            db,
            "UPDATE upload_item SET status = 'identifying', prior_status = 'received'"
            " WHERE id = %s",
            item,
        )
    with _refused_by("ck_upload_item_ck_upload_item_expired_unstored"):
        _app(
            db,
            "UPDATE upload_item SET status = 'expired', prior_status = %s, released_at = now()"
            " WHERE id = %s",
            current,
            item,
        )


@pytest.mark.parametrize(
    ("changes", "constraint"),
    [
        ({"acquisition": "pirate"}, "ck_pdf_file_ck_pdf_file_acquisition_values"),
        ({"processing": "extract"}, "ck_pdf_file_ck_pdf_file_processing_values"),
        ({"version": "draft"}, "ck_pdf_file_ck_pdf_file_version_values"),
        ({"sha256": "x"}, "ck_pdf_file_ck_pdf_file_sha256_format"),
        ({"size_bytes": -1}, "ck_pdf_file_ck_pdf_file_size_positive"),
        ({"original_filename": ""}, "ck_pdf_file_ck_pdf_file_original_filename_not_empty"),
        ({"page_count": 0}, "ck_pdf_file_ck_pdf_file_page_count_positive"),
    ],
)
def test_pdf_file_checks(
    db: TestDatabase, owner: uuid.UUID, changes: dict[str, object], constraint: str
) -> None:
    item = _item(db, _batch(db, owner), owner)
    _ready(db, item)
    with _refused_by(constraint):
        _pdf(db, owner, _paper(db), item, **changes)


def test_pdf_file_defaults(db: TestDatabase, owner: uuid.UUID) -> None:
    item = _item(db, _batch(db, owner), owner)
    pdf = _handed_over(db, owner, _paper(db), item)

    assert _app(
        db, "SELECT acquisition, license, processing, version FROM pdf_file WHERE id = %s", pdf
    ) == [(None, None, "store_only", "unknown")]


# --- 擁有者與唯一 -------------------------------------------------------------------------------


def test_item_owner_must_be_the_batch_owner(db: TestDatabase, owner: uuid.UUID) -> None:
    other = _member(db, "測試乙")
    batch = _batch(db, owner)

    with pytest.raises(psycopg.errors.ForeignKeyViolation) as caught:
        _item(db, batch, other)
    assert caught.value.diag.constraint_name == "fk_upload_item_batch_id_upload_batch"


def test_item_owner_cannot_be_changed_to_follow_another_batch(
    db: TestDatabase, owner: uuid.UUID
) -> None:
    other = _member(db, "測試乙")
    item = _item(db, _batch(db, owner), owner)
    other_batch = _batch(db, other)

    for assignment, params in (
        ("batch_id = %s, owner_id = %s", (other_batch, other)),
        ("owner_id = %s", (other,)),
        ("batch_id = %s", (other_batch,)),
        ("id = gen_random_uuid()", ()),
    ):
        with _refused_by(ITEM_GUARD, "id、owner_id、batch_id 不能改"):
            _app(db, f"UPDATE upload_item SET {assignment} WHERE id = %s", *params, item)


def test_pdf_file_owner_must_be_the_item_owner(db: TestDatabase, owner: uuid.UUID) -> None:
    other = _member(db, "測試乙")
    item = _item(db, _batch(db, owner), owner)
    _ready(db, item)
    paper = _paper(db)

    # 觸發器先擋（用擁有者＋物件編號找來源，找不到就擋）；拿掉這個觸發器時複合外鍵一樣擋
    # （外鍵本身也是靠系統觸發器，所以這裡只關掉 `tg_pdf_file_insert_guard` 這一個）。
    with _refused_by(PDF_INSERT_GUARD, "來源項目不存在或擁有者不同"):
        _pdf(db, other, paper, item)
    with connect_admin(db.name) as admin:
        admin.execute(f"ALTER TABLE pdf_file DISABLE TRIGGER {PDF_INSERT_GUARD}")
    with pytest.raises(psycopg.errors.ForeignKeyViolation) as caught:
        _pdf(db, other, paper, item)
    assert caught.value.diag.constraint_name == "fk_pdf_file_object_id_upload_item"


def test_pdf_file_for_a_missing_item_is_refused(db: TestDatabase, owner: uuid.UUID) -> None:
    with _refused_by(PDF_INSERT_GUARD, "來源項目不存在或擁有者不同"):
        _pdf(db, owner, _paper(db), uuid.uuid4())


def test_object_id_is_unique(db: TestDatabase, owner: uuid.UUID) -> None:
    item = _item(db, _batch(db, owner), owner)
    _ready(db, item)
    _pdf(db, owner, _paper(db, 1), item, deleted_at="2026-12-09T01:00:00Z")

    with pytest.raises(psycopg.errors.UniqueViolation) as caught:
        _pdf(db, owner, _paper(db, 2), item)
    assert caught.value.diag.constraint_name == "uq_pdf_file_object_id"


def test_one_live_pdf_per_owner_and_paper(db: TestDatabase, owner: uuid.UUID) -> None:
    batch = _batch(db, owner)
    paper = _paper(db)
    first, second, third = (_item(db, batch, owner) for _ in range(3))
    for item in (first, second, third):
        _ready(db, item)
    old = _pdf(db, owner, paper, first)

    with pytest.raises(psycopg.errors.UniqueViolation) as caught:
        _pdf(db, owner, paper, second)
    assert caught.value.diag.constraint_name == "uq_pdf_file_owner_id_paper_id_live"

    # 舊的標成已刪除之後可以有新的；已刪除的不算進唯一。
    _app(db, "UPDATE pdf_file SET deleted_at = now() WHERE id = %s", old)
    _pdf(db, owner, paper, second)
    other = _member(db, "測試乙")
    other_item = _item(db, _batch(db, other), other)
    _ready(db, other_item)
    _pdf(db, other, paper, other_item)
    with pytest.raises(psycopg.errors.UniqueViolation) as caught:
        _pdf(db, owner, paper, third)
    assert caught.value.diag.constraint_name == "uq_pdf_file_owner_id_paper_id_live"


# --- 觸發器：放掉了不能變回來 ---------------------------------------------------------------------


def _released(db: TestDatabase, owner: uuid.UUID, terminal: str) -> uuid.UUID:
    """照規則走到 `terminal`（每一步都寫對 prior_status；`expired` 走沒保存的那條；`matched` 先交接
    一筆 `pdf_file`）。"""
    item = _item(db, _batch(db, owner), owner)
    if terminal != "expired":
        _app(db, "UPDATE upload_item SET stored_at = now() WHERE id = %s", item)
    _app(
        db,
        "UPDATE upload_item SET status = 'identifying', prior_status = 'received' WHERE id = %s",
        item,
    )
    # 遷移 0032 起 matched、duplicate 一定要有對到的論文：同一句補上 `paper_id`。
    paper = _paper(db) if terminal in ("matched", "duplicate") else None
    if terminal == "matched":
        assert paper is not None
        _pdf(db, owner, paper, item)
    _app(
        db,
        "UPDATE upload_item SET status = %s, prior_status = 'identifying', released_at = now(),"
        " paper_id = %s WHERE id = %s",
        terminal,
        paper,
        item,
    )
    return item


@pytest.mark.parametrize("terminal", TERMINAL)
@pytest.mark.parametrize(
    ("assignment", "message"),
    [
        ("released_at = NULL", "released_at 填了不能清空或改"),
        ("released_at = released_at + interval '1 second'", "released_at 填了不能清空或改"),
        ("status = 'identifying', prior_status = status", "終點狀態不能再變"),
        (
            "status = 'failed', prior_status = status, retention_started_at = now()",
            "終點狀態不能再變",
        ),
    ],
)
def test_released_item_cannot_be_brought_back_or_changed(
    db: TestDatabase, owner: uuid.UUID, terminal: str, assignment: str, message: str
) -> None:
    item = _released(db, owner, terminal)

    with _refused_by(ITEM_GUARD, message):
        _app(db, f"UPDATE upload_item SET {assignment} WHERE id = %s", item)


def test_stored_and_tmp_deleted_times_cannot_be_cleared_or_moved(
    db: TestDatabase, owner: uuid.UUID
) -> None:
    item = _item(db, _batch(db, owner), owner)
    _app(db, "UPDATE upload_item SET stored_at = now(), tmp_deleted_at = now() WHERE id = %s", item)

    for assignment in (
        "stored_at = NULL",
        "stored_at = stored_at + interval '1 second'",
        "tmp_deleted_at = NULL",
        "tmp_deleted_at = tmp_deleted_at + interval '1 second'",
    ):
        with _refused_by(ITEM_GUARD, "stored_at、tmp_deleted_at 填了不能清空或改"):
            _app(db, f"UPDATE upload_item SET {assignment} WHERE id = %s", item)


def test_prior_status_must_be_the_status_before(db: TestDatabase, owner: uuid.UUID) -> None:
    item = _item(db, _batch(db, owner), owner)

    with _refused_by(ITEM_GUARD, "prior_status 要是改之前的狀態"):
        _app(
            db,
            "UPDATE upload_item SET status = 'identifying', prior_status = 'failed' WHERE id = %s",
            item,
        )
    _app(
        db,
        "UPDATE upload_item SET status = 'identifying', prior_status = 'received' WHERE id = %s",
        item,
    )
    with _refused_by(ITEM_GUARD, "狀態沒變時 prior_status 不能改"):
        _app(db, "UPDATE upload_item SET prior_status = 'lookup_deferred' WHERE id = %s", item)


def test_deleted_pdf_file_cannot_be_restored(db: TestDatabase, owner: uuid.UUID) -> None:
    item = _item(db, _batch(db, owner), owner)
    pdf = _handed_over(db, owner, _paper(db), item)
    _app(db, "UPDATE pdf_file SET deleted_at = now() WHERE id = %s", pdf)

    for assignment in ("deleted_at = NULL", "deleted_at = deleted_at + interval '1 second'"):
        with _refused_by(PDF_GUARD, "標成已刪除之後不能還原"):
            _app(db, f"UPDATE pdf_file SET {assignment} WHERE id = %s", pdf)


@pytest.mark.parametrize(
    "assignment",
    [
        "id = gen_random_uuid()",
        "owner_id = gen_random_uuid()",
        "object_id = gen_random_uuid()",
        "paper_id = gen_random_uuid()",
        "sha256 = repeat('b', 64)",
        "size_bytes = size_bytes + 1",
    ],
)
def test_pdf_file_identity_and_content_cannot_change(
    db: TestDatabase, owner: uuid.UUID, assignment: str
) -> None:
    item = _item(db, _batch(db, owner), owner)
    pdf = _handed_over(db, owner, _paper(db), item)

    with _refused_by(PDF_GUARD, "不能改"):
        _app(db, f"UPDATE pdf_file SET {assignment} WHERE id = %s", pdf)


# --- 觸發器：pdf_file 只能交接還在的、勾了聲明的、已保存的項目 --------------------------------


def test_declared_item_cannot_become_matched_without_a_live_pdf_file(
    db: TestDatabase, owner: uuid.UUID
) -> None:
    """交接一定是先建 `pdf_file` 再改 matched：沒有（或只有已刪除的）`pdf_file` 時改成 matched
    被擋，不會留下「項目放掉了、物件沒人要」的空窗。沒勾聲明的項目沒有保存的 PDF，不受這條限制。"""
    item = _item(db, _batch(db, owner), owner)
    _ready(db, item)
    with _refused_by(ITEM_GUARD, "要先有 pdf_file 才能變成 matched"):
        _release_as_matched(db, item)

    pdf = _pdf(db, owner, _paper(db), item)
    _app(db, "UPDATE pdf_file SET deleted_at = now() WHERE id = %s", pdf)
    with _refused_by(ITEM_GUARD, "要先有 pdf_file 才能變成 matched"):
        _release_as_matched(db, item)

    undeclared = _item(db, _batch(db, owner, declared=False), owner)
    _app(
        db,
        "UPDATE upload_item SET status = 'identifying', prior_status = 'received' WHERE id = %s",
        undeclared,
    )
    _release_as_matched(db, undeclared, _paper(db))


def test_handover_in_one_transaction_is_accepted(db: TestDatabase, owner: uuid.UUID) -> None:
    item = _item(db, _batch(db, owner), owner)
    _ready(db, item)
    paper = _paper(db)
    with db.connect(APP_ROLE, autocommit=False) as connection:
        connection.execute(
            "INSERT INTO pdf_file (owner_id, paper_id, object_id, sha256, size_bytes,"
            " original_filename, uploaded_at, declared_at)"
            " VALUES (%s, %s, %s, %s, 1000, 'x.pdf', now(), now())",
            (owner, paper, item, SHA),
        )
        connection.execute(
            "UPDATE upload_item SET status = 'matched', prior_status = 'identifying',"
            " released_at = now(), paper_id = %s WHERE id = %s",
            (paper, item),
        )
        connection.commit()

    assert _app(db, "SELECT status FROM upload_item WHERE id = %s", item) == [("matched",)]


# matched 不在這裡：勾了聲明的 matched 一定已經有一筆 `pdf_file`，另外在
# `test_matched_item_cannot_get_a_second_pdf_file` 測（新增的觸發器先擋，因為來源已經放掉）。
@pytest.mark.parametrize("terminal", ["duplicate", "declined", "over_quota"])
def test_released_item_cannot_get_a_pdf_file(
    db: TestDatabase, owner: uuid.UUID, terminal: str
) -> None:
    item = _released(db, owner, terminal)

    with _refused_by(PDF_INSERT_GUARD, "只能交接還沒放掉的項目"):
        _pdf(db, owner, _paper(db), item)


def test_matched_item_cannot_get_a_second_pdf_file(db: TestDatabase, owner: uuid.UUID) -> None:
    item = _released(db, owner, "matched")

    with _refused_by(PDF_INSERT_GUARD, "只能交接還沒放掉的項目"):
        _pdf(db, owner, _paper(db, 2), item)


def test_matched_waits_for_a_concurrent_pdf_file_delete_and_is_refused(
    db: TestDatabase, owner: uuid.UUID
) -> None:
    """交接與刪除 PDF 同時發生：刪除的交易先把 `pdf_file` 標成已刪除、還沒提交；改成 matched 要等它
    提交，看到已刪除就被擋（沒有鎖的話會看到舊值放行，項目放掉了、PDF 也刪了，物件沒人要）。"""
    item = _item(db, _batch(db, owner), owner)
    _ready(db, item)
    pdf = _pdf(db, owner, _paper(db), item)
    outcome: list[BaseException | None] = []

    def match() -> None:
        try:
            _release_as_matched(db, item)
            outcome.append(None)
        except BaseException as error:
            outcome.append(error)

    with db.connect(APP_ROLE, autocommit=False) as deleting:
        deleting.execute("UPDATE pdf_file SET deleted_at = now() WHERE id = %s", (pdf,))
        worker = threading.Thread(target=match)
        worker.start()
        _wait_until_someone_waits_on_a_lock(db)
        deleting.commit()
    worker.join(timeout=10)

    assert not worker.is_alive()
    (error,) = outcome
    assert isinstance(error, psycopg.errors.CheckViolation)
    assert error.diag.constraint_name == ITEM_GUARD
    assert _app(db, "SELECT status, released_at FROM upload_item WHERE id = %s", item) == [
        ("identifying", None)
    ]


def test_undeclared_item_cannot_get_a_pdf_file(db: TestDatabase, owner: uuid.UUID) -> None:
    item = _item(db, _batch(db, owner, declared=False), owner)
    _ready(db, item)

    with _refused_by(PDF_INSERT_GUARD, "只能交接勾了聲明的項目"):
        _pdf(db, owner, _paper(db), item)


def test_unstored_item_cannot_get_a_pdf_file(db: TestDatabase, owner: uuid.UUID) -> None:
    item = _item(db, _batch(db, owner), owner)

    with _refused_by(PDF_INSERT_GUARD, "只能交接已經保存好的項目"):
        _pdf(db, owner, _paper(db), item)


def _wait_until_someone_waits_on_a_lock(db: TestDatabase) -> None:
    """一直查到這個資料庫有一條連線在等鎖（不睡固定的時間；10 秒內沒有就失敗）。"""
    deadline = time.monotonic() + 10
    with connect_admin(db.name) as admin:
        while time.monotonic() < deadline:
            row = admin.execute(
                "SELECT count(*) FROM pg_stat_activity"
                " WHERE datname = %s AND wait_event_type = 'Lock'",
                (db.name,),
            ).fetchone()
            if row is not None and row[0] > 0:
                return
    pytest.fail("新增 pdf_file 的交易沒有等正在放掉項目的交易")


def test_pdf_file_insert_waits_for_a_concurrent_release_and_is_refused(
    db: TestDatabase, owner: uuid.UUID
) -> None:
    """交接與放掉同時發生：放掉的交易先改了列、還沒提交；新增 `pdf_file` 要等它提交，看到已經放掉
    就被擋（沒有鎖的話會看到舊值、建出一筆指著已放掉項目的 `pdf_file`）。"""
    item = _item(db, _batch(db, owner), owner)
    _ready(db, item)
    paper = _paper(db)
    outcome: list[BaseException | None] = []

    def insert_pdf() -> None:
        try:
            _pdf(db, owner, paper, item)
            outcome.append(None)
        except BaseException as error:
            outcome.append(error)

    with db.connect(APP_ROLE, autocommit=False) as releasing:
        releasing.execute(
            "UPDATE upload_item SET status = 'over_quota', prior_status = 'identifying',"
            " released_at = now() WHERE id = %s",
            (item,),
        )
        worker = threading.Thread(target=insert_pdf)
        worker.start()
        _wait_until_someone_waits_on_a_lock(db)
        releasing.commit()
    worker.join(timeout=10)

    assert not worker.is_alive()
    (error,) = outcome
    assert isinstance(error, psycopg.errors.CheckViolation)
    assert error.diag.constraint_name == PDF_INSERT_GUARD
    assert _app(db, "SELECT count(*) FROM pdf_file") == [(0,)]


# --- 觸發器：批次建好之後只能記看過結果的時間 ---------------------------------------------


@pytest.mark.parametrize(
    "assignment",
    [
        "declared = false",
        "share_out_of_scope = true, declared = false",
        "owner_id = gen_random_uuid()",
        "id = gen_random_uuid()",
        "created_at = created_at - interval '1 day'",
    ],
)
def test_batch_cannot_change_after_it_is_created(
    db: TestDatabase, owner: uuid.UUID, assignment: str
) -> None:
    batch = _batch(db, owner)

    with _refused_by(BATCH_GUARD, "只能記看過結果的時間"):
        _app(db, f"UPDATE upload_batch SET {assignment} WHERE id = %s", batch)


def test_batch_can_record_when_results_were_seen(db: TestDatabase, owner: uuid.UUID) -> None:
    batch = _batch(db, owner)

    _app(db, "UPDATE upload_batch SET results_seen_at = now() WHERE id = %s", batch)

    assert _app(
        db, "SELECT results_seen_at IS NOT NULL FROM upload_batch WHERE id = %s", batch
    ) == [(True,)]
