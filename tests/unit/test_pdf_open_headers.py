"""開啟自己的 PDF（Story 6.7、ADR-0013「開啟 PDF」第 3、4、6 點），不連資料庫：

- 物件儲存的 `open_stream`（S3 adapter 對 moto、替身各一組）：大小對、內容一段一段（S3 每段最多
  `GET_CHUNK_BYTES`）、不在丟 `ObjectNotFoundError`；S3 讀到一半斷掉不重試、換成
  `ObjectStoreUnavailableError`、關掉回應；關掉沒讀完的也放掉連線；還沒讀就 `close` 也關得到底層
  本文；大小欄位不能用時先關本文再丟；404 以外的錯不當成「不在」。
- 開啟 PDF 的回應（`PdfStreamResponse`，ASGI 直接驅動）：送完、讀一段後斷線、還沒送第一段就斷線、
  送第一段之前就送不出去，四種都關掉物件儲存的回應本文；組回應時出錯由路由關掉、回 500；因為出錯
  結束時關連線自己又出錯，往外丟、日誌記的還是原本的錯，關連線的錯只記類別。
- 整組固定的回應標頭（`pdf_content_headers`）：`inline` 加兩種檔名（中文檔名的 `filename*` 解得回
  原名、備用檔名只有 ASCII）、`nosniff`、`private, no-store`、大小；不送 `Accept-Ranges`。
- 轉址（`pdf_redirect`、`login_redirect`）：303、沒有本文、`no-store`；登入後回來的 `next` 過得了
  後端的 `safe_next_path`（只有可印出的 ASCII），ID 用正規化的寫法；ID 不是 UUID 只轉到登入頁、
  不帶 `next`（送來的字不反射進 `Location`）。檔名帶換行也斷不開標頭。
- 全站安全標頭只對開啟 PDF 的路徑不覆寫路由自己的標頭；其他路徑照舊覆寫。
"""

import json
import uuid
from collections.abc import Iterator, MutableMapping
from dataclasses import replace
from typing import Any
from urllib.parse import parse_qs, unquote, urlsplit

import anyio
import pytest
from botocore.exceptions import ClientError, ReadTimeoutError
from fastapi.responses import Response
from fastapi.testclient import TestClient
from moto import mock_aws
from starlette.requests import ClientDisconnect

from radar.adapters import object_store as s3
from radar.adapters.fake import FakeObjectStore
from radar.adapters.object_store import S3ObjectStore, create_s3_client
from radar.domain.auth import safe_next_path
from radar.domain.storage_keys import ObjectNotFoundError, stored_pdf_key
from radar.domain.viewer import MemberViewer
from radar.entrypoints.api import uploads as uploads_api
from radar.entrypoints.api.app import create_app
from radar.entrypoints.api.auth import SESSION_COOKIE
from radar.entrypoints.api.uploads import (
    LOGIN_PATH,
    PDF_NOT_FOUND_PATH,
    PdfStreamResponse,
    ascii_filename,
    install_upload_routes,
    login_redirect,
    pdf_content_headers,
    pdf_redirect,
    upload_routes_unavailable,
)
from radar.entrypoints.api.web import apply_security_headers, security_headers
from radar.entrypoints.logging_config import configure_logging
from radar.ports import ObjectStore
from radar.services.uploads import OpenedPdf
from tests.unit.test_api_auth import GOOD_TOKEN, ORIGIN, FakeAuth

BUCKET = "radar-test"
ITEM = uuid.UUID("01890000-0000-7000-8000-0000000000bb")
OWNER = uuid.UUID("01890000-0000-7000-8000-000000000002")
STORED = stored_pdf_key(OWNER, ITEM, prefix="")
CHINESE = "論文 草稿（最終版）.pdf"
CLOSE_CANARY = "closecanary7b1d"


