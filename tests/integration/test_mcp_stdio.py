"""真的 `radar mcp` 子行程，走標準輸入輸出與真的本機 HTTP（Story 15.1、ADR-0084）。伺服器都是測試
行程自己開的隨機埠；子行程只由 `tests/mcp_support.py` 啟動。

- 接真的 api＋真的 PostgreSQL：找論文、讀一篇、問一題走完；私人論文、手填書目讀不到；只登入一次。
- 標準輸出的每一行都是協定的 JSON：成功、重試、連不上、參數錯、收到壞掉的一行都一樣；標準錯誤看不到
  問題、搜尋字、論文內容、答案、登入憑證。
- 等問答時照樣回應 ping 與別的工具；取消之後不重送、不再替出處補書目；還沒送出的問題不會送。
- 不讀工作資料夾裡的 `.env`；`MCP_` 開頭的環境變數不影響它。沒有裝 `mcp` 時說怎麼裝。
"""

import json
import subprocess
import sys
import threading
import uuid
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest

from radar.adapters.fake import FakeLlmProvider
from radar.adapters.fake.llm import fake_completion
from radar.domain.viewer import MemberViewer
from radar.entrypoints.cli import mcp_tools
from radar.repo.db import Database
from tests.database import TestDatabase
from tests.integration.local_app_support import closed_port_url, member_app, serving
from tests.integration.test_local_api_http import (
    SEARCH,
    Scene,
    direct,
    direct_session,
    scene,
)
from tests.integration.test_qa import ANSWER, QUESTION, qa_setup, tracked
from tests.integration.test_retrieval import database, db, other, owner, published
from tests.llm_support import execute
from tests.local_api_support import (
    LOGIN,
    MEMBER,
    OTHER_MEMBER,
    PAPER_A,
    PAPER_B,
    PAPERS,
    QA,
    SESSION,
    cite,
    done,
    paper_list,
    paper_page,
    problem,
    route,
    row,
    session_cookie,
    text,
)
from tests.mcp_support import (
    ENV_FILE_CANARY,
    WAIT,
    McpProcess,
    clean_environment,
    make_workdir,
    radar_mcp,
    run_radar_mcp,
)

__all__ = ["database", "db", "other", "owner", "published", "scene", "tracked"]  # 借來的 fixture

NOT_FOUND = "找不到這篇論文"


@pytest.fixture
def workdir(tmp_path: Path) -> Path:
    return make_workdir(tmp_path)


def data(result: dict[str, Any]) -> dict[str, Any]:
    """成功的結果：結構化的與文字的一樣，說明在最前面。"""
    assert not result.get("isError"), result
    (block,) = result["content"]
    as_text: dict[str, Any] = json.loads(block["text"])
    assert as_text == result["structuredContent"]
    assert next(iter(as_text)) == "note"
    assert as_text["note"] == mcp_tools.DATA_NOTE
    return as_text


def sentence(result: dict[str, Any]) -> str:
    assert result["isError"] is True
    assert "structuredContent" not in result
    (block,) = result["content"]
    said = block["text"]
    assert isinstance(said, str)
    return said


def assert_only_protocol(program: McpProcess) -> None:
    """標準輸出從頭到尾只有協定：每一行都是一個完整的 JSON-RPC 訊息。"""
    assert program.lines
    for line in program.lines:
        assert line.endswith("\n")
        message = json.loads(line)
        assert message["jsonrpc"] == "2.0"
        assert ("result" in message) != ("error" in message)


# --- 真的 api -----------------------------------------------------------------------------------


