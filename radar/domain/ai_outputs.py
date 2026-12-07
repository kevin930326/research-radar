"""AI 產出與 LLM 閘門的 domain 形狀（AD-7、AD-8、ADR-0009、ADR-0015、Story 2.2）。

- 工作代碼固定在 `LlmTask`；要加新的工作要改架構文件的 AD-8（架構測試守著）。2026-12-02 加了
  `query_translate`（Kevin 2026-12-01 選 K-C 甲；不屬於論文、不寫 AI 結果表）。
- 不屬於任何一篇論文的工作（`PAPERLESS_TASKS`）的 `derivation_run` 可以沒有 `paper_id`（遷移
  0027）：用 `NewPaperlessRun` 建，不走 `RunKey`（沒有對象，不問 `should_run`、不拿 advisory
  lock）。
- 會產生「表頭」的工作對應到哪一張表頭表（`HEADER_TABLES`）。2.2 只建表頭欄位；2.4 加了
  中文重點的四欄內容（`ZhSummaryContent`），2.5 加了分類的標籤（`ClassificationContent`），
  2.6 加了研究模型的內容（`ResearchModelContent`：表頭的論文層級欄位、構面、假設）；
  `merge_judge` 的 `merge_judgment` 在 Epic 10（它的對象表還不存在）。
- 要送給模型的文字一律由 `build_llm_input` 從資料列（`paper.title`、`paper_abstract`）推出，
  來源（`ContentSource`）也由資料列決定；呼叫端只指定論文、工作、`input_kind`，不能自己給文字
  或來源（ADR-0029：不能讓自由輸入決定來源）。
- 每段文字包成 `<document type="title|abstract">…</document>`，文字裡的 `</document` 先跳脫，
  文件內容沒辦法提早「關掉」標籤、假裝成文件外的指令。不屬於論文的查詢翻譯用同一個包法
  （`type="query"`，epic-4g、ADR-0068）。問答的論文多一個這一題的編號屬性
  （`wrap_numbered_document`：`<document type="abstract" number="3">`，Story 5.1、ADR-0071）。
"""

import math
import re
import uuid
from collections.abc import Mapping
from dataclasses import dataclass
from decimal import Decimal
from enum import StrEnum
from pathlib import Path
from types import MappingProxyType
from typing import TYPE_CHECKING, Any, Final, assert_never

from radar.domain.errors import ErrorCode
from radar.domain.llm_schemas import EvidenceType, SupportLevel
from radar.domain.papers import AbstractSource, check_storable_text
from radar.domain.policy import CloudClearanceError, CloudPolicy, ContentSource, clear_for_cloud
from radar.domain.taxonomy import KEY_PATTERN, UNCLASSIFIED, TaxonomyField

if TYPE_CHECKING:
    from radar.domain.pricing import ModelsConfig


class LlmTask(StrEnum):
    """LLM 工作代碼（AD-8）。值會寫進 `derivation_run.task`，寫出去之後不改名。"""

    ZH_SUMMARY = "zh_summary"
    CLASSIFY = "classify"
    EXTRACT_MODEL = "extract_model"
    MERGE_JUDGE = "merge_judge"
    QA_ANSWER = "qa_answer"
    EVAL_JUDGE = "eval_judge"
    # 中文查詢先翻成英文（epic-4g，Kevin 2026-12-01 選 K-C 甲）：不屬於論文、不寫 AI 結果表，
    # 結果只回給呼叫端。
    QUERY_TRANSLATE = "query_translate"


class InputKind(StrEnum):
    """模型看的是什麼（表頭的 `input_kind`）。2.2 只做得出 `title` 與 `abstract`。"""

    TITLE = "title"
    ABSTRACT = "abstract"
    FULLTEXT = "fulltext"


class OutputLang(StrEnum):
    """產出的語言（BCP 47）：`zxx` 是「沒有語言內容」（例如分類的代號）。"""

    ZH_HANT = "zh-Hant"
    EN = "en"
    ZXX = "zxx"


class ResultStatus(StrEnum):
    """表頭的狀態（ADR-0015）。"""

    CANDIDATE = "candidate"
    ACTIVE = "active"
    SUPERSEDED = "superseded"
    REJECTED = "rejected"


class RunStatus(StrEnum):
    """`derivation_run` 的狀態（ADR-0009）：`succeeded` 包含結果被拒收；`failed` 是暫時性失敗。"""

    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"