@pytest.fixture
def s3_store() -> Iterator[S3ObjectStore]:
    with mock_aws():
        client: Any = create_s3_client(
            endpoint_url="https://s3.us-east-1.amazonaws.com",
            region="us-east-1",
            access_key_id="test-access-key",
            secret_access_key="test-secret-key",
            timeout=5,
        )
        client.create_bucket(Bucket=BUCKET)
        yield S3ObjectStore(client, BUCKET, attempts=1)


@pytest.fixture(params=["s3", "fake"])
def store(request: pytest.FixtureRequest) -> Iterator[ObjectStore]:
    if request.param == "fake":
        yield FakeObjectStore()
    else:
        yield request.getfixturevalue("s3_store")


# --- 物件儲存的 open_stream ---------------------------------------------------------------------


def test_open_stream_gives_the_size_and_the_whole_object(store: ObjectStore) -> None:
    data = bytes(range(256)) * 20_000  # 約 5 MB，比一段大
    store.put(STORED, data, content_type="application/pdf")

    opened = store.open_stream(STORED)

    assert opened.size == len(data)
    pieces = list(opened.chunks)
    assert len(pieces) > 1
    assert b"".join(pieces) == data


def test_open_stream_of_a_missing_key(store: ObjectStore) -> None:
    with pytest.raises(ObjectNotFoundError):
        store.open_stream(STORED)


def test_open_stream_of_an_empty_object(store: ObjectStore) -> None:
    store.put(STORED, b"", content_type="application/pdf")
    opened = store.open_stream(STORED)
    assert (opened.size, b"".join(opened.chunks)) == (0, b"")


def test_s3_open_stream_reads_bounded_pieces(s3_store: S3ObjectStore) -> None:
    s3_store.put(STORED, b"x" * (3 * s3.GET_CHUNK_BYTES + 5), content_type="application/pdf")
    sizes = [len(piece) for piece in s3_store.open_stream(STORED).chunks]
    assert sum(sizes) == 3 * s3.GET_CHUNK_BYTES + 5
    assert max(sizes) <= s3.GET_CHUNK_BYTES


def test_fake_open_stream_is_recorded() -> None:
    fake = FakeObjectStore()
    fake.put(STORED, b"%PDF-1.7 x", content_type="application/pdf")
    fake.open_stream(STORED)
    assert fake.opens == [STORED]


class _Body:
    """交出一段之後（`broken` 時）斷掉的回應本文；記下有沒有被關掉。"""

    def __init__(self, *, broken: bool) -> None:
        self.broken = broken
        self.closed = False
        self.started = False

    def iter_chunks(self, _size: int) -> Iterator[bytes]:
        self.started = True
        yield b"%PDF-1.7 part"
        if self.broken:
            raise ReadTimeoutError(endpoint_url="https://s3.invalid")
        yield b" rest"

    def close(self) -> None:
        self.closed = True


class _ScriptedClient:
    """只做 `get_object`：回 `_Body` 或丟給的錯誤；記下呼叫次數。"""

    def __init__(
        self,
        *,
        broken: bool = False,
        error: Exception | None = None,
        sizes: dict[str, Any] | None = None,
    ) -> None:
        self.error = error
        self.calls: list[str] = []
        self.body = _Body(broken=broken)
        self.sizes = {"ContentLength": 18} if sizes is None else sizes

    def get_object(self, **_kwargs: Any) -> dict[str, Any]:
        self.calls.append("get_object")
        if self.error is not None:
            raise self.error
        return {"Body": self.body, **self.sizes}


def _scripted(client: _ScriptedClient) -> S3ObjectStore:
    return S3ObjectStore(client, BUCKET, attempts=3, wait_initial=0, wait_max=0, wait_jitter=0)


def test_s3_open_stream_does_not_retry_a_broken_stream_and_closes_it() -> None:
    client = _ScriptedClient(broken=True)
    opened = _scripted(client).open_stream(STORED)
    received: list[bytes] = []
    with pytest.raises(s3.ObjectStoreUnavailableError) as caught:
        received.extend(opened.chunks)
    assert caught.value.error_type == "ReadTimeoutError"
    assert "s3.invalid" not in str(caught.value)
    assert caught.value.__cause__ is None
    assert caught.value.__context__ is None
    assert client.calls == ["get_object"]  # 讀到一半斷掉不重試
    assert client.body.closed
    assert received == [b"%PDF-1.7 part"]


