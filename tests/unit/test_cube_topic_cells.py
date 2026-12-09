"""計數方塊的主題類四種列（Story 9.2、ADR-0011「計數方塊」、ADR-0074）：`CountedPairCell`、
`CountedPendingCell`、`build_cube_rows` 的 `pair_cells`／`pending_cells`、示範站 `DemoCube` 的規則，
以及示範站寫出前用 `papers-index.json` 重算主題類的列（ADR-0007 自我檢查第 4 項）。

重算拿前端的範例資料（`web/e2e/fixtures/demo-preview/`，全部是假論文，由 `tests/demo_preview.py`
用正式的匯出產生）當作一份正常的匯出，逐項改壞，確認擋得下來。
"""

import json
import uuid
from collections import Counter
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from radar.config import load_domain_config
from radar.domain.contracts import CubeDim, CubeRow, SnapshotRef, TrendParams
from radar.domain.cube import (
    CountedCell,
    CountedKeyCell,
    CountedPairCell,
    CountedPendingCell,
    UnknownJournalError,
    build_cube_rows,
)
from radar.domain.demo_export import CUBE_FILE, DemoCube, check_demo_files, data_file_path
from radar.domain.domain_config import Journal, JournalsConfig
from radar.domain.papers import AbstractSource

ROOT = Path(__file__).resolve().parents[2]
PREVIEW = ROOT / "web" / "e2e" / "fixtures" / "demo-preview"
CUBE = data_file_path("2-1", CUBE_FILE)
INDEX = "2-1/papers-index.json"
JOURNAL_KEYS = [
    journal.key
    for journal in load_domain_config({"RADAR_CONFIG_DIR": str(ROOT / "config")}).journals.journals
]
MISQ_ISSN = "0276-7783"
ISR_ISSN = "1047-7047"
JOURNALS = JournalsConfig(
    start_year=2016,
    journals=(
        Journal(key="misq", name="MIS Quarterly", issn_l=MISQ_ISSN),
        Journal(key="isr", name="Information Systems Research", issn_l=ISR_ISSN),
    ),
)
OPENALEX = AbstractSource.OPENALEX
PARAMS = {
    "timezone": "Asia/Taipei",
    "tracking_start_year": 2016,
    "current_year_cutoff": "07-01",
    "growth_window_years": 3,
    "baseline_years": 3,
    "low_coverage_threshold": 0.5,
}
SNAPSHOT = {"number": 2, "as_of": "2026-11-16T03:00:00Z"}


# --- CountedPairCell、CountedPendingCell、build_cube_rows -------------------------------------


@pytest.mark.parametrize(
    ("key_a", "key_b"),
    [("erp", "e_commerce"), ("erp", "erp"), ("erp", "unclassified"), ("unclassified", "zzz")],
    ids=["順序反了", "同一個主題", "key_b 是 unclassified", "key_a 是 unclassified"],
)
def test_pair_cell_rejects_bad_keys(key_a: str, key_b: str) -> None:
    with pytest.raises(ValueError, match=r"key_a|unclassified"):
        CountedPairCell(MISQ_ISSN, 2020, key_a, key_b, 1)


def test_pair_cell_uses_c_collation() -> None:
    # "C" 定序：底線（0x5F）在小寫字母前面，所以 e_commerce 在 erp 前面。
    assert CountedPairCell(MISQ_ISSN, 2020, "e_commerce", "erp", 1).key_a == "e_commerce"


