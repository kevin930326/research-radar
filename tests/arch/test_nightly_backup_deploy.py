"""每晚備份與換版防呆的部署檔（ADR-0073）：crontab 的備份那一行與 logger、試用環境四個心跳網址
必填、試用環境的 PostgreSQL 大版本、`release.sh` 擋大版本與遷移前停 worker。

`release.sh` 用假的 docker、stat 執行（材料借 `test_trial_deploy.py` 的），不碰真的 Docker。
"""

import re
import subprocess
from pathlib import Path

import pytest
import yaml

from radar.domain.jobs import scheduled_jobs
from radar.domain.settings import heartbeat_url_field
from tests.arch.test_trial_deploy import (
    APP_IMAGE,
    FAKE_DOCKER,
    FAKE_STAT,
    INIT_FILES,
    NEW_SHA,
    OLD_SHA,
    RELEASE,
    SECRET_CONTENT,
)

ROOT = Path(__file__).resolve().parents[2]
CRONTAB = ROOT / "deploy" / "crontab"
TRIAL_COMPOSE = ROOT / "deploy" / "compose.trial.yaml"
TRIAL_ENV_EXAMPLE = ROOT / "deploy" / "trial.env.example"
LOCAL_ENV_EXAMPLE = ROOT / ".env.radar.example"
MANUAL = ROOT / "docs" / "deploy" / "trial-host.md"
MAJOR_UPGRADE_MANUAL = ROOT / "docs" / "deploy" / "db-major-upgrade.md"
LOGGER = " 2>&1 | logger -t radar-cron"
# 試用環境 db 映像的 PostgreSQL 大版本。改它（換大版本）要一起改這條測試與 db-major-upgrade.md，
# 並照那份手冊搬資料：release.sh 會在動任何容器之前擋下大版本不同的換版。
TRIAL_POSTGRES_MAJOR = 18
PG18 = "pgvector/pgvector:0.8.7-pg18-trixie"


def _cron_commands() -> list[str]:
    return [
        line
        for line in CRONTAB.read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.lstrip().startswith("#")
    ]


def _heartbeat_env_names() -> list[str]:
    return [f"RADAR_{heartbeat_url_field(job.check).upper()}" for job in scheduled_jobs()]


# --- crontab -------------------------------------------------------------------------------


def test_backup_runs_every_night_at_02_taipei_in_full_mode() -> None:
    [line] = [line for line in _cron_commands() if " radar enqueue backup" in line]

    # 主機是 UTC：每天 18:00＝台北 02:00。預設模式（含成員資料），不是 --shared-only。
    assert line.startswith("0 18 * * * ")
    assert "--shared-only" not in line
    assert line.endswith(" radar enqueue backup" + LOGGER)


def test_every_cron_line_sends_its_output_to_the_radar_cron_log() -> None:
    commands = _cron_commands()

    assert len(commands) == len(scheduled_jobs())
    for line in commands:
        assert line.endswith(LOGGER), line


# --- 心跳網址：試用環境必填、本機選填 ------------------------------------------------------


def _release_required_names() -> dict[str, list[str]]:
    text = RELEASE.read_text(encoding="utf-8")
    block = re.search(r"^REQUIRED_NAMES=\(\n(?P<body>.*?)^\)", text, re.S | re.M)
    assert block
    required: dict[str, list[str]] = {}
    for entry in re.findall(r'"([^"]+)"', block["body"]):
        file, names = entry.split(":", 1)
        required[file] = names.split()
    return required


def test_trial_release_requires_a_heartbeat_url_for_every_schedule() -> None:
    required = _release_required_names()[".env.radar"]

    for name in _heartbeat_env_names():
        assert name in required, name


def test_trial_template_marks_every_heartbeat_url_required() -> None:
    lines = TRIAL_ENV_EXAMPLE.read_text(encoding="utf-8").splitlines()
    names = _heartbeat_env_names()
    first = min(lines.index(f"{name}=") for name in names)

    # 心跳那一段的說明寫「必填」，不再寫「選填」。
    comment = lines[first - 2] + lines[first - 1]
    assert "必填" in comment
    assert "選填" not in comment


