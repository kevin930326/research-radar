"""上傳的三個數字（`GET /api/v1/me/status`）與「這一批看過了」
（`POST /api/v1/uploads/{batch_id}/seen`；Story 6.4、架構文件「背景進度」）對真的 PostgreSQL：

- 處理中＝`received`、`identifying`；做完還沒看過＝沒有處理中項目、還沒記看過的批次裡的項目
  （`lookup_deferred` 算處理完）；等確認＝`needs_confirm`、`needs_manual`、`replace_confirm`、
  `mismatch_confirm`（不含 `declined`）。只算自己的。
- 看過了：只記第一次的時間；別人的、不存在的同一個 404；還有處理中的 409、不記；沒登入 401；
  `Origin` 不對 403。

登入用 `tests/unit/test_api_auth.FakeAuth`（固定的成員 ID）。資料全是測試自己編的。
"""

import uuid
from datetime import datetime

import pytest
from fastapi.testclient import TestClient

from radar.adapters.fake import FakeObjectStore
from radar.domain.uploads import UploadStatus
from radar.domain.viewer import MemberViewer, SystemViewer
from radar.entrypoints.api.app import REQUEST_ID_HEADER, create_app
from radar.entrypoints.api.auth import SESSION_COOKIE
from radar.entrypoints.api.uploads import build_upload_routes, install_upload_routes
from radar.repo.db import Database
from radar.repo.uploads import (
    count_member_upload_status,
    create_upload_batch,
    create_upload_item,
    update_upload_item_outcome,
    update_upload_item_stored,
)
from radar.services.qa_history import QaHistorySetup, get_member_status
from radar.services.uploads import change_upload_item_status
from tests.database import TestDatabase, migrate
from tests.integration.upload_support import (
    Enqueued,
    app_sql,
    new_member,
    setup_for,
)
from tests.llm_support import budget_config, create_paper
from tests.unit.test_api_auth import GOOD_TOKEN, MEMBER_ID, ORIGIN, FakeAuth

_S = UploadStatus
# 從 `received` 走到每個狀態的路（`TRANSITIONS` 允許的）。
PATHS: dict[UploadStatus, tuple[UploadStatus, ...]] = {
    _S.RECEIVED: (),
    _S.IDENTIFYING: (_S.IDENTIFYING,),
    _S.LOOKUP_DEFERRED: (_S.IDENTIFYING, _S.LOOKUP_DEFERRED),
    _S.NEEDS_CONFIRM: (_S.IDENTIFYING, _S.NEEDS_CONFIRM),
    _S.NEEDS_MANUAL: (_S.IDENTIFYING, _S.NEEDS_MANUAL),
    _S.MISMATCH_CONFIRM: (_S.IDENTIFYING, _S.MISMATCH_CONFIRM),
    _S.REPLACE_CONFIRM: (_S.IDENTIFYING, _S.REPLACE_CONFIRM),
    _S.MATCHED: (_S.IDENTIFYING, _S.MATCHED),
    _S.DECLINED: (_S.IDENTIFYING, _S.NEEDS_MANUAL, _S.DECLINED),
    _S.FAILED: (_S.IDENTIFYING, _S.FAILED),
    _S.DUPLICATE: (_S.IDENTIFYING, _S.DUPLICATE),
    _S.EXPIRED: (_S.IDENTIFYING, _S.EXPIRED),
    _S.OVER_QUOTA: (_S.IDENTIFYING, _S.OVER_QUOTA),
}
NEEDS_PAPER = {_S.MATCHED, _S.DUPLICATE, _S.REPLACE_CONFIRM}


@pytest.fixture
def db(fresh_database: TestDatabase) -> TestDatabase:
    migrate(fresh_database)
    return fresh_database


@pytest.fixture
def database(db: TestDatabase) -> Database:
    return Database(db.app_url, connect_timeout=5, pool_size=4)


@pytest.fixture
def me(db: TestDatabase) -> MemberViewer:
    app_sql(
        db,
        "INSERT INTO member (id, display_name, is_admin) VALUES (%s, %s, false)",
        MEMBER_ID,
        "測試路由",
    )
    return MemberViewer(member_id=MEMBER_ID, is_admin=False)


