"""api 的上傳項目決定（Story 6.5a）：用假的 `UploadRoutes`／`AuthRoutes`，不連資料庫。

- 五個端點成功都是 200、帶 `Cache-Control: no-store`、回 `{id, status, prior_status}`（「不加入」回
  `{items: [...]}`）；上傳沒組都是 503。
- 項目 ID 不是 UUID → 404、不呼叫 services；services 的例外對到固定代碼（404、409 三種）。
- 手填書目：某一欄不收（含 pydantic 那一層擋下的缺標題、型別不對）→ 422 那一欄的代碼、不呼叫
  services；回應與日誌都沒有填的值。過大的請求、多餘欄位、本文不是物件 → 422 `request_invalid`
  （全站的處理器），回應、標準輸出、標準錯誤也都沒有填的值。
- 壞 UUID 與不存在、別人的項目：404 的狀態碼、本文、標頭完全一樣。
- 「不加入」：沒有 ID、超過上限、ID 不是 UUID → 422；只帶 `Origin` 與 session、不帶預期成員的標頭
  （關掉頁面時 `fetch(..., {keepalive: true})` 的送法）照樣收；沒有 `Origin` 403、沒登入 401。
- 非預期的例外：500 `internal_error`；日誌那一行只有錯誤類別，不帶原例外的訊息（資料庫例外的
  DETAIL 可能帶手填的標題或 DOI），也不串原例外。
"""

import json
import uuid
from dataclasses import dataclass, field
from typing import Any

import httpx2 as httpx
import pytest
from fastapi.testclient import TestClient

from radar.domain.uploads import ManualEntry, UploadStatus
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
    MAX_DECLINE_ITEMS,
    UploadCandidateChangedError,
    UploadDecision,
    UploadFileGoneError,
    UploadItemNotFoundError,
    UploadItemStatusChangedError,
)
from tests.unit.test_api_auth import GOOD_TOKEN, MEMBER_ID, ORIGIN, FakeAuth
from tests.unit.test_api_uploads import FakeUploads

ITEM = uuid.UUID("018f0000-0000-7000-8000-0000000000c1")
PAPER = uuid.UUID("018f0000-0000-7000-8000-0000000000d1")
CANARY = "manualcanary9e2a"


@dataclass
class FakeDecisions:
    """記下每一次決定；`error` 給了就丟它。"""

    error: Exception | None = None
    calls: list[tuple[str, MemberViewer, tuple[object, ...]]] = field(default_factory=list)

    def _decide(self, name: str, viewer: MemberViewer, *args: object) -> UploadDecision:
        self.calls.append((name, viewer, args))
        if self.error is not None:
            raise self.error
        return UploadDecision(
            id=ITEM, status=UploadStatus.MATCHED, prior_status=UploadStatus.NEEDS_CONFIRM
        )

    def confirm(self, viewer: MemberViewer, item: uuid.UUID, paper: uuid.UUID) -> UploadDecision:
        return self._decide("confirm", viewer, item, paper)

    def reject(self, viewer: MemberViewer, item: uuid.UUID) -> UploadDecision:
        return self._decide("reject", viewer, item)

    def manual(self, viewer: MemberViewer, item: uuid.UUID, entry: ManualEntry) -> UploadDecision:
        return self._decide("manual", viewer, item, entry)

    def retry(self, viewer: MemberViewer, item: uuid.UUID) -> UploadDecision:
        return self._decide("retry", viewer, item)

    def decline(self, viewer: MemberViewer, items: list[uuid.UUID]) -> list[UploadDecision]:
        return [self._decide("decline", viewer, tuple(items))]

    def routes(self) -> UploadRoutes:
        base = FakeUploads().routes()
        return UploadRoutes(
            unavailable=None,
            start_batch=base.start_batch,
            receive=base.receive,
            limiter=base.limiter,
            idle_seconds=base.idle_seconds,
            total_seconds=base.total_seconds,
            confirm_candidate=self.confirm,
            reject_candidate=self.reject,
            save_manual_entry=self.manual,
            decline=self.decline,
            retry=self.retry,
            current_year=lambda: 2026,
        )


