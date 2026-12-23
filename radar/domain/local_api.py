"""本機 API 用戶端的設定、結果型別與例外（Story 15.1、ADR-0084）。

用戶端是 `radar/adapters/local_api/`；入口不能 import adapter（ADR-0001），所以兩邊都要用的型別放
這裡。只有「追蹤的期刊」範圍的論文會放進這些結果；成員自己的 PDF、手填書目、文獻庫狀態、全文連結
沒有欄位可以放。

- 錯誤只有一種例外 `LocalApiError`，用 `problem`（`LocalApiProblem`）分是哪一種；它只帶代碼、HTTP
  狀態碼與「可能已經記了一筆」，不帶網址、標頭、搜尋字、問題與伺服器的原文。
- 結果的 `repr` 不印論文內容、答案、成員的 ID 與名稱（`repr=False`）：不小心寫進日誌也看不到。
"""

import re
import uuid
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from radar.domain.qa import QaRoute

# 搜尋最多交出幾篇（一頁的篇數；FR-51）。
MAX_SEARCH_RESULTS = 20

_FROZEN = ConfigDict(frozen=True, extra="forbid")


class LocalApiProblem(StrEnum):
    """用戶端失敗的種類。給人或 AI 助理看的句子由用它的入口決定，這裡只有代碼。"""

    BASE_URL_INVALID = "base_url_invalid"  # 基底網址不是本機的那兩種寫法，或 localhost 不是本機
    UNREACHABLE = "unreachable"  # 連不上（系統沒開），或還沒回應就斷線
    TIMED_OUT = "timed_out"  # 連上了，太久沒有回應（問題送出之後的逾時是 `qa_incomplete`）
    LOCAL_LOGIN_OFF = "local_login_off"  # 這套系統沒有開本機登入（假登入）
    ORIGIN_REJECTED = "origin_rejected"  # 伺服器不接受這個基底網址當來源（403）
    NO_MEMBERS = "no_members"  # 可以選的成員一位都沒有
    MEMBER_REQUIRED = "member_required"  # 有好幾位成員，要指定是哪一位
    LOGIN_REJECTED = "login_rejected"  # 伺服器不讓這位成員登入（403）
    LOGIN_FAILED = "login_failed"  # 重新登入之後還是 401
    MEMBER_CHANGED = "member_changed"  # 伺服器認出的成員和這裡登入的不同（409）
    PAPER_NOT_FOUND = "paper_not_found"  # 不存在、看不到、不在追蹤的期刊裡、編號格式不對
    TEXT_REJECTED = "text_rejected"  # 搜尋字或問題不收：空的、太長、有存不下的字（422）
    BUSY = "busy"  # 同時在跑的問答到上限（429 request_rejected）
    SEARCH_QUOTA_EXHAUSTED = "search_quota_exhausted"  # 搜尋今天的額度用完（503）
    SEARCH_UNAVAILABLE = "search_unavailable"  # 搜尋暫時連不上（503）
    QA_NOT_CONFIGURED = "qa_not_configured"  # 這套系統沒有設定問答（503）
    # 這一題沒有完成（error 事件、半路斷掉、太久沒資料、太長，或送出之前呼叫的人就不要了）
    QA_INCOMPLETE = "qa_incomplete"
    RESPONSE_INVALID = "response_invalid"  # 回應的形狀不對，看不懂
    SERVER_ERROR = "server_error"  # 其他狀態碼（含轉址）


class LocalApiError(Exception):
    """用戶端的失敗。`str` 只有代碼與狀態碼。

    - `status`：伺服器回的 HTTP 狀態碼；沒收到回應、或原因不在狀態碼時是 None。`paper_not_found`
      一律是 None：分得出「不存在」與「不在追蹤的期刊裡」就等於透露那篇存在。
    - `maybe_recorded`：問答送出之後才失敗，伺服器可能已經存了問答紀錄、扣了題數。
    """

    def __init__(
        self,
        problem: LocalApiProblem,
        *,
        status: int | None = None,
        maybe_recorded: bool = False,
    ) -> None:
        self.problem = problem
        self.status = None if problem is LocalApiProblem.PAPER_NOT_FOUND else status
        self.maybe_recorded = maybe_recorded
        super().__init__(
            problem.value if self.status is None else f"{problem.value}（HTTP {self.status}）"
        )


# 只有這兩種寫法：IPv4 的回送位址與 localhost，一定要有埠。不用 `urlsplit`：它會放過 `127.1`、
# 十六進位、帳號密碼、全形字、去掉換行這類別的寫法。
_LOCAL_BASE_URL = re.compile(r"http://(127\.0\.0\.1|localhost):([1-9][0-9]{0,4})", re.ASCII)
_MAX_PORT = 65535


@dataclass(frozen=True)
class LocalBaseUrl:
    """驗過的基底網址：`host` 只會是 `127.0.0.1` 或 `localhost`。"""

    host: str
    port: int

    @property
    def origin(self) -> str:
        """`http://主機:埠`：請求的 `Origin`，也是給人看的寫法。"""
        return f"http://{self.host}:{self.port}"


def parse_local_base_url(value: str) -> LocalBaseUrl:
    """只收 `http://127.0.0.1:<埠>` 與 `http://localhost:<埠>`（大小寫不拘、結尾可以有一個 `/`）。

    `::1` 不收：伺服器的來源檢查不會接受它。

    Raises:
        LocalApiError: `base_url_invalid`（訊息不帶收到的值：裡面可能有帳號密碼）。
    """
    # 先擋非 ASCII 再轉小寫：有些別的字轉小寫會變成英文字母。
    match = _LOCAL_BASE_URL.fullmatch(value.lower().removesuffix("/")) if value.isascii() else None
    if match is None or int(match[2]) > _MAX_PORT:
        raise LocalApiError(LocalApiProblem.BASE_URL_INVALID)
    return LocalBaseUrl(host=match[1], port=int(match[2]))


