"""上傳：改項目的狀態、放掉保存的 PDF（Story 6.1、ADR-0013、ADR-0075、AD-14、AD-24）。

- `change_upload_item_status`：在一個交易裡鎖住那一列重讀，經
  `repo/uploads.update_upload_item_status`（它自己呼叫 `domain/uploads.plan_transition`）改狀態。
  之後的 Story（辨認、確認、清理）要在同一個交易裡做別的事時，用 `_change_status_in` 同一段程式。
- `release_stored_pdf`：**刪除保存的 PDF 的唯一入口**（架構測試：`radar/` 裡只有這裡呼叫物件儲存的
  `delete`）。呼叫端先在自己的交易裡把紀錄改好（填 `released_at` 或把 `pdf_file` 標成已刪除）、交易
  完成後才呼叫。它先查「這個物件還有沒有人要」（`repo/uploads.find_object_wanted`），有人要就什麼都
  不做；沒人要才刪。查詢的交易結束之後才呼叫物件儲存（不在開著的交易裡呼叫、不上鎖）：「有人要」只會
  變成「沒人要」、不會變回來（資料庫的觸發器守著），所以查一次就夠。刪一個已經不在的物件不算錯。
- `discard_upload_tmp`（Story 6.2）：**刪暫存檔的唯一入口**（架構測試：只有它呼叫物件儲存的
  `discard_tmp`，而那個方法只收暫存區的鍵）。
- `start_upload_batch`、`receive_upload`（Story 6.2）：建批次、收一份；收下之後勾了聲明的由
  `store_declared_upload` 搬到保存的位置，才排入辨認工作（ADR-0013「傳到一半的檔案」第 4 點）。
- `identify_upload`（Story 6.3）：辨認工作這一輪做到讀前幾頁（ADR-0078）；`identify_and_queue_match`
  （Story 6.4）讀完再排入對論文。
- `match_upload`（Story 6.4）：用 DOI 或標題對論文；`settle_upload_match` 是「變成 `matched`
  那一刻」的唯一函式（建 `pdf_file`、`duplicate`、`replace_confirm`、加入文獻庫、勾了分享的設成全
  實驗室看得到）。
- `find_upload_candidate`、`mark_upload_batch_seen`（Story 6.4）：給畫面即時查的候選、這一批看過
  了。
- 畫面要讀的（ADR-0013「2026-12-19 補：畫面要讀的端點」）：`list_upload_items`（上傳頁的清單）、
  `storage_usage`（已用空間，讀配額同一個查詢）。
- 成員的決定（Story 6.5a）：`confirm_upload_candidate`（是這一篇）、`reject_upload_candidate`
  （不是）、`save_upload_manual_entry`（存手填書目）、`decline_upload_items`（不加入）、
  `retry_upload_item`（重試）。只動成員自己的項目；鎖的順序和對論文一樣。
- 換 PDF 與論文頁上傳（Story 6.5b）：`confirm_upload_replace`（確認取代）、`place_upload_on_paper`
  （放在這一篇）；建批次可以帶目標論文（`start_upload_batch` 的 `target_paper_id`），帶了的批次只收
  一份、`match_upload` 只和那一篇比（`_match_target`）。
- 開啟與刪除自己的 PDF（Story 6.7）：`open_pdf_file`（找不到的四種原因都回 None）、
  `delete_pdf_file`（標成已刪除、複製到 `deleted_record`、稽核，交易完成後放掉物件；重送一樣）。
- 日誌只有 ID，不帶原始檔名，也不帶 PDF 的內文。
"""

import uuid
from collections.abc import Callable, Generator, Mapping
from contextlib import AbstractContextManager
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from enum import StrEnum
from typing import Final

import structlog

from radar.domain.audit import member_audit_event, system_audit_event
from radar.domain.collection import COLLECTED_WORK_TYPES
from radar.domain.doi_lookup import DoiLookupOutcome, DoiLookupResult
from radar.domain.domain_config import ExclusionRulesConfig
from radar.domain.errors import ErrorCode
from radar.domain.exclusion import exclusion_reason
from radar.domain.fingerprints import StreamingSha256
from radar.domain.jobs import IDENTIFY_UPLOAD, MATCH_UPLOAD, PROCESS_IMPORTED_PAPER, Enqueue
from radar.domain.library import AddedVia, DeletedSource
from radar.domain.paper_rows import PaperRowFacts
from radar.domain.papers import PaperOrigin, ParsedPaper, UpsertOutcome
from radar.domain.permissions import Action, require
from radar.domain.scope import ScopeSettings, is_in_scope_for_dois
from radar.domain.storage_keys import (
    ObjectNotFoundError,
    is_upload_tmp_area_key,
    stored_pdf_key,
    upload_tmp_area,
    upload_tmp_key,
)
from radar.domain.uploads import (
    DECLINABLE_STATUSES,
    PENDING_STATUSES,
    UPLOAD_LIST_LIMIT,
    ListedUploadItem,
    ManualEntry,
    ManualReason,
    PdfFile,
    PdfHead,
    PdfMemoryGuard,
    PdfReadError,
    PdfReadFailure,
    StorageUsage,
    TitleCandidate,
    UploadBatch,
    UploadItem,
    UploadItemState,
    UploadList,
    UploadListEntry,
    UploadsConfig,
    UploadStatus,
    checked_read_title,
    counted_quota_allows,
    decode_upload_filename,
    expires_with_tmp,
    fits_target,
    receive_quota_allows,
    replace_quota_allows,
    retention_expired,
    title_similarity_band,
    upload_owner_lock_key,
    usable_match_title,
)
from radar.domain.viewer import MemberViewer, SystemViewer, Viewer
from radar.ports import ObjectStore
from radar.repo.audit import create_audit_event
from radar.repo.db import Database, DbConnection
from radar.repo.deleted_records import create_deleted_record_copy
from radar.repo.library import create_upload_library_item, find_library_item
from radar.repo.paper_rows import find_paper_rows
from radar.repo.papers import (
    create_manual,
    find_library_paper_venues,
    find_paper_excluded_reason,
    find_paper_ids_by_dois,
    find_paper_processing_facts,
    find_paper_title_similarity,
    find_title_candidate,
    find_upload_target,
    update_paper_shared_by_upload,
    upsert_by_external_id,
)
from radar.repo.uploads import (
    count_upload_batch_items,
    count_upload_quota,
    create_pdf_file,
    create_upload_batch,
    create_upload_item,
    find_live_pdf_file,
    find_object_wanted,
    find_pdf_file,
    find_pdf_file_record,
    find_upload_batch,
    find_upload_batch_for_seen,
    find_upload_item,
    find_upload_item_state,
    list_deleted_pdf_file_objects,
    list_live_pdf_files,
    list_upload_page_items,
    update_pdf_file_deleted,
    update_upload_batch_seen,
    update_upload_item_outcome,
    update_upload_item_reading,
    update_upload_item_status,
    update_upload_item_stored,
    update_upload_item_tmp_deleted,
)

log = structlog.get_logger(__name__)


class UploadItemChangedError(Exception):
    """鎖住重讀之後 UPDATE 卻沒改到那一列（不該發生）：整個交易退回。"""


def _change_status_in(
    connection: DbConnection, viewer: Viewer, item_id: uuid.UUID, target: UploadStatus
) -> UploadItemState | None:
    """在呼叫端開好的交易裡：鎖住 `item_id` 那一列重讀，改成 `target`。`viewer` 看不到（不存在、別人
    的）回 None、什麼都不改。

    Raises:
        InvalidUploadTransitionError: 這一步不允許（交易由呼叫端決定退回）。
        UploadItemChangedError: 鎖住之後 UPDATE 沒改到那一列。
    """
    state = find_upload_item_state(viewer, connection, item_id, lock=True)
    if state is None:
        return None
    changed = update_upload_item_status(connection, state, target)
    if changed is None:
        raise UploadItemChangedError
    return changed


def change_upload_item_status(
    actor: Viewer, database: Database, item_id: uuid.UUID, target: UploadStatus
) -> UploadItemState | None:
    """把 `actor` 看得到的項目改成 `target`（一個交易）；看不到回 None。

    Raises:
        InvalidUploadTransitionError: 這一步不允許（交易退回，什麼都沒改）。
    """
    with database.transaction() as connection:
        changed = _change_status_in(connection, actor, item_id, target)
    if changed is not None:
        log.info(
            "upload_item 改狀態",
            upload_item_id=str(item_id),
            prior_status=changed.prior_status and changed.prior_status.value,
            status=changed.status.value,
        )
    return changed


def release_stored_pdf(
    database: Database,
    object_store: ObjectStore,
    *,
    prefix: str,
    owner_id: uuid.UUID,
    object_id: uuid.UUID,
) -> bool:
    """放掉物件編號 `object_id`（`pdf/<owner_id>/<object_id>.pdf`）：沒人要才刪，回有沒有送出刪除。

    只能在呼叫端的交易完成之後呼叫。`owner_id` 只用來組出物件的鍵（補刪找到的物件可能已經
    沒有紀錄）；
    「有沒有人要」只看物件編號，所以傳錯的擁有者也刪不到別人還要的物件。

    Raises:
        ValueError: 前綴不合規或 ID 不是 UUID（在查資料庫之前）。
        其他物件儲存的錯誤原樣往上丟（紀錄已經改好了，物件由 6.6 的補刪補上）。
    """
    key = stored_pdf_key(owner_id, object_id, prefix=prefix)
    with database.transaction() as connection:
        wanted = find_object_wanted(SystemViewer(), connection, object_id)
    if wanted:
        log.info("保存的 PDF 還有人要，不刪", object_id=str(object_id))
        return False
    object_store.delete(key)
    log.info("保存的 PDF 已刪除", object_id=str(object_id))
    return True


# --- 刪暫存檔（Story 6.2、ADR-0078） ---------------------------------------------------------


class UploadTmpNotDiscardedError(Exception):
    """沒勾聲明的暫存檔讀完卻沒刪掉（物件儲存暫時出錯）：辨認工作失敗、交給工作層重試（重跑時
    「已經讀過」那一段補刪、補記刪除時間）。訊息只有項目 ID。"""

    def __init__(self, item_id: uuid.UUID) -> None:
        super().__init__(f"暫存檔沒有刪掉：{item_id}")
        self.item_id = item_id


def discard_upload_tmp(
    object_store: ObjectStore,
    *,
    prefix: str,
    item_id: uuid.UUID | None = None,
    leftover_key: str | None = None,
) -> bool:
    """刪掉 `item_id` 的暫存檔（鍵是 `upload_tmp_key(item_id)`）：**刪暫存檔的唯一入口**（架構測試：
    `radar/` 裡只有這裡呼叫 `discard_tmp` 與 `discard_tmp_leftover`）。刪保存的 PDF 仍然只有
    `release_stored_pdf`。

    `leftover_key`（只給定時清理，Story 6.6 審查後）：暫存區（`<前綴>tmp/`）底下檔名不合格式的物件，
    原樣交給 `discard_tmp_leftover`；不在這個前綴的暫存區底下丟 `ValueError`、不送請求。
    `item_id` 與 `leftover_key` 要剛好給一個。日誌不帶那個鍵（可能是別人亂放的東西）。

    刪不存在的不算錯。物件儲存出錯時只記一筆警告、回 False，不往上丟：呼叫它的地方多半是在收拾
    另一個錯誤。一定要刪掉的（沒勾聲明的讀完之後）由呼叫端看回傳值決定要不要讓工作失敗。

    Raises:
        ValueError: 兩個都給或都沒給；`leftover_key` 不在這個前綴的暫存區底下；前綴不合規。
    """
    if item_id is not None and leftover_key is None:
        key = upload_tmp_key(item_id, prefix=prefix)
        error_type: str | None = None
        try:
            object_store.discard_tmp(key)
        except Exception as exc:
            error_type = type(exc).__name__
        if error_type is not None:
            log.warning("暫存檔沒有刪掉", upload_item_id=str(item_id), error_type=error_type)
            return False
        return True
    if item_id is not None or leftover_key is None:
        raise ValueError("item_id 與 leftover_key 要剛好給一個")
    if not (
        leftover_key.startswith(upload_tmp_area(prefix)) and is_upload_tmp_area_key(leftover_key)
    ):
        raise ValueError("只能刪這個前綴的暫存區底下的物件")
    leftover_error: str | None = None
    try:
        object_store.discard_tmp_leftover(leftover_key)
    except Exception as exc:
        leftover_error = type(exc).__name__
    if leftover_error is not None:
        log.warning("暫存區不認得的物件沒有刪掉", error_type=leftover_error)
        return False
    return True


# --- 定時清理要改的狀態（Story 6.6、ADR-0013「三道防線」「保留 7 天」「2026-12-19 補」） ----------
#
# 物件儲存的列出、刪除與整輪的順序在 `services/upload_purge.py`；改 `upload_item` 的狀態只在這個
# 模組（架構測試），所以那兩步各一個函式放在這裡。鎖的順序和成員的決定一樣：上傳者的配額鎖 →
# 項目那一列。


@dataclass(frozen=True)
class TmpPurgeMark:
    """清一個暫存檔之前記好的事：`expired` 為真表示這一次把項目標成 `expired`；`released` 為真表示
    交易完成時那一列已經放掉（這一次標的，或之前就放掉的：呼叫端要放掉保存的位置可能留著的那一份）；
    `declared`、`owner_id` 是那一列的值（找不到紀錄時 `owner_id` 是 None）。"""

    expired: bool
    declared: bool
    owner_id: uuid.UUID | None
    released: bool = False


def mark_upload_tmp_for_purge(
    actor: SystemViewer, database: Database, item_id: uuid.UUID
) -> TmpPurgeMark:
    """（定時清理）暫存檔放滿時間、要刪之前：照鎖的順序鎖住那一列重讀，還沒讀完、也還沒搬好的
    （`domain/uploads.expires_with_tmp`）標成 `expired`；沒勾聲明的同一個交易記下暫存檔刪掉的時間
    （交易完成後呼叫端就刪；刪不掉時下一輪照樣列到、照樣刪，所以紀錄先寫、重跑結果一樣）。找不到
    紀錄的什麼都不寫。一個交易。

    Raises:
        UploadItemChangedError: 鎖住之後 UPDATE 沒改到那一列（交易退回）。
    """
    with database.transaction() as connection:
        seen = find_upload_item_state(actor, connection, item_id, lock=False)
    if seen is None:
        return TmpPurgeMark(expired=False, declared=False, owner_id=None)
    expired = False
    with database.transaction() as connection:
        Database.transaction_lock(connection, upload_owner_lock_key(seen.owner_id))
        state = find_upload_item_state(actor, connection, item_id, lock=True)
        if state is None:
            return TmpPurgeMark(expired=False, declared=False, owner_id=None)
        if expires_with_tmp(state):
            if update_upload_item_status(connection, state, UploadStatus.EXPIRED) is None:
                raise UploadItemChangedError
            expired = True
        if not state.declared:
            update_upload_item_tmp_deleted(connection, item_id)
    if expired:
        log.info("清理：暫存檔放太久、也還沒搬好，標成過期", upload_item_id=str(item_id))
    return TmpPurgeMark(
        expired=expired,
        declared=state.declared,
        owner_id=state.owner_id,
        released=expired or state.released_at is not None,
    )


def expire_retained_upload_item(
    actor: SystemViewer,
    database: Database,
    item_id: uuid.UUID,
    *,
    owner_id: uuid.UUID,
    cutoff: datetime,
) -> UploadItemState | None:
    """（定時清理）保留期到了的一項：照鎖的順序（`owner_id` 的配額鎖 → 項目那一列）鎖住重讀，
    `domain/uploads.retention_expired` 還成立才改成 `expired`（同一步填 `released_at`）；回改好的
    狀態。查完到鎖住之間成員按了重試、刪除、確認取代或不換的，已經不是到期的那一項，回 None、
    不改。一個交易；放掉 PDF 由呼叫端在交易完成後做。

    Raises:
        UploadItemChangedError: 鎖住之後 UPDATE 沒改到那一列（交易退回）。
    """
    with database.transaction() as connection:
        Database.transaction_lock(connection, upload_owner_lock_key(owner_id))
        state = find_upload_item_state(actor, connection, item_id, lock=True)
        item = find_upload_item(actor, connection, item_id)
        if (
            state is None
            or item is None
            or state.owner_id != owner_id
            or not retention_expired(item, declared=state.declared, cutoff=cutoff)
        ):
            return None
        changed = update_upload_item_status(connection, state, UploadStatus.EXPIRED)
        if changed is None:
            raise UploadItemChangedError
    log.info(
        "清理：保留期到了，標成過期",
        upload_item_id=str(item_id),
        prior_status=state.status.value,
    )
    return changed


