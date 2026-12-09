"""量測環境（Story 6.3、ADR-0079）：第二道保護的檢查，與量測腳本用的成員和 session。

- `bench_database_problems`：唯讀交易裡只算數量（論文、email 不是 `@example.test` 的成員）。api、
  worker 啟動時與 `radar bench check` 都呼叫它。
- `start_bench_session`：量測腳本要的成員 `bench@example.test` 與一個 session，不經 Tunnel 與
  Access。先驗身分（不是 `SystemViewer` 就在碰資料庫之前拒絕），再在**同一個交易**裡重查第二道
  保護、建（或沿用）成員（呼叫既有的 `allow_member`，含稽核）、建 session：資料庫不是空的量測
  資料庫就什麼都不寫，中途任何一步失敗整個退回（不留成員）。只能由 `radar bench session` 呼叫
  （那個指令先確認 `RADAR_ENVIRONMENT=bench` 與三道保護）。
- 日誌只有成員 ID 與數量，不記 email、token。
"""

from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime

import structlog

from radar.domain.auth import NewSession
from radar.domain.bench import (
    BENCH_MEMBER_EMAIL,
    BENCH_MEMBER_NAME,
    DatabaseTarget,
    census_problems,
)
from radar.domain.permissions import Action, PermissionDeniedError
from radar.domain.viewer import SystemViewer
from radar.repo.bench import count_bench_blockers
from radar.repo.db import Database, DbConnection
from radar.repo.members import find_allowed_member_by_email
from radar.services.auth import start_member_session
from radar.services.members import allow_member

log = structlog.get_logger(__name__)


class BenchDatabaseNotEmptyError(Exception):
    """資料庫裡已經有論文或非測試成員：不是空的量測資料庫。`problems` 只有數量。"""

    def __init__(self, problems: list[str]) -> None:
        self.problems = problems
        super().__init__("；".join(problems))


def connection_target(url: str) -> DatabaseTarget | None:
    """建連線池用的解析器（SQLAlchemy）讀到的主機與資料庫名稱（入口拿來和第一道的讀法比對）。
    不連線；解析不了回 None。"""
    target = Database.url_target(url)
    return None if target is None else DatabaseTarget(host=target[0], database=target[1])


def bench_database_problems(database: Database) -> list[str]:
    """第二道保護的問題（空清單＝可以開始）。唯讀交易，只算數量。

    Raises:
        Exception: 連不上或查詢失敗（呼叫端當成「不能確認是空的」、不啟動）。
    """
    with database.read_only_snapshot_transaction() as connection:
        census = count_bench_blockers(SystemViewer(), connection)
    return census_problems(census)


class _OpenTransaction(Database):
    """已經開好的交易，交給只收 `Database` 的既有 services 函式（`allow_member`）用：`transaction()`
    直接給同一條連線，不另開、不 commit（成敗由外層的交易決定）。只支援 `transaction()`。

    `allow_member` 自己開 `database.transaction()`；照原樣呼叫會開另一個交易，成員就可能在 session
    建失敗時留下。這樣包一層，既有函式的簽名與行為都不用改（Opus L3）。
    """

    def __init__(self, connection: DbConnection) -> None:  # 不建連線池：只轉交這一條連線
        self._open = connection

    @contextmanager
    def transaction(self) -> Iterator[DbConnection]:
        yield self._open


def start_bench_session(actor: SystemViewer, database: Database, *, now: datetime) -> NewSession:
    """建（或沿用）成員 `bench@example.test`，替它開一個新的 session，回 cookie 要放的 token。

    盤點、建成員（照常呼叫 `allow_member`：email 正規化、名稱檢查、稽核都照它的規則）、建 session 在
    同一個交易：任何一步失敗整個退回。

    Raises:
        PermissionDeniedError: `actor` 不是 `SystemViewer`（還沒碰資料庫）。
        BenchDatabaseNotEmptyError: 資料庫不是空的量測資料庫（什麼都沒寫）。
    """
    if not isinstance(actor, SystemViewer):
        raise PermissionDeniedError(actor, Action.MANAGE_ALLOWLIST)
    with database.transaction() as connection:
        problems = census_problems(count_bench_blockers(actor, connection))
        if problems:
            raise BenchDatabaseNotEmptyError(problems)
        allow_member(
            actor,
            _OpenTransaction(connection),
            email=BENCH_MEMBER_EMAIL,
            display_name=BENCH_MEMBER_NAME,
        )
        member = find_allowed_member_by_email(connection, BENCH_MEMBER_EMAIL)
        assert member is not None  # 同一個交易裡剛建（或本來就有）的
        session = start_member_session(member.viewer, connection, now=now)
    log.info("量測環境：建了量測成員的 session", member_id=str(session.member_id))
    return session