class CallMode(StrEnum):
    """呼叫方式：互動（有硬性時間上限、由 sweep 收尾）或 Batch（跟著批次的結果走）。"""

    INTERACTIVE = "interactive"
    BATCH = "batch"


# 不屬於任何一篇論文的工作（遷移 0027）：`derivation_run.paper_id` 只有這些工作可以是空的
# （`query_translate` 一定是空的；`qa_answer` 一題查很多篇，Epic 5 可以不帶論文）。和遷移 0027、
# `repo/llm_ledger.py` 的 CHECK 是同一份清單。
PAPERLESS_TASKS: Final[frozenset[LlmTask]] = frozenset({LlmTask.QUERY_TRANSLATE, LlmTask.QA_ANSWER})
# 不屬於論文的 run 記的 `input_kind`：使用者打的查詢字（遷移 0027）。刻意不放進 `InputKind`：
# `InputKind` 是表頭與 API 來歷（`openapi.json`）的型別，不屬於論文的 run 不寫表頭、不出現在 API。
# 資料庫 CHECK：只有沒有 `paper_id` 的列能記 `query`，所以讀回 `DerivationRun` 的列不會是它。
PAPERLESS_INPUT_KIND: Final = "query"


# 會產生表頭的工作 → 表頭表（ADR-0015）。`merge_judge` 的 `merge_judgment` 在 Epic 10。
HEADER_TABLES: Final[Mapping[LlmTask, str]] = MappingProxyType(
    {
        LlmTask.ZH_SUMMARY: "zh_summary",
        LlmTask.CLASSIFY: "classification",
        LlmTask.EXTRACT_MODEL: "research_model",
    }
)


@dataclass(frozen=True, slots=True)
class RunKey:
    """`should_run` 與 advisory lock 用的鍵：（對象, 工作, prompt 版本, 模型, `input_sha256`）。"""

    paper_id: uuid.UUID
    task: LlmTask
    prompt_version: int
    model: str
    input_sha256: str


@dataclass(frozen=True, slots=True)
class NewDerivationRun:
    """要新增的一筆 `derivation_run`（狀態一定是 `running`）。

    `params`：送出的參數（effort、max_tokens、disable_thinking、output_schema 名稱與雜湊），
    寫成 jsonb；`eval_run_id` 有值代表評估（Epic 8 補外鍵）。`abstract_source`：送出時用的摘要來源
    （只看標題時是 None；Story 2.12，`radar runs remove-by-source` 照它找衍生的表頭）。
    """

    key: RunKey
    prompt_sha256: str
    input_kind: InputKind
    params: Mapping[str, object]
    taxonomy_version: str | None
    context_values_version: str | None
    code_version: str
    call_mode: CallMode
    eval_run_id: uuid.UUID | None
    abstract_source: AbstractSource | None = None


@dataclass(frozen=True, slots=True)
class NewPaperlessRun:
    """要新增的一筆不屬於論文的 `derivation_run`（`paper_id` 是空的；狀態一定是 `running`）。

    只給 `PAPERLESS_TASKS` 的工作；論文的工作照舊用 `NewDerivationRun`（`RunKey` 的 `paper_id`
    必填）。沒有對象，所以沒有 `RunKey`：不問 `should_run`、不拿 advisory lock，也不受
    `uq_derivation_run_running` 限制（`paper_id` 是 NULL，部分唯一索引不把兩個 NULL 當成相同）。
    `input_kind` 一律記 `PAPERLESS_INPUT_KIND`（`query`），不由呼叫端給。

    Raises:
        ValueError: 工作不在 `PAPERLESS_TASKS`。
    """

    task: LlmTask
    prompt_version: int
    prompt_sha256: str
    model: str
    input_sha256: str
    params: Mapping[str, object]
    code_version: str
    call_mode: CallMode
    eval_run_id: uuid.UUID | None

    def __post_init__(self) -> None:
        task = LlmTask(self.task)
        if task not in PAPERLESS_TASKS:
            raise ValueError(f"{task.value} 屬於論文，要用 NewDerivationRun 帶 paper_id")


@dataclass(frozen=True, slots=True)
class DerivationRun:
    """讀出來的一筆 `derivation_run`（`ai_results` 核對用的欄位）。"""

    id: uuid.UUID
    key: RunKey
    input_kind: InputKind
    taxonomy_version: str | None
    context_values_version: str | None
    call_mode: CallMode
    eval_run_id: uuid.UUID | None
    status: RunStatus
    failure_reason: str | None
    # 送出時用的摘要來源（只看標題、或遷移 0018 前沒記到的是 None；Story 2.12）。
    abstract_source: AbstractSource | None = None


