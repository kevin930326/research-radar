"""兩條腿的權重與全文檢索腿的比對方式（epic-4c PR B、ADR-0067）對真的 PostgreSQL：經
`services/retrieval.retrieve`（和 `test_retrieval.py` 同一套假資料與假 provider）。

- 預設（權重 1、1，`all`）和原本的融合逐筆一樣：同一批資料直接跑 origin/main 的舊 SQL 對照
  （`test_retrieval_legs_main_sql.py`，捨入邊界的資料也在那裡），順序、名次、`total` 都一樣。
- 權重改變順序，而且和「Σ 權重 × 1 ÷ (k ＋ 名次)」的對照一致（含小數權重）。
- 權重 0＝沒有那條腿：論文不進結果、不算 `total`、名次是 None；`text_weight=0` 時全文檢索資料
  一次都沒讀（交易內的掃描次數是 0）；`vector_weight=0` 時查詢照樣轉一次向量，但 `embedding` 一次
  都沒讀、交易裡沒有打開 iterative scan，只跑全文腿時照 `ts_rank_cd` 由高到低排。
- `search_papers` 的權重與比對方式不合法（範圍外、不是 `Decimal`、NaN、無限大、兩個都 0、
  `text_match` 不是 `TextMatch`）一律丟 `ValueError`，丟錯前除了查模型維度沒有送出別的 SQL。
- 找相似論文不看權重與比對方式（`vector_weight=0` 也不會變成空結果）：每一組的名次、兩條腿的
  名次、`total` 都和預設逐筆一樣。
- `any`：只對到部分字的論文也找得到（`all` 找不到）；查詢裡的引號、反斜線、冒號、tsquery 運算子、
  websearch 的減號與雙引號都只當普通字，不丟錯；沒有任何詞對得到時全文檢索腿沒有結果，結果等於只用
  向量腿。詞根本身含特殊字元或非拉丁文字時，經 repo 同一段轉換後每個詞根仍是一個查詢詞。
- 中文查詢：english 設定把一串連續的中文字當成一個詞根，只對得到標題或摘要裡有同一串中文（前後
  有空白或標點隔開）的論文；全英文的論文對不到，結果等於只用向量腿。中英夾雜時 `all` 要兩種
  詞根都有，`any` 對到其中一個就算；只跑全文腿、查詢只有停用詞時是空頁、不丟錯。
- 換人與可見範圍：`any` 與權重下，看不到的論文（別人私人的、被排除的、不在範圍的）不會從全文檢索腿
  冒出來；示範站（`PublicViewer`、`demo`）在融合、只向量、只全文三種下都不出現沒有示範資格的論文。
- 清單的欄位篩選（年份）在兩條腿、各種權重與 `any` 下照樣套用。

向量、標題、email 都是測試自己編的。
"""

import re
import uuid
from collections.abc import Sequence
from decimal import Decimal
from fractions import Fraction
from typing import Any

import pytest
from sqlalchemy import Connection, event, text

from radar.domain.paper_list import PaperListFilters, PaperListScope
from radar.domain.papers import PaperOrigin
from radar.domain.retrieval import (
    RetrievalConfig,
    RetrievalHit,
    RetrievalPage,
    RetrievalScope,
    TextMatch,
)
from radar.domain.viewer import MemberViewer, PublicViewer
from radar.repo.db import Database
from radar.repo.retrieval import _TEXT_CONFIG, _TEXT_QUERIES, search_papers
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
from tests.integration.test_retrieval_legs_main_sql import assert_same_as_main
from tests.llm_support import execute

__all__ = ["database", "db", "other", "owner", "published"]  # fixture 從 test_retrieval 借來


def legs(**update: str) -> RetrievalConfig:
    """`RETRIEVAL` 換掉權重或比對方式（照設定檔的寫法給字串，整份重新驗）。"""
    return RetrievalConfig.model_validate(RETRIEVAL.model_dump() | update)


