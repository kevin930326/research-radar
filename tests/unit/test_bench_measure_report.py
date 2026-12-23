"""量測腳本的判讀、報表與入口（Story 6.3、ADR-0079）：讀固定的假結果、用替身換掉 Docker 與 HTTP。

守的是：剩餘用 `memory.max − max(memory.peak, 取樣最大值)`；`memory.max` 不對就停（負載開始之前就
核對）；OOM 用重啟之後的絕對值（`oom`、`oom_kill` 分開、都要是 0）；重啟要是新的一次啟動、量完容器
沒有重啟；讀檔結果從同一個項目讀（日誌有讀不了的紀錄就不算成功）、失敗不進餘裕表；重疊項目三個區間
要有共同區間；兩個 enqueue 逐行程判斷、排入的工作 ID 恰好一筆；入口有失敗、中途停下、登出失敗都回
1、報告照寫；`--scale` 不是 1 時標「試跑」。

第三輪（Codex 複查 N8～N13）：重疊只用 worker 容器裡 watcher 看到的行程區間判定（單獨兩個 enqueue
那一項也要兩者同時存活）；每一項開始前佇列要清空、子行程恰好一個而且是這次辨認工作的；重啟的身分在
等就緒之前就固定；(b) 的事件順序要完整；本機暫存列舉失敗判失敗；登出只看狀態碼、任何例外都照寫報告。
"""

import importlib.util
import json
import os
import subprocess
import sys
from contextlib import contextmanager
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
    limit: int = 450,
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
    # Codex H6 的例子：取樣最大值 250、核心峰值 395、上限 450 → 只剩 55，不是 200。
    result = bench.container_result(_sample(max_current=250, peak=395), CID, "worker")

    assert result["remaining_mib"] == 55.0
    assert result["limit_mib"] == 450.0
    assert result["max_current_mib"] == 250.0
    assert result["peak_since_restart_mib"] == 395.0


def test_remaining_uses_the_sample_when_it_is_higher() -> None:
    result = bench.container_result(_sample(max_current=300, peak=290), CID, "worker")

    assert result["remaining_mib"] == 150.0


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
    assert bench.start_snapshot(_ready_line(450 * MIB), CID, "worker")["limit"] == 450 * MIB
    with pytest.raises(bench.BenchError, match=r"memory\.max"):
        bench.start_snapshot(_ready_line(None), CID, "worker")
    with pytest.raises(bench.BenchError, match=r"memory\.max"):
        bench.start_snapshot(_ready_line(450 * MIB), CID, "api")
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


def test_restart_count_must_follow_a_controlled_restart() -> None:
    # Codex N10：受控重啟不增加 RestartCount（2026-12-10 實測）；多出來的是容器自己又重啟過。
    before = _info("2026-12-10T01:00:00.1Z", count=2)

    assert bench.CONTROLLED_RESTART_COUNT_STEP == 0
    assert bench.new_start_problems(before, _info("2026-12-10T01:05:00.1Z", count=2)) == []
    problems = bench.new_start_problems(before, _info("2026-12-10T01:05:00.1Z", count=3))
    assert any("RestartCount" in problem for problem in problems)


S0, S1, S2 = "2026-12-10T01:00:00.1Z", "2026-12-10T01:05:00.1Z", "2026-12-10T01:05:09.1Z"


