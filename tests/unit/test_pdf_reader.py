"""讀 PDF 的子行程（Story 6.3、ADR-0078），開真的子行程、讀執行時組出來的 PDF：

- 讀得到頁數、文件資訊的標題或第一頁第一行、DOI（正規化過；括號是 DOI 的一部分時留著，尾端的句讀
  與多出來的右括號去掉，看不懂的候選跳過）；DOI 在第二頁也找得到。
- 要密碼的 PDF 讀不了；空白密碼開得了的照讀。沒有頁的 → 輸出不對。
- 損壞的 → `unreadable`；超過記憶體上限 → `memory_limit`（壓縮後只有幾百 KB、解開要好幾百 MB，
  pypdf 自己的單一串流上限 75 MB 擋不住，所以只可能是記憶體那一道擋下的），而且**看得到是哪一道**：
  Linux 是位址空間上限在配置的那一刻擋下（`address_space`），macOS 是看門的執行緒（`sampled`）；
  兩個平台跑同一個測試、只是斷言的細分原因不同。Linux 上設不了位址空間的上限就不讀
  （`memory_limit_unavailable`；用一個硬上限比需要的低的行程證明，macOS 不設這一道、照讀）。
- 超過時間上限 → `time_limit`：整個行程群組被結束、回收（沒有殭屍），在時限後很快回來（讀完要十幾
  秒、時限 2 秒，所以一定是在讀的時候被結束的）。
- 讀不了（損壞、記憶體、逾時）之後下一份照常讀。
- 子行程的環境（真的開子行程看）：沒有這個行程的秘密、`-I` 生效、標準輸入是空的。輸出超過上限：
  不等到時限，馬上結束。結束碼與輸出對到原因（`head_from_result`，含被 SIGKILL 結束）。
- PDF 的內文不離開子行程：讀到的值、測試行程的標準輸出與標準錯誤都沒有內文的金絲雀。
- `SubprocessPdfHeadReader`：用 `get_into` 串流到 `work_dir` 底下的檔案（讀的時候檔案在那裡、不用
  `get`），讀完刪掉（成功、失敗、串流到一半失敗都刪）；每次讀之前清掉之前留下的；寫超過單檔上限就
  停、當成讀不了。

`import radar.adapters.pdf` 不載入 pypdf：開一個乾淨的 Python 看（這個測試行程裡別的測試可能已經
載入）。
"""

import json
import os
import subprocess
import sys
import time
import uuid
from io import Writer
from pathlib import Path

import pytest

from radar.adapters import pdf as pdf_reader
from radar.adapters.fake import FakeObjectStore
from radar.domain.storage_keys import ObjectNotFoundError, upload_tmp_key
from radar.domain.uploads import (
    MAX_READ_OUTPUT_BYTES,
    MIB,
    READER_EXIT_LIMIT_UNAVAILABLE,
    READER_EXIT_MEMORY,
    READER_EXIT_MEMORY_SAMPLED,
    PdfHead,
    PdfMemoryGuard,
    PdfReadError,
    PdfReadFailure,
)
from tests.pdf_samples import broken_pdf, make_pdf, memory_bomb_pdf, slow_pdf

LIMIT = 200 * MIB
ROOT = Path(__file__).resolve().parents[2]
ON_LINUX = sys.platform.startswith("linux")
BODY_CANARY = "bodycanary9d2a"
GOOD = make_pdf(["A Readable Paper Title Here", f"second page {BODY_CANARY}"])


def _read(path: Path, *, timeout: float = 30, limit: int = LIMIT, pages: int = 3) -> PdfHead:
    return pdf_reader.read_pdf_file(
        path, max_pages=pages, memory_limit_bytes=limit, timeout_seconds=timeout
    )


def _write(tmp_path: Path, data: bytes, name: str = "sample.bin") -> Path:
    path = tmp_path / name
    path.write_bytes(data)
    return path


def _no_children_left() -> bool:
    """這個測試行程沒有任何子行程（活著的或沒回收的殭屍）：`waitpid` 找不到子行程。子行程不開孫行程
    （讀 PDF 的子行程本體只有一個行程），所以看直接的子行程就夠。"""
    try:
        os.waitpid(-1, os.WNOHANG)
    except ChildProcessError:
        return True
    return False


