"""計數方塊的主題類四種列（Story 9.2、ADR-0011「計數方塊」、ADR-0074）對真的 PostgreSQL。

成員版 `GET /api/v1/cube` 的服務（`services/cube.get_cube`）與示範站匯出的 `cube.json`，用同一份自己
編的假論文（`tests/demo_export_support.PaperSpec`，標題 `Fake Paper …`）：

- 兩邊的每一格都和手算的期望一模一樣（`topic`、`topic_pair`、`method`、`pending_classification`）：
  三個主題算三格組合；`unclassified` 不進組合、但算「有主題」；AI 分類失敗（只有被拒收那一筆）、
  沒有分類產出、主題的有效值是空陣列，都算還沒分類；被排除、還沒算進快照的論文不算。
- 示範站只算分類標籤公開的論文：目前的摘要來自 Semantic Scholar 的三篇（兩篇有主題、一篇還沒分類；
  其中 ISR 2024 那一格只有它一篇，示範站的主題、方法列整列不見）不算主題、也不算還沒分類，但照樣
  算進 `total`、`with_abstract`。
- 「標籤公開」只看**目前的**摘要：舊的公開、目前的是 Semantic Scholar 不算；舊的是
  Semantic Scholar、目前的公開就算（另一份資料，`HISTORY_SPECS`）。
- SQL 的主題組合用 "C" 定序（測試資料庫是 en_US：`e_z`、`ea` 兩種定序的順序相反）。
- 每一格的等式（「有主題的篇數」用測試自己的 SQL 數，不經過 `repo/stats.py`；「標籤不公開的篇數」
  用下面手算的 `HIDDEN`）：
  成員版 `total` ＝ 有主題的 ＋ `pending_classification`；示範站再加標籤不公開的篇數。
- 列的排序固定（`build_cube_rows` 的說明）。
"""

import json
import uuid
from collections import Counter
from pathlib import Path

import pytest

from radar.domain.contracts import CubeDim, CubeRow
from radar.domain.demo_export import (
    CUBE_FILE,
    DEMO_LABEL_ABSTRACT_SOURCES,
    PREVIEW_DIR,
    data_file_path,
)
from radar.domain.viewer import MemberViewer, SystemViewer
from radar.repo.db import Database
from radar.repo.stats import list_cube_topic_pair_counts
from radar.services.cube import get_cube
from radar.services.demo_export import queue_demo_export, run_demo_export
from tests.database import TestDatabase, migrate
from tests.demo_export_support import (
    EXPORTED_AT,
    ISR,
    PaperSpec,
    demo_setup,
    publish_snapshots,
    seed_papers,
)
from tests.llm_support import execute

SYSTEM = SystemViewer()

SPECS = [
    PaperSpec("three_topics", 1, year=2023, topics=("digital_platforms", "e_commerce", "erp")),
    PaperSpec("two_topics", 2, year=2023, topics=("e_commerce", "erp")),
    PaperSpec("unclassified_only", 3, year=2023, topics=("unclassified",)),
    PaperSpec("erp_and_unclassified", 4, year=2023, topics=("erp", "unclassified")),
    PaperSpec("classification_failed", 5, year=2023, classification_failed=True),
    PaperSpec("no_classification_yet", 6, year=2023, topics=None),
    PaperSpec(
        "hidden_labels",
        7,
        year=2023,
        abstract=False,
        s2_abstract=True,
        topics=("e_commerce", "erp"),
    ),
    PaperSpec(
        "hidden_labels_pending",
        8,
        issn_l=ISR,
        year=2023,
        abstract=False,
        s2_abstract=True,
        topics=None,
    ),
    # 主題的有效值是空陣列（正常流程不會有：AI 與人工修正都至少一個主題；資料庫不擋，所以照
    # 「沒有主題 key」算）。
    PaperSpec("topics_empty", 9, issn_l=ISR, year=2023, topics=()),
    # 那一格只有它一篇、標籤不公開：示範站的主題、方法列從 1 扣到 0，整列不產生。
    PaperSpec(
        "hidden_alone",
        13,
        issn_l=ISR,
        year=2024,
        abstract=False,
        s2_abstract=True,
        topics=("erp",),
    ),
    PaperSpec("title_only", 10, issn_l=ISR, year=2022, abstract=False, license=None),
    # 不算數的（都有分類）：被排除、還沒算進任何已發佈的快照。
    PaperSpec(
        "excluded", 11, year=2023, excluded_reason="editors_comments", topics=("e_commerce", "erp")
    ),
    PaperSpec("unpublished", 12, year=2023, unpublished=True, topics=("e_commerce", "erp")),
]

type Cell = tuple[str, int, str, str | None, str | None]

