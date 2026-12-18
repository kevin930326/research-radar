"""api 的兩個新 DELETE（Story 6.7：刪自己的 PDF、刪自己的手填書目）的寫入守門，用假的
`UploadRoutes`／`LibraryRoutes`／`AuthRoutes`，不連資料庫：

- 和既有的寫入端點一樣：沒有 `Origin`、不是本站的 `Origin`（含同樣 HTTPS、主機不同）→ 403
  `origin_rejected`；沒登入 → 401；`X-Radar-Expected-Member` 是別人 → 409 `member_changed`、
  格式不對 → 400 `expected_member_invalid`。每一種都不呼叫 services。帶對的預期成員照常刪。
- 非預期的例外：500 `internal_error`；回應與日誌只有錯誤類別，不帶原例外的訊息（資料庫例外可能帶
  手填的標題、DOI 或原始檔名），也不串原例外。

資料全是測試自己編的。
"""

import json
import uuid
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime

import pytest
from fastapi.testclient import TestClient
from httpx2 import Response

from radar.domain.uploads import PdfFile, PdfProcessing, PdfVersion
from radar.domain.viewer import MemberViewer
from radar.entrypoints.api.app import create_app
from radar.entrypoints.api.auth import EXPECTED_MEMBER_HEADER, SESSION_COOKIE
from radar.entrypoints.api.library import install_library_routes
from radar.entrypoints.api.uploads import install_upload_routes, upload_routes_unavailable
from radar.entrypoints.logging_config import configure_logging
from tests.unit.test_api_auth import GOOD_TOKEN, MEMBER_ID, ORIGIN, FakeAuth
from tests.unit.test_api_library import FakeLibrary

PDF_ID = uuid.UUID("018f0000-0000-7000-8000-0000000000e1")
PAPER_ID = uuid.UUID("018f0000-0000-7000-8000-0000000000e2")
OTHER_MEMBER_ID = uuid.UUID("00000000-0000-7000-8000-00000000000b")
DELETED_AT = datetime(2026, 12, 19, 9, 0, tzinfo=UTC)
CANARY = "deletecanary4c2a"
PATHS = [f"/api/v1/pdf-files/{PDF_ID}", f"/api/v1/manual-entries/{PAPER_ID}"]
NAMES = ["delete_pdf", "delete_manual_entry"]


@dataclass
class FakeDeletes:
    """記下兩個刪除的每一次呼叫；`error` 給了就丟它。"""

    error: Exception | None = None
    calls: list[tuple[str, MemberViewer, uuid.UUID]] = field(default_factory=list)

    def delete_pdf(self, viewer: MemberViewer, pdf_file_id: uuid.UUID) -> PdfFile:
        self.calls.append(("delete_pdf", viewer, pdf_file_id))
        if self.error is not None:
            raise self.error
        return PdfFile(
            id=pdf_file_id,
            owner_id=viewer.member_id,
            paper_id=PAPER_ID,
            object_id=uuid.UUID("018f0000-0000-7000-8000-0000000000e3"),
            sha256="a" * 64,
            size_bytes=10,
            original_filename=f"{CANARY}.pdf",
            page_count=None,
            uploaded_at=DELETED_AT,
            acquisition=None,
            license=None,
            declared_at=DELETED_AT,
            processing=PdfProcessing.STORE_ONLY,
            version=PdfVersion.UNKNOWN,
            created_at=DELETED_AT,
            deleted_at=DELETED_AT,
        )

    def delete_manual_entry(self, viewer: MemberViewer, paper_id: uuid.UUID) -> uuid.UUID:
        self.calls.append(("delete_manual_entry", viewer, paper_id))
        if self.error is not None:
            raise self.error
        return paper_id


def _client(fake: FakeDeletes) -> TestClient:
    app = create_app(readiness_check=lambda: True)
    auth = FakeAuth().routes()
    uploads = replace(upload_routes_unavailable(), unavailable=None, delete_pdf=fake.delete_pdf)
    install_upload_routes(app, uploads, auth)
    library = replace(FakeLibrary().routes(), delete_manual_entry=fake.delete_manual_entry)
    install_library_routes(app, library, auth)
    return TestClient(app, base_url=ORIGIN, raise_server_exceptions=False)


