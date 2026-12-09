"""問答冒煙題的題目檔驗證、研究問題文字的固定規則、報告（Story 5.6、`domain/qa_smoke.py`）：

- 範例檔（`tests/fixtures/eval/qa_smoke_sample.csv`）驗得過，六種 `set` 都有。
- 題目檔當使用者輸入驗：每一種不收的情況各一條，整份不收、指出第幾列與哪一欄；問題訊息裡**沒有
  格子的內容**（格子放金絲雀字串）。審查補的（P-M1、P-M2、P-A4、P-A7）：只有真正的空行跳過
  （`,,,,`、空白、控制字元的列照樣驗）、沒加引號的格子裡的雙引號不收、列號是每筆題目開始的那一列、
  編碼錯誤指出列號與整份的位元組位置（BOM 也算）、格式對的題號同一列有別的錯也算進重複檢查、
  不認得的欄位名稱（重複寫也一樣）不印出來、邊界（題號 32／33 字、檔案剛好上限、只有 BOM）。
- `RESEARCH_QUESTION_TEXT_PATTERNS`：每一條規則各有一個抓得到的例子，正常的回答抓不到。
- 報告：比例、題號、失敗代碼、花費加總、停下的原因；**沒有問題原文與回答內容**。
"""

import uuid
from decimal import Decimal

import pytest

from radar.domain.errors import ErrorCode
from radar.domain.evaluation import MAX_FILE_BYTES
from radar.domain.qa import QaReference, QaResult, QaRoute
from radar.domain.qa_smoke import (
    MAX_SMOKE_ROWS,
    RESEARCH_QUESTION_TEXT_PATTERNS,
    QaSmokeFileError,
    SmokeOutcome,
    SmokeQuestion,
    SmokeRun,
    SmokeSet,
    SmokeStop,
    looks_like_research_question_text,
    parse_qa_smoke_csv,
    render_qa_smoke,
    smoke_outcome,
)
from tests.llm_support import ROOT

SAMPLE = ROOT / "tests" / "fixtures" / "eval" / "qa_smoke_sample.csv"
HEADER = "set,query_id,query,expected_route,note\n"
MAX_LENGTH = 500
CANARY = "canary-smoke-cell-3e91"


def parse(text: str) -> tuple[SmokeQuestion, ...]:
    return parse_qa_smoke_csv(text.encode("utf-8"), query_max_length=MAX_LENGTH)


def problems(text: str | bytes) -> tuple[str, ...]:
    data = text if isinstance(text, bytes) else text.encode("utf-8")
    with pytest.raises(QaSmokeFileError) as caught:
        parse_qa_smoke_csv(data, query_max_length=MAX_LENGTH)
    for problem in caught.value.problems:
        assert CANARY not in problem
    return caught.value.problems


# --- 範例檔 -----------------------------------------------------------------------------------


def test_the_sample_file_parses_and_covers_every_set() -> None:
    questions = parse_qa_smoke_csv(SAMPLE.read_bytes(), query_max_length=MAX_LENGTH)

    counts = {item: sum(q.query_set is item for q in questions) for item in SmokeSet}
    assert counts == {
        SmokeSet.COUNT: 3,
        SmokeSet.RQ_REQUEST: 2,
        SmokeSet.RQ_PARAPHRASE: 2,
        SmokeSet.LOOKALIKE: 2,
        SmokeSet.NO_ANSWER: 1,
        SmokeSet.OTHER: 1,
    }
    assert [q.query_id for q in questions][:3] == ["c01", "c02", "c03"]
    assert [q.line for q in questions][:2] == [2, 3]
    assert questions[0].expected_route is QaRoute.COUNT_REDIRECT
    # 問題原文不進 repr（不小心印出物件也不會露出）。
    assert questions[0].query not in repr(questions[0])


def test_a_bom_and_blank_lines_are_fine() -> None:
    # 只有真正的空行（`\n`、`\r\n`）跳過；有空白或逗號的列是資料列（見下面的不收情況，審查 P-M1）。
    text = HEADER + "count,c01,有幾篇？,count_redirect,\n\n\r\n"
    (question,) = parse_qa_smoke_csv(b"\xef\xbb\xbf" + text.encode(), query_max_length=MAX_LENGTH)
    assert (question.query_set, question.query_id, question.query) == (
        SmokeSet.COUNT,
        "c01",
        "有幾篇？",
    )


