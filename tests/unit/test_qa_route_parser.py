"""問答第一行的路由標記（Story 5.1、AD-13、ADR-0071；`domain/qa.parse_qa_output`、
`QaOutputParser`）：

- 四個值各自成立；前後的半形空白、tab 可以去掉；緊接在 `\\n` 前的一個 `\\r`（`\\r\\n`）算換行。
- 不在清單內、大小寫不對、全形、多了字、空的、只有換行、第一行太長（不算換行前的 `\\r`）、有控制
  字元、其他地方的 `\\r`（行首、中間、沒有接 `\\n`）→ `qa_route_invalid`（審查 C6、S1）。
- `not_found`、`count_redirect`、`research_question` 第一行之後的內容拿不到（結果、串流都拿不到）。
- `count_redirect` 帶清單內的 key、清單外的 key（key 是 None、路由照樣成立）、沒帶 key；key 寫法不對
  是失敗。
- `answer` 的本文：原樣保留；只有空白是 `qa_answer_empty`；有控制字元或看不見的格式字元是
  `qa_answer_invalid_character`（換行、tab、`\\r` 不算）。
- 串流：第一行還沒收完時回「還不知道」；一收完就決定；`answer` 的本文一段一段回；`\\r`、`\\n`
  切在兩段、空段、非 BMP 字元、超長的第一行跨段都和一次餵相同（審查 U2）。
- **切段不影響結果**（hypothesis）：同一段輸出切成任意幾段餵（切點依長度產生、偏向換行與長度上限
  附近、可以插空段、可以逐字切），`finish` 的結果和一次餵完全相同，`answer` 時每一段回的本文接起來
  就是結果的本文；判定之前不吐字、判定單調（決定了不會退回「還不知道」，不是 answer 的判定不再變）
  （審查 U4、U5）。

模型輸出全部是測試自己編的。
"""

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from radar.domain.errors import ErrorCode
from radar.domain.member_text_characters import is_rejected_character, looks_blank
from radar.domain.qa import (
    ROUTE_LINE_MAX,
    TOPIC_KEY_MAX,
    QaOutputParser,
    QaParse,
    QaRoute,
    parse_qa_output,
)

TOPICS = frozenset({"erp", "fintech_blockchain", "health_it"})
INVALID = QaParse(None, failure=ErrorCode.QA_ROUTE_INVALID)


def parse(text: str) -> QaParse:
    return parse_qa_output(text, TOPICS)


# --- 四個值 -----------------------------------------------------------------------------------


def test_answer_keeps_everything_after_the_first_line() -> None:
    result = parse("answer\n資料庫裡的研究指出信任會提高忠誠度 [1]。\n第二段 [2]。")

    assert result == QaParse(
        QaRoute.ANSWER, answer_text="資料庫裡的研究指出信任會提高忠誠度 [1]。\n第二段 [2]。"
    )


@pytest.mark.parametrize(
    ("route", "line"),
    [
        (QaRoute.NOT_FOUND, "not_found"),
        (QaRoute.COUNT_REDIRECT, "count_redirect"),
        (QaRoute.RESEARCH_QUESTION, "research_question"),
    ],
)
def test_non_answer_routes_drop_what_follows(route: QaRoute, line: str) -> None:
    result = parse(f"{line}\n模型多寫的研究問題：canary-qa-dropped-7f2c\n還有一行")

    assert result == QaParse(route)
    assert result.answer_text is None
    assert "canary-qa-dropped" not in repr(result)


@pytest.mark.parametrize("line", ["not_found", "research_question", "count_redirect erp"])
def test_non_answer_routes_without_a_trailing_newline(line: str) -> None:
    assert parse(line).route is not None


@pytest.mark.parametrize(
    "first", ["  answer", "answer  ", "\tanswer\t", "answer\r", " not_found \r"]
)
def test_edge_spaces_tabs_and_carriage_returns_are_stripped(first: str) -> None:
    assert parse(f"{first}\n本文 [1]").failure is None