# --- 建批次與收檔（Story 6.2、ADR-0013「上傳」「傳到一半的檔案」、ADR-0078） ----------------------

# 收檔時的串流每次最多交出多少位元組（呼叫端沒有指定大小時）；指定時最多交出 `_MAX_PIECE_BYTES`
# （S3 的分段上傳一次要 8 MiB，少於 5 MiB 的分段會被拒）。api 的記憶體只放這麼一段加上收到的一塊。
_DEFAULT_PIECE_BYTES: Final = 1024 * 1024
_MAX_PIECE_BYTES: Final = 8 * 1024 * 1024
_PDF_MAGIC: Final = b"%PDF-"
_PDF_CONTENT_TYPE: Final = "application/pdf"


class UploadRejectedError(Exception):
    """不接受這一份或這一批（`code` 是 api 回的代碼）。訊息只有代碼，不帶檔名。"""

    def __init__(self, code: ErrorCode) -> None:
        super().__init__(f"不接受（{code.value}）")
        self.code = code


class UploadBatchNotFoundError(Exception):
    """這一批不存在或是別人的（api 回和不存在一樣的 404）。"""


class InvalidUploadBatchError(ValueError):
    """建批次的參數不合規則（勾了聲明又要分享追蹤範圍外的書目、份數小於 1、沒勾聲明卻帶目標
    論文）。"""


class UploadTargetNotFoundError(Exception):
    """論文頁上傳帶的目標論文不存在、上傳者看不到，或是被排除的非研究文章（三種一樣，api 回和不存在
    一樣的 404）。訊息不帶論文 ID。"""


@dataclass(frozen=True)
class UploadReceiveSetup:
    """收檔要的東西。`object_store` 第一次呼叫時才建物件儲存的連線（api 啟動時不建）；`enqueue`
    排入辨認工作（佇列的連線也是第一次用到才開）。成員的決定（Story 6.5a）也用這一份：
    `journal_names` 是追蹤期刊的名稱（「是這一篇」重算候選時，標題等於期刊名的不比對，和對論文同一個
    規則）。"""

    config: UploadsConfig
    object_store: Callable[[], ObjectStore]
    enqueue: Enqueue
    prefix: str
    journal_names: frozenset[str] = frozenset()


def start_upload_batch(
    actor: MemberViewer,
    database: Database,
    config: UploadsConfig,
    *,
    declared: bool,
    share_out_of_scope: bool,
    file_count: int,
    target_paper_id: uuid.UUID | None = None,
) -> UploadBatch:
    """建一批（擁有者是 `actor`）。`file_count` 是這一批要傳的份數（只用來先擋超過上限的）。

    `target_paper_id`（論文頁「換成我自己下載的版本」，Story 6.5b）：只有勾了聲明的批次能帶，而且
    只收一份（`file_count` 要是 1，收第二份也擋）；那一篇要是上傳者本人（不看管理者）看得到、沒有被
    排除的，否則和不存在一樣（`UploadTargetNotFoundError`）。之後這一批的項目只和這一篇比
    （`match_upload`）。

    Raises:
        PermissionDeniedError: `actor` 不能上傳。
        InvalidUploadBatchError: 勾了聲明又要分享（ADR-0013：只有沒勾聲明的批次能分享）、份數
            小於 1，或沒勾聲明卻帶目標。
        UploadRejectedError: 份數超過上限（`upload_too_many_files`；帶目標的上限是 1）。
        UploadTargetNotFoundError: 目標不存在、看不到或被排除。
    """
    require(actor, Action.UPLOAD_PDF, actor.member_id)
    if (
        file_count < 1
        or (declared and share_out_of_scope)
        or (target_paper_id is not None and not declared)
    ):
        raise InvalidUploadBatchError("建批次的參數不合規則")
    if file_count > _batch_limit(config, target_paper_id):
        raise UploadRejectedError(ErrorCode.UPLOAD_TOO_MANY_FILES)
    with database.transaction() as connection:
        if target_paper_id is not None and not _lock_usable_target(
            connection, actor, target_paper_id
        ):
            raise UploadTargetNotFoundError
        batch = create_upload_batch(
            connection,
            owner_id=actor.member_id,
            declared=declared,
            share_out_of_scope=share_out_of_scope,
            target_paper_id=target_paper_id,
        )
    log.info(
        "建了一批上傳",
        upload_batch_id=str(batch.id),
        declared=declared,
        has_target=target_paper_id is not None,
    )
    return batch


def _lock_usable_target(connection: DbConnection, actor: MemberViewer, paper_id: uuid.UUID) -> bool:
    """（建批次的交易裡、寫入批次之前）先鎖住目標論文（`FOR NO KEY UPDATE`），再用上傳者本人
    （`is_admin=False`）看一次：在、看得到、沒有被排除才回真（審查 Q1）。

    鎖住之後到交易結束，別的交易刪不掉這篇（`DELETE` 要 `FOR UPDATE`）、改不了 `excluded_reason`
    （每週更新的 `FOR UPDATE`、rescope 的 `FOR NO KEY UPDATE`），所以「查完才被刪 → 外鍵錯 → 500」
    「查完才被排除 → 照樣建成批次」都不會發生；正在刪或排除的交易先做完，這邊鎖住之後看到的是
    做完的結果。這個交易只鎖這一篇、之後只新增 `upload_batch` 那一列（外鍵檢查對這篇拿
    `FOR KEY SHARE`，和自己的鎖相容），不拿配額鎖也不鎖項目，所以不會和「配額鎖 → 項目 → 論文」
    那幾條路反向互等；文獻庫的加入、移出、復原不鎖論文列，也不用等（所以「移出文獻庫讓私人論文
    變成看不到」不在這把鎖擋的範圍：之後對論文、放在這一篇都會在鎖內再看一次）。"""
    exists, _reason = find_paper_excluded_reason(SystemViewer(), connection, paper_id, lock=True)
    if not exists:
        return False
    owner = MemberViewer(member_id=actor.member_id, is_admin=False)
    target = find_upload_target(owner, connection, paper_id)
    return target is not None and not target.excluded


def _batch_limit(config: UploadsConfig, target_paper_id: uuid.UUID | None) -> int:
    """一批最多幾份：帶目標論文的（論文頁上傳）只收一份（Story 6.5b）。"""
    return 1 if target_paper_id is not None else config.max_files_per_batch


class _CheckedUploadStream:
    """收檔的串流：邊讀邊算 SHA-256、看開頭是不是 `%PDF-`、累計大小（有宣告 `expected` 的，實收
    超過或讀完時不一樣都不收），不合就在讀的那一刻丟 `UploadRejectedError`（物件儲存的寫入因此
    作廢）。`next_chunk` 回空的 bytes 表示讀完了。"""

    def __init__(
        self, next_chunk: Callable[[], bytes], max_bytes: int, *, expected: int | None
    ) -> None:
        self._next_chunk = next_chunk
        self._max_bytes = max_bytes
        self._expected = expected
        self._buffer = bytearray()
        self._head = bytearray()
        self._sha256 = StreamingSha256()
        self._eof = False
        self.size = 0

    def _pull(self) -> None:
        chunk = self._next_chunk()
        if not chunk:
            self._eof = True
            if bytes(self._head) != _PDF_MAGIC:
                raise UploadRejectedError(ErrorCode.UPLOAD_NOT_PDF)
            if self._expected is not None and self.size != self._expected:
                raise UploadRejectedError(ErrorCode.REQUEST_INVALID)
            return
        self.size += len(chunk)
        if self.size > self._max_bytes:
            raise UploadRejectedError(ErrorCode.UPLOAD_TOO_LARGE)
        if self._expected is not None and self.size > self._expected:
            raise UploadRejectedError(ErrorCode.REQUEST_INVALID)
        if len(self._head) < len(_PDF_MAGIC):
            self._head += chunk[: len(_PDF_MAGIC) - len(self._head)]
            if not _PDF_MAGIC.startswith(bytes(self._head)):
                raise UploadRejectedError(ErrorCode.UPLOAD_NOT_PDF)
        self._sha256.update(chunk)
        self._buffer += chunk

    def read(self, size: int | None = -1, /) -> bytes:
        want = _DEFAULT_PIECE_BYTES if size is None or size < 0 else min(size, _MAX_PIECE_BYTES)
        while len(self._buffer) < want and not self._eof:
            self._pull()
        piece = bytes(self._buffer[:want])
        del self._buffer[:want]
        return piece

    @property
    def complete(self) -> bool:
        return self._eof and not self._buffer

    def hexdigest(self) -> str:
        return self._sha256.hexdigest()


class UploadReceiveIncompleteError(Exception):
    """物件儲存沒有把串流讀完就說寫好了（不該發生）：當成收檔失敗。"""


def receive_upload(
    actor: MemberViewer,
    database: Database,
    setup: UploadReceiveSetup,
    *,
    batch_id: uuid.UUID,
    filename_header: str,
    content_length: int | None,
    next_chunk: Callable[[], bytes],
) -> UploadItem:
    """收一份 PDF 進 `actor` 自己的批次 `batch_id`（ADR-0013「上傳」第 1 點、「傳到一半的檔案」）。

    1. 權限、檔名（`decode_upload_filename`）、宣告的大小、這一批看不看得到與份數，在讀內容之前
       先擋。
    2. 項目的 ID 在這裡產生（UUIDv7），內容邊收邊檢查、串流寫到暫存區（`upload_tmp_key`）。檢查
       沒過、有宣告大小而實收的不一樣、斷線或太久沒收到（`next_chunk` 丟出的例外）或寫入失敗：寫入
       作廢、刪掉暫存檔、不建列，原本的例外往上丟。
    3. 一個交易：先鎖住這位上傳者，重新確認批次、份數與（勾了聲明的）配額，才寫 `upload_item`
       （`received`）。不過就刪暫存檔、丟 `UploadRejectedError`。這個交易丟出例外時先另開交易查
       這一份有沒有寫進去：確定沒有才刪暫存檔；寫進去了（提交了、只是回應沒收到）或查不到，暫存檔
       留著（停在 `received` 的由 sweep 補排；沒有列的由 6.6 清孤兒暫存）。
    4. 交易完成之後：勾了聲明的搬到 `pdf/`、記 `stored_at`、刪暫存檔（`store_declared_upload`），
       才排入辨認工作；沒勾聲明的直接排入。這一段任何一步失敗都只記警告、停下（不排入），回收下的
       項目：停在 `received` 的由 sweep 補排、辨認工作補搬（ADR-0078 的當掉結果表）。

    檔名、內容都不寫日誌。回傳的是寫紀錄那一刻的項目（第 4 點之後記的 `stored_at` 不在裡面）。

    Raises:
        PermissionDeniedError: `actor` 不能上傳。
        InvalidUploadFilenameError: 檔名不收。
        UploadBatchNotFoundError: 批次不存在或是別人的。
        UploadRejectedError: 份數、大小、不是 PDF、配額；宣告的大小和實收的不同
            （`request_invalid`）。
    """
    require(actor, Action.UPLOAD_PDF, actor.member_id)
    filename = decode_upload_filename(filename_header)
    config = setup.config
    if content_length is not None and content_length > config.max_file_bytes:
        raise UploadRejectedError(ErrorCode.UPLOAD_TOO_LARGE)
    with database.transaction() as connection:
        batch = find_upload_batch(actor, connection, batch_id)
        if batch is not None and count_upload_batch_items(
            actor, connection, batch_id
        ) >= _batch_limit(config, batch.target_paper_id):
            raise UploadRejectedError(ErrorCode.UPLOAD_TOO_MANY_FILES)
    if batch is None:
        raise UploadBatchNotFoundError

    store = setup.object_store()
    item_id = uuid.uuid7()
    stream = _CheckedUploadStream(next_chunk, config.max_file_bytes, expected=content_length)
    try:
        store.put_stream(
            upload_tmp_key(item_id, prefix=setup.prefix), stream, content_type=_PDF_CONTENT_TYPE
        )
        if not stream.complete:
            raise UploadReceiveIncompleteError
    except BaseException:
        # 寫入作廢之後保險再刪一次（不存在不算錯）；原本的例外照樣往上丟。
        discard_upload_tmp(store, prefix=setup.prefix, item_id=item_id)
        raise

    rejection: ErrorCode | None = None
    item: UploadItem | None = None
    try:
        with database.transaction() as connection:
            Database.transaction_lock(connection, upload_owner_lock_key(actor.member_id))
            locked_batch = find_upload_batch(actor, connection, batch_id)
            if locked_batch is None:
                raise UploadBatchNotFoundError
            if count_upload_batch_items(actor, connection, batch_id) >= _batch_limit(
                config, locked_batch.target_paper_id
            ):
                rejection = ErrorCode.UPLOAD_TOO_MANY_FILES
            elif locked_batch.declared and not receive_quota_allows(
                count_upload_quota(actor, connection, owner_id=actor.member_id),
                stream.size,
                config,
            ):
                rejection = ErrorCode.UPLOAD_QUOTA_EXCEEDED
            else:
                item = create_upload_item(
                    connection,
                    item_id=item_id,
                    batch_id=batch_id,
                    owner_id=actor.member_id,
                    sha256=stream.hexdigest(),
                    size_bytes=stream.size,
                    original_filename=filename,
                )
    except BaseException:
        if _row_surely_absent(actor, database, item_id):
            discard_upload_tmp(store, prefix=setup.prefix, item_id=item_id)
        else:
            log.warning("寫紀錄的結果不明，暫存檔留著", upload_item_id=str(item_id))
        raise
    if item is None:
        discard_upload_tmp(store, prefix=setup.prefix, item_id=item_id)
        assert rejection is not None
        log.info("不接受這一份", upload_batch_id=str(batch_id), code=rejection.value)
        raise UploadRejectedError(rejection)
    log.info(
        "收下一份",
        upload_batch_id=str(batch_id),
        upload_item_id=str(item_id),
        size_bytes=stream.size,
        declared=locked_batch.declared,
    )
    _after_receive(actor, database, setup, store, item, declared=locked_batch.declared)
    return item


def _row_surely_absent(actor: MemberViewer, database: Database, item_id: uuid.UUID) -> bool:
    """寫紀錄的交易丟出例外之後：另開交易確認 `item_id` 沒有寫進去。查不到（資料庫也不通）當成
    不確定、回 False。"""
    try:
        with database.transaction() as connection:
            return find_upload_item(actor, connection, item_id) is None
    except Exception:
        return False


def _after_receive(
    actor: MemberViewer,
    database: Database,
    setup: UploadReceiveSetup,
    store: ObjectStore,
    item: UploadItem,
    *,
    declared: bool,
) -> None:
    """交易完成之後的固定順序（見 `receive_upload` 第 4 點）。任何一步失敗都記警告、停下、
    不排入。"""
    step = "store"
    error_type: str | None = None
    try:
        if declared:
            outcome = store_declared_upload(
                actor, database, store, prefix=setup.prefix, item_id=item.id
            )
            if outcome is not StoreOutcome.STORED:
                # 搬的時候項目已經放掉或過期（同時被清理）：沒有東西要辨認。
                return
        step = "enqueue"
        setup.enqueue(IDENTIFY_UPLOAD, {"upload_item_id": item.id})
    except Exception as exc:
        error_type = type(exc).__name__
    if error_type is not None:
        log.warning(
            "收下之後的步驟沒做完，留給 sweep 補排",
            upload_item_id=str(item.id),
            step=step,
            error_type=error_type,
        )


class StoreOutcome(StrEnum):
    """`store_declared_upload` 的結果。"""

    STORED = "stored"  # 搬好了（這一次搬的，或另一邊已經搬好）
    RELEASED = "released"  # 項目已經放掉：剛複製的那一份放掉
    EXPIRED = "expired"  # 來源不在、也還沒搬好：項目標成 `expired`
    GONE = "gone"  # 項目不存在、看不到，或不是勾了聲明的（沒有要搬的）


