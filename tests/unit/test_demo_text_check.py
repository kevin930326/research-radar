"""示範站自我檢查的全文比對（Story 13.1、ADR-0061）：純函式的部分。資料全部是自己編的。

對真的資料庫、整個匯出流程的測試在 `tests/integration/test_demo_export_home.py`。
"""

import json
import uuid
from dataclasses import astuple
from pathlib import Path
from urllib.parse import quote, unquote

import pytest
from hypothesis import assume, given
from hypothesis import strategies as st

from radar.domain import demo_text_check
from radar.domain.contracts import doi_url
from radar.domain.demo_text_check import (
    MIN_COMPARED_CHARS,
    WithheldKind,
    WithheldText,
    WithheldTextIndex,
    check_withheld_text,
    comparable_text,
)
from radar.domain.fingerprints import demo_text_sha256
from radar.domain.identifiers import normalize_doi

ROOT = Path(__file__).resolve().parents[2]
PREVIEW = ROOT / "web" / "e2e" / "fixtures" / "demo-preview"
INDEX = "2-1/papers-index.json"
SHARD = "2-1/papers/000.json"

PAPER = uuid.UUID(int=1)
OTHER = uuid.UUID(int=2)
SECRET = 'A "made up" abstract\nabout imaginary   widgets: 40% of them\tfail in 2025.'


def _index(*items: WithheldText) -> WithheldTextIndex:
    withheld = WithheldTextIndex()
    withheld.add_abstracts(items)
    return withheld


def _papers_in(withheld: WithheldTextIndex, value: object) -> set[uuid.UUID]:
    """`value` 裡找到的是哪幾篇的文字。"""
    return {paper_id for paper_id, _ in withheld.found_in(value)}


def _file(value: object, *, ascii_only: bool = False) -> bytes:
    return json.dumps(value, ensure_ascii=ascii_only).encode("utf-8")


@pytest.mark.parametrize(
    "content",
    [
        _file({"abstract": SECRET}),
        _file({SECRET: 1}),
        _file([[{"x": ["before", f"longer {SECRET.upper()} text"]}]]),
        _file({"url": "https://example.org/?q=" + SECRET.replace("%", "%25").replace(" ", "%20")}),
    ],
    ids=["字串值", "鍵", "陣列裡、夾在中間", "百分比編碼"],
)
def test_the_whole_text_is_found_wherever_it_is(content: bytes) -> None:
    withheld = _index(WithheldText(PAPER, "Some title", SECRET))

    assert _papers_in(withheld, json.loads(content)) == {PAPER}


def test_a_plain_percent_sign_is_not_read_twice(monkeypatch: pytest.MonkeyPatch) -> None:
    # 摘要常有「25%」：還原百分比編碼之後沒有變的，不再掃第二次。
    read: list[str] = []

    def spy(text: str) -> str:
        read.append(text)
        return comparable_text(text)

    monkeypatch.setattr(demo_text_check, "comparable_text", spy)
    _index().found_in(["about 25% of them", "a%20b"])

    assert read == ["about 25% of them", "a%20b", "a b"]


def test_only_the_whole_text_counts() -> None:
    withheld = _index(WithheldText(PAPER, "Some title", SECRET))

    # 開頭一樣、後面不同（長度一樣）；被截斷；正規化後差一個字：都不算（已知限制）。
    assert _papers_in(withheld, SECRET[:-1] + "!") == set()
    assert _papers_in(withheld, SECRET[:-1]) == set()
    assert _papers_in(withheld, SECRET.replace("widgets", "gadgets")) == set()
    assert _papers_in(withheld, "") == set()


def test_texts_with_the_same_beginning_are_told_apart() -> None:
    longer = SECRET + " And one more made up sentence."
    withheld = _index(WithheldText(PAPER, "t", SECRET), WithheldText(OTHER, "t", longer))

    assert _papers_in(withheld, SECRET) == {PAPER}
    assert _papers_in(withheld, longer) == {PAPER, OTHER}


