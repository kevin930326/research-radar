"""個人文獻庫：列出、加入、移出、復原（Story 3.16、FR-7、FR-35、FR-50、NFR-16、AD-4、AD-26）。

- 每個寫入在一個交易裡做完：`permissions.require` → 改資料 → 同一個交易寫一筆稽核（成員或管理者
  身分，`domain/audit.member_audit_event`）。沒有真的改到資料（已經在文獻庫）不寫稽核。
- 看不到、不存在、被排除的論文、別人的那一筆：一律回 None（api 回同一個 404，ADR-0002）；不先查
  存在，「看得到」只在 repo 的一句帶可見條件的查詢裡判斷。
- 加入：一句 `INSERT … SELECT … ON CONFLICT DO NOTHING`；沒寫入時查自己的文獻庫，有就回原本那一筆
  （`added_via`、`added_at` 不變），沒有就是看不到。
- 移出：讀自己的那一筆 → 讀論文列（刪掉之後，私人論文就看不到了）→ 整列複製到 `deleted_record`
  → 刪 → 稽核；回移出前的那一筆，只有論文列的 `in_my_library` 改成假（已經不在了，ADR-0053
  更新 2026-11-21）。加入、復原回的那一筆在交易裡讀論文列，本來就是真。
- 復原：這篇已經在自己的文獻庫 → 回現在那一筆、不動任何封存（稽核記 `restored: false`、對象與
  `added_via` 都是現在那一筆）；不在 → 讀自己最新的一筆封存，用原本的 `id`／`added_via`／`added_at`
  寫回、刪掉那筆封存、稽核；沒有封存 → None。
- 同時兩個請求：三個寫入在交易一開始拿（成員, 論文）的交易級 advisory lock
  （`domain/library.library_item_lock_key`、`Database.transaction_lock`），同一位成員對同一篇的加入、
  移出、復原排隊做完，交錯不會讓復原拿錯筆。兩張表的應用程式角色都沒有 UPDATE，所以不鎖列
  （PostgreSQL 鎖列要 UPDATE 權限）。第二道防線：移出時複製不到或刪不到、復原時寫不回或封存刪
  不到，就當作另一個請求先做完了，整個交易退回（不留多的封存、不寫稽核），照「不在」回 None。
- 移出的兩個新檢查（Story 6.7、ADR-0013「2026-12-19 補：開啟與刪除」）：這位成員對這篇有還沒刪
  的 `pdf_file`（`LibraryItemHasPdfError`，先檢查）、這篇是手填書目（`origin = manual`，
  `LibraryItemIsManualEntryError`）就拒絕、什麼都不改。只讀、不拿配額鎖、不鎖 `pdf_file`
  （INVENTORY B15）；等確認中的上傳項目不算。
- 刪除手填書目（Story 6.7、AD-26）：鎖（成員, 論文）→ 自己的那一筆 → 鎖住這篇手填書目
  （`FOR NO KEY UPDATE`）→ 還有自己沒刪的 PDF 就拒絕（`ManualEntryHasPdfError`）→ 文獻庫那一筆與
  論文列都複製到 `deleted_record` → 刪文獻庫那一筆 → 稽核。論文列與跟著它的資料這一輪留著（列為
  Kevin 的決定）；沒有任何人的文獻庫有它、全實驗室看不到，所以誰都讀不到。復原看到論文列的副本就
  照「沒有封存」回 None（不把刪掉的書目帶回來）。
- 清單：`added_at DESC, id DESC` 的 keyset 分頁，一頁 `LIBRARY_PAGE_SIZE` 篇，另給總篇數。篩選
  （Story 6.11、`LibraryFilter`）：加入方式、「有我的 PDF」（自己還沒刪的 `pdf_file`，不看加入
  方式）、「追蹤範圍外」，可以同時用；總篇數是篩選之後的。每一筆另帶「有沒有我的 PDF」「是不是
  手填書目」與出處的名稱（ADR-0083）；加入、移出、復原回的那一筆也帶。
- 日誌只有 id，不帶論文標題、出處這類內容。
"""

import uuid
from collections.abc import Sequence
from dataclasses import replace

import structlog

