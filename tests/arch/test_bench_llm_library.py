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
import json
import os
import re
import subprocess
import sys
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest
import yaml

import radar.entrypoints.startup as startup
import radar.entrypoints.worker.main as worker_main

ROOT = Path(__file__).resolve().parents[2]
BENCH_COMPOSE = ROOT / "compose.bench.yaml"
BENCH_MEASURE = ROOT / "deploy" / "bench_measure.py"
PLAIN_START = "exec python -m radar.entrypoints.worker"
MAIN_IMPORT = "from radar.entrypoints.worker.main import main"
# 兩種攔截共用（2026-12-19 第三輪）：任何連線、查主機名稱（稽核掛勾），建 Anthropic 的
# client（同步、非同步的基底類別），在丟錯**之前**先記一次嘗試（`_watch['connects']`、
# `_watch['clients']`），行程結束時印一行 `WATCH`。受測程式自己接住例外、繼續跑，次數也還在。
TRY_WATCH = (
    "import sys\n"
    "_watch = {'connects': 0, 'clients': 0}\n"
    "def _deny(event, _args):\n"
    "    if event.startswith(('socket.connect', 'socket.getaddrinfo', 'socket.gethostbyname',"
    " 'socket.sendto', 'socket.sendmsg')):\n"
    "        _watch['connects'] += 1\n"
    "        raise RuntimeError('連線：' + event)\n"
    "sys.addaudithook(_deny)\n"
    "def _no_client(self, *_args, **_kwargs):\n"
    "    _watch['clients'] += 1\n"
    "    raise RuntimeError('建了 client：' + type(self).__name__)\n"
    "import atexit, json as _json\n"
    "atexit.register(lambda: print('WATCH ' + _json.dumps(_watch), flush=True))\n"
)
# 子行程最前面加的檢查：先 import anthropic，再換掉兩種 client 的建構函式。
GUARD_PRELUDE = (
    TRY_WATCH + "import anthropic._base_client as _base\n"
    "_base.SyncAPIClient.__init__ = _no_client\n"
    "_base.AsyncAPIClient.__init__ = _no_client\n"
)


# 從還沒載入 Anthropic 的乾淨子行程開始（2026-12-19 第二輪）：先確認 anthropic 不在 sys.modules，
# 同樣的稽核掛勾擋連線；建 client 的攔截不先 import anthropic，而是掛在匯入系統上
# （`anthropic._base_client` **第一次**載入完時換掉兩種 client 的建構函式），所以第一次載入發生在
# 受測片段裡。`_watch` 記下有沒有攔到第一次載入。
CLEAN_PRELUDE = (
    "import sys\n"
    "assert not any(n == 'anthropic' or n.startswith('anthropic.') for n in sys.modules)\n"
    + TRY_WATCH
    + "import importlib.abc, importlib.machinery\n"
    "_watch['patched'] = 0\n"
    "class _FirstLoad(importlib.abc.MetaPathFinder):\n"
    "    def find_spec(self, name, path, target=None):\n"
    "        if name != 'anthropic._base_client':\n"
    "            return None\n"
    "        spec = importlib.machinery.PathFinder.find_spec(name, path)\n"
    "        original = spec.loader.exec_module\n"
    "        def exec_module(module):\n"
    "            original(module)\n"
    "            module.SyncAPIClient.__init__ = _no_client\n"
    "            module.AsyncAPIClient.__init__ = _no_client\n"
    "            _watch['patched'] += 1\n"
    "        spec.loader.exec_module = exec_module\n"
    "        return spec\n"
    "sys.meta_path.insert(0, _FirstLoad())\n"
)
# 受測片段開始前那一刻 anthropic 有沒有已經載入（要是沒有：第一次載入發生在片段裡）。
BEFORE_SNIPPET = (
    "_watch['loaded_before'] = any("
    "n == 'anthropic' or n.startswith('anthropic.') for n in sys.modules)\n"
)


