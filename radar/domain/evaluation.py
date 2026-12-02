"""搜尋的評估題組（Story 4.4、FR-26、FR-27、FR-41、ADR-0005）：題目檔的驗證、命中率與 MRR 的算法、
印給 Kevin 看的報告、存進 `eval_run` 的結果。SQL 在 `repo/evaluation.py`，流程在
`services/evaluation.py`，指令在 `radar eval`（`entrypoints/cli/evaluation.py`）。

**題目檔**（CSV、UTF-8；Kevin 自己出的題目，不由 AI 產生；真的題目檔不進 repo）：一列＝一個「查詢＋
一篇正解」，欄位 `set`、`query_id`、`query`、`relevant_doi`、`note`（選填）。同一題有幾篇正解就寫
幾列。`parse_eval_queries_csv` 把整份檔當使用者輸入驗，有任何一個問題就整份不收（列出每個問題的列號
與原因，不印格子的內容），不寫任何東西：

- 編碼：一定要是 UTF-8（開頭的 BOM 可以有，Excel 存的 CSV 會帶）；不是就不收。檔案大小與列數有上限。
- 欄位：第一列是欄位名稱；少了必要的欄位、多了不認得的欄位、同一個欄位寫兩次都不收。
- 空列（每一格都是空白）跳過並計數；欄位數不對的列不收。
- `set` 只能是 `search`（搜尋，FR-26）或 `similar`（找相似論文，FR-27）。
- `query_id`：Kevin 自己取的編號，1～64 個字。
- `query`：`search` 是查詢字串，照搜尋的規則驗（`domain/retrieval.clean_search_query`：控制字元、
  看不見的格式字元不收、去頭尾空白、長度上限和搜尋一樣）；`similar` 是起點論文的 DOI。
- DOI（`relevant_doi`、`similar` 的 `query`）一律用 `identifiers.normalize_doi` 正規化，看不懂就
  不收。
- `note` 最多 500 個字；空的＝沒有。
- **分組標記**（題組分兩半，epic-4c PR A、ADR-0066）：寫在 `note` 裡。`note` 用空白或分號（半形
  `;`、全形 `；`）切成幾段，以 `split=` 開頭的那一段就是分組標記，只能是 `split=tune`（調整用）或
  `split=holdout`（保留用），小寫、完全相同；其餘的字照舊是備註。`note` 沿用原本的匯入規則：控制
  字元（含定位字元、換行）整格不收，所以題目檔裡能當分隔的空白只有一般空白與全形空白；整格去掉頭尾
  空白後存（標記不從備註拿掉）。沒有標記＝沒分組。值不認得（`split=test`、`split=`、`split=Tune`、`Split=tune`）、同一格兩個標記、或看得出
  想寫標記卻寫歪了（`split = tune`、`備註split=tune`：`split` 後面接 `=`／`＝`、卻不是獨立的一段）
  都不收，不會默默當成沒分組。同一題（`set`＋`query_id`）每一列的標記要一樣（都沒標也算一樣），
  不一樣整份不收，問題訊息列出題號與各列的標記（不印 `query`）。
- 同一題（`set`＋`query_id`）每一列的 `query` 要一樣；同一題同一篇正解寫兩列（正規化後相同）不收；
  `similar` 的正解不能是起點自己；每題的正解最多 5 篇（FR-26：標太多會讓命中變得太容易）。每列都有
  一篇正解，所以驗完的題目一定至少 1 篇；匯入時 DOI 對不到論文的正解跳過，跳到一篇都不剩的題目整題
  不匯入（`plan_eval_import`）。
- 控制字元與看不見的格式字元一律先看**原始的格子**（欄位名稱、`set`、`query`、`relevant_doi`、
  `query_id`、`note`），再去空白或正規化：前後帶引號的定位字元不會被默默去掉（審查 M8）。
- 公式開頭的字（`=`、`+`、`-`、`@`）不特別處理：格子只當文字存、比對、印出來，任何地方都不執行、
  不求值。

**命中率與 MRR**（`radar eval search`）：每題跑 `retrieve`（`tracked` 範圍、系統的 viewer），從
同一次的結果拆出三組排名，各自算前 10 名：

- 全文檢索腿（`text`）：只看在全文檢索腿裡的論文，照那條腿的名次排。
- 向量腿（`vector`）：只看在向量腿裡（相似度下限以上）的論文，照那條腿的名次排。
- 融合（`fused`）：`retrieve` 融合後的名次（搜尋真正會給成員看的順序）。

`retrieve` 回的是兩條腿各自前 N 名的聯集（每篇帶著兩條腿的名次），所以「只用一條腿」的前 10 名就是
那條腿名次 1～10 的論文，和那條腿單獨跑一樣，不用另外的查詢。命中＝前 10 名裡至少有一篇正解；命中
名次是第一篇正解的名次；MRR＝每題「1 ÷ 命中名次」（倒數名次，沒命中算 0）的平均。三組分開報，不合成
一個分數；每題每組都印名次、命中（0／1）與倒數名次。
`similar` 題組只有向量腿（找相似論文只用向量），只報 `vector`。「找不到相關的論文」的題數＝那一組
一篇結果都沒有的題數（成員看到的就是「找不到相關的論文」）。

**一次比多組設定**（`--variant`，epic-4c PR A、ADR-0066）：`parse_eval_variants` 把每組
`鍵=值;鍵=值` 照對照表 `EVAL_VARIANT_KEYS`（鍵 → 改哪一份設定的哪個欄位、值怎麼讀）套到
`EmbeddingConfig`／`RetrievalConfig`，再用 `model_validate` 整份重新驗；不收的情況一次列出（第幾組、
哪個鍵）。鍵：`query_instruction`、`vector_weight`、`text_weight`、`text_match`（後三個是
epic-4c PR B、ADR-0067 加的，值照 `RetrievalConfig` 的規則驗）、`query_translate`（`on`／`off`，
中文查詢先翻成英文）、`vector_query`（`original`／`english`／`both`，翻譯成功時向量腿用哪個查詢
向量；後兩個是 epic-4g、ADR-0068 加的）。翻譯的次數、成功與失敗、費用（`TranslationTally`）印在
報告開頭（有任何一組打開翻譯時才印），不印翻譯結果與題目文字。`eval_run_settings_json` 是存進
`eval_run.settings` 的內容（這組實際生效的全部可覆蓋設定）。
`render_search_eval_comparison` 印報告：只有一組、沒有覆蓋、沒有分半時就是 `render_search_eval`
（和以前一模一樣），否則每組一段、兩組以上加並排表。
"""

import csv
import io
import re
import uuid
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal, InvalidOperation
from enum import StrEnum
from fractions import Fraction
from types import MappingProxyType
from typing import Final

from pydantic import ValidationError
from pydantic_core import ErrorDetails

from radar.domain.embeddings import EmbeddingConfig
from radar.domain.fingerprints import named_lock_key
from radar.domain.identifiers import InvalidIdentifierError, normalize_doi
from radar.domain.member_text_characters import is_rejected_character
from radar.domain.retrieval import (
    InvalidSearchQueryError,
    RetrievalConfig,
    RetrievalHit,
    TextMatch,
    VectorQuery,
    clean_search_query,
)

# 題目檔的上限：大小（位元組）、資料列數（不含欄位名稱與空列）。
MAX_FILE_BYTES: Final = 1_000_000
MAX_DATA_ROWS: Final = 5_000
QUERY_ID_MAX_LENGTH: Final = 64
NOTE_MAX_LENGTH: Final = 500
# 每題最多幾篇正解（FR-26：1～5 篇，建議 2～3 篇）。
MAX_RELEVANT_PER_QUERY: Final = 5
# 看前幾名（FR-26：前 10 名命中率）。
TOP_N: Final = 10
# `--min-similarity` 最多給幾個值。
MAX_MIN_SIMILARITIES: Final = 10
# 一次最多印幾個題目檔的問題（其餘只印總數）。
MAX_PROBLEMS_SHOWN: Final = 50
# `eval_run.results` 的格式版本（Epic 8 擴充時加版本，不改舊的意思）。
RESULTS_FORMAT_VERSION: Final = 1
# 規格要至少幾題中文搜尋題（Story 4.4）；不夠時報告印警告，不擋。
MIN_CJK_SEARCH_QUESTIONS: Final = 10
# 匯入題目的交易級 advisory lock 鍵（PR C 審查 H3）：兩個匯入同時跑時排隊，不會留下兩份題目檔
# 混在一起的題組。
EVAL_QUERIES_LOCK_KEY: Final = named_lock_key("eval_queries_import")

