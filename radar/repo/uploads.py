"""上傳的三張表（`upload_batch`、`upload_item`、`pdf_file`）：表的定義與唯一的寫入者（Story 6.1、
ADR-0013、ADR-0075、AD-4、AD-24）。

- 三張表都有 NOT NULL 的 `owner_id`；讀取一律帶 `repo/visibility.visible_own_uploads` 的條件
  （成員只讀得到自己的、系統全部、訪客沒有）。
- `upload_item.owner_id` 一定等於它那一批的擁有者：複合外鍵（`batch_id`, `owner_id`）→
  `upload_batch`（`id`, `owner_id`）。`pdf_file.owner_id` 一定等於它接手的那個項目的擁有者：複合外鍵
  （`object_id`, `owner_id`）→ `upload_item`（`id`, `owner_id`）。
- 改 `upload_item` 的狀態只經 `update_upload_item_status`：它自己呼叫
  `domain/uploads.plan_transition`，不在轉換表裡的一步寫不進去。資料庫另外守住「放掉了不能
  變回來」這幾條（遷移 0028 的 CHECK 與觸發器，清單在 ADR-0075）。
- 「這個物件還有沒有人要」（`find_object_wanted`）與「算不算配額」（`count_upload_quota`）各只有
  這一個查詢（ADR-0013「保存的 PDF」第 2、7、10 點）。
- 應用程式角色對三張表都沒有 DELETE（遷移 0028 收回）：列只新增、改狀態或標成已刪除。
- 寫入一律用 `text()` SQL；函式收呼叫端開好的交易連線，不 commit。
"""

import uuid
from collections.abc import Sequence
from datetime import datetime
from typing import Final

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    Column,
    Connection,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    RowMapping,
    Table,
    Text,
    UniqueConstraint,
    Uuid,
    text,
)

from radar.domain.uploads import (
    AWAITING_MEMBER_STATUSES,
    COUNTED_STATUSES,
    INITIAL_STATUS,
    PENDING_STATUSES,
    PROCESSING_STATUSES,
    ListedUploadItem,
    ManualReason,
    MemberUploadCounts,
    PdfAcquisition,
    PdfFile,
    PdfProcessing,
    PdfVersion,
    QuotaUsage,
    UploadBatch,
    UploadItem,
    UploadItemState,
    UploadStatus,
    plan_transition,
)
from radar.domain.viewer import Viewer
from radar.repo.models import Base
from radar.repo.visibility import visible_own_uploads, visible_to_system_only

# --- 表的定義（`alembic check` 拿來和資料庫比對；遷移 0028 建表） -----------------------------

_STATUS_VALUES: Final = (
    "'received', 'identifying', 'matched', 'duplicate', 'needs_confirm', 'needs_manual',"
    " 'declined', 'mismatch_confirm', 'replace_confirm', 'over_quota', 'lookup_deferred',"
    " 'failed', 'expired'"
)
_TERMINAL_VALUES: Final = "'matched', 'duplicate', 'declined', 'expired', 'over_quota'"
_MANUAL_REASON_VALUES: Final = "'not_found', 'non_research', 'identifier_conflict'"

upload_batch_table = Table(
    "upload_batch",
    Base.metadata,
    Column("id", Uuid, primary_key=True, server_default=text("uuidv7()")),
    Column("owner_id", Uuid, ForeignKey("member.id"), nullable=False),
    Column("declared", Boolean, nullable=False),
    Column("share_out_of_scope", Boolean, nullable=False, server_default=text("false")),
    Column("created_at", DateTime(timezone=True), nullable=False, server_default=text("now()")),
    Column("results_seen_at", DateTime(timezone=True)),
    # 論文頁上傳的目標論文（遷移 0034，Story 6.5b）：只有勾了聲明的批次能帶；
    # 建好之後不能改（觸發器）。
    Column("target_paper_id", Uuid, ForeignKey("paper.id"), index=True),
    # 複合外鍵的目標（`upload_item` 的擁有者一定等於這一批的擁有者）。
    UniqueConstraint("id", "owner_id"),
    # 自己的批次照時間列；也當 `owner_id` 外鍵的索引。
    Index("ix_upload_batch_owner_id_created_at", "owner_id", "created_at"),
    CheckConstraint("NOT (declared AND share_out_of_scope)", name="share_requires_undeclared"),
    CheckConstraint("target_paper_id IS NULL OR declared", name="target_requires_declared"),
)

