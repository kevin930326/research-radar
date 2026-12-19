"""換人測試與金絲雀測試的框架（FR-7、AD-3、ADR-0002、ADR-0047）。

- **端點清單以 `openapi.json` 為準**（AD-3）：`endpoints_in_openapi` 讀出每個「方法＋路徑」。
- **每個端點要登記一次**（`EndpointRegistry.case` 裝飾器）：登記的函式可以先替成員 A 建好私人資料，
  再回傳**一份**請求（`EndpointRequest`：路徑參數、查詢、本文；方法與路徑樣板來自登記的端點）。
  框架拿這一份請求，成員 B 送一次、成員 A 送一次，**只換身分**。
- 框架核對**實際處理請求的路由**（Starlette 路由比對寫進 scope 的 `route`）就是登記的端點：
  路徑打錯、被別的路由接走、方法不對（只對上路徑），結果都不能當證據（`assert_reached`）。
  scope 的路由物件以物件身分對回 app 的路由表；路由表裡沒有的物件（就算樣板與方法都相同）算沒打到。
- 換人測試（沒豁免的端點，`run_cross_member_case`）：B 要得到「看不到」（404 或空清單），A 自己要
  拿得到（對照）。沒有對照，路徑打錯、資料沒建成也會得到 404，換人測試會白白通過。
- 「看不到」的判定（ADR-0002：不回 403，不透露資料存在，`assert_hidden_from_other_member`）：
  - 404：本文要**剛好**是 RFC 9457 的四個欄位（ADR-0047：`type`、`title`、`status`、`code`），
    `application/problem+json`；多帶任何欄位都失敗。
  - 空清單：`items == []`，而且只能有回應模型宣告的清單欄位（Conventions「API」的 `items`、
    `next_cursor`、`total`、`snapshot`，`list_fields_of`）；`total` 沒有或是 0、`next_cursor`
    沒有值；有 `snapshot` 時要剛好是 AD-19 的 `number`（正整數）與 `as_of`（ISO 8601、結尾 `Z`），
    不能夾帶別的內容（ADR-0047）。
- 豁免換人測試時寫 `exempt="理由"` 與 `status=預期狀態碼`；豁免的端點照樣有呼叫函式，
  金絲雀測試一樣會打它，狀態碼不是預期的就失敗。
- 金絲雀（`run_canary_case`）：成員 A 的 email 是固定的金絲雀字串；B 打每個登記的端點，B 的回應
  （本文與標頭）與**這個請求期間**的日誌都不能出現它，也不能出現 A 的 session token。送出前先清空
  捕捉內容，並以這個請求的 request ID 確認日誌真的接到了。
- `coverage_problems` 比對 `openapi.json` 與登記表；`routes_missing_from_openapi` 找出躲在
  `openapi.json` 外面的路由（框架自己的頁面以「實際處理函式＋方法」辨認，不看路徑格式）。單元測試
  要求兩者都沒有問題，所以新增端點卻沒登記時 CI 失敗。
- 串流端點（路由宣告的回應類別是 `text/event-stream`，目前只有問答）：換人與金絲雀測試改用串流的
  判定（檔尾那一節）；其他端點走的仍是上面的判定，一個字都沒變。
- PDF 端點（路由宣告的回應類別是 `application/pdf`，目前只有開啟自己的 PDF，Story 6.7）：瀏覽器
  直接開的網址，打不開時轉址、不回 JSON。換人與金絲雀測試改用轉址的判定（檔尾最後一節）：B 要被
  303 轉到「找不到這份 PDF」頁、拿不到任何內容；A 要拿到 PDF。其他端點一樣不受影響。
"""

import json
import re
import uuid
from collections import Counter
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from datetime import datetime
from http import HTTPStatus
from pathlib import Path
from types import CodeType
from typing import Any, Final
from unittest.mock import patch
from urllib.parse import quote

from fastapi import FastAPI
from fastapi.routing import APIRoute, RouteContext, iter_route_contexts
from fastapi.testclient import TestClient
from httpx2 import Response
from pydantic import BaseModel
from starlette.types import Receive, Scope, Send

from radar.domain.contracts import (
    QaCitationSegment,
    QaDoneEvent,
    QaRouteEvent,
    QaStatusEvent,
)
from radar.domain.qa import QaRoute
from radar.entrypoints.api.app import REQUEST_ID_HEADER
from radar.entrypoints.api.auth import SESSION_COOKIE
from radar.entrypoints.api.problems import PROBLEM_MEDIA_TYPE, PROBLEM_TYPE
from radar.entrypoints.api.qa import EVENT_NAMES as QA_EVENT_NAMES
from radar.entrypoints.api.web import is_web_shell, security_headers

REPO_ROOT = Path(__file__).resolve().parents[2]
OPENAPI_PATH = REPO_ROOT / "openapi.json"

# OpenAPI 的 path item 裡代表 HTTP 方法的鍵（其他鍵如 `parameters`、`summary` 不是端點）。
_OPENAPI_METHODS = frozenset({"get", "put", "post", "delete", "options", "head", "patch", "trace"})

# 金絲雀字串：固定、全專案只有這裡會出現（成員 A 的私人資料裡放它）。
CANARY = "canary-7d3f9a2e-private"
CANARY_EMAIL = f"{CANARY}@example.com"

# 換人測試「看不到」的 404：剛好是這個本文（ADR-0047 的四個欄位），多一個欄位都不行。
NOT_FOUND_CODE = "not_found"
NOT_FOUND_PROBLEM: Mapping[str, object] = {
    "type": PROBLEM_TYPE,
    "title": HTTPStatus.NOT_FOUND.phrase,
    "status": HTTPStatus.NOT_FOUND.value,
    "code": NOT_FOUND_CODE,
}
# Conventions「API」的清單欄位：B 拿到空清單時，只能有回應模型宣告的這幾個欄位。
LIST_ENVELOPE = frozenset({"items", "next_cursor", "total", "snapshot"})
# 清單裡的 `snapshot`：AD-19「API 回應都含 `snapshot`（`number` 與 `as_of`）」；`number` 是遞增的
# 整數（快照 1 起），`as_of` 照 Conventions「時間」是 ISO 8601、結尾 `Z`。只准剛好這個形狀
# （ADR-0047）。
SNAPSHOT_FIELDS = frozenset({"number", "as_of"})
_SNAPSHOT_AS_OF = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d{1,6})?Z")

# 中介層記的「一個請求結束」那筆日誌（radar/entrypoints/api/app.py）。
REQUEST_FINISHED_EVENT = "請求完成"

_PATH_PARAM = re.compile(r"\{([^{}]+)\}")


@dataclass(frozen=True, order=True)
class Endpoint:
    """一個端點：HTTP 方法（大寫）＋ `openapi.json` 裡的路徑樣板（`/api/v1/papers/{paper_id}`）。"""

    method: str
    path: str

    def __str__(self) -> str:
        return f"{self.method} {self.path}"


