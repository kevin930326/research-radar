"""Crossref 的單篇回應 → `ParsedPaper`（`radar.domain.parsers.crossref`，Story 6.4a、ADR-0082）：
只取書目、標題清成純文字、清完是空的當作沒有（標題型別不對是看不懂）、ISSN 只在對得上期刊清單
時才填、摘要與全文連結不出現在解析結果裡；外層形狀（`status`、`message-type`）與 DOI 和查詢的一樣
由這裡驗（AD-25：服務先存原文再解析）。回應都是這裡自己造的書目。
"""

import json
from datetime import UTC, datetime
from typing import Any

import pytest

from radar.domain.parsers import ParseError
from radar.domain.parsers.crossref import parse_crossref_work, plain_text

FETCHED_AT = datetime(2026, 12, 17, 3, 0, tzinfo=UTC)
DOI = "10.1234/test.0001"
TRACKED = frozenset({"0276-7783", "1047-7047"})
ABSTRACT_SENTINEL = "SENTINEL-ABSTRACT-TEXT"
LINK_SENTINEL = "SENTINEL-LINK-TARGET"


def _whole(message: dict[str, Any], **outer: Any) -> bytes:
    return json.dumps(
        {"status": "ok", "message-type": "work", "message": message, **outer}
    ).encode()


def _body(**message: Any) -> bytes:
    values: dict[str, Any] = {
        "DOI": "10.1234/TEST.0001",
        "title": ["A Test Title"],
        "author": [
            {"given": "Ada", "family": "Example", "sequence": "first"},
            {"name": "Test Consortium"},
            {"given": "Only Given"},
            {"family": "Solo"},
        ],
        "ISSN": ["1234-5678", "0276-7783"],
        "issued": {"date-parts": [[2021, 3, 1]]},
        "volume": "45",
        "issue": "2",
        "page": "101-130",
        "type": "journal-article",
        "abstract": f"<jats:p>{ABSTRACT_SENTINEL}</jats:p>",
        "link": [{"URL": f"https://publisher.example/{LINK_SENTINEL}"}],
        "license": [{"URL": "https://license.example/x"}],
        "publisher": "Example Press",
        "reference": [{"DOI": "10.9999/ref"}],
        "is-referenced-by-count": 12,
    }
    values.update(message)
    return json.dumps({"status": "ok", "message-type": "work", "message": values}).encode()


def _parse(content: bytes, issn_ls: frozenset[str] = TRACKED, doi: str = DOI) -> Any:
    return parse_crossref_work(content, doi=doi, fetched_at=FETCHED_AT, journal_issn_ls=issn_ls)


def test_parses_bibliography_only() -> None:
    paper = _parse(_body())

    assert paper.source == "crossref"
    assert paper.fetched_at == FETCHED_AT
    assert paper.doi == DOI
    assert paper.openalex_id is None
    assert paper.title == "A Test Title"
    assert paper.authors == ("Ada Example", "Test Consortium", "Solo")
    assert paper.journal_issn_l == "0276-7783"
    assert paper.publication_year == 2021
    assert (paper.volume, paper.issue) == ("45", "2")
    assert (paper.first_page, paper.last_page) == ("101", "130")
    assert paper.work_type == "journal-article"
    # 摘要、授權、出版社、引用清單、被引用次數都不拿。
    assert paper.abstract is None
    assert paper.abstract_source is None
    assert paper.primary_license is None
    assert paper.publisher_ids == ()
    assert paper.publisher_names == ()
    assert paper.referenced_works == ()
    assert paper.cited_by_count is None
    assert paper.keywords == ()


def test_abstract_and_links_never_appear_in_the_result() -> None:
    dumped = json.dumps(_parse(_body()).model_dump(mode="json"), ensure_ascii=False)

    assert ABSTRACT_SENTINEL not in dumped
    assert LINK_SENTINEL not in dumped
    assert "publisher.example" not in dumped


# --- 標題 ---------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("<i>In vivo</i> Studies of <sub>2</sub>O", "In vivo Studies of 2O"),
        ("Trust &amp; Distrust in   IS", "Trust & Distrust in IS"),
        ("&lt;b&gt;Bold&lt;/b&gt; claims", "Bold claims"),
        ("When x &lt; y and a > b", "When x < y and a > b"),
        ('<mml:math xmlns:mml="http://x"><mml:mi>k</mml:mi></mml:math>-means', "k-means"),
        ("Line\nbreak\tand​zero width", "Line break andzero width"),
        ("Nul\x00char", "Nul char"),
        ('<i data-note="a > b">Trust</i>', "Trust"),
        ("<span title='x>y' class=\"c\">Fit</span> of x < y", "Fit of x < y"),
        ('Open <i data-note="never closed>Trust', 'Open <i data-note="never closed>Trust'),
    ],
)
def test_title_is_cleaned_to_plain_text(raw: str, expected: str) -> None:
    assert plain_text(raw) == expected
    assert _parse(_body(title=[raw])).title == expected


