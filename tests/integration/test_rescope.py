"""DOI 不符合期刊前綴的論文不算數（ADR-0065）對真的 PostgreSQL：`radar rescope` 的試跑與套用、
新資料的三條寫入路徑（第一次／每週更新、reparse）、成員文獻庫、已發佈快照、改回。

DOI 都是測試自己編的、照真實資料庫查到的「長相」（AIS 別本期刊、研討會論文集、ResearchGate、假
DOI、SSRN），不是真的論文；標題、成員姓名與 email 也是編的，姓名與 email 裡放唯一字串，確認報表
沒有帶出去。正式前綴用正式的 `config/`（`load_domain_config()`）。每個測試一個全新、已遷移的資料庫。
"""

import logging
import threading
import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner, Result

import radar.entrypoints.cli as cli
from radar.adapters.fake import FakeHeartbeat, FakeObjectStore, FakePaperSource
from radar.adapters.fake.jobs import FakeJobQueue
from radar.config import load_domain_config
from radar.domain.domain_config import ExclusionRulesConfig, Journal, JournalsConfig, OpenAlexQuota
from radar.domain.library import AddedVia
from radar.domain.papers import PaperOrigin, ParsedPaper
from radar.domain.parsers.openalex import parse_openalex_work
from radar.domain.permissions import PermissionDeniedError
from radar.domain.raw_records import RawRecord, RawSource, compress_raw
from radar.domain.rescope import RESCOPE_ACTION, render_rescope_report
from radar.domain.scope import ScopeSettings
from radar.domain.storage_keys import RAW_CONTENT_TYPE, raw_object_key
from radar.domain.viewer import MemberViewer, SystemViewer
from radar.repo.db import INGEST_WRITE_LOCK_KEY, Database
from radar.repo.library import create_library_item
from radar.repo.papers import upsert_by_external_id
from radar.repo.raw_fetches import create_raw_fetches
from radar.services.members import allow_member
from radar.services.reparse import reparse_papers
from radar.services.rescope import (
    RescopeBusyError,
    WeeklyUpdateInProgressError,
    apply_rescope,
    preview_rescope,
)
from radar.services.weekly_update import apply_weekly_update, run_weekly_update, weekly_update
from tests.backup_support import count_in_snapshot, publish_snapshot
from tests.database import ROOT, TestDatabase, migrate
from tests.demo_works import demo_work, demo_work_bytes
from tests.integration.test_classification_fix_api import Api
from tests.integration.test_effective_views import insert_classification
from tests.llm_support import create_paper, execute
from tests.openalex_cassette import cassette_work, work_bytes

CONFIG_ENV = {"RADAR_CONFIG_DIR": str(ROOT / "config")}
REAL = load_domain_config(CONFIG_ENV)
# 正式的追蹤範圍（含 DOI 前綴與示範站清單）。
REAL_SCOPE = REAL.scope_settings()
# 加前綴規則之前的樣子：同樣的 14 本、同樣的起始年，不檢查 DOI（模擬「部署前寫入的」）。
OLD_SCOPE = ScopeSettings(REAL_SCOPE.journals, start_year=REAL_SCOPE.start_year)
KEYS = {journal.issn_l: journal.key for journal in REAL.journals.journals}

JAIS = "1536-9323"
EJIS = "0960-085X"
ISR = "1047-7047"
DSS = "0167-9236"
MISQ = "0276-7783"
IO = "1471-7727"
T1 = datetime(2026, 11, 16, 3, 0, tzinfo=UTC)
T2 = T1 + timedelta(days=7)
NOW = datetime(2026, 11, 16, 4, 0, tzinfo=UTC)
SYSTEM = SystemViewer()
# 報表不能帶出去的唯一字串（論文標題、成員姓名與 email）。
TITLE_CANARY = "Zq7RescopeTitleCanary"
NAME_CANARY = "測試甲Zq7NameCanary"
EMAIL_CANARY = "zq7.rescope.canary@example.org"

runner = CliRunner()


@pytest.fixture
def db(fresh_database: TestDatabase) -> TestDatabase:
    migrate(fresh_database)
    return fresh_database


