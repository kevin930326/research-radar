"""api 的問答路由（Story 5.2、ADR-0006、ADR-0072）：用假的 `QaRoutes`／`AuthRoutes`，不連資料庫、
不呼叫模型。

- 開串流之前的失敗回一般的錯誤回應（RFC 9457）：沒登入 401、`Origin` 不對 403、問答沒組 503
  `qa_not_configured`、問題不收或範圍不對或多帶欄位（例如想指定提問的人）422、同時串流到上限 429。
- SSE：內容型別、不快取不緩衝的標頭、全站安全標頭與 request ID；事件名稱只有六種、每個事件的內容
  通過對應的模型；`text` 不加 HTML、不轉義；提問的人是 session 的成員。
- 瀏覽器離開（`http.disconnect`）：取消旗標馬上變 True（沒有事件要送時也看得到）、工作執行緒下一次
  送事件拿到 False、停下；回應等它做完才結束；名額還回來。`emit` 等 ASGI 的 `send()` 做完才回
  （隔著全站中介層也一樣；第一個 `status` 還沒送出去時不會往下做）。名額在回應的 `__call__` 裡拿，
  端點回了回應卻沒被呼叫時不會漏。工作執行緒丟非預期的例外：只送 `internal_error`。很久沒有事件時
  送註解行。
- `openapi.json`：200 是 `text/event-stream`＋六種事件的目錄，錯誤回應是
  `application/problem+json`，`QaAnswer` 在 components 裡、和 Pydantic 產生的一樣；事件名稱表
  ＝目錄的欄位。
直接驅動 ASGI app 的測試用事件同步（`threading.Event`、`anyio.Event`），不固定等幾秒；每個等待都有
失敗上限（`WAIT_LIMIT`，回歸時以斷言失敗結束、不會整輪掛住）。
"""

import json
import threading
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, get_args

import anyio
import pytest
from fastapi.testclient import TestClient
from pydantic import BaseModel
from structlog.testing import capture_logs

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
    QaQuestionBody,
    QaRoutes,
    encode_event,
    install_qa_routes,
    qa_routes_unavailable,
)
from radar.entrypoints.api.web import security_headers
from radar.services.qa import QaClientLeft, QaEmit, QaEventPayload
from tests.unit.test_api_auth import GOOD_TOKEN, MEMBER, MEMBER_ID, ORIGIN, FakeAuth

PAPER_ID = uuid.UUID("018f0000-0000-7000-8000-0000000000c3")
WAIT_LIMIT = 10.0  # 這個檔自己的等待上限（秒）：正常時遠遠用不到，回歸時讓測試失敗而不是掛住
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


def full_answer(emit: QaEmit, _client_left: QaClientLeft) -> None:
    emit(QaStatusEvent(code="searching"))
    emit(QaStatusEvent(code="composing"))
    emit(QaRouteEvent(route=QaRoute.ANSWER))
    emit(QaTextSegment(text=UNSAFE_TEXT))
    emit(QaCitationSegment(number=1, paper_id=PAPER_ID))
    emit(QaDoneEvent(dropped_citations=1, grounded=True, provenance=None, no_abstract=()))


@dataclass
class FakeQa:
    """記下每一次呼叫；`produce` 是這一題要送的事件。"""

    produce: Callable[[QaEmit, QaClientLeft], object] = full_answer
    max_streams: int = 4
    keep_alive_seconds: float = 15.0
    calls: list[tuple[MemberViewer, str, object]] = field(default_factory=list)

    def check(self, question: str) -> str:
        text = question.strip()
        if not text or len(text) > 500:
            raise InvalidSearchQueryError(SearchQueryProblem.EMPTY)
        return text

    def answer(
        self,
        viewer: MemberViewer,
        question: str,
        scope: object,
        emit: QaEmit,
        client_left: QaClientLeft,
    ) -> object:
        self.calls.append((viewer, question, scope))
        return self.produce(emit, client_left)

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
    def failing(emit: QaEmit, _client_left: QaClientLeft) -> None:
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
    """一次請求的 ASGI 往來：收到的位元組、狀態碼與標頭；`disconnect` 被設了之後 receive 回斷線，
    回之前設 `disconnect_delivered`（給工作執行緒同步）。"""

    received: bytearray = field(default_factory=bytearray)
    status: int | None = None
    headers: dict[str, str] = field(default_factory=dict)
    disconnect: anyio.Event = field(default_factory=anyio.Event)
    disconnect_delivered: threading.Event = field(default_factory=threading.Event)
    body_sent: bool = False


