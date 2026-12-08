"""`LlmProvider.stream_complete`（Story 5.2、ADR-0072）：替身與 Anthropic adapter 的串流。

替身（`FakeLlmProvider`）：
- 吃同一種排好的 `Completion`：連線開好 → 開始 → 照 `stream_chunk_size` 切的文字 → 結束（判讀結果
  和 `complete` 一樣，`raw` 是 None）；拒答、截斷照樣在結尾丟（帶 usage）；`LlmError` 在第一個事件
  之前丟。
- `stream_error_after` 模擬中途出錯；`close()` 之後不再要字（`streamed_chunks`、
  `streams_stopped_early`）；傳 `str` 在送出前擋下。

Anthropic adapter（`httpx2.MockTransport`＋手寫的 SSE 本文，一個請求都不送出去）：
- 請求本體和 `complete` 一樣，只多 `"stream": true`；不給工具。
- 拿到回應標頭先送 `LlmStreamOpened`（帶 request ID）；`message_start` 的輸入 token 是確切的；
  `text_delta` 一段一段回；思考區塊不送；`message_delta` 送 `LlmStreamUsage`（累計用量），它與
  `stop_reason` 用在結尾的判讀；`ping`、區塊開關、不認得的事件各交一個 `LlmStreamProgress`（審查
  C2：只收到 `ping` 時呼叫端也拿得回控制權、可以 `close()`；開串流的重試之前也交一個，呼叫端關掉就
  不再重試）。
- 中途的 `error` 事件、沒等到 `message_stop`、中途讀取逾時與連線斷掉（`ReadTimeout`、
  `RemoteProtocolError`）、事件形狀不對（含 `message_stop` 的資料、`content_block_stop` 之後同一個
  區塊又來字）、拒答、截斷各丟對應的錯誤；錯誤帶 request ID、訊息不帶內容、回應都關掉了。
  `message_stop` 之前沒有 `message_delta` → 不帶 usage 的格式不對（開始時的數字不當確切值）。開連線
  的暫時性錯誤照 `complete` 的規則重試，開始收字之後不重試。
- 呼叫端 `close()`：回應被關掉，不再讀本文（數假本文被讀了幾塊）。
資料全是測試自己編的。
"""

import json
from collections.abc import Iterator
from typing import Any

import httpx2
import pytest
import stamina

from radar.adapters.anthropic import AnthropicLlmProvider
from radar.adapters.fake import FakeLlmProvider, fake_completion
from radar.adapters.fake.llm import fake_stream_of
from radar.domain.llm import (
    LlmConnectionError,
    LlmError,
    LlmMalformedResponseError,
    LlmRateLimitedError,
    LlmRefusalError,
    LlmRequest,
    LlmServerError,
    LlmStreamEvent,
    LlmStreamFinished,
    LlmStreamOpened,
    LlmStreamProgress,
    LlmStreamStarted,
    LlmStreamText,
    LlmStreamUsage,
    LlmTimeoutError,
    LlmTruncatedError,
    LlmUsage,
    NotCloudSafeError,
)
from radar.ports import LlmProvider
from tests.unit.test_anthropic_adapter import FAKE_KEY, SECRET_ABSTRACT, Recorder, _request

ANSWER = "answer\n信任提高忠誠度 [1]。另一個說法 [2]。"


def _texts(events: list[LlmStreamEvent]) -> list[str]:
    return [event.text for event in events if isinstance(event, LlmStreamText)]


# --- 替身 ------------------------------------------------------------------------------------


def test_fake_stream_uses_the_same_queued_completion() -> None:
    usage = LlmUsage(input_tokens=321, output_tokens=45)
    provider = FakeLlmProvider([fake_completion(ANSWER, usage=usage)], stream_chunk_size=5)
    request = _request()

    events = list(provider.stream_complete(request))

    assert events[0] == LlmStreamOpened(request_id="req_fake_0001")
    assert isinstance(events[1], LlmStreamStarted)
    assert events[1].usage.input_tokens == 321
    assert events[1].usage.output_tokens <= 1
    texts = _texts(events)
    assert "".join(texts) == ANSWER
    assert all(len(text) <= 5 for text in texts)
    assert isinstance(events[-1], LlmStreamFinished)
    finished = events[-1].result
    assert (finished.text, finished.usage, finished.stop_reason, finished.raw) == (
        ANSWER,
        usage,
        "end_turn",
        None,
    )
    assert provider.requests == [request]
    assert provider.streamed_chunks == len(texts)
    assert provider.streams_stopped_early == 0
    # 和 `complete` 判讀出來的一樣（除了 raw）。
    again = FakeLlmProvider([fake_completion(ANSWER, usage=usage)]).complete(request)
    assert (again.text, again.usage) == (finished.text, finished.usage)


