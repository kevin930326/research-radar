"""論文頁上傳（Story 6.5b）對真的 PostgreSQL、假的物件儲存：

- 建批次：只有勾了聲明的能帶目標；目標看不到、不存在、被排除都是同一個「不存在」；只收一份
  （份數不是 1、收第二份都是固定代碼）；管理者也只看本人看得到的。
- 對論文：只和目標那一篇比（不查外部、不列候選、不新建論文）。兩邊都有 DOI 比 DOI；任何一邊沒有
  DOI 看標題（決定 6：相近直接放、明顯不同才問、不能比就直接放）。`mismatch_confirm` 這一刻算配額；
  目標變成看不到、被排除 → `needs_manual`（沿用既有代碼）。出錯收尾不進 `lookup_deferred`。
- 放在這一篇：目標取自批次（請求裡的論文 ID 不用）；交接不加用量（1,526：比
  ADR-0013 表上的 1,490 多 36，讓多算一次會超過 1,536 的上限，Kevin 2026-12-23）；已經有 PDF → 內容
  不同 `replace_confirm`、相同 `duplicate`。換一個 PDF：`declined`／`mismatch_confirm`，沒有復原。
- 狀態不對、目標不能放、別人的：固定的錯、什麼都不改；當掉重跑、兩個分頁同時按；`/me/status` 的
  計數；sweep 補排；稽核事件與日誌不帶檔名、標題、DOI、論文 ID。

論文、DOI、標題都是測試自己編的。
"""

import json
import threading
import time
import uuid
from dataclasses import replace
from datetime import timedelta
from typing import Any

import psycopg
import pytest
from fastapi.testclient import TestClient
from structlog.testing import capture_logs

from radar.adapters.fake import FakeObjectStore
from radar.domain.errors import ErrorCode
from radar.domain.jobs import IDENTIFY_UPLOAD
from radar.domain.sweep import SWEEP_REGISTRY
from radar.domain.uploads import MIB, UploadStatus
from radar.domain.viewer import MemberViewer, SystemViewer
from radar.entrypoints.api.app import create_app
from radar.entrypoints.api.auth import SESSION_COOKIE
from radar.entrypoints.api.main import install_api_routes
from radar.entrypoints.api.qa import build_qa_routes
from radar.repo.db import Database
from radar.repo.uploads import (
    count_member_upload_status,
    count_upload_quota,
    create_upload_item,
    update_upload_item_reading,
    update_upload_item_stored,
)
from radar.services import uploads as upload_service
from radar.services.library import add_library_item, remove_library_item, restore_library_item
from radar.services.sweep import sweep
from radar.services.uploads import (
    InvalidUploadBatchError,
    MatchOutcome,
    UploadDecision,
    UploadItemStatusChangedError,
    UploadPaperUnavailableError,
    UploadRejectedError,
    UploadTargetNotFoundError,
    change_upload_item_status,
    confirm_upload_replace,
    decline_upload_items,
    match_upload,
    place_upload_on_paper,
    save_upload_manual_entry,
    start_upload_batch,
)
from tests.database import OWNER_ROLE, TestDatabase, migrate
from tests.integration.test_qa import qa_setup, replies
from tests.integration.test_upload_decide import (
    MANUAL,
    _api,
    _api_member,
    _crash_after,
    _decide,
    _to_manual,
    _while_holding_the_quota_lock,
)
from tests.integration.test_upload_match import (
    TITLE,
    FakeLookup,
    _bobs_private_paper,
    _found,
    _item,
    _library,
    _match,
    _paper_count,
    _parsed,
    _pdf_files,
    _row,
    _setup,
    _tracked,
    _while_matching_holds_the_paper,
)
from tests.integration.test_upload_receive import SMALL, _at_once
from tests.integration.upload_support import (
    CONFIG,
    PIECE,
    Chunks,
    Enqueued,
    app_sql,
    counted_item,
    item_count,
    new_member,
    pdf_bytes,
    receive,
    stored_key,
)
from tests.llm_support import create_paper, library_routes, paper_list_routes, paper_routes
from tests.unit.test_api_auth import GOOD_TOKEN, ORIGIN, FakeAuth

DOI = "10.1/target-canary"
FILENAME_CANARY = "canary-filename-5c1e"
OTHER_TITLE = "Hidden Costs Of Algorithmic Pricing For Small Sellers"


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


def target_batch(database: Database, owner: MemberViewer, paper: uuid.UUID) -> uuid.UUID:
    return start_upload_batch(
        owner,
        database,
        CONFIG,
        declared=True,
        share_out_of_scope=False,
        file_count=1,
        target_paper_id=paper,
    ).id


def target_item(
    database: Database,
    store: FakeObjectStore,
    owner: MemberViewer,
    paper: uuid.UUID,
    *,
    doi: str | None,
    title: str | None = TITLE,
    size: int = 1000,
    sha: str = "a" * 64,
) -> uuid.UUID:
    """論文頁上傳的一份（批次的目標是 `paper`），保存好、讀好了（DOI、標題、頁數）停在
    `identifying`。檔名有金絲雀。"""
    made = target_batch(database, owner, paper)
    item_id = uuid.uuid7()
    with database.transaction() as connection:
        create_upload_item(
            connection,
            item_id=item_id,
            batch_id=made,
            owner_id=owner.member_id,
            sha256=sha,
            size_bytes=size,
            original_filename=f"{FILENAME_CANARY}.pdf",
        )
        assert update_upload_item_stored(connection, item_id)
    store.put(stored_key(owner, item_id), sha.encode(), content_type="application/pdf")
    assert change_upload_item_status(SystemViewer(), database, item_id, UploadStatus.IDENTIFYING)
    with database.transaction() as connection:
        assert update_upload_item_reading(connection, item_id, doi=doi, title=title, page_count=3)
    return item_id


def mismatched(
    database: Database,
    store: FakeObjectStore,
    owner: MemberViewer,
    paper: uuid.UUID,
    *,
    size: int = 1000,
    sha: str = "a" * 64,
) -> uuid.UUID:
    """論文頁上傳、讀出來是另一篇（DOI 不同）：停在 `mismatch_confirm`。"""
    item = target_item(database, store, owner, paper, doi="10.1/elsewhere", size=size, sha=sha)
    assert _match(database, _setup(store, FakeLookup()), item) is MatchOutcome.MISMATCH_CONFIRM
    return item


