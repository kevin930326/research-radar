"""上傳的狀態規則（Story 6.1、ADR-0013、ADR-0075、AD-14、AD-24）。

- `upload_item` 的 13 種狀態（`UploadStatus`）與允許的轉換（`TRANSITIONS`）**只寫在這裡**；
  ADR-0013 的「2026-12-09 補：狀態轉換表」逐列註明依據，內容和這張表一致。
- `plan_transition` 是唯一決定「這一步可不可以、改完長什麼樣」的函式；寫入在
  `repo/uploads.update_upload_item_status`（它自己呼叫這個函式），交易在 `services/uploads.py`。
- 進終點狀態（`TERMINAL_STATUSES`）的那一步同時填 `released_at`（ADR-0013「保存的 PDF」第 4 點）；
  非終點狀態不填。所以「放掉了」⇔「終點狀態」，資料庫也有同一條 CHECK。
- 配額兩群（「保存的 PDF」第 7 點）：`COUNTED_STATUSES`、`PENDING_STATUSES`；查詢在
  `repo/uploads.count_upload_quota`。
- `pdf_file` 的固定選項：`PdfAcquisition`、`PdfVersion`、`PdfProcessing`（ADR-0013「保存的檔案記錄
  什麼」）。
"""

import uuid
from collections.abc import Mapping
from dataclasses import dataclass, replace
from datetime import datetime
from enum import StrEnum
from typing import Final


class UploadStatus(StrEnum):
    """`upload_item.status`／`prior_status` 的值（AD-14 的清單，ADR-0013「每個檔案的狀態」）。"""

    RECEIVED = "received"
    IDENTIFYING = "identifying"
    MATCHED = "matched"
    DUPLICATE = "duplicate"
    NEEDS_CONFIRM = "needs_confirm"
    NEEDS_MANUAL = "needs_manual"
    DECLINED = "declined"
    MISMATCH_CONFIRM = "mismatch_confirm"
    REPLACE_CONFIRM = "replace_confirm"
    OVER_QUOTA = "over_quota"
    LOOKUP_DEFERRED = "lookup_deferred"
    FAILED = "failed"
    EXPIRED = "expired"


_S = UploadStatus

# 新建的項目一律是這個狀態（ADR-0013「傳到一半的檔案」第 2 點）。
INITIAL_STATUS: Final = _S.RECEIVED

# 不能再變的狀態（ADR-0013「保存的 PDF」第 3、4 點、狀態表、AD-24「不加入」）。
TERMINAL_STATUSES: Final = frozenset(
    {_S.MATCHED, _S.DUPLICATE, _S.DECLINED, _S.EXPIRED, _S.OVER_QUOTA}
)

# 允許的轉換：從哪個狀態可以變成哪些狀態。依據見 ADR-0013 的「2026-12-09 補：狀態轉換表」。
TRANSITIONS: Final[Mapping[UploadStatus, frozenset[UploadStatus]]] = {
    _S.RECEIVED: frozenset({_S.IDENTIFYING, _S.EXPIRED}),
    _S.IDENTIFYING: frozenset(
        {
            _S.MATCHED,
            _S.DUPLICATE,
            _S.REPLACE_CONFIRM,
            _S.NEEDS_CONFIRM,
            _S.NEEDS_MANUAL,
            _S.MISMATCH_CONFIRM,
            _S.LOOKUP_DEFERRED,
            _S.FAILED,
            _S.OVER_QUOTA,
            _S.EXPIRED,
        }
    ),
    _S.LOOKUP_DEFERRED: frozenset({_S.IDENTIFYING}),
    _S.NEEDS_CONFIRM: frozenset(
        {_S.MATCHED, _S.DUPLICATE, _S.REPLACE_CONFIRM, _S.NEEDS_MANUAL, _S.OVER_QUOTA}
    ),
    _S.NEEDS_MANUAL: frozenset({_S.MATCHED, _S.DECLINED}),
    _S.MISMATCH_CONFIRM: frozenset({_S.MATCHED, _S.DECLINED}),
    _S.REPLACE_CONFIRM: frozenset({_S.MATCHED, _S.DUPLICATE, _S.DECLINED, _S.EXPIRED}),
    _S.FAILED: frozenset({_S.IDENTIFYING, _S.DECLINED, _S.EXPIRED}),
    _S.MATCHED: frozenset(),
    _S.DUPLICATE: frozenset(),
    _S.DECLINED: frozenset(),
    _S.EXPIRED: frozenset(),
    _S.OVER_QUOTA: frozenset(),
}