def test_the_same_text_names_every_paper_that_has_it() -> None:
    # 兩篇存著一模一樣的文字：兩篇都要報；開頭與長度一樣、內容不同的第三篇不報。
    similar = SECRET[:-2] + "6."
    third = uuid.UUID(int=3)
    withheld = _index(
        WithheldText(PAPER, "t", SECRET),
        WithheldText(OTHER, "t", SECRET.upper()),
        WithheldText(third, "t", similar),
    )

    assert _papers_in(withheld, SECRET) == {PAPER, OTHER}
    assert _papers_in(withheld, similar) == {third}


def test_short_texts_and_the_paper_s_own_title_are_skipped() -> None:
    assert MIN_COMPARED_CHARS == 40  # ADR-0061 寫的門檻：要改就兩邊一起改
    title = "A made up title that is clearly longer than the forty character limit"
    exactly = "x" * MIN_COMPARED_CHARS
    withheld = _index(
        WithheldText(uuid.UUID(int=1), title, "x" * (MIN_COMPARED_CHARS - 1)),
        WithheldText(uuid.UUID(int=2), title, exactly),
        WithheldText(uuid.UUID(int=3), title, title.upper()),
        WithheldText(uuid.UUID(int=4), title, title.removeprefix("A made up ")),
        WithheldText(uuid.UUID(int=5), title, f"{title}. And then some more text."),
        WithheldText(uuid.UUID(int=6), "Another title", title),
    )

    # 太短 1 篇、等於標題或被標題包含 2 篇：這三篇一筆都沒比。剛好 40 個字的、比標題長的、和別篇
    # 標題一樣的都照比。
    assert (withheld.coverage.papers, withheld.coverage.papers_not_compared) == (6, 3)
    assert _papers_in(withheld, exactly) == {uuid.UUID(int=2)}
    assert _papers_in(withheld, f"{title}. And then some more text.") == {
        uuid.UUID(int=5),
        uuid.UUID(int=6),
    }


def test_a_paper_with_one_compared_abstract_counts_as_compared() -> None:
    # 一篇有兩筆摘要、一筆太短：另一筆有比，不算「一筆都沒比到」。順序反過來也一樣。
    long, short = WithheldText(PAPER, "t", SECRET), WithheldText(PAPER, "t", "No abstract.")

    for items in ((long, short), (short, long)):
        coverage = _index(*items).coverage
        assert (coverage.papers, coverage.papers_not_compared) == (1, 0)


def test_ai_texts_are_compared_but_not_counted_as_abstracts() -> None:
    withheld = WithheldTextIndex()
    withheld.add_ai_texts(
        [WithheldText(PAPER, "t", SECRET), WithheldText(OTHER, "t", "短的一欄"), _long_title_text()]
    )

    assert withheld.found_in(SECRET) == {(PAPER, WithheldKind.AI_TEXT)}
    assert _papers_in(withheld, "短的一欄") == set()
    assert _papers_in(withheld, _long_title_text().text) == set()
    assert withheld.abstract_paper_ids == frozenset()
    # 讀到 3 段、比了 1 段；篇數只算摘要。
    coverage = withheld.coverage
    assert (coverage.papers, coverage.papers_not_compared) == (0, 0)
    assert (coverage.ai_texts, coverage.ai_texts_compared) == (3, 1)


def _long_title_text() -> WithheldText:
    title = "A hypothesis that happens to be the whole made up title of the paper"
    return WithheldText(OTHER, title, title)


def test_objects_never_print_the_text() -> None:
    item = WithheldText(PAPER, "Hidden title", SECRET)

    assert "Hidden" not in repr(item)
    assert "widgets" not in repr(item)
    assert "widgets" not in repr(_index(item))
    assert "widgets" not in repr(vars(_index(item))["_by_prefix"].values())


# 夾帶的文字：任何字（含組合字元、各種空白），正規化後夠長；放在任何字串的中間都要找得到。
_ANY_CHARACTER = st.characters(codec="utf-8")
_PADDING = st.text(alphabet=_ANY_CHARACTER, max_size=20)


