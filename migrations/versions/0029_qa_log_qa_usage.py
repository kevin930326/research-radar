"""問答紀錄與每日題數（Story 5.3、FR-31、AD-4、AD-13、AD-26、ADR-0076）。

- 新增 `qa_log`：成員（`owner_id`，NOT NULL 外鍵到 `member`）一題正常結束的紀錄。問題原文
  （`question`，1 到 2000 字）、範圍（`scope`，`personal`／`lab`／`tracked`）、路由（`route`，只收
  `answer`、`not_found`、`count_redirect`、`research_question` 四種；`retrieval_only` 不存）、回答
  （`answer`，`QaAnswer` 的 JSON 物件，裡面的 `route` 要和 `route` 欄一樣）、「可能相關、但沒有
  摘要」清單（`no_abstract`，JSON 陣列）、時間（`created_at`，沒有預設值：由應用程式的時鐘
  寫入）。清單照（`owner_id`, `created_at`, `id`）的索引分頁（也當 `owner_id` 外鍵的索引）。
- 新增 `qa_usage`：（成員, 台北時間的日期）一列，`question_count` 是那天用掉幾題（≥ 0）。主鍵照
  慣例是 uuid（不用複合主鍵，schema 體檢不用加例外）；（`owner_id`, `usage_date`）UNIQUE（加一的
  upsert 靠它，也當 `owner_id` 外鍵的索引）。日期欄不叫 `*_at`（`*_at` 一定是 timestamptz）。
- 權限：`qa_log` 收回應用程式角色的 UPDATE（只新增、刪除；使用者刪自己的紀錄是直接刪，不複製到
  `deleted_record`，AD-26 的例外）。`qa_usage` 收回應用程式角色的 DELETE：刪問答紀錄不會讓已經
  用掉的題數歸零（AD-13）；UPDATE 縮到只有 `question_count` 一欄（加一的 upsert 只改它；成員、
  日期改不了，審查 A3）。TRUNCATE、REFERENCES、TRIGGER 本來就沒有（0001 的預設權限只給
  SELECT、INSERT、UPDATE、DELETE），遷移測試逐項核對。
- 只建新表，不改任何既有的表。

和 `radar/repo/qa_history.py` 的表定義一致（`alembic check` 比對）；CHECK 約束 autogenerate 不比，
這裡照抄同一份條件。可降版（降版會丟掉兩張表與裡面的資料）。

版本：0029
上一版：0028（上傳的三張表，Story 6.1）
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

from radar.domain.database_requirements import APP_ROLE

revision: str = "0029"
down_revision: str | None = "0028"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "qa_log",
        sa.Column("id", sa.Uuid(), server_default=sa.text("uuidv7()"), nullable=False),
        sa.Column("owner_id", sa.Uuid(), nullable=False),
        sa.Column("question", sa.Text(), nullable=False),
        sa.Column("scope", sa.Text(), nullable=False),
        sa.Column("route", sa.Text(), nullable=False),
        sa.Column("answer", JSONB(), nullable=False),
        sa.Column("no_abstract", JSONB(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_qa_log"),
        sa.ForeignKeyConstraint(["owner_id"], ["member.id"], name="fk_qa_log_owner_id_member"),
        sa.CheckConstraint(
            "char_length(question) BETWEEN 1 AND 2000", name="ck_qa_log_question_length"
        ),
        sa.CheckConstraint(
            "scope IN ('personal', 'lab', 'tracked')", name="ck_qa_log_scope_values"
        ),
        sa.CheckConstraint(
            "route IN ('answer', 'not_found', 'count_redirect', 'research_question')",
            name="ck_qa_log_route_values",
        ),
        sa.CheckConstraint(
            # `answer` 裡沒有 `route` 時是 NULL：用 `=` 會讓 CHECK 放行。
            "jsonb_typeof(answer) = 'object' AND (answer ->> 'route') IS NOT DISTINCT FROM route",
            name="ck_qa_log_answer_route",
        ),
        sa.CheckConstraint(
            "jsonb_typeof(no_abstract) = 'array'", name="ck_qa_log_no_abstract_array"
        ),
    )
    op.create_index("ix_qa_log_owner_id_created_at_id", "qa_log", ["owner_id", "created_at", "id"])

    op.create_table(
        "qa_usage",
        sa.Column("id", sa.Uuid(), server_default=sa.text("uuidv7()"), nullable=False),
        sa.Column("owner_id", sa.Uuid(), nullable=False),
        sa.Column("usage_date", sa.Date(), nullable=False),
        sa.Column("question_count", sa.Integer(), nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_qa_usage"),
        sa.ForeignKeyConstraint(["owner_id"], ["member.id"], name="fk_qa_usage_owner_id_member"),
        sa.UniqueConstraint("owner_id", "usage_date", name="uq_qa_usage_owner_id_usage_date"),
        sa.CheckConstraint("question_count >= 0", name="ck_qa_usage_question_count_not_negative"),
    )

    # 問答紀錄只新增、刪除；題數不能被刪（刪紀錄不會讓題數歸零），加一只改 `question_count`。
    op.execute(f"REVOKE UPDATE ON qa_log FROM {APP_ROLE}")
    op.execute(f"REVOKE UPDATE, DELETE ON qa_usage FROM {APP_ROLE}")
    op.execute(f"GRANT UPDATE (question_count) ON qa_usage TO {APP_ROLE}")


def downgrade() -> None:
    op.drop_table("qa_usage")
    op.drop_table("qa_log")
