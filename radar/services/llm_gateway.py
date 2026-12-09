"""LLM 閘門（AD-8、ADR-0009、ADR-0030）：全專案唯一呼叫 `LlmProvider` 的地方。

`run_llm_job` 每次照固定順序走，前一步擋下時後面的步驟都不做、不寫任何列：

1. 從資料列推出要送的文字與來源（`build_llm_input`），每段經 `clear_for_cloud` 放行
   → 沒有輸入 `NO_INPUT`；放行擋下 `BLOCKED`（帶原因代碼）。
2. 預算檢查（`budget_allows`；正式程式一律傳 `services/budget.py` 的 `BudgetGuard(...)`，
   `tests/arch/test_budget_guard_wiring.py` 守；測試可以傳 lambda）→ 不准時只接續同一組鍵的
   `llm_result_pending` run（不呼叫模型、不再記帳），沒有就 `DEFERRED_BUDGET`：不讀 prompt、
   不寫任何列、不呼叫模型、不算失敗。讀帳本失敗或時鐘沒有時區時例外原樣丟出（不呼叫模型）。
3. 讀 prompt（`prompts/<工作>/v<N>.md`；policy 核對 domain 寫死的雜湊登記才放行）、算
   `input_sha256`、組 `LlmRequest`。
4. 離線保守估計輸入 token；超過 `max_input_tokens` 而且工作沒允許 → `TOO_LARGE`。
   呼叫端帶了 `confirmed_key`（試跑確認過的鍵，Story 2.10）而這次算出的 `RunKey` 不一樣（輸入、
   prompt 版本或模型在確認後變了）→ 丟 `ConfirmedRequestChangedError`，還沒寫任何列、不呼叫模型。
   鍵是從這次真的要送的內容算的，所以核對過就保證送出的就是確認時的那份。呼叫端帶
   `call_allowed=False`（試跑確認時這一項是接續或略過，Story 2.11 確認審查 D1）時，第 5 步只接續、
   不新增 run（沒有可接續的就 `SKIPPED`），一定不呼叫模型。
5. 取得執行資格的短交易：（看摘要時先拿摘要來源的共用鎖，Story 2.12 審查後）advisory lock
   →（看摘要時重讀論文，目前摘要已經不是這個來源或不再放行就 `INPUT_CHANGED`）→ 再問一次
   `should_run`（有 `active`、平常流程的 `rejected` 或 `running` 就 `SKIPPED`）→ 有
   `llm_result_pending` 的 run 就改回 `running` 接續，否則新增 `running` 的 `derivation_run`
   （部分唯一索引兜底），立刻 commit。評估（帶 `eval_run_id`）不問 `should_run`、不受 running
   索引限制；同一個 `eval_run_id` 已經有 `running` 時 `SKIPPED`，也只接續同一個 `eval_run_id`
   的 run。管理者確認過的重跑（`retry_of`，只准 `services/run_retry.py` 傳，Story 2.12）：只在
   「這組鍵最新的一列平常流程表頭就是 `retry_of`、而且仍是 `rejected`」時放行（查不到任何表頭也
   略過），`active` 照樣 `SKIPPED`；新增的 run 記下送出時用的摘要來源，接續遷移前沒記來源的 run
   時同一句補上。
6. 呼叫模型（不開著交易；接續時跳過 6、7）。暫時性錯誤 → run `failed`、`TRANSIENT_FAILURE`；
   設定錯 → run `failed` 後原樣丟出。
7. 自己的短交易記 `llm_call`（有 usage 才記；費用由 `domain/pricing.py` 算），連同模型回的文字
   或呼叫當下的拒收原因（`SavedLlmOutput`）一起存。
8. Pydantic 驗格式 → domain 驗證（工作的驗證函式）→ 確認輸出存得進資料庫；任何一步不過都是
   拒收（`rejected`＋原因代碼），不重試。
9. `services/ai_results.py` 鎖摘要來源（共用）與論文列、核對後寫入（另一個短交易）；摘要來源已經
   不是這篇的目前摘要時不寫表頭、回 `INPUT_CHANGED`（帳照記，run 改 failed）。

記帳之後（8、9）出非預期的錯（驗證函式丟了 `OutputRejectedError` 以外的例外、寫入的交易失敗）
時，帳照記，run 改成 `failed`（`llm_result_pending`），例外原樣丟出；下一次同一組鍵從存下的輸出
接續 8、9，不再呼叫模型、不再記帳（ADR-0030）。`run_llm_job` 只收互動呼叫。

Batch（Story 2.9、ADR-0041）共用第 1、3、4 步（`prepare_llm_request`）與第 5 步的鎖內邏輯
（`claim_batch_run`：在 `services/llm_batches.py` 開的交易裡新增 `call_mode='batch'` 的 run；
有可接續的 `llm_result_pending` 時不新增，留給互動接續）；送出只經 `send_llm_batch`（唯一呼叫
`provider.submit_batch` 的地方）。批次的狀態轉移與預算預留在 `services/llm_batches.py`。

Batch 結果（Story 2.11、ADR-0043）：查狀態只經 `fetch_llm_batch`、下載結果只經
`iter_llm_batch_results`；一項結果的匯入是 `import_llm_batch_result`（每步自己的短交易，不開著交易
呼叫供應商）：

1. `succeeded` → `interpret_message`（看 run 的 prompt 版本有沒有 schema）→ 文字，或拒收代碼
   （拒答、截斷、格式不對、文字存不進資料庫）；`malformed`（訊息形狀不對）
   → `llm_malformed_response`。
2. 鎖住批次列（`FOR SHARE`）再鎖 run：run 已經不是 `running` → `ALREADY_DONE`、什麼都不寫；
   批次已經不是 `ended` 或供應商 batch ID 不是這次下載的 → 丟 `BatchImportStoppedError`、什麼都
   不寫（審查後）。有 usage 就記帳（`create_batch_llm_call`：同一筆 run 已有 Batch 帳就不再記；
   五折價；`created_at` 是匯入時間）。
3. 用**現在的**論文內容與設定版本重算輸入指紋，對不上（或沒有輸入了）→ run `failed`
   （`batch_input_changed`）、不寫表頭。
4. 有文字就用 run 的 prompt 版本驗證（Pydantic → domain 驗證 → 存得進資料庫），不過就是拒收。
   驗證丟了非預期的例外 → run 改 `failed`（有帳所以是 `llm_result_pending`，留給互動接續）、
   回 `ERROR`；`BaseException` 原樣往上丟（run 留 `running`，重跑接著做，帳不會重記）。
5. 經 `ai_results.record_batch_llm_result` 寫表頭（run 已經不是 `running` 時不寫）。

`errored` 的 `invalid_request_error` 直接寫 `rejected`（`llm_invalid_request`，不記帳、不看輸入）；
其他 `errored`、`canceled`、`expired`、整行讀不懂（`unreadable`）→ run `failed`（各自的代碼）。
每一個寫入交易（記帳、改 run、寫表頭、出錯後的收尾）都先鎖批次列、核對同一個條件，批次被改走就
不寫（第 2 步的規則）。

不屬於論文、文字進文字出的工作（epic-4g、ADR-0068；目前只有 `query_translate`）走
`run_paperless_text_job`，順序和上面一樣、只是沒有論文與表頭：

1. 輸入只有呼叫端給的一段使用者文字，包成 `<document type="query">`、來源固定 `user_query`、經
   `clear_for_cloud` 放行 → 擋下 `BLOCKED`（帶原因代碼）。
2. 預算（`budget_allows`；正式程式一律傳 `BudgetGuard(...)`，
   `tests/arch/test_paperless_budget_guard_wiring.py` 守）→ 不准 `DEFERRED_BUDGET`：不讀 prompt、
   不寫任何列。
3. 讀 prompt（雜湊登記）、算 `input_sha256`（`domain/fingerprints.input_sha256`，同 ADR-0030
   決定 5）、組 `LlmRequest`（不給工具）。
4. 估輸入 token，超過上限 `TOO_LARGE`。呼叫端給了截止時間（`deadline`，`time.monotonic()` 的值）
   而這時已經過了 → `NOT_STARTED`（不寫列、不呼叫）。
5. 建 `running` 的 `derivation_run`（`paper_id` 空、`input_kind` 是 `query`；沒有 `RunKey`、不拿
   advisory lock、不問 `should_run`），立刻 commit。建完再看一次截止時間，過了 → run `failed`
   （`query_translate_not_started`）、不呼叫。
6. 呼叫模型（不開著交易），收到回應那一刻記下時間（第 8 步判斷晚不晚用它）。暫時性錯誤、
   設定錯 → run `failed`（各自的代碼）、回 `FAILED`（不丟出：呼叫端照原文繼續）。拒答、截斷等
   → 記帳（存拒收原因）、run `failed`。
7. 記 `llm_call`（和 `run_llm_job` 同一個 `_record_call`：存輸出文字、原始回應，ADR-0030 決定 14）。
8. 收到回應時已過截止時間 → run `failed`（`query_translate_late`，帳照記）；文字存不進資料庫或
   `validate_output` 不過 → run `failed`（原因代碼）；都過 → run `succeeded`、回驗過的文字。
   不寫任何 AI 結果表。
呼叫之後出非預期的錯（記帳、驗證、改 run 的交易失敗等）：run 改 `failed`（`llm_gateway_error`；
不記 `llm_result_pending`，沒有東西會接續這種 run），回 `FAILED` 並保留「呼叫過」與已記帳的費用，
不丟出（呼叫端照原文繼續；評估的統計不少算）。provider 丟的非預期錯誤照 `run_llm_job` 原樣丟出。

問答（Story 5.1、ADR-0071；工作 `qa_answer`）走另一個入口 `run_qa_answer_job`：順序同上，
差在輸入是很多塊（每篇的摘要、通過核對的假設原句、問題，逐塊放行）、解析第一行的路由標記
（`domain/qa.parse_qa_output`），以及 **`llm_call` 不存輸出與原始回應**（AD-13、ADR-0006）。
不沿用 `run_paperless_text_job`：它只收一段使用者文字、會存輸出、錯誤代碼是翻譯的（ADR-0071）。

預算檢查是「呼叫前看帳本＋尚未結束的 Batch 預留」（ADR-0041），帳在第 7 步才記，所以同時在途的
呼叫彼此看不到（熔斷線與每個功能預算都一樣）：超支上限＝同時在途的呼叫數（worker 與所有呼叫閘門的
CLI 等行程加起來）× 單次最大費用（約 0.042 美元；只在帳都記得進去、沒有工作打開
`allow_over_input_limit` 時成立，ADR-0031 決定 6）。Anthropic workspace 的每月上限是第二道。
"""

import time
import uuid
from collections.abc import Callable, Generator, Iterator, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import timedelta
from decimal import Decimal
from enum import StrEnum
from typing import Any

import structlog
from pydantic import BaseModel, ValidationError

from radar.domain.ai_outputs import (
    EXTRACTION_SCHEMA_VERSION,
    HEADER_TABLES,
    PAPERLESS_TASKS,
    CallMode,
    DocumentType,
    GatewayConfig,
    InputKind,
    LlmInput,
    LlmInputBlock,
    LlmTask,
    NewDerivationRun,
    NewLlmCall,
    NewPaperlessRun,
    NoLlmInputError,
    OutputLang,
    OutputRejectedError,
    PaperLlmSource,
    ResultStatus,
    RunKey,
    RunStatus,
    SavedLlmOutput,
    abstract_source_usable,
    build_llm_input,
    check_output_storable,
    is_storable_json,
    wrap_document,
)
from radar.domain.context_values import ContextValues
from radar.domain.errors import ErrorCode
from radar.domain.fingerprints import abstract_source_lock_key, input_sha256, run_lock_key
from radar.domain.llm import (
    TRUNCATED_STOP_REASONS,
    LlmBatchRequest,
    LlmBatchResult,
    LlmBatchResultKind,
    LlmBatchStatus,
    LlmConfigurationError,
    LlmError,
    LlmRejectedError,
    LlmRequest,
    LlmResult,
    LlmStreamEvent,
    LlmStreamFinished,
    LlmStreamOpened,
    LlmStreamStarted,
    LlmStreamText,
    LlmStreamUsage,
    LlmTransientError,
    LlmUsage,
    frozen_schema_json,
    interpret_message,
    system_prompt,
)
from radar.domain.llm_batches import BatchImportStoppedError, BatchItemOutcome, BatchItemRun
from radar.domain.permissions import Action, require
from radar.domain.policy import (
    CloudClearanceError,
    CloudSafeText,
    ContentSource,
    clear_for_cloud,
    cloud_text,
)
from radar.domain.pricing import estimate_input_tokens, llm_call_cost
from radar.domain.prompts import PromptIntegrityError
from radar.domain.qa import (
    QaOutputParser,
    QaPaper,
    QaParse,
    QaRoute,
    QaStep,
    build_qa_blocks,
    parse_qa_output,
)
from radar.domain.taxonomy import Taxonomy
from radar.domain.validators.research_model import ResearchModelValidator
from radar.domain.viewer import SystemViewer, Viewer
from radar.ports import LlmProvider
from radar.repo.ai_outputs import find_blocking_ai_result, find_latest_ai_result
from radar.repo.db import Database, DbConnection
from radar.repo.llm_batches import find_batch_submission_importing
from radar.repo.llm_ledger import (
    create_batch_llm_call,
    create_derivation_run,
    create_llm_call,
    create_paperless_derivation_run,
    find_derivation_run,
    find_llm_call_output,
    find_resumable_derivation_run_id,
    find_running_derivation_run_id,
    update_derivation_run_failed,
    update_derivation_run_failed_or_pending,
    update_derivation_run_resumed,
    update_derivation_run_succeeded,
    update_expired_derivation_runs,
)
from radar.repo.papers import find_paper_llm_source
from radar.services.ai_results import (
    AbstractSourceChangedError,
    NotRecorded,
    ResultTargetNotFoundError,
    record_batch_llm_result,
    record_llm_result,
)
from radar.services.prompt_loader import LoadedPrompt, current_prompt_version, load_prompt

