"""讀上傳的 PDF 的前幾頁：開一個子行程用 pypdf 讀（Story 6.3、ADR-0078）。pypdf 只在這個套件裡。

- `read_pdf_file`：開 `python -I -m <這個套件>.child`（`-I`：不讀 `PYTHON*` 環境變數、不把目前
  目錄放進 import 路徑），參數用清單、不經 shell；環境只有 `PATH` 與 `MALLOC_ARENA_MAX`，不繼承
  這個行程的環境（裡面有資料庫網址、API key 等秘密）；標準輸入、標準錯誤都接到 `/dev/null`
  （pypdf 的警告可能帶 PDF 的內容）。開子行程與收尾在 `run_isolated`。
- 子行程自己設記憶體上限（`child.limit_memory`）；這裡另外守時間上限：子行程開在新的行程群組，
  超過 `timeout_seconds` 就對整個群組送 SIGKILL，並等它結束（回收，不留殭屍）。子行程自己結束的
  （已經回收）不再送：行程編號可能已經給了別的行程。子行程不開孫行程。
- 標準輸出最多讀 `MAX_READ_OUTPUT_BYTES` 個位元組；多寫一個位元組就馬上結束整個群組（不卡到時間
  上限），當成輸出不對（`output_invalid`）。沒超過的交給 `domain/uploads.parse_pdf_head` 當使用者
  輸入驗證。
- 結束碼對應原因：`READER_EXIT_MEMORY`（位址空間上限擋下）、`READER_EXIT_MEMORY_SAMPLED`（看門的
  執行緒）、被 SIGKILL 結束而不是這裡送的（容器的 OOM killer）→ `memory_limit`，細分的原因放
  `PdfReadError.detail`；`READER_EXIT_LIMIT_UNAVAILABLE`（設不了位址空間的上限）與
  `READER_EXIT_LIMIT_SETUP_MEMORY`（設上限的期間就配置不了）→ `memory_limit_unavailable`；逾時 →
  `time_limit`；其他非 0 → `unreadable`。
- `SubprocessPdfHeadReader.read_head`：每次讀之前先清掉 `work_dir` 底下之前留下的東西（worker 被
  強制結束時沒刪的；`pdf` 佇列同時只讀一份），把物件串流到 `work_dir` 底下的檔案
  （`ObjectStore.get_into`，不整份讀進記憶體；寫超過單檔上限就停、當成讀不了），讀完一定刪掉。
"""

import contextlib
import os
import shutil
import signal
import subprocess
import sys
import threading
import uuid
from collections.abc import Buffer
from dataclasses import dataclass, field
from pathlib import Path
from typing import IO, Final

