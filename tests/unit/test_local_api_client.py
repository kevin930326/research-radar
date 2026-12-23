"""本機 API 用戶端：登入、搜尋、讀一篇、重試與「不外洩」（Story 15.1、ADR-0084）。

用假的傳輸層（`httpx2.MockTransport`），不連網路。問答的每一種結果在
`test_local_api_qa.py`；真的走 HTTP 的在 `tests/integration/test_local_api_http.py`。
"""

import threading
import traceback
import uuid
from collections.abc import Callable, Iterator
from typing import Any
from urllib.parse import parse_qs

import httpx2
import pytest
import stamina
import structlog

from radar.adapters.local_api import LocalApiClient
from radar.domain.local_api import (
    LocalApiError,
    LocalApiProblem,
    LocalClassification,
    LocalMember,
    LocalZhSummary,
)
from tests.local_api_support import (
    BASE_URL,
    HOST,
    LOGIN,
    MEMBER,
    OTHER_MEMBER,
    PAPER_A,
    PAPER_B,
    PAPERS,
    QA,
    SESSION,
    FakeServer,
    cite,
    client_for,
    done,
    log_everything,
    logged_in,
    login_options,
    paper_list,
    paper_page,
    problem,
    route,
    row,
    session_cookie,
    signed_in_server,
    stream,
    text,
)

SEARCH_CANARY = "canary-search-words"
QUESTION_CANARY = "canary-question-words"
ANSWER_CANARY = "canary-answer-words"
TITLE_CANARY = "canary-title-words"


@pytest.fixture(autouse=True)
def fast_retries() -> Iterator[None]:
    """重試不等待，次數照設定。"""
    with stamina.set_testing(True, attempts=100, cap=True):
        yield


def failure(call: Callable[[], object]) -> LocalApiError:
    with pytest.raises(LocalApiError) as caught:
        call()
    return caught.value


# --- 五條路徑 -----------------------------------------------------------------------------------


def test_only_the_five_calls_are_ever_sent() -> None:
    server = (
        signed_in_server()
        .on("GET", PAPERS, paper_list(row()))
        .on("GET", f"{PAPERS}/{PAPER_A}", httpx2.Response(200, json=paper_page()))
        .on("POST", QA, stream(route("answer"), text("會"), cite(1, PAPER_A), done()))
    )

    with client_for(server) as client:
        client.list_members()
        client.search_papers("trust & loyalty?")
        client.read_paper(str(PAPER_A))
        client.ask("信任重要嗎")

    assert server.calls() == [
        ("GET", LOGIN),
        ("GET", LOGIN),
        ("POST", LOGIN),
        ("GET", f"{PAPERS}?q=trust+%26+loyalty%3F&scope=tracked"),
        ("GET", f"{PAPERS}/{PAPER_A}"),
        ("POST", QA),
    ]


def test_building_a_client_sends_nothing() -> None:
    server = signed_in_server()

    client_for(server).close()

    assert server.requests == []


@pytest.mark.parametrize(
    "paper_id",
    [
        "",
        "not-an-id",
        "..",
        "../auth/logout",
        f"{PAPER_A}/classification-fixes",
        f"{PAPER_A}?scope=personal",
        f"{PAPER_A}#x",
        f"{PAPER_A}/..",
        f"..%2F{PAPER_A}",
        f"{PAPER_A}\n",
        "me/../../me",
    ],
)
def test_a_bad_paper_id_is_never_sent(paper_id: str) -> None:
    server = signed_in_server()

    with client_for(server) as client:
        error = failure(lambda: client.read_paper(paper_id))

    assert (error.problem, str(error)) == ("paper_not_found", "paper_not_found")
    assert server.requests == []


