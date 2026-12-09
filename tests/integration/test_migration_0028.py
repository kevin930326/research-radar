"""遷移 0028（上傳的三張表，Story 6.1、ADR-0075）對真的 PostgreSQL：降版、升版、權限、CHECK、
複合外鍵、部分唯一索引、觸發器。

資料庫擋的每一條都用應用程式角色「繞過狀態函式直接寫 SQL」證明真的被擋（ADR-0075 的清單）：
- 值：狀態與上一個狀態只收 13 個值；SHA-256 是 64 位小寫十六進位；大小是正數；`share_out_of_scope`
  只有 `declared` 為假時可以是真；`pdf_file` 的取得方式、處理方式、版本只收固定值。
- 擁有者：`upload_item` 的擁有者和批次不同、`pdf_file` 的擁有者和項目不同，都被複合外鍵擋。
- 唯一：物件編號唯一；（擁有者, 論文）只算還沒刪的唯一。
- 放掉了不能變回來：`released_at` 不能清空或改；終點狀態不能再變；改狀態時 `prior_status` 一定是改
  之前的值；放掉 ⇔ 終點狀態；`pdf_file` 標成已刪除不能還原。
- 應用程式角色沒有 DELETE。

資料全是測試自己編的（假名字、`10.1/u*` 這種假 DOI、幾個位元組的假內容）。
"""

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


@contextmanager
def _refused_by(constraint: str) -> Iterator[None]:
    """這一句要被資料庫的 `constraint`（CHECK 或觸發器）擋下；看錯誤的 constraint_name。"""
    with pytest.raises(psycopg.errors.CheckViolation) as caught:
        yield
    assert caught.value.diag.constraint_name == constraint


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


def _matched(db: TestDatabase, item: uuid.UUID) -> None:
    """繞過狀態函式、照規則把項目走到 matched（每一步都寫對 prior_status）。"""
    _app(db, "UPDATE upload_item SET stored_at = now() WHERE id = %s", item)
    _app(
        db,
        "UPDATE upload_item SET status = 'identifying', prior_status = 'received' WHERE id = %s",
        item,
    )
    _app(
        db,
        "UPDATE upload_item SET status = 'matched', prior_status = 'identifying',"
        " released_at = now() WHERE id = %s",
        item,
    )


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
    _matched(db, item)
    _pdf(db, owner, _paper(db), item)
    guards = {"upload_item_release_guard", "pdf_file_delete_guard"}
    assert guards <= _functions(db)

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
    with pytest.raises(psycopg.errors.CheckViolation, match="share_requires_undeclared"):
        _app(
            db,
            "INSERT INTO upload_batch (owner_id, declared, share_out_of_scope)"
            " VALUES (%s, true, true)",
            owner,
        )


@pytest.mark.parametrize(
    ("changes", "constraint"),
    [
        ({"status": "lost", "prior_status": "received"}, "status_values"),
        ({"status": "identifying", "prior_status": "lost"}, "prior_status_values"),
        ({"status": "identifying"}, "initial_status"),
        ({"status": "identifying", "prior_status": "identifying"}, "prior_status_differs"),
        ({"sha256": "A" * 64}, "sha256_format"),
        ({"sha256": "a" * 63}, "sha256_format"),
        ({"size_bytes": 0}, "size_positive"),
        ({"original_filename": ""}, "original_filename_not_empty"),
        ({"page_count": 0}, "page_count_positive"),
        ({"released_at": "2026-12-09T00:00:00Z"}, "released_iff_terminal"),
        (
            {"status": "failed", "prior_status": "identifying"},
            "retention_when_waiting",
        ),
    ],
)
def test_upload_item_checks(
    db: TestDatabase, owner: uuid.UUID, changes: dict[str, object], constraint: str
) -> None:
    batch = _batch(db, owner)
    with pytest.raises(psycopg.errors.CheckViolation, match=constraint):
        _item(db, batch, owner, **changes)


def test_terminal_item_must_be_released(db: TestDatabase, owner: uuid.UUID) -> None:
    item = _item(db, _batch(db, owner), owner)
    _app(
        db,
        "UPDATE upload_item SET status = 'identifying', prior_status = 'received' WHERE id = %s",
        item,
    )
    with pytest.raises(psycopg.errors.CheckViolation, match="released_iff_terminal"):
        _app(
            db,
            "UPDATE upload_item SET status = 'expired', prior_status = 'identifying' WHERE id = %s",
            item,
        )


@pytest.mark.parametrize(
    ("changes", "constraint"),
    [
        ({"acquisition": "pirate"}, "acquisition_values"),
        ({"processing": "extract"}, "processing_values"),
        ({"version": "draft"}, "version_values"),
        ({"sha256": "x"}, "sha256_format"),
        ({"size_bytes": -1}, "size_positive"),
    ],
)
def test_pdf_file_checks(
    db: TestDatabase, owner: uuid.UUID, changes: dict[str, object], constraint: str
) -> None:
    item = _item(db, _batch(db, owner), owner)
    _matched(db, item)
    with pytest.raises(psycopg.errors.CheckViolation, match=constraint):
        _pdf(db, owner, _paper(db), item, **changes)


def test_pdf_file_defaults(db: TestDatabase, owner: uuid.UUID) -> None:
    item = _item(db, _batch(db, owner), owner)
    _matched(db, item)
    pdf = _pdf(db, owner, _paper(db), item)

    assert _app(
        db, "SELECT acquisition, license, processing, version FROM pdf_file WHERE id = %s", pdf
    ) == [(None, None, "store_only", "unknown")]


