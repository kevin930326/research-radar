"""量測環境的第二道保護（Story 6.3、ADR-0079）：真的資料庫裡有論文或非測試成員就不准開始，查詢只讀；
量測成員與 session；api、worker 的 `main()` 與 `radar bench` 指令接到同一套檢查。

測試資料庫的名稱以 `_bench` 結尾（自己建、用完刪），資料全是自己產生的；不碰任何真實資料庫。
"""

import json
import secrets
import shutil
import uuid
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import psycopg
import pytest
from psycopg import sql
from typer.testing import CliRunner

import radar.entrypoints.api.main as api_main
import radar.entrypoints.cli as cli
import radar.entrypoints.worker.main as worker_main
from radar.config import env_name
from radar.domain.auth import SessionPolicy
from radar.domain.auth_settings import Environment
from radar.domain.bench import BENCH_MEMBER_EMAIL, MODEL_SERVICE_KEY_FIELDS
from radar.domain.settings import Settings
from radar.domain.viewer import SystemViewer
from radar.entrypoints.startup import bench_startup_problems
from radar.repo.db import Database
from radar.services.auth import authenticate_session
from radar.services.bench import (
    BenchDatabaseNotEmptyError,
    bench_database_problems,
    start_bench_session,
)
from tests.database import (
    EXTENSIONS_SQL,
    OWNER_ROLE,
    ROOT,
    TestDatabase,
    connect_admin,
    drop_database,
    migrate,
)

NOW = datetime(2026, 12, 10, 3, 0, tzinfo=UTC)
runner = CliRunner()


@pytest.fixture
def bench_db() -> Iterator[TestDatabase]:
    """名稱以 `_bench` 結尾、已遷移的全新測試資料庫。"""
    database = TestDatabase(f"radar_test_{secrets.token_hex(6)}_bench")
    with connect_admin() as admin:
        admin.execute(
            sql.SQL("CREATE DATABASE {} OWNER {}").format(
                sql.Identifier(database.name), sql.Identifier(OWNER_ROLE)
            )
        )
    try:
        with connect_admin(database.name) as admin:
            admin.execute(EXTENSIONS_SQL.read_bytes())
        migrate(database)
        yield database
    finally:
        drop_database(database)


@pytest.fixture
def database(bench_db: TestDatabase) -> Iterator[Database]:
    db = Database(bench_db.app_url, connect_timeout=5, pool_size=2)
    yield db
    db.close_idle_connections()


def _execute(bench_db: TestDatabase, statement: str) -> None:
    with psycopg.connect(bench_db.admin_url, autocommit=True, connect_timeout=5) as connection:
        connection.execute(statement.encode())


def _count(bench_db: TestDatabase, table: str) -> int:
    with psycopg.connect(bench_db.admin_url, autocommit=True, connect_timeout=5) as connection:
        row = connection.execute(
            sql.SQL("SELECT count(*) FROM {}").format(sql.Identifier(table))
        ).fetchone()
    assert row is not None
    return int(row[0])


def _add_paper(bench_db: TestDatabase) -> None:
    _execute(
        bench_db,
        "INSERT INTO paper (origin, title, in_scope, lab_visible)"
        " VALUES ('import', 'bench test paper', false, false)",
    )


def _add_member(bench_db: TestDatabase, email: str | None) -> None:
    statement = (
        "WITH m AS (INSERT INTO member (display_name, is_admin) VALUES ('m', false) RETURNING id)"
    )
    if email is None:
        _execute(bench_db, statement + " SELECT id FROM m")
    else:
        _execute(
            bench_db,
            statement
            + f" INSERT INTO allowed_email (email, member_id) SELECT '{email}', id FROM m",
        )


# --- 第二道保護的查詢 -----------------------------------------------------------------------------


def test_empty_bench_database_passes(database: Database) -> None:
    assert bench_database_problems(database) == []