def test_build_cube_rows_puts_the_new_kinds_in_cube_dim_order() -> None:
    cells = [CountedCell(MISQ_ISSN, 2020, OPENALEX, 5), CountedCell(ISR_ISSN, 2020, None, 2)]
    key_cells = [
        CountedKeyCell(MISQ_ISSN, 2020, CubeDim.METHOD, "survey_sem", 2),
        CountedKeyCell(MISQ_ISSN, 2020, CubeDim.TOPIC, "erp", 3),
        CountedKeyCell(MISQ_ISSN, 2020, CubeDim.TOPIC, "e_commerce", 2),
    ]
    # 輸入順序打亂；同一格重複的加總。
    pair_cells = [
        CountedPairCell(MISQ_ISSN, 2020, "erp", "health_it", 1),
        # key_a 相同、key_b 不同，輸入時 key_b 大的在前：守住第二個 key 的排序。
        CountedPairCell(MISQ_ISSN, 2020, "e_commerce", "health_it", 4),
        CountedPairCell(MISQ_ISSN, 2020, "e_commerce", "erp", 1),
        CountedPairCell(MISQ_ISSN, 2020, "e_commerce", "erp", 1),
    ]
    pending_cells = [
        CountedPendingCell(ISR_ISSN, 2020, 2),
        CountedPendingCell(MISQ_ISSN, 2020, 1),
    ]

    rows = build_cube_rows(
        cells, JOURNALS, key_cells=key_cells, pair_cells=pair_cells, pending_cells=pending_cells
    )

    assert [(row.journal, row.dim.value, row.key_a, row.key_b, row.n) for row in rows] == [
        ("misq", "total", None, None, 5),
        ("misq", "with_abstract", None, None, 5),
        ("misq", "pending_classification", None, None, 1),
        ("misq", "topic", "e_commerce", None, 2),
        ("misq", "topic", "erp", None, 3),
        ("misq", "topic_pair", "e_commerce", "erp", 2),
        ("misq", "topic_pair", "e_commerce", "health_it", 4),
        ("misq", "topic_pair", "erp", "health_it", 1),
        ("misq", "method", "survey_sem", None, 2),
        ("isr", "total", None, None, 2),
        ("isr", "with_abstract", None, None, 0),
        ("isr", "pending_classification", None, None, 2),
    ]


def test_zero_pending_makes_no_row() -> None:
    cells = [CountedCell(MISQ_ISSN, 2020, OPENALEX, 1)]

    rows = build_cube_rows(cells, JOURNALS, pending_cells=[CountedPendingCell(MISQ_ISSN, 2020, 0)])

    assert [row.dim for row in rows] == [CubeDim.TOTAL, CubeDim.WITH_ABSTRACT]


def test_new_kinds_are_only_made_when_passed() -> None:
    cells = [CountedCell(MISQ_ISSN, 2020, OPENALEX, 3)]

    assert build_cube_rows(cells, JOURNALS) == build_cube_rows(
        cells, JOURNALS, pair_cells=(), pending_cells=()
    )


def test_unknown_issn_ls_in_pair_and_pending_cells_are_listed() -> None:
    cells = [CountedCell(MISQ_ISSN, 2020, OPENALEX, 1)]

    with pytest.raises(UnknownJournalError) as caught:
        build_cube_rows(
            cells,
            JOURNALS,
            pair_cells=[CountedPairCell("1111-1111", 2020, "e_commerce", "erp", 1)],
            pending_cells=[CountedPendingCell("2222-2222", 2020, 1)],
        )

    assert caught.value.issn_ls == ("1111-1111", "2222-2222")


# --- DemoCube --------------------------------------------------------------------------------


def _cube(rows: list[dict[str, Any]]) -> DemoCube:
    return DemoCube(
        snapshot=SnapshotRef.model_validate(SNAPSHOT),
        export_id="2-1",
        params=TrendParams.model_validate(PARAMS),
        rows=tuple(CubeRow.model_validate(row) for row in rows),
    )


def _row(
    dim: str, n: int, key_a: str | None = None, key_b: str | None = None, *, year: int = 2024
) -> dict[str, Any]:
    return {"journal": "misq", "year": year, "dim": dim, "key_a": key_a, "key_b": key_b, "n": n}