@pytest.fixture
def restart_stub(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """`restart("api")` 跑得起來的替身：`infos` 是 `container_info` 依序回的值（最後一個一直回），
    `health` 是 api 的健康狀態依序回的值；`calls` 記下 compose 與讀狀態的順序。"""
    state: dict[str, Any] = {"infos": [], "health": [], "calls": []}

    def container_info(_cid: str) -> Any:
        state["calls"].append("inspect")
        infos = state["infos"]
        return infos.pop(0) if len(infos) > 1 else infos[0]

    def services() -> Any:
        health = state["health"]
        return {"api": {"Health": health.pop(0) if len(health) > 1 else health[0]}}

    monkeypatch.setattr(bench, "container_id", lambda _service: CID)
    monkeypatch.setattr(bench, "container_info", container_info)
    monkeypatch.setattr(bench, "compose", lambda *args, **_kw: state["calls"].append(args[0]))
    monkeypatch.setattr(bench, "services", services)
    monkeypatch.setattr(bench, "POLL_SECONDS", 0)
    return state


def test_restart_fixes_the_identity_before_waiting_for_ready(restart_stub: dict[str, Any]) -> None:
    restart_stub["infos"] = [_info(S0), _info(S1)]
    restart_stub["health"] = ["starting", "healthy"]

    instance = bench.restart("api")

    assert instance == bench.Instance("api", CID, S1, 0)
    calls = restart_stub["calls"]
    # 重啟前讀一次；restart 一回來、等就緒之前就讀；等就緒的那一輪、就緒時各再讀一次。
    assert calls[:3] == ["inspect", "restart", "inspect"]
    assert calls.count("inspect") >= 4


@pytest.mark.parametrize(
    ("infos", "health", "expected"),
    [
        # Codex N10：等就緒的時候又重啟了（StartedAt 從 S1 變成 S2）：不能把第二次當起點。
        ([_info(S0), _info(S1), _info(S2)], ["starting", "healthy"], "StartedAt"),
        # 就緒前被 OOM 砍掉、重啟策略又把它拉起來：restart 一回來時 RestartCount 就多了。
        ([_info(S0), _info(S1, count=1)], ["healthy"], "RestartCount"),
        # 等就緒期間 RestartCount 增加。
        ([_info(S0), _info(S1), _info(S1, count=1)], ["starting", "healthy"], "RestartCount"),
        # 一就緒就變了（最後一輪等待之後、回傳之前）。
        ([_info(S0), _info(S1), _info(S2)], ["healthy"], "StartedAt"),
        # 重啟後 StartedAt 沒變、不在跑。
        ([_info(S0), _info(S0)], ["healthy"], "StartedAt 沒變"),
        ([_info(S0), _info(S1, status="restarting")], ["healthy"], "restarting"),
    ],
)
def test_restart_before_ready_is_caught(
    restart_stub: dict[str, Any], infos: list[Any], health: list[str], expected: str
) -> None:
    restart_stub["infos"] = infos
    restart_stub["health"] = health

    with pytest.raises(bench.BenchError, match=expected):
        bench.restart("api")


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


Span = tuple[int | None, int | None]


def _value(value: int | None) -> str:
    return "-" if value is None else str(value)


def _report_text(
    *,
    mode: str = "child",
    child: Span | None = (1_000, 9_000),
    child_bounds: Span = (1_500, 9_500),
    extra_children: int = 0,
    proc1: Span = (2_000, 6_000),
    proc2: Span = (2_100, 7_000),
    run1: tuple[int, int, int] = (1_900, 6_100, 0),
    run2: tuple[int, int, int] = (1_900, 7_100, 0),
    out1: str | None = None,
    out2: str | None = None,
    watch: bool = True,
) -> str:
    """watcher（`WATCH_SH`）印的樣子：兩個 enqueue 與子行程的區間（watcher 看到的）、外層 shell 的
    時間與結束碼（參考）、各自的輸出。"""
    lines = ["ready"]
    if watch:
        lines.append(f"watch {mode} 0 10000000 5000 1266625")
    lines += [
        f"proc enqueue 1 201 5000 {_value(proc1[0])} {_value(proc1[1])}",
        f"proc enqueue 2 202 5000 {_value(proc2[0])} {_value(proc2[1])}",
    ]
    if child is not None:
        spans = [child] + [(1_200, 8_000)] * extra_children
        for index, (first, last) in enumerate(spans):
            lines.append(
                f"proc child {123 + index} 4000 {_value(first)} {_value(last)}"
                f" {_value(child_bounds[0])} {_value(child_bounds[1])}"
            )
    lines += [
        f"enqueue 1 {run1[0]} {run1[1]} {run1[2]}",
        f"enqueue 2 {run2[0]} {run2[1]} {run2[2]}",
    ]
    lines += ["@@ output 1", out1 if out1 is not None else _enqueue_output("queued")]
    lines += ["@@ output 2", out2 if out2 is not None else _enqueue_output("already")]
    lines += ["@@ end"]
    return "\n".join(lines) + "\n"


def test_report_parses_watcher_spans_codes_and_outputs() -> None:
    report = bench.parse_enqueue_report("deadline\n" + _report_text())

    assert report.watch == {
        "mode": "child",
        "begin_ns": 0,
        "end_ns": 10_000_000,
        "rounds": 5000,
        "max_gap_ns": 1_266_625,
    }
    assert report.enqueue_procs == {
        "1": bench.ProcSpan(201, "5000", 2_000, 6_000),
        "2": bench.ProcSpan(202, "5000", 2_100, 7_000),
    }
    assert report.children == [bench.ProcSpan(123, "4000", 1_000, 9_000, 1_500, 9_500)]
    assert report.runs == {"1": (1_900, 6_100, 0), "2": (1_900, 7_100, 0)}
    assert "已排入 sweep" in report.outputs["1"]
    assert "sweep 已經在排隊" in report.outputs["2"]
    assert report.notes == ["deadline"]


def test_report_keeps_unknown_lines_as_notes_and_dashes_as_missing() -> None:
    text = "deadline\nproc enqueue 1 - - - -\nproc child 9 gone - - 100 -\nenqueue 1 x 2 0\n"

    report = bench.parse_enqueue_report(text)

    assert report.notes == ["deadline", "enqueue 1 x 2 0"]
    assert report.enqueue_procs["1"] == bench.ProcSpan(None, "-", None, None)
    assert report.children == [bench.ProcSpan(9, "gone", None, None, 100, None)]
    assert report.watch is None


# 開始之後的 sweep 工作：（id、狀態、排入的時間 µs、離開 todo 的時間 µs、排入的事件編號、離開 todo
# 的事件編號）。先後只看事件編號，時間（交易開始）只留著當紀錄（epic-6g PR 2）。
ONE_SWEEP = [(41, "succeeded", 1_000, 1_500, 1, 2)]
# 兩個都排入：42 在 41 離開 todo（事件 2）之後才排入（事件 3）。
TWO_SWEEPS_AFTER = [
    (41, "succeeded", 1_000, 1_500, 1, 2),
    (42, "succeeded", 1_600, 1_700, 3, 4),
]
BOTH_QUEUED = _report_text(out2=_enqueue_output("queued", 42))


def test_one_queued_one_already_is_ok() -> None:
    problems, outcome = bench.judge_enqueues(bench.parse_enqueue_report(_report_text()), ONE_SWEEP)

    assert problems == []
    assert outcome["kind"] == bench.ONE_QUEUED_ONE_ALREADY
    assert outcome["jobs"] == [
        {
            "id": 41,
            "status": "succeeded",
            "deferred_us": 1_000,
            "left_todo_us": 1_500,
            "deferred_event_id": 1,
            "left_todo_event_id": 2,
        }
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
    assert [job["deferred_event_id"] for job in outcome["jobs"]] == [1, 3]
    assert [job["left_todo_event_id"] for job in outcome["jobs"]] == [2, 4]


@pytest.mark.parametrize(
    "sweeps",
    [
        # 第二筆在第一筆還是 todo 時就排入（去重沒擋住）。
        [
            (41, "succeeded", 1_000, 1_500, 1, 3),
            (42, "succeeded", 1_200, 1_700, 2, 4),
        ],
        # 第一筆離開 todo 和第二筆排入在同一刻、第二筆的事件在前：證明不了是之後。
        [
            (41, "succeeded", 1_000, 1_500, 1, 3),
            (42, "succeeded", 1_500, 1_700, 2, 4),
        ],
        # 第一筆沒有離開 todo 的事件、第二筆沒有排入的事件。
        [
            (41, "succeeded", 1_000, None, 1, None),
            (42, "succeeded", 1_600, 1_700, 3, 4),
        ],
        [
            (41, "succeeded", 1_000, 1_500, 1, 2),
            (42, "succeeded", None, 1_700, None, 4),
        ],
        # 順序對，但有一筆沒成功。
        [
            (41, "succeeded", 1_000, 1_500, 1, 2),
            (42, "failed", 1_600, 1_700, 3, 4),
        ],
        # 資料庫只有一筆、或多一筆。
        [(41, "succeeded", 1_000, 1_500, 1, 2)],
        [*TWO_SWEEPS_AFTER, (43, "succeeded", 1_800, 1_900, 5, 6)],
    ],
)
def test_both_queued_without_proof_fails(sweeps: list[Any]) -> None:
    problems, outcome = bench.judge_enqueues(bench.parse_enqueue_report(BOTH_QUEUED), sweeps)

    assert problems
    assert outcome["kind"] is None


@pytest.mark.parametrize(
    "sweeps",
    [
        # Codex N11 的例子：兩筆都在 100 µs 排入、第一筆卻在 90 µs 離開 todo（事件倒置＋同一刻）。
        [
            (41, "succeeded", 100, 90, 2, 1),
            (42, "succeeded", 100, 150, 3, 4),
        ],
        # 第一筆自己的事件倒置：離開 todo（900）早於排入（1_000）。
        [
            (41, "succeeded", 1_000, 900, 2, 1),
            (42, "succeeded", 1_600, 1_700, 3, 4),
        ],
        # 第二筆自己的事件倒置。
        [
            (41, "succeeded", 1_000, 1_500, 1, 2),
            (42, "succeeded", 1_600, 1_550, 4, 3),
        ],
        # 兩筆同時排入（各自順序都對）。
        [
            (41, "succeeded", 1_000, 1_500, 1, 3),
            (42, "succeeded", 1_000, 1_700, 2, 4),
        ],
        [
            (41, "succeeded", 1_000, 1_000, 1, 3),
            (42, "succeeded", 1_000, 1_700, 2, 4),
        ],
    ],
)
def test_inverted_or_simultaneous_sweep_events_fail(sweeps: list[Any]) -> None:
    # Codex N11：要「第一筆 deferred < 第一筆離開 todo < 第二筆 deferred」（epic-6g PR 2 起比編號）
    problems, outcome = bench.judge_enqueues(bench.parse_enqueue_report(BOTH_QUEUED), sweeps)

    assert problems
    assert outcome["kind"] is None


# 2026-12-20 量測第 3 次 `worker-two-enqueues` 的時間（減掉共同的開頭）：第二筆的交易比第一筆離開
# todo 的交易早 503 µs 開始。事件編號是 2026-12-23 從同一個量測資料庫查回來的（ADR-0079 第 8 節）。
BENCH_1220 = [
    (374, "succeeded", 639_554, 642_369, 1084, 1085),
    (375, "succeeded", 641_866, 644_390, 1086, 1087),
]


def test_a_transaction_that_began_earlier_but_wrote_later_is_ok() -> None:
    problems, outcome = bench.judge_enqueues(
        bench.parse_enqueue_report(
            _report_text(out1=_enqueue_output("queued", 375), out2=_enqueue_output("queued", 374))
        ),
        BENCH_1220,
    )

    assert problems == []
    assert outcome["kind"] == bench.BOTH_QUEUED_AFTER_FIRST_LEFT_TODO


def test_a_worker_transaction_that_began_before_the_job_was_queued_is_ok() -> None:
    # worker 取工作的交易也可能先開始：同一筆的「離開 todo」時間比「排入」早，編號仍然對。
    problems, outcome = bench.judge_enqueues(
        bench.parse_enqueue_report(BOTH_QUEUED),
        [(41, "succeeded", 1_000, 900, 1, 2), (42, "succeeded", 1_600, 1_550, 3, 4)],
    )

    assert problems == []
    assert outcome["kind"] == bench.BOTH_QUEUED_AFTER_FIRST_LEFT_TODO


@pytest.mark.parametrize(
    "sweeps",
    [
        # 第一筆離開 todo 和第二筆排入在同一刻。
        [(41, "succeeded", 1_000, 1_500, 1, 2), (42, "succeeded", 1_500, 1_700, 3, 4)],
        # 兩筆在同一刻排入。
        [(41, "succeeded", 1_000, 1_500, 1, 2), (42, "succeeded", 1_000, 1_700, 3, 4)],
        # 四個時間全都一樣。
        [(41, "succeeded", 1_000, 1_000, 1, 2), (42, "succeeded", 1_000, 1_000, 3, 4)],
    ],
)
def test_the_same_moment_with_event_ids_in_order_is_ok(sweeps: list[Any]) -> None:
    # 時間只是交易開始，相同不代表分不出先後：編號順序對就是正常。
    problems, outcome = bench.judge_enqueues(bench.parse_enqueue_report(BOTH_QUEUED), sweeps)

    assert problems == []
    assert outcome["kind"] == bench.BOTH_QUEUED_AFTER_FIRST_LEFT_TODO


@pytest.mark.parametrize(
    ("first", "second", "expected"),
    [
        ((1, 1), (2, 3), "事件倒置"),
        ((1, 2), (3, 3), "事件倒置"),
        ((1, 2), (2, 3), "去重沒擋住"),
        ((1, 2), (1, 3), "去重沒擋住"),
    ],
)
def test_equal_event_ids_fail(
    first: tuple[int, int], second: tuple[int, int], expected: str
) -> None:
    # 編號是主鍵、不會相等；真的相等就是資料讀錯，不能當成證據。
    problems, outcome = bench.judge_enqueues(
        bench.parse_enqueue_report(BOTH_QUEUED),
        [(41, "succeeded", 1_000, 1_500, *first), (42, "succeeded", 1_600, 1_700, *second)],
    )

    assert [expected in problem for problem in problems] == [True]
    assert outcome["kind"] is None


def test_queued_while_the_first_was_todo_fails_even_if_the_times_look_right() -> None:
    # 去重真的沒擋住：第二筆排入（事件 2）在第一筆離開 todo（事件 3）之前；worker 的交易先開始，
    # 只看時間會以為是之後。訊息要寫得出編號與時間。
    problems, outcome = bench.judge_enqueues(
        bench.parse_enqueue_report(BOTH_QUEUED),
        [(41, "succeeded", 1_000, 1_100, 1, 3), (42, "succeeded", 1_600, 1_700, 2, 4)],
    )

    assert outcome["kind"] is None
    (problem,) = problems
    assert "去重沒擋住" in problem
    assert "41 排入是事件 1（交易開始 1000）、離開 todo 是事件 3（交易開始 1100）" in problem
    assert "42 排入是事件 2（交易開始 1600）、離開 todo 是事件 4（交易開始 1700）" in problem


def test_two_sweeps_that_are_not_the_ones_queued_fail() -> None:
    # 事件順序都對、也剛好兩筆，但其中一筆不是這兩個 enqueue 排的。
    problems, outcome = bench.judge_enqueues(
        bench.parse_enqueue_report(BOTH_QUEUED),
        [(41, "succeeded", 1_000, 1_500, 1, 2), (43, "succeeded", 1_600, 1_700, 3, 4)],
    )

    assert ["應該恰好是排入的" in problem for problem in problems] == [True]
    assert outcome["kind"] is None


@pytest.mark.parametrize("row", [0, 1])
@pytest.mark.parametrize("column", [2, 3, 4, 5])
def test_any_missing_event_id_or_time_is_not_a_proof(row: int, column: int) -> None:
    sweeps: list[Any] = [list(job) for job in TWO_SWEEPS_AFTER]
    sweeps[row][column] = None

    problems, outcome = bench.judge_enqueues(bench.parse_enqueue_report(BOTH_QUEUED), sweeps)

    assert ["證明不了" in problem for problem in problems] == [True]
    assert outcome["kind"] is None
    # 訊息列得出兩筆還有的編號與時間，缺的那一格寫「沒有」。
    shown = [["沒有" if value is None else str(value) for value in job] for job in sweeps]
    for job_id, _, deferred_us, left_us, deferred_id, left_id in shown:
        assert (
            f"{job_id} 排入是事件 {deferred_id}（交易開始 {deferred_us}）、"
            f"離開 todo 是事件 {left_id}（交易開始 {left_us}）"
        ) in problems[0]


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
        (_report_text(run2=(1_900, 7_100, 1)), ONE_SWEEP),
        (
            _report_text(out2=_enqueue_output("queued", 42), run2=(1_900, 7_100, 1)),
            TWO_SWEEPS_AFTER,
        ),
        # 排入了，但輸出裡沒有工作 ID。
        (_report_text(out1="已排入 sweep"), ONE_SWEEP),
        # 一個排入一個已經在排隊，但資料庫多一筆、或那一筆沒成功。
        (_report_text(), TWO_SWEEPS_AFTER),
        (_report_text(), [(41, "failed", 1_000, 1_500, 1, 2)]),
        ("", []),
    ],
)
def test_two_enqueues_problems(text: str, sweeps: list[Any]) -> None:
    problems, outcome = bench.judge_enqueues(bench.parse_enqueue_report(text), sweeps)

    assert problems
    assert outcome["kind"] is None


