"""量測環境（Story 6.3、ADR-0079）：第二道保護的檢查，與量測腳本用的成員和 session。

- `bench_database_problems`：唯讀交易裡只算數量（論文、email 不是 `@example.test` 的成員）。api、
  worker 啟動時與 `radar bench check` 都呼叫它。
- `start_bench_session`：量測腳本要的成員 `bench@example.test` 與一個 session，不經 Tunnel 與
  Access。動手前先在同一個交易裡再檢查一次第二道保護：資料庫不是空的量測資料庫就什麼都不寫。
  只能由 `radar bench session` 呼叫（那個指令先確認 `RADAR_ENVIRONMENT=bench` 與三道保護）。
- 日誌只有成員 ID 與數量，不記 email、token。
"""

from datetime import datetime

import structlog

from radar.domain.auth import NewSession
from radar.domain.bench import BENCH_MEMBER_EMAIL, BENCH_MEMBER_NAME, census_problems
from radar.domain.viewer import SystemViewer
from radar.repo.bench import count_bench_blockers
from radar.repo.db import Database
from radar.repo.members import find_allowed_member_by_email
from radar.services.auth import start_member_session
from radar.services.members import allow_member

log = structlog.get_logger(__name__)


class BenchDatabaseNotEmptyError(Exception):
    """資料庫裡已經有論文或非測試成員：不是空的量測資料庫。`problems` 只有數量。"""

    def __init__(self, problems: list[str]) -> None:
        self.problems = problems
        super().__init__("；".join(problems))


def bench_database_problems(database: Database) -> list[str]:
    """第二道保護的問題（空清單＝可以開始）。唯讀交易，只算數量。

    Raises:
        Exception: 連不上或查詢失敗（呼叫端當成「不能確認是空的」、不啟動）。
    """
    with database.read_only_snapshot_transaction() as connection:
        census = count_bench_blockers(SystemViewer(), connection)
    return census_problems(census)


def start_bench_session(actor: SystemViewer, database: Database, *, now: datetime) -> NewSession:
    """建（或沿用）成員 `bench@example.test`，替它開一個新的 session，回 cookie 要放的 token。

    Raises:
        BenchDatabaseNotEmptyError: 資料庫不是空的量測資料庫（什麼都沒寫）。
        PermissionDeniedError: `actor` 不是 `SystemViewer`。
    """
    problems = bench_database_problems(database)
    if problems:
        raise BenchDatabaseNotEmptyError(problems)
    allow_member(actor, database, email=BENCH_MEMBER_EMAIL, display_name=BENCH_MEMBER_NAME)
    with database.transaction() as connection:
        member = find_allowed_member_by_email(connection, BENCH_MEMBER_EMAIL)
        if member is None:  # 剛剛才建；被別人同時刪掉才會發生
            raise BenchDatabaseNotEmptyError(["量測環境：量測成員不見了"])
        session = start_member_session(member.viewer, connection, now=now)
    log.info("量測環境：建了量測成員的 session", member_id=str(session.member_id))
    return session
