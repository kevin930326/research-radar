"""對論文（Story 6.4、ADR-0013「辨認」第 3～5 點、「同一篇的第二份 PDF」、「2026-12-17 補」）對真的
PostgreSQL、假的物件儲存與假的外部查詢：

- DOI 在上傳者看得到的論文裡 → 不問外部；不在 → 只送 DOI 問外部；找到的寫成 `origin=import`。
- 勾了聲明：建 `pdf_file`、`matched`；同一份 → `duplicate`、放掉新的；內容不同 → `replace_confirm`。
  沒勾：只 `matched`、不看 `pdf_file`。對到的加入文獻庫（`upload`／`shared_list`、記來源）。
- 勾了分享（Kevin 決定 6）：論文設成全實驗室看得到、稽核事件記誰；沒勾的別人看不到。
- 非研究文章（決定 7）、查不到、識別碼衝突 → `needs_manual` 記原因；標題像 → `needs_confirm`（只
  最像的一篇、不存）；暫時查不了、額度用完 → `lookup_deferred`，滿 48 小時改用標題。
- 配額：準確的那一次檢查、`over_quota` 填 `released_at`、交易後放掉。
- 別人先匯入過的私人論文：結果、日誌和第一次匯入一樣。
- 出錯：整個交易退回、項目改成 `lookup_deferred`；重跑結果一樣。同時跑：同一項只做一次。

論文、DOI、標題都是測試自己編的。
"""

import asyncio
import contextlib
import logging
import threading
import time
import uuid
import zlib
from collections.abc import Callable, Iterator, MutableMapping
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import psycopg
import pytest
from sqlalchemy.exc import IntegrityError
from structlog.testing import capture_logs

from radar.adapters.fake import FakeObjectStore
from radar.adapters.jobs import create_job_app, defer_job, is_final_attempt, register_job
from radar.config import load_domain_config
from radar.domain.doi_lookup import DoiLookupOutcome, DoiLookupResult
from radar.domain.errors import ErrorCode
from radar.domain.jobs import IDENTIFY_UPLOAD, MATCH_UPLOAD, JobSpec
from radar.domain.library import AddedVia
from radar.domain.papers import PaperOrigin, ParsedPaper, UpsertOutcome
from radar.domain.raw_records import RawSource
from radar.domain.scope import ScopeSettings
from radar.domain.settings import Settings
from radar.domain.uploads import (
    MIB,
    PdfHead,
    PdfReadError,
    PdfReadFailure,
    QuotaUsage,
    UploadsConfig,
    UploadStatus,
    upload_owner_lock_key,
)
from radar.domain.viewer import MemberViewer, SystemViewer
from radar.entrypoints.bootstrap import build_worker
from radar.entrypoints.worker import tasks as worker_tasks
from radar.entrypoints.worker.main import worker_options
from radar.repo.db import Database
from radar.repo.library import create_upload_library_item
from radar.repo.papers import (
    find_title_candidate,
    get_paper,
    update_paper_shared_by_upload,
    upsert_by_external_id,
)
from radar.repo.uploads import (
    count_upload_quota,
    create_pdf_file,
    create_upload_batch,
    create_upload_item,
    find_upload_batch,
    find_upload_item,
    find_upload_item_state,
    update_upload_item_reading,
    update_upload_item_stored,
)
from radar.services import uploads as upload_service
from radar.services.library import (
    add_library_item,
    remove_library_item,
    restore_library_item,
)
from radar.services.uploads import (
    IdentifySetup,
    LookupDoi,
    MatchOutcome,
    MatchSetup,
    UploadItemChangedError,
    UploadPaperUnusableError,
    UploadRejectedError,
    change_upload_item_status,
    find_upload_candidate,
    identify_and_queue_match,
    identify_upload,
    match_upload,
    release_stored_pdf,
    settle_upload_match,
)
from tests.database import APP_ROLE, TestDatabase, migrate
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
)

ROOT = Path(__file__).resolve().parents[2]
TRACKED_ISSN = "0276-7783"
SCOPE = ScopeSettings(frozenset({TRACKED_ISSN}))
EXCLUSION = load_domain_config().exclusion_rules
FETCHED = datetime(2026, 12, 1, tzinfo=UTC)
TITLE = "Platform Governance And Complementor Behavior In App Markets"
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


def _parsed(
    doi: str,
    *,
    title: str = TITLE,
    source: str = "openalex",
    openalex_id: str | None = "auto",
    issn: str | None = None,
    year: int = 2024,
    work_type: str | None = "article",
) -> ParsedPaper:
    fields: dict[str, object] = {
        "source": source,
        "fetched_at": FETCHED,
        "doi": doi,
        "openalex_id": None,
        "title": title,
        "journal_issn_l": issn,
        "publication_year": year,
    }
    if source == "openalex":
        # 固定的算法（`hash()` 每個行程的種子不同，撞到時重跑重現不了）。
        fields["openalex_id"] = (
            f"W{zlib.crc32(doi.encode()) % 10**9}" if openalex_id == "auto" else openalex_id
        )
        fields["work_type"] = work_type
    return ParsedPaper.model_validate(fields)


def _found(paper: ParsedPaper) -> DoiLookupResult:
    source = RawSource.OPENALEX if paper.source == "openalex" else RawSource.CROSSREF
    return DoiLookupResult(DoiLookupOutcome.FOUND, source=source, paper=paper)


@dataclass
class FakeLookup:
    """假的外部查詢：DOI → 結果（沒有的回 `NOT_FOUND`）；記下送出的 DOI、開關幾次。"""

    results: dict[str, DoiLookupResult | Exception] = field(default_factory=dict)
    sent: list[str] = field(default_factory=list)
    opened: int = 0
    closed: int = 0
    before: Callable[[], object] | None = None

    @contextmanager
    def open(self) -> Iterator[LookupDoi]:
        self.opened += 1
        try:
            yield self.lookup
        finally:
            self.closed += 1

    def lookup(self, doi: str) -> DoiLookupResult:
        self.sent.append(doi)
        if self.before is not None:
            self.before()
        result = self.results.get(doi, DoiLookupResult(DoiLookupOutcome.NOT_FOUND))
        if isinstance(result, Exception):
            raise result
        return result


def _setup(
    store: FakeObjectStore,
    lookup: FakeLookup,
    *,
    config: UploadsConfig = CONFIG,
    clock: Callable[[], datetime] = lambda: datetime.now(UTC),
) -> MatchSetup:
    return MatchSetup(
        config=config,
        object_store=store,
        prefix=PREFIX,
        open_lookup=lookup.open,
        scope=SCOPE,
        exclusion_rules=EXCLUSION,
        journal_names=frozenset({"MIS Quarterly"}),
        clock=clock,
    )


def _item(
    database: Database,
    store: FakeObjectStore,
    owner: MemberViewer,
    *,
    declared: bool,
    doi: str | None,
    title: str | None = TITLE,
    share: bool = False,
    size: int = 1000,
    sha: str = "a" * 64,
    content: bytes = b"%PDF-1.7 one",
    read: bool = True,
) -> uuid.UUID:
    """這位成員的一項，讀好了（DOI、標題、頁數）停在 `identifying`；勾了聲明的保存好一份。`read`
    為假時還沒讀（頁數空的）。"""
    item_id = uuid.uuid7()
    with database.transaction() as connection:
        made = create_upload_batch(
            connection, owner_id=owner.member_id, declared=declared, share_out_of_scope=share
        )
        create_upload_item(
            connection,
            item_id=item_id,
            batch_id=made.id,
            owner_id=owner.member_id,
            sha256=sha,
            size_bytes=size,
            original_filename="canary-filename-5c1e.pdf",
        )
        if declared:
            assert update_upload_item_stored(connection, item_id)
    if declared:
        store.put(stored_key(owner, item_id), content, content_type="application/pdf")
    assert change_upload_item_status(SystemViewer(), database, item_id, UploadStatus.IDENTIFYING)
    if read:
        with database.transaction() as connection:
            assert update_upload_item_reading(
                connection, item_id, doi=doi, title=title, page_count=3
            )
    return item_id


def _paper(
    database: Database, paper: ParsedPaper, *, origin: PaperOrigin = PaperOrigin.TRACKED
) -> uuid.UUID:
    with database.transaction() as connection:
        written = upsert_by_external_id(
            connection, paper, origin=origin, excluded_reason=None, scope=SCOPE
        )
    assert written.paper_id is not None
    return written.paper_id


def _tracked(database: Database, doi: str, title: str = TITLE) -> uuid.UUID:
    """追蹤範圍內、全實驗室看得到的一篇。"""
    return _paper(database, _parsed(doi, title=title, issn=TRACKED_ISSN))


def _row(db: TestDatabase, item: uuid.UUID) -> dict[str, Any]:
    ((status, paper_id, reason, released_at),) = app_sql(
        db,
        "SELECT status, paper_id, manual_reason, released_at FROM upload_item WHERE id = %s",
        item,
    )
    return {"status": status, "paper": paper_id, "reason": reason, "released": released_at}


def _library(db: TestDatabase, owner: MemberViewer) -> list[tuple[Any, ...]]:
    return app_sql(
        db,
        "SELECT paper_id, added_via, source_upload_item_id FROM library_item WHERE owner_id = %s"
        " ORDER BY added_at",
        owner.member_id,
    )


def _pdf_files(db: TestDatabase, owner: MemberViewer) -> list[tuple[Any, ...]]:
    return app_sql(
        db,
        "SELECT paper_id, object_id FROM pdf_file WHERE owner_id = %s AND deleted_at IS NULL",
        owner.member_id,
    )


def _paper_count(db: TestDatabase) -> int:
    ((count,),) = app_sql(db, "SELECT count(*) FROM paper")
    return int(count)


def _sees(database: Database, viewer: MemberViewer, paper_id: uuid.UUID) -> bool:
    with database.transaction() as connection:
        return get_paper(viewer, connection, paper_id) is not None


def _match(database: Database, setup: MatchSetup, item: uuid.UUID) -> MatchOutcome:
    return match_upload(SystemViewer(), database, setup, item)


# --- DOI ----------------------------------------------------------------------------------------


def test_a_doi_already_visible_is_matched_without_asking_outside(
    db: TestDatabase, database: Database, alice: MemberViewer
) -> None:
    paper = _tracked(database, "10.1/known")
    store = FakeObjectStore()
    lookup = FakeLookup()
    item = _item(database, store, alice, declared=True, doi="10.1/known")

    assert _match(database, _setup(store, lookup), item) is MatchOutcome.MATCHED

    assert lookup.opened == 0
    row = _row(db, item)
    assert (row["status"], row["paper"], row["reason"]) == ("matched", paper, None)
    # 終點狀態一定填 `released_at`；物件交給了 `pdf_file`，不刪。
    assert row["released"] is not None

    assert _pdf_files(db, alice) == [(paper, item)]
    assert _library(db, alice) == [(paper, "upload", item)]
    assert stored_key(alice, item) in store.objects


def test_without_the_declaration_only_the_library_changes(
    db: TestDatabase, database: Database, alice: MemberViewer
) -> None:
    paper = _tracked(database, "10.1/known")
    store = FakeObjectStore()
    item = _item(database, store, alice, declared=False, doi="10.1/known")

    assert _match(database, _setup(store, FakeLookup()), item) is MatchOutcome.MATCHED

    assert _pdf_files(db, alice) == []
    assert _library(db, alice) == [(paper, "shared_list", item)]


def test_an_unknown_doi_is_looked_up_and_written_as_an_import_sending_only_the_doi(
    db: TestDatabase, database: Database, alice: MemberViewer, bob: MemberViewer
) -> None:
    store = FakeObjectStore()
    lookup = FakeLookup({"10.1/new": _found(_parsed("10.1/new", issn="1111-1111"))})
    item = _item(database, store, alice, declared=True, doi="10.1/new")

    assert _match(database, _setup(store, lookup), item) is MatchOutcome.MATCHED

    # FR-13：只有 DOI 送出去（PDF 讀出的標題、檔名、內容都不送）。
    assert lookup.sent == ["10.1/new"]
    assert (lookup.opened, lookup.closed) == (1, 1)
    ((paper, origin),) = app_sql(db, "SELECT id, origin FROM paper")
    assert origin == "import"
    assert _row(db, item)["paper"] == paper
    assert _library(db, alice) == [(paper, "upload", item)]
    # 沒勾分享：只有上傳者看得到（在自己的文獻庫）。
    assert _sees(database, alice, paper)
    assert not _sees(database, bob, paper)


def test_a_crossref_find_is_written_too(
    db: TestDatabase, database: Database, alice: MemberViewer
) -> None:
    store = FakeObjectStore()
    found = _parsed("10.1/cr", source="crossref")
    lookup = FakeLookup({"10.1/cr": _found(found)})
    item = _item(database, store, alice, declared=False, doi="10.1/cr")

    assert _match(database, _setup(store, lookup), item) is MatchOutcome.MATCHED
    assert _paper_count(db) == 1


@pytest.mark.parametrize(
    ("found", "reason"),
    [
        # 排除規則（看標題）。
        (_parsed("10.1/ed", title="Erratum To A Study", issn="1111-1111"), "non_research"),
        # 追蹤範圍內、類型不是 article／review（收錄過濾）。
        (_parsed("10.1/pt", issn=TRACKED_ISSN, work_type="paratext"), "non_research"),
    ],
)
def test_a_non_research_find_needs_manual_and_writes_no_paper(
    db: TestDatabase, database: Database, alice: MemberViewer, found: ParsedPaper, reason: str
) -> None:
    store = FakeObjectStore()
    assert found.doi is not None
    item = _item(database, store, alice, declared=True, doi=found.doi)

    outcome = _match(database, _setup(store, FakeLookup({found.doi: _found(found)})), item)

    assert outcome is MatchOutcome.NEEDS_MANUAL
    assert _row(db, item) == {
        "status": "needs_manual",
        "paper": None,
        "reason": reason,
        "released": None,
    }
    assert _paper_count(db) == 0
    assert _library(db, alice) == []