@pytest.mark.parametrize(
    "text",
    [
        "\ranswer\n本文",  # 行首的 \r
        "answer\r \n本文",  # \r 後面還有空白，不是緊接 \n
        "answer \r\r\n本文",  # 兩個 \r：只拿掉一個
        "not_found\r\r\n",
        "not_found\r",  # 沒有接 \n 就結束
        "count_redirect erp\r",
        "\r\n",
    ],
)
def test_a_carriage_return_not_right_before_the_newline_is_invalid(text: str) -> None:
    assert parse(text) == INVALID


@pytest.mark.parametrize("length", [ROUTE_LINE_MAX - 1, ROUTE_LINE_MAX])
@pytest.mark.parametrize("newline", ["\n", "\r\n"])
def test_the_line_limit_does_not_count_the_carriage_return_of_crlf(
    length: int, newline: str
) -> None:
    line = "answer".ljust(length)
    assert parse(line + newline + "本文").route is QaRoute.ANSWER
    # \r 與 \n 切在兩段也一樣。
    parser = QaOutputParser(TOPICS)
    for piece in (line, *newline, "本文"):
        parser.feed(piece)
    assert parser.finish() == QaParse(QaRoute.ANSWER, answer_text="本文")


@pytest.mark.parametrize("newline", ["\n", "\r\n"])
def test_a_line_one_over_the_limit_is_invalid_with_either_newline(newline: str) -> None:
    line = "answer".ljust(ROUTE_LINE_MAX + 1)
    assert parse(line + newline + "本文") == INVALID
    parser = QaOutputParser(TOPICS)
    for piece in (line, *newline, "本文"):
        parser.feed(piece)
    assert parser.finish() == INVALID


# --- 不在清單內 ---------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "text",
    [
        "",  # 空輸出
        "\n",  # 只有換行
        "\n\n\nanswer\n本文",  # 第一行是空的
        "   \nanswer\n本文",
        "Answer\n本文",  # 大小寫
        "ANSWER\n本文",
        "ａｎｓｗｅｒ\n本文",  # 全形
        "answer。\n本文",  # 多了標點
        "answer:\n本文",
        "answer 本文 [1]",  # 本文寫在同一行
        "answer erp\n本文",  # 只有 count_redirect 能帶 key
        "not found\n",
        "notfound\n",
        "`answer`\n本文",
        '"answer"\n本文',
        "路由：answer\n本文",
        "summary\n本文",  # 不在清單內
        "retrieval_only\n",  # 只有伺服器能決定
        "　answer\n本文",  # 全形空白不算可以去掉的空白
        "answer​\n本文",  # 零寬空白
        "\x00answer\n本文",  # 控制字元
        "ans\x1fwer\n本文",
        "\x1canswer\n本文",  # str.strip() 會去掉的控制字元也不收
        "answer\x0b\n本文",
        "answer\rmore\n本文",  # 單獨的 \r 不算換行
        "﻿answer\n本文",  # BOM
        # str.strip()／splitlines() 會當成空白或換行的字，這裡都不算（審查 U3）。
        "\xa0answer\n本文",  # NBSP
        "answer\xa0\n本文",
        "\x0canswer\n本文",  # \f
        "answer\x0c\n本文",
        "\x85answer\n本文",  # NEL
        "answer\u2028\n本文",
        "answer\u2029\n本文",
        "answer\x7f\n本文",
        "\ud800answer\n本文",  # 落單的代理字元
        "answer\udfff\n本文",
    ],
)
def test_anything_else_on_the_first_line_is_invalid(text: str) -> None:
    assert parse(text) == INVALID


def test_a_first_line_longer_than_the_limit_is_invalid() -> None:
    long_line = "count_redirect " + "a" * (ROUTE_LINE_MAX)
    assert parse(long_line + "\n") == INVALID
    # 很長、又沒有換行：串流時一超過上限就判定失敗，不再累積。
    parser = QaOutputParser(TOPICS)
    assert parser.feed("x" * ROUTE_LINE_MAX).decided is None
    assert parser.feed("x").decided == INVALID
    assert parser.feed("answer\n本文").decided == INVALID
    assert parser.finish() == INVALID