async def drive(
    app: Any,
    body: dict[str, object],
    exchange: Exchange,
    on_body: Callable[[Exchange], None],
    *,
    before_body: Callable[[Exchange], Any] | None = None,
) -> None:
    """直接驅動 ASGI app 問一題。`before_body`（可以是 async）在每一塊本文交出去之前呼叫（用來
    暫停 `send()`）。"""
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
        exchange.disconnect_delivered.set()
        return {"type": "http.disconnect"}

    async def send(message: dict[str, Any]) -> None:
        if message["type"] == "http.response.start":
            exchange.status = message["status"]
            exchange.headers = {
                name.decode().lower(): value.decode() for name, value in message["headers"]
            }
        elif message["type"] == "http.response.body":
            if before_body is not None:
                waiting = before_body(exchange)
                if waiting is not None:
                    await waiting
            exchange.received.extend(message.get("body", b""))
            on_body(exchange)

    with anyio.fail_after(WAIT_LIMIT):
        await app(scope, receive, send)


def _nothing(_exchange: Exchange) -> None:
    return None


class Endless:
    """一直送 `text`（最多 `limit` 段），直到 `emit` 回 False；記下送了幾次、什麼時候停的。"""

    def __init__(self, limit: int = 200) -> None:
        self.attempts = 0
        self.limit = limit
        self.stopped = threading.Event()

    def __call__(self, emit: QaEmit, _client_left: QaClientLeft) -> None:
        emit(QaStatusEvent(code="searching"))
        emit(QaRouteEvent(route=QaRoute.ANSWER))
        while self.attempts < self.limit:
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

    # 回應結束時工作執行緒已經停了（不是留在背景）。`emit` 等 `send()` 做完才回，所以工作執行緒
    # 最多多試一次（第 4 段那次拿到 False）；不靠通道的緩衝大小。
    assert endless.stopped.is_set()
    assert exchange.status == 200
    sent = _text_events(exchange)
    assert sent == 3
    assert sent <= endless.attempts <= sent + 1
    # 名額還回來了：上限是 1，下一題（換成會正常結束的一題）照樣可以問。
    qa.produce = full_answer
    again = TestClient(app, base_url=ORIGIN)
    assert _post(again, BODY).status_code == 200


def test_disconnect_sets_the_flag_even_when_nothing_is_being_sent() -> None:
    # 審查 C2：非回答路由送完 `route` 之後沒有事件可送；瀏覽器這時離開，取消旗標也要馬上變 True。
    seen: list[bool] = []
    exchange = Exchange()

    def quiet_after_route(emit: QaEmit, client_left: QaClientLeft) -> None:
        emit(QaStatusEvent(code="searching"))
        emit(QaRouteEvent(route=QaRoute.NOT_FOUND))
        seen.append(client_left())
        # 什麼都不送的時候瀏覽器離開。
        anyio.from_thread.run_sync(exchange.disconnect.set)
        assert exchange.disconnect_delivered.wait(WAIT_LIMIT), "等不到斷線"
        # 等事件迴圈把收到斷線那一步做完（取消旗標在同一步設），不固定等幾秒。
        anyio.from_thread.run(anyio.lowlevel.checkpoint)
        seen.append(client_left())
        # 已經離開：之後送什麼都拿到 False。
        seen.append(
            emit(QaDoneEvent(dropped_citations=0, grounded=False, provenance=None, no_abstract=()))
        )

    qa = FakeQa(produce=quiet_after_route, max_streams=1)
    app = _app(qa.routes())
    anyio.run(drive, app, BODY, exchange, _nothing)

    assert seen == [False, True, False]
    assert [name for name, _ in parse_events(bytes(exchange.received))] == ["status", "route"]
    # 名額還回來了（上限 1）。
    qa.produce = full_answer
    assert _post(TestClient(app, base_url=ORIGIN), BODY).status_code == 200


def test_emit_waits_until_the_first_status_is_really_sent() -> None:
    # 審查 C5：第一個 `status` 的 `send()` 還沒做完時，工作執行緒不能往下做（開始檢索）。
    retrieval_started = threading.Event()
    returned_after_send: list[bool] = []
    first_send_entered = anyio.Event()
    gate = anyio.Event()
    first_send_done = threading.Event()
    seen_while_paused: list[bool] = []

    def produce(emit: QaEmit, _client_left: QaClientLeft) -> None:
        emit(QaStatusEvent(code="searching"))
        returned_after_send.append(first_send_done.is_set())
        retrieval_started.set()  # 「開始檢索」
        emit(QaDoneEvent(dropped_citations=0, grounded=False, provenance=None, no_abstract=()))

    app = _app(FakeQa(produce=produce).routes())
    exchange = Exchange()

    async def pause_first(current: Exchange) -> None:
        if current.received:
            return
        first_send_entered.set()
        await gate.wait()
        first_send_done.set()

    def mark_done(current: Exchange) -> None:
        return None

    async def scenario() -> None:
        async with anyio.create_task_group() as group:
            group.start_soon(lambda: drive(app, BODY, exchange, mark_done, before_body=pause_first))
            with anyio.fail_after(WAIT_LIMIT):
                await first_send_entered.wait()
            # 給工作執行緒很多次機會往下跑（來回執行緒池，不是固定等幾秒），再看它有沒有動。
            for _ in range(20):
                await anyio.to_thread.run_sync(lambda: None)
            seen_while_paused.append(retrieval_started.is_set())
            gate.set()

    anyio.run(scenario)

    assert seen_while_paused == [False]
    assert returned_after_send == [True]  # `emit` 在 `send()` 做完之後才回
    assert retrieval_started.is_set()
    assert [name for name, _ in parse_events(bytes(exchange.received))] == ["status", "done"]


