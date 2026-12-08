"""出處驗證（`radar/domain/citations.py`，Story 5.2、FR-29、ADR-0006 第 3 點、ADR-0072）。

- 例子：`[n]` 在表裡 → 出處段；不在表裡、格式不對 → 丟掉、計數；`[sic]` 這類照一般文字；扣住上限
  12（表內編號測 12／13 字元的交界、滿 12 後接 `[`）；沒等到 `]`；換行；`[` 切在兩段之間；`[[1]]`、
  `[1][2]`、`[1, 2]`、`[01]`、`[0]`、`[-1]`、全形數字與全形括號、超長數字、兩位數編號、空編號表；
  丟掉之後前後拼成出處的寫法（`[[99]99]`，審查 C1）；防拼接的扣住只在數字期間，後面合法的出處照常
  認得（`[[99]2項發現 [1]`，審查 N2）。
- 性質（hypothesis）：任意切法（含逐字切）得到同樣的段落與計數；輸出的出處編號一定在編號表裡（編號表
  也是隨機的，含空表與兩位數）；有效的出處一定認得出來；全部片段的原文接起來＝輸入、丟掉的片段形狀
  正確（防拼接丟掉的只有數字，最多再帶一個 `]`）；把文字段接起來（跳過丟掉的段）任何地方都沒有 `[`
  接數字；丟掉一段之後接著的合法 `[n]` 不會被前面的垃圾吃掉（審查 N2）。產生器直接組有效、表外、
  未閉合、超長、丟掉之後接數字與其他字的出處片段，再混進會出事的單字。
資料全是測試自己編的。
"""

import itertools
import uuid

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from radar.domain.citations import (
    HOLD_LIMIT,
    CitationFilter,
    CitationOutput,
    CitationPiece,
    DroppedPiece,
    TextPiece,
    piece_source,
)

PAPER_1 = uuid.UUID("018f0000-0000-7000-8000-000000000001")
PAPER_2 = uuid.UUID("018f0000-0000-7000-8000-000000000002")
PAPER_3 = uuid.UUID("018f0000-0000-7000-8000-000000000003")
TABLE = {1: PAPER_1, 2: PAPER_2, 3: PAPER_3}


def run(chunks: list[str], table: dict[int, uuid.UUID] = TABLE) -> tuple[list[object], int]:
    """依序餵 `chunks` 再 `finish`；回合併過的段落（相鄰文字接起來、丟掉的不算）與計數。"""
    citations = CitationFilter(table)
    pieces: list[CitationOutput] = []
    for chunk in chunks:
        pieces.extend(citations.feed(chunk))
    pieces.extend(citations.finish())
    return _segments(pieces), citations.dropped


def _segments(pieces: list[CitationOutput]) -> list[object]:
    merged: list[object] = []
    for piece in pieces:
        if isinstance(piece, TextPiece):
            if merged and isinstance(merged[-1], str):
                merged[-1] += piece.text
            else:
                merged.append(piece.text)
        elif isinstance(piece, CitationPiece):
            merged.append((piece.number, piece.paper_id))
    return merged


def test_citation_in_the_table_becomes_a_segment() -> None:
    assert run(["信任提高忠誠度 [1]。"]) == (["信任提高忠誠度 ", (1, PAPER_1), "。"], 0)


def test_number_not_in_the_table_is_dropped_and_counted() -> None:
    # FR-29：捏造的編號不會變成出處，也不會留在文字裡。
    assert run(["說法 [7]。"]) == (["說法 。"], 1)


def test_bracket_not_followed_by_a_digit_is_plain_text() -> None:
    assert run(["原文如此 [sic] 與 [a] 和 []"]) == (["原文如此 [sic] 與 [a] 和 []"], 0)


def test_negative_number_is_plain_text() -> None:
    # `[` 後面是 `-`，不是數字：不是出處（照 ADR-0006 的定義），照一般文字送、不計數。
    assert run(["[-1]"]) == (["[-1]"], 0)


