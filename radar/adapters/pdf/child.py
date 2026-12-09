"""讀 PDF 的子行程本體（Story 6.3、ADR-0078）。

`python -I -m <這個模組> <檔案> <頁數> <記憶體上限的位元組數>`。

只由同一個套件的 `read_pdf_file` 開；不給別的地方 import（父行程不載入 pypdf）。

1. 先載入 pypdf，再設記憶體上限（兩道，同一組程式在 macOS 與 Linux 都跑）：
   - Linux：`RLIMIT_AS`（位址空間）設成「現在的位址空間＋（上限 − 現在實際用到的記憶體）」。一次
     很大的配置在要的那一刻就失敗（`MemoryError`），不會先把記憶體吃掉。macOS 不強制這個上限。
   - 兩個平台：一條看門的執行緒每 20 毫秒看一次實際用到的記憶體的峰值（`ru_maxrss`），超過上限就
     立刻以 `EXIT_MEMORY` 結束整個行程。
2. 讀頁數、文件資訊的標題、前 N 頁的文字；用規則式比對找 DOI 候選（Crossref 建議的寫法）。標題沒有
   時取第一頁第一行像標題的字。
3. 標準輸出只寫一個 JSON 物件（`doi`、`title`、`page_count`），只用 ASCII；PDF 的內文不寫到任何
   地方（標準錯誤由父行程丟掉）。

結束碼：0 讀好了；`EXIT_UNREADABLE` 讀不了（損壞、加密、不是 PDF、其他錯誤）；`EXIT_MEMORY` 超過
記憶體上限（`MemoryError`，或看門的執行緒看到超過）；`EXIT_USAGE` 參數不對。
"""

import json
import os
import re
import resource
import sys
import threading
from typing import Any, Final

from pypdf import PdfReader

from radar.domain.member_text_characters import is_rejected_character
from radar.domain.uploads import (
    MAX_READ_DOI_LENGTH,
    MAX_READ_TITLE_LENGTH,
    READER_EXIT_MEMORY,
    READER_EXIT_UNREADABLE,
    READER_EXIT_USAGE,
)

EXIT_USAGE: Final = READER_EXIT_USAGE
EXIT_UNREADABLE: Final = READER_EXIT_UNREADABLE
EXIT_MEMORY: Final = READER_EXIT_MEMORY

_WATCH_SECONDS: Final = 0.02
# 每頁最多看多少字（找 DOI 與標題只要開頭；超過的不看）。
_PAGE_TEXT_LIMIT: Final = 200_000
# 推測的標題（第一頁第一行）：至少幾個字元才像標題。
_TITLE_MIN_LENGTH: Final = 10
# Crossref 建議的 DOI 比對寫法（https://www.crossref.org/blog/dois-and-matching-regular-expressions/）。
_DOI = re.compile(r"\b10\.\d{4,9}/[-._;()/:A-Za-z0-9]+")
_TRAILING = ".,;:)"
_SPACES = re.compile(r"\s+")


def _peak_rss_bytes() -> int:
    """這個行程到目前為止實際用到的記憶體的峰值（位元組）。macOS 的 `ru_maxrss` 單位是位元組，
    Linux 是 KiB。"""
    peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return peak if sys.platform == "darwin" else peak * 1024


def _address_space_bytes() -> int | None:
    """Linux：現在的位址空間大小（`/proc/self/statm` 第一欄 × 頁大小）；讀不到是 None。"""
    try:
        with open("/proc/self/statm", encoding="ascii") as statm:
            pages = int(statm.read().split()[0])
    except OSError, ValueError, IndexError:
        return None
    return pages * os.sysconf("SC_PAGE_SIZE")


