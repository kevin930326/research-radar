"""量測環境的檔（Story 6.3、ADR-0079）：compose.bench.yaml、deploy/bench.sh、deploy/bench_measure.py
不指向開發或試用環境的任何東西；deploy/crontab 沒有一行指向量測環境；模型與向量服務的金鑰清單沒漏。

「開發資料庫量測前後完全一樣」做不了（不准連開發資料庫、不准跑 `-p radar`），改成這裡的靜態檢查：
量測環境沒有任何一項指向開發的資料庫、volume、物件儲存、埠，也不讀 `.env` 類的檔。
"""

import ast
import importlib.util
import re
import shlex
import subprocess
import sys
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import pytest
import yaml
from pydantic import SecretStr

from radar.config import env_name, load_auth_settings, load_settings
from radar.domain.auth_settings import Environment
from radar.domain.bench import (
    BENCH_OBJECT_PREFIX,
    MODEL_SERVICE_KEY_FIELDS,
    bench_settings_problems,
    database_name,
    is_bench_database_name,
)
from radar.domain.settings import Settings

ROOT = Path(__file__).resolve().parents[2]
BENCH_COMPOSE = ROOT / "compose.bench.yaml"
DEV_COMPOSE = ROOT / "compose.yaml"
TRIAL_COMPOSE = ROOT / "deploy" / "compose.trial.yaml"
BENCH_SH = ROOT / "deploy" / "bench.sh"
BENCH_MEASURE = ROOT / "deploy" / "bench_measure.py"
CRONTAB = ROOT / "deploy" / "crontab"
TRIAL_ENV_EXAMPLE = ROOT / "deploy" / "trial.env.example"
BOOTSTRAP = ROOT / "radar" / "entrypoints" / "bootstrap.py"

PROJECT = "radar-bench"
APP_SERVICES = ("api", "worker")
# 開發與試用環境的 Compose 專案名稱：compose.yaml 寫的 research-radar、Kevin 實際用的 `-p radar`、
# 試用主機的 radar-trial。
DEV_PROJECTS = ("radar", "research-radar", "radar-trial")
# 開發環境對主機開的埠（compose.yaml）：量測腳本不准連。
DEV_HOST_PORTS = (8000, 5432, 9000, 9001)
# 前綴之後不准再出現的 docker compose 參數（換專案、compose 檔、env 檔，或刪 volume）。
OVERRIDE_FLAGS = ("-p", "--project-name", "-f", "--file", "--env-file", "-v", "--volumes")
# 測試資料庫（radar-ci）對主機開的埠。
TEST_DB_PORT = 55432
# 量測腳本讀容器記憶體用的唯一一個主機路徑（唯讀）。
CGROUP_MOUNT = "/sys/fs/cgroup:/sys/fs/cgroup:ro"
DB_INIT_MOUNT = "./deploy/db-init:/docker-entrypoint-initdb.d:ro"


def _load(path: Path) -> dict[str, Any]:
    data: dict[str, Any] = yaml.safe_load(path.read_text(encoding="utf-8"))
    return data


def _services(path: Path = BENCH_COMPOSE) -> dict[str, dict[str, Any]]:
    services: dict[str, dict[str, Any]] = _load(path)["services"]
    return services


def _environment(service: dict[str, Any]) -> dict[str, str]:
    environment = service.get("environment") or {}
    assert isinstance(environment, dict), "environment 請用對照表寫法"
    for key, value in environment.items():
        # 沒有值的寫法（`KEY:`）會讓 compose 從執行它的 shell 帶同名的環境變數進來。
        assert value is not None, f"{key} 沒有值（會繼承主機的環境變數）"
    return {str(k): str(v) for k, v in environment.items()}


# compose 能從別處併入設定、或把服務名稱指到別的位址的寫法：量測環境一律不准。
FORBIDDEN_TOP_LEVEL = ("include", "secrets", "configs", "networks")
FORBIDDEN_SERVICE_KEYS = (
    "extends",
    "extra_hosts",
    "secrets",
    "configs",
    "env_file",
    "external_links",
    "links",
    "container_name",
    "networks",
    "dns",
    "volumes_from",
    "ipc",
    "pid",
    "userns_mode",
)


def _isolation_problems(data: dict[str, Any]) -> list[str]:
    """compose 檔裡讓量測環境碰到別的東西的寫法（空清單＝沒有）。"""
    problems = [f"頂層有 {key}" for key in FORBIDDEN_TOP_LEVEL if key in data]
    for name, service in data["services"].items():
        problems += [f"{name} 有 {key}" for key in FORBIDDEN_SERVICE_KEYS if key in service]
        if service.get("network_mode") not in (None, "none"):
            problems.append(f"{name} 的 network_mode 是 {service['network_mode']}")
        environment = service.get("environment")
        if isinstance(environment, list):
            problems.append(f"{name} 的 environment 用清單寫法（可能有沒有值的變數）")
        elif isinstance(environment, dict):
            problems += [f"{name} 的 {k} 沒有值" for k, v in environment.items() if v is None]
    return problems


def _host_ports(path: Path) -> set[int]:
    ports: set[int] = set()
    for service in _services(path).values():
        for port in service.get("ports", []):
            parts = str(port).split(":")
            ports.add(int(parts[-2]))
    return ports


def _volume_names(path: Path) -> set[str]:
    return set((_load(path).get("volumes") or {}).keys())


# --- compose.bench.yaml ------------------------------------------------------------------------


def test_own_project_name() -> None:
    assert _load(BENCH_COMPOSE)["name"] == PROJECT
    assert _load(DEV_COMPOSE)["name"] != PROJECT
    assert _load(TRIAL_COMPOSE)["name"] != PROJECT