@pytest.fixture
def database(db: TestDatabase) -> Database:
    return Database(db.app_url, connect_timeout=5, pool_size=3)


def _paper(
    database: Database,
    number: int,
    journal: str | None,
    doi: str | None,
    *,
    scope: ScopeSettings = OLD_SCOPE,
    title: str | None = None,
) -> uuid.UUID:
    paper = ParsedPaper.model_validate(
        {
            "source": "openalex",
            "fetched_at": T1,
            "doi": doi,
            "openalex_id": f"W7{number:08d}",
            "title": title or f"{TITLE_CANARY} made-up study {number}",
            "journal_issn_l": journal,
            "publication_year": 2022,
            "abstract": f"Made-up abstract {number}.",
            "abstract_source": "openalex",
        }
    )
    with database.transaction() as connection:
        return upsert_by_external_id(
            connection, paper, origin=PaperOrigin.TRACKED, excluded_reason=None, scope=scope
        ).paper_id


def _flags(db: TestDatabase) -> dict[uuid.UUID, tuple[bool, bool]]:
    """每篇的（in_scope, lab_visible）。"""
    return {
        row[0]: (row[1], row[2])
        for row in execute(db, "SELECT id, in_scope, lab_visible FROM paper")
    }


def _counted(db: TestDatabase) -> set[uuid.UUID]:
    return {row[0] for row in execute(db, "SELECT id FROM counted_paper")}


def _paper_table(db: TestDatabase) -> list[tuple[Any, ...]]:
    """整張 `paper`（每一欄，含 `updated_at`、`first_snapshot_id`）。"""
    return execute(db, "SELECT * FROM paper ORDER BY id")


def _audits(db: TestDatabase) -> list[tuple[Any, ...]]:
    return execute(
        db,
        "SELECT actor_member_id, actor_role, action, target_type, target_id, detail"
        " FROM audit_event WHERE action = %s ORDER BY created_at, id",
        RESCOPE_ACTION,
    )


def _add_relevant(db: TestDatabase, doi: str) -> None:
    [(query_id,)] = execute(
        db,
        "INSERT INTO eval_query (query_set, query_key, query_text)"
        " VALUES ('search', 'q01', 'made-up query') RETURNING id",
    )
    execute(
        db,
        "INSERT INTO eval_query_relevant (eval_query_id, relevant_doi) VALUES (%s, %s)",
        query_id,
        doi,
    )


def _add_to_library(database: Database, member_id: uuid.UUID, paper_id: uuid.UUID) -> None:
    viewer = MemberViewer(member_id=member_id, is_admin=False)
    with database.transaction() as connection:
        assert (
            create_library_item(
                connection,
                viewer,
                owner_id=member_id,
                paper_id=paper_id,
                added_via=AddedVia.MANUAL,
            )
            is not None
        )


# 三種情況、符合的、沒有 DOI 的、EJIS 兩種合法前綴、JAIS 的 1jais 與 1cais。
CASES: dict[str, tuple[str, str | None, bool]] = {
    # 名稱：（期刊, DOI, 套用正式前綴後的 in_scope）
    "jais_cais": (JAIS, "10.17705/1cais.04501", False),
    "jais_relc": (JAIS, "10.17705/1relc.00012", False),
    "jais_proceedings": (JAIS, "10.18690/978-961-286-485-9.12", False),
    "jais_researchgate": (JAIS, "10.13140/rg.2.2.12345.67890", False),
    "jais_fake": (JAIS, "10.1000/0000faketemporaryforimport", False),
    "dss_ssrn": (DSS, "10.2139/ssrn.4123456", False),
    "jais_real": (JAIS, "10.17705/1jais.00500", True),
    "dss_real": (DSS, "10.1016/j.dss.2024.114200", True),
    "ejis_tandf": (EJIS, "10.1080/0960085x.2024.2300001", True),
    "ejis_palgrave": (EJIS, "10.1057/ejis.2014.1", True),
    "isr_boundary": (ISR, "10.12870/isre.1", False),
    "jais_no_doi": (JAIS, None, True),
    "dss_no_doi": (DSS, None, True),
}
FLAGGED = {name for name, (_, _, kept) in CASES.items() if not kept}