def reference_order(
    hits: Sequence[RetrievalHit], *, k: int, vector_weight: str = "1", text_weight: str = "1"
) -> list[uuid.UUID]:
    """融合規則的獨立對照：分數＝Σ 權重 × 1 ÷ (k ＋ 名次)（精確分數），由高到低；同分時兩條腿裡較前
    的名次優先，再依論文 id。

    SQL 是每一項先做 numeric 除法（捨入到 20 位小數）再相加，精確同分的兩組名次捨入後可能有先後
    （例如 k＝60 的 (12, 84) 與 (36, 36)），這個對照在那裡會判錯。所以「預設和原本一樣」改用
    舊 SQL 對照（`test_retrieval_legs_main_sql.py`）；這個函式只用在分數差遠大於捨入誤差的資料。"""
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
    # 同一批資料直接跑 origin/main 的舊 SQL：逐筆一樣（審查 M1）。
    assert_same_as_main(owner, database, "trust", page)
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

    expected = similar(owner, database, anchor, RETRIEVAL)
    assert ids(expected) == [near_one, near_two]
    # 預設的每一筆寫死（審查 M5）：融合後的名次、向量腿的名次、全文檢索腿沒有名次。
    assert expected.hits == (
        RetrievalHit(paper_id=near_one, rank=1, vector_rank=1, text_rank=None),
        RetrievalHit(paper_id=near_two, rank=2, vector_rank=2, text_rank=None),
    )
    assert expected.total == 2
    for config in (
        legs(vector_weight="0"),
        legs(vector_weight="0", text_match="any"),
        legs(text_weight="0"),
        legs(vector_weight="5", text_weight="0.001"),
    ):
        page = similar(owner, database, anchor, config)
        assert ids(page) == ids(expected)
        assert page.hits == expected.hits
        assert page.total == expected.total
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


# --- 審查 M2：中文查詢在全文檢索腿的實際行為 ----------

# 合成的中文詞（不是真實的論文用語）。english 設定把一串連續的中文字當成一個詞根，不拆字、不 stem。
SYNTHETIC_CHINESE = "合成詞甲乙"


@pytest.mark.parametrize("text_match", list(TextMatch))
def test_chinese_query_matches_only_papers_with_the_same_chinese_run(
    db: TestDatabase,
    database: Database,
    published: uuid.UUID,
    owner: MemberViewer,
    text_match: TextMatch,
) -> None:
    # 全英文的論文：中文查詢在全文檢索腿對不到，只能從向量腿來。
    english = make_paper(database, db, 1, snapshot_id=published, title="Trust in shared ledgers")
    put_vector(db, english, near(0))
    found_english_only = search(
        owner, database, SYNTHETIC_CHINESE, setup=setup_with(retrieval=legs(text_match=text_match))
    )
    vector_alone = search(
        owner, database, SYNTHETIC_CHINESE, setup=setup_with(retrieval=legs(text_weight="0"))
    )
    assert found_english_only.hits == vector_alone.hits
    assert [(hit.paper_id, hit.vector_rank, hit.text_rank) for hit in found_english_only.hits] == [
        (english, 1, None)
    ]

    # 標題裡有同一串中文（前後有空白或標點）的合成論文：全文檢索腿對得到（向量低於下限，結果只能
    # 來自全文檢索腿）。中文接著別的字（沒有隔開）是另一個詞根，對不到。
    same_run = make_paper(
        database, db, 2, snapshot_id=published, title=f"Synthetic {SYNTHETIC_CHINESE} study"
    )
    punctuated = make_paper(
        database, db, 3, snapshot_id=published, title=f"合成標題：{SYNTHETIC_CHINESE}。"
    )
    glued = make_paper(
        database, db, 4, snapshot_id=published, title=f"Synthetic {SYNTHETIC_CHINESE}研究"
    )
    for paper in (same_run, punctuated, glued):
        put_vector(db, paper, FAR)

    page = search(
        owner, database, SYNTHETIC_CHINESE, setup=setup_with(retrieval=legs(text_match=text_match))
    )

    text_hits = {hit.paper_id: hit.text_rank for hit in page.hits if hit.text_rank is not None}
    assert set(text_hits) == {same_run, punctuated}
    assert sorted(text_hits.values()) == [1, 2]
    assert english in ids(page)
    assert glued not in ids(page)
    assert page.total == 3


# --- 審查 M3：詞根本身含特殊字元時的往返 ----------

# 用 `array_to_tsvector` 直接造的詞根（`to_tsvector` 通常會把這些字元丟掉，所以要另外造）：
# 單引號、反斜線、冒號（像權重或前綴的寫法）、星號、tsquery 的運算子、空白、非拉丁文字。
ODD_LEXEMES = (
    "it's",
    "back\\slash",
    "'",
    "''",
    "\\",
    "\\'",
    "a:b",
    "ab:1",
    "x:A",
    "x:*",
    "x:*A",
    "*",
    "&",
    "|",
    "!",
    "(",
    ")",
    "<",
    ">",
    "<->",
    "a & b",
    "a | b",
    "c <-> d",
    "!x",
    "(y)",
    "two words",
    "信任",
    "доверие",
    SYNTHETIC_CHINESE,
)


