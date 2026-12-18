"""api 的上傳路由：建一批、每份一個 PUT 收檔（Story 6.2、ADR-0013「上傳」、ADR-0078）。

- 兩個端點都要登入（沒登入 401 `not_authenticated`）、`Origin` 要是本站（403 `origin_rejected`）、
  比對 `X-Radar-Expected-Member`（409／400，同文獻庫的 `acting_member`）。回應都帶
  `Cache-Control: no-store`。擁有者一律是登入的成員自己，請求裡不能指定。
- `POST /api/v1/uploads`（operationId `create_upload_batch`）：本文 `declared`、
  `share_out_of_scope`、`file_count`；勾了聲明又要分享、份數小於 1 → 422 `request_invalid`；
  份數超過上限 → 422 `upload_too_many_files`。回 201 與這一批。
- `PUT /api/v1/uploads/{batch_id}/items`（operationId `upload_item`）：**本文就是 PDF 的原始內容**
  （不用 multipart）；原始檔名放 `X-Radar-Filename`（百分比編碼的 UTF-8，當使用者輸入驗證，不寫
  日誌）。項目的 ID 由 api 產生（ADR-0013「傳到一半的檔案」第 1 點），所以是對批次底下的「項目」
  集合送 PUT、回 201 與收下的項目。批次不存在、是別人的、ID 不是 UUID → 同一個 404（讀內容之前
  就擋）；檔名標頭沒有、出現不只一次或不收 → 422 `request_invalid`（路由自己讀標頭，不經 FastAPI
  的標頭驗證：那一套的錯誤內容會帶原值）；`Content-Length` 寫錯、重複，或實收的和它不同 → 422
  `request_invalid`；超過單檔上限 → 413 `upload_too_large`（`Content-Length` 宣告超過的不讀內容
  就擋，沒宣告的收到超過的那一刻中斷）；開頭不是 `%PDF-` → 422 `upload_not_pdf`；這一批已經滿了
  → 422 `upload_too_many_files`；勾了聲明、超過「配額＋寬限」→ 409 `upload_quota_exceeded`。不接受
  的都不建紀錄、暫存的部分刪掉。
- `POST /api/v1/uploads/{batch_id}/seen`（operationId `mark_upload_batch_seen`，Story 6.4）：把自己
  的這一批記成「看過了」（導覽列的小圓點靠它消失），回 200 與第一次記的時間；重複呼叫不改那個時間。
  不存在、別人的、ID 不是 UUID → 同一個 404；還有項目在處理中（`received`、`identifying`）→ 409
  `upload_batch_processing`、不記。登入、`Origin`、預期成員的檢查和上面兩個一樣。
- 收檔在工作執行緒裡跑（`anyio.to_thread.run_sync`）：services 每要一塊內容就經
  `anyio.from_thread.run` 回事件迴圈讀 `request.stream()` 的下一塊，所以記憶體裡只有正在交給物件
  儲存的那一段。同時收幾份有上限（`UploadRoutes.limiter`，`config/uploads.yaml` 的
  `max_concurrent_uploads`）：超過的在事件迴圈裡排隊，不佔執行緒、不讀本文；收檔用的執行緒也不算在
  共用的那 40 條裡。瀏覽器中途斷線（`ClientDisconnect`）、等下一塊超過 `receive_idle_seconds`
  沒收到，或從第一次讀本文起超過 `receive_total_seconds` 還沒收完（一直慢慢送、每塊都沒超過閒置
  時限的也擋得住），在讀的那一刻丟出，寫入作廢、暫存檔刪掉、不建列，回 400 `request_rejected`。
- 上傳路由沒組（`openapi.json`、沒組上傳的測試，或 api 沒有物件儲存的設定）：三個端點照樣在，
  一律回 503 `upload_not_configured`（端點清單不因為有沒有物件儲存而不同）。
- 這裡只做形狀轉換與錯誤代碼的對應，權限與檢查在 `services/uploads`。一定要在 `mount_web` 之前裝。
"""

import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Annotated, Any, Final

import anyio
import anyio.from_thread
import anyio.to_thread
from fastapi import APIRouter, Depends, FastAPI, Request, Response
from pydantic import BaseModel, ConfigDict, Field
from starlette.requests import ClientDisconnect

