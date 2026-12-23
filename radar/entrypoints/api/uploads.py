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
- 成員的決定（Story 6.5a、ADR-0013「2026-12-18 補」）：都是 `POST`、登入／`Origin`／預期成員的檢查
  和上面一樣、回 200 與 `{id, status, prior_status}`（「不加入」回 `{items: [...]}`）。項目不存
  在、是別人的、ID 不是 UUID → 同一個 404；狀態不對（另一個分頁已經做了）→ 409
  `upload_item_status_changed`、什麼都不改。
  - `/upload-items/{item_id}/confirm-candidate`（`confirm_upload_candidate`）：「是這一篇」，本文
    `paper_id`；不是用上傳者身分重算出來的那一篇 → 409 `upload_candidate_changed`。
  - `/upload-items/{item_id}/reject-candidate`（`reject_upload_candidate`）：「不是」。
  - `/upload-items/{item_id}/manual-entry`（`save_upload_manual_entry`）：存手填書目；欄位不收 →
    422 `upload_manual_<欄位>_invalid`（`title`、`authors`、`year`、`venue`、`doi`；缺標題、型別
    不對也是），本文不回顯送來的值；超過本文的大小上限、多餘欄位是 422 `request_invalid`。
  - `/upload-items/decline`（`decline_upload_items`）：「不加入」，本文 `item_ids`（最多
    `MAX_DECLINE_ITEMS` 個）；別人的、不存在的、狀態不對的安靜略過，回傳只列這一次改掉的。關掉頁面
    時前端用 `fetch(..., {keepalive: true})` 送（瀏覽器自己帶 `Origin`、可以帶預期成員的標頭），所以
    檢查不用放寬。
  - `/upload-items/{item_id}/retry`（`retry_upload_item`）：「重試」；PDF 已經不在 → 409
    `upload_file_gone`、狀態不改。
  - 非預期的例外換成只帶錯誤類別的 `UploadDecisionError`（在 `except` 之外丟、不串原例外）：資料庫
    例外的 DETAIL 可能帶手填的標題或 DOI，api 記失敗時會印出例外與它串著的原例外。
- 換 PDF 與論文頁上傳（Story 6.5b）：
  - `POST /api/v1/uploads` 的本文可以多帶 `target_paper_id`（論文頁「換成我自己下載的版本」）：只有
    勾了聲明的批次能帶（沒勾 → 422 `request_invalid`）、只收一份（`file_count` 小於 1 照全站的
    本文驗證回 422 `request_invalid`；大於 1、收第二份 → 422 `upload_too_many_files`）；那一篇
    不存在、成員看不到、被排除 → 和不存在一樣的 404。
  - `/upload-items/{item_id}/confirm-replace`（`confirm_upload_replace`）：確認取代；超過配額 → 409
    `upload_quota_exceeded`（兩份都不動、狀態留著）；那一篇被排除了，或是上傳者已經刪掉的手填書目
    （Story 6.7；還在文獻庫的手填書目照常換）→ 409 `upload_paper_unavailable`。
  - `/upload-items/{item_id}/place-on-paper`（`place_upload_on_paper`）：「放在這一篇」，論文取自
    批次、本文不收論文 ID；那一篇被排除或看不到了 → 409 `upload_paper_unavailable`。
  - 兩個決定的共同規則同上一段；帶目標建批次遇到非預期的例外也換成只帶錯誤類別的
    `UploadDecisionError`（資料庫的 DETAIL 可能帶論文 ID）。
- 開啟與刪除自己的 PDF（Story 6.7、ADR-0013「開啟 PDF」「2026-12-19 補：開啟與刪除」）：
  - `GET /api/v1/pdf-files/{pdf_file_id}/content`（`open_pdf_file`）：瀏覽器直接開的網址，**不回
    JSON**。沒登入（session 無效或過期）→ 303 到 `/login?next=<這個網址>`（ID 不是 UUID 時只到
    `/login`）；不是擁有者、已刪除、不存在、ID 不是 UUID、紀錄還在但物件不見了 → 同一個 303 到
    `PDF_NOT_FOUND_PATH`（狀態碼、標頭、本文都一樣，不分原因）。擁有者 → 200，一邊從物件儲存讀
    一邊送（`PdfStreamResponse`，不管怎麼結束都關掉物件儲存的連線；關連線自己的錯只記類別，不蓋掉
    原本的錯、也不讓送完的回應變成失敗），標頭照 ADR-0013「開啟 PDF」第 4 點整組固定
    （`pdf_content_headers`；不送 `Accept-Ranges`）。物件儲存連不上 → 500（不是「找不到」）。
    GET 不檢查 `Origin` 也不比對預期成員（新分頁的導覽帶不了那個標頭）。檔名只進回應標頭，不寫日誌。
  - `DELETE /api/v1/pdf-files/{pdf_file_id}`（`delete_pdf_file`）：刪掉自己的 PDF，回 200 與
    `{id, paper_id, deleted_at}`；已經刪過的回同一個（重送一樣）。別人的、不存在、ID 不是 UUID →
    同一個 404。登入、`Origin`、預期成員的檢查和上面的決定一樣。
- 畫面要讀的（ADR-0013「2026-12-19 補：畫面要讀的端點」）：都是 `GET`、登入與預期成員的檢查和上面
  一樣、回應帶 `Cache-Control: no-store`。
  - `GET /api/v1/upload-items`（`list_upload_items`）：上傳頁要列的項目 `{items, total}`：還沒有
    結果的不管哪一批，加上最近 `list_recent_days` 天建立的批次的全部項目，以及最近
    `list_recent_days` 天內到期的取代確認（批次時間、批次內順序，舊到新）；最多
    `UPLOAD_LIST_LIMIT` 項，超過時還沒有結果的先挑、剩下的名額給新的，`total` 比項數大。
    `batch_id` 只列那一批（不存在、別人的、不是 UUID → 同一個 404）。論文三欄只帶這位成員
    現在看得到的，看不到是 null。每項另帶 PDF 讀出的標題（`pdf_title`；牽到的論文看不到了也是
    null）與是不是自己手填的書目（`is_manual_entry`）。
    原始檔名與 PDF 讀出的標題只回給擁有者、不寫日誌。
  - `GET /api/v1/me/storage`（`storage_usage`）：已用空間與上限（位元組）；已用的和配額檢查讀同一個
    查詢（`repo/uploads.count_upload_quota`）。
- 上傳路由沒組（`openapi.json`、沒組上傳的測試，或 api 沒有物件儲存的設定）：全部端點照樣在，
  一律回 503 `upload_not_configured`（端點清單不因為有沒有物件儲存而不同）。