def test_own_services_and_sampler_only_on_demand() -> None:
    services = _services()

    assert set(services) == {"db", "rustfs", "api", "worker", "sampler"}
    for name, service in services.items():
        assert ("profiles" in service) == (name == "sampler"), name
    assert services["sampler"]["profiles"] == ["measure"]
    # 名稱由專案決定（不和別的專案撞）；不用主機或別的容器的網路；不從別處併入設定。
    assert _isolation_problems(_load(BENCH_COMPOSE)) == []


@pytest.mark.parametrize(
    "broken",
    [
        {"include": ["compose.yaml"]},
        {"services": {"api": {"extends": {"file": "compose.yaml", "service": "api"}}}},
        {"services": {"api": {"extra_hosts": ["db:host-gateway"]}}},
        {"services": {"api": {"network_mode": "host"}}},
        {"services": {"api": {"environment": {"RADAR_ANTHROPIC_API_KEY": None}}}},
        {"services": {"api": {"environment": ["RADAR_ANTHROPIC_API_KEY"]}}},
        {"services": {"worker": {"env_file": [".env"]}}},
    ],
)
def test_isolation_check_catches_each_escape(broken: dict[str, Any]) -> None:
    # 守門本身抓得到：每一種寫法加進真的 compose.bench.yaml 都會被列出來。
    data = _load(BENCH_COMPOSE)
    for key, value in broken.items():
        if key == "services":
            for name, extra in value.items():
                data["services"][name] = {**data["services"][name], **extra}
        else:
            data[key] = value

    assert _isolation_problems(data)


def test_valueless_environment_variable_is_refused() -> None:
    with pytest.raises(AssertionError, match="沒有值"):
        _environment({"environment": {"RADAR_ANTHROPIC_API_KEY": None}})


def test_no_env_file_and_no_interpolation() -> None:
    raw = BENCH_COMPOSE.read_text(encoding="utf-8")
    code = "\n".join(line for line in raw.splitlines() if not line.lstrip().startswith("#"))

    for name, service in _services().items():
        assert "env_file" not in service, name
    assert ".env" not in code
    assert "${" not in raw
    assert not re.search(r"\$[A-Za-z_]", raw)


def test_volumes_are_its_own() -> None:
    volumes = _load(BENCH_COMPOSE)["volumes"]

    assert set(volumes) == {"bench-db-data", "bench-rustfs-data"}
    assert not set(volumes) & (_volume_names(DEV_COMPOSE) | _volume_names(TRIAL_COMPOSE))
    for name, config in volumes.items():
        # 沒有 external、沒有自訂名稱：實際的名稱一定是 radar-bench_<名稱>。
        assert not config, name
    allowed = {
        "db": ["bench-db-data:/var/lib/postgresql", DB_INIT_MOUNT],
        "rustfs": ["bench-rustfs-data:/data"],
        "api": [],
        "worker": [],
        "sampler": [CGROUP_MOUNT],
    }
    for name, service in _services().items():
        assert service.get("volumes", []) == allowed[name], name
        assert "volumes_from" not in service, name


def test_nothing_is_privileged_and_the_sampler_is_locked_down() -> None:
    for name, service in _services().items():
        assert not service.get("privileged", False), name
        assert "cap_add" not in service, name
        assert ("cgroup" in service) == (name == "sampler"), name
    sampler = _services()["sampler"]
    assert sampler["cgroup"] == "host"  # 看得到別的容器的 cgroup（唯讀掛載）
    assert sampler["network_mode"] == "none"
    assert sampler["cap_drop"] == ["ALL"]
    assert sampler["security_opt"] == ["no-new-privileges:true"]
    assert sampler["read_only"] is True
    assert "ports" not in sampler
    assert "environment" not in sampler


def test_db_and_api_have_health_checks() -> None:
    # bench.sh 的 up --wait 與量測腳本靠這兩個健康檢查
    # （worker 沒有，由 bench.sh 另外跑 radar bench check）。
    for name in ("db", "api"):
        assert _services()[name]["healthcheck"]["test"], name


def test_database_is_bench_and_inside_its_own_project() -> None:
    for name in APP_SERVICES:
        url = _environment(_services()[name])["DATABASE_URL"]
        parts = urlsplit(url)
        assert parts.hostname == "db", name  # radar-bench 自己的 db 服務
        assert parts.port == 5432, name
        assert parts.username == "radar_app", name
        assert parts.password is None, name
        db_name = database_name(url)
        assert is_bench_database_name(db_name), name
        assert db_name == "radar_bench", name
    assert "ports" not in _services()["db"]  # 量測資料庫不對主機開埠


def test_object_store_is_its_own_rustfs_under_bench_prefix() -> None:
    keys = (
        "RADAR_OBJECT_STORE_ENDPOINT_URL",
        "RADAR_OBJECT_STORE_REGION",
        "RADAR_OBJECT_STORE_BUCKET",
        "RADAR_OBJECT_STORE_PREFIX",
    )
    targets = set()
    for name in APP_SERVICES:
        environment = _environment(_services()[name])
        assert urlsplit(environment["RADAR_OBJECT_STORE_ENDPOINT_URL"]).hostname == "rustfs", name
        assert environment["RADAR_OBJECT_STORE_PREFIX"] == BENCH_OBJECT_PREFIX, name
        assert environment["RADAR_OBJECT_STORE_BUCKET"] == "radar-bench", name
        targets.add(tuple(environment[key] for key in keys))
    assert len(targets) == 1  # api 與 worker 用同一個端點、區域、bucket、前綴
    assert "ports" not in _services()["rustfs"]


