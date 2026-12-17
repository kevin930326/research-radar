"""整批算的 `effective_classification`（遷移 0030、ADR-0081）和 0014 那一版逐列相同。

- 對照值是 0014 那段 view 的原文（`PER_PAPER`，一篇一篇查），和新的 view 在同一份資料上比，每一欄都
  比、欄位的順序與型別也比。先比列出來的每一種情況，再用 Hypothesis 隨機產生資料比。
- 單篇（`= :id`）與幾篇（`= ANY(…)`）的讀取，條件要推進 AI 值與人工修正兩邊、走索引，不會整張表
  算一遍：寫進 2,000 篇、更新統計資訊，用資料庫的預設設定看執行計畫。

資料直接用 SQL 寫（含正常流程寫不進去的值：沒排序、有重複的修正）。全是測試自己編的。
"""

import json
import uuid
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

import psycopg
import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from tests.database import TestDatabase, create_database, drop_database, migrate

# 遷移 0014 的原文（只拿掉 `CREATE VIEW … AS`）。
PER_PAPER = """
SELECT t.paper_id, t.field,
  COALESCE(latest.keys, ai.keys) AS keys,
  latest.keys IS NOT NULL AS human_verified,
  members.fix_member_count,
  members.members_disagree,
  ai.classification_id, ai.model, ai.input_kind, ai.generated_at,
  latest.created_at AS fixed_at
FROM (
  SELECT h.paper_id, f.field
  FROM classification AS h CROSS JOIN (VALUES ('topic'), ('method')) AS f(field)
  WHERE h.status = 'active' AND h.lang = 'zxx'
  UNION
  SELECT e.target_id, e.field
  FROM judgment_event AS e
  WHERE e.kind = 'classification_fix' AND e.target_type = 'paper'
) AS t
LEFT JOIN LATERAL (
  SELECT h.id AS classification_id, h.input_kind, h.created_at AS generated_at, r.model,
    ARRAY(
      SELECT l.key FROM classification_label AS l
      WHERE l.classification_id = h.id AND l.field = t.field
      ORDER BY l.key COLLATE "C"
    ) AS keys
  FROM classification AS h
  JOIN derivation_run AS r ON r.id = h.run_id
  WHERE h.paper_id = t.paper_id AND h.status = 'active' AND h.lang = 'zxx'
) AS ai ON TRUE
LEFT JOIN LATERAL (
  SELECT e.created_at,
    ARRAY(
      SELECT k.key FROM jsonb_array_elements_text(e.new_value) AS k(key)
      GROUP BY k.key ORDER BY k.key COLLATE "C"
    ) AS keys
  FROM judgment_event AS e
  WHERE e.kind = 'classification_fix' AND e.target_type = 'paper'
    AND e.target_id = t.paper_id AND e.field = t.field
  ORDER BY e.created_at DESC, e.id DESC
  LIMIT 1
) AS latest ON TRUE
LEFT JOIN LATERAL (
  SELECT count(*)::integer AS fix_member_count,
    count(DISTINCT newest.keys) > 1 AS members_disagree
  FROM (
    SELECT DISTINCT ON (e.member_id)
      ARRAY(
        SELECT k.key FROM jsonb_array_elements_text(e.new_value) AS k(key)
        GROUP BY k.key ORDER BY k.key COLLATE "C"
      ) AS keys
    FROM judgment_event AS e
    WHERE e.kind = 'classification_fix' AND e.target_type = 'paper'
      AND e.target_id = t.paper_id AND e.field = t.field
    ORDER BY e.member_id, e.created_at DESC, e.id DESC
  ) AS newest
) AS members ON TRUE
"""
COLUMNS = (
    "paper_id, field, keys, human_verified, fix_member_count, members_disagree,"
    " classification_id, model, input_kind, generated_at, fixed_at"
)
T0 = datetime(2026, 12, 1, 3, 0, tzinfo=UTC)
MEMBERS = tuple(uuid.UUID(int=0x7000_8000_0000_0000_0000 + n) for n in range(1, 4))


@dataclass(frozen=True)
class Ai:
    """一筆分類表頭與它的標籤。"""

    topics: tuple[str, ...] = ()
    methods: tuple[str, ...] = ()
    status: str = "active"
    lang: str = "zxx"


@dataclass(frozen=True)
class Fix:
    """一筆人工修正；`minute` 一樣就是時間相同（看 id）。"""

    member: int
    field: str
    keys: tuple[str, ...]
    minute: int = 0


@dataclass(frozen=True)
class Paper:
    ai: tuple[Ai, ...] = ()
    fixes: tuple[Fix, ...] = ()


@pytest.fixture(scope="module")
def database() -> Iterator[TestDatabase]:
    """整個檔案共用一個資料庫：每一份資料都寫在一個最後退回的交易裡。"""
    made = create_database(with_extensions=True)
    try:
        migrate(made)
        yield made
    finally:
        drop_database(made)


