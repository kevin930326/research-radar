"""上傳項目的收尾（ADR-0013「2026-12-23 補」），不連資料庫：

- 從 PDF 讀出的標題只有一份檢查（`checked_read_title`）：存進去之前與回給畫面之前用同一個。
- 清單的兩個新欄位都有預設值（可空的是空的、旗標是否），示範站的 OpenAPI 沒有它們。
- 開啟 PDF 時關連線自己出錯：三個關的地方（送完之後、一段一段讀完或讀到一半斷掉、大小欄位不能用）都
  只記錯誤類別、用同一個事件名稱；有原本的錯照丟原本的，沒有的話結果照樣是成功。真的 S3 物件儲存
  程式配假的回應本文。
"""

import json
from collections.abc import MutableMapping
from pathlib import Path
from typing import Any

import anyio
import pytest
from starlette.requests import ClientDisconnect
from structlog.testing import capture_logs

from radar.adapters import object_store as s3
from radar.domain.uploads import (
    MAX_READ_TITLE_LENGTH,
    PdfReadError,
    checked_read_title,
    parse_pdf_head,
)
from radar.entrypoints.api.uploads import PdfStreamResponse, UploadListItemResponse
from tests.unit.test_pdf_open_headers import (
    CLOSE_CANARY,
    STORED,
    _Body,
    _CloseFailedError,
    _drive,
    _failing_close,
    _opened,
    _scripted,
    _ScriptedClient,
)

ROOT = Path(__file__).resolve().parents[2]
CLOSE_EVENT = {
    "event": "關掉 PDF 的連線時出錯",
    "error_type": "_CloseFailedError",
    "log_level": "warning",
}
WHOLE = b"%PDF-1.7 part rest"


# --- PDF 讀出的標題 -----------------------------------------------------------------------------


@pytest.mark.parametrize(
    "title",
    ["A Study Of Labs", "論文的標題", "字" * MAX_READ_TITLE_LENGTH, "<b>not html</b> & more"],
    ids=["english", "chinese", "at_the_limit", "markup_is_plain_text"],
)
def test_an_acceptable_title_is_the_same_when_stored_and_when_shown(title: str) -> None:
    payload = json.dumps({"doi": None, "title": title, "page_count": 1}).encode()

    assert parse_pdf_head(payload).title == title
    assert checked_read_title(title) == title


@pytest.mark.parametrize(
    "title",
    [
        "",
        "  \u200d ",
        "字" * (MAX_READ_TITLE_LENGTH + 1),
        "a\u202eb",
        "a\u200bb",
        "a\nb",
        "a\x00b",
        "a\ud800b",
        7,
        ["a"],
    ],
    ids=[
        "empty",
        "blank",
        "too_long",
        "bidi",
        "zero_width",
        "newline",
        "nul",
        "surrogate",
        "number",
        "list",
    ],
)
def test_an_unacceptable_title_is_neither_stored_nor_shown(title: object) -> None:
    payload = json.dumps({"doi": None, "title": title, "page_count": 1}).encode()

    with pytest.raises(PdfReadError):
        parse_pdf_head(payload)
    assert checked_read_title(title) is None


def test_no_title_is_no_title() -> None:
    assert parse_pdf_head(b'{"doi": null, "title": null, "page_count": 1}').title is None
    assert checked_read_title(None) is None


def test_both_new_fields_have_defaults_and_stay_out_of_the_demo_site() -> None:
    fields = UploadListItemResponse.model_fields
    schema = json.loads((ROOT / "openapi.json").read_text(encoding="utf-8"))
    listed = schema["components"]["schemas"]["UploadListItemResponse"]
    demo = (ROOT / "demo-openapi.json").read_text(encoding="utf-8")

    assert (fields["pdf_title"].default, fields["is_manual_entry"].default) == (None, False)
    for name in ("pdf_title", "is_manual_entry"):
        assert name in listed["properties"]
        assert name not in listed["required"]
        assert name not in demo


