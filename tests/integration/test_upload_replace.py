"""確認取代（Story 6.5b、ADR-0013「同一篇的第二份 PDF」第 4 點）對真的 PostgreSQL、假的物件儲存：

- 換掉：舊的 `pdf_file` 標成已刪除、整列複製到 `deleted_record`、寫稽核事件；新的建 `pdf_file`
  （物件不搬）、`matched`；交易之後放掉舊的物件。已用＝原本 − 舊的 ＋ 新的。
- 先算配額：1,516 − 25 ＋ 50 ＞ 1,536 → 拒絕，兩份都不動、舊的還開得到、已用還是 1,516。
- 重新判斷：舊的已經沒了 → `matched`；同一篇兩個在等，確認第二個時比的是剛換上去的那一份。
- 不換：`declined`／`replace_confirm`、新的放掉、舊的還在。
- 狀態不對、沒勾聲明、那一篇被排除、別人的、不存在的：固定的錯、什麼都不改；api 三種 404 一樣。
- 每一個寫入點之後當掉：整個交易退回、重做只換一次；交易之後放掉出錯：回應照常、下一次點補放。
- 兩個分頁同時按：只換一次（用 `pg_locks` 證明第二個真的在等）。
- 配額的通用檢查：一路做確認取代、放在這一篇、三個手動的決定，背景一直取樣兩個不等式。
- 稽核事件與日誌不帶檔名、標題、DOI、論文 ID。

論文、DOI、標題都是測試自己編的。
"""

import json
import threading
import uuid
from dataclasses import replace
from typing import Any

import psycopg
import pytest
from structlog.testing import capture_logs

from radar.adapters.fake import FakeObjectStore
from radar.domain.uploads import MIB, QuotaUsage, UploadStatus
from radar.domain.viewer import MemberViewer, SystemViewer
from radar.repo.db import Database
from radar.repo.papers import find_upload_target
from radar.repo.uploads import count_upload_quota, update_upload_item_reading
from radar.services import uploads as upload_service
from radar.services.library import (
    LibraryItemHasPdfError,
    add_library_item,
    remove_library_item,
    restore_library_item,
)
from radar.services.uploads import (
    MatchOutcome,
    UploadDecision,
    UploadItemNotFoundError,
    UploadItemStatusChangedError,
    UploadPaperUnavailableError,
    UploadQuotaExceededError,
    change_upload_item_status,
    confirm_upload_candidate,
    confirm_upload_replace,
    decline_upload_items,
    place_upload_on_paper,
    reject_upload_candidate,
    save_upload_manual_entry,
    start_upload_batch,
)
from tests.database import TestDatabase, migrate
from tests.integration.test_upload_decide import (
    FILENAME_CANARY,
    MANUAL,
    _api,
    _api_member,
    _api_post,
    _crash_after,
    _decide,
    _to_confirm,
    _to_manual,
    _while_holding_the_quota_lock,
)
from tests.integration.test_upload_match import (
    TITLE,
    FakeLookup,
    _found,
    _item,
    _library,
    _match,
    _parsed,
    _pdf_files,
    _row,
    _setup,
    _tracked,
    _while_matching_holds_the_paper,
)
from tests.integration.test_upload_target import mismatched
from tests.integration.upload_support import (
    CONFIG,
    Chunks,
    Enqueued,
    app_sql,
    counted_item,
    new_member,
    pdf_bytes,
    receive,
    stored_key,
)

DOI = "10.1/replace-canary"
PRIVATE_DOI = "10.1/private-import"


@pytest.fixture
def db(fresh_database: TestDatabase) -> TestDatabase:
    migrate(fresh_database)
    return fresh_database


@pytest.fixture
def database(db: TestDatabase) -> Database:
    return Database(db.app_url, connect_timeout=5, pool_size=6)


@pytest.fixture
def alice(db: TestDatabase) -> MemberViewer:
    return new_member(db, "測試甲")


@pytest.fixture
def bob(db: TestDatabase) -> MemberViewer:
    return new_member(db, "測試乙")


def _usage(database: Database, owner: MemberViewer) -> QuotaUsage:
    with database.transaction() as connection:
        return count_upload_quota(SystemViewer(), connection, owner_id=owner.member_id)


def _counted(database: Database, owner: MemberViewer) -> int:
    return _usage(database, owner).counted


def _audit(db: TestDatabase) -> list[tuple[Any, ...]]:
    return app_sql(
        db,
        "SELECT action, actor_member_id, target_type, target_id, detail FROM audit_event"
        " WHERE action NOT IN ('share_upload_paper') ORDER BY created_at, id",
    )


def _snapshot(db: TestDatabase) -> tuple[list[tuple[Any, ...]], ...]:
    """確認取代會改到的每一張表（拒絕、當掉之後要和之前一模一樣）。"""
    return (
        app_sql(db, "SELECT * FROM upload_item ORDER BY id"),
        app_sql(db, "SELECT * FROM pdf_file ORDER BY id"),
        app_sql(db, "SELECT * FROM library_item ORDER BY id"),
        app_sql(db, "SELECT * FROM deleted_record ORDER BY id"),
        app_sql(db, "SELECT action, target_id FROM audit_event ORDER BY id"),
    )


def _opens(db: TestDatabase, store: FakeObjectStore, owner: MemberViewer, item: uuid.UUID) -> bool:
    """這一份「開得到」：有還沒刪的 `pdf_file` 指著它，物件也還在。"""
    live = app_sql(
        db,
        "SELECT count(*) FROM pdf_file WHERE object_id = %s AND deleted_at IS NULL",
        item,
    )
    return live == [(1,)] and stored_key(owner, item) in store.objects


def _old_and_new(
    database: Database,
    store: FakeObjectStore,
    owner: MemberViewer,
    *,
    old_size: int = 1000,
    new_size: int = 2000,
    sha: str = "b" * 64,
    doi: str = DOI,
) -> tuple[uuid.UUID, uuid.UUID, uuid.UUID]:
    """（論文, 舊的, 新的）：舊的那一份已經是這一篇的 PDF，新的內容不同、停在 `replace_confirm`。"""
    paper = _tracked(database, doi)
    setup = _setup(store, FakeLookup())
    old = _item(database, store, owner, declared=True, doi=doi, size=old_size)
    assert _match(database, setup, old) is MatchOutcome.MATCHED
    new = _another(database, store, owner, size=new_size, sha=sha, doi=doi)
    return paper, old, new


def _another(
    database: Database,
    store: FakeObjectStore,
    owner: MemberViewer,
    *,
    size: int = 2000,
    sha: str,
    doi: str = DOI,
) -> uuid.UUID:
    """同一篇再一份（內容 `sha`），對論文之後停在 `replace_confirm`。"""
    item = _item(
        database, store, owner, declared=True, doi=doi, size=size, sha=sha, content=sha.encode()
    )
    assert _match(database, _setup(store, FakeLookup()), item) is MatchOutcome.REPLACE_CONFIRM
    return item


def _replace(
    owner: MemberViewer, database: Database, store: FakeObjectStore, item: uuid.UUID
) -> UploadDecision:
    return confirm_upload_replace(owner, database, _decide(store), item)


# --- 換掉 ---------------------------------------------------------------------------------------


