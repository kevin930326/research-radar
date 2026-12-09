"""量測腳本的判讀、報表與入口（Story 6.3、ADR-0079）：讀固定的假結果、用替身換掉 Docker 與 HTTP。

守的是：剩餘用 `memory.max − max(memory.peak, 取樣最大值)`；`memory.max` 不對就停（負載開始之前就
核對）；OOM 用重啟之後的絕對值（`oom`、`oom_kill` 分開、都要是 0）；重啟要是新的一次啟動、量完容器
沒有重啟；讀檔結果從同一個項目讀（日誌有讀不了的紀錄就不算成功）、失敗不進餘裕表；重疊項目三個區間
要有共同區間；兩個 enqueue 逐行程判斷、排入的工作 ID 恰好一筆；入口有失敗、中途停下、登出失敗都回
1、報告照寫；`--scale` 不是 1 時標「試跑」。
"""

import importlib.util
import json
import sys
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[2]
MIB = 1024 * 1024
CID = "c" * 64
ITEM = "0193f6a0-0000-7000-8000-000000000001"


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
    start_events: tuple[int, int] = (0, 0),
    end_events: tuple[int, int] = (0, 0),
) -> Any:
    return bench.Sample(
        samples=10,
        containers={
            CID: {
                "start": _snapshot(
                    current=100,
                    peak=150,
                    limit=limit,
                    oom=start_events[0],
                    oom_kill=start_events[1],
                ),
                "end": _snapshot(
                    current=120,
                    peak=peak,
                    limit=limit,
                    oom=end_events[0],
                    oom_kill=end_events[1],
                ),
                "max_current": max_current * MIB,
            }
        },
    )


# --- 剩餘與上限 -------------------------------------------------------------------------------


def test_remaining_uses_the_kernel_peak_when_it_is_higher() -> None:
    # Codex H6 的例子：取樣最大值 250、核心峰值 395、上限 400 → 只剩 5，不是 150。
    result = bench.container_result(_sample(max_current=250, peak=395), CID, "worker")

    assert result["remaining_mib"] == 5.0
    assert result["limit_mib"] == 400.0
    assert result["max_current_mib"] == 250.0
    assert result["peak_since_restart_mib"] == 395.0


def test_remaining_uses_the_sample_when_it_is_higher() -> None:
    result = bench.container_result(_sample(max_current=300, peak=290), CID, "worker")

    assert result["remaining_mib"] == 100.0


@pytest.mark.parametrize(("service", "limit"), [("worker", 350), ("api", 400), ("worker", 1024)])
def test_wrong_memory_max_stops(service: str, limit: int) -> None:
    with pytest.raises(bench.BenchError, match=r"memory\.max"):
        bench.container_result(_sample(max_current=100, peak=100, limit=limit), CID, service)


def test_unlimited_memory_max_stops() -> None:
    sample = _sample(max_current=100, peak=100)
    sample.containers[CID]["end"]["limit"] = None  # cgroup 的 "max"

    with pytest.raises(bench.BenchError):
        bench.container_result(sample, CID, "worker")


def _ready_line(limit: int | None) -> str:
    start = {"current": MIB, "peak": MIB, "limit": limit, "events": {"oom": 0, "oom_kill": 0}}
    return "ready " + json.dumps({CID: start}) + "\n"


def test_memory_max_is_checked_before_the_load_starts() -> None:
    # 取樣容器一開始印的那一行就核對上限（sampling 在進區塊、開始負載之前呼叫它）。
    assert bench.start_snapshot(_ready_line(400 * MIB), CID, "worker")["limit"] == 400 * MIB
    with pytest.raises(bench.BenchError, match=r"memory\.max"):
        bench.start_snapshot(_ready_line(None), CID, "worker")
    with pytest.raises(bench.BenchError, match=r"memory\.max"):
        bench.start_snapshot(_ready_line(400 * MIB), CID, "api")
    with pytest.raises(bench.BenchError):
        bench.start_snapshot("", CID, "worker")
    with pytest.raises(bench.BenchError):
        bench.start_snapshot("ready {}\n", CID, "worker")