def test_search_read_and_ask_from_a_real_process_to_a_real_api(
    db: TestDatabase, database: Database, owner: MemberViewer, scene: Scene, workdir: Path
) -> None:
    setup = qa_setup(FakeLlmProvider([fake_completion(ANSWER)], stream_chunk_size=3))

    with (
        serving(lambda origin: member_app(database, setup, site_origin=origin)) as base_url,
        radar_mcp(base_url, workdir, "--member-id", str(owner.member_id)) as program,
    ):
        program.initialize()
        assert execute(db, "SELECT count(*) FROM session") == [(0,)]

        found = data(program.tool("search_papers", query=SEARCH))["papers"]
        read = data(program.tool("read_paper", paper_id=str(scene.tracked[0])))["paper"]
        unreadable = [
            sentence(program.tool("read_paper", paper_id=str(paper)))
            for paper in (
                scene.own_private,
                scene.manual,
                scene.others_private,
                uuid.uuid4(),
                "not-an-id",
            )
        ]
        assert execute(db, "SELECT count(*) FROM qa_log") == [(0,)]
        asked = data(program.tool("ask_question", question=QUESTION))
        # 三個工具共用一個用戶端：整個過程只多一筆 session。
        assert execute(db, "SELECT count(*) FROM session") == [(1,)]
        assert program.finish() == 0

        me = direct_session(base_url, owner)
        listed = direct(base_url, PAPERS, me, q=SEARCH, scope="tracked").json()["items"]

    assert [paper["paper_id"] for paper in found] == [item["id"] for item in listed]
    assert {paper["paper_id"] for paper in found} == {
        str(paper) for paper in (*scene.tracked, scene.imported_in_scope)
    }
    assert read["abstract"] == "Trust increases customer loyalty in online stores."
    assert unreadable == [NOT_FOUND] * 5
    assert asked["route"] == "answer"
    assert asked["answer"] == "信任會提高顧客忠誠度 [1]。滿意度也有影響 [2]。"
    titles = {paper["paper_id"]: paper["title"] for paper in found}
    assert [(cited["number"], cited["title"]) for cited in asked["citations"]] == [
        (number, titles[cited["paper_id"]]) for number, cited in enumerate(asked["citations"], 1)
    ]
    assert execute(db, "SELECT owner_id, question, scope, route FROM qa_log") == [
        (owner.member_id, QUESTION, "tracked", "answer")
    ]

    assert_only_protocol(program)
    # 自己的檔名、手填的書目、私人論文的標題（都有 canary）與成員都沒有出去。
    for hidden in ("canary", str(owner.member_id)):
        assert hidden not in program.stdout
    for hidden in ("canary", str(owner.member_id), SEARCH, QUESTION, "信任", "loyalty", "scope="):
        assert hidden not in program.stderr


# --- 只看小程式行為的小伺服器 -------------------------------------------------------------------


class SmallApi:
    """會登入成功的小伺服器：`members` 是可以選的成員；登入等 `let_in`（一開始就放行）、問答等
    `release` 才回。`expired` 是真時，下一次問答回 401（只有一次）。"""

    def __init__(self) -> None:
        self.seen: list[tuple[str, str]] = []
        self.members = [{"member_id": str(MEMBER), "display_name": "測試成員"}]
        self.logging_in = threading.Event()
        self.let_in = threading.Event()
        self.let_in.set()
        self.expired = False
        self.asked = threading.Event()
        self.release = threading.Event()
        self.answered = threading.Event()

    def get(self, path: str) -> bytes:
        if path == LOGIN:
            return json.dumps({"mode": "pick_member", "members": self.members}).encode()
        if path == PAPERS:
            return paper_list(row(PAPER_A)).content
        return json.dumps(paper_page(uuid.UUID(path.rpartition("/")[2]))).encode()

    def answer(self) -> bytes:
        self.asked.set()
        assert self.release.wait(WAIT)
        return "".join(
            [route("answer"), text("canary-answer "), cite(1, PAPER_A), cite(2, PAPER_B), done()]
        ).encode()


class _Handler(BaseHTTPRequestHandler):
    api: SmallApi

    def _reply(self, body: bytes, status: int = 200, **headers: str) -> None:
        self.send_response(status)
        for name, value in {**headers, "Content-Length": str(len(body))}.items():
            self.send_header(name.replace("_", "-"), value)
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:
        path = self.path.partition("?")[0]
        self.api.seen.append(("GET", path))
        self._reply(self.api.get(path))

    def do_POST(self) -> None:
        self.api.seen.append(("POST", self.path))
        self.rfile.read(int(self.headers["Content-Length"]))
        if self.path == LOGIN:
            self.api.logging_in.set()
            assert self.api.let_in.wait(WAIT)
            self._reply(b'{"next": "/"}', Set_Cookie=session_cookie(SESSION))
            return
        answer = self.api.answer()
        if self.api.expired:
            self.api.expired = False
            self._reply(problem(401, "not_authenticated").content, 401)
            return
        self._reply(answer, Content_Type="text/event-stream")
        self.api.answered.set()

    def log_message(self, *_args: object) -> None:
        pass