def test_padding_up_to_the_limit_is_still_read() -> None:
    line = "answer".ljust(ROUTE_LINE_MAX)
    assert parse(line + "\n本文").route is QaRoute.ANSWER
    assert parse(line + " \n本文") == INVALID


def test_the_limit_counts_characters_not_bytes() -> None:
    # 128 個中文字（384 個位元組）還在上限內：要等換行才知道（內容不是標記，所以是失敗）。
    parser = QaOutputParser(TOPICS)
    assert parser.feed("答" * ROUTE_LINE_MAX).decided is None
    assert parser.feed("\n本文").decided == INVALID
    # 第 129 個字一到就判定失敗，不等換行。
    parser = QaOutputParser(TOPICS)
    assert parser.feed("答" * ROUTE_LINE_MAX).decided is None
    assert parser.feed("答").decided == INVALID


def test_a_long_first_line_across_pieces_is_checked_before_joining() -> None:
    # 跨段累計到上限後，下一段（含換行）再多一個字就失敗；剛好接換行則照樣判定。
    padded = "answer".ljust(ROUTE_LINE_MAX)
    parser = QaOutputParser(TOPICS)
    assert parser.feed(padded).decided is None
    assert parser.feed("\n本文").text == "本文"
    parser = QaOutputParser(TOPICS)
    parser.feed(padded)
    step = parser.feed(" \n本文")
    assert step == type(step)(INVALID)
    # 一大段沒有換行的字：一次就判定失敗。
    parser = QaOutputParser(TOPICS)
    assert parser.feed("x" * 100_000).decided == INVALID


# --- count_redirect 的 key ---------------------------------------------------------------------


def test_count_redirect_keeps_a_listed_key() -> None:
    assert parse("count_redirect fintech_blockchain\n後面的字丟掉") == QaParse(
        QaRoute.COUNT_REDIRECT, topic_key="fintech_blockchain"
    )


def test_count_redirect_with_an_unlisted_key_still_routes_without_the_key() -> None:
    assert parse("count_redirect blockchain_hype\n") == QaParse(QaRoute.COUNT_REDIRECT)
    # 清單是空的（設定沒有主題）也一樣。
    assert parse_qa_output("count_redirect erp", frozenset()) == QaParse(QaRoute.COUNT_REDIRECT)


def test_count_redirect_without_a_key() -> None:
    assert parse("count_redirect\n") == QaParse(QaRoute.COUNT_REDIRECT)


def test_a_key_of_exactly_the_maximum_length_is_read() -> None:
    longest = "k" + "a" * (TOPIC_KEY_MAX - 1)
    assert len(longest) == TOPIC_KEY_MAX
    line = f"count_redirect {longest}\n"
    assert parse_qa_output(line, {longest}) == QaParse(QaRoute.COUNT_REDIRECT, topic_key=longest)
    assert parse(line) == QaParse(QaRoute.COUNT_REDIRECT)  # 不在清單：沒有 key，路由照樣成立


@pytest.mark.parametrize(
    "line",
    [
        "count_redirect ERP",  # 大寫
        "count_redirect  erp",  # 兩個空白
        "count_redirect\terp",  # tab 隔開
        "count_redirect erp health_it",  # 兩個 key
        "count_redirect erp。",
        "count_redirect 1erp",  # 數字開頭
        "count_redirect ｅｒｐ",  # 全形
        "count_redirect " + "a" * (TOPIC_KEY_MAX + 1),  # 比 key 的上限長
        "count_redirect:erp",
        "count_redirecterp",
    ],
)
def test_a_malformed_key_makes_the_line_invalid(line: str) -> None:
    assert parse(line + "\n") == INVALID


# --- answer 的本文 -----------------------------------------------------------------------------


