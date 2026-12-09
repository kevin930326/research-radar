"""`radar bench check`／`session`：量測環境用（Story 6.3、ADR-0079）。

兩個指令都只在 `RADAR_ENVIRONMENT=bench` 時做事，而且先過量測環境的三道保護（和 api、worker 啟動時
同一個 `bench_startup_problems`）；其他環境一律退出碼 1、不連資料庫。量測腳本經
`docker compose -p radar-bench … exec api radar bench …` 呼叫，所以只會連到量測環境自己的資料庫。
"""

import json
from datetime import UTC, datetime
from typing import NoReturn

import structlog
import typer

from radar.config import ConfigError, load_environment, load_settings, migration_database_url
from radar.domain.auth_settings import Environment
from radar.domain.settings import Settings
from radar.domain.viewer import SystemViewer
from radar.entrypoints.bootstrap import build_database
from radar.entrypoints.logging_config import configure_logging
from radar.entrypoints.startup import (
    bench_config_problems,
    bench_migration_url_problems,
    bench_startup_problems,
)
from radar.services.bench import BenchDatabaseNotEmptyError, start_bench_session

log = structlog.get_logger(__name__)

bench_app = typer.Typer(
    help="量測環境（只在 RADAR_ENVIRONMENT=bench 時能用）。", no_args_is_help=True
)


@bench_app.command("check")
def check() -> None:
    """檢查量測環境的三道保護（資料庫名稱、資料庫是空的、沒有模型與向量服務的金鑰）。

    全過：退出碼 0。不是量測環境或任何一道沒過：退出碼 1，印出原因（不含設定值）。
    """
    configure_logging()
    _checked_settings()
    typer.echo("量測環境的三道保護都過了")


@bench_app.command("session")
def session() -> None:
    """建（或沿用）量測成員 `bench@example.test`，開一個 session，印出一行 JSON
    （`member_id`、`session_token`）給量測腳本放進 cookie。不經 Tunnel 與 Access。

    不是量測環境、三道保護沒過、資料庫不是空的量測資料庫：退出碼 1，什麼都不寫。
    """
    configure_logging()
    settings = _checked_settings()
    database = None
    try:
        database = build_database(settings, pool_size=1)
        new_session = start_bench_session(SystemViewer(), database, now=datetime.now(UTC))
    except BenchDatabaseNotEmptyError as exc:
        _fail("量測環境的保護沒過，沒有建 session：", exc.problems)
    except Exception as exc:
        # 例外訊息可能含主機或帳號，只記類別名稱。
        log.error("量測環境：建 session 失敗", error_type=type(exc).__name__)
        _fail(f"建 session 失敗（{type(exc).__name__}）")
    finally:
        if database is not None:
            database.close_idle_connections()
    typer.echo(
        json.dumps(
            {"member_id": str(new_session.member_id), "session_token": new_session.token},
            ensure_ascii=False,
        )
    )


def bench_cli_problems() -> list[str]:
    """所有 `radar` 指令共用：量測環境時不連線的那幾道保護的問題（不是量測環境：空清單）。

    `RADAR_ENVIRONMENT` 認不得、量測環境的設定讀不進來，也算問題（不執行）。訊息不含設定值。
    """
    try:
        environment = load_environment()
    except ConfigError as exc:
        return exc.problems
    if environment is not Environment.BENCH:
        return []
    try:
        settings = load_settings()
    except ConfigError as exc:
        return exc.problems
    return bench_config_problems(settings, environment) + bench_migration_url_problems(
        migration_database_url(), environment
    )


def _checked_settings() -> Settings:
    """量測環境、三道保護都過了的設定；否則印原因、退出碼 1。"""
    try:
        environment = load_environment()
        settings = load_settings()
    except ConfigError as exc:
        log.error("設定錯誤", problems=exc.problems)
        _fail("設定錯誤：", exc.problems)
    if environment is not Environment.BENCH:
        log.error("不是量測環境，不做", environment=environment.value)
        _fail("這個指令只在量測環境（RADAR_ENVIRONMENT=bench）能用")
    problems = bench_startup_problems(settings, environment)
    if problems:
        log.error("量測環境的保護沒過", problems=problems)
        _fail("量測環境的保護沒過：", problems)
    return settings


def _fail(headline: str, problems: list[str] | None = None) -> NoReturn:
    typer.echo(headline, err=True)
    for problem in problems or []:
        typer.echo(f"- {problem}", err=True)
    raise typer.Exit(1)
