"""遷移的三個防呆（ADR-0018 的更新段），對真的 PostgreSQL（測試資料庫）：

1. 角色檢查每次遷移都跑（03-H1）：資料庫已經升過之後，用超級使用者升下一版也會被擋；
   資料庫歸 `radar_app` 時，`radar_app` 自己也不能遷移（條件是「目前使用者就是擁有者角色」）。
2. 等鎖有上限（03-H2）：另一條連線拿著鎖時，遷移在上限內放棄（lock_not_available）、
   整個退回、版本不變；遷移的連線設了 lock_timeout、沒設 statement_timeout。
3. 遷移鎖（03-M1）：兩個 `radar migrate` 行程同時跑，同一版只做一次，兩個都成功。

「還有下一版可升」的情境：把正式的遷移檔複製到暫存資料夾，再接一支測試用的下一版；
不動正式的 `migrations/`。
"""

import secrets
import shutil
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from pathlib import Path

import psycopg
import pytest
from psycopg import sql

from radar.domain.database_requirements import DatabaseRequirementsError, MigrationLockTimeoutError
from radar.domain.settings import DEFAULT_MIGRATION_LOCK_TIMEOUT_SECONDS
from radar.repo.migrations import MigrationScripts, create_migration_engine, upgrade_to_head
from tests.database import (
    APP_ROLE,
    EXTENSIONS_SQL,
    MIGRATIONS_DIR,
    ROOT,
    TestDatabase,
    connect_admin,
    drop_database,
    head_revision,
    migrate,
)

BIN = Path(sys.executable).parent
HEAD = head_revision()
NEXT = f"{int(HEAD) + 1:04d}"
# 等條件成立的安全上限：條件一成立就往下走，不是固定等這麼久。
CONDITION_DEADLINE_SECONDS = 60

NEXT_HEADER = f'''
revision = "{NEXT}"
down_revision = "{HEAD}"
branch_labels = None
depends_on = None


def downgrade() -> None:
    pass
'''


def _scripts_with_next(tmp_path: Path, body: str) -> Path:
    """正式遷移檔的複本＋測試用的下一版；回傳暫存的 migrations 資料夾。"""
    scripts_dir = tmp_path / "migrations"
    shutil.copytree(MIGRATIONS_DIR, scripts_dir, ignore=shutil.ignore_patterns("__pycache__"))
    (scripts_dir / "versions" / f"{NEXT}_guard_probe.py").write_text(
        NEXT_HEADER + body, encoding="utf-8"
    )
    return scripts_dir


def _wait_until(condition: Callable[[], bool], what: str) -> None:
    deadline = time.monotonic() + CONDITION_DEADLINE_SECONDS
    while not condition():
        if time.monotonic() > deadline:
            pytest.fail(f"等不到：{what}")
        time.sleep(0.05)


# --- 03-H1：角色檢查 ----------------------------------------------------------------------

CREATE_PROBE_TABLE = """
from alembic import op


def upgrade() -> None:
    op.execute("CREATE TABLE guard_probe (id int)")
"""


def test_superuser_cannot_upgrade_an_already_migrated_database(
    fresh_database: TestDatabase, tmp_path: Path
) -> None:
    migrate(fresh_database)
    scripts = MigrationScripts.load(_scripts_with_next(tmp_path, CREATE_PROBE_TABLE))

    # 超級使用者的連線字串（例如部署時填錯）：新表會歸 postgres、radar_app 讀不到，要擋。
    with pytest.raises(DatabaseRequirementsError) as caught:
        upgrade_to_head(fresh_database.admin_url, scripts, connect_timeout=5)

    assert len(caught.value.problems) == 1
    assert "radar_owner" in caught.value.problems[0]
    assert fresh_database.revisions() == {HEAD}
    assert not fresh_database.has_table("guard_probe")


