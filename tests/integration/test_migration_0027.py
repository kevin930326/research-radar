"""遷移 0027（`derivation_run.paper_id` 可空、`query_translate`、`input_kind = 'query'`，epic-4g
PR A）對真的 PostgreSQL：

- 0026 有各種既有的列（論文工作、`embed`、帶論文的 `qa_answer`、`running` 的、有帳的）時升到 0027：
  列一筆都沒變，新的 CHECK 全部過。
- 升版後：`query_translate` 沒有 `paper_id` 寫得進去（應用程式角色）；`qa_answer` 有沒有 `paper_id`
  都可以；其他工作（含 `embed`）沒有 `paper_id` 被 `ck_derivation_run_paper_id_required` 擋；
  `query_translate` 帶了論文或輸入不是 `query` 被擋；有論文的列記 `query` 被擋；不認得的值照舊被擋。
- 降到 0026：沒有 `paper_id` 的 run 與它們的 `llm_call` 被刪掉，有論文的 run 與帳原樣留著；
  `paper_id` 回到 NOT NULL、約束回到 0026 的定義。再升回 0027 照樣可以寫。

資料全是測試自己編的。
"""

import uuid
from typing import Any

import psycopg
import pytest

from radar.repo.db import Database
from tests.database import APP_ROLE, TestDatabase, connect_admin, migrate
from tests.integration.test_migration_0016 import _alembic
from tests.llm_support import create_paper, execute

SHA = "a" * 64
NEW_CHECKS = {
    "ck_derivation_run_paper_id_required",
    "ck_derivation_run_query_translate_paperless",
    "ck_derivation_run_query_input_paperless",
}
TASK_CHECK = "ck_derivation_run_ck_derivation_run_task"
INPUT_KIND_CHECK = "ck_derivation_run_ck_derivation_run_input_kind"
# 0026 的 task 與 input_kind CHECK 的定義（`pg_get_constraintdef` 的寫法）。
TASKS_0026 = (
    "CHECK ((task = ANY (ARRAY['zh_summary'::text, 'classify'::text, 'extract_model'::text,"
    " 'merge_judge'::text, 'qa_answer'::text, 'eval_judge'::text, 'embed'::text])))"
)
INPUT_KINDS_0026 = (
    "CHECK ((input_kind = ANY (ARRAY['title'::text, 'abstract'::text, 'fulltext'::text])))"
)
RUN_COLUMNS = (
    "id, paper_id, task, prompt_version, prompt_sha256, model, input_sha256, input_kind, params,"
    " taxonomy_version, context_values_version, code_version, call_mode, eval_run_id, status,"
    " failure_reason, created_at, updated_at, finished_at, abstract_source"
)


@pytest.fixture
def db(fresh_database: TestDatabase) -> TestDatabase:
    migrate(fresh_database)
    return fresh_database


@pytest.fixture
def paper_id(db: TestDatabase) -> uuid.UUID:
    return create_paper(Database(db.app_url, connect_timeout=5, pool_size=1))


def _app(db: TestDatabase, sql: str, *params: object) -> list[tuple[Any, ...]]:
    with db.connect(APP_ROLE) as connection:
        cursor = connection.execute(sql, params)
        return cursor.fetchall() if cursor.description is not None else []


def _insert_run(
    db: TestDatabase,
    paper_id: uuid.UUID | None,
    task: str,
    *,
    input_kind: str = "abstract",
    status: str = "succeeded",
    as_app: bool = True,
) -> uuid.UUID:
    """一筆 run（embed 沒有 prompt）；預設用應用程式角色寫（和正式程式一樣）。"""
    prompt = (None, None) if task == "embed" else (1, SHA)
    sql = (
        "INSERT INTO derivation_run (paper_id, task, prompt_version, prompt_sha256, model,"
        " input_sha256, input_kind, params, code_version, call_mode, status, finished_at)"
        " VALUES (%s, %s, %s, %s, 'claude-haiku-5-5', %s, %s, '{}'::jsonb, 'test', 'interactive',"
        " %s, CASE WHEN %s = 'running' THEN NULL ELSE now() END) RETURNING id"
    )
    params = (paper_id, task, *prompt, SHA, input_kind, status, status)
    rows = _app(db, sql, *params) if as_app else execute(db, sql, *params)
    return uuid.UUID(str(rows[0][0]))