def test_ports_bind_localhost_and_do_not_collide() -> None:
    bench_ports = _host_ports(BENCH_COMPOSE)

    for service in _services().values():
        for port in service.get("ports", []):
            assert str(port).startswith("127.0.0.1:"), port
    assert bench_ports == {18000}
    assert not bench_ports & _host_ports(DEV_COMPOSE)
    assert not bench_ports & _host_ports(TRIAL_COMPOSE)
    assert not bench_ports & set(DEV_HOST_PORTS)
    assert TEST_DB_PORT not in bench_ports


@pytest.mark.parametrize("name", APP_SERVICES)
def test_bench_environment_and_production_memory_limits(name: str) -> None:
    service = _services()[name]

    assert _environment(service)["RADAR_ENVIRONMENT"] == Environment.BENCH.value
    assert service["mem_limit"] == {"api": "300m", "worker": "450m"}[name]
    assert service["mem_limit"] == _services(DEV_COMPOSE)[name]["mem_limit"]
    assert service["mem_limit"] == _services(TRIAL_COMPOSE)[name]["mem_limit"]


def test_measure_script_expects_the_bench_memory_limits() -> None:
    # 量測腳本寫死要核對的上限：compose 改了、腳本沒改，量測開始才會停下，所以在這裡先擋。
    assigned = [
        node.value
        for node in _measure_tree().body
        if isinstance(node, ast.Assign) and ast.unparse(node.targets[0]) == "EXPECTED_LIMIT_BYTES"
    ]
    assert len(assigned) == 1

    limits = {name: _services()[name]["mem_limit"].removesuffix("m") for name in APP_SERVICES}
    expected = ", ".join(f"'{name}': {limits[name]} * MIB" for name in ("api", "worker"))
    assert ast.unparse(assigned[0]) == f"{{{expected}}}"


@pytest.mark.parametrize("name", APP_SERVICES)
def test_no_model_or_vector_keys_passed(name: str) -> None:
    environment = _environment(_services()[name])

    for field in MODEL_SERVICE_KEY_FIELDS:
        assert env_name(field) not in environment
    assert "RADAR_FAKE_LOGIN" not in environment
    assert "RADAR_MIGRATION_DATABASE_URL" not in environment


@pytest.mark.parametrize("name", APP_SERVICES)
def test_compose_values_pass_the_settings_guards(name: str) -> None:
    # compose 寫的值本身就過得了第一、三道保護（設定讀得進來、沒有問題）。
    environment = _environment(_services()[name])
    settings = load_settings(environment)

    assert bench_settings_problems(settings, env_name) == []
    auth = load_auth_settings(environment)
    assert auth.environment is Environment.BENCH
    assert not auth.fake_login


def test_test_credentials_look_like_test_values() -> None:
    # RustFS 帳密是固定的本機測試值：低熵、看得出是測試（不像金鑰，gitleaks 不會誤報）。
    rustfs = _environment(_services()["rustfs"])
    for name in APP_SERVICES:
        environment = _environment(_services()[name])
        assert environment["RADAR_OBJECT_STORE_ACCESS_KEY_ID"] == rustfs["RUSTFS_ACCESS_KEY"]
        assert environment["RADAR_OBJECT_STORE_SECRET_ACCESS_KEY"] == rustfs["RUSTFS_SECRET_KEY"]
    for value in (rustfs["RUSTFS_ACCESS_KEY"], rustfs["RUSTFS_SECRET_KEY"]):
        assert re.fullmatch(r"bench-[a-z-]+", value), value


# --- deploy/bench.sh -------------------------------------------------------------------------


def _without_comments(text: str) -> str:
    """拿掉整行的註解（行內的 `#` 可能在字串裡，不動）。"""
    return "\n".join(line for line in text.splitlines() if not line.lstrip().startswith("#"))


def test_bench_sh_parses_and_is_executable() -> None:
    result = subprocess.run(["bash", "-n", str(BENCH_SH)], capture_output=True, check=False)

    assert result.returncode == 0, result.stderr.decode()
    assert BENCH_SH.stat().st_mode & 0o111
    assert BENCH_MEASURE.stat().st_mode & 0o111


def test_bench_sh_only_uses_the_bench_project() -> None:
    code = _without_comments(BENCH_SH.read_text(encoding="utf-8"))
    docker_lines = [line for line in code.splitlines() if re.search(r"\bdocker\s", line)]

    # 只有一個地方叫 docker：bench_compose，固定帶專案名稱、compose 檔與空的 env 檔。
    assert docker_lines == [
        '  docker compose --env-file /dev/null -p "$PROJECT" -f "$COMPOSE_FILE" "$@"'
    ]
    assert re.search(r"^PROJECT=radar-bench$", code, re.M)
    assert re.search(r'^COMPOSE_FILE="\$ROOT/compose\.bench\.yaml"$', code, re.M)
    for project in DEV_PROJECTS:
        assert not re.search(rf"(-p|--project-name)[ =]?{project}\b(?!-)", code), project
    assert "COMPOSE_PROJECT_NAME" not in code
    assert "radar-trial" not in code


def test_bench_sh_never_deletes_volumes_or_prunes() -> None:
    code = _without_comments(BENCH_SH.read_text(encoding="utf-8"))

    for forbidden in (
        r"\bdown\b[^\n]*\s-v\b",
        r"--volumes\b",
        r"\bprune\b",
        r"\bvolume\s+(rm|remove)\b",
        r"\brm\b[^\n]*\s-[A-Za-z]*v[A-Za-z]*(\s|$)",
    ):
        assert re.search(forbidden, code) is None, forbidden


FAKE_DOCKER = """#!/usr/bin/env bash
args="$*"
printf '%s\\n' "${args//$'\\n'/ }" >> "$FAKE_LOG"
exit 0
"""


