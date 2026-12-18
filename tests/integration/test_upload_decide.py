"""成員對上傳項目的決定（Story 6.5a、ADR-0013「2026-12-18 補」）對真的 PostgreSQL、假的物件儲存：

- 是這一篇：用上傳者的身分重算候選，是同一篇才接上（`matched`／`duplicate`／`over_quota`）；別人的
  私人論文、不是現在的候選都是同一個錯、什麼都不改。
- 不是：`needs_manual`（`not_found`）；這一刻檢查配額，放不進的 `over_quota`、交易後放掉。
- 存手填書目：一律新建 `origin=manual`、不在範圍、只有本人看得到的論文；DOI 不進 `external_id`、
  別人上傳同一個 DOI 對不到它；交接不加用量（1,490 還是 1,490）；勾了分享也不分享；不排 AI；
  `radar backup --shared-only` 擋下；別人讀不到本人在上面的修正分類紀錄（決定 4）。
- 不加入：四種狀態改成 `declined`、放掉 PDF、刪暫存檔；別人的、不存在的、狀態不對的安靜略過；
  重送一次補做交易後的步驟。
- 重試：PDF 還在才改回 `identifying` 並排入辨認；不在就固定代碼、狀態不改；再失敗時保留期重新起算。
- 每一個寫入點之後當掉：整個交易退回、重做結果一樣；兩個分頁同時按、和收檔／文獻庫同時做：不互等、
  只做一次。稽核事件與日誌不帶檔名、標題、DOI。

論文、DOI、標題都是測試自己編的。
"""

import json
import threading
import time
import uuid
from collections.abc import Callable, Mapping, Sequence
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient
from structlog.testing import capture_logs

from radar.adapters.fake import FakeObjectStore
from radar.domain.backup import BackupMode, SharedOnlyBackupRefusedError
from radar.domain.jobs import IDENTIFY_UPLOAD
from radar.domain.judgments import ActorRole, classification_fix
from radar.domain.library import AddedVia
from radar.domain.sweep import SWEEP_REGISTRY
from radar.domain.taxonomy import TaxonomyField
from radar.domain.uploads import (
    MIB,
    ManualEntry,
    PdfHead,
    QuotaUsage,
    UploadsConfig,
    UploadStatus,
    upload_owner_lock_key,
)
from radar.domain.viewer import MemberViewer, SystemViewer
from radar.entrypoints.api.app import REQUEST_ID_HEADER, create_app
from radar.entrypoints.api.auth import SESSION_COOKIE
from radar.entrypoints.api.uploads import build_upload_routes, install_upload_routes
from radar.repo.db import Database
from radar.repo.judgments import create_judgment_event, list_classification_fix_events
from radar.repo.library import create_library_item
from radar.repo.uploads import count_upload_quota, update_upload_item_reading
from radar.services import uploads as upload_service
from radar.services.library import add_library_item, remove_library_item, restore_library_item
from radar.services.members import set_member_admin
from radar.services.sweep import sweep
from radar.services.uploads import (
    IdentifySetup,
    MatchOutcome,
    UploadCandidateChangedError,
    UploadDecision,
    UploadFileGoneError,
    UploadItemNotFoundError,
    UploadItemStatusChangedError,
    UploadReceiveSetup,
    change_upload_item_status,
    confirm_upload_candidate,
    decline_upload_items,
    identify_upload,
    reject_upload_candidate,
    release_stored_pdf,
    retry_upload_item,
    save_upload_manual_entry,
)
from tests.backup_support import Seeded
from tests.database import TestDatabase, create_database, drop_database, migrate
from tests.integration.test_backup_service import FakeDump, _backup, seeded, source
from tests.integration.test_classification_fix_api import OTHER_PICK, OWNER_EMAIL, Api
from tests.integration.test_effective_views import insert_classification
from tests.integration.test_upload_match import (
    TITLE,
    FakeLookup,
    _bobs_private_paper,
    _item,
    _library,
    _match,
    _paper_count,
    _pdf_files,
    _row,
    _sees,
    _setup,
    _tracked,
    _waiting_for_advisory,
    _while_matching_holds_the_paper,
)
from tests.integration.upload_support import (
    CONFIG,
    PREFIX,
    Chunks,
    Enqueued,
    app_sql,
    batch,
    counted_item,
    new_member,
    pdf_bytes,
    receive,
    setup_for,
    stored_key,
    tmp_key,
)
from tests.llm_support import create_paper
from tests.unit.test_api_auth import GOOD_TOKEN, MEMBER_ID, ORIGIN, FakeAuth

__all__ = ["seeded", "source"]

JOURNALS = frozenset({"MIS Quarterly"})
MANUAL = ManualEntry(
    title="Fake Manual Entry About Lab Notebooks",
    authors=("Tester, One",),
    year=2024,
    venue="Fake Proceedings Of Tests",
    doi="10.9999/manual-canary-41",
)
FILENAME_CANARY = "canary-filename-5c1e"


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


def _decide(
    store: FakeObjectStore, enqueue: Enqueued | None = None, config: UploadsConfig = CONFIG
) -> UploadReceiveSetup:
    return UploadReceiveSetup(
        config=config,
        object_store=lambda: store,
        enqueue=Enqueued() if enqueue is None else enqueue,
        prefix=PREFIX,
        journal_names=JOURNALS,
    )


def _to_confirm(
    database: Database,
    store: FakeObjectStore,
    owner: MemberViewer,
    *,
    declared: bool,
    size: int = 1000,
    sha: str = "a" * 64,
    title: str = TITLE,
) -> uuid.UUID:
    item = _item(
        database, store, owner, declared=declared, doi=None, title=title, size=size, sha=sha
    )
    assert _match(database, _setup(store, FakeLookup()), item) is MatchOutcome.NEEDS_CONFIRM
    return item


def _to_manual(
    database: Database,
    store: FakeObjectStore,
    owner: MemberViewer,
    *,
    declared: bool,
    size: int = 1000,
    share: bool = False,
    doi: str | None = None,
) -> uuid.UUID:
    item = _item(
        database, store, owner, declared=declared, doi=doi, title=None, size=size, share=share
    )
    assert _match(database, _setup(store, FakeLookup()), item) is MatchOutcome.NEEDS_MANUAL
    return item


def _to_status(
    database: Database, store: FakeObjectStore, owner: MemberViewer, status: UploadStatus, **kw: Any
) -> uuid.UUID:
    """`identifying` 直接改成 `status`（`failed`、`mismatch_confirm` 用）。"""
    item = _item(database, store, owner, doi=None, **kw)
    assert change_upload_item_status(SystemViewer(), database, item, status) is not None
    return item


def _audit(db: TestDatabase) -> list[tuple[Any, ...]]:
    return app_sql(
        db,
        "SELECT action, actor_member_id, target_type, target_id, detail FROM audit_event"
        " WHERE action NOT IN ('share_upload_paper') ORDER BY created_at, id",
    )


def _counted(database: Database, owner: MemberViewer) -> int:
    with database.transaction() as connection:
        return count_upload_quota(SystemViewer(), connection, owner_id=owner.member_id).counted


def _usage(database: Database, owner: MemberViewer) -> QuotaUsage:
    with database.transaction() as connection:
        return count_upload_quota(SystemViewer(), connection, owner_id=owner.member_id)


def _manual_papers(db: TestDatabase) -> list[tuple[Any, ...]]:
    return app_sql(
        db,
        "SELECT id, origin, title, authors, publication_year, manual_venue, manual_doi, in_scope,"
        " lab_visible FROM paper WHERE origin = 'manual' ORDER BY created_at",
    )


def _snapshot(db: TestDatabase) -> tuple[list[tuple[Any, ...]], ...]:
    """會被決定改到的每一張表（當掉之後要和之前一模一樣）。"""
    return (
        app_sql(db, "SELECT * FROM upload_item ORDER BY id"),
        app_sql(db, "SELECT id, origin, title, lab_visible FROM paper ORDER BY id"),
        app_sql(db, "SELECT * FROM pdf_file ORDER BY id"),
        app_sql(db, "SELECT * FROM library_item ORDER BY id"),
        app_sql(db, "SELECT action, target_id FROM audit_event ORDER BY id"),
        app_sql(db, "SELECT scheme, value_norm FROM external_id ORDER BY scheme, value_norm"),
    )


def _crash_after(monkeypatch: pytest.MonkeyPatch, name: str, *, on_call: int = 1) -> None:
    """`services/uploads` 裡的 `name` 第 `on_call` 次照常做完之後丟例外（模擬那一步之後當掉）；
    之前的幾次照常。"""
    real = vars(upload_service)[name]
    calls: list[None] = []

    def crashed(*args: Any, **kwargs: Any) -> Any:
        found = real(*args, **kwargs)
        calls.append(None)
        if len(calls) == on_call:
            raise RuntimeError("當掉")
        return found

    monkeypatch.setattr(upload_service, name, crashed)


# --- 是這一篇 -----------------------------------------------------------------------------------


@pytest.mark.parametrize("declared", [False, True], ids=["undeclared", "declared"])
def test_confirming_the_candidate_matches_it(
    db: TestDatabase, database: Database, alice: MemberViewer, declared: bool
) -> None:
    paper = _tracked(database, "10.1/candidate")
    store = FakeObjectStore()
    item = _to_confirm(database, store, alice, declared=declared)
    enqueue = Enqueued()

    decision = confirm_upload_candidate(
        alice, database, _decide(store, enqueue), item, paper_id=paper
    )

    assert decision == UploadDecision(item, UploadStatus.MATCHED, UploadStatus.NEEDS_CONFIRM)
    assert _row(db, item)["status"] == "matched"
    assert _row(db, item)["paper"] == paper
    via = "upload" if declared else "shared_list"
    assert _library(db, alice) == [(paper, via, item)]
    assert _pdf_files(db, alice) == ([(paper, item)] if declared else [])
    # 候選是上傳者本來就看得到的論文：不排 AI（由每週更新處理），也不排別的工作。
    assert enqueue.calls == []
    assert _audit(db) == [
        (
            "confirm_upload_candidate",
            alice.member_id,
            "upload_item",
            item,
            {"prior_status": "needs_confirm", "status": "matched"},
        )
    ]


