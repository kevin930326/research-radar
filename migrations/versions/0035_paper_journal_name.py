"""論文的期刊名稱（2026-12-23、ADR-0083）。

`paper` 加一個可以是空的文字欄位 `journal_name`：OpenAlex 的
`primary_location.source.display_name`，清洗過（`domain/papers.clean_journal_name`）。只拿來顯示：我的文獻庫裡追蹤範圍外的論文沒有期刊代號，
要靠它才寫得出是哪一本。不算進 `source_hash`、不進示範站的匯出。

**不回填**：既有的列都是空的；之後每週更新、`radar reparse` 重新寫到那一篇，或看不到那一篇
的人上傳同一個 DOI、OpenAlex 查得到時，才會有值（ADR-0083 的已知限制）。

CHECK：有值時是 1～300 個字元（`MAX_JOURNAL_NAME_LENGTH`，和程式同一個數字）。遷移裡寫死數字，不
import 程式的常數：之後上限改了，這一步還是當時的樣子。

和 `radar/repo/papers.py` 的表定義一致（CHECK 約束 autogenerate 不比，這裡照抄同一份條件）。

鎖：加欄位（可以是空的、沒有預設值）只改目錄；加 CHECK 要在 ACCESS EXCLUSIVE 鎖下掃一遍 `paper`
（一萬多篇不到一秒，期間讀寫 `paper` 的請求等一下）。

降版（比照 0032～0034，Kevin 2026-12-21 決定 9）：`paper.journal_name` 有值就拒絕降版：丟錯，整批
降版退回（遷移在同一個交易），資料一列不少、版本不變。先把 `paper` 鎖成 ACCESS EXCLUSIVE 再查：
查完到刪欄位之間沒有人寫得進新值。沒有值時拿掉 CHECK 與欄位；之後再升版是空的。換版後第一次每週
更新就會寫進名稱，所以實際上從那時起降不下去（ADR-0083「取捨」）。

版本：0035
上一版：0034
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0035"
down_revision: str | None = "0034"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("paper", sa.Column("journal_name", sa.Text(), nullable=True))
    op.create_check_constraint(
        "journal_name_length",
        "paper",
        "journal_name IS NULL OR char_length(journal_name) BETWEEN 1 AND 300",
    )


def _refuse_if_filled() -> None:
    """`paper.journal_name` 有值就丟錯（錯誤訊息只有表與欄位名稱，不帶任何值）。"""
    bind = op.get_bind()
    # 等鎖受 env.py 的 lock_timeout 限制。
    bind.execute(sa.text("LOCK TABLE paper IN ACCESS EXCLUSIVE MODE"))
    filled = bind.execute(
        sa.text("SELECT EXISTS (SELECT 1 FROM paper WHERE journal_name IS NOT NULL)")
    ).scalar_one()
    if filled:
        raise RuntimeError(
            "0035 降版被拒：paper.journal_name 有值（降版會丟掉存下的期刊名稱）；"
            "整批降版退回、資料不動。要降版先由管理者決定怎麼處理那些列"
        )


def downgrade() -> None:
    _refuse_if_filled()
    op.drop_constraint("journal_name_length", "paper", type_="check")
    op.drop_column("paper", "journal_name")