def test_an_out_of_scope_paratext_is_not_filtered(
    db: TestDatabase, database: Database, alice: MemberViewer
) -> None:
    # 收錄過濾只套在追蹤範圍內（書的章節、別的期刊照收）。
    found = _parsed("10.1/other", issn="1111-1111", work_type="paratext")
    store = FakeObjectStore()
    item = _item(database, store, alice, declared=False, doi="10.1/other")

    outcome = _match(database, _setup(store, FakeLookup({"10.1/other": _found(found)})), item)

    assert outcome is MatchOutcome.MATCHED


def test_an_excluded_paper_in_the_database_needs_manual(
    db: TestDatabase, database: Database, alice: MemberViewer
) -> None:
    with database.transaction() as connection:
        upsert_by_external_id(
            connection,
            _parsed("10.1/x", issn=TRACKED_ISSN),
            origin=PaperOrigin.TRACKED,
            excluded_reason="erratum",
            scope=SCOPE,
        )
    store = FakeObjectStore()
    lookup = FakeLookup({"10.1/x": _found(_parsed("10.1/x", issn=TRACKED_ISSN))})
    item = _item(database, store, alice, declared=True, doi="10.1/x")

    assert _match(database, _setup(store, lookup), item) is MatchOutcome.NEEDS_MANUAL
    assert _row(db, item)["reason"] == "non_research"
    assert _pdf_files(db, alice) == []


def test_identifiers_split_between_two_papers_need_manual(
    db: TestDatabase, database: Database, alice: MemberViewer
) -> None:
    _paper(database, _parsed("10.1/split", openalex_id=None, source="crossref"))
    _paper(database, _parsed("10.1/elsewhere", openalex_id="W777", issn=TRACKED_ISSN))
    found = _parsed("10.1/split", openalex_id="W777")
    store = FakeObjectStore()
    item = _item(database, store, alice, declared=False, doi="10.1/split")

    outcome = _match(database, _setup(store, FakeLookup({"10.1/split": _found(found)})), item)

    assert outcome is MatchOutcome.NEEDS_MANUAL
    assert _row(db, item)["reason"] == "identifier_conflict"
    assert _library(db, alice) == []


def _conflict(database: Database, kind: str) -> tuple[str, ParsedPaper, list[str]]:
    """做出一種識別碼衝突，回（上傳的 DOI、外部查到的那一筆、日誌裡不能出現的字）。兩種都是上傳者
    看不到的論文（範圍外、成員匯入的樣子），所以會走到外部查詢與 `upsert_by_external_id`。

    - `split`：DOI 屬於 A、OpenAlex ID 屬於 B（識別碼分屬兩篇）。
    - `mismatch`：OpenAlex ID 屬於 P，P 已經有另一個 DOI（同一種識別碼對不上）。
    """
    if kind == "split":
        first = _paper(database, _parsed("10.1/split-log", openalex_id=None, source="crossref"))
        second = _paper(database, _parsed("10.1/split-other", openalex_id="W7001"))
        found = _parsed("10.1/split-log", openalex_id="W7001")
        return "10.1/split-log", found, ["10.1/split-log", "W7001", str(first), str(second)]
    own = _paper(database, _parsed("10.1/mismatch-own", openalex_id="W7002"))
    found = _parsed("10.1/mismatch-log", openalex_id="W7002")
    return "10.1/mismatch-log", found, ["10.1/mismatch-log", "10.1/mismatch-own", "W7002", str(own)]


@pytest.mark.parametrize("kind", ["split", "mismatch"])
def test_an_identifier_conflict_on_the_upload_path_logs_only_the_item_and_reason(
    db: TestDatabase, database: Database, alice: MemberViewer, kind: str
) -> None:
    """上傳這條路：`upsert_by_external_id` 帶 DOI 與論文 ID 的那行警告不記（看得出有人私下匯入
    過），只記一行帶上傳項目 ID 與原因代碼的警告。"""
    doi, found, secrets = _conflict(database, kind)
    store = FakeObjectStore()
    item = _item(database, store, alice, declared=False, doi=doi)

    with capture_logs() as logs:
        outcome = _match(database, _setup(store, FakeLookup({doi: _found(found)})), item)

    assert outcome is MatchOutcome.NEEDS_MANUAL
    assert _row(db, item)["reason"] == "identifier_conflict"
    text = repr(logs)
    for secret in secrets:
        assert secret not in text
    warnings = [entry for entry in logs if entry["log_level"] == "warning"]
    assert warnings == [
        {
            "event": "對論文：識別碼對不上既有的論文，改成手動處理",
            "log_level": "warning",
            "upload_item_id": str(item),
            "reason": "identifier_conflict",
        }
    ]


@pytest.mark.parametrize(
    ("kind", "outcome", "keys"),
    [
        ("split", UpsertOutcome.IDENTIFIERS_SPLIT, {"doi", "doi_paper_id", "openalex_paper_id"}),
        ("mismatch", UpsertOutcome.SAME_SCHEME_MISMATCH, {"paper_id", "stored", "incoming"}),
    ],
)
def test_the_same_conflict_on_the_other_paths_still_logs_the_identifiers(
    database: Database, kind: str, outcome: UpsertOutcome, keys: set[str]
) -> None:
    """每週更新、`reparse` 用 `upsert_by_external_id` 的預設值：同一筆衝突的警告照舊帶識別碼與論文
    ID（和原本一樣；`test_weekly_apply.py` 的兩條也守著）。"""
    _doi, found, secrets = _conflict(database, kind)

    with capture_logs() as logs, database.transaction() as connection:
        written = upsert_by_external_id(
            connection, found, origin=PaperOrigin.TRACKED, excluded_reason=None, scope=SCOPE
        )

    assert written.outcome is outcome
    [warning] = [entry for entry in logs if entry["log_level"] == "warning"]
    assert keys <= set(warning)
    assert any(secret in repr(warning) for secret in secrets)
    assert "upload_item_id" not in warning


# --- 外部暫時查不了 -----------------------------------------------------------------------------


@pytest.mark.parametrize(
    "outcome", [DoiLookupOutcome.UNAVAILABLE, DoiLookupOutcome.QUOTA_EXHAUSTED]
)
def test_unavailable_or_quota_defers_and_the_retry_matches(
    db: TestDatabase, database: Database, alice: MemberViewer, outcome: DoiLookupOutcome
) -> None:
    store = FakeObjectStore()
    lookup = FakeLookup({"10.1/later": DoiLookupResult(outcome)})
    item = _item(database, store, alice, declared=True, doi="10.1/later")

    assert _match(database, _setup(store, lookup), item) is MatchOutcome.LOOKUP_DEFERRED
    assert _row(db, item)["status"] == "lookup_deferred"
    # 不算進配額、不放掉。
    assert stored_key(alice, item) in store.objects

    lookup.results["10.1/later"] = _found(_parsed("10.1/later"))
    assert _match(database, _setup(store, lookup), item) is MatchOutcome.MATCHED
    assert len(_pdf_files(db, alice)) == 1


def test_after_the_give_up_time_the_title_is_used_without_asking_outside(
    db: TestDatabase, database: Database, alice: MemberViewer
) -> None:
    paper = _tracked(database, "10.1/visible")
    store = FakeObjectStore()
    lookup = FakeLookup({"10.1/gone": DoiLookupResult(DoiLookupOutcome.UNAVAILABLE)})
    item = _item(database, store, alice, declared=True, doi="10.1/gone")
    later = datetime.now(UTC) + timedelta(hours=CONFIG.lookup_give_up_hours, minutes=1)

    outcome = _match(database, _setup(store, lookup, clock=lambda: later), item)

    assert outcome is MatchOutcome.NEEDS_CONFIRM
    assert lookup.sent == []
    # 候選不存（`paper_id` 空的）；畫面即時查得到最像的那一篇。
    assert _row(db, item)["paper"] is None
    candidate = find_upload_candidate(
        alice, database, CONFIG, item, journal_names=frozenset({"MIS Quarterly"})
    )
    assert candidate is not None
    assert candidate.paper_id == paper


# --- 標題 ---------------------------------------------------------------------------------------


def test_without_a_doi_a_similar_title_needs_confirm_and_is_never_matched(
    db: TestDatabase, database: Database, alice: MemberViewer, bob: MemberViewer
) -> None:
    paper = _tracked(database, "10.1/t", title=TITLE)
    _tracked(database, "10.1/u", title=OTHER_TITLE)
    store = FakeObjectStore()
    item = _item(database, store, alice, declared=True, doi=None, title=TITLE.upper() + ".")
    lookup = FakeLookup()

    assert _match(database, _setup(store, lookup), item) is MatchOutcome.NEEDS_CONFIRM
    # FR-13：標題不送外部（沒有 DOI 就不開外部查詢）。
    assert (lookup.opened, lookup.sent) == (0, [])
    assert _row(db, item)["paper"] is None
    assert _pdf_files(db, alice) == []
    assert _library(db, alice) == []
    found = find_upload_candidate(alice, database, CONFIG, item, journal_names=frozenset())
    assert found is not None
    assert found.paper_id == paper
    # 別人查不到這一項的候選。
    assert find_upload_candidate(bob, database, CONFIG, item, journal_names=frozenset()) is None


@pytest.mark.parametrize(
    "title", [None, "Editorial", "Short", "MIS Quarterly", "Completely Unrelated Words Here"]
)
def test_titles_that_cannot_or_do_not_match_need_manual(
    db: TestDatabase, database: Database, alice: MemberViewer, title: str | None
) -> None:
    _tracked(database, "10.1/t", title=TITLE)
    # 資料庫裡真的有標題就是「Editorial」「Short」、期刊名的論文：拿掉「太短、通用、期刊名不比」的
    # 檢查就會對到它們（分數 1），這條才抓得到。
    for n, same in enumerate(("Editorial", "Short", "MIS Quarterly")):
        _tracked(database, f"10.1/g{n}", title=same)
    store = FakeObjectStore()
    item = _item(database, store, alice, declared=False, doi=None, title=title)
    lookup = FakeLookup()

    assert _match(database, _setup(store, lookup), item) is MatchOutcome.NEEDS_MANUAL
    assert _row(db, item)["reason"] == "not_found"
    assert (lookup.opened, lookup.sent) == (0, [])


def test_a_title_only_matches_papers_the_uploader_can_see(
    db: TestDatabase, database: Database, alice: MemberViewer, bob: MemberViewer
) -> None:
    # 乙私下匯入的論文（全實驗室看不到）不會變成甲的候選。
    store = FakeObjectStore()
    bob_item = _item(database, store, bob, declared=False, doi="10.1/private")
    lookup = FakeLookup({"10.1/private": _found(_parsed("10.1/private"))})
    assert _match(database, _setup(store, lookup), bob_item) is MatchOutcome.MATCHED
    item = _item(database, store, alice, declared=False, doi=None)
    lookup.sent.clear()
    opened = lookup.opened

    assert _match(database, _setup(store, lookup), item) is MatchOutcome.NEEDS_MANUAL
    assert (lookup.opened, lookup.sent) == (opened, [])


def test_the_candidate_is_the_single_most_similar_visible_unexcluded_paper(
    db: TestDatabase, database: Database, alice: MemberViewer
) -> None:
    """候選只取最像的一篇；同分照論文 ID（順序固定）；被排除的非研究文章不當候選。"""
    near = _tracked(database, "10.1/near", title=TITLE.replace("App", "Game"))
    store = FakeObjectStore()
    item = _item(database, store, alice, declared=False, doi=None)
    lookup = FakeLookup()
    assert _match(database, _setup(store, lookup), item) is MatchOutcome.NEEDS_CONFIRM
    assert (lookup.opened, lookup.sent) == (0, [])

    def candidate() -> uuid.UUID | None:
        found = find_upload_candidate(alice, database, CONFIG, item, journal_names=frozenset())
        return None if found is None else found.paper_id

    assert candidate() == near
    with database.transaction() as connection:
        upsert_by_external_id(
            connection,
            _parsed("10.1/excluded-same", issn=TRACKED_ISSN),
            origin=PaperOrigin.TRACKED,
            excluded_reason="erratum",
            scope=SCOPE,
        )
    assert candidate() == near  # 一模一樣、但被排除的不算
    same = [_tracked(database, f"10.1/same-{n}") for n in range(3)]
    assert candidate() == min(same)  # 一模一樣的三篇同分：照論文 ID 取第一篇，每次都一樣
    assert candidate() == min(same)


class _CountingDatabase(Database):
    """記下現在開著幾個交易（外部查詢的當下要是 0）。"""

    def __init__(self, url: str) -> None:
        super().__init__(url, connect_timeout=5, pool_size=2)
        self.open_transactions = 0

    @contextmanager
    def transaction(self) -> Iterator[Any]:
        self.open_transactions += 1
        try:
            with super().transaction() as connection:
                yield connection
        finally:
            self.open_transactions -= 1


def test_the_outside_lookup_is_not_inside_a_database_transaction(
    db: TestDatabase, alice: MemberViewer
) -> None:
    counting = _CountingDatabase(db.app_url)
    open_during_lookup: list[int] = []
    lookup = FakeLookup(
        {"10.1/outside": _found(_parsed("10.1/outside"))},
        before=lambda: open_during_lookup.append(counting.open_transactions),
    )
    store = FakeObjectStore()
    item = _item(counting, store, alice, declared=True, doi="10.1/outside")

    assert _match(counting, _setup(store, lookup), item) is MatchOutcome.MATCHED
    assert open_during_lookup == [0]


# --- 同一篇的第二份 PDF ---------------------------------------------------------------------------


