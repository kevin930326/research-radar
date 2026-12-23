"""公開站儲存空間的架構規則：公開站任何人都讀得到，寫得到它的程式愈少愈好。

1. 物件儲存給公開站用的四個方法（`*_site_object*`）只有 `radar/services/demo_publish.py` 呼叫：先傳
   資料檔、最後才換 manifest、不覆寫別的內容這些規則都在那裡。
2. 組出公開站儲存空間的 `build_demo_site_store` 只有匯出的兩個入口用（指令與 worker 的工作），api
   不能用：公開站沒設好時 api 不受影響。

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


def builder_uses(source: str) -> bool:
    """有沒有匯入或用到 `build_demo_site_store`（定義它的地方不算）。"""
    return any(
        (isinstance(node, ast.ImportFrom) and any(item.name == BUILDER for item in node.names))
        or (isinstance(node, ast.Attribute) and node.attr == BUILDER)
        or (isinstance(node, ast.Name) and node.id == BUILDER)
        for node in ast.walk(ast.parse(source))
    )


def test_only_the_publisher_touches_the_public_site() -> None:
    users = {
        name: uses for name, source in _sources().items() if (uses := site_method_uses(source))
    }

    assert set(users) == {PUBLISHER}
    assert set(users[PUBLISHER]) == SITE_METHODS


def test_only_the_two_export_entrypoints_build_the_public_store() -> None:
    assert {name for name, source in _sources().items() if builder_uses(source)} == BUILDER_USERS


def test_scanners_catch_each_form() -> None:
    called = "def f(store):\n    store.write_site_object('data/manifest.json', b'')\n"
    passed = "def f(store):\n    return map(store.remove_site_object, [])\n"
    defined = "class Store:\n    def write_site_object(self, key, data): ...\n"
    assert site_method_uses(called) == ["write_site_object"]
    assert site_method_uses(passed) == ["remove_site_object"]
    assert site_method_uses(defined) == []

    assert builder_uses("from radar.entrypoints.bootstrap import build_demo_site_store as x\n")
    assert builder_uses(
        "from radar.entrypoints import bootstrap\nbootstrap.build_demo_site_store\n"
    )
    assert not builder_uses("def build_demo_site_store(settings): ...\n")
