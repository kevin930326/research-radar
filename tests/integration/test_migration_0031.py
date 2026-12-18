"""遷移 0031（`raw_fetch`、`api_call` 的來源收 `crossref`，Story 6.4a、ADR-0082）對真的 PostgreSQL。

- 0030 寫不進 `crossref` 的列；升到 0031 之後寫得進去，不認得的來源照樣擋；既有的列不變。
- 降到 0030：沒有 `crossref` 的列時成功、CHECK 回到原本的條件；有 `crossref` 的列（`raw_fetch` 或
  `api_call` 任一張）時降版失敗、停在 0031、資料一列都沒少。
- 其他表的約束不動（比對升版前後 `pg_constraint` 裡這兩張表以外的定義）。
- 升版做到一半失敗（第一張表的 CHECK 換好了、第二張表等鎖等到放棄）：整個退回、停在 0030、
  兩張表都還是舊的 CHECK、資料一列不少；放開之後重跑同一個指令就升好（遷移在一個交易裡，
  `migrations/env.py`；寫法同 `test_migration_guards.py` 的等鎖上限）。

資料全是測試自己編的。
"""

from typing import Any

import psycopg
import pytest

from tests.database import APP_ROLE, TestDatabase, connect_admin, head_revision, migrate
from tests.integration.test_migration_0016 import _alembic

SHA = "a" * 64
# 資料庫裡的約束名稱：遷移寫 `ck_raw_fetch_source`，命名慣例再加一次表名前綴（0004 起就是這樣）。
RAW_CHECK = "ck_raw_fetch_ck_raw_fetch_source"
CALL_CHECK = "ck_api_call_ck_api_call_source"
OLD_CHECKS = {
    RAW_CHECK: "CHECK ((source = 'openalex'::text))",
    CALL_CHECK: "CHECK ((source = ANY (ARRAY['openalex'::text, 'workers_ai'::text])))",
}
NEW_CHECKS = {
    RAW_CHECK: "CHECK ((source = ANY (ARRAY['openalex'::text, 'crossref'::text])))",
    CALL_CHECK: (
        "CHECK ((source = ANY (ARRAY['openalex'::text, 'workers_ai'::text, 'crossref'::text])))"
    ),
}


def _admin(db: TestDatabase, sql: str, *params: object) -> list[tuple[Any, ...]]:
    with connect_admin(db.name) as admin:
        cursor = admin.execute(sql, params)
        return cursor.fetchall() if cursor.description else []


def _checks(db: TestDatabase) -> dict[str, str]:
    rows = _admin(
        db,
        "SELECT conname, pg_get_constraintdef(oid) FROM pg_constraint WHERE conname = ANY(%s)",
        [RAW_CHECK, CALL_CHECK],
    )
    return {name: definition for name, definition in rows}


def _other_constraints(db: TestDatabase) -> list[tuple[Any, ...]]:
    return _admin(
        db,
        "SELECT conrelid::regclass::text, conname, pg_get_constraintdef(oid) FROM pg_constraint"
        " WHERE connamespace = 'public'::regnamespace"
        " AND NOT (conname = ANY(%s))"
        " ORDER BY 1, 2",
        [RAW_CHECK, CALL_CHECK],
    )


def _insert_raw(db: TestDatabase, source: str, key: str) -> None:
    _admin(
        db,
        "INSERT INTO raw_fetch (source, external_key, sha256, fetched_at)"
        " VALUES (%s, %s, %s, now())",
        source,
        key,
        SHA,
    )


def _insert_call(db: TestDatabase, source: str) -> None:
    _admin(
        db,
        "INSERT INTO api_call (source, operation, http_status, cost_usd, called_at)"
        " VALUES (%s, 'get_work', 200, 0, now())",
        source,
    )


def _data(db: TestDatabase) -> tuple[list[tuple[Any, ...]], list[tuple[Any, ...]]]:
    return (
        _admin(db, "SELECT id, source, external_key, sha256 FROM raw_fetch ORDER BY id"),
        _admin(db, "SELECT id, source, operation, http_status FROM api_call ORDER BY id"),
    )


@pytest.fixture
def at_0030(fresh_database: TestDatabase) -> TestDatabase:
    up = _alembic(fresh_database, "upgrade", "0030")
    assert up.returncode == 0, up.stdout + up.stderr
    return fresh_database


