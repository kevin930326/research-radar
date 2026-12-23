"""官方 `mcp` 套件只在成員自己的電腦上用（Story 15.1、ADR-0084）：不在執行依賴裡，正式的映像不會有
它；只有 `mcp_server.py` 匯入它；沒有它時別的指令照常能用。
"""

import re
import subprocess
import sys
import tomllib
from pathlib import Path
from typing import Any

import pytest

from tests.mcp_support import make_workdir

ROOT = Path(__file__).resolve().parents[2]
# 讓子行程裡像沒有裝 `mcp` 一樣。
WITHOUT_MCP = (
    "import sys\n"
    "sys.modules['mcp'] = None\n"
    "sys.modules['mcp_types'] = None\n"
    "from radar.entrypoints.cli import main\n"
    "main()\n"
)


def _toml(name: str) -> dict[str, Any]:
    with (ROOT / name).open("rb") as file:
        return tomllib.load(file)


def _locked() -> dict[str, dict[str, Any]]:
    return {package["name"]: package for package in _toml("uv.lock")["package"]}


def _reached(first: list[dict[str, Any]]) -> set[str]:
    """從這幾個依賴一路往下走得到的套件（要了哪些 extra，就連 extra 的依賴一起走）。"""
    packages = _locked()
    seen: set[tuple[str, str | None]] = set()
    waiting = list(first)
    while waiting:
        dependency = waiting.pop()
        name = dependency["name"]
        for extra in (None, *dependency.get("extra", [])):
            if (name, extra) in seen:
                continue
            seen.add((name, extra))
            package = packages[name]
            waiting += (
                package.get("dependencies", [])
                if extra is None
                else package["optional-dependencies"][extra]
            )
    return {name for name, _extra in seen}


def test_the_running_system_never_needs_mcp() -> None:
    radar = _locked()["radar"]
    running = _reached(radar["dependencies"])

    assert {"fastapi", "httpx2", "psycopg-binary"} <= running  # 真的有往下走，也走了 extra
    assert not {"mcp", "mcp-types"} & running
    # 對照：同一個走法，從開發用的群組走得到。
    assert "mcp-types" in _reached(radar["dev-dependencies"]["dev"])


def test_mcp_is_its_own_group_that_development_includes() -> None:
    project = _toml("pyproject.toml")

    assert not [name for name in project["project"]["dependencies"] if name.startswith("mcp")]
    (pinned,) = project["dependency-groups"]["mcp"]
    assert re.fullmatch(r"mcp==\d+\.\d+\.\d+", pinned)
    assert {"include-group": "mcp"} in project["dependency-groups"]["dev"]


def test_the_image_installs_no_groups() -> None:
    dockerfile = (ROOT / "Dockerfile").read_text(encoding="utf-8")

    installs = re.findall(r"uv sync[^\n&]*", dockerfile)
    assert installs
    for line in installs:
        assert "--no-dev" in line
        assert "--group" not in line
        assert "--all-groups" not in line


def test_only_one_module_may_import_mcp() -> None:
    contracts = _toml("pyproject.toml")["tool"]["importlinter"]["contracts"]
    (contract,) = [contract for contract in contracts if contract["id"] == "pkg-mcp"]

    assert contract["type"] == "forbidden"
    assert contract["source_modules"] == ["radar"]
    assert set(contract["forbidden_modules"]) == {"mcp", "mcp_types"}
    assert contract["ignore_imports"] == ["radar.entrypoints.cli.mcp_server -> mcp"]


def test_the_cli_does_not_load_mcp_until_it_is_asked_to() -> None:
    script = (
        "import sys\n"
        "import radar.entrypoints.cli\n"
        "names = {name.partition('.')[0] for name in sys.modules}\n"
        "print(sorted(names & {'mcp', 'mcp_types', 'sse_starlette', 'typer'}))\n"
        "print('radar.entrypoints.cli.mcp_server' in sys.modules)\n"
    )
    ran = subprocess.run(
        [sys.executable, "-c", script], capture_output=True, encoding="utf-8", check=True
    )

    assert ran.stdout.splitlines() == ["['typer']", "False"]


def test_without_mcp_other_commands_work_and_this_one_says_how_to_install(
    tmp_path: Path,
) -> None:
    workdir = make_workdir(tmp_path)

    def run(command: list[str]) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            command, cwd=workdir, capture_output=True, encoding="utf-8", check=False
        )

    version = run([sys.executable, "-c", WITHOUT_MCP, "version"])
    # 埠 1 沒有人聽；套件檢查在連線之前，根本不會連。
    started = run([sys.executable, "-c", WITHOUT_MCP, "mcp", "--base-url", "http://127.0.0.1:1"])

    assert (version.returncode, version.stderr) == (0, "")
    assert (started.returncode, started.stdout) == (1, "")
    assert started.stderr == (
        "沒有安裝 AI 助理接口要用的 mcp 套件。在專案資料夾執行 uv sync --locked，再試一次\n"
    )


@pytest.mark.parametrize("name", ["radar/entrypoints/api", "radar/entrypoints/worker"])
def test_the_servers_do_not_mention_it(name: str) -> None:
    for path in (ROOT / name).rglob("*.py"):
        assert "mcp" not in path.read_text(encoding="utf-8"), path
