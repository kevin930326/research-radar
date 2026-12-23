"""上傳項目清單的收尾（ADR-0013「2026-12-23 補：上傳項目清單多列、多回什麼」）對真的 PostgreSQL，
路由與成員照 `test_upload_reads.Api`（真的 services、假的物件儲存）：

- 剛到期的取代確認：到期 7 天內在預設清單、超過就不在，從變成 `expired` 的那一刻起算（不看批次
  時間，也不看 `status_changed_at`）；剛好滿 7 天的那一刻還在、多 1 微秒就不在；天數是
  `list_recent_days`。別的原因到期的、按了「不換」的不因此列出。超過 200 項時它最先被切掉，擠不掉還
  沒有結果的，也擠不掉最近幾天的（就算它們比它早有結果）。
- PDF 讀出的標題（`pdf_title`）與是不是自己手填的（`is_manual_entry`）：各種狀態照回；牽到的論文看
  不到了（刪掉的手填書目、移出文獻庫的私人論文）就什麼字都不回，不管它是對到的（含到期、按了
  「不換」之後）、候選（沒有別的候選時）還是論文頁上傳的目標（之後手填成別篇也一樣）；資料庫裡的
  標題不合格也不回，等確認的那一項照樣有候選。別人（含管理者）讀不到；日誌沒有；整份清單多一句
  查詢，不是每項一句。

論文、檔名、標題都是測試自己編的。
"""

import uuid
from dataclasses import replace
from datetime import datetime, timedelta
from typing import Any

import pytest
from structlog.testing import capture_logs

from radar.adapters.fake import FakeObjectStore
from radar.domain.uploads import UPLOAD_LIST_LIMIT, UploadStatus
from radar.domain.viewer import MemberViewer, SystemViewer
from radar.repo.db import Database
from radar.repo.uploads import (
    create_upload_batch,
    create_upload_item,
    list_upload_page_items,
    update_upload_item_reading,
)
from radar.services.library import delete_manual_entry, remove_library_item
from radar.services.uploads import (
    MatchOutcome,
    change_upload_item_status,
    confirm_upload_candidate,
    decline_upload_items,
    delete_pdf_file,
    list_upload_items,
    place_upload_on_paper,
    save_upload_manual_entry,
)
from tests.database import TestDatabase, connect_admin, migrate
from tests.integration.test_library_api import CountingDatabase
from tests.integration.test_upload_decide import MANUAL, _decide
from tests.integration.test_upload_match import (
    TITLE,
    FakeLookup,
    _item,
    _match,
    _row,
    _setup,
    _tracked,
)
from tests.integration.test_upload_purge import _purge
from tests.integration.test_upload_reads import (
    NOT_FOUND,
    Api,
    _age_batch,
    _batch_of,
    _by_id,
    _ids,
    _named,
    _pdf_id,
    _shape,
    _share,
    _walked,
)
from tests.integration.test_upload_replace import _old_and_new
from tests.integration.test_upload_target import mismatched, target_item
from tests.integration.upload_support import CONFIG, app_sql
from tests.llm_support import create_hidden_paper, execute

S = UploadStatus
OLD_BATCH_DAYS = 20
READ_TITLE = "Read Title Canary About Shared Lab Calendars"
PRIVATE_TITLE = "Private Reading Lists In Small Research Labs"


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


# --- 剛到期的取代確認 ---------------------------------------------------------------------------


def _set_released(
    db: TestDatabase,
    item: uuid.UUID,
    moment: datetime,
    *,
    status_changed_at: datetime | None = None,
) -> None:
    """把這一項變成 `expired` 的時間改成 `moment`；`status_changed_at` 沒給就是同一刻，和真的一樣。
    `released_at` 填了觸發器不准改，所以同 `_age_batch` 用管理員連線關掉這一條連線的觸發器；只為了
    做出「幾天前到期的」。"""
    with connect_admin(db.name) as admin:
        admin.execute("SET session_replication_role = replica")
        admin.execute(
            "UPDATE upload_item SET released_at = %s, status_changed_at = %s WHERE id = %s",
            (moment, moment if status_changed_at is None else status_changed_at, item),
        )


def _expired_ago(db: TestDatabase, item: uuid.UUID, days: float) -> None:
    ((now,),) = app_sql(db, "SELECT now()")
    _set_released(db, item, now - timedelta(days=days))