def _seed(database: Database, db: TestDatabase) -> tuple[dict[str, uuid.UUID], uuid.UUID]:
    """每種情況一篇（照部署前的規則寫入＝都在追蹤範圍內）、都算進已發佈的快照；`jais_cais` 在一位
    成員的文獻庫裡、`jais_researchgate` 是評估題組的正解。回（名稱 → id, 快照 id）。"""
    ids = {
        name: _paper(database, number, journal, doi)
        for number, (name, (journal, doi, _)) in enumerate(CASES.items(), start=1)
    }
    snapshot = publish_snapshot(db)
    for paper_id in ids.values():
        count_in_snapshot(db, paper_id, snapshot)
    member = allow_member(SYSTEM, database, email=EMAIL_CANARY, display_name=NAME_CANARY)
    _add_to_library(database, member.member_id, ids["jais_cais"])
    _add_relevant(db, "10.13140/rg.2.2.12345.67890")
    return ids, snapshot


# --- 試跑 ---------------------------------------------------------------------------------------


def test_preview_writes_nothing_and_reports_the_changes(
    db: TestDatabase, database: Database
) -> None:
    ids, _ = _seed(database, db)
    before = _paper_table(db)
    audits_before = execute(db, "SELECT count(*) FROM audit_event")

    report = preview_rescope(SYSTEM, database, scope=REAL_SCOPE)

    assert _paper_table(db) == before
    assert execute(db, "SELECT count(*) FROM audit_event") == audits_before
    assert _audits(db) == []
    assert report.applied is False
    assert report.papers == len(CASES)
    assert {c.paper_id for c in report.to_out_of_scope} == {ids[name] for name in FLAGGED}
    assert report.to_in_scope == []
    assert sum(c.counted for c in report.to_out_of_scope) == len(FLAGGED)
    assert sum(c.in_library for c in report.to_out_of_scope) == 1
    assert sum(c.eval_relevant for c in report.to_out_of_scope) == 1
    assert report.no_doi_in_scope == 2
    assert report.multi_doi == 0

    lines = render_rescope_report(report, KEYS)
    text = "\n".join(lines)
    assert f"1. 會從算數變成不算數（in_scope true → false）：合計 {len(FLAGGED)}" in lines
    assert "   jais（1536-9323）　10.17705：2" in lines
    assert "   jais（1536-9323）　10.18690：1" in lines
    assert "   jais（1536-9323）　10.13140：1" in lines
    assert "   jais（1536-9323）　10.1000：1" in lines
    assert "   dss（0167-9236）　10.2139：1" in lines
    assert "   isr（1047-7047）　10.12870：1" in lines
    assert "   目前在 counted_paper（已發佈的數字會少幾篇）：7" in lines
    assert "   在至少一位成員的文獻庫裡：1" in lines
    assert "   是評估題組的正解：1" in lines
    assert "4. 追蹤期刊裡沒有 DOI、in_scope 為真（不檢查 DOI，行為不變）：2" in lines
    for name in FLAGGED:
        doi = CASES[name][1]
        assert doi is not None
        assert doi in text
    for kept in ("10.17705/1jais.00500", "10.1080/0960085x.2024.2300001", "10.1057/ejis.2014.1"):
        assert kept not in text
    for canary in (TITLE_CANARY, NAME_CANARY, EMAIL_CANARY, "Zq7"):
        assert canary not in text


def test_preview_runs_while_a_weekly_update_is_fetching(
    db: TestDatabase, database: Database
) -> None:
    _paper(database, 1, JAIS, "10.17705/1cais.1")
    weekly_update(SYSTEM, database, FakeJobQueue().enqueue)

    report = preview_rescope(SYSTEM, database, scope=REAL_SCOPE)

    assert len(report.to_out_of_scope) == 1


def test_only_the_system_may_rescope(database: Database) -> None:
    member = MemberViewer(member_id=uuid.UUID(int=1), is_admin=True)
    with pytest.raises(PermissionDeniedError):
        preview_rescope(member, database, scope=REAL_SCOPE)
    with pytest.raises(PermissionDeniedError):
        apply_rescope(member, database, scope=REAL_SCOPE)


# --- 套用 ---------------------------------------------------------------------------------------


