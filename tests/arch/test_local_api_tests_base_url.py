"""用到本機 API 用戶端或 `radar mcp` 的測試，都要明確連到自己開的埠（Story 15.1、TASK 做法 31）。

整合測試的連線限制允許連回送位址的任何埠，測試開的子行程更是完全不受限；開發者自己正在用的系統
就聽在預設埠上，忘了給基底網址的測試會直接打到它。AST 掃這些測試檔：
1. 出現預設埠：字裡的 `:8000`（含用 `+` 或 f-string 組起來的）、單獨的 `"8000"`、整數 8000。
2. 用產品程式的預設網址：匯入或取用 `DEVELOPMENT_ORIGINS`、名稱含 `DEFAULT` 又含 `URL`／`ORIGIN`／
   `PORT` 的常數。
3. 建用戶端（`LocalApiClient`、`build_local_api_client`）或直接呼叫指令的函式（`run_mcp`，它的預設值
   就是預設埠）沒有給基底網址。
4. 啟動 `radar mcp` 沒有在同一個清單、同一段字或同一個呼叫裡給 `--base-url`；只看說明的 `--help`
   不算。算啟動的：清單裡有 `"mcp"`；呼叫的參數（一整段字，或一個一個給）裡有獨立的 `mcp` 這個字，
   `HARMLESS` 那幾個不會執行東西的呼叫除外；`"radar mcp".split()`。先存成常數再用的也看得到。

掃哪些檔：`MUST_EXIST` 明列的（缺檔就紅），加上 `tests/` 底下檔名或內容用到它們的，之後新增的檔案
自動算進去。掃描函式另外用 tmp 裡的假檔證明抓得到。

抓不到的：從別的檔匯入或在執行時才組出來的指令（參數、迴圈變數、
`getattr`）、`["sh", "-c", "radar mcp"]` 這種包在清單裡的一整段 shell 指令。
"""

import ast
import re
from collections.abc import Iterator, Mapping
from pathlib import Path

import pytest

from tests.mcp_support import radar_mcp, run_radar_mcp

TESTS = Path(__file__).resolve().parents[1]
MUST_EXIST = (
    "local_api_support.py",
    "unit/test_local_api_client.py",
    "unit/test_local_api_domain.py",
    "unit/test_local_api_fakes.py",
    "unit/test_local_api_qa.py",
    "integration/local_app_support.py",
    "integration/test_local_api_http.py",
    "mcp_support.py",
    "arch/test_mcp_dependency.py",
    "unit/test_mcp_command.py",
    "unit/test_mcp_server.py",
    "unit/test_mcp_tools.py",
    "integration/test_mcp_stdio.py",
)
DEFAULT_PORT = 8000
CLIENT_MAKERS = frozenset({"LocalApiClient", "build_local_api_client", "run_mcp"})
FILE_NAME = re.compile(r"local_api|local_app|(^|_)mcp(_|\.)")
USES_IT = re.compile(
    r"\b(LocalApiClient|build_local_api_client|local_api_support|local_app_support)\b"
    r"|\bradar\.\w+(\.\w+)*\.\w*mcp\w*"  # import radar 裡和 mcp 有關的模組
    r"|[\[(,]\s*[\"']mcp[\"']\s*[,\])]"  # 參數清單裡的 "mcp"
)
PORT_IN_TEXT = re.compile(rf":{DEFAULT_PORT}(?!\d)|^{DEFAULT_PORT}(?=/|$)")
# `DEFAULT_REPORT…`、`DEFAULT_IMPORT…` 不是埠。
DEFAULT_ADDRESS = re.compile(r"DEVELOPMENT_ORIGINS|(?=.*DEFAULT).*(URL|ORIGIN|(?<![A-Z])PORT).*")
# 參數裡有 "mcp" 也不會執行它的呼叫。沒列的一律算啟動：多紅一次看得到，漏掉就連到真的系統。
HARMLESS = frozenset(
    {
        *("importorskip", "import_module", "find_spec", "version", "distribution", "requires"),
        *("index", "count", "get", "startswith", "endswith", "setitem", "delitem", "getLogger"),
        *("search", "match", "fullmatch", "compile", "fail", "skip", "print"),
    }
)
COMMAND_KEYWORDS = frozenset({"args", "cmd", "command"})
UNKNOWN = "\N{REPLACEMENT CHARACTER}"  # 一段字裡看不出來的部分（變數、函式的結果）

