"""檢索的 domain 形狀（Story 4.1、FR-26、FR-27、ADR-0005）：範圍、設定值、查詢字串的驗證、結果與
錯誤。SQL 在 `repo/retrieval.py`，流程在 `services/retrieval.py`。

- 範圍（`RetrievalScope`）：`personal`、`lab`、`tracked` 和找論文清單（`PaperListScope`）同名同義；
  `demo` 是示範站有完整內容的論文（view `demo_full_paper`），只給 `PublicViewer`。清單的範圍型別不加
  `demo`（清單 API 不收它），檢索另外一個型別；`retrieval_scope_for` 把清單的範圍換成檢索的。
- 設定（`config/retrieval.yaml` → `RetrievalConfig`）：向量腿的相似度下限、每條腿取幾名、RRF 的
  k、每頁幾篇、問答取幾篇、查詢字串的長度上限；兩條腿的權重（`vector_weight`、`text_weight`）與
  全文檢索腿的比對方式（`text_match`，epic-4c PR B、ADR-0067）。預設（1、1、`all`）等於原本的行為。
  - 權重只收字串（YAML 的浮點數會失真）或 `Decimal`（同一份設定 `model_dump` 再驗回來時），0 到
    `MAX_LEG_WEIGHT`、最多 `LEG_WEIGHT_DECIMALS` 位小數，存成去掉尾端 0 的寫法（`"1.0"` 和 `"1"`
    是同一個值）；兩個都是 0 不收。權重 0＝沒有那條腿（見 `repo/retrieval.search_papers`）。
  - 問答（Story 5.1、ADR-0071）：`qa_candidate_count`（一題檢索幾篇候選，預設 30）、
    `qa_no_abstract_limit`（「可能相關、但沒有摘要」最多幾篇，預設 5）。
  - 中文查詢先翻成英文（epic-4g、ADR-0068）：`query_translate`（開關，預設關）、
    `query_translate_timeout_seconds`（翻譯的總時限，含重試；只收字串或 `Decimal`）、`vector_query`
    （向量腿用原文、英文或兩個都查，`VectorQuery`）。關著時其他兩個值不看。
  - 要不要翻看 `needs_translation`：查詢裡有中日韓文字（漢字、假名、諺文）才翻。日誌的
    `query_has_cjk` 只看漢字（`query_log_facts`，原樣不動）。
- 查詢字串當使用者輸入驗（`clean_search_query`）：不是字串、有控制字元或看不見的格式字元
  （`domain/member_text_characters` 的共用清單）、去掉頭尾空白後是空的、超過長度上限都不收
  （`InvalidSearchQueryError`，訊息只有原因代號，不含查詢內容）。
- 日誌不記查詢內容，只記長度與有沒有中文（`query_log_facts`）。
- 找論文清單 API 的搜尋與找相似論文（`GET /api/v1/papers` 的 `q`、`similar_to`，Story 4.1 PR B、
  ADR-0050 的 2026-11 更新）：下一頁的位置是融合後名次的位移（`RetrievalCursor`，和清單的 keyset
  位置是兩種寫法，互相不收）；一頁的形狀是 `PaperSearchPage`。
"""

import base64
import binascii
import unicodedata
import uuid
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from enum import StrEnum
from typing import Annotated, ClassVar, Final, Self

from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, model_validator

from radar.domain.errors import ErrorCode
from radar.domain.member_text_characters import ZERO_WIDTH_JOINER, is_rejected_character
from radar.domain.paper_list import PaperListScope
from radar.domain.paper_rows import PaperRowFacts
from radar.domain.snapshot import Snapshot, SnapshotStatus

# 查詢字串長度上限的上限（設定檔寫錯成很大的數字時擋下）。
MAX_QUERY_LENGTH_LIMIT: Final = 2000


class RetrievalScope(StrEnum):
    """檢索從哪一群論文找（ADR-0005 第 2 點）。不管哪一種，都先套 viewer 的可見條件、再套範圍。"""

    PERSONAL = "personal"  # 這位成員的個人文獻庫
    LAB = "lab"  # 全實驗室看得到的論文（和清單的 `lab` 同一個條件）
    TRACKED = "tracked"  # 算數的論文（view `counted_paper`）
    DEMO = "demo"  # 示範站有完整內容的論文（view `demo_full_paper`），只給 `PublicViewer`


