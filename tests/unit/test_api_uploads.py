"""api 的上傳路由（Story 6.2、ADR-0078）：用假的 `UploadRoutes`／`AuthRoutes`，不連資料庫。

- 成功：建一批 201、收一份 201，都帶 `Cache-Control: no-store`；請求裡不能指定擁有者。
- 上傳沒組：兩個端點都回 503 `upload_not_configured`。
- 讀本文之前就擋：批次 ID 不是 UUID 404；檔名標頭沒有或重複 422；`Content-Length` 寫錯、重複、
  超長數字 422。檔名標頭超長也是 422，回應與日誌都沒有檔名（路由自己讀標頭，不經 FastAPI 的標頭
  驗證）。
- services 的例外對到錯誤代碼：404、413、422、409；份數超過上限（含超大的數字）是
  `upload_too_many_files`，不是 `request_invalid`。
- 同時收幾份有上限：上限 2、同時送三份，第三份在事件迴圈裡等（還沒進 services、沒讀本文），前兩份
  其中一份做完它才開始。
- 太久沒收到下一塊：當成斷線，services 讀的那一刻拿到例外，回 400 `request_rejected`。
- 一直慢慢送（每塊都沒超過閒置時限）但整份超過總時限：同樣當成斷線，例外的型別分得出是總時限。
- api 排入工作的連線池第一次排入才開、只開一次；關了之後不再開（排入丟 `RuntimeError`）。

直接驅動 ASGI app 的測試用事件同步，不固定等幾秒；每個等待都有失敗上限（`WAIT_LIMIT`）。慢慢送的
那一條每 0.05 秒送一小塊，是模擬的瀏覽器的送法，不是等結果。
"""

import json
import threading
import uuid
from collections.abc import AsyncIterator, Callable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, cast

import anyio
import anyio.from_thread
import httpx2 as httpx
import pytest
from fastapi.testclient import TestClient

from radar.config import load_uploads_config
from radar.domain.errors import ErrorCode
from radar.domain.jobs import IDENTIFY_UPLOAD, JobSpec
from radar.domain.settings import Settings
from radar.domain.uploads import (
    InvalidUploadFilenameError,
    UploadBatch,
    UploadItem,
    UploadStatus,
)
from radar.domain.viewer import MemberViewer
from radar.entrypoints import bootstrap
from radar.entrypoints.api.app import create_app
from radar.entrypoints.api.auth import SESSION_COOKIE
from radar.entrypoints.api.uploads import (
    FILENAME_HEADER,
    UploadReceiveDeadlineError,
    UploadReceiveIdleError,
    UploadRoutes,
    install_upload_routes,
    receive_limits,
    upload_routes_unavailable,
)
from radar.entrypoints.logging_config import configure_logging
from radar.services.uploads import UploadBatchNotFoundError, UploadRejectedError
from tests.unit.test_api_auth import GOOD_TOKEN, MEMBER_ID, ORIGIN, FakeAuth

WAIT_LIMIT = 10.0
BATCH_ID = uuid.UUID("018f0000-0000-7000-8000-0000000000b1")
NOW = datetime(2026, 12, 9, tzinfo=UTC)
CANARY = "filenamecanary4b1d"
PDF = b"%PDF-1.7\n" + b"0" * 1000
ITEM_PATH = f"/api/v1/uploads/{BATCH_ID}/items"


def _item(size: int) -> UploadItem:
    return UploadItem(
        id=uuid.uuid7(),
        batch_id=BATCH_ID,
        owner_id=MEMBER_ID,
        status=UploadStatus.RECEIVED,
        prior_status=None,
        sha256="c" * 64,
        size_bytes=size,
        original_filename="paper.pdf",
        doi=None,
        title=None,
        page_count=None,
        stored_at=None,
        released_at=None,
        tmp_deleted_at=None,
        retention_started_at=None,
        status_changed_at=NOW,
        created_at=NOW,
    )