@pytest.mark.parametrize(
    "written", [str(PAPER_A).upper(), PAPER_A.hex, f"{{{PAPER_A}}}", f"urn:uuid:{PAPER_A}"]
)
def test_the_url_is_built_from_the_parsed_id(written: str) -> None:
    server = signed_in_server().on(
        "GET", f"{PAPERS}/{PAPER_A}", httpx2.Response(200, json=paper_page())
    )

    with client_for(server) as client:
        assert client.read_paper(written).paper_id == PAPER_A

    assert server.calls()[-1] == ("GET", f"{PAPERS}/{PAPER_A}")


# --- 登入 ---------------------------------------------------------------------------------------


def test_the_first_call_logs_in_once_and_every_call_carries_the_session_and_the_member() -> None:
    server = signed_in_server().on("GET", PAPERS, paper_list())

    with client_for(server) as client:
        client.search_papers("trust")
        client.search_papers("loyalty")

    options, login, *searches = server.requests
    assert "Cookie" not in options.headers
    assert login.headers.get_list("Origin") == [BASE_URL]
    assert login.headers["Host"] == HOST
    assert login.content == f'{{"member_id":"{MEMBER}"}}'.encode()
    assert len(searches) == 2
    for request in searches:
        assert request.headers.get_list("Cookie") == [f"__Host-radar_session={SESSION}"]
        assert request.headers.get_list("X-Radar-Expected-Member") == [str(MEMBER)]


@pytest.mark.parametrize(
    "options",
    [
        problem(404, "not_found"),
        login_options(mode="access_admin"),
        login_options(MEMBER, mode="access_admin"),
    ],
)
def test_without_the_local_login_nothing_is_posted(options: httpx2.Response) -> None:
    server = FakeServer().on("GET", LOGIN, options)

    with client_for(server, member_id=MEMBER) as client:
        error = failure(lambda: client.search_papers("trust"))
        assert failure(client.list_members).problem is LocalApiProblem.LOCAL_LOGIN_OFF

    assert error.problem is LocalApiProblem.LOCAL_LOGIN_OFF
    assert {request.method for request in server.requests} == {"GET"}


def test_the_only_member_is_used_and_several_need_a_choice() -> None:
    server = FakeServer().on("GET", LOGIN, login_options(MEMBER, OTHER_MEMBER))

    with client_for(server) as client:
        assert client.list_members() == (
            LocalMember(MEMBER, "測試成員1"),
            LocalMember(OTHER_MEMBER, "測試成員2"),
        )
        assert failure(lambda: client.search_papers("x")).problem is LocalApiProblem.MEMBER_REQUIRED

    assert ("POST", LOGIN) not in server.calls()

    nobody = FakeServer().on("GET", LOGIN, login_options())
    with client_for(nobody) as client:
        assert failure(lambda: client.search_papers("x")).problem is LocalApiProblem.NO_MEMBERS


def test_the_chosen_member_is_used_and_kept_after_logging_in_again() -> None:
    # 一開始只有一位；重新登入時多了別人，還是用決定好的那一位。
    server = (
        FakeServer()
        .on("GET", LOGIN, login_options(MEMBER), login_options(OTHER_MEMBER, MEMBER))
        .on("POST", LOGIN, logged_in("first-session"), logged_in("second-session"))
        .on("GET", PAPERS, problem(401, "not_authenticated"), paper_list())
    )

    with client_for(server) as client:
        assert client.search_papers("trust") == ()

    posts = [request for request in server.requests if request.method == "POST"]
    assert [str(MEMBER).encode() in request.content for request in posts] == [True, True]
    searches = [request for request in server.requests if request.url.path == PAPERS]
    assert [request.headers["Cookie"].partition("=")[2] for request in searches] == [
        "first-session",
        "second-session",
    ]

    chosen = (
        FakeServer()
        .on("GET", LOGIN, login_options(MEMBER, OTHER_MEMBER))
        .on("POST", LOGIN, logged_in())
        .on("GET", PAPERS, paper_list())
    )
    with client_for(chosen, member_id=OTHER_MEMBER) as client:
        client.search_papers("trust")
    assert str(OTHER_MEMBER).encode() in chosen.requests[1].content