def test_a_paper_that_is_not_the_current_candidate_is_refused(
    db: TestDatabase, database: Database, alice: MemberViewer
) -> None:
    _tracked(database, "10.1/candidate")
    other = _tracked(database, "10.1/other", title="Hidden Costs Of Algorithmic Pricing Today")
    store = FakeObjectStore()
    item = _to_confirm(database, store, alice, declared=True)
    before = _snapshot(db)

    for wrong in (other, uuid.uuid7()):
        with pytest.raises(UploadCandidateChangedError):
            confirm_upload_candidate(alice, database, _decide(store), item, paper_id=wrong)

    assert _snapshot(db) == before


def test_another_members_private_paper_is_the_same_refusal(
    db: TestDatabase, database: Database, alice: MemberViewer, bob: MemberViewer
) -> None:
    # 乙私下匯入的一篇，標題和甲的這一份一模一樣（甲看得到的話它就是候選）。甲送它的 ID：和送一個
    # 不存在的 ID 同一個錯、同一個訊息，甲的文獻庫、項目、配額都不變，乙的那篇甲還是看不到。
    store = FakeObjectStore()
    bobs, _bob_item, _first = _bobs_private_paper(database, store, bob, "10.1/bobs")
    _tracked(database, "10.1/candidate", title=f"{TITLE} Revisited")
    item = _to_confirm(database, store, alice, declared=True)
    before = _snapshot(db)

    errors = []
    for paper_id in (bobs, uuid.uuid7()):
        with pytest.raises(UploadCandidateChangedError) as caught:
            confirm_upload_candidate(alice, database, _decide(store), item, paper_id=paper_id)
        errors.append((type(caught.value), str(caught.value)))

    assert errors[0] == errors[1]
    assert _snapshot(db) == before
    assert _library(db, alice) == []
    assert not _sees(database, alice, bobs)


def test_another_members_item_is_not_found_like_a_missing_one(
    db: TestDatabase, database: Database, alice: MemberViewer, bob: MemberViewer
) -> None:
    paper = _tracked(database, "10.1/candidate")
    store = FakeObjectStore()
    confirm_item = _to_confirm(database, store, alice, declared=False)
    manual_item = _to_manual(database, store, alice, declared=False)
    failed = _to_status(database, store, alice, UploadStatus.FAILED, declared=True)
    before = _snapshot(db)
    setup = _decide(store)

    calls: list[Callable[[uuid.UUID], object]] = [
        lambda item: confirm_upload_candidate(bob, database, setup, item, paper_id=paper),
        lambda item: reject_upload_candidate(bob, database, setup, item),
        lambda item: save_upload_manual_entry(bob, database, setup, item, MANUAL),
        lambda item: retry_upload_item(bob, database, setup, item),
    ]
    for call, item in zip(calls, (confirm_item, confirm_item, manual_item, failed), strict=True):
        for target in (item, uuid.uuid7()):
            with pytest.raises(UploadItemNotFoundError):
                call(target)

    assert _snapshot(db) == before


def _api_member(db: TestDatabase) -> MemberViewer:
    """`FakeAuth` 登入的那一位（固定的成員 ID），資料庫裡先建同一個 ID 的成員。"""
    app_sql(
        db,
        "INSERT INTO member (id, display_name, is_admin) VALUES (%s, %s, false)",
        MEMBER_ID,
        "測試甲",
    )
    return MemberViewer(member_id=MEMBER_ID, is_admin=False)


def _api(database: Database, store: FakeObjectStore) -> TestClient:
    """真的 `build_upload_routes`（真的 services、真的 PostgreSQL、假的物件儲存）。"""
    app = create_app(readiness_check=lambda: True)
    install_upload_routes(app, build_upload_routes(database, _decide(store)), FakeAuth().routes())
    return TestClient(app, base_url=ORIGIN, raise_server_exceptions=False)


def _api_post(client: TestClient, path: str, body: object) -> tuple[int, str, dict[str, str]]:
    """送出、回（狀態碼, 本文, 標頭）；請求 ID 每次都不同，不比。"""
    client.cookies.clear()
    response = client.post(
        path, json=body, headers={"Cookie": f"{SESSION_COOKIE}={GOOD_TOKEN}", "Origin": ORIGIN}
    )
    headers = {k: v for k, v in response.headers.items() if k.lower() != REQUEST_ID_HEADER.lower()}
    return response.status_code, response.text, headers


def test_through_the_api_a_bad_missing_or_others_item_is_the_same_404(
    db: TestDatabase, database: Database, bob: MemberViewer
) -> None:
    # 走真的端點（審查 Q17 複查第 5 點）：甲對四個單項的決定，各送壞 UUID、不存在的項目、乙的項目
    # （每一種都停在那個決定收的狀態）：狀態碼、本文、標頭（除了請求 ID）完全一樣，什麼都沒寫。
    _api_member(db)
    paper = _tracked(database, "10.1/candidate")
    store = FakeObjectStore()
    bobs = {
        "confirm-candidate": _to_confirm(database, store, bob, declared=False),
        "manual-entry": _to_manual(database, store, bob, declared=False),
        "retry": _to_status(database, store, bob, UploadStatus.FAILED, declared=True),
    }
    bobs["reject-candidate"] = bobs["confirm-candidate"]
    bodies: dict[str, object] = {
        "confirm-candidate": {"paper_id": str(paper)},
        "reject-candidate": None,
        "manual-entry": {"title": MANUAL.title},
        "retry": None,
    }
    client = _api(database, store)
    before = _snapshot(db)

    for action, body in bodies.items():
        answers = [
            _api_post(client, f"/api/v1/upload-items/{target}/{action}", body)
            for target in ("not-a-uuid", uuid.uuid7(), bobs[action])
        ]
        assert answers[0] == answers[1] == answers[2], action
        assert answers[0][0] == 404
        assert json.loads(answers[0][1])["code"] == "not_found"
        assert answers[0][2]["cache-control"] == "no-store"

    assert _snapshot(db) == before
    assert store.deletes == []


def test_through_the_api_confirming_another_members_private_paper_is_like_a_missing_one(
    db: TestDatabase, database: Database, bob: MemberViewer
) -> None:
    # 走真的端點：甲的「是這一篇」送乙的私人論文 ID（標題和甲這一份一樣）與不存在的論文 ID，回應
    # 完全一樣（409 `upload_candidate_changed`），什麼都沒寫，甲還是看不到乙那篇。
    alice = _api_member(db)
    store = FakeObjectStore()
    bobs, _bob_item, _first = _bobs_private_paper(database, store, bob, "10.1/bobs")
    _tracked(database, "10.1/candidate", title=f"{TITLE} Revisited")
    item = _to_confirm(database, store, alice, declared=True)
    client = _api(database, store)
    before = _snapshot(db)

    answers = [
        _api_post(
            client, f"/api/v1/upload-items/{item}/confirm-candidate", {"paper_id": str(paper)}
        )
        for paper in (bobs, uuid.uuid7())
    ]

    assert answers[0] == answers[1]
    assert answers[0][0] == 409
    assert json.loads(answers[0][1])["code"] == "upload_candidate_changed"
    assert str(bobs) not in answers[0][1]
    assert _snapshot(db) == before
    assert not _sees(database, alice, bobs)


def test_confirming_an_item_in_another_status_changes_nothing(
    db: TestDatabase, database: Database, alice: MemberViewer
) -> None:
    paper = _tracked(database, "10.1/candidate")
    store = FakeObjectStore()
    item = _to_manual(database, store, alice, declared=False)
    before = _snapshot(db)

    with pytest.raises(UploadItemStatusChangedError):
        confirm_upload_candidate(alice, database, _decide(store), item, paper_id=paper)
    with pytest.raises(UploadItemStatusChangedError):
        reject_upload_candidate(alice, database, _decide(store), item)

    assert _snapshot(db) == before


def test_confirming_a_paper_already_in_the_library_with_the_same_pdf_is_a_duplicate(
    db: TestDatabase, database: Database, alice: MemberViewer
) -> None:
    paper = _tracked(database, "10.1/candidate")
    store = FakeObjectStore()
    first = _item(database, store, alice, declared=True, doi="10.1/candidate")
    assert _match(database, _setup(store, FakeLookup()), first) is MatchOutcome.MATCHED
    second = _to_confirm(database, store, alice, declared=True)

    decision = confirm_upload_candidate(alice, database, _decide(store), second, paper_id=paper)

    assert decision.status is UploadStatus.DUPLICATE
    assert _pdf_files(db, alice) == [(paper, first)]
    assert stored_key(alice, second) not in store.objects
    assert stored_key(alice, first) in store.objects


def test_confirming_over_the_quota_is_over_quota_and_released(
    db: TestDatabase, database: Database, alice: MemberViewer
) -> None:
    paper = _tracked(database, "10.1/candidate")
    store = FakeObjectStore()
    item = _to_confirm(database, store, alice, declared=True, size=10 * MIB)
    counted_item(database, alice, mib=1495)

    decision = confirm_upload_candidate(alice, database, _decide(store), item, paper_id=paper)

    assert decision.status is UploadStatus.OVER_QUOTA
    assert _row(db, item)["released"] is not None
    assert stored_key(alice, item) not in store.objects
    assert _pdf_files(db, alice) == []
    assert _library(db, alice) == []
    assert _counted(database, alice) == 1495 * MIB