# `GatewayConfig` 定義在 domain（bootstrap 不能 import services），從這裡也拿得到。
__all__ = [
    "BatchClaim",
    "BatchClaimOutcome",
    "ConfirmedRequestChangedError",
    "GatewayConfig",
    "GatewayOutcome",
    "GatewayResult",
    "LlmJob",
    "OutputValidator",
    "PreparedLlmRequest",
    "QaJobOutcome",
    "QaJobResult",
    "TextJobOutcome",
    "TextJobResult",
    "claim_batch_run",
    "expire_stale_runs",
    "fetch_llm_batch",
    "import_llm_batch_result",
    "iter_llm_batch_results",
    "prepare_llm_request",
    "run_llm_job",
    "run_paperless_text_job",
    "run_qa_answer_job",
    "send_llm_batch",
]

log = structlog.get_logger(__name__)

# 工作的 domain 驗證：收 Pydantic 驗過的輸出（沒有 schema 時是文字）與送出的輸入；
# 不通過丟 `OutputRejectedError(原因代碼)`。
type OutputValidator = Callable[[BaseModel | str, LlmInput], None]


class GatewayOutcome(StrEnum):
    """`run_llm_job` 的結果。前四個寫了表頭；其餘沒有寫表頭。"""

    ACTIVE = "active"
    CANDIDATE = "candidate"
    SUPERSEDED = "superseded"
    REJECTED = "rejected"
    SKIPPED = "skipped"  # should_run 說不用跑（已有結果、平常流程的 rejected 或 running）
    BLOCKED = "blocked"  # 放行擋下
    NO_INPUT = "no_input"  # 沒有這種 input_kind 要的內容
    DEFERRED_BUDGET = "deferred_budget"  # 預算不准
    TOO_LARGE = "too_large"  # 預估輸入超過上限
    TRANSIENT_FAILURE = "transient_failure"  # 逾時、限流、服務端錯誤、連線錯誤：下一次可以再跑
    # 摘要來源鎖裡核對：送出時用的摘要已經不是這篇的目前摘要（被移除、換成別的來源）或不再放行
    # （Story 2.12 審查後）。取得資格時發現就不建 run、不呼叫；寫表頭前發現就不寫表頭、run 改
    # failed（`abstract_source_changed`），帳照記。
    INPUT_CHANGED = "input_changed"


class ConfirmedRequestChangedError(Exception):
    """這次算出的 `RunKey` 和呼叫端確認過的（`confirmed_key`）不一樣：輸入、prompt 版本或模型在
    確認後變了。丟出時還沒寫任何列、沒有呼叫模型（Story 2.10、ADR-0042）。"""

    def __init__(self, confirmed: RunKey, current: RunKey) -> None:
        super().__init__("輸入在確認後變了，沒有呼叫模型")
        self.confirmed = confirmed
        self.current = current


_RESULT_OUTCOME = {
    ResultStatus.ACTIVE: GatewayOutcome.ACTIVE,
    ResultStatus.CANDIDATE: GatewayOutcome.CANDIDATE,
    ResultStatus.SUPERSEDED: GatewayOutcome.SUPERSEDED,
    ResultStatus.REJECTED: GatewayOutcome.REJECTED,
}


@dataclass(frozen=True)
class LlmJob:
    """一件 LLM 工作：哪篇論文、哪個工作、看標題還是摘要。呼叫端不能給文字或來源。

    - `lang`：產出的語言（寫進表頭）。
    - `validate_output`：這個工作的 domain 驗證（2.4～2.6 各自提供）；None 表示不另外驗。
    - `taxonomy_version`／`context_values_version`：`classify`／`extract_model` 一定要帶，其他不得帶
      （算進 `input_sha256`）。
    - `taxonomy`：這個行程載入的分類表。`classify` 一定要帶、其他不得帶；`taxonomy_version` 要等於
      它的版本。寫入時當「現在的分類表」：核對晚到結果的版本，並把輸出正規化成標籤（ADR-0033）。
    - `context_values`：這個行程載入的情境值清單。`extract_model` 一定要帶、其他不得帶；
      `context_values_version` 要等於它的版本。寫入時當「現在的情境值清單」：核對晚到結果的版本，
      並把輸出驗證、正規化成研究模型的內容（ADR-0034）。
    兩者都在建構時就擋：少了設定的工作到寫入才會失敗，那時模型已經呼叫、帳已經記了，接續也會
    一直失敗。

    Raises:
        ValueError: `classify` 沒帶分類表、`extract_model` 沒帶情境值清單或 domain 驗證、別的工作
            帶了它們，或版本和帶的分類表、情境值清單不一樣。
    """

    paper_id: uuid.UUID
    task: LlmTask
    input_kind: InputKind
    lang: OutputLang
    validate_output: OutputValidator | None = None
    taxonomy_version: str | None = None
    context_values_version: str | None = None
    taxonomy: Taxonomy | None = None
    context_values: ContextValues | None = None

    def __post_init__(self) -> None:
        task = LlmTask(self.task)
        is_classify = task is LlmTask.CLASSIFY
        if self.taxonomy is None:
            if is_classify:
                raise ValueError("classify 一定要帶分類表（taxonomy），不然付了錢也寫不進結果")
        elif not is_classify:
            raise ValueError("只有 classify 能帶分類表")
        elif self.taxonomy_version != self.taxonomy.version_label:
            raise ValueError("taxonomy_version 要等於分類表的版本")
        is_extract = task is LlmTask.EXTRACT_MODEL
        if self.context_values is None:
            if is_extract:
                raise ValueError(
                    "extract_model 一定要帶情境值清單（context_values），不然付了錢也寫不進結果"
                )
        elif not is_extract:
            raise ValueError("只有 extract_model 能帶情境值清單")
        elif self.context_values_version != self.context_values.version_label:
            raise ValueError("context_values_version 要等於情境值清單的版本")
        elif not (
            isinstance(self.validate_output, ResearchModelValidator)
            and self.validate_output.context_values == self.context_values
        ):
            # 沒有（或拿別份清單的）domain 驗證時，不合格的輸出到寫入（`validate_research_model`，
            # 用的是 `context_values`）才被發現，那時錢已經付了、交易退回，之後每次接續都會再失敗。
            raise ValueError(
                "extract_model 一定要帶用同一份情境值清單的 domain 驗證（ResearchModelValidator）"
            )


@dataclass(frozen=True)
class GatewayResult:
    """一次 `run_llm_job` 的結果。

    - `run_id`：有寫 `derivation_run` 時才有。
    - `reason`：擋下、拒收或暫時性失敗的原因代碼。
    - `output`：通過驗證的輸出（Pydantic 模型；沒有 schema 時是文字），只有寫成 `active`／
      `candidate`／`superseded` 時有。
    - `cost_usd`：這一次有記 `llm_call` 時的費用（接續時沒有新記帳，是 None）。
    - `resumed`：這一次是從存下的輸出接續（沒有呼叫模型）。
    """

    outcome: GatewayOutcome
    run_id: uuid.UUID | None = None
    reason: ErrorCode | None = None
    output: BaseModel | str | None = None
    cost_usd: Decimal | None = None
    resumed: bool = False


@dataclass(frozen=True)
class _Claim:
    """取得的執行資格：`saved` 有值代表接續（不呼叫模型）。"""

    run_id: uuid.UUID
    saved: SavedLlmOutput | None


@dataclass(frozen=True)
class PreparedLlmRequest:
    """放行、算過指紋、組好也檢查過大小的請求（`prepare_llm_request` 回的；互動與 Batch 共用）。

    - `key`：這次的 `RunKey`（Batch 送出前重建時拿來核對）。
    - `estimated_input_tokens`：離線保守估計的輸入 token（含系統提示與凍結 schema；Batch 預留用）。
    """

    job: LlmJob
    prompt: LoadedPrompt
    llm_input: LlmInput
    key: RunKey
    request: LlmRequest
    estimated_input_tokens: int


class BatchClaimOutcome(StrEnum):
    """`claim_batch_run` 的結果。"""

    CLAIMED = "claimed"  # 新增了 call_mode='batch' 的 running run
    SKIPPED = "skipped"  # should_run 說不用跑（已有 running、active 或平常流程的 rejected）
    RESUMABLE = "resumable"  # 有可接續的 llm_result_pending：留給互動接續，不新增
    # 摘要來源鎖裡核對：這篇的目前摘要已經不是送出要用的來源、或不再放行（不新增、不接續）
    INPUT_CHANGED = "input_changed"


@dataclass(frozen=True)
class BatchClaim:
    """一次 `claim_batch_run` 的結果：`run_id` 只有 `CLAIMED` 時有。"""

    outcome: BatchClaimOutcome
    run_id: uuid.UUID | None = None


