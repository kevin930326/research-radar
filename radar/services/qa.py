"""問答的檢索、prompt 與路由（Story 5.1、FR-28、FR-30、AD-11、AD-13、ADR-0006、ADR-0071）。

`answer_question(viewer, database, setup, *, question, scope)`：給一個問題、範圍、提問的成員，回一個
`domain/qa.QaResult`（一次拿完，不串流；Story 5.1）。

`stream_question(viewer, database, setup, *, question, scope, emit, client_left, on_answer)`：
同一題的串流版（Story 5.2、ADR-0006、ADR-0072），問答端點走這一條；見函式說明。兩條共用
1～6 步（`_candidates`），第 7 步都經同一個閘門入口 `run_qa_answer_job`（串流版多給 `on_step` 與
`client_left`）。問答紀錄、每日題數（Story 5.3、ADR-0076）在 `services/qa_history.py`，由端點的
組裝接在 `stream_question` 的 `on_answer`。

**問答的檢索一律不翻譯**（Kevin 2026-12-08 決定、ADR-0072）：兩條都用 `_without_translation`
把檢索設定的 `query_translate` 關掉、拿掉翻譯的 provider，翻譯開關只管「找論文」。問題的譯文因此
不會存進 `llm_call`（刪問答紀錄刪不到）。`tests/arch/test_qa_retrieval_no_translation.py` 守每個
`retrieve(...)` 呼叫都經它。

1. 問題照檢索的規則清理（`domain/retrieval.clean_search_query`，上限 `query_max_length`）。
2. **先看預算**（`services/budget.get_budget_status(...).retrieval_only`）：熔斷或問答自己的預算
   用完 → `retrieval_only`，不檢索、不呼叫模型、不寫任何列、不回論文清單（AD-13：前端改呼叫搜尋）。
3. **只呼叫一次** `services/retrieval.retrieve`（AD-11），viewer 是**提問的成員**（`MemberViewer`；
   不用 `SystemViewer`，它看得到所有人的文獻庫）；不限有沒有摘要；`k` 取「候選篇數」
   （`qa_candidate_count`，不超過 `max_results`）；不翻譯（見上）。
4. 一個唯讀、REPEATABLE READ 的交易裡，用**同一個 viewer** 一次讀全部候選的摘要、年份、被引用次數
   （`repo/papers.list_qa_paper_sources`）與有效假設原句（`repo/ai_blocks.list_effective_hypothesis_sentences`）：
   一題固定兩句，不隨篇數增加。
5. 照名次分兩堆（`domain/qa.split_candidates`）：有可送雲端的摘要的前 `qa_paper_count` 篇編號
   1…n 送給模型；沒有摘要的進「可能相關、但沒有摘要」清單（最多 `qa_no_abstract_limit` 篇，照平均
   每年被引用次數排）；有摘要但來源不放行的只計數。
6. 送給模型的一篇都沒有 → `not_found`，不呼叫問答模型（沒有摘要的清單照樣帶）。
7. 經閘門的問答專用入口（`llm_gateway.run_qa_answer_job`，`SystemViewer` 呼叫——閘門只給系統工作，
   和翻譯同一個組合；預算檢查 `BudgetGuard(...)`），解析第一行的路由標記，組成結果。閘門回預算不准
   （查完預算到呼叫之間剛好用完）→ `retrieval_only`（不帶清單）；擋下、太大、失敗 → 失敗（帶原因
   代碼、照樣帶沒有摘要的清單）。

日誌只記結果代碼、篇數、問題的長度與有沒有中文（`query_log_facts`），不記問題與回答的內容
（NFR-15）。檢索的錯誤（問題不收、查詢向量的額度用完或連不上）原樣往外丟，由之後的端點轉成錯誤代碼。
"""

from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from datetime import datetime
from decimal import Decimal

import structlog

