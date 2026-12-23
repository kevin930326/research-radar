"""自己電腦上那一套 Research Radar 的 HTTP 用戶端（Story 15.1、FR-51、ADR-0084）。

- **只接本機**：基底網址只收 `http://127.0.0.1:<埠>`、`http://localhost:<埠>`
  （`domain/local_api.parse_local_base_url`）。`localhost` 先解析一次，要全是回送位址、而且有
  `127.0.0.1`，不然就拒絕；之後一律連 `127.0.0.1`（`Host` 與 `Origin` 照原本寫的主機），不再解析，
  檢查過之後改了解析結果也不會連到別處。不走代理（`trust_env=False`）、不跟轉址（3xx 是錯誤）。
- **只呼叫五條路徑**：假登入的 GET 與 POST、`GET /api/v1/papers`、`GET /api/v1/papers/{UUID}`、
  `POST /api/v1/qa`。論文編號先解析成 UUID 再組網址，解析不過就不送。
- **只給追蹤的期刊**：搜尋與問答固定 `scope=tracked`，讀一篇只交出 `in_scope` 是真的。
- **登入**：第一次要用時才登入，一個物件一份；成員決定好就固定。登入憑證只在記憶體（`SecretStr`），
  不寫檔、不進日誌、不進例外、不進回傳值。伺服器的 cookie 帶 `Secure`，HTTP 用戶端的 cookie 罐不會在
  `http://` 送出，所以自己從回應取值、每個請求明確帶上；cookie 罐設成什麼都不收。
- **重試**：GET 只在連不上時重試。401：重新登入一次、再送一次；問答也是（開串流前的 401 還沒留
  紀錄、沒扣題數）。問答的其他情況一律不重送；每次送問題之前都先問呼叫的人還要不要。每個請求用新的連線（不留閒置的連線），不會撞到
  「伺服器剛好把閒置的連線關掉」而分不出送到了沒有。
- **例外與日誌**：往外只丟 `LocalApiError`，在 `except` 外面重新建一個，`__cause__`、`__context__`
  都是空的（底下的例外可能帶網址或回應原文）。HTTP 套件自己的日誌會寫完整網址（搜尋字在裡面）與回應
  標頭（登入憑證在裡面），這裡送請求時一律擋掉，不靠呼叫的人設日誌等級。這個模組自己不寫日誌。
"""

import codecs
import contextlib
import ipaddress
import logging
import re
import socket
import threading
import uuid
from collections.abc import Callable, Iterable, Iterator, Mapping
from contextvars import ContextVar
from dataclasses import dataclass, field
from http.cookiejar import CookieJar, DefaultCookiePolicy
from types import TracebackType
from typing import Final, Self

import httpx2
import stamina
from pydantic import SecretStr

from radar.adapters.local_api.qa_stream import QaCollector, QaNotRecordedError, SseReader
from radar.adapters.local_api.responses import (
    LoginOptionsBody,
    PaperListBody,
    ProblemBody,
    parse_wire,
    tracked_paper,
)
from radar.domain.local_api import (
    LocalApiConfig,
    LocalApiError,
    LocalApiProblem,
    LocalMember,
    LocalPaper,
    LocalPaperRow,
    LocalQaDailyLimit,
    LocalQaReply,
    LocalQaResult,
    parse_local_base_url,
)

LOGIN_PATH: Final = "/api/v1/auth/fake-login"
PAPERS_PATH: Final = "/api/v1/papers"
QA_PATH: Final = "/api/v1/qa"
TRACKED: Final = "tracked"
# 和伺服器（`entrypoints/api/auth.py`）同一個名稱；adapter 不能 import 入口，所以自己寫一份。
SESSION_COOKIE: Final = "__Host-radar_session"
EXPECTED_MEMBER_HEADER: Final = "X-Radar-Expected-Member"
PICK_MEMBER_MODE: Final = "pick_member"
EVENT_STREAM: Final = "text/event-stream"
LOOPBACK: Final = "127.0.0.1"
# 登入憑證是 base64url 的字；形狀不對就不放進標頭（換行、分號會變成別的標頭或別的 cookie）。
_SESSION_VALUE = re.compile(r"[A-Za-z0-9_-]{1,512}", re.ASCII)