@pytest.fixture
def paper(database: Database) -> uuid.UUID:
    return create_paper(database, doi="10.1/status")


def _batch(
    database: Database,
    owner: MemberViewer,
    paper: uuid.UUID,
    *statuses: UploadStatus,
    declared: bool = False,
) -> uuid.UUID:
    """這位成員一批上傳（勾了聲明的都保存好了），項目分別停在 `statuses`。"""
    with database.transaction() as connection:
        made = create_upload_batch(
            connection, owner_id=owner.member_id, declared=declared, share_out_of_scope=False
        )
        items = [
            create_upload_item(
                connection,
                item_id=uuid.uuid7(),
                batch_id=made.id,
                owner_id=owner.member_id,
                sha256="a" * 64,
                size_bytes=10,
                original_filename="x.pdf",
            ).id
            for _ in statuses
        ]
        if declared:
            for item in items:
                assert update_upload_item_stored(connection, item)
    for item, status in zip(items, statuses, strict=True):
        for step in PATHS[status]:
            if step in NEEDS_PAPER:
                with database.transaction() as connection:
                    update_upload_item_outcome(connection, item, paper_id=paper, manual_reason=None)
            assert change_upload_item_status(SystemViewer(), database, item, step) is not None
    return made.id


def _counts(database: Database, viewer: MemberViewer) -> tuple[int, int, int]:
    with database.transaction() as connection:
        counts = count_member_upload_status(viewer, connection)
    return counts.processing, counts.unseen, counts.awaiting


def _client(database: Database) -> TestClient:
    routes = build_upload_routes(database, setup_for(FakeObjectStore(), Enqueued()))
    app = create_app(readiness_check=lambda: True)
    install_upload_routes(app, routes, FakeAuth().routes())
    return TestClient(app, base_url=ORIGIN)


def _seen(client: TestClient, batch_id: object, **headers: str) -> tuple[int, dict[str, object]]:
    client.cookies.clear()
    response = client.post(
        f"/api/v1/uploads/{batch_id}/seen",
        headers={"Cookie": f"{SESSION_COOKIE}={GOOD_TOKEN}", "Origin": ORIGIN, **headers},
    )
    return response.status_code, response.json()


def test_the_three_numbers_follow_the_definitions(
    db: TestDatabase, database: Database, me: MemberViewer, paper: uuid.UUID
) -> None:
    other = new_member(db, "測試乙")
    # 還在處理：兩個處理中；這一批不算「做完還沒看過」，但等確認的照算。
    _batch(database, me, paper, _S.RECEIVED, _S.IDENTIFYING, _S.NEEDS_CONFIRM)
    # 做完（`lookup_deferred` 算處理完）、還沒看過：兩批共四項；等確認的一項。
    _batch(database, me, paper, _S.MATCHED, _S.LOOKUP_DEFERRED, _S.FAILED)
    _batch(database, me, paper, _S.REPLACE_CONFIRM, declared=True)
    # 看過了：不算還沒看過；等確認的照算（`declined` 不算）。
    seen = _batch(database, me, paper, _S.NEEDS_MANUAL, _S.MISMATCH_CONFIRM, _S.DECLINED)
    app_sql(db, "UPDATE upload_batch SET results_seen_at = now() WHERE id = %s", seen)
    # 別人的不算。
    _batch(database, other, paper, _S.RECEIVED, _S.NEEDS_CONFIRM, _S.MATCHED)

    assert _counts(database, me) == (2, 4, 4)
    assert _counts(database, other) == (1, 0, 1)


def test_the_other_end_states_count_as_done_and_unseen(
    db: TestDatabase, database: Database, me: MemberViewer, paper: uuid.UUID
) -> None:
    # `duplicate`、`over_quota`（勾了聲明）、`expired`（沒勾、還沒保存的）也是做完的終點：算進「做完
    # 還沒看過」，不算處理中、不算等確認。
    _batch(database, me, paper, _S.DUPLICATE, _S.OVER_QUOTA, declared=True)
    _batch(database, me, paper, _S.EXPIRED)

    assert _counts(database, me) == (0, 3, 0)


