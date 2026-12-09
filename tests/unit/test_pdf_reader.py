"""讀 PDF 的子行程（Story 6.3、ADR-0078），開真的子行程、讀執行時組出來的 PDF：

- 讀得到頁數、文件資訊的標題或第一頁第一行、DOI（正規化過）。
- 損壞的 → `unreadable`；超過記憶體上限 → `memory_limit`（壓縮後只有幾百 KB、解開要好幾百 MB，
  pypdf 自己的單一串流上限 75 MB 擋不住，所以只可能是記憶體那一道擋下的）；超過時間上限 →
  `time_limit`，整個行程群組被結束、回收（沒有殭屍），而且很快回來。
- 讀完之後下一份照常讀（讀不了不影響之後的）。
- 子行程的環境只有 `PATH` 與 `MALLOC_ARENA_MAX`（不繼承這個行程的秘密）。
- `SubprocessPdfHeadReader`：從物件儲存串流到本機暫存資料夾、讀完刪掉（成功與失敗都刪）。

macOS 與 Linux 跑同一組（Linux 另有 RLIMIT_AS 那一道，ADR-0078「子行程」）。
"""

import contextlib
import os
import tempfile
import time
import uuid
from pathlib import Path

import pytest

from radar.adapters import pdf as pdf_reader
from radar.adapters.fake import FakeObjectStore
from radar.domain.storage_keys import ObjectNotFoundError, upload_tmp_key
from radar.domain.uploads import MIB, PdfHead, PdfReadError, PdfReadFailure
from tests.pdf_samples import broken_pdf, make_pdf, memory_bomb_pdf, slow_pdf

LIMIT = 200 * MIB


def _read(path: Path, *, timeout: float = 30, limit: int = LIMIT) -> PdfHead:
    return pdf_reader.read_pdf_file(
        path, max_pages=3, memory_limit_bytes=limit, timeout_seconds=timeout
    )


def _write(tmp_path: Path, data: bytes, name: str = "sample.bin") -> Path:
    path = tmp_path / name
    path.write_bytes(data)
    return path


def _no_children_left() -> bool:
    """這個測試行程沒有任何子行程（活著的或沒回收的殭屍）：`waitpid` 找不到子行程。"""
    try:
        os.waitpid(-1, os.WNOHANG)
    except ChildProcessError:
        return True
    return False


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


def test_doi_beyond_the_read_pages_is_not_seen(tmp_path: Path) -> None:
    pages = ["Some Title For This Paper", "two", "three", "doi 10.1234/late"]
    assert _read(_write(tmp_path, make_pdf(pages))).doi is None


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
    assert caught.value.reason is PdfReadFailure.MEMORY_LIMIT
    assert time.monotonic() - started < 30
    assert _no_children_left()


def test_slow_pdf_is_stopped_by_the_time_limit_and_reaped(tmp_path: Path) -> None:
    path = _write(tmp_path, slow_pdf(repeats=50_000))
    started = time.monotonic()
    with pytest.raises(PdfReadError) as caught:
        _read(path, timeout=0.5)
    elapsed = time.monotonic() - started
    assert caught.value.reason is PdfReadFailure.TIME_LIMIT
    # 時間到就結束整個群組，不等它讀完（讀完要三秒以上）。
    assert elapsed < 2
    assert _no_children_left()


def test_next_pdf_reads_normally_after_failures(tmp_path: Path) -> None:
    for data in (broken_pdf(), memory_bomb_pdf()):
        with pytest.raises(PdfReadError):
            _read(_write(tmp_path, data))
    head = _read(_write(tmp_path, make_pdf(["After Failures Comes A Good One"])))
    assert head.page_count == 1


def test_child_environment_carries_no_secrets() -> None:
    assert set(pdf_reader.CHILD_ENVIRONMENT) == {"PATH", "MALLOC_ARENA_MAX"}
    assert not any(value.startswith("RADAR") for value in pdf_reader.CHILD_ENVIRONMENT.values())


@pytest.mark.parametrize("data", [make_pdf(["A Readable Paper Title Here"]), broken_pdf()])
def test_reader_streams_to_a_local_file_and_removes_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, data: bytes
) -> None:
    base = tmp_path / "work"
    base.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(base))
    store = FakeObjectStore()
    key = upload_tmp_key(uuid.uuid4(), prefix="")
    store.put(key, data, content_type="application/pdf")
    reader = pdf_reader.SubprocessPdfHeadReader(
        max_pages=3, memory_limit_bytes=LIMIT, timeout_seconds=30
    )
    with contextlib.suppress(PdfReadError):
        reader.read_head(store, key)
    assert sorted(base.iterdir()) == []


def test_reader_reports_a_missing_object(tmp_path: Path) -> None:
    reader = pdf_reader.SubprocessPdfHeadReader(
        max_pages=3, memory_limit_bytes=LIMIT, timeout_seconds=30
    )
    with pytest.raises(ObjectNotFoundError):
        reader.read_head(FakeObjectStore(), upload_tmp_key(uuid.uuid4(), prefix=""))