def test_confirming_a_paper_with_a_different_pdf_is_replace_confirm_and_keeps_both(
    db: TestDatabase, database: Database, alice: MemberViewer
) -> None:
    # 甲已經有這一篇的 PDF（`pdf_file` 指著第一份），又上傳一份內容不同的、按「是這一篇」：等確認
    # 取代（審查 Q7）。兩份都留著、`pdf_file` 與文獻庫不變、新的那一份沒有放掉；配額：舊的算進去，
    # 新的在「還沒算的」。
    paper = _tracked(database, "10.1/candidate")
    store = FakeObjectStore()
    first = _item(database, store, alice, declared=True, doi="10.1/candidate")
    assert _match(database, _setup(store, FakeLookup()), first) is MatchOutcome.MATCHED
    second = _to_confirm(database, store, alice, declared=True, sha="b" * 64)
    library = _library(db, alice)

    decision = confirm_upload_candidate(alice, database, _decide(store), second, paper_id=paper)

    assert decision == UploadDecision(
        second, UploadStatus.REPLACE_CONFIRM, UploadStatus.NEEDS_CONFIRM
    )
    assert _row(db, second) == {
        "status": "replace_confirm",
        "paper": paper,
        "reason": None,
        "released": None,
    }
    assert stored_key(alice, first) in store.objects
    assert stored_key(alice, second) in store.objects
    assert store.deletes == []
    assert _pdf_files(db, alice) == [(paper, first)]
    assert _library(db, alice) == library
    assert _usage(database, alice) == QuotaUsage(counted=1000, pending=1000)


def test_a_candidate_excluded_before_the_paper_is_locked_is_refused(
    db: TestDatabase, database: Database, alice: MemberViewer, monkeypatch: pytest.MonkeyPatch
) -> None:
    # 重算候選之後、鎖住論文之前，每週更新剛好把那一篇排除（審查 Q1）：鎖住之後再算一次，回「候選
    # 換了」（不是 500），什麼都沒寫。
    paper = _tracked(database, "10.1/candidate")
    store = FakeObjectStore()
    item = _to_confirm(database, store, alice, declared=True)
    before = _snapshot(db)
    real = vars(upload_service)["_candidate_in"]
    found: list[object] = []

    def excluded_meanwhile(*args: Any, **kwargs: Any) -> Any:
        candidate = real(*args, **kwargs)
        if not found:
            app_sql(db, "UPDATE paper SET excluded_reason = 'editorial' WHERE id = %s", paper)
        found.append(candidate)
        return candidate

    monkeypatch.setattr(upload_service, "_candidate_in", excluded_meanwhile)

    with pytest.raises(UploadCandidateChangedError):
        confirm_upload_candidate(alice, database, _decide(store), item, paper_id=paper)

    first = found[0]
    assert getattr(first, "paper_id", None) == paper  # 第一次算到的確實是它
    assert _snapshot(db) == before
    assert _row(db, item)["status"] == "needs_confirm"


@pytest.mark.parametrize("status", [UploadStatus.NEEDS_CONFIRM, UploadStatus.NEEDS_MANUAL])
def test_a_declared_item_not_yet_stored_is_a_status_change(
    db: TestDatabase, database: Database, alice: MemberViewer, status: UploadStatus
) -> None:
    # 勾了聲明、還沒保存好的項目（照理不會停在這兩個狀態）：「是這一篇」「存手填書目」回「狀態不對」
    # （409），不是 500，什麼都沒寫（審查 Q1）。
    paper = _tracked(database, "10.1/candidate")
    store = FakeObjectStore()
    item = counted_item(database, alice, mib=1, status=status)
    with database.transaction() as connection:
        assert update_upload_item_reading(connection, item, doi=None, title=TITLE, page_count=3)
    before = _snapshot(db)
    decide: Callable[[], object] = (
        (lambda: confirm_upload_candidate(alice, database, _decide(store), item, paper_id=paper))
        if status is UploadStatus.NEEDS_CONFIRM
        else (lambda: save_upload_manual_entry(alice, database, _decide(store), item, MANUAL))
    )

    with pytest.raises(UploadItemStatusChangedError):
        decide()

    assert _snapshot(db) == before


def test_a_release_that_failed_after_confirming_is_redone_by_the_next_click(
    db: TestDatabase, database: Database, alice: MemberViewer, monkeypatch: pytest.MonkeyPatch
) -> None:
    # 交易完成、放掉保存的那一份時物件儲存出錯：這一次照樣回 `over_quota`（只記警告）；下一次點
    # （例如另一個分頁）回「狀態變了」，同時把那一份放掉。
    paper = _tracked(database, "10.1/candidate")
    store = FakeObjectStore()
    item = _to_confirm(database, store, alice, declared=True, size=10 * MIB)
    counted_item(database, alice, mib=1495)
    real = vars(upload_service)["release_stored_pdf"]
    failures = [RuntimeError("物件儲存暫時出錯")]

    def flaky(*args: Any, **kwargs: Any) -> Any:
        if failures:
            raise failures.pop()
        return real(*args, **kwargs)

    monkeypatch.setattr(upload_service, "release_stored_pdf", flaky)

    with capture_logs() as logs:
        decision = confirm_upload_candidate(alice, database, _decide(store), item, paper_id=paper)
    assert decision.status is UploadStatus.OVER_QUOTA
    assert stored_key(alice, item) in store.objects
    assert [log["error_type"] for log in logs if log["log_level"] == "warning"] == ["RuntimeError"]

    with pytest.raises(UploadItemStatusChangedError):
        confirm_upload_candidate(alice, database, _decide(store), item, paper_id=paper)
    assert stored_key(alice, item) not in store.objects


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
def test_a_crash_after_any_confirm_write_rolls_back_and_a_rerun_matches_once(
    db: TestDatabase,
    database: Database,
    alice: MemberViewer,
    monkeypatch: pytest.MonkeyPatch,
    step: str,
) -> None:
    paper = _tracked(database, "10.1/candidate")
    store = FakeObjectStore()
    item = _to_confirm(database, store, alice, declared=True)
    before = _snapshot(db)
    with monkeypatch.context() as patched:
        _crash_after(patched, step)
        with pytest.raises(RuntimeError, match="當掉"):
            confirm_upload_candidate(alice, database, _decide(store), item, paper_id=paper)
    assert _snapshot(db) == before

    decision = confirm_upload_candidate(alice, database, _decide(store), item, paper_id=paper)

    assert decision.status is UploadStatus.MATCHED
    assert _pdf_files(db, alice) == [(paper, item)]
    assert _library(db, alice) == [(paper, "upload", item)]
    assert [row[0] for row in _audit(db)] == ["confirm_upload_candidate"]


# --- 不是 ---------------------------------------------------------------------------------------


def test_rejecting_the_candidate_needs_manual_entry(
    db: TestDatabase, database: Database, alice: MemberViewer
) -> None:
    _tracked(database, "10.1/candidate")
    store = FakeObjectStore()
    item = _to_confirm(database, store, alice, declared=True, size=10 * MIB)

    decision = reject_upload_candidate(alice, database, _decide(store), item)

    assert decision == UploadDecision(item, UploadStatus.NEEDS_MANUAL, UploadStatus.NEEDS_CONFIRM)
    assert _row(db, item) == {
        "status": "needs_manual",
        "paper": None,
        "reason": "not_found",
        "released": None,
    }
    assert stored_key(alice, item) in store.objects
    assert _counted(database, alice) == 10 * MIB
    assert _library(db, alice) == []
    assert [row[0] for row in _audit(db)] == ["reject_upload_candidate"]


def test_rejecting_over_the_quota_is_over_quota_and_released(
    db: TestDatabase, database: Database, alice: MemberViewer
) -> None:
    _tracked(database, "10.1/candidate")
    store = FakeObjectStore()
    item = _to_confirm(database, store, alice, declared=True, size=10 * MIB)
    counted_item(database, alice, mib=1495)

    decision = reject_upload_candidate(alice, database, _decide(store), item)

    assert decision.status is UploadStatus.OVER_QUOTA
    assert stored_key(alice, item) not in store.objects
    assert _counted(database, alice) == 1495 * MIB


@pytest.mark.parametrize(
    "step", ["update_upload_item_outcome", "update_upload_item_status", "create_audit_event"]
)
def test_a_crash_after_any_reject_write_rolls_back(
    db: TestDatabase,
    database: Database,
    alice: MemberViewer,
    monkeypatch: pytest.MonkeyPatch,
    step: str,
) -> None:
    _tracked(database, "10.1/candidate")
    store = FakeObjectStore()
    item = _to_confirm(database, store, alice, declared=False)
    before = _snapshot(db)
    with monkeypatch.context() as patched:
        _crash_after(patched, step)
        with pytest.raises(RuntimeError, match="當掉"):
            reject_upload_candidate(alice, database, _decide(store), item)
    assert _snapshot(db) == before

    assert reject_upload_candidate(alice, database, _decide(store), item).status is (
        UploadStatus.NEEDS_MANUAL
    )
    assert [row[0] for row in _audit(db)] == ["reject_upload_candidate"]


# --- 存手填書目 ---------------------------------------------------------------------------------


@pytest.mark.parametrize("declared", [False, True], ids=["undeclared", "declared"])
def test_a_manual_entry_is_a_new_private_paper_in_the_library(
    db: TestDatabase, database: Database, alice: MemberViewer, bob: MemberViewer, declared: bool
) -> None:
    store = FakeObjectStore()
    item = _to_manual(database, store, alice, declared=declared)
    enqueue = Enqueued()
    papers_before = _paper_count(db)

    decision = save_upload_manual_entry(alice, database, _decide(store, enqueue), item, MANUAL)

    assert decision == UploadDecision(item, UploadStatus.MATCHED, UploadStatus.NEEDS_MANUAL)
    assert _paper_count(db) == papers_before + 1
    ((paper, *fields),) = _manual_papers(db)
    assert fields == [
        "manual",
        MANUAL.title,
        list(MANUAL.authors),
        2024,
        MANUAL.venue,
        MANUAL.doi,
        False,
        False,
    ]
    # 手填的 DOI 只是文字：不進識別碼表（別人用這個 DOI 查不到它）。
    assert app_sql(db, "SELECT count(*) FROM external_id WHERE paper_id = %s", paper) == [(0,)]
    assert _row(db, item)["paper"] == paper
    via = "upload" if declared else "shared_list"
    assert _library(db, alice) == [(paper, via, item)]
    assert _pdf_files(db, alice) == ([(paper, item)] if declared else [])
    assert _sees(database, alice, paper)
    assert not _sees(database, bob, paper)
    assert not _sees(database, MemberViewer(member_id=bob.member_id, is_admin=True), paper)
    # 不排 AI、不排任何工作（`plan_for` 對手填書目不做 AI）。
    assert enqueue.calls == []
    # 是誰填的（AD-6）：稽核事件的成員與目標論文。
    assert _audit(db) == [
        (
            "save_upload_manual_entry",
            alice.member_id,
            "paper",
            paper,
            {"upload_item_id": str(item), "prior_status": "needs_manual", "status": "matched"},
        )
    ]


