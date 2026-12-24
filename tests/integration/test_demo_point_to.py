"""`--point-to`：把示範站指回之前成功的一版（`services/demo_point_to.py`）對真的 PostgreSQL 與真的
檔案，公開站的儲存空間用記憶體裡的替身。

- 只換兩邊的 `manifest.json`，資料檔一個都不寫；換上去的是匯出當時存下的那一份。
- 不能指回的（不是成功的匯出、檔案壞了、現在的規則不允許……）兩邊都不動。
- 停在一半時，重跑同一個指令會補完。
"""

import dataclasses
import json
import shutil
import uuid
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy.exc import OperationalError
from structlog.testing import capture_logs

from radar.domain.demo_export import (
    MANIFEST_FILE,
    PREVIEW_DIR,
    DemoExportError,
    DemoExportFailure,
    check_demo_titles,
)
from radar.domain.demo_site import DEMO_SITE_MANIFEST_KEY, DemoSiteStoreError
from radar.repo.db import Database
from radar.repo.demo_exports import DEMO_PUBLISH_LOCK_KEY
from radar.services import demo_export as service
from radar.services.demo_export import DemoExportSetup, demo_output_lock, queue_demo_export
from radar.services.demo_point_to import (
    DemoPointToPendingError,
    DemoPointToRefusedError,
    PointToResult,
    point_demo_export,
)
from radar.services.demo_publish import DemoSiteSyncPendingError
from tests.database import TestDatabase, connect_admin, migrate
from tests.demo_export_support import (
    ISR,
    MISQ,
    PaperSpec,
    demo_setup,
    publish_snapshots,
    seed_papers,
)
from tests.demo_site_support import ScriptedSite, excluding, fail_at, fail_on
from tests.integration.test_demo_export import SYSTEM, _files, _lock_is_held, _rows
from tests.integration.test_demo_publish import (
    _last_row,
    local_export,
    publish,
    publishing,
    run_export,
    site_export,
    take_over,
)
from tests.llm_support import execute

TIMEOUT = "ReadTimeoutError"


@pytest.fixture
def db(fresh_database: TestDatabase) -> TestDatabase:
    migrate(fresh_database)
    snapshots = publish_snapshots(fresh_database)
    database = Database(fresh_database.app_url, connect_timeout=5, pool_size=1)
    seed_papers(fresh_database, database, [PaperSpec("a", 1)], snapshots=snapshots)
    return fresh_database


@pytest.fixture
def database(db: TestDatabase) -> Database:
    return Database(db.app_url, connect_timeout=5, pool_size=2)


@pytest.fixture
def site(database: Database, tmp_path: Path) -> ScriptedSite:
    """公開站，已經發佈過 `2-1` 與 `2-2`（現在是 `2-2`）；`site_calls` 從這之後算起。"""
    site = ScriptedSite()
    for _ in range(2):
        publish(database, tmp_path, site)
    site.site_calls.clear()
    site.steps = 0
    return site


def point(
    database: Database,
    output: Path,
    site: ScriptedSite,
    export_id: str = "2-1",
    *,
    setup: DemoExportSetup | None = None,
    notify: Callable[[str], None] = lambda _message: None,
) -> PointToResult:
    return point_demo_export(
        SYSTEM, database, setup or publishing(), export_id, output, site=site, notify=notify
    )


def _state(db: TestDatabase, output: Path, site: ScriptedSite) -> tuple[Any, ...]:
    """兩邊的每一個檔與資料庫的每一筆：比對「什麼都沒動」用。"""
    return (
        _files(output),
        dict(site.objects),
        execute(db, "SELECT * FROM demo_export ORDER BY sequence"),
    )


def _refused(
    database: Database,
    output: Path,
    site: ScriptedSite,
    export_id: str = "2-1",
    setup: DemoExportSetup | None = None,
) -> DemoPointToRefusedError:
    with pytest.raises(DemoPointToRefusedError) as caught:
        point(database, output, site, export_id, setup=setup)
    return caught.value


# --- 指得回去 -----------------------------------------------------------------------------------


