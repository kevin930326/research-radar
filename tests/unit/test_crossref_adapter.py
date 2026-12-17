"""Crossref adapter（`httpx2.MockTransport`，不連網路；Story 6.4a、ADR-0082）：DOI 編碼、找到、404、
重試（429 帶 Retry-After、5xx、逾時）、轉址不跟、200 也要驗（形狀、大小、DOI）、每次嘗試的紀錄、
User-Agent 與不帶聯絡方式、節流、摘要與全文連結不進日誌。

回應都是這裡自己造的書目（假的 DOI 與標題），不含任何真的摘要或全文。
"""

import json
import logging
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

from radar.adapters.crossref import CrossrefSource, RetryableCrossrefError, work_path
from radar.domain.domain_config import CrossrefConfig
from radar.domain.raw_records import PaperSourceError, RawSource
from radar.entrypoints.logging_config import configure_logging

NOW = datetime(2026, 12, 17, 3, 0, tzinfo=UTC)
DOI = "10.1234/test.0001"
ABSTRACT_SENTINEL = "SENTINEL-ABSTRACT-TEXT"
LINK_SENTINEL = "SENTINEL-LINK-TARGET"

type Handler = Callable[[httpx2.Request], httpx2.Response]


def _config(**changes: Any) -> CrossrefConfig:
    values: dict[str, Any] = {
        "base_url": "https://api.crossref.example",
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
    ],
)
def test_doi_is_percent_encoded_as_one_path_segment(doi: str, encoded: str) -> None:
    seen: list[httpx2.Request] = []
    source = _source(_sequence([_ok(_work_body(doi))], seen))

    found = source.lookup_doi(doi)

    assert work_path(doi) == f"/works/{encoded}"
    [request] = seen
    assert request.url.raw_path == f"/works/{encoded}".encode()
    assert request.url.host == "api.crossref.example"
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

    assert [urlsplit(str(request.url)).hostname for request in seen] == ["api.crossref.example"]
    assert caught.value.reason == f"HTTP {status}"


# --- 200 也要驗 ---------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("content", "reason"),
    [
        (b"\xff\xfe", "UTF-8"),
        (b"<html>busy</html>", "JSON"),
        (b"[]", "JSON 物件"),
        (json.dumps({"status": "error", "message-type": "work", "message": {}}).encode(), "work"),
        (json.dumps({"status": "ok", "message-type": "work-list", "message": {}}).encode(), "work"),
        (json.dumps({"status": "ok", "message-type": "work", "message": []}).encode(), "message"),
        (json.dumps({"status": "ok", "message-type": "work"}).encode(), "message"),
        (_work_body(doi="10.1234/other"), "DOI"),
        (json.dumps({"status": "ok", "message-type": "work", "message": {}}).encode(), "DOI"),
        (_work_body(DOI=None), "DOI"),
    ],
)
def test_200_with_a_wrong_shape_is_a_failure(content: bytes, reason: str) -> None:
    seen: list[httpx2.Request] = []

    with pytest.raises(PaperSourceError) as caught:
        _source(_sequence([_ok(content), _ok()], seen)).lookup_doi(DOI)

    assert reason in caught.value.reason
    assert len(seen) == 1
    assert [call.http_status for call in caught.value.calls] == [200]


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
    def handler(_request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(200, content=b"{}", headers={"Content-Length": "999999"})

    with pytest.raises(PaperSourceError, match="回應太大"):
        _source(handler).lookup_doi(DOI)


# --- 節流 ---------------------------------------------------------------------------------------


def test_requests_are_throttled_to_the_configured_rate() -> None:
    slept: list[float] = []
    clock = iter([0.0, 0.25, 1.0])
    source = _source(
        _sequence([_ok(), _ok()], []), sleep=slept.append, monotonic=lambda: next(clock)
    )

    source.lookup_doi(DOI)
    source.lookup_doi(DOI)

    assert slept == [0.75]


# --- 摘要與全文連結不進日誌 ---------------------------------------------------------------------


def test_abstract_and_links_never_reach_logs_or_errors(
    capsys: pytest.CaptureFixture[str], caplog: pytest.LogCaptureFixture
) -> None:
    configure_logging()
    caplog.set_level(logging.DEBUG)
    responses: list[httpx2.Response | Exception] = [
        httpx2.Response(503),
        _ok(),
        _ok(_work_body(doi="10.1234/other")),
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
