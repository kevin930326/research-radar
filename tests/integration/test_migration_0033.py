"""遷移 0033（手填書目的期刊或出處、成員填的 DOI；Story 6.5a）對真的 PostgreSQL：

- 升版：既有的論文不變（新欄位是空的）；兩欄、三個 CHECK 都在；兩欄有值時不能是空字串；只有
  `origin = 'manual'` 的論文可以有值（比對約束名稱）。手填書目兩欄都空也可以（不加「一定有值」的
  CHECK）。
- 降版：任何一欄有值就拒絕（比照 0032，Kevin 2026-12-18 決定 2）：降版失敗、版本還是最新、欄位與
  約束都在、資料一列不少。都沒有值時拿掉兩欄與 CHECK，既有的列照樣在；再升版回到最新。
- Codex R3-02：升到最新、0032 的欄位有值、0033 的欄位沒有值，一路降到 0031 以下 → 0033 先降、0032
  再擋，整批退回：版本還是最新、0033 的欄位與資料都在。

資料全是測試自己編的。
"""

import uuid
from typing import Any

import psycopg
import pytest

from tests.database import TestDatabase, connect_admin, head_revision
from tests.integration.test_migration_0016 import _alembic

SHA = "b" * 64
CHECKS = {
    "ck_paper_manual_venue_not_empty",
    "ck_paper_manual_doi_not_empty",
    "ck_paper_manual_fields_only_when_manual",
}
COLUMNS = {"manual_venue", "manual_doi"}
MANUAL_TITLE = "Fake manual entry title"


def _admin(db: TestDatabase, sql: str, *params: object) -> list[tuple[Any, ...]]:
    with connect_admin(db.name) as admin:
        cursor = admin.execute(sql, params)
        return cursor.fetchall() if cursor.description else []


def _checks(db: TestDatabase) -> set[str]:
    rows = _admin(db, "SELECT conname FROM pg_constraint WHERE conrelid = 'paper'::regclass")
    return {row[0] for row in rows} & CHECKS


def _columns(db: TestDatabase) -> set[str]:
    rows = _admin(
        db,
        "SELECT column_name FROM information_schema.columns"
        " WHERE table_schema = 'public' AND table_name = 'paper'",
    )
    return {row[0] for row in rows} & COLUMNS


def _manual_paper(db: TestDatabase) -> uuid.UUID:
    ((paper,),) = _admin(
        db,
        "INSERT INTO paper (title, in_scope, lab_visible, origin)"
        " VALUES (%s, false, false, 'manual') RETURNING id",
        MANUAL_TITLE,
    )
    return uuid.UUID(str(paper))


def _papers(db: TestDatabase) -> list[tuple[Any, ...]]:
    return _admin(db, "SELECT * FROM paper ORDER BY id")


@pytest.fixture
def at_0032(fresh_database: TestDatabase) -> TestDatabase:
    up = _alembic(fresh_database, "upgrade", "0032")
    assert up.returncode == 0, up.stdout + up.stderr
    # 直接用 SQL 寫（同 `test_migration_0018._paper`）：這時停在 0032，現在的寫入函式會寫之後的遷移
    # 才加的欄位。
    _admin(
        fresh_database,
        "INSERT INTO paper (origin, title, publication_year, journal_issn_l, in_scope, lab_visible,"
        " openalex_fetched_at, source_hash)"
        " VALUES ('tracked', 'A study of information systems', 2025, '0276-7783', true, true,"
        " '2026-11-01 03:00+00', repeat('c', 64))",
    )
    return fresh_database


def test_upgrade_adds_the_columns_and_keeps_the_rows(at_0032: TestDatabase) -> None:
    db = at_0032
    before = _papers(db)
    assert _checks(db) == set()
    assert _columns(db) == set()

    up = _alembic(db, "upgrade", "0033")

    assert up.returncode == 0, up.stdout + up.stderr
    assert db.revisions() == {"0033"}
    assert _checks(db) == CHECKS
    assert _columns(db) == COLUMNS
    assert _admin(db, "SELECT manual_venue, manual_doi FROM paper") == [(None, None)]
    # 既有的列：原本的欄位一個值都不變（新欄位接在後面、都是空的）。
    assert [row[: len(before[0])] for row in _papers(db)] == before


