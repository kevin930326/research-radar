"""本機 API 用戶端的問答：把串流收完整段（Story 15.1、ADR-0084）。

照 `docs/runs/mcp-1225/TASK.md` 附表逐列驗（每一條測試的註解寫是附表的哪一列）。用假的傳輸層，不連
網路、不呼叫模型；串流的每一段字都是測試自己編的。
"""

import json
import uuid
from collections.abc import Iterator
from typing import Any

import httpx2
import pytest

from radar.adapters.local_api.qa_stream import SseMessage, SseReader
from radar.domain.local_api import (
    LocalApiError,
    LocalApiProblem,
    LocalCitation,
    LocalQaDailyLimit,
    LocalQaReply,
)
from radar.domain.qa import QaRoute
from tests.local_api_support import (
    BASE_URL,
    LOGIN,
    MEMBER,
    PAPER_A,
    PAPER_B,
    PAPERS,
    PROVENANCE,
    QA,
    FakeServer,
    Reply,
    cite,
    client_for,
    done,
    event,
    logged_in,
    problem,
    route,
    signed_in_server,
    stream,
    text,
)

QUESTION = "信任會不會提高忠誠度"
CANARY = "canary-partial-answer"


def ask_with(server: FakeServer, **config: Any) -> LocalQaReply | LocalQaDailyLimit:
    with client_for(server, **config) as client:
        return client.ask(QUESTION)


def answer_of(*parts: str) -> LocalQaReply:
    """一條串流收完的結果。"""
    result = ask_with(signed_in_server().on("POST", QA, stream(*parts)))
    assert isinstance(result, LocalQaReply)
    return result


def failed(server: FakeServer, **config: Any) -> LocalApiError:
    """問一題會失敗；例外裡看不到收到一半的字。"""
    with pytest.raises(LocalApiError) as caught:
        ask_with(server, **config)
    assert CANARY not in f"{caught.value!r} {vars(caught.value)}"
    assert caught.value.__context__ is None
    return caught.value


def failed_stream(*parts: str) -> LocalApiError:
    server = signed_in_server().on("POST", QA, stream(*parts))
    error = failed(server)
    assert len(server.calls(QA)) == 1  # 開了串流之後一律不重送
    return error


# --- 送出去的請求 -------------------------------------------------------------------------------


def test_the_question_is_sent_once_with_the_tracked_scope() -> None:
    server = signed_in_server().on("POST", QA, stream(route("not_found"), done(grounded=False)))

    ask_with(server)

    [request] = [request for request in server.requests if request.url.path == QA]
    assert json.loads(request.content) == {"question": QUESTION, "scope": "tracked"}
    assert request.headers.get_list("Origin") == [BASE_URL]
    assert request.headers.get_list("X-Radar-Expected-Member") == [str(MEMBER)]
    assert request.headers["Accept"] == "text/event-stream"


def test_the_stream_waits_the_configured_idle_time() -> None:
    server = signed_in_server().on("POST", QA, stream(route("not_found"), done(grounded=False)))

    ask_with(server)

    timeouts = {
        request.url.path: request.extensions["timeout"]["read"] for request in server.requests
    }
    assert timeouts == {LOGIN: 30, QA: 60}


# --- 開串流之前 ---------------------------------------------------------------------------------


def test_a_401_before_the_stream_logs_in_again_and_asks_once_more() -> None:
    # 附表「開串流前回 401」。
    server = signed_in_server().on(
        "POST",
        QA,
        problem(401, "not_authenticated"),
        stream(route("answer"), text("會"), cite(1, PAPER_A), done()),
    )
    server.on("POST", LOGIN, logged_in("first-session"), logged_in("second-session"))

    result = ask_with(server)

    assert isinstance(result, LocalQaReply)
    assert result.answer == "會[1]"
    asked = [request for request in server.requests if request.url.path == QA]
    assert [request.headers["Cookie"].partition("=")[2] for request in asked] == [
        "first-session",
        "second-session",
    ]


def test_a_second_401_is_a_login_failure() -> None:
    server = signed_in_server().on("POST", QA, problem(401, "not_authenticated"))

    error = failed(server)

    assert (error.problem, error.maybe_recorded) == (LocalApiProblem.LOGIN_FAILED, False)
    assert len(server.calls(QA)) == 2