def run_llm_job(
    actor: Viewer,
    database: Database,
    provider: LlmProvider,
    config: GatewayConfig,
    job: LlmJob,
    *,
    budget_allows: Callable[[LlmTask], bool],
    eval_run_id: uuid.UUID | None = None,
    confirmed_key: RunKey | None = None,
    call_allowed: bool = True,
    retry_of: uuid.UUID | None = None,
) -> GatewayResult:
    """照 AD-8 的固定步驟跑一件 LLM 工作（見模組說明）。`confirmed_key` 有值時，這次算出的
    `RunKey` 要和它一樣才往下（第 4 步之後、取得執行資格之前核對）。`call_allowed` 是 False 時
    （試跑確認時這一項是接續或略過，Story 2.11 確認審查 D1）第 5 步只接續、不新增 run，所以一定
    不會呼叫模型；沒有可接續的就 `SKIPPED`。`retry_of` 是管理者確認要重跑的那一列 `rejected` 表頭的
    id（`radar runs retry`，Story 2.12；只准 `services/run_retry.py` 傳，
    `tests/arch/test_retry_wiring.py` 守）：鎖內它還是這組鍵最新的平常流程表頭才放行。

    Raises:
        PermissionDeniedError: `actor` 不是系統工作（不碰資料庫）。
        ValueError: 工作沒有表頭表（2.2 只支援 `zh_summary`、`classify`、`extract_model`）、
            分類表／情境值清單版本帶錯、`config.call_mode` 不是互動（Batch 還不支援），或
            `eval_run_id` 與 `retry_of` 一起帶（都不碰資料庫）。
        LookupError: 論文不存在。
        PromptIntegrityError, PromptFormatError: prompt 檔或登記不對（還沒寫任何列）。
        ConfirmedRequestChangedError: 帶了 `confirmed_key` 而這次的鍵不一樣（還沒寫任何列、
            沒有呼叫模型）。
        LlmConfigurationError: 金鑰、權限或模型設定不對（run 已改成 `failed`）。
        ValueError: 預算檢查的時鐘回了沒有時區的時間（`BudgetGuard`；還沒呼叫模型、沒寫任何列）。
        Exception: 預算檢查讀帳本時的資料庫錯誤原樣丟出（fail closed：不呼叫模型、不回
            `DEFERRED_BUDGET`，由工作層重試）。
        Exception: 記帳後驗證或寫結果失敗（帳照記，run 盡量改成 `failed`／`llm_result_pending`，
            下一次接續），原樣往上丟。
    """
    require(actor, Action.RUN_AI_JOBS, None)
    if config.call_mode is not CallMode.INTERACTIVE:
        # Batch 的計價（五折）與生命週期（不受 sweep 時限、跟著批次結果走）要等真正的 Batch
        # 流程；現在這個入口是同步呼叫，照 Batch 記帳會少記一半（ADR-0030）。
        raise ValueError("閘門目前只支援互動呼叫；Batch 走 services/llm_batches.py")
    task = LlmTask(job.task)
    if task not in HEADER_TABLES:
        raise ValueError(f"{task.value} 還沒有表頭表，閘門不支援（2.2 只支援有表頭的工作）")
    if eval_run_id is not None and retry_of is not None:
        # 評估不問 should_run，本來就不受 rejected 擋；重跑只給平常流程。
        raise ValueError("評估（eval_run_id）不能同時帶 retry_of")
    viewer = SystemViewer()

    # 1. 從資料列推出來源並放行。
    with database.transaction() as connection:
        source = find_paper_llm_source(viewer, connection, job.paper_id, for_update=False)
    if source is None:
        raise LookupError("找不到論文")
    cleared = _clear_input(config, job, source)
    if isinstance(cleared, GatewayResult):
        return cleared
    llm_input, content = cleared

    # 2. 預算檢查。不准時只剩一條路：同一組鍵已經付過錢、只差寫結果的 run（`llm_result_pending`）
    # 照樣接續，因為接續不呼叫模型、不再記帳（ADR-0031）；其餘一律 DEFERRED_BUDGET（不讀 prompt、
    # 不寫任何列）。
    resume_only = not budget_allows(task)
    if resume_only and not _has_resumable_run(database, config, job, llm_input, eval_run_id):
        return GatewayResult(GatewayOutcome.DEFERRED_BUDGET)

    # 3、4. prompt、指紋、請求；輸入太大就不送。
    prompt = load_prompt(config.prompts_root, task)
    prepared = _prepare_request(config, job, prompt, llm_input, content)
    if isinstance(prepared, GatewayResult):
        return prepared
    key = prepared.key
    request = prepared.request
    if confirmed_key is not None and key != confirmed_key:
        # 確認之後輸入（例如補上摘要）、prompt 版本或模型變了：不呼叫、不寫列（Story 2.10）。
        raise ConfirmedRequestChangedError(confirmed_key, key)

    # 5. 取得執行資格（短交易，立刻 commit）。不准呼叫時和預算不准一樣只接續、不新增。
    claim = _acquire(
        database,
        config,
        prepared,
        eval_run_id,
        resume_only=resume_only or not call_allowed,
        retry_of=retry_of,
    )
    if claim is BatchClaimOutcome.INPUT_CHANGED:
        # 讀摘要之後、取得資格之前，這個來源的摘要被移除或換掉（Story 2.12 審查後）：不建 run。
        log.info("取得執行資格時摘要來源已經變了，沒有呼叫模型", task=task.value)
        return GatewayResult(GatewayOutcome.INPUT_CHANGED, reason=ErrorCode.ABSTRACT_SOURCE_CHANGED)
    if not isinstance(claim, _Claim):
        # 預算不准而且鎖裡已經沒有可接續的 run（別人接續完、或已經有結果）：照預算不准回報。
        return GatewayResult(
            GatewayOutcome.DEFERRED_BUDGET if resume_only else GatewayOutcome.SKIPPED
        )
    run_id = claim.run_id
    if claim.saved is not None:
        # 接續：模型已經回應、帳已經記過，只做 8、9。
        log.info("從存下的輸出接續 LLM 工作", task=task.value, run_id=str(run_id))
        return _finish(
            actor, database, config, job, prompt, run_id, llm_input, claim.saved, None, True
        )

    # 6. 呼叫（不開著交易）。
    try:
        result = provider.complete(request)
    except LlmTransientError as exc:
        _fail_run(database, run_id, exc.code)
        return GatewayResult(GatewayOutcome.TRANSIENT_FAILURE, run_id=run_id, reason=exc.code)
    except LlmConfigurationError:
        _fail_run(database, run_id, ErrorCode.LLM_CONFIGURATION)
        raise
    except LlmRejectedError as exc:
        saved = SavedLlmOutput(text=None, reject_reason=exc.code)
        try:
            cost = _record_call(
                database,
                config,
                run_id,
                key.model,
                exc.usage,
                exc.response_id,
                exc.request_id,
                output=saved,
            )
        except BaseException:
            _try_fail_run(database, run_id)
            raise
        return _finish(actor, database, config, job, prompt, run_id, llm_input, saved, cost, False)
    except BaseException:
        _fail_run(database, run_id, ErrorCode.LLM_GATEWAY_ERROR)
        raise

    # 7. 記帳，連同輸出一起存（文字存不進資料庫就直接存拒收原因）。
    saved = (
        SavedLlmOutput(text=result.text, reject_reason=None)
        if is_storable_json(result.text)
        else SavedLlmOutput(text=None, reject_reason=ErrorCode.LLM_OUTPUT_UNSTORABLE)
    )
    try:
        cost = _record_call(
            database,
            config,
            run_id,
            key.model,
            result.usage,
            result.response_id,
            result.request_id,
            stop_reason=result.stop_reason,
            raw=result.raw,
            output=saved,
        )
    except BaseException:
        _try_fail_run(database, run_id)
        raise

    # 8、9.
    return _finish(actor, database, config, job, prompt, run_id, llm_input, saved, cost, False)


class TextJobOutcome(StrEnum):
    """`run_paperless_text_job` 的結果。"""

    SUCCEEDED = "succeeded"  # run succeeded，帶驗過的文字
    FAILED = "failed"  # 建了 run 之後失敗（run failed，帶原因代碼）
    BLOCKED = "blocked"  # 放行擋下（沒寫列）
    DEFERRED_BUDGET = "deferred_budget"  # 預算不准（沒寫列）
    TOO_LARGE = "too_large"  # 預估輸入超過上限（沒寫列）
    NOT_STARTED = "not_started"  # 建 run 前已經過了截止時間（沒寫列、沒呼叫）


@dataclass(frozen=True)
class TextJobResult:
    """一次 `run_paperless_text_job` 的結果。

    - `text`：驗過的輸出（只有 `SUCCEEDED` 有）。
    - `reason`：擋下或失敗的原因代碼（`SUCCEEDED`、`DEFERRED_BUDGET`、`NOT_STARTED` 沒有）。
    - `run_id`：有寫 `derivation_run` 時才有。
    - `called`：有沒有真的呼叫模型（不管成功與否；評估的報告數「呼叫了幾次」用）。
    - `cost_usd`：有記 `llm_call` 時的費用。
    """

    outcome: TextJobOutcome
    text: str | None = None
    reason: ErrorCode | None = None
    run_id: uuid.UUID | None = None
    called: bool = False
    cost_usd: Decimal | None = None


def run_paperless_text_job(
    actor: Viewer,
    database: Database,
    provider: LlmProvider,
    config: GatewayConfig,
    task: LlmTask,
    text: str,
    *,
    validate_output: Callable[[str], str],
    budget_allows: Callable[[LlmTask], bool],
    deadline: float | None = None,
    monotonic: Callable[[], float] = time.monotonic,
) -> TextJobResult:
    """不屬於論文、文字進文字出的一件 LLM 工作（見模組說明「不屬於論文」那一段）。

    `text` 是使用者打的字（呼叫端已經照使用者輸入驗過），來源固定 `user_query`。`validate_output`
    收模型回的文字、回驗過的文字，不過丟 `OutputRejectedError`。`deadline` 是 `monotonic()` 的截止
    時間（None＝不限）：建 run 之前已經過了就不建；建完 run 要呼叫前已經過了就不呼叫（run 記
    `query_translate_not_started`）；模型晚於它才回來（看收到回應那一刻，不看記完帳的時間），run 記
    `query_translate_late`（帳照記）。

    呼叫之後的非預期錯誤（記帳、驗證、改 run 的交易失敗等，`Exception`）不丟出：run 盡量改
    `failed`（`llm_gateway_error`），回 `FAILED`，保留 `called` 與已經記帳的 `cost_usd`。

    Raises:
        PermissionDeniedError: `actor` 不是系統工作（不碰資料庫）。
        ValueError: `task` 不是不屬於論文的工作、有表頭表，或 `config.call_mode` 不是互動。
        PromptIntegrityError, PromptFormatError: prompt 檔或登記不對（還沒寫任何列）。
        ValueError: 預算檢查的時鐘沒有時區（`BudgetGuard`；還沒寫任何列）。
        Exception: 預算檢查讀帳本、建 run 的錯，provider 丟的非預期錯誤（run 已改 `failed`）原樣
            丟出。
    """
    require(actor, Action.RUN_AI_JOBS, None)
    task = LlmTask(task)
    if task not in PAPERLESS_TASKS or task in HEADER_TABLES:
        raise ValueError(f"{task.value} 不是不屬於論文、文字進文字出的工作")
    if config.call_mode is not CallMode.INTERACTIVE:
        raise ValueError("run_paperless_text_job 只支援互動呼叫")

    # 1. 包成文件區塊並放行（來源固定是使用者打的字）。
    block = LlmInputBlock(
        DocumentType.QUERY, ContentSource.USER_QUERY, wrap_document(DocumentType.QUERY, text)
    )
    try:
        content = (clear_for_cloud(block.text, block.source, None, config.cloud_policy),)
    except CloudClearanceError as exc:
        log.info("LLM 輸入放行擋下", task=task.value, source=exc.source.value, reason=exc.reason)
        return TextJobResult(TextJobOutcome.BLOCKED, reason=exc.reason)

    # 2. 預算。
    if not budget_allows(task):
        return TextJobResult(TextJobOutcome.DEFERRED_BUDGET)

    # 3、4. prompt、指紋、請求、大小、截止時間。
    prompt = load_prompt(config.prompts_root, task)
    task_model = config.models.task_model(task)
    model = task_model.model
    fingerprint = input_sha256((block,), task, taxonomy_version=None, context_values_version=None)
    request = _build_request(prompt, model, content)
    sent_texts = [system_prompt(request), *(cloud_text(item) for item in request.content)]
    if prompt.schema_class is not None:
        sent_texts.append(frozen_schema_json(prompt.schema_class))
    estimated = estimate_input_tokens(sent_texts, config.models.token_estimate)
    if estimated > config.models.max_input_tokens and not task_model.allow_over_input_limit:
        return TextJobResult(TextJobOutcome.TOO_LARGE, reason=ErrorCode.LLM_INPUT_TOO_LARGE)
    if deadline is not None and monotonic() >= deadline:
        return TextJobResult(TextJobOutcome.NOT_STARTED)

    # 5. 建 running 的 run（短交易，立刻 commit）。
    with database.transaction() as connection:
        run_id = create_paperless_derivation_run(
            connection,
            NewPaperlessRun(
                task=task,
                prompt_version=prompt.version,
                prompt_sha256=prompt.sha256,
                model=model,
                input_sha256=fingerprint,
                params=_run_params(prompt, task),
                code_version=config.code_version,
                call_mode=config.call_mode,
                eval_run_id=None,
            ),
        )

    # 建 run 的交易可能跨過截止時間：呼叫前再看一次，過了就不呼叫（run 記
    # `query_translate_not_started`；Codex 審查 M1）。
    if deadline is not None and monotonic() >= deadline:
        return _finish_paperless_run(
            database, run_id, ErrorCode.QUERY_TRANSLATE_NOT_STARTED, called=False, cost=None
        )

    # 6. 呼叫（不開著交易）。
    try:
        result = provider.complete(request)
    except LlmTransientError as exc:
        return _finish_paperless_run(database, run_id, exc.code, called=True, cost=None)
    except LlmConfigurationError:
        return _finish_paperless_run(
            database, run_id, ErrorCode.LLM_CONFIGURATION, called=True, cost=None
        )
    except LlmRejectedError as exc:
        saved = SavedLlmOutput(text=None, reject_reason=exc.code)
        try:
            cost = _record_call(
                database,
                config,
                run_id,
                model,
                exc.usage,
                exc.response_id,
                exc.request_id,
                output=saved,
            )
        except Exception as error:
            return _paperless_error(database, run_id, error, cost=None)
        except BaseException:
            _try_fail_paperless_run(database, run_id)
            raise
        return _finish_paperless_run(database, run_id, exc.code, called=True, cost=cost)
    except BaseException:
        _fail_run(database, run_id, ErrorCode.LLM_GATEWAY_ERROR)
        raise
    # 收到回應的這一刻（晚不晚看這個時間，不看記完帳的時間：帳本交易慢不算模型晚；Codex 審查 M2）。
    received = monotonic()

    # 7. 記帳，連同輸出一起存（文字存不進資料庫就存拒收原因）。
    saved = (
        SavedLlmOutput(text=result.text, reject_reason=None)
        if is_storable_json(result.text)
        else SavedLlmOutput(text=None, reject_reason=ErrorCode.LLM_OUTPUT_UNSTORABLE)
    )
    try:
        cost = _record_call(
            database,
            config,
            run_id,
            model,
            result.usage,
            result.response_id,
            result.request_id,
            stop_reason=result.stop_reason,
            raw=result.raw,
            output=saved,
        )
    except Exception as error:
        return _paperless_error(database, run_id, error, cost=None)
    except BaseException:
        _try_fail_paperless_run(database, run_id)
        raise

    # 8. 截止時間 → 存不存得進 → 驗證 → succeeded。
    reason: ErrorCode | None = saved.reject_reason
    validated: str | None = None
    if deadline is not None and received > deadline:
        reason = ErrorCode.QUERY_TRANSLATE_LATE
    elif saved.text is not None:
        try:
            validated = validate_output(saved.text)
        except OutputRejectedError as exc:
            reason = exc.code
        except Exception as error:
            return _paperless_error(database, run_id, error, cost=cost)
        except BaseException:
            _try_fail_paperless_run(database, run_id)
            raise
    if reason is not None:
        return _finish_paperless_run(database, run_id, reason, called=True, cost=cost)
    try:
        with database.transaction() as connection:
            update_derivation_run_succeeded(connection, run_id)
    except Exception as error:
        return _paperless_error(database, run_id, error, cost=cost)
    except BaseException:
        _try_fail_paperless_run(database, run_id)
        raise
    return TextJobResult(
        TextJobOutcome.SUCCEEDED, text=validated, run_id=run_id, called=True, cost_usd=cost
    )


