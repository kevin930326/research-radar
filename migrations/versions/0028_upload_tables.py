"""上傳的三張表（Story 6.1、ADR-0013、ADR-0075、AD-4、AD-24）。

- 新增 `upload_batch`：擁有者（`owner_id`，NOT NULL 外鍵到 `member`）、`declared`、
  `share_out_of_scope`（CHECK：只有 `declared` 為假時可以為真）、建立時間、看過結果的時間。
  （`id`, `owner_id`）UNIQUE，給 `upload_item` 的複合外鍵用。
- 新增 `upload_item`：批次與擁有者（複合外鍵 → `upload_batch`（`id`, `owner_id`），所以擁有者
  一定等於那一批的擁有者）、13 種狀態與 `prior_status`（CHECK）、SHA-256（64 位小寫十六進位）、
  大小（正數）、
  原始檔名、讀出的 DOI／標題／頁數、`stored_at`、`released_at`、暫存檔刪除時間、保留期起算時間、
  每次改狀態都更新的 `status_changed_at`（NOT NULL）、建立時間。（`id`, `owner_id`）UNIQUE，給
  `pdf_file` 的複合外鍵用。
- 新增 `pdf_file`：ADR-0013「保存的檔案記錄什麼」的欄位；物件編號（`object_id`）唯一，複合外鍵
  （`object_id`, `owner_id`）→ `upload_item`（`id`, `owner_id`）；對（擁有者, 論文）只算還沒刪的部分
  唯一索引；取得方式、處理方式、版本用 CHECK 限制值。
- 兩個觸發器守住「放掉了不能變回來」（ADR-0013「保存的 PDF」第 3 點）：`upload_item` 的
  `released_at` 填了不能清空或改、終點狀態不能再變、改狀態時 `prior_status` 一定是改之前的值、
  `id`／`owner_id`／`batch_id` 不能改；`pdf_file` 的 `deleted_at` 填了不能清空或改、
  `id`／`owner_id`／`object_id` 不能改。項目的觸發器也管新增：新增時一定是 `received`、
  `prior_status`、`released_at` 是空的；勾了聲明的項目要先有還沒刪的 `pdf_file` 指著它，才能變成
  `matched`（交接一定是同一個交易裡先建 `pdf_file` 再改狀態）。轉換表本身只在
  `radar/domain/uploads.py`（ADR-0075）。
- `upload_batch` 的觸發器：建好之後只准改看過結果的時間（`declared`、`share_out_of_scope`、
  擁有者都不能改）。項目的 `stored_at`、`tmp_deleted_at` 填了不能清空或改；`pdf_file` 的
  `paper_id`、`sha256`、`size_bytes` 不能改。
- `pdf_file` 新增的觸發器：鎖住來源項目，只准交接還沒放掉、批次勾了聲明、已經保存好的項目（查不到
  來源也擋），所以
  「沒人要」一旦成立就不會再變回「有人要」（ADR-0075）。
- CHECK：收檔、辨認中的項目只有 `stored_at` 空的才會變成 `expired`。
- 三張表都收回應用程式角色的 DELETE：列只新增、改狀態或標成已刪除（UPDATE 要留：改狀態、記看過的
  時間、標成已刪除，以及鎖列）。
- 只建新表，不改任何既有的表。

和 `radar/repo/uploads.py` 的表定義一致（`alembic check` 比對）；CHECK 與觸發器 autogenerate 不比，
這裡照抄同一份條件。可降版（降版會丟掉三張表、四個觸發器函式與裡面的資料）。

版本：0028
上一版：0027
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

from radar.domain.database_requirements import APP_ROLE

revision: str = "0028"
down_revision: str | None = "0027"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_STATUS_VALUES = (
    "'received', 'identifying', 'matched', 'duplicate', 'needs_confirm', 'needs_manual',"
    " 'declined', 'mismatch_confirm', 'replace_confirm', 'over_quota', 'lookup_deferred',"
    " 'failed', 'expired'"
)
_TERMINAL_VALUES = "'matched', 'duplicate', 'declined', 'expired', 'over_quota'"
_SHA256_FORMAT = "sha256 ~ '^[0-9a-f]{64}$'"

_ITEM_GUARD = "upload_item_release_guard"
_ITEM_TRIGGER = "tg_upload_item_release_guard"
_PDF_GUARD = "pdf_file_delete_guard"
_PDF_TRIGGER = "tg_pdf_file_delete_guard"

_CREATE_ITEM_GUARD = f"""
CREATE FUNCTION public.{_ITEM_GUARD}() RETURNS trigger
LANGUAGE plpgsql
SECURITY INVOKER
SET search_path = pg_catalog, pg_temp
AS $$
BEGIN
  IF TG_OP = 'INSERT' THEN
    IF NEW.status IS DISTINCT FROM 'received' OR NEW.prior_status IS NOT NULL
        OR NEW.released_at IS NOT NULL THEN
      RAISE EXCEPTION 'upload_item 新增時一定是 received，prior_status、released_at 是空的'
        USING ERRCODE = 'check_violation', CONSTRAINT = '{_ITEM_TRIGGER}', TABLE = 'upload_item';
    END IF;
    RETURN NEW;
  END IF;
  IF NEW.id IS DISTINCT FROM OLD.id OR NEW.owner_id IS DISTINCT FROM OLD.owner_id
      OR NEW.batch_id IS DISTINCT FROM OLD.batch_id THEN
    RAISE EXCEPTION 'upload_item 的 id、owner_id、batch_id 不能改'
      USING ERRCODE = 'check_violation', CONSTRAINT = '{_ITEM_TRIGGER}', TABLE = 'upload_item';
  END IF;
  IF OLD.released_at IS NOT NULL AND NEW.released_at IS DISTINCT FROM OLD.released_at THEN
    RAISE EXCEPTION 'upload_item.released_at 填了不能清空或改'
      USING ERRCODE = 'check_violation', CONSTRAINT = '{_ITEM_TRIGGER}', TABLE = 'upload_item';
  END IF;
  IF (OLD.stored_at IS NOT NULL AND NEW.stored_at IS DISTINCT FROM OLD.stored_at)
      OR (OLD.tmp_deleted_at IS NOT NULL
          AND NEW.tmp_deleted_at IS DISTINCT FROM OLD.tmp_deleted_at) THEN
    RAISE EXCEPTION 'upload_item.stored_at、tmp_deleted_at 填了不能清空或改'
      USING ERRCODE = 'check_violation', CONSTRAINT = '{_ITEM_TRIGGER}', TABLE = 'upload_item';
  END IF;
  IF OLD.status IN ({_TERMINAL_VALUES}) AND NEW.status IS DISTINCT FROM OLD.status THEN
    RAISE EXCEPTION 'upload_item 的終點狀態不能再變'
      USING ERRCODE = 'check_violation', CONSTRAINT = '{_ITEM_TRIGGER}', TABLE = 'upload_item';
  END IF;
  IF NEW.status IS DISTINCT FROM OLD.status
      AND NEW.prior_status IS DISTINCT FROM OLD.status THEN
    RAISE EXCEPTION '改狀態時 prior_status 要是改之前的狀態'
      USING ERRCODE = 'check_violation', CONSTRAINT = '{_ITEM_TRIGGER}', TABLE = 'upload_item';
  END IF;
  IF NEW.status IS NOT DISTINCT FROM OLD.status
      AND NEW.prior_status IS DISTINCT FROM OLD.prior_status THEN
    RAISE EXCEPTION '狀態沒變時 prior_status 不能改'
      USING ERRCODE = 'check_violation', CONSTRAINT = '{_ITEM_TRIGGER}', TABLE = 'upload_item';
  END IF;
  -- 交接的 pdf_file 用 FOR SHARE 讀：同時有交易正在把它標成已刪除時，等那個交易結束、看提交後的值。
  IF NEW.status = 'matched' AND OLD.status IS DISTINCT FROM 'matched'
      AND EXISTS (SELECT 1 FROM public.upload_batch AS batch
                  WHERE batch.id = NEW.batch_id AND batch.declared) THEN
    PERFORM 1 FROM public.pdf_file AS handed
      WHERE handed.object_id = NEW.id AND handed.deleted_at IS NULL
      FOR SHARE;
    IF NOT FOUND THEN
      RAISE EXCEPTION 'upload_item 勾了聲明的要先有 pdf_file 才能變成 matched'
        USING ERRCODE = 'check_violation', CONSTRAINT = '{_ITEM_TRIGGER}', TABLE = 'upload_item';
    END IF;
  END IF;
  RETURN NEW;