upload_item_table = Table(
    "upload_item",
    Base.metadata,
    # ID 由 api 在開始收檔時產生（ADR-0013「傳到一半的檔案」第 1 點），預設值照全專案的規則。
    Column("id", Uuid, primary_key=True, server_default=text("uuidv7()")),
    Column("batch_id", Uuid, nullable=False),
    Column("owner_id", Uuid, nullable=False),
    Column("status", Text, nullable=False, server_default=text("'received'")),
    Column("prior_status", Text),
    Column("sha256", Text, nullable=False),
    Column("size_bytes", BigInteger, nullable=False),
    Column("original_filename", Text, nullable=False),
    Column("doi", Text),
    Column("title", Text),
    Column("page_count", Integer),
    Column("stored_at", DateTime(timezone=True)),
    Column("released_at", DateTime(timezone=True)),
    # 沒勾聲明的暫存檔刪掉的時間（ADR-0013「三道防線」第 1 道）。
    Column("tmp_deleted_at", DateTime(timezone=True)),
    # 最後一次變成 `failed` 或開始等確認取代的時間（保留期從這裡起算）。
    Column("retention_started_at", DateTime(timezone=True)),
    # 每次改狀態都更新（6.2 登記 sweep 用；`radar/domain/sweep.py` 開頭的條件要 NOT NULL）。
    Column(
        "status_changed_at", DateTime(timezone=True), nullable=False, server_default=text("now()")
    ),
    Column("created_at", DateTime(timezone=True), nullable=False, server_default=text("now()")),
    # 對到的論文（遷移 0032，Story 6.4）：`matched`、`duplicate`、`replace_confirm` 一定有。
    Column("paper_id", Uuid, ForeignKey("paper.id"), index=True),
    # 要手動處理的原因（遷移 0032；`domain/uploads.ManualReason`）。
    Column("manual_reason", Text),
    ForeignKeyConstraint(["batch_id", "owner_id"], ["upload_batch.id", "upload_batch.owner_id"]),
    # 複合外鍵的目標（`pdf_file` 的擁有者一定等於這個項目的擁有者）。
    UniqueConstraint("id", "owner_id"),
    # 外鍵的索引；也用來列出一批的項目。
    Index("ix_upload_item_batch_id_owner_id", "batch_id", "owner_id"),
    # 配額的查詢（一位成員、照狀態分群）。
    Index("ix_upload_item_owner_id_status", "owner_id", "status"),
    CheckConstraint(f"status IN ({_STATUS_VALUES})", name="status_values"),
    CheckConstraint(
        f"prior_status IS NULL OR prior_status IN ({_STATUS_VALUES})", name="prior_status_values"
    ),
    CheckConstraint("prior_status IS NULL OR prior_status <> status", name="prior_status_differs"),
    CheckConstraint("prior_status IS NOT NULL OR status = 'received'", name="initial_status"),
    CheckConstraint(
        f"(released_at IS NOT NULL) = (status IN ({_TERMINAL_VALUES}))",
        name="released_iff_terminal",
    ),
    CheckConstraint(
        "status NOT IN ('failed', 'replace_confirm') OR retention_started_at IS NOT NULL",
        name="retention_when_waiting",
    ),
    # 收檔、辨認中的項目只有物件還沒保存（`stored_at` 空的）才會過期（ADR-0013「三道防線」）。
    CheckConstraint(
        "NOT (status = 'expired' AND prior_status IN ('received', 'identifying')"
        " AND stored_at IS NOT NULL)",
        name="expired_unstored",
    ),
    CheckConstraint("sha256 ~ '^[0-9a-f]{64}$'", name="sha256_format"),
    CheckConstraint("size_bytes > 0", name="size_positive"),
    CheckConstraint("length(original_filename) > 0", name="original_filename_not_empty"),
    CheckConstraint("page_count IS NULL OR page_count > 0", name="page_count_positive"),
    CheckConstraint(
        f"manual_reason IS NULL OR manual_reason IN ({_MANUAL_REASON_VALUES})",
        name="manual_reason_values",
    ),
    CheckConstraint(
        "status NOT IN ('matched', 'duplicate', 'replace_confirm') OR paper_id IS NOT NULL",
        name="paper_when_matched",
    ),
)

pdf_file_table = Table(
    "pdf_file",
    Base.metadata,
    Column("id", Uuid, primary_key=True, server_default=text("uuidv7()")),
    Column("owner_id", Uuid, nullable=False),
    Column("paper_id", Uuid, ForeignKey("paper.id"), nullable=False, index=True),
    # 物件編號：當初那個上傳項目的 ID（存放位置由它決定，一個物件只對一筆）。
    Column("object_id", Uuid, nullable=False),
    Column("sha256", Text, nullable=False),
    Column("size_bytes", BigInteger, nullable=False),
    Column("original_filename", Text, nullable=False),
    Column("page_count", Integer),
    Column("uploaded_at", DateTime(timezone=True), nullable=False),
    Column("acquisition", Text),
    Column("license", Text),
    Column("declared_at", DateTime(timezone=True), nullable=False),
    Column("processing", Text, nullable=False, server_default=text("'store_only'")),
    Column("version", Text, nullable=False, server_default=text("'unknown'")),
    Column("created_at", DateTime(timezone=True), nullable=False, server_default=text("now()")),
    # 檔案刪除後列要留著（AD-26 的例外）；填了不能清空（觸發器）。
    Column("deleted_at", DateTime(timezone=True)),
    ForeignKeyConstraint(["object_id", "owner_id"], ["upload_item.id", "upload_item.owner_id"]),
    UniqueConstraint("object_id"),
    # 外鍵（`object_id`, `owner_id`）的完整索引。
    Index("ix_pdf_file_object_id_owner_id", "object_id", "owner_id"),
    # 一位成員對一篇論文只有一份還沒刪的（ADR-0013「同一篇的第二份 PDF」第 7 點）。
    Index(
        "uq_pdf_file_owner_id_paper_id_live",
        "owner_id",
        "paper_id",
        unique=True,
        postgresql_where=text("deleted_at IS NULL"),
    ),
    CheckConstraint(
        "acquisition IS NULL OR acquisition IN ('open_access', 'subscription', 'other')",
        name="acquisition_values",
    ),
    CheckConstraint("processing IN ('store_only')", name="processing_values"),
    CheckConstraint(
        "version IN ('preprint', 'accepted', 'published', 'unknown')", name="version_values"
    ),
    CheckConstraint("sha256 ~ '^[0-9a-f]{64}$'", name="sha256_format"),
    CheckConstraint("size_bytes > 0", name="size_positive"),
    CheckConstraint("length(original_filename) > 0", name="original_filename_not_empty"),
    CheckConstraint("page_count IS NULL OR page_count > 0", name="page_count_positive"),
)

# --- SQL ----------------------------------------------------------------------------------