REQUIRED_COLUMNS: Final = ("set", "query_id", "query", "relevant_doi")
OPTIONAL_COLUMNS: Final = ("note",)
_UTF8_BOM: Final = b"\xef\xbb\xbf"


class EvalQuerySet(StrEnum):
    """題目屬於哪一組。"""

    SEARCH = "search"  # 搜尋：`query` 是一句查詢（FR-26）
    SIMILAR = "similar"  # 找相似論文：`query` 是起點論文的 DOI（FR-27）


class EvalSplit(StrEnum):
    """題目屬於題組的哪一半（題目檔 `note` 裡的分組標記；沒標是 None＝沒分組）。"""

    TUNE = "tune"  # 調整用：拿來試設定、挑最好的那組
    HOLDOUT = "holdout"  # 保留用：挑好之後才跑一次，確認不是只對調整用的題目好


SPLIT_LABELS: Final[Mapping[EvalSplit, str]] = {
    EvalSplit.TUNE: "調整用（tune）",
    EvalSplit.HOLDOUT: "保留用（holdout）",
}


class EvalRunKind(StrEnum):
    """`eval_run` 評的是什麼（Epic 8 會加 AI 產出的評估）。"""

    SEARCH = "search"  # `radar eval search`：搜尋與找相似論文的命中率


class EvalLeg(StrEnum):
    """從一次 `retrieve` 的結果拆出來的三組排名。"""

    TEXT = "text"  # 只用全文檢索腿
    VECTOR = "vector"  # 只用向量腿
    FUSED = "fused"  # 融合（RRF）


LEG_LABELS: Final[Mapping[EvalLeg, str]] = {
    EvalLeg.TEXT: "只用全文檢索腿",
    EvalLeg.VECTOR: "只用向量腿",
    EvalLeg.FUSED: "融合",
}
SET_LABELS: Final[Mapping[EvalQuerySet, str]] = {
    EvalQuerySet.SEARCH: "搜尋（search）",
    EvalQuerySet.SIMILAR: "找相似論文（similar，只有向量腿）",
}
# 每一組報哪幾組排名。
SET_LEGS: Final[Mapping[EvalQuerySet, tuple[EvalLeg, ...]]] = {
    EvalQuerySet.SEARCH: (EvalLeg.TEXT, EvalLeg.VECTOR, EvalLeg.FUSED),
    EvalQuerySet.SIMILAR: (EvalLeg.VECTOR,),
}


# --- 題目檔 -----------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class EvalRelevant:
    """一篇正解：正規化後的 DOI、備註（沒有是 None）、在題目檔的第幾列（從資料庫讀回來是 None）。"""

    doi: str
    note: str | None
    line: int | None = None


@dataclass(frozen=True, slots=True)
class EvalQuestion:
    """一題：哪一組、Kevin 取的編號、查詢（`search` 是驗過的查詢字串，`similar` 是正規化後的 DOI）、
    正解（1～`MAX_RELEVANT_PER_QUERY` 篇，DOI 不重複）、分組（None＝沒分組）。

    Raises:
        ValueError: 正解是 0 篇或超過上限、DOI 重複，或 `similar` 的正解是起點自己。
    """

    query_set: EvalQuerySet
    query_id: str
    query: str
    relevant: tuple[EvalRelevant, ...]
    split: EvalSplit | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "query_set", EvalQuerySet(self.query_set))
        if self.split is not None:
            object.__setattr__(self, "split", EvalSplit(self.split))
        dois = [item.doi for item in self.relevant]
        if not 1 <= len(dois) <= MAX_RELEVANT_PER_QUERY:
            raise ValueError(f"每題的正解要是 1～{MAX_RELEVANT_PER_QUERY} 篇")
        if len(set(dois)) != len(dois):
            raise ValueError("同一題的正解 DOI 重複")
        if self.query_set is EvalQuerySet.SIMILAR and self.query in dois:
            raise ValueError("找相似論文的正解不能是起點自己")

    @property
    def key(self) -> tuple[EvalQuerySet, str]:
        return (self.query_set, self.query_id)


class EvalQueriesFileError(ValueError):
    """題目檔不收：`problems` 是每個問題（列號與原因，不含格子的內容）。"""

    def __init__(self, problems: Sequence[str]) -> None:
        self.problems = tuple(problems)
        super().__init__(f"題目檔有 {len(self.problems)} 個問題")


@dataclass(frozen=True, slots=True)
class ParsedEvalQueries:
    """驗過的題目檔：題目（照第一次出現的順序）、跳過的空列數。"""

    questions: tuple[EvalQuestion, ...]
    blank_lines: int


def _decode(data: bytes) -> str:
    if data.startswith(_UTF8_BOM):
        data = data[len(_UTF8_BOM) :]
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise EvalQueriesFileError(
            [f"題目檔不是 UTF-8（第 {exc.start + 1:,} 個位元組讀不懂）；請另存成 UTF-8 的 CSV"]
        ) from None


def _has_rejected_character(value: str) -> bool:
    return any(is_rejected_character(char) for char in value)


def _header(row: Sequence[str]) -> tuple[dict[str, int], list[str]]:
    problems: list[str] = []
    positions: dict[str, int] = {}
    known = set(REQUIRED_COLUMNS) | set(OPTIONAL_COLUMNS)
    for index, raw in enumerate(row):
        name = raw.strip()
        if _has_rejected_character(raw):
            # 先看原始的格子再去空白（前後的定位字元也不收，PR C 審查 M8）。
            problems.append(f"第 1 列：第 {index + 1} 欄的欄位名稱有控制字元或看不見的格式字元")
        elif name not in known:
            problems.append(f"第 1 列：第 {index + 1} 欄的欄位名稱不認得（只收 {_column_list()}）")
        elif name in positions:
            problems.append(f"第 1 列：欄位 {name} 寫了兩次")
        else:
            positions[name] = index
    problems += [f"第 1 列：少了欄位 {name}" for name in REQUIRED_COLUMNS if name not in positions]
    return positions, problems


def _column_list() -> str:
    return "、".join([*REQUIRED_COLUMNS, *(f"{name}（選填）" for name in OPTIONAL_COLUMNS)])


# --- 分組標記（寫在 note 裡） -------------------------------------------------------------------

SPLIT_MARKER: Final = "split="
# note 切段：空白、半形分號、全形分號。
_NOTE_SEPARATORS: Final = re.compile(r"[\s;；]+")
# 看得出「想寫分組標記」的地方（不分大小寫、`=` 前可以有空白、全形 `＝` 也算）：數到的個數要和
# 真的切出來的標記段數一樣，不一樣就是寫歪了（例如 `split = tune`、`備註split=tune`）。
_SPLIT_INTENT: Final = re.compile(r"split\s*[=＝]", re.IGNORECASE)


class SplitMarkerProblem(StrEnum):
    """分組標記為什麼不收。"""

    UNKNOWN_VALUE = "split_unknown_value"  # 值不是 tune／holdout（含大小寫不同、空的）
    TWICE = "split_twice"  # 同一格兩個標記
    MALFORMED = "split_malformed"  # 想寫標記但不是獨立的一段（`split = tune`、`備註split=tune`）


SPLIT_PROBLEM_LABELS: Final[Mapping[SplitMarkerProblem, str]] = {
    SplitMarkerProblem.UNKNOWN_VALUE: "值不認得",
    SplitMarkerProblem.TWICE: "同一格寫了兩個",
    SplitMarkerProblem.MALFORMED: "寫法不對（要和其他字用空白或分號隔開、中間不能有空白）",
}


class SplitMarkerError(ValueError):
    """note 裡的分組標記不收。訊息只有原因代號，不含 note 的內容。"""

    def __init__(self, problem: SplitMarkerProblem) -> None:
        self.problem = problem
        super().__init__(problem.value)


def parse_split_marker(note: str) -> EvalSplit | None:
    """從 note 讀出分組標記（規則見模組說明）；沒有標記回 None。

    Raises:
        SplitMarkerError: 值不認得、同一格兩個、或寫歪了。
    """
    markers = [
        token
        for token in _NOTE_SEPARATORS.split(note)
        if token.casefold().startswith(("split=", "split＝"))
    ]
    if len(markers) > 1:
        raise SplitMarkerError(SplitMarkerProblem.TWICE)
    if len(_SPLIT_INTENT.findall(note)) != len(markers):
        raise SplitMarkerError(SplitMarkerProblem.MALFORMED)
    if not markers:
        return None
    (marker,) = markers
    value = marker.removeprefix(SPLIT_MARKER)
    if not marker.startswith(SPLIT_MARKER) or value not in {item.value for item in EvalSplit}:
        raise SplitMarkerError(SplitMarkerProblem.UNKNOWN_VALUE)
    return EvalSplit(value)


