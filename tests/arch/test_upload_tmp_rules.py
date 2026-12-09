"""刪暫存檔與刪保存的 PDF 分得開（Story 6.2、ADR-0078；接 `test_upload_rules.py` 第 2 條）：

1. 物件儲存的 `discard_tmp(...)` 只有 `radar/services/uploads.py` 的 `discard_upload_tmp` 呼叫
   （adapter 與替身的定義不算呼叫）。
2. `discard_tmp` 的實作（S3 adapter 與替身）在動手之前先用 `is_upload_tmp_key` 擋：函式裡第一個
   語句就是這個判斷（`pdf/` 底下保存的 PDF 刪不到）。
3. 子行程（`subprocess`）在 `radar/` 只有備份工具、匯出 OpenAPI 與讀 PDF 的 adapter 用；pypdf 只在
   讀 PDF 的子行程本體 import（api 與 worker 行程不載入它）。

掃描函式另外用故意寫錯的原始碼證明抓得到。
"""

import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
RADAR = ROOT / "radar"
UPLOAD_SERVICES = "radar/services/uploads.py"
DISCARD_IMPLEMENTATIONS = (
    "radar/adapters/object_store/__init__.py",
    "radar/adapters/fake/object_store.py",
)
PYPDF_ONLY_IN = "radar/adapters/pdf/child.py"


def _sources() -> dict[str, str]:
    return {
        path.relative_to(ROOT).as_posix(): path.read_text(encoding="utf-8")
        for path in sorted(RADAR.rglob("*.py"))
    }


def discard_callers(source: str) -> list[str]:
    """呼叫 `X.discard_tmp(...)` 的函式名稱（模組層級的寫 `<module>`）。"""
    tree = ast.parse(source)
    found: list[str] = []
    functions = [
        node for node in ast.walk(tree) if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef)
    ]
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "discard_tmp"
        ):
            owners = [
                function.name
                for function in functions
                if function.lineno <= node.lineno <= (function.end_lineno or 0)
            ]
            found.append(owners[-1] if owners else "<module>")
    return found


def test_only_discard_upload_tmp_calls_discard_tmp() -> None:
    callers = {
        name: found for name, source in _sources().items() if (found := discard_callers(source))
    }
    assert callers == {UPLOAD_SERVICES: ["discard_upload_tmp"]}


def guarded_first(source: str) -> bool:
    """`discard_tmp` 的定義裡，第一個不是 docstring 的語句是 `if not is_upload_tmp_key(...)`。"""
    tree = ast.parse(source)
    definitions = [
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.FunctionDef) and node.name == "discard_tmp"
    ]
    if len(definitions) != 1:
        return False
    body = definitions[0].body
    if body and isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Constant):
        body = body[1:]
    if not body or not isinstance(body[0], ast.If):
        return False
    test = body[0].test
    return (
        isinstance(test, ast.UnaryOp)
        and isinstance(test.op, ast.Not)
        and isinstance(test.operand, ast.Call)
        and isinstance(test.operand.func, ast.Name)
        and test.operand.func.id == "is_upload_tmp_key"
    )


def test_discard_tmp_checks_the_key_first() -> None:
    sources = _sources()
    for name in DISCARD_IMPLEMENTATIONS:
        assert guarded_first(sources[name]), name


def pypdf_imports(source: str) -> bool:
    tree = ast.parse(source)
    for node in ast.walk(tree):
        if isinstance(node, ast.Import) and any(
            alias.name.split(".")[0] == "pypdf" for alias in node.names
        ):
            return True
        if isinstance(node, ast.ImportFrom) and (node.module or "").split(".")[0] == "pypdf":
            return True
    return False


def test_pypdf_is_imported_only_by_the_child_process() -> None:
    assert {name for name, source in _sources().items() if pypdf_imports(source)} == {PYPDF_ONLY_IN}


def test_scanners_catch_each_form() -> None:
    assert discard_callers("def a(s):\n    s.discard_tmp('k')\n") == ["a"]
    assert discard_callers("store.discard_tmp('k')\n") == ["<module>"]
    assert discard_callers("def a(s):\n    s.delete('k')\n") == []
    assert guarded_first(
        "def discard_tmp(self, key):\n"
        "    '''doc'''\n"
        "    if not is_upload_tmp_key(key):\n"
        "        raise ValueError\n"
        "    self.c.delete_object(Key=key)\n"
    )
    assert not guarded_first("def discard_tmp(self, key):\n    self.c.delete_object(Key=key)\n")
    assert not guarded_first(
        "def discard_tmp(self, key):\n    self.c.delete_object(Key=key)\n"
        "    if not is_upload_tmp_key(key):\n        raise ValueError\n"
    )
    assert pypdf_imports("import pypdf\n")
    assert pypdf_imports("from pypdf import PdfReader\n")
    assert pypdf_imports("from pypdf.filters import x\n")
    assert not pypdf_imports("import pypdfx\n")
