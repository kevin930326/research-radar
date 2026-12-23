"""畫面要讀的端點對真的 PostgreSQL（ADR-0013「2026-12-19 補：畫面要讀的端點」）：兩位成員經開發環境
的假登入拿到真的 session，路由用正式的 `install_api_routes`（上傳路由是真的 services、假的物件
儲存）。

- 上傳項目清單：還沒有結果的不管哪一批都列，
  結果出來的只列 7 天內建立的批次（6.9 天前已經有結果的列、8 天前的不列）；批次時間、
  批次內順序（舊到新）；最多 200 項，超過時等確認的最先（較新的 200 個 `failed` 也擠不掉舊的等確認）
  、再來其他還沒有結果的、剩下的名額給新的，`total` 是全部；`batch_id` 只列那一批，別人的、不存在、
  不是 UUID 同一個 404；乙看甲的清單是空的。論文只帶現在看得到的：對到的、候選、
  論文頁上傳的目標各自帶，變成看不到（移出文獻庫的私人論文、刪掉的手填書目）就是 null、
  回應裡沒有它的文字；別人的私人論文不會是候選。取代確認帶原本的與新的兩份（檔名、頁數、上傳時間、
  大小各不同），原本的被刪了是 null（不會拿到別人的）。真的過了 7 天、剛到期：預設清單與
  `batch_id` 都列那一項，是 `expired`、上一個狀態 `replace_confirm`，舊的那一份還開得到（PR 2 轉來；
  2026-12-23 改成也列，超過 7 天就不列的測試在 `test_upload_items_wrapup.py`）。
  沒勾聲明的照樣回檔名給本人。檔名、標題、DOI 都不進日誌。
- 已用空間：上傳、等確認取代（不算）、確認取代、刪 PDF、超過配額（從低於上限開始，經收檔的粗檢查、
  辨認時才成為 `over_quota`）之後，每一步都和配額檢查讀的 `count_upload_quota().counted` 同一個
  數字；每一種會影響配額的狀態逐一比；乙的用量不影響甲；別的成員的舊分頁 409。
- 文獻庫篩選：加入方式（不給、upload、shared_list、manual）×有我的 PDF×不在追蹤範圍，16 種組合各
  一條、各自手寫答案；不帶參數和帶預設值完全一樣；先在論文頁加入、之後才傳 PDF 的那一篇不在 upload、
  在有我的 PDF；刪掉的 PDF（含有一份等確認取代的）不算；一次請求只讀一次 PDF；帶篩選翻頁（加入
  方式，以及加入方式＋有我的 PDF）；每一列的 `has_my_pdf`、
  `is_manual_entry`；別人的 PDF 不算。
- 論文頁：我的 PDF（ID、檔名、上傳時間）、自己的手填書目的出處與 DOI（沒填是 null，物件照給）；兩人
  對同一篇各有一份時只看得到自己的；別人看同一篇沒有這些；刪了 PDF 就空了。

論文、檔名、標題都是測試自己編的；PDF 只用測試自己組的位元組。
"""

import json
import uuid
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from functools import partial
from typing import Any
from urllib.parse import quote

import pytest
from fastapi.testclient import TestClient
from httpx2 import Response
from structlog.testing import capture_logs

from radar.adapters.fake import FakeObjectStore
from radar.adapters.fake.login import pick_member_identity
from radar.domain.auth_settings import AuthSettings, Environment
from radar.domain.library import LIBRARY_PAGE_SIZE, AddedVia
from radar.domain.paper_page import journal_key_for
from radar.domain.uploads import ManualEntry, UploadStatus
from radar.domain.viewer import MemberViewer, SystemViewer
from radar.entrypoints.api.app import REQUEST_ID_HEADER, create_app
from radar.entrypoints.api.auth import EXPECTED_MEMBER_HEADER, SESSION_COOKIE, build_auth_routes
from radar.entrypoints.api.main import install_api_routes
from radar.entrypoints.api.uploads import FILENAME_HEADER, build_upload_routes
from radar.repo.db import Database
from radar.repo.library import create_library_item
from radar.repo.uploads import (
    count_member_upload_status,
    count_upload_quota,
    create_upload_batch,
    create_upload_item,
    list_live_pdf_files,
    update_upload_item_reading,
    update_upload_item_stored,
)
from radar.services import library as library_service
from radar.services.library import add_library_item, delete_manual_entry, remove_library_item
from radar.services.members import allow_member
from radar.services.uploads import (
    MatchOutcome,
    change_upload_item_status,
    confirm_upload_replace,
    delete_pdf_file,
    save_upload_manual_entry,
)
from tests.database import TestDatabase, connect_admin, migrate
from tests.integration.test_upload_decide import MANUAL, _decide, _to_confirm, _to_manual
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
from tests.integration.test_upload_replace import _old_and_new
from tests.integration.test_upload_target import target_item
from tests.integration.upload_support import CONFIG, app_sql, counted_item, stored_key
from tests.llm_support import (
    create_hidden_paper,
    library_routes,
    paper_list_routes,
    paper_page_setup,
    paper_routes,
)
from tests.pdf_samples import make_pdf

DEV_ORIGIN = "http://localhost:8000"
NOW = datetime(2026, 12, 19, 9, 0, tzinfo=UTC)
CANARY_FILENAME = "canary-filename-5c1e"
NOT_FOUND = {"type": "about:blank", "title": "Not Found", "status": 404, "code": "not_found"}
S = UploadStatus


@pytest.fixture
def db(fresh_database: TestDatabase) -> TestDatabase:
    migrate(fresh_database)
    return fresh_database


@pytest.fixture
def database(db: TestDatabase) -> Database:
    return Database(db.app_url, connect_timeout=5, pool_size=4)