def _client(routes: UploadRoutes) -> TestClient:
    app = create_app(readiness_check=lambda: True)
    install_upload_routes(app, routes, FakeAuth().routes())
    return TestClient(app, base_url=ORIGIN, raise_server_exceptions=False)


def _headers(**extra: str) -> dict[str, str]:
    return {"Cookie": f"{SESSION_COOKIE}={GOOD_TOKEN}", "Origin": ORIGIN, **extra}


# （端點, 本文）：五個決定各一份合規的請求。
REQUESTS: list[tuple[str, dict[str, Any] | None]] = [
    (f"/api/v1/upload-items/{ITEM}/confirm-candidate", {"paper_id": str(PAPER)}),
    (f"/api/v1/upload-items/{ITEM}/reject-candidate", None),
    (f"/api/v1/upload-items/{ITEM}/manual-entry", {"title": "A fake title"}),
    ("/api/v1/upload-items/decline", {"item_ids": [str(ITEM)]}),
    (f"/api/v1/upload-items/{ITEM}/retry", None),
]
IDS = ["confirm", "reject", "manual", "decline", "retry"]


def _post(client: TestClient, path: str, body: dict[str, Any] | None, **headers: str) -> Any:
    client.cookies.clear()
    return client.post(path, json=body, headers=_headers(**headers))


def _code(response: httpx.Response) -> str:
    return str(response.json()["code"])


@pytest.mark.parametrize(("path", "body"), REQUESTS, ids=IDS)
def test_each_decision_answers_200_without_caching(path: str, body: dict[str, Any] | None) -> None:
    fake = FakeDecisions()
    response = _post(_client(fake.routes()), path, body)

    assert response.status_code == 200, response.text
    assert response.headers["cache-control"] == "no-store"
    decided = {"id": str(ITEM), "status": "matched", "prior_status": "needs_confirm"}
    assert response.json() == ({"items": [decided]} if "decline" in path else decided)
    ((_name, viewer, _args),) = fake.calls
    assert viewer.member_id == MEMBER_ID


def test_the_requests_reach_the_services_unchanged() -> None:
    fake = FakeDecisions()
    client = _client(fake.routes())
    other = uuid.uuid7()
    for path, body in REQUESTS:
        if "decline" in path:
            body = {"item_ids": [str(other), str(ITEM)]}
        assert _post(client, path, body).status_code == 200

    assert [(name, args) for name, _viewer, args in fake.calls] == [
        ("confirm", (ITEM, PAPER)),
        ("reject", (ITEM,)),
        (
            "manual",
            (ITEM, ManualEntry(title="A fake title", authors=(), year=None, venue=None, doi=None)),
        ),
        ("decline", ((other, ITEM),)),
        ("retry", (ITEM,)),
    ]


@pytest.mark.parametrize(("path", "body"), REQUESTS, ids=IDS)
def test_unconfigured_uploads_answer_503(path: str, body: dict[str, Any] | None) -> None:
    response = _post(_client(upload_routes_unavailable()), path, body)
    assert (response.status_code, _code(response)) == (503, "upload_not_configured")


@pytest.mark.parametrize(("path", "body"), REQUESTS, ids=IDS)
def test_a_missing_origin_or_session_is_refused(path: str, body: dict[str, Any] | None) -> None:
    fake = FakeDecisions()
    client = _client(fake.routes())
    no_origin = client.post(path, json=body, headers={"Cookie": f"{SESSION_COOKIE}={GOOD_TOKEN}"})
    client.cookies.clear()
    no_session = client.post(path, json=body, headers={"Origin": ORIGIN})

    assert (no_origin.status_code, _code(no_origin)) == (403, "origin_rejected")
    assert (no_session.status_code, _code(no_session)) == (401, "not_authenticated")
    assert fake.calls == []