@dataclass(frozen=True, slots=True)
class SavedLlmOutput:
    """和帳一起存進 `llm_call` 的模型輸出，寫結果失敗後接續用（ADR-0030）。

    剛好一個有值：`text` 是模型回的文字（還沒驗證，要存得進 `text` 欄位）；`reject_reason` 是
    呼叫當下就判定拒收的原因（拒答、截斷、格式不對，或文字本身存不進資料庫）。

    Raises:
        ValueError: 兩個都有值或都沒有，或 `text` 存不進資料庫。
    """

    text: str | None
    reject_reason: ErrorCode | None

    def __post_init__(self) -> None:
        if (self.text is None) == (self.reject_reason is None):
            raise ValueError("text 與 reject_reason 要剛好一個有值")
        if self.text is not None:
            check_storable_text(self.text, "模型輸出")


@dataclass(frozen=True, slots=True)
class NewLlmCall:
    """要新增的一筆 `llm_call`（一次模型呼叫的帳）。

    `output`：存下的模型輸出（接續用）；沒有可存的（例如請求不合法、沒有回應）是 None。
    """

    run_id: uuid.UUID
    input_tokens: int
    output_tokens: int
    cache_creation_input_tokens: int
    cache_read_input_tokens: int
    cost_usd: Decimal
    price_tier: str
    is_batch: bool
    response_id: str | None
    request_id: str | None
    stop_reason: str | None
    raw_response: Mapping[str, Any] | None
    output: SavedLlmOutput | None = None


@dataclass(frozen=True, slots=True)
class ZhSummaryContent:
    """中文重點的四欄內容（`zh_summary` 的內容欄位，Story 2.4、ADR-0032）。

    只由 `domain/validators/zh_summary.normalize_zh_summary` 從驗證過的模型輸出做出來，再經
    `services/ai_results.py` 寫入；摘要沒提到的欄位是 None（「摘要未提及」由畫面的 i18n 出）。
    定義在這裡（不在 validators）：`NewAiResult` 要用它，validators 又要 import 這個模組。

    Raises:
        ValueError: 有值的欄位只有空白，或存不進資料庫（NUL、單獨的代理字元）。
    """

    research_question: str | None
    method: str | None
    theory: str | None
    findings: str | None

    def __post_init__(self) -> None:
        for name, value in self.fields().items():
            if value is None:
                continue
            if not value.strip():
                raise ValueError(f"{name} 有值時不能只有空白")
            check_storable_text(value, name)

    def fields(self) -> dict[str, str | None]:
        """欄位名稱（和資料表欄位同名）→ 值，順序固定。"""
        return {
            "research_question": self.research_question,
            "method": self.method,
            "theory": self.theory,
            "findings": self.findings,
        }


@dataclass(frozen=True, slots=True)
class ClassificationContent:
    """分類的內容（`classification.dropped_label_count` 與 `classification_label`，Story 2.5、
    ADR-0033）。

    只由 `domain/validators/classification.normalize_classification` 從驗證過的模型輸出做出來，
    再經 `services/ai_results.py` 寫入。`topics`、`methods` 是排序過、不重複的 `key`；主題一個都
    不剩時 `topics` 是 `("unclassified",)`，方法不剩就是空的。`dropped_label_count` 是丟掉的清單外
    標籤數。

    Raises:
        ValueError: `topics` 是空的、`key` 寫法不對、沒排序或重複、`unclassified` 和其他主題一起
            出現或出現在 `methods`、`dropped_label_count` 不是 ≥ 0 的整數。
    """

    topics: tuple[str, ...]
    methods: tuple[str, ...]
    dropped_label_count: int

    def __post_init__(self) -> None:
        if not self.topics:
            raise ValueError("topics 至少要有一個（一個都不剩時是 unclassified）")
        for name, keys in (("topics", self.topics), ("methods", self.methods)):
            if not isinstance(keys, tuple) or not all(isinstance(key, str) for key in keys):
                raise ValueError(f"{name} 要是字串的 tuple")
            if any(KEY_PATTERN.fullmatch(key) is None for key in keys):
                raise ValueError(f"{name} 的 key 寫法不對")
            if list(keys) != sorted(set(keys)):
                raise ValueError(f"{name} 要排序過、不重複")
        if UNCLASSIFIED in self.methods:
            raise ValueError(f"{UNCLASSIFIED} 只能出現在 topics")
        if UNCLASSIFIED in self.topics and len(self.topics) > 1:
            raise ValueError(f"{UNCLASSIFIED} 只能單獨出現")
        count = self.dropped_label_count
        if type(count) is not int or count < 0:
            raise ValueError("dropped_label_count 要是 ≥ 0 的整數")

    def labels(self) -> tuple[tuple[TaxonomyField, str], ...]:
        """要寫進 `classification_label` 的（欄位, `key`），主題在前、方法在後。"""
        return tuple((TaxonomyField.TOPIC, key) for key in self.topics) + tuple(
            (TaxonomyField.METHOD, key) for key in self.methods
        )


