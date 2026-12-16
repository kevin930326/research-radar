"""計數方塊的合併查詢（`repo/stats.list_cube_label_counts`、ADR-0081）對真的 PostgreSQL。

- 三份結果和 `list_cube_key_counts`、`list_cube_topic_pair_counts`、`list_cube_pending_counts`
  逐列相同（含排序），每一種讀者都一樣；不算數的論文就算有分類也不進來。
  「只有在文獻庫才看得到的算數論文」造不出來：算數的論文一定在範圍內，資料庫的
  `ck_paper_in_scope_implies_lab_visible` 規定範圍內的一定全實驗室看得到。所以改測「成員文獻庫裡、
  別人看不到的論文」：本人與別人的計數都不含它。
- `GET /api/v1/cube` 的回應和用原本那幾個函式組出來的逐位元相同。
- 同一個交易：讀計數的途中剛好發佈新的快照，這次回應的快照編號與每一種計數都還是舊的，
  下一次才是新的。
- 沒有任何東西被存起來：成員修正分類之後，下一次讀就是新的數字；回應不准瀏覽器存。
"""

import uuid
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from typing import Any

import pytest
from sqlalchemy import Engine, event, text

from radar.domain.contracts import CubeDim, CubeResponse, SnapshotRef
from radar.domain.cube import build_cube_rows
from radar.domain.taxonomy import TaxonomyField
from radar.domain.viewer import MemberViewer, PublicViewer, SystemViewer, Viewer
from radar.repo.db import Database
from radar.repo.snapshots import find_latest_published_snapshot
from radar.repo.stats import (
    list_cube_counts,
    list_cube_key_counts,
    list_cube_label_counts,
    list_cube_pending_counts,
    list_cube_topic_pair_counts,
)
from radar.repo.visibility import visible_papers
from radar.services.cube import get_cube
from tests.database import TestDatabase, migrate
from tests.demo_export_support import ISR, PaperSpec, demo_setup, publish_snapshots, seed_papers
from tests.integration.test_cube_api import _client, _cube
from tests.integration.test_effective_views import fix, insert_classification
from tests.llm_support import create_hidden_paper, execute

SYSTEM = SystemViewer()
OTHERS = MemberViewer(member_id=uuid.UUID("018f0000-0000-7000-8000-0000000000b2"), is_admin=False)

SPECS = [
    PaperSpec("three_topics", 1, year=2023, topics=("ea", "e_z", "erp"), methods=("b_a", "ba")),
    PaperSpec("two_topics", 2, year=2023, topics=("erp", "e_z")),
    PaperSpec("unclassified_only", 3, year=2023, topics=("unclassified",)),
    PaperSpec("unclassified_and_more", 4, year=2023, topics=("erp", "unclassified")),
    PaperSpec("classification_failed", 5, year=2023, classification_failed=True),
    PaperSpec("no_classification", 6, year=2023, topics=None),
    PaperSpec("topics_empty", 7, issn_l=ISR, year=2023, topics=()),
    PaperSpec("no_method", 8, issn_l=ISR, year=2022, methods=(), abstract=False),
    PaperSpec("topic_fixed", 9, issn_l=ISR, year=2022, human_topics=("ea", "erp")),
    PaperSpec("method_fixed_to_none", 10, issn_l=ISR, year=2022, human_methods=()),
    PaperSpec("only_fixed", 11, issn_l=ISR, year=2021, topics=None, human_topics=("e_z", "erp")),
    PaperSpec("only_method_fixed", 12, year=2021, topics=None, human_methods=("ba",)),
    PaperSpec("excluded", 13, year=2023, excluded_reason="editors_comments", topics=("ea", "erp")),
    PaperSpec("unpublished", 14, year=2023, unpublished=True, topics=("ea", "erp")),
]


@pytest.fixture
def db(fresh_database: TestDatabase) -> TestDatabase:
    migrate(fresh_database)
    return fresh_database


@pytest.fixture
def database(db: TestDatabase) -> Database:
    return Database(db.app_url, connect_timeout=5, pool_size=2)


@pytest.fixture
def seeded(db: TestDatabase, database: Database) -> dict[str, uuid.UUID]:
    return seed_papers(db, database, SPECS, snapshots=publish_snapshots(db))


