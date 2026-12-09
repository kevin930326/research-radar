"""評估不讀問答紀錄與題數（Story 5.3、FR-31、ADR-0076）。

成員問過的問題只屬於本人；評估（檢索評估、分類評估的指令與 services）不准拿它們當題目或資料。這裡
用 AST 看兩件事：

1. 評估的模組（`radar/**/evaluation.py`、`radar/domain/eval_split.py`）從自己出發、沿著 import
   （絕對與相對匯入都算，審查 C-M5）一路走到的模組裡，沒有問答紀錄的三個模組（repo、services、api
   的 `qa_history`）。匯入子模組時 Python 會先執行每一層上層套件的 `__init__.py`，所以走到一個模組
   時，它的上層套件也算走到（審查 R-M1）。
2. 評估的模組**和它們走得到的每一個模組**的字串常值裡，沒有 `qa_log`、`qa_usage` 這兩個表名（大小
   寫都算、要是完整的字；說明文字不算），擋「把查問答紀錄的 SQL 放進評估會呼叫的共用模組」
   （審查 C-M5）。唯一的例外：`radar.domain.backup` 的資料表清單用表名當鍵（整個字串就是表名，
   不是 SQL），見 `BARE_TABLE_NAMES_ALLOWED`。

掃描函式另外用故意寫錯的原始碼證明抓得到。動態匯入（`importlib`）與執行時才組出來的表名是這套
靜態檢查的界線。
"""

import ast
import re

from tests.arch.test_budget_guard_wiring import _radar_sources

QA_HISTORY_MODULES = frozenset(
    {"radar.repo.qa_history", "radar.services.qa_history", "radar.entrypoints.api.qa_history"}
)
QA_TABLES = ("qa_log", "qa_usage")
# 完整的字（前後不是英數字或底線），大小寫不分：`delete_qa_log` 這種識別字不算，`QA_LOG` 算。
_TABLE_WORD = re.compile(r"(?<![a-z0-9_])(qa_log|qa_usage)(?![a-z0-9_])", re.IGNORECASE)
# 評估走得到、而且字串常值裡「整個字串就是表名」是正當用法的模組（理由）。
BARE_TABLE_NAMES_ALLOWED = {
    "radar.domain.backup": "MEMBER_TABLES 用表名當鍵，列出成員資料表（備份與還原的清單，不讀資料）",
}


def _module_name(path: str) -> str:
    name = path.removesuffix(".py").replace("/", ".")
    return name.removesuffix(".__init__")


def _evaluation_paths(sources: dict[str, str]) -> list[str]:
    return sorted(
        path
        for path in sources
        if path.endswith("/evaluation.py") or path == "radar/domain/eval_split.py"
    )


def _absolute(node: ast.ImportFrom, module: str, is_package: bool) -> str | None:
    """`from ... import` 指到的模組全名（相對匯入照 `module` 的位置換算；超出頂層回 None）。"""
    if node.level == 0:
        return node.module
    parts = module.split(".") if is_package else module.split(".")[:-1]
    if node.level - 1 > len(parts) - 1:
        return None
    base = parts[: len(parts) - (node.level - 1)]
    return ".".join([*base, node.module] if node.module else base)


def _imported(
    source: str, known: set[str], *, module: str = "", is_package: bool = False
) -> set[str]:
    """`source`（模組 `module` 的原始碼）直接 import 的 radar 模組（`from radar.x import y` 若
    `radar.x.y` 是模組也算；相對匯入換算成全名）。"""
    found: set[str] = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            found.update(alias.name for alias in node.names if alias.name.startswith("radar"))
        elif isinstance(node, ast.ImportFrom):
            target = _absolute(node, module, is_package)
            if target is None or not target.startswith("radar"):
                continue
            found.add(target)
            found.update(f"{target}.{alias.name}" for alias in node.names)
    return {name for name in found if name in known}


def _packages_above(module: str) -> list[str]:
    """`module` 的每一層上層套件（`radar.repo.x` → `radar`、`radar.repo`）。"""
    parts = module.split(".")
    return [".".join(parts[:end]) for end in range(1, len(parts))]


def _reachable(start: list[str], sources: dict[str, str]) -> set[str]:
    """從 `start`（路徑）出發、沿著 import 走得到的所有 radar 模組（含匯入子模組時會被執行的上層
    套件 `__init__.py`）。"""
    by_module = {_module_name(path): (source, path) for path, source in sources.items()}
    known = set(by_module)
    seen: set[str] = set()
    pending = [_module_name(path) for path in start]
    while pending:
        module = pending.pop()
        if module in seen or module not in by_module:
            continue
        seen.add(module)
        source, path = by_module[module]
        imported = _imported(source, known, module=module, is_package=path.endswith("/__init__.py"))
        # 執行這個模組之前，Python 已經先執行過它每一層上層套件的 `__init__.py`（審查 R-M1）。
        pending.extend((imported | set(_packages_above(module))) - seen)
    return seen


