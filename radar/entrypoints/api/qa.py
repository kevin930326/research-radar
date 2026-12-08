"""api 的問答路由：一題問答，用 SSE 邊做邊送（Story 5.2、FR-28～FR-30、ADR-0006、ADR-0072）。

- `POST /api/v1/qa`（operationId `ask_question`）：要登入（沒登入 401 `not_authenticated`）、
  `Origin` 要是本站（403 `origin_rejected`）、比對 `X-Radar-Expected-Member`（409／400，同文獻庫的
  `acting_member`）。請求內容只有問題與範圍（`personal`／`lab`／`tracked`）；**提問的人一律是登入的
  成員自己**，請求裡不能指定（多的欄位 422）。
- 開串流之前就擋下的（一般的錯誤回應，不開串流）：問題不收（空的、超過 `query_max_length`、不收的
  字元）或範圍不對 → 422 `request_invalid`；api 沒有 Anthropic 金鑰 → 503 `qa_not_configured`；
  沒有 Cloudflare 金鑰 → 503 `search_embedding_unavailable`（和搜尋一樣）；同時在跑的串流已經到上限
  （`RADAR_QA_MAX_CONCURRENT_STREAMS`）→ 429 `request_rejected`（帶 `Retry-After`）。
- 回應是 `text/event-stream`：每個事件一段 `event: <名稱>` ＋ `data: <一行 JSON>`，名稱只有六種
  （`route`、`status`、`text`、`citation`、`done`、`error`），內容是 `domain/contracts` 的模型，
  事件順序見 `services/qa.stream_question`。`text` 的字不加 HTML、不轉義（淨化在前端的 `AiText`）。
  很久沒有事件時送 SSE 的註解行（`: keep-alive`）保持連線。
- 標頭：`Cache-Control: no-store, no-transform` 與 `X-Accel-Buffering: no`（中間的代理不快取、不
  緩衝、不壓縮），`Content-Type: text/event-stream; charset=utf-8`。
- 一題在一條工作執行緒裡跑（`anyio.to_thread.run_sync`），事件經一個沒有緩衝的記憶體串流交給
  回應；瀏覽器離開（`http.disconnect`）時關掉這個串流，工作執行緒下一次送事件就知道、閘門停止向模型
  要字並記帳；回應等工作執行緒做完收尾才結束（ADR-0072）。
- 這裡不判斷看不看得到論文：檢索與讀候選都用提問者的 viewer（`services/qa`）。日誌不記問題、回答、
  出處（NFR-15）。一定要在 `mount_web` 之前裝。
"""

import threading
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Annotated, Any, Final, Literal

import anyio
import anyio.abc
import structlog
from anyio.streams.memory import MemoryObjectReceiveStream, MemoryObjectSendStream
from fastapi import APIRouter, Depends, FastAPI, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.types import Receive, Scope, Send

from radar.domain.auth import AuthenticatedMember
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
from radar.domain.retrieval import InvalidSearchQueryError, RetrievalScope
from radar.domain.viewer import MemberViewer
from radar.entrypoints.api.auth import (
    API_V1_PREFIX,
    NO_STORE,
    AuthRoutes,
    member_as_expected,
    origin_dependency,
)
from radar.entrypoints.api.problems import PROBLEM_MEDIA_TYPE, ApiProblemError, ProblemDetails
from radar.entrypoints.api.web import web_mounted
from radar.entrypoints.bootstrap import Database
from radar.services import qa as qa_service
from radar.services.qa import QaEmit, QaEventPayload, QaSetup
from radar.services.retrieval import MemberScope

log = structlog.get_logger(__name__)

EVENT_STREAM: Final = "text/event-stream"
# 串流的回應標頭：不快取、不轉換（壓縮會讓代理等湊滿一塊才送）、不緩衝（nginx 系的代理認這個）。
STREAM_HEADERS: Final[Mapping[str, str]] = {
    "Cache-Control": "no-store, no-transform",
    "X-Accel-Buffering": "no",
}
# 很久沒有事件時送的 SSE 註解行（瀏覽器的 EventSource 與 fetch 讀取都會略過它）。
KEEP_ALIVE: Final = b": keep-alive\n\n"
KEEP_ALIVE_SECONDS: Final = 15.0
# 同時在跑的串流到上限時，請瀏覽器等幾秒再試。
RETRY_AFTER_SECONDS: Final = 5
# 請求的範圍 → 成員的三種檢索範圍。
_SCOPES: Final[Mapping[str, MemberScope]] = {
    "personal": RetrievalScope.PERSONAL,
    "lab": RetrievalScope.LAB,
    "tracked": RetrievalScope.TRACKED,
}

