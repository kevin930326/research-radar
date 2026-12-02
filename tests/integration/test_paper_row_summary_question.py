"""論文列帶論文頁中文重點的研究問題（epic-4h PR A）對真的 PostgreSQL。

- 三條路（找論文清單、搜尋 `q` 與找相似論文 `similar_to`、我的文獻庫）的每一列，
  `summary_research_question` 都和**同一篇論文頁 API** 回的 `zh_summary.value.research_question`
  一樣（論文頁沒有值、或 404 時是 null）。逐一造十種情況：有效一筆、被取代的舊一筆不算、被拒收、
  還沒產生、被排除但有 active、手填書目、沒有摘要、四欄全空、研究問題是 null 而其他有值、被回報
  還沒處理（照樣帶文字）。另外直接寫出每一種的預期值，免得兩邊一起錯成 null 也會過。
- 可見範圍：別人的私人論文不在別人的清單與文獻庫裡，直接讀也讀不到；訪客身分一樣讀不到。
- 句數：1 篇與 20 篇（一整頁）時三條路執行的 SQL 句數一樣，讀中文重點的只有一句。
- 日誌不帶這段文字。

AI 產出直接用 SQL 造（`test_effective_views.py` 的小工具）；向量是測試自己編的 8 維數字；標題、
摘要、中文重點、email 都是測試自己編的。模型一律不呼叫。
"""

import uuid
from typing import Any

import pytest
from httpx2 import Response
from structlog.testing import capture_logs

from radar.domain.judgments import SummaryField
from radar.domain.viewer import MemberViewer, PublicViewer
from radar.entrypoints.api.auth import SESSION_COOKIE
from radar.repo.ai_blocks import find_summary_research_questions
from radar.repo.db import Database
from radar.repo.paper_rows import find_paper_rows
from tests.database import TestDatabase, migrate
from tests.integration.test_effective_views import insert_header, report
from tests.integration.test_embeddings import MODEL
from tests.integration.test_library_api import CountingDatabase
from tests.integration.test_paper_list_api import make_paper, make_snapshot, put_in_library
from tests.integration.test_paper_search_api import Api, search_setup
from tests.integration.test_retrieval import NeverCalled, QueryVectors, near, put_vector
from tests.llm_support import create_hidden_paper, execute