@given(
    text=st.text(alphabet=_ANY_CHARACTER, min_size=30, max_size=120),
    before=_PADDING,
    after=_PADDING,
)
def test_any_long_text_between_spaces_is_found(text: str, before: str, after: str) -> None:
    if len(comparable_text(text)) < MIN_COMPARED_CHARS:
        text += " made up padding so that it is long enough"
    withheld = _index(WithheldText(PAPER, "", text))
    assert withheld.coverage.papers_not_compared == 0

    # 前後用空白隔開：緊貼著的組合字元會和頭尾的字合成另一個字，那是不同的文字。
    assert _papers_in(withheld, {"x": f"{before} {text} {after}"}) == {PAPER}


# --- 摘要整段就是自己的 DOI ------------------------------------------------------------------

# 編的 DOI：光是 DOI 本身就超過 40 個字；括號與分號在連結裡會被編碼，兩種寫法才不一樣。
DOI = "10.5555/made-up.widgets.2026(01)0001;long-enough-to-compare"
OTHER_DOI = "10.5555/made-up.widgets.2026(01)0002;long-enough-to-compare"
SHORT_DOI = "10.5555/w.1"


def _doi_texts(doi: str) -> list[str]:
    """規則允許的每一種寫法。測試自己列一次，不拿程式的那一份來檢查它自己。"""
    encoded = quote(doi, safe="/")
    return [
        doi,
        f"doi:{doi}",
        f"https://doi.org/{doi}",
        f"http://doi.org/{doi}",
        f"https://dx.doi.org/{doi}",
        f"http://dx.doi.org/{doi}",
        f"https://doi.org/{encoded}",
        f"http://doi.org/{encoded}",
        f"https://dx.doi.org/{encoded}",
        f"http://dx.doi.org/{encoded}",
    ]


def _is_compared(text: str, *dois: str) -> bool:
    """這一篇的摘要是 `text`、記著 `dois`：有沒有比。有比的要真的找得到，沒比的要真的找不到。"""
    withheld = _index(WithheldText(PAPER, "Some title", text, dois))
    coverage = withheld.coverage
    assert coverage.papers == 1  # 不管有沒有比，都算讀到了
    compared = coverage.papers_not_compared == 0
    assert _papers_in(withheld, {"x": f"before {text} after"}) == ({PAPER} if compared else set())
    return compared


@pytest.mark.parametrize("text", _doi_texts(DOI))
def test_an_abstract_that_is_only_the_paper_s_own_doi_is_skipped(text: str) -> None:
    assert len(text) >= MIN_COMPARED_CHARS

    assert not _is_compared(text, DOI)
    assert not _is_compared(text, OTHER_DOI, DOI)  # 一篇有好幾個 DOI：任何一個都算
    assert _is_compared(text)  # 這一篇沒有記任何 DOI：照比


@pytest.mark.parametrize(
    "text",
    [
        f"HTTPS://DOI.ORG/{DOI.upper()}",
        "".join(chr(ord(char) + 0xFEE0) for char in f"https://doi.org/{DOI}"),
        f"\n  https://doi.org/{DOI} \t\n",
        f"DOI:{DOI}",
    ],
    ids=["大寫", "全形", "頭尾的空白", "大寫的 DOI:"],
)
def test_the_own_doi_is_recognised_however_it_is_typed(text: str) -> None:
    assert not _is_compared(text, DOI)


@pytest.mark.parametrize(
    "text",
    [
        f"https://doi.org/{OTHER_DOI}",
        f"xhttps://doi.org/{DOI}",
        f"See https://doi.org/{DOI}",
        f"https://doi.org/{DOI}x",
        f"https://doi.org/{DOI}.",
        f"https://doi.org/{DOI} A made up sentence.",
        f"https://doi.org/{DOI}?a-made-up-sentence",
        f"https://doi.org/{DOI}#a-made-up-sentence",
        f"https://doi.org/{quote(DOI, safe='/')}?a-made-up-sentence",
        f"https://doi.org/{DOI} https://doi.org/{DOI}",
        f"https://doi.org/{DOI[:-1]}",
        f"https://example.org/{DOI}",
        f"https://www.doi.org/{DOI}",
        f"doi.org/{DOI}",
        f"doi: {DOI}",
        f"https://doi.org/{quote(DOI, safe='/(')}",
        f"https://doi.org/{quote(quote(DOI, safe='/'), safe='/')}",
    ],
    ids=[
        "別篇的 DOI",
        "前面多一個字",
        "前面多一個詞",
        "後面多一個字",
        "後面多一個句點",
        "後面多一句",
        "後面接 ?",
        "後面接 #",
        "編碼後的寫法後面接 ?",
        "寫了兩次",
        "少一個字",
        "別的網站",
        "沒列的寫法：www.",
        "沒列的寫法：沒有 https://",
        "沒列的寫法：doi: 後面有空格",
        "沒列的寫法：只編碼一部分",
        "沒列的寫法：編碼兩次",
    ],
)
def test_anything_more_than_the_own_doi_is_still_compared(text: str) -> None:
    assert _is_compared(text, DOI)


