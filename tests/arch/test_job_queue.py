"""背景工作的架構規則（AD-14、AD-15、ADR-0004、ADR-0019）：

- 凍結的 Procrastinate SQL 和安裝的套件一字不差，版本對得上。
- worker 登記的每個工作都在 `JOBS`、佇列一致、參數只有 `*_id: UUID`；壞簽名登記不進去。
- worker 沒有任何 Procrastinate 週期任務。
- `deploy/crontab` 只呼叫 `radar enqueue`，和 `JOBS` 的排程一一對應。
- `deploy/crontab` 任兩行不在同一分鐘啟動（2026-12-10 錯開排程）。
- 有 `status` 欄的表，不是在 sweep 的登記清單裡，就是在例外清單裡寫明理由。
"""

import ast
import importlib.metadata
import importlib.resources
import inspect
import itertools
import re
import uuid
from pathlib import Path

import psycopg
import pytest

from radar.adapters.jobs import InvalidJobSignatureError, register_job
from radar.domain.jobs import JOBS, JobSpec, Queue, find_job, scheduled_jobs
from radar.domain.settings import Settings, heartbeat_url_field
from radar.domain.sweep import SWEEP_REGISTRY
from radar.entrypoints.bootstrap import build_worker
from radar.entrypoints.worker.tasks import register_tasks
from tests.database import OWNER_ROLE, ROOT, TestDatabase

PROCRASTINATE_VERSION = "3.11.0"
FROZEN_SQL = ROOT / "migrations" / "procrastinate" / f"schema-{PROCRASTINATE_VERSION}.sql"
FROZEN_MARKER = "-- ===== 以下是套件原檔，一字不改 =====\n"
CRONTAB = ROOT / "deploy" / "crontab"
# crontab 每一行的指令：在開著的 worker 容器裡執行 radar enqueue（不另開容器）。
ENQUEUE_COMMAND = re.compile(
    r"docker compose --project-directory /opt/research-radar exec -T worker"
    r" radar enqueue (?P<schedule>[a-z][a-z0-9-]*)"
    r" 2>&1 \| logger -t radar-cron"
)
CRON_FIELD = r"[0-9*/,-]+"
CRON_LINE = re.compile(rf"(?P<when>(?:{CRON_FIELD}\s+){{4}}{CRON_FIELD})\s+(?P<command>.+)")

# 有 status 欄、但不由 sweep 掃的表，要寫明理由。
STATUS_TABLE_EXCEPTIONS: dict[str, str] = {
    "procrastinate_jobs": (
        "Procrastinate 自己的佇列表；卡在執行中的工作由 sweep 的 stalled job 重試處理，"
        "不是登記清單的狀態表"
    ),
    "snapshot": (
        "在每週更新的套用交易裡建立並發佈（ADR-0026），交易外看不到建立中的快照，沒有會卡住的"
        "中間狀態；推進它的是已登記的 weekly_run（抓完待套用時仍是 fetching，由 sweep 補排）"
    ),
    "derivation_run": (
        "LLM 呼叫的來歷（Story 2.2、ADR-0030）：卡在 running 時不是重新排入工作，而是由 sweep 的"
        "另一步（expire_stale_runs）判定逾時改成 failed、留給下一次再跑（已存下輸出的標成"
        " llm_result_pending，下一次接續、不再呼叫模型）；Batch 的跟著批次走"
    ),
    "zh_summary": "AI 表頭表（ADR-0015）：status 是結果的版本狀態，沒有會卡住的中間狀態",
    "classification": "AI 表頭表（ADR-0015）：status 是結果的版本狀態，沒有會卡住的中間狀態",
    "research_model": "AI 表頭表（ADR-0015）：status 是結果的版本狀態，沒有會卡住的中間狀態",
}

SETTINGS = Settings.model_validate({"database_url": "postgresql://radar_app@db:5432/radar"})


# --- 凍結的 SQL ---------------------------------------------------------------------------


def test_installed_procrastinate_matches_frozen_version() -> None:
    assert importlib.metadata.version("procrastinate") == PROCRASTINATE_VERSION
    pyproject = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    assert f'"procrastinate=={PROCRASTINATE_VERSION}"' in pyproject


