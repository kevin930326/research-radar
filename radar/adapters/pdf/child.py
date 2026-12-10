"""讀 PDF 的子行程本體（Story 6.3、ADR-0078）。

`python -I -m <這個模組> <檔案> <頁數> <記憶體上限的位元組數>`。

只由同一個套件的 `read_pdf_file` 開；不給別的地方 import（父行程不載入 pypdf）。

1. 先載入 pypdf，再設記憶體上限（兩道，同一組程式在 macOS 與 Linux 都跑）：
   - 兩個平台：一條看門的執行緒每 20 毫秒看一次實際用到的記憶體（`_rss_bytes`），超過上限就
     立刻以 `EXIT_MEMORY_SAMPLED` 結束整個行程。迴圈裡不每輪建 `Event` 之類的物件；連取樣的小物件都
     配置不了（頂到位址空間上限）就以 `EXIT_MEMORY` 結束。
   - Linux：`RLIMIT_AS`（位址空間）照 `limits.plan_address_space_limit` 設（軟、硬上限一樣）。一次
     很大的配置在要的那一刻就失敗（`MemoryError` → `EXIT_MEMORY`），不會先把記憶體吃掉。**設不了
     就不讀**（`EXIT_LIMIT_UNAVAILABLE`）：讀不到目前的位址空間、比既有的硬上限高、`setrlimit`
     失敗。macOS 不強制這個上限，只靠看門的那一道。
   - 設好之後、開始讀之前先同步看一次（載入 pypdf 就已經超過的，不等第一次取樣）。
2. 讀頁數、文件資訊的標題、前 N 頁的文字；用規則式比對找 DOI 候選（Crossref 建議的寫法）：尾端的
   `.,;:` 與多出來（沒有配對的）`)` 去掉，`normalize_doi` 看不懂的跳過、找下一個。標題沒有時取第一頁
   第一行像標題的字。要密碼才能開的 PDF 讀不了（空白密碼開得了的照讀）。
3. 標準輸出只寫一個 JSON 物件（`doi`、`title`、`page_count`），只用 ASCII；PDF 的內文不寫到任何
   地方（標準錯誤由父行程丟掉）。

結束碼：0 讀好了；`EXIT_UNREADABLE` 讀不了（損壞、要密碼、不是 PDF、其他錯誤）；`EXIT_MEMORY` 配置
的那一刻被位址空間上限擋下（`MemoryError`）；`EXIT_MEMORY_SAMPLED` 看門的執行緒看到超過；
`EXIT_LIMIT_UNAVAILABLE` Linux 上設不了位址空間的上限；`EXIT_LIMIT_SETUP_MEMORY` 設上限的期間
（還沒開始讀）就配置不了（`MemoryError`，和讀的時候被擋下的 `EXIT_MEMORY` 分開）；`EXIT_USAGE` 參數
不對。
"""

import json
import os
import re
import resource
import sys
import threading
import time
from typing import Any, Final

from pypdf import PdfReader

from radar.domain.identifiers import InvalidIdentifierError, normalize_doi
from radar.domain.member_text_characters import is_rejected_character
from radar.domain.uploads import (
    MAX_READ_DOI_LENGTH,
    MAX_READ_TITLE_LENGTH,
    READER_EXIT_LIMIT_SETUP_MEMORY,
    READER_EXIT_LIMIT_UNAVAILABLE,
    READER_EXIT_MEMORY,
    READER_EXIT_MEMORY_SAMPLED,
    READER_EXIT_UNREADABLE,
    READER_EXIT_USAGE,
)

from .limits import plan_address_space_limit

EXIT_USAGE: Final = READER_EXIT_USAGE
EXIT_UNREADABLE: Final = READER_EXIT_UNREADABLE
EXIT_MEMORY: Final = READER_EXIT_MEMORY
EXIT_MEMORY_SAMPLED: Final = READER_EXIT_MEMORY_SAMPLED
EXIT_LIMIT_UNAVAILABLE: Final = READER_EXIT_LIMIT_UNAVAILABLE
EXIT_LIMIT_SETUP_MEMORY: Final = READER_EXIT_LIMIT_SETUP_MEMORY

_WATCH_SECONDS: Final = 0.02
# 每頁最多看多少字（找 DOI 與標題只要開頭；超過的不看）。
_PAGE_TEXT_LIMIT: Final = 200_000
# 推測的標題（第一頁第一行）：至少幾個字元才像標題。
_TITLE_MIN_LENGTH: Final = 10
# Crossref 建議的 DOI 比對寫法（https://www.crossref.org/blog/dois-and-matching-regular-expressions/）。
_DOI = re.compile(r"\b10\.\d{4,9}/[-._;()/:A-Za-z0-9]+")
_TRAILING = ".,;:"
_SPACES = re.compile(r"\s+")


