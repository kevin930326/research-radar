"""api 的問答路由：一題問答，用 SSE 邊做邊送（Story 5.2、FR-28～FR-30、ADR-0006、ADR-0072）。

- `POST /api/v1/qa`（operationId `ask_question`）：要登入（沒登入 401 `not_authenticated`）、
  `Origin` 要是本站（403 `origin_rejected`）、比對 `X-Radar-Expected-Member`（409／400，同文獻庫的
  `acting_member`）。請求內容只有問題與範圍（`personal`／`lab`／`tracked`）；**提問的人一律是登入的
  成員自己**，請求裡不能指定（多的欄位 422）。
- 開串流之前就擋下的（一般的錯誤回應，不開串流）：問題不收（空的、超過 `query_max_length`、不收的
  字元）或範圍不對 → 422 `request_invalid`；api 沒有 Anthropic 金鑰 → 503 `qa_not_configured`；
  沒有 Cloudflare 金鑰 → 503 `search_embedding_unavailable`（和搜尋一樣）；同時在跑的串流已經到上限
  （`RADAR_QA_MAX_CONCURRENT_STREAMS`）→ 429 `request_rejected`（帶 `Retry-After`）；提問的成員今天
  （台北時間）的題數用完 → 429 `qa_daily_limit_reached`（Story 5.3、ADR-0076；不檢索、不呼叫模型、
  不記帳；事前不知道這一題會走哪一條路由，所以不分種類一律擋）。題數看兩次：建回應之前一次、拿到
  串流名額之後送標頭之前再一次（前一題可能剛好在中間扣完最後一題、還掉名額，審查 C-H1）。
- 一題正常結束（送 `done` 之前）：`services/qa_history.record_qa_answer` 存問答紀錄、有出處的回答
  加一題，`done` 帶今天還剩幾題（`build_qa_routes` 接在 `stream_question` 的 `on_answer`）。存紀錄
  失敗 → `error`（`internal_error`），不送 `done`、紀錄與題數都不留。
- 問答紀錄與 `GET /api/v1/me/status` 的路由在 `entrypoints/api/qa_history.py`，由這裡的
  `install_qa_routes` 一起裝；沒有 Anthropic 金鑰時它們照樣用資料庫組好（`build_qa_routes`）。
- 回應是 `text/event-stream`：每個事件一段 `event: <名稱>` ＋ `data: <一行 JSON>`，名稱只有六種
  （`route`、`status`、`text`、`citation`、`done`、`error`），內容是 `domain/contracts` 的模型，
  事件順序見 `services/qa.stream_question`。`text` 的字不加 HTML、不轉義（淨化在前端的 `AiText`）。
  很久沒有事件時送 SSE 的註解行（`: keep-alive`）保持連線。
- 標頭：`Cache-Control: no-store, no-transform` 與 `X-Accel-Buffering: no`（中間的代理不快取、不
  緩衝、不壓縮），`Content-Type: text/event-stream; charset=utf-8`。
- 一題在一條工作執行緒裡跑（`anyio.to_thread.run_sync`）；每送一個事件，工作執行緒都等 ASGI 的
  `send()` 做完（或失敗）才往下（所以第一個 `status` 真的送出去之前不會開始檢索）。另一個工作讀
  `receive()`，收到 `http.disconnect` 就設一個工作執行緒看得到的取消旗標（並打斷正在送的那一個
  事件）；服務層與閘門每收到一段都看這個旗標，停止向模型要字並記帳；回應等工作執行緒做完收尾才結束。
  送事件或保持連線的註解行失敗也當成離開（設旗標、收掉等斷線與保持連線的工作，審查 N1）。
  同時串流的名額在回應自己的 `__call__` 裡拿、在同一個 `try`／`finally` 還（ADR-0072）。
- 這裡不判斷看不看得到論文：檢索與讀候選都用提問者的 viewer（`services/qa`）。日誌不記問題、回答、
  出處（NFR-15）。一定要在 `mount_web` 之前裝。
"""