@pytest.mark.parametrize("text", _doi_texts(DOI))
def test_an_ai_text_that_is_the_own_doi_is_still_compared(text: str) -> None:
    # 這條規則只給摘要：AI 產出的文字就算帶著 DOI 也照比。
    withheld = WithheldTextIndex()
    withheld.add_ai_texts([WithheldText(PAPER, "Some title", text, (DOI,))])

    assert (withheld.coverage.ai_texts, withheld.coverage.ai_texts_compared) == (1, 1)
    assert withheld.found_in(text) == {(PAPER, WithheldKind.AI_TEXT)}


@pytest.mark.parametrize("backwards", [False, True])
def test_each_paper_is_only_excused_for_its_own_doi(backwards: bool) -> None:
    # 同一份指紋裡有好幾篇：甲的一筆摘要是自己的 DOI（不比）、另一筆是真的摘要；乙的摘要是甲的 DOI。
    # 後面兩筆都照比，不能因為甲的 DOI 記過就跟著放過，加進來的順序也沒有影響。
    url = f"https://doi.org/{DOI}"
    items = [
        WithheldText(PAPER, "t", url, (DOI,)),
        WithheldText(PAPER, "t", SECRET, (DOI,)),
        WithheldText(OTHER, "t", url, (OTHER_DOI,)),
    ]
    withheld = _index(*(reversed(items) if backwards else items))

    assert _papers_in(withheld, SECRET) == {PAPER}
    assert _papers_in(withheld, url) == {OTHER}
    assert (withheld.coverage.papers, withheld.coverage.papers_not_compared) == (2, 0)


def test_a_doi_with_url_characters_in_it() -> None:
    # DOI 自己就有 ?、#、%：自己的 DOI 照樣不比，後面多了別的字照樣比。
    odd = "10.5555/made-up-and-long-enough?draft#2-of-100%"
    for text in _doi_texts(odd):
        assert not _is_compared(text, odd)
        assert _is_compared(f"{text}x", odd)
    # 只有一種重疊：沒編碼的寫法後面接「25」，剛好就是編碼後的寫法，每個字還是從 DOI 來的。「㉕」
    # 整理後就是「25」，和全文比對的其他地方一樣，當成同一種寫法。
    percent = "10.5555/made-up-and-long-enough-to-compare%"
    assert not _is_compared(f"https://doi.org/{percent}25", percent)
    assert not _is_compared(f"https://doi.org/{percent}㉕", percent)
    assert _is_compared(f"https://doi.org/{percent}26", percent)


def test_a_short_own_doi_is_skipped_for_being_short() -> None:
    text = f"https://doi.org/{SHORT_DOI}"
    assert len(text) < MIN_COMPARED_CHARS

    assert not _is_compared(text, SHORT_DOI)
    assert not _is_compared(text)  # 沒有記 DOI 也一樣：是「太短」那一條跳過的


def test_objects_never_print_the_doi() -> None:
    assert "10.5555" not in repr(WithheldText(PAPER, "t", SECRET, (DOI,)))


def _valid_doi(suffix: str) -> str:
    """隨機的合法 DOI；`normalize_doi` 看不懂的不用。"""
    try:
        return normalize_doi(f"10.5555/made-up-and-long-enough-to-be-compared.{suffix}")
    except ValueError:
        assume(False)
        raise


