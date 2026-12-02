"""中文查詢先翻成英文再檢索（epic-4g、ADR-0068）：呼叫只經 LLM 閘門
（`llm_gateway.run_paperless_text_job`，工作 `query_translate`），這裡管同時進行、翻頁不重翻與
失敗照原文繼續。檢索的入口仍是 `services/retrieval.retrieve`，翻譯結果怎麼用寫在那邊。

- **什麼時候翻**：`config/retrieval.yaml` 的 `query_translate` 打開、而且查詢裡有中日韓文字
  （`domain/retrieval.needs_translation`）才翻；關著或純英文時這個模組完全不會被叫到（不建
  執行緒、不呼叫模型、不寫列）。
- **失敗一律照原文繼續**：任何一種失敗都回一個「沒有翻譯、帶原因代碼」的 `QueryTranslation`，
  不丟錯（`BaseException` 例外）。建了 run 之後的失敗記在 `derivation_run.failure_reason`
  （閘門記）；建 run 之前就停下的（預算、放行、金鑰沒設、設定錯、排不上）只在日誌看得到次數。
- **同時進行**（`translate_alongside`）：翻譯丟給模組層級、有上限的執行緒池（`MAX_WORKERS`
  條，第一次要翻時才建），呼叫端同時做自己的事（原文轉向量）；做完後最多等到翻譯的總時限
  （`query_translate_timeout_seconds`，從丟出翻譯那一刻算起），到了就當逾時
  （`query_translate_wait_timeout`）、照原文繼續，還沒開始的翻譯工作取消。翻譯那條執行緒自己也
  知道截止時間（閘門的 `deadline`）：排到時已經過了就不碰資料庫、不呼叫；建完 run 要呼叫前過了
  也不呼叫；模型晚於截止才回來，run 記 `query_translate_late`（帳照記）。排不進執行緒池或取結果時
  出錯也照原文繼續（`query_translate_error`）。翻譯工作要等搜尋那一邊確認「送出成功」才會碰資料庫、
  呼叫模型（`_Ticket`：執行緒起不來時工作可能已經排進池子，之後被別的執行緒撿去做；Codex 複查 N2）。
  行程收工時 `shutdown_translation_pool` 關池，之後再也不收新的翻譯（Codex 複查 N1）。
- **翻頁不重翻**：行程內的小快取（`_TranslationCache`：最多 `CACHE_MAX_ENTRIES` 筆、每筆存活
  `CACHE_TTL_SECONDS` 秒），鍵是行程內亂數的 HMAC
  （`domain/fingerprints.query_translation_cache_key`），值只有翻譯或失敗代碼，不存查詢原文；
  **失敗也存**，存活期間同一句查詢都照原文，翻頁的排名才一致。存的是搜尋那一邊「最後用了什麼」
  （逾時就存逾時），不是翻譯執行緒之後才拿到的結果。
- **只收這個模組產生的翻譯**：`QueryTranslation` 帶封條
  （`domain/fingerprints.query_translation_seal`，行程內亂數 `_SEAL_SALT`）；`retrieve` 收評估
  先算好的翻譯時用 `check_translation` 核對，自己建的、換過內容的都不收（比照查詢向量的封條）。
- 日誌只記長度、有沒有中文、結果代碼與有沒有呼叫模型，不記查詢字與翻譯結果。

連線：翻譯執行緒寫帳（預算檢查、建 run、記帳、收尾，每步一個短交易）和請求執行緒轉向量同時要
連線；兩邊都不會拿著連線等對方（請求執行緒等翻譯時沒有開著交易），所以不會互等，最多多用一條。
"""

import hmac
import secrets
import threading
import time
from collections import OrderedDict
from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from functools import partial
from typing import Final

import structlog

from radar.domain.ai_outputs import GatewayConfig, LlmTask
from radar.domain.budget import BudgetConfig
from radar.domain.errors import ErrorCode
from radar.domain.fingerprints import query_translation_cache_key, query_translation_seal
from radar.domain.prompts import PromptFormatError, PromptIntegrityError
from radar.domain.query_translation import validate_translation
from radar.domain.retrieval import RetrievalConfig, query_log_facts
from radar.domain.viewer import SystemViewer
from radar.ports import LlmProvider
from radar.repo.db import Database
from radar.services.budget import BudgetGuard
from radar.services.llm_gateway import TextJobOutcome, run_paperless_text_job

log = structlog.get_logger(__name__)