# 研究模型萃取 schema 的版本（PRD FR-3「定版並記版本號」）：`ResearchModelOutput` 與它的驗證規則
# 改了就加一。記在 `derivation_run.params.extraction_schema_version`（和 prompt 版本一起當版本號）。
EXTRACTION_SCHEMA_VERSION: Final = 1
# 「判定了」的支持與否（FR-3 擷取規則 1：要有寫出結果的原文 `result_quote`）。
DECIDED_SUPPORT: Final = frozenset(
    {SupportLevel.SUPPORTED, SupportLevel.NOT_SUPPORTED, SupportLevel.PARTIALLY_SUPPORTED}
)
_SHA256_HEX: Final = re.compile(r"[0-9a-f]{64}")


def _check_optional_text(name: str, value: object) -> None:
    """有值時要是字串、不能只有空白、存得進資料庫。"""
    if value is None:
        return
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{name} 有值時要是不只有空白的字串")
    check_storable_text(value, name)


# PostgreSQL integer 的上限。
_MAX_INTEGER: Final = 2**31 - 1


def _check_count(name: str, value: object, *, minimum: int) -> None:
    """有值時要是 `minimum`～2^31 - 1 的整數（不收布林；存成 PostgreSQL 的 integer）。"""
    if value is None:
        return
    if type(value) is not int or not minimum <= value <= _MAX_INTEGER:
        raise ValueError(f"{name} 要是 {minimum}～2^31 - 1 的整數")


def _check_decimal(name: str, value: object, *, unit: bool) -> None:
    """有值時要是有限的 `Decimal`；`unit` 時在 0～1 之間。"""
    if value is None:
        return
    if not isinstance(value, Decimal) or not value.is_finite():
        raise ValueError(f"{name} 要是有限的 Decimal")
    if unit and not (Decimal(0) <= value <= Decimal(1)):
        raise ValueError(f"{name} 要在 0～1 之間")


@dataclass(frozen=True, slots=True)
class ConstructMentionContent:
    """一篇論文提到的一個構面（`construct_mention` 的一列，Story 2.6、ADR-0034）。

    `normalized_name` 是 `domain/constructs.normalize_name` 的結果（`construct` 的唯一鍵）；
    `name_en`、`label_zh` 與原文欄位是正規化（NFC、空白縮成一個）後要存的字。測量的數字是
    `Decimal`（模型回的數字最短的十進位寫法：`0.41` 不會變成 `0.40999…`，但 `0.410`
    也是 `0.41`）。

    Raises:
        ValueError: 名稱空白、文字存不進資料庫、題數 < 1、α／CR／AVE 不在 0～1。
    """

    normalized_name: str
    name_en: str
    label_zh: str
    definition: str | None
    scale_source: str | None
    item_location: str | None
    item_count: int | None
    cronbach_alpha: Decimal | None
    composite_reliability: Decimal | None
    ave: Decimal | None

    def __post_init__(self) -> None:
        for name in ("normalized_name", "name_en", "label_zh"):
            value = getattr(self, name)
            if value is None:
                raise ValueError(f"{name} 不能是 None")
            _check_optional_text(name, value)
        for name in ("definition", "scale_source", "item_location"):
            _check_optional_text(name, getattr(self, name))
        _check_count("item_count", self.item_count, minimum=1)
        for name in ("cronbach_alpha", "composite_reliability", "ave"):
            _check_decimal(name, getattr(self, name), unit=True)