@pytest.mark.parametrize("action", ["up", "down"])
def test_bench_sh_every_docker_call_targets_radar_bench(tmp_path: Path, action: str) -> None:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "docker").write_text(FAKE_DOCKER, encoding="utf-8")
    (bin_dir / "docker").chmod(0o755)
    log = tmp_path / "docker.log"
    log.write_text("", encoding="utf-8")

    result = subprocess.run(
        ["bash", str(BENCH_SH), action],
        capture_output=True,
        text=True,
        env={"PATH": f"{bin_dir}:/usr/bin:/bin", "FAKE_LOG": str(log), "HOME": str(tmp_path)},
        check=False,
    )

    assert result.returncode == 0, result.stderr
    calls = log.read_text(encoding="utf-8").splitlines()
    assert calls
    prefix = f"compose --env-file /dev/null -p {PROJECT} -f {BENCH_COMPOSE} "
    for call in calls:
        assert call.startswith(prefix), call
        assert _override_flags(call[len(prefix) :]) == [], call
    if action == "down":
        # 連 sampler 一起停、清掉孤兒容器；不帶 -v：volume 留著。
        assert calls == [prefix + "--profile measure down --remove-orphans"]
    else:
        migrate = [call for call in calls if call.endswith("api radar migrate")]
        assert len(migrate) == 1
        assert (
            "RADAR_MIGRATION_DATABASE_URL=postgresql://radar_owner@db:5432/radar_bench"
            in (migrate[0])
        )
        assert calls[-3:] == [
            prefix + "up --detach --wait api worker",
            prefix + "exec -T api radar bench check",
            prefix + "exec -T worker radar bench check",
        ]


COMPOSE_SUBCOMMANDS = frozenset(
    {"build", "up", "down", "exec", "run", "ps", "logs", "restart", "kill", "rm", "stop", "start"}
)


def _override_flags(arguments: str) -> list[str]:
    """前綴之後的參數裡，換專案、compose 檔、env 檔或刪 volume 的那些（含 `-pX`、`--file=X`）。"""
    tokens = shlex.split(arguments, posix=True)
    index = next((i for i, token in enumerate(tokens) if token in COMPOSE_SUBCOMMANDS), len(tokens))
    # compose 自己的參數：子指令之前的全部；不跑別的程式的子指令（down、up…）連它後面的也算。
    # exec／run 的服務名稱之後是容器裡的指令（例如 psql 的 --file），不算。
    checked = tokens[:index]
    if index < len(tokens) and tokens[index] not in {"exec", "run"}:
        checked += tokens[index + 1 :]
    found = []
    for token in checked:
        for flag in OVERRIDE_FLAGS:
            exact = token == flag
            joined = flag.startswith("--") and token.startswith(flag + "=")
            short = len(flag) == 2 and token.startswith(flag) and not token.startswith("--")
            if exact or joined or short:
                found.append(token)
    return found


@pytest.mark.parametrize(
    "arguments",
    ["-p radar down", "-pradar down", "down -v", "--file=compose.yaml up", "--env-file .env up"],
)
def test_override_flag_check_catches_overrides(arguments: str) -> None:
    assert _override_flags(arguments)


@pytest.mark.parametrize("variable", ["DOCKER_HOST", "DOCKER_CONTEXT"])
def test_bench_sh_refuses_remote_docker(tmp_path: Path, variable: str) -> None:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "docker").write_text(FAKE_DOCKER, encoding="utf-8")
    (bin_dir / "docker").chmod(0o755)
    log = tmp_path / "docker.log"
    log.write_text("", encoding="utf-8")

    result = subprocess.run(
        ["bash", str(BENCH_SH), "down"],
        capture_output=True,
        text=True,
        env={
            "PATH": f"{bin_dir}:/usr/bin:/bin",
            "FAKE_LOG": str(log),
            "HOME": str(tmp_path),
            variable: "tcp://203.0.113.9:2375",
        },
        check=False,
    )

    assert result.returncode == 1
    assert log.read_text(encoding="utf-8") == ""  # 一個 docker 指令都沒跑


FAILING_DOCKER = """#!/usr/bin/env bash
args="$*"
printf '%s\\n' "${args//$'\\n'/ }" >> "$FAKE_LOG"
exit 1
"""


def _run_bench_sh(
    tmp_path: Path, action: str, fake: str, extra_env: dict[str, str] | None = None
) -> tuple[subprocess.CompletedProcess[str], list[str]]:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(exist_ok=True)
    (bin_dir / "docker").write_text(fake, encoding="utf-8")
    (bin_dir / "docker").chmod(0o755)
    log = tmp_path / "docker.log"
    log.write_text("", encoding="utf-8")
    result = subprocess.run(
        ["bash", str(BENCH_SH), action],
        capture_output=True,
        text=True,
        cwd=tmp_path,  # 不在 repo 根目錄也一樣
        env={
            "PATH": f"{bin_dir}:/usr/bin:/bin",
            "FAKE_LOG": str(log),
            "HOME": str(tmp_path),
            **(extra_env or {}),
        },
        check=False,
    )
    return result, log.read_text(encoding="utf-8").splitlines()


def test_bench_sh_stops_at_the_first_failing_step(tmp_path: Path) -> None:
    result, calls = _run_bench_sh(tmp_path, "up", FAILING_DOCKER)

    assert result.returncode != 0
    assert len(calls) == 1  # 第一步（建映像）失敗就停，不往下遷移、不起服務
    assert "停在「建映像」" in result.stderr


