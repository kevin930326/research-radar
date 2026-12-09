"""評估不讀問答紀錄與題數（Story 5.3、FR-31、ADR-0076）。

成員問過的問題只屬於本人；評估（檢索評估、分類評估的指令與 services）不准拿它們當題目或資料。這裡
用 AST 看兩件事：

1. 評估的模組（`radar/**/evaluation.py`、`radar/domain/eval_split.py`）從自己出發、沿著
   `import radar...` 一路走到的模組裡，沒有問答紀錄的三個模組（repo、services、api 的
   `qa_history`）。
2. 那些評估的模組裡沒有 `qa_log`、`qa_usage` 這兩個字串（擋直接寫 SQL）。

掃描函式另外用故意寫錯的原始碼證明抓得到。
"""

import ast

from tests.arch.test_budget_guard_wiring import _radar_sources

QA_HISTORY_MODULES = frozenset(
    {"radar.repo.qa_history", "radar.services.qa_history", "radar.entrypoints.api.qa_history"}
)
QA_TABLES = ("qa_log", "qa_usage")


def _module_name(path: str) -> str:
    name = path.removesuffix(".py").replace("/", ".")
    return name.removesuffix(".__init__")


def _evaluation_paths(sources: dict[str, str]) -> list[str]:
    return sorted(
        path
        for path in sources
        if path.endswith("/evaluation.py") or path == "radar/domain/eval_split.py"
    )


def _imported(source: str, known: set[str]) -> set[str]:
    """`source` 直接 import 的 radar 模組（`from radar.x import y` 若 `radar.x.y` 是模組也算）。"""
    found: set[str] = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            found.update(alias.name for alias in node.names if alias.name.startswith("radar"))
        elif isinstance(node, ast.ImportFrom) and node.module and node.module.startswith("radar"):
            found.add(node.module)
            found.update(f"{node.module}.{alias.name}" for alias in node.names)
    return {name for name in found if name in known}


def _reachable(start: list[str], sources: dict[str, str]) -> set[str]:
    """從 `start`（路徑）出發、沿著 import 走得到的所有 radar 模組。"""
    by_module = {_module_name(path): source for path, source in sources.items()}
    known = set(by_module)
    seen: set[str] = set()
    pending = [_module_name(path) for path in start]
    while pending:
        module = pending.pop()
        if module in seen or module not in by_module:
            continue
        seen.add(module)
        pending.extend(_imported(by_module[module], known) - seen)
    return seen


def _table_mentions(source: str) -> list[str]:
    """`source` 的字串常值裡出現的問答紀錄表名。"""
    return sorted(
        {
            table
            for node in ast.walk(ast.parse(source))
            if isinstance(node, ast.Constant) and isinstance(node.value, str)
            for table in QA_TABLES
            if table in node.value
        }
    )


def test_evaluation_never_reaches_the_qa_history_modules() -> None:
    sources = _radar_sources()
    start = _evaluation_paths(sources)
    assert {
        "radar/entrypoints/cli/evaluation.py",
        "radar/services/evaluation.py",
        "radar/repo/evaluation.py",
        "radar/domain/evaluation.py",
        "radar/domain/eval_split.py",
    } <= set(start)  # 先確認真的掃到評估的模組，負向斷言才算數

    reachable = _reachable(start, sources)

    assert "radar.services.retrieval" in reachable  # 走得到評估真的用的模組
    assert reachable & QA_HISTORY_MODULES == set()


def test_evaluation_modules_never_name_the_qa_tables() -> None:
    sources = _radar_sources()

    problems = {
        path: mentions
        for path in _evaluation_paths(sources)
        if (mentions := _table_mentions(sources[path]))
    }

    assert problems == {}


def test_the_scan_catches_a_direct_or_indirect_import_and_a_raw_table_name() -> None:
    sources = {
        "radar/services/evaluation.py": "from radar.services import helper\n",
        "radar/services/helper.py": "from radar.repo.qa_history import list_qa_logs\n",
        "radar/repo/qa_history.py": "",
        "radar/repo/evaluation.py": 'SQL = "SELECT question FROM qa_log"\n',
    }

    assert _reachable(["radar/services/evaluation.py"], sources) == {
        "radar.services.evaluation",
        "radar.services.helper",
        "radar.repo.qa_history",
    }
    assert _table_mentions(sources["radar/repo/evaluation.py"]) == ["qa_log"]
    assert _table_mentions("SQL = 'SELECT question_count FROM qa_usage'") == ["qa_usage"]
    assert _table_mentions("from radar.repo.papers import x\n") == []
