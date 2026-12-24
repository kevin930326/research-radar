"""示範站匯出的三條路與 `demo-export` 心跳（`services/demo_schedule.py`、ADR-0086）：每週自動的
工作、`radar export-demo`、sweep 接手的工作，都對真的 PostgreSQL、真的檔案，公開站用記憶體裡的替身。

重點是**這一次真的完成發佈才送心跳**：該送而沒送會誤報，不該送而送了，Kevin 就不知道公開站停住了。
傳檔本身的失敗時間點在 `test_demo_publish.py`。
"""

import dataclasses
import logging
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager, nullcontext
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, ClassVar

import pytest
from sqlalchemy import text
from structlog.testing import capture_logs
from typer.testing import CliRunner, Result

import radar.entrypoints.cli.demo_export as cli_module
import radar.entrypoints.worker.tasks as worker_tasks
from radar.config import ConfigError
from radar.domain.demo_site import DEMO_SITE_MANIFEST_KEY, DemoSiteStoreError
from radar.domain.jobs import RUN_DEMO_EXPORT, WEEKLY_DEMO_EXPORT, JobSpec
from radar.domain.settings import Settings
from radar.entrypoints.bootstrap import build_demo_site_store, build_worker
from radar.entrypoints.cli import app
from radar.entrypoints.worker.tasks import DemoExportJobError
from radar.repo.db import Database
from radar.repo.demo_exports import update_demo_export_finished, update_demo_export_if_owned
from radar.services import demo_export as service
from radar.services.demo_export import queue_demo_export
from radar.services.demo_schedule import weekly_demo_export
from tests.database import TestDatabase, migrate
from tests.demo_export_support import (
    EXPORTED_AT,
    PaperSpec,
    demo_setup,
    publish_snapshots,
    seed_papers,
)
from tests.demo_site_support import ScriptedSite, fail_at, fail_on, site_version
from tests.integration.test_demo_export import SYSTEM, _make_stale, _rows
from tests.integration.test_demo_publish import local_export, publish_snapshot_3, site_export
from tests.llm_support import execute

ROOT = Path(__file__).resolve().parents[2]
TIMEOUT = "ReadTimeoutError"
HEARTBEAT = "demo-export"
# 公開站的設定要填滿才過得了檢查；儲存空間本身換成替身，不會真的連。
SITE_ENV = {
    "RADAR_DEMO_OBJECT_STORE_ENDPOINT_URL": "https://hidden.example.org",
    "RADAR_DEMO_OBJECT_STORE_REGION": "auto",
    "RADAR_DEMO_OBJECT_STORE_BUCKET": "test-public-bucket",
    "RADAR_DEMO_OBJECT_STORE_ACCESS_KEY_ID": "test-access-key",
    "RADAR_DEMO_OBJECT_STORE_SECRET_ACCESS_KEY": "test-secret-key",
}


@pytest.fixture
def db(fresh_database: TestDatabase) -> TestDatabase:
    """已遷移、有兩個快照與一篇論文的資料庫：第一次匯出是 `2-1`。"""
    migrate(fresh_database)
    snapshots = publish_snapshots(fresh_database)
    database = Database(fresh_database.app_url, connect_timeout=5, pool_size=1)
    seed_papers(fresh_database, database, [PaperSpec("a", 1)], snapshots=snapshots)
    return fresh_database


