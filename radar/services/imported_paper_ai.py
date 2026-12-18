"""上傳的新論文馬上做 AI（Story 6.4c、ADR-0015「2026-12-18 補」）：工作 `process_imported_paper`。

`match_upload` 經外部查到、寫進資料庫而對到論文的那一項，交易完成之後排入
`process_imported_paper(upload_item_id)`（`radar/domain/jobs.py` 的說明寫了為什麼參數是上傳項目
ID）。這裡只做「照 `plan_for` 依序問既有的三個服務、再排入向量化」，**不另寫一套**：

1. 用系統身分讀那一項記的論文；項目不在、沒有論文、論文不在 → `NOT_FOUND`，安靜結束。
2. 手填書目（`origin = manual`）→ `MANUAL`，安靜結束：不呼叫任何模型、也不排向量化（手填書目在
   6.5a 才會出現，`match_upload` 不會為它排這個工作；這裡是第二道）。
3. 照 `plan_for` 的順序：中文重點 → 分類 → 研究模型，各自呼叫既有的 `run_zh_summary`、
   `run_classification`、`run_research_model`（互動呼叫，同一個閘門：放行、`BudgetGuard`、
   `should_run`、驗證、記帳都在閘門裡）。計畫說不做的那一項不呼叫服務（沒有摘要的只做分類；
   被排除的三項都不做）。要做的項目才建 provider（`open_provider`；三項都不做時不建、不需要金鑰）。
   計畫說要做、但閘門會略過或延後的（重複排入、別人先做過、熔斷）照樣先建：閘門要先拿到
   provider，而模型只准在閘門裡呼叫（`tests/arch/test_llm_gateway_rules.py`），這裡不能包一層
   「第一次呼叫才建」的替身（審查後 K15，見決定紀錄）。
   - 熔斷、這個工作的預算用完：閘門回 `deferred_budget`（不呼叫、不寫列），這一項就停在這裡，不丟
     例外；三項各自問（預算是分工作算的），熔斷時三項都一樣停。
   - 已經有結果、平常流程被拒收過、或每週的 Batch 正在做同一組鍵（`running`）：閘門回 `skipped`，
     不再付錢。所以重複排入、重試、和每週規劃同時跑都不會重複送。
   - 暫時性錯誤（逾時、限流、服務端錯誤）：閘門回 `transient_failure`（run 記成 failed）。其他兩項
     照做；最後如果還有重試（`final_attempt` 為假）就丟 `ImportedPaperRetryError` 讓工作層重試
     （做好的那幾項重試時被 `should_run` 略過）；重試用完就停下、不丟例外。
   - 其他例外（金鑰或模型設定錯、資料庫出錯、記帳後寫結果失敗）原樣往上丟，由工作層重試（次數有
     上限，`job_max_retries`）；記帳後才失敗的那一項下一次從存下的輸出接續、不再付錢（ADR-0030）。
   - 只有服務說「找不到論文」（`LookupError`）**而且**用系統身分再讀一次論文真的不在了，才當成
     處理期間被刪掉（`NOT_FOUND`）；論文還在（例如某一步丟 `KeyError`、`IndexError`，它們也是
     `LookupError`）就原樣往上丟，讓工作層重試、記帳後的那一項照樣接續。
4. 計畫說要做向量的（被排除的以外），排入既有的 `embed_papers`（沒有參數；排隊鎖讓同時最多一筆在
   排隊）：它照 `plan_for` 找出還沒有向量的論文（含這一篇）一批一批做，額度、放行、指紋都照它的
   規則。排入失敗只記警告：下一次每週更新排入的那一次會補做。

沒做完的（熔斷、預算、重試用完、排入失敗、worker 當掉而還沒存下輸出的）在每週規劃的前提都成立時
（`weekly_planning_enabled` 開著、每週更新有發佈、預算還有，見 ADR-0015「2026-12-18 補」第 7 點）由
每週更新之後的 Batch 規劃補：它對全部論文問一次「要不要跑」，做好的不會重做（ADR-0015「被拒收之後會
不會重跑」最後一點）。**例外**：已經存下模型輸出、只差寫結果的那一項（記帳後寫結果出錯而重試用完、
或 worker 在那之間被砍，sweep 收成 `llm_result_pending`）不歸每週規劃補，要等同一篇同一項再有一次
互動呼叫（`radar runs trial`）才接續、不再付錢。請求已送出但還沒記帳、沒存下輸出就當掉的那一次，
補做時會再送、再付（閘門本來的性質，ADR-0031）。

worker 的工作函式把這裡往上丟的非預期例外換成只帶錯誤類別的例外（Procrastinate 會把例外和工作參數
記在同一行，資料庫例外的 DETAIL 可能帶論文 ID）；這裡照樣原樣往上丟。

**送出去的只有資料庫裡的書目**：閘門從論文的資料列推出輸入（OpenAlex 的標題與摘要、或 Crossref 的
標題，照 `domain/policy.py` 的放行規則）；上傳的 PDF 的內文、檔名、讀出的標題都不在論文的資料列裡，
這裡也不讀上傳項目的那幾欄。

日誌只記上傳項目 ID 與工作代碼、原因代碼，不記論文 ID、標題、DOI、上傳者；做了幾項、各是什麼結果
也不記（「全部略過」與「全部新做」看得出這篇之前有沒有人處理過）。
"""

