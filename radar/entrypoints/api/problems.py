"""api 的錯誤回應：RFC 9457（problem details），代碼在 `domain/errors.py`（Conventions「錯誤」）。

- 這個模組只做一件事：把代碼對應成 HTTP 狀態（`PROBLEM_STATUS`），並把各種錯誤組成同一種回應。
- 回應是 `application/problem+json`，只有四個欄位：`type`（固定 `about:blank`）、`title`（HTTP
  狀態的標準英文片語）、`status`、`code`。後端不回給人看的句子：不回 `detail`、例外訊息、驗證錯誤的
  輸入值；畫面上的字由前端 i18n 的 `errors.<code>` 提供（ADR-0047）。
- 路由要回錯誤時丟 `ApiProblemError(代碼)`；框架自己丟的 `HTTPException`（找不到路由、方法不對）與
  驗證錯誤由這裡的處理器換成同一種格式。未預期的例外由 `app.py` 的中介層回 `internal_error`。
- 例外：`/readyz` 的 503 是健康狀態（`{"status": "not_ready"}`），不是錯誤回應，不走這裡。
"""

from collections.abc import Callable, Mapping
from http import HTTPStatus
from types import MappingProxyType
from typing import Any, Final, Literal

import structlog
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict
from starlette.exceptions import HTTPException as StarletteHTTPException

from radar.domain.errors import ErrorCode

PROBLEM_MEDIA_TYPE: Final = "application/problem+json"
# RFC 9457 §4.2.1：`about:blank` 表示「除了 HTTP 狀態本身，沒有更多語意」，`title` 用狀態的標準
# 片語；細分的原因放在擴充欄位 `code`。
PROBLEM_TYPE: Final = "about:blank"

# api 會回的代碼 → HTTP 狀態。只有這張表決定狀態；不在表裡的代碼不能當 api 的錯誤回應。
PROBLEM_STATUS: Final[Mapping[ErrorCode, HTTPStatus]] = MappingProxyType(
    {
        ErrorCode.REQUEST_INVALID: HTTPStatus.UNPROCESSABLE_CONTENT,
        ErrorCode.REQUEST_REJECTED: HTTPStatus.BAD_REQUEST,
        ErrorCode.NOT_AUTHENTICATED: HTTPStatus.UNAUTHORIZED,
        ErrorCode.ORIGIN_REJECTED: HTTPStatus.FORBIDDEN,
        ErrorCode.LOGIN_REJECTED: HTTPStatus.FORBIDDEN,
        ErrorCode.ADMIN_MEMBER_MISSING: HTTPStatus.FORBIDDEN,
        ErrorCode.EXPECTED_MEMBER_INVALID: HTTPStatus.BAD_REQUEST,
        ErrorCode.NOT_FOUND: HTTPStatus.NOT_FOUND,
        ErrorCode.MEMBER_CHANGED: HTTPStatus.CONFLICT,
        ErrorCode.SUMMARY_CHANGED: HTTPStatus.CONFLICT,
        # 移出文獻庫、刪除手填書目（Story 6.7）：有自己的 PDF、是手填書目，什麼都不改（409）。
        ErrorCode.LIBRARY_ITEM_HAS_PDF: HTTPStatus.CONFLICT,
        ErrorCode.LIBRARY_ITEM_MANUAL_ENTRY: HTTPStatus.CONFLICT,
        ErrorCode.MANUAL_ENTRY_HAS_PDF: HTTPStatus.CONFLICT,
        ErrorCode.METHOD_NOT_ALLOWED: HTTPStatus.METHOD_NOT_ALLOWED,
        ErrorCode.INTERNAL_ERROR: HTTPStatus.INTERNAL_SERVER_ERROR,
        # 搜尋（`GET /api/v1/papers?q=`，Story 4.1 PR B、ADR-0005）：查詢沒能轉成向量。兩種都是
        # 「伺服器這邊暫時做不到」，不是請求寫錯，也不是這位成員送太多（額度是全站共用的），所以都是
        # 503；分得出是哪一種的是 `code`。不降級成只用關鍵字。
        ErrorCode.SEARCH_QUOTA_EXHAUSTED: HTTPStatus.SERVICE_UNAVAILABLE,
        ErrorCode.SEARCH_EMBEDDING_UNAVAILABLE: HTTPStatus.SERVICE_UNAVAILABLE,
        # 問答（`POST /api/v1/qa`，Story 5.2、ADR-0072）：api 沒有 Anthropic 金鑰，問答做不到。和
        # 搜尋的兩種一樣是「伺服器這邊做不到」，503。
        ErrorCode.QA_NOT_CONFIGURED: HTTPStatus.SERVICE_UNAVAILABLE,
        # 每日題數用完（Story 5.3、ADR-0076）：是這位成員自己今天送太多，429。搜尋與其他頁面照常。
        ErrorCode.QA_DAILY_LIMIT_REACHED: HTTPStatus.TOO_MANY_REQUESTS,
        # 上傳 PDF（Story 6.2、ADR-0078）：不接受的檔案不建紀錄、回固定的代碼。沒有組上傳路由
        # （`openapi.json`、沒組上傳的測試）和問答一樣是 503。
        ErrorCode.UPLOAD_BATCH_PROCESSING: HTTPStatus.CONFLICT,
        # 確認、手填、不加入、重試（Story 6.5a）：狀態或候選變了、檔案不在是 409（畫面重新讀）；
        # 手填書目一欄一個 422 代碼。
        ErrorCode.UPLOAD_CANDIDATE_CHANGED: HTTPStatus.CONFLICT,
        ErrorCode.UPLOAD_FILE_GONE: HTTPStatus.CONFLICT,
        ErrorCode.UPLOAD_ITEM_STATUS_CHANGED: HTTPStatus.CONFLICT,
        ErrorCode.UPLOAD_MANUAL_AUTHORS_INVALID: HTTPStatus.UNPROCESSABLE_CONTENT,
        ErrorCode.UPLOAD_MANUAL_DOI_INVALID: HTTPStatus.UNPROCESSABLE_CONTENT,
        ErrorCode.UPLOAD_MANUAL_TITLE_INVALID: HTTPStatus.UNPROCESSABLE_CONTENT,
        ErrorCode.UPLOAD_MANUAL_VENUE_INVALID: HTTPStatus.UNPROCESSABLE_CONTENT,
        ErrorCode.UPLOAD_MANUAL_YEAR_INVALID: HTTPStatus.UNPROCESSABLE_CONTENT,
        ErrorCode.UPLOAD_NOT_CONFIGURED: HTTPStatus.SERVICE_UNAVAILABLE,
        ErrorCode.UPLOAD_NOT_PDF: HTTPStatus.UNPROCESSABLE_CONTENT,
        # 確認取代、放在這一篇（Story 6.5b）：那一篇被排除或看不到了，什麼都沒改（409）。
        # 確認取代超過配額沿用 `upload_quota_exceeded`（409）。
        ErrorCode.UPLOAD_PAPER_UNAVAILABLE: HTTPStatus.CONFLICT,
        ErrorCode.UPLOAD_QUOTA_EXCEEDED: HTTPStatus.CONFLICT,
        ErrorCode.UPLOAD_TOO_LARGE: HTTPStatus.CONTENT_TOO_LARGE,
        ErrorCode.UPLOAD_TOO_MANY_FILES: HTTPStatus.UNPROCESSABLE_CONTENT,
    }
)