@dataclass(frozen=True, slots=True)
class HypothesisContent:
    """一條關係（`hypothesis` 的一列，Story 2.6、ADR-0034）。

    `cause`、`effect` 是構面的 `normalized_name`；`ordinal` 是這篇裡的順序（從 1 開始）；
    `sentence_sha256` 是原句所在的**來源句子**（輸入裡涵蓋原句的完整句子）正規化後的雜湊：同一句
    的完整版與片段算同一句（「不同原句」數得出來，FR-3 擷取規則 3）。支持與否已照 FR-3 擷取規則
    1、2 改過：實證檢定一定不是 `not_determined`，其他證據類型一定是；判定了（`supported`、
    `not_supported`、`partially_supported`）就一定有 `result_quote`（寫出結果的原文），其他一定
    沒有。

    Raises:
        ValueError: 因果相同、原句空白、雜湊格式不對、證據類型與支持與否對不上、判定了卻沒有結果
            原文（或沒判定卻有）、數字超出範圍。
    """

    ordinal: int
    sentence: str
    sentence_sha256: str
    cause: str
    effect: str
    evidence_type: EvidenceType
    support: SupportLevel
    beta: Decimal | None
    p_value: Decimal | None
    sample_size: int | None
    effect_type: str | None
    result_quote: str | None

    def __post_init__(self) -> None:
        _check_count("ordinal", self.ordinal, minimum=1)
        for name in ("sentence", "cause", "effect"):
            value = getattr(self, name)
            if value is None:
                raise ValueError(f"{name} 不能是 None")
            _check_optional_text(name, value)
        if self.cause == self.effect:
            raise ValueError("因和果不能是同一個構面")
        if not isinstance(self.sentence_sha256, str) or not _SHA256_HEX.fullmatch(
            self.sentence_sha256
        ):
            raise ValueError("sentence_sha256 要是 64 位小寫十六進位")
        if not isinstance(self.evidence_type, EvidenceType) or not isinstance(
            self.support, SupportLevel
        ):
            raise ValueError("evidence_type、support 要是列舉")
        empirical = self.evidence_type is EvidenceType.EMPIRICAL_TEST
        if empirical == (self.support is SupportLevel.NOT_DETERMINED):
            raise ValueError("只有實證檢定判定支持與否；其他證據類型一律 not_determined")
        _check_decimal("beta", self.beta, unit=False)
        _check_decimal("p_value", self.p_value, unit=True)
        _check_count("sample_size", self.sample_size, minimum=1)
        _check_optional_text("effect_type", self.effect_type)
        _check_optional_text("result_quote", self.result_quote)
        if (self.support in DECIDED_SUPPORT) != (self.result_quote is not None):
            raise ValueError("判定了支持與否才有 result_quote，判定了就一定要有")