def test_local_template_lists_every_heartbeat_url() -> None:
    entries = LOCAL_ENV_EXAMPLE.read_text(encoding="utf-8").splitlines()

    for name in _heartbeat_env_names():
        assert f"{name}=" in entries, name


def test_manual_tells_how_to_set_each_heartbeat_and_read_the_cron_log() -> None:
    manual = MANUAL.read_text(encoding="utf-8")

    for name in _heartbeat_env_names():
        assert name in manual, name
    assert "journalctl -t radar-cron" in manual


# --- 試用環境的 PostgreSQL 大版本 ---------------------------------------------------------


def test_trial_postgres_major_is_pinned_and_documented() -> None:
    compose = yaml.safe_load(TRIAL_COMPOSE.read_text(encoding="utf-8"))
    image = compose["services"]["db"]["image"]
    match = re.fullmatch(r"pgvector/pgvector:[0-9.]+-pg(?P<major>[0-9]+)-[a-z]+", image)

    assert match, image
    assert int(match["major"]) == TRIAL_POSTGRES_MAJOR
    assert f"PostgreSQL {TRIAL_POSTGRES_MAJOR}" in MAJOR_UPGRADE_MANUAL.read_text(encoding="utf-8")
    assert "docs/deploy/db-major-upgrade.md" in RELEASE.read_text(encoding="utf-8")


# --- release.sh：大版本防呆、遷移前停 worker ----------------------------------------------

# 假的 docker 外面再包一層：設了 FAKE_WORKER_STOPPED 時，「worker 有沒有在跑」答沒有。
WORKER_STATE_WRAPPER = """#!/usr/bin/env bash
if [[ -n "${FAKE_WORKER_STOPPED:-}" && "$*" == *" ps --quiet --status running worker" ]]; then
  echo "tag=${RADAR_IMAGE_TAG:-} $*" >> "$FAKE_LOG"
  exit 0
fi
exec "$(dirname "$0")/docker-inner" "$@"
"""


def _release(
    tmp_path: Path, *, migrate_exit: int = 0, **fake: str
) -> tuple[subprocess.CompletedProcess[str], Path, list[str]]:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    scripts = (("docker", WORKER_STATE_WRAPPER), ("docker-inner", FAKE_DOCKER), ("stat", FAKE_STAT))
    for name, body in scripts:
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
    for name, content in SECRET_CONTENT.items():
        (deploy / name).write_text(content, encoding="utf-8")
    log = tmp_path / "docker.log"
    log.write_text("", encoding="utf-8")
    env = {
        "PATH": f"{bin_dir}:/usr/bin:/bin",
        "FAKE_LOG": str(log),
        "FAKE_MIGRATE_EXIT": str(migrate_exit),
        "FAKE_IMAGE": f"{APP_IMAGE}:{NEW_SHA}",
        **fake,
    }
    result = subprocess.run(
        ["bash", str(deploy / "release.sh"), NEW_SHA],
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )
    return result, deploy, log.read_text(encoding="utf-8").splitlines()


def _index(calls: list[str], fragment: str) -> int:
    return next(i for i, call in enumerate(calls) if fragment in call)


def _touches_containers(calls: list[str]) -> bool:
    return any(
        re.search(r" compose .* (up|stop|start|run|restart|rm|down) ", f"{call} ") for call in calls
    )


@pytest.mark.parametrize(
    ("current", "new"),
    [
        (PG18, "pgvector/pgvector:0.8.7-pg19-trixie"),
        (PG18, "postgres:19.1"),
        ("postgres:17", PG18),
    ],
)
def test_release_stops_before_touching_containers_when_the_db_major_changes(
    tmp_path: Path, current: str, new: str
) -> None:
    result, deploy, calls = _release(tmp_path, FAKE_DB_IMAGE=current, FAKE_NEW_DB_IMAGE=new)

    assert result.returncode != 0
    assert "第 3 步" in result.stderr
    assert "大版本不同" in result.stderr
    assert "docs/deploy/db-major-upgrade.md" in result.stderr
    assert not _touches_containers(calls)
    assert (deploy / ".env").read_text(encoding="utf-8") == f"RADAR_IMAGE_TAG={OLD_SHA}\n"


