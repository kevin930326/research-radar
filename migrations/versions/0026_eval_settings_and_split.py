"""評估紀錄記下用的設定、題組分兩半（epic-4c PR A、ADR-0066）。

- `eval_query` 加 `split text`（可空）：這題屬於題組的哪一半，`tune`（調整用）或 `holdout`（保留
  用），NULL＝沒分組。CHECK `ck_eval_query_split`。既有的題目都是 NULL（沒分組）；重新匯入有標記的
  題目檔才會有值。
- `eval_run` 加兩欄：
  - `settings jsonb NOT NULL DEFAULT '{}'::jsonb`：這一組實際生效的全部可覆蓋設定（格式版本、
    第幾組、共幾組、覆蓋了哪些鍵、每個鍵的值；`domain/evaluation.eval_run_settings_json`）。既有的列補
    `{}`＝「那時還沒記」。CHECK `ck_eval_run_settings_is_object`（一定是 JSON 物件）。預設值留著：
    寫入的程式一定明寫這一欄（`repo/evaluation.create_eval_run` 的 `settings` 是必填參數），留預設值
    只是讓沒帶這欄的舊寫法（例如遷移 0024 的測試）照樣寫得進去，存成「還沒記」。
  - `query_split text`（可空）：這次只跑了哪一半，NULL＝全部題目。CHECK `ck_eval_run_query_split`。
- 權限不變：`eval_run` 照 0024 只新增不改不刪（加欄位不影響 0024 的 REVOKE）；`eval_query` 照舊可以
  新增、刪除。
- 不加索引：`eval_run` 一次評估幾筆，`eval_query` 幾十題，掃全表就夠。

鎖：`ADD COLUMN`（有常數預設值的也一樣，PostgreSQL 11 起不重寫表）與 `ADD CONSTRAINT … CHECK` 在
兩張表拿 `ACCESS EXCLUSIVE` 鎖、要檢查既有的列；兩張表都很小，持有到遷移的交易結束。

和 `radar/repo/evaluation.py` 的表定義一致（`alembic check` 比對）；CHECK 約束 autogenerate 不比，
這裡照抄同一份條件。可降版：**降版會丟掉三欄的資料**——每筆 `eval_run` 當時用的設定（`settings`）
與跑了哪一半（`query_split`）、每題的分組（`eval_query.split`）。題目的分組重新匯入題目檔就回來；
**評估紀錄的設定丟了就回不來**（無法從結果重建當時用了哪個指示文字），降版前先用 `radar backup` 留
一份。降版和其他遷移一樣只在開發時用。

版本：0026
上一版：0025
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0026"
down_revision: str | None = "0025"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


# CHECK 的名稱用 `op.f()` 標成「已經是最終名稱」：不加的話 `op.create_check_constraint` 會再套一次
# 命名慣例（`ck_<表>_` 前綴），變成 `ck_eval_query_ck_eval_query_split`（0015、0021 就是這樣）。
# 用 `op.f()` 之後資料庫裡的名稱和 `repo/evaluation.py` 表定義套慣例後的名稱一樣。


def upgrade() -> None:
    op.add_column("eval_query", sa.Column("split", sa.Text(), nullable=True))
    op.create_check_constraint(
        op.f("ck_eval_query_split"), "eval_query", "split IS NULL OR split IN ('tune', 'holdout')"
    )
    op.add_column(
        "eval_run",
        sa.Column(
            "settings",
            postgresql.JSONB(),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
    )
    op.add_column("eval_run", sa.Column("query_split", sa.Text(), nullable=True))
    op.create_check_constraint(
        op.f("ck_eval_run_settings_is_object"), "eval_run", "jsonb_typeof(settings) = 'object'"
    )
    op.create_check_constraint(
        op.f("ck_eval_run_query_split"),
        "eval_run",
        "query_split IS NULL OR query_split IN ('tune', 'holdout')",
    )


def downgrade() -> None:
    op.drop_constraint(op.f("ck_eval_run_query_split"), "eval_run", type_="check")
    op.drop_constraint(op.f("ck_eval_run_settings_is_object"), "eval_run", type_="check")
    op.drop_column("eval_run", "query_split")
    op.drop_column("eval_run", "settings")
    op.drop_constraint(op.f("ck_eval_query_split"), "eval_query", type_="check")
    op.drop_column("eval_query", "split")
