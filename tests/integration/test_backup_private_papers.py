"""`radar backup --shared-only` 與成員私下加入的論文（Story 6.4、Kevin 決定 10、ADR-0051）對真的
PostgreSQL：

- 有成員匯入、全實驗室看不到的論文 → 拒絕備份，訊息只有篇數（不帶標題）；完整備份照常。
- 追蹤期刊抓到、不在追蹤範圍的論文（不是成員的資料）不擋；分享出去的（看得到的）也不擋。
- 還原那一側：只有共用資料的備份帶了成員私下加入的論文 → RR001、整個退回；完整模式照樣 commit；
  舊版的 `paper` 表沒有那兩欄時不查。

資料全是測試自己編的。
"""

import psycopg
import pytest

from radar.adapters.fake.object_store import FakeObjectStore
from radar.domain.backup import BackupMode, SharedOnlyBackupRefusedError
from tests.backup_support import Seeded
from tests.database import TestDatabase
from tests.integration.test_backup_service import (
    RESTORED,
    FakeDump,
    _backup,
    _guarded_restore,
    _request,
    seeded,
    source,
    target,
)
from tests.llm_support import execute

__all__ = ["seeded", "source", "target"]

PRIVATE_TITLE = "Canary Private Import Title 4b1d"


def _private_paper(db: TestDatabase, *, origin: str = "import", lab_visible: bool = False) -> None:
    execute(
        db,
        "INSERT INTO paper (title, in_scope, lab_visible, origin) VALUES (%s, false, %s, %s)",
        PRIVATE_TITLE,
        lab_visible,
        origin,
    )


@pytest.mark.parametrize("origin", ["import", "manual"])
def test_shared_only_backup_refuses_member_private_papers_by_count(
    source: TestDatabase, seeded: Seeded, origin: str
) -> None:
    _private_paper(source, origin=origin)
    store = FakeObjectStore()
    dump = FakeDump(source)

    with pytest.raises(SharedOnlyBackupRefusedError) as caught:
        _backup(source, store, dump, BackupMode.SHARED_ONLY)

    assert "1 篇成員私下加入的論文" in str(caught.value)
    assert PRIVATE_TITLE not in str(caught.value)
    assert dump.requests == []
    assert store.objects == {}
    assert _backup(source, FakeObjectStore(), FakeDump(source), BackupMode.FULL).counts


def test_the_refusal_counts_every_member_private_paper_and_nothing_else(
    source: TestDatabase, seeded: Seeded
) -> None:
    # 匯入的兩篇＋手填的一篇算；追蹤期刊抓到、不在範圍的，和分享出去的不算。
    for origin in ("import", "import", "manual"):
        _private_paper(source, origin=origin)
    _private_paper(source, origin="tracked")
    _private_paper(source, origin="import", lab_visible=True)

    with pytest.raises(SharedOnlyBackupRefusedError) as caught:
        _backup(source, FakeObjectStore(), FakeDump(source), BackupMode.SHARED_ONLY)

    assert "3 篇成員私下加入的論文" in str(caught.value)
    assert PRIVATE_TITLE not in str(caught.value)


@pytest.mark.parametrize(
    ("origin", "lab_visible"), [("tracked", False), ("import", True), ("expansion", True)]
)
def test_papers_that_are_not_member_private_do_not_block(
    source: TestDatabase, seeded: Seeded, origin: str, lab_visible: bool
) -> None:
    _private_paper(source, origin=origin, lab_visible=lab_visible)

    assert _backup(source, FakeObjectStore(), FakeDump(source), BackupMode.SHARED_ONLY).counts


PAPER_TABLE = " CREATE TABLE public.paper (origin text, lab_visible boolean);"


@pytest.mark.parametrize(
    "rows",
    [
        "INSERT INTO public.paper VALUES ('import', false);",
        "INSERT INTO public.paper VALUES ('manual', false);",
    ],
)
def test_member_private_papers_in_a_shared_only_restore_are_rolled_back(
    target: TestDatabase, rows: str
) -> None:
    with pytest.raises(psycopg.Error) as caught:
        _guarded_restore(target, _request(BackupMode.SHARED_ONLY), RESTORED + PAPER_TABLE + rows)

    assert caught.value.sqlstate == "RR001"
    assert not target.has_table("public.restored")
    _guarded_restore(target, _request(BackupMode.FULL), RESTORED + PAPER_TABLE + rows)
    # 完整模式不擋：整個還原 commit 了。
    assert target.has_table("public.restored")


def test_shared_and_out_of_scope_papers_restore(target: TestDatabase) -> None:
    shared = PAPER_TABLE + " INSERT INTO public.paper VALUES ('import', true), ('tracked', false);"
    _guarded_restore(target, _request(BackupMode.SHARED_ONLY), RESTORED + shared)
    assert target.has_table("public.restored")


def test_an_old_paper_table_without_the_columns_is_not_checked(target: TestDatabase) -> None:
    old = " CREATE TABLE public.paper (title text); INSERT INTO public.paper VALUES ('x');"
    _guarded_restore(target, _request(BackupMode.SHARED_ONLY), RESTORED + old)
    assert target.has_table("public.restored")
