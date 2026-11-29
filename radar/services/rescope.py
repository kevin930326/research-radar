"""重算追蹤範圍：`radar rescope`（ADR-0011「哪些論文算數」第 1 點、ADR-0065）。

依目前的設定（期刊清單、起始年、DOI 前綴）重算每篇既有論文的 `in_scope`。判定只經
`domain/scope.is_in_scope_for_dois`（`domain/rescope.rescoped_in_scope`；寫入論文時也用它），用存下的期刊、
出版年與 DOI；
不讀原始資料、不連任何外部來源、不改摘要與書目（這是和 `radar reparse` 的分工，ADR-0065）。

- `preview_rescope`（試跑）：一個唯讀、REPEATABLE READ 的交易讀完所有論文，回報表；什麼都不寫。
- `apply_rescope`（套用）：照 `radar reparse` 先拿寫入鎖（`INGEST_WRITE_LOCK_KEY` 的獨佔 session
  級 advisory lock，拿不到就失敗）；每週更新正在抓取（有 `fetching` 的 `weekly_run`）時也拒絕。
  讀論文時用 `SELECT … FOR NO KEY UPDATE OF paper` 把每一頁的論文列鎖到交易結束
  （`repo/papers.list_scope_facts(lock=True)`）：寫入鎖只擋得住每週更新與 reparse，之後若有別的
  寫入路徑沒拿寫入鎖（例如 Epic 6 的上傳），改既有論文前也一定先用 `FOR UPDATE` 鎖論文列
  （`upsert_by_external_id` 第 2 點）；`FOR NO KEY UPDATE` 和 `FOR UPDATE` 互斥，所以兩邊會排隊，
  套用不會依讀到之後被改掉的舊資料寫錯。用 `FOR NO KEY UPDATE`、不用 `FOR UPDATE`：它不擋外鍵
  檢查的 `FOR KEY SHARE`，套用期間成員加文獻庫這類只新增「指向論文」的列不用排隊（AI 結果、向量的
  寫入自己會先 `FOR UPDATE` 鎖論文列，仍會等套用 commit）。
  鎖論文列的順序是 id 由小到大；一個交易寫很多篇、順序不固定的寫入者和它仍可能死結，PostgreSQL
  會退回其中一個，退回的那個整個重跑即可（每週更新與 reparse 有寫入鎖，不會和它同時跑）。
  在**一個交易**裡重算 → 只改值會變的列的 `in_scope`（「實驗室看得到」的欄位怎麼跟著改見
  `repo/papers.update_papers_into_scope`、`update_papers_out_of_scope`）→ 寫一筆稽核。不寫
  `first_snapshot_id`、`updated_at` 或其他欄位。跑第二次不會再改任何列（仍記一筆兩個數字都是
  0 的稽核）。
"""

import dataclasses
import uuid

import structlog

from radar.domain.permissions import Action, require
from radar.domain.rescope import RescopeReport, rescope_audit
from radar.domain.scope import ScopeSettings
from radar.domain.viewer import SystemViewer, Viewer
from radar.repo.audit import create_audit_event
from radar.repo.db import INGEST_WRITE_LOCK_KEY, Connection, Database

# 入口不能直接 import radar.repo；套用會丟這個例外，從這裡轉出去給 `radar rescope` 攔。
from radar.repo.db import AdvisoryLockLostError as AdvisoryLockLostError
from radar.repo.papers import (
    list_scope_facts,
    update_papers_into_scope,
    update_papers_out_of_scope,
)
from radar.repo.weekly_runs import find_fetching_weekly_run

log = structlog.get_logger(__name__)


class RescopeBusyError(Exception):
    """拿不到論文的寫入鎖：reparse、另一個 rescope 或每週更新正在寫入論文。"""

    def __init__(self) -> None:
        super().__init__(
            "reparse、另一個 rescope 或每週更新正在寫入論文，等它結束後再跑 radar rescope --apply"
        )


class WeeklyUpdateInProgressError(Exception):
    """每週更新正在進行（有一筆 `fetching` 的 `weekly_run`），所以不套用 rescope。

    抓完的論文還在暫存表、套用時會照當時的設定判定；和 reparse 一樣等它發佈或失敗再跑，
    兩邊的判定才對得上同一份設定。
    """

    def __init__(self, weekly_run_id: uuid.UUID) -> None:
        super().__init__(
            f"每週更新正在進行（weekly_run {weekly_run_id}），等它發佈或失敗後再跑"
            " radar rescope --apply"
        )
        self.weekly_run_id = weekly_run_id


