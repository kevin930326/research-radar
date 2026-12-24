"""把一版示範站資料傳到公開站讀的儲存空間，以及清掉舊的版次。

- **發佈＝把本機 `preview/manifest.json` 指著的那一版，原封不動傳上去**：先傳資料檔、每個都讀回來比
  雜湊，全部都對了才換 `data/manifest.json`。訪客先讀 manifest 才知道要讀哪一版的檔，所以任何一步
  停下，訪客看到的都是完整的一版：舊的，或新的。
- **可以重做**：公開站已經有同名而且內容相同的檔就跳過；內容不同就失敗，**不覆寫**。
- 失敗分兩種。再試也不會好的丟 `DemoSiteRejectedError`；會自己好的、或不知道有沒有寫進去的丟
  `DemoSiteSyncPendingError`，留給下一次接手重做。
- 公開站的物件只有這個模組讀寫（架構測試守）。檔案鎖、資料庫鎖、那一筆的狀態由
  `services/demo_export.py` 管；本機的檔案、「還是不是我在做」都用傳進來的函式問。
- 日誌與例外只有匯出編號、檔名、錯誤類別，沒有端點、bucket 名稱與內容。
"""

import os
import re
import shutil
import stat
from collections.abc import Callable, Collection, Sequence
from dataclasses import dataclass
from typing import Final

import structlog

from radar.domain.demo_export import (
    MANIFEST_FILE,
    DemoExportError,
    DemoExportFailure,
    DemoFileEntry,
    DemoManifest,
    export_order,
    is_current_format,
    parse_demo_manifest,
)
from radar.domain.demo_site import (
    DEMO_SITE_MANIFEST_KEY,
    DemoSiteStoreError,
    demo_site_export_id,
    demo_site_key,
    exports_to_remove,
)
from radar.domain.fingerprints import demo_file_sha256
from radar.domain.storage_keys import ObjectNotFoundError
from radar.ports import ObjectStore

log = structlog.get_logger(__name__)

# `services/demo_export._write_export_dir` 的暫存目錄：`.<匯出編號>.tmp-<32 個十六進位字>`。
_STAGING_DIR: Final = re.compile(r"\.([^.]+)\.tmp-[0-9a-f]{32}")


class DemoSiteUnavailableError(Exception):
    """開始之前讀不到公開站的儲存空間：什麼都還沒做。`error_type` 是錯誤類別或錯誤碼。"""

    def __init__(self, error_type: str) -> None:
        self.error_type = error_type
        super().__init__(f"讀不到示範站的儲存空間（{error_type}）")


class DemoSiteRejectedError(DemoExportError):
    """這一版傳不上公開站，再試也不會好（同名的檔內容不同、公開站已經是更新的一版……）。公開站維持
    原來那一版；那一筆記成失敗，要重新匯出或由人處理。`problems`：重新檢查沒過時逐條的原因（只有檔名、
    論文 ID、問題種類）。"""

    def __init__(
        self, failure: DemoExportFailure, message: str, problems: list[str] | None = None
    ) -> None:
        self.problems = problems
        super().__init__(failure, message)


class DemoSiteSyncPendingError(Exception):
    """本機已經換成這一版，但沒有傳完公開站（連不上、逾時、中途被接手……）：那一筆留在 `running`，
    之後接手時重做，已經傳好的會跳過。

    `unsure`：已經開始換公開站的 manifest，不知道換了沒有；False＝這一次沒有動到
    公開站的 manifest（接手時，上一次可能已經換好了、只差補記）。
    `done`、`total`：確認好幾個資料檔。`error_type` 是錯誤類別（不串原例外）。
    """

    def __init__(
        self,
        export_id: str,
        error_type: str,
        *,
        unsure: bool = False,
        done: int = 0,
        total: int = 0,
    ) -> None:
        self.export_id = export_id
        self.error_type = error_type
        self.unsure = unsure
        self.done = done
        self.total = total
        state = "不確定公開站換了沒有" if unsure else "公開站沒有更新"
        super().__init__(f"{export_id} 沒有傳完，{state}（{error_type}）")


@dataclass(frozen=True)
class SiteManifest:
    """公開站現在的 `manifest.json`。`content` 是 None＝沒有這個檔；`manifest` 是 None 而
    `content` 有值＝讀不懂。"""

    content: bytes | None
    manifest: DemoManifest | None

    @property
    def unreadable(self) -> bool:
        return self.content is not None and self.manifest is None


@dataclass(frozen=True)
class DemoSiteSync:
    """傳完一版：這次傳了幾個資料檔、幾個本來就在。"""

    uploaded: int
    skipped: int


def read_site_manifest(site: ObjectStore) -> SiteManifest:
    """讀公開站現在的 manifest。

    Raises:
        DemoSiteStoreError: 讀不到（「沒有這個檔」不算）。
    """
    content = _read(site, DEMO_SITE_MANIFEST_KEY)
    return SiteManifest(content, None if content is None else parse_demo_manifest(content))


