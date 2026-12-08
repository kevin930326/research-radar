"""問答的串流端點對真的 PostgreSQL（Story 5.2、FR-29、ADR-0006、ADR-0072；`POST /api/v1/qa`、
`services/qa.stream_question`、`llm_gateway.run_qa_answer_job(..., on_step=...)`）：

- FR-29：假模型故意寫不存在的編號 → 整條回應的原始位元組裡找不到那個出處，`done` 的
  `dropped_citations` 正確。
- 換人測試（比照 5.1）：甲的私人論文（摘要與假設原句各放金絲雀）；乙用 personal、lab、tracked 問
  → 原始位元組、`citation` 事件、`done` 的清單、日誌都沒有甲的金絲雀與論文 ID；甲自己問拿得到。
- 六種事件：每條回應只有清單內的事件名稱、每個事件的內容通過對應的模型（`events_of` 每次都驗）。
- 五種路由都走端點：`answer`（`grounded` 真與假）、`not_found`（模型說的、沒有可送的論文）、
  `research_question`、`count_redirect`（帶 key）、`retrieval_only`（熔斷）；非回答路由第一行後面
  的金絲雀不在位元組裡。第一行不合法 → `error`；模型中途出錯 → `error`、之後沒有 `done`。
- 中途離開（真的 ASGI 斷線）與 `research_question`：假模型被要的段數停住、帳有記（估的，
  `stop_reason` 是停掉的原因）、串流期間沒有開著的交易。
- `llm_call` 的 `output_text`、`raw_response` 是 NULL；整個資料庫找不到回答與問題的金絲雀；日誌
  也找不到。
- 問答的檢索不翻譯（Kevin 2026-12-08 決定）：`query_translate` 打開、翻譯也組好，用中文問題問答
  → 翻譯的模型沒被呼叫、沒有 `query_translate` 的 run 與帳、資料庫找不到譯文、沒經過翻譯的快取；
  對照：同一份檢索設定「找論文」照樣翻譯。串流與一次拿完（`answer_question`）兩條都測。
- `status` 在檢索之前送出（NFR-19 的「5 秒內第一個字」用假模型證明不了，只測順序）。
- 給 5.3 的接點 `on_answer`：正常結束時在 `done` 之前拿到完整的 `QaAnswer`；失敗、離開時不叫。
- 權限框架登記的 `POST /api/v1/qa`（`tests/permissions/cases.py`）：用框架的登記、送法與「打到登記
  的端點」核對，判定換成串流版（框架的換人測試只收 404 或 JSON 空清單，見 ADR-0072）。

模型一律是假的（`FakeLlmProvider`），prompt 用 repo 裡真的 `prompts/qa_answer/v1.md`；標題、摘要、
問題、回答、向量都是測試自己編的。同步用假模型的計數與事件，不固定等幾秒。
"""

import json
import uuid
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field, replace
from typing import Any

import anyio
import pytest
from fastapi.testclient import TestClient
from pydantic import BaseModel
from structlog.testing import capture_logs

from radar.adapters.fake import FakeLlmProvider
from radar.adapters.fake.llm import fake_completion
from radar.adapters.fake.login import pick_member_identity
from radar.domain.ai_outputs import LlmTask
from radar.domain.auth_settings import AuthSettings, Environment
from radar.domain.contracts import (
    QaAnswer,
    QaCitationSegment,
    QaDoneEvent,
    QaErrorEvent,
    QaRouteEvent,
    QaStatusEvent,
    QaTextSegment,
)
from radar.domain.errors import ErrorCode
from radar.domain.llm import LlmServerError
from radar.domain.paper_list import PaperListFilters, PaperListScope
from radar.domain.papers import PaperOrigin
from radar.domain.qa import QaRoute
from radar.domain.retrieval import RetrievalConfig, RetrievalScope
from radar.domain.viewer import MemberViewer, SystemViewer
from radar.entrypoints.api.app import create_app
from radar.entrypoints.api.auth import SESSION_COOKIE, build_auth_routes
from radar.entrypoints.api.main import install_api_routes
from radar.entrypoints.api.qa import EVENT_NAMES, build_qa_routes
from radar.repo.db import Database
from radar.services import query_translation
from radar.services.members import allow_member
from radar.services.qa import QaCompleted, QaEventPayload, QaSetup, answer_question, stream_question
from radar.services.query_translation import QueryTranslationSetup
from radar.services.retrieval import MemberScope, RetrievalSetup, retrieve
from tests.database import TestDatabase
from tests.integration.test_embeddings import NOW
from tests.integration.test_paper_list_api import DEV_ORIGIN, OUTSIDE, put_in_library
from tests.integration.test_qa import (
    ANSWER,
    PROMPTS,
    QA_RETRIEVAL,
    QUESTION,
    TOPIC_KEYS,
    add_paper,
    add_research_model,
    bare,
    open_transactions,
    qa_calls,
    qa_ledger,
    qa_runs,
    qa_setup,
    replies,
    tables_containing,
    tracked,
    whole_request,
)
from tests.integration.test_retrieval import (
    QueryVectors,
    database,
    db,
    near,
    other,
    owner,
    published,
)
from tests.llm_support import (
    budget_config,
    execute,
    gateway_config,
    insert_ledger,
    library_routes,
    paper_list_routes,
    paper_routes,
    paper_search_setup,
)
from tests.permissions.cases import REGISTRY
from tests.permissions.framework import (
    CANARY,
    CANARY_EMAIL,
    Endpoint,
    Member,
    PermissionContext,
    assert_reached,
)