def test_a_page_close_decline_without_the_expected_member_header_is_accepted() -> None:
    # 關掉頁面時用 `fetch(..., {keepalive: true})`：瀏覽器自己帶 `Origin` 與 cookie；預期成員的標頭
    # 可以沒帶（帶了就比對，見下一條）。檢查不用為它放寬。
    fake = FakeDecisions()
    response = _post(_client(fake.routes()), *REQUESTS[3])
    assert response.status_code == 200, response.text

    path, body = REQUESTS[3]
    client = _client(fake.routes())
    client.cookies.clear()
    changed = client.post(
        path, json=body, headers=_headers(**{"X-Radar-Expected-Member": str(uuid.uuid7())})
    )
    assert (changed.status_code, _code(changed)) == (409, "member_changed")
    assert len(fake.calls) == 1


@pytest.mark.parametrize("path", [p for p, _ in REQUESTS if "decline" not in p])
def test_a_bad_item_id_is_not_found_without_calling_services(path: str) -> None:
    fake = FakeDecisions()
    body = {p: b for p, b in REQUESTS}[path]
    response = _post(_client(fake.routes()), path.replace(str(ITEM), "not-a-uuid"), body)

    assert (response.status_code, _code(response)) == (404, "not_found")
    assert response.headers["cache-control"] == "no-store"
    assert fake.calls == []


@pytest.mark.parametrize(
    ("error", "status", "code"),
    [
        (UploadItemNotFoundError(), 404, "not_found"),
        (UploadItemStatusChangedError(), 409, "upload_item_status_changed"),
        (UploadCandidateChangedError(), 409, "upload_candidate_changed"),
        (UploadFileGoneError(), 409, "upload_file_gone"),
    ],
)
@pytest.mark.parametrize(("path", "body"), REQUESTS, ids=IDS)
def test_service_errors_map_to_codes(
    error: Exception, status: int, code: str, path: str, body: dict[str, Any] | None
) -> None:
    response = _post(_client(FakeDecisions(error=error).routes()), path, body)

    assert (response.status_code, _code(response)) == (status, code)
    assert response.headers["cache-control"] == "no-store"


@pytest.mark.parametrize(
    ("fields", "code"),
    [
        ({"title": "   "}, "upload_manual_title_invalid"),
        ({"title": f"{CANARY}\n"}, "upload_manual_title_invalid"),
        ({"title": "ok title", "authors": [f"{CANARY}\x07"]}, "upload_manual_authors_invalid"),
        ({"title": "ok title", "year": 1700}, "upload_manual_year_invalid"),
        ({"title": "ok title", "year": 2028}, "upload_manual_year_invalid"),
        ({"title": "ok title", "venue": f"{CANARY}\x00"}, "upload_manual_venue_invalid"),
        ({"title": "ok title", "doi": f"not a doi {CANARY}"}, "upload_manual_doi_invalid"),
    ],
)
def test_a_bad_manual_field_is_named_and_not_echoed(
    fields: dict[str, Any], code: str, capsys: pytest.CaptureFixture[str]
) -> None:
    configure_logging()
    capsys.readouterr()
    fake = FakeDecisions()

    response = _post(_client(fake.routes()), REQUESTS[2][0], fields)

    assert (response.status_code, _code(response)) == (422, code)
    assert response.headers["cache-control"] == "no-store"
    assert CANARY not in response.text
    assert fake.calls == []
    logs = capsys.readouterr()
    assert CANARY not in logs.out + logs.err