# 翻譯執行緒最多幾條：api 的連線池是 8 條，翻譯最多占一半，搜尋自己的查詢向量與讀取永遠有連線。
MAX_WORKERS: Final = 4
# 快取最多幾筆、每筆存活多久（秒）：一頁 20 篇，翻到第 5 頁大約一兩分鐘；10 分鐘夠翻完一次搜尋，
# 又不會讓一次逾時的失敗擋太久。
CACHE_MAX_ENTRIES: Final = 256
CACHE_TTL_SECONDS: Final = 600.0

# 封條與快取鍵的亂數（每個行程各自產生、不存不印）。
_SEAL_SALT: Final = secrets.token_bytes(32)
_CACHE_SALT: Final = secrets.token_bytes(32)


@dataclass(frozen=True)
class QueryTranslationSetup:
    """翻譯要的設定與依賴（行程啟動時組好）：翻譯專用的 `LlmProvider`（`timeout`、`deadline` 不超過
    翻譯的總時限）、閘門設定、預算設定與預算用的時鐘（台北月份）。"""

    provider: LlmProvider
    gateway: GatewayConfig
    budget: BudgetConfig
    clock: Callable[[], datetime]


@dataclass(frozen=True, slots=True)
class QueryTranslation:
    """一句查詢的翻譯結果：`text` 是驗過的英文（失敗是 None，`reason` 是原因代碼）。`called`：
    這次有沒有真的呼叫模型；`cost_usd`：有記帳時的費用（評估的報告用）。只由這個模組產生（帶封條
    `seal`）。查詢字與翻譯不進 `repr`（不小心印出來也不會漏）。"""

    query: str = field(repr=False)
    text: str | None = field(repr=False)
    reason: ErrorCode | None
    called: bool
    cost_usd: Decimal | None
    seal: bytes = field(repr=False)

    @property
    def succeeded(self) -> bool:
        return self.text is not None


def _make(
    query: str,
    text: str | None,
    reason: ErrorCode | None,
    *,
    called: bool = False,
    cost_usd: Decimal | None = None,
) -> QueryTranslation:
    if (text is None) == (reason is None):
        raise ValueError("翻譯與原因代碼要剛好一個有值")
    return QueryTranslation(
        query=query,
        text=text,
        reason=reason,
        called=called,
        cost_usd=cost_usd,
        seal=query_translation_seal(
            _SEAL_SALT, query, text, None if reason is None else reason.value
        ),
    )


def check_translation(value: object, query: str) -> QueryTranslation:
    """`value` 要是這個模組產生的 `QueryTranslation`（封條對得上），而且是 `query` 的翻譯。

    Raises:
        ValueError: 不是這個模組產生的、內容被換過，或不是這句查詢的翻譯。
    """
    if not isinstance(value, QueryTranslation) or not hmac.compare_digest(
        value.seal,
        query_translation_seal(
            _SEAL_SALT,
            value.query,
            value.text,
            None if value.reason is None else ErrorCode(value.reason).value,
        ),
    ):
        raise ValueError("translation 不是 translate_query 產生的")
    if value.query != query:
        raise ValueError("translation 不是這句查詢的翻譯")
    return value


# --- 快取 -------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class _Entry:
    text: str | None
    reason: ErrorCode | None
    expires_at: float