END;
$$
"""
_CREATE_ITEM_TRIGGER = f"""
CREATE TRIGGER {_ITEM_TRIGGER}
BEFORE INSERT OR UPDATE ON public.upload_item
FOR EACH ROW EXECUTE FUNCTION public.{_ITEM_GUARD}()
"""
_CREATE_PDF_GUARD = f"""
CREATE FUNCTION public.{_PDF_GUARD}() RETURNS trigger
LANGUAGE plpgsql
SECURITY INVOKER
SET search_path = pg_catalog, pg_temp
AS $$
BEGIN
  IF NEW.id IS DISTINCT FROM OLD.id OR NEW.owner_id IS DISTINCT FROM OLD.owner_id
      OR NEW.object_id IS DISTINCT FROM OLD.object_id
      OR NEW.paper_id IS DISTINCT FROM OLD.paper_id
      OR NEW.sha256 IS DISTINCT FROM OLD.sha256
      OR NEW.size_bytes IS DISTINCT FROM OLD.size_bytes THEN
    RAISE EXCEPTION 'pdf_file 的 id、owner_id、object_id、paper_id、sha256、size_bytes 不能改'
      USING ERRCODE = 'check_violation', CONSTRAINT = '{_PDF_TRIGGER}', TABLE = 'pdf_file';
  END IF;
  IF OLD.deleted_at IS NOT NULL AND NEW.deleted_at IS DISTINCT FROM OLD.deleted_at THEN
    RAISE EXCEPTION 'pdf_file 標成已刪除之後不能還原'
      USING ERRCODE = 'check_violation', CONSTRAINT = '{_PDF_TRIGGER}', TABLE = 'pdf_file';
  END IF;
  RETURN NEW;
