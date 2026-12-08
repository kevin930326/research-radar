"""api 的問答路由（Story 5.2、ADR-0006、ADR-0072）：用假的 `QaRoutes`／`AuthRoutes`，不連資料庫、
不呼叫模型。

- 開串流之前的失敗回一般的錯誤回應（RFC 9457）：沒登入 401、`Origin` 不對 403、問答沒組 503
  `qa_not_configured`、問題不收或範圍不對或多帶欄位（例如想指定提問的人）422、同時串流到上限 429。
- SSE：內容型別、不快取不緩衝的標頭、全站安全標頭與 request ID；事件名稱只有六種、每個事件的內容
  通過對應的模型；`text` 不加 HTML、不轉義；提問的人是 session 的成員。
- 瀏覽器離開（`http.disconnect`）：工作執行緒下一次送事件就拿到 False、停下；回應等它做完才結束；
  名額還回來。很久沒有事件時送註解行。
- `openapi.json`：200 是 `text/event-stream`＋六種事件的目錄，錯誤回應是
  `application/problem+json`，`QaAnswer` 在 components 裡、和 Pydantic 產生的一樣；事件名稱表
  ＝目錄的欄位。
直接驅動 ASGI app 的測試用事件同步（`threading.Event`、`anyio.Event`），不固定等幾秒。
"""

import json
import threading
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

import anyio
import pytest
from fastapi.testclient import TestClient
from pydantic import BaseModel

from radar.domain.contracts import (
    QaAnswer,
    QaCitationSegment,
    QaDoneEvent,
    QaErrorEvent,
    QaRouteEvent,
    QaStatusEvent,
    QaStreamEvents,
    QaTextSegment,
)
from radar.domain.errors import ErrorCode
from radar.domain.qa import QaRoute
from radar.domain.retrieval import InvalidSearchQueryError, RetrievalScope, SearchQueryProblem
from radar.domain.viewer import MemberViewer
from radar.entrypoints.api.app import REQUEST_ID_HEADER, create_app
from radar.entrypoints.api.auth import SESSION_COOKIE
from radar.entrypoints.api.qa import (
    EVENT_NAMES,
    KEEP_ALIVE,
    QaRoutes,
    encode_event,
    install_qa_routes,
    qa_routes_unavailable,
)
from radar.entrypoints.api.web import security_headers
from radar.services.qa import QaEmit, QaEventPayload
from tests.unit.test_api_auth import GOOD_TOKEN, MEMBER_ID, ORIGIN, FakeAuth

PAPER_ID = uuid.UUID("018f0000-0000-7000-8000-0000000000c3")
EVENT_MODELS: dict[str, type[BaseModel]] = {name: model for model, name in EVENT_NAMES.items()}
UNSAFE_TEXT = '<b>粗體</b> & "引號" \\ 換行\n後'


def parse_events(raw: bytes) -> list[tuple[str, dict[str, Any]]]:
    """SSE 的原始位元組 → (事件名稱, data 的 JSON)。註解行略過。每個事件剛好一行 event、一行
    data。"""
    events: list[tuple[str, dict[str, Any]]] = []
    for block in raw.decode("utf-8").split("\n\n"):
        lines = [line for line in block.split("\n") if line and not line.startswith(":")]
        if not lines:
            continue
        assert len(lines) == 2, block
        assert lines[0].startswith("event: ")
        assert lines[1].startswith("data: ")
        events.append((lines[0][len("event: ") :], json.loads(lines[1][len("data: ") :])))
    return events


def full_answer(emit: QaEmit) -> None:
    emit(QaStatusEvent(code="searching"))
    emit(QaStatusEvent(code="composing"))
    emit(QaRouteEvent(route=QaRoute.ANSWER))
    emit(QaTextSegment(text=UNSAFE_TEXT))
    emit(QaCitationSegment(number=1, paper_id=PAPER_ID))
    emit(QaDoneEvent(dropped_citations=1, grounded=True, provenance=None, no_abstract=()))