def test_a_manual_entry_hands_over_the_quota_without_adding(
    db: TestDatabase, database: Database, alice: MemberViewer
) -> None:
    # `needs_manual` 本來就算進配額：存手填書目是交接，不再檢查、不加用量。1,480＋10＝1,490 MB 存完
    # 還是 1,490；就算之後別的項目把用量推到超過配額（1,505），交接也不會變成 `over_quota`。
    store = FakeObjectStore()
    item = _to_manual(database, store, alice, declared=True, size=10 * MIB)
    counted_item(database, alice, mib=1480)
    assert _counted(database, alice) == 1490 * MIB

    assert save_upload_manual_entry(alice, database, _decide(store), item, MANUAL).status is (
        UploadStatus.MATCHED
    )
    assert _counted(database, alice) == 1490 * MIB

    over = _to_manual(database, store, alice, declared=True, size=10 * MIB)
    counted_item(database, alice, mib=5)
    assert _counted(database, alice) == 1505 * MIB
    assert save_upload_manual_entry(alice, database, _decide(store), over, MANUAL).status is (
        UploadStatus.MATCHED
    )
    assert _counted(database, alice) == 1505 * MIB
    assert stored_key(alice, over) in store.objects


def test_a_shared_batch_does_not_share_a_manual_entry(
    db: TestDatabase, database: Database, alice: MemberViewer, bob: MemberViewer
) -> None:
    store = FakeObjectStore()
    item = _to_manual(database, store, alice, declared=False, share=True)

    save_upload_manual_entry(alice, database, _decide(store), item, MANUAL)

    ((paper, *_rest),) = _manual_papers(db)
    assert app_sql(db, "SELECT lab_visible FROM paper WHERE id = %s", paper) == [(False,)]
    assert not _sees(database, bob, paper)
    assert app_sql(db, "SELECT count(*) FROM audit_event WHERE action = 'share_upload_paper'") == [
        (0,)
    ]


