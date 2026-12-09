"""api 的問答紀錄與成員狀態路由（Story 5.3、FR-31、FR-35、AD-13、AD-26、ADR-0076）。

- `GET /api/v1/qa/history`（`list_qa_history`）：自己的問答紀錄的一頁（一次 20 筆，照時間新到舊）：
  `items`（ID、問題、路由、時間）、`next_cursor`、`total`；別人讀到的是自己的（沒有就是空清單）。
  `cursor` 不是上一頁給的寫法 → 422 `request_invalid`。
- `GET /api/v1/qa/history/{entry_id}`（`get_qa_history_entry`）：一筆的完整內容（問題、範圍、當時的
  `QaAnswer`、「可能相關、但沒有摘要」清單、時間）。
- `DELETE /api/v1/qa/history/{entry_id}`（`delete_qa_history_entry`）：刪一筆（直接刪），回
  `{"deleted_count": 1}`（200，不是 204：換人測試的對照要有本文）。
- `DELETE /api/v1/qa/history`（`delete_all_qa_history`）：刪自己的全部紀錄（包含還沒列到畫面上的），
  回刪了幾筆。
- `GET /api/v1/me/status`（`get_member_status`）：今天還能問幾題、每天的上限、問答是否熔斷（架構
  文件「背景進度」；上傳的欄位是 Story 6.4 之後加）。
- 都要登入（401）、比對 `X-Radar-Expected-Member`（409／400，和文獻庫同一個 `member_as_expected`）、
  回應帶 `Cache-Control: no-store`；兩個刪除由 router 的相依項檢查 `Origin`（403）。
- 不存在、別人的、路徑參數不是 UUID：一律同一個 404 `not_found`（ADR-0002）。
- 問答紀錄沒有組進來（`openapi.json`、沒組問答的測試）：五個端點照樣在（端點清單不因組裝而不同），
  一律回 503 `qa_not_configured`。正式組裝就算沒有 Anthropic 金鑰也會用資料庫組好它們。
- 這裡只做形狀轉換，不判斷看不看得到（`services/qa_history`）。一定要在 `mount_web` 之前裝。
"""

import uuid
from collections.abc import Callable
from dataclasses import dataclass
from functools import partial
from typing import Annotated

from fastapi import APIRouter, Depends, FastAPI, Request, Response

from radar.domain.auth import AuthenticatedMember
from radar.domain.contracts import MemberStatus, QaHistoryDeleted, QaHistoryEntry, QaHistoryPage
from radar.domain.errors import ErrorCode
from radar.domain.viewer import MemberViewer
from radar.entrypoints.api.auth import (
    API_V1_PREFIX,
    NO_STORE,
    AuthRoutes,
    member_as_expected,
    origin_dependency,
)
from radar.entrypoints.api.problems import ApiProblemError
from radar.entrypoints.bootstrap import Database
from radar.services import qa_history as history_service
from radar.services.qa_history import QaHistorySetup


@dataclass(frozen=True)
class QaHistoryRoutes:
    """問答紀錄與成員狀態路由要用的函式（`build_qa_history_routes` 組；測試換成假的函式）。

    `list_page`：`cursor` 格式不對丟 `ApiProblemError`（422 `request_invalid`）。
    `get_entry`／`delete_entry`：不存在或是別人的回 None。
    """

    list_page: Callable[[MemberViewer, str | None], QaHistoryPage]
    get_entry: Callable[[MemberViewer, uuid.UUID], QaHistoryEntry | None]
    delete_entry: Callable[[MemberViewer, uuid.UUID], QaHistoryDeleted | None]
    delete_all: Callable[[MemberViewer], QaHistoryDeleted]
    status: Callable[[MemberViewer], MemberStatus]


def build_qa_history_routes(database: Database, setup: QaHistorySetup) -> QaHistoryRoutes:
    """用資料庫與題數的設定組好問答紀錄與成員狀態路由。"""

    def list_page(viewer: MemberViewer, cursor: str | None) -> QaHistoryPage:
        """`cursor` 格式不對 → 422 `request_invalid`。只有解碼位置字串這一步轉 422：讀回的內容驗不過
        是另一回事（services 記一筆只有錯誤類別的警告後丟 `QaHistoryUnreadableError`）→ 這裡轉成
        固定的 500 `internal_error`（帶 `no-store`），不交給全站的未處理錯誤（那裡會記 traceback，
        審查 A5、R-H2）。"""
        try:
            after = None if cursor is None else history_service.decode_qa_history_cursor(cursor)
        except ValueError:
            raise ApiProblemError(ErrorCode.REQUEST_INVALID, headers=NO_STORE) from None
        try:
            return history_service.list_qa_history(viewer, database, after=after)
        except history_service.QaHistoryUnreadableError:
            raise ApiProblemError(ErrorCode.INTERNAL_ERROR, headers=NO_STORE) from None

    return QaHistoryRoutes(
        list_page=list_page,
        get_entry=partial(_get_entry, database),
        delete_entry=partial(_delete_entry, database),
        delete_all=partial(_delete_all, database),
        status=partial(_status, database, setup),
    )


def _get_entry(
    database: Database, viewer: MemberViewer, entry_id: uuid.UUID
) -> QaHistoryEntry | None:
    return history_service.get_qa_history_entry(viewer, database, entry_id)


