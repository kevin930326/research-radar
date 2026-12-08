"""問答的檢索一律不翻譯（Kevin 2026-12-08 決定、ADR-0072）：問答的兩個檔（`radar/services/qa.py`、
`radar/entrypoints/api/qa.py`）裡

- 每個 `retrieve(...)` 呼叫的檢索設定（第 3 個位置參數或 `setup=`）都是 `_without_translation(...)`
  這個呼叫本身（變數、`**kwargs` 都不算），而且不帶 `translation=`、`english_vector=`（已經翻好的
  譯文與它的向量；`retrieve` 這兩個參數只能用關鍵字傳，位置參數傳不進去）；
- `retrieve` 只能直接呼叫，不能拿去別處用或 import 成別的名字；
- 不 import 翻譯的模組（`radar.services.query_translation`；絕對、相對匯入都算），不碰翻譯的快取與
  執行緒池；
- `_without_translation` 真的把 `query_translate` 關掉、拿掉翻譯的 provider。

掃描函式另外用故意寫錯的原始碼證明抓得到。守不住的寫法（審查 A13）：經過別的模組轉手的包裝函式、
在區域範圍重新定義一個也叫 `_without_translation` 的函式、動態匯入（`importlib`）。這些由行為測試
守：翻譯的模型沒被呼叫、沒有 run 與帳、資料庫找不到譯文、對照組「找論文」照樣翻譯——
`tests/integration/test_qa_stream.py` 的
`test_qa_retrieval_is_never_translated_but_paper_search_still_is`。
"""

import ast
from datetime import UTC, datetime

import pytest

from radar.adapters.fake import FakeEmbeddingProvider
from radar.config import load_embedding_config, load_retrieval_config
from radar.domain.policy import CloudPolicy
from radar.services.qa import _without_translation
from radar.services.query_translation import QueryTranslationSetup
from radar.services.retrieval import RetrievalSetup
from tests.arch.test_budget_guard_wiring import _named, _radar_sources
from tests.database import ROOT

QA = "radar/services/qa.py"
QA_FILES = ("radar/services/qa.py", "radar/entrypoints/api/qa.py")
FUNCTION = "retrieve"
GUARD = "_without_translation"
TRANSLATION_MODULE = "radar.services.query_translation"
FORBIDDEN_KEYWORDS = frozenset({"translation", "english_vector"})


def _setup_argument(call: ast.Call) -> ast.expr | None:
    if len(call.args) >= 3:
        return call.args[2]
    values = [keyword.value for keyword in call.keywords if keyword.arg == "setup"]
    return values[0] if values else None


def _call_problem(call: ast.Call) -> str | None:
    if any(keyword.arg is None for keyword in call.keywords):
        return "用 **kwargs 傳參數，看不出檢索設定是什麼"
    forbidden = sorted(
        keyword.arg for keyword in call.keywords if keyword.arg in FORBIDDEN_KEYWORDS
    )
    if forbidden:
        return f"帶了 {', '.join(forbidden)}="
    if any(isinstance(argument, ast.Starred) for argument in call.args):
        return "用 *args 傳參數，看不出檢索設定是什麼"
    setup = _setup_argument(call)
    if not (isinstance(setup, ast.Call) and _named(setup.func, GUARD)):
        return f"檢索設定不是 {GUARD}(...)"
    return None


def _imports_translation(node: ast.ImportFrom) -> bool:
    """`from ... import ...` 有沒有匯入翻譯的模組或它裡面的東西（絕對與相對匯入都算）。"""
    module = node.module or ""
    names = {alias.name for alias in node.names}
    if node.level == 0:
        return module == TRANSLATION_MODULE or (
            module == "radar.services" and "query_translation" in names
        )
    # 相對匯入：`from . import query_translation`、`from .query_translation import ...`、
    # `from ..services.query_translation import ...` 等，看最後一段是不是翻譯的模組。
    last = module.rsplit(".", 1)[-1] if module else ""
    return last == "query_translation" or "query_translation" in names


def problems_in(source: str) -> list[str]:
    """一份原始碼（問答 service）裡違反規則的地方。"""
    tree = ast.parse(source)
    problems: list[str] = []
    called = {
        id(node.func)
        for node in ast.walk(tree)
        if isinstance(node, ast.Call) and _named(node.func, FUNCTION)
    }
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and _named(node.func, FUNCTION):
            problem = _call_problem(node)
            if problem is not None:
                problems.append(f"{node.lineno}：{FUNCTION}(...) {problem}")
        elif _named(node, FUNCTION) and id(node) not in called:
            problems.append(f"{getattr(node, 'lineno', 0)}：{FUNCTION} 只能直接呼叫")
        elif isinstance(node, ast.ImportFrom):
            if _imports_translation(node):
                problems.append(f"{node.lineno}：不能 import 翻譯的模組")
            for alias in node.names:
                if alias.name == FUNCTION and alias.asname not in (None, FUNCTION):
                    problems.append(f"{node.lineno}：{FUNCTION} 不能 import 成別的名字")
        elif isinstance(node, ast.Import) and any(
            alias.name.startswith(TRANSLATION_MODULE) for alias in node.names
        ):
            problems.append(f"{node.lineno}：不能 import 翻譯的模組")
    return problems


