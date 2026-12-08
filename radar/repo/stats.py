"""統計查詢（AD-5、ADR-0011「哪些論文算數」「計數方塊」、ADR-0027）：只讀，不寫任何表。

- 所有統計只從 view `counted_paper` 出發（`in_scope`、沒有 `excluded_reason`、`first_snapshot_id`
  指向已發佈的快照），不直接查 `paper`、不 import `radar.repo.papers`。統計查詢只准放在這裡
  （及之後的 `relations.py`、`keyword_stats.py`），架構測試守著
  （`tests/arch/test_stats_queries.py`）。
- **每年全部篇數只有一個查詢**：`list_cube_counts`。之後 `relations.py`、`keyword_stats.py` 要分母時
  呼叫它，不另外數。
- 計數方塊的 `topic`、`method` 格由 `list_cube_key_counts` 數（Story 3.13）：「論文有這個 key」用
  `repo/paper_filters.CLASSIFICATION_KEYS`，和找論文清單的主題、方法條件是同一個片段。
- 計數方塊的 `topic_pair`、`pending_classification` 格（Story 9.2、ADR-0074）：
  `list_cube_topic_pair_counts`、`list_cube_pending_counts`，「論文有這個主題」一樣用
  `CLASSIFICATION_KEYS`。每個（期刊, 年份）守住：`total` ＝ 至少有一個主題 key 的篇數 ＋
  `pending_classification`。
- 示範站（`cube.json`）的主題類四種列只算分類標籤公開的論文（`labels_allowed`：沒有目前的摘要，或
  目前的摘要來源在 `domain/demo_export.DEMO_LABEL_ABSTRACT_SOURCES`；只有這一份清單）：
  `list_demo_cube_key_counts`、`list_demo_cube_topic_pair_counts`、`list_demo_cube_pending_counts`。
  標籤不公開的論文照樣算進 `total`、`with_abstract`（`list_cube_counts`）。
- 「有摘要」只看 `paper_abstract` 裡 `is_current` 的那一筆（AD-7；同一篇最多一筆，部分唯一索引
  保證），所以左接之後每篇論文仍只有一列。
- 數字每次讀取時當場算（ADR-0011「乙」），不存。
"""

from collections.abc import Sequence
from typing import Any

from sqlalchemy import Connection, text

from radar.domain.contracts import CubeDim
from radar.domain.cube import CountedCell, CountedKeyCell, CountedPairCell, CountedPendingCell
from radar.domain.demo_export import DEMO_LABEL_ABSTRACT_SOURCES
from radar.domain.papers import AbstractSource
from radar.domain.taxonomy import UNCLASSIFIED, TaxonomyField
from radar.domain.viewer import PublicViewer, Viewer
from radar.repo.paper_filters import CLASSIFICATION_KEYS
from radar.repo.visibility import visible_papers


def list_cube_counts(viewer: Viewer, connection: Connection) -> list[CountedCell]:
    """`viewer` 看得到的算數論文，依（期刊 ISSN-L, 出版年, 目前的摘要來源）數篇數。

    沒有目前的摘要的論文，來源是 None。排序：ISSN-L、年份、來源（None 在最後）。
    """
    condition = visible_papers(viewer, alias="c")
    rows = connection.execute(
        text(
            "SELECT c.journal_issn_l, c.publication_year, a.source, count(*)"
            " FROM counted_paper AS c"
            " LEFT JOIN paper_abstract AS a ON a.paper_id = c.id AND a.is_current"
            f" WHERE {condition}"
            " GROUP BY 1, 2, 3"
            " ORDER BY 1, 2, 3"
        )
    ).all()
    return [
        CountedCell(
            journal_issn_l=str(issn_l),
            year=int(year),
            abstract_source=None if source is None else AbstractSource(source),
            n=int(n),
        )
        for issn_l, year, source, n in rows
    ]


def list_cube_key_counts(viewer: Viewer, connection: Connection) -> list[CountedKeyCell]:
    """`viewer` 看得到的算數論文，依（期刊 ISSN-L, 出版年, 主題或方法, key）數篇數（有效分類，
    人修正過的值優先）。

    一篇有幾個主題就算進幾格；主題的 `unclassified` 也是一格；沒有分類、沒有方法的論文不產生那一種
    的格。排序：ISSN-L、年份、`topic` 在 `method` 前、key（"C" 定序）。
    """
    condition = visible_papers(viewer, alias="c")
    rows = connection.execute(
        text(
            "SELECT c.journal_issn_l, c.publication_year, classification_key.field,"
            " classification_key.key, count(*)"
            " FROM counted_paper AS c"
            f" JOIN ({CLASSIFICATION_KEYS}) AS classification_key"
            " ON classification_key.paper_id = c.id"
            f" WHERE {condition} AND classification_key.field IN (:topic, :method)"
            " GROUP BY 1, 2, 3, 4"
            # topic 排在 method 前（字母順序倒過來）；key 用 "C" 定序（和 Python 的排序一樣）。
            " ORDER BY 1, 2, classification_key.field DESC,"
            ' classification_key.key COLLATE "C"'
        ),
        {"topic": TaxonomyField.TOPIC.value, "method": TaxonomyField.METHOD.value},
    ).all()
    return [
        CountedKeyCell(
            journal_issn_l=str(issn_l),
            year=int(year),
            dim=CubeDim(field),
            key=str(key),
            n=int(n),
        )
        for issn_l, year, field, key, n in rows
    ]


