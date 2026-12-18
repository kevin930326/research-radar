"""手填書目的驗證（`domain/uploads.parse_manual_entry`，Story 6.5a）：當使用者輸入驗證，不收的回
那一欄。

- 標題必填、去頭尾空白之後不能是空的；作者是字串的清單（空白那一格略過）；年份 1800～今年＋1、
  不收布林；出處與 DOI 選填；DOI 要 `normalize_doi` 認得，存正規化之後的寫法。
- 每一欄都不收控制字元與看不見的格式字元、有長度上限；錯誤訊息只有欄位名稱、不帶填的值。
- 好幾欄都不收時回第一個（標題、作者、年份、出處、DOI 的順序）。
"""

from typing import Any

import pytest
from hypothesis import given
from hypothesis import strategies as st

from radar.domain.uploads import (
    MAX_MANUAL_AUTHOR_LENGTH,
    MAX_MANUAL_AUTHORS,
    MAX_MANUAL_DOI_LENGTH,
    MAX_MANUAL_TITLE_LENGTH,
    MAX_MANUAL_VENUE_LENGTH,
    MIN_MANUAL_YEAR,
    InvalidManualEntryError,
    ManualEntry,
    ManualField,
    parse_manual_entry,
)

YEAR = 2026
CANARY = "canary-manual-77f3"


def _parse(**fields: Any) -> ManualEntry:
    values: dict[str, Any] = {
        "title": "A fake manual title",
        "authors": [],
        "year": None,
        "venue": None,
        "doi": None,
        **fields,
    }
    return parse_manual_entry(current_year=YEAR, **values)


def _rejected(**fields: Any) -> ManualField:
    with pytest.raises(InvalidManualEntryError) as caught:
        _parse(**fields)
    for value in fields.values():
        if isinstance(value, str) and value.strip():
            assert value.strip() not in str(caught.value)
    return caught.value.field


def test_a_full_entry_is_cleaned() -> None:
    entry = _parse(
        title="  Cafe\u0301 platforms  ",
        authors=[" Wang, Mei ", "  ", "Lee, Ann"],
        year=2024,
        venue=" Fake Journal Of Tests ",
        doi="doi:10.1234/ABC.5",
    )

    assert entry == ManualEntry(
        title="Café platforms",
        authors=("Wang, Mei", "Lee, Ann"),
        year=2024,
        venue="Fake Journal Of Tests",
        doi="10.1234/abc.5",
    )


def test_only_the_title_is_required() -> None:
    entry = parse_manual_entry(
        title="Only a title", authors=None, year=None, venue="  ", doi="", current_year=YEAR
    )

    assert entry == ManualEntry(title="Only a title", authors=(), year=None, venue=None, doi=None)


@pytest.mark.parametrize(
    "title",
    [None, "", "   ", "\u200d", 42, ["x"], "x" * (MAX_MANUAL_TITLE_LENGTH + 1), "a\nb", "a\u200bb"],
    ids=["none", "empty", "spaces", "zwj", "int", "list", "too_long", "newline", "zero_width"],
)
def test_a_bad_title_is_named(title: object) -> None:
    assert _rejected(title=title) is ManualField.TITLE


def test_the_title_may_be_as_long_as_the_limit() -> None:
    assert _parse(title=" " + "x" * MAX_MANUAL_TITLE_LENGTH + " ").title == (
        "x" * MAX_MANUAL_TITLE_LENGTH
    )


@pytest.mark.parametrize(
    "authors",
    [
        "Wang, Mei",
        {"name": "x"},
        [None],
        [3],
        ["x"] * (MAX_MANUAL_AUTHORS + 1),
        ["x" * (MAX_MANUAL_AUTHOR_LENGTH + 1)],
        ["ok", "bad\tname"],
    ],
    ids=["string", "dict", "none_entry", "int_entry", "too_many", "too_long", "control"],
)
def test_bad_authors_are_named(authors: object) -> None:
    assert _rejected(authors=authors) is ManualField.AUTHORS


def test_authors_may_reach_the_limits() -> None:
    names = ["x" * MAX_MANUAL_AUTHOR_LENGTH] * MAX_MANUAL_AUTHORS
    assert _parse(authors=names).authors == tuple(names)


@pytest.mark.parametrize(
    "year",
    [True, False, "2024", 2024.0, MIN_MANUAL_YEAR - 1, YEAR + 2],
    ids=["true", "false", "string", "float", "too_early", "too_late"],
)
def test_a_bad_year_is_named(year: object) -> None:
    assert _rejected(year=year) is ManualField.YEAR


@pytest.mark.parametrize("year", [MIN_MANUAL_YEAR, YEAR, YEAR + 1])
def test_years_at_the_edges_are_kept(year: int) -> None:
    assert _parse(year=year).year == year


@pytest.mark.parametrize(
    "venue", [3, "x" * (MAX_MANUAL_VENUE_LENGTH + 1), "Journal\x00"], ids=["int", "long", "nul"]
)
def test_a_bad_venue_is_named(venue: object) -> None:
    assert _rejected(venue=venue) is ManualField.VENUE


@pytest.mark.parametrize(
    "doi",
    [
        f"not a doi {CANARY}",
        "10.1/has space",
        "10.1/" + "x" * MAX_MANUAL_DOI_LENGTH,
        "10.1/ok\u202e",
        7,
    ],
    ids=["words", "space", "too_long", "bidi", "int"],
)
def test_a_bad_doi_is_named(doi: object) -> None:
    assert _rejected(doi=doi) is ManualField.DOI


def test_the_first_bad_field_is_the_one_named() -> None:
    assert _rejected(title="", authors="x", year=True, venue=1, doi="x") is ManualField.TITLE
    assert _rejected(authors="x", year=True, venue=1, doi="x") is ManualField.AUTHORS
    assert _rejected(year=True, venue=1, doi="x") is ManualField.YEAR
    assert _rejected(venue=1, doi="x") is ManualField.VENUE


def test_the_error_message_has_only_the_field_name() -> None:
    with pytest.raises(InvalidManualEntryError) as caught:
        _parse(doi=f"bad {CANARY}")

    assert str(caught.value) == "手填書目的欄位不收：doi"


@given(st.text(max_size=80))
def test_any_text_title_is_kept_cleaned_or_named(title: str) -> None:
    # 任何文字：收下的是去頭尾空白、沒有不收的字元的；不收的一定指名標題。
    field: ManualField | None = None
    try:
        entry = _parse(title=title)
    except InvalidManualEntryError as exc:
        field = exc.field
    if field is not None:
        assert field is ManualField.TITLE
        return
    assert entry.title == entry.title.strip()
    assert entry.title
    assert _parse(title=entry.title).title == entry.title
