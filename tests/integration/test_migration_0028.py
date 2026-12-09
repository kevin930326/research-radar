"""遷移 0028（問答紀錄 `qa_log`、每日題數 `qa_usage`）對真的 PostgreSQL：降版、升版、權限、CHECK、
UNIQUE、外鍵。

- 降到 0027 後兩張表都不在，再升回來都在（空的）。
- 應用程式角色：`qa_log` 只能讀、新增、刪（不能改）；`qa_usage` 只能讀、新增、改（不能刪：刪問答
  紀錄不會讓題數歸零）。
- `qa_log`：`owner_id` NOT NULL；`retrieval_only` 與其他路由值不收；`answer` 裡的 `route` 要和
  `route` 欄一樣；範圍只收三種；問題 1 到 2000 字；`no_abstract` 是 JSON 陣列。
- `qa_usage`：（成員, 日期）唯一；題數不能是負的；`owner_id` NOT NULL；外鍵到成員。
資料全是測試自己編的（假名字、假問題）。
"""

import json
import subprocess
import sys
import uuid
from datetime import date
from pathlib import Path
from typing import Any

import psycopg
import pytest

from tests.database import APP_ROLE, ROOT, TestDatabase, connect_admin, head_revision, migrate

BIN = Path(sys.executable).parent
TABLES = ("qa_log", "qa_usage")
TABLE_PRIVILEGES = ("SELECT", "INSERT", "UPDATE", "DELETE")
ANSWER = {"route": "answer", "segments": []}  # CHECK 只看 `route`；完整格式由應用程式驗


def _alembic(database: TestDatabase, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [str(BIN / "alembic"), *args],
        env={"PYTHONUNBUFFERED": "1", "RADAR_MIGRATION_DATABASE_URL": database.owner_url},
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )


@pytest.fixture
def db(fresh_database: TestDatabase) -> TestDatabase:
    migrate(fresh_database)
    return fresh_database


def _app(db: TestDatabase, sql: str, *params: object) -> list[tuple[Any, ...]]:
    """用應用程式角色執行一句 SQL，回所有列。"""
    with db.connect(APP_ROLE) as connection:
        cursor = connection.execute(sql, params)
        return cursor.fetchall() if cursor.description is not None else []


def _relations(db: TestDatabase) -> set[str]:
    with connect_admin(db.name) as admin:
        rows = admin.execute(
            "SELECT table_name FROM information_schema.tables WHERE table_schema = 'public'"
        ).fetchall()
    return {row[0] for row in rows}


def _member(db: TestDatabase, name: str = "測試甲") -> uuid.UUID:
    ((member_id,),) = _app(
        db, "INSERT INTO member (display_name, is_admin) VALUES (%s, false) RETURNING id", name
    )
    return uuid.UUID(str(member_id))


def _log(db: TestDatabase, owner_id: object, **changes: object) -> None:
    values: dict[str, object] = {
        "owner_id": owner_id,
        "question": "假問題",
        "scope": "tracked",
        "route": "answer",
        "answer": json.dumps(ANSWER),
        "no_abstract": "[]",
        "created_at": "2026-11-15T04:00:00Z",
    } | changes
    columns = ", ".join(values)
    placeholders = ", ".join("%s" for _ in values)
    _app(db, f"INSERT INTO qa_log ({columns}) VALUES ({placeholders})", *values.values())


def _usage(
    db: TestDatabase, owner_id: object, day: date = date(2026, 11, 15), count: int = 1
) -> None:
    _app(
        db,
        "INSERT INTO qa_usage (owner_id, usage_date, question_count) VALUES (%s, %s, %s)",
        owner_id,
        day,
        count,
    )


# --- 降版、升版 ---------------------------------------------------------------------------------


def test_downgrade_to_0027_drops_tables_and_upgrade_restores_them(db: TestDatabase) -> None:
    owner_id = _member(db)
    _log(db, owner_id)
    _usage(db, owner_id)

    down = _alembic(db, "downgrade", "0027")

    assert down.returncode == 0, down.stdout + down.stderr
    assert db.revisions() == {"0027"}
    assert not set(TABLES) & _relations(db)
    assert db.has_table("member")

    migrate(db)

    assert db.revisions() == {head_revision()}
    assert _relations(db) >= set(TABLES)
    for table in TABLES:
        assert _app(db, f"SELECT count(*) FROM {table}") == [(0,)]


# --- 權限 ---------------------------------------------------------------------------------------


def _granted(db: TestDatabase, relation: str) -> set[str]:
    with connect_admin(db.name) as admin:
        return {
            privilege
            for privilege in TABLE_PRIVILEGES
            if admin.execute(
                "SELECT has_table_privilege(%s, %s, %s)", (APP_ROLE, relation, privilege)
            ).fetchone()
            == (True,)
        }


