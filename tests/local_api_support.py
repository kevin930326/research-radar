"""本機 API 用戶端的測試共用的東西（Story 15.1、ADR-0084）：假的伺服器（`httpx2.MockTransport`，不連
網路）、合法的回應本文、組串流的函式。標題、摘要、答案都是測試自己編的。

基底網址一律明確給。這裡的埠只是一個字（假的傳輸層不連線），不是 Kevin 本機那一套系統用的埠；真的
連線的測試用測試行程自己開的隨機埠。
"""

import json
import logging
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

import httpx2
import pytest

from radar.adapters.local_api import LocalApiClient
from radar.config import load_local_api_config
from radar.domain.local_api import LocalApiConfig
from tests.database import ROOT

BASE_URL = "http://127.0.0.1:43210"
HOST = "127.0.0.1:43210"
LOGIN = "/api/v1/auth/fake-login"
PAPERS = "/api/v1/papers"
QA = "/api/v1/qa"
MEMBER = uuid.UUID("11111111-1111-4111-8111-111111111111")
OTHER_MEMBER = uuid.UUID("22222222-2222-4222-8222-222222222222")
PAPER_A = uuid.UUID("aaaaaaaa-0000-4000-8000-000000000001")
PAPER_B = uuid.UUID("aaaaaaaa-0000-4000-8000-000000000002")
SESSION = "test-session-value"
PROVENANCE = {
    "model": "fake-model",
    "generated_at": "2026-12-01T00:00:00Z",
    "input_kind": "abstract",
    "human_verified": False,
}

type Reply = httpx2.Response | Exception


def local_api_config(**changes: Any) -> LocalApiConfig:
    """repo 裡真的 `config/local_api.yaml`；`changes` 換掉某幾欄。"""
    config = load_local_api_config({"RADAR_CONFIG_DIR": str(ROOT / "config")})
    return LocalApiConfig.model_validate(config.model_dump() | changes)


def problem(status: int, code: str) -> httpx2.Response:
    """伺服器的錯誤回應（RFC 9457）。"""
    body = {"type": "about:blank", "title": "Test", "status": status, "code": code}
    return httpx2.Response(
        status, content=json.dumps(body), headers={"Content-Type": "application/problem+json"}
    )


def login_options(*members: uuid.UUID, mode: str = "pick_member") -> httpx2.Response:
    return httpx2.Response(
        200,
        json={
            "mode": mode,
            "members": [
                {"member_id": str(member), "display_name": f"測試成員{index}"}
                for index, member in enumerate(members, start=1)
            ],
        },
    )


def session_cookie(value: str) -> str:
    return f"__Host-radar_session={value}; HttpOnly; Max-Age=2592000; Path=/; SameSite=lax; Secure"


def logged_in(value: str = SESSION) -> httpx2.Response:
    return httpx2.Response(200, json={"next": "/"}, headers={"Set-Cookie": session_cookie(value)})


def row(paper_id: uuid.UUID = PAPER_A, **changes: Any) -> dict[str, Any]:
    """搜尋結果的一列（伺服器給的所有欄位）。"""
    return {
        "id": str(paper_id),
        "title": "Made-up trust title",
        "authors": ["A. One", "B. Two", "C. Three"],
        "author_count": 5,
        "publication_year": 2024,
        "journal": "misq",
        "journal_issn_l": "0276-7783",
        "doi": "10.9999/local.1",
        "doi_url": "https://doi.org/10.9999/local.1",
        "has_abstract": True,
        "in_scope": True,
        "is_retracted": False,
        "in_my_library": True,
        "summary_research_question": "測試的研究問題",
    } | changes


def paper_list(*rows: dict[str, Any]) -> httpx2.Response:
    return httpx2.Response(
        200, json={"items": list(rows), "next_cursor": None, "total": len(rows), "snapshot": None}
    )


def paper_page(paper_id: uuid.UUID = PAPER_A, **changes: Any) -> dict[str, Any]:
    """論文頁的整份回應，含成員自己的 PDF 與手填書目（用戶端不可以讀進來）。`changes` 的
    `paper` 只換掉書目的某幾欄，其他鍵整個換掉。"""
    paper = {
        "id": str(paper_id),
        "title": "Made-up trust title",
        "authors": ["A. One", "B. Two", "C. Three", "D. Four"],
        "publication_year": 2024,
        "journal": "misq",
        "journal_issn_l": "0276-7783",
        "volume": "48",
        "issue": "2",
        "first_page": "1",
        "last_page": "20",
        "doi": "10.9999/local.1",
        "doi_url": "https://doi.org/10.9999/local.1",
        "openalex_id": "W1",
        "openalex_url": "https://openalex.org/W1",
        "cited_by_count": 3,
        "in_scope": True,
        "origin": "tracked",
        "is_retracted": False,
    }
    page = {
        "paper": paper | changes.pop("paper", {}),
        "abstract": {"content": "Trust increases loyalty.", "source": "openalex"},
        "zh_summary": {
            "state": "ready",
            "value": {
                "zh_summary_id": str(uuid.UUID(int=7)),
                "research_question": "信任會不會提高忠誠度",
                "method": "問卷",
                "theory": None,
                "findings": "會",
                "reported_fields": [],
            },
            "provenance": PROVENANCE,
        },
        "classification": {
            "state": "ready",
            "value": {
                "classification_id": str(uuid.UUID(int=8)),
                "topic": _keys("e_commerce", "trust"),
                "method": _keys("survey"),
            },
            "provenance": PROVENANCE,
        },
        "research_model": {"state": "pending_batch", "value": None, "provenance": None},
        "full_text_links": {"doi_url": "https://doi.org/10.9999/local.1", "open_access_url": None},
        "snapshot": {"number": 1, "as_of": "2026-12-01T00:00:00Z"},
        "in_my_library": True,
        "my_pdfs": [
            {
                "id": str(uuid.UUID(int=9)),
                "filename": "canary-my-file-name",
                "uploaded_at": "2026-12-01T00:00:00Z",
            }
        ],
        "is_my_manual_entry": True,
        "manual_entry": {"venue": "canary-manual-venue", "doi": "canary-manual-doi"},
    }
    return page | changes