@dataclass
class _Draft:
    query_set: EvalQuerySet
    query_id: str
    query: str
    first_line: int
    relevant: list[EvalRelevant] = field(default_factory=list)
    # 每一列的分組標記（列號 → 標記；沒標是 None），同一題要一樣。
    splits: dict[int, EvalSplit | None] = field(default_factory=dict)


def _parse_row(
    line: int, cells: Mapping[str, str], *, query_max_length: int
) -> tuple[EvalQuerySet, str, str, EvalRelevant, EvalSplit | None] | list[str]:
    problems: list[str] = []
    # 欄位先看原始的格子有沒有控制字元，再去空白、正規化（PR C 審查 M8：前後的定位字元不能被
    # strip 或 DOI 的正規化默默吃掉）。`search` 的 query 由 `clean_search_query` 先看原始的字。
    raw_rejected = {
        name: _has_rejected_character(cells[name]) for name in ("set", "query", "relevant_doi")
    }
    set_text = cells["set"].strip()
    query_set: EvalQuerySet | None = None
    if raw_rejected["set"]:
        problems.append(f"第 {line} 列：set 有控制字元或看不見的格式字元")
    else:
        try:
            query_set = EvalQuerySet(set_text)
        except ValueError:
            problems.append(f"第 {line} 列：set 只能是 search 或 similar")

    query_id = cells["query_id"].strip()
    if _has_rejected_character(cells["query_id"]):
        problems.append(f"第 {line} 列：query_id 有控制字元或看不見的格式字元")
    elif not query_id:
        problems.append(f"第 {line} 列：query_id 是空的")
    elif len(query_id) > QUERY_ID_MAX_LENGTH:
        problems.append(f"第 {line} 列：query_id 超過 {QUERY_ID_MAX_LENGTH} 個字")

    query = ""
    if query_set is EvalQuerySet.SEARCH:
        try:
            query = clean_search_query(cells["query"], max_length=query_max_length)
        except InvalidSearchQueryError as exc:
            problems.append(f"第 {line} 列：query 不收（{exc.problem.value}）")
    elif query_set is EvalQuerySet.SIMILAR:
        if raw_rejected["query"]:
            problems.append(f"第 {line} 列：similar 的 query 有控制字元或看不見的格式字元")
        else:
            try:
                query = normalize_doi(cells["query"])
            except InvalidIdentifierError:
                problems.append(f"第 {line} 列：similar 的 query 要是起點論文的 DOI，這個看不懂")

    doi = ""
    if raw_rejected["relevant_doi"]:
        problems.append(f"第 {line} 列：relevant_doi 有控制字元或看不見的格式字元")
    else:
        try:
            doi = normalize_doi(cells["relevant_doi"])
        except InvalidIdentifierError:
            problems.append(f"第 {line} 列：relevant_doi 看不懂（要是 DOI）")

    raw_note = cells.get("note", "")
    note = raw_note.strip()
    split: EvalSplit | None = None
    if _has_rejected_character(raw_note):
        problems.append(f"第 {line} 列：note 有控制字元或看不見的格式字元")
    elif len(note) > NOTE_MAX_LENGTH:
        problems.append(f"第 {line} 列：note 超過 {NOTE_MAX_LENGTH} 個字")
    else:
        try:
            split = parse_split_marker(note)
        except SplitMarkerError as exc:
            problems.append(
                f"第 {line} 列：note 裡的分組標記不收（{SPLIT_PROBLEM_LABELS[exc.problem]}；"
                "只收 split=tune 或 split=holdout）"
            )

    if problems or query_set is None:
        return problems
    return query_set, query_id, query, EvalRelevant(doi=doi, note=note or None, line=line), split


def parse_eval_queries_csv(data: bytes, *, query_max_length: int) -> ParsedEvalQueries:
    """驗整份題目檔（規則見模組說明）。`query_max_length` 是搜尋的查詢長度上限
    （`RetrievalConfig.query_max_length`，和搜尋一樣）。

    Raises:
        EvalQueriesFileError: 有任何一個問題（全部列出）。
    """
    if not isinstance(data, bytes):
        raise TypeError("題目檔要是 bytes")
    if len(data) > MAX_FILE_BYTES:
        raise EvalQueriesFileError([f"題目檔超過 {MAX_FILE_BYTES:,} 位元組"])
    text = _decode(data)
    reader = csv.reader(io.StringIO(text, newline=""), strict=True)
    problems: list[str] = []
    drafts: dict[tuple[EvalQuerySet, str], _Draft] = {}
    seen: dict[tuple[EvalQuerySet, str, str], int] = {}
    blank_lines = 0
    data_rows = 0
    try:
        header = next(reader, None)
        if header is None or not any(cell.strip() for cell in header):
            raise EvalQueriesFileError([f"第 1 列要是欄位名稱：{_column_list()}"])
        positions, header_problems = _header(header)
        if header_problems:
            raise EvalQueriesFileError(header_problems)
        for row in reader:
            line = reader.line_num
            if not any(cell.strip() for cell in row):
                blank_lines += 1
                continue
            data_rows += 1
            if data_rows > MAX_DATA_ROWS:
                problems.append(f"題目檔超過 {MAX_DATA_ROWS:,} 列，後面的沒有看")
                break
            if len(row) != len(header):
                problems.append(f"第 {line} 列：有 {len(row)} 欄，欄位名稱是 {len(header)} 欄")
                continue
            cells = {name: row[index] for name, index in positions.items()}
            parsed = _parse_row(line, cells, query_max_length=query_max_length)
            if isinstance(parsed, list):
                problems += parsed
                continue
            query_set, query_id, query, relevant, split = parsed
            key = (query_set, query_id)
            draft = drafts.get(key)
            if draft is None:
                draft = drafts[key] = _Draft(query_set, query_id, query, first_line=line)
            elif draft.query != query:
                problems.append(
                    f"第 {line} 列：和第 {draft.first_line} 列是同一題（set 與 query_id 相同），"
                    "但 query 不一樣"
                )
                continue
            if (earlier := seen.get((query_set, query_id, relevant.doi))) is not None:
                problems.append(f"第 {line} 列：和第 {earlier} 列重複（同一題、同一篇正解）")
                continue
            seen[(query_set, query_id, relevant.doi)] = line
            if query_set is EvalQuerySet.SIMILAR and relevant.doi == query:
                problems.append(f"第 {line} 列：找相似論文的正解不能是起點自己")
                continue
            draft.relevant.append(relevant)
            draft.splits[line] = split
    except csv.Error:
        problems.append(f"第 {reader.line_num} 列：CSV 格式不對（例如引號沒有成對）")

    for draft in drafts.values():
        if len(draft.relevant) > MAX_RELEVANT_PER_QUERY:
            lines = "、".join(str(item.line) for item in draft.relevant)
            problems.append(
                f"第 {draft.first_line} 列起的那一題有 {len(draft.relevant)} 篇正解"
                f"（第 {lines} 列），最多 {MAX_RELEVANT_PER_QUERY} 篇"
            )
        if len(set(draft.splits.values())) > 1:
            problems.append(_split_mismatch(draft))
    if not problems and not drafts:
        problems.append("題目檔沒有任何題目")
    if problems:
        raise EvalQueriesFileError(problems)
    return ParsedEvalQueries(
        questions=tuple(
            EvalQuestion(
                d.query_set,
                d.query_id,
                d.query,
                tuple(d.relevant),
                split=next(iter(d.splits.values()), None),
            )
            for d in drafts.values()
        ),
        blank_lines=blank_lines,
    )


def _split_mismatch(draft: _Draft) -> str:
    """同一題各列的分組標記不一樣：列出題號（不印 query）與每種標記在哪幾列。query_id 前面已經
    擋過控制字元與看不見的格式字元。"""
    by_split: dict[EvalSplit | None, list[int]] = {}
    for line, split in draft.splits.items():
        by_split.setdefault(split, []).append(line)
    parts = [
        f"{'沒標' if split is None else SPLIT_MARKER + split.value}在第 "
        + "、".join(str(line) for line in lines)
        + " 列"
        for split, lines in by_split.items()
    ]
    return (
        f"第 {draft.first_line} 列起的那一題（{draft.query_set.value} {draft.query_id}）"
        f"各列的分組標記不一樣：{'；'.join(parts)}"
    )


# --- 匯入時與跑題時的跳過 -----------------------------------------------------------------------