def test_frozen_sql_is_the_package_schema_verbatim() -> None:
    package_sql = (
        importlib.resources.files("procrastinate").joinpath("sql/schema.sql").read_text("utf-8")
    )
    frozen = FROZEN_SQL.read_text(encoding="utf-8")

    header, marker, body = frozen.partition(FROZEN_MARKER)
    assert marker, "凍結檔要有原檔開始的分隔線"
    assert body == package_sql
    assert "MIT" in header
    assert PROCRASTINATE_VERSION in header


def test_migration_runs_the_frozen_file_without_importing_procrastinate() -> None:
    migration = (ROOT / "migrations" / "versions" / "0002_procrastinate_schema.py").read_text(
        encoding="utf-8"
    )

    assert f"schema-{PROCRASTINATE_VERSION}.sql" in migration
    assert not re.search(r"^\s*(import|from)\s+procrastinate", migration, re.MULTILINE)
    # 遷移自己不建擴充套件（凍結檔頭的 plpgsql 是 PostgreSQL 內建、已存在，只發 NOTICE）。
    tree = ast.parse(migration)
    docstring = ast.get_docstring(tree, clean=False)
    literals = [
        node.value
        for node in ast.walk(tree)
        if isinstance(node, ast.Constant)
        and isinstance(node.value, str)
        and node.value != docstring
    ]
    assert not [text for text in literals if "EXTENSION" in text.upper()]


# --- worker 登記的工作 --------------------------------------------------------------------


def _registered_tasks() -> dict[str, object]:
    """正式的 worker 登記的工作（不連線）；不含 Procrastinate 內建的工作。"""
    parts = build_worker(SETTINGS, queue_pool_size=2, app_pool_size=3, heartbeat_urls={})
    register_tasks(parts.job_app.app, parts, SETTINGS)
    app = parts.job_app.app
    assert app.periodic_registry.periodic_tasks == {}
    return {name: task for name, task in app.tasks.items() if not task.name.startswith("builtin:")}


def test_worker_registers_exactly_the_jobs_list() -> None:
    assert set(_registered_tasks()) == {job.name for job in JOBS}


def test_every_registered_job_takes_only_uuid_ids_on_its_queue() -> None:
    for name, task in _registered_tasks().items():
        job = find_job(name)
        assert getattr(task, "queue") == job.queue.value, name  # noqa: B009
        func = inspect.unwrap(getattr(task, "func"))  # noqa: B009
        for parameter in inspect.signature(func, eval_str=True).parameters.values():
            assert parameter.name.endswith("_id"), (name, parameter.name)
            assert parameter.annotation is uuid.UUID, (name, parameter.name)


def test_register_job_rejects_bad_signature() -> None:
    parts = build_worker(SETTINGS, queue_pool_size=2, app_pool_size=3, heartbeat_urls={})

    def identify_upload(upload_item_id: str) -> None:
        pass

    with pytest.raises(InvalidJobSignatureError):
        register_job(
            parts.job_app.app,
            JobSpec("identify_upload", Queue.PDF),
            identify_upload,
            max_retries=0,
            retry_wait=1,
        )


def test_no_periodic_tasks_anywhere_in_radar() -> None:
    offenders = [
        str(path.relative_to(ROOT))
        for path in sorted((ROOT / "radar").rglob("*.py"))
        if ".periodic(" in path.read_text(encoding="utf-8")
    ]
    assert offenders == []


# --- crontab ------------------------------------------------------------------------------


def _crontab_schedules() -> list[str]:
    schedules: list[str] = []
    for line in CRONTAB.read_text(encoding="utf-8").splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        match = CRON_LINE.fullmatch(stripped)
        assert match, f"不是排程行：{line}"
        command = ENQUEUE_COMMAND.fullmatch(match["command"])
        assert command, f"crontab 只能呼叫 radar enqueue：{line}"
        schedules.append(command["schedule"])
    return schedules


def test_crontab_matches_scheduled_jobs_one_to_one() -> None:
    schedules = _crontab_schedules()

    assert len(schedules) == len(set(schedules))
    assert sorted(schedules) == sorted(job.check for job in scheduled_jobs())


