"""向量腿同時查兩個向量（`vector_query = both`，epic-4g、ADR-0068）的查詢計畫對真的 PostgreSQL
（做法同 `test_retrieval_plan.py`）：

- `lab`、`tracked`：兩個向量各走一次那個模型的 HNSW 部分索引（索引掃描至少兩次），交易內打開
  iterative scan、`ef_search` 是每條腿的名額；每篇取比較小的距離，結果和兩個向量各自的前 N 聯集
  一樣。
- `personal`：先過濾再精確比兩個距離、取比較小的那個，不走 HNSW 索引。

向量是測試自己產生的 1,024 維單位向量（用真的模型 `@cf/qwen/qwen3-embedding-0.6b` 的索引）。
"""

import uuid
from decimal import Decimal

import pytest
from sqlalchemy import Connection, text

from radar.domain.paper_list import PaperListFilters, PaperListScope
from radar.domain.retrieval import FusedMatch, RetrievalScope
from radar.domain.viewer import MemberViewer, SystemViewer
from radar.repo.db import Database
from radar.repo.retrieval import search_papers
from radar.services.members import allow_member
from tests.database import TestDatabase
from tests.integration.test_paper_list_api import make_paper, make_snapshot, put_in_library
from tests.integration.test_retrieval import put_vector
from tests.integration.test_retrieval_plan import HNSW, QWEN, SIZE, _index_scans, database, db

__all__ = ["database", "db"]  # fixture 從 test_retrieval_plan 借來


def vector(axis: int) -> list[float]:
    """1,024 維、只有第 `axis` 維是 1 的向量（兩兩的餘弦距離剛好是 1，測試自己編的數字）。"""
    return [1.0 if index == axis else 0.0 for index in range(SIZE)]


def _search(
    connection: Connection,
    viewer: MemberViewer,
    scope: RetrievalScope,
    *,
    extra: list[float] | None,
    max_distance: Decimal = Decimal(2),
) -> list[FusedMatch]:
    connection.execute(text("SET LOCAL enable_seqscan = off"))
    connection.execute(text("SET LOCAL enable_sort = off"))
    return search_papers(
        viewer,
        connection,
        model_id=QWEN,
        vector=vector(0),
        text_query=None,
        scope=scope,
        filters=PaperListFilters(scope=PaperListScope(scope.value)),
        current_snapshot_id=None,
        leg_limit=100,
        rrf_k=60,
        max_distance=max_distance,
        extra_vector=extra,
    )


@pytest.mark.parametrize("scope", [RetrievalScope.LAB, RetrievalScope.TRACKED])
def test_both_vectors_use_the_hnsw_index_and_take_the_smaller_distance(
    db: TestDatabase, database: Database, scope: RetrievalScope
) -> None:
    published = make_snapshot(db, 1)
    papers = [make_paper(database, db, number, snapshot_id=published) for number in range(3)]
    for number, paper_id in enumerate(papers):
        put_vector(db, paper_id, vector(number), model=QWEN)
    viewer = MemberViewer(member_id=uuid.uuid4(), is_admin=False)

    with database.transaction() as connection:
        single = _search(connection, viewer, scope, extra=None, max_distance=Decimal("0.5"))
        single_scans = _index_scans(connection, HNSW)
    with database.transaction() as connection:
        matches = _search(connection, viewer, scope, extra=vector(1), max_distance=Decimal("0.5"))
        scans = _index_scans(connection, HNSW)
        settings = connection.execute(
            text("SELECT current_setting('hnsw.iterative_scan'), current_setting('hnsw.ef_search')")
        ).one()

    # 只用第一個向量時只有 papers[0] 在下限內；加上第二個向量，papers[1] 的距離取比較小的（0）也
    # 進來了，papers[2] 對兩個都太遠。
    assert [match.paper_id for match in single] == [papers[0]]
    assert {match.paper_id for match in matches} == {papers[0], papers[1]}
    assert [match.vector_rank for match in matches] == [1, 2]
    assert single_scans >= 1
    assert scans >= 2
    assert tuple(settings) == ("relaxed_order", "100")


def test_personal_scope_compares_both_vectors_exactly_without_the_index(
    db: TestDatabase, database: Database
) -> None:
    published = make_snapshot(db, 1)
    owner_id = allow_member(
        SystemViewer(), database, email="plan.both@example.com", display_name="測試"
    ).member_id
    papers = [make_paper(database, db, number, snapshot_id=published) for number in range(3)]
    for number, paper_id in enumerate(papers):
        put_vector(db, paper_id, vector(number), model=QWEN)
        put_in_library(database, owner_id, paper_id)
    viewer = MemberViewer(member_id=owner_id, is_admin=False)

    with database.transaction() as connection:
        matches = _search(
            connection,
            viewer,
            RetrievalScope.PERSONAL,
            extra=vector(1),
            max_distance=Decimal("0.5"),
        )
        scans = _index_scans(connection, HNSW)

    assert {match.paper_id for match in matches} == {papers[0], papers[1]}
    assert scans == 0