def _audit(db: TestDatabase) -> list[tuple[Any, ...]]:
    return app_sql(
        db,
        "SELECT action, actor_member_id, target_type, target_id, detail FROM audit_event"
        " ORDER BY created_at, id",
    )


def _counted(database: Database, owner: MemberViewer) -> int:
    with database.transaction() as connection:
        return count_upload_quota(SystemViewer(), connection, owner_id=owner.member_id).counted


def _snapshot(db: TestDatabase) -> tuple[list[tuple[Any, ...]], ...]:
    return (
        app_sql(db, "SELECT * FROM upload_batch ORDER BY id"),
        app_sql(db, "SELECT * FROM upload_item ORDER BY id"),
        app_sql(db, "SELECT * FROM pdf_file ORDER BY id"),
        app_sql(db, "SELECT * FROM library_item ORDER BY id"),
        app_sql(db, "SELECT id, lab_visible FROM paper ORDER BY id"),
        app_sql(db, "SELECT action, target_id FROM audit_event ORDER BY id"),
    )


def _place(
    owner: MemberViewer, database: Database, store: FakeObjectStore, item: uuid.UUID
) -> UploadDecision:
    return place_upload_on_paper(owner, database, _decide(store), item)


# --- 建批次 -------------------------------------------------------------------------------------


def test_a_target_batch_records_its_paper(
    db: TestDatabase, database: Database, alice: MemberViewer
) -> None:
    paper = _tracked(database, DOI)

    made = target_batch(database, alice, paper)

    assert app_sql(
        db, "SELECT declared, target_paper_id FROM upload_batch WHERE id = %s", made
    ) == [(True, paper)]


def test_only_a_declared_batch_can_carry_a_target(
    db: TestDatabase, database: Database, alice: MemberViewer
) -> None:
    paper = _tracked(database, DOI)

    with pytest.raises(InvalidUploadBatchError):
        start_upload_batch(
            alice,
            database,
            CONFIG,
            declared=False,
            share_out_of_scope=False,
            file_count=1,
            target_paper_id=paper,
        )

    assert app_sql(db, "SELECT count(*) FROM upload_batch") == [(0,)]


def test_an_invisible_missing_or_excluded_target_is_the_same_not_found(
    db: TestDatabase, database: Database, alice: MemberViewer, bob: MemberViewer
) -> None:
    # 乙私下匯入的一篇（甲看不到）、不存在的 ID、甲看得到但被排除的非研究文章：同一個錯、同一個
    # 訊息，什麼都沒建。管理者也一樣（只看本人看得到的，不看管理者）。
    store = FakeObjectStore()
    bobs, _bob_item, _first = _bobs_private_paper(database, store, bob, "10.1/bobs")
    excluded = _tracked(database, "10.1/excluded", title=OTHER_TITLE)
    app_sql(db, "UPDATE paper SET excluded_reason = 'editorial' WHERE id = %s", excluded)
    app_sql(db, "UPDATE member SET is_admin = true WHERE id = %s", alice.member_id)
    admin = MemberViewer(member_id=alice.member_id, is_admin=True)
    before = app_sql(db, "SELECT * FROM upload_batch ORDER BY id")

    errors = []
    for viewer in (alice, admin):
        for paper in (bobs, uuid.uuid7(), excluded):
            with pytest.raises(UploadTargetNotFoundError) as caught:
                target_batch(database, viewer, paper)
            errors.append((type(caught.value), str(caught.value)))

    assert len(set(errors)) == 1
    assert app_sql(db, "SELECT * FROM upload_batch ORDER BY id") == before


def test_through_the_api_an_invisible_missing_or_excluded_target_is_the_same_404(
    db: TestDatabase, database: Database, bob: MemberViewer
) -> None:
    alice = _api_member(db)
    store = FakeObjectStore()
    bobs, _bob_item, _first = _bobs_private_paper(database, store, bob, "10.1/bobs")
    excluded = _tracked(database, "10.1/excluded", title=OTHER_TITLE)
    app_sql(db, "UPDATE paper SET excluded_reason = 'editorial' WHERE id = %s", excluded)
    # 審查 Q15：第四種，乙自己存的手填書目（只有乙看得到，DOI 只在 `manual_doi`）。
    bob_manual = _to_manual(database, store, bob, declared=True)
    save_upload_manual_entry(bob, database, _decide(store), bob_manual, MANUAL)
    ((bobs_manual,),) = app_sql(db, "SELECT id FROM paper WHERE origin = 'manual'")
    visible = _tracked(database, DOI)
    client = _api(database, store)
    before = app_sql(db, "SELECT * FROM upload_batch ORDER BY id")

    def post(paper: uuid.UUID) -> tuple[int, str, dict[str, str]]:
        client.cookies.clear()
        response = client.post(
            "/api/v1/uploads",
            json={
                "declared": True,
                "share_out_of_scope": False,
                "file_count": 1,
                "target_paper_id": str(paper),
            },
            headers={"Cookie": f"{SESSION_COOKIE}={GOOD_TOKEN}", "Origin": ORIGIN},
        )
        headers = {k: v for k, v in response.headers.items() if k.lower() != "x-request-id"}
        return response.status_code, response.text, headers

    answers = [post(paper) for paper in (bobs, uuid.uuid7(), excluded, bobs_manual)]

    assert answers[0] == answers[1] == answers[2] == answers[3]
    assert answers[0][0] == 404
    assert json.loads(answers[0][1])["code"] == "not_found"
    assert str(bobs) not in answers[0][1]
    assert str(bobs_manual) not in answers[0][1]
    assert app_sql(db, "SELECT * FROM upload_batch ORDER BY id") == before
    ok = post(visible)
    assert ok[0] == 201
    assert app_sql(
        db, "SELECT owner_id, target_paper_id FROM upload_batch WHERE target_paper_id IS NOT NULL"
    ) == [(alice.member_id, visible)]