def test_bench_sh_ignores_compose_variables_from_the_shell(tmp_path: Path) -> None:
    # 執行的 shell 設了指到開發環境的 COMPOSE_*：每一次呼叫仍然明確帶 -p、-f、--env-file。
    clean, clean_calls = _run_bench_sh(tmp_path, "up", FAKE_DOCKER)
    dirty, dirty_calls = _run_bench_sh(
        tmp_path,
        "up",
        FAKE_DOCKER,
        {
            "COMPOSE_PROJECT_NAME": "radar",
            "COMPOSE_FILE": str(DEV_COMPOSE),
            "COMPOSE_PROFILES": "x",
        },
    )

    assert clean.returncode == dirty.returncode == 0
    assert dirty_calls == clean_calls


def test_bench_sh_bucket_script_parses() -> None:
    text = BENCH_SH.read_text(encoding="utf-8")
    match = re.search(r"^CREATE_BUCKET_PY='\n(.*?)^'$", text, re.M | re.S)
    assert match is not None
    tree = ast.parse(match.group(1))
    source = ast.unparse(tree)
    assert "RADAR_OBJECT_STORE_BUCKET" in source
    assert "BucketAlreadyOwnedByYou" in source


def test_bench_sh_rejects_other_actions() -> None:
    result = subprocess.run(["bash", str(BENCH_SH), "rm"], capture_output=True, check=False)

    assert result.returncode == 2


# --- deploy/bench_measure.py ------------------------------------------------------------------


def _measure_tree() -> ast.Module:
    return ast.parse(BENCH_MEASURE.read_text(encoding="utf-8"))


def _assigned_tuple(tree: ast.Module, name: str) -> list[str]:
    node = next(
        node.value
        for node in tree.body
        if isinstance(node, ast.AnnAssign)
        and isinstance(node.target, ast.Name)
        and node.target.id == name
    )
    assert isinstance(node, ast.Tuple)
    return [ast.unparse(element) for element in node.elts]


def _function(tree: ast.Module, name: str) -> ast.FunctionDef:
    return next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == name)


DOCKER_PREFIXES = ("COMPOSE", "DOCKER_INSPECT")


def test_measure_script_docker_prefixes_are_radar_bench_only() -> None:
    tree = _measure_tree()
    docker = [
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.Constant) and isinstance(node.value, str) and node.value == "docker"
    ]
    assert len(docker) == 2  # COMPOSE 與 DOCKER_INSPECT 開頭各一個
    assert _assigned_tuple(tree, "COMPOSE") == [
        "'docker'",
        "'compose'",
        "'--env-file'",
        "'/dev/null'",
        "'-p'",
        "PROJECT",
        "'-f'",
        "str(COMPOSE_FILE)",
    ]
    inspect = _assigned_tuple(tree, "DOCKER_INSPECT")
    assert inspect[:3] == ["'docker'", "'inspect'", "'--format'"]  # 一定帶 --format
    source = BENCH_MEASURE.read_text(encoding="utf-8")
    assert re.search(r'^PROJECT = "radar-bench"$', source, re.M)
    assert re.search(r'^COMPOSE_FILE = ROOT / "compose\.bench\.yaml"$', source, re.M)
    assert 'API_BASE = "http://127.0.0.1:18000"' in source
    # "radar" 本身是指令名稱（`radar bench check`），只看另外兩個專案名稱。
    for project in DEV_PROJECTS[1:]:
        assert f'"{project}"' not in source, project


def _subprocess_calls(tree: ast.AST) -> list[ast.Call]:
    return [
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and isinstance(node.func.value, ast.Name)
        and node.func.value.id == "subprocess"
        and node.func.attr in {"run", "Popen", "call", "check_call", "check_output"}
    ]


def _docker_call_problems(tree: ast.AST) -> list[str]:
    """量測腳本裡每一個開子行程的呼叫：命令是清單、開頭是 `*COMPOSE` 或 `*DOCKER_INSPECT_LABELS`、
    沒有 shell=True；`compose(...)` 的參數裡沒有換專案或 compose 檔的旗標；沒有指到開發埠的位址。"""
    problems: list[str] = []
    for call in _subprocess_calls(tree):
        line = call.lineno
        if any(k.arg == "shell" for k in call.keywords):
            problems.append(f"{line}: 用了 shell=")
        command = call.args[0] if call.args else None
        if not (
            isinstance(command, ast.List)
            and command.elts
            and isinstance(command.elts[0], ast.Starred)
            and isinstance(command.elts[0].value, ast.Name)
            and command.elts[0].value.id in DOCKER_PREFIXES
        ):
            problems.append(f"{line}: 命令開頭不是 *COMPOSE／*DOCKER_INSPECT")
            continue
        for element in command.elts[1:]:
            if isinstance(element, ast.Constant) and element.value in OVERRIDE_FLAGS:
                problems.append(f"{line}: 前綴之後又帶 {element.value}")
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id == "compose"
        ):
            for argument in node.args:
                if isinstance(argument, ast.Constant) and argument.value in OVERRIDE_FLAGS:
                    problems.append(f"{node.lineno}: compose() 帶 {argument.value}")
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            for port in DEV_HOST_PORTS:
                if re.search(rf"(127\.0\.0\.1|localhost):{port}\b", node.value):
                    problems.append(f"{node.lineno}: 指到開發的埠 {port}")
    return problems + _other_process_problems(tree) + _loose_flag_problems(tree)


# 開子行程的其他寫法（不經 `subprocess.<函式>` 的屬性寫法，上面的檢查看不到）：一律不准。
OS_PROCESS_CALLS = frozenset({"system", "popen", "fork", "forkpty"})
OS_PROCESS_PREFIXES = ("exec", "spawn", "posix_spawn")
PROCESS_MODULES = frozenset({"pty", "asyncio", "multiprocessing", "concurrent"})


def _is_os_process_name(name: str) -> bool:
    return name in OS_PROCESS_CALLS or name.startswith(OS_PROCESS_PREFIXES)