- 這裡只做形狀轉換與錯誤代碼的對應，權限與檢查在 `services/uploads`。一定要在 `mount_web` 之前裝。
"""

import re
import uuid
from collections.abc import Callable, Coroutine, Generator, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Annotated, Any, Final, Self
from urllib.parse import quote

import anyio
import anyio.from_thread
import anyio.to_thread
import structlog
from fastapi import APIRouter, Depends, FastAPI, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.routing import APIRoute
from pydantic import BaseModel, ConfigDict, Field, StrictInt, StrictStr
from starlette.requests import ClientDisconnect
from starlette.responses import StreamingResponse
from starlette.types import Receive, Scope, Send

from radar.domain.auth import AuthenticatedMember
from radar.domain.contracts import UtcDateTime
from radar.domain.errors import ErrorCode
from radar.domain.paper_rows import PaperRowFacts
from radar.domain.uploads import (
    MAX_FILENAME_HEADER_LENGTH,
    MAX_MANUAL_AUTHOR_LENGTH,
    InvalidManualEntryError,
    InvalidUploadFilenameError,
    ManualEntry,
    ManualField,
    ManualReason,
    PdfFile,
    StorageUsage,
    UploadBatch,
    UploadItem,
    UploadList,
    UploadListEntry,
    UploadsConfig,
    UploadStatus,
    parse_manual_entry,
)
from radar.domain.viewer import MemberViewer
from radar.entrypoints.api.auth import (
    API_V1_PREFIX,
    NO_STORE,
    SESSION_COOKIE,
    AuthRoutes,
    member_as_expected,
    origin_dependency,
)
from radar.entrypoints.api.problems import PROBLEM_MEDIA_TYPE, ApiProblemError, ProblemDetails
from radar.entrypoints.api.web import web_mounted
from radar.entrypoints.bootstrap import Database
from radar.services import uploads as upload_service
from radar.services.uploads import (
    MAX_DECLINE_ITEMS,
    InvalidUploadBatchError,
    OpenedPdf,
    PdfFileNotFoundError,
    UploadBatchNotFoundError,
    UploadBatchStillProcessingError,
    UploadCandidateChangedError,
    UploadDecision,
    UploadFileGoneError,
    UploadItemNotFoundError,
    UploadItemStatusChangedError,
    UploadPaperUnavailableError,
    UploadQuotaExceededError,
    UploadReceiveSetup,
    UploadRejectedError,
    UploadTargetNotFoundError,
)

log = structlog.get_logger(__name__)

FILENAME_HEADER: Final = "X-Radar-Filename"
PDF_MEDIA_TYPE: Final = "application/pdf"
# `Content-Length` 最多幾位數（再長就是寫錯；也擋住超長數字讓 `int()` 丟例外）。
_MAX_LENGTH_DIGITS: Final = 20

# 建一批：（成員, declared, share_out_of_scope, 份數）→ 這一批。
type StartBatch = Callable[[MemberViewer, bool, bool, int], UploadBatch]
# 建一批帶目標論文的（論文頁上傳，Story 6.5b）：（成員, declared, share_out_of_scope, 份數, 目標）。
type StartTargetBatch = Callable[[MemberViewer, bool, bool, int, uuid.UUID], UploadBatch]
# 收一份：（成員, 批次 ID, 檔名標頭, 宣告的大小, 讀下一塊）→ 收下的項目。
type ReceiveItem = Callable[
    [MemberViewer, uuid.UUID, str, int | None, Callable[[], bytes]], UploadItem
]
# 記看過了：（成員, 批次 ID）→ 記好的這一批。
type MarkSeen = Callable[[MemberViewer, uuid.UUID], UploadBatch]
# 成員的決定（Story 6.5a）：（成員, 項目 ID[, 內容]）→ 決定之後的狀態。
type ConfirmCandidate = Callable[[MemberViewer, uuid.UUID, uuid.UUID], UploadDecision]
type DecideItem = Callable[[MemberViewer, uuid.UUID], UploadDecision]
type SaveManualEntry = Callable[[MemberViewer, uuid.UUID, ManualEntry], UploadDecision]
type DeclineItems = Callable[[MemberViewer, list[uuid.UUID]], list[UploadDecision]]
# 開啟與刪除自己的 PDF（Story 6.7）：（成員, `pdf_file` ID）→ 打開的 PDF（找不到是 None）／
# 刪掉之後的那一列。
type OpenPdf = Callable[[MemberViewer, uuid.UUID], OpenedPdf | None]
type DeletePdf = Callable[[MemberViewer, uuid.UUID], PdfFile]
# 畫面要讀的：（成員, 批次 ID 或 None）→ 上傳頁的清單；（成員）→ 已用空間。
type ListItems = Callable[[MemberViewer, uuid.UUID | None], UploadList]
type ReadStorage = Callable[[MemberViewer], StorageUsage]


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
    confirm_candidate: ConfirmCandidate = field(default=lambda *_args: _never_called())
    reject_candidate: DecideItem = field(default=lambda *_args: _never_called())
    save_manual_entry: SaveManualEntry = field(default=lambda *_args: _never_called())
    decline: DeclineItems = field(default=lambda *_args: _never_called())
    retry: DecideItem = field(default=lambda *_args: _never_called())
    # 換 PDF 與論文頁上傳（Story 6.5b）。
    start_target_batch: StartTargetBatch = field(default=lambda *_args: _never_called())
    confirm_replace: DecideItem = field(default=lambda *_args: _never_called())
    place_on_paper: DecideItem = field(default=lambda *_args: _never_called())
    # 開啟與刪除自己的 PDF（Story 6.7）。
    open_pdf: OpenPdf = field(default=lambda *_args: _never_called())
    delete_pdf: DeletePdf = field(default=lambda *_args: _never_called())
    # 畫面要讀的（ADR-0013「2026-12-19 補：畫面要讀的端點」）。`journal_key` 是 ISSN-L → 期刊代號
    # （預設一律 None：清單上的論文不帶期刊代號，`journal_issn_l` 照給）。
    list_items: ListItems = field(default=lambda *_args: _never_called())
    storage: ReadStorage = field(default=lambda *_args: _never_called())
    journal_key: Callable[[str | None], str | None] = field(default=lambda _issn_l: None)
    # 手填書目的年份上限用「今年」（測試換成固定的時鐘）。
    current_year: Callable[[], int] = field(default=lambda: _this_year())


def _never_called(*_args: object) -> Any:
    raise RuntimeError("上傳沒有組進路由")


def _this_year() -> int:
    return datetime.now(UTC).year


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


def build_upload_routes(
    database: Database,
    setup: UploadReceiveSetup | None,
    *,
    journal_key: Callable[[str | None], str | None] = lambda _issn_l: None,
) -> UploadRoutes:
    """用資料庫與收檔的設定組好上傳路由；`setup` 是 None 時一律回 `upload_not_configured`。
    `journal_key`（ISSN-L → 期刊代號）給上傳頁清單上的論文用。"""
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

    def confirm_candidate(
        viewer: MemberViewer, item_id: uuid.UUID, paper_id: uuid.UUID
    ) -> UploadDecision:
        return upload_service.confirm_upload_candidate(
            viewer, database, ready, item_id, paper_id=paper_id
        )

    def reject_candidate(viewer: MemberViewer, item_id: uuid.UUID) -> UploadDecision:
        return upload_service.reject_upload_candidate(viewer, database, ready, item_id)

    def save_manual_entry(
        viewer: MemberViewer, item_id: uuid.UUID, entry: ManualEntry
    ) -> UploadDecision:
        return upload_service.save_upload_manual_entry(viewer, database, ready, item_id, entry)

    def decline(viewer: MemberViewer, item_ids: list[uuid.UUID]) -> list[UploadDecision]:
        return upload_service.decline_upload_items(viewer, database, ready, item_ids)

    def retry(viewer: MemberViewer, item_id: uuid.UUID) -> UploadDecision:
        return upload_service.retry_upload_item(viewer, database, ready, item_id)

    def start_target_batch(
        viewer: MemberViewer,
        declared: bool,
        share_out_of_scope: bool,
        file_count: int,
        target_paper_id: uuid.UUID,
    ) -> UploadBatch:
        return upload_service.start_upload_batch(
            viewer,
            database,
            ready.config,
            declared=declared,
            share_out_of_scope=share_out_of_scope,
            file_count=file_count,
            target_paper_id=target_paper_id,
        )

    def confirm_replace(viewer: MemberViewer, item_id: uuid.UUID) -> UploadDecision:
        return upload_service.confirm_upload_replace(viewer, database, ready, item_id)

    def place_on_paper(viewer: MemberViewer, item_id: uuid.UUID) -> UploadDecision:
        return upload_service.place_upload_on_paper(viewer, database, ready, item_id)

    def open_pdf(viewer: MemberViewer, pdf_file_id: uuid.UUID) -> OpenedPdf | None:
        return upload_service.open_pdf_file(viewer, database, ready, pdf_file_id)

    def delete_pdf(viewer: MemberViewer, pdf_file_id: uuid.UUID) -> PdfFile:
        return upload_service.delete_pdf_file(viewer, database, ready, pdf_file_id)

    def list_items(viewer: MemberViewer, batch_id: uuid.UUID | None) -> UploadList:
        return upload_service.list_upload_items(viewer, database, ready, batch_id=batch_id)

    def storage(viewer: MemberViewer) -> StorageUsage:
        return upload_service.storage_usage(viewer, database, ready.config)

    return UploadRoutes(
        unavailable=None,
        start_batch=start_batch,
        receive=receive,
        limiter=limits.limiter,
        idle_seconds=limits.idle_seconds,
        total_seconds=limits.total_seconds,
        mark_seen=mark_seen,
        confirm_candidate=confirm_candidate,
        reject_candidate=reject_candidate,
        save_manual_entry=save_manual_entry,
        decline=decline,
        retry=retry,
        start_target_batch=start_target_batch,
        confirm_replace=confirm_replace,
        place_on_paper=place_on_paper,
        open_pdf=open_pdf,
        delete_pdf=delete_pdf,
        list_items=list_items,
        storage=storage,
        journal_key=journal_key,
    )


class UploadBatchBody(BaseModel):
    """建一批的請求內容。擁有者一律是登入的成員自己（不能在這裡指定）。"""

    model_config = ConfigDict(frozen=True, extra="forbid")

    declared: bool
    share_out_of_scope: bool
    # 上限不寫在這裡：超過 `max_files_per_batch` 的由 services 回 `upload_too_many_files`。
    file_count: int = Field(ge=1)
    # 論文頁上傳的目標論文（Story 6.5b）：只有勾了聲明、一份的批次能帶。
    target_paper_id: uuid.UUID | None = None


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


class UploadConfirmBody(BaseModel):
    """「是這一篇」送來的內容：畫面上顯示的那一篇候選的論文 ID。"""

    model_config = ConfigDict(frozen=True, extra="forbid")

    paper_id: uuid.UUID


class UploadManualEntryBody(BaseModel):
    """存手填書目送來的內容：標題（必填）、作者（字串的清單）、年份、出處、DOI（選填）。

    這裡只擋形狀（字串、整數、多餘欄位）與過大的請求；必填、長度、字元、年份範圍、DOI 格式由
    `domain/uploads.parse_manual_entry` 驗，不收的回那一欄的代碼。這裡擋下、定位得到某一欄的（缺
    標題、型別不對）也回那一欄的代碼（`_ManualEntryRoute`）；超過下面這幾個上限的是過大的請求，回
    `request_invalid`。
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    title: StrictStr = Field(max_length=5000)
    # 每位作者也有上限（審查 Q14）：不讓一格極長的字串先被正規化、逐字掃過才擋下。
    authors: list[Annotated[StrictStr, Field(max_length=MAX_MANUAL_AUTHOR_LENGTH * 10)]] = Field(
        default_factory=list, max_length=1000
    )
    year: StrictInt | None = None
    venue: StrictStr | None = Field(default=None, max_length=3000)
    doi: StrictStr | None = Field(default=None, max_length=3000)