@dataclass(frozen=True, slots=True)
class ResearchModelContent:
    """研究模型的內容（`research_model` 表頭的內容欄位、`construct_mention`、`hypothesis`，
    Story 2.6、ADR-0034）。

    只由 `domain/validators/research_model.validate_research_model` 從驗證過的模型輸出做出來，
    再經 `services/ai_results.py` 寫入；沒提到的欄位是 None。情境欄位是情境值清單的 `key`（清單外、
    或國家與產業輸入沒寫出的已經換成 None 並計數）。四個計數：清單外丟掉的情境值、輸入沒寫出的
    國家與產業、照擷取規則改過的支持與否、不可靠而清成空值的欄位（只寫門檻的 p 值、只有標點的
    原文欄位）。

    Raises:
        ValueError: 計數不是 ≥ 0 的整數、情境 `key` 寫法不對、構面正規化名稱重複、假設指到不在
            清單的構面、`ordinal` 不是 1～n、同一句同一條關係出現兩次、文字或數字不合格。
    """

    is_review_or_meta_analysis: bool
    country: str | None
    industry: str | None
    research_design: str | None
    unit_of_analysis: str | None
    sample_size: int | None
    limitations: str | None
    future_research: str | None
    dropped_context_value_count: int
    unsupported_context_value_count: int
    corrected_support_count: int
    cleared_value_count: int
    constructs: tuple[ConstructMentionContent, ...]
    hypotheses: tuple[HypothesisContent, ...]

    def __post_init__(self) -> None:
        if type(self.is_review_or_meta_analysis) is not bool:
            raise ValueError("is_review_or_meta_analysis 要是布林")
        for name in ("country", "industry", "research_design", "unit_of_analysis"):
            value = getattr(self, name)
            if value is not None and (
                not isinstance(value, str) or KEY_PATTERN.fullmatch(value) is None
            ):
                raise ValueError(f"{name} 要是情境值清單的 key 寫法")
        _check_count("sample_size", self.sample_size, minimum=1)
        _check_optional_text("limitations", self.limitations)
        _check_optional_text("future_research", self.future_research)
        for name in (
            "dropped_context_value_count",
            "unsupported_context_value_count",
            "corrected_support_count",
            "cleared_value_count",
        ):
            value = getattr(self, name)
            if value is None:
                raise ValueError(f"{name} 不能是 None")
            _check_count(name, value, minimum=0)
        if not isinstance(self.constructs, tuple) or not all(
            isinstance(item, ConstructMentionContent) for item in self.constructs
        ):
            raise ValueError("constructs 要是 ConstructMentionContent 的 tuple")
        if not isinstance(self.hypotheses, tuple) or not all(
            isinstance(item, HypothesisContent) for item in self.hypotheses
        ):
            raise ValueError("hypotheses 要是 HypothesisContent 的 tuple")
        names = [item.normalized_name for item in self.constructs]
        if len(set(names)) != len(names):
            raise ValueError("構面的正規化名稱不能重複")
        known = set(names)
        if [item.ordinal for item in self.hypotheses] != list(range(1, len(self.hypotheses) + 1)):
            raise ValueError("假設的 ordinal 要是 1～n")
        relations = [(item.sentence_sha256, item.cause, item.effect) for item in self.hypotheses]
        if len(set(relations)) != len(relations):
            raise ValueError("同一句、同一條關係只能有一列")
        for item in self.hypotheses:
            if item.cause not in known or item.effect not in known:
                raise ValueError("假設的因與果要是這篇的構面")

    def normalized_names(self) -> tuple[str, ...]:
        """這篇提到的構面正規化名稱（照擷取的順序）。"""
        return tuple(item.normalized_name for item in self.constructs)


@dataclass(frozen=True, slots=True)
class NewAiResult:
    """要新增的一列表頭。

    `zh_summary`：中文重點的內容（只有 `zh_summary` 工作、而且不是 `rejected` 時可以有值）。
    `classification`：分類的內容（只有 `classify` 工作、而且不是 `rejected` 時可以有值）。
    `research_model`：研究模型的內容（只有 `extract_model` 工作、而且不是 `rejected` 時可以有值）。

    Raises:
        ValueError: `rejected` 與原因代碼對不上、`rejected` 帶了內容，或帶了兩種以上的內容。
    """

    paper_id: uuid.UUID
    run_id: uuid.UUID
    input_kind: InputKind
    input_sha256: str
    abstract_id: uuid.UUID | None
    lang: OutputLang
    status: ResultStatus
    reject_reason: ErrorCode | None
    zh_summary: ZhSummaryContent | None = None
    classification: ClassificationContent | None = None
    research_model: ResearchModelContent | None = None

    def __post_init__(self) -> None:
        if (self.status is ResultStatus.REJECTED) != (self.reject_reason is not None):
            raise ValueError("只有 rejected 帶原因代碼，而且 rejected 一定要帶")
        contents = [
            content
            for content in (self.zh_summary, self.classification, self.research_model)
            if content is not None
        ]
        if self.status is ResultStatus.REJECTED and contents:
            raise ValueError("rejected 不寫內容")
        if len(contents) > 1:
            raise ValueError("一列表頭只帶一種內容")


@dataclass(frozen=True, slots=True)
class CurrentAbstract:
    """論文目前的摘要（`paper_abstract` 裡 `is_current` 的那一筆）。"""

    id: uuid.UUID
    source: AbstractSource
    content: str


@dataclass(frozen=True, slots=True)
class PaperLlmSource:
    """組 LLM 輸入要用的資料列：論文標題與目前的摘要（沒有時是 None）。"""

    paper_id: uuid.UUID
    title: str
    abstract: CurrentAbstract | None


class DocumentType(StrEnum):
    """`<document type="…">` 的值。"""

    TITLE = "title"
    ABSTRACT = "abstract"
    # 使用者打的查詢字（不屬於論文的工作，例如 `query_translate`；epic-4g、ADR-0068）。問答的問題
    # 也用它（Story 5.1、ADR-0071）。
    QUERY = "query"
    # 問答送出的假設原句（Story 5.1、ADR-0071）：帶這一題的論文編號（`wrap_numbered_document`）。
    HYPOTHESIS = "hypothesis"