# fixture 從 test_retrieval、test_qa 借來
__all__ = ["bare", "database", "db", "other", "owner", "published", "tracked"]

EVENT_MODELS: dict[str, type[BaseModel]] = {name: model for model, name in EVENT_NAMES.items()}
QA_PATH = "/api/v1/qa"
LONG_TEXT = "很長的回答，一段接一段。" * 60  # 沒有方括號：每段都會變成一個 `text` 事件


# --- 組裝與解析 -----------------------------------------------------------------------------


def events_of(raw: bytes) -> list[tuple[str, Any]]:
    """SSE 的原始位元組 → (事件名稱, 驗過的模型)。名稱一定在六種之內，內容一定通過對應的模型；
    每個事件剛好一行 `event`、一行 `data`（註解行略過）。"""
    events: list[tuple[str, Any]] = []
    for block in raw.decode("utf-8").split("\n\n"):
        lines = [line for line in block.split("\n") if line and not line.startswith(":")]
        if not lines:
            continue
        assert len(lines) == 2, block
        name_line, data_line = lines
        assert name_line.startswith("event: ")
        assert data_line.startswith("data: ")
        name = name_line.removeprefix("event: ")
        assert name in EVENT_MODELS, name
        payload = EVENT_MODELS[name].model_validate(json.loads(data_line.removeprefix("data: ")))
        events.append((name, payload))
    return events


def names(events: list[tuple[str, Any]]) -> list[str]:
    """事件名稱（連續的 `text` 併成一個，順序才好比）。"""
    merged: list[str] = []
    for name, _ in events:
        if not (name == "text" and merged and merged[-1] == "text"):
            merged.append(name)
    return merged


def payloads[T](events: list[tuple[str, Any]], kind: type[T]) -> list[T]:
    return [payload for _, payload in events if isinstance(payload, kind)]


def only_done(events: list[tuple[str, Any]]) -> QaDoneEvent:
    (done,) = payloads(events, QaDoneEvent)
    return done


def streamed_text(events: list[tuple[str, Any]]) -> str:
    return "".join(segment.text for segment in payloads(events, QaTextSegment))


class StreamApi:
    """真的 app（正式的 `install_api_routes`）＋問答路由（`build_qa_routes`，用指定的 `QaSetup`），
    用假登入拿兩位成員的 session。"""

    def __init__(self, database: Database, setup: QaSetup, *, members: dict[str, uuid.UUID]):
        settings = AuthSettings(environment=Environment.DEVELOPMENT, fake_login=True)
        self.app = create_app(readiness_check=lambda: True)
        install_api_routes(
            self.app,
            auth_routes=build_auth_routes(
                database, settings, pick_member_identity, lambda: setup.clock()
            ),
            paper_routes=paper_routes(database),
            library_routes=library_routes(database),
            paper_list_routes=paper_list_routes(database),
            qa_routes=build_qa_routes(database, setup, max_streams=4),
        )
        self.client = TestClient(self.app, base_url="https://testserver")
        self.tokens = {name: self._log_in(member_id) for name, member_id in members.items()}

    def _log_in(self, member_id: uuid.UUID) -> str:
        response = self.client.post(
            "/api/v1/auth/fake-login",
            json={"member_id": str(member_id)},
            headers={"Origin": DEV_ORIGIN},
        )
        assert response.status_code == 200, response.text
        self.client.cookies.clear()
        name_value, _, rest = response.headers["set-cookie"].partition("=")
        assert name_value == SESSION_COOKIE
        return rest.split(";", 1)[0]

    def ask(
        self, who: str, question: str = QUESTION, scope: str = "tracked"
    ) -> tuple[bytes, list[tuple[str, Any]]]:
        """`who` 問一題，回（原始位元組, 驗過的事件）。"""
        self.client.cookies.clear()
        response = self.client.post(
            QA_PATH,
            json={"question": question, "scope": scope},
            headers={"Origin": DEV_ORIGIN, "Cookie": f"{SESSION_COOKIE}={self.tokens[who]}"},
        )
        assert response.status_code == 200, response.text
        assert response.headers["content-type"].startswith("text/event-stream")
        return response.content, events_of(response.content)


def api_for(database: Database, owner: MemberViewer, setup: QaSetup) -> StreamApi:
    return StreamApi(database, setup, members={"owner": owner.member_id})


# --- FR-29 與 answer ----------------------------------------------------------------------------


