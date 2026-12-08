"""Anthropic 的 `LlmProvider`（AD-8、AD-9、ADR-0009、ADR-0029）：全專案唯一的 Anthropic 連接點。

- 入口先 `snapshot_llm_request`（檢查後重建副本，之後只讀副本）：不是 `LlmRequest`、或裡面
  有不是 `CloudSafeText` 的文字，在送出任何請求前丟 `NotCloudSafeError`；`model` 不在白名單、
  `output_schema` 不是模型類別也送不出去。
- 請求：`POST {base_url}/v1/messages`，系統提示是 `system_prompt(request)`（固定聲明開頭），
  單一 user 訊息、每個 `CloudSafeText` 一個 text 區塊。不給工具；不送 temperature、top_p、
  top_k 與 assistant prefill（Haiku 5.5 會回 400）。effort、結構化輸出放 `output_config`，
  關思考是 `thinking={"type": "disabled"}`。
- SDK client 明確帶 `api_key` 與 `base_url`（沒帶時 SDK 會讀 `ANTHROPIC_API_KEY`、
  `ANTHROPIC_BASE_URL` 與設定檔；明確帶了就不讀這幾個），`max_retries=0`（重試只在這裡用 stamina
  做）、`open_telemetry=False`。注意：`anthropic==2.7.0` 不管帶什麼都還是會讀
  `ANTHROPIC_CUSTOM_HEADERS`（設了就多送那些標頭）與 `ANTHROPIC_WEBHOOK_SIGNING_KEY`
  （ADR-0029 取捨）。
- 回應：用 `with_raw_response` 拿原始本文與 `request-id`，自己用 Pydantic 驗形狀
  （`extra="ignore"`）轉成 `Completion`，交給 `interpret_completion` 判讀。
- 錯誤對應（一律 `from None`，訊息只有狀態碼或錯誤類別，不含 key、文件內容與模型輸出）：
  - 401、403、404 → `LlmConfigurationError`；400、413、422 與其他 4xx → `LlmInvalidRequestError`；
  - 408 與讀寫逾時 → `LlmTimeoutError`；429 → `LlmRateLimitedError`；409、5xx（含 529）→
    `LlmServerError`；連不上 → `LlmConnectionError`。
- 每次失敗的嘗試（含重試的每一次與 Batch 送出）記一筆警告日誌：只有錯誤類別、狀態碼、錯誤本文的
  `error.type`（只收 `^[a-z_]{1,64}$`）與本文頂層鍵（只收英數底線），不記訊息與內容（Story 2.10）。
- 重試：只重試 `LlmTransientError`，最多 `attempts` 次（含第一次）；帶 `Retry-After` 時不超過
  `retry_after_max` 秒就照它等，超過就不再重試、丟出最後一次的錯誤（不提早重送）。
  `deadline`（秒）是含所有重試的總時限（交給 stamina 的 `timeout`），預設 None 不限。
  `attempts` 屬性讀得到這個次數（試跑的最壞花費＝單次上限 × attempts，Story 2.10）。
- 串流（`stream_complete`，Story 5.2、ADR-0072）：`messages.create(..., stream=True)`，參數和
  `complete` 一樣（只多 `stream`）。開連線（拿到回應標頭之前）的失敗照 `complete` 的規則重試；開始
  收事件之後不重試。事件用 SDK 的 `Stream.raw_events` 拿原始的 SSE，自己用 Pydantic 驗形狀（和
  `complete` 一樣不靠 SDK 不驗證的物件；事件格式對照過 SDK 2.7.0 的 `types/raw_*_event.py`）：
  拿到回應標頭先回 `LlmStreamOpened`（帶 request ID）；`message_start` → `LlmStreamStarted`（確切
  的輸入 token）；`text` 區塊的 `text_delta` → `LlmStreamText`（追蹤區塊開關：`content_block_stop`
  之後同一個索引再來字是格式不對）；`message_delta` → `LlmStreamUsage`（累計用量），並記下最後的
  `stop_reason`；`message_stop`（資料驗過）之後照 `interpret_completion` 判讀、回
  `LlmStreamFinished`。`message_stop` 前沒有 `message_delta` → 不帶 usage 的格式不對（開始時的
  數字不當確切值，閘門改用估的）。沒有東西要交的事件（`ping`、區塊開關、思考的字、不認得的事件）
  交一個 `LlmStreamProgress`，開串流的每次重試之前也交一個：閘門每收到一個事件都看取消旗標，供應商
  只送 `ping` 時也停得下來（審查 C2）。`error` 事件 → 限流是
  `LlmRateLimitedError`、其餘 `LlmServerError`；沒等到 `message_stop` 就斷了、中途讀取逾時或連線
  錯誤 → `LlmConnectionError`／`LlmTimeoutError`。開始收事件之後的錯誤都帶 request ID。呼叫端
  `close()` 這個 generator 時關掉回應（不再讀，連線跟著斷，供應商就停止生成）。
- Batch（`submit_batch`，Story 2.9、ADR-0041）：`POST {base_url}/v1/messages/batches`，每筆
  `{"custom_id", "params"}`，`params` 和 `complete` 送的一樣（同一份系統提示、訊息、思考與輸出
  設定）。**只送一次、不重試**（建立批次沒有冪等鍵）；錯誤沿用 `to_llm_error`；回應用 Pydantic 驗
  `id`（`^[A-Za-z0-9_-]{1,128}$`）與 `type`（`message_batch`），驗不過丟
  `LlmMalformedResponseError`（id 的格式對時帶在 `response_id`，給人工確認用）。
- Batch 結果匯入（Story 2.11、ADR-0043）：
  - `retrieve_batch`：`GET {base_url}/v1/messages/batches/{id}`（`with_raw_response.retrieve`），
    暫時性錯誤照 `complete` 的規則重試；回應用 Pydantic 驗（`processing_status` 只收
    `in_progress`、`canceling`、`ended`，時間要帶時區，`request_counts` 五種計數都要有），驗不過丟
    `LlmMalformedResponseError`。
  - `batch_results`：`with_streaming_response.results`（SDK 先查一次批次、再下載 `results_url`），
    `iter_lines()` 逐行自己解析，**不重試**；一行看不懂就回 `malformed`（讀得到 usage 時帶上），
    不丟錯；下載途中的錯誤照 `to_llm_error` 換成 domain 的錯誤。
  - 錯誤、日誌都不帶結果的內容（模型輸出、錯誤訊息）。
"""

