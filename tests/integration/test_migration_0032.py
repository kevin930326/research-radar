"""遷移 0032（上傳項目對到的論文與手動處理的原因、文獻庫記來源的上傳項目、標題的三連字元索引；
Story 6.4）對真的 PostgreSQL：

- 升版：既有的項目、文獻庫的列不變（新欄位是空的）；新欄位、外鍵、索引、兩個 CHECK 都在；原因只收
  三個代碼；`matched`／`duplicate`／`replace_confirm` 沒有論文由 `paper_when_matched` 擋下（比對
  約束名稱），有論文就過；其他狀態（`needs_confirm`、`needs_manual`、`mismatch_confirm`、`failed`、
  `lookup_deferred`）沒有論文照樣可以。文獻庫的來源項目要是同一位成員的（複合外鍵）。
- 降版：三個新欄位（`upload_item.paper_id`、`upload_item.manual_reason`、
  `library_item.source_upload_item_id`）任何一欄有值就拒絕（Kevin 2026-12-18 決定 2）：降版失敗、
  版本還是最新、新欄位與約束都在、資料（含新欄位的值）一列不少。都沒有值時新欄位、索引、外鍵、
  CHECK 都拿掉，既有的列照樣在；再升版回到最新。

資料全是測試自己編的。
"""

import uuid
from typing import Any

import psycopg
import pytest

from tests.database import TestDatabase, connect_admin, head_revision
from tests.integration.test_migration_0016 import _alembic