END;
$$
"""
_PDF_INSERT_GUARD = "pdf_file_insert_guard"
_PDF_INSERT_TRIGGER = "tg_pdf_file_insert_guard"

# 新增 `pdf_file` 只能交接一個「還沒放掉、批次勾了聲明、已經保存好」的項目（ADR-0075）。
# `FOR SHARE` 鎖住來源項目：同時有交易正在改它（例如標成過期）就等那個交易結束，再看提交後的
# 值。這樣「沒人要」一旦成立就不會再變回「有人要」，`release_stored_pdf` 先查、交易外再刪才安全。
_CREATE_PDF_INSERT_GUARD = f"""
CREATE FUNCTION public.{_PDF_INSERT_GUARD}() RETURNS trigger
LANGUAGE plpgsql
SECURITY INVOKER
SET search_path = pg_catalog, pg_temp
AS $$
DECLARE
  source_released timestamptz;
  source_stored timestamptz;
  source_declared boolean;
BEGIN
  SELECT item.released_at, item.stored_at, batch.declared
    INTO source_released, source_stored, source_declared
    FROM public.upload_item AS item
    JOIN public.upload_batch AS batch ON batch.id = item.batch_id
    WHERE item.id = NEW.object_id AND item.owner_id = NEW.owner_id
    FOR SHARE OF item;
  IF NOT FOUND THEN
    RAISE EXCEPTION 'pdf_file 的來源項目不存在或擁有者不同'
      USING ERRCODE = 'check_violation', CONSTRAINT = '{_PDF_INSERT_TRIGGER}', TABLE = 'pdf_file';
  END IF;
  IF source_released IS NOT NULL THEN
    RAISE EXCEPTION 'pdf_file 只能交接還沒放掉的項目'
      USING ERRCODE = 'check_violation', CONSTRAINT = '{_PDF_INSERT_TRIGGER}', TABLE = 'pdf_file';
  END IF;
  IF NOT source_declared THEN
    RAISE EXCEPTION 'pdf_file 只能交接勾了聲明的項目'
      USING ERRCODE = 'check_violation', CONSTRAINT = '{_PDF_INSERT_TRIGGER}', TABLE = 'pdf_file';
  END IF;
  IF source_stored IS NULL THEN
    RAISE EXCEPTION 'pdf_file 只能交接已經保存好的項目'
      USING ERRCODE = 'check_violation', CONSTRAINT = '{_PDF_INSERT_TRIGGER}', TABLE = 'pdf_file';
  END IF;
  RETURN NEW;
