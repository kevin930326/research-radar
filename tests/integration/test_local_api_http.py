"""本機 API 用戶端走真的 HTTP（Story 15.1、ADR-0084）。伺服器都是測試行程自己開的隨機埠。

- 對真的 api＋真的 PostgreSQL：登入、搜尋、讀一篇、問一題走完。帶 `Secure` 的登入 cookie 在
  `http://` 下帶得上；搜尋的結果與順序和直接打 API 一樣、每一篇都讀得到；自己的私人論文、別人的
  私人論文、手填書目、不存在的論文回同一個錯誤；匯入但在追蹤範圍內的讀得到；自己的 PDF 檔名不會
  出現；問答紀錄多一筆。
- 只看網路行為的：環境變數設了代理也不走代理、不跟轉址、系統沒開、太久沒回應、沒回應就關掉連線、
  每個請求用新的連線、HTTP 套件開到 DEBUG 也看不到登入憑證與搜尋字。
"""

import threading
import uuid
from collections.abc import Iterator
from dataclasses import asdict, dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, ClassVar

import httpx2
import pytest
import stamina

from radar.adapters.fake import FakeLlmProvider, FakeObjectStore
from radar.adapters.fake.llm import fake_completion
from radar.adapters.local_api import LocalApiClient
from radar.domain.local_api import (
    LocalApiError,
    LocalApiProblem,
    LocalCitation,
    LocalQaReply,
)
from radar.domain.papers import PaperOrigin
from radar.domain.qa import QaRoute
from radar.domain.uploads import ManualEntry
from radar.domain.viewer import MemberViewer
from radar.entrypoints.bootstrap import build_local_api_client
from radar.repo.db import Database
from radar.repo.papers import create_manual
from radar.services.uploads import MatchOutcome
from tests.database import TestDatabase
from tests.integration.local_app_support import closed_port_url, member_app, serving
from tests.integration.test_paper_list_api import OUTSIDE, put_in_library
from tests.integration.test_qa import ANSWER, QUESTION, add_paper, doi, qa_setup, tracked
from tests.integration.test_retrieval import database, db, near, other, owner, published
from tests.integration.test_upload_match import FakeLookup, _match, _setup
from tests.integration.test_upload_reads import _named
from tests.llm_support import execute
from tests.local_api_support import (
    LOGIN,
    MEMBER,
    PAPERS,
    QA,
    local_api_config,
    log_everything,
    login_options,
    session_cookie,
)

__all__ = ["database", "db", "other", "owner", "published", "tracked"]  # 借來的 fixture

SEARCH = "trust and loyalty"
OWN_FILE = "canary-own-file-name"
MANUAL_TITLE = "canary-manual-entry-title"
OWN_TITLE = "canary-own-private-title"
OTHERS_TITLE = "canary-others-private-title"


@pytest.fixture(autouse=True)
def fast_retries() -> Iterator[None]:
    with stamina.set_testing(True, attempts=100, cap=True):
        yield


def failure(call: Any) -> LocalApiError:
    with pytest.raises(LocalApiError) as caught:
        call()
    return caught.value


# --- 真的 api -----------------------------------------------------------------------------------


@dataclass(frozen=True)
class Scene:
    """兩位成員的資料：追蹤的論文、各自的私人論文、手填書目、匯入但在追蹤範圍內的論文。"""

    tracked: list[uuid.UUID]
    imported_in_scope: uuid.UUID
    own_private: uuid.UUID
    others_private: uuid.UUID
    manual: uuid.UUID


@pytest.fixture
def scene(
    db: TestDatabase,
    database: Database,
    published: uuid.UUID,
    owner: MemberViewer,
    other: MemberViewer,
    tracked: list[uuid.UUID],
) -> Scene:
    def private(number: int, title: str, holder: MemberViewer) -> uuid.UUID:
        paper = add_paper(
            database,
            db,
            number,
            snapshot_id=None,
            issn_l=OUTSIDE,
            origin=PaperOrigin.IMPORT,
            title=title,
            abstract=f"Trust and loyalty in {title}.",
            vector=near(0),
        )
        put_in_library(database, holder.member_id, paper)
        return paper

    imported = add_paper(
        database,
        db,
        30,
        snapshot_id=published,
        origin=PaperOrigin.IMPORT,
        title="Imported but tracked",
        abstract="Trust in a journal we follow.",
        vector=near(3),
    )
    with database.transaction() as connection:
        manual = create_manual(
            connection,
            ManualEntry(
                title=MANUAL_TITLE, authors=("Tester, One",), year=2023, venue="自己填的", doi=None
            ),
        )
    put_in_library(database, owner.member_id, manual)
    store = FakeObjectStore()
    item = _named(database, store, owner, filename=OWN_FILE, doi=doi(1), sha="7" * 64)
    assert _match(database, _setup(store, FakeLookup()), item) is MatchOutcome.MATCHED
    more = [
        add_paper(database, db, number, snapshot_id=published, abstract=f"Loyalty study {number}.")
        for number in (4, 5)
    ]
    return Scene(
        tracked=[*tracked, *more],
        imported_in_scope=imported,
        own_private=private(20, OWN_TITLE, owner),
        others_private=private(21, OTHERS_TITLE, other),
        manual=manual,
    )