def check_site_readable(site: ObjectStore) -> None:
    """開始匯出之前先讀一次公開站的 manifest：金鑰、端點、bucket 填錯時，在新增紀錄與寫任何檔之前就
    停下。讀得到、或明確沒有這個檔都算通；內容讀不懂不在這裡擋。只讀不寫，所以「能讀不能寫」的金鑰
    這裡看不出來。

    Raises:
        DemoSiteUnavailableError: 讀不到。
    """
    error_type: str | None = None
    try:
        _read(site, DEMO_SITE_MANIFEST_KEY)
    except DemoSiteStoreError as exc:
        error_type = exc.error_type
    if error_type is not None:
        raise DemoSiteUnavailableError(error_type)


def sync_demo_site(
    site: ObjectStore,
    content: bytes,
    *,
    read_local: Callable[[str], bytes | None],
    still_mine: Callable[[], None],
) -> DemoSiteSync:
    """把本機的這一版傳到公開站（見模組說明）。`content` 是本機 `manifest.json` 的原始位元組；
    `read_local` 讀本機的一個資料檔（沒有回 None）；`still_mine` 確認這一筆還是自己在做，不是就丟錯
    ——每傳一個檔、換 manifest 之前都問一次，問不到就不再寫。

    Raises:
        DemoSiteRejectedError: 再試也不會好。
        DemoSiteSyncPendingError: 會自己好，或不知道換了沒有。
    """
    manifest = parse_demo_manifest(content)
    if manifest is None:
        raise DemoSiteRejectedError(
            DemoExportFailure.PUBLISH_SOURCE_MISMATCH, "本機的 manifest.json 讀不懂，沒有上傳"
        )
    if not is_current_format(manifest):
        raise DemoSiteRejectedError(
            DemoExportFailure.PUBLISH_OLD_FORMAT,
            f"{manifest.export_id} 是舊格式匯出的，少了現在的檢查，不上傳；公開站沒有更新。"
            "請重新匯出一次",
        )
    total, uploaded, done = len(manifest.files), 0, 0
    switching = False
    try:
        _check_replaceable(read_site_manifest(site), manifest, content)
        for entry in manifest.files:
            still_mine()
            uploaded += _put_file(site, entry, read_local)
            done += 1
        still_mine()
        # 傳檔要一段時間：換之前再看一次，不蓋掉中途出現的更新的一版。
        current = read_site_manifest(site)
        _check_replaceable(current, manifest, content)
        if current.content != content:
            switching = True
            switch_site_manifest(site, content)
    except DemoSiteRejectedError:
        raise
    except Exception as exc:
        error_type = exc.error_type if isinstance(exc, DemoSiteStoreError) else type(exc).__name__
    else:
        log.info(
            "示範站已經傳到公開站",
            export_id=manifest.export_id,
            uploaded=uploaded,
            skipped=total - uploaded,
        )
        return DemoSiteSync(uploaded=uploaded, skipped=total - uploaded)
    log.error(
        "示範站沒有傳完公開站，之後接手時重做",
        export_id=manifest.export_id,
        files_done=done,
        files_total=total,
        switching_manifest=switching,
        error_type=error_type,
    )
    raise DemoSiteSyncPendingError(
        manifest.export_id, error_type, unsure=switching, done=done, total=total
    )


def switch_site_manifest(site: ObjectStore, content: bytes) -> None:
    """換公開站的 `manifest.json`，再讀回來比。資料檔都確認好了才能呼叫。

    Raises:
        DemoSiteStoreError: 寫入或讀回失敗，或讀回來不一樣（`ReadBackMismatch`）。不知道換了沒有。
    """
    _write_and_read_back(site, DEMO_SITE_MANIFEST_KEY, content)


def read_site_file(site: ObjectStore, path: str) -> bytes | None:
    """公開站的一個資料檔（`12-3/home.json`）；沒有回 None。

    Raises:
        DemoSiteStoreError: 讀不到。
    """
    return _read(site, demo_site_key(path))


def _read(site: ObjectStore, key: str) -> bytes | None:
    try:
        return site.read_site_object(key)
    except ObjectNotFoundError:
        return None


def matches_entry(content: bytes, entry: DemoFileEntry) -> bool:
    """內容和 manifest 列的大小與雜湊一樣。"""
    return len(content) == entry.size and demo_file_sha256(content) == entry.sha256


