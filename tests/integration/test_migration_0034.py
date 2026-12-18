"""遷移 0034（論文頁上傳的目標論文；Story 6.5b）對真的 PostgreSQL：

- 升版：既有的批次不變（新欄位是空的）；欄位、外鍵、索引、CHECK、觸發器都在。沒勾聲明的批次不能
  有目標（CHECK）；目標要是存在的論文（外鍵），被批次指著的論文刪不掉；建好之後目標不能改、不能清掉
  （觸發器）。
- 降版：有任何一批記著目標就拒絕（比照 0032、0033）：降版失敗、版本還是最新、欄位與約束都在、資料
  一列不少，錯誤訊息不帶值。都沒有值時拿掉全部，既有的列照樣在；再升版回到最新。
- 降到 0032：0034 先降、0033 再擋，整批退回，0034 的東西也都還在。
- 降到 0031：0034、0033 先降、0032 再擋，整批退回，前兩步的東西也都還在（審查 Q8）。

測試不寫死最新的版本：停在哪一版明寫，「最新」一律用 `head_revision()`。資料全是測試自己編的。
"""

import uuid
from typing import Any

import psycopg
import pytest

from tests.database import TestDatabase, connect_admin, head_revision
from tests.integration.test_migration_0016 import _alembic

CHECK = "ck_upload_batch_target_requires_declared"
FOREIGN_KEY = "fk_upload_batch_target_paper_id_paper"
INDEX = "ix_upload_batch_target_paper_id"
TRIGGER = "tg_upload_batch_target_guard"
FUNCTION = "upload_batch_target_guard"


def _admin(db: TestDatabase, sql: str, *params: object) -> list[tuple[Any, ...]]:
    with connect_admin(db.name) as admin:
        cursor = admin.execute(sql, params)
        return cursor.fetchall() if cursor.description else []


def _objects(db: TestDatabase) -> dict[str, bool]:
    """0034 加的每一樣東西在不在。"""
    constraints = {
        row[0]
        for row in _admin(
            db, "SELECT conname FROM pg_constraint WHERE conrelid = 'upload_batch'::regclass"
        )
    }
    column = _admin(
        db,
        "SELECT count(*) FROM information_schema.columns WHERE table_schema = 'public'"
        " AND table_name = 'upload_batch' AND column_name = 'target_paper_id'",
    ) == [(1,)]
    index = _admin(db, "SELECT count(*) FROM pg_indexes WHERE indexname = %s", INDEX) == [(1,)]
    trigger = _admin(
        db, "SELECT count(*) FROM pg_trigger WHERE tgname = %s AND NOT tgisinternal", TRIGGER
    ) == [(1,)]
    function = _admin(db, "SELECT count(*) FROM pg_proc WHERE proname = %s", FUNCTION) == [(1,)]
    return {
        "column": column,
        "check": CHECK in constraints,
        "foreign_key": FOREIGN_KEY in constraints,
        "index": index,
        "trigger": trigger,
        "function": function,
    }


ALL = dict.fromkeys(("column", "check", "foreign_key", "index", "trigger", "function"), True)
NONE = dict.fromkeys(ALL, False)


def _member(db: TestDatabase) -> uuid.UUID:
    ((member,),) = _admin(
        db, "INSERT INTO member (display_name, is_admin) VALUES ('測試', false) RETURNING id"
    )
    return uuid.UUID(str(member))


def _batch(db: TestDatabase, member: uuid.UUID, *, declared: bool) -> uuid.UUID:
    ((batch,),) = _admin(
        db,
        "INSERT INTO upload_batch (owner_id, declared, share_out_of_scope)"
        " VALUES (%s, %s, false) RETURNING id",
        member,
        declared,
    )
    return uuid.UUID(str(batch))


def _paper(db: TestDatabase, title: str = "Fake target paper") -> uuid.UUID:
    ((paper,),) = _admin(
        db,
        "INSERT INTO paper (title, in_scope, lab_visible, origin)"
        " VALUES (%s, true, true, 'tracked') RETURNING id",
        title,
    )
    return uuid.UUID(str(paper))


def _batches(db: TestDatabase) -> list[tuple[Any, ...]]:
    return _admin(
        db, "SELECT id, owner_id, declared, share_out_of_scope FROM upload_batch ORDER BY id"
    )


