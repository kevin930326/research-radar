"""量測腳本的判讀與報表（Story 6.3、ADR-0079）：讀固定的假結果，不碰 Docker。

守的是：剩餘用 `memory.max − max(memory.peak, 取樣最大值)`；`memory.max` 不對就停；OOM 有增加就算
失敗；讀檔失敗（或結果不對）不進餘裕表、另外列、結束碼非 0；第一頁文字很多的 PDF 讀不了、原因是
`memory_limit` 時照實另列、不算失敗；`--scale` 不是 1 時標「試跑」。
"""

import importlib.util
import sys
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[2]
MIB = 1024 * 1024


def _load_script() -> ModuleType:
    spec = importlib.util.spec_from_file_location(
        "bench_measure_under_test", ROOT / "deploy" / "bench_measure.py"
    )
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module  # dataclass 要從 sys.modules 找到模組
    spec.loader.exec_module(module)
    return module


bench = _load_script()


def _snapshot(*, current: int, peak: int, limit: int, oom: int = 0, oom_kill: int = 0) -> Any:
    return {
        "current": current * MIB,
        "peak": peak * MIB,
        "limit": limit * MIB,
        "events": {"oom": oom, "oom_kill": oom_kill},
    }


def _sample(
    *,
    max_current: int,
    peak: int,
    limit: int = 400,
    oom_before: int = 0,
    oom_after: int = 0,
) -> Any:
    return bench.Sample(
        samples=10,
        containers={
            "c": {
                "start": _snapshot(current=100, peak=150, limit=limit, oom_kill=oom_before),
                "end": _snapshot(current=120, peak=peak, limit=limit, oom_kill=oom_after),
                "max_current": max_current * MIB,
            }
        },
    )


# --- 剩餘與上限 -------------------------------------------------------------------------------


def test_remaining_uses_the_kernel_peak_when_it_is_higher() -> None:
    # Codex H6 的例子：取樣最大值 250、核心峰值 395、上限 400 → 只剩 5，不是 150。
    result = bench.container_result(_sample(max_current=250, peak=395), "c", "worker")

    assert result["remaining_mib"] == 5.0
    assert result["limit_mib"] == 400.0
    assert result["max_current_mib"] == 250.0
    assert result["peak_since_restart_mib"] == 395.0


def test_remaining_uses_the_sample_when_it_is_higher() -> None:
    result = bench.container_result(_sample(max_current=300, peak=290), "c", "worker")

    assert result["remaining_mib"] == 100.0


@pytest.mark.parametrize(("service", "limit"), [("worker", 350), ("api", 400), ("worker", 1024)])
def test_wrong_memory_max_stops(service: str, limit: int) -> None:
    with pytest.raises(bench.BenchError, match=r"memory\.max"):
        bench.container_result(_sample(max_current=100, peak=100, limit=limit), "c", service)


def test_unlimited_memory_max_stops() -> None:
    sample = _sample(max_current=100, peak=100)
    sample.containers["c"]["end"]["limit"] = None  # cgroup 的 "max"

    with pytest.raises(bench.BenchError):
        bench.container_result(sample, "c", "worker")


def test_oom_during_measurement_fails_the_run() -> None:
    memory = bench.container_result(
        _sample(max_current=100, peak=399, oom_before=1, oom_after=2), "c", "worker"
    )

    run = bench.finish_run(memory, [])

    assert memory["oom_events_during"] == 1
    assert run["status"] == "failed"
    assert "OOM" in run["problem"]


# --- 讀檔的判定 -------------------------------------------------------------------------------

GOOD_READ = {
    "job": "succeeded",
    "item_status": "identifying",
    "page_count": 3,
    "has_doi": True,
    "has_title": True,
    "tmp_deleted": True,
    "failure": None,
}


def test_good_read_is_ok() -> None:
    assert bench.judge_read(GOOD_READ, expected_pages=3) == ("ok", None)


@pytest.mark.parametrize(
    "change",
    [
        {"job": "failed"},
        {"item_status": "failed", "failure": {"reason": "timeout"}},
        {"page_count": 2},
        {"page_count": None},
        {"has_title": False},
        {"tmp_deleted": False},
        {"failure": {"reason": "unreadable"}},
    ],
)
def test_any_wrong_outcome_fails(change: dict[str, Any]) -> None:
    status, problem = bench.judge_read({**GOOD_READ, **change}, expected_pages=3)

    assert status == "failed"
    assert problem


