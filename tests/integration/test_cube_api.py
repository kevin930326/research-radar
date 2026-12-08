"""計數方塊的 API 對真的 PostgreSQL（Story 3.15、AD-19、ADR-0062）。

- 成員版 `GET /api/v1/cube` 和同一份資料匯出的示範站 `cube.json` 的計數與 `params` 一樣（兩邊同一個
  查詢、同一個形狀），快照編號也一樣；60 篇的範例資料合計 60 篇、其中 51 篇有摘要。
- 主題類四種列（`pending_classification`、`topic`、`topic_pair`、`method`，Story 9.2、ADR-0074）：
  示範站只算分類標籤公開的論文；成員版扣掉標籤不公開的那幾篇（測試自己用 SQL 找、自己算它們佔的
  列）之後，和示範站逐列相等，而且範例資料裡至少有一列兩邊真的不同。
- 還沒有已發佈的快照：`snapshot` 是 null、`rows` 是空的。
- 沒登入、停用（移出允許名單）的成員、不是成員（沒有這個 session）都是 401 `not_authenticated`、
  `no-store`，而且沒有讀計數。

成員經開發環境的假登入取得真的 session（路由用正式的 `install_api_routes`）。論文是
`tests/demo_export_support.preview_specs` 的假論文（`Fake Paper …`）。
"""

import json
import uuid
from collections import Counter
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from radar.adapters.fake.login import pick_member_identity
from radar.domain.auth_settings import AuthSettings, Environment
from radar.domain.contracts import CubeResponse
from radar.domain.demo_export import (
    CUBE_FILE,
    DEMO_LABEL_ABSTRACT_SOURCES,
    PREVIEW_DIR,
    data_file_path,
)
from radar.domain.taxonomy import UNCLASSIFIED
from radar.domain.viewer import MemberViewer, SystemViewer
from radar.entrypoints.api.app import create_app
from radar.entrypoints.api.auth import SESSION_COOKIE, build_auth_routes
from radar.entrypoints.api.main import install_api_routes
from radar.repo.db import Database
from radar.services.demo_export import queue_demo_export, run_demo_export
from radar.services.members import allow_member
from tests.database import TestDatabase, migrate
from tests.demo_export_support import (
    EXPORTED_AT,
    demo_setup,
    preview_specs,
    publish_snapshots,
    seed_papers,
)
from tests.llm_support import execute, library_routes, paper_list_routes, paper_routes

DEV_ORIGIN = "http://localhost:8000"
NOW = datetime(2026, 11, 18, 12, 0, tzinfo=UTC)
SYSTEM = SystemViewer()


@pytest.fixture
def db(fresh_database: TestDatabase) -> TestDatabase:
    migrate(fresh_database)
    return fresh_database


@pytest.fixture
def database(db: TestDatabase) -> Database:
    return Database(db.app_url, connect_timeout=5, pool_size=2)


def _client(database: Database, reads: list[MemberViewer] | None = None) -> tuple[TestClient, str]:
    """真的路由與真的計數服務；給 `reads` 時，每次讀計數記下身分（證明被擋下的請求沒有讀）。"""
    settings = AuthSettings(environment=Environment.DEVELOPMENT, fake_login=True)
    app = create_app(readiness_check=lambda: True)
    routes = paper_list_routes(database)
    if reads is not None:
        load = routes.load_cube

        def recorded(viewer: MemberViewer) -> CubeResponse:
            reads.append(viewer)
            return load(viewer)

        routes = replace(routes, load_cube=recorded)
    install_api_routes(
        app,
        auth_routes=build_auth_routes(database, settings, pick_member_identity, lambda: NOW),
        paper_routes=paper_routes(database, now=NOW),
        library_routes=library_routes(database),
        paper_list_routes=routes,
    )
    client = TestClient(app, base_url="https://testserver")
    member_id = allow_member(
        SYSTEM, database, email="cube.member@example.org", display_name="測試甲"
    ).member_id
    response = client.post(
        "/api/v1/auth/fake-login",
        json={"member_id": str(member_id)},
        headers={"Origin": DEV_ORIGIN},
    )
    assert response.status_code == 200, response.text
    client.cookies.clear()
    _, _, rest = response.headers["set-cookie"].partition("=")
    return client, rest.split(";", 1)[0]