def store_declared_upload(
    actor: Viewer,
    database: Database,
    object_store: ObjectStore,
    *,
    prefix: str,
    item_id: uuid.UUID,
) -> StoreOutcome:
    """勾了聲明的 PDF 從暫存區搬到保存的位置（ADR-0013「傳到一半的檔案」第 4 點）：

    0. 短交易鎖住這一列重讀：`actor` 看不到（不存在、別人的）或不是勾了聲明的 → `GONE`；已經放掉
       → `RELEASED`；已經搬好 → 再刪一次暫存檔、`STORED`。這三種都不複製。擁有者與聲明都從這一列
       取，不信呼叫端。
    1. 複製（一個請求）。
    2. 短交易鎖住這一列重讀，還沒放掉才記 `stored_at`；已經放掉就在交易之後放掉剛複製的那一份。
    3. 刪暫存檔。

    可以重做（來源與目的地都由項目的 ID 與擁有者決定）。複製時來源已經不在：重讀這一列，已經放掉
    就不動；`stored_at` 有值就當搬好了；都不是才標成 `expired`，並在交易之後放掉保存的位置可能有的
    那一份（之前複製好、還沒記 `stored_at` 就當掉留下的）。收檔（成員自己）與辨認工作的補搬
    （系統）都用這一個。

    Raises:
        其他物件儲存或資料庫的錯誤原樣往上丟（項目停在原來的狀態，之後再補搬）。
    """
    with database.transaction() as connection:
        state = find_upload_item_state(actor, connection, item_id, lock=True)
    if state is None or not state.declared:
        return StoreOutcome.GONE
    if state.released_at is not None:
        return StoreOutcome.RELEASED
    if state.stored_at is not None:
        discard_upload_tmp(object_store, prefix=prefix, item_id=item_id)
        return StoreOutcome.STORED
    owner_id = state.owner_id
    source = upload_tmp_key(item_id, prefix=prefix)
    target = stored_pdf_key(owner_id, item_id, prefix=prefix)
    missing = False
    try:
        object_store.copy(source, target)
    except ObjectNotFoundError:
        missing = True
    if missing:
        with database.transaction() as connection:
            state = find_upload_item_state(actor, connection, item_id, lock=True)
            if state is None:
                return StoreOutcome.GONE
            if state.released_at is not None:
                return StoreOutcome.RELEASED
            if state.stored_at is not None:
                return StoreOutcome.STORED
            _change_status_in(connection, actor, item_id, UploadStatus.EXPIRED)
        log.info("暫存檔不在、也還沒搬好，標成過期", upload_item_id=str(item_id))
        release_stored_pdf(
            database, object_store, prefix=prefix, owner_id=owner_id, object_id=item_id
        )
        return StoreOutcome.EXPIRED

    released = False
    with database.transaction() as connection:
        state = find_upload_item_state(actor, connection, item_id, lock=True)
        if state is None:
            return StoreOutcome.GONE
        if state.released_at is not None:
            released = True
        elif state.stored_at is None:
            update_upload_item_stored(connection, item_id)
    if released:
        release_stored_pdf(
            database, object_store, prefix=prefix, owner_id=owner_id, object_id=item_id
        )
        discard_upload_tmp(object_store, prefix=prefix, item_id=item_id)
        log.info("搬好時項目已經放掉，剛複製的那一份放掉", upload_item_id=str(item_id))
        return StoreOutcome.RELEASED
    discard_upload_tmp(object_store, prefix=prefix, item_id=item_id)
    log.info("勾了聲明的 PDF 已保存", upload_item_id=str(item_id))
    return StoreOutcome.STORED


# --- 辨認工作：讀 PDF 的前幾頁（Story 6.3、ADR-0013「辨認」、ADR-0078） ---------------------------

# 讀一份 PDF 的前幾頁：（物件儲存, 物件的鍵）→ 讀到的值（`adapters/pdf.SubprocessPdfHeadReader`）。
type ReadPdfHead = Callable[[ObjectStore, str], PdfHead]

_IDENTIFIABLE: Final = frozenset({UploadStatus.RECEIVED, UploadStatus.IDENTIFYING})


@dataclass(frozen=True)
class IdentifySetup:
    """辨認工作要的東西（worker 組）。"""

    config: UploadsConfig
    object_store: ObjectStore
    read_head: ReadPdfHead
    prefix: str


def identify_upload(
    actor: SystemViewer, database: Database, setup: IdentifySetup, item_id: uuid.UUID
) -> None:
    """辨認工作 `identify_upload(upload_item_id)`（這一輪做到讀前幾頁）：

    1. 項目不存在、已經放掉、不是 `received`／`identifying`：什麼都不做。之後每次改狀態都先鎖住
       重讀，讀檔期間被別人改掉（放掉、改成別的狀態）的安靜結束、不改。
    2. 勾了聲明而 `stored_at` 是空的：先補搬（`store_declared_upload`）；來源不在而沒搬好的標成
       `expired`、結束。已經搬好的再刪一次暫存檔（收檔時刪暫存之前當掉留下的）。
    3. `received` → `identifying`。
    4. 已經讀過（頁數有值）：沒勾聲明而暫存檔還沒刪的刪掉（刪不掉同樣丟例外），結束（重試或補排時
       不重讀）。
    5. 開子行程讀前幾頁（勾了聲明讀保存的那一份、沒勾讀暫存檔）。
       - 讀好了：存 DOI、標題、頁數；沒勾聲明的立刻刪暫存檔並記刪除時間（FR-49）。刪不掉就丟
         `UploadTmpNotDiscardedError`（工作層重試，重跑走第 4 點補刪）。狀態留在 `identifying`
         （拿 DOI 對論文是 6.4）。
       - 讀不了（損壞、超過記憶體或時間上限、輸出不對）：`identifying` → `failed`；勾了聲明的同一個
         交易先鎖住上傳者、檢查配額（「保存的 PDF」第 9 點），超過就改成 `over_quota` 並在交易之後
         放掉保存的那一份。讀檔失敗的暫存檔不刪（留給重試）。
       - 檔案不在：沒勾聲明的（暫存檔被清了）→ `expired`；勾了聲明的（保存的那一份不見了）→ 當成
         讀不了。

    PDF 的內文不寫日誌。物件儲存與資料庫的其他錯誤原樣往上丟（工作層重試）。
    """
    with database.transaction() as connection:
        item = find_upload_item(actor, connection, item_id)
        state = find_upload_item_state(actor, connection, item_id, lock=False)
    if item is None or state is None:
        log.info("辨認：項目不存在", upload_item_id=str(item_id))
        return
    if state.released_at is not None or state.status not in _IDENTIFIABLE:
        log.info("辨認：項目不在辨認的狀態，不做", upload_item_id=str(item_id), status=state.status)
        return
    store = setup.object_store
    prefix = setup.prefix
    if state.declared:
        if state.stored_at is None:
            outcome = store_declared_upload(actor, database, store, prefix=prefix, item_id=item_id)
            if outcome is not StoreOutcome.STORED:
                log.info("辨認：補搬沒成", upload_item_id=str(item_id), outcome=outcome.value)
                return
        else:
            discard_upload_tmp(store, prefix=prefix, item_id=item_id)
    if state.status is UploadStatus.RECEIVED:
        with database.transaction() as connection:
            changed = _change_if_still(
                connection, actor, item_id, {UploadStatus.RECEIVED}, UploadStatus.IDENTIFYING
            )
        if changed is None:
            log.info("辨認：項目已經被改掉，不做", upload_item_id=str(item_id))
            return
    if item.page_count is not None:
        if not state.declared and item.tmp_deleted_at is None:
            _discard_undeclared_tmp(database, store, prefix=prefix, item_id=item_id)
        log.info("辨認：已經讀過", upload_item_id=str(item_id))
        return

    key = (
        stored_pdf_key(item.owner_id, item_id, prefix=prefix)
        if state.declared
        else upload_tmp_key(item_id, prefix=prefix)
    )
    failure: PdfReadFailure | None = None
    detail: PdfMemoryGuard | None = None
    head: PdfHead | None = None
    try:
        head = setup.read_head(store, key)
    except ObjectNotFoundError:
        if not state.declared:
            _expire_unread(database, actor, item_id)
            return
        failure = PdfReadFailure.UNREADABLE
    except PdfReadError as exc:
        failure, detail = exc.reason, exc.detail
    if head is None:
        assert failure is not None
        _fail_reading(
            database, actor, setup, item, declared=state.declared, reason=failure, detail=detail
        )
        return
    with database.transaction() as connection:
        current = find_upload_item_state(actor, connection, item_id, lock=True)
        written = (
            current is not None
            and current.released_at is None
            and current.status is UploadStatus.IDENTIFYING
            and update_upload_item_reading(
                connection, item_id, doi=head.doi, title=head.title, page_count=head.page_count
            )
        )
    if not written:
        # 讀檔期間被放掉、改成別的狀態（或另一次已經寫好）：不動；暫存檔由 6.6 的清理收拾。
        log.info("辨認：讀好了，但項目已經被改掉，不寫", upload_item_id=str(item_id))
        return
    log.info(
        "辨認：讀好了",
        upload_item_id=str(item_id),
        page_count=head.page_count,
        has_doi=head.doi is not None,
        has_title=head.title is not None,
    )
    if not state.declared:
        _discard_undeclared_tmp(database, store, prefix=prefix, item_id=item_id)


def _discard_undeclared_tmp(
    database: Database, store: ObjectStore, *, prefix: str, item_id: uuid.UUID
) -> None:
    """沒勾聲明的暫存檔：刪掉、刪成功才記刪除時間（ADR-0013「三道防線」第 1 道、FR-49）。

    Raises:
        UploadTmpNotDiscardedError: 刪不掉（工作層重試）。
    """
    if not discard_upload_tmp(store, prefix=prefix, item_id=item_id):
        raise UploadTmpNotDiscardedError(item_id)
    with database.transaction() as connection:
        update_upload_item_tmp_deleted(connection, item_id)
    log.info("沒勾聲明的暫存檔已刪除", upload_item_id=str(item_id))


def _change_if_still(
    connection: DbConnection,
    actor: Viewer,
    item_id: uuid.UUID,
    expected: set[UploadStatus],
    target: UploadStatus,
) -> UploadItemState | None:
    """在呼叫端的交易裡鎖住重讀：還在 `expected` 的狀態、還沒放掉才改成 `target`；否則回 None、
    不改（讀檔期間被別人改掉的，安靜結束）。"""
    state = find_upload_item_state(actor, connection, item_id, lock=True)
    if state is None or state.released_at is not None or state.status not in expected:
        return None
    changed = update_upload_item_status(connection, state, target)
    if changed is None:
        raise UploadItemChangedError
    return changed


def _expire_unread(database: Database, actor: SystemViewer, item_id: uuid.UUID) -> None:
    """沒勾聲明、暫存檔已經不在（還沒讀就被清了）：`identifying` → `expired`（已經被改掉的
    不動）。"""
    with database.transaction() as connection:
        changed = _change_if_still(
            connection, actor, item_id, {UploadStatus.IDENTIFYING}, UploadStatus.EXPIRED
        )
    if changed is not None:
        log.info("辨認：暫存檔已經不在，標成過期", upload_item_id=str(item_id))


def _fail_reading(
    database: Database,
    actor: SystemViewer,
    setup: IdentifySetup,
    item: UploadItem,
    *,
    declared: bool,
    reason: PdfReadFailure,
    detail: PdfMemoryGuard | None,
) -> None:
    """讀不了：`failed`；勾了聲明的先檢查配額（第 9 點），超過改 `over_quota` 並放掉保存的
    那一份。讀檔期間項目被別人改掉（不是 `identifying` 或已經放掉）的不動。"""
    target = UploadStatus.FAILED
    with database.transaction() as connection:
        if declared:
            Database.transaction_lock(connection, upload_owner_lock_key(item.owner_id))
            usage = count_upload_quota(actor, connection, owner_id=item.owner_id)
            if not counted_quota_allows(usage, item.size_bytes, setup.config):
                target = UploadStatus.OVER_QUOTA
        changed = _change_if_still(connection, actor, item.id, {UploadStatus.IDENTIFYING}, target)
    log.info(
        "辨認：讀不了",
        upload_item_id=str(item.id),
        reason=reason.value,
        detail=detail.value if detail is not None else None,
        status=target.value if changed is not None else None,
    )
    if changed is not None and target is UploadStatus.OVER_QUOTA:
        release_stored_pdf(
            database,
            setup.object_store,
            prefix=setup.prefix,
            owner_id=item.owner_id,
            object_id=item.id,
        )


# --- 辨認工作讀完之後排入對論文（Story 6.4） ------------------------------------------------------


def identify_and_queue_match(
    actor: SystemViewer,
    database: Database,
    setup: IdentifySetup,
    enqueue: Enqueue,
    item_id: uuid.UUID,
) -> bool:
    """`identify_upload` 工作的全部：先 `identify_upload`（只讀檔，讀完停在 `identifying`），
    再看這一項：還沒放掉、是 `identifying`、頁數有值（讀過了）就排入 `match_upload`，回有沒有排
    （同一項還在排隊算沒排）。

    sweep 補排停在 `identifying` 太久的項目也走這裡：已經讀過的不重讀、直接排對論文；還沒讀的照常
    讀。`match_upload` 已經在排隊時排隊鎖擋住、不多排一筆。

    Raises:
        排入失敗或資料庫的錯誤原樣往上丟（工作層重試：重跑時已經讀過、不重讀，只再排一次）。
    """
    identify_upload(actor, database, setup, item_id)
    with database.transaction() as connection:
        item = find_upload_item(actor, connection, item_id)
    if (
        item is None
        or item.released_at is not None
        or item.status is not UploadStatus.IDENTIFYING
        or item.page_count is None
    ):
        return False
    return enqueue(MATCH_UPLOAD, {"upload_item_id": item_id})


# --- 對論文（Story 6.4、ADR-0013「辨認」第 3～5 點、「同一篇的第二份 PDF」、「2026-12-17 補」）---

# 用 DOI 查外部：收正規化後的 DOI，回四種結果之一（`services/doi_lookup.lookup_paper_by_doi` 綁好
# 物件儲存、兩個來源與額度）。**只送 DOI**：PDF 的內文、檔名、讀出的標題都不送外部（FR-13）。
type LookupDoi = Callable[[str], DoiLookupResult]


@dataclass(frozen=True)
class MatchSetup:
    """對論文要的東西（worker 組）。`open_lookup` 要查外部時才呼叫：建這一個工作自己的 OpenAlex 與
    Crossref adapter（不做成 worker 常駐的物件：adapter 會記住對方要求的「最早可以再送的時間」），
    離開時關掉。`journal_names` 是追蹤期刊的名稱（標題等於期刊名的不比對）。

    `enqueue`：外部查到、寫進資料庫而對到論文之後，交易完成才排入 `process_imported_paper`
    （Story 6.4c；見 `match_upload` 第 5 點）。None 時不排（worker 一定帶；舊的測試沒帶）。"""

    config: UploadsConfig
    object_store: ObjectStore
    prefix: str
    open_lookup: Callable[[], AbstractContextManager[LookupDoi]]
    scope: ScopeSettings
    exclusion_rules: ExclusionRulesConfig
    journal_names: frozenset[str]
    clock: Callable[[], datetime]
    enqueue: Enqueue | None = None


class MatchOutcome(StrEnum):
    """`match_upload` 的結果（只寫日誌與給測試看；不透露論文本來在不在資料庫）。"""

    MATCHED = "matched"
    DUPLICATE = "duplicate"
    REPLACE_CONFIRM = "replace_confirm"
    NEEDS_CONFIRM = "needs_confirm"
    NEEDS_MANUAL = "needs_manual"
    MISMATCH_CONFIRM = "mismatch_confirm"
    OVER_QUOTA = "over_quota"
    LOOKUP_DEFERRED = "lookup_deferred"
    SKIPPED = "skipped"  # 不存在、已經放掉、不在對論文的狀態、還沒讀過，或處理期間被別人改掉


class _PlanKind(StrEnum):
    KNOWN = "known"  # 上傳者看得到的論文（DOI 在資料庫裡）
    WRITE = "write"  # 外部查到、要寫入（或對到同一篇）的
    CONFIRM = "confirm"  # 標題比對有候選
    MANUAL = "manual"
    DEFER = "defer"
    TARGET = "target"  # 論文頁上傳：只和批次的目標論文比（Story 6.5b）