@pytest.mark.parametrize(
    ("body", "code"),
    [
        ({"title": "ok title", "year": f"2024{CANARY}"}, "upload_manual_year_invalid"),
        ({"title": "ok title", "year": True}, "upload_manual_year_invalid"),
        ({"title": "ok title", "year": 2024.5}, "upload_manual_year_invalid"),
        ({"title": "ok title", "authors": f"Wang {CANARY}"}, "upload_manual_authors_invalid"),
        ({"title": "ok title", "authors": ["Wang", 7]}, "upload_manual_authors_invalid"),
        ({"authors": ["Wang"]}, "upload_manual_title_invalid"),
        ({"title": None}, "upload_manual_title_invalid"),
        ({"title": 123}, "upload_manual_title_invalid"),
        ({"title": "ok title", "venue": ["x"]}, "upload_manual_venue_invalid"),
        ({"title": "ok title", "doi": 10.1}, "upload_manual_doi_invalid"),
        # 好幾欄都不對：照欄位順序回第一欄（和 `parse_manual_entry` 一樣）。
        ({"year": "x", "doi": 1}, "upload_manual_title_invalid"),
        ({"title": "ok title", "doi": 1, "year": "x"}, "upload_manual_year_invalid"),
    ],
    ids=[
        "year_string",
        "year_bool",
        "year_float",
        "authors_string",
        "author_not_string",
        "no_title",
        "title_null",
        "title_number",
        "venue_list",
        "doi_number",
        "title_first",
        "year_before_doi",
    ],
)
def test_a_field_the_body_check_rejects_is_named_and_not_echoed(
    body: dict[str, Any], code: str, capsys: pytest.CaptureFixture[str]
) -> None:
    # 在 pydantic 那一層就擋下、定位得到某一欄的（缺標題、型別不對；審查 Q5）：回那一欄的代碼，
    # 回應與日誌都沒有送來的值。
    configure_logging()
    capsys.readouterr()
    fake = FakeDecisions()

    response = _post(_client(fake.routes()), REQUESTS[2][0], body)

    assert (response.status_code, _code(response)) == (422, code)
    assert response.headers["cache-control"] == "no-store"
    assert CANARY not in response.text
    assert fake.calls == []
    logs = capsys.readouterr()
    assert CANARY not in logs.out + logs.err


def _global_422_without_canary(
    response: httpx.Response, capsys: pytest.CaptureFixture[str]
) -> None:
    """交給全站處理器的 422：回 `request_invalid`；回應、標準輸出、標準錯誤都沒有送來的金絲雀，
    而且處理器那一行日誌真的印了（不是沒印所以找不到）。"""
    assert (response.status_code, _code(response)) == (422, "request_invalid")
    assert CANARY not in response.text
    logs = capsys.readouterr()
    assert CANARY not in logs.out
    assert CANARY not in logs.err
    events = [json.loads(line)["event"] for line in logs.out.splitlines()]
    assert events.count("請求的格式不對") == 1


@pytest.mark.parametrize(
    "body",
    [
        {"title": f"ok {CANARY}", "owner_id": f"{CANARY}-{uuid.uuid7()}"},
        {"title": "ok title", f"extra_{CANARY}": CANARY},
        {"title": CANARY + "x" * 5001},
        {"title": f"ok {CANARY}", "authors": [CANARY + "x" * 2001]},
        {"title": f"ok {CANARY}", "authors": [f"Wang {CANARY}"] * 1001},
        {"title": f"ok {CANARY}", "venue": CANARY + "x" * 3001},
        {"title": f"ok {CANARY}", "doi": CANARY + "x" * 3001},
        # 一欄型別不對、另一欄過大：整份當成過大的請求。
        {"title": 123, "venue": CANARY + "x" * 3001},
        {"authors": [f"Wang {CANARY}"], "extra": CANARY},
        ["not", CANARY, "object"],
    ],
    ids=[
        "extra",
        "extra_named",
        "huge_title",
        "huge_author",
        "too_many_authors",
        "huge_venue",
        "huge_doi",
        "wrong_type_and_huge",
        "missing_title_and_extra",
        "not_an_object",
    ],
)
def test_a_malformed_manual_body_is_request_invalid(
    body: Any, capsys: pytest.CaptureFixture[str]
) -> None:
    # 過大的請求、多餘欄位、本文不是物件：照舊 `request_invalid`（全站的處理器）。每一種都帶著
    # 金絲雀（審查 Q5、Q14 複查第 7 點）：回應與日誌都沒有它，處理器只記錯誤種類。
    configure_logging()
    capsys.readouterr()
    fake = FakeDecisions()
    response = _post(_client(fake.routes()), REQUESTS[2][0], body)
    _global_422_without_canary(response, capsys)
    assert fake.calls == []