# 事件內容的型別 → SSE 的事件名稱（＝`QaStreamEvents` 的欄位名，單元測試核對）。
EVENT_NAMES: Final[Mapping[type[BaseModel], str]] = {
    QaRouteEvent: "route",
    QaStatusEvent: "status",
    QaTextSegment: "text",
    QaCitationSegment: "citation",
    QaDoneEvent: "done",
    QaErrorEvent: "error",
}

# 只有 `QaAnswer` 沒有被任何端點直接引用；把它加進 `openapi.json` 的 components（前端與之後的
# 問答紀錄、示範站的 `qa.json` 用同一個型別）。
_EXTRA_SCHEMAS: Final[tuple[type[BaseModel], ...]] = (QaStreamEvents, QaAnswer)


def encode_event(payload: QaEventPayload) -> bytes:
    """一個事件的 SSE 位元組：`event: 名稱`、`data: 一行 JSON`、空行。JSON 會跳脫換行，所以
    `data` 一定只有一行；字不加 HTML、不轉義。"""
    name = EVENT_NAMES[type(payload)]
    data = payload.model_dump_json()
    return f"event: {name}\ndata: {data}\n\n".encode()


class QaQuestionBody(BaseModel):
    """問答的請求內容：問題與範圍。提問的人一律是登入的成員自己（不能在這裡指定）。"""

    model_config = ConfigDict(frozen=True, extra="forbid")

    question: str
    scope: Literal["personal", "lab", "tracked"]


type QaAnswerFunction = Callable[[MemberViewer, str, MemberScope, QaEmit], object]


@dataclass(frozen=True)
class QaRoutes:
    """問答路由要用的函式（`build_qa_routes` 組；測試換成假的函式）。

    - `unavailable`：問答現在做不到時的代碼（`qa_not_configured`、`search_embedding_unavailable`），
      None＝可以問。
    - `check_question`：開串流之前驗問題（丟 `InvalidSearchQueryError`）。
    - `answer`：一題的串流（在工作執行緒裡呼叫，用 `emit` 送事件）。
    - `max_streams`：同時在跑的串流上限。
    - `keep_alive_seconds`：多久沒有事件就送一次註解行。
    """

    unavailable: ErrorCode | None
    check_question: Callable[[str], str]
    answer: QaAnswerFunction
    max_streams: int
    keep_alive_seconds: float = KEEP_ALIVE_SECONDS


def _never_called(*_args: object) -> Any:
    raise RuntimeError("問答沒有組進路由")


def qa_routes_unavailable(code: ErrorCode = ErrorCode.QA_NOT_CONFIGURED) -> QaRoutes:
    """問答做不到時的路由（沒有金鑰；`openapi.json` 與沒組問答的測試也用它）：一律回 `code`。"""
    return QaRoutes(
        unavailable=code, check_question=_never_called, answer=_never_called, max_streams=1
    )


def build_qa_routes(
    database: Database,
    setup: QaSetup | None,
    *,
    max_streams: int,
    unavailable: ErrorCode = ErrorCode.QA_NOT_CONFIGURED,
) -> QaRoutes:
    """用資料庫與問答的設定組好問答路由。`setup` 是 None（api 沒有 Anthropic 金鑰回
    `qa_not_configured`、沒有 Cloudflare 金鑰回 `search_embedding_unavailable`）→ 一律回
    `unavailable`。"""
    if setup is None:
        return qa_routes_unavailable(unavailable)
    ready = setup

    def check_question(question: str) -> str:
        return qa_service.check_question(ready, question)

    def answer(viewer: MemberViewer, question: str, scope: MemberScope, emit: QaEmit) -> object:
        return qa_service.stream_question(
            viewer, database, ready, question=question, scope=scope, emit=emit
        )

    return QaRoutes(
        unavailable=None, check_question=check_question, answer=answer, max_streams=max_streams
    )


class _StreamSlots:
    """同時在跑的串流數（執行緒安全）。到上限就不收新的（不排隊：排隊的請求一樣占著連線）。"""

    def __init__(self, limit: int) -> None:
        if limit < 1:
            raise ValueError("同時串流的上限至少是 1")
        self._limit = limit
        self._used = 0
        self._lock = threading.Lock()

    def acquire(self) -> bool:
        with self._lock:
            if self._used >= self._limit:
                return False
            self._used += 1
            return True

    def release(self) -> None:
        with self._lock:
            self._used -= 1

    @property
    def used(self) -> int:
        with self._lock:
            return self._used