from radar.domain.audit import member_audit_event
from radar.domain.library import (
    LIBRARY_PAGE_SIZE,
    AddedVia,
    DeletedSource,
    LibraryCursor,
    LibraryEntry,
    LibraryFilter,
    LibraryItem,
    LibraryPage,
    encode_library_cursor,
    library_item_lock_key,
)
from radar.domain.papers import PaperOrigin
from radar.domain.permissions import Action, require
from radar.domain.viewer import MemberViewer
from radar.repo.audit import create_audit_event
from radar.repo.db import Database, DbConnection
from radar.repo.deleted_records import (
    create_deleted_record,
    create_deleted_record_copy,
    delete_deleted_record,
    find_deleted_library_item,
    find_deleted_manual_entry,
)
from radar.repo.library import (
    count_library_items,
    create_library_item,
    create_restored_library_item,
    delete_library_item,
    find_library_item,
    list_library_items,
)
from radar.repo.paper_rows import find_paper_rows
from radar.repo.papers import (
    find_library_paper_venues,
    find_manual_entry_record,
    find_paper_processing_facts,
)
from radar.repo.uploads import find_live_pdf_file, list_live_pdf_files

log = structlog.get_logger(__name__)


class _ChangedMeanwhileError(Exception):
    """交易裡要動的那一列被另一個請求先刪掉了：丟它讓整個交易退回，外面照「不在」處理。"""


class LibraryItemHasPdfError(Exception):
    """移出：這位成員對這篇有還沒刪的 PDF（api 回 409 `library_item_has_pdf`；什麼都沒改）。"""


class LibraryItemIsManualEntryError(Exception):
    """移出：這篇是手填書目（api 回 409 `library_item_manual_entry`；什麼都沒改）。"""


class ManualEntryHasPdfError(Exception):
    """刪除手填書目：還有這位成員沒刪的 PDF（api 回 409 `manual_entry_has_pdf`；什麼都沒改）。"""


# 稽核事件的動作與對象（小寫識別字，寫出去之後不改名）。
ADD_LIBRARY_ITEM_ACTION = "add_library_item"
REMOVE_LIBRARY_ITEM_ACTION = "remove_library_item"
RESTORE_LIBRARY_ITEM_ACTION = "restore_library_item"
DELETE_MANUAL_ENTRY_ACTION = "delete_manual_entry"
LIBRARY_ITEM_TARGET = "library_item"
PAPER_TARGET = "paper"


def _entries(
    viewer: MemberViewer,
    connection: DbConnection,
    items: Sequence[LibraryItem],
    *,
    with_pdf: frozenset[uuid.UUID] | None = None,
) -> tuple[LibraryEntry, ...]:
    """每一筆配上論文列、「有沒有我的 PDF」「是不是手填書目」與出處，順序照 `items`。論文列讀不到的
    （同時被別的請求移出、私人論文就看不到了）跳過，記一筆只有 id 的警告。`with_pdf` 是呼叫端已經
    讀好的「有我的 PDF」的論文 ID（「有我的 PDF」篩選用的那一份，篩選與每一筆的旗標因此一定一致）；
    沒給就讀這幾篇的。"""
    paper_ids = [item.paper_id for item in items]
    rows = find_paper_rows(viewer, connection, paper_ids)
    if with_pdf is None:
        with_pdf = _papers_with_my_pdf(viewer, connection, paper_ids)
    venues = find_library_paper_venues(viewer, connection, paper_ids)
    for item in items:
        if item.paper_id not in rows:
            log.warning(
                "文獻庫的一筆讀不到論文列，跳過",
                library_item_id=str(item.id),
                paper_id=str(item.paper_id),
            )
    return tuple(
        LibraryEntry(
            item=item,
            paper=rows[item.paper_id],
            has_my_pdf=item.paper_id in with_pdf,
            is_manual_entry=item.paper_id in venues and venues[item.paper_id].is_manual_entry,
            venue_name=venues[item.paper_id].venue_name if item.paper_id in venues else None,
        )
        for item in items
        if item.paper_id in rows
    )


def _papers_with_my_pdf(
    viewer: MemberViewer, connection: DbConnection, paper_ids: Sequence[uuid.UUID] | None
) -> frozenset[uuid.UUID]:
    """`viewer` 自己還沒刪的 `pdf_file` 所在的論文 ID（`paper_ids` 有給時只看這幾篇）。"""
    pdfs = list_live_pdf_files(viewer, connection, owner_id=viewer.member_id, paper_ids=paper_ids)
    return frozenset(pdf.paper_id for pdf in pdfs)