def test_weekly_update_runs_once_a_week() -> None:
    # Story 1.11：分、時是固定的一個數字，日、月是 `*`，星期是一個值（0–7）→ 一週剛好一次。
    # 時間本身（UTC 週日 19:00＝台北週一 03:00）由 Story 3.19 確認主機時區時再看，這裡不寫死。
    lines = [
        line
        for line in CRONTAB.read_text(encoding="utf-8").splitlines()
        if line.endswith(" radar enqueue weekly-update 2>&1 | logger -t radar-cron")
    ]
    assert len(lines) == 1
    match = CRON_LINE.fullmatch(lines[0].strip())
    assert match
    minute, hour, day, month, weekday = match["when"].split()
    assert minute.isdigit()
    assert 0 <= int(minute) <= 59
    assert hour.isdigit()
    assert 0 <= int(hour) <= 23
    assert (day, month) == ("*", "*")
    assert weekday.isdigit()
    assert 0 <= int(weekday) <= 7


def test_sweep_runs_every_15_minutes() -> None:
    lines = [
        line
        for line in CRONTAB.read_text(encoding="utf-8").splitlines()
        if line.endswith(" sweep 2>&1 | logger -t radar-cron")
    ]
    assert len(lines) == 1
    # 起點從 0 分改成 5 分（5、20、35、50 分），仍是每 15 分鐘一次（Kevin 2026-12-10 決定錯開）。
    assert lines[0].startswith("5-59/15 * * * * ")


# 一個欄位裡逗號分開的每一項：`*`、`*/n`、`a`、`a-b`、`a-b/n`
# （`a/n` 這種寫法各家 cron 不一樣，不認）。
CRON_ITEM = re.compile(r"(?P<span>\*|(?P<start>\d+)(?:-(?P<end>\d+))?)(?:/(?P<step>\d+))?")


def _expand_cron_field(field: str, low: int, high: int) -> set[int]:
    values: set[int] = set()
    for item in field.split(","):
        match = CRON_ITEM.fullmatch(item)
        assert match, f"這條測試認不得這種寫法：{field}"
        if match["span"] == "*":
            start, end = low, high
        elif match["end"] is not None:
            start, end = int(match["start"]), int(match["end"])
        else:
            assert match["step"] is None, f"這條測試認不得這種寫法：{field}"
            start = end = int(match["start"])
        step = int(match["step"]) if match["step"] is not None else 1
        assert step >= 1, f"間隔不能是 0：{field}"
        assert low <= start <= end <= high, (
            f"範圍不對（要在 {low}–{high}、前面不大於後面）：{field}"
        )
        values.update(range(start, end + 1, step))
    return values


def _cron_minutes_in_a_week(when: str) -> set[tuple[int, int, int]]:
    """把一行的時間欄展開成一週內會啟動的每一個（星期, 時, 分）；星期 0 與 7 都是週日。"""
    fields = when.split()
    assert len(fields) == 5, f"時間欄要有五個欄位：{when}"
    minute, hour, day, month, weekday = fields
    assert (day, month) == ("*", "*"), f"這條測試還不會算日、月：{when}"
    weekdays = {0 if value == 7 else value for value in _expand_cron_field(weekday, 0, 7)}
    hours = _expand_cron_field(hour, 0, 23)
    minutes = _expand_cron_field(minute, 0, 59)
    return {(d, h, m) for d in weekdays for h in hours for m in minutes}


def _cron_clashes(entries: list[tuple[str, str]]) -> list[str]:
    """entries 是（排程名稱, 時間欄）。回傳每一組在同一個（星期, 時, 分）啟動的兩行；
    沒有時是空清單。"""
    expanded = [(name, when, _cron_minutes_in_a_week(when)) for name, when in entries]
    return [
        f"{first}（{first_when}）和 {second}（{second_when}）"
        f"在（星期, 時, 分）{sorted(times & other)[:3]} 同時啟動"
        for (first, first_when, times), (second, second_when, other) in itertools.combinations(
            expanded, 2
        )
        if times & other
    ]