# --- 擁有者與唯一 -------------------------------------------------------------------------------


def test_item_owner_must_be_the_batch_owner(db: TestDatabase, owner: uuid.UUID) -> None:
    other = _member(db, "測試乙")
    batch = _batch(db, owner)

    with pytest.raises(psycopg.errors.ForeignKeyViolation, match="fk_upload_item_batch_id"):
        _item(db, batch, other)


def test_item_owner_cannot_be_changed_to_follow_another_batch(
    db: TestDatabase, owner: uuid.UUID
) -> None:
    other = _member(db, "測試乙")
    item = _item(db, _batch(db, owner), owner)
    other_batch = _batch(db, other)

    with _refused_by("tg_upload_item_release_guard"):
        _app(
            db,
            "UPDATE upload_item SET batch_id = %s, owner_id = %s WHERE id = %s",
            other_batch,
            other,
            item,
        )


def test_pdf_file_owner_must_be_the_item_owner(db: TestDatabase, owner: uuid.UUID) -> None:
    other = _member(db, "測試乙")
    item = _item(db, _batch(db, owner), owner)
    _matched(db, item)

    with pytest.raises(psycopg.errors.ForeignKeyViolation, match="fk_pdf_file_object_id"):
        _pdf(db, other, _paper(db), item)


def test_object_id_is_unique(db: TestDatabase, owner: uuid.UUID) -> None:
    item = _item(db, _batch(db, owner), owner)
    _matched(db, item)
    _pdf(db, owner, _paper(db, 1), item, deleted_at="2026-12-09T01:00:00Z")

    with pytest.raises(psycopg.errors.UniqueViolation, match="uq_pdf_file_object_id"):
        _pdf(db, owner, _paper(db, 2), item)


def test_one_live_pdf_per_owner_and_paper(db: TestDatabase, owner: uuid.UUID) -> None:
    batch = _batch(db, owner)
    paper = _paper(db)
    first, second, third = (_item(db, batch, owner) for _ in range(3))
    for item in (first, second, third):
        _matched(db, item)
    old = _pdf(db, owner, paper, first)

    with pytest.raises(psycopg.errors.UniqueViolation, match="uq_pdf_file_owner_id_paper_id_live"):
        _pdf(db, owner, paper, second)

    # 舊的標成已刪除之後可以有新的；已刪除的不算進唯一。
    _app(db, "UPDATE pdf_file SET deleted_at = now() WHERE id = %s", old)
    _pdf(db, owner, paper, second)
    other = _member(db, "測試乙")
    other_item = _item(db, _batch(db, other), other)
    _matched(db, other_item)
    _pdf(db, other, paper, other_item)
    with pytest.raises(psycopg.errors.UniqueViolation):
        _pdf(db, owner, paper, third)


# --- 觸發器：放掉了不能變回來 ---------------------------------------------------------------------


def _declined(db: TestDatabase, owner: uuid.UUID) -> uuid.UUID:
    item = _item(db, _batch(db, owner), owner)
    for current, target in (("received", "identifying"), ("identifying", "needs_manual")):
        _app(
            db,
            "UPDATE upload_item SET status = %s, prior_status = %s WHERE id = %s",
            target,
            current,
            item,
        )
    _app(
        db,
        "UPDATE upload_item SET status = 'declined', prior_status = 'needs_manual',"
        " released_at = now() WHERE id = %s",
        item,
    )
    return item


@pytest.mark.parametrize(
    "assignment",
    [
        "released_at = NULL",
        "released_at = released_at + interval '1 second'",
        "status = 'needs_manual', prior_status = 'declined', released_at = NULL",
        "status = 'expired', prior_status = 'declined'",
    ],
)
def test_released_item_cannot_be_brought_back_or_changed(
    db: TestDatabase, owner: uuid.UUID, assignment: str
) -> None:
    item = _declined(db, owner)

    with _refused_by("tg_upload_item_release_guard"):
        _app(db, f"UPDATE upload_item SET {assignment} WHERE id = %s", item)


def test_prior_status_must_be_the_status_before(db: TestDatabase, owner: uuid.UUID) -> None:
    item = _item(db, _batch(db, owner), owner)

    with _refused_by("tg_upload_item_release_guard"):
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
    with _refused_by("tg_upload_item_release_guard"):
        _app(db, "UPDATE upload_item SET prior_status = 'lookup_deferred' WHERE id = %s", item)


def test_deleted_pdf_file_cannot_be_restored(db: TestDatabase, owner: uuid.UUID) -> None:
    item = _item(db, _batch(db, owner), owner)
    _matched(db, item)
    pdf = _pdf(db, owner, _paper(db), item)
    _app(db, "UPDATE pdf_file SET deleted_at = now() WHERE id = %s", pdf)

    for assignment in ("deleted_at = NULL", "deleted_at = deleted_at + interval '1 second'"):
        with _refused_by("tg_pdf_file_delete_guard"):
            _app(db, f"UPDATE pdf_file SET {assignment} WHERE id = %s", pdf)
    with _refused_by("tg_pdf_file_delete_guard"):
        _app(db, "UPDATE pdf_file SET object_id = gen_random_uuid() WHERE id = %s", pdf)