def test_test_members_are_allowed(bench_db: TestDatabase, database: Database) -> None:
    _add_member(bench_db, "someone@example.test")
    _add_member(bench_db, BENCH_MEMBER_EMAIL)

    assert bench_database_problems(database) == []


def test_any_paper_refuses(bench_db: TestDatabase, database: Database) -> None:
    _add_paper(bench_db)

    assert bench_database_problems(database) == ["量測環境：資料庫裡已經有論文，不是空的量測資料庫"]


@pytest.mark.parametrize(
    "email",
    ["kevin@example.com", "x@example.test.org", "x@sub.example.test", "x@notexample.test", None],
)
def test_non_test_member_refuses(
    bench_db: TestDatabase, database: Database, email: str | None
) -> None:
    # 網域要整段是 example.test（子網域、名字裡帶 example.test 的別的網域都不算）；認不出 email 的
    # 成員（沒有允許名單那一列）也擋。
    _add_member(bench_db, "ok@example.test")
    _add_member(bench_db, email)

    problems = bench_database_problems(database)

    assert len(problems) == 1
    assert "1 位 email 不是 @example.test 的成員" in problems[0]
    if email is not None:
        assert email not in problems[0]  # 不印 email


def test_several_non_test_members_are_each_counted(
    bench_db: TestDatabase, database: Database
) -> None:
    for email in ("a@example.com", "b@example.org", None):
        _add_member(bench_db, email)

    problems = bench_database_problems(database)

    assert problems == ["量測環境：資料庫裡有 3 位 email 不是 @example.test 的成員，不是量測資料庫"]


def test_papers_and_non_test_members_both_reported(
    bench_db: TestDatabase, database: Database
) -> None:
    _add_paper(bench_db)
    _add_member(bench_db, "kevin@example.com")

    assert bench_database_problems(database) == [
        "量測環境：資料庫裡已經有論文，不是空的量測資料庫",
        "量測環境：資料庫裡有 1 位 email 不是 @example.test 的成員，不是量測資料庫",
    ]


def test_schema_has_no_pre_allowlist_rows_or_second_email(bench_db: TestDatabase) -> None:
    # 現在的表：允許名單的每一列都對到一位成員（member_id NOT NULL）、一位成員只有一個 email
    # （UNIQUE）。下面兩條測試在拿掉這兩個約束的測試資料庫上，證明查詢在約束放寬後照樣擋。
    with pytest.raises(psycopg.errors.NotNullViolation):
        _execute(bench_db, "INSERT INTO allowed_email (email) VALUES ('pre@example.com')")
    _add_member(bench_db, "one@example.test")
    with pytest.raises(psycopg.errors.UniqueViolation):
        _execute(
            bench_db,
            "INSERT INTO allowed_email (email, member_id)"
            " SELECT 'two@example.com', member_id FROM allowed_email",
        )


def test_pre_allowlisted_email_refuses_even_without_a_member(
    bench_db: TestDatabase, database: Database
) -> None:
    # 「先允許、登入才建成員」的列（member_id 是空的）：沒有成員也要擋。
    _execute(bench_db, "ALTER TABLE allowed_email ALTER COLUMN member_id DROP NOT NULL")
    _execute(bench_db, "INSERT INTO allowed_email (email) VALUES ('pre@example.com')")
    _execute(bench_db, "INSERT INTO allowed_email (email) VALUES ('pre@example.test')")

    assert bench_database_problems(database) == [
        "量測環境：資料庫裡有 1 位 email 不是 @example.test 的成員，不是量測資料庫"
    ]


def test_member_with_test_and_real_email_counted_once(
    bench_db: TestDatabase, database: Database
) -> None:
    # 同一位成員兩個 email（一個測試、一個真的）：擋，而且只算一位。
    _execute(bench_db, "ALTER TABLE allowed_email DROP CONSTRAINT uq_allowed_email_member_id")
    _add_member(bench_db, "same@example.test")
    _execute(
        bench_db,
        "INSERT INTO allowed_email (email, member_id)"
        " SELECT 'same@example.com', member_id FROM allowed_email"
        " WHERE email = 'same@example.test'",
    )
    _execute(
        bench_db,
        "INSERT INTO allowed_email (email, member_id)"
        " SELECT 'same2@example.com', member_id FROM allowed_email"
        " WHERE email = 'same@example.test'",
    )

    assert bench_database_problems(database) == [
        "量測環境：資料庫裡有 1 位 email 不是 @example.test 的成員，不是量測資料庫"
    ]


