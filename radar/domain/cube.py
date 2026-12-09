"""計數方塊：把 `repo/stats.py` 數出來的最細計數換成計數方塊的列（AD-5、AD-19、
ADR-0011「計數方塊」）。

- `paper` 只存 ISSN-L；期刊代號在設定裡，`repo` 不讀設定（AD-1），所以在這裡用 services 傳進來的
  `JournalsConfig` 換。設定裡沒有的 ISSN-L 直接報錯，不默默少算。
- 產生 `total`、`with_abstract`（`CountedCell`）、`topic`、`method`（`CountedKeyCell`，Story
  3.13），以及 `topic_pair`（`CountedPairCell`）、`pending_classification`（`CountedPendingCell`，
  Story 9.2、ADR-0074）。後兩種各自另開類別，不擴充 `CountedKeyCell`。
"""

from collections.abc import Iterable
from dataclasses import dataclass

from radar.domain.contracts import CubeDim, CubeRow
from radar.domain.domain_config import JournalsConfig
from radar.domain.papers import AbstractSource
from radar.domain.taxonomy import UNCLASSIFIED


@dataclass(frozen=True)
class CountedCell:
    """`repo/stats.py` 回傳的最細計數：某本期刊、某一年、目前的摘要來自哪裡，有幾篇。

    `abstract_source` 是 None 表示沒有目前的摘要（`paper_abstract` 沒有 `is_current` 那一筆）。
    """

    journal_issn_l: str
    year: int
    abstract_source: AbstractSource | None
    n: int


_KEY_DIMS = frozenset({CubeDim.TOPIC, CubeDim.METHOD})


@dataclass(frozen=True)
class CountedKeyCell:
    """`repo/stats.list_cube_key_counts` 回傳的計數：某本期刊、某一年，有效分類有這個主題（或方法）
    的篇數（Story 3.13）。`dim` 只能是 `topic` 或 `method`；`key` 是分類表的代號，主題可以是
    `unclassified`。

    Raises:
        ValueError: `dim` 不是 `topic` 或 `method`。
    """

    journal_issn_l: str
    year: int
    dim: CubeDim
    key: str
    n: int

    def __post_init__(self) -> None:
        dim = CubeDim(self.dim)
        if dim not in _KEY_DIMS:
            raise ValueError(f"CountedKeyCell 的 dim 只能是 topic 或 method（現在是 {dim}）")
        object.__setattr__(self, "dim", dim)


@dataclass(frozen=True)
class CountedPairCell:
    """`repo/stats.list_cube_topic_pair_counts`（與示範站的版本）回傳的計數：某本期刊、某一年，有效
    分類同時有主題 `key_a` 與 `key_b` 的篇數（Story 9.2、ADR-0011「計數方塊」、ADR-0074）。

    `key_a` 排在 `key_b` 前面（"C" 定序，和 Python 的字串比較一樣、不能相同）；兩個都不是
    `unclassified`。一篇有三個主題就算進三格組合。

    Raises:
        ValueError: `key_a` 沒有排在 `key_b` 前面，或其中一個是 `unclassified`。
    """

    journal_issn_l: str
    year: int
    key_a: str
    key_b: str
    n: int

    def __post_init__(self) -> None:
        if not self.key_a < self.key_b:
            raise ValueError("CountedPairCell 的 key_a 要排在 key_b 前面（字母順序、不能相同）")
        if UNCLASSIFIED in (self.key_a, self.key_b):
            raise ValueError("主題組合不含 unclassified")


@dataclass(frozen=True)
class CountedPendingCell:
    """`repo/stats.list_cube_pending_counts`（與示範站的版本）回傳的計數：某本期刊、某一年，算數的
    論文裡有效分類沒有任何主題 key 的篇數（還沒分類；AI 分類失敗、只有被拒收那一筆的也算；有效主題是
    `unclassified` 的不算，Story 9.2、ADR-0074）。
    """

    journal_issn_l: str
    year: int
    n: int


class UnknownJournalError(Exception):
    """計數裡有設定（`config/journals.yaml`）沒有的期刊。"""

    def __init__(self, issn_ls: Iterable[str]) -> None:
        self.issn_ls: tuple[str, ...] = tuple(sorted(set(issn_ls)))
        super().__init__(f"計數裡有設定沒有的期刊（ISSN-L：{'、'.join(self.issn_ls)}）")