_BATCH_COLUMNS: Final = (
    "id, owner_id, declared, share_out_of_scope, created_at, results_seen_at, target_paper_id"
)
_ITEM_COLUMNS: Final = (
    "id, batch_id, owner_id, status, prior_status, sha256, size_bytes, original_filename, doi,"
    " title, page_count, stored_at, released_at, tmp_deleted_at, retention_started_at,"
    " status_changed_at, created_at, paper_id, manual_reason"
)
_PDF_COLUMNS: Final = (
    "id, owner_id, paper_id, object_id, sha256, size_bytes, original_filename, page_count,"
    " uploaded_at, acquisition, license, declared_at, processing, version, created_at, deleted_at"
)
_STATE_COLUMNS: Final = "id, owner_id, status, prior_status, stored_at, released_at"
_COUNTED: Final = tuple(sorted(status.value for status in COUNTED_STATUSES))
_PROCESSING: Final = tuple(sorted(status.value for status in PROCESSING_STATUSES))
_AWAITING: Final = tuple(sorted(status.value for status in AWAITING_MEMBER_STATUSES))
_PENDING: Final = tuple(sorted(status.value for status in PENDING_STATUSES))


def _batch(row: RowMapping) -> UploadBatch:
    return UploadBatch(
        id=row["id"],
        owner_id=row["owner_id"],
        declared=row["declared"],
        share_out_of_scope=row["share_out_of_scope"],
        created_at=row["created_at"],
        results_seen_at=row["results_seen_at"],
        target_paper_id=row["target_paper_id"],
    )


def _optional_status(value: str | None) -> UploadStatus | None:
    return None if value is None else UploadStatus(value)


def _item(row: RowMapping) -> UploadItem:
    return UploadItem(
        id=row["id"],
        batch_id=row["batch_id"],
        owner_id=row["owner_id"],
        status=UploadStatus(row["status"]),
        prior_status=_optional_status(row["prior_status"]),
        sha256=row["sha256"],
        size_bytes=row["size_bytes"],
        original_filename=row["original_filename"],
        doi=row["doi"],
        title=row["title"],
        page_count=row["page_count"],
        stored_at=row["stored_at"],
        released_at=row["released_at"],
        tmp_deleted_at=row["tmp_deleted_at"],
        retention_started_at=row["retention_started_at"],
        status_changed_at=row["status_changed_at"],
        created_at=row["created_at"],
        paper_id=row["paper_id"],
        manual_reason=None if row["manual_reason"] is None else ManualReason(row["manual_reason"]),
    )


def _state(row: RowMapping, *, declared: bool) -> UploadItemState:
    return UploadItemState(
        id=row["id"],
        owner_id=row["owner_id"],
        declared=declared,
        status=UploadStatus(row["status"]),
        prior_status=_optional_status(row["prior_status"]),
        stored_at=row["stored_at"],
        released_at=row["released_at"],
    )


def _pdf_file(row: RowMapping) -> PdfFile:
    acquisition = row["acquisition"]
    return PdfFile(
        id=row["id"],
        owner_id=row["owner_id"],
        paper_id=row["paper_id"],
        object_id=row["object_id"],
        sha256=row["sha256"],
        size_bytes=row["size_bytes"],
        original_filename=row["original_filename"],
        page_count=row["page_count"],
        uploaded_at=row["uploaded_at"],
        acquisition=None if acquisition is None else PdfAcquisition(acquisition),
        license=row["license"],
        declared_at=row["declared_at"],
        processing=PdfProcessing(row["processing"]),
        version=PdfVersion(row["version"]),
        created_at=row["created_at"],
        deleted_at=row["deleted_at"],
    )


# --- 寫入 ---------------------------------------------------------------------------------


def create_upload_batch(
    connection: Connection,
    *,
    owner_id: uuid.UUID,
    declared: bool,
    share_out_of_scope: bool,
    target_paper_id: uuid.UUID | None = None,
) -> UploadBatch:
    """新增一批（`share_out_of_scope` 只有 `declared` 為假時可以為真；`target_paper_id` 只有
    `declared` 為真時可以有值；兩條都由資料庫的 CHECK 擋）。目標看不看得到由呼叫端先查
    （`repo/papers.find_upload_target`）。不 commit。"""
    row = (
        connection.execute(
            text(
                "INSERT INTO upload_batch (owner_id, declared, share_out_of_scope, target_paper_id)"
                f" VALUES (:owner_id, :declared, :share, :target) RETURNING {_BATCH_COLUMNS}"
            ),
            {
                "owner_id": owner_id,
                "declared": declared,
                "share": share_out_of_scope,
                "target": target_paper_id,
            },
        )
        .mappings()
        .one()
    )
    return _batch(row)


def create_upload_item(
    connection: Connection,
    *,
    item_id: uuid.UUID,
    batch_id: uuid.UUID,
    owner_id: uuid.UUID,
    sha256: str,
    size_bytes: int,
    original_filename: str,
) -> UploadItem:
    """新增一個項目，狀態一律是 `received`（ADR-0013「傳到一半的檔案」第 2 點）。`item_id` 是 api
    開始收檔時產生的那一個。`owner_id` 和批次的擁有者不同時被複合外鍵擋下。不 commit。"""
    row = (
        connection.execute(
            text(
                "INSERT INTO upload_item"
                " (id, batch_id, owner_id, status, sha256, size_bytes, original_filename)"
                " VALUES (:id, :batch_id, :owner_id, :status, :sha256, :size_bytes, :filename)"
                f" RETURNING {_ITEM_COLUMNS}"
            ),
            {
                "id": item_id,
                "batch_id": batch_id,
                "owner_id": owner_id,
                "status": INITIAL_STATUS.value,
                "sha256": sha256,
                "size_bytes": size_bytes,
                "filename": original_filename,
            },
        )
        .mappings()
        .one()
    )
    return _item(row)