import json
import re
from collections.abc import Generator, Iterator, Mapping, Sequence
from types import TracebackType
from typing import Final, Literal, Self

import anthropic
import httpx2
import stamina
import structlog
from anthropic.types import MessageParam, OutputConfigParam, TextBlockParam
from anthropic.types.message_create_params import MessageCreateParamsNonStreaming
from anthropic.types.messages.batch_create_params import Request as BatchRequestParam
from pydantic import (
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    ValidationError,
    model_validator,
)

from radar.adapters.heartbeat import parse_retry_after
from radar.domain.llm import (
    BatchProcessingStatus,
    BatchRequestCounts,
    Completion,
    CompletionBlock,
    LlmBatchRequest,
    LlmBatchResult,
    LlmBatchResultKind,
    LlmBatchStatus,
    LlmConfigurationError,
    LlmConnectionError,
    LlmError,
    LlmInvalidRequestError,
    LlmMalformedResponseError,
    LlmRateLimitedError,
    LlmRequest,
    LlmResult,
    LlmServerError,
    LlmStreamEvent,
    LlmStreamFinished,
    LlmStreamOpened,
    LlmStreamProgress,
    LlmStreamStarted,
    LlmStreamText,
    LlmStreamUsage,
    LlmTimeoutError,
    LlmTransientError,
    LlmUsage,
    interpret_completion,
    snapshot_llm_batch_request,
    snapshot_llm_request,
    system_prompt,
)
from radar.domain.llm_batches import PROVIDER_BATCH_ID_PATTERN, PROVIDER_MAX_REQUESTS
from radar.domain.policy import cloud_text

ANTHROPIC_BASE_URL: Final = "https://api.anthropic.com"
CONFIGURATION_STATUSES: Final = frozenset({401, 403, 404})
SERVER_STATUSES: Final = frozenset({409})
# 失敗嘗試的日誌只收這種名稱（錯誤本文的 `error.type` 與頂層鍵），其他寫 `<?>`。
_ERROR_TYPE: Final = re.compile(r"[a-z_]{1,64}")
_BODY_KEY: Final = re.compile(r"[A-Za-z0-9_]{1,64}")
# 供應商的 batch ID 與 custom_id 的格式（custom_id 照官方「1～64 個英數字、`-`、`_`」）。
_BATCH_ID: Final = re.compile(PROVIDER_BATCH_ID_PATTERN)
_CUSTOM_ID: Final = re.compile(r"[A-Za-z0-9_-]{1,64}")

log = structlog.get_logger(__name__)


# --- 回應形狀（只取用得到的欄位，其餘忽略） ----------------------------------------------------


class _Usage(BaseModel):
    model_config = ConfigDict(extra="ignore", strict=True, frozen=True)

    input_tokens: int = Field(ge=0)
    output_tokens: int = Field(ge=0)
    cache_creation_input_tokens: int | None = Field(default=None, ge=0)
    cache_read_input_tokens: int | None = Field(default=None, ge=0)

    def to_domain(self) -> LlmUsage:
        return LlmUsage(
            input_tokens=self.input_tokens,
            output_tokens=self.output_tokens,
            cache_creation_input_tokens=self.cache_creation_input_tokens or 0,
            cache_read_input_tokens=self.cache_read_input_tokens or 0,
        )


class _Block(BaseModel):
    model_config = ConfigDict(extra="ignore", strict=True, frozen=True)

    type: str = Field(min_length=1)
    text: str | None = None

    @model_validator(mode="after")
    def _text_block_has_text(self) -> Self:
        if self.type == "text" and self.text is None:
            raise ValueError("text 區塊沒有 text")
        return self


class _StopDetails(BaseModel):
    model_config = ConfigDict(extra="ignore", strict=True, frozen=True)

    type: str
    category: str | None = None


class _Message(BaseModel):
    model_config = ConfigDict(extra="ignore", strict=True, frozen=True)

    id: str = Field(min_length=1)
    type: str = Field(pattern=r"^message$")
    role: str = Field(pattern=r"^assistant$")
    model: str = Field(min_length=1)
    content: list[_Block]
    stop_reason: str | None
    stop_details: _StopDetails | None = None
    usage: _Usage


# --- 串流事件的形狀（只取用得到的欄位，其餘忽略；Story 5.2） ---------------------------------


class _StartMessage(BaseModel):
    model_config = ConfigDict(extra="ignore", strict=True, frozen=True)

    id: str = Field(min_length=1)
    model: str = Field(min_length=1)
    usage: _Usage


class _StreamStart(BaseModel):
    model_config = ConfigDict(extra="ignore", strict=True, frozen=True)

    message: _StartMessage


class _BlockStart(BaseModel):
    model_config = ConfigDict(extra="ignore", strict=True, frozen=True)

    index: int = Field(ge=0)
    content_block: _Block