@pytest.mark.parametrize("column", sorted(COLUMNS))
def test_only_manual_papers_can_have_the_new_columns(at_0032: TestDatabase, column: str) -> None:
    db = at_0032
    assert _alembic(db, "upgrade", "0033").returncode == 0
    manual = _manual_paper(db)

    with pytest.raises(psycopg.errors.CheckViolation) as caught:
        _admin(db, f"UPDATE paper SET {column} = 'x' WHERE origin <> 'manual'")
    assert caught.value.diag.constraint_name == "ck_paper_manual_fields_only_when_manual"
    with pytest.raises(psycopg.errors.CheckViolation) as empty:
        _admin(db, f"UPDATE paper SET {column} = '' WHERE id = %s", manual)
    assert empty.value.diag.constraint_name == f"ck_paper_{column}_not_empty"

    _admin(db, f"UPDATE paper SET {column} = 'x' WHERE id = %s", manual)
    assert _admin(db, f"SELECT {column} FROM paper WHERE id = %s", manual) == [("x",)]


def test_a_manual_paper_may_leave_both_columns_empty(at_0032: TestDatabase) -> None:
    db = at_0032
    assert _alembic(db, "upgrade", "0033").returncode == 0

    manual = _manual_paper(db)

    assert _admin(db, "SELECT manual_venue, manual_doi FROM paper WHERE id = %s", manual) == [
        (None, None)
    ]


def test_downgrade_removes_everything_and_upgrade_again_reaches_head(
    at_0032: TestDatabase,
) -> None:
    db = at_0032
    up = _alembic(db, "upgrade", "head")
    assert up.returncode == 0, up.stdout + up.stderr
    _manual_paper(db)  # 手填書目兩欄都空：降得下去
    before = _admin(db, "SELECT id, title, origin FROM paper ORDER BY id")

    down = _alembic(db, "downgrade", "0032")

    assert down.returncode == 0, down.stdout + down.stderr
    assert db.revisions() == {"0032"}
    assert _checks(db) == set()
    assert _columns(db) == set()
    assert _admin(db, "SELECT id, title, origin FROM paper ORDER BY id") == before

    again = _alembic(db, "upgrade", "head")

    assert again.returncode == 0, again.stdout + again.stderr
    assert db.revisions() == {head_revision()}
    assert _checks(db) == CHECKS


@pytest.mark.parametrize("column", sorted(COLUMNS))
def test_downgrade_refuses_while_a_column_has_a_value(at_0032: TestDatabase, column: str) -> None:
    db = at_0032
    up = _alembic(db, "upgrade", "head")
    assert up.returncode == 0, up.stdout + up.stderr
    manual = _manual_paper(db)
    _admin(db, f"UPDATE paper SET {column} = 'canary-value-0033' WHERE id = %s", manual)
    before = _papers(db)

    down = _alembic(db, "downgrade", "0032")

    assert down.returncode != 0
    assert f"paper.{column}" in down.stdout + down.stderr
    # 錯誤訊息只有表與欄位名稱，不帶值。
    assert "canary-value-0033" not in down.stdout + down.stderr
    assert db.revisions() == {head_revision()}
    assert _checks(db) == CHECKS
    assert _columns(db) == COLUMNS
    assert _papers(db) == before


def _with_a_0032_value(db: TestDatabase) -> None:
    """0032 的一欄有值：一位成員、一批、一個 `needs_manual`、記了原因的項目。"""
    ((member,),) = _admin(
        db, "INSERT INTO member (display_name, is_admin) VALUES ('測試', false) RETURNING id"
    )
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
        "UPDATE upload_item SET status = 'needs_manual', prior_status = 'received',"
        " manual_reason = 'not_found' WHERE id = %s",
        item,
    )


def test_downgrading_below_0031_rolls_back_the_0033_step_too(at_0032: TestDatabase) -> None:
    # Codex R3-02：0033 的欄位沒有值（這一步降得下去）、0032 的欄位有值（那一步拒絕）。一路降到
    # 0030：整批退回，0033 已經降掉的那一步也回來——版本是最新、兩欄與 CHECK 都在、資料一列不少。
    db = at_0032
    up = _alembic(db, "upgrade", "head")
    assert up.returncode == 0, up.stdout + up.stderr
    _manual_paper(db)
    _with_a_0032_value(db)
    papers = _papers(db)
    items = _admin(db, "SELECT * FROM upload_item ORDER BY id")

    down = _alembic(db, "downgrade", "0030")

    assert down.returncode != 0
    assert "0032 降版被拒" in down.stdout + down.stderr
    assert db.revisions() == {head_revision()}
    assert _checks(db) == CHECKS
    assert _columns(db) == COLUMNS
    assert _papers(db) == papers
    assert _admin(db, "SELECT * FROM upload_item ORDER BY id") == items