@dataclass(frozen=True)
class Member:
    """測試裡的一位成員：ID、登入後的 session token、email。"""

    member_id: str
    token: str
    email: str


# 對照（成員 A 自己送）准用的狀態碼：讀取 200、建一筆新的 201。只准這兩個，框架只會更嚴。
OWNER_STATUSES: Final = frozenset({200, 201})


@dataclass(frozen=True)
class EndpointRequest:
    """一個用例唯一的一份請求：路徑參數、查詢、本文。

    方法與路徑樣板來自登記的端點，用例改不了；成員 A 與成員 B 送的就是這一份，只換身分。
    """

    path_params: Mapping[str, str] = field(default_factory=dict)
    query: Mapping[str, str] = field(default_factory=dict)
    body: Any = None
    # 串流端點：用例建的、成員 A 的對照裡出處要剛好是這幾篇的論文 ID（字串）。不交（空的）時串流的
    # 換人測試直接失敗；其他端點不看（#217 留下的 M1）。
    owner_paper_ids: frozenset[str] = frozenset()
    # 原始內容的請求（Story 6.2 收檔的 PUT，本文是 PDF 本身）：`content` 有值時送它、不送 `body`；
    # `headers` 是這個端點要的標頭（例如原始檔名），兩位成員送的一樣。
    content: bytes | None = None
    headers: Mapping[str, str] = field(default_factory=dict)
    # 成員 A 自己送這一份要拿到的狀態碼（剛好這個值）：讀取是 200；收檔的 PUT 建一筆新的，是 201。
    # 只准 `OWNER_STATUSES` 裡的值（對照一定是「主人拿得到」，不能設成 404 之類讓對照失效）。
    owner_status: int = 200

    def __post_init__(self) -> None:
        if self.content is not None and self.body is not None:
            raise ValueError("content 與 body 只能給一個")
        if self.owner_status not in OWNER_STATUSES:
            raise ValueError(f"owner_status 只能是 {sorted(OWNER_STATUSES)}")


@dataclass(frozen=True)
class ReachedRoute:
    """實際處理請求的那條路由：路徑樣板（含 router 的前綴）與它接受的方法。"""

    path: str | None
    methods: frozenset[str]

    def __str__(self) -> str:
        return f"{'/'.join(sorted(self.methods)) or '任何方法'} {self.path}"


@dataclass(frozen=True)
class SentRequest:
    """送出去的一個請求：回應，以及實際處理它的路由。

    沒有路由接手，或 scope 裡的路由物件不在 app 的路由表裡（`_reached`），都是 None。
    """

    response: Response
    route: ReachedRoute | None


class _RouteRecorder:
    """包住 app 的 ASGI 程式：記下最後一個請求由哪一條路由處理。

    Starlette 的路由比對把選中的路由寫進 scope 的 `route`（同一個 dict 一路傳下去）。完全對上
    （`Match.FULL`）與只有路徑對上、方法不對（`PARTIAL`，回 405）都會寫，所以方法要另外核對。
    """

    def __init__(self, app: FastAPI) -> None:
        self.app = app
        self.route: object | None = None

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        try:
            await self.app(scope, receive, send)
        finally:
            if scope["type"] == "http":
                self.route = scope.get("route")


def _reached(app: FastAPI, route: object | None) -> ReachedRoute | None:
    """把 scope 裡的路由物件對回 app 的路由表（`include_router` 的前綴也算進路徑樣板）。

    以物件身分（`is`）找路由表裡的那一條；路由表裡沒有這個物件就回 None（算沒打到）。不拿物件
    自己的 `path_format`／`methods` 補：子應用或中介層留下一個樣板與方法都相同的別的路由物件，
    不能當成打到了登記的端點。
    """
    if route is None:
        return None
    for context in iter_route_contexts(app.routes):
        if context.original_route is route:
            return ReachedRoute(context.path_format, frozenset(context.methods or ()))
    return None


def endpoint_url(endpoint: Endpoint, path_params: Mapping[str, str]) -> str:
    """把路徑參數填進端點的路徑樣板（每個值都編碼，`/` 也是）。

    Raises:
        ValueError: 給的路徑參數和樣板裡的不一樣（少給或多給）。
    """
    names = _PATH_PARAM.findall(endpoint.path)
    if set(names) != set(path_params):
        raise ValueError(
            f"{endpoint} 的路徑參數要剛好是 {sorted(names)}，實際給了 {sorted(path_params)}"
        )
    return _PATH_PARAM.sub(
        lambda match: quote(str(path_params[match.group(1)]), safe=""), endpoint.path
    )


class PermissionContext:
    """登記的呼叫函式拿到的東西：app、資料的主人（成員 A）、呼叫的人（成員 B）。

    `extras` 給需要資料庫的用例放連線（例如整合測試放 `Database`），框架本身不用它。
    `client` 送出的每個請求都會記下實際處理它的路由（`send` 用它核對）。
    """

    def __init__(
        self,
        *,
        app: FastAPI,
        owner: Member,
        other: Member,
        origin: str,
        extras: Mapping[str, Any] | None = None,
        base_url: str = "https://testserver",
    ) -> None:
        self.app = app
        self.owner = owner
        self.other = other
        self.origin = origin
        self.extras: Mapping[str, Any] = dict(extras or {})
        self._recorder = _RouteRecorder(app)
        self.client = TestClient(self._recorder, base_url=base_url)

    def send(
        self,
        member: Member,
        endpoint: Endpoint,
        request: EndpointRequest,
        *,
        request_id: str | None = None,
        follow_redirects: bool = True,
    ) -> SentRequest:
        """以 `member` 的身分送登記的端點：方法與路徑樣板來自 `endpoint`，其餘來自 `request`。
        `follow_redirects` 只有 PDF 端點的判定關掉（要看轉址本身）。"""
        headers = {} if request_id is None else {REQUEST_ID_HEADER: request_id}
        headers = {**request.headers, **headers}
        body: dict[str, Any] = (
            {"json": request.body} if request.content is None else {"content": request.content}
        )
        self._recorder.route = None
        response = self._send(
            member,
            endpoint.method,
            endpoint_url(endpoint, request.path_params),
            params=dict(request.query),
            headers=headers,
            follow_redirects=follow_redirects,
            **body,
        )
        return SentRequest(response, _reached(self.app, self._recorder.route))

    def as_other(self, method: str, path: str, **kwargs: Any) -> Response:
        """以成員 B 的身分送任意請求（帶 B 的 session cookie 與本站的 Origin）。

        換人測試的目標請求由框架送（`send`）；這個只給準備資料或檢查 session 用。
        """
        return self._send(self.other, method, path, **kwargs)

    def as_owner(self, method: str, path: str, **kwargs: Any) -> Response:
        """以成員 A（資料的主人）的身分送任意請求；例如呼叫函式經 API 替 A 建資料。"""
        return self._send(self.owner, method, path, **kwargs)

    def _send(self, member: Member, method: str, path: str, **kwargs: Any) -> Response:
        headers = {
            "Cookie": f"{SESSION_COOKIE}={member.token}",
            "Origin": self.origin,
            **kwargs.pop("headers", {}),
        }
        self.client.cookies.clear()
        return self.client.request(method, path, headers=headers, **kwargs)


