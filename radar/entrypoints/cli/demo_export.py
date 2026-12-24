"""`radar export-demo`（Story 3.7、ADR-0007、ADR-0061、AD-20）：把示範站要的資料匯出成靜態檔，寫到
`$RADAR_DEMO_EXPORT_DIR/preview/`；`RADAR_DEMO_PUBLISH` 開著時再傳到公開站讀的儲存空間。
`--point-to <匯出編號>` 不匯出，把示範站指回之前成功的一版（`services/demo_point_to.py`）。

輸出資料夾只看 `RADAR_DEMO_EXPORT_DIR`（和 worker 的匯出工作同一個設定）：這一次中斷、之後由 sweep
補排給 worker 時，寫到的是同一個地方（ADR-0061）。沒設時不連資料庫、退出碼 1。

為最新已發佈的快照新增一筆 `demo_export`（同一個快照已經有排隊中或執行中的就拒絕），接著在這個
行程裡直接做那一次匯出（不經佇列；接手、發佈鎖、補記成功和 worker 走同一套）。自我檢查沒過時不寫
任何檔、`manifest.json` 不換，印出每一條原因、退出碼 1。

`RADAR_DEMO_PUBLISH` 開著時，連資料庫之前先檢查示範站的儲存空間設好了沒（缺欄位、和別的用途同一個
bucket 都拒絕，只寫環境變數名稱），再讀它一次：讀不到就停下，不新增匯出紀錄。傳到一半停下時明講公開
站「沒有更新」或「不確定」，退出碼 1，那一筆之後由 worker 接手傳完。

manifest 已經換好、狀態卻沒記上時（`DemoExportPublishedUnrecordedError`）印「已發佈、狀態待補記」，
退出碼 1（不用重跑，之後由 worker 接手補記）。

成功時送 `demo-export` 心跳（和每週自動的同一個，ADR-0086）；沒設網址只記警告、送不出去只記錯誤，都
不影響退出碼。`--point-to` 不送。

成功時另外印：排除清單對到幾篇論文（0 篇時多印一行提醒）、全文比對讀到多少與比了多少（太短、和標題
一樣的不比），以及這次沒有發現卡（現在固定沒有，匯出照常）。

輸出與日誌只有匯出編號、篇數與原因，不印連線字串或資料內容。設定錯誤（`ConfigError`）印出每一條
原因（照設計只有環境變數或設定檔的名稱與原因，不含設定值）；其他錯誤只記類別名稱（和 worker 一樣）。
"""

import uuid
from datetime import UTC, datetime
from functools import partial
from pathlib import Path
from typing import Annotated, NoReturn

import structlog
import typer

from radar.config import (
    ConfigError,
    database_pool_size,
    env_name,
    heartbeat_urls,
    load_context_values,
    load_domain_config,
    load_models_config,
    load_settings,
    load_taxonomy,
    load_trend_config,
)
from radar.domain.contracts import build_trend_params
from radar.domain.demo_export import DemoExportBusyError
from radar.domain.demo_site import demo_site_problems
from radar.domain.settings import Settings
from radar.domain.viewer import SystemViewer
from radar.entrypoints.bootstrap import build_database, build_demo_site_store, build_heartbeat
from radar.entrypoints.logging_config import configure_logging
from radar.services.demo_export import (
    DemoExportCheckError,
    DemoExportError,
    DemoExportPublishedUnrecordedError,
    DemoExportSetup,
    DemoExportTakenOverError,
    NoPublishedSnapshotError,
    queue_demo_export,
    run_demo_export,
)
from radar.services.demo_point_to import (
    DemoPointToPendingError,
    DemoPointToRefusedError,
    point_demo_export,
)
from radar.services.demo_publish import (
    DemoSiteSyncPendingError,
    DemoSiteUnavailableError,
    check_site_readable,
)
from radar.services.demo_schedule import report_demo_export

log = structlog.get_logger(__name__)


def _fail(headline: str, problems: list[str]) -> NoReturn:
    typer.echo(headline, err=True)
    for problem in problems:
        typer.echo(f"- {problem}", err=True)
    raise typer.Exit(1)