def _reason(error: pytest.ExceptionInfo[PdfReadError]) -> tuple[PdfReadFailure, object]:
    return error.value.reason, error.value.detail


# --- 讀得到的值 -------------------------------------------------------------------------------


def test_reads_pages_title_and_doi(tmp_path: Path) -> None:
    pdf = make_pdf(
        [
            "Understanding Platform Ecosystems in Information Systems\n"
            "https://doi.org/10.1287/ISRE.2024.0001.",
            "page two",
            "page three",
            "page four",
        ]
    )
    head = _read(_write(tmp_path, pdf))
    assert head == PdfHead(
        doi="10.1287/isre.2024.0001",
        title="Understanding Platform Ecosystems in Information Systems",
        page_count=4,
    )


def test_metadata_title_wins(tmp_path: Path) -> None:
    head = _read(_write(tmp_path, make_pdf(["short"], title="Metadata Title Of The Paper")))
    assert head == PdfHead(doi=None, title="Metadata Title Of The Paper", page_count=1)


@pytest.mark.parametrize(
    ("first_page", "title"),
    [
        ("A First Line That Looks Like A Title", "A First Line That Looks Like A Title"),
        ("\n\n  Leading   Blank   Lines Then Title  ", "Leading Blank Lines Then Title"),
        ("Too short", None),  # 第一行不到 10 個字元：不猜
    ],
)
def test_blank_metadata_title_falls_back_to_the_first_line(
    tmp_path: Path, first_page: str, title: str | None
) -> None:
    head = _read(_write(tmp_path, make_pdf([first_page], title="   ")))
    assert head.title == title


@pytest.mark.parametrize(
    ("text", "doi"),
    [
        # 括號是 DOI 的一部分（Lancet 的寫法）：留著；外面包的括號與句點去掉。
        ("(doi:10.1016/S0140-6736(20)30183-5).", "10.1016/s0140-6736(20)30183-5"),
        ("see 10.1234/abc), and more", "10.1234/abc"),
        ("10.1234/abc;", "10.1234/abc"),
        # 去掉句讀之後斜線後面什麼都沒有的候選跳過，找下一個。
        ("10.1234/. then 10.5678/real-one", "10.5678/real-one"),
    ],
)
def test_doi_candidates_are_trimmed_and_checked(tmp_path: Path, text: str, doi: str) -> None:
    head = _read(_write(tmp_path, make_pdf(["A Paper Title For Doi Tests", text])))
    assert head.doi == doi


def test_doi_beyond_the_read_pages_is_not_seen(tmp_path: Path) -> None:
    pages = ["Some Title For This Paper", "two", "three", "doi 10.1234/late"]
    assert _read(_write(tmp_path, make_pdf(pages))).doi is None


def test_pdf_without_pages_is_invalid_output(tmp_path: Path) -> None:
    with pytest.raises(PdfReadError) as caught:
        _read(_write(tmp_path, make_pdf([])))
    assert caught.value.reason is PdfReadFailure.OUTPUT_INVALID


def _encrypted(user_password: str) -> bytes:
    import io

    from pypdf import PdfReader, PdfWriter

    writer = PdfWriter(clone_from=PdfReader(io.BytesIO(GOOD)))
    writer.encrypt(user_password=user_password, owner_password="owner-only", algorithm="RC4-128")
    out = io.BytesIO()
    writer.write(out)
    return out.getvalue()


def test_password_protected_pdf_is_unreadable(tmp_path: Path) -> None:
    with pytest.raises(PdfReadError) as caught:
        _read(_write(tmp_path, _encrypted("needs-a-password")))
    assert caught.value.reason is PdfReadFailure.UNREADABLE


def test_blank_password_pdf_is_read(tmp_path: Path) -> None:
    head = _read(_write(tmp_path, _encrypted("")))
    assert (head.title, head.page_count) == ("A Readable Paper Title Here", 2)


def test_pdf_text_never_leaves_the_child(tmp_path: Path, capfd: pytest.CaptureFixture[str]) -> None:
    head = _read(_write(tmp_path, GOOD))
    with pytest.raises(PdfReadError) as caught:
        _read(_write(tmp_path, broken_pdf() + BODY_CANARY.encode(), "broken.bin"))
    captured = capfd.readouterr()
    assert BODY_CANARY not in repr(head)
    assert BODY_CANARY not in str(caught.value)
    assert BODY_CANARY not in captured.out + captured.err


