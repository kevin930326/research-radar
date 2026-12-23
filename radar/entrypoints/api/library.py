"""api 的個人文獻庫路由：列出、加入、移出、復原（Story 3.16、ADR-0002、ADR-0047、ADR-0048）。

- 四個端點都要登入（沒登入 401 `not_authenticated`），回應都帶 `Cache-Control: no-store`；會改資料的
  三個（PUT、DELETE、POST）由 router 的相依項檢查 `Origin`（`check_origin`）。
- 四個端點共用一個相依項（`acting_member`，即 `auth.member_as_expected`）認 session 的成員，並比對
  請求標頭 `X-Radar-Expected-Member`（這個分頁以為的成員，ADR-0055）：有帶、和 session 的成員不同
  → 409 `member_changed`；值不是成員 ID（或重複出現）→ 400 `expected_member_invalid`；兩種都在呼叫
  services 之前擋下，什麼都不讀不寫。沒帶標頭照常（權限只看 session；這個標頭防的是自己人的舊
  分頁，不是惡意請求）。論文頁與找論文清單用同一個比對。
- `GET /api/v1/library`：自己的文獻庫的一頁（`items`、`next_cursor`、`total`）；別人讀到的是自己的
  （沒有就是空清單）。`cursor` 不是上一頁給的寫法 → 422 `request_invalid`。篩選（Story 6.11、
  ADR-0013「2026-12-19 補：畫面要讀的端點」）：`added_via`（一次一種）、`has_my_pdf`、
  `out_of_scope`，可以同時用，`total` 是篩選之後的；都不帶時和沒有篩選一模一樣。每一筆另帶
  `has_my_pdf`（自己還沒刪的 PDF）、`is_manual_entry`（手填書目）與 `venue_name`（出處的顯示名稱，
  ADR-0083），都有預設值；PUT、DELETE、POST 回的那一筆也一樣。
- `PUT /api/v1/library/{paper_id}`：加入（`added_via = manual`）；已經在就回原本那一筆。
- `DELETE /api/v1/library/{paper_id}`：移出，回移出前的那一筆，但 `paper.in_my_library` 是假
  （ADR-0053 更新 2026-11-21；200，不是 204：換人測試的對照要有本文）。自己對這篇有還沒刪的 PDF
  → 409 `library_item_has_pdf`；這篇是手填書目 → 409 `library_item_manual_entry`（Story 6.7；
  兩種都是先檢查前一種，什麼都不改，前端靠代碼顯示原因）。
- `DELETE /api/v1/manual-entries/{paper_id}`（Story 6.7、AD-26）：刪掉自己的手填書目（同時移出文獻
  庫），回 200 與 `{paper_id}`；還有自己的 PDF → 409 `manual_entry_has_pdf`。不是自己的、不是手填
  書目、已經刪過 → 同一個 404（別人看不出它存在過）。非預期的例外換成只帶錯誤類別的
  `ManualEntryDeleteError`（500，日誌不帶標題、DOI）。
- `POST /api/v1/library/{paper_id}/restore`：復原最近一次移出的那一筆；已經在文獻庫就回現在那一筆、
  不動封存。
- 看不到、不存在、被排除、別人的、路徑參數不是 UUID：一律丟同一個
  `ApiProblemError(not_found, headers=NO_STORE)`（ADR-0002，和論文頁同一個寫法）；路徑參數宣告成
  字串、自己轉 UUID。
- 這裡只做形狀轉換（論文列用 `domain/contracts.PaperRow`），不判斷看不看得到。
- 處理函式的名稱就是 operationId（`list_library`、`add_library_item`、`remove_library_item`、
  `restore_library_item`、`delete_manual_entry`，全站唯一）。一定要在 `mount_web` 之前裝。
"""

import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from functools import partial
from typing import Annotated, Any, Final

from fastapi import APIRouter, Depends, FastAPI, Request, Response
from pydantic import BaseModel, ConfigDict, Field, StrictBool

from radar.domain.auth import AuthenticatedMember
from radar.domain.contracts import PaperRow, UtcDateTime
from radar.domain.domain_config import JournalsConfig
from radar.domain.errors import ErrorCode
from radar.domain.library import (
    AddedVia,
    LibraryCursor,
    LibraryEntry,
    LibraryFilter,
    LibraryPage,
    decode_library_cursor,
)
from radar.domain.paper_page import journal_key_for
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
from radar.services import library as library_service
from radar.services.library import (
    LibraryItemHasPdfError,
    LibraryItemIsManualEntryError,
    ManualEntryHasPdfError,
)

type LibraryChange = Callable[[MemberViewer, uuid.UUID], LibraryEntry | None]
type DeleteManualEntry = Callable[[MemberViewer, uuid.UUID], uuid.UUID | None]