EndpointCall = Callable[[PermissionContext], EndpointRequest]


@dataclass(frozen=True)
class EndpointCase:
    """一個端點的登記：怎麼準備資料、送哪一份請求（`call`）。

    `exempt_reason` 有值就不跑換人測試（金絲雀照跑），這時 `expected_status` 是成員 B 打它的預期
    狀態碼；沒豁免時預期一律是「看不到」，不寫狀態碼。
    """

    endpoint: Endpoint
    call: EndpointCall
    exempt_reason: str | None = None
    expected_status: int | None = None


class EndpointRegistry:
    """端點的登記表。一個端點只能登記一次。"""

    def __init__(self) -> None:
        self._cases: dict[Endpoint, EndpointCase] = {}

    def case(
        self,
        method: str,
        path: str,
        *,
        exempt: str | None = None,
        status: int | None = None,
    ) -> Callable[[EndpointCall], EndpointCall]:
        """登記一個端點。被裝飾的函式回傳這個端點的一份請求（`EndpointRequest`）。

        `exempt` 是豁免換人測試的理由（不能空白），豁免時 `status` 寫成員 B 打它的預期狀態碼。

        Raises:
            ValueError: 同一個端點登記兩次。
        """
        endpoint = Endpoint(method.upper(), path)

        def register(call: EndpointCall) -> EndpointCall:
            if endpoint in self._cases:
                raise ValueError(f"{endpoint} 登記了兩次")
            self._cases[endpoint] = EndpointCase(endpoint, call, exempt, status)
            return call

        return register

    @property
    def cases(self) -> Mapping[Endpoint, EndpointCase]:
        return dict(self._cases)


def endpoints_in_openapi(document: Mapping[str, Any]) -> frozenset[Endpoint]:
    """`openapi.json` 列出的每個端點（方法＋路徑樣板）。"""
    return frozenset(
        Endpoint(method.upper(), path)
        for path, item in document.get("paths", {}).items()
        for method in item
        if method in _OPENAPI_METHODS
    )


def list_fields_of(document: Mapping[str, Any], endpoint: Endpoint) -> frozenset[str]:
    """端點 200 回應的模型宣告了哪些清單欄位（`LIST_ENVELOPE` 裡的）；沒有 `items` 表示不是清單。"""
    operation = document.get("paths", {}).get(endpoint.path, {}).get(endpoint.method.lower(), {})
    content = operation.get("responses", {}).get("200", {}).get("content", {})
    schema = content.get("application/json", {}).get("schema", {})
    ref = schema.get("$ref")
    if isinstance(ref, str) and ref.startswith("#/components/schemas/"):
        schema = document.get("components", {}).get("schemas", {}).get(ref.rsplit("/", 1)[1], {})
    return frozenset(schema.get("properties", {})) & LIST_ENVELOPE


def coverage_problems(
    document: Mapping[str, Any], cases: Mapping[Endpoint, EndpointCase]
) -> list[str]:
    """`openapi.json` 與登記表對不上的地方；空清單表示每個端點都有換人測試或寫了理由與預期狀態碼的
    豁免。"""
    documented = endpoints_in_openapi(document)
    problems = [
        f"這個端點沒有換人測試：{endpoint}" for endpoint in sorted(documented - cases.keys())
    ]
    problems += [
        f"登記了 openapi.json 沒有的端點：{endpoint}"
        for endpoint in sorted(cases.keys() - documented)
    ]
    problems += [
        f"豁免換人測試要寫理由：{endpoint}"
        for endpoint, case in sorted(cases.items())
        if case.exempt_reason is not None and not case.exempt_reason.strip()
    ]
    problems += [
        f"豁免的端點要寫預期狀態碼：{endpoint}"
        for endpoint, case in sorted(cases.items())
        if case.exempt_reason is not None and case.expected_status is None
    ]
    problems += [
        f"沒豁免的端點不寫預期狀態碼（預期一律是 404 或空清單）：{endpoint}"
        for endpoint, case in sorted(cases.items())
        if case.exempt_reason is None and case.expected_status is not None
    ]
    return problems


# 不在 openapi.json 裡也可以的路由，以「實際處理函式＋方法」辨認，不看路徑格式：
# - FastAPI 自己的文件頁（/openapi.json、/docs、/docs/oauth2-redirect、/redoc）：處理函式要是
#   FastAPI 的那幾個（每個 app 各有一份閉包，比對函式的程式碼物件），方法要一樣。
# - 成員版前端的頁面殼（`mount_web` 的 `/{path:path}`，攤開後是 `/{path}`）：處理程式要是頁面殼
#   本身、不設方法清單（它自己只對 GET／HEAD 回頁面殼）。
# - 健康檢查的 HEAD：要和同一個路徑的 GET 用同一個處理函式。
# 每一種都只能出現一次。
WEB_SHELL_PATH = "/{path}"
UNDOCUMENTED_HEAD_PATHS = frozenset({"/healthz", "/readyz"})

_DocRoutes = Mapping[str, tuple[frozenset[str], CodeType | None]]


def _fastapi_doc_routes() -> _DocRoutes:
    """一個全新的 FastAPI 自己帶的路由：路徑 → （方法, 處理函式的程式碼物件）。"""
    return {
        str(context.path_format): (
            frozenset(context.methods or ()),
            getattr(context.endpoint, "__code__", None),
        )
        for context in iter_route_contexts(FastAPI().routes)
        if not isinstance(context.original_route, APIRoute)
    }


def _framework_route_kind(context: RouteContext, doc_routes: _DocRoutes) -> str | None:
    """這條非 API 路由是哪一種框架頁面；處理函式或方法對不上就回 None。"""
    path = str(context.path_format)
    route = context.original_route
    endpoint = getattr(route, "endpoint", None)
    methods = getattr(route, "methods", None)
    if path == WEB_SHELL_PATH and is_web_shell(endpoint) and methods is None:
        return "前端的頁面殼"
    expected = doc_routes.get(path)
    if expected is None:
        return None
    expected_methods, expected_code = expected
    code = getattr(endpoint, "__code__", None)
    if frozenset(methods or ()) == expected_methods and code is not None and code is expected_code:
        return f"FastAPI 的文件頁 {path}"
    return None