def _finish_paperless_run(
    database: Database,
    run_id: uuid.UUID,
    reason: ErrorCode,
    *,
    called: bool,
    cost: Decimal | None,
) -> TextJobResult:
    """不屬於論文的 run 照 `reason` 改成 `failed`，回 `FAILED`（帶有沒有呼叫、帳本的費用）。改 run
    的交易失敗就照非預期的錯收尾（`_paperless_error`），一樣保留呼叫過與費用。"""
    try:
        _fail_run(database, run_id, reason)
    except Exception as error:
        return _paperless_error(database, run_id, error, cost=cost, called=called)
    return TextJobResult(
        TextJobOutcome.FAILED, reason=reason, run_id=run_id, called=called, cost_usd=cost
    )


def _paperless_error(
    database: Database,
    run_id: uuid.UUID,
    error: Exception,
    *,
    cost: Decimal | None,
    called: bool = True,
) -> TextJobResult:
    """不屬於論文的 run 在呼叫之後出了非預期的錯（記帳、驗證、改 run 的交易失敗等）：盡量把 run
    改成 `failed`（`llm_gateway_error`），回 `FAILED`，**保留有沒有呼叫與已經記帳的費用**（評估的
    統計才不會少算；Codex 審查 M9）。例外訊息可能含連線資訊或內容，只記類別名稱。"""
    log.error("不屬於論文的工作呼叫之後出了非預期的錯", error_type=type(error).__name__)
    _try_fail_paperless_run(database, run_id)
    return TextJobResult(
        TextJobOutcome.FAILED,
        reason=ErrorCode.LLM_GATEWAY_ERROR,
        run_id=run_id,
        called=called,
        cost_usd=cost,
    )


def _try_fail_paperless_run(database: Database, run_id: uuid.UUID) -> None:
    """不屬於論文的 run 出錯後的收尾：盡量改成 `failed`（`llm_gateway_error`）。不記
    `llm_result_pending`：沒有東西會接續這種 run。這一步也失敗只記日誌，原本的例外照樣往上丟。"""
    try:
        _fail_run(database, run_id, ErrorCode.LLM_GATEWAY_ERROR)
    except Exception as cleanup:
        log.warning("出錯後把 derivation_run 改成 failed 也失敗", error_type=type(cleanup).__name__)


class QaJobOutcome(StrEnum):
    """`run_qa_answer_job` 的結果。"""

    SUCCEEDED = "succeeded"  # run succeeded，帶解析好的路由（`QaParse`）
    FAILED = "failed"  # 建了 run 之後失敗（run failed，帶原因代碼）
    BLOCKED = "blocked"  # 放行擋下（沒寫列）
    DEFERRED_BUDGET = "deferred_budget"  # 預算不准（沒寫列）
    TOO_LARGE = "too_large"  # 預估輸入超過上限（沒寫列）


@dataclass(frozen=True)
class QaJobResult:
    """一次 `run_qa_answer_job` 的結果。

    - `parsed`：解析好的路由與本文（只有 `SUCCEEDED` 有；內容不進 `repr`）。
    - `reason`：擋下或失敗的原因代碼（`SUCCEEDED`、`DEFERRED_BUDGET` 沒有）。
    - `run_id`、`model`、`prompt_version`：有寫 `derivation_run` 時才有（來歷）。
    - `called`：有沒有真的呼叫模型。
    - `cost_usd`：有記 `llm_call` 時的費用。
    """

    outcome: QaJobOutcome
    parsed: QaParse | None = field(default=None, repr=False)
    reason: ErrorCode | None = None
    run_id: uuid.UUID | None = None
    model: str | None = None
    prompt_version: int | None = None
    called: bool = False
    cost_usd: Decimal | None = None


def run_qa_answer_job(
    actor: Viewer,
    database: Database,
    provider: LlmProvider,
    config: GatewayConfig,
    question: str,
    papers: Sequence[QaPaper],
    *,
    topic_keys: frozenset[str],
    budget_allows: Callable[[LlmTask], bool],
    on_step: Callable[[QaStep], bool] | None = None,
    client_left: Callable[[], bool] | None = None,
) -> QaJobResult:
    """問答專用的入口（Story 5.1、ADR-0071；工作 `qa_answer`）：順序和 `run_paperless_text_job`
    一樣（放行 → 預算 → prompt → 寫 run → 呼叫 → 記帳 → 驗證），差在這幾處：

    1. 輸入是很多塊（`domain/qa.build_qa_blocks`）：每篇的摘要（來源照 `paper_abstract.source`）、
       通過核對的假設原句（來源照它所在的那一段）、問題（`user_query`），**逐塊**
       `clear_for_cloud`；
       任何一塊擋下 → `BLOCKED`（呼叫端已經先篩過，這是保險）。來源由資料列推出，呼叫端不能指定。
    2. 預算（`budget_allows`；正式程式一律傳 `BudgetGuard(...)`，
       `tests/arch/test_qa_budget_guard_wiring.py` 守）→ 不准 `DEFERRED_BUDGET`：不讀 prompt、
       不寫列。
    3. prompt 是一般文字（不能有 `output_schema`），不給工具；`input_sha256` 照
       `domain/fingerprints.input_sha256`（全部區塊）。估輸入 token，超過上限 `TOO_LARGE`。
    4. 建 `running` 的 `derivation_run`（`paper_id` 空、`input_kind` 沿用 `query`）。
    5. 呼叫模型（不開著交易）。暫時性錯誤、設定錯 → run `failed`（各自的代碼）、回 `FAILED`。拒答、
       截斷、格式不對 → 記帳（只存拒收的原因代碼）、run `failed`。正常回傳但 `stop_reason` 是截斷
       （`TRUNCATED_STOP_REASONS`）也當截斷（`llm_truncated`，帳照記、輸出不存）。
    6. 記 `llm_call`：**只記長度、費用、request ID、`stop_reason`；`output_text`、`raw_response`
       一律 NULL**（AD-13、ADR-0006：問答的原始回應不存帳本）。
    7. 解析第一行的路由標記（`domain/qa.parse_qa_output`，模型輸出當使用者輸入驗）：失敗 → run
       `failed`（`qa_route_invalid` 等）；成功 → run `succeeded`、回解析結果。不寫任何 AI 結果表。

    呼叫之後的非預期錯誤（記帳、解析、改 run 的交易失敗等，`Exception`）不丟出：run 盡量改
    `failed`（`llm_gateway_error`），回 `FAILED`，保留 `called` 與已經記帳的 `cost_usd`。日誌不記
    問題與回答的內容（NFR-15）。

    **串流模式**（`on_step` 有給，Story 5.2、ADR-0072）：1～4 步完全一樣；第 5 步改用
    `provider.stream_complete`，邊收邊餵 `domain/qa.QaOutputParser`，每收到一段就把 `QaStep` 交給
    `on_step`（在呼叫端的執行緒裡、不開著交易）。`on_step` 回 False＝呼叫端不要了（瀏覽器離開）。
    `client_left`（可以不給）是呼叫端的取消旗標（瀏覽器離開時變 True）：開串流之前看一次（已經離開
    → run `failed`（`qa_client_disconnected`）、不呼叫、不記帳），之後**每收到一個事件**（不管有沒有
    東西要送給瀏覽器；含 provider 為 `ping`、重試之前交的 `LlmStreamProgress`）都看。下面幾種情況
    **立刻停止向模型要字**（關掉 provider 的串流、不再重試）：
    - 路由判定是 `research_question`（ADR-0006：讀到第一行就停）→ run `succeeded`；
    - 判定變成失敗（第一行不合法、本文有不收的字元）→ run `failed`（那個代碼）；
    - `on_step` 回 False 或 `client_left()` 是 True → run `failed`（`qa_client_disconnected`）。
    串流的連線開好之後（`LlmStreamOpened`）中途停掉或出錯，**帳一定記**（寧可多記，ADR-0072）：
    - 輸入 token：最近一次累計用量（`LlmStreamUsage`）或 `message_start` 的確切數字；兩個都沒有
      （連線開了、`message_start` 還沒到）時用送出前的估計。
    - 輸出 token：「最近一次累計用量」「開始時的數字」「已收到的字照 `estimate_input_tokens`
      估」三者取最大。
    - `stop_reason` 記成 `STREAM_STOP_REASONS` 的值（代表數字是估的）；request ID 有就留。
    正常收完時照供應商最後的累計用量記，解析結果以 `parser.finish()` 為準。`on_step` 是 None 時走
    原本的 `provider.complete`（5.1 的行為一字不改）。`on_step` 或 provider 丟的非預期例外（含
    取得串流物件時就丟的）：記帳（估的）、run 改 `failed`、原樣丟出。

    Raises:
        PermissionDeniedError: `actor` 不是系統工作（不碰資料庫）。
        ValueError: `config.call_mode` 不是互動、`papers` 是空的（或編號不連號）、問題只有空白、
            prompt 有 `output_schema`（都還沒寫任何列）。
        PromptIntegrityError, PromptFormatError: prompt 檔或登記不對（還沒寫任何列）。
        ValueError: 預算檢查的時鐘沒有時區（`BudgetGuard`；還沒寫任何列）。
        Exception: 預算檢查讀帳本、建 run 的錯，provider 丟的非預期錯誤（run 已改 `failed`）原樣
            丟出。
    """
    require(actor, Action.RUN_AI_JOBS, None)
    task = LlmTask.QA_ANSWER
    if config.call_mode is not CallMode.INTERACTIVE:
        raise ValueError("run_qa_answer_job 只支援互動呼叫")

    # 1. 組區塊（來源由資料列推出）並逐塊放行。
    blocks = build_qa_blocks(question, papers)
    try:
        content = tuple(
            clear_for_cloud(block.text, block.source, None, config.cloud_policy) for block in blocks
        )
    except CloudClearanceError as exc:
        log.info("LLM 輸入放行擋下", task=task.value, source=exc.source.value, reason=exc.reason)
        return QaJobResult(QaJobOutcome.BLOCKED, reason=exc.reason)

    # 2. 預算。
    if not budget_allows(task):
        return QaJobResult(QaJobOutcome.DEFERRED_BUDGET)

    # 3. prompt、指紋、請求、大小。
    prompt = load_prompt(config.prompts_root, task)
    if prompt.schema_class is not None:
        raise ValueError("qa_answer 的 prompt 是一般文字，不能有 output_schema")
    task_model = config.models.task_model(task)
    model = task_model.model
    fingerprint = input_sha256(blocks, task, taxonomy_version=None, context_values_version=None)
    request = _build_request(prompt, model, content)
    sent_texts = [system_prompt(request), *(cloud_text(item) for item in request.content)]
    estimated = estimate_input_tokens(sent_texts, config.models.token_estimate)
    if estimated > config.models.max_input_tokens and not task_model.allow_over_input_limit:
        return QaJobResult(QaJobOutcome.TOO_LARGE, reason=ErrorCode.LLM_INPUT_TOO_LARGE)

    # 4. 建 running 的 run（短交易，立刻 commit）。
    with database.transaction() as connection:
        run_id = create_paperless_derivation_run(
            connection,
            NewPaperlessRun(
                task=task,
                prompt_version=prompt.version,
                prompt_sha256=prompt.sha256,
                model=model,
                input_sha256=fingerprint,
                params=_run_params(prompt, task),
                code_version=config.code_version,
                call_mode=config.call_mode,
                eval_run_id=None,
            ),
        )
    ran = _QaRun(database, run_id, model, prompt.version)

    # 5'. 串流模式（Story 5.2）：呼叫、記帳、解析都在 `_stream_qa_call`。
    if on_step is not None:
        return _stream_qa_call(
            database,
            provider,
            config,
            request,
            ran,
            topic_keys=topic_keys,
            on_step=on_step,
            client_left=client_left if client_left is not None else _never_left,
            estimated_input=estimated,
        )

    # 5. 呼叫（不開著交易）。
    try:
        result = provider.complete(request)
    except LlmTransientError as exc:
        return ran.failed(exc.code, called=True, cost=None)
    except LlmConfigurationError:
        return ran.failed(ErrorCode.LLM_CONFIGURATION, called=True, cost=None)
    except LlmRejectedError as exc:
        # 只存拒收的原因代碼（不是內容）；原始回應不存。
        try:
            cost = _record_call(
                database,
                config,
                run_id,
                model,
                exc.usage,
                exc.response_id,
                exc.request_id,
                output=SavedLlmOutput(text=None, reject_reason=exc.code),
            )
        except Exception as error:
            return ran.error(error, cost=None)
        except BaseException:
            _try_fail_paperless_run(database, run_id)
            raise
        return ran.failed(exc.code, called=True, cost=cost)
    except BaseException:
        _fail_run(database, run_id, ErrorCode.LLM_GATEWAY_ERROR)
        raise

    # 6. 記帳：不存輸出、不存原始回應（AD-13）。provider 照理在截斷時丟 `LlmTruncatedError`；萬一
    # 正常回傳、`stop_reason` 卻是截斷，一樣當截斷失敗（只存原因代碼，審查 S7）。
    truncated = result.stop_reason in TRUNCATED_STOP_REASONS
    try:
        cost = _record_call(
            database,
            config,
            run_id,
            model,
            result.usage,
            result.response_id,
            result.request_id,
            stop_reason=result.stop_reason,
            raw=None,
            output=(
                SavedLlmOutput(text=None, reject_reason=ErrorCode.LLM_TRUNCATED)
                if truncated
                else None
            ),
        )
    except Exception as error:
        return ran.error(error, cost=None)
    except BaseException:
        _try_fail_paperless_run(database, run_id)
        raise
    if truncated:
        return ran.failed(ErrorCode.LLM_TRUNCATED, called=True, cost=cost)

    # 7. 解析第一行的路由標記 → succeeded。
    try:
        parsed = parse_qa_output(result.text, topic_keys)
    except Exception as error:
        return ran.error(error, cost=cost)
    except BaseException:
        _try_fail_paperless_run(database, run_id)
        raise
    if parsed.failure is not None:
        return ran.failed(parsed.failure, called=True, cost=cost)
    try:
        with database.transaction() as connection:
            update_derivation_run_succeeded(connection, run_id)
    except Exception as error:
        return ran.error(error, cost=cost)
    except BaseException:
        _try_fail_paperless_run(database, run_id)
        raise
    return QaJobResult(
        QaJobOutcome.SUCCEEDED,
        parsed=parsed,
        run_id=run_id,
        model=model,
        prompt_version=prompt.version,
        called=True,
        cost_usd=cost,
    )


