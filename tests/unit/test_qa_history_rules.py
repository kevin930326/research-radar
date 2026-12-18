"""問答紀錄與每日題數的規則（Story 5.3、FR-31、AD-13、ADR-0076）：不連資料庫、不呼叫模型。

- 題數算在台北時間的哪一天（台北午夜＝UTC 16:00 換日；沒有時區的時鐘丟錯）。
- 上限的設定：`retrieval.yaml` 寫著 100；只收 1 到 10000 的整數（不收字串、布林）；沒寫是
  100；`QaHistorySetup` 也只收正整數。
- 合約：`topic_key` 只有 `count_redirect` 帶；紀錄不收 `retrieval_only`；剩餘題數、刪了幾筆不收
  負數；`MemberStatus` 的上限至少 1。
- 只給擁有者的讀取條件：系統與公開身分直接丟錯；成員只看自己的 `owner_id`。
- 問答端點的閘門：今天還剩 0 題 → 429 `qa_daily_limit_reached`（problem+json、不快取），沒有開串流、
  沒有呼叫問答；還剩 1 題照常；沒登入先 401、不查題數。
"""

import uuid
from dataclasses import replace
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, get_args

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from radar.config import load_retrieval_config
from radar.domain.ai_outputs import InputKind
from radar.domain.contracts import (
    MemberStatus,
    Provenance,
    QaAnswer,
    QaCitationSegment,
    QaDoneEvent,
    QaHistoryDeleted,
    QaHistoryEntry,
    QaHistoryItem,
    QaHistoryPage,
    QaStoredRouteName,
    QaTextSegment,
)
from radar.domain.permissions import PermissionDeniedError
from radar.domain.qa import QaRoute
from radar.domain.retrieval import RetrievalConfig, RetrievalScope
from radar.domain.viewer import MemberViewer, PublicViewer, SystemViewer
from radar.entrypoints.api.auth import SESSION_COOKIE
from radar.repo.qa_history import create_qa_log, list_qa_logs
from radar.repo.visibility import visible_owner_only_rows
from radar.services.qa import QaCompleted
from radar.services.qa_history import (
    QaHistorySetup,
    delete_all_qa_history,
    delete_qa_history_entry,
    record_qa_answer,
    usage_date,
)
from tests.llm_support import budget_config
from tests.unit.test_api_auth import GOOD_TOKEN, ORIGIN
from tests.unit.test_api_qa import BODY, FakeQa, _app, _post

ROOT = Path(__file__).resolve().parents[2]
PAPER_ID = uuid.UUID("018f0000-0000-7000-8000-0000000000d1")
AT = datetime(2026, 11, 15, 4, 0, tzinfo=UTC)
SHIPPED = load_retrieval_config({"RADAR_CONFIG_DIR": str(ROOT / "config")})
PROVENANCE = Provenance(
    model="fake-model", generated_at=AT, input_kind=InputKind.ABSTRACT, human_verified=False
)


def _answer(route: QaRoute, **changes: Any) -> QaAnswer:
    values: dict[str, Any] = {
        "route": route,
        "segments": (QaTextSegment(text="回答 "), QaCitationSegment(number=1, paper_id=PAPER_ID))
        if route is QaRoute.ANSWER
        else (),
        "dropped_citations": 0,
        "grounded": route is QaRoute.ANSWER,
        "provenance": PROVENANCE if route is QaRoute.ANSWER else None,
        "topic_key": None,
    } | changes
    return QaAnswer.model_validate(values)


# --- 台北時間的日期 ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("now", "expected"),
    [
        (datetime(2026, 12, 9, 15, 59, 59, tzinfo=UTC), "2026-12-09"),
        (datetime(2026, 12, 9, 16, 0, tzinfo=UTC), "2026-12-10"),
        (datetime(2026, 12, 9, 0, 0, tzinfo=UTC), "2026-12-09"),
        (datetime(2026, 12, 9, 23, 30, tzinfo=timezone(timedelta(hours=-5))), "2026-12-10"),
    ],
)
def test_the_usage_date_is_the_taipei_date(now: datetime, expected: str) -> None:
    assert usage_date(now).isoformat() == expected


def test_a_clock_without_a_timezone_is_rejected() -> None:
    with pytest.raises(ValueError, match="時區"):
        usage_date(datetime(2026, 12, 9, 16, 0))


# --- 上限的設定 -------------------------------------------------------------------------------


def test_the_shipped_limit_is_100() -> None:
    unset = SHIPPED.model_dump(exclude={"qa_daily_question_limit"})

    assert SHIPPED.qa_daily_question_limit == 100
    assert RetrievalConfig.model_validate(unset).qa_daily_question_limit == 100