def _entry(viewer: MemberViewer, connection: DbConnection, item: LibraryItem) -> LibraryEntry:
    """一筆配上論文列。在自己文獻庫裡的論文一定看得到；讀不到表示那一筆同時被另一個請求移出了
    （私人論文就看不到了）。

    Raises:
        _ChangedMeanwhileError: 讀不到這一篇的論文列（呼叫端讓交易退回、照「不在」處理）。
    """
    entries = _entries(viewer, connection, [item])
    if not entries:
        raise _ChangedMeanwhileError
    return entries[0]


def list_library(
    viewer: MemberViewer,
    database: Database,
    *,
    after: LibraryCursor | None,
    filters: LibraryFilter | None = None,
) -> LibraryPage:
    """`viewer` 自己的文獻庫的一頁（從 `after` 之後；None 是第一頁），加上總篇數。`filters`
    （Story 6.11）沒給或都是預設值時和沒有篩選一樣；有給時總篇數是篩選之後的。「有我的 PDF」的
    篩選、總篇數與每一筆的旗標用同一次讀到的 PDF（中間有人刪 PDF 也不會列出旗標是假的那一筆）。"""
    chosen = filters or LibraryFilter()
    with database.transaction() as connection:
        with_pdf = _papers_with_my_pdf(viewer, connection, None) if chosen.has_my_pdf else None
        paper_ids = None if with_pdf is None else sorted(with_pdf)
        items = list_library_items(
            viewer,
            connection,
            after=after,
            limit=LIBRARY_PAGE_SIZE + 1,
            added_via=chosen.added_via,
            paper_ids=paper_ids,
            out_of_scope=chosen.out_of_scope,
        )
        page, more = items[:LIBRARY_PAGE_SIZE], len(items) > LIBRARY_PAGE_SIZE
        total = count_library_items(
            viewer,
            connection,
            added_via=chosen.added_via,
            paper_ids=paper_ids,
            out_of_scope=chosen.out_of_scope,
        )
        entries = _entries(viewer, connection, page, with_pdf=with_pdf)
    next_cursor = encode_library_cursor(LibraryCursor.after(page[-1])) if more else None
    return LibraryPage(entries=entries, next_cursor=next_cursor, total=total)


def add_library_item(
    actor: MemberViewer, database: Database, paper_id: uuid.UUID
) -> LibraryEntry | None:
    """把 `actor` 看得到的論文加進自己的文獻庫（`added_via = manual`），寫稽核，回新增的那一筆。

    已經在文獻庫（任何 `added_via`）時不變更、不寫稽核，回原本那一筆。看不到、不存在、被排除的
    非研究文章（或同時被另一個請求移出、讀不到論文列）回 None。

    Raises:
        PermissionDeniedError: `actor` 不能加入（權限表）。
    """
    require(actor, Action.ADD_LIBRARY_ITEM, actor.member_id)
    try:
        with database.transaction() as connection:
            Database.transaction_lock(connection, library_item_lock_key(actor.member_id, paper_id))
            created = create_library_item(
                connection,
                actor,
                owner_id=actor.member_id,
                paper_id=paper_id,
                added_via=AddedVia.MANUAL,
            )
            if created is None:
                existing = find_library_item(actor, connection, paper_id)
                return None if existing is None else _entry(actor, connection, existing)
            create_audit_event(
                connection,
                member_audit_event(
                    actor,
                    action=ADD_LIBRARY_ITEM_ACTION,
                    target_type=LIBRARY_ITEM_TARGET,
                    target_id=created.id,
                    detail={"paper_id": str(paper_id), "added_via": created.added_via.value},
                ),
            )
            entry = _entry(actor, connection, created)
    except _ChangedMeanwhileError:
        log.info("要加入的那一篇同時被另一個請求移出", paper_id=str(paper_id))
        return None
    log.info("已加入文獻庫", library_item_id=str(created.id), paper_id=str(paper_id))
    return entry


