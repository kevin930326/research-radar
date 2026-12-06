"""寫入端擋得住看不見的空白（epic-4i 查證，ADR-0069）。

模型輸出寫進 `zh_summary` 只有一條路：`services/ai_results.py` → `normalize_zh_summary` → 每欄
`_normalize_field`。不換行空白（U+00A0）、零寬空白（U+200B）、全形空白（U+3000）與它們混在一起，
不管單獨一欄還是夾一般空白，都存成 NULL；資料庫的 CHECK 擋不到其中幾種，讀取端遇到會降級顯示
（`repo/ai_blocks._zh_summary_block`），但正常的寫入路徑本來就存不出這種值。
"""

import pytest

from radar.domain.llm_schemas import ZhSummaryOutput
from radar.domain.validators.zh_summary import FIELDS, normalize_zh_summary

INVISIBLE = {
    "nbsp": " ",
    "zero_width_space": "​",
    "ideographic_space": "　",
    "mixed": " ​　",
    "mixed_with_ascii": "  \n​\t　 ",
}


@pytest.mark.parametrize("field", FIELDS)
@pytest.mark.parametrize("value", INVISIBLE.values(), ids=INVISIBLE.keys())
def test_invisible_only_field_is_stored_as_null(field: str, value: str) -> None:
    fields: dict[str, str | None] = dict.fromkeys(FIELDS, "信任提高採用意願")
    fields[field] = value
    content = normalize_zh_summary(ZhSummaryOutput.model_validate(fields))
    stored = content.fields()
    assert stored[field] is None
    assert all(stored[other] == "信任提高採用意願" for other in FIELDS if other != field)
