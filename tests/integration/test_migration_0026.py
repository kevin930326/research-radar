"""遷移 0026（`eval_query.split`、`eval_run.settings`、`eval_run.query_split`，epic-4c PR A）對真的
PostgreSQL：從 0025 升版時舊的列補值、CHECK 約束、降版丟掉三欄、應用程式角色的權限不變。

- 0025 有題目與評估紀錄時升到 0026：舊的 `eval_run.settings` 是 `{}`（那時還沒記）、`query_split`
  是 NULL；舊的題目 `split` 是 NULL（沒分組）；其他欄位不變。
- CHECK 擋下：`split`、`query_split` 不是 tune／holdout（含大小寫不同、空字串）、`settings` 不是
  JSON 物件。`eval_query.split` 與 `eval_run.query_split` 可以是 NULL；`settings` 不行（NOT NULL，
  沒帶時用預設值 `{}`）。
- 降到 0025：三欄與三個 CHECK 都不見、列還在；再升回 0026 照樣補 `{}`。降版前存了非空的
  `settings` 與兩種分組值，重升後三欄都回到預設（`{}`、NULL、NULL），舊欄位原樣不變（審查 M10）。
- 應用程式角色對 `eval_run` 照樣只能新增與讀（改 `settings` 也不行）。

資料全是測試自己編的。
"""

import psycopg
import pytest

from tests.database import APP_ROLE, TestDatabase, connect_admin, migrate
from tests.integration.test_migration_0016 import _alembic
from tests.llm_support import execute

# 0025 時代的寫法（沒有新欄位）。
OLD_RUN = (
    "INSERT INTO eval_run (kind, query_sets, min_similarities, embedding_model_id, query_count,"
    " results, started_at, finished_at)"
    " VALUES ('search', '{search}', '{0.2}', 'fake-embedding', 1, '{\"format_version\": 1}',"
    " now(), now())"
)
OLD_QUESTION = (
    "INSERT INTO eval_query (query_set, query_key, query_text) VALUES ('search', 'q1', '平台')"
)
NEW_COLUMNS = {("eval_query", "split"), ("eval_run", "settings"), ("eval_run", "query_split")}
NEW_CHECKS = {"ck_eval_query_split", "ck_eval_run_settings_is_object", "ck_eval_run_query_split"}


@pytest.fixture
def db(fresh_database: TestDatabase) -> TestDatabase:
    migrate(fresh_database)
    return fresh_database


def _columns(db: TestDatabase) -> set[tuple[str, str]]:
    with connect_admin(db.name) as admin:
        rows = admin.execute(
            "SELECT table_name, column_name FROM information_schema.columns"
            " WHERE table_schema = 'public' AND table_name IN ('eval_query', 'eval_run')"
        ).fetchall()
    return {(str(table), str(column)) for table, column in rows}


def _checks(db: TestDatabase) -> set[str]:
    with connect_admin(db.name) as admin:
        rows = admin.execute(
            "SELECT conname FROM pg_constraint"
            " WHERE contype = 'c' AND conrelid IN ('eval_query'::regclass, 'eval_run'::regclass)"
        ).fetchall()
    return {str(row[0]) for row in rows}


def _down_to_0025(db: TestDatabase) -> None:
    down = _alembic(db, "downgrade", "0025")
    assert down.returncode == 0, down.stdout + down.stderr
    assert db.revisions() == {"0025"}


def test_upgrade_from_0025_marks_old_rows_as_not_recorded(db: TestDatabase) -> None:
    _down_to_0025(db)
    execute(db, OLD_QUESTION)
    execute(db, OLD_RUN)
    before = execute(db, "SELECT id, results, query_count FROM eval_run")

    up = _alembic(db, "upgrade", "0026")

    assert up.returncode == 0, up.stdout + up.stderr
    assert db.revisions() == {"0026"}
    assert execute(db, "SELECT id, results, query_count FROM eval_run") == before
    assert execute(db, "SELECT settings, query_split FROM eval_run") == [({}, None)]
    assert execute(db, "SELECT query_key, split FROM eval_query") == [("q1", None)]


