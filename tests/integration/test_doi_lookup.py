"""`services.doi_lookup.lookup_paper_by_doi` 對真的 PostgreSQL＋替身（Story 6.4a、ADR-0082）。

四種結果（找到、兩邊都沒有、暫時查不了、今天額度用完）、OpenAlex 暫時查不了時不改問 Crossref、
額度和每週更新共用、原始資料先存再解析（`raw_fetch`＋物件儲存）、每次嘗試都記 `api_call`、外部
查詢時沒有開著的交易、身分。最後一組用真的 adapter 接 `httpx2.MockTransport`（不連網路）走一遍。
回應都是這裡自己造的書目。
"""

import json
import uuid
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

import httpx2
import pytest
import stamina
from sqlalchemy import Connection

from radar.adapters.crossref import CrossrefSource
from radar.adapters.fake import FakeObjectStore
from radar.adapters.openalex import OpenAlexSource
from radar.domain.doi_lookup import DoiLookupOutcome, DoiLookupResult
from radar.domain.domain_config import CrossrefConfig, OpenAlexConfig, OpenAlexQuota
from radar.domain.identifiers import InvalidIdentifierError
from radar.domain.permissions import PermissionDeniedError
from radar.domain.raw_records import (
    ApiCall,
    PaperSourceError,
    QuotaReachedError,
    RawRecord,
    RawSource,
    SourceLookup,
    decompress_raw,
)
from radar.domain.storage_keys import raw_object_key
from radar.domain.viewer import MemberViewer, SystemViewer
from radar.repo.api_calls import create_api_calls
from radar.repo.db import Database
from radar.services.doi_lookup import lookup_paper_by_doi
from tests.database import APP_ROLE, TestDatabase, migrate

NOW = datetime(2026, 12, 17, 3, 0, tzinfo=UTC)
DOI = "10.1234/test.0001"
TRACKED_ISSN = "0276-7783"
QUOTA = OpenAlexQuota(
    daily_budget_usd=Decimal("1.0"),
    stop_at_ratio=Decimal("0.8"),
    default_request_cost_usd=Decimal("0.0001"),
)
SYSTEM = SystemViewer()


class TrackingDatabase(Database):
    """記下目前有幾個開著的交易。"""

    def __init__(self, url: str) -> None:
        super().__init__(url, connect_timeout=5, pool_size=2)
        self.open_transactions = 0

    @contextmanager
    def transaction(self) -> Iterator[Connection]:
        self.open_transactions += 1
        try:
            with super().transaction() as connection:
                yield connection
        finally:
            self.open_transactions -= 1


@pytest.fixture
def lookup_db(fresh_database: TestDatabase) -> TestDatabase:
    migrate(fresh_database)
    return fresh_database


@pytest.fixture
def database(lookup_db: TestDatabase) -> TrackingDatabase:
    return TrackingDatabase(lookup_db.app_url)


def _call(source: RawSource, status: int | None, cost: str = "0") -> ApiCall:
    return ApiCall(
        source=source,
        operation="lookup_doi" if source is RawSource.OPENALEX else "get_work",
        http_status=status,
        cost_usd=Decimal(cost),
        remaining_usd=None,
        limit_usd=None,
        called_at=NOW,
    )


def _openalex_record(doi: str = DOI, **extra: Any) -> RawRecord:
    work = {
        "id": "https://openalex.org/W7",
        "doi": f"https://doi.org/{doi}",
        "title": "OpenAlex Title",
        "publication_year": 2021,
        **extra,
    }
    return RawRecord(RawSource.OPENALEX, "W7", json.dumps(work).encode(), NOW)


def _crossref_record(title: Any = ("Crossref <i>Title</i>",), doi: str = DOI) -> RawRecord:
    body = {
        "status": "ok",
        "message-type": "work",
        "message": {
            "DOI": doi,
            "title": list(title),
            "ISSN": [TRACKED_ISSN],
            "issued": {"date-parts": [[2020]]},
            "abstract": "<jats:p>not taken</jats:p>",
        },
    }
    return RawRecord(RawSource.CROSSREF, DOI, json.dumps(body).encode(), NOW)


