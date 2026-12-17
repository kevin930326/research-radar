"""Crossref 的單篇查詢（Story 6.4a、FR-12、AD-25、ADR-0082）。

- 只用官方 REST API 的單篇端點 `GET {base_url}/works/{DOI}`。DOI 整段做 percent-encoding（斜線、
  括號、`<`、`#`、`?`、`%` 都編，官方文件：「You should always url-encode DOIs」），所以 DOI 裡的
  `/..` 不會變成別的路徑。不帶任何查詢參數、不帶 `mailto`、不帶任何人的 email 或專案名稱；
  User-Agent 是設定檔裡的通用名稱。
- 不跟著轉址（`follow_redirects=False`）：3xx 當查詢失敗、不重試，不會被帶到別的網域。
- 節流：每秒最多 `requests_per_second` 個請求（含重試）。同一個 adapter 物件同時只有一個請求在路上
  （一把鎖包住「等節流＋送出＋讀完本文」，多條執行緒共用同一個物件也一樣）；不同行程各自的物件
  不互相知道，由呼叫端只在一個地方呼叫（ADR-0082）。
- 429、5xx、連線錯誤與逾時由 stamina 指數退避重試；帶 `Retry-After` 時照對方給的秒數等，要等的
  超過 `retry_after_max_seconds` 就不再重試、丟 `PaperSourceError`（不提早重送，同 OpenAlex，
  ADR-0021）。404＝沒有這篇（不是錯誤）。其他狀態碼不重試、丟 `PaperSourceError`。
- `Retry-After` 跨查詢有效：物件記住「最早可以再送的時間」，下一次查別的 DOI 也先等到那時；
  還要等的超過 `retry_after_max_seconds` 就不送、直接丟 `PaperSourceError`（暫時查不了）。記住的
  時間最多是現在起 `NOT_BEFORE_MAX_SECONDS`（1 天）：對方給極大的秒數（`1000000000`、或長到變成
  `inf` 的數字）時，物件不會永遠不送，1 天後可以再送。
- 送 `Accept-Encoding: identity` 請對方不要壓縮。對方照樣回壓縮的 200（`Content-Encoding` 不是空的、
  也不是 `identity`）就當查詢失敗：不重試、不讀本文、不存原文，所以不會先在記憶體裡解壓才數大小。
- 回 200 時：本文最多 `max_response_bytes` 個位元組（看 `Content-Length` 先擋、再邊讀邊數，超過就
  停、不讀完）、要是 UTF-8 的 JSON。符合就把整份回應的原樣位元組當原始紀錄回傳（`external_key` 是
  問的 DOI，AD-25：先存再驗）；形狀（`status`、`message-type`、`message`）與 DOI 一不一樣由解析
  （`radar.domain.parsers.crossref`）驗，不符合時服務照樣先存了原文、回「暫時查不了」。這裡不讀
  `message` 的任何欄位，摘要與全文連結不碰、不寫進日誌。
- 每次 HTTP 嘗試都記一筆 `ApiCall`（`operation` 是 `get_work`，Crossref 不收費，`cost_usd` 是 0）；
  失敗時 `PaperSourceError` 帶著它們。錯誤訊息只有固定的原因（狀態碼、錯誤類別），不含網址與 DOI。
"""

import json
import threading
import time
from collections.abc import Callable
from datetime import UTC, datetime
from decimal import Decimal
from types import TracebackType
from typing import Self
from urllib.parse import quote

import httpx2
import stamina

from radar.adapters.heartbeat import parse_retry_after
from radar.domain.domain_config import CrossrefConfig
from radar.domain.identifiers import InvalidIdentifierError, normalize_doi
from radar.domain.raw_records import (
    ApiCall,
    PaperSourceError,
    RawRecord,
    RawSource,
    SourceLookup,
)

