"""示範站自我檢查的全文比對：排除清單裡的出版社或期刊的論文，它的摘要與 AI 產出的文字不可以出現在
任何輸出檔（Story 13.1、ADR-0007 第 6 項、ADR-0061）。

`check_demo_files` 看的是「這篇論文自己的欄位有沒有帶內容」；這裡防的是另一種錯：內容被放進**別篇**
論文的欄位，或放進沒有論文識別碼的地方。

- **要找的文字**（`WithheldText`）：`services/demo_export.py` 用訪客身分從資料庫讀，只拿來比對，不寫
  進任何檔、日誌或例外。
- **正規化**（兩邊都做，`comparable_text`）：全形半形、大小寫統一（`fold_text`），再把連續的空白與
  換行收成一個空白。
- **比法**：整段完整出現才算。一段文字只記開頭 `MIN_COMPARED_CHARS` 個字、長度與整段的雜湊
  （`WithheldTextIndex`），原文用完就丟；掃輸出檔時每個位置取同樣長的開頭去查，對到了再比同長度的
  雜湊。這樣幾千篇摘要不用留在記憶體，也不用一篇一篇掃過全部的檔。很多段的開頭一樣時（摘要常用
  同一句開場），同一個位置每一種長度只算一次雜湊，不隨段數變慢。
- **不比的兩種**（會誤擋）：正規化後不到 `MIN_COMPARED_CHARS` 個字；和這一篇自己的標題一樣、或整段
  被標題包含（標題本來就公開）。摘要因此沒比到的論文有幾篇，由 `WithheldTextIndex.coverage` 回報。
- **不能空轉**：索引說有摘要的排除論文，每一篇的摘要都要真的讀到；少一篇就算失敗。

找不到的情況（已知限制，ADR-0061）：被截斷、改寫或翻譯過才放進別處的文字。
"""

import contextlib
import json
import uuid
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import Final
from urllib.parse import unquote

from radar.domain.demo_export import (
    PAPERS_INDEX_FILE,
    DemoPapersIndex,
    fold_text,
    json_strings,
    model_for_path,
)
from radar.domain.fingerprints import demo_text_sha256
from radar.domain.papers import AbstractSource

# 正規化後不到這個字數的文字不比：短句（「No abstract.」這類）會合法地出現在別的地方。
MIN_COMPARED_CHARS: Final = 40

# 要讀的摘要來源（AI 產出也只讀看這兩種摘要或只看標題做的）：兩個公開的來源。成員上傳的 PDF
# （`uploaded_pdf`）不讀——訪客身分不讀成員上傳的內容，它也永遠不是目前的摘要。
WITHHELD_ABSTRACT_SOURCES: Final = (AbstractSource.OPENALEX, AbstractSource.SEMANTIC_SCHOLAR)


@dataclass(frozen=True, slots=True)
class WithheldText:
    """一段不公開的文字：哪一篇論文的、那一篇的標題、文字本身。`repr` 不帶標題與文字（例外與日誌
    可能印出物件）。"""

    paper_id: uuid.UUID
    title: str = field(repr=False)
    text: str = field(repr=False)


@dataclass(frozen=True, slots=True)
class WithheldCoverage:
    """全文比對涵蓋了多少（只有篇數）：讀到摘要的排除論文幾篇，其中有摘要因為太短、因為和標題一樣
    （或被標題包含）而沒比的各幾篇。"""

    papers: int
    skipped_short: int
    skipped_title: int


def comparable_text(text: str) -> str:
    """比對用的寫法：`fold_text` 之後，連續的空白與換行收成一個空白、去掉頭尾的空白。"""
    return " ".join(fold_text(text).split())


