"""兩條腿的權重與全文檢索腿的比對方式（epic-4c PR B、ADR-0067）對真的 PostgreSQL：經
`services/retrieval.retrieve`（和 `test_retrieval.py` 同一套假資料與假 provider）。

- 預設（權重 1、1，`all`）和原本的融合逐筆一樣：順序、名次、`total` 都等於「原本的排序規則」
  （測試自己用分數 Σ 1 ÷ (k ＋ 名次) 的精確分數寫的對照，同分時名次較前、再依論文 id）。
- 權重改變順序，而且和「Σ 權重 × 1 ÷ (k ＋ 名次)」的對照一致（含小數權重）。
- 權重 0＝沒有那條腿：論文不進結果、不算 `total`、名次是 None；`text_weight=0` 時全文檢索資料
  一次都沒讀（交易內的掃描次數是 0）；`vector_weight=0` 時查詢照樣轉一次向量。
- 找相似論文不看權重與比對方式（`vector_weight=0` 也不會變成空結果）。
- `any`：只對到部分字的論文也找得到（`all` 找不到）；查詢裡的引號、反斜線、冒號、tsquery 運算子、
  websearch 的減號與雙引號都只當普通字，不丟錯；沒有任何詞對得到時全文檢索腿沒有結果，結果等於只用
  向量腿。
- 換人與可見範圍：`any` 與權重下，看不到的論文（別人私人的、被排除的、不在範圍的）不會從全文檢索腿
  冒出來。

向量、標題、email 都是測試自己編的。
"""

import uuid
from collections.abc import Sequence
from decimal import Decimal
from fractions import Fraction

import pytest
from sqlalchemy import Connection, text

from radar.domain.paper_list import PaperListFilters, PaperListScope
from radar.domain.papers import PaperOrigin
from radar.domain.retrieval import (
    RetrievalConfig,
    RetrievalHit,
    RetrievalPage,
    RetrievalScope,
    TextMatch,
)
from radar.domain.viewer import MemberViewer
from radar.repo.db import Database
from radar.repo.retrieval import search_papers
from radar.services.retrieval import retrieve
from tests.database import TestDatabase
from tests.integration.test_embeddings import MODEL
from tests.integration.test_paper_list_api import OUTSIDE, make_paper, put_in_library
from tests.integration.test_retrieval import (
    CANARY_TITLE,
    FAR,
    QUERY,
    RETRIEVAL,
    NeverCalled,
    QueryVectors,
    api_calls,
    database,
    db,
    ids,
    near,
    other,
    owner,
    published,
    put_vector,
    search,
    setup_with,
)

__all__ = ["database", "db", "other", "owner", "published"]  # fixture 從 test_retrieval 借來


def legs(**update: str) -> RetrievalConfig:
    """`RETRIEVAL` 換掉權重或比對方式（照設定檔的寫法給字串，整份重新驗）。"""
    return RetrievalConfig.model_validate(RETRIEVAL.model_dump() | update)


def reference_order(
    hits: Sequence[RetrievalHit], *, k: int, vector_weight: str = "1", text_weight: str = "1"
) -> list[uuid.UUID]:
    """融合規則的獨立對照：分數＝Σ 權重 × 1 ÷ (k ＋ 名次)（精確分數），由高到低；同分時兩條腿裡較前
    的名次優先，再依論文 id。權重 1、1 就是原本（這個 PR 之前）的規則。"""
    weights = (Fraction(vector_weight), Fraction(text_weight))

    def key(hit: RetrievalHit) -> tuple[Fraction, int, uuid.UUID]:
        ranks = (hit.vector_rank, hit.text_rank)
        score = sum(
            (w / (k + rank) for w, rank in zip(weights, ranks, strict=True) if rank is not None),
            Fraction(0),
        )
        best = min(rank for rank in ranks if rank is not None)
        return (-score, best, hit.paper_id)

    return [hit.paper_id for hit in sorted(hits, key=key)]


def similar(
    viewer: MemberViewer, database: Database, anchor: uuid.UUID, config: RetrievalConfig
) -> RetrievalPage:
    return retrieve(
        viewer,
        database,
        setup_with(NeverCalled(), retrieval=config),
        paper_id=anchor,
        scope=RetrievalScope.TRACKED,
        filters=PaperListFilters(),
        k=20,
    )


# --- 預設＝原本的行為 ----------