import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from typing import Final

import structlog

from radar.domain.ai_outputs import CallMode, GatewayConfig, LlmTask
from radar.domain.budget import BudgetConfig
from radar.domain.context_values import ContextValues
from radar.domain.jobs import EMBED_PAPERS, Enqueue
from radar.domain.papers import PaperOrigin
from radar.domain.permissions import Action, require
from radar.domain.processing import ProcessingPlan, ProcessingTask, plan_for
from radar.domain.taxonomy import Taxonomy
from radar.domain.validators.zh_summary import ZhSummaryRules
from radar.domain.viewer import SystemViewer, Viewer
from radar.ports import LlmProvider
from radar.repo.db import Database
from radar.repo.papers import find_paper_processing_facts
from radar.repo.uploads import find_upload_item
from radar.services.classification import run_classification
from radar.services.llm_gateway import GatewayOutcome, GatewayResult
from radar.services.research_model import run_research_model
from radar.services.zh_summary import run_zh_summary

log = structlog.get_logger(__name__)

# `plan_for` 的順序（ADR-0015「哪一種論文做哪些處理」那張表的欄）。
LLM_TASKS: Final = (LlmTask.ZH_SUMMARY, LlmTask.CLASSIFY, LlmTask.EXTRACT_MODEL)


@dataclass(frozen=True)
class ImportedPaperAiSetup:
    """這個工作要的設定（worker 每次執行讀檔組好；不含 provider）。

    Raises:
        ValueError: `gateway.call_mode` 不是互動（使用者觸發的走互動呼叫，ADR-0015）。
    """

    gateway: GatewayConfig
    budget: BudgetConfig
    zh_summary_rules: ZhSummaryRules
    taxonomy: Taxonomy
    context_values: ContextValues

    def __post_init__(self) -> None:
        if self.gateway.call_mode is not CallMode.INTERACTIVE:
            raise ValueError("上傳的新論文一律走互動呼叫")


class ImportedPaperOutcome(StrEnum):
    """`process_imported_paper` 的結果（給工作與測試看；日誌只記這個）。"""

    PROCESSED = "processed"  # 照計畫問過閘門（每一項的結果在 `ImportedPaperRun.tasks`）
    NOT_FOUND = "not_found"  # 項目不在、沒有記論文，或論文不在
    MANUAL = "manual"  # 手填書目：什麼都不做


@dataclass(frozen=True)
class ImportedPaperRun:
    """一次 `process_imported_paper` 的結果。

    - `tasks`：真的交給閘門的那幾項（工作, 閘門的結果），照 `plan_for` 的順序；計畫說不做的不在
      裡面。
    - `embed_queued`：這一次有沒有排入（或已經在排隊）`embed_papers`。
    - `gave_up`：有暫時性失敗、而這是最後一次（沒有丟例外、留給每週規劃）。
    """

    outcome: ImportedPaperOutcome
    tasks: tuple[tuple[LlmTask, GatewayOutcome], ...] = ()
    embed_queued: bool = False
    gave_up: bool = False


class ImportedPaperRetryError(Exception):
    """有一項是暫時性失敗、工作層還會重試：丟它讓 Procrastinate 照重試策略再排一次。訊息只有工作
    代碼（不帶論文或上傳者）。"""

    def __init__(self, tasks: tuple[LlmTask, ...]) -> None:
        self.tasks = tasks
        names = "、".join(task.value for task in tasks)
        super().__init__(f"上傳的新論文 AI 暫時性失敗（{names}），工作層重試")