def test_overlap_needs_all_three_alive_together_by_the_watcher() -> None:
    problems, detail = bench.judge_overlap(
        bench.parse_enqueue_report(_report_text()), with_child=True
    )

    assert problems == []
    # 共同區間：max(1000, 2000, 2100)＝2100 到 min(9000, 6000, 7000)＝6000。
    assert detail["common_ns"] == 3_900
    assert detail["intervals_ns"] == {
        "enqueue_1": [2_000, 6_000],
        "enqueue_2": [2_100, 7_000],
        "child": [1_000, 9_000],
    }
    assert detail["pids"] == {"enqueue_1": 201, "enqueue_2": 202, "child": 123}
    # watcher 的取樣間隔寫進結果（最長 1.27 ms、平均 10 ms／5000 輪＝0.002 ms）。
    assert detail["watcher"] == {"rounds": 5000, "max_gap_ms": 1.27, "mean_gap_ms": 0.002}
    # 外層 shell 的時間只是參考。
    assert detail["shell_reference_ns"] == {"1": [1_900, 6_100, 0], "2": [1_900, 7_100, 0]}


def test_two_enqueues_alone_need_both_alive_together() -> None:
    # Codex N8：單獨的「兩個 enqueue」那一項也要兩者同時存活。
    text = _report_text(mode="none", child=None)

    problems, detail = bench.judge_overlap(bench.parse_enqueue_report(text), with_child=False)

    assert problems == []
    assert detail["common_ns"] == 3_900
    assert set(detail["intervals_ns"]) == {"enqueue_1", "enqueue_2"}


@pytest.mark.parametrize("with_child", [True, False])
@pytest.mark.parametrize(
    "change",
    [
        # Codex N8：外層 shell 的時間重疊（預設的 run1、run2），但 watcher 看到兩個 enqueue 錯開。
        {"proc1": (2_000, 3_000), "proc2": (3_500, 7_000)},
        # 只碰到一個點，沒有長度。
        {"proc1": (2_000, 3_500), "proc2": (3_500, 7_000)},
        # 只看到一輪（第一次看到不早於最後一次看到）、或完全沒看到（exec 之前就結束）。
        {"proc1": (3_000, 3_000)},
        {"proc2": (3_000, 2_900)},
        {"proc1": (None, None)},
        # 沒有 watcher 的紀錄。
        {"watch": False},
    ],
)
def test_enqueues_not_seen_alive_together_fail(with_child: bool, change: dict[str, Any]) -> None:
    text = _report_text(**change) if with_child else _report_text(mode="none", child=None, **change)

    problems, detail = bench.judge_overlap(bench.parse_enqueue_report(text), with_child=with_child)

    assert problems
    assert detail["common_ns"] is None or detail["common_ns"] <= 0


@pytest.mark.parametrize(
    "change",
    [
        # 子行程在兩個 enqueue 開始前就結束了（錯開）。
        {"child": (1_000, 1_900)},
        # 只碰到一個點。
        {"child": (1_000, 2_100)},
        # 沒看到子行程、看到兩個、子行程只看到一輪。
        {"child": None},
        {"extra_children": 1},
        {"child": (5_000, 4_000)},
    ],
)
def test_child_not_alive_with_both_enqueues_fails(change: dict[str, Any]) -> None:
    problems, _ = bench.judge_overlap(
        bench.parse_enqueue_report(_report_text(**change)), with_child=True
    )

    assert problems


def test_only_this_item_was_read_during_the_window() -> None:
    assert bench.judge_binding([(7, "succeeded", ITEM)], ITEM) == []
    assert bench.judge_binding([], ITEM)
    assert bench.judge_binding([(7, "succeeded", ITEM), (8, "todo", "x")], ITEM)
    assert bench.judge_binding([(7, "succeeded", "x")], ITEM)


# 這次上傳的辨認工作：id 7、started 一次在 1 µs、結束一次在 10 µs（＝1_000～10_000 ns）。
IDENTIFY_JOB = [(7, 1, 1, 1, 10)]


def _child(*, after: int | None = 1_500, gone: int | None = 9_500, pid: int = 123) -> Any:
    return bench.ProcSpan(pid, "4000", 2_000, 9_000, after, gone)


def test_child_of_this_job_is_accepted() -> None:
    assert bench.judge_child([_child()], IDENTIFY_JOB) == []
    # 剛好等於工作的開始、結束也算（資料庫的時間是交易開始的時間，不晚於真的開始／結束）。
    assert bench.judge_child([_child(after=1_000, gone=10_000)], IDENTIFY_JOB) == []


@pytest.mark.parametrize(
    ("children", "jobs", "expected"),
    [
        # Codex N9：舊工作的子行程（在這筆工作開始之前就出現了）。
        ([_child(after=500)], IDENTIFY_JOB, "開始之後才出現"),
        # watcher 第一輪就看到它：不知道它什麼時候出現的。
        ([_child(after=None)], IDENTIFY_JOB, "開始之後才出現"),
        # 工作結束時它還在、或沒看到它消失。
        ([_child(gone=12_000)], IDENTIFY_JOB, "已經消失"),
        ([_child(gone=None)], IDENTIFY_JOB, "已經消失"),
        # 看到兩個以上、或一個都沒有。
        ([_child(), _child(pid=124)], IDENTIFY_JOB, "恰好一個"),
        ([], IDENTIFY_JOB, "恰好一個"),
        # 辨認工作對不上：沒有、兩筆、開始兩次（重試過）、沒有結束。
        ([_child()], [], "恰好一筆"),
        ([_child()], [*IDENTIFY_JOB, (8, 1, 1, 1, 10)], "恰好一筆"),
        ([_child()], [(7, 2, 1, 1, 10)], "開始 2 次"),
        ([_child()], [(7, 1, 1, 0, None)], "結束 0 次"),
    ],
)
def test_child_that_is_not_this_jobs_fails(
    children: list[Any], jobs: list[Any], expected: str
) -> None:
    problems = bench.judge_child(children, jobs)

    assert any(expected in problem for problem in problems), problems


# --- 佇列：每一項開始前沒有 todo／doing 的工作 ---------------------------------------------------


def test_queue_idle_waits_for_busy_jobs_to_finish(monkeypatch: pytest.MonkeyPatch) -> None:
    answers = [[(5, "doing", "identify_upload")], [(5, "doing", "identify_upload")], []]
    monkeypatch.setattr(bench, "busy_jobs", lambda: answers.pop(0))
    monkeypatch.setattr(bench, "POLL_SECONDS", 0)

    bench.wait_queue_idle()

    assert answers == []


def test_queue_that_never_empties_fails_the_run(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(bench, "busy_jobs", lambda: [(5, "todo", "identify_upload")])
    monkeypatch.setattr(bench, "POLL_SECONDS", 0)

    with pytest.raises(bench.BenchError, match="identify_upload"):
        bench.wait_queue_idle(timeout=0)


def test_every_measurement_waits_for_an_idle_queue_first() -> None:
    # 每一項的第一句就是 wait_queue_idle()（在重啟、上傳、排工作之前）。
    import ast
    import inspect

    for name in MEASURES:
        tree = ast.parse(inspect.getsource(getattr(bench, name)))
        function = tree.body[0]
        assert isinstance(function, ast.FunctionDef)
        body = [
            node
            for node in function.body
            if not (isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant))
        ]
        assert ast.unparse(body[0]) == "wait_queue_idle()", name