PORT = f"用到預設埠 {DEFAULT_PORT}"
ADDRESS = "用到產品程式的預設網址"
CLIENT = "建用戶端沒有給基底網址"
MCP = "啟動 radar mcp 沒有給 --base-url"

type Names = Mapping[str, str]


def _text(node: ast.AST, names: Names) -> str | None:
    """運算式是一段字時回那段字，看不出來的部分寫成 `UNKNOWN`；整個看不出來是 None。"""
    match node:
        case ast.Constant(value=str() as value):
            return value
        case ast.Name(id=name):
            return names.get(name)
        case ast.FormattedValue(value=ast.Constant(value=value)):
            return str(value)
        case ast.FormattedValue(value=value):
            return _text(value, names)
        case ast.JoinedStr(values=parts):
            return "".join(_text(part, names) or UNKNOWN for part in parts)
        case ast.BinOp(left=left, op=ast.Add(), right=right):
            texts = (_text(left, names), _text(right, names))
            return None if texts == (None, None) else "".join(text or UNKNOWN for text in texts)
        case ast.BinOp(left=left, op=ast.Mod()):
            return _text(left, names)
    return None


def _constants(tree: ast.AST) -> Names:
    """檔案裡存成名稱的字（不分在哪個函式裡）。同一個名稱存過好幾次：有 `mcp` 的優先。"""
    found: dict[str, str] = {}
    assigns = [node for node in ast.walk(tree) if isinstance(node, ast.Assign | ast.AnnAssign)]
    for node in sorted(assigns, key=lambda item: item.lineno):
        text = None if node.value is None else _text(node.value, found)
        for target in node.targets if isinstance(node, ast.Assign) else [node.target]:
            if (
                text is not None
                and isinstance(target, ast.Name)
                and "mcp" not in found.get(target.id, "").split()
            ):
                found[target.id] = text
    return found


def _callee(node: ast.Call) -> str:
    match node.func:
        case ast.Attribute(attr=name) | ast.Name(id=name):
            return name
    return ""


def _command(node: ast.AST, names: Names) -> list[str]:
    """清單或呼叫裡的每一個字；不是這兩種、或不會執行東西的呼叫是空的。"""
    if isinstance(node, ast.List | ast.Tuple):
        return [text for item in node.elts if (text := _text(item, names)) is not None]
    if not isinstance(node, ast.Call):
        return []
    name = _callee(node)
    if name in HARMLESS or name.endswith("Error"):
        return []
    parts: list[ast.AST] = [*node.args]
    parts += [keyword.value for keyword in node.keywords if keyword.arg in COMMAND_KEYWORDS]
    if isinstance(node.func, ast.Attribute) and name in {"split", "format"}:
        parts.append(node.func.value)
    return [word for part in parts for word in (_text(part, names) or "").split()]


def _mcp_commands(tree: ast.AST) -> Iterator[tuple[ast.AST, list[str]]]:
    """每一個啟動 `radar mcp` 的地方，與那裡看得到的字。"""
    names = _constants(tree)
    for node in ast.walk(tree):
        words = _command(node, names)
        if "mcp" in words:
            yield node, words


def _imports_mcp(tree: ast.AST) -> bool:
    """匯入 `radar`、`tests` 裡名稱含 `mcp` 的模組（模組名在 `from` 或 `import` 後面都算）。"""
    for node in ast.walk(tree):
        found: list[str] = []
        if isinstance(node, ast.Import):
            found = [alias.name for alias in node.names]
        elif isinstance(node, ast.ImportFrom) and node.module is not None:
            found = [f"{node.module}.{alias.name}" for alias in node.names]
        if any(name.split(".")[0] in {"radar", "tests"} and "mcp" in name for name in found):
            return True
    return False


def _uses_it(source: str) -> bool:
    if USES_IT.search(source):
        return True
    if "mcp" not in source:
        return False
    tree = ast.parse(source)
    return _imports_mcp(tree) or any(True for _ in _mcp_commands(tree))


def covered_files(root: Path) -> list[Path]:
    return sorted(
        path
        for path in root.rglob("*.py")
        if path.name != Path(__file__).name
        and (FILE_NAME.search(path.name) or _uses_it(path.read_text(encoding="utf-8")))
    )


def _is_default_port(node: ast.AST, names: Names) -> bool:
    if isinstance(node, ast.Constant) and type(node.value) is int:
        return node.value == DEFAULT_PORT
    # 只有名稱的不算：存進去的那一行已經算過了。
    text = None if isinstance(node, ast.Name) else _text(node, names)
    return text is not None and PORT_IN_TEXT.search(text) is not None