def test_confirming_replaces_the_old_pdf_with_the_new_one(
    db: TestDatabase, database: Database, alice: MemberViewer
) -> None:
    store = FakeObjectStore()
    paper, old, new = _old_and_new(database, store, alice)
    ((old_pdf,),) = app_sql(db, "SELECT id FROM pdf_file WHERE object_id = %s", old)
    library = _library(db, alice)
    deletes_before = list(store.deletes)

    decision = _replace(alice, database, store, new)

    assert decision == UploadDecision(new, UploadStatus.MATCHED, UploadStatus.REPLACE_CONFIRM)
    # 舊的開不到、儲存空間裡找不到；新的開得到（物件沒有搬，鍵就是這個項目的）。
    assert not _opens(db, store, alice, old)
    assert stored_key(alice, old) not in store.objects
    assert store.deletes == [*deletes_before, stored_key(alice, old)]
    assert _opens(db, store, alice, new)
    assert _pdf_files(db, alice) == [(paper, new)]
    row = _row(db, new)
    assert (row["status"], row["paper"]) == ("matched", paper)
    assert row["released"] is not None
    # 舊的那一列留著、標成已刪除；整列複製到 `deleted_record`（AD-26，副本是紀錄、不是 PDF）。
    ((deleted_at,),) = app_sql(db, "SELECT deleted_at FROM pdf_file WHERE id = %s", old_pdf)
    assert deleted_at is not None
    ((source, source_id, owner_id, by, content),) = app_sql(
        db,
        "SELECT source_table, source_id, owner_id, deleted_by_member_id, content"
        " FROM deleted_record",
    )
    assert (source, source_id, owner_id, by) == (
        "pdf_file",
        old_pdf,
        alice.member_id,
        alice.member_id,
    )
    assert content["object_id"] == str(old)
    # 副本是標成已刪除之前的整列（`to_jsonb`），除了 `deleted_at` 之外和現在那一列一模一樣。
    ((now,),) = app_sql(db, "SELECT to_jsonb(pdf_file) FROM pdf_file WHERE id = %s", old_pdf)
    assert content["deleted_at"] is None
    assert {k: v for k, v in content.items() if k != "deleted_at"} == {
        k: v for k, v in now.items() if k != "deleted_at"
    }
    # 文獻庫本來就有這一篇：不多一筆、不改。
    assert _library(db, alice) == library
    assert _audit(db) == [
        ("replace_pdf_file", alice.member_id, "pdf_file", old_pdf, {"upload_item_id": str(new)}),
        (
            "confirm_upload_replace",
            alice.member_id,
            "upload_item",
            new,
            {"prior_status": "replace_confirm", "status": "matched"},
        ),
    ]


def test_the_waiting_pdf_counts_only_after_confirming(
    db: TestDatabase, database: Database, alice: MemberViewer
) -> None:
    store = FakeObjectStore()
    _paper, _old, new = _old_and_new(database, store, alice, old_size=1000, new_size=3000)
    waiting = _usage(database, alice)
    # 等確認取代的那一份不算在已用的空間裡（在「收進來還沒算的」）。
    assert (waiting.counted, waiting.pending) == (1000, 3000)

    _replace(alice, database, store, new)

    after = _usage(database, alice)
    assert (after.counted, after.pending) == (3000, 0)


def test_a_paper_not_in_the_library_any_more_is_added_back(
    db: TestDatabase, database: Database, alice: MemberViewer
) -> None:
    # 等確認的期間成員把這一篇移出文獻庫：確認取代照 `matched` 一樣把它加回來（來源是這一份）。
    store = FakeObjectStore()
    paper, _old, new = _old_and_new(database, store, alice)
    app_sql(db, "DELETE FROM library_item WHERE owner_id = %s", alice.member_id)

    assert _replace(alice, database, store, new).status is UploadStatus.MATCHED

    assert _library(db, alice) == [(paper, "upload", new)]


def test_a_private_paper_moved_out_of_the_library_is_still_replaced_and_added_back(
    db: TestDatabase, database: Database, alice: MemberViewer
) -> None:
    # 審查 Q2 查過不改的理由：甲私下匯入的那一篇（外部查到、不在追蹤範圍、全實驗室看不到）已經有
    # 甲的 PDF，第二份等確認取代的期間甲把它移出文獻庫——甲現在看不到它。這是正常的情況（TASK PR 4
    # 第 1 點：確認時論文不在文獻庫的照 `matched` 一樣加入），確認取代照樣換掉、加回來。確認取代要是
    # 加上「用上傳者身分再看一次」，這一條就會被擋成 `upload_paper_unavailable`。
    store = FakeObjectStore()
    lookup = FakeLookup({PRIVATE_DOI: _found(_parsed(PRIVATE_DOI))})
    old = _item(database, store, alice, declared=True, doi=PRIVATE_DOI)
    assert _match(database, _setup(store, lookup), old) is MatchOutcome.MATCHED
    new = _item(database, store, alice, declared=True, doi=PRIVATE_DOI, sha="b" * 64, content=b"b")
    assert _match(database, _setup(store, lookup), new) is MatchOutcome.REPLACE_CONFIRM
    paper = _row(db, new)["paper"]
    assert app_sql(db, "SELECT origin, lab_visible FROM paper WHERE id = %s", paper) == [
        ("import", False)
    ]
    removed = app_sql(
        db,
        "DELETE FROM library_item WHERE owner_id = %s AND paper_id = %s RETURNING id",
        alice.member_id,
        paper,
    )
    assert len(removed) == 1
    with database.transaction() as connection:
        assert find_upload_target(alice, connection, paper) is None

    assert _replace(alice, database, store, new).status is UploadStatus.MATCHED

    assert _pdf_files(db, alice) == [(paper, new)]
    assert _library(db, alice) == [(paper, "upload", new)]
    assert stored_key(alice, old) not in store.objects


def test_a_new_pdf_that_fails_or_is_another_paper_leaves_the_old_one(
    db: TestDatabase, database: Database, alice: MemberViewer
) -> None:
    # ADR-0013 第 8 點的前兩個情境：新的讀檔失敗 → 舊的還開得到；新的認出是別篇 → 舊的還在。取代只
    # 發生在確認取代那一個交易裡。
    paper = _tracked(database, DOI)
    other = _tracked(database, "10.1/another", title="Another Paper About Something Else Entirely")
    store = FakeObjectStore()
    old = _item(database, store, alice, declared=True, doi=DOI)
    assert _match(database, _setup(store, FakeLookup()), old) is MatchOutcome.MATCHED
    failed = _item(database, store, alice, declared=True, doi=None, sha="b" * 64, read=False)
    assert change_upload_item_status(SystemViewer(), database, failed, UploadStatus.FAILED)
    elsewhere = _item(database, store, alice, declared=True, doi="10.1/another", sha="c" * 64)

    assert _match(database, _setup(store, FakeLookup()), elsewhere) is MatchOutcome.MATCHED

    assert _opens(db, store, alice, old)
    assert sorted(_pdf_files(db, alice)) == sorted([(paper, old), (other, elsewhere)])
    with pytest.raises(UploadItemStatusChangedError):
        _replace(alice, database, store, failed)
    assert _opens(db, store, alice, old)


# --- 先算配額 -----------------------------------------------------------------------------------


def test_over_the_quota_is_refused_and_the_old_pdf_still_opens(
    db: TestDatabase, database: Database, alice: MemberViewer
) -> None:
    # ADR-0013 第 8 點：已用 1,516（含舊的 25）、新的 50 → 1,516 − 25 ＋ 50 ＝ 1,541 ＞ 1,536，
    # 拒絕。
    # 先標刪再算的寫法會算成 1,491 − 25 ＋ 50 ＝ 1,516 而放行：這一條就是擋它。
    store = FakeObjectStore()
    _paper, old, new = _old_and_new(database, store, alice, old_size=25 * MIB, new_size=50 * MIB)
    counted_item(database, alice, mib=1491)
    assert _counted(database, alice) == 1516 * MIB
    before = _snapshot(db)

    with pytest.raises(UploadQuotaExceededError):
        _replace(alice, database, store, new)

    assert _snapshot(db) == before
    assert _row(db, new)["status"] == "replace_confirm"
    assert _opens(db, store, alice, old)
    assert stored_key(alice, new) in store.objects
    assert store.deletes == []
    assert _counted(database, alice) == 1516 * MIB


def test_exactly_at_the_quota_is_accepted(
    db: TestDatabase, database: Database, alice: MemberViewer
) -> None:
    # 邊界：1,511 − 25 ＋ 50 ＝ 1,536，不超過 → 換掉。
    store = FakeObjectStore()
    _paper, old, new = _old_and_new(database, store, alice, old_size=25 * MIB, new_size=50 * MIB)
    counted_item(database, alice, mib=1486)

    assert _replace(alice, database, store, new).status is UploadStatus.MATCHED

    assert _counted(database, alice) == 1536 * MIB
    assert not _opens(db, store, alice, old)


