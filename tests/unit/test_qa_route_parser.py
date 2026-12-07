"""問答第一行的路由標記（Story 5.1、AD-13、ADR-0071；`domain/qa.parse_qa_output`、
`QaOutputParser`）：

- 四個值各自成立；前後的半形空白、tab、`\\r` 可以去掉。
- 不在清單內、大小寫不對、全形、多了字、空的、只有換行、第一行太長、有控制字元 →
  `qa_route_invalid`。
- `not_found`、`count_redirect`、`research_question` 第一行之後的內容拿不到（結果、串流都拿不到）。
- `count_redirect` 帶清單內的 key、清單外的 key（key 是 None、路由照樣成立）、沒帶 key；key 寫法不對
  是失敗。
- `answer` 的本文：原樣保留；只有空白是 `qa_answer_empty`；有控制字元或看不見的格式字元是
  `qa_answer_invalid_character`（換行、tab、`\\r` 不算）。
- 串流：第一行還沒收完時回「還不知道」；一收完就決定；`answer` 的本文一段一段回。
- **切段不影響結果**（hypothesis）：同一段輸出切成任意幾段餵，`finish` 的結果和一次餵完全相同，
  `answer` 時每一段回的本文接起來就是結果的本文。

模型輸出全部是測試自己編的。
"""

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from radar.domain.errors import ErrorCode
from radar.domain.qa import (
    ROUTE_LINE_MAX,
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
        "count_redirect " + "a" * 65,  # 比 key 的上限長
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


@pytest.mark.parametrize("bad", ["\x00", "\x07", "​", "‮", " ", "\ud800", "\x1b"])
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

# 偏向會碰到邊界的字：換行、`\r`、空白、tab、控制字元、零寬空白、全形字、標記的字母。
_CHARS = st.sampled_from(
    [
        *"answer_ntfoudcqi \t\r\n\n\nxyzERP[]1",
        *("\x00", "\x1c", "\u200b", "\u200d", "\u3000", "\uff41", "論", "文"),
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
        " answer\r",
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
        st.sampled_from(["\n", "\r\n", "", "\n\n"]),
        st.text(_CHARS, max_size=200),
    ),
    st.builds(lambda pad: "answer" + " " * pad + "\nbody", st.integers(0, ROUTE_LINE_MAX)),
    st.text(max_size=300),  # 任意的 Unicode（含代理字元以外的所有類別）
)


def _chunks(text: str, cuts: list[int]) -> list[str]:
    points = sorted({min(cut, len(text)) for cut in cuts})
    pieces: list[str] = []
    start = 0
    for point in [*points, len(text)]:
        pieces.append(text[start:point])
        start = point
    return pieces


@settings(max_examples=600, deadline=None)
@given(text=_OUTPUTS, cuts=st.lists(st.integers(0, 320), max_size=12))
def test_feeding_in_any_number_of_pieces_gives_the_same_result(text: str, cuts: list[int]) -> None:
    pieces = _chunks(text, cuts)
    assert "".join(pieces) == text
    parser = QaOutputParser(TOPICS)
    streamed: list[str] = []
    for piece in pieces:
        step = parser.feed(piece)
        streamed.append(step.text)
        if step.decided is not None and step.decided.route is not QaRoute.ANSWER:
            # 判定不是 answer 之後，任何一段都不會再給本文。
            assert step.text == ""

    final = parser.finish()

    assert final == parse(text)
    if final.route is QaRoute.ANSWER:
        assert "".join(streamed) == final.answer_text
    if final.route is not None and final.route is not QaRoute.ANSWER:
        assert "".join(streamed) == ""


@given(text=_OUTPUTS)
def test_one_shot_parsing_is_deterministic_and_well_formed(text: str) -> None:
    result = parse(text)

    assert result == parse(text)
    assert (result.route is None) != (result.failure is None)
    if result.route is QaRoute.ANSWER:
        assert result.answer_text is not None
        assert text.split("\n", 1)[1] == result.answer_text
    if result.topic_key is not None:
        assert result.topic_key in TOPICS