def test_database_owned_by_app_role_cannot_be_migrated_by_it() -> None:
    # 建庫時擁有者設成 radar_app（建錯）：radar_app 是擁有者、不是超級使用者，但不是擁有者角色。
    database = TestDatabase(f"radar_test_{secrets.token_hex(6)}")
    with connect_admin() as admin:
        admin.execute(
            sql.SQL("CREATE DATABASE {} OWNER {}").format(
                sql.Identifier(database.name), sql.Identifier(APP_ROLE)
            )
        )
    try:
        with connect_admin(database.name) as admin:
            admin.execute(EXTENSIONS_SQL.read_bytes())

        with pytest.raises(DatabaseRequirementsError) as caught:
            upgrade_to_head(
                database.app_url, MigrationScripts.load(MIGRATIONS_DIR), connect_timeout=5
            )

        assert len(caught.value.problems) == 1
        assert "radar_owner" in caught.value.problems[0]
        assert not database.has_table("alembic_version")
    finally:
        drop_database(database)


# --- 03-H2：等鎖上限 ----------------------------------------------------------------------

ALTER_PAPER = """
from alembic import op


def upgrade() -> None:
    op.execute("ALTER TABLE paper ADD COLUMN guard_probe int")
"""


def test_migration_engine_sets_lock_timeout_but_not_statement_timeout(
    migrated_database: TestDatabase,
) -> None:
    engine = create_migration_engine(migrated_database.owner_url, connect_timeout=5)
    try:
        with engine.connect() as connection:
            lock_timeout = connection.exec_driver_sql("SHOW lock_timeout").scalar_one()
            statement_timeout = connection.exec_driver_sql("SHOW statement_timeout").scalar_one()
    finally:
        engine.dispose()

    assert lock_timeout == f"{DEFAULT_MIGRATION_LOCK_TIMEOUT_SECONDS}s"
    assert statement_timeout == "0"


def test_migration_gives_up_when_another_connection_holds_a_lock(
    fresh_database: TestDatabase, tmp_path: Path
) -> None:
    migrate(fresh_database)
    scripts = MigrationScripts.load(_scripts_with_next(tmp_path, ALTER_PAPER))
    outcome: list[BaseException | frozenset[str]] = []

    def run() -> None:
        try:
            outcome.append(upgrade_to_head(fresh_database.owner_url, scripts, connect_timeout=5))
        except BaseException as exc:
            outcome.append(exc)

    # 像開著交易的 psql：讀過 paper、交易沒結束，拿著 ACCESS SHARE 鎖；ALTER TABLE 要等它。
    with fresh_database.connect(APP_ROLE, autocommit=False) as holder:
        holder.execute("SELECT count(*) FROM paper").fetchone()
        worker = threading.Thread(target=run, daemon=True)
        worker.start()
        # 上限是幾秒內放棄；這裡的等待只是防止沒修好時整個測試卡住。
        worker.join(timeout=DEFAULT_MIGRATION_LOCK_TIMEOUT_SECONDS * 6)
        still_waiting = worker.is_alive()
        holder.rollback()
    worker.join(timeout=CONDITION_DEADLINE_SECONDS)

    assert not still_waiting, "另一條連線拿著鎖時，遷移一直在等"
    assert len(outcome) == 1
    error = outcome[0]
    assert isinstance(error, MigrationLockTimeoutError), error
    assert "有別的連線拿著" in str(error)
    assert fresh_database.revisions() == {HEAD}
    with psycopg.connect(fresh_database.admin_url, autocommit=True) as connection:
        column = connection.execute(
            "SELECT 1 FROM information_schema.columns"
            " WHERE table_name = 'paper' AND column_name = 'guard_probe'"
        ).fetchone()
    assert column is None


def test_radar_migrate_says_someone_holds_the_lock(
    fresh_database: TestDatabase, tmp_path: Path
) -> None:
    migrate(fresh_database)
    _scripts_with_next(tmp_path, ALTER_PAPER)
    (tmp_path / "prompts").symlink_to(ROOT / "prompts", target_is_directory=True)

    with fresh_database.connect(APP_ROLE, autocommit=False) as holder:
        holder.execute("SELECT count(*) FROM paper").fetchone()
        # 設定調成 2 秒：訊息裡的秒數證明 RADAR_MIGRATION_LOCK_TIMEOUT 有一路傳到連線。
        process = _start_migrate(
            tmp_path, fresh_database.owner_url, extra_env={"RADAR_MIGRATION_LOCK_TIMEOUT": "2"}
        )
        try:
            out, err = process.communicate(timeout=CONDITION_DEADLINE_SECONDS)
        finally:
            if process.poll() is None:
                process.kill()
                process.wait()
        holder.rollback()

    assert process.returncode == 1, out + err
    assert "有別人拿著鎖" in err
    assert "等鎖超過 2 秒" in err
    assert "radar_owner@" not in out + err
    assert "127.0.0.1" not in out + err
    assert fresh_database.revisions() == {HEAD}