def _any_tsquery_from_lexemes() -> str:
    """repo 的 `any` 轉換那一段 SQL（從 `radar/repo/retrieval.py` 取，不另寫一份），只把輸入從
    `to_tsvector('english', :text_query)` 換成參數給的詞根陣列 `:lexemes`。"""
    fragment = _TEXT_QUERIES[TextMatch.ANY]
    source = f"to_tsvector('{_TEXT_CONFIG}', :text_query)"
    assert fragment.count(source) == 1
    return fragment.replace(source, "array_to_tsvector(CAST(:lexemes AS text[]))")


def _parts(lexeme: str) -> list[str]:
    """詞根被拆開時會變成的字（只留英數與文字）。"""
    return [part for part in re.split(r"\W+", lexeme) if part and part != lexeme]


def test_lexemes_with_special_characters_stay_one_query_term_each(database: Database) -> None:
    converted = _any_tsquery_from_lexemes()
    matches = (
        "SELECT CAST(q AS text), numnode(q),"
        " array_to_tsvector(CAST(:same AS text[])) @@ q,"
        " array_to_tsvector(CAST(:others AS text[])) @@ q"
        f" FROM (SELECT {converted} AS q) AS converted"
    )
    with database.transaction() as connection:
        # 一個一個轉：每個詞根都是剛好一個查詢詞（numnode 1），只對得到自己；加長的字（前綴比對）、
        # 拆開的字、其他詞根都對不到。
        for lexeme in ODD_LEXEMES:
            others = [lexeme + "zz", *_parts(lexeme), *(o for o in ODD_LEXEMES if o != lexeme)]
            query, nodes, same, other = connection.execute(
                text(matches), {"lexemes": [lexeme], "same": [lexeme], "others": others}
            ).one()
            assert (nodes, same, other) == (1, True, False), (lexeme, query)
        # 全部一起轉：n 個詞根以 n－1 個 OR 接起來（2n－1 個節點），每一個都對得到；加長的字、
        # 拆開的字都對不到。
        near_misses = sorted(
            {lexeme + "zz" for lexeme in ODD_LEXEMES}
            | {part for lexeme in ODD_LEXEMES for part in _parts(lexeme)}
        )
        assert not set(near_misses) & set(ODD_LEXEMES)
        query, nodes, same, other = connection.execute(
            text(matches),
            {"lexemes": list(ODD_LEXEMES), "same": [ODD_LEXEMES[0]], "others": near_misses},
        ).one()
        assert (nodes, same, other) == (2 * len(ODD_LEXEMES) - 1, True, False), query
        for lexeme in ODD_LEXEMES:
            assert connection.execute(
                text(
                    "SELECT array_to_tsvector(ARRAY[CAST(:lexeme AS text)])"
                    f" @@ (SELECT {converted})"
                ),
                {"lexemes": list(ODD_LEXEMES), "lexeme": lexeme},
            ).scalar_one(), lexeme


# --- 審查 M4：示範站的範圍外論文 ----------


@pytest.mark.parametrize(
    ("vector_weight", "text_weight", "text_match"),
    [("1", "1", "any"), ("1", "1", "all"), ("1", "0", "any"), ("0", "1", "any")],
    ids=["fused-any", "fused-all", "vector-only", "text-only"],
)
def test_public_viewer_demo_scope_never_shows_papers_without_demo_eligibility(
    db: TestDatabase,
    database: Database,
    published: uuid.UUID,
    vector_weight: str,
    text_weight: str,
    text_match: str,
) -> None:
    # 兩篇示範站可用的論文，兩篇不可用（沒有示範資格、有資格但沒有摘要）；四篇的標題都對得到查詢、
    # 向量都在下限之上，不可用的兩篇還比較像查詢（兩條腿都排在前面）。
    def paper(
        number: int, title: str, vector: Sequence[float], *, abstract: bool = True
    ) -> uuid.UUID:
        made = make_paper(
            database, db, number, snapshot_id=published, title=title, abstract=abstract
        )
        put_vector(db, made, vector)
        return made

    shown = [
        paper(1, "Synthetic ledger study", near(2)),
        paper(2, "Synthetic ledger review", near(3)),
    ]
    not_eligible = paper(3, "Synthetic ledger ledger ledger", QUERY)
    no_abstract = paper(4, "Synthetic ledger ledger notes", near(1), abstract=False)
    execute(db, "UPDATE paper SET demo_eligible = true WHERE id = ANY(%s)", [*shown, no_abstract])
    config = legs(vector_weight=vector_weight, text_weight=text_weight, text_match=text_match)
    public = PublicViewer()

    page = search(
        public,
        database,
        "synthetic ledger",
        scope=RetrievalScope.DEMO,
        setup=setup_with(retrieval=config),
    )

    assert set(ids(page)) == set(shown)
    assert page.total == 2
    assert not_eligible not in ids(page)
    assert no_abstract not in ids(page)
    # 對照：同一位訪客用 tracked 看得到四篇（兩篇不可用的真的對得到查詢）。
    tracked = search(public, database, "synthetic ledger", setup=setup_with(retrieval=config))
    assert set(ids(tracked)) == {*shown, not_eligible, no_abstract}
    assert tracked.total == 4