def test_a_made_up_citation_never_reaches_the_bytes(
    db: TestDatabase, database: Database, owner: MemberViewer, tracked: list[uuid.UUID]
) -> None:
    # 編號表只有 1、2；模型寫了 [7]（切成 3 個字元一段，`[7]` 會跨兩段）與格式不對的 [1, 2]。
    output = "answer\n信任提高忠誠度 [1]。捏造的說法 [7]。兩篇 [1, 2]。滿意度 [2]。"
    llm = FakeLlmProvider([fake_completion(output)], stream_chunk_size=3)

    raw, events = api_for(database, owner, qa_setup(llm)).ask("owner")

    assert b"[7]" not in raw
    assert b"[1, 2]" not in raw
    assert b'"number":7' not in raw
    expected = ["status", "status", "route", "text", "citation", "text", "citation", "text"]
    assert names(events) == [*expected, "done"]
    assert [payload.code for payload in payloads(events, QaStatusEvent)] == [
        "searching",
        "composing",
    ]
    assert payloads(events, QaRouteEvent) == [QaRouteEvent(route=QaRoute.ANSWER)]
    citations = payloads(events, QaCitationSegment)
    assert [(item.number, item.paper_id) for item in citations] == [
        (1, tracked[0]),
        (2, tracked[1]),
    ]
    assert streamed_text(events) == "信任提高忠誠度 。捏造的說法 。兩篇 。滿意度 。"
    done = only_done(events)
    assert (done.dropped_citations, done.grounded) == (2, True)
    assert done.provenance is not None
    assert done.provenance.model == "claude-haiku-5-5"
    assert done.no_abstract == ()


def test_answer_without_a_valid_citation_is_not_grounded(
    db: TestDatabase, database: Database, owner: MemberViewer, tracked: list[uuid.UUID]
) -> None:
    llm = replies(fake_completion("answer\n只有捏造的出處 [9]。"))

    raw, events = api_for(database, owner, qa_setup(llm)).ask("owner")

    assert b"[9]" not in raw
    assert payloads(events, QaCitationSegment) == []
    done = only_done(events)
    assert (done.dropped_citations, done.grounded) == (1, False)
    assert qa_runs(db) == [(None, "query", "succeeded", None)]


# --- 換人 -------------------------------------------------------------------------------------


def test_another_member_never_reaches_my_private_paper_through_the_stream(
    db: TestDatabase,
    database: Database,
    published: uuid.UUID,
    owner: MemberViewer,
    other: MemberViewer,
    tracked: list[uuid.UUID],
) -> None:
    abstract_canary = "canary-qa-stream-private-abstract-6a1f"
    hypothesis_canary = "canary-qa-stream-private-hypothesis-0c2e"
    private = add_paper(
        database,
        db,
        20,
        snapshot_id=None,
        issn_l=OUTSIDE,
        origin=PaperOrigin.IMPORT,
        title=f"Private trust title {hypothesis_canary}",
        abstract=f"Trust and loyalty in a private study {abstract_canary}.",
        vector=near(0),
    )
    add_research_model(db, private, [f"Private trust title {hypothesis_canary}"])
    private_bare = add_paper(
        database,
        db,
        21,
        snapshot_id=None,
        issn_l=OUTSIDE,
        origin=PaperOrigin.IMPORT,
        title="Private paper without an abstract",
        vector=near(0),
    )
    put_in_library(database, owner.member_id, private)
    put_in_library(database, owner.member_id, private_bare)
    put_in_library(database, other.member_id, tracked[1])
    lab_only = add_paper(
        database,
        db,
        22,
        snapshot_id=None,
        issn_l=OUTSIDE,
        origin=PaperOrigin.EXPANSION,
        abstract="Lab-only made-up abstract about loyalty.",
    )
    lab_bare = add_paper(
        database, db, 23, snapshot_id=None, issn_l=OUTSIDE, origin=PaperOrigin.EXPANSION
    )
    tracked_bare = add_paper(database, db, 24, snapshot_id=published)
    expected: dict[str, tuple[set[uuid.UUID], set[uuid.UUID]]] = {
        "personal": ({tracked[1]}, set()),
        "lab": ({tracked[0], tracked[1], lab_only}, {lab_bare, tracked_bare}),
        "tracked": ({tracked[0], tracked[1]}, {tracked_bare}),
    }
    # 模型每次都引用 1～3 號（編號表沒有的會被丟掉）；每題一個回覆。
    output = "answer\n說法 [1]，另一個 [2]，第三個 [3]。"
    llm = replies(*(fake_completion(output) for _ in range(4)))
    api = StreamApi(
        database,
        qa_setup(llm),
        members={"owner": owner.member_id, "other": other.member_id},
    )
    secrets = (abstract_canary, hypothesis_canary, str(private), str(private_bare))

    with capture_logs() as logs:
        for scope, (references, listed) in expected.items():
            raw, events = api.ask("other", scope=scope)
            for needle in secrets:
                assert needle.encode() not in raw, (scope, needle)
            cited = {item.paper_id for item in payloads(events, QaCitationSegment)}
            assert cited <= references, scope
            assert cited, scope
            assert {item.paper_id for item in only_done(events).no_abstract} == listed, scope
        # 對照：甲自己用 personal 問，拿得到自己的私人論文（出處與沒有摘要的清單）。
        own_raw, own_events = api.ask("owner", scope="personal")
    assert {item.paper_id for item in payloads(own_events, QaCitationSegment)} == {private}
    assert {item.paper_id for item in only_done(own_events).no_abstract} == {private_bare}
    assert str(private).encode() in own_raw
    for needle in (abstract_canary, hypothesis_canary):
        assert needle not in repr(logs)
    # 甲問的那一次，摘要的金絲雀確實送給了模型（換人那三次沒有）。
    assert [abstract_canary in whole_request(request) for request in llm.requests] == [
        False,
        False,
        False,
        True,
    ]


