"""worker 的每晚備份工作 `backup_database`（ADR-0073、ADR-0051）對真的 PostgreSQL（radar-ci）。

- 做的是 `radar backup` 的預設模式（含成員資料）；上傳完成才送 `backup` 心跳，任何失敗都不送；
- 沒設 age 公鑰時不備份、不送心跳；其他錯誤只留錯誤類別、不串原例外（訊息可能帶端點網址）；
- 工作層不重試，排在 maintenance 佇列、帶 `backup` 這把鎖：兩次備份不會同時跑；
- sweep：worker 不在了而停在「執行中」的備份改成 failed、不重排（同一輪別的卡住工作照常重排，備份的
  鎖也放掉）；worker 還在報到的備份不動。

外部工具（pg_dump、age、物件儲存）換成替身，本機也跑得到；不跑 Procrastinate worker、不連真的
心跳網址或物件儲存。
"""

import io
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from io import Reader

import psycopg
import pytest

import radar.entrypoints.worker.tasks as worker_tasks
from radar.adapters.fake import FakeHeartbeat
from radar.adapters.fake.jobs import FakeJobQueue
from radar.adapters.fake.object_store import FakeObjectStore
from radar.adapters.jobs import create_job_app, defer_job, retry_stalled_jobs
from radar.config import ConfigError
from radar.domain.backup import BackupToolError, DumpRequest
from radar.domain.jobs import BACKUP_DATABASE, SWEEP
from radar.entrypoints.bootstrap import WorkerParts
from radar.entrypoints.worker.tasks import AdapterSetupError, BackupJobError
from tests.backup_support import seed_source
from tests.database import TestDatabase, migrate
from tests.integration.test_llm_batch_tasks import _parts, _task

RECIPIENT = "age1" + "q" * 58
FAKE_DUMP = b"PGDMP-fake-dump-bytes"
# 假的端點網址：錯誤訊息裡有它，用來確認工作丟出的錯誤沒有帶出原本的訊息。
LEAKY_MESSAGE = "Invalid endpoint: https://test-endpoint.example/leak"


@pytest.fixture
def db(fresh_database: TestDatabase) -> TestDatabase:
    migrate(fresh_database)
    return fresh_database


class _Stream:
    def __init__(self, data: bytes, *, fail_at_end: bool) -> None:
        self._data = io.BytesIO(data)
        self._fail_at_end = fail_at_end
        self.delivered = 0

    def read(self, size: int = -1, /) -> bytes:
        chunk = self._data.read(size)
        self.delivered += len(chunk)
        # 資料全部交出去之後、讀到結尾那一次才失敗（像 pg_dump 輸出完才以非 0 結束）。
        if self._fail_at_end and not chunk:
            raise BackupToolError("pg_dump", "失敗（退出碼 1）")
        return chunk


class _FakeDump:
    """`start_dump` 的替身：記下請求，回「清單＋假傾印」的串流。

    `fail_at_end` 時讀到結尾才失敗（像 pg_dump 最後才以非 0 結束）。
    """

    def __init__(self, *, fail_at_end: bool = False) -> None:
        self.fail_at_end = fail_at_end
        self.requests: list[DumpRequest] = []
        self.streams: list[_Stream] = []

    @contextmanager
    def __call__(self, request: DumpRequest) -> Iterator[Reader[bytes]]:
        self.requests.append(request)
        stream = _Stream(request.header + FAKE_DUMP, fail_at_end=self.fail_at_end)
        self.streams.append(stream)
        yield stream


@dataclass
class _OrderedStore(FakeObjectStore):
    """記下每次存檔完成當下已經送出的心跳（確認上傳完成之後才送）；`fail_with` 時上傳丟這個例外。"""

    beats: list[str] = field(default_factory=list)
    beats_at_upload: list[list[str]] = field(default_factory=list)
    fail_with: Exception | None = None

    def put(self, key: str, data: bytes, *, content_type: str) -> None:
        if self.fail_with is not None:
            raise self.fail_with
        super().put(key, data, content_type=content_type)
        self.beats_at_upload.append(list(self.beats))