class _Delta(BaseModel):
    model_config = ConfigDict(extra="ignore", strict=True, frozen=True)

    type: str = Field(min_length=1)
    text: str | None = None


class _BlockDelta(BaseModel):
    model_config = ConfigDict(extra="ignore", strict=True, frozen=True)

    index: int = Field(ge=0)
    delta: _Delta


class _BlockStop(BaseModel):
    model_config = ConfigDict(extra="ignore", strict=True, frozen=True)

    index: int = Field(ge=0)


class _MessageStop(BaseModel):
    model_config = ConfigDict(extra="ignore", strict=True, frozen=True)

    type: Literal["message_stop"]


class _MessageDeltaBody(BaseModel):
    model_config = ConfigDict(extra="ignore", strict=True, frozen=True)

    stop_reason: str | None = None
    stop_details: _StopDetails | None = None


class _DeltaUsage(BaseModel):
    model_config = ConfigDict(extra="ignore", strict=True, frozen=True)

    output_tokens: int = Field(ge=0)
    input_tokens: int | None = Field(default=None, ge=0)
    cache_creation_input_tokens: int | None = Field(default=None, ge=0)
    cache_read_input_tokens: int | None = Field(default=None, ge=0)


class _MessageDelta(BaseModel):
    model_config = ConfigDict(extra="ignore", strict=True, frozen=True)

    delta: _MessageDeltaBody
    usage: _DeltaUsage

    def merged_usage(self, started: LlmUsage) -> LlmUsage:
        """累計用量；這個事件沒給的欄位沿用開始時的數字。"""
        final = self.usage
        return LlmUsage(
            input_tokens=(
                final.input_tokens if final.input_tokens is not None else started.input_tokens
            ),
            output_tokens=final.output_tokens,
            cache_creation_input_tokens=(
                final.cache_creation_input_tokens
                if final.cache_creation_input_tokens is not None
                else started.cache_creation_input_tokens
            ),
            cache_read_input_tokens=(
                final.cache_read_input_tokens
                if final.cache_read_input_tokens is not None
                else started.cache_read_input_tokens
            ),
        )


def _stream_event[T: BaseModel](model: type[T], data: str, event: str, request_id: str | None) -> T:
    """一個串流事件的 `data` → 形狀。驗不過丟 `LlmMalformedResponseError`（訊息只有事件名稱與欄位
    路徑，不含內容）。"""
    try:
        return model.model_validate_json(data)
    except ValidationError as exc:
        problems = "、".join(
            f"{'.'.join(str(part) for part in error['loc']) or '（最上層）'}：{error['type']}"
            for error in exc.errors(include_input=False, include_url=False, include_context=False)
        )
        raise LlmMalformedResponseError(
            f"串流事件 {event} 的格式不對（{problems}）", request_id=request_id
        ) from None


def _stream_error_event(data: str, request_id: str | None) -> LlmError:
    """串流中途的 `error` 事件 → domain 的錯誤（限流是 `LlmRateLimitedError`，其餘當服務端
    錯誤）。"""
    try:
        body: object = json.loads(data)
    except ValueError, RecursionError:
        body = None
    error_type = _api_error_type(body)
    if error_type == "rate_limit_error":
        return LlmRateLimitedError("串流中途收到錯誤事件", request_id=request_id)
    return LlmServerError("串流中途收到錯誤事件", request_id=request_id)


def to_completion(body: bytes, request_id: str | None) -> Completion:
    """把 200 回應的本文轉成 `Completion`。

    Raises:
        LlmMalformedResponseError: 不是合法 JSON 或缺必要欄位；本文裡的 `usage`、`id` 驗得過時
            照樣帶上，讓閘門記帳。訊息只有欄位路徑與錯誤種類，不含內容。
    """
    try:
        data = json.loads(body)
    except ValueError, RecursionError:
        raise LlmMalformedResponseError("回應不是合法的 JSON", request_id=request_id) from None
    if not isinstance(data, dict):
        raise LlmMalformedResponseError("回應不是 JSON 物件", request_id=request_id)
    return _completion_from_data(data, request_id)


def _completion_from_data(data: Mapping[str, object], request_id: str | None) -> Completion:
    """已經解析成 JSON 物件的訊息 → `Completion`（`to_completion` 與 Batch 結果的 succeeded 共用）。

    Raises:
        LlmMalformedResponseError: 缺必要欄位或型別不對（同 `to_completion`）。
    """
    try:
        message = _Message.model_validate(data)
    except ValidationError as exc:
        problems = "、".join(
            f"{'.'.join(str(part) for part in error['loc']) or '（最上層）'}：{error['type']}"
            for error in exc.errors(include_input=False, include_url=False, include_context=False)
        )
        response_id = data.get("id")
        raise LlmMalformedResponseError(
            f"回應格式不對（{problems}）",
            request_id=request_id,
            response_id=response_id if isinstance(response_id, str) else None,
            usage=_best_effort_usage(data.get("usage")),
        ) from None
    category = (
        message.stop_details.category
        if message.stop_details is not None and message.stop_details.type == "refusal"
        else None
    )
    return Completion(
        response_id=message.id,
        model=message.model,
        stop_reason=message.stop_reason,
        blocks=tuple(
            CompletionBlock(type=block.type, text=block.text if block.type == "text" else None)
            for block in message.content
        ),
        usage=message.usage.to_domain(),
        request_id=request_id,
        refusal_category=category,
        raw=dict(data),
    )


def _best_effort_usage(value: object) -> LlmUsage | None:
    try:
        return _Usage.model_validate(value).to_domain()
    except ValidationError:
        return None