def test_the_same_pdf_twice_is_a_duplicate_and_the_first_still_opens(
    db: TestDatabase, database: Database, alice: MemberViewer
) -> None:
    # 「一筆紀錄一個檔」表第一列。
    paper = _tracked(database, "10.1/dup")
    store = FakeObjectStore()
    setup = _setup(store, FakeLookup())
    first = _item(database, store, alice, declared=True, doi="10.1/dup")
    assert _match(database, setup, first) is MatchOutcome.MATCHED
    second = _item(database, store, alice, declared=True, doi="10.1/dup")

    assert _match(database, setup, second) is MatchOutcome.DUPLICATE

    assert _row(db, second)["paper"] == paper
    assert _row(db, second)["released"] is not None
    assert stored_key(alice, second) not in store.objects
    assert stored_key(alice, first) in store.objects
    assert _pdf_files(db, alice) == [(paper, first)]
    assert len(_library(db, alice)) == 1


def test_a_duplicate_adds_the_paper_back_to_the_library(
    db: TestDatabase, database: Database, alice: MemberViewer
) -> None:
    paper = _tracked(database, "10.1/dup")
    store = FakeObjectStore()
    setup = _setup(store, FakeLookup())
    assert _match(
        database, setup, _item(database, store, alice, declared=True, doi="10.1/dup")
    ) is (MatchOutcome.MATCHED)
    removed = app_sql(
        db,
        "DELETE FROM library_item WHERE owner_id = %s AND paper_id = %s RETURNING id",
        alice.member_id,
        paper,
    )
    assert len(removed) == 1
    second = _item(database, store, alice, declared=True, doi="10.1/dup")

    assert _match(database, setup, second) is MatchOutcome.DUPLICATE
    assert _library(db, alice) == [(paper, "upload", second)]


@pytest.mark.parametrize("declared", [True, False])
def test_a_paper_already_in_the_library_keeps_its_first_entry(
    db: TestDatabase, database: Database, alice: MemberViewer, declared: bool
) -> None:
    """已經在文獻庫的論文：上傳對到時不改原本那一筆（`added_via` 只記第一次、不記來源項目）。"""
    paper = _tracked(database, "10.1/first")
    assert add_library_item(alice, database, paper) is not None
    before = app_sql(
        db,
        "SELECT id, added_via, added_at, source_upload_item_id FROM library_item"
        " WHERE owner_id = %s",
        alice.member_id,
    )
    store = FakeObjectStore()
    item = _item(database, store, alice, declared=declared, doi="10.1/first")

    assert _match(database, _setup(store, FakeLookup()), item) is MatchOutcome.MATCHED
    after = app_sql(
        db,
        "SELECT id, added_via, added_at, source_upload_item_id FROM library_item"
        " WHERE owner_id = %s",
        alice.member_id,
    )
    assert after == before
    assert [row[1:] for row in after] == [("manual", before[0][2], None)]


def test_a_different_pdf_of_the_same_paper_waits_for_replace_confirm(
    db: TestDatabase, database: Database, alice: MemberViewer
) -> None:
    paper = _tracked(database, "10.1/r")
    store = FakeObjectStore()
    setup = _setup(store, FakeLookup())
    first = _item(database, store, alice, declared=True, doi="10.1/r")
    assert _match(database, setup, first) is MatchOutcome.MATCHED
    app_sql(db, "DELETE FROM library_item WHERE owner_id = %s", alice.member_id)
    second = _item(database, store, alice, declared=True, doi="10.1/r", sha="b" * 64)

    assert _match(database, setup, second) is MatchOutcome.REPLACE_CONFIRM

    assert _row(db, second)["paper"] == paper
    assert _row(db, second)["released"] is None
    assert stored_key(alice, second) in store.objects
    assert _pdf_files(db, alice) == [(paper, first)]
    # 這時不動文獻庫。
    assert _library(db, alice) == []


# --- 分享（Kevin 決定 6） ------------------------------------------------------------------------


@pytest.mark.parametrize("first_shares", [False, True])
@pytest.mark.parametrize("second_shares", [False, True])
def test_sharing_by_who_first_and_who_ticked(
    db: TestDatabase,
    database: Database,
    alice: MemberViewer,
    bob: MemberViewer,
    first_shares: bool,
    second_shares: bool,
) -> None:
    # Kevin 決定 6：甲先、乙後上傳同一篇新論文，各自勾或不勾分享。有人勾就全實驗室看得到、之後不改
    # 回；稽核事件只在真的改成看得到的那一次寫、記那個人；第三位成員看不出是誰。
    carol = new_member(db, "測試丙")
    doi = "10.1/s"
    store = FakeObjectStore()
    lookup = FakeLookup({doi: _found(_parsed(doi))})
    first = _item(database, store, alice, declared=False, doi=doi, share=first_shares)
    assert _match(database, _setup(store, lookup), first) is MatchOutcome.MATCHED
    second = _item(database, store, bob, declared=False, doi=doi, share=second_shares)
    assert _match(database, _setup(store, lookup), second) is MatchOutcome.MATCHED

    paper_id = _row(db, first)["paper"]
    assert _row(db, second)["paper"] == paper_id
    assert _sees(database, carol, paper_id) is (first_shares or second_shares)
    events = app_sql(
        db,
        "SELECT actor_member_id, detail FROM audit_event WHERE action = %s AND target_id = %s",
        upload_service.SHARE_UPLOAD_PAPER_ACTION,
        paper_id,
    )
    if first_shares:
        sharer, item = alice, first
    elif second_shares:
        sharer, item = bob, second
    else:
        assert events == []
        return
    ((actor, detail),) = events
    assert actor is None
    assert detail == {"member_id": str(sharer.member_id), "upload_item_id": str(item)}


def test_sharing_a_paper_already_lab_visible_writes_no_event(
    db: TestDatabase, database: Database, alice: MemberViewer
) -> None:
    paper_id = _tracked(database, "10.1/s")
    store = FakeObjectStore()
    item = _item(database, store, alice, declared=False, doi="10.1/s", share=True)

    assert _match(database, _setup(store, FakeLookup()), item) is MatchOutcome.MATCHED
    assert app_sql(db, "SELECT count(*) FROM audit_event WHERE target_id = %s", paper_id)[0][0] == 0


def test_a_shared_paper_stays_lab_visible_after_the_uploader_removes_it(
    db: TestDatabase, database: Database, alice: MemberViewer, bob: MemberViewer
) -> None:
    store = FakeObjectStore()
    lookup = FakeLookup({"10.1/s": _found(_parsed("10.1/s"))})
    item = _item(database, store, alice, declared=False, doi="10.1/s", share=True)
    assert _match(database, _setup(store, lookup), item) is MatchOutcome.MATCHED
    paper_id = _row(db, item)["paper"]

    assert remove_library_item(alice, database, paper_id) is not None

    assert _library(db, alice) == []
    assert _sees(database, bob, paper_id)
    ((lab_visible,),) = app_sql(db, "SELECT lab_visible FROM paper WHERE id = %s", paper_id)
    assert lab_visible is True


def test_the_source_upload_item_survives_removing_and_restoring(
    db: TestDatabase, database: Database, alice: MemberViewer
) -> None:
    """文獻庫那一筆記的來源上傳項目：移出時進封存、復原時照原值寫回（私人論文也一樣）。"""
    store = FakeObjectStore()
    lookup = FakeLookup({"10.1/keep": _found(_parsed("10.1/keep"))})
    item = _item(database, store, alice, declared=False, doi="10.1/keep")
    assert _match(database, _setup(store, lookup), item) is MatchOutcome.MATCHED
    paper_id = _row(db, item)["paper"]
    assert _library(db, alice) == [(paper_id, "shared_list", item)]

    assert remove_library_item(alice, database, paper_id) is not None
    assert _library(db, alice) == []
    ((archived,),) = app_sql(
        db,
        "SELECT content->>'source_upload_item_id' FROM deleted_record WHERE source_table = %s",
        "library_item",
    )
    assert archived == str(item)

    assert restore_library_item(alice, database, paper_id) is not None
    assert _library(db, alice) == [(paper_id, "shared_list", item)]


# --- 別人先匯入過 ---------------------------------------------------------------------------------


def test_a_paper_someone_else_imported_privately_looks_like_a_first_import(
    db: TestDatabase, database: Database, alice: MemberViewer, bob: MemberViewer
) -> None:
    store = FakeObjectStore()
    doi = "10.1/twice"
    lookup = FakeLookup({doi: _found(_parsed(doi))})
    bob_item = _item(database, store, bob, declared=False, doi=doi)
    with capture_logs() as first_logs:
        first = _match(database, _setup(store, lookup), bob_item)
    alice_item = _item(database, store, alice, declared=False, doi=doi)

    with capture_logs() as second_logs:
        second = _match(database, _setup(store, lookup), alice_item)

    assert first is second is MatchOutcome.MATCHED
    # 甲查資料庫時看不到乙的私人論文，所以照樣問外部；結果與日誌都一樣：扣掉每一項不同的上傳項目
    # ID，每一筆的鍵和值都相同（第二次不多帶論文 ID、DOI、乙是誰）。
    assert lookup.sent == [doi, doi]
    assert _paper_count(db) == 1

    def same_shape(logs: list[MutableMapping[str, Any]], item: uuid.UUID) -> list[dict[str, Any]]:
        return [
            {k: ("<item>" if v == str(item) else v) for k, v in entry.items()} for entry in logs
        ]

    assert same_shape(first_logs, bob_item) == same_shape(second_logs, alice_item)
    paper_id = _row(db, alice_item)["paper"]
    for secret in (doi, str(paper_id), str(bob.member_id), str(bob_item)):
        assert secret not in repr(second_logs)
    # 乙的文獻庫不動；乙看不到甲的上傳項目。
    assert [row[2] for row in _library(db, bob)] == [bob_item]


def test_the_general_add_still_cannot_add_a_paper_only_others_see(
    db: TestDatabase, database: Database, alice: MemberViewer, bob: MemberViewer
) -> None:
    store = FakeObjectStore()
    lookup = FakeLookup({"10.1/p": _found(_parsed("10.1/p"))})
    bob_item = _item(database, store, bob, declared=False, doi="10.1/p")
    assert _match(database, _setup(store, lookup), bob_item) is MatchOutcome.MATCHED
    paper_id = _row(db, bob_item)["paper"]

    assert add_library_item(alice, database, paper_id) is None
    assert _library(db, alice) == []


# --- 配額 ---------------------------------------------------------------------------------------


SMALL = CONFIG.model_copy(update={"quota_mib": 2, "grace_mib": 1})
THIRTY = pdf_bytes(30 * MIB)


def test_matching_over_the_quota_releases_the_pdf(
    db: TestDatabase, database: Database, alice: MemberViewer
) -> None:
    _tracked(database, "10.1/q")
    counted_item(database, alice, mib=2, status=UploadStatus.FAILED)
    store = FakeObjectStore()
    item = _item(database, store, alice, declared=True, doi="10.1/q", size=1)

    outcome = _match(database, _setup(store, FakeLookup(), config=SMALL), item)

    assert outcome is MatchOutcome.OVER_QUOTA
    assert _row(db, item)["released"] is not None
    assert stored_key(alice, item) not in store.objects
    assert _pdf_files(db, alice) == []
    assert _library(db, alice) == []


def test_exactly_the_quota_fits(db: TestDatabase, database: Database, alice: MemberViewer) -> None:
    _tracked(database, "10.1/q")
    counted_item(database, alice, size_bytes=2 * MIB - 1, status=UploadStatus.FAILED)
    store = FakeObjectStore()
    item = _item(database, store, alice, declared=True, doi="10.1/q", size=1)

    assert _match(database, _setup(store, FakeLookup(), config=SMALL), item) is (
        MatchOutcome.MATCHED
    )


def test_needs_manual_is_also_checked_against_the_quota(
    db: TestDatabase, database: Database, alice: MemberViewer
) -> None:
    counted_item(database, alice, mib=2, status=UploadStatus.FAILED)
    store = FakeObjectStore()
    item = _item(database, store, alice, declared=True, doi=None, title=None, size=1)

    outcome = _match(database, _setup(store, FakeLookup(), config=SMALL), item)

    assert outcome is MatchOutcome.OVER_QUOTA
    assert stored_key(alice, item) not in store.objects


def test_undeclared_uploads_are_not_checked(
    db: TestDatabase, database: Database, alice: MemberViewer
) -> None:
    _tracked(database, "10.1/q")
    counted_item(database, alice, mib=2, status=UploadStatus.FAILED)
    store = FakeObjectStore()
    item = _item(database, store, alice, declared=False, doi="10.1/q", size=5 * MIB)

    assert _match(database, _setup(store, FakeLookup(), config=SMALL), item) is (
        MatchOutcome.MATCHED
    )


def _usage(database: Database, owner: MemberViewer) -> QuotaUsage:
    with database.transaction() as connection:
        return count_upload_quota(SystemViewer(), connection, owner_id=owner.member_id)


