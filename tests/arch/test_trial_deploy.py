"""試用主機的部署檔（Story 3.19、ADR-0070）：deploy/compose.trial.yaml、release.sh、smoke.sh、
trial.env.example、db-init-trial/ 與 deploy/crontab 的路徑。

這些檔不在 Mac 或 CI 上起服務（會和本機的真實資料搶名稱），所以用靜態檢查守住：記憶體上限、
不開埠、資料庫不用 trust、不在主機 build、映像不是 latest、秘密不進 environment。
"""

import ipaddress
import json
import re
import subprocess
from pathlib import Path
from typing import Any

import pytest
import yaml

from radar.config import ConfigError, env_name, load_auth_settings
from radar.domain.auth_settings import AuthSettings
from radar.domain.settings import Settings

ROOT = Path(__file__).resolve().parents[2]
DEPLOY = ROOT / "deploy"
TRIAL_COMPOSE = DEPLOY / "compose.trial.yaml"
LOCAL_COMPOSE = ROOT / "compose.yaml"
RELEASE = DEPLOY / "release.sh"
SMOKE = DEPLOY / "smoke.sh"
ENV_EXAMPLE = DEPLOY / "trial.env.example"
ROLE_PASSWORDS = DEPLOY / "db-init-trial" / "30-role-passwords.sql"
CRONTAB = DEPLOY / "crontab"
MANUAL = ROOT / "docs" / "deploy" / "trial-host.md"
SECURITY_HEADERS = ROOT / "radar" / "entrypoints" / "api" / "security_headers.json"

DEPLOY_DIR = "/opt/research-radar"
SERVICES = ("db", "api", "worker", "cloudflared")
APP_IMAGE = "ghcr.io/kevin930326/research-radar"
TAG_VARIABLE = "RADAR_IMAGE_TAG"
K3S_NETWORKS = (ipaddress.ip_network("10.42.0.0/16"), ipaddress.ip_network("10.43.0.0/16"))
# 主機上四個秘密檔的變數裡，不是 Settings／AuthSettings 欄位的那幾個。
NON_SETTINGS_SECRETS = {
    "POSTGRES_PASSWORD",
    "RADAR_OWNER_PASSWORD",
    "RADAR_APP_PASSWORD",
    "TUNNEL_TOKEN",
    "RADAR_MIGRATION_DATABASE_URL",
}
# 試用環境開假登入時，load_auth_settings 一定要有的四個（AR-65 選項 A）。
TRIAL_AUTH_FIELDS = ("admin_email", "access_team_domain", "access_audience", "site_origin")
TRIAL_AUTH_VALUES = {
    "admin_email": "admin@example.com",
    "access_team_domain": "example.cloudflareaccess.com",
    "access_audience": "0123456789abcdef",
    "site_origin": "https://radar.example.com",
}


def _load(path: Path) -> dict[str, Any]:
    data: dict[str, Any] = yaml.safe_load(path.read_text(encoding="utf-8"))
    return data


def _services() -> dict[str, dict[str, Any]]:
    services: dict[str, dict[str, Any]] = _load(TRIAL_COMPOSE)["services"]
    return services


def _environment(service: dict[str, Any]) -> dict[str, str]:
    environment = service.get("environment") or {}
    assert isinstance(environment, dict), "environment 請用對照表寫法"
    return {str(k): str(v) for k, v in environment.items()}


def _megabytes(value: str) -> float:
    match = re.fullmatch(r"(\d+)([kmg])b?", str(value).lower())
    assert match, value
    return int(match[1]) * {"k": 1 / 1024, "m": 1, "g": 1024}[match[2]]


def _seconds(value: str) -> float:
    match = re.fullmatch(r"(\d+)s", str(value))
    assert match, value
    return float(match[1])


def _without_comments(text: str) -> str:
    return "\n".join(line.split("#", 1)[0] for line in text.splitlines())


def _env_example_names() -> list[str]:
    names = []
    for line in ENV_EXAMPLE.read_text(encoding="utf-8").splitlines():
        if line and not line.startswith("#"):
            name, sep, value = line.partition("=")
            assert sep == "=", line
            assert value == "", f"{name} 的值要留空"
            names.append(name)
    return names


