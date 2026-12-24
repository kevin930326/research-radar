"""`RADAR_DEMO_PUBLISH` 開著時，一次匯出從頭做到公開站（`services/demo_export.py` 加
`services/demo_publish.py`）對真的 PostgreSQL 與真的檔案，公開站的儲存空間用記憶體裡的替身。

重點是**每一個可能停下的時間點**：本機、公開站、資料庫那一筆各停在哪，訪客看到的是不是完整的一版，
下一次接手能不能做完。只看傳檔本身的測試在 `tests/unit/test_demo_publish.py`。
"""

import contextlib
import dataclasses
import errno
import hashlib
import json
import shutil
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import psycopg
import pytest
from sqlalchemy import event
from structlog.testing import capture_logs

import radar.entrypoints.worker.tasks as worker_tasks
from radar.config import ConfigError
from radar.domain.demo_export import (
    MANIFEST_FILE,
    PREVIEW_DIR,
    DemoExportBusyError,
    DemoExportFailure,
)
from radar.domain.demo_site import DEMO_SITE_MANIFEST_KEY, DemoSiteStoreError
from radar.domain.jobs import RUN_DEMO_EXPORT
from radar.domain.settings import Settings
from radar.entrypoints.bootstrap import build_worker
from radar.repo.db import Database
from radar.repo.demo_exports import (
    DEMO_PUBLISH_LOCK_KEY,
    list_succeeded_demo_export_ids,
    update_demo_export_finished,
    update_demo_export_if_owned,
)
from radar.services import demo_export as service
from radar.services.demo_export import (
    DemoExportCheckError,
    DemoExportPublishedUnrecordedError,
    DemoExportResult,
    DemoExportSetup,
    demo_output_lock,
    queue_demo_export,
    run_demo_export,
)
from radar.services.demo_publish import (
    DemoSiteRejectedError,
    DemoSiteSyncPendingError,
    DemoSiteUnavailableError,
)
from tests.database import TestDatabase, connect_admin, migrate
from tests.demo_export_support import (
    EXPORTED_AT,
    MISQ,
    PaperSpec,
    demo_setup,
    publish_snapshots,
    seed_papers,
)
from tests.demo_site_support import Hook, ScriptedSite, excluding, fail_at, fail_on
from tests.integration.test_demo_export import SYSTEM, _files, _lock_is_held, _make_stale, _rows
from tests.llm_support import execute

ROOT = Path(__file__).resolve().parents[2]
TIMEOUT = "ReadTimeoutError"


@pytest.fixture
def db(fresh_database: TestDatabase) -> TestDatabase:
    """已遷移、有兩個快照與一篇論文的資料庫：第一次匯出是 `2-1`。"""
    migrate(fresh_database)
    snapshots = publish_snapshots(fresh_database)
    database = Database(fresh_database.app_url, connect_timeout=5, pool_size=1)
    seed_papers(fresh_database, database, [PaperSpec("a", 1)], snapshots=snapshots)
    return fresh_database


@pytest.fixture
def database(db: TestDatabase) -> Database:
    return Database(db.app_url, connect_timeout=5, pool_size=2)


def publishing(*, keep: int = 100) -> DemoExportSetup:
    """開關開著的匯出設定；`keep` 預設大到不會清東西。"""
    return dataclasses.replace(demo_setup(), publish=True, keep=keep)


def run_export(
    database: Database,
    output: Path,
    run_id: Any,
    site: ScriptedSite,
    setup: DemoExportSetup,
    *,
    at: datetime = EXPORTED_AT,
) -> DemoExportResult | None:
    return run_demo_export(SYSTEM, database, setup, run_id, output, clock=lambda: at, site=site)


def publish(
    database: Database, output: Path, site: ScriptedSite, *, setup: DemoExportSetup | None = None
) -> str:
    """排入並做完一次匯出，回匯出編號。"""
    run = queue_demo_export(SYSTEM, database)
    result = run_export(database, output, run.id, site, setup or publishing())
    assert result is not None
    return result.export_id


def take_over(
    db: TestDatabase,
    database: Database,
    output: Path,
    run_id: Any,
    site: ScriptedSite,
    *,
    setup: DemoExportSetup | None = None,
    at: datetime = EXPORTED_AT,
) -> DemoExportResult | None:
    """6 小時後 sweep 補排，由（可能是另一個）行程接手。"""
    site.before = site.after = lambda *_args: None
    _make_stale(db)
    return run_export(database, output, run_id, site, setup or publishing(), at=at)


def publish_snapshot_3(db: TestDatabase) -> None:
    [(run,)] = execute(db, "INSERT INTO weekly_run (status) VALUES ('published') RETURNING id")
    execute(
        db,
        "INSERT INTO snapshot (number, weekly_run_id, status, as_of)"
        " VALUES (3, %s, 'published', now())",
        run,
    )


def local_export(output: Path) -> str:
    return str(json.loads(_files(output)[MANIFEST_FILE])["export_id"])


def site_export(site: ScriptedSite) -> str:
    """訪客現在看到哪一版；順便確認那一版是完整的：列的每個檔都在，大小與雜湊都對。"""
    manifest = json.loads(site.objects[DEMO_SITE_MANIFEST_KEY])
    for entry in manifest["files"]:
        content = site.objects[f"data/{entry['path']}"]
        assert (len(content), hashlib.sha256(content).hexdigest()) == (
            entry["size"],
            entry["sha256"],
        ), entry["path"]
    return str(manifest["export_id"])


def _last_row(db: TestDatabase) -> tuple[Any, ...]:
    return _rows(db)[-1]


# --- 正常的一次 ---------------------------------------------------------------------------------


def test_the_public_site_gets_exactly_the_local_files(
    db: TestDatabase, database: Database, tmp_path: Path
) -> None:
    site = ScriptedSite()
    held: list[tuple[bool, bool, int]] = []

    def look(_step: int, action: str, _key: str) -> None:
        if action == "write":
            held.append((_lock_is_held(tmp_path), *_publish_lock_and_transactions(db)))

    site.before = look

    assert publish(database, tmp_path, site) == "2-1"

    files = _files(tmp_path)
    assert site.objects == {f"data/{path}": content for path, content in files.items()}
    assert site.written[-1] == DEMO_SITE_MANIFEST_KEY
    # 每一次寫的時候都拿著兩把發佈鎖，而且只開著一個交易（讀資料的那個已經結束）。
    assert held == [(True, True, 1)] * len(files)
    assert _rows(db) == [(1, "succeeded", None)]
    # 存下的就是發佈的那一份，之後指回時用。
    assert execute(db, "SELECT manifest FROM demo_export") == [(files[MANIFEST_FILE],)]


def _publish_lock_and_transactions(db: TestDatabase) -> tuple[bool, int]:
    """（有沒有人拿著資料庫的發佈鎖, app 開著幾個交易）。"""
    with connect_admin(db.name) as admin:
        [(free,)] = admin.execute(
            "SELECT pg_try_advisory_xact_lock(%s)", (DEMO_PUBLISH_LOCK_KEY,)
        ).fetchall()
        [(open_transactions,)] = admin.execute(
            "SELECT count(*) FROM pg_stat_activity WHERE datname = current_database()"
            " AND pid <> pg_backend_pid() AND xact_start IS NOT NULL"
            " AND backend_type = 'client backend'"  # 不算資料庫自己的自動清理
        ).fetchall()
    return not free, int(open_transactions)