# --- 讀不了 -----------------------------------------------------------------------------------


def test_broken_pdf_is_unreadable(tmp_path: Path) -> None:
    with pytest.raises(PdfReadError) as caught:
        _read(_write(tmp_path, broken_pdf()))
    assert caught.value.reason is PdfReadFailure.UNREADABLE


def test_memory_bomb_is_stopped_by_the_memory_limit(tmp_path: Path) -> None:
    data = memory_bomb_pdf()
    assert len(data) < 2 * MIB  # 壓縮後很小，解開才大
    started = time.monotonic()
    with pytest.raises(PdfReadError) as caught:
        _read(_write(tmp_path, data))
    # Linux：位址空間上限在配置的那一刻擋下（MemoryError）；macOS 沒有這一道，是看門的執行緒。
    expected = PdfMemoryGuard.ADDRESS_SPACE if ON_LINUX else PdfMemoryGuard.SAMPLED
    assert _reason(caught) == (PdfReadFailure.MEMORY_LIMIT, expected)
    assert time.monotonic() - started < 30
    assert _no_children_left()


def test_linux_refuses_to_read_without_a_hard_limit(tmp_path: Path) -> None:
    # 在另一個行程裡把位址空間的硬上限壓到 2 GiB，再要求 8 GiB 的記憶體上限：子行程算出來的位址
    # 空間上限比既有的硬上限高、設不了。Linux 上不讀（固定的原因）；macOS 不設這一道、照讀。
    path = _write(tmp_path, GOOD)
    script = (
        "import resource, sys\n"
        "from pathlib import Path\n"
        "try:\n"
        "    resource.setrlimit(resource.RLIMIT_AS, (2 << 30, 2 << 30))\n"
        "except (ValueError, OSError):\n"
        "    pass\n"
        "from radar.adapters.pdf import read_pdf_file\n"
        "from radar.domain.uploads import PdfReadError\n"
        "try:\n"
        "    read_pdf_file(Path(sys.argv[1]), max_pages=3, memory_limit_bytes=8 << 30,"
        " timeout_seconds=30)\n"
        "except PdfReadError as exc:\n"
        "    print(exc.reason.value)\n"
        "else:\n"
        "    print('read')\n"
    )
    done = subprocess.run(
        [sys.executable, "-c", script, str(path)],
        capture_output=True,
        text=True,
        timeout=60,
        cwd=ROOT,
        check=False,
    )
    assert done.returncode == 0, done.stderr
    expected = PdfReadFailure.MEMORY_LIMIT_UNAVAILABLE.value if ON_LINUX else "read"
    assert done.stdout.strip() == expected


def test_slow_pdf_is_stopped_by_the_time_limit_and_reaped(tmp_path: Path) -> None:
    path = _write(tmp_path, slow_pdf())
    started = time.monotonic()
    with pytest.raises(PdfReadError) as caught:
        _read(path, timeout=2, pages=10)
    elapsed = time.monotonic() - started
    assert caught.value.reason is PdfReadFailure.TIME_LIMIT
    # 時間到就結束整個群組，不等它讀完（十頁要十幾秒）。
    assert 2 <= elapsed < 6
    assert _no_children_left()


def test_next_pdf_reads_normally_after_failures(tmp_path: Path) -> None:
    for name, data, timeout in (
        ("broken", broken_pdf(), 30.0),
        ("bomb", memory_bomb_pdf(), 30.0),
        ("slow", slow_pdf(), 2.0),
    ):
        with pytest.raises(PdfReadError):
            _read(_write(tmp_path, data, name), timeout=timeout, pages=10)
    head = _read(_write(tmp_path, GOOD))
    assert head == PdfHead(doi=None, title="A Readable Paper Title Here", page_count=2)
    assert _no_children_left()


# --- 子行程本身 -------------------------------------------------------------------------------


