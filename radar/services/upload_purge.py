"""`purge-tmp`：定時清理上傳的 PDF（Story 6.6、ADR-0013「保存的 PDF」第 6 點、「三道防線」、
「保留 7 天」、「2026-12-19 補」）。

由 cron 每 15 分鐘 `radar enqueue purge-tmp` 觸發，在 worker 裡執行。一輪照順序做這幾件事：

0. **先數 `pdf/` 沒人要的**：列出 `<前綴>pdf/` 底下放滿 `purge_pdf_after_minutes` 的物件；檔名不是
   `pdf/<上傳者 ID>/<upload_item ID>.pdf` 的不清、只記警告。在**一個**讀的交易裡用
   `repo/uploads.find_object_wanted`（唯一的定義）逐個問「還有沒有人要」。沒人要的超過
   `purge_max_unwanted_pdfs` 個（像是資料庫被還原或接錯），或**物件儲存**列不出 `pdf/`：這一輪
   **任何保存的 PDF 都不放掉**（第 1 步的副本、第 3 步整步、第 4 步），寫錯誤日誌、不送心跳；
   暫存區與分段上傳照清（沒勾聲明的一定要在時間內消失）。
1. **暫存區**：列出 `<前綴>tmp/` 底下放滿 `UPLOAD_TMP_PURGE_MINUTES`（固定 60 分鐘）的物件。有紀錄
   的照鎖的順序（上傳者的配額鎖 → 項目那一列）鎖住重讀：`received`／`identifying`／`failed` 而且
   `stored_at` 是空的標成 `expired`；沒勾聲明的在同一個交易記下暫存檔刪掉的時間。交易完成後先刪
   暫存檔（只經 `discard_upload_tmp`；先斷來源，補搬就複製不出新的一份），再放掉勾了聲明、已經放掉
   的那一項在保存的位置可能留著的那一份（複製好、還沒記 `stored_at` 就停下的；這一輪標的或之前就
   標好、當掉沒放成的都算；只經 `release_stored_pdf`，它會再查一次）。找不到紀錄的、檔名不合格式的
   照刪。狀態改不了的那一項（見下）：沒勾聲明的暫存檔照刪，勾了聲明的不動。
2. **沒完成的分段上傳**：`<前綴>tmp/` 底下開始**超過** 60 分鐘的一律中止（檔名不合格式的也中止）。
3. **保留期**：勾了聲明、已保存的 `failed`（從最後一次失敗起算）與 `replace_confirm`（從開始等確認
   起算）滿 `retention_days` 天的，一樣照鎖的順序鎖住重讀、條件還成立才標成 `expired`，交易完成後
   放掉新的那一份。等確認取代的舊的那一份是另一個物件，不動。
4. **`pdf/` 補刪**：第 0 步數到的沒人要的，逐個交給 `release_stored_pdf`（它會再查一次）。

- 只列設定的前綴底下的兩區（`storage_keys.upload_tmp_area`、`stored_pdf_area`）：試用環境（空的
  前綴）列不到 `bench/`，量測環境（`bench/`）列不到試用環境的物件。
- 每一步都可以重做：當掉之後下一輪重跑，結果一樣（標過的不再標、刪過的不在、放掉不在的不算錯）。
- **資料庫出錯（任何一步）與其他不是物件儲存的錯誤**（程式錯誤）：這一輪立刻停、後面的都不做、寫
  錯誤日誌（只有錯誤類別）、例外往上丟（工作失敗、不送心跳）。每一次刪保存的 PDF 之前都先查過資料庫
  （`release_stored_pdf`），所以沒查成的一個都不刪。列不出 `tmp/` 也一樣停。
- **一項的狀態改不了**（`InvalidUploadTransitionError`、`UploadItemChangedError`）、單一物件刪不掉或
  中止不了（`ObjectStore.is_store_error` 認得的物件儲存錯誤）：只記項目 ID 與錯誤類別、算一個錯誤、
  接著做下一項；這一輪不送心跳。
- 日誌只有項目 ID、個數與錯誤類別：不帶原始檔名、標題、DOI，也不帶不合格式的鍵。
"""

import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Final

import structlog

from radar.domain.jobs import PURGE_TMP
from radar.domain.storage_keys import (
    parse_stored_pdf_key,
    parse_upload_tmp_key,
    stored_pdf_area,
    upload_tmp_area,
)
from radar.domain.uploads import (
    UPLOAD_TMP_PURGE_MINUTES,
    InvalidUploadTransitionError,
    UploadsConfig,
)
from radar.domain.viewer import SystemViewer
from radar.ports import ObjectStore
from radar.repo.db import Database
from radar.repo.uploads import (
    find_object_wanted,
    find_upload_item_state,
    list_upload_items_past_retention,
)
from radar.services.scheduled import run_checked_scheduled_job
from radar.services.uploads import (
    UploadItemChangedError,
    discard_upload_tmp,
    expire_retained_upload_item,
    mark_upload_tmp_for_purge,
    release_stored_pdf,
)

