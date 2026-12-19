"""開啟與刪除自己的 PDF、刪除手填書目、移出的兩個新檢查（Story 6.7、ADR-0013「開啟 PDF」「2026-12-19
補：開啟與刪除」、AD-26）對真的 PostgreSQL、假的物件儲存：

- 開啟：擁有者拿到整份內容與整組固定的標頭（中文檔名不亂碼）；一邊讀一邊送（只用 `open_stream`、
  不用 `get`，一段一段給）。沒登入轉到登入頁、`next` 是這個網址。不是擁有者、已刪除、不存在、壞
  ID、紀錄還在但物件不見了：同一個轉址，狀態碼、標頭、本文都一樣；除了「物件不見了」（只會是自己的
  紀錄）都不碰物件儲存。檔名不進日誌。帶無效的 session 一樣轉到登入頁；不帶 `Origin` 的一般導覽開得
  到；物件儲存連不上回 500（不是「找不到」、拿不到內容）。50 MiB 經過真的服務函式，記憶體只多幾段。
- 刪 PDF：標成已刪除、整列複製到 `deleted_record`、稽核（不帶檔名），交易完成後放掉物件；已用空間
  立刻少掉；論文留在文獻庫、加入方式不變；再按一次回同一個、不多寫。別人的、不存在、壞 ID 同一個
  404。每個寫入點之後當掉整個退回、重做只刪一次；放掉出錯回應照常、再按一次補放；物件在刪除的交易
  提交之後才放。
- 同時：兩個刪除排隊（看 `pg_locks` 證明第二個在等配額鎖）、刪除與移出（移出不等、被拒）、刪除與
  確認取代（兩種先後都只動一次）。刪手填書目要等論文的鎖。
- 移出：有自己還沒刪的 PDF、手填書目各回固定的錯、什麼都不改；兩種都符合先回「有 PDF」；等確認中的
  上傳項目、已刪的 PDF、別人的 PDF 都不算。
- 刪手填書目：文獻庫那一筆與論文列都複製到 `deleted_record`、移出文獻庫、稽核；之後自己也看不到、
  加不回、復原不回來，等確認取代的那一份也不能把它加回來（還在文獻庫的手填書目照常換）；有 PDF
  拒絕；別人的（含有 PDF 的）、不是手填書目（含私人匯入、有自己 PDF 的）、已刪過、不存在同一個
  404；每個寫入點之後當掉整個退回；兩個同時刪只刪一次。

論文、檔名、標題都是測試自己編的；PDF 只用測試自己組的位元組。
"""

import threading
import time
import tracemalloc
import uuid
from collections.abc import Callable
from dataclasses import replace
from typing import Any
from urllib.parse import quote

import anyio
import pytest
from fastapi.testclient import TestClient
from httpx2 import Response
from structlog.testing import capture_logs

from radar.adapters.fake import FakeObjectStore
from radar.adapters.object_store import S3ObjectStore
from radar.domain.storage_keys import ObjectNotFoundError, OpenedObject
from radar.domain.uploads import UploadStatus
from radar.domain.viewer import MemberViewer, SystemViewer
from radar.entrypoints.api.app import REQUEST_ID_HEADER, create_app
from radar.entrypoints.api.auth import SESSION_COOKIE
from radar.entrypoints.api.library import install_library_routes
from radar.entrypoints.api.uploads import (
    build_upload_routes,
    install_upload_routes,
    upload_routes_unavailable,
)
from radar.entrypoints.api.web import security_headers
from radar.repo.db import Database
from radar.repo.papers import get_paper
from radar.repo.uploads import (
    count_upload_quota,
    create_upload_batch,
    create_upload_item,
    update_upload_item_reading,
    update_upload_item_stored,
)
from radar.services import library as library_service
from radar.services.library import (
    LibraryItemHasPdfError,
    LibraryItemIsManualEntryError,
    ManualEntryHasPdfError,
    add_library_item,
    delete_manual_entry,
    remove_library_item,
    restore_library_item,
)
from radar.services.uploads import (
    PdfFileNotFoundError,
    UploadPaperUnavailableError,
    change_upload_item_status,
    confirm_upload_replace,
    delete_pdf_file,
    find_upload_candidate,
    open_pdf_file,
    save_upload_manual_entry,
)
from tests.database import APP_ROLE, TestDatabase, migrate
from tests.integration.test_upload_decide import (
    JOURNALS,
    MANUAL,
    _api_member,
    _crash_after,
    _decide,
    _to_confirm,
    _to_manual,
    _while_holding_the_quota_lock,
)
from tests.integration.test_upload_match import (
    FakeLookup,
    _found,
    _item,
    _library,
    _match,
    _parsed,
    _pdf_files,
    _row,
    _setup,
    _tracked,
)
from tests.integration.test_upload_target import target_item
from tests.integration.upload_support import CONFIG, app_sql, new_member, stored_key
from tests.llm_support import library_routes
from tests.unit.test_api_auth import GOOD_TOKEN, ORIGIN, FakeAuth
from tests.unit.test_pdf_open_memory import LIMIT_BYTES, MIB, SIZE, _GeneratedClient, _get

DOI = "10.1/open-delete"
FILENAME = "canary-filename-6f7a.pdf"
CHINESE = "論文 草稿（最終版）.pdf"
CONTENT = b"%PDF-1.7 " + bytes(range(256)) * 1024  # 約 256 KiB，比一段（64 KiB）大


@pytest.fixture
def db(fresh_database: TestDatabase) -> TestDatabase:
    migrate(fresh_database)
    return fresh_database


@pytest.fixture
def database(db: TestDatabase) -> Database:
    return Database(db.app_url, connect_timeout=5, pool_size=6)


@pytest.fixture
def alice(db: TestDatabase) -> MemberViewer:
    """`FakeAuth` 登入的那一位（API 測試用的是她）。"""
    return _api_member(db)


@pytest.fixture
def bob(db: TestDatabase) -> MemberViewer:
    return new_member(db, "測試乙")


class _NoWholeReads(FakeObjectStore):
    """`get` 不准用（會整份讀進記憶體）；開啟只能走 `open_stream`。"""

    def get(self, key: str) -> bytes:
        raise AssertionError("開啟 PDF 不准整份讀進記憶體")

    def open_stream(self, key: str) -> OpenedObject:
        # 不管在不在都記下來：「有沒有碰物件儲存」看的是有沒有來開，不是開不開得到。
        self.opens.append(key)
        if key not in self.objects:
            raise ObjectNotFoundError(key)
        data = self.objects[key]

        def chunks() -> Any:
            for start in range(0, len(data), 64 * 1024):
                yield data[start : start + 64 * 1024]

        return OpenedObject(size=len(data), chunks=chunks(), close=lambda: self.closes.append(key))