def test_default_legs_fuse_exactly_like_before_paper_by_paper(
    db: TestDatabase, database: Database, published: uuid.UUID, owner: MemberViewer
) -> None:
    # 名次（向量, 全文）：a (1, 3)、b (3, 1) 同分、最小名次也同 → 依 id；c (2, 2) 比 a、b 少一點點
    # （2 ÷ 62 < 1 ÷ 61 ＋ 1 ÷ 63）；d (-, 4) 與 e (4, -) 同分、最小名次同 → 依 id。far 低於下限、
    # 標題沒有 trust：不在結果。全文腿的名次由標題裡 trust 的次數決定（越多越前面）。
    def titled(number: int, title: str) -> uuid.UUID:
        return make_paper(database, db, number, snapshot_id=published, title=title)

    b = titled(1, " ".join(["trust"] * 6))
    c = titled(2, " ".join(["trust"] * 5))
    a = titled(3, " ".join(["trust"] * 4))
    d = titled(4, " ".join(["trust"] * 3))
    e = titled(5, "Ledger adoption")
    far = titled(6, "Unrelated topic")
    for paper, vector in ((a, near(0)), (c, near(1)), (b, near(2)), (e, near(3)), (far, FAR)):
        put_vector(db, paper, vector)

    page = search(owner, database, "trust")

    ranks = {hit.paper_id: (hit.vector_rank, hit.text_rank) for hit in page.hits}
    assert ranks == {a: (1, 3), b: (3, 1), c: (2, 2), d: (None, 4), e: (4, None)}
    assert ids(page) == [*sorted([a, b]), c, *sorted([d, e])]
    assert ids(page) == reference_order(page.hits, k=RETRIEVAL.rrf_k)
    assert [hit.rank for hit in page.hits] == [1, 2, 3, 4, 5]
    assert page.total == 5
    # 設定檔明寫 1、1、all（寫法不同、值相同）：每一筆都一樣。
    explicit = legs(vector_weight="1.0", text_weight="1.000", text_match="all")
    again = search(owner, database, "trust", setup=setup_with(retrieval=explicit))
    assert again.hits == page.hits
    assert again.total == page.total


@pytest.mark.parametrize(
    ("vector_weight", "text_weight", "leader"),
    [("1", "1", "q"), ("3", "1", "p"), ("1", "0.5", "p"), ("0.5", "1", "q")],
    ids=["equal", "vector-x3", "text-half", "vector-half"],
)
def test_leg_weights_change_the_fused_order_by_the_weighted_rrf_score(
    db: TestDatabase,
    database: Database,
    published: uuid.UUID,
    owner: MemberViewer,
    vector_weight: str,
    text_weight: str,
    leader: str,
) -> None:
    # p 的名次是（向量 1、全文 5），q 是（向量 2、全文 3）；其他三篇只有全文腿（1、2、4）。
    # 權重 1、1：q 0.03200 > p 0.03178。向量 ×3：p 0.06457 > q 0.06426。全文 ×0.5：
    # p 191/7930 ≈ 0.024086 > q 188/7812 ≈ 0.024066（差很小，要精確比才分得出來）。
    def titled(number: int, times: int) -> uuid.UUID:
        return make_paper(
            database, db, number, snapshot_id=published, title=" ".join(["trust"] * times)
        )

    t1, t2, q, t4, p = titled(1, 6), titled(2, 5), titled(3, 4), titled(4, 3), titled(5, 2)
    put_vector(db, p, near(0))
    put_vector(db, q, near(1))
    config = legs(vector_weight=vector_weight, text_weight=text_weight)

    page = search(owner, database, "trust", setup=setup_with(retrieval=config))

    first_two = [p, q] if leader == "p" else [q, p]
    assert ids(page)[:2] == first_two
    assert ids(page) == reference_order(
        page.hits, k=RETRIEVAL.rrf_k, vector_weight=vector_weight, text_weight=text_weight
    )
    assert {paper: hit.text_rank for paper, hit in zip(ids(page), page.hits, strict=True)} == {
        t1: 1,
        t2: 2,
        q: 3,
        t4: 4,
        p: 5,
    }
    assert page.total == 5


# --- 權重 0＝沒有那條腿 ----------