def routes_missing_from_openapi(app: FastAPI) -> list[str]:
    """app 上有、`openapi.json` 卻沒列的路由（例如 `include_in_schema=False`）：會躲過換人測試。"""
    documented = endpoints_in_openapi(app.openapi())
    doc_routes = _fastapi_doc_routes()
    # iter_route_contexts 把 include_router 裝進來的路由攤開（app.routes 只看得到 router 物件）。
    contexts = list(iter_route_contexts(app.routes))
    get_handlers = {
        str(context.path_format): context.original_route.endpoint
        for context in contexts
        if isinstance(context.original_route, APIRoute) and "GET" in (context.methods or ())
    }
    missing: list[str] = []
    framework_seen: Counter[str] = Counter()
    endpoints_seen: Counter[Endpoint] = Counter()
    for context in contexts:
        path = str(context.path_format)
        route = context.original_route
        if not isinstance(route, APIRoute):
            kind = _framework_route_kind(context, doc_routes)
            if kind is None:
                missing.append(
                    f"不是一般 API 路由、也不是框架自己的頁面（處理函式或方法對不上）：{path}"
                )
            else:
                framework_seen[kind] += 1
            continue
        for method in sorted(context.methods or ()):
            endpoint = Endpoint(method, path)
            endpoints_seen[endpoint] += 1
            if endpoint in documented:
                continue
            if method == "HEAD" and path in UNDOCUMENTED_HEAD_PATHS:
                if context.methods != {"HEAD"} or get_handlers.get(path) is not route.endpoint:
                    missing.append(f"健康檢查的 HEAD 要和 GET 用同一個處理函式：{endpoint}")
                continue
            missing.append(f"沒有列進 openapi.json：{endpoint}")
    missing += [
        f"框架自己的頁面裝了不只一次：{kind}"
        for kind, count in sorted(framework_seen.items())
        if count > 1
    ]
    missing += [
        f"同一個端點裝了不只一次：{endpoint}"
        for endpoint, count in sorted(endpoints_seen.items())
        if count > 1
    ]
    return missing


def _media_type(response: Response) -> str:
    return response.headers.get("content-type", "").split(";", 1)[0].strip().lower()


def assert_reached(sent: SentRequest, endpoint: Endpoint, who: str) -> None:
    """實際處理這個請求的路由，就是登記的端點（路徑樣板相同、接受這個方法）。

    Raises:
        AssertionError: 沒有路由接手（找不到路徑）、被別的路由接走、只對上路徑（方法不對）。
    """
    route = sent.route
    reached = route is not None and route.path == endpoint.path and endpoint.method in route.methods
    assert reached, (
        f"{who}的請求沒有打到登記的端點 {endpoint}：實際處理的路由是 {route or '沒有'}"
        f"（{sent.response.status_code}），這個結果不能當證據"
    )


def assert_hidden_from_other_member(
    response: Response, *, list_fields: frozenset[str] = LIST_ENVELOPE
) -> None:
    """換人測試的預期：404（剛好是 RFC 9457 的四個欄位、代碼 not_found）或空清單。

    `list_fields` 是空清單可以有的欄位（框架從端點的回應模型推出，`list_fields_of`）；沒有 `items`
    表示這個端點不是清單，只接受 404。

    Raises:
        AssertionError: 其他結果（含 403：回 403 等於告訴對方資料存在，ADR-0002），或 404／空清單
            多帶了欄位，或空清單的 `snapshot` 不是剛好 `number` 與 `as_of`
            （`snapshot_is_well_formed`）。
    """
    if response.status_code == 404:
        assert _media_type(response) == PROBLEM_MEDIA_TYPE, (
            f"404 但不是 {PROBLEM_MEDIA_TYPE}：{response.headers.get('content-type')}"
        )
        body = response.json()
        assert body == NOT_FOUND_PROBLEM, (
            f"404 的本文要剛好是 RFC 9457 的四個欄位（ADR-0047），不能多帶或少帶：{body}"
        )
        return
    assert response.status_code == 200, (
        f"成員 B 看別人的資料要得到 404 或空清單，實際是 {response.status_code}：{response.text}"
    )
    assert _media_type(response) == "application/json", (
        f"200 但不是 application/json：{response.headers.get('content-type')}"
    )
    body = response.json()
    assert isinstance(body, dict), f"200 但不是清單的回應：{response.text}"
    assert "items" in list_fields, (
        f"這個端點的回應模型不是清單（沒有 items），成員 B 只能拿到 404：{response.text}"
    )
    extra = sorted(body.keys() - list_fields)
    assert not extra, f"成員 B 的空清單多了回應模型以外的欄位 {extra}：{response.text}"
    assert body.get("items") == [], f"成員 B 拿到了成員 A 的資料：{response.text}"
    # 清單是空的、總數卻不是 0：等於透露了 A 的資料筆數。
    assert body.get("total") in (None, 0), f"成員 B 看得到成員 A 的資料筆數：{response.text}"
    assert body.get("next_cursor") is None, f"成員 B 的空清單卻有下一頁：{response.text}"
    if "snapshot" in body:
        assert snapshot_is_well_formed(body["snapshot"]), (
            "成員 B 的空清單的 snapshot 要剛好是 number（正整數）與 as_of（ISO 8601、結尾 Z），"
            f"不能夾帶別的內容：{response.text}"
        )


def snapshot_is_well_formed(value: object) -> bool:
    """`snapshot` 是不是剛好 AD-19 的形狀：只有 `number`（正整數）與 `as_of`（ISO 8601、結尾 `Z`）。

    null、字串、多一個或少一個欄位、`number` 是布林或字串、`as_of` 不是合法的時間都不算。
    """
    if not isinstance(value, dict) or value.keys() != SNAPSHOT_FIELDS:
        return False
    number, as_of = value["number"], value["as_of"]
    if type(number) is not int or number < 1:
        return False
    if not isinstance(as_of, str) or _SNAPSHOT_AS_OF.fullmatch(as_of) is None:
        return False
    try:
        datetime.fromisoformat(as_of)
    except ValueError:
        return False
    return True


def assert_visible_to_owner(response: Response, *, status: int = 200) -> None:
    """對照的預期：成員 A 自己打同一筆資料，剛好 `status`（預設 200）且有內容（清單的話 `items`
    不是空的）。

    Raises:
        AssertionError: 拿不到（路徑打錯、資料沒建成、權限寫錯把主人也擋掉）。
    """
    assert response.status_code == status, (
        f"對照失敗：成員 A 自己也拿不到（{response.status_code}），換人測試的 404 不能當證據："
        f"{response.text}"
    )
    body = response.json()
    if isinstance(body, dict) and "items" in body:
        assert body["items"], f"對照失敗：成員 A 自己的清單是空的：{response.text}"
    else:
        assert body, f"對照失敗：回應是空的：{response.text}"