from radar.domain.auth import AuthenticatedMember
from radar.domain.contracts import UtcDateTime
from radar.domain.errors import ErrorCode
from radar.domain.uploads import (
    MAX_FILENAME_HEADER_LENGTH,
    InvalidUploadFilenameError,
    UploadBatch,
    UploadItem,
    UploadsConfig,
    UploadStatus,
)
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
from radar.services import uploads as upload_service
from radar.services.uploads import (
    InvalidUploadBatchError,
    UploadBatchNotFoundError,
    UploadBatchStillProcessingError,
    UploadReceiveSetup,
    UploadRejectedError,
)

FILENAME_HEADER: Final = "X-Radar-Filename"
PDF_MEDIA_TYPE: Final = "application/pdf"
# `Content-Length` 最多幾位數（再長就是寫錯；也擋住超長數字讓 `int()` 丟例外）。
_MAX_LENGTH_DIGITS: Final = 20

# 建一批：（成員, declared, share_out_of_scope, 份數）→ 這一批。
type StartBatch = Callable[[MemberViewer, bool, bool, int], UploadBatch]
# 收一份：（成員, 批次 ID, 檔名標頭, 宣告的大小, 讀下一塊）→ 收下的項目。
type ReceiveItem = Callable[
    [MemberViewer, uuid.UUID, str, int | None, Callable[[], bytes]], UploadItem
]
# 記看過了：（成員, 批次 ID）→ 記好的這一批。
type MarkSeen = Callable[[MemberViewer, uuid.UUID], UploadBatch]


@dataclass(frozen=True)
class UploadRoutes:
    """上傳路由要用的函式（`build_upload_routes` 組；測試換成假的函式）。`unavailable` 不是 None
    時三個端點一律回這個代碼。`limiter` 是同時收幾份的上限（收檔的執行緒用它、不用共用的那一組）；
    `idle_seconds` 是等下一塊最多幾秒；`total_seconds` 是從第一次讀本文起、收完一份最多幾秒；
    `mark_seen` 記「這一批看過了」（Story 6.4）。"""

    unavailable: ErrorCode | None
    start_batch: StartBatch
    receive: ReceiveItem
    limiter: anyio.CapacityLimiter
    idle_seconds: float
    total_seconds: float
    # 有預設值：既有的呼叫端（上傳做不到時的路由、單元測試的假路由）不用改；預設的那個一呼叫就丟錯，
    # 只有「組了上傳卻沒給這個」的寫錯才會走到（`unavailable` 有值時端點先回 503、不呼叫它）。
    mark_seen: MarkSeen = field(default=lambda *_args: _never_called())


def _never_called(*_args: object) -> Any:
    raise RuntimeError("上傳沒有組進路由")


def upload_routes_unavailable() -> UploadRoutes:
    """上傳做不到時的路由（`openapi.json`、沒組上傳的測試、api 沒有物件儲存的設定）。"""
    return UploadRoutes(
        unavailable=ErrorCode.UPLOAD_NOT_CONFIGURED,
        start_batch=_never_called,
        receive=_never_called,
        limiter=anyio.CapacityLimiter(1),
        idle_seconds=1.0,
        total_seconds=1.0,
    )


@dataclass(frozen=True)
class ReceiveLimits:
    """`config/uploads.yaml` 的同時份數、閒置時限、總時限 → 路由用的上限與秒數。"""

    limiter: anyio.CapacityLimiter
    idle_seconds: float
    total_seconds: float


def receive_limits(config: UploadsConfig) -> ReceiveLimits:
    """`config/uploads.yaml` 的同時份數、閒置時限、總時限 → 路由用的上限與秒數。"""
    return ReceiveLimits(
        limiter=anyio.CapacityLimiter(config.max_concurrent_uploads),
        idle_seconds=float(config.receive_idle_seconds),
        total_seconds=float(config.receive_total_seconds),
    )


def build_upload_routes(database: Database, setup: UploadReceiveSetup | None) -> UploadRoutes:
    """用資料庫與收檔的設定組好上傳路由；`setup` 是 None 時一律回 `upload_not_configured`。"""
    if setup is None:
        return upload_routes_unavailable()
    ready = setup
    limits = receive_limits(ready.config)

    def start_batch(
        viewer: MemberViewer, declared: bool, share_out_of_scope: bool, file_count: int
    ) -> UploadBatch:
        return upload_service.start_upload_batch(
            viewer,
            database,
            ready.config,
            declared=declared,
            share_out_of_scope=share_out_of_scope,
            file_count=file_count,
        )

    def receive(
        viewer: MemberViewer,
        batch_id: uuid.UUID,
        filename_header: str,
        content_length: int | None,
        next_chunk: Callable[[], bytes],
    ) -> UploadItem:
        return upload_service.receive_upload(
            viewer,
            database,
            ready,
            batch_id=batch_id,
            filename_header=filename_header,
            content_length=content_length,
            next_chunk=next_chunk,
        )

    def mark_seen(viewer: MemberViewer, batch_id: uuid.UUID) -> UploadBatch:
        return upload_service.mark_upload_batch_seen(viewer, database, batch_id)

    return UploadRoutes(
        unavailable=None,
        start_batch=start_batch,
        receive=receive,
        limiter=limits.limiter,
        idle_seconds=limits.idle_seconds,
        total_seconds=limits.total_seconds,
        mark_seen=mark_seen,
    )


