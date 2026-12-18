"""api 的換 PDF 與論文頁上傳（Story 6.5b）：用假的 `UploadRoutes`／`AuthRoutes`，不連資料庫。

- 確認取代、放在這一篇：成功 200、`Cache-Control: no-store`、回 `{id, status, prior_status}`；上傳
  沒組 503；沒有 `Origin` 403、沒登入 401、換了人（`X-Radar-Expected-Member` 不同）409
  `member_changed`，三種都不呼叫 services。
- 項目 ID 不是 UUID、不存在、別人的：同一個 404（狀態碼、本文、標頭）；services 的例外對到固定代碼
  （409：狀態不對、超過配額、那一篇不能放）。本文帶的論文 ID 不會傳到 services。
- 帶目標建批次：目標走另一個 services 呼叫；沒勾聲明 422 `request_invalid`、份數不對 422
  `upload_too_many_files`、目標不存在／看不到／被排除 404（和不存在一樣）；目標不是 UUID 走全站的
  422，回應與日誌都沒有送來的值；換了人 409。
- 非預期的例外：500 `internal_error`；日誌只有錯誤類別，不帶原例外的訊息、也不串原例外。
"""

import json
import uuid
from dataclasses import dataclass, field
from typing import Any

import httpx2 as httpx
import pytest
from fastapi.testclient import TestClient

from radar.domain.errors import ErrorCode
from radar.domain.uploads import UploadBatch, UploadStatus
from radar.domain.viewer import MemberViewer
from radar.entrypoints.api.app import create_app
from radar.entrypoints.api.auth import SESSION_COOKIE
from radar.entrypoints.api.uploads import (
    UploadRoutes,
    install_upload_routes,
    upload_routes_unavailable,
)
from radar.entrypoints.logging_config import configure_logging
from radar.services.uploads import (
    InvalidUploadBatchError,
    UploadDecision,
    UploadItemNotFoundError,
    UploadItemStatusChangedError,
    UploadPaperUnavailableError,
    UploadQuotaExceededError,
    UploadRejectedError,
    UploadTargetNotFoundError,
)
from tests.unit.test_api_auth import GOOD_TOKEN, MEMBER_ID, ORIGIN, FakeAuth
from tests.unit.test_api_uploads import BATCH_ID, NOW, FakeUploads

ITEM = uuid.UUID("018f0000-0000-7000-8000-0000000000c2")
PAPER = uuid.UUID("018f0000-0000-7000-8000-0000000000d2")
CANARY = "targetcanary7b3f"


@dataclass
class FakeReplace:
    """記下每一次呼叫；`error` 給了就丟它。"""

    error: Exception | None = None
    calls: list[tuple[str, MemberViewer, tuple[object, ...]]] = field(default_factory=list)

    def _decide(self, name: str, viewer: MemberViewer, *args: object) -> UploadDecision:
        self.calls.append((name, viewer, args))
        if self.error is not None:
            raise self.error
        return UploadDecision(
            id=ITEM, status=UploadStatus.MATCHED, prior_status=UploadStatus.REPLACE_CONFIRM
        )

    def confirm_replace(self, viewer: MemberViewer, item: uuid.UUID) -> UploadDecision:
        return self._decide("confirm_replace", viewer, item)

    def place_on_paper(self, viewer: MemberViewer, item: uuid.UUID) -> UploadDecision:
        return self._decide("place_on_paper", viewer, item)

    def start_target_batch(
        self,
        viewer: MemberViewer,
        declared: bool,
        share: bool,
        file_count: int,
        target: uuid.UUID,
    ) -> UploadBatch:
        self.calls.append(("start_target_batch", viewer, (declared, share, file_count, target)))
        if self.error is not None:
            raise self.error
        return UploadBatch(
            id=BATCH_ID,
            owner_id=viewer.member_id,
            declared=declared,
            share_out_of_scope=share,
            created_at=NOW,
            results_seen_at=None,
            target_paper_id=target,
        )

    def routes(self) -> UploadRoutes:
        base = FakeUploads().routes()
        return UploadRoutes(
            unavailable=None,
            start_batch=base.start_batch,
            receive=base.receive,
            limiter=base.limiter,
            idle_seconds=base.idle_seconds,
            total_seconds=base.total_seconds,
            start_target_batch=self.start_target_batch,
            confirm_replace=self.confirm_replace,
            place_on_paper=self.place_on_paper,
            current_year=lambda: 2026,
        )


def _client(routes: UploadRoutes) -> TestClient:
    app = create_app(readiness_check=lambda: True)
    install_upload_routes(app, routes, FakeAuth().routes())
    return TestClient(app, base_url=ORIGIN, raise_server_exceptions=False)


