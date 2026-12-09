"""換人測試與金絲雀測試，對真的 PostgreSQL（Story 3.4、FR-7、AD-3、ADR-0047）。

兩位成員都經開發環境的假登入取得真的 session：成員 A 的 email 是金絲雀字串（`CANARY`），成員 B 打
`tests/permissions/cases.py` 登記的每一個端點。

- 金絲雀（`run_canary_case`）：B 的請求要打到登記的端點、狀態是登記的預期（豁免）或「看不到」
  （沒豁免）；B 的回應（本文與標頭）與這個請求期間的日誌（送出前清空，以 request ID 確認接到了），
  都不能出現金絲雀字串，也不能出現 A 的 session token。
- 換人測試（`run_cross_member_case`）：沒有豁免的端點，同一份請求 B 送要得到 404 或空清單，A 送
  （對照）要拿得到，兩次都要打到登記的端點。Story 3.16 起有用例：論文頁（A 文獻庫裡的私人論文）與
  文獻庫的四個端點；其他端點豁免（理由寫在登記表）。
- 問答（`POST /api/v1/qa`，SSE 串流）：測試用的 app 組好問答（假模型、假的向量，`_qa_routes`），
  框架看路由宣告的回應類別改用串流的判定（`tests/permissions/framework.py` 檔尾那一節，Kevin
  2026-12-09 決定 1「甲」）。
資料全是測試自己編的（`*@example.com`、假名字）。
"""

import uuid
from collections.abc import Mapping
from datetime import UTC, datetime

import pytest
from fastapi.testclient import TestClient

from radar.adapters.fake import FakeLlmProvider, FakeObjectStore
from radar.adapters.fake.llm import fake_completion
from radar.adapters.fake.login import pick_member_identity
from radar.config import load_uploads_config
from radar.domain.auth_settings import AuthSettings, Environment
from radar.domain.jobs import JobSpec
from radar.domain.viewer import SystemViewer
from radar.entrypoints.api.app import create_app
from radar.entrypoints.api.auth import SESSION_COOKIE, build_auth_routes
from radar.entrypoints.api.main import install_api_routes
from radar.entrypoints.api.qa import QaRoutes, build_qa_routes
from radar.entrypoints.api.uploads import UploadRoutes, build_upload_routes
from radar.entrypoints.logging_config import configure_logging
from radar.repo.db import Database
from radar.services.members import allow_member
from radar.services.qa import QaSetup
from radar.services.retrieval import RetrievalSetup
from radar.services.uploads import UploadReceiveSetup
from tests import llm_support
from tests.database import TestDatabase, migrate
from tests.integration.test_qa import PROMPTS, TOPIC_KEYS
from tests.llm_support import execute, library_routes, paper_list_routes, paper_routes
from tests.permissions.cases import PARAMETER_CASES, REGISTRY
from tests.permissions.framework import (
    CANARY_EMAIL,
    EndpointCase,
    Member,
    PermissionContext,
    run_canary_case,
    run_cross_member_case,
)

DEV_ORIGIN = "http://localhost:8000"
NOW = datetime(2026, 11, 15, 12, 0, tzinfo=UTC)
OTHER_EMAIL = "other.member@example.com"

CASES = sorted(REGISTRY.cases.values(), key=lambda case: case.endpoint)
CROSS_MEMBER_CASES = [case for case in CASES if case.exempt_reason is None]
# 同一個端點換參數走另一條讀資料的路（Story 4.1 PR B：`q`、`similar_to`）：跑同一套換人與
# 金絲雀測試。
PARAMETER_CASE_NAMES = sorted(PARAMETER_CASES)


def _case_id(case: EndpointCase) -> str:
    return str(case.endpoint)


@pytest.fixture
def db(fresh_database: TestDatabase) -> TestDatabase:
    migrate(fresh_database)
    return fresh_database


def _qa_routes(database: Database) -> QaRoutes:
    """問答路由：檢索用真的 `config/` 與假的向量 provider（和登記表替 A 的私人論文放的向量一致），
    模型是假的，只回一個引用 `[1]` 的回答（只有 A 的對照會呼叫到，B 的文獻庫是空的）。"""
    search = llm_support.paper_search_setup(now=NOW)
    assert search.provider is not None
    setup = QaSetup(
        retrieval=RetrievalSetup(
            embedding=search.embedding,
            retrieval=search.retrieval,
            cloud_policy=search.cloud_policy,
            provider=search.provider,
            clock=search.clock,
        ),
        provider=FakeLlmProvider([fake_completion("answer\n只有一篇 [1]。")]),
        gateway=llm_support.gateway_config(PROMPTS),
        budget=llm_support.budget_config(),
        clock=lambda: NOW,
        topic_keys=TOPIC_KEYS,
    )
    return build_qa_routes(database, setup, max_streams=4)