def _insert_call(db: TestDatabase, run_id: uuid.UUID, cost: str = "0.01") -> None:
    _app(
        db,
        "INSERT INTO llm_call (run_id, input_tokens, output_tokens, cache_creation_input_tokens,"
        " cache_read_input_tokens, cost_usd, price_tier, is_batch)"
        " VALUES (%s, 10, 5, 0, 0, %s, 'standard', false)",
        run_id,
        cost,
    )


def _checks(db: TestDatabase) -> dict[str, str]:
    with connect_admin(db.name) as admin:
        rows = admin.execute(
            "SELECT conname, pg_get_constraintdef(oid) FROM pg_constraint"
            " WHERE contype = 'c' AND conrelid = 'derivation_run'::regclass"
        ).fetchall()
    return {str(name): str(definition) for name, definition in rows}


def _paper_id_nullable(db: TestDatabase) -> bool:
    (row,) = execute(
        db,
        "SELECT is_nullable FROM information_schema.columns"
        " WHERE table_name = 'derivation_run' AND column_name = 'paper_id'",
    )
    return bool(row[0] == "YES")


def _down_to_0026(db: TestDatabase) -> None:
    down = _alembic(db, "downgrade", "0026")
    assert down.returncode == 0, down.stdout + down.stderr
    assert db.revisions() == {"0026"}


def _up_to_0027(db: TestDatabase) -> None:
    up = _alembic(db, "upgrade", "0027")
    assert up.returncode == 0, up.stdout + up.stderr
    assert db.revisions() == {"0027"}


def test_upgrade_from_0026_keeps_existing_rows(db: TestDatabase, paper_id: uuid.UUID) -> None:
    _down_to_0026(db)
    for task in ("zh_summary", "classify", "extract_model", "qa_answer", "eval_judge"):
        _insert_call(db, _insert_run(db, paper_id, task))
    _insert_run(db, paper_id, "embed", input_kind="title")
    _insert_run(db, paper_id, "classify", input_kind="title", status="running")
    runs = f"SELECT {RUN_COLUMNS} FROM derivation_run ORDER BY id"
    calls = "SELECT * FROM llm_call ORDER BY id"
    runs_before = execute(db, runs)
    calls_before = execute(db, calls)
    assert not _paper_id_nullable(db)

    _up_to_0027(db)

    assert execute(db, runs) == runs_before
    assert execute(db, calls) == calls_before
    assert _paper_id_nullable(db)
    assert set(_checks(db)) >= NEW_CHECKS
    # 新的 CHECK 對既有的列也成立（升版時已經檢查過；這裡再用同一份條件數一次）。
    assert execute(
        db,
        "SELECT count(*) FROM derivation_run WHERE paper_id IS NULL OR input_kind = 'query'"
        " OR task = 'query_translate'",
    ) == [(0,)]


def test_query_translate_without_paper_is_accepted(db: TestDatabase) -> None:
    run_id = _insert_run(db, None, "query_translate", input_kind="query", status="running")
    _insert_call(db, run_id)

    assert execute(
        db, "SELECT paper_id, task, input_kind FROM derivation_run WHERE id = %s", run_id
    ) == [(None, "query_translate", "query")]
    assert execute(db, "SELECT count(*) FROM llm_call WHERE run_id = %s", run_id) == [(1,)]


def test_qa_answer_may_or_may_not_have_a_paper(db: TestDatabase, paper_id: uuid.UUID) -> None:
    without = _insert_run(db, None, "qa_answer", input_kind="query")
    with_paper = _insert_run(db, paper_id, "qa_answer")
    # 沒有論文的 qa_answer 也可以記別種輸入（Epic 5 再定）。
    without_abstract = _insert_run(db, None, "qa_answer", input_kind="abstract")

    assert execute(
        db,
        "SELECT id, paper_id FROM derivation_run WHERE task = 'qa_answer' ORDER BY id",
    ) == sorted([(without, None), (with_paper, paper_id), (without_abstract, None)])