def _cube(client: TestClient, token: str | None) -> Any:
    client.cookies.clear()
    headers = {} if token is None else {"Cookie": f"{SESSION_COOKIE}={token}"}
    return client.get("/api/v1/cube", headers=headers)


# 每一格都有、兩邊整份相等的兩種列；其餘四種是主題類（示範站只算分類標籤公開的論文）。
BASE_DIMS = frozenset({"total", "with_abstract"})


def _base_rows(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [row for row in rows if row["dim"] in BASE_DIMS]


def _topic_rows(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [row for row in rows if row["dim"] not in BASE_DIMS]


def _row_key(row: dict[str, Any]) -> tuple[str, int, str, str | None, str | None]:
    return (row["journal"], row["year"], row["dim"], row["key_a"], row["key_b"])


def _hidden_label_rows(db: TestDatabase) -> Counter[tuple[str, int, str, str | None, str | None]]:
    """分類標籤不公開的算數論文（目前的摘要來源不在 `DEMO_LABEL_ABSTRACT_SOURCES`）在成員版主題類
    列裡佔的篇數。測試自己從 view 讀、自己展開，不經過 `repo/stats.py`。"""
    keys = {journal.issn_l: journal.key for journal in demo_setup().journals.journals}
    sources = sorted(source.value for source in DEMO_LABEL_ABSTRACT_SOURCES)
    papers = execute(
        db,
        "SELECT c.id, c.journal_issn_l, c.publication_year FROM counted_paper AS c"
        " JOIN paper_abstract AS a ON a.paper_id = c.id AND a.is_current"
        " WHERE NOT a.source = ANY(%s)",
        sources,
    )
    hidden: Counter[tuple[str, int, str, str | None, str | None]] = Counter()
    for paper_id, issn_l, year in papers:
        fields = dict(
            execute(
                db,
                "SELECT field, keys FROM effective_classification WHERE paper_id = %s",
                paper_id,
            )
        )
        journal = keys[issn_l]
        topics = sorted(set(fields.get("topic") or []))
        for key in topics:
            hidden[(journal, year, "topic", key, None)] += 1
        for key in sorted(set(fields.get("method") or [])):
            hidden[(journal, year, "method", key, None)] += 1
        paired = [key for key in topics if key != UNCLASSIFIED]
        for position, key_a in enumerate(paired):
            for key_b in paired[position + 1 :]:
                hidden[(journal, year, "topic_pair", key_a, key_b)] += 1
        if not topics:
            hidden[(journal, year, "pending_classification", None, None)] += 1
    return hidden


def test_member_cube_matches_the_demo_cube(
    db: TestDatabase, database: Database, tmp_path: Path
) -> None:
    snapshots = publish_snapshots(db)
    seed_papers(db, database, preview_specs(), snapshots=snapshots)
    run = queue_demo_export(SYSTEM, database)
    result = run_demo_export(
        SYSTEM, database, demo_setup(), run.id, tmp_path, clock=lambda: EXPORTED_AT
    )
    assert result is not None
    demo = json.loads(
        (tmp_path / PREVIEW_DIR / data_file_path(result.export_id, CUBE_FILE)).read_bytes()
    )
    client, token = _client(database)

    response = _cube(client, token)

    assert response.status_code == 200, response.text
    assert response.headers["cache-control"] == "no-store"
    member = response.json()
    assert _base_rows(member["rows"]) == _base_rows(demo["rows"])
    assert member["params"] == demo["params"]
    assert member["snapshot"] == demo["snapshot"] == {"number": 2, "as_of": "2026-11-16T03:00:00Z"}
    assert sum(row["n"] for row in member["rows"] if row["dim"] == "total") == 60
    assert sum(row["n"] for row in member["rows"] if row["dim"] == "with_abstract") == 51


def test_member_topic_rows_without_hidden_labels_match_the_demo_row_by_row(
    db: TestDatabase, database: Database, tmp_path: Path
) -> None:
    snapshots = publish_snapshots(db)
    seed_papers(db, database, preview_specs(), snapshots=snapshots)
    run = queue_demo_export(SYSTEM, database)
    result = run_demo_export(
        SYSTEM, database, demo_setup(), run.id, tmp_path, clock=lambda: EXPORTED_AT
    )
    assert result is not None
    demo = json.loads(
        (tmp_path / PREVIEW_DIR / data_file_path(result.export_id, CUBE_FILE)).read_bytes()
    )
    client, token = _client(database)
    member = _cube(client, token).json()
    hidden = _hidden_label_rows(db)

    # 成員版的每一列扣掉標籤不公開的那幾篇；扣到 0 的列示範站不列（0 篇不產生列）。
    expected = [
        {**row, "n": row["n"] - hidden[_row_key(row)]}
        for row in _topic_rows(member["rows"])
        if row["n"] - hidden[_row_key(row)] > 0
    ]
    member_keys = {_row_key(row) for row in _topic_rows(member["rows"])}

    assert {"pending_classification", "topic", "topic_pair", "method"} <= {
        row["dim"] for row in member["rows"]
    }
    assert set(hidden) <= member_keys  # 扣的每一列成員版都有（不是扣了不存在的列）
    # 成員版每一列都不少於要扣的篇數（少算的列扣成負數，不能因為「不大於 0」就被略過）。
    assert all(row["n"] >= hidden[_row_key(row)] for row in _topic_rows(member["rows"]))
    assert _topic_rows(demo["rows"]) == expected
    # 排除真的有被測到：至少有一列兩邊的數字不同。
    assert any(hidden[_row_key(row)] > 0 for row in _topic_rows(member["rows"]))
    assert _topic_rows(demo["rows"]) != _topic_rows(member["rows"])


def test_no_published_snapshot_yet(database: Database) -> None:
    client, token = _client(database)

    response = _cube(client, token)

    assert response.status_code == 200
    assert response.json()["rows"] == []
    assert response.json()["snapshot"] is None


def test_needs_a_session(database: Database) -> None:
    client, _token = _client(database)

    response = _cube(client, None)

    assert response.status_code == 401


def _assert_rejected_without_reading(response: Any, reads: list[MemberViewer]) -> None:
    assert response.status_code == 401
    assert response.json()["code"] == "not_authenticated"
    assert response.headers["cache-control"] == "no-store"
    assert reads == []


def test_member_removed_from_the_allowlist_is_rejected(
    db: TestDatabase, database: Database
) -> None:
    # 停用：移出允許名單之後，原本的 session 馬上失效，計數一次都沒讀。
    reads: list[MemberViewer] = []
    client, token = _client(database, reads)
    execute(db, "DELETE FROM allowed_email WHERE email = %s", "cube.member@example.org")

    _assert_rejected_without_reading(_cube(client, token), reads)


def test_someone_who_is_not_a_member_is_rejected(database: Database) -> None:
    # 不是成員：格式正確、但沒有這個 session 的 token（不在允許名單的人拿不到 session）。
    reads: list[MemberViewer] = []
    client, token = _client(database, reads)
    stranger = ("A" if token[0] != "A" else "B") + token[1:]

    _assert_rejected_without_reading(_cube(client, stranger), reads)


def test_the_member_read_is_recorded_as_that_member(db: TestDatabase, database: Database) -> None:
    # 對照：同一個組法下，有效的 session 真的會讀一次計數（上面兩條的「沒讀」才算數），而且讀的
    # 身分就是登入的那位成員（不是別人、也不是管理者）。
    reads: list[MemberViewer] = []
    client, token = _client(database, reads)
    rows = execute(
        db, "SELECT member_id FROM allowed_email WHERE email = %s", "cube.member@example.org"
    )

    assert _cube(client, token).status_code == 200
    assert reads == [MemberViewer(member_id=rows[0][0], is_admin=False)]


def test_someone_outside_the_allowlist_gets_no_session_and_no_counts(
    db: TestDatabase, database: Database
) -> None:
    # 不是成員的真實身分：不在允許名單的人走同一個登入端點（照 test_sessions 測名單外的寫法），
    # 拿不到 session；帶著登入回應留下的任何 cookie 去讀計數，也是 401、一次都沒讀。
    reads: list[MemberViewer] = []
    client, _token = _client(database, reads)
    sessions_before = execute(db, "SELECT count(*) FROM session")
    client.cookies.clear()

    login = client.post(
        "/api/v1/auth/fake-login",
        json={"member_id": str(uuid.uuid4())},
        headers={"Origin": DEV_ORIGIN},
    )

    assert login.status_code == 403
    assert login.json()["code"] == "login_rejected"
    assert "set-cookie" not in login.headers
    assert execute(db, "SELECT count(*) FROM session") == sessions_before
    _assert_rejected_without_reading(client.get("/api/v1/cube"), reads)
