"""量測環境的第二道保護：資料庫裡有沒有論文或非測試成員（Story 6.3、ADR-0079）。只讀、不讀內容。"""

from typing import Final

from sqlalchemy import Connection, text

from radar.domain.bench import TEST_EMAIL_DOMAIN, BenchCensus
from radar.domain.viewer import SystemViewer
from radar.repo.visibility import visible_to_system_only

# 論文只看有沒有（不數篇數：數論文的查詢只准在統計模組）。
_HAS_PAPERS_TEMPLATE: Final = "SELECT EXISTS (SELECT 1 FROM paper WHERE {visible})"
# 成員：沒有允許名單 email 的也算（認不出是不是測試成員，寧可擋下）。email 都是小寫（表的約束）。
_NON_TEST_MEMBERS_TEMPLATE: Final = (
    "SELECT count(*) FROM member AS m"
    " LEFT JOIN allowed_email AS a ON a.member_id = m.id"
    " WHERE {visible} AND (a.email IS NULL OR right(a.email, :suffix_length) <> :suffix)"
)


def count_bench_blockers(viewer: SystemViewer, connection: Connection) -> BenchCensus:
    """有沒有論文（只看有沒有，不數篇數）與 email 不是 `@example.test` 的成員數（開始前都要沒有）。

    系統身分（`visible_to_system_only`）：看得到全部，才數得準。只讀，不寫任何東西；兩句要在同一個
    快照裡讀，呼叫端用唯讀的 REPEATABLE READ 交易。

    Raises:
        TypeError: `viewer` 不是 `SystemViewer`。
    """
    visible = visible_to_system_only(viewer)  # 不是 SystemViewer 就在碰連線之前丟錯
    has_papers = connection.execute(text(_HAS_PAPERS_TEMPLATE.format(visible=visible))).scalar_one()
    non_test_members = connection.execute(
        text(_NON_TEST_MEMBERS_TEMPLATE.format(visible=visible)),
        {"suffix": TEST_EMAIL_DOMAIN, "suffix_length": len(TEST_EMAIL_DOMAIN)},
    ).scalar_one()
    return BenchCensus(has_papers=bool(has_papers), non_test_members=int(non_test_members))