@pytest.mark.parametrize(
    "text",
    ["[01]", "[0]", "[1, 2]", "[1,2]", "[1-2]", "[1a]", "[1 ]", "[１]", "[²]", "[٣]"],
)
def test_wrong_forms_are_dropped(text: str) -> None:
    assert run([f"甲{text}乙"]) == (["甲乙"], 1)


def test_full_width_brackets_are_plain_text() -> None:
    assert run(["［1］與［１］"]) == (["［1］與［１］"], 0)


def test_opening_bracket_split_between_chunks() -> None:
    assert run(["說法 [", "2] 結束"]) == (["說法 ", (2, PAPER_2), " 結束"], 0)
    assert run(["說法 [", "sic]"]) == (["說法 [sic]"], 0)
    assert run(["說法 [1", "", "]"]) == (["說法 ", (1, PAPER_1)], 0)


def test_bracket_at_the_very_end_is_plain_text() -> None:
    assert run(["最後是 ["]) == (["最後是 ["], 0)


def test_unclosed_citation_at_the_end_is_dropped() -> None:
    # `[12` 就結束：扣住的丟掉、計數加一。
    assert run(["說法 [12"]) == (["說法 "], 1)


def test_double_brackets_keep_the_outer_ones_as_text() -> None:
    assert run(["[[1]]"]) == (["[", (1, PAPER_1), "]"], 0)


def test_adjacent_citations() -> None:
    assert run(["說法[1][2]。"]) == (["說法", (1, PAPER_1), (2, PAPER_2), "。"], 0)


def test_hold_limit_drops_what_is_held_and_continues() -> None:
    # 扣住 12 個字元（含 `[`）還沒等到 `]`：那 12 個丟掉，下一個字照一般文字。
    held = "[" + "1" * (HOLD_LIMIT - 1)
    assert run([held + "x 後面照常 [1]"]) == (["x 後面照常 ", (1, PAPER_1)], 1)


def test_very_long_number_is_dropped() -> None:
    held = "[" + "1" * (HOLD_LIMIT - 1)
    # 第 13 個字還是數字：前 12 個丟掉，其餘照一般文字（不是出處的樣子）。
    assert run([held + "23]"]) == (["23]"], 1)
    # 剛好在上限內收尾：格式對但不在表裡，丟掉。
    assert run(["[" + "9" * (HOLD_LIMIT - 1) + "]"]) == ([], 1)


def test_line_break_inside_a_citation_drops_it() -> None:
    assert run(["說法 [1\n下一段 [2]"]) == (["說法 \n下一段 ", (2, PAPER_2)], 1)
    assert run(["說法 [1\r\n下一段"]) == (["說法 \r\n下一段"], 1)


def test_bracket_inside_a_held_citation() -> None:
    # `[1[2]`：扣住到 `]` 才判斷，整段格式不對、丟掉（寧可丟掉也不放行）。
    assert run(["[1[2]"]) == ([], 1)


def test_hold_limit_is_twelve() -> None:
    assert HOLD_LIMIT == 12


def test_hold_limit_boundary_with_numbers_in_the_table() -> None:
    # `]` 不算進上限：扣著 12 個字元（`[` ＋ 11 位數）時收到 `]` 照常查表。
    longest = int("1" * (HOLD_LIMIT - 1))
    table = {longest: PAPER_1, int("1" * HOLD_LIMIT): PAPER_2}
    assert run([f"甲[{longest}]乙"], table) == (["甲", (longest, PAPER_1), "乙"], 0)
    # 12 位數：扣到第 13 個字（第 12 位數）就超過，丟掉，即使編號在表裡。
    assert run([f"甲[{'1' * HOLD_LIMIT}]乙"], table) == (["甲1]乙"], 1)


def test_two_digit_numbers_and_an_empty_table() -> None:
    table = {12: PAPER_1, 30: PAPER_2}
    assert run(["說法 [12]、[30]、[3]。"], table) == (
        ["說法 ", (12, PAPER_1), "、", (30, PAPER_2), "、。"],
        1,
    )
    assert run(["說法 [1]、[12]。"], {}) == (["說法 、。"], 2)


