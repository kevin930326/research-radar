"""Crossref adapter（`httpx2.MockTransport`，不連網路；Story 6.4a、ADR-0082）：DOI 編碼、找到、404、
重試（429 帶 Retry-After、5xx、逾時）、`Retry-After` 跨查詢有效、轉址不跟、200 也要驗（大小、
是 JSON；形狀與 DOI 由解析驗，AD-25 先存再驗）、每次嘗試的紀錄、User-Agent 與不帶聯絡方式、不收
壓縮、節流與同時只有一個請求、摘要與全文連結不進日誌。

回應都是這裡自己造的書目（假的 DOI 與標題），不含任何真的摘要或全文。
"""

import json
import logging
import threading
import time
from collections.abc import Callable, Iterator
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any
from urllib.parse import urlsplit

import httpx2
import pytest
import stamina
from structlog.testing import capture_logs

from radar.adapters.crossref import (
    MAX_JSON_DEPTH,
    CrossrefSource,
    RetryableCrossrefError,
    work_path,
)
from radar.domain.domain_config import CROSSREF_API_BASE_URL, CrossrefConfig
from radar.domain.raw_records import PaperSourceError, RawSource
from radar.entrypoints.logging_config import configure_logging

NOW = datetime(2026, 12, 17, 3, 0, tzinfo=UTC)
DOI = "10.1234/test.0001"
ABSTRACT_SENTINEL = "SENTINEL-ABSTRACT-TEXT"
LINK_SENTINEL = "SENTINEL-LINK-TARGET"
ONE_DAY = 86_400.0

type Handler = Callable[[httpx2.Request], httpx2.Response]


def _config(**changes: Any) -> CrossrefConfig:
    values: dict[str, Any] = {
        "base_url": CROSSREF_API_BASE_URL,
        "requests_per_second": 1,
        "timeout_seconds": 20,
        "max_response_bytes": 4096,
        "user_agent": "doi-lookup/1.0",
        "retry": {
            "attempts": 3,
            "wait_initial_seconds": 1,
            "wait_max_seconds": 30,
            "wait_jitter_seconds": 0,
            "retry_after_max_seconds": 120,
        },
    }
    values.update(changes)
    return CrossrefConfig.model_validate(values)


def _work_body(doi: str = DOI, **message: Any) -> bytes:
    body = {
        "status": "ok",
        "message-type": "work",
        "message-version": "1.0.0",
        "message": {
            "DOI": doi,
            "title": ["A Test Title"],
            "abstract": f"<jats:p>{ABSTRACT_SENTINEL}</jats:p>",
            "link": [{"URL": f"https://publisher.example/{LINK_SENTINEL}"}],
            **message,
        },
    }
    return json.dumps(body).encode()


HOST = urlsplit(CROSSREF_API_BASE_URL).hostname