GET_WORK = "get_work"
RETRY_STATUSES = frozenset({429})
NOT_FOUND_STATUS = 404
# `Retry-After` 記住的「最早可以再送的時間」最多離現在多久（秒）；超過的截成這個值。
NOT_BEFORE_MAX_SECONDS = 86_400.0
# 200 的 JSON 最多幾層（最外層的陣列或物件算第 1 層）。Crossref 單篇的回應只有個位數層；
# 自己數層數，不靠 `RecursionError`：遞迴上限跟著平台的堆疊大小走，同一份回應在不同機器上
# 可能一台擋、一台放行。
MAX_JSON_DEPTH = 100


class RetryableCrossrefError(Exception):
    """值得再試一次的失敗（429、5xx、連線錯誤、逾時）。訊息不含網址與 DOI。

    `retry_after`：對方用 `Retry-After` 說要等幾秒（沒給或看不懂是 None）。
    """

    def __init__(self, reason: str, *, retry_after: float | None = None) -> None:
        super().__init__(reason)
        self.reason = reason
        self.retry_after = retry_after


def _utc_now() -> datetime:
    return datetime.now(UTC)


def work_path(doi: str) -> str:
    """`/works/` 後面接整段 percent-encoding 的 DOI（`/` 也編成 `%2F`）。"""
    return "/works/" + quote(doi, safe="")