@dataclass
class FakeUploads:
    """記下每一次收檔；`behave` 給了就由它決定（收到檔名標頭與讀下一塊的函式）。"""

    limit: int = 2
    idle_seconds: float = 5.0
    total_seconds: float = 60.0
    behave: Callable[[str, Callable[[], bytes]], UploadItem] | None = None
    calls: list[tuple[MemberViewer, uuid.UUID, str, int | None]] = field(default_factory=list)
    batches: list[tuple[bool, bool, int]] = field(default_factory=list)
    limiter: anyio.CapacityLimiter = field(init=False)

    def __post_init__(self) -> None:
        self.limiter = anyio.CapacityLimiter(self.limit)

    def start_batch(
        self, viewer: MemberViewer, declared: bool, share: bool, file_count: int
    ) -> UploadBatch:
        self.batches.append((declared, share, file_count))
        if file_count > 100:
            raise UploadRejectedError(ErrorCode.UPLOAD_TOO_MANY_FILES)
        return UploadBatch(
            id=BATCH_ID,
            owner_id=viewer.member_id,
            declared=declared,
            share_out_of_scope=share,
            created_at=NOW,
            results_seen_at=None,
        )

    def receive(
        self,
        viewer: MemberViewer,
        batch_id: uuid.UUID,
        filename: str,
        length: int | None,
        pull: Callable[[], bytes],
    ) -> UploadItem:
        self.calls.append((viewer, batch_id, filename, length))
        if self.behave is not None:
            return self.behave(filename, pull)
        size = 0
        while chunk := pull():
            size += len(chunk)
        return _item(size)

    def routes(self) -> UploadRoutes:
        return UploadRoutes(
            unavailable=None,
            start_batch=self.start_batch,
            receive=self.receive,
            limiter=self.limiter,
            idle_seconds=self.idle_seconds,
            total_seconds=self.total_seconds,
        )


def _app(routes: UploadRoutes) -> Any:
    app = create_app(readiness_check=lambda: True)
    install_upload_routes(app, routes, FakeAuth().routes())
    return app


def _headers(**extra: str) -> dict[str, str]:
    return {"Cookie": f"{SESSION_COOKIE}={GOOD_TOKEN}", "Origin": ORIGIN, **extra}


def _put(client: TestClient, *, content: bytes = PDF, **headers: str) -> httpx.Response:
    client.cookies.clear()
    return client.put(
        ITEM_PATH, content=content, headers=_headers(**{FILENAME_HEADER: "paper.pdf", **headers})
    )


def _code(response: httpx.Response) -> str:
    return str(response.json()["code"])


# --- 成功與沒組 -------------------------------------------------------------------------------


def test_create_and_upload_return_201_without_caching() -> None:
    fake = FakeUploads()
    client = TestClient(_app(fake.routes()), base_url=ORIGIN)
    created = client.post(
        "/api/v1/uploads",
        json={"declared": True, "share_out_of_scope": False, "file_count": 2},
        headers=_headers(),
    )
    assert created.status_code == 201, created.text
    assert created.headers["cache-control"] == "no-store"
    assert created.json()["id"] == str(BATCH_ID)

    uploaded = _put(client)
    assert uploaded.status_code == 201, uploaded.text
    assert uploaded.headers["cache-control"] == "no-store"
    assert uploaded.json()["size_bytes"] == len(PDF)
    ((viewer, batch_id, filename, length),) = fake.calls
    assert (viewer.member_id, batch_id, filename, length) == (
        MEMBER_ID,
        BATCH_ID,
        "paper.pdf",
        len(PDF),
    )


def test_owner_cannot_be_given_in_the_request() -> None:
    fake = FakeUploads()
    client = TestClient(_app(fake.routes()), base_url=ORIGIN)
    response = client.post(
        "/api/v1/uploads",
        json={
            "declared": False,
            "share_out_of_scope": False,
            "file_count": 1,
            "owner_id": str(uuid.uuid4()),
        },
        headers=_headers(),
    )
    assert (response.status_code, _code(response)) == (422, "request_invalid")
    assert fake.batches == []


def test_huge_file_count_is_too_many_files_not_invalid() -> None:
    client = TestClient(_app(FakeUploads().routes()), base_url=ORIGIN)
    response = client.post(
        "/api/v1/uploads",
        json={"declared": False, "share_out_of_scope": False, "file_count": 10**9},
        headers=_headers(),
    )
    assert (response.status_code, _code(response)) == (422, "upload_too_many_files")