# 手算的期望（成員版）：只有算數的論文。
MEMBER: dict[Cell, int] = {
    ("misq", 2023, "total", None, None): 7,
    ("misq", 2023, "with_abstract", None, None): 7,
    ("misq", 2023, "pending_classification", None, None): 2,
    ("misq", 2023, "topic", "digital_platforms", None): 1,
    ("misq", 2023, "topic", "e_commerce", None): 3,
    ("misq", 2023, "topic", "erp", None): 4,
    ("misq", 2023, "topic", "unclassified", None): 2,
    ("misq", 2023, "topic_pair", "digital_platforms", "e_commerce"): 1,
    ("misq", 2023, "topic_pair", "digital_platforms", "erp"): 1,
    ("misq", 2023, "topic_pair", "e_commerce", "erp"): 3,
    ("misq", 2023, "method", "survey_sem", None): 5,
    ("isr", 2022, "total", None, None): 1,
    ("isr", 2022, "with_abstract", None, None): 0,
    ("isr", 2022, "topic", "erp", None): 1,
    ("isr", 2022, "method", "survey_sem", None): 1,
    ("isr", 2023, "total", None, None): 2,
    ("isr", 2023, "with_abstract", None, None): 2,
    ("isr", 2023, "pending_classification", None, None): 2,
    ("isr", 2023, "method", "survey_sem", None): 1,
    ("isr", 2024, "total", None, None): 1,
    ("isr", 2024, "with_abstract", None, None): 1,
    ("isr", 2024, "topic", "erp", None): 1,
    ("isr", 2024, "method", "survey_sem", None): 1,
}
# 示範站：標籤不公開的 hidden_labels（misq 2023：e_commerce、erp、組合、survey_sem）與
# hidden_labels_pending（isr 2023：還沒分類）不算主題類；total、with_abstract 照算。
DEMO: dict[Cell, int] = {
    **MEMBER,
    ("misq", 2023, "topic", "e_commerce", None): 2,
    ("misq", 2023, "topic", "erp", None): 3,
    ("misq", 2023, "topic_pair", "e_commerce", "erp"): 2,
    ("misq", 2023, "method", "survey_sem", None): 4,
    ("isr", 2023, "pending_classification", None, None): 1,
}
# hidden_alone（isr 2024）：成員版的主題、方法列在示範站整列不見。
del DEMO[("isr", 2024, "topic", "erp", None)]
del DEMO[("isr", 2024, "method", "survey_sem", None)]
# 每一格「標籤不公開」的篇數（示範站的等式用）。
HIDDEN = {("misq", 2023): 1, ("isr", 2023): 1, ("isr", 2024): 1}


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


def _member_rows(database: Database) -> tuple[CubeRow, ...]:
    setup = demo_setup()
    viewer = MemberViewer(member_id=uuid.uuid4(), is_admin=False)
    return get_cube(viewer, database, journals=setup.journals, params=setup.params).rows


def _demo_rows(database: Database, tmp_path: Path) -> tuple[CubeRow, ...]:
    run = queue_demo_export(SYSTEM, database)
    result = run_demo_export(
        SYSTEM, database, demo_setup(), run.id, tmp_path, clock=lambda: EXPORTED_AT
    )
    assert result is not None
    data = json.loads(
        (tmp_path / PREVIEW_DIR / data_file_path(result.export_id, CUBE_FILE)).read_bytes()
    )
    return tuple(CubeRow.model_validate(row) for row in data["rows"])


def _cells(rows: tuple[CubeRow, ...]) -> dict[Cell, int]:
    cells = {(row.journal, row.year, row.dim.value, row.key_a, row.key_b): row.n for row in rows}
    assert len(cells) == len(rows)  # 沒有重複的列
    return cells


def _with_topic(db: TestDatabase, *, labels_public_only: bool) -> Counter[tuple[str, int]]:
    """測試自己數：每個（期刊代號, 年份）算數的論文裡，有效分類至少有一個主題 key 的篇數（不經過
    `repo/stats.py`）。`labels_public_only` 時只數分類標籤公開的論文。"""
    keys = {journal.issn_l: journal.key for journal in demo_setup().journals.journals}
    sources = sorted(source.value for source in DEMO_LABEL_ABSTRACT_SOURCES)
    rows = execute(
        db,
        "SELECT c.journal_issn_l, c.publication_year, c.id,"
        " (SELECT a.source FROM paper_abstract AS a WHERE a.paper_id = c.id AND a.is_current)"
        " FROM counted_paper AS c"
        " WHERE EXISTS (SELECT 1 FROM effective_classification AS e"
        " WHERE e.paper_id = c.id AND e.field = 'topic' AND cardinality(e.keys) > 0)",
    )
    found: Counter[tuple[str, int]] = Counter()
    for issn_l, year, _paper_id, source in rows:
        if labels_public_only and source is not None and source not in sources:
            continue
        found[(keys[issn_l], year)] += 1
    return found


def test_member_cells_match_the_hand_count(
    database: Database, seeded: dict[str, uuid.UUID]
) -> None:
    assert _cells(_member_rows(database)) == MEMBER


def test_demo_cells_match_the_hand_count_without_hidden_labels(
    database: Database, seeded: dict[str, uuid.UUID], tmp_path: Path
) -> None:
    assert _cells(_demo_rows(database, tmp_path)) == DEMO