def _check_batch_size(batch_size: int) -> None:
    if not isinstance(batch_size, int) or isinstance(batch_size, bool) or batch_size < 1:
        raise ValueError("batch_size 要是正整數")


def _plan(
    viewer: SystemViewer,
    connection: Connection,
    scope: ScopeSettings,
    batch_size: int,
    *,
    lock: bool,
) -> RescopeReport:
    """依 id 分頁讀完所有論文、逐篇重算（在呼叫端開好的交易裡）；`lock` 時讀的同時鎖住論文列
    （`list_scope_facts`）。"""
    report = RescopeReport()
    after_id: uuid.UUID | None = None
    while page := list_scope_facts(
        viewer, connection, after_id=after_id, limit=batch_size, lock=lock
    ):
        for facts in page:
            report.add(facts, scope)
        after_id = page[-1].paper_id
    return report


def preview_rescope(
    actor: Viewer, database: Database, *, scope: ScopeSettings, batch_size: int = 500
) -> RescopeReport:
    """試跑：照 `scope` 重算，回報表；只讀，什麼都不寫（也不寫稽核）。

    Raises:
        PermissionDeniedError: `actor` 不是系統工作（不碰資料庫）。
        ValueError: `batch_size` 不是正整數（不碰資料庫）。
    """
    require(actor, Action.INGEST_PAPERS, None)
    _check_batch_size(batch_size)
    viewer = SystemViewer()
    with database.read_only_snapshot_transaction() as connection:
        report = _plan(viewer, connection, scope, batch_size, lock=False)
    log.info(
        "rescope 試跑",
        papers=report.papers,
        to_out_of_scope=len(report.to_out_of_scope),
        to_in_scope=len(report.to_in_scope),
    )
    return report


def apply_rescope(
    actor: Viewer, database: Database, *, scope: ScopeSettings, batch_size: int = 500
) -> RescopeReport:
    """套用：拿寫入鎖，在一個交易裡重算、只改會變的列的 `in_scope`、寫一筆稽核；回報表
    （`applied` 為真、帶稽核事件 id）。中途失敗整個交易退回，論文都不變、也不留稽核。

    Raises:
        PermissionDeniedError: `actor` 不是系統工作（不碰資料庫）。
        ValueError: `batch_size` 不是正整數（不碰資料庫）。
        RescopeBusyError: 拿不到寫入鎖（不寫任何東西）。
        WeeklyUpdateInProgressError: 每週更新正在抓取（不寫任何東西）。
        AdvisoryLockLostError: 持鎖的連線斷了（那個交易沒有 commit，論文不變）。
    """
    require(actor, Action.INGEST_PAPERS, None)
    _check_batch_size(batch_size)
    viewer = SystemViewer()
    with database.session_lock(INGEST_WRITE_LOCK_KEY) as lock:
        if lock is None:
            raise RescopeBusyError
        with lock.transaction() as connection:
            fetching = find_fetching_weekly_run(viewer, connection)
            if fetching is not None:
                raise WeeklyUpdateInProgressError(fetching.id)
            report = _plan(viewer, connection, scope, batch_size, lock=True)
            out_ids = [change.paper_id for change in report.to_out_of_scope]
            in_ids = [change.paper_id for change in report.to_in_scope]
            out = update_papers_out_of_scope(connection, out_ids)
            back = update_papers_into_scope(connection, in_ids)
            if out != len(out_ids) or back != len(in_ids):
                # 持有寫入鎖時沒有別的寫入者改 `in_scope`；對不上代表資料在讀和寫之間變了，
                # 整個退回，重跑即可。
                raise RuntimeError("要改的篇數和實際改到的不一樣；已整個退回，重跑即可")
            audit_id = create_audit_event(
                connection, rescope_audit(to_out_of_scope=out, to_in_scope=back)
            )
    log.info(
        "rescope 已套用",
        papers=report.papers,
        to_out_of_scope=out,
        to_in_scope=back,
        audit_event_id=str(audit_id),
    )
    return dataclasses.replace(report, applied=True, audit_event_id=audit_id)