# --- 審查 M6：清單的欄位篩選 ----------


@pytest.mark.parametrize(
    ("vector_weight", "text_weight", "text_match"),
    [("1", "1", "any"), ("0", "1", "any"), ("1", "2", "any"), ("1", "0", "all")],
    ids=["fused-any", "text-only", "weighted", "vector-only"],
)
def test_year_filter_applies_to_both_legs_under_weights_and_any(
    db: TestDatabase,
    database: Database,
    published: uuid.UUID,
    owner: MemberViewer,
    vector_weight: str,
    text_weight: str,
    text_match: str,
) -> None:
    # 兩篇都在 tracked、都對得到 any 的查詢、向量都在下限之上；只差出版年。2020 那篇兩條腿都排第 1。
    kept = make_paper(database, db, 1, snapshot_id=published, year=2021, title="Trust in ledgers")
    dropped = make_paper(
        database, db, 2, snapshot_id=published, year=2020, title="Trust in markets"
    )
    put_vector(db, kept, near(2))
    put_vector(db, dropped, near(0))
    config = legs(vector_weight=vector_weight, text_weight=text_weight, text_match=text_match)

    def run(filters: PaperListFilters) -> RetrievalPage:
        return search(
            owner, database, "trust markets", filters=filters, setup=setup_with(retrieval=config)
        )

    unfiltered = run(PaperListFilters())
    assert set(ids(unfiltered)) == {kept, dropped}
    assert unfiltered.total == 2

    filtered = run(PaperListFilters(years=(2021,)))
    assert ids(filtered) == [kept]
    assert filtered.total == 1
    (hit,) = filtered.hits
    assert (hit.vector_rank is None, hit.text_rank is None) == (
        vector_weight == "0",
        text_weight == "0",
    )


# --- Gemini 審查（PR186-c33006e）：向量腿不跑、只全文的順序、參數防呆、中英夾雜 ----------


def _scans_of_embeddings(connection: Connection) -> int:
    """這個交易裡 `embedding` 本身與它每個索引（含 HNSW）被掃了幾次。"""
    return int(
        connection.execute(
            text(
                "SELECT pg_stat_get_xact_numscans(CAST('embedding' AS regclass))"
                " + COALESCE((SELECT sum(pg_stat_get_xact_numscans(indexrelid)) FROM pg_index"
                " WHERE indrelid = CAST('embedding' AS regclass)), 0)"
            )
        ).scalar_one()
    )


@pytest.mark.parametrize("text_match", list(TextMatch))
def test_vector_weight_zero_never_reads_the_embeddings(
    db: TestDatabase,
    database: Database,
    published: uuid.UUID,
    owner: MemberViewer,
    text_match: TextMatch,
) -> None:
    _three_kinds(db, database, published)

    def run(weight: Decimal) -> tuple[int, int, str | None]:
        with database.transaction() as connection:
            # 和 `test_text_weight_zero_never_reads_the_full_text_documents` 一樣比同一交易前後的差
            # （同一條連線上前一個交易的計數可能還算在「這個交易」裡）。
            before = _scans_of_embeddings(connection)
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
                vector_weight=weight,
                text_match=text_match,
            )
            scans = _scans_of_embeddings(connection) - before
            # 向量腿的 CTE 一組好就會在交易裡打開 iterative scan：沒組就不會有這個設定。
            iterative = connection.execute(
                text("SELECT current_setting('hnsw.iterative_scan', true)")
            ).scalar_one()
            return len(matches), scans, iterative

    with_vector, without_vector = run(Decimal(1)), run(Decimal(0))

    # 對照：向量腿在的時候會讀 `embedding`（3 篇：兩條腿合起來）、交易裡打開了 iterative scan。
    assert with_vector[0] == 3
    assert with_vector[1] >= 1
    assert with_vector[2] == "relaxed_order"
    assert without_vector[:2] == (2, 0)
    assert without_vector[2] != "relaxed_order"