def test_child_gets_no_secrets_and_runs_isolated(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("RADAR_DATABASE_URL", "postgresql://secret-canary@db/x")
    monkeypatch.setenv("PYTHONPATH", "/somewhere-else")
    monkeypatch.setenv("PYTHONSTARTUP", "/somewhere-else/start.py")
    script = (
        "import json, os, sys\n"
        "print(json.dumps({'env': dict(os.environ), 'isolated': sys.flags.isolated,"
        " 'stdin': sys.stdin.read()}))\n"
    )
    result = pdf_reader.run_isolated(["-c", script], timeout_seconds=30)
    assert (result.returncode, result.timed_out, result.overflowed) == (0, False, False)
    seen = json.loads(result.output)
    # Python 自己可能補上 LC_CTYPE（C locale 的轉換）；其他的只能是給它的那兩個。
    assert set(seen["env"]) - {"LC_CTYPE", "__CF_USER_TEXT_ENCODING"} == {
        "PATH",
        "MALLOC_ARENA_MAX",
    }
    assert "secret-canary" not in result.output.decode()
    assert seen["isolated"] == 1
    assert seen["stdin"] == ""


def test_too_much_output_ends_the_child_right_away() -> None:
    script = (
        "import sys, time\n"
        f"sys.stdout.write('x' * {MAX_READ_OUTPUT_BYTES * 8})\n"
        "sys.stdout.flush()\n"
        "time.sleep(60)\n"
    )
    started = time.monotonic()
    result = pdf_reader.run_isolated(["-c", script], timeout_seconds=30)
    assert result.overflowed
    assert not result.timed_out
    assert len(result.output) <= MAX_READ_OUTPUT_BYTES
    assert time.monotonic() - started < 10
    assert _no_children_left()
    with pytest.raises(PdfReadError) as caught:
        pdf_reader.head_from_result(result)
    assert caught.value.reason is PdfReadFailure.OUTPUT_INVALID


@pytest.mark.parametrize(
    ("code", "timed_out", "overflowed", "expected"),
    [
        (READER_EXIT_MEMORY, False, False, (PdfReadFailure.MEMORY_LIMIT, "address_space")),
        (READER_EXIT_MEMORY_SAMPLED, False, False, (PdfReadFailure.MEMORY_LIMIT, "sampled")),
        (-9, False, False, (PdfReadFailure.MEMORY_LIMIT, "killed")),
        (
            READER_EXIT_LIMIT_UNAVAILABLE,
            False,
            False,
            (PdfReadFailure.MEMORY_LIMIT_UNAVAILABLE, None),
        ),
        (-9, True, False, (PdfReadFailure.TIME_LIMIT, None)),
        (1, False, True, (PdfReadFailure.OUTPUT_INVALID, None)),
        (-9, False, True, (PdfReadFailure.OUTPUT_INVALID, None)),  # 輸出超過、這裡結束的
        (1, False, False, (PdfReadFailure.UNREADABLE, None)),
        (0, False, False, (PdfReadFailure.OUTPUT_INVALID, None)),  # 沒有輸出
    ],
)
def test_child_results_map_to_reasons(
    code: int, timed_out: bool, overflowed: bool, expected: tuple[PdfReadFailure, str | None]
) -> None:
    with pytest.raises(PdfReadError) as caught:
        pdf_reader.head_from_result(
            pdf_reader.ChildResult(
                returncode=code, output=b"", timed_out=timed_out, overflowed=overflowed
            )
        )
    assert _reason(caught) == expected


def test_importing_the_reader_does_not_load_pypdf() -> None:
    done = subprocess.run(
        [
            sys.executable,
            "-c",
            "import sys, radar.adapters.pdf, radar.entrypoints.bootstrap;"
            " print('pypdf' in sys.modules)",
        ],
        capture_output=True,
        text=True,
        timeout=60,
        cwd=ROOT,
        check=False,
    )
    assert (done.returncode, done.stdout.strip()) == (0, "False"), done.stderr


# --- 從物件儲存讀 -----------------------------------------------------------------------------


class _RecordingStore(FakeObjectStore):
    """記下 `get_into` 寫進去的檔案在不在 `work_dir` 底下；`get` 不准用（會整份讀進記憶體）；
    `fail_after` 給了就在寫了那麼多位元組之後丟錯（串流到一半斷掉）。"""

    def __init__(self, work_dir: Path, *, fail_after: int | None = None) -> None:
        super().__init__()
        self.work_dir = work_dir
        self.fail_after = fail_after
        self.seen_files: list[list[tuple[Path, bool]]] = []

    def get_into(self, key: str, target: Writer[bytes]) -> None:
        data = self.objects[key]
        if self.fail_after is not None:
            target.write(data[: self.fail_after])
            self.seen_files.append(self._files())
            raise OSError("stream broke")
        for start in range(0, len(data), 64 * 1024):
            target.write(data[start : start + 64 * 1024])
        self.seen_files.append(self._files())

    def _files(self) -> list[tuple[Path, bool]]:
        return [(path, path.is_file()) for path in sorted(self.work_dir.rglob("*"))]

    def get(self, key: str) -> bytes:
        raise AssertionError("讀 PDF 不准整份讀進記憶體")


def _reader(
    work_dir: Path, *, max_file_bytes: int = 50 * MIB
) -> pdf_reader.SubprocessPdfHeadReader:
    return pdf_reader.SubprocessPdfHeadReader(
        max_pages=3,
        memory_limit_bytes=LIMIT,
        timeout_seconds=30,
        max_file_bytes=max_file_bytes,
        work_dir=work_dir,
    )


def _stored(store: FakeObjectStore, data: bytes) -> str:
    key = upload_tmp_key(uuid.uuid4(), prefix="")
    store.put(key, data, content_type="application/pdf")
    return key


def test_reader_streams_to_a_local_file_and_removes_it(tmp_path: Path) -> None:
    work = tmp_path / "work"
    store = _RecordingStore(work)
    head = _reader(work).read_head(store, _stored(store, GOOD))
    assert head.page_count == 2
    # 讀的時候檔案在 work_dir 底下（一個資料夾、一個檔），讀完都刪了。
    (files,) = store.seen_files
    assert len([path for path, is_file in files if is_file]) == 1
    assert all(path.is_relative_to(work) for path, _is_file in files)
    assert sorted(work.iterdir()) == []


def test_reader_removes_the_local_file_when_reading_fails(tmp_path: Path) -> None:
    work = tmp_path / "work"
    store = _RecordingStore(work)
    with pytest.raises(PdfReadError) as caught:
        _reader(work).read_head(store, _stored(store, broken_pdf()))
    assert caught.value.reason is PdfReadFailure.UNREADABLE
    assert sorted(work.iterdir()) == []


def test_reader_removes_the_local_file_when_the_stream_breaks(tmp_path: Path) -> None:
    work = tmp_path / "work"
    store = _RecordingStore(work, fail_after=100)
    with pytest.raises(OSError, match="stream broke"):
        _reader(work).read_head(store, _stored(store, GOOD))
    assert store.seen_files
    assert store.seen_files[0]
    assert sorted(work.iterdir()) == []


def test_reader_clears_what_an_earlier_crash_left(tmp_path: Path) -> None:
    work = tmp_path / "work"
    leftover = work / "abandoned"
    leftover.mkdir(parents=True)
    (leftover / "upload.bin").write_bytes(GOOD)
    (work / "stray.bin").write_bytes(b"x")
    store = _RecordingStore(work)
    _reader(work).read_head(store, _stored(store, GOOD))
    (files,) = store.seen_files
    assert not any(path.name in {"abandoned", "stray.bin"} for path, _is_file in files)
    assert sorted(work.iterdir()) == []


def test_reader_stops_writing_past_the_file_limit(tmp_path: Path) -> None:
    work = tmp_path / "work"
    store = FakeObjectStore()
    data = GOOD + b"\n" + b"0" * (200 * 1024)
    with pytest.raises(PdfReadError) as caught:
        _reader(work, max_file_bytes=128 * 1024).read_head(store, _stored(store, data))
    assert caught.value.reason is PdfReadFailure.UNREADABLE
    assert sorted(work.iterdir()) == []


def test_reader_reports_a_missing_object(tmp_path: Path) -> None:
    with pytest.raises(ObjectNotFoundError):
        _reader(tmp_path / "work").read_head(
            FakeObjectStore(), upload_tmp_key(uuid.uuid4(), prefix="")
        )
