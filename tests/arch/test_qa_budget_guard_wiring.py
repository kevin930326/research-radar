"""問答的閘門入口也要接預算檢查（Story 5.1、ADR-0071、NFR-3）：`radar/` 裡每個
`run_qa_answer_job(...)` 呼叫都要寫 `budget_allows=BudgetGuard(...)`，規則和 `run_llm_job`、
`run_paperless_text_job` 一樣（`tests/arch/test_budget_guard_wiring.py`、
`test_paperless_budget_guard_wiring.py`）：

- 一定要有 `budget_allows=` 關鍵字，值是 `BudgetGuard(...)` 這個呼叫本身；變數、lambda、
  `**kwargs` 都不算。
- 不能被拿去別處用（`functools.partial`、指派給別的名字），也不能 `import ... as` 換名字。
- 閘門自己（`radar/services/llm_gateway.py`）定義它，不算。

掃描函式另外用故意寫錯的原始碼證明抓得到（審查 U11 補了 `None`、別的 guard、沒呼叫的
`BudgetGuard`、位置參數、模組屬性形式漏接）。「真的有一個呼叫的地方」用 AST 判斷（審查 U10：子字串
連註解或字串都會過）。別名、`getattr` 這類繞法是全專案接線測試共有的限制，和既有的
`test_budget_guard_wiring.py` 一致（triage U10）。
"""

import ast
from collections.abc import Mapping

from tests.arch.test_budget_guard_wiring import GATEWAY, _call_problem, _named, _radar_sources

FUNCTION = "run_qa_answer_job"


def wiring_problems(sources: Mapping[str, str]) -> list[str]:
    """`sources`（相對路徑 → 原始碼）裡違反接線規則的地方。"""
    problems: list[str] = []
    for relative, source in sorted(sources.items()):
        if relative == GATEWAY:
            continue
        tree = ast.parse(source)
        called = {
            id(node.func)
            for node in ast.walk(tree)
            if isinstance(node, ast.Call) and _named(node.func, FUNCTION)
        }
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and _named(node.func, FUNCTION):
                problem = _call_problem(node)
                if problem is not None:
                    problems.append(f"{relative}:{node.lineno}：{FUNCTION}(...) {problem}")
            elif _named(node, FUNCTION) and id(node) not in called:
                line = getattr(node, "lineno", 0)
                problems.append(f"{relative}:{line}：{FUNCTION} 只能直接呼叫，不能拿去別處用")
            elif isinstance(node, ast.ImportFrom):
                for alias in node.names:
                    if alias.name == FUNCTION and alias.asname not in (None, FUNCTION):
                        problems.append(
                            f"{relative}:{node.lineno}：{FUNCTION} 不能 import 成別的名字"
                        )
    return problems


def test_every_qa_call_passes_budget_guard() -> None:
    sources = _radar_sources()

    assert wiring_problems(sources) == []
    # 掃描真的看得到閘門的定義，也真的有一個呼叫的地方（問答）。
    assert f"def {FUNCTION}(" in sources[GATEWAY]
    assert call_sites(sources["radar/services/qa.py"]) >= 1


def call_sites(source: str) -> int:
    """原始碼裡真的呼叫 `run_qa_answer_job(...)` 的地方有幾個（AST；註解與字串不算）。"""
    return sum(
        1
        for node in ast.walk(ast.parse(source))
        if isinstance(node, ast.Call) and _named(node.func, FUNCTION)
    )


def test_call_sites_ignore_comments_and_strings() -> None:
    assert call_sites("# run_qa_answer_job(\nx = 'run_qa_answer_job(a)'\n") == 0
    assert call_sites("llm_gateway.run_qa_answer_job(a, budget_allows=BudgetGuard(d, b))\n") == 1