def test_fake_stream_error_reply_is_raised_before_any_event() -> None:
    provider = FakeLlmProvider([LlmTimeoutError("逾時")])
    stream = provider.stream_complete(_request())

    with pytest.raises(LlmTimeoutError):
        next(stream)
    assert provider.streamed_chunks == 0


def test_fake_stream_fails_mid_way_when_asked() -> None:
    provider = FakeLlmProvider([fake_completion(ANSWER)], stream_chunk_size=2)
    provider.stream_error_after = (3, LlmServerError("中途斷了"))
    events: list[LlmStreamEvent] = []

    with pytest.raises(LlmServerError):
        events.extend(provider.stream_complete(_request()))

    assert len(_texts(events)) == 3
    assert provider.streamed_chunks == 3
    assert provider.stream_error_after is None  # 用過就清掉


def test_fake_stream_stops_when_closed() -> None:
    provider = FakeLlmProvider([fake_completion(ANSWER)], stream_chunk_size=1)
    seen: list[int] = []
    provider.on_stream_chunk = seen.append
    stream = provider.stream_complete(_request())

    assert isinstance(next(stream), LlmStreamOpened)
    assert isinstance(next(stream), LlmStreamStarted)
    assert isinstance(next(stream), LlmStreamText)
    assert isinstance(next(stream), LlmStreamText)
    stream.close()

    assert provider.streamed_chunks == 2
    assert seen == [1, 2]
    assert provider.streams_stopped_early == 1


def test_fake_stream_raises_refusal_at_the_end_with_usage() -> None:
    usage = LlmUsage(input_tokens=10, output_tokens=3)
    provider = FakeLlmProvider([fake_completion("不行", stop_reason="refusal", usage=usage)])

    with pytest.raises(LlmRefusalError) as caught:
        list(provider.stream_complete(_request()))
    assert caught.value.usage == usage


def test_fake_stream_raises_truncation_at_the_end_with_usage() -> None:
    usage = LlmUsage(input_tokens=10, output_tokens=7)
    provider = FakeLlmProvider(
        [fake_completion("answer\n很長", stop_reason="max_tokens", usage=usage)]
    )
    events: list[LlmStreamEvent] = []

    with pytest.raises(LlmTruncatedError) as caught:
        events.extend(provider.stream_complete(_request()))
    assert caught.value.usage == usage
    assert "".join(_texts(events)) == "answer\n很長"  # 字照樣先送了
    assert provider.streams_stopped_early == 1


def test_fake_stream_rejects_a_plain_string_before_sending() -> None:
    provider = FakeLlmProvider([fake_completion(ANSWER)])

    with pytest.raises(NotCloudSafeError):
        next(provider.stream_complete("問題"))  # type: ignore[arg-type]
    assert provider.requests == []
    assert provider.remaining == 1


def test_fake_stream_of_a_result() -> None:
    result = FakeLlmProvider([fake_completion(ANSWER)]).complete(_request())

    events = list(fake_stream_of(result, chunk_size=4))

    assert isinstance(events[0], LlmStreamOpened)
    assert "".join(_texts(events)) == ANSWER
    assert isinstance(events[-1], LlmStreamFinished)
    assert events[-1].result.text == ANSWER


# --- Anthropic adapter -----------------------------------------------------------------------


@pytest.fixture(autouse=True)
def _no_retry_wait() -> Iterator[None]:
    with stamina.set_testing(True, attempts=100, cap=True):
        yield


def _sse(event: str, data: object) -> bytes:
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n".encode()


