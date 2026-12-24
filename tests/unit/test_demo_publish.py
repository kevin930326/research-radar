"""把一版示範站傳到公開站（`radar/services/demo_publish.py`）：順序、可以重做、不覆寫、每一個可能停下
的時間點，與清掉舊的版次。

全部用記憶體裡的替身；和資料庫、檔案鎖、那一筆的狀態合起來的行為在
`tests/integration/test_demo_publish.py`。
"""

import os
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest
from structlog.testing import capture_logs

from radar.domain.demo_export import DemoExportFailure, DemoManifestV1, DemoManifestV2
from radar.domain.demo_site import DEMO_SITE_MANIFEST_KEY, DemoSiteStoreError
from radar.services.demo_publish import (
    DemoSiteRejectedError,
    DemoSiteSync,
    DemoSiteSyncPendingError,
    DemoSiteUnavailableError,
    check_site_readable,
    clean_up_local,
    clean_up_site,
    sync_demo_site,
)
from tests.demo_site_support import ScriptedSite, SiteVersion, fail_at, fail_on, site_version

OLD = site_version("12-2")
NEW = site_version("12-3")
TIMEOUT = "ReadTimeoutError"


def _nobody_took_over() -> None:
    return None


def _sync(
    site: ScriptedSite,
    version: SiteVersion = NEW,
    *,
    read_local: Callable[[str], bytes | None] | None = None,
    still_mine: Callable[[], None] = _nobody_took_over,
) -> DemoSiteSync:
    return sync_demo_site(
        site, version.content, read_local=read_local or version.files.get, still_mine=still_mine
    )


def _old_site() -> ScriptedSite:
    return ScriptedSite(objects=OLD.objects())


def _pointed(site: ScriptedSite) -> bytes | None:
    return site.objects.get(DEMO_SITE_MANIFEST_KEY)


def _assert_complete(site: ScriptedSite) -> None:
    """訪客看得到的是完整的一版：manifest 指著舊的或新的，那一版的每個檔都在、內容都對。"""
    version = {OLD.content: OLD, NEW.content: NEW}[_pointed(site) or b""]
    assert version.objects().items() <= site.objects.items()


# --- 正常的一次 ---------------------------------------------------------------------------------


def test_every_file_is_checked_before_the_manifest_is_switched() -> None:
    site = _old_site()

    assert _sync(site) == DemoSiteSync(uploaded=len(NEW.files), skipped=0)

    # 訪客先讀 manifest：它一定是最後寫的，而且前面每個檔都寫過、讀回來過。
    assert site.written == [*NEW.data_objects(), DEMO_SITE_MANIFEST_KEY]
    switched = site.site_calls.index(("write", DEMO_SITE_MANIFEST_KEY))
    for key in NEW.data_objects():
        written = site.site_calls.index(("write", key))
        assert ("read", key) in site.site_calls[written:switched]
    assert site.objects == {**OLD.objects(), **NEW.objects()}  # 舊的版次還在


def test_the_first_publish_works_without_a_manifest() -> None:
    site = ScriptedSite()

    _sync(site)

    assert site.objects == NEW.objects()


def test_publishing_again_uploads_nothing() -> None:
    site = _old_site()
    _sync(site)
    written = len(site.written)

    assert _sync(site) == DemoSiteSync(uploaded=0, skipped=len(NEW.files))

    assert len(site.written) == written


# --- 每一個可能停下的時間點 ----------------------------------------------------------------------


def _count_steps() -> int:
    site = _old_site()
    _sync(site)
    return site.steps


# 從真的跑一次數出來：之後流程多一步、少一步，掃描的範圍跟著變。
STEPS = _count_steps()


