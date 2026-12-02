"""帳本記不屬於論文的呼叫（`paper_id` 是 NULL，遷移 0027、epic-4g PR A）對真的 PostgreSQL：

- 寫得進去：`create_paperless_derivation_run` 用應用程式角色寫一筆 `running`、
  `input_kind = 'query'`；同一份輸入同時兩筆也寫得進去（`uq_derivation_run_running` 不把兩個
  NULL 當成相同，刻意不擋）。
- 預算：沒有論文的帳照樣算進本月花費（`get_budget_status` 走真的 SQL）；`query_translate` 花到
  每月 1 美元只擋它自己，熔斷照舊擋全部（含 `query_translate`），沒有論文的帳也推得到熔斷線。
- `radar costs` 多一列 `query_translate`，沒有論文的帳算進那一列與合計。
- Batch 預留的兩句 SQL：沒有論文的 run（就算被放進批次）不會讓查詢出錯或漏算。
- 以論文為鍵的讀取（`should_run` 用的 running／可接續、AI 區塊的呼叫方式、依 id 讀 run）看不到沒有
  論文的列；`sweep` 照樣把逾時的收成 `failed`；`radar runs report` 不列它們。

帳本是假的：run 經 repo 寫、`llm_call` 用超級使用者寫（`created_at` 指定在要的時間），不呼叫模型。
"""

import logging
import shutil
import uuid
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest
from typer.testing import CliRunner, Result

import radar.entrypoints.cli as cli
from radar.config import load_budget_config
from radar.domain.ai_outputs import CallMode, LlmTask, NewPaperlessRun, RunKey
from radar.domain.budget import BUDGET_TIMEZONE, BudgetConfig
from radar.domain.errors import ErrorCode
from radar.domain.run_reports import RunScope
from radar.domain.viewer import SystemViewer
from radar.repo.ai_outputs import list_run_outcomes
from radar.repo.db import Database
from radar.repo.llm_batches import (
    create_batch_item,
    create_batch_submission,
    list_batch_reservations_ahead_by_task,
    list_llm_spending_and_reservations_by_task,
)
from radar.repo.llm_ledger import (
    create_paperless_derivation_run,
    find_derivation_run,
    find_resumable_derivation_run_id,
    find_running_call_mode,
    find_running_derivation_run_id,
    update_derivation_run_failed_or_pending,
    update_derivation_run_resumed,
    update_derivation_run_succeeded,
)
from radar.services.budget import BudgetGuard, get_budget_status
from radar.services.llm_gateway import expire_stale_runs
from tests.database import ROOT, TestDatabase, migrate
from tests.llm_support import create_paper, execute, insert_ledger

TAIPEI = BUDGET_TIMEZONE
NOW = datetime(2026, 11, 15, 12, 0, tzinfo=TAIPEI)
MODEL = "claude-haiku-5-5"
SHA = "b" * 64
SYSTEM = SystemViewer()

runner = CliRunner()


@pytest.fixture
def db(fresh_database: TestDatabase) -> TestDatabase:
    migrate(fresh_database)
    return fresh_database


@pytest.fixture
def database(db: TestDatabase) -> Database:
    return Database(db.app_url, connect_timeout=5, pool_size=4)


@pytest.fixture
def paper_id(database: Database) -> uuid.UUID:
    return create_paper(database)


@pytest.fixture
def budget() -> BudgetConfig:
    """真的 `config/budget.yaml`：熔斷線 50、`query_translate` 每月 1 美元。"""
    return load_budget_config({"RADAR_CONFIG_DIR": str(ROOT / "config")})


def _new_run(task: LlmTask = LlmTask.QUERY_TRANSLATE) -> NewPaperlessRun:
    return NewPaperlessRun(
        task=task,
        prompt_version=1,
        prompt_sha256=SHA,
        model=MODEL,
        input_sha256=SHA,
        params={"max_tokens": 64},
        code_version="test",
        call_mode=CallMode.INTERACTIVE,
        eval_run_id=None,
    )


