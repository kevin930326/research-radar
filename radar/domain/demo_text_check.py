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
- **不比的三種**（會誤擋）：正規化後不到 `MIN_COMPARED_CHARS` 個字；和這一篇自己的標題一樣、或整段
  被標題包含（標題本來就公開）；摘要整段就是這一篇自己的 DOI（`_own_doi_texts` 列的寫法，只有摘要
  套用）。讀到多少、真的比了多少，由 `WithheldTextIndex.coverage` 回報。
- **百分比編碼**：兩邊都各看原樣與還原一次的寫法（`%28` → `(`）。要找的文字原樣那一份有記，才再記
  還原後的那一份，而且它自己也要過上面三條；兩份算同一段文字，`coverage` 不多算。
- **不能空轉**：索引說有摘要的排除論文，每一篇的摘要都要真的讀到；少一篇就算失敗。

找到時，失敗原因寫是哪一篇的哪一種文字（`WithheldKind`）；在分片檔裡找到的，再寫是在哪一篇論文裡
（只在找到時才多走一次）。找不到的情況與可能的誤擋見 ADR-0061「已知限制」。
"""

import json
import uuid
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Final
from urllib.parse import unquote

from radar.domain.ai_outputs import InputKind
from radar.domain.contracts import doi_url
from radar.domain.demo_export import (
    PAPERS_INDEX_FILE,
    DemoPaperShard,
    DemoPapersIndex,
    fold_text,
    json_strings,
    model_for_path,
    paper_id_of,
    paper_label,
)
from radar.domain.fingerprints import demo_text_sha256
from radar.domain.papers import AbstractSource

# 正規化後不到這個字數的文字不比：短句（「No abstract.」這類）會合法地出現在別的地方。
MIN_COMPARED_CHARS: Final = 40

# 要讀的摘要來源（AI 產出也只讀看這兩種摘要或只看標題做的）：兩個公開的來源。成員上傳的 PDF
# （`uploaded_pdf`）不讀——訪客身分不讀成員上傳的內容，它也永遠不是目前的摘要。
WITHHELD_ABSTRACT_SOURCES: Final = (AbstractSource.OPENALEX, AbstractSource.SEMANTIC_SCHOLAR)
# 只讀看標題或摘要做的 AI 產出。列允許的，不列排除的：以後多一種輸入（例如成員給的內容）時預設不讀。
WITHHELD_INPUT_KINDS: Final = (InputKind.TITLE, InputKind.ABSTRACT)


class WithheldKind(StrEnum):
    """不公開的文字是哪一種；值就是失敗原因裡的固定字樣。"""

    ABSTRACT = "摘要"
    AI_TEXT = "AI 產出的文字"


# 找到的一段不公開的文字：哪一篇論文的、哪一種。
type WithheldFinding = tuple[uuid.UUID, WithheldKind]


@dataclass(frozen=True, slots=True)
class WithheldText:
    """一段不公開的文字：哪一篇論文的、那一篇的標題、文字本身、那一篇自己的 DOI（正規化後的寫法，
    可以好幾個；只有摘要會帶）。`repr` 只帶論文 ID（例外與日誌可能印出物件）。"""

    paper_id: uuid.UUID
    title: str = field(repr=False)
    text: str = field(repr=False)
    dois: tuple[str, ...] = field(default=(), repr=False)


@dataclass(frozen=True, slots=True)
class WithheldCoverage:
    """全文比對涵蓋了多少（只有數字）。太短、和標題一樣（或被標題包含）的文字，與整段是自己的 DOI
    的摘要，讀到了但不比。

    - `papers`：讀到摘要的排除論文幾篇；`papers_not_compared`：其中一筆摘要都沒比到的幾篇。
    - `ai_texts`：讀到的 AI 產出的文字幾段（一欄算一段）；`ai_texts_compared`：其中比了幾段。
    """

    papers: int
    papers_not_compared: int
    ai_texts: int
    ai_texts_compared: int


def comparable_text(text: str) -> str:
    """比對用的寫法：`fold_text` 之後，連續的空白與換行收成一個空白、去掉頭尾的空白。"""
    return " ".join(fold_text(text).split())


def _own_doi_texts(dois: Iterable[str]) -> frozenset[str]:
    """這一篇自己的 DOI 的每一種寫法（`comparable_text` 之後）：DOI 本身、`doi:` 加 DOI、
    `http(s)://` 的 `doi.org`／`dx.doi.org` 連結（沒有編碼的，與 `doi_url` 編碼後的）。

    摘要**整段等於**其中一種才不比。這樣是安全的：允許的寫法全部從 DOI 這一邊產生，被跳過的文字
    每一個字都推得出來，而 DOI 是公開的書目資料。別篇的 DOI、前後多了別的字，都不會等於。**不要
    改成「包含」，也不要改成拿摘要去做 `normalize_doi`**：它會丟掉網址裡 `?`、`#` 之後的字，夾帶在
    那裡的文字就不比了。
    """
    texts: set[str] = set()
    for doi in dois:
        texts |= {doi, f"doi:{doi}"}
        for path in (doi, doi_url(doi).removeprefix("https://doi.org/")):
            for host in ("doi.org", "dx.doi.org"):
                texts |= {f"https://{host}/{path}", f"http://{host}/{path}"}
    return frozenset(comparable_text(text) for text in texts)


class WithheldTextIndex:
    """要找的文字的指紋。分批加進來（`add_abstracts`、`add_ai_texts`），原文不留。"""

    def __init__(self) -> None:
        # 開頭 MIN_COMPARED_CHARS 個字 → 整段的長度 → 整段的雜湊 → 哪幾篇論文的哪一種文字。
        self._by_prefix: dict[str, dict[int, dict[bytes, set[WithheldFinding]]]] = {}
        self._abstract_papers: set[uuid.UUID] = set()
        self._compared_papers: set[uuid.UUID] = set()
        self._ai_texts = 0
        self._ai_texts_compared = 0

    def add_abstracts(self, items: Iterable[WithheldText]) -> None:
        """加進摘要，記下讀到哪幾篇的、哪幾篇有比到。"""
        for item in items:
            self._abstract_papers.add(item.paper_id)
            if self._add(item, WithheldKind.ABSTRACT):
                self._compared_papers.add(item.paper_id)

    def add_ai_texts(self, items: Iterable[WithheldText]) -> None:
        """加進 AI 產出的文字，記下讀到幾段、比了幾段。"""
        for item in items:
            self._ai_texts += 1
            if self._add(item, WithheldKind.AI_TEXT):
                self._ai_texts_compared += 1

    def _add(self, item: WithheldText, kind: WithheldKind) -> bool:
        """記下一段文字的指紋；太短、和標題一樣（或整段被標題包含）的，與整段是自己的 DOI 的摘要
        不記。回傳有沒有記。

        有記、而且有百分比編碼的，再記一份還原後的寫法（先還原原文再整理，和 `_comparable_strings`
        同一個順序；只還原一次）。還原後的寫法也要過同樣三條：編碼過的標題、編碼兩次的 DOI，還原後
        就是公開的書目資料。回傳值只看原樣那一份。
        """
        if not self._add_written(item, kind, item.text):
            return False
        decoded = unquote(item.text)
        if decoded != item.text:
            self._add_written(item, kind, decoded)
        return True

    def _add_written(self, item: WithheldText, kind: WithheldKind, written: str) -> bool:
        """記下 `item` 的一種寫法（原樣或還原後的）。回傳有沒有記。"""
        text = comparable_text(written)
        if len(text) < MIN_COMPARED_CHARS or text in comparable_text(item.title):
            return False
        # 列允許的種類，不列排除的：AI 產出的文字就算帶著 DOI 也照比。
        if kind is WithheldKind.ABSTRACT and text in _own_doi_texts(item.dois):
            return False
        by_length = self._by_prefix.setdefault(text[:MIN_COMPARED_CHARS], {})
        by_digest = by_length.setdefault(len(text), {})
        by_digest.setdefault(demo_text_sha256(text), set()).add((item.paper_id, kind))
        return True

    @property
    def abstract_paper_ids(self) -> frozenset[uuid.UUID]:
        """讀到摘要的論文（含不比的）。"""
        return frozenset(self._abstract_papers)

    @property
    def coverage(self) -> WithheldCoverage:
        return WithheldCoverage(
            papers=len(self._abstract_papers),
            papers_not_compared=len(self._abstract_papers - self._compared_papers),
            ai_texts=self._ai_texts,
            ai_texts_compared=self._ai_texts_compared,
        )

    def found_in(self, value: object) -> frozenset[WithheldFinding]:
        """`value`（JSON 解開後的內容）的每一個字串裡，出現了哪幾篇論文的哪一種不公開的文字。"""
        found: set[WithheldFinding] = set()
        for text in _comparable_strings(value):
            for start in range(len(text) - MIN_COMPARED_CHARS + 1):
                by_length = self._by_prefix.get(text[start : start + MIN_COMPARED_CHARS])
                if by_length is None:
                    continue
                for length, by_digest in by_length.items():
                    if start + length <= len(text):
                        piece = text[start : start + length]
                        found |= by_digest.get(demo_text_sha256(piece), set())
        return frozenset(found)


def _decoded(content: bytes) -> object:
    """一個輸出檔 JSON 解開後的內容；不是合法的 JSON 時是原始文字。"""
    raw = content.decode("utf-8", errors="replace")
    try:
        return json.loads(raw)
    except ValueError:
        return raw


def _comparable_strings(value: object) -> Iterable[str]:
    """`value` 裡的每一個字串（鍵與值，跳脫過的寫法在解開 JSON 時已經還原）；有百分比編碼的再多一份
    還原後的寫法（「25%」這種還原後一樣的不重複看）。"""
    for text in json_strings(value):
        yield comparable_text(text)
        decoded = unquote(text)
        if decoded != text:
            yield comparable_text(decoded)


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
        data = _decoded(files[path])
        found = withheld.found_in(data)
        places = _places(path, data, withheld) if found else {}
        problems.extend(
            f"{path}：出現排除清單裡的出版社或期刊的論文 {paper_id} 的不公開文字"
            f"（{kind}{_where(places.get((paper_id, kind), []))}）"
            for paper_id, kind in sorted(found)
        )
    return problems


def _places(
    path: str, data: object, withheld: WithheldTextIndex
) -> dict[WithheldFinding, list[str]]:
    """分片檔裡找到的文字各在哪幾篇論文裡；不是分片檔時是空的（那些檔不是一篇一段）。"""
    places: dict[WithheldFinding, list[str]] = {}
    papers = data.get("papers") if isinstance(data, dict) else None
    if model_for_path(path) is not DemoPaperShard or not isinstance(papers, list):
        return places
    for position, item in enumerate(papers):
        for finding in withheld.found_in(item):
            places.setdefault(finding, []).append(paper_label(paper_id_of(item), position))
    return places


def _where(labels: list[str]) -> str:
    if not labels:
        return ""
    more = f" 等 {len(labels)} 篇" if len(labels) > 1 else " "
    return f"，在{labels[0]}{more}裡找到"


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