def _without_ids(logs: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """日誌去掉每一次都不同的項目 ID（比對兩種情況的日誌是不是一模一樣）。"""
    return [{k: v for k, v in log.items() if k != "upload_item_id"} for log in logs]


def _side_effects(db: TestDatabase, owner: MemberViewer) -> tuple[Any, ...]:
    return (
        _paper_count(db),
        app_sql(db, "SELECT scheme, value_norm FROM external_id ORDER BY scheme, value_norm"),
        _library(db, owner),
        app_sql(db, "SELECT count(*) FROM audit_event"),
    )


def _alice_uploads_the_doi(doi: str, *, bob_filled: bool) -> str:
    """在一個全新的資料庫裡（`bob_filled` 時乙先手填 DOI `doi`）：甲上傳一份讀得出 `doi` 的 PDF、
    辨認、再存手填書目。回甲這一側的一切（辨認結果、送去外部的、項目那一列、日誌、副作用、存手填
    書目的回應與那篇論文、排入的工作、物件），甲的成員、項目、論文 ID 換成代號（兩個資料庫的 ID
    不同），才能拿兩個資料庫的結果直接比。乙的成員、項目、論文 ID 不能出現在裡面。"""
    world = create_database(with_extensions=True)
    try:
        migrate(world)
        database = Database(world.app_url, connect_timeout=5, pool_size=2)
        alice = new_member(world, "測試甲")
        bob = new_member(world, "測試乙")
        store = FakeObjectStore()
        entry = replace(MANUAL, doi=doi)
        hidden: list[str] = []
        if bob_filled:
            bob_item = _to_manual(database, store, bob, declared=False)
            save_upload_manual_entry(bob, database, _decide(store), bob_item, entry)
            ((bobs, *_rest),) = _manual_papers(world)
            hidden = [str(bob.member_id), str(bob_item), str(bobs)]
            bobs_library = _library(world, bob)

        item = _item(database, store, alice, declared=True, doi=doi, title=None)
        before = _side_effects(world, alice)
        lookup = FakeLookup()
        enqueue = Enqueued()
        with capture_logs() as logs:
            outcome = _match(database, _setup(store, lookup), item)
            identified = (_row(world, item), _side_effects(world, alice))
            decision = save_upload_manual_entry(
                alice, database, _decide(store, enqueue), item, entry
            )
        after = _side_effects(world, alice)
        # 辨認前後副作用完全一樣（論文、識別碼、甲的文獻庫、稽核事件都沒變；審查複查第 5 點補回）。
        assert identified[1] == before
        saved = _row(world, item)
        (mine,) = [row for row in _manual_papers(world) if row[0] == saved["paper"]]

        def effects(now: tuple[Any, ...]) -> tuple[object, ...]:
            # 論文數、識別碼表、稽核事件數都比「上傳之前」的差（乙那一篇只在一個資料庫裡）。
            return (
                now[0] - before[0],
                now[1] == before[1],
                now[2],
                now[3][0][0] - before[3][0][0],
            )

        seen = {
            "outcome": outcome,
            "sent": lookup.sent,
            "identified_row": identified[0],
            "identified_effects": effects(identified[1]),
            "decision": decision,
            "saved_row": {**saved, "released": saved["released"] is not None},
            "paper": mine,
            "saved_effects": effects(after),
            "enqueued": enqueue.calls,
            "objects": sorted(store.objects),
            "logs": logs,
        }
        text = json.dumps(seen, default=str, sort_keys=True, ensure_ascii=False)
        for secret in hidden:
            assert secret not in text
        if bob_filled:
            # 乙那篇甲還是看不到；兩篇各自的手填書目，DOI 一樣、不撞。
            assert not _sees(database, alice, uuid.UUID(hidden[2]))
            assert [row[6] for row in _manual_papers(world)] == [doi, doi]
            # 乙的文獻庫維持原樣（審查複查第 5 點補回）。
            assert _library(world, bob) == bobs_library
        for real, code in ((alice.member_id, "<甲>"), (item, "<項目>"), (mine[0], "<論文>")):
            text = text.replace(str(real), code)
        return text
    finally:
        drop_database(world)


def test_a_manual_doi_is_never_matched_for_another_member() -> None:
    # 同一個 DOI X（審查 Q11、Q17 複查第 5 點）：一次是乙手填過 X、一次沒有人填過，兩次都由甲上傳
    # 讀得出 X 的 PDF、再存手填書目。甲這一側的結果一模一樣：辨認都是手動處理（資料庫裡查不到，
    # 照常問外部、外部也沒有）、項目那一列、日誌、副作用、存手填書目的回應與那篇論文、排入的工作、
    # 物件；裡面沒有乙的成員、項目、論文 ID。
    assert MANUAL.doi is not None
    filled = _alice_uploads_the_doi(MANUAL.doi, bob_filled=True)
    nobody = _alice_uploads_the_doi(MANUAL.doi, bob_filled=False)

    assert filled == nobody
    seen = json.loads(filled)
    assert seen["outcome"] == MatchOutcome.NEEDS_MANUAL.value
    assert seen["sent"] == [MANUAL.doi]
    assert seen["saved_row"]["status"] == "matched"


def test_a_manual_doi_of_an_existing_paper_is_saved_like_any_other(
    db: TestDatabase, database: Database, alice: MemberViewer, bob: MemberViewer
) -> None:
    # 甲手填的 DOI 剛好是追蹤論文的、乙私下匯入那篇的、或沒有人有的（審查 Q11）：三種都照常新建一篇
    # 手填書目，回應、日誌（去掉項目 ID）一模一樣；識別碼表不變，那兩篇不進甲的文獻庫，乙那篇甲還是
    # 看不到。
    store = FakeObjectStore()
    tracked = _tracked(database, "10.1/known-tracked")
    bobs, _bob_item, _first = _bobs_private_paper(database, store, bob, "10.1/known-private")
    external = app_sql(db, "SELECT scheme, value_norm FROM external_id ORDER BY scheme, value_norm")

    def save(doi: str) -> tuple[object, ...]:
        item = _to_manual(database, store, alice, declared=False)
        with capture_logs() as logs:
            decision = save_upload_manual_entry(
                alice, database, _decide(store), item, replace(MANUAL, doi=doi)
            )
        return decision.status, decision.prior_status, _without_ids(logs)

    results = [save(doi) for doi in ("10.1/known-tracked", "10.1/known-private", "10.1/unknown")]

    assert results[0] == results[1] == results[2]
    assert results[0][0] is UploadStatus.MATCHED
    assert [row[6] for row in _manual_papers(db)] == [
        "10.1/known-tracked",
        "10.1/known-private",
        "10.1/unknown",
    ]
    assert (
        app_sql(db, "SELECT scheme, value_norm FROM external_id ORDER BY scheme, value_norm")
        == external
    )
    library = {row[0] for row in _library(db, alice)}
    assert tracked not in library
    assert bobs not in library
    assert not _sees(database, alice, bobs)


def test_a_manual_entry_is_never_another_members_title_candidate(
    db: TestDatabase, database: Database, alice: MemberViewer, bob: MemberViewer
) -> None:
    store = FakeObjectStore()
    bob_item = _to_manual(database, store, bob, declared=False)
    save_upload_manual_entry(bob, database, _decide(store), bob_item, MANUAL)

    alice_item = _item(database, store, alice, declared=False, doi=None, title=MANUAL.title)

    assert _match(database, _setup(store, FakeLookup()), alice_item) is MatchOutcome.NEEDS_MANUAL


def test_saving_a_manual_entry_in_another_status_changes_nothing(
    db: TestDatabase, database: Database, alice: MemberViewer
) -> None:
    _tracked(database, "10.1/candidate")
    store = FakeObjectStore()
    item = _to_confirm(database, store, alice, declared=False)
    before = _snapshot(db)

    with pytest.raises(UploadItemStatusChangedError):
        save_upload_manual_entry(alice, database, _decide(store), item, MANUAL)

    assert _snapshot(db) == before


@pytest.mark.parametrize(
    "step",
    [
        "create_manual",
        "create_pdf_file",
        "update_upload_item_outcome",
        "update_upload_item_status",
        "create_upload_library_item",
        "create_audit_event",
    ],
)
def test_a_crash_after_any_manual_write_rolls_back_and_a_rerun_saves_once(
    db: TestDatabase,
    database: Database,
    alice: MemberViewer,
    monkeypatch: pytest.MonkeyPatch,
    step: str,
) -> None:
    store = FakeObjectStore()
    item = _to_manual(database, store, alice, declared=True)
    before = _snapshot(db)
    with monkeypatch.context() as patched:
        _crash_after(patched, step)
        with pytest.raises(RuntimeError, match="當掉"):
            save_upload_manual_entry(alice, database, _decide(store), item, MANUAL)
    assert _snapshot(db) == before

    save_upload_manual_entry(alice, database, _decide(store), item, MANUAL)

    ((paper, *_rest),) = _manual_papers(db)
    assert _pdf_files(db, alice) == [(paper, item)]
    assert _library(db, alice) == [(paper, "upload", item)]
    assert [row[0] for row in _audit(db)] == ["save_upload_manual_entry"]


def test_others_cannot_read_classification_fixes_on_a_manual_entry(
    db: TestDatabase, database: Database
) -> None:
    # Kevin 決定 4，經成員的 API 讀（審查 Q10）：乙存了手填書目。手填書目不做 AI 分類，成員 API 不收
    # 修正（422 `request_invalid`、原因「沒有 AI 分類」、什麼都不寫；同一份本文送到一般論文寫得
    # 進去）；所以乙的修正紀錄直接寫事件（和 `test_classification_fix_private` 同一個做法），再用
    # 成員 API 讀：乙讀得到自己的；甲（就算這篇在甲的文獻庫裡、看得到它）和管理者身分的甲都讀不
    # 到，回應裡沒有乙的姓名與理由；維運身分讀得到全部。
    api = Api(database)
    other = MemberViewer(member_id=api.other_id, is_admin=False)
    store = FakeObjectStore()
    item = _to_manual(database, store, other, declared=False)
    save_upload_manual_entry(other, database, _decide(store), item, MANUAL)
    ((paper, *_rest),) = _manual_papers(db)
    # 讀歷史的 API 要有分類區塊才回（手填書目照 `plan_for` 不分類）：補一份當準備資料。
    insert_classification(db, paper, ["e_commerce"], ["experiment"])
    reason = "乙私下的理由"
    pick = {**OTHER_PICK, "reason": reason}

    # 不收的原因（審查 Q10 複查第 4 點）：回應是 `request_invalid`，日誌的原因代號是「沒有 AI 分類」
    # （ADR-0063：分類沒有成功的結果先不收；手填書目照 `plan_for` 不分類）。對照：同一份本文送到
    # 一篇有 AI 分類的一般論文，乙寫得進去。
    with capture_logs() as logs:
        refused = api.fix(paper, api.other_token, pick)
    assert refused.status_code == 422, refused.text
    assert refused.json()["code"] == "request_invalid"
    assert [(log["problem"], log["field"]) for log in logs if "problem" in log] == [
        ("no_ai_classification", "classification")
    ]
    assert app_sql(db, "SELECT count(*) FROM judgment_event") == [(0,)]
    ordinary = create_paper(database, doi="10.1/ordinary-fix", openalex_id="W9")
    insert_classification(db, ordinary, ["e_commerce"], ["experiment"])
    accepted = api.fix(ordinary, api.other_token, pick)
    assert accepted.status_code == 200, accepted.text
    assert app_sql(db, "SELECT count(*) FROM judgment_event WHERE target_id = %s", ordinary) == [
        (2,)
    ]

    at = datetime.now(UTC)
    with database.transaction() as connection:
        for field in (TaxonomyField.TOPIC, TaxonomyField.METHOD):
            create_judgment_event(
                connection,
                classification_fix(
                    member_id=other.member_id,
                    actor_role=ActorRole.MEMBER,
                    paper_id=paper,
                    field=field,
                    keys=pick[field.value],
                    reason=reason,
                ),
                created_at=at,
            )
        create_library_item(
            connection,
            SystemViewer(),
            owner_id=api.owner_id,
            paper_id=paper,
            added_via=AddedVia.MANUAL,
        )

    def names(token: str) -> list[str]:
        response = api.history(paper, token)
        assert response.status_code == 200, response.text
        if token != api.other_token:
            assert reason not in response.text
            assert "測試乙" not in response.text
        return [entry["member_name"] for entry in response.json()["history"]]

    assert names(api.other_token) == ["測試乙"]
    assert api.paper(paper, api.owner_token).status_code == 200
    assert names(api.owner_token) == []
    set_member_admin(SystemViewer(), database, email=OWNER_EMAIL)
    assert names(api.owner_token) == []
    with database.transaction() as connection:
        events = list_classification_fix_events(SystemViewer(), connection, [paper])
    assert {event.member_id for event in events} == {other.member_id}


def test_shared_only_backup_refuses_once_a_manual_entry_is_saved(
    source: TestDatabase, seeded: Seeded
) -> None:
    # 手填書目永遠是成員私下的（勾了分享也一樣）：`radar backup --shared-only` 擋下，訊息只有篇數。
    database = Database(source.app_url, connect_timeout=5, pool_size=2)
    member = new_member(source, "測試備份")
    store = FakeObjectStore()
    item = _to_manual(database, store, member, declared=False, share=True)
    save_upload_manual_entry(member, database, _decide(store), item, MANUAL)

    with pytest.raises(SharedOnlyBackupRefusedError) as caught:
        _backup(source, FakeObjectStore(), FakeDump(source), BackupMode.SHARED_ONLY)

    assert "1 篇成員私下加入的論文" in str(caught.value)
    assert MANUAL.title not in str(caught.value)


# --- 不加入 -------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "status",
    [
        UploadStatus.NEEDS_MANUAL,
        UploadStatus.FAILED,
        UploadStatus.MISMATCH_CONFIRM,
        UploadStatus.REPLACE_CONFIRM,
    ],
)
def test_declining_releases_the_pdf(
    db: TestDatabase, database: Database, alice: MemberViewer, status: UploadStatus
) -> None:
    store = FakeObjectStore()
    kept: uuid.UUID | None = None
    if status is UploadStatus.REPLACE_CONFIRM:
        _tracked(database, "10.1/replace")
        kept = _item(database, store, alice, declared=True, doi="10.1/replace")
        assert _match(database, _setup(store, FakeLookup()), kept) is MatchOutcome.MATCHED
        item = _item(database, store, alice, declared=True, doi="10.1/replace", sha="b" * 64)
        assert _match(database, _setup(store, FakeLookup()), item) is MatchOutcome.REPLACE_CONFIRM
    elif status is UploadStatus.NEEDS_MANUAL:
        item = _to_manual(database, store, alice, declared=True)
    else:
        item = _to_status(database, store, alice, status, declared=True)
    pdf_files = _pdf_files(db, alice)

    decided = decline_upload_items(alice, database, _decide(store), [item])

    assert decided == [UploadDecision(item, UploadStatus.DECLINED, status)]
    assert _row(db, item)["status"] == "declined"
    assert _row(db, item)["released"] is not None
    assert stored_key(alice, item) not in store.objects
    if kept is not None:
        # 等確認取代的那一份放掉，原本那一份（`pdf_file` 指著）留著。
        assert stored_key(alice, kept) in store.objects
    assert _pdf_files(db, alice) == pdf_files
    assert _audit(db)[-1] == (
        "decline_upload_item",
        alice.member_id,
        "upload_item",
        item,
        {"prior_status": status.value, "status": "declined"},
    )
    assert _counted(database, alice) == (1000 if kept is not None else 0)


def test_declining_skips_others_missing_and_unfit_items_silently(
    db: TestDatabase, database: Database, alice: MemberViewer, bob: MemberViewer
) -> None:
    store = FakeObjectStore()
    mine = _to_manual(database, store, alice, declared=False)
    _tracked(database, "10.1/candidate")
    waiting = _to_confirm(database, store, alice, declared=False)
    bobs = _to_manual(database, store, bob, declared=False)
    before_bob = _row(db, bobs)
    # 乙送甲自己可以不加入的兩項（`needs_manual`、`failed`）：和送兩個不存在的 ID 一模一樣（空的），
    # 甲的兩項不變、沒有稽核事件。
    alices = [mine, _to_status(database, store, alice, UploadStatus.FAILED, declared=False)]
    before_alice = [_row(db, item) for item in alices]
    assert decline_upload_items(bob, database, _decide(store), alices) == []
    assert decline_upload_items(bob, database, _decide(store), [uuid.uuid7(), uuid.uuid7()]) == []
    assert [_row(db, item) for item in alices] == before_alice
    assert _audit(db) == []

    decided = decline_upload_items(
        alice, database, _decide(store), [bobs, uuid.uuid7(), waiting, mine, mine]
    )

    assert decided == [UploadDecision(mine, UploadStatus.DECLINED, UploadStatus.NEEDS_MANUAL)]
    assert _row(db, bobs) == before_bob
    assert _row(db, waiting)["status"] == "needs_confirm"
    assert [row[3] for row in _audit(db)] == [mine]