def test_census_runs_read_only(database: Database, monkeypatch: pytest.MonkeyPatch) -> None:
    # 查詢一定在唯讀交易裡：把 count 換成會寫東西的查詢，PostgreSQL 要拒絕。
    import radar.services.bench as bench_service

    def writing_count(_viewer: SystemViewer, connection: Any) -> Any:
        from sqlalchemy import text

        connection.execute(text("CREATE TEMP TABLE bench_probe (x int)"))
        raise AssertionError("唯讀交易裡寫得進去")

    monkeypatch.setattr(bench_service, "count_bench_blockers", writing_count)

    with pytest.raises(Exception, match="read-only"):
        bench_service.bench_database_problems(database)


# --- 量測成員與 session ------------------------------------------------------------------------


def test_bench_session_creates_member_and_working_session(
    bench_db: TestDatabase, database: Database
) -> None:
    first = start_bench_session(SystemViewer(), database, now=NOW)
    second = start_bench_session(SystemViewer(), database, now=NOW)

    assert first.member_id == second.member_id  # 同一位成員，沿用
    assert first.token != second.token
    assert _count(bench_db, "member") == 1
    member = authenticate_session(database, first.token, policy=_policy(), now=NOW)
    assert member is not None
    assert member.member_id == first.member_id
    # 量測成員本身不會讓之後的檢查擋下。
    assert bench_database_problems(database) == []


def _policy() -> SessionPolicy:
    from datetime import timedelta

    return SessionPolicy(idle=timedelta(days=14), max_age=timedelta(days=30))


@pytest.mark.parametrize("blocker", ["paper", "member"])
def test_bench_session_refuses_non_empty_database_and_writes_nothing(
    bench_db: TestDatabase, database: Database, blocker: str
) -> None:
    if blocker == "paper":
        _add_paper(bench_db)
    else:
        _add_member(bench_db, "kevin@example.com")
    members = _count(bench_db, "member")

    with pytest.raises(BenchDatabaseNotEmptyError):
        start_bench_session(SystemViewer(), database, now=NOW)

    assert _count(bench_db, "member") == members
    assert _count(bench_db, "session") == 0