def _own_pdf(
    db: TestDatabase,
    database: Database,
    store: FakeObjectStore,
    owner: MemberViewer,
    *,
    doi: str = DOI,
    filename: str = FILENAME,
    content: bytes = CONTENT,
    sha: str = "a" * 64,
) -> tuple[uuid.UUID, uuid.UUID, uuid.UUID]:
    """（論文, 項目, `pdf_file`）：勾了聲明的一份走真的對論文變成這一篇的 PDF（加入文獻庫）。"""
    paper = _paper_id(db, doi) or _tracked(database, doi)
    item_id = uuid.uuid7()
    with database.transaction() as connection:
        made = create_upload_batch(
            connection, owner_id=owner.member_id, declared=True, share_out_of_scope=False
        )
        create_upload_item(
            connection,
            item_id=item_id,
            batch_id=made.id,
            owner_id=owner.member_id,
            sha256=sha,
            size_bytes=len(content),
            original_filename=filename,
        )
        assert update_upload_item_stored(connection, item_id)
    store.put(stored_key(owner, item_id), content, content_type="application/pdf")
    assert change_upload_item_status(SystemViewer(), database, item_id, UploadStatus.IDENTIFYING)
    with database.transaction() as connection:
        assert update_upload_item_reading(connection, item_id, doi=doi, title=None, page_count=3)
    assert _match(database, _setup(store, FakeLookup()), item_id).value == "matched"
    return paper, item_id, _pdf_id(db, item_id)


def _paper_id(db: TestDatabase, doi: str) -> uuid.UUID | None:
    rows = app_sql(
        db,
        "SELECT paper_id FROM external_id WHERE scheme = 'doi' AND value_norm = %s",
        doi,
    )
    return rows[0][0] if rows else None


def _pdf_id(db: TestDatabase, object_id: uuid.UUID) -> uuid.UUID:
    ((pdf_id,),) = app_sql(db, "SELECT id FROM pdf_file WHERE object_id = %s", object_id)
    return uuid.UUID(str(pdf_id))


def _deleted_at(db: TestDatabase, pdf_id: uuid.UUID) -> Any:
    ((value,),) = app_sql(db, "SELECT deleted_at FROM pdf_file WHERE id = %s", pdf_id)
    return value


def _audit(db: TestDatabase) -> list[tuple[Any, ...]]:
    return app_sql(
        db,
        "SELECT action, actor_member_id, target_type, target_id, detail FROM audit_event"
        " WHERE action NOT IN ('share_upload_paper') ORDER BY created_at, id",
    )


def _archives(db: TestDatabase) -> list[tuple[Any, ...]]:
    return app_sql(
        db,
        "SELECT source_table, source_id, owner_id, deleted_by_member_id FROM deleted_record"
        " ORDER BY deleted_at, id",
    )


def _snapshot(db: TestDatabase) -> tuple[list[tuple[Any, ...]], ...]:
    """刪 PDF、刪手填書目、移出會改到的每一張表（拒絕、當掉之後要和之前一模一樣）。"""
    return (
        app_sql(db, "SELECT * FROM pdf_file ORDER BY id"),
        app_sql(db, "SELECT * FROM library_item ORDER BY id"),
        app_sql(db, "SELECT * FROM paper ORDER BY id"),
        app_sql(db, "SELECT id, source_table, source_id FROM deleted_record ORDER BY id"),
        app_sql(db, "SELECT action, target_id FROM audit_event ORDER BY id"),
        app_sql(db, "SELECT * FROM upload_item ORDER BY id"),
    )


def _counted(database: Database, owner: MemberViewer) -> int:
    with database.transaction() as connection:
        return count_upload_quota(SystemViewer(), connection, owner_id=owner.member_id).counted


def _client(database: Database, store: FakeObjectStore, *, configured: bool = True) -> TestClient:
    """真的上傳與文獻庫路由（真的 services、真的 PostgreSQL、假的物件儲存），`FakeAuth` 登入。"""
    app = create_app(readiness_check=lambda: True)
    auth = FakeAuth().routes()
    routes = build_upload_routes(database, _decide(store)) if configured else None
    install_upload_routes(app, routes or upload_routes_unavailable(), auth)
    install_library_routes(app, library_routes(database), auth)
    return TestClient(app, base_url=ORIGIN, raise_server_exceptions=False)


def _send(client: TestClient, method: str, path: str, *, logged_in: bool = True) -> Response:
    client.cookies.clear()
    headers = {"Origin": ORIGIN}
    if logged_in:
        headers["Cookie"] = f"{SESSION_COOKIE}={GOOD_TOKEN}"
    return client.request(method, path, headers=headers, follow_redirects=False)


def _shape(response: Response) -> tuple[int, bytes, dict[str, str]]:
    """（狀態碼, 本文, 標頭）；請求 ID 每次都不同，不比。"""
    headers = {
        name: value
        for name, value in response.headers.items()
        if name.lower() != REQUEST_ID_HEADER.lower()
    }
    return response.status_code, response.content, headers


def _content(pdf_file_id: object) -> str:
    return f"/api/v1/pdf-files/{pdf_file_id}/content"


# --- 開啟 ---------------------------------------------------------------------------------------


def test_the_owner_opens_the_whole_pdf_with_the_fixed_headers(
    db: TestDatabase, database: Database, alice: MemberViewer
) -> None:
    store = _NoWholeReads()
    _paper, item, pdf_id = _own_pdf(db, database, store, alice)

    response = _send(_client(database, store), "GET", _content(pdf_id))

    assert response.status_code == 200
    assert response.content == CONTENT
    assert store.opens == [stored_key(alice, item)]
    assert store.closes == [stored_key(alice, item)]
    assert response.headers["content-type"] == "application/pdf"
    assert response.headers["content-disposition"] == (
        f"inline; filename=\"{FILENAME}\"; filename*=UTF-8''{FILENAME}"
    )
    assert response.headers["x-content-type-options"] == "nosniff"
    assert response.headers["cache-control"] == "private, no-store"
    assert response.headers["content-length"] == str(len(CONTENT))
    assert "accept-ranges" not in response.headers
    # 全站的其他安全標頭照樣有（這個回應沒有自己的那幾個）。
    for name, value in security_headers().items():
        assert response.headers[name] == value


def test_a_chinese_filename_is_not_garbled(
    db: TestDatabase, database: Database, alice: MemberViewer
) -> None:
    store = _NoWholeReads()
    _paper, _item_id, pdf_id = _own_pdf(db, database, store, alice, filename=CHINESE)

    response = _send(_client(database, store), "GET", _content(pdf_id))

    assert response.status_code == 200
    assert response.headers["content-disposition"] == (
        f"inline; filename=\"document.pdf\"; filename*=UTF-8''{quote(CHINESE, safe='')}"
    )