class WithheldTextIndex:
    """要找的文字的指紋。分批加進來（`add_abstracts`、`add_ai_texts`），原文不留。"""

    def __init__(self) -> None:
        # 開頭 MIN_COMPARED_CHARS 個字 → 整段的長度 → 整段的雜湊 → 哪幾篇論文的。
        self._by_prefix: dict[str, dict[int, dict[bytes, set[uuid.UUID]]]] = {}
        self._abstract_papers: set[uuid.UUID] = set()
        self._short: set[uuid.UUID] = set()
        self._in_title: set[uuid.UUID] = set()

    def add_abstracts(self, items: Iterable[WithheldText]) -> None:
        """加進摘要：記下讀到哪幾篇的，太短或和標題一樣的不比、記下是哪幾篇。"""
        for item in items:
            self._abstract_papers.add(item.paper_id)
            text = comparable_text(item.text)
            if len(text) < MIN_COMPARED_CHARS:
                self._short.add(item.paper_id)
            elif text in comparable_text(item.title):
                self._in_title.add(item.paper_id)
            else:
                self._add(item.paper_id, text)

    def add_ai_texts(self, items: Iterable[WithheldText]) -> None:
        """加進 AI 產出的文字：不比的條件和摘要一樣，不另外計篇數（很多欄位本來就短）。"""
        for item in items:
            text = comparable_text(item.text)
            if len(text) >= MIN_COMPARED_CHARS and text not in comparable_text(item.title):
                self._add(item.paper_id, text)

    def _add(self, paper_id: uuid.UUID, text: str) -> None:
        by_length = self._by_prefix.setdefault(text[:MIN_COMPARED_CHARS], {})
        by_digest = by_length.setdefault(len(text), {})
        by_digest.setdefault(demo_text_sha256(text), set()).add(paper_id)

    @property
    def abstract_paper_ids(self) -> frozenset[uuid.UUID]:
        """讀到摘要的論文（含不比的）。"""
        return frozenset(self._abstract_papers)

    @property
    def coverage(self) -> WithheldCoverage:
        return WithheldCoverage(
            papers=len(self._abstract_papers),
            skipped_short=len(self._short),
            skipped_title=len(self._in_title),
        )

    def papers_in(self, content: bytes) -> frozenset[uuid.UUID]:
        """`content`（一個輸出檔）裡出現了哪幾篇論文的不公開文字。"""
        found: set[uuid.UUID] = set()
        for text in _comparable_strings(content):
            for start in range(len(text) - MIN_COMPARED_CHARS + 1):
                by_length = self._by_prefix.get(text[start : start + MIN_COMPARED_CHARS])
                if by_length is None:
                    continue
                for length, by_digest in by_length.items():
                    if start + length <= len(text):
                        piece = text[start : start + length]
                        found |= by_digest.get(demo_text_sha256(piece), set())
        return frozenset(found)


def _comparable_strings(content: bytes) -> Iterable[str]:
    """一個輸出檔 JSON 解開後的每一個字串（鍵與值，跳脫過的寫法已經還原），帶 `%` 的再多一份百分比
    編碼還原後的寫法；不是合法的 JSON 時看原始文字。"""
    raw = content.decode("utf-8", errors="replace")
    strings: Iterable[str] = (raw,)
    with contextlib.suppress(ValueError):
        strings = json_strings(json.loads(raw))
    for text in strings:
        yield comparable_text(text)
        if "%" in text:
            yield comparable_text(unquote(text))


def check_withheld_text(
    files: Mapping[str, bytes],
    withheld: WithheldTextIndex,
    *,
    excluded_paper_ids: Iterable[uuid.UUID],
) -> list[str]:
    """自我檢查第 13 項：`withheld` 的文字不可以出現在任何一個檔；而且 `papers-index.json` 說有摘要
    的排除論文，摘要都真的讀到了。回傳失敗原因（空的＝通過），只有檔名、論文 ID、篇數與固定的
    原因，不印找到的文字。"""
    problems = _unread_problems(files, withheld, frozenset(excluded_paper_ids))
    for path in sorted(files):
        problems.extend(
            f"{path}：出現排除清單裡的出版社或期刊的論文 {paper_id} 的摘要或 AI 產出的文字"
            for paper_id in sorted(withheld.papers_in(files[path]))
        )
    return problems


def _unread_problems(
    files: Mapping[str, bytes], withheld: WithheldTextIndex, excluded: frozenset[uuid.UUID]
) -> list[str]:
    problems: list[str] = []
    paths = [path for path in sorted(files) if model_for_path(path) is DemoPapersIndex]
    if not paths:
        return [f"{PAPERS_INDEX_FILE}：沒有這個檔，無法確認該比對的摘要都讀到了"]
    for path in paths:
        try:
            index = DemoPapersIndex.model_validate_json(files[path])
        except ValueError:
            problems.append(f"{path}：形狀不對，無法確認該比對的摘要都讀到了")
            continue
        expected = {
            paper_id
            for paper_id, has_abstract in zip(index.id, index.has_abstract, strict=True)
            if has_abstract and paper_id in excluded
        }
        unread = expected - withheld.abstract_paper_ids
        if unread:
            problems.append(
                f"{path}：排除清單裡的出版社或期刊有 {len(expected)} 篇有摘要，"
                f"其中 {len(unread)} 篇的摘要沒有讀到，全文比對不完整"
            )
    return problems