@pytest.mark.parametrize(("answers", "sent"), [([False], 0), ([True, False], 1)])
def test_a_question_no_longer_wanted_is_not_sent(answers: list[bool], sent: int) -> None:
    """每一次送出之前都問一次還要不要：第一次、401 重新登入之後那一次。"""
    server = signed_in_server().on("POST", QA, problem(401, "not_authenticated"))
    waiting = list(answers)
    logins: list[int] = []

    def still_wanted() -> bool:
        logins.append(server.calls().count(("POST", LOGIN)))
        return waiting.pop(0)

    with client_for(server) as client, pytest.raises(LocalApiError) as caught:
        client.ask(QUESTION, still_wanted=still_wanted)

    assert (caught.value.problem, caught.value.maybe_recorded) == (
        LocalApiProblem.QA_INCOMPLETE,
        False,
    )
    assert len(server.calls(QA)) == sent
    # 登入做完、正要送的時候才問，不是一開始就問。
    assert logins == list(range(1, sent + 2))


def test_todays_questions_used_up_is_its_own_result() -> None:
    # 附表「429 qa_daily_limit_reached」。
    server = signed_in_server().on("POST", QA, problem(429, "qa_daily_limit_reached"))

    result = ask_with(server)

    assert result == LocalQaDailyLimit()
    assert result.remaining_questions == 0
    assert len(server.calls(QA)) == 1


@pytest.mark.parametrize(
    ("reply", "expected", "maybe_recorded"),
    [
        # 附表「409 member_changed」「429 request_rejected、503、422、403、其他狀態、連不上」。
        (problem(409, "member_changed"), LocalApiProblem.MEMBER_CHANGED, False),
        (problem(429, "request_rejected"), LocalApiProblem.BUSY, False),
        (problem(429, "something_new"), LocalApiProblem.SERVER_ERROR, False),
        (problem(503, "qa_not_configured"), LocalApiProblem.QA_NOT_CONFIGURED, False),
        (
            problem(503, "search_embedding_unavailable"),
            LocalApiProblem.SEARCH_UNAVAILABLE,
            False,
        ),
        (problem(422, "request_invalid"), LocalApiProblem.TEXT_REJECTED, False),
        (problem(403, "origin_rejected"), LocalApiProblem.ORIGIN_REJECTED, False),
        (problem(500, "internal_error"), LocalApiProblem.SERVER_ERROR, False),
        (httpx2.Response(502, content=b"<html>"), LocalApiProblem.SERVER_ERROR, False),
        (httpx2.ConnectError("x"), LocalApiProblem.UNREACHABLE, False),
        (httpx2.ConnectTimeout("x"), LocalApiProblem.UNREACHABLE, False),
        # 送出去了才失敗：可能已經記了一筆。
        (httpx2.ReadTimeout("x"), LocalApiProblem.QA_INCOMPLETE, True),
        (httpx2.WriteTimeout("x"), LocalApiProblem.QA_INCOMPLETE, True),
        (httpx2.ReadError("x"), LocalApiProblem.QA_INCOMPLETE, True),
        (httpx2.WriteError("x"), LocalApiProblem.QA_INCOMPLETE, True),
        # 還沒回標頭就正常關掉連線。
        (httpx2.RemoteProtocolError("x"), LocalApiProblem.QA_INCOMPLETE, True),
    ],
)
def test_other_failures_are_told_apart_and_never_sent_again(
    reply: Reply, expected: LocalApiProblem, maybe_recorded: bool
) -> None:
    server = signed_in_server().on("POST", QA, reply)

    error = failed(server)

    assert (error.problem, error.maybe_recorded) == (expected, maybe_recorded)
    assert len(server.calls(QA)) == 1


@pytest.mark.parametrize("content_type", ["application/json", "text/event-streams", ""])
def test_a_200_that_is_not_a_stream(content_type: str) -> None:
    # 附表「200 但不是 text/event-stream」。
    whole = (route("answer"), text(CANARY), cite(1, PAPER_A), done())
    server = signed_in_server().on("POST", QA, stream(*whole, content_type=content_type))

    assert failed(server).problem is LocalApiProblem.RESPONSE_INVALID


def test_a_compressed_stream_is_not_read() -> None:
    reply = httpx2.Response(
        200,
        content=iter([b"x"]),
        headers={"Content-Type": "text/event-stream", "Content-Encoding": "gzip"},
    )

    error = failed(signed_in_server().on("POST", QA, reply))

    assert error.problem is LocalApiProblem.RESPONSE_INVALID


# --- 答出來 -------------------------------------------------------------------------------------