class EvalSkipReason(StrEnum):
    """一篇正解或一整題為什麼跳過。"""

    RELEVANT_NOT_FOUND = "relevant_not_found"  # 正解的 DOI 對不到論文（只跳過這一篇）
    ANCHOR_NOT_FOUND = "anchor_not_found"  # 找相似論文的起點 DOI 對不到論文（整題跳過）
    NO_RELEVANT_LEFT = "no_relevant_left"  # 正解都對不到論文（整題跳過）
    ANCHOR_UNAVAILABLE = "anchor_unavailable"  # 跑題時起點看不到或被排除了（整題跳過）
    ANCHOR_NOT_TRACKED = "anchor_not_tracked"  # 跑題時起點不在 tracked 範圍（整題跳過）


SKIP_LABELS: Final[Mapping[EvalSkipReason, str]] = {
    EvalSkipReason.RELEVANT_NOT_FOUND: "正解的 DOI 對不到論文，這一篇跳過",
    EvalSkipReason.ANCHOR_NOT_FOUND: "起點論文的 DOI 對不到論文，整題跳過",
    EvalSkipReason.NO_RELEVANT_LEFT: "正解都對不到論文，整題跳過",
    EvalSkipReason.ANCHOR_UNAVAILABLE: "起點論文被排除或看不到，整題跳過",
    EvalSkipReason.ANCHOR_NOT_TRACKED: "起點論文不在追蹤範圍（tracked），整題跳過",
}


@dataclass(frozen=True, slots=True)
class EvalSkip:
    """跳過的一篇正解或一整題：哪一題、哪個 DOI（整題跳過且不是 DOI 的問題時是 None）、原因、第幾列
    （跑題時是 None）。"""

    query_set: EvalQuerySet
    query_id: str
    doi: str | None
    reason: EvalSkipReason
    line: int | None = None


def plan_eval_import(
    questions: Iterable[EvalQuestion], found_dois: frozenset[str]
) -> tuple[tuple[EvalQuestion, ...], tuple[EvalSkip, ...]]:
    """照「哪些 DOI 對得到論文」（`found_dois`，正規化後）決定要匯入的題目：對不到的正解跳過；
    `similar` 的起點對不到、或正解一篇都不剩的題目整題跳過。回（要匯入的題目, 跳過的）。"""
    kept: list[EvalQuestion] = []
    skips: list[EvalSkip] = []
    for question in questions:
        if question.query_set is EvalQuerySet.SIMILAR and question.query not in found_dois:
            first = question.relevant[0].line
            skips.append(
                EvalSkip(
                    question.query_set,
                    question.query_id,
                    question.query,
                    EvalSkipReason.ANCHOR_NOT_FOUND,
                    first,
                )
            )
            continue
        relevant = []
        for item in question.relevant:
            if item.doi in found_dois:
                relevant.append(item)
            else:
                skips.append(
                    EvalSkip(
                        question.query_set,
                        question.query_id,
                        item.doi,
                        EvalSkipReason.RELEVANT_NOT_FOUND,
                        item.line,
                    )
                )
        if not relevant:
            skips.append(
                EvalSkip(
                    question.query_set,
                    question.query_id,
                    None,
                    EvalSkipReason.NO_RELEVANT_LEFT,
                    question.relevant[0].line,
                )
            )
            continue
        kept.append(
            EvalQuestion(
                question.query_set,
                question.query_id,
                question.query,
                tuple(relevant),
                split=question.split,
            )
        )
    return tuple(kept), tuple(skips)


def eval_doi_targets(questions: Iterable[EvalQuestion]) -> frozenset[str]:
    """這些題目要查的全部 DOI（正解與 `similar` 的起點，正規化後）。"""
    dois: set[str] = set()
    for question in questions:
        dois.update(item.doi for item in question.relevant)
        if question.query_set is EvalQuerySet.SIMILAR:
            dois.add(question.query)
    return frozenset(dois)


# --- 相似度下限 ---------------------------------------------------------------------------------


def parse_min_similarities(values: Sequence[str]) -> tuple[Decimal, ...]:
    """`--min-similarity` 的值：每個要是 0（含）到 1（不含）的十進位數字，最多
    `MAX_MIN_SIMILARITIES` 個；去重後由小到大。

    Raises:
        ValueError: 不是數字、不在範圍內、或給太多個（訊息不含原值以外的東西）。
    """
    if len(values) > MAX_MIN_SIMILARITIES:
        raise ValueError(f"--min-similarity 最多給 {MAX_MIN_SIMILARITIES} 個")
    parsed: set[Decimal] = set()
    for raw in values:
        text = raw.strip()
        try:
            value = Decimal(text)
        except InvalidOperation:
            raise ValueError(f"--min-similarity 要是數字（{text[:20]!r} 看不懂）") from None
        if not value.is_finite() or not Decimal(0) <= value < Decimal(1):
            raise ValueError("--min-similarity 要在 0（含）到 1（不含）之間")
        parsed.add(value.normalize() if value != 0 else Decimal(0))
    return tuple(sorted(parsed))


# --- 一次比多組設定（`--variant`，epic-4c PR A、ADR-0066） --------------------------------------

# `--variant` 最多給幾組。
MAX_EVAL_VARIANTS: Final = 8
# `eval_run.settings` 的格式版本（加鍵不用升版：`values` 本來就列出全部的鍵；改了既有鍵的意思
# 才升）。
SETTINGS_FORMAT_VERSION: Final = 1
# `query_instruction=none`：不帶指示文字。
VARIANT_NONE: Final = "none"
# 報告裡指示文字最多顯示幾個字（存的值不截）。
VARIANT_VALUE_SHOWN: Final = 40


class EvalVariantTarget(StrEnum):
    """一個可覆蓋的鍵改的是哪一份設定。"""

    EMBEDDING = "embedding"  # `config/embeddings.yaml`（`EmbeddingConfig`）
    RETRIEVAL = "retrieval"  # `config/retrieval.yaml`（`RetrievalConfig`）


_TARGET_FILES: Final[Mapping[EvalVariantTarget, str]] = {
    EvalVariantTarget.EMBEDDING: "config/embeddings.yaml",
    EvalVariantTarget.RETRIEVAL: "config/retrieval.yaml",
}


@dataclass(frozen=True, slots=True)
class EvalVariantKey:
    """對照表的一列：這個鍵改哪一份設定的哪個欄位、值的文字怎麼讀（`parse`：不收丟 `ValueError`，
    訊息不含原值；丟 `decimal.InvalidOperation` 也接住，當成「不是合法的數字」）。讀完之後整份設定
    再用 `model_validate` 重新驗一次（長度、範圍等規則只寫在設定的模型裡，這裡不另寫一份）。設定
    模型自己的驗證函式丟的 `ValueError` 訊息會原文印在問題裡，所以那些訊息不能含設定的值。"""

    target: EvalVariantTarget
    field: str
    parse: Callable[[str], object]


def _parse_query_instruction(raw: str) -> str | None:
    if raw == VARIANT_NONE:
        return None
    if raw.casefold() == VARIANT_NONE:
        raise ValueError("不帶指示文字要寫小寫的 none")
    if any(is_rejected_character(char) for char in raw):
        raise ValueError("有控制字元或看不見的格式字元")
    return raw


def _parse_leg_weight(raw: str) -> str:
    # 原字串照樣交給 `RetrievalConfig` 驗（epic-4c PR B、ADR-0067：只收字串、0 到 10、最多 3 位
    # 小數，空的或看不懂的字是「不是合法的數字」，兩個權重都是 0 整份不收）：數字的規則只寫在設定的
    # 模型裡，這裡不另寫一份。
    return raw


def _parse_text_match(raw: str) -> TextMatch:
    # 照 `TextMatch` 的值比（和設定檔一樣只收小寫）；`TextMatch(raw)` 自己的錯誤訊息會帶原值，不用。
    if raw not in {match.value for match in TextMatch}:
        raise ValueError(f"只能是 {' 或 '.join(match.value for match in TextMatch)}（小寫）")
    return TextMatch(raw)


# `query_translate=on|off`：中文查詢先翻成英文（epic-4g、ADR-0068）。
VARIANT_ON: Final = "on"
VARIANT_OFF: Final = "off"


def _parse_on_off(raw: str) -> bool:
    if raw not in {VARIANT_ON, VARIANT_OFF}:
        raise ValueError(f"只能是 {VARIANT_ON} 或 {VARIANT_OFF}（小寫）")
    return raw == VARIANT_ON


def _parse_vector_query(raw: str) -> VectorQuery:
    # 同 `_parse_text_match`：只收小寫的值，不用 `VectorQuery(raw)` 自己的錯誤訊息（會帶原值）。
    if raw not in {mode.value for mode in VectorQuery}:
        raise ValueError(f"只能是 {'、'.join(mode.value for mode in VectorQuery)}（小寫）")
    return VectorQuery(raw)


