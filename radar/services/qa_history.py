"""問答紀錄與每日題數（Story 5.3、FR-31、FR-35、NFR-16、AD-4、AD-13、AD-26、AD-27、ADR-0076）。

- **存紀錄＋加題數**（`record_qa_answer`）：問答的端點把它接在 `services/qa.stream_question` 的
  `on_answer`（一題正常結束、送 `done` 之前）。`require(actor, ask_question, actor 自己)` 之後在
  **同一個交易**裡：
  - `route` 是 `retrieval_only`：不寫任何列（Kevin 2026-12-09 決定）。
  - 其他四種：新增一筆 `qa_log`（問題原文、範圍、`QaAnswer`、「可能相關、但沒有摘要」清單、時間）。
  - `QaAnswer.route` 是 `answer`（＝至少一個出處通過驗證）：`qa_usage` 加一（原子的一句 upsert）。
    沒有出處的 `answer` 已經被記成 `not_found`，不扣。
  - 回今天還剩幾題（`max(0, 上限 − 已用)`）。任何一步失敗整個交易退回（兩邊都不留），例外往外丟：
    串流改送 `error`、不送 `done`。
  中途離開、逾時、模型失敗時 `on_answer` 不會被叫，所以不存、不扣。
- **日期**一律是 `clock()` 換成台北時間（`domain/snapshot.DATA_TIMEZONE`）的日期；開始時檢查與結束時
  加一各自取一次時鐘（跨過午夜的那一題算在結束那一天）。
- **開始時檢查、正常結束時才加一**：同時好幾條串流時，一天最多會超過上限「同時串流上限 − 1」題
  （ADR-0076 接受）。
- **列出**：自己的紀錄（摘要），照 `created_at DESC, id DESC` 的 keyset 分頁、一頁
  `QA_HISTORY_PAGE_SIZE` 筆，另給總筆數（和這一頁同一份唯讀快照）。下一頁的位置字串和文獻庫
  同一種寫法（`domain/library` 的（時間, ID）編碼，只收它產生的字串）。
- **讀單筆**：自己的完整紀錄；不存在、別人的、讀回的內容驗不過，都回 None（api 回同一個 404）。
- **刪除**：直接刪，不複製到 `deleted_record`（AD-26 的例外）；同一個交易寫一筆稽核，只記「刪了
  幾筆」（不記問題、回答、論文 ID、紀錄 ID）；沒有真的刪到不寫稽核。刪紀錄不動 `qa_usage`。
- 讀取一律經 `repo/qa_history` 的讀取函式（帶 `repo/visibility.visible_owner_only_rows`）。
- 日誌只記代碼與數字，不記問題、回答、論文 ID、紀錄 ID（NFR-15）。
"""

import datetime as dt
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from typing import Final

import structlog
from pydantic import ValidationError

from radar.domain.audit import member_audit_event
from radar.domain.budget import BudgetConfig
from radar.domain.contracts import (
    MemberStatus,
    QaHistoryDeleted,
    QaHistoryEntry,
    QaHistoryItem,
    QaHistoryPage,
    QaScopeName,
)
from radar.domain.library import LibraryCursor, decode_library_cursor, encode_library_cursor
from radar.domain.permissions import Action, require
from radar.domain.qa import QaRoute
from radar.domain.retrieval import RetrievalScope
from radar.domain.snapshot import DATA_TIMEZONE
from radar.domain.viewer import MemberViewer, SystemViewer
from radar.repo.audit import create_audit_event
from radar.repo.db import Database, DbConnection
from radar.repo.qa_history import (
    count_qa_logs,
    create_qa_log,
    delete_qa_log,
    delete_qa_logs,
    find_qa_log,
    get_qa_usage_count,
    list_qa_logs,
    upsert_qa_usage,
)
from radar.repo.uploads import count_member_upload_status
from radar.services.budget import get_budget_status
from radar.services.qa import QaCompleted
from radar.services.retrieval import MemberScope

log = structlog.get_logger(__name__)

# 問答紀錄清單一頁幾筆（UX 第 79 項：先列最近 20 筆，「再載入 20 筆」）。
QA_HISTORY_PAGE_SIZE: Final = 20

