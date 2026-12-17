"""`raw_fetch`、`api_call` 的來源收 `crossref`（2026-12-17、Story 6.4a、ADR-0082）。

用 DOI 查單篇時，Crossref 的原始回應照 AD-25 先存（`raw_fetch`）、每次 HTTP 嘗試記 `api_call`。
只換兩張表的來源 CHECK，別的表、資料都不動。

和 `radar/repo/raw_fetches.py`、`radar/repo/api_calls.py` 的表定義一致（CHECK 約束 autogenerate
不比，這裡照抄同一份條件）。

降版：已經有 `crossref` 的列時，放回舊的 CHECK 會失敗（PostgreSQL 驗證既有列），整個降版退回、
資料不刪。要降版得先由管理者決定怎麼處理那些列。

版本：0031
上一版：0030
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0031"
down_revision: str | None = "0030"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.drop_constraint("ck_raw_fetch_source", "raw_fetch", type_="check")
    op.create_check_constraint(
        "ck_raw_fetch_source", "raw_fetch", "source IN ('openalex', 'crossref')"
    )
    op.drop_constraint("ck_api_call_source", "api_call", type_="check")
    op.create_check_constraint(
        "ck_api_call_source", "api_call", "source IN ('openalex', 'workers_ai', 'crossref')"
    )


def downgrade() -> None:
    # 不刪 `crossref` 的列：有的話下面的 CHECK 驗證既有列時失敗，整個降版退回。
    op.drop_constraint("ck_api_call_source", "api_call", type_="check")
    op.create_check_constraint(
        "ck_api_call_source", "api_call", "source IN ('openalex', 'workers_ai')"
    )
    op.drop_constraint("ck_raw_fetch_source", "raw_fetch", type_="check")
    op.create_check_constraint("ck_raw_fetch_source", "raw_fetch", "source IN ('openalex')")