# --- 擋掉 HTTP 套件的日誌 -----------------------------------------------------------------------

_HTTP_LOGGERS = (
    "httpx2",
    "httpcore2.connection",
    "httpcore2.http11",
    "httpcore2.http2",
    "httpcore2.proxy",
    "httpcore2.socks",
)
_sending: ContextVar[bool] = ContextVar("local_api_sending", default=False)


class _DropWhileSending(logging.Filter):
    """這個用戶端正在送請求時（同一條執行緒）丟掉紀錄；同一個行程裡別人的請求照常寫。"""

    def filter(self, record: logging.LogRecord) -> bool:
        return not _sending.get()


_DROP_WHILE_SENDING = _DropWhileSending()


@contextlib.contextmanager
def _http_logs_dropped() -> Iterator[None]:
    for name in _HTTP_LOGGERS:
        logging.getLogger(name).addFilter(_DROP_WHILE_SENDING)  # 同一個物件重複加沒有作用
    previous = _sending.set(True)
    try:
        yield
    finally:
        _sending.reset(previous)


# --- 用戶端 -------------------------------------------------------------------------------------

# 請求的 `extensions` 裡的記號：這個請求已經收到回應的標頭。
_ANSWERED: Final = "radar_answered"


def _mark_answered(response: httpx2.Response) -> None:
    response.request.extensions[_ANSWERED] = True


class _ConnectFailedError(Exception):
    """連不上（請求沒有送出去）。訊息只有錯誤類別：stamina 重試時會把它寫進日誌。"""


@dataclass(frozen=True)
class _Login:
    """目前的登入：成員與登入憑證。"""

    member_id: uuid.UUID = field(repr=False)
    session_value: SecretStr


@dataclass(frozen=True)
class _Refused:
    """不是 200 的回應：狀態碼與錯誤代碼（讀不出來是 None）。"""

    status: int
    code: str | None


# (狀態碼, 代碼) → 失敗的種類；代碼是 None 表示這個狀態碼一律算。沒列的是 `server_error`。
_REFUSALS: Mapping[tuple[int, str | None], LocalApiProblem] = {
    (403, "origin_rejected"): LocalApiProblem.ORIGIN_REJECTED,
    (409, "member_changed"): LocalApiProblem.MEMBER_CHANGED,
    (422, None): LocalApiProblem.TEXT_REJECTED,
    (429, "request_rejected"): LocalApiProblem.BUSY,
    (503, "search_quota_exhausted"): LocalApiProblem.SEARCH_QUOTA_EXHAUSTED,
    (503, "search_embedding_unavailable"): LocalApiProblem.SEARCH_UNAVAILABLE,
    (503, "qa_not_configured"): LocalApiProblem.QA_NOT_CONFIGURED,
}


def _refusal_error(refused: _Refused) -> LocalApiError:
    problem = (
        _REFUSALS.get((refused.status, refused.code))
        or _REFUSALS.get((refused.status, None))
        or LocalApiProblem.SERVER_ERROR
    )
    return LocalApiError(problem, status=refused.status)


def resolve_host(host: str) -> list[str]:
    """主機名稱解析出來的所有位址。"""
    return [str(info[4][0]) for info in socket.getaddrinfo(host, None, type=socket.SOCK_STREAM)]


