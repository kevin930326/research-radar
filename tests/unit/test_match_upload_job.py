"""worker 的 `match_upload` 工作怎麼往上丟服務的例外（不連資料庫、不跑 Procrastinate worker；服務
換成假的）：`ConfigError` 原樣丟；其他換成只帶錯誤類別、不串原例外的 `UploadMatchJobError`（原例外的
訊息可能帶論文 ID，Procrastinate 會和上傳項目 ID 印在同一行）。
"""

import traceback
import uuid
from typing import Any

import pytest

from radar.adapters.fake import FakeObjectStore
from radar.config import ConfigError
from radar.domain.jobs import MATCH_UPLOAD
from radar.domain.settings import Settings
from radar.entrypoints.bootstrap import build_worker
from radar.entrypoints.worker import tasks as worker_tasks

APP_URL = "postgresql://radar_app@db:5432/radar"
SETTINGS = Settings.model_validate({"database_url": APP_URL})
# 測試自己編的，只用來確認不會出現在丟出去的例外裡。
SECRET = "Key (paper_id)=(canary-paper-5c1e) already exists."


def _job_raising(monkeypatch: pytest.MonkeyPatch, error: Exception | None) -> Any:
    """worker 登記的 `match_upload` 工作函式；服務換成丟 `error`（None：正常結束）的假函式。"""
    calls: list[dict[str, Any]] = []

    def fake_match_upload(*args: Any, **kwargs: Any) -> None:
        calls.append(kwargs)
        if error is not None:
            raise error

    monkeypatch.setattr(worker_tasks, "match_upload", fake_match_upload)
    monkeypatch.setattr(worker_tasks, "LazyObjectStore", lambda _settings: FakeObjectStore)
    parts = build_worker(SETTINGS, queue_pool_size=2, app_pool_size=3, heartbeat_urls={})
    worker_tasks.register_tasks(parts.job_app.app, parts, SETTINGS)
    return parts.job_app.app.tasks[MATCH_UPLOAD.name].func, calls


def test_a_config_error_from_the_service_is_raised_as_is(monkeypatch: pytest.MonkeyPatch) -> None:
    # 要查外部時才建 OpenAlex adapter，缺金鑰丟 `ConfigError`（訊息只列變數名稱）：原樣往上丟。
    original = ConfigError(["缺少環境變數 RADAR_OPENALEX_API_KEY"])
    func, calls = _job_raising(monkeypatch, original)

    with pytest.raises(ConfigError) as caught:
        func(upload_item_id=str(uuid.uuid7()))

    assert caught.value is original
    assert len(calls) == 1


@pytest.mark.parametrize(
    "original",
    [RuntimeError(SECRET), ValueError(SECRET), LookupError(SECRET)],
    ids=["runtime", "value", "lookup"],
)
def test_other_errors_carry_only_the_error_class(
    monkeypatch: pytest.MonkeyPatch, original: Exception
) -> None:
    func, calls = _job_raising(monkeypatch, original)

    with pytest.raises(worker_tasks.UploadMatchJobError) as caught:
        func(upload_item_id=str(uuid.uuid7()))

    error = caught.value
    assert str(error) == f"對論文失敗（{type(original).__name__}）"
    assert error.error_type == type(original).__name__
    # 不串原例外：Procrastinate 記失敗時會印出 `__cause__`／`__context__`。
    assert (error.__cause__, error.__context__) == (None, None)
    assert "canary-paper-5c1e" not in "".join(traceback.format_exception(error))
    assert len(calls) == 1


def test_a_normal_run_raises_nothing_and_tells_the_service_it_is_the_last_attempt(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # 直接呼叫工作函式（不在 Procrastinate 裡）：`is_final_attempt()` 回預設值真。
    func, calls = _job_raising(monkeypatch, None)

    func(upload_item_id=str(uuid.uuid7()))

    assert [call["final_attempt"] for call in calls] == [True]