def process_imported_paper(
    actor: Viewer,
    database: Database,
    open_provider: Callable[[], LlmProvider],
    setup: ImportedPaperAiSetup,
    enqueue: Enqueue,
    item_id: uuid.UUID,
    *,
    clock: Callable[[], datetime],
    final_attempt: bool = True,
) -> ImportedPaperRun:
    """做一篇上傳的新論文的 AI（見模組說明）。`open_provider` 在計畫要做的第一項交給閘門之前呼叫
    一次（之後閘門可能略過或延後，那時也已經建了；計畫三項都不做時不呼叫，見模組說明第 3 點）；
    `clock` 給預算檢查算台北月份；`final_attempt` 是工作層傳的「這是不是最後一次」。

    Raises:
        PermissionDeniedError: `actor` 不是系統工作（不碰資料庫）。
        ImportedPaperRetryError: 有暫時性失敗、還有重試。
        其他：`open_provider` 與三個服務丟的例外原樣往上丟（見模組說明第 3 點）。
    """
    require(actor, Action.RUN_AI_JOBS, None)
    system = SystemViewer()
    with database.transaction() as connection:
        item = find_upload_item(system, connection, item_id)
        paper_id = None if item is None else item.paper_id
        facts = (
            None if paper_id is None else find_paper_processing_facts(system, connection, paper_id)
        )
    if paper_id is None or facts is None:
        log.info("上傳的新論文：沒有要處理的論文，不做", upload_item_id=str(item_id))
        return ImportedPaperRun(ImportedPaperOutcome.NOT_FOUND)
    if PaperOrigin(facts.origin) is PaperOrigin.MANUAL:
        log.info("上傳的新論文：手填書目不做 AI", upload_item_id=str(item_id))
        return ImportedPaperRun(ImportedPaperOutcome.MANUAL)
    plan = plan_for(facts)
    try:
        tasks = _run_llm_tasks(database, open_provider, setup, plan, paper_id, clock=clock)
    except LookupError:
        # 服務讀不到論文（處理期間被刪掉）才和一開始就不在一樣；論文還在就是別的錯
        # （`KeyError` 這類也是 `LookupError`），原樣往上丟（見模組說明第 3 點）。
        if _paper_exists(database, paper_id):
            raise
        log.info("上傳的新論文：論文在處理期間不見了，不做", upload_item_id=str(item_id))
        return ImportedPaperRun(ImportedPaperOutcome.NOT_FOUND)
    embed_queued = plan.for_task(ProcessingTask.EMBED).runs and _queue_embedding(enqueue, item_id)
    transient = tuple(
        task for task, outcome in tasks if outcome is GatewayOutcome.TRANSIENT_FAILURE
    )
    if transient and not final_attempt:
        log.warning(
            "上傳的新論文：AI 暫時性失敗，工作層重試",
            upload_item_id=str(item_id),
            tasks=[task.value for task in transient],
        )
        raise ImportedPaperRetryError(transient)
    if transient:
        log.warning(
            "上傳的新論文：AI 暫時性失敗、重試用完，留給每週規劃",
            upload_item_id=str(item_id),
            tasks=[task.value for task in transient],
        )
    log.info("上傳的新論文：AI 處理問過閘門", upload_item_id=str(item_id))
    return ImportedPaperRun(
        ImportedPaperOutcome.PROCESSED,
        tasks=tasks,
        embed_queued=embed_queued,
        gave_up=bool(transient),
    )


def _run_llm_tasks(
    database: Database,
    open_provider: Callable[[], LlmProvider],
    setup: ImportedPaperAiSetup,
    plan: ProcessingPlan,
    paper_id: uuid.UUID,
    *,
    clock: Callable[[], datetime],
) -> tuple[tuple[LlmTask, GatewayOutcome], ...]:
    """照 `plan_for` 的順序把要做的項目交給既有的服務；回（工作, 閘門的結果）。"""
    actor = SystemViewer()
    provider: LlmProvider | None = None
    done: list[tuple[LlmTask, GatewayOutcome]] = []
    for task in LLM_TASKS:
        if not plan.for_task(ProcessingTask(task.value)).runs:
            continue
        if provider is None:
            provider = open_provider()
        result = _call_service(actor, database, provider, setup, task, paper_id, clock=clock)
        # 服務讀到的計畫和這裡的不一樣（處理期間摘要被移除）時，服務自己判斷不做、不交給閘門。
        if result is not None:
            done.append((task, result.outcome))
    return tuple(done)


def _paper_exists(database: Database, paper_id: uuid.UUID) -> bool:
    with database.transaction() as connection:
        return find_paper_processing_facts(SystemViewer(), connection, paper_id) is not None


def _call_service(
    actor: SystemViewer,
    database: Database,
    provider: LlmProvider,
    setup: ImportedPaperAiSetup,
    task: LlmTask,
    paper_id: uuid.UUID,
    *,
    clock: Callable[[], datetime],
) -> GatewayResult | None:
    if task is LlmTask.ZH_SUMMARY:
        return run_zh_summary(
            actor,
            database,
            provider,
            setup.gateway,
            setup.budget,
            setup.zh_summary_rules,
            paper_id,
            clock=clock,
        ).result
    if task is LlmTask.CLASSIFY:
        return run_classification(
            actor,
            database,
            provider,
            setup.gateway,
            setup.budget,
            setup.taxonomy,
            paper_id,
            clock=clock,
        ).result
    if task is LlmTask.EXTRACT_MODEL:
        return run_research_model(
            actor,
            database,
            provider,
            setup.gateway,
            setup.budget,
            setup.context_values,
            paper_id,
            clock=clock,
        ).result
    raise ValueError(f"{task.value} 不是上傳論文要做的工作")


def _queue_embedding(enqueue: Enqueue, item_id: uuid.UUID) -> bool:
    """排入 `embed_papers`；失敗只記警告（下一次每週更新排入的那一次補做）。回有沒有排上（已經在
    排隊也算）。"""
    error_type: str | None = None
    try:
        enqueue(EMBED_PAPERS, {})
    except Exception as exc:
        error_type = type(exc).__name__
    if error_type is not None:
        log.warning(
            "上傳的新論文：排入向量化失敗，留給下一次每週更新",
            upload_item_id=str(item_id),
            error_type=error_type,
        )
        return False
    return True
