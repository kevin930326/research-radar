"""不屬於論文的 LLM 工作（epic-4g PR A、遷移 0027）：`query_translate` 認得、設定有它、
`NewPaperlessRun` 只收不屬於論文的工作，三份清單（domain、表定義、遷移）一致，預算只擋它自己。

資料全是測試自己編的；不連資料庫（對真的 PostgreSQL 的測試在
`tests/integration/test_paperless_ledger.py`、`tests/integration/test_migration_0027.py`）。
"""

import re
import uuid
from datetime import datetime
from decimal import Decimal

import pytest
from sqlalchemy import CheckConstraint

from radar.config import load_budget_config, load_models_config
from radar.domain.ai_outputs import (
    PAPERLESS_INPUT_KIND,
    PAPERLESS_TASKS,
    CallMode,
    InputKind,
    LlmTask,
    NewPaperlessRun,
)
from radar.domain.budget import BUDGET_TIMEZONE, build_budget_status, month_window
from radar.repo.llm_ledger import derivation_run_table
from tests.llm_support import ROOT

SHA = "a" * 64
NOW = datetime(2026, 11, 15, 12, 0, tzinfo=BUDGET_TIMEZONE)
MIGRATION = ROOT / "migrations" / "versions" / "0027_paperless_llm_runs.py"


def _run(task: LlmTask, **changes: object) -> NewPaperlessRun:
    values: dict[str, object] = {
        "task": task,
        "prompt_version": 1,
        "prompt_sha256": SHA,
        "model": "claude-haiku-5-5",
        "input_sha256": SHA,
        "params": {},
        "code_version": "test",
        "call_mode": CallMode.INTERACTIVE,
        "eval_run_id": None,
    }
    values.update(changes)
    return NewPaperlessRun(**values)  # type: ignore[arg-type]


def test_query_translate_is_a_task_code() -> None:
    assert LlmTask("query_translate") is LlmTask.QUERY_TRANSLATE


def test_paperless_tasks_are_query_translate_and_qa_answer() -> None:
    assert {LlmTask.QUERY_TRANSLATE, LlmTask.QA_ANSWER} == PAPERLESS_TASKS


def test_query_input_kind_is_not_an_api_input_kind() -> None:
    # `InputKind` 在 openapi.json 裡（AI 區塊的來歷）；不屬於論文的 run 不出現在 API。
    assert PAPERLESS_INPUT_KIND == "query"
    assert PAPERLESS_INPUT_KIND not in {kind.value for kind in InputKind}


@pytest.mark.parametrize("task", sorted(PAPERLESS_TASKS))
def test_paperless_run_accepts_paperless_tasks(task: LlmTask) -> None:
    eval_run_id = uuid.uuid4()

    run = _run(task, eval_run_id=eval_run_id)

    assert run.task is task
    assert run.eval_run_id == eval_run_id


@pytest.mark.parametrize("task", sorted(set(LlmTask) - PAPERLESS_TASKS))
def test_paperless_run_refuses_paper_tasks(task: LlmTask) -> None:
    with pytest.raises(ValueError, match="屬於論文"):
        _run(task)


def test_paperless_run_refuses_unknown_task_codes() -> None:
    with pytest.raises(ValueError, match="embed"):
        _run("embed")  # type: ignore[arg-type]


def _quoted(sql: str) -> set[str]:
    return set(re.findall(r"'([a-z_]+)'", sql))


def test_table_definition_lists_the_same_paperless_tasks() -> None:
    checks = {
        constraint.name: str(constraint.sqltext)
        for constraint in derivation_run_table.constraints
        if isinstance(constraint, CheckConstraint)
        and str(constraint.name).endswith("paper_id_required")
    }

    assert len(checks) == 1, checks
    (sql,) = checks.values()
    assert _quoted(sql) == {task.value for task in PAPERLESS_TASKS}


def test_migration_lists_the_same_paperless_tasks() -> None:
    source = MIGRATION.read_text(encoding="utf-8")
    match = re.search(r'^PAPERLESS_TASKS = "([^"]+)"$', source, re.MULTILINE)

    assert match is not None
    assert _quoted(match.group(1)) == {task.value for task in PAPERLESS_TASKS}


def test_real_configs_list_query_translate() -> None:
    env = {"RADAR_CONFIG_DIR": str(ROOT / "config")}

    models = load_models_config(env)
    budget = load_budget_config(env)

    assert models.task_model(LlmTask.QUERY_TRANSLATE).model == "claude-haiku-5-5"
    assert models.task_model(LlmTask.QUERY_TRANSLATE).allow_over_input_limit is False
    assert budget.task_budget(LlmTask.QUERY_TRANSLATE) == Decimal("1")
    # 其他工作的預算照舊（沒有個別上限）。
    assert all(
        budget.task_budget(task) is None for task in LlmTask if task is not LlmTask.QUERY_TRANSLATE
    )


def test_query_translate_budget_blocks_only_itself() -> None:
    config = load_budget_config({"RADAR_CONFIG_DIR": str(ROOT / "config")})
    below = build_budget_status(
        config, month_window(NOW), {LlmTask.QUERY_TRANSLATE: Decimal("0.999999")}
    )
    reached = build_budget_status(config, month_window(NOW), {LlmTask.QUERY_TRANSLATE: Decimal(1)})

    assert below.allows(LlmTask.QUERY_TRANSLATE)
    assert not reached.allows(LlmTask.QUERY_TRANSLATE)
    assert all(reached.allows(task) for task in LlmTask if task is not LlmTask.QUERY_TRANSLATE)
    assert not reached.retrieval_only


def test_breaker_blocks_query_translate_too() -> None:
    config = load_budget_config({"RADAR_CONFIG_DIR": str(ROOT / "config")})
    status = build_budget_status(config, month_window(NOW), {LlmTask.ZH_SUMMARY: Decimal(50)})

    assert not status.allows(LlmTask.QUERY_TRANSLATE)
    assert not any(status.allows(task) for task in LlmTask)