# --- 03-M1：遷移鎖 ------------------------------------------------------------------------

# 下一版一進 upgrade() 就記下行程編號，等測試放行（建出 gate 檔）才繼續。
GATED_NEXT = """
import os
import time
from pathlib import Path


def upgrade() -> None:
    with open(Path(__file__).parents[2] / "ran.txt", "a", encoding="utf-8") as marker:
        marker.write(f"{os.getpid()}\\n")
    gate = Path(__file__).parents[2] / "gate"
    deadline = time.monotonic() + 60
    while not gate.exists():
        if time.monotonic() > deadline:
            raise RuntimeError("測試一直沒有放行")
        time.sleep(0.02)
"""


def _start_migrate(
    workdir: Path, url: str, *, extra_env: dict[str, str] | None = None
) -> subprocess.Popen[str]:
    return subprocess.Popen(
        [str(BIN / "radar"), "migrate"],
        cwd=workdir,
        # 刻意不繼承目前的環境變數，只給這次需要的；工作目錄換掉後指回 repo 的領域設定。
        env={
            "PYTHONUNBUFFERED": "1",
            "RADAR_MIGRATION_DATABASE_URL": url,
            "RADAR_CONFIG_DIR": str(ROOT / "config"),
            **(extra_env or {}),
        },
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )


def _advisory_waiters(database: TestDatabase) -> int:
    with connect_admin() as admin:
        row = admin.execute(
            "SELECT count(*) FROM pg_stat_activity WHERE datname = %s"
            " AND wait_event_type = 'Lock' AND wait_event = 'advisory'",
            (database.name,),
        ).fetchone()
    assert row is not None
    return int(row[0])


def test_concurrent_migrations_run_each_version_once(
    fresh_database: TestDatabase, tmp_path: Path
) -> None:
    migrate(fresh_database)
    _scripts_with_next(tmp_path, GATED_NEXT)
    # CLI 啟動時也檢查 prompt 登記（工作目錄下的 prompts/），指回 repo 的。
    (tmp_path / "prompts").symlink_to(ROOT / "prompts", target_is_directory=True)
    marker = tmp_path / "ran.txt"

    def ran() -> list[str]:
        return marker.read_text(encoding="utf-8").split() if marker.exists() else []

    first = _start_migrate(tmp_path, fresh_database.owner_url)
    second: subprocess.Popen[str] | None = None
    try:
        _wait_until(lambda: len(ran()) == 1, "第一個遷移進到下一版的 upgrade()")
        second = _start_migrate(tmp_path, fresh_database.owner_url)
        # 第二個不是排在遷移鎖後面，就是也讀到舊版本、進了同一版的 upgrade()。
        _wait_until(
            lambda: len(ran()) == 2 or _advisory_waiters(fresh_database) >= 1,
            "第二個遷移排隊或進到 upgrade()",
        )
        (tmp_path / "gate").touch()
        first_out, first_err = first.communicate(timeout=CONDITION_DEADLINE_SECONDS)
        second_out, second_err = second.communicate(timeout=CONDITION_DEADLINE_SECONDS)
    finally:
        (tmp_path / "gate").touch()
        for process in (first, second):
            if process is not None and process.poll() is None:
                process.kill()
                process.wait()

    assert len(ran()) == 1, f"同一版做了 {len(ran())} 次"
    assert first.returncode == 0, first_out + first_err
    assert second.returncode == 0, second_out + second_err
    assert fresh_database.revisions() == {NEXT}