@pytest.mark.parametrize("value", [1, 10_000])
def test_the_limit_accepts_1_to_10000(value: int) -> None:
    config = RetrievalConfig.model_validate(
        SHIPPED.model_dump() | {"qa_daily_question_limit": value}
    )

    assert config.qa_daily_question_limit == value


@pytest.mark.parametrize("value", [0, -1, 10_001, "100", True, 1.0, None])
def test_the_limit_rejects_anything_else(value: object) -> None:
    with pytest.raises(ValidationError):
        RetrievalConfig.model_validate(SHIPPED.model_dump() | {"qa_daily_question_limit": value})


@pytest.mark.parametrize("value", [0, -1, True, "100", 1.0])
def test_the_history_setup_needs_a_positive_integer(value: Any) -> None:
    with pytest.raises(ValueError, match="正整數"):
        QaHistorySetup(daily_limit=value, budget=budget_config(), clock=lambda: AT)


# --- 合約 -------------------------------------------------------------------------------------


def test_only_count_redirect_carries_a_topic_key() -> None:
    redirect = _answer(QaRoute.COUNT_REDIRECT, topic_key="fintech_blockchain")

    assert redirect.topic_key == "fintech_blockchain"
    assert _answer(QaRoute.COUNT_REDIRECT).topic_key is None
    for route in (QaRoute.ANSWER, QaRoute.NOT_FOUND, QaRoute.RESEARCH_QUESTION):
        with pytest.raises(ValidationError, match="主題 key"):
            _answer(route, topic_key="fintech_blockchain")
    # 只檢索也不帶（審查 A15）。
    with pytest.raises(ValidationError, match="主題 key"):
        _answer(QaRoute.RETRIEVAL_ONLY, topic_key="fintech_blockchain")


def test_the_topic_key_defaults_to_none_without_a_schema_default() -> None:
    # 既有的建構不用寫；schema 不帶 `default`，FastAPI 產生的才和 Pydantic 自己的一樣
    # （`test_api_qa` 比對 components）。
    schema = QaAnswer.model_json_schema(mode="serialization")
    stored = _answer(QaRoute.NOT_FOUND).model_dump(exclude={"topic_key"})

    assert QaAnswer.model_validate(stored).topic_key is None
    assert "default" not in schema["properties"]["topic_key"]
    assert "topic_key" not in schema["required"]


def test_a_record_never_has_retrieval_only() -> None:
    with pytest.raises(ValidationError):
        QaHistoryItem(id=uuid.uuid4(), question="問題", route=QaRoute.RETRIEVAL_ONLY, created_at=AT)
    with pytest.raises(ValidationError):
        QaHistoryEntry(
            id=uuid.uuid4(),
            question="問題",
            scope="lab",
            answer=_answer(QaRoute.RETRIEVAL_ONLY),
            no_abstract=(),
            created_at=AT,
        )
    item = QaHistoryItem(id=uuid.uuid4(), question="問題", route=QaRoute.NOT_FOUND, created_at=AT)
    assert item.route == QaRoute.NOT_FOUND.value


@pytest.mark.parametrize("scope", ["all", "", "Lab"])
def test_a_record_has_one_of_three_scopes(scope: str) -> None:
    with pytest.raises(ValidationError):
        QaHistoryEntry.model_validate(
            {
                "id": uuid.uuid4(),
                "question": "問題",
                "scope": scope,
                "answer": _answer(QaRoute.NOT_FOUND),
                "no_abstract": (),
                "created_at": AT,
            }
        )


# 上傳的三個數字（Story 6.4 加的必填欄位）；這裡的檢查都不是看它們。
_UPLOADS = {"processing_uploads": 0, "unseen_uploads": 0, "awaiting_confirmation": 0}


def test_counts_are_never_negative() -> None:
    with pytest.raises(ValidationError):
        QaDoneEvent(
            dropped_citations=0,
            grounded=False,
            provenance=None,
            no_abstract=(),
            remaining_questions=-1,
        )
    with pytest.raises(ValidationError):
        QaHistoryDeleted(deleted_count=-1)
    with pytest.raises(ValidationError):
        MemberStatus(
            remaining_questions=-1, daily_question_limit=100, qa_retrieval_only=False, **_UPLOADS
        )
    with pytest.raises(ValidationError):
        MemberStatus(
            remaining_questions=0, daily_question_limit=0, qa_retrieval_only=False, **_UPLOADS
        )
    with pytest.raises(ValidationError):
        MemberStatus.model_validate(
            {
                "remaining_questions": "3",
                "daily_question_limit": 100,
                "qa_retrieval_only": False,
                **_UPLOADS,
            }
        )
    done = QaDoneEvent(dropped_citations=0, grounded=False, provenance=None, no_abstract=())
    assert done.remaining_questions is None  # 沒有接題數的呼叫端（例如單元測試）不帶


