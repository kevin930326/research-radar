"""遷移 0036（示範站匯出存下那一版的 manifest；ADR-0061）對真的 PostgreSQL：

- 升版：既有的匯出紀錄不變、新欄位是空的（不回填）。
- 降版：有任何一筆存了 manifest 就拒絕（比照 0032～0035）：降版失敗、版本還是最新、資料一列不少，
  錯誤訊息不帶內容。都沒有值時拿掉欄位，既有的列照樣在；再升版回到最新。

測試不寫死最新的版本：停在哪一版明寫，「最新」一律用 `head_revision()`。資料全是測試自己編的。
"""

from typing import Any

import pytest

from tests.database import TestDatabase, connect_admin, head_revision
from tests.integration.test_migration_0016 import _alembic


def _admin(db: TestDatabase, sql: str, *params: object) -> list[tuple[Any, ...]]:
    with connect_admin(db.name) as admin:
        cursor = admin.execute(sql, params)
        return cursor.fetchall() if cursor.description else []


def _column(db: TestDatabase) -> list[tuple[Any, ...]]:
    """（型別, 可不可以是空的, 預設值）；沒有這個欄位是空的清單。"""
    return _admin(
        db,
        "SELECT data_type, is_nullable, column_default FROM information_schema.columns"
        " WHERE table_schema = 'public' AND table_name = 'demo_export'"
        " AND column_name = 'manifest'",
    )


def _exports(db: TestDatabase) -> list[tuple[Any, ...]]:
    return _admin(db, "SELECT * FROM demo_export ORDER BY sequence")


@pytest.fixture
def at_0035(fresh_database: TestDatabase) -> TestDatabase:
    """停在 0035，有一筆成功、一筆失敗的匯出。"""
    db = fresh_database
    up = _alembic(db, "upgrade", "0035")
    assert up.returncode == 0, up.stdout + up.stderr
    _admin(
        db,
        "WITH run AS (INSERT INTO weekly_run (status) VALUES ('published') RETURNING id),"
        " snap AS (INSERT INTO snapshot (number, weekly_run_id, status, as_of)"
        " SELECT 1, id, 'published', now() FROM run RETURNING id)"
        " INSERT INTO demo_export (snapshot_id, sequence, status, failure_reason, finished_at)"
        " SELECT snap.id, v.sequence, v.status, v.reason, now() FROM snap,"
        " (VALUES (1, 'succeeded', NULL), (2, 'failed', 'error')) AS v (sequence, status, reason)",
    )
    return db


def test_upgrade_adds_an_empty_column_and_keeps_the_rows(at_0035: TestDatabase) -> None:
    db = at_0035
    before = _exports(db)
    assert len(before) == 2
    assert _column(db) == []

    up = _alembic(db, "upgrade", "0036")

    assert up.returncode == 0, up.stdout + up.stderr
    assert db.revisions() == {"0036"}
    assert _column(db) == [("bytea", "YES", None)]
    assert _exports(db) == [(*row, None) for row in before]


def test_downgrade_without_manifests_and_upgrade_again(at_0035: TestDatabase) -> None:
    db = at_0035
    before = _exports(db)
    assert _alembic(db, "upgrade", "head").returncode == 0

    down = _alembic(db, "downgrade", "0035")

    assert down.returncode == 0, down.stdout + down.stderr
    assert db.revisions() == {"0035"}
    assert _column(db) == []
    assert _exports(db) == before

    again = _alembic(db, "upgrade", "head")

    assert again.returncode == 0, again.stdout + again.stderr
    assert db.revisions() == {head_revision()}
    assert _column(db) == [("bytea", "YES", None)]


def test_downgrade_refuses_while_a_manifest_is_stored(at_0035: TestDatabase) -> None:
    db = at_0035
    assert _alembic(db, "upgrade", "head").returncode == 0
    _admin(
        db, "UPDATE demo_export SET manifest = %s WHERE sequence = 1", b"canary-value-0036"
    )  # 另一筆沒有：一筆有值就要擋
    before = _exports(db)

    down = _alembic(db, "downgrade", "0035")

    assert down.returncode != 0
    output = down.stdout + down.stderr
    assert "0036 降版被拒" in output
    assert "demo_export.manifest" in output
    assert "canary-value-0036" not in output
    assert db.revisions() == {head_revision()}
    assert _exports(db) == before