def _expired_replace(
    db: TestDatabase, database: Database, store: FakeObjectStore, owner: MemberViewer
) -> uuid.UUID:
    """一項等確認取代、真的經定時清理到期的；它的批次是 20 天前建立的（離「最近 7 天」很遠），原本
    那一份的批次也是，所以預設清單只可能因為「剛到期」列出它。"""
    _paper, old, new = _old_and_new(database, store, owner)
    _age_batch(db, old, OLD_BATCH_DAYS)
    _age_batch(db, new, OLD_BATCH_DAYS)
    _purge(database, store, later=timedelta(days=7, minutes=1))
    assert _row(db, new)["status"] == "expired"
    return new


def _many(
    database: Database, owner: MemberViewer, count: int, *path: UploadStatus
) -> list[uuid.UUID]:
    """現在建立的一批 `count` 項，每一項照 `path` 改狀態。"""
    with database.transaction() as connection:
        batch = create_upload_batch(
            connection, owner_id=owner.member_id, declared=False, share_out_of_scope=False
        )
        items = [
            create_upload_item(
                connection,
                item_id=uuid.uuid7(),
                batch_id=batch.id,
                owner_id=owner.member_id,
                sha256="d" * 64,
                size_bytes=10,
                original_filename="many.pdf",
            ).id
            for _ in range(count)
        ]
    for item in items:
        for target in path:
            assert change_upload_item_status(SystemViewer(), database, item, target) is not None
    return items


def _finished_with_its_batch(db: TestDatabase, item: uuid.UUID, days: float) -> None:
    """這一項那一整批改成 `days` 天前建立、同一刻就都有了結果。"""
    _age_batch(db, item, days)
    with connect_admin(db.name) as admin:
        admin.execute("SET session_replication_role = replica")
        admin.execute(
            "UPDATE upload_item SET released_at = upload_batch.created_at,"
            " status_changed_at = upload_batch.created_at FROM upload_batch"
            " WHERE upload_batch.id = upload_item.batch_id AND upload_batch.id = %s",
            (_batch_of(db, item),),
        )


@pytest.mark.parametrize(
    ("days", "listed"),
    [(0, True), (6.9, True), (7.1, False), (8, False)],
    ids=["just_expired", "day_7", "just_over_7_days", "day_8"],
)
def test_an_expired_replace_stays_in_the_default_list_for_seven_days(
    db: TestDatabase,
    database: Database,
    store: FakeObjectStore,
    api: Api,
    days: float,
    listed: bool,
) -> None:
    item = _expired_replace(db, database, store, api.alice)
    _expired_ago(db, item, days)

    default = api.items(api.alice_token)
    batch = api.items(api.alice_token, _batch_of(db, item))

    assert (_ids(default), default["total"]) == (([str(item)], 1) if listed else ([], 0))
    # 不管幾天前到期，用那一批的 batch_id 一直讀得到。
    assert _ids(batch) == [str(item)]
    assert (batch["items"][0]["status"], batch["items"][0]["prior_status"]) == (
        "expired",
        "replace_confirm",
    )
    assert api.items(api.bob_token) == {"items": [], "total": 0}


def test_exactly_seven_days_is_in_and_one_microsecond_more_is_out(
    db: TestDatabase, database: Database, store: FakeObjectStore, api: Api
) -> None:
    # `now()` 在同一個交易裡不變：先讀出來，再把到期時間改成剛好 7 天前與多 1 微秒，在同一個交易裡
    # 各查一次。
    item = _expired_replace(db, database, store, api.alice)

    def listed_when_released_at(moment: datetime) -> list[uuid.UUID]:
        _set_released(db, item, moment)
        rows, _total = list_upload_page_items(
            api.alice, connection, batch_id=None, recent_days=7, limit=UPLOAD_LIST_LIMIT
        )
        return [row.item.id for row in rows]

    with database.transaction() as connection:
        now = connection.exec_driver_sql("SELECT now()").scalar_one()
        exactly = now - timedelta(days=7)
        assert listed_when_released_at(exactly) == [item]
        assert listed_when_released_at(exactly - timedelta(microseconds=1)) == []


