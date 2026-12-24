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
CHECK_PASSWORDS = DEPLOY / "db-init-trial" / "05-check-passwords.sh"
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
    "access_team_domain": "testteam.cloudflareaccess.com",
    "access_audience": "test-audience",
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
    # 只拿掉行首或空白後面的 `#` 註解；`$#`、`s#…#`、`[^#]`、`'^#'` 這類程式裡的 # 留著。
    return "\n".join(re.sub(r"(^|\s)#.*", r"\1", line) for line in text.splitlines())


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

    assert _megabytes(services["api"]["mem_limit"]) == 300
    assert _megabytes(services["worker"]["mem_limit"]) == 450


@pytest.mark.parametrize(("name", "megabytes"), [("db", 1024), ("cloudflared", 128)])
def test_db_and_cloudflared_memory_capped(name: str, megabytes: float) -> None:
    assert _megabytes(_services()[name]["mem_limit"]) == megabytes


@pytest.mark.parametrize("name", SERVICES)
def test_log_limits_same_as_local_compose(name: str) -> None:
    local_logging = _load(LOCAL_COMPOSE)["x-logging"]

    assert _services()[name]["logging"] == local_logging


@pytest.mark.parametrize("name", ["api", "worker"])
def test_stop_grace_period_longer_than_graceful_timeout(name: str) -> None:
    service = _services()[name]
    field = f"{name}_shutdown_graceful_timeout"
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
    tag = image.rsplit("/", 1)[-1].partition(":")[2]
    assert tag, f"{name} 的映像要寫標籤"
    assert tag.lower() != "latest", image


@pytest.mark.parametrize("name", ["api", "worker"])
def test_app_image_is_ghcr_tagged_by_required_sha_variable(name: str) -> None:
    image = _services()[name]["image"]

    # `:?`：沒設就整份解析失敗，不會退回任何預設值。
    assert re.fullmatch(rf"{re.escape(APP_IMAGE)}:\$\{{{TAG_VARIABLE}:\?[^}}]+\}}", image), image


def test_only_interpolation_is_the_image_tag() -> None:
    # `$$` 是 compose 的跳脫（容器裡的 shell 才展開），不算變數替換。
    text = _without_comments(TRIAL_COMPOSE.read_text(encoding="utf-8")).replace("$$", "")
    references = re.findall(r"\$(?:\{[^}]*\}|[A-Za-z_][A-Za-z0-9_]*)", text)

    assert len(references) >= 2, "api、worker 的映像要用變數指定 SHA"
    # 每一處都是「沒設就失敗」的寫法：沒有 `$VAR`、`${VAR}`、`${VAR-…}`、`${VAR:-…}`、`${VAR:+…}`。
    for reference in references:
        assert re.fullmatch(rf"\$\{{{TAG_VARIABLE}:\?[^}}]+\}}", reference), reference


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


def test_db_healthcheck_requires_both_role_passwords() -> None:
    test = _services()["db"]["healthcheck"]["test"]

    assert test[0] == "CMD-SHELL"
    command = test[1]
    # 密碼從容器的環境變數給（$$ 跳脫），不寫在指令裡；兩個角色都有密碼才算健康。
    assert 'PGPASSWORD="$$POSTGRES_PASSWORD"' in command
    assert "--host 127.0.0.1" in command
    assert "rolname IN ('radar_owner', 'radar_app') AND rolpassword IS NOT NULL" in command
    assert command.rstrip().endswith("| grep -qx 2")