def _upload_routes(database: Database) -> UploadRoutes:
    """上傳路由（Story 6.2）：真的 `config/uploads.yaml`、假的物件儲存，排入工作只記下來。"""
    store = FakeObjectStore()

    def enqueue(_job: JobSpec, _ids: Mapping[str, uuid.UUID]) -> bool:
        return True

    setup = UploadReceiveSetup(
        config=load_uploads_config(), object_store=lambda: store, enqueue=enqueue, prefix=""
    )
    return build_upload_routes(database, setup)


def _log_in(client: TestClient, database: Database, email: str, name: str) -> Member:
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


@pytest.fixture
def context(db: TestDatabase, capsys: pytest.CaptureFixture[str]) -> PermissionContext:
    # 先設好日誌，登入與遷移的紀錄才有地方寫；金絲雀測試在測試本體裡會再設一次（見那裡的註解）。
    configure_logging()
    database = Database(db.app_url, connect_timeout=5, pool_size=2)
    settings = AuthSettings(environment=Environment.DEVELOPMENT, fake_login=True)
    app = create_app(readiness_check=lambda: True)
    # 和正式的 main() 用同一個函式裝路由（論文頁路由也是同一個組法，Story 3.6）。
    install_api_routes(
        app,
        auth_routes=build_auth_routes(database, settings, pick_member_identity, lambda: NOW),
        paper_routes=paper_routes(database, now=NOW),
        library_routes=library_routes(database),
        paper_list_routes=paper_list_routes(database),
        qa_routes=_qa_routes(database),
        upload_routes=_upload_routes(database),
    )
    login_client = TestClient(app, base_url="https://testserver")
    owner = _log_in(login_client, database, CANARY_EMAIL, "測試甲")
    other = _log_in(login_client, database, OTHER_EMAIL, "測試乙")
    return PermissionContext(
        app=app,
        owner=owner,
        other=other,
        origin=DEV_ORIGIN,
        extras={"database": database, "test_database": db},
    )


@pytest.mark.parametrize("case", CASES, ids=_case_id)
def test_other_member_never_sees_the_canary(
    case: EndpointCase,
    context: PermissionContext,
    db: TestDatabase,
    capsys: pytest.CaptureFixture[str],
) -> None:
    # 前提：金絲雀確實在成員 A 的私人資料裡（不然這個測試永遠會過）。
    emails = {row[0] for row in execute(db, "SELECT email FROM allowed_email")}
    assert CANARY_EMAIL in emails
    # 在測試本體（call 階段）重新設定日誌：fixture 在 setup 階段設定時，handler 綁的是 setup 階段的
    # 輸出，capsys 在 call 階段讀不到目標請求的日誌（CI 上 run_canary_case 因此報「沒有接到這個
    # 請求」）。
    configure_logging()

    def read_logs() -> str:
        captured = capsys.readouterr()
        return captured.out + captured.err

    run_canary_case(case, context, read_logs)


@pytest.mark.parametrize("case", CROSS_MEMBER_CASES, ids=_case_id)
def test_other_member_gets_404_or_an_empty_list(
    case: EndpointCase, context: PermissionContext
) -> None:
    run_cross_member_case(case, context)


def test_other_member_session_is_really_the_other_member(context: PermissionContext) -> None:
    # 對照：as_other 帶的是 B 的 session，認出來的是 B，不是 A。
    me = context.as_other("GET", "/api/v1/me")

    assert me.status_code == 200
    assert uuid.UUID(me.json()["member_id"]) == uuid.UUID(context.other.member_id)
    assert context.other.member_id != context.owner.member_id


@pytest.mark.parametrize("name", PARAMETER_CASE_NAMES)
def test_other_member_never_sees_the_canary_with_other_parameters(
    name: str,
    context: PermissionContext,
    db: TestDatabase,
    capsys: pytest.CaptureFixture[str],
) -> None:
    # 和上面的金絲雀測試一樣（含在測試本體裡重新設定日誌的理由），只是換一組參數。
    case = PARAMETER_CASES[name]
    assert case.endpoint in REGISTRY.cases  # 只是已登記端點的另一組參數
    emails = {row[0] for row in execute(db, "SELECT email FROM allowed_email")}
    assert CANARY_EMAIL in emails
    configure_logging()

    def read_logs() -> str:
        captured = capsys.readouterr()
        return captured.out + captured.err

    run_canary_case(case, context, read_logs)


@pytest.mark.parametrize("name", PARAMETER_CASE_NAMES)
def test_other_member_gets_404_or_an_empty_list_with_other_parameters(
    name: str, context: PermissionContext
) -> None:
    case = PARAMETER_CASES[name]
    assert case.exempt_reason is None
    run_cross_member_case(case, context)