@dataclass
class FakeQa:
    """記下每一次呼叫；`produce` 是這一題要送的事件。"""

    produce: Callable[[QaEmit], object] = full_answer
    max_streams: int = 4
    keep_alive_seconds: float = 15.0
    calls: list[tuple[MemberViewer, str, object]] = field(default_factory=list)

    def check(self, question: str) -> str:
        text = question.strip()
        if not text or len(text) > 500:
            raise InvalidSearchQueryError(SearchQueryProblem.EMPTY)
        return text

    def answer(self, viewer: MemberViewer, question: str, scope: object, emit: QaEmit) -> object:
        self.calls.append((viewer, question, scope))
        return self.produce(emit)

    def routes(self) -> QaRoutes:
        return QaRoutes(
            unavailable=None,
            check_question=self.check,
            answer=self.answer,
            max_streams=self.max_streams,
            keep_alive_seconds=self.keep_alive_seconds,
        )


def _app(routes: QaRoutes) -> Any:
    app = create_app(readiness_check=lambda: True)
    install_qa_routes(app, routes, FakeAuth().routes())
    return app


def _post(
    client: TestClient,
    body: object,
    *,
    token: str | None = GOOD_TOKEN,
    origin: str | None = ORIGIN,
) -> Any:
    headers = {} if token is None else {"Cookie": f"{SESSION_COOKIE}={token}"}
    if origin is not None:
        headers["Origin"] = origin
    client.cookies.clear()
    return client.post("/api/v1/qa", json=body, headers=headers)


BODY: dict[str, object] = {"question": "信任會影響忠誠度嗎？", "scope": "lab"}


# --- 開串流之前 ------------------------------------------------------------------------------


def test_needs_login_and_origin_before_streaming() -> None:
    qa = FakeQa()
    client = TestClient(_app(qa.routes()), base_url=ORIGIN)

    unauthenticated = _post(client, BODY, token=None)
    foreign = _post(client, BODY, origin="https://evil.example")

    assert (unauthenticated.status_code, unauthenticated.json()["code"]) == (
        401,
        "not_authenticated",
    )
    assert (foreign.status_code, foreign.json()["code"]) == (403, "origin_rejected")
    assert qa.calls == []


def test_not_configured_is_a_problem_response() -> None:
    client = TestClient(_app(qa_routes_unavailable()), base_url=ORIGIN)

    response = _post(client, BODY)

    assert response.status_code == 503
    assert response.headers["content-type"] == "application/problem+json"
    assert response.json()["code"] == "qa_not_configured"
    assert response.headers["cache-control"] == "no-store"


@pytest.mark.parametrize(
    "body",
    [
        {"question": "   ", "scope": "lab"},
        {"question": "長" * 501, "scope": "lab"},
        {"question": "問題", "scope": "demo"},
        {"question": "問題", "scope": "everyone"},
        {"question": "問題"},
        {"question": 3, "scope": "lab"},
        # 提問的人一律是登入的成員自己：請求裡不能指定。
        {"question": "問題", "scope": "lab", "member_id": str(uuid.uuid4())},
    ],
)
def test_invalid_requests_are_rejected_before_streaming(body: dict[str, object]) -> None:
    qa = FakeQa()
    client = TestClient(_app(qa.routes()), base_url=ORIGIN)

    response = _post(client, body)

    assert response.status_code == 422
    assert response.headers["content-type"] == "application/problem+json"
    assert response.json()["code"] == "request_invalid"
    assert qa.calls == []


# --- SSE ------------------------------------------------------------------------------------


def test_stream_headers_and_events() -> None:
    qa = FakeQa()
    client = TestClient(_app(qa.routes()), base_url=ORIGIN)

    response = _post(client, BODY)

    assert response.status_code == 200
    assert response.headers["content-type"] == "text/event-stream; charset=utf-8"
    assert response.headers["cache-control"] == "no-store, no-transform"
    assert response.headers["x-accel-buffering"] == "no"
    assert "content-length" not in response.headers
    assert response.headers[REQUEST_ID_HEADER]
    for name, value in security_headers().items():
        assert response.headers[name] == value
    events = parse_events(response.content)
    assert [name for name, _ in events] == [
        "status",
        "status",
        "route",
        "text",
        "citation",
        "done",
    ]
    for name, data in events:
        EVENT_MODELS[name].model_validate(data)
    # `text` 不加 HTML、不轉義（JSON 的跳脫以外原樣）。
    assert events[3][1] == {"kind": "text", "text": UNSAFE_TEXT}
    assert b"&lt;" not in response.content
    assert "<b>粗體</b>".encode() in response.content
    # 提問的人是 session 的成員；範圍換成檢索的範圍。
    [(viewer, question, scope)] = qa.calls
    assert viewer.member_id == MEMBER_ID
    assert (question, scope) == ("信任會影響忠誠度嗎？", RetrievalScope.LAB)