@pytest.mark.parametrize("text", ["answer", "answer\n", "answer\n \n\t\r\n", "answer\n‍"])
def test_answer_with_no_text_is_empty(text: str) -> None:
    assert parse(text) == QaParse(None, failure=ErrorCode.QA_ANSWER_EMPTY)


@pytest.mark.parametrize(
    "bad",
    [
        *("\x00", "\x07", "​", "‮", " ", "\ud800", "\x1b"),
        *("\x0b", "\x0c", "\x7f", "\x85", "\u2029", "\ufeff", "\udc00"),
    ],
)
def test_answer_with_a_control_or_invisible_character_is_rejected(bad: str) -> None:
    assert parse(f"answer\n前面的字{bad}後面的字 [1]") == QaParse(
        None, failure=ErrorCode.QA_ANSWER_INVALID_CHARACTER
    )


def test_answer_allows_newlines_tabs_and_carriage_returns() -> None:
    text = "第一段 [1]。\r\n\t第二段 [2]。\n"
    assert parse("answer\r\n" + text) == QaParse(QaRoute.ANSWER, answer_text=text)


def test_the_answer_body_is_not_trimmed_or_length_checked() -> None:
    body = "  " + "很長的回答。" * 5000 + "  "
    assert parse("answer\n" + body).answer_text == body


# --- 串流 -------------------------------------------------------------------------------------


def test_streaming_is_undecided_until_the_first_line_ends() -> None:
    parser = QaOutputParser(TOPICS)

    assert parser.feed("ans").decided is None
    assert parser.feed("wer").decided is None  # 還沒換行：可能是 answer，也可能是 answerx
    step = parser.feed("\n第一句")
    assert step.decided is not None
    assert step.decided.route is QaRoute.ANSWER
    assert step.text == "第一句"
    assert parser.feed(" [1]。").text == " [1]。"
    assert parser.finish() == QaParse(QaRoute.ANSWER, answer_text="第一句 [1]。")


def test_streaming_never_hands_out_text_after_a_non_answer_route() -> None:
    parser = QaOutputParser(TOPICS)
    steps = [parser.feed(piece) for piece in ("research_", "question\n", "研究問題", "：……")]

    assert [step.text for step in steps] == ["", "", "", ""]
    assert parser.finish() == QaParse(QaRoute.RESEARCH_QUESTION)


def test_crlf_split_across_pieces_is_one_newline() -> None:
    parser = QaOutputParser(TOPICS)
    assert parser.feed("answer\r").decided is None
    step = parser.feed("\n本文")
    assert step.decided is not None
    assert step.decided.route is QaRoute.ANSWER
    assert step.text == "本文"
    assert parser.finish() == QaParse(QaRoute.ANSWER, answer_text="本文")
    # \r 後面接的不是 \n：那個 \r 是第一行裡的字，對不上標記。
    parser = QaOutputParser(TOPICS)
    parser.feed("answer\r")
    assert parser.feed("more\n本文").decided == INVALID
    assert parser.finish() == INVALID


def test_empty_pieces_and_a_newline_at_the_end_of_a_piece() -> None:
    parser = QaOutputParser(TOPICS)
    assert parser.feed("").decided is None
    step = parser.feed("answer\n")
    assert step.decided is not None
    assert step.decided.route is QaRoute.ANSWER
    assert step.text == ""
    assert parser.feed("").text == ""
    assert parser.feed("本文").text == "本文"
    assert parser.finish() == QaParse(QaRoute.ANSWER, answer_text="本文")


def test_an_answer_that_stays_blank_fails_only_at_finish() -> None:
    parser = QaOutputParser(TOPICS)
    parser.feed("answer\n")
    step = parser.feed(" \t\r")
    assert step.decided is not None
    assert step.decided.route is QaRoute.ANSWER
    assert parser.finish() == QaParse(None, failure=ErrorCode.QA_ANSWER_EMPTY)