class Recorder:
    """一個來源的替身：照給的結果回、記下被問的 DOI 與當下開著的交易數。"""

    def __init__(
        self, database: TrackingDatabase, outcome: SourceLookup | Exception | None = None
    ) -> None:
        self.database = database
        self.outcome = outcome
        self.asked: list[str] = []
        self.open_during_calls: list[int] = []

    def __call__(self, doi: str) -> SourceLookup:
        self.asked.append(doi)
        self.open_during_calls.append(self.database.open_transactions)
        if self.outcome is None:
            raise AssertionError("這個來源不該被問")
        if isinstance(self.outcome, Exception):
            raise self.outcome
        return self.outcome


class GuardedStore(FakeObjectStore):
    def __init__(self, database: TrackingDatabase) -> None:
        super().__init__()
        self.database = database
        self.open_during_calls: list[int] = []

    def put(self, key: str, data: bytes, *, content_type: str) -> None:
        self.open_during_calls.append(self.database.open_transactions)
        super().put(key, data, content_type=content_type)


def _lookup(
    database: TrackingDatabase,
    store: FakeObjectStore,
    openalex: Callable[[str], SourceLookup],
    crossref: Callable[[str], SourceLookup],
    *,
    doi: str = DOI,
    actor: Any = SYSTEM,
) -> DoiLookupResult:
    return lookup_paper_by_doi(
        actor,
        database,
        store,
        doi,
        openalex=openalex,
        crossref=crossref,
        quota=QUOTA,
        journal_issn_ls=frozenset({TRACKED_ISSN}),
        clock=lambda: NOW,
    )


def _rows(db: TestDatabase, sql: str) -> list[tuple[Any, ...]]:
    with db.connect(APP_ROLE) as connection:
        return connection.execute(sql).fetchall()


def _api_calls(db: TestDatabase) -> list[tuple[Any, ...]]:
    return _rows(db, "SELECT source, operation, http_status FROM api_call ORDER BY id")


def _raw_fetches(db: TestDatabase) -> list[tuple[Any, ...]]:
    return _rows(db, "SELECT source, external_key, sha256 FROM raw_fetch ORDER BY id")


# --- 四種結果 -----------------------------------------------------------------------------------


def test_found_in_openalex_does_not_ask_crossref(
    lookup_db: TestDatabase, database: TrackingDatabase
) -> None:
    record = _openalex_record()
    openalex = Recorder(database, SourceLookup(record, (_call(RawSource.OPENALEX, 200, "0.0001"),)))
    crossref = Recorder(database)
    store = GuardedStore(database)

    result = _lookup(database, store, openalex, crossref)

    assert result.outcome is DoiLookupOutcome.FOUND
    assert result.source is RawSource.OPENALEX
    assert result.paper is not None
    assert (result.paper.source, result.paper.doi, result.paper.openalex_id) == (
        "openalex",
        DOI,
        "W7",
    )
    assert result.paper.title == "OpenAlex Title"
    assert openalex.asked == [DOI]
    assert crossref.asked == []
    assert _api_calls(lookup_db) == [("openalex", "lookup_doi", 200)]
    assert _raw_fetches(lookup_db) == [("openalex", "W7", record.sha256)]
    key = raw_object_key(RawSource.OPENALEX, record.sha256)
    assert decompress_raw(store.objects[key]) == record.content


def test_not_in_openalex_but_in_crossref(
    lookup_db: TestDatabase, database: TrackingDatabase
) -> None:
    record = _crossref_record()
    openalex = Recorder(database, SourceLookup(None, (_call(RawSource.OPENALEX, 200),)))
    crossref = Recorder(database, SourceLookup(record, (_call(RawSource.CROSSREF, 200),)))
    store = GuardedStore(database)

    result = _lookup(database, store, openalex, crossref)

    assert result.outcome is DoiLookupOutcome.FOUND
    assert result.source is RawSource.CROSSREF
    assert result.paper is not None
    assert result.paper.source == "crossref"
    assert result.paper.title == "Crossref Title"
    assert result.paper.journal_issn_l == TRACKED_ISSN
    assert result.paper.abstract is None
    assert crossref.asked == [DOI]
    assert _api_calls(lookup_db) == [
        ("openalex", "lookup_doi", 200),
        ("crossref", "get_work", 200),
    ]
    assert _raw_fetches(lookup_db) == [("crossref", DOI, record.sha256)]
    assert raw_object_key(RawSource.CROSSREF, record.sha256) in store.objects