def test_declining_an_undeclared_failed_item_deletes_its_tmp(
    db: TestDatabase, database: Database, alice: MemberViewer
) -> None:
    store = FakeObjectStore()
    item = _to_status(database, store, alice, UploadStatus.FAILED, declared=False)
    store.put(tmp_key(item), b"%PDF-1.7 tmp", content_type="application/pdf")

    decline_upload_items(alice, database, _decide(store), [item])

    assert tmp_key(item) not in store.objects
    assert app_sql(
        db, "SELECT tmp_deleted_at IS NOT NULL FROM upload_item WHERE id = %s", item
    ) == [(True,)]
    assert store.deletes == []


def test_declining_again_redoes_what_failed_after_the_transaction(
    db: TestDatabase, database: Database, alice: MemberViewer
) -> None:
    # 交易完成之後放掉保存的那一份、刪暫存檔都出錯（只記警告）：同一份請求再送一次（例如關掉頁面時
    # 又送了一次）回空的、不再寫稽核事件，但補做那兩步。
    store = FakeObjectStore()
    declared = _to_manual(database, store, alice, declared=True)
    undeclared = _to_status(database, store, alice, UploadStatus.FAILED, declared=False)
    store.put(tmp_key(undeclared), b"%PDF-1.7 tmp", content_type="application/pdf")

    class Broken(FakeObjectStore):
        def delete(self, key: str) -> None:
            raise RuntimeError("物件儲存暫時出錯")

        def discard_tmp(self, key: str) -> None:
            raise RuntimeError("物件儲存暫時出錯")

    broken = Broken(objects=store.objects)
    with capture_logs() as logs:
        first = decline_upload_items(alice, database, _decide(broken), [declared, undeclared])
    assert len(first) == 2
    assert stored_key(alice, declared) in store.objects
    assert tmp_key(undeclared) in store.objects
    assert sum(1 for log in logs if log["log_level"] == "warning") == 2

    assert decline_upload_items(alice, database, _decide(store), [declared, undeclared]) == []

    assert stored_key(alice, declared) not in store.objects
    assert tmp_key(undeclared) not in store.objects
    assert [row[0] for row in _audit(db)] == ["decline_upload_item"] * 2


def test_a_deleted_tmp_whose_time_was_not_recorded_is_recorded_by_the_next_decline(
    db: TestDatabase, database: Database, alice: MemberViewer, monkeypatch: pytest.MonkeyPatch
) -> None:
    # 暫存檔已經刪掉、寫刪除時間那一步失敗（寫完就當掉，交易退回；複查第 8 點）：這一次照常回這一
    # 項、記一筆警告；同一份請求再送一次補記刪除時間，回空的、稽核事件還是一筆。
    store = FakeObjectStore()
    item = _to_status(database, store, alice, UploadStatus.FAILED, declared=False)
    store.put(tmp_key(item), b"%PDF-1.7 tmp", content_type="application/pdf")

    with monkeypatch.context() as patched:
        _crash_after(patched, "update_upload_item_tmp_deleted")
        with capture_logs() as logs:
            first = decline_upload_items(alice, database, _decide(store), [item])

    assert first == [UploadDecision(item, UploadStatus.DECLINED, UploadStatus.FAILED)]
    assert tmp_key(item) not in store.objects
    assert app_sql(db, "SELECT tmp_deleted_at FROM upload_item WHERE id = %s", item) == [(None,)]
    warnings = [log for log in logs if log["log_level"] == "warning"]
    assert [(log["upload_item_id"], log["error_type"]) for log in warnings] == [
        (str(item), "RuntimeError")
    ]

    assert decline_upload_items(alice, database, _decide(store), [item]) == []

    assert app_sql(
        db, "SELECT tmp_deleted_at IS NOT NULL FROM upload_item WHERE id = %s", item
    ) == [(True,)]
    assert _row(db, item)["status"] == "declined"
    assert [row[0] for row in _audit(db)] == ["decline_upload_item"]


def test_declining_when_the_object_store_cannot_be_opened_still_answers(
    db: TestDatabase, database: Database, alice: MemberViewer
) -> None:
    # 交易完成之後連物件儲存都拿不到（取得那一步就丟例外，審查 Q3）：照樣回這一次改掉的兩項，每一項
    # 只記一筆帶錯誤類別的警告、接著做下一項；同一份請求再送一次補刪、補記時間，不再寫稽核事件。
    store = FakeObjectStore()
    items = [
        _to_status(database, store, alice, UploadStatus.FAILED, declared=False) for _ in range(2)
    ]
    for item in items:
        store.put(tmp_key(item), b"%PDF-1.7 tmp", content_type="application/pdf")

    def unreachable() -> FakeObjectStore:
        raise RuntimeError("物件儲存連不上")

    broken = UploadReceiveSetup(
        config=CONFIG, object_store=unreachable, enqueue=Enqueued(), prefix=PREFIX
    )
    with capture_logs() as logs:
        first = decline_upload_items(alice, database, broken, items)

    assert {decision.id for decision in first} == set(items)
    warnings = [log for log in logs if log["log_level"] == "warning"]
    assert [(log["upload_item_id"], log["error_type"]) for log in warnings] == sorted(
        (str(item), "RuntimeError") for item in items
    )
    assert all(tmp_key(item) in store.objects for item in items)

    assert decline_upload_items(alice, database, _decide(store), items) == []

    assert all(tmp_key(item) not in store.objects for item in items)
    assert app_sql(db, "SELECT count(*) FROM upload_item WHERE tmp_deleted_at IS NOT NULL") == [
        (2,)
    ]
    assert [row[0] for row in _audit(db)] == ["decline_upload_item"] * 2


def test_a_release_never_deletes_an_object_a_pdf_file_still_points_to(
    db: TestDatabase, database: Database, alice: MemberViewer
) -> None:
    # 決定之後放掉 PDF 用的是同一個 `release_stored_pdf`（審查 Q16）：要放掉的物件鍵還有 `pdf_file`
    # 指著（這一項已經接上論文）時不刪。這一項自己已經放掉了（`matched` 是終點、`released_at` 有
    # 值），所以保住物件的只有 `pdf_file` 的引用這一道（複查第 6 點：單獨拿掉這一道會紅）。
    paper = _tracked(database, "10.1/kept")
    store = FakeObjectStore()
    item = _item(database, store, alice, declared=True, doi="10.1/kept")
    assert _match(database, _setup(store, FakeLookup()), item) is MatchOutcome.MATCHED
    assert _pdf_files(db, alice) == [(paper, item)]
    assert _row(db, item)["released"] is not None

    released = release_stored_pdf(
        database, store, prefix=PREFIX, owner_id=alice.member_id, object_id=item
    )

    assert released is False
    assert stored_key(alice, item) in store.objects
    assert store.deletes == []


@pytest.mark.parametrize("step", ["update_upload_item_status", "create_audit_event"])
def test_a_crash_after_any_decline_write_rolls_back_the_whole_list(
    db: TestDatabase,
    database: Database,
    alice: MemberViewer,
    monkeypatch: pytest.MonkeyPatch,
    step: str,
) -> None:
    # 第二項寫完那一步才當掉：第一項已經寫好的也要一起退回（一個交易，不是一項一個）。
    store = FakeObjectStore()
    items = [_to_manual(database, store, alice, declared=True) for _ in range(2)]
    before = _snapshot(db)
    objects = dict(store.objects)
    with monkeypatch.context() as patched:
        _crash_after(patched, step, on_call=2)
        with pytest.raises(RuntimeError, match="當掉"):
            decline_upload_items(alice, database, _decide(store), items)
    assert _snapshot(db) == before
    assert store.objects == objects

    assert len(decline_upload_items(alice, database, _decide(store), items)) == 2
    assert all(stored_key(alice, item) not in store.objects for item in items)


# --- 重試 ---------------------------------------------------------------------------------------


@pytest.mark.parametrize("declared", [False, True], ids=["undeclared", "declared"])
def test_retrying_a_failed_item_identifies_it_again(
    db: TestDatabase, database: Database, alice: MemberViewer, declared: bool
) -> None:
    store = FakeObjectStore()
    item = _to_status(database, store, alice, UploadStatus.FAILED, declared=declared, read=False)
    if not declared:
        store.put(tmp_key(item), b"%PDF-1.7 tmp", content_type="application/pdf")
    enqueue = Enqueued()

    decision = retry_upload_item(alice, database, _decide(store, enqueue), item)

    assert decision == UploadDecision(item, UploadStatus.IDENTIFYING, UploadStatus.FAILED)
    assert _row(db, item)["status"] == "identifying"
    assert enqueue.calls == [(IDENTIFY_UPLOAD.name, {"upload_item_id": item})]
    assert [row[0] for row in _audit(db)] == ["retry_upload_item"]
    # 沒勾聲明的：看暫存檔實際在不在（不只看紀錄）。
    assert store.tmp_checks == ([] if declared else [tmp_key(item)])


def test_a_retried_undeclared_item_is_read_again_by_the_identify_job(
    db: TestDatabase, database: Database, alice: MemberViewer
) -> None:
    # 重試之後真的辨認得下去：辨認工作讀還在的暫存檔、存下頁數，讀完照規則刪掉暫存檔。
    store = FakeObjectStore()
    item = _to_status(database, store, alice, UploadStatus.FAILED, declared=False, read=False)
    store.put(tmp_key(item), b"%PDF-1.7 tmp", content_type="application/pdf")
    retry_upload_item(alice, database, _decide(store), item)
    read: list[str] = []

    def read_head(_store: Any, key: str) -> PdfHead:
        read.append(key)
        return PdfHead(doi=None, title=TITLE, page_count=3)

    identify = IdentifySetup(config=CONFIG, object_store=store, read_head=read_head, prefix=PREFIX)
    identify_upload(SystemViewer(), database, identify, item)

    assert read == [tmp_key(item)]
    assert app_sql(db, "SELECT status, page_count FROM upload_item WHERE id = %s", item) == [
        ("identifying", 3)
    ]
    assert tmp_key(item) not in store.objects