# 正常路徑：沒有任何連線或建 client 的嘗試。
NO_TRIES = {"connects": 0, "clients": 0}


def _watch(output: str) -> dict[str, Any]:
    marked = [line for line in output.splitlines() if line.startswith("WATCH ")]
    assert len(marked) == 1, output[-2000:]
    watch = json.loads(marked[0].removeprefix("WATCH "))
    assert isinstance(watch, dict)
    return watch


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


def _clean_environment(**extra: str) -> dict[str, str]:
    environment = {
        key: value
        for key, value in os.environ.items()
        if not key.startswith(("ANTHROPIC_", "RADAR_")) and key not in {"PYTHONPATH"}
    }
    return {**environment, **extra}


def test_worker_command_only_adds_the_marker_branch() -> None:
    script = _worker_script()
    source = _preload_source(script)

    assert subprocess.run(["sh", "-n", "-c", script], check=False).returncode == 0
    # 整段骨架一個字都不多：`then` 與 `exec python -c` 之間、結尾的 `'` 與 `fi` 之間、`fi` 之後
    # 都沒有別的指令。有標記的那條路以 exec 結束，不會再往下跑第二個 worker；沒有標記和試用環境
    # 同一個指令。
    assert script == (
        f"if [ -e {bench.LLM_LIBRARY_MARKER} ]; then\n"
        f"  exec python -c '{source}'\n"
        "fi\n"
        f"{PLAIN_START}\n"
    )
    assert "'" not in source
    assert script.count(bench.LLM_LIBRARY_MARKER) == 1
    # 沒有 init（也不共用別的 PID 空間）：exec 之後 python 是容器的主行程，紀錄的 PID 要是 1。
    worker = yaml.safe_load(BENCH_COMPOSE.read_text(encoding="utf-8"))["services"]["worker"]
    assert "init" not in worker
    assert "pid" not in worker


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


@pytest.mark.parametrize(
    "extra",
    [{}, {"ANTHROPIC_API_KEY": "test-audience"}],
    ids=["no-key", "fake-key"],
)
def test_preload_opens_no_connection_and_prints_the_record(
    tmp_path: Path, extra: dict[str, str]
) -> None:
    # 只跑 import 與印紀錄那一段（不進 main()）；任何連線、查主機名稱、建 client 都會丟錯、
    # 結束碼非 0。環境裡就算有（假的）金鑰，只 import 也不會讀它去建 client。
    source = _preload_source(_worker_script())
    head, separator, _ = source.partition(MAIN_IMPORT)
    assert separator == MAIN_IMPORT

    process = subprocess.Popen(
        [sys.executable, "-I", "-c", GUARD_PRELUDE + head],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env=_clean_environment(**extra),
        cwd=tmp_path,
    )
    stdout, stderr = process.communicate(timeout=120)

    assert process.returncode == 0, stderr[-2000:]
    # 沒有任何連線或建 client 的嘗試（就算被接住也會記到）。
    assert _watch(stdout) == NO_TRIES
    events = bench.llm_library_events(stdout)
    assert len(events) == 1
    # 印的 PID 就是 import 程式庫的那個行程（容器裡它是主行程、PID 1，判讀要求 1）。
    assert events[0]["pid"] == process.pid
    problems, evidence = bench.judge_llm_library(
        json.dumps({**events[0], "pid": 1}, ensure_ascii=False), expected=True
    )
    assert problems == []
    assert evidence is not None
    assert evidence["anthropic_modules"] > 0