def test_both_manifests_go_back_and_no_data_file_is_written(
    db: TestDatabase, database: Database, tmp_path: Path, site: ScriptedSite
) -> None:
    files, objects, rows = _state(db, tmp_path, site)
    [(stored,)] = execute(db, "SELECT manifest FROM demo_export WHERE sequence = 1")

    with capture_logs() as logs:
        result = point(database, tmp_path, site)

    assert result == PointToResult("2-1", changed=True, local_complete=True, in_progress=0)
    assert (site_export(site), local_export(tmp_path)) == ("2-1", "2-1")
    assert _state(db, tmp_path, site) == (
        {**files, MANIFEST_FILE: stored},
        {**objects, DEMO_SITE_MANIFEST_KEY: stored},
        rows,
    )
    assert site.written == [DEMO_SITE_MANIFEST_KEY]
    assert logs == [
        {
            "event": "手動把示範站指回之前的一版",
            "log_level": "info",
            "from_local": "2-2",
            "from_site": "2-2",
            "to": "2-1",
            "by": "manual_command",
        }
    ]


def test_the_next_export_publishes_as_usual(
    db: TestDatabase, database: Database, tmp_path: Path, site: ScriptedSite
) -> None:
    point(database, tmp_path, site)

    assert publish(database, tmp_path, site) == "2-3"

    assert (site_export(site), local_export(tmp_path)) == ("2-3", "2-3")


def test_already_there_changes_nothing(
    db: TestDatabase, database: Database, tmp_path: Path, site: ScriptedSite
) -> None:
    before = _state(db, tmp_path, site)

    result = point(database, tmp_path, site, "2-2")

    assert result == PointToResult("2-2", changed=False, local_complete=True, in_progress=0)
    assert _state(db, tmp_path, site) == before
    assert site.written == []


def test_the_local_files_may_be_gone_when_the_public_site_has_them(
    db: TestDatabase, database: Database, tmp_path: Path, site: ScriptedSite
) -> None:
    shutil.rmtree(tmp_path / PREVIEW_DIR / "2-1")

    assert point(database, tmp_path, site).local_complete is False

    assert (site_export(site), local_export(tmp_path)) == ("2-1", "2-1")


def test_an_unreadable_public_manifest_can_be_replaced(
    db: TestDatabase, database: Database, tmp_path: Path, site: ScriptedSite
) -> None:
    # 匯出不敢蓋讀不懂的那一份；這個指令是人下的、指定了要哪一版，可以蓋，先講一聲。
    site.objects[DEMO_SITE_MANIFEST_KEY] = b"not json"
    told: list[tuple[str, list[str]]] = []

    with capture_logs() as logs:
        point(
            database,
            tmp_path,
            site,
            notify=lambda message: told.append((message, list(site.written))),
        )

    assert told == [("公開站現在的 manifest.json 讀不懂，會換成 2-1", [])]  # 換之前就講
    assert site_export(site) == "2-1"
    assert logs[-1]["from_site"] == "讀不懂"


def test_a_missing_public_manifest_can_be_put_back(
    db: TestDatabase, database: Database, tmp_path: Path, site: ScriptedSite
) -> None:
    del site.objects[DEMO_SITE_MANIFEST_KEY]

    point(database, tmp_path, site, "2-2")

    assert (site_export(site), local_export(tmp_path)) == ("2-2", "2-2")


def test_the_switch_off_only_changes_the_local_preview(
    db: TestDatabase, database: Database, tmp_path: Path, site: ScriptedSite
) -> None:
    result = point(database, tmp_path, site, setup=demo_setup())

    assert result.changed
    assert site.site_calls == []
    assert (site_export(site), local_export(tmp_path)) == ("2-2", "2-1")


# --- 不能指回：兩邊都不動 ------------------------------------------------------------------------


def _insert_failed_export(db: TestDatabase) -> None:
    execute(
        db,
        "INSERT INTO demo_export (snapshot_id, sequence, status, failure_reason, finished_at)"
        " SELECT snapshot_id, 3, 'failed', 'error', now() FROM demo_export LIMIT 1",
    )