def _paperless_run(database: Database, task: LlmTask = LlmTask.QUERY_TRANSLATE) -> uuid.UUID:
    with database.transaction() as connection:
        return create_paperless_derivation_run(connection, _new_run(task))


def _paperless_ledger(
    db: TestDatabase,
    database: Database,
    task: LlmTask,
    cost: str,
    at: datetime,
) -> uuid.UUID:
    """一筆做完的、沒有論文的 run（經 repo 寫）加一筆 `llm_call`（`created_at`＝`at`）。"""
    run_id = _paperless_run(database, task)
    with database.transaction() as connection:
        assert update_derivation_run_succeeded(connection, run_id)
    execute(
        db,
        "INSERT INTO llm_call (run_id, input_tokens, output_tokens, cache_creation_input_tokens,"
        " cache_read_input_tokens, cost_usd, price_tier, is_batch, created_at)"
        " VALUES (%s, 0, 0, 0, 0, %s, 'standard', false, %s)",
        run_id,
        Decimal(cost),
        at,
    )
    return run_id


def _save_output(db: TestDatabase, run_id: uuid.UUID) -> None:
    """給還在跑的 run 一筆存下輸出的 `llm_call`（模型回了、結果還沒寫進去就中斷的情形）。"""
    execute(
        db,
        "INSERT INTO llm_call (run_id, input_tokens, output_tokens, cache_creation_input_tokens,"
        " cache_read_input_tokens, cost_usd, price_tier, is_batch, output_text)"
        " VALUES (%s, 0, 0, 0, 0, 0.0001, 'standard', false, 'x')",
        run_id,
    )


# --- 寫入 ------------------------------------------------------------------------------------


def test_repo_writes_a_paperless_run(db: TestDatabase, database: Database) -> None:
    run_id = _paperless_run(database)

    assert execute(
        db,
        "SELECT paper_id, task, prompt_version, prompt_sha256, model, input_sha256, input_kind,"
        " params, taxonomy_version, context_values_version, code_version, call_mode,"
        " eval_run_id, status, failure_reason, finished_at, abstract_source"
        " FROM derivation_run WHERE id = %s",
        run_id,
    ) == [
        (
            None,
            "query_translate",
            1,
            SHA,
            MODEL,
            SHA,
            "query",
            {"max_tokens": 64},
            None,
            None,
            "test",
            "interactive",
            None,
            "running",
            None,
            None,
            None,
        )
    ]


def test_same_input_can_run_twice_at_once(db: TestDatabase, database: Database) -> None:
    # 每次搜尋各自翻譯：同一份輸入同時兩筆 running 都寫得進去（不擋，第二個人才不會翻譯失敗）。
    first = _paperless_run(database)
    second = _paperless_run(database)

    assert first != second
    assert execute(
        db, "SELECT count(*) FROM derivation_run WHERE status = 'running' AND paper_id IS NULL"
    ) == [(2,)]


def test_paperless_run_can_finish_and_keep_saved_output_rules(
    db: TestDatabase, database: Database
) -> None:
    # 閘門結束一筆 run 的兩個更新都只看 id，沒有論文也一樣能用。
    done = _paperless_run(database)
    failed = _paperless_run(database)
    with database.transaction() as connection:
        assert update_derivation_run_succeeded(connection, done)
        assert update_derivation_run_failed_or_pending(connection, failed, ErrorCode.LLM_TIMEOUT)

    assert execute(db, "SELECT status, failure_reason FROM derivation_run WHERE id = %s", done) == [
        ("succeeded", None)
    ]
    assert execute(
        db, "SELECT status, failure_reason FROM derivation_run WHERE id = %s", failed
    ) == [("failed", ErrorCode.LLM_TIMEOUT.value)]


