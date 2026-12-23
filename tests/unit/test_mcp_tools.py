"""AI 助理接口的說明、參數檢查、結果的樣子與句子（`mcp_tools.py`，Story 15.1、ADR-0084）。"""

import json
import re
import uuid
from dataclasses import replace
from typing import Any

import pytest

from radar.config import load_domain_config, load_taxonomy
from radar.domain.local_api import (
    LocalApiError,
    LocalApiProblem,
    LocalCitation,
    LocalClassification,
    LocalPaper,
    LocalPaperRow,
    LocalQaReply,
)
from radar.domain.qa import QaRoute
from radar.entrypoints.cli import mcp_tools
from radar.entrypoints.cli.mcp_tools import ASK, READ, SEARCH, TOOLS, Names, ToolInputError
from tests.database import ROOT

WEB_TEXT = ROOT / "web" / "src" / "i18n" / "zh-TW"
ENVIRON = {"RADAR_CONFIG_DIR": str(ROOT / "config")}
NAMES = Names(load_domain_config(ENVIRON).journals, load_taxonomy(ENVIRON))
MAX_LENGTH = 500
PAPER = uuid.UUID("aaaaaaaa-0000-4000-8000-000000000001")

ROW = LocalPaperRow(
    paper_id=PAPER,
    title="Made-up trust title",
    authors=("A. One", "B. Two", "C. Three"),
    author_count=5,
    publication_year=2024,
    journal="misq",
    journal_issn_l="0276-7783",
    doi="10.9999/local.1",
    has_abstract=True,
)
FULL = LocalPaper(
    paper_id=PAPER,
    title="Made-up trust title",
    authors=("A. One",),
    publication_year=2024,
    journal=None,
    journal_issn_l="0276-7783",
    volume=None,
    issue=None,
    first_page=None,
    last_page=None,
    doi=None,
    abstract=None,
    zh_summary=None,
    classification=None,
)


def reply(route: QaRoute, **changes: Any) -> LocalQaReply:
    fields: dict[str, Any] = {
        "answer": None,
        "citations": (),
        "dropped_citations": None,
        "topic_key": None,
        "remaining_questions": 3,
    }
    return LocalQaReply(route=route, **(fields | changes))


def web_text(name: str, *path: str) -> str:
    node: Any = json.loads((WEB_TEXT / f"{name}.json").read_text(encoding="utf-8"))
    for key in path:
        node = node[key]
    assert isinstance(node, str)
    return node


# --- 句子 ---------------------------------------------------------------------------------------


def test_sentences_shared_with_the_web_are_the_same() -> None:
    scope = web_text("search", "search", "scope", "tracked")

    assert web_text("qa", "qa", "month", "message") == mcp_tools.MONTH_LIMIT
    assert web_text("qa", "qa", "failed", "message") == mcp_tools.QA_FAILED
    assert web_text("search", "search", "none", "message") == mcp_tools.NO_PAPERS_FOUND
    not_found = web_text("qa", "qa", "notFound", "message")
    assert not_found.replace("{{scope}}", scope) == mcp_tools.NOT_FOUND


def test_every_problem_has_its_own_plain_sentence() -> None:
    sentences = {
        problem: mcp_tools.problem_sentence(LocalApiError(problem)) for problem in LocalApiProblem
    }

    assert len(set(sentences.values())) == len(LocalApiProblem)
    for problem, sentence in sentences.items():
        assert re.search(r"[\u4e00-\u9fff]", sentence), problem
        assert not sentence.endswith("。"), problem
        assert "＝" not in sentence, problem
        assert problem.value not in sentence


def test_the_origin_sentence_names_the_two_accepted_addresses() -> None:
    sentence = mcp_tools.problem_sentence(LocalApiError(LocalApiProblem.ORIGIN_REJECTED))

    # 埠由產品的設定帶出來；這裡只看兩種主機都有寫。
    assert re.findall(r"http://([\w.]+):\d+", sentence) == ["127.0.0.1", "localhost"]