class LocalApiClient:
    """本機 API 的用戶端。用完呼叫 `close()`（或用 `with`）。可以從好幾條執行緒呼叫。

    建構時不連線、不登入。

    Raises:
        LocalApiError: `base_url_invalid`（不是本機的那兩種寫法、`localhost` 解析到別處、沒有
            `127.0.0.1` 或解析不了）。
    """

    def __init__(
        self,
        base_url: str,
        config: LocalApiConfig,
        *,
        member_id: uuid.UUID | None = None,
        transport: httpx2.BaseTransport | None = None,
        resolve: Callable[[str], Iterable[str]] = resolve_host,
    ) -> None:
        base = parse_local_base_url(base_url)
        if base.host != LOOPBACK and not _is_this_computer(base.host, resolve):
            raise LocalApiError(LocalApiProblem.BASE_URL_INVALID)
        self._origin = base.origin
        self._address = f"http://{LOOPBACK}:{base.port}"
        self._config = config
        self._member_id = member_id
        self._login: _Login | None = None
        self._login_lock = threading.Lock()
        self._timeout = httpx2.Timeout(
            config.request_timeout_seconds, connect=config.connect_timeout_seconds
        )
        self._qa_timeout = httpx2.Timeout(
            config.request_timeout_seconds,
            connect=config.connect_timeout_seconds,
            read=config.qa_idle_timeout_seconds,
        )
        self._client = httpx2.Client(
            transport=transport,
            trust_env=False,
            follow_redirects=False,
            limits=httpx2.Limits(max_keepalive_connections=0),
            cookies=CookieJar(DefaultCookiePolicy(allowed_domains=[])),
            headers={"Host": f"{base.host}:{base.port}", "Accept-Encoding": "identity"},
            event_hooks={"response": [_mark_answered]},
        )

    def __repr__(self) -> str:
        return f"LocalApiClient(base_url={self._origin!r})"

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

    # --- 給入口用的四個動作 ---

    def list_members(self) -> tuple[LocalMember, ...]:
        """本機登入可以選的成員（不登入）。"""
        return _outcome(self._login_members)

    def search_papers(self, text: str) -> tuple[LocalPaperRow, ...]:
        """用一句話或關鍵字搜尋追蹤的期刊，照伺服器的順序，最多 20 篇；沒有結果是空的。

        Raises:
            LocalApiError: 見 `LocalApiProblem`。
        """
        return _outcome(lambda: self._search(text))

    def read_paper(self, paper_id: str) -> LocalPaper:
        """讀一篇追蹤的期刊裡的論文。

        Raises:
            LocalApiError: `paper_not_found`（不存在、看不到、不在追蹤的期刊裡、編號格式不對，
                四種分不出來）；其他見 `LocalApiProblem`。
        """
        return _outcome(lambda: self._read(paper_id))

    def ask(
        self, question: str, *, still_wanted: Callable[[], bool] = lambda: True
    ) -> LocalQaResult:
        """問一題，等整段答完才回。會留問答紀錄、扣題數（伺服器的既有行為）。

        只有開串流前的 401 會重新登入再送一次，其他情況一律不重送。`retrieval_only` 不會自動補
        搜尋：由呼叫的人另外叫 `search_papers`。

        `still_wanted`：每一次送出問題之前（第一次、重新登入後那一次）都問一次，回假就不送，丟
        `qa_incomplete`（不標「可能已經記了一筆」）。送出之後不再問。

        Raises:
            LocalApiError: 見 `LocalApiProblem`；`maybe_recorded` 是真時伺服器可能已經記了一筆。
        """
        return _outcome(lambda: self._ask(question, still_wanted))

    # --- 登入 ---

    def _login_members(self) -> tuple[LocalMember, ...]:
        body = self._get(LOGIN_PATH)
        if isinstance(body, _Refused):
            if body.status == 404:
                raise LocalApiError(LocalApiProblem.LOCAL_LOGIN_OFF)
            raise _refusal_error(body)
        options = parse_wire(LoginOptionsBody, body)
        if options.mode != PICK_MEMBER_MODE:
            raise LocalApiError(LocalApiProblem.LOCAL_LOGIN_OFF)
        return options.to_members()

    def _choose_member(self, members: tuple[LocalMember, ...]) -> uuid.UUID:
        """有指定就用指定的；沒指定而剛好一位就用那一位。決定好就固定，之後重新登入都用它。"""
        if self._member_id is None:
            if not members:
                raise LocalApiError(LocalApiProblem.NO_MEMBERS)
            if len(members) > 1:
                raise LocalApiError(LocalApiProblem.MEMBER_REQUIRED)
            self._member_id = members[0].member_id
        return self._member_id

    def _log_in(self) -> _Login:
        member_id = self._choose_member(self._login_members())
        try:
            with self._stream(
                "POST",
                LOGIN_PATH,
                headers={"Origin": self._origin},
                json={"member_id": str(member_id)},
                timeout=self._timeout,
            ) as response:
                if response.status_code == 200:
                    return _Login(member_id, _session_value(response))
                refused = self._refused(response)
        except _ConnectFailedError:
            raise LocalApiError(LocalApiProblem.UNREACHABLE) from None
        if refused.status == 404:
            raise LocalApiError(LocalApiProblem.LOCAL_LOGIN_OFF)
        if refused.status == 403 and refused.code != "origin_rejected":
            raise LocalApiError(LocalApiProblem.LOGIN_REJECTED, status=403)
        raise _refusal_error(refused)

    def _logged_in(self, *, after: _Login | None = None) -> _Login:
        """目前的登入；還沒登入就登入。`after` 是剛收到 401 的那一份：別的執行緒已經換過就用新的，
        不再多登入一次。"""
        with self._login_lock:
            if self._login is None or self._login is after:
                self._login = None
                self._login = self._log_in()
            return self._login

    def _as_member[T](self, send: Callable[[dict[str, str]], T | _Refused]) -> T | _Refused:
        """帶著登入憑證送一次；收到 401 就重新登入、再送一次（只有一次）。"""
        login = self._logged_in()
        reply = send(_member_headers(login))
        if isinstance(reply, _Refused) and reply.status == 401:
            reply = send(_member_headers(self._logged_in(after=login)))
            if isinstance(reply, _Refused) and reply.status == 401:
                raise LocalApiError(LocalApiProblem.LOGIN_FAILED, status=401)
        return reply

    # --- 搜尋、讀一篇 ---

    def _search(self, text: str) -> tuple[LocalPaperRow, ...]:
        _check_sendable(text)
        params = {"q": text, "scope": TRACKED}
        body = self._as_member(lambda headers: self._get(PAPERS_PATH, headers, params))
        if isinstance(body, _Refused):
            raise _refusal_error(body)
        return parse_wire(PaperListBody, body).to_rows()

    def _read(self, paper_id: str) -> LocalPaper:
        try:
            parsed = uuid.UUID(paper_id)
        except ValueError:
            raise LocalApiError(LocalApiProblem.PAPER_NOT_FOUND) from None
        body = self._as_member(lambda headers: self._get(f"{PAPERS_PATH}/{parsed}", headers))
        if isinstance(body, _Refused):
            if body.status == 404:
                raise LocalApiError(LocalApiProblem.PAPER_NOT_FOUND)
            raise _refusal_error(body)
        return tracked_paper(body, parsed)

    # --- 問答 ---

    def _ask(self, question: str, still_wanted: Callable[[], bool]) -> LocalQaResult:
        _check_sendable(question)

        def send(headers: dict[str, str]) -> LocalQaReply | _Refused:
            if not still_wanted():
                raise LocalApiError(LocalApiProblem.QA_INCOMPLETE)
            return self._ask_once(question, headers)

        reply = self._as_member(send)
        if isinstance(reply, _Refused):
            if (reply.status, reply.code) == (429, "qa_daily_limit_reached"):
                return LocalQaDailyLimit()
            raise _refusal_error(reply)
        return reply

    def _ask_once(self, question: str, headers: dict[str, str]) -> LocalQaReply | _Refused:
        """送一次。連不上（沒送出去）與伺服器自己說失敗（`error` 事件）以外的失敗，都標成「可能
        已經記了一筆」。"""
        try:
            with self._stream(
                "POST",
                QA_PATH,
                headers={**headers, "Origin": self._origin, "Accept": EVENT_STREAM},
                json={"question": question, "scope": TRACKED},
                timeout=self._qa_timeout,
            ) as response:
                if response.status_code != 200:
                    return self._refused(response)
                return self._read_answer(response)
        except _ConnectFailedError:
            raise LocalApiError(LocalApiProblem.UNREACHABLE) from None
        except QaNotRecordedError:
            raise
        except LocalApiError as exc:
            # 還沒回標頭就斷線或逾時：和半路斷掉一樣，是「這一題沒有完成」，不能說「等一下再試」。
            broken = exc.problem in {LocalApiProblem.UNREACHABLE, LocalApiProblem.TIMED_OUT}
            problem = LocalApiProblem.QA_INCOMPLETE if broken else exc.problem
            raise LocalApiError(problem, status=exc.status, maybe_recorded=True) from None

    def _read_answer(self, response: httpx2.Response) -> LocalQaReply:
        content_type = response.headers.get("Content-Type", "").partition(";")[0]
        if content_type.strip().lower() != EVENT_STREAM:
            raise LocalApiError(LocalApiProblem.RESPONSE_INVALID)
        _check_not_compressed(response)
        # `utf-8-sig`：開頭的 BOM 略過（SSE 的規格，瀏覽器也是）。
        decoder = codecs.getincrementaldecoder("utf-8-sig")(errors="strict")
        reader, collector = SseReader(), QaCollector()
        size = 0
        try:
            for chunk in response.iter_bytes():
                size += len(chunk)
                if size > self._config.qa_max_response_bytes:
                    raise LocalApiError(LocalApiProblem.QA_INCOMPLETE)
                for message in reader.push(decoder.decode(chunk)):
                    reply = collector.add(message)
                    if reply is not None:
                        return reply  # `done` 之後的東西不讀
        except UnicodeDecodeError:
            raise LocalApiError(LocalApiProblem.RESPONSE_INVALID) from None
        except httpx2.HTTPError:
            pass  # 半路斷掉、太久沒有任何資料：和沒有 `done` 就結束一樣
        raise LocalApiError(LocalApiProblem.QA_INCOMPLETE)

    # --- HTTP ---

    def _get(
        self,
        path: str,
        headers: Mapping[str, str] | None = None,
        params: Mapping[str, str] | None = None,
    ) -> bytes | _Refused:
        """GET 一次，200 回本文。只有連不上才重試。"""
        retry = self._config.get_retry
        reply: bytes | _Refused | None = None
        try:
            for attempt in stamina.retry_context(
                on=_ConnectFailedError,
                attempts=retry.attempts,
                timeout=None,
                wait_initial=retry.wait_initial_seconds,
                wait_max=retry.wait_max_seconds,
                wait_jitter=retry.wait_jitter_seconds,
            ):
                with (
                    attempt,
                    self._stream(
                        "GET", path, headers=headers, params=params, timeout=self._timeout
                    ) as response,
                ):
                    if response.status_code == 200:
                        reply = _read_limited(response, self._config.max_response_bytes)
                    else:
                        reply = self._refused(response)
        except _ConnectFailedError:
            raise LocalApiError(LocalApiProblem.UNREACHABLE) from None
        assert reply is not None
        return reply

    @contextlib.contextmanager
    def _stream(
        self,
        method: str,
        path: str,
        *,
        timeout: httpx2.Timeout,
        headers: Mapping[str, str] | None = None,
        params: Mapping[str, str] | None = None,
        json: Mapping[str, str] | None = None,
    ) -> Iterator[httpx2.Response]:
        """送一個請求、交出還沒讀本文的回應；HTTP 套件的例外換成自己的（不帶網址）。

        換好的例外在 `except` 結束之後才丟：在裡面丟的話，`from None` 只是不印，原本的例外還掛在
        `__context__`，重試的紀錄拿得到。
        """
        failure: _ConnectFailedError | LocalApiError
        try:
            request = self._client.build_request(
                method,
                self._address + path,
                headers=headers,
                params=params,
                json=json,
                timeout=timeout,
            )
        except httpx2.InvalidURL:
            # 還沒送。路徑是固定的字與 UUID，只有搜尋字會讓網址太長。
            raise LocalApiError(LocalApiProblem.TEXT_REJECTED) from None
        try:
            with contextlib.closing(self._client.send(request, stream=True)) as response:
                yield response
            return
        except (httpx2.ConnectError, httpx2.ConnectTimeout) as exc:
            failure = _ConnectFailedError(type(exc).__name__)
        except httpx2.TimeoutException:
            failure = LocalApiError(LocalApiProblem.TIMED_OUT)
        except httpx2.NetworkError:
            failure = LocalApiError(LocalApiProblem.UNREACHABLE)
        except httpx2.RemoteProtocolError:
            # 還沒回標頭就正常關掉連線也是這一種例外：和連線被重設一樣，算斷線。
            answered = _ANSWERED in request.extensions
            failure = LocalApiError(
                LocalApiProblem.RESPONSE_INVALID if answered else LocalApiProblem.UNREACHABLE
            )
        except httpx2.HTTPError, httpx2.InvalidURL:
            # 送出之後的 `InvalidURL` 是轉址的 `Location` 寫壞（不跟轉址，套件還是會先組網址）。
            failure = LocalApiError(LocalApiProblem.RESPONSE_INVALID)
        raise failure

    def _refused(self, response: httpx2.Response) -> _Refused:
        """不是 200 的回應。錯誤代碼讀不出來（太大、不是 JSON、讀到一半斷掉）只當成沒有代碼。"""
        try:
            body = _read_limited(response, self._config.max_response_bytes)
            code = parse_wire(ProblemBody, body).code
        except LocalApiError, httpx2.HTTPError:
            code = None
        return _Refused(response.status_code, code)


