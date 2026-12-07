"""問答只能走自己的閘門入口（Story 5.1、ADR-0071、審查 C1）：

舊的文字入口 `run_paperless_text_job` 的工作清單（`PAPERLESS_TASKS`）本來就含 `qa_answer`，而且它會
把模型輸出與原始回應存進 `llm_call`。問答的原始回應不能存（AD-13、ADR-0006），所以這裡用 AST 掃
`radar/`（不改舊入口的行為）：

1. 呼叫 `run_paperless_text_job`（直接名稱或 `模組.run_paperless_text_job`）時，工作（第 5 個位置
   參數或 `task=`）一定要直接寫 `LlmTask.QUERY_TRANSLATE`；變數、`*args`、`**kwargs` 都不算。它也
   不能被拿去別處用（`functools.partial`、指派給別的名字）、不能 `import ... as` 換名字。
2. `qa_answer` 這個工作（`LlmTask.QA_ANSWER`、字串 `"qa_answer"`）只准出現在登記它的地方
   （`domain/ai_outputs.py` 的定義與 `PAPERLESS_TASKS`、`domain/budget.py` 的只檢索判斷、
   `domain/prompt_hashes.py` 的 prompt 登記）與閘門的 `run_qa_answer_job` 裡面。之後真的要在別處用
   （例如 Story 5.3 的每日題數），把那個地方與理由加進 `QA_ANSWER_ALLOWED`。

掃描函式另外用故意寫錯的原始碼證明抓得到。
"""

import ast
from collections.abc import Mapping

from tests.arch.test_budget_guard_wiring import GATEWAY, _named, _radar_sources

TEXT_JOB = "run_paperless_text_job"
TASK_POSITION = 4  # run_paperless_text_job(actor, database, provider, config, task, text, ...)
QA_ANSWER = "QA_ANSWER"
QA_ANSWER_VALUE = "qa_answer"
QA_ENTRY = "run_qa_answer_job"
# 檔案 → 理由。閘門另外只准在 `run_qa_answer_job` 裡面。
QA_ANSWER_ALLOWED: dict[str, str] = {
    "radar/domain/ai_outputs.py": "定義 LlmTask.QA_ANSWER、登記 PAPERLESS_TASKS",
    "radar/domain/budget.py": "只檢索＝問答的預算不准（BudgetStatus.retrieval_only）",
    "radar/domain/prompt_hashes.py": "prompt 版本與雜湊的登記（字串 key）",
}


def _is_query_translate(node: ast.expr) -> bool:
    return (
        isinstance(node, ast.Attribute)
        and node.attr == "QUERY_TRANSLATE"
        and _named(node.value, "LlmTask")
    )


def _text_job_problem(call: ast.Call) -> str | None:
    if any(isinstance(arg, ast.Starred) for arg in call.args) or any(
        keyword.arg is None for keyword in call.keywords
    ):
        return "用 *args／**kwargs 傳參數，看不出工作是什麼"
    tasks = [keyword.value for keyword in call.keywords if keyword.arg == "task"]
    if len(call.args) > TASK_POSITION:
        tasks.append(call.args[TASK_POSITION])
    if len(tasks) != 1:
        return "看不出工作是什麼"
    if not _is_query_translate(tasks[0]):
        return "的工作只能直接寫 LlmTask.QUERY_TRANSLATE（問答走 run_qa_answer_job）"
    return None


def _mentions_qa_answer(node: ast.AST) -> bool:
    return (isinstance(node, ast.Attribute) and node.attr == QA_ANSWER) or (
        isinstance(node, ast.Constant) and node.value == QA_ANSWER_VALUE
    )


def _qa_entry_nodes(tree: ast.Module) -> set[int]:
    """閘門裡 `def run_qa_answer_job` 底下所有節點的 id。"""
    inside: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef) and node.name == QA_ENTRY:
            inside.update(id(child) for child in ast.walk(node))
    return inside