@pytest.mark.parametrize(
    "title",
    [[], [""], ["   "], ["<i></i>"], ["&nbsp;"], None, "", ["<br/>", "  "]],
)
def test_title_empty_after_cleaning_is_none(title: Any) -> None:
    assert _parse(_body(title=title)) is None


@pytest.mark.parametrize("title", [5, {"en": "x"}, [None], ["ok", 3], True])
def test_title_of_the_wrong_type_is_a_parse_error(title: Any) -> None:
    with pytest.raises(ParseError) as caught:
        _parse(_body(title=title))

    assert caught.value.path == "message.title"


def test_first_non_empty_title_wins() -> None:
    assert _parse(_body(title=["<i> </i>", "Second", "Third"])).title == "Second"


def test_missing_title_key_is_none() -> None:
    content = json.loads(_body())
    del content["message"]["title"]

    assert _parse(json.dumps(content).encode()) is None


# --- 期刊 ---------------------------------------------------------------------------------------


def test_issn_matching_the_journal_list_is_filled() -> None:
    assert _parse(_body(ISSN=["1047-7047"])).journal_issn_l == "1047-7047"


def test_issn_type_values_are_also_checked() -> None:
    paper = _parse(_body(ISSN=None, **{"issn-type": [{"type": "print", "value": "10477047"}]}))

    assert paper.journal_issn_l == "1047-7047"


@pytest.mark.parametrize("issns", [["1234-5678"], [], None, ["bad"], [1047, "x"]])
def test_issn_not_in_the_journal_list_is_left_empty(issns: Any) -> None:
    assert _parse(_body(ISSN=issns)).journal_issn_l is None


def test_empty_journal_list_never_fills_the_journal() -> None:
    assert _parse(_body(), frozenset()).journal_issn_l is None


# --- 其他書目欄位 -------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("message", "year"),
    [
        ({"issued": {"date-parts": [[None]]}, "published": {"date-parts": [[2019]]}}, 2019),
        ({"issued": {"date-parts": [[999]]}}, None),
        ({"issued": {"date-parts": [[True]]}}, None),
        ({"issued": {"date-parts": [["2020"]]}}, None),
        ({"issued": None, "published-online": {"date-parts": [[2018, 1]]}}, 2018),
        ({"issued": {"date-parts": []}}, None),
    ],
)
def test_publication_year(message: dict[str, Any], year: int | None) -> None:
    assert _parse(_body(**message)).publication_year == year


@pytest.mark.parametrize(
    ("page", "pages"),
    [
        ("e12345", ("e12345", None)),
        ("12-", ("12-", None)),
        ("  ", (None, None)),
        (None, (None, None)),
        (7, (None, None)),
    ],
)
def test_pages(page: Any, pages: tuple[str | None, str | None]) -> None:
    paper = _parse(_body(page=page))

    assert (paper.first_page, paper.last_page) == pages


@pytest.mark.parametrize("value", ["Journal Article", "", 5, "x" * 65, "journal-article\n"])
def test_bad_work_type_is_none(value: Any) -> None:
    assert _parse(_body(type=value)).work_type is None


def test_bad_optional_fields_are_dropped_not_fatal() -> None:
    paper = _parse(_body(author="nobody", volume=["1"], issue="\ud800", ISSN="0276-7783"))

    assert paper.authors == ()
    assert paper.volume is None
    assert paper.issue is None
    assert paper.journal_issn_l is None


# --- 看不懂 -------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("content", "path"),
    [
        (b"\xff", "（最上層）"),
        (b"not json", "（最上層）"),
        (b"[]", "（最上層）"),
        (json.dumps({"status": "ok", "message-type": "work"}).encode(), "message"),
        (_whole([]), "message"),  # type: ignore[arg-type]
        (_whole({"title": ["x"]}), "message.DOI"),
        (_whole({"DOI": "nope", "title": ["x"]}), "message.DOI"),
        (_whole({"DOI": "10.1234/other", "title": ["x"]}), "message.DOI"),
        (_whole({"DOI": DOI, "title": ["x"]}, status="error"), "status"),
        (json.dumps({"message-type": "work", "message": {"DOI": DOI}}).encode(), "status"),
        (_whole({"DOI": DOI, "title": ["x"]}, **{"message-type": "work-list"}), "message-type"),
        (b"[" * 100_000 + b"]" * 100_000, "（最上層）"),
    ],
)
def test_unreadable_content_raises_parse_error(content: bytes, path: str) -> None:
    with pytest.raises(ParseError) as caught:
        _parse(content)

    assert caught.value.path == path


def test_doi_mismatch_is_caught_even_when_the_title_is_empty() -> None:
    with pytest.raises(ParseError) as caught:
        _parse(_whole({"DOI": "10.1234/other", "title": []}))

    assert caught.value.path == "message.DOI"


def test_unreadable_content_never_shows_the_values() -> None:
    with pytest.raises(ParseError) as caught:
        _parse(_whole({"DOI": "10.1234/other", "title": [ABSTRACT_SENTINEL]}))

    assert "10.1234/other" not in str(caught.value)
    assert ABSTRACT_SENTINEL not in str(caught.value)
