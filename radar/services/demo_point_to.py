"""`radar export-demo --point-to <匯出編號>`：把示範站指回之前成功的一版，不重新匯出。

只換兩邊的 `manifest.json`（本機的 `preview/` 與公開站的 `data/`），資料檔一個字都不寫；換上去的是
匯出當時存進資料庫的那一份。`RADAR_DEMO_PUBLISH` 關著時只看、只換本機的。

換之前全部先驗：那一次是成功的、存了 manifest、是現在的格式；每一個檔都還在，大小與雜湊都對；用
**現在的**設定重跑自我檢查（`services/demo_recheck.py`，和接手繼續傳的那一次匯出共用）。兩邊都已經
是那一版時什麼都不換，也不重新檢查。

順序是先換本機、再換公開站：反過來的話，停在中間時本機還指著原來那一版，等著接手的那一筆匯出會以為
自己還在線上、又把公開站換回去。兩步都可以重跑同一個指令補完。
"""

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path

import structlog

from radar.domain.demo_export import (
    MANIFEST_FILE,
    DemoExportStatus,
    DemoManifest,
    export_order,
    is_current_format,
    parse_demo_manifest,
)
from radar.domain.demo_site import DemoSiteStoreError
from radar.domain.viewer import SystemViewer
from radar.ports import ObjectStore
from radar.repo.db import Database, DbConnection
from radar.repo.demo_exports import find_demo_export_manifest, list_demo_exports_in_progress
from radar.services.demo_export import (
    DemoExportSetup,
    _check_in_place,
    _files_intact,
    _forbidden_texts,
    _fsync_dir,
    _locked,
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
from radar.services.demo_recheck import recheck_demo_version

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
            in_progress = len(list_demo_exports_in_progress(actor, connection))
            if local_done and online_done:
                return PointToResult(export_id, False, local_complete, in_progress)
            files = _read_files(out, site, manifest)
            problems = recheck_demo_version(
                actor,
                connection,
                {**files, MANIFEST_FILE: content},
                exclusions=setup.exclusions,
                forbidden=_forbidden_texts(actor, connection, setup),
                journal_keys=[journal.key for journal in setup.journals.journals],
            )
            if problems:
                raise DemoPointToRefusedError("那一版用現在的規則檢查沒過：", problems)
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
