"""量測環境的三道保護（Story 6.3、ADR-0079）：設定那兩道（資料庫名稱、金鑰）與物件儲存前綴的判斷、
`RADAR_ENVIRONMENT=bench` 時 api 與 worker 的 `main()` 都擋、`radar bench` 指令在別的環境不做事。

不連資料庫：第二道（資料庫是空的）在這裡換成假的函式，只證明有被呼叫、結果有被照做；真的查詢在
`tests/integration/test_bench_guards.py`。名稱不對時連「建連線」都不准發生。
"""

import json
import uuid
from datetime import UTC, datetime
from typing import Any
from urllib.parse import quote

import pytest
from hypothesis import given
from hypothesis import strategies as st
from pydantic import SecretStr, ValidationError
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
    DatabaseTarget,
    bench_database_target,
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
    "RADAR_OBJECT_STORE_BUCKET": "radar-bench",
    # 設了 bucket 就要整組（物件儲存的設定檢查）；低熵的測試值。
    "RADAR_OBJECT_STORE_ENDPOINT_URL": "http://rustfs:9000",
    "RADAR_OBJECT_STORE_REGION": "us-east-1",
    "RADAR_OBJECT_STORE_ACCESS_KEY_ID": "bench-local",
    "RADAR_OBJECT_STORE_SECRET_ACCESS_KEY": "bench-local-only",
}
# 帶帳密的連線字串：拒絕時任何輸出都不能出現密碼。
SECRET_PASSWORD = "s3cr3t-value"

runner = CliRunner()


def _settings(**values: Any) -> Settings:
    return Settings.model_validate(
        {
            "database_url": BENCH_URL,
            "object_store_prefix": "bench/",
            "object_store_bucket": "radar-bench",
            **values,
        }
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
        ("postgresql://u@h/radar_bench#", None),
        ("postgresql://u@h/radar_bench?", None),
        ("postgresql://u@h/%ff_bench", None),
    ],
)
def test_database_name(url: str, name: str | None) -> None:
    assert database_name(url) == name


@pytest.mark.parametrize(
    ("url", "target"),
    [
        (BENCH_URL, DatabaseTarget(host="db", database="radar_bench")),
        ("postgresql+psycopg://u:p@h/x_bench", DatabaseTarget(host="h", database="x_bench")),
        ("postgresql://u@h/radar%5Fbench", DatabaseTarget(host="h", database="radar_bench")),
        (
            "postgresql://u@h/" + "a" * 57 + "_bench",
            DatabaseTarget(host="h", database="a" * 57 + "_bench"),
        ),
    ],
)
def test_bench_database_target_accepts(url: str, target: DatabaseTarget) -> None:
    assert bench_database_target(url) == target


@pytest.mark.parametrize(
    "url",
    [
        "postgresql://u@h/radar_bench%00",  # 編碼的 NUL
        "postgresql://u@h/radar%00_bench",
        "postgresql://u@h/radar_bench\n",
        "postgresql://u@h/radar\n_bench",
        "postgresql://u@h/radar_bench#",  # 尾端 #（空的 fragment）
        "postgresql://u@h/radar_bench?",  # 尾端 ?（空的查詢參數）
        "postgresql://u@h/x%2Fradar_bench",  # 編碼的斜線
        "postgresql://u:pa/ss@h/radar_bench",  # 密碼含 /：主機與路徑讀錯
        "postgresql://u@/radar_bench",  # 空主機
        "postgresql:///radar_bench",
        "postgresql://u@h:0/radar_bench",  # 非法埠
        "postgresql://u@h:99999/radar_bench",
        "postgresql://u@h:port/radar_bench",
        "postgresql://u@h1,h2/radar_bench",  # 多主機
        "postgresql://u@h1:5432,h2:5432/radar_bench",
        "mysql://u@h/radar_bench",  # 不是 PostgreSQL
        "http://u@h/radar_bench",
        "postgresql://u@h/" + "a" * 58 + "_bench",  # 64 bytes：PostgreSQL 會截短
        "postgresql://u@h/Radar_bench",  # 大寫
        "postgresql://u@h/radar_BENCH",
        "postgresql://u@h/r%C3%A9_bench",  # 非 ASCII
        "postgresql://u@h/_bench",
        "postgresql://u@h/radar bench",
        "postgresql://u@h/radar_bench?host=other",
        "postgresql://u@h/radar_bench?hostaddr=10.0.0.1",
        "dbname=radar_bench host=db",  # libpq 的 key=value 寫法
        " postgresql://u@h/radar_bench",
    ],
)
def test_bench_database_target_refuses(url: str) -> None:
    assert bench_database_target(url) is None
    try:
        settings = _settings(database_url=url)
    except ValidationError:
        return  # 讀設定時就擋下（Settings 自己的連線字串檢查），更早
    problems = bench_settings_problems(settings, env_name)
    assert problems
    assert any("DATABASE_URL" in problem for problem in problems)