def _write(connection: psycopg.Connection, papers: tuple[Paper, ...]) -> list[uuid.UUID]:
    for number, member in enumerate(MEMBERS):
        connection.execute(
            "INSERT INTO member (id, display_name, is_admin) VALUES (%s, %s, false)",
            (member, f"測試成員 {number}"),
        )
    ids = []
    for paper in papers:
        paper_id = _one(
            connection,
            "INSERT INTO paper (origin, title, in_scope, lab_visible)"
            " VALUES ('expansion', 'Fake paper', false, true) RETURNING id",
        )
        ids.append(paper_id)
        for number, ai in enumerate(paper.ai):
            run_id = _one(
                connection,
                "INSERT INTO derivation_run (paper_id, task, prompt_version, prompt_sha256, model,"
                " input_sha256, input_kind, params, code_version, call_mode, status, finished_at)"
                " VALUES (%s, 'classify', 1, %s, %s, %s, 'title', '{}', 'test', 'batch',"
                " 'succeeded', now()) RETURNING id",
                paper_id,
                "a" * 64,
                f"model-{number}",
                uuid.uuid4().hex * 2,
            )
            classification_id = _one(
                connection,
                "INSERT INTO classification (paper_id, run_id, input_kind, input_sha256, lang,"
                " status, reject_reason, created_at)"
                " VALUES (%s, %s, %s, %s, %s, %s, %s, %s) RETURNING id",
                paper_id,
                run_id,
                ("title", "abstract")[number % 2],
                "b" * 64,
                ai.lang,
                ai.status,
                "llm_output_invalid" if ai.status == "rejected" else None,
                T0 + timedelta(hours=number),
            )
            for field, keys in (("topic", ai.topics), ("method", ai.methods)):
                for key in keys:
                    connection.execute(
                        "INSERT INTO classification_label (classification_id, field, key)"
                        " VALUES (%s, %s, %s)",
                        (classification_id, field, key),
                    )
        for fix in paper.fixes:
            connection.execute(
                "INSERT INTO judgment_event (kind, member_id, actor_role, target_type, target_id,"
                " field, new_value, created_at)"
                " VALUES ('classification_fix', %s, 'member', 'paper', %s, %s, %s, %s)",
                (
                    MEMBERS[fix.member],
                    paper_id,
                    fix.field,
                    json.dumps(fix.keys),
                    T0 + timedelta(days=1, minutes=fix.minute),
                ),
            )
    return ids


def _one(connection: psycopg.Connection, sql: str, *params: object) -> uuid.UUID:
    row = connection.execute(sql, params).fetchone()
    assert row is not None
    return uuid.UUID(str(row[0]))


def _both(
    connection: psycopg.Connection, condition: str = "TRUE", *params: object
) -> tuple[list[tuple[Any, ...]], list[tuple[Any, ...]]]:
    """同一個條件下，新的 view 與 0014 原文的每一列、每一欄。"""
    new, old = (
        connection.execute(
            f"SELECT {COLUMNS} FROM {source} AS e WHERE {condition} ORDER BY paper_id, field",
            params,
        ).fetchall()
        for source in ("effective_classification", f"({PER_PAPER})")
    )
    return new, old


