"""量測腳本判讀「兩筆 sweep 都排入」的依據，對真的 PostgreSQL（epic-6g PR 2、ADR-0079）。

2026-12-20 的量測判成「去重沒擋住」，差 503 微秒。這裡用測試資料庫重現那個時間倒置，並守兩件事：
去重有效時新判讀不誤判；去重真的沒擋住（沒有唯一索引、兩筆的排隊鎖不同）時新判讀抓得到。

排入走真的 `defer_job`；要停在「BEGIN 之後、寫入之前」時，只在套件取得 cursor 之後先跑一句
`SELECT now()`（交易就開始了）再等通知，後面照原樣。取工作、結束工作用套件自己的 SQL
（`procrastinate_sql.queries`），但交易由測試開，才能停在「已經改成 doing、還沒送出」。讀事件用量測
腳本自己的 `sweep_jobs_after`，只把它的 `psql` 換成連測試資料庫。
"""

import contextlib
import importlib.util
import json
import sys
import threading
import time
from collections.abc import Iterator
from typing import Any, Self

import psycopg
import pytest
from procrastinate import sql as procrastinate_sql
from procrastinate.sync_psycopg_connector import SyncPsycopgConnector

from radar.adapters.jobs import create_job_app, defer_job
from radar.domain.jobs import SWEEP
from tests.database import APP_ROLE, ROOT, TestDatabase, migrate

WAIT_SECONDS = 30.0
POLL_SECONDS = 0.01


def _load_script() -> Any:
    spec = importlib.util.spec_from_file_location(
        "bench_measure_two_enqueues", ROOT / "deploy" / "bench_measure.py"
    )
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module  # dataclass 要從 sys.modules 找到模組
    spec.loader.exec_module(module)
    return module


bench = _load_script()


@pytest.fixture
def queue(fresh_database: TestDatabase, monkeypatch: pytest.MonkeyPatch) -> TestDatabase:
    """已遷移、這個測試自己用的資料庫；量測腳本的唯讀查詢改連它，欄位照 psql 的樣子給（文字）。"""
    migrate(fresh_database)

    def psql(query: str, **variables: int) -> list[list[str]]:
        (name,) = variables
        text = query.replace(f":{name}", f"%({name})s").encode()
        with psycopg.connect(fresh_database.admin_url, autocommit=True) as connection:
            connection.execute("SET default_transaction_read_only = on")
            rows = connection.execute(text, variables).fetchall()
        return [["" if value is None else str(value) for value in row] for row in rows]

    monkeypatch.setattr(bench, "psql", psql)
    return fresh_database


def _enqueue_sweep(database: TestDatabase) -> bool:
    """和 `radar enqueue sweep` 一樣：開自己的連線池、`defer_job`。"""
    job_app = create_job_app(database.app_url, max_connections=1, connect_timeout=5)
    with job_app.opened() as app:
        return defer_job(app, SWEEP, {})


class _Enqueue(threading.Thread):
    """在另一條執行緒排入一筆 sweep；`hold` 時交易開始之後先停著，`release()` 才寫入。

    用 `with` 包著、裡面才 `start()`：離開時（包括測試中途失敗）一定放行並等它結束。會擋住它的
    交易要開在這個 `with` 裡面，才會先結束。
    """

    def __init__(self, database: TestDatabase, *, hold: bool = False) -> None:
        super().__init__(daemon=True)
        self._database = database
        self.began = threading.Event()
        self.finished = threading.Event()
        self._go = threading.Event()
        if not hold:
            self._go.set()
        self.pid: int | None = None
        self.queued: bool | None = None
        self.error: BaseException | None = None

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.release()
        if self.ident is not None:
            self.join(WAIT_SECONDS)

    def run(self) -> None:
        try:
            self.queued = _enqueue_sweep(self._database)
        except BaseException as exc:
            self.error = exc
        finally:
            self.finished.set()
            self.began.set()  # 還沒開始交易就結束了：等的人馬上醒來看錯誤，不等滿期限

    def pause(self, cursor: Any) -> None:
        cursor.execute("SELECT now(), pg_backend_pid() AS pid")
        self.pid = cursor.fetchone()["pid"]
        self.began.set()
        assert self._go.wait(WAIT_SECONDS)

    def wait_began(self) -> None:
        assert self.began.wait(WAIT_SECONDS), "等不到第二筆開始交易"
        assert self.error is None, self.error
        assert self.pid is not None, "排入結束了，卻沒有在交易開始之後停過"

    def release(self) -> None:
        self._go.set()

    def result(self) -> bool:
        self.join(WAIT_SECONDS)
        assert not self.is_alive()
        assert self.error is None, self.error
        assert self.queued is not None
        return self.queued


@pytest.fixture(autouse=True)
def pausable_enqueue(monkeypatch: pytest.MonkeyPatch) -> None:
    """`_Enqueue` 執行緒裡的排入：套件拿到 cursor 之後，先開始交易、照 `hold` 停一下。"""
    original = SyncPsycopgConnector._get_cursor

    @contextlib.contextmanager
    def get_cursor(self: SyncPsycopgConnector, connection: Any = None) -> Iterator[Any]:
        with original(self, connection) as cursor:
            thread = threading.current_thread()
            if isinstance(thread, _Enqueue):
                thread.pause(cursor)
            yield cursor

    monkeypatch.setattr(SyncPsycopgConnector, "_get_cursor", get_cursor)