def test_paperless_run_with_saved_output_fails_as_pending(
    db: TestDatabase, database: Database
) -> None:
    # 已經存下模型輸出的：沒有論文也照「有輸出就記 `llm_result_pending`」的規則，不記原本的原因。
    run_id = _paperless_run(database)
    _save_output(db, run_id)

    with database.transaction() as connection:
        assert update_derivation_run_failed_or_pending(connection, run_id, ErrorCode.LLM_TIMEOUT)

    assert execute(
        db, "SELECT status, failure_reason FROM derivation_run WHERE id = %s", run_id
    ) == [("failed", ErrorCode.LLM_RESULT_PENDING.value)]


# --- 預算 ------------------------------------------------------------------------------------


def test_paperless_spending_counts_in_budget_status(
    db: TestDatabase, database: Database, paper_id: uuid.UUID, budget: BudgetConfig
) -> None:
    insert_ledger(db, paper_id, LlmTask.ZH_SUMMARY, "0.25", NOW)
    _paperless_ledger(db, database, LlmTask.QUERY_TRANSLATE, "0.4", NOW)
    _paperless_ledger(db, database, LlmTask.QA_ANSWER, "0.1", NOW)
    # 上個月的不算（和有論文的帳同一個月份規則）。
    _paperless_ledger(db, database, LlmTask.QUERY_TRANSLATE, "9", NOW - timedelta(days=30))

    status = get_budget_status(SYSTEM, database, budget, now=NOW)

    assert status.by_task[LlmTask.QUERY_TRANSLATE] == Decimal("0.4")
    assert status.by_task[LlmTask.QA_ANSWER] == Decimal("0.1")
    assert status.total_usd == Decimal("0.75")


def test_query_translate_budget_blocks_only_itself(
    db: TestDatabase, database: Database, budget: BudgetConfig
) -> None:
    guard = BudgetGuard(database, budget, clock=lambda: NOW)
    _paperless_ledger(db, database, LlmTask.QUERY_TRANSLATE, "0.999999", NOW)
    assert guard(LlmTask.QUERY_TRANSLATE)

    _paperless_ledger(db, database, LlmTask.QUERY_TRANSLATE, "0.000001", NOW)

    assert not guard(LlmTask.QUERY_TRANSLATE)
    assert all(guard(task) for task in LlmTask if task is not LlmTask.QUERY_TRANSLATE)


def test_breaker_blocks_every_task_including_query_translate(
    db: TestDatabase, database: Database, paper_id: uuid.UUID, budget: BudgetConfig
) -> None:
    guard = BudgetGuard(database, budget, clock=lambda: NOW)
    insert_ledger(db, paper_id, LlmTask.ZH_SUMMARY, "49.5", NOW)
    assert guard(LlmTask.QUERY_TRANSLATE)

    # 沒有論文的帳也推得到熔斷線（49.5 + 0.5 = 50，到達即擋）。
    _paperless_ledger(db, database, LlmTask.QA_ANSWER, "0.5", NOW)

    assert not guard(LlmTask.QUERY_TRANSLATE)
    assert not any(guard(task) for task in LlmTask)


# --- radar costs -----------------------------------------------------------------------------


