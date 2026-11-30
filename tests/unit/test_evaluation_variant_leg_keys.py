"""`--variant` 的兩條腿權重與全文檢索腿比對方式（`vector_weight`、`text_weight`、`text_match`；
epic-4c PR B、ADR-0067、ADR-0066 決定第 4 點）：不連資料庫。

- 三個鍵套到 `RetrievalConfig`、覆蓋值記驗證後的值、報告標題與 `eval_run.settings` 的寫法。
- 每一種不收的情況（訊息指出第幾組、哪個鍵；值照 `RetrievalConfig` 的規則驗、訊息不帶原值）；兩個
  權重都是 0 的訊息指出組別與兩個鍵。
- 一組裡有一段寫錯時不多報「整份設定不合規則」的假錯（審查 A 新問題 5）；`Decimal` 讀不懂的字列成
  問題、不當掉（審查 A 新問題 6）。

設定值與指示文字都是測試自己編的。
"""

from decimal import Decimal

import pytest

from radar.domain.evaluation import (
    EvalVariantError,
    eval_run_settings_json,
    parse_eval_variants,
    variant_heading,
)
from radar.domain.retrieval import TextMatch
from tests.unit.test_evaluation_variants import (
    EMBEDDING,
    KNOWN_KEYS,
    RETRIEVAL,
    _with_decimal_key,
    expected_values,
    variant_problems,
)

RULES = "不符合 config/retrieval.yaml 的規則"
BOTH_ZERO = (
    "第 1 組：套用後 config/retrieval.yaml 整份不合規則："
    "vector_weight 與 text_weight 不能都是 0（至少要留一條腿）"
)


def test_leg_weights_and_text_match_are_applied_to_the_retrieval_config() -> None:
    (variant,) = parse_eval_variants(
        [" vector_weight = 0.5 ;text_weight=1.250; text_match=any"],
        embedding=EMBEDDING,
        retrieval=RETRIEVAL,
    )

    assert (variant.retrieval.vector_weight, variant.retrieval.text_weight) == (
        Decimal("0.5"),
        Decimal("1.25"),
    )
    assert variant.retrieval.text_match is TextMatch.ANY
    # 覆蓋值記驗證後的值；其他設定原樣沿用，沒覆蓋到的 embedding 就是原本那一份。
    assert variant.overrides == (
        ("vector_weight", Decimal("0.5")),
        ("text_weight", Decimal("1.25")),
        ("text_match", TextMatch.ANY),
    )
    assert variant.retrieval.model_copy(
        update={"vector_weight": Decimal(1), "text_weight": Decimal(1), "text_match": "all"}
    ) == RETRIEVAL.model_copy(update={"text_match": "all"})
    assert variant.embedding is EMBEDDING
    assert variant_heading(variant) == (
        "第 1 組：vector_weight=0.5、text_weight=1.25、text_match=any"
    )


def test_settings_json_records_the_leg_settings_as_text() -> None:
    plain, chosen = (
        parse_eval_variants([], embedding=EMBEDDING, retrieval=RETRIEVAL)[0],
        parse_eval_variants(
            ["text_weight=0.250;text_match=any"], embedding=EMBEDDING, retrieval=RETRIEVAL
        )[0],
    )

    plain_values = eval_run_settings_json(plain, variant_count=1)["values"]
    chosen_json = eval_run_settings_json(chosen, variant_count=2)

    # 沒覆蓋的組記設定檔的值（預設＝原本的行為）；權重存字串、比對方式存它的值（不是 enum）。
    assert isinstance(plain_values, dict)
    assert {key: plain_values[key] for key in ("vector_weight", "text_weight", "text_match")} == {
        "vector_weight": "1",
        "text_weight": "1",
        "text_match": "all",
    }
    assert type(plain_values["text_match"]) is str
    assert chosen_json["overridden"] == ["text_weight", "text_match"]
    assert chosen_json["values"] == expected_values(
        EMBEDDING, RETRIEVAL, text_weight="0.25", text_match="any"
    )
    values = chosen_json["values"]
    assert isinstance(values, dict)
    assert type(values["text_match"]) is str


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("vector_weight=abc", f"第 1 組：vector_weight 不收（{RULES}：不是合法的數字）"),
        ("text_weight=", f"第 1 組：text_weight 不收（{RULES}：不是合法的數字）"),
        ("vector_weight=1,5", f"第 1 組：vector_weight 不收（{RULES}：不是合法的數字）"),
        (
            "vector_weight=11",
            f"第 1 組：vector_weight 不收（{RULES}：權重要是 0 到 10 之間的有限數字）",
        ),
        (
            "text_weight=-0.5",
            f"第 1 組：text_weight 不收（{RULES}：權重要是 0 到 10 之間的有限數字）",
        ),
        (
            "vector_weight=NaN",
            f"第 1 組：vector_weight 不收（{RULES}：權重要是 0 到 10 之間的有限數字）",
        ),
        (
            "text_weight=Infinity",
            f"第 1 組：text_weight 不收（{RULES}：權重要是 0 到 10 之間的有限數字）",
        ),
        ("vector_weight=0.0005", f"第 1 組：vector_weight 不收（{RULES}：權重最多 3 位小數）"),
        ("text_match=ANY", "第 1 組：text_match 不收（只能是 all 或 any（小寫））"),
        ("text_match=some", "第 1 組：text_match 不收（只能是 all 或 any（小寫））"),
        ("text_match=", "第 1 組：text_match 不收（只能是 all 或 any（小寫））"),
        ("vector_weight=0;text_weight=0", BOTH_ZERO),
        ("text_weight=0.000;vector_weight=0", BOTH_ZERO),
        ("vector_weight=1;vector_weight=2", "第 1 組：vector_weight 寫了兩次"),
        (
            "text_match=a\x07ny",
            "第 1 組：text_match 不收（有控制字元或看不見的格式字元）",
        ),
    ],
    ids=[
        "weight-not-a-number",
        "weight-empty",
        "weight-comma",
        "weight-too-big",
        "weight-negative",
        "weight-nan",
        "weight-infinity",
        "weight-too-many-decimals",
        "match-capital",
        "match-unknown",
        "match-empty",
        "both-weights-zero",
        "both-weights-zero-written-differently",
        "weight-twice",
        "match-control-character",
    ],
)
def test_bad_leg_settings_are_refused_with_group_and_key(text: str, expected: str) -> None:
    assert variant_problems(text) == (expected,)