def test_a_grounded_answer_is_given_whole() -> None:
    # 附表「done，route=answer，grounded 是真、至少一個出處、有 provenance」、「status 事件」、
    # 「dropped_citations」、「done.remaining_questions」。
    result = answer_of(
        ": keep-alive\n\n",
        event("status", {"code": "searching"}),
        event("status", {"code": "composing"}),
        route("answer"),
        text("信任會提高忠誠度 "),
        cite(1, PAPER_A),
        text("。\n\n滿意度也是 "),
        cite(2, PAPER_B),
        text("。"),
        done(dropped_citations=2, remaining_questions=7),
    )

    assert result == LocalQaReply(
        route=QaRoute.ANSWER,
        answer="信任會提高忠誠度 [1]。\n\n滿意度也是 [2]。",
        citations=(LocalCitation(1, PAPER_A), LocalCitation(2, PAPER_B)),
        dropped_citations=2,
        topic_key=None,
        remaining_questions=7,
    )


def test_citations_are_numbered_again_by_first_appearance_one_per_paper() -> None:
    # 附表「出處編號」：伺服器跳號、同一篇有兩個編號。
    result = answer_of(
        route("answer"),
        text("甲"),
        cite(7, PAPER_B),
        text("乙"),
        cite(3, PAPER_A),
        cite(9, PAPER_B),
        cite(7, PAPER_B),
        done(),
    )

    assert result.answer == "甲[1]乙[2][1][1]"
    assert result.citations == (LocalCitation(1, PAPER_B), LocalCitation(2, PAPER_A))


@pytest.mark.parametrize("remaining", [None, 0])
def test_remaining_questions_may_be_unknown(remaining: int | None) -> None:
    result = answer_of(
        route("answer"), text("會"), cite(1, PAPER_A), done(remaining_questions=remaining)
    )

    assert result.remaining_questions == remaining


@pytest.mark.parametrize(
    "parts",
    [
        (route("answer"), text(CANARY), cite(1, PAPER_A), done(grounded=False)),
        (route("answer"), text(CANARY), done(grounded=True)),
        (route("answer"), text(CANARY), done(grounded=False, dropped_citations=3)),
        (route("answer"), text(CANARY), cite(1, PAPER_A), done(grounded=False, provenance=None)),
    ],
)
def test_an_answer_without_support_becomes_not_found_without_any_text(
    parts: tuple[str, ...],
) -> None:
    # 附表「route=answer，但 grounded 是否或一個出處都沒有」。
    result = answer_of(*parts)

    assert result == LocalQaReply(
        route=QaRoute.NOT_FOUND,
        answer=None,
        citations=(),
        dropped_citations=None,
        topic_key=None,
        remaining_questions=99,
    )


@pytest.mark.parametrize(
    ("name", "topic_key", "given"),
    [
        # 附表「not_found」「count_redirect」「research_question」「retrieval_only」。
        ("not_found", None, None),
        ("count_redirect", "e_commerce", "e_commerce"),
        ("count_redirect", None, None),
        ("research_question", None, None),
        ("retrieval_only", None, None),
        # 主題只跟著 count_redirect。
        ("not_found", "e_commerce", None),
    ],
)
def test_other_routes_only_give_the_route(
    name: str, topic_key: str | None, given: str | None
) -> None:
    server = signed_in_server().on(
        "POST",
        QA,
        stream(
            route(name, topic_key),
            done(grounded=False, provenance=None, dropped_citations=1, remaining_questions=None),
        ),
    )

    result = ask_with(server)

    assert result == LocalQaReply(
        route=QaRoute(name),
        answer=None,
        citations=(),
        dropped_citations=None,
        topic_key=given,
        remaining_questions=None,
    )
    # retrieval_only 補的那一次搜尋由呼叫的人做，用戶端不自己加。
    assert server.calls(PAPERS) == []


def test_unknown_events_and_extra_fields_are_skipped() -> None:
    # 附表「認不得的事件名稱」；no_abstract 清單這一版不給，內容不看。
    result = answer_of(
        event("something_new", "not json"),
        "data: 沒有名稱的事件\n\n",
        event("status", {"code": "a_new_code"}),
        route("answer"),
        event("text", {"text": "會", "extra": 1}),
        cite(1, PAPER_A),
        done(no_abstract="not a list", extra=[1]),
    )

    assert result.answer == "會[1]"


def test_nothing_after_done_is_read() -> None:
    result = answer_of(
        route("answer"), text("會"), cite(1, PAPER_A), done(), text("後面的字"), event("error", {})
    )

    assert result.answer == "會[1]"