@dataclass(frozen=True)
class _Plan:
    kind: _PlanKind
    paper_id: uuid.UUID | None = None
    paper: ParsedPaper | None = None
    reason: ManualReason | None = None
    by_doi: bool = False


_MATCHABLE: Final = frozenset({UploadStatus.IDENTIFYING, UploadStatus.LOOKUP_DEFERRED})
# 稽核事件：上傳批次勾了分享而把論文設成全實驗室看得到（誰分享的只記在這裡，Kevin 決定 6）。
SHARE_UPLOAD_PAPER_ACTION: Final = "share_upload_paper"


def match_upload(
    actor: SystemViewer,
    database: Database,
    setup: MatchSetup,
    item_id: uuid.UUID,
    *,
    final_attempt: bool = True,
) -> MatchOutcome:
    """對論文工作 `match_upload(upload_item_id)`（Story 6.4）。

    1. 只處理還沒放掉、頁數有值的 `identifying` 與 `lookup_deferred`（先改回 `identifying`）；其他
       安靜結束（`SKIPPED`）。例外：勾了聲明、已經是 `over_quota`／`duplicate` 的（上一次交易完成、
       放掉保存的那一份之前當掉或刪除出錯），先冪等地再放一次（`release_stored_pdf`：還有人要就不刪、
       已經不在不算錯）再 `SKIPPED`。
    2. 決定怎麼對（交易外；外部查詢不連著資料庫交易）：
       - 有 DOI：用上傳者的 `MemberViewer` 查資料庫 → 有就是那一篇（不重查外部、不覆寫書目）；沒有、
         而從收下算起還沒超過 `lookup_give_up_hours`，就問外部（`open_lookup`，只送 DOI）：找到的照
         排除規則／收錄過濾是非研究文章 → 手動處理（`non_research`，不寫論文）；否則要寫入。兩邊都
         沒有 → 用標題比對。暫時查不了、額度用完 → `lookup_deferred`。
       - 沒有 DOI（或外部放棄了）：標題能比對（`usable_match_title`）就用上傳者的身分找最像的一篇，
         有就 `needs_confirm`，沒有就手動處理（`not_found`）。
    3. 一個交易寫結果，鎖的順序固定：**上傳者的配額鎖 → 上傳項目那一列 → 論文**
       （`upsert_by_external_id` 用 `FOR UPDATE`、`find_paper_excluded_reason` 用
       `FOR NO KEY UPDATE` 鎖論文）。和收檔、`identify_upload`、每週更新、移出文獻庫同時跑都只會等、
       不會互等成死結（每週更新一個交易鎖很多篇，但不拿前兩把鎖）；和同一位成員「加入文獻庫」
       「復原」同一篇也不會（論文那把鎖不擋外鍵檢查；`upsert_by_external_id` 寫既有論文的那條路
       例外，見 ADR-0013「2026-12-17 補」第 9 點）。鎖住之後項目已經不是 `identifying` 或已經放掉
       就什麼都不寫。要寫入的用 `upsert_by_external_id`（`origin=import`），包在保存點裡：這次
       **新建**的論文、而這一份勾了聲明又放不進配額時，退回保存點（不留沒有人要的私人論文），只改成
       `over_quota`；回「識別碼分屬兩篇」「同一種識別碼對不上」時什麼都沒寫，項目手動處理
       （`identifier_conflict`）。對到的論文是被排除的非研究文章 → 手動處理（`non_research`）。
       其他照 `settle_upload_match`。
    4. 交易完成之後：`over_quota`、`duplicate` 用 `release_stored_pdf` 放掉這一份（勾了聲明才有）。
    5. 交易完成之後、第 4 點放掉之前（Story 6.4c）：第 3 點「要寫入的」那一條路對到了論文（項目
       記了論文：`matched`、`duplicate`、`replace_confirm`），而那篇不是手填書目（交易裡讀
       `origin`），就排入 `process_imported_paper(upload_item_id)`，用互動呼叫做 AI（放掉出錯時
       例外往上丟，排在它前面才不會漏排）。資料庫裡上傳者本來就看得到的
       那一條路（`KNOWN`）不排：那些由每週更新處理。「要寫入的」包含新建的與別人私下匯入過的那一篇
       （`upsert` 回 `updated`／`stale`）——兩種都排，日誌才分不出「之前有沒有人匯入過」；後者通常
       已經做完，工作裡被 `should_run` 略過、不付錢。排入失敗只記警告、不丟例外（項目已經對到；
       重跑這個工作會 `SKIPPED`，排不回來），由每週更新的 Batch 規劃補。

    論文頁上傳（批次帶目標論文，Story 6.5b）：第 2 點整個不做（不查外部、不列候選、不新建論文，所以
    不會變成 `lookup_deferred`、`needs_confirm`）；第 3 點的交易裡只和那一篇比（`_match_target`）。

    中間任何一步丟例外：整個交易一起退回，所以重跑的結果一樣（不會多一篇論文、多一筆文獻庫、多一份
    `pdf_file`），例外原樣往上丟。`final_attempt`（工作層傳：這次是不是最後一次重試）為假時項目
    留在 `identifying`（還在處理中，等工作層重試）；為真（預設）時盡力把它移出 `identifying`：從
    收下算起還沒滿 `lookup_give_up_hours` → `lookup_deferred`（sweep 一小時後再排）；已經滿了
    （外部不會再問，剩下的錯在資料庫或物件儲存這一側）→ 照 `_to_manual` 收尾成 `needs_manual`
    （`not_found`；勾了聲明而放不進配額的是 `over_quota`，交易之後放掉），不再每小時重排、佔著
    寬限。這一步自己也出錯時留在 `identifying`，由 sweep 的 `identifying` 那一條補排。

    日誌只有項目 ID、結果、原因代碼與相似度的區間，不帶 DOI、標題、檔名、論文 ID，也不分「本來就在
    資料庫」與「剛寫入」（不透露有沒有人先匯入過）；`upsert_by_external_id` 發現識別碼衝突時那兩行
    帶 DOI 與論文 ID 的警告也關掉（`log_identifiers=False`）。
    """
    with database.transaction() as connection:
        item = find_upload_item(actor, connection, item_id)
        batch = None if item is None else find_upload_batch(actor, connection, item.batch_id)
    if (
        item is None
        or batch is None
        or item.released_at is not None
        or item.status not in _MATCHABLE
        or item.page_count is None
    ):
        if item is not None and batch is not None:
            _release_again_if_settled(database, setup, item, batch)
        log.info("對論文：項目不在對論文的狀態，不做", upload_item_id=str(item_id))
        return MatchOutcome.SKIPPED
    if item.status is UploadStatus.LOOKUP_DEFERRED:
        with database.transaction() as connection:
            changed = _change_if_still(
                connection,
                actor,
                item_id,
                {UploadStatus.LOOKUP_DEFERRED},
                UploadStatus.IDENTIFYING,
            )
        if changed is None:
            log.info("對論文：項目已經被改掉，不做", upload_item_id=str(item_id))
            return MatchOutcome.SKIPPED
    try:
        if batch.target_paper_id is not None:
            plan = _Plan(_PlanKind.TARGET, paper_id=batch.target_paper_id)
        else:
            plan = _plan_match(database, setup, item)
        outcome = _apply_match(actor, database, setup, item, batch, plan)
    except Exception:
        if final_attempt:
            _leave_identifying_after_error(database, actor, setup, item, batch)
        raise
    log.info("對論文", upload_item_id=str(item_id), outcome=outcome.value)
    return outcome


def _release_again_if_settled(
    database: Database, setup: MatchSetup, item: UploadItem, batch: UploadBatch
) -> None:
    """重跑遇到已經是 `over_quota`／`duplicate`、勾了聲明而保存過的項目：交易完成之後放掉保存的那一
    份這一步可能沒做完（當掉、物件儲存出錯），再放一次。`release_stored_pdf` 先看「還有人要」（還有
    `pdf_file` 指著就不刪）；物件已經不在，刪除也不算錯，所以重跑幾次都一樣。物件儲存再出錯就原樣
    往上丟（工作層重試）。"""
    if (
        batch.declared
        and item.stored_at is not None
        and item.status in (UploadStatus.OVER_QUOTA, UploadStatus.DUPLICATE)
    ):
        release_stored_pdf(
            database,
            setup.object_store,
            prefix=setup.prefix,
            owner_id=item.owner_id,
            object_id=item.id,
        )


def _leave_identifying_after_error(
    database: Database,
    actor: SystemViewer,
    setup: MatchSetup,
    item: UploadItem,
    batch: UploadBatch,
) -> None:
    """最後一次重試也出錯時把項目移出 `identifying`（見 `match_upload` 最後一段）：還沒滿放棄外部的
    時間 → `lookup_deferred`；滿了 → `needs_manual`（`not_found`）或 `over_quota`（交易之後放掉）。
    都只走既有轉換表的邊（`identifying` → `lookup_deferred`／`needs_manual`／`over_quota`）。這一步
    自己出錯只記警告（項目留在 `identifying`，由 sweep 的那一條補排）。論文頁上傳的項目（批次帶
    目標）不問外部、不會進 `lookup_deferred`（Story 6.5b）：照「滿了」那一條收尾。"""
    give_up = timedelta(hours=setup.config.lookup_give_up_hours)
    gave_up = batch.target_paper_id is not None or setup.clock() - item.created_at >= give_up
    target: UploadStatus | None = None
    error_type: str | None = None
    try:
        with database.transaction() as connection:
            if not gave_up:
                _change_if_still(
                    connection,
                    actor,
                    item.id,
                    {UploadStatus.IDENTIFYING},
                    UploadStatus.LOOKUP_DEFERRED,
                )
            else:
                Database.transaction_lock(connection, upload_owner_lock_key(item.owner_id))
                state = find_upload_item_state(actor, connection, item.id, lock=True)
                if (
                    state is not None
                    and state.released_at is None
                    and state.status is UploadStatus.IDENTIFYING
                ):
                    target = _to_manual(
                        connection, actor, state, item, ManualReason.NOT_FOUND, setup.config
                    )
    except Exception as exc:
        error_type = type(exc).__name__
    if error_type is not None:
        log.warning(
            "對論文：出錯之後沒能移出處理中", upload_item_id=str(item.id), error_type=error_type
        )
        return
    if target is not None:
        log.info(
            "對論文：放棄外部之後還是出錯，改成手動處理",
            upload_item_id=str(item.id),
            outcome=target.value,
        )
        if batch.declared and target is UploadStatus.OVER_QUOTA:
            _release_quietly(database, setup, item)


def _release_quietly(database: Database, setup: MatchSetup, item: UploadItem) -> None:
    # 出錯的收尾裡放掉保存的那一份：再出錯只記警告（原本的例外照樣往上丟）。這裡是最後一次重試，
    # 工作層不會再跑；只有之後又被排一次（例如手動排入）才由 `_release_again_if_settled` 補放，否則
    # 物件留到 6.6 的 `pdf/` 補刪（ADR-0013「保存的 PDF」第 6 點；已知限制）。同一個結果的另外兩種：
    # 交易完成之後、放掉之前行程不在了；最後一次重試時，一般那條路的交易完成（`over_quota`／
    # `duplicate`）之後放掉出錯——例外往上丟，`_leave_identifying_after_error` 看到已經不是
    # `identifying` 就什麼都不做，工作也不會再跑。
    try:
        release_stored_pdf(
            database,
            setup.object_store,
            prefix=setup.prefix,
            owner_id=item.owner_id,
            object_id=item.id,
        )
    except Exception as exc:
        log.warning(
            "對論文：出錯的收尾沒能放掉保存的 PDF",
            upload_item_id=str(item.id),
            error_type=type(exc).__name__,
        )


def _owner_viewer(item: UploadItem) -> MemberViewer:
    # 比對一律用上傳者的身分（ADR-0013「辨認」第 3 點、ADR-0002）；可見條件不看管理者。
    return MemberViewer(member_id=item.owner_id, is_admin=False)


def _plan_match(database: Database, setup: MatchSetup, item: UploadItem) -> _Plan:
    """決定怎麼對（見 `match_upload` 第 2 點）。外部查詢不在資料庫交易裡。"""
    owner = _owner_viewer(item)
    doi = item.doi
    if doi is not None:
        with database.transaction() as connection:
            known = find_paper_ids_by_dois(owner, connection, [doi]).get(doi)
        if known is not None:
            return _Plan(_PlanKind.KNOWN, paper_id=known, by_doi=True)
        give_up = timedelta(hours=setup.config.lookup_give_up_hours)
        if setup.clock() - item.created_at < give_up:
            with setup.open_lookup() as lookup:
                result = lookup(doi)
            if result.outcome in (DoiLookupOutcome.UNAVAILABLE, DoiLookupOutcome.QUOTA_EXHAUSTED):
                return _Plan(_PlanKind.DEFER)
            if result.outcome is DoiLookupOutcome.FOUND:
                assert result.paper is not None
                if _is_non_research(result.paper, setup):
                    return _Plan(_PlanKind.MANUAL, reason=ManualReason.NON_RESEARCH)
                return _Plan(_PlanKind.WRITE, paper=result.paper, by_doi=True)
    title = usable_match_title(item.title, setup.config, journal_names=setup.journal_names)
    if title is None:
        return _Plan(_PlanKind.MANUAL, reason=ManualReason.NOT_FOUND)
    with database.transaction() as connection:
        candidate = find_title_candidate(
            owner, connection, title, min_similarity=setup.config.title_match_min_similarity
        )
    if candidate is None:
        return _Plan(_PlanKind.MANUAL, reason=ManualReason.NOT_FOUND)
    return _Plan(_PlanKind.CONFIRM)


def _is_non_research(paper: ParsedPaper, setup: MatchSetup) -> bool:
    """外部查到的這一篇是不是非研究文章（Kevin 決定 7）：符合排除規則（`exclusion_rules`，看標題），
    或是 OpenAlex 的資料、會落在追蹤範圍內、而文章類型不是收錄過濾收的（article／review；例如
    `paratext`）。收錄過濾是「追蹤期刊收哪些」的規則，範圍外的論文不套（書的章節、預印本照收）；
    Crossref 的類型是另一套字串（`journal-article`），不套（ADR-0013「2026-12-17 補」）。"""
    if exclusion_reason(paper, setup.exclusion_rules) is not None:
        return True
    if paper.source != "openalex":
        return False
    dois = () if paper.doi is None else (paper.doi,)
    in_scope = is_in_scope_for_dois(paper.journal_issn_l, paper.publication_year, setup.scope, dois)
    return in_scope and paper.work_type not in COLLECTED_WORK_TYPES


def _apply_match(
    actor: SystemViewer,
    database: Database,
    setup: MatchSetup,
    item: UploadItem,
    batch: UploadBatch,
    plan: _Plan,
) -> MatchOutcome:
    """一個交易寫結果（見 `match_upload` 第 3、4 點）。"""
    target: UploadStatus | None = None
    band: str | None = None
    queue_ai = False
    with database.transaction() as connection:
        Database.transaction_lock(connection, upload_owner_lock_key(item.owner_id))
        state = find_upload_item_state(actor, connection, item.id, lock=True)
        if (
            state is None
            or state.released_at is not None
            or state.status is not UploadStatus.IDENTIFYING
        ):
            return MatchOutcome.SKIPPED
        match plan.kind:
            case _PlanKind.DEFER:
                target = _change_locked(connection, state, UploadStatus.LOOKUP_DEFERRED)
            case _PlanKind.CONFIRM:
                target = _change_locked(connection, state, UploadStatus.NEEDS_CONFIRM)
            case _PlanKind.MANUAL:
                assert plan.reason is not None
                target = _to_manual(connection, actor, state, item, plan.reason, setup.config)
            case _PlanKind.TARGET:
                target = _match_target(actor, connection, setup, state, item, batch)
            case _PlanKind.KNOWN | _PlanKind.WRITE:
                target, band = _match_paper(actor, connection, setup, state, item, batch, plan)
                if plan.kind is _PlanKind.WRITE and target in _WITH_PAPER:
                    queue_ai = _needs_imported_paper_ai(actor, connection, item.id)
    if band is not None:
        # DOI 對到之後 PDF 讀出的標題差很多（可能讀到參考文獻的 DOI）：照樣算對到，只記區間。
        log.info("對論文：DOI 對到，標題相似度", upload_item_id=str(item.id), band=band)
    assert target is not None
    if queue_ai:
        # 先排 AI 再放掉 PDF（`duplicate`）：放掉那一步出錯時例外往上丟、工作重跑會 `SKIPPED`，
        # 排在後面就再也排不到（審查後 K3）。排入失敗只記警告，不擋後面的放掉。
        _queue_imported_paper_ai(setup, item.id)
    if batch.declared and target in (UploadStatus.OVER_QUOTA, UploadStatus.DUPLICATE):
        release_stored_pdf(
            database,
            setup.object_store,
            prefix=setup.prefix,
            owner_id=item.owner_id,
            object_id=item.id,
        )
    return MatchOutcome(target.value)