def test_in_neither_is_not_found(lookup_db: TestDatabase, database: TrackingDatabase) -> None:
    openalex = Recorder(database, SourceLookup(None, (_call(RawSource.OPENALEX, 200),)))
    crossref = Recorder(database, SourceLookup(None, (_call(RawSource.CROSSREF, 404),)))
    store = FakeObjectStore()

    result = _lookup(database, store, openalex, crossref)

    assert result == DoiLookupResult(DoiLookupOutcome.NOT_FOUND)
    assert _api_calls(lookup_db) == [
        ("openalex", "lookup_doi", 200),
        ("crossref", "get_work", 404),
    ]
    assert _raw_fetches(lookup_db) == []
    assert store.puts == []


def test_openalex_failure_is_unavailable_and_crossref_is_not_asked(
    lookup_db: TestDatabase, database: TrackingDatabase
) -> None:
    calls = (_call(RawSource.OPENALEX, 503, "0.0001"), _call(RawSource.OPENALEX, None))
    openalex = Recorder(database, PaperSourceError("嘗試 2 次仍失敗（HTTP 503）", calls=calls))
    crossref = Recorder(database)

    result = _lookup(database, FakeObjectStore(), openalex, crossref)

    assert result == DoiLookupResult(DoiLookupOutcome.UNAVAILABLE)
    assert crossref.asked == []
    assert _api_calls(lookup_db) == [
        ("openalex", "lookup_doi", 503),
        ("openalex", "lookup_doi", None),
    ]


def test_crossref_failure_is_unavailable(
    lookup_db: TestDatabase, database: TrackingDatabase
) -> None:
    openalex = Recorder(database, SourceLookup(None, (_call(RawSource.OPENALEX, 200),)))
    failed = (_call(RawSource.CROSSREF, 429), _call(RawSource.CROSSREF, 429))
    crossref = Recorder(database, PaperSourceError("回應太大", calls=failed))

    result = _lookup(database, FakeObjectStore(), openalex, crossref)

    assert result == DoiLookupResult(DoiLookupOutcome.UNAVAILABLE)
    assert _api_calls(lookup_db) == [
        ("openalex", "lookup_doi", 200),
        ("crossref", "get_work", 429),
        ("crossref", "get_work", 429),
    ]


def test_quota_already_used_today_asks_nobody(
    lookup_db: TestDatabase, database: TrackingDatabase
) -> None:
    with database.transaction() as connection:
        create_api_calls(connection, [_call(RawSource.OPENALEX, 200, "0.8")])
    openalex, crossref = Recorder(database), Recorder(database)

    result = _lookup(database, FakeObjectStore(), openalex, crossref)

    assert result == DoiLookupResult(DoiLookupOutcome.QUOTA_EXHAUSTED)
    assert openalex.asked == []
    assert crossref.asked == []


def test_quota_just_below_the_line_still_asks(
    lookup_db: TestDatabase, database: TrackingDatabase
) -> None:
    with database.transaction() as connection:
        create_api_calls(connection, [_call(RawSource.OPENALEX, 200, "0.7999")])
    openalex = Recorder(database, SourceLookup(None, ()))
    crossref = Recorder(database, SourceLookup(None, ()))

    result = _lookup(database, FakeObjectStore(), openalex, crossref)

    assert result.outcome is DoiLookupOutcome.NOT_FOUND
    assert openalex.asked == [DOI]


def test_quota_reached_during_retries_is_quota_exhausted(
    lookup_db: TestDatabase, database: TrackingDatabase
) -> None:
    calls = (_call(RawSource.OPENALEX, 429),)
    openalex = Recorder(database, QuotaReachedError("HTTP 429，額度到了", calls=calls))
    crossref = Recorder(database)

    result = _lookup(database, FakeObjectStore(), openalex, crossref)

    assert result == DoiLookupResult(DoiLookupOutcome.QUOTA_EXHAUSTED)
    assert crossref.asked == []
    assert _api_calls(lookup_db) == [("openalex", "lookup_doi", 429)]