# --- 沒有完成 -----------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "parts",
    [
        (event("error", {"code": "llm_timeout"}),),
        (route("answer"), text(CANARY), cite(1, PAPER_A), event("error", {"code": "llm_timeout"})),
        (route("answer"), text(CANARY), event("error", "not json")),
        (route("answer"), text(CANARY), cite(1, PAPER_A), event("error", {"code": "x"}), done()),
    ],
)
def test_an_error_event_gives_no_text(parts: tuple[str, ...]) -> None:
    # 附表「error 事件」。伺服器送 `error` 時沒有存紀錄，不說「可能已經記了一筆」。
    error = failed_stream(*parts)

    assert (error.problem, error.maybe_recorded) == (LocalApiProblem.QA_INCOMPLETE, False)


@pytest.mark.parametrize(
    "parts",
    [
        (),
        (": keep-alive\n\n",),
        (route("answer"), text(CANARY), cite(1, PAPER_A)),
        # done 那一段沒有收完（少了最後的空行）。
        (route("answer"), text(CANARY), cite(1, PAPER_A), done().removesuffix("\n")),
    ],
)
def test_a_stream_that_ends_before_done(parts: tuple[str, ...]) -> None:
    # 附表「done 之前斷線」。
    error = failed_stream(*parts)

    assert (error.problem, error.maybe_recorded) == (LocalApiProblem.QA_INCOMPLETE, True)


@pytest.mark.parametrize(
    "broken", [httpx2.ReadError, httpx2.ReadTimeout, httpx2.RemoteProtocolError]
)
def test_a_stream_that_breaks_or_goes_quiet_is_never_sent_again(
    broken: type[httpx2.TransportError],
) -> None:
    # 附表「done 之前斷線、60 秒沒有任何資料」。
    def reply() -> httpx2.Response:
        def body() -> Iterator[bytes]:
            yield (route("answer") + text(CANARY) + cite(1, PAPER_A)).encode()
            raise broken(CANARY)

        return httpx2.Response(200, content=body(), headers={"Content-Type": "text/event-stream"})

    server = signed_in_server().on("POST", QA, reply)

    error = failed(server)

    assert (error.problem, error.maybe_recorded) == (LocalApiProblem.QA_INCOMPLETE, True)
    assert len(server.calls(QA)) == 1


def test_a_stream_over_the_limit_is_stopped() -> None:
    # 附表「整段超過 2,000,000 位元組」（用小一點的上限）；剛好到上限還可以。
    whole = route("answer") + text("會") + cite(1, PAPER_A) + done()
    size = len(whole.encode())
    padding = ": " + "x" * (2048 - size - 3) + "\n"
    assert len((padding + whole).encode()) == 2048

    fits = signed_in_server().on("POST", QA, stream(padding, whole))
    assert isinstance(ask_with(fits, qa_max_response_bytes=2048), LocalQaReply)

    over = signed_in_server().on("POST", QA, stream(":" + padding, whole))
    error = failed(over, qa_max_response_bytes=2048)
    assert (error.problem, error.maybe_recorded) == (LocalApiProblem.QA_INCOMPLETE, True)


# --- 看不懂 -------------------------------------------------------------------------------------


def _bad_text(data: Any) -> tuple[str, ...]:
    return (route("answer"), text(CANARY), cite(1, PAPER_A), event("text", data), done())


def _bad_cite(**changes: Any) -> tuple[str, ...]:
    data = {"kind": "citation", "number": 2, "paper_id": str(PAPER_B)} | changes
    return (route("answer"), text(CANARY), cite(1, PAPER_A), event("citation", data), done())


def _bad_done(**changes: Any) -> tuple[str, ...]:
    return (route("answer"), text(CANARY), cite(1, PAPER_A), done(**changes))