@pytest.mark.parametrize("step", range(1, STEPS + 1))
@pytest.mark.parametrize("landed", [False, True], ids=["before", "after"])
@pytest.mark.parametrize("interrupted", [False, True], ids=["store-error", "killed"])
def test_stopping_at_any_step_leaves_a_complete_site_and_can_be_redone(
    step: int, landed: bool, interrupted: bool
) -> None:
    # `after`＝做了、但回應沒回來（寫入逾時時其實已經寫進去）。`killed`＝行程在那一刻被中斷。
    error = KeyboardInterrupt() if interrupted else DemoSiteStoreError(TIMEOUT)
    site = _old_site()
    if landed:
        site.after = fail_at(step, error)
    else:
        site.before = fail_at(step, error)

    if interrupted:
        with pytest.raises(KeyboardInterrupt):
            _sync(site)
    else:
        with pytest.raises(DemoSiteSyncPendingError) as caught:
            _sync(site)
        assert caught.value.error_type == TIMEOUT
        assert caught.value.total == len(NEW.files)
        # 說「一定沒有更新」的時候，公開站真的還是舊的。
        assert caught.value.unsure or _pointed(site) == OLD.content
    assert site.steps == step  # 停下之後不再碰公開站
    _assert_complete(site)

    # 接手時重做：補完剩下的，已經在公開站上的不再傳。
    already = len(NEW.data_objects().keys() & site.objects.keys())

    assert _sync(site) == DemoSiteSync(uploaded=len(NEW.files) - already, skipped=already)

    assert _pointed(site) == NEW.content
    _assert_complete(site)


def test_the_last_step_of_the_scan_is_the_manifest_read_back() -> None:
    # 掃描真的掃到最後一次操作：換好 manifest 之後的讀回。
    site = _old_site()
    _sync(site)

    assert len(site.site_calls) == STEPS
    assert site.site_calls[-2:] == [
        ("write", DEMO_SITE_MANIFEST_KEY),
        ("read", DEMO_SITE_MANIFEST_KEY),
    ]


def test_the_message_says_whether_the_site_may_have_changed() -> None:
    before = _old_site()
    before.before = fail_on("write", "data/12-3/cube.json", DemoSiteStoreError(TIMEOUT))
    with pytest.raises(DemoSiteSyncPendingError, match="公開站沒有更新") as caught:
        _sync(before)
    assert caught.value.done == list(NEW.files).index("12-3/cube.json")

    switching = _old_site()
    switching.after = fail_on("write", DEMO_SITE_MANIFEST_KEY, DemoSiteStoreError(TIMEOUT))
    with pytest.raises(DemoSiteSyncPendingError, match="不確定公開站換了沒有") as caught:
        _sync(switching)
    assert (caught.value.unsure, caught.value.done) == (True, len(NEW.files))


def test_manifest_read_back_mismatch_is_not_success() -> None:
    site = _old_site()

    def swap(_step: int, action: str, key: str) -> None:
        if (action, key) == ("write", DEMO_SITE_MANIFEST_KEY):
            site.objects[key] = OLD.content

    site.after = swap

    with pytest.raises(DemoSiteSyncPendingError) as caught:
        _sync(site)

    assert (caught.value.error_type, caught.value.unsure) == ("ReadBackMismatch", True)


# --- 還是不是我在做 -----------------------------------------------------------------------------


@pytest.mark.parametrize("nth", [1, 3, len(NEW.files) + 1], ids=["first", "middle", "switch"])
def test_nothing_is_written_after_someone_else_took_over(nth: int) -> None:
    # 每個檔之前、換 manifest 之前都問一次：問不到（被接手、資料庫斷線）就停，公開站還是舊的。
    site = _old_site()
    asked: list[int] = []

    def still_mine() -> None:
        asked.append(site.steps)
        if len(asked) == nth:
            raise RuntimeError("connection lost")

    with pytest.raises(DemoSiteSyncPendingError) as caught:
        _sync(site, still_mine=still_mine)

    assert caught.value.error_type == "RuntimeError"
    assert not caught.value.unsure
    assert site.steps == asked[-1]
    assert len(site.written) == nth - 1
    assert _pointed(site) == OLD.content


# --- 再試也不會好的 -----------------------------------------------------------------------------