def update_upload_item_status(
    connection: Connection, state: UploadItemState, target: UploadStatus
) -> UploadItemState | None:
    """把項目從 `state.status` 改成 `target`：**改 `upload_item` 狀態的唯一函式**。

    先經 `plan_transition` 檢查（不在轉換表裡、已經放掉、聲明與保存的條件不符都丟例外，
    什麼都不寫）；再一句 UPDATE 寫入：`status`、`prior_status`（改之前的值）、`status_changed_at`
    （現在）、要放掉時 `released_at`、進 `failed`／`replace_confirm` 時 `retention_started_at`。
    「現在」只取一次（`clock_timestamp()`，拿到列鎖之後的這一刻），同一步寫下的幾個時間完全相同。

    `state` 要是呼叫端在同一個交易裡鎖住重讀的值（`find_upload_item_state(..., lock=True)`）。UPDATE
    另外比對狀態與 `released_at` 沒變；對不上（不該發生，鎖住時不會）回 None、什麼都沒寫。
    不 commit。

    Raises:
        InvalidUploadTransitionError: 這一步不允許。
    """
    transition = plan_transition(state, target)
    row = (
        connection.execute(
            text(
                "UPDATE upload_item SET status = :target, prior_status = :current,"
                " status_changed_at = moment.changed_at,"
                " released_at = CASE WHEN :release THEN moment.changed_at ELSE released_at END,"
                " retention_started_at = CASE WHEN :retention THEN moment.changed_at"
                " ELSE retention_started_at END"
                " FROM (SELECT clock_timestamp() AS changed_at) AS moment"
                " WHERE id = :id AND status = :current AND released_at IS NULL"
                f" RETURNING {_STATE_COLUMNS}"
            ),
            {
                "id": state.id,
                "target": transition.target.value,
                "current": transition.current.value,
                "release": transition.release,
                "retention": transition.start_retention,
            },
        )
        .mappings()
        .one_or_none()
    )
    return None if row is None else _state(row, declared=state.declared)


def update_upload_item_stored(connection: Connection, item_id: uuid.UUID) -> bool:
    """記下勾了聲明的 PDF 搬好的時間（`stored_at`，ADR-0013「傳到一半的檔案」第 4 點第 (2) 步）。

    呼叫端在同一個交易裡先鎖住這一列重讀、確認還沒放掉；這裡再比對 `stored_at` 是空的、
    `released_at` 是空的，對不上回 False、什麼都沒寫（已經記過了，或同時被放掉）。不 commit。
    """
    row = connection.execute(
        text(
            "UPDATE upload_item SET stored_at = clock_timestamp()"
            " WHERE id = :id AND stored_at IS NULL AND released_at IS NULL RETURNING id"
        ),
        {"id": item_id},
    ).one_or_none()
    return row is not None


def update_upload_item_tmp_deleted(connection: Connection, item_id: uuid.UUID) -> bool:
    """記下沒勾聲明的暫存檔刪掉的時間（`tmp_deleted_at`，ADR-0013「三道防線」第 1 道、FR-49）。

    已經記過的回 False、不改（資料庫的觸發器也不准改）。不 commit。
    """
    row = connection.execute(
        text(
            "UPDATE upload_item SET tmp_deleted_at = clock_timestamp()"
            " WHERE id = :id AND tmp_deleted_at IS NULL RETURNING id"
        ),
        {"id": item_id},
    ).one_or_none()
    return row is not None


def update_upload_item_reading(
    connection: Connection,
    item_id: uuid.UUID,
    *,
    doi: str | None,
    title: str | None,
    page_count: int,
) -> bool:
    """存讀 PDF 得到的 DOI、推測的標題、頁數（Story 6.3）。值要是 `domain/uploads.parse_pdf_head`
    驗過的。只寫還沒放掉、還沒存過頁數的項目；對不上回 False、什麼都沒寫。不改狀態。不 commit。
    """
    row = connection.execute(
        text(
            "UPDATE upload_item SET doi = :doi, title = :title, page_count = :page_count"
            " WHERE id = :id AND released_at IS NULL AND page_count IS NULL RETURNING id"
        ),
        {"id": item_id, "doi": doi, "title": title, "page_count": page_count},
    ).one_or_none()
    return row is not None


def update_upload_item_outcome(
    connection: Connection,
    item_id: uuid.UUID,
    *,
    paper_id: uuid.UUID | None,
    manual_reason: ManualReason | None,
) -> bool:
    """記下對到的論文與要手動處理的原因（Story 6.4、遷移 0032）。要在同一個交易裡**改狀態之前**
    呼叫：`matched`、`duplicate`、`replace_confirm` 一定有對到的論文（CHECK 一句一句檢查）。
    只寫還沒放掉的項目；對不上回 False。不 commit。"""
    row = connection.execute(
        text(
            "UPDATE upload_item SET paper_id = :paper_id, manual_reason = :reason"
            " WHERE id = :id AND released_at IS NULL RETURNING id"
        ),
        {
            "id": item_id,
            "paper_id": paper_id,
            "reason": None if manual_reason is None else ManualReason(manual_reason).value,
        },
    ).one_or_none()
    return row is not None


def create_pdf_file(
    connection: Connection,
    item: UploadItem,
    *,
    paper_id: uuid.UUID,
    declared_at: datetime,
) -> PdfFile:
    """項目交給 `pdf_file`（ADR-0013「保存的 PDF」第 1 點）：物件編號是這個項目的 ID（接手同一個
    物件，不搬）；SHA-256、大小、原始檔名、頁數從項目帶過來，上傳時間是項目建立的時間，下載聲明的
    時間是批次建立的時間（聲明在建批次時勾）。資料庫的觸發器只准交接還沒放掉、勾了聲明、已經保存好
    的項目；一位成員對一篇只有一份還沒刪的（部分唯一索引）。不 commit。"""
    row = (
        connection.execute(
            text(
                "INSERT INTO pdf_file (owner_id, paper_id, object_id, sha256, size_bytes,"
                " original_filename, page_count, uploaded_at, declared_at)"
                " VALUES (:owner_id, :paper_id, :object_id, :sha256, :size_bytes, :filename,"
                f" :page_count, :uploaded_at, :declared_at) RETURNING {_PDF_COLUMNS}"
            ),
            {
                "owner_id": item.owner_id,
                "paper_id": paper_id,
                "object_id": item.id,
                "sha256": item.sha256,
                "size_bytes": item.size_bytes,
                "filename": item.original_filename,
                "page_count": item.page_count,
                "uploaded_at": item.created_at,
                "declared_at": declared_at,
            },
        )
        .mappings()
        .one()
    )
    return _pdf_file(row)