@pytest.mark.parametrize(
    "parts",
    [
        # 附表「route 出現第二次，或 done 之前沒有 route」。
        (route("answer"), text(CANARY), cite(1, PAPER_A), route("answer"), done()),
        (route("answer"), route("not_found"), done()),
        (done(),),
        (event("status", {"code": "searching"}), done(grounded=False)),
        # 附表「route 不是 answer 卻收到 text 或 citation」（含還沒有 route）。
        (text(CANARY), route("answer"), cite(1, PAPER_A), done()),
        (cite(1, PAPER_A), route("answer"), text(CANARY), done()),
        (route("not_found"), text(CANARY), done(grounded=False)),
        (route("research_question"), cite(1, PAPER_A), done(grounded=False)),
        # 附表「同一個出處編號指到兩篇論文」。
        (route("answer"), text(CANARY), cite(1, PAPER_A), cite(1, PAPER_B), done()),
        # 附表「欄位型別不對、JSON 壞掉、空字串的 text」。
        (event("route", "{not json"), done()),
        (event("route", {"route": "a_new_route"}), done()),
        (event("route", {"route": "count_redirect", "topic_key": ""}), done()),
        (event("route", {}), done()),
        (event("status", "{not json"), route("answer"), text(CANARY), cite(1, PAPER_A), done()),
        _bad_text({"kind": "text", "text": ""}),
        _bad_text({"kind": "text", "text": 5}),
        _bad_text({"kind": "citation", "text": "x"}),
        _bad_text({"kind": "text"}),
        _bad_text([]),
        _bad_text('{"kind": "text", "text": "\\ud800"}'),
        _bad_cite(number=0),
        _bad_cite(number="2"),
        _bad_cite(number=True),
        _bad_cite(kind="text"),
        _bad_cite(paper_id="not-an-id"),
        _bad_cite(paper_id=PAPER_B.hex),
        _bad_done(grounded="true"),
        _bad_done(grounded=1),
        _bad_done(dropped_citations=-1),
        _bad_done(dropped_citations=None),
        _bad_done(remaining_questions=-1),
        _bad_done(remaining_questions="7"),
        _bad_done(provenance={}),
        _bad_done(provenance=PROVENANCE | {"human_verified": "no"}),
        _bad_done(provenance=PROVENANCE | {"generated_at": "someday"}),
        # 附表「route=answer 有出處但 provenance 是空值」。
        _bad_done(provenance=None),
    ],
)
def test_a_stream_of_the_wrong_shape_gives_no_text(parts: tuple[str, ...]) -> None:
    error = failed_stream(*parts)

    assert (error.problem, error.maybe_recorded) == (LocalApiProblem.RESPONSE_INVALID, True)


def test_bytes_that_are_not_utf8_are_refused() -> None:
    whole = (route("answer") + text("會") + cite(1, PAPER_A) + done()).encode()
    reply = httpx2.Response(
        200,
        content=whole.replace("會".encode(), b"\xff"),
        headers={"Content-Type": "text/event-stream"},
    )

    error = failed(signed_in_server().on("POST", QA, reply))

    assert error.problem is LocalApiProblem.RESPONSE_INVALID


# --- 拆事件 -------------------------------------------------------------------------------------


@pytest.mark.parametrize("newline", ["\n", "\r\n"])
def test_the_same_stream_cut_anywhere_gives_the_same_answer(newline: str) -> None:
    # 切成一個位元組一塊：中文字、事件、行尾都會被切開。
    # 開頭的 BOM 緊接著第一個事件：沒略過的話，那個事件會認不得。
    whole = "\ufeff" + route("answer") + ": keep-alive\n\n" + text("信任會") + cite(4, PAPER_A)
    data = (whole + done()).replace("\n", newline).encode()

    def reply() -> httpx2.Response:
        return httpx2.Response(
            200,
            content=(data[at : at + 1] for at in range(len(data))),
            headers={"Content-Type": "Text/Event-Stream"},
        )

    result = ask_with(signed_in_server().on("POST", QA, reply))

    assert isinstance(result, LocalQaReply)
    assert result.answer == "信任會[1]"


def test_reader_joins_data_lines_and_ignores_comments_and_other_fields() -> None:
    reader = SseReader()

    assert reader.push("id: 7\nevent:route\n: note\ndata: a\nda") == []
    assert reader.push("ta:  b\ndata\n") == []
    assert reader.push("\n\nevent: x\n\ndata: y\n\n") == [
        SseMessage("route", "a\n b\n"),
        SseMessage("", "y"),
    ]


def test_an_event_does_not_show_its_data_in_repr() -> None:
    [message] = SseReader().push(text(CANARY))

    assert CANARY in message.data
    assert CANARY not in repr(message)


def test_every_paper_id_in_the_result_is_a_uuid() -> None:
    result = answer_of(route("answer"), text("會"), cite(1, PAPER_A), done())

    assert all(isinstance(item.paper_id, uuid.UUID) for item in result.citations)


def test_asking_again_after_a_failure_reuses_the_login() -> None:
    server = signed_in_server().on(
        "POST",
        QA,
        stream(route("answer"), text(CANARY)),
        stream(route("not_found"), done(grounded=False)),
    )

    with client_for(server) as client:
        with pytest.raises(LocalApiError):
            client.ask(QUESTION)
        client.ask(QUESTION)

    assert server.calls().count(("POST", LOGIN)) == 1