def _three_kinds(
    db: TestDatabase, database: Database, published: uuid.UUID
) -> dict[str, uuid.UUID]:
    """兩條腿都有、只有向量腿、只有全文檢索腿的論文各一篇（查詢 trust）。"""
    both = make_paper(database, db, 1, snapshot_id=published, title="Trust in shared ledgers")
    vector_only = make_paper(database, db, 2, snapshot_id=published, title="Ledger adoption")
    text_only = make_paper(database, db, 3, snapshot_id=published, title="Trust and governance")
    put_vector(db, both, near(1))
    put_vector(db, vector_only, near(0))
    put_vector(db, text_only, FAR)
    return {"both": both, "vector_only": vector_only, "text_only": text_only}


def test_text_weight_zero_drops_the_text_leg_from_results_and_total(
    db: TestDatabase, database: Database, published: uuid.UUID, owner: MemberViewer
) -> None:
    papers = _three_kinds(db, database, published)
    provider = QueryVectors()

    page = search(
        owner, database, "trust", setup=setup_with(provider, retrieval=legs(text_weight="0"))
    )

    assert [(hit.paper_id, hit.vector_rank, hit.text_rank) for hit in page.hits] == [
        (papers["vector_only"], 1, None),
        (papers["both"], 2, None),
    ]
    assert page.total == 2
    assert provider.queries == ["trust"]


def test_vector_weight_zero_still_embeds_once_but_keeps_only_the_text_leg(
    db: TestDatabase, database: Database, published: uuid.UUID, owner: MemberViewer
) -> None:
    papers = _three_kinds(db, database, published)
    provider = QueryVectors()

    page = search(
        owner, database, "trust", setup=setup_with(provider, retrieval=legs(vector_weight="0"))
    )

    assert {hit.paper_id for hit in page.hits} == {papers["both"], papers["text_only"]}
    assert all(hit.vector_rank is None for hit in page.hits)
    assert sorted(hit.text_rank for hit in page.hits if hit.text_rank is not None) == [1, 2]
    assert page.total == 2
    # 呼叫流程不變：查詢照樣轉一次向量、記一筆帳。
    assert provider.queries == ["trust"]
    assert api_calls(db) == [("embed_query", "succeeded")]


def _scans_of_search_documents(connection: Connection) -> int:
    """這個交易裡 `paper_search_document` 本身與它每個索引被掃了幾次。"""
    return int(
        connection.execute(
            text(
                "SELECT pg_stat_get_xact_numscans(CAST('paper_search_document' AS regclass))"
                " + COALESCE((SELECT sum(pg_stat_get_xact_numscans(indexrelid)) FROM pg_index"
                " WHERE indrelid = CAST('paper_search_document' AS regclass)), 0)"
            )
        ).scalar_one()
    )


@pytest.mark.parametrize("text_match", list(TextMatch))
def test_text_weight_zero_never_reads_the_full_text_documents(
    db: TestDatabase,
    database: Database,
    published: uuid.UUID,
    owner: MemberViewer,
    text_match: TextMatch,
) -> None:
    _three_kinds(db, database, published)

    def run(weight: Decimal) -> tuple[int, int]:
        with database.transaction() as connection:
            # 同一條連線上前一個交易的計數可能還沒送出（還算在「這個交易」裡），所以比前後的差。
            before = _scans_of_search_documents(connection)
            matches = search_papers(
                owner,
                connection,
                model_id=MODEL,
                vector=QUERY,
                text_query="trust",
                scope=RetrievalScope.TRACKED,
                filters=PaperListFilters(),
                current_snapshot_id=None,
                leg_limit=100,
                rrf_k=60,
                max_distance=Decimal("0.8"),
                text_weight=weight,
                text_match=text_match,
            )
            return len(matches), _scans_of_search_documents(connection) - before

    with_text, without_text = run(Decimal(1)), run(Decimal(0))

    # 對照：全文檢索腿在的時候會讀 `paper_search_document`（3 篇：兩條腿合起來）。
    assert with_text[0] == 3
    assert with_text[1] >= 1
    assert without_text == (2, 0)