def test_s3_open_stream_closes_the_body_when_the_reader_stops_early() -> None:
    client = _ScriptedClient()
    opened = _scripted(client).open_stream(STORED)
    assert next(opened.chunks) == b"%PDF-1.7 part"
    opened.chunks.close()  # 瀏覽器中途關掉分頁
    assert client.body.closed


def test_s3_open_stream_close_releases_the_body_before_anything_is_read() -> None:
    # 還沒開始的產生器 `chunks.close()` 不跑它的 finally：`close` 直接關底層本文。
    client = _ScriptedClient()
    opened = _scripted(client).open_stream(STORED)
    opened.chunks.close()
    assert not client.body.closed
    opened.close()
    assert client.body.closed
    assert not client.body.started


def test_s3_open_stream_closes_the_body_after_reading_it_all() -> None:
    client = _ScriptedClient()
    opened = _scripted(client).open_stream(STORED)
    assert (opened.size, b"".join(opened.chunks)) == (18, b"%PDF-1.7 part rest")
    assert client.body.closed


@pytest.mark.parametrize(
    ("sizes", "error"),
    [({}, KeyError), ({"ContentLength": None}, TypeError), ({"ContentLength": "x"}, ValueError)],
    ids=["missing", "none", "text"],
)
def test_s3_open_stream_closes_the_body_when_the_size_is_unusable(
    sizes: dict[str, Any], error: type[Exception]
) -> None:
    # 審查 W1：拿到本文之後、交出 `OpenedObject` 之前出錯，路由拿不到 `close`，要 adapter 自己關。
    client = _ScriptedClient(sizes=sizes)
    with pytest.raises(error):
        _scripted(client).open_stream(STORED)
    assert not client.body.started
    assert client.body.closed


def test_s3_open_stream_does_not_mistake_other_errors_for_missing() -> None:
    denied = ClientError({"Error": {"Code": "AccessDenied", "Message": "no"}}, "Op")
    with pytest.raises(ClientError) as caught:
        _scripted(_ScriptedClient(error=denied)).open_stream(STORED)
    assert caught.value.response["Error"]["Code"] == "AccessDenied"


# --- 開啟 PDF 的回應：不管怎麼結束都關掉物件儲存的回應本文 -------------------------------------


def _opened(client: _ScriptedClient) -> OpenedPdf:
    """真的 S3 adapter 打開的一份（`_ScriptedClient` 的本文），包成服務層交給路由的樣子。"""
    opened = _scripted(client).open_stream(STORED)
    return OpenedPdf(filename="a.pdf", size=opened.size, chunks=opened.chunks, close=opened.close)


async def _drive(
    response: PdfStreamResponse,
    *,
    spec_version: str = "2.0",
    fail_on: int | None = None,
    leave_at_once: bool = False,
) -> list[MutableMapping[str, Any]]:
    """ASGI 直接送這個回應，回送出去的訊息。`fail_on`：第幾則訊息（0 是回應的開頭）送不出去
    （`OSError`，瀏覽器斷線）。`leave_at_once`：瀏覽器一開始就斷線，送出一直卡著（等斷線把它取消）。"""
    sent: list[MutableMapping[str, Any]] = []
    never = anyio.Event()

    async def receive() -> dict[str, Any]:
        if not leave_at_once:
            await never.wait()  # 瀏覽器一直連著
        return {"type": "http.disconnect"}

    async def send(message: MutableMapping[str, Any]) -> None:
        if leave_at_once:
            await never.wait()
        if fail_on is not None and len(sent) == fail_on:
            raise OSError("瀏覽器斷線")
        sent.append(message)

    scope = {"type": "http", "asgi": {"version": "3.0", "spec_version": spec_version}}
    await response(scope, receive, send)
    return sent