def _rejected(
    site: ScriptedSite,
    version: SiteVersion = NEW,
    read_local: Callable[[str], bytes | None] | None = None,
) -> DemoSiteRejectedError:
    with pytest.raises(DemoSiteRejectedError) as caught:
        _sync(site, version, read_local=read_local)
    return caught.value


def test_an_object_with_other_content_is_never_overwritten() -> None:
    site = _old_site()
    key = "data/12-3/home.json"
    site.objects[key] = b"someone else's file"
    before = dict(site.objects)

    error = _rejected(site)

    assert error.failure is DemoExportFailure.PUBLISH_CONFLICT
    assert "12-3/home.json" in str(error)
    assert site.objects[key] == before[key]
    assert key not in site.written
    assert _pointed(site) == OLD.content


@pytest.mark.parametrize("found", [None, b"broken"], ids=["missing", "different"])
def test_a_file_that_reads_back_differently_never_switches_the_manifest(
    found: bytes | None,
) -> None:
    # 剛傳上去就讀回來不對：可能只是這一次讀寫出錯，留給下一次接手確認，不記成失敗。
    site = _old_site()
    key = "data/12-3/titles.json"

    def corrupt(_step: int, action: str, current: str) -> None:
        if (action, current) == ("write", key):
            del site.objects[key]
            if found is not None:
                site.objects[key] = found

    site.after = corrupt

    with pytest.raises(DemoSiteSyncPendingError) as caught:
        _sync(site)

    assert (caught.value.error_type, caught.value.unsure) == ("ReadBackMismatch", False)
    assert _pointed(site) == OLD.content
    # 下一次接手：沒有的補傳；已經有同名、內容真的不同的，不覆寫、記成失敗。
    site.after = lambda *_args: None
    if found is None:
        _sync(site)
        assert _pointed(site) == NEW.content
    else:
        assert _rejected(site).failure is DemoExportFailure.PUBLISH_CONFLICT
        assert site.objects[key] == found
        assert _pointed(site) == OLD.content


@pytest.mark.parametrize("local", [None, b"changed"], ids=["missing", "changed"])
def test_a_local_file_that_does_not_match_its_manifest_is_not_uploaded(
    local: bytes | None,
) -> None:
    site = _old_site()
    files: dict[str, bytes | None] = {**NEW.files, "12-3/home.json": local}

    error = _rejected(site, read_local=files.get)

    assert error.failure is DemoExportFailure.PUBLISH_SOURCE_MISMATCH
    assert "data/12-3/home.json" not in site.objects
    assert _pointed(site) == OLD.content


def test_an_unreadable_site_manifest_is_not_overwritten() -> None:
    site = ScriptedSite(objects={DEMO_SITE_MANIFEST_KEY: b"not json"})

    error = _rejected(site)

    assert error.failure is DemoExportFailure.SITE_MANIFEST_UNREADABLE
    assert "--point-to" in str(error)
    assert site.written == []


@pytest.mark.parametrize("newer", ["12-10", "13-1"])
def test_a_newer_site_is_not_replaced(newer: str) -> None:
    site = ScriptedSite(objects=site_version(newer).objects())

    assert _rejected(site).failure is DemoExportFailure.SUPERSEDED
    assert site.written == []


def test_the_site_is_checked_again_right_before_the_switch() -> None:
    # 傳檔的期間公開站變成更新的一版：不蓋回舊的。
    site, newer = _old_site(), site_version("13-1")
    last = list(NEW.data_objects())[-1]

    def overtake(_step: int, action: str, key: str) -> None:
        if (action, key) == ("write", last):
            site.objects.update(newer.objects())

    site.after = overtake

    assert _rejected(site).failure is DemoExportFailure.SUPERSEDED
    assert _pointed(site) == newer.content


def test_the_same_number_with_other_content_is_not_replaced() -> None:
    other = site_version("12-3", marker="other")
    site = ScriptedSite(objects={DEMO_SITE_MANIFEST_KEY: other.content})

    error = _rejected(site)

    assert error.failure is DemoExportFailure.PUBLISH_CONFLICT
    assert "公開站上已經有同一個編號（12-3）" in str(error)
    assert "沒有更新" not in str(error)  # 公開站正是這個編號，說沒更新會看不懂
    assert _pointed(site) == other.content