def test_db_runs_shared_init_scripts_then_trial_passwords_read_only() -> None:
    volumes = _services()["db"]["volumes"]
    mounts = [v for v in volumes if "docker-entrypoint-initdb.d" in v]

    assert mounts == [
        "./db-init-trial/05-check-passwords.sh:/docker-entrypoint-initdb.d/05-check-passwords.sh:ro",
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


GOOD_PASSWORDS = {
    "POSTGRES_PASSWORD": "p" * 32,
    "RADAR_OWNER_PASSWORD": "o" * 32,
    "RADAR_APP_PASSWORD": "a" * 32,
}


def _check_passwords(values: dict[str, str], *, sourced: bool) -> subprocess.CompletedProcess[str]:
    # 映像對沒有執行權限的 .sh 用 source 載入（外層是 set -Eeo pipefail 的 bash），有的話直接執行。
    command = (
        ["bash", "-c", 'set -Eeo pipefail; source "$0"; echo after', str(CHECK_PASSWORDS)]
        if sourced
        else ["bash", str(CHECK_PASSWORDS)]
    )
    return subprocess.run(
        command,
        capture_output=True,
        text=True,
        env={"PATH": "/usr/bin:/bin", **values},
        check=False,
    )


@pytest.mark.parametrize("sourced", [True, False])
@pytest.mark.parametrize(
    "change",
    [
        {"POSTGRES_PASSWORD": ""},
        {"RADAR_OWNER_PASSWORD": "o" * 31},
        {"RADAR_APP_PASSWORD": " " * 40},
        {"RADAR_APP_PASSWORD": "  " + "a" * 30 + "  "},
        {"RADAR_OWNER_PASSWORD": " " + "o" * 39},
        {"RADAR_APP_PASSWORD": "o" * 32},
        {"POSTGRES_PASSWORD": "a" * 32},
    ],
    ids=[
        "superuser-empty",
        "owner-short",
        "app-blank",
        "app-short-after-trim",
        "owner-leading-space",
        "app-equals-owner",
        "superuser-equals-app",
    ],
)
def test_check_passwords_stops_init_for_bad_passwords(
    change: dict[str, str], sourced: bool
) -> None:
    result = _check_passwords({**GOOD_PASSWORDS, **change}, sourced=sourced)

    assert result.returncode != 0
    assert "after" not in result.stdout
    assert "至少 32 個字元" in result.stderr
    # 不印任何密碼。
    for value in {**GOOD_PASSWORDS, **change}.values():
        if value.strip():
            assert value not in result.stdout + result.stderr


@pytest.mark.parametrize("sourced", [True, False])
def test_check_passwords_accepts_good_passwords(sourced: bool) -> None:
    result = _check_passwords(GOOD_PASSWORDS, sourced=sourced)

    assert result.returncode == 0, result.stderr
    assert result.stderr == ""
    if sourced:
        assert result.stdout == "after\n"


def test_superuser_password_never_reaches_sql() -> None:
    sql = ROLE_PASSWORDS.read_text(encoding="utf-8")

    assert "POSTGRES_PASSWORD" not in sql
    assert "postgres_password" not in sql
    # 長度、相同與否只在 shell 裡比，不送進 SQL。
    assert "length(" not in sql
    assert "<>" not in sql


def test_role_passwords_fail_init_when_unset() -> None:
    sql = ROLE_PASSWORDS.read_text(encoding="utf-8")

    for variable in ("owner_password", "app_password"):
        branch = re.search(rf"\\if :\{{\?{variable}\}}\n\\else\n(.*?)\n\\endif", sql, re.S)
        assert branch, variable
        assert "RAISE EXCEPTION" in branch[1]
        assert sql.index(branch[0]) < sql.index("BEGIN;")


def test_role_passwords_set_together_without_statement_logging() -> None:
    sql = ROLE_PASSWORDS.read_text(encoding="utf-8")
    first_secret = sql.index("\\getenv owner_password")

    for setting in (
        "SET log_statement = 'none';",
        "SET log_min_error_statement = 'panic';",
        "SET log_min_duration_statement = -1;",
        "SET log_min_duration_sample = -1;",
        "SET log_transaction_sample_rate = 0;",
    ):
        assert setting in sql
        assert sql.index(setting) < first_secret
    begin, commit = sql.index("BEGIN;"), sql.index("COMMIT;")
    assert begin < sql.index("ALTER ROLE radar_owner") < sql.index("ALTER ROLE radar_app") < commit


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
    assert not any("PASSWORD" in key for key in environment)


def test_api_runs_trial_fake_login() -> None:
    environment = _environment(_services()["api"])

    assert environment["RADAR_ENVIRONMENT"] == "trial"
    assert environment["RADAR_FAKE_LOGIN"] == "true"
    # 四個試用必填的值只放主機的 .env.radar；寫在 environment 會蓋掉主機上的值。
    for field in TRIAL_AUTH_FIELDS:
        assert env_name(field) not in environment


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
    "path",
    [
        ".env.db",
        ".env.cloudflared",
        ".env.migrate",
        "deploy/.env",
        "deploy/.env.radar",
        "deploy/.env.db",
        "deploy/.env.cloudflared",
        "deploy/.env.migrate",
    ],
)
def test_host_secret_files_are_git_ignored(path: str) -> None:
    # 主機上的秘密檔萬一被複製進 repo 資料夾，也不會被 commit。
    # 只看 repo 的 .gitignore（不讀個人的全域設定）。
    result = subprocess.run(
        ["git", "-c", "core.excludesfile=/dev/null", "check-ignore", "--no-index", "--quiet", path],
        cwd=ROOT,
        check=False,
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
    code = _without_comments(script.read_text(encoding="utf-8")).replace("--no-build", "")

    for forbidden in (
        r"\bdown\b",
        r"\bprune\b",
        r"\bbuild\b",
        r"\bvolume\s+(rm|remove)\b",
        r"--volumes\b",
        r"\brm\b[^\n]*\s-[A-Za-z]*v[A-Za-z]*(\s|$)",
    ):
        assert re.search(forbidden, code) is None, forbidden


@pytest.mark.parametrize(
    "arguments",
    [
        ["latest"],
        ["e66c0b4"],
        ["E66C0B4C972D1F5B855396D9B1BE68B977B60F76"],
        [""],
        [],
        ["e66c0b4c972d1f5b855396d9b1be68b977b60f76", "e66c0b4c972d1f5b855396d9b1be68b977b60f76"],
    ],
)
def test_release_rejects_anything_but_one_full_sha(arguments: list[str]) -> None:
    # 檢查在碰 docker 之前，所以這裡跑得到。
    result = subprocess.run(["bash", str(RELEASE), *arguments], capture_output=True, check=False)

    assert result.returncode == 2
    assert "40" in result.stderr.decode()


def test_release_passes_owner_url_by_name_only() -> None:
    code = _without_comments(RELEASE.read_text(encoding="utf-8"))

    assert "-e RADAR_MIGRATION_DATABASE_URL api radar migrate" in code
    # 指令列上不帶值（不管 -e、--env、有沒有引號）。
    for line in code.splitlines():
        if "compose" in line:
            assert re.search(r"RADAR_MIGRATION_DATABASE_URL\s*=", line) is None, line
    # 秘密檔當文字讀，不用 `.`／source 執行。
    assert re.search(r"(^|\s)(\.|source)\s+\S*\.env\.migrate", code, re.M) is None


def test_smoke_checks_the_same_security_header_values_as_the_api() -> None:
    expected = json.loads(SECURITY_HEADERS.read_text(encoding="utf-8"))
    block = re.search(r"SECURITY_HEADERS=\(\n(.*?)\n\)", SMOKE.read_text(encoding="utf-8"), re.S)

    assert block
    lines = [re.fullmatch(r'\s*"(.*)"', line) for line in block[1].splitlines()]
    assert all(lines), block[1]
    actual = dict(line[1].split(": ", 1) for line in lines if line)
    assert actual == expected


def test_smoke_never_reads_curlrc_and_checks_access_before_sending_cookie() -> None:
    code = _without_comments(SMOKE.read_text(encoding="utf-8"))
    calls = re.findall(r"\bcurl\b[^\n]*", code)

    assert calls
    for call in calls:
        assert call.startswith("curl -q "), call
    paths = re.search(r"UNAUTHENTICATED_PATHS=\(([^)]*)\)", code)
    assert paths
    assert set(paths[1].split()) == {"/", "/healthz", "/api/v1/me", "/api/v1/auth/fake-login"}
    assert "RADAR_SITE_ORIGIN" in code
    # 轉址目標要整段是 <團隊>.cloudflareaccess.com。
    assert r"^https://[a-z0-9-]+\.cloudflareaccess\.com(/|$)" in code
    # 第 3 段沒有全部擋下時，不送 cookie。
    assert code.index("ACCESS_BLOCKS=0") < code.index("access_curl()")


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
    # 手冊裡切進去的目錄與 compose 指定的目錄都是同一個
    # （只看 `cd` 與 --project-directory 後面的路徑）。
    used = set(re.findall(r"(?:\bcd|--project-directory)\s+(/[^\s&;`]+)", manual))
    assert used == {DEPLOY_DIR}, used


# --- release.sh 的行為（用假的 docker、stat 執行，不碰真的 Docker）-------------------------------

OLD_SHA = "1" * 40
NEW_SHA = "2" * 40
FAKE_DOCKER = """#!/usr/bin/env bash
echo "tag=${RADAR_IMAGE_TAG:-} $*" >> "$FAKE_LOG"
case "$*" in
  *"radar migrate"*) exit "${FAKE_MIGRATE_EXIT:-0}" ;;
  *" ps --all --quiet db") echo "${FAKE_DB_CONTAINER-fake-db}" ;;
  *" ps "*) echo fake-container ;;
  *" config --images db") echo "${FAKE_NEW_DB_IMAGE-pgvector/pgvector:0.8.7-pg18-trixie}" ;;
  *" stop worker") exit "${FAKE_STOP_EXIT:-0}" ;;
  *" start worker") exit "${FAKE_START_EXIT:-0}" ;;
  "inspect --format {{.Config.Image}} fake-db")
    echo "${FAKE_DB_IMAGE-pgvector/pgvector:0.8.7-pg18-trixie}" ;;
  inspect*) echo "${FAKE_IMAGE}" ;;
  *" logs "*) echo "Registered tunnel connection" ;;
esac
exit 0
"""
# 主機是 Linux（GNU stat -c）；這裡換成假的，Mac 與 CI 都能跑。
FAKE_STAT = """#!/usr/bin/env bash
case "$2" in
  %a) echo 600 ;;
  %u) id -u ;;
esac
"""
SECRET_CONTENT = {
    ".env.db": "POSTGRES_PASSWORD=x\nRADAR_OWNER_PASSWORD=x\nRADAR_APP_PASSWORD=x\n",
    ".env.radar": (
        "DATABASE_URL=x\nRADAR_ADMIN_EMAIL=x\nRADAR_ACCESS_TEAM_DOMAIN=x\n"
        "RADAR_ACCESS_AUDIENCE=x\nRADAR_SITE_ORIGIN=x\n"
        "RADAR_HEARTBEAT_URL_SWEEP=x\nRADAR_HEARTBEAT_URL_WEEKLY_UPDATE=x\n"
        "RADAR_HEARTBEAT_URL_POLL_BATCHES=x\nRADAR_HEARTBEAT_URL_BACKUP=x\n"
        "RADAR_HEARTBEAT_URL_PURGE_TMP=x\n"
        "RADAR_HEARTBEAT_URL_DEMO_EXPORT=x\n"
    ),
    ".env.cloudflared": "TUNNEL_TOKEN=x\n",
    ".env.migrate": "RADAR_MIGRATION_DATABASE_URL='postgresql://radar_owner:pw@db:5432/radar'\n",
}
INIT_FILES = (
    "db-init-trial/05-check-passwords.sh",
    "db-init/10-roles.sql",
    "db-init/20-extensions.sql",
    "db-init-trial/30-role-passwords.sql",
)


def _run_release(
    tmp_path: Path,
    *,
    migrate_exit: int = 0,
    image: str = f"{APP_IMAGE}:{NEW_SHA}",
    overrides: dict[str, str] | None = None,
    outer_owner_url: str | None = None,
    remove: tuple[str, ...] = (),
) -> tuple[subprocess.CompletedProcess[str], Path, list[str]]:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for name, body in (("docker", FAKE_DOCKER), ("stat", FAKE_STAT)):
        (bin_dir / name).write_text(body, encoding="utf-8")
        (bin_dir / name).chmod(0o755)
    deploy = tmp_path / "deploy"
    deploy.mkdir()
    (deploy / "release.sh").write_text(RELEASE.read_text(encoding="utf-8"), encoding="utf-8")
    (deploy / "compose.yaml").write_text("services: {}\n", encoding="utf-8")
    (deploy / ".env").write_text(f"RADAR_IMAGE_TAG={OLD_SHA}\n", encoding="utf-8")
    for name in INIT_FILES:
        (deploy / name).parent.mkdir(exist_ok=True)
        (deploy / name).write_text("-- test\n", encoding="utf-8")
    for name, content in {**SECRET_CONTENT, **(overrides or {})}.items():
        (deploy / name).write_text(content, encoding="utf-8")
    for name in remove:
        (deploy / name).unlink()
    log = tmp_path / "docker.log"
    log.write_text("", encoding="utf-8")
    env = {
        "PATH": f"{bin_dir}:/usr/bin:/bin",
        "FAKE_LOG": str(log),
        "FAKE_MIGRATE_EXIT": str(migrate_exit),
        "FAKE_IMAGE": image,
        # 外層 shell 留著舊的標籤：每一次 compose 呼叫仍要帶這次的 SHA。
        "RADAR_IMAGE_TAG": OLD_SHA,
    }
    if outer_owner_url is not None:
        env["RADAR_MIGRATION_DATABASE_URL"] = outer_owner_url
    result = subprocess.run(
        ["bash", str(deploy / "release.sh"), NEW_SHA],
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )
    return result, deploy, log.read_text(encoding="utf-8").splitlines()


def _tag(deploy: Path) -> str:
    return (deploy / ".env").read_text(encoding="utf-8")


def _started_services(calls: list[str]) -> bool:
    return any("up --detach --no-build" in call for call in calls)


def test_release_success_writes_new_tag_after_migrate(tmp_path: Path) -> None:
    result, deploy, calls = _run_release(tmp_path)

    assert result.returncode == 0, result.stderr
    # 每一次 compose 呼叫都帶這次的 SHA（不靠 .env，也不被外層 shell 的值蓋掉）。
    compose_calls = [call for call in calls if " compose " in f" {call} "]
    assert compose_calls
    for call in compose_calls:
        assert call.startswith(f"tag={NEW_SHA} "), call
    assert _tag(deploy) == f"RADAR_IMAGE_TAG={NEW_SHA}\n"
    migrate = next(i for i, call in enumerate(calls) if "radar migrate" in call)
    start = next(i for i, call in enumerate(calls) if "up --detach --no-build" in call)
    assert migrate < start
    assert "-e RADAR_MIGRATION_DATABASE_URL api radar migrate" in calls[migrate]
    assert "postgresql://" not in "\n".join(calls)


def test_release_stops_without_new_tag_when_migrate_fails(tmp_path: Path) -> None:
    result, deploy, calls = _run_release(tmp_path, migrate_exit=1)

    assert result.returncode != 0
    assert "第 4 步" in result.stderr
    assert OLD_SHA in result.stderr
    assert _tag(deploy) == f"RADAR_IMAGE_TAG={OLD_SHA}\n"
    assert not _started_services(calls)


def test_release_stops_when_a_required_setting_is_missing(tmp_path: Path) -> None:
    result, deploy, calls = _run_release(
        tmp_path, overrides={".env.cloudflared": "TUNNEL_TOKEN=\n"}
    )

    assert result.returncode != 0
    assert "TUNNEL_TOKEN" in result.stderr
    assert calls == []
    assert _tag(deploy) == f"RADAR_IMAGE_TAG={OLD_SHA}\n"


def test_release_refuses_owner_secrets_in_the_long_running_env_file(tmp_path: Path) -> None:
    radar = SECRET_CONTENT[".env.radar"] + "RADAR_OWNER_PASSWORD=x\n"
    result, _, calls = _run_release(tmp_path, overrides={".env.radar": radar})

    assert result.returncode != 0
    assert calls == []


def test_release_ignores_outer_owner_url_and_checks_the_target(tmp_path: Path) -> None:
    elsewhere = "RADAR_MIGRATION_DATABASE_URL='postgresql://radar_owner:pw@elsewhere:5432/radar'\n"
    result, deploy, calls = _run_release(
        tmp_path,
        overrides={".env.migrate": elsewhere},
        outer_owner_url="postgresql://radar_owner:pw@db:5432/radar",
    )

    assert result.returncode != 0
    assert not any("radar migrate" in call for call in calls)
    assert _tag(deploy) == f"RADAR_IMAGE_TAG={OLD_SHA}\n"


def test_release_fails_when_running_image_is_not_the_new_sha(tmp_path: Path) -> None:
    result, _, _ = _run_release(tmp_path, image=f"{APP_IMAGE}:{OLD_SHA}")

    assert result.returncode != 0
    assert "第 8 步" in result.stderr


def test_release_stops_when_a_db_init_file_is_missing(tmp_path: Path) -> None:
    result, _, calls = _run_release(tmp_path, remove=("db-init-trial/30-role-passwords.sql",))

    assert result.returncode != 0
    assert "30-role-passwords.sql" in result.stderr
    assert calls == []


def test_release_requires_quoted_owner_url_before_touching_docker(tmp_path: Path) -> None:
    unquoted = "RADAR_MIGRATION_DATABASE_URL=postgresql://radar_owner:pw@db:5432/radar\n"
    result, _, calls = _run_release(tmp_path, overrides={".env.migrate": unquoted})

    assert result.returncode != 0
    assert "RADAR_MIGRATION_DATABASE_URL" in result.stderr
    assert calls == []


def test_release_checks_tunnel_through_cloudflared_ready_endpoint() -> None:
    command = _services()["cloudflared"]["command"]
    code = _without_comments(RELEASE.read_text(encoding="utf-8"))

    # /ready 只開在 compose 的內部網路（沒有 ports:），回答「現在有沒有連上」，不看舊日誌。
    assert command == ["tunnel", "--no-autoupdate", "--metrics", "0.0.0.0:20241", "run"]
    assert 'HTTPConnection("cloudflared", 20241' in code
    assert '"/ready"' in code
    assert "Registered tunnel connection" not in code