log = structlog.get_logger(__name__)

# 一輪最多處理幾個保留期到了的項目（剩下的下一輪接著做）。
RETENTION_BATCH_LIMIT: Final = 200
# 一項的狀態改不了（不該發生）：這一項略過、算一個錯誤，接著做下一項（不讓一筆壞資料擋住後面的）。
_ITEM_ERRORS: Final = (InvalidUploadTransitionError, UploadItemChangedError)


@dataclass(frozen=True)
class PurgeSetup:
    """清理要的東西（worker 組）。`clock` 給「現在」（有時區）；物件的修改時間與保留期都和它比。"""

    config: UploadsConfig
    object_store: ObjectStore
    prefix: str
    clock: Callable[[], datetime]


@dataclass(frozen=True)
class PurgeResult:
    """一輪做了什麼。`refused` 為真：`pdf/` 沒人要的超過上限；`pdf_unlisted` 為真：物件儲存列不出
    `pdf/`；兩者都是這一輪沒有放掉任何保存的 PDF。`malformed`：檔名不合格式的物件與分段上傳
    （`pdf/` 的不清；`tmp/` 的照刪、照中止）。`errors`：狀態改不了的項目、刪不掉或中止不了的物件
    個數。三者都沒有才送心跳。"""

    tmp_deleted: int = 0
    expired_unstored: int = 0
    uploads_aborted: int = 0
    expired_retention: int = 0
    unwanted_pdfs: int = 0
    pdfs_released: int = 0
    malformed: int = 0
    refused: bool = False
    pdf_unlisted: bool = False
    errors: int = 0

    @property
    def healthy(self) -> bool:
        return not self.refused and not self.pdf_unlisted and self.errors == 0


def purge_uploads(
    actor: SystemViewer,
    database: Database,
    setup: PurgeSetup,
    send_heartbeat: Callable[[str], None],
) -> PurgeResult:
    """清一輪（見模組說明）；`healthy` 才送 `purge-tmp` 的心跳。資料庫錯誤、列不出 `tmp/` 與其他
    不是物件儲存的錯誤寫錯誤日誌、原樣往上丟、不送。"""
    return run_checked_scheduled_job(
        PURGE_TMP.check,
        lambda: _purge_once(actor, database, setup),
        lambda result: result.healthy,
        send_heartbeat,
    )


@dataclass
class _Tally:
    tmp_deleted: int = 0
    expired_unstored: int = 0
    uploads_aborted: int = 0
    expired_retention: int = 0
    malformed: int = 0
    errors: int = 0


def _purge_once(actor: SystemViewer, database: Database, setup: PurgeSetup) -> PurgeResult:
    """`_purge_steps` 丟出例外（資料庫出錯、列不出 `tmp/`、程式錯誤）：寫錯誤日誌（只有錯誤類別，
    例外訊息可能帶整列或網址）、原樣往上丟。"""
    try:
        return _purge_steps(actor, database, setup)
    except Exception as exc:
        log.error("purge-tmp：這一輪中途停下，後面的都不做", error_type=type(exc).__name__)
        raise