@pytest.mark.parametrize(
    ("released_days", "changed_days", "listed"),
    [(6, 8, True), (8, 6, False)],
    ids=["only_released_at_is_recent", "only_status_changed_at_is_recent"],
)
def test_the_window_starts_at_released_at_not_at_status_changed_at(
    db: TestDatabase,
    database: Database,
    store: FakeObjectStore,
    api: Api,
    released_days: int,
    changed_days: int,
    listed: bool,
) -> None:
    # 平常兩欄是同一刻，分不出用的是哪一欄；這裡讓它們落在 7 天的兩側。
    item = _expired_replace(db, database, store, api.alice)
    ((now,),) = app_sql(db, "SELECT now()")
    _set_released(
        db,
        item,
        now - timedelta(days=released_days),
        status_changed_at=now - timedelta(days=changed_days),
    )

    assert _ids(api.items(api.alice_token)) == ([str(item)] if listed else [])


def test_the_window_is_the_recent_days_setting(
    db: TestDatabase, database: Database, store: FakeObjectStore, api: Api
) -> None:
    item = _expired_replace(db, database, store, api.alice)
    _expired_ago(db, item, 3)
    seen = []
    for days in (2, 4):
        setup = replace(_decide(store), config=CONFIG.model_copy(update={"list_recent_days": days}))
        found = list_upload_items(api.alice, database, setup)
        seen.append([entry.item.id for entry in found.entries])

    assert seen == [[], [item]]


def test_other_expired_items_and_a_kept_pdf_do_not_come_back(
    db: TestDatabase, database: Database, store: FakeObjectStore, api: Api
) -> None:
    # 都是剛剛才有結果、批次在 20 天前：沒收完就到期的、處理失敗到期的、按了「不換」的，照舊不列。
    alice = api.alice
    never_read = _walked(database, alice, (S.EXPIRED,), size=10)
    failed = _walked(database, alice, (S.IDENTIFYING, S.FAILED, S.EXPIRED), size=10)
    _paper, old, kept = _old_and_new(database, store, alice)
    decline_upload_items(alice, database, _decide(store), [kept])
    for item in (never_read, failed, old, kept):
        _age_batch(db, item, OLD_BATCH_DAYS)
    assert app_sql(db, "SELECT status, prior_status FROM upload_item WHERE id = %s", kept) == [
        ("declined", "replace_confirm")
    ]

    assert api.items(api.alice_token) == {"items": [], "total": 0}


@pytest.mark.parametrize(
    "path",
    [(S.EXPIRED,), (S.IDENTIFYING, S.FAILED), (S.IDENTIFYING, S.NEEDS_MANUAL), (S.IDENTIFYING,)],
    ids=["recent_and_finished", "failed", "awaiting", "processing"],
)
def test_over_the_cap_the_expired_replace_is_cut_first(
    db: TestDatabase,
    database: Database,
    store: FakeObjectStore,
    api: Api,
    path: tuple[UploadStatus, ...],
) -> None:
    expired = _expired_replace(db, database, store, api.alice)
    others = _many(database, api.alice, UPLOAD_LIST_LIMIT, *path)
    if path == (S.EXPIRED,):
        # 同一層只看批次時間：這一批 3 天前建立、當時就有結果，比「剛剛才到期」早，照樣先挑它。
        _finished_with_its_batch(db, others[0], 3)

    body = api.items(api.alice_token)

    assert _ids(body) == [str(item) for item in others]
    assert str(expired) not in _ids(body)
    assert body["total"] == UPLOAD_LIST_LIMIT + 1


def test_over_the_cap_an_even_older_unfinished_item_beats_the_expired_replace(
    db: TestDatabase, database: Database, store: FakeObjectStore, api: Api
) -> None:
    # 失敗的那一項的批次比到期的那一項還舊：照狀態分層先挑它，不是只比批次時間。剩一個名額時才輪到
    # 到期的那一項，順序照批次時間。
    alice = api.alice
    unfinished = _walked(database, alice, (S.IDENTIFYING, S.FAILED), size=10)
    _age_batch(db, unfinished, OLD_BATCH_DAYS + 10)
    expired = _expired_replace(db, database, store, alice)
    recent = _many(database, alice, UPLOAD_LIST_LIMIT - 2, S.EXPIRED)

    fits = api.items(api.alice_token)
    more = _many(database, alice, 1, S.EXPIRED)
    over = api.items(api.alice_token)

    names = [str(item) for item in recent]
    assert _ids(fits) == [str(unfinished), str(expired), *names]
    assert fits["total"] == UPLOAD_LIST_LIMIT
    assert _ids(over) == [str(unfinished), *names, str(more[0])]
    assert over["total"] == UPLOAD_LIST_LIMIT + 1