class UploadDeclineBody(BaseModel):
    """「不加入」送來的內容：要不加入的項目 ID（最多 `MAX_DECLINE_ITEMS` 個）。"""

    model_config = ConfigDict(frozen=True, extra="forbid")

    item_ids: list[uuid.UUID] = Field(min_length=1, max_length=MAX_DECLINE_ITEMS)


class UploadItemDecisionResponse(BaseModel):
    """一個決定之後的項目：ID、現在的狀態、改之前的狀態。"""

    model_config = ConfigDict(frozen=True, extra="forbid")

    id: uuid.UUID
    status: UploadStatus
    prior_status: UploadStatus | None


class UploadDeclineResponse(BaseModel):
    """「不加入」這一次改掉的項目（別人的、不存在的、狀態不對的不列）。"""

    model_config = ConfigDict(frozen=True, extra="forbid")

    items: list[UploadItemDecisionResponse]


class PdfFileDeletedResponse(BaseModel):
    """刪掉的那一份 PDF：ID、哪一篇、刪除的時間（UTC）。"""

    model_config = ConfigDict(frozen=True, extra="forbid")

    id: uuid.UUID
    paper_id: uuid.UUID
    deleted_at: UtcDateTime


# --- 畫面要讀的回應（ADR-0013「2026-12-19 補：畫面要讀的端點」） --------------------------------


class UploadListPaperResponse(BaseModel):
    """上傳頁清單上的一篇論文（對到的、候選、批次的目標；只帶這位成員現在看得到的）：ID、標題、期刊
    代號（不是追蹤的期刊是 null，這時看 `journal_issn_l`）、出版年。"""

    model_config = ConfigDict(frozen=True, extra="forbid")

    id: uuid.UUID
    title: str
    journal: str | None
    journal_issn_l: str | None
    publication_year: int | None


class UploadPdfVersionResponse(BaseModel):
    """取代確認的一份 PDF：原始檔名、頁數（還沒讀是 null）、上傳的時間（UTC）、大小（位元組）。"""

    model_config = ConfigDict(frozen=True, extra="forbid")

    filename: str
    page_count: int | None
    uploaded_at: UtcDateTime
    size_bytes: int