@pytest.mark.parametrize("model", [DemoManifestV1, DemoManifestV2])
def test_an_old_format_version_is_never_uploaded(
    model: type[DemoManifestV1] | type[DemoManifestV2],
) -> None:
    # 舊格式的那一批沒有經過現在的檢查。
    site = _old_site()

    error = _rejected(site, site_version("12-3", model=model))

    assert error.failure is DemoExportFailure.PUBLISH_OLD_FORMAT
    assert site.site_calls == []


def test_an_old_format_site_can_be_replaced() -> None:
    old = site_version("12-2", model=DemoManifestV2)
    site = ScriptedSite(objects=old.objects())

    _sync(site)

    assert _pointed(site) == NEW.content


def test_an_unreadable_local_manifest_is_not_uploaded() -> None:
    site = _old_site()

    with pytest.raises(DemoSiteRejectedError) as caught:
        sync_demo_site(site, b"{}", read_local=NEW.files.get, still_mine=_nobody_took_over)

    assert caught.value.failure is DemoExportFailure.PUBLISH_SOURCE_MISMATCH
    assert site.site_calls == []


def test_logs_have_only_numbers_and_error_classes() -> None:
    site = _old_site()
    site.before = fail_on("write", "data/12-3/cube.json", DemoSiteStoreError(TIMEOUT))

    with capture_logs() as logs, pytest.raises(DemoSiteSyncPendingError):
        _sync(site)

    (entry,) = logs
    assert set(entry) == {
        "event",
        "log_level",
        "export_id",
        "files_done",
        "files_total",
        "switching_manifest",
        "error_type",
    }


# --- 開始之前先試讀一次 -------------------------------------------------------------------------


@pytest.mark.parametrize(
    "objects",
    [{}, {DEMO_SITE_MANIFEST_KEY: b"not json"}, OLD.objects()],
    ids=["no-manifest", "unreadable", "old-version"],
)
def test_a_readable_store_passes_and_nothing_is_written(objects: dict[str, bytes]) -> None:
    site = ScriptedSite(objects=dict(objects))

    check_site_readable(site)

    assert site.site_calls == [("read", DEMO_SITE_MANIFEST_KEY)]


@pytest.mark.parametrize("error_type", [TIMEOUT, "AccessDenied", "NoSuchBucket"])
def test_an_unreachable_store_is_reported_with_the_error_class(error_type: str) -> None:
    site = ScriptedSite(before=fail_at(1, DemoSiteStoreError(error_type)))

    with pytest.raises(DemoSiteUnavailableError) as caught:
        check_site_readable(site)

    assert str(caught.value) == f"讀不到示範站的儲存空間（{error_type}）"
    assert caught.value.__context__ is None


# --- 清掉公開站上舊的版次 -----------------------------------------------------------------------


def _site_with(*export_ids: str, pointed: str) -> ScriptedSite:
    site = ScriptedSite()
    for export_id in export_ids:
        site.objects.update(site_version(export_id).data_objects())
    site.objects[DEMO_SITE_MANIFEST_KEY] = site_version(pointed).content
    return site


def test_old_versions_are_removed_from_the_site() -> None:
    site = _site_with("12-1", "12-2", "12-3", "12-20", pointed="12-20")

    assert clean_up_site(site, ["12-20", "12-3", "12-2", "12-1"], {"12-20"}, keep=2) == [
        "12-1",
        "12-2",
    ]

    assert site.objects == _site_with("12-3", "12-20", pointed="12-20").objects


def test_cleaning_12_2_leaves_12_20_alone() -> None:
    site = _site_with("12-2", "12-20", pointed="12-20")

    clean_up_site(site, ["12-20"], {"12-20"}, keep=4)

    assert site.objects == _site_with("12-20", pointed="12-20").objects


