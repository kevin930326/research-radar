"""worker 的 `identify_upload` 工作怎麼往上丟服務的例外（不連資料庫、不跑 Procrastinate worker、不開
讀 PDF 的子行程；服務換成假的）：`UploadTmpNotDiscardedError`、`ConfigError` 原樣丟；其他換成只帶
錯誤類別、不串原例外的 `UploadIdentifyJobError`（原例外的訊息可能帶整列，Procrastinate 會和上傳
項目 ID 印在同一行）。
"""

import traceback
import uuid
from typing import Any

import pytest

from radar.adapters.fake import FakeObjectStore
from radar.config import ConfigError
from radar.domain.jobs import IDENTIFY_UPLOAD
from radar.domain.settings import Settings
from radar.entrypoints.bootstrap import build_worker
from radar.entrypoints.worker import tasks as worker_tasks
from radar.services.uploads import UploadTmpNotDiscardedError

APP_URL = "postgresql://radar_app@db:5432/radar"
SETTINGS = Settings.model_validate({"database_url": APP_URL})
# 測試自己編的，只用來確認不會出現在丟出去的例外裡。
SECRET = "Failing row contains (canary-filename-5c1e.pdf, 10.1/canary-doi, Canary Title)."


def _job_raising(monkeypatch: pytest.MonkeyPatch, error: Exception | None) -> Any:
    """worker 登記的 `identify_upload` 工作函式；服務換成丟 `error`（None：正常結束）的假函式。"""
    calls: list[tuple[Any, ...]] = []

    def fake_identify_and_queue_match(*args: Any, **kwargs: Any) -> bool:
        calls.append(args)
        if error is not None:
            raise error
        return True

    monkeypatch.setattr(worker_tasks, "identify_and_queue_match", fake_identify_and_queue_match)
    monkeypatch.setattr(worker_tasks, "LazyObjectStore", lambda _settings: FakeObjectStore)
    monkeypatch.setattr(worker_tasks, "build_pdf_head_reader", lambda _config: None)
    parts = build_worker(SETTINGS, queue_pool_size=2, app_pool_size=3, heartbeat_urls={})
    worker_tasks.register_tasks(parts.job_app.app, parts, SETTINGS)
    return parts.job_app.app.tasks[IDENTIFY_UPLOAD.name].func, calls


@pytest.mark.parametrize(
    "original",
    [
        ConfigError(["缺少環境變數 RADAR_OBJECT_STORE_BUCKET"]),
        # 讀完卻刪不掉暫存檔：刻意交給工作層重試（訊息只有上傳項目 ID，就是工作參數）。
        UploadTmpNotDiscardedError(uuid.uuid7()),
    ],
    ids=["config", "tmp_not_discarded"],
)
def test_errors_meant_for_the_job_layer_are_raised_as_is(
    monkeypatch: pytest.MonkeyPatch, original: Exception
) -> None:
    func, calls = _job_raising(monkeypatch, original)

    with pytest.raises(type(original)) as caught:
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

    with pytest.raises(worker_tasks.UploadIdentifyJobError) as caught:
        func(upload_item_id=str(uuid.uuid7()))

    error = caught.value
    assert str(error) == f"辨認上傳的 PDF 失敗（{type(original).__name__}）"
    assert error.error_type == type(original).__name__
    # 不串原例外：Procrastinate 記失敗時會印出 `__cause__`／`__context__`。
    assert (error.__cause__, error.__context__) == (None, None)
    text = "".join(traceback.format_exception(error))
    for secret in ("canary-filename-5c1e.pdf", "10.1/canary-doi", "Canary Title"):
        assert secret not in text
    assert len(calls) == 1


def test_a_normal_run_raises_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    func, calls = _job_raising(monkeypatch, None)

    func(upload_item_id=str(uuid.uuid7()))

    assert len(calls) == 1
