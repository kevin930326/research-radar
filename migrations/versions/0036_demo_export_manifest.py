"""示範站匯出存下那一版的 manifest（ADR-0061 更新）。

`demo_export` 加一個可以是空的欄位 `manifest`（`bytea`）：記成功時存下那一版 `manifest.json` 的原始
位元組。`preview/manifest.json` 與公開站的都只有一份、每次匯出都蓋掉；要用 `radar export-demo
--point-to` 指回之前的一版，得有那一版自己的。內容本來就是公開的（檔案清單、雜湊與讀數）。

不回填：0036 之前成功的匯出是空的，指不回去。沒有加檢查條件。

鎖：加一個可以是空的、沒有預設值的欄位只改目錄，不重寫表。

降版（比照 0032～0035）：有任何一筆存了 manifest 就拒絕：丟錯，整批降版退回（遷移在同一個交易），
資料一列不少、版本不變。先把 `demo_export` 鎖成 ACCESS EXCLUSIVE 再查：查完到刪欄位之間沒有人寫得進
新值。沒有值時拿掉欄位；之後再升版是空的。

版本：0036
上一版：0035
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0036"
down_revision: str | None = "0035"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("demo_export", sa.Column("manifest", sa.LargeBinary(), nullable=True))


def _refuse_if_filled() -> None:
    """`demo_export.manifest` 有值就丟錯（錯誤訊息只有表與欄位名稱，不帶任何值）。"""
    bind = op.get_bind()
    # 等鎖受 env.py 的 lock_timeout 限制。
    bind.execute(sa.text("LOCK TABLE demo_export IN ACCESS EXCLUSIVE MODE"))
    filled = bind.execute(
        sa.text("SELECT EXISTS (SELECT 1 FROM demo_export WHERE manifest IS NOT NULL)")
    ).scalar_one()
    if filled:
        raise RuntimeError(
            "0036 降版被拒：demo_export.manifest 有值（降版會丟掉存下的 manifest，之後指不回那"
            "幾版）；整批降版退回、資料不動。要降版先由管理者決定怎麼處理那些列"
        )


def downgrade() -> None:
    _refuse_if_filled()
    op.drop_column("demo_export", "manifest")