def test_measurement_sql_never_changes_jobs_or_the_queue() -> None:
    source = (ROOT / "deploy" / "bench_measure.py").read_text(encoding="utf-8")

    for word in ("DELETE", "UPDATE", "INSERT", "TRUNCATE", "procrastinate_retry", "cancel_job"):
        assert word not in source, word


# --- worker 本機暫存資料夾的列舉 ---------------------------------------------------------------


@pytest.mark.parametrize(
    ("output", "code", "expected"),
    [
        ("count 0\n", 0, 0),
        ("count 3\n", 0, 3),
        # Codex N12：列舉失敗、不是資料夾、結束碼不是 0（就算印了 count 0）、舊格式、多一行。
        ("list-failed\n", 4, None),
        ("not-a-directory\n", 4, None),
        ("count 0\n", 1, None),
        ("0\n", 0, None),
        ("", 0, None),
        ("count 0\ncount 0\n", 0, None),
        ("count -1\n", 0, None),
    ],
)
def test_local_work_listing_must_succeed(output: str, code: int, expected: int | None) -> None:
    assert bench.parse_local_work(output, code) == expected


def _local_work(
    tmp_path: Path, *, fake_ls: bool = False, entries: int = 0, kind: str = "dir"
) -> Any:
    """在本機的 sh 跑 `LOCAL_WORK_SH`（TMPDIR 指到 tmp_path）；`fake_ls` 時 PATH 前面放一個會失敗的
    `ls`（先印一點東西再結束碼 2），模擬列舉失敗。"""
    tmp = tmp_path / "tmp"
    tmp.mkdir(parents=True)
    target = tmp / "radar-upload"
    if kind == "dir":
        target.mkdir()
        for index in range(entries):
            (target / f"part-{index}").write_bytes(b"x")
    elif kind == "file":
        target.write_bytes(b"x")
    path = os.environ.get("PATH", "")
    if fake_ls:
        bin_dir = tmp_path / "bin"
        bin_dir.mkdir()
        ls = bin_dir / "ls"
        ls.write_text("#!/bin/sh\necho partial\nexit 2\n", encoding="utf-8")
        ls.chmod(0o755)
        path = f"{bin_dir}:{path}"
    result = subprocess.run(
        ["sh", "-c", bench.LOCAL_WORK_SH],
        env={"TMPDIR": str(tmp), "PATH": path},
        capture_output=True,
        text=True,
        check=False,
    )
    return bench.parse_local_work(result.stdout, result.returncode)


def test_local_work_script_counts_entries(tmp_path: Path) -> None:
    assert _local_work(tmp_path / "a") == 0
    assert _local_work(tmp_path / "b", entries=2) == 2
    assert _local_work(tmp_path / "c", kind="missing") == 0


def test_local_work_script_reports_listing_failure(tmp_path: Path) -> None:
    # Codex N12：列舉失敗不能靠管線最後一個指令（`wc`）的結束碼，被當成已清空。
    assert _local_work(tmp_path / "a", fake_ls=True) is None
    assert _local_work(tmp_path / "b", kind="file") is None


def test_listing_failure_fails_the_read() -> None:
    status, problem = bench.judge_read({**GOOD_READ, "local_work_files": None}, expected_pages=3)

    assert status == "failed"
    assert problem is not None
    assert "列舉失敗" in problem


# --- 登出：只看狀態碼 ---------------------------------------------------------------------------


class _FakeResponse:
    def __init__(self, status: int, body: bytes) -> None:
        self.status = status
        self._body = body

    def __enter__(self) -> _FakeResponse:
        return self

    def __exit__(self, *_exc: object) -> None:
        return None

    def read(self) -> bytes:
        return self._body


class _FakeOpener:
    def __init__(self, result: Any) -> None:
        self.result = result
        self.requests: list[Any] = []

    def open(self, request: Any, timeout: float) -> Any:
        self.requests.append(request)
        if isinstance(self.result, BaseException):
            raise self.result
        return self.result


REAL_LOGOUT = bench.logout


@pytest.mark.parametrize(
    ("result", "expected"),
    [
        (_FakeResponse(204, b""), True),
        # Codex N13：2xx 但內容不是 JSON：不解析，照樣算登出成功。
        (_FakeResponse(200, b"<html>not json"), True),
        (_FakeResponse(500, b""), False),
        # 任何例外都記成登出失敗，不往外丟。
        (ValueError("bad body"), False),
        (RuntimeError("boom"), False),
        (OSError("refused"), False),
    ],
)
def test_logout_looks_only_at_the_status(
    monkeypatch: pytest.MonkeyPatch, result: Any, expected: bool
) -> None:
    opener = _FakeOpener(result)
    monkeypatch.setattr(bench, "_OPENER", opener)

    assert REAL_LOGOUT("test-token") is expected
    (request,) = opener.requests
    assert request.get_method() == "POST"
    assert request.full_url == bench.API_BASE + "/api/v1/auth/logout"


# --- 報表 -------------------------------------------------------------------------------------


