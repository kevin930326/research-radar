"""`qa_log`（問答紀錄）與 `qa_usage`（每日題數）：表的定義與唯一的寫入者（Story 5.3、FR-31、AD-4、
AD-13、AD-26、ADR-0076）。

- `qa_log`：一題正常結束的紀錄（`answer`、`not_found`、`count_redirect`、`research_question` 四種；
  `retrieval_only` 不存）。存問題原文、範圍、`route`、`answer`（`QaAnswer` 的 JSON）、「可能相關、
  但沒有摘要」清單（JSON 陣列）與時間（應用程式的時鐘寫入，不用資料庫的 `now()`）。`owner_id`
  NOT NULL。應用程式角色沒有 UPDATE（遷移 0029 收回）：一筆只會新增、刪除。刪除直接刪，不複製到
  `deleted_record`（AD-26 的例外）。
- `qa_usage`：（成員, 台北時間的日期）一列，`question_count` 是那天用掉幾題。加一是一句
  `INSERT … ON CONFLICT … DO UPDATE … RETURNING`（兩條同時結束都會算到）。應用程式角色沒有
  DELETE、UPDATE 只有 `question_count` 一欄（遷移 0029）：刪問答紀錄不會讓題數歸零。
- 讀取一律帶 `repo/visibility.visible_owner_only_rows` 的條件：只有擁有者本人（`MemberViewer`）
  讀得到，系統與公開身分直接丟錯。
- 從資料庫讀回的 `answer`、`no_abstract` 一律再經 Pydantic 模型驗（模型輸出當使用者輸入）；驗不過
  丟 `ValueError`（`pydantic.ValidationError` 是它的子類），由 services 決定怎麼處理。
- 寫入一律用 `text()` SQL；函式收呼叫端開好的交易連線，不 commit。
"""

import datetime as dt
import json
import uuid
from collections.abc import Sequence
from typing import Final