def _separately(viewer: Viewer, database: Database) -> CubeResponse:
    """用原本那幾個函式組出整份回應。"""
    setup = demo_setup()
    with database.read_only_snapshot_transaction() as connection:
        snapshot = find_latest_published_snapshot(SYSTEM, connection)
        rows = build_cube_rows(
            list_cube_counts(viewer, connection),
            setup.journals,
            key_cells=list_cube_key_counts(viewer, connection),
            pair_cells=list_cube_topic_pair_counts(viewer, connection),
            pending_cells=list_cube_pending_counts(viewer, connection),
        )
    return CubeResponse(
        rows=rows,
        params=setup.params,
        snapshot=None if snapshot is None else SnapshotRef.from_snapshot(snapshot),
    )


def test_the_three_counts_are_the_same_row_by_row(
    db: TestDatabase, database: Database, seeded: dict[str, uuid.UUID]
) -> None:
    hidden = create_hidden_paper(database)
    insert_classification(db, hidden, ["ea", "erp"], ["ba"])
    ((owner,),) = execute(db, "SELECT id FROM member LIMIT 1")
    execute(
        db,
        "INSERT INTO library_item (owner_id, paper_id, added_via) VALUES (%s, %s, 'manual')",
        owner,
        hidden,
    )
    viewers = (SYSTEM, MemberViewer(member_id=owner, is_admin=False), OTHERS, PublicViewer())
    for viewer in viewers:
        with database.read_only_snapshot_transaction() as connection:
            together = list_cube_label_counts(viewer, connection)
            assert together == (
                list_cube_key_counts(viewer, connection),
                list_cube_topic_pair_counts(viewer, connection),
                list_cube_pending_counts(viewer, connection),
            )
        key_cells, pair_cells, pending_cells = together
        # 種子真的有這幾種情況。
        assert {cell.dim for cell in key_cells} == {CubeDim.TOPIC, CubeDim.METHOD}
        assert any(cell.key == "unclassified" for cell in key_cells)
        assert ("e_z", "ea") in {(cell.key_a, cell.key_b) for cell in pair_cells}
        assert sum(cell.n for cell in pending_cells) == 4
        topics = [cell for cell in key_cells if cell.dim is CubeDim.TOPIC]
        # 3＋2＋1＋2（前四篇）＋1＋2＋1＋2（沒有方法、改過主題、方法改成空的、只有修正）。
        assert sum(cell.n for cell in topics) == 14


@dataclass
class _Sent:
    result: Any
    statements: list[str]


def _statements(call: Callable[[], Any]) -> _Sent:
    """執行 `call`，連同它送給資料庫的每一句。"""
    sent: list[str] = []

    def record(_conn: Any, _cursor: Any, statement: str, *_: Any) -> None:
        sent.append(statement)

    event.listen(Engine, "after_cursor_execute", record)
    try:
        return _Sent(call(), sent)
    finally:
        event.remove(Engine, "after_cursor_execute", record)


def _pairs(response: CubeResponse) -> int:
    """MISQ 2023 同時有 `ea` 與 `erp` 的篇數。"""
    return sum(
        row.n
        for row in response.rows
        if (row.journal, row.year, row.dim, row.key_a, row.key_b)
        == ("misq", 2023, CubeDim.TOPIC_PAIR, "ea", "erp")
    )


def test_the_query_goes_through_the_visibility_condition(
    database: Database, seeded: dict[str, uuid.UUID]
) -> None:
    """算數的論文現在一定全實驗室看得到（檔頭），漏接可見範圍也數得一樣；直接看送出去的查詢有沒有
    接上（AD-3），資料庫的規定哪天改了才不會漏。"""
    with database.read_only_snapshot_transaction() as connection:
        sent = _statements(lambda: list_cube_label_counts(OTHERS, connection))
    counted = [statement for statement in sent.statements if "counted_paper" in statement]
    assert len(counted) == 1
    assert f"FROM counted_paper AS c WHERE {visible_papers(OTHERS, alias='c')}" in counted[0]


