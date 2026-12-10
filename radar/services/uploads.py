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
- `identify_upload`（Story 6.3）：辨認工作這一輪做到讀前幾頁（ADR-0078）。
- 日誌只有 ID，不帶原始檔名，也不帶 PDF 的內文。
"""

import uuid
from collections.abc import Callable
from dataclasses import dataclass
from enum import StrEnum
from typing import Final

import structlog

from radar.domain.errors import ErrorCode
from radar.domain.fingerprints import StreamingSha256
from radar.domain.jobs import IDENTIFY_UPLOAD, Enqueue
from radar.domain.permissions import Action, require
from radar.domain.storage_keys import ObjectNotFoundError, stored_pdf_key, upload_tmp_key
from radar.domain.uploads import (
    PdfHead,
    PdfMemoryGuard,
    PdfReadError,
    PdfReadFailure,
    UploadBatch,
    UploadItem,
    UploadItemState,
    UploadsConfig,
    UploadStatus,
    counted_quota_allows,
    decode_upload_filename,
    receive_quota_allows,
    upload_owner_lock_key,
)
from radar.domain.viewer import MemberViewer, SystemViewer, Viewer
from radar.ports import ObjectStore
from radar.repo.db import Database, DbConnection
from radar.repo.uploads import (
    count_upload_batch_items,
    count_upload_quota,
    create_upload_batch,
    create_upload_item,
    find_object_wanted,
    find_upload_batch,
    find_upload_item,
    find_upload_item_state,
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


def discard_upload_tmp(object_store: ObjectStore, *, prefix: str, item_id: uuid.UUID) -> bool:
    """刪掉 `item_id` 的暫存檔（鍵是 `upload_tmp_key(item_id)`）：**刪暫存檔的唯一入口**（架構測試：
    `radar/` 裡只有這裡呼叫 `discard_tmp`）。刪保存的 PDF 仍然只有 `release_stored_pdf`。

    刪不存在的不算錯。物件儲存出錯時只記一筆警告、回 False，不往上丟：呼叫它的地方多半是在收拾
    另一個錯誤。一定要刪掉的（沒勾聲明的讀完之後）由呼叫端看回傳值決定要不要讓工作失敗。
    """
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
    """建批次的參數不合規則（勾了聲明又要分享追蹤範圍外的書目、份數小於 1）。"""


@dataclass(frozen=True)
class UploadReceiveSetup:
    """收檔要的東西。`object_store` 第一次呼叫時才建物件儲存的連線（api 啟動時不建）；`enqueue`
    排入辨認工作（佇列的連線也是第一次用到才開）。"""

    config: UploadsConfig
    object_store: Callable[[], ObjectStore]
    enqueue: Enqueue
    prefix: str


def start_upload_batch(
    actor: MemberViewer,
    database: Database,
    config: UploadsConfig,
    *,
    declared: bool,
    share_out_of_scope: bool,
    file_count: int,
) -> UploadBatch:
    """建一批（擁有者是 `actor`）。`file_count` 是這一批要傳的份數（只用來先擋超過上限的）。

    Raises:
        PermissionDeniedError: `actor` 不能上傳。
        InvalidUploadBatchError: 勾了聲明又要分享（ADR-0013：只有沒勾聲明的批次能分享），或份數
            小於 1。
        UploadRejectedError: 份數超過上限（`upload_too_many_files`）。
    """
    require(actor, Action.UPLOAD_PDF, actor.member_id)
    if file_count < 1 or (declared and share_out_of_scope):
        raise InvalidUploadBatchError("建批次的參數不合規則")
    if file_count > config.max_files_per_batch:
        raise UploadRejectedError(ErrorCode.UPLOAD_TOO_MANY_FILES)
    with database.transaction() as connection:
        batch = create_upload_batch(
            connection,
            owner_id=actor.member_id,
            declared=declared,
            share_out_of_scope=share_out_of_scope,
        )
    log.info("建了一批上傳", upload_batch_id=str(batch.id), declared=declared)
    return batch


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
        if batch is not None and (
            count_upload_batch_items(actor, connection, batch_id) >= config.max_files_per_batch
        ):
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
            if count_upload_batch_items(actor, connection, batch_id) >= config.max_files_per_batch:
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