def test_opening_streams_piece_by_piece_without_reading_it_whole(
    db: TestDatabase, database: Database, alice: MemberViewer
) -> None:
    # 服務層回的內容是還沒讀的產生器：打開時只送一個請求，交出幾段才讀幾段。
    store = _NoWholeReads()
    _paper, _item_id, pdf_id = _own_pdf(db, database, store, alice)
    setup = _decide(store)

    opened = open_pdf_file(alice, database, setup, pdf_id)

    assert opened is not None
    assert opened.filename == FILENAME
    assert opened.size == len(CONTENT)
    first = next(opened.chunks)
    assert len(first) == 64 * 1024
    rest = b"".join(opened.chunks)
    assert first + rest == CONTENT


def test_opening_a_50_mib_pdf_through_the_service_stays_far_below_the_whole_file(
    db: TestDatabase, database: Database, alice: MemberViewer
) -> None:
    # 和 `tests/unit/test_pdf_open_memory.py` 同一個量法，但經過真的服務函式
    # （`services/uploads.open_pdf_file` 查 55432 的測試資料庫）與真的路由組裝：服務層要是整份
    # 讀進來，這一條也會紅。物件儲存是真的 S3 adapter，回應本文一段一段現做。
    store = FakeObjectStore()
    _paper, _item_id, pdf_id = _own_pdf(db, database, store, alice)
    generated = _GeneratedClient(SIZE)
    s3_store = S3ObjectStore(generated, "radar-test", attempts=1)
    setup = replace(_decide(store), object_store=lambda: s3_store)
    app = create_app(readiness_check=lambda: True)
    install_upload_routes(app, build_upload_routes(database, setup), FakeAuth().routes())

    tracemalloc.start()
    try:
        before, _ = tracemalloc.get_traced_memory()
        tracemalloc.reset_peak()
        status, headers, received, _largest = anyio.run(_get, app, _content(pdf_id))
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()

    assert status == 200
    assert headers[b"content-length"] == str(SIZE).encode()
    assert received == SIZE
    assert generated.body.closed
    extra = peak - before
    print(f"經過服務函式開啟 {SIZE / MIB:.1f} MiB：Python 配置的峰值多了 {extra / MIB:.2f} MiB")
    assert extra < LIMIT_BYTES, f"峰值多了 {extra / MIB:.1f} MiB：像是整份讀進記憶體了"


def test_four_kinds_of_not_found_look_exactly_the_same(
    db: TestDatabase, database: Database, alice: MemberViewer, bob: MemberViewer
) -> None:
    store = _NoWholeReads()
    _paper, _bobs_item, bobs = _own_pdf(db, database, store, bob, filename="bob-secret.pdf")
    _paper, _first, deleted = _own_pdf(db, database, store, alice, doi="10.1/deleted")
    assert delete_pdf_file(alice, database, _decide(store), deleted).deleted_at is not None
    _paper, gone_item, gone = _own_pdf(db, database, store, alice, doi="10.1/gone")
    store.objects.pop(stored_key(alice, gone_item))
    client = _client(database, store)
    store.opens.clear()

    with capture_logs() as logs:
        others = _shape(_send(client, "GET", _content(bobs)))
        shapes = {
            "deleted": _shape(_send(client, "GET", _content(deleted))),
            "missing": _shape(_send(client, "GET", _content(uuid.uuid7()))),
            "bad_id": _shape(_send(client, "GET", _content("not-a-uuid"))),
        }
        opens_before_gone = list(store.opens)
        shapes["object_gone"] = _shape(_send(client, "GET", _content(gone)))

    assert others[0] == 303
    assert others[1] == b""
    assert others[2]["location"] == "/pdf-not-found"
    assert others[2]["cache-control"] == "no-store"
    assert "content-disposition" not in others[2]
    for name, shape in shapes.items():
        assert shape == others, name
    # 別人的、已刪除、不存在、壞 ID 都不碰物件儲存；只有自己的紀錄才會去開（物件不見了）。
    assert opens_before_gone == []
    assert "bob-secret" not in repr(logs)


def test_not_logged_in_goes_to_the_login_page_and_comes_back(
    db: TestDatabase, database: Database, alice: MemberViewer
) -> None:
    store = _NoWholeReads()
    _paper, _item_id, pdf_id = _own_pdf(db, database, store, alice)
    client = _client(database, store)

    response = _send(client, "GET", _content(pdf_id), logged_in=False)
    client.cookies.clear()
    expired = client.get(
        _content(pdf_id),
        headers={"Cookie": f"{SESSION_COOKIE}=test-expired-session"},
        follow_redirects=False,
    )
    bad_id = _send(client, "GET", _content("not-a-uuid"), logged_in=False)

    assert response.status_code == 303
    assert response.content == b""
    assert response.headers["location"] == (f"/login?next={quote(_content(pdf_id), safe='')}")
    assert response.headers["cache-control"] == "no-store"
    # 帶了無效（或過期）的 session 和沒帶一樣；ID 不是 UUID 只轉到登入頁、不帶 `next`。
    assert _shape(expired) == _shape(response)
    assert (bad_id.status_code, bad_id.headers["location"]) == (303, "/login")
    assert store.opens == []


def test_opening_without_an_origin_header_works_like_a_plain_navigation(
    db: TestDatabase, database: Database, alice: MemberViewer
) -> None:
    # 新分頁的一般導覽通常不送 `Origin`；GET 不檢查它（不改任何東西）。
    store = _NoWholeReads()
    _paper, _item_id, pdf_id = _own_pdf(db, database, store, alice)
    client = _client(database, store)
    client.cookies.clear()

    response = client.get(
        _content(pdf_id),
        headers={"Cookie": f"{SESSION_COOKIE}={GOOD_TOKEN}"},
        follow_redirects=False,
    )

    assert response.status_code == 200
    assert response.content == CONTENT


class _StoreDown(_NoWholeReads):
    """物件儲存連不上（不是「沒有這個鍵」）。"""

    def open_stream(self, key: str) -> OpenedObject:
        self.opens.append(key)
        raise ConnectionError("物件儲存連不上")


def test_when_the_object_store_cannot_be_reached_opening_is_an_error_not_a_redirect(
    db: TestDatabase, database: Database, alice: MemberViewer
) -> None:
    # 連不上不能被當成「找不到」（會誤導成「可能已經刪了」），也拿不到任何內容；日誌沒有檔名。
    store = _StoreDown()
    _paper, item, pdf_id = _own_pdf(db, database, store, alice)
    client = _client(database, store)

    with capture_logs() as logs:
        response = _send(client, "GET", _content(pdf_id))

    assert response.status_code == 500
    assert response.headers["content-type"] == "application/problem+json"
    assert response.json()["code"] == "internal_error"
    assert "location" not in response.headers
    assert "content-disposition" not in response.headers
    assert b"%PDF-" not in response.content
    assert store.opens == [stored_key(alice, item)]
    assert logs
    assert "canary-filename" not in repr(logs)