GOOD_CELL = [
    _row("total", 4),
    _row("with_abstract", 3),
    _row("pending_classification", 1),
    _row("topic", 3, "e_commerce"),
    _row("topic", 2, "erp"),
    _row("topic_pair", 2, "e_commerce", "erp"),
    _row("method", 4, "survey_sem"),
]


def test_demo_cube_accepts_all_six_kinds() -> None:
    assert len(_cube(GOOD_CELL).rows) == 7


def _replace(position: int, row: dict[str, Any]) -> list[dict[str, Any]]:
    return [*GOOD_CELL[:position], row, *GOOD_CELL[position + 1 :]]


@pytest.mark.parametrize(
    "rows",
    [
        _replace(3, _row("topic", 5, "e_commerce")),
        _replace(6, _row("method", 5, "survey_sem")),
        _replace(2, _row("pending_classification", 5)),
        _replace(3, _row("topic", 0, "e_commerce")),
        _replace(2, _row("pending_classification", 0)),
        [*GOOD_CELL, _row("topic", 1, "e_commerce")],
        [
            *GOOD_CELL,
            _row("topic_pair", 1, "erp", "unclassified"),
            _row("topic", 1, "unclassified"),
        ],
        _replace(5, _row("topic_pair", 3, "e_commerce", "erp")),
        [*GOOD_CELL, _row("topic_pair", 1, "erp", "health_it")],
        [*GOOD_CELL, _row("topic", 1, "erp", year=2025)],
        [*GOOD_CELL, _row("pending_classification", 1, year=2025)],
        _replace(2, _row("pending_classification", 2)),
    ],
    ids=[
        "主題篇數比 total 多",
        "方法篇數比 total 多",
        "還沒分類比 total 多",
        "主題 0 篇",
        "還沒分類 0 篇",
        "同一個主題重複",
        "組合含 unclassified",
        "組合比主題多",
        "組合的主題沒有 topic 列",
        "有主題卻沒有 total 的格",
        "有還沒分類卻沒有 total 的格",
        "還沒分類加主題比 total 多",
    ],
)
def test_demo_cube_rejects_bad_topic_rows(rows: list[dict[str, Any]]) -> None:
    with pytest.raises(ValidationError):
        _cube(rows)


# --- 重算（範例資料）-------------------------------------------------------------------------


def _files() -> dict[str, bytes]:
    return {
        path.relative_to(PREVIEW).as_posix(): path.read_bytes()
        for path in sorted(PREVIEW.rglob("*"))
        if path.is_file()
    }


def _cube_problems(files: dict[str, bytes]) -> list[str]:
    ids = [uuid.UUID(paper_id) for paper_id in json.loads(_files()[INDEX])["id"]]
    problems = check_demo_files(
        files, full_paper_ids=ids, forbidden=[], eligible_paper_ids=ids, journal_keys=JOURNAL_KEYS
    )
    return [problem for problem in problems if problem.startswith(CUBE)]


def _recount_only(files: dict[str, bytes]) -> list[str]:
    return [problem for problem in _cube_problems(files) if "白名單模型" not in problem]


def _edit(files: dict[str, bytes], path: str, change: Callable[[Any], None]) -> dict[str, bytes]:
    data = json.loads(files[path])
    change(data)
    return {**files, path: json.dumps(data, ensure_ascii=False).encode("utf-8")}


def _first(data: dict[str, Any], dim: str) -> dict[str, Any]:
    return next(row for row in data["rows"] if row["dim"] == dim)


def test_preview_has_every_topic_kind_and_hidden_labels() -> None:
    # 前提：範例裡四種主題類的列都有、也有標籤不公開的論文（下面改壞才改得到東西）。
    rows = json.loads(_files()[CUBE])["rows"]
    index = json.loads(_files()[INDEX])

    assert {"pending_classification", "topic", "topic_pair", "method"} <= {
        row["dim"] for row in rows
    }
    assert None in index["classification_state"]
    assert _cube_problems(_files()) == []


