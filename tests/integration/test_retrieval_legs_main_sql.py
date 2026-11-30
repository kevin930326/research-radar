"""預設（權重 1、1，`all`）和 origin/main 的舊 SQL 逐筆一樣（epic-4c PR B 審查 M1、ADR-0067）。

對照不是測試自己寫的排序規則，而是**同一批資料直接跑舊的 SQL**：`main_search_papers` 是
origin/main（commit c148700）`radar/repo/retrieval.py` 的 `search_papers` 組 SQL 那一段的副本
（向量腿、全文檢索腿、融合的 ORDER BY 一字不改；共用的可見、範圍、篩選條件函式這個 PR 沒有動，
直接 import）。同一個交易、同一組參數綁定跑新舊兩句，逐筆比論文 id 的順序、兩條腿的名次；再用
服務（`retrieve`）比融合後的名次與 `total`。

舊 SQL 的分數是每一項先算 `1.0 / (k ＋ 名次)`（numeric 除法，捨入到 20 位小數）再相加，所以
精確分數相同的兩組名次，捨入後可能有先後：k＝60 時 (12, 84) 與 (36, 36) 精確都是 1/48，
但舊 SQL 算出 0.02083333333333333333 < 0.02083333333333333334，(36, 36) 排前面；用精確分數的
對照會判成同分、再以較前的名次 12 先排，和舊 SQL 不同。這裡的資料刻意放進這一組，另外放一組捨入後
也真的同分、要靠「較前的名次」決定的：(5, 44) 與 (20, 20) 都是 0.02500000000000000000，(5, 44)
排前面（最前的名次 5 < 20；換成看較後的名次會反過來）。

標題、向量都是測試自己編的。
"""

import uuid
from collections.abc import Callable, Sequence
from decimal import Decimal
from fractions import Fraction

from sqlalchemy import Connection, text

from radar.domain.embeddings import PAPER_ITEM_TYPE, halfvec_literal
from radar.domain.paper_list import PaperListFilters, PaperListScope
from radar.domain.retrieval import FusedMatch, RetrievalPage, RetrievalScope
from radar.domain.viewer import MemberViewer, SystemViewer, Viewer
from radar.repo.db import Database
from radar.repo.paper_filters import _field_conditions
from radar.repo.retrieval import _ALIAS, _TEXT_CONFIG, _check_model, _scope_condition, search_papers
from radar.repo.snapshots import find_latest_published_snapshot
from radar.repo.visibility import visible_papers
from tests.database import TestDatabase
from tests.integration.test_embeddings import MODEL
from tests.integration.test_paper_list_api import make_paper
from tests.integration.test_retrieval import (
    QUERY,
    RETRIEVAL,
    database,
    db,
    owner,
    published,
    put_vector,
    search,
)

__all__ = ["database", "db", "owner", "published"]  # fixture 從 test_retrieval 借來


