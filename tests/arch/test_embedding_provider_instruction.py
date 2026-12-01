"""正式程式的 EmbeddingProvider 一律明確宣告查詢的指示文字（epic-4c PR A、Codex 審查 H1、
ADR-0066）。

`radar eval search` 一次比多組 `query_instruction`：查詢向量送出前，
`services/embeddings.embed_search_query` 核對 provider 建立時的指示文字（`query_instruction`
屬性）和這次的設定一樣，不一樣就不送。
讀屬性的 `provider_query_instruction` 把「沒有這個屬性」當成 None，因為既有測試的替身沒有宣告
（它們不送任何指示文字，這一輪不改既有測試）。缺口是：一個真的會送指示文字、卻沒宣告屬性的
provider，配上「不帶指示」的設定會通過核對。

這裡把缺口在正式程式這一側關掉：`radar/` 裡（不含 `ports.py` 的 Protocol）每一個定義了
`embed_query`（`def`、`async def` 或 `embed_query = …`）的類別，都要在同一個類別裡**給值地**宣告
`query_instruction`（屬性、方法或有值的類別屬性；只寫型別不給值的不算）。會把指示文字送出去的只有
正式程式的 adapter；這條規則讓正式程式的 provider 至少都有明確宣告，宣告的值對不對由下面的
行為測試守。

這條檢查的是**寫法**，不看執行時的值：繼承來的 `embed_query`、包一層轉送給別的 provider 的寫法它
判斷不了。「報出來的值＝真的送出去的值」由行為測試守：
`tests/unit/test_workers_ai_reports_instruction.py`（正式的建立入口與 Workers AI adapter）。

檢查函式另外拿故意寫錯的假原始碼證明抓得到。
"""

import ast
from collections.abc import Iterator
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
RADAR = ROOT / "radar"
PROTOCOL_FILE = "radar/ports.py"


def _defined_names(node: ast.ClassDef) -> set[str]:
    """類別本身（不看繼承）定義的名稱：方法、有值的類別屬性。只寫型別不給值的不算。"""
    names: set[str] = set()
    for item in node.body:
        if isinstance(item, ast.FunctionDef | ast.AsyncFunctionDef):
            names.add(item.name)
        elif isinstance(item, ast.Assign):
            names |= {target.id for target in item.targets if isinstance(target, ast.Name)}
        elif (
            isinstance(item, ast.AnnAssign)
            and item.value is not None
            and isinstance(item.target, ast.Name)
        ):
            names.add(item.target.id)
    return names


def _offences(relative: str, source: str) -> Iterator[str]:
    for node in ast.walk(ast.parse(source)):
        if not isinstance(node, ast.ClassDef):
            continue
        names = _defined_names(node)
        if "embed_query" in names and "query_instruction" not in names:
            yield f"{relative}:{node.lineno} {node.name} 有 embed_query 卻沒宣告 query_instruction"


def _providers() -> Iterator[str]:
    """`radar/` 裡全部的 .py（不用字串先篩，`embed_query = …` 的寫法也要掃到）。"""
    for path in sorted(RADAR.rglob("*.py")):
        relative = path.relative_to(ROOT).as_posix()
        if relative != PROTOCOL_FILE:
            yield relative


def test_every_production_embedding_provider_declares_its_query_instruction() -> None:
    sources = {relative: (ROOT / relative).read_text(encoding="utf-8") for relative in _providers()}
    # 至少要看到真的 adapter、替身與 api 的「沒設定金鑰」那三個定義了 embed_query，確認掃描有掃到。
    with_embed_query = {
        relative
        for relative, source in sources.items()
        for node in ast.walk(ast.parse(source))
        if isinstance(node, ast.ClassDef) and "embed_query" in _defined_names(node)
    }
    assert {
        "radar/adapters/workers_ai/__init__.py",
        "radar/adapters/fake/embedding.py",
        "radar/entrypoints/api/paper_list.py",
    } <= with_embed_query
    offences = [
        offence for relative, source in sources.items() for offence in _offences(relative, source)
    ]
    assert offences == []


def test_the_check_catches_a_provider_without_the_declaration() -> None:
    source = (
        "class Sends:\n"
        "    @property\n"
        "    def model_id(self) -> str:\n"
        "        return 'm'\n"
        "    def embed_query(self, text):\n"
        "        return [0.0]\n"
    )
    assert list(_offences("radar/adapters/x.py", source)) == [
        "radar/adapters/x.py:1 Sends 有 embed_query 卻沒宣告 query_instruction"
    ]


def test_the_check_accepts_a_property_or_a_class_attribute() -> None:
    as_property = (
        "class A:\n"
        "    @property\n"
        "    def query_instruction(self):\n"
        "        return None\n"
        "    def embed_query(self, text):\n"
        "        return [0.0]\n"
    )
    as_attribute = (
        "class B:\n"
        "    query_instruction: str | None = None\n"
        "    def embed_query(self, text):\n"
        "        return [0.0]\n"
    )
    assert list(_offences("radar/x.py", as_property)) == []
    assert list(_offences("radar/x.py", as_attribute)) == []


def test_the_check_refuses_an_annotation_without_a_value_and_sees_assigned_methods() -> None:
    annotation_only = (
        "class C:\n"
        "    query_instruction: str | None\n"
        "    def embed_query(self, text):\n"
        "        return [0.0]\n"
    )
    assigned = "def _send(self, text):\n    return [0.0]\nclass D:\n    embed_query = _send\n"
    nested_async = (
        "class Outer:\n"
        "    class Inner:\n"
        "        async def embed_query(self, text):\n"
        "            return [0.0]\n"
    )
    assert list(_offences("radar/x.py", annotation_only)) == [
        "radar/x.py:1 C 有 embed_query 卻沒宣告 query_instruction"
    ]
    assert list(_offences("radar/x.py", assigned)) == [
        "radar/x.py:3 D 有 embed_query 卻沒宣告 query_instruction"
    ]
    assert list(_offences("radar/x.py", nested_async)) == [
        "radar/x.py:2 Inner 有 embed_query 卻沒宣告 query_instruction"
    ]
