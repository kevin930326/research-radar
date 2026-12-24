"""公開站儲存空間的測試用具：會在指定的那一次操作出事的替身，與記憶體裡的一版示範站。

`site_version` 做的資料檔內容是假的（傳檔只看大小與雜湊）；真的匯出見
`tests/integration/test_demo_publish.py`。
"""

from collections.abc import Callable, Collection, Sequence
from dataclasses import dataclass, field, replace

from radar.adapters.fake import FakeObjectStore
from radar.domain.contracts import SnapshotRef
from radar.domain.demo_export import (
    CUBE_FILE,
    GALAXY_FILE,
    HOME_FILE,
    PAPERS_INDEX_FILE,
    TAXONOMY_FILE,
    TITLES_FILE,
    DemoFileEntry,
    DemoManifest,
    DemoManifestV1,
    DemoManifestV2,
    DemoSummary,
    build_demo_client_config,
    data_file_path,
    dump_demo_file,
    export_order,
)
from radar.domain.demo_site import DEMO_SITE_MANIFEST_KEY, demo_site_key
from radar.domain.fingerprints import demo_file_sha256
from radar.services.demo_export import DemoExportSetup
from tests.demo_export_support import EXPORTED_AT, LATEST_AS_OF

# 第幾次操作（從 1 起）、動作（list／read／write／remove）、鍵。
Hook = Callable[[int, str, str], None]


def _nothing(_step: int, _action: str, _key: str) -> None:
    return None


@dataclass
class ScriptedSite(FakeObjectStore):
    """每次操作的前後各叫一次 `before`、`after`：測試在那一刻丟錯（`before`＝沒做到，`after`＝做了、
    但回應沒回來）或改 `objects`（像別人剛好也在寫）。"""

    before: Hook = _nothing
    after: Hook = _nothing
    steps: int = field(default=0)

    def _step[T](self, action: str, key: str, operation: Callable[[], T]) -> T:
        self.steps += 1
        step = self.steps
        self.before(step, action, key)
        try:
            return operation()
        finally:
            self.after(step, action, key)

    def list_site_objects(self) -> list[str]:
        return self._step("list", "", super().list_site_objects)

    def read_site_object(self, key: str) -> bytes:
        read = super().read_site_object
        return self._step("read", key, lambda: read(key))

    def write_site_object(self, key: str, data: bytes) -> None:
        write = super().write_site_object
        self._step("write", key, lambda: write(key, data))

    def remove_site_object(self, key: str) -> None:
        remove = super().remove_site_object
        self._step("remove", key, lambda: remove(key))

    @property
    def written(self) -> list[str]:
        """依序寫了哪些鍵。"""
        return [key for action, key in self.site_calls if action == "write"]


def fail_at(step: int, error: BaseException) -> Hook:
    """第 `step` 次操作丟 `error`。"""

    def hook(current: int, _action: str, _key: str) -> None:
        if current == step:
            raise error

    return hook


def fail_on(action: str, key: str, error: BaseException, *, nth: int = 1) -> Hook:
    """對 `key` 做第 `nth` 次 `action` 時丟 `error`。"""
    seen: list[int] = []

    def hook(step: int, current: str, current_key: str) -> None:
        if (current, current_key) == (action, key):
            seen.append(step)
            if len(seen) == nth:
                raise error

    return hook


def excluding(
    setup: DemoExportSetup,
    *,
    ids: Collection[str] = (),
    names: Collection[str] = (),
    journals: Collection[str] = (),
) -> DemoExportSetup:
    """排除清單多了這幾個出版社（ID、名稱）或期刊（ISSN-L）的匯出設定。"""
    old = setup.exclusions
    return replace(
        setup,
        exclusions=replace(
            old,
            ids=old.ids | set(ids),
            names=old.names | set(names),
            journal_issn_ls=old.journal_issn_ls | set(journals),
        ),
    )


@dataclass(frozen=True)
class SiteVersion:
    """一版示範站：匯出編號、每個資料檔（相對於 `preview/`）、`manifest.json` 的位元組。"""

    export_id: str
    files: dict[str, bytes]
    content: bytes

    def data_objects(self) -> dict[str, bytes]:
        """這一版的資料檔在公開站上的樣子（沒有 manifest）。"""
        return {demo_site_key(path): content for path, content in self.files.items()}

    def objects(self) -> dict[str, bytes]:
        """公開站上完整的這一版。"""
        return {**self.data_objects(), DEMO_SITE_MANIFEST_KEY: self.content}


_V1 = (TAXONOMY_FILE, PAPERS_INDEX_FILE, TITLES_FILE)
_FORMATS: dict[type[DemoManifest], Sequence[str]] = {
    DemoManifest: (*_V1, CUBE_FILE, HOME_FILE, GALAXY_FILE),
    DemoManifestV2: (*_V1, CUBE_FILE),
    DemoManifestV1: _V1,
}


def site_version(
    export_id: str, *, marker: str = "", model: type[DemoManifest] = DemoManifest
) -> SiteVersion:
    """一篇論文的一版。`marker` 不同，資料檔的內容就不同；`model` 可以給舊格式的類別。"""
    names = (*_FORMATS[model], "papers/000.json")
    files = {
        data_file_path(export_id, name): f'{{"fake":"{export_id} {name} {marker}"}}'.encode()
        for name in names
    }
    manifest = model(
        snapshot=SnapshotRef(number=export_order(export_id)[0], as_of=LATEST_AS_OF),
        export_id=export_id,
        exported_at=EXPORTED_AT,
        files=tuple(
            DemoFileEntry(path=path, sha256=demo_file_sha256(content), size=len(content))
            for path, content in files.items()
        ),
        summary=DemoSummary(
            paper_count=1,
            with_abstract_count=0,
            new_this_week_count=0,
            full_content_count=0,
            first_year=None,
            last_year=None,
        ),
        client_config=build_demo_client_config(),
    )
    return SiteVersion(export_id, files, dump_demo_file(manifest))