# 可覆蓋的鍵 → 怎麼讀、改哪一份設定的哪個欄位（純資料；加鍵＝在這裡加一列）。改了會換查詢向量的
# 只有指示文字：評估服務照「實際送出的指示文字」決定要不要多轉一次向量，其他鍵（兩條腿的權重、全文
# 檢索腿的比對方式）一律重用同一個向量。
EVAL_VARIANT_KEYS: Final[Mapping[str, EvalVariantKey]] = MappingProxyType(
    {
        "query_instruction": EvalVariantKey(
            EvalVariantTarget.EMBEDDING, "query_instruction", _parse_query_instruction
        ),
        "vector_weight": EvalVariantKey(
            EvalVariantTarget.RETRIEVAL, "vector_weight", _parse_leg_weight
        ),
        "text_weight": EvalVariantKey(
            EvalVariantTarget.RETRIEVAL, "text_weight", _parse_leg_weight
        ),
        "text_match": EvalVariantKey(EvalVariantTarget.RETRIEVAL, "text_match", _parse_text_match),
        "query_translate": EvalVariantKey(
            EvalVariantTarget.RETRIEVAL, "query_translate", _parse_on_off
        ),
        "vector_query": EvalVariantKey(
            EvalVariantTarget.RETRIEVAL, "vector_query", _parse_vector_query
        ),
    }
)


class EvalVariantError(ValueError):
    """`--variant` 不收：`problems` 是每個問題（第幾組、哪個鍵與原因）。"""

    def __init__(self, problems: Sequence[str]) -> None:
        self.problems = tuple(problems)
        super().__init__(f"--variant 有 {len(self.problems)} 個問題")


@dataclass(frozen=True, slots=True)
class EvalVariant:
    """一組設定：第幾組（1 起）、這組覆蓋了哪些鍵（照給的順序）、套用後的兩份設定（已重新驗過）。"""

    number: int
    overrides: tuple[tuple[str, object], ...]
    embedding: EmbeddingConfig
    retrieval: RetrievalConfig

    def effective(self) -> dict[str, object]:
        """這組實際生效的全部可覆蓋設定（對照表的每個鍵，不只有覆蓋的）：驗證後的原始值（`Decimal`
        照原樣），比較兩組是不是一樣用這個（審查 M5：`0.5` 和 `0.50` 是同一個值）。"""
        return {key: _current(self, spec) for key, spec in EVAL_VARIANT_KEYS.items()}

    def values(self) -> dict[str, object]:
        """`effective()` 轉成存 JSON 用的值（`Decimal` 存字串）；只在寫入時轉。"""
        return {key: _json_value(value) for key, value in self.effective().items()}


def _current(variant: EvalVariant, spec: EvalVariantKey) -> object:
    source = variant.embedding if spec.target is EvalVariantTarget.EMBEDDING else variant.retrieval
    return getattr(source, spec.field)


def _json_value(value: object) -> object:
    """設定值 → 存進 JSON 的值（`Decimal` 存字串，不用浮點數；`TextMatch`、`VectorQuery` 存它的值；
    布林照原樣）。"""
    if isinstance(value, (TextMatch, VectorQuery)):
        return value.value
    return str(value) if isinstance(value, Decimal) else value


def _shown_key(key: str) -> str:
    # 不認得的鍵是使用者打的字：只顯示前 40 個字，`repr` 把控制字元轉成跳脫碼。
    return repr(key[:VARIANT_VALUE_SHOWN])


def _parse_variant_text(number: int, raw: str) -> tuple[list[tuple[str, object]], list[str]]:
    problems: list[str] = []
    overrides: list[tuple[str, object]] = []
    if not raw.strip():
        return overrides, [f"第 {number} 組是空的"]
    seen: set[str] = set()
    for index, part in enumerate(raw.split(";"), start=1):
        if not part.strip():
            problems.append(f"第 {number} 組：第 {index} 段是空的（多了分號？）")
            continue
        raw_key, equals, raw_value = part.partition("=")
        key = raw_key.strip()
        if not equals:
            problems.append(f"第 {number} 組：第 {index} 段不是「鍵=值」")
            continue
        spec = EVAL_VARIANT_KEYS.get(key)
        if spec is None:
            known = "、".join(EVAL_VARIANT_KEYS)
            problems.append(f"第 {number} 組：不認得的鍵 {_shown_key(key)}（只收 {known}）")
            continue
        if key in seen:
            problems.append(f"第 {number} 組：{key} 寫了兩次")
            continue
        seen.add(key)
        # 控制字元與看不見的格式字元先看原始的字，再去頭尾空白、判讀 none（審查 M1：`詞\t`、
        # `none\n` 的定位字元、換行不能被 strip 默默吃掉）。鍵名前後的也一樣不收。
        if any(is_rejected_character(char) for char in raw_key):
            problems.append(f"第 {number} 組：{key} 的鍵名前後有控制字元或看不見的格式字元")
            continue
        if any(is_rejected_character(char) for char in raw_value):
            problems.append(f"第 {number} 組：{key} 不收（有控制字元或看不見的格式字元）")
            continue
        try:
            overrides.append((key, spec.parse(raw_value.strip())))
        except InvalidOperation:
            # `Decimal` 讀不懂的字丟的不是 `ValueError`（審查 A 新問題 6）；訊息可能帶原值，不印。
            problems.append(f"第 {number} 組：{key} 不收（不是合法的數字）")
        except ValueError as exc:
            problems.append(f"第 {number} 組：{key} 不收（{exc}）")
    return overrides, problems


def _rule_reason(error: ErrorDetails) -> str:
    # 設定模型自己的驗證函式丟的 `ValueError`（訊息是我們寫的、不含值）印原文；pydantic 內建的規則
    # 只印錯誤種類（它的訊息可能帶值）。
    if error["type"] == "value_error":
        cause = error.get("ctx", {}).get("error")
        if cause is not None:
            return str(cause)
    return error["type"]


def _check_variant(
    number: int,
    overrides: Sequence[tuple[str, object]],
    *,
    embedding: EmbeddingConfig,
    retrieval: RetrievalConfig,
) -> tuple[EvalVariant | None, list[str], list[str]]:
    """套用一組覆蓋值並整份重新驗。回（套用後的組，不收時是 None；欄位的問題；整份設定的問題）。

    欄位的問題有位置（哪個欄位），訊息指出覆蓋的鍵（沒覆蓋的欄位就寫欄位名）；整份設定的問題沒有
    欄位位置（例如兩個權重都是 0，`RetrievalConfig` 的 model validator 丟的），訊息寫哪一份設定檔
    與設定模型自己的說明（說明裡有牽涉的鍵），不寫成 `retrieval` 這種設定的代號。
    """
    values: dict[EvalVariantTarget, dict[str, object]] = {}
    fields: dict[tuple[EvalVariantTarget, str], str] = {}
    for key, value in overrides:
        spec = EVAL_VARIANT_KEYS[key]
        if spec.target not in values:
            source = embedding if spec.target is EvalVariantTarget.EMBEDDING else retrieval
            values[spec.target] = source.model_dump()
        values[spec.target][spec.field] = value
        fields[(spec.target, spec.field)] = key
    field_problems: list[str] = []
    whole_problems: list[str] = []
    checked: dict[EvalVariantTarget, EmbeddingConfig | RetrievalConfig] = {}
    for target, dumped in values.items():
        model = EmbeddingConfig if target is EvalVariantTarget.EMBEDDING else RetrievalConfig
        try:
            checked[target] = model.model_validate(dumped)
        except ValidationError as exc:
            for error in exc.errors(include_input=False, include_url=False):
                reason = _rule_reason(error)
                if not error["loc"]:
                    whole_problems.append(
                        f"第 {number} 組：套用後 {_TARGET_FILES[target]} 整份不合規則：{reason}"
                    )
                    continue
                loc = str(error["loc"][0])
                key = fields.get((target, loc), loc)
                field_problems.append(
                    f"第 {number} 組：{key} 不收（不符合 {_TARGET_FILES[target]} 的規則：{reason}）"
                )
    if field_problems or whole_problems:
        return None, field_problems, whole_problems
    new_embedding = checked.get(EvalVariantTarget.EMBEDDING, embedding)
    new_retrieval = checked.get(EvalVariantTarget.RETRIEVAL, retrieval)
    assert isinstance(new_embedding, EmbeddingConfig)
    assert isinstance(new_retrieval, RetrievalConfig)
    variant = EvalVariant(number, (), new_embedding, new_retrieval)
    # 覆蓋值記驗證後的值（權重 `1.50` 記成 `Decimal("1.5")`），報告的標題印的就是實際用的值。
    applied = tuple((key, _current(variant, EVAL_VARIANT_KEYS[key])) for key, _value in overrides)
    return EvalVariant(number, applied, new_embedding, new_retrieval), [], []