def test_the_switch_off_never_touches_the_site(
    db: TestDatabase, database: Database, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # 就算呼叫端給了儲存空間：匯出、清舊的版次、補記成功都不碰它。
    site = ScriptedSite()
    off = dataclasses.replace(demo_setup(), keep=1)

    publish(database, tmp_path, site, setup=off)
    publish(database, tmp_path, site, setup=off)
    _lose_success(monkeypatch)
    run = queue_demo_export(SYSTEM, database)
    with pytest.raises(DemoExportPublishedUnrecordedError):
        run_export(database, tmp_path, run.id, site, off)
    monkeypatch.undo()
    take_over(db, database, tmp_path, run.id, site, setup=off)

    assert site.site_calls == []
    assert _last_row(db) == (3, "succeeded", None)
    assert {path.partition("/")[0] for path in _files(tmp_path)} == {"2-3", MANIFEST_FILE}
    manifests = execute(db, "SELECT manifest IS NOT NULL FROM demo_export")
    assert manifests == [(True,)] * 3


def test_a_missing_site_manifest_is_a_first_publish(
    db: TestDatabase, database: Database, tmp_path: Path
) -> None:
    # 有人手動移掉公開站的 manifest：下一次匯出會重新上線（要下架得先關開關）。
    site = ScriptedSite()
    publish(database, tmp_path, site)
    del site.objects[DEMO_SITE_MANIFEST_KEY]

    publish(database, tmp_path, site)

    assert site_export(site) == "2-2"


# --- 開始之前先試讀一次 -------------------------------------------------------------------------


@pytest.mark.parametrize("error_type", [TIMEOUT, "AccessDenied", "NoSuchBucket"])
@pytest.mark.parametrize("status", ["queued", "running"])
def test_an_unreachable_store_leaves_everything_as_it_was(
    db: TestDatabase, database: Database, tmp_path: Path, error_type: str, status: str
) -> None:
    # sweep 補排的那一筆：狀態不變，儲存空間好了之後還接得回來；本機也什麼都沒寫。
    run = queue_demo_export(SYSTEM, database)
    if status == "running":
        execute(db, "UPDATE demo_export SET status = 'running', run_token = gen_random_uuid()")
        _make_stale(db)
    before = execute(db, "SELECT * FROM demo_export")
    site = ScriptedSite(before=fail_at(1, DemoSiteStoreError(error_type)))
    output = tmp_path / "out"

    with capture_logs() as logs, pytest.raises(DemoSiteUnavailableError) as caught:
        run_export(database, output, run.id, site, publishing())

    assert caught.value.error_type == error_type
    assert logs == [  # 不然日誌裡只看得到工作失敗，看不出是儲存空間的哪一種錯
        {
            "event": "讀不到示範站的儲存空間，這一次匯出還沒開始，之後再接手",
            "log_level": "error",
            "demo_export_id": str(run.id),
            "error_type": error_type,
        }
    ]
    assert site.steps == 1
    assert execute(db, "SELECT * FROM demo_export") == before
    assert not output.exists()
    assert take_over(db, database, output, run.id, site) is not None
    assert site_export(site) == "2-1"


# --- 每一個可能停下的時間點 ----------------------------------------------------------------------


def _killed() -> BaseException:
    return KeyboardInterrupt()


def _timed_out() -> BaseException:
    return DemoSiteStoreError(TIMEOUT)


@pytest.mark.parametrize(
    ("moment", "error"),
    [("before", _timed_out), ("after", _killed)],
    ids=["request-failed", "killed-after-it-landed"],
)
def test_stopping_at_every_step_and_taking_over(
    db: TestDatabase,
    database: Database,
    tmp_path: Path,
    moment: str,
    error: Callable[[], BaseException],
) -> None:
    """一次一次匯出，第 k 次在公開站的第 k 次操作停下，再由別的行程接手做完。

    總次數從一次正常的匯出數出來（不寫死），包含最前面的試讀與最後的清理。
    """
    site = ScriptedSite()
    old = publish(database, tmp_path, site)
    site.steps = 0
    old = publish(database, tmp_path, site)
    total = site.steps
    switch = site.site_calls[-total:].index(("write", DEMO_SITE_MANIFEST_KEY)) + 1
    seen: set[str] = set()

    for step in range(1, total + 1):
        site.steps = 0
        setattr(site, moment, fail_at(step, error()))
        run = queue_demo_export(SYSTEM, database)
        new = run.export_id
        stopped: BaseException | None = None
        try:
            run_export(database, tmp_path, run.id, site, publishing())
        except (DemoSiteUnavailableError, DemoSiteSyncPendingError, KeyboardInterrupt) as exc:
            stopped = exc
        [(status, stored)] = execute(
            db, "SELECT status, manifest IS NOT NULL FROM demo_export WHERE id = %s", run.id
        )
        seen.add(status)
        now = site_export(site)  # 訪客看到的一定是完整的一版

        if step == 1:  # 試讀：什麼都還沒做
            assert (status, now, local_export(tmp_path)) == ("queued", old, old)
        elif status == "succeeded":  # 清舊的版次：這一次已經成功
            assert (now, stored) == (new, True)
        else:
            # 記成功一定在公開站換好之後：沒換好的絕對不會是 succeeded。
            assert (status, stored) == ("running", False)
            assert local_export(tmp_path) == new
            landed = step > switch or (step == switch and moment == "after")
            assert now == (new if landed else old)
        if isinstance(stopped, DemoSiteSyncPendingError):
            assert stopped.unsure == (step >= switch)

        if status != "succeeded":
            assert take_over(db, database, tmp_path, run.id, site) is not None
        site.before = site.after = lambda *_args: None
        assert (site_export(site), local_export(tmp_path)) == (new, new)
        assert _last_row(db)[1:] == ("succeeded", None)
        old = new

    assert seen == {"queued", "running", "succeeded"}
    assert not list((tmp_path / PREVIEW_DIR).glob(".*"))


@pytest.mark.parametrize(
    ("moment", "error"),
    [("before", _timed_out), ("after", _killed)],
    ids=["request-failed", "killed-after-it-landed"],
)
def test_stopping_a_takeover_at_every_step_and_taking_over_again(
    db: TestDatabase,
    database: Database,
    tmp_path: Path,
    moment: str,
    error: Callable[[], BaseException],
) -> None:
    """傳到一半停下，接手的那一次在第 k 次操作又停下：公開站仍是完整的一版，第二次接手做得完。
    總次數從一次正常的接手數出來。"""
    site = ScriptedSite()
    old = publish(database, tmp_path, site)
    run_id = _stop_mid_upload(database, tmp_path, site, "2-2")
    site.steps = 0
    assert take_over(db, database, tmp_path, run_id, site) is not None
    total, old = site.steps, "2-2"
    # 換好 manifest、讀回來核對完才記成功：到那一步為止停下的一定還是執行中。
    checked = site.site_calls[-total:].index(("write", DEMO_SITE_MANIFEST_KEY)) + 2

    for step in range(1, total + 1):
        new = f"2-{step + 2}"
        run_id = _stop_mid_upload(database, tmp_path, site, new)
        _make_stale(db)
        site.steps = 0
        setattr(site, moment, fail_at(step, error()))
        with contextlib.suppress(
            DemoSiteUnavailableError, DemoSiteSyncPendingError, KeyboardInterrupt
        ):
            run_export(database, tmp_path, run_id, site, publishing())
        (_, status, reason) = _last_row(db)

        assert site.steps >= step  # 真的在第 k 次操作停過
        assert (status, reason) == ("running" if step <= checked else "succeeded", None)
        assert site_export(site) in (old, new)
        assert local_export(tmp_path) == new
        if status == "running":
            assert take_over(db, database, tmp_path, run_id, site) is not None
        site.before = site.after = lambda *_args: None
        assert (site_export(site), local_export(tmp_path)) == (new, new)
        assert _last_row(db)[1:] == ("succeeded", None)
        old = new

    assert checked < total  # 後面還有清理，兩種都掃到了


def test_a_lost_database_connection_stops_the_upload(
    db: TestDatabase, database: Database, tmp_path: Path
) -> None:
    # 資料庫斷線＝發佈鎖也掉了：下一個檔之前就停，不會和接手的行程同時寫。
    site = ScriptedSite()
    publish(database, tmp_path, site)
    written = len(site.written)

    def cut(_step: int, action: str, key: str) -> None:
        if (action, key) == ("write", "data/2-2/titles.json"):
            with connect_admin(db.name) as admin:
                admin.execute(
                    "SELECT pg_terminate_backend(pid) FROM pg_stat_activity"
                    " WHERE datname = current_database() AND pid <> pg_backend_pid()"
                )

    site.after = cut
    run = queue_demo_export(SYSTEM, database)

    with pytest.raises(DemoSiteSyncPendingError) as caught:
        run_export(database, tmp_path, run.id, site, publishing())

    assert not caught.value.unsure
    assert site.written[-1] == "data/2-2/titles.json"
    assert len(site.written) - written == caught.value.done
    assert site_export(site) == "2-1"
    assert _last_row(db) == (2, "running", None)
    assert take_over(db, database, tmp_path, run.id, site) is not None
    assert site_export(site) == "2-2"


def test_an_export_taken_over_mid_upload_stops_writing(
    db: TestDatabase, database: Database, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    site = ScriptedSite()
    publish(database, tmp_path, site)
    real = update_demo_export_if_owned

    def owned(connection: Any, demo_export_id: Any, token: Any) -> bool:
        if "data/2-2/titles.json" in site.objects:
            return False
        return bool(real(connection, demo_export_id, token))

    monkeypatch.setattr(service, "update_demo_export_if_owned", owned)
    run = queue_demo_export(SYSTEM, database)

    with pytest.raises(DemoSiteSyncPendingError) as caught:
        run_export(database, tmp_path, run.id, site, publishing())

    assert caught.value.error_type == "DemoExportTakenOverError"
    assert site.written[-1] == "data/2-2/titles.json"
    assert site_export(site) == "2-1"
    assert _last_row(db) == (2, "running", None)


# --- 本機換 manifest 的那一段 --------------------------------------------------------------------


@pytest.mark.parametrize("where", ["_check_in_place_after_switch", "_fsync_dir"])
def test_a_local_failure_after_the_local_switch_leaves_the_site_untouched(
    db: TestDatabase,
    database: Database,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    where: str,
) -> None:
    site = ScriptedSite()
    publish(database, tmp_path, site)
    calls = len(site.site_calls)
    real = getattr(service, where)

    def broken(*args: Any) -> None:
        if local_export(tmp_path) == "2-2":
            raise OSError(errno.EIO, "disk")
        real(*args)

    monkeypatch.setattr(service, where, broken)
    run = queue_demo_export(SYSTEM, database)

    with pytest.raises(DemoSiteSyncPendingError) as caught:
        run_export(database, tmp_path, run.id, site, publishing())

    assert (caught.value.error_type, caught.value.unsure) == ("OSError", False)
    assert site.site_calls[calls:] == [("read", DEMO_SITE_MANIFEST_KEY)]  # 只有開始前的試讀
    assert (local_export(tmp_path), site_export(site)) == ("2-2", "2-1")
    assert _last_row(db) == (2, "running", None)
    monkeypatch.undo()
    assert take_over(db, database, tmp_path, run.id, site) is not None
    assert site_export(site) == "2-2"


# 另一個行程做到一半直接消失（`kill -9`、主機重開）：來不及清理，也來不及記失敗。
_KILLED_EXPORT = """
import os, sys, uuid
from pathlib import Path
from radar.repo.db import Database
from radar.services import demo_export as service
from tests.demo_site_support import ScriptedSite
from tests.integration.test_demo_publish import publishing, run_export

url, output, run_id, where = sys.argv[1:]
setattr(service, where, lambda *_args: os._exit(9))
# 這一刻之前不可以寫公開站：寫了就用別的代碼結束，外面看得出來。
site = ScriptedSite(before=lambda _step, action, _key: action == "read" or os._exit(7))
database = Database(url, connect_timeout=5, pool_size=2)
run_export(database, Path(output), uuid.UUID(run_id), site, publishing())
"""


@pytest.mark.parametrize(
    ("where", "redone"),
    [("_rename_dir", True), ("_swap_manifest", False)],
    ids=["before-the-folder-is-in-place", "folder-in-place"],
)
def test_a_process_killed_before_the_local_switch(
    db: TestDatabase, database: Database, tmp_path: Path, where: str, redone: bool
) -> None:
    site = ScriptedSite()
    publish(database, tmp_path, site)
    run = queue_demo_export(SYSTEM, database)

    done = subprocess.run(
        [sys.executable, "-c", _KILLED_EXPORT, db.app_url, str(tmp_path), str(run.id), where],
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )

    assert done.returncode == 9, done.stderr
    assert (local_export(tmp_path), site_export(site)) == ("2-1", "2-1")
    assert _last_row(db) == (2, "running", None)
    assert len(_local_versions(tmp_path)) == 2  # 留下暫存目錄，或已經改好名的匯出目錄
    if redone:
        assert take_over(db, database, tmp_path, run.id, site) is not None
        assert (local_export(tmp_path), site_export(site)) == ("2-2", "2-2")
        assert _local_versions(tmp_path) == {"2-1", "2-2"}
    else:
        # 已經在的目錄不覆寫：記成失敗，下一次匯出照常。
        with pytest.raises(service.DemoExportError) as caught:
            take_over(db, database, tmp_path, run.id, site)
        assert caught.value.failure is DemoExportFailure.OUTPUT_EXISTS
        assert _last_row(db) == (2, "failed", "output_exists")
        assert (local_export(tmp_path), site_export(site)) == ("2-1", "2-1")
        assert publish(database, tmp_path, site) == "2-3"
        assert (site_export(site), _local_versions(tmp_path)) == ("2-3", {"2-1", "2-3"})


def test_an_interrupt_during_the_local_switch_is_finished_by_the_takeover(
    db: TestDatabase, database: Database, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # 換名已經成功、那一刻被中斷：本機是新的、公開站還沒開始傳。
    site = ScriptedSite()
    publish(database, tmp_path, site)
    real = service._replace_file

    def interrupted(*args: Any) -> None:
        real(*args)
        raise KeyboardInterrupt

    monkeypatch.setattr(service, "_replace_file", interrupted)
    run = queue_demo_export(SYSTEM, database)

    with pytest.raises(KeyboardInterrupt):
        run_export(database, tmp_path, run.id, site, publishing())

    assert (local_export(tmp_path), site_export(site)) == ("2-2", "2-1")
    assert _last_row(db) == (2, "running", None)
    monkeypatch.undo()
    assert take_over(db, database, tmp_path, run.id, site) is not None
    assert (site_export(site), _last_row(db)) == ("2-2", (2, "succeeded", None))


def test_a_failed_self_check_never_reaches_the_site(
    db: TestDatabase, database: Database, tmp_path: Path
) -> None:
    site = ScriptedSite()
    publish(database, tmp_path, site)
    calls, before = len(site.site_calls), dict(site.objects)
    setup = dataclasses.replace(publishing(), canaries=("Fake Paper 1",))
    run = queue_demo_export(SYSTEM, database)

    with pytest.raises(DemoExportCheckError):
        run_export(database, tmp_path, run.id, site, setup)

    assert site.site_calls[calls:] == [("read", DEMO_SITE_MANIFEST_KEY)]
    assert site.objects == before
    assert _last_row(db) == (2, "failed", "self_check_failed")


# --- 公開站傳完之後才失敗 ------------------------------------------------------------------------


def _lose_success(monkeypatch: pytest.MonkeyPatch) -> None:
    real = update_demo_export_finished

    def lost(connection: Any, demo_export_id: Any, **kwargs: Any) -> bool:
        if kwargs["failure"] is None:
            raise RuntimeError("connection lost")
        return bool(real(connection, demo_export_id, **kwargs))

    monkeypatch.setattr(service, "update_demo_export_finished", lost)


def test_success_not_recorded_after_the_site_switched_is_recorded_later(
    db: TestDatabase, database: Database, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    site = ScriptedSite()
    _lose_success(monkeypatch)
    run = queue_demo_export(SYSTEM, database)

    with pytest.raises(DemoExportPublishedUnrecordedError):
        run_export(database, tmp_path, run.id, site, publishing())

    assert (site_export(site), _last_row(db)) == ("2-1", (1, "running", None))
    monkeypatch.undo()
    written = list(site.written)

    assert take_over(db, database, tmp_path, run.id, site) is not None

    assert site.written == written  # 只補記，沒有再傳
    assert _last_row(db) == (1, "succeeded", None)
    assert execute(db, "SELECT manifest FROM demo_export") == [(_files(tmp_path)[MANIFEST_FILE],)]


def test_the_finish_time_is_after_the_public_site_was_switched(
    db: TestDatabase, database: Database, tmp_path: Path
) -> None:
    # 記成功的交易在傳檔之前就開始了：記交易開始的時間，「最近幾次」會照開始的順序排。
    switched: list[Any] = []

    def look(_step: int, action: str, key: str) -> None:
        if (action, key) == ("write", DEMO_SITE_MANIFEST_KEY):
            switched.extend(execute(db, "SELECT clock_timestamp()")[0])

    publish(database, tmp_path, ScriptedSite(after=look))

    [(finished,)] = execute(db, "SELECT finished_at FROM demo_export")
    assert switched[0] < finished


def test_a_failed_commit_after_the_site_switched_is_recorded_later(
    db: TestDatabase, database: Database, tmp_path: Path
) -> None:
    site = ScriptedSite()
    refused: list[bool] = []

    def refuse(_connection: Any) -> None:
        # 公開站換好之後的第一個 commit＝記成功的那一個。
        if DEMO_SITE_MANIFEST_KEY in site.objects and not refused:
            refused.append(True)
            raise psycopg.OperationalError("commit failed")

    run = queue_demo_export(SYSTEM, database)
    event.listen(database._engine, "commit", refuse)
    try:
        with pytest.raises(DemoExportPublishedUnrecordedError):
            run_export(database, tmp_path, run.id, site, publishing())
    finally:
        event.remove(database._engine, "commit", refuse)

    assert (site_export(site), _last_row(db)) == ("2-1", (1, "running", None))
    assert take_over(db, database, tmp_path, run.id, site) is not None
    assert _last_row(db) == (1, "succeeded", None)


# --- 再試也傳不上去的：記成失敗，下一次匯出照常 --------------------------------------------------


def _other_content(site: ScriptedSite, _output: Path) -> None:
    site.objects["data/2-2/home.json"] = b"someone else's file"


def _local_file_changed(site: ScriptedSite, output: Path) -> None:
    def change(_step: int, action: str, key: str) -> None:
        if (action, key) == ("write", "data/2-2/taxonomy.json"):
            (output / PREVIEW_DIR / "2-2" / "home.json").write_bytes(b"changed")

    site.after = change


@pytest.mark.parametrize(
    ("prepare", "failure"),
    [
        (_other_content, DemoExportFailure.PUBLISH_CONFLICT),
        (_local_file_changed, DemoExportFailure.PUBLISH_SOURCE_MISMATCH),
    ],
    ids=["other-content", "local-changed"],
)
def test_a_rejected_version_is_recorded_as_failed_and_the_next_export_works(
    db: TestDatabase,
    database: Database,
    tmp_path: Path,
    prepare: Callable[[ScriptedSite, Path], None],
    failure: DemoExportFailure,
) -> None:
    # 本機的 manifest 已經指著這一次、檔案也都完整，也不能當成已發佈：公開站沒有更新。
    site = ScriptedSite()
    publish(database, tmp_path, site)
    old = site.objects[DEMO_SITE_MANIFEST_KEY]
    prepare(site, tmp_path)
    run = queue_demo_export(SYSTEM, database)

    with pytest.raises(DemoSiteRejectedError) as caught:
        run_export(database, tmp_path, run.id, site, publishing())

    assert caught.value.failure is failure
    assert _last_row(db) == (2, "failed", failure.value)
    assert site.objects[DEMO_SITE_MANIFEST_KEY] == old
    assert (local_export(tmp_path), site_export(site)) == ("2-2", "2-1")
    # 本機指著的是失敗的那一筆：下一次匯出照常蓋過去，公開站跟著更新。
    site.after = lambda *_args: None
    assert publish(database, tmp_path, site) == "2-3"
    assert (local_export(tmp_path), site_export(site)) == ("2-3", "2-3")


def test_a_file_corrupted_on_the_way_is_checked_again_by_the_takeover(
    db: TestDatabase, database: Database, tmp_path: Path
) -> None:
    # 剛傳上去就讀回來不一樣：先當成這一次出錯，等接手。接手時還是不一樣，才記成失敗。
    site = ScriptedSite()
    publish(database, tmp_path, site)

    def corrupt(_step: int, action: str, key: str) -> None:
        if (action, key) == ("write", "data/2-2/home.json"):
            site.objects[key] = b"broken"

    site.after = corrupt
    run = queue_demo_export(SYSTEM, database)
    with pytest.raises(DemoSiteSyncPendingError) as caught:
        run_export(database, tmp_path, run.id, site, publishing())
    assert (caught.value.error_type, caught.value.unsure) == ("ReadBackMismatch", False)
    assert (site_export(site), _last_row(db)) == ("2-1", (2, "running", None))

    with pytest.raises(DemoSiteRejectedError) as rejected:
        take_over(db, database, tmp_path, run.id, site)

    assert rejected.value.failure is DemoExportFailure.PUBLISH_CONFLICT
    assert site.objects["data/2-2/home.json"] == b"broken"
    assert (site_export(site), _last_row(db)) == ("2-1", (2, "failed", "publish_conflict"))
    assert publish(database, tmp_path, site) == "2-3"
    assert site_export(site) == "2-3"


def test_an_unreadable_site_manifest_is_kept_until_someone_looks(
    db: TestDatabase, database: Database, tmp_path: Path
) -> None:
    site = ScriptedSite()
    publish(database, tmp_path, site)
    site.objects[DEMO_SITE_MANIFEST_KEY] = b'{"written_by":"another version"}'
    before = dict(site.objects)
    run = queue_demo_export(SYSTEM, database)

    with pytest.raises(DemoSiteRejectedError):
        run_export(database, tmp_path, run.id, site, publishing())

    assert site.objects == before
    assert _last_row(db) == (2, "failed", "site_manifest_unreadable")


def test_a_newer_public_site_is_not_replaced(
    db: TestDatabase, database: Database, tmp_path: Path
) -> None:
    # 資料庫還原成較舊的備份之後，新匯出的編號會比公開站的小：不蓋回舊的。
    site = ScriptedSite()
    for _ in range(2):
        publish(database, tmp_path, site)
    before = dict(site.objects)
    execute(db, "DELETE FROM demo_export")
    shutil.rmtree(tmp_path / PREVIEW_DIR)
    run = queue_demo_export(SYSTEM, database)
    assert run.export_id == "2-1"

    with pytest.raises(DemoSiteRejectedError):
        run_export(database, tmp_path, run.id, site, publishing())

    assert site.objects == before
    assert _last_row(db) == (1, "failed", "superseded")


@pytest.mark.parametrize("removed", [("home", "galaxy"), ("home", "galaxy", "cube")])
def test_an_old_format_export_waiting_for_a_takeover_is_not_uploaded(
    db: TestDatabase, database: Database, tmp_path: Path, removed: tuple[str, ...]
) -> None:
    # 換好本機之後停下、升版之後才被接手：那一批沒有經過現在的檢查，不能傳到公開站。
    site = ScriptedSite()
    publish(database, tmp_path, site)
    site.before = fail_at(site.steps + 2, DemoSiteStoreError(TIMEOUT))
    run = queue_demo_export(SYSTEM, database)
    with pytest.raises(DemoSiteSyncPendingError):
        run_export(database, tmp_path, run.id, site, publishing())
    path = tmp_path / PREVIEW_DIR / MANIFEST_FILE
    manifest = json.loads(path.read_bytes())
    gone = {f"2-2/{name}.json" for name in removed}
    manifest["files"] = [entry for entry in manifest["files"] if entry["path"] not in gone]
    path.write_text(json.dumps(manifest))
    written = list(site.written)

    with pytest.raises(DemoSiteRejectedError):
        take_over(db, database, tmp_path, run.id, site)

    assert site.written == written
    assert site_export(site) == "2-1"
    assert _last_row(db) == (2, "failed", "publish_old_format")
    assert publish(database, tmp_path, site) == "2-3"
    assert site_export(site) == "2-3"


# --- 跨兩次的情況 -------------------------------------------------------------------------------


def _stop_mid_upload(database: Database, output: Path, site: ScriptedSite, export_id: str) -> Any:
    """匯出到傳了幾個檔之後停下；回那一筆的 id。"""
    site.before = fail_on("write", f"data/{export_id}/titles.json", DemoSiteStoreError(TIMEOUT))
    run = queue_demo_export(SYSTEM, database)
    assert run.export_id == export_id
    with pytest.raises(DemoSiteSyncPendingError):
        run_export(database, output, run.id, site, publishing())
    site.before = lambda *_args: None
    assert f"data/{export_id}/taxonomy.json" in site.objects
    return run.id


@pytest.mark.parametrize(
    "added",
    [{"ids": ["P9000000001"]}, {"names": ["Example Open Press"]}, {"journals": [MISQ]}],
    ids=["publisher-id", "publisher-name", "journal"],
)
@pytest.mark.parametrize("finished_by", ["this-process", "another-process"])
def test_a_takeover_is_checked_with_the_current_exclusions(
    db: TestDatabase,
    database: Database,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    added: dict[str, list[str]],
    finished_by: str,
) -> None:
    # 停下到接手的幾個小時之間，出版社或期刊加進了排除清單：那一版還有它的完整內容，不能再傳。
    site = ScriptedSite()
    publish(database, tmp_path, site)
    run_id = _stop_mid_upload(database, tmp_path, site, "2-2")
    objects, calls = dict(site.objects), len(site.site_calls)
    setup = excluding(publishing(), **added)
    if finished_by == "another-process":
        # 接手時還看不到本機換好了，輪到自己要發佈時才發現別的行程已經換好。
        monkeypatch.setattr(service, "_recover", lambda *_args: None)

    with capture_logs() as logs, pytest.raises(DemoSiteRejectedError) as caught:
        take_over(db, database, tmp_path, run_id, site, setup=setup)

    assert caught.value.failure is DemoExportFailure.SELF_CHECK_FAILED
    assert "公開站" not in str(caught.value)  # 上一次可能已經換好，不說有沒有更新
    assert site.objects == objects
    assert site.site_calls[calls:] == [("read", DEMO_SITE_MANIFEST_KEY)]  # 只有開始前的試讀
    assert (site_export(site), _last_row(db)) == ("2-1", (2, "failed", "self_check_failed"))
    [failed] = [entry for entry in logs if entry["event"] == "示範站匯出失敗"]
    assert any("排除清單裡的出版社或期刊的論文" in problem for problem in failed["problems"])
    # 重新匯出一次就好：新的一版沒有那篇的完整內容。
    monkeypatch.undo()
    assert publish(database, tmp_path, site, setup=setup) == "2-3"
    assert site_export(site) == "2-3"
    summary = json.loads(site.objects[DEMO_SITE_MANIFEST_KEY])["summary"]
    assert (summary["paper_count"], summary["full_content_count"]) == (1, 0)


def test_a_takeover_with_the_switch_turned_off_only_looks_at_the_local_files(
    db: TestDatabase, database: Database, tmp_path: Path
) -> None:
    site = ScriptedSite()
    publish(database, tmp_path, site)
    run_id = _stop_mid_upload(database, tmp_path, site, "2-2")
    calls = len(site.site_calls)

    # 關著時照原本的規則補記，也不重新檢查（排除清單改了也一樣）。
    off = excluding(demo_setup(), journals=[MISQ])
    assert take_over(db, database, tmp_path, run_id, site, setup=off) is not None

    # 關著時的「成功」只代表本機：公開站停在原來那一版，再打開之後的下一次匯出才會更新。
    assert len(site.site_calls) == calls
    assert (site_export(site), _last_row(db)) == ("2-1", (2, "succeeded", None))
    publish(database, tmp_path, site)
    assert site_export(site) == "2-3"


def test_a_newer_export_published_while_an_older_one_waits(
    db: TestDatabase, database: Database, tmp_path: Path
) -> None:
    site = ScriptedSite()
    publish(database, tmp_path, site)
    run_id = _stop_mid_upload(database, tmp_path, site, "2-2")
    publish_snapshot_3(db)

    assert publish(database, tmp_path, site) == "3-1"
    with pytest.raises(service.DemoExportError) as caught:
        take_over(db, database, tmp_path, run_id, site)

    assert caught.value.failure is DemoExportFailure.SUPERSEDED
    assert (local_export(tmp_path), site_export(site)) == ("3-1", "3-1")
    # 沒傳完的那一版：還沒做完時不清；記成失敗之後，下一次成功時兩邊都清掉。
    assert _versions(site) == _local_versions(tmp_path) == {"2-1", "2-2", "3-1"}
    publish(database, tmp_path, site)
    assert _versions(site) == _local_versions(tmp_path) == {"2-1", "3-1", "3-2"}


def test_a_manifest_that_lands_late_still_points_to_complete_files(
    db: TestDatabase, database: Database, tmp_path: Path
) -> None:
    # 換公開站的 manifest 時逾時，那個寫入拖到更新的一版發佈、清完舊的之後才生效：公開站被換回去，
    # 但指到的檔都還在。
    site = ScriptedSite()
    publish(database, tmp_path, site)
    site.before = fail_on("write", DEMO_SITE_MANIFEST_KEY, DemoSiteStoreError(TIMEOUT))
    run = queue_demo_export(SYSTEM, database)
    with pytest.raises(DemoSiteSyncPendingError) as caught:
        run_export(database, tmp_path, run.id, site, publishing())
    assert caught.value.unsure
    site.before = lambda *_args: None
    late = _files(tmp_path)[MANIFEST_FILE]
    publish_snapshot_3(db)

    assert publish(database, tmp_path, site, setup=publishing(keep=1)) == "3-1"

    assert _versions(site) == _local_versions(tmp_path) == {"2-2", "3-1"}
    site.objects[DEMO_SITE_MANIFEST_KEY] = late
    assert site_export(site) == "2-2"  # 每個檔都在、內容都對
    # 接手時本機已經是新的一版，記成失敗；下一次成功時公開站換成新的，也清掉它。
    with pytest.raises(service.DemoExportError):
        take_over(db, database, tmp_path, run.id, site)
    assert publish(database, tmp_path, site, setup=publishing(keep=1)) == "3-2"
    assert site_export(site) == "3-2"
    assert _versions(site) == _local_versions(tmp_path) == {"3-2"}


@pytest.mark.parametrize("changed", [False, True], ids=["same-data", "changed-data"])
def test_a_takeover_after_the_local_folder_was_lost(
    db: TestDatabase, database: Database, tmp_path: Path, changed: bool
) -> None:
    # 換了主機、本機的資料夾不見了：接手時重新匯出同一個編號。內容一樣就接著傳，不一樣就不覆寫。
    site = ScriptedSite()
    publish(database, tmp_path, site)
    run_id = _stop_mid_upload(database, tmp_path, site, "2-2")
    shutil.rmtree(tmp_path / PREVIEW_DIR)
    if changed:
        site.objects["data/2-2/taxonomy.json"] = b"written from other data"

    if changed:
        with pytest.raises(DemoSiteRejectedError):
            take_over(db, database, tmp_path, run_id, site)
        assert (site_export(site), _last_row(db)) == ("2-1", (2, "failed", "publish_conflict"))
    else:
        assert take_over(db, database, tmp_path, run_id, site) is not None
        assert (site_export(site), _last_row(db)) == ("2-2", (2, "succeeded", None))


def test_a_takeover_after_the_manifest_landed_and_the_local_folder_was_lost(
    db: TestDatabase, database: Database, tmp_path: Path
) -> None:
    # 公開站其實已經換好、只是沒收到回應，之後本機的資料夾又不見了：重做的那一份匯出時間不同，和公開
    # 站上同一個編號的內容對不起來，不覆寫。
    site = ScriptedSite()
    publish(database, tmp_path, site)
    site.after = fail_on("write", DEMO_SITE_MANIFEST_KEY, DemoSiteStoreError(TIMEOUT))
    run = queue_demo_export(SYSTEM, database)
    with pytest.raises(DemoSiteSyncPendingError):
        run_export(database, tmp_path, run.id, site, publishing())
    shutil.rmtree(tmp_path / PREVIEW_DIR)
    before = dict(site.objects)

    with pytest.raises(DemoSiteRejectedError) as caught:
        take_over(db, database, tmp_path, run.id, site, at=EXPORTED_AT + timedelta(hours=7))

    assert caught.value.failure is DemoExportFailure.PUBLISH_CONFLICT
    assert "沒有更新" not in str(caught.value)
    assert site.objects == before
    assert (site_export(site), _last_row(db)) == ("2-2", (2, "failed", "publish_conflict"))
    assert publish(database, tmp_path, site) == "2-3"
    assert site_export(site) == "2-3"


def test_a_second_export_is_refused_at_once_while_the_first_is_uploading(
    db: TestDatabase, database: Database, tmp_path: Path
) -> None:
    # 傳檔的期間那一筆的列被還沒 commit 的交易改過：不能等它等到查詢逾時，要馬上說已經有一筆在做。
    site = ScriptedSite()
    other = Database(db.app_url, connect_timeout=5, pool_size=1)
    refused: list[str] = []

    def queue_another(_step: int, action: str, key: str) -> None:
        if (action, key) == ("write", "data/2-1/taxonomy.json"):
            try:
                queue_demo_export(SYSTEM, other)
            except Exception as exc:
                refused.append(type(exc).__name__)

    site.after = queue_another

    assert publish(database, tmp_path, site) == "2-1"

    assert refused == [DemoExportBusyError.__name__]
    assert _rows(db) == [(1, "succeeded", None)]


def test_two_snapshots_publish_one_after_the_other(
    db: TestDatabase, database: Database, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # 真的並行：快照 2 傳到一半時，快照 3 的匯出也要發佈。後到的等前一個傳完（不會被查詢逾時取消），
    # 兩次都成功，公開站停在新的那一版。
    site = ScriptedSite()
    waiting = threading.Event()
    real_try = Database.try_transaction_lock
    outcome: list[object] = []

    def try_lock(connection: Any, key: int) -> bool:
        got = real_try(connection, key)
        if not got:
            waiting.set()
        return got

    monkeypatch.setattr(Database, "try_transaction_lock", staticmethod(try_lock))

    def newer() -> None:
        try:
            other = Database(db.app_url, connect_timeout=5, pool_size=2)
            outcome.append(publish(other, tmp_path, site))
        except BaseException as exc:  # 交給主執行緒斷言
            outcome.append(exc)

    thread = threading.Thread(target=newer)

    def overlap(_step: int, action: str, key: str) -> None:
        if (action, key) == ("write", "data/2-1/taxonomy.json"):
            publish_snapshot_3(db)
            thread.start()
            assert waiting.wait(timeout=60)
            assert not any("3-1" in written for written in site.objects)

    site.before = overlap

    assert publish(database, tmp_path, site) == "2-1"
    thread.join(timeout=60)

    assert outcome == ["3-1"]
    manifests = [i for i, key in enumerate(site.written) if key == DEMO_SITE_MANIFEST_KEY]
    first_of_newer = next(i for i, key in enumerate(site.written) if "3-1" in key)
    assert manifests[0] < first_of_newer
    assert (local_export(tmp_path), site_export(site)) == ("3-1", "3-1")
    assert [row[1] for row in _rows(db)] == ["succeeded", "succeeded"]


@pytest.mark.parametrize("switch", ["on", "off"])
def test_waiting_longer_than_a_query_may_take_still_publishes(
    db: TestDatabase,
    database: Database,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    switch: str,
) -> None:
    # 別人（傳公開站，或 `--point-to` 讀完整版再檢查）拿著發佈鎖，比一句查詢最多能跑的時間還久：
    # 開關關著也要等得到，不能被查詢逾時取消。
    impatient = Database(db.app_url, connect_timeout=1, pool_size=2)  # 一句查詢最多 1 秒
    real_try = Database.try_transaction_lock
    started: list[float] = []
    run = queue_demo_export(SYSTEM, database)

    with connect_admin(db.name) as holder:
        holder.execute("SELECT pg_advisory_lock(%s)", (DEMO_PUBLISH_LOCK_KEY,))

        def try_lock(connection: Any, key: int) -> bool:
            started.append(time.monotonic())
            if started[-1] - started[0] > 1.5:
                holder.execute("SELECT pg_advisory_unlock_all()")
            return real_try(connection, key)

        monkeypatch.setattr(Database, "try_transaction_lock", staticmethod(try_lock))
        setup = publishing() if switch == "on" else demo_setup()
        result = run_export(impatient, tmp_path, run.id, ScriptedSite(), setup)

    assert result is not None
    assert started[-1] - started[0] > 1.5
    assert _rows(db) == [(1, "succeeded", None)]


def test_waiting_too_long_for_the_database_lock_writes_nothing(
    db: TestDatabase, database: Database, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(service, "DEMO_OUTPUT_LOCK_TIMEOUT_SECONDS", 0.2)
    site = ScriptedSite()
    run = queue_demo_export(SYSTEM, database)

    with Database(db.app_url, connect_timeout=5, pool_size=1).transaction() as other:
        Database.transaction_lock(other, DEMO_PUBLISH_LOCK_KEY)
        with pytest.raises(service.DemoExportError) as caught:
            run_export(database, tmp_path, run.id, site, publishing())

    assert caught.value.failure is DemoExportFailure.OUTPUT_BUSY
    assert site.written == []
    assert _files(tmp_path) == {}


# --- 保留最近幾次 -------------------------------------------------------------------------------


def _versions(site: ScriptedSite) -> set[str]:
    return {key.split("/")[1] for key in site.objects if key != DEMO_SITE_MANIFEST_KEY}


def _local_versions(output: Path) -> set[str]:
    return {path.name for path in (output / PREVIEW_DIR).iterdir()} - {MANIFEST_FILE}


def test_both_sides_keep_the_latest_successful_exports(
    db: TestDatabase, database: Database, tmp_path: Path
) -> None:
    site = ScriptedSite()
    keep_2 = publishing(keep=2)
    site.objects["data/readme.txt"] = b"not ours"
    (tmp_path / PREVIEW_DIR).mkdir()
    (tmp_path / PREVIEW_DIR / "notes").mkdir()
    for _ in range(3):
        publish(database, tmp_path, site, setup=keep_2)
    with pytest.raises(DemoExportCheckError):  # 失敗的不佔名額
        publish(
            database, tmp_path, site, setup=dataclasses.replace(keep_2, canaries=("Fake Paper 1",))
        )

    publish(database, tmp_path, site, setup=keep_2)

    assert _versions(site) == {"2-3", "2-5", "readme.txt"}
    assert _local_versions(tmp_path) == {"2-3", "2-5", "notes"}
    assert site_export(site) == local_export(tmp_path) == "2-5"


def test_the_latest_exports_are_ordered_by_when_they_finished(
    db: TestDatabase, database: Database
) -> None:
    # 不是比編號的字串（`2-10` 會排到 `2-9` 前面、`2-2` 排到 `2-10` 後面）；同一刻完成的比兩個整數。
    execute(
        db,
        "INSERT INTO demo_export (snapshot_id, sequence, status, failure_reason, finished_at)"
        " SELECT s.id, v.sequence, v.status, v.reason,"
        " timestamptz '2026-12-01 00:00+00' + v.hours * interval '1 hour'"
        " FROM snapshot AS s, (VALUES (2, 'succeeded', NULL, 9), (9, 'succeeded', NULL, 5),"
        " (10, 'succeeded', NULL, 5), (11, 'failed', 'error', 8), (12, 'succeeded', NULL, 1))"
        " AS v (sequence, status, reason, hours) WHERE s.number = 2",
    )

    with database.transaction() as connection:
        found = list_succeeded_demo_export_ids(SYSTEM, connection)

    assert found == ["2-2", "2-10", "2-9", "2-12"]


def _tamper_before_cleaning(change: Callable[[], None]) -> Hook:
    """這一次匯出換好公開站、記成功之後（清舊的版次會再讀一次 manifest），讀之前做 `change`。"""
    reads: list[int] = []

    def hook(step: int, action: str, key: str) -> None:
        if (action, key) == ("read", DEMO_SITE_MANIFEST_KEY):
            reads.append(step)
            if len(reads) == 5:  # 試讀、傳之前、換之前、換之後的讀回、清理
                change()

    return hook


@pytest.mark.parametrize("what", ["unreachable", "unreadable", "missing"])
def test_nothing_is_removed_when_the_site_manifest_cannot_be_understood(
    db: TestDatabase, database: Database, tmp_path: Path, what: str
) -> None:
    # 不知道訪客現在讀哪一版：兩邊都不清，也不影響這一次的成功。
    site = ScriptedSite()
    for _ in range(3):
        publish(database, tmp_path, site)

    def change() -> None:
        if what == "unreachable":
            raise DemoSiteStoreError(TIMEOUT)
        if what == "unreadable":
            site.objects[DEMO_SITE_MANIFEST_KEY] = b"not json"
        else:
            del site.objects[DEMO_SITE_MANIFEST_KEY]

    calls = len(site.site_calls)
    site.before = _tamper_before_cleaning(change)

    publish(database, tmp_path, site, setup=publishing(keep=1))

    everything = {"2-1", "2-2", "2-3", "2-4"}
    assert (_versions(site), _local_versions(tmp_path)) == (everything, everything)
    assert not any(action in ("list", "remove") for action, _ in site.site_calls[calls:])
    assert _last_row(db) == (4, "succeeded", None)


@pytest.mark.parametrize("side", ["local", "site-list", "site-remove"])
def test_a_failed_cleanup_does_not_undo_the_success(
    db: TestDatabase, database: Database, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, side: str
) -> None:
    site = ScriptedSite()
    for _ in range(2):
        publish(database, tmp_path, site)
    if side == "local":

        def broken(*_args: Any, **_kwargs: Any) -> None:
            raise OSError(errno.EIO, "disk")

        monkeypatch.setattr(service, "clean_up_local", broken)
    elif side == "site-list":
        site.before = fail_on("list", "", DemoSiteStoreError(TIMEOUT))
    else:
        site.before = fail_on("remove", "data/2-1/titles.json", DemoSiteStoreError(TIMEOUT))

    with capture_logs() as logs:
        assert publish(database, tmp_path, site, setup=publishing(keep=1)) == "2-3"

    failed = [(e["side"], e["error_type"]) for e in logs if "沒有清完" in e["event"]]
    everything = {"2-1", "2-2", "2-3"}
    if side == "local":
        assert failed == [("本機", "OSError")]
        # 一邊清不掉，另一邊照清。
        assert (_versions(site), _local_versions(tmp_path)) == ({"2-3"}, everything)
    else:
        assert failed == [("公開站", "DemoSiteStoreError")]
        assert (_versions(site), _local_versions(tmp_path)) == (everything, {"2-3"})
    assert (site_export(site), _last_row(db)) == ("2-3", (3, "succeeded", None))
    # 下一次成功時清完。
    monkeypatch.undo()
    site.before = lambda *_args: None
    publish(database, tmp_path, site, setup=publishing(keep=1))
    assert (_versions(site), _local_versions(tmp_path)) == ({"2-4"}, {"2-4"})


def test_an_interrupted_cleanup_keeps_the_success_and_is_finished_next_time(
    db: TestDatabase, database: Database, tmp_path: Path
) -> None:
    site = ScriptedSite()
    for _ in range(2):
        publish(database, tmp_path, site)
    site.before = fail_on("remove", "data/2-1/titles.json", KeyboardInterrupt())
    run = queue_demo_export(SYSTEM, database)

    with pytest.raises(KeyboardInterrupt):
        run_export(database, tmp_path, run.id, site, publishing(keep=1))

    assert (site_export(site), _last_row(db)) == ("2-3", (3, "succeeded", None))
    site.before = lambda *_args: None
    publish(database, tmp_path, site, setup=publishing(keep=1))
    assert (_versions(site), _local_versions(tmp_path)) == ({"2-4"}, {"2-4"})


def test_the_versions_both_sides_point_to_are_kept_on_both_sides(
    db: TestDatabase, database: Database, tmp_path: Path
) -> None:
    # 指回舊版停在一半：公開站是 2-1、本機是 2-2。兩邊都要留這兩版，只清沒有人指著的 2-3。
    site = ScriptedSite()
    for _ in range(4):
        publish(database, tmp_path, site)
    stored = execute(db, "SELECT manifest FROM demo_export ORDER BY sequence")
    [site.objects[DEMO_SITE_MANIFEST_KEY]] = stored[0]
    (tmp_path / PREVIEW_DIR / MANIFEST_FILE).write_bytes(stored[1][0])

    with service._open_output(tmp_path) as out:
        service._clean_up_old_exports(SYSTEM, database, out, site, keep=1)

    assert _versions(site) == _local_versions(tmp_path) == {"2-1", "2-2", "2-4"}


@pytest.mark.parametrize("lock", ["file", "database"])
def test_nothing_is_removed_while_someone_else_is_publishing(
    db: TestDatabase, database: Database, tmp_path: Path, lock: str
) -> None:
    site = ScriptedSite()
    for _ in range(2):
        publish(database, tmp_path, site)
    calls = len(site.site_calls)
    other = Database(db.app_url, connect_timeout=5, pool_size=1)

    with service._open_output(tmp_path) as out:
        if lock == "file":
            with demo_output_lock(tmp_path / PREVIEW_DIR):
                service._clean_up_old_exports(SYSTEM, database, out, site, keep=1)
        else:
            with other.transaction() as connection:
                Database.transaction_lock(connection, DEMO_PUBLISH_LOCK_KEY)
                service._clean_up_old_exports(SYSTEM, database, out, site, keep=1)

        assert len(site.site_calls) == calls
        assert _local_versions(tmp_path) == {"2-1", "2-2"}
        # 沒有人拿著時就清得掉（上面沒清是因為鎖，不是別的原因）。
        service._clean_up_old_exports(SYSTEM, database, out, site, keep=1)
    assert (_versions(site), _local_versions(tmp_path)) == ({"2-2"}, {"2-2"})


# --- worker 的工作 ------------------------------------------------------------------------------


def _worker_job(db: TestDatabase, output: Path) -> Callable[..., Any]:
    settings = Settings.model_validate(
        {"database_url": db.app_url, "demo_export_dir": str(output), "demo_publish": True}
    )
    parts = build_worker(settings, queue_pool_size=1, app_pool_size=2, heartbeat_urls={})
    worker_tasks.register_tasks(parts.job_app.app, parts, settings)
    job: Callable[..., Any] = parts.job_app.app.tasks[RUN_DEMO_EXPORT.name].func
    return job


def test_the_worker_job_publishes_too(
    db: TestDatabase, database: Database, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    site = ScriptedSite()
    monkeypatch.setattr(worker_tasks, "build_demo_site_store", lambda _settings: site)
    run = queue_demo_export(SYSTEM, database)

    _worker_job(db, tmp_path)(demo_export_id=run.id)

    assert (site_export(site), _rows(db)) == ("2-1", [(1, "succeeded", None)])


def test_incomplete_settings_in_the_worker_keep_the_waiting_export(
    db: TestDatabase, database: Database, tmp_path: Path
) -> None:
    # 傳到一半停下、設定又被改壞：不能記成失敗，不然補好設定之後沒有人會接著傳。
    site = ScriptedSite()
    publish(database, tmp_path, site)
    run_id = _stop_mid_upload(database, tmp_path, site, "2-2")
    _make_stale(db)
    before = execute(db, "SELECT * FROM demo_export ORDER BY sequence")

    with pytest.raises(ConfigError) as caught:
        _worker_job(db, tmp_path)(demo_export_id=run_id)

    assert "缺少環境變數 RADAR_DEMO_OBJECT_STORE_BUCKET" in caught.value.problems
    assert execute(db, "SELECT * FROM demo_export ORDER BY sequence") == before
    assert take_over(db, database, tmp_path, run_id, site) is not None
    assert site_export(site) == "2-2"
