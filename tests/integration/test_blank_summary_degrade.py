"""一篇壞的中文重點不讓整頁掛掉（epic-4i、ADR-0069）對真的 PostgreSQL。

壞資料：研究問題只有不換行空白（U+00A0）。資料庫的 CHECK（`~ '[^[:space:]]'`，測試資料庫的
ctype 不把它當空白）放行、`ZhSummaryValue`（`str.strip()`）不放行。正常的寫入路徑存不出這種值
（`_normalize_field` 會存 NULL），所以這裡繞過寫入端直接用 SQL 塞（`insert_header`）。

- 論文頁回 200，中文重點是 `failed`（沒有值、沒有來歷），不回 500。
- 找論文（清單、搜尋 `q`、找相似論文）與我的文獻庫回 200：壞的那一篇研究問題是 null，同一頁其他
  論文照常。
- 文獻庫的加入、移出、復原都成功（回傳的論文列也讀中文重點）。
- 每次讀到都記一筆錯誤日誌，帶 `zh_summary_id`、不帶內容（同列的方法、不換行空白）。

標題、摘要、中文重點、email 都是測試自己編的；向量是測試自己編的 8 維數字。模型一律不呼叫。
"""

import uuid
from collections.abc import Mapping, Sequence
from typing import Any

import pytest
from httpx2 import Response
from structlog.testing import capture_logs

from radar.domain.ai_blocks import AiBlockSettings, AiBlockState, AiProduct
from radar.domain.viewer import MemberViewer
from radar.entrypoints.api.auth import SESSION_COOKIE
from radar.repo.ai_blocks import find_ai_block, find_summary_research_questions
from radar.repo.db import Database
from radar.repo.paper_rows import find_paper_rows
from tests.database import TestDatabase, migrate
from tests.integration.test_effective_views import insert_header
from tests.integration.test_embeddings import MODEL
from tests.integration.test_library_api import DEV_ORIGIN
from tests.integration.test_paper_list_api import make_paper, make_snapshot, put_in_library
from tests.integration.test_paper_search_api import Api, search_setup
from tests.integration.test_retrieval import NeverCalled, QueryVectors, near, put_vector
from tests.llm_support import execute

NBSP = " "
BAD_METHOD = "壞資料同列的問卷調查"
GOOD_QUESTION = "遠距團隊如何採用協作平台"
DEGRADED_EVENT = "有效的中文重點驗證不過，當成這篇沒有中文重點"

_SETTINGS = AiBlockSettings(
    prompt_version=1,
    model="made-up-model",
    taxonomy_version=None,
    context_values_version=None,
    budget_allows=True,
)


def _summary(research_question: str | None, method: str | None) -> dict[str, str | None]:
    return {
        "research_question": research_question,
        "method": method,
        "theory": None,
        "findings": None,
    }


@pytest.fixture
def db(fresh_database: TestDatabase) -> TestDatabase:
    migrate(fresh_database)
    execute(
        fresh_database,
        "INSERT INTO embedding_model (model_id, provider, dimensions) VALUES (%s, 'fake', 8)",
        MODEL,
    )
    return fresh_database


@pytest.fixture
def database(db: TestDatabase) -> Database:
    return Database(db.app_url, connect_timeout=5, pool_size=3)


class _Papers:
    """三篇（標題都有 trust、向量都和查詢很像）：壞的（在甲的文獻庫）、好的（在甲的文獻庫）、
    另一篇壞的（不在文獻庫，測加入）。"""

    def __init__(self, database: Database, db: TestDatabase, owner_id: uuid.UUID) -> None:
        published = make_snapshot(db, 1)
        self.bad = make_paper(database, db, 0, snapshot_id=published, title="Trust study 0")
        self.good = make_paper(database, db, 1, snapshot_id=published, title="Trust study 1")
        self.outside = make_paper(database, db, 2, snapshot_id=published, title="Trust study 2")
        for number, paper_id in enumerate((self.bad, self.good, self.outside)):
            put_vector(db, paper_id, near(number))
        put_in_library(database, owner_id, self.bad)
        put_in_library(database, owner_id, self.good)
        self.bad_summary = insert_header(db, self.bad, "zh_summary", _summary(NBSP, BAD_METHOD))
        self.outside_summary = insert_header(
            db, self.outside, "zh_summary", _summary(NBSP, BAD_METHOD)
        )
        insert_header(db, self.good, "zh_summary", _summary(GOOD_QUESTION, "訪談"))


def _send(api: Api, method: str, path: str, params: tuple[tuple[str, str], ...] = ()) -> Response:
    _viewer, token = api.owner
    api.client.cookies.clear()
    headers = {"Cookie": f"{SESSION_COOKIE}={token}", "Origin": DEV_ORIGIN}
    return api.client.request(method, path, params=params, headers=headers)


def _ok(
    api: Api, method: str, path: str, params: tuple[tuple[str, str], ...] = ()
) -> dict[str, Any]:
    response = _send(api, method, path, params)
    assert response.status_code == 200, (method, path, response.status_code, response.text)
    body: dict[str, Any] = response.json()
    return body