def test_apply_marks_them_out_of_scope_once_and_keeps_everything_else(
    db: TestDatabase, database: Database
) -> None:
    ids, snapshot = _seed(database, db)
    snapshots_before = execute(db, "SELECT * FROM snapshot ORDER BY id")
    before = {row[0]: row for row in _paper_table(db)}
    assert _counted(db) == set(ids.values())
    other_tables = {
        table: execute(db, f"SELECT * FROM {table} ORDER BY 1")
        for table in ("external_id", "paper_abstract", "library_item", "eval_query_relevant")
    }

    report = apply_rescope(SYSTEM, database, scope=REAL_SCOPE)

    assert report.applied is True
    assert {c.paper_id for c in report.to_out_of_scope} == {ids[name] for name in FLAGGED}
    flags = _flags(db)
    for name, (_, _, kept) in CASES.items():
        # 標掉的 in_scope 變 false；lab_visible 不動（還是 true）。
        assert flags[ids[name]] == (kept, True), name
    # 已發佈的數字少了這幾篇；快照列本身不變；first_snapshot_id 不變。
    assert _counted(db) == {ids[name] for name in CASES if name not in FLAGGED}
    assert execute(db, "SELECT * FROM snapshot ORDER BY id") == snapshots_before
    after = {row[0]: row for row in _paper_table(db)}
    columns = [
        row[0]
        for row in execute(
            db,
            "SELECT column_name FROM information_schema.columns"
            " WHERE table_name = 'paper' ORDER BY ordinal_position",
        )
    ]
    flagged = {ids[name] for name in FLAGGED}
    for paper_id, row in before.items():
        # 只有 in_scope 變了（updated_at、first_snapshot_id、lab_visible 等都不動）。
        changed = [
            column
            for column, old, new in zip(columns, row, after[paper_id], strict=True)
            if old != new
        ]
        assert changed == (["in_scope"] if paper_id in flagged else []), paper_id
        assert after[paper_id][columns.index("first_snapshot_id")] == snapshot
    for table, rows in other_tables.items():
        assert execute(db, f"SELECT * FROM {table} ORDER BY 1") == rows
    # 一筆稽核：系統身分、只有兩個數字。
    [audit] = _audits(db)
    assert audit == (
        None,
        "system",
        RESCOPE_ACTION,
        "paper",
        None,
        {"to_out_of_scope": len(FLAGGED), "to_in_scope": 0},
    )
    assert report.audit_event_id is not None
    lines = render_rescope_report(report, KEYS)
    assert lines[0].startswith("radar rescope：已套用")
    assert f"稽核事件：{report.audit_event_id}" in lines

    # 再跑一次：0 列改變，仍記一筆 0 的稽核。
    table_after_first = _paper_table(db)
    again = apply_rescope(SYSTEM, database, scope=REAL_SCOPE)

    assert (again.to_out_of_scope, again.to_in_scope) == ([], [])
    assert _paper_table(db) == table_after_first
    assert [row[5] for row in _audits(db)] == [
        {"to_out_of_scope": len(FLAGGED), "to_in_scope": 0},
        {"to_out_of_scope": 0, "to_in_scope": 0},
    ]


def test_relaxing_the_config_brings_them_back(db: TestDatabase, database: Database) -> None:
    ids, _ = _seed(database, db)
    # 部署後才寫入、一開始就被標掉的一篇：in_scope 與 lab_visible 都是 false、沒有快照。
    late = _paper(database, 99, JAIS, "10.17705/1cais.09999", scope=REAL_SCOPE)
    assert _flags(db)[late] == (False, False)
    apply_rescope(SYSTEM, database, scope=REAL_SCOPE)
    assert _counted(db) == {ids[name] for name in CASES if name not in FLAGGED}

    # 拿掉前綴（例如設定放寬）再套用：全部回到追蹤範圍內，指向已發佈快照的立刻算數。
    report = apply_rescope(SYSTEM, database, scope=OLD_SCOPE)

    assert {c.paper_id for c in report.to_in_scope} == {ids[name] for name in FLAGGED} | {late}
    assert report.to_out_of_scope == []
    assert all(flag == (True, True) for flag in _flags(db).values())
    assert _counted(db) == set(ids.values())
    assert execute(db, "SELECT first_snapshot_id FROM paper WHERE id = %s", late) == [(None,)]
    assert [row[5] for row in _audits(db)][-1] == {
        "to_out_of_scope": 0,
        "to_in_scope": len(FLAGGED) + 1,
    }