def run_cross_member_case(case: EndpointCase, ctx: PermissionContext) -> None:
    """換人測試：同一份請求，成員 B 送要「看不到」，接著成員 A 送要拿得到；兩次都要打到登記的端點。

    Raises:
        AssertionError: 任何一項不符合。
        ValueError: 這個端點是豁免的。
    """
    if case.exempt_reason is not None:
        raise ValueError(f"{case.endpoint} 豁免換人測試，不能跑")
    if is_stream_endpoint(ctx.app, case.endpoint):  # 串流端點（見檔尾那一節）
        run_stream_cross_member_case(case, ctx)
        return
    if is_pdf_endpoint(ctx.app, case.endpoint):  # PDF 端點（見檔尾最後一節）
        run_pdf_cross_member_case(case, ctx)
        return
    request = case.call(ctx)
    other = ctx.send(ctx.other, case.endpoint, request)
    assert_reached(other, case.endpoint, "成員 B ")
    assert_hidden_from_other_member(
        other.response, list_fields=list_fields_of(ctx.app.openapi(), case.endpoint)
    )
    owner = ctx.send(ctx.owner, case.endpoint, request)
    assert_reached(owner, case.endpoint, "對照（成員 A）")
    assert_visible_to_owner(owner.response, status=request.owner_status)


def request_log_records(logs: str, request_id: str) -> list[dict[str, Any]]:
    """日誌（每行一筆 JSON）裡屬於這個 request ID 的紀錄。"""
    records: list[dict[str, Any]] = []
    for line in logs.splitlines():
        try:
            record = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(record, dict) and record.get("request_id") == request_id:
            records.append(record)
    return records


def run_canary_case(
    case: EndpointCase, ctx: PermissionContext, read_logs: Callable[[], str]
) -> None:
    """金絲雀測試：成員 B 送這個端點的請求，回應與這段期間的日誌都不能有 A 的金絲雀或 token。

    `read_logs` 每次呼叫回傳上次之後的日誌並清空（例如 pytest 的 `capsys.readouterr()`）。送出前先
    清空一次（準備資料、兩位成員登入留下的不算），送出時帶一個新的 request ID，日誌裡要有這個 ID 的
    「請求完成」，才算真的接到了這個請求的日誌。日誌設定（`configure_logging()`）要在測試本體裡呼叫：
    在 fixture（setup 階段）設定的話，handler 綁到 setup 階段的輸出，`capsys` 讀不到這個請求的日誌，
    這裡會報錯。

    Raises:
        AssertionError: 沒打到登記的端點、狀態不是預期的（豁免）或不是「看不到」（沒豁免）、沒接到
            這個請求的日誌、出現了金絲雀或 A 的 token。
    """
    if case.exempt_reason is None and is_stream_endpoint(ctx.app, case.endpoint):
        run_stream_canary_case(case, ctx, read_logs)  # 串流端點（見檔尾那一節）
        return
    if case.exempt_reason is None and is_pdf_endpoint(ctx.app, case.endpoint):
        run_pdf_canary_case(case, ctx, read_logs)  # PDF 端點（見檔尾最後一節）
        return
    request = case.call(ctx)
    read_logs()
    request_id = uuid.uuid4().hex
    sent = ctx.send(ctx.other, case.endpoint, request, request_id=request_id)
    logs = read_logs()

    assert_reached(sent, case.endpoint, "成員 B ")
    if case.exempt_reason is None:
        assert_hidden_from_other_member(
            sent.response, list_fields=list_fields_of(ctx.app.openapi(), case.endpoint)
        )
    else:
        assert sent.response.status_code == case.expected_status, (
            f"成員 B 打 {case.endpoint} 預期 {case.expected_status}，實際是 "
            f"{sent.response.status_code}：{sent.response.text}"
        )
    assert sent.response.headers.get(REQUEST_ID_HEADER) == request_id, (
        f"回應的 {REQUEST_ID_HEADER} 不是送出去的那一個"
    )
    finished = [
        record
        for record in request_log_records(logs, request_id)
        if record.get("event") == REQUEST_FINISHED_EVENT
    ]
    assert finished, (
        f"沒有接到這個請求（{request_id}）的「{REQUEST_FINISHED_EVENT}」日誌，"
        "「日誌裡沒有金絲雀」不能當證據"
    )
    labels = {CANARY: "金絲雀", ctx.owner.token: "成員 A 的 session token"}
    leaked = secrets_found([*response_texts(sent.response), logs], labels)
    assert leaked == [], (
        f"成員 B 打 {case.endpoint} 的回應或日誌出現了：{'、'.join(labels[s] for s in leaked)}"
    )


def response_texts(response: Response) -> list[str]:
    """回應裡要檢查的文字：本文與每個標頭的名稱和值。"""
    return [response.text, *(f"{name}: {value}" for name, value in response.headers.items())]


def secrets_found(texts: Iterable[str], secrets: Iterable[str]) -> list[str]:
    """`texts` 裡出現了哪些秘密字串（金絲雀、別人的 token）；空清單表示都沒出現。"""
    joined = "\n".join(texts)
    return [secret for secret in secrets if secret in joined]


# --- 串流端點（Story 5.2、ADR-0072；Kevin 2026-12-09 決定 1「甲」）------------------------------
#
# 回應是 SSE（`text/event-stream`）的端點放不進「404 或空清單」：成員 B 問一題一定是 200 加一條
# 串流。哪些端點走這一套，看 app 路由表裡那條路由**宣告的回應類別**（`response_class` 的
# `media_type`），不看 B 實際拿到的內容型別：一般端點不管回什麼，走的都是上面原本的判定，一個字
# 都沒變；宣告成串流的端點回的不是串流，在這裡失敗。
#
# 「看不到」的串流判定（`assert_stream_hidden_from_other_member`），比照空清單的嚴格程度：
# - 200、`text/event-stream`；本文沒有 `\r`、以空行結尾；每一段要嘛剛好是端點的保持連線註解
#   （`: keep-alive`），要嘛剛好一行 `event`、一行 `data`；名稱在問答的六種之內，`data` 是沒有重複
#   鍵的 JSON、通過那種事件的 Pydantic 模型（`stream_events`）。
# - 事件剛好依序是 `status`（`searching`）、`route`（`not_found`、沒有主題）、`done`：沒有
#   `citation`（出處＝A 的論文）、沒有 `text`（模型寫的字，模型看到的就是檢索到的論文）、沒有
#   `error`（中途壞掉的串流不能當「看不到」的證據），路由也不能透露「找到了」。
# - `done` 裡的「可能相關、但沒有摘要」清單是空的（清單裡是論文 ID）、`grounded` 為假、
#   `dropped_citations` 是 0、`provenance` 是 null（沒有呼叫模型）。
# 換人測試（`run_stream_cross_member_case`）另外要求：A 自己問（對照）要有出處；B 的串流（本文與
# 標頭）不能有 A 的串流裡出處的論文 ID，也不能有金絲雀與 A 的 session token。