def export_demo(
    point_to: Annotated[
        str | None,
        typer.Option(
            "--point-to",
            metavar="匯出編號",
            help="不匯出，把示範站指回之前成功的一版（例如 12-3）",
        ),
    ] = None,
) -> None:
    """把示範站的資料匯出成靜態檔，寫到 RADAR_DEMO_EXPORT_DIR/preview/；RADAR_DEMO_PUBLISH 開著時
    （預設關）再傳到公開站。

    退出碼：成功 0；還沒有已發佈的快照、已經有匯出在進行、自我檢查沒過、公開站沒傳完、設定錯誤或其他
    失敗 1。
    """
    configure_logging()
    try:
        settings = load_settings()
        domain_config = load_domain_config()
        setup = DemoExportSetup(
            models=load_models_config(),
            taxonomy=load_taxonomy(),
            context_values=load_context_values(),
            journals=domain_config.journals,
            exclusions=domain_config.demo_publishers.exclusions(),
            params=build_trend_params(load_trend_config(), domain_config.journals),
            publish=settings.demo_publish,
            keep=settings.demo_export_keep,
        )
    except ConfigError as exc:
        log.error("設定錯誤，無法匯出示範站", problems=exc.problems)
        _fail("設定錯誤，沒有匯出：", exc.problems)
    if setup.publish and (problems := demo_site_problems(settings, env_name)):
        _fail("RADAR_DEMO_PUBLISH 開著，但示範站的儲存空間沒設好，沒有匯出：", problems)
    if settings.demo_export_dir is None:
        _fail("沒有設定 RADAR_DEMO_EXPORT_DIR（匯出寫到哪個資料夾），沒有匯出", [])
    output_dir = Path(settings.demo_export_dir)
    if point_to is not None:
        _point_to(settings, setup, point_to, output_dir)
        return
    demo_export_id: uuid.UUID | None = None
    try:
        site = build_demo_site_store(settings) if setup.publish else None
        if site is not None:
            # 金鑰或 bucket 填錯最常在第一次開開關時發生：在新增匯出紀錄之前就停下，修好馬上能重跑。
            check_site_readable(site)
        database = build_database(settings, pool_size=database_pool_size(settings, "cli"))
        run = queue_demo_export(SystemViewer(), database)
        demo_export_id = run.id
        result = report_demo_export(
            partial(
                run_demo_export,
                SystemViewer(),
                database,
                setup,
                run.id,
                output_dir,
                clock=lambda: datetime.now(UTC),
                site=site,
            ),
            build_heartbeat(settings, heartbeat_urls(settings)),
        )
    except ConfigError as exc:
        _fail("RADAR_DEMO_PUBLISH 開著，但示範站的儲存空間沒設好，沒有匯出：", exc.problems)
    except DemoSiteUnavailableError as exc:
        queued = (
            "" if demo_export_id is None else "。這一次已經排入，1 小時後由 worker 接手，不用重跑"
        )
        _fail(f"{exc}，沒有匯出{queued}", [])
    except NoPublishedSnapshotError:
        _fail("還沒有已發佈的快照，沒有匯出", [])
    except DemoExportBusyError:
        _fail(
            "最新的快照已經有一筆排隊中或執行中的匯出，沒有再匯出一次"
            "（上一次中斷的話：排隊中 1 小時、執行中 6 小時後由 worker 接手做完）",
            [],
        )
    except DemoExportPublishedUnrecordedError as exc:
        # manifest 已經換好（讀者看得到新的一批），只是狀態沒記上：不要讓人以為沒發佈、又重跑一次。
        log.error(
            "示範站匯出已發佈，狀態待補記",
            export_id=exc.export_id,
            error_type=exc.error_type,
        )
        _fail(
            f"已發佈：manifest.json 已經換成 {exc.export_id}，但狀態沒有記上（{exc.error_type}）。"
            "不用重跑；這一筆停在執行中，6 小時後由 worker 接手補記成功",
            [],
        )
    except DemoSiteSyncPendingError as exc:
        _fail(_pending_message(exc), [])
    except DemoExportTakenOverError:
        _fail("這一次匯出被別的行程接手，這個指令沒有寫任何檔", [])
    except DemoExportCheckError as exc:
        _fail("自我檢查沒過，沒有寫任何檔、manifest.json 沒換：", exc.problems)
    except DemoExportError as exc:
        _fail(f"匯出失敗（{exc.failure.value}）：{exc}", [])
    except Exception as exc:
        # 例外訊息可能含主機與帳號，只記類別名稱。
        log.error(
            "示範站匯出失敗",
            error_type=type(exc).__name__,
            demo_export_id=None if demo_export_id is None else str(demo_export_id),
        )
        _fail(f"匯出失敗（{type(exc).__name__}）；細節見日誌", [])
    if result is None:
        _fail("這一次匯出已經結束或正由別的行程在做，沒有再做", [])
    typer.echo(f"示範站匯出完成：{result.export_id}")
    typer.echo(f"論文：{result.paper_count} 篇，其中有完整內容 {result.full_content_count} 篇")
    if result.withheld is not None:
        typer.echo(f"排除清單的論文：共 {result.excluded_count} 篇")
        if not result.excluded_count:
            typer.echo("排除清單沒有對到任何論文：請確認 config/demo_publishers.yaml 沒有寫錯")
        typer.echo(
            f"全文比對：讀到 {result.withheld.papers} 篇的摘要，"
            f"其中 {result.withheld.papers_not_compared} 篇一筆都沒比（太短或和標題一樣）；"
            f"AI 產出的文字讀到 {result.withheld.ai_texts} 段、"
            f"比了 {result.withheld.ai_texts_compared} 段。比過的都沒有整段出現在輸出檔"
        )
    if not result.has_discovery_card:
        typer.echo("這次沒有發現卡")
    typer.echo(f"manifest：{result.manifest_path}")
    if setup.publish:
        typer.echo(f"公開站已經是 {result.export_id}")