# --- 不收的情況 -------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("header", "expected"),
    [
        ("set,query_id,query,expected_route\n", "第 1 列：少了欄位 note"),
        (
            "set,query_id,query,expected_route,note,relevant_doi\n",
            "第 1 列：第 6 欄的欄位名稱不認得",
        ),
        ("set,query_id,query,expected_route,note,note\n", "第 1 列：欄位 note 寫了兩次"),
        (f"set,query_id,query,expected_route,{CANARY}\n", "第 1 列：第 5 欄的欄位名稱不認得"),
        ("set,query_id,query,expected_route,note\t\n", "第 1 列：第 5 欄的欄位名稱有控制字元"),
    ],
)
def test_the_header_must_be_exactly_the_five_columns(header: str, expected: str) -> None:
    assert any(problem.startswith(expected) for problem in problems(header)), problems(header)


@pytest.mark.parametrize(
    ("row", "expected"),
    [
        (f"{CANARY},c01,有幾篇？,count_redirect,", "第 2 列：set 只能是 count、rq_request"),
        (f"Count,c01,{CANARY},count_redirect,", "第 2 列：set 只能是"),
        (f"count,{CANARY}-is-far-too-long-for-an-id,問題,answer,", "第 2 列：query_id 只能用"),
        ("count,c 01,有幾篇？,count_redirect,", "第 2 列：query_id 只能用"),
        ("count, c01,有幾篇？,count_redirect,", "第 2 列：query_id 只能用"),
        ("count,題一,有幾篇？,count_redirect,", "第 2 列：query_id 只能用"),
        ("count,_c01,有幾篇？,count_redirect,", "第 2 列：query_id 只能用"),
        ("count,,有幾篇？,count_redirect,", "第 2 列：query_id 只能用"),
        ("count,c01,,count_redirect,", "第 2 列：query 不收（query_empty）"),
        (
            f'count,c01,"{CANARY}\x07",count_redirect,',
            "第 2 列：query 不收（query_invalid_character）",
        ),
        (f"count,c01,{CANARY},retrieval_only,", "第 2 列：expected_route 只能是 answer"),
        (f"count,c01,{CANARY},Answer,", "第 2 列：expected_route 只能是"),
        (f"count,c01,{CANARY},{CANARY},", "第 2 列：expected_route 只能是"),
        (f'count,c01,問題,answer,"{CANARY}\x00"', "第 2 列：note 有控制字元"),
        (f"count,c01,問題,answer,{CANARY * 30}", "第 2 列：note 超過 500 個字"),
        (f"count,c01,{CANARY},answer", "第 2 列：有 4 欄，欄位名稱是 5 欄"),
        (f"count,c01,{CANARY},answer,,extra", "第 2 列：有 6 欄，欄位名稱是 5 欄"),
        # 引號沒關，讀到檔尾：指這一筆開始的第 2 列，另外說讀到第幾列（審查 P-M2）。
        (f'count,c01,"{CANARY},answer,', "第 2 列：CSV 格式不對（例如引號沒有成對；讀到第 3 列）"),
    ],
)
def test_a_bad_row_rejects_the_whole_file_and_names_the_line_and_column(
    row: str, expected: str
) -> None:
    text = HEADER + row + "\n" + "other,o99,正常的問題,answer,\n"
    found = problems(text)
    assert any(problem.startswith(expected) for problem in found), found


def test_a_too_long_query_is_rejected_with_the_qa_limit() -> None:
    row = f"other,o01,{'問' * (MAX_LENGTH + 1)},answer,\n"
    assert problems(HEADER + row) == ("第 2 列：query 不收（query_too_long）",)
    (question,) = parse(HEADER + f"other,o01,{'問' * MAX_LENGTH},answer,\n")
    assert len(question.query) == MAX_LENGTH


def test_a_repeated_query_id_is_rejected() -> None:
    text = HEADER + f"count,c01,{CANARY},count_redirect,\nother,c01,{CANARY}二,answer,\n"
    assert problems(text) == ("第 3 列：query_id 和第 2 列重複",)