def test_the_three_uploads_table_from_confirming_on(
    db: TestDatabase, database: Database, alice: MemberViewer
) -> None:
    # 「一次傳多份」的最後兩列：第 1 份（30）按確認取代舊的（25）→ 1,516 − 25 ＋ 30 ＝ 1,521，換掉；
    # 之後再傳第 3 份：收檔 1,521 ＋ 0 ＋ 30 ＝ 1,551 ≤ 1,586 收下；認出是新的一篇時 1,551 ＞ 1,536
    # → `over_quota`、它的物件刪掉、已用還是 1,521。
    store = FakeObjectStore()
    _paper, old, first = _old_and_new(
        database, store, alice, old_size=25 * MIB, new_size=30 * MIB, sha="1" * 64
    )
    counted_item(database, alice, mib=1491)
    assert _counted(database, alice) == 1516 * MIB

    assert _replace(alice, database, store, first).status is UploadStatus.MATCHED
    assert _counted(database, alice) == 1521 * MIB
    assert stored_key(alice, old) not in store.objects
    assert stored_key(alice, first) in store.objects

    _tracked(database, "10.1/third", title="Third Paper About Something Else Entirely")
    made = start_upload_batch(
        alice, database, CONFIG, declared=True, share_out_of_scope=False, file_count=1
    )
    enqueue = Enqueued()
    setup = _decide(store, enqueue)
    third = receive(database, setup, alice, made.id, Chunks(pdf_bytes(30 * MIB))).id
    assert stored_key(alice, third) in store.objects
    assert change_upload_item_status(SystemViewer(), database, third, UploadStatus.IDENTIFYING)
    with database.transaction() as connection:
        assert update_upload_item_reading(
            connection, third, doi="10.1/third", title=None, page_count=2
        )

    assert _match(database, _setup(store, FakeLookup()), third) is MatchOutcome.OVER_QUOTA
    assert stored_key(alice, third) not in store.objects
    assert _counted(database, alice) == 1521 * MIB


# --- 重新判斷 -----------------------------------------------------------------------------------


def test_an_old_pdf_already_gone_is_just_matched(
    db: TestDatabase, database: Database, alice: MemberViewer
) -> None:
    # 等確認的期間舊的那一份已經被刪掉（直接改資料；刪 PDF 的端點在之後的 Story）：照 `matched`，
    # 不留副本、不寫取代的稽核事件；`prior_status` 照樣是 `replace_confirm`（ADR「畫面」第 5 點）。
    store = FakeObjectStore()
    paper, old, new = _old_and_new(database, store, alice)
    app_sql(db, "UPDATE pdf_file SET deleted_at = now() WHERE object_id = %s", old)

    decision = _replace(alice, database, store, new)

    assert decision == UploadDecision(new, UploadStatus.MATCHED, UploadStatus.REPLACE_CONFIRM)
    assert _pdf_files(db, alice) == [(paper, new)]
    assert app_sql(db, "SELECT count(*) FROM deleted_record") == [(0,)]
    assert [row[0] for row in _audit(db)] == ["confirm_upload_replace"]


@pytest.mark.parametrize("same_as_second", [False, True], ids=["different", "same"])
def test_two_waiting_for_the_same_paper_compare_with_the_one_just_put_in(
    db: TestDatabase, database: Database, alice: MemberViewer, same_as_second: bool
) -> None:
    # 同一篇同時有兩個在等確認：確認其中一個之後，另一個確認時比的是剛換上去的那一份。內容不同 →
    # 再換一次（換掉剛換上去的那一份）；內容相同 → `duplicate`、放掉這一份，剛換上去的照留。
    store = FakeObjectStore()
    paper, old, second = _old_and_new(database, store, alice, sha="b" * 64)
    third = _another(database, store, alice, sha="b" * 64 if same_as_second else "c" * 64)

    assert _replace(alice, database, store, second).status is UploadStatus.MATCHED
    decision = _replace(alice, database, store, third)

    assert stored_key(alice, old) not in store.objects
    if same_as_second:
        assert decision.status is UploadStatus.DUPLICATE
        assert _pdf_files(db, alice) == [(paper, second)]
        assert _opens(db, store, alice, second)
        assert stored_key(alice, third) not in store.objects
        assert app_sql(db, "SELECT count(*) FROM deleted_record") == [(1,)]
    else:
        assert decision.status is UploadStatus.MATCHED
        assert _pdf_files(db, alice) == [(paper, third)]
        assert stored_key(alice, second) not in store.objects
        assert _opens(db, store, alice, third)
        ((objects,),) = app_sql(
            db, "SELECT array_agg(content->>'object_id' ORDER BY deleted_at) FROM deleted_record"
        )
        assert objects == [str(old), str(second)]
    assert _row(db, third)["released"] is not None


# --- 不換 ---------------------------------------------------------------------------------------


def test_declining_keeps_the_old_pdf_and_returns_the_space(
    db: TestDatabase, database: Database, alice: MemberViewer
) -> None:
    # 「不換」走「不加入」同一個端點：`declined`／`replace_confirm`，新的放掉，舊的還開得到，
    # 已用回到原本的數字（等著的那一份不見了）。
    store = FakeObjectStore()
    _paper, old, new = _old_and_new(database, store, alice)
    before = _usage(database, alice)

    (decision,) = decline_upload_items(alice, database, _decide(store), [new])

    assert decision == UploadDecision(new, UploadStatus.DECLINED, UploadStatus.REPLACE_CONFIRM)
    assert stored_key(alice, new) not in store.objects
    assert _opens(db, store, alice, old)
    after = _usage(database, alice)
    assert (after.counted, after.pending) == (before.counted, 0)
    # 不換之後再按確認取代：狀態不對，舊的不動。
    with pytest.raises(UploadItemStatusChangedError):
        _replace(alice, database, store, new)
    assert _opens(db, store, alice, old)


# --- 拒絕 ---------------------------------------------------------------------------------------


def test_another_status_or_an_undeclared_item_is_refused_and_changes_nothing(
    db: TestDatabase, database: Database, alice: MemberViewer
) -> None:
    # 對不是 `replace_confirm`（等確認候選、要手動處理、已經對到的舊的那一份）、沒勾聲明的項目呼叫
    # 確認取代：拒絕，舊的不動。
    store = FakeObjectStore()
    _paper, old, _new = _old_and_new(database, store, alice)
    confirming = _to_confirm(database, store, alice, declared=True, title=f"{TITLE} Revisited")
    manual = _to_manual(database, store, alice, declared=True)
    undeclared = _item(database, store, alice, declared=False, doi=DOI)
    assert _match(database, _setup(store, FakeLookup()), undeclared) is MatchOutcome.MATCHED
    before = _snapshot(db)

    for item in (confirming, manual, old, undeclared):
        with pytest.raises(UploadItemStatusChangedError):
            _replace(alice, database, store, item)

    assert _snapshot(db) == before
    assert _opens(db, store, alice, old)
    assert store.deletes == []


def test_a_waiting_item_whose_pdf_was_released_is_refused(
    db: TestDatabase, database: Database, alice: MemberViewer
) -> None:
    # 新的那一份已經放掉（到期被清了：`expired`，舊的照留）：確認取代拒絕、舊的不動。
    store = FakeObjectStore()
    _paper, old, new = _old_and_new(database, store, alice)
    assert change_upload_item_status(SystemViewer(), database, new, UploadStatus.EXPIRED)
    before = _snapshot(db)

    with pytest.raises(UploadItemStatusChangedError):
        _replace(alice, database, store, new)

    assert _snapshot(db) == before
    assert _opens(db, store, alice, old)


def test_an_excluded_paper_is_refused_and_changes_nothing(
    db: TestDatabase, database: Database, alice: MemberViewer
) -> None:
    # 等確認的期間每週更新把那一篇排除（非研究文章）：不放上去，回固定代碼、什麼都不改，項目留著
    # （成員可以按「不換」；轉換表沒有往手動處理的邊）。
    store = FakeObjectStore()
    paper, old, new = _old_and_new(database, store, alice)
    app_sql(db, "UPDATE paper SET excluded_reason = 'editorial' WHERE id = %s", paper)
    before = _snapshot(db)

    with pytest.raises(UploadPaperUnavailableError):
        _replace(alice, database, store, new)

    assert _snapshot(db) == before
    assert _row(db, new)["status"] == "replace_confirm"
    assert _opens(db, store, alice, old)
    assert store.deletes == []


