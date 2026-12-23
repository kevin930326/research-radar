"""`radar mcp` 自己的日誌設定（`mcp_command.py`，Story 15.1、ADR-0084）：只寫標準錯誤；別的套件的
紀錄只留位置與例外的類別名稱。啟動與列成員走真的子行程，在 `tests/integration/test_mcp_stdio.py`。
"""

import json
import logging
from collections.abc import Iterator

import pytest
import stamina
import structlog

from radar.entrypoints.cli import mcp_command

LOGGERS = {"", "httpx2", "httpcore2", "httpx", "httpcore", "mcp"}


@pytest.fixture(autouse=True)
def restore_logging() -> Iterator[None]:
    """結束時把共用的日誌設定還原，不影響別的測試。"""
    root = logging.getLogger()
    handlers = list(root.handlers)
    levels = {name: logging.getLogger(name).level for name in LOGGERS}
    config = structlog.get_config()
    yield
    root.handlers[:] = handlers
    for name, level in levels.items():
        logging.getLogger(name).setLevel(level)
    structlog.configure(**config)


def records(capsys: pytest.CaptureFixture[str]) -> list[dict[str, object]]:
    captured = capsys.readouterr()
    assert captured.out == ""
    return [json.loads(line) for line in captured.err.splitlines()]


def test_our_own_events_are_whole_lines_on_stderr(capsys: pytest.CaptureFixture[str]) -> None:
    mcp_command._log_to_stderr()
    log = structlog.get_logger("radar.somewhere")
    log.info("看不到")
    log.warning("工具沒有完成", problem="unreachable")

    (record,) = records(capsys)
    assert (record["event"], record["problem"]) == ("工具沒有完成", "unreachable")
    assert (record["level"], record["logger"]) == ("warning", "radar.somewhere")


def test_retries_are_logged_on_stderr(capsys: pytest.CaptureFixture[str]) -> None:
    """stamina 預設經 structlog 寫標準輸出；那裡只給協定用。"""
    mcp_command._log_to_stderr()
    with stamina.set_testing(True, attempts=2):
        for attempt in stamina.retry_context(on=ValueError):
            with attempt:
                if attempt.num == 1:
                    raise ValueError

    (record,) = records(capsys)
    assert record["event"] == "stamina.retry_scheduled"


@pytest.mark.parametrize("name", ["mcp.server.runner", "asyncio", "httpx2", "radarish"])
def test_other_packages_leave_only_where_and_which_error(
    name: str, capsys: pytest.CaptureFixture[str]
) -> None:
    mcp_command._log_to_stderr()
    logger = logging.getLogger(name)
    logger.info("GET %s", "http://127.0.0.1:1/api/v1/papers?q=canary")
    try:
        raise ValueError("canary-answer")
    except ValueError:
        logger.exception("canary %s", "canary-question")

    (record,) = records(capsys)
    assert record["logger"] == name
    assert record["error_type"] == "ValueError"
    assert str(record["where"]).startswith("test_mcp_command:")
    assert "canary" not in json.dumps(record)


def test_chatty_packages_are_kept_quiet_by_name() -> None:
    mcp_command._log_to_stderr()
    # 就算有人把最上層的等級調低，這幾個套件的網址、標頭與協定原文也不會寫出來。
    logging.getLogger().setLevel(logging.DEBUG)

    for name in ("httpx2", "httpcore2.http11", "httpx", "httpcore.http11", "mcp.server.stdio"):
        assert not logging.getLogger(name).isEnabledFor(logging.INFO)
