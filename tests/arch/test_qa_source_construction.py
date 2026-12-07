"""問答送給模型的摘要，來源由資料列推出（Story 5.1、ADR-0071、審查 C2）：

閘門 `run_qa_answer_job` 收的是 `QaPaper`，每篇摘要的放行來源照 `QaPaper.abstract.source`。型別本身
誰都建得出來，所以「來源不能由呼叫端自由指定」靠這條架構測試保證：正式程式（`radar/`）裡建立
`QaPaper`、`QaPaperSource`、`CurrentAbstract` 的地方，只准在下面登記的模組（都是從資料列組，或從
資料列組好的物件再組）：

- `QaPaper`：`domain/qa.py`（`split_candidates` 從 `QaPaperSource` 組）。
- `QaPaperSource`：`repo/papers.py`（`list_qa_paper_sources` 從資料列組）。
- `CurrentAbstract`：`repo/papers.py`、`repo/embeddings.py`（原本就有的建構處，都從 `paper_abstract`
  的資料列組）。

規則：直接名稱或 `模組.名稱` 的呼叫只准在登記的模組；也不能 `import ... as` 換名字、不能指派給別的
名字（那樣就掃不到）。型別標註、`isinstance` 用到名稱不算。限制：`dataclasses.replace(物件, …)`
改欄位看不出型別，AST 掃不到（正式程式現在只有 `domain/qa.py` 對 `QaPaper` 用它）。

掃描函式另外用故意寫錯的原始碼證明抓得到。
"""

import ast
from collections.abc import Mapping

from tests.arch.test_budget_guard_wiring import _named, _radar_sources

ALLOWED: dict[str, frozenset[str]] = {
    "QaPaper": frozenset({"radar/domain/qa.py"}),
    "QaPaperSource": frozenset({"radar/repo/papers.py"}),
    "CurrentAbstract": frozenset({"radar/repo/papers.py", "radar/repo/embeddings.py"}),
}


def construction_problems(sources: Mapping[str, str]) -> list[str]:
    """`sources`（相對路徑 → 原始碼）裡在登記以外的地方建立這三種物件、或換名字的地方。"""
    problems: list[str] = []
    for relative, source in sorted(sources.items()):
        tree = ast.parse(source)
        for node in ast.walk(tree):
            line = getattr(node, "lineno", 0)
            for name, allowed in ALLOWED.items():
                if isinstance(node, ast.Call) and _named(node.func, name):
                    if relative not in allowed:
                        problems.append(f"{relative}:{line}：{name}(...) 只能在 {sorted(allowed)}")
                elif isinstance(node, ast.ImportFrom):
                    for alias in node.names:
                        if alias.name == name and alias.asname not in (None, name):
                            problems.append(f"{relative}:{line}：{name} 不能 import 成別的名字")
                elif (
                    isinstance(node, (ast.Assign, ast.AnnAssign))
                    and node.value is not None
                    and _named(node.value, name)
                ):
                    problems.append(f"{relative}:{line}：{name} 不能指派給別的名字")
    return problems


def test_qa_sources_are_built_only_from_rows() -> None:
    sources = _radar_sources()

    assert construction_problems(sources) == []
    # 登記的地方真的有建構（名單不是空轉）。
    for name, allowed in ALLOWED.items():
        for relative in allowed:
            tree = ast.parse(sources[relative])
            assert any(
                isinstance(node, ast.Call) and _named(node.func, name) for node in ast.walk(tree)
            ), (name, relative)


def test_scanner_catches_each_mistake() -> None:
    sources = {
        "radar/services/forged.py": (
            "def f(paper_id, text):\n"
            "    abstract = CurrentAbstract(id=paper_id, source=AbstractSource.OPENALEX,"
            " content=text)\n"
            "    return QaPaper(1, paper_id, 't', abstract)\n"
        ),
        "radar/services/module_attr.py": (
            "def f(x):\n    return qa.QaPaperSource(x, 't', None, 2020, 1)\n"
        ),
        "radar/services/alias.py": "from radar.domain.qa import QaPaper as Paper\n",
        "radar/services/assigned.py": "Made = ai_outputs.CurrentAbstract\n",
        "radar/domain/qa.py": "def f(x):\n    return CurrentAbstract(x, s, 't')\n",
        # 不算：登記的地方、型別標註、isinstance、名字只是像。
        "radar/repo/papers.py": (
            "def f(row):\n"
            "    a = CurrentAbstract(id=row.id, source=row.source, content=row.content)\n"
            "    return QaPaperSource(row.id, row.title, a, 2020, 1)\n"
        ),
        "radar/services/good.py": (
            "from radar.domain.qa import QaPaper\n"
            "def f(papers: list[QaPaper], x: object) -> bool:\n"
            "    paper: QaPaper = papers[0]\n"
            "    return isinstance(x, QaPaper) and QaPapers(paper)\n"
        ),
    }

    problems = construction_problems(sources)

    assert sorted(problem.split(":")[0] for problem in problems) == [
        "radar/domain/qa.py",
        "radar/services/alias.py",
        "radar/services/assigned.py",
        "radar/services/forged.py",
        "radar/services/forged.py",
        "radar/services/module_attr.py",
    ], problems