def test_a_question_that_may_be_recorded_says_so() -> None:
    error = LocalApiError(LocalApiProblem.RESPONSE_INVALID, maybe_recorded=True)
    plain = mcp_tools.problem_sentence(LocalApiError(LocalApiProblem.RESPONSE_INVALID))

    assert mcp_tools.problem_sentence(error) == f"{plain}。{mcp_tools.MAYBE_RECORDED}"
    assert "可能已經記了一筆" in mcp_tools.MAYBE_RECORDED


# --- 工具與參數 ---------------------------------------------------------------------------------


def test_each_tool_takes_one_text_and_has_no_scope() -> None:
    assert {name: tool.parameter for name, tool in TOOLS.items()} == {
        "search_papers": "query",
        "read_paper": "paper_id",
        "ask_question": "question",
    }
    for tool in TOOLS.values():
        schema = tool.input_schema(max_length=37)
        description = schema["properties"][tool.parameter].pop("description")
        assert schema == {
            "type": "object",
            "properties": {tool.parameter: {"type": "string"}},
            "required": [tool.parameter],
            "additionalProperties": False,
        }
        # 上限的數字從設定帶進來；論文編號沒有上限。
        assert re.findall(r"\d+", description) == ([] if tool is READ else ["37"])
        assert "{" not in description


def test_the_question_tool_says_what_it_leaves_behind() -> None:
    assert "問答紀錄記一筆" in ASK.description
    assert "算進每日題數" in ASK.description
    for route in QaRoute:
        assert route.value in ASK.description
    # 今天的題數用完時沒有 `route`；出處沒有標題時去哪裡查。
    assert "只有 daily_limit_reached，沒有 route" in ASK.description
    assert "沒有標題的出處用 read_paper 查，不要自己補" in ASK.description


def test_the_search_tool_says_what_is_left_out() -> None:
    # 匯入的論文剛好在追蹤的期刊裡時會出現，所以不能說「匯入的都不在裡面」。
    assert "成員的私人論文與手填的書目不在裡面" in SEARCH.description
    assert "匯入" not in SEARCH.description


@pytest.mark.parametrize("tool", TOOLS.values(), ids=lambda tool: tool.name)
@pytest.mark.parametrize(
    "arguments",
    [
        None,
        {},
        {"scope": "lab"},
        {"text": "canary-argument"},
        {"{parameter}": "canary-argument", "scope": "lab"},
        {"{parameter}": 7},
        {"{parameter}": None},
        {"{parameter}": ["canary-argument"]},
        {"{parameter}": {"scope": "lab"}},
    ],
)
def test_anything_but_that_one_text_is_refused(
    tool: mcp_tools.Tool, arguments: dict[str, Any] | None
) -> None:
    given = arguments and {
        key.replace("{parameter}", tool.parameter): value for key, value in arguments.items()
    }

    with pytest.raises(ToolInputError) as caught:
        mcp_tools.read_argument(tool, given, max_length=MAX_LENGTH)

    assert str(caught.value) == f"參數不對，這個工具只收一個文字參數 {tool.parameter}"


@pytest.mark.parametrize("tool", [SEARCH, ASK], ids=lambda tool: tool.name)
@pytest.mark.parametrize(
    ("text", "sentence"),
    [
        ("", mcp_tools.EMPTY_TEXT),
        ("  \u3000 ", mcp_tools.EMPTY_TEXT),
        ("問" * 501, "內容太長，最多 500 個字"),
        ("第一行\n第二行", mcp_tools.REJECTED_CHARACTER),
        ("藏字\u202e", mcp_tools.REJECTED_CHARACTER),
        ("壞字\ud800", mcp_tools.REJECTED_CHARACTER),
    ],
)
def test_text_the_server_would_refuse_is_stopped_here(
    tool: mcp_tools.Tool, text: str, sentence: str
) -> None:
    with pytest.raises(ToolInputError) as caught:
        mcp_tools.read_argument(tool, {tool.parameter: text}, max_length=MAX_LENGTH)

    assert str(caught.value) == sentence
    assert caught.value.__cause__ is None
    assert caught.value.__context__ is None