def test_opening_when_uploads_are_not_configured(
    db: TestDatabase, database: Database, alice: MemberViewer
) -> None:
    client = _client(database, FakeObjectStore(), configured=False)
    pdf_id = uuid.uuid7()

    assert _send(client, "GET", _content(pdf_id), logged_in=False).status_code == 303
    response = _send(client, "GET", _content(pdf_id))
    assert response.status_code == 503
    assert response.json()["code"] == "upload_not_configured"


def test_filenames_never_reach_the_logs(
    db: TestDatabase, database: Database, alice: MemberViewer
) -> None:
    store = _NoWholeReads()
    _paper, gone_item, gone = _own_pdf(db, database, store, alice, doi="10.1/gone")
    store.objects.pop(stored_key(alice, gone_item))
    _paper, _item_id, pdf_id = _own_pdf(db, database, store, alice)
    client = _client(database, store)

    with capture_logs() as logs:
        assert _send(client, "GET", _content(pdf_id)).status_code == 200
        assert _send(client, "GET", _content(gone)).status_code == 303
        assert _send(client, "DELETE", f"/api/v1/pdf-files/{pdf_id}").status_code == 200

    assert logs
    assert "canary-filename" not in repr(logs)


# --- 刪 PDF -------------------------------------------------------------------------------------


def test_deleting_my_pdf_marks_it_copies_it_audits_and_releases_the_object(
    db: TestDatabase, database: Database, alice: MemberViewer
) -> None:
    store = FakeObjectStore()
    paper, item, pdf_id = _own_pdf(db, database, store, alice)
    library_before = _library(db, alice)
    assert library_before == [(paper, "upload", item)]
    assert _counted(database, alice) == len(CONTENT)

    response = _send(_client(database, store), "DELETE", f"/api/v1/pdf-files/{pdf_id}")

    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    body = response.json()
    assert body.keys() == {"id", "paper_id", "deleted_at"}
    assert (body["id"], body["paper_id"]) == (str(pdf_id), str(paper))
    assert _deleted_at(db, pdf_id) is not None
    assert _archives(db) == [("pdf_file", pdf_id, alice.member_id, alice.member_id)]
    ((content,),) = app_sql(db, "SELECT content FROM deleted_record")
    assert content["id"] == str(pdf_id)
    assert content["original_filename"] == FILENAME
    audit = _audit(db)
    assert [row[:4] for row in audit if row[0] == "delete_pdf_file"] == [
        ("delete_pdf_file", alice.member_id, "pdf_file", pdf_id)
    ]
    assert "canary-filename" not in repr(audit)
    assert stored_key(alice, item) not in store.objects
    assert store.deletes == [stored_key(alice, item)]
    # 已用的空間立刻少掉；論文仍在我的文獻庫，加入方式不變。
    assert _counted(database, alice) == 0
    assert _library(db, alice) == library_before
    assert _pdf_files(db, alice) == []


def test_deleting_twice_answers_the_same_and_writes_nothing_more(
    db: TestDatabase, database: Database, alice: MemberViewer
) -> None:
    store = FakeObjectStore()
    _paper, item, pdf_id = _own_pdf(db, database, store, alice)
    client = _client(database, store)

    first = _send(client, "DELETE", f"/api/v1/pdf-files/{pdf_id}")
    after_first = _snapshot(db)
    second = _send(client, "DELETE", f"/api/v1/pdf-files/{pdf_id}")

    assert first.status_code == second.status_code == 200
    assert first.json() == second.json()
    assert _snapshot(db) == after_first
    # 再放一次物件（已經不在不算錯）。
    assert store.deletes == [stored_key(alice, item), stored_key(alice, item)]


def test_others_missing_and_bad_ids_are_the_same_404_and_change_nothing(
    db: TestDatabase, database: Database, alice: MemberViewer, bob: MemberViewer
) -> None:
    store = FakeObjectStore()
    _paper, bobs_item, bobs = _own_pdf(db, database, store, bob)
    client = _client(database, store)
    before = _snapshot(db)

    shapes = {
        name: _shape(_send(client, "DELETE", f"/api/v1/pdf-files/{target}"))
        for name, target in (("others", bobs), ("missing", uuid.uuid7()), ("bad", "nope"))
    }

    assert shapes["others"][0] == 404
    assert shapes["missing"] == shapes["others"]
    assert shapes["bad"] == shapes["others"]
    assert _snapshot(db) == before
    assert stored_key(bob, bobs_item) in store.objects
    with pytest.raises(PdfFileNotFoundError):
        delete_pdf_file(alice, database, _decide(store), bobs)


def test_a_deleted_pdf_does_not_open_any_more(
    db: TestDatabase, database: Database, alice: MemberViewer
) -> None:
    # 放掉物件那一步失敗、物件還在：已刪除的紀錄一樣打不開（看紀錄，不看物件在不在）。
    store = _DeleteFailsOnce()
    _paper, item_id, pdf_id = _own_pdf(db, database, store, alice)
    client = _client(database, store)
    assert _send(client, "DELETE", f"/api/v1/pdf-files/{pdf_id}").status_code == 200
    assert stored_key(alice, item_id) in store.objects
    store.opens.clear()

    response = _send(client, "GET", _content(pdf_id))

    assert (response.status_code, response.headers["location"]) == (303, "/pdf-not-found")
    assert response.content == b""
    assert store.opens == []


@pytest.mark.parametrize(
    "step", ["create_deleted_record_copy", "update_pdf_file_deleted", "create_audit_event"]
)
def test_a_crash_after_each_write_rolls_back_and_a_rerun_deletes_once(
    db: TestDatabase,
    database: Database,
    alice: MemberViewer,
    monkeypatch: pytest.MonkeyPatch,
    step: str,
) -> None:
    store = FakeObjectStore()
    _paper, item, pdf_id = _own_pdf(db, database, store, alice)
    setup = _decide(store)
    before = _snapshot(db)
    with monkeypatch.context() as patched:
        _crash_after(patched, step)
        with pytest.raises(RuntimeError, match="當掉"):
            delete_pdf_file(alice, database, setup, pdf_id)
    assert _snapshot(db) == before
    assert stored_key(alice, item) in store.objects
    assert store.deletes == []

    assert delete_pdf_file(alice, database, setup, pdf_id).deleted_at is not None

    assert [row[0] for row in _archives(db)] == ["pdf_file"]
    assert [row[0] for row in _audit(db)].count("delete_pdf_file") == 1
    assert stored_key(alice, item) not in store.objects


class _DeleteFailsOnce(FakeObjectStore):
    """第一次 `delete` 丟錯（物件儲存暫時出錯），之後照常。"""

    def __init__(self) -> None:
        super().__init__()
        self.failed = False

    def delete(self, key: str) -> None:
        if not self.failed:
            self.failed = True
            raise ConnectionError("物件儲存暫時出錯")
        super().delete(key)


