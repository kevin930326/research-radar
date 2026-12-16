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
- 成員版的端點用 `list_cube_label_counts`：上面三種一句查詢一起算、有效分類只算一遍（ADR-0081）。
  每一種和各自的函式逐列相同；定義要改時兩邊一起改，
  `tests/integration/test_cube_label_counts.py` 守著。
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


def _label_counts_sql(visible: str) -> str:
    """三種計數的查詢；`visible` 是呼叫的一方用 `visible_papers(viewer, alias="c")` 組好的條件。

    有效分類只展開一次：先湊成一篇一列（`paper_classification`：全部主題、全部方法），存起來，三種計數
    都從它數。論文與分類用 `UNION ALL` 疊起來再依論文分組，不用 JOIN：大量寫入後統計資訊還沒更新時，
    規劃器會把 JOIN（含 `NOT EXISTS`）選成巢狀迴圈，拖到超過 `statement_timeout`（ADR-0074、0081）。
    """
    return (
        "WITH paper_classification AS MATERIALIZED ("
        "SELECT part.id, max(part.journal_issn_l) AS journal_issn_l,"
        " max(part.publication_year) AS publication_year,"
        " array_agg(part.key) FILTER (WHERE part.field = :topic) AS topics,"
        " array_agg(part.key) FILTER (WHERE part.field = :method) AS methods"
        " FROM ("
        "SELECT c.id, c.journal_issn_l, c.publication_year, NULL AS field, NULL AS key,"
        " TRUE AS counted"
        f" FROM counted_paper AS c WHERE {visible}"
        " UNION ALL"
        " SELECT classification_key.paper_id, NULL, NULL, classification_key.field,"
        " classification_key.key, FALSE"
        f" FROM ({CLASSIFICATION_KEYS}) AS classification_key"
        # 只有分類、不是看得到的算數論文的那幾篇不要。
        ") AS part GROUP BY part.id HAVING bool_or(part.counted))"
        " SELECT :topic AS dim, p.journal_issn_l, p.publication_year, topic.key AS key_a,"
        " NULL AS key_b, count(*) AS n"
        " FROM paper_classification AS p CROSS JOIN LATERAL unnest(p.topics) AS topic(key)"
        " GROUP BY 2, 3, 4"
        " UNION ALL"
        " SELECT :method, p.journal_issn_l, p.publication_year, method.key, NULL, count(*)"
        " FROM paper_classification AS p CROSS JOIN LATERAL unnest(p.methods) AS method(key)"
        " GROUP BY 2, 3, 4"
        " UNION ALL"
        " SELECT :topic_pair, p.journal_issn_l, p.publication_year, topic_a.key, topic_b.key,"
        " count(*)"
        " FROM paper_classification AS p CROSS JOIN LATERAL unnest(p.topics) AS topic_a(key)"
        " CROSS JOIN LATERAL unnest(p.topics) AS topic_b(key)"
        ' WHERE topic_a.key COLLATE "C" < topic_b.key COLLATE "C"'
        " AND topic_a.key <> :unclassified AND topic_b.key <> :unclassified"
        " GROUP BY 2, 3, 4, 5"
        " UNION ALL"
        " SELECT :pending, p.journal_issn_l, p.publication_year, NULL, NULL, count(*)"
        " FROM paper_classification AS p WHERE p.topics IS NULL"
        " GROUP BY 2, 3"
    )


def list_cube_label_counts(
    viewer: Viewer, connection: Connection
) -> tuple[list[CountedKeyCell], list[CountedPairCell], list[CountedPendingCell]]:
    """`viewer` 看得到的算數論文的主題與方法、主題組合、還沒分類三種計數，一句查詢、有效分類只算一遍
    （`GET /api/v1/cube` 用，ADR-0081）。定義與排序同上面各自的函式，逐列相同由
    `tests/integration/test_cube_label_counts.py` 守著。

    先在這個交易裡關掉 JIT（PostgreSQL 先把查詢編譯成機器碼再跑）：這句查詢編譯花的時間
    比省下的多。"""
    condition = visible_papers(viewer, alias="c")
    connection.execute(text("SELECT set_config('jit', 'off', true)"))
    rows = connection.execute(
        text(_label_counts_sql(condition)),
        {
            "topic": CubeDim.TOPIC.value,
            "method": CubeDim.METHOD.value,
            "topic_pair": CubeDim.TOPIC_PAIR.value,
            "pending": CubeDim.PENDING_CLASSIFICATION.value,
            "unclassified": UNCLASSIFIED,
        },
    ).all()
    keys: list[tuple[str, int, bool, str, int]] = []
    pairs: list[tuple[str, int, str, str, int]] = []
    pending: list[tuple[str, int, int]] = []
    for dim, issn_l, year, key_a, key_b, n in rows:
        if dim == CubeDim.TOPIC_PAIR:
            pairs.append((issn_l, year, key_a, key_b, n))
        elif dim == CubeDim.PENDING_CLASSIFICATION:
            pending.append((issn_l, year, n))
        else:
            keys.append((issn_l, year, dim == CubeDim.METHOD, key_a, n))
    # 排序在這裡做（Python 的字串比較就是 "C" 定序；ISSN-L 是固定寫法，和資料庫的排序一樣）。
    # `topic` 在 `method` 前：False 排在 True 前。
    key_cells = [
        CountedKeyCell(
            journal_issn_l=issn_l,
            year=year,
            dim=CubeDim.METHOD if is_method else CubeDim.TOPIC,
            key=key,
            n=n,
        )
        for issn_l, year, is_method, key, n in sorted(keys)
    ]
    return key_cells, _pair_cells(sorted(pairs)), _pending_cells(sorted(pending))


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