# --- 路由 -------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("output", "route", "key"),
    [
        ("not_found\ncanary-qa-stream-dropped-1 研究問題：", QaRoute.NOT_FOUND, None),
        (
            "research_question\ncanary-qa-stream-dropped-2 研究問題：",
            QaRoute.RESEARCH_QUESTION,
            None,
        ),
        (
            "count_redirect fintech_blockchain\ncanary-qa-stream-dropped-3",
            QaRoute.COUNT_REDIRECT,
            "fintech_blockchain",
        ),
        ("count_redirect made_up_topic\ncanary-qa-stream-dropped-4", QaRoute.COUNT_REDIRECT, None),
    ],
)
def test_non_answer_routes_send_route_then_done_and_none_of_the_model_text(
    db: TestDatabase,
    database: Database,
    owner: MemberViewer,
    tracked: list[uuid.UUID],
    bare: uuid.UUID,
    output: str,
    route: QaRoute,
    key: str | None,
) -> None:
    llm = FakeLlmProvider([fake_completion(output)], stream_chunk_size=5)

    with capture_logs() as logs:
        raw, events = api_for(database, owner, qa_setup(llm)).ask("owner")

    assert b"canary-qa-stream-dropped" not in raw
    assert "canary-qa-stream-dropped" not in repr(logs)
    assert names(events) == ["status", "status", "route", "done"]
    assert payloads(events, QaRouteEvent) == [QaRouteEvent(route=route, topic_key=key)]
    done = only_done(events)
    assert (done.dropped_citations, done.grounded) == (0, False)
    assert done.provenance is not None
    assert [item.paper_id for item in done.no_abstract] == [bare]
    assert qa_runs(db) == [(None, "query", "succeeded", None)]


def test_not_found_without_calling_the_model_when_nothing_can_be_sent(
    db: TestDatabase, database: Database, owner: MemberViewer, bare: uuid.UUID
) -> None:
    llm = replies()  # 沒有準備回覆：被呼叫就失敗

    _, events = api_for(database, owner, qa_setup(llm)).ask("owner")

    assert names(events) == ["status", "route", "done"]
    assert payloads(events, QaRouteEvent) == [QaRouteEvent(route=QaRoute.NOT_FOUND)]
    done = only_done(events)
    assert done.provenance is None
    assert [item.paper_id for item in done.no_abstract] == [bare]
    assert llm.requests == []
    assert qa_runs(db) == []


def test_retrieval_only_sends_route_and_done_without_a_list(
    db: TestDatabase,
    database: Database,
    owner: MemberViewer,
    tracked: list[uuid.UUID],
    bare: uuid.UUID,
) -> None:
    insert_ledger(db, tracked[0], LlmTask.ZH_SUMMARY, "50", NOW)  # 熔斷
    llm = replies(fake_completion(ANSWER))
    embedding = QueryVectors()

    _, events = api_for(database, owner, qa_setup(llm, embedding=embedding)).ask("owner")

    assert names(events) == ["status", "route", "done"]
    assert payloads(events, QaRouteEvent) == [QaRouteEvent(route=QaRoute.RETRIEVAL_ONLY)]
    done = only_done(events)
    assert (done.no_abstract, done.provenance, done.grounded) == ((), None, False)
    assert llm.requests == []
    assert embedding.queries == []  # 沒有檢索
    assert qa_runs(db) == []


@pytest.mark.parametrize(
    ("output", "reason"),
    [
        ("summary\n不在清單內 canary-qa-stream-failed-1", ErrorCode.QA_ROUTE_INVALID),
        (
            "answer\n有控制字元\x07 canary-qa-stream-failed-2 [1]",
            ErrorCode.QA_ANSWER_INVALID_CHARACTER,
        ),
    ],
)
def test_invalid_output_ends_with_an_error_and_no_done(
    db: TestDatabase,
    database: Database,
    owner: MemberViewer,
    tracked: list[uuid.UUID],
    output: str,
    reason: ErrorCode,
) -> None:
    llm = replies(fake_completion(output))

    raw, events = api_for(database, owner, qa_setup(llm)).ask("owner")

    assert b"canary-qa-stream-failed" not in raw
    assert names(events)[-1] == "error"
    assert payloads(events, QaErrorEvent) == [QaErrorEvent(code=reason.value)]
    assert payloads(events, QaDoneEvent) == []
    assert qa_runs(db) == [(None, "query", "failed", reason.value)]
    assert qa_calls(db) == [(None, None, None, "req_fake_0001")]
    assert tables_containing(db, "canary-qa-stream-failed") == []