def _questions(items: list[dict[str, Any]]) -> dict[uuid.UUID, str | None]:
    return {uuid.UUID(item["id"]): item["summary_research_question"] for item in items}


def _assert_no_content_logged(logs: Sequence[Mapping[str, Any]]) -> None:
    logged = repr(logs)
    for value in (BAD_METHOD, repr(NBSP)[1:-1], NBSP):
        assert value not in logged, value


def test_bad_summary_degrades_instead_of_failing_the_page(
    db: TestDatabase, database: Database
) -> None:
    api = Api(database, search_setup(QueryVectors()))
    similar_api = Api(database, search_setup(NeverCalled()))
    owner, _token = api.owner
    papers = _Papers(database, db, owner.member_id)
    expected = {papers.bad: None, papers.good: GOOD_QUESTION}

    with capture_logs() as logs:
        page = _ok(api, "GET", f"/api/v1/papers/{papers.bad}")
        listed = _ok(api, "GET", "/api/v1/papers", (("scope", "personal"),))
        searched = _ok(api, "GET", "/api/v1/papers", (("q", "trust"), ("scope", "personal")))
        similar = _ok(
            similar_api,
            "GET",
            "/api/v1/papers",
            (("similar_to", str(papers.good)), ("scope", "personal")),
        )
        library = _ok(api, "GET", "/api/v1/library")

    # 論文頁：沒有中文重點的既有狀態（failed），不回 500。
    assert page["zh_summary"] == {"state": "failed", "value": None, "provenance": None}
    # 論文列：壞的那一篇研究問題是 null，其他篇照常。
    assert _questions(listed["items"]) == expected
    assert _questions(searched["items"]) == expected
    assert _questions(similar["items"]) == {papers.bad: None}
    assert _questions([item["paper"] for item in library["items"]]) == expected
    # 每個讀到壞資料的請求都記一筆錯誤（論文頁一筆、四個論文列各一筆），帶 zh_summary_id。
    degraded = [entry for entry in logs if entry["event"] == DEGRADED_EVENT]
    assert len(degraded) == 5
    for entry in degraded:
        assert entry["log_level"] == "error"
        assert entry["zh_summary_id"] == str(papers.bad_summary)
        assert entry["reason"] == "research_question 有值時要是不只有空白的字串"
    assert [entry["event"] for entry in logs].count("請求完成") == 5
    _assert_no_content_logged(logs)


def test_library_add_remove_restore_are_not_blocked(db: TestDatabase, database: Database) -> None:
    api = Api(database, search_setup(NeverCalled()))
    owner, _token = api.owner
    papers = _Papers(database, db, owner.member_id)

    with capture_logs() as logs:
        # 移出排第一個：拿掉修正時紅在這一步（移出前會讀論文列）。
        removed = _ok(api, "DELETE", f"/api/v1/library/{papers.bad}")
        restored = _ok(api, "POST", f"/api/v1/library/{papers.bad}/restore")
        removed_again = _ok(api, "DELETE", f"/api/v1/library/{papers.bad}")
        added = _ok(api, "PUT", f"/api/v1/library/{papers.outside}")
        library = _ok(api, "GET", "/api/v1/library")

    assert added["paper"]["id"] == str(papers.outside)
    assert added["paper"]["in_my_library"] is True
    assert added["paper"]["summary_research_question"] is None
    for body in (removed, removed_again):
        assert body["paper"]["id"] == str(papers.bad)
        assert body["paper"]["in_my_library"] is False
        assert body["paper"]["summary_research_question"] is None
    assert restored["paper"]["in_my_library"] is True
    assert _questions([item["paper"] for item in library["items"]]) == {
        papers.good: GOOD_QUESTION,
        papers.outside: None,
    }
    degraded_ids = {entry["zh_summary_id"] for entry in logs if entry["event"] == DEGRADED_EVENT}
    assert degraded_ids == {str(papers.bad_summary), str(papers.outside_summary)}
    _assert_no_content_logged(logs)


def test_repo_reads_return_failed_and_none(db: TestDatabase, database: Database) -> None:
    """不經 API：論文頁的判定回 `failed`（不帶值與來歷），論文列一整批讀時只有壞的那一篇是 None。"""
    api = Api(database, search_setup(NeverCalled()))
    owner, _token = api.owner
    papers = _Papers(database, db, owner.member_id)
    viewer = MemberViewer(member_id=owner.member_id, is_admin=False)

    with capture_logs() as logs, database.transaction() as connection:
        block = find_ai_block(viewer, connection, papers.bad, AiProduct.ZH_SUMMARY, _SETTINGS)
        questions = find_summary_research_questions(viewer, connection, [papers.bad, papers.good])
        rows = find_paper_rows(viewer, connection, [papers.bad, papers.good])

    assert block is not None
    assert block.state is AiBlockState.FAILED
    assert block.value is None
    assert block.provenance is None
    assert questions == {papers.bad: None, papers.good: GOOD_QUESTION}
    assert {key: row.summary_research_question for key, row in rows.items()} == questions
    assert [entry["event"] for entry in logs].count(DEGRADED_EVENT) == 3
    _assert_no_content_logged(logs)
