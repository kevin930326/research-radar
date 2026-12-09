"""權限框架的串流判定（`tests/permissions/framework.py` 檔尾那一節；Story 5.2、ADR-0072；Kevin
2026-12-09 決定 1「甲」）。

- 哪些端點走串流判定，看路由宣告的回應類別：正式的端點清單裡**只有** `POST /api/v1/qa`，其他端點
  走原本「404 或空清單」的判定。
- 成員 B 的「看不到」串流有多嚴：只准 `status`、`route`、`done`；`done` 剛好一個、在最後、不帶論文
  與來歷；格式不對、名稱不認得、內容通不過模型都失敗。
- 成員 A 的對照：要有出處、正常結束。
回應全是測試自己組的位元組，不打任何端點。
"""

import json
import uuid
from datetime import UTC, datetime
from typing import Any

import pytest
from httpx2 import Response

from radar.entrypoints.api.openapi import build_schema_app
from tests.permissions.framework import (
    Endpoint,
    assert_stream_hidden_from_other_member,
    assert_stream_visible_to_owner,
    endpoints_in_openapi,
    is_stream_endpoint,
    stream_events,
)

QA = Endpoint("POST", "/api/v1/qa")
PAPER_ID = uuid.UUID("00000000-0000-4000-8000-000000000001")
EMPTY_DONE: dict[str, Any] = {
    "dropped_citations": 0,
    "grounded": False,
    "provenance": None,
    "no_abstract": [],
}
PROVENANCE = {
    "model": "fake-model",
    "generated_at": datetime(2026, 12, 9, tzinfo=UTC).isoformat().replace("+00:00", "Z"),
    "input_kind": "abstract",
    "human_verified": False,
}


def sse(*events: tuple[str, dict[str, Any]], comment: bool = False) -> bytes:
    blocks = [f"event: {name}\ndata: {json.dumps(data)}\n\n" for name, data in events]
    if comment:
        blocks.insert(0, ": keep-alive\n\n")
    return "".join(blocks).encode()


def stream(body: bytes, *, status: int = 200, media: str = "text/event-stream") -> Response:
    return Response(status, headers={"content-type": f"{media}; charset=utf-8"}, content=body)


HIDDEN: list[tuple[str, dict[str, Any]]] = [
    ("status", {"code": "searching"}),
    ("route", {"route": "not_found", "topic_key": None}),
    ("done", EMPTY_DONE),
]


# --- 哪些端點走串流判定 ------------------------------------------------------------------------


def test_only_the_qa_endpoint_is_a_stream_endpoint() -> None:
    app = build_schema_app()
    streams = {
        endpoint
        for endpoint in endpoints_in_openapi(app.openapi())
        if is_stream_endpoint(app, endpoint)
    }

    assert streams == {QA}


def test_an_endpoint_that_is_not_in_the_route_table_is_not_a_stream() -> None:
    app = build_schema_app()

    assert not is_stream_endpoint(app, Endpoint("GET", "/api/v1/qa"))
    assert not is_stream_endpoint(app, Endpoint("POST", "/api/v1/nothing-here"))


# --- 成員 B：看不到 -----------------------------------------------------------------------------


def test_an_empty_stream_is_hidden() -> None:
    assert_stream_hidden_from_other_member(stream(sse(*HIDDEN, comment=True)))


@pytest.mark.parametrize(
    "extra",
    [
        ("citation", {"kind": "citation", "number": 1, "paper_id": str(PAPER_ID)}),
        ("text", {"kind": "text", "text": "某篇論文說"}),
        ("error", {"code": "internal_error"}),
    ],
    ids=lambda extra: extra[0],
)
def test_citation_text_or_error_in_the_other_members_stream_fails(
    extra: tuple[str, dict[str, Any]],
) -> None:
    body = sse(HIDDEN[0], HIDDEN[1], extra, HIDDEN[2])

    with pytest.raises(AssertionError, match=extra[0]):
        assert_stream_hidden_from_other_member(stream(body))