def _fetch(connection: psycopg.Connection) -> int:
    """worker 取工作（todo → doing），用套件的 SQL；要不要送出由呼叫的人決定。"""
    row = connection.execute(
        procrastinate_sql.queries["fetch_job"], {"queues": ["maintenance"], "worker_id": None}
    ).fetchone()
    assert row is not None
    assert row[0] is not None
    return int(row[0])


def _finish(connection: psycopg.Connection, job_id: int) -> None:
    connection.execute(
        procrastinate_sql.queries["finish_job"],
        {"job_id": job_id, "status": "succeeded", "delete_job": False},
    )


def _retry(connection: psycopg.Connection, job_id: int) -> None:
    """工作失敗、要重試：退回 todo（doing → todo），馬上可以再取。"""
    connection.execute(
        procrastinate_sql.queries["retry_job"],
        {
            "job_id": job_id,
            "retry_at": None,
            "new_priority": None,
            "new_queue_name": None,
            "new_lock": None,
        },
    )


def _run_everything(database: TestDatabase) -> None:
    """把還在排隊的一筆一筆取出來、做完。"""
    with database.connect(APP_ROLE) as worker:
        left = "SELECT count(*) FROM procrastinate_jobs WHERE status = 'todo'"
        while worker.execute(left).fetchone() != (0,):
            _finish(worker, _fetch(worker))


def _judge(sweeps: list[Any]) -> tuple[list[str], str | None]:
    """量測腳本的判讀：兩個 enqueue 都印「已排入」、工作 ID 就是資料庫裡這兩筆。"""
    report = bench.EnqueueReport(
        runs={"1": (0, 1, 0), "2": (0, 1, 0)},
        outputs={
            str(n): json.dumps(
                {"event": bench.QUEUED_LOG_EVENT, "job_name": "sweep", "queued_job_id": job[0]}
            )
            + f"\n{bench.QUEUED_TEXT}"
            for n, job in enumerate(sweeps, start=1)
        },
    )
    problems, detail = bench.judge_enqueues(report, sweeps)
    return problems, detail["kind"]


def _wait_blocked(database: TestDatabase, enqueue: _Enqueue, by: int) -> None:
    """等到 `enqueue` 的連線恰好被 `by` 那條連線擋住；它先結束就馬上失敗。整段共用一條連線。"""
    deadline = time.monotonic() + WAIT_SECONDS
    with psycopg.connect(database.admin_url, autocommit=True) as connection:
        while connection.execute("SELECT pg_blocking_pids(%s)", (enqueue.pid,)).fetchone() != (
            [by],
        ):
            assert not enqueue.finished.wait(POLL_SECONDS), (
                f"第二筆沒有等第一筆的交易就結束了（排入：{enqueue.queued}、錯誤：{enqueue.error}）"
            )
            assert time.monotonic() < deadline, "等不到第二筆被第一筆的交易擋住"


# --- 去重有效：都判成正常 --------------------------------------------------------------------


def test_second_that_began_first_but_wrote_last_is_not_a_missed_duplicate(
    queue: TestDatabase,
) -> None:
    # 2026-12-20 的樣子：第二筆的交易先開始，第一筆離開 todo 並送出，第二筆才寫入。
    assert _enqueue_sweep(queue) is True
    with _Enqueue(queue, hold=True) as second:
        second.start()
        second.wait_began()
        with queue.connect(APP_ROLE) as worker:
            first_id = _fetch(worker)

        second.release()

        assert second.result() is True
    with queue.connect(APP_ROLE) as worker:
        _finish(worker, first_id)
    _run_everything(queue)
    first_job, second_job = bench.sweep_jobs_after(0)
    assert first_job[0] == first_id
    # 時間倒置（舊判讀在這裡誤判），事件編號的順序是對的。
    assert second_job[2] < first_job[3]
    assert first_job[4] < first_job[5] < second_job[4] < second_job[5]
    assert _judge([first_job, second_job]) == ([], bench.BOTH_QUEUED_AFTER_FIRST_LEFT_TODO)


def test_second_that_began_after_the_first_left_todo_is_ok(queue: TestDatabase) -> None:
    # 另一種順序：第一筆離開 todo 並送出之後，第二筆的交易才開始。時間和編號說的一樣。
    assert _enqueue_sweep(queue) is True
    with queue.connect(APP_ROLE) as worker:
        first_id = _fetch(worker)
        assert _enqueue_sweep(queue) is True
        _finish(worker, first_id)
    _run_everything(queue)

    first_job, second_job = bench.sweep_jobs_after(0)

    assert first_job[3] < second_job[2]
    assert first_job[5] < second_job[4]
    assert _judge([first_job, second_job]) == ([], bench.BOTH_QUEUED_AFTER_FIRST_LEFT_TODO)