def update_pdf_file_deleted(connection: Connection, pdf_file_id: uuid.UUID) -> bool:
    """把這一份 `pdf_file` 標成已刪除（`deleted_at`，AD-26 的例外：列留著）。確認取代時舊的那一份用
    （Story 6.5b、ADR-0013「同一篇的第二份 PDF」第 4 點）：呼叫端在同一個交易裡先鎖住它
    （`find_live_pdf_file(..., lock=True)`）、算過配額、把整列複製到 `deleted_record`；交易完成
    之後才用它的物件編號呼叫 `release_stored_pdf`。已經刪過的回 False、不改（觸發器也不准改）。
    不 commit。
    """
    row = connection.execute(
        text(
            "UPDATE pdf_file SET deleted_at = clock_timestamp()"
            " WHERE id = :id AND deleted_at IS NULL RETURNING id"
        ),
        {"id": pdf_file_id},
    ).one_or_none()
    return row is not None


def update_upload_batch_seen(connection: Connection, batch_id: uuid.UUID) -> datetime | None:
    """記下這一批「看過了」的時間（只記第一次，重複呼叫不改）；回記下的時間（已經記過的回原本的）。
    呼叫端先鎖住這一批並確認是自己的、沒有處理中的項目。不 commit。"""
    value: datetime | None = connection.execute(
        text(
            "UPDATE upload_batch SET results_seen_at = COALESCE(results_seen_at, clock_timestamp())"
            " WHERE id = :id RETURNING results_seen_at"
        ),
        {"id": batch_id},
    ).scalar_one_or_none()
    return value


# --- 讀取 ---------------------------------------------------------------------------------


def find_upload_batch(
    viewer: Viewer, connection: Connection, batch_id: uuid.UUID
) -> UploadBatch | None:
    """`viewer` 看得到的那一批；不存在或是別人的回 None。"""
    visible = visible_own_uploads(viewer, alias="upload_batch")
    row = (
        connection.execute(
            text(f"SELECT {_BATCH_COLUMNS} FROM upload_batch WHERE {visible} AND id = :id"),
            {"id": batch_id},
        )
        .mappings()
        .one_or_none()
    )
    return None if row is None else _batch(row)


def find_upload_item(
    viewer: Viewer, connection: Connection, item_id: uuid.UUID
) -> UploadItem | None:
    """`viewer` 看得到的那一個項目；不存在或是別人的回 None。"""
    visible = visible_own_uploads(viewer, alias="upload_item")
    row = (
        connection.execute(
            text(f"SELECT {_ITEM_COLUMNS} FROM upload_item WHERE {visible} AND id = :id"),
            {"id": item_id},
        )
        .mappings()
        .one_or_none()
    )
    return None if row is None else _item(row)


def find_upload_item_state(
    viewer: Viewer, connection: Connection, item_id: uuid.UUID, *, lock: bool
) -> UploadItemState | None:
    """狀態函式要看的值（含批次的 `declared`）；不存在或是別人的回 None。`lock` 為真時鎖住這一列
    （`FOR UPDATE OF upload_item`，交易結束才放），給接著呼叫 `update_upload_item_status` 用。"""
    visible = visible_own_uploads(viewer, alias="upload_item")
    columns = ", ".join(f"upload_item.{name.strip()}" for name in _STATE_COLUMNS.split(","))
    suffix = " FOR UPDATE OF upload_item" if lock else ""
    row = (
        connection.execute(
            text(
                f"SELECT {columns}, upload_batch.declared FROM upload_item"
                " JOIN upload_batch ON upload_batch.id = upload_item.batch_id"
                f" WHERE {visible} AND upload_item.id = :id{suffix}"
            ),
            {"id": item_id},
        )
        .mappings()
        .one_or_none()
    )
    return None if row is None else _state(row, declared=row["declared"])


def find_live_pdf_file(
    viewer: Viewer,
    connection: Connection,
    *,
    owner_id: uuid.UUID,
    paper_id: uuid.UUID,
    lock: bool,
) -> PdfFile | None:
    """`owner_id` 對 `paper_id` 還沒刪的那一份 `pdf_file`（最多一份）；沒有回 None。`lock` 為真時
    鎖住那一列（同時有人要把它標成已刪除時等那個交易結束）。"""
    visible = visible_own_uploads(viewer, alias="pdf_file")
    suffix = " FOR UPDATE" if lock else ""
    row = (
        connection.execute(
            text(
                f"SELECT {_PDF_COLUMNS} FROM pdf_file WHERE {visible}"
                " AND owner_id = :owner_id AND paper_id = :paper_id AND deleted_at IS NULL"
                f"{suffix}"
            ),
            {"owner_id": owner_id, "paper_id": paper_id},
        )
        .mappings()
        .one_or_none()
    )
    return None if row is None else _pdf_file(row)


def find_pdf_file_record(
    viewer: Viewer, connection: Connection, pdf_file_id: uuid.UUID
) -> dict[str, object] | None:
    """`viewer` 看得到的這一份 `pdf_file` 整列（`to_jsonb`，欄位名 → 值）；不在回 None。確認取代時
    交給 `repo/deleted_records.create_deleted_record_copy` 寫 AD-26 的紀錄副本（Story 6.5b）：上傳的
    表只在這個模組讀、`deleted_record` 只在那個模組寫（兩條架構測試），所以分成讀與寫兩步，呼叫端
    在同一個交易裡、已經鎖住這一列（`find_live_pdf_file(..., lock=True)`）。"""
    visible = visible_own_uploads(viewer, alias="pdf_file")
    content = connection.execute(
        text(f"SELECT to_jsonb(pdf_file) FROM pdf_file WHERE {visible} AND id = :id"),
        {"id": pdf_file_id},
    ).scalar_one_or_none()
    return None if content is None else dict(content)


