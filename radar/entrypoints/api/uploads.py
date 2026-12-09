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
  集合送 PUT、回 200 與收下的項目。批次不存在、是別人的、ID 不是 UUID → 同一個 404（讀內容之前
  就擋）；檔名沒有或不收 → 422 `request_invalid`；超過單檔上限 → 413 `upload_too_large`
  （`Content-Length` 宣告超過的不讀內容就擋，沒宣告的收到超過的那一刻中斷）；開頭不是 `%PDF-`
  → 422 `upload_not_pdf`；這一批已經滿了 → 422 `upload_too_many_files`；勾了聲明、超過
  「配額＋寬限」→ 409 `upload_quota_exceeded`。不接受的都不建紀錄、暫存的部分刪掉。
- 收檔在工作執行緒裡跑（`anyio.to_thread.run_sync`）：services 每要一塊內容就經
  `anyio.from_thread.run` 回事件迴圈讀 `request.stream()` 的下一塊，所以記憶體裡只有正在交給物件
  儲存的那一段。瀏覽器中途斷線（`ClientDisconnect`）在讀的那一刻丟出，寫入作廢、暫存檔刪掉、不建列。
- 上傳路由沒組（`openapi.json`、沒組上傳的測試，或 api 沒有物件儲存的設定）：兩個端點照樣在，
  一律回 503 `upload_not_configured`（端點清單不因為有沒有物件儲存而不同）。
