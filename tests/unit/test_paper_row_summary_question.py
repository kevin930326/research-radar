"""論文列帶論文頁中文重點的研究問題（epic-4h PR A）：不連資料庫的部分。

- `PaperRowFacts.summary_research_question` 預設 None（沒有讀的地方不會說成「有」）；
  `PaperRow.from_facts` 照原樣帶出，有值、None 都一樣。
- 找論文清單（`GET /api/v1/papers`）與我的文獻庫（`GET /api/v1/library`）的回應都帶這一欄
  （假的 services 回有值的論文列）。搜尋與找相似論文走同一個 `PaperRow.from_facts`，對真的資料庫的
  測試在 `tests/integration/test_paper_row_summary_question.py`。
- `openapi.json`：`PaperRow` 的這一欄必填、可以是 null，型別和論文頁
  `ZhSummaryContent.research_question` 一模一樣（同一個型別，不另訂一套）。
資料全是測試自己編的。
"""

import dataclasses
import json
from dataclasses import dataclass

from radar.domain.contracts import PaperRow, ZhSummaryContent
from radar.domain.library import LibraryCursor, LibraryEntry, LibraryPage
from radar.domain.paper_list import PaperListCursor, PaperListFilters, PaperListPage
from radar.domain.paper_rows import PaperRowFacts
from radar.domain.viewer import MemberViewer
from tests.unit import test_api_library as library_api
from tests.unit import test_api_paper_list as paper_list_api
from tests.unit.test_library_domain import FACTS
from tests.unit.test_paper_row_excluded import ROOT

QUESTION = "遠距團隊如何採用協作平台？"


def test_facts_default_to_no_question() -> None:
    assert FACTS.summary_research_question is None
    assert PaperRow.from_facts(FACTS, "misq").summary_research_question is None


def test_from_facts_carries_the_question() -> None:
    facts = dataclasses.replace(FACTS, summary_research_question=QUESTION)

    row = PaperRow.from_facts(facts, "misq")

    assert row.summary_research_question == QUESTION
    assert row.model_dump(mode="json")["summary_research_question"] == QUESTION


@dataclass
class _ListWithQuestion(paper_list_api.FakePaperList):
    def list_page(
        self, viewer: MemberViewer, filters: PaperListFilters, after: PaperListCursor | None
    ) -> PaperListPage:
        page = super().list_page(viewer, filters, after)
        rows = tuple(
            dataclasses.replace(row, summary_research_question=QUESTION) for row in page.rows
        )
        return dataclasses.replace(page, rows=rows)


def test_paper_list_response_carries_the_question() -> None:
    response = paper_list_api._get(paper_list_api._client(_ListWithQuestion().routes()))

    assert response.status_code == 200
    (item,) = response.json()["items"]
    assert item == {**paper_list_api.ROW_JSON, "summary_research_question": QUESTION}


@dataclass
class _LibraryWithQuestion(library_api.FakeLibrary):
    def list_page(self, viewer: MemberViewer, after: LibraryCursor | None) -> LibraryPage:
        page = super().list_page(viewer, after)
        entries = tuple(
            LibraryEntry(
                item=entry.item,
                paper=dataclasses.replace(entry.paper, summary_research_question=QUESTION),
            )
            for entry in page.entries
        )
        return dataclasses.replace(page, entries=entries)


def test_library_response_carries_the_question() -> None:
    response = library_api._send(
        library_api._client(_LibraryWithQuestion()), "GET", "/api/v1/library", origin=None
    )

    assert response.status_code == 200
    (item,) = response.json()["items"]
    expected = library_api.ENTRY_JSON["paper"]
    assert isinstance(expected, dict)
    assert item["paper"] == {**expected, "summary_research_question": QUESTION}


def test_openapi_field_is_required_nullable_and_the_same_type_as_the_paper_page() -> None:
    document = json.loads((ROOT / "openapi.json").read_text(encoding="utf-8"))
    schemas = document["components"]["schemas"]
    row = schemas["PaperRow"]
    content = schemas["ZhSummaryContent"]

    assert "summary_research_question" in row["required"]
    field = dict(row["properties"]["summary_research_question"])
    page_field = dict(content["properties"]["research_question"])
    field.pop("title")
    page_field.pop("title")
    assert field == page_field == {"anyOf": [{"type": "string"}, {"type": "null"}]}
    # 模型的型別也一樣（同一個註記，不另訂長度或字元規則）。
    assert (
        PaperRow.model_fields["summary_research_question"].annotation
        == ZhSummaryContent.model_fields["research_question"].annotation
    )
    assert PaperRowFacts.__dataclass_fields__["summary_research_question"].default is None