def list_deleted_pdf_file_objects(
    viewer: Viewer, connection: Connection, *, owner_id: uuid.UUID, paper_id: uuid.UUID
) -> list[uuid.UUID]:
    """`owner_id` 對 `paper_id` 已經標成已刪除的 `pdf_file` 的物件編號（照建立時間）。確認取代之後
    重按一次時，用來再放一次被換掉的那一份（交易完成、放掉之前當掉；`release_stored_pdf` 還有人要就
    不刪、已經不在不算錯，所以多放幾次都一樣）。"""
    visible = visible_own_uploads(viewer, alias="pdf_file")
    rows = connection.execute(
        text(
            f"SELECT object_id FROM pdf_file WHERE {visible} AND owner_id = :owner_id"
            " AND paper_id = :paper_id AND deleted_at IS NOT NULL ORDER BY created_at, id"
        ),
        {"owner_id": owner_id, "paper_id": paper_id},
    ).all()
    return [uuid.UUID(str(object_id)) for (object_id,) in rows]


def list_upload_items_past_retention(
    viewer: Viewer, connection: Connection, *, cutoff: datetime, limit: int
) -> list[UploadItem]:
    """保留期到了的項目（Story 6.6、ADR-0013「保留 7 天」第 1、2 點；和
    `domain/uploads.retention_expired` 同一個條件）：還沒放掉、保留期的起算時間不晚於 `cutoff`，
    而且是 `replace_confirm`，或勾了聲明、已經保存好的 `failed`。照起算時間、ID 排序，最多 `limit`
    筆。只給 `SystemViewer`（清理是系統的事）；不上鎖（呼叫端逐項鎖住重讀再改）。

    Raises:
        TypeError: `viewer` 不是 `SystemViewer`。
    """
    system_only = visible_to_system_only(viewer)
    columns = ", ".join(f"upload_item.{name.strip()}" for name in _ITEM_COLUMNS.split(","))
    rows = (
        connection.execute(
            text(
                f"SELECT {columns} FROM upload_item"
                " JOIN upload_batch ON upload_batch.id = upload_item.batch_id"
                f" WHERE {system_only} AND upload_item.released_at IS NULL"
                " AND upload_item.retention_started_at <= :cutoff"
                " AND (upload_item.status = :waiting OR (upload_item.status = :failed"
                " AND upload_batch.declared AND upload_item.stored_at IS NOT NULL))"
                " ORDER BY upload_item.retention_started_at, upload_item.id LIMIT :limit"
            ),
            {
                "cutoff": cutoff,
                "waiting": UploadStatus.REPLACE_CONFIRM.value,
                "failed": UploadStatus.FAILED.value,
                "limit": limit,
            },
        )
        .mappings()
        .all()
    )
    return [_item(row) for row in rows]


def find_upload_batch_for_seen(
    viewer: Viewer, connection: Connection, batch_id: uuid.UUID
) -> tuple[UploadBatch, int] | None:
    """「這一批看過了」要看的：鎖住 `viewer` 自己的這一批（`FOR UPDATE`），回這一批與它還在處理中
    （`received`、`identifying`）的項目數；不存在或是別人的回 None。"""
    visible = visible_own_uploads(viewer, alias="upload_batch")
    row = (
        connection.execute(
            text(
                f"SELECT {_BATCH_COLUMNS} FROM upload_batch WHERE {visible} AND id = :id FOR UPDATE"
            ),
            {"id": batch_id},
        )
        .mappings()
        .one_or_none()
    )
    if row is None:
        return None
    processing: int = connection.execute(
        text(
            "SELECT count(*) FROM upload_item"
            " WHERE batch_id = :id AND owner_id = :owner_id AND status = ANY (:processing)"
        ),
        {"id": batch_id, "owner_id": row["owner_id"], "processing": list(_PROCESSING)},
    ).scalar_one()
    return _batch(row), processing


def count_member_upload_status(viewer: Viewer, connection: Connection) -> MemberUploadCounts:
    """`GET /api/v1/me/status` 的三個上傳數字，一句查完（架構文件「背景進度」；`viewer` 只看得到自己
    的，系統身分看全部、訪客 0）：

    - 處理中：`received`、`identifying` 的項目。
    - 做完還沒看過：還沒記「看過了」、而且沒有處理中項目的批次裡的項目（`lookup_deferred`
      算處理完）。
    - 等確認：`needs_confirm`、`needs_manual`、`replace_confirm`、`mismatch_confirm`（不含
      `declined`）。

    走 `ix_upload_item_owner_id_status`（照擁有者）與批次的主鍵。
    """
    item_visible = visible_own_uploads(viewer, alias="upload_item")
    batch_visible = visible_own_uploads(viewer, alias="upload_batch")
    row = (
        connection.execute(
            text(
                "WITH per_batch AS ("
                " SELECT upload_item.batch_id, count(*) AS items,"
                " count(*) FILTER (WHERE upload_item.status = ANY (:processing)) AS processing,"
                " count(*) FILTER (WHERE upload_item.status = ANY (:awaiting)) AS awaiting"
                f" FROM upload_item WHERE {item_visible} GROUP BY upload_item.batch_id)"
                " SELECT COALESCE(sum(per_batch.processing), 0) AS processing,"
                " COALESCE(sum(per_batch.items) FILTER (WHERE per_batch.processing = 0"
                " AND upload_batch.results_seen_at IS NULL), 0) AS unseen,"
                " COALESCE(sum(per_batch.awaiting), 0) AS awaiting"
                " FROM per_batch JOIN upload_batch ON upload_batch.id = per_batch.batch_id"
                f" WHERE {batch_visible}"
            ),
            {"processing": list(_PROCESSING), "awaiting": list(_AWAITING)},
        )
        .mappings()
        .one()
    )
    return MemberUploadCounts(
        processing=int(row["processing"]), unseen=int(row["unseen"]), awaiting=int(row["awaiting"])
    )


