"""示範站匯出（Story 3.7、ADR-0007、ADR-0061、AD-20）：把示範站要的資料匯出成靜態檔。

流程（`run_demo_export`）：

1. 一個短交易接手那一筆 `demo_export`（`update_demo_export_claimed`：`queued`，或卡在 `running` 超過
   `DEMO_EXPORT_RUNNING_STUCK` 的），拿到這一次的 `run_token`；已經結束或正由別的行程在做的不做。
2. 先看 `preview/manifest.json` 是不是已經指向這一次（上一次換好 manifest、卻沒記上成功就中斷）：是
   而且檔案的雜湊都對，就再 fsync 一次 `preview/`、補記成功、結束（不重寫）。已經指向比這次新的匯出
   時直接記成 `superseded`（不讀資料、不寫檔；這一次就算之前發佈過，也已經被新的一批取代）。現有的
   manifest 讀不懂（格式不合、別的版本寫的）時拒絕（`manifest_unreadable`），不當成沒有；兩種舊格式
   （`DemoManifestV2` 沒有 `home.json`、`galaxy.json`；`DemoManifestV1` 連 `cube.json` 也沒有）寫的
   照樣讀得懂（ADR-0062「升版」）。
3. **一個唯讀、REPEATABLE READ 的交易**（`Database.read_only_snapshot_transaction`）裡讀完全部的
   資料並做完自我檢查：匯出的資料只用 `PublicViewer` 經 repo 讀（最新已發佈的快照、每一篇
   `counted_paper` 的書目、出版社與分類、`demo_full_paper` 的摘要與兩個 AI 區塊），逐欄組成白名單
   模型、轉成 JSON；manifest 也先組好。出版社或期刊在排除清單裡的論文，就算舊的 `demo_eligible`
   還是 true，也不給完整內容（ADR-0007 第 6 項）。自我檢查另外讀 `demo_full_paper` 名單、出版社
   欄位與成員 email（**成員 email 是唯一用系統身分讀的東西**，只拿來比對、不寫進任何檔，ADR-0061），
   `domain/demo_export.check_demo_files` 檢查全部的檔。排除清單的論文的摘要與 AI 產出也在這個交易裡
   分批讀（訪客身分，只記指紋、原文不留；在開始檢查之前讀完，讀取出錯時才不會蓋掉已經找到的問題）。
   交易結束後，`check_demo_titles` 確認標題檔的每一列是那一篇的標題，
   `domain/demo_text_check.check_withheld_text` 確認排除清單的論文的文字沒有出現在任何檔。任何一項
   沒過就丟 `DemoExportCheckError`，**什麼都不寫**。排除清單沒有對到任何論文時只記警告、不擋（清單
   沒錯時也可能剛好沒有）。
   首頁的發現卡（`home.json` 的 `discovery`）現在固定是空的：記一筆警告，照常匯出（AR-60）。
4. 交易結束後，在一個短交易裡拿資料庫的發佈鎖（CLI 與 worker 共用）、確認這一筆仍是自己接手的，再拿
   `preview/` 這個資料夾本身的**檔案鎖**（`fcntl.flock` 鎖打開的目錄 fd，不另外建鎖檔；資料庫斷線
   也不會放掉；等太久記成 `output_busy`）。拿到檔案鎖之後、寫目錄前與換 manifest 前，各再確認一次
   接手代號（資料庫斷線時這一句會失敗，什麼都不寫）與 `preview/` 還在原位（打開的目錄 fd 和
   `<輸出資料夾>/preview` 是同一個資料夾）。現在的 manifest 沒有指向比這次
   新的匯出，才寫檔：資料檔先寫進暫存目錄（每個檔 fsync）、整個改名成 `preview/<匯出編號>/`（目錄
   已經存在就失敗、不覆寫），再 fsync `preview/`；換 manifest 前在檔案鎖裡再比一次新舊；
   `preview/manifest.json` 最後寫（暫存檔 fsync 後換名，換的那一下是原子的，再 fsync `preview/`）；
   同一個資料庫交易把那一筆改成 `succeeded`。**manifest 換名一成功就算已發佈**：之後的步驟（位置
   檢查、fsync、記成功、commit）失敗時丟 `DemoExportPublishedUnrecordedError`（已發佈、狀態待
   補記），中斷原樣往上丟，那一筆都留在 `running`、不記失敗。寫好匯出目錄之後、換 manifest 之前
   停下（被接手、檢查失敗、中斷）時，刪掉這次寫好的匯出目錄（manifest 沒指向它，沒有讀者讀得到）。
   記成功的同一個 UPDATE 存下這一版 `manifest.json` 的原始位元組（`--point-to` 指回時用）。
5. 其他任何一步失敗把那一筆改成 `failed`（記原因代碼）再往上丟；被別的行程接手了就不改狀態。
6. 記成功之後，另開一個短交易清掉舊的版次（`_clean_up_old_exports`）；清不掉只記日誌。還沒做完的那
   幾次的檔不清。

**`RADAR_DEMO_PUBLISH` 開著時**（`setup.publish`，另外要給 `site`）多做四件事，關著時不碰 `site`：

- 接手之前先讀一次公開站的 manifest（`demo_publish.check_site_readable`）：讀不到就什麼都不做。
- 第 2 步的補記要先用現在的設定重新檢查那一版（`services/demo_recheck.py`）：排除清單可能在停下之後
  改了。沒過就記失敗、公開站不動。
- 第 2 步的補記與第 4 步換好本機的 manifest 之後，都先把那一版傳到公開站（`_sync_site`），傳完才記
  成功；期間握著同樣兩把鎖。所以**本機換好不等於公開站換好**：傳到一半停下時丟
  `DemoSiteSyncPendingError`、那一筆留在 `running`，接手時接著傳；再試也不會好的丟
  `DemoSiteRejectedError`、記成 `failed`。
- 清舊的版次時兩邊都清。

輸出位置的讀寫一律相對於打開的目錄 fd（`O_DIRECTORY`、`O_NOFOLLOW`、`dir_fd`）：檢查之後有人把
`preview` 換成符號連結，也寫不到別處。
這個模組只寫 `<輸出資料夾>/preview/`（輸出資料夾本身沒有就建）；公開站的 `data/` 由
`services/demo_publish.py` 寫。`preview` 是符號連結時拒絕。
"""

import contextlib
import errno
import fcntl
import os
import re
import shutil
import stat
import time
import uuid
from collections.abc import Callable, Iterator, Mapping
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass, replace
from datetime import datetime
from pathlib import Path
from typing import Final, Literal

import structlog

from radar.domain.ai_blocks import AiBlock, AiBlockSettings, AiProduct
from radar.domain.context_values import ContextValues
from radar.domain.contracts import (
    FullTextLinks,
    PaperAbstract,
    SnapshotRef,
    TrendParams,
    build_display_names,
    doi_url,
    openalex_url,
)
from radar.domain.cube import build_cube_rows
from radar.domain.demo_export import (
    CUBE_FILE,
    DEMO_FILE_PATH_PATTERN,
    GALAXY_FILE,
    HOME_FILE,
    MANIFEST_FILE,
    PAPERS_DIR,
    PAPERS_INDEX_FILE,
    PREVIEW_DIR,
    SHARD_SIZE,
    TAXONOMY_FILE,
    TITLES_FILE,
    DemoBiblio,
    DemoClassificationBlock,
    DemoCube,
    DemoExportFailure,
    DemoExportRun,
    DemoFileEntry,
    DemoGalaxy,
    DemoHome,
    DemoHomeJournal,
    DemoManifest,
    DemoPaper,
    DemoPaperBiblio,
    DemoPaperFacts,
    DemoPaperFull,
    DemoPaperShard,
    DemoPapersIndex,
    DemoResearchModelBlock,
    DemoSummary,
    DemoTaxonomy,
    DemoTitles,
    DemoZhSummaryBlock,
    ForbiddenText,
    build_demo_client_config,
    check_demo_files,
    check_demo_titles,
    data_file_path,
    demo_eligible_for,
    demo_eligible_paper_ids,
    dump_demo_file,
    excluded_publisher_paper_ids,
    export_order,
    index_columns,
    is_current_format,
    parse_demo_manifest,
    shard_file_name,
)
from radar.domain.demo_export import DemoExportError as DemoExportError  # 明確轉出：入口從這裡拿
from radar.domain.demo_text_check import (
    WithheldCoverage,
    WithheldTextIndex,
    check_withheld_text,
)
from radar.domain.domain_config import JournalsConfig
from radar.domain.fingerprints import demo_file_sha256
from radar.domain.paper_page import journal_key_for
from radar.domain.policy import PublisherExclusions
from radar.domain.pricing import ModelsConfig
from radar.domain.sweep import DEMO_EXPORT_RUNNING_STUCK
from radar.domain.taxonomy import Taxonomy
from radar.domain.viewer import PublicViewer, SystemViewer
from radar.ports import ObjectStore
from radar.repo.ai_blocks import find_ai_block
from radar.repo.ai_outputs import list_demo_withheld_ai_texts
from radar.repo.db import Database, DbConnection
from radar.repo.demo_exports import (
    DEMO_PUBLISH_LOCK_KEY,
    create_demo_export,
    list_demo_exports_in_progress,
    list_succeeded_demo_export_ids,
    update_demo_export_claimed,
    update_demo_export_finished,
    update_demo_export_if_owned,
)
from radar.repo.members import list_member_emails
from radar.repo.papers import (
    find_paper_llm_source,
    list_demo_full_paper_ids,
    list_demo_paper_facts,
    list_demo_publisher_facts,
    list_demo_withheld_abstracts,
)
from radar.repo.snapshots import find_latest_published_snapshot
from radar.repo.stats import (
    list_cube_counts,
    list_demo_cube_key_counts,
    list_demo_cube_pending_counts,
    list_demo_cube_topic_pair_counts,
)
from radar.services.ai_blocks import demo_ai_block_settings
from radar.services.demo_publish import (
    DemoSiteRejectedError,
    DemoSiteSyncPendingError,
    DemoSiteUnavailableError,
    check_site_readable,
    clean_up_local,
    clean_up_site,
    matches_entry,
    read_site_manifest,
    sync_demo_site,
)
from radar.services.demo_recheck import recheck_demo_version