class _MessageBatch(BaseModel):
    """建立批次的回應：只取 `id` 與 `type`（其餘忽略）。"""

    model_config = ConfigDict(extra="ignore", strict=True, frozen=True)

    id: str = Field(pattern=PROVIDER_BATCH_ID_PATTERN)
    type: Literal["message_batch"]


def to_batch_id(body: bytes, request_id: str | None) -> str:
    """把建立批次的 200 回應轉成供應商的 batch ID。

    Raises:
        LlmMalformedResponseError: 不是合法 JSON、不是物件、`id` 格式不對或 `type` 不是
            `message_batch`。`id` 本身格式對時帶在 `response_id`（批次可能已經建好，給人工確認）。
            訊息只有欄位路徑與錯誤種類，不含內容。
    """
    try:
        data = json.loads(body)
    except ValueError, RecursionError:
        raise LlmMalformedResponseError("回應不是合法的 JSON", request_id=request_id) from None
    if not isinstance(data, dict):
        raise LlmMalformedResponseError("回應不是 JSON 物件", request_id=request_id)
    try:
        batch = _MessageBatch.model_validate(data)
    except ValidationError as exc:
        problems = "、".join(
            f"{'.'.join(str(part) for part in error['loc']) or '（最上層）'}：{error['type']}"
            for error in exc.errors(include_input=False, include_url=False, include_context=False)
        )
        candidate = data.get("id")
        try:
            response_id = _MessageBatch.model_validate(
                {"id": candidate, "type": "message_batch"}
            ).id
        except ValidationError:
            response_id = None
        raise LlmMalformedResponseError(
            f"建立批次的回應格式不對（{problems}）",
            request_id=request_id,
            response_id=response_id,
        ) from None
    return batch.id


class _RequestCounts(BaseModel):
    """查批次回應裡的 `request_counts`（五種都要有、不小於 0 的整數）。"""

    model_config = ConfigDict(extra="ignore", strict=True, frozen=True)

    processing: int = Field(ge=0)
    succeeded: int = Field(ge=0)
    errored: int = Field(ge=0)
    canceled: int = Field(ge=0)
    expired: int = Field(ge=0)


class _BatchStatus(BaseModel):
    """查批次的回應：只取用得到的欄位（其餘忽略）。不是真的錄的，形狀照官方文件。
    `request_counts` 必填：匯入時拿它核對結果檔讀到的行數（截短的串流不判缺項）。"""

    model_config = ConfigDict(extra="ignore", strict=True, frozen=True)

    id: str = Field(pattern=PROVIDER_BATCH_ID_PATTERN)
    type: Literal["message_batch"]
    processing_status: Literal["in_progress", "canceling", "ended"]
    request_counts: _RequestCounts
    created_at: AwareDatetime
    expires_at: AwareDatetime
    ended_at: AwareDatetime | None = None
    results_url: str | None = None


def to_batch_status(body: bytes, request_id: str | None) -> LlmBatchStatus:
    """把查批次的 200 回應轉成 `LlmBatchStatus`。

    Raises:
        LlmMalformedResponseError: 不是合法 JSON、不是物件、缺欄位、`processing_status` 不認得或時間
            沒有時區。訊息只有欄位路徑與錯誤種類，不含內容。
    """
    try:
        data = json.loads(body)
    except ValueError, RecursionError:
        raise LlmMalformedResponseError("回應不是合法的 JSON", request_id=request_id) from None
    if not isinstance(data, dict):
        raise LlmMalformedResponseError("回應不是 JSON 物件", request_id=request_id)
    try:
        # JSON 模式：時間字串照 ISO 8601 解析（strict 的 Python 模式不收字串）。
        batch = _BatchStatus.model_validate_json(body)
    except ValidationError as exc:
        problems = "、".join(
            f"{'.'.join(str(part) for part in error['loc']) or '（最上層）'}：{error['type']}"
            for error in exc.errors(include_input=False, include_url=False, include_context=False)
        )
        raise LlmMalformedResponseError(
            f"查批次的回應格式不對（{problems}）", request_id=request_id
        ) from None
    return LlmBatchStatus(
        provider_batch_id=batch.id,
        processing_status=BatchProcessingStatus(batch.processing_status),
        created_at=batch.created_at,
        expires_at=batch.expires_at,
        ended_at=batch.ended_at,
        results_available=bool(batch.results_url),
        request_counts=BatchRequestCounts(
            processing=batch.request_counts.processing,
            succeeded=batch.request_counts.succeeded,
            errored=batch.request_counts.errored,
            canceled=batch.request_counts.canceled,
            expired=batch.request_counts.expired,
        ),
    )