class Api:
    """真的 app（正式的 `install_api_routes`，上傳路由照 `main()` 的組法）＋兩位登入的成員。"""

    def __init__(self, database: Database, store: FakeObjectStore) -> None:
        settings = AuthSettings(environment=Environment.DEVELOPMENT, fake_login=True)
        app = create_app(readiness_check=lambda: True)
        journals = paper_page_setup().journals
        install_api_routes(
            app,
            auth_routes=build_auth_routes(database, settings, pick_member_identity, lambda: NOW),
            paper_routes=paper_routes(database, now=NOW),
            library_routes=library_routes(database),
            paper_list_routes=paper_list_routes(database),
            upload_routes=build_upload_routes(
                database, _decide(store), journal_key=partial(journal_key_for, journals)
            ),
        )
        self.client = TestClient(app, base_url="https://testserver")
        self.alice, self.alice_token = self._log_in(database, "reads.alice@example.com", "測試甲")
        self.bob, self.bob_token = self._log_in(database, "reads.bob@example.com", "測試乙")

    def _log_in(self, database: Database, email: str, name: str) -> tuple[MemberViewer, str]:
        member_id = allow_member(SystemViewer(), database, email=email, display_name=name).member_id
        response = self.client.post(
            "/api/v1/auth/fake-login",
            json={"member_id": str(member_id)},
            headers={"Origin": DEV_ORIGIN},
        )
        assert response.status_code == 200, response.text
        self.client.cookies.clear()
        name_value, _, rest = response.headers["set-cookie"].partition("=")
        assert name_value == SESSION_COOKIE
        return MemberViewer(member_id=member_id, is_admin=False), rest.split(";", 1)[0]

    def _headers(self, token: str | None, extra: dict[str, str] | None) -> dict[str, str]:
        headers = {"Origin": DEV_ORIGIN, **(extra or {})}
        if token is not None:
            headers["Cookie"] = f"{SESSION_COOKIE}={token}"
        return headers

    def get(
        self,
        path: str,
        token: str | None,
        params: dict[str, str] | None = None,
        headers: dict[str, str] | None = None,
    ) -> Response:
        self.client.cookies.clear()
        return self.client.get(path, headers=self._headers(token, headers), params=params)

    def upload(self, token: str, content: bytes, filename: str) -> uuid.UUID:
        """經 API 建一批勾了聲明的上傳、收一份（收檔的粗檢查是真的那一段）；回項目 ID。"""
        self.client.cookies.clear()
        created = self.client.post(
            "/api/v1/uploads",
            json={"declared": True, "share_out_of_scope": False, "file_count": 1},
            headers=self._headers(token, None),
        )
        assert created.status_code == 201, created.text
        self.client.cookies.clear()
        received = self.client.put(
            f"/api/v1/uploads/{created.json()['id']}/items",
            content=content,
            headers=self._headers(
                token,
                {FILENAME_HEADER: quote(filename, safe=""), "Content-Type": "application/pdf"},
            ),
        )
        assert received.status_code == 201, received.text
        return uuid.UUID(received.json()["id"])

    def items(self, token: str, batch_id: object = None) -> dict[str, Any]:
        params = None if batch_id is None else {"batch_id": str(batch_id)}
        response = self.get("/api/v1/upload-items", token, params)
        assert response.status_code == 200, response.text
        assert response.headers["cache-control"] == "no-store"
        body: dict[str, Any] = response.json()
        return body

    def storage(self, token: str) -> dict[str, Any]:
        response = self.get("/api/v1/me/storage", token)
        assert response.status_code == 200, response.text
        assert response.headers["cache-control"] == "no-store"
        body: dict[str, Any] = response.json()
        return body

    def library(self, token: str, params: dict[str, str] | None = None) -> dict[str, Any]:
        response = self.get("/api/v1/library", token, params)
        assert response.status_code == 200, response.text
        body: dict[str, Any] = response.json()
        return body


@pytest.fixture
def store() -> FakeObjectStore:
    return FakeObjectStore()


@pytest.fixture
def api(database: Database, store: FakeObjectStore) -> Api:
    return Api(database, store)


def _shape(response: Response) -> tuple[int, bytes, dict[str, str]]:
    headers = {k: v for k, v in response.headers.items() if k.lower() != REQUEST_ID_HEADER.lower()}
    return response.status_code, response.content, headers


def _batch_of(db: TestDatabase, item: uuid.UUID) -> uuid.UUID:
    ((batch,),) = app_sql(db, "SELECT batch_id FROM upload_item WHERE id = %s", item)
    return uuid.UUID(str(batch))


def _age_batch(db: TestDatabase, item: uuid.UUID, days: float) -> None:
    """把這一項的批次的建立時間改成 `days` 天前。批次建好之後觸發器只准改看過結果的時間，所以用
    管理員連線關掉這一條連線的觸發器（`session_replication_role = replica`，和 `test_uploads.py`
    的前例一樣）；只為了做出「舊的批次」，不是被測的東西。"""
    with connect_admin(db.name) as admin:
        admin.execute("SET session_replication_role = replica")
        admin.execute(
            "UPDATE upload_batch SET created_at = now() - make_interval(secs => %s) WHERE id = %s",
            (days * 86400, _batch_of(db, item)),
        )


def _pdf_id(db: TestDatabase, object_id: uuid.UUID) -> uuid.UUID:
    ((pdf_id,),) = app_sql(db, "SELECT id FROM pdf_file WHERE object_id = %s", object_id)
    return uuid.UUID(str(pdf_id))


def _counted(database: Database, owner: MemberViewer) -> int:
    with database.transaction() as connection:
        return count_upload_quota(SystemViewer(), connection, owner_id=owner.member_id).counted


def _ids(body: dict[str, Any]) -> list[str]:
    return [item["id"] for item in body["items"]]