def test_scanner_catches_each_mistake() -> None:
    sources = {
        "radar/services/missing.py": (
            "def f(a, d, p, c, q, ps, k):\n"
            "    return run_qa_answer_job(a, d, p, c, q, ps, topic_keys=k)\n"
        ),
        "radar/services/lambda_.py": (
            "def f(a, d, p, c, q, ps, k):\n"
            "    return run_qa_answer_job(a, d, p, c, q, ps, topic_keys=k,"
            " budget_allows=lambda _t: True)\n"
        ),
        "radar/services/variable.py": (
            "def f(a, d, p, c, q, ps, k, guard):\n"
            "    return run_qa_answer_job(a, d, p, c, q, ps, topic_keys=k, budget_allows=guard)\n"
        ),
        "radar/services/kwargs.py": (
            "def f(a, d, p, c, q, ps, **kwargs):\n"
            "    return run_qa_answer_job(a, d, p, c, q, ps,"
            " budget_allows=BudgetGuard(d, c), **kwargs)\n"
        ),
        "radar/services/partial.py": (
            "import functools\n"
            "def f():\n"
            "    return functools.partial(run_qa_answer_job, budget_allows=lambda _t: True)\n"
        ),
        "radar/services/assigned.py": "job = run_qa_answer_job\n",
        "radar/services/alias.py": (
            "from radar.services.llm_gateway import run_qa_answer_job as run\n"
        ),
        "radar/services/none_.py": (
            "def f(a, d, p, c, q, ps, k):\n"
            "    return run_qa_answer_job(a, d, p, c, q, ps, topic_keys=k, budget_allows=None)\n"
        ),
        "radar/services/other_guard.py": (
            "def f(a, d, p, c, q, ps, k, b):\n"
            "    return run_qa_answer_job(a, d, p, c, q, ps, topic_keys=k,"
            " budget_allows=OtherGuard(d, b))\n"
        ),
        "radar/services/uncalled.py": (
            "def f(a, d, p, c, q, ps, k):\n"
            "    return run_qa_answer_job(a, d, p, c, q, ps, topic_keys=k,"
            " budget_allows=BudgetGuard)\n"
        ),
        "radar/services/positional.py": (
            "def f(a, d, p, c, q, ps, k, b):\n"
            "    return run_qa_answer_job(a, d, p, c, q, ps, k, BudgetGuard(d, b))\n"
        ),
        "radar/services/module_attr.py": (
            "from radar.services import llm_gateway\n"
            "def f(a, d, p, c, q, ps, k):\n"
            "    return llm_gateway.run_qa_answer_job(a, d, p, c, q, ps, topic_keys=k)\n"
        ),
        # 不算：正確的寫法（直接名稱、模組屬性）、閘門自己、名字只是像。
        "radar/services/good.py": (
            "from radar.services.budget import BudgetGuard\n"
            "from radar.services import budget, llm_gateway\n"
            "from radar.services.llm_gateway import run_qa_answer_job\n"
            "def f(a, d, p, c, q, ps, k, b):\n"
            "    run_qa_answer_job(\n"
            "        a, d, p, c, q, ps, topic_keys=k, budget_allows=BudgetGuard(d, b)\n"
            "    )\n"
            "    llm_gateway.run_qa_answer_job(\n"
            "        a, d, p, c, q, ps, topic_keys=k, budget_allows=budget.BudgetGuard(d, b)\n"
            "    )\n"
        ),
        GATEWAY: "def run_qa_answer_job(*, budget_allows):\n    return 1\n",
        "radar/services/other.py": "def run_qa_answer_jobs(x):\n    return x\n",
    }

    problems = wiring_problems(sources)

    assert sorted(problem.split(":")[0] for problem in problems) == [
        "radar/services/alias.py",
        "radar/services/assigned.py",
        "radar/services/kwargs.py",
        "radar/services/lambda_.py",
        "radar/services/missing.py",
        "radar/services/module_attr.py",
        "radar/services/none_.py",
        "radar/services/other_guard.py",
        "radar/services/partial.py",
        "radar/services/positional.py",
        "radar/services/uncalled.py",
        "radar/services/variable.py",
    ], problems
