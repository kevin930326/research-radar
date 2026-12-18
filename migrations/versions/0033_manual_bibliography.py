"""手填書目的兩欄（2026-12-18、Story 6.5a、ADR-0013「2026-12-18 補」、AD-6）。

`paper` 加兩個可以是空的欄位，只有手填書目（`origin = 'manual'`，經 `repo/papers.create_manual`）
會有值：

- `manual_venue`：成員填的期刊或出處（文字）。
- `manual_doi`：成員填的 DOI（`normalize_doi` 過的文字）。**不是識別碼**：不寫進 `external_id`，
  所以別人上傳同一個 DOI 時 `upsert_by_external_id`、`find_paper_ids_by_dois` 都對不到這一筆
  （會和既有論文撞，也會讓別人從 DOI 看出這一筆存在）。

「是誰填的」（AD-6）**不放在 `paper`**：`paper` 在備份裡是共用資料，不准有成員欄位或指到 `member`
的外鍵（ADR-0051、架構測試 `test_every_table_is_classified_for_backup`）。改記在成員資料的稽核事件
（`save_upload_manual_entry`：`actor_member_id` 是誰填的、`target_id` 是這篇論文）。

CHECK：兩欄有值時不是空字串；有值時 `origin` 一定是 `manual`（其他來源的論文不會被寫上成員填的
東西）。**不加**「`origin = 'manual'` 時某一欄一定有值」這類 CHECK（TASK「顧問定的技術做法」：既有
測試直接用 SQL 做出手填的論文；規則由 `create_manual` 守）。既有的列兩欄都是空的，CHECK 都過得了。

和 `radar/repo/papers.py` 的表定義一致（CHECK 約束 autogenerate 不比，這裡照抄同一份條件）。

鎖：加欄位（可以是空的、沒有預設值）只改目錄；加 CHECK 要在 ACCESS EXCLUSIVE 鎖下掃一遍 `paper`
（一萬多篇不到一秒，期間讀寫 `paper` 的請求等一下）。

降版（比照 0032，Kevin 2026-12-18 決定 2 的同一個意思）：兩欄任何一欄有值就拒絕降版：丟錯，整批降版
退回（遷移在同一個交易），資料一列不少、版本不變。先把 `paper` 鎖成 ACCESS EXCLUSIVE 再查：查完到
刪欄位之間沒有人寫得進新值。兩欄都沒有值時拿掉兩欄與它們的 CHECK。手填書目只填標題的（兩欄都空）
降得下去，但它一定接著一個對到它的上傳項目（`upload_item.paper_id`），所以 0032 會擋；從最新一路降到
0031 以下時，這一步先降、0032 再擋，也一起退回。

版本：0033
上一版：0032
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0033"
down_revision: str | None = "0032"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# 降版前要是空的兩欄；照這個順序查、照這個順序寫進錯誤訊息。
_FILLED_COLUMNS = ("manual_venue", "manual_doi")


def upgrade() -> None:
    op.add_column("paper", sa.Column("manual_venue", sa.Text(), nullable=True))
    op.add_column("paper", sa.Column("manual_doi", sa.Text(), nullable=True))
    op.create_check_constraint(
        "manual_venue_not_empty", "paper", "manual_venue IS NULL OR manual_venue <> ''"
    )
    op.create_check_constraint(
        "manual_doi_not_empty", "paper", "manual_doi IS NULL OR manual_doi <> ''"
    )
    op.create_check_constraint(
        "manual_fields_only_when_manual",
        "paper",
        "origin = 'manual' OR (manual_venue IS NULL AND manual_doi IS NULL)",
    )


def _refuse_if_filled() -> None:
    """兩欄任何一欄有值就丟錯（錯誤訊息只有表與欄位名稱，不帶任何值）。"""
    bind = op.get_bind()
    # 等鎖受 env.py 的 lock_timeout 限制。
    bind.execute(sa.text("LOCK TABLE paper IN ACCESS EXCLUSIVE MODE"))
    filled = [
        f"paper.{column}"
        for column in _FILLED_COLUMNS
        if bind.execute(
            sa.text(f"SELECT EXISTS (SELECT 1 FROM paper WHERE {column} IS NOT NULL)")
        ).scalar_one()
    ]
    if filled:
        raise RuntimeError(
            "0033 降版被拒：" + "、".join(filled) + " 有值（降版會丟掉成員手填的書目）；"
            "整批降版退回、資料不動。要降版先由管理者決定怎麼處理那些列"
        )


def downgrade() -> None:
    _refuse_if_filled()
    op.drop_constraint("manual_fields_only_when_manual", "paper", type_="check")
    op.drop_constraint("manual_doi_not_empty", "paper", type_="check")
    op.drop_constraint("manual_venue_not_empty", "paper", type_="check")
    op.drop_column("paper", "manual_doi")
    op.drop_column("paper", "manual_venue")