@pytest.mark.parametrize(
    ("sql", "constraint"),
    [
        (
            "INSERT INTO eval_query (query_set, query_key, query_text, split)"
            " VALUES ('search', 'q', 'x', 'test')",
            "ck_eval_query_split",
        ),
        (
            "INSERT INTO eval_query (query_set, query_key, query_text, split)"
            " VALUES ('search', 'q', 'x', 'Tune')",
            "ck_eval_query_split",
        ),
        (
            "INSERT INTO eval_query (query_set, query_key, query_text, split)"
            " VALUES ('search', 'q', 'x', '')",
            "ck_eval_query_split",
        ),
        (
            OLD_RUN.replace("query_count,", "query_count, query_split,").replace(
                "1, '{", "1, 'all', '{"
            ),
            "ck_eval_run_query_split",
        ),
        (
            OLD_RUN.replace("query_count,", "query_count, settings,").replace(
                "1, '{", "1, '[]', '{"
            ),
            "ck_eval_run_settings_is_object",
        ),
        (
            OLD_RUN.replace("query_count,", "query_count, settings,").replace(
                "1, '{", "1, '\"x\"', '{"
            ),
            "ck_eval_run_settings_is_object",
        ),
    ],
    ids=[
        "unknown-split",
        "capital-split",
        "empty-split",
        "unknown-run-split",
        "settings-array",
        "settings-string",
    ],
)
def test_checks_reject_bad_rows(db: TestDatabase, sql: str, constraint: str) -> None:
    with pytest.raises(psycopg.errors.CheckViolation) as caught:
        execute(db, sql)

    assert caught.value.diag.constraint_name == constraint


def test_good_values_and_nulls_are_accepted(db: TestDatabase) -> None:
    for split in ("tune", "holdout", None):
        execute(
            db,
            "INSERT INTO eval_query (query_set, query_key, query_text, split)"
            " VALUES ('search', %s, 'x', %s)",
            f"q-{split}",
            split,
        )
    execute(
        db,
        OLD_RUN.replace("query_count,", "query_count, settings, query_split,").replace(
            "1, '{", "1, '{\"variant\": 1}', 'holdout', '{"
        ),
    )

    assert execute(db, "SELECT split FROM eval_query ORDER BY query_key") == [
        ("holdout",),
        (None,),
        ("tune",),
    ]
    assert execute(db, "SELECT settings, query_split FROM eval_run") == [
        ({"variant": 1}, "holdout")
    ]


def test_downgrade_drops_the_columns_and_keeps_the_rows(db: TestDatabase) -> None:
    execute(db, OLD_QUESTION)
    execute(db, OLD_RUN)
    assert _columns(db) >= NEW_COLUMNS
    assert _checks(db) >= NEW_CHECKS

    _down_to_0025(db)

    assert not NEW_COLUMNS & _columns(db)
    assert not NEW_CHECKS & _checks(db)
    assert execute(db, "SELECT count(*) FROM eval_run") == [(1,)]
    assert execute(db, "SELECT count(*) FROM eval_query") == [(1,)]

    up = _alembic(db, "upgrade", "0026")

    assert up.returncode == 0, up.stdout + up.stderr
    assert _columns(db) >= NEW_COLUMNS
    assert execute(db, "SELECT settings FROM eval_run") == [({},)]


def test_app_role_still_only_appends_runs(db: TestDatabase) -> None:
    with db.connect(APP_ROLE) as connection:
        connection.execute(
            OLD_RUN.replace("query_count,", "query_count, settings,").replace(
                "1, '{", "1, '{\"variant\": 1}', '{"
            )
        )
        connection.commit()

    for sql in (
        "UPDATE eval_run SET settings = '{}'",
        "UPDATE eval_run SET query_split = 'tune'",
        "DELETE FROM eval_run",
    ):
        with (
            db.connect(APP_ROLE) as connection,
            pytest.raises(psycopg.errors.InsufficientPrivilege),
        ):
            connection.execute(sql)
    assert execute(db, "SELECT settings FROM eval_run") == [({"variant": 1},)]