def retrieval_scope_for(scope: PaperListScope) -> RetrievalScope:
    """找論文清單的範圍 → 同名的檢索範圍（清單沒有 `demo`）。"""
    return RetrievalScope(PaperListScope(scope).value)


# 兩條腿權重的上限與小數位數（設定檔寫錯成很大或很細的數字時擋下）。
MAX_LEG_WEIGHT: Final = Decimal(10)
LEG_WEIGHT_DECIMALS: Final = 3
_LEG_WEIGHT_QUANTUM: Final = Decimal(1).scaleb(-LEG_WEIGHT_DECIMALS)


def _leg_weight(value: object) -> Decimal:
    """一條腿的權重：只收字串或 `Decimal`（不收浮點數、整數、布林），有限、0 到 `MAX_LEG_WEIGHT`、
    最多 `LEG_WEIGHT_DECIMALS` 位小數；回去掉尾端 0 的寫法（`1.50` → `1.5`，`10.0` → `10`）。"""
    if isinstance(value, str):
        try:
            number = Decimal(value.strip())
        except InvalidOperation:
            raise ValueError("不是合法的數字") from None
    elif isinstance(value, Decimal):
        number = value
    else:
        raise ValueError("權重要寫成字串（加引號），不收數字或其他型別")
    if not number.is_finite() or not Decimal(0) <= number <= MAX_LEG_WEIGHT:
        raise ValueError(f"權重要是 0 到 {MAX_LEG_WEIGHT} 之間的有限數字")
    rounded = number.quantize(_LEG_WEIGHT_QUANTUM)
    if rounded != number:
        raise ValueError(f"權重最多 {LEG_WEIGHT_DECIMALS} 位小數")
    if rounded.is_zero():
        return Decimal(0)
    whole = rounded.to_integral_value()
    return whole if whole == rounded else rounded.normalize()


type LegWeight = Annotated[Decimal, BeforeValidator(_leg_weight)]


class TextMatch(StrEnum):
    """全文檢索腿怎麼比對查詢（`config/retrieval.yaml` 的 `text_match`）。"""

    # 每個字都要出現（`websearch_to_tsquery`，看得懂引號與減號）：原本的行為。
    ALL = "all"
    # 任一個詞對到就算（查詢先用 english 設定拆成詞根，各詞之間用 OR），照 `ts_rank_cd` 排。
    ANY = "any"


class VectorQuery(StrEnum):
    """翻譯打開、而且翻譯成功時，向量腿用哪一個查詢向量（`config/retrieval.yaml` 的
    `vector_query`）。翻譯失敗、沒翻（純英文）或關著時一律用原文的向量。"""

    ORIGINAL = "original"  # 原文的向量（原本的行為）
    ENGLISH = "english"  # 英文翻譯的向量
    # 兩個都查：同一條向量腿裡，每篇取兩個距離中比較小的那個再排名（不是多一條腿）
    BOTH = "both"


# 翻譯總時限的上限（秒）：查詢向量自己有 3 秒的總時限，翻譯和它同時跑，不該等得比它久。
MAX_TRANSLATE_TIMEOUT: Final = Decimal(3)
TRANSLATE_TIMEOUT_DECIMALS: Final = 3
_TRANSLATE_TIMEOUT_QUANTUM: Final = Decimal(1).scaleb(-TRANSLATE_TIMEOUT_DECIMALS)