def _statm_bytes(field: int) -> int | None:
    """Linux：`/proc/self/statm` 第 `field` 欄（0＝位址空間、1＝實際用到的記憶體）× 頁大小；
    讀不到是 None。"""
    try:
        with open("/proc/self/statm", encoding="ascii") as statm:
            pages = int(statm.read().split()[field])
    except OSError, ValueError, IndexError:
        return None
    return pages * os.sysconf("SC_PAGE_SIZE")


def _rss_bytes() -> int:
    """這個行程實際用到的記憶體（位元組），看門的執行緒與位址空間的算式都用它。

    - Linux：**現在**的值（`/proc/self/statm` 第二欄）。不能用 `ru_maxrss`：Linux 在 exec 時把
      exec 之前的峰值留給新的程式，子行程一開始就帶著父行程（worker、pytest）的峰值（CI 上
      第一個 PR 第一次推時，每一份正常的 PDF 都被當成超過上限）。讀不到時退回 `ru_maxrss`
      （只會更早擋下，不會放過）。
    - macOS：`ru_maxrss`（單位是位元組；exec 之後從新的程式開始算）。
    """
    if sys.platform != "darwin":
        current = _statm_bytes(1)
        if current is not None:
            return current
        return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss * 1024
    return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss


def _address_space_bytes() -> int | None:
    """Linux：現在的位址空間大小（`/proc/self/statm` 第一欄 × 頁大小）；讀不到是 None。"""
    return _statm_bytes(0)


class MemoryLimitUnavailableError(Exception):
    """Linux 上設不了位址空間的上限（不讀這一份）。"""


def limit_memory(limit_bytes: int) -> None:
    """設兩道記憶體上限（見模組說明）。要在載入 pypdf 之後、開始讀之前呼叫。

    Raises:
        MemoryLimitUnavailableError: Linux 上設不了位址空間的上限。
    """

    def watch() -> None:
        # Python 每次取樣仍會配置很小的物件（`getrusage` 的結果）；連這個都配置不了表示已經頂到位址
        # 空間的上限，當成配置被擋下結束（不讓看門的執行緒自己默默死掉）。
        try:
            while True:
                if _rss_bytes() > limit_bytes:
                    os._exit(EXIT_MEMORY_SAMPLED)
                time.sleep(_WATCH_SECONDS)
        except MemoryError:
            os._exit(EXIT_MEMORY)

    # 執行緒先開（它自己的堆疊也算在位址空間裡），再設位址空間的上限。
    threading.Thread(target=watch, daemon=True).start()
    if sys.platform.startswith("linux"):
        _soft, hard = resource.getrlimit(resource.RLIMIT_AS)
        ceiling = plan_address_space_limit(
            current=_address_space_bytes(),
            peak_rss=_rss_bytes(),
            limit=limit_bytes,
            hard=hard,
            unlimited=resource.RLIM_INFINITY,
        )
        if ceiling is None:
            raise MemoryLimitUnavailableError
        try:
            resource.setrlimit(resource.RLIMIT_AS, (ceiling, ceiling))
        except ValueError, OSError:
            raise MemoryLimitUnavailableError from None
    if _rss_bytes() > limit_bytes:
        os._exit(EXIT_MEMORY_SAMPLED)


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


def _trim(candidate: str) -> str:
    """去掉 DOI 候選尾端的句讀（`.,;:`）與多出來（沒有配對的）右括號。

    線性時間：括號只數一次，之後從尾端往前走、邊去邊扣（一長串 `)` 也不會每去一個就重數一次）。
    """
    opens = candidate.count("(")
    closes = candidate.count(")")
    end = len(candidate)
    while end:
        last = candidate[end - 1]
        if last in _TRAILING:
            end -= 1
        elif last == ")" and closes > opens:
            closes -= 1
            end -= 1
        else:
            break
    return candidate[:end]


def _doi(texts: list[str]) -> str | None:
    for text in texts:
        for match in _DOI.finditer(text):
            candidate = _trim(match.group(0))
            if len(candidate) > MAX_READ_DOI_LENGTH:
                continue
            try:
                normalize_doi(candidate)
            except InvalidIdentifierError:
                continue
            return candidate
    return None


def read_head(path: str, max_pages: int) -> dict[str, Any]:
    """讀頁數、標題、DOI。讀不了丟 pypdf 或其他的例外（由 `main` 換成結束碼）。"""
    reader = PdfReader(path, strict=False)
    # 只試空白密碼（很多 PDF 只限制列印）；要密碼的讀不了。
    if reader.is_encrypted and not reader.decrypt(""):
        raise PermissionError("要密碼才能開")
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
    try:
        limit_memory(limit_bytes)
    except MemoryError:
        # 設上限的期間就配置不了：還沒開始讀、不是 PDF 造成的，不和讀的時候被擋下（`EXIT_MEMORY`）
        # 混在一起。
        return EXIT_LIMIT_SETUP_MEMORY
    except Exception:
        # 設不了位址空間的上限（或設的時候出了別的錯）：不讀。
        return EXIT_LIMIT_UNAVAILABLE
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