class UploadReplaceResponse(BaseModel):
    """取代確認要的兩份：`current` 是原本的（這位成員對那一篇還沒刪的 PDF；等確認的期間被刪掉了是
    null）、`incoming` 是新的（這個項目）。"""

    model_config = ConfigDict(frozen=True, extra="forbid")

    current: UploadPdfVersionResponse | None
    incoming: UploadPdfVersionResponse


class UploadListItemResponse(BaseModel):
    """上傳頁清單的一項。`status` 與 `prior_status` 一起決定那一列的字（前端的一個函式，ADR-0013
    「畫面怎麼分得出」）；`manual_reason` 是要手動處理的原因代碼。`paper`（對到的）、`candidate`
    （`needs_confirm` 現在最像的那一篇）、`target_paper`（論文頁上傳的目標）看不到或沒有時是 null；
    `replace` 只有 `replace_confirm` 才有。`filename` 是原始檔名（只有擁有者讀得到）。

    `pdf_title` 是從 PDF 讀出的標題（和 `filename` 一樣只有擁有者讀得到；當使用者輸入驗過，前端當
    純文字顯示）：沒讀出來，或 `paper`、`candidate`、`target_paper` 該有的那一篇看不到了，是 null。
    `is_manual_entry`：`paper` 是不是自己手填的書目。

    `has_my_pdf`：自己在這一篇現在還有沒有 PDF；只有到期的取代確認（`expired`、上一個狀態
    `replace_confirm`）才有真／假，其他是 null。這三個都有預設值。"""

    model_config = ConfigDict(frozen=True, extra="forbid")

    id: uuid.UUID
    batch_id: uuid.UUID
    filename: str
    status: UploadStatus
    prior_status: UploadStatus | None
    manual_reason: ManualReason | None
    declared: bool
    size_bytes: int
    page_count: int | None
    created_at: UtcDateTime
    paper: UploadListPaperResponse | None
    candidate: UploadListPaperResponse | None
    target_paper: UploadListPaperResponse | None
    replace: UploadReplaceResponse | None
    pdf_title: str | None = None
    is_manual_entry: bool = False
    has_my_pdf: bool | None = None


class UploadItemListResponse(BaseModel):
    """上傳頁的清單：最多 `UPLOAD_LIST_LIMIT` 項（批次時間、批次內順序，舊到新；超過時還沒有
    結果的一律先挑、剩下的名額給新的），`total` 是全部的數目（比 `items` 多表示有項目沒列出來）。"""

    model_config = ConfigDict(frozen=True, extra="forbid")

    items: tuple[UploadListItemResponse, ...]
    total: int = Field(ge=0)


class StorageUsageResponse(BaseModel):
    """已用空間與上限（位元組）：已用的是算進配額的那一群（還沒刪的 PDF 與停在要手動處理、內容不符
    等確認、失敗的項目；等確認取代、還在處理的不算），和配額檢查同一個查詢。"""

    model_config = ConfigDict(frozen=True, extra="forbid")

    used_bytes: int = Field(ge=0)
    limit_bytes: int = Field(ge=1)


def _listed_paper(
    facts: PaperRowFacts | None, journal_key: Callable[[str | None], str | None]
) -> UploadListPaperResponse | None:
    if facts is None:
        return None
    return UploadListPaperResponse(
        id=facts.paper_id,
        title=facts.title,
        journal=journal_key(facts.journal_issn_l),
        journal_issn_l=facts.journal_issn_l,
        publication_year=facts.publication_year,
    )


def upload_list_item_response(
    entry: UploadListEntry, journal_key: Callable[[str | None], str | None]
) -> UploadListItemResponse:
    """services 的一項 → 回應的形狀（只轉換）。"""
    item = entry.item
    replace = None
    if item.status is UploadStatus.REPLACE_CONFIRM:
        current = entry.current_pdf
        replace = UploadReplaceResponse(
            current=None
            if current is None
            else UploadPdfVersionResponse(
                filename=current.original_filename,
                page_count=current.page_count,
                uploaded_at=current.uploaded_at,
                size_bytes=current.size_bytes,
            ),
            incoming=UploadPdfVersionResponse(
                filename=item.original_filename,
                page_count=item.page_count,
                uploaded_at=item.created_at,
                size_bytes=item.size_bytes,
            ),
        )
    return UploadListItemResponse(
        id=item.id,
        batch_id=item.batch_id,
        filename=item.original_filename,
        status=item.status,
        prior_status=item.prior_status,
        manual_reason=item.manual_reason,
        declared=entry.declared,
        size_bytes=item.size_bytes,
        page_count=item.page_count,
        created_at=item.created_at,
        paper=_listed_paper(entry.paper, journal_key),
        candidate=_listed_paper(entry.candidate, journal_key),
        target_paper=_listed_paper(entry.target_paper, journal_key),
        replace=replace,
        pdf_title=entry.pdf_title,
        is_manual_entry=entry.is_manual_entry,
        has_my_pdf=entry.has_my_pdf,
    )


# --- 開啟 PDF 的回應（ADR-0013「開啟 PDF」第 4、6 點） -----------------------------------------

# 打不開（不是擁有者、已刪除、不存在、物件不見了）時轉去的前端頁面（PR 7 做這一頁，只在成員版）。
PDF_NOT_FOUND_PATH: Final = "/pdf-not-found"
# 沒登入時轉去的登入頁；`next` 是登入後回來的站內路徑（前端 `routes/session.ts` 的
# `safeNextPath`）。
LOGIN_PATH: Final = "/login"
# 備用檔名（`filename`）只留這幾種字，其他換成底線；主檔名全部換掉之後沒有英數字的用預設的。
_ASCII_FILENAME_DROP: Final = re.compile(r"[^A-Za-z0-9._-]")
_DEFAULT_ASCII_STEM: Final = "document"


class PdfStreamResponse(StreamingResponse):
    """開啟自己的 PDF 的回應：一邊讀一邊送。`media_type` 讓 OpenAPI 與換人測試的框架認得這個端點
    回的是 PDF（框架看路由宣告的回應類別）。

    `for_opened` 組的回應自己拿著物件儲存的連線：送完、送到一半斷線、還沒送第一段就斷線或被取消，
    `__call__` 結束時都呼叫 `OpenedPdf.close`（還沒開始的產生器關不到底層連線，見 `OpenedObject`）。
    關連線自己出的錯只記類別：不蓋掉原本的例外，也不讓已經送完的回應變成失敗（`_close_quietly`）。
    組回應時出錯由路由關掉。不改 `__init__`：FastAPI 產生 OpenAPI 時看它的參數。"""

    media_type = PDF_MEDIA_TYPE
    _close: Callable[[], None] | None = None

    @classmethod
    def for_opened(cls, opened: OpenedPdf) -> Self:
        response = cls(
            _send_chunks(opened.chunks), headers=pdf_content_headers(opened.filename, opened.size)
        )
        response._close = opened.close
        return response

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        try:
            await super().__call__(scope, receive, send)
        finally:
            if self._close is not None:
                _close_quietly(self._close)