def build_cube_rows(
    cells: Iterable[CountedCell],
    journals: JournalsConfig,
    *,
    key_cells: Iterable[CountedKeyCell] = (),
    pair_cells: Iterable[CountedPairCell] = (),
    pending_cells: Iterable[CountedPendingCell] = (),
) -> tuple[CubeRow, ...]:
    """每個出現過的（期刊, 年份）產生 `total`（全部加總）與 `with_abstract`（有目前的摘要的加總，
    0 也產生）兩列；有傳 `pending_cells` 時接著一列 `pending_classification`（加總，0 篇不產生）；
    有傳 `key_cells` 時是每個主題一列（`topic`）；有傳 `pair_cells` 時是每個主題組合一列
    （`topic_pair`）；最後是每個方法一列（`method`）。`topic`、`method` 依 key、`topic_pair` 依
    （`key_a`, `key_b`）的 "C" 定序（Python 的字串排序）。沒有論文的 key、組合不產生列；同一格重複的
    計數加總。沒傳的種類不產生列（預設都是空的）。

    排序：期刊照設定的順序、年份遞增、同一格依 `total`、`with_abstract`、`pending_classification`、
    `topic`、`topic_pair`、`method`（`CubeDim` 的順序）。

    Raises:
        UnknownJournalError: `cells`、`key_cells`、`pair_cells` 或 `pending_cells` 有設定裡沒有的
            ISSN-L（列出全部）。
    """
    key_of = {journal.issn_l: journal.key for journal in journals.journals}
    order = {journal.key: index for index, journal in enumerate(journals.journals)}
    totals: dict[tuple[str, int], int] = {}
    with_abstract: dict[tuple[str, int], int] = {}
    keyed: dict[tuple[str, int], dict[tuple[CubeDim, str, str | None], int]] = {}
    unknown: set[str] = set()

    def slot_of(issn_l: str, year: int) -> tuple[str, int] | None:
        key = key_of.get(issn_l)
        if key is None:
            unknown.add(issn_l)
            return None
        return (key, year)

    def add(slot: tuple[str, int], cell_key: tuple[CubeDim, str, str | None], n: int) -> None:
        counts = keyed.setdefault(slot, {})
        counts[cell_key] = counts.get(cell_key, 0) + n

    for cell in cells:
        slot = slot_of(cell.journal_issn_l, cell.year)
        if slot is None:
            continue
        totals[slot] = totals.get(slot, 0) + cell.n
        with_abstract[slot] = with_abstract.get(slot, 0)
        if cell.abstract_source is not None:
            with_abstract[slot] += cell.n
    pending: dict[tuple[str, int], int] = {}
    for pending_cell in pending_cells:
        slot = slot_of(pending_cell.journal_issn_l, pending_cell.year)
        if slot is not None:
            pending[slot] = pending.get(slot, 0) + pending_cell.n
    for key_cell in key_cells:
        slot = slot_of(key_cell.journal_issn_l, key_cell.year)
        if slot is not None:
            add(slot, (key_cell.dim, key_cell.key, None), key_cell.n)
    for pair_cell in pair_cells:
        slot = slot_of(pair_cell.journal_issn_l, pair_cell.year)
        if slot is not None:
            add(slot, (CubeDim.TOPIC_PAIR, pair_cell.key_a, pair_cell.key_b), pair_cell.n)
    if unknown:
        raise UnknownJournalError(unknown)
    rows: list[CubeRow] = []
    for journal, year in sorted(
        totals.keys() | keyed.keys() | pending.keys(), key=lambda slot: (order[slot[0]], slot[1])
    ):
        if (journal, year) in totals:
            rows.append(
                CubeRow(journal=journal, year=year, dim=CubeDim.TOTAL, n=totals[journal, year])
            )
            rows.append(
                CubeRow(
                    journal=journal,
                    year=year,
                    dim=CubeDim.WITH_ABSTRACT,
                    n=with_abstract[journal, year],
                )
            )
        if pending.get((journal, year), 0) > 0:
            rows.append(
                CubeRow(
                    journal=journal,
                    year=year,
                    dim=CubeDim.PENDING_CLASSIFICATION,
                    n=pending[journal, year],
                )
            )
        counts = keyed.get((journal, year), {})
        for dim in (CubeDim.TOPIC, CubeDim.TOPIC_PAIR, CubeDim.METHOD):
            rows += [
                CubeRow(journal=journal, year=year, dim=dim, key_a=key_a, key_b=key_b, n=n)
                for (cell_dim, key_a, key_b), n in sorted(
                    counts.items(), key=lambda item: (item[0][1], item[0][2] or "")
                )
                if cell_dim is dim
            ]
    return tuple(rows)