def _purge_steps(actor: SystemViewer, database: Database, setup: PurgeSetup) -> PurgeResult:
    now = setup.clock()
    config = setup.config
    tally = _Tally()
    tmp_cutoff = now - timedelta(minutes=UPLOAD_TMP_PURGE_MINUTES)
    listed = _unwanted_pdfs(
        actor, database, setup, now - timedelta(minutes=config.purge_pdf_after_minutes), tally
    )
    pdf_unlisted = listed is None
    unwanted = [] if listed is None else listed
    refused = len(unwanted) > config.purge_max_unwanted_pdfs
    if refused:
        log.error(
            "purge-tmp：pdf/ 沒人要的物件太多，這一輪不放掉保存的 PDF（資料庫可能被還原或接錯）",
            count=len(unwanted),
            limit=config.purge_max_unwanted_pdfs,
        )
    hold_pdfs = refused or pdf_unlisted
    _purge_tmp(actor, database, setup, tmp_cutoff, tally, release_copies=not hold_pdfs)
    _abort_pending(setup, tmp_cutoff, tally)
    released = 0
    if not hold_pdfs:
        _expire_retained(actor, database, setup, now - timedelta(days=config.retention_days), tally)
        for owner_id, object_id in unwanted:
            if _release(database, setup, owner_id, object_id, tally):
                released += 1
    result = PurgeResult(
        tmp_deleted=tally.tmp_deleted,
        expired_unstored=tally.expired_unstored,
        uploads_aborted=tally.uploads_aborted,
        expired_retention=tally.expired_retention,
        unwanted_pdfs=len(unwanted),
        pdfs_released=released,
        malformed=tally.malformed,
        refused=refused,
        pdf_unlisted=pdf_unlisted,
        errors=tally.errors,
    )
    log.info(
        "purge-tmp 做完一輪",
        tmp_deleted=result.tmp_deleted,
        expired_unstored=result.expired_unstored,
        uploads_aborted=result.uploads_aborted,
        expired_retention=result.expired_retention,
        unwanted_pdfs=result.unwanted_pdfs,
        pdfs_released=result.pdfs_released,
        malformed=result.malformed,
        refused=result.refused,
        pdf_unlisted=result.pdf_unlisted,
        errors=result.errors,
    )
    return result


# --- 1. 暫存區 ----------------------------------------------------------------------------------


def _purge_tmp(
    actor: SystemViewer,
    database: Database,
    setup: PurgeSetup,
    cutoff: datetime,
    tally: _Tally,
    *,
    release_copies: bool,
) -> None:
    prefix = setup.prefix
    for listed in setup.object_store.list_objects(upload_tmp_area(prefix)):
        if listed.last_modified > cutoff:
            continue
        item_id = parse_upload_tmp_key(listed.key, prefix=prefix)
        if item_id is None:
            tally.malformed += 1
            log.warning("purge-tmp：暫存區有不認得的物件，照刪")
            _count_discard(
                tally,
                discard_upload_tmp(setup.object_store, prefix=prefix, leftover_key=listed.key),
            )
            continue
        _purge_tmp_item(actor, database, setup, item_id, tally, release_copies=release_copies)


def _purge_tmp_item(
    actor: SystemViewer,
    database: Database,
    setup: PurgeSetup,
    item_id: uuid.UUID,
    tally: _Tally,
    *,
    release_copies: bool,
) -> None:
    """一個放滿時間的暫存檔：有紀錄的先鎖住重讀、該標的標成 `expired`
    （`mark_upload_tmp_for_purge`），交易完成後先刪暫存檔、再放掉保存的位置可能留著的那一份。

    狀態改不了（不該發生）：算一個錯誤；沒勾聲明的暫存檔照刪（紅線：一定要在時間內消失），狀態與
    `tmp_deleted_at` 不動；勾了聲明的不動（暫存檔留著，保存的那一份可能還要從它補搬）。"""
    error_type: str | None = None
    try:
        mark = mark_upload_tmp_for_purge(actor, database, item_id)
    except _ITEM_ERRORS as exc:
        error_type = type(exc).__name__
    if error_type is not None:
        tally.errors += 1
        with database.transaction() as connection:
            state = find_upload_item_state(actor, connection, item_id, lock=False)
        discarded = False
        if state is None or not state.declared:
            discarded = discard_upload_tmp(setup.object_store, prefix=setup.prefix, item_id=item_id)
            _count_discard(tally, discarded)
        # 拿到刪除的結果才記：`tmp_discarded` 是這一輪真的刪掉了（勾了聲明的、刪不掉的都是 False）。
        log.warning(
            "purge-tmp：這一項的狀態改不了，這一輪不改它（沒勾聲明的暫存檔照刪）",
            upload_item_id=str(item_id),
            error_type=error_type,
            tmp_discarded=discarded,
        )
        return
    if mark.expired:
        tally.expired_unstored += 1
    _count_discard(
        tally, discard_upload_tmp(setup.object_store, prefix=setup.prefix, item_id=item_id)
    )
    if release_copies and mark.declared and mark.released and mark.owner_id is not None:
        # 複製進保存的位置、還沒記 `stored_at` 就停下的那一份（沒有的話放掉不在的不算錯；還有人要
        # 的，例如對到論文的，`release_stored_pdf` 查到就不刪）。
        _release(database, setup, mark.owner_id, item_id, tally)


def _count_discard(tally: _Tally, discarded: bool) -> None:
    if discarded:
        tally.tmp_deleted += 1
    else:
        tally.errors += 1


# --- 2. 沒完成的分段上傳 ------------------------------------------------------------------------