# 進這兩個狀態時重新起算保留期（ADR-0013「保留 7 天」第 1 點：失敗從最後一次失敗起算、重試會重新
# 起算；等確認取代從變成 `replace_confirm` 起算）。
RETENTION_STATUSES: Final = frozenset({_S.FAILED, _S.REPLACE_CONFIRM})

# 勾了聲明、`stored_at` 還是空的項目不能進這三個狀態（ADR-0013「同一篇的第二份 PDF」第 1 點：
# 這一節只適用已經保存好的；`duplicate` 是這一節比對的結果）。
REQUIRES_STORED_WHEN_DECLARED: Final = frozenset({_S.MATCHED, _S.DUPLICATE, _S.REPLACE_CONFIRM})

# 收檔、辨認中的項目只有物件還沒保存（`stored_at` 空的）才會過期（ADR-0013「三道防線」）；資料庫的
# CHECK `ck_upload_item_expired_unstored` 是第二道。
EXPIRES_ONLY_UNSTORED_FROM: Final = frozenset({_S.RECEIVED, _S.IDENTIFYING})

# 沒勾聲明的項目不能進這兩個狀態：它不看、不建、不取代 `pdf_file`（ADR-0013「同一篇的第二份 PDF」
# 第 1 點「沒勾聲明的項目不走這一節」、Story 6.4 驗收條件）。
DECLARED_ONLY_STATUSES: Final = frozenset({_S.DUPLICATE, _S.REPLACE_CONFIRM})

# 配額的兩群（ADR-0013「保存的 PDF」第 7 點；只算勾了聲明的）。
COUNTED_STATUSES: Final = frozenset({_S.NEEDS_MANUAL, _S.MISMATCH_CONFIRM, _S.FAILED})
PENDING_STATUSES: Final = frozenset(
    {_S.RECEIVED, _S.IDENTIFYING, _S.NEEDS_CONFIRM, _S.LOOKUP_DEFERRED, _S.REPLACE_CONFIRM}
)


class InvalidUploadTransitionError(Exception):
    """這一步不在允許的轉換裡，或違反聲明與保存的條件。訊息只有狀態值與原因，不含檔名。"""

    def __init__(self, current: UploadStatus, target: UploadStatus, reason: str) -> None:
        super().__init__(f"upload_item 不能從 {current.value} 變成 {target.value}：{reason}")
        self.current = current
        self.target = target
        self.reason = reason


@dataclass(frozen=True)
class UploadItemState:
    """狀態函式要看的那幾欄（鎖住那一列重讀的值）。`declared` 是批次的值。"""

    id: uuid.UUID
    owner_id: uuid.UUID
    declared: bool
    status: UploadStatus
    prior_status: UploadStatus | None
    stored_at: datetime | None
    released_at: datetime | None


@dataclass(frozen=True)
class UploadTransition:
    """一步轉換改完之後的值：`prior_status` 是改之前的狀態；`release` 為真時同一步填
    `released_at`；`start_retention` 為真時同一步把保留期的起算時間設成現在。"""

    current: UploadStatus
    target: UploadStatus
    release: bool
    start_retention: bool

    @property
    def prior_status(self) -> UploadStatus:
        return self.current