@dataclass(frozen=True)
class LibraryRoutes:
    """文獻庫路由要用的函式（`build_library_routes` 組；測試換成假的函式）。

    `add`／`remove`／`restore`：成員對 `paper_id` 做這件事，回那一筆；看不到、不在、沒有封存回
    None。
    `journal_key`：ISSN-L → 設定檔的期刊代號（不是追蹤的期刊回 None）。
    `delete_manual_entry`（Story 6.7）：刪掉自己的手填書目，回論文 ID；不是自己的、不是手填書目、
    已經刪過回 None。有預設值（既有的呼叫端不用改），預設的那個一呼叫就丟錯。
    `list_filtered`（Story 6.11）：有篩選時的清單（沒有篩選時照舊呼叫 `list_page`）；預設值同上。
    """

    list_page: Callable[[MemberViewer, LibraryCursor | None], LibraryPage]
    add: LibraryChange
    remove: LibraryChange
    restore: LibraryChange
    journal_key: Callable[[str | None], str | None]
    delete_manual_entry: DeleteManualEntry = field(default=lambda *_args: _never_called())
    list_filtered: Callable[[MemberViewer, LibraryCursor | None, LibraryFilter], LibraryPage] = (
        field(default=lambda *_args: _never_called())
    )


def _never_called(*_args: object) -> Any:
    raise RuntimeError("刪除手填書目沒有組進路由")


def build_library_routes(database: Database, journals: JournalsConfig) -> LibraryRoutes:
    """用資料庫與追蹤的期刊（ISSN-L → 期刊代號）組好文獻庫路由。"""

    def list_page(viewer: MemberViewer, after: LibraryCursor | None) -> LibraryPage:
        return library_service.list_library(viewer, database, after=after)

    def list_filtered(
        viewer: MemberViewer, after: LibraryCursor | None, filters: LibraryFilter
    ) -> LibraryPage:
        return library_service.list_library(viewer, database, after=after, filters=filters)

    def add(actor: MemberViewer, paper_id: uuid.UUID) -> LibraryEntry | None:
        return library_service.add_library_item(actor, database, paper_id)

    def remove(actor: MemberViewer, paper_id: uuid.UUID) -> LibraryEntry | None:
        return library_service.remove_library_item(actor, database, paper_id)

    def restore(actor: MemberViewer, paper_id: uuid.UUID) -> LibraryEntry | None:
        return library_service.restore_library_item(actor, database, paper_id)

    def delete_manual_entry(actor: MemberViewer, paper_id: uuid.UUID) -> uuid.UUID | None:
        return library_service.delete_manual_entry(actor, database, paper_id)

    return LibraryRoutes(
        list_page=list_page,
        add=add,
        remove=remove,
        restore=restore,
        journal_key=partial(journal_key_for, journals),
        delete_manual_entry=delete_manual_entry,
        list_filtered=list_filtered,
    )


class LibraryItemResponse(BaseModel):
    """文獻庫的一筆：論文列、怎麼加入的、加入的時間（UTC）；`has_my_pdf`：自己對這篇有沒有還沒刪的
    PDF（不看加入方式）；`is_manual_entry`：這篇是不是手填書目（Story 6.11，有預設值）；
    `venue_name`：出處的顯示名稱——手填書目是自己填的期刊或出處，追蹤範圍外的論文是期刊名稱；追蹤的
    期刊（`paper.journal` 有代號）與沒有名稱的是 null（ADR-0083，有預設值）。名稱是外部或使用者
    輸入的文字，前端當純文字顯示。"""

    model_config = ConfigDict(frozen=True, extra="forbid")

    paper: PaperRow
    added_via: AddedVia
    added_at: UtcDateTime
    has_my_pdf: StrictBool = False
    is_manual_entry: StrictBool = False
    venue_name: str | None = None


class LibraryPageResponse(BaseModel):
    """文獻庫的一頁（照加入時間新到舊）：這一頁的筆、下一頁的位置（沒有下一頁是 null）、總篇數。"""

    model_config = ConfigDict(frozen=True, extra="forbid")

    items: tuple[LibraryItemResponse, ...]
    next_cursor: str | None
    total: int = Field(ge=0)


class ManualEntryDeletedResponse(BaseModel):
    """刪掉的手填書目：論文 ID。"""

    model_config = ConfigDict(frozen=True, extra="forbid")

    paper_id: uuid.UUID


def _problem_response(description: str) -> dict[str, Any]:
    schema = {"$ref": f"#/components/schemas/{ProblemDetails.__name__}"}
    return {"description": description, "content": {PROBLEM_MEDIA_TYPE: {"schema": schema}}}


