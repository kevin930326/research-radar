"""本機 API 的回應 → 用得到的欄位（Story 15.1、ADR-0084）。

伺服器的回應一律當成外部輸入：用這裡自己的模型驗形狀（`strict`：型別不對就是不對），不拿伺服器的
合約模型來用（它多一個欄位就會整個壞）。多出來的欄位略過（`extra="ignore"`），所以**沒有定義的欄位
讀不進來**：成員自己的 PDF、手填書目、文獻庫狀態、全文連結刻意不定義。

形狀不對丟 `LocalApiError`（`response_invalid`），不帶原始回應：Pydantic 的錯誤訊息會抄輸入值。
"""

import re
import uuid
from typing import Annotated

from pydantic import (
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    StringConstraints,
    ValidationError,
)

from radar.domain.ai_blocks import AiBlockState
from radar.domain.local_api import (
    MAX_SEARCH_RESULTS,
    LocalApiError,
    LocalApiProblem,
    LocalClassification,
    LocalMember,
    LocalPaper,
    LocalPaperRow,
    LocalZhSummary,
)

WIRE = ConfigDict(frozen=True, extra="ignore", strict=True)

_CANONICAL_UUID = re.compile(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}", re.IGNORECASE)


def _canonical_uuid(value: object) -> uuid.UUID:
    """只收標準寫法（36 字、有連字號）；`uuid.UUID` 自己還會收 `urn:uuid:`、大括號等寫法。"""
    if not isinstance(value, str) or _CANONICAL_UUID.fullmatch(value) is None:
        raise ValueError("不是標準寫法的 UUID")
    return uuid.UUID(value)


WireUuid = Annotated[uuid.UUID, BeforeValidator(_canonical_uuid)]
WireText = Annotated[str, StringConstraints(min_length=1)]


def parse_wire[T: BaseModel](model: type[T], data: str | bytes) -> T:
    """一段 JSON → 驗過的模型。

    Raises:
        LocalApiError: `response_invalid`（不是 JSON、不是 UTF-8、少欄位、型別不對）。
    """
    try:
        return model.model_validate_json(data)
    except ValidationError:
        raise LocalApiError(LocalApiProblem.RESPONSE_INVALID) from None


class ProblemBody(BaseModel):
    """錯誤回應（RFC 9457）裡只看 `code`。"""

    model_config = WIRE

    code: str


# --- 假登入 -------------------------------------------------------------------------------------


class _MemberBody(BaseModel):
    model_config = WIRE

    member_id: WireUuid
    display_name: str


class LoginOptionsBody(BaseModel):
    """`GET /api/v1/auth/fake-login`。"""

    model_config = WIRE

    mode: str
    members: tuple[_MemberBody, ...]

    def to_members(self) -> tuple[LocalMember, ...]:
        return tuple(LocalMember(item.member_id, item.display_name) for item in self.members)


# --- 搜尋 ---------------------------------------------------------------------------------------


class _RowBody(BaseModel):
    model_config = WIRE

    id: WireUuid
    title: WireText
    authors: tuple[str, ...]
    author_count: int = Field(ge=0)
    publication_year: int | None
    journal: str | None
    journal_issn_l: str | None
    doi: str | None
    has_abstract: bool
    in_scope: bool


class PaperListBody(BaseModel):
    """`GET /api/v1/papers` 的一頁。"""

    model_config = WIRE

    items: tuple[_RowBody, ...]

    def to_rows(self) -> tuple[LocalPaperRow, ...]:
        """照伺服器的順序，最多 `MAX_SEARCH_RESULTS` 篇。`scope=tracked` 只會回追蹤的期刊裡的
        論文；這裡再看一次 `in_scope`，不是的不交出去。"""
        rows = [
            LocalPaperRow(
                paper_id=item.id,
                title=item.title,
                authors=item.authors,
                author_count=item.author_count,
                publication_year=item.publication_year,
                journal=item.journal,
                journal_issn_l=item.journal_issn_l,
                doi=item.doi,
                has_abstract=item.has_abstract,
            )
            for item in self.items
            if item.in_scope
        ]
        return tuple(rows[:MAX_SEARCH_RESULTS])


# --- 讀一篇 -------------------------------------------------------------------------------------