@pytest.fixture
def small_api() -> Iterator[tuple[str, SmallApi]]:
    api = SmallApi()
    server = ThreadingHTTPServer(("127.0.0.1", 0), type("Handler", (_Handler,), {"api": api}))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}", api
    finally:
        api.let_in.set()
        api.release.set()
        server.shutdown()
        server.server_close()
        thread.join(timeout=WAIT)
        assert not thread.is_alive(), "小伺服器沒有關掉"


def test_ping_and_other_tools_are_answered_while_a_question_is_running(
    small_api: tuple[str, SmallApi], workdir: Path
) -> None:
    base_url, api = small_api

    with radar_mcp(base_url, workdir) as program:
        program.initialize()
        question = program.start_tool("ask_question", question="canary-question")
        assert api.asked.wait(WAIT)
        assert program.request("ping")["result"] == {}
        assert len(data(program.tool("search_papers", query="canary-words"))["papers"]) == 1
        api.release.set()
        asked = data(program.answer(question)["result"])
        assert program.finish() == 0

    assert asked["answer"] == "canary-answer [1][2]"
    assert ["title" in cited for cited in asked["citations"]] == [True, True]
    # 兩個工具同時在跑，也只登入一次。
    assert api.seen.count(("POST", LOGIN)) == 1
    assert_only_protocol(program)
    assert "canary" not in program.stderr


def test_a_cancelled_question_is_not_sent_again(
    small_api: tuple[str, SmallApi], workdir: Path
) -> None:
    base_url, api = small_api

    with radar_mcp(base_url, workdir) as program:
        program.initialize()
        question = program.start_tool("ask_question", question="canary-question")
        assert api.asked.wait(WAIT)
        program.notify("notifications/cancelled", requestId=question, reason="canary-reason")
        # 取消之後照樣能用。
        assert len(data(program.tool("search_papers", query="canary-words"))["papers"]) == 1
        api.release.set()
        assert api.answered.wait(WAIT)
        data(program.tool("search_papers", query="canary-words"))
        assert program.finish() == 0

    assert api.seen.count(("POST", QA)) == 1
    # 沒有人要這個答案了：不再替出處補書目，也沒有回這一題。
    assert {path for method, path in api.seen if method == "GET"} == {LOGIN, PAPERS}
    assert question not in [json.loads(line)["id"] for line in program.lines]
    assert_only_protocol(program)
    assert "canary" not in program.stderr


def cancel(program: McpProcess, request_id: int) -> None:
    """取消一個呼叫，等到小程式處理完：訊息照順序處理，後面的 ping 有回就是處理過了。"""
    program.notify("notifications/cancelled", requestId=request_id, reason="canary-reason")
    assert program.request("ping")["result"] == {}


def test_a_question_cancelled_during_login_is_never_sent(
    small_api: tuple[str, SmallApi], workdir: Path
) -> None:
    base_url, api = small_api
    api.let_in.clear()

    with radar_mcp(base_url, workdir) as program:
        program.initialize()
        question = program.start_tool("ask_question", question="canary-question")
        assert api.logging_in.wait(WAIT)
        cancel(program, question)
        api.let_in.set()
        # 登入有鎖：搜尋有結果時，那一題的執行緒已經登入完、往下走了。
        for _ in range(2):
            data(program.tool("search_papers", query="canary-words"))
        assert program.finish() == 0

    assert api.seen.count(("POST", LOGIN)) == 1
    assert api.seen.count(("POST", QA)) == 0
    assert question not in [json.loads(line)["id"] for line in program.lines]
    assert_only_protocol(program)
    assert "canary" not in program.stderr


def test_a_question_cancelled_before_a_401_is_not_sent_a_second_time(
    small_api: tuple[str, SmallApi], workdir: Path
) -> None:
    base_url, api = small_api
    api.expired = True

    with radar_mcp(base_url, workdir) as program:
        program.initialize()
        question = program.start_tool("ask_question", question="canary-question")
        assert api.asked.wait(WAIT)
        cancel(program, question)
        api.logging_in.clear()
        api.release.set()
        assert api.logging_in.wait(WAIT)  # 收到 401，正在重新登入
        for _ in range(2):
            data(program.tool("search_papers", query="canary-words"))
        assert program.finish() == 0

    assert api.seen.count(("POST", LOGIN)) == 2
    assert api.seen.count(("POST", QA)) == 1
    assert_only_protocol(program)
    assert "canary" not in program.stderr