EVENT_STREAM_MEDIA_TYPE = "text/event-stream"
# B 的「看不到」串流只准這三種事件（`citation`、`text`、`error` 都不行）。
STREAM_HIDDEN_EVENTS = frozenset({"status", "route", "done"})
# B 的「看不到」串流前兩個事件要剛好是這兩個（`done` 另外核對）。
STREAM_HIDDEN_PREFIX: tuple[tuple[str, BaseModel], ...] = (
    ("status", QaStatusEvent(code="searching")),
    ("route", QaRouteEvent(route=QaRoute.NOT_FOUND)),
)
# 端點唯一會送的註解行（`radar/entrypoints/api/qa.py` 的 `KEEP_ALIVE`）。
STREAM_KEEP_ALIVE = ": keep-alive"
# B 的「看不到」串流的標頭（第五次複查 H4）：只准端點固定的這幾個（值要剛好一樣）、全站中介層的
# 安全標頭（`security_headers()`，值要剛好一樣）、request ID（格式同 `app.py`）；每個標頭只能出現
# 一次。多一個標頭（例如筆數）、值不一樣都算可能帶出 A 的資料。
STREAM_FIXED_HEADERS: Mapping[str, str] = {
    "content-type": "text/event-stream; charset=utf-8",
    "cache-control": "no-store, no-transform",
    "x-accel-buffering": "no",
}
_STREAM_REQUEST_ID = re.compile(r"[A-Za-z0-9._-]{1,64}")
# 沒帶 request ID 時伺服器產生 ID 的模組（`resolve_request_id` 用的是這個模組裡的 `uuid`）。
_REQUEST_ID_MODULE = "radar.entrypoints.api.app"
_STREAM_EVENT_MODELS: Mapping[str, type[BaseModel]] = {
    name: model for model, name in QA_EVENT_NAMES.items()
}


def is_stream_endpoint(app: FastAPI, endpoint: Endpoint) -> bool:
    """app 路由表裡處理這個端點的路由，宣告的回應類別是不是 SSE（`text/event-stream`）。

    找不到這個端點的路由就回 False（走原本的判定，原本的判定會因為沒打到登記的端點而失敗）。
    """
    for context in iter_route_contexts(app.routes):
        route = context.original_route
        if not isinstance(route, APIRoute) or context.path_format != endpoint.path:
            continue
        if endpoint.method not in (context.methods or ()):
            continue
        # 沒有指定 response_class 時，FastAPI 放的是 `Default(JSONResponse)`（值在 `.value`）。
        response_class = getattr(route.response_class, "value", route.response_class)
        return getattr(response_class, "media_type", None) == EVENT_STREAM_MEDIA_TYPE
    return False


def stream_events(response: Response) -> list[tuple[str, BaseModel]]:
    """把 SSE 回應拆成（事件名稱, 驗過的模型）。

    Raises:
        AssertionError: 不是 `text/event-stream`、某個事件不是剛好一行 `event` 加一行 `data`、
            名稱不在問答的六種之內、內容不是 JSON 或通不過那種事件的模型。
    """
    assert _media_type(response) == EVENT_STREAM_MEDIA_TYPE, (
        f"串流端點的回應要是 {EVENT_STREAM_MEDIA_TYPE}：{response.headers.get('content-type')}"
    )
    text = response.text
    # 瀏覽器把單獨的 `\r` 也當換行；端點只送 `\n`，有 `\r` 就是格式不對。
    assert "\r" not in text, f"串流裡有 \\r：{text!r}"
    # 每一段都要以空行結束；最後一段沒有空行，瀏覽器還不會把它當成事件。
    assert text == "" or text.endswith("\n\n"), f"串流的最後一段沒有以空行結束：{text!r}"
    events: list[tuple[str, BaseModel]] = []
    for block in text.split("\n\n")[:-1]:
        # 註解行只准端點的保持連線那一行（別的註解可能夾帶內容，而且瀏覽器會略過、測不到）。
        if block == STREAM_KEEP_ALIVE:
            continue
        lines = block.split("\n")
        assert len(lines) == 2, f"每個事件要剛好一行 event、一行 data：{block!r}"
        name_line, data_line = lines
        assert name_line.startswith("event: "), f"事件少了 event 行：{block!r}"
        assert data_line.startswith("data: "), f"事件少了 data 行：{block!r}"
        name = name_line.removeprefix("event: ")
        model = _STREAM_EVENT_MODELS.get(name)
        assert model is not None, f"不認得的事件 {name!r}：{block!r}"
        data = json.loads(data_line.removeprefix("data: "), object_pairs_hook=_no_duplicate_keys)
        events.append((name, model.model_validate(data)))
    return events


def _no_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    """`json.loads` 的 `object_pairs_hook`：同一個物件裡重複的鍵（後面的會蓋掉前面的、藏住內容）
    算格式不對。"""
    keys = [key for key, _ in pairs]
    duplicated = sorted({key for key in keys if keys.count(key) > 1})
    assert not duplicated, f"JSON 物件有重複的鍵 {duplicated}"
    return dict(pairs)


def assert_stream_hidden_from_other_member(response: Response) -> None:
    """串流端點換人測試的預期：200 加一條「什麼都沒找到」的串流（見上面這一節開頭的說明）。

    Raises:
        AssertionError: 不是 200 的 SSE、事件格式不對、有 `status`／`route`／`done` 以外的事件、
            `done` 不是剛好一個且在最後、`done` 帶了論文或來歷。
    """
    assert response.status_code == 200, (
        f"成員 B 打串流端點要得到 200 加一條空的串流，實際是 {response.status_code}："
        f"{response.text}"
    )
    events = stream_events(response)
    names = [name for name, _ in events]
    extra = sorted(set(names) - STREAM_HIDDEN_EVENTS)
    assert not extra, f"成員 B 的串流多了 {extra} 事件（可能帶出成員 A 的資料）：{response.text}"
    assert names.count("done") == 1, f"成員 B 的串流要剛好一個 done：{names}"
    assert names[-1] == "done", f"成員 B 的串流的 done 要在最後：{names}"
    assert tuple(events[:-1]) == STREAM_HIDDEN_PREFIX, (
        f"成員 B 的串流要剛好是 status（searching）、route（not_found）、done：{response.text}"
    )
    done = events[-1][1]
    assert isinstance(done, QaDoneEvent)
    assert_stream_headers_are_fixed(response)
    assert done.no_abstract == (), f"成員 B 的 done 帶了論文清單：{response.text}"
    assert done.grounded is False, f"成員 B 的回答有根據（找到了論文）：{response.text}"
    assert done.dropped_citations == 0, f"成員 B 的回答丟過出處（模型寫過字）：{response.text}"
    assert done.provenance is None, f"成員 B 的問題呼叫了模型（檢索到了論文）：{response.text}"