def test_text_leg_alone_keeps_the_ts_rank_order(
    db: TestDatabase, database: Database, published: uuid.UUID, owner: MemberViewer
) -> None:
    # 兩篇先建好，再把 id 比較小的那篇改成只有一次 trust、比較大的改成三次：全文腿的名次和 id 的
    # 順序相反（照 id 排或排反都會被抓到）。另一篇只有向量（標題沒有 trust、向量最像查詢）。
    first = make_paper(database, db, 1, snapshot_id=published, title="Placeholder one")
    second = make_paper(database, db, 2, snapshot_id=published, title="Placeholder two")
    weaker, stronger = sorted([first, second])
    execute(db, "UPDATE paper SET title = %s WHERE id = %s", "Trust", weaker)
    execute(db, "UPDATE paper SET title = %s WHERE id = %s", "Trust trust trust", stronger)
    vector_only = make_paper(database, db, 3, snapshot_id=published, title="Ledger adoption")
    put_vector(db, vector_only, QUERY)
    for paper in (weaker, stronger):
        put_vector(db, paper, near(1))
    # 前提：兩篇的 ts_rank_cd 分數明確有高低（不是同分靠 id 決定）。
    scores = dict(
        execute(
            db,
            "SELECT paper_id, ts_rank_cd(document, websearch_to_tsquery('english', 'trust'))"
            " FROM paper_search_document WHERE paper_id = ANY(%s)",
            [weaker, stronger],
        )
    )
    assert scores[stronger] > scores[weaker] > 0

    for mode in TextMatch:
        page = search(
            owner,
            database,
            "trust",
            setup=setup_with(retrieval=legs(vector_weight="0", text_match=mode)),
        )
        assert [(hit.paper_id, hit.rank, hit.vector_rank, hit.text_rank) for hit in page.hits] == [
            (stronger, 1, None, 1),
            (weaker, 2, None, 2),
        ], mode
        assert page.total == 2, mode


@pytest.mark.parametrize(
    "overrides",
    [
        {"vector_weight": Decimal(-1)},
        {"text_weight": Decimal("-0.001")},
        {"vector_weight": Decimal("10.001")},
        {"text_weight": Decimal(11)},
        {"vector_weight": 1.5},
        {"text_weight": 1},
        {"vector_weight": Decimal("NaN")},
        {"text_weight": Decimal("sNaN")},
        {"vector_weight": Decimal("Infinity")},
        {"text_weight": Decimal("-Infinity")},
        {"vector_weight": Decimal(0), "text_weight": Decimal(0)},
        {"text_match": "any"},
    ],
    ids=[
        "negative",
        "negative-small",
        "over-10",
        "over-10-int",
        "float",
        "int",
        "nan",
        "snan",
        "infinity",
        "minus-infinity",
        "both-zero",
        "text-match-str",
    ],
)
def test_search_papers_rejects_bad_leg_settings_before_any_retrieval_sql(
    database: Database, owner: MemberViewer, overrides: dict[str, Any]
) -> None:
    statements: list[str] = []

    def run(**settings: Any) -> list[str]:
        statements.clear()

        def record(*args: Any) -> None:
            statements.append(str(args[2]))

        with database.transaction() as connection:
            event.listen(connection, "before_cursor_execute", record)
            try:
                search_papers(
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
                    **settings,
                )
            finally:
                event.remove(connection, "before_cursor_execute", record)
        return list(statements)

    # 對照：合法的設定會跑到設定 HNSW 與主查詢（證明記錄得到 search_papers 送出的每一句）。
    valid = run()
    assert len(valid) >= 3
    assert any(statement.startswith("WITH ") for statement in valid)

    with pytest.raises(ValueError, match=r"vector_weight|text_weight|text_match"):
        run(**overrides)
    # 丟錯之前送出的只有 `_check_model` 查模型維度的那一句（現有順序：它在參數檢查之前；之後把
    # 參數檢查移到前面、一句都不送也成立）；沒有設定 HNSW、沒有主查詢。
    assert all(
        statement.startswith("SELECT dimensions FROM embedding_model") for statement in statements
    )
    assert not any("set_config" in statement for statement in statements)
    assert not any(statement.startswith("WITH ") for statement in statements)