# --- OOM：重啟之後的絕對值 --------------------------------------------------------------------


@pytest.mark.parametrize(
    ("start_events", "end_events", "expected"),
    [
        ((0, 0), (0, 1), ["oom_kill 是 1"]),
        ((0, 0), (1, 0), ["oom 是 1"]),
        # Codex N2：起訖都是 1（就緒前、取樣開始前就發生過）也要判失敗。
        ((1, 1), (1, 1), ["oom 是 1", "oom_kill 是 1"]),
        ((0, 1), (0, 1), ["oom_kill 是 1"]),
    ],
)
def test_any_oom_since_the_restart_fails_the_run(
    start_events: tuple[int, int], end_events: tuple[int, int], expected: list[str]
) -> None:
    memory = bench.container_result(
        _sample(max_current=100, peak=300, start_events=start_events, end_events=end_events),
        CID,
        "worker",
    )

    run = bench.finish_run(memory, [])

    assert (memory["oom"], memory["oom_kill"]) == end_events
    assert (memory["oom_at_start"], memory["oom_kill_at_start"]) == start_events
    assert run["status"] == "failed"
    for text in expected:
        assert text in run["problem"]


def test_no_oom_is_ok() -> None:
    memory = bench.container_result(_sample(max_current=100, peak=300), CID, "worker")

    assert bench.finish_run(memory, [])["status"] == "ok"


# --- 重啟：新的一次啟動、量完沒有再重啟 ---------------------------------------------------------


def _info(
    started_at: str = "2026-12-10T01:00:00.1Z", count: int = 0, status: str = "running"
) -> Any:
    return bench.ContainerInfo("radar-bench", "/clone", status, started_at, count)


def test_container_info_parses_the_fixed_format() -> None:
    text = "radar-bench|/a/b|running|2026-12-10T01:00:00.123456789Z|2\n"

    assert bench.parse_container_info(text) == bench.ContainerInfo(
        "radar-bench", "/a/b", "running", "2026-12-10T01:00:00.123456789Z", 2
    )


def test_restart_must_be_a_new_start() -> None:
    before = _info("2026-12-10T01:00:00.1Z")

    assert bench.new_start_problems(before, _info("2026-12-10T01:05:00.1Z")) == []
    assert bench.new_start_problems(before, _info("2026-12-10T01:00:00.1Z"))
    assert bench.new_start_problems(before, _info("2026-12-10T01:05:00.1Z", status="exited"))


@pytest.mark.parametrize(
    ("cid", "info", "expected"),
    [
        (CID, _info("2026-12-10T01:09:00.1Z"), "重啟"),  # 量測中重啟（StartedAt 變了）
        (CID, _info(count=1), "RestartCount"),
        (CID, _info(status="exited"), "exited"),
        ("d" * 64, _info(), "換了容器"),
        (None, None, "沒在跑"),
    ],
)
def test_restart_during_measurement_is_caught(cid: str | None, info: Any, expected: str) -> None:
    instance = bench.Instance("worker", CID, "2026-12-10T01:00:00.1Z", 0)

    problems = bench.instance_problems(instance, cid, info)

    assert any(expected in problem for problem in problems)


def test_same_start_has_no_problems() -> None:
    instance = bench.Instance("worker", CID, "2026-12-10T01:00:00.1Z", 0)

    assert bench.instance_problems(instance, CID, _info()) == []


# --- 讀檔的判定 -------------------------------------------------------------------------------

GOOD_READ = {
    "job": "succeeded",
    "item_status": "identifying",
    "page_count": 3,
    "has_doi": True,
    "has_title": True,
    "tmp_deleted": True,
    "read_logged": "ok",
    "failure": None,
    "local_work_files": 0,
}

MEMORY_LIMIT_READ = {
    **GOOD_READ,
    "item_status": "failed",
    "page_count": None,
    "has_doi": False,
    "has_title": False,
    "tmp_deleted": False,
    "read_logged": "failed",
    "failure": {"reason": "memory_limit", "detail": "sampled", "status": "failed"},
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
        {"read_logged": None},
        {"read_logged": "both"},
        {"local_work_files": 1},
    ],
)
def test_any_wrong_outcome_fails(change: dict[str, Any]) -> None:
    status, problem = bench.judge_read({**GOOD_READ, **change}, expected_pages=3)

    assert status == "failed"
    assert problem


