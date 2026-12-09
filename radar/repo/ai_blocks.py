"""AI 區塊的判定：全專案只有 `find_ai_block` 一個函式（AD-30、ADR-0015、ADR-0035、Story 2.7）。
另有 `list_effective_topic_keys`：標註抽樣讀有效主題（Story 2.13）；`list_disagreeing_paper_ids`：
管理指令列出成員意見不同的論文（Story 3.11）；`list_effective_hypothesis_sentences`：問答一次讀
一整批候選論文的有效假設原句（Story 5.1、ADR-0071）；`find_summary_research_questions`：論文列
一次讀一整頁
「論文頁現在顯示的中文重點」的研究問題（epic-4h PR A），判定和 `find_ai_block` 共用同一段 SQL
（`_zh_summary_columns`）、同一個 `plan_for` 與同一個列 → 區塊的判斷（`_zh_summary_block`）。
讀有效值 view 的 SQL 只准放在這個模組（`tests/arch/test_ai_table_reads.py` 的 `VIEW_READERS`）。

判定順序固定（前面的條件成立就不往下看）：

1. `plan_for` 說不做 → `not_applicable` 或 `no_input`。
2. 有效值（人工值或 `active`，只讀 `effective_*` 三個 view）→ `ready`（帶值與來歷）或 `empty`
   （只帶來歷）。新的一次被拒收不影響舊的有效值（這一步在第 3 步前面）。中文重點的有效值驗證不過
   （資料庫放行、`ZhSummaryValue` 不放行的壞資料）→ `failed`，記錯誤日誌、不丟錯（ADR-0069）。
3. 目前這組鍵有平常流程的 `rejected`，或有平常流程的 `running` run 屬於卡在 `needs_attention`
   的批次（Story 2.11、ADR-0004 決定第 4 點）→ `failed`。
4. 這個工作現在預算不准 → `deferred_budget`。
5. 目前這組鍵有互動的 `running` → `pending_interactive`；其餘（什麼都沒有、Batch 的 `running`、
   暫時性失敗等下一次）→ `pending_batch`。

「目前這組鍵」＝現在的 prompt 版本、模型（`AiBlockSettings`）與 `input_sha256`（輸入由
`build_llm_input` 依 `plan_for` 的 `input_kind` 組，設定檔版本照工作帶）。

這個模組不直接讀 AI 表頭表與細項表（`tests/arch/test_ai_table_reads.py`）：有效值讀 view，拒收
與執行中各自經 `repo/ai_outputs.py`、`repo/llm_ledger.py`，批次卡住經 `repo/llm_batches.py`。
可見條件只從 `repo/visibility.py` 來；看不到或不存在回 None。
"""

import uuid
from collections.abc import Iterable, Mapping, Sequence
from datetime import datetime
from decimal import Decimal
from typing import Any, assert_never

import structlog
from sqlalchemy import Connection, RowMapping, text

from radar.domain.ai_blocks import (
    AiBlock,
    AiBlockSettings,
    AiBlockState,
    AiProduct,
    ClassificationFieldValue,
    ClassificationValue,
    ConstructValue,
    HypothesisValue,
    Provenance,
    ResearchModelValue,
    ZhSummaryValue,
    research_model_is_empty,
    skip_block_state,
)
from radar.domain.ai_outputs import (
    CallMode,
    InputKind,
    NoLlmInputError,
    RunKey,
    build_llm_input,
)
from radar.domain.fingerprints import input_sha256
from radar.domain.judgments import JudgmentKind, JudgmentTarget, SummaryField
from radar.domain.llm_schemas import EvidenceType, SupportLevel
from radar.domain.member_text_characters import looks_blank
from radar.domain.papers import PaperOrigin
from radar.domain.processing import ProcessingFacts, plan_for
from radar.domain.taxonomy import TaxonomyField
from radar.domain.viewer import Viewer
from radar.repo.ai_outputs import find_rejected_ai_result_id
from radar.repo.llm_batches import find_batch_attention_run
from radar.repo.llm_ledger import find_running_call_mode
from radar.repo.papers import (
    PROCESSING_FACTS_COLUMNS,
    PROCESSING_FACTS_JOIN,
    find_paper_llm_source,
    find_paper_processing_facts,
)
from radar.repo.visibility import visible_papers, visible_summary_report_marks