def test_bracket_right_after_a_full_hold() -> None:
    # 扣滿 12 個字元後接 `[`：扣著的丟掉，那個 `[` 重新開始扣，後面的 `[1]` 照常是出處。
    held = "[" + "9" * (HOLD_LIMIT - 1)
    assert run([held + "[1] 後"]) == ([(1, PAPER_1), " 後"], 1)


@pytest.mark.parametrize(
    ("chunks", "expected"),
    [
        # 外層 `[` 當文字送、內層 `[99]` 丟掉；後面的 `99]` 接在已送出的 `[` 後面，也丟掉
        # （審查 C1）。
        (["[[99]99] 有效 [1]"], (["[ 有效 ", (1, PAPER_1)], 2)),
        (["[", "[99", "]9", "9] 有效 [1]"], (["[ 有效 ", (1, PAPER_1)], 2)),
        # 後面又是表內的編號也一樣丟（它不是模型寫的 `[n]`）。
        (["[[99]1]"], (["["], 2)),
        # 一直接下去也一樣；扣住上限照舊（上限算進已送出的 `[`）。
        (["[[99]99]99]"], (["["], 3)),
        (["[[" + "9" * HOLD_LIMIT + "]"], (["["], 2)),
        # 沒等到 `]`、換行：照舊丟掉，換行照常送。
        (["[[99]9"], (["["], 2)),
        (["[[99]9\n下一行"], (["[\n下一行"], 2)),
        # 丟掉之後接的不是數字：照一般文字。
        (["[[99]] 與 [[99]x"], (["[] 與 [x"], 2)),
        # 出處段把文字隔開：`[[1]]` 的行為不變，出處後面的數字照一般文字。
        (["[[1]]"], (["[", (1, PAPER_1), "]"], 0)),
        (["[[1][99]9]"], (["[", (1, PAPER_1), "9]"], 1)),
        # 防拼接的扣住只在數字期間（審查 N2）：遇到不是數字也不是 `]` 的字，只丟掉扣住的數字，
        # 這個字照一般文字；後面合法的 `[1]` 照常是出處。
        (["[[99]2項發現 [1]"], (["[項發現 ", (1, PAPER_1)], 2)),
        (list("[[99]2項發現 [1]"), (["[項發現 ", (1, PAPER_1)], 2)),
        (["[[99]2", "項發現 [", "1]"], (["[項發現 ", (1, PAPER_1)], 2)),
        # 接著的字是 `[`：扣住的數字丟掉，那個 `[` 重新開始扣。
        (["[[99]2[1]"], (["[", (1, PAPER_1)], 2)),
        (["[[99]23[1] 後"], (["[", (1, PAPER_1), " 後"], 2)),
        # 超過上限之後接一般文字：照舊丟掉（上限算進已送出的 `[`），文字照常。
        (["[[99]" + "9" * HOLD_LIMIT + "項 [2]"], (["[項 ", (2, PAPER_2)], 3)),
    ],
)
def test_text_around_a_dropped_citation_never_forms_one(
    chunks: list[str], expected: tuple[list[object], int]
) -> None:
    assert run(chunks) == expected


def test_feed_after_finish_and_bad_input() -> None:
    citations = CitationFilter(TABLE)
    citations.finish()
    assert citations.finish() == []
    with pytest.raises(ValueError, match="已經結束"):
        citations.feed("x")
    with pytest.raises(TypeError):
        CitationFilter(TABLE).feed(b"[1]")  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="編號"):
        CitationFilter({0: PAPER_1})
    with pytest.raises(TypeError):
        CitationFilter({1: "not-a-uuid"})  # type: ignore[dict-item]


def test_pieces_do_not_show_their_text_in_repr() -> None:
    assert "秘密" not in repr(TextPiece("秘密")) + repr(DroppedPiece("[秘密"))


# --- 性質 ------------------------------------------------------------------------------------