_NAME = st.text(
    alphabet=st.characters(min_codepoint=33, max_codepoint=0x2FFF, exclude_characters="/"),
    min_size=1,
    max_size=40,
)


@given(_NAME)
def test_database_name_roundtrips_any_encoded_name(name: str) -> None:
    # 任何名稱照標準方式編進網址，讀回來都是同一個（擋下的判斷不會被編碼騙過）。
    assert database_name(f"postgresql://u@h:5432/{quote(name, safe='')}") == name


_BENCH_STEM = st.text(alphabet="abcdefghijklmnopqrstuvwxyz0123456789_", min_size=0, max_size=60)


@given(st.sampled_from("abcdefghijklmnopqrstuvwxyz0123456789"), _BENCH_STEM)
def test_bench_name_whitelist_accepts_short_names(first: str, rest: str) -> None:
    # 白名單裡的名稱：不超過 63 bytes 才收（PostgreSQL 會截短更長的）。
    name = f"{first}{rest}_bench"
    assert is_bench_database_name(name) == (len(name.encode()) <= 63)


_ALLOWED = "abcdefghijklmnopqrstuvwxyz0123456789_"


@given(
    st.text(alphabet=_ALLOWED, max_size=20),
    st.characters(exclude_characters=_ALLOWED),
    st.text(alphabet=_ALLOWED, max_size=20),
)
def test_bench_name_with_any_other_character_is_refused(head: str, bad: str, tail: str) -> None:
    # 白名單以外的字元（大寫、非 ASCII、標點、控制字元、`/`、`%`）出現在任何地方都不收。
    assert not is_bench_database_name(f"a{head}{bad}{tail}_bench")


@pytest.mark.parametrize(
    "name",
    [None, "", "_bench", "radar", "radar_bench_old", "bench", "Radar_bench", "a" * 58 + "_bench"],
)
def test_not_bench_database_names(name: str | None) -> None:
    assert not is_bench_database_name(name)


@pytest.mark.parametrize("name", ["a\ud800_bench", "\udfff", "radar_bench\ud800"])
def test_names_that_cannot_be_encoded_are_refused(name: str) -> None:
    # 落單的代理字元不能編成 UTF-8：要回「不行」，不是丟例外。
    assert is_bench_database_name(name) is False
    assert bench_database_target(f"postgresql://u@h/{name}") is None
    assert bench_database_target(f"postgresql://u@h/%61{name}") is None


@pytest.mark.parametrize("name", ["radar_bench", "x_bench", "0_bench", "a" * 57 + "_bench"])
def test_bench_database_names(name: str) -> None:
    assert is_bench_database_name(name)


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


@pytest.mark.parametrize(
    "bucket", [None, "radar", "radar-trial", "radar_bench", "bench", "radar-bench-x"]
)
def test_bucket_must_end_with_bench(bucket: str | None) -> None:
    problems = bench_settings_problems(_settings(object_store_bucket=bucket), env_name)

    assert problems == ["量測環境：RADAR_OBJECT_STORE_BUCKET 要以 -bench 結尾，不啟動"]


# --- 第三道：金鑰 -----------------------------------------------------------------------------


def test_key_values_cover_the_whole_list() -> None:
    assert set(KEY_VALUES) == set(MODEL_SERVICE_KEY_FIELDS)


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
    papers = "量測環境：資料庫裡已經有論文，不是空的量測資料庫"
    members = "量測環境：資料庫裡有 2 位 email 不是 @example.test 的成員，不是量測資料庫"
    assert census_problems(BenchCensus(has_papers=False, non_test_members=0)) == []
    assert census_problems(BenchCensus(has_papers=True, non_test_members=0)) == [papers]
    assert census_problems(BenchCensus(has_papers=False, non_test_members=2)) == [members]
    assert census_problems(BenchCensus(has_papers=True, non_test_members=2)) == [papers, members]


# --- 環境值 -----------------------------------------------------------------------------------