def _is_default_address(node: ast.AST) -> bool:
    match node:
        case ast.ImportFrom(names=aliases):
            return any(DEFAULT_ADDRESS.fullmatch(alias.name) for alias in aliases)
        case ast.Attribute(attr=name):
            return DEFAULT_ADDRESS.fullmatch(name) is not None
    return False


def _makes_client_without_base_url(node: ast.AST) -> bool:
    if not isinstance(node, ast.Call):
        return False
    given = node.args or any(keyword.arg == "base_url" for keyword in node.keywords)
    return _callee(node) in CLIENT_MAKERS and not given


def violations(path: Path) -> list[tuple[int, str]]:
    """每一個違規的（行號, 哪一種）；同一行的同一種只算一次。"""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    names = _constants(tree)
    # 拿來比對的清單（例如「依賴只有 mcp」）不是要執行的指令。
    compared = {
        id(part)
        for node in ast.walk(tree)
        if isinstance(node, ast.Compare)
        for part in (node.left, *node.comparators)
        if isinstance(part, ast.List | ast.Tuple)
    }
    found: set[tuple[int, str]] = set()
    for node in ast.walk(tree):
        line = getattr(node, "lineno", 0)
        if _is_default_port(node, names):
            found.add((line, PORT))
        if _is_default_address(node):
            found.add((line, ADDRESS))
        if _makes_client_without_base_url(node):
            found.add((line, CLIENT))
    for node, words in _mcp_commands(tree):
        options = {word.partition("=")[0] for word in words}
        if id(node) not in compared and not options & {"--base-url", "--help"}:
            found.add((getattr(node, "lineno", 0), MCP))
    return sorted(found)


def test_tests_that_use_the_local_api_name_their_own_port() -> None:
    files = covered_files(TESTS)

    assert {TESTS / name for name in MUST_EXIST} <= set(files)
    assert [(path.name, *found) for path in files for found in violations(path)] == []


STARTS_WITHOUT_BASE_URL = [
    # 清單。
    'runner.invoke(app, ["mcp"])',
    'subprocess.run([radar, "mcp", "--member-id", member])',
    'ARGS = ("mcp", "--list-members")',
    # 一整段字。
    'runner.invoke(app, "mcp")',
    'runner.invoke(app, "mcp --list-members")',
    'runner.invoke(app, args="mcp --list-members")',
    'subprocess.run("radar mcp", shell=True)',
    'subprocess.run(f"{radar} mcp --member-id {member}", shell=True)',
    'subprocess.run(radar + " mcp", shell=True)',
    'subprocess.run("%s mcp" % radar, shell=True)',
    'subprocess.run("{} mcp".format(radar), shell=True)',
    'subprocess.run("uv run radar mcp".split())',
    'subprocess.run(shlex.split("uv run radar mcp"))',
    # 一個一個給。
    'asyncio.create_subprocess_exec(radar, "mcp")',
    'start(radar, "mcp", "--member-id", member)',
    # 先存成常數。
    'CMD = "mcp"; runner.invoke(app, [CMD])',
    'CMD = "mcp"; runner.invoke(app, CMD)',
    'CMD: Final = "mcp"; subprocess.run(f"{radar} {CMD}", shell=True)',
    'CMD = "mcp"; LINE = f"radar {CMD}"; subprocess.run(LINE, shell=True)',
    'def one():\n    cmd = "mcp"; run([cmd])\ndef two():\n    cmd = "status"',
]


@pytest.mark.parametrize(
    ("source", "kind"),
    [
        ('BASE = "http://127.0.0.1:8000"', PORT),
        ('BASE = f"http://localhost:8000/{path}"', PORT),
        ("BASE = f'http://127.0.0.1:{8000}'", PORT),
        ('BASE = "http://127.0.0.1:" + "8000"', PORT),
        ('BASE = "http://127.0.0.1:" + "8000/"', PORT),
        ('BASE = "http://127.0.0.1:80" + "00"', PORT),
        ("serve(port=8000)", PORT),
        ("from radar.domain.auth_settings import DEVELOPMENT_ORIGINS", ADDRESS),
        ("from radar.entrypoints.cli.main import DEFAULT_BASE_URL as url", ADDRESS),
        ("from radar.entrypoints.cli.main import MCP_DEFAULT_ORIGIN", ADDRESS),
        ("from radar.entrypoints.cli.main import DEFAULT_PORT", ADDRESS),
        ("base_url = main.DEFAULT_BASE_URL", ADDRESS),
        ('runner.invoke(app, ["mcp", "--base-url", main.DEFAULT_BASE_URL])', ADDRESS),
        ("client = LocalApiClient(config=config)", CLIENT),
        ("client = bootstrap.build_local_api_client(local_api_config=config)", CLIENT),
        ("mcp_command.run_mcp(list_members=True)", CLIENT),
        *((source, MCP) for source in STARTS_WITHOUT_BASE_URL),
    ],
)
def test_the_scan_catches(tmp_path: Path, source: str, kind: str) -> None:
    path = tmp_path / "test_mcp_sample.py"
    path.write_text(source, encoding="utf-8")

    assert covered_files(tmp_path) == [path]
    assert [found for _line, found in violations(path)] == [kind]


