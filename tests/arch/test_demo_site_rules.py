"""公開站儲存空間的架構規則：公開站任何人都讀得到，寫得到它的程式愈少愈好。

1. 物件儲存給公開站用的四個方法（`*_site_object*`）只有 `radar/services/demo_publish.py` 呼叫：先傳
   資料檔、最後才換 manifest、不覆寫別的內容這些規則都在那裡。
2. 組出公開站儲存空間的 `build_demo_site_store` 只有匯出的兩個入口用（指令與 worker 的工作），api
   不能用：公開站沒設好時 api 不受影響。
3. 傳一版、換公開站的 manifest、清公開站舊的版次這三個函式，只有匯出與指回用：它們要拿著兩把發佈鎖
   才能呼叫，鎖是那兩個服務拿的。
4. 示範站的服務與入口不用一般的寫入方法（`put`、`put_stream`）：那兩個什麼鍵都收，會繞過第 1 點。
5. 四個方法的名稱不出現在別處的字串裡：`getattr(store, "write_site_object")` 會躲過第 1 點。

每條都另外拿故意寫錯的原始碼證明抓得到。
"""

import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
RADAR = ROOT / "radar"
PUBLISHER = "radar/services/demo_publish.py"
SITE_METHODS = frozenset(
    {"list_site_objects", "read_site_object", "write_site_object", "remove_site_object"}
)
PORT_AND_ADAPTERS = {
    "radar/ports.py",
    "radar/adapters/fake/object_store.py",
    "radar/adapters/object_store/__init__.py",
}
LOCKED_FUNCTIONS = frozenset({"sync_demo_site", "switch_site_manifest", "clean_up_site"})
LOCK_HOLDERS = {"radar/services/demo_export.py", "radar/services/demo_point_to.py"}
GENERAL_WRITES = frozenset({"put", "put_stream"})
BUILDER = "build_demo_site_store"
BUILDER_USERS = {"radar/entrypoints/cli/demo_export.py", "radar/entrypoints/worker/tasks.py"}


def _sources() -> dict[str, str]:
    return {
        path.relative_to(ROOT).as_posix(): path.read_text(encoding="utf-8")
        for path in sorted(RADAR.rglob("*.py"))
    }


def site_method_uses(source: str) -> list[str]:
    """`X.<方法>`（呼叫或拿去傳）的方法名稱；定義方法本身不算。"""
    return sorted(
        node.attr
        for node in ast.walk(ast.parse(source))
        if isinstance(node, ast.Attribute) and node.attr in SITE_METHODS
    )


def names_used(source: str) -> set[str]:
    """匯入的名稱（用原本的名字，不是 `as` 之後的）、`X.名稱`、單獨用到的名稱；定義不算。"""
    names: set[str] = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.ImportFrom):
            names.update(item.name for item in node.names)
        elif isinstance(node, ast.Attribute):
            names.add(node.attr)
        elif isinstance(node, ast.Name):
            names.add(node.id)
    return names


def general_writes(source: str) -> list[str]:
    """`X.put`、`X.put_stream`（呼叫或拿去傳）。"""
    return sorted(
        node.attr
        for node in ast.walk(ast.parse(source))
        if isinstance(node, ast.Attribute) and node.attr in GENERAL_WRITES
    )


def site_method_strings(source: str) -> list[str]:
    """字串裡提到的四個方法名稱；說明文字（docstring）不算。"""
    tree = ast.parse(source)
    notes = {id(node.value) for node in ast.walk(tree) if isinstance(node, ast.Expr)}
    return sorted(
        method
        for node in ast.walk(tree)
        if isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in notes
        for method in SITE_METHODS
        if method in node.value
    )


def test_only_the_publisher_touches_the_public_site() -> None:
    users = {
        name: uses for name, source in _sources().items() if (uses := site_method_uses(source))
    }

    assert set(users) == {PUBLISHER}
    assert set(users[PUBLISHER]) == SITE_METHODS


def test_only_the_two_export_entrypoints_build_the_public_store() -> None:
    users = {name for name, source in _sources().items() if BUILDER in names_used(source)}

    assert users == BUILDER_USERS


def test_only_the_lock_holders_publish_switch_or_clean() -> None:
    users = {
        name
        for name, source in _sources().items()
        if name != PUBLISHER and names_used(source) & LOCKED_FUNCTIONS
    }

    assert users == LOCK_HOLDERS


def test_the_demo_site_modules_never_use_the_general_writes() -> None:
    modules = {
        name: source
        for name, source in _sources().items()
        if name.startswith("radar/services/demo_") or name in BUILDER_USERS
    }

    assert {PUBLISHER} | LOCK_HOLDERS | BUILDER_USERS < set(modules)
    assert {
        name: found for name, source in modules.items() if (found := general_writes(source))
    } == {}


def test_the_method_names_are_not_written_as_strings_elsewhere() -> None:
    users = {name for name, source in _sources().items() if site_method_strings(source)}

    assert users <= {PUBLISHER, *PORT_AND_ADAPTERS}


def test_scanners_catch_each_form() -> None:
    called = "def f(store):\n    store.write_site_object('data/manifest.json', b'')\n"
    passed = "def f(store):\n    return map(store.remove_site_object, [])\n"
    defined = "class Store:\n    def write_site_object(self, key, data): ...\n"
    assert site_method_uses(called) == ["write_site_object"]
    assert site_method_uses(passed) == ["remove_site_object"]
    assert site_method_uses(defined) == []

    imported = "from radar.services.demo_publish import clean_up_site as x\n"
    attribute = "from radar.services import demo_publish\ndemo_publish.clean_up_site(site)\n"
    assert names_used(imported) & LOCKED_FUNCTIONS == {"clean_up_site"}
    assert names_used(attribute) & LOCKED_FUNCTIONS == {"clean_up_site"}
    assert not names_used("def clean_up_site(site): ...\n") & LOCKED_FUNCTIONS

    assert general_writes("def f(store):\n    store.put('data/x', b'')\n") == ["put"]
    assert general_writes("def f(store):\n    return store.put_stream\n") == ["put_stream"]
    assert general_writes("def f(queue):\n    queue.put_nowait(1)\n") == []

    by_name = "def f(store):\n    getattr(store, 'write_site_object')('data/manifest.json', b'')\n"
    assert site_method_strings(by_name) == ["write_site_object"]
    assert site_method_strings('def f():\n    """見 `write_site_object`。"""\n') == []