log = structlog.get_logger(__name__)


def find_ai_block(
    viewer: Viewer,
    connection: Connection,
    paper_id: uuid.UUID,
    product: AiProduct,
    settings: AiBlockSettings,
) -> AiBlock | None:
    """一篇論文的一種 AI 產出現在是八種狀態的哪一種（見模組說明）。論文不存在或 `viewer` 看不到
    回 None。

    Raises:
        ValueError: `settings` 的設定檔版本和產出種類對不上（分類要帶分類表版本、研究模型要帶情境值
            清單版本，其他不得帶）。
    """
    product = AiProduct(product)
    settings.check_for(product)
    facts = find_paper_processing_facts(viewer, connection, paper_id)
    if facts is None:
        return None
    plan = plan_for(facts).for_task(product.processing_task)
    if plan.skip is not None:
        return AiBlock(product, skip_block_state(plan.skip))
    assert plan.input_kind is not None

    visible = visible_papers(viewer, alias="paper")
    effective: AiBlock | None
    match product:
        case AiProduct.ZH_SUMMARY:
            row = (
                connection.execute(
                    text(
                        f"SELECT {_zh_summary_columns(viewer)}"
                        " FROM effective_zh_summary AS e JOIN paper ON paper.id = e.paper_id"
                        f" WHERE {visible} AND e.paper_id = :paper_id"
                    ),
                    {"paper_id": paper_id},
                )
                .mappings()
                .one_or_none()
            )
            effective = None if row is None else _zh_summary_block(row)
        case AiProduct.CLASSIFICATION:
            # 整篇去重的修正人數（論文頁「有 N 位成員修正過」，Story 3.8）：view 只有每一欄各自的
            # 人數，這裡另外列出這篇所有分類修正事件的不同成員（在 Python 數人數；SQL 不寫 count，
            # 免得被當成數篇數，tests/arch/test_stats_queries.py 第 3 條）。只讀；每一列都一樣，和
            # view 的列同一個可見條件。
            rows = (
                connection.execute(
                    text(
                        "SELECT e.field, e.keys, e.human_verified, e.fix_member_count,"
                        " e.members_disagree, e.model, e.input_kind, e.generated_at, e.fixed_at,"
                        " ARRAY(SELECT DISTINCT j.member_id FROM judgment_event AS j"
                        " WHERE j.kind = :fix_kind AND j.target_type = :fix_target"
                        " AND j.target_id = e.paper_id) AS paper_fix_member_ids"
                        " FROM effective_classification AS e JOIN paper ON paper.id = e.paper_id"
                        f" WHERE {visible} AND e.paper_id = :paper_id"
                    ),
                    {
                        "paper_id": paper_id,
                        "fix_kind": JudgmentKind.CLASSIFICATION_FIX.value,
                        "fix_target": JudgmentTarget.PAPER.value,
                    },
                )
                .mappings()
                .all()
            )
            effective = _classification_block(rows) if rows else None
        case AiProduct.RESEARCH_MODEL:
            row = (
                connection.execute(
                    text(
                        "SELECT e.research_model_id, e.input_kind, e.generated_at, e.model,"
                        " e.is_review_or_meta_analysis, e.country, e.industry,"
                        " e.research_design, e.unit_of_analysis, e.sample_size, e.limitations,"
                        " e.future_research, e.constructs, e.hypotheses"
                        " FROM effective_research_model AS e JOIN paper ON paper.id = e.paper_id"
                        f" WHERE {visible} AND e.paper_id = :paper_id"
                    ),
                    {"paper_id": paper_id},
                )
                .mappings()
                .one_or_none()
            )
            effective = None if row is None else _research_model_block(row)
        case _:
            assert_never(product)
    if effective is not None:
        return effective

    source = find_paper_llm_source(viewer, connection, paper_id, for_update=False)
    if source is None:
        return None
    task = product.llm_task
    try:
        llm_input = build_llm_input(source, plan.input_kind)
    except NoLlmInputError:
        # 兩次讀之間摘要被拿掉（同一個交易的兩句看到不同的資料）：照沒有輸入回報。
        return AiBlock(product, AiBlockState.NO_INPUT)
    key = RunKey(
        paper_id,
        task,
        settings.prompt_version,
        settings.model,
        input_sha256(
            llm_input.blocks,
            task,
            taxonomy_version=settings.taxonomy_version,
            context_values_version=settings.context_values_version,
        ),
    )
    if find_rejected_ai_result_id(viewer, connection, key) is not None:
        return AiBlock(product, AiBlockState.FAILED)
    if find_batch_attention_run(viewer, connection, key):
        return AiBlock(product, AiBlockState.FAILED)
    if not settings.budget_allows:
        return AiBlock(product, AiBlockState.DEFERRED_BUDGET)
    mode = find_running_call_mode(viewer, connection, key)
    if mode is CallMode.INTERACTIVE:
        return AiBlock(product, AiBlockState.PENDING_INTERACTIVE)
    return AiBlock(product, AiBlockState.PENDING_BATCH)