@pytest.mark.parametrize(
    "change",
    [
        {"no_abstract": [{"paper_id": str(PAPER_ID), "cited_by_count": 3, "publication_year": 2}]},
        {"grounded": True},
        {"dropped_citations": 1},
        {"provenance": PROVENANCE},
    ],
    ids=lambda change: next(iter(change)),
)
def test_a_done_that_carries_papers_or_a_model_call_fails(change: dict[str, Any]) -> None:
    body = sse(HIDDEN[0], HIDDEN[1], ("done", {**EMPTY_DONE, **change}))

    with pytest.raises(AssertionError, match="成員 B 的"):
        assert_stream_hidden_from_other_member(stream(body))


@pytest.mark.parametrize(
    "events",
    [
        HIDDEN[:2],  # 沒有 done
        [HIDDEN[0], HIDDEN[2], HIDDEN[1]],  # done 不在最後
        [*HIDDEN, HIDDEN[2]],  # 兩個 done
        [],  # 空的
    ],
    ids=["no-done", "done-not-last", "two-done", "empty"],
)
def test_done_must_be_exactly_one_and_last(events: list[tuple[str, dict[str, Any]]]) -> None:
    with pytest.raises(AssertionError, match="done"):
        assert_stream_hidden_from_other_member(stream(sse(*events)))


@pytest.mark.parametrize("status", [403, 404, 429, 503])
def test_anything_but_200_fails(status: int) -> None:
    with pytest.raises(AssertionError, match="200"):
        assert_stream_hidden_from_other_member(stream(sse(*HIDDEN), status=status))


def test_a_json_empty_list_is_not_an_empty_stream() -> None:
    body = json.dumps({"items": []}).encode()

    with pytest.raises(AssertionError, match="text/event-stream"):
        assert_stream_hidden_from_other_member(stream(body, media="application/json"))


@pytest.mark.parametrize(
    "body",
    [
        b"event: status\n\n",  # 少了 data
        b'data: {"code":"searching"}\n\n',  # 少了 event
        b'event: status\ndata: {"code":"searching"}\ndata: {}\n\n',  # 多一行
        b'event: secret\ndata: {"code":"searching"}\n\n',  # 不認得的名稱
        b"event: status\ndata: not-json\n\n",  # 不是 JSON
        b'event: status\ndata: {"code":"searching","paper":"x"}\n\n',  # 通不過模型（多欄位）
    ],
    ids=["no-data", "no-event", "extra-line", "unknown-name", "not-json", "extra-field"],
)
def test_malformed_events_fail(body: bytes) -> None:
    with pytest.raises((AssertionError, ValueError)):
        stream_events(stream(body))


# --- 成員 A：對照 -------------------------------------------------------------------------------


def test_the_owner_needs_a_citation_and_gets_its_paper_ids() -> None:
    body = sse(
        HIDDEN[0],
        ("route", {"route": "answer", "topic_key": None}),
        ("text", {"kind": "text", "text": "只有一篇 "}),
        ("citation", {"kind": "citation", "number": 1, "paper_id": str(PAPER_ID)}),
        ("done", {**EMPTY_DONE, "grounded": True, "provenance": PROVENANCE}),
    )

    assert assert_stream_visible_to_owner(stream(body)) == {str(PAPER_ID)}


def test_the_owner_without_a_citation_is_not_a_valid_control() -> None:
    with pytest.raises(AssertionError, match="對照失敗"):
        assert_stream_visible_to_owner(stream(sse(*HIDDEN)))


def test_the_owner_stream_that_ends_in_an_error_is_not_a_valid_control() -> None:
    body = sse(
        HIDDEN[0],
        ("citation", {"kind": "citation", "number": 1, "paper_id": str(PAPER_ID)}),
        ("error", {"code": "internal_error"}),
    )

    with pytest.raises(AssertionError, match="對照失敗"):
        assert_stream_visible_to_owner(stream(body))