class UploadBatchBody(BaseModel):
    """建一批的請求內容。擁有者一律是登入的成員自己（不能在這裡指定）。"""

    model_config = ConfigDict(frozen=True, extra="forbid")

    declared: bool
    share_out_of_scope: bool
    # 上限不寫在這裡：超過 `max_files_per_batch` 的由 services 回 `upload_too_many_files`。
    file_count: int = Field(ge=1)


class UploadBatchResponse(BaseModel):
    """一批：ID、有沒有勾下載聲明、要不要分享追蹤範圍外的書目、建立的時間（UTC）。"""

    model_config = ConfigDict(frozen=True, extra="forbid")

    id: uuid.UUID
    declared: bool
    share_out_of_scope: bool
    created_at: UtcDateTime


class UploadItemResponse(BaseModel):
    """收下的一份：ID、所在的批次、狀態（剛收下一律是 `received`）、大小（位元組）。"""

    model_config = ConfigDict(frozen=True, extra="forbid")

    id: uuid.UUID
    batch_id: uuid.UUID
    status: UploadStatus
    size_bytes: int


class UploadBatchSeenResponse(BaseModel):
    """記好「看過了」的一批：ID 與第一次記的時間（UTC）。"""

    model_config = ConfigDict(frozen=True, extra="forbid")

    id: uuid.UUID
    results_seen_at: UtcDateTime


def _not_found() -> ApiProblemError:
    # 不存在、別人的、壞 ID 都是這一個：狀態碼、本文、標頭相同。
    return ApiProblemError(ErrorCode.NOT_FOUND, headers=NO_STORE)


def _problem(code: ErrorCode) -> ApiProblemError:
    return ApiProblemError(code, headers=NO_STORE)


def _content_length(request: Request) -> int | None:
    """宣告的大小；沒有是 None。寫錯（不是非負整數、超過 20 位數、重複出現）丟
    `request_invalid`。"""
    values = request.headers.getlist("content-length")
    if not values:
        return None
    value = values[0]
    if (
        len(values) != 1
        or not value.isascii()
        or not value.isdigit()
        or len(value) > _MAX_LENGTH_DIGITS
    ):
        raise _problem(ErrorCode.REQUEST_INVALID)
    return int(value)


def _filename_header(request: Request) -> str:
    """`X-Radar-Filename` 的原值（解碼與驗證在 services）。沒有或出現不只一次丟 `request_invalid`；
    錯誤內容不帶原值。"""
    values = request.headers.getlist(FILENAME_HEADER)
    if len(values) != 1:
        raise _problem(ErrorCode.REQUEST_INVALID)
    return values[0]


class UploadReceiveIdleError(Exception):
    """等下一塊超過閒置時限：當成斷線（寫入作廢、暫存檔刪掉、不建列）。"""


class UploadReceiveDeadlineError(Exception):
    """從第一次讀本文起超過總時限還沒收完：當成斷線（寫入作廢、暫存檔刪掉、不建列）。"""


_PROBLEM_SCHEMA: Final = {"$ref": f"#/components/schemas/{ProblemDetails.__name__}"}


def _problem_response(description: str) -> dict[str, Any]:
    return {
        "description": description,
        "content": {PROBLEM_MEDIA_TYPE: {"schema": _PROBLEM_SCHEMA}},
    }