class _TranslationCache:
    """行程內、有上限、有存活時間的翻譯快取（見模組說明）。鍵是 HMAC，值只有翻譯或失敗代碼。"""

    def __init__(
        self,
        *,
        max_entries: int = CACHE_MAX_ENTRIES,
        ttl_seconds: float = CACHE_TTL_SECONDS,
        monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        self._max_entries = max_entries
        self._ttl = ttl_seconds
        self._monotonic = monotonic
        self._entries: OrderedDict[bytes, _Entry] = OrderedDict()
        self._lock = threading.Lock()

    def get(self, query: str) -> QueryTranslation | None:
        key = query_translation_cache_key(_CACHE_SALT, query)
        with self._lock:
            entry = self._entries.get(key)
            if entry is None:
                return None
            if entry.expires_at <= self._monotonic():
                del self._entries[key]
                return None
            self._entries.move_to_end(key)
        return _make(query, entry.text, entry.reason)

    def put(self, query: str, translation: QueryTranslation) -> None:
        key = query_translation_cache_key(_CACHE_SALT, query)
        entry = _Entry(translation.text, translation.reason, self._monotonic() + self._ttl)
        with self._lock:
            self._entries[key] = entry
            self._entries.move_to_end(key)
            while len(self._entries) > self._max_entries:
                self._entries.popitem(last=False)

    def clear(self) -> None:
        with self._lock:
            self._entries.clear()


_CACHE: Final = _TranslationCache()

# --- 執行緒池 ----------------------------------------------------------------------------------

_executor: ThreadPoolExecutor | None = None
_executor_lock: Final = threading.Lock()
# 收工了（`shutdown_translation_pool` 在鎖裡設）：之後 `_submit()` 一律丟錯、不再建新池、不再送件，
# 翻譯專用的 provider 才能安心關（Codex 複查 N1、複查二 R4）。
_closed = False


class TranslationPoolClosedError(RuntimeError):
    """行程正在收工，翻譯的執行緒池不再收新工作（搜尋照原文繼續）。"""

    def __init__(self) -> None:
        super().__init__("翻譯的執行緒池已經關了")


def _submit[**P](
    job: Callable[P, QueryTranslation], *args: P.args, **kwargs: P.kwargs
) -> Future[QueryTranslation]:
    """把一件翻譯工作送進翻譯用的執行緒池（第一次要翻時才建池；關著翻譯的行程永遠不建）。

    看「已經收工」、建池、`submit` 都在同一把鎖裡（Codex 複查二 R4）：收工端在鎖裡標記之後，不可能
    再有送件成功；標記之前送成功的，收工時照 `shutdown` 的規則取消或等它做完。`submit` 只排進佇列、
    必要時起一條執行緒，不等工作，所以持鎖的時間很短；收工端不在鎖裡等池子（不會互等）。

    Raises:
        TranslationPoolClosedError: 已經收工（`shutdown_translation_pool` 之後）。
        Exception: `submit` 自己丟的（例如執行緒起不來）。
    """
    global _executor
    with _executor_lock:
        if _closed:
            raise TranslationPoolClosedError()
        if _executor is None:
            _executor = ThreadPoolExecutor(
                max_workers=MAX_WORKERS, thread_name_prefix="query-translate"
            )
        return _executor.submit(job, *args, **kwargs)


# --- 翻譯 -------------------------------------------------------------------------------------


class _Ticket:
    """一件翻譯工作「送出成功了沒」：`submit` 回來（成功或丟錯）時由搜尋那一邊決定，翻譯工作
    開始時先等它。`ThreadPoolExecutor.submit` 會先把工作排進佇列、再起執行緒；執行緒起不來時
    `submit` 丟錯，工作卻留在佇列裡，之後被別的執行緒撿去做。搜尋那一邊這時已經照原文繼續，所以
    這件工作要放棄、不碰資料庫、不呼叫模型（Codex 複查 N2）。"""

    def __init__(self) -> None:
        self._decided = threading.Event()
        self._accepted = False

    def decide(self, *, accepted: bool) -> None:
        self._accepted = accepted
        self._decided.set()

    def wait(self, deadline: float) -> bool | None:
        """等搜尋那一邊決定（最多等到截止時間）：True＝送出成功、False＝確認被拒、None＝到截止
        還沒收到確認（Codex 複查二 R5：兩種要分開記）。"""
        if not self._decided.wait(max(0.0, deadline - time.monotonic())):
            return None
        return self._accepted


def _ticketed_job(
    ticket: _Ticket,
    database: Database,
    setup: QueryTranslationSetup,
    config: RetrievalConfig,
    query: str,
    deadline: float,
) -> QueryTranslation:
    """執行緒池裡跑的翻譯工作：送出確認成功才翻。不碰資料庫、不呼叫模型的兩種（Codex 複查二 R5）：

    - 確認被拒（`submit` 丟錯）：`query_translate_error`，不寫「翻譯：結束」（搜尋那一邊已經記了
      `query_translate_error`）。
    - 到截止還沒收到確認（送件拖過截止）：和「排到時已經過了截止」同一種，
      `query_translate_not_started`，照樣寫「翻譯：結束」。
    """
    accepted = ticket.wait(deadline)
    if accepted is None:
        return _finished(query, _make(query, None, ErrorCode.QUERY_TRANSLATE_NOT_STARTED))
    if not accepted:
        return _make(query, None, ErrorCode.QUERY_TRANSLATE_ERROR)
    return translate_query(database, setup, config, query, deadline=deadline)


def translate_query(
    database: Database,
    setup: QueryTranslationSetup | None,
    config: RetrievalConfig,
    query: str,
    *,
    deadline: float | None = None,
) -> QueryTranslation:
    """把驗過的查詢字（`domain/retrieval.clean_search_query` 的結果）翻成英文，回翻譯或失敗的原因；
    不丟錯（見模組說明）。`deadline` 是 `time.monotonic()` 的截止時間；None＝從現在算翻譯的總時限。
    `setup` 是 None（api 沒有 Anthropic 金鑰）時回 `query_translate_not_configured`、不呼叫。"""
    if setup is None:
        translation = _make(query, None, ErrorCode.QUERY_TRANSLATE_NOT_CONFIGURED)
    elif deadline is not None and time.monotonic() >= deadline:
        # 排到時已經過了截止時間（搜尋那邊已經不等了）：不查預算、不借資料庫連線、不呼叫
        # （Codex 審查 M3）。
        translation = _make(query, None, ErrorCode.QUERY_TRANSLATE_NOT_STARTED)
    else:
        if deadline is None:
            deadline = time.monotonic() + float(config.query_translate_timeout_seconds)
        translation = _call_gateway(database, setup, config, query, deadline)
    return _finished(query, translation)


def _finished(query: str, translation: QueryTranslation) -> QueryTranslation:
    """寫「翻譯：結束」（結果代碼、有沒有呼叫、長度與有沒有中文；不記查詢字與翻譯），回
    `translation`。"""
    log.info(
        "翻譯：結束",
        outcome="succeeded" if translation.reason is None else translation.reason.value,
        called=translation.called,
        **query_log_facts(query),
    )
    return translation


def _call_gateway(
    database: Database,
    setup: QueryTranslationSetup,
    config: RetrievalConfig,
    query: str,
    deadline: float,
) -> QueryTranslation:
    if LlmTask.QUERY_TRANSLATE not in setup.gateway.models.tasks:
        # `config/models.yaml` 沒有這個工作：設定錯，沒有呼叫模型。
        return _make(query, None, ErrorCode.QUERY_TRANSLATE_MISCONFIGURED)
    try:
        result = run_paperless_text_job(
            SystemViewer(),
            database,
            setup.provider,
            setup.gateway,
            LlmTask.QUERY_TRANSLATE,
            query,
            validate_output=partial(validate_translation, max_length=config.query_max_length),
            budget_allows=BudgetGuard(database, setup.budget, setup.clock),
            deadline=deadline,
        )
    except PromptIntegrityError, PromptFormatError:
        # prompt 檔或登記不對：設定錯，沒有呼叫模型、沒寫列。
        return _make(query, None, ErrorCode.QUERY_TRANSLATE_MISCONFIGURED)
    except Exception as exc:
        # 例外訊息可能含連線資訊或內容，只記類別名稱。
        log.error("翻譯時出了非預期的錯，照原文繼續", error_type=type(exc).__name__)
        return _make(query, None, ErrorCode.QUERY_TRANSLATE_ERROR)
    match result.outcome:
        case TextJobOutcome.SUCCEEDED:
            return _make(query, result.text, None, called=True, cost_usd=result.cost_usd)
        case TextJobOutcome.DEFERRED_BUDGET:
            reason = ErrorCode.QUERY_TRANSLATE_BUDGET_DEFERRED
        case TextJobOutcome.NOT_STARTED:
            reason = ErrorCode.QUERY_TRANSLATE_NOT_STARTED
        case _ if result.reason is ErrorCode.LLM_GATEWAY_ERROR:
            # 閘門在呼叫之後出了非預期的錯（run 記 `llm_gateway_error`）：日誌照樣是
            # `query_translate_error`，但保留呼叫過與帳本的費用（Codex 審查 M9）。
            reason = ErrorCode.QUERY_TRANSLATE_ERROR
        case _:
            reason = result.reason or ErrorCode.QUERY_TRANSLATE_ERROR
    return _make(query, None, reason, called=result.called, cost_usd=result.cost_usd)


def translate_alongside[T](
    database: Database,
    setup: QueryTranslationSetup | None,
    config: RetrievalConfig,
    query: str,
    work: Callable[[], T],
) -> tuple[T, QueryTranslation]:
    """翻譯和 `work`（呼叫端自己的事，例如原文轉向量）同時進行，回（`work` 的結果, 翻譯）。

    - 快取有這句查詢（成功或失敗）：不翻、只做 `work`。
    - `setup` 是 None：不丟執行緒，直接當 `query_translate_not_configured`。
    - 否則翻譯丟進執行緒池、呼叫端做 `work`，做完最多等到總時限（從丟出那一刻算），等不到就是
      `query_translate_wait_timeout`。結果（含失敗）存進快取。
    `work` 丟的錯原樣往外丟（這時不存快取；翻譯那條執行緒照樣做完並自己記帳）。
    """
    cached = _CACHE.get(query)
    if cached is not None:
        _log_used(query, cached, cached=True)
        return work(), cached
    if setup is None:
        translation = translate_query(database, None, config, query)
        _CACHE.put(query, translation)
        _log_used(query, translation, cached=False)
        return work(), translation
    deadline = time.monotonic() + float(config.query_translate_timeout_seconds)
    future: Future[QueryTranslation] | None = None
    ticket = _Ticket()
    try:
        future = _submit(_ticketed_job, ticket, database, setup, config, query, deadline)
    except Exception as exc:
        # 排不進執行緒池（執行緒起不來、行程正在關）：照原文繼續（Codex 審查 H1）。工作可能已經排進
        # 佇列，由 ticket 叫它放棄（Codex 複查 N2）；先通知、再寫日誌，日誌卡住也不會讓那件工作占著
        # 執行緒等（Codex 複查二 R5）。
        ticket.decide(accepted=False)
        log.error("翻譯排不進執行緒池，照原文繼續", error_type=type(exc).__name__)
    except BaseException:
        ticket.decide(accepted=False)
        raise
    else:
        ticket.decide(accepted=True)
    value = work()
    if future is None:
        translation = _make(query, None, ErrorCode.QUERY_TRANSLATE_ERROR)
    else:
        translation = _wait_for(future, query, deadline)
    _CACHE.put(query, translation)
    _log_used(query, translation, cached=False)
    return value, translation


def _wait_for(future: Future[QueryTranslation], query: str, deadline: float) -> QueryTranslation:
    """最多等到截止時間拿翻譯結果。`Future.result` 等不到與工作自己丟的內建 `TimeoutError` 是同一個
    例外類別，要分開：工作做完、而且丟出的就是它自己的例外，才算工作出錯（`query_translate_error`），
    其他才是等不到（Codex 複查 N3）。"""
    try:
        return future.result(timeout=max(0.0, deadline - time.monotonic()))
    except TimeoutError as exc:
        if not _raised_by_job(future, exc):
            # 還沒開始的就取消（不再借資料庫連線；Codex 審查 M3）；已經開始的照樣做完、自己記帳。
            future.cancel()
            return _make(query, None, ErrorCode.QUERY_TRANSLATE_WAIT_TIMEOUT)
        error: Exception = exc
    except Exception as exc:
        error = exc
    # 取結果時的其他錯（被取消、翻譯那邊非預期地丟錯，含它自己的 `TimeoutError`）：照原文繼續
    # （Codex 審查 H1）。
    log.error("拿翻譯結果時出了非預期的錯，照原文繼續", error_type=type(error).__name__)
    return _make(query, None, ErrorCode.QUERY_TRANSLATE_ERROR)


def _raised_by_job(future: Future[QueryTranslation], error: TimeoutError) -> bool:
    """`error` 是不是工作自己丟的（工作已做完、沒被取消，而且它的例外就是這一個）。"""
    return future.done() and not future.cancelled() and future.exception(timeout=0) is error


def _log_used(query: str, translation: QueryTranslation, *, cached: bool) -> None:
    log.info(
        "檢索：翻譯",
        outcome="succeeded" if translation.reason is None else translation.reason.value,
        cached=cached,
        **query_log_facts(query),
    )


def shutdown_translation_pool() -> None:
    """行程收工時關翻譯的執行緒池（api 的啟停流程呼叫；Codex 審查 M4）：還沒開始的工作取消、正在
    做的（呼叫模型、記帳）等它做完。先在鎖裡標「已經收工」，之後（包括收尾期間還在跑的請求）一律
    不再建新池、不再收新的翻譯，搜尋照原文繼續（`query_translate_error`）；所以這個函式回來之後，
    不會再有翻譯工作用到翻譯專用的 provider（Codex 複查 N1）。送件（`_submit`）和這個標記用同一把
    鎖，標記之後不可能再送件成功（Codex 複查二 R4）；等池子在鎖外面做（不和送件互等）。沒建過池就
    只標記。"""
    global _executor, _closed
    with _executor_lock:
        _closed = True
        pool, _executor = _executor, None
    if pool is not None:
        pool.shutdown(wait=True, cancel_futures=True)


def clear_translation_cache() -> None:
    """清空翻頁用的快取（測試用；正式程式不呼叫）。"""
    _CACHE.clear()