def _check_replaceable(current: SiteManifest, manifest: DemoManifest, content: bytes) -> None:
    """公開站現在的 manifest 可以換成這一版：沒有、比較舊，或已經就是這一版。

    Raises:
        DemoSiteRejectedError: 讀不懂、比這一版新，或編號一樣、內容不同。
    """
    if current.unreadable:
        raise DemoSiteRejectedError(
            DemoExportFailure.SITE_MANIFEST_UNREADABLE,
            f"公開站現在的 {MANIFEST_FILE} 讀不懂，不知道新舊、不蓋。確認後可以用"
            " radar export-demo --point-to 換成之前成功的一版",
        )
    if current.manifest is None:
        return
    if export_order(current.manifest.export_id) > export_order(manifest.export_id):
        raise DemoSiteRejectedError(
            DemoExportFailure.SUPERSEDED,
            f"公開站已經是比 {manifest.export_id} 新的 {current.manifest.export_id}，不蓋回舊的",
        )
    if current.manifest.export_id == manifest.export_id and current.content != content:
        raise DemoSiteRejectedError(
            DemoExportFailure.PUBLISH_CONFLICT,
            f"公開站上已經有同一個編號（{manifest.export_id}）、內容不同的一版，不覆寫，請重新匯出一次",
        )


def _put_file(
    site: ObjectStore, entry: DemoFileEntry, read_local: Callable[[str], bytes | None]
) -> int:
    """確認公開站有這個檔、內容對；沒有就傳。回這次有沒有傳（0 或 1）。

    Raises:
        DemoSiteRejectedError: 本機的檔不對，或公開站本來就有同名、內容不同的檔（不覆寫）。
        DemoSiteStoreError: 讀寫失敗，或剛傳上去的讀回來不一樣（`ReadBackMismatch`）：可能只是這一次
            讀寫出錯，下次接手時再確認；真的壞了，那時就是上面那一種。
    """
    local = read_local(entry.path)
    if local is None or not matches_entry(local, entry):
        raise DemoSiteRejectedError(
            DemoExportFailure.PUBLISH_SOURCE_MISMATCH,
            f"本機的 {entry.path} 不在，或和 {MANIFEST_FILE} 記的不一樣。"
            "公開站沒有更新，請重新匯出一次",
        )
    key = demo_site_key(entry.path)
    present = _read(site, key)
    if present is None:
        _write_and_read_back(site, key, local)
        return 1
    if present != local:
        raise DemoSiteRejectedError(
            DemoExportFailure.PUBLISH_CONFLICT,
            f"公開站的 {entry.path} 和這一版的不一樣，不覆寫。公開站沒有更新，請重新匯出一次",
        )
    return 0


def _write_and_read_back(site: ObjectStore, key: str, content: bytes) -> None:
    site.write_site_object(key, content)
    if _read(site, key) != content:
        raise DemoSiteStoreError("ReadBackMismatch")


# --- 保留最近幾次 -------------------------------------------------------------------------------


def clean_up_site(
    site: ObjectStore, succeeded: Sequence[str], protected: Collection[str], *, keep: int
) -> list[str]:
    """清掉公開站上舊的版次，回清了哪幾個編號。一個一個移除**列出來的**鍵，而且鍵的編號要等於要清的
    編號：不靠前綴比對，清 `12-2` 碰不到 `12-20`。不認得的鍵不動。

    Raises:
        DemoSiteStoreError: 存取失敗；剩下的下次再清。
    """
    keys: dict[str, list[str]] = {}
    for key in site.list_site_objects():
        export_id = demo_site_export_id(key)
        if export_id is not None:
            keys.setdefault(export_id, []).append(key)
    removed = exports_to_remove(keys, succeeded, protected, keep=keep)
    for export_id in removed:
        for key in keys[export_id]:
            site.remove_site_object(key)
    return removed


def clean_up_local(
    preview_fd: int, succeeded: Sequence[str], protected: Collection[str], *, keep: int
) -> list[str]:
    """清掉 `preview/` 底下舊的匯出目錄與做到一半留下的暫存目錄，回清了哪幾個名稱。

    相對於打開的 `preview/`、不跟符號連結，只刪名稱符合格式的**目錄**；別的檔與目錄都不動。要拿著
    發佈的檔案鎖：這時沒有人在寫，暫存目錄一定是殘留的。

    Raises:
        OSError: 刪不掉；剩下的下次再清。
    """
    directories = [
        name
        for name in os.listdir(preview_fd)
        if stat.S_ISDIR(os.stat(name, dir_fd=preview_fd, follow_symlinks=False).st_mode)
    ]
    exports = [name for name in directories if _is_export_id(name)]
    staging = [
        name
        for name in directories
        if (match := _STAGING_DIR.fullmatch(name)) and _is_export_id(match[1])
    ]
    removed = [*exports_to_remove(exports, succeeded, protected, keep=keep), *sorted(staging)]
    for name in removed:
        shutil.rmtree(name, dir_fd=preview_fd)
    return removed


def _is_export_id(name: str) -> bool:
    try:
        export_order(name)
    except ValueError:
        return False
    return True