def direct_session(base_url: str, member: MemberViewer) -> dict[str, str]:
    """不經過用戶端、直接打 API 用的標頭（對照用）。"""
    response = httpx2.post(
        f"{base_url}{LOGIN}",
        json={"member_id": str(member.member_id)},
        headers={"Origin": base_url},
        trust_env=False,
    )
    cookie = response.headers["Set-Cookie"]
    assert "Secure" in cookie
    return {"Cookie": cookie.split(";", 1)[0]}


def direct(base_url: str, path: str, headers: dict[str, str], **params: str) -> httpx2.Response:
    return httpx2.get(f"{base_url}{path}", params=params, headers=headers, trust_env=False)


def test_log_in_search_read_and_ask_over_real_http(
    db: TestDatabase, database: Database, owner: MemberViewer, scene: Scene
) -> None:
    llm = FakeLlmProvider([fake_completion(ANSWER)], stream_chunk_size=3)
    setup = qa_setup(llm)

    with (
        serving(lambda origin: member_app(database, setup, site_origin=origin)) as base_url,
        build_local_api_client(base_url, local_api_config(), member_id=owner.member_id) as client,
    ):
        assert execute(db, "SELECT count(*) FROM session") == [(0,)]

        # 搜尋：和直接打 API 的同一個查詢一樣；每一篇都讀得到。
        rows = client.search_papers(SEARCH)
        me = direct_session(base_url, owner)
        listed = direct(base_url, PAPERS, me, q=SEARCH, scope="tracked").json()["items"]
        assert [str(row.paper_id) for row in rows] == [item["id"] for item in listed]
        assert {row.paper_id for row in rows} == {*scene.tracked, scene.imported_in_scope}
        for row in rows:
            assert client.read_paper(str(row.paper_id)).title == row.title

        # 匯入但在追蹤範圍內：讀得到，而且它本來就是全實驗室看得到的。
        assert execute(
            db,
            "SELECT origin, in_scope, lab_visible FROM paper WHERE id = %s",
            scene.imported_in_scope,
        ) == [("import", True, True)]

        # 自己的私人論文、手填書目：直接打 API 讀得到，用戶端讀不到；和別人的、不存在的同一個錯誤。
        for mine in (scene.own_private, scene.manual):
            page = direct(base_url, f"{PAPERS}/{mine}", me)
            assert (page.status_code, page.json()["paper"]["in_scope"]) == (200, False)
        errors = [
            failure(lambda paper=paper: client.read_paper(str(paper)))
            for paper in (scene.own_private, scene.manual, scene.others_private, uuid.uuid4())
        ]
        assert {(error.problem, str(error), error.status) for error in errors} == {
            (LocalApiProblem.PAPER_NOT_FOUND, "paper_not_found", None)
        }

        # 自己的 PDF 掛在追蹤的那一篇：API 有回檔名，用戶端的結果沒有。
        page = direct(base_url, f"{PAPERS}/{scene.tracked[0]}", me)
        assert [pdf["filename"] for pdf in page.json()["my_pdfs"]] == [OWN_FILE]
        paper = client.read_paper(str(scene.tracked[0]))
        assert paper.abstract == "Trust increases customer loyalty in online stores."
        assert "canary" not in str(asdict(paper))
        assert "canary" not in str([asdict(row) for row in rows])

        # 問答：整段答案、重編的出處；紀錄多一筆，範圍是追蹤的期刊。
        assert execute(db, "SELECT count(*) FROM qa_log") == [(0,)]
        reply = client.ask(QUESTION)

    assert isinstance(reply, LocalQaReply)
    assert reply.route is QaRoute.ANSWER
    assert reply.answer == "信任會提高顧客忠誠度 [1]。滿意度也有影響 [2]。"
    assert [item.number for item in reply.citations] == [1, 2]
    assert all(isinstance(item, LocalCitation) for item in reply.citations)
    assert {item.paper_id for item in reply.citations} <= {row.paper_id for row in rows}
    assert reply.remaining_questions == setup.retrieval.retrieval.qa_daily_question_limit - 1
    assert execute(db, "SELECT owner_id, question, scope, route FROM qa_log") == [
        (owner.member_id, QUESTION, "tracked", "answer")
    ]
    # 用戶端整個過程只登入一次（另一筆是這條測試自己直接登入的）。
    assert execute(db, "SELECT count(*) FROM session") == [(2,)]


