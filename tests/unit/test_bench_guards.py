"""量測環境的三道保護（Story 6.3、ADR-0079）：設定那兩道（資料庫名稱、金鑰）與物件儲存前綴的判斷、
`RADAR_ENVIRONMENT=bench` 時 api 與 worker 的 `main()` 都擋、`radar bench` 指令在別的環境不做事。

不連資料庫：第二道（資料庫是空的）在這裡換成假的函式，只證明有被呼叫、結果有被照做；真的查詢在
`tests/integration/test_bench_guards.py`。名稱不對時連「建連線」都不准發生。
"""

import json
from typing import Any
from urllib.parse import quote

import pytest
from hypothesis import given
from hypothesis import strategies as st
from pydantic import SecretStr
from typer.testing import CliRunner

import radar.entrypoints.api.main as api_main
import radar.entrypoints.cli as cli
import radar.entrypoints.cli.bench as cli_bench
import radar.entrypoints.startup as startup
import radar.entrypoints.worker.main as worker_main
from radar.config import ConfigError, env_name, load_auth_settings, load_environment
from radar.domain.auth_settings import Environment
from radar.domain.bench import (
    MODEL_SERVICE_KEY_FIELDS,
    BenchCensus,
    bench_settings_problems,
    census_problems,
    database_name,
    is_bench_database_name,
)
from radar.domain.settings import Settings

BENCH_URL = "postgresql://radar_app@db:5432/radar_bench"
DEV_URL = "postgresql://radar_app@db:5432/radar"
# 測試假值：低熵、不像金鑰（gitleaks 的經驗）。
KEY_VALUES = {
    "anthropic_api_key": "test-anthropic",
    "cloudflare_account_id": "0" * 32,
    "cloudflare_api_token": "test-token",
}
BENCH_ENV = {
    "RADAR_ENVIRONMENT": "bench",
    "DATABASE_URL": BENCH_URL,
    "RADAR_OBJECT_STORE_PREFIX": "bench/",
}

runner = CliRunner()


def _settings(**values: Any) -> Settings:
    return Settings.model_validate(
        {"database_url": BENCH_URL, "object_store_prefix": "bench/", **values}
    )


# --- 第一道：資料庫名稱 ---------------------------------------------------------------------


@pytest.mark.parametrize(
    ("url", "name"),
    [
        (BENCH_URL, "radar_bench"),
        ("postgresql+psycopg://u:p@h/x_bench", "x_bench"),
        ("postgresql://u@h/radar%5Fbench", "radar_bench"),
        ("postgresql://u@h:5432/radar", "radar"),
        ("postgresql://u@h:5432/", None),
        ("postgresql://u@h:5432", None),
        ("postgresql://u@h/radar_bench?dbname=radar", None),
        ("postgresql://u@h/radar_bench?service=dev", None),
        ("postgresql://u@h/radar_bench#x", None),
        ("postgresql://u@h/a/radar_bench", None),
    ],
)
def test_database_name(url: str, name: str | None) -> None:
    assert database_name(url) == name


_NAME = st.text(
    alphabet=st.characters(min_codepoint=33, max_codepoint=0x2FFF, exclude_characters="/"),
    min_size=1,
    max_size=40,
)


@given(_NAME)
def test_database_name_roundtrips_any_encoded_name(name: str) -> None:
    # 任何名稱照標準方式編進網址，讀回來都是同一個（擋下的判斷不會被編碼騙過）。
    assert database_name(f"postgresql://u@h:5432/{quote(name, safe='')}") == name


@given(_NAME)
def test_bench_name_check_matches_suffix(name: str) -> None:
    assert is_bench_database_name(name) == (name.endswith("_bench") and name != "_bench")


@pytest.mark.parametrize("name", [None, "", "_bench", "radar", "radar_bench_old", "bench"])
def test_not_bench_database_names(name: str | None) -> None:
    assert not is_bench_database_name(name)


def test_bench_settings_pass() -> None:
    assert bench_settings_problems(_settings(), env_name) == []


@pytest.mark.parametrize(
    "url",
    [DEV_URL, "postgresql://radar_app@db:5432/radar_bench?dbname=radar", "postgresql://u@h:5432/"],
)
def test_wrong_database_name_refused(url: str) -> None:
    problems = bench_settings_problems(_settings(database_url=url), env_name)

    assert len(problems) == 1
    assert "DATABASE_URL" in problems[0]
    assert "radar_app" not in problems[0]  # 不帶值


# --- 第三道：金鑰 -----------------------------------------------------------------------------