def _start(input_tokens: int = 1234) -> bytes:
    return _sse(
        "message_start",
        {
            "type": "message_start",
            "message": {
                "id": "msg_stream_0001",
                "type": "message",
                "role": "assistant",
                "model": "claude-haiku-5-5",
                "content": [],
                "stop_reason": None,
                "usage": {"input_tokens": input_tokens, "output_tokens": 1},
            },
        },
    )


def _block_start(index: int, kind: str = "text") -> bytes:
    block: dict[str, Any] = {"type": kind, "text": ""} if kind == "text" else {"type": kind}
    return _sse(
        "content_block_start",
        {"type": "content_block_start", "index": index, "content_block": block},
    )


def _delta(index: int, text: str, kind: str = "text_delta") -> bytes:
    delta: dict[str, Any] = {"type": kind}
    delta["text" if kind == "text_delta" else "thinking"] = text
    return _sse(
        "content_block_delta", {"type": "content_block_delta", "index": index, "delta": delta}
    )


def _message_delta(stop_reason: str = "end_turn", output_tokens: int = 42) -> bytes:
    return _sse(
        "message_delta",
        {
            "type": "message_delta",
            "delta": {"stop_reason": stop_reason, "stop_sequence": None},
            "usage": {"output_tokens": output_tokens},
        },
    )


STOP = _sse("message_stop", {"type": "message_stop"})
PING = _sse("ping", {"type": "ping"})


def _body(*parts: bytes) -> bytes:
    return b"".join(parts)


def _ok_parts(pieces: list[str]) -> list[bytes]:
    return [
        _start(),
        PING,
        _block_start(0),
        *(_delta(0, piece) for piece in pieces),
        _sse("content_block_stop", {"type": "content_block_stop", "index": 0}),
        _sse("something_new", {"type": "something_new"}),
        _message_delta(),
        STOP,
    ]


class Body:
    """假的回應本文：一塊一塊交出 `parts`，可以在交出 `fail_after` 塊之後丟 `error`；記下讀了幾塊、
    有沒有被關掉。"""

    def __init__(
        self,
        parts: list[bytes],
        *,
        fail_after: int | None = None,
        error: Exception | None = None,
    ) -> None:
        self.parts = parts
        self.fail_after = fail_after
        self.error = error
        self.pulled = 0
        self.closed = False

    def __iter__(self) -> Iterator[bytes]:
        try:
            for index, part in enumerate(self.parts):
                if self.fail_after is not None and index == self.fail_after:
                    assert self.error is not None
                    raise self.error
                self.pulled += 1
                yield part
        finally:
            self.closed = True


def _stream_response(content: bytes | Iterator[bytes]) -> httpx2.Response:
    return httpx2.Response(
        200,
        headers={"content-type": "text/event-stream", "request-id": "req_stream_0001"},
        content=content,
    )


def _provider(recorder: Recorder) -> AnthropicLlmProvider:
    return AnthropicLlmProvider(
        FAKE_KEY,
        timeout=30,
        attempts=3,
        retry_wait_initial=1.0,
        retry_wait_max=10.0,
        retry_wait_jitter=1.0,
        retry_after_max=60,
        transport=httpx2.MockTransport(recorder),
    )


def test_anthropic_stream_events_and_usage() -> None:
    recorder = Recorder(
        lambda: _stream_response(_body(*_ok_parts(["answer\n信任", "提高 [1]", "。"])))
    )
    provider: LlmProvider = _provider(recorder)

    events = list(provider.stream_complete(_request()))

    assert events[0] == LlmStreamOpened(request_id="req_stream_0001")
    started = events[1]
    assert isinstance(started, LlmStreamStarted)
    assert (started.response_id, started.request_id, started.model) == (
        "msg_stream_0001",
        "req_stream_0001",
        "claude-haiku-5-5",
    )
    assert started.usage == LlmUsage(input_tokens=1234, output_tokens=1)
    assert _texts(events) == ["answer\n信任", "提高 [1]", "。"]
    # `message_delta` 的累計用量（沒給的欄位沿用開始時的）在結束之前送出。
    assert [event.usage for event in events if isinstance(event, LlmStreamUsage)] == [
        LlmUsage(input_tokens=1234, output_tokens=42)
    ]
    finished = events[-1]
    assert isinstance(finished, LlmStreamFinished)
    assert finished.result.text == "answer\n信任提高 [1]。"
    assert finished.result.usage == LlmUsage(input_tokens=1234, output_tokens=42)
    assert (finished.result.stop_reason, finished.result.raw) == ("end_turn", None)
    assert finished.result.request_id == "req_stream_0001"