class LocalApiRetry(BaseModel):
    """GET 連不上時的重試（只在 adapter 裡，stamina 指數退避）。"""

    model_config = _FROZEN

    attempts: int = Field(ge=1, le=10)
    wait_initial_seconds: float = Field(gt=0, le=10)
    wait_max_seconds: float = Field(gt=0, le=60)
    wait_jitter_seconds: float = Field(ge=0, le=10)

    @model_validator(mode="after")
    def _check_waits(self) -> Self:
        if self.wait_max_seconds < self.wait_initial_seconds:
            raise ValueError("wait_max_seconds 不能小於 wait_initial_seconds")
        return self


class LocalApiConfig(BaseModel):
    """`config/local_api.yaml`。基底網址不在這裡：由呼叫的人明確給（CLI 參數）。"""

    model_config = _FROZEN

    connect_timeout_seconds: float = Field(gt=0, le=60)
    # 登入、搜尋、讀一篇：送出與兩段資料之間最多等幾秒。
    request_timeout_seconds: float = Field(gt=0, le=300)
    # 登入、搜尋、讀一篇的回應最多幾個位元組。
    max_response_bytes: int = Field(ge=1024, le=50_000_000)
    get_retry: LocalApiRetry
    # 問答的串流：兩段資料之間最多等幾秒、整段最多幾個位元組。
    qa_idle_timeout_seconds: float = Field(gt=0, le=600)
    qa_max_response_bytes: int = Field(ge=1024, le=50_000_000)


# --- 結果 ---------------------------------------------------------------------------------------


@dataclass(frozen=True)
class LocalMember:
    """本機登入可以選的一位成員（只給 `radar mcp --list-members` 印在終端機）。"""

    member_id: uuid.UUID = field(repr=False)
    display_name: str = field(repr=False)


@dataclass(frozen=True)
class LocalPaperRow:
    """搜尋結果的一篇。`authors` 只有前幾位（伺服器給 3 位），`author_count` 是全部的人數；
    `journal` 是設定檔的期刊代號。"""

    paper_id: uuid.UUID
    title: str = field(repr=False)
    authors: tuple[str, ...] = field(repr=False)
    author_count: int = field(repr=False)
    publication_year: int | None = field(repr=False)
    journal: str | None = field(repr=False)
    journal_issn_l: str | None = field(repr=False)
    doi: str | None = field(repr=False)
    has_abstract: bool = field(repr=False)


@dataclass(frozen=True)
class LocalZhSummary:
    """已經做好的中文重點（模型寫的字）；某一欄沒有內容是 None。"""

    research_question: str | None = field(repr=False)
    method: str | None = field(repr=False)
    theory: str | None = field(repr=False)
    findings: str | None = field(repr=False)


@dataclass(frozen=True)
class LocalClassification:
    """已經做好的分類：主題與方法的代號（顯示名稱由設定檔對照）；某一欄還沒有值是空的。"""

    topics: tuple[str, ...]
    methods: tuple[str, ...]


@dataclass(frozen=True)
class LocalPaper:
    """一篇追蹤的期刊裡的論文：書目、摘要、中文重點、分類。

    `abstract` 是 None＝沒有摘要；`zh_summary`、`classification` 是 None＝還沒有。
    """

    paper_id: uuid.UUID
    title: str = field(repr=False)
    authors: tuple[str, ...] = field(repr=False)
    publication_year: int | None = field(repr=False)
    journal: str | None = field(repr=False)
    journal_issn_l: str | None = field(repr=False)
    volume: str | None = field(repr=False)
    issue: str | None = field(repr=False)
    first_page: str | None = field(repr=False)
    last_page: str | None = field(repr=False)
    doi: str | None = field(repr=False)
    abstract: str | None = field(repr=False)
    zh_summary: LocalZhSummary | None = field(repr=False)
    classification: LocalClassification | None = field(repr=False)


@dataclass(frozen=True)
class LocalCitation:
    """答案的一個出處：`number` 是重編後的編號，和答案裡的 `[1]` 對得上。"""

    number: int
    paper_id: uuid.UUID


@dataclass(frozen=True)
class LocalQaReply:
    """一題問完（收到 `done`）的結果。

    - `route`：`answer` 一定有答案與至少一個出處；回答沒有依據時已經改成 `not_found`。
    - `answer`：整段答案，出處寫成 `[1]`；只有 `answer` 有，其他一律 None（不交出模型的字）。
    - `citations`：照編號 1、2、3… 排，同一篇只有一個；只有 `answer` 有。
    - `dropped_citations`：伺服器拿掉幾個沒通過驗證的出處；只有 `answer` 有值。
    - `topic_key`：計數題導流的主題代號；只有 `count_redirect` 可能有值。
    - `remaining_questions`：今天還能問幾題；伺服器沒給是 None。
    """

    route: QaRoute
    answer: str | None = field(repr=False)
    citations: tuple[LocalCitation, ...] = field(repr=False)
    dropped_citations: int | None
    topic_key: str | None
    remaining_questions: int | None


@dataclass(frozen=True)
class LocalQaDailyLimit:
    """今天的題數用完，這一題沒有送進去（429 `qa_daily_limit_reached`）：剩 0 題。"""

    remaining_questions: int = 0


type LocalQaResult = LocalQaReply | LocalQaDailyLimit
