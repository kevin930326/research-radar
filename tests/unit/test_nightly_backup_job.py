"""每晚備份的工作定義與心跳設定（ADR-0073）：排程名稱、佇列、鎖、卡住時不重排、心跳網址。"""

from radar.config import heartbeat_urls, load_settings
from radar.domain.jobs import (
    BACKUP_DATABASE,
    JOBS,
    Queue,
    find_scheduled_job,
    jobs_never_retried_when_stalled,
)

DB_URL = "postgresql://radar:test-password@db:5432/radar"
BACKUP_HEARTBEAT = "https://hc-ping.example/test-backup"


def test_backup_is_a_daily_schedule_on_maintenance_with_its_own_lock() -> None:
    job = find_scheduled_job("backup")

    assert job is BACKUP_DATABASE
    assert job.name == "backup_database"
    assert job.queue is Queue.MAINTENANCE
    # 帶自己的鎖：同時最多一個在跑；不和 sweep 共用（sweep 沒有鎖，備份跑的時候照樣排得進去）。
    assert job.lock == "backup"
    assert find_scheduled_job("sweep").lock is None


def test_only_the_backup_is_failed_instead_of_requeued_when_stalled() -> None:
    assert BACKUP_DATABASE.retry_when_stalled is False
    assert jobs_never_retried_when_stalled() == frozenset({"backup_database"})
    assert all(job.retry_when_stalled for job in JOBS if job is not BACKUP_DATABASE)


def test_backup_heartbeat_url_is_read_from_its_own_variable() -> None:
    settings = load_settings(
        {"DATABASE_URL": DB_URL, "RADAR_HEARTBEAT_URL_BACKUP": BACKUP_HEARTBEAT}
    )

    assert settings.heartbeat_url_backup is not None
    assert heartbeat_urls(settings) == {"backup": BACKUP_HEARTBEAT}