# --- PDF 讀出的標題、是不是自己手填的 -----------------------------------------------------------


def _new_fields(item: dict[str, Any]) -> tuple[str | None, bool]:
    return item["pdf_title"], item["is_manual_entry"]


def _manual(
    db: TestDatabase, database: Database, store: FakeObjectStore, owner: MemberViewer
) -> tuple[uuid.UUID, uuid.UUID]:
    """（項目, 論文）：PDF 讀出的標題和手填的標題一模一樣的手填書目（沒勾聲明，不用先刪 PDF）。"""
    item = _item(database, store, owner, declared=False, doi=None, title=MANUAL.title)
    assert _match(database, _setup(store, FakeLookup()), item) is MatchOutcome.NEEDS_MANUAL
    decided = save_upload_manual_entry(owner, database, _decide(store), item, MANUAL)
    assert decided.status is S.MATCHED
    return item, _row(db, item)["paper"]


@pytest.mark.parametrize(
    "path",
    [
        (),
        (S.NEEDS_MANUAL,),
        (S.LOOKUP_DEFERRED,),
        (S.MISMATCH_CONFIRM,),
        (S.FAILED,),
        (S.OVER_QUOTA,),
        (S.NEEDS_MANUAL, S.DECLINED),
    ],
    ids=lambda path: path[-1].value if path else "identifying",
)
def test_an_item_without_a_paper_shows_the_title_read_from_its_pdf(
    database: Database, api: Api, path: tuple[UploadStatus, ...]
) -> None:
    unread = _walked(database, api.alice, (S.IDENTIFYING, *path), size=10)
    item = _walked(database, api.alice, (S.IDENTIFYING,), size=10)
    with database.transaction() as connection:
        assert update_upload_item_reading(
            connection, item, doi=None, title=READ_TITLE, page_count=3
        )
    for target in path:
        assert change_upload_item_status(SystemViewer(), database, item, target) is not None

    listed = _by_id(api.items(api.alice_token))

    assert listed[str(item)]["paper"] is None
    assert _new_fields(listed[str(item)]) == (READ_TITLE, False)
    assert _new_fields(listed[str(unread)]) == (None, False)


def test_items_with_a_paper_show_their_own_title_and_only_manual_entries_are_marked(
    db: TestDatabase, database: Database, store: FakeObjectStore, api: Api
) -> None:
    # 每一項讀出的標題都不同，而且和論文標題不同：回的是那一份 PDF 的，不是論文的，也沒有串到別項。
    alice = api.alice
    titles: dict[uuid.UUID, tuple[str, bool]] = {}
    doi = "10.1/wrapup-paper"
    _tracked(database, doi, title=TITLE)

    def read(sha: str, outcome: MatchOutcome, title: str, **options: Any) -> uuid.UUID:
        item = _named(
            database, store, alice, filename="a.pdf", sha=sha * 64, title=title, **options
        )
        assert _match(database, _setup(store, FakeLookup()), item) is outcome
        titles[item] = (title, False)
        return item

    read("a", MatchOutcome.MATCHED, f"{READ_TITLE} One", doi=doi)
    read("a", MatchOutcome.DUPLICATE, f"{READ_TITLE} Two", doi=doi)
    read("b", MatchOutcome.REPLACE_CONFIRM, f"{READ_TITLE} Three", doi=doi)
    asking = read("c", MatchOutcome.NEEDS_CONFIRM, f"{TITLE} Draft")
    manual, manual_paper = _manual(db, database, store, alice)
    titles[manual] = (MANUAL.title, True)
    # 論文頁上傳到自己的手填書目：先是「是另一篇」（還沒對到，不標），放在這一篇之後標。
    elsewhere = mismatched(database, store, alice, manual_paper, sha="e" * 64)
    titles[elsewhere] = (TITLE, False)

    listed = _by_id(api.items(api.alice_token))

    assert {key: _new_fields(item) for key, item in listed.items()} == {
        str(key): value for key, value in titles.items()
    }
    assert listed[str(asking)]["candidate"]["title"] == TITLE
    assert listed[str(elsewhere)]["target_paper"]["id"] == str(manual_paper)

    assert place_upload_on_paper(alice, database, _decide(store), elsewhere).status is S.MATCHED
    placed = _by_id(api.items(api.alice_token))[str(elsewhere)]
    assert (placed["paper"]["id"], *_new_fields(placed)) == (str(manual_paper), TITLE, True)


