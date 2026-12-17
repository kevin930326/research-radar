"""問答紀錄與每日題數對真的 PostgreSQL（Story 5.3、FR-31、FR-35、NFR-16、AD-13、AD-26、ADR-0076）。

經正式的組裝（`install_api_routes` ＋ `build_qa_routes`）問答，看 `qa_log`、`qa_usage`、`done`
的剩餘題數與五個新端點：

- 存哪些：`answer`、`not_found`、`count_redirect`（帶主題 key）、`research_question` 各存一筆
  （問題、範圍、`QaAnswer`、沒有摘要的清單、時間）；`retrieval_only` 什麼都不存。
- 扣哪些：只有有出處的 `answer` 加一；沒有出處的 `answer` 記成 `not_found`、不扣。
- 不存不扣：中途離開、逾時、模型失敗、存紀錄失敗、加一失敗（同一個交易：紀錄也不留）。
- 兩題同時結束：兩題都算到（原子的 upsert）。
- 刪紀錄（單筆、全部）之後題數不變；全部刪除只刪自己的（45 筆＋別人的 3 筆）。
- 第 101 題：429 `qa_daily_limit_reached`、沒有開串流、沒有檢索、沒有呼叫模型、沒有記帳。
- 日期是台北時間：台北午夜（UTC 16:00）那一刻換日；UTC 還是同一天時題數已經算在台北的隔天。
- 清單一次 20 筆、新到舊、`next_cursor` 與 `total`；單筆是完整內容；別人的紀錄 404、清單是空的。
- 沒有 Anthropic 金鑰：問答 503，紀錄端點與 `/me/status` 照樣能用；沒組問答紀錄：五個端點 503。
- `/me/status`：A 用掉的題數不影響 B 看到的剩餘題數；熔斷時 `qa_retrieval_only` 是真。
- 日誌、稽核事件不帶問題、回答、論文 ID；讀回的 `answer` 不合格式 → 和不存在一樣 404。
- 讀回的內容驗不過：清單是 500（`no-store`）、單筆是 404；正式日誌設定渲染出來的所有輸出（含
  traceback）都沒有問題原文（審查 R-H2）。

模型一律是假的；問題、回答、向量都是測試自己編的。同步用 `threading.Barrier`（有上限），不固定等。
"""

import json
import logging
import threading
import uuid
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import replace
from datetime import UTC, date, datetime
from typing import Any

import anyio
import pytest
import structlog
from fastapi.testclient import TestClient
from structlog.testing import capture_logs

from radar.adapters.fake import FakeLlmProvider
from radar.adapters.fake.llm import fake_completion
from radar.adapters.fake.login import pick_member_identity
from radar.domain.ai_outputs import InputKind, LlmTask
from radar.domain.auth_settings import AuthSettings, Environment
from radar.domain.contracts import (
    Provenance,
    QaAnswer,
    QaCitationSegment,
    QaDoneEvent,
    QaErrorEvent,
    QaHistoryItem,
    QaNoAbstractItem,
    QaTextSegment,
)
from radar.domain.llm import LlmServerError, LlmTimeoutError
from radar.domain.qa import QaRoute
from radar.domain.retrieval import RetrievalScope
from radar.domain.viewer import MemberViewer
from radar.entrypoints.api.app import create_app
from radar.entrypoints.api.auth import SESSION_COOKIE, build_auth_routes
from radar.entrypoints.api.main import install_api_routes
from radar.entrypoints.api.qa import build_qa_routes
from radar.entrypoints.logging_config import configure_logging
from radar.repo import qa_history as qa_history_repo
from radar.repo.db import Database
from radar.repo.qa_history import create_qa_log
from radar.services import qa as qa_service_module
from radar.services import qa_history as qa_history_service
from radar.services.qa import QaCompleted, QaSetup, stream_question
from radar.services.qa_history import QaHistorySetup, record_qa_answer
from tests.database import TestDatabase
from tests.integration.test_embeddings import NOW
from tests.integration.test_paper_list_api import DEV_ORIGIN
from tests.integration.test_qa import (
    ANSWER,
    QUESTION,
    bare,
    qa_calls,
    qa_runs,
    qa_setup,
    replies,
    tables_containing,
    tracked,
)
from tests.integration.test_qa_stream import (
    LONG_TEXT,
    QA_PATH,
    WAIT_LIMIT,
    Exchange,
    StreamApi,
    drive,
    events_of,
    names,
    only_done,
    payloads,
)
from tests.integration.test_retrieval import QueryVectors, database, db, other, owner, published
from tests.llm_support import (
    budget_config,
    execute,
    insert_ledger,
    library_routes,
    paper_list_routes,
    paper_routes,
)

# fixture 從 test_retrieval、test_qa 借來
__all__ = ["bare", "database", "db", "other", "owner", "published", "tracked"]

HISTORY_PATH = "/api/v1/qa/history"
STATUS_PATH = "/api/v1/me/status"
LIMIT = 100  # config/retrieval.yaml 的 qa_daily_question_limit（測試的檢索設定沿用預設值）
TODAY = NOW.date()  # NOW 是 2026-11-15 04:00Z＝台北 12:00，同一天


# --- 組裝與讀表 -------------------------------------------------------------------------------


def api(database: Database, owner: MemberViewer, other: MemberViewer, setup: QaSetup) -> StreamApi:
    return StreamApi(database, setup, members={"owner": owner.member_id, "other": other.member_id})


def call(api: StreamApi, who: str, method: str, path: str, **kwargs: Any) -> Any:
    """`who` 帶自己的 session 與本站的 Origin 送一個請求。"""
    api.client.cookies.clear()
    headers = {
        "Origin": DEV_ORIGIN,
        "Cookie": f"{SESSION_COOKIE}={api.tokens[who]}",
        **kwargs.pop("headers", {}),
    }
    return api.client.request(method, path, headers=headers, **kwargs)


def logs_of(db: TestDatabase) -> list[tuple[Any, ...]]:
    return execute(
        db,
        "SELECT owner_id, question, scope, route, answer, no_abstract, created_at FROM qa_log"
        " ORDER BY created_at, id",
    )


def usage_of(db: TestDatabase) -> list[tuple[Any, ...]]:
    return execute(
        db,
        "SELECT owner_id, usage_date, question_count FROM qa_usage ORDER BY owner_id, usage_date",
    )


def set_usage(db: TestDatabase, member: MemberViewer, day: date, count: int) -> None:
    execute(
        db,
        "INSERT INTO qa_usage (owner_id, usage_date, question_count) VALUES (%s, %s, %s)",
        member.member_id,
        day,
        count,
    )


def qa_audit(db: TestDatabase) -> list[tuple[Any, ...]]:
    return execute(
        db,
        "SELECT action, target_type, target_id, detail FROM audit_event"
        " WHERE target_type = 'qa_log' ORDER BY created_at, id",
    )


class Clock:
    """測試可以撥的時鐘（`QaSetup.clock` 與題數都用它）。"""

    def __init__(self, now: datetime) -> None:
        self.now = now

    def __call__(self) -> datetime:
        return self.now


def at(setup: QaSetup, clock: Clock) -> QaSetup:
    return replace(setup, clock=clock)


def grounded(paper_id: uuid.UUID, text: str = "回答 ") -> QaAnswer:
    return QaAnswer(
        route=QaRoute.ANSWER,
        segments=(QaTextSegment(text=text), QaCitationSegment(number=1, paper_id=paper_id)),
        dropped_citations=0,
        grounded=True,
        provenance=Provenance(
            model="fake-model",
            generated_at=NOW,
            input_kind=InputKind.ABSTRACT,
            human_verified=False,
        ),
        topic_key=None,
    )