def test_the_pointed_version_and_the_manifest_are_never_removed() -> None:
    site = _site_with("1-1", "2-1", "3-1", pointed="1-1")

    assert clean_up_site(site, ["3-1", "2-1", "1-1"], {"1-1"}, keep=1) == ["2-1"]

    assert site.objects == _site_with("1-1", "3-1", pointed="1-1").objects


def test_keys_that_are_not_ours_are_left_alone() -> None:
    site = _site_with("1-1", "2-1", pointed="2-1")
    strangers = {
        "data/1-1/notes.txt": b"x",
        "data/readme.txt": b"x",
        "backups/1-1/home.json": b"x",
        "1-1/home.json": b"x",
    }
    site.objects.update(strangers)

    clean_up_site(site, ["2-1", "1-1"], {"2-1"}, keep=1)

    assert site.objects == {**_site_with("2-1", pointed="2-1").objects, **strangers}
    assert all(key.startswith("data/1-1/") for action, key in site.site_calls if action == "remove")


def test_a_failed_cleanup_finishes_next_time() -> None:
    site = _site_with("1-1", "2-1", pointed="2-1")
    site.before = fail_on("remove", "data/1-1/home.json", DemoSiteStoreError(TIMEOUT))

    with pytest.raises(DemoSiteStoreError):
        clean_up_site(site, ["2-1", "1-1"], {"2-1"}, keep=1)
    clean_up_site(site, ["2-1", "1-1"], {"2-1"}, keep=1)

    assert site.objects == _site_with("2-1", pointed="2-1").objects


# --- 清掉本機舊的版次 ---------------------------------------------------------------------------


@pytest.fixture
def preview(tmp_path: Path) -> Iterator[tuple[Path, int]]:
    directory = tmp_path / "preview"
    directory.mkdir()
    descriptor = os.open(directory, os.O_RDONLY | os.O_DIRECTORY)
    yield directory, descriptor
    os.close(descriptor)


def _names(directory: Path) -> set[str]:
    return {path.name for path in directory.iterdir()}


def test_old_local_versions_and_leftover_staging_directories_are_removed(
    preview: tuple[Path, int],
) -> None:
    directory, descriptor = preview
    staging = f".5-1.tmp-{'a' * 32}"
    for name in ("12-1", "12-2", "12-20", "11-9", staging):
        (directory / name / "papers").mkdir(parents=True)
        (directory / name / "papers" / "000.json").write_text("{}")
    (directory / "manifest.json").write_text("{}")

    removed = clean_up_local(descriptor, ["12-20", "12-1"], {"12-20"}, keep=2)

    assert removed == ["11-9", "12-2", staging]
    assert _names(directory) == {"12-1", "12-20", "manifest.json"}


def test_unknown_local_names_and_symlinks_are_left_alone(
    preview: tuple[Path, int], tmp_path: Path
) -> None:
    directory, descriptor = preview
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "keep.txt").write_text("keep")
    (directory / "1-1").symlink_to(outside)  # 名稱像匯出編號的符號連結
    for name in ("notes", "0-1", ".1-1.tmp-short", f".x.tmp-{'a' * 32}", "1-1 copy"):
        (directory / name).mkdir()
    (directory / "2-1").write_text("a file, not a directory")
    before = _names(directory)

    assert clean_up_local(descriptor, ["3-1"], {"3-1"}, keep=1) == []

    assert _names(directory) == before
    assert (outside / "keep.txt").read_text() == "keep"


def test_removing_a_version_does_not_follow_links_inside_it(
    preview: tuple[Path, int], tmp_path: Path
) -> None:
    directory, descriptor = preview
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "keep.txt").write_text("keep")
    (directory / "1-1").mkdir()
    (directory / "1-1" / "papers").symlink_to(outside)

    assert clean_up_local(descriptor, ["2-1"], {"2-1"}, keep=1) == ["1-1"]

    assert _names(directory) == set()
    assert (outside / "keep.txt").read_text() == "keep"