def test_a_just_expired_replace_keeps_its_title(
    db: TestDatabase, database: Database, store: FakeObjectStore, api: Api
) -> None:
    item = _expired_replace(db, database, store, api.alice)

    (listed,) = api.items(api.alice_token)["items"]

    assert (listed["id"], *_new_fields(listed)) == (str(item), TITLE, False)


def test_a_deleted_manual_entry_takes_the_same_title_read_from_the_pdf_with_it(
    db: TestDatabase, database: Database, store: FakeObjectStore, api: Api
) -> None:
    # 三項的 PDF 都讀出和手填標題一模一樣的字：對到它的、還在問是不是它的（候選）、從它的論文頁上傳
    # 讀出像別篇的（目標）。刪掉那筆書目之後三項照列，但回應裡沒有它的任何一個字。
    alice = api.alice
    item, paper = _manual(db, database, store, alice)
    asking = _item(
        database, store, alice, declared=False, doi=None, title=MANUAL.title, sha="b" * 64
    )
    assert _match(database, _setup(store, FakeLookup()), asking) is MatchOutcome.NEEDS_CONFIRM
    aimed = mismatched(database, store, alice, paper, sha="c" * 64)
    execute(db, "UPDATE upload_item SET title = %s WHERE id = %s", MANUAL.title, aimed)
    before = _by_id(api.items(api.alice_token))
    assert {key: _new_fields(value) for key, value in before.items()} == {
        str(item): (MANUAL.title, True),
        str(asking): (MANUAL.title, False),
        str(aimed): (MANUAL.title, False),
    }
    assert before[str(asking)]["candidate"]["id"] == str(paper)

    assert delete_manual_entry(alice, database, paper) == paper
    response = api.get("/api/v1/upload-items", api.alice_token)
    batch = api.get("/api/v1/upload-items", api.alice_token, {"batch_id": str(_batch_of(db, item))})

    after = _by_id(response.json())
    assert {key: (value["status"], *_new_fields(value)) for key, value in after.items()} == {
        str(item): ("matched", None, False),
        str(asking): ("needs_confirm", None, False),
        str(aimed): ("mismatch_confirm", None, False),
    }
    # 資料庫裡那一項讀出的標題還在，是回應不給。
    assert app_sql(db, "SELECT title FROM upload_item WHERE id = %s", item) == [(MANUAL.title,)]
    for shown in (response, batch):
        assert shown.status_code == 200
        for text in (MANUAL.title, MANUAL.venue, MANUAL.doi):
            assert text is not None
            assert text not in shown.text


def test_a_deleted_target_hides_the_title_in_every_later_status(
    db: TestDatabase, database: Database, store: FakeObjectStore, api: Api
) -> None:
    # 從自己手填書目的論文頁上傳，PDF 讀出的標題和它一樣；辨認之前那筆書目刪掉了。之後不管走到哪個
    # 狀態（請填書目、再手填成別篇），都不回那個標題。
    alice = api.alice
    _manual_item, paper = _manual(db, database, store, alice)
    item = target_item(database, store, alice, paper, doi=None, title=MANUAL.title, sha="b" * 64)
    before = _by_id(api.items(api.alice_token))[str(item)]
    assert (before["status"], *_new_fields(before)) == ("identifying", MANUAL.title, False)

    assert delete_manual_entry(alice, database, paper) == paper
    assert _match(database, _setup(store, FakeLookup()), item) is MatchOutcome.NEEDS_MANUAL
    asked = api.get("/api/v1/upload-items", api.alice_token)
    other = replace(MANUAL, title="Another Manual Entry About Field Diaries", doi=None)
    saved = save_upload_manual_entry(alice, database, _decide(store), item, other)
    assert saved.status is S.MATCHED
    filled = api.get("/api/v1/upload-items", api.alice_token)

    waiting, placed = (_by_id(shown.json())[str(item)] for shown in (asked, filled))
    assert (waiting["status"], waiting["paper"], *_new_fields(waiting)) == (
        "needs_manual",
        None,
        None,
        False,
    )
    # 現在對到的那一篇看得到，旗標問的是它；標題還是不回。
    assert (placed["status"], placed["paper"]["title"], *_new_fields(placed)) == (
        "matched",
        other.title,
        None,
        True,
    )
    # 資料庫裡讀出的標題還在，是回應不給。
    assert app_sql(db, "SELECT title FROM upload_item WHERE id = %s", item) == [(MANUAL.title,)]
    for shown in (asked, filled):
        assert MANUAL.title not in shown.text