# 中英夾雜的查詢：合成中文詞＋英文字（english 設定拆成兩個詞根）。
MIXED_QUERY = f"{SYNTHETIC_CHINESE} trust"


def test_mixed_chinese_and_english_query_differs_between_all_and_any(
    db: TestDatabase, database: Database, published: uuid.UUID, owner: MemberViewer
) -> None:
    both, english_only, chinese_only, unrelated = _titled_far(
        db,
        database,
        published,
        [
            f"Synthetic {SYNTHETIC_CHINESE} trust study",
            "Trust in shared ledgers",
            f"合成標題：{SYNTHETIC_CHINESE}。",
            "Auction design",
        ],
    )

    found_all = search(
        owner, database, MIXED_QUERY, setup=setup_with(retrieval=legs(text_match="all"))
    )
    found_any = search(
        owner, database, MIXED_QUERY, setup=setup_with(retrieval=legs(text_match="any"))
    )

    # all：兩個詞根都要有，只有中英都有的那篇；純英文、純中文的都對不到。
    assert [(hit.paper_id, hit.vector_rank, hit.text_rank) for hit in found_all.hits] == [
        (both, None, 1)
    ]
    assert found_all.total == 1
    # any：任一個詞根對到就算；兩個都對到的排第一，純英文與純中文的也找得到。
    assert ids(found_any)[0] == both
    assert set(ids(found_any)) == {both, english_only, chinese_only}
    assert [hit.text_rank for hit in found_any.hits] == [1, 2, 3]
    assert unrelated not in ids(found_any)
    assert found_any.total == 3


@pytest.mark.parametrize("text_match", list(TextMatch))
def test_text_leg_alone_with_only_stopwords_gives_an_empty_page(
    db: TestDatabase,
    database: Database,
    published: uuid.UUID,
    owner: MemberViewer,
    text_match: TextMatch,
) -> None:
    # 兩篇的向量都很像查詢、標題也有這些停用詞：只跑全文腿時仍然一篇都沒有，不丟錯。
    first = make_paper(database, db, 1, snapshot_id=published, title="The theory of and platforms")
    second = make_paper(database, db, 2, snapshot_id=published, title="Of the and markets")
    put_vector(db, first, near(0))
    put_vector(db, second, near(1))

    page = search(
        owner,
        database,
        "the of and",
        setup=setup_with(retrieval=legs(vector_weight="0", text_match=text_match)),
    )

    assert page.hits == ()
    assert page.total == 0
    # 對照：向量腿在的時候兩篇都在（空頁不是因為資料沒建好）。
    fused = search(
        owner, database, "the of and", setup=setup_with(retrieval=legs(text_match=text_match))
    )
    assert set(ids(fused)) == {first, second}


def test_without_query_text_vector_weight_zero_still_uses_the_vector_leg(
    db: TestDatabase, database: Database, published: uuid.UUID, owner: MemberViewer
) -> None:
    """沒有查詢文字（找相似論文那條路）時一定用向量腿、不看權重：直接呼叫 `search_papers` 帶
    `vector_weight=0`，結果和預設權重逐筆一樣（不會兩條腿都不跑）。"""
    anchor = make_paper(database, db, 1, snapshot_id=published, title="Trust anchor")
    near_one = make_paper(database, db, 2, snapshot_id=published, title="Trust ledger")
    near_two = make_paper(database, db, 3, snapshot_id=published, title="Ledger adoption")
    put_vector(db, anchor, QUERY)
    put_vector(db, near_one, near(1))
    put_vector(db, near_two, near(3))

    def run(**settings: Any) -> list[tuple[uuid.UUID, int | None, int | None]]:
        with database.transaction() as connection:
            matches = search_papers(
                owner,
                connection,
                model_id=MODEL,
                vector=QUERY,
                text_query=None,
                scope=RetrievalScope.TRACKED,
                filters=PaperListFilters(),
                current_snapshot_id=None,
                leg_limit=100,
                rrf_k=60,
                max_distance=Decimal("0.8"),
                exclude_paper_id=anchor,
                **settings,
            )
        return [(match.paper_id, match.vector_rank, match.text_rank) for match in matches]

    expected = [(near_one, 1, None), (near_two, 2, None)]
    assert run() == expected
    for text_match in TextMatch:
        assert run(vector_weight=Decimal(0), text_match=text_match) == expected
        assert run(vector_weight=Decimal(0), text_weight=Decimal(5)) == expected