# 有標記的那條路整段跑（含 `main()`）：`main()` 裡讀設定的幾個函式換成替身，三道保護
# （`bench_startup_problems`）換成依情況回結果的替身，真的開始接工作（`run_until_signal`）換成
# 只記一筆。
MAIN_STUBS = (
    "import atexit, json\n"
    "from radar.domain.auth_settings import Environment\n"
    "import radar.entrypoints.startup as _startup\n"
    "import radar.entrypoints.worker.main as _worker_main\n"
    "assert _worker_main.bench_startup_problems is _startup.bench_startup_problems\n"
    "CASE = sys.argv[1]\n"
    "calls = []\n"
    "atexit.register(lambda: print('CALLS ' + json.dumps(calls), flush=True))\n"
    "for _name in ('load_domain_config', 'check_ai_config', 'load_uploads_config',"
    " 'load_crossref_config'):\n"
    "    setattr(_worker_main, _name, lambda _name=_name: calls.append(_name))\n"
    "_worker_main.load_settings = lambda: calls.append('load_settings') or 'settings'\n"
    "_worker_main.worker_connection_split = lambda _settings: 'connections'\n"
    "_worker_main.load_environment = lambda: Environment.BENCH\n"
    "def _guards(settings, environment):\n"
    "    calls.append('guards:' + environment.value)\n"
    "    return [] if CASE == 'pass' else ['量測環境：' + CASE + '沒過，不啟動']\n"
    "_worker_main.bench_startup_problems = _guards\n"
    "async def _start(settings, connections):\n"
    "    calls.append('start')\n"
    "_worker_main.run_until_signal = _start\n"
)


def _run_marker_path(
    tmp_path: Path, case: str, *, clean: bool = False
) -> tuple[int, list[str], str]:
    source = _preload_source(_worker_script())
    prelude = CLEAN_PRELUDE + MAIN_STUBS + BEFORE_SNIPPET if clean else GUARD_PRELUDE + MAIN_STUBS
    result = subprocess.run(
        [sys.executable, "-I", "-c", prelude + source, case],
        capture_output=True,
        text=True,
        check=False,
        env=_clean_environment(),
        cwd=tmp_path,
        timeout=120,
    )
    marked = [line for line in result.stdout.splitlines() if line.startswith("CALLS ")]
    assert len(marked) == 1, result.stderr[-2000:]
    calls = json.loads(marked[0].removeprefix("CALLS "))
    assert isinstance(calls, list)
    return result.returncode, calls, result.stdout + result.stderr


def test_marker_path_runs_the_guards_before_starting(tmp_path: Path) -> None:
    code, calls, output = _run_marker_path(tmp_path, "pass")

    assert code == 0, output[-2000:]
    assert len(bench.llm_library_events(output)) == 1
    assert _watch(output) == NO_TRIES
    # 先讀完設定、過三道保護，才開始接工作；沒有建 client、沒有連線（替身會丟錯）。
    assert calls == [
        "load_domain_config",
        "check_ai_config",
        "load_uploads_config",
        "load_crossref_config",
        "load_settings",
        "guards:bench",
        "start",
    ]


def test_marker_path_from_a_clean_process_loads_the_library_for_the_first_time(
    tmp_path: Path,
) -> None:
    # 和正式啟動一樣從還沒載入 Anthropic 的行程開始：受測片段開始時程式庫還沒載入（第一次載入發生在
    # 片段裡）、攔截在第一次載入時就掛上、整條路（含 main()）沒有建 client、沒有連線。
    code, calls, output = _run_marker_path(tmp_path, "pass", clean=True)

    assert code == 0, output[-2000:]
    assert _watch(output) == {**NO_TRIES, "patched": 1, "loaded_before": False}
    assert len(bench.llm_library_events(output)) == 1
    assert calls[-2:] == ["guards:bench", "start"]


@pytest.mark.parametrize("client", ["Anthropic", "AsyncAnthropic"])
def test_clean_prelude_really_stops_building_a_client(tmp_path: Path, client: str) -> None:
    # 上一條的攔截真的有效：乾淨的行程第一次 import anthropic 之後建 client 就丟錯。
    result = subprocess.run(
        [
            sys.executable,
            "-I",
            "-c",
            CLEAN_PRELUDE + f"import anthropic\nanthropic.{client}(api_key='test-audience')\n",
        ],
        capture_output=True,
        text=True,
        check=False,
        env=_clean_environment(),
        cwd=tmp_path,
        timeout=120,
    )

    assert result.returncode != 0
    assert f"RuntimeError: 建了 client：{client}" in result.stderr
    assert _watch(result.stdout) == {"connects": 0, "clients": 1, "patched": 1}