def test_a_model_error_midway_ends_with_an_error_and_no_done(
    db: TestDatabase, database: Database, owner: MemberViewer, tracked: list[uuid.UUID]
) -> None:
    llm = FakeLlmProvider([fake_completion(f"answer\n{LONG_TEXT}")], stream_chunk_size=6)
    llm.stream_error_after = (4, LlmServerError("供應商送了錯誤事件（測試）", status=529))

    _, events = api_for(database, owner, qa_setup(llm)).ask("owner")

    assert names(events) == ["status", "status", "route", "text", "error"]
    assert payloads(events, QaErrorEvent) == [QaErrorEvent(code="llm_server_error")]
    assert llm.streamed_chunks == 4
    assert llm.streams_stopped_early == 1
    assert qa_runs(db) == [(None, "query", "failed", "llm_server_error")]
    # 已經花了錢：照估的記一筆，`stop_reason` 標出是中途出錯。
    ((input_tokens, output_tokens, cost, stop_reason),) = qa_ledger(db)
    assert (input_tokens, stop_reason) == (100, "stream_stopped_error")
    assert output_tokens > 1
    assert cost > 0


# --- 中途停掉 ---------------------------------------------------------------------------------


@dataclass
class Exchange:
    """一次 ASGI 往來：收到的位元組；`leave` 被設了之後 receive 回 `http.disconnect`。"""

    received: bytearray = field(default_factory=bytearray)
    status: int | None = None
    leave: anyio.Event = field(default_factory=anyio.Event)
    body_sent: bool = False


async def drive(
    app: Any, token: str, exchange: Exchange, on_body: Callable[[Exchange], None]
) -> None:
    """直接驅動 ASGI app 問一題（TestClient 收完整條才回，模擬不了瀏覽器中途離開）。"""
    payload = json.dumps({"question": QUESTION, "scope": "tracked"}).encode()
    scope = {
        "type": "http",
        "asgi": {"version": "3.0", "spec_version": "2.3"},
        "http_version": "1.1",
        "method": "POST",
        "scheme": "https",
        "path": QA_PATH,
        "raw_path": QA_PATH.encode(),
        "query_string": b"",
        "root_path": "",
        "headers": [
            (b"host", b"testserver"),
            (b"content-type", b"application/json"),
            (b"content-length", str(len(payload)).encode()),
            (b"origin", DEV_ORIGIN.encode()),
            (b"cookie", f"{SESSION_COOKIE}={token}".encode()),
        ],
        "client": ("127.0.0.1", 50000),
        "server": ("testserver", 443),
    }

    async def receive() -> dict[str, Any]:
        if not exchange.body_sent:
            exchange.body_sent = True
            return {"type": "http.request", "body": payload, "more_body": False}
        await exchange.leave.wait()
        return {"type": "http.disconnect"}

    async def send(message: dict[str, Any]) -> None:
        if message["type"] == "http.response.start":
            exchange.status = message["status"]
        elif message["type"] == "http.response.body":
            exchange.received.extend(message.get("body", b""))
            on_body(exchange)

    await app(scope, receive, send)


def test_leaving_midway_stops_asking_the_model_and_still_records_the_cost(
    db: TestDatabase, database: Database, owner: MemberViewer, tracked: list[uuid.UUID]
) -> None:
    llm = FakeLlmProvider([fake_completion(f"answer\n{LONG_TEXT}")], stream_chunk_size=4)
    total_chunks = len(f"answer\n{LONG_TEXT}") // 4
    seen_transactions: list[int] = []
    llm.on_stream_chunk = lambda _count: seen_transactions.append(open_transactions(db))
    api = api_for(database, owner, qa_setup(llm))
    exchange = Exchange()

    def leave_after_three_texts(current: Exchange) -> None:
        if len(payloads(events_of(bytes(current.received)), QaTextSegment)) >= 3:
            current.leave.set()

    anyio.run(drive, api.app, api.tokens["owner"], exchange, leave_after_three_texts)

    events = events_of(bytes(exchange.received))
    sent_texts = len(payloads(events, QaTextSegment))
    assert exchange.status == 200
    assert names(events) == ["status", "status", "route", "text"]  # 沒有 error、沒有 done
    # 停止向模型要字：只多要了在路上的一兩段（回應結束時工作執行緒已經停了）。
    assert llm.streamed_chunks <= sent_texts + 4
    assert llm.streamed_chunks < total_chunks // 4
    assert llm.streams_stopped_early == 1
    assert seen_transactions
    assert set(seen_transactions) == {0}
    assert qa_runs(db) == [(None, "query", "failed", "qa_client_disconnected")]
    ((input_tokens, output_tokens, cost, stop_reason),) = qa_ledger(db)
    assert (input_tokens, stop_reason) == (100, "stream_stopped_client_left")
    assert output_tokens > 1
    assert cost > 0
    assert qa_calls(db) == [(None, None, None, "req_fake_0001")]