def _other_process_problems(tree: ast.AST) -> list[str]:
    """`from subprocess import …`、`import subprocess as …`、`os.system`／`os.exec*`／`os.spawn*`、
    `pty`／`asyncio` 這類開子行程的寫法（Opus L5）。"""
    problems: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            module = (node.module or "").split(".")[0]
            if module == "subprocess":
                problems.append(f"{node.lineno}: from subprocess import（要用 subprocess.<函式>）")
            if module == "os" and any(_is_os_process_name(a.name) for a in node.names):
                problems.append(f"{node.lineno}: 從 os 匯入開子行程的函式")
            if module in PROCESS_MODULES:
                problems.append(f"{node.lineno}: 匯入 {module}")
        elif isinstance(node, ast.Import):
            for alias in node.names:
                top = alias.name.split(".")[0]
                if top == "subprocess" and alias.asname:
                    problems.append(f"{node.lineno}: import subprocess as {alias.asname}")
                if top in PROCESS_MODULES:
                    problems.append(f"{node.lineno}: 匯入 {top}")
        elif (
            isinstance(node, ast.Attribute)
            and isinstance(node.value, ast.Name)
            and node.value.id == "os"
            and _is_os_process_name(node.attr)
        ):
            problems.append(f"{node.lineno}: os.{node.attr}")
    return problems


def _compose_prefix_constants(tree: ast.AST) -> set[int]:
    """`COMPOSE = (...)` 那一段裡的常數（id）：只有那裡准出現 `-p`、`-f`、`--env-file`。"""
    allowed: set[int] = set()
    for node in ast.walk(tree):
        targets: list[ast.expr]
        if isinstance(node, ast.AnnAssign):
            targets, value = [node.target], node.value
        elif isinstance(node, ast.Assign):
            targets, value = list(node.targets), node.value
        else:
            continue
        if value is not None and any(
            isinstance(t, ast.Name) and t.id == "COMPOSE" for t in targets
        ):
            allowed |= {id(n) for n in ast.walk(value)}
    return allowed


def _loose_flag_problems(tree: ast.AST) -> list[str]:
    """`COMPOSE` 以外的地方出現換專案、compose 檔、env 檔或刪 volume 的旗標字串（例如先放進變數再
    帶給 `compose()`；Opus L5）。"""
    allowed = _compose_prefix_constants(tree)
    return [
        f"{node.lineno}: COMPOSE 以外出現 {node.value}"
        for node in ast.walk(tree)
        if isinstance(node, ast.Constant)
        and isinstance(node.value, str)
        and id(node) not in allowed
        and _override_flags(node.value if node.value.startswith("-") else "")
    ]


def test_measure_script_only_runs_radar_bench_docker_commands() -> None:
    assert _subprocess_calls(_measure_tree())  # 掃得到（寫法改了這裡先紅）
    assert _docker_call_problems(_measure_tree()) == []


@pytest.mark.parametrize(
    "snippet",
    [
        'subprocess.run(["docker", "compose", "-p", "radar", "ps"])',
        'subprocess.run("docker compose -p radar ps", shell=True)',
        'subprocess.run([*COMPOSE, "-p", "radar", "ps"])',
        'compose("-f", "compose.yaml", "ps")',
        'API = "http://127.0.0.1:8000"',
        # Opus L5：換一種寫法開子行程、或先把旗標放進變數。
        'from subprocess import run\nrun(["docker", "compose", "ps"])',
        'import subprocess as sp\nsp.run(["docker", "compose", "ps"])',
        'import os\nos.system("docker compose ps")',
        'import os\nos.execvp("docker", ["docker", "compose", "ps"])',
        "from os import posix_spawn",
        "import asyncio",
        'FLAG = "-p"\ncompose(FLAG, "radar", "ps")',
        'ARGS = ["--file=compose.yaml"]\ncompose(*ARGS, "ps")',
    ],
)
def test_measure_script_check_catches_escapes(snippet: str) -> None:
    assert _docker_call_problems(ast.parse(snippet))


# 量測腳本在主機上用 `python3` 跑（不是專案的 3.14）：這台 Mac 的是 3.12。
HOST_PYTHON = (3, 12)


def test_measure_script_parses_on_the_host_python() -> None:
    # ruff format 會照專案的 3.14 把 `except (A, B):` 改成 3.14 才有的寫法（2026-12-10 試跑踩到）。
    ast.parse(BENCH_MEASURE.read_text(encoding="utf-8"), feature_version=HOST_PYTHON)
    with pytest.raises(SyntaxError):
        ast.parse("try:\n    pass\nexcept A, B:\n    pass\n", feature_version=HOST_PYTHON)


def test_measure_shell_scripts_parse() -> None:
    # worker 容器裡跑的 watcher 與本機暫存列舉（`sh -c`）：語法錯誤時試跑才會發現，這裡先擋。
    spec = importlib.util.spec_from_file_location("bench_measure_shell_check", BENCH_MEASURE)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module  # dataclass 要從 sys.modules 找到模組
    spec.loader.exec_module(module)
    for name in ("WATCH_SH", "LOCAL_WORK_SH"):
        script = getattr(module, name)
        assert isinstance(script, str)
        assert script.strip()
        result = subprocess.run(["sh", "-n", "-c", script], capture_output=True, check=False)
        assert result.returncode == 0, (name, result.stderr)


