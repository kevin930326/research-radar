"""上傳：改項目的狀態、放掉保存的 PDF（Story 6.1、ADR-0013、ADR-0075、AD-14、AD-24）。

- `change_upload_item_status`：在一個交易裡鎖住那一列重讀，經
  `repo/uploads.update_upload_item_status`（它自己呼叫 `domain/uploads.plan_transition`）改狀態。
  之後的 Story（辨認、確認、清理）要在同一個交易裡做別的事時，用 `_change_status_in` 同一段程式。
- `release_stored_pdf`：**刪除保存的 PDF 的唯一入口**（架構測試：`radar/` 裡只有這裡呼叫物件儲存的
  `delete`）。呼叫端先在自己的交易裡把紀錄改好（填 `released_at` 或把 `pdf_file` 標成已刪除）、交易
  完成後才呼叫。它先查「這個物件還有沒有人要」（`repo/uploads.find_object_wanted`），有人要就什麼都
  不做；沒人要才刪。查詢的交易結束之後才呼叫物件儲存（不在開著的交易裡呼叫、不上鎖）：「有人要」只會
  變成「沒人要」、不會變回來（資料庫的觸發器守著），所以查一次就夠。刪一個已經不在的物件不算錯。
- 日誌只有 ID，不帶原始檔名。
"""

import uuid

import structlog

from radar.domain.storage_keys import stored_pdf_key
from radar.domain.uploads import UploadItemState, UploadStatus
from radar.domain.viewer import SystemViewer, Viewer
from radar.ports import ObjectStore
from radar.repo.db import Database, DbConnection
from radar.repo.uploads import (
    find_object_wanted,
    find_upload_item_state,
    update_upload_item_status,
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
