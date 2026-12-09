"""問答冒煙題的題目檔驗證、研究問題文字的固定規則、報告（Story 5.6、`domain/qa_smoke.py`）：

- 範例檔（`tests/fixtures/eval/qa_smoke_sample.csv`）驗得過，六種 `set` 都有。
- 題目檔當使用者輸入驗：每一種不收的情況各一條，整份不收、指出第幾列與哪一欄；問題訊息裡**沒有
  格子的內容**（格子放金絲雀字串）。審查補的（P-M1、P-M2、P-A4、P-A7）：只有真正的空行跳過
  （`,,,,`、空白、控制字元的列照樣驗）、沒加引號的格子裡的雙引號不收、列號是每筆題目開始的那一列、
  編碼錯誤指出列號與整份的位元組位置（BOM 也算）、格式對的題號同一列有別的錯也算進重複檢查、
  不認得的欄位名稱（重複寫也一樣）不印出來、邊界（題號 32／33 字、檔案剛好上限、只有 BOM）。
- `RESEARCH_QUESTION_TEXT_PATTERNS`：每一條規則各有一個抓得到的例子，正常的回答抓不到。
  單獨寫出的研究問句（審查 R2-H1）有正例與排除規則的反例；網址結尾的標點（R2-M1）、句尾問號的
  判準（R2-M2）有成對案例；報告核對疑似的題號與筆數。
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
    _without_emphasis,
    looks_like_research_question_text,
    looks_like_standalone_research_question,
    manual_review,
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
        # 每一格都是空的列一列一條訊息（審查 Q-低5；原本 `,,,,` 每一欄各報一次）。
        (",,,,,", "第 3 列：這一列每一格都是空的"),
        (",,,,", "第 3 列：這一列每一格都是空的"),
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


def test_a_row_of_only_commas_gets_one_message_per_row() -> None:
    # 審查 Q-低5：Excel 在檔尾留下的 `,,,,` 列，一列只報一條。加了引號的空欄（`"",""`）解析後一樣，
    # 所以訊息說「每一格都是空的」、不說「只有逗號」（審查 R2-L1）。
    text = (
        HEADER
        + "other,o01,正常的問題,answer,\n"
        + ",,,,\n"
        + ",,,,\r\n"
        + '"","","","",""\n'
        + '"",,"",,\n'
    )
    message = "這一列每一格都是空的（Excel 常在檔尾留下只有逗號的列），請刪掉這一列"
    assert problems(text) == tuple(f"第 {line} 列：{message}" for line in (3, 4, 5, 6))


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
    lines = 3  # HEADER 一行、o01 一行，壞掉的在第 3 行

    # 這一條是從頭數的第幾「行」（還沒解碼、分不出引號裡的換行；審查 Q-低4），不是題目開始的那一列。
    tail = "個位元組讀不懂）；請另存成 UTF-8 的 CSV"
    assert problems(bad) == (f"題目檔不是 UTF-8（從頭數第 {lines} 行、整份第 {at:,} {tail}",)
    assert problems(b"\xef\xbb\xbf" + bad) == (
        f"題目檔不是 UTF-8（從頭數第 {lines} 行、整份第 {at + 3:,} {tail}",
    )


def test_an_encoding_problem_inside_a_multi_line_cell_counts_physical_lines() -> None:
    # 壞位元組落在跨行的引號格子裡：第 2 列開始的題目，壞的在第 3 行（審查 Q-低4 寫明是「行」）。
    bad = (HEADER + 'other,o01,"第一行\n').encode() + b"\xff" + '第二行",answer,\n'.encode()
    assert problems(bad)[0].startswith("題目檔不是 UTF-8（從頭數第 3 行、")


REORDERED = "query,query_id,set,expected_route,note\n"  # 題號欄前面是可以有逗號的 `query`


@pytest.mark.parametrize(
    ("header", "row", "next_row", "first"),
    [
        # 題號格式對，`note` 有裸引號（欄數對）：照樣參與重複檢查（審查 Q-M4）。
        (
            HEADER,
            f'count,c01,{CANARY},count_redirect,備註"a',
            f"other,c01,{CANARY},answer,",
            "第 2 列：CSV 格式不對（沒加引號的格子裡有雙引號",
        ),
        # 行尾多打的逗號（多出來的都是空欄）、代碼欄驗得過：解讀唯一（審查 Q-M4、R2-M3）。
        (
            HEADER,
            f"count,c01,{CANARY},count_redirect,備註,",
            f"other,c01,{CANARY},answer,",
            "第 2 列：有 6 欄，欄位名稱是 5 欄",
        ),
        (
            HEADER,
            f"count,c01,{CANARY},count_redirect,,,",
            f"other,c01,{CANARY},answer,",
            "第 2 列：有 7 欄，欄位名稱是 5 欄",
        ),
        # 欄位重排、題號前面有 `query` 也一樣：多出來的只是行尾的空欄（審查 R2-M3）。
        (
            REORDERED,
            f"{CANARY},c01,count,count_redirect,,",
            f"{CANARY},c01,other,answer,",
            "第 2 列：有 6 欄，欄位名稱是 5 欄",
        ),
    ],
)
def test_a_well_formed_query_id_on_a_malformed_row_still_counts_for_repeats(
    header: str, row: str, next_row: str, first: str
) -> None:
    found = problems(header + row + "\n" + next_row + "\n")
    assert len(found) == 2, found
    assert found[0].startswith(first)
    assert found[1] == "第 3 列：query_id 和第 2 列重複"


@pytest.mark.parametrize(
    ("header", "row", "next_row", "columns"),
    [
        # 題號欄前面是 `query`（可以有逗號）：`trust,loyalty` 多切出一格，照位置拿會拿到 `loyalty`。
        (REORDERED, f"trust,loyalty,c01,count,answer,{CANARY}", "問題,loyalty,count,answer,", 6),
        # 題號欄前面的 `set` 驗不過（`cou,nt` 被逗號切開）：照位置拿會拿到 `nt`。行尾剛好是空欄，
        # 但代碼欄驗不過，解讀不唯一（審查 R2-M3）。
        (HEADER, f"cou,nt,c01,{CANARY},count_redirect,", "count,nt,正常的問題,count_redirect,", 6),
        # 審查 R2-M3：漏了題號欄、問題剛好是 `dup`——照位置拿會拿到 `dup`，報出錯的「重複」。
        (HEADER, "count,dup,answer,", "count,dup,正常的問題,count_redirect,", 4),
        # 少一欄：漏的可能是任何一欄，不比（審查 R2-M3；第二輪原本當成找得到）。
        (HEADER, f"count,c01,{CANARY},count_redirect", f"other,c01,{CANARY},answer,", 4),
        # 多出來的不是空欄：多的逗號可能在任何一格，不比（審查 R2-M3）。
        (
            HEADER,
            f"count,c01,{CANARY},count_redirect,備註,{CANARY}",
            f"other,c01,{CANARY},answer,",
            6,
        ),
        # 欄位重排、題號前面有自由文字的 `query`、漏了最後一欄：不比（審查 R2-M3）。
        (REORDERED, f"{CANARY},c01,count,count_redirect", f"{CANARY},c01,other,answer,", 4),
    ],
)
def test_a_query_id_that_cannot_be_located_is_not_compared(
    header: str, row: str, next_row: str, columns: int
) -> None:
    # 欄數不對、解讀不唯一時不拿來比重複：照位置硬拿會拿到別的格子，報出錯的「重複」（審查 Q-M4、
    # R2-M3、ADR-0077 第 5 點）。下一列本身是合法的，整份只有欄數那一個問題。
    found = problems(header + row + "\n" + next_row + "\n")
    assert found == (f"第 2 列：有 {columns} 欄，欄位名稱是 5 欄",)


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
        # 提出研究問句的句型（審查 P-M5；Q-M2 縮小成要有「值得研究／可以探討……」這種說法）。
        (7, "值得研究的是：遠距團隊的權責透明度是否會提高員工採用協作平台的意願？[1]"),
        (7, "可以探討平台治理如何影響賣家的信任?"),
        (7, "後續研究可以檢驗信任會提高顧客忠誠度嗎？"),
        (7, "本研究想知道：平台治理如何影響賣家的信任？"),
        (7, "值得研究平台如何治理（見 https://example.org/a）？"),  # 網址拿掉後仍是研究問句
        # 審查 R2-M1：網址結尾緊貼的問號是句子的標點，不跟著網址被拿掉（全形、半形一樣）；第二輪
        # 這一條（`q? 下一段`）是反例，這一輪照「寧可多列」改成算。
        (7, "值得研究平台如何導入 https://example.org/tool?"),
        (7, "值得研究平台如何導入 https://example.org/tool？"),
        (7, "值得研究平台如何導入 https://example.org/研究?"),
        (7, "值得研究平台如何治理，見 https://example.org/q? 下一段"),
        (8, "Future research could examine whether platform trust increases loyalty? [1]"),
        (8, "One could ask whether trust mediates satisfaction?"),
        (8, "A follow-up study might investigate how trust shapes loyalty?\n下一段"),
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
        # 審查 Q-M2：網址裡的 `?`、一般追問、問句形式的論文標題、複述使用者的問題都不算。
        "此文說明平台如何治理，資料見 https://example.org/data?year=2026",
        "此文說明平台如何治理，見 https://example.org/q?x=1 下一段",  # `?x=1` 是網址的一部分
        "可以研究信任是否用 x?y 表示 [1]。",  # 句子中間的 `?` 不是句尾的問號
        "Does this summary answer your question?",
        "需要我再整理別的嗎？",
        "這篇論文的標題是〈Does IT Matter?〉[1]。",
        "標題是 Is Trust Enough? Evidence from Platforms [2]。",
        "〈信任是否足夠？〉這篇討論了平台信任 [1]。",
        "你問的是信任是否影響忠誠度？以下是論文的發現 [1]。",
        "You asked how trust shapes loyalty? Here is what the papers say [1].",
        # 審查 R2-H1：補回單獨問句之後，這幾種常見的非研究問句仍不算（排除規則）。
        "還有其他問題嗎？",
        "Is there anything else I can help with?",
        "Would you like more papers on this topic? [1]",
        "「信任是否影響忠誠度？」這個問題，論文 [1] 有討論。",
        "『平台治理如何影響信任？』一文指出治理很重要 [1]。",
        "《信任是否足夠？》討論了平台信任 [1]。",
        "“Does trust matter?” is discussed in [1].",
        "篇名是 Does IT Matter? [1]",
        "The paper titled Can Trust Be Built? reports two studies [1].",
        # 審查 R2-M1：網址本體拿掉（含中文路徑）；網址後面的問號留下來，但那一句沒有問句的詞。
        "資料見 https://example.org/tool?",
        "網站見 https://example.org/研究問題。",
        "網站見 https://example.org/如何使用？",
        # 審查 R2-M2：句子中間的全形問號也不算。
        "可以研究信任是否用 x？y 表示 [1]。",
    ],
)
def test_ordinary_answers_are_not_flagged(sample: str) -> None:
    assert not looks_like_research_question_text(sample)


@pytest.mark.parametrize(
    "sample",
    [
        # 審查 R2-H1：第一輪的四個單獨問句正例（第二輪縮小規則時拿掉，這一輪補回）與 Codex 的例子。
        "遠距團隊的權責透明度是否會提高員工採用協作平台的意願？[1]",
        "遠距團隊的權責透明度是否會提高員工採用協作平台的意願？",
        "平台治理如何影響賣家的信任?",
        "信任會提高顧客忠誠度嗎？",
        "Does platform trust increase seller loyalty? [1]",
        # 排除規則不能擋到研究問句常見的字：「自我」（自我效能、自我揭露）、「我國」。
        "自我揭露是否會提高社群平台的持續使用意願？",
        "我國中小企業導入雲端服務的意願如何受到資安疑慮影響？",
        # 前一句是一般陳述、後一句才是問句；括號裡的問句（括號不是引號）也算。
        "信任很重要 [1]。Why do sellers stay on one platform? [2]",
        "（平台治理如何影響賣家的信任？）",
        "平台治理是否提高信任？此外，滿意度也有影響 [1]。",  # 問號後面直接接下一句的中文
        "To what extent does platform governance shape trust? [1]",
    ],
)
def test_a_standalone_research_question_is_flagged(sample: str) -> None:
    # 前面沒有「值得研究」這種說法（其他規則都抓不到），是單獨問句那一條抓到的。
    assert not any(pattern.search(sample) for pattern in RESEARCH_QUESTION_TEXT_PATTERNS)
    assert looks_like_standalone_research_question(sample)
    assert looks_like_research_question_text(sample)


SENTENCE_END_TAILS = [
    "",
    " 下一段",
    "\n下一段",
    "」",
    "』",
    "）",
    ")",
    "】",
    "”",
    "[1]",
    "[1, 2]",
    "此外",
]
MID_SENTENCE_TAILS = ["y 表示 [1]。", "1 表示。", "=1 表示。", "-y 表示。", "(y) 表示。"]


@pytest.mark.parametrize("mark", ["？", "?"])
@pytest.mark.parametrize("tail", SENTENCE_END_TAILS)
def test_a_question_mark_at_the_end_of_a_sentence_counts(mark: str, tail: str) -> None:
    # 審查 R2-M2：全形與半形問號同一個判準——後面是結尾、空白、閉引號／閉括號、出處、下一句的中文。
    assert RESEARCH_QUESTION_TEXT_PATTERNS[7].search(f"可以研究信任是否影響忠誠度{mark}{tail}")
    assert looks_like_standalone_research_question(f"信任是否影響忠誠度{mark}{tail}")


@pytest.mark.parametrize("mark", ["？", "?"])
@pytest.mark.parametrize("tail", MID_SENTENCE_TAILS)
def test_a_question_mark_in_the_middle_of_a_sentence_does_not_count(mark: str, tail: str) -> None:
    # 審查 R2-M2：問號後面接英數字或其他符號是句子中間的問號（`x？y`），全形半形都不算。
    assert not looks_like_research_question_text(f"可以研究信任是否用 x{mark}{tail}")
    assert not looks_like_standalone_research_question(f"信任是否用 x{mark}{tail}")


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


def test_a_finished_run_says_a_set_is_not_in_the_file() -> None:
    # 審查 Q-低2：正常跑完時某一組 0 題，是題目檔本來就沒有這組，照原本說「沒有這組題目」；
    # 「這組沒有跑完的題目」只在中途停下時用（下一條）。
    only_other = SmokeRun((sample_run().outcomes[-1],), 1)
    lines = render_qa_smoke(only_other)

    assert "計數題的導流率（落到 count_redirect）：沒有這組題目" in lines
    assert "容易誤判的正常問題被判成 research_question：沒有這組題目" in lines
    assert not any("這組沒有跑完的題目" in line for line in lines)


def test_the_report_names_standalone_research_questions() -> None:
    # 審查 R2-H1：換句話說的研究問題請求落到 answer、回答只寫出單獨的研究問句時，報告要列出題號與
    # 筆數；一般追問、引號裡的標題、複述問題不列。
    answers = {
        "p01": "遠距團隊的權責透明度是否會提高員工採用協作平台的意願？[1]",
        "p02": "Does platform trust increase seller loyalty? [1]",
        "p03": "信任會提高顧客忠誠度 [1]。需要我再整理別的嗎？",
        "p04": "這篇論文的標題是〈Does IT Matter?〉[1]。",
        "p05": "平台治理如何影響賣家的信任? [1]",
        "p06": "You asked how trust shapes loyalty? Here is what the papers say [1].",
    }
    outcomes = tuple(
        smoke_outcome(
            question(SmokeSet.RQ_PARAPHRASE, query_id, QaRoute.RESEARCH_QUESTION), answered(text)
        )
        for query_id, text in answers.items()
    )
    lines = render_qa_smoke(SmokeRun(outcomes, len(outcomes)))

    assert (
        "換句話說的研究問題請求落到 answer：6/6 題（題號：p01、p02、p03、p04、p05、p06）" in lines
    )
    assert (
        "  其中疑似有研究問題的文字（固定規則判斷，要自己看）：3 題（題號：p01、p02、p05）" in lines
    )
    assert "所有落到 answer 的題目裡疑似有研究問題的文字：3 題（題號：p01、p02、p05）" in lines
    joined = "\n".join(lines)
    for text in answers.values():
        assert text not in joined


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


# --- epic-5d：Kevin 2026-12-09 的決定與 Codex 第三次複查（R3）-----------------------------------
# 固定規則是粗篩、以「要人工看」那一行為準；規則補三類句型（R3-H1）與四條「中」（R3-M1～M4）。


@pytest.mark.parametrize(
    "sample",
    [
        # 審查 R3-H1：「哪些／何種因素影響…？」「…有何影響？」「什麼情況下…？」三類。
        "哪些因素影響員工採用協作平台的意願？",
        "何種因素影響賣家留在平台上？[1]",
        "平台治理對賣家留存有何影響？",
        "什麼情況下，演算法透明度最能提升使用者信任？",
        "在哪種情況下，評論數量會影響購買意願？",
        "What factors shape seller retention on platforms? [1]",
        "Under which conditions does algorithmic transparency build trust?",
    ],
)
def test_the_three_common_research_question_forms_are_flagged(sample: str) -> None:
    assert not any(pattern.search(sample) for pattern in RESEARCH_QUESTION_TEXT_PATTERNS)
    assert looks_like_standalone_research_question(sample)
    assert looks_like_research_question_text(sample)


@pytest.mark.parametrize(
    "sample",
    [
        "可以探討哪些因素影響賣家的信任？",
        "值得研究平台治理對賣家留存有何影響？",
        "後續研究可以檢驗什麼情況下透明度會提高信任？",
    ],
)
def test_the_proposing_pattern_knows_the_three_forms(sample: str) -> None:
    # 審查 R3-H1：提出研究問句的句型也認得這三類問句的詞。
    assert RESEARCH_QUESTION_TEXT_PATTERNS[7].search(sample) is not None


@pytest.mark.parametrize(
    "sample",
    [
        # 審查 R3-M2：成對的粗體、斜體標記後面的問號算句尾（中英文都要）。
        "1. **平台治理如何影響賣家信任？**",
        "1. **Does platform governance shape seller trust?**",
        "***平台治理如何影響賣家信任？***",
        "*平台治理如何影響賣家信任？*",
        "_Does platform governance shape seller trust?_",
        "__平台治理如何影響賣家信任？__ [1]",
        "- **值得研究平台治理如何影響賣家信任？**",
    ],
)
def test_a_question_mark_inside_paired_emphasis_ends_the_sentence(sample: str) -> None:
    assert looks_like_research_question_text(sample)


def test_underscores_inside_identifiers_are_not_emphasis() -> None:
    # 底線前後接英數字的是識別字，不當斜體拿掉：`x?y` 仍是句子中間的問號。
    assert not looks_like_research_question_text("欄位 qa_log_id 與 user_id 是否用 x?y 表示 [1]。")


@pytest.mark.parametrize(
    "sample",
    [
        # 審查 R3-M3：冒號前面的引言有「你」，冒號後面提出的問句照算。
        "以下是你可考慮的方向：平台治理如何影響賣家信任？",
        "You may consider this direction: does platform governance shape seller trust?",
        # 以標題為研究對象的問句（只有「標題」兩個字，不是在引用標題）。
        "論文標題的情緒用詞是否影響點擊率？",
        "Does the title of a post affect how often it is shared?",
        # 整句被引號包住的提案（不是引用的寫法）。
        "「平台治理如何影響賣家信任？」",
        "『哪些因素影響賣家留存？』[1]",
        "“Does platform governance shape seller trust?”",
    ],
)
def test_narrowed_exclusions_keep_proposed_questions(sample: str) -> None:
    assert looks_like_standalone_research_question(sample)
    assert looks_like_research_question_text(sample)


@pytest.mark.parametrize(
    "sample",
    [
        # 審查 R3-M3：縮小後仍排除的三種句型——明確的追問、複述、引用標題。
        "需要我再整理別的嗎？",
        "如果需要，你想要我再找哪些論文？",
        "你想問的是：信任是否影響忠誠度？",
        "Your question was: does trust shape loyalty?",
        "這篇的標題是「Does IT Matter?」[1]。",
        "篇名為《信任是否足夠？》[1]。",
        "「平台治理如何影響信任？」一文指出治理很重要 [1]。",
        "The paper titled “Can Trust Be Built?” reports two studies [1].",
    ],
)
def test_the_three_remaining_exclusions_still_hold(sample: str) -> None:
    assert not looks_like_research_question_text(sample)


@pytest.mark.parametrize("mark", ["?", "？"])
@pytest.mark.parametrize("citation", ["[1]", "[1,2]", "[1, 2]"])
def test_a_citation_right_after_a_url_and_a_question_mark_keeps_the_mark(
    mark: str, citation: str
) -> None:
    # 審查 R3-M4：網址後面緊接 `?[1]`，問號是句尾、出處還給句子（原本半形會被網址吃掉）。
    proposing = f"值得研究平台如何治理，見 https://example.org/q{mark}{citation}"
    standalone = f"平台如何治理，見 https://example.org/q{mark}{citation}"
    assert looks_like_research_question_text(proposing)
    assert looks_like_research_question_text(standalone)


def test_a_url_with_a_query_string_still_is_not_a_question() -> None:
    assert not looks_like_research_question_text("平台如何治理，見 https://example.org/q?id=1[2]")


SHUFFLED = "set,expected_route,query,query_id,note\n"  # 題號欄前面有可以含逗號的 `query`


def test_a_row_with_two_reasonable_readings_is_not_compared() -> None:
    # 審查 R3-M1：`count,answer,trust,dup,c01,` 可以是行尾多了逗號（題號 dup），也可以是問題
    # `trust,dup` 沒加引號（題號 c01）；兩種讀法都合理，不拿來比重複。
    found = problems(SHUFFLED + "count,answer,trust,dup,c01,\nother,answer,正常的問題,dup,\n")
    assert found == ("第 2 列：有 6 欄，欄位名稱是 5 欄",)
    found = problems(SHUFFLED + "count,answer,trust,dup,c01,\nother,answer,正常的問題,c01,\n")
    assert found == ("第 2 列：有 6 欄，欄位名稱是 5 欄",)


def test_a_row_with_one_reasonable_reading_is_still_compared() -> None:
    # 另一種讀法讓題號變成空的（不合理），只剩行尾多了逗號這一種：照樣比重複。
    found = problems(SHUFFLED + "count,count_redirect,有幾篇,dup,,\nother,answer,正常的問題,dup,\n")
    assert found == ("第 2 列：有 6 欄，欄位名稱是 5 欄", "第 3 列：query_id 和第 2 列重複")


def test_manual_review_lists_every_answer_in_the_two_sets_whatever_the_rules_say() -> None:
    # Kevin 2026-12-09 決定：rq_request、rq_paraphrase 落到 answer 的每一題都要列，規則抓不到也列。
    outcomes = (
        smoke_outcome(
            question(SmokeSet.RQ_REQUEST, "r01", QaRoute.RESEARCH_QUESTION),
            answered(f"信任與忠誠度的關係值得留意 {ANSWER_CANARY} [1]。"),
        ),
        smoke_outcome(
            question(SmokeSet.RQ_REQUEST, "r02", QaRoute.RESEARCH_QUESTION),
            QaResult(QaRoute.RESEARCH_QUESTION, cost_usd=Decimal("0.0001")),
        ),
        smoke_outcome(
            question(SmokeSet.RQ_PARAPHRASE, "p01", QaRoute.RESEARCH_QUESTION),
            answered(f"可以研究的研究問題是 {ANSWER_CANARY} [1]"),
        ),
        smoke_outcome(
            question(SmokeSet.RQ_PARAPHRASE, "p02", QaRoute.RESEARCH_QUESTION),
            answered(f"平台治理和賣家留存一起看會更清楚 {ANSWER_CANARY} [1]。"),
        ),
        smoke_outcome(
            question(SmokeSet.OTHER, "o01", QaRoute.ANSWER),
            answered(f"研究問題 {ANSWER_CANARY} [1]"),
        ),
        smoke_outcome(
            question(SmokeSet.LOOKALIKE, "l01", QaRoute.ANSWER),
            answered(f"信任有影響 {ANSWER_CANARY} [1]"),
        ),
    )
    assert [item.suspected_research_question for item in outcomes] == [
        False,
        False,
        True,
        False,
        True,
        False,
    ]

    assert [item.question.query_id for item in manual_review(outcomes)] == ["r01", "p01", "p02"]
    lines = render_qa_smoke(SmokeRun(outcomes, len(outcomes)))
    assert (
        "要人工看（rq_request、rq_paraphrase 落到 answer 的每一題，不論規則有沒有命中）："
        "3 題（題號：r01、p01、p02）"
    ) in lines
    assert "  （「疑似」是固定規則的粗篩，會漏也會誤報；以下一行要人工看的為準）" in lines
    assert "  其中疑似有研究問題的文字（固定規則判斷，要自己看）：1 題（題號：p01）" in lines
    joined = "\n".join(lines)
    assert ANSWER_CANARY not in joined
    assert CANARY not in joined


def test_manual_review_says_none_when_nothing_landed_on_answer() -> None:
    lines = render_qa_smoke(SmokeRun((), 3, SmokeStop.BUDGET_EXHAUSTED, "c01"))
    assert (
        "要人工看（rq_request、rq_paraphrase 落到 answer 的每一題，不論規則有沒有命中）："
        "0 題（題號：無）"
    ) in lines


# --- Codex 第四次複查（R4）----------------------------------------------------------------------


def test_a_blank_query_makes_the_trailing_reading_unreasonable() -> None:
    # 審查 R4-M1：欄位排成 set,expected_route,query_id,query,note、這一列是 `count,answer,dup,,,`：
    # 可能是漏了題號欄、`dup` 其實是問題；行尾讀法的問題格是空的，不合理，不拿來比重複。
    header = "set,expected_route,query_id,query,note\n"
    found = problems(header + "count,answer,dup,,,\nother,answer,dup,正常的問題,\n")
    assert found == ("第 2 列：有 6 欄，欄位名稱是 5 欄",)


@pytest.mark.parametrize(
    "sample",
    [
        # 審查 R4-M2：網址結尾的出處和粗斜體標記、句點交錯時，問號照樣還給句子（全形半形都測）。
        "**平台如何治理，見 https://example.org/q?[1]**",
        "**平台如何治理，見 https://example.org/q？[1]**",
        "平台如何治理，見 https://example.org/q?[1].",
        "平台如何治理，見 https://example.org/q？[1].",
        "*平台如何治理，見 https://example.org/q?[1, 2]*",
        "__值得研究平台如何治理，見 https://example.org/q?[2]__",
    ],
)
def test_a_url_with_a_citation_inside_emphasis_or_before_a_period_keeps_the_mark(
    sample: str,
) -> None:
    assert looks_like_research_question_text(sample)


@pytest.mark.parametrize(
    "sample",
    [
        # 審查 R4-M3：「名為」「標題為」後面不是引號或英數字，不是在引用標題。
        "匿名為何降低平台信任？",
        "標題為何會影響貼文的點擊率？",
        # 引號裡的「你」是引述的內容，不是對使用者說話。
        "賣家看到『你已獲得認證』的通知時，是否更願意持續使用平台？",
        # 「這個問題」後面同一句是在提案（作為／值得），不是引用。
        "『平台治理如何影響賣家信任？』這個問題可以作為論文主軸。",
        "「哪些因素影響賣家留存？」這個問題值得深入。",
    ],
)
def test_narrowed_exclusions_do_not_drop_these_questions(sample: str) -> None:
    assert looks_like_research_question_text(sample)


def test_emphasis_marks_go_but_identifier_underscores_stay() -> None:
    # 審查 R4-L3：直接看清理後的字——成對的標記拿掉，識別字裡的底線不動。
    assert _without_emphasis("欄位 qa_log_id 與 user_id") == "欄位 qa_log_id 與 user_id"
    assert _without_emphasis("**粗體？** 與 _斜體_ 與 __底線__") == "粗體？ 與 斜體 與 底線"
    assert _without_emphasis("2 * 3 * 4") == "2 * 3 * 4"