def test_a_call_of_the_wrong_shape_says_nothing_about_what_was_sent(
    small_api: tuple[str, SmallApi], workdir: Path
) -> None:
    """套件自己擋下的（還沒到我們的工具）：回固定的一句，不帶收到的值、網址與堆疊。"""
    base_url, api = small_api

    with radar_mcp(base_url, workdir) as program:
        program.initialize()
        errors = [
            program.request("tools/call", **params)["error"]
            for params in (
                {"name": "search_papers", "arguments": "canary-text"},
                {"name": "search_papers", "arguments": ["canary-list"]},
                {"name": "ask_question", "arguments": 7},
                {"arguments": {"query": "canary-no-name"}},
                {"name": ["canary-name"], "arguments": {"query": "canary-words"}},
            )
        ]
        assert program.finish() == 0

    assert errors == [{"code": -32602, "message": "Invalid request parameters", "data": ""}] * 5
    assert api.seen == []
    assert_only_protocol(program)
    for hidden in ("canary", base_url, "Traceback"):
        assert hidden not in program.stdout + program.stderr


def test_the_output_stays_clean_when_everything_goes_wrong(workdir: Path) -> None:
    """系統沒開：GET 會重試，重試的紀錄（stamina 預設寫標準輸出）只能在標準錯誤。"""
    with radar_mcp(closed_port_url(), workdir) as program:
        program.initialize()
        program.send_line("這一行不是 JSON canary-line")
        program.send_line('{"jsonrpc": "2.0", "canary": ')
        unreachable = [
            sentence(program.tool("search_papers", query="canary-words")),
            sentence(program.tool("read_paper", paper_id=str(PAPER_A))),
            sentence(program.tool("ask_question", question="canary-question")),
        ]
        refused = sentence(program.tool("search_papers", query="canary-words", scope="lab"))
        unknown = program.request("tools/call", name="canary-tool", arguments={})["error"]
        missing = program.request("canary/method")["error"]
        assert program.finish() == 0

    assert len(set(unreachable)) == 1
    assert unreachable[0].startswith("連不上 Research Radar")
    assert refused == "參數不對，這個工具只收一個文字參數 query"
    assert unknown["message"] == "沒有這個工具"
    assert "Traceback" not in json.dumps(missing)
    assert_only_protocol(program)
    # 真的有重試，而且紀錄在標準錯誤。
    retries = [line for line in program.errors if "stamina.retry_scheduled" in line]
    assert len(retries) == 6
    assert "canary" not in program.stderr
    assert "Traceback" not in program.stderr
    assert "127.0.0.1" not in program.stderr


# --- 啟動 ---------------------------------------------------------------------------------------


def test_the_members_are_printed_to_the_terminal_only(
    small_api: tuple[str, SmallApi], workdir: Path
) -> None:
    base_url, api = small_api
    api.members = [
        {"member_id": str(MEMBER), "display_name": "測試\x1b[31m成員\n一"},
        {"member_id": str(OTHER_MEMBER), "display_name": "Tester\u202e Two"},
    ]

    listed = run_radar_mcp(base_url, workdir, "--list-members")

    assert (listed.returncode, listed.stderr) == (0, "")
    assert listed.stdout.splitlines() == [
        f"{MEMBER}  測試[31m成員一",
        f"{OTHER_MEMBER}  Tester Two",
    ]
    # 不登入，也不碰別的路徑。
    assert api.seen == [("GET", LOGIN)]

    # 有好幾位、沒有指定：工具回一句，不說有誰。
    with radar_mcp(base_url, workdir) as program:
        program.initialize()
        said = sentence(program.tool("search_papers", query="canary-words"))
        assert program.finish() == 0
    assert "--list-members" in said
    for hidden in (str(MEMBER), str(OTHER_MEMBER), "Tester", "成員一"):
        assert hidden not in program.stdout + program.stderr


def test_no_members_to_list(small_api: tuple[str, SmallApi], workdir: Path) -> None:
    base_url, api = small_api
    api.members = []

    listed = run_radar_mcp(base_url, workdir, "--list-members")

    assert (listed.returncode, listed.stdout) == (1, "")
    assert listed.stderr == "這套系統裡還沒有成員可以選\n"


def test_listing_members_of_a_system_that_is_off_keeps_the_retries_off_stdout(
    workdir: Path,
) -> None:
    listed = run_radar_mcp(closed_port_url(), workdir, "--list-members")

    assert (listed.returncode, listed.stdout) == (1, "")
    *retries, said = listed.stderr.splitlines()
    assert [json.loads(line)["event"] for line in retries] == ["stamina.retry_scheduled"] * 2
    assert said.startswith("連不上 Research Radar")