# 偏向會出事的單字：方括號（含全形）、數字（含全形與上標）、換行（`\n`、`\r`）、逗號、負號、
# 一般文字。
_CHARS = st.sampled_from(
    [
        "[",
        "]",
        "0",
        "1",
        "2",
        "3",
        "7",
        "9",
        "１",
        "²",
        "\n",
        "\r",
        ",",
        "-",
        "［",
        "］",
        "a",
        "文",
        " ",
    ]
)
_NUMBERS = st.integers(1, 40)
_TABLES = st.dictionaries(_NUMBERS, st.sampled_from([PAPER_1, PAPER_2, PAPER_3]), max_size=8)


@st.composite
def _fragment(draw: st.DrawFn, table: dict[int, uuid.UUID]) -> str:
    kind = draw(
        st.sampled_from(
            ["valid", "outside", "unclosed", "overlong", "chars", "nested", "nested_then"]
        )
    )
    if kind == "valid" and table:
        return f"[{draw(st.sampled_from(sorted(table)))}]"
    if kind == "outside":
        return f"[{draw(st.integers(0, 999).filter(lambda n: n not in table))}]"
    if kind == "unclosed":
        return f"[{draw(_NUMBERS)}"
    if kind == "overlong":
        return (
            "["
            + "1" * draw(st.integers(HOLD_LIMIT - 2, HOLD_LIMIT + 3))
            + draw(st.sampled_from(["]", "", "x"]))
        )
    if kind == "nested":
        return f"[[{draw(st.integers(0, 99))}]{draw(st.integers(0, 99))}]"
    if kind == "nested_then":
        # 丟掉一段之後接數字、再接別的字（審查 N2）。
        digits = "".join(draw(st.lists(st.sampled_from("0129"), max_size=HOLD_LIMIT + 2)))
        return f"[[{draw(st.integers(0, 99))}]{digits}{draw(_CHARS)}"
    return "".join(draw(st.lists(_CHARS, max_size=6)))


@st.composite
def _case(draw: st.DrawFn) -> tuple[dict[int, uuid.UUID], str, list[str]]:
    """（編號表, 輸出, 切成的段）。輸出由出處形狀的片段與會出事的單字組成；切法隨機，有時逐字切。"""
    table = draw(_TABLES)
    text = "".join(draw(st.lists(_fragment(table), max_size=12)))
    if draw(st.booleans()):
        chunks = list(text)
    else:
        cuts = sorted(draw(st.sets(st.integers(0, len(text)), max_size=len(text) + 1)))
        bounds = [0, *cuts, len(text)]
        chunks = [text[a:b] for a, b in itertools.pairwise(bounds)]
    return table, text, chunks


def _pieces(chunks: list[str], table: dict[int, uuid.UUID]) -> tuple[list[CitationOutput], int]:
    citations = CitationFilter(table)
    pieces: list[CitationOutput] = []
    for chunk in chunks:
        pieces.extend(citations.feed(chunk))
    pieces.extend(citations.finish())
    return pieces, citations.dropped


@settings(max_examples=600, deadline=None)
@given(case=_case())
def test_any_chunking_gives_the_same_segments_and_count(
    case: tuple[dict[int, uuid.UUID], str, list[str]],
) -> None:
    table, text, chunks = case
    assert run(chunks, table) == run([text], table)


@settings(max_examples=600, deadline=None)
@given(case=_case())
def test_output_citations_are_always_in_the_table(
    case: tuple[dict[int, uuid.UUID], str, list[str]],
) -> None:
    table, _, chunks = case
    pieces, dropped = _pieces(chunks, table)
    for piece in pieces:
        if isinstance(piece, CitationPiece):
            assert table[piece.number] == piece.paper_id
    assert dropped == sum(isinstance(piece, DroppedPiece) for piece in pieces)


