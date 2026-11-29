"""搜尋的查詢向量用自己的、較短的時限與重試（Story 4.1 PR B）：`embed_query` 照 `query_api`，
`embed_documents` 照原本的 `api`，兩者互不影響；設定只准比背景向量化短或少（讀檔時擋）。

`httpx2.MockTransport` 與假的單調時鐘（transport 裡往前撥），一個真的請求都不送、不真的等。
account id 與 token 是測試自己編的假值。
"""

import json
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import httpx2
import pytest
import stamina
from pydantic import SecretStr

from radar.adapters.workers_ai import WorkersAiEmbeddingProvider
from radar.config import ConfigError, load_embedding_config, load_settings
from radar.domain.embeddings import (
    EmbeddingAttempt,
    EmbeddingConfig,
    EmbeddingResponseError,
    EmbeddingTransientError,
    WorkersAiApi,
    report_attempts_to,
)
from radar.domain.policy import CloudPolicy, CloudSafeText, ContentSource, clear_for_cloud
from radar.entrypoints.bootstrap import build_embedding_provider
from tests.unit.test_workers_ai_adapter import _envelope, _FakeClock, _Hooks, _vectors

ROOT = Path(__file__).resolve().parents[2]
REAL_ENV = {"RADAR_CONFIG_DIR": str(ROOT / "config")}
FAKE_ACCOUNT = "0123456789abcdef0123456789abcdef"
FAKE_TOKEN = "fake-token-for-tests"
MODEL = "@cf/qwen/qwen3-embedding-0.6b"
DIMENSIONS = 4
BASE_URL = "https://api.cloudflare.example/client/v4"


def _api(*, timeout: float, total: float, attempts: int) -> WorkersAiApi:
    return WorkersAiApi.model_validate(
        {
            "base_url": BASE_URL,
            "timeout_seconds": timeout,
            "total_timeout_seconds": total,
            "retry": {
                "attempts": attempts,
                "wait_initial_seconds": 1,
                "wait_max_seconds": 30,
                "wait_jitter_seconds": 1,
                "retry_after_max_seconds": 120,
            },
        }
    )


# 背景向量化：逾時 30、總時限 100、5 次；查詢：逾時 2、總時限 3、2 次。
DOCUMENT_API = _api(timeout=30, total=100, attempts=5)
QUERY_API = _api(timeout=2, total=3, attempts=2)


@pytest.fixture(autouse=True)
def _no_retry_wait() -> Iterator[None]:
    with stamina.set_testing(True, attempts=100, cap=True):
        yield


def _query(text: str) -> CloudSafeText:
    return clear_for_cloud(text, ContentSource.USER_QUERY, None, CloudPolicy())


def _document(text: str) -> CloudSafeText:
    return clear_for_cloud(text, ContentSource.OPENALEX_ABSTRACT, None, CloudPolicy())


class _Slow503:
    """每次請求花 `seconds` 秒（撥假時鐘）、回 503；記下每次的讀取逾時。"""

    def __init__(self, clock: _FakeClock, seconds: float) -> None:
        self.clock = clock
        self.seconds = seconds
        self.read_timeouts: list[float] = []

    def __call__(self, request: httpx2.Request) -> httpx2.Response:
        self.read_timeouts.append(request.extensions["timeout"]["read"])
        self.clock.now += self.seconds
        return httpx2.Response(503)


def _provider(
    handler: Any, clock: _FakeClock, *, query_api: WorkersAiApi | None = QUERY_API
) -> WorkersAiEmbeddingProvider:
    return WorkersAiEmbeddingProvider(
        SecretStr(FAKE_ACCOUNT),
        SecretStr(FAKE_TOKEN),
        DOCUMENT_API,
        model_id=MODEL,
        dimensions=DIMENSIONS,
        query_api=query_api,
        transport=httpx2.MockTransport(handler),
        monotonic=clock,
    )