def test_a_bad_character_in_the_same_piece_as_the_first_line_hands_out_nothing() -> None:
    parser = QaOutputParser(TOPICS)
    step = parser.feed("answer\n\x00本文")
    assert step == type(step)(QaParse(None, failure=ErrorCode.QA_ANSWER_INVALID_CHARACTER))


@pytest.mark.parametrize(
    "body",
    ["表情 \U0001f600 [1]", "工程師 \U0001f469\u200d\U0001f4bb [1]", "\U0002000b 罕用字 [2]"],
)
def test_characters_outside_the_bmp_survive_being_fed_one_at_a_time(body: str) -> None:
    text = "answer\n" + body
    parser = QaOutputParser(TOPICS)
    streamed = [parser.feed(char).text for char in text]
    assert parser.finish() == parse(text) == QaParse(QaRoute.ANSWER, answer_text=body)
    assert "".join(streamed) == body


def test_a_bad_character_later_in_the_stream_turns_the_answer_into_a_failure() -> None:
    parser = QaOutputParser(TOPICS)
    assert parser.feed("answer\n前半段").text == "前半段"
    step = parser.feed("\x00後半段")
    failed = QaParse(None, failure=ErrorCode.QA_ANSWER_INVALID_CHARACTER)
    assert step == type(step)(failed)
    assert parser.feed("更多").text == ""
    assert parser.finish() == failed


def test_finish_is_final() -> None:
    parser = QaOutputParser(TOPICS)
    parser.feed("not_found")
    first = parser.finish()

    assert parser.finish() == first == QaParse(QaRoute.NOT_FOUND)
    with pytest.raises(ValueError, match="已經結束"):
        parser.feed("answer\n")


def test_feed_only_takes_text() -> None:
    with pytest.raises(TypeError):
        QaOutputParser(TOPICS).feed(b"answer\n")  # type: ignore[arg-type]
    with pytest.raises(TypeError):
        parse_qa_output(None, TOPICS)  # type: ignore[arg-type]


# --- 切段不影響結果（hypothesis） ---------------------------------------------------------------

# 偏向會碰到邊界的字：換行、`\r`、空白、tab、控制字元、零寬空白、全形字、標記的字母、`str.strip()`
# 會去掉的字、落單的代理字元、非 BMP 字元。
_CHARS = st.sampled_from(
    [
        *"answer_ntfoudcqi \t\r\n\n\nxyzERP[]1",
        *("\x00", "\x1c", "\u200b", "\u200d", "\u3000", "\uff41", "論", "文"),
        *("\xa0", "\x85", "\u2028", "\ud800", "\U0001f600"),
    ]
)
_ROUTE_LINES = st.sampled_from(
    [
        "answer",
        "not_found",
        "research_question",
        "count_redirect",
        "count_redirect erp",
        "count_redirect health_it",
        "count_redirect unknown_topic",
        "count_redirect " + "k" * TOPIC_KEY_MAX,
        "count_redirect " + "k" * (TOPIC_KEY_MAX + 1),
        " answer\r",
        "answer\r",
        "\ranswer",
        "not_found\r\r",
        "answer ",
        "Answer",
        "",
    ]
)
_OUTPUTS = st.one_of(
    st.text(_CHARS, max_size=200),
    st.builds(
        lambda line, sep, body: line + sep + body,
        _ROUTE_LINES,
        st.sampled_from(["\n", "\r\n", "", "\n\n", "\r"]),
        st.text(_CHARS, max_size=200),
    ),
    # 第一行的長度跨過上限（含 `\r\n`、沒有換行）。
    st.builds(
        lambda pad, tail: "answer".ljust(pad) + tail,
        st.integers(ROUTE_LINE_MAX - 2, ROUTE_LINE_MAX + 3),
        st.sampled_from(["", "\r", "\n本文", "\r\n本文", "\r\r\n本文", " \n本文"]),
    ),
    # 合法的第一行接任意的 Unicode（含落單的代理字元）。
    st.builds(
        lambda line, body: line + body,
        st.sampled_from(["answer\n", "answer\r\n", "not_found\n"]),
        st.text(st.characters(exclude_categories=()), max_size=80),
    ),
    st.text(max_size=300),  # 任意的 Unicode（代理字元以外的所有類別）
)