def test_research_question_stops_after_the_first_line(
    db: TestDatabase, database: Database, owner: MemberViewer, tracked: list[uuid.UUID]
) -> None:
    output = f"research_question\ncanary-qa-stream-rq-5d {LONG_TEXT}"
    llm = FakeLlmProvider([fake_completion(output)], stream_chunk_size=4)
    seen_transactions: list[int] = []
    llm.on_stream_chunk = lambda _count: seen_transactions.append(open_transactions(db))

    raw, events = api_for(database, owner, qa_setup(llm)).ask("owner")

    assert b"canary-qa-stream-rq" not in raw
    assert names(events) == ["status", "status", "route", "done"]
    assert payloads(events, QaRouteEvent) == [QaRouteEvent(route=QaRoute.RESEARCH_QUESTION)]
    # 第一行 18 個字元（含換行）：第 5 段就看得到換行，之後不再要字。
    assert llm.streamed_chunks == 5
    assert llm.streams_stopped_early == 1
    assert set(seen_transactions) == {0}
    assert qa_runs(db) == [(None, "query", "succeeded", None)]
    ((input_tokens, output_tokens, cost, stop_reason),) = qa_ledger(db)
    assert (input_tokens, stop_reason) == (100, "stream_stopped_after_route")
    assert output_tokens >= 1
    assert cost > 0
    assert tables_containing(db, "canary-qa-stream-rq") == []


# --- 帳本與金絲雀 -----------------------------------------------------------------------------


def test_the_answer_reaches_the_browser_but_not_the_database_or_the_logs(
    db: TestDatabase, database: Database, owner: MemberViewer, tracked: list[uuid.UUID]
) -> None:
    answer_canary = "canary-qa-stream-answer-77b1"
    question_canary = "canary-qa-stream-question-31f0"
    output = f"answer\n信任 {answer_canary} 提高忠誠度 [1]。"
    llm = replies(fake_completion(output, raw={"made_up": answer_canary}))
    seen_transactions: list[int] = []
    llm.on_stream_chunk = lambda _count: seen_transactions.append(open_transactions(db))

    with capture_logs() as logs:
        raw, events = api_for(database, owner, qa_setup(llm)).ask(
            "owner", question=f"信任會影響忠誠度嗎 {question_canary}"
        )

    assert answer_canary in streamed_text(events)  # 對照：回答真的送到瀏覽器（切成幾段）
    assert question_canary.encode() not in raw
    assert only_done(events).grounded
    assert qa_calls(db) == [(None, None, None, "req_fake_0001")]
    assert qa_ledger(db)[0][3] == "end_turn"  # 正常收完：照供應商的用量
    assert tables_containing(db, answer_canary) == []
    assert tables_containing(db, question_canary) == []
    assert answer_canary not in repr(logs)
    assert question_canary not in repr(logs)
    assert set(seen_transactions) == {0}
    (finished,) = [entry for entry in logs if entry["event"] == "問答：結束"]
    assert (finished["outcome"], finished["grounded"], finished["client_left"]) == (
        "answer",
        True,
        False,
    )


# --- 服務層：順序與 5.3 的接點 ----------------------------------------------------------------


class Recorder:
    """`emit` 與 `on_answer` 記在同一條時間線上；`emit` 時順便數開著的交易。"""

    def __init__(self, db: TestDatabase, *, leave_after_texts: int | None = None) -> None:
        self.db = db
        self.timeline: list[object] = []
        self.transactions: list[int] = []
        self.leave_after_texts = leave_after_texts

    def emit(self, payload: QaEventPayload) -> bool:
        texts = sum(isinstance(item, QaTextSegment) for item in self.timeline)
        if self.leave_after_texts is not None and texts >= self.leave_after_texts:
            return False
        self.transactions.append(open_transactions(self.db))
        self.timeline.append(payload)
        return True

    def on_answer(self, completed: QaCompleted) -> None:
        self.timeline.append(completed)


class RecordingVectors(QueryVectors):
    """查詢向量被要的時候，記下那時已經送了哪些事件。"""

    def __init__(self, recorder: Recorder) -> None:
        super().__init__()
        self.recorder = recorder
        self.sent_before: list[list[object]] = []

    def embed_query(self, text: Any) -> list[float]:
        self.sent_before.append(list(self.recorder.timeline))
        return super().embed_query(text)


def test_status_is_sent_before_retrieval_and_on_answer_comes_before_done(
    db: TestDatabase, database: Database, owner: MemberViewer, tracked: list[uuid.UUID]
) -> None:
    recorder = Recorder(db)
    vectors = RecordingVectors(recorder)
    llm = replies(fake_completion(ANSWER))

    completed = stream_question(
        owner,
        database,
        qa_setup(llm, embedding=vectors),
        question=QUESTION,
        scope=RetrievalScope.TRACKED,
        emit=recorder.emit,
        on_answer=recorder.on_answer,
    )

    assert vectors.sent_before == [[QaStatusEvent(code="searching")]]
    assert completed is not None
    assert recorder.timeline[-2] is completed
    assert isinstance(recorder.timeline[-1], QaDoneEvent)
    assert set(recorder.transactions) == {0}
    # 完整的 `QaAnswer`：段落＝送出的 `text`／`citation`（相鄰的文字併成一段）。
    answer = completed.answer
    assert isinstance(answer, QaAnswer)
    assert answer.route is QaRoute.ANSWER
    assert answer.grounded
    assert answer.segments == (
        QaTextSegment(text="信任會提高顧客忠誠度 "),
        QaCitationSegment(number=1, paper_id=tracked[0]),
        QaTextSegment(text="。滿意度也有影響 "),
        QaCitationSegment(number=2, paper_id=tracked[1]),
        QaTextSegment(text="。"),
    )
    sent = [
        item for item in recorder.timeline if isinstance(item, QaTextSegment | QaCitationSegment)
    ]
    assert "".join(item.text for item in sent if isinstance(item, QaTextSegment)) == "".join(
        item.text for item in answer.segments if isinstance(item, QaTextSegment)
    )
    assert [item for item in sent if isinstance(item, QaCitationSegment)] == [
        item for item in answer.segments if isinstance(item, QaCitationSegment)
    ]
    (run_id,) = execute(db, "SELECT id FROM derivation_run WHERE task = 'qa_answer'")[0]
    assert completed.run is not None
    assert completed.run.run_id == run_id
    assert completed.cost_usd == qa_ledger(db)[0][2]