def test_0030_rejects_crossref_and_0031_accepts_it(at_0030: TestDatabase) -> None:
    db = at_0030
    _insert_raw(db, "openalex", "W1")
    _insert_call(db, "openalex")
    assert _checks(db) == OLD_CHECKS
    with pytest.raises(psycopg.errors.CheckViolation):
        _insert_raw(db, "crossref", "10.1/x")
    with pytest.raises(psycopg.errors.CheckViolation):
        _insert_call(db, "crossref")
    before = _data(db)
    others = _other_constraints(db)

    up = _alembic(db, "upgrade", "0031")

    assert up.returncode == 0, up.stdout + up.stderr
    assert db.revisions() == {"0031"}
    assert _checks(db) == NEW_CHECKS
    assert _data(db) == before
    assert _other_constraints(db) == others
    _insert_raw(db, "crossref", "10.1/x")
    _insert_call(db, "crossref")
    for source in ("semantic_scholar", "CROSSREF"):
        with pytest.raises(psycopg.errors.CheckViolation):
            _insert_raw(db, source, "10.1/y")
        with pytest.raises(psycopg.errors.CheckViolation):
            _insert_call(db, source)


def test_downgrade_without_crossref_rows_restores_the_old_checks(
    fresh_database: TestDatabase,
) -> None:
    db = fresh_database
    migrate(db)
    _insert_raw(db, "openalex", "W1")
    _insert_call(db, "openalex")
    before = _data(db)

    down = _alembic(db, "downgrade", "0030")

    assert down.returncode == 0, down.stdout + down.stderr
    assert db.revisions() == {"0030"}
    assert _checks(db) == OLD_CHECKS
    assert _data(db) == before

    up = _alembic(db, "upgrade", "head")

    assert up.returncode == 0, up.stdout + up.stderr
    assert db.revisions() == {head_revision()}
    assert _checks(db) == NEW_CHECKS


@pytest.mark.parametrize("table", ["raw_fetch", "api_call"])
def test_downgrade_with_crossref_rows_fails_and_keeps_every_row(
    fresh_database: TestDatabase, table: str
) -> None:
    db = fresh_database
    up = _alembic(db, "upgrade", "0031")
    assert up.returncode == 0, up.stdout + up.stderr
    _insert_raw(db, "openalex", "W1")
    _insert_call(db, "openalex")
    if table == "raw_fetch":
        _insert_raw(db, "crossref", "10.1/x")
    else:
        _insert_call(db, "crossref")
    before = _data(db)

    down = _alembic(db, "downgrade", "0030")

    assert down.returncode != 0
    assert "check constraint" in (down.stdout + down.stderr).lower()
    assert db.revisions() == {"0031"}
    assert _checks(db) == NEW_CHECKS
    assert _data(db) == before


def test_upgrade_failing_halfway_rolls_back_and_a_rerun_finishes(at_0030: TestDatabase) -> None:
    db = at_0030
    _insert_raw(db, "openalex", "W1")
    _insert_call(db, "openalex")
    before = _data(db)

    # 像開著交易的 psql：讀過 api_call、交易沒結束，拿著 ACCESS SHARE 鎖。0031 先換 raw_fetch 的
    # CHECK（拿得到鎖），再換 api_call 的（等鎖等到 lock_timeout 放棄）。
    with db.connect(APP_ROLE, autocommit=False) as holder:
        holder.execute("SELECT count(*) FROM api_call").fetchone()
        halfway = _alembic(db, "upgrade", "0031")
        holder.rollback()

    assert halfway.returncode != 0
    output = (halfway.stdout + halfway.stderr).lower()
    assert "lock" in output
    # 卡在第二步（api_call），也就是 raw_fetch 那一步已經做了。
    assert "alter table api_call" in output
    assert db.revisions() == {"0030"}
    # raw_fetch 那一步也跟著退回：兩張表都還是舊的條件。
    assert _checks(db) == OLD_CHECKS
    assert _data(db) == before

    rerun = _alembic(db, "upgrade", "0031")

    assert rerun.returncode == 0, rerun.stdout + rerun.stderr
    assert db.revisions() == {"0031"}
    assert _checks(db) == NEW_CHECKS
    assert _data(db) == before
