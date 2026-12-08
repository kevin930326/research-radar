"""「點得回去」（Story 3.13、AD-19、ADR-0011「點數字列出論文」）：計數方塊的每一格，用它的條件查
找論文清單（`scope=tracked`），清單的 `total` 一定等於那一格的 `n`。

計數方塊由成員身分讀 `repo/stats.list_cube_counts`＋`list_cube_key_counts`＋
`list_cube_topic_pair_counts`＋`list_cube_pending_counts`（Story 9.2），經
`domain/cube.build_cube_rows` 得到每一格；每一格打
`GET /api/v1/papers?scope=tracked&journal=<格>&year=<格>`，`with_abstract` 加 `has_abstract=true`，
`topic`／`method` 加 `topic=`／`method=<key>`，`topic_pair` 加兩個 `topic=` 與 `topic_match=all`
（ADR-0011「2026-11-27 更新」）。`pending_classification` 不點回清單（清單沒有這個條件，
ADR-0074），只比方塊這一邊的數字。

ADR-0011 情境 22：用「另有 N 篇」的條件（選的期刊、比當年度晚的那幾年，算法照
`web/src/stats/trend.ts` 的 `laterPapers`：選的期刊裡出版年比當年度晚的 `total` 列加總）查清單，
篇數等於 N。

測試資料涵蓋：沒有摘要（含只有不是目前的摘要）、被排除、快照建立中、`first_snapshot_id` 是空的範圍內
論文、範圍外但全實驗室看得到的、AI 分類被人修正成不同 key（主題一篇、方法一篇）、同一篇多個主題、
有效主題 `unclassified`、有方法與沒有方法、出版年比快照截至年晚一年與晚兩年（兩本期刊各一篇）、
一篇有三個主題（進三格組合）、還沒分類；兩本期刊、五個出版年（2019～2021、2027、2028）。
被排除、範圍外、還沒算數的論文也有分類，確定它們不會讓格子和清單其中一邊多算。資料全是測試自己編的。

比對是雙向的（Story 3.13 審查 T1、T2）：計數方塊的每一格要和手算的期望字典一模一樣；反過來，
每個（期刊, 年份）× 種子用到的每個 key 都查一次清單，有篇數的格子也要剛好是那份期望字典（方塊漏算
的格子、清單多出來的格子都會被抓到）。每一次查清單都檢查 `items` 的篇數等於 `total`。
"""

import uuid

import pytest

from radar.domain.contracts import CubeDim, CubeRow
from radar.domain.cube import build_cube_rows
from radar.domain.papers import PaperOrigin
from radar.domain.snapshot import data_cutoff_date
from radar.domain.taxonomy import TaxonomyField
from radar.domain.viewer import MemberViewer
from radar.repo.db import Database
from radar.repo.stats import (
    list_cube_counts,
    list_cube_key_counts,
    list_cube_pending_counts,
    list_cube_topic_pair_counts,
)
from tests.database import TestDatabase, migrate
from tests.integration.test_effective_views import fix, insert_classification
from tests.integration.test_paper_list_api import (
    AS_OF,
    ISR,
    MISQ,
    OUTSIDE,
    Api,
    make_paper,
    make_snapshot,
)
from tests.llm_support import execute, paper_page_setup


@pytest.fixture
def db(fresh_database: TestDatabase) -> TestDatabase:
    migrate(fresh_database)
    return fresh_database


@pytest.fixture
def database(db: TestDatabase) -> Database:
    return Database(db.app_url, connect_timeout=5, pool_size=2)


@pytest.fixture
def api(database: Database) -> Api:
    return Api(database)


