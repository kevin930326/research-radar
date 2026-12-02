"""論文列的「是不是被排除」只到 services 為止（K-4e-1 甲、ADR-0050 第 3 節、ADR-0049 第 6 點）。

- `PaperRowFacts.is_excluded` 預設假（沒有讀的地方不會說成「被排除」）。
- API 回應的論文列（`PaperRow`）沒有這個欄位：同一篇被排除與沒被排除，轉出來的 JSON 一模一樣。
- 版控裡的 `openapi.json` 的 `PaperRow` 也沒有（欄位直接寫出來，多一個或少一個都會被抓到）。
資料全是測試自己編的。
"""

import json
import uuid
from dataclasses import replace
from pathlib import Path

from radar.domain.contracts import PaperRow
from radar.domain.paper_rows import PaperRowFacts

ROOT = Path(__file__).resolve().parents[2]
FACTS = PaperRowFacts(
    paper_id=uuid.UUID("018f0000-0000-7000-8000-0000000000e1"),
    title="A study of team platforms",
    authors=("Chen, A.",),
    author_count=1,
    publication_year=2025,
    journal_issn_l="0276-7783",
    doi="10.1/abc",
    has_abstract=True,
    in_scope=True,
    is_retracted=False,
)
ROW_KEYS = {
    "id",
    "title",
    "authors",
    "author_count",
    "publication_year",
    "journal",
    "journal_issn_l",
    "doi",
    "doi_url",
    "has_abstract",
    "in_scope",
    "is_retracted",
    "in_my_library",
    "summary_research_question",
}


def test_is_excluded_defaults_to_false() -> None:
    assert FACTS.is_excluded is False


def test_the_response_row_does_not_carry_is_excluded() -> None:
    listed = PaperRow.from_facts(FACTS, "misq").model_dump(mode="json")
    excluded = PaperRow.from_facts(replace(FACTS, is_excluded=True), "misq").model_dump(mode="json")

    assert set(excluded) == ROW_KEYS
    assert excluded == listed
    assert set(PaperRow.model_fields) == ROW_KEYS


def test_openapi_paper_row_has_the_same_fields() -> None:
    document = json.loads((ROOT / "openapi.json").read_text(encoding="utf-8"))

    assert set(document["components"]["schemas"]["PaperRow"]["properties"]) == ROW_KEYS