_NOT_BLANK = st.characters(codec="utf-8", exclude_categories=("Z", "C"))
_DOIS = st.text(alphabet=_NOT_BLANK, max_size=30).map(_valid_doi)


@given(doi=_DOIS)
def test_every_way_to_write_any_own_doi_is_skipped(doi: str) -> None:
    for text in _doi_texts(doi):
        assert not _is_compared(text, doi)


@given(doi=_DOIS, form=st.integers(0, 9), extra=st.text(_ANY_CHARACTER, min_size=1, max_size=20))
def test_any_own_doi_with_something_after_it_is_compared(doi: str, form: int, extra: str) -> None:
    assume(comparable_text(extra))  # 全是空白的不算多了字
    # DOI 自己有百分比符號時，後面接「25」剛好會是編碼後的寫法，那是允許的。
    assume("%" not in comparable_text(doi))

    assert _is_compared(_doi_texts(doi)[form] + extra, doi)


@given(doi=_DOIS, form=st.integers(0, 9), extra=_NOT_BLANK)
def test_any_own_doi_with_a_character_before_it_is_compared(
    doi: str, form: int, extra: str
) -> None:
    assert _is_compared(extra + _doi_texts(doi)[form], doi)


# --- 不公開的文字有百分比編碼 ----------------------------------------------------------------

PLAIN = "A made up abstract (about imaginary widgets) that is long enough"
ENCODED = "A%20made up abstract %28about imaginary widgets%29 that is long enough"
KINDS = [WithheldKind.ABSTRACT, WithheldKind.AI_TEXT]


def _index_of(kind: WithheldKind, *items: WithheldText) -> WithheldTextIndex:
    withheld = WithheldTextIndex()
    add = withheld.add_abstracts if kind is WithheldKind.ABSTRACT else withheld.add_ai_texts
    add(items)
    return withheld


@pytest.mark.parametrize("kind", KINDS)
@pytest.mark.parametrize("written", [PLAIN, ENCODED], ids=["還原後", "原樣"])
def test_an_encoded_text_is_found_in_both_ways_of_writing(kind: WithheldKind, written: str) -> None:
    withheld = _index_of(kind, WithheldText(PAPER, "Some title", ENCODED))

    assert withheld.found_in({"x": f"before {written} after"}) == {(PAPER, kind)}
    assert withheld.found_in({"x": f"before {written[:-1]} after"}) == set()


@pytest.mark.parametrize(
    ("text", "times"),
    [
        (PLAIN, 1),
        (f"{PLAIN}, 25% of them", 1),
        (f"{PLAIN}, 100%zz", 1),
        (ENCODED, 2),
        (quote("(a) (b) (c) (d) (e) (f) (g)"), 1),
    ],
    ids=["沒有百分比符號", "25%", "不是編碼", "有編碼", "還原後太短"],
)
@pytest.mark.parametrize("kind", KINDS)
def test_a_second_way_of_writing_is_recorded_only_when_it_counts(
    monkeypatch: pytest.MonkeyPatch, kind: WithheldKind, text: str, times: int
) -> None:
    hashed: list[str] = []

    def spy(value: str) -> bytes:
        hashed.append(value)
        return demo_text_sha256(value)

    monkeypatch.setattr(demo_text_check, "demo_text_sha256", spy)
    _index_of(kind, WithheldText(PAPER, "Some title", text))

    assert len(hashed) == times


@pytest.mark.parametrize("kind", KINDS)
def test_a_decoded_text_that_is_too_short_is_not_compared(kind: WithheldKind) -> None:
    plain = "(a) (b) (c) (d) (e) (f) (g)"
    encoded = quote(plain)
    assert len(plain) < MIN_COMPARED_CHARS <= len(encoded)
    withheld = _index_of(kind, WithheldText(PAPER, "Some title", encoded))

    assert withheld.found_in(f"before {encoded} after") == {(PAPER, kind)}
    assert withheld.found_in(f"before {plain} after") == set()
    # 剛好 40 個字就比。
    exactly = "(" + "x" * (MIN_COMPARED_CHARS - 1)
    longer = _index_of(kind, WithheldText(PAPER, "Some title", quote(exactly)))
    assert longer.found_in(exactly) == {(PAPER, kind)}