# 項目記了論文的三種結果（0032 的 CHECK）。
_WITH_PAPER: Final = frozenset(
    {UploadStatus.MATCHED, UploadStatus.DUPLICATE, UploadStatus.REPLACE_CONFIRM}
)


def _needs_imported_paper_ai(
    actor: SystemViewer, connection: DbConnection, item_id: uuid.UUID
) -> bool:
    """（`_apply_match` 的交易裡）這一項記的論文要不要排 `process_imported_paper`：手填書目不排
    （`plan_for` 不做 AI；手填書目在 6.5a 才會出現，這裡先守住）。"""
    recorded = find_upload_item(actor, connection, item_id)
    if recorded is None or recorded.paper_id is None:
        return False
    facts = find_paper_processing_facts(actor, connection, recorded.paper_id)
    return facts is not None and PaperOrigin(facts.origin) is not PaperOrigin.MANUAL


def _queue_imported_paper_ai(setup: MatchSetup, item_id: uuid.UUID) -> None:
    """交易完成之後排入 `process_imported_paper`；失敗只記警告（見 `match_upload` 第 5 點）。"""
    if setup.enqueue is None:
        return
    error_type: str | None = None
    try:
        setup.enqueue(PROCESS_IMPORTED_PAPER, {"upload_item_id": item_id})
    except Exception as exc:
        error_type = type(exc).__name__
    if error_type is not None:
        log.warning(
            "對論文：排入 AI 處理失敗，留給每週更新",
            upload_item_id=str(item_id),
            error_type=error_type,
        )


def _match_paper(
    actor: SystemViewer,
    connection: DbConnection,
    setup: MatchSetup,
    state: UploadItemState,
    item: UploadItem,
    batch: UploadBatch,
    plan: _Plan,
) -> tuple[UploadStatus, str | None]:
    """DOI 對到（`KNOWN`）或外部查到要寫入（`WRITE`）的那一篇：在 `_apply_match` 的交易裡寫結果，回
    （改成的狀態、標題相似度的區間或 None）。"""
    if plan.kind is _PlanKind.WRITE:
        assert plan.paper is not None
        return _write_and_settle(actor, connection, setup, state, item, batch, plan)
    return _settle_found(actor, connection, setup, state, item, batch, plan, plan.paper_id)


def _settle_found(
    actor: SystemViewer,
    connection: DbConnection,
    setup: MatchSetup,
    state: UploadItemState,
    item: UploadItem,
    batch: UploadBatch,
    plan: _Plan,
    paper_id: uuid.UUID | None,
) -> tuple[UploadStatus, str | None]:
    """對到 `paper_id` 那一篇之後的結算（None＝識別碼衝突，改手動處理）。"""
    if paper_id is None:
        reason = ManualReason.IDENTIFIER_CONFLICT
        return _to_manual(connection, actor, state, item, reason, setup.config), None
    exists, excluded = find_paper_excluded_reason(actor, connection, paper_id, lock=True)
    if not exists or excluded is not None:
        reason = ManualReason.NON_RESEARCH if exists else ManualReason.NOT_FOUND
        return _to_manual(connection, actor, state, item, reason, setup.config), None
    target = settle_upload_match(
        actor,
        connection,
        state=state,
        item=item,
        batch=batch,
        paper_id=paper_id,
        config=setup.config,
    )
    if not plan.by_doi or item.title is None or target is UploadStatus.OVER_QUOTA:
        return target, None
    score = find_paper_title_similarity(actor, connection, paper_id, item.title)
    return target, title_similarity_band(score)


def _match_target(
    actor: SystemViewer,
    connection: DbConnection,
    setup: MatchSetup,
    state: UploadItemState,
    item: UploadItem,
    batch: UploadBatch,
) -> UploadStatus:
    """論文頁上傳（Story 6.5b）：在 `_apply_match` 的交易裡（已經拿了配額鎖、鎖住項目）只和批次的
    目標論文比，回改成的狀態。

    1. 鎖住那篇（`FOR NO KEY UPDATE`），用上傳者本人的身分再看一次：不在或看不到了 → `needs_manual`
       （`not_found`）；被排除了 → `needs_manual`（`non_research`）。不放上去（看不到的那種不透露
       原因）。
    2. 是不是那一篇（`fits_target`，Kevin 決定 6）：兩邊都有 DOI 比 DOI；否則比標題（門檻同標題
       候選，太短、太通用不比 → 直接放）。
    3. 是 → `settle_upload_match`（`matched`／`duplicate`／`replace_confirm`／`over_quota`）。不是 →
       `mismatch_confirm`：這一刻從還沒算的變成算進配額的，放不進就 `over_quota`（交易之後放掉）。
    """
    paper_id = batch.target_paper_id
    assert paper_id is not None
    exists, _reason = find_paper_excluded_reason(actor, connection, paper_id, lock=True)
    target = find_upload_target(_owner_viewer(item), connection, paper_id) if exists else None
    if target is None or target.excluded:
        reason = ManualReason.NOT_FOUND if target is None else ManualReason.NON_RESEARCH
        return _to_manual(connection, actor, state, item, reason, setup.config)
    usable = usable_match_title(item.title, setup.config, journal_names=setup.journal_names)
    score: float | None = None
    if usable is not None and not (item.doi is not None and target.dois):
        score = find_paper_title_similarity(actor, connection, paper_id, usable)
    fits = fits_target(
        item_doi=item.doi,
        target_dois=target.dois,
        usable_title=usable,
        title_score=score,
        min_similarity=setup.config.title_match_min_similarity,
    )
    if fits:
        return settle_upload_match(
            actor,
            connection,
            state=state,
            item=item,
            batch=batch,
            paper_id=paper_id,
            config=setup.config,
        )
    if not _counted_now(connection, actor, state, item, setup.config):
        return _change_locked(connection, state, UploadStatus.OVER_QUOTA)
    return _change_locked(connection, state, UploadStatus.MISMATCH_CONFIRM)


class UploadPaperUnusableError(Exception):
    """`settle_upload_match` 要放上去的論文不在、或是被排除的非研究文章（呼叫端應該先擋下；這是第二
    道）。訊息不帶論文 ID。"""


class _OverQuotaWriteError(Exception):
    """外部查到的那一篇寫進去之後，結果是 `over_quota`：丟它讓保存點退回（`_write_and_settle` 自己
    接住）。"""


def _write_and_settle(
    actor: SystemViewer,
    connection: DbConnection,
    setup: MatchSetup,
    state: UploadItemState,
    item: UploadItem,
    batch: UploadBatch,
    plan: _Plan,
) -> tuple[UploadStatus, str | None]:
    """外部查到的那一篇寫進去（`upsert_by_external_id`，`origin=import`）再結算，**整段包在保存點
    裡**：結果是 `over_quota`（勾了聲明、放不進配額；`settle_upload_match` 或 `_to_manual` 判的，
    和不寫入時同一個檢查）時退回保存點，再把項目改成 `over_quota`——**新建的、更新既有的都不留**
    （Opus 確認低 3 (a)）：論文表一列、一個欄位都不變（含全實驗室看得到的旗標、追蹤範圍、書目、
    `updated_at`），不留一篇沒有人的文獻庫指著的私人論文（`radar backup --shared-only` 會因它
    被拒絕），超額的上傳者也不會因為外部的新資料讓別人私下匯入的那一篇變成全實驗室看得到而看出
    「之前有人匯入過」。沒超額時照 `upsert_by_external_id` 的規則寫（和每週更新同一條路）。

    保存點退回時，裡面拿的論文列鎖一起放掉；項目那一列的鎖是保存點之前拿的，還在。"""
    assert plan.paper is not None
    try:
        with Database.savepoint(connection):
            written = upsert_by_external_id(
                connection,
                plan.paper,
                origin=PaperOrigin.IMPORT,
                excluded_reason=None,
                scope=setup.scope,
                # repo 那兩行警告帶 DOI 與論文 ID（看得出有人私下匯入過）：這條路不記，改由
                # 下面記一行只有上傳項目 ID 與原因代碼的。
                log_identifiers=False,
            )
            paper_id: uuid.UUID | None = written.paper_id
            if written.outcome in (
                UpsertOutcome.IDENTIFIERS_SPLIT,
                UpsertOutcome.SAME_SCHEME_MISMATCH,
            ):
                log.warning(
                    "對論文：識別碼對不上既有的論文，改成手動處理",
                    upload_item_id=str(item.id),
                    reason=ManualReason.IDENTIFIER_CONFLICT.value,
                )
                paper_id = None
            result = _settle_found(actor, connection, setup, state, item, batch, plan, paper_id)
            if result[0] is UploadStatus.OVER_QUOTA:
                raise _OverQuotaWriteError
    except _OverQuotaWriteError:
        # 保存點退回之後項目回到鎖住時的樣子（`state`），從那裡改成 `over_quota`。
        return _change_locked(connection, state, UploadStatus.OVER_QUOTA), None
    return result


def _change_locked(
    connection: DbConnection, state: UploadItemState, target: UploadStatus
) -> UploadStatus:
    """`state` 是同一個交易裡鎖住重讀的值；改成 `target`。"""
    if update_upload_item_status(connection, state, target) is None:
        raise UploadItemChangedError
    return target


def _counted_now(
    connection: DbConnection,
    actor: Viewer,
    state: UploadItemState,
    item: UploadItem,
    config: UploadsConfig,
) -> bool:
    """這一項要從「還沒算的」變成「算進配額的」時的準確檢查（ADR-0013「保存的 PDF」第 9 點）：沒勾
    聲明的不檢查；本來就算進配額的（交接）不檢查、不加；否則「已經算的＋這一份」不超過配額。呼叫端
    已經拿了上傳者的配額鎖。"""
    if not state.declared or state.status not in PENDING_STATUSES:
        return True
    usage = count_upload_quota(actor, connection, owner_id=item.owner_id)
    return counted_quota_allows(usage, item.size_bytes, config)


def _to_manual(
    connection: DbConnection,
    actor: Viewer,
    state: UploadItemState,
    item: UploadItem,
    reason: ManualReason,
    config: UploadsConfig,
) -> UploadStatus:
    """改成 `needs_manual` 並記原因；勾了聲明而放不進配額的改成 `over_quota`（交易之後放掉）。不記
    論文（被排除的那一篇也不記：可能是上傳者看不到的）。"""
    if not _counted_now(connection, actor, state, item, config):
        return _change_locked(connection, state, UploadStatus.OVER_QUOTA)
    _record_outcome(connection, item.id, paper_id=None, manual_reason=reason)
    return _change_locked(connection, state, UploadStatus.NEEDS_MANUAL)


def _record_outcome(
    connection: DbConnection,
    item_id: uuid.UUID,
    *,
    paper_id: uuid.UUID | None,
    manual_reason: ManualReason | None,
) -> None:
    """記下對到的論文與原因；改不到那一列（已經放掉）就丟 `UploadItemChangedError`（和改狀態一樣，
    交易由呼叫端退回）。"""
    if not update_upload_item_outcome(
        connection, item_id, paper_id=paper_id, manual_reason=manual_reason
    ):
        raise UploadItemChangedError


def settle_upload_match(
    actor: Viewer,
    connection: DbConnection,
    *,
    state: UploadItemState,
    item: UploadItem,
    batch: UploadBatch,
    paper_id: uuid.UUID,
    config: UploadsConfig,
) -> UploadStatus:
    """**項目對到論文、要變成 `matched` 的那一刻**（ADR-0013「同一篇的第二份 PDF」第 1 點、「保存的
    PDF」第 9 點、Story 6.4 驗收條件；6.5 的「是這一篇」「存檔」也用這一個）。回改成的狀態。

    呼叫端要先在**同一個交易**裡依序拿：上傳者的配額鎖（`upload_owner_lock_key`）→ 鎖住這一列重讀
    （`state`）；論文已經確認存在、沒有被排除（鎖住或剛寫入）。這裡再鎖一次論文
    （`find_paper_excluded_reason`，`FOR NO KEY UPDATE`）確認一次（第二道），不在或被排除就丟
    `UploadPaperUnusableError`、什麼都不寫。這裡不 commit。

    **`paper_id` 來自成員的請求時**（6.5 的「是這一篇」「放在這一篇」），呼叫端要先用上傳者的
    `MemberViewer` 確認看得到這篇（例如重算候選、比對是同一篇）：這裡加入文獻庫用的是不看可見條件的
    `create_upload_library_item`，不先確認的話，送一個別人私人論文的 ID 就能把它加進自己的文獻庫。

    - 勾了聲明（狀態函式另外擋「還沒保存好的」）：這位上傳者對這篇沒有還沒刪的 `pdf_file` → 還沒算配
      額的先準確檢查一次（超過 → `over_quota`，交易之後由呼叫端放掉），通過才建 `pdf_file`（接手同一
      個物件、不搬）、`matched`；本來就算進配額的是交接，不檢查。有、SHA-256 相同 → `duplicate`（交
      易之後放掉新的這一份）。有、內容不同 → `replace_confirm`，不建、不動舊的、這時不動文獻庫。
    - 沒勾聲明：只 `matched`，完全不看 `pdf_file`。
    - `matched`、`duplicate`：加入上傳者的文獻庫（勾了聲明 `upload`、沒勾 `shared_list`；已經在的不
      改原本那一筆；被移出過的照樣加回），記來源的上傳項目。
    - 批次勾了「也加入實驗室文獻庫」（`share_out_of_scope`，只有沒勾聲明的批次）：同一個交易把論文設
      成全實驗室看得到、寫一筆系統稽核事件（誰加的只在這裡）。設為真之後不改回。

    Raises:
        InvalidUploadTransitionError: 這一步不允許（交易由呼叫端退回）。
        UploadItemChangedError: 鎖住之後 UPDATE 沒改到那一列。
        UploadPaperUnusableError: 論文不在或是被排除的非研究文章（交易由呼叫端退回）。
    """
    exists, excluded = find_paper_excluded_reason(SystemViewer(), connection, paper_id, lock=True)
    if not exists or excluded is not None:
        raise UploadPaperUnusableError
    target = UploadStatus.MATCHED
    if batch.declared:
        existing = find_live_pdf_file(
            actor, connection, owner_id=item.owner_id, paper_id=paper_id, lock=True
        )
        if existing is None:
            if not _counted_now(connection, actor, state, item, config):
                return _change_locked(connection, state, UploadStatus.OVER_QUOTA)
            create_pdf_file(connection, item, paper_id=paper_id, declared_at=batch.created_at)
        elif existing.sha256 == item.sha256:
            target = UploadStatus.DUPLICATE
        else:
            target = UploadStatus.REPLACE_CONFIRM
    _record_outcome(connection, item.id, paper_id=paper_id, manual_reason=None)
    _change_locked(connection, state, target)
    if target is UploadStatus.REPLACE_CONFIRM:
        return target
    create_upload_library_item(
        connection,
        owner_id=item.owner_id,
        paper_id=paper_id,
        added_via=AddedVia.UPLOAD if batch.declared else AddedVia.SHARED_LIST,
        source_upload_item_id=item.id,
    )
    if batch.share_out_of_scope and update_paper_shared_by_upload(connection, paper_id):
        create_audit_event(
            connection,
            system_audit_event(
                action=SHARE_UPLOAD_PAPER_ACTION,
                target_type="paper",
                target_id=paper_id,
                detail={"member_id": str(item.owner_id), "upload_item_id": str(item.id)},
            ),
        )
    return target


# --- 給畫面即時查的候選、這一批看過了（Story 6.4）-------------------------------------------


