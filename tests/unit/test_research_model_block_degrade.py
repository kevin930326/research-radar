"""`_research_model_block` 降級（審查 12C-W3，Kevin 2026-12-09 准）：和 `_zh_summary_block` 同一種
做法。

內容驗證不過（構面、假設、整個模型的值物件丟 `ValueError`）時不丟錯，降級成 `failed`（沒有值、
沒有來歷），記一筆錯誤日誌，只帶 `research_model_id` 與錯誤型別、不帶內容；正常的列照樣是
`ready`、沒有內容的列照樣是 `empty`。資料列是測試自己編的。
"""

import uuid
from datetime import UTC, datetime
from typing import Any, cast

import pytest
from sqlalchemy import RowMapping
from structlog.testing import capture_logs

from radar.domain.ai_blocks import AiBlockState
from radar.repo.ai_blocks import _research_model_block

MODEL_ID = uuid.UUID(int=7)
CAUSE = uuid.UUID(int=11)
EFFECT = uuid.UUID(int=12)
SECRET = "made-up-sentence-4c1e"


def _construct(construct_id: uuid.UUID, name: str) -> dict[str, Any]:
    return {
        "construct_id": str(construct_id),
        "name_en": name,
        "label_zh": name,
        "definition": None,
        "scale_source": None,
        "item_location": None,
        "item_count": None,
        "cronbach_alpha": None,
        "composite_reliability": None,
        "ave": None,
    }


def _hypothesis(**overrides: object) -> dict[str, Any]:
    return {
        "ordinal": 1,
        "sentence": SECRET,
        "cause_construct_id": str(CAUSE),
        "effect_construct_id": str(EFFECT),
        "evidence_type": "empirical_test",
        "support": "supported",
        "beta": None,
        "p_value": None,
        "sample_size": None,
        "effect_type": None,
        "result_quote": None,
    } | overrides


def _row(**overrides: object) -> RowMapping:
    row: dict[str, Any] = {
        "research_model_id": MODEL_ID,
        "input_kind": "abstract",
        "generated_at": datetime(2026, 12, 9, tzinfo=UTC),
        "model": "made-up-model",
        "is_review_or_meta_analysis": False,
        "country": "Taiwan",
        "industry": None,
        "research_design": None,
        "unit_of_analysis": None,
        "sample_size": 120,
        "limitations": None,
        "future_research": None,
        "constructs": [_construct(CAUSE, "Trust"), _construct(EFFECT, "Loyalty")],
        "hypotheses": [_hypothesis()],
    }
    row.update(overrides)
    return cast(RowMapping, row)


def test_a_valid_row_is_ready() -> None:
    block = _research_model_block(_row())

    assert block.state is AiBlockState.READY
    assert block.value is not None


def test_a_row_without_content_is_still_empty() -> None:
    empty = _row(constructs=[], hypotheses=[], country=None, sample_size=None)

    assert _research_model_block(empty).state is AiBlockState.EMPTY


@pytest.mark.parametrize(
    "overrides",
    [
        {"hypotheses": [_hypothesis(ordinal=0)]},
        {"hypotheses": [_hypothesis(evidence_type=f"not-a-type {SECRET}")]},
        {"hypotheses": [_hypothesis(cause_construct_id="not-a-uuid")]},
        {"constructs": [_construct(CAUSE, " ")]},
    ],
    ids=["ordinal", "evidence-type", "construct-id", "blank-name"],
)
def test_an_invalid_row_degrades_without_logging_content(overrides: dict[str, object]) -> None:
    with capture_logs() as logs:
        block = _research_model_block(_row(**overrides))

    assert block.state is AiBlockState.FAILED
    assert block.value is None
    assert block.provenance is None
    assert [(entry["event"], entry["research_model_id"]) for entry in logs] == [
        ("有效的研究模型驗證不過，當成這篇沒有研究模型", str(MODEL_ID))
    ]
    assert logs[0]["error_type"] == "ValueError"
    assert SECRET not in repr(logs)