@pytest.mark.parametrize("kind", KINDS)
def test_a_decoded_text_that_is_the_title_is_not_compared(kind: WithheldKind) -> None:
    title = "A made up title (that is clearly) longer than the forty character limit"
    for part in (title, title.upper(), title.removeprefix("A made up ")):
        withheld = _index_of(kind, WithheldText(PAPER, title, quote(part)))
        assert withheld.found_in(quote(part)) == {(PAPER, kind)}
        assert withheld.found_in(title) == set()
    # 比標題多了字：還原後的照比。
    longer = f"{title}. More text."
    withheld = _index_of(kind, WithheldText(PAPER, title, quote(longer)))
    assert withheld.found_in(longer) == {(PAPER, kind)}


# 摘要欄是自己的 DOI 連結，但寫法不在允許的清單裡；還原一次剛好就是公開的連結。
_ENCODED_OWN_DOI = [
    f"https://doi.org/{quote(quote(DOI, safe='/'), safe='/')}",
    f"https://doi.org/{quote(DOI, safe='/(')}",
]


@pytest.mark.parametrize("text", _ENCODED_OWN_DOI, ids=["編碼兩次", "只編碼一部分"])
def test_an_encoded_own_doi_does_not_match_the_public_link(text: str) -> None:
    public = {"doi": DOI, "doi_url": doi_url(DOI), "plain": f"https://doi.org/{DOI}"}

    abstract = _index_of(WithheldKind.ABSTRACT, WithheldText(PAPER, "t", text, (DOI,)))
    assert abstract.found_in(text) == {(PAPER, WithheldKind.ABSTRACT)}
    assert abstract.found_in(public) == set()
    # 別篇的 DOI 沒有這條豁免：還原後的照比。
    other = _index_of(WithheldKind.ABSTRACT, WithheldText(PAPER, "t", text, (OTHER_DOI,)))
    assert other.found_in(public) == {(PAPER, WithheldKind.ABSTRACT)}
    # AI 產出的文字沒有這條豁免，帶著 DOI 也照比。
    ai_text = _index_of(WithheldKind.AI_TEXT, WithheldText(PAPER, "t", text, (DOI,)))
    assert ai_text.found_in(public) == {(PAPER, WithheldKind.AI_TEXT)}


def test_two_ways_of_writing_count_as_one_text() -> None:
    both = {"a": PLAIN, "b": ENCODED, "c": f"{PLAIN} {ENCODED}"}

    abstract = _index_of(WithheldKind.ABSTRACT, WithheldText(PAPER, "t", ENCODED))
    assert astuple(abstract.coverage) == (1, 0, 0, 0)
    assert abstract.found_in(both) == {(PAPER, WithheldKind.ABSTRACT)}
    ai_text = _index_of(WithheldKind.AI_TEXT, WithheldText(PAPER, "t", ENCODED))
    assert astuple(ai_text.coverage) == (0, 0, 1, 1)
    assert ai_text.found_in(both) == {(PAPER, WithheldKind.AI_TEXT)}


def test_a_text_skipped_as_written_is_not_recorded_decoded() -> None:
    # 原樣那一份不比的（自己的 DOI、標題、太短），還原後的也不記，數字也不算比過。
    title = "A made up title about 100%25 of the imaginary widgets in the world"
    for item in (
        WithheldText(PAPER, "t", doi_url(DOI), (DOI,)),
        WithheldText(PAPER, title, title),
        # 原樣 38 個字，太短；最後一個字還原、整理後會變成 18 個字，還原後反而超過 40。
        WithheldText(PAPER, "t", "a" * 29 + quote("\ufdfa")),
    ):
        withheld = _index(item)
        assert astuple(withheld.coverage) == (1, 1, 0, 0)
        assert withheld.found_in([item.text, unquote(item.text)]) == set()