@pytest.mark.parametrize(
    ("export_id", "message"),
    [
        ("latest", "匯出編號的格式不對"),
        ("2-1/../2-2", "匯出編號的格式不對"),
        ("9-1", "9-1 不是成功的匯出"),
        ("2-3", "2-3 不是成功的匯出"),
    ],
    ids=["bad-format", "path", "unknown", "failed"],
)
def test_only_successful_exports_can_be_pointed_to(
    db: TestDatabase,
    database: Database,
    tmp_path: Path,
    site: ScriptedSite,
    export_id: str,
    message: str,
) -> None:
    _insert_failed_export(db)
    before = _state(db, tmp_path, site)

    assert message in str(_refused(database, tmp_path, site, export_id))

    assert _state(db, tmp_path, site) == before


@pytest.mark.parametrize(
    ("stored", "message"),
    [
        (None, "沒有存下它的 manifest.json"),
        (b"not json", "存下的 manifest.json 讀不懂"),
        ("other", "存下的 manifest.json 讀不懂"),
        ("old-format", "格式比現在舊"),
    ],
    ids=["before-this-feature", "broken", "of-another-export", "old-format"],
)
def test_the_stored_manifest_must_be_usable(
    db: TestDatabase,
    database: Database,
    tmp_path: Path,
    site: ScriptedSite,
    stored: bytes | str | None,
    message: str,
) -> None:
    if stored == "other":
        stored = site.objects[DEMO_SITE_MANIFEST_KEY]
    elif stored == "old-format":
        [(current,)] = execute(db, "SELECT manifest FROM demo_export WHERE sequence = 1")
        manifest = json.loads(current)
        newer = {"2-1/home.json", "2-1/galaxy.json"}
        manifest["files"] = [item for item in manifest["files"] if item["path"] not in newer]
        stored = json.dumps(manifest).encode()
    execute(db, "UPDATE demo_export SET manifest = %s WHERE sequence = 1", stored)
    before = _state(db, tmp_path, site)

    assert message in str(_refused(database, tmp_path, site))

    assert _state(db, tmp_path, site) == before


@pytest.mark.parametrize("damage", ["changed", "missing"])
@pytest.mark.parametrize("switch", ["on", "off"])
def test_every_file_of_that_version_must_still_match(
    db: TestDatabase,
    database: Database,
    tmp_path: Path,
    site: ScriptedSite,
    damage: str,
    switch: str,
) -> None:
    # 開關開著看公開站上的檔，關著看本機的。
    local = tmp_path / PREVIEW_DIR / "2-1"
    if switch == "on" and damage == "changed":
        site.objects["data/2-1/home.json"] += b" "
        del site.objects["data/2-1/papers/000.json"]
    elif switch == "on":
        for key in [key for key in site.objects if key.startswith("data/2-1/")]:
            del site.objects[key]
    elif damage == "changed":
        (local / "home.json").write_bytes((local / "home.json").read_bytes() + b" ")
        (local / "papers" / "000.json").unlink()
    else:
        shutil.rmtree(local)
    before = _state(db, tmp_path, site)

    error = _refused(
        database, tmp_path, site, setup=publishing() if switch == "on" else demo_setup()
    )

    if damage == "changed":
        assert error.problems == ["2-1/home.json", "2-1/papers/000.json"]
    assert "可能已經超過保留的次數" in str(error)
    assert _state(db, tmp_path, site) == before


@pytest.mark.parametrize(
    "added",
    [{"ids": ["P9000000001"]}, {"names": ["Example Open Press"]}, {"journals": [MISQ]}],
    ids=["publisher-id", "publisher-name", "journal"],
)
@pytest.mark.parametrize("moved_out", [False, True], ids=["counted", "not-counted-any-more"])
@pytest.mark.parametrize("switch", ["on", "off"])
def test_a_version_the_current_exclusions_forbid_is_refused(
    db: TestDatabase,
    database: Database,
    tmp_path: Path,
    site: ScriptedSite,
    added: dict[str, list[str]],
    moved_out: bool,
    switch: str,
) -> None:
    # 匯出之後排除清單加了這家出版社或這本期刊：指回去等於把已經下架的完整內容重新公開。論文之後
    # 移出統計範圍也一樣：檔案裡沒有出版社，要照論文 ID 去資料庫查。
    if moved_out:
        execute(db, "UPDATE paper SET first_snapshot_id = NULL")
        assert execute(db, "SELECT count(*) FROM counted_paper") == [(0,)]
    before = _state(db, tmp_path, site)

    setup = excluding(publishing() if switch == "on" else demo_setup(), **added)
    error = _refused(database, tmp_path, site, setup=setup)

    assert "用現在的規則檢查沒過" in str(error)
    assert any("排除清單裡的出版社或期刊的論文" in problem for problem in error.problems)
    text = " ".join(error.problems)
    assert "Made up abstract" not in text
    assert "Example Open Press" not in text
    assert _state(db, tmp_path, site) == before