# --- 服務與記憶體 ------------------------------------------------------------------------------


def test_four_services() -> None:
    assert set(_services()) == set(SERVICES)


def test_app_memory_limits_match_ar2() -> None:
    services = _services()

    assert _megabytes(services["api"]["mem_limit"]) == 350
    assert _megabytes(services["worker"]["mem_limit"]) == 400


@pytest.mark.parametrize(("name", "megabytes"), [("db", 1024), ("cloudflared", 128)])
def test_db_and_cloudflared_memory_capped(name: str, megabytes: float) -> None:
    assert _megabytes(_services()[name]["mem_limit"]) == megabytes


@pytest.mark.parametrize("name", SERVICES)
def test_log_limits_same_as_local_compose(name: str) -> None:
    local_logging = _load(LOCAL_COMPOSE)["x-logging"]

    assert _services()[name]["logging"] == local_logging


@pytest.mark.parametrize(
    ("name", "field"),
    [("api", "api_shutdown_graceful_timeout"), ("worker", "worker_shutdown_graceful_timeout")],
)
def test_stop_grace_period_longer_than_graceful_timeout(name: str, field: str) -> None:
    service = _services()[name]
    graceful = _environment(service).get(env_name(field), Settings.model_fields[field].default)

    assert _seconds(service["stop_grace_period"]) > float(graceful)


# --- 網路：不開埠、不撞 k3s 的網段 --------------------------------------------------------------


@pytest.mark.parametrize("name", SERVICES)
def test_no_ports_published_to_host(name: str) -> None:
    service = _services()[name]

    assert "ports" not in service
    assert "network_mode" not in service


def test_network_avoids_k3s_ranges() -> None:
    subnets = [
        ipaddress.ip_network(entry["subnet"])
        for entry in _load(TRIAL_COMPOSE)["networks"]["default"]["ipam"]["config"]
    ]

    assert subnets
    for subnet in subnets:
        assert not any(subnet.overlaps(k3s) for k3s in K3S_NETWORKS), subnet


# --- 映像：不在主機 build、不用 latest ------------------------------------------------------------


@pytest.mark.parametrize("name", SERVICES)
def test_no_build_and_image_pinned(name: str) -> None:
    service = _services()[name]

    assert "build" not in service
    # 變數（含它的錯誤訊息）先換成佔位字，再看最後一段有沒有標籤。
    image = re.sub(r"\$\{[^}]*\}", "SHA", service["image"])
    assert ":" in image.rsplit("/", 1)[-1], f"{name} 的映像要寫標籤"
    assert not image.endswith(":latest"), image


@pytest.mark.parametrize("name", ["api", "worker"])
def test_app_image_is_ghcr_tagged_by_required_sha_variable(name: str) -> None:
    image = _services()[name]["image"]

    # `:?`：沒設就整份解析失敗，不會退回任何預設值。
    assert re.fullmatch(rf"{re.escape(APP_IMAGE)}:\$\{{{TAG_VARIABLE}:\?[^}}]+\}}", image), image


def test_only_interpolation_is_the_image_tag() -> None:
    text = _without_comments(TRIAL_COMPOSE.read_text(encoding="utf-8"))
    references = re.findall(r"\$\{?([A-Za-z_][A-Za-z0-9_]*)", text)

    assert references, "api、worker 的映像要用變數指定 SHA"
    assert set(references) == {TAG_VARIABLE}
    assert f"${{{TAG_VARIABLE}:-" not in text, "不能有預設值"


def _pgvector_tag(image: str) -> tuple[tuple[int, ...], int]:
    match = re.fullmatch(r"pgvector/pgvector:(\d+)\.(\d+)\.(\d+)-pg(\d+)(-[a-z]+)?", image)
    assert match, image
    return (int(match[1]), int(match[2]), int(match[3])), int(match[4])


def test_db_image_not_older_than_local_compose() -> None:
    trial_vector, trial_pg = _pgvector_tag(_services()["db"]["image"])
    local_vector, local_pg = _pgvector_tag(_load(LOCAL_COMPOSE)["services"]["db"]["image"])

    assert trial_pg >= local_pg
    assert trial_vector >= local_vector