def assert_stream_headers_are_fixed(response: Response) -> None:
    """B 的串流的標頭只能是固定的那幾個（`STREAM_FIXED_HEADERS`、全站安全標頭、request ID）。

    Raises:
        AssertionError: 多了別的標頭、同一個標頭出現兩次、值和固定的不一樣、少了固定的標頭。
    """
    expected = {name.lower(): value for name, value in security_headers().items()}
    expected |= STREAM_FIXED_HEADERS
    names = [name.lower() for name, _ in response.headers.multi_items()]
    repeated = sorted({name for name in names if names.count(name) > 1})
    assert not repeated, f"成員 B 的串流有重複的標頭 {repeated}"
    actual = {name.lower(): value for name, value in response.headers.multi_items()}
    request_id = actual.pop(REQUEST_ID_HEADER.lower(), None)
    assert request_id is not None, f"成員 B 的串流沒有 {REQUEST_ID_HEADER}"
    assert _STREAM_REQUEST_ID.fullmatch(request_id), (
        f"成員 B 的串流的 {REQUEST_ID_HEADER} 格式不對：{request_id!r}"
    )
    extra = sorted(actual.keys() - expected.keys())
    assert not extra, f"成員 B 的串流多了標頭 {extra}（可能帶出成員 A 的資料）"
    missing = sorted(expected.keys() - actual.keys())
    assert not missing, f"成員 B 的串流少了固定的標頭 {missing}"
    different = sorted(name for name in expected if actual[name] != expected[name])
    assert not different, f"成員 B 的串流這些標頭的值不是固定的：{different}"


def assert_stream_visible_to_owner(response: Response) -> frozenset[str]:
    """串流端點的對照：成員 A 自己問要有出處、正常結束；回傳出處的論文 ID（字串）。

    Raises:
        AssertionError: 不是 200 的 SSE、沒有出處（路徑打錯、資料沒建成、檢索沒找到 A 的論文）、
            有 `error`、沒有以 `done` 結束。
    """
    assert response.status_code == 200, (
        f"對照失敗：成員 A 自己問也不是 200（{response.status_code}），換人測試不能當證據："
        f"{response.text}"
    )
    events = stream_events(response)
    names = [name for name, _ in events]
    assert "error" not in names, f"對照失敗：成員 A 的串流有 error：{names}"
    assert names.count("done") == 1, f"對照失敗：成員 A 的串流要剛好一個 done：{names}"
    assert names[-1:] == ["done"], f"對照失敗：成員 A 的串流沒有以 done 結束：{names}"
    cited = frozenset(
        str(payload.paper_id) for _, payload in events if isinstance(payload, QaCitationSegment)
    )
    assert cited, f"對照失敗：成員 A 自己問沒有出處，換人測試的空串流不能當證據：{response.text}"
    return cited


def assert_owner_cited_case_papers(cited: frozenset[str], expected: frozenset[str]) -> None:
    """串流端點的對照：成員 A 的出處要剛好是用例建的那幾篇（#217 留下的 M1）。只看「有出處」
    不夠：檢索找到的是別篇（例如共用的論文）時，B 那邊的「看不到」就不是在證明 A 的私人論文藏住了。

    Raises:
        AssertionError: 用例沒交出論文 ID；出處和用例建的不一樣（多了、少了、換成別篇）。
    """
    assert expected, "串流用例要在 EndpointRequest.owner_paper_ids 交出它建的論文 ID"
    assert cited == expected, (
        f"對照失敗：成員 A 的出處（{sorted(cited)}）不是用例建的論文（{sorted(expected)}），"
        "換人測試不能當證據"
    )


def run_stream_cross_member_case(case: EndpointCase, ctx: PermissionContext) -> None:
    """串流端點的換人測試：同一份請求，B 送要拿到空的串流，A 送要有出處；B 的串流（本文與標頭）
    不能有 A 的出處論文 ID、金絲雀、A 的 session token；兩次都要打到登記的端點。

    Raises:
        AssertionError: 任何一項不符合。
    """
    request = case.call(ctx)
    # 帶自己產生的 request ID，回應要剛好回同一個：伺服器自己產生的 ID 只驗得了格式，夾帶 A 的資料
    # （例如筆數）也看不出來（Codex 第六次複查）。
    request_id = uuid.uuid4().hex
    other = ctx.send(ctx.other, case.endpoint, request, request_id=request_id)
    assert_reached(other, case.endpoint, "成員 B ")
    assert_stream_hidden_from_other_member(other.response)
    assert other.response.headers.get(REQUEST_ID_HEADER) == request_id, (
        f"回應的 {REQUEST_ID_HEADER} 不是送出去的那一個"
    )
    # 再送一次、不帶 request ID：只在 `app.py` 裡把 ID 產生器換成回已知值，回應要剛好是它
    # （格式合格、值卻夾帶 A 的筆數也擋得住，Codex 第七、八次複查）。
    expected_id = uuid.uuid4().hex
    with patch(f"{_REQUEST_ID_MODULE}.uuid") as fake_uuid:
        fake_uuid.uuid4.return_value.hex = expected_id
        bare = ctx.send(ctx.other, case.endpoint, request)
    assert_reached(bare, case.endpoint, "成員 B（不帶 request ID）")
    assert_stream_hidden_from_other_member(bare.response)
    assert bare.response.headers.get(REQUEST_ID_HEADER) == expected_id, (
        f"不帶 {REQUEST_ID_HEADER} 時，回應的不是伺服器產生的那一個"
    )
    owner = ctx.send(ctx.owner, case.endpoint, request)
    assert_reached(owner, case.endpoint, "對照（成員 A）")
    cited = assert_stream_visible_to_owner(owner.response)
    assert_owner_cited_case_papers(cited, request.owner_paper_ids)
    labels = {CANARY: "金絲雀", ctx.owner.token: "成員 A 的 session token"}
    labels |= {paper_id: f"成員 A 的論文 ID {paper_id}" for paper_id in cited}
    # B 的兩次回應（帶 ID、不帶 ID）都要掃（Codex 第八次複查）。
    leaked = secrets_found(
        [*response_texts(other.response), *response_texts(bare.response)], labels
    )
    assert leaked == [], f"成員 B 的串流出現了：{'、'.join(labels[s] for s in leaked)}"


