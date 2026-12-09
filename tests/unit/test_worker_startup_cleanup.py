"""worker 啟動時清一次讀 PDF 的本機暫存資料夾（ADR-0078 §6；審查的「中1」）。

- 上次被強制結束時留下的檔案與子資料夾，在開始接工作（`supervise`）之前就清掉；資料夾本身留著。
  還沒有這個資料夾時建一個只有這個使用者能讀寫的。不連資料庫、不連物件儲存（環境變數只用測試值、
  不設物件儲存）。
- 清不了只記警告、照常開始接工作（每次讀之前還會再清一次）。

系統暫存資料夾換成這個測試自己的 `tmp_path`（`tempfile.tempdir`），不碰真的暫存資料夾。
"""

import stat
import tempfile
from collections.abc import Callable, Coroutine
from pathlib import Path
from typing import Any

import pytest

import radar.entrypoints.worker.main as worker_main
from radar.entrypoints.bootstrap import PDF_WORK_DIR_NAME, pdf_work_dir

APP_URL = "postgresql://radar_app@db:5432/radar"


def _worker_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    monkeypatch.setenv("DATABASE_URL", APP_URL)
    for name in ("RADAR_WORKER_DATABASE_POOL_SIZE", "RADAR_HEARTBEAT_URL_SWEEP"):
        monkeypatch.delenv(name, raising=False)


def _record_supervise(monkeypatch: pytest.MonkeyPatch, seen: Callable[[], None]) -> list[bool]:
    """`supervise`（開始接工作）換成只記下「被呼叫了」並在那一刻呼叫 `seen` 的假函式。"""
    called: list[bool] = []

    async def fake_supervise(
        _run_once: Callable[[], Coroutine[Any, Any, None]], **_kwargs: Any
    ) -> None:
        seen()
        called.append(True)

    monkeypatch.setattr(worker_main, "supervise", fake_supervise)
    return called


def test_worker_clears_leftovers_before_taking_jobs(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _worker_env(monkeypatch, tmp_path)
    work_dir = tmp_path / PDF_WORK_DIR_NAME
    assert pdf_work_dir() == work_dir
    leftover_dir = work_dir / "0123abcd"
    leftover_dir.mkdir(parents=True)
    (leftover_dir / "upload.bin").write_bytes(b"%PDF-1.7 leftover")
    (work_dir / "stray.bin").write_bytes(b"stray")
    when_taking_jobs: list[list[Path]] = []

    called = _record_supervise(
        monkeypatch, lambda: when_taking_jobs.append(sorted(work_dir.iterdir()))
    )

    assert worker_main.main() == 0
    assert called == [True]
    # 開始接工作的那一刻已經清空；資料夾本身留著。
    assert when_taking_jobs == [[]]
    assert work_dir.is_dir()


def test_worker_creates_the_work_dir_for_this_user_only(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _worker_env(monkeypatch, tmp_path)
    called = _record_supervise(monkeypatch, lambda: None)

    assert worker_main.main() == 0
    assert called == [True]
    work_dir = tmp_path / PDF_WORK_DIR_NAME
    assert work_dir.is_dir()
    assert stat.S_IMODE(work_dir.stat().st_mode) & 0o077 == 0


def test_worker_starts_even_if_leftovers_cannot_be_cleared(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _worker_env(monkeypatch, tmp_path)

    def cannot_clear() -> None:
        raise PermissionError("清不了")

    monkeypatch.setattr(worker_main, "clear_pdf_work_dir", cannot_clear)
    called = _record_supervise(monkeypatch, lambda: None)

    assert worker_main.main() == 0
    assert called == [True]
