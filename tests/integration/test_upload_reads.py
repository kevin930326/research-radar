"""畫面要讀的端點對真的 PostgreSQL（ADR-0013「2026-12-19 補：畫面要讀的端點」）：兩位成員經開發環境
的假登入拿到真的 session，路由用正式的 `install_api_routes`（上傳路由是真的 services、假的物件
儲存）。

- 上傳項目清單：還沒有結果的不管哪一批都列，結果出來的只列 7 天內建立的批次；批次時間、批次內順序
  （舊到新）；最多 200 項，超過時是最新的 200 項、`total` 是全部；`batch_id` 只列那一批，別人的、
  不存在、不是 UUID 同一個 404；乙看甲的清單是空的。論文只帶現在看得到的：對到的、候選、論文頁上傳
  的目標各自帶；刪掉的手填書目是 null，回應裡沒有它的標題、出處、DOI（PR 3 轉來）。取代確認帶原本的
  與新的兩份（檔名、頁數、上傳時間、大小），原本的被刪了是 null。7 天沒確認之後是 `expired`、上一個
  狀態 `replace_confirm`，舊的那一份還開得到（PR 2 轉來）。檔名不進日誌。
- 已用空間：上傳、等確認取代（不算）、確認取代、刪 PDF、超過配額之後，每一步都和配額檢查讀的
  `count_upload_quota().counted` 同一個數字；乙的用量不影響甲。
- 文獻庫篩選：加入方式（不給、upload、shared_list、manual）×有我的 PDF×不在追蹤範圍，16 種組合各
  手寫答案；不帶參數和帶預設值完全一樣；先在論文頁加入、之後才傳 PDF 的那一篇不在 upload、在有我的
  PDF；每一列的 `has_my_pdf`、`is_manual_entry`；別人的 PDF 不算。
- 論文頁：我的 PDF（ID、檔名、上傳時間）、自己的手填書目的出處與 DOI；別人看同一篇沒有這些；刪了
  PDF 就空了。

論文、檔名、標題都是測試自己編的；PDF 只用測試自己組的位元組。
"""

import json
import uuid
from datetime import UTC, datetime, timedelta
from functools import partial
from typing import Any

import pytest
from fastapi.testclient import TestClient
from httpx2 import Response
from structlog.testing import capture_logs