def find_upload_candidate(
    actor: MemberViewer,
    database: Database,
    config: UploadsConfig,
    item_id: uuid.UUID,
    *,
    journal_names: frozenset[str],
) -> TitleCandidate | None:
    """`needs_confirm` 的項目現在最像的那一篇（顯示時即時查，候選不存進 `upload_item`；6.5、6.8
    用）。只查 `actor` 自己的項目、用 `actor` 的身分比對；不是自己的、不存在、不是
    `needs_confirm`、標題不能比對都回 None。"""
    with database.transaction() as connection:
        item = find_upload_item(actor, connection, item_id)
        if item is None or item.status is not UploadStatus.NEEDS_CONFIRM:
            return None
        return _candidate_in(connection, actor, item, config, journal_names)


def _candidate_in(
    connection: DbConnection,
    viewer: MemberViewer,
    item: UploadItem,
    config: UploadsConfig,
    journal_names: frozenset[str],
) -> TitleCandidate | None:
    """（呼叫端的交易裡）用 `viewer`（上傳者）的身分比對 `item` 讀出的標題，回最像的那一篇；標題不能
    比對、沒有候選都回 None。畫面顯示的候選與「是這一篇」的重算都經這裡，兩邊一定一樣。"""
    title = usable_match_title(item.title, config, journal_names=journal_names)
    if title is None:
        return None
    return find_title_candidate(
        viewer, connection, title, min_similarity=config.title_match_min_similarity
    )


def list_upload_items(
    viewer: MemberViewer,
    database: Database,
    setup: UploadReceiveSetup,
    *,
    batch_id: uuid.UUID | None = None,
) -> UploadList:
    """上傳頁要列的項目（ADR-0013「2026-12-19 補：畫面要讀的端點」）：還沒有結果的不管哪一批，加上
    最近 `list_recent_days` 天建立的批次的全部項目，再加上最近 `list_recent_days` 天內到期的取代
    確認；給了 `batch_id` 時是那一批的全部項目。最多
    `UPLOAD_LIST_LIMIT` 項（舊到新；超過時還沒有結果的先挑、剩下的名額給新的，見
    `repo/uploads.list_upload_page_items`）、`total` 是全部的數目。

    一個讀的交易、只用 `viewer` 自己的身分：對到的論文、`needs_confirm` 的候選（和「是這一篇」重算
    的是同一段程式）、批次的目標論文都只帶這位成員**現在**看得到的（`repo/paper_rows.find_paper_rows`
    帶可見條件；看不到的是 None，例如移出文獻庫的私人論文、刪掉的手填書目）。`replace_confirm`
    另帶這位成員對那一篇還沒刪的 PDF（取代確認的「原本的」）；到期的取代確認另帶現在還有沒有
    （`has_my_pdf`，ADR-0013「畫面怎麼分得出」），兩種同一句查詢。每項另帶 PDF 讀出的標題
    （`_shown_pdf_title`）與「對到的是不是自己手填的書目」（`repo/papers.find_library_paper_venues`，
    整份清單一句）。

    Raises:
        UploadBatchNotFoundError: 給了 `batch_id`，但不存在或是別人的。
    """
    config = setup.config
    with database.transaction() as connection:
        if batch_id is not None and find_upload_batch(viewer, connection, batch_id) is None:
            raise UploadBatchNotFoundError
        listed, total = list_upload_page_items(
            viewer,
            connection,
            batch_id=batch_id,
            recent_days=config.list_recent_days,
            limit=UPLOAD_LIST_LIMIT,
        )
        candidates: dict[uuid.UUID, uuid.UUID] = {}
        for row in listed:
            if row.item.status is UploadStatus.NEEDS_CONFIRM:
                found = _candidate_in(connection, viewer, row.item, config, setup.journal_names)
                if found is not None:
                    candidates[row.item.id] = found.paper_id
        paper_ids = (
            {row.item.paper_id for row in listed}
            | {row.target_paper_id for row in listed}
            | set(candidates.values())
        )
        papers = find_paper_rows(
            viewer, connection, [paper_id for paper_id in paper_ids if paper_id is not None]
        )
        matched = {row.item.paper_id for row in listed}
        own = find_library_paper_venues(viewer, connection, [p for p in papers if p in matched])
        manual = {paper_id for paper_id, found in own.items() if found.is_manual_entry}
        replacing = {
            row.item.paper_id
            for row in listed
            if row.item.paper_id is not None
            and (row.item.status is UploadStatus.REPLACE_CONFIRM or _expired_replace(row.item))
        }
        current = {
            pdf.paper_id: pdf
            for pdf in list_live_pdf_files(
                viewer, connection, owner_id=viewer.member_id, paper_ids=sorted(replacing)
            )
        }
    return UploadList(
        entries=tuple(
            UploadListEntry(
                item=row.item,
                declared=row.declared,
                paper=_paper_of(papers, row.item.paper_id),
                candidate=_paper_of(papers, candidates.get(row.item.id)),
                target_paper=_paper_of(papers, row.target_paper_id),
                current_pdf=(
                    current.get(row.item.paper_id)
                    if row.item.status is UploadStatus.REPLACE_CONFIRM
                    and row.item.paper_id is not None
                    else None
                ),
                pdf_title=_shown_pdf_title(row, papers, candidates.get(row.item.id)),
                is_manual_entry=row.item.paper_id in manual,
                has_my_pdf=row.item.paper_id in current if _expired_replace(row.item) else None,
            )
            for row in listed
        ),
        total=total,
    )


def _expired_replace(item: UploadItem) -> bool:
    """等確認取代滿 7 天沒有決定、到期的那一種（ADR-0013「畫面怎麼分得出」的對照表）。"""
    return item.status is UploadStatus.EXPIRED and item.prior_status is UploadStatus.REPLACE_CONFIRM


def _shown_pdf_title(
    row: ListedUploadItem,
    papers: Mapping[uuid.UUID, PaperRowFacts],
    candidate_id: uuid.UUID | None,
) -> str | None:
    """清單上這一項要回的「PDF 讀出的標題」（只有上傳者本人讀得到這份清單）。

    - 對到的論文、論文頁上傳的目標：看不到了（例如刪掉的手填書目）一定回 None，就算讀出的標題和手填
      的一模一樣。目標**不管這一項現在是哪個狀態**，之後手填成別篇而 `matched` 的也一樣。
    - `needs_confirm` 的候選：沒有存，每次重算，所以只在**現在沒有候選**時回 None（進這個狀態時一定
      有候選，現在沒有就是那一篇看不到、被排除或刪掉了）。候選換成另一篇、按了「不是」、按「是這一
      篇」但超過配額之後，照回，就算原本的候選已經刪掉、標題和它一樣：那是本人自己那份 PDF 的字。
    - 沒有牽到任何論文的照回。"""
    linked = [
        paper_id for paper_id in (row.item.paper_id, row.target_paper_id) if paper_id is not None
    ]
    if any(paper_id not in papers for paper_id in linked):
        return None
    if row.item.status is UploadStatus.NEEDS_CONFIRM and candidate_id not in papers:
        return None
    return checked_read_title(row.item.title)


def _paper_of(
    papers: Mapping[uuid.UUID, PaperRowFacts], paper_id: uuid.UUID | None
) -> PaperRowFacts | None:
    return None if paper_id is None else papers.get(paper_id)


def storage_usage(viewer: MemberViewer, database: Database, config: UploadsConfig) -> StorageUsage:
    """`viewer` 自己的已用空間與上限（我的文獻庫右欄）：已用的就是配額的「已經算進配額的」
    （`repo/uploads.count_upload_quota` 的 `counted`），收檔與認出論文的配額檢查讀的是同一個查詢；
    上限是 `config.quota_bytes`。等確認取代與還在處理的不算（ADR-0013「保存的 PDF」第 7 點）。"""
    with database.transaction() as connection:
        usage = count_upload_quota(viewer, connection, owner_id=viewer.member_id)
    return StorageUsage(used_bytes=usage.counted, limit_bytes=config.quota_bytes)


class UploadBatchStillProcessingError(Exception):
    """這一批還有項目在處理中（`received`、`identifying`），不記成看過（api 回 409）。"""


def mark_upload_batch_seen(
    actor: MemberViewer, database: Database, batch_id: uuid.UUID
) -> UploadBatch:
    """把 `actor` 自己的這一批記成「看過了」（導覽列的小圓點靠它消失）：只記第一次的時間，重複呼叫
    不改。

    Raises:
        PermissionDeniedError: `actor` 不能上傳。
        UploadBatchNotFoundError: 不存在或是別人的。
        UploadBatchStillProcessingError: 還有項目在處理中（不記）。
    """
    require(actor, Action.UPLOAD_PDF, actor.member_id)
    with database.transaction() as connection:
        found = find_upload_batch_for_seen(actor, connection, batch_id)
        if found is None:
            raise UploadBatchNotFoundError
        batch, processing = found
        if processing:
            raise UploadBatchStillProcessingError
        seen_at = update_upload_batch_seen(connection, batch_id)
    log.info("這一批看過了", upload_batch_id=str(batch_id))
    return replace(batch, results_seen_at=seen_at)


# --- 成員的決定（Story 6.5a、ADR-0013「2026-12-18 補」）-------------------------------------
#
# 五個決定都只動 `actor` 自己的項目（別人的、不存在的同一個 `UploadItemNotFoundError`），一個交易
# 寫完，鎖的順序和對論文一樣：**上傳者的配額鎖 → 上傳項目那一列 → 論文（`FOR NO KEY UPDATE`）→
# `pdf_file`**。狀態不對（另一個分頁已經做了、工作同時改掉）回固定代碼、什麼都不改；放掉保存的 PDF、
# 刪暫存檔、排入工作都在交易完成之後。例外與日誌只帶項目 ID 與錯誤種類，不帶檔名、標題、DOI、
# 論文 ID。

CONFIRM_UPLOAD_CANDIDATE_ACTION: Final = "confirm_upload_candidate"
REJECT_UPLOAD_CANDIDATE_ACTION: Final = "reject_upload_candidate"
SAVE_UPLOAD_MANUAL_ENTRY_ACTION: Final = "save_upload_manual_entry"
DECLINE_UPLOAD_ITEM_ACTION: Final = "decline_upload_item"
RETRY_UPLOAD_ITEM_ACTION: Final = "retry_upload_item"
# 一次「不加入」最多幾項（一批最多 100 份，留兩批的量；api 也擋同一個數字）。
MAX_DECLINE_ITEMS: Final = 200
# 放掉過、重點一次會再放一次的狀態（交易完成之後、放掉之前當掉時，下一次點擊補放）。
_RELEASED_WITH_PDF: Final = frozenset(
    {UploadStatus.OVER_QUOTA, UploadStatus.DUPLICATE, UploadStatus.DECLINED}
)


class UploadItemNotFoundError(Exception):
    """項目不存在或是別人的（兩種一樣，api 回 404）。"""


class UploadItemStatusChangedError(Exception):
    """項目已經不在這個決定要的狀態（另一個分頁已經做了、工作同時改掉）：什麼都沒改（api 回
    409）。"""


class UploadCandidateChangedError(Exception):
    """「是這一篇」送來的論文不是用上傳者的身分重算出來的那一篇（或已經沒有候選）：什麼都沒改。別人的
    私人論文和「候選換了」是同一個錯，看不出那篇存不存在（api 回 409）。"""


class UploadFileGoneError(Exception):
    """重試時 PDF 已經不在（沒勾聲明的暫存檔被刪了、勾了聲明的還沒保存好）：狀態不改（api 回
    409）。"""


@dataclass(frozen=True)
class UploadDecision:
    """一個決定之後項目的狀態（api 的回應）。"""

    id: uuid.UUID
    status: UploadStatus
    prior_status: UploadStatus | None


@dataclass(frozen=True)
class _Locked:
    state: UploadItemState
    item: UploadItem
    batch: UploadBatch


def _lock_own(connection: DbConnection, actor: MemberViewer, item_id: uuid.UUID) -> _Locked | None:
    """（呼叫端的交易裡）拿上傳者（＝`actor`）的配額鎖、鎖住這一列重讀；不是自己的、不存在回 None。
    配額鎖用 `actor` 的 ID：別人的項目查不到，拿了也只是自己的鎖。"""
    Database.transaction_lock(connection, upload_owner_lock_key(actor.member_id))
    state = find_upload_item_state(actor, connection, item_id, lock=True)
    if state is None:
        return None
    item = find_upload_item(actor, connection, item_id)
    batch = None if item is None else find_upload_batch(actor, connection, item.batch_id)
    if item is None or batch is None:
        return None
    return _Locked(state=state, item=item, batch=batch)


def _decision_audit(
    connection: DbConnection,
    actor: MemberViewer,
    action: str,
    item_id: uuid.UUID,
    prior: UploadStatus,
    target: UploadStatus,
) -> None:
    # 稽核事件只記項目 ID 與前後狀態（不記檔名、標題、DOI、論文 ID）。
    create_audit_event(
        connection,
        member_audit_event(
            actor,
            action=action,
            target_type="upload_item",
            target_id=item_id,
            detail={"prior_status": prior.value, "status": target.value},
        ),
    )


def _release_after_decision(
    database: Database, setup: UploadReceiveSetup, item: UploadItem, *, declared: bool
) -> None:
    """交易完成之後放掉這一項保存的 PDF（勾了聲明、保存好了才有）。`release_stored_pdf` 先看還有沒有
    人要（`pdf_file` 指著就不刪）、刪不在的不算錯，所以重做幾次都一樣。出錯只記警告：項目已經是終點
    狀態，下一次點同一個決定（`_reject_wrong_status`）或 6.6 的 `pdf/` 補刪會再放。"""
    if not declared or item.stored_at is None:
        return
    error_type: str | None = None
    try:
        release_stored_pdf(
            database,
            setup.object_store(),
            prefix=setup.prefix,
            owner_id=item.owner_id,
            object_id=item.id,
        )
    except Exception as exc:
        error_type = type(exc).__name__
    if error_type is not None:
        log.warning(
            "成員的決定：沒能放掉保存的 PDF，留給下一次",
            upload_item_id=str(item.id),
            error_type=error_type,
        )


def _reject_wrong_status(
    database: Database, setup: UploadReceiveSetup, locked: _Locked
) -> UploadItemStatusChangedError:
    """狀態不對時：已經是放掉過的終點狀態（上一次交易完成、放掉之前當掉）就再放一次，再回錯。由呼叫端
    在交易**之外** raise（這裡在交易完成之後才被呼叫）。"""
    if locked.state.status in _RELEASED_WITH_PDF:
        _release_after_decision(database, setup, locked.item, declared=locked.batch.declared)
    return UploadItemStatusChangedError()


def _decided(state: UploadItemState, target: UploadStatus) -> UploadDecision:
    return UploadDecision(id=state.id, status=target, prior_status=state.status)


def _ready_to_settle(locked: _Locked, status: UploadStatus) -> bool:
    """這一項還在 `status`，而且勾了聲明的已經保存好（`settle_upload_match` 的狀態函式不准還沒保存
    好的變成 `matched`：照理不會遇到，遇到時和「狀態不對」同一個 409，不是 500；審查 Q1）。"""
    if locked.state.status is not status:
        return False
    return not locked.state.declared or locked.state.stored_at is not None


def _still_the_candidate(
    connection: DbConnection, setup: UploadReceiveSetup, locked: _Locked, paper_id: uuid.UUID
) -> bool:
    """（呼叫端的交易裡、已經拿了配額鎖與項目那一列）用上傳者的身分重算候選，是 `paper_id` 才鎖住
    那篇論文（`FOR NO KEY UPDATE`，鎖的順序照舊：項目之後才是論文），**鎖住之後再算一次**（審查
    Q1）：第一次算完到鎖住之間那篇剛好被每週更新排除、或不在了，第二次就不是它，回 False（409
    `upload_candidate_changed`），不會走到 `settle_upload_match` 的第二道而變成 500。鎖住之後別人
    改不了這篇的 `excluded_reason`，所以第二次算的結果到交易結束都成立。"""
    viewer = _owner_viewer(locked.item)
    config, journals = setup.config, setup.journal_names
    candidate = _candidate_in(connection, viewer, locked.item, config, journals)
    if candidate is None or candidate.paper_id != paper_id:
        return False
    # 只為了鎖住那篇：結果不用看，不在了、被排除、看不到了的，下面那一次都不會再是候選。
    find_paper_excluded_reason(SystemViewer(), connection, paper_id, lock=True)
    again = _candidate_in(connection, viewer, locked.item, config, journals)
    return again is not None and again.paper_id == paper_id


