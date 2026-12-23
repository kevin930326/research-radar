"""上傳項目清單的 `has_my_pdf`（mcp-1225 PR 1、ADR-0013「畫面怎麼分得出」2026-12-23 補）對真的
PostgreSQL，路由與成員照 `test_upload_reads.Api`（真的 services、假的物件儲存）：

- 等確認取代到期的那一項：自己在這一篇現在還有 PDF 是真、刪掉了是否、刪掉又放一份新的又是真（不追
  當初那一份，已知限制）；用那一批的 `batch_id` 讀也一樣。
- 只看自己的：別人在同一篇有 PDF 時我的照樣是否；別人（含管理者）讀不到這一項，也就讀不到這個值。
- 論文已經看不到（刪掉的手填書目）時是否：書目還有 PDF 時刪不掉，所以看不到就是沒有了。
- 其他狀態一律空值，就算那一篇有自己的 PDF。
- 和等確認取代共用同一句查詢，不是每項一句；同一份清單裡，`replace`（「原本的」）只有等確認的有，
  到期的就算還有 PDF 也是空值。

論文、檔名都是測試自己編的。
"""

import uuid
from datetime import timedelta
from typing import Any

import pytest

from radar.adapters.fake import FakeObjectStore
from radar.domain.uploads import UploadStatus
from radar.domain.viewer import MemberViewer, SystemViewer
from radar.repo.db import Database
from radar.services.library import delete_manual_entry
from radar.services.uploads import (
    MatchOutcome,
    change_upload_item_status,
    confirm_upload_candidate,
    confirm_upload_replace,
    decline_upload_items,
    delete_pdf_file,
    save_upload_manual_entry,
)
from tests.database import TestDatabase, migrate
from tests.integration.test_library_api import CountingDatabase
from tests.integration.test_upload_decide import MANUAL, _decide
from tests.integration.test_upload_match import FakeLookup, _item, _match, _row, _setup, _tracked
from tests.integration.test_upload_purge import _purge
from tests.integration.test_upload_reads import (
    NOT_FOUND,
    Api,
    _batch_of,
    _by_id,
    _matched,
    _pdf_id,
    _walked,
)
from tests.integration.test_upload_replace import _another, _old_and_new
from tests.llm_support import execute

S = UploadStatus
DOI = "10.1/expired-replace"


@pytest.fixture
def db(fresh_database: TestDatabase) -> TestDatabase:
    migrate(fresh_database)
    return fresh_database


@pytest.fixture
def database(db: TestDatabase) -> Database:
    return Database(db.app_url, connect_timeout=5, pool_size=4)


@pytest.fixture
def store() -> FakeObjectStore:
    return FakeObjectStore()


@pytest.fixture
def api(database: Database, store: FakeObjectStore) -> Api:
    return Api(database, store)


def _expire(database: Database, store: FakeObjectStore) -> None:
    """定時清理跑一次，等確認取代的都到期。"""
    _purge(database, store, later=timedelta(days=7, minutes=1))


def _shown(api: Api, token: str, item: uuid.UUID) -> tuple[str, str | None, bool | None]:
    listed: dict[str, Any] = _by_id(api.items(token))[str(item)]
    return listed["status"], listed["prior_status"], listed["has_my_pdf"]


def _delete_pdf(
    db: TestDatabase,
    database: Database,
    store: FakeObjectStore,
    owner: MemberViewer,
    item: uuid.UUID,
) -> None:
    delete_pdf_file(owner, database, _decide(store), _pdf_id(db, item))


def test_an_expired_replace_says_whether_i_still_have_a_pdf_of_that_paper(
    db: TestDatabase, database: Database, store: FakeObjectStore, api: Api
) -> None:
    _paper, old, new = _old_and_new(database, store, api.alice, doi=DOI)
    _expire(database, store)

    assert _shown(api, api.alice_token, new) == ("expired", "replace_confirm", True)

    _delete_pdf(db, database, store, api.alice, old)
    assert _shown(api, api.alice_token, new) == ("expired", "replace_confirm", False)
    (in_batch,) = api.items(api.alice_token, _batch_of(db, new))["items"]
    assert in_batch["has_my_pdf"] is False

    # 刪掉之後又放一份新的：算「還有」，不追當初那一份（已知限制）。
    _matched(database, store, api.alice, DOI, sha="c" * 64)
    assert _shown(api, api.alice_token, new) == ("expired", "replace_confirm", True)


@pytest.mark.parametrize("is_admin", [False, True], ids=["member", "admin"])
def test_only_my_own_pdf_counts_and_nobody_else_reads_the_value(
    db: TestDatabase, database: Database, store: FakeObjectStore, api: Api, is_admin: bool
) -> None:
    # 乙對同一篇有 PDF、甲沒有：甲的是否，不會因為乙的變成真。乙（就算是管理者）看不到甲的這一項，
    # 拿甲的批次 ID 來問和不存在的一樣。
    execute(db, "UPDATE member SET is_admin = %s WHERE id = %s", is_admin, api.bob.member_id)
    _paper, old, new = _old_and_new(database, store, api.alice, doi=DOI)
    bobs = _matched(database, store, api.bob, DOI, sha="d" * 64)
    _expire(database, store)
    _delete_pdf(db, database, store, api.alice, old)

    assert _shown(api, api.alice_token, new) == ("expired", "replace_confirm", False)
    bobs_list = _by_id(api.items(api.bob_token))
    assert set(bobs_list) == {str(bobs)}
    assert bobs_list[str(bobs)]["has_my_pdf"] is None
    asked = api.get("/api/v1/upload-items", api.bob_token, {"batch_id": str(_batch_of(db, new))})
    assert (asked.status_code, asked.json()) == (404, NOT_FOUND)


