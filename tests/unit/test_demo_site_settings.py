"""公開站儲存空間的設定（`RADAR_DEMO_OBJECT_STORE_*`、`RADAR_DEMO_EXPORT_KEEP`）：預設值、組出來的
client，以及**沒設好只擋匯出**，不影響 api、worker 與其他用到物件儲存的工作。
"""

from pathlib import Path

import pytest

import radar.entrypoints.api.main as api_main
import radar.entrypoints.worker.tasks as worker_tasks
from radar.adapters.object_store import S3ObjectStore
from radar.config import ConfigError, load_settings
from radar.domain.demo_site import DEMO_SITE_FIELDS
from radar.domain.jobs import BACKUP_DATABASE, RUN_DEMO_EXPORT
from radar.entrypoints.bootstrap import build_demo_site_store, build_object_store, build_worker
from radar.entrypoints.worker.tasks import register_tasks
from radar.services import query_translation

ROOT = Path(__file__).resolve().parents[2]
COMPLETE = {
    "RADAR_DEMO_OBJECT_STORE_ENDPOINT_URL": "https://storage.example.org",
    "RADAR_DEMO_OBJECT_STORE_REGION": "auto",
    "RADAR_DEMO_OBJECT_STORE_BUCKET": "test-public-bucket",
    "RADAR_DEMO_OBJECT_STORE_ACCESS_KEY_ID": "test-access-key",
    "RADAR_DEMO_OBJECT_STORE_SECRET_ACCESS_KEY": "test-secret-key",
}


def _env(**changes: str) -> dict[str, str]:
    return {
        "DATABASE_URL": "postgresql://nobody@127.0.0.1:9/none",
        "RADAR_CONFIG_DIR": str(ROOT / "config"),
        **changes,
    }


@pytest.mark.parametrize("empty", [False, True], ids=["unset", "blank"])
def test_defaults_are_off_and_empty(empty: bool) -> None:
    # 空字串＝範本 `.env.example` 原樣沒填。
    names = [*COMPLETE, "RADAR_DEMO_PUBLISH", "RADAR_DEMO_EXPORT_KEEP"]
    settings = load_settings(_env(**(dict.fromkeys(names, "") if empty else {})))

    assert settings.demo_publish is False
    assert [getattr(settings, field) for field in DEMO_SITE_FIELDS] == [None] * 5
    assert settings.demo_export_keep == 4


@pytest.mark.parametrize("keep", ["1", "0", "-1", "101", "x"])
def test_an_unreasonable_keep_is_a_config_error(keep: str) -> None:
    # 只留 1 次也不行：每次換版都會馬上刪掉訪客開著的那一版。
    with pytest.raises(ConfigError) as caught:
        load_settings(_env(RADAR_DEMO_EXPORT_KEEP=keep))

    assert any("RADAR_DEMO_EXPORT_KEEP" in problem for problem in caught.value.problems)


def test_the_store_uses_the_demo_bucket_and_credentials() -> None:
    store = build_demo_site_store(
        load_settings(
            _env(
                **{key: f" {value} " for key, value in COMPLETE.items()},
                RADAR_OBJECT_STORE_BUCKET="test-private",
                RADAR_OBJECT_STORE_ENDPOINT_URL="https://private.example.org",
            )
        )
    )

    # 前後空白去掉；和原始資料用的那一個 bucket、端點、金鑰都不是同一組。
    assert isinstance(store, S3ObjectStore)
    assert store._bucket == "test-public-bucket"
    assert store._client.meta.endpoint_url == "https://storage.example.org"
    credentials = store._client._request_signer._credentials
    assert (credentials.access_key, credentials.secret_key) == (
        "test-access-key",
        "test-secret-key",
    )


def test_secrets_are_hidden_when_settings_are_printed() -> None:
    text = repr(load_settings(_env(**COMPLETE)))

    assert "test-secret-key" not in text
    assert "test-access-key" not in text
    # 這兩個不是金鑰，但端點裡有帳號編號，也不印。
    assert "storage.example.org" not in text
    assert "test-public-bucket" not in text


@pytest.mark.parametrize("missing", COMPLETE)
def test_a_missing_field_stops_the_store_from_being_built(missing: str) -> None:
    env = _env(**{key: value for key, value in COMPLETE.items() if key != missing})

    with pytest.raises(ConfigError) as caught:
        build_demo_site_store(load_settings(env))

    assert caught.value.problems == [f"缺少環境變數 {missing}"]


