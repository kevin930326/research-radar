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
from radar.entrypoints.api.web import security_headers
from tests.permissions.framework import (
    STREAM_FIXED_HEADERS,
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


def fixed_headers() -> list[tuple[str, str]]:
    """端點真的會送的標頭：固定的三個、全站安全標頭、request ID。"""
    return [
        *STREAM_FIXED_HEADERS.items(),
        *security_headers().items(),
        ("x-request-id", "0123abcd"),
    ]


def stream(
    body: bytes,
    *,
    status: int = 200,
    media: str = "text/event-stream",
    headers: list[tuple[str, str]] | None = None,
) -> Response:
    if headers is None:
        headers = [
            (name, f"{media}; charset=utf-8" if name == "content-type" else value)
            for name, value in fixed_headers()
        ]
    response = Response(status, headers=headers, content=body)
    # 真的串流回應沒有 content-length（邊產生邊送）；httpx 依 `content` 自動補的拿掉。
    response.headers.pop("content-length", None)
    return response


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


# --- 第四次複查補的：路由與狀態的值、註解、換行、結尾、重複鍵 ---------------------------------


@pytest.mark.parametrize(
    "events",
    [
        [("status", {"code": "searching"}), ("route", {"route": "answer"}), HIDDEN[2]],
        [HIDDEN[0], ("status", {"code": "composing"}), HIDDEN[1], HIDDEN[2]],
        [HIDDEN[0], HIDDEN[0], HIDDEN[1], HIDDEN[2]],
        [HIDDEN[1], HIDDEN[0], HIDDEN[2]],
        [HIDDEN[1], HIDDEN[2]],
    ],
    ids=["route-answer", "composing", "status-twice", "swapped", "no-status"],
)
def test_the_other_members_stream_must_be_exactly_searching_not_found_done(
    events: list[tuple[str, dict[str, Any]]],
) -> None:
    with pytest.raises(AssertionError, match="status（searching）、route（not_found）"):
        assert_stream_hidden_from_other_member(stream(sse(*events)))


@pytest.mark.parametrize(
    "body",
    [
        b": a private abstract sentence\n\n" + sse(*HIDDEN),  # 別的註解
        b": keep-alive extra\n\n" + sse(*HIDDEN),
        sse(*HIDDEN).replace(b"}\n\n", b"}\r\n\n", 1),  # \r（JSON 本身容得下結尾的 \r）
        sse(*HIDDEN)[:-2],  # 最後一段沒有空行
        sse(*HIDDEN)[:-1],
    ],
    ids=["other-comment", "keep-alive-with-extra", "carriage-return", "no-final-blank", "half"],
)
def test_comments_line_breaks_and_the_final_blank_line_are_strict(body: bytes) -> None:
    with pytest.raises(AssertionError):
        assert_stream_hidden_from_other_member(stream(body))


def test_duplicate_json_keys_are_rejected() -> None:
    # 前面帶論文、後面同名的空清單會蓋掉它：解析時就要擋（第四次複查 H3）。
    item = {"paper_id": str(PAPER_ID), "cited_by_count": 3, "publication_year": 2}
    data = (
        '{"dropped_citations":0,"grounded":false,"provenance":null,'
        f'"no_abstract":[{json.dumps(item)}],"no_abstract":[]}}'
    )
    body = sse(HIDDEN[0], HIDDEN[1]) + f"event: done\ndata: {data}\n\n".encode()

    with pytest.raises(AssertionError, match="重複的鍵"):
        assert_stream_hidden_from_other_member(stream(body))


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


OWNER_CITATION = ("citation", {"kind": "citation", "number": 1, "paper_id": str(PAPER_ID)})
OWNER_DONE = ("done", {**EMPTY_DONE, "grounded": True, "provenance": PROVENANCE})


def test_an_error_in_the_owner_stream_is_not_a_valid_control_even_with_a_done() -> None:
    # 有出處、最後也有 done，只差中間一個 error：失敗原因一定是 error（審查第四次複查 M3）。
    body = sse(HIDDEN[0], OWNER_CITATION, ("error", {"code": "internal_error"}), OWNER_DONE)

    with pytest.raises(AssertionError, match="對照失敗：成員 A 的串流有 error"):
        assert_stream_visible_to_owner(stream(body))


def test_the_owner_stream_without_a_done_is_not_a_valid_control() -> None:
    with pytest.raises(AssertionError, match="對照失敗"):
        assert_stream_visible_to_owner(stream(sse(HIDDEN[0], OWNER_CITATION)))


def test_the_owner_stream_with_two_done_is_not_a_valid_control() -> None:
    body = sse(HIDDEN[0], OWNER_CITATION, OWNER_DONE, OWNER_DONE)

    with pytest.raises(AssertionError, match="剛好一個 done"):
        assert_stream_visible_to_owner(stream(body))


# --- 第五次複查補的：B 的串流的標頭只能是固定的那幾個（H4） --------------------------------------


def _with(headers: list[tuple[str, str]]) -> Response:
    return stream(sse(*HIDDEN), headers=headers)


def test_an_extra_header_in_the_other_members_stream_fails() -> None:
    with pytest.raises(AssertionError, match="多了標頭"):
        assert_stream_hidden_from_other_member(_with([*fixed_headers(), ("x-result-count", "1")]))


def test_a_changed_fixed_header_value_fails() -> None:
    headers = [
        (name, "no-store, no-transform, owner=1" if name == "cache-control" else value)
        for name, value in fixed_headers()
    ]

    with pytest.raises(AssertionError, match="值不是固定的"):
        assert_stream_hidden_from_other_member(_with(headers))


def test_a_repeated_header_fails() -> None:
    with pytest.raises(AssertionError, match="重複的標頭"):
        assert_stream_hidden_from_other_member(
            _with([*fixed_headers(), ("x-accel-buffering", "no")])
        )


def test_a_missing_fixed_header_fails() -> None:
    headers = [(name, value) for name, value in fixed_headers() if name != "x-accel-buffering"]

    with pytest.raises(AssertionError, match="少了固定的標頭"):
        assert_stream_hidden_from_other_member(_with(headers))


@pytest.mark.parametrize("request_id", [None, "has space", "x" * 65])
def test_the_request_id_must_be_there_and_well_formed(request_id: str | None) -> None:
    headers = [(name, value) for name, value in fixed_headers() if name != "x-request-id"]
    if request_id is not None:
        headers.append(("x-request-id", request_id))

    with pytest.raises(AssertionError, match=r"(?i)x-request-id"):
        assert_stream_hidden_from_other_member(_with(headers))