def test_quota_invariant_after_identify_and_match(
    db: TestDatabase, database: Database, alice: MemberViewer
) -> None:
    """配額的通用檢查（ADR-0013「配額的另外幾個測試情境」）用真的辨認＋對論文再跑一次：情境照
    `test_upload_receive.py::test_quota_invariant_holds_while_identification_runs`——已經算進配額的
    1,516 MiB、三份 30 MiB、內容各不相同的 PDF 同時送出、背景一直用 `count_upload_quota` 取樣兩個
    不等式（算進的 ≤ 配額；算進的＋等著的 ≤ 配額＋寬限）。收下就辨認（讀出三個不同的 DOI）、讀完就
    對論文（外部查到三篇不同的新論文），每一份都走「從還沒算變算進」的那一次準確檢查。

    取樣一定落在「三份都有了收件結果、收下的每一份都還在等對論文」的那段期間（同步點，不靠等幾秒；
    審查 F7）：三份都讀完內容才一起寫
    紀錄（barrier）；收下的每一份對論文之前都停在一道門前，直到三份都有了結果（收下的都停在門前、
    還算「等著的」，沒收下的已經被拒）。門打開時，第一個進來的那一份等背景取兩個樣（第二個一定是門
    打開之後才開始的），這一個樣本完成之前沒有任何一份開始對論文。寬限只放得下兩份等著的
    （1,516＋30×3＞1,536＋50），所以其中一份可能被拒：斷言這個樣本看到的等著的份數和實際收下的一致、
    算進的是原本的 1,516 MiB（兩種寫法選這一種，見決定紀錄）。"""
    counted_item(database, alice, mib=1516)
    store = FakeObjectStore()
    dois = [f"10.1/inv-{n}" for n in range(3)]
    contents = [b"%PDF-1.7\n" + bytes([ord("a") + n]) * (30 * MIB - 9) for n in range(3)]
    assert len(set(contents)) == 3
    lookup = FakeLookup(
        {doi: _found(_parsed(doi, title=f"{TITLE} {n}")) for n, doi in enumerate(dois)}
    )
    next_doi = iter(dois)
    reading = threading.Lock()

    def read(_store: Any, _key: str) -> PdfHead:
        with reading:
            return PdfHead(doi=next(next_doi), title=None, page_count=2)

    taken: list[QuotaUsage] = []
    sampled = threading.Condition()
    waits_failed: list[uuid.UUID] = []
    gate = threading.Condition()
    at_gate: list[uuid.UUID] = []
    window: list[QuotaUsage] = []
    accepted: list[uuid.UUID] = []
    rejected: list[ErrorCode] = []
    errors: list[BaseException] = []

    def sample_while_all_pending(item_id: uuid.UUID) -> None:
        with gate:
            at_gate.append(item_id)
            gate.notify_all()
            # 有上限的等待：三份都有結果（停在門前、被拒、或出錯）。
            if not gate.wait_for(lambda: len(at_gate) + len(rejected) + len(errors) >= 3, 60):
                waits_failed.append(item_id)
                return
            if window:  # 第一個進來的已經取過；後面的在它取完之後才拿得到 gate
                return
            with sampled:
                seen = len(taken)
                if not sampled.wait_for(lambda: len(taken) >= seen + 2, timeout=30):
                    waits_failed.append(item_id)
                    return
                window.append(taken[seen + 1])

    identify = IdentifySetup(config=CONFIG, object_store=store, read_head=read, prefix=PREFIX)
    match_setup = _setup(store, lookup)

    def run_match(job: JobSpec, ids: Any) -> bool:
        assert job is MATCH_UPLOAD
        sample_while_all_pending(ids["upload_item_id"])
        _match(database, match_setup, ids["upload_item_id"])
        return True

    def run_identify(job: JobSpec, ids: Any) -> bool:
        assert job is IDENTIFY_UPLOAD
        item_id = ids["upload_item_id"]
        identify_and_queue_match(SystemViewer(), database, identify, run_match, item_id)
        return True

    violations: list[QuotaUsage] = []
    watch_errors: list[BaseException] = []
    stop = threading.Event()

    def watch() -> None:
        try:
            while not stop.is_set():
                usage = _usage(database, alice)
                with sampled:
                    taken.append(usage)
                    sampled.notify_all()
                stop.wait(0.001)  # 讓出一下，不要整個佔住連線池
                if (
                    usage.counted + usage.pending > CONFIG.quota_bytes + CONFIG.grace_bytes
                    or usage.counted > CONFIG.quota_bytes
                ):
                    violations.append(usage)
        except BaseException as exc:
            watch_errors.append(exc)

    made = batch(database, alice, declared=True)
    receive_setup = setup_for(store, Enqueued(), CONFIG)
    receive_setup = replace(receive_setup, enqueue=run_identify)

    barrier = threading.Barrier(3, timeout=60)

    def all_read() -> None:
        barrier.wait()

    def one(content: bytes) -> None:
        try:
            chunks = Chunks(content, size=MIB, before_end=all_read)
            accepted.append(receive(database, receive_setup, alice, made.id, chunks).id)
        except UploadRejectedError as exc:
            with gate:
                rejected.append(exc.code)
                gate.notify_all()
        except BaseException as exc:
            with gate:
                errors.append(exc)
                gate.notify_all()

    watcher = threading.Thread(target=watch)
    watcher.start()
    senders = [threading.Thread(target=one, args=(content,)) for content in contents]
    try:
        for sender in senders:
            sender.start()
        for sender in senders:
            sender.join(timeout=120)
    finally:
        stop.set()
        watcher.join(timeout=30)

    assert not any(thread.is_alive() for thread in [*senders, watcher])
    assert errors == watch_errors == waits_failed == []
    assert violations == []
    assert len(accepted) + len(rejected) == 3
    assert len(accepted) in (2, 3)
    # 門打開之後、任何一份對論文之前完成的那一個樣本：收下的每一份都還算「等著的」。
    (during,) = window
    assert during == QuotaUsage(counted=1516 * MIB, pending=len(accepted) * 30 * MIB)
    shas = app_sql(db, "SELECT sha256 FROM upload_item WHERE batch_id = %s", made.id)
    assert len({sha for (sha,) in shas}) == len(accepted)
    final = _usage(database, alice)
    assert final.counted == 1516 * MIB
    assert final.pending == 0
    # 1,516 ＋ 30 ＞ 1,536：辨認、對到之後每一份都是 `over_quota`、保存的那一份刪掉；外部查到的新
    # 論文一篇都沒有留下（保存點退回）。
    assert {_row(db, item)["status"] for item in accepted} == {"over_quota"}
    assert not any(stored_key(alice, item) in store.objects for item in accepted)
    assert _paper_count(db) == 0
    assert sorted(lookup.sent) == sorted(dois[: len(accepted)])


# --- 不做的、重跑、出錯 ---------------------------------------------------------------------------


def test_items_not_waiting_to_be_matched_are_skipped(
    db: TestDatabase, database: Database, alice: MemberViewer
) -> None:
    _tracked(database, "10.1/k")
    store = FakeObjectStore()
    setup = _setup(store, FakeLookup())
    item = _item(database, store, alice, declared=True, doi="10.1/k")
    assert _match(database, setup, item) is MatchOutcome.MATCHED

    assert _match(database, setup, item) is MatchOutcome.SKIPPED
    assert _match(database, setup, uuid.uuid7()) is MatchOutcome.SKIPPED
    assert len(_pdf_files(db, alice)) == 1
    assert len(_library(db, alice)) == 1


def test_identify_queues_matching_once_read_and_does_not_reread(
    db: TestDatabase, database: Database, alice: MemberViewer
) -> None:
    store = FakeObjectStore()
    item = _item(database, store, alice, declared=True, doi="10.1/k")
    reads: list[str] = []

    def read(_store: Any, key: str) -> PdfHead:
        reads.append(key)
        return PdfHead(doi=None, title=None, page_count=1)

    calls: list[uuid.UUID] = []

    def enqueue(job: JobSpec, ids: Any) -> bool:
        calls.append(ids["upload_item_id"])
        return job is MATCH_UPLOAD

    setup = IdentifySetup(config=CONFIG, object_store=store, read_head=read, prefix=PREFIX)
    assert identify_and_queue_match(SystemViewer(), database, setup, enqueue, item)
    assert reads == []
    assert calls == [item]


def test_an_error_rolls_everything_back_defers_and_the_rerun_is_the_same(
    db: TestDatabase,
    database: Database,
    alice: MemberViewer,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store = FakeObjectStore()
    lookup = FakeLookup({"10.1/e": _found(_parsed("10.1/e"))})
    item = _item(database, store, alice, declared=True, doi="10.1/e", share=False)
    real = vars(upload_service)["create_upload_library_item"]

    def broken(*args: Any, **kwargs: Any) -> Any:
        raise RuntimeError("寫到一半")

    monkeypatch.setattr(upload_service, "create_upload_library_item", broken)
    with pytest.raises(RuntimeError):
        _match(database, _setup(store, lookup), item)

    # 論文、`pdf_file`、文獻庫都沒有寫；項目改成稍後再查、保存的那一份還在。
    assert _paper_count(db) == 0
    assert _pdf_files(db, alice) == []
    assert _row(db, item)["status"] == "lookup_deferred"
    assert stored_key(alice, item) in store.objects

    monkeypatch.setattr(upload_service, "create_upload_library_item", real)
    assert _match(database, _setup(store, lookup), item) is MatchOutcome.MATCHED
    assert _paper_count(db) == 1
    assert len(_pdf_files(db, alice)) == 1
    assert len(_library(db, alice)) == 1


def test_an_error_while_asking_outside_defers(
    db: TestDatabase, database: Database, alice: MemberViewer
) -> None:
    store = FakeObjectStore()
    lookup = FakeLookup({"10.1/e": RuntimeError("連不上")})
    item = _item(database, store, alice, declared=True, doi="10.1/e")

    with pytest.raises(RuntimeError):
        _match(database, _setup(store, lookup), item)

    assert _row(db, item)["status"] == "lookup_deferred"
    assert lookup.closed == lookup.opened == 1


def test_logs_carry_no_doi_title_filename_or_paper(
    db: TestDatabase, database: Database, alice: MemberViewer
) -> None:
    paper = _tracked(database, "10.1/log", title=OTHER_TITLE)
    store = FakeObjectStore()
    item = _item(database, store, alice, declared=True, doi="10.1/log", title=TITLE)

    with capture_logs() as logs:
        assert _match(database, _setup(store, FakeLookup()), item) is MatchOutcome.MATCHED

    text = repr(logs)
    for secret in ("10.1/log", TITLE, OTHER_TITLE, "canary-filename", str(paper)):
        assert secret not in text
    # DOI 對到、標題差很多：照樣算對到，只記相似度的區間。
    assert any(entry.get("band") == "0-0.2" for entry in logs)


# --- 同時跑 -------------------------------------------------------------------------------------


def test_the_same_item_matched_twice_at_once_is_written_once(
    db: TestDatabase, database: Database, alice: MemberViewer
) -> None:
    store = FakeObjectStore()
    barrier = threading.Barrier(2, timeout=30)
    lookup = FakeLookup({"10.1/c": _found(_parsed("10.1/c"))}, before=barrier.wait)
    item = _item(database, store, alice, declared=True, doi="10.1/c")
    results: list[MatchOutcome] = []

    def run() -> None:
        results.append(_match(database, _setup(store, lookup), item))

    threads = [threading.Thread(target=run) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=60)
    assert not any(thread.is_alive() for thread in threads)

    assert sorted(results) == sorted([MatchOutcome.MATCHED, MatchOutcome.SKIPPED])
    assert _paper_count(db) == 1
    assert len(_pdf_files(db, alice)) == 1
    assert len(_library(db, alice)) == 1


def test_two_items_racing_for_the_last_quota_only_one_fits(
    db: TestDatabase, database: Database, alice: MemberViewer
) -> None:
    store = FakeObjectStore()
    barrier = threading.Barrier(2, timeout=30)
    lookup = FakeLookup(
        {
            "10.1/a": _found(_parsed("10.1/a")),
            "10.1/b": _found(_parsed("10.1/b", title=OTHER_TITLE)),
        },
        before=barrier.wait,
    )
    counted_item(database, alice, size_bytes=SMALL.quota_bytes - MIB, status=UploadStatus.FAILED)
    first = _item(database, store, alice, declared=True, doi="10.1/a", size=MIB)
    second = _item(database, store, alice, declared=True, doi="10.1/b", size=MIB, sha="b" * 64)
    results: list[MatchOutcome] = []

    def run(item: uuid.UUID) -> None:
        results.append(_match(database, _setup(store, lookup, config=SMALL), item))

    threads = [threading.Thread(target=run, args=(i,)) for i in (first, second)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=60)
    assert not any(thread.is_alive() for thread in threads)

    assert sorted(results) == sorted([MatchOutcome.MATCHED, MatchOutcome.OVER_QUOTA])
    assert len(_pdf_files(db, alice)) == 1


# --- ADR-0013「一次傳多份的測試情境」從「第 1 份認出…」起 ---------------------------------------


def _counted(database: Database, owner: MemberViewer) -> int:
    with database.transaction() as connection:
        return count_upload_quota(SystemViewer(), connection, owner_id=owner.member_id).counted


def test_the_multi_upload_table_from_the_first_recognition(
    db: TestDatabase, database: Database, alice: MemberViewer
) -> None:
    # 配額 1,536 MB、寬限 50 MB（`config/uploads.yaml`）；已經算進配額的 1,516 MB：其中 25 MB 是
    # 同一篇（10.1/old）的舊 PDF，其餘 1,491 MB 是停在 `failed` 的項目。三份各 30 MB、都勾了聲明，
    # 收檔那三列是 Story 6.2 的測試（`test_upload_receive.py`）；這裡從辨認之後開始。
    assert (CONFIG.quota_mib, CONFIG.grace_mib) == (1536, 50)
    store = FakeObjectStore()
    setup = _setup(store, FakeLookup())
    _tracked(database, "10.1/old")
    _tracked(database, "10.1/second", title=OTHER_TITLE)
    _tracked(database, "10.1/third", title="Third Paper About Something Else Entirely")
    old = _item(database, store, alice, declared=True, doi="10.1/old", size=25 * MIB)
    assert _match(database, setup, old) is MatchOutcome.MATCHED
    counted_item(database, alice, mib=1491, status=UploadStatus.FAILED)
    assert _counted(database, alice) == 1516 * MIB
    first = _item(
        database, store, alice, declared=True, doi="10.1/old", size=30 * MIB, sha="1" * 64
    )
    second = _item(
        database, store, alice, declared=True, doi="10.1/second", size=30 * MIB, sha="2" * 64
    )

    # 第 1 份認出是同一篇的新版本：不檢查，`replace_confirm`；已用不變、兩個物件都在。
    assert _match(database, setup, first) is MatchOutcome.REPLACE_CONFIRM
    assert _counted(database, alice) == 1516 * MIB
    assert {stored_key(alice, old), stored_key(alice, first)} <= set(store.objects)

    # 第 2 份認出是新的一篇：1,516 ＋ 30 ＞ 1,536 → `over_quota`、物件刪掉；已用不變。
    assert _match(database, setup, second) is MatchOutcome.OVER_QUOTA
    assert stored_key(alice, second) not in store.objects
    assert _row(db, second)["released"] is not None
    assert _counted(database, alice) == 1516 * MIB

    # 「第 1 份按確認取代」是 Story 6.5 的動作（這一輪沒有）；之後再傳的第 3 份認出是新的一篇：
    # 已用（沒取代時 1,516，取代後 1,521）＋ 30 都超過 1,536 → `over_quota`、物件刪掉。
    third = _item(
        database, store, alice, declared=True, doi="10.1/third", size=30 * MIB, sha="3" * 64
    )
    assert _match(database, setup, third) is MatchOutcome.OVER_QUOTA
    assert stored_key(alice, third) not in store.objects
    assert _counted(database, alice) == 1516 * MIB


def test_the_table_after_simulating_the_replace_confirmation(
    db: TestDatabase, database: Database, alice: MemberViewer
) -> None:
    # 同上表，「第 1 份按確認取代」那一步是 Story 6.5 的動作：這裡用資料直接做出取代之後的狀態（舊的
    # `pdf_file` 標成已刪除、第 1 份建 `pdf_file`、改成 `matched`、舊的物件放掉），再看最後一列。
    store = FakeObjectStore()
    setup = _setup(store, FakeLookup())
    _tracked(database, "10.1/old")
    _tracked(database, "10.1/third", title="Third Paper About Something Else Entirely")
    old = _item(database, store, alice, declared=True, doi="10.1/old", size=25 * MIB)
    assert _match(database, setup, old) is MatchOutcome.MATCHED
    counted_item(database, alice, mib=1491, status=UploadStatus.FAILED)
    first = _item(
        database, store, alice, declared=True, doi="10.1/old", size=30 * MIB, sha="1" * 64
    )
    assert _match(database, setup, first) is MatchOutcome.REPLACE_CONFIRM
    paper_id = _row(db, first)["paper"]
    app_sql(db, "UPDATE pdf_file SET deleted_at = now() WHERE object_id = %s", old)
    with database.transaction() as connection:
        found = find_upload_item(SystemViewer(), connection, first)
        assert found is not None
        create_pdf_file(connection, found, paper_id=paper_id, declared_at=found.created_at)
    assert change_upload_item_status(SystemViewer(), database, first, UploadStatus.MATCHED)
    release_stored_pdf(database, store, prefix=PREFIX, owner_id=alice.member_id, object_id=old)
    assert _counted(database, alice) == 1521 * MIB
    assert stored_key(alice, old) not in store.objects
    assert stored_key(alice, first) in store.objects

    # 之後再傳第 3 份、認出是新的一篇：1,521 ＋ 30 ＝ 1,551 ＞ 1,536 → `over_quota`、物件刪掉。
    third = _item(
        database, store, alice, declared=True, doi="10.1/third", size=30 * MIB, sha="3" * 64
    )
    assert _match(database, setup, third) is MatchOutcome.OVER_QUOTA
    assert stored_key(alice, third) not in store.objects
    assert _counted(database, alice) == 1521 * MIB


# --- 同時跑（2） ---------------------------------------------------------------------------------


def _together(*runs: Callable[[], object]) -> list[object]:
    results: list[object] = []
    errors: list[BaseException] = []

    def wrap(run: Callable[[], object]) -> None:
        try:
            results.append(run())
        except BaseException as exc:
            errors.append(exc)

    threads = [threading.Thread(target=wrap, args=(run,)) for run in runs]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=60)
    assert not any(thread.is_alive() for thread in threads)
    assert errors == []
    return results