def test_load_environment() -> None:
    assert load_environment({}) is Environment.PRODUCTION
    assert load_environment({"RADAR_ENVIRONMENT": "bench"}) is Environment.BENCH
    with pytest.raises(ConfigError) as caught:
        load_environment({"RADAR_ENVIRONMENT": "benchmark-x9"})
    assert caught.value.problems
    assert all("benchmark-x9" not in problem for problem in caught.value.problems)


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

    captured = capsys.readouterr()
    problems = _problems(captured.out)
    assert f"量測環境：不能設定模型或向量服務的金鑰 {env_name(field)}，不啟動" in problems
    assert KEY_VALUES[field] not in captured.out + captured.err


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
    url = f"postgresql://radar_app:{SECRET_PASSWORD}@db:5432/radar?dbname=x"
    settings = _settings(database_url=SecretStr(url), anthropic_api_key="test-anthropic")

    problems = bench_settings_problems(settings, env_name)

    assert problems  # 先確認真的擋了（空清單會讓下面那句假通過）
    assert all(SECRET_PASSWORD not in problem for problem in problems)
    assert all("test-anthropic" not in problem for problem in problems)


# --- 兩種解析器一致、libpq 換目標的環境變數 ------------------------------------------------


def test_parser_disagreement_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    # 建連線池用的解析器讀到別的資料庫時不啟動（不連線）。
    monkeypatch.setattr(
        startup, "connection_target", lambda _url: DatabaseTarget(host="db", database="radar")
    )
    monkeypatch.setattr(startup, "build_database", _fail_if_called)

    problems = startup.bench_startup_problems(_settings(), Environment.BENCH)

    assert problems == ["量測環境：DATABASE_URL 的主機或資料庫名稱兩種讀法對不上，不啟動"]


def test_parsers_agree_on_compose_url() -> None:
    from radar.services.bench import connection_target

    assert connection_target(BENCH_URL) == bench_database_target(BENCH_URL)
    assert connection_target("not a url") is None


# 兩種解析器真的讀得不一樣的網址（不用替身；Opus L4）：密碼裡有沒編碼的 `@`。第一道的 `urlsplit`
# 從最後一個 `@` 切，讀到主機 `db`；建連線池的 SQLAlchemy 從第一個 `@` 切，讀到主機 `ss@db`。
DISAGREEING_URL = "postgresql://radar_app:p@ss@db:5432/radar_bench"


def test_real_parser_disagreement_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    from radar.services.bench import connection_target

    # 先確認兩邊真的讀得不一樣、第一道自己收它（不然下面的拒絕不是因為對不上）。
    assert bench_database_target(DISAGREEING_URL) == DatabaseTarget(
        host="db", database="radar_bench"
    )
    assert connection_target(DISAGREEING_URL) != bench_database_target(DISAGREEING_URL)
    monkeypatch.setattr(startup, "build_database", _fail_if_called)

    problems = startup.bench_startup_problems(
        _settings(database_url=SecretStr(DISAGREEING_URL)), Environment.BENCH
    )

    assert problems == ["量測環境：DATABASE_URL 的主機或資料庫名稱兩種讀法對不上，不啟動"]
    assert startup.bench_migration_url_problems(DISAGREEING_URL, Environment.BENCH) == [
        "量測環境：RADAR_MIGRATION_DATABASE_URL 的主機或資料庫名稱兩種讀法對不上，不啟動"
    ]