def run_stream_canary_case(
    case: EndpointCase, ctx: PermissionContext, read_logs: Callable[[], str]
) -> None:
    """串流端點的金絲雀測試：和 `run_canary_case` 相同，只是「看不到」改用串流的判定。

    Raises:
        AssertionError: 同 `run_canary_case`。
    """
    request = case.call(ctx)
    read_logs()
    request_id = uuid.uuid4().hex
    sent = ctx.send(ctx.other, case.endpoint, request, request_id=request_id)
    logs = read_logs()

    assert_reached(sent, case.endpoint, "成員 B ")
    assert_stream_hidden_from_other_member(sent.response)
    assert sent.response.headers.get(REQUEST_ID_HEADER) == request_id, (
        f"回應的 {REQUEST_ID_HEADER} 不是送出去的那一個"
    )
    finished = [
        record
        for record in request_log_records(logs, request_id)
        if record.get("event") == REQUEST_FINISHED_EVENT
    ]
    assert finished, (
        f"沒有接到這個請求（{request_id}）的「{REQUEST_FINISHED_EVENT}」日誌，"
        "「日誌裡沒有金絲雀」不能當證據"
    )
    labels = {CANARY: "金絲雀", ctx.owner.token: "成員 A 的 session token"}
    leaked = secrets_found([*response_texts(sent.response), logs], labels)
    assert leaked == [], (
        f"成員 B 打 {case.endpoint} 的回應或日誌出現了：{'、'.join(labels[s] for s in leaked)}"
    )


# --- PDF 端點（Story 6.7、ADR-0013「開啟 PDF」第 6、7 點）-------------------------------------
#
# 開啟自己的 PDF 是瀏覽器直接開的網址：打不開時不回 404 JSON，而是轉到前端的「找不到這份 PDF」頁。
# 哪些端點走這一套，和串流一樣看路由**宣告的回應類別**（`application/pdf`）。判定：
# - B（`assert_pdf_hidden_from_other_member`）：剛好 303、`Location` 剛好是「找不到」頁、本文是
#   空的、不是 PDF、沒有 `Content-Disposition`（拿不到內容、也拿不到檔名）、`no-store`。
# - A（`assert_pdf_visible_to_owner`）：200、`application/pdf`、本文是 PDF（開頭 `%PDF-`）。
# 兩個都不跟著轉址走（要看轉址本身）。

PDF_MEDIA_TYPE = "application/pdf"
PDF_NOT_FOUND_LOCATION = "/pdf-not-found"


def is_pdf_endpoint(app: FastAPI, endpoint: Endpoint) -> bool:
    """app 路由表裡處理這個端點的路由，宣告的回應類別是不是 PDF（做法和 `is_stream_endpoint`
    一樣）。找不到路由回 False。"""
    for context in iter_route_contexts(app.routes):
        route = context.original_route
        if not isinstance(route, APIRoute) or context.path_format != endpoint.path:
            continue
        if endpoint.method not in (context.methods or ()):
            continue
        response_class = getattr(route.response_class, "value", route.response_class)
        return getattr(response_class, "media_type", None) == PDF_MEDIA_TYPE
    return False


def assert_pdf_hidden_from_other_member(response: Response) -> None:
    """PDF 端點「看不到」的判定：被轉到「找不到」頁、拿不到任何內容。

    Raises:
        AssertionError: 不是 303、轉去別的地方、帶了本文、是 PDF、帶了檔名、沒有 `no-store`。
    """
    assert response.status_code == 303, (
        f"成員 B 開別人的 PDF 要被 303 轉到「找不到」，實際是 {response.status_code}"
    )
    location = response.headers.get("location")
    assert location == PDF_NOT_FOUND_LOCATION, f"成員 B 被轉到 {location!r}，不是「找不到」頁"
    assert response.content == b"", "成員 B 的轉址帶了本文"
    assert _media_type(response) != PDF_MEDIA_TYPE, "成員 B 拿到的是 PDF"
    assert "content-disposition" not in response.headers, "成員 B 的轉址帶了檔名"
    assert response.headers.get("cache-control") == "no-store", "成員 B 的轉址沒有 no-store"


def assert_pdf_visible_to_owner(response: Response) -> None:
    """PDF 端點的對照：A 自己開要拿到 PDF。

    Raises:
        AssertionError: 不是 200、不是 `application/pdf`、本文不是 PDF。
    """
    assert response.status_code == 200, (
        f"對照失敗：成員 A 自己也開不了（{response.status_code}，"
        f"{response.headers.get('location')}），換人測試的轉址不能當證據"
    )
    assert _media_type(response) == PDF_MEDIA_TYPE, (
        f"對照失敗：成員 A 拿到的不是 PDF：{response.headers.get('content-type')}"
    )
    assert response.content.startswith(b"%PDF-"), "對照失敗：成員 A 拿到的本文不是 PDF"


def run_pdf_cross_member_case(case: EndpointCase, ctx: PermissionContext) -> None:
    """PDF 端點的換人測試：同一份請求，B 送要被轉到「找不到」、拿不到內容，接著 A 送要拿到 PDF；
    兩次都要打到登記的端點。

    Raises:
        AssertionError: 任何一項不符合。
    """
    request = case.call(ctx)
    other = ctx.send(ctx.other, case.endpoint, request, follow_redirects=False)
    assert_reached(other, case.endpoint, "成員 B ")
    assert_pdf_hidden_from_other_member(other.response)
    owner = ctx.send(ctx.owner, case.endpoint, request, follow_redirects=False)
    assert_reached(owner, case.endpoint, "對照（成員 A）")
    assert_pdf_visible_to_owner(owner.response)


def run_pdf_canary_case(
    case: EndpointCase, ctx: PermissionContext, read_logs: Callable[[], str]
) -> None:
    """PDF 端點的金絲雀測試：和 `run_canary_case` 相同，只是「看不到」改用轉址的判定。

    Raises:
        AssertionError: 同 `run_canary_case`。
    """
    request = case.call(ctx)
    read_logs()
    request_id = uuid.uuid4().hex
    sent = ctx.send(
        ctx.other, case.endpoint, request, request_id=request_id, follow_redirects=False
    )
    logs = read_logs()

    assert_reached(sent, case.endpoint, "成員 B ")
    assert_pdf_hidden_from_other_member(sent.response)
    assert sent.response.headers.get(REQUEST_ID_HEADER) == request_id, (
        f"回應的 {REQUEST_ID_HEADER} 不是送出去的那一個"
    )
    finished = [
        record
        for record in request_log_records(logs, request_id)
        if record.get("event") == REQUEST_FINISHED_EVENT
    ]
    assert finished, (
        f"沒有接到這個請求（{request_id}）的「{REQUEST_FINISHED_EVENT}」日誌，"
        "「日誌裡沒有金絲雀」不能當證據"
    )
    labels = {CANARY: "金絲雀", ctx.owner.token: "成員 A 的 session token"}
    leaked = secrets_found([*response_texts(sent.response), logs], labels)
    assert leaked == [], (
        f"成員 B 打 {case.endpoint} 的回應或日誌出現了：{'、'.join(labels[s] for s in leaked)}"
    )