def test_anthropic_stream_request_matches_complete_plus_stream() -> None:
    streamed = Recorder(lambda: _stream_response(_body(*_ok_parts(["answer\nx"]))))
    list(_provider(streamed).stream_complete(_request(effort="low", disable_thinking=True)))
    plain = Recorder(lambda: _stream_response(b""))
    with pytest.raises(Exception):  # noqa: B017,PT011 — 只要請求本體，回應不重要
        _provider(plain).complete(_request(effort="low", disable_thinking=True))

    body = streamed.body()
    assert body.pop("stream") is True
    assert body == plain.body()
    assert "tools" not in body
    assert streamed.requests[0].url.path == "/v1/messages"


def test_anthropic_stream_skips_thinking_blocks() -> None:
    parts = [
        _start(),
        _block_start(0, "thinking"),
        _delta(0, "想一想", kind="thinking_delta"),
        _block_start(1),
        _delta(1, "answer\nA [1]"),
        _message_delta(),
        STOP,
    ]
    events = list(
        _provider(Recorder(lambda: _stream_response(_body(*parts)))).stream_complete(_request())
    )

    assert _texts(events) == ["answer\nA [1]"]


def _failing_stream(
    body: Body, expected: type[LlmError]
) -> tuple[LlmError, list[LlmStreamEvent], Recorder]:
    recorder = Recorder(lambda: _stream_response(iter(body)))
    events: list[LlmStreamEvent] = []
    with pytest.raises(expected) as caught:
        events.extend(_provider(recorder).stream_complete(_request()))
    assert len(recorder.requests) == 1  # 開始收字之後不重試
    assert body.closed  # 出錯時回應也關掉了
    assert caught.value.request_id == "req_stream_0001"
    assert SECRET_ABSTRACT not in f"{caught.value}{caught.value!r}"
    return caught.value, events, recorder


@pytest.mark.parametrize(
    ("error_type", "expected"),
    [("overloaded_error", LlmServerError), ("rate_limit_error", LlmRateLimitedError)],
)
def test_anthropic_stream_error_event(error_type: str, expected: type[LlmError]) -> None:
    error = _sse(
        "error", {"type": "error", "error": {"type": error_type, "message": SECRET_ABSTRACT}}
    )
    body = Body([_start(), _block_start(0), _delta(0, "answer\n部分"), error])

    _, events, _ = _failing_stream(body, expected)

    assert _texts(events) == ["answer\n部分"]


def test_anthropic_stream_cut_without_message_stop() -> None:
    body = Body([_start(), _block_start(0), _delta(0, "answer\n部分"), _message_delta()])

    _, events, _ = _failing_stream(body, LlmConnectionError)

    # 斷掉之前收到的累計用量照樣交出去（閘門記帳用，審查 C6）。
    assert [event.usage for event in events if isinstance(event, LlmStreamUsage)] == [
        LlmUsage(input_tokens=1234, output_tokens=42)
    ]


@pytest.mark.parametrize(
    ("error", "expected"),
    [
        (httpx2.ReadTimeout(f"讀不到 {SECRET_ABSTRACT}"), LlmTimeoutError),
        (httpx2.RemoteProtocolError(f"對方斷了 {SECRET_ABSTRACT}"), LlmConnectionError),
    ],
)
def test_anthropic_stream_transport_errors_midway(
    error: Exception, expected: type[LlmError]
) -> None:
    # 審查 A12、A5：收了一段字之後讀取逾時或連線斷掉 → 對應的錯誤、帶 request ID、不重試、關掉回應。
    body = Body(
        [_start(), _block_start(0), _delta(0, "answer\n部分"), _delta(0, "後面")],
        fail_after=3,
        error=error,
    )

    _, events, _ = _failing_stream(body, expected)

    assert isinstance(events[0], LlmStreamOpened)
    assert _texts(events) == ["answer\n部分"]
    assert body.pulled == 3