def test_the_pdf_response_closes_the_body_after_sending_it_all() -> None:
    client = _ScriptedClient()

    sent = anyio.run(_drive, PdfStreamResponse.for_opened(_opened(client)))

    assert b"".join(message.get("body", b"") for message in sent) == b"%PDF-1.7 part rest"
    assert client.body.closed


def test_the_pdf_response_closes_the_body_when_the_browser_leaves_after_one_piece() -> None:
    # 審查 W5：在事件迴圈還沒結束時就看。`anyio.run` 結束時會收掉沒跑完的非同步產生器，那時
    # `_chunks` 的 finally 也會關本文，在外面看就分不出是不是回應自己關的。
    client = _ScriptedClient()
    response = PdfStreamResponse.for_opened(_opened(client))
    closed_when_the_response_ended: list[bool] = []

    async def drive() -> None:
        try:
            await _drive(response, spec_version="2.4", fail_on=2)
        finally:
            closed_when_the_response_ended.append(client.body.closed)

    with pytest.raises(ClientDisconnect):
        anyio.run(drive)

    assert client.body.started
    assert closed_when_the_response_ended == [True]


def test_the_pdf_response_closes_the_body_when_the_start_cannot_be_sent() -> None:
    # 還沒讀第一段就斷線：產生器沒開始，`chunks.close()` 關不到底層本文，要靠回應自己關。
    client = _ScriptedClient()
    response = PdfStreamResponse.for_opened(_opened(client))

    with pytest.raises(ClientDisconnect):
        anyio.run(lambda: _drive(response, spec_version="2.4", fail_on=0))

    assert not client.body.started
    assert client.body.closed


def test_the_pdf_response_closes_the_body_when_the_browser_leaves_before_the_first_piece() -> None:
    # 舊的 ASGI 版本：聽到斷線就取消送出，產生器還沒開始。
    client = _ScriptedClient()

    response = PdfStreamResponse.for_opened(_opened(client))

    sent = anyio.run(lambda: _drive(response, leave_at_once=True))

    assert sent == []
    assert not client.body.started
    assert client.body.closed


class _CloseFailedError(Exception):
    """關連線時自己出的錯（訊息是測試字串，回應與日誌都不能有）。"""


def _failing_close(client: _ScriptedClient) -> OpenedPdf:
    """關得掉底層本文、但關完自己丟錯的那一份。"""
    opened = _opened(client)

    def close() -> None:
        opened.close()
        raise _CloseFailedError(CLOSE_CANARY)

    return replace(opened, close=close)


def test_a_failing_close_does_not_hide_why_the_response_ended(
    capsys: pytest.CaptureFixture[str],
) -> None:
    # 審查 W6：瀏覽器斷線（送不出開頭）之後關連線又出錯：往外丟的還是斷線，關連線的錯只記類別。
    configure_logging()
    capsys.readouterr()
    client = _ScriptedClient()
    response = PdfStreamResponse.for_opened(_failing_close(client))

    with pytest.raises(ClientDisconnect):
        anyio.run(lambda: _drive(response, spec_version="2.4", fail_on=0))

    assert client.body.closed
    out = capsys.readouterr().out
    assert CLOSE_CANARY not in out
    records = [json.loads(line) for line in out.splitlines()]
    assert [(r["event"], r["error_type"]) for r in records] == [
        ("關掉 PDF 的連線時出錯", "_CloseFailedError")
    ]