def test_two_members_uploading_the_same_new_paper_at_once(
    db: TestDatabase, database: Database, alice: MemberViewer, bob: MemberViewer
) -> None:
    store = FakeObjectStore()
    barrier = threading.Barrier(2, timeout=30)
    lookup = FakeLookup({"10.1/both": _found(_parsed("10.1/both"))}, before=barrier.wait)
    mine = _item(database, store, alice, declared=True, doi="10.1/both")
    theirs = _item(database, store, bob, declared=True, doi="10.1/both")

    results = _together(
        lambda: _match(database, _setup(store, lookup), mine),
        lambda: _match(database, _setup(store, lookup), theirs),
    )

    assert results == [MatchOutcome.MATCHED, MatchOutcome.MATCHED]
    assert _paper_count(db) == 1
    assert len(_library(db, alice)) == len(_library(db, bob)) == 1
    assert len(_pdf_files(db, alice)) == len(_pdf_files(db, bob)) == 1


def test_the_same_member_same_pdf_twice_at_once_keeps_one_pdf_file(
    db: TestDatabase, database: Database, alice: MemberViewer
) -> None:
    store = FakeObjectStore()
    barrier = threading.Barrier(2, timeout=30)
    lookup = FakeLookup({"10.1/twice": _found(_parsed("10.1/twice"))}, before=barrier.wait)
    one = _item(database, store, alice, declared=True, doi="10.1/twice")
    two = _item(database, store, alice, declared=True, doi="10.1/twice")

    results = _together(
        lambda: _match(database, _setup(store, lookup), one),
        lambda: _match(database, _setup(store, lookup), two),
    )

    assert sorted(map(str, results)) == ["duplicate", "matched"]
    assert len(_pdf_files(db, alice)) == 1
    assert len(_library(db, alice)) == 1
    assert _paper_count(db) == 1


def test_an_upload_and_the_weekly_update_writing_the_same_paper(
    db: TestDatabase, database: Database, alice: MemberViewer
) -> None:
    # 每週更新同時寫同一篇（追蹤範圍內、比較新的資料）：一篇論文；上傳照樣對到；論文保有每週更新的
    # 書目、全實驗室看得到。
    store = FakeObjectStore()
    barrier = threading.Barrier(2, timeout=30)
    lookup = FakeLookup({"10.1/w": _found(_parsed("10.1/w"))}, before=barrier.wait)
    item = _item(database, store, alice, declared=True, doi="10.1/w")
    weekly = _parsed("10.1/w", issn=TRACKED_ISSN).model_copy(
        update={"fetched_at": FETCHED + timedelta(days=1)}
    )

    def weekly_update() -> object:
        barrier.wait()
        return _paper(database, weekly)

    results = _together(lambda: _match(database, _setup(store, lookup), item), weekly_update)

    assert MatchOutcome.MATCHED in results
    assert _paper_count(db) == 1
    ((lab_visible, issn),) = app_sql(db, "SELECT lab_visible, journal_issn_l FROM paper")
    assert (lab_visible, issn) == (True, TRACKED_ISSN)
    assert _library(db, alice)[0][0] == _row(db, item)["paper"]


# --- 每個寫入點中間當掉、重跑 --------------------------------------------------------------------


WRITE_POINTS = (
    "upsert_by_external_id",
    "create_pdf_file",
    "update_upload_item_outcome",
    "update_upload_item_status",
    "create_upload_library_item",
    "update_paper_shared_by_upload",
    "create_audit_event",
)


def _state(db: TestDatabase) -> tuple[list[tuple[Any, ...]], ...]:
    return (
        app_sql(db, "SELECT doi_count FROM (SELECT count(*) AS doi_count FROM paper) AS c"),
        app_sql(db, "SELECT status, manual_reason, paper_id IS NOT NULL FROM upload_item"),
        app_sql(db, "SELECT added_via, source_upload_item_id IS NOT NULL FROM library_item"),
        app_sql(db, "SELECT count(*) FROM pdf_file WHERE deleted_at IS NULL"),
        app_sql(db, "SELECT lab_visible FROM paper"),
        app_sql(db, "SELECT action FROM audit_event"),
    )


@pytest.mark.parametrize("point", WRITE_POINTS)
def test_a_crash_after_each_write_rolls_back_and_the_rerun_is_the_same(
    db: TestDatabase,
    database: Database,
    alice: MemberViewer,
    monkeypatch: pytest.MonkeyPatch,
    point: str,
) -> None:
    # 不勾聲明的批次不能分享，所以分成兩項：勾了聲明的（建 `pdf_file`）與勾了分享的（設成看得到）。
    store = FakeObjectStore()
    lookup = FakeLookup(
        {
            "10.1/c1": _found(_parsed("10.1/c1")),
            "10.1/c2": _found(_parsed("10.1/c2", title=OTHER_TITLE)),
        }
    )
    declared = _item(database, store, alice, declared=True, doi="10.1/c1")
    shared = _item(database, store, alice, declared=False, doi="10.1/c2", share=True)
    real = getattr(upload_service, point)
    crashed: list[str] = []

    def crash_after(*args: Any, **kwargs: Any) -> Any:
        real(*args, **kwargs)
        crashed.append(point)
        raise RuntimeError(f"{point} 之後當掉")

    for item in (declared, shared):
        monkeypatch.setattr(upload_service, point, crash_after)
        try:
            _match(database, _setup(store, lookup), item)
        except RuntimeError:
            # 改成稍後再查也走 `update_upload_item_status`：那一步也當掉時留在 `identifying`
            # （由 sweep 的 `identifying` 那一條補排），其他寫入點都是 `lookup_deferred`。
            expected = "identifying" if point == "update_upload_item_status" else "lookup_deferred"
            assert _row(db, item)["status"] == expected
        monkeypatch.setattr(upload_service, point, real)
        # 重跑（`lookup_deferred` 由 sweep 排）。
        _match(database, _setup(store, lookup), item)
    assert crashed  # 每個寫入點至少有一項經過

    clean_db_state = _state(db)
    assert clean_db_state[1] == [("matched", None, True), ("matched", None, True)]
    assert sorted(clean_db_state[2]) == [("shared_list", True), ("upload", True)]
    assert clean_db_state[3] == [(1,)]
    assert sorted(clean_db_state[4]) == [(False,), (True,)]
    assert clean_db_state[5] == [(upload_service.SHARE_UPLOAD_PAPER_ACTION,)]


# --- 審查後補（PR 1 審查 F3～F25） --------------------------------------------------------------


def test_a_doi_found_nowhere_falls_back_to_a_similar_title(
    db: TestDatabase, database: Database, alice: MemberViewer
) -> None:
    # 有 DOI、資料庫與外部兩邊都查不到（`NOT_FOUND`）：改用標題比對，像就等確認（不是手填、不是稍後
    # 再查）。只送 DOI 出去。
    paper = _tracked(database, "10.1/visible")
    store = FakeObjectStore()
    lookup = FakeLookup()
    item = _item(database, store, alice, declared=True, doi="10.1/nowhere")

    assert _match(database, _setup(store, lookup), item) is MatchOutcome.NEEDS_CONFIRM

    assert lookup.sent == ["10.1/nowhere"]
    assert _row(db, item) == {
        "status": "needs_confirm",
        "paper": None,
        "reason": None,
        "released": None,
    }
    candidate = find_upload_candidate(alice, database, CONFIG, item, journal_names=frozenset())
    assert candidate is not None
    assert candidate.paper_id == paper


def test_a_doi_found_nowhere_without_a_similar_title_needs_manual(
    db: TestDatabase, database: Database, alice: MemberViewer
) -> None:
    _tracked(database, "10.1/other", title=OTHER_TITLE)
    store = FakeObjectStore()
    lookup = FakeLookup()
    item = _item(database, store, alice, declared=True, doi="10.1/nowhere")

    assert _match(database, _setup(store, lookup), item) is MatchOutcome.NEEDS_MANUAL

    assert lookup.sent == ["10.1/nowhere"]
    assert (_row(db, item)["status"], _row(db, item)["reason"]) == ("needs_manual", "not_found")
    assert _paper_count(db) == 1


LONG_SUBTITLE = (
    "Platform Governance And Complementor Behavior: A Longitudinal Field Study Of Developer"
    " Responses To Policy Changes In Mobile App Stores"
)


@pytest.mark.parametrize(
    ("stored", "read_title"),
    [
        # 少了副標題：`similarity` 只有 0.37，靠 `word_similarity`（1.0）才找得到。
        (LONG_SUBTITLE, "Platform Governance And Complementor Behavior"),
        # 換行斷字（PDF 讀出「Gover-」＋換行＋「nance」）：0.92。
        (TITLE, "Platform Gover-\nnance And Complementor Behavior In App Markets"),
        # 前後多了雜字（頁首、下載資訊）：0.60。
        (TITLE, f"Research Article {TITLE} Downloaded From Journal"),
    ],
    ids=["missing-subtitle", "line-break-hyphen", "extra-words"],
)
def test_titles_that_read_a_little_differently_still_find_the_paper(
    db: TestDatabase, database: Database, alice: MemberViewer, stored: str, read_title: str
) -> None:
    # 召回（Kevin：明明有卻找不到很嚴重）：PDF 讀出的標題和資料庫的寫法不完全一樣，照樣列成候選。
    paper = _tracked(database, "10.1/recall", title=stored)
    store = FakeObjectStore()
    item = _item(database, store, alice, declared=False, doi=None, title=read_title)

    assert _match(database, _setup(store, FakeLookup()), item) is MatchOutcome.NEEDS_CONFIRM
    candidate = find_upload_candidate(alice, database, CONFIG, item, journal_names=frozenset())
    assert candidate is not None
    assert candidate.paper_id == paper


def test_the_title_candidate_only_takes_the_uploaders_member_viewer(database: Database) -> None:
    with database.transaction() as connection, pytest.raises(TypeError):
        find_title_candidate(SystemViewer(), connection, TITLE, min_similarity=0.5)  # type: ignore[arg-type]


def _skipped_case(
    db: TestDatabase, database: Database, store: FakeObjectStore, owner: MemberViewer, case: str
) -> uuid.UUID:
    """做出一項不該拿去對論文的：還沒讀（頁數空的）、還在收檔、或已經在別的狀態。"""
    if case == "unread":
        return _item(database, store, owner, declared=False, doi="10.1/k", read=False)
    if case == "received":
        item_id = uuid.uuid7()
        with database.transaction() as connection:
            made = create_upload_batch(
                connection, owner_id=owner.member_id, declared=False, share_out_of_scope=False
            )
            create_upload_item(
                connection,
                item_id=item_id,
                batch_id=made.id,
                owner_id=owner.member_id,
                sha256="a" * 64,
                size_bytes=1000,
                original_filename="x.pdf",
            )
        return item_id
    item_id = _item(database, store, owner, declared=False, doi="10.1/k")
    target = UploadStatus(case)
    assert change_upload_item_status(SystemViewer(), database, item_id, target)
    return item_id