def test_not_grounded_answer_is_saved_as_not_found(
    db: TestDatabase, database: Database, owner: MemberViewer, tracked: list[uuid.UUID]
) -> None:
    recorder = Recorder(db)

    completed = stream_question(
        owner,
        database,
        qa_setup(replies(fake_completion("answer\n沒有出處的回答 [8]。"))),
        question=QUESTION,
        scope=RetrievalScope.TRACKED,
        emit=recorder.emit,
        on_answer=recorder.on_answer,
    )

    assert completed is not None
    assert completed.answer.route is QaRoute.NOT_FOUND
    assert (completed.answer.segments, completed.answer.grounded) == ((), False)
    assert completed.answer.dropped_citations == 1


def test_on_answer_is_not_called_when_the_browser_leaves_or_the_run_fails(
    db: TestDatabase, database: Database, owner: MemberViewer, tracked: list[uuid.UUID]
) -> None:
    left = Recorder(db, leave_after_texts=2)
    llm = FakeLlmProvider([fake_completion(f"answer\n{LONG_TEXT}")], stream_chunk_size=4)
    assert (
        stream_question(
            owner,
            database,
            qa_setup(llm),
            question=QUESTION,
            scope=RetrievalScope.TRACKED,
            emit=left.emit,
            on_answer=left.on_answer,
        )
        is None
    )
    assert not any(
        isinstance(item, QaCompleted | QaDoneEvent | QaErrorEvent) for item in left.timeline
    )
    assert llm.streams_stopped_early == 1

    failed = Recorder(db)
    assert (
        stream_question(
            owner,
            database,
            qa_setup(replies(fake_completion("summary\n不在清單內"))),
            question=QUESTION,
            scope=RetrievalScope.TRACKED,
            emit=failed.emit,
            on_answer=failed.on_answer,
        )
        is None
    )
    assert not any(isinstance(item, QaCompleted) for item in failed.timeline)
    assert failed.timeline[-1] == QaErrorEvent(code="qa_route_invalid")


# --- 問答的檢索不翻譯（Kevin 2026-12-08 決定） ------------------------------------------------

ENGLISH = "made-up trust loyalty translation"  # 假翻譯（只有「找論文」那一條會拿到）
TRANSLATE_ON = RetrievalConfig.model_validate(QA_RETRIEVAL.model_dump() | {"query_translate": True})


@pytest.fixture
def executor(monkeypatch: pytest.MonkeyPatch) -> Iterator[ThreadPoolExecutor]:
    """這個測試自己的翻譯執行緒池與空的快取（比照 `test_query_translation.py`）。"""
    pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix="test-qa-translate")
    monkeypatch.setattr(query_translation, "_executor", pool)
    monkeypatch.setattr(query_translation, "_closed", False)
    query_translation.clear_translation_cache()
    yield pool
    pool.shutdown(wait=True)
    query_translation.clear_translation_cache()


def translated_setup(qa_llm: FakeLlmProvider, translator: FakeLlmProvider) -> QaSetup:
    """翻譯打開、也組好翻譯的 provider（正式 `main()` 有金鑰時就是這樣）。"""
    setup = qa_setup(qa_llm, retrieval=TRANSLATE_ON)
    translation = QueryTranslationSetup(
        provider=translator,
        gateway=gateway_config(PROMPTS),
        budget=budget_config(query_translate="1"),
        clock=setup.clock,
    )
    return replace(setup, retrieval=replace(setup.retrieval, translation=translation))


def translate_runs(db: TestDatabase) -> int:
    return int(
        execute(db, "SELECT count(*) FROM derivation_run WHERE task = 'query_translate'")[0][0]
    )