def find_pdf_file(
    viewer: Viewer, connection: Connection, pdf_file_id: uuid.UUID, *, lock: bool = False
) -> PdfFile | None:
    """`viewer` 看得到的那一筆 `pdf_file`（含已刪除的；呼叫端看 `deleted_at`）；不存在或是別人的回
    None（AD-4：只給擁有者）。`lock` 為真時鎖住那一列（刪除自己的 PDF，Story 6.7：呼叫端已經拿了
    配額鎖，順序和確認取代一樣）。"""
    visible = visible_own_uploads(viewer, alias="pdf_file")
    suffix = " FOR UPDATE" if lock else ""
    row = (
        connection.execute(
            text(f"SELECT {_PDF_COLUMNS} FROM pdf_file WHERE {visible} AND id = :id{suffix}"),
            {"id": pdf_file_id},
        )
        .mappings()
        .one_or_none()
    )
    return None if row is None else _pdf_file(row)


def find_object_wanted(viewer: Viewer, connection: Connection, object_id: uuid.UUID) -> bool:
    """「這個物件還有沒有人要」的唯一定義（ADR-0013「保存的 PDF」第 2 點）：

    - 那個 `upload_item` 存在而且還沒放掉（`released_at` 是空的；**不看 `stored_at`**：紀錄先寫、
      才開始搬，搬到一半的也算），或
    - 有還沒刪的 `pdf_file`，物件編號是它。

    只給 `SystemViewer`（放掉 PDF 與補刪是系統的事，要看到每一位成員的紀錄）。

    Raises:
        TypeError: `viewer` 不是 `SystemViewer`。
    """
    system_only = visible_to_system_only(viewer)
    wanted: bool = connection.execute(
        text(
            f"SELECT {system_only} AND ("
            " EXISTS (SELECT 1 FROM upload_item"
            " WHERE upload_item.id = :object_id AND upload_item.released_at IS NULL)"
            " OR EXISTS (SELECT 1 FROM pdf_file"
            " WHERE pdf_file.object_id = :object_id AND pdf_file.deleted_at IS NULL))"
        ),
        {"object_id": object_id},
    ).scalar_one()
    return wanted


def count_upload_quota(
    viewer: Viewer, connection: Connection, *, owner_id: uuid.UUID
) -> QuotaUsage:
    """`owner_id` 的配額用量（位元組）：「算不算配額」的唯一定義（ADR-0013「保存的 PDF」第 7 點）。

    - 已經算進配額的＝還沒刪的 `pdf_file` ＋ 停在 `needs_manual`／`mismatch_confirm`／`failed`
      的項目。
    - 收進來還沒算的＝停在 `received`／`identifying`／`needs_confirm`／`lookup_deferred`／
      `replace_confirm` 的項目。
    - 項目與 `pdf_file` 都只算勾了聲明的批次（`pdf_file` 看來源項目的批次；資料庫的觸發器本來就
      不讓沒勾聲明的項目建 `pdf_file`，這裡再擋一次）；項目只算還沒放掉的。
    - 一個物件只算一次：項目交給 `pdf_file` 之後（`matched`、已放掉）只算 `pdf_file`；交接的
      交易裡 `pdf_file` 先建、項目才放掉，那一刻項目還在這兩群，所以有 `pdf_file` 指著的項目不算。

    `viewer` 看不到的列不算（成員查別人的會得到 0）。
    """
    item_visible = visible_own_uploads(viewer, alias="upload_item")
    pdf_visible = visible_own_uploads(viewer, alias="pdf_file")
    row = (
        connection.execute(
            text(
                "WITH items AS ("
                " SELECT upload_item.status, upload_item.size_bytes FROM upload_item"
                " JOIN upload_batch ON upload_batch.id = upload_item.batch_id"
                f" WHERE {item_visible} AND upload_item.owner_id = :owner_id"
                " AND upload_batch.declared AND upload_item.released_at IS NULL"
                " AND NOT EXISTS (SELECT 1 FROM pdf_file AS handed"
                " WHERE handed.object_id = upload_item.id)"
                ")"
                " SELECT"
                " COALESCE((SELECT sum(pdf_file.size_bytes) FROM pdf_file"
                " JOIN upload_item AS source ON source.id = pdf_file.object_id"
                " JOIN upload_batch AS source_batch ON source_batch.id = source.batch_id"
                f" WHERE {pdf_visible} AND pdf_file.owner_id = :owner_id"
                " AND source_batch.declared AND pdf_file.deleted_at IS NULL), 0)"
                " + COALESCE((SELECT sum(size_bytes) FROM items"
                " WHERE status = ANY (:counted)), 0) AS counted,"
                " COALESCE((SELECT sum(size_bytes) FROM items"
                " WHERE status = ANY (:pending)), 0) AS pending"
            ),
            {"owner_id": owner_id, "counted": list(_COUNTED), "pending": list(_PENDING)},
        )
        .mappings()
        .one()
    )
    return QuotaUsage(counted=int(row["counted"]), pending=int(row["pending"]))


def count_upload_batch_items(viewer: Viewer, connection: Connection, batch_id: uuid.UUID) -> int:
    """`viewer` 看得到的那一批已經收下的項目數（所有狀態都算；收檔時檢查一批的份數上限）。"""
    visible = visible_own_uploads(viewer, alias="upload_item")
    count: int = connection.execute(
        text(f"SELECT count(*) FROM upload_item WHERE {visible} AND batch_id = :batch_id"),
        {"batch_id": batch_id},
    ).scalar_one()
    return count