@pytest.mark.parametrize("path", [PAPERS, f"{PAPERS}/{PAPER_A}"])
def test_a_second_401_is_an_error(path: str) -> None:
    server = signed_in_server().on("GET", path, problem(401, "not_authenticated"))

    with client_for(server) as client:
        error = failure(
            lambda: (
                client.search_papers("trust") if path == PAPERS else client.read_paper(str(PAPER_A))
            )
        )

    assert error.problem is LocalApiProblem.LOGIN_FAILED
    assert len(server.calls(path)) == 2
    assert server.calls().count(("POST", LOGIN)) == 2


@pytest.mark.parametrize(
    ("reply", "expected"),
    [
        (problem(403, "origin_rejected"), LocalApiProblem.ORIGIN_REJECTED),
        (problem(403, "login_rejected"), LocalApiProblem.LOGIN_REJECTED),
        (problem(403, "admin_member_missing"), LocalApiProblem.LOGIN_REJECTED),
        (problem(404, "not_found"), LocalApiProblem.LOCAL_LOGIN_OFF),
        (problem(500, "internal_error"), LocalApiProblem.SERVER_ERROR),
        (httpx2.ConnectError("x"), LocalApiProblem.UNREACHABLE),
        (httpx2.ReadTimeout("x"), LocalApiProblem.TIMED_OUT),
        (httpx2.RemoteProtocolError("x"), LocalApiProblem.UNREACHABLE),
    ],
)
def test_a_refused_login_is_told_apart_and_not_sent_again(
    reply: httpx2.Response | Exception, expected: LocalApiProblem
) -> None:
    server = FakeServer().on("GET", LOGIN, login_options(MEMBER)).on("POST", LOGIN, reply)

    with client_for(server) as client:
        assert failure(lambda: client.search_papers("trust")).problem is expected

    assert server.calls().count(("POST", LOGIN)) == 1


@pytest.mark.parametrize(
    "cookies",
    [
        [],
        ["other=1; Path=/"],
        [session_cookie("")],
        [session_cookie("two words")],
        [session_cookie("a,b")],
        [session_cookie("é")],
        [session_cookie("a" * 513)],
        [session_cookie("one"), session_cookie("two")],
        ["__host-radar_session=lower-case-name; Path=/"],
    ],
)
def test_a_login_reply_without_exactly_one_clean_session_is_refused(cookies: list[str]) -> None:
    headers = [("Set-Cookie", cookie.encode()) for cookie in cookies]
    reply = httpx2.Response(
        200, json={"next": "/"}, headers=[(name.encode(), value) for name, value in headers]
    )
    server = FakeServer().on("GET", LOGIN, login_options(MEMBER)).on("POST", LOGIN, reply)

    with client_for(server) as client:
        error = failure(lambda: client.search_papers("trust"))

    assert error.problem is LocalApiProblem.RESPONSE_INVALID


def test_cookies_other_than_the_session_are_never_kept_or_sent() -> None:
    reply = httpx2.Response(
        200,
        json={"next": "/"},
        headers=[("Set-Cookie", session_cookie(SESSION)), ("Set-Cookie", "other=1; Path=/")],
    )
    server = signed_in_server().on("POST", LOGIN, reply)
    server.on("GET", PAPERS, problem(401, "not_authenticated"), paper_list())

    with client_for(server) as client:
        client.search_papers("trust")

    # 登入、搜尋（401）、再登入、再搜尋：重新登入的那兩個請求也不帶。
    session = [f"__Host-radar_session={SESSION}"]
    assert [request.headers.get_list("Cookie") for request in server.requests] == [
        *([], [], session),
        *([], [], session),
    ]