def _chunks(text: str, cuts: list[int]) -> list[str]:
    """照切點切（同一個切點出現兩次會切出空段）。"""
    pieces: list[str] = []
    start = 0
    for point in [*sorted(cuts), len(text)]:
        pieces.append(text[start:point])
        start = point
    return pieces


@st.composite
def _split_outputs(draw: st.DrawFn) -> tuple[str, list[str]]:
    """一段輸出與切好的段落：切點依長度產生，偏向第一個換行前後與第一行的長度上限附近；有時逐字切；
    隨機插空段。"""
    text = draw(_OUTPUTS)
    if draw(st.integers(0, 3)) == 0:
        pieces = list(text)
    else:
        cuts = draw(st.lists(st.integers(0, len(text)), max_size=12))
        newline = text.find("\n")
        if newline >= 0 and draw(st.booleans()):
            cuts += [max(newline - 1, 0), newline, newline + 1]
        if draw(st.booleans()):
            cuts += [min(point, len(text)) for point in (ROUTE_LINE_MAX, ROUTE_LINE_MAX + 1)]
        pieces = _chunks(text, cuts)
    for position in draw(st.lists(st.integers(0, len(pieces)), max_size=3)):
        pieces.insert(position, "")
    return text, pieces


@settings(max_examples=600, deadline=None)
@given(split=_split_outputs())
def test_feeding_in_any_number_of_pieces_gives_the_same_result(
    split: tuple[str, list[str]],
) -> None:
    text, pieces = split
    assert "".join(pieces) == text
    parser = QaOutputParser(TOPICS)
    streamed: list[str] = []
    previous: QaParse | None = None
    for piece in pieces:
        step = parser.feed(piece)
        streamed.append(step.text)
        if step.decided is None or step.decided.route is not QaRoute.ANSWER:
            # 還沒判定、或判定不是 answer：這一段不會給任何本文。
            assert step.text == ""
        if previous is not None:
            # 判定單調：決定了不會退回「還不知道」；不是 answer 的判定（含失敗）不再變；answer 只會
            # 變成「本文有不收的字元」。
            assert step.decided is not None
            if previous.route is not QaRoute.ANSWER:
                assert step.decided == previous
            elif step.decided.route is not QaRoute.ANSWER:
                assert step.decided.failure is ErrorCode.QA_ANSWER_INVALID_CHARACTER
        previous = step.decided

    final = parser.finish()

    assert final == parse(text)
    if previous is not None and previous.route is not QaRoute.ANSWER:
        assert final == previous
    if final.route is QaRoute.ANSWER:
        assert "".join(streamed) == final.answer_text
    if final.route is not None and final.route is not QaRoute.ANSWER:
        assert "".join(streamed) == ""
    if final.failure is ErrorCode.QA_ROUTE_INVALID:
        assert "".join(streamed) == ""


@given(text=_OUTPUTS)
def test_one_shot_parsing_is_deterministic_and_well_formed(text: str) -> None:
    result = parse(text)

    assert result == parse(text)
    if result.route is not None:
        # 成功的第一行：不超過上限（不算換行前的 `\r`）、沒有別的 `\r`。
        first = text.split("\n", 1)[0]
        if "\n" in text:
            first = first.removesuffix("\r")
        assert len(first) <= ROUTE_LINE_MAX
        assert "\r" not in first
    if result.route is QaRoute.ANSWER:
        assert result.answer_text is not None
        assert text.split("\n", 1)[1] == result.answer_text
        assert not looks_blank(result.answer_text)
        assert not any(
            char not in "\n\t\r" and is_rejected_character(char) for char in result.answer_text
        )
    if result.topic_key is not None:
        assert result.topic_key in TOPICS