def _delete_entry(
    database: Database, actor: MemberViewer, entry_id: uuid.UUID
) -> QaHistoryDeleted | None:
    return history_service.delete_qa_history_entry(actor, database, entry_id)


def _delete_all(database: Database, actor: MemberViewer) -> QaHistoryDeleted:
    return history_service.delete_all_qa_history(actor, database)


def _status(database: Database, setup: QaHistorySetup, viewer: MemberViewer) -> MemberStatus:
    return history_service.get_member_status(viewer, database, setup)


def _not_found() -> ApiProblemError:
    # 不存在、別人的、壞 ID 都是這一個：狀態碼、本文、標頭相同。
    return ApiProblemError(ErrorCode.NOT_FOUND, headers=NO_STORE)


def _entry_id(value: str) -> uuid.UUID:
    try:
        return uuid.UUID(value)
    except ValueError:
        raise _not_found() from None


def install_qa_history_routes(
    app: FastAPI, routes: QaHistoryRoutes | None, auth_routes: AuthRoutes
) -> None:
    """把問答紀錄與成員狀態路由裝到 `app` 上（`routes` 是 None：五個端點都回 503
    `qa_not_configured`）。由 `install_qa_routes` 呼叫（一定在 `mount_web` 之前）。"""
    router = APIRouter(prefix=API_V1_PREFIX, dependencies=[Depends(origin_dependency(auth_routes))])

    def acting_member(request: Request) -> AuthenticatedMember:
        # 和文獻庫、問答同一個比對：先認 session（401），再比對預期成員（409／400）。
        return member_as_expected(request, auth_routes)

    def ready() -> QaHistoryRoutes:
        if routes is None:
            raise ApiProblemError(ErrorCode.QA_NOT_CONFIGURED, headers=NO_STORE)
        return routes

    @router.get("/qa/history")
    def list_qa_history(
        member: Annotated[AuthenticatedMember, Depends(acting_member)],
        response: Response,
        cursor: str | None = None,
    ) -> QaHistoryPage:
        """自己的問答紀錄的一頁（一次 20 筆，新到舊）：`items`、`next_cursor`、`total`；`cursor` 是
        上一頁的 `next_cursor`，格式不對 422，沒登入 401；`X-Radar-Expected-Member` 和登入的成員
        不同 409 `member_changed`、格式不對 400 `expected_member_invalid`；問答紀錄沒有組進來
        503。"""
        history = ready()
        page = history.list_page(member.viewer, cursor)
        response.headers.update(NO_STORE)
        return page

    @router.get("/qa/history/{entry_id}")
    def get_qa_history_entry(
        entry_id: str,
        member: Annotated[AuthenticatedMember, Depends(acting_member)],
        response: Response,
    ) -> QaHistoryEntry:
        """自己的一筆問答紀錄的完整內容（問題、範圍、當時的回答、沒有摘要的清單、時間）。不存在、
        別人的、ID 不是 UUID 都回同一個 404，沒登入 401；`X-Radar-Expected-Member` 和登入的成員
        不同 409、格式不對 400；問答紀錄沒有組進來 503。"""
        history = ready()
        entry = history.get_entry(member.viewer, _entry_id(entry_id))
        if entry is None:
            raise _not_found()
        response.headers.update(NO_STORE)
        return entry

    @router.delete("/qa/history/{entry_id}")
    def delete_qa_history_entry(
        entry_id: str,
        member: Annotated[AuthenticatedMember, Depends(acting_member)],
        response: Response,
    ) -> QaHistoryDeleted:
        """刪掉自己的一筆問答紀錄（直接刪，無法復原；今天用掉的題數不變），回刪了幾筆。不存在、
        別人的、ID 不是 UUID 都回同一個 404，沒登入 401；`Origin` 缺少或不是本站 403
        `origin_rejected`；`X-Radar-Expected-Member` 和登入的成員不同 409、格式不對 400；問答紀錄
        沒有組進來 503。"""
        history = ready()
        deleted = history.delete_entry(member.viewer, _entry_id(entry_id))
        if deleted is None:
            raise _not_found()
        response.headers.update(NO_STORE)
        return deleted

    @router.delete("/qa/history")
    def delete_all_qa_history(
        member: Annotated[AuthenticatedMember, Depends(acting_member)],
        response: Response,
    ) -> QaHistoryDeleted:
        """刪掉自己的全部問答紀錄（包含還沒列到畫面上的；直接刪，無法復原；今天用掉的題數不變），
        回刪了幾筆（沒有紀錄是 0）。沒登入 401；`Origin` 缺少或不是本站 403 `origin_rejected`；
        `X-Radar-Expected-Member` 和登入的成員不同 409、格式不對 400；問答紀錄沒有組進來 503。"""
        history = ready()
        deleted = history.delete_all(member.viewer)
        response.headers.update(NO_STORE)
        return deleted

    @router.get("/me/status")
    def get_member_status(
        member: Annotated[AuthenticatedMember, Depends(acting_member)],
        response: Response,
    ) -> MemberStatus:
        """我的狀態：今天還能問幾題（台北時間的日期）、每天的上限、問答是否熔斷（只檢索）。沒登入
        401；`X-Radar-Expected-Member` 和登入的成員不同 409、格式不對 400；問答紀錄沒有組進來
        503。"""
        history = ready()
        status = history.status(member.viewer)
        response.headers.update(NO_STORE)
        return status

    app.include_router(router)