from radar.domain.ai_outputs import GatewayConfig, InputKind
from radar.domain.budget import BudgetConfig
from radar.domain.citations import CitationFilter, CitationOutput, CitationPiece, TextPiece
from radar.domain.contracts import (
    Provenance,
    QaAnswer,
    QaCitationSegment,
    QaDoneEvent,
    QaErrorEvent,
    QaNoAbstractItem,
    QaRouteEvent,
    QaStatusEvent,
    QaTextSegment,
)
from radar.domain.errors import ErrorCode
from radar.domain.paper_list import PaperListFilters, PaperListScope
from radar.domain.qa import (
    NoAbstractPaper,
    QaCandidates,
    QaProvenance,
    QaResult,
    QaRoute,
    QaStep,
    split_candidates,
)
from radar.domain.retrieval import (
    RetrievalScope,
    SearchEmbeddingUnavailableError,
    SearchQuotaExhaustedError,
    clean_search_query,
    query_log_facts,
)
from radar.domain.snapshot import DATA_TIMEZONE
from radar.domain.viewer import MemberViewer, SystemViewer
from radar.ports import LlmProvider
from radar.repo.ai_blocks import list_effective_hypothesis_sentences
from radar.repo.db import Database
from radar.repo.papers import list_qa_paper_sources
from radar.services.budget import BudgetGuard, get_budget_status
from radar.services.embeddings import EmbeddingModelMismatchError
from radar.services.llm_gateway import QaJobOutcome, QaJobResult, run_qa_answer_job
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

    # 3～5. 只檢索一次（提問者的身分、不翻譯），讀候選、分兩堆。
    candidates = _candidates(viewer, database, setup, text, scope, now)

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


def _without_translation(setup: RetrievalSetup) -> RetrievalSetup:
    """問答用的檢索設定：關掉查詢翻譯、拿掉翻譯的 provider（Kevin 2026-12-08 決定；不經過翻譯的
    行程內快取，問題的譯文不會存進 `llm_call`）。"""
    return replace(
        setup,
        retrieval=setup.retrieval.model_copy(update={"query_translate": False}),
        translation=None,
    )


def _candidates(
    viewer: MemberViewer,
    database: Database,
    setup: QaSetup,
    text: str,
    scope: MemberScope,
    now: datetime,
) -> QaCandidates:
    """第 3～5 步：檢索一次（提問者的身分、不翻譯）、同一個快照讀全部候選、照名次分兩堆。"""
    retrieval = setup.retrieval.retrieval
    page = retrieve(
        viewer,
        database,
        _without_translation(setup.retrieval),
        query=text,
        scope=scope,
        filters=PaperListFilters(scope=PaperListScope(RetrievalScope(scope).value)),
        k=min(retrieval.qa_candidate_count, retrieval.max_results),
    )
    ranked = [hit.paper_id for hit in page.hits]

    # 同一個 viewer、同一個快照讀全部候選（固定兩句）。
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

    # 分兩堆。「今年」照台北時間。
    return split_candidates(
        ranked,
        sources,
        hypotheses,
        paper_count=retrieval.qa_paper_count,
        no_abstract_limit=retrieval.qa_no_abstract_limit,
        policy=setup.gateway.cloud_policy,
        current_year=now.astimezone(DATA_TIMEZONE).year,
    )


# --- 串流（Story 5.2、ADR-0006、ADR-0072） ----------------------------------------------------

type QaEventPayload = (
    QaRouteEvent | QaStatusEvent | QaTextSegment | QaCitationSegment | QaDoneEvent | QaErrorEvent
)
# 送一個事件給瀏覽器（等送出去才回）；回 False＝瀏覽器已經離開（之後不再送、不再向模型要字）。
type QaEmit = Callable[[QaEventPayload], bool]
# 瀏覽器離開了沒有（端點收到 `http.disconnect` 就變 True；沒有事件要送時也看得到）。
type QaClientLeft = Callable[[], bool]


def _never_left() -> bool:
    return False