def test_a_failing_close_does_not_hide_why_building_the_response_failed(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    # 審查 W6：組回應出錯、路由關連線又出錯：記下的失敗原因還是組回應那個錯，不是關連線的錯。
    configure_logging()
    capsys.readouterr()
    client = _ScriptedClient()

    def open_pdf(_viewer: MemberViewer, _pdf_file_id: uuid.UUID) -> OpenedPdf:
        return _failing_close(client)

    def broken_headers(_filename: str, _size: int) -> dict[str, str]:
        raise RuntimeError("組標頭時出錯")

    monkeypatch.setattr(uploads_api, "pdf_content_headers", broken_headers)
    app = create_app(readiness_check=lambda: True)
    routes = replace(upload_routes_unavailable(), unavailable=None, open_pdf=open_pdf)
    install_upload_routes(app, routes, FakeAuth().routes())
    http = TestClient(app, base_url=ORIGIN, raise_server_exceptions=False)

    response = http.get(
        f"/api/v1/pdf-files/{ITEM}/content",
        headers={"Cookie": f"{SESSION_COOKIE}={GOOD_TOKEN}"},
        follow_redirects=False,
    )

    assert response.status_code == 500
    assert CLOSE_CANARY not in response.text
    assert client.body.closed
    out = capsys.readouterr().out
    assert CLOSE_CANARY not in out
    records = [json.loads(line) for line in out.splitlines()]
    (closing,) = [r for r in records if r["event"] == "關掉 PDF 的連線時出錯"]
    assert closing["error_type"] == "_CloseFailedError"
    (failed,) = [r for r in records if r["event"] == "請求失敗"]
    assert "RuntimeError" in failed["exception"]
    assert "_CloseFailedError" not in failed["exception"]


def test_the_route_closes_the_body_when_building_the_response_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = _ScriptedClient()

    def open_pdf(_viewer: MemberViewer, _pdf_file_id: uuid.UUID) -> OpenedPdf:
        return _opened(client)

    def broken_headers(_filename: str, _size: int) -> dict[str, str]:
        raise RuntimeError("組標頭時出錯")

    monkeypatch.setattr(uploads_api, "pdf_content_headers", broken_headers)
    app = create_app(readiness_check=lambda: True)
    routes = replace(upload_routes_unavailable(), unavailable=None, open_pdf=open_pdf)
    install_upload_routes(app, routes, FakeAuth().routes())
    http = TestClient(app, base_url=ORIGIN, raise_server_exceptions=False)

    response = http.get(
        f"/api/v1/pdf-files/{ITEM}/content",
        headers={"Cookie": f"{SESSION_COOKIE}={GOOD_TOKEN}"},
        follow_redirects=False,
    )

    assert response.status_code == 500
    assert not response.content.startswith(b"%PDF-")
    assert not client.body.started
    assert client.body.closed


# --- 整組固定的回應標頭 -------------------------------------------------------------------------


def test_the_headers_are_exactly_the_fixed_set() -> None:
    assert pdf_content_headers("report-v2.pdf", 1234) == {
        "Content-Type": "application/pdf",
        "Content-Disposition": (
            "inline; filename=\"report-v2.pdf\"; filename*=UTF-8''report-v2.pdf"
        ),
        "X-Content-Type-Options": "nosniff",
        "Cache-Control": "private, no-store",
        "Content-Length": "1234",
    }


def test_a_chinese_filename_round_trips_through_filename_star() -> None:
    disposition = pdf_content_headers(CHINESE, 1)["Content-Disposition"]
    inline, fallback, encoded = (part.strip() for part in disposition.split(";"))
    assert inline == "inline"
    assert fallback == 'filename="document.pdf"'
    prefix = "filename*=UTF-8''"
    assert encoded.startswith(prefix)
    assert encoded.isascii()
    assert unquote(encoded.removeprefix(prefix), encoding="utf-8") == CHINESE
    assert disposition.isascii()  # 標頭只能放 ASCII；中文只在 filename* 的百分比編碼裡


@pytest.mark.parametrize(
    ("original", "fallback"),
    [
        ("report.pdf", "report.pdf"),
        ("Report 報告.pdf", "Report___.pdf"),
        (CHINESE, "document.pdf"),
        ('a"b\\c;d.pdf', "a_b_c_d.pdf"),
        ("論文", "document"),
        ("..pdf", "document.pdf"),
        ("a\r\nSet-Cookie: x=1.pdf", "a__Set-Cookie__x_1.pdf"),
    ],
)
def test_the_fallback_filename_is_safe_ascii(original: str, fallback: str) -> None:
    assert ascii_filename(original) == fallback


def test_quotes_and_separators_in_the_filename_cannot_break_the_header() -> None:
    disposition = pdf_content_headers('x"; filename="evil.html', 1)["Content-Disposition"]
    # 引號、分號、等號都進不了備用檔名，`filename*` 也全部百分比編碼：只有三段。
    assert disposition.count(";") == 2
    assert disposition.count('"') == 2
    assert disposition.count("filename=") == 1  # 偽造的第二個 filename= 被編碼掉了


def test_line_breaks_in_the_filename_cannot_start_another_header() -> None:
    headers = pdf_content_headers("a\r\nSet-Cookie: x=1\r\n.pdf", 1)
    for name, value in headers.items():
        assert "\r" not in value, name
        assert "\n" not in value, name
    assert headers["Content-Disposition"].count(";") == 2


def test_accept_ranges_is_never_sent() -> None:
    assert "Accept-Ranges" not in pdf_content_headers("a.pdf", 1)


# --- 轉址 ---------------------------------------------------------------------------------------


def test_the_not_found_redirect_has_no_body_and_no_store() -> None:
    response = pdf_redirect(PDF_NOT_FOUND_PATH)
    assert response.status_code == 303
    assert response.body == b""
    assert response.headers["location"] == "/pdf-not-found"
    assert response.headers["cache-control"] == "no-store"
    assert "content-disposition" not in response.headers


@pytest.mark.parametrize(
    "pdf_file_id", [str(ITEM), str(ITEM).upper(), ITEM.hex, f"{{{ITEM}}}", f"urn:uuid:{ITEM}"]
)
def test_the_login_redirect_comes_back_to_this_url(pdf_file_id: str) -> None:
    response = login_redirect(pdf_file_id)
    location = response.headers["location"]
    parts = urlsplit(location)
    assert parts.path == LOGIN_PATH
    (back,) = parse_qs(parts.query)["next"]
    assert safe_next_path(back) == back  # 站內路徑、只有可印出的 ASCII
    assert back == f"/api/v1/pdf-files/{ITEM}/content"  # 正規化的寫法，不是送來的字
    assert response.status_code == 303
    assert response.body == b""
    assert response.headers["cache-control"] == "no-store"


@pytest.mark.parametrize("pdf_file_id", ["not-a-uuid", "論文", "a/b?c=d", "..", "%2e%2e", ""])
def test_the_login_redirect_for_an_id_that_is_not_a_uuid_has_no_next(pdf_file_id: str) -> None:
    response = login_redirect(pdf_file_id)
    assert response.headers["location"] == LOGIN_PATH
    assert response.status_code == 303
    assert response.body == b""
    assert response.headers["cache-control"] == "no-store"


def test_the_login_redirect_for_a_real_id_is_exactly_this_url() -> None:
    location = login_redirect(str(ITEM)).headers["location"]
    assert location == f"/login?next=%2Fapi%2Fv1%2Fpdf-files%2F{ITEM}%2Fcontent"


# --- 全站安全標頭的例外 -------------------------------------------------------------------------


def test_security_headers_do_not_overwrite_the_pdf_response() -> None:
    response = Response(headers=pdf_content_headers("a.pdf", 1))
    response.headers["Content-Security-Policy"] = "sandbox-not-used"
    apply_security_headers(response, f"/api/v1/pdf-files/{ITEM}/content")
    assert response.headers["content-security-policy"] == "sandbox-not-used"
    assert response.headers["cache-control"] == "private, no-store"
    # 它沒有的照樣補上。
    for name, value in security_headers().items():
        if name != "Content-Security-Policy":
            assert response.headers[name] == value


@pytest.mark.parametrize(
    "path",
    [None, "/api/v1/pdf-files/x", f"/api/v1/pdf-files/{ITEM}/content/more", "/api/v1/library"],
)
def test_security_headers_still_overwrite_everything_else(path: str | None) -> None:
    response = Response()
    response.headers["Content-Security-Policy"] = "something-else"
    apply_security_headers(response, path)
    assert (
        response.headers["content-security-policy"] == security_headers()["Content-Security-Policy"]
    )
