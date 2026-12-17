"""Crossref 的資料怎麼寫進論文、`radar reparse` 遇到 Crossref 的原始資料（Story 6.4a、ADR-0082），
對真的 PostgreSQL。

- `upsert_by_external_id` 收 Crossref 的資料：DOI 沒有主人時新增（`openalex_fetched_at` 是 NULL、
  沒有摘要）；DOI 已經屬於某一篇時什麼都不寫、回 `stale`（不論那篇有沒有 OpenAlex 的資料、
  Crossref 的資料新不新）。之後 OpenAlex 的資料照常補上（書目、OpenAlex ID、摘要）。
- `reparse_papers` 只讀 OpenAlex 的原始資料：Crossref 的 `raw_fetch` 列與物件不讀、不算進
  `raw_keys`，Crossref 新增的論文不動。

資料都是這裡自己造的。
"""

import json
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from radar.adapters.fake import FakeObjectStore
from radar.domain.domain_config import ExclusionRulesConfig
from radar.domain.papers import AbstractSource, PaperOrigin, ParsedPaper, UpsertOutcome
from radar.domain.raw_records import RawRecord, RawSource, compress_raw
from radar.domain.scope import ScopeSettings
from radar.domain.storage_keys import RAW_CONTENT_TYPE, raw_object_key
from radar.domain.viewer import SystemViewer
from radar.repo.db import Database
from radar.repo.papers import upsert_by_external_id
from radar.repo.raw_fetches import create_raw_fetches
from radar.services.reparse import ReparseResult, reparse_papers
from tests.database import APP_ROLE, TestDatabase, migrate

T1 = datetime(2026, 12, 1, 3, 0, tzinfo=UTC)
T2 = T1 + timedelta(days=7)
DOI = "10.1234/test.0001"
TRACKED_ISSN = "0276-7783"
SCOPE = ScopeSettings(frozenset({TRACKED_ISSN}))
RULES = ExclusionRulesConfig(rules=())


@pytest.fixture
def writes_db(fresh_database: TestDatabase) -> TestDatabase:
    migrate(fresh_database)
    return fresh_database


@pytest.fixture
def database(writes_db: TestDatabase) -> Database:
    return Database(writes_db.app_url, connect_timeout=5, pool_size=2)


def _crossref(**changes: Any) -> ParsedPaper:
    values: dict[str, Any] = {
        "source": "crossref",
        "fetched_at": T1,
        "doi": DOI,
        "openalex_id": None,
        "title": "Crossref Title",
        "journal_issn_l": TRACKED_ISSN,
        "publication_year": 2021,
        "authors": ("Ada Example",),
        "volume": "1",
    }
    values.update(changes)
    return ParsedPaper.model_validate(values)


def _openalex(**changes: Any) -> ParsedPaper:
    values: dict[str, Any] = {
        "source": "openalex",
        "fetched_at": T1,
        "doi": DOI,
        "openalex_id": "W7",
        "title": "OpenAlex Title",
        "journal_issn_l": TRACKED_ISSN,
        "publication_year": 2021,
        "abstract": "OpenAlex abstract.",
        "abstract_source": AbstractSource.OPENALEX,
        "cited_by_count": 3,
    }
    values.update(changes)
    return ParsedPaper.model_validate(values)


def _upsert(database: Database, paper: ParsedPaper) -> Any:
    with database.transaction() as connection:
        return upsert_by_external_id(
            connection, paper, origin=PaperOrigin.IMPORT, excluded_reason=None, scope=SCOPE
        )


def _rows(db: TestDatabase, sql: str, *params: object) -> list[tuple[Any, ...]]:
    with db.connect(APP_ROLE) as connection:
        return connection.execute(sql, params).fetchall()


def _paper(db: TestDatabase) -> list[tuple[Any, ...]]:
    return _rows(
        db,
        "SELECT title, openalex_fetched_at, authors, volume, cited_by_count, source_hash,"
        " updated_at FROM paper",
    )


def _identifiers(db: TestDatabase) -> set[tuple[str, str]]:
    return {
        (scheme, value) for scheme, value in _rows(db, "SELECT scheme, value_norm FROM external_id")
    }


# --- 寫入規則 -----------------------------------------------------------------------------------


def test_crossref_creates_a_new_paper_without_openalex_data(
    writes_db: TestDatabase, database: Database
) -> None:
    paper = _crossref()

    result = _upsert(database, paper)

    assert result.outcome is UpsertOutcome.CREATED
    [(title, fetched_at, authors, volume, cited, source_hash, _)] = _paper(writes_db)
    assert (title, fetched_at, authors, volume, cited) == (
        "Crossref Title",
        None,
        ["Ada Example"],
        "1",
        None,
    )
    assert source_hash == paper.source_hash
    assert _identifiers(writes_db) == {("doi", DOI)}
    assert _rows(writes_db, "SELECT count(*) FROM paper_abstract") == [(0,)]
    assert _rows(writes_db, "SELECT in_scope, demo_eligible FROM paper") == [(True, False)]