@pytest.mark.parametrize("commit", [True, False])
def test_second_waits_for_the_first_to_really_leave_todo(queue: TestDatabase, commit: bool) -> None:
    # 第一筆已經改成 doing、還沒送出：第二筆卡在唯一索引上等。送出才排得進去；退回（第一筆仍是
    # todo）就是「已經在排隊」。
    assert _enqueue_sweep(queue) is True
    with _Enqueue(queue, hold=True) as second:
        with queue.connect(APP_ROLE, autocommit=False) as worker:
            first_id = _fetch(worker)
            second.start()
            second.wait_began()
            second.release()
            _wait_blocked(queue, second, worker.info.backend_pid)
            assert second.is_alive()
            assert [job[0] for job in bench.sweep_jobs_after(0)] == [first_id]
            if commit:
                worker.commit()
            else:
                worker.rollback()

        assert second.result() is commit
    if not commit:
        assert [job[:2] for job in bench.sweep_jobs_after(0)] == [(first_id, "todo")]
        return
    with queue.connect(APP_ROLE) as worker:
        _finish(worker, first_id)
    _run_everything(queue)
    sweeps = bench.sweep_jobs_after(0)
    assert sweeps[0][5] < sweeps[1][4]
    assert _judge(sweeps) == ([], bench.BOTH_QUEUED_AFTER_FIRST_LEFT_TODO)


def test_a_retried_first_job_counts_the_first_time_it_left_todo(queue: TestDatabase) -> None:
    # 第一筆取走 → 第二筆排入、做完 → 第一筆重試退回 todo → 再取走、做完。第一筆有兩個 `started`：
    # 算的是第一個，取成後面那個就會誤判「去重沒擋住」。第二次取走的交易故意最早開始，它的時間比
    # 第一個 `started` 還早，所以編號與時間要取自同一列才對得上。
    assert _enqueue_sweep(queue) is True
    with queue.connect(APP_ROLE, autocommit=False) as early, queue.connect(APP_ROLE) as worker:
        early.execute("SELECT now()")
        first_id = _fetch(worker)
        assert _enqueue_sweep(queue) is True
        second_id = _fetch(worker)
        _finish(worker, second_id)
        _retry(worker, first_id)
        assert _fetch(early) == first_id
        early.commit()
        _finish(worker, first_id)
        events = worker.execute(
            "SELECT type::text, id, (extract(epoch FROM at) * 1000000)::bigint"
            " FROM procrastinate_events WHERE job_id = %s ORDER BY id",
            (first_id,),
        ).fetchall()

    assert [event[0] for event in events] == [
        "deferred",
        "started",
        "deferred_for_retry",
        "started",
        "succeeded",
    ]
    deferred, left, _, left_again, _ = events
    assert left_again[2] < left[2]
    first_job, second_job = bench.sweep_jobs_after(0)
    assert first_job == (first_id, "succeeded", deferred[2], left[2], deferred[1], left[1])
    assert second_job[0] == second_id
    assert _judge([first_job, second_job]) == ([], bench.BOTH_QUEUED_AFTER_FIRST_LEFT_TODO)


# --- 去重真的沒擋住：一定要抓得到 ----------------------------------------------------------------


def _enqueue_with_another_lock(database: TestDatabase) -> bool:
    """繞過 `defer_job`，用不同的排隊鎖排同一種工作（產品程式不會這樣排）。"""
    job_app = create_job_app(database.app_url, max_connections=1, connect_timeout=5)
    with job_app.opened() as app:
        app.configure_task(
            SWEEP.name, allow_unknown=True, queue=SWEEP.queue.value, queueing_lock="sweep-other"
        ).defer()
    return True


@pytest.mark.parametrize("worker_began_first", [False, True])
@pytest.mark.parametrize("broken", ["no-index", "another-lock"])
def test_two_in_todo_together_are_caught(
    queue: TestDatabase, broken: str, worker_began_first: bool
) -> None:
    # 兩筆同時是 todo。worker 的交易先開始時，第一筆離開 todo 的時間比第二筆排入還早：
    # 只看時間會說「第一筆離開之後才排入」，編號看得出來不是。
    if broken == "no-index":
        with psycopg.connect(queue.admin_url, autocommit=True) as admin:
            admin.execute("DROP INDEX procrastinate_jobs_queueing_lock_idx_v1")
    assert _enqueue_sweep(queue) is True
    with queue.connect(APP_ROLE, autocommit=False) as worker:
        if worker_began_first:
            worker.execute("SELECT now()")
        second = _enqueue_with_another_lock if broken == "another-lock" else _enqueue_sweep
        assert second(queue) is True
        first_id = _fetch(worker)
        _finish(worker, first_id)
    _run_everything(queue)

    first_job, second_job = bench.sweep_jobs_after(0)
    assert first_job[0] == first_id
    assert (first_job[3] < second_job[2]) is worker_began_first

    problems, kind = _judge([first_job, second_job])

    assert kind is None
    assert len(problems) == 1
    assert "去重沒擋住" in problems[0]