def _post(client: TestClient, path: str, body: dict[str, Any] | None, **headers: str) -> Any:
    client.cookies.clear()
    return client.post(
        path,
        json=body,
        headers={"Cookie": SESSION_COOKIE_VALUE, "Origin": ORIGIN, **headers},
    )


SESSION_COOKIE_VALUE = f"{SESSION_COOKIE}={GOOD_TOKEN}"


def _code(response: httpx.Response) -> str:
    return str(response.json()["code"])


PATHS = [
    f"/api/v1/upload-items/{ITEM}/confirm-replace",
    f"/api/v1/upload-items/{ITEM}/place-on-paper",
]
NAMES = ["confirm_replace", "place_on_paper"]
TARGET_BODY = {
    "declared": True,
    "share_out_of_scope": False,
    "file_count": 1,
    "target_paper_id": str(PAPER),
}


# --- 確認取代、放在這一篇 -------------------------------------------------------------------------


@pytest.mark.parametrize(("path", "name"), zip(PATHS, NAMES, strict=True), ids=NAMES)
def test_each_decision_answers_200_without_caching(path: str, name: str) -> None:
    fake = FakeReplace()
    # 本文帶的論文 ID 不傳到 services：services 只收到項目 ID。
    response = _post(_client(fake.routes()), path, {"paper_id": str(PAPER)})

    assert response.status_code == 200, response.text
    assert response.headers["cache-control"] == "no-store"
    assert response.json() == {
        "id": str(ITEM),
        "status": "matched",
        "prior_status": "replace_confirm",
    }
    ((called, viewer, args),) = fake.calls
    assert (called, viewer.member_id, args) == (name, MEMBER_ID, (ITEM,))


@pytest.mark.parametrize("path", PATHS, ids=NAMES)
def test_unconfigured_uploads_answer_503(path: str) -> None:
    response = _post(_client(upload_routes_unavailable()), path, None)
    assert (response.status_code, _code(response)) == (503, "upload_not_configured")


@pytest.mark.parametrize("path", PATHS, ids=NAMES)
def test_no_origin_no_session_or_another_member_is_refused(path: str) -> None:
    fake = FakeReplace()
    client = _client(fake.routes())
    client.cookies.clear()
    no_origin = client.post(path, headers={"Cookie": SESSION_COOKIE_VALUE})
    client.cookies.clear()
    no_session = client.post(path, headers={"Origin": ORIGIN})
    switched = _post(client, path, None, **{"X-Radar-Expected-Member": str(uuid.uuid7())})

    assert (no_origin.status_code, _code(no_origin)) == (403, "origin_rejected")
    assert (no_session.status_code, _code(no_session)) == (401, "not_authenticated")
    assert (switched.status_code, _code(switched)) == (409, "member_changed")
    assert fake.calls == []


@pytest.mark.parametrize("path", PATHS, ids=NAMES)
def test_a_bad_missing_or_others_item_is_the_same_404(path: str) -> None:
    bad = _post(_client(FakeReplace().routes()), path.replace(str(ITEM), "not-a-uuid"), None)
    missing = _post(_client(FakeReplace(error=UploadItemNotFoundError()).routes()), path, None)

    def shape(response: httpx.Response) -> tuple[int, str, dict[str, str]]:
        headers = {k: v for k, v in response.headers.items() if k.lower() != "x-request-id"}
        return response.status_code, response.text, headers

    assert shape(bad) == shape(missing)
    assert shape(bad)[0] == 404
    assert shape(bad)[2]["cache-control"] == "no-store"


@pytest.mark.parametrize(
    ("error", "code"),
    [
        (UploadItemStatusChangedError(), "upload_item_status_changed"),
        (UploadQuotaExceededError(), "upload_quota_exceeded"),
        (UploadPaperUnavailableError(), "upload_paper_unavailable"),
    ],
)
@pytest.mark.parametrize("path", PATHS, ids=NAMES)
def test_service_errors_map_to_fixed_codes(error: Exception, code: str, path: str) -> None:
    response = _post(_client(FakeReplace(error=error).routes()), path, None)

    assert (response.status_code, _code(response)) == (409, code)
    assert response.headers["cache-control"] == "no-store"
    assert set(response.json()) <= {"type", "title", "status", "code", "detail", "request_id"}


@pytest.mark.parametrize("path", PATHS, ids=NAMES)
def test_an_unexpected_error_is_logged_with_only_its_type(
    path: str, capsys: pytest.CaptureFixture[str]
) -> None:
    configure_logging()
    capsys.readouterr()

    class FakeCheckViolationError(Exception):
        pass

    error = FakeCheckViolationError(f"Failing row contains ({CANARY}, 10.1/{CANARY})")
    response = _post(_client(FakeReplace(error=error).routes()), path, None)

    assert (response.status_code, _code(response)) == (500, "internal_error")
    assert CANARY not in response.text
    out = capsys.readouterr().out
    assert CANARY not in out
    records = [json.loads(line) for line in out.splitlines()]
    (failed,) = [r for r in records if r["event"] == "請求失敗"]
    assert "UploadDecisionError" in failed["exception"]
    assert "FakeCheckViolationError" in failed["exception"]
    assert "During handling" not in failed["exception"]
    assert "direct cause" not in failed["exception"]


