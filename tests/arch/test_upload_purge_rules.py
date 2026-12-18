"""定時清理（Story 6.6 審查後）加的兩條架構規則，接 `test_upload_tmp_rules.py` 第 1、2 條：

1. 物件儲存的 `discard_tmp_leftover`（刪暫存區底下檔名不合格式的物件）和 `discard_tmp` 一樣，只有
   `radar/services/uploads.py` 的 `discard_upload_tmp` 用：呼叫、拿來當值、`getattr(...)` 都算。
   暫存區的刪除仍然只有那一個出口。
2. `radar/` 裡每一個 `discard_tmp_leftover` 的實作（`ports.py` 的 Protocol 以外）在動手之前先用
   `is_upload_tmp_area_key` 擋：第一個語句是 `if not is_upload_tmp_area_key(<key 參數>):`，裡面以
   `raise` 結束（`pdf/` 底下保存的 PDF 刪不到）。

掃描函式另外用故意寫錯的原始碼證明抓得到。
"""

import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
RADAR = ROOT / "radar"
UPLOAD_SERVICES = "radar/services/uploads.py"
PROTOCOL_FILE = "radar/ports.py"
METHOD = "discard_tmp_leftover"
GUARD = "is_upload_tmp_area_key"
# 至少要有這兩個實作（掃描找得到它們，證明掃描本身沒壞）。
IMPLEMENTATIONS = (
    "radar/adapters/object_store/__init__.py",
    "radar/adapters/fake/object_store.py",
)


def _sources() -> dict[str, str]:
    return {
        path.relative_to(ROOT).as_posix(): path.read_text(encoding="utf-8")
        for path in sorted(RADAR.rglob("*.py"))
    }


def _enclosing(tree: ast.AST, node: ast.AST) -> str:
    functions = [
        item for item in ast.walk(tree) if isinstance(item, ast.FunctionDef | ast.AsyncFunctionDef)
    ]
    line = getattr(node, "lineno", 0)
    owners = [
        function.name
        for function in functions
        if function.lineno <= line <= (function.end_lineno or 0)
    ]
    return owners[-1] if owners else "<module>"


def leftover_callers(source: str) -> list[str]:
    """用到 `X.discard_tmp_leftover`（呼叫或拿來當值）或 `getattr(X, "discard_tmp_leftover")` 的函式
    名稱（模組層級的寫 `<module>`）。定義不算。"""
    tree = ast.parse(source)
    found: list[str] = []
    for node in ast.walk(tree):
        uses = isinstance(node, ast.Attribute) and node.attr == METHOD
        uses = uses or (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id == "getattr"
            and any(isinstance(arg, ast.Constant) and arg.value == METHOD for arg in node.args)
        )
        if uses:
            found.append(_enclosing(tree, node))
    return found


def _guarded(definition: ast.FunctionDef) -> bool:
    body = definition.body
    if body and isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Constant):
        body = body[1:]
    if not body or not isinstance(body[0], ast.If):
        return False
    guard = body[0]
    test = guard.test
    names = [arg.arg for arg in definition.args.posonlyargs + definition.args.args]
    if names and names[0] == "self":
        names = names[1:]
    key = names[0] if names else None
    return (
        key is not None
        and isinstance(test, ast.UnaryOp)
        and isinstance(test.op, ast.Not)
        and isinstance(test.operand, ast.Call)
        and isinstance(test.operand.func, ast.Name)
        and test.operand.func.id == GUARD
        and len(test.operand.args) == 1
        and not test.operand.keywords
        and isinstance(test.operand.args[0], ast.Name)
        and test.operand.args[0].id == key
        and bool(guard.body)
        and isinstance(guard.body[-1], ast.Raise)
        and not guard.orelse
    )


def guarded_first(source: str) -> bool:
    """每一個 `discard_tmp_leftover` 的定義，第一個不是 docstring 的語句都是
    `if not is_upload_tmp_area_key(<key 參數>):`、裡面最後一句是 `raise`、沒有 `else`。沒有定義回
    False。"""
    definitions = [
        node
        for node in ast.walk(ast.parse(source))
        if isinstance(node, ast.FunctionDef) and node.name == METHOD
    ]
    return bool(definitions) and all(_guarded(definition) for definition in definitions)


def test_only_discard_upload_tmp_calls_discard_tmp_leftover() -> None:
    callers = {
        name: found for name, source in _sources().items() if (found := leftover_callers(source))
    }
    assert callers == {UPLOAD_SERVICES: ["discard_upload_tmp"]}


def test_discard_tmp_leftover_checks_the_key_first() -> None:
    implementations = {
        name: source
        for name, source in _sources().items()
        if name != PROTOCOL_FILE and f"def {METHOD}" in source
    }
    assert set(IMPLEMENTATIONS) <= set(implementations)
    for name, source in implementations.items():
        assert guarded_first(source), name


GOOD = (
    "def discard_tmp_leftover(self, key):\n"
    '    """doc"""\n'
    "    if not is_upload_tmp_area_key(key):\n"
    "        raise ValueError\n"
    "    self.c.delete_object(Key=key)\n"
)


def test_scanners_catch_each_form() -> None:
    assert leftover_callers("def a(s):\n    s.discard_tmp_leftover('k')\n") == ["a"]
    assert leftover_callers("store.discard_tmp_leftover('k')\n") == ["<module>"]
    assert leftover_callers("def a(s):\n    f = s.discard_tmp_leftover\n") == ["a"]
    assert leftover_callers("def a(s):\n    getattr(s, 'discard_tmp_leftover')('k')\n") == ["a"]
    assert leftover_callers("def a(s):\n    s.discard_tmp('k')\n") == []
    assert leftover_callers("def discard_tmp_leftover(self, key):\n    pass\n") == []
    assert guarded_first(GOOD)
    assert not guarded_first("def other(self, key):\n    pass\n")
    assert not guarded_first(
        "def discard_tmp_leftover(self, key):\n    self.c.delete_object(Key=key)\n"
    )
    # 用的是只認標準檔名的守門（不是這一個）、判斷裡沒有 raise、判斷的不是 key 參數：都不算。
    assert not guarded_first(
        "def discard_tmp_leftover(self, key):\n    if not is_upload_tmp_key(key):\n"
        "        raise ValueError\n"
    )
    assert not guarded_first(
        "def discard_tmp_leftover(self, key):\n    if not is_upload_tmp_area_key(key):\n"
        "        log()\n"
    )
    assert not guarded_first(
        "def discard_tmp_leftover(self, key):\n    if not is_upload_tmp_area_key(other):\n"
        "        raise X\n"
    )
    assert not guarded_first(
        GOOD + "class B:\n    def discard_tmp_leftover(self, key):\n        pass\n"
    )