# 示範站：分類標籤公開的論文（`DemoPaperFacts.labels_allowed` 的 SQL 寫法）。沒有目前的摘要，或
# 目前的摘要來源在 `:label_sources`（`DEMO_LABEL_ABSTRACT_SOURCES`）；同一篇最多一筆目前的摘要
# （部分唯一索引），所以「沒有一筆目前的摘要的來源不在清單裡」就是 `labels_allowed`。
_LABELS_PUBLIC = (
    "NOT EXISTS (SELECT 1 FROM paper_abstract AS label_abstract"
    " WHERE label_abstract.paper_id = c.id AND label_abstract.is_current"
    " AND label_abstract.source <> ALL(:label_sources))"
)


def _label_params() -> dict[str, Any]:
    return {"label_sources": sorted(source.value for source in DEMO_LABEL_ABSTRACT_SOURCES)}


def _label_condition(visible: str, *, labels_public_only: bool) -> str:
    return f"{visible} AND {_LABELS_PUBLIC}" if labels_public_only else visible


def _topic_pair_sql(visible: str, *, labels_public_only: bool) -> str:
    """主題組合的查詢；`visible` 是呼叫的一方用 `visible_papers(viewer, alias="c")` 組好的條件。"""
    condition = _label_condition(visible, labels_public_only=labels_public_only)
    return (
        "SELECT c.journal_issn_l, c.publication_year, topic_a.key, topic_b.key, count(*)"
        " FROM counted_paper AS c"
        f" JOIN ({CLASSIFICATION_KEYS}) AS topic_a ON topic_a.paper_id = c.id"
        f" JOIN ({CLASSIFICATION_KEYS}) AS topic_b ON topic_b.paper_id = c.id"
        f" WHERE {condition}"
        " AND topic_a.field = :topic AND topic_b.field = :topic"
        ' AND topic_a.key COLLATE "C" < topic_b.key COLLATE "C"'
        " AND topic_a.key <> :unclassified AND topic_b.key <> :unclassified"
        " GROUP BY 1, 2, 3, 4"
        ' ORDER BY 1, 2, topic_a.key COLLATE "C", topic_b.key COLLATE "C"'
    )


def _topic_pair_params(*, labels_public_only: bool) -> dict[str, Any]:
    return {
        "topic": TaxonomyField.TOPIC.value,
        "unclassified": UNCLASSIFIED,
        **(_label_params() if labels_public_only else {}),
    }


def _pair_cells(rows: Sequence[Sequence[Any]]) -> list[CountedPairCell]:
    return [
        CountedPairCell(
            journal_issn_l=str(issn_l), year=int(year), key_a=str(key_a), key_b=str(key_b), n=int(n)
        )
        for issn_l, year, key_a, key_b, n in rows
    ]


def _pending_sql(visible: str, *, labels_public_only: bool) -> str:
    """還沒分類的查詢；`visible` 是呼叫的一方用 `visible_papers(viewer, alias="c")` 組好的條件。"""
    condition = _label_condition(visible, labels_public_only=labels_public_only)
    # 篇數 − 有主題 key 的篇數，用和 `list_cube_key_counts` 一樣的 JOIN 形狀。不用
    # `NOT EXISTS`：大量寫入後統計資訊還沒更新時，規劃器會選巢狀迴圈反連接、每篇重算一次
    # 有效分類的 view，1 萬篇就超過 `statement_timeout`（Story 9.2 量測）。
    pending = "count(DISTINCT c.id) - count(DISTINCT classification_key.paper_id)"
    return (
        f"SELECT c.journal_issn_l, c.publication_year, {pending}"
        " FROM counted_paper AS c"
        f" LEFT JOIN ({CLASSIFICATION_KEYS}) AS classification_key"
        " ON classification_key.paper_id = c.id AND classification_key.field = :topic"
        f" WHERE {condition}"
        " GROUP BY 1, 2"
        f" HAVING {pending} > 0"
        " ORDER BY 1, 2"
    )