- 這裡只做形狀轉換與錯誤代碼的對應，權限與檢查在 `services/uploads`。一定要在 `mount_web` 之前裝。
"""

import uuid
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass
from typing import Annotated, Any, Final

import anyio
import anyio.from_thread
import anyio.to_thread
from fastapi import APIRouter, Depends, FastAPI, Header, Request, Response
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
    UploadReceiveSetup,
    UploadRejectedError,
)

FILENAME_HEADER: Final = "X-Radar-Filename"
PDF_MEDIA_TYPE: Final = "application/pdf"

# 建一批：（成員, declared, share_out_of_scope, 份數）→ 這一批。
type StartBatch = Callable[[MemberViewer, bool, bool, int], UploadBatch]
# 收一份：（成員, 批次 ID, 檔名標頭, 宣告的大小, 讀下一塊）→ 收下的項目。
type ReceiveItem = Callable[
    [MemberViewer, uuid.UUID, str, int | None, Callable[[], bytes]], UploadItem
]


@dataclass(frozen=True)
class UploadRoutes:
    """上傳路由要用的函式（`build_upload_routes` 組；測試換成假的函式）。`unavailable` 不是 None
    時兩個端點一律回這個代碼。"""

    unavailable: ErrorCode | None
    start_batch: StartBatch
    receive: ReceiveItem


def _never_called(*_args: object) -> Any:
    raise RuntimeError("上傳沒有組進路由")


def upload_routes_unavailable() -> UploadRoutes:
    """上傳做不到時的路由（`openapi.json`、沒組上傳的測試、api 沒有物件儲存的設定）。"""
    return UploadRoutes(
        unavailable=ErrorCode.UPLOAD_NOT_CONFIGURED,
        start_batch=_never_called,
        receive=_never_called,
    )


def build_upload_routes(database: Database, setup: UploadReceiveSetup | None) -> UploadRoutes:
    """用資料庫與收檔的設定組好上傳路由；`setup` 是 None 時一律回 `upload_not_configured`。"""
    if setup is None:
        return upload_routes_unavailable()
    ready = setup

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

    return UploadRoutes(unavailable=None, start_batch=start_batch, receive=receive)


class UploadBatchBody(BaseModel):
    """建一批的請求內容。擁有者一律是登入的成員自己（不能在這裡指定）。"""

    model_config = ConfigDict(frozen=True, extra="forbid")

    declared: bool
    share_out_of_scope: bool
    file_count: int = Field(ge=1, le=1_000_000)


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


def _not_found() -> ApiProblemError:
    # 不存在、別人的、壞 ID 都是這一個：狀態碼、本文、標頭相同。
    return ApiProblemError(ErrorCode.NOT_FOUND, headers=NO_STORE)


def _problem(code: ErrorCode) -> ApiProblemError:
    return ApiProblemError(code, headers=NO_STORE)


def _content_length(request: Request) -> int | None:
    """宣告的大小；沒有是 None。寫錯（不是非負整數、重複出現）丟 `request_invalid`。"""
    values = request.headers.getlist("content-length")
    if not values:
        return None
    if len(values) != 1 or not values[0].isascii() or not values[0].isdigit():
        raise _problem(ErrorCode.REQUEST_INVALID)
    return int(values[0])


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
        "檔名不收（`request_invalid`）、開頭不是 `%PDF-`（`upload_not_pdf`）或這一批已經滿了"
        "（`upload_too_many_files`）"
    ),
    503: _problem_response("api 沒有組上傳（`upload_not_configured`）"),
}
# PUT 的本文是 PDF 的原始內容（FastAPI 看不到它，因為處理函式自己讀 `request.stream()`）。
_ITEM_REQUEST_BODY: Final[dict[str, Any]] = {
    "requestBody": {
        "required": True,
        "content": {PDF_MEDIA_TYPE: {"schema": {"type": "string", "format": "binary"}}},
    }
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
        "/uploads/{batch_id}/items", responses=_ITEM_RESPONSES, openapi_extra=_ITEM_REQUEST_BODY
    )
    async def upload_item(
        batch_id: str,
        request: Request,
        member: Annotated[AuthenticatedMember, Depends(acting_member)],
        response: Response,
        x_radar_filename: Annotated[
            str | None, Header(max_length=MAX_FILENAME_HEADER_LENGTH)
        ] = None,
    ) -> UploadItemResponse:
        """收一份 PDF（本文是 PDF 的原始內容，原始檔名放 `X-Radar-Filename`，百分比編碼的 UTF-8）
        進自己的批次，回 200 與收下的項目。批次不存在、是別人的 404；檔名沒有或不收 422
        `request_invalid`；超過單檔上限 413 `upload_too_large`；開頭不是 `%PDF-` 422
        `upload_not_pdf`；這一批已經滿了 422 `upload_too_many_files`；勾了聲明、超過配額加寬限
        409 `upload_quota_exceeded`；沒登入 401；`Origin` 缺少或不是本站 403 `origin_rejected`；
        `X-Radar-Expected-Member` 和登入的成員不同 409 `member_changed`、格式不對 400
        `expected_member_invalid`；api 沒有組上傳 503。"""
        if routes.unavailable is not None:
            raise _problem(routes.unavailable)
        try:
            batch = uuid.UUID(batch_id)
        except ValueError:
            raise _not_found() from None
        if x_radar_filename is None:
            raise _problem(ErrorCode.REQUEST_INVALID)
        declared_length = _content_length(request)
        chunks: AsyncIterator[bytes] = request.stream().__aiter__()

        async def next_chunk() -> bytes:
            try:
                return await anext(chunks)
            except StopAsyncIteration:
                return b""

        def pull() -> bytes:
            return anyio.from_thread.run(next_chunk)

        viewer = member.viewer
        filename = x_radar_filename
        try:
            item = await anyio.to_thread.run_sync(
                lambda: routes.receive(viewer, batch, filename, declared_length, pull)
            )
        except UploadBatchNotFoundError:
            raise _not_found() from None
        except InvalidUploadFilenameError:
            raise _problem(ErrorCode.REQUEST_INVALID) from None
        except UploadRejectedError as exc:
            raise _problem(exc.code) from None
        except ClientDisconnect:
            # 瀏覽器已經離開：寫入已作廢、暫存檔已刪，回什麼都沒人收。
            raise _problem(ErrorCode.REQUEST_REJECTED) from None
        response.headers.update(NO_STORE)
        return UploadItemResponse(
            id=item.id, batch_id=item.batch_id, status=item.status, size_bytes=item.size_bytes
        )

    app.include_router(router)