def test_unconfigured_uploads_answer_503() -> None:
    client = TestClient(_app(upload_routes_unavailable()), base_url=ORIGIN)
    created = client.post(
        "/api/v1/uploads",
        json={"declared": False, "share_out_of_scope": False, "file_count": 1},
        headers=_headers(),
    )
    uploaded = _put(client)
    for response in (created, uploaded):
        assert (response.status_code, _code(response)) == (503, "upload_not_configured")


# --- 讀本文之前就擋 ---------------------------------------------------------------------------


def test_bad_batch_id_is_not_found_before_reading() -> None:
    fake = FakeUploads()
    client = TestClient(_app(fake.routes()), base_url=ORIGIN)
    client.cookies.clear()
    response = client.put(
        "/api/v1/uploads/not-a-uuid/items",
        content=PDF,
        headers=_headers(**{FILENAME_HEADER: "paper.pdf"}),
    )
    assert (response.status_code, _code(response)) == (404, "not_found")
    assert fake.calls == []


def _raw_put(app: Any, headers: list[tuple[bytes, bytes]]) -> tuple[int, dict[str, Any]]:
    """直接驅動 ASGI app 送一個 PUT（標頭原樣給，可以重複）；回狀態碼與本文。"""
    sent: list[dict[str, Any]] = []

    async def drive() -> None:
        delivered = False

        async def receive() -> dict[str, Any]:
            nonlocal delivered
            if not delivered:
                delivered = True
                return {"type": "http.request", "body": PDF, "more_body": False}
            await anyio.sleep_forever()
            raise AssertionError

        async def send(message: dict[str, Any]) -> None:
            sent.append(message)

        scope = {
            "type": "http",
            "asgi": {"version": "3.0", "spec_version": "2.3"},
            "http_version": "1.1",
            "method": "PUT",
            "scheme": "https",
            "path": ITEM_PATH,
            "raw_path": ITEM_PATH.encode(),
            "query_string": b"",
            "root_path": "",
            "headers": [
                (b"host", b"testserver"),
                (b"origin", ORIGIN.encode()),
                (b"cookie", f"{SESSION_COOKIE}={GOOD_TOKEN}".encode()),
                *headers,
            ],
            "client": ("127.0.0.1", 50000),
            "server": ("testserver", 443),
        }
        with anyio.fail_after(WAIT_LIMIT):
            await app(scope, receive, send)

    anyio.run(drive)
    status = next(message["status"] for message in sent if message["type"] == "http.response.start")
    body = b"".join(message.get("body", b"") for message in sent if "body" in message)

    return status, json.loads(body)


@pytest.mark.parametrize(
    "headers",
    [
        [],  # 沒有檔名
        [(b"x-radar-filename", b"a.pdf"), (b"x-radar-filename", b"b.pdf")],  # 重複
        [(b"x-radar-filename", b"a.pdf"), (b"content-length", b"abc")],
        [(b"x-radar-filename", b"a.pdf"), (b"content-length", b"-1")],
        [(b"x-radar-filename", b"a.pdf"), (b"content-length", b"1"), (b"content-length", b"1")],
        [(b"x-radar-filename", b"a.pdf"), (b"content-length", b"9" * 5000)],  # 超長數字
    ],
)
def test_bad_headers_are_rejected_before_reading(headers: list[tuple[bytes, bytes]]) -> None:
    fake = FakeUploads()
    status, body = _raw_put(_app(fake.routes()), headers)
    assert (status, body["code"]) == (422, "request_invalid")
    assert fake.calls == []