def test_memory_limit_is_expected_only_when_allowed() -> None:
    assert bench.judge_read(MEMORY_LIMIT_READ, expected_pages=3, allow_memory_limit=True) == (
        "expected",
        "讀不了：memory_limit",
    )
    assert bench.judge_read(MEMORY_LIMIT_READ, expected_pages=3)[0] == "failed"


@pytest.mark.parametrize(
    "change",
    [
        {"job": "failed"},  # 工作本身失敗
        {"item_status": "identifying"},
        {"failure": {"reason": "memory_limit", "detail": None, "status": None}},
        {"read_logged": "both"},
        {"page_count": 3},
        {"tmp_deleted": True},  # 讀不了的暫存應該留給重試
        {"local_work_files": 2},
    ],
)
def test_memory_limit_needs_every_other_condition(change: dict[str, Any]) -> None:
    # Codex N4：memory_limit 只在工作狀態、暫存清理等其餘條件都成立時才算「讀不了、照實記」。
    status, problem = bench.judge_read(
        {**MEMORY_LIMIT_READ, **change}, expected_pages=3, allow_memory_limit=True
    )

    assert status == "failed"
    assert problem is not None
    assert problem.startswith("讀不了：memory_limit；")


def test_other_failure_is_not_excused_by_allow_memory_limit() -> None:
    outcome = {**MEMORY_LIMIT_READ, "failure": {"reason": "timeout", "status": "failed"}}

    assert bench.judge_read(outcome, expected_pages=3, allow_memory_limit=True)[0] == "failed"


def _log(event: str, item: str = ITEM, **fields: Any) -> str:
    return json.dumps({"event": event, "upload_item_id": item, **fields}, ensure_ascii=False)


def test_read_events_come_from_this_item_only() -> None:
    other = "0193f6a0-0000-7000-8000-0000000000ff"
    text = "\n".join(
        [
            "not json " + ITEM,
            _log("辨認：讀不了", other, reason="timeout", status="failed"),
            _log("辨認：讀好了", page_count=3),
        ]
    )

    assert bench.read_events(text, ITEM) == {"read_logged": "ok", "failure": None}
    failed = bench.read_events(
        _log("辨認：讀不了", reason="memory_limit", detail="sampled", status="failed"), ITEM
    )
    assert failed == {
        "read_logged": "failed",
        "failure": {"reason": "memory_limit", "detail": "sampled", "status": "failed"},
    }
    both = _log("辨認：讀好了") + "\n" + _log("辨認：讀不了", reason="unreadable")
    assert bench.read_events(both, ITEM)["read_logged"] == "both"
    assert bench.read_events("", ITEM) == {"read_logged": None, "failure": None}