class CrossrefSource:
    """用 DOI 查 Crossref 的單篇書目。用完呼叫 `close()`（或用 `with`）。"""

    name = RawSource.CROSSREF

    def __init__(
        self,
        config: CrossrefConfig,
        *,
        transport: httpx2.BaseTransport | None = None,
        sleep: Callable[[float], None] = time.sleep,
        monotonic: Callable[[], float] = time.monotonic,
        clock: Callable[[], datetime] = _utc_now,
    ) -> None:
        self._config = config
        self._sleep = sleep
        self._monotonic = monotonic
        self._clock = clock
        self._interval = 1.0 / config.requests_per_second
        self._last_request: float | None = None
        # 對方用 `Retry-After` 要求的「最早可以再送的時間」（monotonic）；跨查詢有效。
        self._not_before: float | None = None
        self._lock = threading.Lock()
        self._client = httpx2.Client(
            timeout=config.timeout_seconds,
            transport=transport,
            follow_redirects=False,
            headers={"User-Agent": config.user_agent, "Accept-Encoding": "identity"},
        )

    def __repr__(self) -> str:
        return f"CrossrefSource(base_url={self._config.base_url!r})"

    def close(self) -> None:
        self._client.close()

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        self.close()

    def lookup_doi(self, doi: str) -> SourceLookup:
        """查一篇。`doi` 要是正規化後的 DOI。沒有這篇（404）回 `SourceLookup(None, calls)`。

        回 200 且大小合格、是 UTF-8 的 JSON 時，原樣回傳整份回應（形狀與 DOI 由解析驗）。

        Raises:
            ValueError: `doi` 不是正規化後的 DOI（不送出）。
            PaperSourceError: 重試用完、不重試的狀態碼（含 3xx）、回應有壓縮、太大或不是
                UTF-8 的 JSON、前一次的 `Retry-After` 還要等太久（不送）；`calls` 帶著每次嘗試。
        """
        if _normalized_doi(doi) != doi:
            raise ValueError("doi 要是正規化後的 DOI")
        url = self._config.base_url + work_path(doi)
        calls: list[ApiCall] = []
        retry = self._config.retry
        try:
            for attempt in stamina.retry_context(
                on=self._backoff,
                attempts=retry.attempts,
                timeout=None,
                wait_initial=retry.wait_initial_seconds,
                wait_max=retry.wait_max_seconds,
                wait_jitter=retry.wait_jitter_seconds,
            ):
                with attempt:
                    status, body = self._get_once(url, calls)
        except RetryableCrossrefError as exc:
            if self._retry_after_too_long(exc):
                raise PaperSourceError(
                    f"嘗試 {len(calls)} 次後停止（{exc.reason}；對方要求等 {exc.retry_after:g} 秒，"
                    f"超過上限 {retry.retry_after_max_seconds:g} 秒）",
                    calls=calls,
                ) from None
            raise PaperSourceError(
                f"嘗試 {len(calls)} 次仍失敗（{exc.reason}）", calls=calls
            ) from None
        except PaperSourceError as exc:
            raise PaperSourceError(exc.reason, calls=calls) from None

        if status == NOT_FOUND_STATUS:
            return SourceLookup(None, tuple(calls))
        try:
            _check_json(body)
        except PaperSourceError as exc:
            raise PaperSourceError(exc.reason, calls=calls) from None
        record = RawRecord(RawSource.CROSSREF, doi, body, calls[-1].called_at)
        return SourceLookup(record, tuple(calls))

    def _backoff(self, error: Exception) -> bool | float:
        """stamina 的退避判斷（同 OpenAlex）：不重試回 False；照一般退避回 True；照 `Retry-After`
        回秒數；要等的超過 `retry_after_max_seconds` 回 False（不等也不提早重送）。"""
        if not isinstance(error, RetryableCrossrefError):
            return False
        if error.retry_after is None:
            return True
        if self._retry_after_too_long(error):
            return False
        return error.retry_after

    def _retry_after_too_long(self, error: RetryableCrossrefError) -> bool:
        return (
            error.retry_after is not None
            and error.retry_after > self._config.retry.retry_after_max_seconds
        )

    def _throttle(self) -> None:
        """等到「離上一個請求滿 1 / requests_per_second 秒」與「`Retry-After` 要求的時間」都過了。

        還要等的超過 `retry_after_max_seconds` 就不等也不送，丟 `PaperSourceError`。
        """
        now = self._monotonic()
        ready = now
        if self._last_request is not None:
            ready = max(ready, self._last_request + self._interval)
        if self._not_before is not None:
            if self._not_before - now > self._config.retry.retry_after_max_seconds:
                raise PaperSourceError("對方要求的等待還沒過")
            ready = max(ready, self._not_before)
        if ready > now:
            self._sleep(ready - now)
        self._last_request = self._monotonic()

    def _remember_retry_after(self, retry_after: float | None) -> None:
        """記下對方要求的「最早可以再送的時間」（只往後延，不提早；最多離現在
        `NOT_BEFORE_MAX_SECONDS`，`inf` 也一樣截短）。"""
        if retry_after is None:
            return
        not_before = self._monotonic() + min(retry_after, NOT_BEFORE_MAX_SECONDS)
        if self._not_before is None or not_before > self._not_before:
            self._not_before = not_before

    def _get_once(self, url: str, calls: list[ApiCall]) -> tuple[int, bytes]:
        """送一次請求並記一筆 `ApiCall`；回（狀態碼, 本文）。200 才讀本文（邊讀邊數大小）。

        同一個物件同時只有一個請求在路上（鎖包住等節流、送出、讀完本文）。可重試的失敗丟
        `RetryableCrossrefError`；不重試的丟 `PaperSourceError`。
        """
        with self._lock:
            return self._get_once_locked(url, calls)

    def _get_once_locked(self, url: str, calls: list[ApiCall]) -> tuple[int, bytes]:
        self._throttle()
        status: int | None = None
        try:
            with self._client.stream("GET", url) as response:
                status = response.status_code
                calls.append(self._call(status))
                if status in RETRY_STATUSES or status >= 500:
                    retry_after = parse_retry_after(
                        response.headers.get("Retry-After"), now=self._clock()
                    )
                    self._remember_retry_after(retry_after)
                    raise RetryableCrossrefError(f"HTTP {status}", retry_after=retry_after)
                if status == NOT_FOUND_STATUS:
                    return status, b""
                if status != 200:
                    raise PaperSourceError(f"HTTP {status}")
                _check_not_compressed(response)
                return status, self._read_limited(response)
        except (httpx2.ConnectError, httpx2.ConnectTimeout) as exc:
            calls.append(self._call(None))
            raise RetryableCrossrefError(type(exc).__name__) from None
        except httpx2.TransportError as exc:
            # 讀寫逾時、連線中斷等（含讀本文時）：收到狀態碼之後才斷的，那一次已經記過了。
            if status is None:
                calls.append(self._call(None))
            raise RetryableCrossrefError(type(exc).__name__) from None
        except httpx2.HTTPError as exc:
            # 例如回應的壓縮格式解不開（DecodingError）：不重試。
            if status is None:
                calls.append(self._call(None))
            raise PaperSourceError(type(exc).__name__) from None

    def _read_limited(self, response: httpx2.Response) -> bytes:
        """邊讀邊數，超過 `max_response_bytes` 就停、丟 `PaperSourceError`（不讀完）。"""
        limit = self._config.max_response_bytes
        declared = response.headers.get("Content-Length")
        if declared is not None:
            # 只收 ASCII 數字（`"²".isdigit()` 是 True，但 `int("²")` 會丟 ValueError）。
            text = declared.strip()
            if text.isascii() and text.isdigit() and int(text) > limit:
                raise PaperSourceError("回應太大")
        chunks: list[bytes] = []
        size = 0
        for chunk in response.iter_bytes():
            size += len(chunk)
            if size > limit:
                raise PaperSourceError("回應太大")
            chunks.append(chunk)
        return b"".join(chunks)

    def _call(self, status: int | None) -> ApiCall:
        return ApiCall(
            source=RawSource.CROSSREF,
            operation=GET_WORK,
            http_status=status,
            cost_usd=Decimal(0),
            remaining_usd=None,
            limit_usd=None,
            called_at=self._clock(),
        )


