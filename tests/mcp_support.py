"""AI 助理接口（`radar mcp`）的測試共用的東西（Story 15.1、ADR-0084）。

- 所有啟動 `radar mcp` 的測試都走這裡的兩個入口：`radar_mcp(base_url, workdir)` 開著、一行一行來回，
  `run_radar_mcp` 跑一次就結束（輸入是關掉的）。基底網址是必填的，指向測試自己開的隨機埠。子行程不受
  pytest 的連線限制，忘了給就會連到開發者正在用的系統；指到那個埠時在啟動之前就拒絕
  （`tests/running_system.py`）。要換一種方式跑起 `radar`（例如先掛稽核掛勾）用 `command`。
- 子行程的工作資料夾是暫存的：裡面有 `config/`、`prompts/`（連到 repo 的）與一個假的
  `.env`；環境變數只有 `PATH`、`HOME` 與測試明確給的，沒有 `RADAR_` 開頭的。等待都有時限。
"""

import json
import os
import queue
import subprocess
import sys
import threading
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from pathlib import Path
from typing import IO, Any, Self

from tests.database import ROOT
from tests.running_system import refuse_running_system

RADAR = (str(Path(sys.executable).parent / "radar"),)
WAIT = 60.0  # 等一行輸出或等行程結束最多幾秒；等不到就讓測試失敗，不會整輪掛住
ENV_FILE_CANARY = "canary-env-file-value"
PROTOCOL_VERSION = "2025-11-25"


def make_workdir(directory: Path) -> Path:
    """像專案資料夾的工作資料夾：`config/`、`prompts/` 與假的 `.env`。
    `.env` 裡的值只要被讀進去，指令就跑不起來。"""
    for name in ("config", "prompts"):  # `radar` 的每個指令啟動時都會檢查
        (directory / name).symlink_to(ROOT / name)
    (directory / ".env").write_text(
        f"RADAR_ENVIRONMENT={ENV_FILE_CANARY}\nRADAR_CONFIG_DIR=/{ENV_FILE_CANARY}\n",
        encoding="utf-8",
    )
    return directory


def clean_environment(workdir: Path) -> dict[str, str]:
    return {"PATH": os.environ["PATH"], "HOME": str(workdir)}


def _command(command: Sequence[str], base_url: str, options: Sequence[str]) -> list[str]:
    words = [*command, "mcp", "--base-url", base_url, *options]
    refuse_running_system(words)
    return words


class McpProcess:
    """跑著的 `radar mcp`：送一行、收一行。`lines` 是標準輸出的每一行原文。"""

    def __init__(self, process: subprocess.Popen[str]) -> None:
        self._process = process
        self._incoming: queue.Queue[str | None] = queue.Queue()
        self._answers: dict[int, dict[str, Any]] = {}
        self._next_id = 0
        self.lines: list[str] = []
        self.errors: list[str] = []
        assert process.stdout is not None
        assert process.stderr is not None
        self._threads = [
            threading.Thread(target=self._read_output, args=(process.stdout,), daemon=True),
            threading.Thread(target=self._read_errors, args=(process.stderr,), daemon=True),
        ]
        for thread in self._threads:
            thread.start()

    def _read_output(self, stream: IO[str]) -> None:
        for line in stream:
            self.lines.append(line)
            self._incoming.put(line)
        self._incoming.put(None)

    def _read_errors(self, stream: IO[str]) -> None:
        self.errors.extend(stream)

    def send_line(self, line: str) -> None:
        assert self._process.stdin is not None
        self._process.stdin.write(line + "\n")
        self._process.stdin.flush()

    def notify(self, method: str, **params: Any) -> None:
        self.send_line(json.dumps({"jsonrpc": "2.0", "method": method, "params": params}))

    def start(self, method: str, **params: Any) -> int:
        """送一個請求，不等回應；回它的編號。"""
        self._next_id += 1
        self.send_line(
            json.dumps({"jsonrpc": "2.0", "id": self._next_id, "method": method, "params": params})
        )
        return self._next_id

    def answer(self, request_id: int) -> dict[str, Any]:
        """等到那個編號的回應；中間先到的別的回應留著。"""
        while request_id not in self._answers:
            line = self._incoming.get(timeout=WAIT)
            assert line is not None, f"radar mcp 先結束了：{self.stderr}"
            message = json.loads(line)
            self._answers[message["id"]] = message
        return self._answers.pop(request_id)

    def request(self, method: str, **params: Any) -> dict[str, Any]:
        return self.answer(self.start(method, **params))

    def start_tool(self, name: str, **arguments: Any) -> int:
        return self.start("tools/call", name=name, arguments=arguments)

    def tool(self, name: str, **arguments: Any) -> dict[str, Any]:
        """呼叫一個工具，回 `result`。"""
        result: dict[str, Any] = self.answer(self.start_tool(name, **arguments))["result"]
        return result

    def initialize(self) -> Self:
        reply = self.request(
            "initialize",
            protocolVersion=PROTOCOL_VERSION,
            capabilities={},
            clientInfo={"name": "test", "version": "0"},
        )
        assert reply["result"]["serverInfo"]["name"] == "research-radar"
        self.notify("notifications/initialized")
        return self

    def finish(self) -> int:
        """像 AI 助理一樣關掉輸入，等它自己結束；回退出碼。"""
        assert self._process.stdin is not None
        self._process.stdin.close()
        code = self._process.wait(timeout=WAIT)
        for thread in self._threads:
            thread.join(timeout=WAIT)
        return code

    @property
    def stdout(self) -> str:
        return "".join(self.lines)

    @property
    def stderr(self) -> str:
        return "".join(self.errors)


@contextmanager
def radar_mcp(
    base_url: str,
    workdir: Path,
    *options: str,
    command: Sequence[str] = RADAR,
    extra_environment: Mapping[str, str] | None = None,
) -> Iterator[McpProcess]:
    """啟動真的 `radar mcp`；離開時一定結束它。"""
    process = subprocess.Popen(
        _command(command, base_url, options),
        cwd=workdir,
        env=clean_environment(workdir) | dict(extra_environment or {}),
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        encoding="utf-8",
    )
    try:
        yield McpProcess(process)
    finally:
        process.kill()
        process.wait(timeout=WAIT)


def run_radar_mcp(
    base_url: str, workdir: Path, *options: str, command: Sequence[str] = RADAR
) -> subprocess.CompletedProcess[str]:
    """跑一次會自己結束的 `radar mcp`（列成員、啟動不了）；輸入是空的。"""
    return subprocess.run(
        _command(command, base_url, options),
        cwd=workdir,
        env=clean_environment(workdir),
        stdin=subprocess.DEVNULL,
        capture_output=True,
        encoding="utf-8",
        timeout=WAIT,
        check=False,
    )