def _waiting_for_a_row(db: TestDatabase) -> bool:
    """這個測試資料庫裡有沒有連線正在等列鎖（`pg_locks` 沒拿到的那一列，接 `pg_stat_activity`
    只看這個資料庫的連線）。"""
    ((waiting,),) = app_sql(
        db,
        "SELECT count(*) FROM pg_locks AS lock JOIN pg_stat_activity AS activity"
        " ON activity.pid = lock.pid"
        " WHERE NOT lock.granted AND activity.datname = current_database()",
    )
    return bool(waiting)


@pytest.mark.parametrize("change", ["delete", "exclude"])
def test_a_target_deleted_or_excluded_while_the_batch_is_made_is_the_same_404(
    db: TestDatabase, database: Database, alice: MemberViewer, change: str
) -> None:
    # 審查 Q1：建批次查目標與寫入之間不能有空檔。另一個交易正在刪掉那一篇、或把它排除（還沒做完）：
    # 建批次先鎖住那一篇、真的在等（`pg_locks`），那一邊做完之後鎖住重看，回和不存在一樣的錯，
    # 沒有新增批次（不是外鍵錯變成 500，也不是照樣建成）。
    paper = create_paper(database, doi=None, openalex_id="W6501", title=OTHER_TITLE, abstract=None)
    holder = db.connect(OWNER_ROLE, autocommit=False)
    try:
        if change == "delete":
            holder.execute("DELETE FROM external_id WHERE paper_id = %s", (paper,))
            holder.execute("DELETE FROM paper WHERE id = %s", (paper,))
        else:
            holder.execute("UPDATE paper SET excluded_reason = 'editorial' WHERE id = %s", (paper,))
        results: list[object] = []
        errors: list[BaseException] = []

        def make() -> None:
            try:
                results.append(target_batch(database, alice, paper))
            except BaseException as exc:
                errors.append(exc)

        worker = threading.Thread(target=make)
        worker.start()
        deadline = time.monotonic() + 30
        while not _waiting_for_a_row(db):
            assert time.monotonic() < deadline, "建批次沒有在等那一篇的鎖"
            time.sleep(0.01)
        holder.commit()
    finally:
        holder.close()
    worker.join(timeout=60)

    assert not worker.is_alive()
    assert results == []
    assert [type(error) for error in errors] == [UploadTargetNotFoundError]
    assert app_sql(db, "SELECT count(*) FROM upload_batch") == [(0,)]


def test_a_target_batch_takes_only_one_pdf(
    db: TestDatabase, database: Database, alice: MemberViewer
) -> None:
    paper = _tracked(database, DOI)
    with pytest.raises(UploadRejectedError) as asked:
        start_upload_batch(
            alice,
            database,
            CONFIG,
            declared=True,
            share_out_of_scope=False,
            file_count=2,
            target_paper_id=paper,
        )
    assert asked.value.code is ErrorCode.UPLOAD_TOO_MANY_FILES
    made = target_batch(database, alice, paper)
    store = FakeObjectStore()
    setup = _decide(store, Enqueued())
    first = receive(database, setup, alice, made, Chunks(pdf_bytes(2000)))

    with pytest.raises(UploadRejectedError) as second:
        receive(database, setup, alice, made, Chunks(pdf_bytes(3000)))

    assert second.value.code is ErrorCode.UPLOAD_TOO_MANY_FILES
    assert item_count(db) == 1
    assert app_sql(db, "SELECT id FROM upload_item") == [(first.id,)]
    # 第二份沒有留下任何物件（暫存的那一份不留）。
    assert set(store.objects) == {stored_key(alice, first.id)}


def test_a_target_batch_sent_three_at_once_takes_only_one(
    db: TestDatabase, database: Database, alice: MemberViewer
) -> None:
    # 審查 Q4：三份同時送進帶目標的批次，三份都通過收檔前的那一次檢查（那時一份都還沒有）、都讀完
    # 內容才一起進寫紀錄那一步（`Barrier`）；拿配額鎖之後重數的那一次只收一份，另兩份回固定代碼、
    # 沒有留下物件、只排一個工作。
    paper = _tracked(database, DOI)
    made = target_batch(database, alice, paper)
    store, enqueued = FakeObjectStore(), Enqueued()

    accepted, rejected = _at_once(
        database, alice, _decide(store, enqueued), made, SMALL, size=PIECE
    )

    assert len(accepted) == 1
    assert rejected == [ErrorCode.UPLOAD_TOO_MANY_FILES] * 2
    assert item_count(db) == 1
    assert set(store.objects) == {stored_key(alice, accepted[0])}
    assert enqueued.items == accepted


# --- 對論文 -------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("item_doi", "outcome"),
    [(DOI, MatchOutcome.MATCHED), ("10.1/elsewhere", MatchOutcome.MISMATCH_CONFIRM)],
    ids=["same_doi", "other_doi"],
)
def test_with_dois_on_both_sides_only_the_doi_decides(
    db: TestDatabase,
    database: Database,
    alice: MemberViewer,
    item_doi: str,
    outcome: MatchOutcome,
) -> None:
    # 讀出的 DOI 和目標一樣 → 放上去；不一樣 → 問（標題一模一樣也問：DOI 優先）。外部一次都不問、
    # 不列候選、不新建論文。讀出的那個 DOI 剛好是資料庫裡的另一篇、外部也查得到它（審查 Q12）：照樣
    # 問，不會放到那一篇。
    paper = _tracked(database, DOI)
    elsewhere = _tracked(database, "10.1/elsewhere", title=OTHER_TITLE)
    store = FakeObjectStore()
    item = target_item(database, store, alice, paper, doi=item_doi, title=TITLE)
    lookup = FakeLookup({"10.1/elsewhere": _found(_parsed("10.1/elsewhere", title=OTHER_TITLE))})
    papers = _paper_count(db)

    assert _match(database, _setup(store, lookup), item) is outcome

    assert (lookup.opened, lookup.sent) == (0, [])
    assert _paper_count(db) == papers
    row = _row(db, item)
    if outcome is MatchOutcome.MATCHED:
        assert row["paper"] == paper
        assert _pdf_files(db, alice) == [(paper, item)]
        assert _library(db, alice) == [(paper, "upload", item)]
    else:
        assert (row["status"], row["paper"], row["released"]) == ("mismatch_confirm", None, None)
        assert _pdf_files(db, alice) == []
        assert stored_key(alice, item) in store.objects
    assert app_sql(db, "SELECT count(*) FROM pdf_file WHERE paper_id = %s", elsewhere) == [(0,)]
    assert elsewhere not in [row[0] for row in _library(db, alice)]