def test_concurrent_stream_limit_rejects_with_429() -> None:
    release = threading.Event()
    started = threading.Event()

    def blocked(emit: QaEmit, _client_left: QaClientLeft) -> None:
        emit(QaStatusEvent(code="searching"))
        started.set()
        assert release.wait(WAIT_LIMIT), "等不到 release"
        emit(QaDoneEvent(dropped_citations=0, grounded=False, provenance=None, no_abstract=()))

    app = _app(FakeQa(produce=blocked, max_streams=1).routes())
    first = Exchange()
    second = Exchange()

    async def scenario() -> None:
        try:
            async with anyio.create_task_group() as group:
                group.start_soon(drive, app, BODY, first, _nothing)
                assert await anyio.to_thread.run_sync(started.wait, WAIT_LIMIT), "第一題沒開始"
                await drive(app, BODY, second, _nothing)
                release.set()
        finally:
            release.set()  # 回歸時也放開工作執行緒，讓測試以斷言失敗結束

    anyio.run(scenario)

    assert first.status == 200
    assert [name for name, _ in parse_events(bytes(first.received))] == ["status", "done"]
    assert second.status == 429
    problem = json.loads(bytes(second.received))
    assert problem["code"] == "request_rejected"
    assert second.headers["retry-after"] == "5"
    assert second.headers["cache-control"] == "no-store"
    assert second.headers["content-type"] == "application/problem+json"


def _endpoint(routes: Any, name: str) -> Any:
    """在 app 的路由（含 include 進來的路由器）裡找名字是 `name` 的端點函式。"""
    for route in routes:
        endpoint = getattr(route, "endpoint", None)
        if getattr(endpoint, "__name__", None) == name:
            return endpoint
        inner = getattr(route, "original_router", None) or getattr(route, "router", None)
        if inner is not None and inner is not route:
            found = _endpoint(inner.routes, name)
            if found is not None:
                return found
    return None


def test_a_response_that_is_never_called_does_not_hold_a_slot() -> None:
    # 審查 A6：端點回了回應、請求卻在回應被呼叫之前就取消（例如在執行緒池裡被丟掉），名額不能漏。
    qa = FakeQa(max_streams=1)
    app = _app(qa.routes())
    ask_question = _endpoint(app.routes, "ask_question")
    for _ in range(3):
        abandoned = ask_question(
            body=QaQuestionBody(question="信任會影響忠誠度嗎？", scope="lab"), member=MEMBER
        )
        assert abandoned.status_code == 200  # 回應建好了，但從來沒被呼叫

    response = _post(TestClient(app, base_url=ORIGIN), BODY)

    assert response.status_code == 200
    assert [name for name, _ in parse_events(response.content)][-1] == "done"


def test_unexpected_error_in_the_worker_sends_only_internal_error() -> None:
    secret = "canary-qa-worker-error-5e1d"

    def broken(emit: QaEmit, _client_left: QaClientLeft) -> None:
        emit(QaStatusEvent(code="searching"))
        raise RuntimeError(f"不該外洩的內容 {secret}")

    qa = FakeQa(produce=broken, max_streams=1)
    app = _app(qa.routes())
    client = TestClient(app, base_url=ORIGIN)

    with capture_logs() as logs:
        response = _post(client, BODY)

    assert response.status_code == 200
    assert parse_events(response.content) == [
        ("status", {"code": "searching"}),
        ("error", {"code": "internal_error"}),
    ]
    assert secret.encode() not in response.content
    assert secret not in repr(logs)
    assert [entry["error_type"] for entry in logs if "error_type" in entry] == ["RuntimeError"]
    # 名額還回來了（上限 1）。
    qa.produce = full_answer
    assert _post(client, BODY).status_code == 200


def test_keep_alive_comment_when_nothing_happens() -> None:
    go = threading.Event()

    def slow(emit: QaEmit, _client_left: QaClientLeft) -> None:
        emit(QaStatusEvent(code="searching"))
        assert go.wait(WAIT_LIMIT), "等不到保持連線的註解行"
        emit(QaDoneEvent(dropped_citations=0, grounded=False, provenance=None, no_abstract=()))

    app = _app(FakeQa(produce=slow, keep_alive_seconds=0.01).routes())
    exchange = Exchange()

    def release_after_keep_alive(current: Exchange) -> None:
        if KEEP_ALIVE in current.received:
            go.set()

    try:
        anyio.run(drive, app, BODY, exchange, release_after_keep_alive)
    finally:
        go.set()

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
    # 服務層送的型別（`QaEventPayload`）＝事件名稱表的型別，而且剛好是固定的六種名稱。
    assert set(get_args(QaEventPayload.__value__)) == set(EVENT_NAMES)
    assert set(EVENT_NAMES.values()) == {"route", "status", "text", "citation", "done", "error"}
