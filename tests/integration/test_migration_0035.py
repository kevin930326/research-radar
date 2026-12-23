"""遷移 0035（論文的期刊名稱；ADR-0083）對真的 PostgreSQL：

- 升版：既有的論文不變、新欄位是空的（不回填）；CHECK 在：空字串與 301 個字元不行，300 個字元
  （中文也是一個字算一個）與沒有值可以。
- 降版：有任何一篇存了名稱就拒絕（比照 0032～0034）：降版失敗、版本還是最新、欄位與 CHECK 都在、資料
  一列不少，錯誤訊息不帶名稱。都沒有值時拿掉欄位與 CHECK，既有的列照樣在；再升版回到最新。
- 降到 0033：0035 先降、0034 再擋，整批退回，0035 的東西也都還在。

測試不寫死最新的版本：停在哪一版明寫，「最新」一律用 `head_revision()`。資料全是測試自己編的。
"""

import uuid
from typing import Any

import psycopg
import pytest

from tests.database import TestDatabase, connect_admin, head_revision
from tests.integration.test_migration_0016 import _alembic

CHECK = "ck_paper_journal_name_length"
COLUMN = "journal_name"


def _admin(db: TestDatabase, sql: str, *params: object) -> list[tuple[Any, ...]]:
    with connect_admin(db.name) as admin:
        cursor = admin.execute(sql, params)
        return cursor.fetchall() if cursor.description else []


def _objects(db: TestDatabase) -> tuple[bool, bool]:
    """（欄位在不在, CHECK 在不在）。"""
    column = _admin(
        db,
        "SELECT 1 FROM information_schema.columns WHERE table_schema = 'public'"
        " AND table_name = 'paper' AND column_name = %s",
        COLUMN,
    )
    check = _admin(
        db,
        "SELECT 1 FROM pg_constraint WHERE conrelid = 'paper'::regclass AND conname = %s",
        CHECK,
    )
    return bool(column), bool(check)


def _paper(db: TestDatabase, title: str = "Fake existing paper") -> uuid.UUID:
    # 指紋與抓取時間也要有值：是空的話，遷移把它們清掉也比不出來。
    ((paper,),) = _admin(
        db,
        "INSERT INTO paper (title, in_scope, lab_visible, origin, journal_issn_l,"
        " openalex_fetched_at, source_hash)"
        " VALUES (%s, true, true, 'tracked', '0276-7783', '2026-11-01 03:00+00', repeat('c', 64))"
        " RETURNING id",
        title,
    )
    return uuid.UUID(str(paper))


def _papers(db: TestDatabase) -> list[tuple[Any, ...]]:
    return _admin(db, "SELECT * FROM paper ORDER BY id")


@pytest.fixture
def at_0034(fresh_database: TestDatabase) -> TestDatabase:
    up = _alembic(fresh_database, "upgrade", "0034")
    assert up.returncode == 0, up.stdout + up.stderr
    _paper(fresh_database)
    return fresh_database


def test_upgrade_adds_an_empty_column_and_keeps_the_rows(at_0034: TestDatabase) -> None:
    db = at_0034
    before = _papers(db)
    assert _objects(db) == (False, False)

    up = _alembic(db, "upgrade", "0035")

    assert up.returncode == 0, up.stdout + up.stderr
    assert db.revisions() == {"0035"}
    assert _objects(db) == (True, True)
    assert _admin(db, "SELECT journal_name FROM paper") == [(None,)]
    # 既有的列：原本的欄位一個值都不變（新欄位接在後面、是空的）。
    assert [row[: len(before[0])] for row in _papers(db)] == before


def test_the_check_allows_one_to_300_characters(at_0034: TestDatabase) -> None:
    db = at_0034
    assert _alembic(db, "upgrade", "0035").returncode == 0

    for bad in ("", "x" * 301, "刊" * 301):
        with pytest.raises(psycopg.errors.CheckViolation) as caught:
            _admin(db, "UPDATE paper SET journal_name = %s", bad)
        assert caught.value.diag.constraint_name == CHECK
    for good in ("x", "x" * 300, "刊" * 300, None):
        _admin(db, "UPDATE paper SET journal_name = %s", good)
        assert _admin(db, "SELECT journal_name FROM paper") == [(good,)]


def test_downgrade_without_names_and_upgrade_again(at_0034: TestDatabase) -> None:
    db = at_0034
    before = _papers(db)
    up = _alembic(db, "upgrade", "head")
    assert up.returncode == 0, up.stdout + up.stderr

    down = _alembic(db, "downgrade", "0034")

    assert down.returncode == 0, down.stdout + down.stderr
    assert db.revisions() == {"0034"}
    assert _objects(db) == (False, False)
    assert _papers(db) == before

    again = _alembic(db, "upgrade", "head")

    assert again.returncode == 0, again.stdout + again.stderr
    assert db.revisions() == {head_revision()}
    assert _objects(db) == (True, True)


def test_downgrade_refuses_while_a_paper_has_a_name(at_0034: TestDatabase) -> None:
    db = at_0034
    up = _alembic(db, "upgrade", "head")
    assert up.returncode == 0, up.stdout + up.stderr
    named = _paper(db, "Fake named paper")  # 另一篇沒有名稱：一篇有值就要擋
    _admin(db, "UPDATE paper SET journal_name = 'canary-value-0035' WHERE id = %s", named)
    before = _papers(db)

    down = _alembic(db, "downgrade", "0034")

    assert down.returncode != 0
    output = down.stdout + down.stderr
    assert "0035 降版被拒" in output
    assert "paper.journal_name" in output
    # 錯誤訊息只有表與欄位名稱，不帶值。
    assert "canary-value-0035" not in output
    assert db.revisions() == {head_revision()}
    assert _objects(db) == (True, True)
    assert _papers(db) == before


def test_downgrading_to_0033_rolls_back_the_0035_step_too(at_0034: TestDatabase) -> None:
    # 0035 沒有值（這一步降得下去）、0034 的欄位有值（那一步拒絕）：整批退回，0035 的東西都還在。
    db = at_0034
    up = _alembic(db, "upgrade", "head")
    assert up.returncode == 0, up.stdout + up.stderr
    ((paper,),) = _admin(db, "SELECT id FROM paper")
    ((member,),) = _admin(
        db, "INSERT INTO member (display_name, is_admin) VALUES ('測試', false) RETURNING id"
    )
    _admin(
        db,
        "INSERT INTO upload_batch (owner_id, declared, share_out_of_scope, target_paper_id)"
        " VALUES (%s, true, false, %s)",
        member,
        paper,
    )
    before = _papers(db)

    down = _alembic(db, "downgrade", "0033")

    assert down.returncode != 0
    output = down.stdout + down.stderr
    assert "0034 降版被拒" in output
    assert "0035 降版被拒" not in output
    assert db.revisions() == {head_revision()}
    assert _objects(db) == (True, True)
    assert _papers(db) == before