def test_similar_papers_ignore_the_leg_settings(
    db: TestDatabase, database: Database, published: uuid.UUID, owner: MemberViewer
) -> None:
    anchor = make_paper(database, db, 1, snapshot_id=published, title="Trust anchor")
    near_one = make_paper(database, db, 2, snapshot_id=published, title="Trust ledger")
    near_two = make_paper(database, db, 3, snapshot_id=published, title="Ledger adoption")
    put_vector(db, anchor, QUERY)
    put_vector(db, near_one, near(1))
    put_vector(db, near_two, near(3))

    expected = ids(similar(owner, database, anchor, RETRIEVAL))
    assert expected == [near_one, near_two]
    for config in (
        legs(vector_weight="0"),
        legs(vector_weight="0", text_match="any"),
        legs(text_weight="0"),
        legs(vector_weight="5", text_weight="0.001"),
    ):
        page = similar(owner, database, anchor, config)
        assert ids(page) == expected
        assert page.total == 2
        assert all(hit.text_rank is None for hit in page.hits)


# --- 全文檢索腿的比對方式 ----------


def _titled_far(
    db: TestDatabase, database: Database, published: uuid.UUID, titles: Sequence[str]
) -> list[uuid.UUID]:
    """標題照給的寫、向量都低於下限（結果只能來自全文檢索腿）。"""
    papers = []
    for number, title in enumerate(titles, start=1):
        paper = make_paper(database, db, number, snapshot_id=published, title=title)
        put_vector(db, paper, FAR)
        papers.append(paper)
    return papers


def test_any_finds_papers_matching_only_some_words_and_all_does_not(
    db: TestDatabase, database: Database, published: uuid.UUID, owner: MemberViewer
) -> None:
    full, partial, unrelated = _titled_far(
        db,
        database,
        published,
        ["Trust governance in a shared ledger", "Trust in markets", "Auction design"],
    )
    query = "trust governance ledger"

    found_all = search(owner, database, query, setup=setup_with(retrieval=legs(text_match="all")))
    found_any = search(owner, database, query, setup=setup_with(retrieval=legs(text_match="any")))

    assert ids(found_all) == [full]
    # 對到三個詞的排在只對到一個的前面（ts_rank_cd）。
    assert ids(found_any) == [full, partial]
    assert [hit.text_rank for hit in found_any.hits] == [1, 2]
    assert unrelated not in ids(found_any)
    assert found_any.total == 2


@pytest.mark.parametrize(
    ("query", "expected_any", "expected_all"),
    [
        # 單引號、反斜線、冒號、tsquery 的運算子：只當普通字（任一個詞對到就算）。
        ("trust's \\ ledgers: & | ! ( ) < > *", {"ledger"}, {"ledger"}),
        # all 的 `!` 不是「不要」（websearch 只認減號），兩個字都要出現：沒有這種論文。
        ("trust:* & !governance", {"ledger", "governance"}, set()),
        # websearch 的減號與雙引號：all 當「不要」與片語，any 不解讀（只拆詞）。
        ('-governance "shared ledgers"', {"ledger", "governance"}, {"ledger"}),
        # 前綴寫法不會變成「以 trust 開頭」：Trustee 不會被找到。
        ("trust:*", {"ledger"}, {"ledger"}),
        ("'); DROP TABLE paper; --", set(), set()),
        ("\\'\\\\'", set(), set()),
    ],
    ids=[
        "quote-backslash-operators",
        "colon-bang",
        "websearch-minus-quotes",
        "prefix",
        "sql",
        "esc",
    ],
)
def test_special_characters_are_plain_text_in_both_match_modes(
    db: TestDatabase,
    database: Database,
    published: uuid.UUID,
    owner: MemberViewer,
    query: str,
    expected_any: set[str],
    expected_all: set[str],
) -> None:
    ledger, governance, trustee = _titled_far(
        db,
        database,
        published,
        ["Trust in shared ledgers", "Governance of platforms", "Trustee duties"],
    )
    named = {"ledger": ledger, "governance": governance, "trustee": trustee}

    for mode, expected in (("any", expected_any), ("all", expected_all)):
        page = search(owner, database, query, setup=setup_with(retrieval=legs(text_match=mode)))
        assert set(ids(page)) == {named[name] for name in expected}, mode
        assert all(hit.vector_rank is None for hit in page.hits)
    # 資料表還在（查詢字沒有被當成 SQL）。
    assert search(owner, database, "trustee").total == 1