def main_search_papers(
    viewer: Viewer,
    connection: Connection,
    *,
    model_id: str,
    vector: Sequence[float],
    text_query: str | None,
    scope: RetrievalScope,
    filters: PaperListFilters,
    current_snapshot_id: uuid.UUID | None,
    leg_limit: int,
    rrf_k: int,
    max_distance: Decimal,
    exclude_paper_id: uuid.UUID | None = None,
) -> list[FusedMatch]:
    """origin/main（commit c148700）`radar/repo/retrieval.py` 的 `search_papers` 的副本：只拿掉參數
    檢查（新版照樣檢查），組 SQL 與讀結果的部分照抄。不要為了配合新版改這一段。"""
    size = _check_model(connection, model_id, vector)

    visible = visible_papers(viewer, alias=_ALIAS)
    scoped = _scope_condition(viewer, scope)
    fields, params = _field_conditions(filters, current_snapshot_id, alias=_ALIAS)
    where = f"{visible} AND {_ALIAS}.excluded_reason IS NULL AND {scoped}" + "".join(
        f" AND {part}" for part in fields
    )
    if exclude_paper_id is not None:
        where += f" AND {_ALIAS}.id <> :exclude_paper_id"
        params["exclude_paper_id"] = exclude_paper_id
    params |= {
        "query_vector": halfvec_literal(vector),
        "item_type": PAPER_ITEM_TYPE,
        "model_id": model_id,
        "leg_limit": leg_limit,
        "rrf_k": rrf_k,
        "max_distance": max_distance,
    }

    query_vector = f"CAST(:query_vector AS halfvec({size}))"
    distance = f"e.vector::halfvec({size}) <=> {query_vector}"
    candidates = (
        f" FROM embedding AS e JOIN paper AS {_ALIAS} ON {_ALIAS}.id = e.item_id"
        f" WHERE e.item_type = :item_type AND e.model_id = :model_id AND {where}"
    )
    if RetrievalScope(scope) is RetrievalScope.PERSONAL:
        vector_leg = (
            f"vector_pool AS MATERIALIZED (SELECT e.item_id AS paper_id,"
            f" e.vector::halfvec({size}) AS vector{candidates}),"
            f" vector_leg AS MATERIALIZED (SELECT paper_id, vector <=> {query_vector} AS distance"
            " FROM vector_pool ORDER BY distance, paper_id LIMIT :leg_limit)"
        )
    else:
        connection.execute(
            text(
                "SELECT set_config('hnsw.iterative_scan', 'relaxed_order', true),"
                " set_config('hnsw.ef_search', CAST(:ef_search AS text), true)"
            ),
            {"ef_search": max(leg_limit, 40)},
        )
        vector_leg = (
            f"vector_leg AS MATERIALIZED (SELECT e.item_id AS paper_id, {distance} AS distance"
            f"{candidates} ORDER BY {distance} LIMIT :leg_limit)"
        )
    ranked = [
        vector_leg,
        "vector_ranked AS (SELECT paper_id,"
        " row_number() OVER (ORDER BY distance, paper_id) AS rank"
        " FROM vector_leg WHERE distance <= :max_distance)",
    ]
    if text_query is None:
        fused = (
            "SELECT v.paper_id, v.rank AS vector_rank, NULL::bigint AS text_rank"
            " FROM vector_ranked AS v ORDER BY v.rank"
        )
    else:
        params["text_query"] = text_query
        ranked += [
            f"text_query AS (SELECT websearch_to_tsquery('{_TEXT_CONFIG}', :text_query) AS q)",
            "text_leg AS MATERIALIZED (SELECT d.paper_id,"
            " ts_rank_cd(d.document, text_query.q) AS score"
            f" FROM paper_search_document AS d JOIN paper AS {_ALIAS} ON {_ALIAS}.id = d.paper_id"
            f" CROSS JOIN text_query WHERE d.document @@ text_query.q AND {where}"
            " ORDER BY score DESC, d.paper_id LIMIT :leg_limit)",
            "text_ranked AS (SELECT paper_id,"
            " row_number() OVER (ORDER BY score DESC, paper_id) AS rank FROM text_leg)",
        ]
        fused = (
            "SELECT COALESCE(v.paper_id, t.paper_id) AS paper_id, v.rank AS vector_rank,"
            " t.rank AS text_rank"
            " FROM vector_ranked AS v FULL OUTER JOIN text_ranked AS t ON t.paper_id = v.paper_id"
            " ORDER BY COALESCE(1.0 / (:rrf_k + v.rank), 0) + COALESCE(1.0 / (:rrf_k + t.rank), 0)"
            " DESC, LEAST(v.rank, t.rank), COALESCE(v.paper_id, t.paper_id)"
        )
    rows = connection.execute(text(f"WITH {', '.join(ranked)} {fused}"), params).all()
    return [
        FusedMatch(
            paper_id=uuid.UUID(str(paper_id)),
            vector_rank=None if vector_rank is None else int(vector_rank),
            text_rank=None if text_rank is None else int(text_rank),
        )
        for paper_id, vector_rank, text_rank in rows
    ]


def new_and_main(
    viewer: Viewer, database: Database, query: str, *, scope: RetrievalScope
) -> tuple[list[FusedMatch], list[FusedMatch]]:
    """同一個交易、同一組參數（和服務送給 repo 的一樣：`RETRIEVAL` 的設定、假 provider 的查詢向量、
    已發佈的快照）跑新版 `search_papers`（不傳三個新參數＝預設）與舊 SQL。"""
    with database.transaction() as connection:
        snapshot = find_latest_published_snapshot(SystemViewer(), connection)

        def run(search_function: Callable[..., list[FusedMatch]]) -> list[FusedMatch]:
            return search_function(
                viewer,
                connection,
                model_id=MODEL,
                vector=QUERY,
                text_query=query,
                scope=scope,
                filters=PaperListFilters(scope=PaperListScope(scope)),
                current_snapshot_id=None if snapshot is None else snapshot.id,
                leg_limit=RETRIEVAL.leg_limit,
                rrf_k=RETRIEVAL.rrf_k,
                max_distance=RETRIEVAL.vector_max_distance,
            )

        main = run(main_search_papers)
        new = run(search_papers)
    return new, main