@pytest.mark.parametrize("prelude", ["guard", "clean"])
@pytest.mark.parametrize(
    ("attempt", "counted"),
    [
        ("import anthropic\nanthropic.Anthropic(api_key='test-audience')\n", "clients"),
        ("import anthropic\nanthropic.AsyncAnthropic(api_key='test-audience')\n", "clients"),
        ("import socket\nsocket.create_connection(('127.0.0.1', 9), timeout=1)\n", "connects"),
        ("import socket\nsocket.getaddrinfo('localhost', 9)\n", "connects"),
    ],
    ids=["client", "async-client", "connect", "lookup"],
)
def test_attempts_are_counted_even_when_the_program_catches_them(
    tmp_path: Path, prelude: str, attempt: str, counted: str
) -> None:
    # 受測程式自己接住攔截丟的錯、繼續跑到正常結束：結束碼是 0，但嘗試次數還是記到了
    # （上面幾條斷言次數是 0，所以這種情況也抓得到）。
    body = "try:\n" + "".join(f"    {line}\n" for line in attempt.splitlines())
    body += "except RuntimeError:\n    pass\n"
    head = GUARD_PRELUDE if prelude == "guard" else CLEAN_PRELUDE
    result = subprocess.run(
        [sys.executable, "-I", "-c", head + body],
        capture_output=True,
        text=True,
        check=False,
        env=_clean_environment(),
        cwd=tmp_path,
        timeout=120,
    )

    assert result.returncode == 0, result.stderr[-2000:]
    watch = _watch(result.stdout)
    assert watch[counted] >= 1
    assert all(watch[name] == 0 for name in NO_TRIES if name != counted)


@pytest.mark.parametrize("case", ["第一道", "第二道", "第三道"])
def test_marker_path_does_not_start_when_a_guard_fails(tmp_path: Path, case: str) -> None:
    code, calls, output = _run_marker_path(tmp_path, case)

    assert code == 1, output[-2000:]
    assert len(bench.llm_library_events(output)) == 1
    assert _watch(output) == NO_TRIES
    assert "guards:bench" in calls
    assert "start" not in calls
    assert "設定錯誤，無法啟動" in output


def test_worker_main_still_checks_the_bench_guards() -> None:
    # 有標記的那條路跑的是同一個 main()：三道保護（含「不能有金鑰」）照舊在 main() 裡檢查，
    # 而且在開始接工作（asyncio.run(run_until_signal(...))）之前；用 AST 找真的呼叫，註解不算。
    tree = ast.parse(inspect.getsource(worker_main.main))
    main = tree.body[0]
    assert isinstance(main, ast.FunctionDef)
    guards = [
        node
        for node in ast.walk(main)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id == "bench_startup_problems"
    ]
    starts = [
        node
        for node in ast.walk(main)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id == "run_until_signal"
    ]
    assert len(guards) == 1
    assert len(starts) == 1
    assert guards[0].lineno < starts[0].lineno
    assert startup.bench_startup_problems.__module__ == "radar.entrypoints.startup"
    assert vars(worker_main)["bench_startup_problems"] is startup.bench_startup_problems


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
    # 放標記只在 `_restart` 裡、照它的參數；其他地方（例如回到一般狀態）一律明寫 False。
    marker_calls = [
        (f.name, ast.unparse(call))
        for f in functions
        for call in _calls_in(f, "set_llm_library_marker")
    ]
    assert ("_restart", "set_llm_library_marker(llm_library)") in marker_calls
    assert [c for c in marker_calls if c[0] == "_restart"] == [
        ("_restart", "set_llm_library_marker(llm_library)")
    ]
    others = [c for name, c in marker_calls if name != "_restart"]
    assert others
    assert all(c == "set_llm_library_marker(False)" for c in others), others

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
    # 最後一項讀的是最大的那一份（和沒載入的同一情境同一份 PDF）。
    run_function = _function(tree, "run")
    large = [
        ast.unparse(node.value)
        for node in ast.walk(run_function)
        if isinstance(node, ast.Assign) and [ast.unparse(t) for t in node.targets] == ["large"]
    ]
    assert large == ["pdfs['large-50mib']"]
    (library_call,) = _calls_in(plan.elts[-1], "measure_read_with_two_enqueues_llm_library")
    assert [ast.unparse(a) for a in library_call.args] == ["token", "*large"]
    plain = next(
        element
        for element in plan.elts
        if isinstance(element, ast.Tuple)
        and ast.unparse(element.elts[0]) == "'worker-read-50mib-with-two-enqueues'"
    )
    (plain_call,) = _calls_in(plain, "measure_read_with_two_enqueues")
    assert [ast.unparse(a) for a in plain_call.args] == ["token", "*large"]