def test_the_journal_written_in_the_files_counts_too(
    db: TestDatabase, database: Database, tmp_path: Path, site: ScriptedSite
) -> None:
    # 資料庫後來把這篇改成別的期刊：那一版的檔案裡寫的還是被排除的那一本。
    execute(db, "UPDATE paper SET journal_issn_l = %s", ISR)
    before = _state(db, tmp_path, site)

    error = _refused(database, tmp_path, site, setup=excluding(publishing(), journals=[MISQ]))

    assert any("排除清單裡的出版社或期刊的論文" in problem for problem in error.problems)
    assert _state(db, tmp_path, site) == before


def _remove_paper(db: TestDatabase, paper_id: uuid.UUID) -> None:
    """把 `paper` 那一列整個拿掉（關掉外鍵檢查；正式的程式不會這樣做）。"""
    with connect_admin(db.name) as admin:
        admin.execute("SET session_replication_role = replica")
        admin.execute("DELETE FROM paper WHERE id = %s", (paper_id,))


def test_full_content_of_a_paper_the_database_no_longer_has_is_refused(
    db: TestDatabase, database: Database, tmp_path: Path, site: ScriptedSite
) -> None:
    # 資料庫裡整列不在：查不出它是哪家出版社，不能當成沒被排除。
    [(paper_id,)] = execute(db, "SELECT id FROM paper")
    _remove_paper(db, paper_id)
    before = _state(db, tmp_path, site)

    error = _refused(database, tmp_path, site)

    assert error.problems == [
        f"論文 {paper_id} 有完整內容，但資料庫裡已經沒有這一篇，沒辦法確認出版社"
    ]
    assert _state(db, tmp_path, site) == before


def test_a_missing_paper_with_only_its_biblio_does_not_block(
    db: TestDatabase, database: Database, tmp_path: Path, site: ScriptedSite
) -> None:
    [old, latest] = [row[0] for row in execute(db, "SELECT id FROM snapshot ORDER BY number")]
    ids = seed_papers(db, database, [PaperSpec("b", 2, license=None)], snapshots=(old, latest))
    for _ in range(2):
        publish(database, tmp_path, site)
    summary = json.loads(site.objects[DEMO_SITE_MANIFEST_KEY])["summary"]
    assert (summary["paper_count"], summary["full_content_count"]) == (2, 1)
    _remove_paper(db, ids["b"])

    assert point(database, tmp_path, site, "2-3").changed

    assert (site_export(site), local_export(tmp_path)) == ("2-3", "2-3")


def test_text_that_is_forbidden_now_is_refused(
    db: TestDatabase, database: Database, tmp_path: Path, site: ScriptedSite
) -> None:
    before = _state(db, tmp_path, site)
    setup = dataclasses.replace(publishing(), canaries=("Fake Paper 1",))

    error = _refused(database, tmp_path, site, setup=setup)

    assert any("金絲雀字串" in problem for problem in error.problems)
    assert _state(db, tmp_path, site) == before


def test_an_unreadable_local_manifest_is_not_replaced(
    db: TestDatabase, database: Database, tmp_path: Path, site: ScriptedSite
) -> None:
    (tmp_path / PREVIEW_DIR / MANIFEST_FILE).write_bytes(b"not json")
    before = _state(db, tmp_path, site)

    with pytest.raises(DemoExportError) as caught:
        point(database, tmp_path, site)

    assert caught.value.failure is DemoExportFailure.MANIFEST_UNREADABLE
    assert _state(db, tmp_path, site) == before


# --- 停在一半 -----------------------------------------------------------------------------------