def find_summary_research_questions(
    viewer: Viewer, connection: Connection, paper_ids: Iterable[uuid.UUID]
) -> dict[uuid.UUID, str | None]:
    """這些論文（`viewer` 看得到的）在論文頁**現在顯示的那一份**中文重點的研究問題（論文 id → 文字
    或 None）；看不到、不存在的論文不在結果裡。一整批一句查詢（論文列用，不是每篇一句）。

    和 `find_ai_block` 的中文重點同一套判定：`plan_for` 說不做（被排除、手填書目、沒有摘要）→
    None；沒有有效的那一筆（被拒收、執行中、預算延後、還沒產生；被取代的舊一筆不在 view 裡）→
    None；有效的那一筆四欄全空（`empty`）→ None；有效的那一筆驗證不過（`failed`，ADR-0069）→
    None、同一批其他論文照常；`ready` → 研究問題那一欄（可能是 None）。被回報、
    還沒處理的欄位論文頁照樣顯示文字，這裡也照樣帶（不帶回報標記）。

    文字是模型產生的：經 `_zh_summary_block` 組成 `ZhSummaryValue`（和論文頁同一個驗證）才取出。
    """
    wanted = sorted(set(paper_ids))
    if not wanted:
        return {}
    visible = visible_papers(viewer, alias="paper")
    rows = (
        connection.execute(
            text(
                f"SELECT paper.id AS paper_id, {PROCESSING_FACTS_COLUMNS},"
                f" {_zh_summary_columns(viewer)}"
                f" FROM paper {PROCESSING_FACTS_JOIN}"
                " LEFT JOIN effective_zh_summary AS e ON e.paper_id = paper.id"
                f" WHERE {visible} AND paper.id = ANY(CAST(:ids AS uuid[]))"
            ),
            {"ids": wanted},
        )
        .mappings()
        .all()
    )
    found: dict[uuid.UUID, str | None] = {}
    for row in rows:
        paper_id = uuid.UUID(str(row["paper_id"]))
        if paper_id in found:
            # 有效的中文重點一篇最多一筆（`find_ai_block` 用 one_or_none）；多一筆是資料壞了。
            raise RuntimeError("一篇論文有不只一筆有效的中文重點")
        facts = ProcessingFacts(
            origin=PaperOrigin(row["origin"]),
            excluded_reason=row["excluded_reason"],
            abstract=row["abstract_content"],
        )
        plan = plan_for(facts).for_task(AiProduct.ZH_SUMMARY.processing_task)
        if plan.skip is not None or row["zh_summary_id"] is None:
            found[paper_id] = None
            continue
        block = _zh_summary_block(row)
        value = block.value
        found[paper_id] = (
            value.research_question
            if block.state is AiBlockState.READY and isinstance(value, ZhSummaryValue)
            else None
        )
    return found


