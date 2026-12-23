"""用到本機 API 用戶端或 `radar mcp` 的測試，都要明確連到自己開的埠（Story 15.1、TASK 做法 31）。

整合測試的連線限制允許連回送位址的任何埠，測試開的子行程更是完全不受限；開發者自己正在用的系統
就聽在預設埠上，忘了給基底網址的測試會直接打到它。AST 掃這些測試檔：
1. 出現預設埠：字串裡的 `:8000`、單獨的 `"8000"`、整數 8000（含組在 f-string 裡的）。
2. 建用戶端（`LocalApiClient`、`build_local_api_client`）沒有給基底網址。
3. 啟動 `radar mcp`（參數清單裡有 `"mcp"`）沒有同時給 `--base-url`；只看說明的 `--help` 不算。

掃哪些檔：`MUST_EXIST` 明列的（缺檔就紅），加上 `tests/` 底下檔名或內容用到它們的，之後新增的檔案
自動算進去。掃描函式另外用 tmp 裡的假檔證明抓得到。
"""

import ast
import re
from pathlib import Path

import pytest

TESTS = Path(__file__).resolve().parents[1]
MUST_EXIST = (
    "local_api_support.py",
    "unit/test_local_api_client.py",
    "unit/test_local_api_domain.py",
    "unit/test_local_api_qa.py",
    "integration/local_app_support.py",
    "integration/test_local_api_http.py",
)
DEFAULT_PORT = 8000
CLIENT_MAKERS = frozenset({"LocalApiClient", "build_local_api_client"})
FILE_NAME = re.compile(r"local_api|local_app|(^|_)mcp(_|\.)")
USES_IT = re.compile(
    r"\b(LocalApiClient|build_local_api_client|local_api_support|local_app_support)\b"
    r"|\bradar\.\w+(\.\w+)*\.\w*mcp\w*"  # import radar 裡和 mcp 有關的模組
    r"|[\[(,]\s*[\"']mcp[\"']\s*[,\])]"  # 參數清單裡的 "mcp"
)


def covered_files(root: Path) -> list[Path]:
    return sorted(
        path
        for path in root.rglob("*.py")
        if path.name != Path(__file__).name
        and (FILE_NAME.search(path.name) or USES_IT.search(path.read_text(encoding="utf-8")))
    )


def _is_default_port(node: ast.AST) -> bool:
    if not isinstance(node, ast.Constant):
        return False
    if isinstance(node.value, str):
        return node.value == str(DEFAULT_PORT) or bool(
            re.search(rf":{DEFAULT_PORT}(?!\d)", node.value)
        )
    return type(node.value) is int and node.value == DEFAULT_PORT


def _makes_client_without_base_url(node: ast.AST) -> bool:
    if not isinstance(node, ast.Call):
        return False
    name = node.func.attr if isinstance(node.func, ast.Attribute) else None
    name = node.func.id if isinstance(node.func, ast.Name) else name
    given = node.args or any(keyword.arg == "base_url" for keyword in node.keywords)
    return name in CLIENT_MAKERS and not given


def _starts_mcp_without_base_url(node: ast.AST) -> bool:
    if not isinstance(node, ast.List | ast.Tuple):
        return False
    words = [item.value for item in node.elts if isinstance(item, ast.Constant)]
    return (
        "mcp" in words
        and "--help" not in words
        and not any(str(word).split("=", 1)[0] == "--base-url" for word in words)
    )


def violations(path: Path) -> list[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    # 拿來比對的清單（例如「依賴只有 mcp」）不是要執行的指令。
    compared = {
        id(part)
        for node in ast.walk(tree)
        if isinstance(node, ast.Compare)
        for part in (node.left, *node.comparators)
    }
    found = []
    for node in ast.walk(tree):
        line = getattr(node, "lineno", 0)
        if _is_default_port(node):
            found.append(f"{path.name}:{line} 用到預設埠 {DEFAULT_PORT}")
        if _makes_client_without_base_url(node):
            found.append(f"{path.name}:{line} 建用戶端沒有給基底網址")
        if id(node) not in compared and _starts_mcp_without_base_url(node):
            found.append(f"{path.name}:{line} 啟動 radar mcp 沒有給 --base-url")
    return found


def test_tests_that_use_the_local_api_name_their_own_port() -> None:
    files = covered_files(TESTS)

    assert {TESTS / name for name in MUST_EXIST} <= set(files)
    assert [found for path in files for found in violations(path)] == []


@pytest.mark.parametrize(
    "source",
    [
        'BASE = "http://127.0.0.1:8000"',
        'BASE = f"http://localhost:8000/{path}"',
        "BASE = f'http://127.0.0.1:{8000}'",
        'BASE = "http://127.0.0.1:" + "8000"',
        "client = LocalApiClient(config=config)",
        "client = bootstrap.build_local_api_client(local_api_config=config)",
        'runner.invoke(app, ["mcp"])',
        'subprocess.run([radar, "mcp", "--member-id", member])',
        'ARGS = ("mcp", "--list-members")',
    ],
)
def test_the_scan_catches(tmp_path: Path, source: str) -> None:
    path = tmp_path / "test_mcp_sample.py"
    path.write_text(source, encoding="utf-8")

    assert covered_files(tmp_path) == [path]
    assert len(violations(path)) == 1


@pytest.mark.parametrize(
    "source",
    [
        'BASE = "http://127.0.0.1:43210"',
        "LIMIT = 80000",
        "client = LocalApiClient(base_url, config)",
        "client = build_local_api_client(base_url=base_url, local_api_config=config)",
        'runner.invoke(app, ["mcp", "--base-url", base_url])',
        'runner.invoke(app, ["mcp", f"--member-id={member}", "--base-url=http://127.0.0.1:1"])',
        'runner.invoke(app, ["mcp", "--help"])',
        'assert names == ["mcp"]',
    ],
)
def test_the_scan_leaves_alone(tmp_path: Path, source: str) -> None:
    path = tmp_path / "test_mcp_sample.py"
    path.write_text(source, encoding="utf-8")

    assert violations(path) == []


@pytest.mark.parametrize(
    ("name", "source"),
    [
        ("test_mcp.py", ""),
        ("test_readonly_mcp_tools.py", ""),
        ("test_other.py", "from radar.entrypoints.cli.mcp_server import serve"),
        ("test_other.py", "from radar.entrypoints.bootstrap import build_local_api_client"),
        ("test_other.py", "from tests.local_api_support import client_for"),
        ("test_other.py", 'runner.invoke(app, ["mcp"])'),
    ],
)
def test_new_files_are_covered_by_name_or_by_use(tmp_path: Path, name: str, source: str) -> None:
    path = tmp_path / name
    path.write_text(source, encoding="utf-8")
    (tmp_path / "test_unrelated.py").write_text('WORD = "mcp"', encoding="utf-8")

    assert covered_files(tmp_path) == [path]