def _normalized_doi(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    try:
        return normalize_doi(value)
    except InvalidIdentifierError:
        return None


def _check_not_compressed(response: httpx2.Response) -> None:
    """200 的 `Content-Encoding` 要是沒有、空的或 `identity`；不是就丟 `PaperSourceError`（不重試、
    不讀本文、不存）。在讀本文之前擋，httpx2 才不會先解壓。"""
    encoding = response.headers.get("Content-Encoding", "").strip().lower()
    if encoding not in {"", "identity"}:
        raise PaperSourceError("回應有壓縮")


def _check_json(body: bytes) -> None:
    """200 的本文要是 UTF-8 的 JSON（任何值）。不是就丟 `PaperSourceError`（不重試、不存）。

    內容一個欄位都不讀，只數層數（超過 `MAX_JSON_DEPTH` 就失敗）：形狀與 DOI 由解析驗
    （AD-25：先存再驗）。
    """
    try:
        value = json.loads(body.decode("utf-8"))
    except UnicodeDecodeError:
        raise PaperSourceError("回應不是 UTF-8") from None
    except ValueError:
        raise PaperSourceError("回應不是 JSON") from None
    except RecursionError:
        raise PaperSourceError("回應的 JSON 巢狀太深") from None
    if _json_depth_exceeds(value, MAX_JSON_DEPTH):
        raise PaperSourceError("回應的 JSON 巢狀太深")


def _json_depth_exceeds(value: object, limit: int) -> bool:
    """`value` 的陣列／物件超過 `limit` 層就回 True。用自己的堆疊走，不遞迴。"""
    pending: list[tuple[object, int]] = [(value, 1)]
    while pending:
        item, depth = pending.pop()
        if isinstance(item, dict):
            children: list[object] = list(item.values())
        elif isinstance(item, list):
            children = item
        else:
            continue
        if depth > limit:
            return True
        # 純量不會再往下，不放進清單（寬的回應才不會多吃記憶體）。
        pending.extend((child, depth + 1) for child in children if isinstance(child, dict | list))
    return False
