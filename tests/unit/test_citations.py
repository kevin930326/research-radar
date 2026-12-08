"""出處驗證（`radar/domain/citations.py`，Story 5.2、FR-29、ADR-0006 第 3 點、ADR-0072）。

- 例子：`[n]` 在表裡 → 出處段；不在表裡、格式不對 → 丟掉、計數；`[sic]` 這類照一般文字；扣住上限
  12；沒等到 `]`；換行；`[` 切在兩段之間；`[[1]]`、`[1][2]`、`[1, 2]`、`[01]`、`[0]`、`[-1]`、全形
  數字與全形括號、超長數字。
- 性質（hypothesis）：任意切法得到同樣的段落與計數；輸出的出處編號一定在編號表裡；丟掉的字不會
  出現在任何文字段；全部片段的原文接起來＝輸入。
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

# 偏向會出事的字：方括號、數字（含全形與上標）、換行、一般文字。
_ALPHABET = st.sampled_from(
    ["[", "]", "0", "1", "2", "3", "7", "9", "１", "²", "\n", "a", "文", " "]
)
_TEXTS = st.lists(_ALPHABET, max_size=60).map("".join)


@st.composite
def _split(draw: st.DrawFn) -> tuple[str, list[str]]:
    text = draw(_TEXTS)
    cuts = sorted(draw(st.lists(st.integers(0, len(text)), max_size=8)))
    bounds = [0, *cuts, len(text)]
    return text, [text[a:b] for a, b in itertools.pairwise(bounds)]


@settings(max_examples=600, deadline=None)
@given(split=_split())
def test_any_chunking_gives_the_same_segments_and_count(split: tuple[str, list[str]]) -> None:
    text, chunks = split
    assert run(chunks) == run([text])


@settings(max_examples=600, deadline=None)
@given(split=_split())
def test_output_citations_are_always_in_the_table(split: tuple[str, list[str]]) -> None:
    _, chunks = split
    table = {1: PAPER_1, 3: PAPER_3}
    citations = CitationFilter(table)
    pieces: list[CitationOutput] = []
    for chunk in chunks:
        pieces.extend(citations.feed(chunk))
    pieces.extend(citations.finish())
    for piece in pieces:
        if isinstance(piece, CitationPiece):
            assert table[piece.number] == piece.paper_id
    assert citations.dropped == sum(isinstance(piece, DroppedPiece) for piece in pieces)


@settings(max_examples=600, deadline=None)
@given(split=_split())
def test_pieces_cover_the_input_and_dropped_text_never_leaks(split: tuple[str, list[str]]) -> None:
    text, chunks = split
    citations = CitationFilter(TABLE)
    pieces: list[CitationOutput] = []
    for chunk in chunks:
        pieces.extend(citations.feed(chunk))
    pieces.extend(citations.finish())
    # 全部片段的原文依序接起來＝輸入（沒有字憑空消失或多出來）。
    assert "".join(piece_source(piece) for piece in pieces) == text
    # 丟掉的那一段不會出現在文字段裡：用位置核對（同樣的字可能本來就在別處）。
    position = 0
    for piece in pieces:
        source = piece_source(piece)
        if isinstance(piece, DroppedPiece):
            assert source.startswith("[")
            assert len(source) <= HOLD_LIMIT + 1
        if isinstance(piece, TextPiece):
            assert piece.text
        position += len(source)
    assert position == len(text)


@settings(max_examples=300, deadline=None)
@given(text=_TEXTS)
def test_text_segments_never_contain_a_citation_shape(text: str) -> None:
    # 文字段裡不會留下像出處的 `[數字`：要嘛驗證成出處，要嘛丟掉。
    segments, _ = run([text])
    for segment in segments:
        if isinstance(segment, str):
            for index, char in enumerate(segment[:-1]):
                if char == "[":
                    assert not segment[index + 1].isdigit(), segment