def test_both_weights_zero_names_the_group_and_both_keys_even_if_one_comes_from_the_file() -> None:
    # 設定檔的 text_weight 是 0，這組只把 vector_weight 寫成 0：訊息照樣指出組別與兩個鍵，不顯示成
    # 設定的代號 `retrieval`。
    text_off = RETRIEVAL.model_copy(update={"text_weight": Decimal(0)})

    with pytest.raises(EvalVariantError) as caught:
        parse_eval_variants(
            ["text_match=any", "vector_weight=0"], embedding=EMBEDDING, retrieval=text_off
        )

    assert caught.value.problems == (
        "第 2 組：套用後 config/retrieval.yaml 整份不合規則："
        "vector_weight 與 text_weight 不能都是 0（至少要留一條腿）",
    )
    assert "retrieval）" not in caught.value.problems[0]


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        (
            "vector_weight=0;txt_weight=1",
            (f"第 1 組：不認得的鍵 'txt_weight'（只收 {KNOWN_KEYS}）",),
        ),
        (
            "vector_weight=0;text_match=ANY",
            ("第 1 組：text_match 不收（只能是 all 或 any（小寫））",),
        ),
        (
            "vector_weight=0;;",
            ("第 1 組：第 2 段是空的（多了分號？）", "第 1 組：第 3 段是空的（多了分號？）"),
        ),
        (
            "vector_weight=0;text_weight",
            ("第 1 組：第 2 段不是「鍵=值」",),
        ),
    ],
    ids=["misspelt-key", "bad-match", "empty-segments", "no-equals"],
)
def test_a_bad_segment_does_not_add_a_false_whole_config_problem(
    text: str, expected: tuple[str, ...]
) -> None:
    # 審查 A 新問題 5：設定檔的 text_weight 是 0，這組想改 text_weight 卻寫錯了那一段；剩下的
    # vector_weight=0 單獨套用會變成「兩個權重都是 0」，但真正的原因是寫錯的那一段，只報那一段。
    text_off = RETRIEVAL.model_copy(update={"text_weight": Decimal(0)})

    with pytest.raises(EvalVariantError) as caught:
        parse_eval_variants([text], embedding=EMBEDDING, retrieval=text_off)

    assert caught.value.problems == expected


def test_a_bad_segment_still_reports_the_other_keys_own_problems() -> None:
    # 欄位自己的問題（寫錯的值）和寫錯的那一段一次報（審查 M2 照舊）。
    assert variant_problems("text_match=ANY;vector_weight=abc;text_weight=0.0001") == (
        "第 1 組：text_match 不收（只能是 all 或 any（小寫））",
        f"第 1 組：vector_weight 不收（{RULES}：不是合法的數字）",
        f"第 1 組：text_weight 不收（{RULES}：權重最多 3 位小數）",
    )


def test_equal_weights_written_differently_are_the_same_group() -> None:
    # 1.50 和 1.5、寫 1 和設定檔的 1 都是同一個值（比驗證後的值）。
    assert variant_problems("vector_weight=1.50", "vector_weight=1.5") == (
        "第 2 組和第 1 組實際的設定完全一樣",
    )
    assert variant_problems("vector_weight=1", "text_weight=1.000;text_match=all") == (
        "第 2 組和第 1 組實際的設定完全一樣",
    )


def test_a_decimal_that_cannot_be_read_is_listed_as_a_problem(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # 審查 A 新問題 6：讀值的函式是 `Decimal` 時，看不懂的字丟 `decimal.InvalidOperation`（不是
    # `ValueError`），也要列成「第幾組哪個鍵」的問題，不能讓指令當掉；訊息不帶原值。
    _with_decimal_key(monkeypatch)

    found = variant_problems("min_similarity_example=abc;query_instruction=", "query_instruction=a")

    assert found == (
        "第 1 組：min_similarity_example 不收（不是合法的數字）",
        "第 1 組：query_instruction 不收（不符合 config/embeddings.yaml 的規則：string_too_short）",
    )
    assert not any("abc" in problem for problem in found)