def remove_library_item(
    actor: MemberViewer, database: Database, paper_id: uuid.UUID
) -> LibraryEntry | None:
    """把 `paper_id` 移出 `actor` 自己的文獻庫：先複製到 `deleted_record` 再刪，寫稽核，回移出前的
    那一筆，只有論文列的 `in_my_library` 是假（已經不在了）。不在自己的文獻庫（或同時被另一個請求
    移出了）回 None；別人的那一筆不動。

    Raises:
        PermissionDeniedError: `actor` 不是這一筆的擁有者（權限表）。
        LibraryItemHasPdfError: `actor` 對這篇有還沒刪的 PDF（什麼都沒改）。
        LibraryItemIsManualEntryError: 這篇是手填書目（什麼都沒改）。
    """
    try:
        with database.transaction() as connection:
            Database.transaction_lock(connection, library_item_lock_key(actor.member_id, paper_id))
            item = find_library_item(actor, connection, paper_id)
            if item is None:
                return None
            require(actor, Action.REMOVE_LIBRARY_ITEM, item.owner_id)
            _refuse_removal(actor, connection, paper_id)
            # 刪掉之前讀論文列：私人論文移出之後就看不到了。
            entry = _entry(actor, connection, item)
            record_id = create_deleted_record(
                connection,
                source=DeletedSource.LIBRARY_ITEM,
                source_id=item.id,
                deleted_by_member_id=actor.member_id,
            )
            if record_id is None or delete_library_item(connection, item.id) is None:
                raise _ChangedMeanwhileError
            create_audit_event(
                connection,
                member_audit_event(
                    actor,
                    action=REMOVE_LIBRARY_ITEM_ACTION,
                    target_type=LIBRARY_ITEM_TARGET,
                    target_id=item.id,
                    detail={
                        "paper_id": str(paper_id),
                        "added_via": item.added_via.value,
                        "deleted_record_id": str(record_id),
                    },
                ),
            )
    except _ChangedMeanwhileError:
        log.info("要移出的那一筆已經被另一個請求移出", paper_id=str(paper_id))
        return None
    log.info("已移出文獻庫", library_item_id=str(item.id), deleted_record_id=str(record_id))
    # 論文列是刪掉之前讀的（那時還在）；回應要說「已經不在」（ADR-0053 更新 2026-11-21）。
    return replace(entry, paper=replace(entry.paper, in_my_library=False))


def restore_library_item(
    actor: MemberViewer, database: Database, paper_id: uuid.UUID
) -> LibraryEntry | None:
    """把 `actor` 最近一次移出的 `paper_id` 復原成原本那一筆（`id`、`added_via`、`added_at` 不變），
    刪掉那筆封存、寫稽核，回現在文獻庫裡的那一筆。

    那篇已經在自己的文獻庫時不寫入、**不動任何封存**，回現在那一筆（冪等：重送幾次都是同樣的
    200 與同一筆），稽核記一筆 `restored: false`。不在文獻庫、自己也沒有這一篇的封存（或是別人的）
    回 None。

    Raises:
        PermissionDeniedError: `actor` 不是這一筆或這筆封存的擁有者（權限表）。
    """
    try:
        with database.transaction() as connection:
            Database.transaction_lock(connection, library_item_lock_key(actor.member_id, paper_id))
            current = find_library_item(actor, connection, paper_id)
            deleted_entry = find_deleted_manual_entry(actor, connection, paper_id)
            if current is None and deleted_entry is not None:
                # 刪掉的手填書目：文獻庫那一筆的封存還在，但不帶回來（照「沒有封存」）。
                return None
            if current is not None:
                require(actor, Action.ADD_LIBRARY_ITEM, current.owner_id)
                _audit_restore(actor, connection, current, record_id=None)
                entry = _entry(actor, connection, current)
                log.info(
                    "要復原的那一篇已經在文獻庫，不動封存",
                    library_item_id=str(current.id),
                )
                return entry
            record = find_deleted_library_item(actor, connection, paper_id)
            if record is None:
                return None
            require(actor, Action.ADD_LIBRARY_ITEM, record.item.owner_id)
            restored = create_restored_library_item(connection, record.item)
            if restored is None or not delete_deleted_record(connection, record.record_id):
                raise _ChangedMeanwhileError
            _audit_restore(actor, connection, restored, record_id=record.record_id)
            entry = _entry(actor, connection, restored)
    except _ChangedMeanwhileError:
        log.info("要復原的那一篇同時被另一個請求改了", paper_id=str(paper_id))
        return None
    log.info(
        "已復原文獻庫的一篇",
        library_item_id=str(restored.id),
        deleted_record_id=str(record.record_id),
    )
    return entry


