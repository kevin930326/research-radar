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

import threading
import uuid
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from structlog.testing import capture_logs

from radar.adapters.fake import FakeObjectStore
from radar.config import load_domain_config
from radar.domain.doi_lookup import DoiLookupOutcome, DoiLookupResult
from radar.domain.jobs import MATCH_UPLOAD, JobSpec
from radar.domain.papers import PaperOrigin, ParsedPaper, UpsertOutcome
from radar.domain.raw_records import RawSource
from radar.domain.scope import ScopeSettings
from radar.domain.uploads import MIB, PdfHead, UploadsConfig, UploadStatus
from radar.domain.viewer import MemberViewer, SystemViewer
from radar.repo.db import Database
from radar.repo.papers import get_paper, upsert_by_external_id
from radar.repo.uploads import (
    count_upload_quota,
    create_pdf_file,
    create_upload_batch,
    create_upload_item,
    find_upload_item,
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
    change_upload_item_status,
    find_upload_candidate,
    identify_and_queue_match,
    match_upload,
    release_stored_pdf,
)
from tests.database import TestDatabase, migrate
from tests.integration.upload_support import (
    CONFIG,
    PREFIX,
    app_sql,
    counted_item,
    new_member,
    stored_key,
)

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
        fields["openalex_id"] = (
            f"W{abs(hash(doi)) % 10**9}" if openalex_id == "auto" else openalex_id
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
) -> uuid.UUID:
    """這位成員的一項，讀好了（DOI、標題、頁數）停在 `identifying`；勾了聲明的保存好一份。"""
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
    with database.transaction() as connection:
        assert update_upload_item_reading(connection, item_id, doi=doi, title=title, page_count=3)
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

    assert _match(database, _setup(store, FakeLookup()), item) is MatchOutcome.NEEDS_CONFIRM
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
    store = FakeObjectStore()
    item = _item(database, store, alice, declared=False, doi=None, title=title)

    assert _match(database, _setup(store, FakeLookup()), item) is MatchOutcome.NEEDS_MANUAL
    assert _row(db, item)["reason"] == "not_found"


def test_a_title_only_matches_papers_the_uploader_can_see(
    db: TestDatabase, database: Database, alice: MemberViewer, bob: MemberViewer
) -> None:
    # 乙私下匯入的論文（全實驗室看不到）不會變成甲的候選。
    store = FakeObjectStore()
    bob_item = _item(database, store, bob, declared=False, doi="10.1/private")
    lookup = FakeLookup({"10.1/private": _found(_parsed("10.1/private"))})
    assert _match(database, _setup(store, lookup), bob_item) is MatchOutcome.MATCHED
    item = _item(database, store, alice, declared=False, doi=None)

    assert _match(database, _setup(store, lookup), item) is MatchOutcome.NEEDS_MANUAL


def test_the_candidate_is_the_single_most_similar_visible_unexcluded_paper(
    db: TestDatabase, database: Database, alice: MemberViewer
) -> None:
    """候選只取最像的一篇；同分照論文 ID（順序固定）；被排除的非研究文章不當候選。"""
    near = _tracked(database, "10.1/near", title=TITLE.replace("App", "Game"))
    store = FakeObjectStore()
    item = _item(database, store, alice, declared=False, doi=None)
    assert _match(database, _setup(store, FakeLookup()), item) is MatchOutcome.NEEDS_CONFIRM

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
    app_sql(db, "DELETE FROM library_item WHERE owner_id = %s", alice.member_id)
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

    app_sql(db, "DELETE FROM library_item WHERE owner_id = %s", alice.member_id)

    assert _sees(database, bob, paper_id)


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
    # 甲查資料庫時看不到乙的私人論文，所以照樣問外部；結果與日誌的樣子都一樣。
    assert lookup.sent == [doi, doi]
    assert _paper_count(db) == 1
    assert [(e["event"], sorted(e)) for e in first_logs] == [
        (e["event"], sorted(e)) for e in second_logs
    ]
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