@pytest.mark.parametrize(
    ("title", "target_has_doi", "outcome"),
    [
        (f"{TITLE}", False, MatchOutcome.MATCHED),
        (OTHER_TITLE, False, MatchOutcome.MISMATCH_CONFIRM),
        (None, False, MatchOutcome.MATCHED),
        ("Short", False, MatchOutcome.MATCHED),
        ("MIS Quarterly", False, MatchOutcome.MATCHED),
        (f"{TITLE}", True, MatchOutcome.MATCHED),
        (OTHER_TITLE, True, MatchOutcome.MISMATCH_CONFIRM),
        (None, True, MatchOutcome.MATCHED),
        ("Short", True, MatchOutcome.MATCHED),
        ("MIS Quarterly", True, MatchOutcome.MATCHED),
    ],
    # 審查 Q12：`target_no_doi_*` 是目標沒有 DOI（PDF 讀到 DOI），`pdf_no_doi_*` 是 PDF 沒讀到 DOI
    # （目標有 DOI）；太短、等於期刊名兩邊都測。
    ids=[
        "target_no_doi_close",
        "target_no_doi_different",
        "target_no_doi_no_title",
        "target_no_doi_short",
        "target_no_doi_journal_name",
        "pdf_no_doi_close",
        "pdf_no_doi_different",
        "pdf_no_doi_no_title",
        "pdf_no_doi_short",
        "pdf_no_doi_journal_name",
    ],
)
def test_without_a_doi_on_either_side_the_title_decides(
    db: TestDatabase,
    database: Database,
    alice: MemberViewer,
    title: str | None,
    target_has_doi: bool,
    outcome: MatchOutcome,
) -> None:
    # 決定 6 的三種情況：標題相近 → 直接放；明顯不同 → 問；讀不到、太短、太通用（等於期刊名）→
    # 相信使用者、直接放。PDF 沒讀到 DOI（目標有 DOI）與目標沒有 DOI（PDF 讀到 DOI）兩邊都一樣。
    if target_has_doi:
        paper = _tracked(database, DOI)
        item_doi = None
    else:
        paper = create_paper(database, doi=None, openalex_id="W6505", title=TITLE)
        item_doi = "10.1/read-from-the-pdf"
    store = FakeObjectStore()
    item = target_item(database, store, alice, paper, doi=item_doi, title=title)
    lookup = FakeLookup()

    assert _match(database, _setup(store, lookup), item) is outcome

    assert (lookup.opened, lookup.sent) == (0, [])
    expected = [(paper, item)] if outcome is MatchOutcome.MATCHED else []
    assert _pdf_files(db, alice) == expected


def test_a_mismatch_over_the_quota_is_over_quota_and_released(
    db: TestDatabase, database: Database, alice: MemberViewer
) -> None:
    # `mismatch_confirm` 是算進配額的：從還沒算的變成算進的那一刻檢查，放不進 → `over_quota`、
    # 交易後放掉。
    paper = _tracked(database, DOI)
    store = FakeObjectStore()
    item = target_item(database, store, alice, paper, doi="10.1/elsewhere", size=10 * MIB)
    counted_item(database, alice, mib=1531)

    assert _match(database, _setup(store, FakeLookup()), item) is MatchOutcome.OVER_QUOTA

    assert _row(db, item)["released"] is not None
    assert stored_key(alice, item) not in store.objects
    assert _counted(database, alice) == 1531 * MIB


def test_a_mismatch_counts_in_the_quota(
    db: TestDatabase, database: Database, alice: MemberViewer
) -> None:
    paper = _tracked(database, DOI)
    store = FakeObjectStore()
    mismatched(database, store, alice, paper, size=3000)
    assert _counted(database, alice) == 3000


def test_a_target_that_became_invisible_or_excluded_is_not_used(
    db: TestDatabase, database: Database, alice: MemberViewer
) -> None:
    # 建批次之後、對論文之前：甲自己私下匯入的那一篇被移出文獻庫（甲看不到了）→ `needs_manual`
    # （`not_found`，不透露原因）；另一篇被每週更新排除 → `needs_manual`（`non_research`）。
    # 都不放上去。
    store = FakeObjectStore()
    hidden, _first_item, _parsed = _bobs_private_paper(database, store, alice, "10.1/mine")
    excluded = _tracked(database, DOI)
    gone = target_item(database, store, alice, hidden, doi="10.1/mine")
    banned = target_item(database, store, alice, excluded, doi=DOI)
    app_sql(db, "DELETE FROM library_item WHERE paper_id = %s", hidden)
    app_sql(db, "UPDATE paper SET excluded_reason = 'editorial' WHERE id = %s", excluded)
    pdfs = _pdf_files(db, alice)

    assert _match(database, _setup(store, FakeLookup()), gone) is MatchOutcome.NEEDS_MANUAL
    assert _match(database, _setup(store, FakeLookup()), banned) is MatchOutcome.NEEDS_MANUAL

    assert _row(db, gone)["reason"] == "not_found"
    assert _row(db, banned)["reason"] == "non_research"
    assert _pdf_files(db, alice) == pdfs
    assert _row(db, gone)["paper"] is None


def test_a_target_that_already_has_a_pdf_follows_the_second_pdf_rules(
    db: TestDatabase, database: Database, alice: MemberViewer
) -> None:
    # DOI 一樣而這位成員對這篇已經有 PDF：照「同一篇的第二份 PDF」：內容不同 → `replace_confirm`、
    # 相同 → `duplicate`（放掉這一份）。
    paper = _tracked(database, DOI)
    store = FakeObjectStore()
    first = _item(database, store, alice, declared=True, doi=DOI)
    assert _match(database, _setup(store, FakeLookup()), first) is MatchOutcome.MATCHED
    different = target_item(database, store, alice, paper, doi=DOI, sha="b" * 64)
    same = target_item(database, store, alice, paper, doi=DOI, sha="a" * 64)

    assert _match(database, _setup(store, FakeLookup()), different) is MatchOutcome.REPLACE_CONFIRM
    assert _match(database, _setup(store, FakeLookup()), same) is MatchOutcome.DUPLICATE

    assert _pdf_files(db, alice) == [(paper, first)]
    assert stored_key(alice, same) not in store.objects
    assert stored_key(alice, different) in store.objects