def _pending_params(*, labels_public_only: bool) -> dict[str, Any]:
    return {"topic": TaxonomyField.TOPIC.value, **(_label_params() if labels_public_only else {})}


def _pending_cells(rows: Sequence[Sequence[Any]]) -> list[CountedPendingCell]:
    return [
        CountedPendingCell(journal_issn_l=str(issn_l), year=int(year), n=int(n))
        for issn_l, year, n in rows
    ]


def list_cube_topic_pair_counts(viewer: Viewer, connection: Connection) -> list[CountedPairCell]:
    """`viewer` 看得到的算數論文，依（期刊 ISSN-L, 出版年, 主題 A, 主題 B）數篇數（有效分類，人修正
    過的值優先；Story 9.2、ADR-0011「計數方塊」、ADR-0074）。

    同一篇的每兩個不同主題算一格（三個主題算三格）；`key_a` 排在 `key_b` 前面（"C" 定序）；
    `unclassified` 不進任何組合。只有一個主題、沒有分類的論文不產生組合。排序：ISSN-L、年份、
    `key_a`、`key_b`（"C" 定序）。
    """
    condition = visible_papers(viewer, alias="c")
    rows = connection.execute(
        text(_topic_pair_sql(condition, labels_public_only=False)),
        _topic_pair_params(labels_public_only=False),
    ).all()
    return _pair_cells(rows)


def list_cube_pending_counts(viewer: Viewer, connection: Connection) -> list[CountedPendingCell]:
    """`viewer` 看得到的算數論文，依（期刊 ISSN-L, 出版年）數還沒分類的篇數：有效分類沒有任何
    主題 key（沒有分類產出、AI 分類失敗只有被拒收那一筆、主題的有效值是空的都算；有效主題是
    `unclassified` 的不算；Story 9.2、ADR-0074）。0 篇的（期刊, 年份）沒有列。排序：ISSN-L、年份。
    """
    condition = visible_papers(viewer, alias="c")
    rows = connection.execute(
        text(_pending_sql(condition, labels_public_only=False)),
        _pending_params(labels_public_only=False),
    ).all()
    return _pending_cells(rows)


def list_demo_cube_key_counts(viewer: PublicViewer, connection: Connection) -> list[CountedKeyCell]:
    """示範站 `cube.json` 的 `topic`、`method` 格：和 `list_cube_key_counts` 同一個定義與排序，
    但只算分類標籤公開的論文（`labels_allowed`，ADR-0074）。"""
    condition = f"{visible_papers(viewer, alias='c')} AND {_LABELS_PUBLIC}"
    rows = connection.execute(
        text(
            "SELECT c.journal_issn_l, c.publication_year, classification_key.field,"
            " classification_key.key, count(*)"
            " FROM counted_paper AS c"
            f" JOIN ({CLASSIFICATION_KEYS}) AS classification_key"
            " ON classification_key.paper_id = c.id"
            f" WHERE {condition} AND classification_key.field IN (:topic, :method)"
            " GROUP BY 1, 2, 3, 4"
            " ORDER BY 1, 2, classification_key.field DESC,"
            ' classification_key.key COLLATE "C"'
        ),
        {
            "topic": TaxonomyField.TOPIC.value,
            "method": TaxonomyField.METHOD.value,
            **_label_params(),
        },
    ).all()
    return [
        CountedKeyCell(
            journal_issn_l=str(issn_l), year=int(year), dim=CubeDim(field), key=str(key), n=int(n)
        )
        for issn_l, year, field, key, n in rows
    ]


def list_demo_cube_topic_pair_counts(
    viewer: PublicViewer, connection: Connection
) -> list[CountedPairCell]:
    """示範站 `cube.json` 的 `topic_pair` 格：和 `list_cube_topic_pair_counts` 同一個定義與排序，但
    只算分類標籤公開的論文（ADR-0074）。"""
    condition = visible_papers(viewer, alias="c")
    rows = connection.execute(
        text(_topic_pair_sql(condition, labels_public_only=True)),
        _topic_pair_params(labels_public_only=True),
    ).all()
    return _pair_cells(rows)


def list_demo_cube_pending_counts(
    viewer: PublicViewer, connection: Connection
) -> list[CountedPendingCell]:
    """示範站 `cube.json` 的 `pending_classification` 格：和 `list_cube_pending_counts` 同一個定義，
    但只算分類標籤公開的論文（標籤不公開的論文既不算主題、也不算還沒分類，ADR-0074）。"""
    condition = visible_papers(viewer, alias="c")
    rows = connection.execute(
        text(_pending_sql(condition, labels_public_only=True)),
        _pending_params(labels_public_only=True),
    ).all()
    return _pending_cells(rows)