def _abort_pending(setup: PurgeSetup, cutoff: datetime, tally: _Tally) -> None:
    prefix = setup.prefix
    store = setup.object_store
    for pending in store.list_pending_uploads(upload_tmp_area(prefix)):
        if pending.initiated >= cutoff:
            continue
        if parse_upload_tmp_key(pending.key, prefix=prefix) is None:
            tally.malformed += 1
            log.warning("purge-tmp：暫存區有不認得的分段上傳，照中止")
        error_type: str | None = None
        try:
            store.abort_pending_upload(pending.key, pending.upload_id)
        except Exception as exc:
            if not store.is_store_error(exc):
                raise
            error_type = type(exc).__name__
        if error_type is not None:
            tally.errors += 1
            log.warning("purge-tmp：沒完成的分段上傳中止不了", error_type=error_type)
            continue
        tally.uploads_aborted += 1


# --- 3. 保留期 ----------------------------------------------------------------------------------


def _expire_retained(
    actor: SystemViewer,
    database: Database,
    setup: PurgeSetup,
    cutoff: datetime,
    tally: _Tally,
) -> None:
    with database.transaction() as connection:
        due = list_upload_items_past_retention(
            actor, connection, cutoff=cutoff, limit=RETENTION_BATCH_LIMIT
        )
    for item in due:
        error_type: str | None = None
        try:
            changed = expire_retained_upload_item(
                actor, database, item.id, owner_id=item.owner_id, cutoff=cutoff
            )
        except _ITEM_ERRORS as exc:
            error_type = type(exc).__name__
            changed = None
        if error_type is not None:
            tally.errors += 1
            log.warning(
                "purge-tmp：這一項的狀態改不了，這一輪略過",
                upload_item_id=str(item.id),
                error_type=error_type,
            )
            continue
        if changed is None:
            continue
        tally.expired_retention += 1
        _release(database, setup, item.owner_id, item.id, tally)


# --- 0／4. pdf/ 補刪 ----------------------------------------------------------------------------


def _unwanted_pdfs(
    actor: SystemViewer,
    database: Database,
    setup: PurgeSetup,
    cutoff: datetime,
    tally: _Tally,
) -> list[tuple[uuid.UUID, uuid.UUID]] | None:
    """放滿時間、檔名合格式、而且沒有任何紀錄還要的物件（上傳者 ID, 物件編號）。全部在一個讀的交易
    裡問：查資料庫失敗時例外往上丟，一個都還沒刪。物件儲存列不出 `pdf/`：寫錯誤日誌、回 None
    （這一輪不放掉任何保存的 PDF，暫存區照清）；其他錯誤往上丟。"""
    prefix = setup.prefix
    store = setup.object_store
    candidates: list[tuple[uuid.UUID, uuid.UUID]] = []
    error_type: str | None = None
    try:
        objects = store.list_objects(stored_pdf_area(prefix))
    except Exception as exc:
        if not store.is_store_error(exc):
            raise
        error_type = type(exc).__name__
    if error_type is not None:
        log.error("purge-tmp：列不出 pdf/，這一輪不放掉保存的 PDF", error_type=error_type)
        return None
    for listed in objects:
        if listed.last_modified > cutoff:
            continue
        parsed = parse_stored_pdf_key(listed.key, prefix=prefix)
        if parsed is None:
            tally.malformed += 1
            log.warning("purge-tmp：pdf/ 有不認得的物件，不清")
            continue
        candidates.append(parsed)
    if not candidates:
        return []
    with database.transaction() as connection:
        return [
            (owner_id, object_id)
            for owner_id, object_id in candidates
            if not find_object_wanted(actor, connection, object_id)
        ]


def _release(
    database: Database,
    setup: PurgeSetup,
    owner_id: uuid.UUID,
    object_id: uuid.UUID,
    tally: _Tally,
) -> bool:
    """交給 `release_stored_pdf`（它先查還有沒有人要，有人要就不刪）；回有沒有送出刪除。只有物件
    儲存的錯誤（`is_store_error`，刪除那一步）記錯誤類別、算一個錯誤、接著做下一個；資料庫出錯與
    其他錯誤原樣往上丟（整輪停下；再查沒成，物件一定沒被刪）。"""
    store = setup.object_store
    error_type: str | None = None
    try:
        return release_stored_pdf(
            database, store, prefix=setup.prefix, owner_id=owner_id, object_id=object_id
        )
    except Exception as exc:
        if not store.is_store_error(exc):
            raise
        error_type = type(exc).__name__
    tally.errors += 1
    log.warning(
        "purge-tmp：保存的 PDF 刪不掉，留給下一輪", object_id=str(object_id), error_type=error_type
    )
    return False
