"""上傳的新論文馬上做 AI（Story 6.4c）的純規則：`process_imported_paper` 工作的佇列、鎖、優先序，
`JobSpec.priority` 的檢查、排入時真的帶上優先序，設定只收互動呼叫，重試例外的訊息。
"""

import uuid
from typing import Any

import pytest

from radar.adapters.jobs import defer_job
from radar.domain.ai_outputs import CallMode, LlmTask
from radar.domain.jobs import JOBS, PROCESS_IMPORTED_PAPER, JobSpec, Queue, queueing_lock
from radar.services.imported_paper_ai import ImportedPaperAiSetup, ImportedPaperRetryError
from tests.llm_support import ROOT as LLM_ROOT
from tests.llm_support import gateway_config
from tests.trial_support import trial_setup

pytestmark = pytest.mark.unit


def test_process_imported_paper_job() -> None:
    assert PROCESS_IMPORTED_PAPER in JOBS
    assert PROCESS_IMPORTED_PAPER.name == "process_imported_paper"
    assert (PROCESS_IMPORTED_PAPER.queue, PROCESS_IMPORTED_PAPER.lock) == (
        Queue.AI,
        "process_imported_paper",
    )
    assert PROCESS_IMPORTED_PAPER.schedule is None
    assert PROCESS_IMPORTED_PAPER.priority == -1
    assert PROCESS_IMPORTED_PAPER.retry_when_stalled is True
    item = uuid.UUID("01900000-0000-7000-8000-000000000001")
    assert queueing_lock(PROCESS_IMPORTED_PAPER, {"upload_item_id": item}) == (
        f"process_imported_paper:{item}"
    )


def test_every_other_job_keeps_the_default_priority() -> None:
    # 只有上傳論文的 AI 讓路；其他工作（每週 Batch 的規劃、送出、匯入，每週更新、讀 PDF…）都是 0。
    others = {job.name: job.priority for job in JOBS if job is not PROCESS_IMPORTED_PAPER}
    assert set(others.values()) == {0}
    assert JobSpec("some_job", Queue.AI).priority == 0


@pytest.mark.parametrize("priority", [True, "1", 1.0, None])
def test_priority_must_be_an_int(priority: object) -> None:
    with pytest.raises(ValueError, match="優先序要是整數"):
        JobSpec("some_job", Queue.AI, priority=priority)  # type: ignore[arg-type]


class _Deferrer:
    def __init__(self, calls: list[dict[str, Any]], options: dict[str, Any]) -> None:
        self._calls = calls
        self._options = options

    def defer(self, **kwargs: Any) -> int:
        self._calls.append({"options": self._options, "kwargs": kwargs})
        return 1


class _App:
    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    def configure_task(self, name: str, **options: Any) -> _Deferrer:
        return _Deferrer(self.calls, {"name": name, **options})


def test_defer_job_carries_the_priority_and_the_lock() -> None:
    app = _App()
    item = uuid.UUID("01900000-0000-7000-8000-000000000002")

    assert defer_job(app, PROCESS_IMPORTED_PAPER, {"upload_item_id": item}) is True  # type: ignore[arg-type]
    assert defer_job(app, JobSpec("plain_job", Queue.AI), {}) is True  # type: ignore[arg-type]

    first, second = app.calls
    assert first["options"]["priority"] == -1
    assert first["options"]["lock"] == "process_imported_paper"
    assert first["options"]["queue"] == "ai"
    assert first["kwargs"] == {"upload_item_id": str(item)}
    assert second["options"]["priority"] == 0


def test_the_setup_only_takes_interactive_calls() -> None:
    trial = trial_setup()
    with pytest.raises(ValueError, match="互動呼叫"):
        ImportedPaperAiSetup(
            gateway=gateway_config(LLM_ROOT / "prompts", call_mode=CallMode.BATCH),
            budget=trial.budget,
            zh_summary_rules=trial.zh_summary_rules,
            taxonomy=trial.taxonomy,
            context_values=trial.context_values,
        )


def test_the_retry_error_names_only_the_tasks() -> None:
    error = ImportedPaperRetryError((LlmTask.ZH_SUMMARY, LlmTask.EXTRACT_MODEL))
    assert str(error) == "上傳的新論文 AI 暫時性失敗（zh_summary、extract_model），工作層重試"
    assert error.tasks == (LlmTask.ZH_SUMMARY, LlmTask.EXTRACT_MODEL)