class Paths:
    """三條路，接到同一個資料庫、匯出資料夾、公開站的替身。

    `sent` 是送了哪些心跳：（檢查名稱, 送的那一刻那一筆的狀態, 那一刻看得到哪一版）。開關開著時看
    公開站，關著時看本機。
    """

    def __init__(self, db: TestDatabase, output: Path, *, publish: bool = True) -> None:
        self.db = db
        self.output = output
        self.publish = publish
        self.site = ScriptedSite()
        self.sent: list[tuple[str, str, str]] = []

    def beat(self, check: str) -> None:
        try:
            shown = site_export(self.site) if self.publish else local_export(self.output)
        except KeyError:  # 還沒有任何一版：照樣記下來，由測試的斷言抓出多送的
            shown = ""
        rows = _rows(self.db)
        self.sent.append((check, rows[-1][1] if rows else "", shown))

    def _run(self, spec: JobSpec, **ids: Any) -> None:
        settings = Settings.model_validate(
            {
                "database_url": self.db.app_url,
                "demo_export_dir": str(self.output),
                "demo_publish": self.publish,
            }
        )
        parts = build_worker(settings, queue_pool_size=1, app_pool_size=2, heartbeat_urls={})
        object.__setattr__(parts, "send_heartbeat", self.beat)
        worker_tasks.register_tasks(parts.job_app.app, parts, settings)
        parts.job_app.app.tasks[spec.name].func(**ids)

    def weekly(self) -> None:
        self._run(WEEKLY_DEMO_EXPORT)

    def take_over(self, *, stale: bool = True) -> None:
        """sweep 補排最後那一筆（`stale`：先假裝已經停了 6 小時以上）。"""
        if stale:
            _make_stale(self.db)
        [(run_id,)] = execute(
            self.db, "SELECT id FROM demo_export ORDER BY created_at DESC LIMIT 1"
        )
        self._run(RUN_DEMO_EXPORT, demo_export_id=run_id)

    def cli(self, *args: str, **extra: str) -> Result:
        env = {
            "DATABASE_URL": self.db.app_url,
            "RADAR_DEMO_EXPORT_DIR": str(self.output),
            "RADAR_DEMO_PUBLISH": "true" if self.publish else "false",
            **SITE_ENV,
            **extra,
        }
        # 指令會設定日誌：結束後把 root logger 的 handler 換回原本的（見 test_coverage_cli）。
        root = logging.getLogger()
        before = list(root.handlers)
        try:
            return CliRunner().invoke(app, ["export-demo", *args], env=env)
        finally:
            root.handlers[:] = before

    def try_weekly(self) -> str | None:
        """每週的工作失敗時回錯誤類別，正常結束回 None。"""
        try:
            self.weekly()
        except DemoExportJobError as exc:
            return exc.error_type
        return None