def test_an_error_on_the_last_try_never_defers_a_target_item(
    db: TestDatabase, database: Database, alice: MemberViewer, monkeypatch: pytest.MonkeyPatch
) -> None:
    # 一般的項目剛收下時出錯會改成 `lookup_deferred`（一小時後再查外部）；論文頁上傳的不問外部，
    # 所以照「放棄外部之後」那一條收尾成 `needs_manual`（`not_found`），sweep 的 `lookup_deferred`
    # 那一條永遠不會碰到它。
    paper = _tracked(database, DOI)
    store = FakeObjectStore()
    item = target_item(database, store, alice, paper, doi=DOI)
    real = vars(upload_service)["find_upload_target"]
    calls: list[None] = []

    def broken(*args: Any, **kwargs: Any) -> Any:
        calls.append(None)
        if len(calls) == 1:
            raise RuntimeError("資料庫暫時出錯")
        return real(*args, **kwargs)

    monkeypatch.setattr(upload_service, "find_upload_target", broken)

    with pytest.raises(RuntimeError):
        match_upload(SystemViewer(), database, _setup(store, FakeLookup()), item)

    row = _row(db, item)
    assert (row["status"], row["reason"]) == ("needs_manual", "not_found")
    assert app_sql(db, "SELECT count(*) FROM upload_item WHERE status = 'lookup_deferred'") == [
        (0,)
    ]


def test_an_error_before_the_last_try_stays_identifying_for_the_sweep(
    db: TestDatabase, database: Database, alice: MemberViewer, monkeypatch: pytest.MonkeyPatch
) -> None:
    # 不是最後一次重試：留在 `identifying`（工作層重試、sweep 的 `identifying` 那一條補排）；
    # 重跑一次照常放上去。
    paper = _tracked(database, DOI)
    store = FakeObjectStore()
    item = target_item(database, store, alice, paper, doi=DOI)
    with monkeypatch.context() as patched:
        _crash_after(patched, "find_upload_target")
        with pytest.raises(RuntimeError):
            match_upload(
                SystemViewer(), database, _setup(store, FakeLookup()), item, final_attempt=False
            )
    assert _row(db, item)["status"] == "identifying"
    # 審查 Q7：sweep 真的補排——`identifying` 那一條（卡住的時間設成一瞬間）排一次 `identify_upload`
    # （讀過的直接接對論文）；帶目標的不進 `lookup_deferred` 那一條。
    entries = [e for e in SWEEP_REGISTRY if e.table == "upload_item"]
    enqueued = Enqueued()
    sweep(
        database,
        [replace(entry, stuck_after=timedelta(microseconds=1)) for entry in entries],
        enqueued,
        lambda: 0,
        lambda _check: None,
    )
    assert enqueued.calls == [(IDENTIFY_UPLOAD.name, {"upload_item_id": item})]

    assert _match(database, _setup(store, FakeLookup()), item) is MatchOutcome.MATCHED


def test_the_status_counts_treat_a_mismatch_as_awaiting(
    db: TestDatabase, database: Database
) -> None:
    # `/me/status` 的三個數字：處理中（`identifying`）、做完還沒看過、等確認（`mismatch_confirm`）；
    # 放上去之後不算等確認。
    alice = _api_member(db)
    paper = _tracked(database, DOI)
    store = FakeObjectStore()
    waiting = target_item(database, store, alice, paper, doi="10.1/elsewhere")

    # 審查 Q7：也走真的 `GET /api/v1/me/status`（正式的 `install_api_routes`），三個數字和服務層
    # 一樣。
    app = create_app(readiness_check=lambda: True)
    install_api_routes(
        app,
        auth_routes=FakeAuth().routes(),
        paper_routes=paper_routes(database),
        library_routes=library_routes(database),
        paper_list_routes=paper_list_routes(database),
        qa_routes=build_qa_routes(database, qa_setup(replies()), max_streams=1),
    )
    client = TestClient(app, base_url=ORIGIN)

    def counts() -> tuple[int, int, int]:
        with database.transaction() as connection:
            found = count_member_upload_status(alice, connection)
        client.cookies.clear()
        response = client.get(
            "/api/v1/me/status",
            headers={"Origin": ORIGIN, "Cookie": f"{SESSION_COOKIE}={GOOD_TOKEN}"},
        )
        assert response.status_code == 200, response.text
        body = response.json()
        shown = (body["processing_uploads"], body["unseen_uploads"], body["awaiting_confirmation"])
        assert shown == (found.processing, found.unseen, found.awaiting)
        return shown

    assert counts() == (1, 0, 0)
    assert _match(database, _setup(store, FakeLookup()), waiting) is MatchOutcome.MISMATCH_CONFIRM
    assert counts() == (0, 1, 1)
    _place(alice, database, store, waiting)
    assert counts() == (0, 1, 0)


# --- 放在這一篇 ---------------------------------------------------------------------------------


def test_placing_hands_over_without_adding_to_the_quota(
    db: TestDatabase, database: Database, alice: MemberViewer
) -> None:
    # 「配額的另外幾個情境」最後一列：已用 1,526（含這一份 30，停在 `mismatch_confirm`），按「放在
    # 這一篇」→ `matched`、建 `pdf_file`；已用還是 1,526，不會變成 `over_quota`。比 ADR-0013 表上的
    # 1,490 多 36，讓多算一次會超過 1,536 的上限（Kevin 2026-12-23）。
    paper = _tracked(database, DOI)
    store = FakeObjectStore()
    item = mismatched(database, store, alice, paper, size=30 * MIB)
    counted_item(database, alice, mib=1496)
    assert _counted(database, alice) == 1526 * MIB

    decision = _place(alice, database, store, item)

    assert decision == UploadDecision(item, UploadStatus.MATCHED, UploadStatus.MISMATCH_CONFIRM)
    assert _counted(database, alice) == 1526 * MIB
    assert _pdf_files(db, alice) == [(paper, item)]
    assert _library(db, alice) == [(paper, "upload", item)]
    assert stored_key(alice, item) in store.objects
    assert _audit(db) == [
        (
            "place_upload_on_paper",
            alice.member_id,
            "upload_item",
            item,
            {"prior_status": "mismatch_confirm", "status": "matched"},
        )
    ]