def test_bench_session_last_step_failure_leaves_no_member(
    bench_db: TestDatabase, database: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    # 盤點、建成員、寫稽核、建 session 同一個交易：最後一步失敗，整個退回。
    import radar.services.bench as bench_service

    def failing_session(*_args: Any, **_kwargs: Any) -> Any:
        raise RuntimeError("建 session 失敗")

    monkeypatch.setattr(bench_service, "start_member_session", failing_session)

    with pytest.raises(RuntimeError):
        start_bench_session(SystemViewer(), database, now=NOW)

    assert _count(bench_db, "member") == 0
    assert _count(bench_db, "allowed_email") == 0
    assert _count(bench_db, "audit_event") == 0
    assert _count(bench_db, "session") == 0


def test_bench_session_creates_the_member_through_allow_member_in_the_same_transaction(
    bench_db: TestDatabase, database: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Opus L3：建成員走既有的 `allow_member`（不複製它的本體），而且它拿到的是外層同一條連線。
    import radar.services.bench as bench_service
    from radar.repo.bench import count_bench_blockers as real_census
    from radar.services.members import allow_member as real_allow_member

    seen: list[Any] = []
    outer: list[Any] = []

    def spy(actor: Any, wrapped: Any, **kwargs: Any) -> Any:
        with wrapped.transaction() as connection:
            seen.append(connection)
        return real_allow_member(actor, wrapped, **kwargs)

    def census_spy(viewer: Any, connection: Any) -> Any:
        outer.append(connection)
        return real_census(viewer, connection)

    monkeypatch.setattr(bench_service, "allow_member", spy)
    monkeypatch.setattr(bench_service, "count_bench_blockers", census_spy)

    start_bench_session(SystemViewer(), database, now=NOW)

    assert len(seen) == 1
    assert seen[0] is outer[0]
    assert _count(bench_db, "member") == 1
    assert _count(bench_db, "audit_event") == 1  # allow_member 寫的那一筆


def test_bench_session_census_reads_one_snapshot(
    bench_db: TestDatabase, database: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Opus L2：建 session 那個（會寫的）交易裡，兩句盤點在 REPEATABLE READ（同一個快照）。
    from sqlalchemy import text

    import radar.services.bench as bench_service
    from radar.repo.bench import count_bench_blockers as real_census

    levels: list[str] = []

    def census_spy(viewer: Any, connection: Any) -> Any:
        census = real_census(viewer, connection)
        levels.append(connection.execute(text("SHOW transaction_isolation")).scalar_one())
        return census

    monkeypatch.setattr(bench_service, "count_bench_blockers", census_spy)

    start_bench_session(SystemViewer(), database, now=NOW)

    assert levels == ["repeatable read"]
    assert _count(bench_db, "member") == 1  # 同一個交易照常寫得進去


def test_bench_census_must_be_the_first_statement(database: Database) -> None:
    # 不是交易的第一句：PostgreSQL 拒絕設隔離層級，不會悄悄用 READ COMMITTED 讀兩個快照。
    from sqlalchemy import text

    from radar.repo.bench import count_bench_blockers

    with database.transaction() as connection:
        connection.execute(text("SELECT 1"))
        with pytest.raises(Exception, match="SET TRANSACTION ISOLATION LEVEL"):
            count_bench_blockers(SystemViewer(), connection)


def test_bench_census_refuses_non_system_viewer(database: Database) -> None:
    from radar.domain.viewer import MemberViewer
    from radar.repo.bench import count_bench_blockers

    actor = MemberViewer(member_id=uuid.uuid4(), is_admin=True)
    with database.read_only_snapshot_transaction() as connection, pytest.raises(TypeError):
        count_bench_blockers(actor, connection)  # type: ignore[arg-type]


# --- 啟動檢查：真的連到 `_bench` 資料庫 ----------------------------------------------------------


def _settings(bench_db: TestDatabase) -> Settings:
    return Settings.model_validate(
        {
            "database_url": bench_db.app_url,
            "object_store_prefix": "bench/",
            "object_store_bucket": "radar-bench",
        }
    )


def test_startup_passes_on_empty_bench_database(bench_db: TestDatabase) -> None:
    assert bench_startup_problems(_settings(bench_db), Environment.BENCH) == []


def test_startup_refuses_bench_database_with_papers(bench_db: TestDatabase) -> None:
    _add_paper(bench_db)

    assert bench_startup_problems(_settings(bench_db), Environment.BENCH) == [
        "量測環境：資料庫裡已經有論文，不是空的量測資料庫"
    ]


class _AssembledError(Exception):
    """過了三道保護，走到組裝。"""


def _assembled(*_args: Any, **_kwargs: Any) -> Any:
    raise _AssembledError


@pytest.fixture
def bench_env(
    bench_db: TestDatabase, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> TestDatabase:
    config_dir = tmp_path / "config"
    shutil.copytree(ROOT / "config", config_dir)
    monkeypatch.setenv("RADAR_CONFIG_DIR", str(config_dir))
    monkeypatch.setenv("DATABASE_URL", bench_db.app_url)
    monkeypatch.setenv("RADAR_ENVIRONMENT", "bench")
    for name, value in OBJECT_STORE_ENV.items():
        monkeypatch.setenv(name, value)
    for field in (*MODEL_SERVICE_KEY_FIELDS, "fake_login", "site_origin", "google_login"):
        monkeypatch.delenv(env_name(field), raising=False)
    for variable in ("PGHOSTADDR", "PGSERVICE", "PGSERVICEFILE", "RADAR_MIGRATION_DATABASE_URL"):
        monkeypatch.delenv(variable, raising=False)
    monkeypatch.setattr(api_main, "build_readiness_probes", _assembled)
    monkeypatch.setattr(worker_main, "build_worker", _assembled)
    return bench_db


MAINS = {"api": api_main.main, "worker": worker_main.main}
# 量測環境的物件儲存設定（bucket 要以 -bench 結尾；設了 bucket 就要整組）。低熵的測試值。
OBJECT_STORE_ENV = {
    "RADAR_OBJECT_STORE_PREFIX": "bench/",
    "RADAR_OBJECT_STORE_BUCKET": "radar-bench",
    "RADAR_OBJECT_STORE_ENDPOINT_URL": "http://rustfs:9000",
    "RADAR_OBJECT_STORE_REGION": "us-east-1",
    "RADAR_OBJECT_STORE_ACCESS_KEY_ID": "bench-local",
    "RADAR_OBJECT_STORE_SECRET_ACCESS_KEY": "bench-local-only",
}


@pytest.mark.parametrize("process", sorted(MAINS))
def test_main_starts_on_empty_bench_database(bench_env: TestDatabase, process: str) -> None:
    with pytest.raises(_AssembledError):
        MAINS[process]()


@pytest.mark.parametrize("process", sorted(MAINS))
@pytest.mark.parametrize("blocker", ["paper", "member"])
def test_main_refuses_non_empty_bench_database(
    bench_env: TestDatabase, process: str, blocker: str, capsys: pytest.CaptureFixture[str]
) -> None:
    if blocker == "paper":
        _add_paper(bench_env)
    else:
        _add_member(bench_env, "kevin@example.com")

    assert MAINS[process]() == 1

    captured = capsys.readouterr()
    expected = (
        "量測環境：資料庫裡已經有論文，不是空的量測資料庫"
        if blocker == "paper"
        else "量測環境：資料庫裡有 1 位 email 不是 @example.test 的成員，不是量測資料庫"
    )
    assert expected in captured.out
    assert "kevin@example.com" not in captured.out + captured.err


def test_bench_session_command_prints_a_working_token(bench_env: TestDatabase) -> None:
    check = runner.invoke(cli.app, ["bench", "check"])
    result = runner.invoke(cli.app, ["bench", "session"])

    assert check.exit_code == 0, check.output
    assert result.exit_code == 0, result.output
    line = next(line for line in result.stdout.splitlines() if '"session_token"' in line)
    printed = json.loads(line)
    token = printed["session_token"]
    database = Database(bench_env.app_url, connect_timeout=5, pool_size=1)
    try:
        member = authenticate_session(database, token, policy=_policy(), now=datetime.now(UTC))
        assert member is not None
        assert str(member.member_id) == printed["member_id"]
    finally:
        database.close_idle_connections()
    # 日誌（其他行）不含 token 與量測成員的 email。
    others = [other for other in result.output.splitlines() if other != line]
    assert all(token not in other and BENCH_MEMBER_EMAIL not in other for other in others)


@pytest.mark.parametrize("command", ["check", "session"])
@pytest.mark.parametrize("blocker", ["paper", "member"])
def test_bench_commands_refuse_non_empty_database(
    bench_env: TestDatabase, command: str, blocker: str
) -> None:
    if blocker == "paper":
        _add_paper(bench_env)
    else:
        _add_member(bench_env, "kevin@example.com")
    members = _count(bench_env, "member")

    result = runner.invoke(cli.app, ["bench", command])

    assert result.exit_code == 1
    assert ("論文" if blocker == "paper" else "1 位 email 不是 @example.test") in result.stderr
    assert "kevin@example.com" not in result.output
    assert _count(bench_env, "member") == members
    assert _count(bench_env, "session") == 0