log = structlog.get_logger(__name__)

_DATA_FILE = re.compile(DEMO_FILE_PATH_PATTERN)

# 全文比對一次讀幾篇排除論文的摘要與 AI 產出：讀完一批就只留指紋，原文不會全部同時在記憶體裡。
_WITHHELD_BATCH_SIZE: Final = 200


@dataclass(frozen=True)
class DemoExportSetup:
    """匯出要的設定（入口讀好設定檔組成；services 不讀設定）：模型（判定 AI 區塊「目前這組鍵」）、
    分類表、情境值清單、追蹤的期刊（ISSN-L → 期刊代號、顯示名稱）、示範站不放完整內容的出版社與
    期刊（`config/demo_publishers.yaml`）、自我檢查要找的金絲雀字串（測試環境放；正式環境是空的）、
    `RADAR_DEMO_PUBLISH`（預設關）、本機與公開站各保留最近幾次。`params` 是 `cube.json` 的規則設定值
    （`contracts.build_trend_params` 組好，Story 3.15）。"""

    models: ModelsConfig
    taxonomy: Taxonomy
    context_values: ContextValues
    journals: JournalsConfig
    exclusions: PublisherExclusions
    params: TrendParams
    canaries: tuple[str, ...] = ()
    publish: bool = False
    keep: int = 4


@dataclass(frozen=True)
class DemoExportResult:
    """一次成功的匯出：匯出編號、論文篇數、有完整內容的篇數、manifest 的位置。

    `has_discovery_card`：首頁有沒有發現卡。`excluded_count`：排除清單對到幾篇論文；`withheld`：
    全文比對讀到多少、比了多少。補記成功（上一次就匯出好的）時這一次沒有比對，兩個都是 None。
    """

    export_id: str
    paper_count: int
    full_content_count: int
    manifest_path: Path
    has_discovery_card: bool = False
    excluded_count: int | None = None
    withheld: WithheldCoverage | None = None


class DemoExportCheckError(DemoExportError):
    """寫 manifest 之前的自我檢查沒過；`problems` 是每一條原因（只有檔名、已知欄位名、論文 ID、
    問題種類）。"""

    def __init__(self, problems: list[str]) -> None:
        self.problems = problems
        super().__init__(DemoExportFailure.SELF_CHECK_FAILED, f"自我檢查沒過（{len(problems)} 項）")


class DemoExportPublishedUnrecordedError(Exception):
    """manifest 已經換成這一次（讀者已經看得到新的一批，**已發佈**），但之後的步驟
    （fsync `preview/`、記成功、commit）失敗：那一筆留在 `running`，之後接手（sweep 補排）時
    補記成功、不重寫。換 manifest 的名那一下停下、又讀不出 manifest（不知道換了沒有）時也丟這個
    （當成已發佈，ADR-0061）：補排時確認，其實沒換就照一般流程重做。`error_type` 是原本的錯誤
    類別（不串原例外：訊息可能帶主機或帳號）。

    `RADAR_DEMO_PUBLISH` 開著時，只有**公開站也傳完了**、差在記成功那一步才丟這個；公開站還沒傳完的
    是 `DemoSiteSyncPendingError`。"""

    def __init__(self, export_id: str, error_type: str) -> None:
        self.export_id = export_id
        self.error_type = error_type
        super().__init__(f"{export_id} 已發佈、狀態待補記（{error_type}）")


class DemoExportTakenOverError(Exception):
    """這一筆已經被別的行程接手（或已經結束）：這個行程什麼都沒寫，也不改那一筆的狀態。"""


class NoPublishedSnapshotError(Exception):
    """還沒有已發佈的快照，沒有東西可以匯出。"""


def queue_demo_export(actor: SystemViewer, database: Database) -> DemoExportRun:
    """為最新已發佈的快照新增一筆 `queued` 的匯出（一個短交易）。`actor` 是做這件事的身分（系統）。

    Raises:
        NoPublishedSnapshotError: 還沒有已發佈的快照。
        DemoExportBusyError: 這個快照已經有排隊中或執行中的匯出（部分唯一索引）。
    """
    with database.transaction() as connection:
        run = create_demo_export(connection)
    if run is None:
        raise NoPublishedSnapshotError("還沒有已發佈的快照")
    return run


def fail_demo_export(
    actor: SystemViewer,
    database: Database,
    demo_export_id: uuid.UUID,
    failure: DemoExportFailure,
) -> bool:
    """還沒開始匯出就失敗（例如 worker 讀設定檔失敗）：照同一個接手規則接手那一筆，直接記成
    `failed`（移出起始狀態，sweep 不再補排）。回傳有沒有記到（已經結束或正由別的行程在做時不改）。
    `actor` 是做這件事的身分（系統）。"""
    with database.transaction() as connection:
        run = update_demo_export_claimed(
            connection, demo_export_id, running_stale_after=DEMO_EXPORT_RUNNING_STUCK
        )
        if run is None or run.run_token is None:
            return False
        return update_demo_export_finished(
            connection, run.id, run_token=run.run_token, failure=failure
        )


