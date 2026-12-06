"""論文列帶論文頁中文重點的研究問題（epic-4h PR A）對真的 PostgreSQL。

- 三條路（找論文清單、搜尋 `q` 與找相似論文 `similar_to`、我的文獻庫）的每一列，
  `summary_research_question` 都和**同一篇論文頁 API** 回的 `zh_summary.value.research_question`
  一樣（論文頁沒有值時是 null；論文頁 404 的只有被排除那一篇）。逐一造十一種情況：有效一筆、被
  取代的舊一筆不算、被拒收（帶文字）、舊的一輪有效＋新的一輪被拒收（顯示舊的）、還沒產生、被排除
  但有 active、手填書目、沒有摘要、四欄全空、研究問題是 null 而其他有值、被回報還沒處理（照樣帶
  文字）。另外直接寫出每一種的預期值與論文頁的狀態，免得兩邊一起錯成 null 也會過。
- 可見範圍：別人的私人論文不在別人的清單與文獻庫裡，直接讀也讀不到；訪客身分一樣讀不到。訪客讀
  公開論文（有被回報的欄位）：論文列與 `find_ai_block(PublicViewer())` 一樣。
- 不合規的資料（研究問題只有不換行空白 U+00A0）：論文列與論文頁同樣經 `ZhSummaryValue` 擋下、
  同樣降級（ADR-0069）。
- 句數：1 篇與 20 篇（一整頁）時四條路執行的 SQL 句數一樣，讀中文重點的只有一句。
- 日誌不帶這段文字（而且日誌真的有收到東西）。

被拒收的那幾筆要帶文字，資料庫的 CHECK（`rejected` 沒有內容）會擋，所以在這個測試自己的全新資料庫
裡先拿掉那條 CHECK（測試資料庫每條測試一個，用完就丟）；這樣才證明是「只讀 active」把它擋掉，而不是
因為它本來就沒有文字。

AI 產出直接用 SQL 造（`test_effective_views.py` 的小工具）；向量是測試自己編的 8 維數字；標題、
摘要、中文重點、email 都是測試自己編的。模型一律不呼叫。
"""

import uuid
from typing import Any

import pytest
from httpx2 import Response
from structlog.testing import capture_logs

from radar.domain.ai_blocks import AiBlockSettings, AiBlockState, AiProduct, ZhSummaryValue
from radar.domain.judgments import SummaryField
from radar.domain.viewer import MemberViewer, PublicViewer
from radar.entrypoints.api.auth import SESSION_COOKIE
from radar.repo.ai_blocks import find_ai_block, find_summary_research_questions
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


def _page_question(
    api: Api, paper_id: uuid.UUID, state: AiBlockState | None, *, other: bool = False
) -> str | None:
    """論文頁 API 現在顯示的研究問題（沒有中文重點內容時是 None）。`state` 是預期的
    `zh_summary.state`；None 表示預期論文頁 404（只有被排除的那一篇）。"""
    response = _send(api, f"/api/v1/papers/{paper_id}", other=other)
    if state is None:
        assert response.status_code == 404, response.text
        return None
    assert response.status_code == 200, response.text
    block = response.json()["zh_summary"]
    assert block["state"] == state.value
    value = block["value"]
    return None if value is None else value["research_question"]


def _questions(items: list[dict[str, Any]]) -> dict[uuid.UUID, str | None]:
    return {uuid.UUID(item["id"]): item["summary_research_question"] for item in items}


# 十一種情況：名稱 → （預期的研究問題, 論文頁的 `zh_summary.state`；None＝論文頁 404）。
CASES: dict[str, tuple[str | None, AiBlockState | None]] = {
    "ready": ("遠距團隊如何採用協作平台？", AiBlockState.READY),
    "superseded": ("重新產生後的研究問題", AiBlockState.READY),
    "rejected": (None, AiBlockState.PENDING_BATCH),
    "rejected_after_active": ("上一輪有效的研究問題", AiBlockState.READY),
    "not_generated": (None, AiBlockState.PENDING_BATCH),
    "excluded_with_active": (None, None),
    "manual_with_active": (None, AiBlockState.NOT_APPLICABLE),
    "no_abstract_with_active": (None, AiBlockState.NO_INPUT),
    "all_empty": (None, AiBlockState.EMPTY),
    "question_null": (None, AiBlockState.READY),
    "reported": ("被回報的研究問題", AiBlockState.READY),
}
EXPECTED = {name: question for name, (question, _state) in CASES.items()}
PAGE_STATE = {name: state for name, (_question, state) in CASES.items()}
# 清單與搜尋不列被排除的論文（文獻庫照列）。
LISTED = frozenset(EXPECTED) - {"excluded_with_active"}


def _drop_rejected_has_no_content(db: TestDatabase) -> None:
    """拿掉「`rejected` 沒有內容」的 CHECK（只在這條測試自己的全新資料庫；見模組說明）。"""
    execute(
        db,
        "ALTER TABLE zh_summary"
        " DROP CONSTRAINT ck_zh_summary_ck_zh_summary_rejected_has_no_content",
    )