def test_threads_that_start_together_share_one_login() -> None:
    locked: list[bool] = []

    def options() -> httpx2.Response:
        # 登入的時候鎖要拿著，別的執行緒才進不來。直接看鎖，不用等別的執行緒撞進來。
        locked.append(client._login_lock.locked())
        return login_options(MEMBER)

    server = signed_in_server().on("GET", LOGIN, options).on("GET", PAPERS, paper_list())
    started = threading.Barrier(4)

    def work(client: LocalApiClient) -> None:
        started.wait(timeout=10)
        client.search_papers("trust")

    with client_for(server) as client:
        threads = [threading.Thread(target=work, args=(client,)) for _ in range(4)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=10)

    assert locked == [True]
    assert server.calls().count(("POST", LOGIN)) == 1
    assert len(server.calls(PAPERS)) == 4


def test_a_login_another_thread_already_renewed_is_reused() -> None:
    server = signed_in_server()

    with client_for(server) as client:

        def expired_for_both() -> httpx2.Response:
            # 這一個請求還沒收到 401 之前，另一條執行緒先收到、先換好了登入。
            other = threading.Thread(target=client.search_papers, args=("loyalty",))
            other.start()
            other.join(timeout=10)
            return problem(401, "not_authenticated")

        server.on(
            "GET", PAPERS, expired_for_both, problem(401, "not_authenticated"), paper_list(row())
        )
        rows = client.search_papers("trust")

    assert len(rows) == 1
    assert server.calls().count(("POST", LOGIN)) == 2
    assert len(server.calls(PAPERS)) == 4


# --- 搜尋 ---------------------------------------------------------------------------------------


def test_search_keeps_the_order_and_only_the_fields_it_needs() -> None:
    server = signed_in_server().on(
        "GET",
        PAPERS,
        paper_list(row(PAPER_B, title="第二篇在前", doi=None, doi_url=None), row(PAPER_A)),
    )

    with client_for(server) as client:
        rows = client.search_papers("trust")

    assert [item.paper_id for item in rows] == [PAPER_B, PAPER_A]
    first = rows[0]
    assert (first.title, first.authors, first.author_count) == (
        "第二篇在前",
        ("A. One", "B. Two", "C. Three"),
        5,
    )
    assert (first.publication_year, first.journal, first.journal_issn_l) == (
        2024,
        "misq",
        "0276-7783",
    )
    assert (first.doi, first.has_abstract) == (None, True)
    assert not hasattr(first, "in_my_library")
    query = parse_qs(server.requests[-1].url.query.decode())
    assert query == {"q": ["trust"], "scope": ["tracked"]}


def test_search_gives_at_most_twenty_and_never_one_outside_the_tracked_journals() -> None:
    many = [row(uuid.UUID(int=number)) for number in range(1, 26)]
    server = signed_in_server().on(
        "GET", PAPERS, paper_list(row(PAPER_B, in_scope=False), *many), paper_list()
    )

    with client_for(server) as client:
        rows = client.search_papers("trust")
        assert client.search_papers("trust") == ()

    assert [item.paper_id.int for item in rows] == list(range(1, 21))


# --- 讀一篇 -------------------------------------------------------------------------------------


def read(page: dict[str, Any]) -> Any:
    server = signed_in_server().on("GET", f"{PAPERS}/{PAPER_A}", httpx2.Response(200, json=page))
    with client_for(server) as client:
        return client.read_paper(str(PAPER_A))


def test_reading_a_paper_gives_the_record_the_abstract_and_the_ready_blocks() -> None:
    paper = read(paper_page())

    assert paper.title == "Made-up trust title"
    assert len(paper.authors) == 4
    assert (paper.volume, paper.issue, paper.first_page, paper.last_page) == ("48", "2", "1", "20")
    assert paper.abstract == "Trust increases loyalty."
    assert paper.zh_summary == LocalZhSummary("信任會不會提高忠誠度", "問卷", None, "會")
    assert paper.classification == LocalClassification(("e_commerce", "trust"), ("survey",))