def _seed(db: TestDatabase, database: Database) -> None:
    published = make_snapshot(db, 1)  # 截至 2026 年
    building = make_snapshot(db, 2, "building")

    def counted(number: int, issn_l: str, year: int, *, abstract: bool = True) -> uuid.UUID:
        return make_paper(
            database, db, number, snapshot_id=published, issn_l=issn_l, year=year, abstract=abstract
        )

    # misq 2020：兩個主題＋兩個方法；人把 erp 改成 health_it（方法照 AI）；沒有方法；沒有摘要。
    multi = counted(1, MISQ, 2020)
    insert_classification(db, multi, ["e_commerce", "erp"], ["experiment", "survey_sem"])
    corrected = counted(2, MISQ, 2020)
    insert_classification(db, corrected, ["erp"], ["survey_sem"])
    fix(database, corrected, TaxonomyField.TOPIC, ["health_it"])
    no_method = counted(3, MISQ, 2020, abstract=False)
    insert_classification(db, no_method, ["erp"])
    # misq 2021：有效主題 unclassified；只有不是目前的摘要；還沒分類。
    unclassified = counted(4, MISQ, 2021, abstract=False)
    insert_classification(db, unclassified, ["unclassified"], ["design_science"])
    execute(
        db,
        "INSERT INTO paper_abstract (paper_id, source, content, is_current)"
        " VALUES (%s, 'semantic_scholar', 'An older made-up abstract.', false)",
        unclassified,
    )
    counted(5, MISQ, 2021)
    # isr 2019 與出版年比截至年晚一年的 isr 2027。
    isr_2019 = counted(6, ISR, 2019)
    insert_classification(db, isr_2019, ["erp", "health_it"], ["survey_sem"])
    isr_2027 = counted(7, ISR, 2027)
    insert_classification(db, isr_2027, ["health_it"])
    # isr 2020：人把方法 experiment 改成 design_science（主題照 AI）。
    method_fixed = counted(8, ISR, 2020)
    insert_classification(db, method_fixed, ["e_commerce"], ["experiment"])
    fix(database, method_fixed, TaxonomyField.METHOD, ["design_science"])
    # isr 2021：一篇有三個主題（進三格組合，Story 9.2）。
    three_topics = counted(9, ISR, 2021)
    insert_classification(db, three_topics, ["e_commerce", "erp", "health_it"], ["survey_sem"])
    # misq 2028：出版年比截至年晚兩年（情境 22，和 isr 2027 那篇在不同期刊）。
    misq_2028 = counted(10, MISQ, 2028)
    insert_classification(db, misq_2028, ["erp"])
    # 不算數的：被排除、快照建立中、還沒有快照、範圍外但全實驗室看得到的（都有分類）。
    not_counted = [
        make_paper(
            database, db, 11, snapshot_id=published, year=2020, excluded_reason="editors_comments"
        ),
        make_paper(database, db, 12, snapshot_id=building, year=2020),
        make_paper(database, db, 13, snapshot_id=None, year=2021),
        make_paper(
            database,
            db,
            14,
            snapshot_id=published,
            issn_l=OUTSIDE,
            year=2020,
            origin=PaperOrigin.EXPANSION,
        ),
    ]
    for paper_id in not_counted:
        insert_classification(db, paper_id, ["erp"], ["survey_sem"])


def _cube(database: Database, viewer: MemberViewer) -> tuple[CubeRow, ...]:
    with database.transaction() as connection:
        cells = list_cube_counts(viewer, connection)
        key_cells = list_cube_key_counts(viewer, connection)
        pair_cells = list_cube_topic_pair_counts(viewer, connection)
        pending_cells = list_cube_pending_counts(viewer, connection)
    return build_cube_rows(
        cells,
        paper_page_setup().journals,
        key_cells=key_cells,
        pair_cells=pair_cells,
        pending_cells=pending_cells,
    )


type Cell = tuple[str, int, CubeDim, str | None, str | None]