from radar.domain.uploads import (
    MAX_READ_OUTPUT_BYTES,
    READER_EXIT_LIMIT_SETUP_MEMORY,
    READER_EXIT_LIMIT_UNAVAILABLE,
    READER_EXIT_MEMORY,
    READER_EXIT_MEMORY_SAMPLED,
    PdfHead,
    PdfMemoryGuard,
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
# 讀標準輸出的執行緒在子行程結束之後最多再等幾秒（管線關了它就會結束；這只是保險）。
_READER_JOIN_SECONDS: Final = 5.0


@dataclass(frozen=True)
class ChildResult:
    """子行程的結果：結束碼（被訊號結束是負的訊號編號）、標準輸出、有沒有逾時、輸出有沒有超過。"""

    returncode: int | None
    output: bytes
    timed_out: bool
    overflowed: bool


@dataclass
class _Output:
    chunks: list[bytes] = field(default_factory=list)
    overflowed: bool = False


def _read_capped(process: subprocess.Popen[bytes], limit: int, into: _Output) -> None:
    """從子行程的標準輸出最多收 `limit` 個位元組；多一個位元組就記下超過、結束整個群組（不等到時間
    上限）、關掉讀的那一端。讀完（子行程關掉輸出）就停。"""
    stream = process.stdout
    assert stream is not None
    received = 0
    try:
        while chunk := stream.read(4096):
            received += len(chunk)
            if received > limit:
                into.overflowed = True
                # 還沒回收才送（`poll` 和 `wait` 共用 Popen 自己的鎖）：回收之後行程編號可能已經
                # 給了別的行程。
                if process.poll() is None:
                    _kill_group(process)
                return
            into.chunks.append(chunk)
    finally:
        stream.close()


def _kill_group(process: subprocess.Popen[bytes]) -> None:
    """對子行程的整個行程群組送 SIGKILL（群組已經不在、或不能送不算錯）。只在子行程還沒回收時
    呼叫（回收之後行程編號可能已經給了別的行程）。"""
    with contextlib.suppress(ProcessLookupError, PermissionError):
        os.killpg(process.pid, signal.SIGKILL)


def run_isolated(arguments: list[str], *, timeout_seconds: float) -> ChildResult:
    """開 `python -I <arguments>`（環境只有 `CHILD_ENVIRONMENT`、新的行程群組、標準輸入與標準錯誤接
    `/dev/null`），最多讀 `MAX_READ_OUTPUT_BYTES` 的標準輸出，等它結束或逾時（逾時對整個群組送
    SIGKILL），一定回收。"""
    process = subprocess.Popen(
        [sys.executable, "-I", *arguments],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        env=CHILD_ENVIRONMENT,
        start_new_session=True,
        close_fds=True,
    )
    # `Popen` 成功之後的每一步都在 try 裡：出了任何事，子行程都會被結束、回收。
    output = _Output()
    reader: threading.Thread | None = None
    timed_out = False
    try:
        reader = threading.Thread(
            target=_read_capped, args=(process, MAX_READ_OUTPUT_BYTES, output), daemon=True
        )
        reader.start()
        try:
            process.wait(timeout=timeout_seconds)
        except subprocess.TimeoutExpired:
            timed_out = True
    finally:
        if process.returncode is None:
            # 還沒回收（逾時，或上面出了錯）：結束整個群組再回收。
            _kill_group(process)
            process.wait()
        if reader is not None:
            reader.join(timeout=_READER_JOIN_SECONDS)
        if process.stdout is not None:
            process.stdout.close()
    return ChildResult(
        returncode=process.returncode,
        output=b"".join(output.chunks),
        timed_out=timed_out,
        overflowed=output.overflowed,
    )


def head_from_result(result: ChildResult) -> PdfHead:
    """子行程的結果 → 讀到的值（輸出當使用者輸入驗證）。

    Raises:
        PdfReadError: 逾時、超過記憶體上限（`detail` 是哪一道）、設不了記憶體上限、輸出超過長度、
            結束碼不是 0、輸出不對。
    """
    if result.timed_out:
        raise PdfReadError(PdfReadFailure.TIME_LIMIT)
    if result.overflowed:
        # 輸出超過時這裡送了 SIGKILL：不是記憶體。
        raise PdfReadError(PdfReadFailure.OUTPUT_INVALID)
    code = result.returncode
    if code == READER_EXIT_MEMORY:
        raise PdfReadError(PdfReadFailure.MEMORY_LIMIT, PdfMemoryGuard.ADDRESS_SPACE)
    if code == READER_EXIT_MEMORY_SAMPLED:
        raise PdfReadError(PdfReadFailure.MEMORY_LIMIT, PdfMemoryGuard.SAMPLED)
    if code == -signal.SIGKILL:
        raise PdfReadError(PdfReadFailure.MEMORY_LIMIT, PdfMemoryGuard.KILLED)
    if code in (READER_EXIT_LIMIT_UNAVAILABLE, READER_EXIT_LIMIT_SETUP_MEMORY):
        raise PdfReadError(PdfReadFailure.MEMORY_LIMIT_UNAVAILABLE)
    if code != 0:
        raise PdfReadError(PdfReadFailure.UNREADABLE)
    return parse_pdf_head(result.output)


def read_pdf_file(
    path: Path, *, max_pages: int, memory_limit_bytes: int, timeout_seconds: float
) -> PdfHead:
    """在子行程裡讀 `path` 的前 `max_pages` 頁。

    Raises:
        PdfReadError: 見 `head_from_result`。
    """
    result = run_isolated(
        ["-m", CHILD_MODULE, str(path), str(max_pages), str(memory_limit_bytes)],
        timeout_seconds=timeout_seconds,
    )
    return head_from_result(result)


class LocalFileTooLargeError(Exception):
    """寫進本機暫存檔的內容超過單檔上限。"""


class _CappedFile:
    """寫進 `target`，累計超過 `max_bytes` 就丟 `LocalFileTooLargeError`（那一段不寫）。"""

    def __init__(self, target: IO[bytes], max_bytes: int) -> None:
        self._target = target
        self._max_bytes = max_bytes
        self._written = 0

    def write(self, data: Buffer, /) -> int:
        size = memoryview(data).nbytes
        if self._written + size > self._max_bytes:
            raise LocalFileTooLargeError
        self._written += size
        return self._target.write(data)


def clear_work_dir(work_dir: Path) -> None:
    """刪掉 `work_dir` 底下所有東西（之前被強制結束時留下的本機暫存檔），`work_dir` 本身留著或
    建好（只有這個使用者能讀寫）。"""
    work_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    for entry in work_dir.iterdir():
        if entry.is_dir() and not entry.is_symlink():
            shutil.rmtree(entry, ignore_errors=True)
        else:
            entry.unlink(missing_ok=True)


@dataclass(frozen=True)
class SubprocessPdfHeadReader:
    """worker 讀上傳的 PDF：上限來自 `config/uploads.yaml`、`work_dir` 是本機暫存檔的資料夾（由
    `bootstrap.build_pdf_head_reader` 組）。"""

    max_pages: int
    memory_limit_bytes: int
    timeout_seconds: float
    max_file_bytes: int
    work_dir: Path

    def read_head(self, store: ObjectStore, key: str) -> PdfHead:
        """清掉 `work_dir` 之前留下的東西，把 `key` 串流到 `work_dir` 底下的一個新資料夾裡的檔案、
        交給子行程讀，用完刪掉那個資料夾。

        Raises:
            ObjectNotFoundError: 物件不在。
            PdfReadError: 讀不了（含寫進本機的內容超過單檔上限）。
        """
        clear_work_dir(self.work_dir)
        directory = self.work_dir / uuid.uuid4().hex
        directory.mkdir(mode=0o700)
        try:
            local = directory / _LOCAL_NAME
            try:
                with local.open("wb") as target:
                    store.get_into(key, _CappedFile(target, self.max_file_bytes))
            except LocalFileTooLargeError:
                raise PdfReadError(PdfReadFailure.UNREADABLE) from None
            return read_pdf_file(
                local,
                max_pages=self.max_pages,
                memory_limit_bytes=self.memory_limit_bytes,
                timeout_seconds=self.timeout_seconds,
            )
        finally:
            shutil.rmtree(directory, ignore_errors=True)