def to_batch_result(line: str | bytes) -> LlmBatchResult:
    """結果 JSONL 的一行 → `LlmBatchResult`。看不懂的不丟錯，回 `malformed`／`unreadable`。

    - `custom_id` 不是字串或不符合官方格式時是 None（呼叫端只計數）。
    - `succeeded`：`message` 照 `to_completion` 的規則驗；驗不過是 `malformed`（讀得到 usage 時
      帶上，讓呼叫端照樣記帳）。
    - `errored`：`error_type` 取 `result.error.error.type`（官方的標準錯誤形狀），沒有時取
      `result.error.type`（不是 `error` 時）；不符合 `^[a-z_]{1,64}$` 的是 None。
    - 不是 JSON 物件、其他 `type`（含沒有）：`unreadable`。
    """
    try:
        data = json.loads(line)
    except ValueError, RecursionError:
        return LlmBatchResult(None, LlmBatchResultKind.UNREADABLE)
    if not isinstance(data, dict):
        return LlmBatchResult(None, LlmBatchResultKind.UNREADABLE)
    raw_custom_id = data.get("custom_id")
    custom_id = (
        raw_custom_id
        if isinstance(raw_custom_id, str) and _CUSTOM_ID.fullmatch(raw_custom_id)
        else None
    )
    result = data.get("result")
    kind = result.get("type") if isinstance(result, dict) else None
    if not isinstance(result, dict) or kind not in ("succeeded", "errored", "canceled", "expired"):
        return LlmBatchResult(custom_id, LlmBatchResultKind.UNREADABLE)
    if kind == "succeeded":
        message = result.get("message")
        if not isinstance(message, dict):
            return LlmBatchResult(custom_id, LlmBatchResultKind.MALFORMED)
        try:
            completion = _completion_from_data(message, None)
        except LlmMalformedResponseError as exc:
            return LlmBatchResult(custom_id, LlmBatchResultKind.MALFORMED, usage=exc.usage)
        return LlmBatchResult(
            custom_id, LlmBatchResultKind.SUCCEEDED, completion=completion, usage=completion.usage
        )
    if kind == "errored":
        return LlmBatchResult(
            custom_id, LlmBatchResultKind.ERRORED, error_type=_batch_error_type(result.get("error"))
        )
    if kind == "canceled":
        return LlmBatchResult(custom_id, LlmBatchResultKind.CANCELED)
    return LlmBatchResult(custom_id, LlmBatchResultKind.EXPIRED)


def _batch_error_type(error: object) -> str | None:
    if not isinstance(error, dict):
        return None
    inner = error.get("error")
    value = inner.get("type") if isinstance(inner, dict) else error.get("type")
    if value == "error":
        return None
    return value if isinstance(value, str) and _ERROR_TYPE.fullmatch(value) else None


def _check_batch_id(provider_batch_id: object) -> str:
    if not isinstance(provider_batch_id, str) or not _BATCH_ID.fullmatch(provider_batch_id):
        raise ValueError("provider_batch_id 格式不對")
    return provider_batch_id


# --- SDK 例外 → domain 錯誤 ------------------------------------------------------------------


def to_llm_error(exc: anthropic.AnthropicError) -> LlmError:
    """SDK 的例外換成 domain 的錯誤。只取狀態碼、`request-id` 與 `Retry-After`，不取訊息。"""
    if isinstance(exc, anthropic.APIStatusError):
        status = exc.status_code
        request_id = exc.request_id
        detail = f"HTTP {status}"
        retry_after = parse_retry_after(exc.response.headers.get("retry-after"))
        if status in CONFIGURATION_STATUSES or status < 400:
            return LlmConfigurationError(detail, status=status, request_id=request_id)
        if status == 408:
            return LlmTimeoutError(
                detail, status=status, request_id=request_id, retry_after=retry_after
            )
        if status == 429:
            return LlmRateLimitedError(
                detail, status=status, request_id=request_id, retry_after=retry_after
            )
        if status in SERVER_STATUSES or status >= 500:
            return LlmServerError(
                detail, status=status, request_id=request_id, retry_after=retry_after
            )
        return LlmInvalidRequestError(detail, status=status, request_id=request_id)
    if isinstance(exc, anthropic.APITimeoutError):
        return LlmTimeoutError("逾時")
    if isinstance(exc, anthropic.APIConnectionError):
        return LlmConnectionError("連線錯誤")
    if isinstance(exc, anthropic.APIResponseValidationError):
        return LlmMalformedResponseError("回應格式不對（SDK 驗證）")
    # 例如讀不到憑證（CredentialsError）：不是重試能解決的，停下來讓人處理。
    return LlmConfigurationError(f"SDK 錯誤（{type(exc).__name__}）")


# --- 失敗嘗試的日誌（Story 2.10、ADR-0042） ----------------------------------------------------


def _api_error_type(body: object) -> str | None:
    """錯誤本文的 `error.type`（例如 `rate_limit_error`）；不符合 `^[a-z_]{1,64}$` 的寫 `<?>`。"""
    if not isinstance(body, dict):
        return None
    error = body.get("error")
    if not isinstance(error, dict) or "type" not in error:
        return None
    value = error["type"]
    return value if isinstance(value, str) and _ERROR_TYPE.fullmatch(value) else "<?>"


def _body_keys(body: object) -> list[str] | None:
    """錯誤本文的頂層鍵（排好序）；不符合 `^[A-Za-z0-9_]{1,64}$` 的寫 `<?>`。"""
    if not isinstance(body, dict):
        return None
    return sorted(
        key if isinstance(key, str) and _BODY_KEY.fullmatch(key) else "<?>" for key in body
    )


def _log_failed_attempt(operation: str, error: LlmError, exc: BaseException | None) -> None:
    """每次失敗的嘗試記一筆警告：只有操作、錯誤類別、狀態碼、`error.type` 與本文的頂層鍵。
    不記錯誤訊息、本文內容、金鑰與送出的文件（重試的每一次都記，`--verbose` 看得到發生過幾次）。"""
    body = exc.body if isinstance(exc, anthropic.APIStatusError) else None
    log.warning(
        "Anthropic 請求失敗",
        operation=operation,
        error_class=type(error).__name__,
        http_status=error.status,
        api_error_type=_api_error_type(body),
        body_keys=_body_keys(body),
    )


# --- adapter -------------------------------------------------------------------------------