def test_error_event_has_only_the_code() -> None:
    def failing(emit: QaEmit) -> None:
        emit(QaStatusEvent(code="searching"))
        emit(QaErrorEvent.for_code(ErrorCode.LLM_TIMEOUT))

    client = TestClient(_app(FakeQa(produce=failing).routes()), base_url=ORIGIN)

    events = parse_events(_post(client, BODY).content)

    assert events == [("status", {"code": "searching"}), ("error", {"code": "llm_timeout"})]


def test_error_codes_outside_the_list_become_internal_error() -> None:
    assert QaErrorEvent.for_code(ErrorCode.EMBED_FAILED).code == "internal_error"
    assert QaErrorEvent.for_code(ErrorCode.QA_ROUTE_INVALID).code == "qa_route_invalid"


def test_encoded_event_is_one_event_line_and_one_data_line() -> None:
    raw = encode_event(QaTextSegment(text="第一行\r\n第二行\n\n第三行"))

    assert raw.count(b"\n") == 3
    assert raw.endswith(b"\n\n")
    assert parse_events(raw) == [("text", {"kind": "text", "text": "第一行\r\n第二行\n\n第三行"})]


def test_event_names_match_the_catalogue() -> None:
    assert set(EVENT_NAMES.values()) == set(QaStreamEvents.model_fields)
    for name, info in QaStreamEvents.model_fields.items():
        assert EVENT_MODELS[name] is info.annotation


# --- 直接驅動 ASGI：離開、上限、保持連線 -------------------------------------------------------


@dataclass
class Exchange:
    """一次請求的 ASGI 往來：收到的位元組、狀態碼；`disconnect` 被設了之後 receive 回斷線。"""

    received: bytearray = field(default_factory=bytearray)
    status: int | None = None
    disconnect: anyio.Event = field(default_factory=anyio.Event)
    body_sent: bool = False


async def drive(
    app: Any, body: dict[str, object], exchange: Exchange, on_body: Callable[[Exchange], None]
) -> None:
    payload = json.dumps(body).encode()
    scope = {
        "type": "http",
        "asgi": {"version": "3.0", "spec_version": "2.3"},
        "http_version": "1.1",
        "method": "POST",
        "scheme": "https",
        "path": "/api/v1/qa",
        "raw_path": b"/api/v1/qa",
        "query_string": b"",
        "root_path": "",
        "headers": [
            (b"host", b"testserver"),
            (b"content-type", b"application/json"),
            (b"content-length", str(len(payload)).encode()),
            (b"origin", ORIGIN.encode()),
            (b"cookie", f"{SESSION_COOKIE}={GOOD_TOKEN}".encode()),
        ],
        "client": ("127.0.0.1", 50000),
        "server": ("testserver", 443),
    }

    async def receive() -> dict[str, Any]:
        if not exchange.body_sent:
            exchange.body_sent = True
            return {"type": "http.request", "body": payload, "more_body": False}
        await exchange.disconnect.wait()
        return {"type": "http.disconnect"}

    async def send(message: dict[str, Any]) -> None:
        if message["type"] == "http.response.start":
            exchange.status = message["status"]
        elif message["type"] == "http.response.body":
            exchange.received.extend(message.get("body", b""))
            on_body(exchange)

    await app(scope, receive, send)


class Endless:
    """一直送 `text`，直到 `emit` 回 False；記下送了幾次、什麼時候停的。"""

    def __init__(self) -> None:
        self.attempts = 0
        self.stopped = threading.Event()

    def __call__(self, emit: QaEmit) -> None:
        emit(QaStatusEvent(code="searching"))
        emit(QaRouteEvent(route=QaRoute.ANSWER))
        while self.attempts < 10_000:
            self.attempts += 1
            if not emit(QaTextSegment(text=f"片段{self.attempts}")):
                break
        self.stopped.set()


def _text_events(exchange: Exchange) -> int:
    return sum(1 for name, _ in parse_events(bytes(exchange.received)) if name == "text")


