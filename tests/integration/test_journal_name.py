"""期刊名稱與文獻庫的出處（ADR-0083）對真的 PostgreSQL：

- 存：每週更新（新增與更新既有的）、`reparse`、上傳對論文（OpenAlex 有、Crossref 沒有）、手填書目
  （不寫）。這次的資料沒有名稱就改成空的；比較舊的資料什麼都不寫。只有名稱變了不算「來源變了」。
  名稱壞掉的那一篇照樣寫進來，同一批的其他篇不受影響。換版前抓好的暫存列沒有名稱這一欄，套用照樣
  發布。重跑一次結果一樣。
- 讀：我的文獻庫的清單、加入、移出、復原：追蹤範圍外的回期刊名稱、手填書目回成員填的出處、追蹤的期刊
  與沒有名稱的回 null；一整頁一句，不是每篇一句。
- 別人讀不到手填的出處與私下匯入的論文，也不能拿論文 ID 問出處；管理者也一樣。
- 日誌沒有名稱（被丟掉的壞名稱也沒有）與出處；示範站的匯出沒有。

論文、名稱、出處都是測試自己編的。
"""

import contextlib
import json
import uuid
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from structlog.testing import capture_logs

import radar.entrypoints.worker.tasks as worker_tasks
from radar.adapters.fake import FakeObjectStore, FakePaperSource
from radar.domain.domain_config import ExclusionRulesConfig
from radar.domain.library import AddedVia, LibraryPaperVenue
from radar.domain.papers import PaperOrigin, ParsedPaper, UpsertOutcome, UpsertResult
from radar.domain.parsers.crossref import parse_crossref_work
from radar.domain.parsers.openalex import parse_openalex_work
from radar.domain.raw_records import RawRecord, RawSource, compress_raw
from radar.domain.scope import ScopeSettings
from radar.domain.staging import StagingItem, StagingKind
from radar.domain.storage_keys import RAW_CONTENT_TYPE, raw_object_key
from radar.domain.uploads import ManualEntry
from radar.domain.viewer import MemberViewer, SystemViewer
from radar.repo.db import Database
from radar.repo.ingest_staging import upsert_staged_papers
from radar.repo.library import create_library_item
from radar.repo.papers import create_manual, find_library_paper_venues, upsert_by_external_id
from radar.repo.raw_fetches import create_raw_fetches
from radar.services.reparse import reparse_papers
from radar.services.uploads import MatchOutcome
from tests.database import ROOT, TestDatabase, migrate
from tests.demo_export_support import preview_specs, publish_snapshots, seed_papers
from tests.demo_works import demo_work
from tests.integration.test_demo_export import _all_text, _export, _files, _keys
from tests.integration.test_library_api import NOT_FOUND, Api, CountingDatabase
from tests.integration.test_upload_match import FakeLookup, _found, _item, _match, _setup
from tests.integration.test_weekly_update_task import _fetching_run, _status, _task
from tests.integration.upload_support import new_member
from tests.llm_support import execute

TRACKED = "0276-7783"
OUTSIDE = "9999-9994"
SCOPE = ScopeSettings(frozenset({TRACKED}))
T1 = datetime(2026, 12, 14, 2, 0, tzinfo=UTC)
T2 = T1 + timedelta(days=7)
NAME = "Journal of Canary Name 7d1f"
VENUE = "Fake Thesis Venue Canary 41ab"
REJECTED = "Rejected Canary 52fe"
MANUAL_TITLE = "Fake Manual Entry Canary 88c2"


@pytest.fixture
def db(fresh_database: TestDatabase) -> TestDatabase:
    migrate(fresh_database)
    return fresh_database


@pytest.fixture
def database(db: TestDatabase) -> Database:
    return Database(db.app_url, connect_timeout=5, pool_size=4)


def _content(number: int, name: object, *, issn_l: str = TRACKED) -> bytes:
    """一篇編的 work；`name` 是主要來源的 `display_name`（落單的代理字元寫成 `\\ud800`）。"""
    work = demo_work(number, issn_l=issn_l)
    work["primary_location"]["source"]["display_name"] = name
    return json.dumps(work).encode("ascii")


def _parse(
    number: int, name: object, *, issn_l: str = TRACKED, fetched_at: datetime = T1
) -> ParsedPaper:
    return parse_openalex_work(_content(number, name, issn_l=issn_l), fetched_at=fetched_at)