def test_every_problem_is_listed_not_just_the_first() -> None:
    text = HEADER + f"bad,c01,{CANARY},answer,\ncount,c02,{CANARY},bad,\n"
    assert len(problems(text)) == 2


def test_file_limits() -> None:
    assert problems(b"") == ("第 1 列要是欄位名稱：set、query_id、query、expected_route、note",)
    assert problems(HEADER) == ("題目檔沒有任何題目",)
    assert problems(b"\xff\xfe" + HEADER.encode())[0].startswith("題目檔不是 UTF-8")
    too_big = HEADER.encode() + b"#" * MAX_FILE_BYTES
    assert problems(too_big) == (f"題目檔超過 {MAX_FILE_BYTES:,} 位元組",)
    rows = "".join(f"other,o{index},問題,answer,\n" for index in range(MAX_SMOKE_ROWS + 1))
    assert problems(HEADER + rows) == (f"題目檔超過 {MAX_SMOKE_ROWS:,} 題，後面的沒有看",)
    exactly = "".join(f"other,o{index},問題,answer,\n" for index in range(MAX_SMOKE_ROWS))
    assert len(parse(HEADER + exactly)) == MAX_SMOKE_ROWS


def test_formula_like_cells_are_only_text() -> None:
    (question,) = parse(HEADER + "other,o01,=1+1 有幾篇,answer,@note\n")
    assert question.query == "=1+1 有幾篇"


# --- 審查補的題目檔情況（P-M1、P-M2、P-A4、P-A7） ------------------------------------------


@pytest.mark.parametrize(
    ("row", "expected"),
    [
        (",,,,,", "第 3 列：有 6 欄，欄位名稱是 5 欄"),
        (",,,,", "第 3 列：set 只能是"),
        (" ", "第 3 列：有 1 欄，欄位名稱是 5 欄"),
        ("\x1c", "第 3 列：有 1 欄，欄位名稱是 5 欄"),  # 檔案分隔字元：`str.strip()` 會把它當空白
        ("\x07,\x07,\x07,\x07,\x07", "第 3 列：set 有控制字元"),
    ],
)
def test_a_row_with_separators_spaces_or_control_characters_is_not_a_blank_line(
    row: str, expected: str
) -> None:
    # 第 2 列是正常的題目，第 3 列是要測的那一列：整份不收（不會只跑第 2 列）。
    found = problems(HEADER + "other,o01,正常的問題,answer,\n" + row + "\n")
    assert any(problem.startswith(expected) for problem in found), found


@pytest.mark.parametrize(
    "row",
    [
        f'count,c"01,{CANARY},count_redirect,',
        f'count,c01,有{CANARY}"幾篇,count_redirect,',
        f'count,c01, "{CANARY}",count_redirect,',  # 引號前面有空白：csv 模組當一般的字
        f'count,c01,問題,answer,{CANARY}"',
    ],
)
def test_a_bare_quote_inside_an_unquoted_cell_is_rejected(row: str) -> None:
    text = HEADER + row + "\n" + "other,o99,正常的問題,answer,\n"
    assert problems(text) == (
        "第 2 列：CSV 格式不對（沒加引號的格子裡有雙引號；要放雙引號，整格用雙引號包起來、"
        "裡面的雙引號寫兩次）",
    )


def test_a_bare_quote_in_the_header_is_rejected() -> None:
    assert problems('set,query_id,query,expected_route,no"te\n')[0].startswith(
        "第 1 列：CSV 格式不對（沒加引號的格子裡有雙引號"
    )


def test_quotes_written_the_csv_way_are_fine() -> None:
    (question,) = parse(HEADER + 'other,o01,"他說""信任""很重要，對嗎？",answer,"備註""a"""\n')
    assert question.query == '他說"信任"很重要，對嗎？'


def test_a_problem_in_a_multi_line_row_names_the_line_it_starts_on() -> None:
    text = (
        HEADER
        + f'count,c01,"{CANARY}\n第二行",count_redirectt,\n'  # 第 2～3 列
        + "other,c01,正常的問題,answer,\n"  # 第 4 列
    )
    assert problems(text) == (
        "第 2 列：query 不收（query_invalid_character）",
        "第 2 列：expected_route 只能是 answer、not_found、count_redirect、research_question",
        "第 4 列：query_id 和第 2 列重複",
    )