def apply_eval_variant(
    number: int,
    overrides: Sequence[tuple[str, object]],
    *,
    embedding: EmbeddingConfig,
    retrieval: RetrievalConfig,
) -> EvalVariant:
    """把一組覆蓋值套到兩份設定上，整份用 `model_validate` 重新驗（照 `services/evaluation` 換相似度
    下限的做法，不繞過設定的規則）。沒覆蓋到的那一份原樣沿用。

    Raises:
        EvalVariantError: 套用後的設定不符合規則（訊息有組別、鍵與 pydantic 的錯誤種類或設定模型
            自己的說明，不含值；整份設定的錯誤寫哪一份設定檔，見 `_check_variant`）。
    """
    variant, field_problems, whole_problems = _check_variant(
        number, overrides, embedding=embedding, retrieval=retrieval
    )
    if variant is None:
        raise EvalVariantError([*field_problems, *whole_problems])
    return variant


def parse_eval_variants(
    texts: Sequence[str], *, embedding: EmbeddingConfig, retrieval: RetrievalConfig
) -> tuple[EvalVariant, ...]:
    """`--variant` 的值（每個是一組：`鍵=值;鍵=值`）→ 每組套用後的設定。沒給＝一組、沒有覆蓋
    （和以前一樣）。不收：組數超過 `MAX_EVAL_VARIANTS`、空的組、空的一段、不是「鍵=值」、不認得的
    鍵、同一組同一鍵兩次、值不收、套用後設定不合規則、兩組實際生效的設定完全一樣。全部的問題一次
    列出。

    一組裡有一段寫錯時，其他讀得懂的鍵照樣套用、重新驗，報欄位的問題（審查 M2）；整份設定的問題
    （例如兩個權重都是 0）這時不報：少了寫錯的那一段，整份設定本來就不是使用者要的樣子，報了可能是
    假的錯（審查 A 新問題 5）。改好那一段再跑，真的有問題會照常報。

    Raises:
        EvalVariantError: 有任何一個問題。
    """
    if not texts:
        return (apply_eval_variant(1, (), embedding=embedding, retrieval=retrieval),)
    problems: list[str] = []
    too_many = len(texts) > MAX_EVAL_VARIANTS
    if too_many:
        problems.append(f"--variant 最多給 {MAX_EVAL_VARIANTS} 組（給了 {len(texts)} 組）")
    variants: list[EvalVariant] = []
    for number, raw in enumerate(texts, start=1):
        overrides, found = _parse_variant_text(number, raw)
        problems += found
        if not overrides:
            continue
        variant, field_problems, whole_problems = _check_variant(
            number, overrides, embedding=embedding, retrieval=retrieval
        )
        problems += field_problems
        if not found:
            problems += whole_problems
            if variant is not None:
                variants.append(variant)
    # 兩組一樣：用驗證後的原始值比（審查 M5），不用存 JSON 的字串。組數超過上限時不比（要拿掉哪幾組
    # 還沒定，比了只是多一堆訊息）。
    if not too_many:
        for index, variant in enumerate(variants):
            settings = variant.effective()
            earlier = next(
                (other for other in variants[:index] if other.effective() == settings), None
            )
            if earlier is not None:
                problems.append(f"第 {variant.number} 組和第 {earlier.number} 組實際的設定完全一樣")
    if problems:
        raise EvalVariantError(problems)
    return tuple(variants)


def eval_run_settings_json(variant: EvalVariant, *, variant_count: int) -> dict[str, object]:
    """存進 `eval_run.settings` 的內容：格式版本、第幾組、共幾組、這組覆蓋了哪些鍵、實際生效的全部
    可覆蓋設定（`values`，對照表的每個鍵都有）。"""
    return {
        "format_version": SETTINGS_FORMAT_VERSION,
        "variant": variant.number,
        "variant_count": variant_count,
        "overridden": [key for key, _value in variant.overrides],
        "values": variant.values(),
    }


# --- 命中率與 MRR -----------------------------------------------------------------------------


def leg_rankings(hits: Sequence[RetrievalHit]) -> dict[EvalLeg, tuple[uuid.UUID, ...]]:
    """一次 `retrieve` 的全部結果 → 三組排名的前 `TOP_N` 篇（見模組說明）。`hits` 要是融合後的全部
    結果（`k` 給到 `max_results`），只用一條腿的排名才完整。"""
    fused = sorted(hits, key=lambda hit: hit.rank)
    vector = sorted((hit for hit in hits if hit.vector_rank is not None), key=_vector_rank)
    text = sorted((hit for hit in hits if hit.text_rank is not None), key=_text_rank)
    return {
        EvalLeg.TEXT: tuple(hit.paper_id for hit in text[:TOP_N]),
        EvalLeg.VECTOR: tuple(hit.paper_id for hit in vector[:TOP_N]),
        EvalLeg.FUSED: tuple(hit.paper_id for hit in fused[:TOP_N]),
    }


def _vector_rank(hit: RetrievalHit) -> int:
    assert hit.vector_rank is not None
    return hit.vector_rank


def _text_rank(hit: RetrievalHit) -> int:
    assert hit.text_rank is not None
    return hit.text_rank


def first_hit_rank(ranked: Sequence[uuid.UUID], relevant: Iterable[uuid.UUID]) -> int | None:
    """`ranked`（前 `TOP_N` 篇）裡第一篇正解的名次（1 起）；沒有是 None。"""
    wanted = set(relevant)
    for index, paper_id in enumerate(ranked[:TOP_N]):
        if paper_id in wanted:
            return index + 1
    return None


@dataclass(frozen=True, slots=True)
class EvalLegOutcome:
    """一題在一組排名的結果：命中名次（沒命中是 None）、這一組有沒有任何結果。"""

    rank: int | None
    has_results: bool

    def __post_init__(self) -> None:
        if self.rank is not None and (type(self.rank) is not int or not 1 <= self.rank <= TOP_N):
            raise ValueError(f"命中名次要是 1～{TOP_N}")
        if self.rank is not None and not self.has_results:
            raise ValueError("沒有結果就不會命中")


@dataclass(frozen=True, slots=True)
class EvalQuestionOutcome:
    """一題在一個相似度下限的結果：每組排名各一個。"""

    query_id: str
    legs: Mapping[EvalLeg, EvalLegOutcome]


def question_outcome(
    query_id: str,
    hits: Sequence[RetrievalHit],
    relevant: Iterable[uuid.UUID],
    legs: Sequence[EvalLeg],
) -> EvalQuestionOutcome:
    """一題的結果（`legs` 是這一組要報的排名）。"""
    wanted = frozenset(relevant)
    rankings = leg_rankings(hits)
    return EvalQuestionOutcome(
        query_id=query_id,
        legs={
            leg: EvalLegOutcome(
                rank=first_hit_rank(rankings[leg], wanted), has_results=bool(rankings[leg])
            )
            for leg in legs
        },
    )


@dataclass(frozen=True, slots=True)
class EvalLegSummary:
    """一組排名的整體：題數、命中題數、MRR（精確分數）、沒有任何結果的題數。"""

    questions: int
    hits: int
    mrr: Fraction
    no_results: int

    @property
    def hit_rate(self) -> Fraction:
        return Fraction(self.hits, self.questions) if self.questions else Fraction(0)


def summarize_leg(outcomes: Sequence[EvalQuestionOutcome], leg: EvalLeg) -> EvalLegSummary:
    """`outcomes` 在 `leg` 這組排名的整體數字（沒有題目時都是 0）。"""
    chosen = [outcome.legs[leg] for outcome in outcomes]
    reciprocal = sum(
        (Fraction(1, item.rank) for item in chosen if item.rank is not None), Fraction(0)
    )
    return EvalLegSummary(
        questions=len(chosen),
        hits=sum(1 for item in chosen if item.rank is not None),
        mrr=reciprocal / len(chosen) if chosen else Fraction(0),
        no_results=sum(1 for item in chosen if not item.has_results),
    )


@dataclass(frozen=True, slots=True)
class EvalSetResult:
    """一組題目在一個相似度下限的結果（照題目的順序）。"""

    query_set: EvalQuerySet
    outcomes: tuple[EvalQuestionOutcome, ...]

    @property
    def legs(self) -> tuple[EvalLeg, ...]:
        return SET_LEGS[self.query_set]

    def summary(self, leg: EvalLeg) -> EvalLegSummary:
        return summarize_leg(self.outcomes, leg)