@pytest.mark.parametrize(
    "changes",
    [
        {"RADAR_DEMO_OBJECT_STORE_ENDPOINT_URL": "https://hidden_host .example.org"},
        {"RADAR_DEMO_OBJECT_STORE_REGION": "not a region"},
    ],
    ids=["endpoint", "region"],
)
def test_values_the_client_refuses_are_reported_without_the_value(changes: dict[str, str]) -> None:
    # SDK 自己的錯誤訊息裡有整段網址，不能帶出去。
    with pytest.raises(ConfigError) as caught:
        build_demo_site_store(load_settings(_env(**{**COMPLETE, **changes})))

    text = f"{caught.value} {caught.value.problems}"
    assert "格式不對" in text
    assert "RADAR_DEMO_OBJECT_STORE_ENDPOINT_URL" in text
    for value in ("hidden_host", "not a region", "storage.example.org"):
        assert value not in text


# --- 沒設好時，其他部分照常 ----------------------------------------------------------------------

BROKEN = [
    {},
    {"RADAR_DEMO_OBJECT_STORE_ENDPOINT_URL": "not a url"},
    {**COMPLETE, "RADAR_OBJECT_STORE_BUCKET": "test-public-bucket"},
]


@pytest.fixture(autouse=True)
def restore_pool_state(monkeypatch: pytest.MonkeyPatch) -> None:
    """api 的 `main()` 收工時把翻譯的執行緒池標成收工；測試結束後還原。"""
    monkeypatch.setattr(query_translation, "_closed", False)


@pytest.mark.parametrize("changes", BROKEN, ids=["missing", "bad-endpoint", "same-bucket"])
def test_api_and_worker_start_with_the_switch_on_and_broken_site_settings(
    monkeypatch: pytest.MonkeyPatch, changes: dict[str, str]
) -> None:
    # 開關開著、示範站沒設好：只有匯出停下，成員每天在用的站不能跟著起不來。
    env = _env(RADAR_DEMO_PUBLISH="true", **changes)
    settings = load_settings(env)
    with pytest.raises(ConfigError):
        build_demo_site_store(settings)
    served: list[int] = []

    def serve(*_args: object) -> int:
        served.append(1)
        return 0

    monkeypatch.setattr(api_main, "_serve", serve)
    for name, value in env.items():
        monkeypatch.setenv(name, value)

    assert api_main.main() == 0
    assert served == [1]

    parts = build_worker(settings, queue_pool_size=1, app_pool_size=1, heartbeat_urls={})
    register_tasks(parts.job_app.app, parts, settings)
    assert RUN_DEMO_EXPORT.name in parts.job_app.app.tasks


@pytest.mark.parametrize("changes", BROKEN, ids=["missing", "bad-endpoint", "same-bucket"])
def test_the_nightly_backup_and_other_uses_of_the_object_store_keep_working(
    monkeypatch: pytest.MonkeyPatch, changes: dict[str, str]
) -> None:
    # 備份、原始資料、PDF 用的是另一組設定。
    private = {
        "RADAR_OBJECT_STORE_ENDPOINT_URL": "https://private.example.org",
        "RADAR_OBJECT_STORE_REGION": "us-east-1",
        "RADAR_OBJECT_STORE_BUCKET": "test-private",
        "RADAR_OBJECT_STORE_ACCESS_KEY_ID": "test-access-key",
        "RADAR_OBJECT_STORE_SECRET_ACCESS_KEY": "test-secret-key",
    }

    recipient = "age1" + "q" * 58  # 只看格式的假公鑰
    settings = load_settings(
        _env(
            RADAR_DEMO_PUBLISH="true",
            RADAR_BACKUP_AGE_RECIPIENT=recipient,
            **{**private, **changes},
        )
    )

    assert isinstance(build_object_store(settings), S3ObjectStore)

    # 每晚備份的工作自己的設定檢查全部過了，走到真的開始備份那一步。
    started: list[object] = []

    def backup(_database: object, _store: object, **kwargs: object) -> None:
        started.append(kwargs["recipient"])

    monkeypatch.setattr(worker_tasks, "run_backup", backup)
    parts = build_worker(settings, queue_pool_size=1, app_pool_size=1, heartbeat_urls={})
    register_tasks(parts.job_app.app, parts, settings)
    parts.job_app.app.tasks[BACKUP_DATABASE.name].func()
    assert started == [recipient]