def _outcome[T](call: Callable[[], T]) -> T:
    """跑一個對外的動作：期間擋掉 HTTP 套件的日誌；失敗時重新建一個例外，在 `except` 外面丟，
    不帶著底下的例外（`__context__`）與它們的堆疊。"""
    try:
        with _http_logs_dropped():
            return call()
    except LocalApiError as exc:
        failure = LocalApiError(exc.problem, status=exc.status, maybe_recorded=exc.maybe_recorded)
    raise failure


def _is_this_computer(host: str, resolve: Callable[[str], Iterable[str]]) -> bool:
    """解析結果全是回送位址，而且有實際要連的 `127.0.0.1`（只解析到 `::1` 時，同一個埠在
    `127.0.0.1` 上可能是別的程式）。"""
    try:
        addresses = [ipaddress.ip_address(address) for address in resolve(host)]
    except OSError, ValueError:
        return False
    return ipaddress.ip_address(LOOPBACK) in addresses and all(
        address.is_loopback for address in addresses
    )


def _member_headers(login: _Login) -> dict[str, str]:
    return {
        "Cookie": f"{SESSION_COOKIE}={login.session_value.get_secret_value()}",
        EXPECTED_MEMBER_HEADER: str(login.member_id),
    }


def _session_value(response: httpx2.Response) -> SecretStr:
    """登入回應裡的登入憑證：剛好一個、形狀要對。"""
    found = [
        value.partition(";")[0].strip()
        for name, _, value in (
            header.partition("=") for header in response.headers.get_list("Set-Cookie")
        )
        if name.strip() == SESSION_COOKIE
    ]
    if len(found) != 1 or _SESSION_VALUE.fullmatch(found[0]) is None:
        raise LocalApiError(LocalApiProblem.RESPONSE_INVALID)
    return SecretStr(found[0])


def _check_sendable(text: str) -> None:
    """落單的代理字元編不成 UTF-8：不送。（讓 HTTP 套件自己編會丟出帶著整段字的例外。）"""
    try:
        text.encode()
    except UnicodeEncodeError:
        raise LocalApiError(LocalApiProblem.TEXT_REJECTED) from None


def _check_not_compressed(response: httpx2.Response) -> None:
    """已經說了不要壓縮；還是壓縮的就不讀，不會先在記憶體裡解開才數大小。"""
    if response.headers.get("Content-Encoding", "").strip().lower() not in {"", "identity"}:
        raise LocalApiError(LocalApiProblem.RESPONSE_INVALID)


def _read_limited(response: httpx2.Response, limit: int) -> bytes:
    """讀完本文，超過 `limit` 個位元組就停。"""
    _check_not_compressed(response)
    chunks: list[bytes] = []
    size = 0
    for chunk in response.iter_bytes():
        size += len(chunk)
        if size > limit:
            raise LocalApiError(LocalApiProblem.RESPONSE_INVALID)
        chunks.append(chunk)
    return b"".join(chunks)
