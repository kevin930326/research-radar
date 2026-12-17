"""對論文的架構規則（Story 6.4、ADR-0013「2026-12-17 補」、AD-4）：

1. 「變成 `matched` 那一刻」的三個寫入（`repo/library.create_upload_library_item`：不看可見條件的
   加入文獻庫；`repo/uploads.create_pdf_file`；`repo/papers.update_paper_shared_by_upload`：勾了分享
   設成全實驗室看得到）在定義它們的 repo 模組以外，只有 `radar/services/uploads.py` 的
   `settle_upload_match` 用（呼叫或拿來當值都算）。一般的加入文獻庫照舊只走看可見條件的
   `create_library_item`。
2. 記對到的論文與手動處理原因的 `repo/uploads.update_upload_item_outcome` 只有
   `radar/services/uploads.py` 用。

每條都另外拿故意寫錯的原始碼證明抓得到。
"""

import ast
from collections.abc import Mapping
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
RADAR = ROOT / "radar"
SERVICES = "radar/services/uploads.py"
SETTLE = "settle_upload_match"
SETTLE_ONLY = {
    "create_upload_library_item": "radar/repo/library.py",
    "create_pdf_file": "radar/repo/uploads.py",
    "update_paper_shared_by_upload": "radar/repo/papers.py",
}
SERVICES_ONLY = {"update_upload_item_outcome": "radar/repo/uploads.py"}


def _sources() -> dict[str, str]:
    return {
        path.relative_to(ROOT).as_posix(): path.read_text(encoding="utf-8")
        for path in sorted(RADAR.rglob("*.py"))
    }


def _uses(source: str, names: set[str]) -> list[tuple[str, str]]:
    """（名稱, 所在的最外層函式；模組層級是空字串）：用到 `names` 的地方（Name 或 Attribute；
    import 不算）。"""
    tree = ast.parse(source)
    found: list[tuple[str, str]] = []

    def visit(node: ast.AST, owner: str) -> None:
        for child in ast.iter_child_nodes(node):
            inner = owner
            if isinstance(child, ast.FunctionDef | ast.AsyncFunctionDef) and not owner:
                inner = child.name
            if isinstance(child, ast.Name) and child.id in names:
                found.append((child.id, owner))
            elif isinstance(child, ast.Attribute) and child.attr in names:
                found.append((child.attr, owner))
            visit(child, inner)

    visit(tree, "")
    return found


def offenders(sources: Mapping[str, str]) -> list[str]:
    problems: list[str] = []
    for relative, source in sorted(sources.items()):
        for name, owner in _uses(source, set(SETTLE_ONLY) | set(SERVICES_ONLY)):
            home = SETTLE_ONLY.get(name) or SERVICES_ONLY[name]
            if relative == home:
                continue
            if relative != SERVICES:
                problems.append(f"{relative}：{owner or '模組層級'} 用了 {name}")
            elif name in SETTLE_ONLY and owner != SETTLE:
                problems.append(f"{relative}：{owner or '模組層級'} 用了 {name}（只准 {SETTLE}）")
    return problems


def test_the_matched_moment_writes_have_one_caller() -> None:
    assert offenders(_sources()) == []
    # 規則真的看到了那幾個用法（不是名稱寫錯而掃不到）。
    uses = _uses(_sources()[SERVICES], set(SETTLE_ONLY) | set(SERVICES_ONLY))
    assert {name for name, _owner in uses} == set(SETTLE_ONLY) | set(SERVICES_ONLY)


def test_the_check_catches_other_callers() -> None:
    elsewhere = {
        "radar/services/library.py": (
            "from radar.repo.library import create_upload_library_item\n"
            "def add(c):\n    return create_upload_library_item(c)\n"
        ),
        SERVICES: (
            "def match(c):\n    shared = papers.update_paper_shared_by_upload\n    shared(c)\n"
            "def settle_upload_match(c):\n    create_pdf_file(c)\n"
        ),
        "radar/entrypoints/cli/x.py": "f = update_upload_item_outcome\n",
    }

    assert offenders(elsewhere) == [
        "radar/entrypoints/cli/x.py：模組層級 用了 update_upload_item_outcome",
        "radar/services/library.py：add 用了 create_upload_library_item",
        "radar/services/uploads.py：match 用了 update_paper_shared_by_upload"
        "（只准 settle_upload_match）",
    ]
