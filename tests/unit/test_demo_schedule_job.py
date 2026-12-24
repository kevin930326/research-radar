"""每週自動發佈示範站的工作（ADR-0086）：排程名稱、佇列、鎖、不重試、心跳網址，以及設定不齊時在連
資料庫之前就停下。真的匯出與心跳在 `tests/integration/test_demo_schedule.py`。
"""

import dataclasses
import shutil
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

import radar.entrypoints.worker.tasks as worker_tasks
from radar.adapters.fake import FakeHeartbeat
from radar.config import ConfigError, heartbeat_urls, load_settings
from radar.domain.jobs import (
    RUN_DEMO_EXPORT,
    SWEEP,
    WEEKLY_DEMO_EXPORT,
    JobSpec,
    Queue,
    find_scheduled_job,
)
from radar.domain.settings import Settings
from radar.entrypoints.bootstrap import WorkerParts, build_worker

ROOT = Path(__file__).resolve().parents[2]
# 不會真的連；埠故意寫一個沒有服務的，真的去連就會是別的錯誤。
FAKE_DATABASE_URL = "postgresql://nobody@127.0.0.1:9/none"
HEARTBEAT_URL = "https://hc-ping.example/test-demo"


def test_the_weekly_publish_shares_its_lock_with_the_takeover_job() -> None:
    job = find_scheduled_job("demo-export")

    assert job is WEEKLY_DEMO_EXPORT
    assert job.queue is Queue.MAINTENANCE
    # 同一把鎖：每週的和 sweep 補排的同時只跑一個。只有每週的有排程，心跳也只有這一個。
    assert job.lock == RUN_DEMO_EXPORT.lock == "demo_export"
    assert RUN_DEMO_EXPORT.schedule is None


def test_the_heartbeat_url_is_read_from_its_own_variable() -> None:
    settings = load_settings(
        {"DATABASE_URL": FAKE_DATABASE_URL, "RADAR_HEARTBEAT_URL_DEMO_EXPORT": HEARTBEAT_URL}
    )

    assert heartbeat_urls(settings) == {"demo-export": HEARTBEAT_URL}
    assert "test-demo" not in repr(settings)


def _worker(**settings: Any) -> tuple[WorkerParts, FakeHeartbeat]:
    built = Settings.model_validate({"database_url": FAKE_DATABASE_URL, **settings})
    heartbeat = FakeHeartbeat()
    parts = dataclasses.replace(
        build_worker(built, queue_pool_size=1, app_pool_size=1, heartbeat_urls={}),
        send_heartbeat=heartbeat,
    )
    worker_tasks.register_tasks(parts.job_app.app, parts, built)
    return parts, heartbeat


def _func(parts: WorkerParts, spec: JobSpec) -> Callable[..., Any]:
    func: Callable[..., Any] = parts.job_app.app.tasks[spec.name].func
    return func


@pytest.mark.parametrize("spec", [WEEKLY_DEMO_EXPORT, RUN_DEMO_EXPORT], ids=lambda s: s.name)
def test_demo_export_jobs_are_not_retried(spec: JobSpec) -> None:
    parts, _ = _worker(job_max_retries=5)

    tasks = parts.job_app.app.tasks
    assert tasks[SWEEP.name].retry_strategy is not None  # 對照：一般的工作照設定重試
    assert tasks[spec.name].retry_strategy is None


@pytest.mark.parametrize(
    ("missing", "problem"),
    [
        ("directory", "缺少環境變數 RADAR_DEMO_EXPORT_DIR"),
        ("site", "缺少環境變數 RADAR_DEMO_OBJECT_STORE_BUCKET"),
        ("config", "models.yaml"),
    ],
)
def test_incomplete_settings_stop_the_weekly_job_before_the_database(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, missing: str, problem: str
) -> None:
    config_dir = tmp_path / "config"
    shutil.copytree(ROOT / "config", config_dir)
    if missing == "config":
        (config_dir / "models.yaml").write_text("models: [\n", encoding="utf-8")
    monkeypatch.setenv("RADAR_CONFIG_DIR", str(config_dir))
    output = tmp_path / "out"
    parts, heartbeat = _worker(
        demo_export_dir=None if missing == "directory" else str(output),
        demo_publish=missing == "site",
    )

    # 沒有連資料庫，所以也沒有新增匯出紀錄；錯誤只有名稱與原因，沒有設定值。
    with pytest.raises(ConfigError) as caught:
        _func(parts, WEEKLY_DEMO_EXPORT)()

    assert any(problem in item for item in caught.value.problems), caught.value.problems
    assert heartbeat.sent == []
    assert not output.exists()