def put_logs(
    database: Database, member: MemberViewer, paper_id: uuid.UUID, count: int, *, prefix: str
) -> list[uuid.UUID]:
    """直接寫 `count` 筆紀錄（時間每筆差一分鐘），回 ID（舊到新）。"""
    ids: list[uuid.UUID] = []
    with database.transaction() as connection:
        for number in range(count):
            ids.append(
                create_qa_log(
                    connection,
                    owner_id=member.member_id,
                    question=f"{prefix} 第 {number} 題",
                    scope="tracked",
                    answer=grounded(paper_id, f"{prefix} 回答 {number} "),
                    no_abstract=(),
                    created_at=datetime(2026, 11, 15, 1, number, tzinfo=UTC),
                )
            )
    return ids


# --- 存哪些、扣哪些 ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("output", "route", "key", "remaining"),
    [
        (ANSWER, QaRoute.ANSWER, None, LIMIT - 1),
        ("not_found\n找不到", QaRoute.NOT_FOUND, None, LIMIT),
        ("research_question\n研究問題：", QaRoute.RESEARCH_QUESTION, None, LIMIT),
        (
            "count_redirect fintech_blockchain\n數量",
            QaRoute.COUNT_REDIRECT,
            "fintech_blockchain",
            LIMIT,
        ),
    ],
    ids=["answer", "not_found", "research_question", "count_redirect"],
)
def test_each_finished_route_is_saved_and_only_a_grounded_answer_counts(
    db: TestDatabase,
    database: Database,
    owner: MemberViewer,
    other: MemberViewer,
    tracked: list[uuid.UUID],
    bare: uuid.UUID,
    output: str,
    route: QaRoute,
    key: str | None,
    remaining: int,
) -> None:
    _, events = api(database, owner, other, qa_setup(replies(fake_completion(output)))).ask(
        "owner", scope="tracked"
    )

    done = only_done(events)
    assert done.remaining_questions == remaining
    ((owner_id, question, scope, stored_route, answer, no_abstract, created_at),) = logs_of(db)
    assert (owner_id, question, scope, stored_route) == (
        owner.member_id,
        QUESTION,
        "tracked",
        route,
    )
    stored = QaAnswer.model_validate(answer)
    assert (stored.route, stored.topic_key, stored.grounded) == (
        route,
        key,
        route is QaRoute.ANSWER,
    )
    assert stored.provenance == done.provenance
    assert [QaNoAbstractItem.model_validate(item) for item in no_abstract] == list(done.no_abstract)
    assert [item.paper_id for item in done.no_abstract] == [bare]
    assert created_at == NOW
    counted = [(owner.member_id, TODAY, 1)] if route is QaRoute.ANSWER else []
    assert usage_of(db) == counted


def test_retrieval_only_saves_nothing(
    db: TestDatabase,
    database: Database,
    owner: MemberViewer,
    other: MemberViewer,
    tracked: list[uuid.UUID],
) -> None:
    insert_ledger(db, tracked[0], LlmTask.ZH_SUMMARY, "50", NOW)  # 熔斷
    _, events = api(database, owner, other, qa_setup(replies(fake_completion(ANSWER)))).ask("owner")

    assert names(events) == ["status", "route", "done"]
    assert only_done(events).remaining_questions == LIMIT
    assert logs_of(db) == []
    assert usage_of(db) == []


def test_an_answer_without_a_valid_citation_is_saved_as_not_found_and_not_counted(
    db: TestDatabase,
    database: Database,
    owner: MemberViewer,
    other: MemberViewer,
    tracked: list[uuid.UUID],
) -> None:
    llm = replies(fake_completion("answer\n沒有出處的回答 [8]。"))
    _, events = api(database, owner, other, qa_setup(llm)).ask("owner")

    assert only_done(events).grounded is False
    assert only_done(events).remaining_questions == LIMIT
    ((_, _, _, route, answer, _, _),) = logs_of(db)
    assert route == QaRoute.NOT_FOUND
    assert QaAnswer.model_validate(answer).dropped_citations == 1
    assert usage_of(db) == []


# --- 不存不扣 ---------------------------------------------------------------------------------


CITED_LONG = f"answer\n信任 [1] {LONG_TEXT}"  # 先有一個有效的出處，後面還很長


def test_leaving_midway_saves_nothing_and_counts_nothing(
    db: TestDatabase,
    database: Database,
    owner: MemberViewer,
    other: MemberViewer,
    tracked: list[uuid.UUID],
) -> None:
    # 已經送出有效的出處之後才離開（審查 C-M2）：照樣不存不扣。
    llm = FakeLlmProvider([fake_completion(CITED_LONG)], stream_chunk_size=4)
    client_api = api(database, owner, other, qa_setup(llm))
    exchange = Exchange()

    def leave_after_a_citation_and_two_texts(current: Exchange) -> None:
        events = events_of(bytes(current.received))
        if payloads(events, QaCitationSegment) and len(payloads(events, QaTextSegment)) >= 2:
            current.leave.set()

    anyio.run(
        drive,
        client_api.app,
        client_api.tokens["owner"],
        exchange,
        leave_after_a_citation_and_two_texts,
    )

    events = events_of(bytes(exchange.received))
    assert payloads(events, QaCitationSegment) == [QaCitationSegment(number=1, paper_id=tracked[0])]
    assert "done" not in names(events)
    assert qa_runs(db) == [(None, "query", "failed", "qa_client_disconnected")]
    assert logs_of(db) == []
    assert usage_of(db) == []


def test_a_timeout_saves_nothing_and_counts_nothing(
    db: TestDatabase,
    database: Database,
    owner: MemberViewer,
    other: MemberViewer,
    tracked: list[uuid.UUID],
) -> None:
    llm = replies(LlmTimeoutError("開串流時逾時（測試）"))
    _, events = api(database, owner, other, qa_setup(llm)).ask("owner")

    assert payloads(events, QaErrorEvent) == [QaErrorEvent(code="llm_timeout")]
    assert "done" not in names(events)
    assert logs_of(db) == []
    assert usage_of(db) == []


def test_a_model_failure_saves_nothing_and_counts_nothing(
    db: TestDatabase,
    database: Database,
    owner: MemberViewer,
    other: MemberViewer,
    tracked: list[uuid.UUID],
) -> None:
    # 已經送出有效的出處之後才出錯（審查 C-M2）：只有 `error`、沒有 `done`，不存不扣。
    llm = FakeLlmProvider([fake_completion(CITED_LONG)], stream_chunk_size=6)
    llm.stream_error_after = (10, LlmServerError("供應商出錯（測試）", status=529))
    _, events = api(database, owner, other, qa_setup(llm)).ask("owner")

    assert payloads(events, QaCitationSegment) == [QaCitationSegment(number=1, paper_id=tracked[0])]
    assert payloads(events, QaErrorEvent) == [QaErrorEvent(code="llm_server_error")]
    assert names(events)[-1] == "error"
    assert "done" not in names(events)
    assert logs_of(db) == []
    assert usage_of(db) == []


