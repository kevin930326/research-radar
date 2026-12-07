"""`deploy/smoke.sh` 第 5 段「最近一次 sweep」那一項（Story 3.19 收尾）。

部署當天這一項永遠印「查不到」：查詢整段用 bash 的單引號包著，SQL 裡的 `'todo'`、`'doing'` 被 bash
吃掉，Python 一定出錯，又被 `2>/dev/null || echo` 蓋掉。這裡讓真的 smoke.sh 由真的 bash 展開、由真的
Python 執行（`tests/smoke_support.py`），資料庫換成假的 `psycopg` 模組：記下收到的查詢，照測試要的
回結果或丟例外。查詢在真的 PostgreSQL 上跑的那一條在 `tests/integration/test_job_queue.py`。
"""

import json
from pathlib import Path

import pytest

from tests.smoke_support import run_smoke, sweep_line

# 例外訊息裡故意帶著連線字串：輸出裡不能出現。
DATABASE_URL = "postgresql://radar_app:not-a-password@db:5432/radar"

FAKE_PSYCOPG = '''"""測試用的假 psycopg：記下收到的查詢與參數，照 FAKE_SWEEP 回結果或丟例外。"""
import json
import os

if os.environ["FAKE_SWEEP"] == "import-error":
    # Python 本身出錯（例如容器裡沒有 psycopg）：錯誤訊息故意帶連線字串，只會出現在錯誤輸出。
    raise RuntimeError(f"cannot load psycopg ({os.environ['DATABASE_URL']})")


class Error(Exception):
    pass


class OperationalError(Error):
    pass


class ProgrammingError(Error):
    pass


ROWS = {"recent": ("succeeded", True), "old": ("succeeded", False), "none": None}


class _Cursor:
    def __init__(self, row):
        self._row = row

    def fetchone(self):
        return self._row


class _Connection:
    def __init__(self, conninfo):
        self._conninfo = conninfo

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def execute(self, query, params):
        with open(os.environ["FAKE_QUERY_LOG"], "w", encoding="utf-8") as log:
            json.dump({"query": query, "params": list(params)}, log)
        if os.environ["FAKE_SWEEP"] == "query-error":
            raise ProgrammingError(f"syntax error at or near ... ({self._conninfo})")
        return _Cursor(ROWS[os.environ["FAKE_SWEEP"]])


def connect(conninfo, **kwargs):
    if os.environ["FAKE_SWEEP"] == "connect-error":
        raise OperationalError(f"connection to {conninfo} failed: timeout expired")
    return _Connection(conninfo)
'''


def _run(
    tmp_path: Path, outcome: str, extra_env: dict[str, str] | None = None
) -> tuple[str, str, dict[str, object] | None]:
    """跑一次 smoke.sh；回傳 sweep 那一行、全部輸出、假資料庫收到的查詢（沒收到就是 None）。"""
    fake_modules = tmp_path / "fake_modules"
    fake_modules.mkdir()
    (fake_modules / "psycopg.py").write_text(FAKE_PSYCOPG, encoding="utf-8")
    query_log = tmp_path / "query.json"
    result, section = run_smoke(
        tmp_path,
        database_url=DATABASE_URL,
        extra_env={
            "PYTHONPATH": str(fake_modules),
            "FAKE_SWEEP": outcome,
            "FAKE_QUERY_LOG": str(query_log),
            **(extra_env or {}),
        },
    )
    received = json.loads(query_log.read_text(encoding="utf-8")) if query_log.exists() else None
    return sweep_line(section), result.stdout + result.stderr, received


@pytest.mark.parametrize("outcome", ["recent", "old", "none", "query-error"])
def test_python_receives_the_query_with_its_quotes(tmp_path: Path, outcome: str) -> None:
    _, _, received = _run(tmp_path, outcome)

    assert received is not None
    assert "NOT IN ('todo', 'doing')" in str(received["query"])
    assert received["params"] == [20, "sweep"]


def test_recent_succeeded_sweep_passes(tmp_path: Path) -> None:
    line, _, _ = _run(tmp_path, "recent")

    assert line == "  [過] 最近一次 sweep 是 succeeded，在 20 分鐘內"


def test_no_sweep_yet_fails_and_says_so(tmp_path: Path) -> None:
    line, _, _ = _run(tmp_path, "none")

    assert line.startswith("  [沒過] 最近一次 sweep：沒有紀錄（")


def test_old_succeeded_sweep_fails(tmp_path: Path) -> None:
    line, _, _ = _run(tmp_path, "old")

    assert line.startswith("  [沒過] 最近一次 sweep：succeeded old（")


@pytest.mark.parametrize(
    ("outcome", "message"),
    [
        ("query-error", "查詢出錯（ProgrammingError）"),
        ("connect-error", "連不上資料庫（OperationalError）"),
    ],
)
def test_errors_say_which_kind_without_the_connection_string(
    tmp_path: Path, outcome: str, message: str
) -> None:
    line, output, _ = _run(tmp_path, outcome)

    assert line.startswith(f"  [沒過] 最近一次 sweep：{message}（")
    assert DATABASE_URL not in output
    assert "not-a-password" not in output


def test_python_failing_on_its_own_fails_without_the_connection_string(tmp_path: Path) -> None:
    line, output, _ = _run(tmp_path, "import-error")

    assert line.startswith("  [沒過] 最近一次 sweep：worker 容器裡的查詢沒有跑完（")
    assert DATABASE_URL not in output
    assert "not-a-password" not in output


def test_no_output_at_all_says_why(tmp_path: Path) -> None:
    # 標準輸入沒有轉進容器時，`python -` 讀到空的程式、什麼都不印。
    line, _, received = _run(tmp_path, "recent", {"FAKE_DROP_STDIN": "1"})

    assert received is None
    assert line.startswith("  [沒過] 最近一次 sweep：查詢沒有任何輸出（")