class QaEventStreamResponse(StreamingResponse):
    """問答的 SSE 回應：在工作執行緒裡跑 `produce(emit)`，事件經沒有緩衝的記憶體串流送出。

    - `emit` 回 False＝瀏覽器已經離開（記憶體串流被關了）；工作執行緒收到就該停。
    - 收到 `http.disconnect` 或回應被取消：關掉記憶體串流，再**等工作執行緒做完**（閘門停止要字、
      記帳、改 run）才結束；不會留下還在跑的執行緒。
    - 結束時（不管怎麼結束）呼叫 `on_close`（還回串流的名額）。
    """

    media_type = EVENT_STREAM

    def __init__(
        self,
        produce: Callable[[QaEmit], object],
        *,
        on_close: Callable[[], None],
        keep_alive_seconds: float = KEEP_ALIVE_SECONDS,
    ) -> None:
        super().__init__(
            _no_body(),
            headers=dict(STREAM_HEADERS),
            media_type=f"{EVENT_STREAM}; charset=utf-8",
        )
        self._produce = produce
        self._on_close = on_close
        self._keep_alive = keep_alive_seconds

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        try:
            sender, events = anyio.create_memory_object_stream[bytes]()
            async with anyio.create_task_group() as group:
                group.start_soon(self._run_producer, sender)
                try:
                    await self._respond(receive, send, events)
                finally:
                    # 瀏覽器離開、送完或被取消：工作執行緒下一次 emit 就會拿到 False。
                    events.close()
        finally:
            self._on_close()

    async def _run_producer(self, sender: MemoryObjectSendStream[bytes]) -> None:
        def emit(payload: QaEventPayload) -> bool:
            data = encode_event(payload)
            try:
                anyio.from_thread.run(sender.send, data)
            except anyio.BrokenResourceError, anyio.ClosedResourceError:
                return False
            return True

        async with sender:
            # 不能取消（`abandon_on_cancel` 預設 False）：取消時也等工作執行緒自己收尾。
            await anyio.to_thread.run_sync(self._produce, emit)

    async def _respond(
        self, receive: Receive, send: Send, events: MemoryObjectReceiveStream[bytes]
    ) -> None:
        await send(
            {"type": "http.response.start", "status": self.status_code, "headers": self.raw_headers}
        )
        async with anyio.create_task_group() as group:

            async def watch_disconnect() -> None:
                while True:
                    message = await receive()
                    if message["type"] == "http.disconnect":
                        group.cancel_scope.cancel()
                        return

            group.start_soon(watch_disconnect)
            while True:
                with anyio.move_on_after(self._keep_alive) as waiting:
                    try:
                        data = await events.receive()
                    except anyio.EndOfStream:
                        break
                if waiting.cancelled_caught:
                    data = KEEP_ALIVE
                await send({"type": "http.response.body", "body": data, "more_body": True})
            await send({"type": "http.response.body", "body": b"", "more_body": False})
            group.cancel_scope.cancel()


async def _no_body() -> Any:
    # `StreamingResponse` 要一個 body；這個回應自己寫 `__call__`，用不到它。
    return
    yield


# `openapi.json` 裡的回應（ADR-0072）：200 不列內容型別（實際是 `text/event-stream`）；六種事件的
# 目錄 `QaStreamEvents`（欄位名＝事件名稱、型別＝那種事件的內容）與保存用的 `QaAnswer` 直接放進
# components，前端照它們產生型別、自己讀串流。不在 200 底下列 `text/event-stream`：orval 會為不是
# JSON 的內容型別產生一段判斷 `content-type` 的程式，前端的 Tailwind 建置檢查會把那個字串誤認成
# 類別（`web/` 這一輪不准改）。429、503 是一般的錯誤回應。
_PROBLEM_SCHEMA: Final = {"$ref": f"#/components/schemas/{ProblemDetails.__name__}"}
_QA_RESPONSES: Final[dict[int | str, dict[str, Any]]] = {
    200: {
        "description": (
            "SSE（`text/event-stream`，規格檔不列內容型別）。每個事件是 `event: <名稱>` 加一行"
            " `data: <JSON>`；名稱與內容的型別見 components 的 `QaStreamEvents`（欄位名＝事件"
            "名稱）。"
        ),
    },
    429: {
        "description": "同時在跑的問答已經到上限（`request_rejected`，帶 `Retry-After`）",
        "content": {PROBLEM_MEDIA_TYPE: {"schema": _PROBLEM_SCHEMA}},
    },
    503: {
        "description": (
            "問答做不到：api 沒有 Anthropic 金鑰（`qa_not_configured`）或沒有 Cloudflare 金鑰"
            "（`search_embedding_unavailable`）"
        ),
        "content": {PROBLEM_MEDIA_TYPE: {"schema": _PROBLEM_SCHEMA}},
    },
}


