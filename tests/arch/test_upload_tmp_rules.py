"""刪暫存檔與刪保存的 PDF 分得開、讀 PDF 的子行程關在自己的套件裡（Story 6.2、6.3、ADR-0078；接
`test_upload_rules.py` 第 2 條）：

1. 物件儲存的 `discard_tmp` 只有 `radar/services/uploads.py` 的 `discard_upload_tmp` 用：呼叫、
   拿來當值（`f = store.discard_tmp`、當參數傳）、`getattr(..., "discard_tmp")` 都算。
2. `radar/` 裡每一個 `discard_tmp` 的實作（`ports.py` 的 Protocol 以外，不管在哪個檔）在動手之前先
   用 `is_upload_tmp_key` 擋：第一個語句是 `if not is_upload_tmp_key(<key 參數>):`，裡面以 `raise`
   結束（`pdf/` 底下保存的 PDF 刪不到）。
3. pypdf 只在讀 PDF 的子行程本體 import；`radar/` 裡沒有任何地方 import 子行程本體（不然 pypdf 會
   被載入 api 與 worker 行程）。
4. 讀 PDF 的套件（`test_no_paywalled_download` 放寬了它的網路禁令，為了開子行程）：不 import 任何
   網路套件；`subprocess` 只在套件的 `__init__.py` 用、不用 `shell=True`；子行程本體不開子行程。

掃描函式另外用故意寫錯的原始碼證明抓得到。
"""

import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
RADAR = ROOT / "radar"
UPLOAD_SERVICES = "radar/services/uploads.py"
# 至少要有這兩個實作（掃描找得到它們，證明掃描本身沒壞）。
DISCARD_IMPLEMENTATIONS = (
    "radar/adapters/object_store/__init__.py",
    "radar/adapters/fake/object_store.py",
)
PROTOCOL_FILE = "radar/ports.py"
PYPDF_ONLY_IN = "radar/adapters/pdf/child.py"
PDF_PACKAGE = "radar/adapters/pdf/"
PDF_CHILD_MODULE = "radar.adapters.pdf.child"
SUBPROCESS_ONLY_IN = "radar/adapters/pdf/__init__.py"
NETWORK_MODULES = frozenset(
    {"httpx", "requests", "urllib", "http", "socket", "aiohttp", "ssl", "boto3", "botocore"}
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


def discard_callers(source: str) -> list[str]:
    """用到 `X.discard_tmp`（呼叫或拿來當值）或 `getattr(X, "discard_tmp")` 的函式名稱（模組層級的
    寫 `<module>`）。定義（`def discard_tmp`）不算。"""
    tree = ast.parse(source)
    found: list[str] = []
    for node in ast.walk(tree):
        uses = isinstance(node, ast.Attribute) and node.attr == "discard_tmp"
        uses = uses or (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id == "getattr"
            and any(
                isinstance(arg, ast.Constant) and arg.value == "discard_tmp" for arg in node.args
            )
        )
        if uses:
            found.append(_enclosing(tree, node))
    return found


def test_only_discard_upload_tmp_calls_discard_tmp() -> None:
    callers = {
        name: found for name, source in _sources().items() if (found := discard_callers(source))
    }
    assert callers == {UPLOAD_SERVICES: ["discard_upload_tmp"]}


def _key_parameter(function: ast.FunctionDef) -> str | None:
    names = [arg.arg for arg in function.args.posonlyargs + function.args.args]
    if names and names[0] == "self":
        names = names[1:]
    return names[0] if names else None


def _guarded(definition: ast.FunctionDef) -> bool:
    body = definition.body
    if body and isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Constant):
        body = body[1:]
    if not body or not isinstance(body[0], ast.If):
        return False
    guard = body[0]
    test = guard.test
    key = _key_parameter(definition)
    return (
        key is not None
        and isinstance(test, ast.UnaryOp)
        and isinstance(test.op, ast.Not)
        and isinstance(test.operand, ast.Call)
        and isinstance(test.operand.func, ast.Name)
        and test.operand.func.id == "is_upload_tmp_key"
        and len(test.operand.args) == 1
        and not test.operand.keywords
        and isinstance(test.operand.args[0], ast.Name)
        and test.operand.args[0].id == key
        and bool(guard.body)
        and isinstance(guard.body[-1], ast.Raise)
        and not guard.orelse
    )


def guarded_first(source: str) -> bool:
    """每一個 `discard_tmp` 的定義裡，第一個不是 docstring 的語句是
    `if not is_upload_tmp_key(<key 參數>):`，而且裡面最後一句是 `raise`、沒有 `else`。沒有定義回
    False。"""
    definitions = [
        node
        for node in ast.walk(ast.parse(source))
        if isinstance(node, ast.FunctionDef) and node.name == "discard_tmp"
    ]
    return bool(definitions) and all(_guarded(definition) for definition in definitions)


def test_discard_tmp_checks_the_key_first() -> None:
    implementations = {
        name: source
        for name, source in _sources().items()
        if name != PROTOCOL_FILE and "def discard_tmp" in source
    }
    assert set(DISCARD_IMPLEMENTATIONS) <= set(implementations)
    for name, source in implementations.items():
        assert guarded_first(source), name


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


def _module_of(name: str) -> str:
    return name.removesuffix(".py").replace("/", ".")