import threading
from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from typing import Annotated, Any, Final, Literal

import anyio
import anyio.abc
import structlog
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
from radar.entrypoints.api.qa_history import (
    QaHistoryRoutes,
    build_qa_history_routes,
    install_qa_history_routes,
)
from radar.entrypoints.api.web import web_mounted
from radar.entrypoints.bootstrap import Database
from radar.services import qa as qa_service
from radar.services import qa_history as qa_history_service
from radar.services.qa import QaClientLeft, QaCompleted, QaEmit, QaEventPayload, QaSetup
from radar.services.qa_history import QaHistorySetup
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

# 沒有被任何端點直接引用、要另外加進 `openapi.json` components 的模型：事件目錄 `QaStreamEvents`
# （200 不列內容型別，見 `_QA_RESPONSES`）與保存用的 `QaAnswer`（前端與之後的問答紀錄、示範站的
# `qa.json` 用同一個型別）。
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


# 一題的串流：（提問的成員, 問題, 範圍, 送事件, 瀏覽器離開了沒有）。
type QaAnswerFunction = Callable[[MemberViewer, str, MemberScope, QaEmit, QaClientLeft], object]
# 工作執行緒裡跑的一題：（送事件, 瀏覽器離開了沒有）。
type QaProduce = Callable[[QaEmit, QaClientLeft], object]