def list_effective_topic_keys(
    viewer: Viewer, connection: Connection, paper_ids: Iterable[uuid.UUID]
) -> dict[uuid.UUID, tuple[str, ...]]:
    """這些論文（`viewer` 看得到的）的有效主題 `key`（人工修正優先，否則 `active` 的 AI 分類；照
    view 的排序，可能是 `unclassified`）。沒有有效分類的論文不在結果裡（＝還沒有分類結果）；只
    修正了方法、沒有 AI 分類的論文也不在（主題沒有值）。標註抽樣用（Story 2.13）。"""
    wanted = sorted(set(paper_ids))
    if not wanted:
        return {}
    visible = visible_papers(viewer, alias="paper")
    rows = connection.execute(
        text(
            "SELECT e.paper_id, e.keys"
            " FROM effective_classification AS e JOIN paper ON paper.id = e.paper_id"
            f" WHERE {visible} AND e.field = :field AND e.keys IS NOT NULL"
            " AND e.paper_id = ANY(CAST(:ids AS uuid[]))"
        ),
        {"field": TaxonomyField.TOPIC.value, "ids": wanted},
    )
    return {uuid.UUID(str(paper_id)): tuple(keys) for paper_id, keys in rows}


def list_effective_hypothesis_sentences(
    viewer: Viewer, connection: Connection, paper_ids: Iterable[uuid.UUID]
) -> dict[uuid.UUID, tuple[str, ...]]:
    """這些論文（`viewer` 看得到、**沒有被排除**的——`excluded_reason` 是 NULL，和檢索的條件一樣）
    **有效**研究模型（`effective_research_model`：人工值或 `active`，候選、已取代、被拒收的都不在
    view 裡）的假設原句（論文 id → 照 `ordinal` 排的原句）。沒有有效研究模型、或有效的那一筆沒有
    假設的論文不在結果裡。一整批一句查詢（問答用，Story 5.1、ADR-0071；不是每篇一句）。

    只收字串、而且不是看起來空白的原句；`hypotheses` 不是陣列、元素不是物件、`sentence` 是 null 或
    不是字串的都略過（不會變成 `"None"` 這種字，審查 S3）。

    原句是模型擷取、存的時候驗過的文字，這裡原樣回；送不送給模型由 `domain/qa.verified_hypotheses`
    核對（要是目前摘要或標題的子字串）。`viewer` 要傳提問的成員，和檢索同一個身分。
    """
    wanted = sorted(set(paper_ids))
    if not wanted:
        return {}
    visible = visible_papers(viewer, alias="paper")
    rows = connection.execute(
        text(
            "SELECT e.paper_id, e.hypotheses"
            " FROM effective_research_model AS e JOIN paper ON paper.id = e.paper_id"
            f" WHERE {visible} AND paper.excluded_reason IS NULL"
            " AND e.paper_id = ANY(CAST(:ids AS uuid[]))"
        ),
        {"ids": wanted},
    )
    found: dict[uuid.UUID, tuple[str, ...]] = {}
    for paper_id, hypotheses in rows:
        key = uuid.UUID(str(paper_id))
        if key in found:
            # 有效的研究模型一篇最多一筆（`find_ai_block` 用 one_or_none）；多一筆是資料壞了。
            raise RuntimeError("一篇論文有不只一筆有效的研究模型")
        sentences = tuple(
            item["sentence"]
            for item in (hypotheses if isinstance(hypotheses, list) else ())
            if isinstance(item, dict)
            and isinstance(item.get("sentence"), str)
            and not looks_blank(item["sentence"])
        )
        if sentences:
            found[key] = sentences
    return found


def list_disagreeing_paper_ids(viewer: Viewer, connection: Connection) -> list[uuid.UUID]:
    """`viewer` 看得到、分類有一欄「成員意見不同」的論文 ID（view 的 `members_disagree`：每位成員
    各取最新一筆，兩人以上、整組 key 不同），照 ID 排序。管理指令
    `radar classification disagreements` 用（Story 3.11）；意見不同只由 view 判定，這裡不另外算。"""
    visible = visible_papers(viewer, alias="paper")
    rows = connection.execute(
        text(
            "SELECT DISTINCT e.paper_id"
            " FROM effective_classification AS e JOIN paper ON paper.id = e.paper_id"
            f" WHERE {visible} AND e.members_disagree"
            " ORDER BY e.paper_id"
        )
    )
    return [uuid.UUID(str(paper_id)) for (paper_id,) in rows]