def _exported_names(tree: ast.Module) -> set[int]:
    """閘門 `__all__ = [...]` 裡字串常值的節點 id。"""
    exported: set[int] = set()
    for node in tree.body:
        if (
            isinstance(node, ast.Assign)
            and any(_named(target, "__all__") for target in node.targets)
            and isinstance(node.value, ast.List | ast.Tuple)
        ):
            exported.update(id(item) for item in node.value.elts if isinstance(item, ast.Constant))
    return exported


def entry_problems(sources: Mapping[str, str]) -> list[str]:
    """`sources`（相對路徑 → 原始碼）裡違反上面兩條規則的地方。"""
    problems: list[str] = []
    for relative, source in sorted(sources.items()):
        tree = ast.parse(source)
        called = {
            id(node.func)
            for node in ast.walk(tree)
            if isinstance(node, ast.Call) and _named(node.func, TEXT_JOB)
        }
        allowed_nodes = _qa_entry_nodes(tree) if relative == GATEWAY else set()
        exported = _exported_names(tree) if relative == GATEWAY else set()
        for node in ast.walk(tree):
            line = getattr(node, "lineno", 0)
            if isinstance(node, ast.Call) and _named(node.func, TEXT_JOB):
                problem = _text_job_problem(node)
                if problem is not None:
                    problems.append(f"{relative}:{line}：{TEXT_JOB}(...) {problem}")
            elif _named(node, TEXT_JOB) and id(node) not in called:
                # 閘門自己也不例外（Codex 複查：閘門裡先指派給別的名字再呼叫）。
                problems.append(f"{relative}:{line}：{TEXT_JOB} 只能直接呼叫，不能拿去別處用")
            elif (
                isinstance(node, ast.Constant)
                and node.value == TEXT_JOB
                and id(node) not in exported
            ):
                # 用字串取函式（`getattr(模組, "run_paperless_text_job")`）看不出工作是什麼
                # （Codex 複查）。只放過閘門 `__all__` 裡的那一個。
                problems.append(f"{relative}:{line}：{TEXT_JOB} 不能用字串取用")
            elif isinstance(node, ast.ImportFrom):
                for alias in node.names:
                    if alias.name == TEXT_JOB and alias.asname not in (None, TEXT_JOB):
                        problems.append(f"{relative}:{line}：{TEXT_JOB} 不能 import 成別的名字")
            if (
                _mentions_qa_answer(node)
                and relative not in QA_ANSWER_ALLOWED
                and id(node) not in allowed_nodes
            ):
                problems.append(
                    f"{relative}:{line}：qa_answer 只能經 {QA_ENTRY}（或登記在 QA_ANSWER_ALLOWED）"
                )
    return problems


def test_qa_answer_only_goes_through_its_own_entry() -> None:
    sources = _radar_sources()

    assert entry_problems(sources) == []
    # 掃描真的看得到：翻譯有一個呼叫舊入口的地方、閘門裡有問答入口用到 QA_ANSWER。
    translation = ast.parse(sources["radar/services/query_translation.py"])
    assert any(
        isinstance(node, ast.Call) and _named(node.func, TEXT_JOB) for node in ast.walk(translation)
    )
    gateway = ast.parse(sources[GATEWAY])
    inside = _qa_entry_nodes(gateway)
    assert any(_mentions_qa_answer(node) and id(node) in inside for node in ast.walk(gateway))
    for relative in QA_ANSWER_ALLOWED:
        assert relative in sources, relative