@pytest.mark.parametrize("crossref_fetched_at", [T1 - timedelta(days=30), T2 + timedelta(days=30)])
def test_crossref_never_overwrites_an_openalex_paper(
    writes_db: TestDatabase, database: Database, crossref_fetched_at: datetime
) -> None:
    created = _upsert(database, _openalex())
    before = _paper(writes_db)
    abstracts = _rows(writes_db, "SELECT source, content, is_current FROM paper_abstract")

    result = _upsert(database, _crossref(fetched_at=crossref_fetched_at, title="Other"))

    assert result.outcome is UpsertOutcome.STALE
    assert result.paper_id == created.paper_id
    assert _paper(writes_db) == before
    assert _rows(writes_db, "SELECT source, content, is_current FROM paper_abstract") == abstracts
    assert _identifiers(writes_db) == {("doi", DOI), ("openalex", "W7")}


def test_crossref_does_not_update_its_own_paper_either(
    writes_db: TestDatabase, database: Database
) -> None:
    _upsert(database, _crossref())
    before = _paper(writes_db)

    result = _upsert(database, _crossref(fetched_at=T2, title="Newer Crossref Title"))

    assert result.outcome is UpsertOutcome.STALE
    assert _paper(writes_db) == before


def test_openalex_later_fills_in_a_crossref_paper(
    writes_db: TestDatabase, database: Database
) -> None:
    created = _upsert(database, _crossref(fetched_at=T2))

    result = _upsert(database, _openalex(fetched_at=T1))

    assert result.outcome is UpsertOutcome.UPDATED
    assert result.paper_id == created.paper_id
    [(title, fetched_at, _, _, cited, _, _)] = _paper(writes_db)
    assert (title, fetched_at, cited) == ("OpenAlex Title", T1, 3)
    assert _identifiers(writes_db) == {("doi", DOI), ("openalex", "W7")}
    assert _rows(writes_db, "SELECT source, content, is_current FROM paper_abstract") == [
        ("openalex", "OpenAlex abstract.", True)
    ]


def test_crossref_paper_is_not_in_scope_without_a_tracked_journal(
    writes_db: TestDatabase, database: Database
) -> None:
    _upsert(database, _crossref(journal_issn_l=None))

    assert _rows(writes_db, "SELECT in_scope, lab_visible FROM paper") == [(False, False)]


# --- reparse 遇到 Crossref 的原始資料 ----------------------------------------------------------


class RecordingStore(FakeObjectStore):
    def __init__(self) -> None:
        super().__init__()
        self.gets: list[str] = []

    def get(self, key: str) -> bytes:
        self.gets.append(key)
        return super().get(key)


def _seed_raw(database: Database, store: FakeObjectStore, record: RawRecord) -> None:
    key = raw_object_key(record.source, record.sha256)
    store.objects[key] = compress_raw(record.content)
    store.content_types[key] = RAW_CONTENT_TYPE
    with database.transaction() as connection:
        create_raw_fetches(connection, [record])


def test_reparse_skips_crossref_raw_data(writes_db: TestDatabase, database: Database) -> None:
    store = RecordingStore()
    work = {
        "id": "https://openalex.org/W7",
        "doi": f"https://doi.org/{DOI}",
        "title": "OpenAlex Title (reparsed)",
        "publication_year": 2021,
        "primary_location": {"source": {"issn_l": TRACKED_ISSN}},
    }
    openalex_record = RawRecord(RawSource.OPENALEX, "W7", json.dumps(work).encode(), T1)
    _seed_raw(database, store, openalex_record)
    _upsert(database, _openalex())
    crossref_body = json.dumps(
        {"status": "ok", "message-type": "work", "message": {"DOI": "10.1234/other"}}
    ).encode()
    crossref_record = RawRecord(RawSource.CROSSREF, "10.1234/other", crossref_body, T1)
    _seed_raw(database, store, crossref_record)
    _upsert(database, _crossref(doi="10.1234/other", title="Crossref Only"))
    crossref_before = _rows(
        writes_db, "SELECT title, updated_at FROM paper WHERE title = 'Crossref Only'"
    )

    result = reparse_papers(SystemViewer(), database, store, scope=SCOPE, exclusion_rules=RULES)

    assert result == ReparseResult(raw_keys=1, not_in_database=0, staged=1, updated=1, stale=0)
    assert store.gets == [raw_object_key(RawSource.OPENALEX, openalex_record.sha256)]
    assert _rows(writes_db, "SELECT title FROM paper ORDER BY title") == [
        ("Crossref Only",),
        ("OpenAlex Title (reparsed)",),
    ]
    assert (
        _rows(writes_db, "SELECT title, updated_at FROM paper WHERE title = 'Crossref Only'")
        == crossref_before
    )
    assert _rows(writes_db, "SELECT source, external_key FROM raw_fetch ORDER BY source") == [
        ("crossref", "10.1234/other"),
        ("openalex", "W7"),
    ]
