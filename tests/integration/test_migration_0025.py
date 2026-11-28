"""遷移 0025（`judgment_event.member_id`、`audit_event.actor_member_id` 補外鍵到 `member`）對真的
PostgreSQL：外鍵與刪除規則、寫入被擋、系統稽核照樣可寫、從 0024 升版、對不到的列讓升版失敗、降版。

- 兩個外鍵都在、指到 `member`、刪除規則是 `NO ACTION`（不是 CASCADE：歷史紀錄不跟著成員消失）；
  兩欄各有索引。
- 指到不存在成員的判斷或稽核事件寫不進去（`ForeignKeyViolation`）；成員是 NULL 的系統稽核可以寫。
- 還有事件指到的成員刪不掉，事件也不會不見。
- 0024 有事件（成員都在）時升到 0025 成功、資料不變；有一列對不到時升版失敗、停在 0024、資料不變、
  外鍵沒加上。
- 降到 0024 外鍵消失、資料還在；升回最新外鍵回來。

資料全是測試自己編的。
"""

import json
import uuid

import psycopg
import pytest

from tests.database import (
    APP_ROLE,
    TestDatabase,
    connect_admin,
    head_revision,
    migrate,
)
from tests.integration.test_migration_0016 import _alembic
from tests.llm_support import execute

KEYS = {
    "fk_judgment_event_member_id_member": ("judgment_event", "member_id"),
    "fk_audit_event_actor_member_id_member": ("audit_event", "actor_member_id"),
}
INDEXES = {"ix_judgment_event_member_id", "ix_audit_event_actor_member_id"}
MISSING = uuid.UUID("00000000-0000-7000-8000-00000000dead")


@pytest.fixture
def db(fresh_database: TestDatabase) -> TestDatabase:
    migrate(fresh_database)
    return fresh_database


def _keys(db: TestDatabase) -> dict[str, tuple[str, str, str, str, bool]]:
    """兩張事件表上指到別張表的外鍵：名稱 → （表、欄、指到的表、刪除規則代碼、已驗證）。"""
    with connect_admin(db.name) as admin:
        rows = admin.execute(
            "SELECT c.conname, c.conrelid::regclass::text, a.attname,"
            " c.confrelid::regclass::text, c.confdeltype::text, c.convalidated"
            " FROM pg_constraint AS c"
            " JOIN pg_attribute AS a ON a.attrelid = c.conrelid AND a.attnum = ANY (c.conkey)"
            " WHERE c.contype = 'f'"
            " AND c.conrelid IN ('judgment_event'::regclass, 'audit_event'::regclass)"
            " AND c.confrelid = 'member'::regclass"
        ).fetchall()
    return {str(r[0]): (str(r[1]), str(r[2]), str(r[3]), str(r[4]), bool(r[5])) for r in rows}


def _indexes(db: TestDatabase) -> set[str]:
    rows = execute(
        db,
        "SELECT indexname FROM pg_indexes WHERE indexname = ANY (%s)",
        sorted(INDEXES),
    )
    return {str(row[0]) for row in rows}


def _member(db: TestDatabase, name: str = "測試甲") -> uuid.UUID:
    [(member_id,)] = execute(
        db, "INSERT INTO member (display_name, is_admin) VALUES (%s, false) RETURNING id", name
    )
    return uuid.UUID(str(member_id))


def _judgment(db: TestDatabase, member_id: uuid.UUID) -> uuid.UUID:
    [(event_id,)] = execute(
        db,
        "INSERT INTO judgment_event (kind, member_id, actor_role, target_type, target_id, field,"
        " new_value) VALUES ('classification_fix', %s, 'member', 'paper', %s, 'topic', %s)"
        " RETURNING id",
        member_id,
        uuid.uuid4(),
        json.dumps(["supply_chain"]),
    )
    return uuid.UUID(str(event_id))


def _audit(db: TestDatabase, member_id: uuid.UUID | None) -> uuid.UUID:
    [(event_id,)] = execute(
        db,
        "INSERT INTO audit_event (actor_member_id, actor_role, action, target_type, target_id,"
        " detail) VALUES (%s, %s, 'classification_fix', 'paper', %s, %s) RETURNING id",
        member_id,
        "system" if member_id is None else "admin",
        uuid.uuid4(),
        json.dumps({"field": "topic"}),
    )
    return uuid.UUID(str(event_id))


def _events(db: TestDatabase) -> tuple[list[tuple[object, ...]], list[tuple[object, ...]]]:
    judgments = execute(db, "SELECT * FROM judgment_event ORDER BY id")
    audits = execute(db, "SELECT * FROM audit_event ORDER BY id")
    return judgments, audits