def test_apply_fails_without_the_write_lock_and_writes_nothing(
    db: TestDatabase, database: Database
) -> None:
    _paper(database, 1, JAIS, "10.17705/1cais.1")
    before = _paper_table(db)
    holder = Database(db.app_url, connect_timeout=5, pool_size=1)

    with holder.session_lock(INGEST_WRITE_LOCK_KEY) as lock:
        assert lock is not None
        with pytest.raises(RescopeBusyError):
            apply_rescope(SYSTEM, database, scope=REAL_SCOPE)

    assert _paper_table(db) == before
    assert _audits(db) == []


def test_apply_refuses_while_a_weekly_update_is_fetching(
    db: TestDatabase, database: Database
) -> None:
    _paper(database, 1, JAIS, "10.17705/1cais.1")
    before = _paper_table(db)
    weekly_update(SYSTEM, database, FakeJobQueue().enqueue)

    with pytest.raises(WeeklyUpdateInProgressError):
        apply_rescope(SYSTEM, database, scope=REAL_SCOPE)

    assert _paper_table(db) == before
    assert _audits(db) == []


def test_apply_and_weekly_apply_do_not_overlap(db: TestDatabase, database: Database) -> None:
    """rescope 拿著寫入鎖時，每週更新的套用被擋下（和 reparse 同一把鎖）。"""
    _paper(database, 1, JAIS, "10.17705/1cais.1")
    holder = Database(db.app_url, connect_timeout=5, pool_size=1)
    entered = threading.Event()
    release = threading.Event()

    def hold() -> None:
        with holder.session_lock(INGEST_WRITE_LOCK_KEY) as lock:
            assert lock is not None
            entered.set()
            release.wait(timeout=30)

    thread = threading.Thread(target=hold)
    thread.start()
    try:
        assert entered.wait(timeout=30)
        with pytest.raises(RescopeBusyError):
            apply_rescope(SYSTEM, database, scope=REAL_SCOPE)
    finally:
        release.set()
        thread.join(timeout=30)
    # 鎖放掉之後就能套用。
    assert len(apply_rescope(SYSTEM, database, scope=REAL_SCOPE).to_out_of_scope) == 1


# --- 同一個標題兩篇（TASK 第 6 點） -----------------------------------------------------------


def test_repository_copy_of_the_same_title_drops_out_and_the_publisher_version_stays(
    db: TestDatabase, database: Database
) -> None:
    title = "Made-up duplicated title on platform governance"
    repository = _paper(database, 1, ISR, "10.18154/rwth-2026-03417", title=title)
    publisher = _paper(database, 2, ISR, "10.1287/isre.2024.0829", title=title)
    snapshot = publish_snapshot(db)
    count_in_snapshot(db, repository, snapshot)
    count_in_snapshot(db, publisher, snapshot)
    assert _counted(db) == {repository, publisher}

    apply_rescope(SYSTEM, database, scope=REAL_SCOPE)

    assert _counted(db) == {publisher}
    assert execute(db, "SELECT count(*) FROM paper") == [(2,)]


# --- 成員的文獻庫 -------------------------------------------------------------------------------