@pytest.mark.parametrize(
    "case",
    [
        "unread",
        "received",
        "needs_confirm",
        "needs_manual",
        "mismatch_confirm",
        "failed",
        "expired",
    ],
)
def test_items_in_other_states_are_skipped_without_asking_or_writing(
    db: TestDatabase, database: Database, alice: MemberViewer, case: str
) -> None:
    # `identifying` 而且讀過（頁數有值）、`lookup_deferred` 以外的一律不做：不問外部、不寫任何東西。
    # 「已經放掉的 `identifying`」造不出來，所以這裡沒有那一種：0028 的 CHECK
    # `ck_upload_item_released_iff_terminal`（`released_at` 有值 ＝ 狀態是終點）讓 `released_at`
    # 有值的列一定是終點狀態，觸發器又不准把填了的 `released_at` 清空，資料庫讀不出這種組合。
    # `match_upload` 開頭看 `released_at` 是多一道保險；`expired` 那一種雖然已經放掉，但同時也被
    # 狀態條件擋下，證明不了那一道單獨有效（PR 1 審查 F14）。
    _tracked(database, "10.1/k")
    store = FakeObjectStore()
    item = _skipped_case(db, database, store, alice, case)
    before = _row(db, item)
    lookup = FakeLookup()

    assert _match(database, _setup(store, lookup), item) is MatchOutcome.SKIPPED

    assert _row(db, item) == before
    assert (lookup.opened, lookup.sent) == (0, [])
    assert _library(db, alice) == []


def test_an_undeclared_upload_of_a_paper_with_my_pdf_leaves_the_pdf_alone(
    db: TestDatabase, database: Database, alice: MemberViewer
) -> None:
    # 沒勾聲明的不看 `pdf_file`：這位成員對這篇已經有 PDF（同一份或不同份）也只是 `matched`，原本的
    # `pdf_file` 與物件都不動，文獻庫原本那一筆也不改。
    paper = _tracked(database, "10.1/mine")
    store = FakeObjectStore()
    setup = _setup(store, FakeLookup())
    first = _item(database, store, alice, declared=True, doi="10.1/mine")
    assert _match(database, setup, first) is MatchOutcome.MATCHED
    before = (_pdf_files(db, alice), _library(db, alice))
    for sha in ("a" * 64, "b" * 64):
        item = _item(database, store, alice, declared=False, doi="10.1/mine", sha=sha)

        assert _match(database, setup, item) is MatchOutcome.MATCHED

        assert _row(db, item)["paper"] == paper
        assert (_pdf_files(db, alice), _library(db, alice)) == before
        assert stored_key(alice, first) in store.objects


def test_a_new_paper_found_outside_is_not_kept_when_over_the_quota(
    db: TestDatabase, database: Database, alice: MemberViewer
) -> None:
    # 外部查到的新 DOI、這一份放不進配額：`over_quota`，剛寫進去的論文退回保存點、論文表沒有多一篇
    # （不留沒人要的私人論文）；不記標題相似度。
    counted_item(database, alice, mib=2, status=UploadStatus.FAILED)
    store = FakeObjectStore()
    lookup = FakeLookup({"10.1/fresh": _found(_parsed("10.1/fresh", title=OTHER_TITLE))})
    item = _item(database, store, alice, declared=True, doi="10.1/fresh", size=1)

    with capture_logs() as logs:
        outcome = _match(database, _setup(store, lookup, config=SMALL), item)

    assert outcome is MatchOutcome.OVER_QUOTA
    assert lookup.sent == ["10.1/fresh"]
    assert _paper_count(db) == 0
    assert app_sql(db, "SELECT count(*) FROM external_id") == [(0,)]
    assert _row(db, item)["paper"] is None
    assert stored_key(alice, item) not in store.objects
    assert _library(db, alice) == []
    assert not any("band" in entry for entry in logs)
    assert _usage(database, alice) == QuotaUsage(counted=2 * MIB, pending=0)


NEWER = FETCHED + timedelta(days=3)
NEWER_TITLE = "Platform Governance And Complementor Behavior In Mobile App Markets"


def _newer(paper: ParsedPaper, **changes: object) -> ParsedPaper:
    """同一個 DOI、比較新的外部書目（`fetched_at` 比較晚：`upsert_by_external_id` 會寫的
    那一種）。"""
    return paper.model_copy(update={"fetched_at": NEWER, "title": NEWER_TITLE, **changes})


def _bobs_private_paper(
    database: Database, store: FakeObjectStore, bob: MemberViewer, doi: str
) -> tuple[uuid.UUID, uuid.UUID, ParsedPaper]:
    """乙私下匯入的一篇（外部查到、不在追蹤範圍、`lab_visible` 為假）：回（論文、乙的項目、那一次
    外部回的書目）。"""
    first = _parsed(doi)
    bob_item = _item(database, store, bob, declared=False, doi=doi)
    assert _match(database, _setup(store, FakeLookup({doi: _found(first)})), bob_item) is (
        MatchOutcome.MATCHED
    )
    return _row_paper(database, bob_item), bob_item, first


def _row_paper(database: Database, item: uuid.UUID) -> uuid.UUID:
    with database.transaction() as connection:
        found = find_upload_item(SystemViewer(), connection, item)
    assert found is not None
    assert found.paper_id is not None
    return found.paper_id


@pytest.mark.parametrize("into_scope", [False, True], ids=["same_scope", "into_scope"])
def test_an_existing_paper_found_outside_is_untouched_when_over_the_quota(
    db: TestDatabase, database: Database, alice: MemberViewer, bob: MemberViewer, into_scope: bool
) -> None:
    # 既有的論文（乙私下匯入、甲看不到）：甲這一份超過配額 → `over_quota`，外部這一次回的是**比較
    # 新、會寫**的書目（`into_scope` 時還會讓它進入追蹤範圍），寫入一起退回保存點——那篇整列
    # （含 `updated_at`、書目、範圍欄位、`lab_visible`）都和之前一樣，甲還是看不到；甲的配額只有
    # 原本的 2 MiB（這一份已經放掉，不算，也不算兩次）。
    store = FakeObjectStore()
    paper_id, bob_item, first = _bobs_private_paper(database, store, bob, "10.1/bobs")
    before = _paper_full_row(db, paper_id)
    assert _paper_lab_visible(db, paper_id) is False
    counted_item(database, alice, mib=2, status=UploadStatus.FAILED)
    # 超額只發生在勾了聲明的批次；「也加入實驗室文獻庫」只准沒勾聲明的批次（0028 的 CHECK），
    # 所以「勾了分享又超額」寫不進去。
    with pytest.raises(IntegrityError) as refused:
        _item(database, store, alice, declared=True, doi="10.1/bobs", share=True, size=1)
    assert isinstance(refused.value.orig, psycopg.errors.CheckViolation)
    assert refused.value.orig.diag.constraint_name == (
        "ck_upload_batch_ck_upload_batch_share_requires_undeclared"
    )
    item = _item(database, store, alice, declared=True, doi="10.1/bobs", size=1)
    newer = _newer(first, journal_issn_l=TRACKED_ISSN) if into_scope else _newer(first)
    lookup = FakeLookup({"10.1/bobs": _found(newer)})

    assert _match(database, _setup(store, lookup, config=SMALL), item) is MatchOutcome.OVER_QUOTA

    assert lookup.sent == ["10.1/bobs"]
    assert app_sql(db, "SELECT id FROM paper") == [(paper_id,)]
    assert _paper_full_row(db, paper_id) == before
    assert _paper_lab_visible(db, paper_id) is False
    assert not _sees(database, alice, paper_id)
    assert _row(db, item)["paper"] is None
    assert _library(db, alice) == []
    assert _library(db, bob) == [(paper_id, "shared_list", bob_item)]
    assert _usage(database, alice) == QuotaUsage(counted=2 * MIB, pending=0)