# 串流中途停掉時 `llm_call.stop_reason` 記的值（不是供應商給的；這幾種的輸出 token 是估的，
# ADR-0072）。
STREAM_STOPPED_AFTER_ROUTE = "stream_stopped_after_route"  # research_question：讀到第一行就停
STREAM_STOPPED_INVALID = "stream_stopped_invalid"  # 輸出判定失敗，不再要字
STREAM_STOPPED_CLIENT_LEFT = "stream_stopped_client_left"  # 瀏覽器離開
STREAM_STOPPED_ERROR = "stream_stopped_error"  # 收字途中 provider 出錯，或呼叫端丟例外
STREAM_STOP_REASONS = frozenset(
    {
        STREAM_STOPPED_AFTER_ROUTE,
        STREAM_STOPPED_INVALID,
        STREAM_STOPPED_CLIENT_LEFT,
        STREAM_STOPPED_ERROR,
    }
)


def _never_left() -> bool:
    return False


@dataclass
class _QaStreamLedger:
    """串流模式的記帳：記得連線開好沒有、開始時的用量與 ID、最近一次的累計用量、已收到的字，中途停掉
    時照它們估（見 `run_qa_answer_job` 的說明）。"""

    database: Database
    config: GatewayConfig
    ran: _QaRun
    estimated_input: int
    opened: LlmStreamOpened | None = None
    started: LlmStreamStarted | None = None
    latest: LlmUsage | None = None
    received: list[str] = field(default_factory=list)

    def estimate(self) -> LlmUsage | None:
        """中途停掉時的用量（連線還沒開好就是 None：供應商沒收下請求，沒有東西可記）。"""
        if self.opened is None and self.started is None:
            return None
        known = [usage for usage in (self.latest, self._started_usage()) if usage is not None]
        received = estimate_input_tokens(self.received, self.config.models.token_estimate)
        output = max([received, *(usage.output_tokens for usage in known)])
        if not known:
            # 連線開了、`message_start` 還沒到：輸入用送出前的估計（審查 C4）。
            return LlmUsage(input_tokens=self.estimated_input, output_tokens=output)
        return replace(known[0], output_tokens=output)

    def _started_usage(self) -> LlmUsage | None:
        return self.started.usage if self.started is not None else None

    def request_id(self) -> str | None:
        if self.started is not None and self.started.request_id is not None:
            return self.started.request_id
        return self.opened.request_id if self.opened is not None else None

    def record_estimate(
        self, stop_reason: str, *, reject_reason: ErrorCode | None = None
    ) -> Decimal | None:
        """照估的用量記一筆（`stop_reason` 是 `STREAM_STOP_REASONS` 的值）。"""
        started = self.started
        return _record_call(
            self.database,
            self.config,
            self.ran.run_id,
            self.ran.model,
            self.estimate(),
            started.response_id if started is not None else None,
            self.request_id(),
            stop_reason=stop_reason,
            raw=None,
            output=(
                SavedLlmOutput(text=None, reject_reason=reject_reason)
                if reject_reason is not None
                else None
            ),
        )

    def record_exact(
        self,
        usage: LlmUsage | None,
        response_id: str | None,
        request_id: str | None,
        *,
        stop_reason: str | None,
        reject_reason: ErrorCode | None = None,
    ) -> Decimal | None:
        """照供應商給的確切用量記一筆（不存輸出與原始回應；拒收只存原因代碼）。"""
        return _record_call(
            self.database,
            self.config,
            self.ran.run_id,
            self.ran.model,
            usage,
            response_id,
            request_id,
            stop_reason=stop_reason,
            raw=None,
            output=(
                SavedLlmOutput(text=None, reject_reason=reject_reason)
                if reject_reason is not None
                else None
            ),
        )


def _stream_qa_call(
    database: Database,
    provider: LlmProvider,
    config: GatewayConfig,
    request: LlmRequest,
    ran: _QaRun,
    *,
    topic_keys: frozenset[str],
    on_step: Callable[[QaStep], bool],
    client_left: Callable[[], bool],
    estimated_input: int,
) -> QaJobResult:
    """`run_qa_answer_job` 串流模式的第 5～7 步（見那裡的說明）。run 已經建好；這裡不開著交易呼叫
    模型，記帳與改 run 各自用短交易。"""
    if client_left():
        # 瀏覽器在開串流之前就離開：不呼叫、不記帳。
        return ran.failed(ErrorCode.QA_CLIENT_DISCONNECTED, called=False, cost=None)
    parser = QaOutputParser(topic_keys)
    ledger = _QaStreamLedger(database, config, ran, estimated_input)
    events: Generator[LlmStreamEvent] | None = None
    finished: LlmResult | None = None
    stopped: str | None = None
    failure: ErrorCode | None = None
    try:
        try:
            # 取得串流物件也在錯誤處理裡（包裝器可能在回 generator 之前就丟，審查 C8）。
            events = provider.stream_complete(request)
            for event in events:
                if isinstance(event, LlmStreamFinished):
                    finished = event.result
                    continue
                if isinstance(event, LlmStreamOpened):
                    ledger.opened = event
                elif isinstance(event, LlmStreamStarted):
                    ledger.started = event
                elif isinstance(event, LlmStreamUsage):
                    ledger.latest = event.usage
                elif isinstance(event, LlmStreamText):
                    ledger.received.append(event.text)
                # `LlmStreamProgress`（供應商的 `ping`、重試之前）沒有內容，只是讓這裡看旗標
                # （審查 C2）。
                if client_left():
                    stopped, failure = STREAM_STOPPED_CLIENT_LEFT, ErrorCode.QA_CLIENT_DISCONNECTED
                    break
                if not isinstance(event, LlmStreamText):
                    continue
                step = parser.feed(event.text)
                decided = step.decided
                if decided is not None and decided.failure is not None:
                    stopped, failure = STREAM_STOPPED_INVALID, decided.failure
                    break
                if not on_step(step):
                    stopped, failure = STREAM_STOPPED_CLIENT_LEFT, ErrorCode.QA_CLIENT_DISCONNECTED
                    break
                if decided is not None and decided.route is QaRoute.RESEARCH_QUESTION:
                    stopped = STREAM_STOPPED_AFTER_ROUTE
                    break
        finally:
            # 停止向模型要字：關掉 provider 的串流（連線跟著關）。
            if events is not None:
                events.close()
    except LlmError as exc:
        # 瀏覽器離開之後供應商才送錯誤（例如旗標設好後下一個事件就是 `error`）：照「離開」記，
        # 已經拿到的用量照留（Codex 第二次複查 C2）。
        return _qa_stream_failed(ledger, exc, left=client_left())
    except BaseException:
        # 呼叫端（`on_step`）或 provider 丟了非預期的例外：帳照記（估的），run 改 failed，原樣丟出。
        try:
            ledger.record_estimate(STREAM_STOPPED_ERROR)
        except Exception as cleanup:
            log.warning("問答串流出錯後記帳也失敗", error_type=type(cleanup).__name__)
        _try_fail_paperless_run(database, ran.run_id)
        raise

    if stopped is not None or finished is None:
        # 中途停掉（或 provider 沒給結束事件就停了）：帳照記，輸出 token 是估的。
        if stopped is None:
            stopped, failure = STREAM_STOPPED_ERROR, ErrorCode.LLM_MALFORMED_RESPONSE
        try:
            cost = ledger.record_estimate(stopped)
        except Exception as error:
            return ran.error(error, cost=None)
        if failure is not None:
            return ran.failed(failure, called=True, cost=cost)
        return _qa_succeeded(ran, parser.finish(), cost)

    # 正常收完：照供應商的累計用量記帳（不存輸出、不存原始回應）。provider 照理在截斷時丟
    # `LlmTruncatedError`；萬一正常回傳、`stop_reason` 卻是截斷，一樣當截斷失敗。
    truncated = finished.stop_reason in TRUNCATED_STOP_REASONS
    try:
        cost = ledger.record_exact(
            finished.usage,
            finished.response_id,
            finished.request_id,
            stop_reason=finished.stop_reason,
            reject_reason=ErrorCode.LLM_TRUNCATED if truncated else None,
        )
    except Exception as error:
        return ran.error(error, cost=None)
    if truncated:
        return ran.failed(ErrorCode.LLM_TRUNCATED, called=True, cost=cost)
    try:
        parsed = parser.finish()
    except Exception as error:
        return ran.error(error, cost=cost)
    if parsed.failure is not None:
        return ran.failed(parsed.failure, called=True, cost=cost)
    return _qa_succeeded(ran, parsed, cost)