def _parse_crossref(doi: str) -> ParsedPaper:
    """一篇編的 Crossref 回應，`container-title` 有期刊名稱，經正式的解析函式。"""
    message = {
        "DOI": doi,
        "title": ["A Made Up Crossref Study"],
        "container-title": [NAME],
        "issued": {"date-parts": [[2024]]},
        "type": "journal-article",
    }
    body = {"status": "ok", "message-type": "work", "message": message}
    paper = parse_crossref_work(
        json.dumps(body).encode(), doi=doi, fetched_at=T1, journal_issn_ls=frozenset({TRACKED})
    )
    assert paper is not None
    return paper


def _write(
    database: Database, paper: ParsedPaper, origin: PaperOrigin = PaperOrigin.TRACKED
) -> UpsertResult:
    with database.transaction() as connection:
        return upsert_by_external_id(
            connection, paper, origin=origin, excluded_reason=None, scope=SCOPE
        )


def _names(db: TestDatabase) -> dict[str, str | None]:
    return dict(execute(db, "SELECT title, journal_name FROM paper"))


def _name_of(db: TestDatabase, paper_id: uuid.UUID) -> str | None:
    ((name,),) = execute(db, "SELECT journal_name FROM paper WHERE id = %s", paper_id)
    return None if name is None else str(name)


# --- 存 ------------------------------------------------------------------------------------------


def test_each_write_replaces_the_name_and_an_older_one_writes_nothing(
    db: TestDatabase, database: Database
) -> None:
    created = _write(database, _parse(1, None))
    assert _name_of(db, created.paper_id) is None

    named = _write(database, _parse(1, NAME))
    assert (named.outcome, named.source_changed) == (UpsertOutcome.UPDATED, False)
    assert _name_of(db, created.paper_id) == NAME
    assert execute(db, "SELECT source_changed_at FROM paper") == [(None,)]

    stale = _write(database, _parse(1, "An Older Name", fetched_at=T1 - timedelta(days=1)))
    assert stale.outcome is UpsertOutcome.STALE
    assert _name_of(db, created.paper_id) == NAME

    # 這次的資料沒有名稱（或名稱不合格）：和授權、出版社一樣整欄覆寫成空的。
    gone = _write(database, _parse(1, "x" * 301, fetched_at=T2))
    assert (gone.outcome, gone.source_changed) == (UpsertOutcome.UPDATED, False)
    assert _name_of(db, created.paper_id) is None


def test_the_longest_name_the_program_keeps_fits_the_database(
    db: TestDatabase, database: Database
) -> None:
    # 程式的上限和資料庫的 CHECK 是同一個數字，都算碼位（中文、表情符號各算一個）。
    names = ("x" * 300, "刊" * 300, "刊" + "\U0001f4d6" * 299)
    for number, name in enumerate(names, start=1):
        assert _name_of(db, _write(database, _parse(number, name)).paper_id) == name