# --- 帶目標建批次 -------------------------------------------------------------------------------


def test_a_target_batch_goes_to_its_own_service_call() -> None:
    fake = FakeReplace()
    response = _post(_client(fake.routes()), "/api/v1/uploads", TARGET_BODY)

    assert response.status_code == 201, response.text
    assert response.headers["cache-control"] == "no-store"
    assert response.json()["id"] == str(BATCH_ID)
    # 回應的形狀不變（不回目標論文）。
    assert "target_paper_id" not in response.json()
    ((called, viewer, args),) = fake.calls
    assert (called, viewer.member_id, args) == (
        "start_target_batch",
        MEMBER_ID,
        (True, False, 1, PAPER),
    )


@pytest.mark.parametrize(
    ("error", "status", "code"),
    [
        (InvalidUploadBatchError("x"), 422, "request_invalid"),
        (UploadRejectedError(ErrorCode.UPLOAD_TOO_MANY_FILES), 422, "upload_too_many_files"),
        (UploadTargetNotFoundError(), 404, "not_found"),
    ],
)
def test_target_batch_errors_map_to_fixed_codes(error: Exception, status: int, code: str) -> None:
    response = _post(_client(FakeReplace(error=error).routes()), "/api/v1/uploads", TARGET_BODY)

    assert (response.status_code, _code(response)) == (status, code)
    assert str(PAPER) not in response.text


def test_a_missing_target_is_the_same_404_as_a_missing_item() -> None:
    # 目標不存在、看不到、被排除（services 同一個例外）：和項目不存在的 404 一模一樣的本文。
    target = _post(
        _client(FakeReplace(error=UploadTargetNotFoundError()).routes()),
        "/api/v1/uploads",
        TARGET_BODY,
    )
    item = _post(_client(FakeReplace(error=UploadItemNotFoundError()).routes()), PATHS[0], None)

    assert (target.status_code, target.json()["code"]) == (item.status_code, item.json()["code"])
    assert {k: v for k, v in target.json().items() if k != "request_id"} == {
        k: v for k, v in item.json().items() if k != "request_id"
    }


def test_a_target_batch_from_another_member_tab_is_refused() -> None:
    fake = FakeReplace()
    response = _post(
        _client(fake.routes()),
        "/api/v1/uploads",
        TARGET_BODY,
        **{"X-Radar-Expected-Member": str(uuid.uuid7())},
    )
    assert (response.status_code, _code(response)) == (409, "member_changed")
    assert fake.calls == []


def test_a_target_that_is_not_a_uuid_is_request_invalid_without_echo(
    capsys: pytest.CaptureFixture[str],
) -> None:
    configure_logging()
    capsys.readouterr()
    fake = FakeReplace()

    response = _post(
        _client(fake.routes()),
        "/api/v1/uploads",
        {**TARGET_BODY, "target_paper_id": f"not-a-uuid-{CANARY}"},
    )

    assert (response.status_code, _code(response)) == (422, "request_invalid")
    assert CANARY not in response.text
    captured = capsys.readouterr()
    assert CANARY not in captured.out + captured.err
    assert fake.calls == []


def test_an_unexpected_target_batch_error_is_logged_with_only_its_type(
    capsys: pytest.CaptureFixture[str],
) -> None:
    configure_logging()
    capsys.readouterr()

    class FakeForeignKeyError(Exception):
        pass

    error = FakeForeignKeyError(f"Key (target_paper_id)=({CANARY}) is not present")
    response = _post(_client(FakeReplace(error=error).routes()), "/api/v1/uploads", TARGET_BODY)

    assert (response.status_code, _code(response)) == (500, "internal_error")
    assert CANARY not in response.text
    out = capsys.readouterr().out
    assert CANARY not in out
    records = [json.loads(line) for line in out.splitlines()]
    (failed,) = [r for r in records if r["event"] == "請求失敗"]
    assert "UploadDecisionError" in failed["exception"]
    assert "FakeForeignKeyError" in failed["exception"]
    assert "During handling" not in failed["exception"]
    assert "direct cause" not in failed["exception"]


def test_a_batch_without_a_target_still_uses_the_plain_call() -> None:
    fake = FakeReplace()
    response = _post(
        _client(fake.routes()),
        "/api/v1/uploads",
        {"declared": False, "share_out_of_scope": False, "file_count": 1},
    )
    assert response.status_code == 201, response.text
    assert fake.calls == []