def _docstrings(tree: ast.AST) -> set[int]:
    """模組、類別、函式的說明文字（第一句的字串常值）的 `id`。"""
    found: set[int] = set()
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Module | ast.ClassDef | ast.FunctionDef | ast.AsyncFunctionDef)
            and node.body
        ):
            first = node.body[0]
            if isinstance(first, ast.Expr) and isinstance(first.value, ast.Constant):
                found.add(id(first.value))
    return found


def _table_mentions(source: str, *, bare_names_allowed: bool = False) -> list[str]:
    """`source` 的字串常值（說明文字除外）裡出現的問答紀錄表名（小寫）。`bare_names_allowed`：
    整個字串就是表名的不算。"""
    tree = ast.parse(source)
    docstrings = _docstrings(tree)
    found: set[str] = set()
    for node in ast.walk(tree):
        if not (isinstance(node, ast.Constant) and isinstance(node.value, str)):
            continue
        if id(node) in docstrings:
            continue
        if bare_names_allowed and node.value in QA_TABLES:
            continue
        found.update(match.lower() for match in _TABLE_WORD.findall(node.value))
    return sorted(found)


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


def test_evaluation_and_everything_it_reaches_never_name_the_qa_tables() -> None:
    sources = _radar_sources()
    by_module = {_module_name(path): source for path, source in sources.items()}
    reachable = _reachable(_evaluation_paths(sources), sources)
    assert "radar.repo.db" in reachable  # 共用的模組真的有掃到
    assert set(BARE_TABLE_NAMES_ALLOWED) <= reachable  # 例外清單沒有過時

    problems = {
        module: mentions
        for module in sorted(reachable)
        if (
            mentions := _table_mentions(
                by_module[module], bare_names_allowed=module in BARE_TABLE_NAMES_ALLOWED
            )
        )
    }

    assert problems == {}


def test_the_scan_catches_imports_and_table_names() -> None:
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


def test_the_scan_follows_relative_imports() -> None:
    # 審查 C-M5：`from . import helper`、`from ..repo import qa_history`、`from .helper import x`。
    sources = {
        "radar/services/evaluation.py": "from . import helper\nfrom .other import thing\n",
        "radar/services/helper.py": "from ..repo import qa_history\n",
        "radar/services/other.py": "",
        "radar/repo/__init__.py": "from .qa_history import list_qa_logs\n",
        "radar/repo/qa_history.py": "",
    }

    assert _reachable(["radar/services/evaluation.py"], sources) == {
        "radar.services.evaluation",
        "radar.services.helper",
        "radar.services.other",
        "radar.repo",
        "radar.repo.qa_history",
    }
    assert _reachable(["radar/repo/__init__.py"], sources) == {
        "radar.repo",
        "radar.repo.qa_history",
    }


def test_importing_a_submodule_also_runs_its_package_inits() -> None:
    # 審查 R-M1：評估只匯入 `radar.repo.inner.thing`，但 Python 會先執行 `radar/repo/__init__.py`
    # 與 `radar/repo/inner/__init__.py`；兩個初始化檔一個匯入問答紀錄、一個寫了表名，都要抓到。
    sources = {
        "radar/services/evaluation.py": "from radar.repo.inner.thing import helper\n",
        "radar/repo/__init__.py": 'SQL = "SELECT question FROM qa_log"\n',
        "radar/repo/inner/__init__.py": "from radar.repo.qa_history import list_qa_logs\n",
        "radar/repo/inner/thing.py": "",
        "radar/repo/qa_history.py": "",
    }

    reachable = _reachable(["radar/services/evaluation.py"], sources)

    assert reachable == {
        "radar.services.evaluation",
        "radar.repo",
        "radar.repo.inner",
        "radar.repo.inner.thing",
        "radar.repo.qa_history",
    }
    assert reachable & QA_HISTORY_MODULES == {"radar.repo.qa_history"}
    assert _table_mentions(sources["radar/repo/__init__.py"]) == ["qa_log"]


def test_the_scan_catches_sql_in_a_shared_module_and_upper_case_names() -> None:
    # 審查 C-M5：評估沒寫表名，但它呼叫的共用模組寫了；表名大寫也算；說明文字與識別字的一部分
    # 不算；整個字串就是表名只在例外模組放行。
    shared = 'SQL = "select question from QA_LOG"\n'
    assert _table_mentions(shared) == ["qa_log"]
    assert _table_mentions('X = "SELECT 1 FROM Qa_Usage WHERE true"\n') == ["qa_usage"]
    assert _table_mentions('"""說明裡提到 qa_log。"""\n') == []
    assert _table_mentions('ACTION = "delete_qa_log"\n') == []
    assert _table_mentions('TABLES = {"qa_log": "x"}\n') == ["qa_log"]
    assert _table_mentions('TABLES = {"qa_log": "x"}\n', bare_names_allowed=True) == []
    assert _table_mentions('SQL = "DELETE FROM qa_log"\n', bare_names_allowed=True) == ["qa_log"]