def test_a_failed_save_sends_an_error_and_keeps_nothing(
    db: TestDatabase,
    database: Database,
    owner: MemberViewer,
    other: MemberViewer,
    tracked: list[uuid.UUID],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def broken(*_args: object, **_kwargs: object) -> uuid.UUID:
        raise RuntimeError("存紀錄失敗（測試）")

    monkeypatch.setattr(qa_history_service, "create_qa_log", broken)
    _, events = api(database, owner, other, qa_setup(replies(fake_completion(ANSWER)))).ask("owner")

    assert names(events)[-1] == "error"
    assert "done" not in names(events)
    assert payloads(events, QaErrorEvent) == [QaErrorEvent(code="internal_error")]
    assert logs_of(db) == []
    assert usage_of(db) == []


def test_a_failed_count_rolls_back_the_saved_record(
    db: TestDatabase,
    database: Database,
    owner: MemberViewer,
    other: MemberViewer,
    tracked: list[uuid.UUID],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def broken(*_args: object, **_kwargs: object) -> int:
        raise RuntimeError("加一失敗（測試）")

    monkeypatch.setattr(qa_history_service, "upsert_qa_usage", broken)
    _, events = api(database, owner, other, qa_setup(replies(fake_completion(ANSWER)))).ask("owner")

    assert "done" not in names(events)
    assert payloads(events, QaErrorEvent) == [QaErrorEvent(code="internal_error")]
    assert logs_of(db) == []  # 紀錄和加一在同一個交易：一起退回
    assert usage_of(db) == []


def test_two_answers_finishing_together_are_both_counted(
    db: TestDatabase,
    database: Database,
    owner: MemberViewer,
    tracked: list[uuid.UUID],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # 兩條都寫好紀錄、停在加一之前，再一起加一（各自開著交易）：兩題都要算到。
    together = threading.Barrier(2, timeout=WAIT_LIMIT)
    real = qa_history_repo.upsert_qa_usage

    def add_together(connection: Any, **kwargs: Any) -> int:
        together.wait()
        return real(connection, **kwargs)

    monkeypatch.setattr(qa_history_service, "upsert_qa_usage", add_together)
    history = QaHistorySetup(daily_limit=LIMIT, budget=budget_config(), clock=lambda: NOW)
    completed = QaCompleted(grounded(tracked[0]), None, None)

    def finish(_: int) -> int:
        return record_qa_answer(
            owner,
            database,
            history,
            question=QUESTION,
            scope=RetrievalScope.TRACKED,
            completed=completed,
        )

    with ThreadPoolExecutor(max_workers=2) as pool:
        remaining = sorted(pool.map(finish, range(2)))

    assert remaining == [LIMIT - 2, LIMIT - 1]
    assert usage_of(db) == [(owner.member_id, TODAY, 2)]
    assert len(logs_of(db)) == 2


def _record_into(database: Database, owner: MemberViewer) -> Any:
    """當 `on_answer` 的真的 `record_qa_answer`（上限 `LIMIT`、時鐘 `NOW`）。"""
    history = QaHistorySetup(daily_limit=LIMIT, budget=budget_config(), clock=lambda: NOW)

    def on_answer(completed: QaCompleted) -> int:
        return record_qa_answer(
            owner,
            database,
            history,
            question=QUESTION,
            scope=RetrievalScope.TRACKED,
            completed=completed,
        )

    return on_answer


def test_leaving_right_before_on_answer_saves_nothing_and_counts_nothing(
    db: TestDatabase,
    database: Database,
    owner: MemberViewer,
    tracked: list[uuid.UUID],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # 審查 C-H2：取消旗標在「組好要交給 `on_answer` 的東西」那一步才變 True（之前看都還在）：
    # 不叫 `on_answer`，不存不扣、不送 `done`。用包一層的 `replace`（組 `QaCompleted` 的最後一步）
    # 在那一刻設旗標。
    left = threading.Event()

    def replace_then_leave(obj: Any, /, **changes: Any) -> Any:
        result = replace(obj, **changes)  # `dataclasses.replace`（`services/qa` 用的同一個）
        if isinstance(obj, QaCompleted):
            left.set()
        return result

    monkeypatch.setattr(qa_service_module, "replace", replace_then_leave)
    sent: list[object] = []

    def emit(payload: object) -> bool:
        sent.append(payload)
        return True

    completed = stream_question(
        owner,
        database,
        qa_setup(replies(fake_completion(ANSWER))),
        question=QUESTION,
        scope=RetrievalScope.TRACKED,
        emit=emit,
        client_left=left.is_set,
        on_answer=_record_into(database, owner),
    )

    assert completed is None
    assert left.is_set()
    assert QaCitationSegment(number=1, paper_id=tracked[0]) in sent  # 已經送出有效的出處
    assert not any(isinstance(item, QaDoneEvent) for item in sent)
    assert logs_of(db) == []
    assert usage_of(db) == []


def test_done_that_cannot_be_sent_after_on_answer_still_saves_and_counts(
    db: TestDatabase, database: Database, owner: MemberViewer, tracked: list[uuid.UUID]
) -> None:
    # 審查 C-H2 的另一邊（ADR-0072）：`on_answer` 已經做完、`done` 才送不出去：照存、照扣。
    sent: list[object] = []

    def emit(payload: object) -> bool:
        if isinstance(payload, QaDoneEvent):
            return False
        sent.append(payload)
        return True

    completed = stream_question(
        owner,
        database,
        qa_setup(replies(fake_completion(ANSWER))),
        question=QUESTION,
        scope=RetrievalScope.TRACKED,
        emit=emit,
        on_answer=_record_into(database, owner),
    )

    assert completed is None
    assert len(logs_of(db)) == 1
    assert usage_of(db) == [(owner.member_id, TODAY, 1)]


# --- 刪紀錄不動題數 ---------------------------------------------------------------------------


def test_deleting_records_keeps_todays_count(
    db: TestDatabase,
    database: Database,
    owner: MemberViewer,
    other: MemberViewer,
    tracked: list[uuid.UUID],
) -> None:
    client_api = api(
        database, owner, other, qa_setup(replies(fake_completion(ANSWER), fake_completion(ANSWER)))
    )
    client_api.ask("owner")
    client_api.ask("owner")
    first = call(client_api, "owner", "GET", HISTORY_PATH).json()["items"][0]["id"]

    assert call(client_api, "owner", "DELETE", f"{HISTORY_PATH}/{first}").status_code == 200
    assert usage_of(db) == [(owner.member_id, TODAY, 2)]
    assert call(client_api, "owner", "DELETE", HISTORY_PATH).json() == {"deleted_count": 1}
    assert logs_of(db) == []
    assert usage_of(db) == [(owner.member_id, TODAY, 2)]
    assert call(client_api, "owner", "GET", STATUS_PATH).json()["remaining_questions"] == LIMIT - 2


# --- 題數用完 ---------------------------------------------------------------------------------


def test_the_101st_question_is_blocked_before_the_stream(
    db: TestDatabase,
    database: Database,
    owner: MemberViewer,
    other: MemberViewer,
    tracked: list[uuid.UUID],
) -> None:
    set_usage(db, owner, TODAY, LIMIT - 1)
    llm = replies(fake_completion(ANSWER), fake_completion(ANSWER))
    vectors = QueryVectors()
    client_api = api(database, owner, other, qa_setup(llm, embedding=vectors))

    _, events = client_api.ask("owner")  # 第 100 題照常
    assert only_done(events).remaining_questions == 0
    runs, calls, queries = qa_runs(db), qa_calls(db), list(vectors.queries)

    blocked = client_api.post("owner", QUESTION, "tracked", {})  # 第 101 題

    assert blocked.status_code == 429
    assert blocked.headers["content-type"].startswith("application/problem+json")
    assert blocked.headers["cache-control"] == "no-store"
    assert blocked.json()["code"] == "qa_daily_limit_reached"
    assert len(llm.requests) == 1  # 第 101 題沒有呼叫模型
    assert vectors.queries == queries  # 沒有檢索
    assert (qa_runs(db), qa_calls(db)) == (runs, calls)  # 沒有新的 run、沒有記帳
    assert len(logs_of(db)) == 1
    assert usage_of(db) == [(owner.member_id, TODAY, LIMIT)]
    # 別人照常（題數是每個人自己的）。
    assert client_api.post("other", QUESTION, "tracked", {}).status_code == 200


def _post_alone(app: Any, token: str) -> Any:
    """用另一個 TestClient 送一題（和別的執行緒裡正在跑的那一題不共用連線與 cookie）。"""
    client = TestClient(app, base_url="https://testserver")
    return client.post(
        QA_PATH,
        json={"question": QUESTION, "scope": "tracked"},
        headers={"Origin": DEV_ORIGIN, "Cookie": f"{SESSION_COOKIE}={token}"},
    )


def test_a_question_that_gets_its_slot_after_the_last_one_was_used_is_blocked(
    db: TestDatabase,
    database: Database,
    owner: MemberViewer,
    other: MemberViewer,
    tracked: list[uuid.UUID],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # 審查 C-H1：只剩 1 題。第一題停在存紀錄之前；第二題過了建回應前的檢查（還剩 1 題）之後，才讓
    # 第一題扣完最後一題、整條結束（名額還掉），第二題接著拿名額。拿到名額之後要再看一次：429、
    # 沒有開串流、沒有呼叫模型、沒有記帳。
    set_usage(db, owner, TODAY, LIMIT - 1)
    llm = replies(fake_completion(ANSWER), fake_completion(ANSWER))
    client_api = api(database, owner, other, qa_setup(llm))
    first_recording = threading.Event()
    first_may_record = threading.Event()
    hooked = threading.Event()
    real_record = qa_history_service.record_qa_answer
    real_count = qa_history_service.count_remaining_questions

    def record(*args: Any, **kwargs: Any) -> int:
        first_recording.set()
        assert first_may_record.wait(WAIT_LIMIT)
        return real_record(*args, **kwargs)

    with ThreadPoolExecutor(max_workers=1) as pool:

        def count(*args: Any, **kwargs: Any) -> int:
            remaining = real_count(*args, **kwargs)
            if first_recording.is_set() and not hooked.is_set():
                # 第二題的第一次檢查（看到還剩 1 題）：放第一題去扣，等它整條結束才回。
                hooked.set()
                first_may_record.set()
                first.result(timeout=WAIT_LIMIT)
            return remaining

        monkeypatch.setattr(qa_history_service, "record_qa_answer", record)
        monkeypatch.setattr(qa_history_service, "count_remaining_questions", count)
        first = pool.submit(client_api.ask, "owner")
        assert first_recording.wait(WAIT_LIMIT)
        runs, calls = qa_runs(db), qa_calls(db)

        second = _post_alone(client_api.app, client_api.tokens["owner"])

        _, events = first.result(timeout=WAIT_LIMIT)

    assert hooked.is_set()
    assert only_done(events).remaining_questions == 0
    assert second.status_code == 429
    assert second.headers["content-type"].startswith("application/problem+json")
    assert second.json()["code"] == "qa_daily_limit_reached"
    assert len(llm.requests) == 1  # 第二題沒有呼叫模型
    assert (qa_runs(db), qa_calls(db)) == (runs, calls)  # 沒有新的 run、沒有記帳
    assert usage_of(db) == [(owner.member_id, TODAY, LIMIT)]
    assert len(logs_of(db)) == 1


def test_the_day_turns_at_midnight_taipei_time(
    db: TestDatabase,
    database: Database,
    owner: MemberViewer,
    other: MemberViewer,
    tracked: list[uuid.UUID],
) -> None:
    clock = Clock(datetime(2026, 12, 9, 15, 59, 59, tzinfo=UTC))  # 台北 12-09 23:59:59
    set_usage(db, owner, date(2026, 12, 9), LIMIT)
    client_api = api(database, owner, other, at(qa_setup(replies(fake_completion(ANSWER))), clock))

    assert client_api.post("owner", QUESTION, "tracked", {}).status_code == 429
    clock.now = datetime(2026, 12, 9, 16, 0, tzinfo=UTC)  # 台北 12-10 00:00:00
    _, events = client_api.ask("owner")

    assert only_done(events).remaining_questions == LIMIT - 1
    assert usage_of(db) == [
        (owner.member_id, date(2026, 12, 9), LIMIT),
        (owner.member_id, date(2026, 12, 10), 1),
    ]


def test_the_date_is_taipei_not_utc(
    db: TestDatabase,
    database: Database,
    owner: MemberViewer,
    other: MemberViewer,
    tracked: list[uuid.UUID],
) -> None:
    # UTC 還是 12-09，台北已經是 12-10 00:30：算在 12-10。
    clock = Clock(datetime(2026, 12, 9, 16, 30, tzinfo=UTC))
    client_api = api(database, owner, other, at(qa_setup(replies(fake_completion(ANSWER))), clock))

    client_api.ask("owner")

    assert usage_of(db) == [(owner.member_id, date(2026, 12, 10), 1)]


def test_a_question_that_crosses_midnight_counts_on_the_new_day(
    db: TestDatabase,
    database: Database,
    owner: MemberViewer,
    other: MemberViewer,
    tracked: list[uuid.UUID],
) -> None:
    # 審查 C-M1：同一題在台北 12-09 23:59:59 通過檢查（那天還剩 1 題），檢索時時鐘走到 12-10
    # 00:00:00：只加新的一天，`done` 給新一天的剩餘。
    clock = Clock(datetime(2026, 12, 9, 15, 59, 59, tzinfo=UTC))
    set_usage(db, owner, date(2026, 12, 9), LIMIT - 1)

    class MidnightVectors(QueryVectors):
        def embed_query(self, text: Any) -> list[float]:
            clock.now = datetime(2026, 12, 9, 16, 0, tzinfo=UTC)
            return super().embed_query(text)

    vectors = MidnightVectors()
    setup = at(qa_setup(replies(fake_completion(ANSWER)), embedding=vectors), clock)
    _, events = api(database, owner, other, setup).ask("owner")

    assert vectors.queries  # 真的在串流中途撥了時鐘
    assert only_done(events).remaining_questions == LIMIT - 1
    assert usage_of(db) == [
        (owner.member_id, date(2026, 12, 9), LIMIT - 1),
        (owner.member_id, date(2026, 12, 10), 1),
    ]


def test_more_used_than_the_limit_still_shows_zero_and_blocks(
    db: TestDatabase,
    database: Database,
    owner: MemberViewer,
    other: MemberViewer,
    tracked: list[uuid.UUID],
) -> None:
    # 審查 A10：已用的比上限多（例如同時串流多扣的，或上限調低）：剩餘夾在 0、照樣 429；題數用完
    # 時本人的其他端點照常。
    set_usage(db, owner, TODAY, LIMIT + 5)
    (mine,) = put_logs(database, owner, tracked[0], 1, prefix="甲")
    llm = replies(fake_completion(ANSWER))
    client_api = api(database, owner, other, qa_setup(llm))

    blocked = client_api.post("owner", QUESTION, "tracked", {})
    status = call(client_api, "owner", "GET", STATUS_PATH)
    listed = call(client_api, "owner", "GET", HISTORY_PATH)
    entry = call(client_api, "owner", "GET", f"{HISTORY_PATH}/{mine}")

    assert (blocked.status_code, blocked.json()["code"]) == (429, "qa_daily_limit_reached")
    assert llm.requests == []
    assert (status.status_code, status.json()["remaining_questions"]) == (200, 0)
    assert (listed.status_code, listed.json()["total"]) == (200, 1)
    assert entry.status_code == 200
    assert call(client_api, "owner", "DELETE", f"{HISTORY_PATH}/{mine}").status_code == 200


def test_an_answer_marked_not_grounded_is_never_counted(
    db: TestDatabase, database: Database, owner: MemberViewer, tracked: list[uuid.UUID]
) -> None:
    # 審查 A7：`QaAnswer` 的驗證保證 answer ⇔ 有出處；萬一拿到沒驗過的物件（`model_copy` 不驗），
    # 扣題數也要看 `grounded`。
    inconsistent = grounded(tracked[0]).model_copy(update={"grounded": False})
    history = QaHistorySetup(daily_limit=LIMIT, budget=budget_config(), clock=lambda: NOW)

    remaining = record_qa_answer(
        owner,
        database,
        history,
        question=QUESTION,
        scope=RetrievalScope.TRACKED,
        completed=QaCompleted(inconsistent, None, None),
    )

    assert remaining == LIMIT
    assert usage_of(db) == []
    assert len(logs_of(db)) == 1


# --- 清單、單筆 -------------------------------------------------------------------------------


def test_history_lists_twenty_at_a_time_newest_first_with_the_total(
    db: TestDatabase,
    database: Database,
    owner: MemberViewer,
    other: MemberViewer,
    tracked: list[uuid.UUID],
) -> None:
    ids = put_logs(database, owner, tracked[0], 45, prefix="甲")
    # 另一位成員同一時間也有紀錄（審查 C-M4）：翻頁不會混進來。
    put_logs(database, other, tracked[0], 45, prefix="乙")
    client_api = api(database, owner, other, qa_setup(replies()))

    seen: list[str] = []
    cursor: str | None = None
    sizes: list[int] = []
    for _ in range(3):
        params = {} if cursor is None else {"cursor": cursor}
        response = call(client_api, "owner", "GET", HISTORY_PATH, params=params)
        assert response.status_code == 200
        assert response.headers["cache-control"] == "no-store"
        page = response.json()
        assert page["total"] == 45
        sizes.append(len(page["items"]))
        seen += [item["id"] for item in page["items"]]
        cursor = page["next_cursor"]

    assert sizes == [20, 20, 5]
    assert cursor is None
    assert seen == [str(item) for item in reversed(ids)]  # 新到舊
    first = call(client_api, "owner", "GET", HISTORY_PATH).json()["items"][0]
    assert first == {
        "id": str(ids[-1]),
        "question": "甲 第 44 題",
        "route": "answer",
        "created_at": "2026-11-15T01:44:00Z",
    }


def put_same_time_logs(
    database: Database, member: MemberViewer, paper_id: uuid.UUID, count: int
) -> list[uuid.UUID]:
    """`count` 筆時間完全一樣的紀錄（只靠 ID 排先後），回 ID。"""
    with database.transaction() as connection:
        return [
            create_qa_log(
                connection,
                owner_id=member.member_id,
                question=f"同時 第 {number} 題",
                scope="tracked",
                answer=grounded(paper_id),
                no_abstract=(),
                created_at=NOW,
            )
            for number in range(count)
        ]


def pages(api: StreamApi, who: str, cursor: str | None = None) -> list[dict[str, Any]]:
    """`who` 從 `cursor` 一路翻到最後一頁，回每一頁的 JSON。"""
    found: list[dict[str, Any]] = []
    for _ in range(10):
        params = {} if cursor is None else {"cursor": cursor}
        response = call(api, who, "GET", HISTORY_PATH, params=params)
        assert response.status_code == 200
        found.append(response.json())
        cursor = found[-1]["next_cursor"]
        if cursor is None:
            return found
    raise AssertionError("翻不完")


def test_exactly_twenty_records_fit_on_one_page(
    db: TestDatabase,
    database: Database,
    owner: MemberViewer,
    other: MemberViewer,
    tracked: list[uuid.UUID],
) -> None:
    # 審查 A14：剛好 20 筆時沒有下一頁。
    put_logs(database, owner, tracked[0], 20, prefix="甲")
    client_api = api(database, owner, other, qa_setup(replies()))

    (page,) = pages(client_api, "owner")

    assert (len(page["items"]), page["next_cursor"], page["total"]) == (20, None, 20)


def test_records_with_the_same_time_split_across_pages_without_gaps(
    db: TestDatabase,
    database: Database,
    owner: MemberViewer,
    other: MemberViewer,
    tracked: list[uuid.UUID],
) -> None:
    # 審查 A14、C-M4：25 筆時間一樣（20 筆那一頁的邊界落在同一個時間裡），另一位成員也有同一時間
    # 的紀錄：兩頁合起來剛好是自己的 25 筆，不重複、不漏、不混進別人的。
    mine = put_same_time_logs(database, owner, tracked[0], 25)
    put_same_time_logs(database, other, tracked[0], 25)
    client_api = api(database, owner, other, qa_setup(replies()))

    found = pages(client_api, "owner")

    assert [len(page["items"]) for page in found] == [20, 5]
    seen = [item["id"] for page in found for item in page["items"]]
    assert seen == sorted((str(item) for item in mine), reverse=True)  # 同時間照 ID 新到舊


def test_another_members_cursor_only_pages_through_my_own_records(
    db: TestDatabase,
    database: Database,
    owner: MemberViewer,
    other: MemberViewer,
    tracked: list[uuid.UUID],
) -> None:
    # 審查 C-M4：乙拿甲的 `next_cursor` 來翻：只會拿到乙自己、比那個位置舊的紀錄，總數是乙的。
    put_logs(database, owner, tracked[0], 45, prefix="甲")
    theirs = put_logs(database, other, tracked[0], 3, prefix="乙")
    client_api = api(database, owner, other, qa_setup(replies()))
    owner_cursor = call(client_api, "owner", "GET", HISTORY_PATH).json()["next_cursor"]
    assert owner_cursor is not None

    found = pages(client_api, "other", owner_cursor)

    items = [item for page in found for item in page["items"]]
    assert [item["id"] for item in items] == [str(item) for item in reversed(theirs)]
    assert all(item["question"].startswith("乙") for item in items)
    assert {page["total"] for page in found} == {3}


def test_the_page_and_the_total_come_from_one_snapshot(
    db: TestDatabase,
    database: Database,
    owner: MemberViewer,
    other: MemberViewer,
    tracked: list[uuid.UUID],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # 審查 C-M6：讀完這一頁、算總數之前，另一個請求刪光了紀錄（另一條連線、已提交）：這一頁的
    # 筆數和總數仍是同一份資料。
    put_logs(database, owner, tracked[0], 25, prefix="甲")
    real_count = qa_history_repo.count_qa_logs

    def count_after_someone_deleted(viewer: Any, connection: Any) -> int:
        execute(db, "DELETE FROM qa_log WHERE owner_id = %s", owner.member_id)
        return real_count(viewer, connection)

    monkeypatch.setattr(qa_history_service, "count_qa_logs", count_after_someone_deleted)
    client_api = api(database, owner, other, qa_setup(replies()))

    page = call(client_api, "owner", "GET", HISTORY_PATH).json()

    assert (len(page["items"]), page["total"]) == (20, 25)
    assert logs_of(db) == []  # 真的在中間刪掉了


@contextmanager
def rendered_logs(
    capsys: pytest.CaptureFixture[str], caplog: pytest.LogCaptureFixture
) -> Iterator[Callable[[], str]]:
    """換上正式的日誌設定（`configure_logging`：JSON 寫到 stdout，traceback 由 `format_exc_info`
    渲染），標準 logging 的紀錄另外也交給 `caplog`；離開時還原原本的設定。要在測試本體裡用（設定
    當下的 `sys.stdout` 才是 `capsys` 擷取的那一個）。

    給一個函式：到目前為止伺服器寫出的全部日誌文字（stdout、stderr、`caplog` 格式化後的紀錄，含
    traceback）。不用 `capture_logs`：它只留事件欄位、不渲染 traceback（審查 R-H2）。
    """
    root = logging.getLogger()
    saved_handlers, saved_level = list(root.handlers), root.level
    saved_structlog = structlog.get_config()
    capsys.readouterr()  # 之前的輸出不算
    configure_logging()
    root.addHandler(caplog.handler)
    written: list[str] = []

    def everything() -> str:
        captured = capsys.readouterr()
        written.extend((captured.out, captured.err))
        return "".join(written) + caplog.text

    try:
        yield everything
    finally:
        for handler in list(root.handlers):
            root.removeHandler(handler)
        for handler in saved_handlers:
            root.addHandler(handler)
        root.setLevel(saved_level)
        structlog.configure(**saved_structlog)


def json_records(output: str) -> list[dict[str, Any]]:
    """`rendered_logs` 輸出裡 JSON 的那幾行（stdout 的日誌）。"""
    records: list[dict[str, Any]] = []
    for line in output.splitlines():
        if line.startswith("{"):
            records.append(json.loads(line))
    return records


def test_a_stored_summary_that_fails_validation_is_an_error_not_a_bad_cursor(
    db: TestDatabase,
    database: Database,
    owner: MemberViewer,
    other: MemberViewer,
    tracked: list[uuid.UUID],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    caplog: pytest.LogCaptureFixture,
) -> None:
    # 審查 A5：讀回的清單驗不過（資料表的 CHECK 擋得住，這裡換掉 repo 的讀取來模擬）：不是 422
    # `request_invalid`，是固定的 500，記一筆只有錯誤類別的警告。
    # 審查 R-H2：pydantic 的驗證錯誤文字含 `input_value`（這裡就是帶金絲雀的問題）；伺服器寫出的
    # 任何日誌（含全站錯誤處理的 traceback）都不能有它。
    canary = "canary-qa-history-list-6b3f"

    def broken(*_args: object, **_kwargs: object) -> Any:
        return QaHistoryItem.model_validate({"question": canary})

    monkeypatch.setattr(qa_history_service, "list_qa_logs", broken)
    client_api = api(database, owner, other, qa_setup(replies()))

    with rendered_logs(capsys, caplog) as output_so_far:
        response = call(client_api, "owner", "GET", HISTORY_PATH)
        output = output_so_far()

    assert (response.status_code, response.json()) == (
        500,
        {
            "type": "about:blank",
            "title": "Internal Server Error",
            "status": 500,
            "code": "internal_error",
        },
    )
    assert canary not in response.text
    assert canary not in output
    assert response.headers["cache-control"] == "no-store"
    # 審查 R2-H1：比對整筆事件。只拿掉正式日誌設定每次值都不同的兩個欄位（`TimeStamper` 的時間、
    # 每個請求一個的 `request_id`，兩者都要在）；其餘欄位——含設定固定加上的 `logger`、`member_id`、
    # `job_id`——都要完全相等，多記一個欄位（例如紀錄 ID）就不相等。
    varying = ("timestamp", "request_id")
    warned = [
        record
        for record in json_records(output)
        if record.get("event") == "問答紀錄清單讀回的內容不合格式"
    ]
    assert [sorted(key for key in record if key in varying) for record in warned] == [
        sorted(varying)
    ]
    assert [
        {key: value for key, value in record.items() if key not in varying} for record in warned
    ] == [
        {
            "event": "問答紀錄清單讀回的內容不合格式",
            "error_type": "ValidationError",
            "level": "warning",
            "logger": "radar.services.qa_history",
            "member_id": None,
            "job_id": None,
        }
    ]
    # services 丟出的錯誤本身也不接著驗證錯誤：就算哪天沒在 api 轉掉、交給全站錯誤處理記
    # traceback（Starlette 的中介層會把 `__context__` 接回成 `__cause__`），也帶不出原始輸入。
    with pytest.raises(qa_history_service.QaHistoryUnreadableError) as raised:
        qa_history_service.list_qa_history(owner, database, after=None)
    assert raised.value.__cause__ is None
    assert raised.value.__context__ is None
    assert canary not in str(raised.value)


def test_a_corrupted_record_puts_nothing_of_it_into_any_log(
    db: TestDatabase,
    database: Database,
    owner: MemberViewer,
    other: MemberViewer,
    tracked: list[uuid.UUID],
    capsys: pytest.CaptureFixture[str],
    caplog: pytest.LogCaptureFixture,
) -> None:
    # 審查 R-H2 的單筆讀取：驗不過的值本身就是金絲雀（會出現在 pydantic 訊息的 `input_value`），
    # 問題原文也帶金絲雀。回 404、只記錯誤類別，渲染出來的日誌都沒有它（這一路不往外丟例外）。
    canary = "canary-qa-history-entry-91c4"
    (mine,) = put_logs(database, owner, tracked[0], 1, prefix=canary)
    execute(
        db,
        "UPDATE qa_log SET answer = jsonb_set(answer, '{dropped_citations}', to_jsonb(%s::text))"
        " WHERE id = %s",
        canary,
        mine,
    )
    client_api = api(database, owner, other, qa_setup(replies()))

    with rendered_logs(capsys, caplog) as output_so_far:
        response = call(client_api, "owner", "GET", f"{HISTORY_PATH}/{mine}")
        output = output_so_far()

    assert (response.status_code, response.json()["code"]) == (404, "not_found")
    assert canary not in response.text
    assert [record["error_type"] for record in json_records(output) if "error_type" in record] == [
        "ValidationError"
    ]
    assert canary not in output


def test_one_record_has_the_whole_answer(
    db: TestDatabase,
    database: Database,
    owner: MemberViewer,
    other: MemberViewer,
    tracked: list[uuid.UUID],
    bare: uuid.UUID,
) -> None:
    llm = replies(fake_completion("count_redirect fintech_blockchain\n數量"))
    client_api = api(database, owner, other, qa_setup(llm))
    client_api.ask("owner", scope="lab")
    (item,) = call(client_api, "owner", "GET", HISTORY_PATH).json()["items"]

    response = call(client_api, "owner", "GET", f"{HISTORY_PATH}/{item['id']}")

    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    entry = response.json()
    assert (entry["question"], entry["scope"]) == (QUESTION, "lab")
    assert entry["answer"]["route"] == "count_redirect"
    assert entry["answer"]["topic_key"] == "fintech_blockchain"
    assert [paper["paper_id"] for paper in entry["no_abstract"]] == [str(bare)]
    assert entry["created_at"] == "2026-11-15T04:00:00Z"


# 每次都不一樣的標頭（請求 ID）不比。
VOLATILE_HEADERS = frozenset({"x-request-id"})


def problem_view(response: Any) -> tuple[int, Any, dict[str, str]]:
    """一個錯誤回應拿來比對的部分：狀態碼、本文、標頭（拿掉每次不同的）。"""
    headers = {
        name.lower(): value
        for name, value in response.headers.items()
        if name.lower() not in VOLATILE_HEADERS
    }
    return response.status_code, response.json(), headers


def test_another_members_record_is_not_found_and_not_listed(
    db: TestDatabase,
    database: Database,
    owner: MemberViewer,
    other: MemberViewer,
    tracked: list[uuid.UUID],
) -> None:
    (mine,) = put_logs(database, owner, tracked[0], 1, prefix="甲")
    client_api = api(database, owner, other, qa_setup(replies()))
    not_found = {"type": "about:blank", "title": "Not Found", "status": 404, "code": "not_found"}

    read = call(client_api, "other", "GET", f"{HISTORY_PATH}/{mine}")
    removed = call(client_api, "other", "DELETE", f"{HISTORY_PATH}/{mine}")
    listed = call(client_api, "other", "GET", HISTORY_PATH)

    assert (read.status_code, read.json()) == (404, not_found)
    assert (removed.status_code, removed.json()) == (404, not_found)
    assert listed.json() == {"items": [], "next_cursor": None, "total": 0}
    assert len(logs_of(db)) == 1  # A 的那一筆還在
    assert qa_audit(db) == []
    # 和真的不存在、不是 UUID 的完全一樣：狀態碼、本文、標頭（審查 C-M4）。
    missing, bad = uuid.uuid4(), "not-a-uuid"
    for method in ("GET", "DELETE"):
        reference = problem_view(call(client_api, "other", method, f"{HISTORY_PATH}/{missing}"))
        assert problem_view(call(client_api, "other", method, f"{HISTORY_PATH}/{mine}")) == (
            reference
        )
        assert problem_view(call(client_api, "other", method, f"{HISTORY_PATH}/{bad}")) == (
            reference
        )
        assert reference[:2] == (404, not_found)
    assert len(logs_of(db)) == 1


def test_a_bad_cursor_or_id_is_rejected(
    database: Database, owner: MemberViewer, other: MemberViewer
) -> None:
    client_api = api(database, owner, other, qa_setup(replies()))

    cursor = call(client_api, "owner", "GET", HISTORY_PATH, params={"cursor": "not-a-cursor"})
    entry = call(client_api, "owner", "GET", f"{HISTORY_PATH}/not-a-uuid")

    assert (cursor.status_code, cursor.json()["code"]) == (422, "request_invalid")
    assert (entry.status_code, entry.json()["code"]) == (404, "not_found")


@pytest.mark.parametrize(
    "corrupt",
    [
        # `answer` 的欄位型別不對（CHECK 只看 route）
        "UPDATE qa_log SET answer = jsonb_set(answer, '{dropped_citations}', '\"many\"')"
        " WHERE id = %s",
        # 「可能相關、但沒有摘要」清單的一筆不合格式（CHECK 只看是不是陣列，審查 A9）
        'UPDATE qa_log SET no_abstract = \'[{"paper_id": "not-a-uuid"}]\' WHERE id = %s',
    ],
    ids=["answer", "no_abstract"],
)
def test_a_corrupted_stored_record_is_treated_as_missing(
    db: TestDatabase,
    database: Database,
    owner: MemberViewer,
    other: MemberViewer,
    tracked: list[uuid.UUID],
    corrupt: str,
) -> None:
    # 讀回的內容當使用者輸入驗：驗不過 → 和不存在完全一樣的 404（狀態碼、本文、標頭），日誌只有
    # 錯誤類別、沒有問題與回答（審查 A9）。
    canary = "canary-qa-history-corrupt-2d8a"
    (mine,) = put_logs(database, owner, tracked[0], 1, prefix=canary)
    execute(db, corrupt, mine)
    client_api = api(database, owner, other, qa_setup(replies()))
    missing = problem_view(call(client_api, "owner", "GET", f"{HISTORY_PATH}/{uuid.uuid4()}"))

    with capture_logs() as logs:
        response = call(client_api, "owner", "GET", f"{HISTORY_PATH}/{mine}")

    assert problem_view(response) == missing
    assert missing[0] == 404
    assert [entry["error_type"] for entry in logs if "error_type" in entry] == ["ValidationError"]
    assert canary not in repr(logs)
    assert str(tracked[0]) not in repr(logs)


# --- 刪除 -------------------------------------------------------------------------------------


def test_delete_all_removes_all_45_of_mine_and_none_of_theirs(
    db: TestDatabase,
    database: Database,
    owner: MemberViewer,
    other: MemberViewer,
    tracked: list[uuid.UUID],
) -> None:
    # 甲的 45 筆問題與回答都帶金絲雀（審查 C-M3）：刪完之後哪一張表、日誌都沒有副本。
    canary = "canary-qa-history-delete-all-71c4"
    put_logs(database, owner, tracked[0], 45, prefix=f"甲 {canary}")
    put_logs(database, other, tracked[0], 3, prefix="乙")
    client_api = api(database, owner, other, qa_setup(replies()))
    assert (
        len(call(client_api, "owner", "GET", HISTORY_PATH).json()["items"]) == 20
    )  # 畫面只載入 20
    assert tables_containing(db, canary) == ["qa_log"]

    with capture_logs() as logs:
        response = call(client_api, "owner", "DELETE", HISTORY_PATH)

    assert (response.status_code, response.json()) == (200, {"deleted_count": 45})
    assert response.headers["cache-control"] == "no-store"
    assert tables_containing(db, canary) == []  # 直接刪：deleted_record、稽核都沒有副本
    deleted = [entry for entry in logs if entry.get("event") == "已刪全部問答紀錄"]
    assert [entry["deleted_count"] for entry in deleted] == [45]
    assert canary not in repr(logs)
    owners = [row[0] for row in logs_of(db)]
    assert owners.count(owner.member_id) == 0
    assert owners.count(other.member_id) == 3
    assert qa_audit(db) == [("delete_all_qa_logs", "qa_log", None, {"deleted_count": 45})]
    again = call(client_api, "owner", "DELETE", HISTORY_PATH)
    assert again.json() == {"deleted_count": 0}
    assert len(qa_audit(db)) == 1  # 沒刪到不寫稽核


def test_deleting_one_record_returns_a_body_and_audits_only_the_count(
    db: TestDatabase,
    database: Database,
    owner: MemberViewer,
    other: MemberViewer,
    tracked: list[uuid.UUID],
) -> None:
    canary = "canary-qa-history-delete-5e1a"
    with database.transaction() as connection:
        mine = create_qa_log(
            connection,
            owner_id=owner.member_id,
            question=f"問題 {canary}",
            scope="personal",
            answer=grounded(tracked[0], f"回答 {canary} "),
            no_abstract=(),
            created_at=NOW,
        )
    client_api = api(database, owner, other, qa_setup(replies()))

    response = call(client_api, "owner", "DELETE", f"{HISTORY_PATH}/{mine}")

    assert (response.status_code, response.json()) == (200, {"deleted_count": 1})
    assert response.headers["cache-control"] == "no-store"
    assert qa_audit(db) == [("delete_qa_log", "qa_log", None, {"deleted_count": 1})]
    assert tables_containing(db, canary) == []  # 直接刪：deleted_record、稽核都沒有副本
    assert tables_containing(db, str(mine)) == []
    # 稽核事件沒有論文 ID（引用的論文只在紀錄裡）。
    assert "audit_event" not in tables_containing(db, str(tracked[0]))
    assert call(client_api, "owner", "DELETE", f"{HISTORY_PATH}/{mine}").status_code == 404


def test_deleting_needs_the_site_origin(
    db: TestDatabase,
    database: Database,
    owner: MemberViewer,
    other: MemberViewer,
    tracked: list[uuid.UUID],
) -> None:
    (mine,) = put_logs(database, owner, tracked[0], 1, prefix="甲")
    client_api = api(database, owner, other, qa_setup(replies()))
    elsewhere = {"Origin": "https://evil.example.com"}

    one = call(client_api, "owner", "DELETE", f"{HISTORY_PATH}/{mine}", headers=elsewhere)
    every = call(client_api, "owner", "DELETE", HISTORY_PATH, headers=elsewhere)

    assert (one.status_code, one.json()["code"]) == (403, "origin_rejected")
    assert (every.status_code, every.json()["code"]) == (403, "origin_rejected")
    assert len(logs_of(db)) == 1


def test_an_admin_cannot_read_list_or_delete_another_members_records(
    db: TestDatabase,
    database: Database,
    owner: MemberViewer,
    other: MemberViewer,
    tracked: list[uuid.UUID],
) -> None:
    # 審查 A8：管理者也只看得到、刪得到自己的（刪問答紀錄＝只有本人）。
    canary = "canary-qa-history-admin-0f9b"
    (mine,) = put_logs(database, owner, tracked[0], 1, prefix=canary)
    execute(db, "UPDATE member SET is_admin = true WHERE id = %s", other.member_id)
    admin = MemberViewer(other.member_id, is_admin=True)
    client_api = api(database, owner, other, qa_setup(replies()))
    missing = problem_view(call(client_api, "other", "GET", f"{HISTORY_PATH}/{uuid.uuid4()}"))

    read = call(client_api, "other", "GET", f"{HISTORY_PATH}/{mine}")
    removed = call(client_api, "other", "DELETE", f"{HISTORY_PATH}/{mine}")
    listed = call(client_api, "other", "GET", HISTORY_PATH)
    every = call(client_api, "other", "DELETE", HISTORY_PATH)

    assert problem_view(read) == missing
    assert problem_view(removed)[:2] == missing[:2]
    assert listed.json() == {"items": [], "next_cursor": None, "total": 0}
    assert every.json() == {"deleted_count": 0}
    # services 直接用管理者身分也一樣（不靠 session 有沒有讀到管理者旗標）。
    assert qa_history_service.get_qa_history_entry(admin, database, mine) is None
    assert qa_history_service.delete_qa_history_entry(admin, database, mine) is None
    assert qa_history_service.delete_all_qa_history(admin, database).deleted_count == 0
    assert qa_history_service.list_qa_history(admin, database, after=None).total == 0
    assert tables_containing(db, canary) == ["qa_log"]
    assert len(logs_of(db)) == 1


# --- 組裝 -------------------------------------------------------------------------------------


def _app(database: Database, owner: MemberViewer, qa_routes: Any) -> tuple[TestClient, str]:
    settings = AuthSettings(environment=Environment.DEVELOPMENT, fake_login=True)
    app = create_app(readiness_check=lambda: True)
    install_api_routes(
        app,
        auth_routes=build_auth_routes(database, settings, pick_member_identity, lambda: NOW),
        paper_routes=paper_routes(database),
        library_routes=library_routes(database),
        paper_list_routes=paper_list_routes(database),
        qa_routes=qa_routes,
    )
    client = TestClient(app, base_url="https://testserver")
    response = client.post(
        "/api/v1/auth/fake-login",
        json={"member_id": str(owner.member_id)},
        headers={"Origin": DEV_ORIGIN},
    )
    assert response.status_code == 200
    client.cookies.clear()
    token = response.headers["set-cookie"].partition("=")[2].split(";", 1)[0]
    return client, token


def test_history_and_status_work_without_an_anthropic_key(
    db: TestDatabase, database: Database, owner: MemberViewer, tracked: list[uuid.UUID]
) -> None:
    put_logs(database, owner, tracked[0], 1, prefix="甲")
    history = QaHistorySetup(daily_limit=LIMIT, budget=budget_config(), clock=lambda: NOW)
    client, token = _app(
        database, owner, build_qa_routes(database, None, max_streams=4, history=history)
    )
    headers = {"Origin": DEV_ORIGIN, "Cookie": f"{SESSION_COOKIE}={token}"}

    asked = client.post(QA_PATH, json={"question": QUESTION, "scope": "lab"}, headers=headers)
    listed = client.get(HISTORY_PATH, headers=headers)
    status = client.get(STATUS_PATH, headers=headers)

    assert (asked.status_code, asked.json()["code"]) == (503, "qa_not_configured")
    assert (listed.status_code, listed.json()["total"]) == (200, 1)
    assert status.json() == {
        "remaining_questions": LIMIT,
        "daily_question_limit": LIMIT,
        "qa_retrieval_only": False,
        "processing_uploads": 0,
        "unseen_uploads": 0,
        "awaiting_confirmation": 0,
    }


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("GET", HISTORY_PATH),
        ("GET", f"{HISTORY_PATH}/{uuid.UUID(int=1)}"),
        ("DELETE", f"{HISTORY_PATH}/{uuid.UUID(int=1)}"),
        ("DELETE", HISTORY_PATH),
        ("GET", STATUS_PATH),
    ],
)
def test_without_the_history_assembly_the_endpoints_say_not_configured(
    database: Database, owner: MemberViewer, method: str, path: str
) -> None:
    client, token = _app(database, owner, None)

    response = client.request(
        method, path, headers={"Origin": DEV_ORIGIN, "Cookie": f"{SESSION_COOKIE}={token}"}
    )

    assert (response.status_code, response.json()["code"]) == (503, "qa_not_configured")


# --- /me/status -------------------------------------------------------------------------------


def test_my_used_questions_do_not_change_what_another_member_sees(
    db: TestDatabase,
    database: Database,
    owner: MemberViewer,
    other: MemberViewer,
    tracked: list[uuid.UUID],
) -> None:
    set_usage(db, owner, TODAY, 3)
    client_api = api(database, owner, other, qa_setup(replies()))

    mine = call(client_api, "owner", "GET", STATUS_PATH)
    theirs = call(client_api, "other", "GET", STATUS_PATH)

    assert mine.headers["cache-control"] == "no-store"
    assert mine.json() == {
        "remaining_questions": LIMIT - 3,
        "daily_question_limit": LIMIT,
        "qa_retrieval_only": False,
        "processing_uploads": 0,
        "unseen_uploads": 0,
        "awaiting_confirmation": 0,
    }
    assert theirs.json() == {
        "remaining_questions": LIMIT,
        "daily_question_limit": LIMIT,
        "qa_retrieval_only": False,
        "processing_uploads": 0,
        "unseen_uploads": 0,
        "awaiting_confirmation": 0,
    }


def test_status_reports_the_breaker(
    db: TestDatabase,
    database: Database,
    owner: MemberViewer,
    other: MemberViewer,
    tracked: list[uuid.UUID],
) -> None:
    insert_ledger(db, tracked[0], LlmTask.ZH_SUMMARY, "50", NOW)  # 熔斷
    client_api = api(database, owner, other, qa_setup(replies()))

    assert call(client_api, "owner", "GET", STATUS_PATH).json()["qa_retrieval_only"] is True


# --- 日誌 -------------------------------------------------------------------------------------


def test_logs_never_carry_the_question_the_answer_or_paper_ids(
    db: TestDatabase,
    database: Database,
    owner: MemberViewer,
    other: MemberViewer,
    tracked: list[uuid.UUID],
) -> None:
    question_canary = "canary-qa-history-question-90c2"
    answer_canary = "canary-qa-history-answer-4d7e"
    llm = replies(fake_completion(f"answer\n信任 {answer_canary} [1]。"))
    client_api = api(database, owner, other, qa_setup(llm))

    # 另外兩筆也帶金絲雀，全部刪除時真的刪到（審查 C-M3）。
    put_logs(database, owner, tracked[1], 2, prefix=question_canary)

    with capture_logs() as logs:
        client_api.ask("owner", question=f"信任會影響忠誠度嗎 {question_canary}")
        items = call(client_api, "owner", "GET", HISTORY_PATH).json()["items"]
        (asked,) = [item for item in items if item["question"].startswith("信任")]
        read = call(client_api, "owner", "GET", f"{HISTORY_PATH}/{asked['id']}")
        one = call(client_api, "owner", "DELETE", f"{HISTORY_PATH}/{asked['id']}")
        every = call(client_api, "owner", "DELETE", HISTORY_PATH)

    assert len(items) == 3
    assert read.status_code == 200
    assert answer_canary in read.text  # 真的讀到含金絲雀的內容
    assert (one.status_code, one.json()) == (200, {"deleted_count": 1})
    assert (every.status_code, every.json()) == (200, {"deleted_count": 2})
    assert logs_of(db) == []
    saved = [entry for entry in logs if entry.get("event") == "問答：存紀錄"]
    assert [(entry["route"], entry["counted"]) for entry in saved] == [("answer", True)]
    # 紀錄 ID 只出現在共用的請求日誌路徑（和論文頁一樣），不算內容。
    text = repr(logs)
    for secret in (question_canary, answer_canary, str(tracked[0]), str(tracked[1])):
        assert secret not in text, secret