_REMOVE_RESPONSES: Final[dict[int | str, dict[str, Any]]] = {
    409: _problem_response(
        "自己對這篇有還沒刪的 PDF（`library_item_has_pdf`）或這篇是手填書目"
        "（`library_item_manual_entry`），什麼都不改"
    ),
}
_DELETE_MANUAL_RESPONSES: Final[dict[int | str, dict[str, Any]]] = {
    404: _problem_response("不是自己的手填書目、不存在或已經刪過（`not_found`）"),
    409: _problem_response("還有自己的 PDF，要先刪 PDF（`manual_entry_has_pdf`）"),
}


def library_item_response(
    entry: LibraryEntry, journal_key: Callable[[str | None], str | None]
) -> LibraryItemResponse:
    """services 的一筆 → 回應的形狀（只轉換）。論文列有期刊代號（追蹤的期刊）時不回出處的名稱：畫面
    照舊用代號的顯示名稱。"""
    journal = journal_key(entry.paper.journal_issn_l)
    return LibraryItemResponse(
        paper=PaperRow.from_facts(entry.paper, journal),
        added_via=entry.item.added_via,
        added_at=entry.item.added_at,
        has_my_pdf=entry.has_my_pdf,
        is_manual_entry=entry.is_manual_entry,
        venue_name=entry.venue_name if journal is None else None,
    )


def _not_found() -> ApiProblemError:
    # 看不到、不存在、不在、壞 ID 都是這一個：狀態碼、本文、標頭相同。
    return ApiProblemError(ErrorCode.NOT_FOUND, headers=NO_STORE)


def _refused(code: ErrorCode) -> ApiProblemError:
    return ApiProblemError(code, headers=NO_STORE)


class ManualEntryDeleteError(Exception):
    """刪除手填書目遇到非預期的例外。訊息只有原本的錯誤類別、不串原例外（資料庫例外的 DETAIL 或
    綁定參數可能帶手填的標題、DOI；同 `api/uploads.UploadDecisionError`）。api 回 500
    `internal_error`。"""

    def __init__(self, error_type: str) -> None:
        self.error_type = error_type
        super().__init__(f"刪除手填書目失敗（{error_type}）")


def _delete_manual_entry(call: Callable[[], uuid.UUID | None]) -> uuid.UUID | None:
    """刪除手填書目：還有自己的 PDF → 409；其他例外換成只帶錯誤類別的 `ManualEntryDeleteError`（在
    `except` 之外丟，不帶原例外）。"""
    has_pdf = False
    error_type: str | None = None
    try:
        return call()
    except ManualEntryHasPdfError:
        has_pdf = True
    except Exception as exc:
        error_type = type(exc).__name__
    if has_pdf:
        raise _refused(ErrorCode.MANUAL_ENTRY_HAS_PDF)
    raise ManualEntryDeleteError(error_type or "unknown")


def _paper_id(value: str) -> uuid.UUID:
    try:
        return uuid.UUID(value)
    except ValueError:
        raise _not_found() from None


