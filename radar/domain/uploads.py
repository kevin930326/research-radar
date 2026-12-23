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
- 收檔與讀前幾頁（Story 6.2、6.3、ADR-0078）：上限設定 `UploadsConfig`、兩種配額判斷、檔名標頭的
  解碼、子行程的結束代碼與輸出驗證（`parse_pdf_head`）。
- 成員的決定（Story 6.5a）：可以「不加入」的狀態（`DECLINABLE_STATUSES`）；手填書目的驗證
  （`parse_manual_entry`，當使用者輸入：長度、控制字元、年份範圍、DOI 格式，不收的回那一欄）。
- 論文頁上傳（Story 6.5b）：帶目標論文的批次只和那一篇比（`fits_target`，Kevin 決定 6）；
  `mismatch_confirm` 按「放在這一篇」而那一篇已經有 PDF 的兩條邊（→ `replace_confirm`、
  `duplicate`）。
"""

import json
import re
import unicodedata
import uuid
from collections.abc import Mapping
from dataclasses import dataclass, replace
from datetime import datetime
from enum import StrEnum
from typing import Final
from urllib.parse import unquote

from pydantic import BaseModel, ConfigDict, Field

from radar.domain.fingerprints import named_lock_key
from radar.domain.identifiers import InvalidIdentifierError, normalize_doi
from radar.domain.member_text_characters import is_rejected_character, looks_blank
from radar.domain.paper_rows import PaperRowFacts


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
    # `duplicate`、`replace_confirm`：按「放在這一篇」而那一篇已經有他的 PDF（2026-12-18 補，
    # Story 6.5b）。
    _S.MISMATCH_CONFIRM: frozenset({_S.MATCHED, _S.DUPLICATE, _S.REPLACE_CONFIRM, _S.DECLINED}),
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


class ManualReason(StrEnum):
    """`upload_item.manual_reason`：為什麼要手動處理（Story 6.4、遷移 0032；畫面靠它分得出「這是
    非研究文章」與「認不出來」）。"""

    NOT_FOUND = "not_found"  # DOI 兩邊都查不到、標題也對不到（或外部一直查不了而放棄）
    NON_RESEARCH = "non_research"  # 對到的是非研究文章（勘誤、作者介紹這類；Kevin 決定 7）
    IDENTIFIER_CONFLICT = "identifier_conflict"  # 寫入時識別碼分屬兩篇或同一種識別碼對不上


# 「不加入」（`POST /api/v1/upload-items/decline`，Story 6.5a、ADR-0013「不加入」第 4 點、「保留
# 7 天」第 3 點、「同一篇的第二份 PDF」第 5 點）可以變成 `declined` 的四種狀態；其他狀態略過、
# 不算錯。
DECLINABLE_STATUSES: Final = frozenset(
    {_S.NEEDS_MANUAL, _S.REPLACE_CONFIRM, _S.FAILED, _S.MISMATCH_CONFIRM}
)

# 等使用者確認的狀態（`GET /api/v1/me/status` 的等確認篇數；架構文件「背景進度」：含
# `replace_confirm`、不含 `declined`）。
AWAITING_MEMBER_STATUSES: Final = frozenset(
    {_S.NEEDS_CONFIRM, _S.NEEDS_MANUAL, _S.REPLACE_CONFIRM, _S.MISMATCH_CONFIRM}
)
# 還在處理中的狀態（處理中的上傳數；`lookup_deferred` 算這一批處理完）。
PROCESSING_STATUSES: Final = frozenset({_S.RECEIVED, _S.IDENTIFYING})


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
    # 論文頁上傳的目標論文（Story 6.5b、遷移 0034）：有值的批次只收一份、只和這一篇比。
    target_paper_id: uuid.UUID | None = None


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
    # 對到的論文與要手動處理的原因（Story 6.4、遷移 0032）。
    paper_id: uuid.UUID | None = None
    manual_reason: ManualReason | None = None


# 定時清理（Story 6.6）：暫存區（`tmp/`）的物件放滿、沒完成的分段上傳開始超過幾分鐘就清。固定值、
# 不放設定檔（審查後：設定放寬會讓沒勾聲明的 PDF 超過 75 分鐘才消失）；加上 15 分鐘一輪，最慢
# 75 分鐘。
UPLOAD_TMP_PURGE_MINUTES: Final = 60

# 定時清理刪暫存檔時一起標成 `expired` 的狀態（ADR-0013「三道防線」：還沒讀完、也還沒搬好的，
# `stored_at` 要是空的；轉換表這三條 → `expired` 的邊本來就在）。
TMP_EXPIRING_STATUSES: Final = frozenset({_S.RECEIVED, _S.IDENTIFYING, _S.FAILED})


def expires_with_tmp(state: UploadItemState) -> bool:
    """清掉這一項的暫存檔時要不要一起標成 `expired`：還沒放掉、在 `TMP_EXPIRING_STATUSES`、
    `stored_at` 是空的（已經搬好的不標，ADR-0013「三道防線」）。"""
    return (
        state.released_at is None
        and state.status in TMP_EXPIRING_STATUSES
        and state.stored_at is None
    )


def retention_expired(item: UploadItem, *, declared: bool, cutoff: datetime) -> bool:
    """保留期到了沒（ADR-0013「保留 7 天」第 1、2 點；
    `repo/uploads.list_upload_items_past_retention` 用同一個條件）：還沒放掉、保留期的起算時間
    不晚於 `cutoff`（現在減保留天數），而且是 `replace_confirm`（從開始等確認起算），或勾了
    聲明、已經保存好的 `failed`（從最後一次失敗起算）。"""
    started = item.retention_started_at
    if item.released_at is not None or started is None or started > cutoff:
        return False
    if item.status is _S.REPLACE_CONFIRM:
        return True
    return item.status is _S.FAILED and declared and item.stored_at is not None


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


# --- 收檔與讀 PDF（Story 6.2、6.3、ADR-0078） -------------------------------------------------

MIB: Final = 1024 * 1024
# 有 PDF 還在處理時前端查上傳進度的間隔（秒；`config/uploads.yaml` 的 `status_poll_seconds`
# 的預設）。
DEFAULT_UPLOAD_STATUS_POLL_SECONDS: Final = 5


class UploadsConfig(BaseModel):
    """`config/uploads.yaml`（數字的意思見那份檔案的註解；AD-18，啟動時驗證）。大小的單位是 MiB。"""

    model_config = ConfigDict(frozen=True, extra="forbid")

    max_files_per_batch: int = Field(ge=1, le=1000, strict=True)
    max_file_mib: int = Field(ge=1, le=1024, strict=True)
    quota_mib: int = Field(ge=1, le=1_000_000, strict=True)
    grace_mib: int = Field(ge=0, le=1024, strict=True)
    read_pages: int = Field(ge=1, le=20, strict=True)
    reader_memory_mib: int = Field(ge=64, le=4096, strict=True)
    reader_timeout_seconds: int = Field(ge=1, le=600, strict=True)
    # 上限沿用 4：每份在 api 裡約佔 25 MiB（ADR-0078 §2a 的估算），api 的 `mem_limit` 300 MiB 扣掉
    # 閒置約 116 MiB（ADR-0003 2026-12-07 的實測）剩約 184 MiB，再留一半給其他請求、boto3 與記憶體
    # 碎片，約 92 MiB ÷ 25 MiB ≈ 3.7（`mem_limit` 還是 350 MiB 時約 4.7）。用 2026-12-16
    # 取樣的 173.6 MiB 當閒置只有約 2.5，所以設定值（2）不要調到 3 以上。
    max_concurrent_uploads: int = Field(ge=1, le=4, strict=True)
    receive_idle_seconds: int = Field(ge=1, le=600, strict=True)
    # 上限 1800 秒（Story 6.6 審查後）：分段上傳完成的物件，最後修改時間可能記成開始的時間；暫存區
    # 放滿 `UPLOAD_TMP_PURGE_MINUTES`（60）分鐘就清，收完之後至少留 30 分鐘給辨認工作讀。
    receive_total_seconds: int = Field(ge=1, le=1800, strict=True)
    # 對論文（Story 6.4、ADR-0013「2026-12-17 補」）。數字以 `config/uploads.yaml` 為準；這裡的預設
    # 值和它一樣，只是讓只給收檔、讀檔上限的地方（測試）不用每次都寫。標題比對：分數（`similarity`
    # 與 `word_similarity` 取大的）要大於這個才算候選。
    title_match_min_similarity: float = Field(default=0.5, gt=0, lt=1)
    # 標題太短不比對：正規化後少於幾個字元、少於幾個字。
    title_match_min_chars: int = Field(default=12, ge=1, le=200, strict=True)
    title_match_min_words: int = Field(default=2, ge=1, le=20, strict=True)
    # 外部暫時查不了（`lookup_deferred`）的項目，從收下算起超過幾小時就不再查外部、改用標題比對。
    lookup_give_up_hours: int = Field(default=48, ge=1, le=24 * 30, strict=True)
    # 定時清理（Story 6.6、ADR-0013「保存的 PDF」第 6 點、「三道防線」、「保留 7 天」）。暫存區的
    # 時限不在這裡：固定 `UPLOAD_TMP_PURGE_MINUTES`，不能經設定放寬（沒勾聲明的一定在時間內消失）。
    # `pdf/` 補刪：物件在儲存空間放滿幾分鐘才清（第二道保護：就算紀錄比物件晚出現，剛進來的
    # 也不清）。
    purge_pdf_after_minutes: int = Field(default=60, ge=60, le=24 * 60, strict=True)
    # `pdf/` 補刪：一輪要清的超過這麼多個就一個都不清、寫錯誤日誌、不送心跳（像是接錯資料庫）。
    purge_max_unwanted_pdfs: int = Field(default=20, ge=1, le=1000, strict=True)
    # 保留期（天）：勾了聲明、已保存的 `failed`（從最後一次失敗起算）與 `replace_confirm`
    # （從開始等確認起算）到期變成 `expired`、放掉新的那一份。
    retention_days: int = Field(default=7, ge=1, le=365, strict=True)
    # 畫面要讀的端點（ADR-0013「2026-12-19 補：畫面要讀的端點」）：上傳頁列出最近幾天建立的批次的
    # 全部項目（還沒有結果的不管哪一批都列），到期的取代確認也是到期後列這麼多天（從到期那一刻算）；
    # 前端查上傳進度的間隔（秒，`client-config` 給前端）。
    list_recent_days: int = Field(default=7, ge=1, le=90, strict=True)
    status_poll_seconds: int = Field(
        default=DEFAULT_UPLOAD_STATUS_POLL_SECONDS, ge=1, le=300, strict=True
    )

    @property
    def max_file_bytes(self) -> int:
        return self.max_file_mib * MIB

    @property
    def quota_bytes(self) -> int:
        return self.quota_mib * MIB

    @property
    def grace_bytes(self) -> int:
        return self.grace_mib * MIB

    @property
    def reader_memory_bytes(self) -> int:
        return self.reader_memory_mib * MIB


@dataclass(frozen=True)
class TitleCandidate:
    """標題比對最像的那一篇（不存進 `upload_item`，顯示時即時查）：論文 ID 與分數（0～1）。"""

    paper_id: uuid.UUID
    score: float


@dataclass(frozen=True)
class UploadTarget:
    """論文頁上傳的目標論文（上傳者看得到的那一篇；Story 6.5b）：DOI（正規化後；手填書目是成員
    自己填的那一個）與有沒有被排除。標題不帶出來：比對的分數在資料庫算。"""

    paper_id: uuid.UUID
    dois: frozenset[str]
    excluded: bool


def fits_target(
    *,
    item_doi: str | None,
    target_dois: frozenset[str],
    usable_title: str | None,
    title_score: float | None,
    min_similarity: float,
) -> bool:
    """論文頁上傳的這一份是不是那一篇（Story 6.5b、Kevin 2026-12-18 決定 6）：

    - PDF 讀出 DOI、目標也有 DOI：DOI 一樣才是（不一樣 → 問，`mismatch_confirm`）。
    - 任何一邊沒有 DOI：看標題。PDF 讀出的標題不能比（沒有、太短、太通用、等於期刊名；呼叫端先經
      `usable_match_title`，給 None）→ 相信使用者、直接放；能比 → 分數（和標題候選同一個算法）
      **大於** `min_similarity` 才是，否則問。
    """
    if item_doi is not None and target_dois:
        return item_doi in target_dois
    if usable_title is None:
        return True
    return title_score is not None and title_score > min_similarity


@dataclass(frozen=True)
class MemberUploadCounts:
    """`GET /api/v1/me/status` 的三個上傳數字（只算這位成員自己的）：處理中的、做完還沒看過的批次
    裡的、等確認的。"""

    processing: int
    unseen: int
    awaiting: int


# --- 畫面要讀的上傳項目與已用空間（ADR-0013「2026-12-19 補：畫面要讀的端點」） ---------------

# 上傳頁的清單一次最多回幾項（超過時回最新的這麼多項、`total` 是全部的數目）。一項最多帶兩篇論文
# （對到的或候選、批次的目標），兩百項最多四百篇，一次讀得完（`repo/paper_rows` 一次最多五百篇）。
UPLOAD_LIST_LIMIT: Final = 200


@dataclass(frozen=True)
class ListedUploadItem:
    """上傳頁清單的一項（`repo/uploads.list_upload_page_items` 回的列）：項目、它那一批有沒有勾
    聲明、那一批的目標論文（論文頁上傳才有）。"""

    item: UploadItem
    declared: bool
    target_paper_id: uuid.UUID | None


@dataclass(frozen=True)
class UploadListEntry:
    """上傳頁清單的一項加上畫面要的資料（`services/uploads.list_upload_items`）。三篇論文只放這位
    成員**現在**看得到的（看不到是 None）：`paper` 是項目對到的、`candidate` 是 `needs_confirm`
    現在最像的那一篇、`target_paper` 是批次的目標。`current_pdf` 只在 `replace_confirm`、而且這位
    成員對那一篇還有沒刪的 PDF 時才有（取代確認的「原本的」；「新的」就是 `item`）。

    `pdf_title` 是從 PDF 讀出的標題（驗過的，`checked_read_title`）；沒讀出來，或這一項牽到的論文有
    一篇現在看不到了（例如刪掉的手填書目；候選的例外見 `services/uploads._shown_pdf_title`），是
    None。`is_manual_entry`：`paper` 是不是這位成員自己
    手填的書目。畫面只用這兩個值，不用 `item.title`。

    `has_my_pdf`：這位成員在 `item` 對到的那一篇**現在**還有沒有沒刪的 PDF（不管是不是等確認時的
    那一份，刪掉又重傳也算有）。只有到期的取代確認（`expired`、上一個狀態 `replace_confirm`）才有
    真／假，其他一律 None。"""

    item: UploadItem
    declared: bool
    paper: PaperRowFacts | None = None
    candidate: PaperRowFacts | None = None
    target_paper: PaperRowFacts | None = None
    current_pdf: PdfFile | None = None
    pdf_title: str | None = None
    is_manual_entry: bool = False
    has_my_pdf: bool | None = None


@dataclass(frozen=True)
class UploadList:
    """上傳頁清單：最多 `UPLOAD_LIST_LIMIT` 項（舊到新）與符合條件的總數（大於項數表示還有更早的）。

    Raises:
        ValueError: 項數超過上限、總數比項數少。
    """

    entries: tuple[UploadListEntry, ...]
    total: int

    def __post_init__(self) -> None:
        if len(self.entries) > UPLOAD_LIST_LIMIT:
            raise ValueError(f"一次最多 {UPLOAD_LIST_LIMIT} 項")
        if type(self.total) is not int or self.total < len(self.entries):
            raise ValueError("total 要是整數，而且不少於項數")


@dataclass(frozen=True)
class StorageUsage:
    """已用空間（位元組）與上限：已用的是配額的「已經算進配額的」（`repo/uploads.count_upload_quota`
    的 `counted`，收檔與認出論文的配額檢查用同一個數字），上限是 `UploadsConfig.quota_bytes`。"""

    used_bytes: int
    limit_bytes: int


# 標題比對不用的通用標題（正規化後完全相同就不比對；ADR-0013「2026-12-17 補」）。期刊名另外由呼叫端
# 給（`config/journals.yaml` 的名稱）。
GENERIC_TITLES: Final = frozenset(
    {
        "abstract",
        "about our authors",
        "acknowledgements",
        "acknowledgments",
        "article",
        "book review",
        "book reviews",
        "call for papers",
        "commentary",
        "contents",
        "corrigendum",
        "editorial",
        "editorial board",
        "editor's comments",
        "editors' comments",
        "erratum",
        "foreword",
        "index",
        "introduction",
        "letter to the editor",
        "original article",
        "preface",
        "references",
        "research article",
        "research note",
        "research spotlights",
        "review",
        "table of contents",
        "untitled",
    }
)
_TITLE_SPACES = re.compile(r"\s+")
_TITLE_QUOTES = str.maketrans(dict.fromkeys("‘’‚‛ʼ", "'"))


def normalize_match_title(value: str) -> str:
    """比對用的標題：NFKC、單引號類的彎引號換成 `'`、casefold、連續空白縮成一個、去頭尾空白與結尾的
    句點。雙引號類（“ ”）照 ADR-0022 的同一套規則不換（排除規則也這樣比）；這裡只用來判斷「能不能
    比」（長度、通用標題、期刊名），分數交給 `pg_trgm`，它本來就不看標點。"""
    text = unicodedata.normalize("NFKC", value).translate(_TITLE_QUOTES).casefold()
    return _TITLE_SPACES.sub(" ", text).strip().rstrip(".").strip()


def usable_match_title(
    title: str | None, config: UploadsConfig, *, journal_names: frozenset[str]
) -> str | None:
    """推測的標題拿來比對之前的檢查（Story 6.4）：沒有、太短（少於 `title_match_min_chars` 個字元或
    `title_match_min_words` 個字）、通用的標題（`GENERIC_TITLES`）、等於某本追蹤期刊的名稱
    （`journal_names`，呼叫端給、這裡再正規化一次）都不比對，回 None；否則回原本的標題（比對交給
    資料庫的 `pg_trgm`，它自己不分大小寫、不看標點）。"""
    if title is None:
        return None
    normalized = normalize_match_title(title)
    if (
        len(normalized) < config.title_match_min_chars
        or len(normalized.split(" ")) < config.title_match_min_words
        or normalized in GENERIC_TITLES
        or normalized in {normalize_match_title(name) for name in journal_names}
    ):
        return None
    return title


def title_similarity_band(score: float | None) -> str:
    """DOI 對到之後，PDF 讀出的標題和論文標題的相似度區間（只寫日誌：不寫標題、不寫 DOI）。"""
    if score is None:
        return "none"
    for upper, label in ((0.2, "0-0.2"), (0.4, "0.2-0.4"), (0.6, "0.4-0.6"), (0.8, "0.6-0.8")):
        if score < upper:
            return label
    return "0.8-1"


def upload_owner_lock_key(owner_id: uuid.UUID) -> int:
    """一位上傳者的交易級 advisory lock 鍵（ADR-0013「保存的 PDF」第 8、9 點）：寫 `upload_item`
    前的配額與份數檢查、辨認後的配額檢查都先拿這把鎖，同時收好幾份不會各自都過。名稱帶
    `upload_owner:` 前綴，和其他鎖分在不同的命名空間。"""
    return named_lock_key(f"upload_owner:{uuid.UUID(str(owner_id))}")


def receive_quota_allows(usage: QuotaUsage, size_bytes: int, config: UploadsConfig) -> bool:
    """收檔時的粗檢查（「保存的 PDF」第 8 點）：已經算進配額的＋收進來還沒算的＋這一份，不超過
    「配額＋寬限」。寬限是這位成員總共的額度（前面收進來還沒算的都加在裡面）。"""
    return usage.counted + usage.pending + size_bytes <= config.quota_bytes + config.grace_bytes


def counted_quota_allows(usage: QuotaUsage, size_bytes: int, config: UploadsConfig) -> bool:
    """項目從「還沒算的」變成「算進配額的」時的檢查（「保存的 PDF」第 9 點）：已經算進配額的＋
    這一份，不超過配額（不含寬限）。"""
    return usage.counted + size_bytes <= config.quota_bytes


def replace_quota_allows(
    usage: QuotaUsage, *, old_size: int, new_size: int, config: UploadsConfig
) -> bool:
    """確認取代時的檢查（「同一篇的第二份 PDF」第 4 點、AD-24）：已經算進配額的 − 舊的 ＋ 新的，
    不超過配額（不含寬限）。`usage` 要在舊的標成已刪除**之前**算：那時「已經算進配額的」含舊的、
    不含新的（等確認取代的不算），舊的只在這裡扣一次。舊的已經不在時 `old_size` 是 0。先標刪
    再算的寫法會把舊的扣兩次（1,480 − 25 − 25 ＋ 50 ＝ 1,480 而放行；ADR 的例子，配額
    還是 1,500 時寫的；那一節的測試情境就是擋它）。"""
    return usage.counted - old_size + new_size <= config.quota_bytes


# 原始檔名（`X-Radar-Filename` 標頭，百分比編碼的 UTF-8）：解碼後最多幾個字元；標頭本身最多幾個
# 字元（一個字元最多 4 個位元組，每個位元組編碼成 3 個字元）。
MAX_FILENAME_LENGTH: Final = 255
MAX_FILENAME_HEADER_LENGTH: Final = MAX_FILENAME_LENGTH * 12


class InvalidUploadFilenameError(ValueError):
    """原始檔名不收。訊息固定，不帶檔名（檔名不寫進日誌與錯誤訊息）。"""

    def __init__(self) -> None:
        super().__init__("原始檔名不收")


# 百分比編碼裡不合規的 `%`：後面不是兩個十六進位字元（`unquote` 會把它原樣留著）。
_BAD_PERCENT = re.compile(r"%(?![0-9A-Fa-f]{2})")
# 只有點的檔名（`.`、`..`）：之後下載時當檔名會變成目前或上一層的資料夾。
_DOT_NAMES: Final = frozenset({".", ".."})


def decode_upload_filename(header: str) -> str:
    """`X-Radar-Filename` 的值 → 原始檔名（當使用者輸入驗證）。

    標頭只收 ASCII、最多 `MAX_FILENAME_HEADER_LENGTH` 個字元，每個 `%` 後面都是兩個十六進位字元；
    百分比解碼要是合法的 UTF-8；解碼後轉成 NFC，整串（含頭尾）不含控制字元、看不見的格式字元
    （`member_text_characters` 的共用清單）與路徑分隔字元（`/`、`\\`）；去掉頭尾空白後要有
    1～`MAX_FILENAME_LENGTH` 個字元，不能只有點（`.`、`..`）。

    Raises:
        InvalidUploadFilenameError: 上面任何一項不成立。
    """
    if not isinstance(header, str) or len(header) > MAX_FILENAME_HEADER_LENGTH:
        raise InvalidUploadFilenameError
    if not header.isascii() or _BAD_PERCENT.search(header):
        raise InvalidUploadFilenameError
    try:
        name = unquote(header, encoding="utf-8", errors="strict")
    except UnicodeDecodeError:
        raise InvalidUploadFilenameError from None
    name = unicodedata.normalize("NFC", name)
    # 先看整串再去頭尾空白：`strip` 會把頭尾的換行等控制字元默默去掉。
    if any(char in "/\\" or is_rejected_character(char) for char in name):
        raise InvalidUploadFilenameError
    name = name.strip()
    if not name or len(name) > MAX_FILENAME_LENGTH or looks_blank(name) or name in _DOT_NAMES:
        raise InvalidUploadFilenameError
    return name


# 讀 PDF 的子行程回傳的值（ADR-0078「子行程」）：標題最多幾個字元、頁數上限、DOI 候選最多幾個字元。
MAX_READ_TITLE_LENGTH: Final = 500
MAX_READ_PAGE_COUNT: Final = 100_000
MAX_READ_DOI_LENGTH: Final = 300
# 讀 PDF 的子行程的結束碼（`adapters/pdf/child.py` 用、`adapters/pdf` 認）：0 是讀好了。
# 記憶體分四種：讀的時候在配置的那一刻被位址空間上限擋下（`MemoryError`，只有 Linux）、看門的
# 執行緒取樣看到超過、設不了位址空間的上限（Linux 上不讀）、設上限的期間就配置不了（`MemoryError`，
# 還沒開始讀，不是 PDF 造成的）。父行程前兩種對到 `memory_limit`，細分的原因放在
# `PdfReadError.detail`；後兩種對到 `memory_limit_unavailable`。
READER_EXIT_USAGE: Final = 2
READER_EXIT_UNREADABLE: Final = 3
READER_EXIT_MEMORY: Final = 4
READER_EXIT_MEMORY_SAMPLED: Final = 5
READER_EXIT_LIMIT_UNAVAILABLE: Final = 6
READER_EXIT_LIMIT_SETUP_MEMORY: Final = 7
# 子行程的輸出最多讀幾個位元組（JSON；標題 500 字元的 UTF-8 加上跳脫也放得下）。
MAX_READ_OUTPUT_BYTES: Final = 16 * 1024


class PdfReadFailure(StrEnum):
    """讀 PDF 失敗的原因（只寫日誌；項目一律變成 `failed`）。"""

    UNREADABLE = "unreadable"  # 損壞、加密、不是 PDF、子行程自己出錯、本機檔超過單檔上限
    MEMORY_LIMIT = "memory_limit"  # 超過子行程的記憶體上限
    # Linux：設不了位址空間的上限，或設上限的期間就配置不了；不讀
    MEMORY_LIMIT_UNAVAILABLE = "memory_limit_unavailable"
    TIME_LIMIT = "time_limit"  # 超過子行程的時間上限（整個行程群組被結束）
    OUTPUT_INVALID = "output_invalid"  # 子行程的輸出不是約定的形狀，或超過長度上限


class PdfMemoryGuard(StrEnum):
    """`memory_limit` 是哪一道擋下的（`PdfReadError.detail`，寫進日誌）。"""

    ADDRESS_SPACE = "address_space"  # Linux 的位址空間上限：配置的那一刻失敗
    SAMPLED = "sampled"  # 看門的執行緒取樣看到實際用到的記憶體超過
    KILLED = "killed"  # 被 SIGKILL 結束、不是父行程送的（容器的 OOM killer）


class PdfReadError(Exception):
    """讀 PDF 失敗。訊息只有原因代碼，不帶 PDF 的任何內容。`detail` 是細分的原因（目前只有
    `memory_limit` 用：哪一道擋下的）。"""

    def __init__(self, reason: PdfReadFailure, detail: PdfMemoryGuard | None = None) -> None:
        super().__init__(f"讀 PDF 失敗（{reason.value}）")
        self.reason = reason
        self.detail = detail


@dataclass(frozen=True)
class PdfHead:
    """讀前幾頁得到的：DOI（`normalize_doi` 過的，沒有是 None）、推測的標題（沒有是 None）、
    頁數。"""

    doi: str | None
    title: str | None
    page_count: int


_HEAD_KEYS: Final = frozenset({"doi", "title", "page_count"})


def _encodes(text: str) -> bool:
    try:
        text.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return True


def checked_read_title(value: object) -> str | None:
    """從 PDF 讀出的標題合不合格（當使用者輸入驗證；全站只有這一份）：1～`MAX_READ_TITLE_LENGTH` 個
    字元、不是空白、不含控制字元與看不見的格式字元、編得成 UTF-8 的字串，合格就原樣回；其他（含
    None）回 None。存進去之前（`parse_pdf_head`）與回給畫面之前都經過這裡。"""
    if (
        not isinstance(value, str)
        or len(value) > MAX_READ_TITLE_LENGTH
        or looks_blank(value)
        or any(is_rejected_character(char) for char in value)
        or not _encodes(value)
    ):
        return None
    return value


def parse_pdf_head(payload: bytes) -> PdfHead:
    """子行程的輸出 → `PdfHead`（當使用者輸入驗證：長度、型別、頁數範圍）。

    輸出要是一個 JSON 物件，鍵剛好是 `doi`、`title`、`page_count`：
    - `page_count`：整數（不收布林）、1～`MAX_READ_PAGE_COUNT`。
    - `title`：null，或 `checked_read_title` 收的字串。
    - `doi`：null，或最多 `MAX_READ_DOI_LENGTH` 個字元的字串；用 `normalize_doi` 正規化，看不懂的
      當成沒有（規則式比對本來就可能抓到不是 DOI 的字）。
    - 字串都要編得成 UTF-8（JSON 的 `\\uD800` 這種跳脫會解出落單的代理字元，資料庫存不進去）。

    Raises:
        PdfReadError: 原因 `output_invalid`（超過長度、不是 JSON、數字位數超過 Python 的上限、型別
            或範圍不對、多鍵或少鍵、字串編不成 UTF-8）。
    """
    if not isinstance(payload, bytes) or len(payload) > MAX_READ_OUTPUT_BYTES:
        raise PdfReadError(PdfReadFailure.OUTPUT_INVALID)
    try:
        value = json.loads(payload.decode("utf-8"))
    except ValueError, RecursionError:
        # ValueError 含 UnicodeDecodeError、JSONDecodeError 與超長整數（超過 4300 位）。
        raise PdfReadError(PdfReadFailure.OUTPUT_INVALID) from None
    if not isinstance(value, dict) or set(value) != _HEAD_KEYS:
        raise PdfReadError(PdfReadFailure.OUTPUT_INVALID)
    page_count = value["page_count"]
    if (
        not isinstance(page_count, int)
        or isinstance(page_count, bool)
        or not 1 <= page_count <= MAX_READ_PAGE_COUNT
    ):
        raise PdfReadError(PdfReadFailure.OUTPUT_INVALID)
    title = checked_read_title(value["title"])
    if title is None and value["title"] is not None:
        raise PdfReadError(PdfReadFailure.OUTPUT_INVALID)
    raw_doi = value["doi"]
    if raw_doi is not None and (not isinstance(raw_doi, str) or len(raw_doi) > MAX_READ_DOI_LENGTH):
        raise PdfReadError(PdfReadFailure.OUTPUT_INVALID)
    if raw_doi is not None and not _encodes(raw_doi):
        raise PdfReadError(PdfReadFailure.OUTPUT_INVALID)
    doi: str | None = None
    if raw_doi is not None:
        try:
            doi = normalize_doi(raw_doi)
        except InvalidIdentifierError:
            doi = None
    return PdfHead(doi=doi, title=title, page_count=page_count)


# --- 手填書目（Story 6.5a、ADR-0013「辨認」第 3 點、「2026-12-18 補」） -----------------------

# 每一欄的上限（去頭尾空白之後的字元數）。標題和讀 PDF 推測的標題同一個上限；DOI 和讀出的 DOI
# 同一個。
MAX_MANUAL_TITLE_LENGTH: Final = MAX_READ_TITLE_LENGTH
MAX_MANUAL_AUTHORS: Final = 100
MAX_MANUAL_AUTHOR_LENGTH: Final = 200
MAX_MANUAL_VENUE_LENGTH: Final = 300
MAX_MANUAL_DOI_LENGTH: Final = MAX_READ_DOI_LENGTH
# 年份的範圍：最早 1800 年，最晚到今年的下一年（已排定、還沒出版的那一期）。
MIN_MANUAL_YEAR: Final = 1800


class ManualField(StrEnum):
    """手填書目的欄位（不收時 api 回哪一欄的代碼，畫面才指得出是哪一欄）。"""

    TITLE = "title"
    AUTHORS = "authors"
    YEAR = "year"
    VENUE = "venue"
    DOI = "doi"


class InvalidManualEntryError(ValueError):
    """手填書目有一欄不收。訊息只有欄位名稱，不帶使用者填的值（不寫進日誌與錯誤訊息）。"""

    def __init__(self, field: ManualField) -> None:
        super().__init__(f"手填書目的欄位不收：{field.value}")
        self.field = field


@dataclass(frozen=True)
class ManualEntry:
    """驗過的手填書目（`parse_manual_entry` 的結果）：去頭尾空白、NFC 過的文字；沒填的是 None 或空的
    tuple。`doi` 是 `normalize_doi` 過的值（只存成使用者輸入的文字，**不是**識別碼，不寫進
    `external_id`）。"""

    title: str
    authors: tuple[str, ...]
    year: int | None
    venue: str | None
    doi: str | None


def _manual_text(value: object, field: ManualField, max_length: int) -> str | None:
    """一行文字欄：None 或看起來空白 → None；不是字串、含控制字元或看不見的格式字元（整串、含頭
    尾）、超過上限 → `InvalidManualEntryError`。"""
    if value is None:
        return None
    if not isinstance(value, str):
        raise InvalidManualEntryError(field)
    text = unicodedata.normalize("NFC", value)
    # 先看整串再去頭尾空白：`strip` 會把頭尾的換行等控制字元默默去掉。
    if any(is_rejected_character(char) for char in text):
        raise InvalidManualEntryError(field)
    if looks_blank(text):
        return None
    text = text.strip()
    if len(text) > max_length or not _encodes(text):
        raise InvalidManualEntryError(field)
    return text


def parse_manual_entry(
    *,
    title: object,
    authors: object,
    year: object,
    venue: object,
    doi: object,
    current_year: int,
) -> ManualEntry:
    """成員送來的手填書目 → `ManualEntry`（當使用者輸入驗證，Story 6.5a、AGENTS.md）。

    - 標題：必填；去頭尾空白之後不能是空的，最多 `MAX_MANUAL_TITLE_LENGTH` 個字元。
    - 作者：字串的清單（可以沒有），最多 `MAX_MANUAL_AUTHORS` 位、每位最多
      `MAX_MANUAL_AUTHOR_LENGTH` 個字元；看起來空白的那一格略過。
    - 年份：整數（不收布林），`MIN_MANUAL_YEAR`～`current_year + 1`；可以沒有。
    - 期刊或出處：最多 `MAX_MANUAL_VENUE_LENGTH` 個字元；可以沒有。
    - DOI：可以沒有；有的話最多 `MAX_MANUAL_DOI_LENGTH` 個字元，`normalize_doi` 要認得。
    - 每一欄都不收控制字元與看不見的格式字元（`member_text_characters` 的共用清單）。

    Raises:
        InvalidManualEntryError: 第一個不收的欄位（照上面的順序）。
    """
    clean_title = _manual_text(title, ManualField.TITLE, MAX_MANUAL_TITLE_LENGTH)
    if clean_title is None:
        raise InvalidManualEntryError(ManualField.TITLE)
    if authors is None:
        authors = []
    if not isinstance(authors, list | tuple) or len(authors) > MAX_MANUAL_AUTHORS:
        raise InvalidManualEntryError(ManualField.AUTHORS)
    names: list[str] = []
    for author in authors:
        if author is None:
            raise InvalidManualEntryError(ManualField.AUTHORS)
        name = _manual_text(author, ManualField.AUTHORS, MAX_MANUAL_AUTHOR_LENGTH)
        if name is not None:
            names.append(name)
    clean_year: int | None = None
    if year is not None:
        if (
            not isinstance(year, int)
            or isinstance(year, bool)
            or not MIN_MANUAL_YEAR <= year <= current_year + 1
        ):
            raise InvalidManualEntryError(ManualField.YEAR)
        clean_year = year
    clean_venue = _manual_text(venue, ManualField.VENUE, MAX_MANUAL_VENUE_LENGTH)
    raw_doi = _manual_text(doi, ManualField.DOI, MAX_MANUAL_DOI_LENGTH)
    clean_doi: str | None = None
    if raw_doi is not None:
        try:
            clean_doi = normalize_doi(raw_doi)
        except InvalidIdentifierError:
            raise InvalidManualEntryError(ManualField.DOI) from None
    return ManualEntry(
        title=clean_title,
        authors=tuple(names),
        year=clean_year,
        venue=clean_venue,
        doi=clean_doi,
    )