def test_scanner_catches_each_mistake() -> None:
    sources = {
        "radar/services/qa_old_entry.py": (
            "def f(a, d, p, c, q):\n"
            "    return run_paperless_text_job(a, d, p, c, LlmTask.QA_ANSWER, q,"
            " validate_output=str, budget_allows=BudgetGuard(d, c))\n"
        ),
        "radar/services/keyword_task.py": (
            "def f(a, d, p, c, q):\n"
            "    return llm_gateway.run_paperless_text_job(a, d, p, c, task=LlmTask.CLASSIFY,"
            " text=q, validate_output=str, budget_allows=BudgetGuard(d, c))\n"
        ),
        "radar/services/variable_task.py": (
            "def f(a, d, p, c, q, task):\n"
            "    return run_paperless_text_job(a, d, p, c, task, q,"
            " validate_output=str, budget_allows=BudgetGuard(d, c))\n"
        ),
        "radar/services/string_task.py": (
            "def f(a, d, p, c, q):\n"
            "    return run_paperless_text_job(a, d, p, c, LlmTask('qa_answer'), q,"
            " validate_output=str, budget_allows=BudgetGuard(d, c))\n"
        ),
        "radar/services/starred.py": ("def f(*args):\n    return run_paperless_text_job(*args)\n"),
        "radar/services/kwargs.py": (
            "def f(a, d, p, c, q, **kwargs):\n"
            "    return run_paperless_text_job(a, d, p, c, LlmTask.QUERY_TRANSLATE, q, **kwargs)\n"
        ),
        "radar/services/partial.py": (
            "import functools\n"
            "job = functools.partial(run_paperless_text_job, task=LlmTask.QUERY_TRANSLATE)\n"
        ),
        "radar/services/alias.py": (
            "from radar.services.llm_gateway import run_paperless_text_job as run\n"
        ),
        "radar/services/mentions.py": "TASK = LlmTask.QA_ANSWER\n",
        "radar/services/mentions_value.py": "TASK = 'qa_answer'\n",
        # 閘門裡、問答入口以外的地方也不行。
        GATEWAY: (
            '__all__ = ["run_paperless_text_job", "run_qa_answer_job"]\n'
            "def run_qa_answer_job():\n    task = LlmTask.QA_ANSWER\n"
            "def other():\n    task = LlmTask.QA_ANSWER\n"
            # 閘門裡先指派給別的名字（Codex 複查）。
            "run = run_paperless_text_job\n"
        ),
        # 用字串取函式（Codex 複查）。
        "radar/services/getattr_entry.py": (
            "job = getattr(llm_gateway, 'run_paperless_text_job')\n"
        ),
        # 不算：翻譯的正確寫法（位置參數、關鍵字、模組屬性）、登記的地方、SQL 字串裡的字。
        "radar/services/good.py": (
            "from radar.services.llm_gateway import run_paperless_text_job\n"
            "def f(a, d, p, c, q):\n"
            "    run_paperless_text_job(a, d, p, c, LlmTask.QUERY_TRANSLATE, q,"
            " validate_output=str, budget_allows=BudgetGuard(d, c))\n"
            "    llm_gateway.run_paperless_text_job(a, d, p, c, task=LlmTask.QUERY_TRANSLATE,"
            " text=q, validate_output=str, budget_allows=BudgetGuard(d, c))\n"
            "SQL = \"task IN ('query_translate', 'qa_answer')\"\n"
        ),
        "radar/domain/budget.py": "x = LlmTask.QA_ANSWER\n",
    }

    problems = entry_problems(sources)

    assert sorted(problem.split(":")[0] for problem in problems) == [
        "radar/services/alias.py",
        "radar/services/getattr_entry.py",
        "radar/services/keyword_task.py",
        "radar/services/kwargs.py",
        "radar/services/llm_gateway.py",
        "radar/services/llm_gateway.py",
        "radar/services/mentions.py",
        "radar/services/mentions_value.py",
        "radar/services/partial.py",
        "radar/services/qa_old_entry.py",
        "radar/services/qa_old_entry.py",  # 用舊入口、而且在問答入口以外提到 QA_ANSWER
        "radar/services/starred.py",
        "radar/services/string_task.py",
        "radar/services/string_task.py",
        "radar/services/variable_task.py",
    ], problems