# 手算的期望：上面種子資料的每一格（只有算數的論文；被修正掉的 AI 值不算）。
EXPECTED: dict[Cell, int] = {
    ("misq", 2020, CubeDim.TOTAL, None, None): 3,
    ("misq", 2020, CubeDim.WITH_ABSTRACT, None, None): 2,
    ("misq", 2020, CubeDim.TOPIC, "e_commerce", None): 1,
    ("misq", 2020, CubeDim.TOPIC, "erp", None): 2,
    ("misq", 2020, CubeDim.TOPIC, "health_it", None): 1,
    ("misq", 2020, CubeDim.TOPIC_PAIR, "e_commerce", "erp"): 1,
    ("misq", 2020, CubeDim.METHOD, "experiment", None): 1,
    ("misq", 2020, CubeDim.METHOD, "survey_sem", None): 2,
    ("misq", 2021, CubeDim.TOTAL, None, None): 2,
    ("misq", 2021, CubeDim.WITH_ABSTRACT, None, None): 1,
    ("misq", 2021, CubeDim.PENDING_CLASSIFICATION, None, None): 1,
    ("misq", 2021, CubeDim.TOPIC, "unclassified", None): 1,
    ("misq", 2021, CubeDim.METHOD, "design_science", None): 1,
    ("isr", 2019, CubeDim.TOTAL, None, None): 1,
    ("isr", 2019, CubeDim.WITH_ABSTRACT, None, None): 1,
    ("isr", 2019, CubeDim.TOPIC, "erp", None): 1,
    ("isr", 2019, CubeDim.TOPIC, "health_it", None): 1,
    ("isr", 2019, CubeDim.TOPIC_PAIR, "erp", "health_it"): 1,
    ("isr", 2019, CubeDim.METHOD, "survey_sem", None): 1,
    ("isr", 2020, CubeDim.TOTAL, None, None): 1,
    ("isr", 2020, CubeDim.WITH_ABSTRACT, None, None): 1,
    ("isr", 2020, CubeDim.TOPIC, "e_commerce", None): 1,
    ("isr", 2020, CubeDim.METHOD, "design_science", None): 1,
    ("isr", 2021, CubeDim.TOTAL, None, None): 1,
    ("isr", 2021, CubeDim.WITH_ABSTRACT, None, None): 1,
    ("isr", 2021, CubeDim.TOPIC, "e_commerce", None): 1,
    ("isr", 2021, CubeDim.TOPIC, "erp", None): 1,
    ("isr", 2021, CubeDim.TOPIC, "health_it", None): 1,
    ("isr", 2021, CubeDim.TOPIC_PAIR, "e_commerce", "erp"): 1,
    ("isr", 2021, CubeDim.TOPIC_PAIR, "e_commerce", "health_it"): 1,
    ("isr", 2021, CubeDim.TOPIC_PAIR, "erp", "health_it"): 1,
    ("isr", 2021, CubeDim.METHOD, "survey_sem", None): 1,
    ("isr", 2027, CubeDim.TOTAL, None, None): 1,
    ("isr", 2027, CubeDim.WITH_ABSTRACT, None, None): 1,
    ("isr", 2027, CubeDim.TOPIC, "health_it", None): 1,
    ("misq", 2028, CubeDim.TOTAL, None, None): 1,
    ("misq", 2028, CubeDim.WITH_ABSTRACT, None, None): 1,
    ("misq", 2028, CubeDim.TOPIC, "erp", None): 1,
}
# 反向查清單用：種子裡出現過的期刊、年份與 key（含只出現在不算數論文、或被修正掉的）。
JOURNALS = ("misq", "isr")
YEARS = (2019, 2020, 2021, 2027, 2028)
TOPICS = ("e_commerce", "erp", "health_it", "unclassified")
METHODS = ("design_science", "experiment", "survey_sem")
# 組合：種子裡出現過的主題兩兩一組（含 unclassified 的組合也查，方塊不該有、清單也該是 0）。
TOPIC_PAIRS = tuple(
    (key_a, key_b) for position, key_a in enumerate(TOPICS) for key_b in TOPICS[position + 1 :]
)


def _cell_params(cell: Cell) -> list[tuple[str, str]]:
    journal, year, dim, key, key_b = cell
    params = [("scope", "tracked"), ("journal", journal), ("year", str(year))]
    match dim:
        case CubeDim.WITH_ABSTRACT:
            params.append(("has_abstract", "true"))
        case CubeDim.TOPIC:
            params.append(("topic", str(key)))
        case CubeDim.TOPIC_PAIR:
            params += [("topic", str(key)), ("topic", str(key_b)), ("topic_match", "all")]
        case CubeDim.METHOD:
            params.append(("method", str(key)))
    return params


def _listed(api: Api, cell: Cell) -> int:
    """用這一格的條件查清單，回 `total`；每格都在一頁之內，`items` 的篇數要等於 `total`。"""
    body = api.ok(_cell_params(cell))
    assert body["next_cursor"] is None, cell
    assert len(body["items"]) == body["total"], cell
    assert len({item["id"] for item in body["items"]}) == body["total"], cell
    return int(body["total"])