# --- 先存再解析 ---------------------------------------------------------------------------------


def test_raw_is_stored_even_when_parsing_fails(
    lookup_db: TestDatabase, database: TrackingDatabase
) -> None:
    broken = RawRecord(RawSource.OPENALEX, "W7", b'{"id": "https://openalex.org/W7"}', NOW)
    openalex = Recorder(database, SourceLookup(broken, (_call(RawSource.OPENALEX, 200),)))
    crossref = Recorder(database)
    store = FakeObjectStore()

    result = _lookup(database, store, openalex, crossref)

    assert result == DoiLookupResult(DoiLookupOutcome.UNAVAILABLE)
    assert crossref.asked == []
    assert _raw_fetches(lookup_db) == [("openalex", "W7", broken.sha256)]
    assert raw_object_key(RawSource.OPENALEX, broken.sha256) in store.objects


def test_parsed_doi_that_differs_is_unavailable(
    lookup_db: TestDatabase, database: TrackingDatabase
) -> None:
    record = _openalex_record(doi="10.1234/other")
    openalex = Recorder(database, SourceLookup(record, (_call(RawSource.OPENALEX, 200),)))

    result = _lookup(database, FakeObjectStore(), openalex, Recorder(database))

    assert result == DoiLookupResult(DoiLookupOutcome.UNAVAILABLE)
    assert len(_raw_fetches(lookup_db)) == 1


def test_crossref_title_empty_after_cleaning_is_not_found_but_raw_is_kept(
    lookup_db: TestDatabase, database: TrackingDatabase
) -> None:
    record = _crossref_record(title=["<i> </i>"])
    openalex = Recorder(database, SourceLookup(None, ()))
    crossref = Recorder(database, SourceLookup(record, (_call(RawSource.CROSSREF, 200),)))

    result = _lookup(database, FakeObjectStore(), openalex, crossref)

    assert result == DoiLookupResult(DoiLookupOutcome.NOT_FOUND)
    assert _raw_fetches(lookup_db) == [("crossref", DOI, record.sha256)]


def test_same_content_twice_is_put_once(
    lookup_db: TestDatabase, database: TrackingDatabase
) -> None:
    record = _crossref_record()
    later = RawRecord(RawSource.CROSSREF, DOI, record.content, NOW.replace(hour=4))
    store = FakeObjectStore()
    for found in (record, later):
        _lookup(
            database,
            store,
            Recorder(database, SourceLookup(None, ())),
            Recorder(database, SourceLookup(found, ())),
        )

    assert len(store.puts) == 1
    assert len(_raw_fetches(lookup_db)) == 2


# --- 交易、身分、輸入 ---------------------------------------------------------------------------


def test_no_transaction_is_open_during_external_calls(
    lookup_db: TestDatabase, database: TrackingDatabase
) -> None:
    openalex = Recorder(database, SourceLookup(None, (_call(RawSource.OPENALEX, 200),)))
    crossref = Recorder(
        database, SourceLookup(_crossref_record(), (_call(RawSource.CROSSREF, 200),))
    )
    store = GuardedStore(database)

    _lookup(database, store, openalex, crossref)

    assert openalex.open_during_calls == [0]
    assert crossref.open_during_calls == [0]
    assert store.open_during_calls == [0]


def test_member_cannot_look_up(lookup_db: TestDatabase, database: TrackingDatabase) -> None:
    member = MemberViewer(member_id=uuid.uuid7(), is_admin=False)
    openalex, crossref = Recorder(database), Recorder(database)

    with pytest.raises(PermissionDeniedError):
        _lookup(database, FakeObjectStore(), openalex, crossref, actor=member)
    assert _api_calls(lookup_db) == []