def test_quota_invariant_after_identify_and_match(
    db: TestDatabase, database: Database, alice: MemberViewer
) -> None:
    # 真的辨認（讀頁數用假的讀檔函式）＋對論文：每一份最後不是建了 `pdf_file`（算一次）就是放掉；
    # 算進配額的總量不超過配額。
    _tracked(database, "10.1/q")
    store = FakeObjectStore()
    enqueued: list[uuid.UUID] = []

    def enqueue(job: JobSpec, ids: Any) -> bool:
        assert job is MATCH_UPLOAD
        enqueued.append(ids["upload_item_id"])
        return True

    def read(_store: Any, _key: str) -> PdfHead:
        return PdfHead(doi="10.1/q", title=TITLE, page_count=2)

    identify = IdentifySetup(config=SMALL, object_store=store, read_head=read, prefix=PREFIX)
    items = []
    for n in range(3):
        item_id = uuid.uuid7()
        with database.transaction() as connection:
            made = create_upload_batch(
                connection, owner_id=alice.member_id, declared=True, share_out_of_scope=False
            )
            create_upload_item(
                connection,
                item_id=item_id,
                batch_id=made.id,
                owner_id=alice.member_id,
                sha256=f"{n}" * 64,
                size_bytes=MIB,
                original_filename="x.pdf",
            )
            assert update_upload_item_stored(connection, item_id)
        store.put(stored_key(alice, item_id), b"%PDF-1.7", content_type="application/pdf")
        items.append(item_id)
        assert identify_and_queue_match(SystemViewer(), database, identify, enqueue, item_id)
    assert enqueued == items

    outcomes = [_match(database, _setup(store, FakeLookup(), config=SMALL), i) for i in items]

    # 第一份建 `pdf_file`；第二、三份是同一篇、內容不同 → 等確認取代（不算進配額）。
    assert outcomes == [
        MatchOutcome.MATCHED,
        MatchOutcome.REPLACE_CONFIRM,
        MatchOutcome.REPLACE_CONFIRM,
    ]
    ((counted,),) = app_sql(
        db,
        "SELECT COALESCE(sum(u.size_bytes), 0) FROM pdf_file f"
        " JOIN upload_item u ON u.id = f.object_id WHERE f.deleted_at IS NULL",
    )
    assert counted <= SMALL.quota_bytes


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

    assert sorted(results) == sorted([MatchOutcome.MATCHED, MatchOutcome.OVER_QUOTA])
    assert len(_pdf_files(db, alice)) == 1


# --- ADR-0013「一次傳多份的測試情境」從「第 1 份認出…」起 ---------------------------------------


def _counted(database: Database, owner: MemberViewer) -> int:
    with database.transaction() as connection:
        return count_upload_quota(SystemViewer(), connection, owner_id=owner.member_id).counted


def test_the_multi_upload_table_from_the_first_recognition(
    db: TestDatabase, database: Database, alice: MemberViewer
) -> None:
    # 配額 1,500 MB、寬限 50 MB（`config/uploads.yaml`）；已經算進配額的 1,480 MB：其中 25 MB 是
    # 同一篇（10.1/old）的舊 PDF，其餘 1,455 MB 是停在 `failed` 的項目。三份各 30 MB、都勾了聲明，
    # 收檔那三列是 Story 6.2 的測試（`test_upload_receive.py`）；這裡從辨認之後開始。
    assert (CONFIG.quota_mib, CONFIG.grace_mib) == (1500, 50)
    store = FakeObjectStore()
    setup = _setup(store, FakeLookup())
    _tracked(database, "10.1/old")
    _tracked(database, "10.1/second", title=OTHER_TITLE)
    _tracked(database, "10.1/third", title="Third Paper About Something Else Entirely")
    old = _item(database, store, alice, declared=True, doi="10.1/old", size=25 * MIB)
    assert _match(database, setup, old) is MatchOutcome.MATCHED
    counted_item(database, alice, mib=1455, status=UploadStatus.FAILED)
    assert _counted(database, alice) == 1480 * MIB
    first = _item(
        database, store, alice, declared=True, doi="10.1/old", size=30 * MIB, sha="1" * 64
    )
    second = _item(
        database, store, alice, declared=True, doi="10.1/second", size=30 * MIB, sha="2" * 64
    )

    # 第 1 份認出是同一篇的新版本：不檢查，`replace_confirm`；已用不變、兩個物件都在。
    assert _match(database, setup, first) is MatchOutcome.REPLACE_CONFIRM
    assert _counted(database, alice) == 1480 * MIB
    assert {stored_key(alice, old), stored_key(alice, first)} <= set(store.objects)

    # 第 2 份認出是新的一篇：1,480 ＋ 30 ＞ 1,500 → `over_quota`、物件刪掉；已用不變。
    assert _match(database, setup, second) is MatchOutcome.OVER_QUOTA
    assert stored_key(alice, second) not in store.objects
    assert _row(db, second)["released"] is not None
    assert _counted(database, alice) == 1480 * MIB

    # 「第 1 份按確認取代」是 Story 6.5 的動作（這一輪沒有）；之後再傳的第 3 份認出是新的一篇：
    # 已用（沒取代時 1,480，取代後 1,485）＋ 30 都超過 1,500 → `over_quota`、物件刪掉。
    third = _item(
        database, store, alice, declared=True, doi="10.1/third", size=30 * MIB, sha="3" * 64
    )
    assert _match(database, setup, third) is MatchOutcome.OVER_QUOTA
    assert stored_key(alice, third) not in store.objects
    assert _counted(database, alice) == 1480 * MIB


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
    counted_item(database, alice, mib=1455, status=UploadStatus.FAILED)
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
    assert _counted(database, alice) == 1485 * MIB
    assert stored_key(alice, old) not in store.objects
    assert stored_key(alice, first) in store.objects

    # 之後再傳第 3 份、認出是新的一篇：1,485 ＋ 30 ＝ 1,515 ＞ 1,500 → `over_quota`、物件刪掉。
    third = _item(
        database, store, alice, declared=True, doi="10.1/third", size=30 * MIB, sha="3" * 64
    )
    assert _match(database, setup, third) is MatchOutcome.OVER_QUOTA
    assert stored_key(alice, third) not in store.objects
    assert _counted(database, alice) == 1485 * MIB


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