def test_paper_in_a_member_library_stays_there_after_it_is_marked(
    db: TestDatabase, database: Database
) -> None:
    api = Api(database)
    # MISQ 名下、ResearchGate 的 DOI：部署前寫入、算數、有 AI 分類。
    paper_id = create_paper(database, doi="10.13140/rg.2.2.77777", title="Made-up library paper")
    insert_classification(db, paper_id, ["e_commerce"], ["experiment"])
    snapshot = publish_snapshot(db)
    count_in_snapshot(db, paper_id, snapshot)
    assert api.send("PUT", f"/api/v1/library/{paper_id}", api.owner_token).status_code == 200
    fixed = api.fix(paper_id, api.owner_token)
    assert fixed.status_code == 200, fixed.text

    report = apply_rescope(SYSTEM, database, scope=REAL_SCOPE)

    assert [c.paper_id for c in report.to_out_of_scope] == [paper_id]
    assert _flags(db)[paper_id] == (False, True)
    assert paper_id not in _counted(db)
    # 還在他的文獻庫清單、`personal` 範圍的找論文清單。
    library = api.send("GET", "/api/v1/library", api.owner_token).json()
    assert [item["paper"]["id"] for item in library["items"]] == [str(paper_id)]
    personal = api.send("GET", "/api/v1/papers?scope=personal", api.owner_token).json()
    assert [item["id"] for item in personal["items"]] == [str(paper_id)]
    tracked = api.send("GET", "/api/v1/papers?scope=tracked", api.owner_token).json()
    assert tracked["items"] == []
    # 論文頁看得到，修正過的分類還在（已核對）。
    page = api.paper(paper_id, api.owner_token)
    assert page.status_code == 200, page.text
    classification = page.json()["classification"]
    assert classification["provenance"]["human_verified"] is True
    assert classification["value"]["topic"]["keys"] == ["digital_platforms", "e_commerce"]
    assert execute(db, "SELECT count(*) FROM judgment_event WHERE target_id = %s", paper_id) == [
        (2,)
    ]


# --- 新資料：每週更新（含第一次）與 reparse ------------------------------------------------------


def _work(number: int, doi: str | None, *, issn_l: str = MISQ) -> dict[str, Any]:
    work = cassette_work()
    work["id"] = f"https://openalex.org/W6{number:08d}"
    work["doi"] = None if doi is None else f"https://doi.org/{doi}"
    work["publication_year"] = 2022
    work["primary_location"]["source"]["issn_l"] = issn_l
    work["title"] = work["display_name"] = f"Made-up weekly study {number}"
    return work


def test_first_weekly_update_applies_the_real_prefixes(
    db: TestDatabase, database: Database
) -> None:
    # 沒有 DOI 的每週更新本來就不收（`domain/collection.py`），所以這條路一定有 DOI；第 3 篇照舊
    # 不進暫存表，證明行為不變。
    works = [
        _work(1, "10.25300/misq/2022/16001"),
        _work(2, "10.13140/rg.2.2.10001"),
        _work(3, None),
    ]
    records = [
        RawRecord(RawSource.OPENALEX, work["id"].rsplit("/", 1)[-1], work_bytes(work), T1)
        for work in works
    ]
    run_id = weekly_update(SYSTEM, database, FakeJobQueue().enqueue).weekly_run_id
    fetched = run_weekly_update(
        SYSTEM,
        database,
        FakePaperSource({MISQ: [records]}, clock=lambda: NOW),
        FakeObjectStore(),
        run_id,
        # 只抓 MISQ（替身只有這一本的頁）；套用用正式的追蹤範圍。
        journals=JournalsConfig(
            start_year=2016, journals=(Journal(key="misq", name="MIS Quarterly", issn_l=MISQ),)
        ),
        exclusion_rules=ExclusionRulesConfig(rules=()),
        quota=OpenAlexQuota(
            daily_budget_usd=Decimal("1.0"),
            stop_at_ratio=Decimal("0.8"),
            default_request_cost_usd=Decimal("0.0001"),
        ),
        clock=lambda: NOW,
    )
    assert fetched.fetch_finished

    result = apply_weekly_update(
        SYSTEM, database, run_id, scope=REAL_SCOPE, send_heartbeat=FakeHeartbeat()
    )

    assert result.snapshot_id is not None
    rows = execute(
        db,
        "SELECT e.value_norm, p.in_scope, p.lab_visible, p.first_snapshot_id"
        " FROM paper AS p JOIN external_id AS e ON e.paper_id = p.id AND e.scheme = 'openalex'"
        " ORDER BY e.value_norm",
    )
    assert rows == [
        ("W600000001", True, True, result.snapshot_id),
        ("W600000002", False, False, None),
    ]
    assert len(_counted(db)) == 1