# 框架丟的 HTTPException：這幾個狀態有專屬代碼；其他 4xx 是 request_rejected、5xx 是
# internal_error。
_FRAMEWORK_CODES: Final[Mapping[int, ErrorCode]] = MappingProxyType(
    {
        HTTPStatus.UNAUTHORIZED: ErrorCode.NOT_AUTHENTICATED,
        HTTPStatus.NOT_FOUND: ErrorCode.NOT_FOUND,
        HTTPStatus.METHOD_NOT_ALLOWED: ErrorCode.METHOD_NOT_ALLOWED,
        HTTPStatus.UNPROCESSABLE_CONTENT: ErrorCode.REQUEST_INVALID,
    }
)

# 錯誤回應的 `code` 只會是這幾個（= `PROBLEM_STATUS` 的鍵，單元測試逐一核對）。寫成固定的 Literal：
# OpenAPI 裡是一個列舉，前端型別由它產生；不用整個 ErrorCode，另一條線加的 LLM 代碼不會讓
# openapi.json 變動。
ProblemCode = Literal[
    "admin_member_missing",
    "expected_member_invalid",
    "internal_error",
    "library_item_has_pdf",
    "library_item_manual_entry",
    "login_rejected",
    "manual_entry_has_pdf",
    "member_changed",
    "method_not_allowed",
    "not_authenticated",
    "not_found",
    "origin_rejected",
    "qa_daily_limit_reached",
    "qa_not_configured",
    "request_invalid",
    "request_rejected",
    "search_embedding_unavailable",
    "search_quota_exhausted",
    "summary_changed",
    "upload_batch_processing",
    "upload_candidate_changed",
    "upload_file_gone",
    "upload_item_status_changed",
    "upload_manual_authors_invalid",
    "upload_manual_doi_invalid",
    "upload_manual_title_invalid",
    "upload_manual_venue_invalid",
    "upload_manual_year_invalid",
    "upload_not_configured",
    "upload_not_pdf",
    "upload_paper_unavailable",
    "upload_quota_exceeded",
    "upload_too_large",
    "upload_too_many_files",
]

log = structlog.get_logger(__name__)


class ProblemDetails(BaseModel):
    """錯誤回應（RFC 9457）。`code` 只會是 api 會回的代碼（`PROBLEM_STATUS` 的鍵）。"""

    model_config = ConfigDict(extra="forbid")

    type: Literal["about:blank"]
    title: str
    status: int
    code: ProblemCode


class ApiProblemError(Exception):
    """路由要回錯誤時丟這個；狀態由 `PROBLEM_STATUS` 決定，`headers` 照樣帶上。

    Raises:
        ValueError: 代碼不在 `PROBLEM_STATUS` 裡。
    """

    def __init__(self, code: ErrorCode, *, headers: Mapping[str, str] | None = None) -> None:
        if code not in PROBLEM_STATUS:
            raise ValueError(f"代碼 {code.value} 沒有對應的 HTTP 狀態（PROBLEM_STATUS）")
        super().__init__(code.value)
        self.code = code
        self.headers = dict(headers or {})