class FakeClock:
    """假的 monotonic 時鐘：`sleep` 讓時間往前走、記下秒數。"""

    def __init__(self) -> None:
        self.now = 0.0
        self.slept: list[float] = []

    def monotonic(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.slept.append(seconds)
        self.now += seconds


def _ok(content: bytes | None = None, **headers: str) -> httpx2.Response:
    return httpx2.Response(
        200, content=_work_body() if content is None else content, headers=headers
    )


def _sequence(responses: list[httpx2.Response | Exception], seen: list[httpx2.Request]) -> Handler:
    def handler(request: httpx2.Request) -> httpx2.Response:
        seen.append(request)
        item = responses.pop(0)
        if isinstance(item, Exception):
            raise item
        return item

    return handler


def _source(
    handler: Handler, *, config: CrossrefConfig | None = None, **kwargs: Any
) -> CrossrefSource:
    kwargs.setdefault("sleep", lambda _seconds: None)
    kwargs.setdefault("clock", lambda: NOW)
    return CrossrefSource(config or _config(), transport=httpx2.MockTransport(handler), **kwargs)


@pytest.fixture(autouse=True)
def _no_retry_wait() -> Iterator[None]:
    with stamina.set_testing(True, attempts=100, cap=True):
        yield


@pytest.fixture
def waits(monkeypatch: pytest.MonkeyPatch) -> Iterator[list[float]]:
    """關掉 stamina 的測試模式，攔下 sleep、只記秒數（節流用注入的 sleep，不會記到這裡）。"""
    slept: list[float] = []
    monkeypatch.setattr(time, "sleep", slept.append)
    with stamina.set_testing(False):
        yield slept


# --- DOI 編碼 -----------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("doi", "encoded"),
    [
        ("10.1234/abc", "10.1234%2Fabc"),
        ("10.1002/(sici)1097-4571", "10.1002%2F%28sici%291097-4571"),
        ("10.1234/a<b>c", "10.1234%2Fa%3Cb%3Ec"),
        ("10.1234/a#b", "10.1234%2Fa%23b"),
        ("10.1234/a?b=c", "10.1234%2Fa%3Fb%3Dc"),
        ("10.1234/a%2fb", "10.1234%2Fa%252fb"),
        ("10.1234/../../members", "10.1234%2F..%2F..%2Fmembers"),
        ("10.1234/a;b&c+d", "10.1234%2Fa%3Bb%26c%2Bd"),
        ("10.1234/café-ü", "10.1234%2Fcaf%C3%A9-%C3%BC"),
    ],
)
def test_doi_is_percent_encoded_as_one_path_segment(doi: str, encoded: str) -> None:
    seen: list[httpx2.Request] = []
    source = _source(_sequence([_ok(_work_body(doi))], seen))

    found = source.lookup_doi(doi)

    assert work_path(doi) == f"/works/{encoded}"
    [request] = seen
    assert request.url.raw_path == f"/works/{encoded}".encode()
    assert request.url.host == HOST
    assert request.url.query == b""
    assert found.record is not None
    assert found.record.external_key == doi


def test_not_normalized_doi_is_rejected_before_sending() -> None:
    seen: list[httpx2.Request] = []
    source = _source(_sequence([], seen))

    for bad in ("10.1234/ABC", " 10.1234/abc", "https://doi.org/10.1234/abc", "not a doi"):
        with pytest.raises(ValueError, match="正規化"):
            source.lookup_doi(bad)
    assert seen == []


# --- 找到、沒有 ---------------------------------------------------------------------------------


def test_found_returns_the_whole_body_and_one_free_call() -> None:
    body = _work_body()
    seen: list[httpx2.Request] = []

    found = _source(_sequence([_ok(body)], seen)).lookup_doi(DOI)

    assert found.record is not None
    assert found.record.source is RawSource.CROSSREF
    assert found.record.external_key == DOI
    assert found.record.content == body
    assert found.record.fetched_at == NOW
    [call] = found.calls
    assert (call.source, call.operation, call.http_status) == (RawSource.CROSSREF, "get_work", 200)
    assert call.cost_usd == Decimal(0)
    assert call.remaining_usd is None
    assert call.limit_usd is None


def test_request_has_a_generic_user_agent_and_no_contact() -> None:
    seen: list[httpx2.Request] = []

    _source(_sequence([_ok()], seen)).lookup_doi(DOI)

    [request] = seen
    assert request.method == "GET"
    assert request.headers["user-agent"] == "doi-lookup/1.0"
    # 不收壓縮的回應：大小上限數的就是實際收到的位元組。
    assert request.headers["accept-encoding"] == "identity"
    sent = str(request.url) + " ".join(f"{k}:{v}" for k, v in request.headers.items())
    assert "mailto" not in sent.lower()
    assert "@" not in sent
    assert "authorization" not in {name.lower() for name in request.headers}


def test_404_is_not_found_not_an_error() -> None:
    seen: list[httpx2.Request] = []

    found = _source(_sequence([httpx2.Response(404, text="Resource not found.")], seen)).lookup_doi(
        DOI
    )

    assert found.record is None
    assert [call.http_status for call in found.calls] == [404]
    assert len(seen) == 1