from radar.adapters.fake import FakeObjectStore
from radar.adapters.fake.login import pick_member_identity
from radar.domain.auth_settings import AuthSettings, Environment
from radar.domain.library import AddedVia
from radar.domain.paper_page import journal_key_for
from radar.domain.uploads import UploadStatus
from radar.domain.viewer import MemberViewer, SystemViewer
from radar.entrypoints.api.app import REQUEST_ID_HEADER, create_app
from radar.entrypoints.api.auth import SESSION_COOKIE, build_auth_routes
from radar.entrypoints.api.main import install_api_routes
from radar.entrypoints.api.uploads import build_upload_routes
from radar.repo.db import Database
from radar.repo.library import create_library_item
from radar.repo.uploads import count_upload_quota, create_upload_batch, create_upload_item
from radar.services.library import add_library_item, delete_manual_entry
from radar.services.members import allow_member
from radar.services.uploads import (
    MatchOutcome,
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
from tests.integration.upload_support import CONFIG, app_sql, counted_item
from tests.llm_support import (
    create_hidden_paper,
    library_routes,
    paper_list_routes,
    paper_page_setup,
    paper_routes,
)

DEV_ORIGIN = "http://localhost:8000"
NOW = datetime(2026, 12, 19, 9, 0, tzinfo=UTC)
CANARY_FILENAME = "canary-filename-5c1e"
NOT_FOUND = {"type": "about:blank", "title": "Not Found", "status": 404, "code": "not_found"}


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

    def get(self, path: str, token: str, params: dict[str, str] | None = None) -> Response:
        self.client.cookies.clear()
        headers = {"Cookie": f"{SESSION_COOKIE}={token}", "Origin": DEV_ORIGIN}
        return self.client.get(path, headers=headers, params=params)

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


# --- 上傳項目清單 -------------------------------------------------------------------------------


def test_the_list_keeps_pending_items_of_old_batches_and_everything_of_recent_ones(
    db: TestDatabase, database: Database, store: FakeObjectStore, api: Api
) -> None:
    alice = api.alice
    paper = _tracked(database, "10.1/reads-window")
    old_done = _matched(database, store, alice, "10.1/reads-window")
    old_pending = _to_manual(database, store, alice, declared=True)
    six_days = _to_manual(database, store, alice, declared=False)
    today = _to_confirm(database, store, alice, declared=False)
    _age_batch(db, old_done, 8)
    _age_batch(db, old_pending, 7.5)
    _age_batch(db, six_days, 6.9)

    body = api.items(api.alice_token)

    assert [item["id"] for item in body["items"]] == [str(old_pending), str(six_days), str(today)]
    assert body["total"] == 3
    first = body["items"][0]
    assert first == {
        "id": str(old_pending),
        "batch_id": str(_batch_of(db, old_pending)),
        "filename": f"{CANARY_FILENAME}.pdf",
        "status": "needs_manual",
        "prior_status": "identifying",
        "manual_reason": first["manual_reason"],
        "declared": True,
        "size_bytes": 1000,
        "page_count": 3,
        "created_at": first["created_at"],
        "paper": None,
        "candidate": None,
        "target_paper": None,
        "replace": None,
    }
    assert first["manual_reason"] is not None
    # 已經對到、但批次超過 7 天的不列；那一批用 batch_id 還是讀得到。
    old_batch = api.items(api.alice_token, _batch_of(db, old_done))
    assert [item["id"] for item in old_batch["items"]] == [str(old_done)]
    assert old_batch["items"][0]["paper"]["id"] == str(paper)


def test_a_matched_item_shows_the_paper_and_a_needs_confirm_item_its_candidate(
    database: Database, store: FakeObjectStore, api: Api
) -> None:
    alice = api.alice
    paper = _tracked(database, "10.1/reads-paper", title=TITLE)
    matched = _matched(database, store, alice, "10.1/reads-paper")
    asking = _to_confirm(database, store, alice, declared=False, title=TITLE)

    listed = {item["id"]: item for item in api.items(api.alice_token)["items"]}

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
    alice = api.alice
    paper, old, new = _old_and_new(database, store, alice, old_size=1000, new_size=2000)

    listed = {item["id"]: item for item in api.items(api.alice_token)["items"]}

    replacing = listed[str(new)]
    assert replacing["status"] == "replace_confirm"
    assert replacing["paper"]["id"] == str(paper)
    current, incoming = replacing["replace"]["current"], replacing["replace"]["incoming"]
    assert (current["filename"], current["page_count"], current["size_bytes"]) == (
        f"{CANARY_FILENAME}.pdf",
        3,
        1000,
    )
    assert (incoming["filename"], incoming["page_count"], incoming["size_bytes"]) == (
        f"{CANARY_FILENAME}.pdf",
        3,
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
    after = {item["id"]: item for item in api.items(api.alice_token)["items"]}
    assert after[str(new)]["replace"]["current"] is None
    assert after[str(new)]["replace"]["incoming"]["size_bytes"] == 2000


def test_seven_days_without_confirming_lists_expired_and_the_old_pdf_still_opens(
    db: TestDatabase, database: Database, store: FakeObjectStore, api: Api
) -> None:
    # PR 2 轉來：保留期過了，清單上那一項是 expired、上一個狀態 replace_confirm；舊的還開得到。
    _paper, old, new = _old_and_new(database, store, api.alice)
    _purge(database, store, later=timedelta(days=7, minutes=1))

    listed = {item["id"]: item for item in api.items(api.alice_token)["items"]}
    opened = api.get(f"/api/v1/pdf-files/{_pdf_id(db, old)}/content", api.alice_token)

    assert (listed[str(new)]["status"], listed[str(new)]["prior_status"]) == (
        "expired",
        "replace_confirm",
    )
    assert listed[str(new)]["replace"] is None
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

    assert [item["id"] for item in body["items"]] == [str(item) for item in made[1]]
    assert body["total"] == 205
    assert [item["id"] for item in older["items"]] == [str(item) for item in made[0]]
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
    assert [entry["id"] for entry in api.items(api.alice_token, alices_batch)["items"]] == [
        str(item)
    ]
    assert api.items(api.bob_token) == {"items": [], "total": 0}


def test_an_empty_own_batch_lists_nothing(database: Database, api: Api) -> None:
    with database.transaction() as connection:
        batch = create_upload_batch(
            connection, owner_id=api.alice.member_id, declared=True, share_out_of_scope=False
        )

    assert api.items(api.alice_token, batch.id) == {"items": [], "total": 0}
    assert api.items(api.alice_token) == {"items": [], "total": 0}


def test_listing_does_not_log_the_filename(
    database: Database, store: FakeObjectStore, api: Api
) -> None:
    _tracked(database, "10.1/reads-log")
    _matched(database, store, api.alice, "10.1/reads-log")
    _to_manual(database, store, api.alice, declared=True)

    with capture_logs() as logs:
        body = api.items(api.alice_token)

    assert body["items"][0]["filename"] == f"{CANARY_FILENAME}.pdf"
    assert CANARY_FILENAME not in json.dumps(logs, default=str)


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
    counted_item(database, alice, size_bytes=limit + CONFIG.grace_bytes - 10)
    check(limit + CONFIG.grace_bytes - 10)
    _tracked(database, "10.1/reads-over")
    over = _item(database, store, alice, declared=True, doi="10.1/reads-over", size=1000)
    assert _match(database, _setup(store, FakeLookup()), over) is MatchOutcome.OVER_QUOTA
    check(limit + CONFIG.grace_bytes - 10)
    assert api.storage(api.alice_token)["used_bytes"] > limit
    # 乙自己傳了，甲的不變。
    _tracked(database, "10.1/reads-bob")
    _matched(database, store, bob, "10.1/reads-bob", size=700)
    assert api.storage(api.bob_token) == {"used_bytes": 700, "limit_bytes": limit}
    assert api.storage(api.alice_token)["used_bytes"] == limit + CONFIG.grace_bytes - 10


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
    with database.transaction() as connection:
        for name in ("shared", "shared_out"):
            assert create_library_item(
                connection,
                SystemViewer(),
                owner_id=alice.member_id,
                paper_id=scene[name],
                added_via=AddedVia.SHARED_LIST,
            )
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


def test_every_library_filter_combination_matches_the_hand_written_answer(
    db: TestDatabase, database: Database, store: FakeObjectStore, api: Api
) -> None:
    scene = _library_scene(db, database, store, api)
    names = {str(paper): name for name, paper in scene.items()}

    for (added_via, has_pdf, out_of_scope), answer in FILTER_ANSWERS.items():
        params = {"has_my_pdf": str(has_pdf).lower(), "out_of_scope": str(out_of_scope).lower()}
        if added_via is not None:
            params["added_via"] = added_via
        body = api.library(api.alice_token, params)
        got = {names[row["paper"]["id"]] for row in body["items"]}
        assert got == answer, (added_via, has_pdf, out_of_scope)
        assert body["total"] == len(answer), (added_via, has_pdf, out_of_scope)
        assert body["next_cursor"] is None
    # 乙看自己的文獻庫只有自己傳的那一篇，任何篩選都看不到甲的。
    bobs = api.library(api.bob_token, {"has_my_pdf": "true"})
    assert [row["paper"]["id"] for row in bobs["items"]] == [str(scene["shared"])]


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
    }


def test_a_bad_added_via_is_422(api: Api) -> None:
    response = api.get("/api/v1/library", api.alice_token, {"added_via": "shared"})

    assert response.status_code == 422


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
    plain = api.get(f"/api/v1/papers/{scene['added']}", api.alice_token).json()
    bobs_view = api.get(f"/api/v1/papers/{uploaded}", api.bob_token).json()
    bob_on_entry = api.get(f"/api/v1/papers/{scene['entry_pdf']}", api.bob_token)

    (my_pdf,) = mine["my_pdfs"]
    assert my_pdf == {
        "id": str(pdf_id),
        "filename": filename,
        "uploaded_at": my_pdf["uploaded_at"],
    }
    assert datetime.fromisoformat(my_pdf["uploaded_at"]) == uploaded_at
    assert (mine["is_my_manual_entry"], mine["manual_entry"]) == (False, None)
    assert len(entry["my_pdfs"]) == 1
    assert entry["is_my_manual_entry"] is True
    assert entry["manual_entry"] == {"venue": MANUAL.venue, "doi": MANUAL.doi}
    assert (plain["my_pdfs"], plain["is_my_manual_entry"], plain["manual_entry"]) == (
        [],
        False,
        None,
    )
    assert (bobs_view["my_pdfs"], bobs_view["is_my_manual_entry"]) == ([], False)
    assert bobs_view["manual_entry"] is None
    assert bob_on_entry.status_code == 404

    delete_pdf_file(api.alice, database, _decide(store), uuid.UUID(str(pdf_id)))
    after = api.get(f"/api/v1/papers/{uploaded}", api.alice_token).json()
    assert after["my_pdfs"] == []


def test_bobs_pdf_shows_on_his_page_of_the_shared_paper_not_on_alices(
    db: TestDatabase, database: Database, store: FakeObjectStore, api: Api
) -> None:
    scene = _library_scene(db, database, store, api)

    alices = api.get(f"/api/v1/papers/{scene['shared']}", api.alice_token).json()
    bobs = api.get(f"/api/v1/papers/{scene['shared']}", api.bob_token).json()

    assert alices["my_pdfs"] == []
    assert len(bobs["my_pdfs"]) == 1
    assert bobs["my_pdfs"][0]["filename"] == f"{CANARY_FILENAME}.pdf"