@pytest.mark.parametrize("path", ["stream", "whole"])
def test_qa_retrieval_is_never_translated_but_paper_search_still_is(
    db: TestDatabase,
    database: Database,
    owner: MemberViewer,
    tracked: list[uuid.UUID],
    executor: ThreadPoolExecutor,
    monkeypatch: pytest.MonkeyPatch,
    path: str,
) -> None:
    looked_up: list[str] = []
    real_get = query_translation._CACHE.get

    def spy_get(query: str) -> Any:
        looked_up.append(query)
        return real_get(query)

    monkeypatch.setattr(query_translation._CACHE, "get", spy_get)
    qa_llm = replies(fake_completion(ANSWER))
    translator = replies(fake_completion(ENGLISH))
    setup = translated_setup(qa_llm, translator)

    if path == "stream":
        _, events = api_for(database, owner, setup).ask("owner")
        assert only_done(events).grounded
    else:
        assert (
            answer_question(
                owner, database, setup, question=QUESTION, scope=RetrievalScope.TRACKED
            ).route
            is QaRoute.ANSWER
        )

    assert len(qa_llm.requests) == 1  # 只有問答那一次
    assert translator.requests == []
    assert looked_up == []  # 沒經過翻譯的快取
    assert translate_runs(db) == 0
    assert tables_containing(db, ENGLISH) == []

    # 對照：同一份檢索設定「找論文」照樣翻譯（譯文照 ADR-0068 存進帳本）。
    scope: MemberScope = RetrievalScope.TRACKED
    retrieve(
        owner,
        database,
        setup.retrieval,
        query=QUESTION,
        scope=scope,
        filters=PaperListFilters(scope=PaperListScope(scope)),
        k=20,
    )
    assert len(translator.requests) == 1
    assert looked_up == [QUESTION]
    assert translate_runs(db) == 1
    assert "llm_call" in tables_containing(db, ENGLISH)


# --- 換人測試的登記（`tests/permissions/cases.py` 的 `POST /api/v1/qa`） -------------------------

OTHER_EMAIL = "qa.stream.other@example.com"


def _framework_member(client: TestClient, database: Database, email: str, name: str) -> Member:
    member_id = allow_member(SystemViewer(), database, email=email, display_name=name).member_id
    response = client.post(
        "/api/v1/auth/fake-login",
        json={"member_id": str(member_id)},
        headers={"Origin": DEV_ORIGIN},
    )
    assert response.status_code == 200, response.text
    client.cookies.clear()
    name_value, _, rest = response.headers["set-cookie"].partition("=")
    assert name_value == SESSION_COOKIE
    return Member(member_id=str(member_id), token=rest.split(";", 1)[0], email=email)


def test_the_registered_qa_case_hides_my_private_paper_from_another_member(
    db: TestDatabase, database: Database, published: uuid.UUID
) -> None:
    # 權限框架的換人測試只收 404 或 JSON 空清單，串流端點放不進去（ADR-0072、決定紀錄）；這裡用
    # 框架的登記、送法與「打到登記的端點」核對，換成串流的判定：B 的串流沒有 A 的金絲雀、token、
    # 論文 ID，A 自己問（對照）出處是那篇私人論文。檢索用正式的設定與假的 provider（和登記的向量
    # 一致）。
    case = REGISTRY.cases[Endpoint("POST", QA_PATH)]
    assert case.exempt_reason is None
    search = paper_search_setup(now=NOW)
    assert search.provider is not None
    llm = replies(fake_completion("answer\n只有一篇 [1]，捏造的 [2]。"))
    setup = QaSetup(
        retrieval=RetrievalSetup(
            embedding=search.embedding,
            retrieval=search.retrieval,
            cloud_policy=search.cloud_policy,
            provider=search.provider,
            clock=search.clock,
        ),
        provider=llm,
        gateway=gateway_config(PROMPTS),
        budget=budget_config(),
        clock=lambda: NOW,
        topic_keys=TOPIC_KEYS,
    )
    api = StreamApi(database, setup, members={})
    owner = _framework_member(api.client, database, CANARY_EMAIL, "測試甲")
    other = _framework_member(api.client, database, OTHER_EMAIL, "測試乙")
    ctx = PermissionContext(
        app=api.app,
        owner=owner,
        other=other,
        origin=DEV_ORIGIN,
        extras={"database": database, "test_database": db},
    )

    request = case.call(ctx)
    ((private,),) = execute(
        db, "SELECT paper_id FROM library_item WHERE owner_id = %s", uuid.UUID(owner.member_id)
    )
    with capture_logs() as logs:
        as_other = ctx.send(ctx.other, case.endpoint, request)
    assert_reached(as_other, case.endpoint, "成員 B ")
    assert as_other.response.status_code == 200
    raw = as_other.response.content
    for secret in (CANARY, owner.token, str(private)):
        assert secret.encode() not in raw, secret
        assert secret not in repr(logs), secret
    other_events = events_of(raw)
    assert names(other_events) == ["status", "route", "done"]  # B 的文獻庫是空的
    assert payloads(other_events, QaRouteEvent) == [QaRouteEvent(route=QaRoute.NOT_FOUND)]
    assert llm.requests == []

    as_owner = ctx.send(ctx.owner, case.endpoint, request)
    assert_reached(as_owner, case.endpoint, "對照（成員 A）")
    owner_events = events_of(as_owner.response.content)
    cited = payloads(owner_events, QaCitationSegment)
    assert [(item.number, item.paper_id) for item in cited] == [(1, private)]
    assert only_done(owner_events).dropped_citations == 1
    assert CANARY in whole_request(llm.requests[0])  # A 的摘要確實送給了模型（對照有效）
