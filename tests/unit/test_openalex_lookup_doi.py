"""OpenAlex 用 DOI 查單篇（`OpenAlexSource.lookup_doi`，Story 6.4a、ADR-0082）。

`httpx2.MockTransport`，不連網路：請求只有 `GET /works` 加 DOI 篩選、找到、沒有、DOI 不一致當沒有、
重試、額度、雙引號的 DOI 不送出。回應都是這裡自己造的。
"""

import json
from collections.abc import Callable, Iterator
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any
from urllib.parse import parse_qsl, urlsplit

import httpx2
import pytest
import stamina

from radar.adapters.openalex import OpenAlexSource
from radar.domain.domain_config import OpenAlexConfig
from radar.domain.raw_records import PaperSourceError, QuotaReachedError, RawSource

FAKE_KEY = "test-key"
NOW = datetime(2026, 12, 17, 3, 0, tzinfo=UTC)
DOI = "10.1234/test.0001"
COST_HEADERS = {
    "x-ratelimit-cost-usd": "0.0001",
    "x-ratelimit-remaining-usd": "0.9871",
    "x-ratelimit-limit-usd": "1",
}

type Handler = Callable[[httpx2.Request], httpx2.Response]


def _config() -> OpenAlexConfig:
    return OpenAlexConfig.model_validate(
        {
            "base_url": "https://api.openalex.example",
            "per_page": 100,
            "requests_per_second": 5,
            "timeout_seconds": 30,
            "retry": {
                "attempts": 3,
                "wait_initial_seconds": 1,
                "wait_max_seconds": 30,
                "wait_jitter_seconds": 0,
                "retry_after_max_seconds": 120,
            },
            "quota": {
                "daily_budget_usd": "1.0",
                "stop_at_ratio": "0.8",
                "default_request_cost_usd": "0.0001",
            },
        }
    )


def _work(number: int, doi: str | None) -> dict[str, Any]:
    return {
        "id": f"https://openalex.org/W{number}",
        "doi": None if doi is None else f"https://doi.org/{doi}",
        "title": f"論文 {number}",
    }


def _body(results: list[Any]) -> bytes:
    return json.dumps({"meta": {"count": len(results)}, "results": results}, indent=1).encode()


def _ok(results: list[Any], headers: dict[str, str] | None = None) -> httpx2.Response:
    return httpx2.Response(200, content=_body(results), headers=headers or COST_HEADERS)


def _sequence(responses: list[httpx2.Response | Exception], seen: list[httpx2.Request]) -> Handler:
    def handler(request: httpx2.Request) -> httpx2.Response:
        seen.append(request)
        item = responses.pop(0)
        if isinstance(item, Exception):
            raise item
        return item

    return handler


def _source(handler: Handler, **kwargs: Any) -> OpenAlexSource:
    kwargs.setdefault("sleep", lambda _seconds: None)
    return OpenAlexSource(
        FAKE_KEY,
        _config(),
        transport=httpx2.MockTransport(handler),
        clock=lambda: NOW,
        **kwargs,
    )


@pytest.fixture(autouse=True)
def _no_retry_wait() -> Iterator[None]:
    with stamina.set_testing(True, attempts=100, cap=True):
        yield


def _params(request: httpx2.Request) -> dict[str, str]:
    return dict(parse_qsl(urlsplit(str(request.url)).query))


def test_sends_get_works_with_only_a_quoted_doi_filter_and_the_key() -> None:
    seen: list[httpx2.Request] = []

    _source(_sequence([_ok([])], seen)).lookup_doi(DOI)

    [request] = seen
    assert request.method == "GET"
    assert urlsplit(str(request.url)).path == "/works"
    assert _params(request) == {"filter": f'doi:"{DOI}"', "api_key": FAKE_KEY}


@pytest.mark.parametrize("doi", ["10.1234/a,b", "10.1234/a+b", "10.1234/a|b", "10.1234/a&b#c"])
def test_special_characters_stay_inside_the_quoted_filter_value(doi: str) -> None:
    seen: list[httpx2.Request] = []

    _source(_sequence([_ok([])], seen)).lookup_doi(doi)

    assert _params(seen[0])["filter"] == f'doi:"{doi}"'


def test_non_ascii_doi_is_sent_as_utf8_percent_encoding() -> None:
    seen: list[httpx2.Request] = []
    doi = "10.1234/café-ü"

    _source(_sequence([_ok([])], seen)).lookup_doi(doi)

    [request] = seen
    assert b"caf%C3%A9-%C3%BC" in request.url.raw_path
    assert _params(request)["filter"] == f'doi:"{doi}"'