@pytest.mark.parametrize(
    "source",
    [
        'BASE = "http://127.0.0.1:43210"',
        "LIMIT = 80000",
        'TEXT = "80001" + "8000 個字"',
        "from radar.config import DEFAULT_REPORT_LANGUAGE, DEFAULT_LIMIT",
        "client = LocalApiClient(base_url, config)",
        "client = build_local_api_client(base_url=base_url, local_api_config=config)",
        "mcp_command.run_mcp(base_url, None, list_members=True)",
        'runner.invoke(app, ["mcp", "--base-url", base_url])',
        'runner.invoke(app, ["mcp", f"--member-id={member}", "--base-url=http://127.0.0.1:1"])',
        'runner.invoke(app, ["mcp", "--help"])',
        'runner.invoke(app, "mcp --help")',
        'runner.invoke(app, f"mcp --base-url {base_url}")',
        'subprocess.run(f"{radar} mcp --base-url={base_url}", shell=True)',
        'subprocess.run("radar mcp --base-url " + base_url, shell=True)',
        'subprocess.run("radar mcp --base-url {}".format(base_url).split())',
        'asyncio.create_subprocess_exec(radar, "mcp", "--base-url", base_url)',
        'CMD = "mcp"; runner.invoke(app, [CMD, "--base-url", base_url])',
        # 有這個字，但不是在啟動它。
        'assert names == ["mcp"]',
        'CMD = "mcp"',
        'pytest.importorskip("mcp")',
        'assert metadata.version("mcp") == "1"',
        'pytest.param(base_url, id="mcp")',
        'raise AssertionError("radar mcp 沒有結束")',
        'runner.invoke(app, ["mcp-inspector"])',
        'runner.invoke(app, "status --name=mcp")',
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
        ("test_other.py", "from radar.entrypoints.cli import mcp_server"),
        ("test_other.py", "from radar.entrypoints.cli import (\n    main,\n    mcp_server,\n)"),
        ("test_other.py", "from tests import mcp_support"),
        ("test_other.py", "from radar.entrypoints.bootstrap import build_local_api_client"),
        ("test_other.py", "from tests.local_api_support import client_for"),
        ("test_other.py", 'runner.invoke(app, "mcp --base-url " + base_url)'),
        *(("test_other.py", source) for source in STARTS_WITHOUT_BASE_URL),
    ],
)
def test_new_files_are_covered_by_name_or_by_use(tmp_path: Path, name: str, source: str) -> None:
    path = tmp_path / name
    path.write_text(source, encoding="utf-8")
    (tmp_path / "test_unrelated.py").write_text('import mcp\nWORD = "mcp"', encoding="utf-8")

    assert covered_files(tmp_path) == [path]


@pytest.mark.parametrize(
    ("base_url", "options"),
    [
        ("http://127.0.0.1:8000", []),
        ("http://localhost:8000/", ["--list-members"]),
        ("http://127.0.0.1:1", ["--base-url", "http://127.0.0.1:8000"]),
        ("http://127.0.0.1:1", ["--base-url=http://localhost:8000"]),
    ],
)
def test_the_shared_entry_refuses_the_running_system_before_starting(
    tmp_path: Path, base_url: str, options: list[str]
) -> None:
    # 指令是不存在的程式：真的去啟動的話會是找不到檔案。
    with pytest.raises(AssertionError, match="開發者正在用的系統"):
        run_radar_mcp(base_url, tmp_path, *options, command=["no-such-program"])
    with (
        pytest.raises(AssertionError, match="開發者正在用的系統"),
        radar_mcp(base_url, tmp_path, *options, command=["no-such-program"]),
    ):
        pass
