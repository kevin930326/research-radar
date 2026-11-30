"""正式程式的 EmbeddingProvider 一律明確宣告查詢的指示文字（epic-4c PR A、Codex 審查 H1、
ADR-0066）。

`radar eval search` 一次比多組 `query_instruction`：查詢向量送出前，
`services/embeddings.embed_search_query` 核對 provider 建立時的指示文字（`query_instruction`
屬性）和這次的設定一樣，不一樣就不送。
讀屬性的 `provider_query_instruction` 把「沒有這個屬性」當成 None，因為既有測試的替身沒有宣告
（它們不送任何指示文字，這一輪不改既有測試）。缺口是：一個真的會送指示文字、卻沒宣告屬性的
provider，配上「不帶指示」的設定會通過核對。

這裡把缺口在正式程式這一側關掉：`radar/` 裡（不含 `ports.py` 的 Protocol）每一個定義了
`embed_query` 的類別，都要在同一個類別裡定義 `query_instruction`（屬性或方法）。會把指示文字送出去的
只有正式程式的 adapter，所以正式程式都宣告，就不會有「送了卻沒報」的 provider。

檢查函式另外拿故意寫錯的假原始碼證明抓得到。
"""

import ast
from collections.abc import Iterator
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
RADAR = ROOT / "radar"
PROTOCOL_FILE = "radar/ports.py"


def _offences(relative: str, source: str) -> Iterator[str]:
    for node in ast.walk(ast.parse(source)):
        if not isinstance(node, ast.ClassDef):
            continue
        names = {
            item.name
            for item in node.body
            if isinstance(item, ast.FunctionDef | ast.AsyncFunctionDef)
        } | {
            target.id
            for item in node.body
            if isinstance(item, ast.Assign | ast.AnnAssign)
            for target in (item.targets if isinstance(item, ast.Assign) else [item.target])
            if isinstance(target, ast.Name)
        }
        if "embed_query" in names and "query_instruction" not in names:
            yield f"{relative}:{node.lineno} {node.name} 有 embed_query 卻沒宣告 query_instruction"


def _providers() -> Iterator[str]:
    for path in sorted(RADAR.rglob("*.py")):
        relative = path.relative_to(ROOT).as_posix()
        if relative == PROTOCOL_FILE:
            continue
        source = path.read_text(encoding="utf-8")
        if "def embed_query" in source:
            yield relative


def test_every_production_embedding_provider_declares_its_query_instruction() -> None:
    providers = list(_providers())
    # 至少要看到真的 adapter、替身與 api 的「沒設定金鑰」那三個，確認掃描真的有掃到。
    assert {
        "radar/adapters/workers_ai/__init__.py",
        "radar/adapters/fake/embedding.py",
        "radar/entrypoints/api/paper_list.py",
    } <= set(providers)
    offences = [
        offence
        for relative in providers
        for offence in _offences(relative, (ROOT / relative).read_text(encoding="utf-8"))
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