def test_lookups_share_the_journal_fetch_throttle() -> None:
    # 單篇查詢和抓期刊走同一個 `_send`：同一個物件上，離上一個請求不到 1 / 每秒個數 就先等。
    slept: list[float] = []
    now = [0.0]
    source = _source(
        _sequence([_ok([]), _ok([])], []), sleep=slept.append, monotonic=lambda: now[0]
    )

    source.lookup_doi(DOI)
    now[0] = 0.05
    source.lookup_doi(DOI)

    assert slept == [pytest.approx(0.15)]


def test_doi_with_a_double_quote_is_not_sent_and_counts_as_not_found() -> None:
    seen: list[httpx2.Request] = []

    found = _source(_sequence([], seen)).lookup_doi('10.1234/a"b')

    assert seen == []
    assert found.record is None
    assert found.calls == ()


def test_not_normalized_doi_is_rejected_before_sending() -> None:
    seen: list[httpx2.Request] = []

    with pytest.raises(ValueError, match="正規化"):
        _source(_sequence([], seen)).lookup_doi("https://doi.org/10.1234/X")
    assert seen == []


def test_found_returns_the_raw_slice_of_the_matching_work() -> None:
    body = _body([_work(7, "10.1234/TEST.0001")])

    found = _source(_sequence([httpx2.Response(200, content=body)], [])).lookup_doi(DOI)

    assert found.record is not None
    assert found.record.source is RawSource.OPENALEX
    assert found.record.external_key == "W7"
    assert found.record.content in body
    assert json.loads(found.record.content) == _work(7, "10.1234/TEST.0001")
    assert found.record.fetched_at == NOW
    [call] = found.calls
    assert (call.operation, call.http_status) == ("lookup_doi", 200)


def test_first_work_with_the_same_doi_wins_and_others_are_ignored() -> None:
    results = [_work(1, "10.1234/other"), {"no": "id"}, _work(2, DOI), _work(3, DOI)]

    found = _source(_sequence([_ok(results)], [])).lookup_doi(DOI)

    assert found.record is not None
    assert found.record.external_key == "W2"


def test_empty_results_are_not_found() -> None:
    found = _source(_sequence([_ok([])], [])).lookup_doi(DOI)

    assert found.record is None
    assert [call.http_status for call in found.calls] == [200]


@pytest.mark.parametrize("doi", ["10.1234/test.0002", None, "not a doi"])
def test_a_work_with_another_doi_counts_as_not_found(doi: str | None) -> None:
    work = _work(1, None)
    work["doi"] = doi

    found = _source(_sequence([_ok([work])], [])).lookup_doi(DOI)

    assert found.record is None


@pytest.mark.parametrize("bad_id", [None, "https://openalex.org/A1", "nonsense", 5])
def test_matching_work_without_a_paper_id_is_a_failure(bad_id: Any) -> None:
    work = _work(1, DOI)
    work["id"] = bad_id

    with pytest.raises(PaperSourceError) as caught:
        _source(_sequence([_ok([work])], [])).lookup_doi(DOI)

    assert [call.http_status for call in caught.value.calls] == [200]


def test_retries_like_the_journal_fetch() -> None:
    seen: list[httpx2.Request] = []
    responses: list[httpx2.Response | Exception] = [
        httpx2.Response(503),
        httpx2.ReadTimeout("slow"),
        _ok([_work(1, DOI)]),
    ]

    found = _source(_sequence(responses, seen)).lookup_doi(DOI)

    assert found.record is not None
    assert [call.http_status for call in found.calls] == [503, None, 200]
    assert all(call.operation == "lookup_doi" for call in found.calls)


def test_retries_exhausted_raise_with_every_call() -> None:
    responses: list[httpx2.Response | Exception] = [httpx2.Response(500) for _ in range(3)]

    with pytest.raises(PaperSourceError) as caught:
        _source(_sequence(responses, [])).lookup_doi(DOI)

    assert type(caught.value) is PaperSourceError
    assert [call.http_status for call in caught.value.calls] == [500, 500, 500]
    assert FAKE_KEY not in str(caught.value)


def test_quota_reported_as_used_up_stops_retrying() -> None:
    seen: list[httpx2.Request] = []
    used_up = {
        "x-ratelimit-cost-usd": "0",
        "x-ratelimit-remaining-usd": "0",
        "x-ratelimit-limit-usd": "1",
    }

    with pytest.raises(QuotaReachedError) as caught:
        _source(_sequence([httpx2.Response(429, headers=used_up), _ok([])], seen)).lookup_doi(DOI)

    assert len(seen) == 1
    [call] = caught.value.calls
    assert call.remaining_usd == Decimal(0)
    assert call.operation == "lookup_doi"


def test_body_that_is_not_a_result_list_is_a_failure() -> None:
    with pytest.raises(PaperSourceError, match="results"):
        _source(_sequence([httpx2.Response(200, content=b'{"meta": {}}')], [])).lookup_doi(DOI)