def _costs(db: TestDatabase, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Result:
    config_dir = tmp_path / "config"
    shutil.copytree(ROOT / "config", config_dir)
    monkeypatch.setenv("DATABASE_URL", db.app_url)
    monkeypatch.setenv("RADAR_CONFIG_DIR", str(config_dir))
    monkeypatch.setattr(cli, "_utc_now", lambda: NOW)
    root = logging.getLogger()
    before = list(root.handlers)
    try:
        return runner.invoke(cli.app, ["costs"])
    finally:
        for handler in list(root.handlers):
            root.removeHandler(handler)
        for handler in before:
            root.addHandler(handler)


def test_radar_costs_counts_paperless_spending(
    db: TestDatabase,
    database: Database,
    paper_id: uuid.UUID,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    insert_ledger(db, paper_id, LlmTask.ZH_SUMMARY, "0.25", NOW)
    _paperless_ledger(db, database, LlmTask.QUERY_TRANSLATE, "0.4", NOW)

    result = _costs(db, tmp_path, monkeypatch)

    assert result.exit_code == 0, result.output
    rows = {
        line.split()[0]: line.split()[1:]
        for line in result.stdout.splitlines()
        if line and not line.startswith("{") and line.split()[0] in {"query_translate", "合計"}
    }
    assert rows == {"query_translate": ["0.4000", "1.0000", "是"], "合計": ["0.6500"]}


def test_radar_costs_shows_query_translate_exhausted(
    db: TestDatabase, database: Database, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _paperless_ledger(db, database, LlmTask.QUERY_TRANSLATE, "1", NOW)

    result = _costs(db, tmp_path, monkeypatch)

    assert result.exit_code == 0, result.output
    lines = [line.split() for line in result.stdout.splitlines() if not line.startswith("{")]
    assert ["query_translate", "1.0000", "1.0000", "否"] in lines
    assert ["zh_summary", "0.0000", "未設", "是"] in lines
    assert ["只檢索：否"] in lines


# --- Batch 預留 ------------------------------------------------------------------------------


def test_batch_reservation_queries_with_paperless_runs(
    db: TestDatabase, database: Database, paper_id: uuid.UUID
) -> None:
    _paperless_ledger(db, database, LlmTask.QUERY_TRANSLATE, "0.4", NOW)
    _paperless_run(database)  # 沒有帳、沒有批次的 running：不算預留
    # 排在前面、還在排隊的批次（先建、`created_at` 再往前一小時），放兩筆沒有論文的預留。
    ahead_qa = _paperless_run(database, LlmTask.QA_ANSWER)
    ahead_translate = _paperless_run(database)
    with database.transaction() as connection:
        earlier = create_batch_submission(connection, None)
        create_batch_item(connection, earlier, ahead_qa, None, Decimal(5))
        create_batch_item(connection, earlier, ahead_translate, None, Decimal("0.7"))
    execute(
        db,
        "UPDATE batch_submission SET created_at = created_at - interval '1 hour' WHERE id = %s",
        earlier,
    )
    paperless_in_batch = _paperless_run(database, LlmTask.QA_ANSWER)
    (paper_run,) = execute(
        db,
        "INSERT INTO derivation_run (paper_id, task, prompt_version, prompt_sha256, model,"
        " input_sha256, input_kind, params, code_version, call_mode, status)"
        " VALUES (%s, 'zh_summary', 1, %s, %s, %s, 'abstract', '{}'::jsonb, 'test', 'batch',"
        " 'running') RETURNING id",
        paper_id,
        SHA,
        MODEL,
        SHA,
    )
    with database.transaction() as connection:
        submission = create_batch_submission(connection, None)
        create_batch_item(connection, submission, paperless_in_batch, None, Decimal(2))
        create_batch_item(connection, submission, paper_run[0], None, Decimal(3))

    with database.transaction() as connection:
        spent, reserved = list_llm_spending_and_reservations_by_task(
            SYSTEM, connection, NOW - timedelta(days=1), NOW + timedelta(days=1)
        )
        own, ahead = list_batch_reservations_ahead_by_task(SYSTEM, connection, submission)

    assert execute(
        db, "SELECT status FROM batch_submission WHERE id IN (%s, %s)", earlier, submission
    ) == [("queued",), ("queued",)]
    assert spent == {LlmTask.QUERY_TRANSLATE: Decimal("0.4")}
    assert reserved == {
        LlmTask.QA_ANSWER: Decimal(7),
        LlmTask.QUERY_TRANSLATE: Decimal("0.7"),
        LlmTask.ZH_SUMMARY: Decimal(3),
    }
    assert own == {LlmTask.QA_ANSWER: Decimal(2), LlmTask.ZH_SUMMARY: Decimal(3)}
    # 前面那批的預留全是沒有論文的 run，一筆都不能漏。
    assert ahead == {LlmTask.QA_ANSWER: Decimal(5), LlmTask.QUERY_TRANSLATE: Decimal("0.7")}


# --- 以論文為鍵的地方 -------------------------------------------------------------------------


def test_paper_keyed_reads_do_not_see_paperless_runs(
    db: TestDatabase, database: Database, paper_id: uuid.UUID
) -> None:
    run_id = _paperless_run(database)
    pending = _paperless_ledger(db, database, LlmTask.QUERY_TRANSLATE, "0.1", NOW)
    execute(
        db,
        "UPDATE derivation_run SET status = 'failed', failure_reason = 'llm_result_pending'"
        " WHERE id = %s",
        pending,
    )
    execute(db, "UPDATE llm_call SET output_text = 'x' WHERE run_id = %s", pending)
    # 鍵的其他欄位都一樣，只差論文：以論文為鍵的查詢比對 `paper_id = :paper_id`，對不到 NULL。
    key = RunKey(paper_id, LlmTask.QUERY_TRANSLATE, 1, MODEL, SHA)

    with database.transaction() as connection:
        assert find_running_derivation_run_id(SYSTEM, connection, key, None) is None
        assert find_resumable_derivation_run_id(SYSTEM, connection, key, None) is None
        assert find_running_call_mode(SYSTEM, connection, key) is None
        # 依 id 讀只回有論文的 run（`DerivationRun.key.paper_id` 一定有值）。
        assert find_derivation_run(SYSTEM, connection, run_id, for_update=False) is None
        assert find_derivation_run(SYSTEM, connection, pending, for_update=True) is None
        # 接續的更新也用同一組鍵比對：對不到沒有論文的 `llm_result_pending`，不改回 running。
        assert update_derivation_run_resumed(connection, key, None) is None

    assert execute(
        db, "SELECT status, failure_reason FROM derivation_run WHERE id = %s", pending
    ) == [("failed", ErrorCode.LLM_RESULT_PENDING.value)]


def test_sweep_marks_stale_paperless_run_with_saved_output_pending(
    db: TestDatabase, database: Database
) -> None:
    # 逾時但已經存下輸出的：沒有論文也記 `llm_result_pending`，不記 `llm_run_expired`。
    stale = _paperless_run(database)
    _save_output(db, stale)
    execute(
        db,
        "UPDATE derivation_run SET updated_at = now() - interval '2 hours' WHERE id = %s",
        stale,
    )

    expired = expire_stale_runs(SYSTEM, database, timedelta(minutes=30))

    assert expired == 1
    assert execute(db, "SELECT id, status, failure_reason FROM derivation_run") == [
        (stale, "failed", ErrorCode.LLM_RESULT_PENDING.value)
    ]


def test_sweep_expires_stale_paperless_runs(db: TestDatabase, database: Database) -> None:
    stale = _paperless_run(database)
    fresh = _paperless_run(database)
    execute(
        db,
        "UPDATE derivation_run SET updated_at = now() - interval '2 hours' WHERE id = %s",
        stale,
    )

    expired = expire_stale_runs(SYSTEM, database, timedelta(minutes=30))

    assert expired == 1
    assert execute(
        db, "SELECT id, status, failure_reason FROM derivation_run ORDER BY id"
    ) == sorted([(stale, "failed", "llm_run_expired"), (fresh, "running", None)])


def test_runs_report_skips_paperless_runs(
    db: TestDatabase, database: Database, paper_id: uuid.UUID
) -> None:
    _paperless_ledger(db, database, LlmTask.QUERY_TRANSLATE, "0.1", NOW)
    _paperless_ledger(db, database, LlmTask.QA_ANSWER, "0.1", NOW)
    insert_ledger(db, paper_id, LlmTask.ZH_SUMMARY, "0.1", NOW)

    with database.transaction() as connection:
        rows = list_run_outcomes(SYSTEM, connection, RunScope(since=NOW - timedelta(days=365 * 10)))

    assert [(row.paper_id, row.task) for row in rows] == [(paper_id, LlmTask.ZH_SUMMARY)]