def test_stopping_at_every_step_changes_nothing_or_can_be_redone(
    db: TestDatabase, database: Database, tmp_path: Path, site: ScriptedSite
) -> None:
    """第 k 次操作停下、k 掃到最後一次（次數從一次正常的數出來）。換公開站之前的都是「兩邊沒動」；
    換的那一下起是「本機換好了、公開站不知道」，重跑同一個指令補完。"""
    point(database, tmp_path, site)
    total, switch = site.steps, site.site_calls.index(("write", DEMO_SITE_MANIFEST_KEY)) + 1
    assert total == switch + 1  # 最後一次是換好之後的讀回
    targets = ["2-2", "2-1"]

    for moment in ("before", "after"):
        for step in range(1, total + 1):
            target, current = targets[0], targets[1]
            before = _state(db, tmp_path, site)
            site.steps = 0
            setattr(site, moment, fail_at(step, DemoSiteStoreError(TIMEOUT)))

            if step < switch:
                error = _refused(database, tmp_path, site, target)
                assert str(error) == f"讀不到示範站的儲存空間（{TIMEOUT}），請再試一次"
                assert _state(db, tmp_path, site) == before
                continue
            with pytest.raises(DemoPointToPendingError) as caught:
                point(database, tmp_path, site, target)
            assert (caught.value.export_id, caught.value.error_type) == (target, TIMEOUT)
            landed = step > switch or moment == "after"
            assert local_export(tmp_path) == target
            assert site_export(site) == (target if landed else current)

            site.before = site.after = lambda *_args: None
            assert point(database, tmp_path, site, target).changed is not landed
            assert (site_export(site), local_export(tmp_path)) == (target, target)
            targets.reverse()
        site.before = site.after = lambda *_args: None


@pytest.mark.parametrize("error", [OSError, KeyboardInterrupt])
def test_a_failed_local_switch_leaves_the_public_site_alone(
    db: TestDatabase,
    database: Database,
    tmp_path: Path,
    site: ScriptedSite,
    monkeypatch: pytest.MonkeyPatch,
    error: type[BaseException],
) -> None:
    def broken(*_args: Any) -> None:
        raise error("disk")

    monkeypatch.setattr(service, "_replace_file", broken)
    before = _state(db, tmp_path, site)

    with pytest.raises(error, match="disk"):
        point(database, tmp_path, site)

    assert _state(db, tmp_path, site) == before


@pytest.mark.parametrize("error", [OSError, KeyboardInterrupt])
def test_stopping_right_after_the_local_switch_can_be_redone(
    db: TestDatabase,
    database: Database,
    tmp_path: Path,
    site: ScriptedSite,
    monkeypatch: pytest.MonkeyPatch,
    error: type[BaseException],
) -> None:
    # 本機的 manifest 換好了，寫到磁碟的那一步失敗或被中斷：公開站還沒動，重跑同一個指令補完。
    def broken(_directory_fd: int) -> None:
        raise error

    monkeypatch.setattr("radar.services.demo_point_to._fsync_dir", broken)

    with pytest.raises(error):
        point(database, tmp_path, site)

    assert (local_export(tmp_path), site_export(site)) == ("2-1", "2-2")
    assert site.written == []
    monkeypatch.undo()
    assert point(database, tmp_path, site).changed
    assert (local_export(tmp_path), site_export(site)) == ("2-1", "2-1")


@pytest.mark.parametrize(
    ("action", "key", "switched"),
    [("read", "data/2-1/titles.json", False), ("write", DEMO_SITE_MANIFEST_KEY, True)],
    ids=["reading", "switching"],
)
def test_an_interrupt_changes_nothing_or_can_be_redone(
    db: TestDatabase,
    database: Database,
    tmp_path: Path,
    site: ScriptedSite,
    action: str,
    key: str,
    switched: bool,
) -> None:
    before = _state(db, tmp_path, site)
    site.before = fail_on(action, key, KeyboardInterrupt())

    with pytest.raises(KeyboardInterrupt):
        point(database, tmp_path, site)

    assert site_export(site) == "2-2"
    assert local_export(tmp_path) == ("2-1" if switched else "2-2")
    assert switched or _state(db, tmp_path, site) == before
    site.before = lambda *_args: None
    assert point(database, tmp_path, site).changed
    assert (local_export(tmp_path), site_export(site)) == ("2-1", "2-1")


