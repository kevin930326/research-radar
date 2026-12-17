"""Crossref 的單篇回應（原始 JSON 位元組）→ `ParsedPaper`（Story 6.4a、FR-12、ADR-0082）。

純函式：不連網路、不碰資料庫、不讀設定。**只取書目**：DOI、標題、作者、期刊（只在對得上追蹤期刊
清單時）、出版年、卷、期、頁、類型。摘要、全文與其他連結、授權、出版社、引用清單都不讀
（v1 的摘要來源只有 OpenAlex），所以解析結果與日誌裡都不會有。

內容是外部的不可信輸入（AD-25：服務先存原文再呼叫這裡）：整份不是 UTF-8 的 JSON 物件、`status`
不是 `ok`、`message-type` 不是 `work`、`message` 不是物件、`message.DOI` 看不懂或和問的不一樣、
`title` 的型別不對，就丟 `ParseError`（服務當「暫時查不了」）。其他欄位型別不對、空白或存不進
資料庫時當作沒有（不讓一篇論文因為一個書目欄位整篇失敗）。標題格式對、但清完沒有字時回 None
（當作沒有這篇）。
"""

import json
import re
import unicodedata
from collections.abc import Collection, Mapping
from datetime import datetime
from typing import Any

from pydantic import ValidationError

from radar.domain.identifiers import InvalidIdentifierError, normalize_doi, normalize_issn_l
from radar.domain.papers import WORK_TYPE_PATTERN, ParsedPaper, check_storable_text
from radar.domain.parsers import ParseError
from radar.domain.validators.text_checks import normalize_text, strip_invisible

# 標籤樣的寫法：`<i>`、`</sub>`、`<mml:math xmlns:mml="…">`、`<br/>`。只認 `<` 後面接英文字母
# （或 `/` 再接字母），所以「x < y」這類比較式不會被當成標籤。屬性值認得引號：`"…"`、`'…'` 裡的
# `>` 不算標籤結尾（`<i data-note="a > b">` 整個是一個標籤）。
_TAG = re.compile(
    r"</?[A-Za-z][A-Za-z0-9:_.-]*"
    r"""(?:\s(?:[^<>"']|"[^"]*"|'[^']*')*)?"""
    r"/?>"
)
_WORK_TYPE = re.compile(WORK_TYPE_PATTERN)
# 出版年依序看這幾個日期（Crossref 的 `issued` 是最早的那一個）。
_DATE_FIELDS = ("issued", "published", "published-print", "published-online")


def plain_text(value: str) -> str:
    """外部書目欄位清成純文字：HTML 實體解碼、拿掉看不見的格式字元（`strip_invisible`）、拿掉
    標籤、控制字元換成空白，再 NFC 並把連續空白縮成一個、去頭尾（`normalize_text`）。

    先解碼再拿標籤：`&lt;i&gt;` 解出來的 `<i>` 也會拿掉。
    """
    text = _TAG.sub("", strip_invisible(value))
    text = "".join(" " if unicodedata.category(char) == "Cc" else char for char in text)
    return normalize_text(text)


def parse_crossref_work(
    content: bytes, *, doi: str, fetched_at: datetime, journal_issn_ls: Collection[str]
) -> ParsedPaper | None:
    """把 Crossref `GET /works/{DOI}` 的整份回應解析成 `ParsedPaper`（`source` 是 `crossref`）。

    `doi` 是查詢用的（正規化後的）DOI：回應的 `message.DOI` 正規化後要和它一樣。

    最上層要是 `status` 為 `ok`、`message-type` 為 `work`、`message` 是物件。欄位對應（都在
    `message` 底下）：
    - `doi`←`DOI`（必要，要和查詢的一樣）。
    - `title`←沒有、字串、或字串陣列（其他型別丟 `ParseError`）；取第一個清成純文字
      （`plain_text`）後不是空的；都沒有回 None。
    - `authors`←`author[]`：有 `family` 時是「`given` `family`」，沒有時用 `name`（機構作者），
      清成純文字，空的略過；保持順序。
    - `journal_issn_l`←`ISSN` 與 `issn-type[].value` 依序正規化後，第一個在 `journal_issn_ls`
      （追蹤期刊的 ISSN-L）裡的；都對不上就是 None（Crossref 給的不一定是 ISSN-L，不自己猜）。
    - `publication_year`←依序看 `issued`、`published`、`published-print`、`published-online`，第一個
      `date-parts[0][0]` 是 1000–9999 整數的（前一個沒有或不合法就看下一個）。
    - `volume`、`issue`←同名欄位；`first_page`、`last_page`←`page`（`a-b` 拆成兩段，否則整段是
      `first_page`）。
    - `work_type`←`type`（例如 `journal-article`；不符合格式當作沒有）。

    Raises:
        ParseError: 不是 UTF-8 的 JSON 物件、不是一篇 work、沒有 `message` 物件、`DOI` 看不懂或
            和查詢的不一樣、`title` 型別不對（訊息只有欄位路徑與原因，不含內容值）。
    """
    try:
        return _parse(content, doi, fetched_at, journal_issn_ls)
    except RecursionError:
        raise ParseError("（最上層）", "巢狀太深") from None


