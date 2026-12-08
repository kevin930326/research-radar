"""遷移等鎖上限（03-H2）：設定 `RADAR_MIGRATION_LOCK_TIMEOUT`、`radar migrate` 等不到鎖時的訊息。"""

import pytest
from typer.testing import CliRunner

import radar.entrypoints.cli as cli
from radar.config import ConfigError, load_migration_settings
from radar.domain.database_requirements import MigrationLockTimeoutError
from radar.domain.settings import DEFAULT_MIGRATION_LOCK_TIMEOUT_SECONDS

runner = CliRunner()
OWNER_URL = "postgresql://radar_owner:s3cret-OWNER@db.example:5432/radar"


def test_lock_timeout_defaults_to_five_seconds() -> None:
    settings = load_migration_settings({"RADAR_MIGRATION_DATABASE_URL": OWNER_URL})

    assert settings.migration_lock_timeout == DEFAULT_MIGRATION_LOCK_TIMEOUT_SECONDS == 5


def test_lock_timeout_reads_its_variable() -> None:
    settings = load_migration_settings(
        {"RADAR_MIGRATION_DATABASE_URL": OWNER_URL, "RADAR_MIGRATION_LOCK_TIMEOUT": "12"}
    )

    assert settings.migration_lock_timeout == 12


@pytest.mark.parametrize("value", ["0", "-1", "601", "abc"])
def test_lock_timeout_out_of_range_is_rejected(value: str) -> None:
    with pytest.raises(ConfigError) as caught:
        load_migration_settings(
            {"RADAR_MIGRATION_DATABASE_URL": OWNER_URL, "RADAR_MIGRATION_LOCK_TIMEOUT": value}
        )

    assert any("RADAR_MIGRATION_LOCK_TIMEOUT" in problem for problem in caught.value.problems)
    assert "s3cret-OWNER" not in str(caught.value)


def test_migrate_says_someone_holds_the_lock(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("RADAR_MIGRATION_DATABASE_URL", OWNER_URL)
    # 外面的環境變數不能影響這條（例如執行者的 shell 剛好設了別的值）。
    for name in ("RADAR_MIGRATION_LOCK_TIMEOUT", "RADAR_DATABASE_CONNECT_TIMEOUT"):
        monkeypatch.delenv(name, raising=False)

    def build(_settings: object) -> object:
        def run() -> frozenset[str]:
            raise MigrationLockTimeoutError(5)

        return run

    monkeypatch.setattr(cli, "build_migration_runner", build)

    result = runner.invoke(cli.app, ["migrate"])

    assert result.exit_code == 1
    assert "有別人拿著鎖" in result.stderr
    assert "等鎖上限 5 秒" in result.stderr
    assert "s3cret-OWNER" not in result.output + result.stderr
    assert "db.example" not in result.output + result.stderr