@dataclass(frozen=True)
class QaCompleted:
    """一題正常結束（送 `done` 之前）交給 `on_answer` 的東西（Story 5.3 接在這裡存問答紀錄）：
    保存用的 `QaAnswer`、這一題的 run（模型、prompt 版本、`derivation_run` 的 ID；沒有呼叫模型時是
    None）、帳本的費用、「可能相關、但沒有摘要」清單（和 `done` 的一樣；`_done` 補上）。中途離開或
    失敗時不會有。"""

    answer: QaAnswer
    run: QaProvenance | None
    cost_usd: Decimal | None
    no_abstract: tuple[QaNoAbstractItem, ...] = ()


# 正常結束、送 `done` 之前叫一次（Story 5.3：存問答紀錄、加題數）；回今天還剩幾題（放進 `done` 的
# `remaining_questions`），或 None（`done` 的那一欄就是 null）。丟例外 → 改送 `error`、不送 `done`。
type QaOnAnswer = Callable[[QaCompleted], int | None]


def check_question(setup: QaSetup, question: object) -> str:
    """問題照檢索的規則清理（端點在開串流之前呼叫，不收的回一般的錯誤回應）。

    Raises:
        InvalidSearchQueryError: 問題不收（空的、太長、不收的字元、不是字串）。
    """
    return clean_search_query(question, max_length=setup.retrieval.retrieval.query_max_length)


def stream_question(
    viewer: MemberViewer,
    database: Database,
    setup: QaSetup,
    *,
    question: object,
    scope: MemberScope,
    emit: QaEmit,
    client_left: QaClientLeft = _never_left,
    on_answer: QaOnAnswer | None = None,
) -> QaCompleted | None:
    """一題問答，邊做邊用 `emit` 送事件（端點在工作執行緒裡呼叫；這裡不開著交易呼叫 `emit`）。

    `client_left` 是端點的取消旗標：每送一個事件之前、呼叫閘門之前、閘門每收到一段（不管有沒有事件
    要送）、叫 `on_answer` 之前都看；變 True 就不再送、不再向模型要字（閘門照估的記帳）、不叫
    `on_answer`、不送 `done`。

    事件順序（ADR-0006 第 4 點）：

    1. `status`（`searching`）——檢索之前就送。
    2. 只檢索（預算用完，含呼叫前才發現的）：`route`（`retrieval_only`）→ `done`（不帶清單）。
    3. 沒有可以送的論文：`route`（`not_found`）→ `done`（帶沒有摘要的清單）。
    4. `status`（`composing`）→ 閘門串流（`run_qa_answer_job(..., on_step=...)`）：第一行判定後送
       `route`（`count_redirect` 帶清單內的主題 key）；`answer` 的本文經 `domain/citations` 驗證，
       逐段送 `text` 與 `citation`；其他路由模型寫的字一個都不送。
    5. 正常結束：`on_answer(QaCompleted)` → `done`（拿掉幾個出處、`grounded`、來歷、沒有摘要的
       清單、`on_answer` 回的剩餘題數）。`answer` 一個通過驗證的出處都沒有 → `grounded` 為假，
       `QaAnswer.route` 記成 `not_found`。
    6. 失敗：`error`（只帶代碼），之後不再送 `done`。瀏覽器離開（`emit` 回 False 或
       `client_left()` 是 True）：什麼都不再送。`done` 沒送出去時回 None。

    問題要先經 `check_question`（端點在開串流之前驗）；這裡再清理一次，不收的照 `error` 處理。
    所有錯誤都換成 `error` 事件，不往外丟（日誌只記錯誤類別）。回 `QaCompleted`（正常結束）或
    None。

    Raises:
        TypeError: `viewer` 不是 `MemberViewer`（還沒送任何事件）。
    """
    if not isinstance(viewer, MemberViewer):
        raise TypeError("問答要用提問的成員（MemberViewer）")
    run = _QaStream(viewer, database, setup, emit, client_left, on_answer)
    try:
        return run.run(question, scope)
    except Exception as error:
        log.error("問答串流出了非預期的錯", error_type=type(error).__name__)
        run.fail(ErrorCode.INTERNAL_ERROR)
        return None