@pytest.mark.parametrize(
    ("paper", "task", "input_kind", "constraint"),
    [
        (False, "zh_summary", "abstract", "ck_derivation_run_paper_id_required"),
        (False, "classify", "title", "ck_derivation_run_paper_id_required"),
        (False, "extract_model", "abstract", "ck_derivation_run_paper_id_required"),
        (False, "merge_judge", "abstract", "ck_derivation_run_paper_id_required"),
        (False, "eval_judge", "abstract", "ck_derivation_run_paper_id_required"),
        (False, "embed", "title", "ck_derivation_run_paper_id_required"),
        (True, "query_translate", "abstract", "ck_derivation_run_query_translate_paperless"),
        (False, "query_translate", "abstract", "ck_derivation_run_query_translate_paperless"),
        (True, "zh_summary", "query", "ck_derivation_run_query_input_paperless"),
        (True, "qa_answer", "query", "ck_derivation_run_query_input_paperless"),
        (False, "query_translate", "Query", INPUT_KIND_CHECK),
        (False, "translate", "query", TASK_CHECK),
    ],
    ids=[
        "zh-summary-no-paper",
        "classify-no-paper",
        "extract-no-paper",
        "merge-judge-no-paper",
        "eval-judge-no-paper",
        "embed-no-paper",
        "translate-with-paper",
        "translate-not-query",
        "paper-task-query-input",
        "qa-with-paper-query-input",
        "unknown-input-kind",
        "unknown-task",
    ],
)
def test_checks_reject_bad_rows(
    db: TestDatabase,
    paper_id: uuid.UUID,
    paper: bool,
    task: str,
    input_kind: str,
    constraint: str,
) -> None:
    with pytest.raises(psycopg.errors.CheckViolation) as caught:
        _insert_run(db, paper_id if paper else None, task, input_kind=input_kind)

    assert caught.value.diag.constraint_name == constraint
    assert execute(db, "SELECT count(*) FROM derivation_run") == [(0,)]


def test_downgrade_deletes_paperless_runs_and_their_ledger(
    db: TestDatabase, paper_id: uuid.UUID
) -> None:
    kept_run = _insert_run(db, paper_id, "zh_summary")
    _insert_call(db, kept_run, "0.5")
    kept_qa = _insert_run(db, paper_id, "qa_answer")
    _insert_call(db, kept_qa, "0.25")
    translate = _insert_run(db, None, "query_translate", input_kind="query")
    _insert_call(db, translate, "0.001")
    running = _insert_run(db, None, "query_translate", input_kind="query", status="running")
    qa = _insert_run(db, None, "qa_answer", input_kind="query")
    _insert_call(db, qa, "0.002")
    runs = f"SELECT {RUN_COLUMNS} FROM derivation_run WHERE paper_id IS NOT NULL ORDER BY id"
    calls = "SELECT * FROM llm_call WHERE run_id = ANY(%s) ORDER BY id"
    kept_runs = execute(db, runs)
    kept_calls = execute(db, calls, [kept_run, kept_qa])

    _down_to_0026(db)

    assert execute(db, "SELECT id FROM derivation_run ORDER BY id") == sorted(
        [(kept_run,), (kept_qa,)]
    )
    assert execute(
        db, "SELECT count(*) FROM llm_call WHERE run_id = ANY(%s)", [translate, running, qa]
    ) == [(0,)]
    assert execute(db, f"SELECT {RUN_COLUMNS} FROM derivation_run ORDER BY id") == kept_runs
    assert execute(db, "SELECT * FROM llm_call ORDER BY id") == kept_calls
    assert not _paper_id_nullable(db)
    checks = _checks(db)
    assert not NEW_CHECKS & set(checks)
    assert checks[TASK_CHECK] == TASKS_0026
    assert checks[INPUT_KIND_CHECK] == INPUT_KINDS_0026

    _up_to_0027(db)

    assert execute(db, f"SELECT {RUN_COLUMNS} FROM derivation_run ORDER BY id") == kept_runs
    _insert_run(db, None, "query_translate", input_kind="query")
    assert execute(db, "SELECT count(*) FROM derivation_run WHERE paper_id IS NULL") == [(1,)]


def test_downgrade_without_paperless_rows_keeps_everything(
    db: TestDatabase, paper_id: uuid.UUID
) -> None:
    run_id = _insert_run(db, paper_id, "classify", input_kind="title")
    _insert_call(db, run_id)
    runs = f"SELECT {RUN_COLUMNS} FROM derivation_run ORDER BY id"
    before = execute(db, runs)

    _down_to_0026(db)
    _up_to_0027(db)

    assert execute(db, runs) == before
    assert execute(db, "SELECT count(*) FROM llm_call") == [(1,)]


def test_app_role_still_cannot_delete_or_update_the_ledger(db: TestDatabase) -> None:
    run_id = _insert_run(db, None, "query_translate", input_kind="query")
    _insert_call(db, run_id)

    for sql in ("DELETE FROM llm_call", "UPDATE llm_call SET cost_usd = 0"):
        with (
            db.connect(APP_ROLE) as connection,
            pytest.raises(psycopg.errors.InsufficientPrivilege),
        ):
            connection.execute(sql)
    assert execute(db, "SELECT count(*) FROM llm_call") == [(1,)]
