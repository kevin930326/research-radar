"""`radar mcp`：AI 助理接口的指令（Story 15.1、FR-51、ADR-0084）。安裝說明在 `docs/mcp.md`。

**標準輸出只給 MCP 協定用**，所以這個指令不呼叫 `configure_logging()`（它寫標準輸出），自己設一份
只寫標準錯誤的日誌，而且在建用戶端、匯入 `mcp` 套件之前就設好。唯一印到標準輸出的是
`--list-members`，那時不啟動小程式。

設定都從參數給，不讀 `.env`、不加環境變數。`mcp` 套件只在要啟動小程式時才匯入：它在選用的依賴群組
裡，正式的映像沒有它，其他指令也不需要它。
"""

import json
import logging
import sys
import uuid
from typing import Annotated, Final, NoReturn

import structlog
import typer

from radar.config import (
    ConfigError,
    load_domain_config,
    load_local_api_config,
    load_retrieval_config,
    load_taxonomy,
)
from radar.domain.local_api import LocalApiError, LocalApiProblem
from radar.domain.member_text_characters import is_rejected_character
from radar.entrypoints.bootstrap import build_local_api_client
from radar.entrypoints.cli.mcp_tools import UNEXPECTED, Names, problem_sentence

log = structlog.get_logger(__name__)

DEFAULT_BASE_URL: Final = "http://127.0.0.1:8000"
MCP_PACKAGES: Final = frozenset({"mcp", "mcp_types"})
MCP_NOT_INSTALLED: Final = (
    "沒有安裝 AI 助理接口要用的 mcp 套件。在專案資料夾執行 uv sync --locked，再試一次"
)
MEMBER_ID_INVALID: Final = "成員 ID 的格式不對，請用 radar mcp --list-members 查"
# 自己的程式與 stamina 的重試紀錄：內容都是我們決定的，整筆寫。
_OWN_LOGGERS: Final = frozenset({"radar", "stamina"})
_INTERRUPTED_EXIT_CODE: Final = 130


def run_mcp(
    base_url: Annotated[
        str, typer.Option("--base-url", help="這台電腦上 Research Radar 的網址")
    ] = DEFAULT_BASE_URL,
    member_id: Annotated[
        str | None,
        typer.Option("--member-id", help="用哪一位成員登入；只有一位成員時可以不給"),
    ] = None,
    list_members: Annotated[
        bool, typer.Option("--list-members", help="印出可以選的成員 ID 與名稱，然後結束")
    ] = False,
) -> None:
    """AI 助理接口：讓這台電腦上的 AI 助理找論文、讀一篇論文、問答（唯讀，只有追蹤的期刊）。

    平常由 AI 助理自己啟動，不用手動跑；安裝說明在 docs/mcp.md。設定錯、網址不是這台電腦的、沒有裝
    mcp 套件：退出碼 1。
    """
    _log_to_stderr()
    try:
        _run(base_url, member_id, list_members=list_members)
    except KeyboardInterrupt:
        raise typer.Exit(_INTERRUPTED_EXIT_CODE) from None
    except typer.Exit:
        raise
    except LocalApiError as exc:
        _fail(problem_sentence(exc))
    except Exception as exc:
        # 例外的內容可能有網址或回應，只記類別名稱，也不讓 typer 印堆疊。
        log.error("小程式停了", error_type=type(exc).__name__)
        _fail(UNEXPECTED)


def _run(base_url: str, member_id: str | None, *, list_members: bool) -> None:
    try:
        member = None if member_id is None else uuid.UUID(member_id)
    except ValueError:
        _fail(MEMBER_ID_INVALID)
    try:
        client_config = load_local_api_config()
        names = Names(load_domain_config().journals, load_taxonomy())
        max_length = load_retrieval_config().query_max_length
    except ConfigError as exc:
        _fail("設定錯誤，沒有啟動：", exc.problems)
    with build_local_api_client(base_url, client_config, member_id=member) as client:
        if list_members:
            members = client.list_members()
            if not members:
                raise LocalApiError(LocalApiProblem.NO_MEMBERS)
            for item in members:
                name = "".join(c for c in item.display_name if not is_rejected_character(c))
                typer.echo(f"{item.member_id}  {name}")
            return
        try:
            from radar.entrypoints.cli.mcp_server import serve
        except ModuleNotFoundError as exc:
            if exc.name is None or exc.name.partition(".")[0] not in MCP_PACKAGES:
                raise
            _fail(MCP_NOT_INSTALLED)
        serve(client, names, max_length=max_length)


class _StderrFormatter(logging.Formatter):
    """自己的紀錄整筆寫（structlog 已經排成一行 JSON）；別的套件只寫是哪一行記的與例外的類別名稱：
    它們的訊息與堆疊裡可能有網址、問題、論文內容。"""

    def format(self, record: logging.LogRecord) -> str:
        if record.name.partition(".")[0] in _OWN_LOGGERS:
            return record.getMessage()
        error = record.exc_info[0] if record.exc_info else None
        return json.dumps(
            {
                "level": record.levelname.lower(),
                "logger": record.name,
                "where": f"{record.module}:{record.lineno}",
                "error_type": error.__name__ if error else None,
            }
        )


def _log_to_stderr() -> None:
    """structlog 與標準函式庫的日誌都只寫標準錯誤，只留警告以上。"""
    handler = logging.StreamHandler(sys.stderr)
    handler.setFormatter(_StderrFormatter())
    root = logging.getLogger()
    for existing in list(root.handlers):
        root.removeHandler(existing)
    root.addHandler(handler)
    root.setLevel(logging.WARNING)
    # 這幾個套件的 INFO、DEBUG 有完整網址、標頭或協定的原文；明確寫出來，不只靠上面那一行。
    for name in ("httpx2", "httpcore2", "httpx", "httpcore", "mcp"):
        logging.getLogger(name).setLevel(logging.WARNING)
    structlog.configure(
        processors=[
            structlog.stdlib.filter_by_level,
            structlog.stdlib.add_log_level,
            structlog.stdlib.add_logger_name,
            structlog.processors.TimeStamper(fmt="iso", utc=True),
            structlog.processors.JSONRenderer(ensure_ascii=False),
        ],
        logger_factory=structlog.stdlib.LoggerFactory(),
        wrapper_class=structlog.stdlib.BoundLogger,
        cache_logger_on_first_use=False,
    )


def _fail(headline: str, problems: list[str] | None = None) -> NoReturn:
    typer.echo(headline, err=True)
    for problem in problems or []:
        typer.echo(f"- {problem}", err=True)
    raise typer.Exit(1)
