"""`judgment_event`（人工判斷事件）：表的定義與唯一的寫入者（AD-10、ADR-0012、ADR-0015、
ADR-0035、Story 2.7）。

- 只新增：應用程式角色沒有 UPDATE、DELETE 權限（遷移 0014 收回），這裡也只有新增。
- 形狀由 `domain/judgments.NewJudgmentEvent` 在建構時擋，CHECK 再擋一次（和遷移 0014 同一份條件；
  key 排序、去重 CHECK 不擋、domain 擋；`effective_classification` 讀人工值時也會去重、排序）。
- 處理結果（`summary_report_resolution`）用 `INSERT … SELECT`：只有指到的那一筆是同一筆
  `zh_summary`、同一欄的回報時才寫；一筆回報最多一筆處理結果（UNIQUE，重複時不寫）。資料庫的
  寫入前觸發器（遷移 0014）再擋一次，防直接寫 SQL。
- 有效值不在這裡讀：讀 `effective_*` view（`repo/ai_blocks.py`）。權限檢查與同一個交易寫稽核在
  `services/judgments.py`（3.11、3.12、Epic 10）。
- 讀取：分類修正的歷史（`list_classification_fix_events`，Story 3.11）接 `visible_papers`，看不到的
  論文一筆都不回；成員私下加入的論文（`origin` 是 `import`／`manual`）上，成員只讀得到自己的那幾筆
  （`visible_classification_fix_events`，Kevin 2026-12-18 決定 4）。成員只讀顯示名稱
  （`member.display_name`），不讀 email。只給成員與維運身分：公開身分（示範站產生器）在執行時就被擋
  （示範站不帶修正歷史，ADR-0063）。
- 讀取：還沒處理的中文重點回報（`list_open_summary_reports`、`find_open_summary_report`，
  Story 3.12）只給管理指令（系統身分；回報指向 `zh_summary`，這裡不接論文的可見條件，所以只准系統
  身分）。帶回報的成員的顯示名稱與說明，不帶 email。論文頁的標記不從這裡讀
  （`effective_zh_summary.reported_fields`，只有欄位名稱）。
- `created_at` 可以由呼叫端給（修正分類在拿到鎖之後取一次 `clock_timestamp()`，兩欄與稽核共用，
  歷史與有效值的新舊才會和實際寫入的順序一樣）；沒給是資料庫的 `now()`。
- 寫入一律用 `text()` SQL；函式收呼叫端開好的交易連線，不 commit。
"""

import json
import uuid
from collections.abc import Iterable
from datetime import datetime
from typing import Final