def _translate_timeout(value: object) -> Decimal:
    """翻譯的總時限（秒）：只收字串或 `Decimal`（不收浮點數、整數、布林），有限、大於 0、不超過
    `MAX_TRANSLATE_TIMEOUT`、最多 `TRANSLATE_TIMEOUT_DECIMALS` 位小數。"""
    if isinstance(value, str):
        try:
            number = Decimal(value.strip())
        except InvalidOperation:
            raise ValueError("不是合法的數字") from None
    elif isinstance(value, Decimal):
        number = value
    else:
        raise ValueError("秒數要寫成字串（加引號），不收數字或其他型別")
    if not number.is_finite() or not Decimal(0) < number <= MAX_TRANSLATE_TIMEOUT:
        raise ValueError(f"秒數要大於 0、不超過 {MAX_TRANSLATE_TIMEOUT}")
    if number.quantize(_TRANSLATE_TIMEOUT_QUANTUM) != number:
        raise ValueError(f"秒數最多 {TRANSLATE_TIMEOUT_DECIMALS} 位小數")
    # 去掉尾端 0（`"1.50"` → `1.5`）；上限是 3，不會變成指數寫法。
    return number.normalize()


type TranslateTimeout = Annotated[Decimal, BeforeValidator(_translate_timeout)]


