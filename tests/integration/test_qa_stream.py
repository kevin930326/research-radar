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
- 修正輪（審查 C2～C4、C6、C8、C10～C12）：瀏覽器在沒有事件可送時離開（非回答路由送完 `route`、
  第一行還沒收完、出處扣住中）也停止要字、帳有記、名額還回來；最後一段文字之後、`done` 之前離開不叫
  `on_answer`；串流的連線開了卻拿不到用量、中途斷掉、結尾沒有累計用量時照估的記（假 HTTP 回應）；
  取得串流物件時就丟錯、run 不留在 `running`；表列的終止分支（空白回答、拒答、截斷、開串流前失敗、
  正常結束）核對 SSE、帳本與 run；provider 交出的原始回應不進帳本。
- 第二輪修正（審查 C2、O2、O3）：真的 Anthropic adapter＋假 HTTP，瀏覽器離開之後供應商只送 `ping`
  → 下一個 `ping` 就停止要字、照估的記帳；開串流的重試之間離開 → 不再重試、不記帳；端點的斷線測試
  等到取消旗標真的設了才往下；檢索完、交給閘門前離開也記「問答：結束」。
- 第三輪修正（Codex 第二次複查 C2 剩下的部分）：送出一段之後瀏覽器才離開、供應商下一個事件是錯誤
  → 照「離開」記（不送 `error`、帳照估的記）。