def test_the_list_says_exactly_the_four_stored_routes() -> None:
    # 審查 C-L1：清單的 `route` 在規格裡只列四種（串流共用的 `QaRoute` 仍是五種）。
    schema = QaHistoryItem.model_json_schema(mode="serialization")

    assert set(get_args(QaStoredRouteName)) == {route.value for route in QaRoute} - {
        QaRoute.RETRIEVAL_ONLY.value
    }
    assert set(schema["properties"]["route"]["enum"]) == set(get_args(QaStoredRouteName))


@pytest.mark.parametrize("total", ["3", True, 3.0])
def test_the_total_must_be_a_real_integer(total: object) -> None:
    # 審查 A17。
    with pytest.raises(ValidationError):
        QaHistoryPage.model_validate({"items": (), "next_cursor": None, "total": total})


def test_the_remaining_questions_never_exceed_the_limit() -> None:
    # 審查 A18。
    with pytest.raises(ValidationError, match="上限"):
        MemberStatus(
            remaining_questions=101, daily_question_limit=100, qa_retrieval_only=False, **_UPLOADS
        )
    full = MemberStatus(
        remaining_questions=100, daily_question_limit=100, qa_retrieval_only=False, **_UPLOADS
    )
    assert full.remaining_questions == 100


class _NoDatabase:
    """不該被用到的資料庫：一碰就失敗（權限先擋下時什麼都不做）。"""

    def __getattr__(self, name: str) -> Any:
        raise AssertionError(f"不該碰資料庫：{name}")


_SETUP = QaHistorySetup(daily_limit=100, budget=budget_config(), clock=lambda: AT)


@pytest.mark.parametrize("actor", [SystemViewer(), PublicViewer()], ids=["system", "public"])
def test_only_members_can_save_or_delete_records(actor: Any) -> None:
    # 審查 A6：型別說是成員，但執行期拿到別的身分時是權限錯誤（不是先取 `member_id` 的
    # `AttributeError`），而且什麼都沒碰。
    database: Any = _NoDatabase()
    completed = QaCompleted(_answer(QaRoute.ANSWER), None, None)

    with pytest.raises(PermissionDeniedError):
        record_qa_answer(
            actor,
            database,
            _SETUP,
            question="問題",
            scope=RetrievalScope.LAB,
            completed=completed,
        )
    with pytest.raises(PermissionDeniedError):
        delete_qa_history_entry(actor, database, uuid.uuid4())
    with pytest.raises(PermissionDeniedError):
        delete_all_qa_history(actor, database)


def test_the_repo_refuses_times_without_a_timezone() -> None:
    # 審查 A16：在碰資料庫之前就擋下。
    connection: Any = _NoDatabase()
    naive = datetime(2026, 11, 15, 12, 0)

    with pytest.raises(ValueError, match="時區"):
        create_qa_log(
            connection,
            owner_id=uuid.uuid4(),
            question="問題",
            scope="lab",
            answer=_answer(QaRoute.NOT_FOUND),
            no_abstract=(),
            created_at=naive,
        )
    with pytest.raises(ValueError, match="時區"):
        list_qa_logs(
            MemberViewer(uuid.uuid4(), is_admin=False),
            connection,
            after=(naive, uuid.uuid4()),
            limit=21,
        )


# --- 只給擁有者 -------------------------------------------------------------------------------


@pytest.mark.parametrize("viewer", [SystemViewer(), PublicViewer()], ids=["system", "public"])
def test_only_the_owner_can_read_the_rows(viewer: Any) -> None:
    with pytest.raises(TypeError, match="MemberViewer"):
        visible_owner_only_rows(viewer, alias="qa_log")


def test_a_member_reads_only_their_own_rows() -> None:
    member_id = uuid.UUID("018f0000-0000-7000-8000-0000000000e1")

    for is_admin in (False, True):
        condition = visible_owner_only_rows(
            MemberViewer(member_id=member_id, is_admin=is_admin), alias="qa_usage"
        )
        assert condition == f"\"qa_usage\".owner_id = '{member_id}'::uuid"