def _qa_stream_failed(ledger: _QaStreamLedger, exc: LlmError, *, left: bool) -> QaJobResult:
    """串流時 provider 丟了 `LlmError`：結束時判讀不過（拒答、截斷，帶供應商結尾的累計用量）照那個
    用量記；其他（收字途中出錯、形狀不對、結尾沒有累計用量）照估的記；連線還沒開好就失敗（沒有用量）
    不記（和 5.1 一樣）。拒收只存原因代碼。run 改 failed（那個錯誤的代碼）。

    `left`（出錯時瀏覽器已經離開）：估的那筆標 `stream_stopped_client_left`、run 改 failed
    （`qa_client_disconnected`），和其他「離開」的結束一樣；確切用量照記。"""
    ran = ledger.ran
    reject_reason = exc.code if isinstance(exc, LlmRejectedError) else None
    stopped = STREAM_STOPPED_CLIENT_LEFT if left else STREAM_STOPPED_ERROR
    failure = ErrorCode.QA_CLIENT_DISCONNECTED if left else exc.code
    try:
        if isinstance(exc, LlmRejectedError) and exc.usage is not None:
            cost = ledger.record_exact(
                exc.usage,
                exc.response_id,
                exc.request_id,
                stop_reason=None,
                reject_reason=reject_reason,
            )
        else:
            cost = ledger.record_estimate(stopped, reject_reason=reject_reason)
    except Exception as error:
        return ran.error(error, cost=None)
    except BaseException:
        _try_fail_paperless_run(ran.database, ran.run_id)
        raise
    return ran.failed(failure, called=True, cost=cost)


def _qa_succeeded(ran: _QaRun, parsed: QaParse, cost: Decimal | None) -> QaJobResult:
    """run 改 succeeded，回帶解析結果的 `SUCCEEDED`。"""
    try:
        with ran.database.transaction() as connection:
            update_derivation_run_succeeded(connection, ran.run_id)
    except Exception as error:
        return ran.error(error, cost=cost)
    except BaseException:
        _try_fail_paperless_run(ran.database, ran.run_id)
        raise
    return QaJobResult(
        QaJobOutcome.SUCCEEDED,
        parsed=parsed,
        run_id=ran.run_id,
        model=ran.model,
        prompt_version=ran.prompt_version,
        called=True,
        cost_usd=cost,
    )


@dataclass(frozen=True)
class _QaRun:
    """建了 run 之後的收尾（問答）：改 `failed`、回帶來歷的 `FAILED`。"""

    database: Database
    run_id: uuid.UUID
    model: str
    prompt_version: int

    def failed(self, reason: ErrorCode, *, called: bool, cost: Decimal | None) -> QaJobResult:
        """照 `reason` 把 run 改成 `failed`；改 run 的交易失敗就照非預期的錯收尾。"""
        try:
            _fail_run(self.database, self.run_id, reason)
        except Exception as error:
            return self.error(error, cost=cost, called=called)
        return self._result(reason, called=called, cost=cost)

    def error(self, error: Exception, *, cost: Decimal | None, called: bool = True) -> QaJobResult:
        """呼叫之後出了非預期的錯：盡量把 run 改成 `failed`（`llm_gateway_error`），保留有沒有呼叫與
        已經記帳的費用。例外訊息可能含連線資訊或內容，只記類別名稱。"""
        log.error("問答的閘門呼叫之後出了非預期的錯", error_type=type(error).__name__)
        _try_fail_paperless_run(self.database, self.run_id)
        return self._result(ErrorCode.LLM_GATEWAY_ERROR, called=called, cost=cost)

    def _result(self, reason: ErrorCode, *, called: bool, cost: Decimal | None) -> QaJobResult:
        return QaJobResult(
            QaJobOutcome.FAILED,
            reason=reason,
            run_id=self.run_id,
            model=self.model,
            prompt_version=self.prompt_version,
            called=called,
            cost_usd=cost,
        )


def expire_stale_runs(actor: Viewer, database: Database, older_than: timedelta) -> int:
    """把超過 `older_than` 沒有進展還是 `running` 的互動 `derivation_run` 改成 `failed`，回改了
    幾筆：已經存下輸出的記 `llm_result_pending`（下一次接續），否則記 `llm_run_expired`。sweep 每
    15 分鐘呼叫一次。

    Raises:
        PermissionDeniedError: `actor` 不是系統工作（不碰資料庫）。
        ValueError: `older_than` 不是正的時間長度。
    """
    require(actor, Action.RUN_AI_JOBS, None)
    if older_than <= timedelta(0):
        raise ValueError("older_than 要大於 0")
    with database.transaction() as connection:
        expired = update_expired_derivation_runs(connection, older_than)
    if expired:
        log.warning("互動 LLM 呼叫逾時，derivation_run 改成 failed", runs=expired)
    return expired


# --- Batch（Story 2.9、ADR-0041；狀態轉移在 `services/llm_batches.py`） -------------------------


def prepare_llm_request(
    config: GatewayConfig, job: LlmJob, source: PaperLlmSource, prompt: LoadedPrompt
) -> PreparedLlmRequest | GatewayResult:
    """`run_llm_job` 第 1、3、4 步的同一段（Batch 規劃與送出前重建用）：從 `source` 推出輸入並放行、
    算指紋、組 `RunKey` 與 `LlmRequest`、估計輸入 token。擋下時回 `GatewayResult`（`NO_INPUT`、
    `BLOCKED`、`TOO_LARGE`）。不碰資料庫、不看預算。

    Raises:
        ValueError: 工作沒有表頭表、`source` 不是 `job` 的論文，或 `prompt` 不是這個工作的。
    """
    task = LlmTask(job.task)
    if task not in HEADER_TABLES:
        raise ValueError(f"{task.value} 還沒有表頭表，閘門不支援")
    if source.paper_id != job.paper_id:
        raise ValueError("source 不是這件工作的論文")
    if prompt.task is not task:
        raise ValueError("prompt 不是這個工作的")
    cleared = _clear_input(config, job, source)
    if isinstance(cleared, GatewayResult):
        return cleared
    llm_input, content = cleared
    return _prepare_request(config, job, prompt, llm_input, content)


def claim_batch_run(
    actor: Viewer, connection: DbConnection, config: GatewayConfig, prepared: PreparedLlmRequest
) -> BatchClaim:
    """在呼叫端開好的交易裡取得 Batch 的執行資格（AD-8）：advisory lock → 查 running → 查表頭
    → 有可接續的 `llm_result_pending` 就 `RESUMABLE` → 新增 `call_mode='batch'` 的 `running` run
    （部分唯一索引兜底）。鎖是交易級的，呼叫端 commit 或退回時放掉；新增的 run 跟著呼叫端的交易。

    Raises:
        PermissionDeniedError: `actor` 不是系統工作。
        ValueError: `config.call_mode` 不是 Batch。
    """
    require(actor, Action.RUN_AI_JOBS, None)
    if config.call_mode is not CallMode.BATCH:
        raise ValueError("claim_batch_run 要用 call_mode=batch 的閘門設定")
    claim = _claim_locked(
        connection, config, prepared, None, resume_only=False, batch=True, retry_of=None
    )
    if isinstance(claim, _Claim):
        return BatchClaim(BatchClaimOutcome.CLAIMED, claim.run_id)
    return BatchClaim(claim)


def send_llm_batch(
    actor: Viewer, provider: LlmProvider, requests: Sequence[LlmBatchRequest]
) -> str:
    """把一批請求送給供應商（`radar/` 裡唯一呼叫 `submit_batch` 的地方），回供應商 batch ID。
    不重試（沒有冪等鍵，ADR-0041）；不開著交易呼叫。

    Raises:
        PermissionDeniedError: `actor` 不是系統工作（不呼叫供應商）。
        LlmError: 供應商的錯誤原樣丟出（分類由 `services/llm_batches.py` 做）。
    """
    require(actor, Action.RUN_AI_JOBS, None)
    return provider.submit_batch(requests)


def fetch_llm_batch(actor: Viewer, provider: LlmProvider, provider_batch_id: str) -> LlmBatchStatus:
    """查供應商那邊一個批次的狀態（`radar/` 裡唯一呼叫 `retrieve_batch` 的地方）。

    Raises:
        PermissionDeniedError: `actor` 不是系統工作（不呼叫供應商）。
        LlmError: 供應商的錯誤原樣丟出（找不到是 `status=404` 的 `LlmConfigurationError`）。
    """
    require(actor, Action.RUN_AI_JOBS, None)
    return provider.retrieve_batch(provider_batch_id)


def iter_llm_batch_results(
    actor: Viewer, provider: LlmProvider, provider_batch_id: str
) -> Iterator[LlmBatchResult]:
    """下載一個已結束批次的結果，一行一個（`radar/` 裡唯一呼叫 `batch_results` 的地方）。

    Raises:
        PermissionDeniedError: `actor` 不是系統工作（不呼叫供應商）。
        LlmError: 供應商的錯誤（下載前或下載途中）原樣丟出。
    """
    require(actor, Action.RUN_AI_JOBS, None)
    return provider.batch_results(provider_batch_id)


_ITEM_FAILURES: Mapping[LlmBatchResultKind, ErrorCode] = {
    LlmBatchResultKind.CANCELED: ErrorCode.BATCH_ITEM_CANCELED,
    LlmBatchResultKind.EXPIRED: ErrorCode.BATCH_ITEM_EXPIRED,
    LlmBatchResultKind.UNREADABLE: ErrorCode.BATCH_RESULT_UNREADABLE,
}

_ITEM_OUTCOME = {
    ResultStatus.ACTIVE: BatchItemOutcome.ACTIVE,
    ResultStatus.SUPERSEDED: BatchItemOutcome.SUPERSEDED,
    ResultStatus.REJECTED: BatchItemOutcome.REJECTED,
}


def import_llm_batch_result(
    actor: Viewer,
    database: Database,
    config: GatewayConfig,
    job: LlmJob,
    item: BatchItemRun,
    result: LlmBatchResult,
) -> BatchItemOutcome:
    """匯入一項 Batch 結果（見模組說明「Batch 結果」）。`job` 是這項 run 的論文、工作、輸入種類，
    帶**現在**的設定（語言、驗證、分類表與情境值清單）。

    `item` 帶著所屬批次與讀出時的供應商 batch ID（`list_batch_items`）；呼叫端要先確定那就是這次
    下載的 ID。

    Raises:
        PermissionDeniedError: `actor` 不是系統工作（不碰資料庫）。
        ValueError: `config.call_mode` 不是 Batch、`job` 和 `item` 對不起來，或 `item` 沒有批次與
            供應商 batch ID（不碰資料庫）。
        PromptIntegrityError, PromptFormatError: run 的 prompt 版本讀不出來（還沒寫任何列）。
        ResultTargetNotFoundError: run 或論文不見了。
        BatchImportStoppedError: 這項的 run 還是 `running`，但批次已經不是 `ended` 或換了供應商
            batch ID（這一步什麼都沒寫；呼叫端停止這一批）。
        BaseException: 資料庫錯誤與中斷原樣丟出（run 留 `running`；寫表頭失敗時盡量改成
            `llm_result_pending`）。
    """
    require(actor, Action.RUN_AI_JOBS, None)
    if config.call_mode is not CallMode.BATCH:
        raise ValueError("import_llm_batch_result 要用 call_mode=batch 的閘門設定")
    if (
        job.paper_id != item.key.paper_id
        or LlmTask(job.task) is not item.key.task
        or job.input_kind is not item.input_kind
    ):
        raise ValueError("job 和 batch item 不是同一篇論文、同一個工作、同一種輸入")
    if item.batch_submission_id is None or item.provider_batch_id is None:
        raise ValueError("batch item 要帶所屬批次與供應商 batch ID")
    batch = (item.batch_submission_id, item.provider_batch_id)
    kind = result.kind
    if kind is LlmBatchResultKind.ERRORED:
        if result.error_type == "invalid_request_error":
            # 請求本身不合法：再送也一樣，記拒收（不計費、不看輸入）。
            return _record_batch_result(
                actor, database, config, job, item, batch, ErrorCode.LLM_INVALID_REQUEST, None, None
            )
        return _fail_batch_item(database, item, batch, ErrorCode.BATCH_ITEM_ERRORED)
    failure = _ITEM_FAILURES.get(kind)
    if failure is not None:
        return _fail_batch_item(database, item, batch, failure)

    prompt = load_prompt(config.prompts_root, item.key.task, version=item.key.prompt_version)
    saved, usage = _batch_saved_output(result, prompt)

    # 2. 鎖批次 → 鎖 run → 記帳（冪等）。
    with database.transaction() as connection:
        importing = _lock_importing(connection, batch)
        run = find_derivation_run(SystemViewer(), connection, item.run_id, for_update=True)
        if run is None:
            raise ResultTargetNotFoundError("找不到 batch item 的 derivation_run")
        if run.status is not RunStatus.RUNNING:
            return BatchItemOutcome.ALREADY_DONE
        if not importing:
            raise BatchImportStoppedError(batch[0])
        if usage is not None:
            completion = result.completion
            cost = llm_call_cost(config.models, item.key.model, usage, is_batch=True)
            raw = None if completion is None else completion.raw
            create_batch_llm_call(
                connection,
                NewLlmCall(
                    run_id=item.run_id,
                    input_tokens=usage.input_tokens,
                    output_tokens=usage.output_tokens,
                    cache_creation_input_tokens=usage.cache_creation_input_tokens,
                    cache_read_input_tokens=usage.cache_read_input_tokens,
                    cost_usd=cost.cost_usd,
                    price_tier=cost.price_tier.value,
                    is_batch=True,
                    response_id=None if completion is None else completion.response_id,
                    request_id=None if completion is None else completion.request_id,
                    stop_reason=None if completion is None else completion.stop_reason,
                    raw_response=raw if raw is not None and is_storable_json(dict(raw)) else None,
                    output=saved,
                ),
            )

    # 3. 用現在的論文內容與設定重算輸入指紋。
    llm_input = _current_batch_input(database, job, item)
    if llm_input is None:
        return _fail_batch_item(database, item, batch, ErrorCode.BATCH_INPUT_CHANGED)

    # 4. 用 run 的 prompt 版本驗證。
    reject_reason = saved.reject_reason
    output: BaseModel | str | None = None
    if saved.text is not None:
        try:
            output = _validated_output(prompt, saved.text, job, llm_input)
        except OutputRejectedError as exc:
            reject_reason = exc.code
        except Exception as exc:
            _try_fail_batch_run(database, item, batch)
            log.error(
                "驗證 Batch 結果時出了非預期的錯",
                task=item.key.task.value,
                run_id=str(item.run_id),
                error_type=type(exc).__name__,
            )
            return BatchItemOutcome.ERROR

    # 5. 寫表頭。
    return _record_batch_result(
        actor, database, config, job, item, batch, reject_reason, output, llm_input
    )