def test_another_members_item_is_not_found_like_a_missing_one(
    db: TestDatabase, database: Database, alice: MemberViewer, bob: MemberViewer
) -> None:
    store = FakeObjectStore()
    _paper, _old, new = _old_and_new(database, store, alice)
    before = _snapshot(db)

    for target in (new, uuid.uuid7()):
        with pytest.raises(UploadItemNotFoundError):
            _replace(bob, database, store, target)
        with pytest.raises(UploadItemNotFoundError):
            place_upload_on_paper(bob, database, _decide(store), target)

    assert _snapshot(db) == before


def test_through_the_api_a_bad_missing_or_others_item_is_the_same_404(
    db: TestDatabase, database: Database, bob: MemberViewer
) -> None:
    # 走真的端點：兩個新的決定各送壞 UUID、不存在的項目、乙的項目（停在那個決定收的狀態）：狀態碼、
    # 本文、標頭（除了請求 ID）完全一樣，什麼都沒寫。
    _api_member(db)
    store = FakeObjectStore()
    _paper, _old, bobs_waiting = _old_and_new(database, store, bob)
    target = _tracked(database, "10.1/target", title="Some Target Paper About Something Else")
    bobs_mismatch = mismatched(database, store, bob, target, sha="e" * 64)
    bobs = {"confirm-replace": bobs_waiting, "place-on-paper": bobs_mismatch}
    client = _api(database, store)
    before = _snapshot(db)

    for action, item in bobs.items():
        answers = [
            _api_post(client, f"/api/v1/upload-items/{target_id}/{action}", None)
            for target_id in ("not-a-uuid", uuid.uuid7(), item)
        ]
        assert answers[0] == answers[1] == answers[2], action
        assert answers[0][0] == 404
        assert json.loads(answers[0][1])["code"] == "not_found"
        assert answers[0][2]["cache-control"] == "no-store"

    assert _snapshot(db) == before


def test_through_the_api_the_answers_carry_only_fixed_codes(
    db: TestDatabase, database: Database
) -> None:
    # 走真的端點：成功回 `{id, status, prior_status}`；超過配額、那一篇被排除、狀態不對都是固定
    # 代碼，本文不帶標題、DOI、檔名、論文 ID。
    alice = _api_member(db)
    store = FakeObjectStore()
    paper, _old, new = _old_and_new(database, store, alice, old_size=25 * MIB, new_size=50 * MIB)
    filler = counted_item(database, alice, mib=1491)
    client = _api(database, store)
    path = f"/api/v1/upload-items/{new}/confirm-replace"

    over = _api_post(client, path, None)
    app_sql(db, "UPDATE paper SET excluded_reason = 'editorial' WHERE id = %s", paper)
    unavailable = _api_post(client, path, None)
    app_sql(db, "UPDATE paper SET excluded_reason = NULL WHERE id = %s", paper)
    decline_upload_items(alice, database, _decide(store), [filler])
    done = _api_post(client, path, None)
    again = _api_post(client, path, None)

    assert (over[0], json.loads(over[1])["code"]) == (409, "upload_quota_exceeded")
    assert (unavailable[0], json.loads(unavailable[1])["code"]) == (409, "upload_paper_unavailable")
    assert (done[0], json.loads(done[1])) == (
        200,
        {"id": str(new), "status": "matched", "prior_status": "replace_confirm"},
    )
    assert (again[0], json.loads(again[1])["code"]) == (409, "upload_item_status_changed")
    for answer in (over, unavailable, done, again):
        assert answer[2]["cache-control"] == "no-store"
        for secret in (TITLE, DOI, FILENAME_CANARY, str(paper)):
            assert secret not in answer[1]


# --- 當掉、交易之後 -----------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("step", "on_call"),
    [
        ("create_deleted_record_copy", 1),
        ("update_pdf_file_deleted", 1),
        ("create_audit_event", 1),
        ("create_pdf_file", 1),
        ("update_upload_item_outcome", 1),
        ("update_upload_item_status", 1),
        ("create_audit_event", 2),
    ],
)
def test_a_crash_after_any_replace_write_rolls_back_and_a_rerun_replaces_once(
    db: TestDatabase,
    database: Database,
    alice: MemberViewer,
    monkeypatch: pytest.MonkeyPatch,
    step: str,
    on_call: int,
) -> None:
    store = FakeObjectStore()
    paper, old, new = _old_and_new(database, store, alice)
    before = _snapshot(db)
    with monkeypatch.context() as patched:
        _crash_after(patched, step, on_call=on_call)
        with pytest.raises(RuntimeError, match="當掉"):
            _replace(alice, database, store, new)
    assert _snapshot(db) == before
    assert _opens(db, store, alice, old)

    assert _replace(alice, database, store, new).status is UploadStatus.MATCHED

    assert _pdf_files(db, alice) == [(paper, new)]
    assert app_sql(db, "SELECT count(*) FROM deleted_record") == [(1,)]
    assert [row[0] for row in _audit(db)] == ["replace_pdf_file", "confirm_upload_replace"]
    assert stored_key(alice, old) not in store.objects


def test_a_crash_after_adding_the_paper_back_rolls_back_and_a_rerun_adds_it_once(
    db: TestDatabase, database: Database, alice: MemberViewer, monkeypatch: pytest.MonkeyPatch
) -> None:
    # 審查 Q11：論文已經不在文獻庫、確認取代要把它加回來的那一步寫完就當掉：整個交易退回（舊的照樣
    # 開得到、文獻庫還是沒有這一篇），重做只換一次、只加一筆。
    store = FakeObjectStore()
    paper, old, new = _old_and_new(database, store, alice)
    removed = app_sql(
        db,
        "DELETE FROM library_item WHERE owner_id = %s AND paper_id = %s RETURNING id",
        alice.member_id,
        paper,
    )
    assert len(removed) == 1
    before = _snapshot(db)
    with monkeypatch.context() as patched:
        _crash_after(patched, "create_upload_library_item")
        with pytest.raises(RuntimeError, match="當掉"):
            _replace(alice, database, store, new)
    assert _snapshot(db) == before
    assert _library(db, alice) == []
    assert _opens(db, store, alice, old)
    assert store.deletes == []
    events = [row[0] for row in _audit(db)]

    assert _replace(alice, database, store, new).status is UploadStatus.MATCHED

    assert _library(db, alice) == [(paper, "upload", new)]
    assert _pdf_files(db, alice) == [(paper, new)]
    assert [row[0] for row in _audit(db)] == [
        *events,
        "replace_pdf_file",
        "confirm_upload_replace",
    ]


def test_a_release_that_failed_after_replacing_is_redone_by_the_next_click(
    db: TestDatabase, database: Database, alice: MemberViewer, monkeypatch: pytest.MonkeyPatch
) -> None:
    # 交易完成、放掉舊的那一份時物件儲存出錯（或行程在這裡不在了）：這一次照樣回 `matched`（只記
    # 錯誤類別）；下一次點（另一個分頁）回「狀態變了」，同時把舊的那一份補放掉，新的照留。
    store = FakeObjectStore()
    _paper, old, new = _old_and_new(database, store, alice)
    real = vars(upload_service)["release_stored_pdf"]
    failures = [RuntimeError(f"物件儲存暫時出錯 {FILENAME_CANARY}")]

    def flaky(*args: Any, **kwargs: Any) -> Any:
        if failures:
            raise failures.pop()
        return real(*args, **kwargs)

    monkeypatch.setattr(upload_service, "release_stored_pdf", flaky)

    with capture_logs() as logs:
        decision = _replace(alice, database, store, new)
    assert decision.status is UploadStatus.MATCHED
    assert stored_key(alice, old) in store.objects
    warnings = [log for log in logs if log["log_level"] == "warning"]
    assert [log["error_type"] for log in warnings] == ["RuntimeError"]
    assert FILENAME_CANARY not in str(logs)

    with pytest.raises(UploadItemStatusChangedError):
        _replace(alice, database, store, new)
    assert stored_key(alice, old) not in store.objects
    assert _opens(db, store, alice, new)