def test_a_failed_release_still_answers_and_the_next_click_releases(
    db: TestDatabase, database: Database, alice: MemberViewer
) -> None:
    store = _DeleteFailsOnce()
    _paper, item, pdf_id = _own_pdf(db, database, store, alice)
    client = _client(database, store)

    with capture_logs() as logs:
        first = _send(client, "DELETE", f"/api/v1/pdf-files/{pdf_id}")
    assert first.status_code == 200
    assert _deleted_at(db, pdf_id) is not None
    assert stored_key(alice, item) in store.objects
    assert [log["event"] for log in logs if log.get("log_level") == "warning"] == [
        "刪除 PDF：沒能放掉那一份，留給補刪"
    ]
    assert "canary-filename" not in repr(logs)

    second = _send(client, "DELETE", f"/api/v1/pdf-files/{pdf_id}")

    assert second.json() == first.json()
    assert stored_key(alice, item) not in store.objects
    assert [row[0] for row in _audit(db)].count("delete_pdf_file") == 1


def test_deleting_one_pdf_releases_only_its_own_object(
    db: TestDatabase, database: Database, alice: MemberViewer
) -> None:
    # 刪 PDF 只放自己那一份的物件；同一位成員的另一份 PDF（另一個物件）照樣在。
    # 「同一個物件還被另一筆紀錄要著」在刪 PDF 這條路上做不出來（決定紀錄「第一輪修正」V6）：
    # 物件編號就是來源上傳項目的 ID，`pdf_file.object_id` 唯一，來源項目在 `matched` 那一步就
    # 放掉了，而且放掉之後不能清空；所以刪掉這一列之後，沒有別的紀錄能要這個物件。
    store = FakeObjectStore()
    _p1, first_item, first = _own_pdf(db, database, store, alice, doi="10.1/one")
    _p2, second_item, _second = _own_pdf(db, database, store, alice, doi="10.1/two", sha="b" * 64)

    delete_pdf_file(alice, database, _decide(store), first)

    assert store.deletes == [stored_key(alice, first_item)]
    assert stored_key(alice, second_item) in store.objects


class _ChecksCommitted(FakeObjectStore):
    """刪物件的那一刻，從另一條連線看刪除的紀錄（已刪除、副本、稽核）是不是已經提交。"""

    def __init__(self, db: TestDatabase) -> None:
        super().__init__()
        self.db = db
        self.seen: list[tuple[Any, ...]] = []

    def delete(self, key: str) -> None:
        ((deleted, copies, audits),) = app_sql(
            self.db,
            "SELECT (SELECT count(*) FROM pdf_file WHERE deleted_at IS NOT NULL),"
            " (SELECT count(*) FROM deleted_record WHERE source_table = 'pdf_file'),"
            " (SELECT count(*) FROM audit_event WHERE action = 'delete_pdf_file')",
        )
        self.seen.append((deleted, copies, audits))
        super().delete(key)


def test_the_object_is_released_only_after_the_deletion_is_committed(
    db: TestDatabase, database: Database, alice: MemberViewer
) -> None:
    store = _ChecksCommitted(db)
    _paper, item, pdf_id = _own_pdf(db, database, store, alice)

    delete_pdf_file(alice, database, _decide(store), pdf_id)

    assert store.seen == [(1, 1, 1)]
    assert stored_key(alice, item) not in store.objects


# --- 同時發生 -----------------------------------------------------------------------------------