def test_every_preview_cell_keeps_total_equal_to_topic_plus_pending_plus_hidden() -> None:
    # 示範站的等式（ADR-0074）：同一格 total ＝ 有主題的 ＋ 還沒分類 ＋ 標籤不公開的。「有主題」與
    # 「標籤不公開」直接數索引（不經過重算的函式），還沒分類用 cube.json 的列。
    files = _files()
    rows = json.loads(files[CUBE])["rows"]
    index = json.loads(files[INDEX])
    with_topic: Counter[tuple[str, int]] = Counter()
    hidden: Counter[tuple[str, int]] = Counter()
    for journal, year, state, topics in zip(
        index["journal"], index["year"], index["classification_state"], index["topics"], strict=True
    ):
        if state is None:
            hidden[(journal, year)] += 1
        elif topics:
            with_topic[(journal, year)] += 1
    pending = {
        (row["journal"], row["year"]): row["n"]
        for row in rows
        if row["dim"] == "pending_classification"
    }
    totals = {(row["journal"], row["year"]): row["n"] for row in rows if row["dim"] == "total"}

    assert sum(hidden.values()) > 0
    for slot, total in totals.items():
        assert total == with_topic[slot] + pending.get(slot, 0) + hidden[slot], slot


def _bump_first(dim: str) -> Callable[[Any], None]:
    def change(data: dict[str, Any]) -> None:
        _first(data, dim)["n"] += 1

    return change


def _drop_first(dim: str) -> Callable[[Any], None]:
    def change(data: dict[str, Any]) -> None:
        data["rows"].remove(_first(data, dim))

    return change


@pytest.mark.parametrize(
    ("change", "dim"),
    [
        (_bump_first("topic_pair"), "topic_pair"),
        (_drop_first("topic_pair"), "topic_pair"),
        (_bump_first("topic"), "topic"),
        (_bump_first("method"), "method"),
        (_bump_first("pending_classification"), "pending_classification"),
        (_drop_first("pending_classification"), "pending_classification"),
    ],
    ids=[
        "組合多一篇",
        "少一列組合",
        "主題多一篇",
        "方法多一篇",
        "還沒分類多一篇",
        "少一列還沒分類",
    ],
)
def test_topic_rows_that_do_not_match_the_index_fail(
    change: Callable[[Any], None], dim: str
) -> None:
    problems = _recount_only(_edit(_files(), CUBE, change))

    assert len(problems) == 1
    assert f"的 {dim} 列和 papers-index.json 重算的不同" in problems[0]


def test_a_pair_with_unclassified_is_not_in_the_recount() -> None:
    # 示範站多列一格含 unclassified 的組合（模型另外擋）：索引重算不會有這一列，重算也擋下。
    def add(data: dict[str, Any]) -> None:
        row = _first(data, "topic_pair")
        data["rows"].append({**row, "key_a": row["key_b"], "key_b": "unclassified"})

    problems = _recount_only(_edit(_files(), CUBE, add))

    assert problems == [
        problem for problem in problems if "papers-index.json 沒有這一列，cube.json 列了" in problem
    ]
    assert len(problems) == 1