def test_accepted_text_keeps_its_words() -> None:
    longest = "問" * 500

    assert mcp_tools.read_argument(ASK, {"question": longest}, max_length=MAX_LENGTH) == longest
    assert mcp_tools.read_argument(SEARCH, {"query": " trust "}, max_length=MAX_LENGTH) == "trust"
    # 編號的格式不在這裡判斷：和不存在要是同一句。
    assert mcp_tools.read_argument(READ, {"paper_id": "../qa"}, max_length=MAX_LENGTH) == "../qa"


# --- 結果 ---------------------------------------------------------------------------------------


def test_search_rows_show_the_journal_name() -> None:
    result = mcp_tools.search_result([ROW], NAMES)

    assert result == {
        "note": mcp_tools.DATA_NOTE,
        "papers": [
            {
                "paper_id": str(PAPER),
                "title": "Made-up trust title",
                "authors": ["A. One", "B. Two", "C. Three"],
                "author_count": 5,
                "year": 2024,
                "journal": "MIS Quarterly",
                "doi": "10.9999/local.1",
                "has_abstract": True,
            }
        ],
    }
    assert next(iter(result)) == "note"


def test_no_rows_says_so() -> None:
    assert mcp_tools.search_result([], NAMES) == {
        "note": mcp_tools.DATA_NOTE,
        "message": "找不到相關的論文",
        "papers": [],
    }


def test_names_fall_back_to_the_code_then_the_issn() -> None:
    assert NAMES.journal("not_in_config", "1234-5678") == "not_in_config"
    assert NAMES.journal(None, "1234-5678") == "1234-5678"
    assert NAMES.journal(None, None) is None
    assert NAMES.topic("not_in_config") == "not_in_config"
    assert NAMES.method("not_in_config") == "not_in_config"


def test_what_is_not_there_yet_is_said_plainly() -> None:
    paper = mcp_tools.paper_result(FULL, NAMES)["paper"]

    assert paper["abstract"] is None
    assert paper["journal"] == "0276-7783"
    assert paper["zh_summary"] == {"ready": False, "message": "還沒有中文重點"}
    assert paper["classification"] == {"ready": False, "message": "還沒有分類"}


def test_classification_shows_names() -> None:
    taxonomy = load_taxonomy(ENVIRON)
    topic, method = taxonomy.topics[0], taxonomy.methods[0]
    labels = LocalClassification(topics=(topic.key, "gone_topic"), methods=(method.key,))
    paper = mcp_tools.paper_result(replace(FULL, classification=labels), NAMES)["paper"]

    assert paper["classification"] == {
        "ready": True,
        "topics": [topic.name, "gone_topic"],
        "methods": [method.name],
    }


def test_a_citation_without_a_paper_keeps_its_number() -> None:
    other = uuid.UUID(int=2)
    asked = reply(
        QaRoute.ANSWER,
        answer="信任有影響 [1][2]",
        citations=(LocalCitation(1, PAPER), LocalCitation(2, other)),
        dropped_citations=1,
    )

    assert mcp_tools.answer_result(asked, {PAPER: FULL}, NAMES) == {
        "note": mcp_tools.DATA_NOTE,
        "route": "answer",
        "answer": "信任有影響 [1][2]",
        "citations": [
            {
                "number": 1,
                "paper_id": str(PAPER),
                "title": "Made-up trust title",
                "year": 2024,
                "journal": "0276-7783",
            },
            {"number": 2, "paper_id": str(other)},
        ],
        "dropped_citations": 1,
        "remaining_questions": 3,
    }