def _backup_parts(
    db: TestDatabase,
    monkeypatch: pytest.MonkeyPatch,
    dump: _FakeDump,
    store: FakeObjectStore,
    *,
    build_store: Callable[[object], FakeObjectStore] | None = None,
    **settings: object,
) -> WorkerParts:
    monkeypatch.setattr(worker_tasks, "build_object_store", build_store or (lambda settings: store))
    monkeypatch.setattr(worker_tasks, "build_backup_tools", lambda settings: (lambda: "18.7", dump))
    parts, _ = _parts(db, monkeypatch, FakeJobQueue(), **settings)
    return parts


def _heartbeats(parts: WorkerParts) -> list[str]:
    beat = parts.send_heartbeat
    assert isinstance(beat, FakeHeartbeat)
    return beat.sent


# --- 工作本身 -----------------------------------------------------------------------------


def test_backup_task_uploads_a_full_backup_then_sends_the_backup_heartbeat(
    db: TestDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    seed_source(db)
    dump, store = _FakeDump(), _OrderedStore()
    parts = _backup_parts(db, monkeypatch, dump, store, backup_age_recipient=RECIPIENT)
    store.beats = _heartbeats(parts)

    _task(parts, BACKUP_DATABASE.name)()

    [request] = dump.requests
    # 預設模式（含成員資料）：不排除任何成員資料表的資料，用設定的公鑰。
    assert request.exclude_table_data == ()
    assert request.recipient == RECIPIENT
    [key] = store.objects
    assert key.startswith("backup/")
    assert key.endswith("-full.radar-backup.age")
    assert store.objects[key].endswith(FAKE_DUMP)
    # 存檔完成的當下還沒送任何心跳；上傳完成之後才送。
    assert store.beats_at_upload == [[]]
    assert _heartbeats(parts) == ["backup"]


def test_backup_task_failing_at_the_end_sends_no_heartbeat_and_leaves_no_object(
    db: TestDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    seed_source(db)
    dump, store = _FakeDump(fail_at_end=True), FakeObjectStore()
    parts = _backup_parts(db, monkeypatch, dump, store, backup_age_recipient=RECIPIENT)

    with pytest.raises(BackupToolError):
        _task(parts, BACKUP_DATABASE.name)()

    # 資料已經交給上傳端（讀到結尾才失敗），但沒有留下物件、沒有送心跳。
    [stream] = dump.streams
    assert stream.delivered > len(FAKE_DUMP)
    assert store.objects == {}
    assert _heartbeats(parts) == []


def test_backup_task_upload_error_keeps_only_the_error_type(
    db: TestDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    seed_source(db)
    store = _OrderedStore(fail_with=RuntimeError(LEAKY_MESSAGE))
    parts = _backup_parts(db, monkeypatch, _FakeDump(), store, backup_age_recipient=RECIPIENT)

    with pytest.raises(BackupJobError) as caught:
        _task(parts, BACKUP_DATABASE.name)()

    # Procrastinate 記失敗時會印例外與它串的原例外：只留類別名稱，不帶原本的訊息。
    assert "RuntimeError" in str(caught.value)
    assert "test-endpoint.example" not in str(caught.value)
    assert caught.value.__cause__ is None
    assert caught.value.__context__ is None
    assert store.objects == {}
    assert _heartbeats(parts) == []


def test_backup_task_store_setup_error_keeps_only_the_error_type(
    db: TestDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken_store(settings: object) -> FakeObjectStore:
        raise ValueError(LEAKY_MESSAGE)

    dump = _FakeDump()
    parts = _backup_parts(
        db,
        monkeypatch,
        dump,
        FakeObjectStore(),
        build_store=broken_store,
        backup_age_recipient=RECIPIENT,
    )

    with pytest.raises(AdapterSetupError) as caught:
        _task(parts, BACKUP_DATABASE.name)()

    assert "ValueError" in str(caught.value)
    assert "test-endpoint.example" not in str(caught.value)
    assert caught.value.__cause__ is None
    assert caught.value.__context__ is None
    assert dump.requests == []
    assert _heartbeats(parts) == []


def test_backup_task_store_config_error_is_raised_as_is(
    db: TestDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    error = ConfigError(["沒有設定 RADAR_OBJECT_STORE_BUCKET"])

    def unset_store(settings: object) -> FakeObjectStore:
        raise error

    dump = _FakeDump()
    parts = _backup_parts(
        db,
        monkeypatch,
        dump,
        FakeObjectStore(),
        build_store=unset_store,
        backup_age_recipient=RECIPIENT,
    )

    with pytest.raises(ConfigError) as caught:
        _task(parts, BACKUP_DATABASE.name)()

    # 原樣往上丟：就是建物件儲存時丟的那一個（不換成只有類別名稱的錯誤）。
    assert caught.value is error
    assert dump.requests == []
    assert _heartbeats(parts) == []


def test_backup_task_without_age_recipient_does_not_back_up_or_send_heartbeat(
    db: TestDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    dump, store = _FakeDump(), FakeObjectStore()
    parts = _backup_parts(db, monkeypatch, dump, store)

    with pytest.raises(ConfigError) as caught:
        _task(parts, BACKUP_DATABASE.name)()

    assert "RADAR_BACKUP_AGE_RECIPIENT" in str(caught.value)
    assert dump.requests == []
    assert store.objects == {}
    assert _heartbeats(parts) == []


def test_backup_task_is_on_maintenance_with_the_backup_lock_and_never_retried(
    db: TestDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    parts = _backup_parts(db, monkeypatch, _FakeDump(), FakeObjectStore(), job_max_retries=3)
    task = parts.job_app.app.tasks[BACKUP_DATABASE.name]

    # 失敗不重試（寧可少一晚，不要半夜一直重跑）；設定的工作層重試次數不影響它。
    assert task.retry_strategy is None
    assert task.queue == "maintenance"
    assert BACKUP_DATABASE.schedule == "backup"
    assert BACKUP_DATABASE.lock == "backup"


# --- 兩次備份不會同時跑 ------------------------------------------------------------------


def _fetch_maintenance_job(database: TestDatabase) -> str | None:
    """用 Procrastinate 自己取工作的函式取一筆 maintenance 的工作（像 worker 一樣），回工作名稱。"""
    with psycopg.connect(database.admin_url, autocommit=True) as admin:
        worker = admin.execute(
            "INSERT INTO procrastinate_workers (last_heartbeat) VALUES (now()) RETURNING id"
        ).fetchone()
        assert worker is not None
        row = admin.execute(
            "SELECT task_name FROM procrastinate_fetch_job_v2(ARRAY['maintenance'], %s)",
            (worker[0],),
        ).fetchone()
    assert row is not None
    return None if row[0] is None else str(row[0])


def test_second_backup_waits_while_one_is_running_and_sweep_is_not_blocked(
    db: TestDatabase,
) -> None:
    job_app = create_job_app(db.app_url, max_connections=2, connect_timeout=5)
    with job_app.opened() as app:
        assert defer_job(app, BACKUP_DATABASE, {}) is True
        # 同一件事已經在排隊：不再排第二筆（排隊鎖）。
        assert defer_job(app, BACKUP_DATABASE, {}) is False
        assert _fetch_maintenance_job(db) == BACKUP_DATABASE.name
        # 第一筆在跑（doing）：下一晚的那一筆排得進去，但拿不到（同一把 backup 鎖）……
        assert defer_job(app, BACKUP_DATABASE, {}) is True
        assert _fetch_maintenance_job(db) is None
        # ……同一條佇列的 sweep 不受影響，照樣拿得到。
        assert defer_job(app, SWEEP, {}) is True
        assert _fetch_maintenance_job(db) == SWEEP.name


# --- sweep 怎麼對待卡住與正在跑的備份 ------------------------------------------------------


OTHER_JOB = "other_stalled_job"


def _insert_running_backup(
    database: TestDatabase, *, worker_alive: bool, with_other_job: bool = False
) -> None:
    """直接寫一筆「執行中」的備份，開始於三小時前；worker 一小時沒報到，或剛剛才報到。

    `with_other_job`：同一個 worker 底下再掛一筆一般的「執行中」工作（排在備份後面、別的佇列）。
    """
    heartbeat = "now()" if worker_alive else "now() - interval '1 hour'"
    with psycopg.connect(database.admin_url, autocommit=True) as admin:
        worker = admin.execute(
            f"INSERT INTO procrastinate_workers (last_heartbeat) VALUES ({heartbeat}) RETURNING id"
        ).fetchone()
        assert worker is not None
        running: list[tuple[str, str, str | None, str | None]] = [
            ("maintenance", BACKUP_DATABASE.name, "backup", BACKUP_DATABASE.name)
        ]
        if with_other_job:
            running.append(("ingest", OTHER_JOB, None, None))
        for queue, task_name, lock, queueing_lock in running:
            row = admin.execute(
                "INSERT INTO procrastinate_jobs"
                " (queue_name, task_name, lock, queueing_lock, status, attempts, worker_id)"
                " VALUES (%s, %s, %s, %s, 'doing', 0, %s) RETURNING id",
                (queue, task_name, lock, queueing_lock, worker[0]),
            ).fetchone()
            assert row is not None
            admin.execute(
                "INSERT INTO procrastinate_events (job_id, type, at)"
                " VALUES (%s, 'started', now() - interval '3 hours')",
                (row[0],),
            )


def _job_states(database: TestDatabase) -> list[tuple[object, ...]]:
    with psycopg.connect(database.admin_url, autocommit=True) as admin:
        return admin.execute(
            "SELECT task_name, status::text, attempts FROM procrastinate_jobs ORDER BY id"
        ).fetchall()


def test_sweep_fails_a_stalled_backup_instead_of_retrying_it(db: TestDatabase) -> None:
    _insert_running_backup(db, worker_alive=False, with_other_job=True)
    job_app = create_job_app(db.app_url, max_connections=2, connect_timeout=5)

    with job_app.opened() as app:
        retried = retry_stalled_jobs(app, seconds_since_heartbeat=60, max_retries=3)
        # 重試次數還沒用完（attempts 0 < 3）：一般的工作改回排隊；備份直接結束成 failed，
        # 而且同一輪排在它後面的工作照樣處理。
        assert retried == 1
        assert _job_states(db) == [
            (BACKUP_DATABASE.name, "failed", 1),
            (OTHER_JOB, "todo", 1),
        ]
        # 備份的鎖放掉了：下一筆備份拿得到。
        assert defer_job(app, BACKUP_DATABASE, {}) is True
        assert _fetch_maintenance_job(db) == BACKUP_DATABASE.name


def test_sweep_leaves_a_long_running_backup_alone_while_its_worker_reports_in(
    db: TestDatabase,
) -> None:
    _insert_running_backup(db, worker_alive=True)
    job_app = create_job_app(db.app_url, max_connections=2, connect_timeout=5)

    with job_app.opened() as app:
        retried = retry_stalled_jobs(app, seconds_since_heartbeat=60, max_retries=3)

    # 判斷卡住只看 worker 有沒有報到，不看工作跑了多久：已經跑三小時的備份照樣不動。
    assert retried == 0
    assert _job_states(db) == [(BACKUP_DATABASE.name, "doing", 0)]