class AnthropicLlmProvider:
    """呼叫 Anthropic Messages API 的 `LlmProvider`。用完呼叫 `close()`（或用 `with`）。"""

    def __init__(
        self,
        api_key: str,
        *,
        timeout: float,
        attempts: int,
        retry_wait_initial: float,
        retry_wait_max: float,
        retry_wait_jitter: float,
        retry_after_max: float,
        deadline: float | None = None,
        base_url: str = ANTHROPIC_BASE_URL,
        transport: httpx2.BaseTransport | None = None,
    ) -> None:
        if not isinstance(api_key, str) or not api_key:
            raise ValueError("api_key 不能是空的")
        if attempts < 1:
            raise ValueError("attempts 至少是 1")
        if deadline is not None and deadline <= 0:
            raise ValueError("deadline 要大於 0 或是 None")
        self._deadline = deadline
        self._base_url = base_url
        self._attempts = attempts
        self._retry_wait_initial = retry_wait_initial
        self._retry_wait_max = retry_wait_max
        self._retry_wait_jitter = retry_wait_jitter
        self._retry_after_max = retry_after_max
        http_client = (
            None if transport is None else httpx2.Client(transport=transport, timeout=timeout)
        )
        self._client = anthropic.Anthropic(
            api_key=api_key,
            base_url=base_url,
            timeout=timeout,
            max_retries=0,
            open_telemetry=False,
            http_client=http_client,
        )

    @property
    def attempts(self) -> int:
        """`complete` 每個請求最多送幾次（含第一次；`submit_batch` 不重試）。試跑的最壞花費照它算
        （Story 2.10）。"""
        return self._attempts

    def __repr__(self) -> str:
        # 不印 key。
        return f"AnthropicLlmProvider(base_url={self._base_url!r})"

    def close(self) -> None:
        self._client.close()

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        self.close()

    def complete(self, request: LlmRequest) -> LlmResult:
        """送一次請求，回判讀好的結果（錯誤見 `radar.ports.LlmProvider.complete`）。"""
        # 檢查後重建一份副本，之後只讀這一份（檢查與送出之間沒有時間差）。
        checked = snapshot_llm_request(request)
        for attempt in stamina.retry_context(
            on=self._backoff,
            attempts=self._attempts,
            # 含所有重試的總時限（AD-8 的硬性時間上限）；超過就不再重試，丟出最後一次的錯誤。
            # 失敗後才檢查總時限、沒超過就等完退避再試，正在進行的那一次也不會被打斷（最壞是
            # deadline + 最長的一次等待 + timeout 秒，見 Settings.anthropic_deadline）。None＝不限。
            timeout=self._deadline,
            wait_initial=self._retry_wait_initial,
            wait_max=self._retry_wait_max,
            wait_jitter=self._retry_wait_jitter,
        ):
            with attempt:
                completion = self._create_once(checked)
        return interpret_completion(checked, completion)

    def _backoff(self, error: Exception) -> bool | float:
        """stamina 的退避判斷：不重試回 False；照一般退避回 True；照 `Retry-After` 回秒數。

        對方要等的超過 `retry_after_max`：回 False，不等也不提早重送，最後一次的錯誤照常往外丟。
        """
        if not isinstance(error, LlmTransientError):
            return False
        if error.retry_after is None:
            return True
        if error.retry_after > self._retry_after_max:
            return False
        return error.retry_after

    def stream_complete(self, request: LlmRequest) -> Generator[LlmStreamEvent]:
        """送一次請求、邊收邊回（錯誤見 `radar.ports.LlmProvider.stream_complete`）。"""
        checked = snapshot_llm_request(request)
        for attempt in stamina.retry_context(
            on=self._backoff,
            attempts=self._attempts,
            timeout=self._deadline,
            wait_initial=self._retry_wait_initial,
            wait_max=self._retry_wait_max,
            wait_jitter=self._retry_wait_jitter,
        ):
            if attempt.num > 1:
                # 重試之前（退避等完之後）交回控制權：呼叫端看到取消旗標就 `close()`，不再重試
                # （審查 C2）。
                yield LlmStreamProgress()
            with attempt:
                stream = self._open_stream(checked)
        with stream:
            yield LlmStreamOpened(request_id=stream.response.headers.get("request-id"))
            yield from self._read_stream(checked, stream.response)

    def _open_stream(
        self, request: LlmRequest
    ) -> anthropic.Stream[anthropic.types.RawMessageStreamEvent]:
        """送出串流請求、拿到回應標頭（還沒讀任何事件）；失敗時丟 domain 的錯誤。"""
        output_config = _output_config(request)
        try:
            return self._client.messages.create(
                model=request.model,
                max_tokens=request.max_tokens,
                system=system_prompt(request),
                messages=_messages(request),
                output_config=output_config if output_config else anthropic.omit,
                thinking={"type": "disabled"} if request.disable_thinking else anthropic.omit,
                stream=True,
            )
        except anthropic.AnthropicError as exc:
            error = to_llm_error(exc)
            _log_failed_attempt("messages.stream", error, exc)
            raise error from None
        except httpx2.TimeoutException:
            error = LlmTimeoutError("讀取回應逾時")
            _log_failed_attempt("messages.stream", error, None)
            raise error from None
        except httpx2.HTTPError as exc:
            error = LlmConnectionError(f"連線錯誤（{type(exc).__name__}）")
            _log_failed_attempt("messages.stream", error, None)
            raise error from None

    def _read_stream(
        self, request: LlmRequest, response: httpx2.Response
    ) -> Generator[LlmStreamEvent]:
        """逐個讀 SSE 事件（見模組說明）。不重試；錯誤都帶 request ID。"""
        request_id = response.headers.get("request-id")
        started: LlmStreamStarted | None = None
        text_blocks: set[int] = set()  # 出現過的文字區塊
        open_blocks: set[int] = set()  # 還開著的文字區塊
        texts: list[str] = []
        delta: _MessageDelta | None = None
        try:
            for sse in anthropic.Stream.raw_events(response):
                event = sse.event
                # 每個供應商事件都交一個事件出去；沒有東西要交的（`ping` 等）交進度（審查 C2）。
                out: LlmStreamEvent = LlmStreamProgress()
                if event is None or event == "ping":
                    pass
                elif event == "error":
                    raise _stream_error_event(sse.data, request_id)
                elif started is None:
                    if event != "message_start":
                        raise LlmMalformedResponseError(
                            "串流的第一個事件不是 message_start", request_id=request_id
                        )
                    start = _stream_event(_StreamStart, sse.data, event, request_id).message
                    started = LlmStreamStarted(
                        response_id=start.id,
                        request_id=request_id,
                        model=start.model,
                        usage=start.usage.to_domain(),
                    )
                    out = started
                elif event == "content_block_start":
                    block = _stream_event(_BlockStart, sse.data, event, request_id)
                    if block.content_block.type == "text":
                        text_blocks.add(block.index)
                        open_blocks.add(block.index)
                        if block.content_block.text:
                            texts.append(block.content_block.text)
                            out = LlmStreamText(block.content_block.text)
                elif event == "content_block_delta":
                    piece = _stream_event(_BlockDelta, sse.data, event, request_id)
                    if piece.delta.type == "text_delta" and piece.index in text_blocks:
                        if piece.index not in open_blocks:
                            raise LlmMalformedResponseError(
                                "串流的文字區塊關掉之後又來字", request_id=request_id
                            )
                        if piece.delta.text is None:
                            raise LlmMalformedResponseError(
                                "串流的 text_delta 沒有 text", request_id=request_id
                            )
                        if piece.delta.text:
                            texts.append(piece.delta.text)
                            out = LlmStreamText(piece.delta.text)
                elif event == "content_block_stop":
                    stopped = _stream_event(_BlockStop, sse.data, event, request_id)
                    open_blocks.discard(stopped.index)
                elif event == "message_delta":
                    delta = _stream_event(_MessageDelta, sse.data, event, request_id)
                    out = LlmStreamUsage(delta.merged_usage(started.usage))
                elif event == "message_stop":
                    _stream_event(_MessageStop, sse.data, event, request_id)
                    break
                yield out
            else:
                raise LlmConnectionError("串流沒有等到 message_stop 就結束", request_id=request_id)
        except LlmError as failure:
            _log_failed_attempt("messages.stream", failure, None)
            raise
        except anthropic.AnthropicError as exc:
            error = to_llm_error(exc)
            _log_failed_attempt("messages.stream", error, exc)
            raise error from None
        except httpx2.TimeoutException:
            error = LlmTimeoutError("讀取串流逾時", request_id=request_id)
            _log_failed_attempt("messages.stream", error, None)
            raise error from None
        except httpx2.HTTPError as exc:
            error = LlmConnectionError(
                f"串流連線錯誤（{type(exc).__name__}）", request_id=request_id
            )
            _log_failed_attempt("messages.stream", error, None)
            raise error from None
        if started is None:
            raise LlmMalformedResponseError("串流沒有 message_start", request_id=request_id)
        if delta is None:
            # 只有開始時的用量：不當確切值（不帶 usage），閘門照已收到的字估（審查 C6、A2）。
            error = LlmMalformedResponseError(
                "串流的 message_stop 之前沒有 message_delta", request_id=request_id
            )
            _log_failed_attempt("messages.stream", error, None)
            raise error
        yield LlmStreamFinished(
            interpret_completion(request, _stream_completion(started, delta, text_blocks, texts))
        )

    def submit_batch(self, requests: Sequence[LlmBatchRequest]) -> str:
        """建一個 Message Batch，回供應商的 batch ID（錯誤見
        `radar.ports.LlmProvider.submit_batch`）。只送一次，不重試。"""
        if isinstance(requests, (str, bytes, bytearray)) or not isinstance(requests, Sequence):
            raise TypeError("submit_batch 收 LlmBatchRequest 的序列")
        # 檢查後重建每一筆的副本，之後只讀副本（檢查與送出之間沒有時間差）。
        checked = [snapshot_llm_batch_request(item) for item in requests]
        if not checked:
            raise ValueError("submit_batch 至少要有一筆請求")
        if len(checked) > PROVIDER_MAX_REQUESTS:
            raise ValueError(f"一批最多 {PROVIDER_MAX_REQUESTS} 個請求")
        if len({item.custom_id for item in checked}) != len(checked):
            raise ValueError("同一批的 custom_id 不能重複")
        body: list[BatchRequestParam] = [
            {"custom_id": item.custom_id, "params": _batch_params(item.request)} for item in checked
        ]
        try:
            raw = self._client.messages.batches.with_raw_response.create(requests=body)
            data = raw.read()
        except anthropic.AnthropicError as exc:
            error = to_llm_error(exc)
            _log_failed_attempt("batches", error, exc)
            raise error from None
        except httpx2.TimeoutException:
            error = LlmTimeoutError("讀取回應逾時")
            _log_failed_attempt("batches", error, None)
            raise error from None
        except httpx2.HTTPError as exc:
            error = LlmConnectionError(f"連線錯誤（{type(exc).__name__}）")
            _log_failed_attempt("batches", error, None)
            raise error from None
        return to_batch_id(data, raw.request_id)

    def retrieve_batch(self, provider_batch_id: str) -> LlmBatchStatus:
        """查一個 Message Batch 的狀態（錯誤見 `radar.ports.LlmProvider.retrieve_batch`）。
        暫時性錯誤照 `complete` 的規則重試。"""
        batch_id = _check_batch_id(provider_batch_id)
        for attempt in stamina.retry_context(
            on=self._backoff,
            attempts=self._attempts,
            timeout=self._deadline,
            wait_initial=self._retry_wait_initial,
            wait_max=self._retry_wait_max,
            wait_jitter=self._retry_wait_jitter,
        ):
            with attempt:
                body, request_id = self._retrieve_once(batch_id)
        return to_batch_status(body, request_id)

    def batch_results(self, provider_batch_id: str) -> Iterator[LlmBatchResult]:
        """逐行下載一個已結束批次的結果（錯誤見 `radar.ports.LlmProvider.batch_results`）。串流、
        不重試；第一次取下一行時才送出請求。"""
        return self._stream_results(_check_batch_id(provider_batch_id))

    def _retrieve_once(self, batch_id: str) -> tuple[bytes, str | None]:
        try:
            raw = self._client.messages.batches.with_raw_response.retrieve(batch_id)
            data = raw.read()
        except anthropic.AnthropicError as exc:
            error = to_llm_error(exc)
            _log_failed_attempt("batches.retrieve", error, exc)
            raise error from None
        except httpx2.TimeoutException:
            error = LlmTimeoutError("讀取回應逾時")
            _log_failed_attempt("batches.retrieve", error, None)
            raise error from None
        except httpx2.HTTPError as exc:
            error = LlmConnectionError(f"連線錯誤（{type(exc).__name__}）")
            _log_failed_attempt("batches.retrieve", error, None)
            raise error from None
        return data, raw.request_id

    def _stream_results(self, batch_id: str) -> Iterator[LlmBatchResult]:
        try:
            with self._client.messages.batches.with_streaming_response.results(
                batch_id
            ) as response:
                for line in response.iter_lines():
                    if line.strip():
                        yield to_batch_result(line)
        except anthropic.AnthropicError as exc:
            error = to_llm_error(exc)
            _log_failed_attempt("batches.results", error, exc)
            raise error from None
        except httpx2.TimeoutException:
            error = LlmTimeoutError("下載結果逾時")
            _log_failed_attempt("batches.results", error, None)
            raise error from None
        except httpx2.HTTPError as exc:
            error = LlmConnectionError(f"連線錯誤（{type(exc).__name__}）")
            _log_failed_attempt("batches.results", error, None)
            raise error from None

    def _create_once(self, request: LlmRequest) -> Completion:
        """送一次請求並轉成 `Completion`；失敗時丟 domain 的錯誤。"""
        output_config = _output_config(request)
        try:
            raw = self._client.messages.with_raw_response.create(
                model=request.model,
                max_tokens=request.max_tokens,
                system=system_prompt(request),
                messages=_messages(request),
                output_config=output_config if output_config else anthropic.omit,
                thinking={"type": "disabled"} if request.disable_thinking else anthropic.omit,
            )
            body = raw.read()
        except anthropic.AnthropicError as exc:
            error = to_llm_error(exc)
            _log_failed_attempt("messages", error, exc)
            raise error from None
        except httpx2.TimeoutException:
            # 讀本文時才逾時（SDK 沒有包起來的）。
            error = LlmTimeoutError("讀取回應逾時")
            _log_failed_attempt("messages", error, None)
            raise error from None
        except httpx2.HTTPError as exc:
            # 讀本文時才斷線之類（SDK 沒有包起來的）：當成連線錯誤，可以重試。
            error = LlmConnectionError(f"連線錯誤（{type(exc).__name__}）")
            _log_failed_attempt("messages", error, None)
            raise error from None
        return to_completion(body, raw.request_id)