def test_the_author_length_limit_itself_is_accepted_by_the_body_check() -> None:
    # 2,000 字元的一位作者過得了 pydantic（交給 `parse_manual_entry`，那裡的上限是 200：回作者欄的
    # 代碼，不是 `request_invalid`）。
    fake = FakeDecisions()
    response = _post(
        _client(fake.routes()), REQUESTS[2][0], {"title": "ok title", "authors": ["x" * 2000]}
    )
    assert (response.status_code, _code(response)) == (422, "upload_manual_authors_invalid")
    assert fake.calls == []


def test_a_not_found_is_identical_for_a_bad_id_and_a_missing_or_others_item() -> None:
    # 壞 UUID（api 自己擋）與 services 說不存在或是別人的（同一個例外）：狀態碼、本文、標頭完全一樣
    # （審查 Q17；請求 ID 每次都不同，不比）。
    path, body = REQUESTS[0]
    bad = _post(_client(FakeDecisions().routes()), path.replace(str(ITEM), "not-a-uuid"), body)
    missing = _post(_client(FakeDecisions(error=UploadItemNotFoundError()).routes()), path, body)

    def shape(response: httpx.Response) -> tuple[int, str, dict[str, str]]:
        headers = {k: v for k, v in response.headers.items() if k.lower() != "x-request-id"}
        return response.status_code, response.text, headers

    assert shape(bad) == shape(missing)
    assert shape(bad)[0] == 404
    assert shape(bad)[2]["cache-control"] == "no-store"


@pytest.mark.parametrize(
    "body",
    [
        {"item_ids": []},
        {"item_ids": [str(uuid.uuid7()) for _ in range(MAX_DECLINE_ITEMS + 1)]},
        {"item_ids": [f"not-a-uuid-{CANARY}"]},
        {f"extra_{CANARY}": CANARY},
    ],
    ids=["empty", "too_many", "bad_id", "missing"],
)
def test_a_malformed_decline_is_request_invalid(
    body: dict[str, Any], capsys: pytest.CaptureFixture[str]
) -> None:
    configure_logging()
    capsys.readouterr()
    fake = FakeDecisions()
    response = _post(_client(fake.routes()), "/api/v1/upload-items/decline", body)
    _global_422_without_canary(response, capsys)
    assert fake.calls == []


def test_the_decline_limit_itself_is_accepted() -> None:
    fake = FakeDecisions()
    body = {"item_ids": [str(uuid.uuid7()) for _ in range(MAX_DECLINE_ITEMS)]}
    assert _post(_client(fake.routes()), "/api/v1/upload-items/decline", body).status_code == 200


@pytest.mark.parametrize(("path", "body"), REQUESTS, ids=IDS)
def test_an_unexpected_error_is_logged_with_only_its_type(
    path: str, body: dict[str, Any] | None, capsys: pytest.CaptureFixture[str]
) -> None:
    # 像資料庫的 CHECK 失敗那樣，訊息帶著填的值：回應與日誌都不能出現它，日誌只記錯誤類別。
    configure_logging()
    capsys.readouterr()

    class FakeCheckViolationError(Exception):
        pass

    error = FakeCheckViolationError(f"Failing row contains ({CANARY}, 10.1/{CANARY})")
    response = _post(_client(FakeDecisions(error=error).routes()), path, body)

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