@pytest.fixture
def at_0033(fresh_database: TestDatabase) -> TestDatabase:
    up = _alembic(fresh_database, "upgrade", "0033")
    assert up.returncode == 0, up.stdout + up.stderr
    member = _member(fresh_database)
    _batch(fresh_database, member, declared=False)
    _batch(fresh_database, member, declared=True)
    return fresh_database


def test_upgrade_adds_everything_and_keeps_the_rows(at_0033: TestDatabase) -> None:
    db = at_0033
    before = _batches(db)
    assert _objects(db) == NONE

    up = _alembic(db, "upgrade", "0034")

    assert up.returncode == 0, up.stdout + up.stderr
    assert db.revisions() == {"0034"}
    assert _objects(db) == ALL
    assert _batches(db) == before
    assert _admin(db, "SELECT target_paper_id FROM upload_batch") == [(None,), (None,)]


def test_the_database_guards_the_target(at_0033: TestDatabase) -> None:
    db = at_0033
    assert _alembic(db, "upgrade", "0034").returncode == 0
    member = _member(db)
    paper = _paper(db)
    other = _paper(db, "Another fake paper")

    with pytest.raises(psycopg.errors.CheckViolation) as undeclared:
        _admin(
            db,
            "INSERT INTO upload_batch (owner_id, declared, share_out_of_scope, target_paper_id)"
            " VALUES (%s, false, false, %s)",
            member,
            paper,
        )
    assert undeclared.value.diag.constraint_name == CHECK
    with pytest.raises(psycopg.errors.ForeignKeyViolation):
        _admin(
            db,
            "INSERT INTO upload_batch (owner_id, declared, share_out_of_scope, target_paper_id)"
            " VALUES (%s, true, false, %s)",
            member,
            uuid.uuid7(),
        )
    ((batch,),) = _admin(
        db,
        "INSERT INTO upload_batch (owner_id, declared, share_out_of_scope, target_paper_id)"
        " VALUES (%s, true, false, %s) RETURNING id",
        member,
        paper,
    )
    for value in (other, None):
        with pytest.raises(psycopg.errors.CheckViolation) as changed:
            _admin(db, "UPDATE upload_batch SET target_paper_id = %s WHERE id = %s", value, batch)
        assert changed.value.diag.constraint_name == TRIGGER
    # 沒有目標的批次也不能補上目標。
    plain = _batch(db, member, declared=True)
    with pytest.raises(psycopg.errors.CheckViolation):
        _admin(db, "UPDATE upload_batch SET target_paper_id = %s WHERE id = %s", paper, plain)
    with pytest.raises(psycopg.errors.ForeignKeyViolation):
        _admin(db, "DELETE FROM paper WHERE id = %s", paper)
    assert _admin(db, "SELECT target_paper_id FROM upload_batch WHERE id = %s", batch) == [(paper,)]


def test_downgrade_removes_everything_and_upgrade_again_reaches_head(
    at_0033: TestDatabase,
) -> None:
    db = at_0033
    up = _alembic(db, "upgrade", "head")
    assert up.returncode == 0, up.stdout + up.stderr
    before = _batches(db)

    down = _alembic(db, "downgrade", "0033")

    assert down.returncode == 0, down.stdout + down.stderr
    assert db.revisions() == {"0033"}
    assert _objects(db) == NONE
    assert _batches(db) == before

    again = _alembic(db, "upgrade", "head")

    assert again.returncode == 0, again.stdout + again.stderr
    assert db.revisions() == {head_revision()}
    assert _objects(db) == ALL


def test_downgrade_refuses_while_a_target_is_set(at_0033: TestDatabase) -> None:
    db = at_0033
    up = _alembic(db, "upgrade", "head")
    assert up.returncode == 0, up.stdout + up.stderr
    paper = _paper(db)
    _admin(
        db,
        "INSERT INTO upload_batch (owner_id, declared, share_out_of_scope, target_paper_id)"
        " VALUES (%s, true, false, %s)",
        _member(db),
        paper,
    )
    before = _admin(db, "SELECT * FROM upload_batch ORDER BY id")

    down = _alembic(db, "downgrade", "0033")

    assert down.returncode != 0
    output = down.stdout + down.stderr
    assert "0034 降版被拒" in output
    assert "upload_batch.target_paper_id" in output
    # 錯誤訊息只有表與欄位名稱，不帶值。
    assert str(paper) not in output
    assert db.revisions() == {head_revision()}
    assert _objects(db) == ALL
    assert _admin(db, "SELECT * FROM upload_batch ORDER BY id") == before