@pytest.fixture
def paths(
    db: TestDatabase, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Callable[..., Paths]:
    def build(**options: Any) -> Paths:
        built = Paths(db, tmp_path / "out", **options)
        monkeypatch.setenv("RADAR_CONFIG_DIR", str(ROOT / "config"))
        for module in (worker_tasks, cli_module):
            monkeypatch.setattr(module, "build_demo_site_store", lambda _settings: built.site)
        monkeypatch.setattr(cli_module, "build_heartbeat", lambda _settings, _urls: built.beat)
        return built

    return build


def _waiting_export(db: TestDatabase) -> None:
    """留下一筆排隊中、還沒有人做的匯出。"""
    queue_demo_export(SYSTEM, Database(db.app_url, connect_timeout=5, pool_size=1))


# --- 送：這一次自己做完 --------------------------------------------------------------------------


@pytest.mark.parametrize("publish", [True, False], ids=["on", "off"])
@pytest.mark.parametrize("path", ["weekly", "cli", "takeover"])
def test_a_finished_export_sends_the_heartbeat_once(
    db: TestDatabase, paths: Callable[..., Paths], path: str, publish: bool
) -> None:
    run = paths(publish=publish)

    if path == "weekly":
        run.weekly()
    elif path == "cli":
        result = run.cli()
        assert result.exit_code == 0, result.output
    else:
        _waiting_export(db)
        run.take_over()

    # 送的那一刻：已經記成功，而且讀者看得到新的一版。
    assert run.sent == [(HEARTBEAT, "succeeded", "2-1")]
    assert _rows(db) == [(1, "succeeded", None)]
    assert bool(run.site.site_calls) == publish  # 關著時完全不碰公開站


def test_the_weekly_job_exports_the_same_snapshot_again(
    db: TestDatabase, paths: Callable[..., Paths]
) -> None:
    # 這一週沒有新的快照也照做：晚到的 AI 結果會被帶上，心跳照送。
    run = paths()
    run.weekly()
    run.weekly()

    assert [shown for _, _, shown in run.sent] == ["2-1", "2-2"]


# --- 送：接手停住的那一筆，做完才送 --------------------------------------------------------------


def _stop_uploading(run: Paths, _context: pytest.MonkeyPatch) -> None:
    run.site.before = fail_on("write", "data/2-1/titles.json", DemoSiteStoreError(TIMEOUT))


def _lose_the_answer(run: Paths, _context: pytest.MonkeyPatch) -> None:
    # 公開站其實已經換好，但不知道：接手時讀回來才知道，只補記。
    run.site.after = fail_on("write", DEMO_SITE_MANIFEST_KEY, DemoSiteStoreError(TIMEOUT))


def _lose_the_record(_run: Paths, context: pytest.MonkeyPatch) -> None:
    def lost(connection: Any, demo_export_id: Any, **kwargs: Any) -> bool:
        if kwargs["failure"] is None:
            raise RuntimeError("connection lost")
        return update_demo_export_finished(connection, demo_export_id, **kwargs)

    context.setattr(service, "update_demo_export_finished", lost)


@pytest.mark.parametrize(
    ("publish", "stop", "error"),
    [
        (True, _stop_uploading, "DemoSiteSyncPendingError"),
        (True, _lose_the_answer, "DemoSiteSyncPendingError"),
        (True, _lose_the_record, "DemoExportPublishedUnrecordedError"),
        (False, _lose_the_record, "DemoExportPublishedUnrecordedError"),
    ],
    ids=["mid-upload", "manifest-answer-lost", "not-recorded", "not-recorded-switch-off"],
)
@pytest.mark.parametrize("path", ["weekly", "cli"])
def test_an_unfinished_export_sends_only_after_the_takeover(
    db: TestDatabase,
    paths: Callable[..., Paths],
    path: str,
    publish: bool,
    stop: Callable[[Paths, pytest.MonkeyPatch], None],
    error: str,
) -> None:
    run = paths(publish=publish)
    with pytest.MonkeyPatch.context() as context:
        stop(run, context)
        if path == "weekly":
            assert run.try_weekly() == error
        else:
            assert run.cli().exit_code == 1
    assert (run.sent, _rows(db)) == ([], [(1, "running", None)])
    run.site.before = run.site.after = lambda *_args: None

    run.take_over()

    assert run.sent == [(HEARTBEAT, "succeeded", "2-1")]


# --- 不送：不是這一次完成的 -----------------------------------------------------------------------


@contextmanager
def _row_being_changed(db: TestDatabase) -> Iterator[None]:
    """像正在傳公開站的那一次：它那一列被還沒 commit 的交易改過。"""
    database = Database(db.app_url, connect_timeout=5, pool_size=1)
    with database.transaction() as connection:
        connection.execute(text("UPDATE demo_export SET updated_at = now()"))
        yield


@pytest.mark.parametrize("status", ["queued", "running", "uploading"])
@pytest.mark.parametrize("path", ["weekly", "cli"])
def test_an_export_already_in_progress_sends_nothing(
    db: TestDatabase, paths: Callable[..., Paths], path: str, status: str
) -> None:
    # 也是 worker 做到一半被砍、sweep 把每週的工作重新排一次時的樣子。
    run = paths()
    _waiting_export(db)
    if status != "queued":
        execute(db, "UPDATE demo_export SET status = 'running', run_token = gen_random_uuid()")
    with _row_being_changed(db) if status == "uploading" else nullcontext():
        if path == "weekly":
            with capture_logs() as logs:
                run.weekly()  # 正常結束：真正在做的那一筆會自己送
            [log] = [entry for entry in logs if entry["log_level"] == "warning"]
            assert "最新的快照已經有一筆匯出在進行" in log["event"]
            assert "不送心跳" in log["event"]
        else:
            result = run.cli()
            assert result.exit_code == 1
            assert "已經有一筆排隊中或執行中的匯出" in result.output

    assert (run.sent, _rows(db)) == (
        [],
        [(1, "queued" if status == "queued" else "running", None)],
    )
    assert run.site.written == []


def test_a_takeover_of_an_export_still_being_done_sends_nothing(
    db: TestDatabase, paths: Callable[..., Paths]
) -> None:
    run = paths()
    _waiting_export(db)
    execute(db, "UPDATE demo_export SET status = 'running', run_token = gen_random_uuid()")

    run.take_over(stale=False)

    assert (run.sent, _rows(db)) == ([], [(1, "running", None)])


@pytest.mark.parametrize("path", ["weekly", "cli"])
def test_an_export_replaced_by_a_newer_one_sends_nothing(
    db: TestDatabase, paths: Callable[..., Paths], path: str
) -> None:
    run = paths()
    newer = site_version("9-9")
    run.site.objects[DEMO_SITE_MANIFEST_KEY] = newer.content

    if path == "weekly":
        assert run.try_weekly() == "DemoSiteRejectedError"
    else:
        assert run.cli().exit_code == 1

    assert (run.sent, _rows(db)) == ([], [(1, "failed", "superseded")])
    assert run.site.objects == {DEMO_SITE_MANIFEST_KEY: newer.content}


@pytest.mark.parametrize("path", ["weekly", "cli"])
def test_an_export_taken_over_by_someone_else_sends_nothing(
    db: TestDatabase, paths: Callable[..., Paths], monkeypatch: pytest.MonkeyPatch, path: str
) -> None:
    run = paths()

    def owned(connection: Any, demo_export_id: Any, token: Any) -> bool:
        if "data/2-1/titles.json" in run.site.objects:
            return False
        return update_demo_export_if_owned(connection, demo_export_id, token)

    monkeypatch.setattr(service, "update_demo_export_if_owned", owned)

    if path == "weekly":
        assert run.try_weekly() == "DemoSiteSyncPendingError"
    else:
        assert run.cli().exit_code == 1

    assert run.sent == []
    assert DEMO_SITE_MANIFEST_KEY not in run.site.objects


# --- 不送：沒做成 --------------------------------------------------------------------------------


@pytest.mark.parametrize("publish", [True, False], ids=["on", "off"])
@pytest.mark.parametrize("path", ["weekly", "cli", "takeover"])
def test_a_failed_self_check_sends_nothing(
    db: TestDatabase,
    paths: Callable[..., Paths],
    monkeypatch: pytest.MonkeyPatch,
    path: str,
    publish: bool,
) -> None:
    run = paths(publish=publish)
    monkeypatch.setattr(service, "check_demo_files", lambda *_a, **_k: ["test problem"])

    if path == "weekly":
        assert run.try_weekly() == "DemoExportCheckError"
    elif path == "cli":
        assert run.cli().exit_code == 1
    else:
        _waiting_export(db)
        with pytest.raises(DemoExportJobError):
            run.take_over()

    assert (run.sent, _rows(db)) == ([], [(1, "failed", "self_check_failed")])
    assert run.site.written == []


def test_a_takeover_that_fails_the_new_check_sends_nothing(
    db: TestDatabase, paths: Callable[..., Paths], monkeypatch: pytest.MonkeyPatch
) -> None:
    # 傳到一半停下，之後排除清單改了：那一版不再傳，也沒有完成發佈。
    run = paths()
    _stop_uploading(run, monkeypatch)
    assert run.try_weekly() == "DemoSiteSyncPendingError"
    run.site.before = lambda *_args: None
    written = list(run.site.written)
    with monkeypatch.context() as context:
        context.setattr(service, "recheck_demo_version", lambda *_a, **_k: ["test problem"])

        with pytest.raises(DemoExportJobError):
            run.take_over()

    assert (run.sent, _rows(db)) == ([], [(1, "failed", "self_check_failed")])
    assert run.site.written == written
    run.weekly()
    assert run.sent == [(HEARTBEAT, "succeeded", "2-2")]


@pytest.mark.parametrize("path", ["weekly", "cli", "takeover"])
def test_an_incomplete_store_setting_sends_nothing(
    db: TestDatabase, paths: Callable[..., Paths], monkeypatch: pytest.MonkeyPatch, path: str
) -> None:
    run = paths()
    left: list[Any] = []
    monkeypatch.setattr(worker_tasks, "build_demo_site_store", build_demo_site_store)
    monkeypatch.setattr(cli_module, "build_demo_site_store", build_demo_site_store)

    if path == "cli":
        result = run.cli(RADAR_DEMO_OBJECT_STORE_BUCKET="")
        assert result.exit_code == 1
        assert "缺少環境變數 RADAR_DEMO_OBJECT_STORE_BUCKET" in result.output
    elif path == "weekly":
        with pytest.raises(ConfigError):
            run.weekly()
    else:
        _waiting_export(db)
        with pytest.raises(ConfigError):
            run.take_over()
        left = [(1, "queued", None)]

    assert (run.sent, _rows(db)) == ([], left)


@pytest.mark.parametrize("error_type", [TIMEOUT, "AccessDenied"])
def test_an_unreachable_store_fails_the_weekly_job_without_a_new_export(
    db: TestDatabase, paths: Callable[..., Paths], error_type: str
) -> None:
    run = paths()
    run.site.before = fail_at(1, DemoSiteStoreError(error_type))

    with capture_logs() as logs:
        assert run.try_weekly() == "DemoSiteUnavailableError"

    [log] = [entry for entry in logs if entry["log_level"] == "error"]
    assert "讀不到示範站的儲存空間" in log["event"]
    assert "沒有新增匯出、不送心跳" in log["event"]
    assert log["error_type"] == error_type
    assert (run.sent, _rows(db), run.site.steps) == ([], [], 1)
    assert not run.output.exists()
    # 修好之後下一次照常。
    run.site.before = lambda *_args: None
    run.weekly()
    assert run.sent == [(HEARTBEAT, "succeeded", "2-1")]


def test_an_unreachable_store_sends_nothing_from_the_command_or_the_takeover(
    db: TestDatabase, paths: Callable[..., Paths]
) -> None:
    run = paths()
    run.site.before = fail_at(1, DemoSiteStoreError(TIMEOUT))
    assert run.cli().exit_code == 1
    assert _rows(db) == []

    _waiting_export(db)
    run.site.before = fail_at(2, DemoSiteStoreError(TIMEOUT))
    with pytest.raises(DemoExportJobError):
        run.take_over()

    assert (run.sent, _rows(db)) == ([], [(1, "queued", None)])


@pytest.mark.parametrize("path", ["weekly", "cli"])
def test_a_store_that_goes_away_right_after_queueing_leaves_the_export_waiting(
    db: TestDatabase, paths: Callable[..., Paths], path: str
) -> None:
    # 新增之前試讀得到、輪到自己開始做時又讀不到：那一筆已經排入，留給 sweep 接手。
    run = paths()
    run.site.before = fail_at(2, DemoSiteStoreError(TIMEOUT))

    if path == "weekly":
        assert run.try_weekly() == "DemoSiteUnavailableError"
    else:
        result = run.cli()
        assert result.exit_code == 1
        assert "已經排入，1 小時後由 worker 接手" in result.output

    assert (run.sent, _rows(db)) == ([], [(1, "queued", None)])
    assert run.site.written == []
    run.site.before = lambda *_args: None
    run.take_over()
    assert run.sent == [(HEARTBEAT, "succeeded", "2-1")]


def test_the_weekly_export_follows_the_switch_not_the_store_it_was_given(
    db: TestDatabase, tmp_path: Path
) -> None:
    # 和 `run_demo_export` 同一個規則。現在的入口不會傳錯，守的是這個函式自己。
    database = Database(db.app_url, connect_timeout=5, pool_size=2)
    site = ScriptedSite()
    sent: list[str] = []

    def weekly(*, publish: bool, given: ScriptedSite | None) -> None:
        weekly_demo_export(
            SYSTEM,
            database,
            dataclasses.replace(demo_setup(), publish=publish),
            tmp_path,
            clock=lambda: EXPORTED_AT,
            send_heartbeat=sent.append,
            site=given,
        )

    with pytest.raises(ValueError, match="沒有示範站的儲存空間"):
        weekly(publish=True, given=None)
    assert (_rows(db), sent) == ([], [])  # 在新增那一筆之前就停下

    weekly(publish=False, given=site)
    assert site.site_calls == []
    assert (_rows(db), sent) == ([(1, "succeeded", None)], [HEARTBEAT])


@pytest.mark.parametrize("path", ["weekly", "cli"])
def test_no_published_snapshot_sends_nothing(
    db: TestDatabase, paths: Callable[..., Paths], path: str
) -> None:
    run = paths()
    execute(db, "UPDATE snapshot SET status = 'building', as_of = NULL")

    if path == "weekly":
        with capture_logs() as logs:
            run.weekly()
        [log] = [entry for entry in logs if entry["log_level"] == "warning"]
        assert log["event"] == "每週發佈示範站：還沒有已發佈的快照，沒有匯出、不送心跳"
    else:
        assert run.cli().exit_code == 1

    assert (run.sent, _rows(db)) == ([], [])


# --- 不送：指回之前的一版 -----------------------------------------------------------------------


def test_pointing_back_sends_nothing_and_the_next_week_publishes_again(
    db: TestDatabase, paths: Callable[..., Paths]
) -> None:
    run = paths()
    run.weekly()
    run.weekly()
    run.sent.clear()

    result = run.cli("--point-to", "2-1")

    assert result.exit_code == 0, result.output
    assert (site_export(run.site), run.sent) == ("2-1", [])
    # 開關還開著：下一次每週匯出會換成新的一版（指令也這樣提醒）。
    publish_snapshot_3(db)
    run.weekly()
    assert run.sent == [(HEARTBEAT, "succeeded", "3-1")]


# --- 指令的心跳：真的送 HTTP ----------------------------------------------------------------------


class _Recorder(BaseHTTPRequestHandler):
    paths: ClassVar[list[str]] = []
    status: ClassVar[int] = 200

    def do_GET(self) -> None:
        type(self).paths.append(self.path)
        self.send_response(type(self).status)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def log_message(self, *_args: object) -> None:
        pass  # 不印到 stderr


@pytest.fixture
def monitor() -> Iterator[tuple[str, type[_Recorder]]]:
    """本機的監看服務替身：（網址, 收到的請求）。"""
    handler = type("Recorder", (_Recorder,), {"paths": []})
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{httpd.server_address[1]}/ping/test-demo", handler
    finally:
        httpd.shutdown()
        httpd.server_close()


def _cli_with_real_heartbeat(db: TestDatabase, output: Path, **env: str) -> Result:
    return Paths(db, output, publish=False).cli(
        RADAR_CONFIG_DIR=str(ROOT / "config"), RADAR_HEARTBEAT_ATTEMPTS="1", **env
    )


@pytest.mark.parametrize("status", [200, 500])
def test_the_command_pings_its_own_url_and_a_failed_ping_changes_nothing(
    db: TestDatabase, tmp_path: Path, monitor: tuple[str, type[_Recorder]], status: int
) -> None:
    url, handler = monitor
    handler.status = status

    result = _cli_with_real_heartbeat(db, tmp_path, RADAR_HEARTBEAT_URL_DEMO_EXPORT=url)

    assert handler.paths == ["/ping/test-demo"]
    assert result.exit_code == 0, result.output
    assert "示範站匯出完成：2-1" in result.output
    assert ("心跳送出失敗" in result.output) == (status != 200)
    assert "/ping/test-demo" not in result.output  # 網址本身就是通行證
    assert _rows(db) == [(1, "succeeded", None)]


def test_the_command_without_a_heartbeat_url_only_warns(db: TestDatabase, tmp_path: Path) -> None:
    result = _cli_with_real_heartbeat(db, tmp_path, RADAR_HEARTBEAT_URL_DEMO_EXPORT="")

    assert result.exit_code == 0, result.output
    assert "示範站匯出完成：2-1" in result.output
    assert '"check": "demo-export"' in result.output
    assert '"level": "warning"' in result.output
    assert _rows(db) == [(1, "succeeded", None)]