class _BiblioBody(BaseModel):
    model_config = WIRE

    id: WireUuid
    title: WireText
    authors: tuple[str, ...]
    publication_year: int | None
    journal: str | None
    journal_issn_l: str | None
    volume: str | None
    issue: str | None
    first_page: str | None
    last_page: str | None
    doi: str | None


class _AbstractBody(BaseModel):
    model_config = WIRE

    content: WireText


class _ZhSummaryValueBody(BaseModel):
    model_config = WIRE

    research_question: str | None
    method: str | None
    theory: str | None
    findings: str | None


class _ZhSummaryBlockBody(BaseModel):
    model_config = WIRE

    state: str
    value: _ZhSummaryValueBody | None


class _FieldBody(BaseModel):
    model_config = WIRE

    keys: tuple[str, ...]


class _ClassificationValueBody(BaseModel):
    model_config = WIRE

    # 只有人工修正、沒有 AI 值時，沒修正的那一欄是 null。
    topic: _FieldBody | None
    method: _FieldBody | None


class _ClassificationBlockBody(BaseModel):
    model_config = WIRE

    state: str
    value: _ClassificationValueBody | None


def _ready[T](state: str, value: T | None) -> T | None:
    """AI 區塊的值：只有狀態是 `ready` 才給；其他狀態（還沒做、失敗、之後新增的）都是 None。"""
    if state != AiBlockState.READY.value:
        return None
    if value is None:
        raise LocalApiError(LocalApiProblem.RESPONSE_INVALID)
    return value


class _ScopeBody(BaseModel):
    model_config = WIRE

    in_scope: bool


class _PaperScopeBody(BaseModel):
    """論文頁裡只看在不在追蹤的期刊裡。"""

    model_config = WIRE

    paper: _ScopeBody


class _PaperPageBody(BaseModel):
    """`GET /api/v1/papers/{paper_id}`。"""

    model_config = WIRE

    paper: _BiblioBody
    abstract: _AbstractBody | None
    zh_summary: _ZhSummaryBlockBody
    classification: _ClassificationBlockBody

    def to_paper(self, asked: uuid.UUID) -> LocalPaper:
        """這一篇的內容（在不在追蹤的期刊裡由 `tracked_paper` 先看過）。

        Raises:
            LocalApiError: `response_invalid`（回的不是問的那一篇、`ready` 的區塊沒有值）。
        """
        paper = self.paper
        if paper.id != asked:
            raise LocalApiError(LocalApiProblem.RESPONSE_INVALID)
        summary = _ready(self.zh_summary.state, self.zh_summary.value)
        labels = _ready(self.classification.state, self.classification.value)
        return LocalPaper(
            paper_id=paper.id,
            title=paper.title,
            authors=paper.authors,
            publication_year=paper.publication_year,
            journal=paper.journal,
            journal_issn_l=paper.journal_issn_l,
            volume=paper.volume,
            issue=paper.issue,
            first_page=paper.first_page,
            last_page=paper.last_page,
            doi=paper.doi,
            abstract=None if self.abstract is None else self.abstract.content,
            zh_summary=(
                None
                if summary is None
                else LocalZhSummary(
                    research_question=summary.research_question,
                    method=summary.method,
                    theory=summary.theory,
                    findings=summary.findings,
                )
            ),
            classification=(
                None
                if labels is None
                else LocalClassification(
                    topics=() if labels.topic is None else labels.topic.keys,
                    methods=() if labels.method is None else labels.method.keys,
                )
            ),
        )


def tracked_paper(data: bytes, asked: uuid.UUID) -> LocalPaper:
    """論文頁的回應 → 這一篇的內容。先只看在不在追蹤的期刊裡，在才驗整頁：不在的那一篇就算其他欄位
    是壞的，也和「不存在」回同一個錯誤。

    Raises:
        LocalApiError: `paper_not_found`（不在追蹤的期刊裡）、`response_invalid`（形狀不對、回的不是
            問的那一篇）。
    """
    if not parse_wire(_PaperScopeBody, data).paper.in_scope:
        raise LocalApiError(LocalApiProblem.PAPER_NOT_FOUND)
    return parse_wire(_PaperPageBody, data).to_paper(asked)