def test_downgrade_drops_recorded_settings_and_splits_but_keeps_the_old_columns(
    db: TestDatabase,
) -> None:
    # 審查 M10：降版前放會被抹掉的資料（非空 settings、兩種分組值），重升後三欄回預設、舊欄位不變。
    for key, split in (("q-tune", "tune"), ("q-holdout", "holdout")):
        execute(
            db,
            "INSERT INTO eval_query (query_set, query_key, query_text, split)"
            " VALUES ('search', %s, '平台', %s)",
            key,
            split,
        )
    for split in ("tune", "holdout"):
        execute(
            db,
            OLD_RUN.replace("query_count,", "query_count, settings, query_split,").replace(
                "1, '{", "1, '{\"variant\": 1}', %s, '{"
            ),
            split,
        )
    # 0025 時代的全部欄位（降版後再對 information_schema 核對一次，確定一欄都沒漏比）。
    old_run_columns = (
        "id, kind, query_sets, min_similarities, embedding_model_id, snapshot_id, query_count,"
        " results, started_at, finished_at, created_at"
    )
    old_question_columns = "id, query_set, query_key, query_text, created_at"
    old_runs = f"SELECT {old_run_columns} FROM eval_run"
    old_questions = f"SELECT {old_question_columns} FROM eval_query"
    runs_before = sorted(execute(db, old_runs))
    questions_before = sorted(execute(db, old_questions))
    assert execute(db, "SELECT count(*) FROM eval_run WHERE settings <> '{}'") == [(2,)]

    _down_to_0025(db)
    columns = (
        "SELECT column_name FROM information_schema.columns"
        " WHERE table_schema = 'public' AND table_name = %s"
    )
    assert {name for (name,) in execute(db, columns, "eval_run")} == set(
        old_run_columns.split(", ")
    )
    assert {name for (name,) in execute(db, columns, "eval_query")} == set(
        old_question_columns.split(", ")
    )
    assert sorted(execute(db, old_runs)) == runs_before
    assert sorted(execute(db, old_questions)) == questions_before
    up = _alembic(db, "upgrade", "0026")

    assert up.returncode == 0, up.stdout + up.stderr
    assert execute(db, "SELECT settings, query_split FROM eval_run") == [({}, None)] * 2
    assert execute(db, "SELECT split FROM eval_query") == [(None,)] * 2
    assert sorted(execute(db, old_runs)) == runs_before
    assert sorted(execute(db, old_questions)) == questions_before


# --- Gemini 審查 test 中3：settings 的 NOT NULL 與 JSON null ----------------------------------

WITH_SETTINGS = OLD_RUN.replace("query_count,", "query_count, settings,")


def test_settings_refuses_sql_null(db: TestDatabase) -> None:
    # SQL 的 NULL 會通過 CHECK（`jsonb_typeof(NULL)` 是 NULL），要靠 NOT NULL 擋。
    with pytest.raises(psycopg.errors.NotNullViolation) as caught:
        execute(db, WITH_SETTINGS.replace("1, '{", "1, NULL, '{"))

    assert caught.value.diag.column_name == "settings"
    assert execute(db, "SELECT count(*) FROM eval_run") == [(0,)]


def test_settings_refuses_json_null(db: TestDatabase) -> None:
    # JSON 的 null 不是 SQL 的 NULL：過得了 NOT NULL，要靠 CHECK（不是 JSON 物件）擋。
    with pytest.raises(psycopg.errors.CheckViolation) as caught:
        execute(db, WITH_SETTINGS.replace("1, '{", "1, 'null', '{"))

    assert caught.value.diag.constraint_name == "ck_eval_run_settings_is_object"
    assert execute(db, "SELECT count(*) FROM eval_run") == [(0,)]
