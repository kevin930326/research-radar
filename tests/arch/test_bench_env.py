"""量測環境的檔（Story 6.3、ADR-0079）：compose.bench.yaml、deploy/bench.sh、deploy/bench_measure.py
不指向開發或試用環境的任何東西；deploy/crontab 沒有一行指向量測環境；模型與向量服務的金鑰清單沒漏。

「開發資料庫量測前後完全一樣」做不了（不准連開發資料庫、不准跑 `-p radar`），改成這裡的靜態檢查：
量測環境沒有任何一項指向開發的資料庫、volume、物件儲存、埠，也不讀 `.env` 類的檔。
"""

import ast
import re
import subprocess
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
# 開發環境的 Compose 專案名稱：compose.yaml 寫的 research-radar，與 Kevin 實際用的 `-p radar`。
DEV_PROJECTS = ("radar", "research-radar")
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
    return {str(k): str(v) for k, v in environment.items()}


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
        assert "container_name" not in service, name  # 名稱由專案決定，不和別的專案撞
        assert service.get("network_mode") in (None, "none"), name  # 不用主機或別的容器的網路
        assert "external_links" not in service, name
        assert ("profiles" in service) == (name == "sampler"), name
    assert "networks" not in _load(BENCH_COMPOSE)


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


def test_only_the_sampler_is_privileged_and_it_has_no_network() -> None:
    for name, service in _services().items():
        privileged = service.get("privileged", False)
        assert privileged == (name == "sampler"), name
        assert ("cgroup" in service) == (name == "sampler"), name
    sampler = _services()["sampler"]
    assert sampler["network_mode"] == "none"
    assert "ports" not in sampler
    assert "environment" not in sampler


def test_database_is_bench_and_inside_its_own_project() -> None:
    db_name = None
    for name in APP_SERVICES:
        url = _environment(_services()[name])["DATABASE_URL"]
        parts = urlsplit(url)
        assert parts.hostname == "db", name  # radar-bench 自己的 db 服務
        assert parts.port == 5432, name
        assert parts.username == "radar_app", name
        assert parts.password is None, name
        db_name = database_name(url)
        assert is_bench_database_name(db_name), name
    assert db_name == "radar_bench"
    assert "ports" not in _services()["db"]  # 量測資料庫不對主機開埠


def test_object_store_is_its_own_rustfs_under_bench_prefix() -> None:
    for name in APP_SERVICES:
        environment = _environment(_services()[name])
        assert urlsplit(environment["RADAR_OBJECT_STORE_ENDPOINT_URL"]).hostname == "rustfs", name
        assert environment["RADAR_OBJECT_STORE_PREFIX"] == BENCH_OBJECT_PREFIX, name
        assert environment["RADAR_OBJECT_STORE_BUCKET"].endswith("bench"), name
    assert "ports" not in _services()["rustfs"]


def test_ports_bind_localhost_and_do_not_collide() -> None:
    bench_ports = _host_ports(BENCH_COMPOSE)

    for service in _services().values():
        for port in service.get("ports", []):
            assert str(port).startswith("127.0.0.1:"), port
    assert bench_ports == {18000}
    assert not bench_ports & _host_ports(DEV_COMPOSE)
    assert TEST_DB_PORT not in bench_ports


@pytest.mark.parametrize("name", APP_SERVICES)
def test_bench_environment_and_production_memory_limits(name: str) -> None:
    service = _services()[name]

    assert _environment(service)["RADAR_ENVIRONMENT"] == Environment.BENCH.value
    assert service["mem_limit"] == {"api": "350m", "worker": "400m"}[name]
    assert service["mem_limit"] == _services(DEV_COMPOSE)[name]["mem_limit"]
    assert service["mem_limit"] == _services(TRIAL_COMPOSE)[name]["mem_limit"]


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
    assert load_auth_settings(environment).environment is Environment.BENCH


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
    return "\n".join(re.sub(r"(^|\s)#.*", r"\1", line) for line in text.splitlines())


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
        assert not re.search(rf"(-p|--project-name)[ =]{project}\b(?!-)", code), project
    assert "COMPOSE_PROJECT_NAME" not in code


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
    if action == "down":
        assert calls == [prefix + "down"]  # 不帶 -v：volume 留著
    else:
        migrate = [call for call in calls if call.endswith("api radar migrate")]
        assert len(migrate) == 1
        assert (
            "RADAR_MIGRATION_DATABASE_URL=postgresql://radar_owner@db:5432/radar_bench"
            in (migrate[0])
        )
        assert calls[-1] == prefix + "up --detach --wait api worker"


def test_bench_sh_rejects_other_actions() -> None:
    result = subprocess.run(["bash", str(BENCH_SH), "rm"], capture_output=True, check=False)

    assert result.returncode == 2


# --- deploy/bench_measure.py ------------------------------------------------------------------