def _run(
    status: str,
    *,
    max_current: float,
    peak: float,
    problem: str | None = None,
    oom: int = 0,
    common_ms: float | None = None,
    max_gap_ms: float | None = None,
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
        run["overlap"] = {"common_ms": common_ms, "watcher": {"max_gap_ms": max_gap_ms}}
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
                max_gap_ms=1.27,
                enqueue_kind=bench.ONE_QUEUED_ONE_ALREADY,
            ),
            _run("failed", max_current=395.0, peak=399.0, problem="工作是 failed", oom=1),
            _run(
                "ok",
                max_current=260.0,
                peak=310.0,
                common_ms=8.0,
                max_gap_ms=5.18,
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
        "1.27、5.18",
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
        *["—"] * 8,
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
    "measure_read_with_two_enqueues_llm_library",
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
    assert len(entry["calls"]) == 11 * 2  # 十一項、每項兩次
    assert report["stopped"] is None
    assert report["logout_failed"] is False
    assert all(len(runs) == 2 for runs in report["results"].values())
    assert "試跑-worker-read-text-heavy-with-two-enqueues" in report["results"]
    assert table in capsys.readouterr().out


def test_entry_with_a_failed_run_returns_one(entry: dict[str, Any]) -> None:
    entry["fail"] = 3

    assert _main(entry) == 1

    _, table = _written(entry)
    assert len(entry["calls"]) == 22  # 失敗不中止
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


@pytest.mark.parametrize(
    ("result", "logout_failed", "code"),
    [
        # Codex N13：登出回 2xx、內容不是 JSON：不解析，報告照寫、算登出成功。
        (_FakeResponse(200, b"<html>ok</html>"), False, 0),
        # 登出時丟任何例外：記 logout_failed、報告照寫、結束碼非 0。
        (ValueError("bad body"), True, 1),
        (RuntimeError("boom"), True, 1),
    ],
)
def test_entry_logout_never_skips_the_report(
    entry: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
    result: Any,
    logout_failed: bool,
    code: int,
) -> None:
    monkeypatch.setattr(bench, "logout", REAL_LOGOUT)
    monkeypatch.setattr(bench, "_OPENER", _FakeOpener(result))

    assert _main(entry) == code

    report, table = _written(entry)
    assert report["logout_failed"] is logout_failed
    assert ("## 登出失敗" in table) is logout_failed


# --- 重疊項目：用替身從量測函式本身看判定有接上 -------------------------------------------------


GOOD_DATABASE = {
    key: GOOD_READ[key]
    for key in ("job", "item_status", "page_count", "has_doi", "has_title", "tmp_deleted")
}


@pytest.fixture
def worker_measure(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """`measure_two_enqueues`、`measure_read_with_two_enqueues` 跑得起來的替身：watcher 的輸出、
    資料庫裡的 sweep 與辨認工作都從 `state` 來；`calls` 記下佇列檢查與重啟的順序。"""
    state: dict[str, Any] = {
        "watch": _report_text(),
        "sweeps": ONE_SWEEP,
        "identify": IDENTIFY_JOB,
        "calls": [],
    }

    @contextmanager
    def fake_sampling(_instance: Any) -> Any:
        result: list[Any] = []
        yield result
        result.append(_sample(max_current=200, peak=250))

    class FakeWatcher:
        returncode = 0

        def communicate(self, timeout: float | None = None) -> tuple[str, str]:
            return state["watch"], ""

        def kill(self) -> None:
            return None

    def fake_restart(service: str) -> Any:
        state["calls"].append("restart")
        return bench.Instance(service, CID, S1, 0)

    def fake_start_watcher(mode: str) -> Any:
        state["mode"] = mode
        return FakeWatcher()

    monkeypatch.setattr(bench, "wait_queue_idle", lambda: state["calls"].append("idle"))
    monkeypatch.setattr(bench, "restart", fake_restart)
    monkeypatch.setattr(bench, "max_job_id", lambda: 40)
    monkeypatch.setattr(bench, "sampling", fake_sampling)
    monkeypatch.setattr(bench, "_start_watcher", fake_start_watcher)
    monkeypatch.setattr(bench, "_read_watch_ready", lambda _watcher: None)
    monkeypatch.setattr(bench, "sweep_jobs_after", lambda _before: state["sweeps"])
    monkeypatch.setattr(bench, "check_instance", lambda _instance: [])
    monkeypatch.setattr(bench, "upload", lambda _token, _pdf: ITEM)
    monkeypatch.setattr(bench, "wait_identify", lambda _item, abort=None: dict(GOOD_DATABASE))
    monkeypatch.setattr(bench, "jobs_after", lambda _task, _before: [(7, "succeeded", ITEM)])
    monkeypatch.setattr(bench, "identify_jobs_of", lambda _item: state["identify"])
    monkeypatch.setattr(
        bench, "collect_read_outcome", lambda _item, _since, database: {**GOOD_READ, **database}
    )
    return state


KIND = bench.PdfKind("large-50mib", 3, 4, 64 * 1024)


def test_two_enqueues_measurement_passes_when_both_are_seen_together(
    worker_measure: dict[str, Any],
) -> None:
    worker_measure["watch"] = _report_text(mode="none", child=None)

    run = bench.measure_two_enqueues()

    assert run["status"] == "ok", run["problem"]
    assert run["overlap"]["common_ns"] == 3_900
    assert run["overlap"]["watcher"]["max_gap_ms"] == 1.27
    assert worker_measure["mode"] == "none"
    assert worker_measure["calls"][:2] == ["idle", "restart"]


def test_two_enqueues_measurement_fails_when_they_are_not_seen_together(
    worker_measure: dict[str, Any],
) -> None:
    # Codex N8：外層 shell 的時間重疊，但 watcher 看到兩個 enqueue 錯開。
    worker_measure["watch"] = _report_text(
        mode="none", child=None, proc1=(2_000, 3_000), proc2=(3_500, 7_000)
    )

    run = bench.measure_two_enqueues()

    assert run["status"] == "failed"
    assert "同時存活" in run["problem"]


def test_read_with_enqueues_passes_when_all_three_are_seen_together(
    worker_measure: dict[str, Any],
) -> None:
    run = bench.measure_read_with_two_enqueues("test-token", Path("x.pdf"), KIND)

    assert run["status"] == "ok", run["problem"]
    assert run["overlap"]["common_ns"] == 3_900
    assert run["identify_jobs"] == [list(job) for job in IDENTIFY_JOB]
    assert worker_measure["mode"] == "child"
    assert worker_measure["calls"][:2] == ["idle", "restart"]


@pytest.mark.parametrize(
    ("change", "expected"),
    [
        # Codex N8：兩個 enqueue 都和子行程重疊，但兩個 enqueue 彼此沒有同時存活。
        ({"proc1": (2_000, 3_000), "proc2": (3_500, 7_000)}, "同時存活"),
        # Codex N9：子行程是舊工作的（在這次的辨認工作開始之前就出現了）、或看到兩個。
        ({"child_bounds": (500, 9_500)}, "開始之後才出現"),
        ({"extra_children": 1}, "恰好一個"),
    ],
)
def test_read_with_enqueues_fails_on_watcher_problems(
    worker_measure: dict[str, Any], change: dict[str, Any], expected: str
) -> None:
    # 辨認工作在 1 µs＝1_000 ns 開始：子行程「出現在 500 之後」證明不了是這次的。
    worker_measure["watch"] = _report_text(**change)

    run = bench.measure_read_with_two_enqueues("test-token", Path("x.pdf"), KIND)

    assert run["status"] == "failed"
    assert expected in run["problem"]


# --- worker 行程先載入 Anthropic 程式庫（2026-12-19 加，做的事第 10 點） --------------------------

LIBRARY = bench.LLM_LIBRARY_EVENT
LIBRARY_ITEM = "worker-read-50mib-with-two-enqueues-llm-library"


def _library_line(**change: Any) -> str:
    record: dict[str, Any] = {
        "event": LIBRARY,
        "pid": 1,
        "anthropic_version": "2.7.0",
        "anthropic_modules": 2759,
        **change,
    }
    return json.dumps(record, ensure_ascii=False)


# worker 這次啟動開始接工作之前記的那一行（radar/entrypoints/worker/main.py）：
# 判「沒載入」的正面證據。
STARTED = json.dumps({"event": bench.WORKER_START_EVENT, "service": "worker"}, ensure_ascii=False)
# 量測腳本本來的期限（替身把它設成 0；日誌晚到的測試要用本來的，查到就提早結束、不會真的等）。
PROGRAM_LOG_TIMEOUT_SECONDS = bench.LOG_TIMEOUT_SECONDS


def test_library_record_is_accepted_when_exactly_one_line_is_there() -> None:
    log = "\n".join(["啟動中", '{"event": "別的事"}', _library_line(), "{不是 JSON"])

    problems, evidence = bench.judge_llm_library(log, expected=True)

    assert problems == []
    assert evidence == {"pid": 1, "anthropic_modules": 2759, "anthropic_version": "2.7.0"}


@pytest.mark.parametrize(
    ("log", "expected"),
    [
        ("", "0 行"),
        ('{"event": "別的事"}', "0 行"),
        (_library_line() + "\n" + _library_line(pid=7), "2 行"),
        (_library_line(pid=0), "主行程"),
        (_library_line(pid="1"), "主行程"),
        # 容器裡另一個行程（不是 worker 主行程）印的：不算。
        (_library_line(pid=7), "主行程"),
        (_library_line(anthropic_modules=0), "不對"),
        (_library_line(anthropic_modules=True), "不對"),
        (_library_line(anthropic_version=None), "沒有版本"),
    ],
)
def test_library_record_must_be_exactly_one_good_line(log: str, expected: str) -> None:
    problems, evidence = bench.judge_llm_library(log, expected=True)

    assert evidence is None
    assert len(problems) == 1
    assert expected in problems[0]


def test_other_items_must_not_have_the_library_loaded() -> None:
    # 標記沒拿掉（例如上一次中途當掉）：其他項目的這次啟動不能有那一行。
    problems, evidence = bench.judge_llm_library(_library_line(), expected=False)

    assert evidence is None
    assert len(problems) == 1
    assert "不該載入" in problems[0]
    assert bench.judge_llm_library(f"起來了\n{STARTED}\n", expected=False) == ([], None)


@pytest.mark.parametrize("log", ["", "worker 起來了", '{"event": "別的事"}'])
def test_not_loaded_needs_this_start_on_record(log: str) -> None:
    # 「這次啟動沒載入」要有正面證據（WORKER_START_EVENT 那一行）；日誌空的、只有別的行都不算。
    problems, evidence = bench.judge_llm_library(log, expected=False)

    assert evidence is None
    assert problems == [
        "無法確認這次啟動沒有載入 Anthropic 程式庫（日誌裡沒有這次啟動的「worker 啟動」那一行）"
    ]


@pytest.fixture
def worker_restart_stub(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """`restart("worker")`／`restart_with_llm_library()` 跑得起來的替身：`compose` 依指令回值
    （標記腳本回實際狀態、`logs` 回 `logs`），`calls` 記下順序。"""
    state: dict[str, Any] = {
        "marker": "off",
        "logs": "",
        "calls": [],
        "since": [],
        "rows": [3, 3, 4],
        "infos": [_info(S0), _info(S1)],
    }

    def logs(since: str) -> str:
        # `logs` 可以是一段文字（每次都回它），或「哪一次啟動（StartedAt）→ 那次的日誌」：
        # 和 `compose logs --since` 一樣只回 `since` 之後那幾次的。
        source = state["logs"]
        if isinstance(source, str):
            return source
        if isinstance(source, list):
            # 依序回：每查一次回下一段，最後一段之後一直回它（日誌晚到）。
            return str(source.pop(0) if len(source) > 1 else source[0])
        return "\n".join(text for started, text in sorted(source.items()) if started >= since)

    def compose(*args: str, **_kw: Any) -> str:
        if args[0] == "exec" and bench.LLM_LIBRARY_SH in args:
            state["calls"].append(f"marker {args[-1]}")
            state["marker"] = args[-1] if state.get("marker_works", True) else state["marker"]
            return f"marker {state['marker']}\n"
        state["calls"].append(args[0])
        if args[0] != "logs":
            return ""
        assert args[:4] == ("logs", "--no-color", "--no-log-prefix", "--since")
        assert args[5:] == ("worker",)
        state["since"].append(args[4])
        return logs(args[4])

    def container_info(_cid: str) -> Any:
        state["calls"].append("inspect")
        infos = state["infos"]
        return infos.pop(0) if len(infos) > 1 else infos[0]

    def latest_worker_row() -> int:
        rows = state["rows"]
        return int(rows.pop(0) if len(rows) > 1 else rows[0])

    monkeypatch.setattr(bench, "container_id", lambda _service: CID)
    monkeypatch.setattr(bench, "container_info", container_info)
    monkeypatch.setattr(bench, "compose", compose)
    monkeypatch.setattr(bench, "services", lambda: {"worker": {"State": "running"}})
    monkeypatch.setattr(bench, "latest_worker_row", latest_worker_row)
    monkeypatch.setattr(bench, "POLL_SECONDS", 0)
    monkeypatch.setattr(bench, "LOG_TIMEOUT_SECONDS", 0)
    monkeypatch.setattr(bench, "wait_queue_idle", lambda: state["calls"].append("idle"))
    return state


def test_worker_restart_takes_the_marker_away_first(worker_restart_stub: dict[str, Any]) -> None:
    worker_restart_stub["logs"] = STARTED

    instance = bench.restart("worker")

    assert instance == bench.Instance("worker", CID, S1, 0)
    calls = worker_restart_stub["calls"]
    # 標記在重啟之前拿掉；就緒之後看這次啟動（StartedAt S1）之後的日誌（沒有那一行）。
    assert calls[0] == "marker off"
    assert calls.index("marker off") < calls.index("restart")
    assert calls[-1] == "logs"
    assert worker_restart_stub["since"] == [S1]


def test_rerun_after_a_broken_run_only_reads_the_new_start(
    worker_restart_stub: dict[str, Any],
) -> None:
    # 上一次量到一半：標記還在、上一次啟動（S0）的日誌有那一行。這次重啟只看 S1 之後的日誌。
    worker_restart_stub["marker"] = "on"
    worker_restart_stub["logs"] = {S0: _library_line() + "\n" + STARTED, S1: STARTED}

    instance = bench.restart("worker")

    assert instance == bench.Instance("worker", CID, S1, 0)
    assert worker_restart_stub["marker"] == "off"
    assert worker_restart_stub["since"] == [S1]


def test_restart_with_the_library_reads_only_this_start(
    worker_restart_stub: dict[str, Any],
) -> None:
    # 上一次啟動（S0）也載入過：這次（S1）要自己有恰好一行，舊的那一行不算。
    worker_restart_stub["logs"] = {S0: _library_line(), S1: _library_line()}

    bench.restart_with_llm_library()

    assert set(worker_restart_stub["since"]) == {S1}


@pytest.mark.parametrize(
    ("log", "expected"),
    [
        (_library_line() + "\n" + _library_line(), "2 行"),
        (_library_line(pid=7), "主行程"),
        (_library_line(anthropic_modules=0), "不對"),
    ],
)
def test_restart_with_the_library_judges_the_record_after_ready(
    worker_restart_stub: dict[str, Any], log: str, expected: str
) -> None:
    # 就緒後等到有紀錄了，還要通過判讀（恰好一行、主行程、模組數）；錯誤來自判讀，不是逾時。
    worker_restart_stub["logs"] = log

    with pytest.raises(bench.BenchError, match=f"就緒時：.*{expected}") as caught:
        bench.restart_with_llm_library()
    assert "超過" not in str(caught.value)


def _marker_stopped_message(word: str) -> str:
    return (
        f"worker 沒在跑，沒辦法把載入標記設成 {word}（上一次量到一半可能還留著）；"
        "先執行 deploy/bench.sh up 再重跑：重跑時會先拿掉標記，worker 行程載入過就重啟"
    )


def test_marker_needs_a_running_worker(
    worker_restart_stub: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    # worker 容器停著（例如上一次量到一半被砍）：不硬跑 compose exec，停下並說要先 bench.sh up。
    # 替身的訊息和新那句不同，比對整句才分得出來是不是新那句。
    def stopped(_service: str) -> str:
        raise bench.NotRunningError("替身：compose ps 找不到 worker")

    monkeypatch.setattr(bench, "container_id", stopped)

    with pytest.raises(bench.BenchError) as caught:
        bench.restart("worker")
    assert str(caught.value) == _marker_stopped_message("off")
    assert worker_restart_stub["calls"] == []
    with pytest.raises(bench.BenchError) as caught:
        bench.worker_back_to_normal()
    assert str(caught.value) == _marker_stopped_message("off")
    assert worker_restart_stub["calls"] == []


@pytest.mark.parametrize(
    "message",
    [
        "radar-bench 的 worker 的容器 ID 不是一個 64 碼十六進位",
        "docker compose ps 失敗：替身",
    ],
)
def test_marker_keeps_other_reasons_it_cannot_find_the_worker(
    worker_restart_stub: dict[str, Any], monkeypatch: pytest.MonkeyPatch, message: str
) -> None:
    # 不是確定停著（compose 失敗、ID 不對）：照原訊息往上丟，不改成「沒在跑」、不給 bench.sh up。
    def broken(_service: str) -> str:
        raise bench.BenchError(message)

    monkeypatch.setattr(bench, "container_id", broken)

    with pytest.raises(bench.BenchError) as caught:
        bench.restart("worker")
    assert str(caught.value) == message
    assert type(caught.value) is bench.BenchError
    assert worker_restart_stub["calls"] == []


@pytest.mark.parametrize(
    ("out", "stopped"),
    [("", True), ("  \n", True), ("abc\n", False), (CID + "\n" + CID + "\n", False)],
)
def test_container_id_tells_stopped_from_other_problems(
    monkeypatch: pytest.MonkeyPatch, out: str, stopped: bool
) -> None:
    monkeypatch.setattr(bench, "compose", lambda *_args, **_kw: out)

    with pytest.raises(bench.BenchError) as caught:
        bench.container_id("worker")
    assert isinstance(caught.value, bench.NotRunningError) is stopped


@pytest.fixture
def preflight_stub(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """`preflight()` 跑得起來的替身：沒有設 Docker 目標的變數、三個服務的狀態與容器 ID 從 `state`
    來、三道保護（`radar bench check`）都過；`calls` 記下順序。"""
    state: dict[str, Any] = {
        "states": {"db": "running", "api": "running", "worker": "running"},
        "ids": [],
        "calls": [],
    }
    for variable in bench.DOCKER_TARGET_VARIABLES:
        monkeypatch.delenv(variable, raising=False)

    def container_id(service: str) -> str:
        state["calls"].append(f"id {service}")
        answer = state["ids"].pop(0) if state["ids"] else CID
        if answer is None:
            raise bench.NotRunningError(
                f"radar-bench 的 {service} 沒在跑；先執行 deploy/bench.sh up"
            )
        return str(answer)

    def compose(*args: str, **_kw: Any) -> str:
        state["calls"].append(args[0])
        return ""

    def run(command: list[str], **_kw: Any) -> Any:
        state["calls"].append("check " + command[-4])
        return subprocess.CompletedProcess(command, 0, "", "")

    monkeypatch.setattr(
        bench, "services", lambda: {name: {"State": s} for name, s in state["states"].items()}
    )
    monkeypatch.setattr(bench, "container_id", container_id)
    monkeypatch.setattr(
        bench,
        "container_info",
        lambda _cid: bench.ContainerInfo(bench.PROJECT, str(bench.ROOT), "running", S0, 0),
    )
    monkeypatch.setattr(bench, "compose", compose)
    # 只換掉腳本看到的 subprocess（三道保護那一步），不動別處的 subprocess。
    monkeypatch.setattr(bench, "subprocess", type("FakeSubprocess", (), {"run": staticmethod(run)}))
    return state


def test_preflight_stops_with_the_up_hint_when_the_worker_is_stopped(
    preflight_stub: dict[str, Any],
) -> None:
    # 從 preflight() 走：worker 停著，第一步看服務狀態就停、給 bench.sh up 的提示；
    # 不跑三道保護、不碰標記。
    preflight_stub["states"]["worker"] = "exited"

    with pytest.raises(bench.BenchError) as caught:
        bench.preflight()
    assert str(caught.value) == "radar-bench 的 worker 沒在跑；先執行 deploy/bench.sh up"
    assert preflight_stub["calls"] == []


def test_preflight_stops_with_the_up_hint_when_the_worker_stops_before_the_marker(
    preflight_stub: dict[str, Any],
) -> None:
    # 從 preflight() 走：三道保護都過了，拿掉標記之前 worker 停了（compose ps 找不到）：
    # 停下、給 bench.sh up 的提示，不硬跑 compose exec。
    preflight_stub["ids"] = [CID, CID, None]

    with pytest.raises(bench.BenchError) as caught:
        bench.preflight()
    assert str(caught.value) == _marker_stopped_message("off")
    assert preflight_stub["calls"] == [
        "id api",
        "id worker",
        "check api",
        "check worker",
        "id worker",
    ]


def test_preflight_cannot_confirm_without_this_start_on_record(
    preflight_stub: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    # 從 preflight() 走：拿掉標記之後，這次啟動的日誌查不到（空的）：停下、寫「無法確認」，
    # 不當成沒載入、不重啟。
    def compose(*args: str, **_kw: Any) -> str:
        preflight_stub["calls"].append(args[0])
        return "marker off\n" if args[0] == "exec" else ""

    monkeypatch.setattr(bench, "compose", compose)
    monkeypatch.setattr(bench, "POLL_SECONDS", 0)
    monkeypatch.setattr(bench, "LOG_TIMEOUT_SECONDS", 0)

    with pytest.raises(
        bench.BenchError, match=r"^無法確認 worker 這次啟動有沒有載入 Anthropic 程式庫"
    ):
        bench.preflight()
    assert "exec" in preflight_stub["calls"]
    assert "logs" in preflight_stub["calls"]
    assert "restart" not in preflight_stub["calls"]


@pytest.mark.parametrize("log", ["", "worker 起來了"])
def test_back_to_normal_cannot_confirm_without_this_start_on_record(
    worker_restart_stub: dict[str, Any], log: str
) -> None:
    # 這次啟動的日誌查不到正面證據：停下寫「無法確認」，不回 False（不當成沒載入）、不重啟。
    worker_restart_stub["infos"] = [_info(S0)]
    worker_restart_stub["logs"] = log

    with pytest.raises(bench.BenchError) as caught:
        bench.worker_back_to_normal()
    assert str(caught.value).startswith("無法確認 worker 這次啟動有沒有載入 Anthropic 程式庫：")
    # 訊息最後寫怎麼處理（日誌被輪替掉也走到這裡）。
    assert str(caught.value).endswith(
        "。這次啟動的日誌可能已經被輪替掉（compose.bench.yaml 每個容器只留 3 份、每份 10 MiB）："
        "先 deploy/bench.sh down 再 deploy/bench.sh up（容器重建，標記也一起消失）再重跑；"
        "up 時三道保護沒過，照 docs/bench.md「手動刪掉量測資料庫與 bench/ 底下的檔案」重建量測環境"
    )
    assert "restart" not in worker_restart_stub["calls"]
    assert worker_restart_stub["marker"] == "off"


def test_worker_restart_cannot_confirm_without_this_start_on_record(
    worker_restart_stub: dict[str, Any],
) -> None:
    # 其他項目的重啟：就緒後這次啟動的日誌空的，不能當成「沒有載入」。
    with pytest.raises(bench.BenchError, match=r"^無法確認 worker 這次啟動有沒有載入"):
        bench.restart("worker")


@pytest.mark.parametrize(
    "evidence", [STARTED, _library_line()], ids=["start-record", "library-record"]
)
def test_start_record_keeps_waiting_when_the_log_is_late(
    monkeypatch: pytest.MonkeyPatch, evidence: str
) -> None:
    # 這次啟動的紀錄晚到：第一次查是空的、第二次才有。要繼續查、第二次查到就回它，不當成查不到。
    answers = ["", evidence]
    queried: list[str] = []

    def worker_logs(since: str) -> str:
        queried.append(since)
        return answers.pop(0) if len(answers) > 1 else answers[0]

    monkeypatch.setattr(bench, "worker_logs", worker_logs)
    monkeypatch.setattr(bench, "POLL_SECONDS", 0)
    monkeypatch.setattr(bench, "LOG_TIMEOUT_SECONDS", PROGRAM_LOG_TIMEOUT_SECONDS)

    assert bench.worker_start_record(S1) == evidence
    assert queried == [S1, S1]


def test_worker_restart_keeps_waiting_when_the_start_record_is_late(
    worker_restart_stub: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    # 其他項目的重啟：就緒後第一次查日誌是空的、第二次才有「worker 啟動」：判成沒載入、重啟成功。
    monkeypatch.setattr(bench, "LOG_TIMEOUT_SECONDS", PROGRAM_LOG_TIMEOUT_SECONDS)
    worker_restart_stub["logs"] = ["", STARTED]

    assert bench.restart("worker") == bench.Instance("worker", CID, S1, 0)
    assert worker_restart_stub["since"] == [S1, S1]


def test_back_to_normal_restarts_a_worker_that_still_has_the_library(
    worker_restart_stub: dict[str, Any],
) -> None:
    # 上一次中斷後 worker 仍在跑、行程載入著程式庫（S0 那次啟動有那一行）、標記也還在：
    # 拿掉標記 → 等佇列空 → 重啟 → 新的一次啟動（S1）確認沒有載入。
    worker_restart_stub["marker"] = "on"
    worker_restart_stub["infos"] = [_info(S0), _info(S0), _info(S1)]
    worker_restart_stub["logs"] = {S0: _library_line() + "\n" + STARTED, S1: STARTED}

    assert bench.worker_back_to_normal() is True

    calls = worker_restart_stub["calls"]
    assert calls[0] == "marker off"
    assert calls.index("idle") < calls.index("restart")
    assert worker_restart_stub["marker"] == "off"
    assert worker_restart_stub["since"] == [S0, S1]


@pytest.mark.parametrize("marker", ["on", "off"])
def test_back_to_normal_leaves_a_plain_worker_alone(
    worker_restart_stub: dict[str, Any], marker: str
) -> None:
    # 這次啟動沒有載入（標記放了但還沒重啟過，或本來就沒有）：拿掉標記就好，不重啟。
    worker_restart_stub["marker"] = marker
    worker_restart_stub["infos"] = [_info(S0)]
    worker_restart_stub["logs"] = {S0: STARTED}

    assert bench.worker_back_to_normal() is False

    assert worker_restart_stub["marker"] == "off"
    assert "restart" not in worker_restart_stub["calls"]
    assert worker_restart_stub["since"] == [S0]


def test_worker_restart_fails_when_the_library_was_loaded_anyway(
    worker_restart_stub: dict[str, Any],
) -> None:
    worker_restart_stub["logs"] = _library_line()

    with pytest.raises(bench.BenchError, match="不該載入"):
        bench.restart("worker")


def test_marker_that_does_not_change_stops(worker_restart_stub: dict[str, Any]) -> None:
    worker_restart_stub["marker"] = "on"
    worker_restart_stub["marker_works"] = False

    with pytest.raises(bench.BenchError, match="沒有設成 off"):
        bench.restart("worker")
    assert "restart" not in worker_restart_stub["calls"]


def test_restart_with_the_library_puts_the_marker_first_and_needs_the_record(
    worker_restart_stub: dict[str, Any],
) -> None:
    worker_restart_stub["logs"] = _library_line()

    instance = bench.restart_with_llm_library()

    assert instance == bench.Instance("worker", CID, S1, 0)
    calls = worker_restart_stub["calls"]
    assert calls[0] == "marker on"
    assert calls.index("marker on") < calls.index("restart")


def test_restart_with_the_library_fails_without_the_record(
    worker_restart_stub: dict[str, Any],
) -> None:
    with pytest.raises(bench.BenchError, match="載入 Anthropic 程式庫的紀錄"):
        bench.restart_with_llm_library()


def test_api_restart_never_touches_the_marker(restart_stub: dict[str, Any]) -> None:
    restart_stub["infos"] = [_info(S0), _info(S1)]
    restart_stub["health"] = ["healthy"]

    bench.restart("api")

    assert "exec" not in restart_stub["calls"]
    assert "logs" not in restart_stub["calls"]


@pytest.mark.parametrize(
    "steps",
    [
        ["on", "on", "off", "off"],
        ["off", "on", "off", "on", "off"],
    ],
)
def test_marker_script_sets_and_reports_the_real_state(tmp_path: Path, steps: list[str]) -> None:
    # 在本機用暫存資料夾裡的路徑跑同一段 sh（不碰 /tmp）。標記在的時候 off 真的拿掉、不在的時候
    # on 真的放；同一個動作連做兩次結果一樣（重跑）。
    marker = tmp_path / "marker"
    script = bench.LLM_LIBRARY_SH.replace(bench.LLM_LIBRARY_MARKER, str(marker))
    assert script != bench.LLM_LIBRARY_SH

    for argument in steps:
        existed = marker.exists()
        result = subprocess.run(
            ["sh", "-c", script, "radar-bench-llm-library", argument],
            capture_output=True,
            text=True,
            check=False,
        )
        assert result.returncode == 0, result.stderr
        assert result.stdout.strip() == f"marker {argument}", (argument, existed)
        assert marker.exists() is (argument == "on"), (argument, existed)


def test_marker_script_rejects_other_arguments(tmp_path: Path) -> None:
    script = bench.LLM_LIBRARY_SH.replace(bench.LLM_LIBRARY_MARKER, str(tmp_path / "marker"))

    result = subprocess.run(
        ["sh", "-c", script, "radar-bench-llm-library", "maybe"],
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode == 2
    assert not (tmp_path / "marker").exists()
    assert subprocess.run(["sh", "-n", "-c", bench.LLM_LIBRARY_SH], check=False).returncode == 0


def test_library_measurement_restarts_with_the_library_and_keeps_the_evidence(
    worker_measure: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    def fake_restart_with_library() -> Any:
        worker_measure["calls"].append("restart-with-library")
        return bench.Instance("worker", CID, S1, 0)

    monkeypatch.setattr(bench, "restart_with_llm_library", fake_restart_with_library)
    monkeypatch.setattr(bench, "worker_logs", lambda since: _library_line() if since == S1 else "")
    monkeypatch.setattr(
        bench, "worker_back_to_normal", lambda: worker_measure["calls"].append("back") or True
    )

    run = bench.measure_read_with_two_enqueues_llm_library("test-token", Path("x.pdf"), KIND)

    assert run["status"] == "ok", run["problem"]
    assert worker_measure["calls"][:2] == ["idle", "restart-with-library"]
    # 量完（最後一件事）拿掉標記、重啟 worker 回到一般狀態。
    assert worker_measure["calls"][-1] == "back"
    assert worker_measure["calls"].count("back") == 1
    assert "restart" not in worker_measure["calls"]
    assert run["llm_library"] == {
        "pid": 1,
        "anthropic_modules": 2759,
        "anthropic_version": "2.7.0",
    }
    assert run["overlap"]["common_ns"] == 3_900


def test_library_measurement_fails_when_the_worker_started_again(
    worker_measure: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    # 量完再讀一次這次啟動的紀錄：有兩行（中間又啟動一次）就算失敗。
    monkeypatch.setattr(
        bench, "restart_with_llm_library", lambda: bench.Instance("worker", CID, S1, 0)
    )
    monkeypatch.setattr(
        bench, "worker_logs", lambda _since: _library_line() + "\n" + _library_line(pid=9)
    )
    monkeypatch.setattr(bench, "worker_back_to_normal", lambda: True)

    run = bench.measure_read_with_two_enqueues_llm_library("test-token", Path("x.pdf"), KIND)

    assert run["status"] == "failed"
    assert "2 行" in run["problem"]
    assert run["llm_library"] is None


def test_library_measurement_fails_when_the_worker_cannot_go_back(
    worker_measure: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    # 量完回不到一般狀態：這一次記失敗，量到的數字與證據照留。
    def broken() -> bool:
        raise bench.BenchError("worker 沒在跑，沒辦法把載入標記設成 off")

    monkeypatch.setattr(
        bench, "restart_with_llm_library", lambda: bench.Instance("worker", CID, S1, 0)
    )
    monkeypatch.setattr(bench, "worker_logs", lambda _since: _library_line())
    monkeypatch.setattr(bench, "worker_back_to_normal", broken)

    run = bench.measure_read_with_two_enqueues_llm_library("test-token", Path("x.pdf"), KIND)

    assert run["status"] == "failed"
    assert (
        run["problem"] == "量完之後 worker 沒回到一般狀態：worker 沒在跑，沒辦法把載入標記設成 off"
    )
    assert run["llm_library"] == {"pid": 1, "anthropic_modules": 2759, "anthropic_version": "2.7.0"}
    assert run["peak_since_restart_mib"] is not None


def test_library_measurement_keeps_the_numbers_when_going_back_raises_something_else(
    worker_measure: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    # 收拾時丟出不是 BenchError 的錯：這一次照樣記失敗，量到的數字與證據照留（不往上丟、不被
    # measure_plan 記成「量測中途停下」）。
    def broken() -> bool:
        raise RuntimeError("替身：收拾時出錯")

    monkeypatch.setattr(
        bench, "restart_with_llm_library", lambda: bench.Instance("worker", CID, S1, 0)
    )
    monkeypatch.setattr(bench, "worker_logs", lambda _since: _library_line())
    monkeypatch.setattr(bench, "worker_back_to_normal", broken)

    run = bench.measure_read_with_two_enqueues_llm_library("test-token", Path("x.pdf"), KIND)

    assert run["status"] == "failed"
    assert run["problem"] == "量完之後 worker 沒回到一般狀態：RuntimeError：替身：收拾時出錯"
    assert run["llm_library"] == {"pid": 1, "anthropic_modules": 2759, "anthropic_version": "2.7.0"}
    assert run["peak_since_restart_mib"] is not None
    assert run["overlap"]["common_ns"] == 3_900


def test_plain_read_with_enqueues_never_loads_the_library(
    worker_measure: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    def forbidden() -> Any:
        raise AssertionError("沒載入的那一項不能用 restart_with_llm_library")

    monkeypatch.setattr(bench, "restart_with_llm_library", forbidden)

    run = bench.measure_read_with_two_enqueues("test-token", Path("x.pdf"), KIND)

    assert run["status"] == "ok", run["problem"]
    assert "llm_library" not in run


def test_library_item_is_the_last_one_and_the_others_keep_their_order(
    entry: dict[str, Any],
) -> None:
    assert _main(entry) == 0

    report, _ = _written(entry)
    assert list(report["results"]) == [
        f"試跑-{name}"
        for name in (
            "api-idle",
            "api-receive-50mib",
            "worker-idle",
            "worker-read-50mib",
            "worker-two-enqueues",
            "worker-read-50mib-with-two-enqueues",
            "worker-read-images-many",
            "worker-read-images-huge",
            "worker-read-text-heavy",
            "worker-read-text-heavy-with-two-enqueues",
            LIBRARY_ITEM,
        )
    ]
    assert entry["calls"][-2:] == ["measure_read_with_two_enqueues_llm_library"] * 2
    assert "measure_read_with_two_enqueues_llm_library" not in entry["calls"][:-2]


def _loaded(**change: Any) -> Any:
    run = _run("ok", **change)
    run["llm_library"] = {"pid": 1, "anthropic_modules": 2759, "anthropic_version": "2.7.0"}
    return run


def test_report_lists_the_library_evidence_and_the_difference() -> None:
    # 兩邊各兩次成功、最少的都不是第一次：比的是各自成功輪次的最小值。
    results = {
        "worker-read-50mib-with-two-enqueues": [
            _run("ok", max_current=300.0, peak=310.0),
            _run("ok", max_current=360.0, peak=373.5),
        ],
        LIBRARY_ITEM: [
            _loaded(max_current=350.0, peak=360.0),
            _loaded(max_current=380.0, peak=390.0),
            {**_run("failed", max_current=400.0, peak=400.0, problem="OOM", oom=1), "oom_kill": 3},
        ],
    }

    table = bench.summarize(_report(results))
    lines = table.splitlines()

    assert (
        "## worker 行程先載入 Anthropic 程式庫（只 import，不建 client、不送請求；量到的是下限）"
    ) in lines
    assert any("留安全距離" in line for line in lines)
    assert f"- {LIBRARY_ITEM} 第 1 次：Anthropic 2.7.0、2759 個模組、worker 行程 PID 1" in lines
    assert f"- {LIBRARY_ITEM} 第 2 次：Anthropic 2.7.0、2759 個模組、worker 行程 PID 1" in lines
    assert not any(line.startswith(f"- {LIBRARY_ITEM} 第 3 次：Anthropic") for line in lines)
    # OOM 的那一次：列出已經量到的峰值與 OOM。
    assert (
        f"- {LIBRARY_ITEM} 第 3 次失敗：memory.peak 400.0 MiB、取樣最大值 400.0 MiB、"
        "剩餘 0.0 MiB、OOM 1／3"
    ) in lines
    assert (
        "- 和沒載入的 worker-read-50mib-with-two-enqueues 比（只比較成功的輪次）："
        "最少剩餘 26.5 → 10.0 MiB（少了 16.5 MiB）"
    ) in lines
    # 新項目照樣是表裡的一列（成功 2／3），失敗的那次列在「失敗」。
    assert _row(table, LIBRARY_ITEM)[:2] == [LIBRARY_ITEM, "2／3"]
    assert f"- {LIBRARY_ITEM} 第 3 次：OOM" in lines


def test_report_lists_the_numbers_when_every_run_failed() -> None:
    results = {
        "worker-read-50mib-with-two-enqueues": [_run("ok", max_current=360.0, peak=373.5)],
        LIBRARY_ITEM: [
            {**_run("failed", max_current=399.0, peak=400.0, problem="OOM", oom=2), "oom_kill": 5},
            {"status": "failed", "problem": "量測中途停下：worker 沒在跑"},
        ],
    }

    library = bench.llm_library_summary(results)

    assert library == [
        f"- {LIBRARY_ITEM} 第 1 次失敗：memory.peak 400.0 MiB、取樣最大值 399.0 MiB、"
        "剩餘 0.0 MiB、OOM 2／5",
        f"- {LIBRARY_ITEM} 第 2 次失敗：沒有量到記憶體數字（中途停下，見「失敗」）",
        f"- {LIBRARY_ITEM}：沒有成功的一次，不比較（失敗那幾次的數字見上）",
    ]


@pytest.mark.parametrize(
    ("change", "expected"),
    [
        (
            {"max_current_mib": None, "remaining_mib": None},
            "memory.peak 400.0 MiB、取樣最大值 —、剩餘 —、OOM 1／0",
        ),
        (
            {"peak_since_restart_mib": None, "oom_kill": None},
            "memory.peak —、取樣最大值 399.0 MiB、剩餘 0.0 MiB、OOM 1／—",
        ),
        (
            {"peak_since_restart_mib": None, "max_current_mib": None, "remaining_mib": None},
            "memory.peak —、取樣最大值 —、剩餘 —、OOM 1／0",
        ),
    ],
)
def test_report_lists_partial_numbers_of_a_failed_run(
    change: dict[str, Any], expected: str
) -> None:
    # 只量到一部分記憶體數字（某幾欄是空的）：失敗那一行照列已知的數字與 OOM，空的寫「—」，不丟錯。
    failed = {
        **_run("failed", max_current=399.0, peak=400.0, problem="OOM", oom=1),
        "oom_kill": 0,
        **change,
    }

    library = bench.llm_library_summary({LIBRARY_ITEM: [failed]})
    report = bench.summarize(_report({LIBRARY_ITEM: [failed]}))

    line = f"- {LIBRARY_ITEM} 第 1 次失敗：{expected}"
    assert library[0] == line
    # 整份報表也要有這一行（不是只有小節的函式回得出來）。
    assert line in report.splitlines()


@pytest.mark.parametrize(
    ("results", "expected"),
    [
        ({LIBRARY_ITEM: [_run("failed", max_current=400.0, peak=400.0)]}, "沒有成功的一次"),
        ({LIBRARY_ITEM: [_run("ok", max_current=300.0, peak=320.0)]}, "沒有 worker-read"),
    ],
)
def test_report_says_when_there_is_nothing_to_compare(
    results: dict[str, Any], expected: str
) -> None:
    library = bench.llm_library_summary(results)

    assert any(expected in line for line in library)


def test_every_measure_function_is_in_measures() -> None:
    # `test_every_measurement_waits_for_an_idle_queue_first` 掃的是 `MEASURES`；它要涵蓋腳本裡
    # 每一個量測項目函式（`measure_plan` 是跑 plan 的，不是一項）。
    found = {
        name
        for name, value in vars(bench).items()
        if name.startswith("measure_") and callable(value) and name != "measure_plan"
    }
    assert found == set(MEASURES)


def test_report_has_no_library_section_without_the_item() -> None:
    table = bench.summarize(_report({"worker-idle": [_run("ok", max_current=90.0, peak=95.0)]}))

    assert "Anthropic" not in table