# --- 列 → 區塊 -------------------------------------------------------------------------------


def _ai_provenance(row: RowMapping, *, human_verified: bool) -> Provenance:
    generated_at: datetime = row["generated_at"]
    return Provenance(
        model=row["model"],
        generated_at=generated_at,
        input_kind=InputKind(row["input_kind"]),
        human_verified=human_verified,
    )


def _zh_summary_columns(viewer: Viewer) -> str:
    """有效中文重點（`effective_zh_summary AS e`）要讀的欄：`find_ai_block` 與
    `find_summary_research_questions` 共用，讀出的列交給 `_zh_summary_block`。

    回報的標記只有成員與系統讀得到；示範站產生器讀成空的（Story 3.12）。
    """
    marks = visible_summary_report_marks(viewer)
    return (
        "e.zh_summary_id, e.input_kind, e.generated_at, e.model,"
        " e.research_question, e.method, e.theory, e.findings,"
        f" CASE WHEN {marks} THEN e.reported_fields ELSE ARRAY[]::text[] END"
        " AS reported_fields"
    )


def _zh_summary_block(row: RowMapping) -> AiBlock:
    """有效中文重點的一列 → 區塊。

    驗證不過（例如研究問題只有不換行空白：資料庫的 CHECK 放行、`ZhSummaryValue` 不放行）時不丟錯，
    降級成 `failed`（論文頁顯示「沒有產生成功」、論文列的研究問題是 None），記一筆錯誤日誌（只帶
    `zh_summary_id` 與驗證訊息，不帶內容），同一頁其他論文照常（epic-4i、ADR-0069）。
    """
    provenance = _ai_provenance(row, human_verified=False)
    texts = [row[field.value] for field in SummaryField]
    if all(value is None for value in texts):
        return AiBlock(AiProduct.ZH_SUMMARY, AiBlockState.EMPTY, provenance=provenance)
    # 回報欄位的轉換放在降級範圍外：資料庫只允許四種欄名，轉不過是程式或資料庫規則壞了，照樣丟錯。
    reported_fields = tuple(SummaryField(field) for field in row["reported_fields"])
    try:
        value = ZhSummaryValue(
            zh_summary_id=row["zh_summary_id"],
            research_question=row["research_question"],
            method=row["method"],
            theory=row["theory"],
            findings=row["findings"],
            reported_fields=reported_fields,
        )
    except ValueError as error:
        # `ZhSummaryValue` 的訊息都是寫死的字串（最多帶欄位名稱），不帶內容。
        log.error(
            "有效的中文重點驗證不過，當成這篇沒有中文重點",
            zh_summary_id=str(row["zh_summary_id"]),
            reason=str(error),
        )
        return AiBlock(AiProduct.ZH_SUMMARY, AiBlockState.FAILED)
    return AiBlock(AiProduct.ZH_SUMMARY, AiBlockState.READY, value, provenance)


def _classification_block(rows: Sequence[RowMapping]) -> AiBlock:
    """（論文, `field`）的列 → 一個分類區塊。來歷用 AI 那一筆（有的話）；只有人工值時模型與
    `input_kind` 是空的、時間是最新一筆人工值。經人工核對＝兩欄都是人工值（有沒有 AI 值都一樣；
    只修正了一欄、另一欄沒有值時不算）。"""
    fields: dict[TaxonomyField, ClassificationFieldValue] = {}
    ai_row: RowMapping | None = None
    fixed_at: list[datetime] = []
    for row in rows:
        fields[TaxonomyField(row["field"])] = ClassificationFieldValue(
            keys=tuple(row["keys"]),
            human_verified=row["human_verified"],
            fix_member_count=row["fix_member_count"],
            members_disagree=row["members_disagree"],
        )
        if row["model"] is not None:
            ai_row = row
        if row["fixed_at"] is not None:
            fixed_at.append(row["fixed_at"])
    verified = len(fields) == len(TaxonomyField) and all(
        value.human_verified for value in fields.values()
    )
    if ai_row is not None:
        provenance = _ai_provenance(ai_row, human_verified=verified)
    else:
        provenance = Provenance(
            model=None, generated_at=max(fixed_at), input_kind=None, human_verified=verified
        )
    value = ClassificationValue(
        topic=fields.get(TaxonomyField.TOPIC),
        method=fields.get(TaxonomyField.METHOD),
        # 成員 ID 只在這裡數人數，不放進回應。
        fix_member_count=len(rows[0]["paper_fix_member_ids"]),
    )
    return AiBlock(AiProduct.CLASSIFICATION, AiBlockState.READY, value, provenance)