# --- 重試 ---------------------------------------------------------------------------------------


def test_429_with_retry_after_waits_that_long(waits: list[float]) -> None:
    seen: list[httpx2.Request] = []
    responses: list[httpx2.Response | Exception] = [
        httpx2.Response(429, headers={"Retry-After": "7"}),
        _ok(),
    ]

    found = _source(_sequence(responses, seen)).lookup_doi(DOI)

    assert waits == [7.0]
    assert [call.http_status for call in found.calls] == [429, 200]
    assert found.record is not None


def test_retry_after_over_the_cap_stops_without_resending(waits: list[float]) -> None:
    seen: list[httpx2.Request] = []
    responses: list[httpx2.Response | Exception] = [
        httpx2.Response(429, headers={"Retry-After": "86400"}),
        _ok(),
    ]

    with pytest.raises(PaperSourceError) as caught:
        _source(_sequence(responses, seen)).lookup_doi(DOI)

    assert len(seen) == 1
    assert waits == []
    assert "86400" in caught.value.reason
    assert [call.http_status for call in caught.value.calls] == [429]


def test_backoff_follows_retry_after_up_to_the_cap() -> None:
    source = _source(_sequence([], []))

    assert source._backoff(RetryableCrossrefError("HTTP 429", retry_after=7)) == 7
    assert source._backoff(RetryableCrossrefError("HTTP 429")) is True
    assert source._backoff(RetryableCrossrefError("HTTP 429", retry_after=500)) is False
    assert source._backoff(PaperSourceError("HTTP 400")) is False


@pytest.mark.parametrize("status", [500, 502, 503])
def test_5xx_is_retried(status: int) -> None:
    seen: list[httpx2.Request] = []

    found = _source(_sequence([httpx2.Response(status), _ok()], seen)).lookup_doi(DOI)

    assert [call.http_status for call in found.calls] == [status, 200]
    assert found.record is not None


@pytest.mark.parametrize(
    "error",
    [
        httpx2.ReadTimeout("slow"),
        httpx2.ConnectTimeout("no route"),
        httpx2.ConnectError("refused"),
    ],
)
def test_timeouts_and_connection_errors_are_retried_and_recorded(error: Exception) -> None:
    seen: list[httpx2.Request] = []

    found = _source(_sequence([error, _ok()], seen)).lookup_doi(DOI)

    assert [call.http_status for call in found.calls] == [None, 200]
    assert all(call.cost_usd == 0 for call in found.calls)


def test_retries_exhausted_raise_with_every_call() -> None:
    seen: list[httpx2.Request] = []
    responses: list[httpx2.Response | Exception] = [httpx2.Response(503) for _ in range(3)]

    with pytest.raises(PaperSourceError) as caught:
        _source(_sequence(responses, seen)).lookup_doi(DOI)

    assert len(seen) == 3
    assert [call.http_status for call in caught.value.calls] == [503, 503, 503]
    assert "HTTP 503" in caught.value.reason
    assert DOI not in str(caught.value)


@pytest.mark.parametrize("status", [400, 401, 403, 410])
def test_other_4xx_fail_without_retry(status: int) -> None:
    seen: list[httpx2.Request] = []

    with pytest.raises(PaperSourceError) as caught:
        _source(_sequence([httpx2.Response(status), _ok()], seen)).lookup_doi(DOI)

    assert len(seen) == 1
    assert caught.value.reason == f"HTTP {status}"
    assert [call.http_status for call in caught.value.calls] == [status]


# --- 轉址不跟 -----------------------------------------------------------------------------------


@pytest.mark.parametrize("status", [301, 302, 307, 308])
def test_redirect_to_another_domain_is_not_followed(status: int) -> None:
    seen: list[httpx2.Request] = []
    redirect = httpx2.Response(status, headers={"Location": "https://elsewhere.example/works/x"})

    with pytest.raises(PaperSourceError) as caught:
        _source(_sequence([redirect, _ok()], seen)).lookup_doi(DOI)

    assert [urlsplit(str(request.url)).hostname for request in seen] == [HOST]
    assert caught.value.reason == f"HTTP {status}"