def test_jit_is_off_only_in_that_transaction(db: TestDatabase) -> None:
    """連線會放回連線池給別的查詢用：關掉 JIT 不能跟著留下來。"""
    one = Database(db.app_url, connect_timeout=5, pool_size=1)
    with one.read_only_snapshot_transaction() as connection:
        before = connection.execute(text("SHOW jit")).scalar_one()
        list_cube_label_counts(SYSTEM, connection)
        assert connection.execute(text("SHOW jit")).scalar_one() == "off"
    with one.read_only_snapshot_transaction() as connection:
        assert connection.execute(text("SHOW jit")).scalar_one() == before == "on"


def test_nothing_published_yet(database: Database) -> None:
    with database.read_only_snapshot_transaction() as connection:
        assert list_cube_label_counts(SYSTEM, connection) == ([], [], [])


def test_the_response_is_the_same_byte_by_byte(
    database: Database, seeded: dict[str, uuid.UUID]
) -> None:
    client, token = _client(database)

    response = _cube(client, token)

    expected = _separately(OTHERS, database)
    assert {row.dim for row in expected.rows} == set(CubeDim)
    assert response.content == expected.model_dump_json().encode()
    assert response.headers["content-type"] == "application/json"


@pytest.fixture
def between_reads() -> Iterator[list[Any]]:
    """放進來的函式在「讀完快照編號、還沒讀計數」的時候執行一次。"""
    waiting: list[Any] = []

    def after(_conn: Any, _cursor: Any, statement: str, *_: Any) -> None:
        if waiting and "FROM snapshot" in statement and "counted_paper" not in statement:
            waiting.pop()()

    event.listen(Engine, "after_cursor_execute", after)
    yield waiting
    event.remove(Engine, "after_cursor_execute", after)


def test_a_snapshot_published_while_reading_is_not_half_seen(
    db: TestDatabase, database: Database, seeded: dict[str, uuid.UUID], between_reads: list[Any]
) -> None:
    setup = demo_setup()
    before = _separately(OTHERS, database)

    def publish() -> None:
        ((run,),) = execute(db, "INSERT INTO weekly_run (status) VALUES ('published') RETURNING id")
        ((snapshot,),) = execute(
            db,
            "INSERT INTO snapshot (number, weekly_run_id, status, as_of)"
            " VALUES (3, %s, 'published', now()) RETURNING id",
            run,
        )
        execute(
            db,
            "UPDATE paper SET first_snapshot_id = %s WHERE id = %s",
            snapshot,
            seeded["unpublished"],
        )

    between_reads.append(publish)
    sent = _statements(
        lambda: get_cube(OTHERS, database, journals=setup.journals, params=setup.params)
    )
    during = sent.result
    assert between_reads == []
    assert during == before
    # 先讀快照編號，再讀計數。
    reads = [
        "counted_paper" in statement
        for statement in sent.statements
        if "FROM snapshot" in statement or "counted_paper" in statement
    ]
    assert reads == [False, True, True]

    after = get_cube(OTHERS, database, journals=setup.journals, params=setup.params)
    assert after.snapshot is not None
    assert after.snapshot.number == 3
    assert after == _separately(OTHERS, database)
    # 新發佈的那一篇（兩個主題）真的讓計數變了，不是只有快照編號變。
    assert _pairs(after) == _pairs(before) + 1


def test_a_correction_is_counted_the_next_time(
    db: TestDatabase, database: Database, seeded: dict[str, uuid.UUID]
) -> None:
    client, token = _client(database)

    def count(dim: str, key_a: str | None) -> int:
        response = _cube(client, token)
        assert response.headers["cache-control"] == "no-store"
        return sum(
            row["n"]
            for row in response.json()["rows"]
            if (row["journal"], row["year"], row["dim"], row["key_a"]) == ("misq", 2023, dim, key_a)
        )

    assert (count("topic", "health_it"), count("pending_classification", None)) == (0, 2)
    ((member,),) = execute(db, "SELECT id FROM member LIMIT 1")
    fix(database, seeded["no_classification"], TaxonomyField.TOPIC, ["health_it"], member_id=member)
    assert (count("topic", "health_it"), count("pending_classification", None)) == (1, 1)
    fix(database, seeded["no_classification"], TaxonomyField.TOPIC, ["erp"], member_id=member)
    assert (count("topic", "health_it"), count("pending_classification", None)) == (0, 1)