def _make_cases(
    database: Database, db: TestDatabase, published: uuid.UUID, owner_id: uuid.UUID
) -> tuple[dict[str, uuid.UUID], tuple[str, ...]]:
    """十一篇（標題都有 trust、向量都和查詢很像），都放進甲的文獻庫。回（名稱 → 論文 id,
    寫進資料庫的所有中文重點文字）；後者給日誌的禁詞用。"""
    _drop_rejected_has_no_content(db)
    written: list[str] = []

    def put(
        paper_id: uuid.UUID, summary: dict[str, str | None], status: str = "active"
    ) -> uuid.UUID:
        written.extend(value for value in summary.values() if value is not None)
        return insert_header(db, paper_id, "zh_summary", summary, status=status)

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
    put(made["ready"], _summary(EXPECTED["ready"]))
    put(made["superseded"], _summary("舊的研究問題", method="舊方法"))
    put(made["superseded"], _summary(EXPECTED["superseded"]))
    # 被拒收的那一筆帶著文字：只讀 active 才擋得掉。
    put(made["rejected"], _summary("被拒收的研究問題", method="被拒收的方法"), status="rejected")
    put(made["rejected_after_active"], _summary(EXPECTED["rejected_after_active"]))
    put(
        made["rejected_after_active"],
        _summary("新一輪被拒收的研究問題", method="新一輪被拒收的方法"),
        status="rejected",
    )
    put(made["excluded_with_active"], _summary("被排除的研究問題"))
    execute(
        db,
        "UPDATE paper SET excluded_reason = 'editorial' WHERE id = %s",
        made["excluded_with_active"],
    )
    # 手填書目不經匯入流程，和其他測試一樣直接改 `origin`。
    execute(db, "UPDATE paper SET origin = 'manual' WHERE id = %s", made["manual_with_active"])
    put(made["manual_with_active"], _summary("手填書目的研究問題"))
    put(made["no_abstract_with_active"], _summary("沒有摘要的研究問題"))
    put(made["all_empty"], _summary(None))
    put(
        made["question_null"],
        _summary(None, method="問卷調查", theory="科技接受模型", findings="信任提高採用意願"),
    )
    reported = put(made["reported"], _summary(EXPECTED["reported"]))
    report(database, reported, SummaryField.RESEARCH_QUESTION)
    return made, tuple(written)


def _assert_parity(
    api: Api, made: dict[str, uuid.UUID], rows: dict[uuid.UUID, str | None], names: frozenset[str]
) -> None:
    by_id = {paper_id: name for name, paper_id in made.items()}
    assert {by_id[paper_id] for paper_id in rows} == names
    for paper_id, question in rows.items():
        name = by_id[paper_id]
        assert question == EXPECTED[name], name
        assert question == _page_question(api, paper_id, PAGE_STATE[name]), name


def test_every_route_matches_the_paper_page(
    db: TestDatabase, database: Database, published: uuid.UUID
) -> None:
    api = Api(database, search_setup(QueryVectors()))
    similar_api = Api(database, search_setup(NeverCalled()))
    owner, _token = api.owner
    made, written = _make_cases(database, db, published, owner.member_id)
    # 前提：被回報的那一欄論文頁真的帶著回報標記、照樣顯示文字。
    page = _ok(api, f"/api/v1/papers/{made['reported']}")
    assert page["zh_summary"]["value"]["reported_fields"] == ["research_question"]
    # 前提：每一種情況論文頁的狀態和預期一樣（被排除的是 404）。
    for name, paper_id in made.items():
        _page_question(api, paper_id, PAGE_STATE[name])

    with capture_logs() as logs:
        listed = _ok(api, "/api/v1/papers", (("scope", "personal"),))
        searched = _ok(api, "/api/v1/papers", (("q", "trust"), ("scope", "personal")))
        library = _ok(api, "/api/v1/library")
        similar = _ok(
            similar_api,
            "/api/v1/papers",
            (("similar_to", str(made["ready"])), ("scope", "personal")),
        )

    _assert_parity(api, made, _questions(listed["items"]), LISTED)
    _assert_parity(api, made, _questions(searched["items"]), LISTED)
    _assert_parity(
        api, made, _questions([item["paper"] for item in library["items"]]), frozenset(EXPECTED)
    )
    _assert_parity(similar_api, made, _questions(similar["items"]), LISTED - {"ready"})
    # 日誌真的有收到東西（四個請求各一筆「請求完成」），而且不帶任何寫進資料庫的中文重點文字。
    assert [entry["event"] for entry in logs].count("請求完成") == 4
    logged = repr(logs)
    assert written
    for value in written:
        assert value not in logged, value