def run_demo_export(
    actor: SystemViewer,
    database: Database,
    setup: DemoExportSetup,
    demo_export_id: uuid.UUID,
    output_root: Path | None,
    *,
    clock: Callable[[], datetime],
    site: ObjectStore | None = None,
) -> DemoExportResult | None:
    """做 `demo_export_id` 那一次匯出，寫到 `output_root/preview/`（見模組說明）。那一筆已經結束、
    不存在或正由別的行程在做時什麼都不做、回 None。回結果＝這一次成功了（`setup.publish` 時公開站也
    傳完了）。

    `actor`（系統身分）只用在自我檢查讀成員 email、接手重新檢查時讀出版社（都不寫進任何檔）與清舊的
    版次時讀匯出紀錄；匯出的資料一律用 `PublicViewer` 讀。`site` 是公開站讀的儲存空間，
    `setup.publish` 時一定要給，沒開時不碰。

    Raises:
        ValueError: `setup.publish` 卻沒有給 `site`（什麼都沒做）。
        DemoSiteUnavailableError: 開始之前讀不到公開站的儲存空間（什麼都沒做，那一筆的狀態不變）。
        DemoSiteRejectedError: 這一版傳不上公開站、再試也不會好，或接手時用現在的設定重新檢查沒過
            （公開站不動，記成失敗）。
        DemoSiteSyncPendingError: 本機換好了，公開站沒有傳完（那一筆留在 `running`，接手時重做）。
        DemoExportCheckError: 自我檢查沒過（什麼都沒寫，manifest 不換）。
        DemoExportError: 其他已知的失敗（原因代碼見 `failure`）。
        DemoExportTakenOverError: 做到一半被別的行程接手（狀態不改、manifest 不換；這次寫好的匯出
            目錄刪掉；同名目錄已經不是這次寫的（被換掉）不刪，刪不掉或已經不在原位時日誌另外寫）。
        DemoExportPublishedUnrecordedError: manifest 已經換成這一次，但狀態沒記上（留在 `running`，
            之後接手時補記成功）。換 manifest 的名那一下停下、又讀不出 manifest（不知道換了沒有）
            時也當成已發佈，這次寫好的匯出目錄留著，補排時確認：真的換了就補記成功，其實沒換就照
            一般流程重做（通常碰到留著的目錄記成 `output_exists`）。換好 manifest 之後的中斷
            （`KeyboardInterrupt` 等）原樣往上丟，一樣不記失敗。
        BaseException: 讀資料庫或寫檔的錯誤、中斷原樣往上丟（換 manifest 之前的已記成 `failed`；
            換好之後或不確定換了沒有的不記，留在 `running`）。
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
                "讀不到示範站的儲存空間，這一次匯出還沒開始，之後再接手",
                demo_export_id=str(demo_export_id),
                error_type=exc.error_type,
            )
            raise
    with database.transaction() as connection:
        run = update_demo_export_claimed(
            connection, demo_export_id, running_stale_after=DEMO_EXPORT_RUNNING_STUCK
        )
    if run is None or run.run_token is None:
        log.info(
            "這一次示範站匯出已經結束、不存在或正由別的行程在做，沒有再做",
            demo_export_id=str(demo_export_id),
        )
        return None
    token = run.run_token
    out: _Output | None = None
    progress = _Progress()
    with ExitStack() as stack:
        try:
            if output_root is None:
                raise DemoExportError(DemoExportFailure.NO_OUTPUT_DIR, "沒有設定匯出的資料夾")
            out = stack.enter_context(_open_output(output_root))
            result = _recover(actor, database, setup, out, run, token, site)
            recovered = result is not None
            if result is None:
                files, result = _build_and_check(actor, database, setup, run, clock=clock)
                result = _publish(
                    actor, database, setup, out, run, token, files, result, progress, site
                )
        except DemoExportTakenOverError:
            log.warning(
                "示範站匯出被別的行程接手：manifest 沒換、狀態不改；"
                + _TAKEN_OVER_DIR[progress.dir],
                export_id=run.export_id,
            )
            raise
        except BaseException as exc:
            # 開始換名之後、清理還沒確認沒換之前又被中斷（例如連按兩次 Ctrl-C）：不知道換了沒有，
            # 一樣當成已發佈（ADR-0061）。清理確認沒換時會把 replacing 清掉。
            _record_failure(
                database,
                out,
                run,
                token,
                exc,
                published=progress.switched or progress.replacing,
                publishing=site is not None,
            )
            raise
        # 已經記成功：清舊的失敗只記日誌，不影響這一次。清到一半被中斷（worker 停下）時，這一次一樣
        # 是成功的，但中斷會往上丟，入口不會送心跳。
        _clean_up_old_exports(actor, database, out, site, keep=setup.keep)
    if recovered:
        log.info("示範站匯出已經換好 manifest，補記成功", export_id=run.export_id)
        return result
    log.info(
        "示範站匯出完成",
        export_id=result.export_id,
        paper_count=result.paper_count,
        full_content_count=result.full_content_count,
    )
    return result


def _record_failure(
    database: Database,
    out: _Output | None,
    run: DemoExportRun,
    token: uuid.UUID,
    exc: BaseException,
    *,
    published: bool,
    publishing: bool,
) -> None:
    """把那一筆記成 `failed`。`published`（這個行程已經換好 manifest，或換名那一下停下、讀不出
    manifest 而當成已換，或開始換名後清理還沒確認沒換就又被中斷）時一律不記：manifest 一換好就算
    已發佈，之後的檢查失敗或中斷都留在 `running`，sweep 補排時 `_recover` 補記（ADR-0061）。
    沒換過但 manifest 已經指向這一次、檔案都完整時也不記（被接手前的同一筆換好的）；manifest 指向
    這一次、檔案卻不完整時照樣記失敗（補記不了，不要每 6 小時重排一次）。記不上（資料庫斷線等）
    只記日誌，原本的例外照樣往上丟。

    `RADAR_DEMO_PUBLISH` 開著時另外兩種，不看本機換了沒有：`DemoSiteRejectedError`（再試也傳不上
    公開站，或重新檢查沒過）一定記失敗，`DemoSiteSyncPendingError`（沒傳完）一定不記。"""
    if isinstance(exc, DemoExportError):
        failure = exc.failure
    elif isinstance(exc, Exception):
        failure = DemoExportFailure.ERROR
    else:
        failure = DemoExportFailure.INTERRUPTED
    problems = (
        exc.problems if isinstance(exc, DemoExportCheckError | DemoSiteRejectedError) else None
    )
    if not isinstance(exc, DemoSiteRejectedError) and (
        published
        or isinstance(exc, DemoExportPublishedUnrecordedError | DemoSiteSyncPendingError)
        or (out is not None and _published_here(out, run))
    ):
        log.error(
            "本機的 manifest 已經換好（或不確定換了沒有），但沒有記上成功；公開站可能還沒傳完，"
            "sweep 補排時會確認、接著傳並補記"
            if publishing
            else "示範站匯出算已發佈（manifest 已經換好，或換名那一下停下、不確定換了沒有），但沒有"
            "記上成功；sweep 補排時會確認並補記",
            export_id=run.export_id,
            error_type=type(exc).__name__,
        )
        return
    updated = False
    try:
        with database.transaction() as connection:
            updated = update_demo_export_finished(
                connection, run.id, run_token=token, failure=failure
            )
    except Exception as record_exc:
        log.warning(
            "示範站匯出的失敗沒有記上",
            export_id=run.export_id,
            error_type=type(record_exc).__name__,
        )
    else:
        if not updated:
            log.warning("示範站匯出的狀態沒有更新：已經被別的行程接手", export_id=run.export_id)
    log.error(
        "示範站匯出失敗",
        export_id=run.export_id,
        failure=failure.value,
        error_type=type(exc).__name__,
        problems=problems,
    )


# --- 讀資料、組檔、自我檢查（同一個唯讀 REPEATABLE READ 交易）-----------------------------


def _build_and_check(
    actor: SystemViewer,
    database: Database,
    setup: DemoExportSetup,
    run: DemoExportRun,
    *,
    clock: Callable[[], datetime],
) -> tuple[dict[str, bytes], DemoExportResult]:
    viewer = PublicViewer()
    settings = demo_ai_block_settings(setup.models, setup.taxonomy, setup.context_values)
    export_id = run.export_id
    with database.read_only_snapshot_transaction() as connection:
        snapshot = find_latest_published_snapshot(viewer, connection)
        if snapshot is None or snapshot.id != run.snapshot_id:
            raise DemoExportError(
                DemoExportFailure.SNAPSHOT_CHANGED, "排入之後最新的快照變了；照新的快照再匯出一次"
            )
        ref = SnapshotRef.from_snapshot(snapshot)
        facts = list_demo_paper_facts(viewer, connection)
        papers = [_paper(viewer, connection, setup, settings, item) for item in facts]
        stale = sum(
            1
            for item, paper in zip(facts, papers, strict=True)
            if item.in_demo_full_paper and paper.full is None
        )
        if stale:
            # 舊的 demo_eligible 還是 true、但出版社或期刊在排除清單裡（清單改了還沒 reparse）。
            log.warning("示範站可用的舊判定和排除清單不一致，這幾篇不給完整內容", count=stale)
        home = _home(setup, ref, export_id)
        files = _data_files(setup, ref, export_id, papers, home)
        # 計數方塊（Story 3.15、9.2）：同一個交易、同一個訪客身分經 repo 數（AD-5、AD-19）。
        # `total`、`with_abstract` 和成員版同一個查詢；主題類四種列只算分類標籤公開的論文
        # （ADR-0074：標籤不公開的論文不算主題、也不算還沒分類）。自我檢查再用 papers-index.json
        # 重算每一格。
        cube = DemoCube(
            snapshot=ref,
            export_id=export_id,
            params=setup.params,
            rows=build_cube_rows(
                list_cube_counts(viewer, connection),
                setup.journals,
                key_cells=list_demo_cube_key_counts(viewer, connection),
                pair_cells=list_demo_cube_topic_pair_counts(viewer, connection),
                pending_cells=list_demo_cube_pending_counts(viewer, connection),
            ),
        )
        files[data_file_path(export_id, CUBE_FILE)] = dump_demo_file(cube)
        summary = _summary(papers)
        # 後面只看 `files`：整份論文物件（每一篇的摘要與 AI 內容）先放掉，不和檢查用的東西疊在
        # 記憶體裡。
        del facts, papers
        manifest = DemoManifest(
            snapshot=ref,
            export_id=export_id,
            exported_at=clock(),
            files=tuple(
                DemoFileEntry(path=path, sha256=demo_file_sha256(content), size=len(content))
                for path, content in files.items()
            ),
            summary=summary,
            client_config=build_demo_client_config(),
        )
        files[MANIFEST_FILE] = dump_demo_file(manifest)
        # 自我檢查另外讀（同一個交易），不拿組檔用的那份結果檢查自己。
        full_ids = list_demo_full_paper_ids(viewer, connection)
        publisher_facts = list_demo_publisher_facts(viewer, connection)
        excluded = excluded_publisher_paper_ids(publisher_facts, setup.exclusions)
        eligible_ids = demo_eligible_paper_ids(publisher_facts, setup.exclusions)
        withheld = _withheld_texts(viewer, connection, excluded)
        problems = check_demo_files(
            files,
            full_paper_ids=full_ids,
            forbidden=_forbidden_texts(actor, connection, setup),
            eligible_paper_ids=eligible_ids,
            excluded_paper_ids=excluded,
            journal_keys=[journal.key for journal in setup.journals.journals],
        )
    # 這兩項只看記憶體裡的檔與指紋，不用資料庫：交易結束之後才做，不多佔著它。
    problems += check_demo_titles(files)
    problems += check_withheld_text(files, withheld, excluded_paper_ids=excluded)
    coverage = withheld.coverage
    log.info(
        "示範站匯出比對了排除清單的論文的摘要與 AI 產出",
        export_id=export_id,
        excluded=len(excluded),
        papers=coverage.papers,
        papers_not_compared=coverage.papers_not_compared,
        ai_texts=coverage.ai_texts,
        ai_texts_compared=coverage.ai_texts_compared,
    )
    if not excluded:
        log.warning("示範站的排除清單沒有對到任何論文，請確認清單的內容", export_id=export_id)
    if problems:
        raise DemoExportCheckError(problems)
    if home.discovery is None:
        log.warning("這次示範站匯出沒有發現卡", export_id=export_id)
    return files, DemoExportResult(
        export_id=export_id,
        paper_count=summary.paper_count,
        full_content_count=summary.full_content_count,
        manifest_path=Path(PREVIEW_DIR) / MANIFEST_FILE,
        has_discovery_card=home.discovery is not None,
        excluded_count=len(excluded),
        withheld=coverage,
    )


def _withheld_texts(
    viewer: PublicViewer, connection: DbConnection, excluded: frozenset[uuid.UUID]
) -> WithheldTextIndex:
    """排除清單的論文的摘要與 AI 產出的指紋（全文比對用）。一批一批讀，原文讀完就丟。"""
    withheld = WithheldTextIndex()
    paper_ids = sorted(excluded)
    for start in range(0, len(paper_ids), _WITHHELD_BATCH_SIZE):
        batch = paper_ids[start : start + _WITHHELD_BATCH_SIZE]
        withheld.add_abstracts(list_demo_withheld_abstracts(viewer, connection, batch))
        withheld.add_ai_texts(list_demo_withheld_ai_texts(viewer, connection, batch))
    return withheld


def _forbidden_texts(
    actor: SystemViewer, connection: DbConnection, setup: DemoExportSetup
) -> list[ForbiddenText]:
    """任何檔都不能出現的字串：金絲雀與成員的 email。"""
    return [
        *(ForbiddenText("金絲雀字串", canary) for canary in setup.canaries),
        *_member_email_checks(actor, connection),
    ]


def _member_email_checks(actor: SystemViewer, connection: DbConnection) -> list[ForbiddenText]:
    """自我檢查要找的成員 email：AD-20「只用 PublicViewer 讀」唯一的例外（ADR-0061）。訪客身分看不到
    成員資料，用訪客身分讀會是空的、檢查等於沒做，所以用系統身分讀；只拿來比對，不寫進任何檔或日誌，
    組檔的函式拿不到這個身分。"""
    return [ForbiddenText("成員的 email", email) for email in list_member_emails(actor, connection)]


def _paper(
    viewer: PublicViewer,
    connection: DbConnection,
    setup: DemoExportSetup,
    settings: Mapping[AiProduct, AiBlockSettings],
    facts: DemoPaperFacts,
) -> DemoPaper:
    biblio = DemoBiblio(
        id=facts.paper_id,
        title=facts.title,
        authors=facts.authors,
        publication_year=facts.publication_year,
        journal=journal_key_for(setup.journals, facts.journal_issn_l),
        journal_issn_l=facts.journal_issn_l,
        volume=facts.volume,
        issue=facts.issue,
        first_page=facts.first_page,
        last_page=facts.last_page,
        doi=facts.doi,
        doi_url=None if facts.doi is None else doi_url(facts.doi),
        openalex_id=facts.openalex_id,
        openalex_url=None if facts.openalex_id is None else openalex_url(facts.openalex_id),
        cited_by_count=facts.cited_by_count,
    )
    classification: DemoClassificationBlock | None = None
    if facts.labels_allowed:
        classification = DemoClassificationBlock.from_block(
            _block(viewer, connection, facts, AiProduct.CLASSIFICATION, settings)
        )
    # 示範站可用：資料庫存的 `demo_eligible`（view `demo_full_paper` 用的同一欄），而且出版社與期刊
    # 這時直接對排除清單也沒有對上（不只信存的值，ADR-0007 第 6 項、ADR-0052）。完整內容只給在
    # view 裡、而且這一次判定也可以的論文，所以有完整內容的一定 demo_eligible。
    eligible = demo_eligible_for(
        facts.demo_eligible,
        facts.publisher_ids,
        facts.publisher_names,
        facts.journal_issn_l,
        setup.exclusions,
    )
    full: DemoPaperFull | None = None
    if facts.in_demo_full_paper and eligible:
        source = find_paper_llm_source(viewer, connection, facts.paper_id, for_update=False)
        if source is None or source.abstract is None:
            # 同一個 REPEATABLE READ 交易裡不會發生：view 說有目前的摘要，這裡就讀得到。
            raise DemoExportError(DemoExportFailure.ERROR, "demo_full_paper 的論文讀不到摘要")
        full = DemoPaperFull(
            paper_id=facts.paper_id,
            abstract=PaperAbstract.from_current(source.abstract),
            zh_summary=DemoZhSummaryBlock.from_block(
                _block(viewer, connection, facts, AiProduct.ZH_SUMMARY, settings)
            ),
            research_model=DemoResearchModelBlock.from_block(
                _block(viewer, connection, facts, AiProduct.RESEARCH_MODEL, settings)
            ),
        )
    return DemoPaper(
        biblio=DemoPaperBiblio(
            biblio=biblio,
            links=FullTextLinks(doi_url=biblio.doi_url, open_access_url=None),
            classification=classification,
            has_abstract=facts.abstract_source is not None,
            has_full_content=full is not None,
            demo_eligible=eligible,
            is_new_this_week=facts.is_new_this_week,
        ),
        full=full,
    )


def _block(
    viewer: PublicViewer,
    connection: DbConnection,
    facts: DemoPaperFacts,
    product: AiProduct,
    settings: Mapping[AiProduct, AiBlockSettings],
) -> AiBlock:
    block = find_ai_block(viewer, connection, facts.paper_id, product, settings[product])
    if block is None:
        # 同一個 REPEATABLE READ 交易裡不會發生：上一句才讀到這篇。
        raise DemoExportError(DemoExportFailure.ERROR, "論文在匯出途中變成看不到")
    return block


def _home(setup: DemoExportSetup, ref: SnapshotRef, export_id: str) -> DemoHome:
    """`home.json`：設定檔裡全部的期刊，照旋臂順序；發現卡還沒做，是空的。"""
    return DemoHome(
        snapshot=ref,
        export_id=export_id,
        journals=tuple(
            DemoHomeJournal(
                key=journal.key,
                short_name=journal.display_short_name,
                name=journal.name,
                arm_order=position,
            )
            for position, journal in enumerate(setup.journals.arm_journals())
        ),
        discovery=None,
    )


def _galaxy(
    ref: SnapshotRef, export_id: str, papers: list[DemoPaperBiblio], home: DemoHome
) -> DemoGalaxy:
    """`galaxy.json`：和索引同一份清單、同一個順序；期刊存 `home.json` 清單裡的位置。"""
    position = {journal.key: journal.arm_order for journal in home.journals}
    journals = [paper.biblio.journal for paper in papers]
    return DemoGalaxy(
        snapshot=ref,
        export_id=export_id,
        year=tuple(paper.biblio.publication_year for paper in papers),
        has_abstract=tuple(paper.has_abstract for paper in papers),
        cited_by_count=tuple(paper.biblio.cited_by_count for paper in papers),
        journal=tuple(None if key is None else position[key] for key in journals),
    )


def _data_files(
    setup: DemoExportSetup,
    ref: SnapshotRef,
    export_id: str,
    papers: list[DemoPaper],
    home: DemoHome,
) -> dict[str, bytes]:
    files: dict[str, bytes] = {}
    biblios = [paper.biblio for paper in papers]
    provenances, columns = index_columns(biblios)
    files[data_file_path(export_id, TAXONOMY_FILE)] = dump_demo_file(
        DemoTaxonomy(
            snapshot=ref,
            export_id=export_id,
            names=build_display_names(setup.journals, setup.taxonomy),
        )
    )
    files[data_file_path(export_id, PAPERS_INDEX_FILE)] = dump_demo_file(
        DemoPapersIndex(snapshot=ref, export_id=export_id, provenances=provenances, **columns)
    )
    files[data_file_path(export_id, TITLES_FILE)] = dump_demo_file(
        DemoTitles(
            snapshot=ref,
            export_id=export_id,
            id=tuple(item.biblio.id for item in biblios),
            titles=tuple(item.biblio.title for item in biblios),
        )
    )
    files[data_file_path(export_id, HOME_FILE)] = dump_demo_file(home)
    files[data_file_path(export_id, GALAXY_FILE)] = dump_demo_file(
        _galaxy(ref, export_id, biblios, home)
    )
    for shard, start in enumerate(range(0, len(papers), SHARD_SIZE)):
        name = f"{PAPERS_DIR}/{shard_file_name(shard)}"
        files[data_file_path(export_id, name)] = dump_demo_file(
            DemoPaperShard(
                snapshot=ref,
                export_id=export_id,
                shard=shard,
                papers=tuple(papers[start : start + SHARD_SIZE]),
            )
        )
    return files


def _summary(papers: list[DemoPaper]) -> DemoSummary:
    years = [
        paper.biblio.biblio.publication_year
        for paper in papers
        if paper.biblio.biblio.publication_year is not None
    ]
    return DemoSummary(
        paper_count=len(papers),
        with_abstract_count=sum(1 for paper in papers if paper.biblio.has_abstract),
        new_this_week_count=sum(1 for paper in papers if paper.biblio.is_new_this_week),
        full_content_count=sum(1 for paper in papers if paper.biblio.has_full_content),
        first_year=min(years) if years else None,
        last_year=max(years) if years else None,
    )


# --- 輸出位置、檔案鎖、補記成功、寫檔（自我檢查通過之後）---------------------------------------

# 發佈用的檔案鎖：鎖 `preview/` 這個資料夾本身（`fcntl.flock` 鎖打開的目錄 fd，不另外建
# 鎖檔）。寫匯出目錄到換 manifest（開關開著時到傳完公開站）這一段，同一台主機、同一個資料夾的 CLI
# 與 worker 都拿這一把。資料庫的發佈鎖在連線斷掉時會被放掉，這把只有放鎖或行程結束才放。範例產生器
# 鎖的是 `web/e2e/fixtures/`，是另一把。
# 等超過這個秒數就放棄（`output_busy`）：拿著的一方只拿幾秒，傳公開站時大約幾十秒，等這麼久代表它
# 卡住了；等的期間拿著資料庫交易與發佈鎖，不要無限等。資料庫的發佈鎖也用同一個時限。
DEMO_OUTPUT_LOCK_TIMEOUT_SECONDS: Final = 300.0
_DEMO_OUTPUT_LOCK_POLL_SECONDS: Final = 0.05

_DIR_FLAGS: Final = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC


_TAKEN_OVER_DIR: Final = {
    "none": "這次還沒寫匯出目錄",
    "removed": "這次寫好的匯出目錄已刪掉",
    "kept": "這次寫好的匯出目錄沒有刪掉（見前一筆警告）",
    "moved": "這次寫過匯出目錄，但目錄已經不在原位（被搬走或刪掉），沒有刪",
}


@dataclass
class _Progress:
    """這一次匯出做到哪。`run_demo_export` 建，失敗處理看它（中斷也一樣看得到）：

    - `switched`：manifest 已經換成這一次（已發佈）。`_swap_manifest` 換名成功時設；換名之後、設好
      之前就停下時，由 `_publish` 的清理重讀 manifest 補設；讀不出 manifest（不知道換了沒有）時也
      補設，當成已發佈（ADR-0061）。
    - `replacing`：已經開始換 manifest 的名（`_swap_manifest` 換名前設）；清理只在這之後才需要重讀
      manifest 看換了沒有，確認沒換才清掉。還沒清掉就記失敗時（清理途中又被中斷）當成已發佈。
    - `synced`：開關開著時，公開站也已經是這一次。只在 `switched` 之後設。
    - `written`：這次寫的匯出目錄的 (`st_dev`, `st_ino`)（取自改名前的暫存目錄，改名不變）。改名前
      就設、改名確定失敗才清掉；清理只刪身分相同的目錄。
    - `renamed`：暫存目錄已經改名成 `preview/<匯出編號>/`（`_rename_dir` 回來後設）。清理時找不到
      這個目錄，有設＝寫過、但已經不在原位（被搬走或刪掉）；沒設＝改名沒成功（改名成功到設好之間
      的那一下停下、目錄又剛好不在時，也會被當成沒成功，只差日誌）。
    - `dir`：被接手時日誌怎麼寫匯出目錄（`none` 沒寫過、`removed` 刪掉了、`kept` 沒刪掉、`moved`
      寫過但已經不在原位）。
    """

    switched: bool = False
    replacing: bool = False
    synced: bool = False
    written: tuple[int, int] | None = None
    renamed: bool = False
    dir: Literal["none", "removed", "kept", "moved"] = "none"


@dataclass(frozen=True)
class _Output:
    """打開的輸出位置：輸出資料夾與 `preview/` 的目錄 fd。輸出資料夾本身用一般路徑打開（它和上層
    可以是符號連結）；`preview/` 起往下的讀寫一律相對於目錄 fd、不跟符號連結，途中有人把 `preview`
    換成符號連結也寫不到別處。`preview_path` 只用來回報位置。"""

    root_fd: int
    preview_fd: int
    preview_path: Path


def _unsafe(message: str) -> DemoExportError:
    return DemoExportError(DemoExportFailure.OUTPUT_UNSAFE, message)


def _open_dir(name: str, directory_fd: int) -> int:
    """相對於 `directory_fd` 打開一個子目錄（不跟符號連結）。"""
    return os.open(name, _DIR_FLAGS, dir_fd=directory_fd)


@contextmanager
def _open_output(output_root: Path) -> Iterator[_Output]:
    """打開 `output_root` 與它底下的 `preview/`（沒有就建）。`preview` 是符號連結或不是資料夾時
    拒絕：`RADAR_DEMO_PUBLISH` 關著時不能沿著連結寫到別的地方（例如正式的 `data/`）。

    Raises:
        DemoExportError: `preview` 不安全（`output_unsafe`）。
    """
    output_root.mkdir(parents=True, exist_ok=True)
    root_fd = os.open(output_root, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
    try:
        with contextlib.suppress(FileExistsError):
            os.mkdir(PREVIEW_DIR, 0o755, dir_fd=root_fd)
        try:
            preview_fd = _open_dir(PREVIEW_DIR, root_fd)
        except OSError as exc:
            if exc.errno in (errno.ELOOP, errno.ENOTDIR):
                raise _unsafe("preview 是符號連結或不是資料夾，不寫") from None
            raise
        try:
            yield _Output(root_fd, preview_fd, output_root / PREVIEW_DIR)
        finally:
            os.close(preview_fd)
    finally:
        os.close(root_fd)


def _try_lock(directory_fd: int) -> bool:
    """試著拿 `directory_fd` 這個資料夾的排他檔案鎖（不等）；拿到回 True，別人拿著回 False。"""
    try:
        fcntl.flock(directory_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        return False
    return True


@contextmanager
def _locked(directory_fd: int, *, wait: bool = True) -> Iterator[None]:
    """拿 `directory_fd` 這個資料夾本身的發佈檔案鎖（排他；別人拿著就每 0.05 秒再試，最多等
    `DEMO_OUTPUT_LOCK_TIMEOUT_SECONDS`；`wait` 是 False 時只試一次）；離開時放掉。不建任何檔。
    `flock` 以「打開的檔案」為單位，所以要另外打開一個 fd 來鎖（同一個行程的兩次匯出也會互斥）。

    Raises:
        DemoExportError: 等超過時限（`output_busy`）。
    """
    descriptor = os.open(".", _DIR_FLAGS, dir_fd=directory_fd)
    try:
        deadline = time.monotonic() + (DEMO_OUTPUT_LOCK_TIMEOUT_SECONDS if wait else 0)
        while not _try_lock(descriptor):
            if time.monotonic() >= deadline:
                raise DemoExportError(
                    DemoExportFailure.OUTPUT_BUSY,
                    f"等發佈的檔案鎖超過 {DEMO_OUTPUT_LOCK_TIMEOUT_SECONDS:.0f} 秒，沒有寫",
                )
            time.sleep(_DEMO_OUTPUT_LOCK_POLL_SECONDS)
        try:
            yield
        finally:
            fcntl.flock(descriptor, fcntl.LOCK_UN)
    finally:
        os.close(descriptor)


@contextmanager
def demo_output_lock(directory: Path) -> Iterator[None]:
    """拿 `directory` 這個資料夾本身的檔案鎖（機制和匯出鎖 `preview/` 一樣；鎖的資料夾不同就是不同的
    鎖）。範例產生器替換範例資料夾時鎖 `web/e2e/fixtures/`（`tests/demo_preview.py`）；測試鎖輸出的
    `preview/` 來模擬別的行程拿著。"""
    directory_fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
    try:
        with _locked(directory_fd):
            yield
    finally:
        os.close(directory_fd)


def _read_at(directory_fd: int, path: str) -> bytes | None:
    """相對於 `directory_fd` 讀一個檔（`a/b.json`），每一層都不跟符號連結；不存在回 None。

    Raises:
        OSError: 某一層是符號連結（`ELOOP`）、不是一般檔案（`EINVAL`）或其他讀檔錯誤。
    """
    *parents, name = path.split("/")
    opened: list[int] = []
    try:
        current = directory_fd
        for part in parents:
            current = _open_dir(part, current)
            opened.append(current)
        descriptor = os.open(
            name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC, dir_fd=current
        )
    except FileNotFoundError:
        return None
    finally:
        for item in opened:
            os.close(item)
    with os.fdopen(descriptor, "rb") as handle:
        if not stat.S_ISREG(os.fstat(handle.fileno()).st_mode):
            raise OSError(errno.EINVAL, "不是一般檔案")
        return handle.read()


def _read_manifest(out: _Output) -> DemoManifest | None:
    """現在的 `preview/manifest.json`；沒有時回 None。

    Raises:
        DemoExportError: manifest 是符號連結或不是一般檔案（`output_unsafe`）；讀不懂（JSON 壞掉、
            新版與兩種舊格式的模型都不符合；`manifest_unreadable`）時拒絕，不當成沒有：不知道它指向
            的是不是比這次新的匯出，不能蓋。
    """
    try:
        content = _read_at(out.preview_fd, MANIFEST_FILE)
    except OSError as exc:
        if exc.errno in (errno.ELOOP, errno.EINVAL):
            raise _unsafe("manifest.json 是符號連結或不是一般檔案，不寫") from None
        raise
    if content is None:
        return None
    manifest = parse_demo_manifest(content)
    if manifest is not None:
        return manifest
    raise DemoExportError(
        DemoExportFailure.MANIFEST_UNREADABLE,
        "現在的 manifest.json 讀不懂（格式不合或是別的版本寫的），不知道新舊、不蓋；"
        "請人工確認後移走再匯出",
    )


def _files_intact(out: _Output, manifest: DemoManifest) -> bool:
    """manifest 列的每個檔都在、不是符號連結、雜湊與大小都對（列的檔齊不齊由 `DemoManifest`
    檢查）。"""
    for entry in manifest.files:
        try:
            content = _read_at(out.preview_fd, entry.path)
        except OSError:
            return False
        if content is None or not matches_entry(content, entry):
            return False
    return True


def _is_complete_here(out: _Output, manifest: DemoManifest | None, run: DemoExportRun) -> bool:
    """manifest 指向這一次，而且列的檔都完整（這一次已經發佈好了）。"""
    return (
        manifest is not None
        and manifest.export_id == run.export_id
        and _files_intact(out, manifest)
    )


def _published_here(out: _Output, run: DemoExportRun) -> bool:
    """失敗處理用：`preview/` 還在原位，而且 manifest 已經指向這一次、檔案都完整；讀的時候
    出錯算不是。"""
    try:
        _check_in_place(out)
        return _is_complete_here(out, _read_manifest(out), run)
    except Exception:
        return False


def _check_in_place(out: _Output) -> None:
    """打開的 `preview/` 目錄 fd 還是 `<輸出資料夾>/preview` 那個資料夾（`st_dev`／`st_ino` 一樣）：
    途中被搬走或換掉時，寫進去的東西讀者看不到，不能回報成功。

    Raises:
        DemoExportError: 不是同一個資料夾或已經不在（`output_unsafe`）。
    """
    opened = os.fstat(out.preview_fd)
    try:
        current = os.stat(out.preview_path, follow_symlinks=False)
    except FileNotFoundError:
        raise _unsafe("preview 在匯出途中被搬走了，不寫") from None
    if (current.st_dev, current.st_ino) != (opened.st_dev, opened.st_ino):
        raise _unsafe("preview 在匯出途中被搬走或換掉了，不寫")


def _hold_publish(connection: DbConnection, run: DemoExportRun, token: uuid.UUID) -> None:
    """拿資料庫的發佈鎖（CLI 與 worker 共用）、確認這一筆還是自己接手的。

    Raises:
        DemoExportError: 等太久（`output_busy`）。
        DemoExportTakenOverError: 已經被別的行程接手或已經結束。
    """
    _wait_for_publish_lock(connection)
    _check_owned(connection, run, token)


def _wait_for_publish_lock(connection: DbConnection) -> None:
    """一次一次試著拿資料庫的發佈鎖，最多等 `DEMO_OUTPUT_LOCK_TIMEOUT_SECONDS`。傳公開站、或指回舊版
    時重新檢查的那一方會拿著幾十秒，比連線的 `statement_timeout`（預設 3 秒）久：用會等的那一種會被
    取消、變成失敗。

    Raises:
        DemoExportError: 等超過時限（`output_busy`）。
    """
    deadline = time.monotonic() + DEMO_OUTPUT_LOCK_TIMEOUT_SECONDS
    while not Database.try_transaction_lock(connection, DEMO_PUBLISH_LOCK_KEY):
        if time.monotonic() >= deadline:
            raise DemoExportError(
                DemoExportFailure.OUTPUT_BUSY,
                f"等發佈的資料庫鎖超過 {DEMO_OUTPUT_LOCK_TIMEOUT_SECONDS:.0f} 秒，沒有寫",
            )
        time.sleep(_DEMO_OUTPUT_LOCK_POLL_SECONDS)


def _check_owned(connection: DbConnection, run: DemoExportRun, token: uuid.UUID) -> None:
    """這一筆還是自己接手的（同時鎖住那一列到交易結束）。拿到檔案鎖之後、每次寫檔前各確認一次：等
    檔案鎖的期間資料庫連線可能斷掉、被別的行程接手；連線斷了時這一句會丟錯，一樣什麼都不寫。

    Raises:
        DemoExportTakenOverError: 已經被別的行程接手或已經結束。
    """
    if not update_demo_export_if_owned(connection, run.id, token):
        raise DemoExportTakenOverError(run.export_id)


def _own_manifest(out: _Output, run: DemoExportRun) -> bytes:
    """本機 `preview/manifest.json` 的原始位元組，確認還是指向這一次。

    Raises:
        DemoExportError: 不見了，或已經不是這一次的（`output_unsafe`：拿著檔案鎖時不該發生）。
    """
    content = _read_at(out.preview_fd, MANIFEST_FILE)
    manifest = None if content is None else parse_demo_manifest(content)
    if content is None or manifest is None or manifest.export_id != run.export_id:
        raise _unsafe("manifest.json 在匯出途中被換掉或移走了")
    return content


def _sync_site(
    connection: DbConnection,
    out: _Output,
    run: DemoExportRun,
    token: uuid.UUID,
    site: ObjectStore,
    content: bytes,
) -> None:
    """把本機的這一版傳到公開站。要拿著兩把發佈鎖、在記成功的同一個資料庫交易裡（沒有開著讀資料的
    唯讀交易）；每一個檔之前確認還是自己接手的，資料庫斷線（鎖也掉了）時那一句會丟錯，就不再寫。"""
    sync_demo_site(
        site,
        content,
        read_local=lambda path: _read_at(out.preview_fd, path),
        still_mine=lambda: _check_owned(connection, run, token),
    )


def _recheck_local(
    actor: SystemViewer,
    connection: DbConnection,
    setup: DemoExportSetup,
    out: _Output,
    manifest: DemoManifest,
    content: bytes,
) -> None:
    """接手繼續傳公開站之前，用現在的設定重新檢查本機的這一版：停下到接手隔了幾個小時，排除清單可能
    已經改了（和 `--point-to` 同一個檢查）。舊格式的不在這裡檢查，傳的那一步會擋。

    Raises:
        DemoSiteRejectedError: 沒過（`self_check_failed`；公開站一個字都還沒動）。
    """
    if not is_current_format(manifest):
        return
    files = {MANIFEST_FILE: content}
    for entry in manifest.files:
        local = _read_at(out.preview_fd, entry.path)
        if local is not None:  # 不見的由檢查回報
            files[entry.path] = local
    problems = recheck_demo_version(
        actor,
        connection,
        files,
        exclusions=setup.exclusions,
        forbidden=_forbidden_texts(actor, connection, setup),
        journal_keys=[journal.key for journal in setup.journals.journals],
    )
    if problems:
        raise DemoSiteRejectedError(
            DemoExportFailure.SELF_CHECK_FAILED,
            f"{manifest.export_id} 用現在的規則重新檢查沒過（{len(problems)} 項），沒有再傳。"
            "請重新匯出一次",
            problems,
        )


def _record_recovered(
    actor: SystemViewer,
    connection: DbConnection,
    setup: DemoExportSetup,
    out: _Output,
    run: DemoExportRun,
    token: uuid.UUID,
    manifest: DemoManifest,
    site: ObjectStore | None,
) -> DemoExportResult:
    """manifest 已經指向這一次、檔案都完整：先再 fsync 一次 `preview/`（上一次可能換好 manifest、
    還沒 fsync 就中斷），開關開著時再重新檢查一次、把公開站傳完，才補記成功。`preview/` 不在原位時
    不補記。"""
    _check_in_place(out)
    _fsync_dir(out.preview_fd)
    content = _own_manifest(out, run)
    if site is not None:
        _recheck_local(actor, connection, setup, out, manifest, content)
        _sync_site(connection, out, run, token, site, content)
    update_demo_export_finished(connection, run.id, run_token=token, failure=None, manifest=content)
    return DemoExportResult(
        export_id=run.export_id,
        paper_count=manifest.summary.paper_count,
        full_content_count=manifest.summary.full_content_count,
        manifest_path=out.preview_path / MANIFEST_FILE,
    )


def _recover(
    actor: SystemViewer,
    database: Database,
    setup: DemoExportSetup,
    out: _Output,
    run: DemoExportRun,
    token: uuid.UUID,
    site: ObjectStore | None,
) -> DemoExportResult | None:
    """manifest 已經指向這一次、檔案都完整（上一次換好 manifest、卻沒記上成功就中斷）：補記成功、回
    這一次的結果；不是就回 None（照常匯出）。拿著兩把發佈鎖看，免得和正在寫的行程互相看到一半。
    開關開著時先重新檢查、把公開站傳完才補記。

    manifest 已經指向比這一次新的匯出時直接丟 `superseded`、不讀資料：這一次之前就算換好過
    manifest（已發佈、沒記上成功），讀者現在看到的也是新的一批；沒有這一次的 manifest，檔案也
    無從核對，所以不記成功（ADR-0061）。

    Raises:
        DemoExportTakenOverError: 這一筆已經被別的行程接手。
        DemoExportError: manifest 讀不懂或不安全（`manifest_unreadable`、`output_unsafe`）、已經指向
            比這次新的匯出（`superseded`）、等鎖太久（`output_busy`）、重新檢查沒過或傳不上公開站
            （`DemoSiteRejectedError`）。
        DemoSiteSyncPendingError: 公開站沒有傳完。
    """
    with database.transaction() as connection:
        _hold_publish(connection, run, token)
        with _locked(out.preview_fd):
            _check_owned(connection, run, token)
            current = _read_manifest(out)
            _check_not_superseded(current, run)
            if current is None or not _is_complete_here(out, current, run):
                return None
            return _record_recovered(actor, connection, setup, out, run, token, current, site)


def _check_not_superseded(current: DemoManifest | None, run: DemoExportRun) -> None:
    if current is not None and export_order(current.export_id) > export_order(run.export_id):
        raise DemoExportError(
            DemoExportFailure.SUPERSEDED,
            f"manifest 已經指向比 {run.export_id} 新的匯出，不蓋回舊的",
        )


def _publish(
    actor: SystemViewer,
    database: Database,
    setup: DemoExportSetup,
    out: _Output,
    run: DemoExportRun,
    token: uuid.UUID,
    files: dict[str, bytes],
    result: DemoExportResult,
    progress: _Progress,
    site: ObjectStore | None,
) -> DemoExportResult:
    """拿資料庫的發佈鎖、確認還是自己接手的，再拿檔案鎖：manifest 沒有指向比這次新的匯出才寫匯出
    目錄，換 manifest 前在檔案鎖裡再比一次；換好後 fsync `preview/`，同一個資料庫交易記成功。
    寫目錄前、換 manifest 前各再確認一次接手代號與 `preview/` 還在原位；寫目錄（含改名後的 fsync）
    到換 manifest 之間停下（被接手、檢查失敗、中斷）時由 `_clean_up_before_switch` 收拾：manifest
    已經指向這一次就算已發佈、不刪；換 manifest 的名那一下停下又讀不出 manifest（不知道換了沒有）也
    當成已發佈、不刪；確定沒換才刪這次寫的目錄（比對身分，不是這次寫的不刪）。manifest 換名一成功
    就記 `progress.switched`（已發佈）：之後的位置檢查、fsync、記成功、commit 失敗都算已發佈待補記。
    開關開著時，fsync 之後把這一版傳到公開站，傳完才記成功；傳完之前的失敗都是「公開站沒傳完」。

    Raises:
        DemoExportTakenOverError: 這一筆已經被別的行程接手（manifest 不換；這次寫好的匯出目錄刪掉，
            同名目錄已經不是這次寫的就不刪）。
        DemoExportError: manifest 已經指向比這次新的匯出（`superseded`）、讀不懂
            （`manifest_unreadable`）、目錄已經存在、輸出位置不安全或途中被搬走（`output_unsafe`）、
            等檔案鎖太久（`output_busy`）。
        DemoExportPublishedUnrecordedError: manifest 已經換成這一次（或換名那一下停下、讀不出
            manifest，當成已換），之後的位置檢查、fsync、記成功或 commit 失敗（那一筆留在
            `running`，之後接手時補記）。
        DemoSiteRejectedError、DemoSiteSyncPendingError: 傳不上公開站、沒有傳完（見
            `run_demo_export`）。
    """
    try:
        with database.transaction() as connection:
            _hold_publish(connection, run, token)
            with _locked(out.preview_fd):
                current = _read_manifest(out)
                if current is not None and _is_complete_here(out, current, run):
                    # 別的行程（被接手前的同一筆）已經發佈好這一次：補記成功，不重寫。
                    return _record_recovered(
                        actor, connection, setup, out, run, token, current, site
                    )
                _check_not_superseded(current, run)
                _check_owned(connection, run, token)
                _check_in_place(out)
                try:
                    _write_export_dir(out, run.export_id, files, progress)
                    _check_not_superseded(_read_manifest(out), run)
                    _check_owned(connection, run, token)
                    _check_in_place(out)
                    _swap_manifest(out, files[MANIFEST_FILE], progress)
                except BaseException:
                    _clean_up_before_switch(out, run, progress)
                    raise
                # manifest 一換好就算已發佈（ADR-0061）：之後的位置檢查、fsync、記成功、
                # commit 失敗都不能記成沒發佈過，留在 running 等補記。換完才發現 preview/
                # 被搬走時日誌另外寫。
                _check_in_place_after_switch(out, run)
                _fsync_dir(out.preview_fd)
                if site is not None:
                    _sync_site(connection, out, run, token, site, _own_manifest(out, run))
                    progress.synced = True
            update_demo_export_finished(
                connection, run.id, run_token=token, failure=None, manifest=files[MANIFEST_FILE]
            )
    except DemoSiteRejectedError, DemoSiteSyncPendingError:
        raise
    except Exception as exc:
        error_type = type(exc).__name__
        if progress.switched and site is not None and not progress.synced:
            raise DemoSiteSyncPendingError(run.export_id, error_type) from None
        if progress.switched:
            raise DemoExportPublishedUnrecordedError(run.export_id, error_type) from None
        raise
    return replace(result, manifest_path=out.preview_path / MANIFEST_FILE)


def _write_file(directory_fd: int, name: str, content: bytes) -> None:
    """在 `directory_fd` 底下寫一個新檔（已經存在、或是符號連結就失敗）並 fsync，確定內容先落到磁碟
    才換名。"""
    descriptor = os.open(
        name,
        os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC,
        0o644,
        dir_fd=directory_fd,
    )
    try:
        view = memoryview(content)
        while view:
            written = os.write(descriptor, view)
            view = view[written:]
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def _fsync_dir(directory_fd: int) -> None:
    """fsync 一個打開的目錄（讓裡面的新增、換名落到磁碟）。"""
    os.fsync(directory_fd)


def _rename_dir(directory_fd: int, source: str, target: str) -> None:
    """`directory_fd` 底下的暫存目錄改名成匯出目錄。同一個檔案系統裡改名是原子的；目標已經存在、
    而且不是空目錄時失敗（目標是空目錄時 POSIX 會直接取代它，所以呼叫前先確認目標不存在）。"""
    os.rename(source, target, src_dir_fd=directory_fd, dst_dir_fd=directory_fd)


def _replace_file(directory_fd: int, source: str, target: str) -> None:
    """暫存的 manifest 換成正式的（原子的換名；目標是符號連結時換掉的是連結本身，不會跟過去）。"""
    os.replace(source, target, src_dir_fd=directory_fd, dst_dir_fd=directory_fd)


def _exists(directory_fd: int, name: str) -> bool:
    try:
        os.stat(name, dir_fd=directory_fd, follow_symlinks=False)
    except FileNotFoundError:
        return False
    return True


def _fill_staging(
    preview_fd: int, staging: str, export_id: str, data_files: Mapping[str, bytes]
) -> None:
    """把資料檔寫進暫存目錄（每個檔 fsync），再由深到淺 fsync 各層目錄。"""
    staging_fd = _open_dir(staging, preview_fd)
    opened: dict[str, int] = {"": staging_fd}
    try:
        for path, content in data_files.items():
            parent, _, name = path.removeprefix(f"{export_id}/").rpartition("/")
            if parent not in opened:
                os.mkdir(parent, 0o755, dir_fd=staging_fd)
                opened[parent] = _open_dir(parent, staging_fd)
            _write_file(opened[parent], name, content)
        for parent in sorted(opened, key=lambda item: item.count("/") + bool(item), reverse=True):
            _fsync_dir(opened[parent])
    finally:
        for descriptor in opened.values():
            os.close(descriptor)


def _write_export_dir(
    out: _Output, export_id: str, files: Mapping[str, bytes], progress: _Progress
) -> None:
    """資料檔寫進暫存目錄、改名成 `preview/<匯出編號>/`，再 fsync `preview/`（新目錄的名字先落到
    磁碟，才換 manifest：主機突然斷電時，不會有指向缺檔的新 manifest）。改名前把暫存目錄的身分記
    進 `progress.written`，改名確定失敗才清掉；改名回來後設 `progress.renamed`。改名之後的任何失敗
    或中斷（含 fsync）都由 `_publish` 的清理收拾（確定沒換 manifest 時依身分刪掉這個目錄，找不到就
    記成已經不在原位）。

    Raises:
        DemoExportError: 目錄已經存在（`output_exists`）、路徑不是認得的資料檔（`output_unsafe`）。
    """
    data_files = {path: content for path, content in files.items() if path != MANIFEST_FILE}
    for path in data_files:
        if not _DATA_FILE.fullmatch(path) or not path.startswith(f"{export_id}/"):
            raise _unsafe("資料檔的路徑不是認得的資料檔，不寫")
    if _exists(out.preview_fd, export_id):
        raise DemoExportError(
            DemoExportFailure.OUTPUT_EXISTS, f"{export_id} 的目錄已經存在，不覆寫"
        )
    staging = f".{export_id}.tmp-{uuid.uuid4().hex}"
    os.mkdir(staging, 0o755, dir_fd=out.preview_fd)
    try:
        _fill_staging(out.preview_fd, staging, export_id, data_files)
        made = os.stat(staging, dir_fd=out.preview_fd, follow_symlinks=False)
        progress.written = (made.st_dev, made.st_ino)
        try:
            _rename_dir(out.preview_fd, staging, export_id)
            progress.renamed = True
        except OSError as exc:
            progress.written = None
            if exc.errno in (errno.EEXIST, errno.ENOTEMPTY):
                raise DemoExportError(
                    DemoExportFailure.OUTPUT_EXISTS, f"{export_id} 的目錄已經存在，不覆寫"
                ) from None
            raise
    except BaseException:
        shutil.rmtree(staging, ignore_errors=True, dir_fd=out.preview_fd)
        raise
    _fsync_dir(out.preview_fd)


def _manifest_points_here(out: _Output, run: DemoExportRun) -> bool | None:
    """現在的 manifest 是不是指向這一次（只看匯出編號）；讀的時候出錯回 None（不知道）。"""
    try:
        current = _read_manifest(out)
    except Exception:
        return None
    return current is not None and current.export_id == run.export_id


def _clean_up_before_switch(out: _Output, run: DemoExportRun, progress: _Progress) -> None:
    """`_publish` 寫目錄到換 manifest 這一段停下時的清理（還拿著檔案鎖）。已經開始換 manifest 的名
    （`replacing`）時先重讀 manifest：換名已經成功、只是還沒設 `switched` 就停下（例如換名那一下收到
    Ctrl-C）時，manifest 已經指向這一次，補設 `switched`、不刪目錄（已發佈、待補記，ADR-0061）；讀不
    出 manifest 時不知道讀者看不看得到，一樣補設 `switched`、目錄留著，當成已發佈、留在 `running` 讓
    補排處理（Kevin 2026-11-26 決定）；`replacing` 設好到換名的系統呼叫之間那一下停下也算在這裡
    （分不出來）。確定 manifest 沒有指向這一次時（還沒開始換名，或重讀確認沒換）先清掉 `replacing`，
    再依身分刪這次寫的目錄（`_discard_export_dir`）；這裡途中又被中斷、`replacing` 還在時，記失敗
    那一步當成已發佈。"""
    if progress.switched:
        return
    points_here = _manifest_points_here(out, run) if progress.replacing else False
    if points_here:
        progress.switched = True
        log.error(
            "換 manifest 的那一下停下：manifest 已經指向這一次，匯出目錄留著，算已發佈待補記",
            export_id=run.export_id,
        )
        return
    if points_here is None:
        progress.switched = True
        log.error(
            "換 manifest 的那一下停下，讀不出現在的 manifest、不知道換了沒有：當成已發佈待補記，"
            "這次寫好的匯出目錄留著",
            export_id=run.export_id,
        )
        return
    progress.replacing = False
    if progress.written is None:
        return
    progress.dir = _discard_export_dir(
        out, run.export_id, progress.written, renamed=progress.renamed
    )


def _discard_export_dir(
    out: _Output, export_id: str, written: tuple[int, int], *, renamed: bool
) -> Literal["none", "removed", "kept", "moved"]:
    """刪掉這次寫的 `preview/<匯出編號>/`：先相對於 `preview/` 的目錄 fd 打開它（不跟符號連結）、用
    `st_dev`／`st_ino` 比對是不是這次寫的那一個，不是（被搬走後換成別的目錄）就不刪；是的話相對於
    它的目錄 fd 刪掉裡面的東西，最後再刪掉這個空目錄。manifest 沒有指向它，沒有讀者讀得到。回
    `removed`（刪掉了）、`none`（沒有這個目錄：改名沒成功就停下）、`moved`（改名成功過，但這個名字
    底下已經沒有目錄：寫過、但已經不在原位，被搬走或刪掉，記警告）或 `kept`（不是這次寫的、刪不掉，
    記警告）；原本的例外由呼叫端照樣往上丟。"""
    try:
        export_fd = _open_dir(export_id, out.preview_fd)
    except FileNotFoundError:
        if renamed:
            log.warning(
                "換 manifest 之前停下，這次寫過匯出目錄，但目錄已經不在原位（被搬走或刪掉），"
                "沒有刪",
                export_id=export_id,
            )
            return "moved"
        log.info("換 manifest 之前停下，沒有留下這次的匯出目錄", export_id=export_id)
        return "none"
    except Exception as exc:
        log.warning(
            "換 manifest 之前停下，這次寫好的匯出目錄打不開，沒有刪掉；"
            "同一個匯出編號重做會碰到 output_exists",
            export_id=export_id,
            error_type=type(exc).__name__,
        )
        return "kept"
    try:
        opened = os.fstat(export_fd)
        if (opened.st_dev, opened.st_ino) != written:
            log.warning(
                "換 manifest 之前停下，但 preview/ 底下同名的目錄已經不是這次寫的，沒有刪",
                export_id=export_id,
            )
            return "kept"
        for name in os.listdir(export_fd):
            if stat.S_ISDIR(os.stat(name, dir_fd=export_fd, follow_symlinks=False).st_mode):
                shutil.rmtree(name, dir_fd=export_fd)
            else:
                os.unlink(name, dir_fd=export_fd)
        # 名字指向的若已不是這個目錄，rmdir 不會刪掉非空的別的目錄；空的被換進來的目錄才會被刪。
        os.rmdir(export_id, dir_fd=out.preview_fd)
    except Exception as exc:
        log.warning(
            "換 manifest 之前停下，這次寫好的匯出目錄沒有刪掉；"
            "同一個匯出編號重做會碰到 output_exists",
            export_id=export_id,
            error_type=type(exc).__name__,
        )
        return "kept"
    finally:
        os.close(export_fd)
    log.info("換 manifest 之前停下，已刪掉這次寫好的匯出目錄", export_id=export_id)
    return "removed"


def _check_in_place_after_switch(out: _Output, run: DemoExportRun) -> None:
    """換好 manifest 之後確認 `preview/` 還在原位。不在原位時丟錯（那一筆留在 `running`、算已發佈待
    補記，不記成功也不記失敗），日誌寫明新的 manifest 寫進了被搬走的那個資料夾。

    Raises:
        DemoExportError: `preview/` 被搬走或換掉（`output_unsafe`）。
    """
    try:
        _check_in_place(out)
    except DemoExportError:
        log.error(
            "換 manifest 的途中 preview/ 被搬走或換掉：新的 manifest 寫進了被搬走的那個資料夾",
            export_id=run.export_id,
        )
        raise


def _swap_manifest(out: _Output, content: bytes, progress: _Progress) -> None:
    """manifest 先寫成暫存檔（fsync），再原子地換成 `preview/manifest.json`；換名一成功就記
    `progress.switched`（已發佈）。換名前設 `progress.replacing`（從這裡起 manifest 可能已經換了）。
    失敗時刪掉暫存檔。"""
    pending = f".{MANIFEST_FILE}.tmp-{uuid.uuid4().hex}"
    try:
        _write_file(out.preview_fd, pending, content)
        progress.replacing = True
        _replace_file(out.preview_fd, pending, MANIFEST_FILE)
        progress.switched = True
    except BaseException:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(pending, dir_fd=out.preview_fd)
        raise


# --- 保留最近幾次（記成功之後）-----------------------------------------------------------------


def _clean_up_old_exports(
    actor: SystemViewer,
    database: Database,
    out: _Output,
    site: ObjectStore | None,
    *,
    keep: int,
) -> None:
    """清掉舊的版次，本機與公開站各自留最近 `keep` 次成功的，加上兩邊的 manifest 正指著的，和還沒
    做完的那幾次。只在這一次已經記成功之後做：任何錯誤都只記日誌，下次成功時再清；一邊清不掉，另一邊
    照清。

    留著還沒做完的：換公開站的 manifest 時逾時的那一次，寫入可能晚一點才生效，這樣公開站就算被它
    換回去，指到的也是檔案齊全的一版。

    兩把發佈鎖都只試一次：拿不到代表有人正在寫，這次就不清。同步中的那一方握著同樣兩把鎖，所以不會
    清到正在傳的檔；傳到一半停下、等接手的那一版，本機的 manifest 還指著它，也不會被清。公開站的
    manifest 讀不到、讀不懂或不見了，就不知道訪客現在讀哪一版：兩邊都不清。"""
    try:
        with database.transaction() as connection:
            if not Database.try_transaction_lock(connection, DEMO_PUBLISH_LOCK_KEY):
                log.info("別的行程正在發佈示範站，這次不清舊的版次")
                return
            with _locked(out.preview_fd, wait=False):
                _check_in_place(out)
                pointed = [_read_manifest(out)]
                if site is not None:
                    pointed.append(read_site_manifest(site).manifest)
                protected = {manifest.export_id for manifest in pointed if manifest is not None}
                if None in pointed:
                    log.warning("讀不出現在的 manifest 指向哪一版，這次不清舊的版次")
                    return
                protected.update(list_demo_exports_in_progress(actor, connection))
                succeeded = list_succeeded_demo_export_ids(actor, connection)
                local = _clean_up_side(
                    "本機",
                    lambda: clean_up_local(out.preview_fd, succeeded, protected, keep=keep),
                )
                remote: list[str] = []
                if site is not None:
                    remote = _clean_up_side(
                        "公開站", lambda: clean_up_site(site, succeeded, protected, keep=keep)
                    )
    except Exception as exc:
        log.error("示範站舊的版次沒有清完，下次再清", error_type=type(exc).__name__)
        return
    if local or remote:
        log.info("清掉示範站舊的版次", local=local, site=remote)


def _clean_up_side(side: str, clean_up: Callable[[], list[str]]) -> list[str]:
    """清一邊，回清了哪幾個；清不完只記日誌、回空的，不擋另一邊。"""
    try:
        return clean_up()
    except Exception as exc:
        log.error("示範站舊的版次沒有清完，下次再清", side=side, error_type=type(exc).__name__)
        return []