def _crontab_entries() -> list[tuple[str, str]]:
    entries: list[tuple[str, str]] = []
    for line in CRONTAB.read_text(encoding="utf-8").splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        match = CRON_LINE.fullmatch(stripped)
        assert match, f"不是排程行：{line}"
        command = ENQUEUE_COMMAND.fullmatch(match["command"])
        assert command, f"crontab 只能呼叫 radar enqueue：{line}"
        entries.append((command["schedule"], match["when"]))
    return entries


@pytest.mark.parametrize(
    ("when", "expected"),
    [
        (
            "5-59/15 * * * *",
            {(d, h, m) for d in range(7) for h in range(24) for m in (5, 20, 35, 50)},
        ),
        ("*/20 3 * * *", {(d, 3, m) for d in range(7) for m in (0, 20, 40)}),
        ("0 18 * * *", {(d, 18, 0) for d in range(7)}),
        ("0 19 * * 0", {(0, 19, 0)}),
        ("0 19 * * 7", {(0, 19, 0)}),
        ("0 19 * * 0,7", {(0, 19, 0)}),
        ("0 19 * * 6-7", {(6, 19, 0), (0, 19, 0)}),
        ("1,2 4-5 * * 1-2", {(d, h, m) for d in (1, 2) for h in (4, 5) for m in (1, 2)}),
        (
            "1,5-9/2 * * * *",
            {(d, h, m) for d in range(7) for h in range(24) for m in (1, 5, 7, 9)},
        ),
    ],
)
def test_cron_time_expansion_reads_the_forms_used_in_the_crontab(
    when: str, expected: set[tuple[int, int, int]]
) -> None:
    assert _cron_minutes_in_a_week(when) == expected


@pytest.mark.parametrize(
    ("when", "reason"),
    [
        ("0 0 1 * *", "不會算日、月"),
        ("0 0 * 1 *", "不會算日、月"),
        ("5/15 * * * *", "認不得"),
        ("1, * * * *", "認不得"),
        ("*/0 * * * *", "間隔不能是 0"),
        ("60 * * * *", "範圍不對"),
        ("10-5 * * * *", "範圍不對"),
        ("0 24 * * *", "範圍不對"),
        ("0 0 * * 8", "範圍不對"),
        ("0 0 * * 5-1", "範圍不對"),
        ("0 0 * *", "五個欄位"),
    ],
)
def test_cron_time_expansion_refuses_what_it_cannot_count(when: str, reason: str) -> None:
    with pytest.raises(AssertionError, match=reason):
        _cron_minutes_in_a_week(when)


@pytest.mark.parametrize(
    ("entries", "pair"),
    [
        ([("sweep", "*/15 * * * *"), ("poll-batches", "*/15 * * * *")], ("sweep", "poll-batches")),
        ([("sweep", "5-59/15 * * * *"), ("backup", "5 18 * * *")], ("sweep", "backup")),
        (
            [("poll-batches", "10-59/15 * * * *"), ("weekly-update", "10 19 * * 0")],
            ("poll-batches", "weekly-update"),
        ),
        ([("weekly-update", "0 19 * * 0"), ("other", "0 19 * * 7")], ("weekly-update", "other")),
        ([("a", "1,5-9/2 * * * *"), ("b", "7 3 * * 2")], ("a", "b")),
    ],
)
def test_clash_check_catches_two_lines_in_the_same_minute(
    entries: list[tuple[str, str]], pair: tuple[str, str]
) -> None:
    # 守門本身要抓得到重疊：用假的排程（不讀 deploy/crontab）。
    clashes = _cron_clashes(entries)

    assert len(clashes) == 1
    assert clashes[0].startswith(f"{pair[0]}（")
    assert f"和 {pair[1]}（" in clashes[0]


def test_clash_check_passes_the_staggered_schedules() -> None:
    entries = [
        ("sweep", "5-59/15 * * * *"),
        ("weekly-update", "0 19 * * 0"),
        ("poll-batches", "10-59/15 * * * *"),
        ("backup", "0 18 * * *"),
    ]

    assert _cron_clashes(entries) == []


def test_no_two_cron_lines_start_in_the_same_minute() -> None:
    # 2026-12-10 在量測環境量到同時兩個 `radar enqueue` 讓 worker 容器到約 290 MB（上限 400），
    # Kevin 決定錯開（ADR-0004「2026-12-10 更新：排程錯開」）：
    # 任兩行在一週內不能有同一個（星期, 時, 分）。
    entries = _crontab_entries()

    assert len(entries) == len(scheduled_jobs())
    assert _cron_clashes(entries) == []


