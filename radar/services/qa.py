"""問答的檢索、prompt 與路由（Story 5.1、FR-28、FR-30、AD-11、AD-13、ADR-0006、ADR-0071）。

`answer_question(viewer, database, setup, *, question, scope)`：給一個問題、範圍、提問的成員，回一個
`domain/qa.QaResult`。這一輪沒有 HTTP 端點、沒有串流、沒有問答紀錄、沒有每日題數（Story 5.2、5.3）。

1. 問題照檢索的規則清理（`domain/retrieval.clean_search_query`，上限 `query_max_length`）。
2. **先看預算**（`services/budget.get_budget_status(...).retrieval_only`）：熔斷或問答自己的預算
   用完 → `retrieval_only`，不檢索、不呼叫模型、不寫任何列、不回論文清單（AD-13：前端改呼叫搜尋）。
3. **只呼叫一次** `services/retrieval.retrieve`（AD-11），viewer 是**提問的成員**（`MemberViewer`；
   不用 `SystemViewer`，它看得到所有人的文獻庫）；不限有沒有摘要；`k` 取「候選篇數」
   （`qa_candidate_count`，不超過 `max_results`）。
4. 一個唯讀、REPEATABLE READ 的交易裡，用**同一個 viewer** 一次讀全部候選的摘要、年份、被引用次數
   （`repo/papers.list_qa_paper_sources`）與有效假設原句（`repo/ai_blocks.list_effective_hypothesis_sentences`）：
   一題固定兩句，不隨篇數增加。
5. 照名次分兩堆（`domain/qa.split_candidates`）：有可送雲端的摘要的前 `qa_paper_count` 篇編號
   1…n 送給模型；沒有摘要的進「可能相關、但沒有摘要」清單（最多 `qa_no_abstract_limit` 篇，照平均
   每年被引用次數排）；有摘要但來源不放行的只計數。
6. 送給模型的一篇都沒有 → `not_found`，不呼叫問答模型（沒有摘要的清單照樣帶；查詢翻譯打開時，
   檢索那一步可能已經呼叫過翻譯模型，ADR-0071）。
7. 經閘門的問答專用入口（`llm_gateway.run_qa_answer_job`，`SystemViewer` 呼叫——閘門只給系統工作，
   和翻譯同一個組合；預算檢查 `BudgetGuard(...)`），解析第一行的路由標記，組成結果。閘門回預算不准
   （查完預算到呼叫之間剛好用完）→ `retrieval_only`（不帶清單）；擋下、太大、失敗 → 失敗（帶原因
   代碼、照樣帶沒有摘要的清單）。

日誌只記結果代碼、篇數、問題的長度與有沒有中文（`query_log_facts`），不記問題與回答的內容
（NFR-15）。檢索的錯誤（問題不收、查詢向量的額度用完或連不上）原樣往外丟，由之後的端點轉成錯誤代碼。
"""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime

import structlog

from radar.domain.ai_outputs import GatewayConfig
from radar.domain.budget import BudgetConfig
from radar.domain.paper_list import PaperListFilters, PaperListScope
from radar.domain.qa import QaProvenance, QaResult, QaRoute, split_candidates
from radar.domain.retrieval import RetrievalScope, clean_search_query, query_log_facts
from radar.domain.snapshot import DATA_TIMEZONE
from radar.domain.viewer import MemberViewer, SystemViewer
from radar.ports import LlmProvider
from radar.repo.ai_blocks import list_effective_hypothesis_sentences
from radar.repo.db import Database
from radar.repo.papers import list_qa_paper_sources
from radar.services.budget import BudgetGuard, get_budget_status
from radar.services.llm_gateway import QaJobOutcome, run_qa_answer_job
from radar.services.retrieval import MemberScope, RetrievalSetup, retrieve

log = structlog.get_logger(__name__)

# 日誌裡來源值最多記幾個字元（資料表的代碼本來就很短；萬一不是，也不讓日誌被灌爆）。
_SOURCE_LOG_MAX = 40


@dataclass(frozen=True)
class QaSetup:
    """問答要的設定與依賴（行程啟動時組好；services 不讀設定檔）：檢索的設定（`retrieval.yaml` 的
    候選篇數等數字也在裡面）、問答用的 `LlmProvider`、閘門設定、預算設定、時鐘（預算的台北月份、
    「今年」），以及分類表的主題 key（`count_redirect` 只帶清單內的 key）。"""

    retrieval: RetrievalSetup
    provider: LlmProvider
    gateway: GatewayConfig
    budget: BudgetConfig
    clock: Callable[[], datetime]
    topic_keys: frozenset[str]