def page_rows(page: RetrievalPage) -> list[tuple[uuid.UUID, int, int | None, int | None]]:
    return [(hit.paper_id, hit.rank, hit.vector_rank, hit.text_rank) for hit in page.hits]


def main_rows(main: Sequence[FusedMatch]) -> list[tuple[uuid.UUID, int, int | None, int | None]]:
    """舊 SQL 的結果換成服務的樣子：融合後的名次就是第幾筆（1 起）。"""
    return [
        (match.paper_id, number, match.vector_rank, match.text_rank)
        for number, match in enumerate(main, start=1)
    ]


def assert_same_as_main(
    viewer: Viewer,
    database: Database,
    query: str,
    page: RetrievalPage,
    *,
    scope: RetrievalScope = RetrievalScope.TRACKED,
) -> list[FusedMatch]:
    """新版 repo 與舊 SQL 逐筆一樣；服務的這一頁（要是整份結果）的名次與 `total` 也和舊 SQL
    一樣。"""
    new, main = new_and_main(viewer, database, query, scope=scope)
    assert new == main
    assert page_rows(page) == main_rows(main)
    assert page.total == len(main)
    return main


# 向量腿的名次靠第二維的大小決定（越小越像查詢向量 `QUERY`）；0.01 的間隔在 halfvec 裡分得開，
# 最大的相似度下限換算仍遠高於 0.2。
def _vector_at(rank: int) -> tuple[float, ...]:
    return (1.0, 0.01 * rank, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0)


def test_default_legs_match_main_sql_even_where_rounding_breaks_an_exact_tie(
    db: TestDatabase, database: Database, published: uuid.UUID, owner: MemberViewer
) -> None:
    # 86 篇標題都是 trust（全文檢索的分數一樣，全文腿的名次＝論文 id 的順序）；id 最大的那篇沒有
    # 向量（只在全文腿）。其餘 85 篇的向量腿名次＝全文腿名次，只有第 12 與第 84、第 5 與第 44
    # 互換，做出 (12, 84)、(84, 12) 與 (36, 36) 三篇精確同分（捨入後不同分），以及 (5, 44)、
    # (44, 5) 與 (20, 20) 三篇精確同分（捨入後也同分）。另一篇標題沒有 trust、向量排最後（只在
    # 向量腿）。
    text_papers = sorted(
        make_paper(database, db, number, snapshot_id=published, title="trust")
        for number in range(1, 87)
    )
    vector_only = make_paper(database, db, 87, snapshot_id=published, title="Ledger adoption")
    both = text_papers[:-1]  # id 最大的那篇（只在全文腿）不放向量
    swap = {12: 84, 84: 12, 5: 44, 44: 5}
    for text_rank, paper in enumerate(both, start=1):
        put_vector(db, paper, _vector_at(swap.get(text_rank, text_rank)))
    put_vector(db, vector_only, _vector_at(len(both) + 1))

    page = search(owner, database, "trust")
    main = assert_same_as_main(owner, database, "trust", page)

    assert page.total == 87
    by_ranks = {(match.vector_rank, match.text_rank): match.paper_id for match in main}
    assert by_ranks[(None, 86)] == text_papers[-1]
    assert by_ranks[(86, None)] == vector_only
    # 資料真的踩到捨入邊界：三篇的精確分數相同，舊 SQL 卻把 (36, 36) 排在兩篇 (12, 84) 前面；
    # 用精確分數（同分時較前的名次優先）的對照會把 (12, 84)、(84, 12) 排前面，和舊 SQL 不同。
    k = RETRIEVAL.rrf_k
    assert Fraction(1, k + 12) + Fraction(1, k + 84) == Fraction(2, k + 36)
    order = [match.paper_id for match in main]
    tied = order.index(by_ranks[(36, 36)])
    # 兩篇 (12, 84)、(84, 12) 在舊 SQL 裡捨入後也同分：最前的名次都是 12，再依論文 id。
    assert order[tied + 1 : tied + 3] == sorted([by_ranks[(12, 84)], by_ranks[(84, 12)]])
    # 捨入後真的同分的一組：(5, 44)、(44, 5) 排在 (20, 20) 緊前面（最前的名次 5 < 20），兩篇之間
    # 依論文 id。
    assert Fraction(1, k + 5) + Fraction(1, k + 44) == Fraction(2, k + 20)
    diagonal = order.index(by_ranks[(20, 20)])
    assert order[diagonal - 2 : diagonal] == sorted([by_ranks[(5, 44)], by_ranks[(44, 5)]])