@dataclass(frozen=True, slots=True)
class EvalFloorResult:
    """一個相似度下限的結果：有題目的每一組。"""

    min_similarity: Decimal
    sets: tuple[EvalSetResult, ...]


@dataclass(frozen=True, slots=True)
class EvalUntrackedRelevant:
    """跑題時一篇正解不在 `tracked` 範圍（被排除、不在追蹤範圍或還沒進已發佈的快照）：搜不到它，
    但那一題照樣算進題數與命中率的分母（Kevin 2026-11-28 選甲，ADR-0005「2026-11 實作更新」
    第 8 點）。只有題號與 DOI，不放查詢內容。"""

    query_set: EvalQuerySet
    query_id: str
    doi: str


@dataclass(frozen=True, slots=True)
class SearchEvalReport:
    """`radar eval search` 一次的結果。

    - `snapshot_number`／`snapshot_id`：第一題排名時讀到的已發佈快照（還沒有快照是 None）；跑到一半
      換了快照時 `snapshot_changed` 是 True（這次的數字混了兩個快照，要重跑）。
    - `query_count`：實際跑的題數（兩組加起來，不含整題跳過的）。
    - `cjk_search_questions`：實際跑的 `search` 題裡有中文字的題數（少於
      `MIN_CJK_SEARCH_QUESTIONS` 時報告印警告）。
    - `untracked_relevant`：實際跑的題目裡不在 `tracked` 範圍的正解（報告每篇印一行警告；不影響
      命中率的算法）。
    """

    eval_run_id: uuid.UUID
    model_id: str
    snapshot_id: uuid.UUID | None
    snapshot_number: int | None
    snapshot_changed: bool
    query_count: int
    cjk_search_questions: int
    floors: tuple[EvalFloorResult, ...]
    skips: tuple[EvalSkip, ...]
    started_at: datetime
    finished_at: datetime
    untracked_relevant: tuple[EvalUntrackedRelevant, ...] = ()


def _ratio_text(value: Fraction) -> str:
    """分數 → 4 位小數的字串（存進 JSON 用，不用浮點數）。"""
    return str((Decimal(value.numerator) / Decimal(value.denominator)).quantize(Decimal("0.0001")))


def eval_results_json(report: SearchEvalReport) -> dict[str, object]:
    """存進 `eval_run.results` 的內容：每個下限、每組、每組排名的整體數字與每題的命中名次，以及
    跳過的正解與題目。只有編號、DOI 與數字，不放查詢內容。"""
    return {
        "format_version": RESULTS_FORMAT_VERSION,
        "top_n": TOP_N,
        "snapshot_changed": report.snapshot_changed,
        "floors": [
            {
                "min_similarity": str(floor.min_similarity),
                "sets": {
                    result.query_set.value: {
                        "summary": {
                            leg.value: {
                                "questions": summary.questions,
                                "hits": summary.hits,
                                "hit_rate": _ratio_text(summary.hit_rate),
                                "mrr": _ratio_text(summary.mrr),
                                "no_results": summary.no_results,
                            }
                            for leg in result.legs
                            for summary in (result.summary(leg),)
                        },
                        "questions": [
                            {
                                "query_id": outcome.query_id,
                                "ranks": {leg.value: outcome.legs[leg].rank for leg in result.legs},
                                "has_results": {
                                    leg.value: outcome.legs[leg].has_results for leg in result.legs
                                },
                            }
                            for outcome in result.outcomes
                        ],
                    }
                    for result in floor.sets
                },
            }
            for floor in report.floors
        ],
        "skips": [
            {
                "set": skip.query_set.value,
                "query_id": skip.query_id,
                "doi": skip.doi,
                "reason": skip.reason.value,
            }
            for skip in report.skips
        ],
    }


# --- 印出來 ----------------------------------------------------------------------------------


def _percent(value: Fraction) -> str:
    return f"{float(value) * 100:.1f}%"


def _rank_text(outcome: EvalLegOutcome) -> str:
    """一題一組的結果：名次、命中（0／1）、倒數名次（沒命中是 0；PR C 審查 M2）。"""
    if outcome.rank is not None:
        return f"第 {outcome.rank} 名（命中 1，倒數名次 {1 / outcome.rank:.3f}）"
    return f"{'沒命中' if outcome.has_results else '沒有結果'}（命中 0，倒數名次 0）"


def render_search_eval(report: SearchEvalReport, *, label: Callable[[str], str] = str) -> list[str]:
    """一次評估印給 Kevin 看的報告。`label` 把資料字串（題目編號、DOI）轉成能安全印到終端機的字
    （CLI 傳 `admin_runs.terminal_text`）。"""
    snapshot = (
        "還沒有已發佈的快照"
        if report.snapshot_number is None
        else f"第 {report.snapshot_number} 號"
    )
    lines = [
        f"搜尋評估（eval_run {report.eval_run_id}）",
        f"向量模型：{report.model_id}",
        f"快照：{snapshot}",
        f"相似度下限：{'、'.join(str(floor.min_similarity) for floor in report.floors)}",
        f"題數：{report.query_count}（範圍 tracked；看前 {TOP_N} 名）",
    ]
    if report.snapshot_changed:
        lines.append("注意：跑到一半換了快照，這次的數字混了兩個快照，請重跑")
    if report.cjk_search_questions < MIN_CJK_SEARCH_QUESTIONS:
        lines.append(
            f"注意：中文搜尋題只有 {report.cjk_search_questions} 題（規格要至少"
            f" {MIN_CJK_SEARCH_QUESTIONS} 題），這次的數字只能參考"
        )
    for item in report.untracked_relevant:
        lines.append(
            f"注意：{item.query_set.value} {label(item.query_id)} 的正解 {label(item.doi)}"
            " 不在追蹤範圍（tracked），搜不到；這一題照樣算進題數"
        )
    for floor in report.floors:
        lines += ["", f"== 相似度下限 {floor.min_similarity} =="]
        for result in floor.sets:
            lines.append(f"[{SET_LABELS[result.query_set]}] {len(result.outcomes)} 題")
            for leg in result.legs:
                summary = result.summary(leg)
                lines.append(
                    f"  {LEG_LABELS[leg]}：命中 {summary.hits}/{summary.questions}"
                    f"（{_percent(summary.hit_rate)}），MRR {float(summary.mrr):.3f}，"
                    f"找不到相關的論文 {summary.no_results} 題"
                )
            lines.append("  每題：")
            for outcome in result.outcomes:
                parts = "；".join(
                    f"{LEG_LABELS[leg]} {_rank_text(outcome.legs[leg])}" for leg in result.legs
                )
                lines.append(f"    {label(outcome.query_id)}：{parts}")
    if report.skips:
        lines += ["", "跳過的："]
        lines += [_skip_line(skip, label) for skip in report.skips]
    return lines


@dataclass(frozen=True, slots=True)
class EvalVariantRun:
    """一組設定跑出來的結果（一組一筆 `eval_run`）。"""

    variant: EvalVariant
    report: SearchEvalReport


@dataclass(frozen=True, slots=True)
class TranslationTally:
    """一次評估裡查詢翻譯的統計（epic-4g、ADR-0068）：同一題的翻譯只做一次、各組共用。

    - `questions`：要翻的題數（打開翻譯的組裡、有中日韓文字的 `search` 題，每題一次）。
    - `calls`：真的呼叫了模型幾次（含失敗的）；`succeeded`：成功幾次。
    - `failures`：失敗的原因代碼 → 次數（照代碼排序）。
    - `cost_usd`：帳本記的費用合計（`llm_call` 的實際費用；沒有呼叫是 0）。
    不含翻譯結果與題目文字。

    Raises:
        ValueError: 次數是負的、成功加失敗不等於題數，或費用是負的。
    """

    questions: int
    calls: int
    succeeded: int
    failures: tuple[tuple[str, int], ...]
    cost_usd: Decimal

    def __post_init__(self) -> None:
        if min(self.questions, self.calls, self.succeeded) < 0 or any(
            count < 1 for _code, count in self.failures
        ):
            raise ValueError("次數不能是負的")
        if self.succeeded + sum(count for _code, count in self.failures) != self.questions:
            raise ValueError("成功加失敗要等於要翻的題數")
        if self.cost_usd < 0:
            raise ValueError("費用不能是負的")