def test_qa_log_can_be_added_and_deleted_but_not_changed(db: TestDatabase) -> None:
    assert _granted(db, "qa_log") == {"SELECT", "INSERT", "DELETE"}
    _log(db, _member(db))

    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        _app(db, "UPDATE qa_log SET question = '改過的問題'")
    _app(db, "DELETE FROM qa_log")
    assert _app(db, "SELECT count(*) FROM qa_log") == [(0,)]


def test_qa_usage_can_be_counted_up_but_not_deleted(db: TestDatabase) -> None:
    assert _granted(db, "qa_usage") == {"SELECT", "INSERT", "UPDATE"}
    _usage(db, _member(db))

    _app(db, "UPDATE qa_usage SET question_count = question_count + 1")
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        _app(db, "DELETE FROM qa_usage")
    assert _app(db, "SELECT question_count FROM qa_usage") == [(2,)]


# --- qa_log ------------------------------------------------------------------------------------


def test_qa_log_owner_is_required(db: TestDatabase) -> None:
    with pytest.raises(psycopg.errors.NotNullViolation):
        _log(db, None)


def test_qa_log_owner_must_be_a_member(db: TestDatabase) -> None:
    with pytest.raises(psycopg.errors.ForeignKeyViolation):
        _log(db, uuid.uuid4())


@pytest.mark.parametrize("route", ["answer", "not_found", "count_redirect", "research_question"])
def test_qa_log_accepts_the_four_saved_routes(db: TestDatabase, route: str) -> None:
    _log(db, _member(db), route=route, answer=json.dumps({"route": route}))

    assert _app(db, "SELECT route FROM qa_log") == [(route,)]


@pytest.mark.parametrize("route", ["retrieval_only", "", "Answer", "other"])
def test_qa_log_rejects_other_routes(db: TestDatabase, route: str) -> None:
    with pytest.raises(psycopg.errors.CheckViolation):
        _log(db, _member(db), route=route, answer=json.dumps({"route": route}))


@pytest.mark.parametrize(
    "answer", [json.dumps({"route": "not_found"}), json.dumps({}), "[]", json.dumps("answer")]
)
def test_qa_log_answer_must_be_an_object_with_the_same_route(db: TestDatabase, answer: str) -> None:
    with pytest.raises(psycopg.errors.CheckViolation):
        _log(db, _member(db), answer=answer)


@pytest.mark.parametrize("scope", ["personal", "lab", "tracked"])
def test_qa_log_accepts_three_scopes(db: TestDatabase, scope: str) -> None:
    _log(db, _member(db), scope=scope)

    assert _app(db, "SELECT scope FROM qa_log") == [(scope,)]


@pytest.mark.parametrize("scope", ["", "Lab", "all"])
def test_qa_log_rejects_other_scopes(db: TestDatabase, scope: str) -> None:
    with pytest.raises(psycopg.errors.CheckViolation):
        _log(db, _member(db), scope=scope)


def test_qa_log_question_is_1_to_2000_characters(db: TestDatabase) -> None:
    owner_id = _member(db)
    _log(db, owner_id, question="問" * 2000)

    with pytest.raises(psycopg.errors.CheckViolation):
        _log(db, owner_id, question="")
    with pytest.raises(psycopg.errors.CheckViolation):
        _log(db, owner_id, question="問" * 2001)


@pytest.mark.parametrize("no_abstract", ["{}", '"x"', "null"])
def test_qa_log_no_abstract_must_be_an_array(db: TestDatabase, no_abstract: str) -> None:
    with pytest.raises(psycopg.errors.CheckViolation):
        _log(db, _member(db), no_abstract=no_abstract)


def test_qa_log_time_has_no_default(db: TestDatabase) -> None:
    with pytest.raises(psycopg.errors.NotNullViolation):
        _log(db, _member(db), created_at=None)


# --- qa_usage ----------------------------------------------------------------------------------


def test_one_usage_row_per_member_and_day(db: TestDatabase) -> None:
    first, second = _member(db), _member(db, "測試乙")
    _usage(db, first)
    _usage(db, second)
    _usage(db, first, date(2026, 11, 16))

    with pytest.raises(psycopg.errors.UniqueViolation):
        _usage(db, first)


def test_usage_count_cannot_be_negative(db: TestDatabase) -> None:
    owner_id = _member(db)
    _usage(db, owner_id, count=0)

    with pytest.raises(psycopg.errors.CheckViolation):
        _app(db, "UPDATE qa_usage SET question_count = -1")


def test_usage_owner_is_required_and_must_be_a_member(db: TestDatabase) -> None:
    with pytest.raises(psycopg.errors.NotNullViolation):
        _usage(db, None)
    with pytest.raises(psycopg.errors.ForeignKeyViolation):
        _usage(db, uuid.uuid4())