def test_memory_limit_is_expected_only_when_allowed() -> None:
    outcome = {**GOOD_READ, "item_status": "failed", "failure": {"reason": "memory_limit"}}

    assert bench.judge_read(outcome, expected_pages=3, allow_memory_limit=True)[0] == "expected"
    assert bench.judge_read(outcome, expected_pages=3)[0] == "failed"


def test_other_failure_is_not_excused_by_allow_memory_limit() -> None:
    outcome = {**GOOD_READ, "item_status": "failed", "failure": {"reason": "timeout"}}

    assert bench.judge_read(outcome, expected_pages=3, allow_memory_limit=True)[0] == "failed"


# --- 兩個 enqueue -----------------------------------------------------------------------------


def test_two_enqueues_one_queued_one_already() -> None:
    output = "exit 0 0\n== 1\n已排入 sweep\n== 2\nsweep 已經在排隊，沒有再排一筆\n"

    assert bench.judge_enqueues(output) == []


@pytest.mark.parametrize(
    "output",
    [
        "exit 0 1\n== 1\n已排入 sweep\n== 2\nsweep 已經在排隊，沒有再排一筆\n",
        "exit 0 0\n== 1\n已排入 sweep\n== 2\n已排入 sweep\n",
        "exit 0 0\n== 1\n已排入 sweep\n== 2\n\n",
        "",
    ],
)
def test_two_enqueues_problems(output: str) -> None:
    assert bench.judge_enqueues(output)


def test_sweeps_must_all_succeed() -> None:
    assert bench.judge_sweeps(["succeeded"]) == []
    assert bench.judge_sweeps([])
    assert bench.judge_sweeps(["succeeded", "failed"])


# --- 報表 -------------------------------------------------------------------------------------


def _run(status: str, *, max_current: float, peak: float, problem: str | None = None) -> Any:
    remaining = round(400 - max(max_current, peak), 1)
    return {
        "status": status,
        "problem": problem,
        "max_current_mib": max_current,
        "peak_since_restart_mib": peak,
        "limit_mib": 400.0,
        "remaining_mib": remaining,
        "oom_events_during": 0,
    }


def _report(results: dict[str, Any], *, scale: float = 1.0) -> Any:
    return {"scale": scale, "runs": 3, "sample_interval_ms": 50, "results": results}


def test_failed_run_stays_out_of_the_table_and_is_listed() -> None:
    results = {
        "worker-read-50mib": [
            _run("ok", max_current=250.0, peak=300.0),
            _run("failed", max_current=100.0, peak=110.0, problem="工作是 failed"),
            _run("ok", max_current=260.0, peak=310.0),
        ]
    }

    table = bench.summarize(_report(results))

    row = next(line for line in table.splitlines() if line.startswith("| worker-read-50mib"))
    assert "2／3" in row
    assert "110.0" not in row  # 失敗那一次的數字不進表
    assert row.split("|")[6].strip() == "90.0"  # 剩餘取成功那幾次最少的（400 − 310）
    assert "worker-read-50mib 第 2 次：工作是 failed" in table
    assert bench.has_failures(results)


def test_expected_memory_limit_is_listed_separately_and_is_not_a_failure() -> None:
    results = {
        "worker-read-text-heavy": [
            _run("expected", max_current=380.0, peak=390.0, problem="讀不了：memory_limit")
        ]
    }

    table = bench.summarize(_report(results))

    assert "| worker-read-text-heavy | 0／1 |" in table
    assert "worker-read-text-heavy 第 1 次：讀不了：memory_limit" in table
    assert not bench.has_failures(results)


def test_trial_report_is_marked() -> None:
    table = bench.summarize(_report({}, scale=0.02))

    assert table.startswith("**試跑")
    assert bench.item_name("worker-read-50mib", 0.02) == "試跑-worker-read-50mib"
    assert bench.item_name("worker-read-50mib", 1.0) == "worker-read-50mib"
    assert not bench.summarize(_report({})).startswith("**試跑")