_BATCH_RESPONSES: Final[dict[int | str, dict[str, Any]]] = {
    422: _problem_response(
        "參數不合規則（`request_invalid`）或份數超過上限（`upload_too_many_files`）"
    ),
    503: _problem_response("api 沒有組上傳（`upload_not_configured`）"),
}
_ITEM_RESPONSES: Final[dict[int | str, dict[str, Any]]] = {
    409: _problem_response("勾了聲明、超過配額加寬限（`upload_quota_exceeded`）"),
    413: _problem_response("超過單檔上限（`upload_too_large`）"),
    422: _problem_response(
        "檔名或 `Content-Length` 不收、實收的大小和宣告的不同（`request_invalid`）、開頭不是 "
        "`%PDF-`（`upload_not_pdf`）或這一批已經滿了（`upload_too_many_files`）"
    ),
    503: _problem_response("api 沒有組上傳（`upload_not_configured`）"),
}
_SEEN_RESPONSES: Final[dict[int | str, dict[str, Any]]] = {
    404: _problem_response("批次不存在或是別人的（`not_found`）"),
    409: _problem_response("這一批還有項目在處理中（`upload_batch_processing`）"),
    503: _problem_response("api 沒有組上傳（`upload_not_configured`）"),
}
# PUT 的本文是 PDF 的原始內容、檔名標頭由處理函式自己讀（FastAPI 看不到這兩樣），文件在這裡補。
_ITEM_REQUEST_BODY: Final[dict[str, Any]] = {
    "parameters": [
        {
            "name": FILENAME_HEADER,
            "in": "header",
            "required": True,
            "description": "原始檔名（百分比編碼的 UTF-8，只能出現一次）",
            "schema": {"type": "string", "maxLength": MAX_FILENAME_HEADER_LENGTH},
        }
    ],
    "requestBody": {
        "required": True,
        "content": {PDF_MEDIA_TYPE: {"schema": {"type": "string", "format": "binary"}}},
    },
}