# --- 200 也要驗 ---------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("content", "reason"),
    [
        (b"\xff\xfe", "UTF-8"),
        (b"<html>busy</html>", "JSON"),
        (b"[" * 100_000 + b"]" * 100_000, "巢狀"),
    ],
)
def test_200_that_is_not_utf8_json_is_a_failure(content: bytes, reason: str) -> None:
    seen: list[httpx2.Request] = []

    big_enough = _config(max_response_bytes=1_000_000)

    with pytest.raises(PaperSourceError) as caught:
        _source(_sequence([_ok(content), _ok()], seen), config=big_enough).lookup_doi(DOI)

    assert reason in caught.value.reason
    assert len(seen) == 1
    assert [call.http_status for call in caught.value.calls] == [200]


def _nested(kind: str, depth: int) -> bytes:
    if kind == "list":
        return b"[" * depth + b"]" * depth
    if kind == "mixed":
        # 陣列與物件交替：第 1、3、5… 層是陣列，第 2、4、6… 層是物件。
        opens = [b"[" if level % 2 == 0 else b'{"a": ' for level in range(depth)]
        closes = [b"]" if level % 2 == 0 else b"}" for level in reversed(range(depth))]
        return b"".join(opens) + b"1" + b"".join(closes)
    return b'{"a": ' * depth + b"1" + b"}" * depth


@pytest.mark.parametrize("kind", ["list", "dict", "mixed"])
def test_nesting_limit_is_counted_not_left_to_the_recursion_limit(kind: str) -> None:
    """層數自己數：剛好上限放行、多一層就失敗；不管平台的遞迴上限多大，結果都一樣。"""
    seen: list[httpx2.Request] = []
    at_limit = _source(_sequence([_ok(_nested(kind, MAX_JSON_DEPTH))], seen)).lookup_doi(DOI)

    assert at_limit.record is not None

    with pytest.raises(PaperSourceError) as caught:
        _source(_sequence([_ok(_nested(kind, MAX_JSON_DEPTH + 1)), _ok()], seen)).lookup_doi(DOI)

    assert "巢狀" in caught.value.reason
    assert [call.http_status for call in caught.value.calls] == [200]

    # 上限直接寫數字（不從常數推）：100 層放行、101 層擋下。
    hundred = _source(_sequence([_ok(_nested(kind, 100))], seen)).lookup_doi(DOI)

    assert hundred.record is not None

    with pytest.raises(PaperSourceError) as caught_101:
        _source(_sequence([_ok(_nested(kind, 101)), _ok()], seen)).lookup_doi(DOI)

    assert "巢狀" in caught_101.value.reason
    assert [call.http_status for call in caught_101.value.calls] == [200]


@pytest.mark.parametrize(
    "content",
    [
        b"[]",
        json.dumps({"status": "error", "message-type": "work", "message": {}}).encode(),
        json.dumps({"status": "ok", "message-type": "work-list", "message": {}}).encode(),
        json.dumps({"status": "ok", "message-type": "work", "message": []}).encode(),
        _work_body(doi="10.1234/other"),
        _work_body(DOI=None),
    ],
)
def test_200_json_with_a_wrong_shape_is_returned_as_is_for_storing_first(content: bytes) -> None:
    # AD-25：完整收到、大小合格、是 JSON 的 200 先交出去存，形狀與 DOI 由解析驗。
    seen: list[httpx2.Request] = []

    found = _source(_sequence([_ok(content), _ok()], seen)).lookup_doi(DOI)

    assert found.record is not None
    assert found.record.content == content
    assert found.record.external_key == DOI
    assert len(seen) == 1
    assert [call.http_status for call in found.calls] == [200]


def test_200_with_the_same_doi_in_another_case_is_found() -> None:
    found = _source(_sequence([_ok(_work_body(doi="10.1234/TEST.0001"))], [])).lookup_doi(DOI)

    assert found.record is not None