# --- 資料庫：三個角色都要密碼、沒有 trust ---------------------------------------------------------


def test_no_trust_authentication_anywhere() -> None:
    text = TRIAL_COMPOSE.read_text(encoding="utf-8")
    environment = _environment(_services()["db"])

    assert "trust" not in _without_comments(text).lower()
    assert environment["POSTGRES_HOST_AUTH_METHOD"] == "scram-sha-256"
    initdb_args = environment["POSTGRES_INITDB_ARGS"].split()
    assert "--auth-local=scram-sha-256" in initdb_args
    assert "--auth-host=scram-sha-256" in initdb_args


def test_db_runs_shared_init_scripts_then_trial_passwords_read_only() -> None:
    volumes = _services()["db"]["volumes"]
    mounts = [v for v in volumes if "docker-entrypoint-initdb.d" in v]

    assert mounts == [
        "./db-init/10-roles.sql:/docker-entrypoint-initdb.d/10-roles.sql:ro",
        "./db-init/20-extensions.sql:/docker-entrypoint-initdb.d/20-extensions.sql:ro",
        "./db-init-trial/30-role-passwords.sql:/docker-entrypoint-initdb.d/30-role-passwords.sql:ro",
    ]
    for mount in mounts:
        assert (DEPLOY / mount.split(":", 1)[0]).is_file(), mount


def test_role_passwords_come_from_environment_only() -> None:
    sql = ROLE_PASSWORDS.read_text(encoding="utf-8")

    assert r"\getenv owner_password RADAR_OWNER_PASSWORD" in sql
    assert r"\getenv app_password RADAR_APP_PASSWORD" in sql
    assert "ALTER ROLE radar_owner PASSWORD :'owner_password';" in sql
    assert "ALTER ROLE radar_app PASSWORD :'app_password';" in sql
    assert r"\set ON_ERROR_STOP on" in sql
    # 沒有寫死的密碼字串。
    assert re.search(r"PASSWORD\s+'", sql) is None


# --- 秘密與登入設定 -------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("name", "env_file"),
    [
        ("db", ".env.db"),
        ("api", ".env.radar"),
        ("worker", ".env.radar"),
        ("cloudflared", ".env.cloudflared"),
    ],
)
def test_each_service_reads_only_its_required_raw_env_file(name: str, env_file: str) -> None:
    assert _services()[name]["env_file"] == [{"path": env_file, "required": True, "format": "raw"}]


@pytest.mark.parametrize("name", SERVICES)
def test_connection_strings_not_in_environment(name: str) -> None:
    environment = _environment(_services()[name])

    # DATABASE_URL 有密碼，只放 .env.radar；environment 的值會蓋掉它。擁有者的不進長駐的容器。
    assert "DATABASE_URL" not in environment
    assert "RADAR_MIGRATION_DATABASE_URL" not in environment
    assert not any("PASSWORD" in key and key != "POSTGRES_HOST_AUTH_METHOD" for key in environment)


def test_api_runs_trial_fake_login() -> None:
    environment = _environment(_services()["api"])

    assert environment["RADAR_ENVIRONMENT"] == "trial"
    assert environment["RADAR_FAKE_LOGIN"] == "true"


def _trial_auth_environ(omit: str | None = None) -> dict[str, str]:
    environ = dict(_environment(_services()["api"]))
    for field in TRIAL_AUTH_FIELDS:
        if field != omit:
            environ[env_name(field)] = TRIAL_AUTH_VALUES[field]
    return environ


def test_compose_plus_env_template_starts_trial_fake_login() -> None:
    names = set(_env_example_names())
    for field in TRIAL_AUTH_FIELDS:
        assert env_name(field) in names

    settings = load_auth_settings(_trial_auth_environ())

    assert settings.environment.value == "trial"
    assert settings.fake_login is True


@pytest.mark.parametrize("missing", TRIAL_AUTH_FIELDS)
def test_trial_fake_login_refuses_to_start_without_each_access_setting(missing: str) -> None:
    with pytest.raises(ConfigError) as caught:
        load_auth_settings(_trial_auth_environ(omit=missing))

    assert env_name(missing) in str(caught.value)
    assert TRIAL_AUTH_VALUES["admin_email"] not in str(caught.value)