# 稽核事件的動作與對象（小寫識別字，寫出去之後不改名）。
DELETE_QA_LOG_ACTION = "delete_qa_log"
DELETE_ALL_QA_LOGS_ACTION = "delete_all_qa_logs"
QA_LOG_TARGET = "qa_log"


class QaHistoryUnreadableError(Exception):
    """問答紀錄清單讀回的內容不合模型（api 回 500 `internal_error`）。

    不帶 pydantic 的訊息、也不接著原本的例外（在 `except` 區塊外面丟，連 `__context__` 都沒有）：
    驗證錯誤的文字含 `input_value`（可能是問題原文），一路帶上去會被寫進 traceback 的日誌（審查
    R-H2）。
    """


@dataclass(frozen=True)
class QaHistorySetup:
    """問答紀錄與題數要的設定（行程啟動時組好；services 不讀設定檔）：每天的上限
    （`retrieval.yaml` 的 `qa_daily_question_limit`）、預算設定（`/me/status` 的「問答是否熔斷」）、
    時鐘（台北時間的日期、紀錄的時間）。

    Raises:
        ValueError: 上限不是正整數。
    """

    daily_limit: int
    budget: BudgetConfig
    clock: Callable[[], dt.datetime]

    def __post_init__(self) -> None:
        if type(self.daily_limit) is not int or self.daily_limit < 1:
            raise ValueError("每天的題數上限要是正整數")


def usage_date(now: dt.datetime) -> dt.date:
    """題數算在哪一天：`now` 換成台北時間的日期。

    Raises:
        ValueError: `now` 沒有時區。
    """
    if now.tzinfo is None or now.utcoffset() is None:
        raise ValueError("時鐘要帶時區")
    return now.astimezone(DATA_TIMEZONE).date()


def _scope_name(scope: MemberScope) -> QaScopeName:
    match RetrievalScope(scope):
        case RetrievalScope.PERSONAL:
            return "personal"
        case RetrievalScope.LAB:
            return "lab"
        case RetrievalScope.TRACKED:
            return "tracked"
        case _:
            raise ValueError("問答紀錄只收成員的三種範圍")


def _remaining(setup: QaHistorySetup, used: int) -> int:
    return max(0, setup.daily_limit - used)


def _own_id(actor: MemberViewer) -> uuid.UUID | None:
    """`require` 要的資源擁有者：這幾個動作的資源都是 actor 自己的。型別說是成員，但執行期拿到
    系統或公開身分時不先取 `member_id`（會丟 `AttributeError`），交給 `require` 照權限表擋成
    `PermissionDeniedError`（審查 A6）。"""
    return actor.member_id if isinstance(actor, MemberViewer) else None


# --- 存紀錄＋加題數 ---------------------------------------------------------------------------


def record_qa_answer(
    actor: MemberViewer,
    database: Database,
    setup: QaHistorySetup,
    *,
    question: str,
    scope: MemberScope,
    completed: QaCompleted,
) -> int:
    """一題正常結束：存紀錄、有出處的回答加一題，回今天還剩幾題（見模組說明）。

    Raises:
        PermissionDeniedError: `actor` 不是成員（權限表）。
        ValueError: 時鐘沒有時區、範圍不是成員的三種。
        Exception: 資料庫的錯原樣丟出（整個交易退回：紀錄與題數都不留）。
    """
    require(actor, Action.ASK_QUESTION, _own_id(actor))
    answer = completed.answer
    now = setup.clock()
    day = usage_date(now)
    saved = answer.route is not QaRoute.RETRIEVAL_ONLY
    # `QaAnswer` 保證 answer ⇔ 有通過驗證的出處（`grounded`）；這裡兩個都看，多一道便宜的防線
    # （審查 A7）。
    counted = answer.route is QaRoute.ANSWER and answer.grounded
    scope_name = _scope_name(scope)
    with database.transaction() as connection:
        if saved:
            create_qa_log(
                connection,
                owner_id=actor.member_id,
                question=question,
                scope=scope_name,
                answer=answer,
                no_abstract=completed.no_abstract,
                created_at=now,
            )
        if counted:
            used = upsert_qa_usage(connection, owner_id=actor.member_id, usage_date=day)
        else:
            used = get_qa_usage_count(actor, connection, day)
    remaining = _remaining(setup, used)
    log.info(
        "問答：存紀錄",
        route=answer.route.value,
        saved=saved,
        counted=counted,
        remaining_questions=remaining,
    )
    return remaining