CASES: dict[str, Paper] = {
    "沒有修正": Paper((Ai(("erp", "e_commerce"), ("survey_sem",)),)),
    "一筆修正": Paper((Ai(("erp",)),), (Fix(0, "topic", ("health_it",)),)),
    "同一位多筆，最新的算": Paper(
        (Ai(("erp",)),),
        (Fix(0, "topic", ("ai",), 5), Fix(0, "topic", ("erp",), 9), Fix(0, "topic", ("iot",), 1)),
    ),
    "同一位多筆，時間相同看 id": Paper(
        (Ai(("erp",)),), (Fix(0, "topic", ("ai",)), Fix(0, "topic", ("iot",)))
    ),
    "兩位相同": Paper(
        (Ai(("erp",)),), (Fix(0, "topic", ("ai", "iot")), Fix(1, "topic", ("iot", "ai"), 1))
    ),
    "兩位不同": Paper((Ai(("erp",)),), (Fix(0, "topic", ("ai",)), Fix(1, "topic", ("iot",), 1))),
    "兩位不同，時間相同看 id": Paper(
        (Ai(("erp",)),), (Fix(1, "topic", ("ai",)), Fix(0, "topic", ("iot",)))
    ),
    "先不同、後來改成相同": Paper(
        (Ai(("erp",)),),
        (Fix(0, "topic", ("ai",)), Fix(1, "topic", ("iot",), 1), Fix(0, "topic", ("iot",), 2)),
    ),
    "修正成空的": Paper((Ai(("erp",), ("survey_sem",)),), (Fix(0, "method", ()),)),
    "兩位都修正成空的": Paper(
        (Ai(("erp",), ("survey_sem",)),), (Fix(0, "method", ()), Fix(1, "method", (), 1))
    ),
    "一位空的、一位不是": Paper(
        (Ai(("erp",), ("survey_sem",)),), (Fix(0, "method", ("a_b",)), Fix(1, "method", (), 1))
    ),
    "修正沒排序、有重複": Paper(
        (Ai(("erp",)),), (Fix(0, "topic", ("ea", "e_z", "ea", "e_commerce")),)
    ),
    "只有修正、沒有 AI 分類": Paper((), (Fix(0, "topic", ("erp",)),)),
    "只有修正、AI 分類被拒收": Paper((Ai(status="rejected"),), (Fix(2, "method", ("a_b",)),)),
    "某一欄沒有標籤": Paper((Ai(("erp",)),)),
    "兩欄都沒有標籤": Paper((Ai(),)),
    "標籤的定序": Paper((Ai(("ea", "e_z", "e_commerce")),)),
    "不是 active": Paper((Ai(("erp",), status="candidate"), Ai(("ai",), status="superseded"))),
    "不是 zxx": Paper((Ai(("erp",), lang="en"), Ai(("ai",), lang="zh-Hant"))),
    "active 的另外有一筆別的語言": Paper((Ai(("erp",), lang="en"), Ai(("ai",), ("a_b",)))),
    "換過一次分類": Paper((Ai(("erp",), ("a_b",), status="superseded"), Ai(("ai",)))),
    "什麼都沒有": Paper(),
}


def test_every_case_is_the_same_row_by_row(database: TestDatabase) -> None:
    with psycopg.connect(database.admin_url) as connection:
        ids = dict(zip(CASES, _write(connection, tuple(CASES.values())), strict=True))
        new, old = _both(connection)
        assert new == old
        # 對照的原文真的涵蓋到這些情況（不是兩邊都空的）。
        found = {(row[0], row[1]): row for row in new}
        assert found[ids["修正成空的"], "method"][2:4] == ([], True)
        assert found[ids["兩位都修正成空的"], "method"][2:6] == ([], True, 2, False)
        assert found[ids["一位空的、一位不是"], "method"][2:6] == ([], True, 2, True)
        assert found[ids["某一欄沒有標籤"], "method"][2:4] == ([], False)
        assert found[ids["active 的另外有一筆別的語言"], "topic"][2] == ["ai"]
        assert found[ids["修正沒排序、有重複"], "topic"][2] == ["e_commerce", "e_z", "ea"]
        assert found[ids["標籤的定序"], "topic"][2] == ["e_commerce", "e_z", "ea"]
        assert found[ids["同一位多筆，時間相同看 id"], "topic"][2:6] == (["iot"], True, 1, False)
        assert found[ids["兩位相同"], "topic"][2:6] == (["ai", "iot"], True, 2, False)
        assert found[ids["兩位不同"], "topic"][2:6] == (["iot"], True, 2, True)
        assert found[ids["先不同、後來改成相同"], "topic"][2:6] == (["iot"], True, 2, False)
        assert found[ids["只有修正、沒有 AI 分類"], "topic"][6:10] == (None, None, None, None)
        assert (ids["只有修正、沒有 AI 分類"], "method") not in found
        assert found[ids["換過一次分類"], "topic"][7:9] == ("model-1", "abstract")
        assert not {"不是 active", "不是 zxx", "什麼都沒有"} & {
            name for name, paper_id in ids.items() if (paper_id, "topic") in found
        }
        # 三種讀法（單篇、幾篇、只看意見不同的）也都相同。
        for paper_id in ids.values():
            single = _both(connection, "e.paper_id = %s", paper_id)
            assert single[0] == single[1]
        several = _both(connection, "e.paper_id = ANY(%s)", list(ids.values())[:5])
        assert several[0] == several[1] != []
        disagree = _both(connection, "e.members_disagree")
        assert disagree[0] == disagree[1] != []
        connection.rollback()


def test_the_columns_keep_their_order_and_types(database: TestDatabase) -> None:
    with psycopg.connect(database.admin_url) as connection:
        described = [
            [
                (column.name, column.type_code)
                for column in connection.execute(f"SELECT * FROM {source} AS e").description or ()
            ]
            for source in ("effective_classification", f"({PER_PAPER})")
        ]
    assert described[0] == described[1] != []


_KEYS = st.sampled_from(("ai", "e_commerce", "e_z", "ea", "erp", "unclassified"))
_TOPICS = st.lists(_KEYS.filter(lambda key: key != "unclassified"), max_size=4)
_LABELS = _TOPICS.map(lambda keys: tuple(dict.fromkeys(keys)))