def _close_quietly(close: Callable[[], None]) -> None:
    """關掉物件儲存的連線：關的時候自己出錯只記錯誤類別（不帶訊息），不往外丟。已經有例外在路上時
    不蓋掉它（斷線、取消、組回應失敗），日誌照樣看得到真正的原因；已經送完時結果照樣是成功。
    S3 那一層關本文也照同一個做法、用同一個事件名稱（`adapters/object_store`；入口不能 import
    adapters，所以各寫一份）。"""
    try:
        close()
    except Exception as exc:
        log.warning("關掉 PDF 的連線時出錯", error_type=type(exc).__name__)


def ascii_filename(filename: str) -> str:
    """`Content-Disposition` 的備用檔名：英數字、`.`、`_`、`-` 以外的換成 `_`；主檔名（最後一個
    `.` 之前）沒有任何英數字時換成 `document`、副檔名照留（例如全是中文的檔名）。"""
    stem, dot, extension = filename.rpartition(".")
    if not dot:
        stem, extension = filename, ""
    safe_stem = _ASCII_FILENAME_DROP.sub("_", stem)
    if not any(char.isascii() and char.isalnum() for char in safe_stem):
        safe_stem = _DEFAULT_ASCII_STEM
    return f"{safe_stem}{dot}{_ASCII_FILENAME_DROP.sub('_', extension)}"


def pdf_content_headers(filename: str, size: int) -> dict[str, str]:
    """開啟 PDF 的整組固定標頭（ADR-0013「開啟 PDF」第 4 點；只寫在這裡）：`inline` 加兩種檔名
    （`filename*` 是 UTF-8 百分比編碼的原始檔名，中文不亂碼）、`nosniff`、`private, no-store`、
    檔案大小。不送 `Accept-Ranges`（v1 不支援分段讀取）。"""
    return {
        "Content-Type": PDF_MEDIA_TYPE,
        "Content-Disposition": (
            f'inline; filename="{ascii_filename(filename)}"; '
            f"filename*=UTF-8''{quote(filename, safe='')}"
        ),
        "X-Content-Type-Options": "nosniff",
        "Cache-Control": "private, no-store",
        "Content-Length": str(size),
    }


def pdf_redirect(location: str) -> Response:
    """打不開時的轉址（303、沒有本文、`no-store`）：四種「找不到」用同一個 `location`，回應一樣。"""
    return Response(status_code=303, headers={"Location": location, **NO_STORE})


def login_redirect(pdf_file_id: str) -> Response:
    """沒登入時轉到登入頁，`next` 是這個網址。路徑參數先驗是不是 UUID：是就用正規化的寫法組回來的
    網址（只有可印出的 ASCII），不是就只轉到登入頁、不帶 `next`（送來的字不反射進 `Location`）。"""
    try:
        back_id = uuid.UUID(pdf_file_id)
    except ValueError:
        return pdf_redirect(LOGIN_PATH)
    back = f"{API_V1_PREFIX}/pdf-files/{back_id}/content"
    return pdf_redirect(f"{LOGIN_PATH}?next={quote(back, safe='')}")


def _send_chunks(chunks: Generator[bytes]) -> Iterator[bytes]:
    """一段一段交給回應；送完、斷線或出錯時關掉物件儲存的連線。"""
    try:
        yield from chunks
    finally:
        chunks.close()


class UploadDecisionError(Exception):
    """成員的決定遇到非預期的例外。訊息只有原本的錯誤類別、不串原例外（資料庫例外的 DETAIL 可能帶
    手填的標題、DOI 或論文 ID；理由同 worker 的 `UploadMatchJobError`）。api 回 500
    `internal_error`。"""

    def __init__(self, error_type: str) -> None:
        self.error_type = error_type
        super().__init__(f"上傳項目的決定失敗（{error_type}）")


_MANUAL_FIELD_CODES: Final = {
    ManualField.TITLE: ErrorCode.UPLOAD_MANUAL_TITLE_INVALID,
    ManualField.AUTHORS: ErrorCode.UPLOAD_MANUAL_AUTHORS_INVALID,
    ManualField.YEAR: ErrorCode.UPLOAD_MANUAL_YEAR_INVALID,
    ManualField.VENUE: ErrorCode.UPLOAD_MANUAL_VENUE_INVALID,
    ManualField.DOI: ErrorCode.UPLOAD_MANUAL_DOI_INVALID,
}


# pydantic 擋下的錯誤裡，`loc` 第二格是這幾個名字的，對到那一欄的代碼；「太長、太多」是過大的請求，
# 不對到欄位（照舊 `request_invalid`）。
_MANUAL_BODY_FIELDS: Final = {field.value: field for field in ManualField}
_SIZE_ERROR_TYPES: Final = frozenset({"string_too_long", "too_long"})


def manual_body_error_code(errors: Sequence[Mapping[str, Any]]) -> ErrorCode | None:
    """存手填書目的本文被 pydantic 擋下時回哪一欄的代碼（審查 Q5）：每一個錯誤都定位得到書目的某一欄
    （`("body", "<欄位>", ...)`）、而且不是過大，才回欄位的代碼（好幾欄時照 `ManualField` 的順序回
    第一欄，和 `parse_manual_entry` 一樣）；有任何一個是過大、多餘欄位、本文不是物件或 JSON 壞掉，回
    None（交給全站的處理器回 `request_invalid`）。只看錯誤的種類與位置，不看輸入值。"""
    fields: set[ManualField] = set()
    for error in errors:
        loc = tuple(error.get("loc", ()))
        name = loc[1] if len(loc) >= 2 and loc[0] == "body" else None
        if error.get("type") in _SIZE_ERROR_TYPES or name not in _MANUAL_BODY_FIELDS:
            return None
        fields.add(_MANUAL_BODY_FIELDS[name])
    if not fields:
        return None
    first = min(fields, key=list(ManualField).index)
    return _MANUAL_FIELD_CODES[first]


class _ManualEntryRoute(APIRoute):
    """存手填書目的路由：本文在 pydantic 那一層就被擋下、而且定位得到某一欄的（缺標題、標題不是
    字串、年份不是整數），回那一欄的 `upload_manual_<欄位>_invalid`（422），畫面指得出是哪一欄；
    其他的原樣交給全站的處理器（`request_invalid`，日誌只記錯誤種類）。回應與日誌都不帶送來的值。"""

    def get_route_handler(self) -> Callable[[Request], Coroutine[Any, Any, Response]]:
        handler = super().get_route_handler()

        async def route(request: Request) -> Response:
            try:
                return await handler(request)
            except RequestValidationError as exc:
                code = manual_body_error_code(exc.errors())
                if code is None:
                    raise
            # 在 `except` 之外丟：驗證錯誤（帶輸入值）不留在 `__context__`。
            raise _problem(code)

        return route