@pytest.mark.parametrize("ending", ["expired", "declined"])
def test_a_finished_replace_of_a_deleted_manual_entry_shows_neither_field(
    db: TestDatabase, database: Database, store: FakeObjectStore, api: Api, ending: str
) -> None:
    # 手填書目有 PDF，另一份讀出同樣標題的 PDF 按了「是這一篇」、停在等確認取代；到期或按「不換」
    # 之後才刪掉 PDF 與書目。不是論文頁上傳的，所以只靠對到的論文判斷。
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
    if ending == "expired":
        _purge(database, store, later=timedelta(days=7, minutes=1))
    else:
        decline_upload_items(alice, database, _decide(store), [new])

    before = _by_id(api.items(api.alice_token))[str(new)]
    delete_pdf_file(alice, database, _decide(store), _pdf_id(db, old))
    assert delete_manual_entry(alice, database, paper) == paper
    response = api.get("/api/v1/upload-items", api.alice_token)
    after = _by_id(response.json())[str(new)]

    assert (before["status"], before["prior_status"]) == (ending, "replace_confirm")
    assert (before["target_paper"], *_new_fields(before)) == (None, MANUAL.title, True)
    assert (after["status"], after["paper"], *_new_fields(after)) == (ending, None, None, False)
    assert MANUAL.title not in response.text


def test_a_private_paper_removed_from_the_library_takes_the_title_with_it(
    database: Database, store: FakeObjectStore, api: Api
) -> None:
    alice = api.alice
    paper = create_hidden_paper(
        database, doi="10.9/wrapup-import", openalex_id="W9201", title=PRIVATE_TITLE
    )
    _share(database, alice, paper)
    item = _item(
        database, store, alice, declared=False, doi="10.9/wrapup-import", title=PRIVATE_TITLE
    )
    assert _match(database, _setup(store, FakeLookup()), item) is MatchOutcome.MATCHED
    (before,) = api.items(api.alice_token)["items"]
    assert _new_fields(before) == (PRIVATE_TITLE, False)

    assert remove_library_item(alice, database, paper) is not None
    response = api.get("/api/v1/upload-items", api.alice_token)

    (after,) = response.json()["items"]
    assert (after["id"], after["paper"], *_new_fields(after)) == (str(item), None, None, False)
    assert PRIVATE_TITLE not in response.text


def test_a_stored_title_that_is_not_acceptable_is_not_shown(
    db: TestDatabase, database: Database, api: Api
) -> None:
    # 正常寫不進這種標題（讀 PDF 時就驗過）；假裝資料庫裡有一筆壞的，清單照樣讀得到、標題不回。
    good = _walked(database, api.alice, (S.IDENTIFYING,), size=10)
    bad = _walked(database, api.alice, (S.IDENTIFYING,), size=10)
    execute(db, "UPDATE upload_item SET title = %s WHERE id = %s", READ_TITLE, good)
    execute(db, "UPDATE upload_item SET title = %s WHERE id = %s", f"\u202e{READ_TITLE}", bad)

    listed = _by_id(api.items(api.alice_token))

    assert listed[str(good)]["pdf_title"] == READ_TITLE
    assert listed[str(bad)]["pdf_title"] is None


def test_an_unacceptable_title_waiting_for_confirmation_keeps_its_candidate(
    db: TestDatabase, database: Database, store: FakeObjectStore, api: Api
) -> None:
    # 等確認的每次讀清單都拿標題重算候選：壞標題也不能讓整份清單讀不到。候選還在，所以標題是空的只會
    # 是因為它不合格，不是因為沒有候選。
    alice = api.alice
    paper = _tracked(database, "10.1/wrapup-candidate", title=TITLE)
    good, bad = (
        _item(database, store, alice, declared=False, doi=None, title=TITLE, sha=sha * 64)
        for sha in "ab"
    )
    for item in (good, bad):
        assert _match(database, _setup(store, FakeLookup()), item) is MatchOutcome.NEEDS_CONFIRM
    execute(db, "UPDATE upload_item SET title = %s WHERE id = %s", f"\u202e{TITLE}", bad)

    listed = _by_id(api.items(api.alice_token))

    assert {
        key: (item["status"], item["candidate"]["id"], *_new_fields(item))
        for key, item in listed.items()
    } == {
        str(good): ("needs_confirm", str(paper), TITLE, False),
        str(bad): ("needs_confirm", str(paper), None, False),
    }