def call_sites(source: str) -> int:
    return sum(
        1
        for node in ast.walk(ast.parse(source))
        if isinstance(node, ast.Call) and _named(node.func, FUNCTION)
    )


def test_every_qa_retrieval_goes_through_without_translation() -> None:
    sources = _radar_sources()

    for path in QA_FILES:
        assert problems_in(sources[path]) == [], path
    assert call_sites(sources[QA]) >= 1  # 真的有檢索的地方（不是掃不到）


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        ("retrieve(viewer, database, setup.retrieval, query=text)\n", "不是 _without_translation"),
        ("retrieve(viewer, database, setup=setup.retrieval, query=text)\n", "不是"),
        ("retrieve(viewer, database, _without_translation, query=text)\n", "不是"),
        ("retrieve(viewer, database, query=text)\n", "不是"),
        ("retrieve(viewer, database, *args)\n", "*args"),
        ("retrieve(viewer, database, **kwargs)\n", "**kwargs"),
        (
            "retrieve(viewer, database, _without_translation(s), translation=t)\n",
            "translation=",
        ),
        (
            "retrieve(viewer, database, _without_translation(s), english_vector=v)\n",
            "english_vector=",
        ),
        ("search = retrieve\n", "只能直接呼叫"),
        ("functools.partial(retrieve, viewer)\n", "只能直接呼叫"),
        ("from radar.services.retrieval import retrieve as find\n", "import 成別的名字"),
        ("from radar.services.query_translation import translate_alongside\n", "翻譯的模組"),
        ("from radar.services import query_translation\n", "翻譯的模組"),
        ("import radar.services.query_translation\n", "翻譯的模組"),
        # 相對匯入（審查 A13）。
        ("from . import query_translation\n", "翻譯的模組"),
        ("from .query_translation import translate_alongside\n", "翻譯的模組"),
        ("from ..services.query_translation import translate_alongside\n", "翻譯的模組"),
        ("from ..services import query_translation\n", "翻譯的模組"),
    ],
)
def test_the_scanner_catches_wrong_wiring(source: str, expected: str) -> None:
    problems = problems_in(source)

    assert problems
    assert any(expected in problem for problem in problems), problems


def test_the_scanner_accepts_the_right_forms() -> None:
    assert problems_in("retrieve(v, d, _without_translation(s.retrieval), query=q)\n") == []
    assert problems_in("retrieve(v, d, setup=_without_translation(s.retrieval), k=1)\n") == []
    assert problems_in("x = module.retrieve(v, d, _without_translation(s), k=1)\n") == []
    assert problems_in("from . import retrieval\nfrom .budget import BudgetGuard\n") == []


def test_without_translation_turns_the_switch_off_and_drops_the_provider() -> None:
    environ = {"RADAR_CONFIG_DIR": str(ROOT / "config")}
    embedding = load_embedding_config(environ)
    on = load_retrieval_config(environ).model_copy(update={"query_translate": True})
    translation = QueryTranslationSetup(
        provider=object(),  # type: ignore[arg-type]  # 只看有沒有被拿掉
        gateway=object(),  # type: ignore[arg-type]
        budget=object(),  # type: ignore[arg-type]
        clock=lambda: datetime(2026, 12, 8, tzinfo=UTC),
    )
    setup = RetrievalSetup(
        embedding=embedding,
        retrieval=on,
        cloud_policy=CloudPolicy(),
        provider=FakeEmbeddingProvider(
            dimensions=embedding.dimensions, model_id=embedding.model_id
        ),
        clock=lambda: datetime(2026, 12, 8, tzinfo=UTC),
        translation=translation,
    )

    plain = _without_translation(setup)

    assert plain.retrieval.query_translate is False
    assert plain.translation is None
    # 其他設定不變；原本的設定沒被改到（找論文照樣翻譯）。
    assert plain.retrieval.model_dump() == on.model_dump() | {"query_translate": False}
    assert (plain.embedding, plain.provider, plain.cloud_policy) == (
        setup.embedding,
        setup.provider,
        setup.cloud_policy,
    )
    assert setup.retrieval.query_translate is True
    assert setup.translation is translation
