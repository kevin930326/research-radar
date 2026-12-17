"""遷移 0032（上傳項目對到的論文與手動處理的原因、文獻庫記來源的上傳項目、標題的三連字元索引；
Story 6.4）對真的 PostgreSQL：

- 升版：既有的項目、文獻庫的列不變（新欄位是空的）；新欄位、外鍵、索引、兩個 CHECK 都在；原因只收
  三個代碼；`matched`／`duplicate`／`replace_confirm` 沒有論文擋下。
- 降版：新欄位、索引、外鍵、CHECK 都拿掉，既有的列照樣在；再升版回到 head。

資料全是測試自己編的。
"""

import uuid
from typing import Any

import psycopg
import pytest

from radar.repo.db import Database
from tests.database import TestDatabase, connect_admin, head_revision
from tests.integration.test_migration_0016 import _alembic
from tests.llm_support import create_paper

SHA = "a" * 64
CHECKS = {
    "ck_upload_item_manual_reason_values",
    "ck_upload_item_paper_when_matched",
}
INDEXES = {
    "ix_upload_item_paper_id",
    "ix_paper_title_trgm",
    "ix_library_item_source_upload_item_id",
}
FOREIGN_KEYS = {
    "fk_upload_item_paper_id_paper",
    "fk_library_item_source_upload_item_id_upload_item",
}


def _admin(db: TestDatabase, sql: str, *params: object) -> list[tuple[Any, ...]]:
    with connect_admin(db.name) as admin:
        cursor = admin.execute(sql, params)
        return cursor.fetchall() if cursor.description else []


def _names(db: TestDatabase) -> set[str]:
    constraints = _admin(db, "SELECT conname FROM pg_constraint")
    indexes = _admin(db, "SELECT indexname FROM pg_indexes WHERE schemaname = 'public'")
    return {row[0] for row in constraints + indexes} & (CHECKS | INDEXES | FOREIGN_KEYS)


def _columns(db: TestDatabase) -> set[tuple[str, str]]:
    rows = _admin(
        db,
        "SELECT table_name, column_name FROM information_schema.columns"
        " WHERE table_schema = 'public' AND column_name IN"
        " ('paper_id', 'manual_reason', 'source_upload_item_id')"
        " AND table_name IN ('upload_item', 'library_item')",
    )
    new = {
        ("upload_item", "paper_id"),
        ("upload_item", "manual_reason"),
        ("library_item", "source_upload_item_id"),
    }
    return {(table, column) for table, column in rows} & new


def _seed(db: TestDatabase) -> tuple[uuid.UUID, uuid.UUID]:
    """一位成員、一篇論文、一批、一個 `identifying` 的項目、文獻庫一筆（0031 的欄位）。"""
    ((member,),) = _admin(
        db, "INSERT INTO member (display_name, is_admin) VALUES ('測試', false) RETURNING id"
    )
    paper = create_paper(Database(db.app_url, connect_timeout=5, pool_size=1), doi="10.1/m")
    ((batch,),) = _admin(
        db,
        "INSERT INTO upload_batch (owner_id, declared, share_out_of_scope)"
        " VALUES (%s, false, false) RETURNING id",
        member,
    )
    item = uuid.uuid7()
    _admin(
        db,
        "INSERT INTO upload_item (id, batch_id, owner_id, sha256, size_bytes, original_filename)"
        " VALUES (%s, %s, %s, %s, 10, 'x.pdf')",
        item,
        batch,
        member,
        SHA,
    )
    _admin(
        db,
        "UPDATE upload_item SET status = 'identifying', prior_status = 'received' WHERE id = %s",
        item,
    )
    _admin(
        db,
        "INSERT INTO library_item (owner_id, paper_id, added_via) VALUES (%s, %s, 'manual')",
        member,
        paper,
    )
    return item, paper


def _rows(db: TestDatabase) -> tuple[list[tuple[Any, ...]], list[tuple[Any, ...]]]:
    return (
        _admin(db, "SELECT id, status, sha256 FROM upload_item ORDER BY id"),
        _admin(db, "SELECT id, owner_id, paper_id, added_via FROM library_item ORDER BY id"),
    )


@pytest.fixture
def at_0031(fresh_database: TestDatabase) -> TestDatabase:
    up = _alembic(fresh_database, "upgrade", "0031")
    assert up.returncode == 0, up.stdout + up.stderr
    return fresh_database


def test_upgrade_adds_the_columns_and_keeps_the_rows(at_0031: TestDatabase) -> None:
    db = at_0031
    item, paper = _seed(db)
    before = _rows(db)
    assert _names(db) == set()

    up = _alembic(db, "upgrade", "0032")

    assert up.returncode == 0, up.stdout + up.stderr
    assert db.revisions() == {"0032"}
    assert _rows(db) == before
    assert _names(db) == CHECKS | INDEXES | FOREIGN_KEYS
    assert _admin(db, "SELECT paper_id, manual_reason FROM upload_item") == [(None, None)]
    assert _admin(db, "SELECT source_upload_item_id FROM library_item") == [(None,)]
    with pytest.raises(psycopg.errors.CheckViolation):
        _admin(db, "UPDATE upload_item SET manual_reason = 'other' WHERE id = %s", item)
    for reason in ("not_found", "non_research", "identifier_conflict"):
        _admin(db, "UPDATE upload_item SET manual_reason = %s WHERE id = %s", reason, item)
    with pytest.raises(psycopg.errors.CheckViolation):
        _admin(
            db,
            "UPDATE upload_item SET status = 'matched', prior_status = 'identifying',"
            " released_at = now() WHERE id = %s",
            item,
        )
    with pytest.raises(psycopg.errors.ForeignKeyViolation):
        _admin(db, "UPDATE upload_item SET paper_id = %s WHERE id = %s", uuid.uuid7(), item)
    _admin(db, "UPDATE upload_item SET paper_id = %s WHERE id = %s", paper, item)
    _admin(db, "UPDATE library_item SET source_upload_item_id = %s", item)


def test_downgrade_removes_everything_and_upgrade_again_reaches_head(
    at_0031: TestDatabase,
) -> None:
    db = at_0031
    _seed(db)
    before = _rows(db)
    up = _alembic(db, "upgrade", "head")
    assert up.returncode == 0, up.stdout + up.stderr

    down = _alembic(db, "downgrade", "0031")

    assert down.returncode == 0, down.stdout + down.stderr
    assert db.revisions() == {"0031"}
    assert _names(db) == set()
    assert _columns(db) == set()
    assert _rows(db) == before

    again = _alembic(db, "upgrade", "head")

    assert again.returncode == 0, again.stdout + again.stderr
    assert db.revisions() == {head_revision()}
    assert _names(db) == CHECKS | INDEXES | FOREIGN_KEYS