def imported_modules(source: str, module: str) -> set[str]:
    """`source`（模組全名 `module`，套件的寫 `<套件>.__init__`）import 的模組全名：相對 import 換成
    全名；`from a import b` 同時算 `a` 與 `a.b`。"""
    parts = module.split(".")
    package = parts[:-1]
    found: set[str] = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            found.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            base = node.module or ""
            if node.level:
                parent = package[: len(package) - node.level + 1]
                base = ".".join([*parent, base] if base else parent)
            found.add(base)
            found.update(f"{base}.{alias.name}" for alias in node.names)
    return found


def test_nothing_in_radar_imports_the_child_process() -> None:
    importers = {
        name
        for name, source in _sources().items()
        if name != PYPDF_ONLY_IN and PDF_CHILD_MODULE in imported_modules(source, _module_of(name))
    }
    assert importers == set()


def uses_shell(source: str) -> bool:
    """有沒有任何呼叫帶 `shell=`（明寫 `False` 的不算）。"""
    return any(
        isinstance(node, ast.Call)
        and any(
            keyword.arg == "shell"
            and not (isinstance(keyword.value, ast.Constant) and keyword.value.value is False)
            for keyword in node.keywords
        )
        for node in ast.walk(ast.parse(source))
    )


def test_pdf_package_stays_offline_and_spawns_only_from_init() -> None:
    package = {name: source for name, source in _sources().items() if name.startswith(PDF_PACKAGE)}
    assert SUBPROCESS_ONLY_IN in package
    for name, source in package.items():
        roots = {module.split(".")[0] for module in imported_modules(source, _module_of(name))}
        assert not roots & NETWORK_MODULES, name
        if name != SUBPROCESS_ONLY_IN:
            assert not roots & {"subprocess", "multiprocessing"}, name
            assert "os.system" not in source, name
            assert "os.popen" not in source, name
        assert not uses_shell(source), name


GOOD_DISCARD = (
    "def discard_tmp(self, key):\n"
    '    """doc"""\n'
    "    if not is_upload_tmp_key(key):\n"
    "        raise ValueError\n"
    "    self.c.delete_object(Key=key)\n"
)


def test_scanners_catch_each_form() -> None:
    assert discard_callers("def a(s):\n    s.discard_tmp('k')\n") == ["a"]
    assert discard_callers("store.discard_tmp('k')\n") == ["<module>"]
    assert discard_callers("def a(s):\n    f = s.discard_tmp\n    f('k')\n") == ["a"]
    assert discard_callers("def a(s):\n    run(s.discard_tmp)\n") == ["a"]
    assert discard_callers("def a(s):\n    getattr(s, 'discard_tmp')('k')\n") == ["a"]
    assert discard_callers("def a(s):\n    s.delete('k')\n") == []
    assert discard_callers("def discard_tmp(self, key):\n    pass\n") == []
    assert guarded_first(GOOD_DISCARD)
    assert not guarded_first("def other(self, key):\n    pass\n")
    assert not guarded_first("def discard_tmp(self, key):\n    self.c.delete_object(Key=key)\n")
    assert not guarded_first(
        "def discard_tmp(self, key):\n    self.c.delete_object(Key=key)\n"
        "    if not is_upload_tmp_key(key):\n        raise ValueError\n"
    )
    # 判斷裡沒有 raise（只記日誌）：擋不住。
    assert not guarded_first(
        "def discard_tmp(self, key):\n    if not is_upload_tmp_key(key):\n        log()\n"
        "    self.c.delete_object(Key=key)\n"
    )
    # 判斷的不是 key 參數。
    assert not guarded_first(
        "def discard_tmp(self, key):\n    if not is_upload_tmp_key(other):\n        raise X\n"
    )
    # 同一個檔裡第二個實作沒擋。
    assert not guarded_first(
        GOOD_DISCARD
        + "class B:\n    def discard_tmp(self, key):\n        self.c.delete_object(Key=key)\n"
    )
    assert pypdf_imports("import pypdf\n")
    assert pypdf_imports("from pypdf import PdfReader\n")
    assert pypdf_imports("from pypdf.filters import x\n")
    assert not pypdf_imports("import pypdfx\n")
    init = "radar.adapters.pdf.__init__"
    assert PDF_CHILD_MODULE in imported_modules("from . import child\n", init)
    assert PDF_CHILD_MODULE in imported_modules("from .child import main\n", init)
    assert PDF_CHILD_MODULE in imported_modules("from radar.adapters.pdf.child import x\n", "a.b")
    assert PDF_CHILD_MODULE in imported_modules("import radar.adapters.pdf.child\n", "a.b")
    assert PDF_CHILD_MODULE in imported_modules("from radar.adapters.pdf import child\n", "a.b")
    assert PDF_CHILD_MODULE not in imported_modules("from . import limits\n", init)
    assert "radar.adapters.pdf.limits" in imported_modules(
        "from .limits import x\n", "radar.adapters.pdf.child"
    )
    assert "radar.domain.uploads" in imported_modules(
        "from ...domain.uploads import x\n", "radar.adapters.pdf.child"
    )
    assert uses_shell("subprocess.run('x', shell=True)\n")
    assert uses_shell("subprocess.run('x', shell=flag)\n")
    assert not uses_shell("subprocess.run(['x'], shell=False)\n")