def _ai(status: st.SearchStrategy[str], lang: st.SearchStrategy[str]) -> st.SearchStrategy[Ai]:
    return st.builds(Ai, _LABELS | st.just(("unclassified",)), _LABELS, status, lang)


_FIX = st.builds(
    Fix,
    st.integers(0, len(MEMBERS) - 1),
    st.just("topic"),
    st.lists(_KEYS.filter(lambda key: key != "unclassified"), min_size=1, max_size=4).map(tuple)
    | st.just(("unclassified",)),
    st.integers(0, 2),
) | st.builds(
    Fix, st.integers(0, len(MEMBERS) - 1), st.just("method"), _TOPICS.map(tuple), st.integers(0, 2)
)
_PAPER = st.builds(
    lambda active, elsewhere, others, fixes: Paper((*others, *elsewhere, *active), tuple(fixes)),
    # 一篇每種語言最多一筆 `active`（資料庫的唯一索引）；view 只看 `zxx`。
    st.lists(_ai(st.just("active"), st.just("zxx")), max_size=1),
    st.lists(_ai(st.just("active"), st.just("en")), max_size=1),
    st.lists(
        _ai(
            st.sampled_from(("candidate", "superseded", "rejected")),
            st.sampled_from(("zxx", "en")),
        ),
        max_size=2,
    ),
    st.lists(_FIX, max_size=6),
)


@settings(
    max_examples=150,
    deadline=None,
    suppress_health_check=[HealthCheck.too_slow, HealthCheck.function_scoped_fixture],
)
@given(papers=st.lists(_PAPER, min_size=1, max_size=4).map(tuple))
def test_random_data_is_the_same_row_by_row(
    database: TestDatabase, papers: tuple[Paper, ...]
) -> None:
    with psycopg.connect(database.admin_url) as connection:
        _write(connection, papers)
        new, old = _both(connection)
        connection.rollback()
    assert new == old


# 寫進 2,000 篇，每篇一筆 AI 分類、一筆人工修正。
_MANY = (
    "INSERT INTO paper (origin, title, in_scope, lab_visible)"
    " SELECT 'expansion', 'Fake paper ' || n, false, true FROM generate_series(1, 2000) AS n",
    "INSERT INTO derivation_run (paper_id, task, prompt_version, prompt_sha256, model,"
    " input_sha256, input_kind, params, code_version, call_mode, status, finished_at)"
    " SELECT id, 'classify', 1, repeat('a', 64), 'model', repeat(md5(id::text), 2), 'title', '{}',"
    " 'test', 'batch', 'succeeded', now() FROM paper",
    "INSERT INTO classification (paper_id, run_id, input_kind, input_sha256, lang, status)"
    " SELECT paper_id, id, 'title', repeat('b', 64), 'zxx', 'active' FROM derivation_run",
    "INSERT INTO classification_label (classification_id, field, key)"
    " SELECT id, 'topic', 'erp' FROM classification",
    "INSERT INTO judgment_event (kind, member_id, actor_role, target_type, target_id, field,"
    " new_value) SELECT 'classification_fix', (SELECT id FROM member LIMIT 1), 'member', 'paper',"
    " id, 'topic', '[\"ai\"]' FROM paper",
    "ANALYZE paper, derivation_run, classification, classification_label, judgment_event",
)


def _nodes(plan: dict[str, Any]) -> Iterator[dict[str, Any]]:
    yield plan
    for child in plan.get("Plans", ()):
        yield from _nodes(child)


@pytest.mark.parametrize(
    ("condition", "count"),
    [
        ("e.paper_id = ANY(CAST(%s AS uuid[]))", 1),
        ("e.paper_id = ANY(CAST(%s AS uuid[]))", 3),
        ("e.field = 'topic' AND e.paper_id = ANY(CAST(%s AS uuid[]))", 3),
        ("e.paper_id = %s", 1),
    ],
)
def test_reading_some_papers_uses_the_indexes_on_both_sides(
    database: TestDatabase, condition: str, count: int
) -> None:
    with psycopg.connect(database.admin_url) as connection:
        _write(connection, ())
        for statement in _MANY:
            connection.execute(statement)
        ids = [row[0] for row in connection.execute("SELECT id FROM paper ORDER BY id LIMIT 3")]
        wanted = ids[:count] if "ANY" in condition else ids[0]
        ((plan,),) = connection.execute(
            f"EXPLAIN (FORMAT JSON) SELECT * FROM effective_classification AS e WHERE {condition}",
            (wanted,),
        ).fetchall()
        connection.rollback()
    nodes = list(_nodes(plan[0]["Plan"]))
    for table in ("classification", "judgment_event"):
        (scan,) = [node for node in nodes if node.get("Relation Name") == table]
        assert str(ids[0]) in scan.get("Index Cond", scan.get("Recheck Cond", "")), scan
