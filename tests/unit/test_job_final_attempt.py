"""工作層的「這一次是不是最後一次」（`adapters/jobs.is_final_attempt`，PR 1 審查 F5）：

- `register_job` 登記的工作收 Procrastinate 的工作資訊（`pass_context`）；執行期間
  `is_final_attempt()` 照「之前試過的次數到了 `max_retries`」回真，和 Procrastinate 決定不再重試的
  算法一樣。
- 直接呼叫工作函式（沒有工作資訊）、不在工作裡、這個工作不重試：一律是真。跑完就恢復。
"""

import uuid
from types import SimpleNamespace
from typing import cast

import procrastinate
import pytest
from procrastinate.jobs import Job
from procrastinate.testing import InMemoryConnector

from radar.adapters.jobs import is_final_attempt, register_job
from radar.domain.jobs import JobSpec, Queue

ITEM = uuid.UUID(int=7)
PROBE = JobSpec("final_attempt_probe", Queue.INGEST)


@pytest.fixture
def app() -> procrastinate.App:
    return procrastinate.App(connector=InMemoryConnector())


def _context(attempts: int) -> object:
    return SimpleNamespace(job=SimpleNamespace(attempts=attempts))


@pytest.mark.parametrize("max_retries", [1, 3])
def test_only_the_run_after_the_last_retry_is_final(
    app: procrastinate.App, max_retries: int
) -> None:
    seen: list[bool] = []

    def probe(upload_item_id: uuid.UUID) -> None:
        seen.append(is_final_attempt())

    register_job(app, PROBE, probe, max_retries=max_retries, retry_wait=1)
    task = app.tasks[PROBE.name]
    assert task.pass_context is True

    for attempts in range(max_retries + 1):
        task(_context(attempts), upload_item_id=str(ITEM))

    assert seen == [False] * max_retries + [True]
    # 和 Procrastinate 自己的判斷一致：最後那一次之後不再重試，之前的每一次都會重試。
    strategy = task.retry_strategy
    assert isinstance(strategy, procrastinate.RetryStrategy)
    decisions = [
        strategy.get_retry_decision(
            exception=RuntimeError("x"), job=cast(Job, SimpleNamespace(attempts=attempts))
        )
        for attempts in range(max_retries + 1)
    ]
    assert [decision is None for decision in decisions] == seen
    assert is_final_attempt() is True


def test_without_retries_or_without_a_job_context_it_is_final(app: procrastinate.App) -> None:
    seen: list[bool] = []

    def probe(upload_item_id: uuid.UUID) -> None:
        seen.append(is_final_attempt())

    register_job(app, PROBE, probe, max_retries=0, retry_wait=1)
    app.tasks[PROBE.name](_context(0), upload_item_id=str(ITEM))
    app.tasks[PROBE.name](upload_item_id=str(ITEM))

    assert seen == [True, True]
    assert is_final_attempt() is True


def test_the_flag_is_restored_after_a_failing_run(app: procrastinate.App) -> None:
    def probe(upload_item_id: uuid.UUID) -> None:
        assert is_final_attempt() is False
        raise RuntimeError("失敗")

    register_job(app, PROBE, probe, max_retries=2, retry_wait=1)
    with pytest.raises(RuntimeError):
        app.tasks[PROBE.name](_context(0), upload_item_id=str(ITEM))

    assert is_final_attempt() is True