def _by_id(body: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {item["id"]: item for item in body["items"]}


def _matched(
    database: Database,
    store: FakeObjectStore,
    owner: MemberViewer,
    doi: str,
    *,
    declared: bool = True,
    size: int = 1000,
    sha: str = "a" * 64,
) -> uuid.UUID:
    item = _item(database, store, owner, declared=declared, doi=doi, size=size, sha=sha)
    assert _match(database, _setup(store, FakeLookup()), item) is MatchOutcome.MATCHED
    return item


def _named(
    database: Database,
    store: FakeObjectStore,
    owner: MemberViewer,
    *,
    filename: str,
    declared: bool = True,
    doi: str | None = None,
    title: str | None = TITLE,
    size: int = 1000,
    sha: str = "a" * 64,
    page_count: int = 3,
) -> uuid.UUID:
    """和 `test_upload_match._item` 同一個做法，只是檔名與頁數自己給：一批一項，勾了聲明的保存好
    一份，讀好了（DOI、標題、頁數）停在 `identifying`。"""
    item_id = uuid.uuid7()
    with database.transaction() as connection:
        made = create_upload_batch(
            connection, owner_id=owner.member_id, declared=declared, share_out_of_scope=False
        )
        create_upload_item(
            connection,
            item_id=item_id,
            batch_id=made.id,
            owner_id=owner.member_id,
            sha256=sha,
            size_bytes=size,
            original_filename=filename,
        )
        if declared:
            assert update_upload_item_stored(connection, item_id)
    if declared:
        store.put(stored_key(owner, item_id), sha.encode(), content_type="application/pdf")
    assert change_upload_item_status(SystemViewer(), database, item_id, S.IDENTIFYING)
    with database.transaction() as connection:
        assert update_upload_item_reading(
            connection, item_id, doi=doi, title=title, page_count=page_count
        )
    return item_id


def _walked(
    database: Database,
    owner: MemberViewer,
    path: tuple[UploadStatus, ...],
    *,
    size: int,
    declared: bool = True,
) -> uuid.UUID:
    """這位成員一批一項（只有紀錄），照 `path` 一步一步改狀態（空的就停在 `received`）。"""
    with database.transaction() as connection:
        made = create_upload_batch(
            connection, owner_id=owner.member_id, declared=declared, share_out_of_scope=False
        )
        item = create_upload_item(
            connection,
            item_id=uuid.uuid7(),
            batch_id=made.id,
            owner_id=owner.member_id,
            sha256="e" * 64,
            size_bytes=size,
            original_filename="walked.pdf",
        )
    for target in path:
        assert change_upload_item_status(SystemViewer(), database, item.id, target) is not None
    return item.id


def _share(database: Database, owner: MemberViewer, *papers: uuid.UUID) -> None:
    """準備資料：把這幾篇放進這位成員的文獻庫（像從分享清單加入；私人論文因此看得到）。"""
    with database.transaction() as connection:
        for paper in papers:
            assert create_library_item(
                connection,
                SystemViewer(),
                owner_id=owner.member_id,
                paper_id=paper,
                added_via=AddedVia.SHARED_LIST,
            )


# --- 上傳項目清單 -------------------------------------------------------------------------------


def test_the_list_keeps_pending_items_of_old_batches_and_everything_of_recent_ones(
    db: TestDatabase, database: Database, store: FakeObjectStore, api: Api
) -> None:
    alice = api.alice
    paper = _tracked(database, "10.1/reads-window")
    _tracked(database, "10.1/reads-window-recent")
    old_done = _matched(database, store, alice, "10.1/reads-window")
    old_pending = _to_manual(database, store, alice, declared=True)
    recent_done = _matched(database, store, alice, "10.1/reads-window-recent", sha="e" * 64)
    today = _to_confirm(database, store, alice, declared=False)
    _age_batch(db, old_done, 8)
    _age_batch(db, old_pending, 7.5)
    _age_batch(db, recent_done, 6.9)

    body = api.items(api.alice_token)

    # 8 天前已經有結果的不列；7.5 天前還沒有結果的列；6.9 天前已經有結果的也列（7 天內的批次）。
    assert _ids(body) == [str(old_pending), str(recent_done), str(today)]
    assert body["total"] == 3
    assert body["items"][1]["status"] == "matched"
    ((created_at,),) = app_sql(db, "SELECT created_at FROM upload_item WHERE id = %s", old_pending)
    first = dict(body["items"][0])
    assert datetime.fromisoformat(first.pop("created_at")) == created_at
    assert first == {
        "id": str(old_pending),
        "batch_id": str(_batch_of(db, old_pending)),
        "filename": f"{CANARY_FILENAME}.pdf",
        "status": "needs_manual",
        "prior_status": "identifying",
        "manual_reason": "not_found",
        "declared": True,
        "size_bytes": 1000,
        "page_count": 3,
        "paper": None,
        "candidate": None,
        "target_paper": None,
        "replace": None,
        "pdf_title": None,
        "is_manual_entry": False,
        "has_my_pdf": None,
    }
    # 已經對到、但批次超過 7 天的不列；那一批用 batch_id 還是讀得到。
    old_batch = api.items(api.alice_token, _batch_of(db, old_done))
    assert _ids(old_batch) == [str(old_done)]
    assert old_batch["items"][0]["paper"]["id"] == str(paper)


def test_over_the_cap_items_still_waiting_are_picked_before_newer_finished_ones(
    db: TestDatabase, database: Database, api: Api
) -> None:
    # 8 天前那一批有一項還要處理（`/me/status` 會算它）；之後一批 200 項都已經有結果。超過 200 項時
    # 要處理的那一項一定在清單裡，剩下的 199 個名額給新的；順序照批次時間（它在最前面）。
    alice = api.alice
    waiting = _walked(database, alice, (S.IDENTIFYING, S.NEEDS_MANUAL), size=10)
    _age_batch(db, waiting, 8)
    with database.transaction() as connection:
        batch = create_upload_batch(
            connection, owner_id=alice.member_id, declared=False, share_out_of_scope=False
        )
        finished = [
            create_upload_item(
                connection,
                item_id=uuid.uuid7(),
                batch_id=batch.id,
                owner_id=alice.member_id,
                sha256="d" * 64,
                size_bytes=10,
                original_filename="many.pdf",
            ).id
            for _ in range(200)
        ]
    for item in finished:
        assert change_upload_item_status(SystemViewer(), database, item, S.EXPIRED) is not None

    body = api.items(api.alice_token)

    assert _ids(body) == [str(waiting), *(str(item) for item in finished[1:])]
    assert body["total"] == 201
    assert body["items"][0]["status"] == "needs_manual"


def test_over_the_cap_an_old_awaiting_item_beats_200_newer_failed_ones(
    db: TestDatabase, database: Database, api: Api
) -> None:
    # 第二輪修正 Y1：較新的 200 項都還沒放掉（`failed`），8 天前那一項在等確認（`/me/status` 的等
    # 確認數是 1）。超過 200 項時等確認的一定在清單裡，剩下的 199 個名額才給失敗的（新的先挑）。
    alice = api.alice
    waiting = _walked(database, alice, (S.IDENTIFYING, S.NEEDS_MANUAL), size=10)
    _age_batch(db, waiting, 8)
    with database.transaction() as connection:
        batch = create_upload_batch(
            connection, owner_id=alice.member_id, declared=False, share_out_of_scope=False
        )
        failed = [
            create_upload_item(
                connection,
                item_id=uuid.uuid7(),
                batch_id=batch.id,
                owner_id=alice.member_id,
                sha256="d" * 64,
                size_bytes=10,
                original_filename="many.pdf",
            ).id
            for _ in range(200)
        ]
    for item in failed:
        for target in (S.IDENTIFYING, S.FAILED):
            assert change_upload_item_status(SystemViewer(), database, item, target) is not None

    body = api.items(api.alice_token)

    with database.transaction() as connection:
        assert count_member_upload_status(alice, connection).awaiting == 1
    assert _ids(body) == [str(waiting), *(str(item) for item in failed[1:])]
    assert body["total"] == 201
    assert body["items"][0]["status"] == "needs_manual"
    assert {item["status"] for item in body["items"][1:]} == {"failed"}


def test_a_matched_item_shows_the_paper_and_a_needs_confirm_item_its_candidate(
    database: Database, store: FakeObjectStore, api: Api
) -> None:
    alice = api.alice
    paper = _tracked(database, "10.1/reads-paper", title=TITLE)
    matched = _matched(database, store, alice, "10.1/reads-paper")
    asking = _to_confirm(database, store, alice, declared=False, title=TITLE)

    listed = _by_id(api.items(api.alice_token))

    expected = {
        "id": str(paper),
        "title": TITLE,
        "journal": "misq",
        "journal_issn_l": "0276-7783",
        "publication_year": 2024,
    }
    assert listed[str(matched)]["paper"] == expected
    assert listed[str(matched)]["candidate"] is None
    assert listed[str(asking)]["status"] == "needs_confirm"
    assert listed[str(asking)]["paper"] is None
    assert listed[str(asking)]["candidate"] == expected


def test_an_item_uploaded_from_a_paper_page_shows_its_target(
    database: Database, store: FakeObjectStore, api: Api
) -> None:
    paper = _tracked(database, "10.1/reads-target")
    item = target_item(database, store, api.alice, paper, doi=None, title=None)

    (listed,) = api.items(api.alice_token)["items"]

    assert listed["id"] == str(item)
    assert listed["status"] == "identifying"
    assert listed["target_paper"]["id"] == str(paper)
    assert listed["paper"] is None


CANDIDATE_TITLE = "Private Ledger Practices In Small Research Labs"
TARGET_TITLE = "Quiet Notebook Habits Of Graduate Students"
IMPORTED_TITLE = "Shared Drive Folders As Informal Archives"


def test_a_candidate_target_or_paper_that_becomes_hidden_is_null(
    database: Database, store: FakeObjectStore, api: Api
) -> None:
    # 三篇私人匯入的論文（實驗室看不到），都在甲的文獻庫所以甲看得到：一篇是等確認的候選、一篇是
    # 論文頁上傳的目標、一篇是沒勾聲明對到的論文。甲把三篇都移出文獻庫之後就看不到了：三欄都是
    # null，項目照列，回應裡沒有它們的標題。
    alice = api.alice
    candidate = create_hidden_paper(
        database, doi="10.9/reads-cand", openalex_id="W9101", title=CANDIDATE_TITLE
    )
    target = create_hidden_paper(
        database, doi="10.9/reads-aim", openalex_id="W9102", title=TARGET_TITLE
    )
    imported = create_hidden_paper(
        database, doi="10.9/reads-import", openalex_id="W9103", title=IMPORTED_TITLE
    )
    _share(database, alice, candidate, target, imported)
    asking = _to_confirm(database, store, alice, declared=False, title=CANDIDATE_TITLE)
    aimed = target_item(database, store, alice, target, doi=None, title=None)
    matched = _matched(database, store, alice, "10.9/reads-import", declared=False, sha="f" * 64)
    before = _by_id(api.items(api.alice_token))
    assert before[str(asking)]["candidate"]["id"] == str(candidate)
    assert before[str(aimed)]["target_paper"]["id"] == str(target)
    assert before[str(matched)]["paper"]["id"] == str(imported)

    for paper in (candidate, target, imported):
        assert remove_library_item(alice, database, paper) is not None
    response = api.get("/api/v1/upload-items", api.alice_token)

    after = _by_id(response.json())
    assert (after[str(asking)]["status"], after[str(asking)]["candidate"]) == (
        "needs_confirm",
        None,
    )
    assert (after[str(aimed)]["status"], after[str(aimed)]["target_paper"]) == (
        "identifying",
        None,
    )
    assert (after[str(matched)]["status"], after[str(matched)]["paper"]) == ("matched", None)
    for title in (CANDIDATE_TITLE, TARGET_TITLE, IMPORTED_TITLE):
        assert title not in response.text


def test_another_members_private_paper_is_never_the_candidate(
    database: Database, store: FakeObjectStore, api: Api
) -> None:
    # 乙私下匯入一篇標題和甲讀出的一模一樣的論文（只在乙的文獻庫）；甲看得到的只有一篇差一個字的。
    # 甲的候選是看得到的那一篇：相似度查詢只在甲看得到的論文裡找（`find_title_candidate` 的
    # `visible_papers_to_member_only`），乙的那一篇連排名都不參加。
    near = _tracked(
        database,
        "10.1/reads-near",
        title="Platform Governance And Complementor Conduct In App Markets",
    )
    bobs = create_hidden_paper(database, doi="10.9/reads-bobs", openalex_id="W9104", title=TITLE)
    _share(database, api.bob, bobs)
    asking = _to_confirm(database, store, api.alice, declared=False, title=TITLE)

    listed = _by_id(api.items(api.alice_token))[str(asking)]

    assert listed["candidate"]["id"] == str(near)


def test_a_deleted_manual_entry_shows_no_paper_and_none_of_its_text(
    db: TestDatabase, database: Database, store: FakeObjectStore, api: Api
) -> None:
    # PR 3 轉來：刪掉的手填書目論文列還在，但誰都看不到；清單上那一項的論文是 null，回應裡沒有它的
    # 標題、出處、DOI。
    alice = api.alice
    item = _to_manual(database, store, alice, declared=False)
    decision = save_upload_manual_entry(alice, database, _decide(store), item, MANUAL)
    assert decision.status is UploadStatus.MATCHED
    paper = _row(db, item)["paper"]
    before = api.items(api.alice_token)
    assert before["items"][0]["paper"]["title"] == MANUAL.title

    assert delete_manual_entry(alice, database, paper) == paper
    response = api.get("/api/v1/upload-items", api.alice_token)

    (listed,) = response.json()["items"]
    assert listed["id"] == str(item)
    assert listed["status"] == "matched"
    assert listed["paper"] is None
    for text in (MANUAL.title, MANUAL.venue, MANUAL.doi):
        assert text is not None
        assert text not in response.text


def test_a_replace_confirm_item_carries_the_current_and_the_incoming_pdf(
    db: TestDatabase, database: Database, store: FakeObjectStore, api: Api
) -> None:
    # 兩份的檔名、頁數、大小都不同（對調了測得出來）；乙對同一篇也有一份，甲刪掉原本的之後
    # `current` 是 null，不會變成乙的。
    alice = api.alice
    doi = "10.1/reads-replace"
    paper = _tracked(database, doi)
    old = _named(database, store, alice, filename="old-version.pdf", doi=doi, size=1000)
    assert _match(database, _setup(store, FakeLookup()), old) is MatchOutcome.MATCHED
    new = _named(
        database,
        store,
        alice,
        filename="new-version.pdf",
        doi=doi,
        size=2000,
        sha="b" * 64,
        page_count=5,
    )
    assert _match(database, _setup(store, FakeLookup()), new) is MatchOutcome.REPLACE_CONFIRM
    bobs = _named(database, store, api.bob, filename="bob-version.pdf", doi=doi, sha="c" * 64)
    assert _match(database, _setup(store, FakeLookup()), bobs) is MatchOutcome.MATCHED

    listed = _by_id(api.items(api.alice_token))

    replacing = listed[str(new)]
    assert replacing["status"] == "replace_confirm"
    assert replacing["paper"]["id"] == str(paper)
    current, incoming = replacing["replace"]["current"], replacing["replace"]["incoming"]
    assert (current["filename"], current["page_count"], current["size_bytes"]) == (
        "old-version.pdf",
        3,
        1000,
    )
    assert (incoming["filename"], incoming["page_count"], incoming["size_bytes"]) == (
        "new-version.pdf",
        5,
        2000,
    )
    ((old_created, new_created),) = app_sql(
        db,
        "SELECT (SELECT uploaded_at FROM pdf_file WHERE object_id = %s),"
        " (SELECT created_at FROM upload_item WHERE id = %s)",
        old,
        new,
    )
    assert datetime.fromisoformat(current["uploaded_at"]) == old_created
    assert datetime.fromisoformat(incoming["uploaded_at"]) == new_created
    assert listed[str(old)]["replace"] is None

    delete_pdf_file(alice, database, _decide(store), _pdf_id(db, old))
    response = api.get("/api/v1/upload-items", api.alice_token)
    after = _by_id(response.json())
    assert after[str(new)]["replace"]["current"] is None
    assert after[str(new)]["replace"]["incoming"]["filename"] == "new-version.pdf"
    assert "bob-version" not in response.text


def test_after_seven_days_an_expired_replace_leaves_the_default_list_but_its_batch_shows_it(
    db: TestDatabase, database: Database, store: FakeObjectStore, api: Api
) -> None:
    # PR 2 轉來，照真的時間：等確認取代滿 7 天時，那一批也已經建立超過 7 天。保留期過了之後項目有了
    # 結果；到期 7 天內預設清單照樣列它（Kevin 2026-12-21 決定；函式名稱是改之前取的，准改表只准改
    # 斷言）；兩邊讀到的都是 `expired`、上一個狀態 `replace_confirm`；舊的那一份還開得到。
    _paper, old, new = _old_and_new(database, store, api.alice)
    _age_batch(db, new, 7 + 2 / 1440)
    _purge(database, store, later=timedelta(days=7, minutes=1))

    default = api.items(api.alice_token)
    (listed,) = api.items(api.alice_token, _batch_of(db, new))["items"]
    opened = api.get(f"/api/v1/pdf-files/{_pdf_id(db, old)}/content", api.alice_token)

    assert _by_id(default)[str(new)] == listed
    assert str(old) in _ids(default)
    assert (listed["id"], listed["status"], listed["prior_status"]) == (
        str(new),
        "expired",
        "replace_confirm",
    )
    assert listed["replace"] is None
    assert opened.status_code == 200
    assert opened.content.startswith(b"%PDF-1.7")


def test_the_list_is_capped_at_the_newest_200_with_the_total(
    db: TestDatabase, database: Database, api: Api
) -> None:
    alice = api.alice
    made: list[list[uuid.UUID]] = []
    for count in (5, 200):
        with database.transaction() as connection:
            batch = create_upload_batch(
                connection, owner_id=alice.member_id, declared=False, share_out_of_scope=False
            )
            ids = []
            for _ in range(count):
                item = create_upload_item(
                    connection,
                    item_id=uuid.uuid7(),
                    batch_id=batch.id,
                    owner_id=alice.member_id,
                    sha256="d" * 64,
                    size_bytes=10,
                    original_filename="many.pdf",
                )
                ids.append(item.id)
        made.append(ids)
    _age_batch(db, made[0][0], 1)

    body = api.items(api.alice_token)
    older = api.items(api.alice_token, _batch_of(db, made[0][0]))

    assert _ids(body) == [str(item) for item in made[1]]
    assert body["total"] == 205
    assert _ids(older) == [str(item) for item in made[0]]
    assert older["total"] == 5


def test_bob_sees_an_empty_list_and_alices_batch_is_the_same_404_as_a_missing_one(
    db: TestDatabase, database: Database, store: FakeObjectStore, api: Api
) -> None:
    item = _to_manual(database, store, api.alice, declared=True)
    alices_batch = _batch_of(db, item)

    assert api.items(api.bob_token) == {"items": [], "total": 0}
    others = api.get("/api/v1/upload-items", api.bob_token, {"batch_id": str(alices_batch)})
    missing = api.get("/api/v1/upload-items", api.bob_token, {"batch_id": str(uuid.uuid7())})
    malformed = api.get("/api/v1/upload-items", api.bob_token, {"batch_id": "not-a-uuid"})

    assert others.json() == NOT_FOUND
    assert _shape(others) == _shape(missing) == _shape(malformed)
    assert _ids(api.items(api.alice_token, alices_batch)) == [str(item)]
    assert api.items(api.bob_token) == {"items": [], "total": 0}


def test_an_empty_own_batch_lists_nothing(database: Database, api: Api) -> None:
    with database.transaction() as connection:
        batch = create_upload_batch(
            connection, owner_id=api.alice.member_id, declared=True, share_out_of_scope=False
        )

    assert api.items(api.alice_token, batch.id) == {"items": [], "total": 0}
    assert api.items(api.alice_token) == {"items": [], "total": 0}


def test_an_undeclared_item_still_shows_its_filename_to_its_owner(
    database: Database, store: FakeObjectStore, api: Api
) -> None:
    item = _named(database, store, api.alice, filename="undeclared-name.pdf", declared=False)

    (listed,) = api.items(api.alice_token)["items"]

    assert (listed["id"], listed["declared"], listed["filename"]) == (
        str(item),
        False,
        "undeclared-name.pdf",
    )


LOG_FILENAME = "log-canary-filename.pdf"
LOG_TITLE = "Log Canary Study Of Lab Bookkeeping"
LOG_DOI = "10.1/log-canary-doi"


def test_listing_logs_no_filename_title_or_doi(
    database: Database, store: FakeObjectStore, api: Api
) -> None:
    # 一項對到的（論文標題、DOI 都可辨認）、一項等確認的（讀出的標題一樣，候選是那一篇）；清單照樣
    # 回檔名與論文標題，但日誌裡三樣都沒有。
    _tracked(database, LOG_DOI, title=LOG_TITLE)
    matched = _named(
        database, store, api.alice, filename=LOG_FILENAME, doi=LOG_DOI, title=LOG_TITLE
    )
    assert _match(database, _setup(store, FakeLookup()), matched) is MatchOutcome.MATCHED
    asking = _named(
        database, store, api.alice, filename=LOG_FILENAME, title=LOG_TITLE, sha="b" * 64
    )
    assert _match(database, _setup(store, FakeLookup()), asking) is MatchOutcome.NEEDS_CONFIRM

    with capture_logs() as logs:
        body = api.items(api.alice_token)

    listed = _by_id(body)
    assert listed[str(matched)]["filename"] == LOG_FILENAME
    assert listed[str(matched)]["paper"]["title"] == LOG_TITLE
    assert listed[str(asking)]["candidate"]["title"] == LOG_TITLE
    written = json.dumps(logs, default=str)
    assert LOG_FILENAME not in written
    assert LOG_TITLE not in written
    assert LOG_DOI not in written


# --- 已用空間 -----------------------------------------------------------------------------------


def test_storage_follows_the_quota_check_through_upload_replace_delete_and_over_quota(
    db: TestDatabase, database: Database, store: FakeObjectStore, api: Api
) -> None:
    alice, bob = api.alice, api.bob
    limit = CONFIG.quota_bytes

    def check(expected: int) -> None:
        assert api.storage(api.alice_token) == {"used_bytes": expected, "limit_bytes": limit}
        assert _counted(database, alice) == expected
        assert api.storage(api.bob_token) == {"used_bytes": 0, "limit_bytes": limit}

    check(0)
    _paper, _old, new = _old_and_new(database, store, alice, old_size=1000, new_size=2000)
    check(1000)  # 新的那一份等確認取代，不算
    assert confirm_upload_replace(alice, database, _decide(store), new).status is (
        UploadStatus.MATCHED
    )
    check(2000)
    delete_pdf_file(alice, database, _decide(store), _pdf_id(db, new))
    check(0)
    # 超過配額：從低於上限開始（配額流程做得出來的用量）。新的一份經 API 收檔，粗檢查（含寬限）過得
    # 了；收下時還沒算；辨認後加上它會超過上限，成為 over_quota、不算進去。已用的始終不超過上限。
    content = make_pdf(["A small test paper about storage"])
    base = limit - len(content) + 1
    counted_item(database, alice, size_bytes=base)
    check(base)
    over = api.upload(api.alice_token, content, "over-quota.pdf")
    check(base)
    _tracked(database, "10.1/reads-over")
    assert change_upload_item_status(SystemViewer(), database, over, S.IDENTIFYING)
    with database.transaction() as connection:
        assert update_upload_item_reading(
            connection, over, doi="10.1/reads-over", title=TITLE, page_count=1
        )
    assert _match(database, _setup(store, FakeLookup()), over) is MatchOutcome.OVER_QUOTA
    check(base)
    assert api.storage(api.alice_token)["used_bytes"] <= limit
    # 乙自己傳了，甲的不變。
    _tracked(database, "10.1/reads-bob")
    _matched(database, store, bob, "10.1/reads-bob", size=700)
    assert api.storage(api.bob_token) == {"used_bytes": 700, "limit_bytes": limit}
    assert api.storage(api.alice_token)["used_bytes"] == base


def test_storage_is_the_quota_function_for_every_status(
    db: TestDatabase, database: Database, store: FakeObjectStore, api: Api
) -> None:
    # 每一種會影響配額的情形各一份（大小各是 2 的次方，總和看得出算了哪幾份）：還沒刪的 PDF、
    # needs_manual、mismatch_confirm、failed 算；received、identifying、needs_confirm、
    # lookup_deferred、等確認取代的新一份、已經放掉的（over_quota、declined）、刪掉的 PDF、沒勾
    # 聲明的不算。每加一份，端點的數字、手算的答案、`count_upload_quota` 三個一樣。
    alice = api.alice
    expected = 0

    def check() -> None:
        assert api.storage(api.alice_token)["used_bytes"] == expected
        assert _counted(database, alice) == expected

    check()
    _tracked(database, "10.1/quota-pdf")
    _matched(database, store, alice, "10.1/quota-pdf", size=1, sha="1" * 64)
    expected += 1
    check()
    for status, size in ((S.NEEDS_MANUAL, 2), (S.MISMATCH_CONFIRM, 4), (S.FAILED, 8)):
        _walked(database, alice, (S.IDENTIFYING, status), size=size)
        expected += size
        check()
    for path, size in (
        ((), 16),
        ((S.IDENTIFYING,), 32),
        ((S.IDENTIFYING, S.NEEDS_CONFIRM), 64),
        ((S.IDENTIFYING, S.LOOKUP_DEFERRED), 128),
        ((S.IDENTIFYING, S.OVER_QUOTA), 1024),
        ((S.IDENTIFYING, S.NEEDS_MANUAL, S.DECLINED), 2048),
    ):
        _walked(database, alice, path, size=size)
        check()
    _old_and_new(database, store, alice, old_size=256, new_size=512, doi="10.1/quota-replace")
    expected += 256  # 原本的那一份算，等確認取代的新一份不算
    check()
    _tracked(database, "10.1/quota-gone")
    gone = _matched(database, store, alice, "10.1/quota-gone", size=4096, sha="4" * 64)
    expected += 4096
    check()
    delete_pdf_file(alice, database, _decide(store), _pdf_id(db, gone))
    expected -= 4096
    check()
    _walked(database, alice, (S.IDENTIFYING, S.NEEDS_MANUAL), size=8192, declared=False)
    check()
    assert expected == 1 + 2 + 4 + 8 + 256


def test_storage_refuses_an_old_tab_of_another_member(api: Api) -> None:
    # 換人的舊分頁：登入的是乙、分頁還記得甲 → 409，什麼都不讀；格式不對 400；沒登入 401。
    alice_tab = {EXPECTED_MEMBER_HEADER: str(api.alice.member_id)}
    for path in ("/api/v1/me/storage", "/api/v1/upload-items"):
        changed = api.get(path, api.bob_token, headers=alice_tab)
        malformed = api.get(path, api.bob_token, headers={EXPECTED_MEMBER_HEADER: "x"})
        anonymous = api.get(path, None)

        assert (changed.status_code, changed.json()["code"]) == (409, "member_changed"), path
        assert (malformed.status_code, malformed.json()["code"]) == (
            400,
            "expected_member_invalid",
        ), path
        assert anonymous.status_code == 401, path
    own = api.get("/api/v1/me/storage", api.alice_token, headers=alice_tab)
    assert own.status_code == 200


# --- 文獻庫篩選 -----------------------------------------------------------------------------------


def _library_scene(
    db: TestDatabase, database: Database, store: FakeObjectStore, api: Api
) -> dict[str, uuid.UUID]:
    """甲的文獻庫七篇（加入方式, 有沒有甲的 PDF, 在不在追蹤範圍）：

    - added_then_pdf：在論文頁加入（manual），之後才傳 PDF → (manual, 有, 在)
    - uploaded：上傳加入 → (upload, 有, 在)
    - entry：沒勾聲明的手填書目 → (shared_list, 沒有, 不在)，是手填書目（沒勾聲明的上傳記成
      shared_list，ADR-0013「分享」那一節）
    - entry_pdf：勾了聲明的手填書目 → (upload, 有, 不在)，是手填書目
    - shared：從分享清單加入 → (shared_list, 沒有, 在)；乙對這一篇有 PDF
    - shared_out：從分享清單加入、不在追蹤範圍 → (shared_list, 沒有, 不在)
    - added：在論文頁加入 → (manual, 沒有, 在)
    """
    alice, bob = api.alice, api.bob
    scene: dict[str, uuid.UUID] = {}
    scene["added_then_pdf"] = _tracked(database, "10.1/lib-added-then-pdf")
    assert add_library_item(alice, database, scene["added_then_pdf"]) is not None
    _matched(database, store, alice, "10.1/lib-added-then-pdf", sha="1" * 64)
    scene["uploaded"] = _tracked(database, "10.1/lib-uploaded")
    _matched(database, store, alice, "10.1/lib-uploaded", sha="2" * 64)
    for name, declared in (("entry", False), ("entry_pdf", True)):
        item = _to_manual(database, store, alice, declared=declared)
        saved = save_upload_manual_entry(alice, database, _decide(store), item, MANUAL)
        assert saved.status is UploadStatus.MATCHED
        scene[name] = _row(db, item)["paper"]
    scene["shared"] = _tracked(database, "10.1/lib-shared")
    scene["shared_out"] = create_hidden_paper(database, doi="10.9/lib-shared-out")
    _share(database, alice, scene["shared"], scene["shared_out"])
    _matched(database, store, bob, "10.1/lib-shared", sha="3" * 64)
    scene["added"] = _tracked(database, "10.1/lib-added")
    assert add_library_item(alice, database, scene["added"]) is not None
    # 設定場景自己的前提（不是被測的東西）：哪幾篇在追蹤範圍。
    in_scope = {
        name
        for name, paper in scene.items()
        if app_sql(db, "SELECT in_scope FROM paper WHERE id = %s", paper) == [(True,)]
    }
    assert in_scope == {"added_then_pdf", "uploaded", "shared", "added"}
    return scene


# （added_via, has_my_pdf, out_of_scope）→ 手寫的答案。
FILTER_ANSWERS: dict[tuple[str | None, bool, bool], set[str]] = {
    (None, False, False): {
        "added_then_pdf",
        "uploaded",
        "entry",
        "entry_pdf",
        "shared",
        "shared_out",
        "added",
    },
    (None, True, False): {"added_then_pdf", "uploaded", "entry_pdf"},
    (None, False, True): {"entry", "entry_pdf", "shared_out"},
    (None, True, True): {"entry_pdf"},
    ("upload", False, False): {"uploaded", "entry_pdf"},
    ("upload", True, False): {"uploaded", "entry_pdf"},
    ("upload", False, True): {"entry_pdf"},
    ("upload", True, True): {"entry_pdf"},
    ("shared_list", False, False): {"entry", "shared", "shared_out"},
    ("shared_list", True, False): set(),
    ("shared_list", False, True): {"entry", "shared_out"},
    ("shared_list", True, True): set(),
    ("manual", False, False): {"added_then_pdf", "added"},
    ("manual", True, False): {"added_then_pdf"},
    ("manual", False, True): set(),
    ("manual", True, True): set(),
}


def _filter_id(key: tuple[str | None, bool, bool]) -> str:
    added_via, has_pdf, out_of_scope = key
    return f"{added_via or 'any'}-pdf_{has_pdf}-out_{out_of_scope}"


@pytest.mark.parametrize("key", list(FILTER_ANSWERS), ids=_filter_id)
def test_each_library_filter_combination_matches_the_hand_written_answer(
    db: TestDatabase,
    database: Database,
    store: FakeObjectStore,
    api: Api,
    key: tuple[str | None, bool, bool],
) -> None:
    scene = _library_scene(db, database, store, api)
    names = {str(paper): name for name, paper in scene.items()}
    added_via, has_pdf, out_of_scope = key
    params = {"has_my_pdf": str(has_pdf).lower(), "out_of_scope": str(out_of_scope).lower()}
    if added_via is not None:
        params["added_via"] = added_via

    body = api.library(api.alice_token, params)

    assert {names[row["paper"]["id"]] for row in body["items"]} == FILTER_ANSWERS[key]
    assert body["total"] == len(FILTER_ANSWERS[key])
    assert body["next_cursor"] is None


def test_bob_sees_only_his_own_paper_with_my_pdf(
    db: TestDatabase, database: Database, store: FakeObjectStore, api: Api
) -> None:
    # 乙看自己的文獻庫只有自己傳的那一篇，「有我的 PDF」看不到甲的。
    scene = _library_scene(db, database, store, api)

    bobs = api.library(api.bob_token, {"has_my_pdf": "true"})

    assert [row["paper"]["id"] for row in bobs["items"]] == [str(scene["shared"])]
    assert bobs["total"] == 1


def test_a_paper_added_first_and_given_a_pdf_later_is_not_upload_but_has_my_pdf(
    db: TestDatabase, database: Database, store: FakeObjectStore, api: Api
) -> None:
    scene = _library_scene(db, database, store, api)
    target = str(scene["added_then_pdf"])

    uploads = api.library(api.alice_token, {"added_via": "upload"})
    with_pdf = api.library(api.alice_token, {"has_my_pdf": "true"})

    assert target not in {row["paper"]["id"] for row in uploads["items"]}
    (row,) = [row for row in with_pdf["items"] if row["paper"]["id"] == target]
    assert (row["added_via"], row["has_my_pdf"], row["is_manual_entry"]) == ("manual", True, False)


def test_a_deleted_pdf_is_not_my_pdf_even_with_a_replacement_waiting(
    db: TestDatabase, database: Database, store: FakeObjectStore, api: Api
) -> None:
    # 三篇都是上傳加入的：replaced 有一份等確認取代、原本的被刪了；gone 的 PDF 被刪了；kept 還在。
    # 「有我的 PDF」只看還沒刪的 pdf_file：等確認的那一份、加入方式都不算。
    alice = api.alice
    replaced, old, _new = _old_and_new(database, store, alice, doi="10.1/lib-replaced")
    gone = _tracked(database, "10.1/lib-gone")
    gone_item = _matched(database, store, alice, "10.1/lib-gone", sha="5" * 64)
    kept = _tracked(database, "10.1/lib-kept")
    _matched(database, store, alice, "10.1/lib-kept", sha="6" * 64)
    for item in (old, gone_item):
        delete_pdf_file(alice, database, _decide(store), _pdf_id(db, item))

    plain = api.library(api.alice_token)
    with_pdf = api.library(api.alice_token, {"has_my_pdf": "true"})

    flags = {row["paper"]["id"]: (row["added_via"], row["has_my_pdf"]) for row in plain["items"]}
    assert flags == {
        str(replaced): ("upload", False),
        str(gone): ("upload", False),
        str(kept): ("upload", True),
    }
    assert [row["paper"]["id"] for row in with_pdf["items"]] == [str(kept)]
    assert with_pdf["total"] == 1
    assert with_pdf["items"][0]["has_my_pdf"] is True


def test_one_has_my_pdf_request_reads_my_pdfs_once(
    db: TestDatabase,
    database: Database,
    store: FakeObjectStore,
    api: Api,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # 第二輪修正 Y2：帶「有我的 PDF」的一次請求只讀一次 PDF（全部的，不限這一頁），篩選、總數與每一
    # 列的旗標都用那一份；沒帶篩選時也只讀一次（只讀這一頁的幾篇）。改回在每一列那一步再讀一次會紅。
    scene = _library_scene(db, database, store, api)
    calls: list[Sequence[uuid.UUID] | None] = []

    def counted(*args: Any, **kwargs: Any) -> Any:
        calls.append(kwargs["paper_ids"])
        return list_live_pdf_files(*args, **kwargs)

    monkeypatch.setattr(library_service, "list_live_pdf_files", counted)

    with_pdf = api.library(api.alice_token, {"has_my_pdf": "true"})

    assert calls == [None]
    assert with_pdf["total"] == 3
    assert {row["paper"]["id"] for row in with_pdf["items"]} == {
        str(scene[name]) for name in ("added_then_pdf", "uploaded", "entry_pdf")
    }
    assert {row["has_my_pdf"] for row in with_pdf["items"]} == {True}
    calls.clear()

    plain = api.library(api.alice_token)

    assert len(calls) == 1
    assert sorted(map(str, calls[0] or ())) == sorted(row["paper"]["id"] for row in plain["items"])


def test_a_filtered_library_pages_through_with_the_cursor(database: Database, api: Api) -> None:
    # 分享清單加入的比一頁多三篇，中間夾著三篇自己加入的：帶篩選翻頁，不重複、不漏，兩頁的總數都是
    # 篩選之後的。
    alice = api.alice
    shared = [_tracked(database, f"10.1/lib-page-{n}") for n in range(LIBRARY_PAGE_SIZE + 3)]
    manual = [_tracked(database, f"10.1/lib-page-m{n}") for n in range(3)]
    for index, paper in enumerate(shared):
        _share(database, alice, paper)
        if index % 20 == 0:
            assert add_library_item(alice, database, manual[index // 20]) is not None
    wanted = {"added_via": "shared_list"}

    first = api.library(api.alice_token, wanted)
    second = api.library(api.alice_token, {**wanted, "cursor": first["next_cursor"]})

    assert len(first["items"]) == LIBRARY_PAGE_SIZE
    assert first["next_cursor"] is not None
    assert len(second["items"]) == 3
    assert second["next_cursor"] is None
    assert first["total"] == second["total"] == LIBRARY_PAGE_SIZE + 3
    listed = [row["paper"]["id"] for row in [*first["items"], *second["items"]]]
    assert sorted(listed) == sorted(str(paper) for paper in shared)
    assert {row["added_via"] for row in [*first["items"], *second["items"]]} == {"shared_list"}


def test_upload_with_my_pdf_pages_through_with_the_cursor(
    db: TestDatabase, database: Database, store: FakeObjectStore, api: Api
) -> None:
    # 第二輪修正 Y5：加入方式＋有我的 PDF 一起帶著翻頁。上傳加入、PDF 還在的比一頁多三篇；中間夾著
    # 先自己加入才傳 PDF 的（manual）與上傳加入但 PDF 刪了的（upload、沒有 PDF），兩種都不列。
    alice = api.alice
    wanted_papers: list[uuid.UUID] = []
    others: list[uuid.UUID] = []
    for n in range(LIBRARY_PAGE_SIZE + 3):
        doi = f"10.1/lib-pdf-page-{n}"
        wanted_papers.append(_tracked(database, doi))
        _matched(database, store, alice, doi, sha=f"{n:064x}")
        if n % 25 == 0:
            later = _tracked(database, f"10.1/lib-pdf-page-later-{n}")
            assert add_library_item(alice, database, later) is not None
            _matched(database, store, alice, f"10.1/lib-pdf-page-later-{n}", sha=f"{n + 500:064x}")
            gone = _tracked(database, f"10.1/lib-pdf-page-gone-{n}")
            gone_item = _matched(
                database, store, alice, f"10.1/lib-pdf-page-gone-{n}", sha=f"{n + 900:064x}"
            )
            delete_pdf_file(alice, database, _decide(store), _pdf_id(db, gone_item))
            others += [later, gone]
    wanted = {"added_via": "upload", "has_my_pdf": "true"}

    first = api.library(api.alice_token, wanted)
    second = api.library(api.alice_token, {**wanted, "cursor": first["next_cursor"]})

    assert len(first["items"]) == LIBRARY_PAGE_SIZE
    assert first["next_cursor"] is not None
    assert len(second["items"]) == 3
    assert second["next_cursor"] is None
    assert first["total"] == second["total"] == LIBRARY_PAGE_SIZE + 3
    rows = [*first["items"], *second["items"]]
    assert sorted(row["paper"]["id"] for row in rows) == sorted(map(str, wanted_papers))
    assert {(row["added_via"], row["has_my_pdf"]) for row in rows} == {("upload", True)}
    assert api.library(api.alice_token)["total"] == LIBRARY_PAGE_SIZE + 3 + len(others)


def test_without_parameters_the_library_is_what_it_was_plus_the_two_flags(
    db: TestDatabase, database: Database, store: FakeObjectStore, api: Api
) -> None:
    scene = _library_scene(db, database, store, api)
    names = {str(paper): name for name, paper in scene.items()}

    plain = api.library(api.alice_token)
    defaults = api.library(api.alice_token, {"has_my_pdf": "false", "out_of_scope": "false"})

    assert plain == defaults
    assert plain["total"] == 7
    assert [names[row["paper"]["id"]] for row in plain["items"]] == [
        "added",
        "shared_out",
        "shared",
        "entry_pdf",
        "entry",
        "uploaded",
        "added_then_pdf",
    ]
    added_at = [row["added_at"] for row in plain["items"]]
    assert added_at == sorted(added_at, reverse=True)
    flags = {
        names[row["paper"]["id"]]: (row["added_via"], row["has_my_pdf"], row["is_manual_entry"])
        for row in plain["items"]
    }
    assert flags == {
        "added_then_pdf": ("manual", True, False),
        "uploaded": ("upload", True, False),
        "entry": ("shared_list", False, True),
        "entry_pdf": ("upload", True, True),
        "shared": ("shared_list", False, False),
        "shared_out": ("shared_list", False, False),
        "added": ("manual", False, False),
    }
    assert set(plain["items"][0]) == {
        "paper",
        "added_via",
        "added_at",
        "has_my_pdf",
        "is_manual_entry",
        "venue_name",
    }


def test_a_bad_added_via_is_422(api: Api) -> None:
    response = api.get("/api/v1/library", api.alice_token, {"added_via": "shared"})

    assert (response.status_code, response.json()["code"]) == (422, "request_invalid")


# --- 論文頁 -------------------------------------------------------------------------------------


def test_the_paper_page_shows_my_pdf_and_my_manual_entry_only_to_me(
    db: TestDatabase, database: Database, store: FakeObjectStore, api: Api
) -> None:
    scene = _library_scene(db, database, store, api)
    uploaded = scene["uploaded"]
    pdf_rows = app_sql(
        db,
        "SELECT id, original_filename, uploaded_at FROM pdf_file"
        " WHERE paper_id = %s AND owner_id = %s",
        uploaded,
        api.alice.member_id,
    )
    ((pdf_id, filename, uploaded_at),) = pdf_rows

    mine = api.get(f"/api/v1/papers/{uploaded}", api.alice_token).json()
    entry = api.get(f"/api/v1/papers/{scene['entry_pdf']}", api.alice_token).json()
    entry_without_pdf = api.get(f"/api/v1/papers/{scene['entry']}", api.alice_token).json()
    plain = api.get(f"/api/v1/papers/{scene['added']}", api.alice_token).json()
    bobs_view = api.get(f"/api/v1/papers/{uploaded}", api.bob_token).json()
    bob_on_entry = api.get(f"/api/v1/papers/{scene['entry_pdf']}", api.bob_token)
    bob_on_missing = api.get(f"/api/v1/papers/{uuid.uuid7()}", api.bob_token)

    (my_pdf,) = mine["my_pdfs"]
    assert datetime.fromisoformat(my_pdf.pop("uploaded_at")) == uploaded_at
    assert my_pdf == {"id": str(pdf_id), "filename": filename}
    assert (mine["is_my_manual_entry"], mine["manual_entry"]) == (False, None)
    assert len(entry["my_pdfs"]) == 1
    assert entry["is_my_manual_entry"] is True
    assert entry["manual_entry"] == {"venue": MANUAL.venue, "doi": MANUAL.doi}
    assert (
        entry_without_pdf["my_pdfs"],
        entry_without_pdf["is_my_manual_entry"],
        entry_without_pdf["manual_entry"],
    ) == ([], True, {"venue": MANUAL.venue, "doi": MANUAL.doi})
    assert (plain["my_pdfs"], plain["is_my_manual_entry"], plain["manual_entry"]) == (
        [],
        False,
        None,
    )
    assert (bobs_view["my_pdfs"], bobs_view["is_my_manual_entry"]) == ([], False)
    assert bobs_view["manual_entry"] is None
    # 乙打甲的手填書目：和不存在的論文同一個 404，回應裡沒有它的任何文字。
    assert _shape(bob_on_entry) == _shape(bob_on_missing)
    assert bob_on_entry.json() == NOT_FOUND
    for text in (MANUAL.title, MANUAL.venue, MANUAL.doi):
        assert text is not None
        assert text not in bob_on_entry.text

    delete_pdf_file(api.alice, database, _decide(store), uuid.UUID(str(pdf_id)))
    after = api.get(f"/api/v1/papers/{uploaded}", api.alice_token).json()
    assert after["my_pdfs"] == []


def test_two_members_pdfs_on_the_same_paper_each_see_only_their_own(
    database: Database, store: FakeObjectStore, api: Api
) -> None:
    doi = "10.1/reads-both"
    paper = _tracked(database, doi)
    for member, filename, sha in (
        (api.alice, "alice-own-copy.pdf", "7" * 64),
        (api.bob, "bob-own-copy.pdf", "8" * 64),
    ):
        item = _named(database, store, member, filename=filename, doi=doi, sha=sha)
        assert _match(database, _setup(store, FakeLookup()), item) is MatchOutcome.MATCHED

    alices = api.get(f"/api/v1/papers/{paper}", api.alice_token)
    bobs = api.get(f"/api/v1/papers/{paper}", api.bob_token)

    assert [pdf["filename"] for pdf in alices.json()["my_pdfs"]] == ["alice-own-copy.pdf"]
    assert [pdf["filename"] for pdf in bobs.json()["my_pdfs"]] == ["bob-own-copy.pdf"]
    assert "bob-own-copy" not in alices.text
    assert "alice-own-copy" not in bobs.text


def test_a_manual_entry_without_venue_or_doi_still_has_the_manual_entry_object(
    db: TestDatabase, database: Database, store: FakeObjectStore, api: Api
) -> None:
    alice = api.alice
    item = _to_manual(database, store, alice, declared=False)
    bare = ManualEntry(
        title="Bare Manual Entry Without A Venue",
        authors=("Tester, Two",),
        year=2023,
        venue=None,
        doi=None,
    )
    assert save_upload_manual_entry(alice, database, _decide(store), item, bare).status is (
        UploadStatus.MATCHED
    )
    paper = _row(db, item)["paper"]

    page = api.get(f"/api/v1/papers/{paper}", api.alice_token).json()

    assert (page["my_pdfs"], page["is_my_manual_entry"], page["manual_entry"]) == (
        [],
        True,
        {"venue": None, "doi": None},
    )


def test_bobs_pdf_shows_on_his_page_of_the_shared_paper_not_on_alices(
    db: TestDatabase, database: Database, store: FakeObjectStore, api: Api
) -> None:
    scene = _library_scene(db, database, store, api)

    alices = api.get(f"/api/v1/papers/{scene['shared']}", api.alice_token).json()
    bobs = api.get(f"/api/v1/papers/{scene['shared']}", api.bob_token).json()

    assert alices["my_pdfs"] == []
    assert len(bobs["my_pdfs"]) == 1
    assert bobs["my_pdfs"][0]["filename"] == f"{CANARY_FILENAME}.pdf"