@pytest.mark.parametrize(
    "parts",
    [
        [_block_start(0)],  # 第一個事件不是 message_start
        [_sse("message_start", {"type": "message_start", "message": {"id": "x"}})],
        [_start(), _sse("content_block_delta", {"index": 0})],
        [_start(), b"event: message_delta\ndata: {not json\n\n"],
    ],
)
def test_anthropic_stream_malformed_events(parts: list[bytes]) -> None:
    body = Body([*parts, STOP])

    _failing_stream(body, LlmMalformedResponseError)


@pytest.mark.parametrize(
    "stop",
    [
        b"event: message_stop\ndata: {not json\n\n",
        _sse("message_stop", {"type": "message_delta"}),
        _sse("message_stop", []),
    ],
)
def test_anthropic_stream_malformed_message_stop(stop: bytes) -> None:
    # 審查 C7：`message_stop` 的資料也要驗；驗不過不能照樣結束。
    body = Body([_start(), _block_start(0), _delta(0, "answer\nA [1]"), _message_delta(), stop])

    _failing_stream(body, LlmMalformedResponseError)


def test_anthropic_stream_text_after_its_block_stopped_is_malformed() -> None:
    # 審查 C7：`content_block_stop` 之後同一個區塊又來字，不能進回答。
    body = Body(
        [
            _start(),
            _block_start(0),
            _delta(0, "answer\nA"),
            _sse("content_block_stop", {"type": "content_block_stop", "index": 0}),
            _delta(0, "多出來的字"),
            _message_delta(),
            STOP,
        ]
    )

    _, events, _ = _failing_stream(body, LlmMalformedResponseError)

    assert _texts(events) == ["answer\nA"]


def test_anthropic_stream_malformed_block_stop() -> None:
    body = Body(
        [
            _start(),
            _block_start(0),
            _sse("content_block_stop", {"type": "content_block_stop", "index": -1}),
            STOP,
        ]
    )

    _failing_stream(body, LlmMalformedResponseError)


def test_anthropic_stream_without_message_delta_carries_no_usage() -> None:
    # 審查 C6、A2：有 `message_stop` 沒 `message_delta`：開始時的用量（輸出 1）不當確切值。
    body = Body([_start(), _block_start(0), _delta(0, "answer\n" + "長" * 300), STOP])

    error, events, _ = _failing_stream(body, LlmMalformedResponseError)

    assert isinstance(error, LlmMalformedResponseError)
    assert error.usage is None
    assert not any(isinstance(event, LlmStreamUsage) for event in events)
    assert not any(isinstance(event, LlmStreamFinished) for event in events)


def test_anthropic_stream_refusal_and_truncation_carry_usage() -> None:
    refusal = [_start(), _block_start(0), _delta(0, "不"), _message_delta("refusal", 5), STOP]
    with pytest.raises(LlmRefusalError) as refused:
        list(
            _provider(Recorder(lambda: _stream_response(_body(*refusal)))).stream_complete(
                _request()
            )
        )
    assert refused.value.usage == LlmUsage(input_tokens=1234, output_tokens=5)

    cut = [
        _start(),
        _block_start(0),
        _delta(0, "answer\n很長"),
        _message_delta("max_tokens", 9),
        STOP,
    ]
    with pytest.raises(LlmTruncatedError) as truncated:
        list(_provider(Recorder(lambda: _stream_response(_body(*cut)))).stream_complete(_request()))
    assert truncated.value.usage == LlmUsage(input_tokens=1234, output_tokens=9)


def test_anthropic_stream_retries_only_while_opening() -> None:
    overloaded = httpx2.Response(529, json={"type": "error", "error": {"type": "overloaded_error"}})
    recorder = Recorder(overloaded, lambda: _stream_response(_body(*_ok_parts(["answer\nA"]))))

    events = list(_provider(recorder).stream_complete(_request()))

    assert len(recorder.requests) == 2
    assert _texts(events) == ["answer\nA"]