def test_large_pdf_is_strictly_the_biggest_one_written(tmp_path: Path) -> None:
    # 最後一項（和沒載入的同一情境）讀的 large-50mib，是正式量測（scale 1）**寫出來**的幾份 PDF 裡
    # 最大的：比其他每一份都大（嚴格大於，並列不算）。量的是產出的檔案大小，不是輸入的 bytes。
    sizes: dict[str, int] = {}
    for kind in bench.pdf_kinds(1.0):
        path = tmp_path / f"{kind.name}.pdf"
        bench.write_pdf(path, kind)
        sizes[kind.name] = path.stat().st_size
        path.unlink()

    large = sizes.pop("large-50mib")
    assert sizes
    assert all(large > size for size in sizes.values()), (large, sizes)


def test_worker_start_event_is_what_the_worker_logs_before_taking_jobs() -> None:
    # 量測腳本判「這次啟動沒有載入」的正面證據（`WORKER_START_EVENT`）就是 worker 開始接工作之前
    # 記的那一行：run_until_signal 裡 `log.info(...)` 的第一個參數，而且在 build_worker 之前。
    tree = ast.parse(inspect.getsource(worker_main.run_until_signal))
    logged = [
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and ast.unparse(node.func) == "log.info"
        and node.args
        and isinstance(node.args[0], ast.Constant)
    ]
    assert [ast.literal_eval(node.args[0]) for node in logged] == [bench.WORKER_START_EVENT]
    builds = [
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.Call) and ast.unparse(node.func) == "build_worker"
    ]
    assert len(builds) == 1
    assert logged[0].lineno < builds[0].lineno


def test_preflight_puts_the_worker_back_to_normal_after_the_guards() -> None:
    # 上一次量到一半留下的標記（或還載入著的 worker 行程）在三道保護都過了之後、第一項（api 那兩項
    # 也要 worker 讀檔）之前收拾；量完最後一項也收拾。只有這兩處。
    tree = ast.parse(BENCH_MEASURE.read_text(encoding="utf-8"))
    body = [
        node
        for node in _function(tree, "preflight").body
        if not (isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant))
    ]
    last = body[-1]
    assert isinstance(last, ast.If)
    assert ast.unparse(last.test) == "worker_back_to_normal()"
    guard_loops = [
        index
        for index, node in enumerate(body)
        if isinstance(node, ast.For) and "'radar', 'bench', 'check'" in ast.unparse(node)
    ]
    assert guard_loops == [len(body) - 2]
    functions = [n for n in tree.body if isinstance(n, ast.FunctionDef)]
    users = sorted(f.name for f in functions if _calls_in(f, "worker_back_to_normal"))
    assert users == ["measure_read_with_two_enqueues_llm_library", "preflight"]
