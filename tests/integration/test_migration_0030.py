"""遷移 0030（`effective_classification` 改成整批算，ADR-0081）對真的 PostgreSQL：降版、升版、權限。

- 降到 0029：view 的定義和 0014 建的一字不差（`pg_get_viewdef`）；再升回來是整批的寫法。
- 欄位的名稱、順序、型別在升降版前後都一樣；資料不動。
- 應用程式角色對 view 只能讀取（重建的 view 會拿到預設權限，遷移裡要再收一次），升版、降版後都是。

每一列的值和舊的相同由 `test_effective_classification_batch.py` 守著。
"""

import subprocess
import sys
from pathlib import Path
from typing import Any

from tests.database import APP_ROLE, ROOT, TestDatabase, connect_admin

BIN = Path(sys.executable).parent
VIEW = "effective_classification"


def _alembic(database: TestDatabase, *args: str) -> None:
    done = subprocess.run(
        [str(BIN / "alembic"), *args],
        env={"PYTHONUNBUFFERED": "1", "RADAR_MIGRATION_DATABASE_URL": database.owner_url},
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert done.returncode == 0, done.stderr


def _admin(db: TestDatabase, sql: str) -> list[tuple[Any, ...]]:
    with connect_admin(db.name) as admin:
        return admin.execute(sql).fetchall()


def _definition(db: TestDatabase) -> str:
    ((definition,),) = _admin(db, f"SELECT pg_get_viewdef('{VIEW}'::regclass)")
    return str(definition)


def _columns(db: TestDatabase) -> list[tuple[Any, ...]]:
    return _admin(
        db,
        "SELECT attname, format_type(atttypid, atttypmod) FROM pg_attribute"
        f" WHERE attrelid = '{VIEW}'::regclass AND attnum > 0 ORDER BY attnum",
    )


def _assert_read_only(db: TestDatabase) -> None:
    granted = {
        privilege
        for privilege in ("SELECT", "INSERT", "UPDATE", "DELETE", "TRUNCATE")
        if _admin(db, f"SELECT has_table_privilege('{APP_ROLE}', '{VIEW}', '{privilege}')")[0][0]
    }
    assert granted == {"SELECT"}


def test_downgrade_restores_the_old_definition_and_upgrade_brings_the_new_one_back(
    fresh_database: TestDatabase,
) -> None:
    db = fresh_database
    _alembic(db, "upgrade", "0029")
    before, columns = _definition(db), _columns(db)
    assert "LATERAL" in before
    assert [name for name, _ in columns] == [
        "paper_id",
        "field",
        "keys",
        "human_verified",
        "fix_member_count",
        "members_disagree",
        "classification_id",
        "model",
        "input_kind",
        "generated_at",
        "fixed_at",
    ]
    _admin(
        db,
        "INSERT INTO paper (origin, title, in_scope, lab_visible)"
        " VALUES ('expansion', 'Fake paper', false, true) RETURNING id",
    )

    _alembic(db, "upgrade", "0030")
    batch = _definition(db)
    assert "LATERAL" not in batch
    assert "UNION ALL" in batch
    assert _columns(db) == columns
    _assert_read_only(db)

    _alembic(db, "downgrade", "0029")
    assert _definition(db) == before
    assert _columns(db) == columns
    _assert_read_only(db)

    _alembic(db, "upgrade", "0030")
    assert _definition(db) == batch
    _assert_read_only(db)
    assert _admin(db, "SELECT count(*) FROM paper") == [(1,)]