@pytest.mark.parametrize("into_scope", [False, True], ids=["same_scope", "into_scope"])
def test_an_existing_paper_found_outside_is_updated_as_usual_when_it_fits(
    db: TestDatabase, database: Database, alice: MemberViewer, bob: MemberViewer, into_scope: bool
) -> None:
    # 對照：同樣比較新的書目、放得進配額 → 照 `upsert_by_external_id` 的規則更新（和每週更新同一條
    # 路）：書目換成新的；新的資料讓它進入追蹤範圍時全實驗室看得到。證明上一條的書目真的會寫。
    store = FakeObjectStore()
    paper_id, _bob_item, first = _bobs_private_paper(database, store, bob, "10.1/bobs")
    counted_item(database, alice, mib=1, status=UploadStatus.FAILED)
    item = _item(database, store, alice, declared=True, doi="10.1/bobs", size=MIB // 2)
    newer = _newer(first, journal_issn_l=TRACKED_ISSN) if into_scope else _newer(first)
    lookup = FakeLookup({"10.1/bobs": _found(newer)})

    assert _match(database, _setup(store, lookup, config=SMALL), item) is MatchOutcome.MATCHED

    assert app_sql(db, "SELECT title FROM paper WHERE id = %s", paper_id) == [(NEWER_TITLE,)]
    assert _paper_lab_visible(db, paper_id) is into_scope
    assert _pdf_files(db, alice) == [(paper_id, item)]
    assert _usage(database, alice) == QuotaUsage(counted=MIB + MIB // 2, pending=0)


def _paper_full_row(db: TestDatabase, paper_id: uuid.UUID) -> dict[str, Any]:
    # 論文那一列的每一欄（含 `updated_at`）。
    with db.connect(APP_ROLE) as connection:
        cursor = connection.execute("SELECT * FROM paper WHERE id = %s", (paper_id,))
        names = [column.name for column in cursor.description or []]
        (row,) = cursor.fetchall()
    return dict(zip(names, row, strict=True))


def _paper_lab_visible(db: TestDatabase, paper_id: uuid.UUID) -> bool:
    ((visible,),) = app_sql(db, "SELECT lab_visible FROM paper WHERE id = %s", paper_id)
    return bool(visible)


def test_a_new_paper_found_outside_that_fits_is_counted_once(
    db: TestDatabase, database: Database, alice: MemberViewer
) -> None:
    # 新建、放得進配額：保存點裡結算時查一次額度（不寫），這一份只算一次——交給
    # `pdf_file` 之後只算它（`count_upload_quota` 是唯一的定義），項目不再算、也不算「等著的」。
    counted_item(database, alice, mib=1, status=UploadStatus.FAILED)
    store = FakeObjectStore()
    lookup = FakeLookup({"10.1/fits": _found(_parsed("10.1/fits", title=OTHER_TITLE))})
    item = _item(database, store, alice, declared=True, doi="10.1/fits", size=MIB // 2)

    assert _match(database, _setup(store, lookup, config=SMALL), item) is MatchOutcome.MATCHED

    paper_id = _row(db, item)["paper"]
    assert _pdf_files(db, alice) == [(paper_id, item)]
    assert _usage(database, alice) == QuotaUsage(counted=MIB + MIB // 2, pending=0)


def test_over_the_quota_logs_no_title_band(
    db: TestDatabase, database: Database, alice: MemberViewer
) -> None:
    _tracked(database, "10.1/q", title=OTHER_TITLE)
    counted_item(database, alice, mib=2, status=UploadStatus.FAILED)
    store = FakeObjectStore()
    item = _item(database, store, alice, declared=True, doi="10.1/q", size=1)

    with capture_logs() as logs:
        assert _match(database, _setup(store, FakeLookup(), config=SMALL), item) is (
            MatchOutcome.OVER_QUOTA
        )

    assert not any("band" in entry for entry in logs)


@pytest.mark.parametrize("kind", ["over_quota", "duplicate"])
def test_a_release_cut_short_after_the_commit_is_done_on_the_rerun(
    db: TestDatabase,
    database: Database,
    alice: MemberViewer,
    monkeypatch: pytest.MonkeyPatch,
    kind: str,
) -> None:
    # 交易完成之後、放掉保存的那一份之前出錯（物件儲存暫時出錯；當掉也一樣停在這裡）：重跑時項目已經
    # 是終點狀態，照樣再放一次（冪等），而且照「還有人要就不刪」——這裡讓一筆還沒刪的 `pdf_file`
    # 指著**同一個**物件（這一項的 ID），重跑不能刪；那筆標成已刪除之後重跑才刪。
    # 實際的流程裡終點狀態的項目不會有 `pdf_file` 指著它（`pdf_file` 只交接還沒放掉的項目）；這裡在
    # 項目還沒放掉時先建好那一筆，只為了證明重跑那一次走的是「還有人要」的檢查、不是直接刪。
    # 重試用完或交易之後當掉、沒有再跑時：沒有持久的入口接手，物件留到 6.6 的 `pdf/` 補刪（ADR-0013
    # 「保存的 PDF」第 6 點）；這段期間它不算配額、也開不到（已知限制，見決定紀錄「第二輪小修」）。
    held = _tracked(database, "10.1/rel")
    _tracked(database, "10.1/rel-other", title=OTHER_TITLE)
    store = FakeObjectStore()
    if kind == "over_quota":
        # 對到另一篇、配額已經滿了。
        config, doi = SMALL, "10.1/rel-other"
        counted_item(database, alice, size_bytes=SMALL.quota_bytes, status=UploadStatus.FAILED)
    else:
        # 對到同一篇、同一份內容（那筆 `pdf_file` 的 SHA-256 就是這一項的）。
        config, doi = CONFIG, "10.1/rel"
    item = _item(database, store, alice, declared=True, doi=doi, size=1)
    with database.transaction() as connection:
        found = find_upload_item(SystemViewer(), connection, item)
        assert found is not None
        create_pdf_file(connection, found, paper_id=held, declared_at=found.created_at)
    assert _pdf_files(db, alice) == [(held, item)]
    real = vars(upload_service)["release_stored_pdf"]
    calls: list[uuid.UUID] = []

    def broken(*args: Any, **kwargs: Any) -> Any:
        calls.append(kwargs["object_id"])
        raise RuntimeError("物件儲存暫時出錯")

    monkeypatch.setattr(upload_service, "release_stored_pdf", broken)
    with pytest.raises(RuntimeError):
        _match(database, _setup(store, FakeLookup(), config=config), item)
    assert calls == [item]
    assert _row(db, item)["status"] == kind
    assert _row(db, item)["released"] is not None
    assert stored_key(alice, item) in store.objects

    monkeypatch.setattr(upload_service, "release_stored_pdf", real)
    # 還有 `pdf_file` 指著同一個物件：重跑不刪。
    assert _match(database, _setup(store, FakeLookup(), config=config), item) is (
        MatchOutcome.SKIPPED
    )
    assert stored_key(alice, item) in store.objects
    # 那筆標成已刪除（沒人要了）：重跑才刪。
    app_sql(db, "UPDATE pdf_file SET deleted_at = now() WHERE object_id = %s", item)
    assert _match(database, _setup(store, FakeLookup(), config=config), item) is (
        MatchOutcome.SKIPPED
    )
    assert stored_key(alice, item) not in store.objects
    # 再跑一次也一樣（已經不在了，刪除不算錯）。
    assert _match(database, _setup(store, FakeLookup(), config=config), item) is (
        MatchOutcome.SKIPPED
    )
    assert _row(db, item)["status"] == kind


def test_an_error_before_the_last_retry_keeps_the_item_processing(
    db: TestDatabase, database: Database, alice: MemberViewer
) -> None:
    # 工作層還會重試時出錯：項目留在 `identifying`（還在處理中，「這一批看過了」也記不了），重試接著
    # 做；從 `lookup_deferred` 開始的那一次也一樣（開頭已經改回 `identifying`）。
    store = FakeObjectStore()
    lookup = FakeLookup({"10.1/e": RuntimeError("連不上")})
    item = _item(database, store, alice, declared=True, doi="10.1/e")
    setup = _setup(store, lookup)

    with pytest.raises(RuntimeError):
        match_upload(SystemViewer(), database, setup, item, final_attempt=False)
    assert _row(db, item)["status"] == "identifying"

    with pytest.raises(RuntimeError):
        match_upload(SystemViewer(), database, setup, item, final_attempt=True)
    assert _row(db, item)["status"] == "lookup_deferred"
    with pytest.raises(RuntimeError):
        match_upload(SystemViewer(), database, setup, item, final_attempt=False)
    assert _row(db, item)["status"] == "identifying"

    lookup.results["10.1/e"] = _found(_parsed("10.1/e"))
    assert match_upload(SystemViewer(), database, setup, item, final_attempt=False) is (
        MatchOutcome.MATCHED
    )


def _match_job(db: TestDatabase) -> tuple[str, int] | None:
    with psycopg.connect(db.admin_url, autocommit=True) as connection:
        rows = connection.execute(
            "SELECT status::text, attempts FROM procrastinate_jobs WHERE task_name = %s",
            (MATCH_UPLOAD.name,),
        ).fetchall()
    if not rows:
        return None
    ((status, attempts),) = rows
    return str(status), int(attempts)


def test_through_the_real_worker_only_the_last_retry_moves_the_item_out(
    db: TestDatabase, database: Database, alice: MemberViewer
) -> None:
    # 真的 Procrastinate worker、`register_job` 與它的重試策略（重試 3 次）跑 `match_upload`，外部
    # 每次都出錯：前三次執行完項目還是 `identifying`（還在處理中），第四次（最後一次）之後才改成
    # `lookup_deferred`；工作最後是 `failed`、試了 4 次。工作函式照 `entrypoints/worker/tasks.py`
    # 的 `match_upload_job` 傳 `final_attempt=is_final_attempt()`（架構測試守著那一行）；那個工作會
    # 自己建真的 OpenAlex／Crossref adapter，所以這裡換成假的外部查詢，其他照正式的登記方式。
    store = FakeObjectStore()
    lookup = FakeLookup({"10.1/w": RuntimeError("連不上")})
    item = _item(database, store, alice, declared=True, doi="10.1/w")
    setup = _setup(store, lookup)
    after: list[tuple[bool, str]] = []

    def match_upload_job(upload_item_id: uuid.UUID) -> None:
        final = is_final_attempt()
        try:
            match_upload(SystemViewer(), database, setup, upload_item_id, final_attempt=final)
        finally:
            after.append((final, _row(db, upload_item_id)["status"]))

    job_app = create_job_app(db.app_url, max_connections=2, connect_timeout=5)
    register_job(job_app.app, MATCH_UPLOAD, match_upload_job, max_retries=3, retry_wait=1)
    with job_app.opened() as app:
        assert defer_job(app, MATCH_UPLOAD, {"upload_item_id": item}) is True
    settings = Settings.model_validate({"database_url": db.app_url, "worker_concurrency": 1})
    # 重試排在 1～3 秒之後；worker 預設每 5 秒才再找一次到期的工作，改成 0.1 秒只是讓測試快一點。
    options: dict[str, Any] = {**worker_options(settings), "fetch_job_polling_interval": 0.1}

    async def run_worker_until_failed() -> None:
        async with job_app.opened_async() as app:
            worker = asyncio.create_task(app.run_worker_async(**options))
            deadline = time.monotonic() + 60
            while _match_job(db) != ("failed", 4):
                assert time.monotonic() < deadline, (after, _match_job(db))
                assert not worker.done(), worker
                await asyncio.sleep(0.1)
            worker.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await worker

    asyncio.run(run_worker_until_failed())

    assert after == [(False, "identifying")] * 3 + [(True, "lookup_deferred")]
    assert lookup.sent == ["10.1/w"] * 4


def _registered_match_job(
    db: TestDatabase, monkeypatch: pytest.MonkeyPatch, store: FakeObjectStore
) -> tuple[Callable[..., None], Any]:
    """worker 登記的那一個 `match_upload` 工作函式（`register_tasks` 組的；物件儲存換成假的）與它的
    重試策略。設定讀 repo 的 `config/`。"""
    monkeypatch.setenv("RADAR_CONFIG_DIR", str(ROOT / "config"))
    monkeypatch.setattr(worker_tasks, "LazyObjectStore", lambda _settings: lambda: store)
    settings = Settings.model_validate({"database_url": db.app_url, "object_store_prefix": PREFIX})
    parts = build_worker(settings, queue_pool_size=1, app_pool_size=1, heartbeat_urls={})
    worker_tasks.register_tasks(parts.job_app.app, parts, settings)
    task = parts.job_app.app.tasks[MATCH_UPLOAD.name]
    func: Callable[..., None] = task.func
    return func, task.retry_strategy


def test_through_the_real_worker_a_database_error_is_retried_without_the_paper_id_in_the_logs(
    db: TestDatabase,
    database: Database,
    alice: MemberViewer,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    # worker 登記的那一個工作函式（`register_tasks` 組的）交給真的 Procrastinate worker 跑：標題比對
    # 那一步每次都丟真的資料庫例外（PostgreSQL 丟的 `UniqueViolation`，DETAIL 帶一篇論文的 ID，和
    # 唯一鍵衝突時的寫法一樣）。Procrastinate 記失敗時把例外（含 traceback 與串著的原例外）和工作
    # 參數（上傳項目 ID）印在同一行：工作層換成只帶錯誤類別的例外，所以 Procrastinate（標準
    # logging）與 structlog 的日誌裡都沒有論文 ID；工作照樣重試，最後一次之後項目照舊改成
    # `lookup_deferred`、工作記成 failed。
    paper = _tracked(database, "10.1/db-error-paper")
    store = FakeObjectStore()
    item = _item(database, store, alice, declared=False, doi=None)
    func, strategy = _registered_match_job(db, monkeypatch, store)
    # 換掉的只有重試的次數與等待（重試 2 次、等 1 秒，只為了測試快）；正式的登記照設定。
    defaults = Settings.model_validate({"database_url": db.app_url})
    assert (strategy.max_attempts, strategy.linear_wait) == (
        defaults.job_max_retries,
        defaults.job_retry_wait,
    )
    inner: Callable[..., None] = func.__wrapped__  # type: ignore[attr-defined]
    raised: list[str] = []
    seen: list[tuple[bool, str | None, str]] = []

    def broken(*args: Any, **kwargs: Any) -> Any:
        try:
            with psycopg.connect(db.admin_url, autocommit=True) as connection:
                connection.execute(
                    "DO $$ BEGIN RAISE unique_violation USING"
                    " MESSAGE = 'duplicate key value violates unique constraint',"
                    f" DETAIL = 'Key (paper_id)=({paper}) already exists.'; END $$"
                )
        except psycopg.Error as exc:
            raised.append(str(exc))
            raise
        raise AssertionError("沒有丟出資料庫例外")

    monkeypatch.setattr(upload_service, "find_title_candidate", broken)

    def match_upload_job(upload_item_id: uuid.UUID) -> None:
        final = is_final_attempt()
        error: str | None = None
        try:
            inner(upload_item_id=upload_item_id)
        except BaseException as exc:
            error = type(exc).__name__
            raise
        finally:
            seen.append((final, error, _row(db, upload_item_id)["status"]))

    job_app = create_job_app(db.app_url, max_connections=2, connect_timeout=5)
    register_job(job_app.app, MATCH_UPLOAD, match_upload_job, max_retries=2, retry_wait=1)
    with job_app.opened() as app:
        assert defer_job(app, MATCH_UPLOAD, {"upload_item_id": item}) is True
    settings = Settings.model_validate({"database_url": db.app_url, "worker_concurrency": 1})
    # 重試排在 1～2 秒之後；worker 預設每 5 秒才再找一次到期的工作，改成 0.1 秒只是讓測試快一點。
    options: dict[str, Any] = {**worker_options(settings), "fetch_job_polling_interval": 0.1}
    caplog.set_level(logging.DEBUG)

    async def run_worker_until_done() -> None:
        async with job_app.opened_async() as app:
            worker = asyncio.create_task(app.run_worker_async(**options))
            deadline = time.monotonic() + 60
            # 工作一結束（succeeded／failed）就停：每一次執行在工作函式裡就記下了，比狀態先寫。
            while (_match_job(db) or ("todo", 0))[0] not in ("succeeded", "failed"):
                assert time.monotonic() < deadline, (seen, _match_job(db))
                assert not worker.done(), worker
                await asyncio.sleep(0.1)
            worker.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await worker

    with capture_logs() as logs:
        asyncio.run(run_worker_until_done())

    # 原本的例外訊息真的帶論文 ID（不然這條測試什麼都沒驗到）。
    assert len(raised) == 3
    assert all(str(paper) in message for message in raised)
    # 先看日誌：Procrastinate（標準 logging，含 traceback 與每一筆的附加欄位）、structlog 都沒有
    # 論文 ID 與原本的 DETAIL。
    text = "\n".join(
        [caplog.text, *(repr(record.__dict__) for record in caplog.records), repr(logs)]
    )
    assert str(paper) not in text
    assert "already exists" not in text
    # Procrastinate 真的記了每一次失敗（例外與 traceback 在同一行、帶上傳項目 ID），只有錯誤類別。
    failed = [
        record
        for record in caplog.records
        if record.exc_info is not None and str(item) in record.getMessage()
    ]
    assert len(failed) == 3, [record.getMessage() for record in caplog.records]
    for record in failed:
        assert record.exc_info is not None
        error = record.exc_info[1]
        assert str(error) == "對論文失敗（UniqueViolation）"
        assert error is not None
        assert (error.__cause__, error.__context__) == (None, None)
    # 工作照樣重試（重試 2 次，共 3 次）；還在重試時項目留在 `identifying`，最後一次之後才移出。
    assert seen == [
        (False, "UploadMatchJobError", "identifying"),
        (False, "UploadMatchJobError", "identifying"),
        (True, "UploadMatchJobError", "lookup_deferred"),
    ]
    assert _match_job(db) == ("failed", 3)
    assert (_row(db, item)["paper"], _row(db, item)["reason"]) == (None, None)


@pytest.mark.parametrize("over_quota", [False, True])
def test_an_error_after_the_give_up_time_ends_in_needs_manual(
    db: TestDatabase,
    database: Database,
    alice: MemberViewer,
    monkeypatch: pytest.MonkeyPatch,
    over_quota: bool,
) -> None:
    # 滿了放棄外部的時間之後，最後一次重試還是在資料庫這一側出錯：不再改回 `lookup_deferred` 每小時
    # 重排（永遠佔著寬限），收尾成手動處理（`not_found`）；放不進配額的是 `over_quota`、放掉保存的。
    _tracked(database, "10.1/visible")
    if over_quota:
        counted_item(database, alice, mib=2, status=UploadStatus.FAILED)
    store = FakeObjectStore()
    item = _item(database, store, alice, declared=True, doi=None, size=1)
    later = datetime.now(UTC) + timedelta(hours=CONFIG.lookup_give_up_hours, minutes=1)
    setup = _setup(store, FakeLookup(), config=SMALL, clock=lambda: later)

    def broken(*args: Any, **kwargs: Any) -> Any:
        raise RuntimeError("資料庫這一側固定出錯")

    monkeypatch.setattr(upload_service, "find_title_candidate", broken)
    with pytest.raises(RuntimeError):
        match_upload(SystemViewer(), database, setup, item, final_attempt=False)
    assert _row(db, item)["status"] == "identifying"

    with pytest.raises(RuntimeError):
        match_upload(SystemViewer(), database, setup, item, final_attempt=True)

    row = _row(db, item)
    if over_quota:
        assert (row["status"], row["reason"]) == ("over_quota", None)
        assert stored_key(alice, item) not in store.objects
    else:
        assert (row["status"], row["reason"]) == ("needs_manual", "not_found")
        assert stored_key(alice, item) in store.objects


@pytest.mark.parametrize("found", ["in_the_database", "outside"])
def test_a_found_paper_whose_write_keeps_failing_ends_as_not_found(
    db: TestDatabase,
    database: Database,
    alice: MemberViewer,
    monkeypatch: pytest.MonkeyPatch,
    found: str,
) -> None:
    # 把現在的行為寫清楚（已知限制）：論文已經找到（資料庫裡看得到、或外部查到），但寫入一直失敗，
    # 滿放棄外部的時間之後最後一次重試也失敗 → 收尾成 `needs_manual`（`not_found`），畫面會講成
    # 「認不出來」。沒有另外的原因代碼（不准加），項目也不記那一篇。
    store = FakeObjectStore()
    now = datetime.now(UTC)
    later = now + timedelta(hours=CONFIG.lookup_give_up_hours, minutes=1)
    if found == "in_the_database":
        paper = _tracked(database, "10.1/wf")
        lookup = FakeLookup()
        broken_name, clock = "settle_upload_match", (lambda: later)
    else:
        paper = None
        lookup = FakeLookup({"10.1/wf": _found(_parsed("10.1/wf"))})
        # 第一次（決定要不要問外部）還沒滿；出錯之後收尾時已經滿了。
        times = iter([now])
        broken_name, clock = "upsert_by_external_id", (lambda: next(times, later))
    item = _item(database, store, alice, declared=False, doi="10.1/wf")
    setup = _setup(store, lookup, clock=clock)

    def broken(*args: Any, **kwargs: Any) -> Any:
        raise RuntimeError("寫入一直出錯")

    monkeypatch.setattr(upload_service, broken_name, broken)
    with pytest.raises(RuntimeError):
        match_upload(SystemViewer(), database, setup, item, final_attempt=True)

    row = _row(db, item)
    assert (row["status"], row["reason"], row["paper"]) == ("needs_manual", "not_found", None)
    assert lookup.sent == ([] if paper is not None else ["10.1/wf"])
    assert _library(db, alice) == []
    assert _paper_count(db) == (1 if paper is not None else 0)


def test_an_error_before_the_give_up_time_still_defers(
    db: TestDatabase, database: Database, alice: MemberViewer, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = FakeObjectStore()
    item = _item(database, store, alice, declared=True, doi=None)

    def broken(*args: Any, **kwargs: Any) -> Any:
        raise RuntimeError("資料庫這一側出錯")

    monkeypatch.setattr(upload_service, "find_title_candidate", broken)
    with pytest.raises(RuntimeError):
        _match(database, _setup(store, FakeLookup()), item)

    assert (_row(db, item)["status"], _row(db, item)["reason"]) == ("lookup_deferred", None)


def test_the_repo_writes_skip_excluded_papers(
    db: TestDatabase, database: Database, alice: MemberViewer
) -> None:
    # 第二道防線：被排除的非研究文章，`update_paper_shared_by_upload` 不設成看得到、
    # `create_upload_library_item` 不加入文獻庫（服務那一層先擋，這裡拿掉服務也擋得住）。
    with database.transaction() as connection:
        written = upsert_by_external_id(
            connection,
            _parsed("10.1/x"),
            origin=PaperOrigin.IMPORT,
            excluded_reason="erratum",
            scope=SCOPE,
        )
    paper_id = written.paper_id
    assert paper_id is not None
    store = FakeObjectStore()
    item = _item(database, store, alice, declared=False, doi="10.1/x")

    with database.transaction() as connection:
        assert update_paper_shared_by_upload(connection, paper_id) is False
        assert (
            create_upload_library_item(
                connection,
                owner_id=alice.member_id,
                paper_id=paper_id,
                added_via=AddedVia.SHARED_LIST,
                source_upload_item_id=item,
            )
            is None
        )

    assert app_sql(db, "SELECT lab_visible FROM paper WHERE id = %s", paper_id) == [(False,)]
    assert _library(db, alice) == []


def _settle_directly(database: Database, item_id: uuid.UUID, paper_id: uuid.UUID) -> UploadStatus:
    with database.transaction() as connection:
        found = find_upload_item(SystemViewer(), connection, item_id)
        assert found is not None
        Database.transaction_lock(connection, upload_owner_lock_key(found.owner_id))
        state = find_upload_item_state(SystemViewer(), connection, item_id, lock=True)
        made = find_upload_batch(SystemViewer(), connection, found.batch_id)
        assert state is not None
        assert made is not None
        return settle_upload_match(
            SystemViewer(),
            connection,
            state=state,
            item=found,
            batch=made,
            paper_id=paper_id,
            config=CONFIG,
        )


@pytest.mark.parametrize("paper", ["excluded", "missing"])
def test_settle_itself_refuses_a_missing_or_excluded_paper(
    db: TestDatabase, database: Database, alice: MemberViewer, paper: str
) -> None:
    # `settle_upload_match` 自己再確認一次（6.5 的呼叫端漏查時也擋得住）：什麼都不寫。
    if paper == "excluded":
        with database.transaction() as connection:
            paper_id = upsert_by_external_id(
                connection,
                _parsed("10.1/x", issn=TRACKED_ISSN),
                origin=PaperOrigin.TRACKED,
                excluded_reason="erratum",
                scope=SCOPE,
            ).paper_id
        assert paper_id is not None
    else:
        paper_id = uuid.uuid7()
    store = FakeObjectStore()
    item = _item(database, store, alice, declared=True, doi="10.1/x")
    before = _row(db, item)

    with pytest.raises(UploadPaperUnusableError):
        _settle_directly(database, item, paper_id)

    assert _row(db, item) == before
    assert _pdf_files(db, alice) == []
    assert _library(db, alice) == []


def test_a_settle_that_cannot_record_the_outcome_writes_nothing(
    db: TestDatabase, database: Database, alice: MemberViewer, monkeypatch: pytest.MonkeyPatch
) -> None:
    # 記對到的論文那一句改不到那一列：丟 `UploadItemChangedError`、整個交易退回（不默默少記）。
    paper = _tracked(database, "10.1/k")
    store = FakeObjectStore()
    item = _item(database, store, alice, declared=True, doi="10.1/k")
    monkeypatch.setattr(upload_service, "update_upload_item_outcome", lambda *a, **k: False)

    with pytest.raises(UploadItemChangedError):
        _settle_directly(database, item, paper)

    assert _row(db, item)["status"] == "identifying"
    assert _pdf_files(db, alice) == []
    assert _library(db, alice) == []


# --- 同時跑（3）：對論文和文獻庫、收檔、辨認（PR 1 審查 F1、F10） --------------------------------


def _while_matching_holds_the_paper(
    monkeypatch: pytest.MonkeyPatch, action: Callable[[], object]
) -> list[object]:
    """對論文的交易鎖住論文之後（第一次 `find_paper_excluded_reason` 回來，配額鎖、項目、論文都還拿
    著），在另一條執行緒跑 `action` 並等它做完：它要是被這邊的鎖卡住（會互等成死結的那種），等滿
    30 秒就失敗。回 `action` 的結果（一個）。"""
    real = vars(upload_service)["find_paper_excluded_reason"]
    done: list[object] = []
    errors: list[BaseException] = []

    def hooked(*args: Any, **kwargs: Any) -> Any:
        found = real(*args, **kwargs)
        if not done and not errors:

            def run() -> None:
                try:
                    done.append(action())
                except BaseException as exc:
                    errors.append(exc)

            worker = threading.Thread(target=run)
            worker.start()
            worker.join(timeout=30)
            assert not worker.is_alive(), "另一個請求被對論文鎖住的論文卡住"
            assert errors == []
        return found

    monkeypatch.setattr(upload_service, "find_paper_excluded_reason", hooked)
    return done


def test_adding_the_same_paper_while_it_is_being_matched_does_not_wait(
    db: TestDatabase, database: Database, alice: MemberViewer, monkeypatch: pytest.MonkeyPatch
) -> None:
    # 同一位成員：上傳正在對到論文 P 的同時，在論文頁按「加入文獻庫」P。對論文鎖論文用
    # `FOR NO KEY UPDATE`，加入的外鍵檢查不用等，兩邊都做完、不互等成死結；文獻庫只有加入的那一筆。
    paper = _tracked(database, "10.1/both-ways")
    store = FakeObjectStore()
    item = _item(database, store, alice, declared=True, doi="10.1/both-ways")
    done = _while_matching_holds_the_paper(
        monkeypatch, lambda: add_library_item(alice, database, paper)
    )

    assert _match(database, _setup(store, FakeLookup()), item) is MatchOutcome.MATCHED

    assert len(done) == 1
    assert done[0] is not None
    assert _library(db, alice) == [(paper, "manual", None)]
    assert _pdf_files(db, alice) == [(paper, item)]


def test_restoring_the_same_paper_while_it_is_being_matched_does_not_wait(
    db: TestDatabase, database: Database, alice: MemberViewer, monkeypatch: pytest.MonkeyPatch
) -> None:
    paper = _tracked(database, "10.1/restore")
    assert add_library_item(alice, database, paper) is not None
    assert remove_library_item(alice, database, paper) is not None
    store = FakeObjectStore()
    item = _item(database, store, alice, declared=False, doi="10.1/restore")
    done = _while_matching_holds_the_paper(
        monkeypatch, lambda: restore_library_item(alice, database, paper)
    )

    assert _match(database, _setup(store, FakeLookup()), item) is MatchOutcome.MATCHED

    assert len(done) == 1
    assert done[0] is not None
    assert _library(db, alice) == [(paper, "manual", None)]


def test_removing_the_same_paper_while_it_is_being_matched(
    db: TestDatabase, database: Database, alice: MemberViewer, monkeypatch: pytest.MonkeyPatch
) -> None:
    # 移出（`DELETE`，不做外鍵檢查）也不用等；對論文接著把它加回來，記這一項當來源，封存留著。
    paper = _tracked(database, "10.1/remove")
    assert add_library_item(alice, database, paper) is not None
    store = FakeObjectStore()
    item = _item(database, store, alice, declared=False, doi="10.1/remove")
    done = _while_matching_holds_the_paper(
        monkeypatch, lambda: remove_library_item(alice, database, paper)
    )

    assert _match(database, _setup(store, FakeLookup()), item) is MatchOutcome.MATCHED

    assert len(done) == 1
    assert done[0] is not None
    assert _library(db, alice) == [(paper, "shared_list", item)]
    assert app_sql(db, "SELECT count(*) FROM deleted_record") == [(1,)]


def _waiting_for_advisory(db: TestDatabase, key: int) -> bool:
    """有沒有連線正在等 `key` 這把交易級 advisory lock（`pg_locks` 沒拿到的列）。"""
    unsigned = key & 0xFFFF_FFFF_FFFF_FFFF
    ((waiting,),) = app_sql(
        db,
        "SELECT count(*) FROM pg_locks"
        " WHERE locktype = 'advisory' AND NOT granted AND objsubid = 1"
        " AND database = (SELECT oid FROM pg_database WHERE datname = current_database())"
        " AND classid = %s::bigint::oid AND objid = %s::bigint::oid",
        unsigned >> 32,
        unsigned & 0xFFFF_FFFF,
    )
    return bool(waiting)


@pytest.mark.parametrize("other", ["receive", "identify"])
def test_receiving_or_identifying_while_matching_waits_for_the_quota_lock(
    db: TestDatabase,
    database: Database,
    alice: MemberViewer,
    monkeypatch: pytest.MonkeyPatch,
    other: str,
) -> None:
    # 同一位成員：對論文拿著配額鎖的時候，收另一份（勾了聲明）或辨認另一份（讀不了 → `failed`，要過
    # 配額檢查）都要等那把鎖。確認對方真的卡在鎖上（看 `pg_locks`，不猜時間）才讓對論文做完；兩邊都
    # 做完、沒有互等，配額照算。
    paper = _tracked(database, "10.1/lock")
    store = FakeObjectStore()
    item = _item(database, store, alice, declared=True, doi="10.1/lock")
    key = upload_owner_lock_key(alice.member_id)
    results: list[object] = []
    errors: list[BaseException] = []
    if other == "receive":
        made = batch(database, alice, declared=True, files=1)

        def action() -> object:
            chunks = Chunks(pdf_bytes(1000))
            return receive(database, setup_for(store, Enqueued()), alice, made.id, chunks).status

    else:
        unread = _item(database, store, alice, declared=True, doi=None, read=False, sha="b" * 64)

        def unreadable(_store: Any, _key: str) -> PdfHead:
            raise PdfReadError(PdfReadFailure.UNREADABLE)

        identify = IdentifySetup(
            config=CONFIG, object_store=store, read_head=unreadable, prefix=PREFIX
        )

        def action() -> object:
            identify_upload(SystemViewer(), database, identify, unread)
            return _row(db, unread)["status"]

    def run() -> None:
        try:
            results.append(action())
        except BaseException as exc:
            errors.append(exc)

    worker = threading.Thread(target=run)
    real = vars(upload_service)["find_paper_excluded_reason"]

    def hooked(*args: Any, **kwargs: Any) -> Any:
        found = real(*args, **kwargs)
        if not worker.is_alive() and not results:
            worker.start()
            deadline = time.monotonic() + 30
            while not _waiting_for_advisory(db, key):
                assert time.monotonic() < deadline, "另一個請求沒有在等配額鎖"
                time.sleep(0.01)
            assert results == []
        return found

    monkeypatch.setattr(upload_service, "find_paper_excluded_reason", hooked)

    assert _match(database, _setup(store, FakeLookup()), item) is MatchOutcome.MATCHED
    worker.join(timeout=60)

    assert not worker.is_alive()
    assert errors == []
    assert results == [UploadStatus.RECEIVED if other == "receive" else "failed"]
    assert _pdf_files(db, alice) == [(paper, item)]
    usage = _usage(database, alice)
    assert usage.counted == 1000 + (1000 if other == "identify" else 0)