from sqlalchemy import (
    CheckConstraint,
    Column,
    Connection,
    DateTime,
    ForeignKey,
    Index,
    Table,
    Text,
    UniqueConstraint,
    Uuid,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB

from radar.domain.classification_fixes import ClassificationFixEvent
from radar.domain.judgments import (
    ActorRole,
    JudgmentKind,
    JudgmentTarget,
    NewJudgmentEvent,
    SummaryField,
)
from radar.domain.summary_reports import SummaryReportEvent
from radar.domain.taxonomy import TaxonomyField
from radar.domain.viewer import MemberViewer, SystemViewer
from radar.repo.models import Base
from radar.repo.visibility import (
    visible_classification_fix_events,
    visible_member_judgments,
    visible_papers,
    visible_to_system_only,
)

# --- 表的定義（`alembic check` 拿來和資料庫比對；遷移 0014 建表） -----------------------------

_KEYS_OK = (
    "NOT jsonb_path_exists({column},"
    ' \'$[*] ? (@.type() != "string" || !(@ like_regex "^[a-z][a-z0-9_]*$"))\')'
)
_SUMMARY_FIELDS = "('research_question', 'method', 'theory', 'findings')"

judgment_event_table = Table(
    "judgment_event",
    Base.metadata,
    Column("id", Uuid, primary_key=True, server_default=text("uuidv7()")),
    Column("kind", Text, nullable=False),
    # 外鍵在遷移 0025 補上；刪除規則是預設的 NO ACTION（歷史紀錄不跟著成員消失）。
    Column("member_id", Uuid, ForeignKey("member.id"), nullable=False),
    Column("actor_role", Text, nullable=False),
    # 對象不設外鍵：論文刪除、AI 產出依摘要來源移除時，事件刪不掉會卡住刪除（ADR-0035）。
    Column("target_type", Text, nullable=False),
    Column("target_id", Uuid, nullable=False),
    Column("related_id", Uuid),
    Column("field", Text),
    Column("old_value", JSONB),
    Column("new_value", JSONB),
    Column("reason", Text),
    Column("ai_result_id", Uuid),
    Column("report_event_id", Uuid, ForeignKey("judgment_event.id")),
    Column("created_at", DateTime(timezone=True), nullable=False, server_default=text("now()")),
    # 一筆回報最多一筆處理結果；也當 report_event_id 外鍵的索引。
    UniqueConstraint("report_event_id"),
    # 有效值的 view 依對象與欄位找事件。
    Index("ix_judgment_event_target", "target_type", "target_id", "field"),
    # 成員外鍵的索引（遷移 0025；schema 體檢要求每個外鍵有索引）。
    Index("ix_judgment_event_member_id", "member_id"),
    CheckConstraint(
        "kind IN ('classification_fix', 'merge_decision', 'summary_report',"
        " 'summary_report_resolution')",
        name="kind",
    ),
    CheckConstraint("actor_role IN ('member', 'admin')", name="actor_role"),
    CheckConstraint("target_type IN ('paper', 'construct_pair', 'zh_summary')", name="target_type"),
    CheckConstraint("reason IS NULL OR reason ~ '[^[:space:]]'", name="reason_not_blank"),
    CheckConstraint(
        "(kind = 'classification_fix' AND target_type = 'paper')"
        " OR (kind = 'merge_decision' AND target_type = 'construct_pair')"
        " OR (kind IN ('summary_report', 'summary_report_resolution')"
        " AND target_type = 'zh_summary')",
        name="kind_target",
    ),
    CheckConstraint(
        "(kind = 'merge_decision') = (related_id IS NOT NULL)", name="related_id_iff_merge"
    ),
    CheckConstraint(
        "ai_result_id IS NULL OR kind = 'classification_fix'", name="ai_result_id_only_fix"
    ),
    CheckConstraint(
        "(kind = 'summary_report_resolution') = (report_event_id IS NOT NULL)",
        name="report_event_id_iff_resolution",
    ),
    CheckConstraint("old_value IS NULL OR kind = 'classification_fix'", name="old_value_only_fix"),
    CheckConstraint(
        "kind <> 'classification_fix' OR COALESCE("
        "field IN ('topic', 'method')"
        " AND jsonb_typeof(new_value) = 'array'"
        f" AND {_KEYS_OK.format(column='new_value')}"
        " AND (field <> 'topic' OR jsonb_array_length(new_value) >= 1)"
        " AND (NOT jsonb_path_exists(new_value, '$[*] ? (@ == \"unclassified\")')"
        " OR (field = 'topic' AND jsonb_array_length(new_value) = 1))"
        " AND (old_value IS NULL OR (jsonb_typeof(old_value) = 'array'"
        f" AND {_KEYS_OK.format(column='old_value')}"
        " AND (field <> 'topic' OR jsonb_array_length(old_value) >= 1)"
        " AND (NOT jsonb_path_exists(old_value, '$[*] ? (@ == \"unclassified\")')"
        " OR (field = 'topic' AND jsonb_array_length(old_value) = 1))))"
        ", FALSE)",
        name="classification_fix_shape",
    ),
    CheckConstraint(
        "kind <> 'merge_decision' OR COALESCE("
        "field IS NULL AND target_id < related_id"
        " AND jsonb_typeof(new_value) = 'object'"
        " AND new_value - 'decision' - 'evidence_level' = '{}'::jsonb"
        " AND new_value ->> 'decision' IN ('accept', 'reject')"
        " AND new_value ->> 'evidence_level' IN ('name', 'definition', 'items')"
        ", FALSE)",
        name="merge_decision_shape",
    ),
    CheckConstraint(
        "kind <> 'summary_report' OR COALESCE("
        f"field IN {_SUMMARY_FIELDS} AND new_value IS NULL AND reason IS NOT NULL"
        ", FALSE)",
        name="summary_report_shape",
    ),
    CheckConstraint(
        "kind <> 'summary_report_resolution' OR COALESCE("
        f"field IN {_SUMMARY_FIELDS} AND actor_role = 'admin'"
        " AND new_value IN ('\"confirmed_ok\"'::jsonb, '\"regenerated\"'::jsonb)"
        ", FALSE)",
        name="summary_report_resolution_shape",
    ),
)

# --- SQL ----------------------------------------------------------------------------------

_INSERT: Final = text(
    "INSERT INTO judgment_event (kind, member_id, actor_role, target_type, target_id, related_id,"
    " field, old_value, new_value, reason, ai_result_id, report_event_id, created_at)"
    " VALUES (:kind, :member_id, :actor_role, :target_type, :target_id, :related_id, :field,"
    " CAST(:old_value AS jsonb), CAST(:new_value AS jsonb), :reason, :ai_result_id,"
    " :report_event_id, COALESCE(CAST(:created_at AS timestamptz), now()))"
    " RETURNING id"
)

# 處理結果：原本那筆要是同一筆 zh_summary、同一欄的回報；已經有處理結果就不寫（UNIQUE）。
_INSERT_RESOLUTION: Final = text(
    "INSERT INTO judgment_event (kind, member_id, actor_role, target_type, target_id, related_id,"
    " field, old_value, new_value, reason, ai_result_id, report_event_id, created_at)"
    " SELECT CAST(:kind AS text), CAST(:member_id AS uuid), CAST(:actor_role AS text),"
    " CAST(:target_type AS text), CAST(:target_id AS uuid), CAST(:related_id AS uuid),"
    " CAST(:field AS text), CAST(:old_value AS jsonb), CAST(:new_value AS jsonb),"
    " CAST(:reason AS text), CAST(:ai_result_id AS uuid), report.id,"
    " COALESCE(CAST(:created_at AS timestamptz), now())"
    " FROM judgment_event AS report"
    " WHERE report.id = :report_event_id AND report.kind = 'summary_report'"
    " AND report.target_type = :target_type AND report.target_id = :target_id"
    " AND report.field = :field"
    " ON CONFLICT (report_event_id) DO NOTHING"
    " RETURNING id"
)


def _json(value: object) -> str | None:
    return None if value is None else json.dumps(value, ensure_ascii=False, allow_nan=False)


# --- 寫入 ---------------------------------------------------------------------------------


def create_judgment_event(
    connection: Connection, event: NewJudgmentEvent, *, created_at: datetime | None = None
) -> uuid.UUID | None:
    """新增一筆人工判斷事件，回它的 id。在呼叫端開好的交易裡做，不 commit。`created_at` 沒給是
    資料庫的 `now()`（交易開始的時間）。

    處理結果（`summary_report_resolution`）指到的不是同一筆 `zh_summary`、同一欄的回報（不存在、
    是別種事件、對象或欄位不同），或那筆回報已經有處理結果時，什麼都不寫、回 None；其他種類
    一定寫入。

    前提：`event.member_id` 指到的成員要已經在 `member`（新成員就在同一個交易裡先建好再寫事件）。
    不在的話資料庫用外鍵 `fk_judgment_event_member_id_member` 擋下（遷移 0025）。

    Raises:
        TypeError: `event` 不是 `NewJudgmentEvent`（形狀在它建構時已經驗過）。
        ValueError: `created_at` 沒有時區。
        sqlalchemy.exc.IntegrityError: 成員不在 `member`（外鍵擋下；交易要由呼叫端退回）。
    """
    if not isinstance(event, NewJudgmentEvent):
        raise TypeError("event 要是 NewJudgmentEvent")
    if created_at is not None and (created_at.tzinfo is None or created_at.utcoffset() is None):
        raise ValueError("created_at 要是帶時區的時間")
    kind = JudgmentKind(event.kind)
    old_value, new_value = event.json_values()
    params: dict[str, object] = {
        "kind": kind.value,
        "member_id": event.member_id,
        "actor_role": ActorRole(event.actor_role).value,
        "target_type": JudgmentTarget(event.target_type).value,
        "target_id": event.target_id,
        "related_id": event.related_id,
        "field": event.field,
        "old_value": _json(old_value),
        "new_value": _json(new_value),
        "reason": event.reason,
        "ai_result_id": event.ai_result_id,
        "report_event_id": event.report_event_id,
        "created_at": created_at,
    }
    sql = _INSERT_RESOLUTION if kind is JudgmentKind.SUMMARY_REPORT_RESOLUTION else _INSERT
    value = connection.execute(sql, params).scalar_one_or_none()
    return None if value is None else uuid.UUID(str(value))


# --- 讀取 ---------------------------------------------------------------------------------


def list_classification_fix_events(
    viewer: MemberViewer | SystemViewer, connection: Connection, paper_ids: Iterable[uuid.UUID]
) -> list[ClassificationFixEvent]:
    """這些論文（`viewer` 看得到的）的分類修正事件，新的在前（`created_at DESC, id DESC`）。看不到、
    不存在的論文沒有任何一筆；成員私下加入的論文（`import`／`manual`）上，成員只有自己的那幾筆
    （`visible_classification_fix_events`）。每筆帶修正的成員的顯示名稱（不帶 email）；`new_value`
    照 view 的做法去重、排序（"C" 定序）。

    Raises:
        TypeError: `viewer` 不是成員或維運身分（公開身分讀不到修正歷史；
            `visible_member_judgments`）。
    """
    # 先判身分（paper_ids 是空的也一樣擋公開身分）。
    judgments_visible = visible_member_judgments(viewer)
    wanted = sorted(set(paper_ids))
    if not wanted:
        return []
    visible = visible_papers(viewer, alias="paper")
    events_visible = visible_classification_fix_events(viewer, paper_alias="paper", event_alias="j")
    rows = connection.execute(
        text(
            "SELECT j.id, j.target_id, j.member_id, m.display_name, j.created_at, j.field,"
            " j.reason,"
            " ARRAY(SELECT k.key FROM jsonb_array_elements_text(j.new_value) AS k(key)"
            ' GROUP BY k.key ORDER BY k.key COLLATE "C") AS keys'
            " FROM judgment_event AS j"
            " JOIN paper ON paper.id = j.target_id"
            " JOIN member AS m ON m.id = j.member_id"
            f" WHERE {visible} AND {judgments_visible} AND {events_visible}"
            " AND j.kind = :kind"
            " AND j.target_type = :target"
            " AND j.target_id = ANY(CAST(:ids AS uuid[]))"
            " ORDER BY j.created_at DESC, j.id DESC"
        ),
        {
            "kind": JudgmentKind.CLASSIFICATION_FIX.value,
            "target": JudgmentTarget.PAPER.value,
            "ids": wanted,
        },
    )
    events: list[ClassificationFixEvent] = []
    for event_id, paper_id, member_id, name, created_at, field, reason, keys in rows:
        fixed_at: datetime = created_at
        events.append(
            ClassificationFixEvent(
                event_id=uuid.UUID(str(event_id)),
                paper_id=uuid.UUID(str(paper_id)),
                member_id=uuid.UUID(str(member_id)),
                member_name=str(name),
                fixed_at=fixed_at,
                field=TaxonomyField(field),
                keys=tuple(keys),
                reason=reason,
            )
        )
    return events


_OPEN_REPORTS_FROM: Final = (
    "SELECT j.id, j.target_id, j.field, m.display_name, j.created_at, j.reason"
    " FROM judgment_event AS j"
    " JOIN member AS m ON m.id = j.member_id"
)
_OPEN_REPORTS_WHERE: Final = (
    " AND j.kind = :kind AND j.target_type = :target"
    " AND NOT EXISTS (SELECT 1 FROM judgment_event AS resolution"
    " WHERE resolution.kind = :resolution_kind AND resolution.report_event_id = j.id)"
)


def _report_event(row: tuple[object, ...]) -> SummaryReportEvent:
    report_id, summary_id, field, name, created_at, reason = row
    assert isinstance(created_at, datetime)
    return SummaryReportEvent(
        report_id=uuid.UUID(str(report_id)),
        zh_summary_id=uuid.UUID(str(summary_id)),
        field=SummaryField(str(field)),
        member_name=str(name),
        reported_at=created_at,
        note=str(reason),
    )


def _report_params() -> dict[str, object]:
    return {
        "kind": JudgmentKind.SUMMARY_REPORT.value,
        "target": JudgmentTarget.ZH_SUMMARY.value,
        "resolution_kind": JudgmentKind.SUMMARY_REPORT_RESOLUTION.value,
    }


def list_open_summary_reports(
    viewer: SystemViewer, connection: Connection
) -> list[SummaryReportEvent]:
    """還沒有處理結果的中文重點回報，舊的在前（`created_at, id`）。每筆帶回報的成員的顯示名稱與說明
    （不帶 email）。

    Raises:
        TypeError: `viewer` 不是系統身分。
    """
    # 回報的人與說明是成員的人工判斷紀錄（公開身分讀不到）；回報指向 zh_summary、不接論文的
    # 可見條件，所以再限系統身分（成員身分也不給）。
    judgments = visible_member_judgments(viewer)
    system_only = visible_to_system_only(viewer)
    rows = connection.execute(
        text(
            f"{_OPEN_REPORTS_FROM} WHERE {judgments} AND {system_only}{_OPEN_REPORTS_WHERE}"
            " ORDER BY j.created_at, j.id"
        ),
        _report_params(),
    )
    return [_report_event(tuple(row)) for row in rows]


def find_open_summary_report(
    viewer: SystemViewer, connection: Connection, report_id: uuid.UUID
) -> SummaryReportEvent | None:
    """一筆還沒有處理結果的中文重點回報；不存在、不是回報、已經處理過回 None。

    Raises:
        TypeError: `viewer` 不是系統身分。
    """
    judgments = visible_member_judgments(viewer)
    system_only = visible_to_system_only(viewer)
    row = connection.execute(
        text(
            f"{_OPEN_REPORTS_FROM} WHERE {judgments} AND {system_only}{_OPEN_REPORTS_WHERE}"
            " AND j.id = :report_id"
        ),
        {**_report_params(), "report_id": report_id},
    ).one_or_none()
    return None if row is None else _report_event(tuple(row))
