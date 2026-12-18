"""論文頁上傳的目標論文（2026-12-18、Story 6.5b、ADR-0013「2026-12-18 補：換 PDF 與論文頁上傳」）。

`upload_batch` 加 `target_paper_id`（可以是空的；外鍵到 `paper`、有索引）：論文頁「換成我自己下載的
版本」建的批次記著是哪一篇，之後這一批的項目只和這一篇比（`services/uploads.match_upload`）。

- CHECK `target_requires_declared`：有目標的批次一定勾了下載聲明（論文頁上傳是保存自己的 PDF）。既有
  的列目標都是空的，過得了。不加「某一欄一定有值」這類 CHECK（TASK「顧問定的技術做法」）。
- 觸發器 `tg_upload_batch_target_guard`：建好之後目標不能改（0028 的 `upload_batch_guard` 擋其他欄，
  那個函式不改；這裡另外加一個只看這一欄的）。
- 論文那一列被刪除時：照既有外鍵的慣例（`upload_item.paper_id`、`pdf_file.paper_id` 都沒有
  `ON DELETE`），擋下刪除。
- 「一批只收一份」、「目標要看得到、沒被排除」由 `services/uploads` 守（看不看得到會隨文獻庫變，不能
  寫成 CHECK）。

和 `radar/repo/uploads.py` 的表定義一致（CHECK 約束 autogenerate 不比，這裡照抄同一份條件）。

鎖：加欄位（可以是空的、沒有預設值）只改目錄；加外鍵與 CHECK 要在 `upload_batch` 上拿 SHARE ROW
EXCLUSIVE／ACCESS EXCLUSIVE 鎖掃一遍（一位成員一次上傳一批，表很小，不到一秒），`paper` 上拿 SHARE
ROW EXCLUSIVE（期間寫 `paper` 的請求等一下）；建索引時 `upload_batch` 不能寫。

降版（比照 0032、0033，Kevin 2026-12-18 決定 2 的同一個意思）：`upload_batch.target_paper_id`
有值就拒絕降版：丟錯，整批降版退回（遷移在同一個交易），資料一列不少、版本不變。先把
`upload_batch` 鎖成 ACCESS EXCLUSIVE 再查：查完到刪欄位之間沒有人寫得進新值。沒有值時拿掉觸發器、
函式、CHECK、索引、外鍵與欄位；之後再升版是空的。

版本：0034
上一版：0033
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0034"
down_revision: str | None = "0033"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_GUARD = "upload_batch_target_guard"
_TRIGGER = "tg_upload_batch_target_guard"

_CREATE_GUARD = f"""
CREATE FUNCTION public.{_GUARD}() RETURNS trigger
LANGUAGE plpgsql
SECURITY INVOKER
SET search_path = pg_catalog, pg_temp
AS $$
BEGIN
  IF NEW.target_paper_id IS DISTINCT FROM OLD.target_paper_id THEN
    RAISE EXCEPTION 'upload_batch 建好之後目標論文不能改'
      USING ERRCODE = 'check_violation', CONSTRAINT = '{_TRIGGER}', TABLE = 'upload_batch';
  END IF;
  RETURN NEW;
END;
$$
"""
_CREATE_TRIGGER = f"""
CREATE TRIGGER {_TRIGGER}
BEFORE UPDATE ON public.upload_batch
FOR EACH ROW EXECUTE FUNCTION public.{_GUARD}()
"""


def upgrade() -> None:
    op.add_column("upload_batch", sa.Column("target_paper_id", sa.Uuid(), nullable=True))
    op.create_foreign_key(
        "fk_upload_batch_target_paper_id_paper",
        "upload_batch",
        "paper",
        ["target_paper_id"],
        ["id"],
    )
    op.create_index("ix_upload_batch_target_paper_id", "upload_batch", ["target_paper_id"])
    op.create_check_constraint(
        "target_requires_declared", "upload_batch", "target_paper_id IS NULL OR declared"
    )
    op.execute(_CREATE_GUARD)
    op.execute(_CREATE_TRIGGER)


def _refuse_if_filled() -> None:
    """`upload_batch.target_paper_id` 有值就丟錯（錯誤訊息只有表與欄位名稱，不帶任何值）。"""
    bind = op.get_bind()
    # 等鎖受 env.py 的 lock_timeout 限制。
    bind.execute(sa.text("LOCK TABLE upload_batch IN ACCESS EXCLUSIVE MODE"))
    filled = bind.execute(
        sa.text("SELECT EXISTS (SELECT 1 FROM upload_batch WHERE target_paper_id IS NOT NULL)")
    ).scalar_one()
    if filled:
        raise RuntimeError(
            "0034 降版被拒：upload_batch.target_paper_id 有值"
            "（降版會丟掉論文頁上傳記著的目標論文）；"
            "整批降版退回、資料不動。要降版先由管理者決定怎麼處理那些列"
        )


def downgrade() -> None:
    _refuse_if_filled()
    op.execute(f"DROP TRIGGER {_TRIGGER} ON public.upload_batch")
    op.execute(f"DROP FUNCTION public.{_GUARD}()")
    op.drop_constraint("target_requires_declared", "upload_batch", type_="check")
    op.drop_index("ix_upload_batch_target_paper_id", table_name="upload_batch")
    op.drop_constraint("fk_upload_batch_target_paper_id_paper", "upload_batch", type_="foreignkey")
    op.drop_column("upload_batch", "target_paper_id")