def test_placing_when_the_quota_is_exactly_full_is_still_a_handover(
    db: TestDatabase, database: Database, alice: MemberViewer
) -> None:
    # 已用剛好 1,536（含這一份 30）：放在這一篇是交接，這一份不再算一次；多算一次就放不下。
    paper = _tracked(database, DOI)
    store = FakeObjectStore()
    item = mismatched(database, store, alice, paper, size=30 * MIB)
    counted_item(database, alice, mib=1506)
    assert _counted(database, alice) == 1536 * MIB

    decision = _place(alice, database, store, item)

    assert decision == UploadDecision(item, UploadStatus.MATCHED, UploadStatus.MISMATCH_CONFIRM)
    assert _counted(database, alice) == 1536 * MIB
    assert _pdf_files(db, alice) == [(paper, item)]
    assert stored_key(alice, item) in store.objects


def test_placing_on_a_paper_with_a_different_pdf_waits_for_replace(
    db: TestDatabase, database: Database, alice: MemberViewer
) -> None:
    # 新加的邊 `mismatch_confirm` → `replace_confirm`：這一份從這一刻起不算配額（等確認取代）；接著
    # 確認取代照常換掉。
    paper = _tracked(database, DOI)
    store = FakeObjectStore()
    first = _item(database, store, alice, declared=True, doi=DOI, size=1000)
    assert _match(database, _setup(store, FakeLookup()), first) is MatchOutcome.MATCHED
    item = mismatched(database, store, alice, paper, size=4000, sha="b" * 64)
    assert _counted(database, alice) == 5000

    decision = _place(alice, database, store, item)

    assert decision == UploadDecision(
        item, UploadStatus.REPLACE_CONFIRM, UploadStatus.MISMATCH_CONFIRM
    )
    assert _row(db, item)["paper"] == paper
    assert _row(db, item)["released"] is None
    assert _counted(database, alice) == 1000
    assert _pdf_files(db, alice) == [(paper, first)]
    replaced = confirm_upload_replace(alice, database, _decide(store), item)
    assert replaced.status is UploadStatus.MATCHED
    assert _pdf_files(db, alice) == [(paper, item)]
    assert stored_key(alice, first) not in store.objects


def test_placing_on_a_paper_with_the_same_pdf_is_a_duplicate(
    db: TestDatabase, database: Database, alice: MemberViewer
) -> None:
    # 新加的邊 `mismatch_confirm` → `duplicate`：放掉這一份，原本的照留。
    paper = _tracked(database, DOI)
    store = FakeObjectStore()
    first = _item(database, store, alice, declared=True, doi=DOI)
    assert _match(database, _setup(store, FakeLookup()), first) is MatchOutcome.MATCHED
    item = mismatched(database, store, alice, paper, sha="a" * 64)

    decision = _place(alice, database, store, item)

    assert decision.status is UploadStatus.DUPLICATE
    assert _row(db, item)["released"] is not None
    assert stored_key(alice, item) not in store.objects
    assert stored_key(alice, first) in store.objects
    assert _pdf_files(db, alice) == [(paper, first)]


def test_through_the_api_a_paper_id_in_the_request_is_ignored(
    db: TestDatabase, database: Database
) -> None:
    # 目標只取自批次：請求本文帶別的論文 ID（甲也看得到的另一篇）沒有用，還是放在當初那一篇。
    alice = _api_member(db)
    paper = _tracked(database, DOI)
    other = _tracked(database, "10.1/other", title=OTHER_TITLE)
    store = FakeObjectStore()
    item = mismatched(database, store, alice, paper)
    client = _api(database, store)
    client.cookies.clear()

    response = client.post(
        f"/api/v1/upload-items/{item}/place-on-paper",
        json={"paper_id": str(other), "target_paper_id": str(other)},
        headers={"Cookie": f"{SESSION_COOKIE}={GOOD_TOKEN}", "Origin": ORIGIN},
    )

    assert response.status_code == 200, response.text
    assert response.json() == {
        "id": str(item),
        "status": "matched",
        "prior_status": "mismatch_confirm",
    }
    assert _pdf_files(db, alice) == [(paper, item)]
    assert _library(db, alice) == [(paper, "upload", item)]


def test_placing_on_an_invisible_or_excluded_target_changes_nothing(
    db: TestDatabase, database: Database, alice: MemberViewer
) -> None:
    # 等「放在這一篇」的期間：那一篇被甲移出文獻庫（看不到了）、或被排除 → 固定代碼、什麼都不改，
    # 項目留在 `mismatch_confirm`（成員可以按「換一個 PDF」；轉換表沒有往手動處理的邊）。
    store = FakeObjectStore()
    hidden, _first_item, _parsed = _bobs_private_paper(database, store, alice, "10.1/mine")
    excluded = _tracked(database, DOI)
    gone = mismatched(database, store, alice, hidden)
    banned = mismatched(database, store, alice, excluded, sha="b" * 64)
    app_sql(db, "DELETE FROM library_item WHERE paper_id = %s", hidden)
    app_sql(db, "UPDATE paper SET excluded_reason = 'editorial' WHERE id = %s", excluded)
    before = _snapshot(db)

    errors = []
    for item in (gone, banned):
        with pytest.raises(UploadPaperUnavailableError) as caught:
            _place(alice, database, store, item)
        errors.append(str(caught.value))

    assert errors[0] == errors[1]
    assert _snapshot(db) == before
    assert {_row(db, gone)["status"], _row(db, banned)["status"]} == {"mismatch_confirm"}
    assert stored_key(alice, gone) in store.objects