def test_disconnect_stops_the_worker_and_waits_for_it() -> None:
    endless = Endless()
    qa = FakeQa(produce=endless, max_streams=1)
    app = _app(qa.routes())
    exchange = Exchange()

    def leave_after_three(current: Exchange) -> None:
        if _text_events(current) >= 3:
            current.disconnect.set()

    anyio.run(drive, app, BODY, exchange, leave_after_three)

    # 回應結束時工作執行緒已經停了（不是留在背景）；只多送了在路上的一兩段。
    assert endless.stopped.is_set()
    assert exchange.status == 200
    assert 3 <= endless.attempts <= _text_events(exchange) + 2
    assert endless.attempts < 100
    # 名額還回來了：上限是 1，下一題照樣可以問。
    again = TestClient(app, base_url=ORIGIN)
    assert _post(again, BODY).status_code == 200


def test_concurrent_stream_limit_rejects_with_429() -> None:
    release = threading.Event()
    started = threading.Event()

    def blocked(emit: QaEmit) -> None:
        emit(QaStatusEvent(code="searching"))
        started.set()
        release.wait()
        emit(QaDoneEvent(dropped_citations=0, grounded=False, provenance=None, no_abstract=()))

    app = _app(FakeQa(produce=blocked, max_streams=1).routes())
    first = Exchange()
    second = Exchange()

    async def scenario() -> None:
        async with anyio.create_task_group() as group:
            group.start_soon(drive, app, BODY, first, lambda _exchange: None)
            await anyio.to_thread.run_sync(started.wait)
            await drive(app, BODY, second, lambda _exchange: None)
            release.set()

    anyio.run(scenario)

    assert first.status == 200
    assert [name for name, _ in parse_events(bytes(first.received))] == ["status", "done"]
    assert second.status == 429
    problem = json.loads(bytes(second.received))
    assert problem["code"] == "request_rejected"


def test_keep_alive_comment_when_nothing_happens() -> None:
    go = threading.Event()

    def slow(emit: QaEmit) -> None:
        emit(QaStatusEvent(code="searching"))
        go.wait()
        emit(QaDoneEvent(dropped_citations=0, grounded=False, provenance=None, no_abstract=()))

    app = _app(FakeQa(produce=slow, keep_alive_seconds=0.01).routes())
    exchange = Exchange()

    def release_after_keep_alive(current: Exchange) -> None:
        if KEEP_ALIVE in current.received:
            go.set()

    anyio.run(drive, app, BODY, exchange, release_after_keep_alive)

    assert KEEP_ALIVE in exchange.received
    assert [name for name, _ in parse_events(bytes(exchange.received))] == ["status", "done"]


# --- openapi.json ---------------------------------------------------------------------------


def test_openapi_describes_the_stream_and_the_answer() -> None:
    document = _app(qa_routes_unavailable()).openapi()
    operation = document["paths"]["/api/v1/qa"]["post"]
    responses = operation["responses"]

    assert operation["operationId"] == "ask_question"
    # 200 不列內容型別（orval 不會產生判斷 `content-type` 的程式）；事件目錄在 components。
    assert "content" not in responses["200"]
    assert "text/event-stream" in responses["200"]["description"]
    for status in ("default", "429", "503"):
        assert list(responses[status]["content"]) == ["application/problem+json"]
    schemas = document["components"]["schemas"]
    for model in (QaStreamEvents, QaAnswer):
        generated = model.model_json_schema(
            ref_template="#/components/schemas/{model}", mode="serialization"
        )
        for name, definition in generated.pop("$defs").items():
            assert schemas[name] == definition, name
        assert schemas[model.__name__] == generated
    media_types = {
        media
        for path_item in document["paths"].values()
        for operation_item in path_item.values()
        for response in operation_item.get("responses", {}).values()
        for media in response.get("content", {})
    }
    assert "text/event-stream" not in media_types
    assert set(schemas["QaStreamEvents"]["properties"]) == set(EVENT_NAMES.values())
    assert "qa_not_configured" in schemas["ProblemDetails"]["properties"]["code"]["enum"]


def test_payload_types_cover_every_event() -> None:
    payloads: tuple[type[QaEventPayload], ...] = tuple(EVENT_NAMES)  # type: ignore[arg-type]
    assert len(payloads) == 6