模型一律是假的（`FakeLlmProvider`），prompt 用 repo 裡真的 `prompts/qa_answer/v1.md`；標題、摘要、
問題、回答、向量都是測試自己編的。同步用假模型的計數與事件，不固定等幾秒。
"""

import json
import threading
import uuid
from collections.abc import Callable, Generator, Iterator
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field, replace
from functools import partial
from typing import Any

import anyio
import anyio.from_thread
import anyio.lowlevel
import anyio.to_thread
import httpx2
import pytest
import stamina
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
from radar.domain.llm import (
    LlmRequest,
    LlmServerError,
    LlmStreamEvent,
    LlmStreamFinished,
    LlmTimeoutError,
    system_prompt,
)
from radar.domain.paper_list import PaperListFilters, PaperListScope
from radar.domain.papers import PaperOrigin
from radar.domain.pricing import estimate_input_tokens
from radar.domain.qa import QaRoute
from radar.domain.retrieval import RetrievalConfig, RetrievalScope
from radar.domain.viewer import MemberViewer, SystemViewer
from radar.entrypoints.api.app import create_app
from radar.entrypoints.api.auth import EXPECTED_MEMBER_HEADER, SESSION_COOKIE, build_auth_routes
from radar.entrypoints.api.main import install_api_routes
from radar.entrypoints.api.qa import EVENT_NAMES, build_qa_routes
from radar.repo.db import Database
from radar.repo.llm_ledger import create_paperless_derivation_run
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
    sent_texts,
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
    response_texts,
)
from tests.unit.test_anthropic_adapter import Recorder as HttpRecorder
from tests.unit.test_llm_streaming import (
    PING,
    STOP,
    Body,
    _block_start,
    _delta,
    _message_delta,
    _ok_parts,
    _provider,
    _start,
    _stream_response,
)

# fixture 從 test_retrieval、test_qa 借來
__all__ = ["bare", "database", "db", "other", "owner", "published", "tracked"]

EVENT_MODELS: dict[str, type[BaseModel]] = {name: model for model, name in EVENT_NAMES.items()}
# 瀏覽器只收這六種事件（這個檔自己寫死，不跟著正式碼的名稱表走，審查 A23）。
SIX_EVENTS = frozenset({"route", "status", "text", "citation", "done", "error"})
QA_PATH = "/api/v1/qa"
WAIT_LIMIT = 10.0  # 這個檔自己的等待上限（秒）：回歸時以斷言失敗結束、不會整輪掛住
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
        assert name in SIX_EVENTS, name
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

    def __init__(
        self,
        database: Database,
        setup: QaSetup,
        *,
        members: dict[str, uuid.UUID],
        max_streams: int = 4,
    ):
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
            qa_routes=build_qa_routes(database, setup, max_streams=max_streams),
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

    def post(self, who: str, question: str, scope: str, headers: dict[str, str]) -> Any:
        self.client.cookies.clear()
        return self.client.post(
            QA_PATH,
            json={"question": question, "scope": scope},
            headers={
                "Origin": DEV_ORIGIN,
                "Cookie": f"{SESSION_COOKIE}={self.tokens[who]}",
                **headers,
            },
        )

    def ask(
        self,
        who: str,
        question: str = QUESTION,
        scope: str = "tracked",
        headers: dict[str, str] | None = None,
    ) -> tuple[bytes, list[tuple[str, Any]]]:
        """`who` 問一題，回（原始位元組, 驗過的事件）。"""
        response = self.post(who, question, scope, headers or {})
        assert response.status_code == 200, response.text
        assert response.headers["content-type"].startswith("text/event-stream")
        return response.content, events_of(response.content)


def api_for(
    database: Database, owner: MemberViewer, setup: QaSetup, *, max_streams: int = 4
) -> StreamApi:
    return StreamApi(database, setup, members={"owner": owner.member_id}, max_streams=max_streams)


def finished_logs(logs: list[Any]) -> list[Any]:
    """「問答：結束」那幾筆（先確認真的接到了那幾次請求的日誌，負向斷言才算數，審查 A20）。"""
    return [entry for entry in logs if entry.get("event") == "問答：結束"]


def test_event_names_are_exactly_the_six() -> None:
    assert set(EVENT_MODELS) == SIX_EVENTS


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

    # 乙的三次請求另外收日誌（審查 C10、A19）：完整的秘密（金絲雀與兩篇私人論文的 ID）都不能在裡面。
    with capture_logs() as other_logs:
        for scope, (references, listed) in expected.items():
            raw, events = api.ask("other", scope=scope)
            for needle in secrets:
                assert needle.encode() not in raw, (scope, needle)
            cited = {item.paper_id for item in payloads(events, QaCitationSegment)}
            assert cited <= references, scope
            assert cited, scope
            assert {item.paper_id for item in only_done(events).no_abstract} == listed, scope
    assert len(finished_logs(other_logs)) == 3  # 真的接到了乙那三次的日誌
    for needle in secrets:
        assert needle not in repr(other_logs), needle
    # 對照：甲自己用 personal 問，拿得到自己的私人論文（出處與沒有摘要的清單）。
    with capture_logs() as own_logs:
        own_raw, own_events = api.ask("owner", scope="personal")
    assert {item.paper_id for item in payloads(own_events, QaCitationSegment)} == {private}
    assert {item.paper_id for item in only_done(own_events).no_abstract} == {private_bare}
    assert str(private).encode() in own_raw
    assert len(finished_logs(own_logs)) == 1
    for needle in secrets:
        assert needle not in repr(own_logs), needle  # 日誌不記出處（甲自己的也一樣）
    # 甲問的那一次，摘要與假設原句的金絲雀確實送給了模型（換人那三次都沒有；審查 A24）。
    for needle in (abstract_canary, hypothesis_canary):
        assert [needle in whole_request(request) for request in llm.requests] == [
            False,
            False,
            False,
            True,
        ], needle


def test_another_member_cannot_ask_as_me_with_the_expected_member_header(
    db: TestDatabase,
    database: Database,
    owner: MemberViewer,
    other: MemberViewer,
    tracked: list[uuid.UUID],
) -> None:
    # 審查 C10：乙的 session 帶甲的 `X-Radar-Expected-Member` → 開串流之前就拒絕（409），不檢索、
    # 不呼叫模型。
    embedding = QueryVectors()
    llm = replies(fake_completion(ANSWER))
    api = StreamApi(
        database,
        qa_setup(llm, embedding=embedding),
        members={"owner": owner.member_id, "other": other.member_id},
    )

    response = api.post(
        "other", QUESTION, "personal", {EXPECTED_MEMBER_HEADER: str(owner.member_id)}
    )

    assert response.status_code == 409
    assert response.headers["content-type"] == "application/problem+json"
    assert response.json()["code"] == "member_changed"
    assert embedding.queries == []
    assert llm.requests == []
    assert qa_runs(db) == []
    # 對照：乙帶自己的 ID 照常問得到。
    _, events = api.ask(
        "other", scope="tracked", headers={EXPECTED_MEMBER_HEADER: str(other.member_id)}
    )
    assert only_done(events).grounded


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
    assert len(finished_logs(logs)) == 1  # 真的接到了這次請求的日誌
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
    canary = "canary-qa-stream-midway-3b8c"
    llm = FakeLlmProvider([fake_completion(f"answer\n{canary} {LONG_TEXT}")], stream_chunk_size=6)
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
    assert qa_calls(db) == [(None, None, None, "req_fake_0001")]
    assert tables_containing(db, canary) == []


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
    assert qa_calls(db) == [(None, None, None, "req_fake_0001")]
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
    assert question_canary in whole_request(llm.requests[0])  # 對照：問題真的送進了請求
    assert question_canary.encode() not in raw
    assert only_done(events).grounded
    assert qa_calls(db) == [(None, None, None, "req_fake_0001")]
    assert qa_ledger(db)[0][3] == "end_turn"  # 正常收完：照供應商的用量
    # 對照：`tables_containing` 真的掃得到 `llm_call`（寫進去的 request ID 找得到）。
    assert "llm_call" in tables_containing(db, "req_fake_0001")
    assert tables_containing(db, answer_canary) == ["qa_log"]
    assert tables_containing(db, question_canary) == ["qa_log"]
    assert answer_canary not in repr(logs)
    assert question_canary not in repr(logs)
    # 送出的出處（論文 ID）也不進日誌（NFR-15，審查 A19）。
    assert [item.paper_id for item in payloads(events, QaCitationSegment)] == [tracked[0]]
    assert str(tracked[0]) not in repr(logs)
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
    # 權限框架的換人測試已經有串流的判定（`run_stream_cross_member_case`，ADR-0072）；這裡另外用
    # 框架的登記、送法與「打到登記的端點」再核對一次：B 的串流沒有 A 的金絲雀、token、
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
    assert len(finished_logs(logs)) == 1  # 真的接到了這次請求的日誌（審查 A20）
    raw = as_other.response.content
    texts = response_texts(as_other.response)  # 本文與每個標頭（審查 A22）
    for secret in (CANARY, owner.token, str(private)):
        assert secret.encode() not in raw, secret
        assert not any(secret in text for text in texts), secret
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


# --- 修正輪：沒有事件可送時離開（審查 C2、C3） -------------------------------------------------


def left_at(llm: FakeLlmProvider, chunk: int) -> threading.Event:
    """模型交出第 `chunk` 段時設「瀏覽器離開了」的旗標（只設一次）。"""
    left = threading.Event()

    def on_chunk(count: int) -> None:
        if count == chunk:
            left.set()

    llm.on_stream_chunk = on_chunk
    return left


def ask_until_left(
    db: TestDatabase,
    database: Database,
    owner: MemberViewer,
    llm: FakeLlmProvider,
    left: threading.Event,
    recorder: Recorder | None = None,
) -> tuple[QaCompleted | None, Recorder]:
    recorder = recorder or Recorder(db)
    completed = stream_question(
        owner,
        database,
        qa_setup(llm),
        question=QUESTION,
        scope=RetrievalScope.TRACKED,
        emit=recorder.emit,
        client_left=left.is_set,
        on_answer=recorder.on_answer,
    )
    return completed, recorder


def kinds(timeline: list[object]) -> list[str]:
    return [type(item).__name__ for item in timeline]


def assert_stopped_because_left(db: TestDatabase) -> None:
    assert qa_runs(db) == [(None, "query", "failed", "qa_client_disconnected")]
    ((input_tokens, output_tokens, cost, stop_reason),) = qa_ledger(db)
    assert (input_tokens, stop_reason) == (100, "stream_stopped_client_left")
    assert output_tokens >= 1
    assert cost > 0
    assert qa_calls(db) == [(None, None, None, "req_fake_0001")]


@pytest.mark.parametrize(
    ("output", "chunk_size", "leave_at", "sent"),
    [
        # 非回答路由送完 `route` 之後：後面的字都丟掉、沒有事件可送（第一行在第 3 段收完）。
        (
            f"not_found\n{LONG_TEXT}",
            4,
            6,
            ["QaStatusEvent", "QaStatusEvent", "QaRouteEvent"],
        ),
        # 第一行還沒收完。
        (f"answer\n{LONG_TEXT}", 1, 3, ["QaStatusEvent", "QaStatusEvent"]),
        # 出處扣住中（第 11 段是 `[`，第 12 段的 `1` 一到就停）。
        (
            "answer\n信任 [1]。" + LONG_TEXT,
            1,
            12,
            ["QaStatusEvent", "QaStatusEvent", "QaRouteEvent"] + ["QaTextSegment"] * 3,
        ),
    ],
    ids=["after-route", "first-line", "citation-held"],
)
def test_leaving_when_nothing_is_being_sent_still_stops_asking_the_model(
    db: TestDatabase,
    database: Database,
    owner: MemberViewer,
    tracked: list[uuid.UUID],
    output: str,
    chunk_size: int,
    leave_at: int,
    sent: list[str],
) -> None:
    llm = FakeLlmProvider([fake_completion(output)], stream_chunk_size=chunk_size)
    left = left_at(llm, leave_at)

    completed, recorder = ask_until_left(db, database, owner, llm, left)

    assert completed is None
    assert llm.streamed_chunks == leave_at  # 旗標一設，下一段就不要了
    assert llm.streams_stopped_early == 1
    assert kinds(recorder.timeline) == sent  # 沒有 done、error、on_answer
    assert_stopped_because_left(db)


class LeaveOnLastText(Recorder):
    """送出最後一段文字（以 `last` 結尾）時，瀏覽器跟著離開；這一次送出本身成功。"""

    def __init__(self, db: TestDatabase, last: str) -> None:
        super().__init__(db)
        self.last = last
        self.left = threading.Event()

    def emit(self, payload: QaEventPayload) -> bool:
        if self.left.is_set():
            return False
        sent = super().emit(payload)
        if isinstance(payload, QaTextSegment) and payload.text.endswith(self.last):
            self.left.set()
        return sent


def test_leaving_after_the_last_text_does_not_call_on_answer(
    db: TestDatabase, database: Database, owner: MemberViewer, tracked: list[uuid.UUID]
) -> None:
    # 審查 C3：最後一段文字送出之後、`done` 之前離開，模型正常結束：不叫 `on_answer`、不送 `done`；
    # 已經花的錢照確切用量記。
    llm = replies(fake_completion("answer\n信任 [1] 結尾的話"))
    recorder = LeaveOnLastText(db, "話")  # 最後一段文字可能被切開，看最後一個字

    completed, _ = ask_until_left(db, database, owner, llm, recorder.left, recorder)

    assert completed is None
    sent = kinds(recorder.timeline)
    assert sent[:3] == ["QaStatusEvent", "QaStatusEvent", "QaRouteEvent"]
    assert set(sent[3:]) == {"QaTextSegment", "QaCitationSegment"}  # 沒有 done、沒有 on_answer
    assert sent.count("QaCitationSegment") == 1
    last = recorder.timeline[-1]
    assert isinstance(last, QaTextSegment)
    assert last.text.endswith("話")
    assert recorder.left.is_set()
    assert qa_runs(db) == [(None, "query", "succeeded", None)]
    ((input_tokens, output_tokens, _, stop_reason),) = qa_ledger(db)
    assert (input_tokens, output_tokens, stop_reason) == (100, 20, "end_turn")


def test_leaving_before_the_model_is_called_records_nothing(
    db: TestDatabase,
    database: Database,
    owner: MemberViewer,
    tracked: list[uuid.UUID],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # 閘門建好 run 之後、開串流之前離開：不呼叫模型、不記帳，run 標成瀏覽器離開。
    llm = replies(fake_completion(ANSWER))
    left = threading.Event()

    def create_then_leave(*args: Any, **kwargs: Any) -> Any:
        run_id = create_paperless_derivation_run(*args, **kwargs)
        left.set()
        return run_id

    monkeypatch.setattr(
        "radar.services.llm_gateway.create_paperless_derivation_run", create_then_leave
    )

    completed, recorder = ask_until_left(db, database, owner, llm, left)

    assert completed is None
    assert left.is_set()
    assert llm.requests == []
    assert qa_ledger(db) == []
    assert qa_runs(db) == [(None, "query", "failed", "qa_client_disconnected")]
    assert kinds(recorder.timeline) == ["QaStatusEvent", "QaStatusEvent"]  # 沒有 error


def test_leaving_before_composing_creates_no_run(
    db: TestDatabase, database: Database, owner: MemberViewer, tracked: list[uuid.UUID]
) -> None:
    # 檢索之後、交給閘門之前就離開：不建 run、不呼叫模型；日誌照樣有「問答：結束」（審查 O3）。
    llm = replies(fake_completion(ANSWER))
    recorder = Recorder(db)
    left = threading.Event()

    def emit(payload: QaEventPayload) -> bool:
        sent = recorder.emit(payload)
        if payload == QaStatusEvent(code="composing"):
            left.set()
        return sent

    with capture_logs() as logs:
        completed = stream_question(
            owner,
            database,
            qa_setup(llm),
            question=QUESTION,
            scope=RetrievalScope.TRACKED,
            emit=emit,
            client_left=left.is_set,
            on_answer=recorder.on_answer,
        )

    assert completed is None
    assert llm.requests == []
    assert qa_runs(db) == []
    assert qa_ledger(db) == []
    # 審查 O3：這條路也記一筆「問答：結束」（瀏覽器離開、沒呼叫；不含問題）。
    (finished,) = finished_logs(logs)
    assert finished["client_left"] is True
    assert finished["failure_reason"] == "qa_client_disconnected"
    assert (finished["called"], finished["outcome"], finished["sent_papers"]) == (False, None, 0)
    assert QUESTION not in repr(logs)


async def drive_until(
    app: Any,
    token: str,
    exchange: Exchange,
    delivered: anyio.Event,
    *,
    first_body: Callable[[], Any] | None = None,
) -> None:
    """`drive` 的變形：`receive` 交出 `http.disconnect` 時設 `delivered`；`first_body` 在第一塊本文
    送到時被等（模擬伺服器暫時送不出去）。"""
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
        "client": ("testclient", 50000),
        "server": ("testserver", 443),
    }
    bodies = 0

    async def receive() -> dict[str, Any]:
        if not exchange.body_sent:
            exchange.body_sent = True
            return {"type": "http.request", "body": payload, "more_body": False}
        await exchange.leave.wait()
        delivered.set()
        return {"type": "http.disconnect"}

    async def send(message: dict[str, Any]) -> None:
        nonlocal bodies
        if message["type"] == "http.response.start":
            exchange.status = message["status"]
        elif message["type"] == "http.response.body":
            if message.get("body") and bodies == 0 and first_body is not None:
                await first_body()
            bodies += 1
            exchange.received.extend(message.get("body", b""))

    with anyio.fail_after(WAIT_LIMIT):
        await app(scope, receive, send)


def test_leaving_through_the_endpoint_while_no_event_is_sent_returns_the_slot(
    db: TestDatabase,
    database: Database,
    owner: MemberViewer,
    tracked: list[uuid.UUID],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # 審查 C2：直接驅動 ASGI；非回答路由送完 `route` 之後瀏覽器離開（`receive` 收到
    # `http.disconnect`），工作執行緒下一段就停、名額還回來（上限 1，第二題照常回 200）。
    llm = FakeLlmProvider(
        [fake_completion(f"not_found\n{LONG_TEXT}"), fake_completion(ANSWER)],
        stream_chunk_size=4,
    )
    flags: list[Callable[[], bool]] = []
    original = stream_question

    def capture_flag(*args: Any, **kwargs: Any) -> Any:
        flags.append(kwargs["client_left"])  # 端點交給服務層的取消旗標
        return original(*args, **kwargs)

    monkeypatch.setattr("radar.services.qa.stream_question", capture_flag)
    api = api_for(database, owner, qa_setup(llm), max_streams=1)
    exchange = Exchange()
    delivered = anyio.Event()
    leave_at = 6
    seen_before_next_chunk: list[bool] = []

    async def leave_and_wait() -> None:
        exchange.leave.set()
        with anyio.fail_after(WAIT_LIMIT):
            await delivered.wait()
            # 等到取消旗標真的設了才回去（不靠事件迴圈處理的先後順序，審查 O2）：每圈讓出一次，
            # 讓收到斷線的那一步做完。
            while not flags[0]():
                await anyio.lowlevel.checkpoint()

    def on_chunk(count: int) -> None:
        if count == leave_at:
            # 工作執行緒自己等到 `receive` 真的交出了 `http.disconnect`、旗標也設了才往下。
            anyio.from_thread.run(leave_and_wait)
            seen_before_next_chunk.append(flags[0]())

    llm.on_stream_chunk = on_chunk

    anyio.run(drive_until, api.app, api.tokens["owner"], exchange, delivered)

    events = events_of(bytes(exchange.received))
    assert len(flags) == 1
    assert seen_before_next_chunk == [True]
    assert exchange.status == 200
    assert names(events) == ["status", "status", "route"]
    assert llm.streamed_chunks == leave_at
    assert llm.streams_stopped_early == 1
    assert_stopped_because_left(db)

    llm.on_stream_chunk = None
    _, again = api.ask("owner")
    assert names(again)[-1] == "done"


def test_retrieval_waits_until_the_first_status_is_really_sent(
    db: TestDatabase, database: Database, owner: MemberViewer, tracked: list[uuid.UUID]
) -> None:
    # 審查 C5：伺服器送第一塊本文（`searching`）時卡住一陣子；這段期間不准開始檢索。
    first_sent = threading.Event()
    seen: list[bool] = []

    class Vectors(QueryVectors):
        def embed_query(self, text: Any) -> list[float]:
            seen.append(first_sent.is_set())
            return super().embed_query(text)

    async def pause() -> None:
        # 讓出很多次（每次都繞一趟執行緒池）：工作執行緒若沒在等，這段期間就會去檢索。
        for _ in range(20):
            await anyio.to_thread.run_sync(lambda: None)
        first_sent.set()

    llm = replies(fake_completion(ANSWER))
    api = api_for(database, owner, qa_setup(llm, embedding=Vectors()))
    exchange = Exchange()

    anyio.run(
        partial(drive_until, first_body=pause),
        api.app,
        api.tokens["owner"],
        exchange,
        anyio.Event(),
    )

    assert names(events_of(bytes(exchange.received)))[-1] == "done"
    assert seen == [True]


# --- 修正輪：終止分支表（審查 C11） ------------------------------------------------------------


@pytest.mark.parametrize(
    ("reply", "ending", "run", "ledger", "call"),
    [
        (
            fake_completion("answer\n   "),
            ("error", "qa_answer_empty"),
            ("failed", "qa_answer_empty"),
            [(100, 20, "end_turn")],
            [(None, None, None, "req_fake_0001")],
        ),
        (
            fake_completion("不行", stop_reason="refusal"),
            ("error", "llm_refusal"),
            ("failed", "llm_refusal"),
            [(100, 20, None)],
            [(None, "llm_refusal", None, "req_fake_0001")],
        ),
        (
            fake_completion("answer\n很長的回答", stop_reason="max_tokens"),
            ("error", "llm_truncated"),
            ("failed", "llm_truncated"),
            [(100, 20, None)],
            [(None, "llm_truncated", None, "req_fake_0001")],
        ),
        (
            LlmTimeoutError("開串流時逾時（測試）"),
            ("error", "llm_timeout"),
            ("failed", "llm_timeout"),
            [],
            [],
        ),
        (
            fake_completion(ANSWER),
            ("done", None),
            ("succeeded", None),
            [(100, 20, "end_turn")],
            [(None, None, None, "req_fake_0001")],
        ),
    ],
    ids=["blank-answer", "refusal", "truncated", "failed-before-open", "normal"],
)
def test_every_ending_through_the_endpoint(
    db: TestDatabase,
    database: Database,
    owner: MemberViewer,
    tracked: list[uuid.UUID],
    reply: Any,
    ending: tuple[str, str | None],
    run: tuple[str, str | None],
    ledger: list[tuple[int, int, str | None]],
    call: list[tuple[Any, ...]],
) -> None:
    llm = replies(reply)

    _, events = api_for(database, owner, qa_setup(llm)).ask("owner")

    last_name, last_code = ending
    assert names(events)[-1] == last_name
    assert names(events).count("done") + names(events).count("error") == 1
    if last_name == "error":
        assert payloads(events, QaErrorEvent) == [QaErrorEvent(code=last_code)]
    assert qa_runs(db) == [(None, "query", *run)]
    rows = qa_ledger(db)
    assert [(row[0], row[1], row[3]) for row in rows] == ledger  # 確切用量（不是起始或估的）
    assert all(row[2] > 0 for row in rows)
    assert qa_calls(db) == call


# --- 修正輪：原始回應不進帳本（審查 C12） ------------------------------------------------------


class RawCanaryProvider:
    """包住替身：結束事件交出帶原始回應金絲雀的 `LlmResult`（替身自己會把 `raw` 清掉）。"""

    def __init__(self, inner: FakeLlmProvider, canary: str) -> None:
        self.inner = inner
        self.canary = canary

    def complete(self, request: LlmRequest) -> Any:
        return self.inner.complete(request)

    def stream_complete(self, request: LlmRequest) -> Generator[LlmStreamEvent]:
        for event in self.inner.stream_complete(request):
            if isinstance(event, LlmStreamFinished):
                event = LlmStreamFinished(replace(event.result, raw={"made_up": self.canary}))
            yield event


def test_the_raw_response_never_reaches_the_ledger(
    db: TestDatabase, database: Database, owner: MemberViewer, tracked: list[uuid.UUID]
) -> None:
    canary = "canary-qa-stream-raw-9e42"
    provider = RawCanaryProvider(replies(fake_completion(ANSWER)), canary)

    with capture_logs() as logs:
        _, events = api_for(database, owner, qa_setup(provider)).ask("owner")

    assert names(events)[-1] == "done"
    assert qa_calls(db) == [(None, None, None, "req_fake_0001")]
    assert tables_containing(db, canary) == []
    assert len(finished_logs(logs)) == 1
    assert canary not in repr(logs)


# --- 修正輪：取得串流物件就出錯（審查 C8） -----------------------------------------------------


class FailingProvider:
    """`stream_complete` 在回 generator 之前（`eager`）或第一次取事件時丟 `error`。"""

    def __init__(self, error: Exception, *, eager: bool) -> None:
        self.error = error
        self.eager = eager
        self.calls = 0

    def complete(self, request: LlmRequest) -> Any:
        raise AssertionError("問答走串流，不該呼叫 complete")

    def stream_complete(self, request: LlmRequest) -> Iterator[LlmStreamEvent]:
        self.calls += 1
        if self.eager:
            raise self.error
        return self._lazy()

    def _lazy(self) -> Generator[LlmStreamEvent]:
        raise self.error
        yield  # 讓這個函式是 generator


@pytest.mark.parametrize("eager", [True, False], ids=["on-call", "on-first-event"])
@pytest.mark.parametrize(
    ("error", "code", "failure"),
    [
        (LlmServerError("供應商出錯（測試）", status=529), "llm_server_error", "llm_server_error"),
        (RuntimeError("非預期的錯（測試）"), "internal_error", None),
    ],
    ids=["llm-error", "unexpected"],
)
def test_a_provider_failing_before_any_event_does_not_leave_the_run_running(
    db: TestDatabase,
    database: Database,
    owner: MemberViewer,
    tracked: list[uuid.UUID],
    error: Exception,
    code: str,
    failure: str | None,
    eager: bool,
) -> None:
    provider = FailingProvider(error, eager=eager)

    _, events = api_for(database, owner, qa_setup(provider)).ask("owner")

    assert provider.calls == 1
    assert names(events) == ["status", "status", "error"]
    assert payloads(events, QaErrorEvent) == [QaErrorEvent(code=code)]
    ((status, reason),) = [(row[2], row[3]) for row in qa_runs(db)]
    assert status == "failed"
    if failure is not None:
        assert reason == failure
    assert qa_ledger(db) == []  # 連線沒開：沒有東西可記


# --- 修正輪：真的 Anthropic adapter＋假 HTTP 回應的記帳（審查 C4、C6、A2） --------------------


class RequestSpy:
    """包住 provider，記下閘門送出的 `LlmRequest`（算送出前的輸入估計用）。"""

    def __init__(self, inner: Any) -> None:
        self.inner = inner
        self.requests: list[LlmRequest] = []

    def complete(self, request: LlmRequest) -> Any:
        raise AssertionError("問答走串流，不該呼叫 complete")

    def stream_complete(self, request: LlmRequest) -> Iterator[LlmStreamEvent]:
        self.requests.append(request)
        return self.inner.stream_complete(request)  # type: ignore[no-any-return]


def http_calls(db: TestDatabase) -> list[tuple[Any, ...]]:
    return execute(
        db,
        "SELECT c.input_tokens, c.output_tokens, c.stop_reason, c.response_id, c.request_id,"
        " c.output_reject_reason, c.raw_response"
        " FROM llm_call c JOIN derivation_run r ON r.id = c.run_id"
        " WHERE r.task = 'qa_answer' ORDER BY c.created_at, c.id",
    )


LONG_PIECE = "answer\n" + "很長的回答。" * 50


@pytest.mark.parametrize(
    ("parts", "ending", "expected"),
    [
        # 連線開了（200），只送了 `ping` 就斷：輸入用送出前的估計、輸出照收到的字估（審查 C4）。
        ([PING], "llm_connection_error", "opened-only"),
        # 收到 `message_delta`（累計 500）之後、`message_stop` 之前斷：用最近一次的累計數
        # （審查 C6）。
        (
            [
                _start(),
                _block_start(0),
                _delta(0, "answer\n部分"),
                _message_delta(output_tokens=500),
            ],
            "llm_connection_error",
            "latest-delta",
        ),
        # 有 `message_stop`、沒有 `message_delta`：開始時的輸出 1 不當確切值，照收到的字估
        # （審查 A2）。
        (
            [_start(), _block_start(0), _delta(0, LONG_PIECE), STOP],
            "llm_malformed_response",
            "no-delta",
        ),
        # 正常：照 `message_start` 的輸入與 `message_delta` 的輸出。
        (_ok_parts(["answer\n信任", "提高 [1]", "。"]), None, "normal"),
    ],
    ids=["opened-only", "latest-delta", "no-delta", "normal"],
)
def test_the_ledger_with_a_real_adapter_and_fake_http(
    db: TestDatabase,
    database: Database,
    owner: MemberViewer,
    tracked: list[uuid.UUID],
    parts: list[bytes],
    ending: str | None,
    expected: str,
) -> None:
    body = Body(parts)
    recorder = HttpRecorder(lambda: _stream_response(iter(body)))
    spy = RequestSpy(_provider(recorder))
    setup = qa_setup(spy)

    _, events = api_for(database, owner, setup).ask("owner")

    assert len(recorder.requests) == 1
    assert body.closed
    if ending is None:
        assert names(events)[-1] == "done"
    else:
        assert payloads(events, QaErrorEvent) == [QaErrorEvent(code=ending)]
    (request,) = spy.requests
    token_estimate = setup.gateway.models.token_estimate
    before_sending = estimate_input_tokens(
        [system_prompt(request), *sent_texts(request)], token_estimate
    )
    received = streamed_text(events)
    ((input_tokens, output_tokens, stop_reason, response_id, request_id, reject, raw_saved),) = (
        http_calls(db)
    )
    assert request_id == "req_stream_0001"  # 連線一開就拿得到
    assert raw_saved is None
    match expected:
        case "opened-only":
            assert received == ""
            assert (input_tokens, output_tokens) == (
                before_sending,
                estimate_input_tokens([], token_estimate),
            )
            assert (stop_reason, response_id, reject) == ("stream_stopped_error", None, None)
        case "latest-delta":
            assert (input_tokens, output_tokens) == (1234, 500)
            assert (stop_reason, response_id, reject) == (
                "stream_stopped_error",
                "msg_stream_0001",
                None,
            )
        case "no-delta":
            assert (input_tokens, stop_reason, reject) == (
                1234,
                "stream_stopped_error",
                "llm_malformed_response",
            )
            # 輸出照收到的字估（不是開始時的 1）。
            assert output_tokens == estimate_input_tokens([LONG_PIECE], token_estimate)
            assert output_tokens > 1
        case "normal":
            assert (input_tokens, output_tokens) == (1234, 42)
            assert (stop_reason, response_id, reject) == ("end_turn", "msg_stream_0001", None)
    assert qa_runs(db)[0][2] == ("succeeded" if ending is None else "failed")


# --- 第二輪修正：供應商只送 `ping`、重試之間離開（審查 C2） -------------------------------------


def test_only_pings_after_leaving_still_stop_asking_the_model(
    db: TestDatabase, database: Database, owner: MemberViewer, tracked: list[uuid.UUID]
) -> None:
    # 收到第一段字之後瀏覽器離開，供應商接著只送 `ping`（最多 200 個）：閘門在下一個 `ping` 就拿回
    # 控制權、關掉串流，照估的記帳（舊寫法 adapter 自己略過 `ping`，要讀到 `message_delta` 才停）。
    left = threading.Event()
    pings = 200
    pulled: list[bytes] = []
    closed: list[bool] = []

    def body() -> Iterator[bytes]:
        try:
            for part in (_start(), _block_start(0), _delta(0, "answer\n部分的回答")):
                pulled.append(part)
                yield part
            left.set()  # 瀏覽器這時離開；之後供應商只送 `ping`
            for _ in range(pings):
                pulled.append(PING)
                yield PING
            for part in (_message_delta(output_tokens=999), STOP):
                pulled.append(part)
                yield part
        finally:
            closed.append(True)

    http = HttpRecorder(lambda: _stream_response(body()))
    recorder = Recorder(db)
    setup = qa_setup(_provider(http))

    completed = stream_question(
        owner,
        database,
        setup,
        question=QUESTION,
        scope=RetrievalScope.TRACKED,
        emit=recorder.emit,
        client_left=left.is_set,
        on_answer=recorder.on_answer,
    )

    assert completed is None
    assert len(http.requests) == 1
    assert closed == [True]
    # 只讀到第一個 `ping` 左右（解碼器一次可能多讀一塊），沒有讀完 200 個。
    assert pulled.count(PING) <= 2
    assert kinds(recorder.timeline) == [
        "QaStatusEvent",
        "QaStatusEvent",
        "QaRouteEvent",
        "QaTextSegment",
    ]
    assert qa_runs(db) == [(None, "query", "failed", "qa_client_disconnected")]
    ((input_tokens, output_tokens, stop_reason, response_id, request_id, reject, raw_saved),) = (
        http_calls(db)
    )
    token_estimate = setup.gateway.models.token_estimate
    # 輸入是 `message_start` 的確切數字；輸出照收到的字估（沒有讀到結尾的 999）。
    assert (input_tokens, stop_reason) == (1234, "stream_stopped_client_left")
    assert output_tokens == estimate_input_tokens(["answer\n部分的回答"], token_estimate)
    assert (response_id, request_id, reject, raw_saved) == (
        "msg_stream_0001",
        "req_stream_0001",
        None,
        None,
    )


def test_leaving_between_retries_does_not_retry(
    db: TestDatabase, database: Database, owner: MemberViewer, tracked: list[uuid.UUID]
) -> None:
    # 開串流第一次失敗（529、會重試）的同時瀏覽器離開：adapter 在重試之前交回控制權，閘門看到旗標就
    # 關掉，不送第二次；供應商沒收下請求、沒有用量，不記帳。
    left = threading.Event()

    def overloaded_then_leave() -> httpx2.Response:
        left.set()
        return httpx2.Response(529, json={"type": "error", "error": {"type": "overloaded_error"}})

    http = HttpRecorder(
        overloaded_then_leave, lambda: _stream_response(b"".join(_ok_parts(["answer\nA"])))
    )
    recorder = Recorder(db)

    # 退避不真的等（stamina 的測試模式；次數照 provider 的設定）。
    with stamina.set_testing(True, attempts=100, cap=True):
        completed = stream_question(
            owner,
            database,
            qa_setup(_provider(http)),
            question=QUESTION,
            scope=RetrievalScope.TRACKED,
            emit=recorder.emit,
            client_left=left.is_set,
            on_answer=recorder.on_answer,
        )

    assert completed is None
    assert len(http.requests) == 1
    assert qa_ledger(db) == []
    assert qa_runs(db) == [(None, "query", "failed", "qa_client_disconnected")]
    assert kinds(recorder.timeline) == ["QaStatusEvent", "QaStatusEvent"]  # 沒有 error


class LeaveOnChunk(Recorder):
    """假模型交出第 `chunk` 段、這一段的文字送出之後，瀏覽器跟著離開（這一次送出本身成功）。"""

    def __init__(self, db: TestDatabase, llm: FakeLlmProvider, chunk: int) -> None:
        super().__init__(db)
        self.llm = llm
        self.chunk = chunk
        self.left = threading.Event()

    def emit(self, payload: QaEventPayload) -> bool:
        if self.left.is_set():
            return False
        sent = super().emit(payload)
        if isinstance(payload, QaTextSegment) and self.llm.streamed_chunks == self.chunk:
            self.left.set()
        return sent


def test_a_model_error_after_leaving_is_recorded_as_leaving(
    db: TestDatabase, database: Database, owner: MemberViewer, tracked: list[uuid.UUID]
) -> None:
    # Codex 第二次複查（C2 剩下的部分）：閘門看過旗標、送出第 4 段之後瀏覽器才離開，供應商下一個
    # 事件就是錯誤 → 照「離開」記（`stream_stopped_client_left`、`qa_client_disconnected`），不當成
    # 供應商出錯；已經花的錢照估的記，也不送 `error`。
    llm = FakeLlmProvider([fake_completion(f"answer\n{LONG_TEXT}")], stream_chunk_size=6)
    llm.stream_error_after = (4, LlmServerError("供應商送了錯誤事件（測試）", status=529))
    recorder = LeaveOnChunk(db, llm, 4)

    completed, _ = ask_until_left(db, database, owner, llm, recorder.left, recorder)

    assert completed is None
    assert recorder.left.is_set()
    assert llm.streamed_chunks == 4
    assert llm.streams_stopped_early == 1
    assert "QaErrorEvent" not in kinds(recorder.timeline)
    assert kinds(recorder.timeline)[-1] == "QaTextSegment"
    assert_stopped_because_left(db)
