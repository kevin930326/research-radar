"""`LlmProvider` 的替身：照順序回準備好的回覆，不連網路。

- `replies`：每次呼叫用掉一個。是 `Completion` 就走和真實 adapter 同一個 `interpret_completion`
  （拒答、截斷、格式不對丟同一批錯誤）；是 `LlmError` 就原樣丟出（模擬逾時、限流、金鑰錯）。
- 入口同樣先 `snapshot_llm_request`（檢查後重建副本）：傳 `str` 會丟 `NotCloudSafeError`，
  而且不會記進 `requests`、不會用掉回覆。`requests` 記的是重建的副本（和原請求相等）。
- 每次合法的請求記在 `requests`。回覆用完還被呼叫時丟 `FakeRepliesExhaustedError`。
- `fake_completion(text, ...)` 產生一個 `Completion`（內容是測試自己編的）。
- `submit_batch`（Story 2.9）：`batch_replies` 每次用掉一個；是字串就當成供應商的 batch ID 回傳，
  是例外就原樣丟出（模擬 429、逾時、回應看不懂）。入口同樣先檢查、重建每一筆
  （`snapshot_llm_batch_request`）；合法的呼叫記在 `batch_requests`（每次一個 tuple）。回覆用完
  還被呼叫時丟 `FakeRepliesExhaustedError`。
- `retrieve_batch`／`batch_results`（Story 2.11）：`batch_statuses[供應商 batch ID]` 是依序要回的
  狀態（`LlmBatchStatus`，或要丟的 `LlmError`）；每次查用掉一個，只剩最後一個時一直回它。
  `batch_result_lines[供應商 batch ID]` 是結果的每一行（`LlmBatchResult`，或下載到這裡要丟的例外，
  模擬斷線）；每次下載都從頭回整份。沒準備的 ID：查狀態丟 404 的 `LlmConfigurationError`、下載丟
  `FakeRepliesExhaustedError`。查過的 ID 記在 `retrieved`、下載過的記在 `downloaded`。
  `fake_batch_status(...)` 產生一個狀態。假的狀態與結果都不是真的錄的，形狀照官方文件。
- `stream_complete`（Story 5.2、ADR-0072）：吃**同一種**排好的回覆（所以 `complete` 的測試不用
  改）。`Completion` 的文字照 `stream_chunk_size` 個字元一段切開，依序送 `LlmStreamOpened` →
  `LlmStreamStarted` → `LlmStreamText`… → `LlmStreamFinished`（結尾照 `interpret_completion` 判讀，
  拒答、截斷照樣在結尾丟，帶 `Completion` 的用量）；`LlmError` 在第一個事件之前丟（模擬連不上）。
  不送 `LlmStreamUsage`（中途的累計用量由 Anthropic adapter 的測試與閘門的假 HTTP 測試守）。
  測試可以指定：
  - `stream_chunk_size`：每段幾個字元（建構時給，之後也可以改屬性）；
  - `stream_error_after`：`(段數, 錯誤)`，下一次串流送完這麼多段後丟這個錯誤（模擬中途斷線、
    供應商送錯誤事件），用過就清掉；
  - `on_stream_chunk`：每送出一段之前在取字的執行緒裡呼叫（帶目前總段數），讓測試用事件同步。
  `streamed_chunks` 是所有串流一共被要了幾段文字；`streams_stopped_early` 是幾條串流沒送到
  `LlmStreamFinished` 就結束（呼叫端 `close()`、`stream_error_after` 丟錯、結尾判讀丟錯都算）。
- `fake_stream_of(result)`：把一個已判讀的 `LlmResult` 切成串流事件（給只有 `complete` 的測試
  替身補 `stream_complete` 用）。
"""

from collections import deque
from collections.abc import Callable, Generator, Iterable, Iterator, Mapping, Sequence
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any

from radar.domain.llm import (
    BatchProcessingStatus,
    BatchRequestCounts,
    Completion,
    CompletionBlock,
    LlmBatchRequest,
    LlmBatchResult,
    LlmBatchStatus,
    LlmConfigurationError,
    LlmError,
    LlmRequest,
    LlmResult,
    LlmStreamEvent,
    LlmStreamFinished,
    LlmStreamOpened,
    LlmStreamStarted,
    LlmStreamText,
    LlmUsage,
    interpret_completion,
    snapshot_llm_batch_request,
    snapshot_llm_request,
)

FAKE_MODEL = "claude-haiku-5-5"
FAKE_STREAM_CHUNK_SIZE = 8
_DAY = timedelta(hours=24)
_HOUR = timedelta(hours=1)


