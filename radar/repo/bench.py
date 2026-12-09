"""量測環境的第二道保護：資料庫裡有沒有論文或非測試成員（Story 6.3、ADR-0079）。只讀、不讀內容。"""

from typing import Final

from sqlalchemy import Connection, text

from radar.domain.bench import TEST_EMAIL_DOMAIN, BenchCensus
from radar.domain.viewer import SystemViewer
from radar.repo.visibility import visible_to_system_only

# 兩句盤點讀同一個快照（Opus L2）：交易的第一句把隔離層級設成 REPEATABLE READ，之後每一句都讀交易
# 第一句查詢拿到的那一份資料。不是交易的第一句時 PostgreSQL 會拒絕（不會悄悄用 READ COMMITTED 讀）。
# 兩個數不合成一句查詢：讀 paper 又帶 count 的字串只准在統計模組
# （`tests/arch/test_stats_queries.py`）。
_SNAPSHOT_SQL: Final = "SET TRANSACTION ISOLATION LEVEL REPEATABLE READ"
# 論文只看有沒有（不數篇數：數論文的查詢只准在統計模組）。
_HAS_PAPERS_TEMPLATE: Final = "SELECT EXISTS (SELECT 1 FROM paper WHERE {visible})"
# 非測試成員（UNION 去重，同一位只算一次）：
# - 成員沒有允許名單的 email（認不出是不是測試成員，寧可擋下），或 email 不是 `@example.test`；
# - 允許名單裡任何 email 不是 `@example.test` 的列，不管它有沒有對到成員（`member_id` 現在是
#   NOT NULL＋UNIQUE，之後放寬成「先允許、登入才建成員」也照樣擋）。
# email 都是小寫（表的約束）。
_NON_TEST_MEMBERS_TEMPLATE: Final = (
    "SELECT count(*) FROM ("
    " SELECT m.id AS who FROM member AS m"
    " LEFT JOIN allowed_email AS a ON a.member_id = m.id"
    " WHERE {visible} AND (a.email IS NULL OR right(a.email, :suffix_length) <> :suffix)"
    " UNION"
    " SELECT coalesce(a.member_id, a.id) AS who FROM allowed_email AS a"
    " WHERE {visible} AND right(a.email, :suffix_length) <> :suffix"
    ") AS blockers"
)


def count_bench_blockers(viewer: SystemViewer, connection: Connection) -> BenchCensus:
    """有沒有論文（只看有沒有，不數篇數）與 email 不是 `@example.test` 的成員數（開始前都要沒有）。

    系統身分（`visible_to_system_only`）：看得到全部，才數得準。只讀，不寫任何東西。要在呼叫端開的
    交易的**第一句**呼叫：先把這個交易設成 REPEATABLE READ，兩句讀同一個快照（之後同一個交易的寫入
    照常；唯讀交易的 READ ONLY 不受影響）。

    Raises:
        TypeError: `viewer` 不是 `SystemViewer`。
        sqlalchemy.exc.DBAPIError: 不是交易的第一句（PostgreSQL 拒絕設定隔離層級）。
    """
    visible = visible_to_system_only(viewer)  # 不是 SystemViewer 就在碰連線之前丟錯
    connection.execute(text(_SNAPSHOT_SQL))
    has_papers = connection.execute(text(_HAS_PAPERS_TEMPLATE.format(visible=visible))).scalar_one()
    non_test_members = connection.execute(
        text(_NON_TEST_MEMBERS_TEMPLATE.format(visible=visible)),
        {"suffix": TEST_EMAIL_DOMAIN, "suffix_length": len(TEST_EMAIL_DOMAIN)},
    ).scalar_one()
    return BenchCensus(has_papers=bool(has_papers), non_test_members=int(non_test_members))