@pytest.mark.parametrize("kind", KINDS)
def test_a_text_is_decoded_only_once(kind: WithheldKind) -> None:
    # 已知限制：編碼兩次的文字，輸出檔裡放完全還原的寫法就找不到。
    withheld = _index_of(kind, WithheldText(PAPER, "Some title", quote(quote(PLAIN))))

    assert withheld.found_in(quote(quote(PLAIN))) == {(PAPER, kind)}
    assert withheld.found_in(quote(PLAIN)) == {(PAPER, kind)}
    assert withheld.found_in(PLAIN) == set()


@pytest.mark.parametrize("kind", KINDS)
def test_broken_encodings_are_decoded_the_same_on_both_sides(kind: WithheldKind) -> None:
    # `%FF` 不是合法的 UTF-8：兩邊用同一種還原，都變成「\ufffd」，照樣找得到。
    text = "A made up abstract %28about%FF imaginary widgets%29 that is long enough"
    withheld = _index_of(kind, WithheldText(PAPER, "Some title", text))

    assert withheld.found_in(text.replace("%28", "(").replace("%29", ")")) == {(PAPER, kind)}
    assert withheld.found_in(unquote(text)) == {(PAPER, kind)}


@given(
    text=st.text(alphabet=_ANY_CHARACTER, min_size=30, max_size=120),
    before=_PADDING,
    after=_PADDING,
    kind=st.sampled_from(KINDS),
)
def test_any_encoded_text_is_found_when_written_plainly(
    text: str, before: str, after: str, kind: WithheldKind
) -> None:
    # 兩種寫法都要夠長：有的字編碼後比較長，有的字（像 U+FDFA）整理後反而比編碼後長。
    if min(len(comparable_text(way)) for way in (text, quote(text))) < MIN_COMPARED_CHARS:
        text += " made up padding so that it is long enough"
    assume(quote(text) != text)
    withheld = _index_of(kind, WithheldText(PAPER, "", quote(text)))

    assert withheld.found_in({"x": f"{before} {text} {after}"}) == {(PAPER, kind)}


# --- check_withheld_text --------------------------------------------------------------------


_LEAKED = "出現排除清單裡的出版社或期刊的論文"


def _files() -> dict[str, bytes]:
    return {
        path.relative_to(PREVIEW).as_posix(): path.read_bytes()
        for path in sorted(PREVIEW.rglob("*"))
        if path.is_file()
    }


def _with_abstract() -> list[uuid.UUID]:
    index = json.loads(_files()[INDEX])
    return [
        uuid.UUID(paper_id)
        for paper_id, has in zip(index["id"], index["has_abstract"], strict=True)
        if has
    ]


def test_every_file_is_searched_and_named() -> None:
    first, second = _with_abstract()[:2]
    withheld = _index(WithheldText(first, "t", SECRET), WithheldText(second, "t", "short"))
    files = _files()

    assert check_withheld_text(files, withheld, excluded_paper_ids=[first, second]) == []
    for path, content in files.items():
        reason = f"{path}：{_LEAKED} {first} 的不公開文字（摘要）"
        # 原本的內容多一個鍵；整個檔不是合法的 JSON。
        for broken in (_file({**json.loads(content), "planted": SECRET}), SECRET.encode("utf-8")):
            problems = check_withheld_text(
                {**files, path: broken}, withheld, excluded_paper_ids=[first, second]
            )
            if path == INDEX:  # 索引的形狀不對，會多報一條
                assert reason in problems
            else:
                assert problems == [reason]


def test_text_that_is_escaped_in_the_file_is_found() -> None:
    # 中文在檔案裡寫成跳脫過的樣子：比的是 JSON 解開之後的字，不是檔案裡的原樣。
    first, second = _with_abstract()[:2]
    secret = "這是一段自己編的摘要，說的是不存在的研究。" * 3
    withheld = _index(WithheldText(first, "t", secret), WithheldText(second, "t", "short"))
    files = _files()
    planted = _file({**json.loads(files[SHARD]), "planted": secret}, ascii_only=True)

    assert secret.encode("utf-8") not in planted
    assert check_withheld_text(
        {**files, SHARD: planted}, withheld, excluded_paper_ids=[first, second]
    ) == [f"{SHARD}：{_LEAKED} {first} 的不公開文字（摘要）"]