def test_every_schedule_has_its_own_heartbeat_setting() -> None:
    fields = {heartbeat_url_field(job.check) for job in scheduled_jobs()}
    assert fields <= set(Settings.model_fields)
    declared = {name for name in Settings.model_fields if name.startswith("heartbeat_url_")}
    assert declared == fields


# --- sweep 的登記清單 ---------------------------------------------------------------------


def test_registry_jobs_are_in_jobs_list() -> None:
    for entry in SWEEP_REGISTRY:
        assert entry.job in JOBS, entry


def test_registry_jobs_take_exactly_the_row_id_parameter() -> None:
    # sweep 重新排入時只帶 `<表名>_id`；登記的工作參數不一樣，每次補排都會 TypeError。
    tasks = _registered_tasks()
    for entry in SWEEP_REGISTRY:
        task = tasks[entry.job.name]
        func = inspect.unwrap(getattr(task, "func"))  # noqa: B009
        parameters = tuple(inspect.signature(func, eval_str=True).parameters)
        assert parameters == (entry.id_parameter,), entry


def _status_tables(connection: psycopg.Connection) -> set[str]:
    rows = connection.execute(
        "SELECT c.relname FROM pg_attribute a"
        " JOIN pg_class c ON c.oid = a.attrelid"
        " JOIN pg_namespace n ON n.oid = c.relnamespace"
        " WHERE n.nspname = 'public' AND c.relkind IN ('r', 'p')"
        " AND a.attname = 'status' AND a.attnum > 0 AND NOT a.attisdropped"
    ).fetchall()
    return {str(row[0]) for row in rows}


def status_table_problems(
    connection: psycopg.Connection, registered: set[str], exceptions: dict[str, str]
) -> list[str]:
    """回傳每一條違規；沒有違規時是空清單。"""
    tables = _status_tables(connection)
    problems = [
        f"{table}：有 status 欄，但不在 sweep 的登記清單，也不在例外清單"
        for table in sorted(tables - registered - set(exceptions))
    ]
    problems += [
        f"{table}：在例外清單裡，但資料庫沒有這張有 status 欄的表"
        for table in sorted(set(exceptions) - tables)
    ]
    problems += [f"{table}：例外沒有寫理由" for table, why in exceptions.items() if not why.strip()]
    return problems


def test_every_status_table_is_swept_or_excused(migrated_database: TestDatabase) -> None:
    registered = {entry.table for entry in SWEEP_REGISTRY}
    with migrated_database.connect(OWNER_ROLE) as connection:
        assert status_table_problems(connection, registered, STATUS_TABLE_EXCEPTIONS) == []


def test_status_table_check_catches_unregistered_table(migrated_database: TestDatabase) -> None:
    # 證明守門真的擋得住：在交易裡建一張有 status 欄的表，檢查完整個退回。
    # 已經登記的真的狀態表（例如 weekly_run）照樣算登記過，只有新建的這張沒有。
    already = {entry.table for entry in SWEEP_REGISTRY}
    with migrated_database.connect(OWNER_ROLE, autocommit=False) as connection:
        try:
            connection.execute(
                "CREATE TABLE weekly_probe (id uuid PRIMARY KEY DEFAULT uuidv7(), status text)"
            )
            problems = status_table_problems(connection, already, STATUS_TABLE_EXCEPTIONS)
            registered = status_table_problems(
                connection, {"weekly_probe", *already}, STATUS_TABLE_EXCEPTIONS
            )
        finally:
            connection.rollback()

    assert problems == ["weekly_probe：有 status 欄，但不在 sweep 的登記清單，也不在例外清單"]
    assert registered == []


def test_crontab_file_is_the_only_schedule_file() -> None:
    deploy = ROOT / "deploy"
    names = {path.name for path in deploy.iterdir() if path.is_file()}
    assert "crontab" in names
    assert not (deploy / ".gitkeep").exists()
    assert not list(Path(ROOT / "radar").rglob("crontab*"))