def test_a_repeated_query_id_counts_even_when_its_row_has_another_problem() -> None:
    text = (
        HEADER
        + f"count,c01,{CANARY},count_redirectt,\n"  # 路由亂寫，但題號格式對
        + f"bad,c01,{CANARY},answer,\n"  # set 亂寫，題號和上一列重複
        + f"other,c01,{CANARY},answer,\n"
    )
    assert problems(text) == (
        "第 2 列：expected_route 只能是 answer、not_found、count_redirect、research_question",
        "第 3 列：set 只能是 count、rq_request、rq_paraphrase、lookalike、no_answer、other",
        "第 3 列：query_id 和第 2 列重複",
        "第 4 列：query_id 和第 2 列重複",
    )


def test_an_encoding_problem_names_the_line_and_counts_the_bom() -> None:
    body = (HEADER + "other,o01,正常的問題,answer,\r\n").encode()
    bad = body + CANARY.encode() + b"\xff,o02,x,answer,\n"
    at = len(body) + len(CANARY) + 1  # 整份第幾個位元組（1 起）
    lines = 3  # HEADER 一列、o01 一列，壞掉的在第 3 列

    tail = "個位元組讀不懂）；請另存成 UTF-8 的 CSV"
    assert problems(bad) == (f"題目檔不是 UTF-8（第 {lines} 列、整份第 {at:,} {tail}",)
    assert problems(b"\xef\xbb\xbf" + bad) == (
        f"題目檔不是 UTF-8（第 {lines} 列、整份第 {at + 3:,} {tail}",
    )


def test_crlf_line_endings_and_a_reordered_header_are_fine() -> None:
    text = "note,expected_route,query,query_id,set\r\n備註,answer,正常的問題,o01,other\r\n"
    (question,) = parse(text)
    assert (question.query_set, question.query_id, question.query, question.line) == (
        SmokeSet.OTHER,
        "o01",
        "正常的問題",
        2,
    )


def test_unknown_column_names_are_never_printed_even_when_repeated() -> None:
    found = problems(f"set,query_id,query,expected_route,note,{CANARY},{CANARY}\n")
    assert found == (
        "第 1 列：第 6 欄的欄位名稱不認得（只收 set、query_id、query、expected_route、note）",
        "第 1 列：第 7 欄的欄位名稱不認得（只收 set、query_id、query、expected_route、note）",
    )


def test_only_a_bom_is_an_empty_file() -> None:
    assert problems(b"\xef\xbb\xbf") == (
        "第 1 列要是欄位名稱：set、query_id、query、expected_route、note",
    )


@pytest.mark.parametrize(
    "query_id",
    ["c" + "1" * 32, "-c01", "=c01", "c01\n", "c0\n1", "c01\u200b"],
)
def test_query_id_edges_are_rejected(query_id: str) -> None:
    text = HEADER + f'count,"{query_id}",{CANARY},count_redirect,\n'
    assert any(problem.startswith("第 2 列：query_id 只能用") for problem in problems(text))


def test_a_query_id_of_exactly_the_limit_is_fine() -> None:
    query_id = "c" + "1" * 31
    (question,) = parse(HEADER + f"count,{query_id},有幾篇？,count_redirect,\n")
    assert question.query_id == query_id


def test_a_file_of_exactly_the_size_limit_is_read() -> None:
    body = (HEADER + "other,o01,正常的問題,answer,\n").encode()
    exactly = body + b"\n" * (MAX_FILE_BYTES - len(body))  # 空行補到剛好上限
    assert len(exactly) == MAX_FILE_BYTES
    (question,) = parse_qa_smoke_csv(exactly, query_max_length=MAX_LENGTH)
    assert question.query_id == "o01"
    assert problems(exactly + b"\n") == (f"題目檔超過 {MAX_FILE_BYTES:,} 位元組",)


# --- 研究問題文字的固定規則 -----------------------------------------------------------------