def confirm_upload_candidate(
    actor: MemberViewer,
    database: Database,
    setup: UploadReceiveSetup,
    item_id: uuid.UUID,
    *,
    paper_id: uuid.UUID,
) -> UploadDecision:
    """「是這一篇」（`needs_confirm`）：用上傳者的 `MemberViewer` 重算候選（`_candidate_in`，和畫面
    顯示的同一段），送來的 `paper_id` 不是那一篇就回 `UploadCandidateChangedError`、什麼都不改（別人
    的私人論文 ID 也是這個錯）。是同一篇就照 `settle_upload_match`（`matched`／`duplicate`／
    `replace_confirm`／`over_quota`），交易完成之後 `duplicate`、`over_quota` 放掉這一份
    （`replace_confirm` 不放：新的那一份等 6.5b 決定取代或不加入）。重算之後才鎖論文、鎖住之後再
    算一次（`_still_the_candidate`）；勾了聲明而還沒保存好的當成狀態不對。不排 AI：候選一定是上傳者
    本來就看得到的論文，由每週更新處理。

    Raises:
        PermissionDeniedError: `actor` 不能上傳。
        UploadItemNotFoundError、UploadItemStatusChangedError、UploadCandidateChangedError。
    """
    require(actor, Action.UPLOAD_PDF, actor.member_id)
    wrong: _Locked | None = None
    changed = False
    with database.transaction() as connection:
        locked = _lock_own(connection, actor, item_id)
        if locked is None:
            raise UploadItemNotFoundError
        if not _ready_to_settle(locked, UploadStatus.NEEDS_CONFIRM):
            wrong = locked
        elif not _still_the_candidate(connection, setup, locked, paper_id):
            changed = True
        else:
            target = settle_upload_match(
                actor,
                connection,
                state=locked.state,
                item=locked.item,
                batch=locked.batch,
                paper_id=paper_id,
                config=setup.config,
            )
            _decision_audit(
                connection,
                actor,
                CONFIRM_UPLOAD_CANDIDATE_ACTION,
                item_id,
                locked.state.status,
                target,
            )
    if wrong is not None:
        raise _reject_wrong_status(database, setup, wrong)
    if changed:
        raise UploadCandidateChangedError
    if target in (UploadStatus.DUPLICATE, UploadStatus.OVER_QUOTA):
        _release_after_decision(database, setup, locked.item, declared=locked.batch.declared)
    log.info("是這一篇", upload_item_id=str(item_id), outcome=target.value)
    return _decided(locked.state, target)


def reject_upload_candidate(
    actor: MemberViewer, database: Database, setup: UploadReceiveSetup, item_id: uuid.UUID
) -> UploadDecision:
    """「不是」（`needs_confirm` → `needs_manual`，原因 `not_found`）：這一刻檢查配額（勾了聲明、
    還沒算進配額的這一份放不進去 → `over_quota`，交易完成之後放掉）。

    Raises:
        PermissionDeniedError: `actor` 不能上傳。
        UploadItemNotFoundError、UploadItemStatusChangedError。
    """
    require(actor, Action.UPLOAD_PDF, actor.member_id)
    wrong: _Locked | None = None
    with database.transaction() as connection:
        locked = _lock_own(connection, actor, item_id)
        if locked is None:
            raise UploadItemNotFoundError
        if locked.state.status is not UploadStatus.NEEDS_CONFIRM:
            wrong = locked
        else:
            target = _to_manual(
                connection,
                actor,
                locked.state,
                locked.item,
                ManualReason.NOT_FOUND,
                setup.config,
            )
            _decision_audit(
                connection,
                actor,
                REJECT_UPLOAD_CANDIDATE_ACTION,
                item_id,
                locked.state.status,
                target,
            )
    if wrong is not None:
        raise _reject_wrong_status(database, setup, wrong)
    if target is UploadStatus.OVER_QUOTA:
        _release_after_decision(database, setup, locked.item, declared=locked.batch.declared)
    log.info("不是這一篇", upload_item_id=str(item_id), outcome=target.value)
    return _decided(locked.state, target)


def save_upload_manual_entry(
    actor: MemberViewer,
    database: Database,
    setup: UploadReceiveSetup,
    item_id: uuid.UUID,
    entry: ManualEntry,
) -> UploadDecision:
    """「存手填書目」（`needs_manual` → `matched`）：一律新建一篇手填書目
    （`repo/papers.create_manual`：`origin=manual`、不在追蹤範圍、只有自己看得到），再照
    `settle_upload_match` 接上 PDF、加入文獻庫。`entry` 要是 `domain/uploads.parse_manual_entry`
    驗過的。

    - 不比對既有的論文（手填的 DOI 只當成員自己的文字存，不寫 `external_id`，不回答「這個 DOI 有沒有
      人有」）。
    - `needs_manual` 本來就算進配額：交接、不檢查、不加用量（1,490 MB 的還是 1,490 MB）。
    - 批次勾了「也加入實驗室文獻庫」也不分享（`update_paper_shared_by_upload` 不改手填書目）。
    - 不排 AI、不做向量以外的處理（`plan_for` 對手填書目只做標題的向量，由每週更新做）。

    Raises:
        PermissionDeniedError: `actor` 不能上傳。
        UploadItemNotFoundError、UploadItemStatusChangedError。
    """
    require(actor, Action.UPLOAD_PDF, actor.member_id)
    wrong: _Locked | None = None
    with database.transaction() as connection:
        locked = _lock_own(connection, actor, item_id)
        if locked is None:
            raise UploadItemNotFoundError
        if not _ready_to_settle(locked, UploadStatus.NEEDS_MANUAL):
            wrong = locked
        else:
            paper_id = create_manual(connection, entry)
            target = settle_upload_match(
                actor,
                connection,
                state=locked.state,
                item=locked.item,
                batch=locked.batch,
                paper_id=paper_id,
                config=setup.config,
            )
            # 是誰填的（AD-6）記在這一筆：目標是新的論文（`paper` 不放成員欄位，ADR-0051）。
            create_audit_event(
                connection,
                member_audit_event(
                    actor,
                    action=SAVE_UPLOAD_MANUAL_ENTRY_ACTION,
                    target_type="paper",
                    target_id=paper_id,
                    detail={
                        "upload_item_id": str(item_id),
                        "prior_status": locked.state.status.value,
                        "status": target.value,
                    },
                ),
            )
    if wrong is not None:
        raise _reject_wrong_status(database, setup, wrong)
    log.info("存手填書目", upload_item_id=str(item_id), outcome=target.value)
    return _decided(locked.state, target)


def decline_upload_items(
    actor: MemberViewer,
    database: Database,
    setup: UploadReceiveSetup,
    item_ids: list[uuid.UUID],
) -> list[UploadDecision]:
    """「不加入」（關掉頁面時也會送）：`actor` 自己的、在 `DECLINABLE_STATUSES` 的項目改成
    `declined`（同一步填 `released_at`）、每項一筆稽核事件，一個交易。別人的、不存在的、狀態
    不對的安靜略過，回傳只列這一次改掉的（看不出哪些 ID 存在）。

    交易完成之後逐項：勾了聲明、保存好了 → 放掉保存的 PDF；沒勾聲明、暫存檔還沒記刪除 → 刪暫存
    檔、刪成功才記時間。已經是 `declined` 的自己的項目也重做這兩步（上一次交易完成、做完之前當
    掉）。這幾步出錯只記警告（項目已經放掉；物件由 6.6 的補刪補上）。

    Raises:
        PermissionDeniedError: `actor` 不能上傳。
        ValueError: 超過 `MAX_DECLINE_ITEMS` 項。
    """
    require(actor, Action.UPLOAD_PDF, actor.member_id)
    if len(item_ids) > MAX_DECLINE_ITEMS:
        raise ValueError("一次不加入的項目太多")
    decided: list[UploadDecision] = []
    cleanup: list[_Locked] = []
    with database.transaction() as connection:
        # 迴圈前這把上傳者的配額鎖讓同一位成員的「不加入」（兩個分頁同時送的）整個排隊，兩邊不會
        # 互等；照 ID 排序之後依序鎖是第二道（`_lock_own` 每一項再拿同一把鎖，可以重入）。
        Database.transaction_lock(connection, upload_owner_lock_key(actor.member_id))
        for item_id in sorted(set(item_ids)):
            locked = _lock_own(connection, actor, item_id)
            if locked is None:
                continue
            status = locked.state.status
            if status is UploadStatus.DECLINED:
                cleanup.append(locked)
                continue
            if status not in DECLINABLE_STATUSES:
                continue
            target = _change_locked(connection, locked.state, UploadStatus.DECLINED)
            _decision_audit(connection, actor, DECLINE_UPLOAD_ITEM_ACTION, item_id, status, target)
            decided.append(_decided(locked.state, target))
            cleanup.append(locked)
    for locked in cleanup:
        _clean_up_declined(actor, database, setup, locked)
    log.info("不加入", count=len(decided))
    return decided


def _clean_up_declined(
    actor: MemberViewer, database: Database, setup: UploadReceiveSetup, locked: _Locked
) -> None:
    """（交易完成之後）放掉一項不加入的：勾了聲明的放掉保存的 PDF；沒勾的刪暫存檔、刪成功才記時間。
    每一項的錯誤（含取得物件儲存這一步）只記錯誤類別、接著做下一項（審查 Q3）：項目已經是
    `declined`，同一份請求再送一次會補做。"""
    item = locked.item
    if locked.batch.declared:
        _release_after_decision(database, setup, item, declared=True)
        return
    if item.tmp_deleted_at is not None:
        return
    error_type: str | None = None
    try:
        discarded = discard_upload_tmp(setup.object_store(), prefix=setup.prefix, item_id=item.id)
        if discarded:
            _record_tmp_deleted(actor, database, item.id)
    except Exception as exc:
        error_type = type(exc).__name__
    if error_type is not None:
        log.warning(
            "不加入：暫存檔沒能收拾完，留給下一次",
            upload_item_id=str(item.id),
            error_type=error_type,
        )


def _record_tmp_deleted(actor: MemberViewer, database: Database, item_id: uuid.UUID) -> None:
    """記下暫存檔刪掉的時間：照鎖的順序先拿配額鎖、再鎖項目那一列重讀，還是沒勾聲明的 `declined`、
    還沒記過才記（審查 Q4）。"""
    with database.transaction() as connection:
        locked = _lock_own(connection, actor, item_id)
        if (
            locked is None
            or locked.state.status is not UploadStatus.DECLINED
            or locked.batch.declared
            or locked.item.tmp_deleted_at is not None
        ):
            return
        update_upload_item_tmp_deleted(connection, item_id)


def retry_upload_item(
    actor: MemberViewer, database: Database, setup: UploadReceiveSetup, item_id: uuid.UUID
) -> UploadDecision:
    """「重試」（`failed` → `identifying`）：PDF 要還在（勾了聲明：保存好了；沒勾：暫存檔還沒記
    刪除、物件儲存裡也真的還在），否則 `UploadFileGoneError`、狀態不改。改好之後交易完成才排入
    `identify_upload`；排入失敗只記警告（`identifying` 兩小時沒動由 sweep 補排）。再失敗時保留期
    重新起算（`RETENTION_STATUSES`）。

    Raises:
        PermissionDeniedError: `actor` 不能上傳。
        UploadItemNotFoundError、UploadItemStatusChangedError、UploadFileGoneError。
    """
    require(actor, Action.UPLOAD_PDF, actor.member_id)
    with database.transaction() as connection:
        item = find_upload_item(actor, connection, item_id)
        batch = None if item is None else find_upload_batch(actor, connection, item.batch_id)
    if item is None or batch is None:
        raise UploadItemNotFoundError
    if item.status is not UploadStatus.FAILED:
        raise UploadItemStatusChangedError
    # 物件儲存的查詢（`tmp_exists`）不在資料庫交易裡。鎖住之後再看一次紀錄（`stored_at`、
    # `tmp_deleted_at`，審查 Q2）：查完到鎖住之間被記成刪掉的也回 `upload_file_gone`、不改狀態。
    # 紀錄沒變、物件卻在這段空檔被刪掉的（沒有記刪除時間的路徑），辨認工作照既有的路收尾（沒勾聲明、
    # 暫存檔不在 → `expired`）。
    if not _file_still_there(setup, item, declared=batch.declared):
        raise UploadFileGoneError
    with database.transaction() as connection:
        locked = _lock_own(connection, actor, item_id)
        if locked is None:
            raise UploadItemNotFoundError
        if locked.state.status is not UploadStatus.FAILED:
            raise UploadItemStatusChangedError
        if not _file_recorded(locked.item, declared=locked.batch.declared):
            raise UploadFileGoneError
        target = _change_locked(connection, locked.state, UploadStatus.IDENTIFYING)
        _decision_audit(
            connection, actor, RETRY_UPLOAD_ITEM_ACTION, item_id, locked.state.status, target
        )
    error_type: str | None = None
    try:
        setup.enqueue(IDENTIFY_UPLOAD, {"upload_item_id": item_id})
    except Exception as exc:
        error_type = type(exc).__name__
    if error_type is not None:
        log.warning(
            "重試：排入辨認失敗，留給 sweep 補排",
            upload_item_id=str(item_id),
            error_type=error_type,
        )
    log.info("重試", upload_item_id=str(item_id))
    return _decided(locked.state, target)


def _file_recorded(item: UploadItem, *, declared: bool) -> bool:
    """紀錄上 PDF 還在：勾了聲明的保存好了；沒勾的暫存檔還沒記刪除。"""
    if declared:
        return item.stored_at is not None
    return item.tmp_deleted_at is None


def _file_still_there(setup: UploadReceiveSetup, item: UploadItem, *, declared: bool) -> bool:
    """紀錄上還在，而且沒勾聲明的暫存檔在物件儲存裡真的還在。"""
    if not _file_recorded(item, declared=declared):
        return False
    if declared:
        return True
    return setup.object_store().tmp_exists(upload_tmp_key(item.id, prefix=setup.prefix))


# --- 換 PDF 與論文頁上傳（Story 6.5b、ADR-0013「同一篇的第二份 PDF」第 4 點、「2026-12-18 補」）---
#
# 共同規則和上面的決定一樣（只動自己的、鎖的順序、狀態不對回固定代碼、交易之後才放掉 PDF）。

CONFIRM_UPLOAD_REPLACE_ACTION: Final = "confirm_upload_replace"
PLACE_UPLOAD_ON_PAPER_ACTION: Final = "place_upload_on_paper"
# 確認取代時舊的那一份 `pdf_file` 標成已刪除的那一筆稽核事件（AD-26）。
REPLACE_PDF_FILE_ACTION: Final = "replace_pdf_file"


class UploadQuotaExceededError(Exception):
    """確認取代時「已經算進配額的 − 舊的 ＋ 新的」超過配額：舊的與新的都不動、項目留在
    `replace_confirm`（api 回 409 `upload_quota_exceeded`）。"""


class UploadPaperUnavailableError(Exception):
    """要放上去的那一篇已經被排除（或「放在這一篇」時上傳者已經看不到它）：什麼都沒改、項目留在原本的
    狀態（api 回 409 `upload_paper_unavailable`）。訊息不帶論文 ID。"""


@dataclass(frozen=True)
class _Replaced:
    """確認取代的交易做完之後要放掉的：被換掉的那一份的物件編號（`duplicate` 時是 None）。"""

    old_object_id: uuid.UUID | None


def _release_quietly_after(
    database: Database,
    setup: UploadReceiveSetup,
    *,
    owner_id: uuid.UUID,
    object_id: uuid.UUID,
    failed_message: str = "換 PDF：沒能放掉被換掉的那一份，留給下一次",
) -> None:
    """交易完成之後放掉一個物件（被換掉的舊的那一份、成員刪掉的那一份）：取得物件儲存與刪除的錯誤
    都只記錯誤類別、不往上丟（紀錄已經改好；下一次按同一個決定或 6.6 的 `pdf/` 補刪會再放）。"""
    error_type: str | None = None
    try:
        release_stored_pdf(
            database,
            setup.object_store(),
            prefix=setup.prefix,
            owner_id=owner_id,
            object_id=object_id,
        )
    except Exception as exc:
        error_type = type(exc).__name__
    if error_type is not None:
        log.warning(failed_message, object_id=str(object_id), error_type=error_type)