def test_a_hidden_paper_counted_in_the_index_changes_the_recount() -> None:
    # 反過來：索引裡一篇標籤不公開（classification_state 是 null）的論文被改成公開而且有主題，
    # cube.json 不變：重算會多出那一格的主題，對不上。
    def reveal(data: dict[str, Any]) -> None:
        position = data["classification_state"].index(None)
        data["classification_state"][position] = "ready"
        data["topics"][position] = ["erp"]

    problems = _recount_only(_edit(_files(), INDEX, reveal))

    assert any("的 topic 列和 papers-index.json 重算的不同" in problem for problem in problems)


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        (lambda data: _first(data, "topic").update(key_b="erp"), "有一列的 key 和種類對不上"),
        (lambda data: _first(data, "topic_pair").update(key_b=None), "有一列的 key 和種類對不上"),
        (
            lambda data: _first(data, "topic_pair").update(
                key_a=_first(data, "topic_pair")["key_b"], key_b=_first(data, "topic_pair")["key_a"]
            ),
            "有一列的 key 和種類對不上",
        ),
        (
            lambda data: _first(data, "pending_classification").update(key_a="x"),
            "有一列的 key 和種類對不上",
        ),
        (lambda data: data["rows"].append(dict(_first(data, "topic"))), "同一格的同一種列重複"),
        (
            lambda data: data["rows"].append({**_first(data, "topic"), "year": 1999}),
            "有一格缺 total 或 with_abstract 的列",
        ),
        (lambda data: _first(data, "topic").update(dim=["topic"]), "有認不得的種類的列"),
        (lambda data: _first(data, "topic").update(dim={"topic": 1}), "有認不得的種類的列"),
    ],
    ids=[
        "topic 帶 key_b",
        "topic_pair 少 key_b",
        "topic_pair 順序反了",
        "還沒分類帶 key",
        "主題列重複",
        "只有主題列的格",
        "種類是陣列",
        "種類是物件",
    ],
)
def test_topic_row_shapes_fail_the_recount(change: Callable[[Any], None], reason: str) -> None:
    problems = _recount_only(_edit(_files(), CUBE, change))

    assert problems == [f"{CUBE}：無法和 papers-index.json 對照重算（{reason}）"]


def test_a_planted_key_is_never_echoed() -> None:
    secret = "secret_member_note"

    def plant(data: dict[str, Any]) -> None:
        _first(data, "topic")["key_a"] = secret

    edited = _edit(_files(), CUBE, plant)
    problems = _cube_problems(edited)

    assert _recount_only(edited)  # 重算這條路真的有走到
    assert all(secret not in problem for problem in problems)


def test_a_planted_key_in_the_index_is_never_echoed() -> None:
    secret = "secret_member_note"

    def plant(data: dict[str, Any]) -> None:
        position = data["topics"].index(next(t for t in data["topics"] if t))
        data["topics"][position] = [*data["topics"][position], secret]
        data["methods"][position] = [secret]

    edited = _edit(_files(), INDEX, plant)
    ids = [uuid.UUID(paper_id) for paper_id in json.loads(_files()[INDEX])["id"]]
    every_problem = check_demo_files(
        edited, full_paper_ids=ids, forbidden=[], eligible_paper_ids=ids, journal_keys=JOURNAL_KEYS
    )
    recount = _recount_only(edited)

    # 重算真的報了主題與方法的差異（多出來的那個 key 在 cube.json 沒有列）。
    assert any(
        " 的 topic 列和 papers-index.json 重算的不同（cube.json 沒有這一列" in p for p in recount
    )
    assert any(
        " 的 method 列和 papers-index.json 重算的不同（cube.json 沒有這一列" in p for p in recount
    )
    assert every_problem
    assert all(secret not in problem for problem in every_problem)


def _public_position(data: dict[str, Any], match: Callable[[Any], bool]) -> int:
    return next(
        position
        for position, (state, topics) in enumerate(
            zip(data["classification_state"], data["topics"], strict=True)
        )
        if state is not None and match(topics)
    )


def test_the_recount_leaves_unclassified_out_of_pairs() -> None:
    # 不正常的資料：一篇公開論文的主題同時有別的主題和 unclassified。重算的 topic 列會多一篇
    # unclassified（方塊沒改，所以對不上），但不會產生含 unclassified 的組合。
    def add_unclassified(data: dict[str, Any]) -> None:
        position = _public_position(
            data, lambda topics: bool(topics) and "unclassified" not in topics
        )
        data["topics"][position] = [*data["topics"][position], "unclassified"]

    problems = _recount_only(_edit(_files(), INDEX, add_unclassified))

    assert any(" 的 topic 列和 papers-index.json 重算的不同" in problem for problem in problems)
    assert not any(" 的 topic_pair 列" in problem for problem in problems)