def plan_transition(state: UploadItemState, target: UploadStatus) -> UploadTransition:
    """`state` 能不能變成 `target`；能的話回改完的值。

    檢查（任何一項不過就丟例外、什麼都不改）：
    1. `target` 在 `TRANSITIONS[state.status]` 裡（終點狀態沒有任何可去的狀態）。
    2. 已經放掉（`released_at` 有值）的項目不能再變（放掉了只會是終點狀態；這條是第二道）。
    3. 勾了聲明、`stored_at` 是空的：不能變成 `matched`、`duplicate`、`replace_confirm`。
    4. 沒勾聲明：不能變成 `duplicate`、`replace_confirm`。
    5. `received`、`identifying` 的項目 `stored_at` 有值：不能變成 `expired`。

    Raises:
        InvalidUploadTransitionError: 上面任何一項不成立。
    """
    current = UploadStatus(state.status)
    target = UploadStatus(target)
    if target not in TRANSITIONS[current]:
        raise InvalidUploadTransitionError(current, target, "不在允許的轉換裡")
    if state.released_at is not None:
        raise InvalidUploadTransitionError(current, target, "已經放掉的項目不能再變")
    if state.declared and state.stored_at is None and target in REQUIRES_STORED_WHEN_DECLARED:
        raise InvalidUploadTransitionError(current, target, "勾了聲明的 PDF 還沒保存好")
    if not state.declared and target in DECLARED_ONLY_STATUSES:
        raise InvalidUploadTransitionError(current, target, "沒勾聲明的項目不比對既有的 PDF")
    if (
        target is UploadStatus.EXPIRED
        and current in EXPIRES_ONLY_UNSTORED_FROM
        and state.stored_at is not None
    ):
        raise InvalidUploadTransitionError(current, target, "PDF 已經保存好，不會過期")
    return UploadTransition(
        current=current,
        target=target,
        release=target in TERMINAL_STATUSES,
        start_retention=target in RETENTION_STATUSES,
    )


def apply_transition(
    state: UploadItemState, transition: UploadTransition, *, now: datetime
) -> UploadItemState:
    """把 `transition` 套在 `state` 上的結果（和 `repo/uploads.update_upload_item_status` 寫進資料庫
    的一樣）：狀態換成 `target`、`prior_status` 換成改之前的狀態、要放掉時填 `released_at`（已經有值
    就不動）。

    Raises:
        ValueError: `transition` 不是從 `state` 現在的狀態出發。
    """
    if transition.current != state.status:
        raise ValueError("轉換的起點不是這個項目現在的狀態")
    released_at = state.released_at
    if transition.release and released_at is None:
        released_at = now
    return replace(
        state,
        status=transition.target,
        prior_status=transition.prior_status,
        released_at=released_at,
    )


class PdfAcquisition(StrEnum):
    """`pdf_file.acquisition`：怎麼取得的（可以是空的：v1 沒有地方填）。"""

    OPEN_ACCESS = "open_access"
    SUBSCRIPTION = "subscription"
    OTHER = "other"


class PdfVersion(StrEnum):
    """`pdf_file.version`：預印本、作者接受稿、正式版；預設「不確定」。"""

    PREPRINT = "preprint"
    ACCEPTED = "accepted"
    PUBLISHED = "published"
    UNKNOWN = "unknown"


class PdfProcessing(StrEnum):
    """`pdf_file.processing`：v1 只有「只存不擷取」（ADR-0013、FR-13）。"""

    STORE_ONLY = "store_only"


@dataclass(frozen=True)
class QuotaUsage:
    """一位成員的配額用量（位元組；只算勾了聲明的）：`counted` 是已經算進配額的，`pending` 是收進來
    還沒算的。"""

    counted: int
    pending: int


@dataclass(frozen=True)
class UploadBatch:
    """`upload_batch` 的一列（擁有者才讀得到）。"""

    id: uuid.UUID
    owner_id: uuid.UUID
    declared: bool
    share_out_of_scope: bool
    created_at: datetime
    results_seen_at: datetime | None


@dataclass(frozen=True)
class UploadItem:
    """`upload_item` 的一列（擁有者才讀得到）。原始檔名只給畫面，不寫日誌。"""

    id: uuid.UUID
    batch_id: uuid.UUID
    owner_id: uuid.UUID
    status: UploadStatus
    prior_status: UploadStatus | None
    sha256: str
    size_bytes: int
    original_filename: str
    doi: str | None
    title: str | None
    page_count: int | None
    stored_at: datetime | None
    released_at: datetime | None
    tmp_deleted_at: datetime | None
    retention_started_at: datetime | None
    status_changed_at: datetime
    created_at: datetime


@dataclass(frozen=True)
class PdfFile:
    """`pdf_file` 的一列（擁有者才讀得到）。`object_id` 是當初那個上傳項目的 ID。"""

    id: uuid.UUID
    owner_id: uuid.UUID
    paper_id: uuid.UUID
    object_id: uuid.UUID
    sha256: str
    size_bytes: int
    original_filename: str
    page_count: int | None
    uploaded_at: datetime
    acquisition: PdfAcquisition | None
    license: str | None
    declared_at: datetime
    processing: PdfProcessing
    version: PdfVersion
    created_at: datetime
    deleted_at: datetime | None