def test_overlong_filename_never_reaches_the_response_or_logs(
    capsys: pytest.CaptureFixture[str],
) -> None:
    configure_logging()
    capsys.readouterr()

    def refuse(filename: str, _pull: Callable[[], bytes]) -> UploadItem:
        raise InvalidUploadFilenameError

    fake = FakeUploads(behave=refuse)
    client = TestClient(_app(fake.routes()), base_url=ORIGIN)
    for header in (CANARY * 1000, f"{CANARY}%2F.pdf"):
        client.cookies.clear()
        response = client.put(ITEM_PATH, content=PDF, headers=_headers(**{FILENAME_HEADER: header}))
        assert (response.status_code, _code(response)) == (422, "request_invalid")
        assert CANARY not in response.text
    logs = capsys.readouterr()
    assert CANARY not in logs.out + logs.err


@pytest.mark.parametrize(
    ("error", "status", "code"),
    [
        (UploadBatchNotFoundError(), 404, "not_found"),
        (UploadRejectedError(ErrorCode.UPLOAD_TOO_LARGE), 413, "upload_too_large"),
        (UploadRejectedError(ErrorCode.UPLOAD_NOT_PDF), 422, "upload_not_pdf"),
        (UploadRejectedError(ErrorCode.UPLOAD_TOO_MANY_FILES), 422, "upload_too_many_files"),
        (UploadRejectedError(ErrorCode.UPLOAD_QUOTA_EXCEEDED), 409, "upload_quota_exceeded"),
        (UploadRejectedError(ErrorCode.REQUEST_INVALID), 422, "request_invalid"),
    ],
)
def test_service_errors_map_to_codes(error: Exception, status: int, code: str) -> None:
    def fail(_filename: str, _pull: Callable[[], bytes]) -> UploadItem:
        raise error

    response = _put(TestClient(_app(FakeUploads(behave=fail).routes()), base_url=ORIGIN))
    assert (response.status_code, _code(response)) == (status, code)
    assert response.headers["cache-control"] == "no-store"


# --- 同時收幾份、閒置時限 ---------------------------------------------------------------------


def _chunks(data: bytes) -> AsyncIterator[bytes]:
    async def stream() -> AsyncIterator[bytes]:
        yield data

    return stream()


def test_third_upload_waits_until_one_of_the_first_two_is_done() -> None:
    release = {name: threading.Event() for name in ("a", "b", "c")}
    started: list[str] = []
    finished: list[str] = []
    finished_when_started: dict[str, int] = {}
    two_started = anyio.Event()
    third_started = anyio.Event()

    def behave(filename: str, pull: Callable[[], bytes]) -> UploadItem:
        finished_when_started[filename] = len(finished)
        started.append(filename)
        if len(started) == 2:
            anyio.from_thread.run_sync(two_started.set)
        if len(started) == 3:
            anyio.from_thread.run_sync(third_started.set)
        size = 0
        while chunk := pull():
            size += len(chunk)
        assert release[filename].wait(WAIT_LIMIT)
        finished.append(filename)
        return _item(size)

    fake = FakeUploads(limit=2, behave=behave)
    app = _app(fake.routes())
    statuses: dict[str, int] = {}

    async def send(client: httpx.AsyncClient, name: str) -> None:
        response = await client.put(
            ITEM_PATH, content=_chunks(PDF), headers=_headers(**{FILENAME_HEADER: name})
        )
        statuses[name] = response.status_code

    async def scenario() -> None:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url=ORIGIN) as client:
            with anyio.fail_after(WAIT_LIMIT):
                async with anyio.create_task_group() as group:
                    for name in ("a", "b", "c"):
                        group.start_soon(send, client, name)
                    await two_started.wait()
                    # 第三份到了上限那裡在等（在事件迴圈裡，不佔執行緒）。
                    while fake.limiter.statistics().tasks_waiting < 1:
                        await anyio.sleep(0)
                    assert len(started) == 2
                    assert fake.limiter.borrowed_tokens == 2
                    first = started[0]
                    release[first].set()
                    await third_started.wait()
                    (third,) = set(release) - set(started[:2])
                    assert finished_when_started[third] == 1
                    for event in release.values():
                        event.set()

    anyio.run(scenario)
    assert statuses == {"a": 201, "b": 201, "c": 201}