def test_an_object_store_that_cannot_be_opened_after_replacing_still_answers(
    db: TestDatabase, database: Database, alice: MemberViewer
) -> None:
    # 取得物件儲存這一步也包著（PR 3 的教訓）：出錯只記錯誤類別，回應照常；下一次點補放。
    store = FakeObjectStore()
    _paper, old, new = _old_and_new(database, store, alice)
    broken = _decide(store)
    opened: list[None] = []

    def object_store() -> FakeObjectStore:
        if not opened:
            opened.append(None)
            raise ConnectionError("連不上")
        return store

    with capture_logs() as logs:
        decision = confirm_upload_replace(
            alice, database, replace(broken, object_store=object_store), new
        )
    assert decision.status is UploadStatus.MATCHED
    assert [log["error_type"] for log in logs if log["log_level"] == "warning"] == [
        "ConnectionError"
    ]
    assert stored_key(alice, old) in store.objects

    with pytest.raises(UploadItemStatusChangedError):
        _replace(alice, database, store, new)
    assert stored_key(alice, old) not in store.objects


def test_clicking_again_never_deletes_the_pdf_that_is_open_now(
    db: TestDatabase, database: Database, alice: MemberViewer
) -> None:
    # 換過兩次之後再點第一次換上去的那一項：補放的是標成已刪除的那幾份（已經不在不算錯），現在開得到
    # 的那一份（還有 `pdf_file` 指著）不刪。
    store = FakeObjectStore()
    _paper, old, second = _old_and_new(database, store, alice)
    third = _another(database, store, alice, sha="c" * 64)
    _replace(alice, database, store, second)
    _replace(alice, database, store, third)

    for item in (second, third):
        with pytest.raises(UploadItemStatusChangedError):
            _replace(alice, database, store, item)

    assert _opens(db, store, alice, third)
    assert stored_key(alice, old) not in store.objects
    assert stored_key(alice, second) not in store.objects
    assert stored_key(alice, third) not in store.deletes


# --- 同時 ---------------------------------------------------------------------------------------