def test_my_pdf_and_manual_entry_have_no_way_into_the_result() -> None:
    page = paper_page()
    assert "canary-my-file-name" in str(page)

    paper = read(page)

    everything = str({name: getattr(paper, name) for name in paper.__dataclass_fields__})
    assert "canary" not in everything
    for name in (
        "my_pdfs",
        "manual_entry",
        "is_my_manual_entry",
        "full_text_links",
        "in_my_library",
        "origin",
    ):
        assert not hasattr(paper, name)


@pytest.mark.parametrize(
    "state",
    [
        "empty",
        "pending_interactive",
        "pending_batch",
        "deferred_budget",
        "no_input",
        "failed",
        "not_applicable",
        "a_new_state",
    ],
)
def test_blocks_that_are_not_ready_are_none(state: str) -> None:
    block = {"state": state, "value": None, "provenance": None}

    paper = read(paper_page(abstract=None, zh_summary=block, classification=block))

    assert (paper.abstract, paper.zh_summary, paper.classification) == (None, None, None)


def test_a_block_that_is_not_ready_never_gives_its_value() -> None:
    page = paper_page()
    page["zh_summary"]["state"] = "failed"

    assert read(page).zh_summary is None


def test_a_classification_with_only_one_corrected_field() -> None:
    page = paper_page()
    page["classification"]["value"]["method"] = None

    assert read(page).classification == LocalClassification(("e_commerce", "trust"), ())


@pytest.mark.parametrize(
    "outside",
    [
        paper_page(PAPER_B, paper={"in_scope": False}),
        # 不在追蹤的期刊裡的那一篇，其他欄位缺漏或型別不對也一樣。
        {"paper": {"in_scope": False}},
        paper_page(PAPER_B, paper={"in_scope": False, "title": "", "publication_year": "2024"}),
        paper_page(PAPER_B, paper={"in_scope": False}, zh_summary=5, classification=None),
        paper_page(PAPER_A, paper={"in_scope": False}),
    ],
)
def test_missing_hidden_outside_and_malformed_are_the_same_error(outside: dict[str, Any]) -> None:
    server = (
        signed_in_server()
        .on("GET", f"{PAPERS}/{PAPER_A}", problem(404, "not_found"))
        .on("GET", f"{PAPERS}/{PAPER_B}", httpx2.Response(200, json=outside))
    )

    with client_for(server) as client:
        errors = [
            failure(lambda value=value: client.read_paper(value))  # type: ignore[misc]
            for value in (str(PAPER_A), str(PAPER_B), "not-an-id")
        ]

    shown = {(error.problem, str(error), error.status, error.maybe_recorded) for error in errors}
    assert shown == {(LocalApiProblem.PAPER_NOT_FOUND, "paper_not_found", None, False)}


# --- 看不懂的回應 -------------------------------------------------------------------------------


def _without(page: dict[str, Any], *path: str) -> dict[str, Any]:
    target = page
    for name in path[:-1]:
        target = target[name]
    del target[path[-1]]
    return page


@pytest.mark.parametrize(
    "reply",
    [
        httpx2.Response(200, content=b""),
        httpx2.Response(200, content=b"<html>not json</html>"),
        httpx2.Response(200, content=b"\xff\xfe"),
        httpx2.Response(200, content=b"[" * 200_000),
        httpx2.Response(200, json=[]),
        httpx2.Response(200, json=None),
        httpx2.Response(200, json=paper_page(paper={"in_scope": "true"})),
        httpx2.Response(200, json=paper_page(paper={"in_scope": 1})),
        httpx2.Response(200, json=paper_page(paper={"in_scope": None})),
        httpx2.Response(200, json=_without(paper_page(), "paper", "in_scope")),
        httpx2.Response(200, json=_without(paper_page(), "zh_summary")),
        httpx2.Response(200, json=paper_page(paper={"title": ""})),
        httpx2.Response(200, json=paper_page(paper={"publication_year": "2024"})),
        httpx2.Response(200, json=paper_page(PAPER_B)),  # 不是問的那一篇
        httpx2.Response(200, json=paper_page(zh_summary={"state": "ready", "value": None})),
        httpx2.Response(200, content=b'{"paper": {"title": "\\ud800"}}'),
    ],
)
def test_a_reply_of_the_wrong_shape_is_one_plain_error(reply: httpx2.Response) -> None:
    server = signed_in_server().on("GET", f"{PAPERS}/{PAPER_A}", reply)

    with client_for(server) as client:
        error = failure(lambda: client.read_paper(str(PAPER_A)))

    assert (error.problem, str(error)) == ("response_invalid", "response_invalid")