def render_translation_tally(tally: TranslationTally) -> list[str]:
    """報告開頭的翻譯統計（一到兩行）：題數、呼叫幾次、成功與失敗（照代碼）、費用。不含翻譯結果。"""
    failed = sum(count for _code, count in tally.failures)
    detail = "、".join(f"{code} {count}" for code, count in tally.failures)
    return [
        f"查詢翻譯：要翻 {tally.questions} 題（同一題各組共用一次翻譯），"
        f"呼叫模型 {tally.calls} 次，成功 {tally.succeeded} 次，失敗 {failed} 次"
        + (f"（{detail}）" if detail else ""),
        f"查詢翻譯的費用（帳本）：{tally.cost_usd} 美元；翻譯失敗的題照原文搜尋",
    ]


@dataclass(frozen=True, slots=True)
class SearchEvalComparison:
    """`radar eval search` 一次的全部結果（可能有多組設定）。

    - `runs`：每組一個（照 `--variant` 的順序）。
    - `split`：這次只跑哪一半（None＝全部題目）；`split_questions` 是資料庫裡這一半有幾題（選中
      的，還沒扣跳過的），`unsplit_questions` 是沒分組、這次沒算的題數（跑全部時兩個都是 0）。
      實際跑了幾題是 `ran_questions`（各組一樣，扣掉跳過的）。
    - `query_embeddings`：這次要轉幾次查詢向量＝`search_questions`（要跑的 `search` 題數）×
      `instructions`（各組不同的指示文字有幾種）。開始跑之前就算好（日誌也記）。
    """

    runs: tuple[EvalVariantRun, ...]
    split: EvalSplit | None
    split_questions: int
    unsplit_questions: int
    search_questions: int
    instructions: int
    # 中文查詢的翻譯（epic-4g、ADR-0068）：有任何一組打開翻譯時才有；None＝報告和以前一樣。
    translation: TranslationTally | None = None

    @property
    def query_embeddings(self) -> int:
        return self.search_questions * self.instructions

    @property
    def ran_questions(self) -> int:
        """實際跑了幾題（扣掉起點或正解對不到而跳過的；各組都一樣）。"""
        return self.runs[0].report.query_count

    @property
    def plain(self) -> bool:
        """只有一組、沒有覆蓋、沒有分半：報告和以前一模一樣。"""
        return len(self.runs) == 1 and not self.runs[0].variant.overrides and self.split is None


def _variant_value_text(value: object, label: Callable[[str], str]) -> str:
    if value is None:
        return VARIANT_NONE
    if isinstance(value, bool):
        return VARIANT_ON if value else VARIANT_OFF
    text = str(value)
    if len(text) > VARIANT_VALUE_SHOWN:
        return f"{label(text[:VARIANT_VALUE_SHOWN])}…（共 {len(text)} 字）"
    return label(text)


def variant_heading(variant: EvalVariant, *, label: Callable[[str], str] = str) -> str:
    """「第 N 組：鍵=值、…」（只列覆蓋的鍵；指示文字很長時截短顯示，存的值不截）。"""
    if not variant.overrides:
        return f"第 {variant.number} 組：沒有覆蓋（用設定檔的值）"
    parts = "、".join(
        f"{key}={_variant_value_text(value, label)}" for key, value in variant.overrides
    )
    return f"第 {variant.number} 組：{parts}"


def render_search_eval_comparison(
    comparison: SearchEvalComparison, *, label: Callable[[str], str] = str
) -> list[str]:
    """`radar eval search` 印給 Kevin 看的報告。只有一組、沒有覆蓋、沒有分半時就是
    `render_search_eval`（和以前一模一樣）；否則開頭印這次跑哪一半與查詢向量的次數，每組一段
    （「第 N 組：…」接那一組的報告），兩組以上最後印並排表（`label` 同 `render_search_eval`）。"""
    # 有組打開翻譯時，開頭先印翻譯的次數與費用（epic-4g、ADR-0068）；沒有時和以前一模一樣。
    header = (
        [] if comparison.translation is None else render_translation_tally(comparison.translation)
    )
    if comparison.plain:
        return header + render_search_eval(comparison.runs[0].report, label=label)
    lines: list[str] = list(header)
    if comparison.split is not None:
        lines.append(
            f"這次只跑{SPLIT_LABELS[comparison.split]}那一半："
            f"{comparison.split_questions} 題（{SPLIT_MARKER}{comparison.split.value}）"
        )
        # 選中的題有幾題跳過（起點或正解對不到）時，另外寫實際跑了幾題，不讓上一行的題數高報
        # （審查 M3）；都跑了時上一行的題數就是實際跑的。
        skipped = comparison.split_questions - comparison.ran_questions
        if skipped:
            lines.append(
                f"實際跑 {comparison.ran_questions} 題（選中 {comparison.split_questions} 題，"
                f"{skipped} 題跳過，原因見各組報告的「跳過的」）"
            )
        # 沒分組的題數一律印（0 題也印），看得出有沒有題目漏標。
        lines.append(f"有 {comparison.unsplit_questions} 題沒分組，這次沒算")
    lines.append(
        f"查詢向量：{comparison.query_embeddings} 次（search 題 {comparison.search_questions} 題"
        f" × 不同的指示文字 {comparison.instructions} 種）"
    )
    if len(comparison.runs) > 1:
        lines.append(f"比較 {len(comparison.runs)} 組設定")
    for run in comparison.runs:
        lines += ["", variant_heading(run.variant, label=label)]
        lines += render_search_eval(run.report, label=label)
    if len(comparison.runs) > 1:
        lines += ["", *_side_by_side(comparison.runs)]
    return lines


def _side_by_side(runs: Sequence[EvalVariantRun]) -> list[str]:
    """並排表：每個下限 × 每組題目 × 每組排名一行，一行裡各組的命中率與 MRR 並排。"""
    lines = ["== 並排比較（每格：命中率，MRR） =="]
    first = runs[0].report
    for index, floor in enumerate(first.floors):
        lines.append(f"相似度下限 {floor.min_similarity}：")
        for set_index, result in enumerate(floor.sets):
            for leg in result.legs:
                cells = []
                for run in runs:
                    other = run.report.floors[index].sets[set_index]
                    summary = other.summary(leg)
                    cells.append(
                        f"第 {run.variant.number} 組 {summary.hits}/{summary.questions}"
                        f"（{_percent(summary.hit_rate)}），{float(summary.mrr):.3f}"
                    )
                lines.append(f"  {result.query_set.value} {LEG_LABELS[leg]}：{'｜'.join(cells)}")
    return lines


def render_eval_skips(skips: Sequence[EvalSkip], *, label: Callable[[str], str] = str) -> list[str]:
    """跳過的正解與題目，一筆一行（`label` 同 `render_search_eval`）。"""
    return [_skip_line(skip, label) for skip in skips]


def _skip_line(skip: EvalSkip, show: Callable[[str], str]) -> str:
    where = f"第 {skip.line} 列 " if skip.line is not None else ""
    doi = f" {show(skip.doi)}" if skip.doi is not None else ""
    return f"  {where}{skip.query_set.value} {show(skip.query_id)}{doi}：{SKIP_LABELS[skip.reason]}"


@dataclass(frozen=True, slots=True)
class EvalImportResult:
    """匯入的結果：存了幾題、幾篇正解（各組）、拿掉了幾題舊的、跳過的、空列數、各半存了幾題
    （`splits`：只列有標記的；沒有任何標記時是空的）。"""

    imported: Mapping[EvalQuerySet, int]
    relevant: int
    replaced: int
    skips: tuple[EvalSkip, ...]
    blank_lines: int
    splits: Mapping[EvalSplit, int] = field(default_factory=dict)


def render_eval_import(result: EvalImportResult, *, label: Callable[[str], str] = str) -> list[str]:
    """匯入結果印給 Kevin 看的幾行（`label` 同 `render_search_eval`）。"""
    counts = "、".join(
        f"{query_set.value} {result.imported.get(query_set, 0)} 題" for query_set in EvalQuerySet
    )
    lines = [
        f"已匯入評估題目：{counts}，正解共 {result.relevant} 篇"
        f"（整份取代原本的 {result.replaced} 題）"
    ]
    if any(result.splits.values()):
        # 有分組標記時才多一行（沒有標記時輸出和以前一樣）。
        unsplit = sum(result.imported.values()) - sum(result.splits.values())
        halves = "、".join(
            f"{SPLIT_MARKER}{split.value} {result.splits.get(split, 0)} 題" for split in EvalSplit
        )
        lines.append(f"分組：{halves}、沒分組 {unsplit} 題")
    if result.blank_lines:
        lines.append(f"跳過空列 {result.blank_lines} 列")
    if result.skips:
        lines.append(f"跳過的（{len(result.skips)} 筆）：")
        lines += [_skip_line(skip, label) for skip in result.skips]
    return lines