def test_an_expired_session_is_renewed_and_the_question_is_recorded_once(
    db: TestDatabase, database: Database, owner: MemberViewer, tracked: list[uuid.UUID]
) -> None:
    setup = qa_setup(FakeLlmProvider([fake_completion(ANSWER)]))

    with (
        serving(lambda origin: member_app(database, setup, site_origin=origin)) as base_url,
        build_local_api_client(base_url, local_api_config()) as client,
    ):
        assert len(client.search_papers(SEARCH)) == 2
        execute(db, "DELETE FROM session")
        assert isinstance(client.ask(QUESTION), LocalQaReply)
        execute(db, "DELETE FROM session")
        assert len(client.search_papers(SEARCH)) == 2

    assert execute(db, "SELECT count(*) FROM qa_log") == [(1,)]
    assert execute(db, "SELECT count(*) FROM session") == [(1,)]


def test_what_a_real_server_says_when_it_cannot_be_used(
    database: Database, owner: MemberViewer, other: MemberViewer
) -> None:
    setup = qa_setup(FakeLlmProvider([]))
    config = local_api_config()

    # 兩位成員、沒有指定。
    with (
        serving(lambda origin: member_app(database, setup, site_origin=origin)) as base_url,
        build_local_api_client(base_url, config) as client,
    ):
        members = {member.member_id for member in client.list_members()}
        assert members == {owner.member_id, other.member_id}
        assert (
            failure(lambda: client.search_papers(SEARCH)).problem is LocalApiProblem.MEMBER_REQUIRED
        )
        with build_local_api_client(base_url, config, member_id=uuid.uuid4()) as stranger:
            error = failure(lambda: stranger.search_papers(SEARCH))
            assert error.problem is LocalApiProblem.LOGIN_REJECTED

    # 沒開本機登入。
    with (
        serving(
            lambda origin: member_app(database, setup, site_origin=origin, fake_login=False)
        ) as base_url,
        build_local_api_client(base_url, config, member_id=owner.member_id) as client,
    ):
        assert (
            failure(lambda: client.search_papers(SEARCH)).problem is LocalApiProblem.LOCAL_LOGIN_OFF
        )

    # 沒設站台來源的開發環境只認它自己的兩個網址，這個隨機埠不在裡面。
    with (
        serving(lambda _origin: member_app(database, setup, site_origin=None)) as base_url,
        build_local_api_client(base_url, config, member_id=owner.member_id) as client,
    ):
        assert (
            failure(lambda: client.search_papers(SEARCH)).problem is LocalApiProblem.ORIGIN_REJECTED
        )


# --- 只看網路行為（不用資料庫） -----------------------------------------------------------------


class _Handler(BaseHTTPRequestHandler):
    """會登入成功、搜尋沒有結果的小伺服器；記下收到的（方法, 網址, Host）與來源埠。

    `hang_up`：登入以外的請求，讀完就正常關掉連線、什麼都不回。
    """

    protocol_version = "HTTP/1.1"  # 連線可以重複用（1.0 每次都關，看不出用戶端有沒有重複用）

    seen: ClassVar[list[tuple[str, str, str]]]
    ports: ClassVar[list[int]]
    redirect_to: ClassVar[str | None] = None
    hang_up: ClassVar[bool] = False

    def _note(self) -> None:
        self.seen.append((self.command, self.path, self.headers["Host"]))
        self.ports.append(self.client_address[1])

    def _reply(self, status: int, headers: dict[str, str], body: bytes) -> None:
        self.send_response(status)
        for name, value in {**headers, "Content-Length": str(len(body))}.items():
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:
        self._note()
        if self.path == LOGIN:
            self._reply(200, {}, login_options(MEMBER).content)
        elif self.hang_up:
            self.close_connection = True
        elif self.redirect_to is not None:
            self._reply(302, {"Location": f"{self.redirect_to}/away"}, b"")
        else:
            self._reply(200, {}, b'{"items": []}')

    def do_POST(self) -> None:
        self._note()
        self.rfile.read(int(self.headers["Content-Length"]))
        if self.hang_up and self.path != LOGIN:
            self.close_connection = True
            return
        self._reply(200, {"Set-Cookie": session_cookie("test-session-value")}, b'{"next": "/"}')

    def log_message(self, *_args: object) -> None:
        pass  # 不印到 stderr


type SmallServer = tuple[str, type[_Handler]]


