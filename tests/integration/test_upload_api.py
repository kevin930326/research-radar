"""經過 HTTP 路由收檔（Story 6.2、ADR-0078；審查 M14）：真的 `build_upload_routes`、真的
PostgreSQL、假的物件儲存，直接驅動 ASGI app（本文一塊一塊送進來）：

- 50 MB 剛好上限：201；物件儲存每次拿到的一塊有上限，從瀏覽器那一側讀進來、還沒交給物件儲存的量
  也有上限（不會整份先讀進 api 的記憶體）。
- 中途斷線、太久沒收到下一塊、一直慢慢送超過總時限：400 `request_rejected`，不建列、不留檔。

登入用 `tests/unit/test_api_auth.FakeAuth`（固定的成員 ID），資料庫裡先建同一個 ID 的成員。
"""

import json
import uuid
from collections.abc import Awaitable, Callable
from io import Reader
from typing import Any

import anyio
import pytest

from radar.adapters.fake import FakeObjectStore
from radar.domain.uploads import MIB
from radar.domain.viewer import MemberViewer
from radar.entrypoints.api.app import create_app
from radar.entrypoints.api.auth import SESSION_COOKIE
from radar.entrypoints.api.uploads import build_upload_routes, install_upload_routes
from radar.repo.db import Database
from radar.services.uploads import UploadReceiveSetup
from tests.database import TestDatabase, migrate
from tests.integration.upload_support import (
    CONFIG,
    PREFIX,
    Enqueued,
    app_sql,
    batch,
    item_count,
    pdf_bytes,
)
from tests.unit.test_api_auth import GOOD_TOKEN, MEMBER_ID, ORIGIN, FakeAuth

WAIT_LIMIT = 60.0
ASGI_PIECE = 64 * 1024
# 物件儲存一次最多拿多少（`services/uploads._MAX_PIECE_BYTES`）。
STORE_PIECE_LIMIT = 8 * MIB


@pytest.fixture
def db(fresh_database: TestDatabase) -> TestDatabase:
    migrate(fresh_database)
    return fresh_database


@pytest.fixture
def database(db: TestDatabase) -> Database:
    return Database(db.app_url, connect_timeout=5, pool_size=4)


@pytest.fixture
def member(db: TestDatabase) -> MemberViewer:
    app_sql(
        db,
        "INSERT INTO member (id, display_name, is_admin) VALUES (%s, %s, false)",
        MEMBER_ID,
        "測試路由",
    )
    return MemberViewer(member_id=MEMBER_ID, is_admin=False)


class _Progress:
    """瀏覽器那一側送了多少、物件儲存拿了多少。"""

    def __init__(self) -> None:
        self.sent = 0
        self.taken = 0
        self.pieces: list[int] = []
        self.leads: list[int] = []


class _RecordingStore(FakeObjectStore):
    def __init__(self, progress: _Progress) -> None:
        super().__init__()
        self.progress = progress

    def put_stream(self, key: str, stream: Reader[bytes], *, content_type: str) -> None:
        progress = self.progress

        class Recorded:
            def read(self, size: int = -1, /) -> bytes:
                piece = stream.read(size)
                progress.taken += len(piece)
                progress.pieces.append(len(piece))
                progress.leads.append(progress.sent - progress.taken)
                return piece

        super().put_stream(key, Recorded(), content_type=content_type)


def _app(database: Database, store: FakeObjectStore, config: Any = CONFIG) -> Any:
    setup = UploadReceiveSetup(
        config=config, object_store=lambda: store, enqueue=Enqueued(), prefix=PREFIX
    )
    app = create_app(readiness_check=lambda: True)
    install_upload_routes(app, build_upload_routes(database, setup), FakeAuth().routes())
    return app


type Receive = Callable[[], Awaitable[dict[str, Any]]]


def _put(
    app: Any, batch_id: uuid.UUID, receive: Receive, *, length: int | None = None
) -> tuple[int, dict[str, Any]]:
    path = f"/api/v1/uploads/{batch_id}/items"
    sent: list[dict[str, Any]] = []
    headers = [
        (b"host", b"testserver"),
        (b"origin", ORIGIN.encode()),
        (b"cookie", f"{SESSION_COOKIE}={GOOD_TOKEN}".encode()),
        (b"x-radar-filename", b"paper.pdf"),
        (b"content-type", b"application/pdf"),
    ]
    if length is not None:
        headers.append((b"content-length", str(length).encode()))

    async def send(message: dict[str, Any]) -> None:
        sent.append(message)

    async def drive() -> None:
        scope = {
            "type": "http",
            "asgi": {"version": "3.0", "spec_version": "2.3"},
            "http_version": "1.1",
            "method": "PUT",
            "scheme": "https",
            "path": path,
            "raw_path": path.encode(),
            "query_string": b"",
            "root_path": "",
            "headers": headers,
            "client": ("127.0.0.1", 50000),
            "server": ("testserver", 443),
        }
        with anyio.fail_after(WAIT_LIMIT):
            await app(scope, receive, send)

    anyio.run(drive)
    status = next(message["status"] for message in sent if message["type"] == "http.response.start")
    body = b"".join(message.get("body", b"") for message in sent if "body" in message)
    return status, json.loads(body)