@dataclass(frozen=True)
class QaRoutes:
    """問答路由要用的函式（`build_qa_routes` 組；測試換成假的函式）。

    - `unavailable`：問答現在做不到時的代碼（`qa_not_configured`、`search_embedding_unavailable`），
      None＝可以問。
    - `check_question`：開串流之前驗問題（丟 `InvalidSearchQueryError`）。
    - `answer`：一題的串流（在工作執行緒裡呼叫，用 `emit` 送事件、用 `client_left` 看瀏覽器離開
      了沒有）。
    - `max_streams`：同時在跑的串流上限。
    - `keep_alive_seconds`：多久沒有事件就送一次註解行。
    - `remaining_questions`：提問的成員今天還能問幾題（開串流之前看；0 → 429
      `qa_daily_limit_reached`）。`build_qa_routes` 一定會給；None＝不看題數（只有直接建
      `QaRoutes` 的單元測試用到，沒有資料庫可查）。
    - `history`：問答紀錄與 `/me/status` 的路由；None＝那幾個端點回 503 `qa_not_configured`。
    """

    unavailable: ErrorCode | None
    check_question: Callable[[str], str]
    answer: QaAnswerFunction
    max_streams: int
    keep_alive_seconds: float = KEEP_ALIVE_SECONDS
    remaining_questions: Callable[[MemberViewer], int] | None = None
    history: QaHistoryRoutes | None = None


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
    history: QaHistorySetup | None = None,
) -> QaRoutes:
    """用資料庫與問答的設定組好問答路由。

    - `setup` 是 None（api 沒有 Anthropic 金鑰回 `qa_not_configured`、沒有 Cloudflare 金鑰回
      `search_embedding_unavailable`）→ 問答一律回 `unavailable`；問答紀錄與 `/me/status` 照樣用
      `history` 組好（`history` 也是 None 才回 503）。
    - `history` 沒給、`setup` 有：從 `setup` 拿（上限是檢索設定的 `qa_daily_question_limit`，
      預算與時鐘同 `setup`）。
    - 每一題的串流都接上 `on_answer`（存紀錄、加題數，回剩餘題數放進 `done`）；開串流之前看今天
      還剩幾題。
    """
    if history is None and setup is not None:
        history = QaHistorySetup(
            daily_limit=setup.retrieval.retrieval.qa_daily_question_limit,
            budget=setup.budget,
            clock=setup.clock,
        )
    history_routes = None if history is None else build_qa_history_routes(database, history)
    if setup is None or history is None:
        return replace(qa_routes_unavailable(unavailable), history=history_routes)
    ready = setup
    quota = history

    def check_question(question: str) -> str:
        return qa_service.check_question(ready, question)

    def remaining_questions(viewer: MemberViewer) -> int:
        return qa_history_service.count_remaining_questions(viewer, database, quota)

    def answer(
        viewer: MemberViewer,
        question: str,
        scope: MemberScope,
        emit: QaEmit,
        client_left: QaClientLeft,
    ) -> object:
        def on_answer(completed: QaCompleted) -> int:
            # 這一題的提問者、清理過的問題與範圍（Story 5.3）。
            return qa_history_service.record_qa_answer(
                viewer, database, quota, question=question, scope=scope, completed=completed
            )

        return qa_service.stream_question(
            viewer,
            database,
            ready,
            question=question,
            scope=scope,
            emit=emit,
            client_left=client_left,
            on_answer=on_answer,
        )

    return QaRoutes(
        unavailable=None,
        check_question=check_question,
        answer=answer,
        max_streams=max_streams,
        remaining_questions=remaining_questions,
        history=history_routes,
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
    def limit(self) -> int:
        return self._limit

    @property
    def used(self) -> int:
        with self._lock:
            return self._used


class _Channel:
    """一條串流的事件通道（在事件迴圈裡用；`emit` 給工作執行緒用）。

    - `emit(payload)`（工作執行緒）：把事件交給事件迴圈，**等 ASGI 的 `send()` 做完（或失敗）**才
      回（中間隔著全站中介層時，多交一塊空的本文，等事件真的到最外層）；回 False＝瀏覽器已經離開。
    - `left`：取消旗標（`threading.Event`）。收到 `http.disconnect`、送事件失敗、回應被取消時設
      起來，並打斷正在送的那一個事件；工作執行緒隨時看得到（沒有事件要送時也一樣）。
    - `serving`：`_serve` 那一組工作（等斷線、保持連線）的取消範圍；`leave()` 也一起取消它，送事件
      失敗之後不留還在跑的工作（審查 N1）。
    - 送事件與保持連線的註解行用同一把鎖，一次只送一個。
    """

    def __init__(self, send: Send) -> None:
        self._send = send
        self._lock = anyio.Lock()
        self._sending: anyio.CancelScope | None = None
        self.serving: anyio.CancelScope | None = None
        self.left = threading.Event()
        self.last_sent = anyio.current_time()

    def leave(self) -> None:
        """設取消旗標，打斷正在送的事件，並收掉 `_serve` 那一組工作（在事件迴圈裡呼叫）。"""
        self.left.set()
        if self._sending is not None:
            self._sending.cancel()
        if self.serving is not None:
            self.serving.cancel()

    async def deliver(self, data: bytes) -> bool:
        """送一塊本文；送完回 True，瀏覽器已經離開或送失敗回 False。"""
        if self.left.is_set():
            return False
        async with self._lock:
            if self.left.is_set():
                return False
            with anyio.CancelScope() as sending:
                self._sending = sending
                try:
                    await self._send(
                        {"type": "http.response.body", "body": data, "more_body": True}
                    )
                    # 再交一塊空的本文：中間層（全站的 `BaseHTTPMiddleware`）一次只往前看一塊，要等
                    # 上一塊真的交給伺服器的 `send()` 做完才收下一塊；這一塊收下＝事件已經送到最外層
                    # （審查 C5）。空的本文不會送出任何位元組。
                    await self._send({"type": "http.response.body", "body": b"", "more_body": True})
                except Exception as error:
                    # 連線已經斷了（伺服器丟的錯依實作而定）：當成瀏覽器離開。
                    log.info("問答：送事件失敗", error_type=type(error).__name__)
                    self.leave()
                    return False
                finally:
                    self._sending = None
            if sending.cancelled_caught:
                return False
            self.last_sent = anyio.current_time()
            return True

    def emit(self, payload: QaEventPayload) -> bool:
        """工作執行緒送一個事件（見類別說明）。"""
        if self.left.is_set():
            return False
        data = encode_event(payload)
        try:
            return anyio.from_thread.run(self.deliver, data)
        except Exception as error:
            # 事件迴圈那邊被取消或已經結束：當成瀏覽器離開。
            log.info("問答：送事件時事件迴圈不收", error_type=type(error).__name__)
            self.left.set()
            return False


class QaEventStreamResponse(StreamingResponse):
    """問答的 SSE 回應：在工作執行緒裡跑 `produce(emit, client_left)`（見 `_Channel`）。

    - 一開始在 `__call__` 裡拿同時串流的名額，拿不到就丟 429（全站的錯誤處理轉成 problem，還沒送任何
      東西）；拿到之後不管怎麼結束都在同一個 `finally` 還（請求在 `__call__` 之前就被取消時不會拿，
      不會漏，審查 A6）。
    - 拿到名額之後、送標頭之前叫 `admit`（有給時；在工作執行緒裡）：它丟的錯（例如今天的題數用完的
      `ApiProblemError`）原樣往外丟，不開串流、名額照還。
    - 收到 `http.disconnect`、送東西失敗或回應被取消：設取消旗標、收掉等斷線與保持連線的工作，再
      **等工作執行緒做完**（閘門停止要字、記帳、改 run）才結束；不會留下還在跑的執行緒。
    - `produce` 丟了非預期的例外：只送 `error`（`internal_error`，不帶訊息），日誌只記類別。
    - 很久（`keep_alive_seconds`）沒有送東西時送 SSE 的註解行。
    """

    media_type = EVENT_STREAM

    def __init__(
        self,
        produce: QaProduce,
        *,
        slots: _StreamSlots,
        keep_alive_seconds: float = KEEP_ALIVE_SECONDS,
        admit: Callable[[], None] | None = None,
    ) -> None:
        super().__init__(
            _no_body(),
            headers=dict(STREAM_HEADERS),
            media_type=f"{EVENT_STREAM}; charset=utf-8",
        )
        self._produce = produce
        self._slots = slots
        self._keep_alive = keep_alive_seconds
        self._admit = admit

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if not self._slots.acquire():
            log.warning("問答：同時在跑的串流已經到上限", limit=self._slots.limit)
            raise StarletteHTTPException(
                429, headers={"Retry-After": str(RETRY_AFTER_SECONDS), **NO_STORE}
            )
        try:
            if self._admit is not None:
                # 拿到名額之後、送標頭之前的最後一關（今天的題數，審查 C-H1）：會查資料庫，放到工作
                # 執行緒；丟 `ApiProblemError` 就不開串流（還沒送任何東西，全站的錯誤處理轉成
                # problem），名額照樣在下面的 `finally` 還。
                await anyio.to_thread.run_sync(self._admit)
            await self._stream(receive, send)
        finally:
            self._slots.release()

    async def _stream(self, receive: Receive, send: Send) -> None:
        channel = _Channel(send)
        await send(
            {"type": "http.response.start", "status": self.status_code, "headers": self.raw_headers}
        )
        finished = anyio.Event()
        async with anyio.create_task_group() as group:

            async def produce() -> None:
                try:
                    # 不能取消（`abandon_on_cancel` 預設 False）：取消時也等工作執行緒自己收尾。
                    await anyio.to_thread.run_sync(self._run_producer, channel)
                finally:
                    finished.set()

            group.start_soon(produce)
            try:
                await self._serve(receive, channel, finished)
            finally:
                # 瀏覽器離開、被取消：設取消旗標（工作執行緒下一次看旗標就停）。正常做完時沒有影響。
                if not finished.is_set():
                    channel.leave()
        if not channel.left.is_set():
            await send({"type": "http.response.body", "body": b"", "more_body": False})

    def _run_producer(self, channel: _Channel) -> None:
        try:
            self._produce(channel.emit, channel.left.is_set)
        except Exception as error:
            log.error("問答串流的工作執行緒出了非預期的錯", error_type=type(error).__name__)
            channel.emit(QaErrorEvent.for_code(ErrorCode.INTERNAL_ERROR))

    async def _serve(self, receive: Receive, channel: _Channel, finished: anyio.Event) -> None:
        """工作執行緒做完、瀏覽器離開或送東西失敗時回來；期間很久沒有送東西就送註解行。

        `channel.leave()`（收到斷線、送事件或註解行失敗）會取消這一組；每個迴圈每一圈都有等待點。
        """
        async with anyio.create_task_group() as group:

            async def watch_disconnect() -> None:
                while True:
                    message = await receive()
                    if message["type"] == "http.disconnect":
                        channel.leave()  # 連這一組一起取消
                        return

            async def keep_alive() -> None:
                while True:
                    idle = anyio.current_time() - channel.last_sent
                    if idle >= self._keep_alive:
                        if not await channel.deliver(KEEP_ALIVE):
                            # 瀏覽器已經離開或送失敗：不再送。不能回頭再試——`deliver` 看到旗標
                            # 就直接回 False、中間沒有等待點，會變成卡住整個事件迴圈的空轉
                            # （審查 N1）。
                            return
                        continue
                    await anyio.sleep(self._keep_alive - idle)

            channel.serving = group.cancel_scope
            try:
                group.start_soon(watch_disconnect)
                group.start_soon(keep_alive)
                await finished.wait()
                group.cancel_scope.cancel()
            finally:
                channel.serving = None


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
        "description": (
            "同時在跑的問答已經到上限（`request_rejected`，帶 `Retry-After`），或提問的成員今天的"
            "題數用完了（`qa_daily_limit_reached`）"
        ),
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
                if not isinstance(operation, dict):
                    continue  # path 層級的欄位（`parameters`、`summary` 等）不是操作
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
        503；同時在跑的問答到上限 429 `request_rejected`；今天的題數用完 429
        `qa_daily_limit_reached`。"""
        if routes.unavailable is not None:
            raise ApiProblemError(routes.unavailable, headers=NO_STORE)
        try:
            question = routes.check_question(body.question)
        except InvalidSearchQueryError:
            raise ApiProblemError(ErrorCode.REQUEST_INVALID, headers=NO_STORE) from None
        scope = _SCOPES[body.scope]
        viewer = member.viewer
        remaining_questions = routes.remaining_questions

        def check_quota() -> None:
            # 題數用完：開串流之前擋下（不檢索、不呼叫模型、不記帳；Story 5.3、ADR-0076）。
            if remaining_questions is not None and remaining_questions(viewer) <= 0:
                log.info("問答：今天的題數用完，擋下", code=ErrorCode.QA_DAILY_LIMIT_REACHED.value)
                raise ApiProblemError(ErrorCode.QA_DAILY_LIMIT_REACHED, headers=NO_STORE)

        # 先看一次（用完的人不必等名額）；拿到名額之後、送標頭之前再看一次（`admit`）：前一題可能在
        # 這兩步之間扣完最後一題、還掉名額（審查 C-H1）。這樣同時串流時最多只會多「同時串流上限
        # − 1」題（ADR-0076）。
        check_quota()
        # 名額在回應的 `__call__` 裡拿與還（見 `QaEventStreamResponse`）。
        return QaEventStreamResponse(
            lambda emit, client_left: routes.answer(viewer, question, scope, emit, client_left),
            slots=slots,
            keep_alive_seconds=routes.keep_alive_seconds,
            admit=None if remaining_questions is None else check_quota,
        )

    app.include_router(router)
    install_qa_history_routes(app, routes.history, auth_routes)
    app.openapi = qa_openapi(app)  # type: ignore[method-assign]
