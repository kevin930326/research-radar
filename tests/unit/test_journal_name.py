"""期刊名稱（ADR-0083）：清洗規則、OpenAlex 解析、不算進 `source_hash`、Crossref 不帶、示範站的結構
沒有它、文獻庫回應什麼時候給出處。

清洗的期望值都直接寫死（不拿清洗函式自己算）。名稱都是測試自己編的。
"""

import json
import unicodedata
from datetime import UTC, datetime
from typing import Any

import pytest
from hypothesis import given
from hypothesis import strategies as st

from radar.domain.demo_export import build_demo_openapi
from radar.domain.library import AddedVia, LibraryEntry, LibraryItem
from radar.domain.papers import MAX_JOURNAL_NAME_LENGTH, ParsedPaper, clean_journal_name
from radar.domain.parsers.crossref import parse_crossref_work
from radar.domain.parsers.openalex import parse_openalex_work
from radar.domain.uploads import MAX_MANUAL_VENUE_LENGTH
from radar.entrypoints.api.library import LibraryItemResponse, library_item_response
from tests.demo_works import demo_work
from tests.unit.test_api_library import ENTRY

FETCHED_AT = datetime(2026, 12, 23, 3, 0, tzinfo=UTC)
ISSN = "1471-7727"
NAME = "Journal of Made Up Studies"


def _parse(display_name: object, **options: Any) -> ParsedPaper:
    work = demo_work(1, issn_l=ISSN, **options)
    source = (work["primary_location"] or {}).get("source")
    if source is not None:
        source["display_name"] = display_name
    # ensure_ascii：落單的代理字元寫成 `\\ud800`，和外部來源給得出來的位元組一樣。
    return parse_openalex_work(json.dumps(work).encode("ascii"), fetched_at=FETCHED_AT)


# （來源給的值, 存下的值）
CLEANED: dict[str, tuple[object, str | None]] = {
    "plain": (NAME, NAME),
    "trimmed": (f"  {NAME}\t", NAME),
    "chinese": ("資訊管理學報", "資訊管理學報"),
    "newline": ("Journal\nof\r\nTests", "Journal of Tests"),
    "nul": ("Journal\x00of Tests", "Journal of Tests"),
    "c1_next_line": ("Journal\x85of Tests", "Journal of Tests"),
    # 這兩個不算空白（`str.isspace()` 是假）：控制字元沒擋的話，縮空白那一步救不了。
    "c1_padding": ("Journal\x80of Tests", "Journal of Tests"),
    "c1_control_sequence": ("Journal\x9bof Tests", "Journal of Tests"),
    "line_separator": ("Journal\u2028of\u2029Tests", "Journal of Tests"),
    "zero_width": ("Jour\u200bnal\ufeff of Tests\u2060", "Journal of Tests"),
    "bidi_override": ("\u202eJournal\u202c of \u2067Tests\u2069", "Journal of Tests"),
    "bidi_marks": ("\u200eJournal \u200fof\u061c Tests", "Journal of Tests"),
    "soft_hyphen": ("Jour\u00adnal", "Journal"),
    "wide_space": ("Journal\u3000\u00a0of  Tests", "Journal of Tests"),
    "nfc": ("Re\u0301sume\u0301", "R\u00e9sum\u00e9"),
    "at_the_limit": ("x" * 300, "x" * 300),
    "at_the_limit_after_cleaning": ("x" * 300 + "\u200b\n ", "x" * 300),
    "too_long": ("x" * 301, None),
    "null": (None, None),
    "empty": ("", None),
    "spaces": (" \u3000\t ", None),
    "only_controls": ("\x00\x01\n\x7f", None),
    "only_invisible": ("\u200b\u202e\u2066\ufeff", None),
    "only_joiner": ("\u200d", None),
    # 不是空白、也不是格式字元，畫面上卻看不到字。
    "only_hangul_filler": ("\u3164", None),
    "only_hangul_choseong_filler": ("\u115f", None),
    "only_hangul_jungseong_filler": ("\u1160", None),
    "only_halfwidth_hangul_filler": ("\uffa0 \uffa0", None),
    "only_blank_braille": ("\u2800", None),
    "only_variation_selector": ("\ufe0f", None),
    "only_combining_mark": ("\u0301", None),
    "only_punctuation": ("- . -", None),
    "one_letter": ("\u3164X", "\u3164X"),
    "only_digits": ("2600", "2600"),
    "lone_surrogate": ("Journal \ud800 of Tests", None),
    "number": (7, None),
    "boolean": (True, None),
    "list": ([NAME], None),
    "object": ({"name": NAME}, None),
}


@pytest.mark.parametrize("case", list(CLEANED))
def test_a_name_from_openalex_is_cleaned_or_dropped_without_failing_the_paper(case: str) -> None:
    raw, expected = CLEANED[case]
    plain = _parse(NAME)

    paper = _parse(raw)

    assert paper.journal_name == expected
    # 名稱好不好，其他欄位一個都不變。
    assert paper.model_dump(exclude={"journal_name"}) == plain.model_dump(exclude={"journal_name"})


@pytest.mark.parametrize("options", [{"primary": False}, {"source": False}])
def test_a_paper_without_a_primary_source_has_no_name(options: dict[str, bool]) -> None:
    assert _parse(NAME, **options).journal_name is None