SHA = "a" * 64
CHECKS = {
    "ck_upload_item_manual_reason_values",
    "ck_upload_item_paper_when_matched",
}
INDEXES = {
    "ix_upload_item_paper_id",
    "ix_paper_title_trgm",
    "ix_library_item_source_upload_item_id_owner_id",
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


def _member(db: TestDatabase, name: str = "測試") -> uuid.UUID:
    ((member,),) = _admin(
        db, "INSERT INTO member (display_name, is_admin) VALUES (%s, false) RETURNING id", name
    )
    return uuid.UUID(str(member))


def _identifying(db: TestDatabase, member: uuid.UUID) -> uuid.UUID:
    """這位成員一批（沒勾聲明）裡一個 `identifying` 的項目。"""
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
    return item


def _seed(db: TestDatabase) -> tuple[uuid.UUID, uuid.UUID]:
    """一位成員、一篇論文、一批、一個 `identifying` 的項目、文獻庫一筆（0031 的欄位）。"""
    member = _member(db)
    # 直接用 SQL 寫（同 `test_migration_0018._paper`）：這時停在 0031，現在的寫入函式會寫之後的遷移
    # 才加的欄位。
    ((paper_id,),) = _admin(
        db,
        "INSERT INTO paper (origin, title, publication_year, journal_issn_l, in_scope, lab_visible,"
        " openalex_fetched_at, source_hash)"
        " VALUES ('tracked', 'A study of information systems', 2025, '0276-7783', true, true,"
        " '2026-11-01 03:00+00', repeat('c', 64))"
        " RETURNING id",
    )
    paper = uuid.UUID(str(paper_id))
    item = _identifying(db, member)
    _admin(
        db,
        "INSERT INTO library_item (owner_id, paper_id, added_via) VALUES (%s, %s, 'manual')",
        member,
        paper,
    )
    return item, paper


# 改成這個狀態要一起填的欄位（0028 的 CHECK：終點狀態填 `released_at`、等確認取代填保留期起算）。
_EXTRA = {
    "matched": ", released_at = now()",
    "duplicate": ", released_at = now()",
    "replace_confirm": ", retention_started_at = now()",
    "failed": ", retention_started_at = now()",
}


def _move(db: TestDatabase, item: uuid.UUID, status: str, paper: uuid.UUID | None) -> None:
    _admin(
        db,
        f"UPDATE upload_item SET status = %s, prior_status = 'identifying', paper_id = %s"
        f"{_EXTRA.get(status, '')} WHERE id = %s",
        status,
        paper,
        item,
    )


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
    with pytest.raises(psycopg.errors.ForeignKeyViolation):
        _admin(db, "UPDATE upload_item SET paper_id = %s WHERE id = %s", uuid.uuid7(), item)
    _admin(db, "UPDATE upload_item SET paper_id = %s WHERE id = %s", paper, item)
    _admin(db, "UPDATE library_item SET source_upload_item_id = %s", item)


@pytest.mark.parametrize("status", ["matched", "duplicate", "replace_confirm"])
def test_the_three_matched_statuses_need_a_paper(at_0031: TestDatabase, status: str) -> None:
    db = at_0031
    _item, paper = _seed(db)
    assert _alembic(db, "upgrade", "0032").returncode == 0
    without = _identifying(db, _member(db, "測試乙"))

    with pytest.raises(psycopg.errors.CheckViolation) as caught:
        _move(db, without, status, None)

    assert caught.value.diag.constraint_name == "ck_upload_item_paper_when_matched"
    _move(db, without, status, paper)
    assert _admin(db, "SELECT status, paper_id FROM upload_item WHERE id = %s", without) == [
        (status, paper)
    ]


@pytest.mark.parametrize(
    "status", ["needs_confirm", "needs_manual", "mismatch_confirm", "failed", "lookup_deferred"]
)
def test_the_other_statuses_can_have_no_paper(at_0031: TestDatabase, status: str) -> None:
    db = at_0031
    _seed(db)
    assert _alembic(db, "upgrade", "0032").returncode == 0
    item = _identifying(db, _member(db, "測試乙"))

    _move(db, item, status, None)

    assert _admin(db, "SELECT status, paper_id FROM upload_item WHERE id = %s", item) == [
        (status, None)
    ]


def test_the_source_upload_item_must_belong_to_the_same_member(at_0031: TestDatabase) -> None:
    db = at_0031
    _seed(db)
    assert _alembic(db, "upgrade", "0032").returncode == 0
    other = _identifying(db, _member(db, "測試乙"))

    with pytest.raises(psycopg.errors.ForeignKeyViolation) as caught:
        _admin(db, "UPDATE library_item SET source_upload_item_id = %s", other)

    assert caught.value.diag.constraint_name == "fk_library_item_source_upload_item_id_upload_item"
    with pytest.raises(psycopg.errors.ForeignKeyViolation):
        _admin(db, "UPDATE library_item SET source_upload_item_id = %s", uuid.uuid7())
    assert _admin(db, "SELECT source_upload_item_id FROM library_item") == [(None,)]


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


def _all_rows(db: TestDatabase) -> tuple[list[tuple[Any, ...]], list[tuple[Any, ...]]]:
    """兩張表的整列，含 0032 新欄位的值（降版被拒時要一列、一個值都不少）。"""
    return (
        _admin(
            db,
            "SELECT * FROM upload_item ORDER BY id",
        ),
        _admin(
            db,
            "SELECT * FROM library_item ORDER BY id",
        ),
    )


def _fill_paper_id(db: TestDatabase, item: uuid.UUID, paper: uuid.UUID) -> None:
    _move(db, item, "matched", paper)


def _fill_manual_reason(db: TestDatabase, item: uuid.UUID, paper: uuid.UUID) -> None:
    _move(db, item, "needs_manual", None)
    _admin(db, "UPDATE upload_item SET manual_reason = 'not_found' WHERE id = %s", item)


def _fill_source_upload_item(db: TestDatabase, item: uuid.UUID, paper: uuid.UUID) -> None:
    _admin(db, "UPDATE library_item SET source_upload_item_id = %s", item)


@pytest.mark.parametrize(
    ("column", "fill"),
    [
        ("upload_item.paper_id", _fill_paper_id),
        ("upload_item.manual_reason", _fill_manual_reason),
        ("library_item.source_upload_item_id", _fill_source_upload_item),
    ],
)
def test_downgrade_with_a_filled_column_is_refused_and_keeps_everything(
    at_0031: TestDatabase, column: str, fill: Any
) -> None:
    db = at_0031
    item, paper = _seed(db)
    up = _alembic(db, "upgrade", "head")
    assert up.returncode == 0, up.stdout + up.stderr
    fill(db, item, paper)
    before = _all_rows(db)
    # 只有這一欄有值（其他兩欄是空的），證明三欄各自擋得住。
    filled = {
        "upload_item.paper_id": _admin(
            db, "SELECT count(*) FROM upload_item WHERE paper_id IS NOT NULL"
        ),
        "upload_item.manual_reason": _admin(
            db, "SELECT count(*) FROM upload_item WHERE manual_reason IS NOT NULL"
        ),
        "library_item.source_upload_item_id": _admin(
            db, "SELECT count(*) FROM library_item WHERE source_upload_item_id IS NOT NULL"
        ),
    }
    assert {name: rows[0][0] for name, rows in filled.items()} == {
        name: int(name == column) for name in filled
    }

    down = _alembic(db, "downgrade", "0031")

    assert down.returncode != 0
    assert f"0032 降版被拒：{column} 有值" in down.stdout + down.stderr
    assert db.revisions() == {head_revision()}
    assert _names(db) == CHECKS | INDEXES | FOREIGN_KEYS
    assert len(_columns(db)) == 3
    assert _all_rows(db) == before
