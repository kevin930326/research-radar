"""重用先算好的翻譯只限評估（epic-4g、ADR-0068；比照 `test_query_vector_reuse.py`）：

1. 呼叫 `retrieve(...)` 時帶 `translation=` 或 `english_vector=` 關鍵字的地方只有
   `radar/services/evaluation.py`（`radar eval search` 每題只翻一次、各組共用）。API 與其他地方
   都不傳：搜尋一定經 `retrieve` 自己翻（經 LLM 閘門、預算、記帳）。組 `RetrievalSetup(translation=
   翻譯的設定)` 不算（那是設定，不是先算好的翻譯）。
2. `QueryTranslation(` 只在 `radar/services/query_translation.py` 建立（帶封條；別處自己建的
   `retrieve` 也會拒收）。

檢查函式另外拿故意寫錯的假原始碼證明抓得到。
"""

import ast
from collections.abc import Iterator
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
RADAR = ROOT / "radar"
REUSERS = frozenset({"radar/services/evaluation.py"})
BUILDERS = frozenset({"radar/services/query_translation.py"})
KEYWORDS = ("translation", "english_vector")


def _call_name(node: ast.Call) -> str | None:
    if isinstance(node.func, ast.Name):
        return node.func.id
    if isinstance(node.func, ast.Attribute):
        return node.func.attr
    return None


def _offences(relative: str, source: str) -> Iterator[str]:
    for node in ast.walk(ast.parse(source)):
        if not isinstance(node, ast.Call):
            continue
        if relative not in REUSERS and _call_name(node) == "retrieve":
            for keyword in node.keywords:
                if keyword.arg in KEYWORDS:
                    yield f"{relative}:{node.lineno} 傳了 {keyword.arg}"
        if relative not in BUILDERS and _call_name(node) == "QueryTranslation":
            yield f"{relative}:{node.lineno} 自己建 QueryTranslation"


def test_only_the_evaluation_service_reuses_translations() -> None:
    offences = [
        offence
        for path in sorted(RADAR.rglob("*.py"))
        for offence in _offences(path.relative_to(ROOT).as_posix(), path.read_text("utf-8"))
    ]

    assert offences == []


def test_the_check_catches_api_code_passing_a_translation() -> None:
    bad = (
        "def handler(viewer, database, setup, vector, made, english):\n"
        "    retrieve(viewer, database, setup, query='q', query_vector=vector,\n"
        "             translation=made, english_vector=english)\n"
        "    return QueryTranslation(query='q', text='t', reason=None, called=False,\n"
        "                            cost_usd=None, seal=b'')\n"
        "RetrievalSetup(embedding=e, retrieval=r, translation=setup)\n"
    )

    assert list(_offences("radar/entrypoints/api/paper_list.py", bad)) == [
        "radar/entrypoints/api/paper_list.py:2 傳了 translation",
        "radar/entrypoints/api/paper_list.py:2 傳了 english_vector",
        "radar/entrypoints/api/paper_list.py:4 自己建 QueryTranslation",
    ]
    assert list(_offences("radar/services/evaluation.py", bad)) == [
        "radar/services/evaluation.py:4 自己建 QueryTranslation",
    ]