@pytest.mark.parametrize("field", MODEL_SERVICE_KEY_FIELDS)
def test_each_model_service_key_refused(field: str) -> None:
    problems = bench_settings_problems(_settings(**{field: KEY_VALUES[field]}), env_name)

    assert problems == [f"量測環境：不能設定模型或向量服務的金鑰 {env_name(field)}，不啟動"]
    assert KEY_VALUES[field] not in problems[0]


def test_openalex_key_is_not_a_model_service_key() -> None:
    # OpenAlex 不是模型或向量服務（6.12 的量測要查 OpenAlex）。
    assert bench_settings_problems(_settings(openalex_api_key="test-openalex"), env_name) == []


@pytest.mark.parametrize("prefix", ["", "trial/", "benchx/"])
def test_object_prefix_must_be_bench(prefix: str) -> None:
    problems = bench_settings_problems(_settings(object_store_prefix=prefix), env_name)

    assert problems == ["量測環境：RADAR_OBJECT_STORE_PREFIX 要是 bench/，不啟動"]


# --- 第二道：判斷（查詢在整合測試） ------------------------------------------------------------


def test_census_problems() -> None:
    assert census_problems(BenchCensus(has_papers=False, non_test_members=0)) == []
    assert len(census_problems(BenchCensus(has_papers=True, non_test_members=0))) == 1
    assert len(census_problems(BenchCensus(has_papers=False, non_test_members=2))) == 1
    assert len(census_problems(BenchCensus(has_papers=True, non_test_members=2))) == 2


# --- 環境值 -----------------------------------------------------------------------------------


def test_load_environment() -> None:
    assert load_environment({}) is Environment.PRODUCTION
    assert load_environment({"RADAR_ENVIRONMENT": "bench"}) is Environment.BENCH
    with pytest.raises(ConfigError):
        load_environment({"RADAR_ENVIRONMENT": "benchmark"})


def test_bench_refuses_fake_login() -> None:
    with pytest.raises(ConfigError, match="量測環境"):
        load_auth_settings({"RADAR_ENVIRONMENT": "bench", "RADAR_FAKE_LOGIN": "true"})