def install_library_routes(app: FastAPI, routes: LibraryRoutes, auth_routes: AuthRoutes) -> None:
    """把文獻庫路由裝到 `app` 上（登入與 `Origin` 檢查用 `auth_routes`）。一定要在 `mount_web`
    之前呼叫。

    Raises:
        RuntimeError: 頁面殼已經掛上（之後才加的路由會被它蓋掉）。
    """
    if web_mounted(app):
        raise RuntimeError("頁面殼已經掛上：API 路由要在 mount_web 之前註冊")

    router = APIRouter(prefix=API_V1_PREFIX, dependencies=[Depends(origin_dependency(auth_routes))])

    def acting_member(request: Request) -> AuthenticatedMember:
        # 三個寫入與清單共用（和論文頁、找論文清單同一個比對，`auth.member_as_expected`）：先認
        # session（沒登入 401），再比對預期成員（409／400）；都在呼叫 services 之前。
        return member_as_expected(request, auth_routes)

    def change(
        member: AuthenticatedMember, response: Response, paper_id: str, run: LibraryChange
    ) -> LibraryItemResponse:
        entry = run(member.viewer, _paper_id(paper_id))
        if entry is None:
            raise _not_found()
        response.headers.update(NO_STORE)
        return library_item_response(entry, routes.journal_key)

    @router.get("/library")
    def list_library(
        member: Annotated[AuthenticatedMember, Depends(acting_member)],
        response: Response,
        cursor: str | None = None,
        added_via: AddedVia | None = None,
        has_my_pdf: bool = False,
        out_of_scope: bool = False,
    ) -> LibraryPageResponse:
        """自己的文獻庫的一頁（一頁的篇數見 `client-config`）；`cursor` 是上一頁的 `next_cursor`，
        格式不對 422，沒登入 401；`X-Radar-Expected-Member` 和登入的成員不同 409 `member_changed`、
        格式不對 400 `expected_member_invalid`。篩選可以同時用（「且」，`total` 是篩選之後的）：
        `added_via` 只列這種加入方式（`upload` 我上傳的、`shared_list` 別人分享的、`manual` 我自己
        加入的）；`has_my_pdf` 為真只列自己有還沒刪的 PDF 的（不看加入方式）；`out_of_scope` 為真
        只列追蹤範圍外的。翻下一頁要帶同一組篩選；值不收 422 `request_invalid`。"""
        after = None
        if cursor is not None:
            try:
                after = decode_library_cursor(cursor)
            except ValueError:
                raise ApiProblemError(ErrorCode.REQUEST_INVALID, headers=NO_STORE) from None
        filters = LibraryFilter(
            added_via=added_via, has_my_pdf=has_my_pdf, out_of_scope=out_of_scope
        )
        if filters == LibraryFilter():
            page = routes.list_page(member.viewer, after)
        else:
            page = routes.list_filtered(member.viewer, after, filters)
        response.headers.update(NO_STORE)
        return LibraryPageResponse(
            items=tuple(library_item_response(entry, routes.journal_key) for entry in page.entries),
            next_cursor=page.next_cursor,
            total=page.total,
        )

    @router.put("/library/{paper_id}")
    def add_library_item(
        paper_id: str,
        member: Annotated[AuthenticatedMember, Depends(acting_member)],
        response: Response,
    ) -> LibraryItemResponse:
        """把一篇看得到的論文加進自己的文獻庫；已經在就回原本那一筆。看不到、不存在、ID 不是 UUID
        都回同一個 404，沒登入 401；`Origin` 缺少或不是本站 403 `origin_rejected`；
        `X-Radar-Expected-Member` 和登入的成員不同 409 `member_changed`、格式不對 400
        `expected_member_invalid`。"""
        return change(member, response, paper_id, routes.add)

    @router.delete("/library/{paper_id}", responses=_REMOVE_RESPONSES)
    def remove_library_item(
        paper_id: str,
        member: Annotated[AuthenticatedMember, Depends(acting_member)],
        response: Response,
    ) -> LibraryItemResponse:
        """把一篇移出自己的文獻庫，回移出前的那一筆（`paper.in_my_library` 是假）；不在自己的文獻庫
        回 404，沒登入 401；自己對這篇有還沒刪的 PDF 409 `library_item_has_pdf`、這篇是手填書目
        409 `library_item_manual_entry`（都不改）；`Origin` 缺少或不是本站 403 `origin_rejected`；
        `X-Radar-Expected-Member` 和登入的成員不同 409 `member_changed`、格式不對 400
        `expected_member_invalid`。"""
        try:
            return change(member, response, paper_id, routes.remove)
        except LibraryItemHasPdfError:
            raise _refused(ErrorCode.LIBRARY_ITEM_HAS_PDF) from None
        except LibraryItemIsManualEntryError:
            raise _refused(ErrorCode.LIBRARY_ITEM_MANUAL_ENTRY) from None

    @router.post("/library/{paper_id}/restore")
    def restore_library_item(
        paper_id: str,
        member: Annotated[AuthenticatedMember, Depends(acting_member)],
        response: Response,
    ) -> LibraryItemResponse:
        """復原最近一次移出的那一篇（原本的加入方式與時間）；已經在文獻庫就回現在那一筆，不動任何
        封存。自己沒有移出過回 404，沒登入 401；`Origin` 缺少或不是本站 403 `origin_rejected`；
        `X-Radar-Expected-Member` 和登入的成員不同 409 `member_changed`、格式不對 400
        `expected_member_invalid`。"""
        return change(member, response, paper_id, routes.restore)

    @router.delete("/manual-entries/{paper_id}", responses=_DELETE_MANUAL_RESPONSES)
    def delete_manual_entry(
        paper_id: str,
        member: Annotated[AuthenticatedMember, Depends(acting_member)],
        response: Response,
    ) -> ManualEntryDeletedResponse:
        """刪掉自己的手填書目（同時移出文獻庫），回論文 ID。還有自己的 PDF 409
        `manual_entry_has_pdf`（什麼都不改）；不是自己的、不是手填書目、已經刪過、ID 不是 UUID 都回
        同一個 404；沒登入 401；`Origin` 缺少或不是本站 403 `origin_rejected`；
        `X-Radar-Expected-Member` 和登入的成員不同 409 `member_changed`、格式不對 400
        `expected_member_invalid`。"""
        target = _paper_id(paper_id)
        deleted = _delete_manual_entry(lambda: routes.delete_manual_entry(member.viewer, target))
        if deleted is None:
            raise _not_found()
        response.headers.update(NO_STORE)
        return ManualEntryDeletedResponse(paper_id=deleted)

    app.include_router(router)