def _paper_rows(db: TestDatabase) -> list[tuple[Any, ...]]:
    return _admin(db, "SELECT * FROM paper ORDER BY id")


def _later_columns(db: TestDatabase) -> set[str]:
    """0032（`upload_item.paper_id`、`manual_reason`）與 0033（`paper.manual_venue`、`manual_doi`）
    加的欄位，現在還在的。"""
    rows = _admin(
        db,
        "SELECT table_name || '.' || column_name FROM information_schema.columns"
        " WHERE table_schema = 'public' AND (table_name, column_name) IN"
        " (('upload_item', 'paper_id'), ('upload_item', 'manual_reason'),"
        " ('paper', 'manual_venue'), ('paper', 'manual_doi'))",
    )
    return {row[0] for row in rows}


LATER_COLUMNS = {
    "upload_item.paper_id",
    "upload_item.manual_reason",
    "paper.manual_venue",
    "paper.manual_doi",
}


def test_downgrading_to_0032_rolls_back_the_0034_step_too(at_0033: TestDatabase) -> None:
    # 0034 沒有值（這一步降得下去）、0033 的欄位有值（那一步拒絕）。降到 0032：整批退回，0034
    # 已經降掉的那一步也回來——版本是最新、0034 的東西都在、資料整列一樣（審查 Q8：原本名稱寫
    # below 0032，實際是降到 0032、由 0033 擋下）。
    db = at_0033
    up = _alembic(db, "upgrade", "head")
    assert up.returncode == 0, up.stdout + up.stderr
    _admin(
        db,
        "INSERT INTO paper (title, in_scope, lab_visible, origin, manual_venue)"
        " VALUES ('Fake manual entry', false, false, 'manual', 'Fake venue')",
    )
    batches = _admin(db, "SELECT * FROM upload_batch ORDER BY id")
    papers = _paper_rows(db)

    down = _alembic(db, "downgrade", "0032")

    assert down.returncode != 0
    assert "0033 降版被拒" in down.stdout + down.stderr
    assert db.revisions() == {head_revision()}
    assert _objects(db) == ALL
    assert _later_columns(db) == LATER_COLUMNS
    assert _admin(db, "SELECT * FROM upload_batch ORDER BY id") == batches
    assert _paper_rows(db) == papers


def test_downgrading_to_0031_rolls_back_the_0034_and_0033_steps_too(
    at_0033: TestDatabase,
) -> None:
    # 審查 Q8：0034、0033 都沒有值（兩步都降得下去）、0032 的欄位有值（那一步拒絕）。降到 0031：
    # 整批退回，前兩步也回來——版本是最新、0034 與 0033 的東西都在、受影響的列整列一樣。
    db = at_0033
    up = _alembic(db, "upgrade", "head")
    assert up.returncode == 0, up.stdout + up.stderr
    member = _member(db)
    batch = _batch(db, member, declared=True)
    item = uuid.uuid7()
    _admin(
        db,
        "INSERT INTO upload_item (id, batch_id, owner_id, sha256, size_bytes, original_filename)"
        " VALUES (%s, %s, %s, %s, 10, 'x.pdf')",
        item,
        batch,
        member,
        "a" * 64,
    )
    _admin(db, "UPDATE upload_item SET manual_reason = 'not_found' WHERE id = %s", item)
    assert _admin(db, "SELECT count(*) FROM paper WHERE manual_venue IS NOT NULL") == [(0,)]
    batches = _admin(db, "SELECT * FROM upload_batch ORDER BY id")
    items = _admin(db, "SELECT * FROM upload_item ORDER BY id")
    papers = _paper_rows(db)

    down = _alembic(db, "downgrade", "0031")

    assert down.returncode != 0
    output = down.stdout + down.stderr
    assert "0032 降版被拒" in output
    assert "0033 降版被拒" not in output
    assert "0034 降版被拒" not in output
    assert db.revisions() == {head_revision()}
    assert _objects(db) == ALL
    assert _later_columns(db) == LATER_COLUMNS
    assert _admin(db, "SELECT * FROM upload_batch ORDER BY id") == batches
    assert _admin(db, "SELECT * FROM upload_item ORDER BY id") == items
    assert _paper_rows(db) == papers