def _pieces(data: bytes, progress: _Progress, *, stop_after: int | None = None) -> Receive:
    """一次送 `ASGI_PIECE`；`stop_after` 給了就在送了這麼多塊之後回斷線。"""
    count = 0

    async def receive() -> dict[str, Any]:
        nonlocal count
        if stop_after is not None and count >= stop_after:
            return {"type": "http.disconnect"}
        start = count * ASGI_PIECE
        count += 1
        piece = data[start : start + ASGI_PIECE]
        progress.sent += len(piece)
        return {
            "type": "http.request",
            "body": piece,
            "more_body": start + ASGI_PIECE < len(data),
        }

    return receive


def test_fifty_megabytes_stream_through_the_route_in_bounded_pieces(
    db: TestDatabase, database: Database, member: MemberViewer
) -> None:
    progress = _Progress()
    store = _RecordingStore(progress)
    made = batch(database, member, declared=False)
    data = pdf_bytes(CONFIG.max_file_bytes)

    status, body = _put(_app(database, store), made.id, _pieces(data, progress), length=len(data))

    assert status == 201, body
    assert body["size_bytes"] == CONFIG.max_file_bytes
    assert item_count(db) == 1
    assert progress.taken == len(data)
    assert max(progress.pieces) <= STORE_PIECE_LIMIT
    # api 記憶體裡最多放物件儲存要的一段加上收到的一塊。
    assert max(progress.leads) <= STORE_PIECE_LIMIT + ASGI_PIECE


def test_disconnect_through_the_route_leaves_nothing(
    db: TestDatabase, database: Database, member: MemberViewer
) -> None:
    progress = _Progress()
    store = _RecordingStore(progress)
    made = batch(database, member, declared=True)

    status, body = _put(
        _app(database, store), made.id, _pieces(pdf_bytes(2 * MIB), progress, stop_after=5)
    )

    assert (status, body["code"]) == (400, "request_rejected")
    assert item_count(db) == 0
    assert store.objects == {}
    assert len(store.discards) == 1


def test_idle_body_through_the_route_leaves_nothing(
    db: TestDatabase, database: Database, member: MemberViewer
) -> None:
    progress = _Progress()
    store = _RecordingStore(progress)
    made = batch(database, member, declared=False)
    config = CONFIG.model_copy(update={"receive_idle_seconds": 1})
    first = _pieces(pdf_bytes(2 * MIB), progress)
    calls = 0

    async def stalls_after_two() -> dict[str, Any]:
        nonlocal calls
        calls += 1
        if calls > 2:
            await anyio.sleep_forever()
        return await first()

    status, body = _put(_app(database, store, config), made.id, stalls_after_two)

    assert (status, body["code"]) == (400, "request_rejected")
    assert item_count(db) == 0
    assert store.objects == {}
    assert len(store.discards) == 1


def test_slow_body_past_the_total_deadline_leaves_nothing(
    db: TestDatabase, database: Database, member: MemberViewer
) -> None:
    # 閒置時限照正式的 30 秒（每 0.05 秒就送一小塊，不會因閒置斷），總時限 1 秒：只可能是總時限
    # 擋下的。
    store = _RecordingStore(_Progress())
    made = batch(database, member, declared=True)
    config = CONFIG.model_copy(update={"receive_total_seconds": 1})
    assert config.receive_idle_seconds >= 30
    head = pdf_bytes(1024)
    sent = 0

    async def drip() -> dict[str, Any]:
        nonlocal sent
        if sent:
            await anyio.sleep(0.05)
        piece = head if sent == 0 else b"x" * 16
        sent += 1
        return {"type": "http.request", "body": piece, "more_body": True}

    status, body = _put(_app(database, store, config), made.id, drip)

    assert (status, body["code"]) == (400, "request_rejected")
    assert sent > 2
    assert item_count(db) == 0
    assert store.objects == {}
    assert len(store.discards) == 1