class FakeRepliesExhaustedError(AssertionError):
    """替身沒有準備好的回覆了（測試少準備了回覆，或程式多呼叫了一次）。"""


def fake_completion(
    text: str | None,
    *,
    stop_reason: str | None = "end_turn",
    thinking: bool = False,
    usage: LlmUsage | None = None,
    response_id: str = "msg_fake_0001",
    request_id: str | None = "req_fake_0001",
    model: str = FAKE_MODEL,
    refusal_category: str | None = None,
    raw: Mapping[str, Any] | None = None,
) -> Completion:
    """一個假的 `Completion`。

    `text=None` 表示沒有 text 區塊；`thinking=True` 在前面放一個 `thinking` 區塊（Haiku 5.5 的
    思考預設開，回應可能先有它）。
    """
    blocks: list[CompletionBlock] = []
    if thinking:
        blocks.append(CompletionBlock(type="thinking"))
    if text is not None:
        blocks.append(CompletionBlock(type="text", text=text))
    return Completion(
        response_id=response_id,
        model=model,
        stop_reason=stop_reason,
        blocks=tuple(blocks),
        usage=usage or LlmUsage(input_tokens=100, output_tokens=20),
        request_id=request_id,
        refusal_category=refusal_category,
        raw=raw,
    )


def _pieces(text: str, size: int) -> list[str]:
    if size < 1:
        raise ValueError("stream_chunk_size 至少是 1")
    return [text[start : start + size] for start in range(0, len(text), size)]


def _started(
    response_id: str, request_id: str | None, model: str, usage: LlmUsage
) -> LlmStreamStarted:
    # 開始時的輸出 token 只是個小數字（照供應商 `message_start` 的樣子）；輸入是確切的。
    return LlmStreamStarted(
        response_id=response_id,
        request_id=request_id,
        model=model,
        usage=replace(usage, output_tokens=min(usage.output_tokens, 1)),
    )


def fake_stream_of(
    result: LlmResult, *, chunk_size: int = FAKE_STREAM_CHUNK_SIZE
) -> Generator[LlmStreamEvent]:
    """把一個已判讀的 `LlmResult` 切成串流事件（連線開好 → 開始 → 每 `chunk_size` 個字元一段 →
    結束）。"""
    yield LlmStreamOpened(result.request_id)
    yield _started(result.response_id, result.request_id, result.model, result.usage)
    for piece in _pieces(result.text, chunk_size):
        yield LlmStreamText(piece)
    yield LlmStreamFinished(replace(result, raw=None))


def fake_batch_status(
    provider_batch_id: str,
    processing_status: BatchProcessingStatus = BatchProcessingStatus.ENDED,
    *,
    created_at: datetime = datetime(2026, 11, 15, 4, 0, tzinfo=UTC),
    expires_at: datetime | None = None,
    ended_at: datetime | None = None,
    results_available: bool | None = None,
    request_counts: BatchRequestCounts | None = None,
) -> LlmBatchStatus:
    """一個假的批次狀態（不是真的錄的，形狀照官方文件）。`expires_at` 預設建立＋24 小時；
    `results_available` 預設「已結束就有」；`ended_at` 預設已結束時是建立＋1 小時；
    `request_counts` 預設不給（匯入就不核對結果的行數）。"""
    ended = processing_status is BatchProcessingStatus.ENDED
    return LlmBatchStatus(
        provider_batch_id=provider_batch_id,
        processing_status=processing_status,
        created_at=created_at,
        expires_at=expires_at or created_at + _DAY,
        ended_at=ended_at or (created_at + _HOUR if ended else None),
        results_available=ended if results_available is None else results_available,
        request_counts=request_counts,
    )