def _keys(*keys: str) -> dict[str, Any]:
    return {
        "keys": list(keys),
        "human_verified": False,
        "fix_member_count": 0,
        "members_disagree": False,
    }


# --- 串流 ---------------------------------------------------------------------------------------


def event(name: str, data: Any) -> str:
    """一個 SSE 事件；`data` 是字串時原樣放（用來放壞掉的 JSON）。"""
    text = data if isinstance(data, str) else json.dumps(data, ensure_ascii=False)
    return f"event: {name}\ndata: {text}\n\n"


def route(name: str, topic_key: str | None = None) -> str:
    return event("route", {"route": name, "topic_key": topic_key})


def text(value: str) -> str:
    return event("text", {"kind": "text", "text": value})


def cite(number: int, paper_id: uuid.UUID) -> str:
    return event("citation", {"kind": "citation", "number": number, "paper_id": str(paper_id)})


def done(**changes: Any) -> str:
    return event(
        "done",
        {
            "dropped_citations": 0,
            "grounded": True,
            "provenance": PROVENANCE,
            "no_abstract": [],
            "remaining_questions": 99,
        }
        | changes,
    )


def stream(*parts: str, content_type: str = "text/event-stream; charset=utf-8") -> httpx2.Response:
    """整條串流一塊送完。"""
    return httpx2.Response(
        200, content="".join(parts).encode(), headers={"Content-Type": content_type}
    )


# --- 假的伺服器 ---------------------------------------------------------------------------------


@dataclass
class FakeServer:
    """照（方法, 路徑）回準備好的回應，記下每個請求。一條路徑有好幾個回應時照順序給，最後一個重複
    用；沒準備的（方法, 路徑）直接讓測試失敗（用戶端不該呼叫別的路徑）。"""

    replies: dict[tuple[str, str], list[Reply | Callable[[], Reply]]] = field(default_factory=dict)
    requests: list[httpx2.Request] = field(default_factory=list)

    def on(self, method: str, path: str, *replies: Reply | Callable[[], Reply]) -> FakeServer:
        self.replies[method, path] = list(replies)
        return self

    def __call__(self, request: httpx2.Request) -> httpx2.Response:
        request.read()
        self.requests.append(request)
        key = (request.method, request.url.path)
        assert key in self.replies, f"用戶端呼叫了沒有准的路徑：{key}"
        waiting = self.replies[key]
        reply = waiting.pop(0) if len(waiting) > 1 else waiting[0]
        made = reply if isinstance(reply, httpx2.Response | Exception) else reply()
        if isinstance(made, Exception):
            raise made
        # 同一個回應物件重複用時，本文已經讀過：每次都給新的。
        if made.is_stream_consumed or made.is_closed:
            made = httpx2.Response(made.status_code, content=made.content, headers=made.headers)
        return made

    def calls(self, path: str | None = None) -> list[tuple[str, str]]:
        """送過的（方法, 路徑＋查詢字串），照順序；`path` 只看那一條路徑。"""
        return [
            (request.method, request.url.raw_path.decode())
            for request in self.requests
            if path is None or request.url.path == path
        ]


def signed_in_server() -> FakeServer:
    """只有一位成員、登入會成功的假伺服器。"""
    return FakeServer().on("GET", LOGIN, login_options(MEMBER)).on("POST", LOGIN, logged_in())


def client_for(
    server: FakeServer, *, member_id: uuid.UUID | None = None, **config: Any
) -> LocalApiClient:
    """接到假伺服器的用戶端（不連網路）。"""
    return LocalApiClient(
        BASE_URL,
        local_api_config(**config),
        member_id=member_id,
        transport=httpx2.MockTransport(server),
    )


def log_everything(caplog: pytest.LogCaptureFixture) -> None:
    """所有日誌都收（到這條測試結束）。HTTP 套件的要另外調：同一輪裡別的測試跑過通用日誌設定，會把
    `httpx2` 關到 WARNING，「日誌裡沒有」就會因為根本沒寫而通過。"""
    for name in ("", "httpx2", "httpcore2"):
        caplog.set_level(logging.DEBUG, logger=name or None)
