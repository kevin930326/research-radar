"""量測環境「worker 行程先載入 Anthropic 程式庫」那一項（2026-12-19 加，epic-6e 的決定 A）。

compose.bench.yaml 的 worker 指令只多一條路：看到標記檔（`LLM_LIBRARY_MARKER`）才走，在**同一個**
worker 行程裡只 import `radar.adapters.anthropic`（不建 client、不讀金鑰、不送請求）、印一行
`LLM_LIBRARY_EVENT`，再跑同一個 `main()`（三道保護在 `main()` 裡檢查，沒有繞過）。沒有標記時和以前
一樣 `exec python -m radar.entrypoints.worker`。量測腳本只有最後一項會放標記。

量測環境不准有金鑰（第三道保護）由 `test_bench_env.py::test_no_model_or_vector_keys_passed` 與
`radar bench check` 守，這一項用的是同一個 worker 服務，照樣被守到。
"""

import ast
import importlib.util
import inspect
import os
import re
import subprocess
import sys
from pathlib import Path
from types import ModuleType
from typing import Any

import yaml

import radar.entrypoints.worker.main as worker_main

ROOT = Path(__file__).resolve().parents[2]
BENCH_COMPOSE = ROOT / "compose.bench.yaml"
BENCH_MEASURE = ROOT / "deploy" / "bench_measure.py"
PLAIN_START = "exec python -m radar.entrypoints.worker"


def _load_measure() -> ModuleType:
    spec = importlib.util.spec_from_file_location("bench_measure_llm_library", BENCH_MEASURE)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module  # dataclass 要從 sys.modules 找到模組
    spec.loader.exec_module(module)
    return module


bench = _load_measure()


def _worker_script() -> str:
    data: dict[str, Any] = yaml.safe_load(BENCH_COMPOSE.read_text(encoding="utf-8"))
    command = data["services"]["worker"]["command"]
    assert isinstance(command, list)
    assert command[:2] == ["sh", "-c"]
    assert len(command) == 3
    script = command[2]
    assert isinstance(script, str)
    return script


def _preload_source(script: str) -> str:
    found = re.findall(r"exec python -c '(.*?)'", script, re.S)
    assert len(found) == 1
    source = found[0]
    assert isinstance(source, str)
    return source


def test_worker_command_only_adds_the_marker_branch() -> None:
    script = _worker_script()
    lines = [line.strip() for line in script.strip().splitlines()]

    assert subprocess.run(["sh", "-n", "-c", script], check=False).returncode == 0
    assert lines[0] == f"if [ -e {bench.LLM_LIBRARY_MARKER} ]; then"
    assert lines[-2:] == ["fi", PLAIN_START]
    # 沒有標記：和試用環境同一個指令；有標記的那條路以 exec 結束，不會再往下跑第二個 worker。
    assert script.count("exec ") == 2
    assert script.count(bench.LLM_LIBRARY_MARKER) == 1


def test_preload_only_imports_prints_and_runs_the_same_main() -> None:
    tree = ast.parse(_preload_source(_worker_script()))

    imports = {
        alias.name
        for node in ast.walk(tree)
        if isinstance(node, ast.Import)
        for alias in node.names
    }
    froms = {
        (node.module, alias.name)
        for node in ast.walk(tree)
        if isinstance(node, ast.ImportFrom)
        for alias in node.names
    }
    calls = {ast.unparse(node.func) for node in ast.walk(tree) if isinstance(node, ast.Call)}
    strings = [
        node.value
        for node in ast.walk(tree)
        if isinstance(node, ast.Constant) and isinstance(node.value, str)
    ]
    attributes = {node.attr for node in ast.walk(tree) if isinstance(node, ast.Attribute)}

    assert imports == {"json", "os", "sys", "anthropic", "radar.adapters.anthropic"}
    assert froms == {("radar.entrypoints.worker.main", "main")}
    # 不建 client、不呼叫任何 provider 或模型的方法：只准這幾個呼叫。
    assert calls == {
        "print",
        "json.dumps",
        "os.getpid",
        "sum",
        "name.startswith",
        "main",
        "SystemExit",
    }
    assert attributes <= {"getpid", "__version__", "modules", "startswith", "dumps"}
    assert bench.LLM_LIBRARY_EVENT in strings
    for text in strings:
        assert not re.search(r"key|token|secret|http|environ", text, re.I), text
    assert ast.unparse(tree.body[-1]) == "raise SystemExit(main())"