def test_a_start_that_cannot_work_says_why(workdir: Path) -> None:
    away = run_radar_mcp("http://canary-user:canary@example.test:80", workdir)
    member = run_radar_mcp(closed_port_url(), workdir, "--member-id", "canary-member")

    assert (away.returncode, away.stdout) == (1, "")
    assert away.stderr == (
        "網址只能是這台電腦的 http://127.0.0.1:埠 或 http://localhost:埠，"
        "用 localhost 不行時改寫 127.0.0.1\n"
    )
    assert (member.returncode, member.stdout) == (1, "")
    assert member.stderr == "成員 ID 的格式不對，請用 radar mcp --list-members 查\n"


def test_the_env_file_is_never_opened_and_mcp_variables_change_nothing(
    small_api: tuple[str, SmallApi], workdir: Path
) -> None:
    """Python 開任何檔案都會通知稽核掛勾：從啟動到三個工具各呼叫一次都把路徑記下來，`.env` 不在
    裡面。同時帶著 `MCP_` 開頭的環境變數：連的還是參數給的網址，結果與日誌也一樣。"""
    base_url, api = small_api
    api.release.set()
    opened = workdir / "opened.txt"
    script = (
        "import sys\n"
        f"log = open({str(opened)!r}, 'w', encoding='utf-8', buffering=1)\n"
        "sys.addaudithook(lambda name, args: name == 'open' and print(args[0], file=log))\n"
        "from radar.entrypoints.cli import main\n"
        "main()\n"
    )

    with radar_mcp(
        base_url,
        workdir,
        command=[sys.executable, "-c", script],
        extra_environment={
            "MCP_BASE_URL": closed_port_url(),
            "MCP_SERVER_URL": closed_port_url(),
            "MCP_MEMBER_ID": str(OTHER_MEMBER),
            "MCP_LOG_LEVEL": "DEBUG",
            "MCP_DEBUG": "true",
            "MCP_ENV_FILE": ".env",
            "MCP_SERVER_NAME": "test-mcp-value",
        },
    ) as program:
        program.initialize()
        found = data(program.tool("search_papers", query="canary-words"))["papers"]
        read = data(program.tool("read_paper", paper_id=str(PAPER_A)))["paper"]
        asked = data(program.tool("ask_question", question="canary-question"))
        assert program.finish() == 0

    assert [paper["paper_id"] for paper in found] == [str(PAPER_A)]
    assert read["paper_id"] == str(PAPER_A)
    assert asked["answer"] == "canary-answer [1][2]"
    assert api.seen == [
        ("GET", LOGIN),
        ("POST", LOGIN),
        ("GET", PAPERS),
        ("GET", f"{PAPERS}/{PAPER_A}"),
        ("POST", QA),
        ("GET", f"{PAPERS}/{PAPER_A}"),
        ("GET", f"{PAPERS}/{PAPER_B}"),
    ]
    assert_only_protocol(program)
    assert program.stderr == ""
    assert "test-mcp-value" not in program.stdout
    paths = opened.read_text(encoding="utf-8").splitlines()
    assert any(path.endswith("local_api.yaml") for path in paths)  # 掛勾真的有在記
    assert any("/mcp/server/" in path for path in paths)
    assert [path for path in paths if Path(path).name.startswith(".env")] == []
    assert ENV_FILE_CANARY not in program.stdout


def test_without_mcp_other_commands_work_and_this_one_says_how_to_install(workdir: Path) -> None:
    # 讓子行程裡像沒有裝 `mcp` 一樣。
    script = (
        "import sys\n"
        "sys.modules['mcp'] = None\n"
        "sys.modules['mcp_types'] = None\n"
        "from radar.entrypoints.cli import main\n"
        "main()\n"
    )
    without_mcp = [sys.executable, "-c", script]

    version = subprocess.run(
        [*without_mcp, "version"],
        cwd=workdir,
        env=clean_environment(workdir),
        stdin=subprocess.DEVNULL,
        capture_output=True,
        encoding="utf-8",
        timeout=WAIT,
        check=False,
    )
    started = run_radar_mcp(closed_port_url(), workdir, command=without_mcp)

    assert (version.returncode, version.stderr) == (0, "")
    assert (started.returncode, started.stdout) == (1, "")
    assert started.stderr == (
        "沒有安裝 AI 助理接口要用的 mcp 套件。在專案資料夾執行 uv sync --locked，再試一次\n"
    )