def test_every_member_cell_keeps_total_equal_to_topic_papers_plus_pending(
    db: TestDatabase, database: Database, seeded: dict[str, uuid.UUID]
) -> None:
    cells = _cells(_member_rows(database))
    with_topic = _with_topic(db, labels_public_only=False)
    totals = {
        (journal, year): n for (journal, year, dim, _, _), n in cells.items() if dim == "total"
    }

    assert totals  # 有格子可以比
    for slot, total in totals.items():
        pending = cells.get((*slot, "pending_classification", None, None), 0)
        assert total == with_topic[slot] + pending, slot


def test_every_demo_cell_keeps_total_equal_to_topic_plus_pending_plus_hidden(
    db: TestDatabase, database: Database, seeded: dict[str, uuid.UUID], tmp_path: Path
) -> None:
    cells = _cells(_demo_rows(database, tmp_path))
    with_topic = _with_topic(db, labels_public_only=True)
    totals = {
        (journal, year): n for (journal, year, dim, _, _), n in cells.items() if dim == "total"
    }

    assert totals
    for slot, total in totals.items():
        pending = cells.get((*slot, "pending_classification", None, None), 0)
        assert total == with_topic[slot] + pending + HIDDEN.get(slot, 0), slot


def test_rows_come_in_a_fixed_order(database: Database, seeded: dict[str, uuid.UUID]) -> None:
    rows = _member_rows(database)
    order = list(CubeDim)

    # 期刊照設定的順序（misq 在 isr 前）、年份遞增、同一格依 CubeDim 的順序、key 用 "C" 定序。
    assert [(row.journal, row.year) for row in rows][:1] == [("misq", 2023)]
    keys = [
        (
            ["misq", "isr"].index(row.journal),
            row.year,
            order.index(row.dim),
            row.key_a or "",
            row.key_b or "",
        )
        for row in rows
    ]
    assert keys == sorted(keys)
    pairs = [row for row in rows if row.dim is CubeDim.TOPIC_PAIR]
    assert [(row.key_a, row.key_b) for row in pairs] == [
        ("digital_platforms", "e_commerce"),
        ("digital_platforms", "erp"),
        ("e_commerce", "erp"),
    ]


# --- 新舊摘要交替、SQL 的定序（另一份資料）--------------------------------------------------

HISTORY_SPECS = [
    # 原本有 OpenAlex 的摘要，後來目前的換成 Semantic Scholar：標籤不公開。
    PaperSpec(
        "old_public_now_s2",
        21,
        issn_l=ISR,
        year=2019,
        abstract=True,
        s2_abstract=True,
        topics=("erp",),
    ),
    # 反過來：舊的是 Semantic Scholar，目前的是 OpenAlex（下面的 fixture 把 is_current
    # 對調）：公開。
    PaperSpec(
        "old_s2_now_public",
        22,
        issn_l=ISR,
        year=2020,
        abstract=True,
        s2_abstract=True,
        topics=("erp",),
    ),
    # 兩個主題在 "C" 定序是 e_z < ea（底線 0x5F 在小寫字母前），en_US 是 ea < e_z；再加一個 a，
    # 三個組合的回傳順序也看得出 ORDER BY 用的是哪一種定序。
    PaperSpec("collation", 23, year=2021, topics=("e_z", "ea", "a")),
]


@pytest.fixture
def history_seeded(db: TestDatabase, database: Database) -> dict[str, uuid.UUID]:
    ids = seed_papers(db, database, HISTORY_SPECS, snapshots=publish_snapshots(db))
    paper_id = ids["old_s2_now_public"]
    execute(db, "UPDATE paper_abstract SET is_current = false WHERE paper_id = %s", paper_id)
    execute(
        db,
        "UPDATE paper_abstract SET is_current = true WHERE paper_id = %s AND source = 'openalex'",
        paper_id,
    )
    return ids


def test_only_the_current_abstract_decides_whether_labels_are_public(
    database: Database, history_seeded: dict[str, uuid.UUID], tmp_path: Path
) -> None:
    def erp_years(rows: tuple[CubeRow, ...]) -> set[int]:
        return {
            row.year
            for row in rows
            if (row.journal, row.dim, row.key_a) == ("isr", CubeDim.TOPIC, "erp")
        }

    assert erp_years(_member_rows(database)) == {2019, 2020}
    assert erp_years(_demo_rows(database, tmp_path)) == {2020}


def test_the_pair_query_uses_c_collation(
    database: Database, history_seeded: dict[str, uuid.UUID]
) -> None:
    # 測試資料庫是 en_US。WHERE 的比較少了 COLLATE "C"：組合變成 (ea, e_z)，CountedPairCell
    # 建不起來（丟 ValueError）。ORDER BY 少了 COLLATE "C"：組合內容對，但 (a, ea) 排到
    # (a, e_z) 前面，最後的斷言失敗。
    viewer = MemberViewer(member_id=uuid.uuid4(), is_admin=False)
    with database.read_only_snapshot_transaction() as connection:
        cells = list_cube_topic_pair_counts(viewer, connection)

    assert [(cell.year, cell.key_a, cell.key_b, cell.n) for cell in cells] == [
        (2021, "a", "e_z", 1),
        (2021, "a", "ea", 1),
        (2021, "e_z", "ea", 1),
    ]
