"""有效分類的 view 改成整批算（2026-12-16、ADR-0081）。

`effective_classification` 的欄位名稱、型別、順序、每一列的值都和 0014 那一版相同（對照測試
`tests/integration/test_effective_classification_batch.py` 用 0014 的原文逐列比）。只換算法：0014 對
每個（論文, 欄位）各做三個 LATERAL 子查詢，一篇一篇查；這一版把 AI 值與人工修正各自整批算好，用
`UNION ALL` 疊起來再依（論文, 欄位）合成一列。

- **不用 JOIN 把兩邊接起來**：大量寫入後統計資訊還沒更新時，規劃器會把 JOIN 選成巢狀迴圈、拖到分鐘級
  （ADR-0074）；`GROUP BY` 沒有這個問題。
- **單篇讀取照樣走索引**：`paper_id` 是分組的欄位，`= 某一篇`、`= ANY(幾篇)` 的條件會推進兩邊，
  用 `ix_classification_paper_id`（或 `uq_classification_active_lang`）與
  `ix_judgment_event_target`。改寫時 `paper_id`、`field` 要留在每一層的分組欄位裡，條件才推得進去。
- `derivation_run` 用 LEFT JOIN：`classification.run_id` 不可空、有外鍵，一定接得到；沒有用到
  `model` 的查詢會整個省掉這個 JOIN。
- 一篇最多一筆 `active`（`uq_classification_active_lang`），所以每一組最多一列 AI、一列人工修正，
  下面的彙總函式只是把那一列的值拿出來。

view 重建後收回 INSERT、UPDATE、DELETE（照 0008、0014）。不動任何表與資料。可降版
（換回 0014 的原文）。

版本：0030
上一版：0029
"""

from collections.abc import Sequence

from alembic import op

from radar.domain.database_requirements import APP_ROLE

revision: str = "0030"
down_revision: str | None = "0029"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# 規則同 0014：最新一筆人工修正（`created_at`、`id` 由新到舊）勝過 `active` 的 AI 值；成員各取
# 最新一筆，兩人以上而且整組 key 不同是意見不同；AI 的標籤與人工值都用 "C" 定序排序，
# 人工值另外去重。
# `newest`＝每位成員在這一欄最新的一筆；`place` = 1 是全部成員裡最新的
# （那一筆一定也是該成員最新的）。
_BATCH = """
CREATE VIEW effective_classification AS
SELECT part.paper_id, part.field,
  COALESCE(
    max(part.keys) FILTER (WHERE part.is_fix),
    max(part.keys) FILTER (WHERE NOT part.is_fix)
  ) AS keys,
  bool_or(part.is_fix) AS human_verified,
  COALESCE(max(part.fix_member_count), 0) AS fix_member_count,
  COALESCE(bool_or(part.members_disagree), FALSE) AS members_disagree,
  (array_agg(part.classification_id) FILTER (WHERE NOT part.is_fix))[1] AS classification_id,
  max(part.model) AS model,
  max(part.input_kind) AS input_kind,
  max(part.generated_at) AS generated_at,
  max(part.fixed_at) AS fixed_at
FROM (
  SELECT h.paper_id, f.field, FALSE AS is_fix,
    ARRAY(
      SELECT l.key FROM classification_label AS l
      WHERE l.classification_id = h.id AND l.field = f.field
      ORDER BY l.key COLLATE "C"
    ) AS keys,
    NULL::integer AS fix_member_count, NULL::boolean AS members_disagree,
    h.id AS classification_id, r.model, h.input_kind, h.created_at AS generated_at,
    NULL::timestamptz AS fixed_at
  FROM classification AS h
  LEFT JOIN derivation_run AS r ON r.id = h.run_id
  CROSS JOIN (VALUES ('topic'), ('method')) AS f(field)
  WHERE h.status = 'active' AND h.lang = 'zxx'
  UNION ALL
  SELECT newest.target_id, newest.field, TRUE,
    max(newest.keys) FILTER (WHERE newest.place = 1),
    count(*)::integer, count(DISTINCT newest.keys) > 1,
    NULL, NULL, NULL, NULL, max(newest.created_at)
  FROM (
    SELECT own.target_id, own.field, own.keys, own.created_at,
      row_number() OVER (
        PARTITION BY own.target_id, own.field ORDER BY own.created_at DESC, own.id DESC
      ) AS place
    FROM (
      SELECT DISTINCT ON (e.target_id, e.field, e.member_id)
        e.target_id, e.field, e.created_at, e.id,
        ARRAY(
          SELECT k.key FROM jsonb_array_elements_text(e.new_value) AS k(key)
          GROUP BY k.key ORDER BY k.key COLLATE "C"
        ) AS keys
      FROM judgment_event AS e
      WHERE e.kind = 'classification_fix' AND e.target_type = 'paper'
      ORDER BY e.target_id, e.field, e.member_id, e.created_at DESC, e.id DESC
    ) AS own
  ) AS newest
  GROUP BY newest.target_id, newest.field
) AS part
GROUP BY part.paper_id, part.field
"""

# 0014 的原文（降版用）。
_PER_PAPER = """
CREATE VIEW effective_classification AS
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


def _replace_view(sql: str) -> None:
    op.execute("DROP VIEW effective_classification")
    op.execute(sql)
    op.execute(f"REVOKE INSERT, UPDATE, DELETE ON effective_classification FROM {APP_ROLE}")


def upgrade() -> None:
    _replace_view(_BATCH)


def downgrade() -> None:
    _replace_view(_PER_PAPER)