def test_env_template_lists_only_known_names_without_values() -> None:
    known = (
        {env_name(field) for field in Settings.model_fields}
        | {env_name(field) for field in AuthSettings.model_fields}
        | NON_SETTINGS_SECRETS
    )
    names = _env_example_names()

    assert len(names) == len(set(names)), "同一個名稱寫了兩次"
    assert set(names) <= known
    assert {"DATABASE_URL", "TUNNEL_TOKEN", *NON_SETTINGS_SECRETS} <= set(names)


@pytest.mark.parametrize(
    "path", [".env.db", ".env.cloudflared", ".env.migrate", "deploy/.env.radar", "deploy/.env.db"]
)
def test_host_secret_files_are_git_ignored(path: str) -> None:
    # 主機上的秘密檔萬一被複製進 repo 資料夾，也不會被 commit。
    result = subprocess.run(
        ["git", "check-ignore", "--no-index", "--quiet", path], cwd=ROOT, check=False
    )

    assert result.returncode == 0, path


# --- release.sh 與 smoke.sh ----------------------------------------------------------------------


@pytest.mark.parametrize("script", [RELEASE, SMOKE])
def test_scripts_parse_and_are_executable(script: Path) -> None:
    result = subprocess.run(["bash", "-n", str(script)], capture_output=True, check=False)

    assert result.returncode == 0, result.stderr.decode()
    assert script.stat().st_mode & 0o111


@pytest.mark.parametrize("script", [RELEASE, SMOKE])
def test_scripts_never_delete_volumes_or_build(script: Path) -> None:
    code = _without_comments(script.read_text(encoding="utf-8"))

    for forbidden in ("down", "prune", "volume rm", "--volumes", " -v ", "build"):
        assert forbidden not in code.replace("--no-build", ""), forbidden


@pytest.mark.parametrize(
    "argument", ["latest", "e66c0b4", "E66C0B4C972D1F5B855396D9B1BE68B977B60F76"]
)
def test_release_rejects_anything_but_a_full_sha(argument: str) -> None:
    # 檢查在碰 docker 之前，所以這裡跑得到。
    result = subprocess.run(["bash", str(RELEASE), argument], capture_output=True, check=False)

    assert result.returncode == 2
    assert "40" in result.stderr.decode()


def test_release_passes_owner_url_by_name_only() -> None:
    code = RELEASE.read_text(encoding="utf-8")

    assert "-e RADAR_MIGRATION_DATABASE_URL api radar migrate" in code
    assert "-e RADAR_MIGRATION_DATABASE_URL=" not in code
    assert ". ./.env.migrate" in code


def test_smoke_checks_the_same_security_headers_as_the_api() -> None:
    expected = list(json.loads(SECURITY_HEADERS.read_text(encoding="utf-8")))
    block = re.search(r"SECURITY_HEADERS=\(\n(.*?)\n\)", SMOKE.read_text(encoding="utf-8"), re.S)

    assert block
    assert block[1].split() == expected


# --- 部署目錄：crontab、compose 檔頭、手冊一致 -------------------------------------------


def test_crontab_uses_the_deploy_directory() -> None:
    commands = [
        line
        for line in CRONTAB.read_text(encoding="utf-8").splitlines()
        if line and not line.startswith("#")
    ]

    assert commands
    for line in commands:
        assert f"docker compose --project-directory {DEPLOY_DIR} exec -T worker" in line


def test_manual_and_compose_header_use_the_same_deploy_directory() -> None:
    manual = MANUAL.read_text(encoding="utf-8")
    header = TRIAL_COMPOSE.read_text(encoding="utf-8")

    assert f"{DEPLOY_DIR}/compose.yaml" in header
    assert f"{DEPLOY_DIR}/compose.yaml" in manual
    other_dirs = set(re.findall(r"/opt/[A-Za-z0-9._-]+", manual)) - {DEPLOY_DIR}
    assert not other_dirs, other_dirs