def _at_0024(fresh_database: TestDatabase) -> TestDatabase:
    up = _alembic(fresh_database, "upgrade", "0024")
    assert up.returncode == 0, up.stdout + up.stderr
    assert fresh_database.revisions() == {"0024"}
    return fresh_database


def test_both_keys_point_at_member_with_no_action_on_delete(db: TestDatabase) -> None:
    # `confdeltype` 'a' 是 NO ACTION（'c' 才是 CASCADE）。
    assert _keys(db) == {
        name: (table, column, "member", "a", True) for name, (table, column) in KEYS.items()
    }
    assert _indexes(db) == INDEXES


@pytest.mark.parametrize(
    ("sql", "constraint"),
    [
        (
            "INSERT INTO judgment_event (kind, member_id, actor_role, target_type, target_id,"
            " field, new_value) VALUES ('classification_fix', %s, 'member', 'paper',"
            " uuidv7(), 'topic', '[\"supply_chain\"]')",
            "fk_judgment_event_member_id_member",
        ),
        (
            "INSERT INTO audit_event (actor_member_id, actor_role, action, target_type, detail)"
            " VALUES (%s, 'admin', 'classification_fix', 'paper', '{}')",
            "fk_audit_event_actor_member_id_member",
        ),
    ],
    ids=["judgment", "audit"],
)
def test_events_for_a_missing_member_are_rejected(
    db: TestDatabase, sql: str, constraint: str
) -> None:
    _member(db)  # 有別的成員也一樣擋

    with (
        db.connect(APP_ROLE) as connection,
        pytest.raises(psycopg.errors.ForeignKeyViolation) as caught,
    ):
        connection.execute(sql, (MISSING,))

    assert caught.value.diag.constraint_name == constraint
    assert _events(db) == ([], [])


def test_system_audit_without_a_member_is_still_written(db: TestDatabase) -> None:
    with db.connect(APP_ROLE) as connection:
        connection.execute(
            "INSERT INTO audit_event (actor_member_id, actor_role, action, target_type, detail)"
            " VALUES (NULL, 'system', 'source_removal', 'source', '{}')"
        )

    assert execute(db, "SELECT actor_member_id, actor_role FROM audit_event") == [(None, "system")]


def test_member_with_events_cannot_be_deleted_and_events_stay(db: TestDatabase) -> None:
    member_id = _member(db)
    _judgment(db, member_id)
    _audit(db, member_id)
    before = _events(db)

    with pytest.raises(psycopg.errors.ForeignKeyViolation):
        execute(db, "DELETE FROM member WHERE id = %s", member_id)

    assert _events(db) == before
    assert execute(db, "SELECT count(*) FROM member") == [(1,)]


def test_upgrade_from_0024_with_events_keeps_every_row(fresh_database: TestDatabase) -> None:
    db = _at_0024(fresh_database)
    member_id = _member(db)
    other_id = _member(db, "測試乙")
    _judgment(db, member_id)
    _judgment(db, other_id)
    _audit(db, member_id)
    _audit(db, None)
    before = _events(db)

    up = _alembic(db, "upgrade", "0025")

    assert up.returncode == 0, up.stdout + up.stderr
    assert db.revisions() == {"0025"}
    assert set(_keys(db)) == set(KEYS)
    assert _indexes(db) == INDEXES
    assert _events(db) == before


@pytest.mark.parametrize("orphan", ["judgment", "audit"])
def test_upgrade_fails_and_changes_nothing_when_an_event_has_no_member(
    fresh_database: TestDatabase, orphan: str
) -> None:
    db = _at_0024(fresh_database)
    member_id = _member(db)
    _judgment(db, member_id)
    _audit(db, member_id)
    _audit(db, None)
    if orphan == "judgment":
        _judgment(db, MISSING)
    else:
        _audit(db, MISSING)
    before = _events(db)

    up = _alembic(db, "upgrade", "0025")

    assert up.returncode != 0
    assert "ForeignKeyViolation" in up.stdout + up.stderr
    assert db.revisions() == {"0024"}
    assert _keys(db) == {}
    assert _indexes(db) == set()
    assert _events(db) == before


def test_downgrade_to_0024_drops_the_keys_and_upgrade_restores_them(db: TestDatabase) -> None:
    member_id = _member(db)
    _judgment(db, member_id)
    _audit(db, member_id)
    before = _events(db)

    down = _alembic(db, "downgrade", "0024")

    assert down.returncode == 0, down.stdout + down.stderr
    assert db.revisions() == {"0024"}
    assert _keys(db) == {}
    assert _indexes(db) == set()
    assert _events(db) == before

    up = _alembic(db, "upgrade", "head")

    assert up.returncode == 0, up.stdout + up.stderr
    assert db.revisions() == {head_revision()}
    assert set(_keys(db)) == set(KEYS)
    assert _indexes(db) == INDEXES
    assert _events(db) == before