def test_the_reason_says_which_kind_and_in_which_paper() -> None:
    # 分片檔一個有 200 篇：原因要說在哪一篇裡找到，也要分得出是摘要還是 AI 產出的文字。
    first, second = _with_abstract()[:2]
    withheld = _index(WithheldText(first, "t", SECRET), WithheldText(second, "t", "short"))
    ai_text = "A made up definition of an imaginary construct that is long enough."
    withheld.add_ai_texts([WithheldText(second, "t", ai_text)])
    shard = json.loads(_files()[SHARD])
    papers = shard["papers"]
    hosts = [paper["biblio"]["biblio"]["id"] for paper in papers]
    papers[3]["made_up"] = SECRET
    papers[5]["made_up"] = [f"before {SECRET} after"]
    papers[7]["made_up"] = ai_text

    def check() -> list[str]:
        files = {**_files(), SHARD: _file(shard)}
        return check_withheld_text(files, withheld, excluded_paper_ids=[first, second])

    abstract_reason = (
        f"{SHARD}：{_LEAKED} {first} 的不公開文字（摘要，在論文 {hosts[3]} 等 2 篇裡找到）"
    )
    ai_reason = (
        f"{SHARD}：{_LEAKED} {second} 的不公開文字（AI 產出的文字，在論文 {hosts[7]} 裡找到）"
    )
    assert sorted(check()) == sorted([abstract_reason, ai_reason])
    # 識別碼看不懂時只寫第幾列，不回顯檔裡的值。
    papers[7]["biblio"]["biblio"]["id"] = "not-an-id"
    assert "在第 7 列（ID 看不懂）的論文 裡找到" in "".join(check())
    assert "not-an-id" not in "".join(check())


def test_an_abstract_that_was_not_read_fails() -> None:
    first, second = _with_abstract()[:2]
    # 一篇讀到了、一篇沒讀到；太短沒比的也算讀到。
    withheld = _index(WithheldText(first, "t", "short"))

    assert check_withheld_text(_files(), withheld, excluded_paper_ids=[first, second]) == [
        f"{INDEX}：排除清單裡的出版社或期刊有 2 篇有摘要，其中 1 篇的摘要沒有讀到，全文比對不完整"
    ]
    assert check_withheld_text(_files(), withheld, excluded_paper_ids=[first]) == []


def test_an_own_doi_abstract_counts_as_read() -> None:
    # 唯一的摘要就是自己的 DOI：沒有比，但讀到了，不會被當成「摘要沒有讀到」；檔裡有同一個連結
    # 也通過。
    first = _with_abstract()[0]
    url = f"https://doi.org/{DOI}"
    withheld = _index(WithheldText(first, "t", url, (DOI,)))
    files = _files()
    files[SHARD] = _file({**json.loads(files[SHARD]), "planted": url})

    assert check_withheld_text(files, withheld, excluded_paper_ids=[first]) == []


def test_only_excluded_papers_with_an_abstract_must_be_read() -> None:
    index = json.loads(_files()[INDEX])
    without = [
        uuid.UUID(paper_id)
        for paper_id, has in zip(index["id"], index["has_abstract"], strict=True)
        if not has
    ]
    assert without

    # 排除清單的論文全部都沒有摘要：讀到 0 篇是正常的。
    assert check_withheld_text(_files(), _index(), excluded_paper_ids=without) == []


def test_a_missing_or_broken_index_cannot_confirm_the_reading() -> None:
    files = _files()
    missing = {path: content for path, content in files.items() if path != INDEX}

    assert check_withheld_text(missing, _index(), excluded_paper_ids=[]) == [
        "papers-index.json：沒有這個檔，無法確認該比對的摘要都讀到了"
    ]
    assert check_withheld_text({**files, INDEX: b"{}"}, _index(), excluded_paper_ids=[]) == [
        f"{INDEX}：形狀不對，無法確認該比對的摘要都讀到了"
    ]


def test_the_digest_only_takes_text() -> None:
    assert len(demo_text_sha256("x")) == 32
    demo_text_sha256("\ud800")  # 落單的代理字元不丟例外
    with pytest.raises(TypeError, match="只收 str"):
        demo_text_sha256(b"x")  # type: ignore[arg-type]