def test_placing_another_status_changes_nothing(
    db: TestDatabase, database: Database, alice: MemberViewer
) -> None:
    # 不是 `mismatch_confirm`（還在處理、已經放上去、一般批次的手動處理）：狀態不對、什麼都不改。
    paper = _tracked(database, DOI)
    store = FakeObjectStore()
    identifying = target_item(database, store, alice, paper, doi=DOI)
    placed = mismatched(database, store, alice, paper, sha="b" * 64)
    _place(alice, database, store, placed)
    plain = _item(database, store, alice, declared=True, doi=None, title=None)
    assert _match(database, _setup(store, FakeLookup()), plain) is MatchOutcome.NEEDS_MANUAL
    before = _snapshot(db)

    for item in (identifying, placed, plain):
        with pytest.raises(UploadItemStatusChangedError):
            _place(alice, database, store, item)

    assert _snapshot(db) == before


def test_choosing_another_pdf_declines_without_undo(
    db: TestDatabase, database: Database, alice: MemberViewer
) -> None:
    # 「換一個 PDF」走 PR 3 的「不加入」：`declined`／`mismatch_confirm`、放掉這一份、配額還回來；
    # 沒有復原：之後「放在這一篇」是狀態不對。
    paper = _tracked(database, DOI)
    store = FakeObjectStore()
    item = mismatched(database, store, alice, paper, size=3000)

    (decision,) = decline_upload_items(alice, database, _decide(store), [item])

    assert decision == UploadDecision(item, UploadStatus.DECLINED, UploadStatus.MISMATCH_CONFIRM)
    assert stored_key(alice, item) not in store.objects
    assert _counted(database, alice) == 0
    with pytest.raises(UploadItemStatusChangedError):
        _place(alice, database, store, item)
    assert _pdf_files(db, alice) == []


@pytest.mark.parametrize(
    "step",
    [
        "create_pdf_file",
        "update_upload_item_outcome",
        "update_upload_item_status",
        "create_upload_library_item",
        "create_audit_event",
    ],
)
def test_a_crash_after_any_place_write_rolls_back_and_a_rerun_places_once(
    db: TestDatabase,
    database: Database,
    alice: MemberViewer,
    monkeypatch: pytest.MonkeyPatch,
    step: str,
) -> None:
    paper = _tracked(database, DOI)
    store = FakeObjectStore()
    item = mismatched(database, store, alice, paper)
    before = _snapshot(db)
    with monkeypatch.context() as patched:
        _crash_after(patched, step)
        with pytest.raises(RuntimeError, match="當掉"):
            _place(alice, database, store, item)
    assert _snapshot(db) == before

    assert _place(alice, database, store, item).status is UploadStatus.MATCHED

    assert _pdf_files(db, alice) == [(paper, item)]
    assert _library(db, alice) == [(paper, "upload", item)]
    assert [row[0] for row in _audit(db)] == ["place_upload_on_paper"]


def test_a_duplicate_release_that_failed_is_redone_by_the_next_click(
    db: TestDatabase, database: Database, alice: MemberViewer, monkeypatch: pytest.MonkeyPatch
) -> None:
    paper = _tracked(database, DOI)
    store = FakeObjectStore()
    first = _item(database, store, alice, declared=True, doi=DOI)
    assert _match(database, _setup(store, FakeLookup()), first) is MatchOutcome.MATCHED
    item = mismatched(database, store, alice, paper, sha="a" * 64)
    real = vars(upload_service)["release_stored_pdf"]
    failures = [RuntimeError("物件儲存暫時出錯")]

    def flaky(*args: Any, **kwargs: Any) -> Any:
        if failures:
            raise failures.pop()
        return real(*args, **kwargs)

    monkeypatch.setattr(upload_service, "release_stored_pdf", flaky)

    with capture_logs() as logs:
        assert _place(alice, database, store, item).status is UploadStatus.DUPLICATE
    assert stored_key(alice, item) in store.objects
    assert [log["error_type"] for log in logs if log["log_level"] == "warning"] == ["RuntimeError"]

    with pytest.raises(UploadItemStatusChangedError):
        _place(alice, database, store, item)
    assert stored_key(alice, item) not in store.objects
    assert stored_key(alice, first) in store.objects


def test_two_tabs_placing_at_once_place_once(
    db: TestDatabase, database: Database, alice: MemberViewer, monkeypatch: pytest.MonkeyPatch
) -> None:
    paper = _tracked(database, DOI)
    store = FakeObjectStore()
    item = mismatched(database, store, alice, paper)
    setup = _decide(store)
    results, errors, worker = _while_holding_the_quota_lock(
        monkeypatch,
        db,
        alice,
        "find_upload_target",
        lambda: place_upload_on_paper(alice, database, setup, item),
    )

    first = place_upload_on_paper(alice, database, setup, item)
    worker.join(timeout=60)

    assert not worker.is_alive()
    assert first.status is UploadStatus.MATCHED
    assert results == []
    assert [type(error) for error in errors] == [UploadItemStatusChangedError]
    assert _pdf_files(db, alice) == [(paper, item)]
    assert _library(db, alice) == [(paper, "upload", item)]
    assert [row[0] for row in _audit(db)] == ["place_upload_on_paper"]


def test_target_uploads_log_and_audit_nothing_identifying(
    db: TestDatabase, database: Database, alice: MemberViewer
) -> None:
    paper = _tracked(database, DOI)
    other = _tracked(database, "10.1/other", title=OTHER_TITLE)
    store = FakeObjectStore()

    with capture_logs() as logs:
        target_batch(database, alice, paper)
        item = mismatched(database, store, alice, paper)
        _place(alice, database, store, item)
        with pytest.raises(UploadItemStatusChangedError):
            _place(alice, database, store, item)
        with pytest.raises(UploadTargetNotFoundError):
            target_batch(database, alice, uuid.uuid7())
        # 審查 Q6：工作直接放上去（DOI 相符）的那條路也看。
        direct = target_item(database, store, alice, other, doi="10.1/other", sha="d" * 64)
        assert _match(database, _setup(store, FakeLookup()), direct) is MatchOutcome.MATCHED

    names = app_sql(db, "SELECT original_filename FROM upload_item")
    assert len(names) == 2
    assert all(FILENAME_CANARY in name for (name,) in names)
    # 標題、DOI 也真的在資料裡（審查 Q6：先證明金絲雀在）。
    assert app_sql(
        db, "SELECT title FROM paper WHERE id IN (%s, %s) ORDER BY title", paper, other
    ) == [
        (OTHER_TITLE,),
        (TITLE,),
    ]
    assert app_sql(db, "SELECT doi FROM upload_item ORDER BY doi") == [
        ("10.1/elsewhere",),
        ("10.1/other",),
    ]
    events = [log["event"] for log in logs]
    assert "放在這一篇" in events
    audit = str(app_sql(db, "SELECT * FROM audit_event"))
    assert "place_upload_on_paper" in audit
    for secret in (TITLE, OTHER_TITLE, DOI, "10.1/elsewhere", "10.1/other", FILENAME_CANARY):
        assert secret not in str(logs), secret
        assert secret not in audit, secret
    for secret in (str(paper), str(other)):
        assert secret not in str(logs), secret
        assert secret not in audit, secret