def test_replies_over_the_limit_or_compressed_are_not_read() -> None:
    sent: list[int] = []

    def big() -> httpx2.Response:
        def body() -> Iterator[bytes]:
            for number in range(100):
                sent.append(number)
                yield b" " * 1024

        return httpx2.Response(200, content=body())

    def zipped() -> httpx2.Response:
        def body() -> Iterator[bytes]:
            sent.append(-1)
            yield b"x"

        return httpx2.Response(200, content=body(), headers={"Content-Encoding": "gzip"})

    server = signed_in_server().on("GET", PAPERS, big, zipped)

    with client_for(server, max_response_bytes=4096) as client:
        assert failure(lambda: client.search_papers("x")).problem == "response_invalid"
        assert sent == [0, 1, 2, 3, 4]
        assert failure(lambda: client.search_papers("x")).problem == "response_invalid"

    assert -1 not in sent
    assert all(request.headers["Accept-Encoding"] == "identity" for request in server.requests)


# --- 錯誤的分類與重試 ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("reply", "expected", "status"),
    [
        (problem(409, "member_changed"), LocalApiProblem.MEMBER_CHANGED, 409),
        (problem(422, "request_invalid"), LocalApiProblem.TEXT_REJECTED, 422),
        (problem(503, "search_quota_exhausted"), LocalApiProblem.SEARCH_QUOTA_EXHAUSTED, 503),
        (problem(503, "search_embedding_unavailable"), LocalApiProblem.SEARCH_UNAVAILABLE, 503),
        (problem(503, "something_new"), LocalApiProblem.SERVER_ERROR, 503),
        (problem(400, "expected_member_invalid"), LocalApiProblem.SERVER_ERROR, 400),
        (problem(500, "internal_error"), LocalApiProblem.SERVER_ERROR, 500),
        (httpx2.Response(502, content=b"<html>"), LocalApiProblem.SERVER_ERROR, 502),
        (httpx2.Response(404), LocalApiProblem.SERVER_ERROR, 404),
        (httpx2.ReadTimeout("x"), LocalApiProblem.TIMED_OUT, None),
        (httpx2.ReadError("x"), LocalApiProblem.UNREACHABLE, None),
        # 還沒回標頭就正常關掉連線。
        (httpx2.RemoteProtocolError("x"), LocalApiProblem.UNREACHABLE, None),
    ],
)
def test_search_failures_are_told_apart_and_never_sent_again(
    reply: httpx2.Response | Exception, expected: LocalApiProblem, status: int | None
) -> None:
    server = signed_in_server().on("GET", PAPERS, reply)

    with client_for(server) as client:
        error = failure(lambda: client.search_papers("trust"))

    assert (error.problem, error.status, error.maybe_recorded) == (expected, status, False)
    assert len(server.calls(PAPERS)) == 1


def test_a_reply_that_goes_wrong_after_its_headers_is_not_understood() -> None:
    def reply() -> httpx2.Response:
        def body() -> Iterator[bytes]:
            yield b'{"items": '
            raise httpx2.RemoteProtocolError("x")

        return httpx2.Response(200, content=body())

    server = signed_in_server().on("GET", PAPERS, reply)

    with client_for(server) as client:
        error = failure(lambda: client.search_papers("trust"))

    assert error.problem is LocalApiProblem.RESPONSE_INVALID
    assert len(server.calls(PAPERS)) == 1