def test_body_over_the_limit_is_a_failure() -> None:
    big = _work_body(title=["x" * 5000])

    with pytest.raises(PaperSourceError) as caught:
        _source(_sequence([_ok(big)], [])).lookup_doi(DOI)

    assert caught.value.reason == "回應太大"


def test_body_over_the_limit_without_content_length_stops_reading() -> None:
    chunks_read: list[int] = []

    def stream() -> Iterator[bytes]:
        for index in range(100):
            chunks_read.append(index)
            yield b"x" * 1024

    def handler(_request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(200, content=stream())

    with pytest.raises(PaperSourceError) as caught:
        _source(handler).lookup_doi(DOI)

    assert caught.value.reason == "回應太大"
    assert len(chunks_read) < 10


def test_declared_content_length_over_the_limit_fails_before_reading() -> None:
    reads: list[int] = []

    def exploding_body() -> Iterator[bytes]:
        # 一讀就失敗：先讀本文才看標頭的寫法會在這裡出別的錯。
        reads.append(1)
        raise AssertionError("不該讀本文")
        yield b""  # pragma: no cover

    def handler(_request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(200, content=exploding_body(), headers={"Content-Length": "999999"})

    with pytest.raises(PaperSourceError) as caught:
        _source(handler).lookup_doi(DOI)

    assert caught.value.reason == "回應太大"
    assert reads == []
    assert [call.http_status for call in caught.value.calls] == [200]


@pytest.mark.parametrize("encoding", ["gzip", "br", "deflate", "GZIP", " gzip ", "identity, gzip"])
def test_compressed_200_is_a_failure_without_reading_or_retrying(encoding: str) -> None:
    # 對方不理 `Accept-Encoding: identity`、照樣壓縮：不讀本文（不先解壓才數），不重試。
    seen: list[httpx2.Request] = []
    reads: list[int] = []

    def exploding_body() -> Iterator[bytes]:
        reads.append(1)
        raise AssertionError("不該讀本文")
        yield b""  # pragma: no cover

    def handler(request: httpx2.Request) -> httpx2.Response:
        seen.append(request)
        return httpx2.Response(
            200, content=exploding_body(), headers={"Content-Encoding": encoding}
        )

    with pytest.raises(PaperSourceError) as caught:
        _source(handler).lookup_doi(DOI)

    assert caught.value.reason == "回應有壓縮"
    assert reads == []
    assert len(seen) == 1
    assert [call.http_status for call in caught.value.calls] == [200]


@pytest.mark.parametrize("encoding", ["identity", "Identity", " identity ", ""])
def test_identity_or_empty_content_encoding_is_accepted(encoding: str) -> None:
    body = _work_body()

    found = _source(_sequence([_ok(body, **{"Content-Encoding": encoding})], [])).lookup_doi(DOI)

    assert found.record is not None
    assert found.record.content == body


@pytest.mark.parametrize(
    "declared", ["\u00b2".encode("latin-1"), "\u0663".encode(), b" 12 ", b"abc", b"-1"]
)
def test_content_length_that_is_not_ascii_digits_is_ignored_and_the_body_is_counted(
    declared: bytes,
) -> None:
    # `"²".isdigit()` 是 True、`int("²")` 會丟 ValueError：只收 ASCII 數字，其他的照樣邊讀邊數。
    body = _work_body()

    def handler(_request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(200, content=body, headers=[(b"Content-Length", declared)])

    found = _source(handler).lookup_doi(DOI)

    assert found.record is not None
    assert found.record.content == body


def test_read_timeout_after_the_status_is_recorded_once_and_retried() -> None:
    seen: list[httpx2.Request] = []

    def broken_body() -> Iterator[bytes]:
        raise httpx2.ReadTimeout("slow body")
        yield b""  # pragma: no cover

    responses: list[httpx2.Response | Exception] = [
        httpx2.Response(200, content=broken_body()),
        _ok(),
    ]

    found = _source(_sequence(responses, seen)).lookup_doi(DOI)

    # 收到狀態碼之後才斷的那一次只記一筆（200），不會再多記一筆沒有狀態碼的。
    assert [call.http_status for call in found.calls] == [200, 200]
    assert len(seen) == 2
    assert found.record is not None


def test_retry_after_as_an_http_date_is_followed(waits: list[float]) -> None:
    seen: list[httpx2.Request] = []
    clock = FakeClock()
    responses: list[httpx2.Response | Exception] = [
        httpx2.Response(429, headers={"Retry-After": "Thu, 17 Dec 2026 03:00:09 GMT"}),
        _ok(),
    ]

    found = _source(
        _sequence(responses, seen), sleep=clock.sleep, monotonic=clock.monotonic
    ).lookup_doi(DOI)

    assert len(waits) == 1
    assert 0 < waits[0] <= 9
    assert [call.http_status for call in found.calls] == [429, 200]


# --- Retry-After 跨查詢有效 ---------------------------------------------------------------------


def test_retry_after_carries_over_to_the_next_doi() -> None:
    seen: list[httpx2.Request] = []
    clock = FakeClock()
    responses: list[httpx2.Response | Exception] = [
        httpx2.Response(429, headers={"Retry-After": "30"}),
        _ok(_work_body("10.1234/next")),
    ]
    one_attempt = _config(
        retry={
            "attempts": 1,
            "wait_initial_seconds": 1,
            "wait_max_seconds": 30,
            "wait_jitter_seconds": 0,
            "retry_after_max_seconds": 120,
        }
    )
    source = _source(
        _sequence(responses, seen),
        config=one_attempt,
        sleep=clock.sleep,
        monotonic=clock.monotonic,
    )

    with pytest.raises(PaperSourceError):
        source.lookup_doi(DOI)
    found = source.lookup_doi("10.1234/next")

    # 第二個 DOI 也等到對方要求的時間才送（不是只等節流的 1 秒）。
    assert clock.slept == [30.0]
    assert len(seen) == 2
    assert found.record is not None


def test_retry_after_over_the_cap_blocks_the_next_doi_without_sending() -> None:
    seen: list[httpx2.Request] = []
    clock = FakeClock()
    responses: list[httpx2.Response | Exception] = [
        httpx2.Response(429, headers={"Retry-After": "86400"}),
        _ok(_work_body("10.1234/next")),
    ]
    source = _source(_sequence(responses, seen), sleep=clock.sleep, monotonic=clock.monotonic)

    with pytest.raises(PaperSourceError):
        source.lookup_doi(DOI)
    with pytest.raises(PaperSourceError) as caught:
        source.lookup_doi("10.1234/next")

    assert len(seen) == 1
    assert caught.value.calls == ()
    assert clock.slept == []

    # 時間到了之後照常送。
    clock.now = 86400.0
    found = source.lookup_doi("10.1234/next")

    assert len(seen) == 2
    assert found.record is not None


@pytest.mark.parametrize("retry_after", ["1000000000", "9" * 400])
def test_huge_retry_after_blocks_at_most_one_day(retry_after: str) -> None:
    # `"9" * 400` 轉成 float 是 inf。記住的時間截成 1 天：之後可以再送，物件不會永遠不送。
    seen: list[httpx2.Request] = []
    clock = FakeClock()
    responses: list[httpx2.Response | Exception] = [
        httpx2.Response(429, headers={"Retry-After": retry_after}),
        _ok(_work_body("10.1234/next")),
    ]
    source = _source(_sequence(responses, seen), sleep=clock.sleep, monotonic=clock.monotonic)

    with pytest.raises(PaperSourceError) as first:
        source.lookup_doi(DOI)
    assert [call.http_status for call in first.value.calls] == [429]

    # 1 天內：不送。
    clock.now = ONE_DAY - 121
    with pytest.raises(PaperSourceError) as blocked:
        source.lookup_doi("10.1234/next")
    assert blocked.value.calls == ()
    assert len(seen) == 1

    # 1 天後：照常送。
    clock.now = ONE_DAY
    found = source.lookup_doi("10.1234/next")

    assert len(seen) == 2
    assert found.record is not None
    assert clock.slept == []


# --- 節流與同時一個 -----------------------------------------------------------------------------


def test_lock_is_held_while_a_request_is_in_flight() -> None:
    held: list[bool] = []
    source: CrossrefSource | None = None

    def handler(_request: httpx2.Request) -> httpx2.Response:
        assert source is not None
        # 請求在路上時鎖是拿著的：另一條執行緒拿不到、送不出第二個請求。
        free = source._lock.acquire(blocking=False)
        if free:
            source._lock.release()
        held.append(not free)
        return _ok()

    source = _source(handler)
    source.lookup_doi(DOI)

    assert held == [True]
    assert not source._lock.locked()


class ArrivalLock:
    """包住真的鎖：有人要拿鎖時先發出「到了」的訊號（測試用來知道第二條執行緒已經在等）。"""

    def __init__(self, arrived: threading.Event) -> None:
        self._lock = threading.Lock()
        self._arrived = arrived

    def __enter__(self) -> bool:
        if self._lock.locked():
            self._arrived.set()
        return self._lock.__enter__()

    def __exit__(self, *args: Any) -> None:
        self._lock.__exit__(*args)

    def locked(self) -> bool:
        return self._lock.locked()


def test_two_threads_never_have_two_requests_in_flight() -> None:
    arrived = threading.Event()
    in_flight = 0
    most = 0
    guard = threading.Lock()
    others: list[threading.Thread] = []
    source: CrossrefSource | None = None

    def handler(_request: httpx2.Request) -> httpx2.Response:
        nonlocal in_flight, most
        with guard:
            in_flight += 1
            most = max(most, in_flight)
            if in_flight > 1:
                arrived.set()  # 沒有鎖時：第二個請求真的送進來了
        assert source is not None
        if not others:
            # 第一個請求還在路上：另一條執行緒也來查。有鎖時它會停在鎖前面（ArrivalLock 發訊號），
            # 沒有鎖時它會直接送進來（上面發訊號）。兩種都不用固定等。
            other = threading.Thread(target=source.lookup_doi, args=(DOI,))
            others.append(other)
            other.start()
            assert arrived.wait(timeout=10)
        with guard:
            in_flight -= 1
        return _ok()

    source = _source(handler)
    source._lock = ArrivalLock(arrived)  # type: ignore[assignment]
    source.lookup_doi(DOI)
    others[0].join(timeout=10)

    assert not others[0].is_alive()
    assert most == 1


# --- 節流 ---------------------------------------------------------------------------------------


def test_requests_are_throttled_to_the_configured_rate() -> None:
    clock = FakeClock()
    source = _source(_sequence([_ok(), _ok()], []), sleep=clock.sleep, monotonic=clock.monotonic)

    source.lookup_doi(DOI)
    clock.now = 0.25
    source.lookup_doi(DOI)

    assert clock.slept == [0.75]


# --- 摘要與全文連結不進日誌 ---------------------------------------------------------------------


def test_abstract_and_links_never_reach_logs_or_errors(
    capsys: pytest.CaptureFixture[str], caplog: pytest.LogCaptureFixture
) -> None:
    configure_logging()
    caplog.set_level(logging.DEBUG)
    responses: list[httpx2.Response | Exception] = [
        httpx2.Response(503),
        _ok(),
        httpx2.Response(400, content=_work_body()),
    ]
    source = _source(_sequence(responses, []))

    with capture_logs() as logs:
        found = source.lookup_doi(DOI)
        with pytest.raises(PaperSourceError) as caught:
            source.lookup_doi(DOI)

    out = capsys.readouterr()
    text = " ".join(
        [str(logs), caplog.text, out.out, out.err, str(caught.value), repr(found.calls)]
    )
    assert ABSTRACT_SENTINEL not in text
    assert LINK_SENTINEL not in text