def _release_again_after_replace(
    database: Database, setup: UploadReceiveSetup, locked: _Locked
) -> None:
    """（交易完成之後）確認取代已經做完、又被按了一次（另一個分頁、上一次交易完成後當掉）：把這位成員對
    這一篇已經標成已刪除的那幾份再放一次（`release_stored_pdf` 還有人要就不刪、不在不算錯）。"""
    paper_id = locked.item.paper_id
    if paper_id is None:
        return
    error_type: str | None = None
    objects: list[uuid.UUID] = []
    try:
        with database.transaction() as connection:
            objects = list_deleted_pdf_file_objects(
                _owner_viewer(locked.item),
                connection,
                owner_id=locked.item.owner_id,
                paper_id=paper_id,
            )
    except Exception as exc:
        error_type = type(exc).__name__
    if error_type is not None:
        log.warning(
            "換 PDF：沒能查到被換掉的那一份，留給下一次",
            upload_item_id=str(locked.item.id),
            error_type=error_type,
        )
        return
    for object_id in objects:
        _release_quietly_after(database, setup, owner_id=locked.item.owner_id, object_id=object_id)


def _paper_usable(connection: DbConnection, paper_id: uuid.UUID) -> bool:
    """（呼叫端的交易裡、項目那一列已經鎖住）鎖住那篇論文（`FOR NO KEY UPDATE`）：在、沒有被排除才回
    真。鎖住之後別人改不了 `excluded_reason`，結果到交易結束都成立。"""
    exists, excluded = find_paper_excluded_reason(SystemViewer(), connection, paper_id, lock=True)
    return exists and excluded is None


def _deleted_manual_entry(connection: DbConnection, item: UploadItem, paper_id: uuid.UUID) -> bool:
    """（呼叫端的交易裡、論文已經鎖住）這篇是手填書目、上傳者的文獻庫又沒有它：上傳者刪掉的手填書目
    （Story 6.7；手填書目移不出文獻庫，所以不在就是刪了），確認取代不能把它加回來。刪書目的交易也
    鎖論文，所以結果到交易結束都成立。其他私人論文移出之後照舊可以換、加回（6.5b）。"""
    facts = find_paper_processing_facts(SystemViewer(), connection, paper_id)
    if facts is None or facts.origin is not PaperOrigin.MANUAL:
        return False
    return find_library_item(_owner_viewer(item), connection, paper_id) is None


def _replace_quota_allows(
    connection: DbConnection,
    actor: MemberViewer,
    item: UploadItem,
    old_size: int,
    config: UploadsConfig,
) -> bool:
    """確認取代的配額（`replace_quota_allows`）：在舊的標成已刪除**之前**算，呼叫端已經拿了配額鎖。"""
    usage = count_upload_quota(actor, connection, owner_id=item.owner_id)
    return replace_quota_allows(usage, old_size=old_size, new_size=item.size_bytes, config=config)


def confirm_upload_replace(
    actor: MemberViewer, database: Database, setup: UploadReceiveSetup, item_id: uuid.UUID
) -> UploadDecision:
    """確認取代（`replace_confirm`，`POST /api/v1/upload-items/{id}/confirm-replace`）：一個交易照
    ADR-0013「同一篇的第二份 PDF」第 4 點的順序，一步都不換：

    1. 鎖住（上傳者, 論文）：上傳者的配額鎖 → 項目那一列 → 論文（`FOR NO KEY UPDATE`）→ 這位成員對
       這篇還沒刪的 `pdf_file`（`FOR UPDATE`）。
    2. 重新判斷：項目要是 `replace_confirm`、勾了聲明、新的那一份保存好了而且還沒放掉，否則
       `UploadItemStatusChangedError`、什麼都不動；論文不在或被排除了、是上傳者刪掉的手填書目
       （Story 6.7）→ `UploadPaperUnavailableError`（轉換表沒有往手動處理的邊，項目留著，成員可以按
       「不換」）。
       舊的已經沒了 → 照 `matched`；舊的內容變成和新的一樣 → `duplicate`。
    3. **先算配額**：已經算進配額的 − 舊的 ＋ 新的，超過配額 → `UploadQuotaExceededError`，
       兩份都不動、狀態留在 `replace_confirm`。
    4. 通過之後才把舊的 `pdf_file` 標成已刪除：整列複製到 `deleted_record`（AD-26）、寫一筆
       稽核事件。
    5. 建新的 `pdf_file`（物件留在原地）、`matched`、論文不在文獻庫的照 `matched` 一樣加入（都在
       `settle_upload_match`：舊的已經標成已刪除，它看到的是「沒有 PDF」，再檢查一次配額——和第 3 點
       同一個數字——才建）。
    6. 交易完成之後放掉舊的那一份（`release_stored_pdf`：舊的項目已經放掉、`pdf_file` 已經標成
       已刪除，沒人要了才刪）；`duplicate` 放掉新的這一份。出錯只記錯誤類別、回應照常；再按一次
       （回 409）時補放。

    Raises:
        PermissionDeniedError: `actor` 不能上傳。
        UploadItemNotFoundError、UploadItemStatusChangedError、UploadQuotaExceededError、
        UploadPaperUnavailableError。
    """
    require(actor, Action.UPLOAD_PDF, actor.member_id)
    wrong: _Locked | None = None
    refused: Exception | None = None
    replaced = _Replaced(old_object_id=None)
    with database.transaction() as connection:
        locked = _lock_own(connection, actor, item_id)
        if locked is None:
            raise UploadItemNotFoundError
        paper_id = locked.item.paper_id
        if (
            not locked.state.declared
            or not _ready_to_settle(locked, UploadStatus.REPLACE_CONFIRM)
            or paper_id is None
        ):
            wrong = locked
        elif not _paper_usable(connection, paper_id) or _deleted_manual_entry(
            connection, locked.item, paper_id
        ):
            refused = UploadPaperUnavailableError()
        else:
            existing = find_live_pdf_file(
                actor, connection, owner_id=locked.item.owner_id, paper_id=paper_id, lock=True
            )
            if existing is not None and existing.sha256 == locked.item.sha256:
                pass  # 內容變成一樣：`settle_upload_match` 判成 `duplicate`，不檢查配額
            elif not _replace_quota_allows(
                connection,
                actor,
                locked.item,
                0 if existing is None else existing.size_bytes,
                setup.config,
            ):
                refused = UploadQuotaExceededError()
            elif existing is not None:
                content = find_pdf_file_record(actor, connection, existing.id)
                if content is None:
                    raise UploadItemChangedError
                create_deleted_record_copy(
                    connection,
                    source=DeletedSource.PDF_FILE,
                    source_id=existing.id,
                    content=content,
                    owner_id=existing.owner_id,
                    deleted_by_member_id=actor.member_id,
                )
                if not update_pdf_file_deleted(connection, existing.id):
                    raise UploadItemChangedError
                create_audit_event(
                    connection,
                    member_audit_event(
                        actor,
                        action=REPLACE_PDF_FILE_ACTION,
                        target_type="pdf_file",
                        target_id=existing.id,
                        detail={"upload_item_id": str(item_id)},
                    ),
                )
                replaced = _Replaced(old_object_id=existing.object_id)
            if refused is None:
                target = settle_upload_match(
                    actor,
                    connection,
                    state=locked.state,
                    item=locked.item,
                    batch=locked.batch,
                    paper_id=paper_id,
                    config=setup.config,
                )
                if target not in (UploadStatus.MATCHED, UploadStatus.DUPLICATE):
                    # 舊的已經標成已刪除、配額也算過，不會是別的結果；是的話整個交易退回。
                    raise UploadItemChangedError
                _decision_audit(
                    connection,
                    actor,
                    CONFIRM_UPLOAD_REPLACE_ACTION,
                    item_id,
                    locked.state.status,
                    target,
                )
    if wrong is not None:
        if (
            wrong.state.status is UploadStatus.MATCHED
            and wrong.state.prior_status is UploadStatus.REPLACE_CONFIRM
        ):
            _release_again_after_replace(database, setup, wrong)
        raise _reject_wrong_status(database, setup, wrong)
    if refused is not None:
        log.info(
            "確認取代：不換",
            upload_item_id=str(item_id),
            reason=type(refused).__name__,
        )
        raise refused
    if replaced.old_object_id is not None:
        _release_quietly_after(
            database, setup, owner_id=locked.item.owner_id, object_id=replaced.old_object_id
        )
    if target is UploadStatus.DUPLICATE:
        _release_after_decision(database, setup, locked.item, declared=True)
    log.info("確認取代", upload_item_id=str(item_id), outcome=target.value)
    return _decided(locked.state, target)


def place_upload_on_paper(
    actor: MemberViewer, database: Database, setup: UploadReceiveSetup, item_id: uuid.UUID
) -> UploadDecision:
    """「放在這一篇」（`mismatch_confirm`，論文頁上傳讀出來像是另一篇，成員說就放在這一篇）：目標取自
    批次（`upload_batch.target_paper_id`），**不收請求裡的論文 ID**。

    鎖的順序同上；項目要是 `mismatch_confirm`、勾了聲明、保存好了、批次有目標，否則
    `UploadItemStatusChangedError`。鎖住那篇之後用上傳者本人的身分再看一次：被排除、看不到了 →
    `UploadPaperUnavailableError`、什麼都沒改（轉換表沒有往手動處理的邊；成員可以按「換一個
    PDF」）。通過就照 `settle_upload_match`：這位成員對這篇還沒有 PDF → `matched`
    （`mismatch_confirm` 本來就算進配額：交接，不檢查、不加用量）；已經有、內容不同 →
    `replace_confirm`（這一份從這一刻起不算配額，等確認取代）；內容相同 → `duplicate`（交易之後
    放掉這一份）。

    Raises:
        PermissionDeniedError: `actor` 不能上傳。
        UploadItemNotFoundError、UploadItemStatusChangedError、UploadPaperUnavailableError。
    """
    require(actor, Action.UPLOAD_PDF, actor.member_id)
    wrong: _Locked | None = None
    unavailable = False
    with database.transaction() as connection:
        locked = _lock_own(connection, actor, item_id)
        if locked is None:
            raise UploadItemNotFoundError
        paper_id = locked.batch.target_paper_id
        if (
            not locked.state.declared
            or not _ready_to_settle(locked, UploadStatus.MISMATCH_CONFIRM)
            or paper_id is None
        ):
            wrong = locked
        elif not _paper_usable(connection, paper_id) or (
            find_upload_target(_owner_viewer(locked.item), connection, paper_id) is None
        ):
            unavailable = True
        else:
            target = settle_upload_match(
                actor,
                connection,
                state=locked.state,
                item=locked.item,
                batch=locked.batch,
                paper_id=paper_id,
                config=setup.config,
            )
            _decision_audit(
                connection,
                actor,
                PLACE_UPLOAD_ON_PAPER_ACTION,
                item_id,
                locked.state.status,
                target,
            )
    if wrong is not None:
        raise _reject_wrong_status(database, setup, wrong)
    if unavailable:
        log.info("放在這一篇：那一篇不能放", upload_item_id=str(item_id))
        raise UploadPaperUnavailableError
    if target in (UploadStatus.DUPLICATE, UploadStatus.OVER_QUOTA):
        _release_after_decision(database, setup, locked.item, declared=True)
    log.info("放在這一篇", upload_item_id=str(item_id), outcome=target.value)
    return _decided(locked.state, target)


# --- 開啟與刪除自己的 PDF（Story 6.7、ADR-0013「2026-12-19 補：開啟與刪除」） ------------------

# 成員刪掉自己的 PDF 的那一筆稽核事件（AD-26；對象是那一份 `pdf_file`）。
DELETE_PDF_FILE_ACTION: Final = "delete_pdf_file"


class PdfFileNotFoundError(Exception):
    """要刪的 `pdf_file` 不存在或是別人的（api 回同一個 404，別人看不出它存在）。"""


@dataclass(frozen=True)
class OpenedPdf:
    """打開、還沒讀的那一份 PDF：原始檔名（只放進回應標頭，不寫日誌）、位元組數、一段一段的內容，
    以及直接關掉物件儲存連線的 `close`（還沒讀也關得到，`OpenedObject.close`）。"""

    filename: str
    size: int
    chunks: Generator[bytes]
    close: Callable[[], None]


def open_pdf_file(
    viewer: MemberViewer, database: Database, setup: UploadReceiveSetup, pdf_file_id: uuid.UUID
) -> OpenedPdf | None:
    """`viewer` 自己的那一份還沒刪的 PDF，打開物件（還不讀內容）。不是擁有者、已刪除、不存在、紀錄
    還在但物件不見了都回 None（api 轉到同一個「找不到」頁，不分原因）。查紀錄的交易結束之後才打開
    物件（不在開著的交易裡呼叫物件儲存）。

    Raises:
        其他物件儲存的錯誤原樣往上丟（api 回 500，不是「找不到」）。
    """
    with database.transaction() as connection:
        pdf = find_pdf_file(viewer, connection, pdf_file_id)
    if pdf is None or pdf.deleted_at is not None:
        return None
    key = stored_pdf_key(pdf.owner_id, pdf.object_id, prefix=setup.prefix)
    try:
        opened = setup.object_store().open_stream(key)
    except ObjectNotFoundError:
        log.warning("開啟 PDF：紀錄還在，物件不見了", pdf_file_id=str(pdf.id))
        return None
    return OpenedPdf(
        filename=pdf.original_filename, size=opened.size, chunks=opened.chunks, close=opened.close
    )


def delete_pdf_file(
    actor: MemberViewer, database: Database, setup: UploadReceiveSetup, pdf_file_id: uuid.UUID
) -> PdfFile:
    """刪掉 `actor` 自己的那一份 PDF（`DELETE /api/v1/pdf-files/{id}`），回刪掉之後的那一列。

    一個交易：上傳者（＝`actor`）的配額鎖 → 鎖住那一列 `pdf_file`（`FOR UPDATE`；順序和確認取代
    一樣，兩個同時做的會排隊）→ 還沒刪的才整列複製到 `deleted_record`（AD-26）、標成已刪除、寫一筆
    稽核事件。交易完成之後才放掉物件（`release_stored_pdf`：沒人要才刪；出錯只記錯誤類別，6.6 的
    `pdf/` 補刪會補上）。已經刪過的（連按兩次、上一次放掉之前當掉）不改紀錄、不寫稽核，只再放一次
    物件，回同一列。論文留在文獻庫（`added_via` 不變）；配額只算還沒刪的，所以立刻少掉這一份。

    Raises:
        PdfFileNotFoundError: 不存在或是別人的。
        PermissionDeniedError: `actor` 不是擁有者（權限表；看得到就是擁有者，所以只是第二道）。
    """
    with database.transaction() as connection:
        Database.transaction_lock(connection, upload_owner_lock_key(actor.member_id))
        pdf = find_pdf_file(actor, connection, pdf_file_id, lock=True)
        if pdf is None:
            raise PdfFileNotFoundError
        require(actor, Action.DELETE_PDF, pdf.owner_id)
        if pdf.deleted_at is None:
            content = find_pdf_file_record(actor, connection, pdf.id)
            if content is None:
                raise UploadItemChangedError
            record_id = create_deleted_record_copy(
                connection,
                source=DeletedSource.PDF_FILE,
                source_id=pdf.id,
                content=content,
                owner_id=pdf.owner_id,
                deleted_by_member_id=actor.member_id,
            )
            if not update_pdf_file_deleted(connection, pdf.id):
                raise UploadItemChangedError
            create_audit_event(
                connection,
                member_audit_event(
                    actor,
                    action=DELETE_PDF_FILE_ACTION,
                    target_type="pdf_file",
                    target_id=pdf.id,
                    detail={"paper_id": str(pdf.paper_id), "deleted_record_id": str(record_id)},
                ),
            )
            log.info("已刪除 PDF", pdf_file_id=str(pdf.id))
            pdf = find_pdf_file(actor, connection, pdf_file_id)
            if pdf is None:
                raise UploadItemChangedError
    _release_quietly_after(
        database,
        setup,
        owner_id=pdf.owner_id,
        object_id=pdf.object_id,
        failed_message="刪除 PDF：沒能放掉那一份，留給補刪",
    )
    return pdf