END;
$$
"""
_CREATE_PDF_INSERT_TRIGGER = f"""
CREATE TRIGGER {_PDF_INSERT_TRIGGER}
BEFORE INSERT ON public.pdf_file
FOR EACH ROW EXECUTE FUNCTION public.{_PDF_INSERT_GUARD}()
"""
_BATCH_GUARD = "upload_batch_guard"
_BATCH_TRIGGER = "tg_upload_batch_guard"

# 批次建好之後只准記「看過結果的時間」：`declared` 決定配額與能不能保存，改了會讓整批的判斷失準。
_CREATE_BATCH_GUARD = f"""
CREATE FUNCTION public.{_BATCH_GUARD}() RETURNS trigger
LANGUAGE plpgsql
SECURITY INVOKER
SET search_path = pg_catalog, pg_temp
AS $$
BEGIN
  IF NEW.id IS DISTINCT FROM OLD.id OR NEW.owner_id IS DISTINCT FROM OLD.owner_id
      OR NEW.declared IS DISTINCT FROM OLD.declared
      OR NEW.share_out_of_scope IS DISTINCT FROM OLD.share_out_of_scope
      OR NEW.created_at IS DISTINCT FROM OLD.created_at THEN
    RAISE EXCEPTION 'upload_batch 建好之後只能記看過結果的時間'
      USING ERRCODE = 'check_violation', CONSTRAINT = '{_BATCH_TRIGGER}', TABLE = 'upload_batch';
  END IF;
  RETURN NEW;