def test_measure_script_checks_guards_before_anything_else() -> None:
    tree = _measure_tree()
    run_body = _function(tree, "run").body
    first = run_body[0]
    # run() 的第一句就是 preflight()；session、PDF、量測都在它之後。
    assert isinstance(first, ast.Expr)
    assert ast.unparse(first) == "preflight()"
    later = ast.unparse(ast.Module(body=run_body[1:], type_ignores=[]))
    assert "bench_session()" in later
    assert "preflight" not in later
    # preflight() 在 api、worker 兩個容器裡都跑 `radar bench check`，退出碼不是 0 就丟錯。
    preflight = _function(tree, "preflight")
    loops = [
        node
        for node in ast.walk(preflight)
        if isinstance(node, ast.For) and ast.unparse(node.iter) == "('api', 'worker')"
    ]
    checks = [
        loop
        for loop in loops
        if any(
            ast.unparse(call.args[0])
            == "[*COMPOSE, 'exec', '-T', service, 'radar', 'bench', 'check']"
            for call in _subprocess_calls(loop)
        )
    ]
    assert len(checks) == 1
    raises = [
        node
        for node in ast.walk(checks[0])
        if isinstance(node, ast.If) and "returncode != 0" in ast.unparse(node.test)
    ]
    assert raises
    assert any(isinstance(n, ast.Raise) for n in ast.walk(raises[0]))
    # 也檢查設了 DOCKER_HOST／DOCKER_CONTEXT 就停、核對容器的 compose 標籤。
    preflight_source = ast.unparse(preflight)
    assert "DOCKER_TARGET_VARIABLES" in preflight_source
    assert "container_info" in preflight_source
    imported = {
        alias.name.split(".")[0]
        for node in ast.walk(tree)
        if isinstance(node, ast.Import)
        for alias in node.names
    } | {
        (node.module or "").split(".")[0]
        for node in ast.walk(tree)
        if isinstance(node, ast.ImportFrom)
    }
    assert "radar" not in imported  # 主機上跑，不讀 radar 的設定


# --- deploy/crontab ---------------------------------------------------------------------------


def _cron_commands() -> list[str]:
    return [
        line
        for line in CRONTAB.read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.lstrip().startswith("#")
    ]


def test_crontab_never_mentions_the_bench_environment() -> None:
    text = CRONTAB.read_text(encoding="utf-8")

    assert "radar-bench" not in text
    assert "compose.bench" not in text
    assert "bench" not in text


def test_every_cron_line_targets_the_trial_deploy_directory_only() -> None:
    # 守住現況：每一行都用 --project-directory /opt/research-radar（試用主機的部署目錄，那裡的
    # compose.yaml 是 compose.trial.yaml，專案名 radar-trial），
    # 而且沒有別的方法換專案或 compose 檔。
    commands = _cron_commands()

    assert commands
    for line in commands:
        assert line.count("docker compose") == 1, line
        assert "docker compose --project-directory /opt/research-radar exec " in line, line
        tokens = shlex.split(line)
        assert tokens.count("docker") == 1, line  # 同一行沒有第二個 docker 指令
        assert not any(token.startswith("COMPOSE_") for token in tokens), line
        docker = tokens.index("docker")
        subcommand = tokens.index("exec", docker)
        assert _override_flags(" ".join(tokens[docker + 2 : subcommand])) == [], line
        for override in ("--project-name", "--file", "COMPOSE_", "--env-file"):
            assert override not in line, (override, line)
    assert _load(TRIAL_COMPOSE)["name"] == "radar-trial"
    # 主機的 .env 只有映像標籤（release.sh 寫）；範本也沒有能換專案名稱的變數。
    assert "COMPOSE_" not in TRIAL_ENV_EXAMPLE.read_text(encoding="utf-8")


# --- 模型與向量服務的金鑰清單 -----------------------------------------------------------------

# Settings 裡不是模型或向量服務金鑰的秘密欄位（要說得出為什麼）。新加秘密欄位時，歸到這裡或
# `MODEL_SERVICE_KEY_FIELDS` 其中一邊，這個測試才會過。
OTHER_SECRET_FIELDS = {
    "database_url": "量測環境自己的資料庫（第一道保護檢查名稱）",
    "openalex_api_key": "論文資料來源，不是模型或向量服務（6.12 的量測要查 OpenAlex）",
    "object_store_access_key_id": "物件儲存（量測環境是自己的 RustFS）",
    "object_store_secret_access_key": "物件儲存（量測環境是自己的 RustFS）",
    "demo_object_store_access_key_id": "公開站的儲存空間（示範站發佈預設關，量測環境不開）",
    "demo_object_store_secret_access_key": "公開站的儲存空間（示範站發佈預設關，量測環境不開）",
    "heartbeat_url_sweep": "監看服務的心跳網址，不是模型或向量服務",
    "heartbeat_url_weekly_update": "監看服務的心跳網址",
    "heartbeat_url_poll_batches": "監看服務的心跳網址",
    "heartbeat_url_backup": "監看服務的心跳網址",
    "heartbeat_url_purge_tmp": "監看服務的心跳網址",
    "heartbeat_url_demo_export": "監看服務的心跳網址",
}
# 名字看起來像金鑰、但不是秘密的欄位（逐欄寫理由；不准用前綴整批放過）。
NOT_SECRET_KEYISH_FIELDS = {
    "anthropic_timeout": "逾時秒數",
    "anthropic_attempts": "嘗試次數",
    "anthropic_retry_wait_initial": "重試等待秒數",
    "anthropic_retry_wait_max": "重試等待秒數",
    "anthropic_retry_wait_jitter": "重試等待秒數",
    "anthropic_retry_after_max": "重試等待秒數",
    "anthropic_deadline": "總時限秒數",
    "object_store_endpoint_url": "物件儲存的端點（量測環境是自己的 RustFS）",
    "object_store_region": "物件儲存的區域",
    "object_store_bucket": "物件儲存的 bucket（量測環境要以 -bench 結尾）",
    "object_store_timeout": "逾時秒數",
    "object_store_attempts": "嘗試次數",
    "object_store_retry_wait_initial": "重試等待秒數",
    "object_store_retry_wait_max": "重試等待秒數",
    "object_store_retry_wait_jitter": "重試等待秒數",
    "object_store_retry_after_max": "重試等待秒數",
    "object_store_prefix": "物件儲存的前綴（量測環境要是 bench/）",
    "demo_object_store_endpoint_url": "公開站的儲存空間的端點（示範站發佈預設關）",
    "demo_object_store_region": "公開站的儲存空間的區域",
    "demo_object_store_bucket": "公開站的 bucket",
    "backup_age_recipient": "備份加密的公鑰（公開的，不是秘密）",
}
# 名字看得出是金鑰或供應商的（例如之後有人忘了用 SecretStr）。
_KEYISH = re.compile(
    r"key|token|secret|password|account_id|anthropic|cloudflare|openai|voyage|embedding|cohere"
    r"|gemini|mistral|recipient|url"
)