def _summary(
    research_question: str | None,
    method: str | None = None,
    theory: str | None = None,
    findings: str | None = None,
) -> dict[str, str | None]:
    return {
        "research_question": research_question,
        "method": method,
        "theory": theory,
        "findings": findings,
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


@pytest.fixture
def published(db: TestDatabase) -> uuid.UUID:
    return make_snapshot(db, 1)


def _send(
    api: Api, path: str, params: tuple[tuple[str, str], ...] = (), *, other: bool = False
) -> Response:
    _viewer, token = api.other if other else api.owner
    api.client.cookies.clear()
    return api.client.get(path, params=params, headers={"Cookie": f"{SESSION_COOKIE}={token}"})


def _ok(
    api: Api, path: str, params: tuple[tuple[str, str], ...] = (), *, other: bool = False
) -> dict[str, Any]:
    response = _send(api, path, params, other=other)
    assert response.status_code == 200, response.text
    body: dict[str, Any] = response.json()
    return body


def _page_question(api: Api, paper_id: uuid.UUID, *, other: bool = False) -> str | None:
    """論文頁 API 現在顯示的研究問題（沒有中文重點內容或 404 時是 None）。"""
    response = _send(api, f"/api/v1/papers/{paper_id}", other=other)
    if response.status_code == 404:
        return None
    assert response.status_code == 200, response.text
    value = response.json()["zh_summary"]["value"]
    return None if value is None else value["research_question"]


def _questions(items: list[dict[str, Any]]) -> dict[uuid.UUID, str | None]:
    return {uuid.UUID(item["id"]): item["summary_research_question"] for item in items}


# 十種情況：名稱 → 預期的研究問題。
EXPECTED: dict[str, str | None] = {
    "ready": "遠距團隊如何採用協作平台？",
    "superseded": "重新產生後的研究問題",
    "rejected": None,
    "not_generated": None,
    "excluded_with_active": None,
    "manual_with_active": None,
    "no_abstract_with_active": None,
    "all_empty": None,
    "question_null": None,
    "reported": "被回報的研究問題",
}
# 清單與搜尋不列被排除的論文（文獻庫照列）。
LISTED = frozenset(EXPECTED) - {"excluded_with_active"}


def _make_cases(
    database: Database, db: TestDatabase, published: uuid.UUID, owner_id: uuid.UUID
) -> dict[str, uuid.UUID]:
    """十篇（標題都有 trust、向量都和查詢很像），都放進甲的文獻庫。"""
    made: dict[str, uuid.UUID] = {}
    for number, name in enumerate(EXPECTED):
        made[name] = make_paper(
            database,
            db,
            number,
            snapshot_id=published,
            title=f"Trust study {number}",
            abstract=name != "no_abstract_with_active",
        )
        put_vector(db, made[name], near(number))
        put_in_library(database, owner_id, made[name])
    insert_header(db, made["ready"], "zh_summary", _summary(EXPECTED["ready"]))
    insert_header(db, made["superseded"], "zh_summary", _summary("舊的研究問題", method="舊方法"))
    insert_header(db, made["superseded"], "zh_summary", _summary(EXPECTED["superseded"]))
    insert_header(db, made["rejected"], "zh_summary", status="rejected")
    insert_header(db, made["excluded_with_active"], "zh_summary", _summary("被排除的研究問題"))
    execute(
        db,
        "UPDATE paper SET excluded_reason = 'editorial' WHERE id = %s",
        made["excluded_with_active"],
    )
    # 手填書目不經匯入流程，和其他測試一樣直接改 `origin`。
    execute(db, "UPDATE paper SET origin = 'manual' WHERE id = %s", made["manual_with_active"])
    insert_header(db, made["manual_with_active"], "zh_summary", _summary("手填書目的研究問題"))
    insert_header(db, made["no_abstract_with_active"], "zh_summary", _summary("沒有摘要的研究問題"))
    insert_header(db, made["all_empty"], "zh_summary", _summary(None))
    insert_header(
        db,
        made["question_null"],
        "zh_summary",
        _summary(None, method="問卷調查", theory="科技接受模型", findings="信任提高採用意願"),
    )
    reported = insert_header(db, made["reported"], "zh_summary", _summary(EXPECTED["reported"]))
    report(database, reported, SummaryField.RESEARCH_QUESTION)
    return made


def _assert_parity(
    api: Api, made: dict[str, uuid.UUID], rows: dict[uuid.UUID, str | None], names: frozenset[str]
) -> None:
    by_id = {paper_id: name for name, paper_id in made.items()}
    assert {by_id[paper_id] for paper_id in rows} == names
    for paper_id, question in rows.items():
        name = by_id[paper_id]
        assert question == EXPECTED[name], name
        assert question == _page_question(api, paper_id), name


def test_every_route_matches_the_paper_page(
    db: TestDatabase, database: Database, published: uuid.UUID
) -> None:
    api = Api(database, search_setup(QueryVectors()))
    owner, _token = api.owner
    made = _make_cases(database, db, published, owner.member_id)
    # 前提：被回報的那一欄論文頁真的帶著回報標記、照樣顯示文字。
    page = _ok(api, f"/api/v1/papers/{made['reported']}")
    assert page["zh_summary"]["value"]["reported_fields"] == ["research_question"]
    # 前提：被排除的論文頁是 404（論文頁不顯示中文重點）。
    assert _send(api, f"/api/v1/papers/{made['excluded_with_active']}").status_code == 404

    with capture_logs() as logs:
        listed = _ok(api, "/api/v1/papers", (("scope", "personal"),))
        searched = _ok(api, "/api/v1/papers", (("q", "trust"), ("scope", "personal")))
        library = _ok(api, "/api/v1/library")
    similar_api = Api(database, search_setup(NeverCalled()))
    similar = _ok(
        similar_api, "/api/v1/papers", (("similar_to", str(made["ready"])), ("scope", "personal"))
    )

    _assert_parity(api, made, _questions(listed["items"]), LISTED)
    _assert_parity(api, made, _questions(searched["items"]), LISTED)
    _assert_parity(
        api, made, _questions([item["paper"] for item in library["items"]]), frozenset(EXPECTED)
    )
    _assert_parity(similar_api, made, _questions(similar["items"]), LISTED - {"ready"})
    # 日誌不帶中文重點的文字（只帶 id 這類的東西）。
    logged = repr(logs)
    for question in (*EXPECTED.values(), "舊的研究問題", "被排除的研究問題", "手填書目的研究問題"):
        if question is not None:
            assert question not in logged


def test_direct_read_matches_the_paper_page_rule(
    db: TestDatabase, database: Database, published: uuid.UUID
) -> None:
    api = Api(database, search_setup(NeverCalled()))
    owner, _token = api.owner
    made = _make_cases(database, db, published, owner.member_id)
    missing = uuid.uuid4()

    with database.transaction() as connection:
        questions = find_summary_research_questions(owner, connection, [*made.values(), missing])
        rows = find_paper_rows(owner, connection, made.values())

    assert questions == {made[name]: expected for name, expected in EXPECTED.items()}
    assert {paper_id: row.summary_research_question for paper_id, row in rows.items()} == questions


def test_other_members_private_paper_is_not_read(db: TestDatabase, database: Database) -> None:
    api = Api(database, search_setup(NeverCalled()))
    owner, _token = api.owner
    other, _other_token = api.other
    hidden = create_hidden_paper(database)
    put_in_library(database, owner.member_id, hidden)
    question = "私人論文的研究問題"
    insert_header(db, hidden, "zh_summary", _summary(question))

    owner_items = _ok(api, "/api/v1/library")["items"]
    assert _questions([item["paper"] for item in owner_items]) == {hidden: question}
    assert _page_question(api, hidden) == question

    other_library = _ok(api, "/api/v1/library", other=True)["items"]
    other_lab = _ok(api, "/api/v1/papers", (("scope", "lab"),), other=True)["items"]
    assert hidden not in _questions([item["paper"] for item in other_library])
    assert hidden not in _questions(other_lab)
    assert _send(api, f"/api/v1/papers/{hidden}", other=True).status_code == 404
    with database.transaction() as connection:
        assert find_summary_research_questions(other, connection, [hidden]) == {}
        assert find_summary_research_questions(PublicViewer(), connection, [hidden]) == {}
        assert find_paper_rows(other, connection, [hidden]) == {}
        assert find_summary_research_questions(
            MemberViewer(member_id=owner.member_id, is_admin=False), connection, [hidden]
        ) == {hidden: question}


def test_statement_count_does_not_grow_with_the_page(
    db: TestDatabase, published: uuid.UUID
) -> None:
    counting = CountingDatabase(db.app_url)
    api = Api(counting, search_setup(QueryVectors()))
    owner, _token = api.owner
    requests = {
        "list": ("/api/v1/papers", (("scope", "personal"),)),
        "search": ("/api/v1/papers", (("q", "trust"), ("scope", "personal"))),
        "library": ("/api/v1/library", ()),
    }

    def add(start: int, stop: int) -> None:
        for number in range(start, stop):
            paper_id = make_paper(
                counting, db, number, snapshot_id=published, title=f"Trust study {number}"
            )
            put_vector(db, paper_id, near(number % 10))
            put_in_library(counting, owner.member_id, paper_id)
            insert_header(db, paper_id, "zh_summary", _summary(f"研究問題 {number}"))

    def measure() -> dict[str, tuple[int, int, int]]:
        counts = {}
        for name, (path, params) in requests.items():
            counting.statements.clear()
            body = _ok(api, path, params)
            summary_reads = sum("effective_zh_summary" in s for s in counting.statements)
            counts[name] = (len(body["items"]), len(counting.statements), summary_reads)
        return counts

    add(0, 1)
    one = measure()
    add(1, 20)
    twenty = measure()

    assert {name: count[0] for name, count in one.items()} == dict.fromkeys(requests, 1)
    assert {name: count[0] for name, count in twenty.items()} == dict.fromkeys(requests, 20)
    assert {name: count[1:] for name, count in twenty.items()} == {
        name: count[1:] for name, count in one.items()
    }
    assert all(count[2] == 1 for count in (*one.values(), *twenty.values()))