def test_preload_opens_no_connection_and_prints_the_record() -> None:
    # 只跑 import 與印紀錄那一段（不進 main()）；任何連線、查主機名稱都會被稽核掛勾擋下、
    # 結束碼非 0。
    source = _preload_source(_worker_script())
    head = source.split("from radar.entrypoints.worker.main import main")[0]
    hook = (
        "import sys\n"
        "def _deny(event, _args):\n"
        "    if event.startswith(('socket.connect', 'socket.getaddrinfo', 'socket.gethostbyname',"
        " 'socket.sendto', 'socket.sendmsg')):\n"
        "        raise RuntimeError('連線：' + event)\n"
        "sys.addaudithook(_deny)\n"
    )
    environment = {
        key: value
        for key, value in os.environ.items()
        if not key.startswith(("ANTHROPIC_", "RADAR_")) and key not in {"PYTHONPATH"}
    }

    result = subprocess.run(
        [sys.executable, "-I", "-c", hook + head],
        capture_output=True,
        text=True,
        check=False,
        env=environment,
        timeout=120,
    )

    assert result.returncode == 0, result.stderr[-2000:]
    problems, evidence = bench.judge_llm_library(result.stdout, expected=True)
    assert problems == []
    assert evidence is not None
    assert evidence["anthropic_modules"] > 0


def test_worker_main_still_checks_the_bench_guards() -> None:
    # 有標記的那條路跑的是同一個 main()：三道保護（含「不能有金鑰」）照舊在 main() 裡檢查。
    assert "bench_startup_problems(" in inspect.getsource(worker_main.main)


def _function(tree: ast.Module, name: str) -> ast.FunctionDef:
    return next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == name)


def _calls_in(node: ast.AST, name: str) -> list[ast.Call]:
    return [
        call
        for call in ast.walk(node)
        if isinstance(call, ast.Call) and isinstance(call.func, ast.Name) and call.func.id == name
    ]


def test_only_the_last_item_puts_the_marker() -> None:
    tree = ast.parse(BENCH_MEASURE.read_text(encoding="utf-8"))
    functions = [n for n in tree.body if isinstance(n, ast.FunctionDef)]

    # 標記只在 `_restart(llm_library=True)` 放；那只經 restart_with_llm_library。
    on = [
        f.name
        for f in functions
        for call in _calls_in(f, "_restart")
        if any(k.arg == "llm_library" and ast.unparse(k.value) == "True" for k in call.keywords)
    ]
    assert on == ["restart_with_llm_library"]
    users = [f.name for f in functions if _calls_in(f, "restart_with_llm_library")]
    assert users == ["_read_with_two_enqueues"]
    loaded = [
        f.name
        for f in functions
        for call in _calls_in(f, "_read_with_two_enqueues")
        if any(k.arg == "llm_library" and ast.unparse(k.value) == "True" for k in call.keywords)
    ]
    assert loaded == ["measure_read_with_two_enqueues_llm_library"]

    # run() 的量測清單：這一項恰好一次，而且在最後。
    plan = next(
        node.value
        for node in ast.walk(_function(tree, "run"))
        if isinstance(node, ast.AnnAssign)
        and isinstance(node.target, ast.Name)
        and node.target.id == "plan"
    )
    assert isinstance(plan, ast.Tuple)
    with_library = [
        index
        for index, element in enumerate(plan.elts)
        if _calls_in(element, "measure_read_with_two_enqueues_llm_library")
    ]
    assert with_library == [len(plan.elts) - 1]