class RetrievalConfig(BaseModel):
    """`config/retrieval.yaml`（數字的意思見那份檔案的註解）。

    Raises:
        pydantic.ValidationError: 欄位不合規則，或 `vector_weight` 與 `text_weight` 都是 0。
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    # 向量腿的相似度下限（餘弦相似度）；初始值在 4.4 量過再調。
    vector_min_similarity: Decimal = Field(ge=0, lt=1, allow_inf_nan=False)
    # 每條腿取幾名（pgvector 的 `hnsw.ef_search` 上限是 1000）。
    leg_limit: int = Field(ge=1, le=1000, strict=True)
    rrf_k: int = Field(ge=1, le=1000, strict=True)
    page_size: int = Field(ge=1, le=100, strict=True)
    qa_paper_count: int = Field(ge=1, le=100, strict=True)
    query_max_length: int = Field(ge=1, le=MAX_QUERY_LENGTH_LIMIT, strict=True)
    # 兩條腿的權重（RRF 每條腿的分數乘上它再相加；0＝沒有那條腿）與全文檢索腿的比對方式
    # （epic-4c PR B、ADR-0067）。預設等於原本的行為；找相似論文只有向量腿，不看這三個值。
    vector_weight: LegWeight = Decimal(1)
    text_weight: LegWeight = Decimal(1)
    text_match: TextMatch = TextMatch.ALL
    # 中文查詢先翻成英文（epic-4g、ADR-0068）：開關（預設關＝原本的行為）、翻譯的總時限（秒，含
    # 重試）、向量腿用哪一個查詢向量。關著時後兩個不看。
    query_translate: bool = Field(default=False, strict=True)
    query_translate_timeout_seconds: TranslateTimeout = Decimal("1.5")
    vector_query: VectorQuery = VectorQuery.ORIGINAL
    # 問答（Story 5.1、ADR-0071）：一題檢索幾篇候選（照名次分成「有摘要、送給模型」與「沒有摘要」
    # 兩堆）、「可能相關、但沒有摘要」的清單最多幾篇。預設 30、5；候選篇數實際用時不超過
    # `max_results`（`services/qa.py` 取兩者比較小的）。
    qa_candidate_count: int = Field(default=30, ge=1, le=200, strict=True)
    qa_no_abstract_limit: int = Field(default=5, ge=0, le=50, strict=True)
    # 每位成員每天最多問幾題（Story 5.3、ADR-0076；台北時間的日期，只有有出處的回答才算一題）。
    # 預設 100（FR-31）；1 到 10000，寫錯就不啟動。
    qa_daily_question_limit: int = Field(default=100, ge=1, le=10_000, strict=True)

    @model_validator(mode="after")
    def _some_leg_counts(self) -> Self:
        if self.vector_weight.is_zero() and self.text_weight.is_zero():
            raise ValueError("vector_weight 與 text_weight 不能都是 0（至少要留一條腿）")
        return self

    @property
    def max_results(self) -> int:
        """融合後最多幾篇（兩條腿都取滿、沒有重疊時）。"""
        return 2 * self.leg_limit

    @property
    def vector_max_distance(self) -> Decimal:
        """相似度下限換成 pgvector 的餘弦距離上限（距離＝1－相似度）。"""
        return 1 - self.vector_min_similarity


# --- 查詢字串 ---------------------------------------------------------------------------------


class SearchQueryProblem(StrEnum):
    """查詢字串為什麼不收。"""

    NOT_TEXT = "query_not_text"  # 不是字串
    EMPTY = "query_empty"  # 空的，或去掉空白後是空的
    TOO_LONG = "query_too_long"  # 超過長度上限
    INVALID_CHARACTER = "query_invalid_character"  # 控制字元、看不見的格式字元、落單的代理字元


class InvalidSearchQueryError(ValueError):
    """查詢字串不收。訊息只有原因代號，不含查詢內容。"""

    def __init__(self, problem: SearchQueryProblem) -> None:
        self.problem = problem
        super().__init__(problem.value)


def clean_search_query(value: object, *, max_length: int) -> str:
    """驗查詢字串，回去掉頭尾空白的字。先看字元再去空白（頭尾的控制字元也不收）。

    Raises:
        InvalidSearchQueryError: 不收的原因（見模組說明）。
    """
    if not isinstance(value, str):
        raise InvalidSearchQueryError(SearchQueryProblem.NOT_TEXT)
    if any(is_rejected_character(char) for char in value):
        raise InvalidSearchQueryError(SearchQueryProblem.INVALID_CHARACTER)
    text = value.strip()
    # 只有空白與零寬連接（U+200D 本身看不見）也算空的。
    if not text.replace(ZERO_WIDTH_JOINER, "").strip():
        raise InvalidSearchQueryError(SearchQueryProblem.EMPTY)
    if len(text) > max_length:
        raise InvalidSearchQueryError(SearchQueryProblem.TOO_LONG)
    return text


def _is_cjk(char: str) -> bool:
    code = ord(char)
    return (
        0x3400 <= code <= 0x4DBF  # CJK 擴充 A
        or 0x4E00 <= code <= 0x9FFF  # CJK 基本
        or 0xF900 <= code <= 0xFAFF  # 相容表意字
        or 0x20000 <= code <= 0x3134F  # 擴充 B～G
    )


# 半形的濁點、半濁點（`ﾞ`、`ﾟ`）：Unicode 把它們歸成修飾字母（Lm），但單獨出現時只是符號，不算文字
# （Codex 複查 N5）。
_HALFWIDTH_SOUND_MARKS: Final = frozenset({0xFF9E, 0xFF9F})


def _is_kana_or_hangul(char: str) -> bool:
    """假名或諺文的「文字」：區段裡的標點與符號（例如 `・`、`゠`、半形的 `｡`、`･`）和組合用的濁點
    不算，只算 Unicode 類別是字母（`L` 開頭，含長音符號 `ー`）的字（Codex 審查 M11）；半形的濁點、
    半濁點也不算（Codex 複查 N5）。"""
    code = ord(char)
    if code in _HALFWIDTH_SOUND_MARKS:
        return False
    in_block = (
        0x3040 <= code <= 0x30FF  # 平假名、片假名
        or 0x31F0 <= code <= 0x31FF  # 片假名擴充
        or 0xFF66 <= code <= 0xFF9F  # 半形片假名
        or 0x1100 <= code <= 0x11FF  # 諺文字母
        or 0x3130 <= code <= 0x318F  # 諺文相容字母
        or 0xAC00 <= code <= 0xD7AF  # 諺文音節
    )
    return in_block and unicodedata.category(char).startswith("L")


def needs_translation(text: str) -> bool:
    """查詢裡有沒有中日韓文字（漢字、假名、諺文）：有才翻成英文（epic-4g、ADR-0068）；純英文、
    數字與符號不翻、不呼叫模型。"""
    return any(_is_cjk(char) or _is_kana_or_hangul(char) for char in text)


def uses_english_vector(config: RetrievalConfig) -> bool:
    """翻譯成功時向量腿要不要英文翻譯的向量：`vector_query` 不是 `original`，而且向量腿有權重
    （權重 0＝沒有向量腿，轉了也用不到；Codex 審查 M8）。"""
    return config.vector_query is not VectorQuery.ORIGINAL and config.vector_weight > 0


def query_log_facts(text: str) -> dict[str, object]:
    """查詢字串可以寫進日誌的事實：長度、有沒有中文字（不寫內容）。"""
    return {"query_length": len(text), "query_has_cjk": any(_is_cjk(char) for char in text)}


# --- 結果 -------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class FusedMatch:
    """融合後的一篇（`repo/retrieval.search_papers` 回的，已照融合後的順序排好）：在向量腿、
    全文檢索腿的名次（1 起；那條腿沒有這篇是 None，兩個不會都是 None）。"""

    paper_id: uuid.UUID
    vector_rank: int | None
    text_rank: int | None

    def __post_init__(self) -> None:
        if self.vector_rank is None and self.text_rank is None:
            raise ValueError("至少要在一條腿裡")
        for rank in (self.vector_rank, self.text_rank):
            if rank is not None and (type(rank) is not int or rank < 1):
                raise ValueError("名次要是 ≥ 1 的整數")


@dataclass(frozen=True, slots=True)
class RetrievalHit:
    """一頁裡的一篇：論文 ID、融合後的名次（1 起，跨頁連續）、兩條腿各自的名次。"""

    paper_id: uuid.UUID
    rank: int
    vector_rank: int | None
    text_rank: int | None


@dataclass(frozen=True, slots=True)
class RetrievalPage:
    """`retrieve` 的結果：這一頁（融合後名次 `offset + 1` 起最多 `k` 篇）與 `total`（算得上結果的
    篇數，最多 `RetrievalConfig.max_results`；和翻得到的篇數一致）。只有 ID 與名次，不含內容。

    `snapshot`：排名時（`this_week` 篩選用）讀到的已發佈快照；還沒有快照、或沒有讀（例如直接組的
    結果）是 None。回應的 `snapshot` 要用這一個，篩選與回應才對得上（PR B 審查 M3）。

    Raises:
        ValueError: 名次不是從 `offset + 1` 連續、篇數超過 `k`，或 `total` 比翻得到的少。
    """

    hits: tuple[RetrievalHit, ...]
    total: int
    offset: int
    k: int
    snapshot: Snapshot | None = None

    def __post_init__(self) -> None:
        if type(self.total) is not int or self.total < 0:
            raise ValueError("total 要是非負整數")
        if len(self.hits) > self.k:
            raise ValueError("篇數超過 k")
        if [hit.rank for hit in self.hits] != list(
            range(self.offset + 1, self.offset + 1 + len(self.hits))
        ):
            raise ValueError("名次要從 offset + 1 連續")
        if self.hits and self.hits[-1].rank > self.total:
            raise ValueError("total 比翻得到的篇數少")


# --- 錯誤 -------------------------------------------------------------------------------------


class SearchQuotaExhaustedError(Exception):
    """Workers AI 今天的額度用完了，查詢沒有轉成向量（沒有送出）。不降級成只用關鍵字。"""

    code: ClassVar[ErrorCode] = ErrorCode.SEARCH_QUOTA_EXHAUSTED

    def __init__(self) -> None:
        super().__init__(self.code.value)


class SearchEmbeddingUnavailableError(Exception):
    """查詢沒能轉成向量（Workers AI 連不上、回了錯、回應不對，或等額度鎖逾時）。不降級成只用關鍵字。
    訊息只有原因代號。"""

    code: ClassVar[ErrorCode] = ErrorCode.SEARCH_EMBEDDING_UNAVAILABLE

    def __init__(self) -> None:
        super().__init__(self.code.value)


class RetrievalAnchorNotFoundError(LookupError):
    """找相似論文的起點不存在、看不到或是被排除的文章（三種走同一條路，不透露論文存在；
    api 回 404）。"""

    def __init__(self) -> None:
        super().__init__("找不到這篇論文")


# --- 找論文清單 API 的搜尋與找相似論文（Story 4.1 PR B）-----------------------------------------

# 位移的上限：`RetrievalConfig.max_results` 最大是 2 × 1000（`leg_limit` 的上限）；超過的一定不是
# 我們產生的。
MAX_RETRIEVAL_OFFSET: Final = 2 * 1000
# 位置字串的長度上限（正常的長度約 12 個字元；太長的直接當格式錯）。
_RETRIEVAL_CURSOR_MAX_LENGTH: Final = 40
_RETRIEVAL_CURSOR_SEPARATOR: Final = ":"


class RetrievalMode(StrEnum):
    """這一頁是哪一種檢索：搜尋（`q`）或找相似論文（`similar_to`）。寫進下一頁的位置，拿搜尋的位置
    去翻找相似論文（或反過來）就不收。"""

    SEARCH = "search"
    SIMILAR = "similar"


@dataclass(frozen=True, slots=True)
class RetrievalCursor:
    """檢索的下一頁從哪裡開始：哪一種檢索、融合後名次的位移（下一頁第一篇是第 `offset + 1` 名）。

    Raises:
        ValueError: `offset` 不是 1 到 `MAX_RETRIEVAL_OFFSET` 的整數（第一頁沒有位置）。
    """

    mode: RetrievalMode
    offset: int

    def __post_init__(self) -> None:
        object.__setattr__(self, "mode", RetrievalMode(self.mode))
        if type(self.offset) is not int or not 1 <= self.offset <= MAX_RETRIEVAL_OFFSET:
            raise ValueError(f"offset 要是 1 到 {MAX_RETRIEVAL_OFFSET} 的整數")


def encode_retrieval_cursor(cursor: RetrievalCursor) -> str:
    """位置 → 不透明的字串（URL 安全的 base64、沒有 `=`；和清單的 keyset 位置用不同的分隔符號）。"""
    plain = f"{cursor.mode.value}{_RETRIEVAL_CURSOR_SEPARATOR}{cursor.offset}"
    return base64.urlsafe_b64encode(plain.encode("ascii")).decode("ascii").rstrip("=")


def decode_retrieval_cursor(value: str, *, mode: RetrievalMode) -> RetrievalCursor:
    """`encode_retrieval_cursor` 的反向；只收它產生的寫法（重新編碼要一模一樣），而且要是 `mode`
    這一種檢索的位置。清單的 keyset 位置（`domain/paper_list.encode_paper_list_cursor`）一定不收。

    Raises:
        ValueError: 不是 `encode_retrieval_cursor` 產生的字串，或是另一種檢索的位置。
    """
    if not isinstance(value, str) or not 0 < len(value) <= _RETRIEVAL_CURSOR_MAX_LENGTH:
        raise ValueError("下一頁的位置格式不對")
    try:
        padded = value + "=" * (-len(value) % 4)
        plain = base64.urlsafe_b64decode(padded.encode("ascii")).decode("ascii")
        mode_text, offset_text = plain.split(_RETRIEVAL_CURSOR_SEPARATOR)
        if not offset_text.isdigit() or not offset_text.isascii():
            raise ValueError("位移不是數字")
        cursor = RetrievalCursor(mode=RetrievalMode(mode_text), offset=int(offset_text))
        same = encode_retrieval_cursor(cursor) == value
    except (UnicodeError, binascii.Error, ValueError) as exc:
        raise ValueError("下一頁的位置格式不對") from exc
    if not same or cursor.mode is not RetrievalMode(mode):
        raise ValueError("下一頁的位置格式不對")
    return cursor


@dataclass(frozen=True, slots=True)
class PaperSearchPage:
    """搜尋或找相似論文的一頁（照融合後的名次）：這一頁的論文列、下一頁的位置（沒有下一頁是 None）、
    `total`（`RetrievalPage.total`，算得上結果的篇數）、目前已發佈的快照（一個都還沒有是 None）。

    論文列和名次是兩個交易讀的（中間有一篇被排除時那一篇讀不到、跳過），所以不檢查篇數對得上
    `total`。

    Raises:
        ValueError: `total` 不是非負整數、快照還沒發佈。
    """

    rows: tuple[PaperRowFacts, ...]
    next_cursor: str | None
    total: int
    snapshot: Snapshot | None

    def __post_init__(self) -> None:
        if type(self.total) is not int or self.total < 0:
            raise ValueError("total 要是非負整數")
        if self.snapshot is not None and (
            self.snapshot.status is not SnapshotStatus.PUBLISHED or self.snapshot.as_of is None
        ):
            raise ValueError("快照要是已發佈的")