from pydantic import TypeAdapter
from sqlalchemy import (
    CheckConstraint,
    Column,
    Connection,
    Date,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    RowMapping,
    Table,
    Text,
    UniqueConstraint,
    Uuid,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB

from radar.domain.contracts import (
    QaAnswer,
    QaHistoryEntry,
    QaHistoryItem,
    QaNoAbstractItem,
    QaScopeName,
)
from radar.domain.retrieval import MAX_QUERY_LENGTH_LIMIT
from radar.domain.viewer import Viewer
from radar.repo.models import Base
from radar.repo.visibility import visible_owner_only_rows

# --- 表的定義（`alembic check` 拿來和資料庫比對；遷移 0029 建表） -----------------------------

qa_log_table = Table(
    "qa_log",
    Base.metadata,
    Column("id", Uuid, primary_key=True, server_default=text("uuidv7()")),
    Column("owner_id", Uuid, ForeignKey("member.id"), nullable=False),
    Column("question", Text, nullable=False),
    Column("scope", Text, nullable=False),
    Column("route", Text, nullable=False),
    Column("answer", JSONB, nullable=False),
    Column("no_abstract", JSONB, nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False),
    # 清單的 keyset 分頁（`created_at DESC, id DESC`）；也當 `owner_id` 外鍵的索引。
    Index("ix_qa_log_owner_id_created_at_id", "owner_id", "created_at", "id"),
    CheckConstraint(
        # 上限＝檢索設定 `query_max_length` 能設的最大值。
        f"char_length(question) BETWEEN 1 AND {MAX_QUERY_LENGTH_LIMIT}",
        name="question_length",
    ),
    CheckConstraint("scope IN ('personal', 'lab', 'tracked')", name="scope_values"),
    CheckConstraint(
        "route IN ('answer', 'not_found', 'count_redirect', 'research_question')",
        name="route_values",
    ),
    CheckConstraint(
        # IS NOT DISTINCT FROM：`answer` 裡沒有 `route` 時是 NULL，用 `=` 會讓 CHECK 放行。
        "jsonb_typeof(answer) = 'object' AND (answer ->> 'route') IS NOT DISTINCT FROM route",
        name="answer_route",
    ),
    CheckConstraint("jsonb_typeof(no_abstract) = 'array'", name="no_abstract_array"),
)

qa_usage_table = Table(
    "qa_usage",
    Base.metadata,
    Column("id", Uuid, primary_key=True, server_default=text("uuidv7()")),
    Column("owner_id", Uuid, ForeignKey("member.id"), nullable=False),
    Column("usage_date", Date, nullable=False),
    Column("question_count", Integer, nullable=False),
    # 一位成員一天一列；也當 `owner_id` 外鍵的索引。
    UniqueConstraint("owner_id", "usage_date"),
    CheckConstraint("question_count >= 0", name="question_count_not_negative"),
)

# --- SQL ----------------------------------------------------------------------------------

_SUMMARY_COLUMNS: Final = "id, question, route, created_at"
_ENTRY_COLUMNS: Final = "id, question, scope, answer, no_abstract, created_at"
_CREATE_LOG: Final = text(
    "INSERT INTO qa_log (owner_id, question, scope, route, answer, no_abstract, created_at)"
    " VALUES (:owner_id, :question, :scope, :route, CAST(:answer AS jsonb),"
    " CAST(:no_abstract AS jsonb), :created_at)"
    " RETURNING id"
)
# 加一：同一位成員同一天只有一列，兩條同時結束時第二條等第一條的列鎖、再加一（都算到）。
_ADD_USAGE: Final = text(
    "INSERT INTO qa_usage (owner_id, usage_date, question_count)"
    " VALUES (:owner_id, :usage_date, 1)"
    " ON CONFLICT (owner_id, usage_date)"
    " DO UPDATE SET question_count = qa_usage.question_count + 1"
    " RETURNING question_count"
)
_DELETE_LOG: Final = text("DELETE FROM qa_log WHERE id = :id AND owner_id = :owner_id RETURNING id")
_DELETE_LOGS: Final = text("DELETE FROM qa_log WHERE owner_id = :owner_id")

_NO_ABSTRACT: Final = TypeAdapter(tuple[QaNoAbstractItem, ...])


def _aware(value: dt.datetime, name: str) -> None:
    """沒有時區的時間不收（`timestamptz` 會照連線的時區解讀，存錯時間；審查 A16）。"""
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{name} 要帶時區")


def _item(row: RowMapping) -> QaHistoryItem:
    return QaHistoryItem(
        id=row["id"], question=row["question"], route=row["route"], created_at=row["created_at"]
    )


def _entry(row: RowMapping) -> QaHistoryEntry:
    return QaHistoryEntry(
        id=row["id"],
        question=row["question"],
        scope=row["scope"],
        answer=QaAnswer.model_validate(row["answer"]),
        no_abstract=_NO_ABSTRACT.validate_python(row["no_abstract"]),
        created_at=row["created_at"],
    )


# --- 寫入 ---------------------------------------------------------------------------------


def create_qa_log(
    connection: Connection,
    *,
    owner_id: uuid.UUID,
    question: str,
    scope: QaScopeName,
    answer: QaAnswer,
    no_abstract: Sequence[QaNoAbstractItem],
    created_at: dt.datetime,
) -> uuid.UUID:
    """新增一筆問答紀錄，回它的 ID。`route` 取 `answer.route`（`retrieval_only` 由資料表的 CHECK
    擋下）。在呼叫端開好的交易裡做，不 commit。

    Raises:
        ValueError: `created_at` 沒有時區。
    """
    _aware(created_at, "created_at")
    items = [item.model_dump(mode="json") for item in no_abstract]
    value = connection.execute(
        _CREATE_LOG,
        {
            "owner_id": owner_id,
            "question": question,
            "scope": scope,
            "route": answer.route.value,
            "answer": answer.model_dump_json(),
            "no_abstract": json.dumps(items),
            "created_at": created_at,
        },
    ).scalar_one()
    return uuid.UUID(str(value))


def upsert_qa_usage(connection: Connection, *, owner_id: uuid.UUID, usage_date: dt.date) -> int:
    """`owner_id` 在 `usage_date`（台北時間的日期）的題數加一（原子的一句），回加完之後的題數。
    不 commit。"""
    value = connection.execute(
        _ADD_USAGE, {"owner_id": owner_id, "usage_date": usage_date}
    ).scalar_one()
    return int(value)


def delete_qa_log(connection: Connection, *, owner_id: uuid.UUID, log_id: uuid.UUID) -> bool:
    """刪掉 `owner_id` 自己的那一筆紀錄；不存在或是別人的都不刪、回 False。不 commit。"""
    return connection.execute(_DELETE_LOG, {"id": log_id, "owner_id": owner_id}).first() is not None


def delete_qa_logs(connection: Connection, *, owner_id: uuid.UUID) -> int:
    """刪掉 `owner_id` 的全部紀錄（只刪這個人的），回刪了幾筆。不 commit。"""
    return int(connection.execute(_DELETE_LOGS, {"owner_id": owner_id}).rowcount)


# --- 讀取 ---------------------------------------------------------------------------------


def list_qa_logs(
    viewer: Viewer,
    connection: Connection,
    *,
    after: tuple[dt.datetime, uuid.UUID] | None,
    limit: int,
) -> list[QaHistoryItem]:
    """`viewer` 自己的紀錄（摘要），照 `created_at DESC, id DESC`，從 `after`（上一頁最後一筆的
    時間與 ID）之後最多 `limit` 筆。

    Raises:
        ValueError: `limit` 不是正整數、`after` 的時間沒有時區；讀回的列不合模型。
        TypeError: `viewer` 不是 `MemberViewer`。
    """
    if type(limit) is not int or limit < 1:
        raise ValueError("limit 要是正整數")
    if after is not None:
        _aware(after[0], "after 的時間")
    visible = visible_owner_only_rows(viewer, alias="qa_log")
    keyset = "" if after is None else " AND (created_at, id) < (:after_at, :after_id)"
    rows = (
        connection.execute(
            text(
                f"SELECT {_SUMMARY_COLUMNS} FROM qa_log"
                f" WHERE {visible}{keyset}"
                " ORDER BY created_at DESC, id DESC LIMIT :limit"
            ),
            {
                "after_at": None if after is None else after[0],
                "after_id": None if after is None else after[1],
                "limit": limit,
            },
        )
        .mappings()
        .all()
    )
    return [_item(row) for row in rows]


def count_qa_logs(viewer: Viewer, connection: Connection) -> int:
    """`viewer` 自己的紀錄筆數。

    Raises:
        TypeError: `viewer` 不是 `MemberViewer`。
    """
    visible = visible_owner_only_rows(viewer, alias="qa_log")
    value = connection.execute(text(f"SELECT count(*) FROM qa_log WHERE {visible}")).scalar_one()
    return int(value)


def find_qa_log(viewer: Viewer, connection: Connection, log_id: uuid.UUID) -> QaHistoryEntry | None:
    """`viewer` 自己的那一筆的完整內容；不存在或是別人的回 None。

    Raises:
        ValueError: 讀回的 `answer` 或清單不合模型。
        TypeError: `viewer` 不是 `MemberViewer`。
    """
    visible = visible_owner_only_rows(viewer, alias="qa_log")
    row = (
        connection.execute(
            text(f"SELECT {_ENTRY_COLUMNS} FROM qa_log WHERE {visible} AND id = :id"),
            {"id": log_id},
        )
        .mappings()
        .one_or_none()
    )
    return None if row is None else _entry(row)


def get_qa_usage_count(viewer: Viewer, connection: Connection, usage_date: dt.date) -> int:
    """`viewer` 自己在 `usage_date`（台北時間的日期）用掉幾題；那天還沒有列是 0。

    Raises:
        TypeError: `viewer` 不是 `MemberViewer`。
    """
    visible = visible_owner_only_rows(viewer, alias="qa_usage")
    value = connection.execute(
        text(f"SELECT question_count FROM qa_usage WHERE {visible} AND usage_date = :usage_date"),
        {"usage_date": usage_date},
    ).scalar_one_or_none()
    return 0 if value is None else int(value)