def limit_memory(limit_bytes: int) -> None:
    """設兩道記憶體上限（見模組說明）。要在載入 pypdf 之後、開始讀之前呼叫。"""

    def watch() -> None:
        while True:
            if _peak_rss_bytes() > limit_bytes:
                os._exit(EXIT_MEMORY)
            threading.Event().wait(_WATCH_SECONDS)

    # 執行緒先開（它自己的堆疊也算在位址空間裡），再設位址空間的上限。
    threading.Thread(target=watch, daemon=True).start()
    if sys.platform.startswith("linux"):
        current = _address_space_bytes()
        if current is not None:
            room = max(limit_bytes - _peak_rss_bytes(), 0)
            ceiling = current + room
            resource.setrlimit(resource.RLIMIT_AS, (ceiling, ceiling))


def _clean(text: str) -> str:
    """空白合成一個、去頭尾，拿掉控制字元與看不見的格式字元。"""
    kept = "".join(" " if is_rejected_character(char) else char for char in text)
    return _SPACES.sub(" ", kept).strip()


def _title(metadata_title: object, first_page: str) -> str | None:
    if isinstance(metadata_title, str):
        cleaned = _clean(metadata_title)
        if cleaned and len(cleaned) <= MAX_READ_TITLE_LENGTH:
            return cleaned
    for line in first_page.splitlines():
        cleaned = _clean(line)
        if not cleaned:
            continue
        if _TITLE_MIN_LENGTH <= len(cleaned) <= MAX_READ_TITLE_LENGTH:
            return cleaned
        return None
    return None


def _doi(texts: list[str]) -> str | None:
    for text in texts:
        for match in _DOI.finditer(text):
            candidate = match.group(0).rstrip(_TRAILING)
            if len(candidate) <= MAX_READ_DOI_LENGTH:
                return candidate
    return None


def read_head(path: str, max_pages: int) -> dict[str, Any]:
    """讀頁數、標題、DOI。讀不了丟 pypdf 或其他的例外（由 `main` 換成結束碼）。"""
    reader = PdfReader(path, strict=False)
    if reader.is_encrypted:
        # 只試空白密碼（很多 PDF 只限制列印）；要密碼的讀不了。
        reader.decrypt("")
    page_count = len(reader.pages)
    texts: list[str] = []
    for index in range(min(max_pages, page_count)):
        text = reader.pages[index].extract_text() or ""
        texts.append(text[:_PAGE_TEXT_LIMIT])
    metadata = reader.metadata
    metadata_texts = [str(value) for value in (metadata or {}).values() if isinstance(value, str)]
    return {
        "doi": _doi([*metadata_texts, *texts]),
        "title": _title(metadata.title if metadata else None, texts[0] if texts else ""),
        "page_count": page_count,
    }


def _caused_by_memory(error: BaseException) -> bool:
    """`error` 本身或串著的原因裡有 `MemoryError`（pypdf 有時把它包成自己的例外）。"""
    seen: set[int] = set()
    current: BaseException | None = error
    while current is not None and id(current) not in seen:
        if isinstance(current, MemoryError):
            return True
        seen.add(id(current))
        current = current.__cause__ or current.__context__
    return False


def main(argv: list[str]) -> int:
    try:
        path, max_pages, limit_bytes = argv[0], int(argv[1]), int(argv[2])
    except IndexError, ValueError:
        return EXIT_USAGE
    if len(argv) != 3 or max_pages < 1 or limit_bytes < 1:
        return EXIT_USAGE
    limit_memory(limit_bytes)
    try:
        head = read_head(path, max_pages)
    except MemoryError:
        return EXIT_MEMORY
    except Exception as exc:
        return EXIT_MEMORY if _caused_by_memory(exc) else EXIT_UNREADABLE
    sys.stdout.buffer.write(json.dumps(head, ensure_ascii=True).encode("ascii"))
    sys.stdout.buffer.flush()
    return 0


if __name__ == "__main__":
    # 不經 `sys.exit` 的清理（看門的執行緒是 daemon；這裡直接結束）。
    os._exit(main(sys.argv[1:]))