@pytest.mark.parametrize("location", ["mailto:x", "http://a:b/"])
def test_a_redirect_with_a_broken_address_is_not_blamed_on_the_text(location: str) -> None:
    away = httpx2.Response(302, headers={"Location": location})
    server = signed_in_server().on("GET", PAPERS, away).on("POST", QA, away)

    with client_for(server) as client:
        errors = [failure(lambda: client.search_papers("x")), failure(lambda: client.ask("x"))]

    assert [error.problem for error in errors] == [LocalApiProblem.RESPONSE_INVALID] * 2
    assert (len(server.calls(PAPERS)), len(server.calls(QA))) == (1, 1)


@pytest.mark.parametrize("status", [301, 302, 303, 307, 308])
def test_redirects_are_errors_and_are_not_followed(status: int) -> None:
    away = httpx2.Response(status, headers={"Location": "http://example.test/steal"})
    server = signed_in_server().on("GET", PAPERS, away).on("POST", QA, away)

    with client_for(server) as client:
        assert failure(lambda: client.search_papers("x")).problem is LocalApiProblem.SERVER_ERROR
        assert failure(lambda: client.ask("x")).problem is LocalApiProblem.SERVER_ERROR

    assert {request.url.host for request in server.requests} == {"127.0.0.1"}
    assert len(server.requests) == 4


@pytest.mark.parametrize("error", [httpx2.ConnectError("x"), httpx2.ConnectTimeout("x")])
def test_a_get_is_tried_again_only_while_it_cannot_connect(error: Exception) -> None:
    server = signed_in_server().on("GET", PAPERS, error, error, paper_list(row()))
    with client_for(server) as client:
        assert len(client.search_papers("trust")) == 1
    assert len(server.calls(PAPERS)) == 3

    down = FakeServer().on("GET", LOGIN, error)
    with client_for(down) as client:
        assert failure(client.list_members).problem is LocalApiProblem.UNREACHABLE
    assert len(down.requests) == 3


def test_text_that_cannot_be_encoded_is_not_sent() -> None:
    server = signed_in_server()

    with client_for(server) as client:
        searched = failure(lambda: client.search_papers(f"{SEARCH_CANARY}\ud800"))
        asked = failure(lambda: client.ask(f"{QUESTION_CANARY}\ud800"))
        too_long = failure(lambda: client.search_papers("長" * 60_000))

    assert {searched.problem, asked.problem, too_long.problem} == {LocalApiProblem.TEXT_REJECTED}
    assert (asked.maybe_recorded, asked.__context__) == (False, None)
    assert server.calls(PAPERS) == []
    assert server.calls(QA) == []


# --- 不外洩 -------------------------------------------------------------------------------------


def _everything_about(error: BaseException) -> str:
    """例外印得出來的所有東西：訊息、repr、堆疊、接在後面的例外與它們的屬性。"""
    parts: list[str] = []
    waiting: list[BaseException | None] = [error]
    while waiting:
        current = waiting.pop()
        if current is None:
            continue
        parts += [str(current), repr(current), repr(current.args), repr(vars(current))]
        waiting += [current.__cause__, current.__context__]
    parts += traceback.format_exception(error)
    return "\n".join(parts)


def _leaky(kind: type[httpx2.RequestError]) -> Callable[[], Exception]:
    # 假裝底下的例外把網址、憑證、本文都寫進訊息。
    return lambda: kind(
        f"{SEARCH_CANARY} {QUESTION_CANARY} {SESSION} {BASE_URL}{PAPERS}?q={SEARCH_CANARY}"
    )