@dataclass(frozen=True, slots=True)
class LlmInputBlock:
    """一段要送給模型的文件：已經包好 `<document>` 的文字，以及由資料列推出的來源。

    `text` 還不是 `CloudSafeText`；閘門用 `source` 呼叫 `clear_for_cloud` 放行後才送得出去。
    """

    document_type: DocumentType
    source: ContentSource
    text: str


@dataclass(frozen=True, slots=True)
class LlmInput:
    """一次呼叫的使用者訊息（依序的文件區塊）與它用到哪一筆摘要、那筆摘要的來源（只看標題時兩個
    都是 None；來源記進 `derivation_run.abstract_source`，Story 2.12）。"""

    input_kind: InputKind
    blocks: tuple[LlmInputBlock, ...]
    abstract_id: uuid.UUID | None
    abstract_source: AbstractSource | None


class NoLlmInputError(Exception):
    """這篇論文沒有這種 `input_kind` 要的內容（例如要摘要但沒有目前的摘要）。"""

    def __init__(self, input_kind: InputKind) -> None:
        self.input_kind = input_kind
        super().__init__(f"沒有可以送給模型的內容（input_kind={input_kind.value}）")


class OutputRejectedError(Exception):
    """模型輸出沒通過驗證：整筆拒收、寫 `rejected`，原因代碼在 `code`。訊息不含輸出內容。"""

    def __init__(self, code: ErrorCode, detail: str = "") -> None:
        self.code = code
        self.detail = detail
        super().__init__(f"輸出被拒收（{code.value}）" + (f"：{detail}" if detail else ""))


_CLOSING_TAG: Final = re.compile(r"<(\s*/\s*document)", re.IGNORECASE)


def escape_document_text(text: str) -> str:
    """文字裡的 `</document`（大小寫、空白都算）把 `<` 換成 `&lt;`，不讓文件提早關掉標籤。"""
    return _CLOSING_TAG.sub(r"&lt;\1", text)


def wrap_document(document_type: DocumentType, text: str) -> str:
    """包成 `<document type="…">…</document>`（先跳脫）。"""
    return f'<document type="{document_type.value}">{escape_document_text(text)}</document>'


def wrap_numbered_document(document_type: DocumentType, number: int, text: str) -> str:
    """問答用（Story 5.1、ADR-0071）：包成 `<document type="…" number="n">…</document>`（先跳脫），
    `n` 是這一題的論文編號（1 起），模型寫出處時寫 `[n]`。論文 ID 不進文字。

    Raises:
        ValueError: `number` 不是 ≥ 1 的整數（布林不算）。
    """
    if type(number) is not int or number < 1:
        raise ValueError("number 要是 ≥ 1 的整數")
    return (
        f'<document type="{document_type.value}" number="{number}">'
        f"{escape_document_text(text)}</document>"
    )


_ESCAPED_CLOSING_TAG: Final = re.compile(r"&lt;(\s*/\s*document)", re.IGNORECASE)


def unwrap_document(block: LlmInputBlock) -> str:
    """`wrap_document` 的反向：拿掉 `<document type="…">` 包裝、把跳脫的 `&lt;/document` 換回來，
    回原本的文字（domain 驗證拿輸入比對輸出時用）。

    原文本來就寫著 `&lt;/document` 時也會被換成 `<`；只影響比對用的字彙，不影響送出的內容。

    Raises:
        ValueError: 區塊不是 `wrap_document` 包出來的形狀。
    """
    prefix = f'<document type="{block.document_type.value}">'
    suffix = "</document>"
    if not (block.text.startswith(prefix) and block.text.endswith(suffix)):
        raise ValueError("不是 wrap_document 包出來的文件區塊")
    inner = block.text[len(prefix) : len(block.text) - len(suffix)]
    return _ESCAPED_CLOSING_TAG.sub(r"<\1", inner)


def abstract_content_source(source: AbstractSource) -> ContentSource:
    """`paper_abstract.source` → 放行用的 `ContentSource`。新增摘要來源時不寫對應就過不了 mypy。"""
    match source:
        case AbstractSource.OPENALEX:
            return ContentSource.OPENALEX_ABSTRACT
        case AbstractSource.SEMANTIC_SCHOLAR:
            return ContentSource.SEMANTIC_SCHOLAR_ABSTRACT
        case AbstractSource.UPLOADED_PDF:
            return ContentSource.UPLOADED_PDF
        case _:
            assert_never(source)