def test_the_three_answers_without_text() -> None:
    note = {"note": mcp_tools.DATA_NOTE}
    taxonomy = load_taxonomy(ENVIRON)
    topic = next(item.name for item in taxonomy.topics if item.key == "e_commerce")

    assert mcp_tools.no_answer_result(reply(QaRoute.NOT_FOUND), NAMES) == note | {
        "route": "not_found",
        "message": mcp_tools.NOT_FOUND,
        "remaining_questions": 3,
    }
    assert mcp_tools.no_answer_result(
        reply(QaRoute.COUNT_REDIRECT, topic_key="e_commerce"), NAMES
    ) == note | {
        "route": "count_redirect",
        "message": mcp_tools.COUNT_REDIRECT,
        "topic_key": "e_commerce",
        "topic": topic,
        "remaining_questions": 3,
    }
    assert mcp_tools.no_answer_result(reply(QaRoute.COUNT_REDIRECT), NAMES) == note | {
        "route": "count_redirect",
        "message": mcp_tools.COUNT_REDIRECT,
        "remaining_questions": 3,
    }
    assert mcp_tools.no_answer_result(
        reply(QaRoute.RESEARCH_QUESTION, remaining_questions=None), NAMES
    ) == note | {
        "route": "research_question",
        "message": mcp_tools.RESEARCH_QUESTION,
        "remaining_questions": "不知道",
    }
    for route in (QaRoute.ANSWER, QaRoute.RETRIEVAL_ONLY):
        with pytest.raises(ValueError, match="有自己的結果"):
            mcp_tools.no_answer_result(reply(route), NAMES)


def test_the_month_limit_with_and_without_papers() -> None:
    base = {
        "note": mcp_tools.DATA_NOTE,
        "route": "retrieval_only",
        "message": mcp_tools.MONTH_LIMIT,
        "remaining_questions": 3,
    }
    used_up = reply(QaRoute.RETRIEVAL_ONLY)

    papers = mcp_tools.search_result([ROW], NAMES)["papers"]
    assert mcp_tools.month_limit_result(used_up, [ROW], NAMES) == base | {"papers": papers}
    assert mcp_tools.month_limit_result(used_up, [], NAMES) == base | {
        "papers": [],
        "search_message": "找不到相關的論文",
    }
    assert mcp_tools.month_limit_result(used_up, "搜尋暫時不能用", NAMES) == base | {
        "search_message": "相關論文這次沒有找成功：搜尋暫時不能用"
    }


def test_hidden_characters_are_removed_everywhere_but_line_breaks_stay() -> None:
    dirty = (
        "a\x00b\x1bc\x85d\u202ee\u2066f\u200fg\U000e0041h\ti\nj\U000e0100k\U000e01efl\u2028m\u2029n"
    )
    clean = "abcdefgh\ti\njkl\nm\nn"

    paper = mcp_tools.paper_result(
        replace(FULL, title=dirty, authors=(dirty,), abstract=dirty, volume=dirty), NAMES
    )["paper"]
    assert (paper["title"], paper["authors"], paper["abstract"], paper["volume"]) == (
        clean,
        [clean],
        clean,
        clean,
    )
    row = mcp_tools.search_result([replace(ROW, title=dirty, doi=dirty)], NAMES)["papers"][0]
    assert (row["title"], row["doi"]) == (clean, clean)
    answer = reply(QaRoute.ANSWER, answer=dirty, citations=(LocalCitation(1, PAPER),))
    assert mcp_tools.answer_result(answer, {}, NAMES)["answer"] == clean
    # 一般的字、表情符號與組合用的字（零寬連接字、一般的變體選擇符）不動。
    for kept in ("中文 é 👩‍🔬 “quote”", "\u2764\ufe0f\u200d\U0001f525", "\U000e00ff\U000e01f0"):
        assert mcp_tools.clean(kept) == kept