def test_two_members_with_an_expired_replace_of_the_same_paper_each_read_their_own(
    db: TestDatabase, database: Database, store: FakeObjectStore, api: Api
) -> None:
    _paper, old, new = _old_and_new(database, store, api.alice, doi=DOI)
    _matched(database, store, api.bob, DOI, sha="d" * 64)
    bobs = _another(database, store, api.bob, sha="e" * 64, doi=DOI)
    _expire(database, store)
    _delete_pdf(db, database, store, api.alice, old)

    assert _shown(api, api.alice_token, new) == ("expired", "replace_confirm", False)
    assert _shown(api, api.bob_token, bobs) == ("expired", "replace_confirm", True)


def test_when_the_paper_is_gone_the_value_is_false(
    db: TestDatabase, database: Database, store: FakeObjectStore, api: Api
) -> None:
    # 手填書目有 PDF、另一份停在等確認取代、到期；之後刪掉 PDF 與書目（有 PDF 時書目刪不掉）。
    alice = api.alice
    old = _item(database, store, alice, declared=True, doi=None, title=MANUAL.title)
    assert _match(database, _setup(store, FakeLookup()), old) is MatchOutcome.NEEDS_MANUAL
    saved = save_upload_manual_entry(alice, database, _decide(store), old, MANUAL)
    assert saved.status is S.MATCHED
    paper = _row(db, old)["paper"]
    new = _item(database, store, alice, declared=True, doi=None, title=MANUAL.title, sha="b" * 64)
    assert _match(database, _setup(store, FakeLookup()), new) is MatchOutcome.NEEDS_CONFIRM
    asked = confirm_upload_candidate(alice, database, _decide(store), new, paper_id=paper)
    assert asked.status is S.REPLACE_CONFIRM
    _expire(database, store)
    assert _shown(api, api.alice_token, new) == ("expired", "replace_confirm", True)

    _delete_pdf(db, database, store, alice, old)
    assert delete_manual_entry(alice, database, paper) == paper

    listed = _by_id(api.items(api.alice_token))[str(new)]
    assert (listed["paper"], listed["has_my_pdf"]) == (None, False)


def test_every_other_status_has_no_value_even_with_my_pdf_on_the_paper(
    db: TestDatabase, database: Database, store: FakeObjectStore, api: Api
) -> None:
    alice = api.alice
    _paper, old, replacing = _old_and_new(database, store, alice, doi=DOI)
    declined = _another(database, store, alice, sha="c" * 64, doi=DOI)
    decline_upload_items(alice, database, _decide(store), [declined])
    same = _item(database, store, alice, declared=True, doi=DOI)
    assert _match(database, _setup(store, FakeLookup()), same) is MatchOutcome.DUPLICATE
    _tracked(database, "10.1/expired-replace-2")
    second = _matched(database, store, alice, "10.1/expired-replace-2", sha="d" * 64)
    swapped = _another(database, store, alice, sha="e" * 64, doi="10.1/expired-replace-2")
    confirm_upload_replace(alice, database, _decide(store), swapped)
    processing = _walked(database, alice, (S.IDENTIFYING,), size=10)
    failed = _walked(database, alice, (S.IDENTIFYING, S.FAILED), size=10, declared=False)
    # 別的原因到期（處理失敗之後）的那一種，對到的論文欄位是空的。
    gone = _walked(database, alice, (S.IDENTIFYING, S.FAILED), size=10, declared=False)
    assert change_upload_item_status(SystemViewer(), database, gone, S.EXPIRED) is not None

    listed = _by_id(api.items(api.alice_token))

    assert {key: (item["status"], item["prior_status"]) for key, item in listed.items()} == {
        str(old): ("matched", "identifying"),
        str(replacing): ("replace_confirm", "identifying"),
        str(declined): ("declined", "replace_confirm"),
        str(same): ("duplicate", "identifying"),
        str(second): ("matched", "identifying"),
        str(swapped): ("matched", "replace_confirm"),
        str(processing): ("identifying", "received"),
        str(failed): ("failed", "identifying"),
        str(gone): ("expired", "failed"),
    }
    assert {item["has_my_pdf"] for item in listed.values()} == {None}
    # 等確認取代的那一項照舊帶「原本的」。
    assert listed[str(replacing)]["replace"]["current"] is not None


def test_the_value_shares_one_query_with_the_waiting_replaces(
    db: TestDatabase, store: FakeObjectStore
) -> None:
    counting = CountingDatabase(db.app_url)
    api = Api(counting, store)

    def measure() -> list[str]:
        counting.statements.clear()
        api.items(api.alice_token)
        return list(counting.statements)

    expired = [
        _old_and_new(counting, store, api.alice, doi=f"10.1/expired-many-{number}")[2]
        for number in range(3)
    ]
    waiting = measure()
    _expire(counting, store)
    still_waiting = _old_and_new(counting, store, api.alice, doi="10.1/expired-many-3")[2]
    mixed = measure()

    assert len(waiting) == len(mixed)
    for statements in (waiting, mixed):
        assert len([sql for sql in statements if "FROM pdf_file" in sql]) == 1

    # 兩種共用那一句查詢的結果，但「原本的」只給等確認的那一項。
    listed = _by_id(api.items(api.alice_token))
    for item in expired:
        assert _shown(api, api.alice_token, item) == ("expired", "replace_confirm", True)
        assert listed[str(item)]["replace"] is None
    replace = listed[str(still_waiting)]["replace"]
    assert (replace["current"]["size_bytes"], replace["incoming"]["size_bytes"]) == (1000, 2000)
    assert listed[str(still_waiting)]["has_my_pdf"] is None