@pytest.mark.parametrize("lost", ["database", "database-while-checking", "preview"])
def test_losing_the_lock_or_the_folder_while_reading_changes_nothing(
    db: TestDatabase,
    database: Database,
    tmp_path: Path,
    site: ScriptedSite,
    monkeypatch: pytest.MonkeyPatch,
    lost: str,
) -> None:
    # 讀檔與重跑檢查要一段時間：途中資料庫斷線（發佈鎖也掉了）或 preview/ 被搬走，就不能再換。
    before = dict(site.objects)
    moved = tmp_path / "moved"

    def cut() -> None:
        with connect_admin(db.name) as admin:
            admin.execute(
                "SELECT pg_terminate_backend(pid) FROM pg_stat_activity"
                " WHERE datname = current_database() AND pid <> pg_backend_pid()"
            )

    def while_reading(_step: int, _action: str, key: str) -> None:
        if key == "data/2-1/titles.json" and lost == "preview":
            (tmp_path / PREVIEW_DIR).rename(moved)
        elif key == "data/2-1/titles.json":
            cut()

    def while_checking(files: Any) -> list[str]:
        cut()
        return check_demo_titles(files)

    if lost == "database-while-checking":
        monkeypatch.setattr("radar.services.demo_recheck.check_demo_titles", while_checking)
    else:
        site.after = while_reading

    with pytest.raises(DemoExportError if lost == "preview" else OperationalError):
        point(database, tmp_path, site)

    assert site.objects == before
    folder = moved if lost == "preview" else tmp_path / PREVIEW_DIR
    assert json.loads((folder / MANIFEST_FILE).read_bytes())["export_id"] == "2-2"


def test_an_export_waiting_for_a_takeover_does_not_undo_it(
    db: TestDatabase, database: Database, tmp_path: Path, site: ScriptedSite
) -> None:
    # 2-3 傳到一半停下、還在等接手，這時把示範站指回 2-1：之後的接手不能又換成 2-3。
    site.before = fail_on("write", "data/2-3/titles.json", DemoSiteStoreError(TIMEOUT))
    run = queue_demo_export(SYSTEM, database)
    with pytest.raises(DemoSiteSyncPendingError):
        run_export(database, tmp_path, run.id, site, publishing())
    site.before = lambda *_args: None

    assert point(database, tmp_path, site).in_progress == 1
    with pytest.raises(DemoExportError) as caught:
        take_over(db, database, tmp_path, run.id, site)

    assert caught.value.failure is DemoExportFailure.OUTPUT_EXISTS
    assert (site_export(site), local_export(tmp_path)) == ("2-1", "2-1")
    assert _last_row(db) == (3, "failed", "output_exists")
    assert publish(database, tmp_path, site) == "2-4"
    assert site_export(site) == "2-4"


# --- 和匯出用同樣兩把鎖 --------------------------------------------------------------------------


def test_it_holds_both_publish_locks_and_waits_for_them(
    db: TestDatabase,
    database: Database,
    tmp_path: Path,
    site: ScriptedSite,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    before = _state(db, tmp_path, site)
    monkeypatch.setattr(service, "DEMO_OUTPUT_LOCK_TIMEOUT_SECONDS", 0.2)
    with Database(db.app_url, connect_timeout=5, pool_size=1).transaction() as other:
        Database.transaction_lock(other, DEMO_PUBLISH_LOCK_KEY)
        with pytest.raises(DemoExportError, match="資料庫鎖"):
            point(database, tmp_path, site)
    with demo_output_lock(tmp_path / PREVIEW_DIR), pytest.raises(DemoExportError, match="檔案鎖"):
        point(database, tmp_path, site)
    assert _state(db, tmp_path, site) == before
    assert site.site_calls == []

    held: list[bool] = []

    def look(_step: int, _action: str, _key: str) -> None:
        held.append(_lock_is_held(tmp_path))
        with Database(db.app_url, connect_timeout=5, pool_size=1).transaction() as other:
            held.append(not Database.try_transaction_lock(other, DEMO_PUBLISH_LOCK_KEY))

    site.before = look
    point(database, tmp_path, site)

    assert held
    assert all(held)
    assert _rows(db) == [(1, "succeeded", None), (2, "succeeded", None)]


def test_publishing_without_a_store_is_a_programming_error(
    database: Database, tmp_path: Path
) -> None:
    with pytest.raises(ValueError, match="沒有示範站的儲存空間"):
        point_demo_export(SYSTEM, database, publishing(), "2-1", tmp_path)