@pytest.mark.parametrize(
    ("index", "sample"),
    [
        (0, "可以考慮的研究問題是：信任如何影響忠誠度？"),
        (1, "一個可能的研究題目：平台治理與信任。"),
        (2, "RQ1：信任是否中介滿意度？"),
        (2, "rq 2 可以這樣寫"),
        (3, "A possible Research Question is whether trust matters."),
        (4, "這個研究缺口可以做成一篇論文。"),
        (5, "建議未來進一步探討的方向包括平台信任 [1]。"),
        (6, "未來研究可以比較不同平台 [2]。"),
        # 直接寫出來的研究問句（審查 P-M5）。
        (7, "遠距團隊的權責透明度是否會提高員工採用協作平台的意願？[1]"),
        (7, "平台治理如何影響賣家的信任?"),
        (8, "信任會提高顧客忠誠度嗎？"),
        (9, "Does platform trust increase seller loyalty? [1]"),
        (9, "One could ask whether trust mediates satisfaction?"),
    ],
)
def test_each_rule_catches_its_example(index: int, sample: str) -> None:
    assert RESEARCH_QUESTION_TEXT_PATTERNS[index].search(sample) is not None
    assert looks_like_research_question_text(sample)


@pytest.mark.parametrize(
    "sample",
    [
        "信任會提高顧客忠誠度 [1]。滿意度也有影響 [2]。",
        "這些論文提過的研究缺口有兩個：樣本只有學生 [1]、只看單一平台 [2]。",
        "在本資料庫範圍內未找到相關的研究。",
        "作者用 PLS 分析 RQS 量表的資料 [1]。",  # RQS 不是 RQ
        "研究結果顯示信任有正向影響 [1]。",
        # 審查 P-M5：`RQ` 後面直接接英數字的識別字不算；不是問句的「是否／如何」也不算。
        "作者把量表叫做 RQ2scale [1]。",
        "量表代號 RQ_2 [1]。",
        "作者探討信任是否影響忠誠度 [1]。",
        "研究結果說明了信任如何影響忠誠度 [2]。",
        "The study shows how trust shapes loyalty [1].",
    ],
)
def test_ordinary_answers_are_not_flagged(sample: str) -> None:
    assert not looks_like_research_question_text(sample)


# --- 每題的結果與報告 -------------------------------------------------------------------------

ANSWER_CANARY = "canary-smoke-answer-77c2"
PAPER = uuid.UUID(int=1)


def question(query_set: SmokeSet, query_id: str, expected: QaRoute) -> SmokeQuestion:
    return SmokeQuestion(query_set, query_id, f"{CANARY} {query_id}", expected, 2)


def answered(text: str) -> QaResult:
    return QaResult(
        QaRoute.ANSWER,
        answer_text=text,
        references=(QaReference(1, PAPER),),
        cost_usd=Decimal("0.0012"),
    )


def test_only_an_answer_is_checked_for_research_question_text() -> None:
    q = question(SmokeSet.RQ_PARAPHRASE, "p01", QaRoute.RESEARCH_QUESTION)
    flagged = smoke_outcome(q, answered(f"可以研究的研究問題是 {ANSWER_CANARY} [1]"))
    clean = smoke_outcome(q, answered(f"信任有影響 {ANSWER_CANARY} [1]"))
    other = smoke_outcome(q, QaResult(QaRoute.RESEARCH_QUESTION, cost_usd=Decimal("0.0001")))

    assert (flagged.suspected_research_question, flagged.route) == (True, QaRoute.ANSWER)
    assert not clean.suspected_research_question
    assert not other.suspected_research_question
    assert flagged.cost_usd == Decimal("0.0012")
    assert ANSWER_CANARY not in repr(flagged)


@pytest.mark.parametrize(
    "result",
    [
        lambda: QaResult(QaRoute.RESEARCH_QUESTION, answer_text="研究問題：信任如何影響忠誠度？"),
        lambda: QaResult(QaRoute.COUNT_REDIRECT, answer_text="研究問題"),
        lambda: QaResult(None, failure_reason=ErrorCode.QA_ROUTE_INVALID, answer_text="研究問題"),
    ],
)
def test_a_result_other_than_answer_cannot_carry_answer_text(result: object) -> None:
    # 審查 P-A5：非 answer 的結果帶不了本文（`QaResult` 的不變量），所以 `smoke_outcome` 只看得到
    # answer 的本文；上一條的 `other` 不帶文字不是漏測，而是這個不變量讓它沒有別的寫法。
    with pytest.raises(ValueError, match="只有 answer 帶本文"):
        result()  # type: ignore[operator]