# --- 關連線自己出錯 -----------------------------------------------------------------------------


class _FailingBody(_Body):
    """關得掉、但每次關完自己丟錯的回應本文。"""

    def close(self) -> None:
        super().close()
        raise _CloseFailedError(CLOSE_CANARY)


def _client(*, broken: bool = False, sizes: dict[str, Any] | None = None) -> _ScriptedClient:
    client = _ScriptedClient(sizes=sizes)
    client.body = _FailingBody(broken=broken)
    return client


def test_a_failing_close_after_reading_it_all_keeps_the_content() -> None:
    client = _client()
    with capture_logs() as logs:
        content = b"".join(_scripted(client).open_stream(STORED).chunks)

    assert content == WHOLE
    assert client.body.closed
    assert logs == [CLOSE_EVENT]


def test_a_failing_close_does_not_hide_a_broken_stream() -> None:
    client = _client(broken=True)
    opened = _scripted(client).open_stream(STORED)
    with capture_logs() as logs, pytest.raises(s3.ObjectStoreUnavailableError) as caught:
        list(opened.chunks)

    assert caught.value.error_type == "ReadTimeoutError"
    assert caught.value.__cause__ is None
    assert caught.value.__context__ is None
    assert client.body.closed
    assert logs == [CLOSE_EVENT]


def test_a_failing_close_when_the_reader_stops_early_is_only_logged() -> None:
    client = _client()
    chunks = _scripted(client).open_stream(STORED).chunks
    next(chunks)
    with capture_logs() as logs:
        chunks.close()

    assert client.body.closed
    assert logs == [CLOSE_EVENT]


@pytest.mark.parametrize(
    ("sizes", "error"),
    [({}, KeyError), ({"ContentLength": None}, TypeError), ({"ContentLength": "x"}, ValueError)],
    ids=["missing", "none", "text"],
)
def test_a_failing_close_does_not_hide_an_unusable_size(
    sizes: dict[str, Any], error: type[Exception]
) -> None:
    client = _client(sizes=sizes)
    with capture_logs() as logs, pytest.raises(error):
        _scripted(client).open_stream(STORED)

    assert client.body.closed
    assert logs == [CLOSE_EVENT]


def _sent(messages: list[MutableMapping[str, Any]]) -> tuple[int, bytes, bool]:
    """（狀態碼, 本文, 有沒有好好結束）。"""
    body = b"".join(message.get("body", b"") for message in messages)
    return messages[0]["status"], body, messages[-1].get("more_body") is False


def test_a_failing_close_after_sending_it_all_is_still_a_success() -> None:
    # 本文自己關得掉，只有回應結束時那一次關出錯（`OpenedPdf.close`）。
    client = _ScriptedClient()
    with capture_logs() as logs:
        messages = anyio.run(_drive, PdfStreamResponse.for_opened(_failing_close(client)))

    assert _sent(messages) == (200, WHOLE, True)
    assert client.body.closed
    assert logs == [CLOSE_EVENT]


def test_every_close_failing_still_sends_the_whole_pdf() -> None:
    # 整條路都是真的：一段一段讀完關一次、回應結束再關一次，兩次都出錯，記兩筆。
    client = _client()
    with capture_logs() as logs:
        messages = anyio.run(_drive, PdfStreamResponse.for_opened(_opened(client)))

    assert _sent(messages) == (200, WHOLE, True)
    assert logs == [CLOSE_EVENT, CLOSE_EVENT]


def test_every_close_failing_does_not_hide_that_the_browser_left() -> None:
    client = _client()
    response = PdfStreamResponse.for_opened(_opened(client))
    with capture_logs() as logs, pytest.raises(ClientDisconnect):
        anyio.run(lambda: _drive(response, spec_version="2.4", fail_on=2))

    assert client.body.closed
    assert CLOSE_CANARY not in repr(logs)
    assert logs
    assert all(record == CLOSE_EVENT for record in logs)