# --- 題數與狀態 -------------------------------------------------------------------------------


def count_remaining_questions(
    viewer: MemberViewer, database: Database, setup: QaHistorySetup
) -> int:
    """`viewer` 今天（台北時間）還能問幾題。

    Raises:
        TypeError: `viewer` 不是 `MemberViewer`。
        ValueError: 時鐘沒有時區。
    """
    day = usage_date(setup.clock())
    with database.transaction() as connection:
        used = get_qa_usage_count(viewer, connection, day)
    return _remaining(setup, used)


def get_member_status(
    viewer: MemberViewer, database: Database, setup: QaHistorySetup
) -> MemberStatus:
    """`GET /api/v1/me/status` 的內容：今天還能問幾題、每天的上限、問答是不是熔斷了（只檢索；
    `services/budget.get_budget_status`，和問答開始時看的同一個判斷），以及自己上傳的三個數字
    （`repo/uploads.count_member_upload_status`，Story 6.4）。

    Raises:
        TypeError: `viewer` 不是 `MemberViewer`。
        ValueError: 時鐘沒有時區。
    """
    now = setup.clock()
    day = usage_date(now)
    with database.transaction() as connection:
        used = get_qa_usage_count(viewer, connection, day)
        # 上傳的三個數字（Story 6.4）：同一個交易、只算 `viewer` 自己的。
        uploads = count_member_upload_status(viewer, connection)
    retrieval_only = get_budget_status(
        SystemViewer(), database, setup.budget, now=now
    ).retrieval_only
    return MemberStatus(
        remaining_questions=_remaining(setup, used),
        daily_question_limit=setup.daily_limit,
        qa_retrieval_only=retrieval_only,
        processing_uploads=uploads.processing,
        unseen_uploads=uploads.unseen,
        awaiting_confirmation=uploads.awaiting,
    )


# --- 列出、讀單筆 -----------------------------------------------------------------------------


def encode_qa_history_cursor(item: QaHistoryItem) -> str:
    """接在 `item` 之後的位置字串（和文獻庫同一種寫法：時間＋ID 的 URL 安全 base64）。"""
    return encode_library_cursor(LibraryCursor(added_at=item.created_at, item_id=item.id))


def decode_qa_history_cursor(value: str) -> tuple[dt.datetime, uuid.UUID]:
    """`encode_qa_history_cursor` 的反向；只收它產生的寫法。

    Raises:
        ValueError: 不是它產生的字串。
    """
    cursor = decode_library_cursor(value)
    return cursor.added_at, cursor.item_id


def list_qa_history(
    viewer: MemberViewer, database: Database, *, after: tuple[dt.datetime, uuid.UUID] | None
) -> QaHistoryPage:
    """`viewer` 自己的問答紀錄的一頁（從 `after` 之後；None 是第一頁），加上總筆數（同一份快照）。

    Raises:
        TypeError: `viewer` 不是 `MemberViewer`。
        QaHistoryUnreadableError: 讀回的列不合模型（記一筆只有錯誤類別的警告後丟出，沒有
            `__cause__`、`__context__`）。
    """
    # 清單與總筆數從同一份快照讀（唯讀、REPEATABLE READ）：中間有別的請求刪紀錄時兩個數字仍對得上
    # （審查 C-M6）。讀回的列驗不過（資料表的 CHECK 擋得住的欄位，正常不會發生）：記一筆只有錯誤
    # 類別的警告，再丟一個不帶 pydantic 訊息的錯誤（api 回 500，不當成 cursor 不對，審查 A5）。
    # 這個錯誤在 `except` 區塊**外面**才丟：連 `__context__` 都沒有。只寫 `from None` 不夠——它
    # 留著 `__context__`，而 Starlette 的中介層（`BaseHTTPMiddleware.call_next`）會用
    # `raise exc from exc.__cause__ or exc.__context__` 把它接回去，全站錯誤處理記 traceback 時就會
    # 帶出含 `input_value`（可能是問題原文）的驗證訊息（審查 R-H2）。
    read = _read_history_page(viewer, database, after=after)
    if read is None:
        raise QaHistoryUnreadableError
    items, total = read
    page, more = items[:QA_HISTORY_PAGE_SIZE], len(items) > QA_HISTORY_PAGE_SIZE
    next_cursor = encode_qa_history_cursor(page[-1]) if more else None
    return QaHistoryPage(items=tuple(page), next_cursor=next_cursor, total=total)