@settings(max_examples=300, deadline=None)
@given(table=_TABLES.filter(bool), data=st.data())
def test_valid_citations_are_recognised(table: dict[int, uuid.UUID], data: st.DataObject) -> None:
    # 有效的 `[n]`（前後是一般文字）一定變成出處：「全部丟掉」不會通過這一條。
    numbers = data.draw(st.lists(st.sampled_from(sorted(table)), min_size=1, max_size=6))
    text = "說法 " + " 與 ".join(f"[{number}]" for number in numbers) + "。"
    chunks = list(text) if data.draw(st.booleans()) else [text]
    pieces, dropped = _pieces(chunks, table)
    assert [piece.number for piece in pieces if isinstance(piece, CitationPiece)] == numbers
    assert dropped == 0


@settings(max_examples=600, deadline=None)
@given(case=_case())
def test_pieces_cover_the_input_and_dropped_text_never_leaks(
    case: tuple[dict[int, uuid.UUID], str, list[str]],
) -> None:
    table, text, chunks = case
    pieces, _ = _pieces(chunks, table)
    # 全部片段的原文依序接起來＝輸入：每個字剛好落在一個片段裡，丟掉的字不會同時在文字段裡。
    assert "".join(piece_source(piece) for piece in pieces) == text
    previous: CitationOutput | None = None
    for piece in pieces:
        if isinstance(piece, TextPiece):
            assert piece.text
        if isinstance(piece, DroppedPiece):
            source = piece.text
            if source.startswith("["):
                assert len(source) <= HOLD_LIMIT + 1
            else:
                # 接在已送出的 `[` 後面的數字（審查 C1）：前面最近的非丟掉片段是以 `[` 結尾的文字；
                # 丟掉的只有數字，最多再帶收尾的 `]`（審查 N2）。
                digits = source.removesuffix("]")
                assert digits
                assert all(char.isdigit() for char in digits), source
                assert len(source) <= HOLD_LIMIT
                assert isinstance(previous, TextPiece)
                assert previous.text.endswith("[")
        else:
            previous = piece


@settings(max_examples=600, deadline=None)
@given(case=_case())
def test_text_segments_never_contain_a_citation_shape(
    case: tuple[dict[int, uuid.UUID], str, list[str]],
) -> None:
    # 文字段（跳過丟掉的段接起來；出處段把文字隔開）裡不會留下像出處的 `[數字`：要嘛驗證成出處，
    # 要嘛丟掉（審查 C1、A9）。
    table, _, chunks = case
    segments, _ = run(chunks, table)
    for segment in segments:
        if isinstance(segment, str):
            for index, char in enumerate(segment[:-1]):
                if char == "[":
                    assert not segment[index + 1].isdigit(), segment


_SEPARATORS = st.sampled_from(["", " ", "項", "a", ",", "-", "\n", "\r", "［", "]"])
_PLAIN = st.text(alphabet="說法 文a,-", max_size=4)


@settings(max_examples=600, deadline=None)
@given(table=_TABLES.filter(bool), data=st.data())
def test_a_valid_citation_after_dropped_junk_is_still_recognised(
    table: dict[int, uuid.UUID], data: st.DataObject
) -> None:
    # 審查 N2：丟掉一段（`[[表外]`）、再接一串數字與任一個不是數字的字之後，後面合法的 `[n]` 一定
    # 變成出處，不會被前面防拼接的扣住吃掉。
    numbers = data.draw(st.lists(st.sampled_from(sorted(table)), min_size=1, max_size=4))
    parts: list[str] = []
    for number in numbers:
        outside = data.draw(st.integers(0, 999).filter(lambda n: n not in table))
        digits = "".join(data.draw(st.lists(st.sampled_from("0129"), max_size=HOLD_LIMIT + 3)))
        separator = data.draw(_SEPARATORS)
        parts.append(f"[[{outside}]{digits}{separator}{data.draw(_PLAIN)}[{number}]")
    text = "".join(parts)
    chunks = list(text) if data.draw(st.booleans()) else [text]
    pieces, _ = _pieces(chunks, table)
    assert [piece.number for piece in pieces if isinstance(piece, CitationPiece)] == numbers