def test_failure_record_is_read_even_when_the_database_looks_successful(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Codex N4：成功路徑也從日誌讀這個項目的讀檔紀錄，不直接當成沒有失敗。
    database = {key: GOOD_READ[key] for key in ("job", "item_status", "page_count", "has_doi")}
    database |= {"has_title": True, "tmp_deleted": True}
    record = {
        "read_logged": "failed",
        "failure": {"reason": "unreadable", "detail": None, "status": "failed"},
    }
    monkeypatch.setattr(bench, "read_record", lambda _item, _since: record)
    monkeypatch.setattr(bench, "local_work_files", lambda: 0)

    outcome = bench.collect_read_outcome(ITEM, "2026-12-10T01:00:00Z", database)

    assert outcome["failure"] == record["failure"]
    assert bench.judge_read(outcome, expected_pages=3)[0] == "failed"


# --- 兩個 enqueue 與重疊 -----------------------------------------------------------------------


def _enqueue_output(kind: str, job_id: int = 41) -> str:
    if kind == "queued":
        return _log_line("已排入工作", job_name="sweep", queued_job_id=job_id) + "\n已排入 sweep"
    return (
        _log_line("工作已經在排隊，沒有再排", job_name="sweep") + "\nsweep 已經在排隊，沒有再排一筆"
    )


def _log_line(event: str, **fields: Any) -> str:
    return json.dumps({"event": event, **fields}, ensure_ascii=False)


def _report_text(
    *,
    child: tuple[int, int] | None = (1_000, 9_000),
    run1: tuple[int, int, int] = (2_000, 6_000, 0),
    run2: tuple[int, int, int] = (2_100, 7_000, 0),
    out1: str | None = None,
    out2: str | None = None,
) -> str:
    lines = [] if child is None else [f"child 123 {child[0]} {child[1]}"]
    lines += [
        f"enqueue 1 {run1[0]} {run1[1]} {run1[2]}",
        f"enqueue 2 {run2[0]} {run2[1]} {run2[2]}",
    ]
    lines += ["@@ output 1", out1 if out1 is not None else _enqueue_output("queued")]
    lines += ["@@ output 2", out2 if out2 is not None else _enqueue_output("already")]
    lines += ["@@ end"]
    return "\n".join(lines) + "\n"


def test_report_parses_intervals_codes_and_outputs() -> None:
    report = bench.parse_enqueue_report("child-still-running\n" + _report_text())

    assert report.child == (1_000, 9_000)
    assert report.runs == {"1": (2_000, 6_000, 0), "2": (2_100, 7_000, 0)}
    assert "已排入 sweep" in report.outputs["1"]
    assert "sweep 已經在排隊" in report.outputs["2"]
    assert report.notes == ["child-still-running"]


# 開始之後的 sweep 工作：（id、狀態、排入的時間 µs、離開 todo 的時間 µs）。
ONE_SWEEP = [(41, "succeeded", 1_000, 1_500)]
# 兩個都排入：42 在 41 離開 todo（1_500）之後才排入（1_600）。
TWO_SWEEPS_AFTER = [(41, "succeeded", 1_000, 1_500), (42, "succeeded", 1_600, 1_700)]
BOTH_QUEUED = _report_text(out2=_enqueue_output("queued", 42))


def test_one_queued_one_already_is_ok() -> None:
    problems, outcome = bench.judge_enqueues(bench.parse_enqueue_report(_report_text()), ONE_SWEEP)

    assert problems == []
    assert outcome["kind"] == bench.ONE_QUEUED_ONE_ALREADY
    assert outcome["jobs"] == [
        {"id": 41, "status": "succeeded", "deferred_us": 1_000, "left_todo_us": 1_500}
    ]


def test_both_queued_after_the_first_left_todo_is_ok() -> None:
    # 主對話選岔路 1 的 (b)：第二筆是在第一筆離開 todo 之後才排入的（排隊鎖本來就不擋）。
    problems, outcome = bench.judge_enqueues(
        bench.parse_enqueue_report(BOTH_QUEUED), TWO_SWEEPS_AFTER
    )

    assert problems == []
    assert outcome["kind"] == bench.BOTH_QUEUED_AFTER_FIRST_LEFT_TODO
    assert [job["deferred_us"] for job in outcome["jobs"]] == [1_000, 1_600]
    assert [job["left_todo_us"] for job in outcome["jobs"]] == [1_500, 1_700]


@pytest.mark.parametrize(
    "sweeps",
    [
        # 第二筆在第一筆還是 todo 時就排入（去重沒擋住）。
        [(41, "succeeded", 1_000, 1_500), (42, "succeeded", 1_200, 1_700)],
        # 同一刻：證明不了是之後。
        [(41, "succeeded", 1_000, 1_500), (42, "succeeded", 1_500, 1_700)],
        # 第一筆沒有離開 todo 的紀錄、第二筆沒有排入時間。
        [(41, "succeeded", 1_000, None), (42, "succeeded", 1_600, 1_700)],
        [(41, "succeeded", 1_000, 1_500), (42, "succeeded", None, 1_700)],
        # 時間對，但有一筆沒成功。
        [(41, "succeeded", 1_000, 1_500), (42, "failed", 1_600, 1_700)],
        # 資料庫只有一筆、或多一筆。
        [(41, "succeeded", 1_000, 1_500)],
        [*TWO_SWEEPS_AFTER, (43, "succeeded", 1_800, 1_900)],
    ],
)
def test_both_queued_without_proof_fails(sweeps: list[Any]) -> None:
    problems, outcome = bench.judge_enqueues(bench.parse_enqueue_report(BOTH_QUEUED), sweeps)

    assert problems
    assert outcome["kind"] is None


@pytest.mark.parametrize(
    ("text", "sweeps"),
    [
        # 兩個都說排入，但輸出的工作 ID 一樣（或其中一個沒有）。
        (_report_text(out2=_enqueue_output("queued", 41)), TWO_SWEEPS_AFTER),
        (_report_text(out2="已排入 sweep"), TWO_SWEEPS_AFTER),
        (_report_text(out1=_enqueue_output("already")), ONE_SWEEP),
        # 兩種訊息都在第一個、第二個沒有輸出。
        (
            _report_text(
                out1=_enqueue_output("queued") + "\n" + _enqueue_output("already"), out2=""
            ),
            ONE_SWEEP,
        ),
        (_report_text(run2=(2_100, 7_000, 1)), ONE_SWEEP),
        (BOTH_QUEUED.replace("enqueue 2 2100 7000 0", "enqueue 2 2100 7000 1"), TWO_SWEEPS_AFTER),
        # 排入了，但輸出裡沒有工作 ID。
        (_report_text(out1="已排入 sweep"), ONE_SWEEP),
        # 一個排入一個已經在排隊，但資料庫多一筆、或那一筆沒成功。
        (_report_text(), TWO_SWEEPS_AFTER),
        (_report_text(), [(41, "failed", 1_000, 1_500)]),
        ("", []),
    ],
)
def test_two_enqueues_problems(text: str, sweeps: list[Any]) -> None:
    problems, outcome = bench.judge_enqueues(bench.parse_enqueue_report(text), sweeps)

    assert problems
    assert outcome["kind"] is None


def test_overlap_needs_a_common_interval() -> None:
    problems, detail = bench.judge_overlap(bench.parse_enqueue_report(_report_text()))

    assert problems == []
    # 共同區間：max(1000, 2000, 2100)＝2100 到 min(9000, 6000, 7000)＝6000。
    assert detail["common_ns"] == 3_900
    assert detail["intervals_ns"] == {
        "child": [1_000, 9_000],
        "enqueue_1": [2_000, 6_000],
        "enqueue_2": [2_100, 7_000],
    }


@pytest.mark.parametrize(
    "text",
    [
        # Codex N1：子行程在兩個 enqueue 開始前就結束了（錯開）。
        _report_text(child=(1_000, 1_900)),
        # 第一個 enqueue 在第二個開始前就結束了。
        _report_text(run1=(2_000, 2_050, 0)),
        # 只碰到一個點，沒有長度。
        _report_text(child=(1_000, 2_100)),
        _report_text(child=None),
        _report_text(child=(5_000, 4_000)),
    ],
)
def test_no_common_interval_fails(text: str) -> None:
    problems, _ = bench.judge_overlap(bench.parse_enqueue_report(text))

    assert problems


def test_only_this_item_was_read_during_the_window() -> None:
    assert bench.judge_binding([(7, "succeeded", ITEM)], ITEM) == []
    assert bench.judge_binding([], ITEM)
    assert bench.judge_binding([(7, "succeeded", ITEM), (8, "todo", "x")], ITEM)
    assert bench.judge_binding([(7, "succeeded", "x")], ITEM)


# --- 報表 -------------------------------------------------------------------------------------


def _run(
    status: str,
    *,
    max_current: float,
    peak: float,
    problem: str | None = None,
    oom: int = 0,
    common_ms: float | None = None,
    enqueue_kind: str | None = None,
) -> Any:
    run: dict[str, Any] = {
        "status": status,
        "problem": problem,
        "max_current_mib": max_current,
        "peak_since_restart_mib": peak,
        "limit_mib": 400.0,
        "remaining_mib": round(400 - max(max_current, peak), 1),
        "oom": oom,
        "oom_kill": oom,
    }
    if common_ms is not None:
        run["overlap"] = {"common_ms": common_ms}
    if enqueue_kind is not None:
        run["enqueue_outcome"] = {"kind": enqueue_kind}
    return run


def _report(results: dict[str, Any], *, scale: float = 1.0, **extra: Any) -> Any:
    return {"scale": scale, "runs": 3, "sample_interval_ms": 50, "results": results, **extra}


def _row(table: str, item: str) -> list[str]:
    line = next(line for line in table.splitlines() if line.startswith(f"| {item} |"))
    return [cell.strip() for cell in line.strip().strip("|").split("|")]


def test_failed_run_stays_out_of_the_table_and_is_listed() -> None:
    # 失敗的那一次剩餘最少（1.0），而且有 OOM：它若進了彙總，剩餘欄會變 1.0、OOM 欄不是 0。
    results = {
        "worker-read-50mib": [
            _run(
                "ok",
                max_current=250.0,
                peak=300.0,
                common_ms=12.5,
                enqueue_kind=bench.ONE_QUEUED_ONE_ALREADY,
            ),
            _run("failed", max_current=395.0, peak=399.0, problem="工作是 failed", oom=1),
            _run(
                "ok",
                max_current=260.0,
                peak=310.0,
                common_ms=8.0,
                enqueue_kind=bench.BOTH_QUEUED_AFTER_FIRST_LEFT_TODO,
            ),
        ]
    }

    table = bench.summarize(_report(results))

    assert _row(table, "worker-read-50mib") == [
        "worker-read-50mib",
        "2／3",
        "250.0、260.0",
        "300.0、310.0",
        "400.0",
        "90.0",
        "0／0",
        "12.5、8.0",
        f"{bench.ONE_QUEUED_ONE_ALREADY}、{bench.BOTH_QUEUED_AFTER_FIRST_LEFT_TODO}",
    ]
    assert "- worker-read-50mib 第 2 次：工作是 failed" in table.splitlines()
    assert bench.has_failures(results)
    assert bench.exit_code(_report(results)) == 1


def test_expected_memory_limit_is_listed_separately_and_is_not_a_failure() -> None:
    results = {
        "worker-read-text-heavy": [
            _run("expected", max_current=380.0, peak=390.0, problem="讀不了：memory_limit")
        ]
    }

    table = bench.summarize(_report(results))

    assert _row(table, "worker-read-text-heavy") == [
        "worker-read-text-heavy",
        "0／1",
        *["—"] * 7,
    ]
    assert (
        "- worker-read-text-heavy 第 1 次：讀不了：memory_limit（peak 390.0 MiB、剩餘 10.0 MiB）"
        in table.splitlines()
    )
    assert not bench.has_failures(results)
    assert bench.exit_code(_report(results)) == 0


def test_stopped_and_logout_failure_are_reported_and_fail() -> None:
    ok = {"api-idle": [_run("ok", max_current=100.0, peak=110.0)]}

    stopped = _report(ok, stopped="worker-idle 第 1 次：worker 沒在跑")
    logout = _report(ok, logout_failed=True)

    assert "worker-idle 第 1 次：worker 沒在跑" in bench.summarize(stopped)
    assert "## 登出失敗" in bench.summarize(logout)
    assert bench.exit_code(stopped) == 1
    assert bench.exit_code(logout) == 1
    assert bench.exit_code(_report(ok)) == 0


def test_trial_report_is_marked() -> None:
    table = bench.summarize(_report({}, scale=0.02))

    assert table.startswith("**試跑")
    assert bench.item_name("worker-read-50mib", 0.02) == "試跑-worker-read-50mib"
    assert bench.item_name("worker-read-50mib", 1.0) == "worker-read-50mib"
    assert not bench.summarize(_report({})).startswith("**試跑")


# --- 入口：用替身換掉 Docker、HTTP 與量測項目 ----------------------------------------------------

MEASURES = (
    "measure_idle",
    "measure_api_receive",
    "measure_worker_read",
    "measure_two_enqueues",
    "measure_read_with_two_enqueues",
)


@pytest.fixture
def entry(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> dict[str, Any]:
    """`main()` 跑得起來的替身：保護檢查與 session 直接過、PDF 只寫幾個 bytes、每一項回成功；
    `state` 可以改成某一項回失敗、丟錯，或登出失敗。"""
    state: dict[str, Any] = {"fail": None, "raise": None, "logout": True, "calls": []}

    def fake_measure(name: str) -> Any:
        def measure(*_args: Any, **_kwargs: Any) -> Any:
            state["calls"].append(name)
            if state["raise"] == len(state["calls"]):
                raise bench.BenchError("worker 沒在跑（量測中結束了）")
            if state["fail"] == len(state["calls"]):
                return _run("failed", max_current=399.0, peak=399.0, problem="工作是 failed")
            return _run("ok", max_current=100.0, peak=120.0)

        return measure

    monkeypatch.setattr(bench, "preflight", lambda: None)
    monkeypatch.setattr(bench, "bench_session", lambda: "test-token")
    monkeypatch.setattr(bench, "write_pdf", lambda path, _kind: path.write_bytes(b"%PDF-"))
    monkeypatch.setattr(bench, "logout", lambda _token: state["logout"])
    for name in MEASURES:
        monkeypatch.setattr(bench, name, fake_measure(name))
    state["out"] = tmp_path / "out"
    return state


def _main(entry: dict[str, Any]) -> int:
    return int(
        bench.main(
            ["--out", str(entry["out"]), "--runs", "2", "--scale", "0.01", "--idle-seconds", "1"]
        )
    )


def _written(entry: dict[str, Any]) -> tuple[dict[str, Any], str]:
    (json_file,) = entry["out"].glob("trial-bench-*.json")
    (md_file,) = entry["out"].glob("trial-bench-*.md")
    return json.loads(json_file.read_text(encoding="utf-8")), md_file.read_text(encoding="utf-8")


def test_entry_all_ok_returns_zero(
    entry: dict[str, Any], capsys: pytest.CaptureFixture[str]
) -> None:
    assert _main(entry) == 0

    report, table = _written(entry)
    assert len(entry["calls"]) == 10 * 2  # 十項、每項兩次
    assert report["stopped"] is None
    assert report["logout_failed"] is False
    assert all(len(runs) == 2 for runs in report["results"].values())
    assert "試跑-worker-read-text-heavy-with-two-enqueues" in report["results"]
    assert table in capsys.readouterr().out


def test_entry_with_a_failed_run_returns_one(entry: dict[str, Any]) -> None:
    entry["fail"] = 3

    assert _main(entry) == 1

    _, table = _written(entry)
    assert len(entry["calls"]) == 20  # 失敗不中止
    assert "試跑-api-receive-50mib 第 1 次：工作是 failed" in table


def test_entry_writes_what_was_measured_when_a_run_breaks(entry: dict[str, Any]) -> None:
    # Opus L6：量測中途出錯（例如 worker 被砍、容器結束）：已經量好的照寫，那一次記失敗，結束碼 1。
    entry["raise"] = 6

    assert _main(entry) == 1

    report, table = _written(entry)
    assert len(entry["calls"]) == 6  # 之後的不量
    assert [run["status"] for run in report["results"]["試跑-worker-idle"]] == ["ok", "failed"]
    assert len(report["results"]["試跑-api-idle"]) == 2
    assert "試跑-worker-read-50mib" not in report["results"]
    assert "worker 沒在跑" in report["stopped"]
    assert "## 中途停下" in table


def test_entry_logout_failure_returns_one_and_still_writes(entry: dict[str, Any]) -> None:
    entry["logout"] = False

    assert _main(entry) == 1

    report, table = _written(entry)
    assert report["logout_failed"] is True
    assert "## 登出失敗" in table
    assert not bench.has_failures(report["results"])