# 檢索丟的錯 → `error` 事件的代碼。
_RETRIEVAL_ERRORS: dict[type[Exception], ErrorCode] = {
    SearchQuotaExhaustedError: ErrorCode.SEARCH_QUOTA_EXHAUSTED,
    SearchEmbeddingUnavailableError: ErrorCode.SEARCH_EMBEDDING_UNAVAILABLE,
    EmbeddingModelMismatchError: ErrorCode.SEARCH_EMBEDDING_UNAVAILABLE,
}


class _QaStream:
    """`stream_question` 的一題（記得送過什麼、瀏覽器還在不在、出處驗證到哪裡）。"""

    def __init__(
        self,
        viewer: MemberViewer,
        database: Database,
        setup: QaSetup,
        emit: QaEmit,
        client_left: QaClientLeft,
        on_answer: QaOnAnswer | None,
    ) -> None:
        self.viewer = viewer
        self.database = database
        self.setup = setup
        self._emit = emit
        self._client_left = client_left
        self.on_answer = on_answer
        self.connected = True
        self.route_sent = False
        self.citations: CitationFilter | None = None
        self.segments: list[QaTextSegment | QaCitationSegment] = []

    def still_connected(self) -> bool:
        """瀏覽器還在不在（看取消旗標；離開過就一直是 False）。"""
        if self.connected and self._client_left():
            self.connected = False
        return self.connected

    def left(self) -> bool:
        """`still_connected` 的反面（交給閘門當取消旗標）。"""
        return not self.still_connected()

    def send(self, payload: QaEventPayload) -> bool:
        """送一個事件；瀏覽器已經離開就不送、回 False。"""
        if self.still_connected() and not self._emit(payload):
            self.connected = False
        return self.connected

    def fail(self, code: ErrorCode) -> None:
        """送 `error`（之後不再送 `done`）。"""
        self.send(QaErrorEvent.for_code(code))

    def run(self, question: object, scope: MemberScope) -> QaCompleted | None:
        setup = self.setup
        if RetrievalScope(scope) is RetrievalScope.DEMO:
            raise ValueError("成員的問答不收 demo 範圍")
        if not self.send(QaStatusEvent(code="searching")):
            return None
        text = check_question(setup, question)
        facts = query_log_facts(text)

        # 先看預算：只檢索時什麼都不做（不檢索、不呼叫、不寫列）。
        now = setup.clock()
        if get_budget_status(SystemViewer(), self.database, setup.budget, now=now).retrieval_only:
            return self._retrieval_only(facts)

        try:
            candidates = _candidates(self.viewer, self.database, setup, text, scope, now)
        except tuple(_RETRIEVAL_ERRORS) as error:
            log.info("問答：檢索失敗", error_type=type(error).__name__, **facts)
            self.fail(_RETRIEVAL_ERRORS[type(error)])
            return None
        no_abstract = candidates.no_abstract

        if not candidates.papers:
            # 沒有可以送的論文：找不到，不呼叫問答模型。
            self._finished_log(QaRoute.NOT_FOUND, facts, called=False, candidates=candidates)
            answer = QaAnswer(
                route=QaRoute.NOT_FOUND,
                segments=(),
                dropped_citations=0,
                grounded=False,
                provenance=None,
            )
            if not self.send(QaRouteEvent(route=QaRoute.NOT_FOUND)):
                return None
            return self._done(QaCompleted(answer, None, None), no_abstract)

        references = {item.number: item.paper_id for item in candidates.references()}
        self.citations = CitationFilter(references)
        if not self.send(QaStatusEvent(code="composing")) or not self.still_connected():
            # 檢索完、交給閘門之前就離開：不建 run、不呼叫；照樣記一筆「問答：結束」（審查 O3）。
            self._finished_log(
                None,
                facts,
                called=False,
                candidates=candidates,
                reason=ErrorCode.QA_CLIENT_DISCONNECTED,
            )
            return None

        job = run_qa_answer_job(
            SystemViewer(),
            self.database,
            setup.provider,
            setup.gateway,
            text,
            candidates.papers,
            topic_keys=setup.topic_keys,
            budget_allows=BudgetGuard(self.database, setup.budget, setup.clock),
            on_step=self._on_step,
            client_left=self.left,
        )
        return self._after_job(job, candidates, facts)

    def _retrieval_only(self, facts: dict[str, object]) -> QaCompleted | None:
        log.info(
            "問答：結束", outcome=QaRoute.RETRIEVAL_ONLY.value, called=False, sent_papers=0, **facts
        )
        answer = QaAnswer(
            route=QaRoute.RETRIEVAL_ONLY,
            segments=(),
            dropped_citations=0,
            grounded=False,
            provenance=None,
        )
        if not self.send(QaRouteEvent(route=QaRoute.RETRIEVAL_ONLY)):
            return None
        return self._done(QaCompleted(answer, None, None), ())

    def _on_step(self, step: QaStep) -> bool:
        """閘門每收到一段就叫一次（在同一條執行緒、不開著交易）。回 False＝瀏覽器離開（沒有事件要送
        時也看取消旗標）。"""
        if not self.still_connected():
            return False
        decided = step.decided
        if decided is None or decided.route is None:
            return True
        if not self.route_sent:
            self.route_sent = True
            if not self.send(QaRouteEvent(route=decided.route, topic_key=decided.topic_key)):
                return False
        # 只有 `answer` 的字才送（解析器已經保證其他路由的 `text` 是空的；這裡再擋一次，審查 A4）。
        if decided.route is QaRoute.ANSWER and step.text:
            assert self.citations is not None
            self._send_pieces(self.citations.feed(step.text))
        return self.connected

    def _send_pieces(self, pieces: Sequence[CitationOutput]) -> None:
        for piece in pieces:
            if isinstance(piece, TextPiece):
                segment: QaTextSegment | QaCitationSegment = QaTextSegment(text=piece.text)
                if self.segments and isinstance(self.segments[-1], QaTextSegment):
                    merged = self.segments[-1].text + piece.text
                    self.segments[-1] = QaTextSegment(text=merged)
                else:
                    self.segments.append(segment)
            elif isinstance(piece, CitationPiece):
                segment = QaCitationSegment(number=piece.number, paper_id=piece.paper_id)
                self.segments.append(segment)
            else:
                continue  # 丟掉的出處：不送、不存（只計數）
            if not self.send(segment):
                return

    def _after_job(
        self, job: QaJobResult, candidates: QaCandidates, facts: dict[str, object]
    ) -> QaCompleted | None:
        sent = len(candidates.papers) if job.called else 0
        run = None
        if job.run_id is not None and job.model is not None and job.prompt_version is not None:
            run = QaProvenance(job.model, job.prompt_version, job.run_id)
        if job.outcome is QaJobOutcome.DEFERRED_BUDGET:
            # 查完預算到呼叫之間剛好用完：照只檢索處理（不帶清單，前端改呼叫搜尋）。
            return self._retrieval_only(facts)
        if job.outcome is not QaJobOutcome.SUCCEEDED:
            assert job.reason is not None
            self._finished_log(
                None, facts, called=job.called, candidates=candidates, sent=sent, reason=job.reason
            )
            if job.reason is not ErrorCode.QA_CLIENT_DISCONNECTED:
                self.fail(job.reason)
            return None
        assert job.parsed is not None
        assert job.parsed.route is not None
        assert run is not None
        route = job.parsed.route
        if not self.route_sent:
            # 第一行沒有換行就結束（例如只寫 `not_found`）：判定在 `finish` 才出來。
            self.route_sent = True
            if not self.send(QaRouteEvent(route=route, topic_key=job.parsed.topic_key)):
                return None
        dropped = 0
        if route is QaRoute.ANSWER:
            assert self.citations is not None
            self._send_pieces(self.citations.finish())
            dropped = self.citations.dropped
        grounded = route is QaRoute.ANSWER and any(
            isinstance(segment, QaCitationSegment) for segment in self.segments
        )
        provenance = Provenance(
            model=run.model,
            generated_at=self.setup.clock(),
            input_kind=InputKind.ABSTRACT,
            human_verified=False,
        )
        answer = QaAnswer(
            route=route if grounded or route is not QaRoute.ANSWER else QaRoute.NOT_FOUND,
            segments=tuple(self.segments) if grounded else (),
            dropped_citations=dropped,
            grounded=grounded,
            provenance=provenance,
            # 計數題導流帶的主題 key（解析器只在 `count_redirect`、清單內的 key 時給；Story 5.3）。
            topic_key=job.parsed.topic_key if route is QaRoute.COUNT_REDIRECT else None,
        )
        self._finished_log(
            answer.route,
            facts,
            called=True,
            candidates=candidates,
            sent=sent,
            dropped=dropped,
            grounded=grounded,
        )
        return self._done(QaCompleted(answer, run, job.cost_usd), candidates.no_abstract)

    def _done(
        self, completed: QaCompleted, no_abstract: Sequence[NoAbstractPaper]
    ) -> QaCompleted | None:
        """正常結束：先交給 `on_answer`（Story 5.3 存紀錄、加題數），再送 `done`（帶 `on_answer`
        回的剩餘題數）。瀏覽器已經離開（叫 `on_answer` 之前看取消旗標，審查 C3）就都不做、回 None；
        `done` 沒送出去也回 None（`on_answer` 已經叫過：照存、照扣，ADR-0072、ADR-0076）。

        「照存照扣」的分界：這裡最後一次看取消旗標時，伺服器還沒觀察到取消的那一刻（ADR-0076 第 6
        點；不代表瀏覽器已經收到什麼，審查 R2-L1）。之後才到的斷線一律當成「回答已經產生之後才
        離開」，照存照扣（ADR-0072）。要交出去的東西先組好、再看旗標（審查 C-H2），看完到叫
        `on_answer` 之間沒有別的步驟；這一小段不加鎖（審查 R-H1）：斷線本來就是非同步從網路到達，
        這一小段才到的離開和存紀錄時才到的離開，伺服器分不出來。"""
        items = tuple(
            QaNoAbstractItem(
                paper_id=paper.paper_id,
                cited_by_count=paper.cited_by_count,
                publication_year=paper.publication_year,
            )
            for paper in no_abstract
        )
        completed = replace(completed, no_abstract=items)
        if not self.still_connected():
            return None
        remaining = None if self.on_answer is None else self.on_answer(completed)
        answer = completed.answer
        delivered = self.send(
            QaDoneEvent(
                dropped_citations=answer.dropped_citations,
                grounded=answer.grounded,
                provenance=answer.provenance,
                no_abstract=items,
                remaining_questions=remaining,
            )
        )
        return completed if delivered else None

    def _finished_log(
        self,
        route: QaRoute | None,
        facts: dict[str, object],
        *,
        called: bool,
        candidates: QaCandidates,
        sent: int = 0,
        reason: ErrorCode | None = None,
        dropped: int = 0,
        grounded: bool = False,
    ) -> None:
        """「問答：結束」（代碼與數字；不記問題、回答、出處）。"""
        log.info(
            "問答：結束",
            outcome=route.value if route is not None else None,
            failure_reason=reason.value if reason is not None else None,
            called=called,
            sent_papers=sent,
            no_abstract_papers=len(candidates.no_abstract),
            blocked_papers=candidates.blocked_count,
            dropped_citations=dropped,
            grounded=grounded,
            client_left=not self.connected or reason is ErrorCode.QA_CLIENT_DISCONNECTED,
            **facts,
        )