def _is_secret(model: type[Any], field: str) -> bool:
    annotation = model.model_fields[field].annotation
    return "SecretStr" in str(annotation) or annotation is SecretStr


def _unclassified_secret_fields(model: type[Any]) -> list[str]:
    """`SecretStr` 欄位與名字像金鑰的欄位裡，三份清單都沒列到的（逐欄，沒有前綴例外）。"""
    classified = (
        set(MODEL_SERVICE_KEY_FIELDS) | set(OTHER_SECRET_FIELDS) | set(NOT_SECRET_KEYISH_FIELDS)
    )
    return [
        field
        for field in model.model_fields
        if (_is_secret(model, field) or _KEYISH.search(field)) and field not in classified
    ]


def test_every_secret_setting_is_classified() -> None:
    assert _unclassified_secret_fields(Settings) == []
    assert set(MODEL_SERVICE_KEY_FIELDS) <= set(Settings.model_fields)
    assert set(OTHER_SECRET_FIELDS) <= set(Settings.model_fields)
    assert set(NOT_SECRET_KEYISH_FIELDS) <= set(Settings.model_fields)
    for field in MODEL_SERVICE_KEY_FIELDS:
        assert _is_secret(Settings, field), field
    for field in NOT_SECRET_KEYISH_FIELDS:
        assert not _is_secret(Settings, field), field


class _SettingsWithPlainKey(Settings):
    # 有人新增了一個普通字串的金鑰（沒用 SecretStr、沒歸類）。
    voyage_api_key: str | None = None


class _SettingsWithAnthropicSecret(Settings):
    anthropic_admin_token: SecretStr | None = None


@pytest.mark.parametrize(
    ("model", "field"),
    [
        (_SettingsWithPlainKey, "voyage_api_key"),
        (_SettingsWithAnthropicSecret, "anthropic_admin_token"),
    ],
)
def test_new_unclassified_key_is_caught(model: type[Any], field: str) -> None:
    assert _unclassified_secret_fields(model) == [field]


def _bootstrap_functions() -> dict[str, ast.FunctionDef]:
    tree = ast.parse(BOOTSTRAP.read_text(encoding="utf-8"))
    return {n.name: n for n in tree.body if isinstance(n, ast.FunctionDef)}


def _settings_fields_read_by(function: str) -> set[str]:
    """這個函式（連同它呼叫的 bootstrap 裡的函式）從 `settings.` 讀的 Settings 欄位。"""
    functions = _bootstrap_functions()
    seen: set[str] = set()
    pending = [function]
    fields: set[str] = set()
    while pending:
        name = pending.pop()
        if name in seen or name not in functions:
            continue
        seen.add(name)
        for node in ast.walk(functions[name]):
            if (
                isinstance(node, ast.Attribute)
                and isinstance(node.value, ast.Name)
                and node.attr in Settings.model_fields
            ):
                fields.add(node.attr)
            elif isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
                pending.append(node.func.id)
    return fields


MODEL_PROVIDER_BUILDERS = re.compile(r"build_\w*(llm|embedding|translation|model|vector)\w*")


def test_model_and_vector_builders_are_found() -> None:
    found = {name for name in _bootstrap_functions() if MODEL_PROVIDER_BUILDERS.fullmatch(name)}

    # 已知的三個一定掃得到（改名時這裡先紅）；新加的 build_*llm*／*embedding* 也會被下一條檢查。
    assert {
        "build_llm_provider",
        "build_query_translation_provider",
        "build_embedding_provider",
    } <= found


@pytest.mark.parametrize(
    "function",
    sorted(name for name in _bootstrap_functions() if MODEL_PROVIDER_BUILDERS.fullmatch(name)),
)
def test_keys_read_by_model_and_vector_providers_are_listed(function: str) -> None:
    read = _settings_fields_read_by(function)
    secrets = {
        field
        for field in read
        if _is_secret(Settings, field) or field in OTHER_SECRET_FIELDS or _KEYISH.search(field)
    } - set(NOT_SECRET_KEYISH_FIELDS)

    assert secrets <= set(MODEL_SERVICE_KEY_FIELDS), secrets


def test_bench_guard_refuses_every_listed_key() -> None:
    # 經實際啟動用的 load_settings 與環境變數名稱（不是直接餵欄位名稱）。
    base = _environment(_services()["api"])
    values = {
        "anthropic_api_key": "test-anthropic",
        "cloudflare_account_id": "0" * 32,
        "cloudflare_api_token": "test-token",
    }
    assert set(values) == set(MODEL_SERVICE_KEY_FIELDS)
    for field, value in values.items():
        settings = load_settings({**base, env_name(field): value})
        problems = bench_settings_problems(settings, env_name)
        assert any(env_name(field) in p for p in problems), field