def test_direct_read_matches_the_paper_page_rule(
    db: TestDatabase, database: Database, published: uuid.UUID
) -> None:
    api = Api(database, search_setup(NeverCalled()))
    owner, _token = api.owner
    made, _written = _make_cases(database, db, published, owner.member_id)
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
    assert _page_question(api, hidden, AiBlockState.READY) == question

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


# 不換行空白：Python 的 `str.strip()` 當空白，資料庫的 `[:space:]` 不當（模型輸出可能夾帶）。
NBSP = "\u00a0"

_SETTINGS = AiBlockSettings(
    prompt_version=1,
    model="made-up-model",
    taxonomy_version=None,
    context_values_version=None,
    budget_allows=True,
)


def test_public_viewer_reads_the_same_as_the_paper_page(
    db: TestDatabase, database: Database, published: uuid.UUID
) -> None:
    """訪客（示範站產生器的身分）讀公開論文：走過整條路，和 `find_ai_block` 讀到的一樣；被回報的
    欄位照樣帶文字（訪客讀不到回報標記）。"""
    paper_id = make_paper(database, db, 1, snapshot_id=published, title="Trust study public")
    question = "公開論文的研究問題"
    header = insert_header(db, paper_id, "zh_summary", _summary(question, method="訪談"))
    report(database, header, SummaryField.RESEARCH_QUESTION)

    with database.transaction() as connection:
        block = find_ai_block(PublicViewer(), connection, paper_id, AiProduct.ZH_SUMMARY, _SETTINGS)
        questions = find_summary_research_questions(PublicViewer(), connection, [paper_id])
        rows = find_paper_rows(PublicViewer(), connection, [paper_id])

    assert block is not None
    assert block.state is AiBlockState.READY
    assert isinstance(block.value, ZhSummaryValue)
    assert block.value.reported_fields == ()
    assert block.value.research_question == question
    assert questions == {paper_id: question}
    assert {key: row.summary_research_question for key, row in rows.items()} == questions


def test_invalid_text_degrades_the_same_way_as_the_paper_page(
    db: TestDatabase, database: Database, published: uuid.UUID
) -> None:
    """研究問題只有不換行空白（U+00A0）：資料庫的 CHECK（`~ '[^[:space:]]'`，測試資料庫的 ctype
    不把它當空白）放行，`ZhSummaryValue`（`str.strip()`）擋下。論文頁與論文列都經同一個建構，
    同樣降級（論文頁 `failed`、論文列 None），API 都回 200（epic-4i、ADR-0069）。"""
    api = Api(database, search_setup(NeverCalled()))
    owner, _token = api.owner
    paper_id = make_paper(database, db, 1, snapshot_id=published, title="Trust study blank")
    put_in_library(database, owner.member_id, paper_id)
    insert_header(db, paper_id, "zh_summary", _summary(NBSP, method="問卷調查"))

    with database.transaction() as connection:
        block = find_ai_block(owner, connection, paper_id, AiProduct.ZH_SUMMARY, _SETTINGS)
        questions = find_summary_research_questions(owner, connection, [paper_id])
        rows = find_paper_rows(owner, connection, [paper_id])
    assert block is not None
    assert block.state is AiBlockState.FAILED
    assert block.value is None
    assert block.provenance is None
    assert questions == {paper_id: None}
    assert {key: row.summary_research_question for key, row in rows.items()} == questions

    with capture_logs() as logs:
        page = _send(api, f"/api/v1/papers/{paper_id}")
        listed = _send(api, "/api/v1/papers", (("scope", "personal"),))
        library = _send(api, "/api/v1/library")
    assert [page.status_code, listed.status_code, library.status_code] == [200, 200, 200]
    assert page.json()["zh_summary"] == {"state": "failed", "value": None, "provenance": None}
    assert _questions(listed.json()["items"]) == questions
    assert _questions([item["paper"] for item in library.json()["items"]]) == questions
    assert [entry["event"] for entry in logs].count("請求完成") == 3
    # 降級的日誌也不帶這一筆中文重點的任何文字（同列的方法、被拒的研究問題）。
    logged = repr(logs)
    for value in ("問卷調查", repr(NBSP)[1:-1]):
        assert value not in logged, value


def test_statement_count_does_not_grow_with_the_page(
    db: TestDatabase, published: uuid.UUID
) -> None:
    counting = CountingDatabase(db.app_url)
    api = Api(counting, search_setup(QueryVectors()))
    owner, _token = api.owner
    # 找相似論文的來源：不在甲的文獻庫（`personal` 不列它），所以四條路的篇數都一樣。
    source = make_paper(counting, db, 99, snapshot_id=published, title="Similar source")
    put_vector(db, source, near(0))
    requests = {
        "list": ("/api/v1/papers", (("scope", "personal"),)),
        "search": ("/api/v1/papers", (("q", "trust"), ("scope", "personal"))),
        "similar": ("/api/v1/papers", (("similar_to", str(source)), ("scope", "personal"))),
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