class FakeLlmProvider:
    """照順序回準備好的回覆。"""

    def __init__(
        self,
        replies: Iterable[Completion | LlmError] = (),
        *,
        batch_replies: Iterable[str | BaseException] = (),
        stream_chunk_size: int = FAKE_STREAM_CHUNK_SIZE,
    ) -> None:
        self._replies: deque[Completion | LlmError] = deque(replies)
        self.stream_chunk_size = stream_chunk_size
        self.stream_error_after: tuple[int, LlmError] | None = None
        self.on_stream_chunk: Callable[[int], None] | None = None
        self.streamed_chunks = 0
        self.streams_stopped_early = 0
        self.requests: list[LlmRequest] = []
        self._batch_replies: deque[str | BaseException] = deque(batch_replies)
        self.batch_requests: list[tuple[LlmBatchRequest, ...]] = []
        self.batch_statuses: dict[str, list[LlmBatchStatus | LlmError]] = {}
        self.batch_result_lines: dict[str, list[LlmBatchResult | BaseException]] = {}
        self.retrieved: list[str] = []
        self.downloaded: list[str] = []

    def retrieve_batch(self, provider_batch_id: str) -> LlmBatchStatus:
        self.retrieved.append(provider_batch_id)
        queue = self.batch_statuses.get(provider_batch_id)
        if not queue:
            raise LlmConfigurationError("HTTP 404", status=404)
        reply = queue.pop(0) if len(queue) > 1 else queue[0]
        if isinstance(reply, LlmError):
            raise reply
        return reply

    def batch_results(self, provider_batch_id: str) -> Iterator[LlmBatchResult]:
        if provider_batch_id not in self.batch_result_lines:
            raise FakeRepliesExhaustedError(f"FakeLlmProvider 沒有準備 {provider_batch_id} 的結果")
        lines = list(self.batch_result_lines[provider_batch_id])
        self.downloaded.append(provider_batch_id)
        return self._lines(lines)

    @staticmethod
    def _lines(lines: list[LlmBatchResult | BaseException]) -> Iterator[LlmBatchResult]:
        for line in lines:
            if isinstance(line, BaseException):
                raise line
            yield line

    def add_batch(self, *replies: str | BaseException) -> None:
        """再準備幾個 `submit_batch` 的回覆（batch ID 或例外，接在後面）。"""
        self._batch_replies.extend(replies)

    def submit_batch(self, requests: Sequence[LlmBatchRequest]) -> str:
        if isinstance(requests, (str, bytes, bytearray)) or not isinstance(requests, Sequence):
            raise TypeError("submit_batch 收 LlmBatchRequest 的序列")
        checked = tuple(snapshot_llm_batch_request(item) for item in requests)
        if not checked:
            raise ValueError("submit_batch 至少要有一筆請求")
        if len({item.custom_id for item in checked}) != len(checked):
            raise ValueError("同一批的 custom_id 不能重複")
        self.batch_requests.append(checked)
        if not self._batch_replies:
            raise FakeRepliesExhaustedError(
                "FakeLlmProvider 沒有準備好的 submit_batch 回覆"
                f"（這是第 {len(self.batch_requests)} 次呼叫）"
            )
        reply = self._batch_replies.popleft()
        if isinstance(reply, BaseException):
            raise reply
        return reply

    def add(self, *replies: Completion | LlmError) -> None:
        """再準備幾個回覆（接在後面）。"""
        self._replies.extend(replies)

    @property
    def remaining(self) -> int:
        """還沒用掉的回覆數。"""
        return len(self._replies)

    def complete(self, request: LlmRequest) -> LlmResult:
        checked = snapshot_llm_request(request)
        self.requests.append(checked)
        if not self._replies:
            raise FakeRepliesExhaustedError(
                f"FakeLlmProvider 沒有準備好的回覆（這是第 {len(self.requests)} 次呼叫）"
            )
        reply = self._replies.popleft()
        if isinstance(reply, LlmError):
            raise reply
        return interpret_completion(checked, reply)

    def stream_complete(self, request: LlmRequest) -> Generator[LlmStreamEvent]:
        checked = snapshot_llm_request(request)
        self.requests.append(checked)
        if not self._replies:
            raise FakeRepliesExhaustedError(
                f"FakeLlmProvider 沒有準備好的回覆（這是第 {len(self.requests)} 次呼叫）"
            )
        reply = self._replies.popleft()
        if isinstance(reply, LlmError):
            raise reply
        failure, self.stream_error_after = self.stream_error_after, None
        text = "".join(block.text or "" for block in reply.blocks if block.type == "text")
        finished = False
        try:
            yield LlmStreamOpened(reply.request_id)
            yield _started(reply.response_id, reply.request_id, reply.model, reply.usage)
            for index, piece in enumerate(_pieces(text, self.stream_chunk_size)):
                if failure is not None and index == failure[0]:
                    raise failure[1]
                self.streamed_chunks += 1
                if self.on_stream_chunk is not None:
                    self.on_stream_chunk(self.streamed_chunks)
                yield LlmStreamText(piece)
            if failure is not None:
                raise failure[1]
            result = interpret_completion(checked, reply)
            finished = True
            yield LlmStreamFinished(replace(result, raw=None))
        finally:
            if not finished:
                self.streams_stopped_early += 1
