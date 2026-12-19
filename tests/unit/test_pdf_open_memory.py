"""開啟 50 MiB 的 PDF 時 api 多用的記憶體（Story 6.7 驗收「用 50 MB 的測試 PDF 量 api 記憶體」、
ADR-0013「開啟 PDF」第 3 點），不連資料庫、不開網路：

- 走真的 app（`create_app`：請求 ID 與安全標頭的中介層）、真的開啟 PDF 路由、真的 S3 adapter 的
  `open_stream`（物件儲存的回應換成一段一段**現做**的 50 MiB，不先放在記憶體裡）；ASGI 直接驅動，
  收到的每一段只數長度就丟掉（不用 TestClient：它會把整個回應本文收齊）。
- 用 `tracemalloc` 量整個請求期間 Python 配置的記憶體**峰值比開始前多多少**：一邊讀一邊送的話，
  峰值只有幾段（每段 `GET_CHUNK_BYTES`＝1 MiB）；整份讀進來的話至少 50 MiB。門檻 8 MiB（先量：本機
  2026-12-19 約 3.4 MiB），和 50 MiB 差得很遠，故意改成整份讀進來一定紅。
- 這一條不連資料庫，用一個小的 `open_pdf` 代替服務層；經過真的 `services/uploads.open_pdf_file`
  （55432 的測試資料庫）的同一個量法在 `tests/integration/test_pdf_open_delete.py`。
- 這是行程內的量法；容器裡的總量（api 閒置約 122 MiB，ADR-0013 2026-12-10 實測）加上這個峰值，離
  `mem_limit` 350 MiB 還很遠。容器裡的實測沒有做，原因與選項寫在決定紀錄（pr3-decisions.md）。
"""

import tracemalloc
import uuid
from collections.abc import Iterator
from dataclasses import replace
from typing import Any

import anyio

from radar.adapters import object_store as s3
from radar.adapters.object_store import S3ObjectStore
from radar.domain.viewer import MemberViewer
from radar.entrypoints.api.app import create_app
from radar.entrypoints.api.auth import SESSION_COOKIE
from radar.entrypoints.api.uploads import install_upload_routes, upload_routes_unavailable
from radar.services.uploads import OpenedPdf
from tests.unit.test_api_auth import GOOD_TOKEN, FakeAuth

MIB = 1024 * 1024
SIZE = 50 * MIB - 4096  # 和量測環境一樣：比單檔上限（50 MiB）少一點
LIMIT_BYTES = 8 * MIB
PDF_FILE_ID = uuid.UUID("01890000-0000-7000-8000-0000000000cc")


class _GeneratedBody:
    """`get_object` 的回應本文：每一段都是現做的（開頭是 `%PDF-`），不先把整份放在記憶體裡。"""

    def __init__(self, size: int) -> None:
        self.size = size
        self.closed = False

    def iter_chunks(self, chunk_size: int) -> Iterator[bytes]:
        sent = 0
        while sent < self.size:
            length = min(chunk_size, self.size - sent)
            piece = (b"%PDF-1.7 " if sent == 0 else b"") + b"0" * length
            yield piece[:length]
            sent += length

    def close(self) -> None:
        self.closed = True


class _GeneratedClient:
    def __init__(self, size: int) -> None:
        self.body = _GeneratedBody(size)

    def get_object(self, **_kwargs: Any) -> dict[str, Any]:
        return {"Body": self.body, "ContentLength": self.body.size}


def _app(client: _GeneratedClient) -> Any:
    store = S3ObjectStore(client, "radar-test", attempts=1)

    def open_pdf(_viewer: MemberViewer, pdf_file_id: uuid.UUID) -> OpenedPdf | None:
        assert pdf_file_id == PDF_FILE_ID
        opened = store.open_stream("pdf/x/y.pdf")
        return OpenedPdf(
            filename="large.pdf", size=opened.size, chunks=opened.chunks, close=opened.close
        )

    app = create_app(readiness_check=lambda: True)
    routes = replace(upload_routes_unavailable(), unavailable=None, open_pdf=open_pdf)
    install_upload_routes(app, routes, FakeAuth().routes())
    return app


async def _get(app: Any, path: str) -> tuple[int, dict[bytes, bytes], int, int]:
    """ASGI 直接送一個 GET；回（狀態碼, 標頭, 本文位元組數, 最大的一段）。本文只數長度。"""
    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "GET",
        "scheme": "https",
        "path": path,
        "raw_path": path.encode(),
        "query_string": b"",
        "root_path": "",
        "headers": [
            (b"host", b"testserver"),
            (b"cookie", f"{SESSION_COOKIE}={GOOD_TOKEN}".encode()),
        ],
        "client": ("127.0.0.1", 1),
        "server": ("testserver", 443),
    }
    requested = False
    never = anyio.Event()
    status = 0
    headers: dict[bytes, bytes] = {}
    received = 0
    largest = 0

    async def receive() -> dict[str, Any]:
        nonlocal requested
        if not requested:
            requested = True
            return {"type": "http.request", "body": b"", "more_body": False}
        await never.wait()  # 瀏覽器一直連著（不斷線）
        return {"type": "http.disconnect"}

    async def send(message: dict[str, Any]) -> None:
        nonlocal status, received, largest
        if message["type"] == "http.response.start":
            status = message["status"]
            headers.update(dict(message["headers"]))
        elif message["type"] == "http.response.body":
            length = len(message.get("body", b""))
            received += length
            largest = max(largest, length)

    await app(scope, receive, send)
    return status, headers, received, largest


def test_opening_a_50_mib_pdf_stays_far_below_the_whole_file() -> None:
    client = _GeneratedClient(SIZE)
    app = _app(client)
    path = f"/api/v1/pdf-files/{PDF_FILE_ID}/content"

    tracemalloc.start()
    try:
        before, _ = tracemalloc.get_traced_memory()
        tracemalloc.reset_peak()
        status, headers, received, largest = anyio.run(_get, app, path)
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()

    assert status == 200
    assert headers[b"content-length"] == str(SIZE).encode()
    assert received == SIZE
    assert largest <= s3.GET_CHUNK_BYTES
    assert client.body.closed
    extra = peak - before
    print(f"開啟 {SIZE / MIB:.1f} MiB 的 PDF：Python 配置的峰值多了 {extra / MIB:.2f} MiB")
    assert extra < LIMIT_BYTES, f"峰值多了 {extra / MIB:.1f} MiB：像是整份讀進記憶體了"