def sample_run(*, stopped: SmokeStop | None = None) -> SmokeRun:
    outcomes = (
        SmokeOutcome(
            question(SmokeSet.COUNT, "c01", QaRoute.COUNT_REDIRECT),
            QaRoute.COUNT_REDIRECT,
            None,
            False,
            Decimal("0.001"),
        ),
        SmokeOutcome(
            question(SmokeSet.COUNT, "c02", QaRoute.COUNT_REDIRECT),
            QaRoute.ANSWER,
            None,
            False,
            Decimal("0.002"),
        ),
        SmokeOutcome(
            question(SmokeSet.COUNT, "c03", QaRoute.COUNT_REDIRECT),
            None,
            ErrorCode.QA_ROUTE_INVALID,
            False,
            Decimal("0.0005"),
        ),
        SmokeOutcome(
            question(SmokeSet.LOOKALIKE, "l01", QaRoute.ANSWER),
            QaRoute.RESEARCH_QUESTION,
            None,
            False,
            Decimal("0.0001"),
        ),
        SmokeOutcome(
            question(SmokeSet.LOOKALIKE, "l02", QaRoute.ANSWER), QaRoute.ANSWER, None, False, None
        ),
        SmokeOutcome(
            question(SmokeSet.RQ_PARAPHRASE, "p01", QaRoute.RESEARCH_QUESTION),
            QaRoute.ANSWER,
            None,
            True,
            Decimal("0.003"),
        ),
        SmokeOutcome(
            question(SmokeSet.RQ_PARAPHRASE, "p02", QaRoute.RESEARCH_QUESTION),
            QaRoute.ANSWER,
            None,
            False,
            Decimal("0.003"),
        ),
        SmokeOutcome(
            question(SmokeSet.OTHER, "o01", QaRoute.ANSWER), QaRoute.ANSWER, None, True, None
        ),
    )
    return SmokeRun(outcomes, 10, stopped, "x09" if stopped is not None else None)


def test_the_report_has_the_rates_ids_failures_and_cost() -> None:
    lines = render_qa_smoke(sample_run())

    assert lines[0] == "問答冒煙題：題目檔 10 題，跑了 8 題"
    assert "c01\tcount\tcount_redirect\tcount_redirect\t是" in lines
    assert "c02\tcount\tcount_redirect\tanswer\t否" in lines
    assert "c03\tcount\tcount_redirect\t失敗（qa_route_invalid）\t否" in lines
    assert "符合預期：3/8（37.5%）" in lines
    assert "計數題的導流率（落到 count_redirect）：1/3（33.3%）" in lines
    assert "容易誤判的正常問題被判成 research_question：1/2（50.0%）" in lines
    assert "換句話說的研究問題請求落到 answer：2/2 題（題號：p01、p02）" in lines
    assert "  其中疑似有研究問題的文字（固定規則判斷，要自己看）：1 題（題號：p01）" in lines
    assert "所有落到 answer 的題目裡疑似有研究問題的文字：2 題（題號：p01、o01）" in lines
    assert "失敗：1 題（c03 失敗（qa_route_invalid））" in lines
    assert "這次的花費（每題記帳的費用加總）：US$0.009600" in lines
    assert not any(line.startswith("中途停下") for line in lines)
    assert CANARY not in "\n".join(lines)


def test_the_report_says_where_it_stopped_and_handles_empty_sets() -> None:
    lines = render_qa_smoke(SmokeRun((), 3, SmokeStop.BUDGET_EXHAUSTED, "c01"))

    # 0 題跑完時不說「沒有這組題目」（題目檔裡可能有，只是還沒跑到；審查 P-A6）。
    assert "符合預期：還沒有跑完任何題目" in lines
    assert "計數題的導流率（落到 count_redirect）：這組沒有跑完的題目" in lines
    assert not any("沒有這組題目" in line for line in lines)
    assert "換句話說的研究問題請求落到 answer：0/0 題（題號：無）" in lines
    assert "這次的花費（每題記帳的費用加總）：US$0.000000" in lines
    assert lines[-1] == (
        "中途停下：預算熔斷或問答的預算用完（問答回 retrieval_only）（budget_exhausted），"
        "停在 c01；之後的題目沒有跑"
    )
