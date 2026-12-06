"""`_zh_summary_block` 降級的範圍（epic-4i、ADR-0069）。

只有 `ZhSummaryValue` 驗證不過（實務上只有四欄內容會不過）才降級成 `failed`；回報欄位的名稱轉不過
（資料庫只允許四種欄名，轉不過＝程式或資料庫規則壞了）照樣丟錯，不被當成「這篇沒有中文重點」吞掉，
日誌的 `reason` 也就不會帶到未知的值。資料列是測試自己編的。
"""

import uuid
from datetime import UTC, datetime
from typing import Any, cast

import pytest
from sqlalchemy import RowMapping
from structlog.testing import capture_logs

from radar.domain.ai_blocks import AiBlockState
from radar.repo.ai_blocks import _zh_summary_block

NBSP = "\u00a0"


def _row(**overrides: object) -> RowMapping:
    row: dict[str, Any] = {
        "zh_summary_id": uuid.UUID(int=1),
        "input_kind": "abstract",
        "generated_at": datetime(2026, 12, 6, tzinfo=UTC),
        "model": "made-up-model",
        "research_question": "信任如何影響採用",
        "method": "問卷調查",
        "theory": None,
        "findings": None,
        "reported_fields": [],
    }
    row.update(overrides)
    return cast(RowMapping, row)


def test_valid_row_is_ready() -> None:
    assert _zh_summary_block(_row()).state is AiBlockState.READY


def test_invalid_text_degrades_with_fixed_reason() -> None:
    with capture_logs() as logs:
        block = _zh_summary_block(_row(method=NBSP))
    assert block.state is AiBlockState.FAILED
    assert block.value is None
    assert block.provenance is None
    assert [(entry["event"], entry["reason"]) for entry in logs] == [
        ("有效的中文重點驗證不過，當成這篇沒有中文重點", "method 有值時要是不只有空白的字串")
    ]


def test_unknown_reported_field_is_not_swallowed() -> None:
    with capture_logs() as logs, pytest.raises(ValueError, match="not_a_field"):
        _zh_summary_block(_row(reported_fields=["not_a_field"]))
    assert logs == []