@pytest.mark.parametrize("gone", ["tmp_missing", "tmp_recorded_deleted", "declared_not_stored"])
def test_retrying_without_the_pdf_changes_nothing(
    db: TestDatabase, database: Database, alice: MemberViewer, gone: str
) -> None:
    store = FakeObjectStore()
    if gone == "declared_not_stored":
        # 勾了聲明、還沒保存好：直接建一個停在 `failed` 的（`_item` 勾了聲明的一定先保存好）。
        item = counted_item(database, alice, mib=1)
    else:
        item = _to_status(database, store, alice, UploadStatus.FAILED, declared=False, read=False)
    if gone == "tmp_recorded_deleted":
        store.put(tmp_key(item), b"%PDF-1.7 tmp", content_type="application/pdf")
        app_sql(db, "UPDATE upload_item SET tmp_deleted_at = now() WHERE id = %s", item)
    enqueue = Enqueued()
    before = _snapshot(db)

    with pytest.raises(UploadFileGoneError):
        retry_upload_item(alice, database, _decide(store, enqueue), item)

    assert _snapshot(db) == before
    assert enqueue.calls == []


def test_a_tmp_recorded_deleted_after_the_first_check_changes_nothing(
    db: TestDatabase, database: Database, alice: MemberViewer, monkeypatch: pytest.MonkeyPatch
) -> None:
    # 第一次看（交易外）暫存檔還在；鎖住之前被清掉、記了刪除時間（審查 Q2）：鎖住之後重讀紀錄，回
    # 「檔案不在」、狀態不改、沒有稽核事件、沒排工作。
    store = FakeObjectStore()
    item = _to_status(database, store, alice, UploadStatus.FAILED, declared=False, read=False)
    store.put(tmp_key(item), b"%PDF-1.7 tmp", content_type="application/pdf")
    real = vars(upload_service)["_file_still_there"]

    def cleaned_meanwhile(*args: Any, **kwargs: Any) -> Any:
        there = real(*args, **kwargs)
        store.discard_tmp(tmp_key(item))
        app_sql(db, "UPDATE upload_item SET tmp_deleted_at = now() WHERE id = %s", item)
        return there

    monkeypatch.setattr(upload_service, "_file_still_there", cleaned_meanwhile)
    enqueue = Enqueued()

    with pytest.raises(UploadFileGoneError):
        retry_upload_item(alice, database, _decide(store, enqueue), item)

    assert store.tmp_checks == [tmp_key(item)]
    assert _row(db, item)["status"] == "failed"
    assert _audit(db) == []
    assert enqueue.calls == []


def test_retrying_another_status_changes_nothing(
    db: TestDatabase, database: Database, alice: MemberViewer
) -> None:
    store = FakeObjectStore()
    item = _to_manual(database, store, alice, declared=True)
    before = _snapshot(db)

    with pytest.raises(UploadItemStatusChangedError):
        retry_upload_item(alice, database, _decide(store), item)

    assert _snapshot(db) == before


def test_a_retry_whose_enqueue_fails_stays_identifying_for_the_sweep(
    db: TestDatabase, database: Database, alice: MemberViewer
) -> None:
    store = FakeObjectStore()
    item = _to_status(database, store, alice, UploadStatus.FAILED, declared=True, read=False)
    usage = _usage(database, alice)
    assert usage == QuotaUsage(counted=1000, pending=0)

    def broken(*_args: object) -> bool:
        raise RuntimeError("佇列暫時連不上")

    setup = UploadReceiveSetup(
        config=CONFIG, object_store=lambda: store, enqueue=broken, prefix=PREFIX
    )
    with capture_logs() as logs:
        decision = retry_upload_item(alice, database, setup, item)

    assert decision.status is UploadStatus.IDENTIFYING
    assert _row(db, item)["status"] == "identifying"
    assert [log["error_type"] for log in logs if log["log_level"] == "warning"] == ["RuntimeError"]

    # sweep 真的補排：`identifying` 那一條（卡住的時間設成一瞬間）排一次 `identify_upload`。配額只算
    # 一次：從「已經算的」移到「還沒算的」，合計不變，補排也不變。
    (entry,) = [
        e for e in SWEEP_REGISTRY if e.table == "upload_item" and e.start_status == "identifying"
    ]
    enqueued = Enqueued()
    sweep(
        database,
        [replace(entry, stuck_after=timedelta(microseconds=1))],
        enqueued,
        lambda: 0,
        lambda _check: None,
    )
    assert enqueued.calls == [(IDENTIFY_UPLOAD.name, {"upload_item_id": item})]
    assert _usage(database, alice) == QuotaUsage(counted=0, pending=1000)


def test_failing_again_after_a_retry_restarts_the_retention(
    db: TestDatabase, database: Database, alice: MemberViewer
) -> None:
    store = FakeObjectStore()
    item = _to_status(database, store, alice, UploadStatus.FAILED, declared=True, read=False)
    ((first,),) = app_sql(db, "SELECT retention_started_at FROM upload_item WHERE id = %s", item)

    retry_upload_item(alice, database, _decide(store), item)
    assert change_upload_item_status(SystemViewer(), database, item, UploadStatus.FAILED)

    ((again,),) = app_sql(db, "SELECT retention_started_at FROM upload_item WHERE id = %s", item)
    assert again > first


@pytest.mark.parametrize("step", ["update_upload_item_status", "create_audit_event"])
def test_a_crash_after_any_retry_write_rolls_back(
    db: TestDatabase,
    database: Database,
    alice: MemberViewer,
    monkeypatch: pytest.MonkeyPatch,
    step: str,
) -> None:
    store = FakeObjectStore()
    item = _to_status(database, store, alice, UploadStatus.FAILED, declared=True, read=False)
    enqueue = Enqueued()
    before = _snapshot(db)
    with monkeypatch.context() as patched:
        _crash_after(patched, step)
        with pytest.raises(RuntimeError, match="當掉"):
            retry_upload_item(alice, database, _decide(store, enqueue), item)
    assert _snapshot(db) == before
    assert enqueue.calls == []

    assert retry_upload_item(alice, database, _decide(store, enqueue), item).status is (
        UploadStatus.IDENTIFYING
    )
    assert len(enqueue.calls) == 1


# --- 兩個分頁同時按、和其他寫入同時做 -------------------------------------------------------------


def _while_holding_the_quota_lock(
    monkeypatch: pytest.MonkeyPatch,
    db: TestDatabase,
    owner: MemberViewer,
    hook_name: str,
    action: Callable[[], object],
) -> tuple[list[object], list[BaseException], threading.Thread]:
    """第一個決定拿著配額鎖、走到 `hook_name` 那一步時，在另一條執行緒跑 `action`，等到它確實卡在
    同一把配額鎖上（看 `pg_locks`，不猜時間）才讓第一個做完。回（結果、例外、那條執行緒）。"""
    key = upload_owner_lock_key(owner.member_id)
    results: list[object] = []
    errors: list[BaseException] = []

    def run() -> None:
        try:
            results.append(action())
        except BaseException as exc:
            errors.append(exc)

    worker = threading.Thread(target=run)
    real = vars(upload_service)[hook_name]

    def hooked(*args: Any, **kwargs: Any) -> Any:
        found = real(*args, **kwargs)
        if not worker.is_alive() and not results and not errors:
            worker.start()
            deadline = time.monotonic() + 30
            while not _waiting_for_advisory(db, key):
                assert time.monotonic() < deadline, "另一個請求沒有在等配額鎖"
                time.sleep(0.01)
        return found

    monkeypatch.setattr(upload_service, hook_name, hooked)
    return results, errors, worker


def test_two_tabs_confirming_at_once_match_once(
    db: TestDatabase, database: Database, alice: MemberViewer, monkeypatch: pytest.MonkeyPatch
) -> None:
    paper = _tracked(database, "10.1/candidate")
    store = FakeObjectStore()
    item = _to_confirm(database, store, alice, declared=True)
    setup = _decide(store)
    results, errors, worker = _while_holding_the_quota_lock(
        monkeypatch,
        db,
        alice,
        "find_paper_excluded_reason",
        lambda: confirm_upload_candidate(alice, database, setup, item, paper_id=paper),
    )

    first = confirm_upload_candidate(alice, database, setup, item, paper_id=paper)
    worker.join(timeout=60)

    assert not worker.is_alive()
    assert first.status is UploadStatus.MATCHED
    assert results == []
    assert [type(error) for error in errors] == [UploadItemStatusChangedError]
    assert _pdf_files(db, alice) == [(paper, item)]
    assert _library(db, alice) == [(paper, "upload", item)]
    assert [row[0] for row in _audit(db)] == ["confirm_upload_candidate"]


