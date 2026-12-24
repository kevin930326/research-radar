"""`radar export-demo --point-to <匯出編號>`：把示範站指回之前成功的一版，不重新匯出。

只換兩邊的 `manifest.json`（本機的 `preview/` 與公開站的 `data/`），資料檔一個字都不寫；換上去的是
匯出當時存進資料庫的那一份。`RADAR_DEMO_PUBLISH` 關著時只看、只換本機的。

換之前全部先驗：那一次是成功的、存了 manifest、是現在的格式；每一個檔都還在，大小與雜湊都對；用
**現在的**設定重跑自我檢查。舊版是照當時的規則通過的：排除清單之後加了出版社的話，指回去等於把已經
下架的內容重新公開，所以要擋。沒重跑的（撤稿、授權之後才改、全文比對）見 ADR-0086。

順序是先換本機、再換公開站：反過來的話，停在中間時本機還指著原來那一版，等著接手的那一筆匯出會以為
自己還在線上、又把公開站換回去。兩步都可以重跑同一個指令補完。
"""

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path

import structlog
from pydantic import ValidationError

from radar.domain.demo_export import (
    MANIFEST_FILE,
    PAPERS_DIR,
    DemoExportStatus,
    DemoManifest,
    DemoPaper,
    DemoPaperShard,
    ForbiddenText,
    check_demo_files,
    check_demo_titles,
    excluded_publisher_paper_ids,
    export_order,
    is_current_format,
    parse_demo_manifest,
)
from radar.domain.demo_site import DemoSiteStoreError
from radar.domain.viewer import PublicViewer, SystemViewer
from radar.ports import ObjectStore
from radar.repo.db import Database, DbConnection
from radar.repo.demo_exports import count_demo_exports_in_progress, find_demo_export_manifest
from radar.repo.papers import list_demo_publisher_facts
from radar.services.demo_export import (
    DemoExportSetup,
    _check_in_place,
    _files_intact,
    _fsync_dir,
    _locked,
    _member_email_checks,
    _open_output,
    _Output,
    _Progress,
    _read_at,
    _read_manifest,
    _swap_manifest,
    _wait_for_publish_lock,
)
from radar.services.demo_publish import (
    SiteManifest,
    matches_entry,
    read_site_file,
    read_site_manifest,
    switch_site_manifest,
)

log = structlog.get_logger(__name__)


class DemoPointToRefusedError(Exception):
    """不能指回那一版，兩邊都沒有動。`problems` 是逐條的原因（只有檔名、論文 ID、問題種類）。"""

    def __init__(self, message: str, problems: list[str] | None = None) -> None:
        self.problems = problems or []
        super().__init__(message)


class DemoPointToPendingError(Exception):
    """本機已經指到那一版，公開站沒有確認換好（不知道換了沒有）。重跑同一個指令會補完。"""

    def __init__(self, export_id: str, error_type: str) -> None:
        self.export_id = export_id
        self.error_type = error_type
        super().__init__(f"公開站還沒確認換成 {export_id}（{error_type}）")


@dataclass(frozen=True)
class PointToResult:
    """指回的結果。`changed`：有沒有換任何一邊（都已經是這一版時是 False）。`local_complete`：本機
    有沒有那一版完整的檔（沒有時本機的預覽看不到內容）。`in_progress`：還有幾筆匯出沒做完，做完可能
    又換掉這一版。"""

    export_id: str
    changed: bool
    local_complete: bool
    in_progress: int


def point_demo_export(
    actor: SystemViewer,
    database: Database,
    setup: DemoExportSetup,
    export_id: str,
    output_root: Path,
    *,
    site: ObjectStore | None = None,
    notify: Callable[[str], None] = lambda _message: None,
) -> PointToResult:
    """把示範站指回 `export_id`（見模組說明）。和匯出用同樣兩把發佈鎖，全程握著。`site` 的規則同
    `run_demo_export`；`notify` 收動手之前要先告訴人的話。

    Raises:
        ValueError: `setup.publish` 卻沒有給 `site`。
        DemoPointToRefusedError: 不能指回那一版（兩邊都沒動）。
        DemoExportError: 輸出位置不安全、本機的 manifest 讀不懂、等鎖太久（兩邊都沒動）。
        DemoPointToPendingError: 本機換好了，公開站沒有確認換好。
    """
    if not setup.publish:
        site = None
    elif site is None:
        raise ValueError("RADAR_DEMO_PUBLISH 開著，但沒有示範站的儲存空間")
    try:
        export_order(export_id)
    except ValueError:
        raise DemoPointToRefusedError("匯出編號的格式不對（要像 12-3）") from None
    with database.transaction() as connection:
        _wait_for_publish_lock(connection)
        with _open_output(output_root) as out, _locked(out.preview_fd):
            content, manifest = _stored_manifest(actor, connection, export_id)
            local = _read_manifest(out)
            online = None if site is None else _read_online(site)
            local_done = _read_at(out.preview_fd, MANIFEST_FILE) == content
            online_done = online is None or online.content == content
            local_complete = _files_intact(out, manifest)
            in_progress = count_demo_exports_in_progress(actor, connection)
            if local_done and online_done:
                return PointToResult(export_id, False, local_complete, in_progress)
            files = _read_files(out, site, manifest)
            _recheck(actor, connection, setup, {**files, MANIFEST_FILE: content})
            if online is not None and online.unreadable:
                notify(f"公開站現在的 {MANIFEST_FILE} 讀不懂，會換成 {export_id}")
            # 讀檔要一段時間，資料庫連線可能已經斷了（鎖也掉了）：再拿一次，斷了會丟錯。
            _wait_for_publish_lock(connection)
            if not local_done:
                _check_in_place(out)
                _swap_manifest(out, content, _Progress())
                _fsync_dir(out.preview_fd)
            moved = {
                "from_local": _name(local),
                "from_site": None if online is None else _name(online.manifest, online),
                "to": export_id,
                "by": "manual_command",
            }
            if site is not None and not online_done:
                _switch_online(site, export_id, content, moved)
            log.info("手動把示範站指回之前的一版", **moved)
    return PointToResult(export_id, True, local_complete, in_progress)