def _batch_saved_output(
    result: LlmBatchResult, prompt: LoadedPrompt
) -> tuple[SavedLlmOutput, LlmUsage | None]:
    """`succeeded`／`malformed` 的結果 → 要存的輸出（文字或拒收代碼）與要記帳的 usage。"""
    completion = result.completion
    if completion is None:  # malformed：訊息形狀不對
        return SavedLlmOutput(
            text=None, reject_reason=ErrorCode.LLM_MALFORMED_RESPONSE
        ), result.usage
    try:
        interpreted = interpret_message(completion, expects_json=prompt.schema_class is not None)
    except LlmRejectedError as exc:
        return SavedLlmOutput(text=None, reject_reason=exc.code), completion.usage
    if not is_storable_json(interpreted.text):
        return (
            SavedLlmOutput(text=None, reject_reason=ErrorCode.LLM_OUTPUT_UNSTORABLE),
            completion.usage,
        )
    return SavedLlmOutput(text=interpreted.text, reject_reason=None), completion.usage


def _current_batch_input(database: Database, job: LlmJob, item: BatchItemRun) -> LlmInput | None:
    """（唯讀交易）用現在的論文內容與 `job` 的設定版本組輸入；指紋和 run 的一樣才回，否則（或沒有
    輸入了、論文不見了）回 None。"""
    with database.transaction() as connection:
        source = find_paper_llm_source(
            SystemViewer(), connection, item.key.paper_id, for_update=False
        )
    if source is None:
        return None
    try:
        llm_input = build_llm_input(source, item.input_kind)
    except NoLlmInputError:
        return None
    fingerprint = input_sha256(
        llm_input.blocks,
        item.key.task,
        taxonomy_version=job.taxonomy_version,
        context_values_version=job.context_values_version,
    )
    return llm_input if fingerprint == item.key.input_sha256 else None


def _lock_importing(connection: DbConnection, batch: tuple[uuid.UUID, str]) -> bool:
    """（匯入的寫入交易開頭）鎖住批次列，回它是不是還在匯入這個供應商 batch ID。"""
    return find_batch_submission_importing(SystemViewer(), connection, batch[0], batch[1])


def _fail_batch_item(
    database: Database, item: BatchItemRun, batch: tuple[uuid.UUID, str], reason: ErrorCode
) -> BatchItemOutcome:
    """這項的 run 改 `failed`：先鎖批次再鎖 run；run 已經不是 `running` 就不改、回
    `ALREADY_DONE`；批次被改走就什麼都不寫、丟 `BatchImportStoppedError`。"""
    with database.transaction() as connection:
        importing = _lock_importing(connection, batch)
        run = find_derivation_run(SystemViewer(), connection, item.run_id, for_update=True)
        if run is None:
            raise ResultTargetNotFoundError("找不到 batch item 的 derivation_run")
        if run.status is not RunStatus.RUNNING:
            return BatchItemOutcome.ALREADY_DONE
        if not importing:
            raise BatchImportStoppedError(batch[0])
        changed = update_derivation_run_failed(connection, item.run_id, reason)
    if not changed:
        return BatchItemOutcome.ALREADY_DONE
    return (
        BatchItemOutcome.INPUT_CHANGED
        if reason is ErrorCode.BATCH_INPUT_CHANGED
        else BatchItemOutcome.FAILED
    )


def _try_fail_batch_run(
    database: Database, item: BatchItemRun, batch: tuple[uuid.UUID, str]
) -> None:
    """匯入出錯後的收尾（和 `_try_fail_run` 一樣改 `failed`／`llm_result_pending`），但只在批次還在
    匯入同一個 ID 時改；批次被改走就不動 run。這一步失敗只記日誌。"""
    try:
        with database.transaction() as connection:
            if _lock_importing(connection, batch):
                update_derivation_run_failed_or_pending(
                    connection, item.run_id, ErrorCode.LLM_GATEWAY_ERROR
                )
    except Exception as cleanup:
        log.warning("出錯後把 derivation_run 改成 failed 也失敗", error_type=type(cleanup).__name__)


def _record_batch_result(
    actor: Viewer,
    database: Database,
    config: GatewayConfig,
    job: LlmJob,
    item: BatchItemRun,
    batch: tuple[uuid.UUID, str],
    reject_reason: ErrorCode | None,
    output: BaseModel | str | None,
    llm_input: LlmInput | None,
) -> BatchItemOutcome:
    """經 `ai_results.record_batch_llm_result` 寫表頭。`BatchImportStoppedError`（批次被改走，沒寫）
    原樣丟出、不動 run；其他 `Exception` 時盡量把 run 改成 `failed`（有帳就是
    `llm_result_pending`）後原樣丟出；`BaseException`（中斷）不動 run，重跑接著做。"""
    try:
        status = record_batch_llm_result(
            actor,
            database,
            config,
            batch_submission_id=batch[0],
            provider_batch_id=batch[1],
            paper_id=item.key.paper_id,
            run_id=item.run_id,
            lang=job.lang,
            abstract_id=item.abstract_id,
            reject_reason=reject_reason,
            taxonomy_version=job.taxonomy_version,
            context_values_version=job.context_values_version,
            output=output,
            taxonomy=job.taxonomy,
            context_values=job.context_values,
            llm_input=llm_input,
        )
    except BatchImportStoppedError:
        raise
    except Exception as exc:
        _try_fail_batch_run(database, item, batch)
        log.error(
            "寫 Batch 結果失敗",
            task=item.key.task.value,
            run_id=str(item.run_id),
            error_type=type(exc).__name__,
        )
        raise
    if status is NotRecorded.ALREADY_DONE:
        return BatchItemOutcome.ALREADY_DONE
    if status is NotRecorded.SOURCE_CHANGED:
        # 寫表頭前核對到這個來源的摘要已經被移除或換掉：run 已改 failed，表頭不寫。
        return BatchItemOutcome.INPUT_CHANGED
    return _ITEM_OUTCOME[status]


# --- 各步驟 ---------------------------------------------------------------------------------


def _build_request(
    prompt: LoadedPrompt, model: str, content: tuple[CloudSafeText, ...]
) -> LlmRequest:
    settings = prompt.settings
    # schema 類別由 loader 從 `OUTPUT_SCHEMAS` 取出；`LlmRequest` 再核對它在凍結的登記表裡。
    return LlmRequest(
        model=model,
        system=prompt.template,
        content=content,
        max_tokens=settings.max_tokens,
        effort=settings.effort,
        disable_thinking=settings.disable_thinking,
        output_schema=prompt.schema_class,
    )


def _clear_input(
    config: GatewayConfig, job: LlmJob, source: PaperLlmSource
) -> tuple[LlmInput, tuple[CloudSafeText, ...]] | GatewayResult:
    """第 1 步（互動與 Batch 共用）：從資料列推出要送的文字與來源，每段經 `clear_for_cloud` 放行。
    沒有輸入回 `NO_INPUT`；放行擋下回 `BLOCKED`（帶原因代碼）。"""
    try:
        llm_input = build_llm_input(source, job.input_kind)
    except NoLlmInputError:
        return GatewayResult(GatewayOutcome.NO_INPUT)
    try:
        content = tuple(
            clear_for_cloud(block.text, block.source, None, config.cloud_policy)
            for block in llm_input.blocks
        )
    except CloudClearanceError as exc:
        log.info(
            "LLM 輸入放行擋下",
            task=LlmTask(job.task).value,
            source=exc.source.value,
            reason=exc.reason,
        )
        return GatewayResult(GatewayOutcome.BLOCKED, reason=exc.reason)
    return llm_input, content


def _prepare_request(
    config: GatewayConfig,
    job: LlmJob,
    prompt: LoadedPrompt,
    llm_input: LlmInput,
    content: tuple[CloudSafeText, ...],
) -> PreparedLlmRequest | GatewayResult:
    """第 3、4 步（互動與 Batch 共用）：算 `input_sha256`、組 `RunKey` 與 `LlmRequest`、離線保守估計
    輸入 token；超過 `max_input_tokens` 而且工作沒允許回 `TOO_LARGE`。"""
    task = LlmTask(job.task)
    task_model = config.models.task_model(task)
    fingerprint = input_sha256(
        llm_input.blocks,
        task,
        taxonomy_version=job.taxonomy_version,
        context_values_version=job.context_values_version,
    )
    key = RunKey(job.paper_id, task, prompt.version, task_model.model, fingerprint)
    request = _build_request(prompt, task_model.model, content)
    # 送出的 JSON schema 也算進輸入，一起估。
    sent_texts = [system_prompt(request), *(cloud_text(block) for block in request.content)]
    if prompt.schema_class is not None:
        sent_texts.append(frozen_schema_json(prompt.schema_class))
    estimated = estimate_input_tokens(sent_texts, config.models.token_estimate)
    if estimated > config.models.max_input_tokens and not task_model.allow_over_input_limit:
        return GatewayResult(GatewayOutcome.TOO_LARGE, reason=ErrorCode.LLM_INPUT_TOO_LARGE)
    return PreparedLlmRequest(
        job=job,
        prompt=prompt,
        llm_input=llm_input,
        key=key,
        request=request,
        estimated_input_tokens=estimated,
    )


def _run_params(prompt: LoadedPrompt, task: LlmTask) -> dict[str, object]:
    """記進 `derivation_run.params` 的來歷。"""
    settings = prompt.settings
    params: dict[str, object] = {
        "effort": settings.effort,
        "max_tokens": settings.max_tokens,
        "disable_thinking": settings.disable_thinking,
        "output_schema": settings.output_schema,
        # 送出的凍結 schema 字串的雜湊：`Field(description=...)` 這類改動也看得出來（來歷）。
        "output_schema_sha256": prompt.schema_sha256,
    }
    if LlmTask(task) is LlmTask.EXTRACT_MODEL:
        # 萃取 schema 的版本（PRD FR-3「定版並記版本號」，和 prompt 版本一起當版本號；ADR-0034）。
        params["extraction_schema_version"] = EXTRACTION_SCHEMA_VERSION
    return params


def _acquire(
    database: Database,
    config: GatewayConfig,
    prepared: PreparedLlmRequest,
    eval_run_id: uuid.UUID | None,
    *,
    resume_only: bool = False,
    retry_of: uuid.UUID | None = None,
) -> _Claim | BatchClaimOutcome:
    """取得執行資格（互動）：一個短交易裡呼叫 `_claim_locked`，立刻 commit。不用跑回
    `BatchClaimOutcome.SKIPPED`，摘要來源變了回 `INPUT_CHANGED`。`resume_only`（預算不准）時只
    接續、不新增，沒有可接續的就回 `SKIPPED`，所以預算不准時一定不會呼叫模型。"""
    with database.transaction() as connection:
        claim = _claim_locked(
            connection,
            config,
            prepared,
            eval_run_id,
            resume_only=resume_only,
            batch=False,
            retry_of=retry_of,
        )
    return claim