def test_query_uses_its_own_attempts_and_read_timeout() -> None:
    # 每次 0.5 秒、都 503：查詢最多 2 次，每次的讀取逾時是 2 秒（不是 30）。
    clock = _FakeClock()
    handler = _Slow503(clock, 0.5)
    hooks = _Hooks()

    with report_attempts_to(hooks.hooks()), pytest.raises(EmbeddingTransientError):
        _provider(handler, clock).embed_query(_query("trust in platforms"))

    assert handler.read_timeouts == [2, 2]
    assert hooks.attempts == [EmbeddingAttempt(sent=True, http_status=503, billable=True)] * 2


def test_query_stops_at_its_own_total_timeout() -> None:
    # 每次 2 秒：第 1 次結束在 2 秒，再等（≥ 1 秒）就到 3 秒的總時限，不再試
    # （背景的總時限是 100 秒，照背景的數字會再試）。
    clock = _FakeClock()
    handler = _Slow503(clock, 2.0)

    with pytest.raises(EmbeddingTransientError) as caught:
        _provider(handler, clock).embed_query(_query("trust in platforms"))

    assert handler.read_timeouts == [2]
    assert "總時限 3 秒" in str(caught.value)
    assert clock.now == 2.0


def test_query_never_runs_past_its_request_limit() -> None:
    # 每次都花滿逾時並失敗：結束時間不超過查詢自己的上限（3＋2 × 2＝7 秒），遠小於背景的 160 秒。
    clock = _FakeClock()

    def handler(request: httpx2.Request) -> httpx2.Response:
        clock.now += request.extensions["timeout"]["read"]
        raise httpx2.ReadTimeout("slow")

    with pytest.raises(EmbeddingTransientError):
        _provider(handler, clock).embed_query(_query("trust in platforms"))

    assert clock.now <= QUERY_API.request_limit_seconds == 7
    assert DOCUMENT_API.request_limit_seconds == 160


def test_documents_keep_the_background_limits() -> None:
    # 同一個 provider 的 embed_documents 照舊：5 次、讀取逾時 30 秒。
    clock = _FakeClock()
    handler = _Slow503(clock, 0.5)

    with pytest.raises(EmbeddingTransientError):
        _provider(handler, clock).embed_documents([_document("an abstract")])

    assert handler.read_timeouts == [30] * 5


def test_without_query_api_the_query_uses_the_background_limits() -> None:
    clock = _FakeClock()
    handler = _Slow503(clock, 0.5)

    with pytest.raises(EmbeddingTransientError):
        _provider(handler, clock, query_api=None).embed_query(_query("trust in platforms"))

    assert handler.read_timeouts == [30] * 5


def test_query_succeeds_within_its_limits() -> None:
    clock = _FakeClock()
    replies = [httpx2.Response(503), httpx2.Response(200, json=_envelope(_vectors(1)))]

    def handler(request: httpx2.Request) -> httpx2.Response:
        assert json.loads(request.content) == {"queries": ["trust in platforms"]}
        return replies.pop(0)

    assert _provider(handler, clock).embed_query(_query("trust in platforms")) == _vectors(1)[0]