def problem_response(
    code: ErrorCode,
    *,
    status: int | None = None,
    headers: Mapping[str, str] | None = None,
) -> JSONResponse:
    """組一個 RFC 9457 回應。狀態照 `PROBLEM_STATUS`；只有框架丟的 HTTPException 會傳 `status`
    保留原本的狀態碼（例如 413 還是 413，代碼是 request_rejected）。

    Raises:
        KeyError: 沒傳 `status`、代碼又不在 `PROBLEM_STATUS` 裡。
        pydantic.ValidationError: 代碼不在 `ProblemCode` 裡（傳了 `status` 也一樣）。
    """
    resolved = HTTPStatus(PROBLEM_STATUS[code]) if status is None else status
    # 用 model_validate：代碼不在 ProblemCode 裡時這裡就失敗，不會送出文件以外的代碼。
    body = ProblemDetails.model_validate(
        {"type": PROBLEM_TYPE, "title": _phrase(resolved), "status": int(resolved), "code": code}
    )
    return JSONResponse(
        body.model_dump(),
        status_code=int(resolved),
        headers=dict(headers or {}),
        media_type=PROBLEM_MEDIA_TYPE,
    )


def _phrase(status: int) -> str:
    """HTTP 狀態的標準英文片語；不是標準狀態碼時用 `Error`。"""
    try:
        return HTTPStatus(status).phrase
    except ValueError:
        return "Error"


def code_for_status(status: int) -> ErrorCode:
    """框架丟的 HTTPException 用哪個代碼。"""
    if status in _FRAMEWORK_CODES:
        return _FRAMEWORK_CODES[status]
    if 400 <= status < 500:
        return ErrorCode.REQUEST_REJECTED
    return ErrorCode.INTERNAL_ERROR


async def _api_problem_handler(_request: Request, exc: Exception) -> JSONResponse:
    assert isinstance(exc, ApiProblemError)
    return problem_response(exc.code, headers=exc.headers)


async def _http_exception_handler(_request: Request, exc: Exception) -> JSONResponse:
    assert isinstance(exc, StarletteHTTPException)
    # detail 不回給使用者（框架預設是英文片語）；只留標頭（例如 405 的 Allow）。
    return problem_response(
        code_for_status(exc.status_code), status=exc.status_code, headers=exc.headers
    )


async def _validation_handler(request: Request, exc: Exception) -> JSONResponse:
    assert isinstance(exc, RequestValidationError)
    # 只記錯誤的種類：輸入值、pydantic 的訊息、欄位路徑都可能帶著使用者輸入，不進日誌、不回應。
    kinds = sorted({str(error.get("type", "")) for error in exc.errors()})
    log.warning("請求的格式不對", method=request.method, path=request.url.path, kinds=kinds)
    return problem_response(ErrorCode.REQUEST_INVALID)


def install_problem_handlers(app: FastAPI) -> None:
    """把錯誤處理器裝到 app 上：`ApiProblemError`、框架的 HTTPException、驗證錯誤。"""
    app.add_exception_handler(ApiProblemError, _api_problem_handler)
    app.add_exception_handler(StarletteHTTPException, _http_exception_handler)
    app.add_exception_handler(RequestValidationError, _validation_handler)


# 每個端點在 OpenAPI 裡都有這個 `default` 回應（FastAPI(responses=...)）；有了它，FastAPI 就不再自動
# 加上它自己格式的 422（HTTPValidationError）。
PROBLEM_RESPONSES: Final[dict[int | str, dict[str, Any]]] = {
    "default": {"model": ProblemDetails, "description": "錯誤（RFC 9457）"}
}


def problem_openapi(app: FastAPI) -> Callable[[], dict[str, Any]]:
    """包住 `app.openapi`：`default` 回應的內容型別改成 `application/problem+json`（路由的回應型別
    不是 JSON 的也一樣）。

    FastAPI 會把 `responses` 的模型掛在路由自己的回應型別（`application/json`）底下；錯誤回應實際上
    是 `application/problem+json`，文件要和實際一致。
    """
    original = app.openapi

    def openapi() -> dict[str, Any]:
        # FastAPI 自己會快取、路由變了才重產；這裡每次都套一次（已經換過的不會再變，可以重複套）。
        schema = original()
        for path_item in schema.get("paths", {}).values():
            for operation in path_item.values():
                default = operation.get("responses", {}).get("default")
                if default is None:
                    continue
                content = default.get("content", {})
                # 路由自己的回應型別通常是 `application/json`；開啟 PDF（Story 6.7）是
                # `application/pdf`。不管是哪一種，錯誤回應都只放在 problem+json 底下。
                for media_type in [name for name in content if name != PROBLEM_MEDIA_TYPE]:
                    content.setdefault(PROBLEM_MEDIA_TYPE, content[media_type])
                    del content[media_type]
        return schema

    return openapi