@pytest.mark.parametrize(
    "query",
    ["the of and", "區塊鏈的信任", "!!! ???", "''"],
    ids=["stopwords", "chinese", "punct", "q"],
)
def test_any_without_matching_words_gives_the_vector_leg_alone(
    db: TestDatabase,
    database: Database,
    published: uuid.UUID,
    owner: MemberViewer,
    query: str,
) -> None:
    first = make_paper(database, db, 1, snapshot_id=published, title="Trust in shared ledgers")
    second = make_paper(database, db, 2, snapshot_id=published, title="The theory of platforms")
    put_vector(db, first, near(0))
    put_vector(db, second, near(2))

    found = search(owner, database, query, setup=setup_with(retrieval=legs(text_match="any")))
    vector_alone = search(owner, database, query, setup=setup_with(retrieval=legs(text_weight="0")))

    assert ids(found) == [first, second]
    assert all(hit.text_rank is None for hit in found.hits)
    assert found.hits == vector_alone.hits
    assert found.total == vector_alone.total == 2


# --- 換人與可見範圍 ----------


@pytest.mark.parametrize(
    ("vector_weight", "text_weight"), [("0", "1"), ("1", "2")], ids=["text-only", "weighted"]
)
def test_any_and_weights_never_surface_papers_the_viewer_cannot_see(
    db: TestDatabase,
    database: Database,
    published: uuid.UUID,
    owner: MemberViewer,
    other: MemberViewer,
    vector_weight: str,
    text_weight: str,
) -> None:
    # 金絲雀：A 的私人論文、被排除的文章、範圍外（全實驗室看得到、不在 tracked）的論文，標題都有
    # canary。B 用 any 查一句只要對到一個詞就算的查詢。
    private = make_paper(
        database,
        db,
        1,
        snapshot_id=None,
        issn_l=OUTSIDE,
        origin=PaperOrigin.IMPORT,
        title=CANARY_TITLE,
    )
    put_in_library(database, owner.member_id, private)
    excluded = make_paper(
        database,
        db,
        2,
        snapshot_id=published,
        title="canary erratum notice",
        excluded_reason="erratum",
    )
    outside = make_paper(
        database,
        db,
        3,
        snapshot_id=None,
        issn_l=OUTSIDE,
        origin=PaperOrigin.EXPANSION,
        title="canary outside scope",
    )
    counted = make_paper(database, db, 4, snapshot_id=published, title="canary counted ledger")
    for paper in (private, excluded, outside, counted):
        put_vector(db, paper, near(0))
    config = legs(vector_weight=vector_weight, text_weight=text_weight, text_match="any")
    query = "canary private erratum outside ledger nothing"

    def found(viewer: MemberViewer, scope: RetrievalScope) -> set[uuid.UUID]:
        return set(
            ids(search(viewer, database, query, scope=scope, setup=setup_with(retrieval=config)))
        )

    assert found(other, RetrievalScope.TRACKED) == {counted}
    assert found(other, RetrievalScope.LAB) == {outside, counted}
    assert found(other, RetrievalScope.PERSONAL) == set()
    # 對照：A 在自己的 personal 找得到自己的私人論文；被排除的在任何人、任何範圍都不出現。
    assert found(owner, RetrievalScope.PERSONAL) == {private}
    assert found(owner, RetrievalScope.TRACKED) == {counted}
    for viewer in (owner, other):
        for scope in RetrievalScope.PERSONAL, RetrievalScope.LAB, RetrievalScope.TRACKED:
            assert excluded not in found(viewer, scope)
    page = search(
        other, database, query, scope=RetrievalScope.LAB, setup=setup_with(retrieval=config)
    )
    assert page.total == 2


def test_weights_and_any_reach_the_paper_list_scope_filters_unchanged(
    db: TestDatabase, database: Database, published: uuid.UUID, owner: MemberViewer
) -> None:
    # personal 的篩選照樣套在全文檢索腿上（filters.scope 要和 scope 同名）。
    mine = make_paper(database, db, 1, snapshot_id=published, title="Trust in ledgers")
    not_mine = make_paper(database, db, 2, snapshot_id=published, title="Trust in markets")
    put_in_library(database, owner.member_id, mine)
    for paper in (mine, not_mine):
        put_vector(db, paper, FAR)
    config = legs(vector_weight="0", text_match="any")

    page: RetrievalPage = retrieve(
        owner,
        database,
        setup_with(retrieval=config),
        query="trust markets",
        scope=RetrievalScope.PERSONAL,
        filters=PaperListFilters(scope=PaperListScope.PERSONAL),
        k=20,
    )

    assert ids(page) == [mine]