def test_anthropic_stream_hands_back_control_on_every_provider_event() -> None:
    # 審查 C2：每個供應商事件都交一個事件出去；沒有內容的（`ping`、區塊開關、不認得的）交進度。
    recorder = Recorder(lambda: _stream_response(_body(*_ok_parts(["answer\nA", "B"]))))

    events = list(_provider(recorder).stream_complete(_request()))

    assert [type(event).__name__ for event in events] == [
        "LlmStreamOpened",
        "LlmStreamStarted",
        "LlmStreamProgress",  # ping
        "LlmStreamProgress",  # content_block_start（空的文字）
        "LlmStreamText",
        "LlmStreamText",
        "LlmStreamProgress",  # content_block_stop
        "LlmStreamProgress",  # 不認得的事件
        "LlmStreamUsage",
        "LlmStreamFinished",
    ]


def test_anthropic_stream_can_be_closed_while_only_pings_arrive() -> None:
    # 審查 C2：收到字之後供應商只送 `ping`（最多 200 個）：呼叫端在下一個 `ping` 就拿回控制權、
    # 關掉串流，不會一路讀到 `message_delta`。
    pings = 200
    body = Body(
        [
            _start(),
            _block_start(0),
            _delta(0, "answer\n部分"),
            *([PING] * pings),
            _message_delta(),
            STOP,
        ]
    )
    provider = _provider(Recorder(lambda: _stream_response(iter(body))))
    stream = provider.stream_complete(_request())
    seen: list[str] = []
    left = False
    for event in stream:
        seen.append(type(event).__name__)
        if isinstance(event, LlmStreamText):
            left = True  # 這時瀏覽器離開
        elif left:
            break
    stream.close()

    assert seen[-2:] == ["LlmStreamText", "LlmStreamProgress"]
    assert body.closed
    # 只讀到第一個 `ping` 左右（解碼器一次可能多讀一塊），沒有讀完 200 個。
    assert body.pulled < 10


def test_anthropic_stream_hands_back_control_before_each_retry() -> None:
    # 審查 C2：開串流失敗、要重試之前先交一個進度；呼叫端這時關掉就不再重試。
    overloaded = httpx2.Response(529, json={"type": "error", "error": {"type": "overloaded_error"}})
    recorder = Recorder(overloaded, lambda: _stream_response(_body(*_ok_parts(["answer\nA"]))))
    stream = _provider(recorder).stream_complete(_request())

    first = next(stream)
    stream.close()

    assert isinstance(first, LlmStreamProgress)
    assert len(recorder.requests) == 1
    # 對照：不關掉就照常重試、收完（第一個事件是重試前的進度）。
    again = Recorder(overloaded, lambda: _stream_response(_body(*_ok_parts(["answer\nA"]))))
    events = list(_provider(again).stream_complete(_request()))
    assert len(again.requests) == 2
    assert isinstance(events[0], LlmStreamProgress)
    assert isinstance(events[1], LlmStreamOpened)
    assert _texts(events) == ["answer\nA"]


def test_anthropic_stream_close_stops_reading_the_body() -> None:
    pulled: list[int] = []
    closed: list[bool] = []

    def body() -> Iterator[bytes]:
        try:
            for index, part in enumerate(_ok_parts([f"片段{n}" for n in range(200)])):
                pulled.append(index)
                yield part
        finally:
            closed.append(True)

    provider = _provider(Recorder(lambda: _stream_response(body())))
    stream = provider.stream_complete(_request())
    received = 0
    for event in stream:
        if isinstance(event, LlmStreamText):
            received += 1
            if received == 3:
                break
    stream.close()

    assert received == 3
    assert closed == [True]
    # 只讀到收到第 3 段左右（解碼器一次可能多讀一塊），沒有讀完 200 段。
    assert len(pulled) < 10


def test_anthropic_stream_rejects_a_plain_string_before_sending() -> None:
    recorder = Recorder(lambda: _stream_response(b""))

    with pytest.raises(NotCloudSafeError):
        next(_provider(recorder).stream_complete("問題"))  # type: ignore[arg-type]
    assert recorder.requests == []


def test_stream_requests_are_llm_requests() -> None:
    # 型別：串流方法和 `complete` 收同一種請求（`CloudSafeText` 才送得出去）。
    from typing import get_type_hints

    assert get_type_hints(LlmProvider.stream_complete)["request"] is LlmRequest
