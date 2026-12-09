"""讀上傳的 PDF 的前幾頁：開一個子行程用 pypdf 讀（Story 6.3、ADR-0078）。pypdf 只在這個套件裡。

- `read_pdf_file`：開 `python -I -m <這個套件>.child`（`-I`：不讀 `PYTHON*` 環境變數、不把目前
  目錄放進 import 路徑），參數用清單、不經 shell；環境只有 `PATH` 與 `MALLOC_ARENA_MAX`，不繼承
  這個行程的環境（裡面有資料庫網址、API key 等秘密）；標準輸入、標準錯誤都接到 `/dev/null`
  （pypdf 的警告可能帶 PDF 的內容）。
- 子行程自己設記憶體上限（`child.limit_memory`）；這裡另外守時間上限：子行程開在新的行程群組，
  超過 `timeout_seconds` 就對整個群組送 SIGKILL，並等它結束（回收，不留殭屍）。
- 標準輸出最多讀 `MAX_READ_OUTPUT_BYTES`＋1 個位元組（超過就當輸出不對），交給
  `domain/uploads.parse_pdf_head` 當使用者輸入驗證。
- 結束碼對應原因：`READER_EXIT_MEMORY` 或被 SIGKILL 結束而不是這裡送的（容器的 OOM killer）→
  `memory_limit`；逾時 → `time_limit`；其他非 0 → `unreadable`。
- `SubprocessPdfHeadReader.read_head`：把物件串流到本機暫存資料夾的檔案（`ObjectStore.get_into`，
  不整份讀進記憶體），讀完一定刪掉。
"""

import contextlib
import os
import signal
import subprocess
import sys
import tempfile
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import IO, Final

from radar.domain.uploads import (
    MAX_READ_OUTPUT_BYTES,
    READER_EXIT_MEMORY,
    PdfHead,
    PdfReadError,
    PdfReadFailure,
    parse_pdf_head,
)
from radar.ports import ObjectStore

CHILD_MODULE: Final = f"{__name__}.child"
# 子行程的環境：只有找執行檔的路徑；glibc 的 malloc 只開一個 arena（每個執行緒的 arena 會各保留
# 64 MiB 的位址空間，會吃掉 RLIMIT_AS 的額度）。
CHILD_ENVIRONMENT: Final = {"PATH": os.defpath, "MALLOC_ARENA_MAX": "1"}
_LOCAL_NAME: Final = "upload.bin"


def _read_capped(stream: IO[bytes], limit: int, into: list[bytes]) -> None:
    """從 `stream` 最多讀 `limit` 個位元組放進 `into`（讀完或讀滿就停；之後不再讀）。"""
    remaining = limit
    while remaining > 0:
        chunk = stream.read(min(remaining, 4096))
        if not chunk:
            return
        into.append(chunk)
        remaining -= len(chunk)


def _kill_group(process: subprocess.Popen[bytes]) -> None:
    """對子行程的整個行程群組送 SIGKILL（群組已經不在不算錯）。"""
    with contextlib.suppress(ProcessLookupError):
        os.killpg(process.pid, signal.SIGKILL)


def read_pdf_file(
    path: Path, *, max_pages: int, memory_limit_bytes: int, timeout_seconds: float
) -> PdfHead:
    """在子行程裡讀 `path` 的前 `max_pages` 頁。

    Raises:
        PdfReadError: 讀不了、超過記憶體或時間上限、輸出不對。
    """
    command = [
        sys.executable,
        "-I",
        "-m",
        CHILD_MODULE,
        str(path),
        str(max_pages),
        str(memory_limit_bytes),
    ]
    # 參數是固定的清單，不經 shell。
    process = subprocess.Popen(
        command,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        env=CHILD_ENVIRONMENT,
        start_new_session=True,
        close_fds=True,
    )
    chunks: list[bytes] = []
    assert process.stdout is not None
    reader = threading.Thread(
        target=_read_capped, args=(process.stdout, MAX_READ_OUTPUT_BYTES + 1, chunks), daemon=True
    )
    reader.start()
    timed_out = False
    try:
        process.wait(timeout=timeout_seconds)
    except subprocess.TimeoutExpired:
        timed_out = True
    finally:
        # 子行程結束了也清一次群組：它開的孫行程（不該有）不會留下來。逾時的這一步把它結束。
        _kill_group(process)
        process.wait()
        deadline = time.monotonic() + 5
        reader.join(timeout=max(deadline - time.monotonic(), 0))
        process.stdout.close()
    if timed_out:
        raise PdfReadError(PdfReadFailure.TIME_LIMIT)
    code = process.returncode
    if code == READER_EXIT_MEMORY or code == -signal.SIGKILL:
        raise PdfReadError(PdfReadFailure.MEMORY_LIMIT)
    if code != 0:
        raise PdfReadError(PdfReadFailure.UNREADABLE)
    return parse_pdf_head(b"".join(chunks))


@dataclass(frozen=True)
class SubprocessPdfHeadReader:
    """worker 讀上傳的 PDF：上限來自 `config/uploads.yaml`（由 `bootstrap.build_pdf_head_reader`
    組）。"""

    max_pages: int
    memory_limit_bytes: int
    timeout_seconds: float

    def read_head(self, store: ObjectStore, key: str) -> PdfHead:
        """把 `key` 串流到本機暫存資料夾的檔案、交給子行程讀，用完刪掉整個暫存資料夾。

        Raises:
            ObjectNotFoundError: 物件不在。
            PdfReadError: 讀不了。
        """
        with tempfile.TemporaryDirectory(prefix="radar-upload-") as directory:
            local = Path(directory) / _LOCAL_NAME
            with local.open("wb") as target:
                store.get_into(key, target)
            return read_pdf_file(
                local,
                max_pages=self.max_pages,
                memory_limit_bytes=self.memory_limit_bytes,
                timeout_seconds=self.timeout_seconds,
            )