def test_reparse_applies_the_new_rule(db: TestDatabase, database: Database) -> None:
    store = FakeObjectStore()
    matching = {**demo_work(1, issn_l=IO), "doi": "https://doi.org/10.1016/j.infoandorg.2022.1"}
    other = demo_work(2, issn_l=IO)  # DOI 是 10.9999/demo.2：不是 I&O 的前綴
    ids = []
    for work in (matching, other):
        paper = parse_openalex_work(demo_work_bytes(work), fetched_at=T1)
        with database.transaction() as connection:
            ids.append(
                upsert_by_external_id(
                    connection,
                    paper,
                    origin=PaperOrigin.TRACKED,
                    excluded_reason=None,
                    scope=OLD_SCOPE,
                ).paper_id
            )
        record = RawRecord(
            RawSource.OPENALEX, work["id"].rsplit("/", 1)[-1], demo_work_bytes(work), T2
        )
        store.objects[raw_object_key("openalex", record.sha256)] = compress_raw(record.content)
        store.content_types[raw_object_key("openalex", record.sha256)] = RAW_CONTENT_TYPE
        with database.transaction() as connection:
            create_raw_fetches(connection, [record])
    snapshot = publish_snapshot(db)
    for paper_id in ids:
        count_in_snapshot(db, paper_id, snapshot)

    result = reparse_papers(
        SYSTEM, database, store, scope=REAL_SCOPE, exclusion_rules=ExclusionRulesConfig(rules=())
    )

    assert result.updated == 2
    flags = _flags(db)
    assert flags[ids[0]] == (True, True)
    assert flags[ids[1]] == (False, True)
    assert _counted(db) == {ids[0]}
    assert execute(db, "SELECT DISTINCT first_snapshot_id FROM paper") == [(snapshot,)]


# --- 指令 ---------------------------------------------------------------------------------------


def _invoke(*args: str) -> Result:
    root = logging.getLogger()
    before = list(root.handlers)
    try:
        return runner.invoke(cli.app, ["rescope", *args])
    finally:
        for handler in list(root.handlers):
            root.removeHandler(handler)
        for handler in before:
            root.addHandler(handler)


def _stdout(result: Result) -> list[str]:
    return [line for line in result.stdout.splitlines() if not line.startswith("{")]


def test_cli_previews_then_applies(
    db: TestDatabase, database: Database, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    ids, _ = _seed(database, db)
    monkeypatch.setenv("DATABASE_URL", db.app_url)
    monkeypatch.setenv("RADAR_CONFIG_DIR", str(ROOT / "config"))
    before = _paper_table(db)

    preview = _invoke()

    assert preview.exit_code == 0, preview.output
    lines = _stdout(preview)
    assert lines[0].startswith("radar rescope：試跑")
    assert f"1. 會從算數變成不算數（in_scope true → false）：合計 {len(FLAGGED)}" in lines
    assert _paper_table(db) == before
    assert _audits(db) == []
    for canary in ("Zq7", TITLE_CANARY, NAME_CANARY, EMAIL_CANARY):
        assert canary not in preview.output

    applied = _invoke("--apply")

    assert applied.exit_code == 0, applied.output
    lines = _stdout(applied)
    assert lines[0].startswith("radar rescope：已套用")
    assert f"1. 已從算數改成不算數（in_scope true → false）：合計 {len(FLAGGED)}" in lines
    assert "Zq7" not in applied.output
    assert len(_audits(db)) == 1
    assert {paper_id for paper_id, (in_scope, _) in _flags(db).items() if not in_scope} == {
        ids[name] for name in FLAGGED
    }


def test_cli_apply_without_the_lock_exits_1(
    db: TestDatabase, database: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    _paper(database, 1, JAIS, "10.17705/1cais.1")
    monkeypatch.setenv("DATABASE_URL", db.app_url)
    monkeypatch.setenv("RADAR_CONFIG_DIR", str(ROOT / "config"))
    holder = Database(db.app_url, connect_timeout=5, pool_size=1)

    with holder.session_lock(INGEST_WRITE_LOCK_KEY) as lock:
        assert lock is not None
        result = _invoke("--apply")

    assert result.exit_code == 1
    assert "正在寫入論文" in result.stderr
    assert _flags(db) == {next(iter(_flags(db))): (True, True)}
    assert _audits(db) == []