def _decimal(value: object) -> Decimal | None:
    return None if value is None else Decimal(str(value))


def _construct(item: Mapping[str, Any]) -> ConstructValue:
    return ConstructValue(
        construct_id=uuid.UUID(item["construct_id"]),
        name_en=item["name_en"],
        label_zh=item["label_zh"],
        definition=item["definition"],
        scale_source=item["scale_source"],
        item_location=item["item_location"],
        item_count=item["item_count"],
        cronbach_alpha=_decimal(item["cronbach_alpha"]),
        composite_reliability=_decimal(item["composite_reliability"]),
        ave=_decimal(item["ave"]),
    )


def _hypothesis(item: Mapping[str, Any]) -> HypothesisValue:
    return HypothesisValue(
        ordinal=item["ordinal"],
        sentence=item["sentence"],
        cause_construct_id=uuid.UUID(item["cause_construct_id"]),
        effect_construct_id=uuid.UUID(item["effect_construct_id"]),
        evidence_type=EvidenceType(item["evidence_type"]),
        support=SupportLevel(item["support"]),
        beta=_decimal(item["beta"]),
        p_value=_decimal(item["p_value"]),
        sample_size=item["sample_size"],
        effect_type=item["effect_type"],
        result_quote=item["result_quote"],
    )


def _research_model_block(row: RowMapping) -> AiBlock:
    """有效研究模型的一列 → 區塊。

    內容驗證不過（構面、假設或整個模型的值物件丟 `ValueError`，例如假設的序號是 0、構面 ID 不是
    UUID）時不丟錯，降級成 `failed`（論文頁顯示「沒有產生成功」），記一筆錯誤日誌（只帶
    `research_model_id` 與錯誤型別：這些訊息可能帶到欄位的值，例如列舉轉不過），同一頁其他區塊
    照常（和 `_zh_summary_block` 同一種做法；審查 12C-W3）。
    """
    provenance = _ai_provenance(row, human_verified=False)
    try:
        constructs = tuple(_construct(item) for item in row["constructs"])
        hypotheses = tuple(_hypothesis(item) for item in row["hypotheses"])
        context = (row["country"], row["industry"], row["research_design"], row["unit_of_analysis"])
        texts = (row["limitations"], row["future_research"])
        if research_model_is_empty(
            constructs=constructs,
            hypotheses=hypotheses,
            context=context,
            sample_size=row["sample_size"],
            texts=texts,
        ):
            return AiBlock(AiProduct.RESEARCH_MODEL, AiBlockState.EMPTY, provenance=provenance)
        value = ResearchModelValue(
            research_model_id=row["research_model_id"],
            is_review_or_meta_analysis=row["is_review_or_meta_analysis"],
            country=row["country"],
            industry=row["industry"],
            research_design=row["research_design"],
            unit_of_analysis=row["unit_of_analysis"],
            sample_size=row["sample_size"],
            limitations=row["limitations"],
            future_research=row["future_research"],
            constructs=constructs,
            hypotheses=hypotheses,
        )
    except ValueError as error:
        log.error(
            "有效的研究模型驗證不過，當成這篇沒有研究模型",
            research_model_id=str(row["research_model_id"]),
            error_type=type(error).__name__,
        )
        return AiBlock(AiProduct.RESEARCH_MODEL, AiBlockState.FAILED)
    return AiBlock(AiProduct.RESEARCH_MODEL, AiBlockState.READY, value, provenance)