def test_idle_body_is_treated_as_a_disconnect() -> None:
    errors: list[BaseException] = []

    def behave(_filename: str, pull: Callable[[], bytes]) -> UploadItem:
        try:
            while pull():
                pass
        except BaseException as exc:
            errors.append(exc)
            raise
        raise AssertionError("不該讀完")

    fake = FakeUploads(idle_seconds=0.2, behave=behave)
    app = _app(fake.routes())
    result: dict[str, Any] = {}

    async def stalled() -> AsyncIterator[bytes]:
        yield PDF[:10]
        await anyio.sleep_forever()

    async def scenario() -> None:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url=ORIGIN) as client:
            with anyio.fail_after(WAIT_LIMIT):
                response = await client.put(
                    ITEM_PATH, content=stalled(), headers=_headers(**{FILENAME_HEADER: "a.pdf"})
                )
        result["status"], result["code"] = response.status_code, response.json()["code"]

    anyio.run(scenario)
    assert (result["status"], result["code"]) == (400, "request_rejected")
    assert [type(error) for error in errors] == [UploadReceiveIdleError]


def test_slow_drip_is_cut_off_at_the_total_deadline() -> None:
    # 每 0.05 秒送一小塊（遠低於 5 秒的閒置時限，永遠不會因閒置斷），總時限 0.5 秒：只可能是總時限
    # 擋下的（看例外的型別）。
    errors: list[BaseException] = []
    pulled = 0

    def behave(_filename: str, pull: Callable[[], bytes]) -> UploadItem:
        nonlocal pulled
        try:
            while pull():
                pulled += 1
        except BaseException as exc:
            errors.append(exc)
            raise
        raise AssertionError("不該讀完")

    fake = FakeUploads(idle_seconds=5.0, total_seconds=0.5, behave=behave)
    app = _app(fake.routes())
    result: dict[str, Any] = {}

    async def drip() -> AsyncIterator[bytes]:
        yield PDF[:10]
        while True:
            await anyio.sleep(0.05)
            yield b"x" * 16

    async def scenario() -> None:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url=ORIGIN) as client:
            with anyio.fail_after(WAIT_LIMIT):
                response = await client.put(
                    ITEM_PATH, content=drip(), headers=_headers(**{FILENAME_HEADER: "a.pdf"})
                )
        result["status"], result["code"] = response.status_code, response.json()["code"]

    anyio.run(scenario)
    assert (result["status"], result["code"]) == (400, "request_rejected")
    assert [type(error) for error in errors] == [UploadReceiveDeadlineError]
    # 真的一直有收到東西（不是閒置）。
    assert pulled > 1


def test_receive_limits_come_from_the_config() -> None:
    config = load_uploads_config()
    limits = receive_limits(config)
    assert limits.limiter.total_tokens == config.max_concurrent_uploads
    assert limits.idle_seconds == config.receive_idle_seconds
    assert limits.total_seconds == config.receive_total_seconds


# --- api 排入工作的連線池（`bootstrap.LazyJobEnqueuer`） ------------------------------------------


def test_lazy_enqueuer_opens_once_and_never_after_close(monkeypatch: pytest.MonkeyPatch) -> None:
    opened: list[int] = []
    closed: list[int] = []
    sent: list[str] = []

    @contextmanager
    def fake_enqueuer(_settings: object, *, max_connections: int) -> Iterator[Any]:
        opened.append(max_connections)

        def enqueue(job: JobSpec, _ids: Mapping[str, uuid.UUID]) -> bool:
            sent.append(job.name)
            return True

        try:
            yield enqueue
        finally:
            closed.append(max_connections)

    monkeypatch.setattr(bootstrap, "build_job_enqueuer", fake_enqueuer)
    enqueuer = bootstrap.LazyJobEnqueuer(cast(Settings, object()), max_connections=1)
    ids = {"upload_item_id": uuid.uuid7()}

    assert enqueuer(IDENTIFY_UPLOAD, ids)
    assert enqueuer(IDENTIFY_UPLOAD, ids)
    enqueuer.close()
    with pytest.raises(RuntimeError):
        enqueuer(IDENTIFY_UPLOAD, ids)
    enqueuer.close()

    assert (opened, closed) == ([1], [1])
    assert sent == [IDENTIFY_UPLOAD.name] * 2