def _decide[T](call: Callable[[], T]) -> T:
    """呼叫一個決定，把已知的例外換成固定代碼；其他的換成 `UploadDecisionError`（在 `except` 之外
    丟，原例外不留在 `__context__`）。"""
    code: ErrorCode | None = None
    error_type: str | None = None
    try:
        return call()
    except UploadItemNotFoundError:
        code = ErrorCode.NOT_FOUND
    except UploadItemStatusChangedError:
        code = ErrorCode.UPLOAD_ITEM_STATUS_CHANGED
    except UploadCandidateChangedError:
        code = ErrorCode.UPLOAD_CANDIDATE_CHANGED
    except UploadFileGoneError:
        code = ErrorCode.UPLOAD_FILE_GONE
    except UploadQuotaExceededError:
        code = ErrorCode.UPLOAD_QUOTA_EXCEEDED
    except UploadPaperUnavailableError:
        code = ErrorCode.UPLOAD_PAPER_UNAVAILABLE
    except Exception as exc:
        error_type = type(exc).__name__
    if code is not None:
        raise _problem(code)
    raise UploadDecisionError(error_type or "unknown")


def _start_target_batch(call: Callable[[], UploadBatch]) -> UploadBatch:
    """帶目標建批次：已知的例外換成固定代碼（目標不存在、看不到、被排除 → 和不存在一樣的 404）；其他
    的換成 `UploadDecisionError`（在 `except` 之外丟：資料庫的 DETAIL 可能帶論文 ID）。"""
    problem: ApiProblemError | None = None
    error_type: str | None = None
    try:
        return call()
    except InvalidUploadBatchError:
        problem = _problem(ErrorCode.REQUEST_INVALID)
    except UploadRejectedError as exc:
        problem = _problem(exc.code)
    except UploadTargetNotFoundError:
        problem = _not_found()
    except Exception as exc:
        error_type = type(exc).__name__
    if problem is not None:
        raise problem
    raise UploadDecisionError(error_type or "unknown")


def _delete_pdf(call: Callable[[], PdfFile]) -> PdfFile:
    """刪除自己的 PDF：不存在、別人的 → 404；其他例外換成只帶錯誤類別的 `UploadDecisionError`（在
    `except` 之外丟：資料庫例外的 DETAIL 可能帶那一列的原始檔名）。"""
    missing = False
    error_type: str | None = None
    try:
        deleted = call()
    except PdfFileNotFoundError:
        missing = True
    except Exception as exc:
        error_type = type(exc).__name__
    if missing:
        raise _not_found()
    if error_type is not None or deleted.deleted_at is None:
        raise UploadDecisionError(error_type or "not_deleted")
    return deleted


def _decision_response(decision: UploadDecision) -> UploadItemDecisionResponse:
    return UploadItemDecisionResponse(
        id=decision.id, status=decision.status, prior_status=decision.prior_status
    )