def _name(manifest: DemoManifest | None, online: SiteManifest | None = None) -> str:
    if manifest is not None:
        return manifest.export_id
    return "讀不懂" if online is not None and online.unreadable else "沒有"


def _stored_manifest(
    actor: SystemViewer, connection: DbConnection, export_id: str
) -> tuple[bytes, DemoManifest]:
    found = find_demo_export_manifest(actor, connection, export_id)
    if found is None or found[0] is not DemoExportStatus.SUCCEEDED:
        raise DemoPointToRefusedError(f"{export_id} 不是成功的匯出，只能指回成功的那幾次")
    content = found[1]
    if content is None:
        raise DemoPointToRefusedError(
            f"{export_id} 是有這個功能之前匯出的，沒有存下它的 {MANIFEST_FILE}，指不回去"
        )
    manifest = parse_demo_manifest(content)
    if manifest is None or manifest.export_id != export_id:
        raise DemoPointToRefusedError(f"{export_id} 存下的 {MANIFEST_FILE} 讀不懂")
    if not is_current_format(manifest):
        raise DemoPointToRefusedError(
            f"{export_id} 的格式比現在舊（沒有首頁的檔），現在的首頁讀不了"
        )
    return content, manifest


def _read_online(site: ObjectStore) -> SiteManifest:
    try:
        return read_site_manifest(site)
    except DemoSiteStoreError as exc:
        error_type = exc.error_type
    raise _unreachable(error_type)


def _unreachable(error_type: str) -> DemoPointToRefusedError:
    return DemoPointToRefusedError(f"讀不到示範站的儲存空間（{error_type}），請再試一次")


def _read_files(out: _Output, site: ObjectStore | None, manifest: DemoManifest) -> dict[str, bytes]:
    """那一版的每一個檔，大小與雜湊都對過。開關開著讀公開站，關著讀本機。"""
    files: dict[str, bytes] = {}
    bad: list[str] = []
    try:
        for entry in manifest.files:
            content = (
                _read_local(out, entry.path) if site is None else read_site_file(site, entry.path)
            )
            if content is None or not matches_entry(content, entry):
                bad.append(entry.path)
            else:
                files[entry.path] = content
    except DemoSiteStoreError as exc:
        error_type = exc.error_type
    else:
        if bad:
            raise DemoPointToRefusedError(
                f"{manifest.export_id} 有 {len(bad)} 個檔不在，或內容和匯出時不一樣"
                "（可能已經超過保留的次數）：",
                bad,
            )
        return files
    raise _unreachable(error_type)


def _read_local(out: _Output, path: str) -> bytes | None:
    try:
        return _read_at(out.preview_fd, path)
    except OSError:  # 符號連結、不是一般檔案、讀不到：都當成不在
        return None


def _recheck(
    actor: SystemViewer,
    connection: DbConnection,
    setup: DemoExportSetup,
    files: Mapping[str, bytes],
) -> None:
    """用現在的設定重跑自我檢查。排除清單看現在資料庫裡的出版社，再加上檔案自己寫的期刊 ISSN-L
    （之後從資料庫拿掉的論文只剩這個可以看）。哪幾篇「可以有完整內容」以檔案自己標的為準：授權之後
    變了的不在這裡擋。"""
    papers = _papers(files)
    excluded = excluded_publisher_paper_ids(
        list_demo_publisher_facts(PublicViewer(), connection), setup.exclusions
    ) | {
        paper.biblio.biblio.id
        for paper in papers
        if setup.exclusions.matches((), (), journal_issn_l=paper.biblio.biblio.journal_issn_l)
    }
    forbidden = [ForbiddenText("金絲雀字串", canary) for canary in setup.canaries]
    problems = check_demo_files(
        files,
        full_paper_ids={paper.biblio.biblio.id for paper in papers if paper.full is not None},
        forbidden=[*forbidden, *_member_email_checks(actor, connection)],
        eligible_paper_ids={
            paper.biblio.biblio.id for paper in papers if paper.biblio.demo_eligible
        },
        excluded_paper_ids=excluded,
        journal_keys=[journal.key for journal in setup.journals.journals],
    )
    problems += check_demo_titles(files)
    if problems:
        raise DemoPointToRefusedError("那一版用現在的規則檢查沒過：", problems)


def _papers(files: Mapping[str, bytes]) -> list[DemoPaper]:
    """分片檔裡的每一篇；讀不懂的分片略過（`check_demo_files` 會報）。"""
    papers: list[DemoPaper] = []
    for path, content in files.items():
        if f"/{PAPERS_DIR}/" not in path:
            continue
        try:
            papers.extend(DemoPaperShard.model_validate_json(content).papers)
        except ValidationError:
            continue
    return papers


def _switch_online(
    site: ObjectStore, export_id: str, content: bytes, moved: Mapping[str, str | None]
) -> None:
    try:
        switch_site_manifest(site, content)
        return
    except DemoSiteStoreError as exc:
        error_type = exc.error_type
    log.error("手動指回：本機換好了，公開站還沒確認換好", **moved, error_type=error_type)
    raise DemoPointToPendingError(export_id, error_type)