def _pending_message(exc: DemoSiteSyncPendingError) -> str:
    where = f"{exc.error_type}，資料檔確認好 {exc.done}／{exc.total} 個"
    later = (
        "不用重跑：這一筆停在執行中，6 小時後由 worker 接手傳完（這段時間同一個快照不能再匯出一次）"
    )
    if exc.unsure:
        return (
            f"公開站可能已經換成 {exc.export_id}，也可能還是原來那一版（{where}）；兩版都是完整的。"
            f"{later}"
        )
    return f"公開站沒有更新：本機已經換成 {exc.export_id}，但沒有傳完（{where}）。{later}"


def _point_to(settings: Settings, setup: DemoExportSetup, export_id: str, output_dir: Path) -> None:
    """`--point-to`：指回之前成功的一版，印結果與提醒。"""
    try:
        site = build_demo_site_store(settings) if setup.publish else None
        result = point_demo_export(
            SystemViewer(),
            build_database(settings, pool_size=database_pool_size(settings, "cli")),
            setup,
            export_id,
            output_dir,
            site=site,
            notify=typer.echo,
        )
    except ConfigError as exc:
        _fail("RADAR_DEMO_PUBLISH 開著，但示範站的儲存空間沒設好，沒有換：", exc.problems)
    except DemoPointToRefusedError as exc:
        _fail(f"沒有換：{exc}", exc.problems)
    except DemoExportError as exc:
        _fail(f"沒有換（{exc.failure.value}）：{exc}", [])
    except DemoPointToPendingError as exc:
        _fail(
            f"公開站還沒確認換好（{exc.error_type}）：本機已經指到 {exc.export_id}，訪客看到的是"
            f"原來那一版或 {exc.export_id}，兩版都是完整的。請再跑一次同一個指令",
            [],
        )
    except Exception as exc:
        # 例外訊息可能含主機與帳號，只記類別名稱。
        log.error("示範站指回之前的一版失敗", error_type=type(exc).__name__)
        _fail(f"沒有做完（{type(exc).__name__}）；請再跑一次同一個指令，細節見日誌", [])
    typer.echo(
        f"示範站已經指到 {export_id}"
        if result.changed
        else f"已經是 {export_id} 這一版，沒有要換的（沒有重新檢查內容）"
    )
    if not result.local_complete:
        typer.echo("本機沒有這一版完整的檔，本機的預覽看不到內容")
    if result.in_progress:
        typer.echo(f"還有 {result.in_progress} 筆匯出沒做完，做完可能會換掉這一版")
    if setup.publish:
        typer.echo("下一次每週匯出會再發佈新的一版；要停在這一版，就關掉 RADAR_DEMO_PUBLISH")