def _item_uuid(item_id: str) -> uuid.UUID:
    try:
        return uuid.UUID(item_id)
    except ValueError:
        raise _not_found() from None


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
    404: _problem_response("帶的目標論文不存在、看不到或被排除（`not_found`）"),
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
_DECISION_RESPONSES: Final[dict[int | str, dict[str, Any]]] = {
    404: _problem_response("項目不存在或是別人的（`not_found`）"),
    409: _problem_response("項目已經不在這個決定要的狀態（`upload_item_status_changed`）"),
    503: _problem_response("api 沒有組上傳（`upload_not_configured`）"),
}
_CONFIRM_RESPONSES: Final[dict[int | str, dict[str, Any]]] = {
    **_DECISION_RESPONSES,
    409: _problem_response(
        "項目已經不在等確認（`upload_item_status_changed`）或送來的不是現在的候選"
        "（`upload_candidate_changed`）"
    ),
}
_MANUAL_RESPONSES: Final[dict[int | str, dict[str, Any]]] = {
    **_DECISION_RESPONSES,
    422: _problem_response(
        "形狀不對（`request_invalid`）或某一欄不收（`upload_manual_title_invalid`、"
        "`upload_manual_authors_invalid`、`upload_manual_year_invalid`、"
        "`upload_manual_venue_invalid`、`upload_manual_doi_invalid`）"
    ),
}
_RETRY_RESPONSES: Final[dict[int | str, dict[str, Any]]] = {
    **_DECISION_RESPONSES,
    409: _problem_response(
        "項目已經不是失敗（`upload_item_status_changed`）或 PDF 已經不在（`upload_file_gone`）"
    ),
}
_REPLACE_RESPONSES: Final[dict[int | str, dict[str, Any]]] = {
    **_DECISION_RESPONSES,
    409: _problem_response(
        "項目已經不在等確認取代（`upload_item_status_changed`）、超過配額"
        "（`upload_quota_exceeded`，兩份都不動）或那一篇被排除了（`upload_paper_unavailable`）"
    ),
}
_PLACE_RESPONSES: Final[dict[int | str, dict[str, Any]]] = {
    **_DECISION_RESPONSES,
    409: _problem_response(
        "項目已經不在內容不符等確認（`upload_item_status_changed`）或那一篇被排除、看不到了"
        "（`upload_paper_unavailable`）"
    ),
}
_DECLINE_RESPONSES: Final[dict[int | str, dict[str, Any]]] = {
    422: _problem_response("形狀不對、沒有或超過上限的 ID（`request_invalid`）"),
    503: _problem_response("api 沒有組上傳（`upload_not_configured`）"),
}
_OPEN_PDF_RESPONSES: Final[dict[int | str, dict[str, Any]]] = {
    200: {
        "description": "自己的 PDF（一邊讀一邊送；標頭整組固定，見 ADR-0013「開啟 PDF」第 4 點）",
        "content": {PDF_MEDIA_TYPE: {"schema": {"type": "string", "format": "binary"}}},
    },
    303: {
        "description": (
            f"沒登入轉到 `{LOGIN_PATH}?next=<這個網址>`；不是擁有者、已刪除、不存在、物件不見了轉到"
            f" `{PDF_NOT_FOUND_PATH}`（不分原因）"
        )
    },
    503: _problem_response("api 沒有組上傳（`upload_not_configured`）"),
}
_DELETE_PDF_RESPONSES: Final[dict[int | str, dict[str, Any]]] = {
    404: _problem_response("不存在或是別人的（`not_found`）"),
    503: _problem_response("api 沒有組上傳（`upload_not_configured`）"),
}
_SEEN_RESPONSES: Final[dict[int | str, dict[str, Any]]] = {
    404: _problem_response("批次不存在或是別人的（`not_found`）"),
    409: _problem_response("這一批還有項目在處理中（`upload_batch_processing`）"),
    503: _problem_response("api 沒有組上傳（`upload_not_configured`）"),
}
_LIST_ITEMS_RESPONSES: Final[dict[int | str, dict[str, Any]]] = {
    404: _problem_response("帶的批次不存在或是別人的（`not_found`）"),
    503: _problem_response("api 沒有組上傳（`upload_not_configured`）"),
}
_STORAGE_RESPONSES: Final[dict[int | str, dict[str, Any]]] = {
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
        `member_changed`、格式不對 400 `expected_member_invalid`；api 沒有組上傳 503。
        帶 `target_paper_id`（論文頁上傳）：沒勾聲明 422 `request_invalid`；份數小於 1 一樣是 422
        `request_invalid`，大於 1 422 `upload_too_many_files`；那一篇不存在、看不到、被排除 404
        （三種一樣）。"""
        if routes.unavailable is not None:
            raise _problem(routes.unavailable)
        target = body.target_paper_id
        viewer = member.viewer
        if target is not None:
            batch = _start_target_batch(
                lambda: routes.start_target_batch(
                    viewer, body.declared, body.share_out_of_scope, body.file_count, target
                )
            )
        else:
            try:
                batch = routes.start_batch(
                    viewer, body.declared, body.share_out_of_scope, body.file_count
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

    def _ready() -> None:
        if routes.unavailable is not None:
            raise _problem(routes.unavailable)

    @router.post("/upload-items/{item_id}/confirm-candidate", responses=_CONFIRM_RESPONSES)
    def confirm_upload_candidate(
        item_id: str,
        body: UploadConfirmBody,
        member: Annotated[AuthenticatedMember, Depends(acting_member)],
        response: Response,
    ) -> UploadItemDecisionResponse:
        """「是這一篇」：等確認的項目接上送來的那一篇（要是用上傳者身分重算出來的候選，不是 → 409
        `upload_candidate_changed`）。回 200 與改成的狀態（`matched`、`duplicate`、
        `replace_confirm`、`over_quota`）。
        項目不存在、是別人的、ID 不是 UUID 都回同一個 404；狀態不對 409
        `upload_item_status_changed`（什麼都不改）；沒登入 401；`Origin` 缺少或不是本站 403
        `origin_rejected`；`X-Radar-Expected-Member` 和登入的成員不同 409 `member_changed`、格式不對
        400 `expected_member_invalid`；api 沒有組上傳 503。"""
        _ready()
        item_uuid = _item_uuid(item_id)
        decision = _decide(
            lambda: routes.confirm_candidate(member.viewer, item_uuid, body.paper_id)
        )
        response.headers.update(NO_STORE)
        return _decision_response(decision)

    @router.post("/upload-items/{item_id}/reject-candidate", responses=_DECISION_RESPONSES)
    def reject_upload_candidate(
        item_id: str,
        member: Annotated[AuthenticatedMember, Depends(acting_member)],
        response: Response,
    ) -> UploadItemDecisionResponse:
        """「不是」：等確認的項目改成要手動處理（`needs_manual`；勾了聲明而放不進配額的
        `over_quota`）。回 200 與改成的狀態。
        項目不存在、是別人的、ID 不是 UUID 都回同一個 404；狀態不對 409
        `upload_item_status_changed`（什麼都不改）；沒登入 401；`Origin` 缺少或不是本站 403
        `origin_rejected`；`X-Radar-Expected-Member` 和登入的成員不同 409 `member_changed`、格式不對
        400 `expected_member_invalid`；api 沒有組上傳 503。"""
        _ready()
        item_uuid = _item_uuid(item_id)
        decision = _decide(lambda: routes.reject_candidate(member.viewer, item_uuid))
        response.headers.update(NO_STORE)
        return _decision_response(decision)

    def save_upload_manual_entry(
        item_id: str,
        body: UploadManualEntryBody,
        member: Annotated[AuthenticatedMember, Depends(acting_member)],
        response: Response,
    ) -> UploadItemDecisionResponse:
        """存手填書目：要手動處理的項目建一篇只有自己看得到的手填書目、加入文獻庫（`matched`）。某一欄
        不收（含缺標題、型別不對）422 `upload_manual_<欄位>_invalid`（本文不回顯送來的值、什麼都不
        寫）；超過大小上限、多餘欄位 422 `request_invalid`。
        項目不存在、是別人的、ID 不是 UUID 都回同一個 404；狀態不對 409
        `upload_item_status_changed`（什麼都不改）；沒登入 401；`Origin` 缺少或不是本站 403
        `origin_rejected`；`X-Radar-Expected-Member` 和登入的成員不同 409 `member_changed`、格式不對
        400 `expected_member_invalid`；api 沒有組上傳 503。"""
        _ready()
        item_uuid = _item_uuid(item_id)
        try:
            entry = parse_manual_entry(
                title=body.title,
                authors=list(body.authors),
                year=body.year,
                venue=body.venue,
                doi=body.doi,
                current_year=routes.current_year(),
            )
        except InvalidManualEntryError as exc:
            raise _problem(_MANUAL_FIELD_CODES[exc.field]) from None
        decision = _decide(lambda: routes.save_manual_entry(member.viewer, item_uuid, entry))
        response.headers.update(NO_STORE)
        return _decision_response(decision)

    router.add_api_route(
        "/upload-items/{item_id}/manual-entry",
        save_upload_manual_entry,
        methods=["POST"],
        responses=_MANUAL_RESPONSES,
        route_class_override=_ManualEntryRoute,
    )

    @router.post("/upload-items/decline", responses=_DECLINE_RESPONSES)
    def decline_upload_items(
        body: UploadDeclineBody,
        member: Annotated[AuthenticatedMember, Depends(acting_member)],
        response: Response,
    ) -> UploadDeclineResponse:
        """「不加入」（關掉頁面時也會送）：自己的、要手動處理／等確認取代／失敗／內容不符的項目改成
        `declined`、放掉 PDF。別人的、不存在的、狀態不對的安靜略過；回 200 與這一次改掉的項目。"""
        _ready()
        decisions = _decide(lambda: routes.decline(member.viewer, list(body.item_ids)))
        response.headers.update(NO_STORE)
        return UploadDeclineResponse(items=[_decision_response(d) for d in decisions])

    @router.post("/upload-items/{item_id}/retry", responses=_RETRY_RESPONSES)
    def retry_upload_item(
        item_id: str,
        member: Annotated[AuthenticatedMember, Depends(acting_member)],
        response: Response,
    ) -> UploadItemDecisionResponse:
        """「重試」：失敗的項目重新辨認（`identifying`）。PDF 已經不在 409 `upload_file_gone`
        （狀態不改）。
        項目不存在、是別人的、ID 不是 UUID 都回同一個 404；狀態不對 409
        `upload_item_status_changed`（什麼都不改）；沒登入 401；`Origin` 缺少或不是本站 403
        `origin_rejected`；`X-Radar-Expected-Member` 和登入的成員不同 409 `member_changed`、格式不對
        400 `expected_member_invalid`；api 沒有組上傳 503。"""
        _ready()
        item_uuid = _item_uuid(item_id)
        decision = _decide(lambda: routes.retry(member.viewer, item_uuid))
        response.headers.update(NO_STORE)
        return _decision_response(decision)

    @router.post("/upload-items/{item_id}/confirm-replace", responses=_REPLACE_RESPONSES)
    def confirm_upload_replace(
        item_id: str,
        member: Annotated[AuthenticatedMember, Depends(acting_member)],
        response: Response,
    ) -> UploadItemDecisionResponse:
        """確認取代：等確認取代的項目換掉這一篇原本的 PDF（`matched`；原本那一份剛好也是同一份內容的
        `duplicate`）。超過配額 409 `upload_quota_exceeded`（兩份都不動）；那一篇被排除了 409
        `upload_paper_unavailable`。項目不存在、是別人的、ID 不是 UUID 都回同一個 404；狀態不對 409
        `upload_item_status_changed`（什麼都不改）；沒登入 401；`Origin` 缺少或不是本站 403
        `origin_rejected`；`X-Radar-Expected-Member` 和登入的成員不同 409 `member_changed`、格式不對
        400 `expected_member_invalid`；api 沒有組上傳 503。"""
        _ready()
        item_uuid = _item_uuid(item_id)
        decision = _decide(lambda: routes.confirm_replace(member.viewer, item_uuid))
        response.headers.update(NO_STORE)
        return _decision_response(decision)

    @router.post("/upload-items/{item_id}/place-on-paper", responses=_PLACE_RESPONSES)
    def place_upload_on_paper(
        item_id: str,
        member: Annotated[AuthenticatedMember, Depends(acting_member)],
        response: Response,
    ) -> UploadItemDecisionResponse:
        """「放在這一篇」：論文頁上傳、讀出來像是另一篇的項目照樣放在當初那一篇（論文取自批次，本文不收
        論文 ID）。回 200 與改成的狀態（`matched`；已經有內容不同的 PDF `replace_confirm`；同一份
        `duplicate`）。那一篇被排除或看不到了 409 `upload_paper_unavailable`。項目不存在、是別人的、
        ID 不是 UUID 都回同一個 404；狀態不對 409
        `upload_item_status_changed`（什麼都不改）；沒登入 401；`Origin` 缺少或不是本站 403
        `origin_rejected`；`X-Radar-Expected-Member` 和登入的成員不同 409 `member_changed`、格式不對
        400 `expected_member_invalid`；api 沒有組上傳 503。"""
        _ready()
        item_uuid = _item_uuid(item_id)
        decision = _decide(lambda: routes.place_on_paper(member.viewer, item_uuid))
        response.headers.update(NO_STORE)
        return _decision_response(decision)

    @router.get(
        "/pdf-files/{pdf_file_id}/content",
        response_class=PdfStreamResponse,
        responses=_OPEN_PDF_RESPONSES,
    )
    def open_pdf_file(pdf_file_id: str, request: Request) -> Response:
        """在新分頁打開自己的 PDF（一邊讀一邊送）。沒登入 303 到登入頁（登入後回到這個網址）；不是
        擁有者、已刪除、不存在、ID 不是 UUID、紀錄還在但物件不見了都 303 到同一個「找不到這份 PDF」
        頁；api 沒有組上傳 503。"""
        member = auth_routes.authenticate(request.cookies.get(SESSION_COOKIE))
        if member is None:
            return login_redirect(pdf_file_id)
        _ready()
        try:
            pdf_uuid = uuid.UUID(pdf_file_id)
        except ValueError:
            return pdf_redirect(PDF_NOT_FOUND_PATH)
        opened = routes.open_pdf(member.viewer, pdf_uuid)
        if opened is None:
            return pdf_redirect(PDF_NOT_FOUND_PATH)
        try:
            return PdfStreamResponse.for_opened(opened)
        except BaseException:
            _close_quietly(opened.close)  # 組回應時出錯：回應還沒拿到連線，這裡關
            raise

    @router.delete("/pdf-files/{pdf_file_id}", responses=_DELETE_PDF_RESPONSES)
    def delete_pdf_file(
        pdf_file_id: str,
        member: Annotated[AuthenticatedMember, Depends(acting_member)],
        response: Response,
    ) -> PdfFileDeletedResponse:
        """刪掉自己的 PDF（論文留在文獻庫、加入方式不變；已用空間立刻少掉這一份），回刪掉的那一份；
        已經刪過的回同一個。別人的、不存在、ID 不是 UUID 都回同一個 404；沒登入 401；`Origin` 缺少
        或不是本站 403 `origin_rejected`；`X-Radar-Expected-Member` 和登入的成員不同 409
        `member_changed`、格式不對 400 `expected_member_invalid`；api 沒有組上傳 503。"""
        _ready()
        pdf_uuid = _item_uuid(pdf_file_id)
        deleted = _delete_pdf(lambda: routes.delete_pdf(member.viewer, pdf_uuid))
        response.headers.update(NO_STORE)
        return PdfFileDeletedResponse(
            id=deleted.id, paper_id=deleted.paper_id, deleted_at=deleted.deleted_at
        )

    @router.get("/upload-items", responses=_LIST_ITEMS_RESPONSES)
    def list_upload_items(
        member: Annotated[AuthenticatedMember, Depends(acting_member)],
        response: Response,
        batch_id: str | None = None,
    ) -> UploadItemListResponse:
        """上傳頁要列的自己的項目：還沒有結果的不管哪一批，加上最近幾天建立的批次的全部項目（批次
        時間、批次內順序，舊到新）；最多 200 項，超過時還沒有結果的先挑、剩下的名額給新的，`total`
        比項數大。`batch_id` 只列那一批（不存在、是別人的、不是 UUID 都回同一個 404）。論文只帶自己
        現在看得到的（看不到是 null）。沒登入 401；`X-Radar-Expected-Member` 和登入的成員不同 409
        `member_changed`、格式不對 400 `expected_member_invalid`；api 沒有組上傳 503。"""
        _ready()
        batch_uuid = None if batch_id is None else _item_uuid(batch_id)
        try:
            found = routes.list_items(member.viewer, batch_uuid)
        except UploadBatchNotFoundError:
            raise _not_found() from None
        response.headers.update(NO_STORE)
        return UploadItemListResponse(
            items=tuple(
                upload_list_item_response(entry, routes.journal_key) for entry in found.entries
            ),
            total=found.total,
        )

    @router.get("/me/storage", responses=_STORAGE_RESPONSES)
    def storage_usage(
        member: Annotated[AuthenticatedMember, Depends(acting_member)], response: Response
    ) -> StorageUsageResponse:
        """自己的已用空間與上限（位元組；我的文獻庫右欄）。已用的和配額檢查是同一個數字（等確認取代、
        還在處理的不算）。沒登入 401；`X-Radar-Expected-Member` 和登入的成員不同 409
        `member_changed`、格式不對 400 `expected_member_invalid`；api 沒有組上傳 503。"""
        _ready()
        usage = routes.storage(member.viewer)
        response.headers.update(NO_STORE)
        return StorageUsageResponse(used_bytes=usage.used_bytes, limit_bytes=usage.limit_bytes)

    app.include_router(router)