def test_an_empty_topic_list_counts_as_pending_like_null() -> None:
    # 還沒分類的論文：topics 是 null 改成空陣列，重算結果一樣。
    def empty(data: dict[str, Any]) -> None:
        data["topics"][_public_position(data, lambda topics: topics is None)] = []

    assert _recount_only(_edit(_files(), INDEX, empty)) == []


def test_a_hidden_paper_made_public_without_topics_changes_pending() -> None:
    # 標籤不公開的論文只把 classification_state 改成非 null（topics 仍是 null）：
    # 重算多一篇還沒分類。
    index = json.loads(_files()[INDEX])
    position = index["classification_state"].index(None)
    journal, year = index["journal"][position], index["year"][position]
    before = next(
        (
            row["n"]
            for row in json.loads(_files()[CUBE])["rows"]
            if (row["journal"], row["year"], row["dim"])
            == (journal, year, "pending_classification")
        ),
        None,
    )

    def reveal(data: dict[str, Any]) -> None:
        data["classification_state"][position] = "pending_batch"

    problems = _recount_only(_edit(_files(), INDEX, reveal))

    # 只有那一格的還沒分類對不上，而且重算剛好多一篇。
    detail = (
        "cube.json 沒有這一列，papers-index.json 有 1 篇"
        if before is None
        else f"{before}／{before + 1}"
    )
    assert problems == [
        f"{CUBE}：{journal} {year} 的 pending_classification 列和 papers-index.json 重算的不同"
        f"（{detail}）"
    ]


def test_the_demo_cube_whitelist_names_every_kind_on_purpose() -> None:
    # 示範站收的種類明確列出來；CubeDim 多一種時這條會紅，要決定示範站收不收。
    from radar.domain.demo_export import _DEMO_CUBE_DIMS

    assert {
        CubeDim.TOTAL,
        CubeDim.WITH_ABSTRACT,
        CubeDim.PENDING_CLASSIFICATION,
        CubeDim.TOPIC,
        CubeDim.TOPIC_PAIR,
        CubeDim.METHOD,
    } == _DEMO_CUBE_DIMS
    assert set(_DEMO_CUBE_DIMS) == set(CubeDim)


@pytest.mark.parametrize("column", ["classification_state", "topics", "methods"])
def test_a_badly_shaped_classification_column_fails_the_recount(column: str) -> None:
    def plant(data: dict[str, Any]) -> None:
        data[column][0] = 7

    problems = _recount_only(_edit(_files(), INDEX, plant))

    assert f"{CUBE}：無法和 papers-index.json 對照重算（欄位的形狀不對）" in problems


@pytest.mark.parametrize(
    ("column", "value"),
    [
        ("classification_provenance", 0),
        ("topics", ["erp"]),
        ("methods", ["survey_sem"]),
        ("topics_verified", True),
        ("methods_verified", False),
    ],
)
def test_a_hidden_paper_with_labels_in_the_index_is_rejected(column: str, value: Any) -> None:
    # 標籤不公開（classification_state 是 null）的論文在索引裡帶了標籤欄的值，cube.json 不變：
    # 重算照樣略過它（方塊對得上），所以要由索引的白名單模型擋下，而且原因不印那個值。
    def leak(data: dict[str, Any]) -> None:
        data[column][data["classification_state"].index(None)] = value

    files = _edit(_files(), INDEX, leak)
    ids = [uuid.UUID(paper_id) for paper_id in json.loads(_files()[INDEX])["id"]]
    problems = check_demo_files(
        files, full_paper_ids=ids, forbidden=[], eligible_paper_ids=ids, journal_keys=JOURNAL_KEYS
    )

    assert f"{INDEX}：不符合白名單模型 DemoPapersIndex" in [p.split("（")[0] for p in problems]
    assert _recount_only(files) == []
    planted = value if isinstance(value, list) else []
    assert all(key not in problem for key in planted for problem in problems)