@pytest.mark.parametrize("is_admin", [False, True], ids=["member", "admin"])
def test_another_member_reads_neither_field(
    db: TestDatabase, database: Database, store: FakeObjectStore, api: Api, is_admin: bool
) -> None:
    # 兩人各傳了同一篇：各自只看得到自己那一份讀出的標題。甲另有一筆手填書目，乙（就算是管理者）拿
    # 甲的批次 ID 來問，和不存在的一樣。
    execute(db, "UPDATE member SET is_admin = %s WHERE id = %s", is_admin, api.bob.member_id)
    _tracked(database, "10.1/wrapup-both", title=TITLE)
    alices = f"{READ_TITLE} Of Alice"
    bobs = f"{READ_TITLE} Of Bob"
    owned = []
    for owner, title in ((api.alice, alices), (api.bob, bobs)):
        item = _named(database, store, owner, filename="a.pdf", doi="10.1/wrapup-both", title=title)
        assert _match(database, _setup(store, FakeLookup()), item) is MatchOutcome.MATCHED
        owned.append(item)
    manual, _paper = _manual(db, database, store, api.alice)

    mine = _by_id(api.items(api.alice_token))
    response = api.get("/api/v1/upload-items", api.bob_token)

    assert _new_fields(mine[str(owned[0])]) == (alices, False)
    assert _new_fields(mine[str(manual)]) == (MANUAL.title, True)
    assert {key: _new_fields(item) for key, item in _by_id(response.json()).items()} == {
        str(owned[1]): (bobs, False)
    }
    missing = api.get("/api/v1/upload-items", api.bob_token, {"batch_id": str(uuid.uuid7())})
    assert missing.json() == NOT_FOUND
    for item in (owned[0], manual):
        asked = api.get(
            "/api/v1/upload-items", api.bob_token, {"batch_id": str(_batch_of(db, item))}
        )
        assert _shape(asked) == _shape(missing)
    for text in (alices, MANUAL.title):
        assert text not in response.text


def test_listing_logs_neither_the_filename_nor_the_title_read_from_the_pdf(
    db: TestDatabase, database: Database, store: FakeObjectStore, api: Api
) -> None:
    filename = "wrapup-log-canary.pdf"
    item = _named(database, store, api.alice, filename=filename, title=READ_TITLE)
    assert _match(database, _setup(store, FakeLookup()), item) is MatchOutcome.NEEDS_MANUAL
    manual, paper = _manual(db, database, store, api.alice)

    with capture_logs() as logs:
        before = _by_id(api.items(api.alice_token))
        assert delete_manual_entry(api.alice, database, paper) == paper
        after = _by_id(api.items(api.alice_token))

    assert (before[str(item)]["filename"], before[str(item)]["pdf_title"]) == (filename, READ_TITLE)
    assert before[str(manual)]["pdf_title"] == MANUAL.title
    assert after[str(manual)]["pdf_title"] is None
    assert logs
    for text in (filename, READ_TITLE, MANUAL.title):
        assert text not in repr(logs)


def test_the_manual_flag_is_one_query_for_the_whole_list(
    db: TestDatabase, store: FakeObjectStore
) -> None:
    counting = CountingDatabase(db.app_url)
    api = Api(counting, store)

    def add_and_measure(start: int, stop: int) -> list[str]:
        for number in range(start, stop):
            doi = f"10.1/wrapup-many-{number}"
            _tracked(counting, doi)
            item = _named(counting, store, api.alice, filename="a.pdf", doi=doi, title=READ_TITLE)
            assert _match(counting, _setup(store, FakeLookup()), item) is MatchOutcome.MATCHED
        counting.statements.clear()
        assert len(api.items(api.alice_token)["items"]) == stop - 1
        return list(counting.statements)

    few, many = add_and_measure(1, 3), add_and_measure(3, 12)

    assert len(few) == len(many)
    for statements in (few, many):
        assert len([sql for sql in statements if "AS is_manual_entry" in sql]) == 1