def install_upload_routes(app: FastAPI, routes: UploadRoutes, auth_routes: AuthRoutes) -> None:
    """把上傳路由裝到 `app` 上（登入與 `Origin` 檢查用 `auth_routes`）。一定要在 `mount_web` 之前
    呼叫。

    Raises:
        RuntimeError: 頁面殼已經掛上（之後才加的路由會被它蓋掉）。
    """
    if web_mounted(app):
        raise RuntimeError("頁面殼已經掛上：API 路由要在 mount_web 之前註冊")

    router = APIRouter(prefix=API_V1_PREFIX, dependencies=[Depends(origin_dependency(auth_routes))])

    def acting_member(request: Request) -> AuthenticatedMember:
        # 和文獻庫、問答同一個比對（`auth.member_as_expected`）：先認 session（沒登入 401），
        # 再比對預期成員（409／400）；都在讀內容之前。
        return member_as_expected(request, auth_routes)

    @router.post("/uploads", status_code=201, responses=_BATCH_RESPONSES)
    def create_upload_batch(
        body: UploadBatchBody,
        member: Annotated[AuthenticatedMember, Depends(acting_member)],
        response: Response,
    ) -> UploadBatchResponse:
        """建一批上傳（擁有者是登入的成員自己），回 201。勾了聲明又要分享、份數小於 1 →
        422 `request_invalid`；份數超過上限 → 422 `upload_too_many_files`；沒登入 401；`Origin`
        缺少或不是本站 403 `origin_rejected`；`X-Radar-Expected-Member` 和登入的成員不同 409
        `member_changed`、格式不對 400 `expected_member_invalid`；api 沒有組上傳 503。"""
        if routes.unavailable is not None:
            raise _problem(routes.unavailable)
        try:
            batch = routes.start_batch(
                member.viewer, body.declared, body.share_out_of_scope, body.file_count
            )
        except InvalidUploadBatchError:
            raise _problem(ErrorCode.REQUEST_INVALID) from None
        except UploadRejectedError as exc:
            raise _problem(exc.code) from None
        response.headers.update(NO_STORE)
        return UploadBatchResponse(
            id=batch.id,
            declared=batch.declared,
            share_out_of_scope=batch.share_out_of_scope,
            created_at=batch.created_at,
        )

    @router.put(
        "/uploads/{batch_id}/items",
        status_code=201,
        responses=_ITEM_RESPONSES,
        openapi_extra=_ITEM_REQUEST_BODY,
    )
    async def upload_item(
        batch_id: str,
        request: Request,
        member: Annotated[AuthenticatedMember, Depends(acting_member)],
        response: Response,
    ) -> UploadItemResponse:
        """收一份 PDF（本文是 PDF 的原始內容，原始檔名放 `X-Radar-Filename`，百分比編碼的 UTF-8）
        進自己的批次，回 201 與收下的項目。批次不存在、是別人的 404；檔名沒有、重複或不收 422
        `request_invalid`；`Content-Length` 寫錯或和實收的不同 422 `request_invalid`；超過單檔上限
        413 `upload_too_large`；開頭不是 `%PDF-` 422 `upload_not_pdf`；這一批已經滿了 422
        `upload_too_many_files`；勾了聲明、超過配額加寬限 409 `upload_quota_exceeded`；中途斷線、
        太久沒收到下一塊或整份送太久 400 `request_rejected`；沒登入 401；`Origin` 缺少或不是本站 403
        `origin_rejected`；`X-Radar-Expected-Member` 和登入的成員不同 409 `member_changed`、格式不對
        400 `expected_member_invalid`；api 沒有組上傳 503。"""
        if routes.unavailable is not None:
            raise _problem(routes.unavailable)
        try:
            batch = uuid.UUID(batch_id)
        except ValueError:
            raise _not_found() from None
        filename = _filename_header(request)
        declared_length = _content_length(request)
        body = request.stream()
        idle_seconds = routes.idle_seconds
        total_seconds = routes.total_seconds
        # 總時限從第一次讀本文起算（排隊等名額的時間不算）。
        deadline: float | None = None

        async def next_chunk() -> bytes:
            nonlocal deadline
            now = anyio.current_time()
            if deadline is None:
                deadline = now + total_seconds
            remaining = deadline - now
            if remaining <= 0:
                raise UploadReceiveDeadlineError
            # 這一塊最多等「閒置時限」與「總時限剩下的」兩者中較短的。
            by_deadline = remaining < idle_seconds
            try:
                with anyio.fail_after(remaining if by_deadline else idle_seconds):
                    return await anext(body)
            except StopAsyncIteration:
                return b""
            except TimeoutError:
                if by_deadline:
                    raise UploadReceiveDeadlineError from None
                raise UploadReceiveIdleError from None

        def pull() -> bytes:
            return anyio.from_thread.run(next_chunk)

        viewer = member.viewer
        try:
            # 同時收幾份的上限在這裡：等的人在事件迴圈裡排隊（不佔執行緒、還沒讀本文）。
            item = await anyio.to_thread.run_sync(
                lambda: routes.receive(viewer, batch, filename, declared_length, pull),
                limiter=routes.limiter,
            )
        except UploadBatchNotFoundError:
            raise _not_found() from None
        except InvalidUploadFilenameError:
            raise _problem(ErrorCode.REQUEST_INVALID) from None
        except UploadRejectedError as exc:
            raise _problem(exc.code) from None
        except ClientDisconnect, UploadReceiveIdleError, UploadReceiveDeadlineError:
            # 瀏覽器已經離開、太久沒送或整份送太久：寫入已作廢、暫存檔已刪，回什麼多半沒人收。
            raise _problem(ErrorCode.REQUEST_REJECTED) from None
        finally:
            await body.aclose()
        response.headers.update(NO_STORE)
        return UploadItemResponse(
            id=item.id, batch_id=item.batch_id, status=item.status, size_bytes=item.size_bytes
        )

    @router.post("/uploads/{batch_id}/seen", responses=_SEEN_RESPONSES)
    def mark_upload_batch_seen(
        batch_id: str,
        member: Annotated[AuthenticatedMember, Depends(acting_member)],
        response: Response,
    ) -> UploadBatchSeenResponse:
        """把自己的這一批記成「看過了」，回 200 與第一次記的時間（重複呼叫不改）。不存在、是別人的
        404；還有項目在處理中 409 `upload_batch_processing`（不記）；沒登入 401；`Origin` 缺少或不是
        本站 403 `origin_rejected`；`X-Radar-Expected-Member` 和登入的成員不同 409
        `member_changed`、格式不對 400 `expected_member_invalid`；api 沒有組上傳 503。"""
        if routes.unavailable is not None:
            raise _problem(routes.unavailable)
        try:
            batch_uuid = uuid.UUID(batch_id)
        except ValueError:
            raise _not_found() from None
        try:
            batch = routes.mark_seen(member.viewer, batch_uuid)
        except UploadBatchNotFoundError:
            raise _not_found() from None
        except UploadBatchStillProcessingError:
            raise _problem(ErrorCode.UPLOAD_BATCH_PROCESSING) from None
        if batch.results_seen_at is None:  # 服務一定填了；型別上收窄
            raise RuntimeError("記看過了卻沒有時間")
        response.headers.update(NO_STORE)
        return UploadBatchSeenResponse(id=batch.id, results_seen_at=batch.results_seen_at)

    app.include_router(router)