# --- 遷移之外的資料庫規則 -----------------------------------------------------------------------


def test_the_database_refuses_a_target_on_an_undeclared_batch_or_a_changed_target(
    db: TestDatabase, database: Database, alice: MemberViewer
) -> None:
    # 程式之外的最後一道：沒勾聲明的批次不能有目標（CHECK）、建好之後目標不能改（觸發器）。
    paper = _tracked(database, DOI)
    other = _tracked(database, "10.1/other", title=OTHER_TITLE)
    made = target_batch(database, alice, paper)

    with pytest.raises(psycopg.errors.CheckViolation):
        app_sql(
            db,
            "INSERT INTO upload_batch (owner_id, declared, share_out_of_scope, target_paper_id)"
            " VALUES (%s, false, false, %s)",
            alice.member_id,
            paper,
        )
    for value in (other, None):
        with pytest.raises(psycopg.errors.CheckViolation):
            app_sql(db, "UPDATE upload_batch SET target_paper_id = %s WHERE id = %s", value, made)
    assert app_sql(db, "SELECT target_paper_id FROM upload_batch WHERE id = %s", made) == [(paper,)]


# --- 審查後補的（PR 4 審查 Q10、Q11）------------------------------------------------------------


@pytest.mark.parametrize("library", ["add", "remove", "restore"])
@pytest.mark.parametrize("path", ["place", "match"])
def test_library_changes_on_the_target_during_place_or_match_do_not_wait(
    db: TestDatabase,
    database: Database,
    alice: MemberViewer,
    monkeypatch: pytest.MonkeyPatch,
    path: str,
    library: str,
) -> None:
    # 審查 Q10：「放在這一篇」與帶目標的對論文鎖住目標（`FOR NO KEY UPDATE`）、還拿著配額鎖與項目的
    # 時候，同一位成員在論文頁加入、移出、復原同一篇都不用等（等滿 30 秒就失敗），兩邊都做完；最後
    # 放上去、這一篇在文獻庫裡。
    paper = _tracked(database, DOI)
    store = FakeObjectStore()
    if path == "place":
        item = mismatched(database, store, alice, paper)
    else:
        item = target_item(database, store, alice, paper, doi=DOI)
    if library in ("remove", "restore"):
        assert add_library_item(alice, database, paper) is not None
    if library == "restore":
        assert remove_library_item(alice, database, paper) is not None
    action = {
        "add": lambda: add_library_item(alice, database, paper),
        "remove": lambda: remove_library_item(alice, database, paper),
        "restore": lambda: restore_library_item(alice, database, paper),
    }[library]
    done = _while_matching_holds_the_paper(monkeypatch, action)

    if path == "place":
        assert _place(alice, database, store, item).status is UploadStatus.MATCHED
    else:
        assert _match(database, _setup(store, FakeLookup()), item) is MatchOutcome.MATCHED

    assert len(done) == 1
    assert done[0] is not None
    assert _pdf_files(db, alice) == [(paper, item)]
    assert [row[0] for row in _library(db, alice)] == [paper]


@pytest.mark.parametrize("outcome", ["mismatch", "over_quota", "excluded"])
def test_a_crash_after_the_target_match_writes_rolls_back_and_a_rerun_writes_once(
    db: TestDatabase,
    database: Database,
    alice: MemberViewer,
    monkeypatch: pytest.MonkeyPatch,
    outcome: str,
) -> None:
    # 審查 Q11：帶目標的對論文改狀態那一步寫完就當掉（不是最後一次重試）：整個交易退回、項目留在
    # `identifying`、沒有放掉；重跑一次結果一樣、只寫一次——內容不符只算一次配額，超過配額放掉一次，
    # 目標被排除記一次原因。
    paper = _tracked(database, DOI)
    store = FakeObjectStore()
    size = 10 * MIB if outcome == "over_quota" else 3000
    item = target_item(database, store, alice, paper, doi="10.1/elsewhere", size=size)
    if outcome == "over_quota":
        counted_item(database, alice, mib=1531)
    if outcome == "excluded":
        app_sql(db, "UPDATE paper SET excluded_reason = 'editorial' WHERE id = %s", paper)
    counted_before = _counted(database, alice)
    before = _snapshot(db)
    with monkeypatch.context() as patched:
        _crash_after(patched, "update_upload_item_status")
        with pytest.raises(RuntimeError, match="當掉"):
            match_upload(
                SystemViewer(), database, _setup(store, FakeLookup()), item, final_attempt=False
            )
    assert _snapshot(db) == before
    assert _row(db, item)["status"] == "identifying"
    assert stored_key(alice, item) in store.objects

    expected = {
        "mismatch": MatchOutcome.MISMATCH_CONFIRM,
        "over_quota": MatchOutcome.OVER_QUOTA,
        "excluded": MatchOutcome.NEEDS_MANUAL,
    }[outcome]
    assert _match(database, _setup(store, FakeLookup()), item) is expected

    row = _row(db, item)
    if outcome == "mismatch":
        assert row["status"] == "mismatch_confirm"
        assert _counted(database, alice) == counted_before + 3000
    elif outcome == "over_quota":
        assert row["released"] is not None
        assert stored_key(alice, item) not in store.objects
        assert store.deletes.count(stored_key(alice, item)) == 1
        assert _counted(database, alice) == counted_before
    else:
        assert (row["status"], row["reason"]) == ("needs_manual", "non_research")
    assert _pdf_files(db, alice) == []
