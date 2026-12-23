"""本機 API 測試用的假回應，和伺服器真的形狀一樣（Story 15.1、ADR-0084）。

用戶端多的欄位略過、只讀自己要的，所以 `tests/local_api_support.py` 手寫的回應就算和伺服器對不上，
用戶端的測試還是綠的。這裡拿伺服器的合約模型驗一次（多一欄、少一欄都不收）；產品程式不用伺服器的
模型。
"""

import json
import uuid

import pytest
from pydantic import BaseModel

from radar.domain.contracts import QaStreamEvents
from radar.entrypoints.api.auth import FakeLoginOptionsResponse
from radar.entrypoints.api.paper_list import PaperListResponse
from radar.entrypoints.api.papers import PaperPageResponse
from tests.local_api_support import (
    MEMBER,
    OTHER_MEMBER,
    PAPER_A,
    PAPER_B,
    cite,
    done,
    event,
    login_options,
    paper_list,
    paper_page,
    route,
    row,
    text,
)

NOT_READY = {"state": "pending_batch", "value": None, "provenance": None}


@pytest.mark.parametrize(
    ("model", "body"),
    [
        (PaperPageResponse, json.dumps(paper_page())),
        (
            PaperPageResponse,
            json.dumps(paper_page(abstract=None, zh_summary=NOT_READY, classification=NOT_READY)),
        ),
        (PaperListResponse, paper_list(row(PAPER_B, doi=None, doi_url=None), row(PAPER_A)).content),
        (PaperListResponse, paper_list().content),
        (FakeLoginOptionsResponse, login_options(MEMBER, OTHER_MEMBER).content),
        (FakeLoginOptionsResponse, login_options().content),
    ],
)
def test_the_fake_replies_have_the_shape_of_the_server(
    model: type[BaseModel], body: str | bytes
) -> None:
    model.model_validate_json(body)


@pytest.mark.parametrize(
    "sent",
    [
        event("status", {"code": "searching"}),
        event("status", {"code": "composing"}),
        *(route(name) for name in ("answer", "not_found", "research_question", "retrieval_only")),
        route("count_redirect", "e_commerce"),
        text("會"),
        cite(1, uuid.UUID(int=5)),
        done(),
        done(grounded=False, provenance=None, remaining_questions=None),
        event("error", {"code": "llm_timeout"}),
    ],
)
def test_the_fake_stream_events_have_the_shape_of_the_server(sent: str) -> None:
    name, data = sent.removesuffix("\n\n").split("\n")
    model = QaStreamEvents.model_fields[name.removeprefix("event: ")].annotation

    assert model is not None
    model.model_validate_json(data.removeprefix("data: "))