@pytest.mark.parametrize(
    ("current", "new"),
    [
        ("registry.example/custom-db:latest", PG18),
        (PG18, "registry.example/custom-db:2"),
        (PG18, ""),
    ],
)
def test_release_stops_when_a_db_major_cannot_be_read(
    tmp_path: Path, current: str, new: str
) -> None:
    result, _, calls = _release(tmp_path, FAKE_DB_IMAGE=current, FAKE_NEW_DB_IMAGE=new)

    assert result.returncode != 0
    assert "讀不出 db 映像的 PostgreSQL 大版本" in result.stderr
    assert not _touches_containers(calls)


@pytest.mark.parametrize("current", [PG18, "postgres:18.1", "docker.io/library/postgres:18-trixie"])
def test_release_goes_on_when_the_db_major_is_unchanged(tmp_path: Path, current: str) -> None:
    result, deploy, calls = _release(tmp_path, FAKE_DB_IMAGE=current)

    assert result.returncode == 0, result.stderr
    assert "PostgreSQL 大版本：18（沒變）" in result.stdout
    assert _index(calls, "config --images db") < _index(calls, "up --detach --wait db")
    assert (deploy / ".env").read_text(encoding="utf-8") == f"RADAR_IMAGE_TAG={NEW_SHA}\n"


def test_release_skips_the_major_check_on_the_first_deployment(tmp_path: Path) -> None:
    result, _, calls = _release(tmp_path, FAKE_DB_CONTAINER="")

    assert result.returncode == 0, result.stderr
    assert "第一次部署" in result.stdout
    assert not any("config --images db" in call for call in calls)


def test_release_stops_the_worker_before_migrating(tmp_path: Path) -> None:
    result, _, calls = _release(tmp_path)

    assert result.returncode == 0, result.stderr
    db_up = _index(calls, "up --detach --wait db")
    stop = _index(calls, " stop worker")
    migrate = _index(calls, "radar migrate")
    restart = _index(calls, "up --detach --no-build")
    assert db_up < stop < migrate < restart
    assert not any(" start worker" in call for call in calls)


def test_release_brings_the_old_worker_back_when_migration_fails(tmp_path: Path) -> None:
    result, deploy, calls = _release(tmp_path, migrate_exit=1)

    assert result.returncode != 0
    assert "第 4 步" in result.stderr
    assert f"worker 已用舊版本（{OLD_SHA}）開回" in result.stderr
    assert "遷移等不到鎖" in result.stderr
    assert _index(calls, "radar migrate") < _index(calls, " start worker")
    # 開回的是停掉的那個容器（start 不重建），不是用新版本重建（up）。
    assert not any("up --detach --no-build" in call for call in calls)
    assert (deploy / ".env").read_text(encoding="utf-8") == f"RADAR_IMAGE_TAG={OLD_SHA}\n"


def test_release_does_not_start_a_worker_that_was_not_running(tmp_path: Path) -> None:
    result, _, calls = _release(tmp_path, migrate_exit=1, FAKE_WORKER_STOPPED="1")

    assert result.returncode != 0
    assert "換版前 worker 就沒有在跑，沒有開回" in result.stderr
    assert not any(" start worker" in call for call in calls)


def test_release_says_how_to_start_the_worker_when_it_cannot_come_back(tmp_path: Path) -> None:
    result, _, _ = _release(tmp_path, migrate_exit=1, FAKE_START_EXIT="1")

    assert result.returncode != 0
    assert "worker 開不回來，請執行：" in result.stderr
    assert "docker compose start worker" in result.stderr