def test_two_deletes_at_once_queue_and_delete_once(
    db: TestDatabase, database: Database, alice: MemberViewer, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = FakeObjectStore()
    _paper, item, pdf_id = _own_pdf(db, database, store, alice)
    setup = _decide(store)
    results, errors, worker = _while_holding_the_quota_lock(
        monkeypatch,
        db,
        alice,
        "find_pdf_file_record",
        lambda: delete_pdf_file(alice, database, setup, pdf_id),
    )

    first = delete_pdf_file(alice, database, setup, pdf_id)
    worker.join(timeout=60)

    assert not worker.is_alive()
    assert errors == []
    assert results == [first]
    assert [row[0] for row in _archives(db)] == ["pdf_file"]
    assert [row[0] for row in _audit(db)].count("delete_pdf_file") == 1
    assert stored_key(alice, item) not in store.objects


def _while_deleting(
    monkeypatch: pytest.MonkeyPatch, action: Callable[[], object]
) -> tuple[list[object], list[BaseException]]:
    """刪 PDF 的交易拿著配額鎖、鎖住那一列 `pdf_file`、正要標成已刪除時，在另一條執行緒跑
    `action` 並等它做完：它要是被這邊的鎖卡住，等滿 30 秒就失敗（和既有的「不等待」測試同一個
    做法）。回（結果, 例外）。"""
    from radar.services import uploads as upload_service

    real = vars(upload_service)["update_pdf_file_deleted"]
    done: list[object] = []
    errors: list[BaseException] = []

    def hooked(*args: Any, **kwargs: Any) -> Any:
        if not done and not errors:

            def run() -> None:
                try:
                    done.append(action())
                except BaseException as exc:
                    errors.append(exc)

            worker = threading.Thread(target=run)
            worker.start()
            worker.join(timeout=30)
            assert not worker.is_alive(), "另一個請求被刪 PDF 拿著的鎖卡住"
        return real(*args, **kwargs)

    monkeypatch.setattr(upload_service, "update_pdf_file_deleted", hooked)
    return done, errors


def test_moving_out_while_the_pdf_is_being_deleted_does_not_wait_and_is_refused(
    db: TestDatabase, database: Database, alice: MemberViewer, monkeypatch: pytest.MonkeyPatch
) -> None:
    # 移出的新檢查不拿配額鎖、不鎖 `pdf_file`（INVENTORY B15）：刪除還沒完成，移出看到的是還沒刪的
    # PDF，馬上被拒、什麼都不改；刪除接著做完，論文仍在文獻庫。
    store = FakeObjectStore()
    paper, item, pdf_id = _own_pdf(db, database, store, alice)
    done, errors = _while_deleting(monkeypatch, lambda: remove_library_item(alice, database, paper))

    assert delete_pdf_file(alice, database, _decide(store), pdf_id).deleted_at is not None

    assert done == []
    assert [type(error) for error in errors] == [LibraryItemHasPdfError]
    assert _library(db, alice) == [(paper, "upload", item)]
    assert [row[0] for row in _archives(db)] == ["pdf_file"]


def test_deleting_while_a_replace_is_confirmed_waits_and_finds_it_already_replaced(
    db: TestDatabase, database: Database, alice: MemberViewer, monkeypatch: pytest.MonkeyPatch
) -> None:
    # 確認取代先拿到配額鎖（正要複製舊的那一份）：刪舊的那一份的請求排在配額鎖後面；取代做完時舊的
    # 已經標成已刪除，刪除回同一列、不多寫。
    store = FakeObjectStore()
    paper, old, old_pdf = _own_pdf(db, database, store, alice)
    new = _item(
        database, store, alice, declared=True, doi=DOI, sha="b" * 64, content=b"%PDF-1.7 new"
    )
    assert _match(database, _setup(store, FakeLookup()), new).value == "replace_confirm"
    setup = _decide(store)
    results, errors, worker = _while_holding_the_quota_lock(
        monkeypatch,
        db,
        alice,
        "find_pdf_file_record",
        lambda: delete_pdf_file(alice, database, setup, old_pdf),
    )

    decision = confirm_upload_replace(alice, database, setup, new)
    worker.join(timeout=60)

    assert not worker.is_alive()
    assert errors == []
    assert decision.status is UploadStatus.MATCHED
    assert len(results) == 1
    assert _pdf_files(db, alice) == [(paper, new)]
    actions = [row[0] for row in _audit(db)]
    assert actions.count("replace_pdf_file") == 1
    assert "delete_pdf_file" not in actions
    assert [row[0] for row in _archives(db)] == ["pdf_file"]
    assert stored_key(alice, old) not in store.objects
    assert stored_key(alice, new) in store.objects


def test_confirming_a_replace_while_the_pdf_is_deleted_waits_and_just_adds_the_new_one(
    db: TestDatabase, database: Database, alice: MemberViewer, monkeypatch: pytest.MonkeyPatch
) -> None:
    # 刪除先拿到配額鎖：確認取代排在後面；刪除做完時舊的已經沒了，確認取代照 `matched` 放上新的
    # （不再複製、不寫 `replace_pdf_file`）。
    store = FakeObjectStore()
    paper, old, old_pdf = _own_pdf(db, database, store, alice)
    new = _item(
        database, store, alice, declared=True, doi=DOI, sha="b" * 64, content=b"%PDF-1.7 new"
    )
    assert _match(database, _setup(store, FakeLookup()), new).value == "replace_confirm"
    setup = _decide(store)
    results, errors, worker = _while_holding_the_quota_lock(
        monkeypatch,
        db,
        alice,
        "update_pdf_file_deleted",
        lambda: confirm_upload_replace(alice, database, setup, new),
    )

    assert delete_pdf_file(alice, database, setup, old_pdf).deleted_at is not None
    worker.join(timeout=60)

    assert not worker.is_alive()
    assert errors == []
    assert [getattr(result, "status", None) for result in results] == [UploadStatus.MATCHED]
    assert _pdf_files(db, alice) == [(paper, new)]
    actions = [row[0] for row in _audit(db)]
    assert actions.count("delete_pdf_file") == 1
    assert "replace_pdf_file" not in actions
    assert stored_key(alice, old) not in store.objects
    assert _library(db, alice) == [(paper, "upload", old)]


# --- 移出的兩個新檢查 ---------------------------------------------------------------------------


def _manual_entry(
    db: TestDatabase,
    database: Database,
    store: FakeObjectStore,
    owner: MemberViewer,
    *,
    declared: bool,
) -> tuple[uuid.UUID, uuid.UUID]:
    """（論文, 項目）：真的「存手填書目」做出來的一筆（勾了聲明的同時有 PDF）。"""
    item = _to_manual(database, store, owner, declared=declared)
    decision = save_upload_manual_entry(owner, database, _decide(store), item, MANUAL)
    assert decision.status is UploadStatus.MATCHED
    paper = _row(db, item)["paper"]
    return paper, item


def test_moving_out_a_paper_with_my_pdf_is_refused_and_changes_nothing(
    db: TestDatabase, database: Database, alice: MemberViewer
) -> None:
    store = FakeObjectStore()
    paper, _item_id, _pdf = _own_pdf(db, database, store, alice)
    before = _snapshot(db)

    with pytest.raises(LibraryItemHasPdfError):
        remove_library_item(alice, database, paper)
    response = _send(_client(database, store), "DELETE", f"/api/v1/library/{paper}")

    assert response.status_code == 409
    assert response.json()["code"] == "library_item_has_pdf"
    assert response.headers["cache-control"] == "no-store"
    assert _snapshot(db) == before


def test_moving_out_my_manual_entry_is_refused_and_changes_nothing(
    db: TestDatabase, database: Database, alice: MemberViewer
) -> None:
    store = FakeObjectStore()
    paper, _item_id = _manual_entry(db, database, store, alice, declared=False)
    before = _snapshot(db)

    with pytest.raises(LibraryItemIsManualEntryError):
        remove_library_item(alice, database, paper)
    response = _send(_client(database, store), "DELETE", f"/api/v1/library/{paper}")

    assert (response.status_code, response.json()["code"]) == (409, "library_item_manual_entry")
    assert _snapshot(db) == before


def test_a_manual_entry_with_my_pdf_answers_the_pdf_reason_first(
    db: TestDatabase, database: Database, alice: MemberViewer
) -> None:
    store = FakeObjectStore()
    paper, _item_id = _manual_entry(db, database, store, alice, declared=True)
    assert _pdf_files(db, alice) != []

    response = _send(_client(database, store), "DELETE", f"/api/v1/library/{paper}")

    assert (response.status_code, response.json()["code"]) == (409, "library_item_has_pdf")


def test_pending_items_deleted_pdfs_and_others_pdfs_do_not_block_moving_out(
    db: TestDatabase, database: Database, alice: MemberViewer, bob: MemberViewer
) -> None:
    store = FakeObjectStore()
    # 等確認中的上傳項目（候選是這一篇）不算。
    pending_paper = _tracked(database, "10.1/candidate-for-confirm")
    assert add_library_item(alice, database, pending_paper) is not None
    pending = _to_confirm(database, store, alice, declared=True)
    # 已經刪掉的 PDF 不算。
    deleted_paper, _item_id, deleted = _own_pdf(db, database, store, alice, doi="10.1/was-mine")
    delete_pdf_file(alice, database, _decide(store), deleted)
    # 別人對同一篇的 PDF 不算。
    others_paper, _bobs_item, _bobs = _own_pdf(db, database, store, bob, doi="10.1/bobs")
    assert add_library_item(alice, database, others_paper) is not None

    # 移出的時候，那一項還在等確認、沒放掉，勾了聲明（物件還在）。候選不存進 `upload_item`（顯示時
    # 即時算），所以在另外兩篇都準備好之後、移出之前才看：候選還是這一篇（審查 W3）。
    candidate = find_upload_candidate(alice, database, CONFIG, pending, journal_names=JOURNALS)
    assert candidate is not None
    assert candidate.paper_id == pending_paper
    pending_row = _row(db, pending)
    assert (pending_row["status"], pending_row["released"]) == ("needs_confirm", None)
    assert stored_key(alice, pending) in store.objects

    for paper in (pending_paper, deleted_paper, others_paper):
        assert remove_library_item(alice, database, paper) is not None, paper

    assert _library(db, alice) == []


# --- 刪手填書目 ---------------------------------------------------------------------------------


def test_deleting_my_manual_entry_copies_removes_audits_and_hides_it(
    db: TestDatabase, database: Database, alice: MemberViewer
) -> None:
    store = FakeObjectStore()
    paper, item = _manual_entry(db, database, store, alice, declared=False)
    ((library_item_id,),) = app_sql(db, "SELECT id FROM library_item WHERE paper_id = %s", paper)

    response = _send(_client(database, store), "DELETE", f"/api/v1/manual-entries/{paper}")

    assert response.status_code == 200
    assert response.json() == {"paper_id": str(paper)}
    assert response.headers["cache-control"] == "no-store"
    assert _library(db, alice) == []
    assert _archives(db) == [
        ("library_item", library_item_id, alice.member_id, alice.member_id),
        ("paper", paper, alice.member_id, alice.member_id),
    ]
    ((copied,),) = app_sql(db, "SELECT content FROM deleted_record WHERE source_table = 'paper'")
    assert (copied["id"], copied["origin"], copied["title"]) == (str(paper), "manual", MANUAL.title)
    ((_action, actor, target_type, target_id, detail),) = [
        row for row in _audit(db) if row[0] == "delete_manual_entry"
    ]
    assert (actor, target_type, target_id) == (alice.member_id, "paper", paper)
    assert MANUAL.title not in repr(detail)
    # 之後自己也看不到、加不回、復原不回來（別人本來就看不到）。
    with database.transaction() as connection:
        assert get_paper(alice, connection, paper) is None
    assert add_library_item(alice, database, paper) is None
    assert restore_library_item(alice, database, paper) is None
    assert _library(db, alice) == []
    assert _row(db, item)["status"] == "matched"


def test_confirming_a_replace_after_deleting_the_manual_entry_does_not_bring_it_back(
    db: TestDatabase, database: Database, alice: MemberViewer
) -> None:
    # 審查 V1：手填書目有 PDF、論文頁又傳了一份新版（停在 `replace_confirm`）；先刪 PDF、再刪
    # 書目，之後按「確認取代」：照「那一篇不能用」拒絕（成員可以按「不換」），不建 `pdf_file`、
    # 不加回文獻庫。
    store = FakeObjectStore()
    paper, item = _manual_entry(db, database, store, alice, declared=True)
    new = target_item(database, store, alice, paper, doi=MANUAL.doi, sha="b" * 64)
    assert _match(database, _setup(store, FakeLookup()), new).value == "replace_confirm"
    setup = _decide(store)
    delete_pdf_file(alice, database, setup, _pdf_id(db, item))
    assert delete_manual_entry(alice, database, paper) == paper
    before = _snapshot(db)

    with pytest.raises(UploadPaperUnavailableError):
        confirm_upload_replace(alice, database, setup, new)
    response = _send(
        _client(database, store), "POST", f"/api/v1/upload-items/{new}/confirm-replace"
    )

    assert (response.status_code, response.json()["code"]) == (409, "upload_paper_unavailable")
    assert _snapshot(db) == before
    assert _row(db, new)["status"] == "replace_confirm"
    assert _library(db, alice) == []
    assert _pdf_files(db, alice) == []
    with database.transaction() as connection:
        assert get_paper(alice, connection, paper) is None
    assert stored_key(alice, new) in store.objects


def test_confirming_a_replace_of_a_manual_entry_still_in_the_library_replaces_it(
    db: TestDatabase, database: Database, alice: MemberViewer
) -> None:
    # 審查 W4：上一條的反方向。手填書目沒刪、還在文獻庫，有 PDF、論文頁又傳一份新版：確認取代照常換
    # （舊的標成已刪除、新的那份在、文獻庫不變）。
    store = FakeObjectStore()
    paper, item = _manual_entry(db, database, store, alice, declared=True)
    new = target_item(database, store, alice, paper, doi=MANUAL.doi, sha="b" * 64)
    assert _match(database, _setup(store, FakeLookup()), new).value == "replace_confirm"
    old_pdf = _pdf_id(db, item)
    library = _library(db, alice)
    assert [row[0] for row in library] == [paper]

    decision = confirm_upload_replace(alice, database, _decide(store), new)

    assert decision.status is UploadStatus.MATCHED
    assert _row(db, new)["status"] == "matched"
    assert _pdf_files(db, alice) == [(paper, new)]
    assert _deleted_at(db, old_pdf) is not None
    assert _library(db, alice) == library
    assert stored_key(alice, item) not in store.objects
    assert stored_key(alice, new) in store.objects


def test_deleting_a_manual_entry_with_my_pdf_is_refused_and_changes_nothing(
    db: TestDatabase, database: Database, alice: MemberViewer
) -> None:
    store = FakeObjectStore()
    paper, _item_id = _manual_entry(db, database, store, alice, declared=True)
    before = _snapshot(db)

    with pytest.raises(ManualEntryHasPdfError):
        delete_manual_entry(alice, database, paper)
    response = _send(_client(database, store), "DELETE", f"/api/v1/manual-entries/{paper}")

    assert (response.status_code, response.json()["code"]) == (409, "manual_entry_has_pdf")
    assert _snapshot(db) == before


def test_after_deleting_the_pdf_the_manual_entry_can_be_deleted(
    db: TestDatabase, database: Database, alice: MemberViewer
) -> None:
    store = FakeObjectStore()
    paper, item = _manual_entry(db, database, store, alice, declared=True)
    delete_pdf_file(alice, database, _decide(store), _pdf_id(db, item))

    assert delete_manual_entry(alice, database, paper) == paper
    assert _library(db, alice) == []


def test_others_not_manual_deleted_and_missing_entries_are_the_same_404(
    db: TestDatabase, database: Database, alice: MemberViewer, bob: MemberViewer
) -> None:
    store = FakeObjectStore()
    bobs, _bobs_item = _manual_entry(db, database, store, bob, declared=False)
    bobs_with_pdf, _bobs_pdf_item = _manual_entry(db, database, store, bob, declared=True)
    tracked = _tracked(database, "10.1/not-manual")
    assert add_library_item(alice, database, tracked) is not None
    # 不是手填書目、但有自己的 PDF：要回「不是手填書目」的 404，不是「先刪 PDF」的 409。
    with_my_pdf, _pdf_item, _pdf = _own_pdf(db, database, store, alice, doi="10.1/mine-with-pdf")
    # 自己私下匯入、全實驗室看不到的論文（`origin = import`）：也不是手填書目。
    lookup = FakeLookup({"10.1/private-import": _found(_parsed("10.1/private-import"))})
    imported_item = _item(database, store, alice, declared=False, doi="10.1/private-import")
    assert _match(database, _setup(store, lookup), imported_item).value == "matched"
    imported = _row(db, imported_item)["paper"]
    assert app_sql(db, "SELECT origin, lab_visible FROM paper WHERE id = %s", imported) == [
        ("import", False)
    ]
    mine, _item_id = _manual_entry(db, database, store, alice, declared=False)
    assert delete_manual_entry(alice, database, mine) == mine
    client = _client(database, store)
    before = _snapshot(db)

    shapes = {
        name: _shape(_send(client, "DELETE", f"/api/v1/manual-entries/{target}"))
        for name, target in (
            ("others", bobs),
            ("others_with_pdf", bobs_with_pdf),
            ("not_manual", tracked),
            ("not_manual_with_my_pdf", with_my_pdf),
            ("private_import", imported),
            ("deleted", mine),
            ("missing", uuid.uuid7()),
            ("bad", "nope"),
        )
    }

    assert shapes["others"][0] == 404
    for name, shape in shapes.items():
        assert shape == shapes["others"], name
    assert _snapshot(db) == before


@pytest.mark.parametrize(
    "step",
    [
        "create_deleted_record",
        "create_deleted_record_copy",
        "delete_library_item",
        "create_audit_event",
    ],
)
def test_a_crash_after_each_write_rolls_back_and_a_rerun_deletes_the_entry_once(
    db: TestDatabase,
    database: Database,
    alice: MemberViewer,
    monkeypatch: pytest.MonkeyPatch,
    step: str,
) -> None:
    store = FakeObjectStore()
    paper, _item_id = _manual_entry(db, database, store, alice, declared=False)
    before = _snapshot(db)
    real = vars(library_service)[step]

    def crashed(*args: Any, **kwargs: Any) -> Any:
        real(*args, **kwargs)
        raise RuntimeError("當掉")

    with monkeypatch.context() as patched:
        patched.setattr(library_service, step, crashed)
        with pytest.raises(RuntimeError, match="當掉"):
            delete_manual_entry(alice, database, paper)
    assert _snapshot(db) == before

    assert delete_manual_entry(alice, database, paper) == paper

    assert [row[0] for row in _archives(db)] == ["library_item", "paper"]
    assert [row[0] for row in _audit(db)].count("delete_manual_entry") == 1


def test_two_deletes_of_the_same_entry_at_once_delete_it_once(
    db: TestDatabase, database: Database, alice: MemberViewer, monkeypatch: pytest.MonkeyPatch
) -> None:
    # 兩個分頁同時按：第二個排在（成員, 論文）的鎖後面，輪到它時那一筆已經不在 → None（404）。
    store = FakeObjectStore()
    paper, _item_id = _manual_entry(db, database, store, alice, declared=False)
    real = vars(library_service)["create_deleted_record_copy"]
    results: list[object] = []
    errors: list[BaseException] = []
    worker = threading.Thread(target=lambda: _record(results, errors, alice, database, paper))

    def hooked(*args: Any, **kwargs: Any) -> Any:
        found = real(*args, **kwargs)
        if not worker.is_alive() and not results and not errors:
            worker.start()
            _wait_for_the_library_lock(db, alice, paper)
        return found

    monkeypatch.setattr(library_service, "create_deleted_record_copy", hooked)

    assert delete_manual_entry(alice, database, paper) == paper
    worker.join(timeout=60)

    assert not worker.is_alive()
    assert errors == []
    assert results == [None]
    assert [row[0] for row in _archives(db)] == ["library_item", "paper"]
    assert [row[0] for row in _audit(db)].count("delete_manual_entry") == 1


def test_deleting_a_manual_entry_waits_for_the_paper_lock(
    db: TestDatabase, database: Database, alice: MemberViewer
) -> None:
    # 刪書目在看「有沒有 PDF」之前鎖住這篇（`FOR NO KEY UPDATE`）：正把 PDF 放到這篇的交易（對論文、
    # 確認取代都先鎖論文）還沒結束，刪書目要等它，之後才看得到那份 PDF。這裡由另一條連線拿著同一級的
    # 鎖，看 `pg_stat_activity` 證明刪書目真的卡在它後面（不猜時間），放開之後照常刪。
    store = FakeObjectStore()
    paper, _item_id = _manual_entry(db, database, store, alice, declared=False)
    results: list[object] = []
    errors: list[BaseException] = []
    worker = threading.Thread(target=lambda: _record(results, errors, alice, database, paper))

    try:
        with db.connect(APP_ROLE, autocommit=False) as holder:
            holder.execute("SELECT 1 FROM paper WHERE id = %s FOR NO KEY UPDATE", (paper,))
            worker.start()
            deadline = time.monotonic() + 30
            while not _blocked_by(db, holder.info.backend_pid):
                assert worker.is_alive(), "刪書目沒有等論文的鎖就做完了"
                assert time.monotonic() < deadline, "刪書目沒有在等論文的鎖"
                time.sleep(0.01)
            assert results == []
            holder.rollback()
    finally:
        # 上面的斷言先失敗時，持鎖的連線已經在離開 `with` 時關掉：也等背景的刪除做完才收尾
        # （審查 W7）。
        if worker.ident is not None:
            worker.join(timeout=60)

    assert not worker.is_alive()
    assert errors == []
    assert results == [paper]


def _blocked_by(db: TestDatabase, pid: int) -> bool:
    """有沒有連線正在等 `pid` 那條連線拿著的鎖（`pg_blocking_pids`）。"""
    ((waiting,),) = app_sql(
        db,
        "SELECT count(*) FROM pg_stat_activity"
        " WHERE datname = current_database() AND %s = ANY(pg_blocking_pids(pid))",
        pid,
    )
    return bool(waiting)


def _record(
    results: list[object],
    errors: list[BaseException],
    actor: MemberViewer,
    database: Database,
    paper: uuid.UUID,
) -> None:
    try:
        results.append(delete_manual_entry(actor, database, paper))
    except BaseException as exc:
        errors.append(exc)


def _wait_for_the_library_lock(db: TestDatabase, actor: MemberViewer, paper: uuid.UUID) -> None:
    """等到另一條執行緒確實卡在（成員, 論文）那把 advisory lock 上（看 `pg_locks`，不猜時間）。"""
    from radar.domain.library import library_item_lock_key
    from tests.integration.test_upload_match import _waiting_for_advisory

    key = library_item_lock_key(actor.member_id, paper)
    deadline = time.monotonic() + 30
    while not _waiting_for_advisory(db, key):
        assert time.monotonic() < deadline, "另一個刪除沒有在等文獻庫的鎖"
        time.sleep(0.01)