@pytest.fixture
def servers() -> Iterator[tuple[SmallServer, SmallServer]]:
    """兩個小伺服器：（基底網址, 處理器）。"""
    running: list[tuple[ThreadingHTTPServer, threading.Thread]] = []
    made: list[SmallServer] = []
    for _ in range(2):
        handler = type("Handler", (_Handler,), {"seen": [], "ports": []})
        httpd = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        thread = threading.Thread(target=httpd.serve_forever, daemon=True)
        thread.start()
        running.append((httpd, thread))
        made.append((f"http://127.0.0.1:{httpd.server_address[1]}", handler))
    try:
        yield made[0], made[1]
    finally:
        for httpd, thread in running:
            httpd.shutdown()
            httpd.server_close()
            thread.join(timeout=10)
            assert not thread.is_alive(), "小伺服器沒有關掉"


def test_proxy_settings_in_the_environment_are_ignored(
    servers: tuple[SmallServer, SmallServer], monkeypatch: pytest.MonkeyPatch
) -> None:
    (base_url, target), (proxy_url, proxy) = servers
    for name in ("http_proxy", "https_proxy", "all_proxy"):
        monkeypatch.setenv(name, proxy_url)
        monkeypatch.setenv(name.upper(), proxy_url)
    for name in ("no_proxy", "NO_PROXY"):
        monkeypatch.delenv(name, raising=False)

    with build_local_api_client(base_url, local_api_config()) as client:
        assert client.search_papers(SEARCH) == ()

    assert proxy.seen == []
    assert len(target.seen) == 3
    # 對照：這樣設，會看環境變數的用戶端真的會走代理。
    httpx2.get(f"{base_url}/plain")
    assert [path for _method, path, _host in proxy.seen] == [f"{base_url}/plain"]


def test_a_redirect_to_another_server_is_not_followed(
    servers: tuple[SmallServer, SmallServer],
) -> None:
    (base_url, handler), (away_url, away) = servers
    handler.redirect_to = away_url

    with build_local_api_client(base_url, local_api_config()) as client:
        error = failure(lambda: client.search_papers(SEARCH))

    assert (error.problem, error.status) == (LocalApiProblem.SERVER_ERROR, 302)
    assert away.seen == []


def test_localhost_really_connects_and_keeps_its_name(
    servers: tuple[SmallServer, SmallServer],
) -> None:
    (base_url, handler), _ = servers
    named = base_url.replace("127.0.0.1", "localhost")

    with build_local_api_client(named, local_api_config()) as client:
        client.search_papers(SEARCH)

    assert {host for _method, _path, host in handler.seen} == {named.removeprefix("http://")}


def test_a_system_that_is_not_running() -> None:
    with build_local_api_client(closed_port_url(), local_api_config()) as client:
        assert failure(client.list_members).problem is LocalApiProblem.UNREACHABLE
        error = failure(lambda: client.ask(QUESTION))

    assert (error.problem, error.maybe_recorded) == (LocalApiProblem.UNREACHABLE, False)


def test_a_server_that_hangs_up_before_answering_is_asked_only_once(
    servers: tuple[SmallServer, SmallServer],
) -> None:
    (base_url, handler), _ = servers
    handler.hang_up = True

    with build_local_api_client(base_url, local_api_config()) as client:
        searched = failure(lambda: client.search_papers(SEARCH))
        asked = failure(lambda: client.ask(QUESTION))

    assert (searched.problem, searched.maybe_recorded) == (LocalApiProblem.UNREACHABLE, False)
    assert (asked.problem, asked.maybe_recorded) == (LocalApiProblem.QA_INCOMPLETE, True)
    paths = [path.partition("?")[0] for _method, path, _host in handler.seen]
    assert paths == [LOGIN, LOGIN, PAPERS, QA]


def test_every_request_uses_its_own_connection(servers: tuple[SmallServer, SmallServer]) -> None:
    (base_url, handler), _ = servers

    with build_local_api_client(base_url, local_api_config()) as client:
        client.search_papers(SEARCH)
        client.search_papers(SEARCH)

    # 登入兩個、搜尋兩個：四個不同的來源埠。
    assert len(handler.ports) == 4
    assert len(set(handler.ports)) == 4


def test_a_server_that_accepts_and_never_answers(silent_port: int) -> None:
    config = local_api_config(request_timeout_seconds=0.2)

    with LocalApiClient(f"http://127.0.0.1:{silent_port}", config) as client:
        assert failure(client.list_members).problem is LocalApiProblem.TIMED_OUT


def test_the_http_library_at_debug_shows_neither_the_session_nor_the_words(
    servers: tuple[SmallServer, SmallServer], caplog: pytest.LogCaptureFixture
) -> None:
    (base_url, _handler), _ = servers

    log_everything(caplog)
    with build_local_api_client(base_url, local_api_config()) as client:
        client.search_papers("canary-search-words")
    assert [record.name for record in caplog.records] == []

    # 對照：別的用戶端開到 DEBUG 時，HTTP 套件真的會寫這些東西（擋的東西是真的存在的）。
    httpx2.post(f"{base_url}{LOGIN}", json={}, trust_env=False)
    assert "test-session-value" in caplog.text