def abstract_source_usable(
    paper: PaperLlmSource | None, source: AbstractSource, policy: CloudPolicy
) -> bool:
    """這篇論文的目前摘要仍是 `source`、內容不是空白、而且仍放行送雲端（Story 2.12 審查後、
    ADR-0044）。寫入 `source` 衍生產出的路徑在摘要來源的共用鎖裡用它重新核對；論文不存在回 False。
    """
    if paper is None or paper.abstract is None:
        return False
    abstract = paper.abstract
    if abstract.source is not AbstractSource(source) or not abstract.content.strip():
        return False
    try:
        clear_for_cloud(
            wrap_document(DocumentType.ABSTRACT, abstract.content),
            abstract_content_source(abstract.source),
            None,
            policy,
        )
    except CloudClearanceError:
        return False
    return True


def build_llm_input(source: PaperLlmSource, input_kind: InputKind) -> LlmInput:
    """從資料列組出要送給模型的文件區塊。

    - `title`：只有標題（來源 `title`）。
    - `abstract`：標題＋目前的摘要（摘要的來源由 `paper_abstract.source` 推出）。
    - `fulltext`：還沒有全文的資料列，一律當成沒有輸入。

    Raises:
        NoLlmInputError: 要的內容不存在，或只有空白。
    """
    input_kind = InputKind(input_kind)
    if not source.title.strip():
        raise NoLlmInputError(input_kind)
    title = LlmInputBlock(
        DocumentType.TITLE, ContentSource.TITLE, wrap_document(DocumentType.TITLE, source.title)
    )
    match input_kind:
        case InputKind.TITLE:
            return LlmInput(input_kind, (title,), None, None)
        case InputKind.ABSTRACT:
            abstract = source.abstract
            if abstract is None or not abstract.content.strip():
                raise NoLlmInputError(input_kind)
            block = LlmInputBlock(
                DocumentType.ABSTRACT,
                abstract_content_source(abstract.source),
                wrap_document(DocumentType.ABSTRACT, abstract.content),
            )
            return LlmInput(input_kind, (title, block), abstract.id, abstract.source)
        case InputKind.FULLTEXT:
            raise NoLlmInputError(input_kind)
        case _:
            assert_never(input_kind)


def check_output_storable(value: object) -> None:
    """模型輸出（解析好的 JSON 值或文字）裡每個字串（含物件的鍵）都存得進 PostgreSQL。

    `jsonb` 與 `text` 都收不下 NUL 字元與單獨的代理字元，`jsonb` 也收不下 NaN、Infinity（原始回應
    用 `json.loads` 讀進來時會變成非有限的 float）；寫入時才失敗會讓整個交易退回，所以先擋。
    用堆疊走訪，不會遞迴過深。

    Raises:
        OutputRejectedError: `llm_output_unstorable`。
    """
    stack: list[object] = [value]
    while stack:
        item = stack.pop()
        if isinstance(item, str):
            try:
                check_storable_text(item, "模型輸出")
            except ValueError:
                raise OutputRejectedError(ErrorCode.LLM_OUTPUT_UNSTORABLE) from None
        elif isinstance(item, float) and not math.isfinite(item):
            raise OutputRejectedError(ErrorCode.LLM_OUTPUT_UNSTORABLE)
        elif isinstance(item, dict):
            stack.extend(item.keys())
            stack.extend(item.values())
        elif isinstance(item, (list, tuple)):
            stack.extend(item)


def is_storable_json(value: object) -> bool:
    """`check_output_storable` 的布林版（`llm_call.raw_response` 存不下時改存 NULL）。"""
    try:
        check_output_storable(value)
    except OutputRejectedError:
        return False
    return True


@dataclass(frozen=True)
class GatewayConfig:
    """閘門要用的設定：模型與價格表、prompt 資料夾、放行設定、程式版本、呼叫方式。

    由 `entrypoints/bootstrap.build_gateway_config` 組（bootstrap 不能 import services，所以
    放在 domain；`services/llm_gateway.py` 照樣匯出這個名字）。
    """

    models: ModelsConfig
    prompts_root: Path
    cloud_policy: CloudPolicy
    code_version: str
    call_mode: CallMode = CallMode.INTERACTIVE

    def __post_init__(self) -> None:
        if not self.code_version.strip():
            raise ValueError("code_version 不能是空的")