def test_me_status_carries_the_upload_numbers(
    database: Database, me: MemberViewer, paper: uuid.UUID
) -> None:
    # 三個數字各不相同，欄位接錯就看得出來。
    _batch(database, me, paper, _S.IDENTIFYING)
    _batch(database, me, paper, _S.NEEDS_MANUAL, _S.NEEDS_CONFIRM, _S.MATCHED)
    setup = QaHistorySetup(
        daily_limit=10,
        budget=budget_config(),
        clock=lambda: datetime.fromisoformat("2026-12-17T04:00Z"),
    )

    status = get_member_status(me, database, setup)

    assert (status.processing_uploads, status.unseen_uploads, status.awaiting_confirmation) == (
        1,
        3,
        2,
    )


def test_seen_records_the_first_time_only(
    db: TestDatabase, database: Database, me: MemberViewer, paper: uuid.UUID
) -> None:
    batch_id = _batch(database, me, paper, _S.MATCHED, _S.NEEDS_CONFIRM)
    client = _client(database)
    assert _counts(database, me)[1] == 2

    first = _seen(client, batch_id)
    again = _seen(client, batch_id)

    assert first[0] == again[0] == 200
    assert first[1]["id"] == str(batch_id)
    assert again[1]["results_seen_at"] == first[1]["results_seen_at"]
    assert _counts(database, me) == (0, 0, 1)


def test_seen_while_processing_is_refused_and_not_recorded(
    db: TestDatabase, database: Database, me: MemberViewer, paper: uuid.UUID
) -> None:
    batch_id = _batch(database, me, paper, _S.MATCHED, _S.IDENTIFYING)

    status, body = _seen(_client(database), batch_id)

    assert (status, body["code"]) == (409, "upload_batch_processing")
    assert app_sql(db, "SELECT results_seen_at FROM upload_batch WHERE id = %s", batch_id) == [
        (None,)
    ]


def test_another_members_or_a_missing_batch_is_the_same_404(
    db: TestDatabase, database: Database, me: MemberViewer, paper: uuid.UUID
) -> None:
    other = new_member(db, "測試乙")
    theirs = _batch(database, other, paper, _S.MATCHED)
    client = _client(database)

    responses = [_seen(client, target) for target in (theirs, uuid.uuid7(), "not-a-uuid")]

    assert responses[0] == responses[1] == responses[2]
    assert responses[0][0] == 404
    # 標頭也一樣（扣掉每個請求不同的 request id）。
    headers = []
    for target in (theirs, uuid.uuid7(), "not-a-uuid"):
        client.cookies.clear()
        response = client.post(
            f"/api/v1/uploads/{target}/seen",
            headers={"Cookie": f"{SESSION_COOKIE}={GOOD_TOKEN}", "Origin": ORIGIN},
        )
        headers.append(
            {k: v for k, v in response.headers.items() if k.lower() != REQUEST_ID_HEADER.lower()}
        )
    assert headers[0] == headers[1] == headers[2]
    assert headers[0]["cache-control"] == "no-store"
    assert app_sql(db, "SELECT results_seen_at FROM upload_batch WHERE id = %s", theirs) == [
        (None,)
    ]


def test_seen_needs_a_login_and_our_origin(
    db: TestDatabase, database: Database, me: MemberViewer, paper: uuid.UUID
) -> None:
    batch_id = _batch(database, me, paper, _S.MATCHED)
    client = _client(database)
    path = f"/api/v1/uploads/{batch_id}/seen"

    anonymous = client.post(path, headers={"Origin": ORIGIN})
    client.cookies.clear()
    foreign = client.post(
        path,
        headers={"Cookie": f"{SESSION_COOKIE}={GOOD_TOKEN}", "Origin": "https://evil.example.test"},
    )

    assert anonymous.status_code == 401
    assert (foreign.status_code, foreign.json()["code"]) == (403, "origin_rejected")
    assert app_sql(db, "SELECT results_seen_at FROM upload_batch WHERE id = %s", batch_id) == [
        (None,)
    ]


def test_seen_says_not_configured_without_uploads(database: Database, me: MemberViewer) -> None:
    app = create_app(readiness_check=lambda: True)
    install_upload_routes(app, build_upload_routes(database, None), FakeAuth().routes())
    client = TestClient(app, base_url=ORIGIN)

    status, body = _seen(client, uuid.uuid7())

    assert (status, body["code"]) == (503, "upload_not_configured")
