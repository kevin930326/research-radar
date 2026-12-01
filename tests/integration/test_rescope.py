"""DOI 不符合期刊前綴的論文不算數（ADR-0065）對真的 PostgreSQL：`radar rescope` 的試跑與套用、
新資料的三條寫入路徑（第一次／每週更新、reparse）、成員文獻庫、已發佈快照、改回。

DOI 都是測試自己編的、照真實資料庫查到的「長相」（AIS 別本期刊、研討會論文集、ResearchGate、假
DOI、SSRN），不是真的論文；標題、成員姓名與 email 也是編的，姓名與 email 裡放唯一字串，確認報表
沒有帶出去。正式前綴用正式的 `config/`（`load_domain_config()`）。每個測試一個全新、已遷移的資料庫。
"""

import dataclasses
import json
import logging
import threading
import time
import uuid
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import psycopg
import pytest
from sqlalchemy import text
from typer.testing import CliRunner, Result

import radar.entrypoints.cli as cli
import radar.services.rescope as rescope_service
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
from radar.repo.db import INGEST_WRITE_LOCK_KEY, AdvisoryLockLostError, Database
from radar.repo.library import create_library_item
from radar.repo.papers import list_scope_facts, upsert_by_external_id
from radar.repo.raw_fetches import create_raw_fetches
from radar.services.members import allow_member
from radar.services.reparse import ReparseBusyError, reparse_papers
from radar.services.rescope import (
    RescopeBusyError,
    WeeklyUpdateInProgressError,
    apply_rescope,
    preview_rescope,
)
from radar.services.weekly_update import apply_weekly_update, run_weekly_update, weekly_update
from tests.backup_support import count_in_snapshot, publish_snapshot
from tests.database import ROOT, TestDatabase, connect_admin, migrate
from tests.demo_works import demo_work, demo_work_bytes
from tests.integration.test_classification_fix_api import Api
from tests.integration.test_effective_views import insert_classification, insert_header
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
# 編的中文重點（成員文獻庫那條測試回報其中一欄用）。
ZH_SUMMARY = {
    "research_question": "（假資料）平台治理怎麼影響參與？",
    "method": "（假資料）問卷",
    "theory": None,
    "findings": "（假資料）參與明顯增加。",
}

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
    fetched_at: datetime = T1,
) -> uuid.UUID:
    paper = ParsedPaper.model_validate(
        {
            "source": "openalex",
            "fetched_at": fetched_at,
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
    "jais_cais": (JAIS, "10.17705/1cais.0000.0001", False),
    "jais_relc": (JAIS, "10.17705/1relc.0000.0001", False),
    "jais_proceedings": (JAIS, "10.18690/978-0-00-000000-0.1", False),
    "jais_researchgate": (JAIS, "10.13140/rg.0.0.00000.00001", False),
    "jais_fake": (JAIS, "10.1000/0000faketemporaryforimport", False),
    "dss_ssrn": (DSS, "10.2139/ssrn.0000001", False),
    "jais_real": (JAIS, "10.17705/1jais.0000.0001", True),
    "dss_real": (DSS, "10.1016/j.dss.0000.000001", True),
    "ejis_tandf": (EJIS, "10.1080/0960085x.0000.0000001", True),
    "ejis_palgrave": (EJIS, "10.1057/ejis.0000.0001", True),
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
    _add_relevant(db, "10.13140/rg.0.0.00000.00001")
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
    for kept in (
        "10.17705/1jais.0000.0001",
        "10.1080/0960085x.0000.0000001",
        "10.1057/ejis.0000.0001",
    ):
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
    late = _paper(database, 99, JAIS, "10.17705/1cais.0000.0002", scope=REAL_SCOPE)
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


class _Background:
    """在另一條執行緒跑 `target`，記下結果或例外（讓主執行緒看得到）。"""

    def __init__(self, target: Callable[[], Any]) -> None:
        self.result: Any = None
        self.error: BaseException | None = None
        self._target = target
        self._thread = threading.Thread(target=self._run, daemon=True)

    def _run(self) -> None:
        try:
            self.result = self._target()
        except BaseException as exc:
            self.error = exc

    def start(self) -> None:
        self._thread.start()

    def is_alive(self) -> bool:
        return self._thread.is_alive()

    def join(self) -> None:
        self._thread.join(30)
        assert not self._thread.is_alive(), "等太久：背景執行緒還沒結束"


def _pause_before(
    monkeypatch: pytest.MonkeyPatch, name: str
) -> tuple[threading.Event, threading.Event]:
    """`services/rescope` 裡的 `name` 被呼叫時先通知 `entered`、等 `release` 才呼叫原本的
    （套用持有寫入鎖、論文列鎖、交易還沒 commit 的時候停住）。"""
    entered = threading.Event()
    release = threading.Event()
    original = getattr(rescope_service, name)

    def paused(*args: Any, **kwargs: Any) -> Any:
        entered.set()
        assert release.wait(30), "等太久：主執行緒沒有放行"
        return original(*args, **kwargs)

    monkeypatch.setattr(rescope_service, name, paused)
    return entered, release


def _wait_until_a_backend_waits_on_a_lock(db: TestDatabase) -> None:
    """等到這個資料庫有一條連線在等鎖（證明另一個交易真的卡在套用後面；照
    `test_papers_repo.py` 的寫法）。"""
    deadline = time.monotonic() + 10
    with connect_admin(db.name) as admin:
        while time.monotonic() < deadline:
            row = admin.execute(
                "SELECT count(*) FROM pg_stat_activity"
                " WHERE datname = %s AND wait_event_type = 'Lock'",
                (db.name,),
            ).fetchone()
            if row is not None and row[0] > 0:
                return
            time.sleep(0.05)
    pytest.fail("另一個交易沒有等套用的鎖")


def _fetch_misq(database: Database, works: list[dict[str, Any]]) -> uuid.UUID:
    """開一次每週更新、把 MISQ 的這幾篇抓進暫存表（還沒套用）；回 `weekly_run` id。"""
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
    return run_id


def _staged_keys(db: TestDatabase, run_id: uuid.UUID) -> list[str]:
    return [
        row[0]
        for row in execute(
            db,
            "SELECT external_key FROM ingest_staging WHERE batch_id = %s ORDER BY external_key",
            run_id,
        )
    ]


def test_weekly_apply_and_reparse_are_blocked_while_apply_rescope_holds_the_lock(
    db: TestDatabase, database: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    """真的 `apply_rescope` 持有寫入鎖、還沒 commit 時，每週更新的套用與 reparse 都被擋下：
    沒寫論文、沒發佈快照、暫存列還在。

    真的 rescope 走不到「每週更新已抓完、等著套用」這個情況（有 `fetching` 的 `weekly_run` 時
    它拿到鎖也會拒絕），這裡把那一道檢查換成「沒有」，證明寫入鎖本身也擋得住（和
    `test_ingest_write_lock.py` 的 `test_apply_is_not_done_while_the_lock_is_held_then_resumes`
    同一個做法）。
    """
    flagged = _paper(database, 1, JAIS, "10.17705/1cais.1")
    run_id = _fetch_misq(database, [_work(1, "10.25300/misq/0000/00001")])
    assert _staged_keys(db, run_id) == ["W600000001"]
    monkeypatch.setattr(rescope_service, "find_fetching_weekly_run", lambda *_: None)
    entered, release = _pause_before(monkeypatch, "create_audit_event")
    before = _paper_table(db)
    heartbeat = FakeHeartbeat()

    rescope = _Background(lambda: apply_rescope(SYSTEM, database, scope=REAL_SCOPE))
    rescope.start()
    try:
        assert entered.wait(30)
        other = Database(db.app_url, connect_timeout=5, pool_size=2)
        applied = apply_weekly_update(
            SYSTEM, other, run_id, scope=REAL_SCOPE, send_heartbeat=heartbeat
        )
        with pytest.raises(ReparseBusyError):
            reparse_papers(
                SYSTEM,
                other,
                FakeObjectStore(),
                scope=REAL_SCOPE,
                exclusion_rules=ExclusionRulesConfig(rules=()),
            )

        assert applied.blocked_by_reparse is True
        assert applied.snapshot_id is None
        assert execute(db, "SELECT count(*) FROM snapshot") == [(0,)]
        assert _paper_table(db) == before
        assert _staged_keys(db, run_id) == ["W600000001"]
        assert heartbeat.sent == []
    finally:
        release.set()
        rescope.join()
    assert rescope.error is None, rescope.error
    assert [c.paper_id for c in rescope.result.to_out_of_scope] == [flagged]

    # 鎖放掉之後每週更新照常套用。
    result = apply_weekly_update(
        SYSTEM, database, run_id, scope=REAL_SCOPE, send_heartbeat=heartbeat
    )
    assert result.snapshot_id is not None
    assert heartbeat.sent == ["weekly-update"]


def test_a_writer_without_the_write_lock_waits_for_apply_rescope_to_commit(
    db: TestDatabase, database: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    """套用讀完（論文列已鎖）、還沒 commit 時，另一條連線（沒拿寫入鎖，例如之後的上傳）想改同一篇的
    期刊：等到套用 commit 之後才寫，所以最後的 `in_scope` 是它依新期刊算的，不會被套用依舊資料
    蓋掉（Codex H2）。"""
    # JAIS 名下、DOI 是 Elsevier 的：照正式前綴會被標掉；另一條連線把期刊改成 DSS（前綴符合）。
    paper_id = _paper(database, 1, JAIS, "10.1016/j.dss.2022.1")
    entered, release = _pause_before(monkeypatch, "update_papers_out_of_scope")
    other = Database(db.app_url, connect_timeout=5, pool_size=2)
    corrected = ParsedPaper.model_validate(
        {
            "source": "openalex",
            "fetched_at": T2,
            "doi": "10.1016/j.dss.2022.1",
            "openalex_id": "W700000001",
            "title": "Made-up corrected study",
            "journal_issn_l": DSS,
            "publication_year": 2022,
        }
    )

    def write() -> Any:
        with other.transaction() as connection:
            return upsert_by_external_id(
                connection,
                corrected,
                origin=PaperOrigin.TRACKED,
                excluded_reason=None,
                scope=REAL_SCOPE,
            )

    rescope = _Background(lambda: apply_rescope(SYSTEM, database, scope=REAL_SCOPE))
    writer = _Background(write)
    rescope.start()
    try:
        assert entered.wait(30)
        writer.start()
        _wait_until_a_backend_waits_on_a_lock(db)
        assert writer.is_alive()
        # 還沒 commit：資料庫裡仍是原本的樣子。
        assert execute(db, "SELECT journal_issn_l, in_scope FROM paper") == [(JAIS, True)]
    finally:
        release.set()
        rescope.join()
        writer.join()

    assert rescope.error is None, rescope.error
    assert writer.error is None, writer.error
    assert [c.paper_id for c in rescope.result.to_out_of_scope] == [paper_id]
    assert [row[5] for row in _audits(db)] == [{"to_out_of_scope": 1, "to_in_scope": 0}]
    # 寫入者在套用 commit 之後才寫：期刊是 DSS、in_scope 依新的期刊算是 true。
    assert execute(db, "SELECT journal_issn_l, in_scope, lab_visible FROM paper") == [
        (DSS, True, True)
    ]


def test_apply_rescope_waits_for_a_writer_that_holds_the_paper_and_reads_what_it_wrote(
    db: TestDatabase, database: Database
) -> None:
    """反過來：另一條連線先鎖住論文、改了期刊還沒 commit；套用等它 commit 之後才讀，讀到的是改完的
    期刊，所以不會把它標掉。"""
    paper_id = _paper(database, 1, JAIS, "10.1016/j.dss.2022.1")
    other = Database(db.app_url, connect_timeout=5, pool_size=2)
    written = threading.Event()
    release = threading.Event()
    corrected = ParsedPaper.model_validate(
        {
            "source": "openalex",
            "fetched_at": T2,
            "doi": "10.1016/j.dss.2022.1",
            "openalex_id": "W700000001",
            "title": "Made-up corrected study",
            "journal_issn_l": DSS,
            "publication_year": 2022,
        }
    )

    def write() -> None:
        with other.transaction() as connection:
            upsert_by_external_id(
                connection,
                corrected,
                origin=PaperOrigin.TRACKED,
                excluded_reason=None,
                scope=REAL_SCOPE,
            )
            written.set()
            assert release.wait(30), "等太久：主執行緒沒有放行"

    writer = _Background(write)
    rescope = _Background(lambda: apply_rescope(SYSTEM, database, scope=REAL_SCOPE))
    writer.start()
    try:
        assert written.wait(30)
        rescope.start()
        _wait_until_a_backend_waits_on_a_lock(db)
        assert rescope.is_alive()
    finally:
        release.set()
        writer.join()
        rescope.join()

    assert writer.error is None, writer.error
    assert rescope.error is None, rescope.error
    assert rescope.result.to_out_of_scope == []
    assert rescope.result.to_in_scope == []
    assert _flags(db) == {paper_id: (True, True)}
    assert execute(db, "SELECT journal_issn_l FROM paper") == [(DSS,)]


def test_apply_is_refused_while_another_connection_holds_the_write_lock_then_succeeds(
    db: TestDatabase, database: Database
) -> None:
    """另一條連線拿著寫入鎖（例如正在跑的 reparse）時，`apply_rescope` 丟 `RescopeBusyError`、什麼都
    不寫；鎖放掉之後重跑就套用（第 2 輪修正 R1：M4 改寫時被換掉的那條，補回成獨立測試）。"""
    paper_id = _paper(database, 1, JAIS, "10.17705/1cais.1")
    before = _paper_table(db)
    holder = Database(db.app_url, connect_timeout=5, pool_size=1)
    entered = threading.Event()
    release = threading.Event()

    def hold() -> None:
        with holder.session_lock(INGEST_WRITE_LOCK_KEY) as lock:
            assert lock is not None
            entered.set()
            assert release.wait(30), "等太久：主執行緒沒有放行"

    holding = _Background(hold)
    holding.start()
    try:
        assert entered.wait(30)
        with pytest.raises(RescopeBusyError):
            apply_rescope(SYSTEM, database, scope=REAL_SCOPE)
        assert _paper_table(db) == before
        assert _audits(db) == []
    finally:
        release.set()
        holding.join()
    assert holding.error is None, holding.error

    # 鎖放掉之後重跑就套用。
    report = apply_rescope(SYSTEM, database, scope=REAL_SCOPE)
    assert [c.paper_id for c in report.to_out_of_scope] == [paper_id]
    assert _flags(db) == {paper_id: (False, True)}
    assert [row[5] for row in _audits(db)] == [{"to_out_of_scope": 1, "to_in_scope": 0}]


def test_apply_rescope_reads_a_doi_attached_by_a_writer_that_held_the_paper(
    db: TestDatabase, database: Database
) -> None:
    """寫入者先鎖住一篇原本沒有 DOI 的論文、替它掛上不符合前綴的 DOI、還沒 commit；套用等它 commit
    之後才讀，讀到新的 DOI：`in_scope` 維持 false，報表沒把它算成改回（第 2 輪修正 R2）。

    這篇寫入時起始年是 2030（模擬設定改過），所以存下的是 false；套用用正式的追蹤範圍，如果讀到的
    還是「沒有 DOI」，就會判成追蹤範圍內、把它改回 true（讀事實和鎖寫成同一句時就是這樣：等完鎖
    之後 DOI 子查詢仍是等鎖前的快照）。"""
    later = ScopeSettings(
        REAL_SCOPE.journals, start_year=2030, doi_prefixes=REAL_SCOPE.doi_prefixes
    )
    paper_id = _paper(database, 1, JAIS, None, scope=later)
    assert execute(db, "SELECT in_scope FROM paper") == [(False,)]
    other = Database(db.app_url, connect_timeout=5, pool_size=2)
    written = threading.Event()
    release = threading.Event()
    with_doi = ParsedPaper.model_validate(
        {
            "source": "openalex",
            "fetched_at": T2,
            "doi": "10.13140/rg.0.0.00000.00002",
            "openalex_id": "W700000001",
            "title": "Made-up study with a ResearchGate DOI",
            "journal_issn_l": JAIS,
            "publication_year": 2022,
        }
    )

    def write() -> None:
        with other.transaction() as connection:
            upsert_by_external_id(
                connection,
                with_doi,
                origin=PaperOrigin.TRACKED,
                excluded_reason=None,
                scope=REAL_SCOPE,
            )
            written.set()
            assert release.wait(30), "等太久：主執行緒沒有放行"

    writer = _Background(write)
    rescope = _Background(lambda: apply_rescope(SYSTEM, database, scope=REAL_SCOPE))
    writer.start()
    try:
        assert written.wait(30)
        rescope.start()
        _wait_until_a_backend_waits_on_a_lock(db)
        assert rescope.is_alive()
        # 寫入者還沒 commit：資料庫裡這篇仍沒有 DOI。
        assert execute(
            db, "SELECT count(*) FROM external_id WHERE paper_id = %s AND scheme = 'doi'", paper_id
        ) == [(0,)]
    finally:
        release.set()
        writer.join()
        rescope.join()

    assert writer.error is None, writer.error
    assert rescope.error is None, rescope.error
    assert rescope.result.to_in_scope == []
    assert rescope.result.to_out_of_scope == []
    assert rescope.result.no_doi_in_scope == 0
    assert execute(db, "SELECT in_scope FROM paper") == [(False,)]
    assert execute(
        db, "SELECT value_norm FROM external_id WHERE paper_id = %s AND scheme = 'doi'", paper_id
    ) == [("10.13140/rg.0.0.00000.00002",)]
    assert [row[5] for row in _audits(db)] == [{"to_out_of_scope": 0, "to_in_scope": 0}]


def test_a_failure_while_writing_the_audit_rolls_back_both_directions(
    db: TestDatabase, database: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    """兩個方向都有要改的論文，兩個 update 都做了之後寫稽核失敗：整個退回，論文的 `in_scope`、
    `lab_visible` 都是套用前的樣子，沒有稽核（Codex M5）。"""
    # 照正式前綴寫入、一開始就被標掉：(False, False)；放寬 JAIS 後會改回。
    back = _paper(database, 1, JAIS, "10.17705/1cais.1", scope=REAL_SCOPE)
    # 部署前寫入、在追蹤範圍內：(True, True)；DSS 的前綴不符，會被標掉。
    out = _paper(database, 2, DSS, "10.2139/ssrn.1")
    assert _flags(db) == {back: (False, False), out: (True, True)}
    scope = ScopeSettings(
        REAL_SCOPE.journals, start_year=REAL_SCOPE.start_year, doi_prefixes=((DSS, ("10.1016",)),)
    )
    before = _paper_table(db)
    inside: list[dict[uuid.UUID, tuple[bool, bool]]] = []

    def fail(connection: Any, event: Any) -> uuid.UUID:
        # 失敗前確認兩個 update 真的在這個交易裡寫了。
        rows = connection.execute(text("SELECT id, in_scope, lab_visible FROM paper")).all()
        inside.append({row[0]: (row[1], row[2]) for row in rows})
        raise RuntimeError("made-up audit failure")

    monkeypatch.setattr(rescope_service, "create_audit_event", fail)

    with pytest.raises(RuntimeError, match="made-up audit failure"):
        apply_rescope(SYSTEM, database, scope=scope)

    assert inside == [{back: (True, True), out: (False, True)}]
    assert _paper_table(db) == before
    assert _flags(db) == {back: (False, False), out: (True, True)}
    assert _audits(db) == []


# --- 同一個標題兩篇（TASK 第 6 點） -----------------------------------------------------------


def test_repository_copy_of_the_same_title_drops_out_and_the_publisher_version_stays(
    db: TestDatabase, database: Database
) -> None:
    title = "Made-up duplicated title on platform governance"
    repository = _paper(database, 1, ISR, "10.18154/rwth-0000-00001", title=title)
    publisher = _paper(database, 2, ISR, "10.1287/isre.0000.0001", title=title)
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
    paper_id = create_paper(database, doi="10.13140/rg.0.0.77777", title="Made-up library paper")
    insert_classification(db, paper_id, ["e_commerce"], ["experiment"])
    summary_id = insert_header(db, paper_id, "zh_summary", ZH_SUMMARY)
    snapshot = publish_snapshot(db)
    count_in_snapshot(db, paper_id, snapshot)
    assert api.send("PUT", f"/api/v1/library/{paper_id}", api.owner_token).status_code == 200
    fixed = api.fix(paper_id, api.owner_token)
    assert fixed.status_code == 200, fixed.text
    # 另一位成員回報中文重點的一欄可能有誤（Story 3.12）。
    reported = api.send(
        "POST",
        f"/api/v1/papers/{paper_id}/summary-reports",
        api.other_token,
        body={
            "field": "findings",
            "note": "（假資料）摘要沒有這句",
            "zh_summary_id": str(summary_id),
        },
    )
    assert reported.status_code == 200, reported.text
    reports_before = execute(
        db, "SELECT * FROM judgment_event WHERE kind = 'summary_report' ORDER BY id"
    )
    assert len(reports_before) == 1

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
    # 回報紀錄一字不變，論文頁那一欄的回報標記照舊（兩位成員都看得到）。
    assert (
        execute(db, "SELECT * FROM judgment_event WHERE kind = 'summary_report' ORDER BY id")
        == reports_before
    )
    for token in (api.owner_token, api.other_token):
        zh = api.paper(paper_id, token).json()["zh_summary"]["value"]
        assert zh["zh_summary_id"] == str(summary_id)
        assert zh["reported_fields"] == ["findings"]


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
        _work(1, "10.25300/misq/0000/00001"),
        _work(2, "10.13140/rg.0.0.10001"),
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
    # 套用前：暫存表只有兩篇有 DOI 的（照 `domain/collection.py`，沒有 DOI 的第 3 篇抓的時候
    # 就不收）。
    assert _staged_keys(db, run_id) == ["W600000001", "W600000002"]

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


def _store_raw(
    database: Database, store: FakeObjectStore, work: dict[str, Any], fetched_at: datetime
) -> None:
    """把這筆 OpenAlex 的原始資料存進物件儲存與 `raw_fetch`（reparse 會讀最新的那一筆）。"""
    record = RawRecord(
        RawSource.OPENALEX, work["id"].rsplit("/", 1)[-1], demo_work_bytes(work), fetched_at
    )
    store.objects[raw_object_key("openalex", record.sha256)] = compress_raw(record.content)
    store.content_types[raw_object_key("openalex", record.sha256)] = RAW_CONTENT_TYPE
    with database.transaction() as connection:
        create_raw_fetches(connection, [record])


def test_reparse_of_a_source_without_a_doi_keeps_a_flagged_paper_out_of_scope(
    db: TestDatabase, database: Database
) -> None:
    """資料庫那篇存了不符合前綴的 DOI、reparse 讀到的來源資料沒有 DOI：寫入時用這篇保有的全部 DOI
    判定，所以仍是追蹤範圍外，和 rescope 的結論一樣（Codex H1）。"""
    store = FakeObjectStore()
    work = demo_work(2, issn_l=IO)  # DOI 是 10.9999/demo.2：不是 I&O 的前綴
    with database.transaction() as connection:
        paper_id = upsert_by_external_id(
            connection,
            parse_openalex_work(demo_work_bytes(work), fetched_at=T1),
            origin=PaperOrigin.TRACKED,
            excluded_reason=None,
            scope=OLD_SCOPE,
        ).paper_id
    snapshot = publish_snapshot(db)
    count_in_snapshot(db, paper_id, snapshot)
    apply_rescope(SYSTEM, database, scope=REAL_SCOPE)
    assert _flags(db)[paper_id] == (False, True)
    _store_raw(database, store, {**work, "doi": None}, T2)

    result = reparse_papers(
        SYSTEM, database, store, scope=REAL_SCOPE, exclusion_rules=ExclusionRulesConfig(rules=())
    )

    assert result.updated == 1
    assert _flags(db)[paper_id] == (False, True)
    assert paper_id not in _counted(db)
    # DOI 還在那篇身上（這次的來源資料沒帶，不代表拿掉）。
    assert execute(
        db, "SELECT value_norm FROM external_id WHERE paper_id = %s AND scheme = 'doi'", paper_id
    ) == [("10.9999/demo.2",)]
    report = preview_rescope(SYSTEM, database, scope=REAL_SCOPE)
    assert (report.to_out_of_scope, report.to_in_scope) == ([], [])


def test_a_paper_with_two_dois_is_written_the_way_rescope_decides(
    db: TestDatabase, database: Database
) -> None:
    """一篇有兩個 DOI、一個符合前綴：這次帶來的是不符合的那個時，寫入仍判成追蹤範圍內（任一個
    符合就算），和 rescope 的結論相同；兩個都不符合時兩邊都判成追蹤範圍外（Codex H1）。"""
    matching = "10.1287/isre.0000.0002"
    repository = "10.18154/rwth-0000-00002"
    both = _paper(database, 1, ISR, matching)
    # 編的第二個 DOI，直接掛到同一篇（測試資料；`external_id` 只有 (scheme, value_norm) 唯一）。
    execute(
        db,
        "INSERT INTO external_id (paper_id, scheme, value_norm) VALUES (%s, 'doi', %s)",
        both,
        repository,
    )
    neither = _paper(database, 2, ISR, "10.2139/ssrn.0000002")
    execute(
        db,
        "INSERT INTO external_id (paper_id, scheme, value_norm) VALUES (%s, 'doi', %s)",
        neither,
        "10.18154/rwth-0000-00003",
    )

    # 每週更新或 reparse 帶來的是不符合的那個 DOI（比較新）。
    assert _paper(database, 1, ISR, repository, scope=REAL_SCOPE, fetched_at=T2) == both
    assert (
        _paper(database, 2, ISR, "10.18154/rwth-0000-00003", scope=REAL_SCOPE, fetched_at=T2)
        == neither
    )

    assert _flags(db) == {both: (True, True), neither: (False, True)}
    report = preview_rescope(SYSTEM, database, scope=REAL_SCOPE)
    assert report.multi_doi == 2
    assert (report.to_out_of_scope, report.to_in_scope) == ([], [])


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


# --- 分頁到第二頁以後（Gemini PR177-test 1）----------------------------------------------------


def _spy_pages(
    monkeypatch: pytest.MonkeyPatch,
) -> list[tuple[uuid.UUID | None, int, bool, list[uuid.UUID]]]:
    """記下 `services/rescope` 每讀一頁的（after_id, limit, lock, 讀到的 id）。"""
    calls: list[tuple[uuid.UUID | None, int, bool, list[uuid.UUID]]] = []
    original = list_scope_facts

    def spy(
        viewer: SystemViewer,
        connection: Any,
        *,
        after_id: uuid.UUID | None,
        limit: int,
        lock: bool = False,
    ) -> Any:
        # 分頁壞成不往下讀時讓測試失敗，而不是一直讀下去（13 篇每頁 1 篇是 14 次）。
        assert len(calls) < 50, "讀太多頁：分頁沒有往下走"
        page = original(viewer, connection, after_id=after_id, limit=limit, lock=lock)
        calls.append((after_id, limit, lock, [facts.paper_id for facts in page]))
        return page

    monkeypatch.setattr(rescope_service, "list_scope_facts", spy)
    return calls


def _assert_paged(
    calls: list[tuple[uuid.UUID | None, int, bool, list[uuid.UUID]]],
    paper_ids: list[uuid.UUID],
    batch_size: int,
    *,
    lock: bool,
) -> None:
    """真的分了頁：每頁最多 `batch_size` 篇、從上一頁最後一篇之後接著讀、最後一次是空的一頁；
    全部接起來剛好是每篇一次（照 id 排）。"""
    assert len(calls) == -(-len(paper_ids) // batch_size) + 1
    after: uuid.UUID | None = None
    seen: list[uuid.UUID] = []
    for after_id, limit, locked, page in calls:
        assert (after_id, limit, locked) == (after, batch_size, lock)
        assert len(page) <= batch_size
        seen.extend(page)
        if page:
            after = page[-1]
    assert calls[-1][3] == []
    assert seen == sorted(paper_ids)


@pytest.mark.parametrize("batch_size", [1, 3, 13])
def test_preview_over_several_pages_is_the_same_as_one_page(
    db: TestDatabase, database: Database, monkeypatch: pytest.MonkeyPatch, batch_size: int
) -> None:
    # 13 篇：每頁 1 篇（14 次讀取）、3 篇（最後一頁 1 篇）、13 篇（剛好一整頁，再讀一次空的）。
    ids, _ = _seed(database, db)
    whole = preview_rescope(SYSTEM, database, scope=REAL_SCOPE)
    calls = _spy_pages(monkeypatch)

    paged = preview_rescope(SYSTEM, database, scope=REAL_SCOPE, batch_size=batch_size)

    _assert_paged(calls, list(ids.values()), batch_size, lock=False)
    assert paged == whole
    assert paged.papers == len(CASES)
    assert {c.paper_id for c in paged.to_out_of_scope} == {ids[name] for name in FLAGGED}


@pytest.mark.parametrize("batch_size", [1, 3, 13])
def test_apply_over_several_pages_is_the_same_as_one_page(
    db: TestDatabase, database: Database, monkeypatch: pytest.MonkeyPatch, batch_size: int
) -> None:
    ids, _ = _seed(database, db)
    expected = preview_rescope(SYSTEM, database, scope=REAL_SCOPE)  # 一頁讀完
    calls = _spy_pages(monkeypatch)

    report = apply_rescope(SYSTEM, database, scope=REAL_SCOPE, batch_size=batch_size)

    _assert_paged(calls, list(ids.values()), batch_size, lock=True)
    assert report.applied is True
    assert report.audit_event_id is not None
    assert dataclasses.replace(report, applied=False, audit_event_id=None) == expected
    flags = _flags(db)
    for name, (_, _, kept) in CASES.items():
        assert flags[ids[name]] == (kept, True), name
    assert [row[5] for row in _audits(db)] == [{"to_out_of_scope": len(FLAGGED), "to_in_scope": 0}]

    # 反方向也分頁：放寬回舊設定，標掉的每一篇都改回來、一篇不多。
    calls.clear()
    back = apply_rescope(SYSTEM, database, scope=OLD_SCOPE, batch_size=batch_size)

    _assert_paged(calls, list(ids.values()), batch_size, lock=True)
    assert back.to_out_of_scope == []
    assert sorted(c.paper_id for c in back.to_in_scope) == sorted(ids[name] for name in FLAGGED)
    assert set(_flags(db).values()) == {(True, True)}
    assert [row[5] for row in _audits(db)] == [
        {"to_out_of_scope": len(FLAGGED), "to_in_scope": 0},
        {"to_out_of_scope": 0, "to_in_scope": len(FLAGGED)},
    ]


@pytest.mark.parametrize("batch_size", [0, -1, True])
def test_batch_size_must_be_a_positive_integer(
    db: TestDatabase, database: Database, batch_size: int
) -> None:
    _paper(database, 1, JAIS, "10.17705/1cais.1")
    before = _paper_table(db)

    with pytest.raises(ValueError, match="batch_size 要是正整數"):
        preview_rescope(SYSTEM, database, scope=REAL_SCOPE, batch_size=batch_size)
    with pytest.raises(ValueError, match="batch_size 要是正整數"):
        apply_rescope(SYSTEM, database, scope=REAL_SCOPE, batch_size=batch_size)

    assert _paper_table(db) == before
    assert _audits(db) == []


# --- 套用期間成員加文獻庫不用等（Gemini PR177-test 2、ADR-0065）------------------------------


@pytest.mark.parametrize("pause_at", ["update_papers_out_of_scope", "create_audit_event"])
def test_a_member_adds_the_paper_to_a_library_while_apply_rescope_holds_it(
    db: TestDatabase, database: Database, monkeypatch: pytest.MonkeyPatch, pause_at: str
) -> None:
    """套用讀完（論文列已用 `FOR NO KEY UPDATE` 鎖住）、還沒 commit 時，另一條連線把那一篇加進成員的
    文獻庫。停在兩個地方各一次：改 `in_scope` 之前，以及改完、寫稽核之前（UPDATE 本身拿的鎖也不能擋
    外鍵檢查）。外鍵檢查拿的 `FOR KEY SHARE` 和它不衝突，不等鎖就完成。判斷「沒被擋」用那條連線
    自己的 `lock_timeout`（1 秒）：被擋就丟「拿不到鎖」的錯、測試失敗；不是固定等幾秒。另外用
    `FOR UPDATE NOWAIT` 確認套用那時真的鎖著這一篇（不然「沒被擋」證明不了什麼）。"""
    # JAIS 名下、DOI 是 AIS 別本期刊的：照正式前綴會被標掉。
    paper_id = _paper(database, 1, JAIS, "10.17705/1cais.1")
    member = allow_member(
        SYSTEM, database, email="rescope.library@example.org", display_name="測試乙"
    )
    viewer = MemberViewer(member_id=member.member_id, is_admin=False)
    entered, release = _pause_before(monkeypatch, pause_at)
    other = Database(db.app_url, connect_timeout=5, pool_size=1)
    rescope = _Background(lambda: apply_rescope(SYSTEM, database, scope=REAL_SCOPE))
    rescope.start()
    try:
        assert entered.wait(30)
        with pytest.raises(psycopg.errors.LockNotAvailable):
            execute(db, "SELECT id FROM paper WHERE id = %s FOR UPDATE NOWAIT", paper_id)

        with other.transaction() as connection:
            connection.execute(text("SET LOCAL lock_timeout = '1s'"))
            item = create_library_item(
                connection,
                viewer,
                owner_id=member.member_id,
                paper_id=paper_id,
                added_via=AddedVia.MANUAL,
            )

        assert item is not None
        # 文獻庫那一筆已經 commit；套用還停著、沒有 commit。
        assert rescope.is_alive()
        assert execute(db, "SELECT owner_id, paper_id FROM library_item") == [
            (member.member_id, paper_id)
        ]
        assert execute(db, "SELECT in_scope FROM paper") == [(True,)]
    finally:
        release.set()
        rescope.join()

    assert rescope.error is None, rescope.error
    assert [c.paper_id for c in rescope.result.to_out_of_scope] == [paper_id]
    assert execute(db, "SELECT in_scope, lab_visible FROM paper") == [(False, True)]
    assert execute(db, "SELECT owner_id, paper_id FROM library_item") == [
        (member.member_id, paper_id)
    ]


# --- 指令的四條失敗路徑（Gemini PR177-test 3）--------------------------------------------------

# 編的連線字串（主機用保留的 .invalid 網域、密碼是假的）：未知例外的訊息裡帶著它。
FAKE_CONNECTION = "postgresql://someone:not-a-real-password@db.invalid/radar"


def _use_the_test_database(db: TestDatabase, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DATABASE_URL", db.app_url)
    monkeypatch.setenv("RADAR_CONFIG_DIR", str(ROOT / "config"))


def test_cli_config_error_exits_1_and_writes_nothing(
    db: TestDatabase, database: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    # 領域設定（config/*.yaml）錯了由指令的總入口先擋（「領域設定錯誤，沒有執行」）；走到這個指令
    # 自己的「設定錯誤」那一段的是環境變數的設定：少了 DATABASE_URL。
    _paper(database, 1, JAIS, "10.17705/1cais.1")
    _use_the_test_database(db, monkeypatch)
    monkeypatch.delenv("DATABASE_URL")
    before = _paper_table(db)

    result = _invoke("--apply")

    assert result.exit_code == 1
    assert result.stderr.splitlines() == [
        "設定錯誤，沒有重算追蹤範圍：",
        "- 缺少環境變數 DATABASE_URL",
    ]
    assert _paper_table(db) == before
    assert _audits(db) == []


def test_cli_apply_while_a_weekly_update_is_fetching_exits_1(
    db: TestDatabase, database: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    _paper(database, 1, JAIS, "10.17705/1cais.1")
    weekly_update(SYSTEM, database, FakeJobQueue().enqueue)
    [(run_id,)] = execute(db, "SELECT id FROM weekly_run")
    _use_the_test_database(db, monkeypatch)
    before = _paper_table(db)

    result = _invoke("--apply")

    assert result.exit_code == 1
    assert result.stderr.splitlines() == [
        f"每週更新正在進行（weekly_run {run_id}），等它發佈或失敗後再跑 radar rescope --apply"
    ]
    assert _paper_table(db) == before
    assert _audits(db) == []


def test_cli_apply_when_the_write_lock_is_lost_exits_1(
    db: TestDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    _use_the_test_database(db, monkeypatch)

    def lose_the_lock(*args: Any, **kwargs: Any) -> Any:
        raise AdvisoryLockLostError("OperationalError")

    monkeypatch.setattr(cli, "apply_rescope", lose_the_lock)

    result = _invoke("--apply")

    assert result.exit_code == 1
    assert result.stderr.splitlines() == [
        "寫入鎖已經不在了（OperationalError），這次作業中止；已經 commit 的交易不受影響"
        "；直接重跑 radar rescope --apply 即可"
    ]


@pytest.mark.parametrize("args", [(), ("--apply",)])
def test_cli_unknown_error_exits_1_without_the_connection_string(
    db: TestDatabase, monkeypatch: pytest.MonkeyPatch, args: tuple[str, ...]
) -> None:
    _use_the_test_database(db, monkeypatch)

    def fail(*args: Any, **kwargs: Any) -> Any:
        raise RuntimeError(f"could not connect to {FAKE_CONNECTION}")

    monkeypatch.setattr(cli, "preview_rescope", fail)
    monkeypatch.setattr(cli, "apply_rescope", fail)

    result = _invoke(*args)

    assert result.exit_code == 1
    assert result.stderr.splitlines() == ["重算追蹤範圍失敗（RuntimeError）；細節見日誌"]
    logged = [json.loads(line) for line in result.stdout.splitlines() if line.startswith("{")]
    assert [
        (entry["event"], entry["error_type"]) for entry in logged if entry["level"] == "error"
    ] == [("重算追蹤範圍失敗", "RuntimeError")]
    everything = result.stdout + result.stderr
    assert FAKE_CONNECTION not in everything
    assert "not-a-real-password" not in everything
    assert "db.invalid" not in everything