def test_a_source_without_the_field_has_no_name() -> None:
    work = demo_work(1, issn_l=ISSN)
    del work["primary_location"]["source"]["display_name"]

    paper = parse_openalex_work(json.dumps(work).encode("ascii"), fetched_at=FETCHED_AT)

    assert paper.journal_name is None


def test_only_the_primary_location_is_read() -> None:
    # `best_oa_location` 的來源叫「Repo」：主要那一份沒有名稱時不拿別份的來頂。
    assert _parse(None, best_oa_license="cc-by").journal_name is None


def test_the_limit_is_the_same_as_the_manual_venue() -> None:
    assert MAX_JOURNAL_NAME_LENGTH == MAX_MANUAL_VENUE_LENGTH == 300


# 刻意多給會被清掉的字元。代理字元（`st.text` 預設不產生）另開一種字串：有一個就整個當作沒有名稱，
# 混在一起會讓大部分的例子都是 None、什麼都沒驗到。
_CLEANABLE = "\x00\n\x80\x9b\u061c\u200b\u200d\u200e\u202e\u2066\u2028\u3164 \u0301e"
_RAW = st.one_of(
    st.text(
        alphabet=st.one_of(st.characters(codec="utf-8"), st.sampled_from(_CLEANABLE)),
        max_size=330,
    ),
    st.text(alphabet=st.characters(exclude_categories=()), max_size=20),
)


@given(raw=_RAW)
def test_property_a_cleaned_name_can_always_be_stored_and_stays_the_same(raw: str) -> None:
    cleaned = clean_journal_name(raw)

    if cleaned is None:
        return
    assert 1 <= len(cleaned) <= 300
    assert cleaned == cleaned.strip()
    cleaned.encode("utf-8")
    # 看 Unicode 類別，不列字元：控制、代理、行與段分隔，以及零寬連接以外的格式字元一個都不留。
    categories = {unicodedata.category(char) for char in cleaned if char != "\u200d"}
    assert categories.isdisjoint({"Cc", "Cs", "Zl", "Zp", "Cf"})
    assert any(category[0] in "LN" for category in categories)
    assert clean_journal_name(cleaned) == cleaned


def test_the_name_is_not_in_the_source_hash() -> None:
    named, renamed, unnamed = _parse(NAME), _parse("Another Journal"), _parse(None)

    assert len({named.journal_name, renamed.journal_name, unnamed.journal_name}) == 3
    assert named.source_hash == renamed.source_hash == unnamed.source_hash


def test_staged_json_keeps_the_name_and_old_staged_rows_still_load() -> None:
    paper = _parse(NAME)
    dumped = paper.model_dump(mode="json")
    # 換版前抓好、還沒套用的暫存列沒有這一欄。
    old = {key: value for key, value in dumped.items() if key != "journal_name"}

    assert ParsedPaper.model_validate_json(paper.model_dump_json()) == paper
    assert ParsedPaper.model_validate(old).journal_name is None


def test_crossref_never_brings_a_name() -> None:
    message = {
        "DOI": "10.9999/cr",
        "title": ["A Made Up Crossref Study"],
        "container-title": [NAME],
        "short-container-title": ["JMUS"],
    }
    body = {"status": "ok", "message-type": "work", "message": message}

    paper = parse_crossref_work(
        json.dumps(body).encode(),
        doi="10.9999/cr",
        fetched_at=FETCHED_AT,
        journal_issn_ls=frozenset(),
    )

    assert paper is not None
    assert paper.journal_name is None


# --- 回應 ----------------------------------------------------------------------------------------


def _response(venue_name: str | None, journal: str | None) -> LibraryItemResponse:
    entry = LibraryEntry(
        item=LibraryItem(
            id=ENTRY.item.id,
            owner_id=ENTRY.item.owner_id,
            paper_id=ENTRY.item.paper_id,
            added_via=AddedVia.UPLOAD,
            added_at=ENTRY.item.added_at,
        ),
        paper=ENTRY.paper,
        venue_name=venue_name,
    )
    return library_item_response(entry, lambda _issn_l: journal)


def test_the_venue_is_only_given_when_the_journal_has_no_key() -> None:
    assert _response(NAME, None).venue_name == NAME
    assert _response(None, None).venue_name is None
    tracked = _response(NAME, "misq")
    assert (tracked.paper.journal, tracked.venue_name) == ("misq", None)


def test_the_venue_is_optional_in_the_member_schema_and_outside_the_shared_row() -> None:
    schema = LibraryItemResponse.model_json_schema()

    assert "venue_name" in schema["properties"]
    assert "venue_name" not in schema["required"]
    assert "venue_name" not in schema["$defs"]["PaperRow"]["properties"]


def _property_names(schema: Any) -> set[str]:
    if isinstance(schema, list):
        return set().union(*map(_property_names, schema))
    if not isinstance(schema, dict):
        return set()
    names = set(schema["properties"]) if isinstance(schema.get("properties"), dict) else set()
    return names.union(*map(_property_names, schema.values()))


def test_the_demo_site_schemas_have_neither_field() -> None:
    names = _property_names(build_demo_openapi())

    assert "journal_issn_l" in names  # 走訪真的看得到欄位名稱
    assert names.isdisjoint({"journal_name", "venue_name", "manual_venue"})