def _measure_tree() -> ast.Module:
    return ast.parse(BENCH_MEASURE.read_text(encoding="utf-8"))


def test_measure_script_has_one_docker_prefix_for_radar_bench() -> None:
    tree = _measure_tree()
    docker = [
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.Constant) and isinstance(node.value, str) and node.value == "docker"
    ]
    assert len(docker) == 1  # 只有 COMPOSE 開頭那一個
    compose = next(
        node.value
        for node in tree.body
        if isinstance(node, ast.AnnAssign)
        and isinstance(node.target, ast.Name)
        and node.target.id == "COMPOSE"
    )
    assert isinstance(compose, ast.Tuple)
    values = [ast.unparse(element) for element in compose.elts]
    assert values == [
        "'docker'",
        "'compose'",
        "'--env-file'",
        "'/dev/null'",
        "'-p'",
        "PROJECT",
        "'-f'",
        "str(COMPOSE_FILE)",
    ]
    source = BENCH_MEASURE.read_text(encoding="utf-8")
    assert re.search(r'^PROJECT = "radar-bench"$', source, re.M)
    assert re.search(r'^COMPOSE_FILE = ROOT / "compose\.bench\.yaml"$', source, re.M)
    assert 'API_BASE = "http://127.0.0.1:18000"' in source


def test_measure_script_checks_guards_before_anything_else() -> None:
    source = BENCH_MEASURE.read_text(encoding="utf-8")
    run_body = source[source.index("def run(") :]

    assert '"radar", "bench", "check"' in source
    assert run_body.index("preflight()") < run_body.index("bench_session()")
    imported = {
        alias.name.split(".")[0]
        for node in ast.walk(_measure_tree())
        if isinstance(node, ast.Import)
        for alias in node.names
    } | {
        (node.module or "").split(".")[0]
        for node in ast.walk(_measure_tree())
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
        for override in (" -p ", "--project-name", " -f ", "--file", "COMPOSE_", "--env-file"):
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
}
# 名字看得出是金鑰、但型別不是 SecretStr 的也要歸類（例如之後有人忘了用 SecretStr）。
_KEYISH = re.compile(r"key|token|secret|account_id|anthropic|cloudflare|openai|voyage|embedding")


def _is_secret(field: str) -> bool:
    annotation = Settings.model_fields[field].annotation
    return "SecretStr" in str(annotation) or annotation is SecretStr


def test_every_secret_setting_is_classified() -> None:
    unclassified = [
        field
        for field in Settings.model_fields
        if (_is_secret(field) or _KEYISH.search(field))
        and not field.startswith("heartbeat_url_")  # 心跳網址：監看服務，不是模型或向量
        and field not in MODEL_SERVICE_KEY_FIELDS
        and field not in OTHER_SECRET_FIELDS
        and not field.startswith(("anthropic_", "object_store_"))  # 逾時、重試等數字
    ]

    assert unclassified == []
    assert set(MODEL_SERVICE_KEY_FIELDS) <= set(Settings.model_fields)
    assert set(OTHER_SECRET_FIELDS) <= set(Settings.model_fields)
    for field in MODEL_SERVICE_KEY_FIELDS:
        assert _is_secret(field), field


def test_anthropic_and_cloudflare_secrets_are_all_listed() -> None:
    for field in Settings.model_fields:
        if field.startswith(("anthropic_", "cloudflare_")) and _is_secret(field):
            assert field in MODEL_SERVICE_KEY_FIELDS, field


def _secret_settings_read_by(function: str) -> set[str]:
    tree = ast.parse(BOOTSTRAP.read_text(encoding="utf-8"))
    node = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == function)
    return {
        attribute.attr
        for attribute in ast.walk(node)
        if isinstance(attribute, ast.Attribute)
        and isinstance(attribute.value, ast.Name)
        and attribute.value.id == "settings"
        and attribute.attr in Settings.model_fields
        and _is_secret(attribute.attr)
    }


@pytest.mark.parametrize(
    "function",
    ["build_llm_provider", "build_query_translation_provider", "build_embedding_provider"],
)
def test_keys_read_by_model_and_vector_providers_are_listed(function: str) -> None:
    read = _secret_settings_read_by(function)

    assert read  # 掃得到（函式改名或改寫法時這裡先紅）
    assert read <= set(MODEL_SERVICE_KEY_FIELDS), read


def test_bench_guard_refuses_every_listed_key() -> None:
    base = {"database_url": "postgresql://u@db/x_bench", "object_store_prefix": "bench/"}
    values = {
        "anthropic_api_key": "test-anthropic",
        "cloudflare_account_id": "0" * 32,
        "cloudflare_api_token": "test-token",
    }
    assert set(values) == set(MODEL_SERVICE_KEY_FIELDS)
    for field, value in values.items():
        settings = Settings.model_validate({**base, field: value})
        assert any(env_name(field) in p for p in bench_settings_problems(settings, env_name))