def test_the_alias_must_be_a_plain_name() -> None:
    viewer = MemberViewer(member_id=uuid.uuid4(), is_admin=False)

    with pytest.raises(ValueError, match="別名"):
        visible_owner_only_rows(viewer, alias="qa_log; DROP TABLE qa_log")


# --- 問答端點的閘門 ---------------------------------------------------------------------------


class Quota:
    """假的「今天還剩幾題」：記下被問了幾次。"""

    def __init__(self, remaining: int) -> None:
        self.remaining = remaining
        self.asked: list[MemberViewer] = []

    def __call__(self, viewer: MemberViewer) -> int:
        self.asked.append(viewer)
        return self.remaining


def _client(qa: FakeQa, quota: Quota) -> TestClient:
    return TestClient(_app(replace(qa.routes(), remaining_questions=quota)), base_url=ORIGIN)


def test_no_questions_left_is_a_429_before_the_stream() -> None:
    qa, quota = FakeQa(), Quota(0)

    response = _post(_client(qa, quota), BODY)

    assert response.status_code == 429
    assert response.headers["content-type"].startswith("application/problem+json")
    assert response.headers["cache-control"] == "no-store"
    assert response.json()["code"] == "qa_daily_limit_reached"
    assert qa.calls == []  # 沒有開串流、沒有檢索、沒有呼叫模型
    assert len(quota.asked) == 1


def test_one_question_left_still_streams() -> None:
    qa, quota = FakeQa(), Quota(1)

    response = _post(_client(qa, quota), BODY)

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/event-stream")
    assert len(qa.calls) == 1


def test_login_is_checked_before_the_quota() -> None:
    qa, quota = FakeQa(), Quota(0)

    response = _post(_client(qa, quota), BODY, token=None)

    assert response.status_code == 401
    assert quota.asked == []


def test_the_gate_uses_the_session_member() -> None:
    qa, quota = FakeQa(), Quota(5)

    _post(_client(qa, quota), BODY)

    ((viewer, _question, _scope),) = qa.calls
    # 建回應之前一次、拿到串流名額之後再一次（審查 C-H1），兩次都是登入的成員。
    assert quota.asked == [viewer, viewer]
    assert isinstance(viewer, MemberViewer)


class Quotas:
    """假的「今天還剩幾題」：照順序回 `answers` 的數字（記下被問了幾次）。"""

    def __init__(self, *answers: int) -> None:
        self.answers = list(answers)
        self.asked: list[MemberViewer] = []

    def __call__(self, viewer: MemberViewer) -> int:
        self.asked.append(viewer)
        return self.answers.pop(0)


def test_the_quota_is_checked_again_after_taking_a_slot_and_the_slot_comes_back() -> None:
    # 審查 C-H1：建回應之前還剩 1 題，拿到名額之後已經 0 題 → 429、沒有開串流；名額還回去，
    # 下一題（只有一個名額）照常。
    qa, quota = FakeQa(max_streams=1), Quotas(1, 0, 1, 1)
    client = TestClient(_app(replace(qa.routes(), remaining_questions=quota)), base_url=ORIGIN)

    blocked = _post(client, BODY)

    assert blocked.status_code == 429
    assert blocked.headers["content-type"].startswith("application/problem+json")
    assert blocked.headers["cache-control"] == "no-store"
    assert blocked.json()["code"] == "qa_daily_limit_reached"
    assert qa.calls == []
    assert len(quota.asked) == 2
    assert _post(client, BODY).status_code == 200
    assert len(qa.calls) == 1


@pytest.mark.parametrize(
    ("headers", "status", "code"),
    [
        ({"Origin": "https://evil.example.com"}, 403, "origin_rejected"),
        ({"X-Radar-Expected-Member": str(uuid.UUID(int=99))}, 409, "member_changed"),
        ({"X-Radar-Expected-Member": "not-a-uuid"}, 400, "expected_member_invalid"),
    ],
    ids=["origin", "member_changed", "expected_member_invalid"],
)
def test_origin_and_the_expected_member_are_checked_before_the_quota(
    headers: dict[str, str], status: int, code: str
) -> None:
    # 審查 A11：這幾關擋下的請求連題數都不查。
    qa, quota = FakeQa(), Quota(0)
    client = _client(qa, quota)
    client.cookies.clear()

    response = client.post(
        "/api/v1/qa",
        json=BODY,
        headers={"Cookie": f"{SESSION_COOKIE}={GOOD_TOKEN}", "Origin": ORIGIN} | headers,
    )

    assert (response.status_code, response.json()["code"]) == (status, code)
    assert quota.asked == []
    assert qa.calls == []