def answer_question(
    viewer: MemberViewer,
    database: Database,
    setup: QaSetup,
    *,
    question: object,
    scope: MemberScope,
) -> QaResult:
    """一題問答（見模組說明）。

    Raises:
        TypeError: `viewer` 不是 `MemberViewer`（不碰資料庫）。
        InvalidSearchQueryError: 問題不收（不檢索、不呼叫）。
        SearchQuotaExhaustedError, SearchEmbeddingUnavailableError, EmbeddingModelMismatchError:
            檢索把問題轉成向量時的錯（同 `retrieve`；不呼叫模型）。
        PromptIntegrityError, PromptFormatError: prompt 檔或登記不對（不呼叫模型）。
        ValueError: 預算的時鐘沒有時區、`scope` 不是成員的三種範圍。
        Exception: 讀帳本、讀資料、建 run 的資料庫錯誤，provider 丟的非預期錯誤原樣丟出。
    """
    if not isinstance(viewer, MemberViewer):
        raise TypeError("問答要用提問的成員（MemberViewer）")
    if RetrievalScope(scope) is RetrievalScope.DEMO:
        raise ValueError("成員的問答不收 demo 範圍")
    retrieval = setup.retrieval.retrieval
    text = clean_search_query(question, max_length=retrieval.query_max_length)
    facts = query_log_facts(text)

    # 2. 先看預算：只檢索時什麼都不做（不檢索、不呼叫、不寫列）。
    now = setup.clock()
    if get_budget_status(SystemViewer(), database, setup.budget, now=now).retrieval_only:
        return _finished(QaResult(QaRoute.RETRIEVAL_ONLY), facts, called=False)

    # 3. 只檢索一次，用提問者的身分。
    page = retrieve(
        viewer,
        database,
        setup.retrieval,
        query=text,
        scope=scope,
        filters=PaperListFilters(scope=PaperListScope(RetrievalScope(scope).value)),
        k=min(retrieval.qa_candidate_count, retrieval.max_results),
    )
    ranked = [hit.paper_id for hit in page.hits]

    # 4. 同一個 viewer、同一個快照讀全部候選（固定兩句）。
    with database.read_only_snapshot_transaction() as connection:
        sources = list_qa_paper_sources(viewer, connection, ranked)
        hypotheses = list_effective_hypothesis_sentences(viewer, connection, ranked)

    # 摘要的來源值對應不到放行規則的那幾篇算「不能送雲端」（只計數）；記下是哪幾種來源值（是資料表
    # 的代碼、不是內容），讓人知道要補對應（TASK 岔路、審查 C7）。
    unknown_sources = sorted(
        {
            source.unknown_abstract_source[:_SOURCE_LOG_MAX]
            for source in sources.values()
            if source.unknown_abstract_source is not None
        }
    )
    if unknown_sources:
        log.warning("問答：摘要來源對應不到放行規則", abstract_sources=unknown_sources)

    # 5. 分兩堆。「今年」照台北時間。
    candidates = split_candidates(
        ranked,
        sources,
        hypotheses,
        paper_count=retrieval.qa_paper_count,
        no_abstract_limit=retrieval.qa_no_abstract_limit,
        policy=setup.gateway.cloud_policy,
        current_year=now.astimezone(DATA_TIMEZONE).year,
    )

    # 6. 沒有可以送的論文：找不到，不呼叫問答模型。
    if not candidates.papers:
        return _finished(
            QaResult(
                QaRoute.NOT_FOUND,
                no_abstract=candidates.no_abstract,
                blocked_count=candidates.blocked_count,
            ),
            facts,
            called=False,
        )

    # 7. 經閘門呼叫模型（系統工作的身分；檢索與讀內容都已經用提問者的身分做完）。
    job = run_qa_answer_job(
        SystemViewer(),
        database,
        setup.provider,
        setup.gateway,
        text,
        candidates.papers,
        topic_keys=setup.topic_keys,
        budget_allows=BudgetGuard(database, setup.budget, setup.clock),
    )
    provenance = None
    if job.run_id is not None and job.model is not None and job.prompt_version is not None:
        provenance = QaProvenance(job.model, job.prompt_version, job.run_id)
    references = candidates.references()
    match job.outcome:
        case QaJobOutcome.SUCCEEDED:
            assert job.parsed is not None
            assert job.parsed.route is not None
            result = QaResult(
                job.parsed.route,
                topic_key=job.parsed.topic_key,
                answer_text=job.parsed.answer_text,
                references=references,
                no_abstract=candidates.no_abstract,
                blocked_count=candidates.blocked_count,
                provenance=provenance,
                cost_usd=job.cost_usd,
            )
        case QaJobOutcome.DEFERRED_BUDGET:
            # 查完預算到呼叫之間剛好用完：照只檢索處理（不帶清單，前端改呼叫搜尋）。
            result = QaResult(QaRoute.RETRIEVAL_ONLY)
        case _:
            assert job.reason is not None
            result = QaResult(
                None,
                failure_reason=job.reason,
                references=references if provenance is not None else (),
                no_abstract=candidates.no_abstract,
                blocked_count=candidates.blocked_count,
                provenance=provenance,
                cost_usd=job.cost_usd,
            )
    # 日誌的 `sent_papers` 是真的送出去的篇數：沒有呼叫模型（擋下、太大、預算不准）就是 0
    # （審查 C11）。
    sent = len(candidates.papers) if job.called else 0
    return _finished(result, facts, called=job.called, sent=sent)


def _finished(
    result: QaResult, facts: dict[str, object], *, called: bool, sent: int = 0
) -> QaResult:
    """寫「問答：結束」（結果代碼、篇數、有沒有呼叫、問題的長度與有沒有中文；不記問題與回答），回
    `result`。"""
    log.info(
        "問答：結束",
        outcome=result.route.value if result.route is not None else None,
        failure_reason=(result.failure_reason.value if result.failure_reason is not None else None),
        called=called,
        sent_papers=sent,
        no_abstract_papers=len(result.no_abstract),
        blocked_papers=result.blocked_count,
        **facts,
    )
    return result