def _refuse_removal(actor: MemberViewer, connection: DbConnection, paper_id: uuid.UUID) -> None:
    """移出前的兩個檢查（只讀；不拿配額鎖、不鎖 `pdf_file`，INVENTORY B15）。兩種都符合時先回
    「有 PDF」（EXPERIENCE：先刪 PDF）。

    Raises:
        LibraryItemHasPdfError: `actor` 對這篇有還沒刪的 PDF。
        LibraryItemIsManualEntryError: 這篇是手填書目。
    """
    owner_id = actor.member_id
    if (
        find_live_pdf_file(actor, connection, owner_id=owner_id, paper_id=paper_id, lock=False)
        is not None
    ):
        raise LibraryItemHasPdfError
    facts = find_paper_processing_facts(actor, connection, paper_id)
    if facts is not None and facts.origin is PaperOrigin.MANUAL:
        raise LibraryItemIsManualEntryError


def delete_manual_entry(
    actor: MemberViewer, database: Database, paper_id: uuid.UUID
) -> uuid.UUID | None:
    """刪掉 `actor` 自己的手填書目 `paper_id`（AD-26）：文獻庫那一筆與論文列先複製到
    `deleted_record`，再刪文獻庫那一筆，寫稽核；回刪掉的論文 ID。不在自己的文獻庫、不是手填書目、
    已經刪過（或同時被另一個請求刪了）回 None（api 回同一個 404）。

    Raises:
        PermissionDeniedError: `actor` 不是這一筆的擁有者（權限表）。
        ManualEntryHasPdfError: 還有 `actor` 沒刪的 PDF（什麼都沒改）。
    """
    try:
        with database.transaction() as connection:
            Database.transaction_lock(connection, library_item_lock_key(actor.member_id, paper_id))
            item = find_library_item(actor, connection, paper_id)
            if item is None:
                return None
            require(actor, Action.REMOVE_LIBRARY_ITEM, item.owner_id)
            paper = find_manual_entry_record(actor, connection, paper_id, lock=True)
            if paper is None:
                return None
            owner_id = actor.member_id
            live = find_live_pdf_file(
                actor, connection, owner_id=owner_id, paper_id=paper_id, lock=False
            )
            if live is not None:
                raise ManualEntryHasPdfError
            item_record = create_deleted_record(
                connection,
                source=DeletedSource.LIBRARY_ITEM,
                source_id=item.id,
                deleted_by_member_id=owner_id,
            )
            if item_record is None:
                raise _ChangedMeanwhileError
            paper_record = create_deleted_record_copy(
                connection,
                source=DeletedSource.PAPER,
                source_id=paper_id,
                content=paper,
                owner_id=owner_id,
                deleted_by_member_id=owner_id,
            )
            if delete_library_item(connection, item.id) is None:
                raise _ChangedMeanwhileError
            create_audit_event(
                connection,
                member_audit_event(
                    actor,
                    action=DELETE_MANUAL_ENTRY_ACTION,
                    target_type=PAPER_TARGET,
                    target_id=paper_id,
                    detail={
                        "library_item_id": str(item.id),
                        "deleted_record_ids": [str(item_record), str(paper_record)],
                    },
                ),
            )
    except _ChangedMeanwhileError:
        log.info("要刪的手填書目同時被另一個請求改了", paper_id=str(paper_id))
        return None
    log.info("已刪除手填書目", paper_id=str(paper_id), library_item_id=str(item.id))
    return paper_id


def _audit_restore(
    actor: MemberViewer,
    connection: DbConnection,
    item: LibraryItem,
    *,
    record_id: uuid.UUID | None,
) -> None:
    """復原的稽核：對象與 `added_via` 都是現在文獻庫裡的那一筆；真的寫回時多記用掉的封存 id。"""
    detail: dict[str, object] = {
        "paper_id": str(item.paper_id),
        "added_via": item.added_via.value,
        "restored": record_id is not None,
    }
    if record_id is not None:
        detail["deleted_record_id"] = str(record_id)
    create_audit_event(
        connection,
        member_audit_event(
            actor,
            action=RESTORE_LIBRARY_ITEM_ACTION,
            target_type=LIBRARY_ITEM_TARGET,
            target_id=item.id,
            detail=detail,
        ),
    )