def test_the_weekly_update_stores_names_and_one_bad_name_does_not_stop_the_batch(
    db: TestDatabase, database: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    # 照正式的 register_tasks 跑（OpenAlex 與物件儲存換成替身）：第 1 篇本來就在、沒有名稱。
    known = _write(database, _parse(1, None))
    # 不合格的三種（太長、落單的代理字元、型別不對）都帶記號：捨棄時也不能把原值寫進日誌。
    names: Sequence[object] = (
        NAME,
        f"{REJECTED} long " + "x" * 301,
        f"{REJECTED} \ud800 surrogate",
        "Two\nlines\u202e",
        None,
        5,
        [f"{REJECTED} list"],
    )
    records = [
        RawRecord(RawSource.OPENALEX, f"W8{n:08d}", _content(n, name), T2)
        for n, name in enumerate(names, start=1)
    ]
    source = FakePaperSource({TRACKED: [records]})
    task = _task(db, monkeypatch, ROOT / "config")
    monkeypatch.setattr(
        worker_tasks, "build_paper_source", lambda *_: contextlib.nullcontext(source)
    )
    monkeypatch.setattr(worker_tasks, "build_object_store", lambda *_: FakeObjectStore())
    run_id, _before = _fetching_run(db)

    with capture_logs() as logs:
        task(weekly_run_id=str(run_id))

    assert _status(db, run_id) == "published"
    assert _names(db) == {
        "Made up demo study 1": NAME,
        "Made up demo study 2": None,
        "Made up demo study 3": None,
        "Made up demo study 4": "Two lines",
        "Made up demo study 5": None,
        "Made up demo study 6": None,
        "Made up demo study 7": None,
    }
    assert _name_of(db, known.paper_id) == NAME
    assert logs
    assert NAME not in repr(logs)
    assert "Two lines" not in repr(logs)
    assert REJECTED not in repr(logs)


def test_rows_staged_before_the_name_existed_are_still_published(
    db: TestDatabase, database: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    # 換版前已經抓完、換版後才套用：暫存列的 JSON 沒有 `journal_name` 這個鍵。第 1 篇本來就在。
    known = _write(database, _parse(1, None))
    papers = [_parse(number, NAME, fetched_at=T2) for number in (1, 2)]
    papers[0] = papers[0].model_copy(update={"title": "A Newer Title", "cited_by_count": 9})
    run_id, _before = _fetching_run(db, finished=True)
    with database.transaction() as connection:
        upsert_staged_papers(
            connection,
            kind=StagingKind.WEEKLY_UPDATE,
            batch_id=run_id,
            items=[StagingItem(f"W8{n:08d}", paper, None) for n, paper in enumerate(papers, 1)],
        )
    execute(db, "UPDATE ingest_staging SET parsed = parsed - 'journal_name'")
    assert execute(
        db,
        "SELECT count(*), count(*) FILTER (WHERE jsonb_exists(parsed, 'journal_name'))"
        " FROM ingest_staging",
    ) == [(2, 0)]

    # 照正式的 register_tasks 跑：已經抓完的那一筆不再抓、不建 adapter，直接套用。
    _task(db, monkeypatch, ROOT / "config")(weekly_run_id=str(run_id))

    assert _status(db, run_id) == "published"
    assert execute(db, "SELECT status, weekly_run_id FROM snapshot") == [("published", run_id)]
    assert execute(db, "SELECT count(*) FROM ingest_staging") == [(0,)]
    assert execute(
        db,
        "SELECT title, journal_name, journal_issn_l, publication_year, authors, volume, first_page,"
        " work_type, cited_by_count, source_hash, openalex_fetched_at"
        " FROM paper ORDER BY title",
    ) == [
        (
            paper.title,
            None,
            TRACKED,
            2022,
            ["Test Author"],
            "1",
            "1",
            "article",
            paper.cited_by_count,
            paper.source_hash,
            T2,
        )
        for paper in papers
    ]
    assert execute(db, "SELECT title FROM paper WHERE id = %s", known.paper_id) == [
        ("A Newer Title",)
    ]


def test_reparse_fills_the_name_from_the_stored_raw_data_and_twice_is_the_same(
    db: TestDatabase, database: Database
) -> None:
    # 遷移前就在的論文沒有名稱；reparse 只讀存下的原始資料，不連 OpenAlex。
    paper = _write(database, _parse(1, None)).paper_id
    store = FakeObjectStore()
    record = RawRecord(RawSource.OPENALEX, "W800000001", _content(1, NAME), T1)
    key = raw_object_key("openalex", record.sha256)
    store.objects[key] = compress_raw(record.content)
    store.content_types[key] = RAW_CONTENT_TYPE
    with database.transaction() as connection:
        create_raw_fetches(connection, [record])

    def rows_after_a_run() -> list[tuple[Any, ...]]:
        result = reparse_papers(
            SystemViewer(),
            database,
            store,
            scope=SCOPE,
            exclusion_rules=ExclusionRulesConfig(rules=()),
        )
        assert (result.updated, result.parse_error) == (1, 0)
        return execute(db, "SELECT to_jsonb(paper) - 'updated_at' FROM paper")

    with capture_logs() as logs:
        first = rows_after_a_run()
        second = rows_after_a_run()

    assert _name_of(db, paper) == NAME
    assert first == second
    assert execute(db, "SELECT source_changed_at FROM paper") == [(None,)]
    assert logs
    assert NAME not in repr(logs)


@pytest.mark.parametrize(("source", "expected"), [("openalex", NAME), ("crossref", None)])
def test_an_uploaded_paper_found_outside_keeps_the_name_only_from_openalex(
    db: TestDatabase, database: Database, source: str, expected: str | None
) -> None:
    alice, bob = new_member(db, "測試甲"), new_member(db, "測試乙")
    # 兩個來源的原始內容都有名稱、都經正式的解析函式：OpenAlex 的 `display_name` 存下來，Crossref 的
    # `container-title` 不讀。
    doi = "10.9999/demo.7"
    found = _parse(7, NAME, issn_l=OUTSIDE) if source == "openalex" else _parse_crossref(doi)
    assert found.doi == doi
    store = FakeObjectStore()
    lookup = FakeLookup({doi: _found(found)})
    item = _item(database, store, alice, declared=True, doi=doi)
    stored = "SELECT to_jsonb(paper) - 'updated_at' FROM paper"

    with capture_logs() as logs:
        first = _match(database, _setup(store, lookup), item)
        after_first = execute(db, stored)
        # 重跑同一項不再寫；看不到這一篇的人上傳同一個 DOI 會再查一次：OpenAlex 那組再寫一次、內容
        # 一樣，Crossref 那組只新增、不更新（ADR-0082），DOI 已經有主人就不寫。
        again = _match(database, _setup(store, lookup), item)
        other = _item(database, store, bob, declared=True, doi=doi, sha="b" * 64)
        second = _match(database, _setup(store, lookup), other)

    assert (first, again, second) == (
        MatchOutcome.MATCHED,
        MatchOutcome.SKIPPED,
        MatchOutcome.MATCHED,
    )
    assert lookup.sent == [doi, doi]
    assert execute(db, "SELECT origin, journal_name FROM paper") == [("import", expected)]
    assert execute(db, stored) == after_first
    assert logs
    assert NAME not in repr(logs)


# --- 讀 ------------------------------------------------------------------------------------------


def _put(database: Database, owner_id: uuid.UUID, paper_id: uuid.UUID) -> None:
    with database.transaction() as connection:
        made = create_library_item(
            connection,
            SystemViewer(),
            owner_id=owner_id,
            paper_id=paper_id,
            added_via=AddedVia.UPLOAD,
        )
    assert made is not None


def _manual(database: Database, owner_id: uuid.UUID, venue: str | None) -> uuid.UUID:
    with database.transaction() as connection:
        paper_id = create_manual(
            connection,
            ManualEntry(title=MANUAL_TITLE, authors=(), year=2023, venue=venue, doi=None),
        )
    _put(database, owner_id, paper_id)
    return paper_id


def _scene(database: Database, owner_id: uuid.UUID) -> dict[str, uuid.UUID]:
    """甲的文獻庫六篇：追蹤的期刊（也存了名稱）、追蹤的期刊但不在追蹤範圍（年份太早）、追蹤範圍外有
    名稱與沒有名稱、手填有出處與沒有出處。"""
    imported = PaperOrigin.IMPORT
    old = _parse(2, NAME)
    scene = {
        "tracked": _write(database, _parse(1, NAME)).paper_id,
        "tracked_too_old": _write(
            database, old.model_copy(update={"publication_year": 1990}), imported
        ).paper_id,
        "outside": _write(database, _parse(3, NAME, issn_l=OUTSIDE), imported).paper_id,
        "outside_unnamed": _write(database, _parse(4, None, issn_l=OUTSIDE), imported).paper_id,
    }
    for paper_id in scene.values():
        _put(database, owner_id, paper_id)
    scene["manual"] = _manual(database, owner_id, VENUE)
    scene["manual_without_venue"] = _manual(database, owner_id, None)
    return scene


def _venues(items: list[dict[str, Any]]) -> dict[str, tuple[str | None, str | None]]:
    return {i["paper"]["id"]: (i["paper"]["journal"], i["venue_name"]) for i in items}


def test_the_library_list_gives_the_venue_only_where_there_is_no_journal_key(
    db: TestDatabase, database: Database
) -> None:
    api = Api(database)
    scene = _scene(database, api.owner_id)
    # 場景自己的前提（不是被測的東西）：在追蹤範圍的只有一篇。
    assert execute(db, "SELECT id FROM paper WHERE in_scope") == [(scene["tracked"],)]

    with capture_logs() as logs:
        response = api.list(api.owner_token)

    assert response.status_code == 200, response.text
    found = _venues(response.json()["items"])
    assert {name: found[str(paper_id)] for name, paper_id in scene.items()} == {
        "tracked": ("misq", None),
        "tracked_too_old": ("misq", None),
        "outside": (None, NAME),
        "outside_unnamed": (None, None),
        "manual": (None, VENUE),
        "manual_without_venue": (None, None),
    }
    # 手填的出處只在 `manual_venue`，不會也寫進期刊名稱。
    assert _name_of(db, scene["manual"]) is None
    assert logs
    assert NAME not in repr(logs)
    assert VENUE not in repr(logs)


def test_adding_removing_and_restoring_give_the_same_venue_as_the_list(
    db: TestDatabase, database: Database
) -> None:
    api = Api(database)
    # 全實驗室看得到的追蹤範圍外論文（引用擴展）：一般的「加入」加得進去。
    outside = _write(database, _parse(3, NAME, issn_l=OUTSIDE), PaperOrigin.EXPANSION).paper_id
    tracked = _write(database, _parse(1, NAME)).paper_id
    manual = _manual(database, api.owner_id, VENUE)

    with capture_logs() as logs:
        for paper_id, expected in ((outside, (None, NAME)), (tracked, ("misq", None))):
            for send in (api.add, api.add, api.remove, api.restore, api.restore):
                response = send(paper_id, api.owner_token)
                assert response.status_code == 200, response.text
                assert _venues([response.json()]) == {str(paper_id): expected}
        # 手填書目已經在文獻庫：再加一次、復原都回現在那一筆，帶著成員填的出處。
        for send in (api.add, api.restore):
            response = send(manual, api.owner_token)
            assert response.status_code == 200, response.text
            assert _venues([response.json()]) == {str(manual): (None, VENUE)}

    assert logs
    assert NAME not in repr(logs)
    assert VENUE not in repr(logs)


def test_another_member_never_reads_a_manual_venue_or_a_private_import(
    db: TestDatabase, database: Database
) -> None:
    api = Api(database)
    manual = _manual(database, api.owner_id, VENUE)
    shared = _write(database, _parse(3, NAME, issn_l=OUTSIDE), PaperOrigin.EXPANSION).paper_id
    _put(database, api.owner_id, shared)
    private = _write(database, _parse(5, NAME, issn_l=OUTSIDE), PaperOrigin.IMPORT).paper_id
    _put(database, api.owner_id, private)
    # 場景自己的前提：私下匯入的那一篇有名稱、別人看不到。
    assert execute(
        db, "SELECT origin, lab_visible, journal_name FROM paper WHERE id = %s", private
    ) == [("import", False, NAME)]

    for is_admin in (False, True):
        execute(db, "UPDATE member SET is_admin = %s WHERE id = %s", is_admin, api.other_id)
        listed = api.list(api.other_token)
        assert listed.json() == {"items": [], "next_cursor": None, "total": 0}
        for send in (api.add, api.remove, api.restore):
            missing = send(uuid.uuid7(), api.other_token)
            for paper_id in (manual, private):
                response = send(paper_id, api.other_token)
                assert (response.status_code, response.json()) == (404, NOT_FOUND)
                assert response.content == missing.content

    # 直接問 repo：乙（就算是管理者）拿甲文獻庫裡的論文 ID 來問，什麼都拿不到，全實驗室看得到的那篇
    # 也一樣；甲自己拿得到。假裝手填書目哪天被標成全實驗室看得到，出處還是只有甲讀得到。
    execute(db, "UPDATE paper SET lab_visible = true WHERE id = %s", manual)
    ids = [manual, shared, private]
    with database.transaction() as connection:
        for is_admin in (False, True):
            other = MemberViewer(member_id=api.other_id, is_admin=is_admin)
            assert find_library_paper_venues(other, connection, ids) == {}
        mine = find_library_paper_venues(
            MemberViewer(member_id=api.owner_id, is_admin=False), connection, ids
        )
    assert mine == {
        manual: LibraryPaperVenue(is_manual_entry=True, venue_name=VENUE),
        shared: LibraryPaperVenue(is_manual_entry=False, venue_name=NAME),
        private: LibraryPaperVenue(is_manual_entry=False, venue_name=NAME),
    }


def test_the_venues_are_one_query_for_the_whole_page(db: TestDatabase) -> None:
    counting = CountingDatabase(db.app_url)
    api = Api(counting)

    def add_and_measure(start: int, stop: int) -> list[str]:
        for number in range(start, stop):
            paper = _parse(number, f"{NAME} {number}", issn_l=OUTSIDE)
            _put(counting, api.owner_id, _write(counting, paper, PaperOrigin.IMPORT).paper_id)
        counting.statements.clear()
        items = api.list(api.owner_token).json()["items"]
        assert len(items) == stop - 1
        assert all(item["venue_name"].startswith(NAME) for item in items)
        return list(counting.statements)

    few, many = add_and_measure(1, 3), add_and_measure(3, 21)

    assert len(few) == len(many)
    for statements in (few, many):
        assert len([sql for sql in statements if "AS venue_name" in sql]) == 1


# --- 示範站 --------------------------------------------------------------------------------------


def test_the_demo_export_has_no_journal_name(
    db: TestDatabase, database: Database, tmp_path: Path
) -> None:
    snapshots = publish_snapshots(db)
    seed_papers(db, database, preview_specs(count=14), snapshots=snapshots)
    execute(db, "UPDATE paper SET journal_name = %s", NAME)

    _export(database, tmp_path)

    assert "Fake Paper 1:" in _all_text(tmp_path)
    assert NAME not in _all_text(tmp_path)
    for path, content in _files(tmp_path).items():
        keys = set(_keys(json.loads(content)))
        assert keys.isdisjoint({"journal_name", "venue_name", "manual_venue"}), path