def test_doi_is_normalized_before_asking(
    lookup_db: TestDatabase, database: TrackingDatabase
) -> None:
    openalex = Recorder(database, SourceLookup(None, ()))
    crossref = Recorder(database, SourceLookup(None, ()))

    _lookup(
        database, FakeObjectStore(), openalex, crossref, doi="https://doi.org/10.1234/TEST.0001"
    )

    assert openalex.asked == [DOI]
    assert crossref.asked == [DOI]
    with pytest.raises(InvalidIdentifierError):
        _lookup(database, FakeObjectStore(), openalex, crossref, doi="not a doi")
    assert len(openalex.asked) == 1


# --- 真的 adapter 接 MockTransport --------------------------------------------------------------


@pytest.fixture
def no_retry_wait() -> Iterator[None]:
    with stamina.set_testing(True, attempts=100, cap=True):
        yield


def _openalex_source(handler: Callable[[httpx2.Request], httpx2.Response]) -> OpenAlexSource:
    config = OpenAlexConfig.model_validate(
        {
            "base_url": "https://api.openalex.example",
            "per_page": 100,
            "requests_per_second": 5,
            "timeout_seconds": 30,
            "retry": {
                "attempts": 2,
                "wait_initial_seconds": 1,
                "wait_max_seconds": 30,
                "wait_jitter_seconds": 0,
                "retry_after_max_seconds": 120,
            },
            "quota": {
                "daily_budget_usd": "1.0",
                "stop_at_ratio": "0.8",
                "default_request_cost_usd": "0.0001",
            },
        }
    )
    return OpenAlexSource(
        "test-key",
        config,
        transport=httpx2.MockTransport(handler),
        sleep=lambda _s: None,
        clock=lambda: NOW,
    )


def _crossref_source(handler: Callable[[httpx2.Request], httpx2.Response]) -> CrossrefSource:
    config = CrossrefConfig.model_validate(
        {
            "base_url": "https://api.crossref.example",
            "requests_per_second": 1,
            "timeout_seconds": 20,
            "max_response_bytes": 65536,
            "user_agent": "doi-lookup/1.0",
            "retry": {
                "attempts": 2,
                "wait_initial_seconds": 1,
                "wait_max_seconds": 30,
                "wait_jitter_seconds": 0,
                "retry_after_max_seconds": 120,
            },
        }
    )
    return CrossrefSource(
        config, transport=httpx2.MockTransport(handler), sleep=lambda _s: None, clock=lambda: NOW
    )


@pytest.mark.usefixtures("no_retry_wait")
def test_real_adapters_openalex_empty_then_crossref_found(
    lookup_db: TestDatabase, database: TrackingDatabase
) -> None:
    crossref_body = _crossref_record().content

    def openalex_handler(_request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(200, json={"meta": {"count": 0}, "results": []})

    def crossref_handler(_request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(200, content=crossref_body)

    with (
        _openalex_source(openalex_handler) as openalex,
        _crossref_source(crossref_handler) as crossref,
    ):
        result = _lookup(database, FakeObjectStore(), openalex.lookup_doi, crossref.lookup_doi)

    assert result.outcome is DoiLookupOutcome.FOUND
    assert result.source is RawSource.CROSSREF
    assert _api_calls(lookup_db) == [
        ("openalex", "lookup_doi", 200),
        ("crossref", "get_work", 200),
    ]
    assert _rows(lookup_db, "SELECT cost_usd FROM api_call WHERE source = 'crossref'") == [
        (Decimal(0),)
    ]


@pytest.mark.usefixtures("no_retry_wait")
def test_real_adapters_openalex_down_never_reaches_crossref(
    lookup_db: TestDatabase, database: TrackingDatabase
) -> None:
    crossref_requests: list[httpx2.Request] = []

    def openalex_handler(_request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(503)

    def crossref_handler(request: httpx2.Request) -> httpx2.Response:
        crossref_requests.append(request)
        return httpx2.Response(404)

    with (
        _openalex_source(openalex_handler) as openalex,
        _crossref_source(crossref_handler) as crossref,
    ):
        result = _lookup(database, FakeObjectStore(), openalex.lookup_doi, crossref.lookup_doi)

    assert result == DoiLookupResult(DoiLookupOutcome.UNAVAILABLE)
    assert crossref_requests == []
    assert _api_calls(lookup_db) == [
        ("openalex", "lookup_doi", 503),
        ("openalex", "lookup_doi", 503),
    ]