def _late_end(clock: _FakeClock, *, late_by: float) -> Any:
    """回 200、完整的 JSON 一塊就送到（時限內），但回應拖了 `late_by` 秒才結束（撥假時鐘）。"""
    body = json.dumps(_envelope(_vectors(1))).encode()

    def stream() -> Iterator[bytes]:
        yield body
        clock.now += late_by

    def handler(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(200, content=stream())

    return handler


def test_query_response_that_ends_after_the_deadline_is_a_timeout() -> None:
    # 審查 M1：JSON 在時限內送完，回應卻在 3 秒的總時限之後才結束：不算成功，當成逾時（不帶狀態碼，
    # 記帳是 unreachable）；不再重試（已經沒有時間）。
    clock = _FakeClock()
    hooks = _Hooks()

    with report_attempts_to(hooks.hooks()), pytest.raises(EmbeddingTransientError) as caught:
        _provider(_late_end(clock, late_by=5), clock).embed_query(_query("trust in platforms"))

    assert caught.value.http_status is None
    assert "總時限" in str(caught.value)
    assert hooks.attempts == [EmbeddingAttempt(sent=True, http_status=None, billable=True)]


def test_query_response_that_ends_within_the_deadline_succeeds() -> None:
    clock = _FakeClock()

    vector = _provider(_late_end(clock, late_by=1), clock).embed_query(_query("trust"))

    assert vector == _vectors(1)[0]


def test_query_slow_trickle_past_the_deadline_has_no_status() -> None:
    # 讀到一半就過總時限（查詢）：一樣不帶狀態碼（回應沒有在時限內讀完＝逾時）。
    clock = _FakeClock()
    body = json.dumps(_envelope(_vectors(1))).encode()

    def trickle() -> Iterator[bytes]:
        for start in range(0, len(body), 8):
            clock.now += 1
            yield body[start : start + 8]

    def handler(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(200, content=trickle())

    hooks = _Hooks()
    with report_attempts_to(hooks.hooks()), pytest.raises(EmbeddingTransientError) as caught:
        _provider(handler, clock).embed_query(_query("trust in platforms"))

    assert caught.value.http_status is None
    assert clock.now == 3
    assert hooks.attempts == [EmbeddingAttempt(sent=True, http_status=None, billable=True)]


def test_documents_response_that_ends_late_is_unchanged() -> None:
    # 背景向量化照舊（審查 M1 只動查詢）：最後一塊在時限內到就照樣成功。
    clock = _FakeClock()
    clock.now = 0

    vectors = _provider(_late_end(clock, late_by=500), clock).embed_documents(
        [_document("an abstract")]
    )

    assert vectors == _vectors(1)


def _broken_after_headers(attempts: list[int]) -> Any:
    """回 200 標頭、送出第一塊之後讀內容時 `ReadTimeout`（假時鐘不動，沒有超過總時限）。"""

    def stream() -> Iterator[bytes]:
        yield b'{"success": true, '
        raise httpx2.ReadTimeout("stalled")

    def handler(request: httpx2.Request) -> httpx2.Response:
        attempts.append(1)
        return httpx2.Response(200, content=stream())

    return handler


def test_query_read_error_after_200_headers_has_no_status() -> None:
    # 2026-11-28 修正（Gemini PR163-sec 1）：查詢收到 200 標頭後讀內容時斷線＝讀回應出錯，
    # 不帶狀態碼（記帳是 unreachable）；兩次嘗試都一樣，最後丟出的錯誤也不帶狀態碼（警告日誌用）。
    # 這裡只斷言 adapter 這一層的兩件：每次嘗試的狀態碼、丟出錯誤的狀態碼；API 回 503、`api_call`
    # 列、`embedding_quota_hold` 清空在 tests/integration/test_paper_search_api.py 的同名情境。
    clock = _FakeClock()
    sent: list[int] = []
    hooks = _Hooks()

    with report_attempts_to(hooks.hooks()), pytest.raises(EmbeddingTransientError) as caught:
        _provider(_broken_after_headers(sent), clock).embed_query(_query("trust in platforms"))

    assert len(sent) == 2
    assert clock.now == 0
    assert hooks.attempts == [EmbeddingAttempt(sent=True, http_status=None, billable=True)] * 2
    assert caught.value.http_status is None


def test_documents_read_error_after_200_headers_keeps_the_status() -> None:
    # 背景向量化不受 2026-11-28 修正影響：讀內容時斷線照舊帶 200（5 次都是）。
    clock = _FakeClock()
    sent: list[int] = []
    hooks = _Hooks()

    with report_attempts_to(hooks.hooks()), pytest.raises(EmbeddingTransientError) as caught:
        _provider(_broken_after_headers(sent), clock).embed_documents([_document("an abstract")])

    assert len(sent) == 5
    assert hooks.attempts == [EmbeddingAttempt(sent=True, http_status=200, billable=True)] * 5
    assert caught.value.http_status == 200


# 收到 200、內容卻不能用的幾種（epic-4e PR B）。回應是測試自己編的假內容。gzip 那一種的內容用
# 串流給：直接給 bytes 時 httpx 在建立回應時就解壓縮、在拿到狀態碼之前就出錯，和真的網路回應
# （收到 200 標頭之後、讀內容時才解不開）不一樣。
UNUSABLE_200: dict[str, Callable[[], httpx2.Response]] = {
    "gzip": lambda: httpx2.Response(
        200, headers={"Content-Encoding": "gzip"}, content=iter([b"not gzip"])
    ),
    "not-json": lambda: httpx2.Response(200, content=b"not json"),
    "envelope": lambda: httpx2.Response(200, json=_envelope(_vectors(1), success=False)),
    "dimensions": lambda: httpx2.Response(
        200, json=_envelope(_vectors(1, DIMENSIONS - 1), shape=None)
    ),
    "zero": lambda: httpx2.Response(200, json=_envelope([[0.0] * DIMENSIONS])),
}


@pytest.mark.parametrize("kind", list(UNUSABLE_200))
def test_query_unusable_200_has_no_status(kind: str) -> None:
    # epic-4e PR B（Kevin 2026-11-29 選 K-4b-1 乙）：查詢收到 200、內容卻不能用：不重試；回報的這次
    # 嘗試與丟出的錯誤都不帶狀態碼（記帳是 unreachable，原本是 200／succeeded），照舊可能計費。
    # `api_call` 的列與 API 回應在 tests/integration 的同名情境。
    clock = _FakeClock()
    sent: list[int] = []
    hooks = _Hooks()

    def handler(request: httpx2.Request) -> httpx2.Response:
        sent.append(1)
        return UNUSABLE_200[kind]()

    with report_attempts_to(hooks.hooks()), pytest.raises(EmbeddingResponseError) as caught:
        _provider(handler, clock).embed_query(_query("trust in platforms"))

    assert len(sent) == 1
    assert hooks.attempts == [EmbeddingAttempt(sent=True, http_status=None, billable=True)]
    assert caught.value.http_status is None


@pytest.mark.parametrize("kind", [kind for kind in UNUSABLE_200 if kind != "zero"])
def test_documents_unusable_200_keeps_the_status(kind: str) -> None:
    # 背景向量化不受 epic-4e PR B 影響：照舊帶 200（全 0 的向量背景照樣回傳，不在這裡）。
    clock = _FakeClock()
    sent: list[int] = []
    hooks = _Hooks()

    def handler(request: httpx2.Request) -> httpx2.Response:
        sent.append(1)
        return UNUSABLE_200[kind]()

    with report_attempts_to(hooks.hooks()), pytest.raises(EmbeddingResponseError) as caught:
        _provider(handler, clock).embed_documents([_document("an abstract")])

    assert len(sent) == 1
    assert hooks.attempts == [EmbeddingAttempt(sent=True, http_status=200, billable=True)]
    assert caught.value.http_status == 200


@pytest.mark.parametrize(
    ("query", "status"), [(True, None), (False, 200)], ids=["query", "documents"]
)
def test_unexpected_error_while_parsing_is_reported_like_unusable_200(
    monkeypatch: pytest.MonkeyPatch, query: bool, status: int | None
) -> None:
    # Codex 審查 epic-4e B H2：解析途中出了不是 EmbeddingError 的錯（例如大回應解碼時
    # MemoryError）：查詢回報的這次嘗試也不帶狀態碼（解析成功才算 200）；背景照舊帶 200。
    # 錯誤原樣丟出。
    def broken(*_args: object, **_kwargs: object) -> list[list[float]]:
        raise MemoryError

    monkeypatch.setattr("radar.adapters.workers_ai._parse_response", broken)
    hooks = _Hooks()
    ok = httpx2.Response(200, json=_envelope(_vectors(1)))
    provider = _provider(lambda request: ok, _FakeClock())

    def call() -> object:
        if query:
            return provider.embed_query(_query("trust in platforms"))
        return provider.embed_documents([_document("an abstract")])

    with report_attempts_to(hooks.hooks()), pytest.raises(MemoryError):
        call()

    assert hooks.attempts == [EmbeddingAttempt(sent=True, http_status=status, billable=True)]


def test_query_api_must_use_the_same_base_url() -> None:
    other = QUERY_API.model_copy(update={"base_url": "https://elsewhere.example/client/v4"})
    with pytest.raises(ValueError, match="base_url"):
        _provider(_Slow503(_FakeClock(), 0), _FakeClock(), query_api=other)


# --- 設定 -------------------------------------------------------------------------------------


def test_shipped_config_has_short_query_limits_and_unchanged_background_limits() -> None:
    config = load_embedding_config(REAL_ENV)

    assert config.query_request is not None
    assert (
        config.query_request.timeout_seconds,
        config.query_request.total_timeout_seconds,
        config.query_request.attempts,
    ) == (2, 3, 2)
    query_api = config.query_api
    assert query_api is not None
    assert (query_api.timeout_seconds, query_api.total_timeout_seconds) == (2, 3)
    assert query_api.retry.attempts == 2
    assert query_api.request_limit_seconds == 7
    # 背景向量化的數字一個都沒變（480 秒、60 秒、5 次）。
    assert (config.api.timeout_seconds, config.api.total_timeout_seconds) == (60, 480)
    assert config.api.retry.attempts == 5
    assert query_api.base_url == config.api.base_url
    assert query_api.retry.wait_initial_seconds == config.api.retry.wait_initial_seconds


@pytest.mark.parametrize(
    ("field", "value", "message"),
    [
        ("timeout_seconds", 61, "timeout_seconds 不能比"),
        ("total_timeout_seconds", 481, "total_timeout_seconds 不能比"),
        # 審查 M5：總時限和背景一樣也不收（等於沒設）。
        ("total_timeout_seconds", 480, "total_timeout_seconds 不能比"),
        ("attempts", 6, "attempts 不能比"),
        ("timeout_seconds", 0, "timeout_seconds"),
        ("attempts", 0, "attempts"),
    ],
)
def test_query_limits_longer_than_the_background_are_rejected_at_load(
    tmp_path: Path, field: str, value: float, message: str
) -> None:
    config = load_embedding_config(REAL_ENV)
    data = config.model_dump(mode="json")
    data["query_request"][field] = value
    with pytest.raises(ValueError, match=message):
        EmbeddingConfig.model_validate(data)

    # 讀檔時同樣擋下（api 啟動就失敗）。
    text = (ROOT / "config" / "embeddings.yaml").read_text(encoding="utf-8")
    current = {"timeout_seconds": "2", "total_timeout_seconds": "3", "attempts": "2"}[field]
    old = f"  {field}: {current}\n"
    assert text.count(old) == 1
    (tmp_path / "embeddings.yaml").write_text(
        text.replace(old, f"  {field}: {value}\n"), encoding="utf-8"
    )
    with pytest.raises(ConfigError) as caught:
        load_embedding_config({"RADAR_CONFIG_DIR": str(tmp_path)})
    assert all(problem.startswith("embeddings.yaml：") for problem in caught.value.problems)


@pytest.mark.parametrize(
    ("field", "value"), [("timeout_seconds", 60), ("attempts", 5), ("total_timeout_seconds", 479)]
)
def test_query_limits_at_the_boundary_are_accepted(field: str, value: float) -> None:
    # 單次逾時、次數和背景一樣可以；總時限要嚴格比較短（479 可以、480 不行）。
    data = load_embedding_config(REAL_ENV).model_dump(mode="json")
    data["query_request"][field] = value

    config = EmbeddingConfig.model_validate(data)

    assert config.query_request is not None
    assert getattr(config.query_request, field) == value


def test_without_query_request_the_config_still_loads_for_the_worker() -> None:
    data = load_embedding_config(REAL_ENV).model_dump(mode="json")
    del data["query_request"]

    config = EmbeddingConfig.model_validate(data)

    assert config.query_request is None
    assert config.query_api is None


def test_bootstrap_passes_the_query_limits_to_the_adapter() -> None:
    settings = load_settings(
        {
            "DATABASE_URL": "postgresql://radar@db:5432/radar",
            "RADAR_CLOUDFLARE_ACCOUNT_ID": FAKE_ACCOUNT,
            "RADAR_CLOUDFLARE_API_TOKEN": FAKE_TOKEN,
        }
    )
    config = load_embedding_config(REAL_ENV)

    with build_embedding_provider(settings, config) as provider:
        assert provider._query_api == config.query_api
        assert provider._api == config.api