def _parse(
    content: bytes, wanted: str, fetched_at: datetime, journal_issn_ls: Collection[str]
) -> ParsedPaper | None:
    if not isinstance(content, bytes):
        raise ParseError("（最上層）", "內容要是位元組")
    try:
        whole: Any = json.loads(content.decode("utf-8"))
    except UnicodeDecodeError:
        raise ParseError("（最上層）", "不是 UTF-8") from None
    except ValueError:
        raise ParseError("（最上層）", "不是合法的 JSON") from None
    if not isinstance(whole, dict):
        raise ParseError("（最上層）", "要是 JSON 物件")
    if whole.get("status") != "ok":
        raise ParseError("status", "不是 ok")
    if whole.get("message-type") != "work":
        raise ParseError("message-type", "不是 work")
    message = whole.get("message")
    if not isinstance(message, dict):
        raise ParseError("message", "要是物件")
    doi_value = message.get("DOI")
    if not isinstance(doi_value, str):
        raise ParseError("message.DOI", "缺少")
    try:
        doi = normalize_doi(doi_value)
    except InvalidIdentifierError:
        raise ParseError("message.DOI", "看不懂的識別碼") from None
    if doi != wanted:
        raise ParseError("message.DOI", "和查詢的不一樣")

    title = _title(message)
    if title is None:
        return None
    first_page, last_page = _pages(message)
    work_type = message.get("type")
    values: dict[str, object] = {
        "source": "crossref",
        "fetched_at": fetched_at,
        "doi": doi,
        "openalex_id": None,
        "title": title,
        "journal_issn_l": _journal_issn_l(message, journal_issn_ls),
        "publication_year": _publication_year(message),
        "authors": _authors(message),
        "volume": _text(message.get("volume")),
        "issue": _text(message.get("issue")),
        "first_page": first_page,
        "last_page": last_page,
        "work_type": (
            work_type
            if isinstance(work_type, str)
            and len(work_type) <= 64
            and _WORK_TYPE.fullmatch(work_type)
            else None
        ),
    }
    try:
        return ParsedPaper.model_validate(values)
    except ValidationError as exc:
        # 只帶欄位路徑與錯誤種類：pydantic 的訊息可能含輸入值。
        error = exc.errors(include_input=False, include_url=False, include_context=False)[0]
        location = ".".join(str(part) for part in error["loc"]) or "（最上層）"
        raise ParseError(location, f"驗證失敗（{error['type']}）") from None


def _text(value: object) -> str | None:
    """字串清成純文字；不是字串、清完是空的、存不進資料庫的回 None（寬鬆讀取，不丟錯）。"""
    if not isinstance(value, str):
        return None
    text = plain_text(value)
    if not text:
        return None
    try:
        check_storable_text(text, "書目欄位")
    except ValueError:
        return None
    return text


def _title(message: Mapping[str, Any]) -> str | None:
    """第一個清完不是空的標題；沒有或都清空回 None。不是字串或字串陣列丟 `ParseError`。"""
    titles = message.get("title")
    if titles is None:
        return None
    if isinstance(titles, str):
        titles = [titles]
    if not isinstance(titles, list) or not all(isinstance(item, str) for item in titles):
        raise ParseError("message.title", "要是字串或字串陣列")
    for candidate in titles:
        text = _text(candidate)
        if text is not None:
            return text
    return None


def _authors(message: Mapping[str, Any]) -> tuple[str, ...]:
    entries = message.get("author")
    if not isinstance(entries, list):
        return ()
    names: list[str] = []
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        family = _text(entry.get("family"))
        if family is not None:
            given = _text(entry.get("given"))
            name: str | None = family if given is None else f"{given} {family}"
        else:
            name = _text(entry.get("name"))
        if name is not None:
            names.append(name)
    return tuple(names)


def _issns(message: Mapping[str, Any]) -> list[str]:
    """`ISSN` 與 `issn-type[].value` 依序正規化；看不懂的略過。"""
    raw: list[object] = []
    plain = message.get("ISSN")
    if isinstance(plain, list):
        raw.extend(plain)
    typed = message.get("issn-type")
    if isinstance(typed, list):
        raw.extend(item.get("value") for item in typed if isinstance(item, dict))
    issns: list[str] = []
    for value in raw:
        if not isinstance(value, str):
            continue
        try:
            issns.append(normalize_issn_l(value))
        except InvalidIdentifierError:
            continue
    return issns


def _journal_issn_l(message: Mapping[str, Any], journal_issn_ls: Collection[str]) -> str | None:
    for issn in _issns(message):
        if issn in journal_issn_ls:
            return issn
    return None


def _publication_year(message: Mapping[str, Any]) -> int | None:
    for field in _DATE_FIELDS:
        date = message.get(field)
        if not isinstance(date, dict):
            continue
        parts = date.get("date-parts")
        if not (isinstance(parts, list) and parts and isinstance(parts[0], list) and parts[0]):
            continue
        year = parts[0][0]
        if isinstance(year, int) and not isinstance(year, bool) and 1000 <= year <= 9999:
            return year
    return None


def _pages(message: Mapping[str, Any]) -> tuple[str | None, str | None]:
    page = _text(message.get("page"))
    if page is None:
        return None, None
    first, separator, last = page.partition("-")
    first_text, last_text = _text(first), _text(last)
    if separator and first_text is not None and last_text is not None:
        return first_text, last_text
    return page, None