def test_every_cube_cell_clicks_back_to_the_same_count(
    db: TestDatabase, database: Database, api: Api
) -> None:
    _seed(db, database)
    rows = _cube(database, MemberViewer(member_id=api.owner_id, is_admin=False))

    # 方塊這一邊：每一格和手算的一模一樣（不多不少）。
    cube = {(row.journal, row.year, row.dim, row.key_a, row.key_b): row.n for row in rows}
    assert len(cube) == len(rows)
    assert cube == EXPECTED

    # 從方塊的每一格點回清單：篇數一樣（items 與 total 都是）。還沒分類那一格清單沒有對應的條件，
    # 不點回（ADR-0074）。
    mismatched = [
        (*cell, n, listed)
        for cell, n in cube.items()
        if cell[2] is not CubeDim.PENDING_CLASSIFICATION and (listed := _listed(api, cell)) != n
    ]
    assert mismatched == []

    # 反向：每個（期刊, 年份）× 每個 key 都查一次清單，有篇數的格子剛好是期望字典。
    candidates: list[Cell] = [
        (journal, year, dim, key, key_b)
        for journal in JOURNALS
        for year in YEARS
        for dim, keys in (
            (CubeDim.TOTAL, ((None, None),)),
            (CubeDim.WITH_ABSTRACT, ((None, None),)),
            (CubeDim.TOPIC, tuple((key, None) for key in TOPICS)),
            (CubeDim.TOPIC_PAIR, TOPIC_PAIRS),
            (CubeDim.METHOD, tuple((key, None) for key in METHODS)),
        )
        for key, key_b in keys
    ]
    clickable = {
        cell: n for cell, n in EXPECTED.items() if cell[2] is not CubeDim.PENDING_CLASSIFICATION
    }
    assert set(clickable) <= set(candidates)
    found = {cell: n for cell in candidates if (n := _listed(api, cell)) > 0}
    assert found == clickable


def _later_papers(
    rows: tuple[CubeRow, ...], journals: tuple[str, ...], current_year: int
) -> tuple[int, int, int] | None:
    """「另有 N 篇」（ADR-0011 情境 18～22）：照 `web/src/stats/trend.ts` 的 `laterPapers` 抄的
    算法——選的期刊裡出版年比當年度晚的 `total` 列加總，回（N, 最早的年, 最晚的年）；沒有時回 None。
    答案檔 `tests/golden/stats/trend-22-later-papers-filter.json` 定的是前端這一份。"""
    later = [
        row
        for row in rows
        if row.dim is CubeDim.TOTAL
        and row.year > current_year
        and row.n > 0
        and row.journal in journals
    ]
    if not later:
        return None
    years = [row.year for row in later]
    return sum(row.n for row in later), min(years), max(years)


@pytest.mark.parametrize(
    ("journals", "expected"),
    [(("misq", "isr"), (2, 2027, 2028)), (("isr",), (1, 2027, 2027))],
    ids=["兩本期刊、晚一年與晚兩年", "只選 isr"],
)
def test_later_papers_click_back_to_the_same_count(
    db: TestDatabase,
    database: Database,
    api: Api,
    journals: tuple[str, ...],
    expected: tuple[int, int, int],
) -> None:
    # 情境 22：用「另有 N 篇」的條件（選的期刊、最早到最晚的每一年，期刊與年份多值都是「或」）
    # 查清單，篇數等於 N。當年度是快照截至日（台北時間）的年份。
    _seed(db, database)
    rows = _cube(database, MemberViewer(member_id=api.owner_id, is_admin=False))
    current_year = data_cutoff_date(AS_OF).year
    later = _later_papers(rows, journals, current_year)

    assert current_year == 2026
    assert later == expected
    n, earliest, latest = expected
    params = [("scope", "tracked")]
    params += [("journal", journal) for journal in journals]
    params += [("year", str(year)) for year in range(earliest, latest + 1)]
    body = api.ok(params)
    assert body["next_cursor"] is None
    assert body["total"] == len(body["items"]) == n
