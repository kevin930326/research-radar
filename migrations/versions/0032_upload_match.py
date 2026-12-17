"""上傳項目對到論文、文獻庫記來源的上傳項目（2026-12-17、Story 6.4、ADR-0013「2026-12-17 補」）。

- `upload_item` 加 `paper_id`（對到的論文；外鍵到 `paper`、有索引；可以是空的）與 `manual_reason`
  （要手動處理的原因，固定三個代碼：`not_found` 查不到、`non_research` 非研究文章、
  `identifier_conflict` 識別碼衝突；CHECK）。CHECK：`matched`、`duplicate`、`replace_confirm`
  一定有對到的論文。這一版之前沒有任何程式把項目改成這三種狀態（辨認只做到讀前幾頁），所以既有的
  列都過得了。
- `library_item` 加 `source_upload_item_id`（來源的上傳項目；可以是空的）。外鍵連擁有者：
  `(source_upload_item_id, owner_id)` → `upload_item (id, owner_id)`（和 `pdf_file` 一樣，資料庫保證
  來源項目是同一位成員的），兩欄一起建索引。移出、復原時保留（移出整列複製到 `deleted_record`，
  復原照原值寫回）。
- 論文那一列被刪除時：照既有外鍵的慣例（`library_item.paper_id`、`pdf_file.paper_id` 都沒有
  `ON DELETE`），擋下刪除。上傳項目本來就不能刪（應用程式角色沒有 DELETE）。
- `paper.title` 加三連字元的 GIN 索引（`ix_paper_title_trgm`，`gin_trgm_ops`）：沒有索引時，10,400
  篇的標題比對量到中位數約 225 ms、超過 200 ms 的門檻；有索引時約 6 ms（數字在 ADR-0013「2026-12-17
  補」）。建索引時 `paper` 不能寫（SHARE 鎖），一萬多篇不到一秒。需要 `pg_trgm`（第一個遷移就
  檢查）。

和 `radar/repo/uploads.py`、`radar/repo/library.py` 的表定義一致（CHECK 約束 autogenerate 不比，
這裡照抄同一份條件）。0028 的檔案不改。

降版：拿掉標題索引與兩張表的新欄位、索引、外鍵與 CHECK（欄位裡的值跟著不見；之後再升版是空的）。
已經有 `matched`／`duplicate`／`replace_confirm` 的項目時，之後再升版會被 `paper_when_matched` 擋下
（審查 F2；改成「有值就拒絕降版」會讓既有的降到 0027 那條測試變紅，留給 Kevin 決定）。

版本：0032
上一版：0031
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0032"
down_revision: str | None = "0031"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_MANUAL_REASONS = "'not_found', 'non_research', 'identifier_conflict'"


def upgrade() -> None:
    op.add_column("upload_item", sa.Column("paper_id", sa.Uuid(), nullable=True))
    op.add_column("upload_item", sa.Column("manual_reason", sa.Text(), nullable=True))
    op.create_foreign_key(
        "fk_upload_item_paper_id_paper", "upload_item", "paper", ["paper_id"], ["id"]
    )
    op.create_index("ix_upload_item_paper_id", "upload_item", ["paper_id"])
    op.create_check_constraint(
        "manual_reason_values",
        "upload_item",
        f"manual_reason IS NULL OR manual_reason IN ({_MANUAL_REASONS})",
    )
    op.create_check_constraint(
        "paper_when_matched",
        "upload_item",
        "status NOT IN ('matched', 'duplicate', 'replace_confirm') OR paper_id IS NOT NULL",
    )

    op.create_index(
        "ix_paper_title_trgm",
        "paper",
        ["title"],
        postgresql_using="gin",
        postgresql_ops={"title": "gin_trgm_ops"},
    )

    op.add_column("library_item", sa.Column("source_upload_item_id", sa.Uuid(), nullable=True))
    op.create_foreign_key(
        "fk_library_item_source_upload_item_id_upload_item",
        "library_item",
        "upload_item",
        ["source_upload_item_id", "owner_id"],
        ["id", "owner_id"],
    )
    op.create_index(
        "ix_library_item_source_upload_item_id_owner_id",
        "library_item",
        ["source_upload_item_id", "owner_id"],
    )


def downgrade() -> None:
    op.drop_index("ix_library_item_source_upload_item_id_owner_id", table_name="library_item")
    op.drop_constraint(
        "fk_library_item_source_upload_item_id_upload_item", "library_item", type_="foreignkey"
    )
    op.drop_column("library_item", "source_upload_item_id")

    op.drop_index("ix_paper_title_trgm", table_name="paper")

    op.drop_constraint("paper_when_matched", "upload_item", type_="check")
    op.drop_constraint("manual_reason_values", "upload_item", type_="check")
    op.drop_index("ix_upload_item_paper_id", table_name="upload_item")
    op.drop_constraint("fk_upload_item_paper_id_paper", "upload_item", type_="foreignkey")
    op.drop_column("upload_item", "manual_reason")
    op.drop_column("upload_item", "paper_id")