def test_two_tabs_saving_a_manual_entry_at_once_make_one_paper(
    db: TestDatabase, database: Database, alice: MemberViewer, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = FakeObjectStore()
    item = _to_manual(database, store, alice, declared=True)
    setup = _decide(store)
    results, errors, worker = _while_holding_the_quota_lock(
        monkeypatch,
        db,
        alice,
        "create_manual",
        lambda: save_upload_manual_entry(alice, database, setup, item, MANUAL),
    )

    first = save_upload_manual_entry(alice, database, setup, item, MANUAL)
    worker.join(timeout=60)

    assert not worker.is_alive()
    assert first.status is UploadStatus.MATCHED
    assert results == []
    assert [type(error) for error in errors] == [UploadItemStatusChangedError]
    assert len(_manual_papers(db)) == 1
    assert len(_pdf_files(db, alice)) == 1


def test_two_tabs_declining_overlapping_lists_decline_each_once(
    db: TestDatabase, database: Database, alice: MemberViewer, monkeypatch: pytest.MonkeyPatch
) -> None:
    # 兩個分頁同時送重疊、順序相反的清單：先拿配額鎖的做完，另一個等它、之後只剩沒做過的可做（這裡
    # 沒有）；不互等成死結，每一項一筆稽核事件。
    store = FakeObjectStore()
    x = _to_manual(database, store, alice, declared=True)
    y = _to_status(database, store, alice, UploadStatus.FAILED, declared=True)
    setup = _decide(store)
    results, errors, worker = _while_holding_the_quota_lock(
        monkeypatch,
        db,
        alice,
        "create_audit_event",
        lambda: decline_upload_items(alice, database, setup, [y, x]),
    )

    first = decline_upload_items(alice, database, setup, [x, y])
    worker.join(timeout=60)

    assert not worker.is_alive()
    assert errors == []
    assert {d.id for d in first} == {x, y}
    assert results == [[]]
    assert sorted(row[3] for row in _audit(db)) == sorted([x, y])


def test_two_tabs_rejecting_at_once_reject_once(
    db: TestDatabase, database: Database, alice: MemberViewer, monkeypatch: pytest.MonkeyPatch
) -> None:
    # 兩個分頁同時按「不是」（審查 Q8）：第二個真的卡在同一把配額鎖上（`pg_locks`），第一個做完之後
    # 它回「狀態不對」；只有一筆稽核事件。
    _tracked(database, "10.1/candidate")
    store = FakeObjectStore()
    item = _to_confirm(database, store, alice, declared=True)
    setup = _decide(store)
    results, errors, worker = _while_holding_the_quota_lock(
        monkeypatch,
        db,
        alice,
        "update_upload_item_outcome",
        lambda: reject_upload_candidate(alice, database, setup, item),
    )

    first = reject_upload_candidate(alice, database, setup, item)
    worker.join(timeout=60)

    assert not worker.is_alive()
    assert first.status is UploadStatus.NEEDS_MANUAL
    assert results == []
    assert [type(error) for error in errors] == [UploadItemStatusChangedError]
    assert _row(db, item)["status"] == "needs_manual"
    assert [row[0] for row in _audit(db)] == ["reject_upload_candidate"]


def test_two_tabs_retrying_at_once_queue_one_identify(
    db: TestDatabase, database: Database, alice: MemberViewer, monkeypatch: pytest.MonkeyPatch
) -> None:
    # 兩個分頁同時按「重試」（審查 Q8）：兩邊交易外都看到 `failed`、檔案在；第二個卡在配額鎖上，
    # 拿到時已經是 `identifying` → 「狀態不對」。辨認工作只排一次、稽核一筆、配額只算一次。
    store = FakeObjectStore()
    item = _to_status(database, store, alice, UploadStatus.FAILED, declared=True, read=False)
    enqueue = Enqueued()
    setup = _decide(store, enqueue)
    results, errors, worker = _while_holding_the_quota_lock(
        monkeypatch,
        db,
        alice,
        "update_upload_item_status",
        lambda: retry_upload_item(alice, database, setup, item),
    )

    first = retry_upload_item(alice, database, setup, item)
    worker.join(timeout=60)

    assert not worker.is_alive()
    assert first.status is UploadStatus.IDENTIFYING
    assert results == []
    assert [type(error) for error in errors] == [UploadItemStatusChangedError]
    assert enqueue.calls == [(IDENTIFY_UPLOAD.name, {"upload_item_id": item})]
    assert [row[0] for row in _audit(db)] == ["retry_upload_item"]
    assert _usage(database, alice) == QuotaUsage(counted=0, pending=1000)


def test_recording_a_declined_tmp_deletion_takes_the_quota_lock_first(
    db: TestDatabase, database: Database, alice: MemberViewer, monkeypatch: pytest.MonkeyPatch
) -> None:
    # 「不加入」交易之後補記暫存檔的刪除時間，也照鎖的順序先拿上傳者的配額鎖（審查 Q4）：記的那一刻
    # 同一位成員的另一個決定真的在等這把鎖（`pg_locks`），之後兩邊都做完。
    store = FakeObjectStore()
    item = _to_status(database, store, alice, UploadStatus.FAILED, declared=False)
    store.put(tmp_key(item), b"%PDF-1.7 tmp", content_type="application/pdf")
    setup = _decide(store)
    results, errors, worker = _while_holding_the_quota_lock(
        monkeypatch,
        db,
        alice,
        "update_upload_item_tmp_deleted",
        lambda: decline_upload_items(alice, database, setup, [uuid.uuid7()]),
    )

    with capture_logs() as logs:
        decided = decline_upload_items(alice, database, setup, [item])
    worker.join(timeout=60)

    assert not worker.is_alive()
    assert errors == []
    assert results == [[]]
    assert len(decided) == 1
    assert [log for log in logs if log["log_level"] == "warning"] == []
    assert app_sql(
        db, "SELECT tmp_deleted_at IS NOT NULL FROM upload_item WHERE id = %s", item
    ) == [(True,)]


def test_receiving_while_a_decision_holds_the_quota_lock_waits_and_both_finish(
    db: TestDatabase, database: Database, alice: MemberViewer, monkeypatch: pytest.MonkeyPatch
) -> None:
    paper = _tracked(database, "10.1/candidate")
    store = FakeObjectStore()
    item = _to_confirm(database, store, alice, declared=True)
    made = batch(database, alice, declared=True, files=1)
    results, errors, worker = _while_holding_the_quota_lock(
        monkeypatch,
        db,
        alice,
        "find_paper_excluded_reason",
        lambda: (
            receive(
                database, setup_for(store, Enqueued()), alice, made.id, Chunks(pdf_bytes(1000))
            ).status
        ),
    )

    first = confirm_upload_candidate(alice, database, _decide(store), item, paper_id=paper)
    worker.join(timeout=60)

    assert not worker.is_alive()
    assert errors == []
    assert first.status is UploadStatus.MATCHED
    assert results == [UploadStatus.RECEIVED]


def test_matching_another_item_while_declining_waits_and_both_finish(
    db: TestDatabase, database: Database, alice: MemberViewer, monkeypatch: pytest.MonkeyPatch
) -> None:
    paper = _tracked(database, "10.1/other-item")
    store = FakeObjectStore()
    declining = _to_manual(database, store, alice, declared=True)
    matching = _item(database, store, alice, declared=True, doi="10.1/other-item", sha="e" * 64)
    results, errors, worker = _while_holding_the_quota_lock(
        monkeypatch,
        db,
        alice,
        "create_audit_event",
        lambda: _match(database, _setup(store, FakeLookup()), matching),
    )

    decided = decline_upload_items(alice, database, _decide(store), [declining])
    worker.join(timeout=60)

    assert not worker.is_alive()
    assert errors == []
    assert len(decided) == 1
    assert results == [MatchOutcome.MATCHED]
    assert _pdf_files(db, alice) == [(paper, matching)]


@pytest.mark.parametrize("library", ["add", "remove", "restore"])
def test_library_changes_on_the_same_paper_during_confirm_do_not_wait(
    db: TestDatabase,
    database: Database,
    alice: MemberViewer,
    monkeypatch: pytest.MonkeyPatch,
    library: str,
) -> None:
    # 「是這一篇」鎖論文用 `FOR NO KEY UPDATE`：同一位成員同時在論文頁加入、移出、復原同一篇都不用等
    # （等滿 30 秒就失敗），兩邊都做完。
    paper = _tracked(database, "10.1/candidate")
    if library in ("remove", "restore"):
        assert add_library_item(alice, database, paper) is not None
    if library == "restore":
        assert remove_library_item(alice, database, paper) is not None
    store = FakeObjectStore()
    item = _to_confirm(database, store, alice, declared=False)
    action = {
        "add": lambda: add_library_item(alice, database, paper),
        "remove": lambda: remove_library_item(alice, database, paper),
        "restore": lambda: restore_library_item(alice, database, paper),
    }[library]
    done = _while_matching_holds_the_paper(monkeypatch, action)

    decision = confirm_upload_candidate(alice, database, _decide(store), item, paper_id=paper)

    assert decision.status is UploadStatus.MATCHED
    assert len(done) == 1
    assert done[0] is not None


# --- 稽核事件與日誌不帶內容 ---------------------------------------------------------------------


def test_decisions_log_and_audit_nothing_identifying(
    db: TestDatabase, database: Database, alice: MemberViewer
) -> None:
    paper = _tracked(database, "10.1/candidate")
    store = FakeObjectStore()
    confirm = _to_confirm(database, store, alice, declared=True)
    rejecting = _to_confirm(database, store, alice, declared=True)
    manual = _to_manual(database, store, alice, declared=True)
    failed = _to_status(database, store, alice, UploadStatus.FAILED, declared=True)
    declining = _to_manual(database, store, alice, declared=True)
    wrong = _to_confirm(database, store, alice, declared=False)
    setup = _decide(store)
    # 每一項的原始檔名都帶著 FILENAME_CANARY（`_item` 寫的），下面的檢查才有意義。
    names = app_sql(db, "SELECT original_filename FROM upload_item")
    assert len(names) == 6
    assert all(FILENAME_CANARY in name for (name,) in names)

    with capture_logs() as logs:
        confirm_upload_candidate(alice, database, setup, confirm, paper_id=paper)
        reject_upload_candidate(alice, database, setup, rejecting)
        save_upload_manual_entry(alice, database, setup, manual, MANUAL)
        retry_upload_item(alice, database, setup, failed)
        decline_upload_items(alice, database, setup, [declining])
        with pytest.raises(UploadCandidateChangedError):
            confirm_upload_candidate(alice, database, setup, wrong, paper_id=uuid.uuid7())
        # 狀態不對時補放的那條路（已經 `declined` 的再按一次）。
        with pytest.raises(UploadItemStatusChangedError):
            reject_upload_candidate(alice, database, setup, declining)
    events = [log["event"] for log in logs]
    assert "不是這一篇" in events
    # 「不加入」放掉一次，狀態不對時補放又一次。
    assert events.count("保存的 PDF 已刪除") == 2

    ((manual_paper, *_rest),) = _manual_papers(db)
    text = str(logs) + str(app_sql(db, "SELECT detail FROM audit_event"))
    assert MANUAL.doi is not None
    assert MANUAL.venue is not None
    for secret in (
        TITLE,
        MANUAL.title,
        MANUAL.doi,
        MANUAL.venue,
        FILENAME_CANARY,
        str(paper),
        str(manual_paper),
    ):
        assert secret not in str(logs), secret
    for secret in (TITLE, MANUAL.title, MANUAL.doi, MANUAL.venue, FILENAME_CANARY):
        assert secret not in text, secret