def _delete(
    client: TestClient,
    path: str,
    *,
    origin: str | None = ORIGIN,
    token: str | None = GOOD_TOKEN,
    expected: list[str] | None = None,
) -> Response:
    headers: list[tuple[str, str]] = []
    if origin is not None:
        headers.append(("Origin", origin))
    if token is not None:
        headers.append(("Cookie", f"{SESSION_COOKIE}={token}"))
    headers.extend((EXPECTED_MEMBER_HEADER, value) for value in expected or [])
    client.cookies.clear()
    return client.request("DELETE", path, headers=headers)


def _code(response: Response) -> str:
    return str(response.json()["code"])


@pytest.mark.parametrize(("path", "name"), list(zip(PATHS, NAMES, strict=True)), ids=NAMES)
def test_the_session_member_expected_deletes(path: str, name: str) -> None:
    fake = FakeDeletes()

    response = _delete(_client(fake), path, expected=[str(MEMBER_ID)])

    assert response.status_code == 200, response.text
    assert response.headers["cache-control"] == "no-store"
    ((called, viewer, _target),) = fake.calls
    assert (called, viewer.member_id) == (name, MEMBER_ID)


@pytest.mark.parametrize("path", PATHS, ids=NAMES)
@pytest.mark.parametrize(
    "origin",
    [
        None,
        "null",
        ORIGIN.replace("https://", "http://"),
        ORIGIN.replace("https://", "https://other."),
    ],
    ids=["none", "null", "http", "https-other-host"],
)
def test_a_missing_or_foreign_origin_is_403_and_deletes_nothing(
    path: str, origin: str | None
) -> None:
    fake = FakeDeletes()

    response = _delete(_client(fake), path, origin=origin)

    assert (response.status_code, _code(response)) == (403, "origin_rejected")
    assert fake.calls == []


@pytest.mark.parametrize("path", PATHS, ids=NAMES)
@pytest.mark.parametrize("token", [None, "test-expired-session"], ids=["none", "invalid"])
def test_without_a_session_is_401_and_deletes_nothing(path: str, token: str | None) -> None:
    fake = FakeDeletes()

    response = _delete(_client(fake), path, token=token)

    assert (response.status_code, _code(response)) == (401, "not_authenticated")
    assert fake.calls == []


@pytest.mark.parametrize("path", PATHS, ids=NAMES)
def test_expecting_another_member_is_409_and_deletes_nothing(path: str) -> None:
    fake = FakeDeletes()

    response = _delete(_client(fake), path, expected=[str(OTHER_MEMBER_ID)])

    assert (response.status_code, _code(response)) == (409, "member_changed")
    assert response.headers["cache-control"] == "no-store"
    assert fake.calls == []


@pytest.mark.parametrize("path", PATHS, ids=NAMES)
@pytest.mark.parametrize(
    "expected",
    [["not-a-member-id"], [""], [str(MEMBER_ID), str(OTHER_MEMBER_ID)]],
    ids=["text", "empty", "twice"],
)
def test_a_malformed_expected_member_is_400_and_deletes_nothing(
    path: str, expected: list[str]
) -> None:
    fake = FakeDeletes()

    response = _delete(_client(fake), path, expected=expected)

    assert (response.status_code, _code(response)) == (400, "expected_member_invalid")
    assert fake.calls == []


@pytest.mark.parametrize("path", PATHS, ids=NAMES)
def test_an_unexpected_error_is_logged_with_only_its_type(
    path: str, capsys: pytest.CaptureFixture[str]
) -> None:
    configure_logging()
    capsys.readouterr()

    class FakeCheckViolationError(Exception):
        pass

    error = FakeCheckViolationError(f"Failing row contains ({CANARY}, 10.1/{CANARY})")
    response = _delete(_client(FakeDeletes(error=error)), path)

    assert (response.status_code, _code(response)) == (500, "internal_error")
    assert CANARY not in response.text
    out = capsys.readouterr().out
    assert CANARY not in out
    records = [json.loads(line) for line in out.splitlines()]
    (failed,) = [r for r in records if r["event"] == "請求失敗"]
    assert "FakeCheckViolationError" in failed["exception"]
    assert "During handling" not in failed["exception"]
    assert "direct cause" not in failed["exception"]