def qa_openapi(app: FastAPI) -> Callable[[], dict[str, Any]]:
    """包住 `app.openapi`，讓問答端點的文件和實際一致：

    - 200 不列內容型別（FastAPI 會照回應類別加 `text/event-stream`＋`type: string`；理由見
      `_QA_RESPONSES` 上面的說明）。
    - 全站的 `default` 錯誤回應：FastAPI 把它掛在路由的回應型別（`text/event-stream`）底下，改回
      `application/problem+json`（錯誤回應不是串流）。
    - 沒有端點直接引用的模型（事件目錄 `QaStreamEvents`、保存用的 `QaAnswer`）加進 components；
      已經有的同名 schema 不覆寫（單元測試核對兩邊一樣）。

    同一份文件重複套也一樣。
    """
    original = app.openapi

    def openapi() -> dict[str, Any]:
        schema = original()
        for path_item in schema.get("paths", {}).values():
            for operation in path_item.values():
                responses = operation.get("responses", {})
                ok = responses.get("200", {})
                if EVENT_STREAM not in ok.get("content", {}):
                    continue
                del ok["content"]
                default = responses.get("default", {}).get("content", {})
                media = default.pop(EVENT_STREAM, None)
                if media is not None:
                    default[PROBLEM_MEDIA_TYPE] = media
        components = schema.setdefault("components", {}).setdefault("schemas", {})
        for model in _EXTRA_SCHEMAS:
            generated = model.model_json_schema(
                ref_template="#/components/schemas/{model}", mode="serialization"
            )
            for name, definition in generated.pop("$defs", {}).items():
                components.setdefault(name, definition)
            components.setdefault(model.__name__, generated)
        return schema

    return openapi


def install_qa_routes(app: FastAPI, routes: QaRoutes, auth_routes: AuthRoutes) -> None:
    """把問答路由裝到 `app` 上（登入與 `Origin` 檢查用 `auth_routes`）。一定要在 `mount_web` 之前
    呼叫。

    Raises:
        RuntimeError: 頁面殼已經掛上（之後才加的路由會被它蓋掉）。
    """
    if web_mounted(app):
        raise RuntimeError("頁面殼已經掛上：API 路由要在 mount_web 之前註冊")

    router = APIRouter(prefix=API_V1_PREFIX, dependencies=[Depends(origin_dependency(auth_routes))])
    slots = _StreamSlots(routes.max_streams)

    def acting_member(request: Request) -> AuthenticatedMember:
        # 和文獻庫、論文頁同一個比對（`auth.member_as_expected`）：先認 session（沒登入 401），
        # 再比對預期成員（409／400）；都在開串流之前。
        return member_as_expected(request, auth_routes)

    @router.post(
        "/qa", status_code=200, response_class=QaEventStreamResponse, responses=_QA_RESPONSES
    )
    def ask_question(
        body: QaQuestionBody,
        member: Annotated[AuthenticatedMember, Depends(acting_member)],
    ) -> QaEventStreamResponse:
        """問一題（提問的人是登入的成員自己），回 SSE：事件依序是 `status`、`route`、`text`／
        `citation`、`done`（失敗是 `error`）。開串流之前：問題或範圍不收 422 `request_invalid`，
        沒登入 401；`Origin` 缺少或不是本站 403 `origin_rejected`；`X-Radar-Expected-Member` 和
        登入的成員不同 409 `member_changed`、格式不對 400 `expected_member_invalid`；問答做不到
        503；同時在跑的問答到上限 429。"""
        if routes.unavailable is not None:
            raise ApiProblemError(routes.unavailable, headers=NO_STORE)
        try:
            question = routes.check_question(body.question)
        except InvalidSearchQueryError:
            raise ApiProblemError(ErrorCode.REQUEST_INVALID, headers=NO_STORE) from None
        scope = _SCOPES[body.scope]
        if not slots.acquire():
            log.warning("問答：同時在跑的串流已經到上限", limit=routes.max_streams)
            raise StarletteHTTPException(
                429, headers={"Retry-After": str(RETRY_AFTER_SECONDS), **NO_STORE}
            )
        viewer = member.viewer
        try:
            return QaEventStreamResponse(
                lambda emit: routes.answer(viewer, question, scope, emit),
                on_close=slots.release,
                keep_alive_seconds=routes.keep_alive_seconds,
            )
        except BaseException:
            slots.release()
            raise

    app.include_router(router)
    app.openapi = qa_openapi(app)  # type: ignore[method-assign]