def test_startup_skips_other_environments_without_connecting(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(startup, "build_database", _fail_if_called)
    settings = Settings.model_validate({"database_url": DEV_URL})

    for environment in (Environment.DEVELOPMENT, Environment.TRIAL, Environment.PRODUCTION):
        assert startup.bench_startup_problems(settings, environment) == []


# --- api 與 worker 的 main() ------------------------------------------------------------------


class _ShouldNotRunError(Exception):
    """不該走到的地方（建連線、組裝）。"""


def _fail_if_called(*_args: Any, **_kwargs: Any) -> Any:
    raise _ShouldNotRunError


class _FakeDatabase:
    def __init__(self) -> None:
        self.closed = False

    def close_idle_connections(self) -> None:
        self.closed = True


def _problems(out: str) -> list[str]:
    for line in out.splitlines():
        if line.startswith("{"):
            record = json.loads(line)
            if record.get("event") == "設定錯誤，無法啟動":
                return [str(problem) for problem in record["problems"]]
    return []


@pytest.fixture
def bench_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for name, value in BENCH_ENV.items():
        monkeypatch.setenv(name, value)
    for field in (*MODEL_SERVICE_KEY_FIELDS, "fake_login", "site_origin"):
        monkeypatch.delenv(env_name(field), raising=False)
    # 組裝之前就要擋下：走到組裝算失敗。
    monkeypatch.setattr(api_main, "build_readiness_probes", _fail_if_called)
    monkeypatch.setattr(worker_main, "build_worker", _fail_if_called)


def _census(
    monkeypatch: pytest.MonkeyPatch, problems: list[str] | Exception
) -> list[_FakeDatabase]:
    built: list[_FakeDatabase] = []

    def fake_build(_settings: Settings, *, pool_size: int) -> _FakeDatabase:
        assert pool_size == 1
        built.append(_FakeDatabase())
        return built[-1]

    def fake_census(database: _FakeDatabase) -> list[str]:
        assert database is built[-1]
        if isinstance(problems, Exception):
            raise problems
        return problems

    monkeypatch.setattr(startup, "build_database", fake_build)
    monkeypatch.setattr(startup, "bench_database_problems", fake_census)
    return built


MAINS = {"api": api_main.main, "worker": worker_main.main}


@pytest.mark.usefixtures("bench_env")
@pytest.mark.parametrize("process", sorted(MAINS))
def test_main_refuses_non_bench_database_without_connecting(
    process: str, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("DATABASE_URL", DEV_URL)
    monkeypatch.setattr(startup, "build_database", _fail_if_called)

    assert MAINS[process]() == 1

    problems = _problems(capsys.readouterr().out)
    assert any("DATABASE_URL 的資料庫名稱要以 _bench 結尾" in p for p in problems), problems


@pytest.mark.usefixtures("bench_env")
@pytest.mark.parametrize("process", sorted(MAINS))
@pytest.mark.parametrize("field", MODEL_SERVICE_KEY_FIELDS)
def test_main_refuses_model_service_key_without_connecting(
    process: str, field: str, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv(env_name(field), KEY_VALUES[field])
    if field.startswith("cloudflare"):
        # api 要兩個 Cloudflare 金鑰一起設才不先因為「只設一個」停下；
        # 兩個都設，證明擋下的是量測環境。
        for other in ("cloudflare_account_id", "cloudflare_api_token"):
            monkeypatch.setenv(env_name(other), KEY_VALUES[other])
    monkeypatch.setattr(startup, "build_database", _fail_if_called)

    assert MAINS[process]() == 1

    problems = _problems(capsys.readouterr().out)
    assert f"量測環境：不能設定模型或向量服務的金鑰 {env_name(field)}，不啟動" in problems


@pytest.mark.usefixtures("bench_env")
@pytest.mark.parametrize("process", sorted(MAINS))
def test_main_refuses_when_database_not_empty(
    process: str, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    built = _census(monkeypatch, ["量測環境：資料庫裡已經有論文，不是空的量測資料庫"])

    assert MAINS[process]() == 1

    assert built[0].closed
    assert "量測環境：資料庫裡已經有論文，不是空的量測資料庫" in _problems(capsys.readouterr().out)


@pytest.mark.usefixtures("bench_env")
@pytest.mark.parametrize("process", sorted(MAINS))
def test_main_refuses_when_database_cannot_be_checked(
    process: str, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    built = _census(monkeypatch, OSError("連不上 db:5432 帳號 radar_app"))

    assert MAINS[process]() == 1

    assert built[0].closed
    problems = _problems(capsys.readouterr().out)
    assert problems == ["量測環境：查不了資料庫是不是空的（OSError），不啟動"]


@pytest.mark.usefixtures("bench_env")
@pytest.mark.parametrize("process", sorted(MAINS))
def test_main_passes_all_guards_and_goes_on_to_assemble(
    process: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    built = _census(monkeypatch, [])

    with pytest.raises(_ShouldNotRunError):
        MAINS[process]()

    assert len(built) == 1
    assert built[0].closed


# --- radar bench 指令 ---------------------------------------------------------------------------


@pytest.mark.parametrize("command", ["check", "session"])
@pytest.mark.parametrize("environment", ["", "development", "trial", "production"])
def test_bench_commands_refuse_outside_bench(
    command: str, environment: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("RADAR_ENVIRONMENT", environment)
    monkeypatch.setenv("DATABASE_URL", BENCH_URL)
    monkeypatch.setattr(startup, "build_database", _fail_if_called)
    monkeypatch.setattr(cli_bench, "build_database", _fail_if_called)

    result = runner.invoke(cli.app, ["bench", command])

    assert result.exit_code == 1
    assert "只在量測環境" in result.stderr


@pytest.mark.usefixtures("bench_env")
@pytest.mark.parametrize("command", ["check", "session"])
def test_bench_commands_refuse_when_guards_fail(
    command: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("DATABASE_URL", DEV_URL)
    monkeypatch.setattr(startup, "build_database", _fail_if_called)
    monkeypatch.setattr(cli_bench, "build_database", _fail_if_called)

    result = runner.invoke(cli.app, ["bench", command])

    assert result.exit_code == 1
    assert "_bench 結尾" in result.stderr


@pytest.mark.usefixtures("bench_env")
def test_bench_check_passes(monkeypatch: pytest.MonkeyPatch) -> None:
    _census(monkeypatch, [])

    result = runner.invoke(cli.app, ["bench", "check"])

    assert result.exit_code == 0, result.output
    assert "三道保護都過了" in result.stdout


def test_secret_value_never_in_problem_text() -> None:
    url = "postgresql://radar_app:s3cr3t-value@db:5432/radar?dbname=x"
    settings = _settings(database_url=SecretStr(url))

    assert all("s3cr3t" not in problem for problem in bench_settings_problems(settings, env_name))