def _read_history_page(
    viewer: MemberViewer, database: Database, *, after: tuple[dt.datetime, uuid.UUID] | None
) -> tuple[list[QaHistoryItem], int] | None:
    """一頁（多讀一筆，看有沒有下一頁）與總筆數；讀回的列驗不過：記一筆只有錯誤類別的警告、
    回 None。"""
    try:
        with database.read_only_snapshot_transaction() as connection:
            items = list_qa_logs(viewer, connection, after=after, limit=QA_HISTORY_PAGE_SIZE + 1)
            return items, count_qa_logs(viewer, connection)
    except ValidationError as error:
        log.warning("問答紀錄清單讀回的內容不合格式", error_type=type(error).__name__)
        return None


def get_qa_history_entry(
    viewer: MemberViewer, database: Database, log_id: uuid.UUID
) -> QaHistoryEntry | None:
    """`viewer` 自己的那一筆的完整內容；不存在、別人的、讀回的內容驗不過（記一筆只有錯誤類別的
    警告）都回 None。

    Raises:
        TypeError: `viewer` 不是 `MemberViewer`。
    """
    try:
        with database.transaction() as connection:
            return find_qa_log(viewer, connection, log_id)
    except ValueError as error:
        log.warning("問答紀錄讀回的內容不合格式，當成不存在", error_type=type(error).__name__)
        return None


# --- 刪除 -----------------------------------------------------------------------------------


def delete_qa_history_entry(
    actor: MemberViewer, database: Database, log_id: uuid.UUID
) -> QaHistoryDeleted | None:
    """刪掉 `actor` 自己的那一筆（直接刪），寫稽核（只記刪了幾筆）。不存在或是別人的回 None（別人的
    那一筆不動）。題數不變。

    Raises:
        PermissionDeniedError: `actor` 不是成員（權限表）。
    """
    # 刪的 SQL 只刪 `owner_id` 是 actor 的列，所以資源的擁有者就是 actor 自己。
    require(actor, Action.DELETE_QA_LOG, _own_id(actor))
    with database.transaction() as connection:
        if not delete_qa_log(connection, owner_id=actor.member_id, log_id=log_id):
            return None
        _audit_delete(actor, connection, action=DELETE_QA_LOG_ACTION, deleted=1)
    log.info("已刪問答紀錄", deleted_count=1)
    return QaHistoryDeleted(deleted_count=1)


def delete_all_qa_history(actor: MemberViewer, database: Database) -> QaHistoryDeleted:
    """刪掉 `actor` 自己的全部問答紀錄（包含還沒列到畫面上的；別人的一筆都不動），回刪了幾筆。有刪
    到才寫稽核。題數不變。

    Raises:
        PermissionDeniedError: `actor` 不是成員（權限表）。
    """
    require(actor, Action.DELETE_QA_LOG, _own_id(actor))
    with database.transaction() as connection:
        deleted = delete_qa_logs(connection, owner_id=actor.member_id)
        if deleted:
            _audit_delete(actor, connection, action=DELETE_ALL_QA_LOGS_ACTION, deleted=deleted)
    log.info("已刪全部問答紀錄", deleted_count=deleted)
    return QaHistoryDeleted(deleted_count=deleted)


def _audit_delete(
    actor: MemberViewer, connection: DbConnection, *, action: str, deleted: int
) -> None:
    """刪除的稽核：只記「刪了幾筆」（AD-26：使用者刪自己的問答紀錄只記有刪除）。"""
    create_audit_event(
        connection,
        member_audit_event(
            actor,
            action=action,
            target_type=QA_LOG_TARGET,
            target_id=None,
            detail={"deleted_count": deleted},
        ),
    )