@pytest.mark.parametrize(
    "reply",
    [
        _leaky(httpx2.ConnectError),
        _leaky(httpx2.ReadTimeout),
        _leaky(httpx2.ReadError),
        _leaky(httpx2.RemoteProtocolError),
        problem(500, SEARCH_CANARY),
        problem(401, "not_authenticated"),
        httpx2.Response(200, json={"items": [{"title": TITLE_CANARY}]}),
        httpx2.Response(200, content=TITLE_CANARY.encode() + b"\xff"),
        stream(route("answer"), text(ANSWER_CANARY), text("")),
        stream(route("answer"), text(ANSWER_CANARY)),
    ],
)
def test_nothing_private_in_logs_or_errors(caplog: pytest.LogCaptureFixture, reply: Any) -> None:
    server = signed_in_server().on("GET", PAPERS, reply).on("POST", QA, reply)
    needles = (
        SEARCH_CANARY,
        QUESTION_CANARY,
        ANSWER_CANARY,
        TITLE_CANARY,
        SESSION,
        str(MEMBER),
        "q=",
        BASE_URL,
    )

    log_everything(caplog)
    with (
        structlog.testing.capture_logs() as structured,
        client_for(server) as client,
    ):
        errors = [
            failure(lambda: client.search_papers(SEARCH_CANARY)),
            failure(lambda: client.ask(QUESTION_CANARY)),
        ]
        shown = repr(client) + repr(vars(client))

    logged = "\n".join(f"{record.getMessage()} {vars(record)}" for record in caplog.records)
    logged += repr(structured)
    for error in errors:
        assert error.__cause__ is None
        assert error.__context__ is None
        assert not [needle for needle in needles if needle in _everything_about(error)]
    assert not [needle for needle in needles if needle in logged]
    assert SESSION not in shown
    assert SEARCH_CANARY not in shown


def test_a_successful_run_logs_nothing_even_at_debug(caplog: pytest.LogCaptureFixture) -> None:
    server = (
        signed_in_server()
        .on("GET", PAPERS, paper_list(row(title=TITLE_CANARY)))
        .on("POST", QA, stream(route("answer"), text(ANSWER_CANARY), cite(1, PAPER_A), done()))
    )

    log_everything(caplog)
    with client_for(server) as client:
        client.search_papers(SEARCH_CANARY)
        client.ask(QUESTION_CANARY)
    assert caplog.records == []

    # 對照：同一個 HTTP 套件、不是這個用戶端送的請求照常寫日誌（擋的只有自己的）。
    with (
        httpx2.Client(transport=httpx2.MockTransport(server)) as plain,
    ):
        plain.get(f"{BASE_URL}{LOGIN}")
    assert any(LOGIN in record.getMessage() for record in caplog.records)


def test_a_retry_is_logged_without_the_search_words(caplog: pytest.LogCaptureFixture) -> None:
    server = signed_in_server().on(
        "GET", PAPERS, _leaky(httpx2.ConnectError), _leaky(httpx2.ConnectError), paper_list()
    )

    log_everything(caplog)
    with (
        structlog.testing.capture_logs() as structured,
        client_for(server) as client,
    ):
        client.search_papers(SEARCH_CANARY)

    retries = [entry for entry in structured if entry["event"] == "stamina.retry_scheduled"]
    assert len(retries) == 2
    assert {entry["caused_by"] for entry in retries} == {"_ConnectFailedError('ConnectError')"}
    assert SEARCH_CANARY not in repr(structured) + caplog.text
    assert SESSION not in repr(structured) + caplog.text


def test_the_retry_never_sees_the_http_exception() -> None:
    # 重試的掛勾（寫日誌的、之後別人加的）拿到的是整個例外，不只它的字。
    server = signed_in_server().on(
        "GET", PAPERS, _leaky(httpx2.ConnectError), _leaky(httpx2.ConnectTimeout), paper_list()
    )
    seen: list[BaseException] = []

    stamina.instrumentation.set_on_retry_hooks([lambda details: seen.append(details.caused_by)])
    try:
        with client_for(server) as client:
            client.search_papers(SEARCH_CANARY)
    finally:
        stamina.instrumentation.set_on_retry_hooks(None)

    assert [str(error) for error in seen] == ["ConnectError", "ConnectTimeout"]
    for error in seen:
        assert (error.__cause__, error.__context__) == (None, None)
        assert SEARCH_CANARY not in _everything_about(error)