def _stream_completion(
    started: LlmStreamStarted,
    delta: _MessageDelta,
    text_blocks: set[int],
    texts: list[str],
) -> Completion:
    """串流收完 → `Completion`（交給 `interpret_completion` 判讀）。用量照 `message_delta` 的
    累計數（它沒給的欄位沿用 `message_start` 的）。"""
    details = delta.delta.stop_details
    return Completion(
        response_id=started.response_id,
        model=started.model,
        stop_reason=delta.delta.stop_reason,
        blocks=(CompletionBlock(type="text", text="".join(texts)),) if text_blocks else (),
        usage=delta.merged_usage(started.usage),
        request_id=started.request_id,
        refusal_category=(
            details.category if details is not None and details.type == "refusal" else None
        ),
        raw=None,
    )


# --- 請求本體（`complete` 與 `submit_batch` 共用） ---------------------------------------------


def _output_config(request: LlmRequest) -> OutputConfigParam:
    """effort 與結構化輸出（沒有就是空的）。"""
    output_config: OutputConfigParam = {}
    if request.effort is not None:
        output_config["effort"] = request.effort
    schema = request.output_json_schema()
    if schema is not None:
        output_config["format"] = {"type": "json_schema", "schema": schema}
    return output_config


def _messages(request: LlmRequest) -> list[MessageParam]:
    """單一 user 訊息，每個 `CloudSafeText` 一個 text 區塊。"""
    # 文字一律經 policy 的 cloud_text 拿：號碼不在放行登記裡（被硬改過）就丟錯、不送出。
    content: list[TextBlockParam] = [
        {"type": "text", "text": cloud_text(block)} for block in request.content
    ]
    return [{"role": "user", "content": content}]


def _batch_params(request: LlmRequest) -> MessageCreateParamsNonStreaming:
    """Batch 每一筆的 `params`：和 `complete` 送的一樣；沒有的設定不放鍵（不送 `stream`）。"""
    params: MessageCreateParamsNonStreaming = {
        "model": request.model,
        "max_tokens": request.max_tokens,
        "system": system_prompt(request),
        "messages": _messages(request),
    }
    output_config = _output_config(request)
    if output_config:
        params["output_config"] = output_config
    if request.disable_thinking:
        params["thinking"] = {"type": "disabled"}
    return params