@pytest.mark.parametrize("variable", ["PGHOSTADDR", "PGSERVICE", "PGSERVICEFILE"])
def test_libpq_target_override_refused(variable: str, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(variable, "10.9.8.7")
    monkeypatch.setattr(startup, "build_database", _fail_if_called)

    problems = startup.bench_startup_problems(_settings(), Environment.BENCH)

    assert problems == [f"量測環境：不能設定 {variable}（libpq 會用它換掉連線的目標），不啟動"]
    assert "10.9.8.7" not in problems[0]


# --- 建連線池丟出含帳密的例外 ---------------------------------------------------------------------


def _leaky_build(*_args: Any, **_kwargs: Any) -> Any:
    raise RuntimeError(f"cannot parse postgresql://radar_app:{SECRET_PASSWORD}@db:5432/radar_bench")


def test_build_database_failure_is_reported_without_credentials(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(startup, "build_database", _leaky_build)

    problems = startup.bench_startup_problems(_settings(), Environment.BENCH)

    assert problems == ["量測環境：建不了資料庫連線（RuntimeError），不啟動"]


@pytest.mark.usefixtures("bench_env")
@pytest.mark.parametrize("process", sorted(MAINS))
def test_main_build_database_failure_leaks_nothing(
    process: str, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(startup, "build_database", _leaky_build)

    assert MAINS[process]() == 1

    captured = capsys.readouterr()
    assert "量測環境：建不了資料庫連線（RuntimeError），不啟動" in _problems(captured.out)
    assert SECRET_PASSWORD not in captured.out + captured.err


@pytest.mark.usefixtures("bench_env")
@pytest.mark.parametrize("process", sorted(MAINS))
def test_main_refusal_output_has_no_password(
    process: str, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("DATABASE_URL", f"postgresql://radar_app:{SECRET_PASSWORD}@db:5432/radar")
    monkeypatch.setattr(startup, "build_database", _fail_if_called)

    assert MAINS[process]() == 1

    captured = capsys.readouterr()
    assert _problems(captured.out)
    assert SECRET_PASSWORD not in captured.out + captured.err


@pytest.mark.usefixtures("bench_env")
def test_bench_session_failure_leaks_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    _census(monkeypatch, [])
    monkeypatch.setattr(cli_bench, "build_database", lambda *_a, **_k: _FakeDatabase())

    def leaky_session(*_args: Any, **_kwargs: Any) -> Any:
        raise RuntimeError(f"password={SECRET_PASSWORD}")

    monkeypatch.setattr(cli_bench, "start_bench_session", leaky_session)

    result = runner.invoke(cli.app, ["bench", "session"])

    assert result.exit_code == 1
    assert "建 session 失敗（RuntimeError）" in result.stderr
    assert SECRET_PASSWORD not in result.output


def test_start_bench_session_refuses_non_system_actor_before_touching_database() -> None:
    from radar.domain.permissions import PermissionDeniedError
    from radar.domain.viewer import MemberViewer
    from radar.services.bench import start_bench_session

    class _NoDatabase:
        def __getattr__(self, name: str) -> Any:
            raise _ShouldNotRunError(name)

    actor = MemberViewer(member_id=uuid.uuid4(), is_admin=True)
    with pytest.raises(PermissionDeniedError):
        start_bench_session(actor, _NoDatabase(), now=datetime.now(UTC))  # type: ignore[arg-type]


def test_census_sets_repeatable_read_before_both_counts() -> None:
    # Opus L2：兩句盤點讀同一個快照：第一句把交易設成 REPEATABLE READ，之後才讀兩個數。
    from radar.domain.viewer import SystemViewer
    from radar.repo.bench import count_bench_blockers

    class _Result:
        def __init__(self, value: Any) -> None:
            self.value = value

        def scalar_one(self) -> Any:
            return self.value

    class _Connection:
        def __init__(self) -> None:
            self.statements: list[str] = []

        def execute(self, statement: Any, _parameters: Any = None) -> _Result:
            self.statements.append(str(statement))
            return _Result(True if len(self.statements) == 2 else 2)

    connection = _Connection()

    census = count_bench_blockers(SystemViewer(), connection)  # type: ignore[arg-type]

    assert census == BenchCensus(has_papers=True, non_test_members=2)
    assert connection.statements[0] == "SET TRANSACTION ISOLATION LEVEL REPEATABLE READ"
    assert len(connection.statements) == 3
    assert "FROM paper" in connection.statements[1]
    assert "FROM member" in connection.statements[2]


# --- 所有 radar 指令共用的量測環境檢查（radar migrate 也是） --------------------------------------


@pytest.mark.usefixtures("bench_env")
def test_cli_commands_run_in_bench_when_config_is_right() -> None:
    result = runner.invoke(cli.app, ["version"])

    assert result.exit_code == 0, result.output


@pytest.mark.usefixtures("bench_env")
@pytest.mark.parametrize("command", [["version"], ["migrate"], ["enqueue", "sweep"]])
@pytest.mark.parametrize(
    ("variable", "value"),
    [
        ("DATABASE_URL", f"postgresql://radar_app:{SECRET_PASSWORD}@db:5432/radar"),
        ("RADAR_ANTHROPIC_API_KEY", "test-anthropic"),
        ("RADAR_OBJECT_STORE_PREFIX", ""),
        ("RADAR_OBJECT_STORE_BUCKET", "radar-trial"),
        ("PGHOSTADDR", "10.9.8.7"),
    ],
)
def test_every_cli_command_refuses_in_bench_without_connecting(
    command: list[str], variable: str, value: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(variable, value)
    monkeypatch.setattr(cli, "build_migration_runner", _fail_if_called)
    monkeypatch.setattr(cli, "build_database", _fail_if_called)

    result = runner.invoke(cli.app, command)

    assert result.exit_code == 1
    assert "量測環境的保護沒過，沒有執行" in result.stderr
    assert SECRET_PASSWORD not in result.output
    if value:
        assert value not in result.output


@pytest.mark.usefixtures("bench_env")
@pytest.mark.parametrize(
    "migration_url",
    [
        "postgresql://radar_owner@db:5432/radar",
        f"postgresql://radar_owner:{SECRET_PASSWORD}@db:5432/radar?dbname=radar_bench",
        "postgresql://radar_owner@db:5432/" + "a" * 58 + "_bench",
    ],
)
def test_radar_migrate_refuses_non_bench_migration_url(
    migration_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("RADAR_MIGRATION_DATABASE_URL", migration_url)
    monkeypatch.setattr(cli, "build_migration_runner", _fail_if_called)

    result = runner.invoke(cli.app, ["migrate"])

    assert result.exit_code == 1
    assert "RADAR_MIGRATION_DATABASE_URL 的資料庫名稱要以 _bench 結尾" in result.stderr
    assert SECRET_PASSWORD not in result.output


@pytest.mark.usefixtures("bench_env")
def test_radar_migrate_runs_with_bench_migration_url(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(
        "RADAR_MIGRATION_DATABASE_URL", "postgresql://radar_owner@db:5432/radar_bench"
    )
    monkeypatch.setattr(cli, "build_migration_runner", _fail_if_called)

    result = runner.invoke(cli.app, ["migrate"])

    # 過了量測環境的檢查，走到建遷移（這裡換成會丟錯的替身，退出碼 1、但原因不是保護）。
    assert result.exit_code == 1
    assert "量測環境的保護沒過" not in result.stderr
    assert "遷移失敗" in result.stderr


def test_cli_outside_bench_skips_the_bench_check(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("RADAR_ENVIRONMENT", "development")
    monkeypatch.setenv("DATABASE_URL", DEV_URL)

    result = runner.invoke(cli.app, ["version"])

    assert result.exit_code == 0, result.output


def test_cli_refuses_unknown_environment_without_echoing_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("RADAR_ENVIRONMENT", "benchmark-x9")

    result = runner.invoke(cli.app, ["version"])

    assert result.exit_code == 1
    assert "RADAR_ENVIRONMENT" in result.stderr
    assert "benchmark-x9" not in result.output


def test_cli_unknown_environment_is_a_config_error_not_a_bench_guard(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Opus L7：認不得的環境值是設定錯誤，訊息不說成「量測環境的保護沒過」。
    monkeypatch.setenv("RADAR_ENVIRONMENT", "benchmark-x9")

    result = runner.invoke(cli.app, ["version"])

    assert result.exit_code == 1
    assert "設定錯誤，沒有執行" in result.stderr
    assert "量測環境" not in result.output


@pytest.mark.usefixtures("bench_env")
@pytest.mark.parametrize("process", sorted(MAINS))
@pytest.mark.parametrize(
    ("variable", "value", "expected"),
    [
        ("RADAR_OBJECT_STORE_PREFIX", "trial/", "RADAR_OBJECT_STORE_PREFIX 要是 bench/"),
        ("RADAR_OBJECT_STORE_BUCKET", "radar-trial", "RADAR_OBJECT_STORE_BUCKET 要以 -bench 結尾"),
        ("PGHOSTADDR", "10.9.8.7", "不能設定 PGHOSTADDR"),
    ],
)
def test_main_refuses_object_store_and_libpq_problems_without_connecting(
    process: str,
    variable: str,
    value: str,
    expected: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv(variable, value)
    monkeypatch.setattr(startup, "build_database", _fail_if_called)

    assert MAINS[process]() == 1

    assert any(expected in problem for problem in _problems(capsys.readouterr().out))


@pytest.mark.usefixtures("bench_env")
def test_api_main_refuses_fake_login_in_bench_without_connecting(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("RADAR_FAKE_LOGIN", "true")
    monkeypatch.setattr(startup, "build_database", _fail_if_called)

    assert api_main.main() == 1

    assert any("量測環境" in problem for problem in _problems(capsys.readouterr().out))


@pytest.mark.parametrize("process", sorted(MAINS))
def test_main_refuses_unknown_environment(
    process: str, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("RADAR_ENVIRONMENT", "benchmark-x9")
    monkeypatch.setenv("DATABASE_URL", BENCH_URL)
    monkeypatch.setattr(startup, "build_database", _fail_if_called)
    monkeypatch.setattr(api_main, "build_readiness_probes", _fail_if_called)
    monkeypatch.setattr(worker_main, "build_worker", _fail_if_called)

    assert MAINS[process]() == 1

    captured = capsys.readouterr()
    assert "benchmark-x9" not in captured.out + captured.err