def list_upload_page_items(
    viewer: Viewer,
    connection: Connection,
    *,
    batch_id: uuid.UUID | None,
    recent_days: int,
    limit: int,
) -> tuple[list[ListedUploadItem], int]:
    """上傳頁要列的項目與符合條件的總數（ADR-0013「2026-12-19 補：畫面要讀的端點」；`viewer` 只讀得
    到自己的，系統身分看全部、訪客沒有）：

    - 沒給 `batch_id`：還沒放掉的（處理中、等確認、暫時查不到、失敗）不管哪一批，加上最近
      `recent_days` 天（照資料庫的現在時間）建立的批次的全部項目，再加上最近 `recent_days` 天內到期
      的取代確認（`expired`、上一個狀態是 `replace_confirm`；從變成 `expired` 的那一刻
      `released_at` 起算，不看批次時間；2026-12-23 補）。兩個「最近」剛好滿那麼多天的都算在內。
      其他原因到期的不因此列出。
    - 給了：那一批的全部項目（看不到的批次就是沒有項目；要分「不存在」的由呼叫端先查批次）。

    超過 `limit` 時挑哪些（分四層，前一層挑完才輪到下一層，同一層裡新的先挑）：等確認的
    （`AWAITING_MEMBER_STATUSES`，和 `/me/status` 的等確認數同一組；`declined` 不算）、處理中的
    （`PROCESSING_STATUSES`）、其他還沒放掉的（暫時查不到、失敗）、最後才是其他項目（到期的取代確認
    也在這一層，同樣照批次時間挑、不看 `released_at`；保留期 `retention_days` 不短於 `recent_days`
    時，它的批次一定比最近幾天的舊，所以最先被切掉）。挑好的照批次的建立時間與 ID、再照項目的建立
    時間與 ID 排（舊到新），沒超過時就是全部照這個順序，所以到期的取代確認會在最近幾天的項目前面。
    總數是不設上限時的項數（同一句查詢算，大於回傳的項數表示有項目沒列出來）。

    Raises:
        ValueError: `recent_days`、`limit` 不是正整數。
    """
    for name, value in (("recent_days", recent_days), ("limit", limit)):
        if type(value) is not int or value < 1:
            raise ValueError(f"{name} 要是正整數")
    item_visible = visible_own_uploads(viewer, alias="upload_item")
    batch_visible = visible_own_uploads(viewer, alias="upload_batch")
    columns = ", ".join(f"upload_item.{name.strip()}" for name in _ITEM_COLUMNS.split(","))
    if batch_id is None:
        scope = (
            " AND (upload_item.released_at IS NULL"
            " OR upload_batch.created_at >= now() - make_interval(days => :days)"
            # 終點狀態的 `released_at` 就是變成那個狀態的時間，填了不能改（觸發器）。
            " OR (upload_item.status = :expired AND upload_item.prior_status = :replace_confirm"
            " AND upload_item.released_at >= now() - make_interval(days => :days)))"
        )
    else:
        scope = " AND upload_batch.id = :batch_id"
    rows = (
        connection.execute(
            text(
                "SELECT * FROM ("
                f" SELECT {columns}, upload_batch.declared, upload_batch.target_paper_id,"
                " upload_batch.created_at AS batch_created_at, count(*) OVER () AS total"
                " FROM upload_item JOIN upload_batch ON upload_batch.id = upload_item.batch_id"
                f" WHERE {item_visible} AND {batch_visible}{scope}"
                " ORDER BY CASE WHEN upload_item.status = ANY (:awaiting) THEN 0"
                " WHEN upload_item.status = ANY (:processing) THEN 1"
                " WHEN upload_item.released_at IS NULL THEN 2 ELSE 3 END,"
                " upload_batch.created_at DESC, upload_batch.id DESC,"
                " upload_item.created_at DESC, upload_item.id DESC LIMIT :limit"
                ") AS picked"
                " ORDER BY picked.batch_created_at, picked.batch_id, picked.created_at, picked.id"
            ),
            {
                "days": recent_days,
                "batch_id": batch_id,
                "limit": limit,
                "awaiting": list(_AWAITING),
                "processing": list(_PROCESSING),
                "expired": UploadStatus.EXPIRED.value,
                "replace_confirm": UploadStatus.REPLACE_CONFIRM.value,
            },
        )
        .mappings()
        .all()
    )
    total = int(rows[0]["total"]) if rows else 0
    listed = [
        ListedUploadItem(
            item=_item(row), declared=row["declared"], target_paper_id=row["target_paper_id"]
        )
        for row in rows
    ]
    return listed, total


def list_live_pdf_files(
    viewer: Viewer,
    connection: Connection,
    *,
    owner_id: uuid.UUID,
    paper_ids: Sequence[uuid.UUID] | None,
) -> list[PdfFile]:
    """`owner_id` 還沒刪的 `pdf_file`（一篇最多一份），照建立時間；`paper_ids` 有給時只看這幾篇
    （空的就是沒有）。我的文獻庫的「有我的 PDF」、論文頁的「我的 PDF」、取代確認的「原本的」都讀這裡
    （「有沒有 PDF」只看還沒刪的 `pdf_file`，不看加入方式與等確認的項目）。`viewer` 看不到的不算
    （成員查別人的會得到空清單）。"""
    visible = visible_own_uploads(viewer, alias="pdf_file")
    only = "" if paper_ids is None else " AND paper_id = ANY (:paper_ids)"
    rows = (
        connection.execute(
            text(
                f"SELECT {_PDF_COLUMNS} FROM pdf_file WHERE {visible}"
                f" AND owner_id = :owner_id AND deleted_at IS NULL{only} ORDER BY created_at, id"
            ),
            {"owner_id": owner_id, "paper_ids": None if paper_ids is None else list(paper_ids)},
        )
        .mappings()
        .all()
    )
    return [_pdf_file(row) for row in rows]
