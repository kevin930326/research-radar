"""AI 帳本能記不屬於任何一篇論文的呼叫、新增工作 `query_translate`（epic-4g PR A，Kevin 2026-12-01
選 K-C 甲）。

- `derivation_run.task` 的 CHECK 多一個 `query_translate`（照 0015 加 `embed` 的做法：drop＋create，
  名稱和原本一樣）。
- `derivation_run.paper_id` 改成可以是 NULL，加 CHECK `ck_derivation_run_paper_id_required`：
  只有不屬於論文的工作（`query_translate`、`qa_answer`）可以沒有 `paper_id`，其他工作照舊必填。
  `qa_answer` 一起列，是因為 Epic 5 的問答一題用 `retrieve` 查很多篇（Story 5.1），不屬於單一論文；
  它只是「可以」沒有，不是「一定」沒有。
- `input_kind` 的 CHECK 多一個 `query`（使用者打的查詢字）：記一筆翻譯的 run 一定要有這個值，是記帳
  的必要延伸。另加 CHECK `ck_derivation_run_query_input_paperless`：`query` 只給沒有 `paper_id` 的列
  （也就是不屬於論文的工作）；有 `paper_id` 的列照舊只有前三種，讀回 `DerivationRun`、`radar runs
  show` 時不會遇到 `query`。程式的 `InputKind`（表頭與 API 來歷的型別）不加這個值。
- 加 CHECK `ck_derivation_run_query_translate_paperless`：`query_translate` 一定沒有 `paper_id`、
  `input_kind` 一定是 `query`（翻譯永遠不屬於論文；不讓它誤掛到某一篇、被以論文為鍵的讀取看到）。
- 索引不變：`uq_derivation_run_running` 與 `ix_derivation_run_key` 都以 `paper_id` 開頭；NULL 在
  唯一索引裡彼此不相等，所以沒有 `paper_id` 的 run 不受「同一份輸入同時只有一個 running」限制
  （翻譯不需要：每次搜尋各自翻、不寫結果，擋了反而讓第二個人的翻譯失敗）。
- 既有的列都有 `paper_id`、`input_kind` 是前三種、沒有 `query_translate`，新的 CHECK 一定過（測試
  證明）；不改任何既有的列。權限不變（`llm_call` 照 0010 對應用程式角色只能新增）。

鎖：`ALTER COLUMN … DROP NOT NULL` 與 `ADD CONSTRAINT … CHECK` 在 `derivation_run` 拿 `ACCESS
EXCLUSIVE` 鎖、要檢查既有的列；持有到遷移的交易結束。

和 `radar/repo/llm_ledger.py` 的表定義一致（`alembic check` 比對可空）；CHECK 約束 autogenerate
不比，這裡照抄同一份條件。可降版：**降版會刪掉不屬於論文的 run 與它們的帳**——`paper_id` 是
NULL 的 `derivation_run`（`query_translate` 與 `input_kind` 是 `query` 的一定在裡面），先刪它們的
`llm_call`（遷移用擁有者角色，不受 0010 對應用程式角色收回 DELETE 的限制）再刪 run，然後把約束
改回 0026 的樣子。這些帳刪掉之後 `radar costs` 與預算熔斷會少算那些錢（翻譯每月上限 1 美元），
降版前先用 `radar backup` 留一份。如果有 `batch_item` 指到這些 run（程式不會這樣排：Batch 只排
三種論文工作），外鍵會讓降版失敗、不默默刪批次資料。降版和其他遷移一樣只在開發時用。

版本：0027
上一版：0026
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0027"
down_revision: str | None = "0026"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

OLD_TASKS = (
    "'zh_summary', 'classify', 'extract_model', 'merge_judge', 'qa_answer', 'eval_judge', 'embed'"
)
OLD_INPUT_KINDS = "'title', 'abstract', 'fulltext'"
# 不屬於論文的工作（和 `radar/domain/ai_outputs.PAPERLESS_TASKS` 同一份）。
PAPERLESS_TASKS = "'query_translate', 'qa_answer'"

# `task`、`input_kind` 兩個舊 CHECK 沿用 0010／0015 的寫法（不用 `op.f()`）：名稱經命名慣例變成
# `ck_derivation_run_ck_derivation_run_task`，和現在資料庫裡的一樣，drop 找得到、重建後名稱不變。
# 新的三個 CHECK 用 `op.f()` 標成最終名稱（0026 的註解），和 `repo/llm_ledger.py` 套慣例後的
# 名稱一樣。


def upgrade() -> None:
    op.drop_constraint("ck_derivation_run_task", "derivation_run", type_="check")
    op.create_check_constraint(
        "ck_derivation_run_task", "derivation_run", f"task IN ({OLD_TASKS}, 'query_translate')"
    )
    op.drop_constraint("ck_derivation_run_input_kind", "derivation_run", type_="check")
    op.create_check_constraint(
        "ck_derivation_run_input_kind",
        "derivation_run",
        f"input_kind IN ({OLD_INPUT_KINDS}, 'query')",
    )
    op.alter_column("derivation_run", "paper_id", existing_type=sa.Uuid(), nullable=True)
    op.create_check_constraint(
        op.f("ck_derivation_run_paper_id_required"),
        "derivation_run",
        f"paper_id IS NOT NULL OR task IN ({PAPERLESS_TASKS})",
    )
    op.create_check_constraint(
        op.f("ck_derivation_run_query_translate_paperless"),
        "derivation_run",
        "task <> 'query_translate' OR (paper_id IS NULL AND input_kind = 'query')",
    )
    op.create_check_constraint(
        op.f("ck_derivation_run_query_input_paperless"),
        "derivation_run",
        "input_kind <> 'query' OR paper_id IS NULL",
    )


def downgrade() -> None:
    op.drop_constraint(
        op.f("ck_derivation_run_query_input_paperless"), "derivation_run", type_="check"
    )
    op.drop_constraint(
        op.f("ck_derivation_run_query_translate_paperless"), "derivation_run", type_="check"
    )
    op.drop_constraint(op.f("ck_derivation_run_paper_id_required"), "derivation_run", type_="check")
    # `query_translate` 與 `input_kind = 'query'` 的列一定沒有 paper_id（上面兩個 CHECK），
    # 一起刪掉。
    gone = "paper_id IS NULL"
    op.execute(f"DELETE FROM llm_call WHERE run_id IN (SELECT id FROM derivation_run WHERE {gone})")
    op.execute(f"DELETE FROM derivation_run WHERE {gone}")
    op.alter_column("derivation_run", "paper_id", existing_type=sa.Uuid(), nullable=False)
    op.drop_constraint("ck_derivation_run_input_kind", "derivation_run", type_="check")
    op.create_check_constraint(
        "ck_derivation_run_input_kind", "derivation_run", f"input_kind IN ({OLD_INPUT_KINDS})"
    )
    op.drop_constraint("ck_derivation_run_task", "derivation_run", type_="check")
    op.create_check_constraint("ck_derivation_run_task", "derivation_run", f"task IN ({OLD_TASKS})")
