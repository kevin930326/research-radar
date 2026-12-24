"""每週自動發佈示範站（cron 排程 `demo-export`），以及三條路共用的心跳判斷（ADR-0086）。

會做一次匯出的有三條路：每週自動的工作、`radar export-demo`、sweep 接手停住的那一筆。三條都經過
`report_demo_export`，所以「這一次有沒有完成發佈」只有一個判斷：匯出服務回了結果（記上成功，開關開著時
公開站也傳完了）才送 `demo-export` 心跳；沒做、被接手、失敗都不送，隔一週沒收到就會通知 Kevin。
`--point-to` 不是新的一次匯出，不送。
"""

from collections.abc import Callable
from datetime import datetime
from functools import partial
from pathlib import Path

import structlog

from radar.domain.demo_export import DemoExportBusyError
from radar.domain.jobs import WEEKLY_DEMO_EXPORT
from radar.domain.viewer import SystemViewer
from radar.ports import ObjectStore
from radar.repo.db import Database
from radar.services.demo_export import (
    DemoExportResult,
    DemoExportSetup,
    NoPublishedSnapshotError,
    queue_demo_export,
    run_demo_export,
)
from radar.services.demo_publish import DemoSiteUnavailableError, check_site_readable
from radar.services.scheduled import run_checked_scheduled_job

log = structlog.get_logger(__name__)


def report_demo_export(
    run: Callable[[], DemoExportResult | None], send_heartbeat: Callable[[str], None]
) -> DemoExportResult | None:
    """做 `run`（一次 `run_demo_export`）；回了結果才送 `demo-export` 心跳。回 None（那一筆已經
    結束或別的行程在做）不送；例外原樣往上丟、不送。"""
    return run_checked_scheduled_job(
        WEEKLY_DEMO_EXPORT.check, run, lambda result: result is not None, send_heartbeat
    )


def weekly_demo_export(
    actor: SystemViewer,
    database: Database,
    setup: DemoExportSetup,
    output_root: Path,
    *,
    clock: Callable[[], datetime],
    send_heartbeat: Callable[[str], None],
    site: ObjectStore | None = None,
) -> DemoExportResult | None:
    """為最新已發佈的快照新增一筆匯出並做完。`site` 的規則同 `run_demo_export`，在新增之前就檢查。

    還沒有已發佈的快照、最新的快照已經有一筆在進行：記一行警告、正常結束（回 None），不送心跳。

    Raises:
        ValueError: `setup.publish` 卻沒有給 `site`（沒有新增匯出）。
        DemoSiteUnavailableError: 讀不到公開站的儲存空間。先讀再新增，所以沒有多一筆匯出紀錄。
        其他見 `run_demo_export`；都不送心跳。
    """
    if not setup.publish:
        site = None
    elif site is None:
        raise ValueError("RADAR_DEMO_PUBLISH 開著，但沒有示範站的儲存空間")
    else:
        try:
            check_site_readable(site)
        except DemoSiteUnavailableError as exc:
            log.error(
                "每週發佈示範站：讀不到示範站的儲存空間，沒有新增匯出、不送心跳",
                error_type=exc.error_type,
            )
            raise
    try:
        run = queue_demo_export(actor, database)
    except NoPublishedSnapshotError:
        log.warning("每週發佈示範站：還沒有已發佈的快照，沒有匯出、不送心跳")
        return None
    except DemoExportBusyError:
        log.warning("每週發佈示範站：最新的快照已經有一筆匯出在進行，沒有再匯出、不送心跳")
        return None
    return report_demo_export(
        partial(
            run_demo_export, actor, database, setup, run.id, output_root, clock=clock, site=site
        ),
        send_heartbeat,
    )