END;
$$
"""
_CREATE_BATCH_TRIGGER = f"""
CREATE TRIGGER {_BATCH_TRIGGER}
BEFORE UPDATE ON public.upload_batch
FOR EACH ROW EXECUTE FUNCTION public.{_BATCH_GUARD}()
"""
_CREATE_PDF_TRIGGER = f"""
CREATE TRIGGER {_PDF_TRIGGER}
BEFORE UPDATE ON public.pdf_file
FOR EACH ROW EXECUTE FUNCTION public.{_PDF_GUARD}()
"""


def _now() -> sa.TextClause:
    return sa.text("now()")


def _timestamp(name: str, *, nullable: bool = True) -> sa.Column[object]:
    return sa.Column(name, sa.DateTime(timezone=True), nullable=nullable)


def upgrade() -> None:
    op.create_table(
        "upload_batch",
        sa.Column("id", sa.Uuid(), server_default=sa.text("uuidv7()"), nullable=False),
        sa.Column("owner_id", sa.Uuid(), nullable=False),
        sa.Column("declared", sa.Boolean(), nullable=False),
        sa.Column(
            "share_out_of_scope", sa.Boolean(), server_default=sa.text("false"), nullable=False
        ),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=_now(), nullable=False),
        _timestamp("results_seen_at"),
        sa.PrimaryKeyConstraint("id", name="pk_upload_batch"),
        sa.ForeignKeyConstraint(
            ["owner_id"], ["member.id"], name="fk_upload_batch_owner_id_member"
        ),
        sa.UniqueConstraint("id", "owner_id", name="uq_upload_batch_id_owner_id"),
        sa.CheckConstraint(
            "NOT (declared AND share_out_of_scope)",
            name="ck_upload_batch_share_requires_undeclared",
        ),
    )
    op.create_index(
        "ix_upload_batch_owner_id_created_at", "upload_batch", ["owner_id", "created_at"]
    )

    op.create_table(
        "upload_item",
        sa.Column("id", sa.Uuid(), server_default=sa.text("uuidv7()"), nullable=False),
        sa.Column("batch_id", sa.Uuid(), nullable=False),
        sa.Column("owner_id", sa.Uuid(), nullable=False),
        sa.Column("status", sa.Text(), server_default=sa.text("'received'"), nullable=False),
        sa.Column("prior_status", sa.Text(), nullable=True),
        sa.Column("sha256", sa.Text(), nullable=False),
        sa.Column("size_bytes", sa.BigInteger(), nullable=False),
        sa.Column("original_filename", sa.Text(), nullable=False),
        sa.Column("doi", sa.Text(), nullable=True),
        sa.Column("title", sa.Text(), nullable=True),
        sa.Column("page_count", sa.Integer(), nullable=True),
        _timestamp("stored_at"),
        _timestamp("released_at"),
        _timestamp("tmp_deleted_at"),
        _timestamp("retention_started_at"),
        sa.Column(
            "status_changed_at", sa.DateTime(timezone=True), server_default=_now(), nullable=False
        ),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=_now(), nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_upload_item"),
        sa.ForeignKeyConstraint(
            ["batch_id", "owner_id"],
            ["upload_batch.id", "upload_batch.owner_id"],
            name="fk_upload_item_batch_id_upload_batch",
        ),
        sa.UniqueConstraint("id", "owner_id", name="uq_upload_item_id_owner_id"),
        sa.CheckConstraint(f"status IN ({_STATUS_VALUES})", name="ck_upload_item_status_values"),
        sa.CheckConstraint(
            f"prior_status IS NULL OR prior_status IN ({_STATUS_VALUES})",
            name="ck_upload_item_prior_status_values",
        ),
        sa.CheckConstraint(
            "prior_status IS NULL OR prior_status <> status",
            name="ck_upload_item_prior_status_differs",
        ),
        sa.CheckConstraint(
            "prior_status IS NOT NULL OR status = 'received'", name="ck_upload_item_initial_status"
        ),
        sa.CheckConstraint(
            f"(released_at IS NOT NULL) = (status IN ({_TERMINAL_VALUES}))",
            name="ck_upload_item_released_iff_terminal",
        ),
        sa.CheckConstraint(
            "status NOT IN ('failed', 'replace_confirm') OR retention_started_at IS NOT NULL",
            name="ck_upload_item_retention_when_waiting",
        ),
        # 收檔、辨認中的項目只有物件還沒保存（`stored_at` 空的）才會過期（ADR-0013「三道防線」）。
        sa.CheckConstraint(
            "NOT (status = 'expired' AND prior_status IN ('received', 'identifying')"
            " AND stored_at IS NOT NULL)",
            name="ck_upload_item_expired_unstored",
        ),
        sa.CheckConstraint(_SHA256_FORMAT, name="ck_upload_item_sha256_format"),
        sa.CheckConstraint("size_bytes > 0", name="ck_upload_item_size_positive"),
        sa.CheckConstraint(
            "length(original_filename) > 0", name="ck_upload_item_original_filename_not_empty"
        ),
        sa.CheckConstraint(
            "page_count IS NULL OR page_count > 0", name="ck_upload_item_page_count_positive"
        ),
    )
    op.create_index("ix_upload_item_batch_id_owner_id", "upload_item", ["batch_id", "owner_id"])
    op.create_index("ix_upload_item_owner_id_status", "upload_item", ["owner_id", "status"])

    op.create_table(
        "pdf_file",
        sa.Column("id", sa.Uuid(), server_default=sa.text("uuidv7()"), nullable=False),
        sa.Column("owner_id", sa.Uuid(), nullable=False),
        sa.Column("paper_id", sa.Uuid(), nullable=False),
        sa.Column("object_id", sa.Uuid(), nullable=False),
        sa.Column("sha256", sa.Text(), nullable=False),
        sa.Column("size_bytes", sa.BigInteger(), nullable=False),
        sa.Column("original_filename", sa.Text(), nullable=False),
        sa.Column("page_count", sa.Integer(), nullable=True),
        _timestamp("uploaded_at", nullable=False),
        sa.Column("acquisition", sa.Text(), nullable=True),
        sa.Column("license", sa.Text(), nullable=True),
        _timestamp("declared_at", nullable=False),
        sa.Column("processing", sa.Text(), server_default=sa.text("'store_only'"), nullable=False),
        sa.Column("version", sa.Text(), server_default=sa.text("'unknown'"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=_now(), nullable=False),
        _timestamp("deleted_at"),
        sa.PrimaryKeyConstraint("id", name="pk_pdf_file"),
        sa.ForeignKeyConstraint(["paper_id"], ["paper.id"], name="fk_pdf_file_paper_id_paper"),
        sa.ForeignKeyConstraint(
            ["object_id", "owner_id"],
            ["upload_item.id", "upload_item.owner_id"],
            name="fk_pdf_file_object_id_upload_item",
        ),
        sa.UniqueConstraint("object_id", name="uq_pdf_file_object_id"),
        sa.CheckConstraint(
            "acquisition IS NULL OR acquisition IN ('open_access', 'subscription', 'other')",
            name="ck_pdf_file_acquisition_values",
        ),
        sa.CheckConstraint("processing IN ('store_only')", name="ck_pdf_file_processing_values"),
        sa.CheckConstraint(
            "version IN ('preprint', 'accepted', 'published', 'unknown')",
            name="ck_pdf_file_version_values",
        ),
        sa.CheckConstraint(_SHA256_FORMAT, name="ck_pdf_file_sha256_format"),
        sa.CheckConstraint("size_bytes > 0", name="ck_pdf_file_size_positive"),
        sa.CheckConstraint(
            "length(original_filename) > 0", name="ck_pdf_file_original_filename_not_empty"
        ),
        sa.CheckConstraint(
            "page_count IS NULL OR page_count > 0", name="ck_pdf_file_page_count_positive"
        ),
    )
    op.create_index("ix_pdf_file_paper_id", "pdf_file", ["paper_id"])
    op.create_index("ix_pdf_file_object_id_owner_id", "pdf_file", ["object_id", "owner_id"])
    op.create_index(
        "uq_pdf_file_owner_id_paper_id_live",
        "pdf_file",
        ["owner_id", "paper_id"],
        unique=True,
        postgresql_where=sa.text("deleted_at IS NULL"),
    )

    op.execute(_CREATE_BATCH_GUARD)
    op.execute(_CREATE_BATCH_TRIGGER)
    op.execute(_CREATE_ITEM_GUARD)
    op.execute(_CREATE_ITEM_TRIGGER)
    op.execute(_CREATE_PDF_GUARD)
    op.execute(_CREATE_PDF_TRIGGER)
    op.execute(_CREATE_PDF_INSERT_GUARD)
    op.execute(_CREATE_PDF_INSERT_TRIGGER)

    # 三張表的列都不整列刪除：只新增、改狀態、標成已刪除。
    for table in ("upload_batch", "upload_item", "pdf_file"):
        op.execute(f"REVOKE DELETE ON {table} FROM {APP_ROLE}")


def downgrade() -> None:
    op.drop_table("pdf_file")
    op.drop_table("upload_item")
    op.drop_table("upload_batch")
    op.execute(f"DROP FUNCTION public.{_PDF_INSERT_GUARD}()")
    op.execute(f"DROP FUNCTION public.{_PDF_GUARD}()")
    op.execute(f"DROP FUNCTION public.{_ITEM_GUARD}()")
    op.execute(f"DROP FUNCTION public.{_BATCH_GUARD}()")