def _claim_locked(
    connection: DbConnection,
    config: GatewayConfig,
    prepared: PreparedLlmRequest,
    eval_run_id: uuid.UUID | None,
    *,
    resume_only: bool,
    batch: bool,
    retry_of: uuid.UUID | None,
) -> _Claim | BatchClaimOutcome:
    """在呼叫端開好的交易裡上鎖、重問 `should_run`，再接續或新增 `running` 的 run（AD-8）。

    - 有 `running`、或（不是評估時）有 `active`／平常流程的 `rejected` → `SKIPPED`。
    - 管理者確認過的重跑（`retry_of` 有值，Story 2.12）：`active` 照樣 `SKIPPED`；只在這組鍵最新的
      一列平常流程表頭（`created_at, id`）就是 `retry_of`、而且仍是 `rejected` 時往下（照常先接續、
      再新增），否則（含查不到任何表頭）`SKIPPED`。看「最新一列表頭」不是「最新一筆 run」：重跑
      被中斷只留下沒有表頭的 failed run，下一次照樣能重跑；同一個確認過的 id 重跑完已經有更新的
      表頭，不會再付錢。
    - 互動：有 `llm_result_pending` 的 run 就改回 `running` 接續（回帶存下輸出的 `_Claim`）；
      `resume_only` 時沒有可接續的就 `SKIPPED`。
    - Batch（`batch=True`）：有可接續的 `llm_result_pending` 就 `RESUMABLE`（留給互動接續，不改、
      不新增，不重付）。
    - 否則新增 `call_mode=config.call_mode` 的 `running` run；部分唯一索引擋下時 `SKIPPED`。
    - 看摘要的（Story 2.12 審查後第 1 點）：最先拿這個摘要來源的**共用**鎖（依來源移除拿獨佔），
      拿到 run 鍵的鎖之後重讀論文，目前摘要已經不是這個來源或不再放行 → `INPUT_CHANGED`（不接續、
      不新增）。鎖順序：來源（共用）→ run 鍵；Batch 規劃在這之前已經拿了全域預算鎖。
    鎖是交易級的，交易結束（commit 或退回）時自動放掉。
    """
    viewer = SystemViewer()
    key = prepared.key
    abstract_source = prepared.llm_input.abstract_source
    if abstract_source is not None:
        # 依來源移除拿獨佔：移除進行中就等它結束，結束後下面的核對看得到摘要已經不在。
        Database.transaction_lock_shared(connection, abstract_source_lock_key(abstract_source))
    # 阻塞的交易級鎖：交易結束（commit 或退回）時自動放掉。
    Database.transaction_lock(connection, run_lock_key(key))
    if abstract_source is not None:
        paper = find_paper_llm_source(viewer, connection, key.paper_id, for_update=False)
        if not abstract_source_usable(paper, abstract_source, config.cloud_policy):
            return BatchClaimOutcome.INPUT_CHANGED
    # 先查 running 再查表頭：READ COMMITTED 下兩句各自取快照，別人的表頭與 run 改 succeeded
    # 在同一個交易 commit。先查表頭再查 running 的話，對方剛好在兩句之間 commit 時兩句都查不到，
    # 就會再付一次錢；這個順序下一定看得到其中一個。
    # 評估也查 running（只看同一個 eval_run_id）：別人剛把 pending 改回 running、離開鎖去
    # 驗證時，這裡找不到 pending，不擋就會新增 run、再付一次錢。評估不查表頭（`should_run`）。
    if find_running_derivation_run_id(viewer, connection, key, eval_run_id) is not None:
        return BatchClaimOutcome.SKIPPED
    if eval_run_id is None:
        blocking = find_blocking_ai_result(viewer, connection, key)
        if blocking is ResultStatus.ACTIVE:
            return BatchClaimOutcome.SKIPPED
        if retry_of is not None:
            # 帶了 retry_of 就一定要核對（Story 2.12 審查後第 3 點）：這組鍵最新的平常流程表頭仍是
            # 確認時那一列 rejected 才往下；不存在（被移除）、換了一列或狀態變了都略過、不呼叫。
            latest = find_latest_ai_result(viewer, connection, key)
            if (
                latest is None
                or latest.id != retry_of
                or latest.status is not ResultStatus.REJECTED
            ):
                return BatchClaimOutcome.SKIPPED
        elif blocking is ResultStatus.REJECTED:
            return BatchClaimOutcome.SKIPPED
    if batch:
        # 已經付過錢、只差寫結果的 run：留給互動接續（不重付），Batch 不新增。
        if find_resumable_derivation_run_id(viewer, connection, key, eval_run_id) is not None:
            return BatchClaimOutcome.RESUMABLE
    else:
        # 已經付過錢、只差寫結果的 run：改回 running，從存下的輸出接續（不再呼叫模型）。
        resumed = update_derivation_run_resumed(connection, key, eval_run_id, abstract_source)
        if resumed is not None:
            saved = find_llm_call_output(viewer, connection, resumed)
            if saved is None:  # 改回 running 的條件已經要求有存下的輸出
                raise RuntimeError("接續的 derivation_run 沒有存下的輸出")
            return _Claim(resumed, saved)
        if resume_only:
            return BatchClaimOutcome.SKIPPED
    job = prepared.job
    run_id = create_derivation_run(
        connection,
        NewDerivationRun(
            key=key,
            prompt_sha256=prepared.prompt.sha256,
            input_kind=prepared.llm_input.input_kind,
            params=_run_params(prepared.prompt, key.task),
            taxonomy_version=job.taxonomy_version,
            context_values_version=job.context_values_version,
            code_version=config.code_version,
            call_mode=config.call_mode,
            eval_run_id=eval_run_id,
            abstract_source=prepared.llm_input.abstract_source,
        ),
    )
    return BatchClaimOutcome.SKIPPED if run_id is None else _Claim(run_id, None)


def _has_resumable_run(
    database: Database,
    config: GatewayConfig,
    job: LlmJob,
    llm_input: LlmInput,
    eval_run_id: uuid.UUID | None,
) -> bool:
    """預算不准時用：這組鍵（評估時還要同一個 `eval_run_id`）有沒有可接續的 `llm_result_pending`
    run。只讀登記表的目前版本、不讀 prompt 檔；這個工作沒有登記 prompt 時當作沒有。"""
    try:
        version = current_prompt_version(job.task)
    except PromptIntegrityError:
        return False
    task = LlmTask(job.task)
    fingerprint = input_sha256(
        llm_input.blocks,
        task,
        taxonomy_version=job.taxonomy_version,
        context_values_version=job.context_values_version,
    )
    key = RunKey(job.paper_id, task, version, config.models.task_model(task).model, fingerprint)
    with database.transaction() as connection:
        found = find_resumable_derivation_run_id(SystemViewer(), connection, key, eval_run_id)
    return found is not None


def _fail_run(database: Database, run_id: uuid.UUID, reason: ErrorCode) -> None:
    """自己的短交易把 run 改成 `failed`（已經不是 `running` 就不改）。"""
    with database.transaction() as connection:
        update_derivation_run_failed(connection, run_id, reason)


def _try_fail_run(database: Database, run_id: uuid.UUID) -> None:
    """出錯後的收尾：盡量把 run 改成 `failed`。已經有存下輸出的 `llm_call` 時記
    `llm_result_pending`（下一次接續、不再付錢），否則記 `llm_gateway_error`。這一步也失敗只記
    日誌（run 停在 running，sweep 之後照同一個規則收），讓原本的例外照樣往上丟。"""
    try:
        with database.transaction() as connection:
            update_derivation_run_failed_or_pending(connection, run_id, ErrorCode.LLM_GATEWAY_ERROR)
    except Exception as cleanup:
        log.warning("出錯後把 derivation_run 改成 failed 也失敗", error_type=type(cleanup).__name__)


def _record_call(
    database: Database,
    config: GatewayConfig,
    run_id: uuid.UUID,
    model: str,
    usage: LlmUsage | None,
    response_id: str | None,
    request_id: str | None,
    *,
    stop_reason: str | None = None,
    raw: Mapping[str, Any] | None = None,
    output: SavedLlmOutput | None,
) -> Decimal | None:
    """自己的短交易記一筆 `llm_call`（連同存下的輸出），回這次的費用（依送出的模型計價）。沒有
    usage 時不記、回 None（這時沒有東西可接續，之後出錯就是 `llm_gateway_error`）。

    `output` 是 None 時不存輸出（問答：`output_text`、`output_reject_reason` 都是 NULL，AD-13）。

    原始回應存不進 jsonb（例如含 NUL、NaN）時改存 NULL，帳照記；接續只用 `output`，不看原始回應。
    """
    if usage is None:
        return None
    cost = llm_call_cost(config.models, model, usage, is_batch=config.call_mode is CallMode.BATCH)
    with database.transaction() as connection:
        create_llm_call(
            connection,
            NewLlmCall(
                run_id=run_id,
                input_tokens=usage.input_tokens,
                output_tokens=usage.output_tokens,
                cache_creation_input_tokens=usage.cache_creation_input_tokens,
                cache_read_input_tokens=usage.cache_read_input_tokens,
                cost_usd=cost.cost_usd,
                price_tier=cost.price_tier.value,
                is_batch=config.call_mode is CallMode.BATCH,
                response_id=response_id,
                request_id=request_id,
                stop_reason=stop_reason,
                raw_response=raw if raw is not None and is_storable_json(dict(raw)) else None,
                output=output,
            ),
        )
    return cost.cost_usd


def _finish(
    actor: Viewer,
    database: Database,
    config: GatewayConfig,
    job: LlmJob,
    prompt: LoadedPrompt,
    run_id: uuid.UUID,
    llm_input: LlmInput,
    saved: SavedLlmOutput,
    cost: Decimal | None,
    resumed: bool,
) -> GatewayResult:
    """8、9：驗證存下的輸出、寫結果。剛呼叫完與接續走同一段。

    驗證丟出 `OutputRejectedError` 以外的例外時盡量把 run 改成 `failed`（有帳就是
    `llm_result_pending`），例外原樣丟出。
    """
    reject_reason = saved.reject_reason
    output: BaseModel | str | None = None
    if saved.text is not None:
        try:
            output = _validated_output(prompt, saved.text, job, llm_input)
        except OutputRejectedError as exc:
            reject_reason = exc.code
        except BaseException:
            _try_fail_run(database, run_id)
            raise
    return _write_result(
        actor, database, config, job, run_id, llm_input, reject_reason, output, cost, resumed
    )


def _validated_output(
    prompt: LoadedPrompt, text: str, job: LlmJob, llm_input: LlmInput
) -> BaseModel | str:
    """Pydantic → domain 驗證 → 存得進資料庫。不過丟 `OutputRejectedError`。"""
    output: BaseModel | str
    if prompt.schema_class is not None:
        try:
            output = prompt.schema_class.model_validate_json(text, strict=True)
        except ValidationError:
            raise OutputRejectedError(ErrorCode.LLM_OUTPUT_INVALID) from None
        storable: object = output.model_dump(mode="json")
    else:
        output = text
        storable = output
    if job.validate_output is not None:
        job.validate_output(output, llm_input)
    check_output_storable(storable)
    return output


def _write_result(
    actor: Viewer,
    database: Database,
    config: GatewayConfig,
    job: LlmJob,
    run_id: uuid.UUID,
    llm_input: LlmInput,
    reject_reason: ErrorCode | None,
    output: BaseModel | str | None,
    cost: Decimal | None,
    resumed: bool,
) -> GatewayResult:
    """經 `ai_results` 寫表頭。失敗時盡量把 run 改成 `failed`（有帳就是 `llm_result_pending`，
    下一次接續），例外原樣丟出。"""
    try:
        status = record_llm_result(
            actor,
            database,
            config,
            paper_id=job.paper_id,
            run_id=run_id,
            lang=job.lang,
            abstract_id=llm_input.abstract_id,
            reject_reason=reject_reason,
            taxonomy_version=job.taxonomy_version,
            context_values_version=job.context_values_version,
            output=output,
            taxonomy=job.taxonomy,
            context_values=job.context_values,
            llm_input=llm_input,
        )
    except AbstractSourceChangedError:
        # 呼叫之後、寫表頭之前這個來源的摘要被移除或換掉：帳照記、表頭不寫（run 已改 failed）。
        return GatewayResult(
            GatewayOutcome.INPUT_CHANGED,
            run_id=run_id,
            reason=ErrorCode.ABSTRACT_SOURCE_CHANGED,
            cost_usd=cost,
            resumed=resumed,
        )
    except BaseException as exc:
        _try_fail_run(database, run_id)
        log.error("寫 AI 結果失敗", task=job.task, error_type=type(exc).__name__)
        raise
    return GatewayResult(
        _RESULT_OUTCOME[status],
        run_id=run_id,
        reason=reject_reason,
        output=None if status is ResultStatus.REJECTED else output,
        cost_usd=cost,
        resumed=resumed,
    )