def test_two_tabs_confirming_at_once_replace_once(
    db: TestDatabase, database: Database, alice: MemberViewer, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = FakeObjectStore()
    paper, old, new = _old_and_new(database, store, alice)
    setup = _decide(store)
    results, errors, worker = _while_holding_the_quota_lock(
        monkeypatch,
        db,
        alice,
        "find_live_pdf_file",
        lambda: confirm_upload_replace(alice, database, setup, new),
    )

    first = confirm_upload_replace(alice, database, setup, new)
    worker.join(timeout=60)

    assert not worker.is_alive()
    assert first.status is UploadStatus.MATCHED
    assert results == []
    assert [type(error) for error in errors] == [UploadItemStatusChangedError]
    assert _pdf_files(db, alice) == [(paper, new)]
    assert app_sql(db, "SELECT count(*) FROM deleted_record") == [(1,)]
    assert [row[0] for row in _audit(db)] == ["replace_pdf_file", "confirm_upload_replace"]
    assert stored_key(alice, old) not in store.objects
    assert _opens(db, store, alice, new)


def test_confirming_while_the_other_waiting_one_is_confirmed_replaces_in_turn(
    db: TestDatabase, database: Database, alice: MemberViewer, monkeypatch: pytest.MonkeyPatch
) -> None:
    # 同一篇兩個在等、兩個分頁各按一個：第二個等第一個做完（同一把配額鎖），比的是剛換上去的那一份，
    # 最後只剩一份還沒刪的 `pdf_file`（部分唯一索引也守著）。
    store = FakeObjectStore()
    paper, old, second = _old_and_new(database, store, alice)
    third = _another(database, store, alice, sha="c" * 64)
    setup = _decide(store)
    results, errors, worker = _while_holding_the_quota_lock(
        monkeypatch,
        db,
        alice,
        "find_live_pdf_file",
        lambda: confirm_upload_replace(alice, database, setup, third),
    )

    first = confirm_upload_replace(alice, database, setup, second)
    worker.join(timeout=60)

    assert not worker.is_alive()
    assert errors == []
    assert first.status is UploadStatus.MATCHED
    assert [getattr(decision, "status", None) for decision in results] == [UploadStatus.MATCHED]
    assert _pdf_files(db, alice) == [(paper, third)]
    assert {stored_key(alice, old), stored_key(alice, second)}.isdisjoint(store.objects)


# --- 日誌與稽核 ---------------------------------------------------------------------------------


def test_replacing_logs_and_audits_nothing_identifying(
    db: TestDatabase, database: Database, alice: MemberViewer
) -> None:
    store = FakeObjectStore()
    paper, old, new = _old_and_new(database, store, alice, old_size=25 * MIB, new_size=50 * MIB)
    filler = counted_item(database, alice, mib=1491)
    names = app_sql(db, "SELECT original_filename FROM upload_item WHERE id IN (%s, %s)", old, new)
    assert len(names) == 2
    assert all(FILENAME_CANARY in name for (name,) in names)
    # 標題與 DOI 也真的在資料裡（審查 Q6：先證明金絲雀在，下面的「不在」才有意義）。
    assert app_sql(db, "SELECT title FROM paper WHERE id = %s", paper) == [(TITLE,)]
    assert app_sql(
        db, "SELECT value_norm FROM external_id WHERE paper_id = %s AND scheme = 'doi'", paper
    ) == [(DOI,)]
    assert app_sql(db, "SELECT DISTINCT doi FROM upload_item WHERE id IN (%s, %s)", old, new) == [
        (DOI,)
    ]

    with capture_logs() as logs:
        with pytest.raises(UploadQuotaExceededError):
            _replace(alice, database, store, new)
        app_sql(db, "UPDATE paper SET excluded_reason = 'editorial' WHERE id = %s", paper)
        with pytest.raises(UploadPaperUnavailableError):
            _replace(alice, database, store, new)
        app_sql(db, "UPDATE paper SET excluded_reason = NULL WHERE id = %s", paper)
        decline_upload_items(alice, database, _decide(store), [filler])
        _replace(alice, database, store, new)
        with pytest.raises(UploadItemStatusChangedError):
            _replace(alice, database, store, new)

    events = [log["event"] for log in logs]
    assert "確認取代" in events
    assert events.count("確認取代：不換") == 2
    # 稽核事件整列（含 `target_id`、`detail`）都看：論文 ID 也不在（審查 Q6）。
    audit = str(app_sql(db, "SELECT * FROM audit_event"))
    assert "replace_pdf_file" in audit
    for secret in (TITLE, DOI, FILENAME_CANARY, str(paper)):
        assert secret not in str(logs), secret
        assert secret not in audit, secret


# --- 配額的通用檢查（加上這一輪的決定）--------------------------------------------------------


def test_quota_invariant_holds_through_replace_place_and_manual_decisions(
    db: TestDatabase, database: Database, alice: MemberViewer
) -> None:
    """配額的通用檢查（ADR-0013「配額的另外幾個測試情境」第一列）再跑一次，這次一路做這兩輪的決定：
    確認取代（含超過配額被拒）、放在這一篇（交接）、是這一篇、不是、存手填書目。背景一直用
    `count_upload_quota` 取樣兩個不等式（算進的 ≤ 配額；算進的＋等著的 ≤ 配額＋寬限），每一步之後
    再比對「算進的」是不是預期的數字。原本的那一條（`test_upload_receive.py`）不動。"""
    quota, grace = CONFIG.quota_bytes, CONFIG.grace_bytes
    store = FakeObjectStore()
    samples: list[QuotaUsage] = []
    stop = threading.Event()
    sampler_errors: list[BaseException] = []
    progressed = threading.Condition()

    def sample() -> None:
        try:
            while not stop.is_set():
                usage = _usage(database, alice)
                with progressed:
                    samples.append(usage)
                    progressed.notify_all()
        except BaseException as exc:
            sampler_errors.append(exc)

    def sampled_again() -> None:
        # 審查 Q21：每一步做完之後，背景至少又取樣一次才往下（等計數變大、有上限，不猜時間），
        # 所以每一步留下的狀態都被取樣到，取樣真的和這一串操作交錯。
        with progressed:
            seen = len(samples)
            assert progressed.wait_for(lambda: len(samples) > seen or bool(sampler_errors), 30)
        assert sampler_errors == []

    _paper, _old, new = _old_and_new(database, store, alice, old_size=25 * MIB, new_size=50 * MIB)
    filler = counted_item(database, alice, mib=1476)
    candidate = _tracked(database, "10.1/candidate", title=f"{TITLE} Revisited Again")
    confirming = _to_confirm(
        database, store, alice, declared=True, size=5 * MIB, title=f"{TITLE} Revisited Again"
    )
    rejecting = _to_confirm(
        database, store, alice, declared=True, size=6 * MIB, title=f"{TITLE} Revisited Again"
    )
    manual = _to_manual(database, store, alice, declared=True, size=7 * MIB)
    target = _tracked(database, "10.1/target", title="Some Target Paper About Something Else")
    placing = mismatched(database, store, alice, target, size=8 * MIB, sha="f" * 64)
    setup = _decide(store)
    # 1,476 ＋ 25（舊的）＋ 7（手動）＋ 8（內容不符，算進）＝ 1,516；等著的：新的 50、兩個候選 11。
    expected = (1476 + 25 + 7 + 8) * MIB
    worker = threading.Thread(target=sample)
    worker.start()
    try:
        assert _counted(database, alice) == expected
        sampled_again()
        # 確認取代：1,516 − 25 ＋ 50 ＝ 1,541 ＞ 1,536 → 拒絕、不變。
        with pytest.raises(UploadQuotaExceededError):
            confirm_upload_replace(alice, database, setup, new)
        assert _counted(database, alice) == expected
        sampled_again()
        # 放在這一篇：交接，不加。
        placed = place_upload_on_paper(alice, database, setup, placing)
        assert placed.status is UploadStatus.MATCHED
        assert _counted(database, alice) == expected
        sampled_again()
        # 存手填書目：交接，不加。
        save_upload_manual_entry(alice, database, setup, manual, MANUAL)
        assert _counted(database, alice) == expected
        sampled_again()
        # 是這一篇：1,516 ＋ 5 ＝ 1,521，放得下 → 加 5。
        confirmed = confirm_upload_candidate(alice, database, setup, confirming, paper_id=candidate)
        assert confirmed.status is UploadStatus.MATCHED
        expected += 5 * MIB
        assert _counted(database, alice) == expected
        sampled_again()
        # 不是：1,521 ＋ 6 ＝ 1,527，放得下 → 手動處理、加 6。
        rejected = reject_upload_candidate(alice, database, setup, rejecting)
        assert rejected.status is UploadStatus.NEEDS_MANUAL
        expected += 6 * MIB
        assert _counted(database, alice) == expected
        sampled_again()
        # 不加入手動處理的那一份（還回 6）：1,521 − 25 ＋ 50 ＝ 1,546 還是超過 → 拒絕、不變。
        decline_upload_items(alice, database, setup, [rejecting])
        expected -= 6 * MIB
        assert _counted(database, alice) == expected
        sampled_again()
        with pytest.raises(UploadQuotaExceededError):
            confirm_upload_replace(alice, database, setup, new)
        assert _counted(database, alice) == expected
        sampled_again()
        # 還回 1,476 之後 45 − 25 ＋ 50 ＝ 70：換掉，已用＝原本 − 舊的 ＋ 新的。
        decline_upload_items(alice, database, setup, [filler])
        expected -= 1476 * MIB
        replaced = confirm_upload_replace(alice, database, setup, new)
        assert replaced.status is UploadStatus.MATCHED
        expected += (50 - 25) * MIB
        assert _counted(database, alice) == expected
        sampled_again()
    finally:
        stop.set()
        worker.join(timeout=60)

    assert not worker.is_alive()
    assert sampler_errors == []
    assert len(samples) > 9
    for usage in samples:
        assert usage.counted <= quota
        assert usage.counted + usage.pending <= quota + grace


# --- 審查後補的（PR 4 審查 Q3、Q5、Q10、Q13、Q17～Q19、Q22）--------------------------------------


def test_an_undeclared_item_waiting_to_replace_is_refused_and_changes_nothing(
    db: TestDatabase, database: Database, alice: MemberViewer
) -> None:
    # 審查 Q5：資料庫不擋「沒勾聲明的批次的項目停在 `replace_confirm`」（沒有 CHECK；程式不會做出
    # 這種項目：沒勾聲明的對到已有 PDF 的論文是 `matched`）。直接用 SQL 做出來，狀態對、只有聲明
    # 不對：確認取代照樣拒絕，甲原本的 PDF 不動、什麼都沒寫。
    store = FakeObjectStore()
    paper, old, _new = _old_and_new(database, store, alice)
    undeclared = _item(database, store, alice, declared=False, doi=DOI, sha="c" * 64)
    app_sql(
        db,
        "UPDATE upload_item SET status = 'replace_confirm', prior_status = 'identifying',"
        " paper_id = %s, retention_started_at = now() WHERE id = %s",
        paper,
        undeclared,
    )
    assert _row(db, undeclared)["status"] == "replace_confirm"
    assert app_sql(
        db,
        "SELECT batch.declared FROM upload_item JOIN upload_batch AS batch"
        " ON batch.id = upload_item.batch_id WHERE upload_item.id = %s",
        undeclared,
    ) == [(False,)]
    before = _snapshot(db)

    with pytest.raises(UploadItemStatusChangedError):
        _replace(alice, database, store, undeclared)

    assert _snapshot(db) == before
    assert _opens(db, store, alice, old)
    assert store.deletes == []


def test_the_database_never_lets_a_waiting_item_be_released(
    db: TestDatabase, database: Database, alice: MemberViewer
) -> None:
    # 審查 Q5：「還停在 `replace_confirm`、新的那一份卻已經放掉」資料庫不允許（0028 的 CHECK
    # `released_iff_terminal`：只有終點狀態有 `released_at`），所以確認取代不另外判斷這一種；放掉的
    # 只會是已經變成終點的（`test_a_waiting_item_whose_pdf_was_released_is_refused`）。
    store = FakeObjectStore()
    _paper, _old, new = _old_and_new(database, store, alice)

    with pytest.raises(psycopg.errors.CheckViolation) as refused:
        app_sql(db, "UPDATE upload_item SET released_at = now() WHERE id = %s", new)

    assert (
        refused.value.diag.constraint_name == "ck_upload_item_ck_upload_item_released_iff_terminal"
    )
    assert (_row(db, new)["status"], _row(db, new)["released"]) == ("replace_confirm", None)


def test_the_database_keeps_a_replaced_object_unwanted(
    db: TestDatabase, database: Database, alice: MemberViewer
) -> None:
    # 審查 Q3 的前提：換掉之後，資料庫不讓舊的物件再被指著——另一筆 `pdf_file` 指不到它（交接只收
    # 還沒放掉的項目、物件編號唯一）、標成已刪除的不能還原、舊的項目的 `released_at` 不能清掉。所以
    # 換 PDF 的放掉流程裡，「舊的物件還有人要」這兩種只能用下一條的轉向做出來。
    store = FakeObjectStore()
    paper, old, new = _old_and_new(database, store, alice)
    _replace(alice, database, store, new)

    with pytest.raises(psycopg.errors.IntegrityError):
        app_sql(
            db,
            "INSERT INTO pdf_file (owner_id, object_id, paper_id, sha256, size_bytes,"
            " original_filename, uploaded_at, declared_at)"
            " SELECT owner_id, object_id, paper_id, sha256, size_bytes, original_filename,"
            " uploaded_at, declared_at FROM pdf_file WHERE object_id = %s",
            old,
        )
    with pytest.raises(psycopg.errors.CheckViolation):
        app_sql(db, "UPDATE pdf_file SET deleted_at = NULL WHERE object_id = %s", old)
    with pytest.raises(psycopg.errors.CheckViolation):
        app_sql(db, "UPDATE upload_item SET released_at = NULL WHERE id = %s", old)
    assert _pdf_files(db, alice) == [(paper, new)]


@pytest.mark.parametrize("held_by", ["pdf_file", "upload_item"])
def test_releasing_after_replacing_never_deletes_an_object_still_wanted(
    db: TestDatabase,
    database: Database,
    alice: MemberViewer,
    monkeypatch: pytest.MonkeyPatch,
    held_by: str,
) -> None:
    # 審查 Q3（PR 3 教訓 6）：換 PDF 交易後的放掉那一步，兩道保護各自守住。資料庫不讓舊的物件再被
    # 指著（上一條），所以把那一次放掉轉向同一個流程裡真的還有人要的物件：
    # - `pdf_file`：剛換上去的那一份（還沒刪的 `pdf_file` 指著它；它的項目已經是 `matched`、
    #   放掉了）。
    # - `upload_item`：同一篇另一個還在等確認取代的（項目還沒放掉；沒有 `pdf_file`）。
    # 兩種都不能刪；只拿掉其中一道（故意改壞表 M29、M30）這一條就紅。
    store = FakeObjectStore()
    _paper, old, new = _old_and_new(database, store, alice)
    waiting = _another(database, store, alice, sha="c" * 64)
    still = new if held_by == "pdf_file" else waiting
    real = vars(upload_service)["release_stored_pdf"]
    asked: list[uuid.UUID] = []

    def redirected(*args: Any, object_id: uuid.UUID, **kwargs: Any) -> Any:
        asked.append(object_id)
        return real(*args, object_id=still, **kwargs)

    monkeypatch.setattr(upload_service, "release_stored_pdf", redirected)

    assert _replace(alice, database, store, new).status is UploadStatus.MATCHED

    assert asked == [old]
    if held_by == "pdf_file":
        assert app_sql(
            db, "SELECT count(*) FROM pdf_file WHERE object_id = %s AND deleted_at IS NULL", new
        ) == [(1,)]
        assert _row(db, new)["released"] is not None
    else:
        assert _row(db, waiting)["released"] is None
        assert app_sql(db, "SELECT count(*) FROM pdf_file WHERE object_id = %s", waiting) == [(0,)]
    assert stored_key(alice, still) in store.objects
    assert stored_key(alice, still) not in store.deletes


def test_an_old_pdf_already_gone_is_still_refused_over_the_quota(
    db: TestDatabase, database: Database, alice: MemberViewer
) -> None:
    # 審查 Q17：舊的已經不在（不算舊的、不扣）而已用 1,487 ＋ 新的 50 ＞ 1,536 → 照樣拒絕，
    # 什麼都不改。
    store = FakeObjectStore()
    _paper, old, new = _old_and_new(database, store, alice, old_size=25 * MIB, new_size=50 * MIB)
    app_sql(db, "UPDATE pdf_file SET deleted_at = now() WHERE object_id = %s", old)
    counted_item(database, alice, mib=1487)
    assert _counted(database, alice) == 1487 * MIB
    before = _snapshot(db)

    with pytest.raises(UploadQuotaExceededError):
        _replace(alice, database, store, new)

    assert _snapshot(db) == before
    assert _row(db, new)["status"] == "replace_confirm"
    assert stored_key(alice, new) in store.objects


def test_at_a_full_quota_the_same_content_is_still_a_duplicate(
    db: TestDatabase, database: Database, alice: MemberViewer
) -> None:
    # 審查 Q17：同一篇兩個在等、內容一樣。先換上第一個，已用剛好 1,536；第二個確認時內容和現在那一份
    # 一樣 → `duplicate`（不檢查配額，不會被拒），放掉這一份，已用還是 1,536。
    store = FakeObjectStore()
    paper, _old, second = _old_and_new(
        database, store, alice, old_size=25 * MIB, new_size=50 * MIB, sha="b" * 64
    )
    third = _another(database, store, alice, size=50 * MIB, sha="b" * 64)
    counted_item(database, alice, mib=1486)
    assert _replace(alice, database, store, second).status is UploadStatus.MATCHED
    assert _counted(database, alice) == 1536 * MIB

    decision = _replace(alice, database, store, third)

    assert decision == UploadDecision(third, UploadStatus.DUPLICATE, UploadStatus.REPLACE_CONFIRM)
    assert _counted(database, alice) == 1536 * MIB
    assert _pdf_files(db, alice) == [(paper, second)]
    assert stored_key(alice, third) not in store.objects
    assert _opens(db, store, alice, second)


def test_at_a_full_quota_a_smaller_pdf_replaces_the_old_one(
    db: TestDatabase, database: Database, alice: MemberViewer
) -> None:
    # 審查 Q17：已用剛好 1,536（含舊的 50），換成 25 的：1,536 − 50 ＋ 25 ＝ 1,511 → 換掉。
    store = FakeObjectStore()
    paper, old, new = _old_and_new(database, store, alice, old_size=50 * MIB, new_size=25 * MIB)
    counted_item(database, alice, mib=1486)
    assert _counted(database, alice) == 1536 * MIB

    assert _replace(alice, database, store, new).status is UploadStatus.MATCHED

    assert _counted(database, alice) == 1511 * MIB
    assert _pdf_files(db, alice) == [(paper, new)]
    assert stored_key(alice, old) not in store.objects


def test_two_papers_confirmed_at_once_with_room_for_one_replace_only_one(
    db: TestDatabase, database: Database, alice: MemberViewer, monkeypatch: pytest.MonkeyPatch
) -> None:
    # 審查 Q18：兩篇各有一份在等確認取代（舊 25、新 50），已用 1,511，只放得下一份（1,511 − 25
    # ＋ 50 ＝ 1,536；第二份再換就是 1,561）。兩個分頁同時按：第二個真的在等同一把配額鎖
    # （`pg_locks`），第一個換掉之後第二個看到新的已用、被拒絕，它的舊的照樣開得到。
    store = FakeObjectStore()
    first_paper, first_old, first_new = _old_and_new(
        database, store, alice, old_size=25 * MIB, new_size=50 * MIB
    )
    second_paper, second_old, second_new = _old_and_new(
        database, store, alice, old_size=25 * MIB, new_size=50 * MIB, doi="10.1/second-paper"
    )
    counted_item(database, alice, mib=1461)
    assert _counted(database, alice) == 1511 * MIB
    setup = _decide(store)
    results, errors, worker = _while_holding_the_quota_lock(
        monkeypatch,
        db,
        alice,
        "find_live_pdf_file",
        lambda: confirm_upload_replace(alice, database, setup, second_new),
    )

    first = confirm_upload_replace(alice, database, setup, first_new)
    worker.join(timeout=60)

    assert not worker.is_alive()
    assert first.status is UploadStatus.MATCHED
    assert results == []
    assert [type(error) for error in errors] == [UploadQuotaExceededError]
    assert _counted(database, alice) == 1536 * MIB
    assert sorted(_pdf_files(db, alice)) == sorted(
        [(first_paper, first_new), (second_paper, second_old)]
    )
    assert _row(db, second_new)["status"] == "replace_confirm"
    assert _opens(db, store, alice, second_old)
    assert stored_key(alice, first_old) not in store.objects


@pytest.mark.parametrize("first_click", ["confirm", "decline"])
def test_confirming_and_declining_at_once_do_only_one(
    db: TestDatabase,
    database: Database,
    alice: MemberViewer,
    monkeypatch: pytest.MonkeyPatch,
    first_click: str,
) -> None:
    # 審查 Q18：同一項，一個分頁按確認取代、另一個按不換：第二個真的在等同一把配額鎖（`pg_locks`），
    # 結果只有先拿到鎖的那一個生效——先確認：換掉、「不換」安靜略過；先不換：新的放掉、舊的照留、確認
    # 取代是狀態不對。
    store = FakeObjectStore()
    paper, old, new = _old_and_new(database, store, alice)
    setup = _decide(store)
    confirm = lambda: confirm_upload_replace(alice, database, setup, new)  # noqa: E731
    decline = lambda: decline_upload_items(alice, database, setup, [new])  # noqa: E731
    first_call, second_call, hook = (
        (confirm, decline, "find_live_pdf_file")
        if first_click == "confirm"
        else (decline, confirm, "_change_locked")
    )
    results, errors, worker = _while_holding_the_quota_lock(
        monkeypatch, db, alice, hook, second_call
    )

    first = first_call()
    worker.join(timeout=60)

    assert not worker.is_alive()
    if first_click == "confirm":
        assert getattr(first, "status", None) is UploadStatus.MATCHED
        assert results == [[]]
        assert errors == []
        assert _pdf_files(db, alice) == [(paper, new)]
        assert stored_key(alice, old) not in store.objects
        assert _opens(db, store, alice, new)
    else:
        assert first == [UploadDecision(new, UploadStatus.DECLINED, UploadStatus.REPLACE_CONFIRM)]
        assert results == []
        assert [type(error) for error in errors] == [UploadItemStatusChangedError]
        assert _pdf_files(db, alice) == [(paper, old)]
        assert stored_key(alice, new) not in store.objects
        assert _opens(db, store, alice, old)


def test_after_another_members_404_the_owner_still_replaces(
    db: TestDatabase, database: Database, alice: MemberViewer, bob: MemberViewer
) -> None:
    # 審查 Q19：乙拿甲的項目按確認取代得到 404 之後，甲自己照常換掉（乙那一次什麼都沒動到）。
    store = FakeObjectStore()
    paper, old, new = _old_and_new(database, store, alice)
    with pytest.raises(UploadItemNotFoundError):
        _replace(bob, database, store, new)

    assert _replace(alice, database, store, new).status is UploadStatus.MATCHED

    assert _pdf_files(db, alice) == [(paper, new)]
    assert stored_key(alice, old) not in store.objects


def test_two_members_replacing_on_the_same_paper_do_not_touch_each_other(
    db: TestDatabase, database: Database, alice: MemberViewer, bob: MemberViewer
) -> None:
    # 審查 Q19：甲、乙對同一篇各有一份 PDF、各有一份在等確認取代。甲換掉不動到乙的 `pdf_file`、
    # 物件、配額；乙之後自己換也不動到甲的。
    store = FakeObjectStore()
    paper, alice_old, alice_new = _old_and_new(database, store, alice)
    bob_old = _item(database, store, bob, declared=True, doi=DOI)
    assert _match(database, _setup(store, FakeLookup()), bob_old) is MatchOutcome.MATCHED
    bob_new = _another(database, store, bob, sha="c" * 64)
    bob_usage = _usage(database, bob)

    assert _replace(alice, database, store, alice_new).status is UploadStatus.MATCHED

    assert _pdf_files(db, bob) == [(paper, bob_old)]
    assert _opens(db, store, bob, bob_old)
    assert stored_key(bob, bob_new) in store.objects
    assert _usage(database, bob) == bob_usage
    assert _row(db, bob_new)["status"] == "replace_confirm"

    assert _replace(bob, database, store, bob_new).status is UploadStatus.MATCHED

    assert _pdf_files(db, alice) == [(paper, alice_new)]
    assert _pdf_files(db, bob) == [(paper, bob_new)]
    assert _opens(db, store, alice, alice_new)
    assert stored_key(alice, alice_old) not in store.objects
    assert stored_key(bob, bob_old) not in store.objects


def test_through_the_api_a_duplicate_answers_200_without_caching(
    db: TestDatabase, database: Database
) -> None:
    # 審查 Q22：走真的端點，內容和現在那一份一樣 → 200 `{id, status: duplicate, prior_status}`、
    # `no-store`。
    alice = _api_member(db)
    store = FakeObjectStore()
    _paper, _old, second = _old_and_new(database, store, alice, sha="b" * 64)
    third = _another(database, store, alice, sha="b" * 64)
    assert _replace(alice, database, store, second).status is UploadStatus.MATCHED
    client = _api(database, store)

    status, body, headers = _api_post(client, f"/api/v1/upload-items/{third}/confirm-replace", None)

    assert (status, json.loads(body)) == (
        200,
        {"id": str(third), "status": "duplicate", "prior_status": "replace_confirm"},
    )
    assert headers["cache-control"] == "no-store"
    assert stored_key(alice, third) not in store.objects


def test_through_the_api_declining_answers_declined_from_replace_confirm(
    db: TestDatabase, database: Database
) -> None:
    # 審查 Q13（ADR「畫面怎麼分得出」第 6 點）：走真的「不加入」端點按「不換」，回應是 `declined`、
    # `prior_status` 是 `replace_confirm`，`no-store`；新的放掉、舊的還開得到。
    alice = _api_member(db)
    store = FakeObjectStore()
    _paper, old, new = _old_and_new(database, store, alice)
    client = _api(database, store)

    status, body, headers = _api_post(
        client, "/api/v1/upload-items/decline", {"item_ids": [str(new)]}
    )

    assert (status, json.loads(body)) == (
        200,
        {"items": [{"id": str(new), "status": "declined", "prior_status": "replace_confirm"}]},
    )
    assert headers["cache-control"] == "no-store"
    assert stored_key(alice, new) not in store.objects
    assert _opens(db, store, alice, old)


def _refused_removal(
    owner: MemberViewer, database: Database, paper: uuid.UUID
) -> LibraryItemHasPdfError | None:
    """移出（Story 6.7：有自己的 PDF 會被拒）：回被拒的那個錯，沒被拒回 None。"""
    try:
        remove_library_item(owner, database, paper)
    except LibraryItemHasPdfError as refused:
        return refused
    return None


@pytest.mark.parametrize("library", ["add", "remove", "restore"])
def test_library_changes_on_the_same_paper_during_replace_do_not_wait(
    db: TestDatabase,
    database: Database,
    alice: MemberViewer,
    monkeypatch: pytest.MonkeyPatch,
    library: str,
) -> None:
    # 審查 Q10：確認取代鎖住論文（`FOR NO KEY UPDATE`）、還拿著配額鎖與項目的時候，同一位成員在
    # 論文頁加入、移出、復原同一篇都不用等（等滿 30 秒就失敗），兩邊都做完；最後這一篇在文獻庫裡。
    store = FakeObjectStore()
    paper, old, new = _old_and_new(database, store, alice)
    if library == "restore":
        # 復原要有移出留下的封存：照移出寫的那一筆（整列 `to_jsonb`）先複製一份。
        archived = app_sql(
            db,
            "INSERT INTO deleted_record (source_table, source_id, content, owner_id,"
            " deleted_by_member_id) SELECT 'library_item', id, to_jsonb(library_item), owner_id,"
            " owner_id FROM library_item WHERE owner_id = %s AND paper_id = %s RETURNING id",
            alice.member_id,
            paper,
        )
        assert len(archived) == 1
    if library in ("add", "restore"):
        removed = app_sql(
            db,
            "DELETE FROM library_item WHERE owner_id = %s AND paper_id = %s RETURNING id",
            alice.member_id,
            paper,
        )
        assert len(removed) == 1
    action = {
        "add": lambda: add_library_item(alice, database, paper),
        "remove": lambda: _refused_removal(alice, database, paper),
        "restore": lambda: restore_library_item(alice, database, paper),
    }[library]
    done = _while_matching_holds_the_paper(monkeypatch, action)

    decision = _replace(alice, database, store, new)

    assert decision.status is UploadStatus.MATCHED
    assert len(done) == 1
    if library == "remove":
        # Story 6.7：有自己的 PDF 的移出被拒（固定的錯），一樣不用等；文獻庫仍有這一篇。
        assert isinstance(done[0], LibraryItemHasPdfError)
    else:
        assert done[0] is not None
    assert [row[0] for row in _library(db, alice)] == [paper]
    assert _pdf_files(db, alice) == [(paper, new)]
    assert stored_key(alice, old) not in store.objects
