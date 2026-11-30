"""評估題組分兩半與一次比多組設定的 domain（`domain/evaluation.py`，epic-4c PR A、ADR-0066）：
不連資料庫。

- 分組標記（寫在 note 裡）：有標、沒標、混著其他備註、半形與全形分號、不認得的值、兩個標記、寫歪了、
  同一題各列不一致（訊息有題號與列號、不印查詢）；匯入計畫保留分組；匯入結果有標記時才多一行。
- `--variant`：每一種不收的情況（訊息指出第幾組、哪個鍵）、`none`、沒給＝一組沒有覆蓋；套用後整份
  設定重新驗；兩組實際設定一樣不收；`eval_run.settings` 的內容。
- 報告：只有一組、沒有覆蓋、沒有分半時和 `render_search_eval` 一模一樣；分半時開頭印哪一半與題數；
  多組時每組一段、最後有並排表。

題目、DOI、指示文字都是測試自己編的。
"""

import uuid
from dataclasses import replace
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from types import MappingProxyType

import pytest

import radar.domain.evaluation as evaluation_domain
from radar.config import load_embedding_config, load_retrieval_config
from radar.domain.embeddings import EmbeddingConfig
from radar.domain.evaluation import (
    MAX_EVAL_VARIANTS,
    EvalFloorResult,
    EvalImportResult,
    EvalLeg,
    EvalQueriesFileError,
    EvalQuerySet,
    EvalQuestion,
    EvalRelevant,
    EvalSetResult,
    EvalSplit,
    EvalVariantError,
    EvalVariantRun,
    EvalVariantTarget,
    SearchEvalComparison,
    SearchEvalReport,
    SplitMarkerError,
    SplitMarkerProblem,
    apply_eval_variant,
    eval_run_settings_json,
    parse_eval_queries_csv,
    parse_eval_variants,
    parse_split_marker,
    plan_eval_import,
    question_outcome,
    render_eval_import,
    render_search_eval,
    render_search_eval_comparison,
    variant_heading,
)
from radar.domain.retrieval import RetrievalConfig, RetrievalHit

ROOT = Path(__file__).resolve().parents[2]
ENV = {"RADAR_CONFIG_DIR": str(ROOT / "config")}
EMBEDDING = load_embedding_config(ENV)
RETRIEVAL = load_retrieval_config(ENV)
HEADER = "set,query_id,query,relevant_doi,note\n"
INSTRUCTION = "Find made-up papers"
# `--variant` 的鍵不寫死：對照表加鍵（PR B 之後）不用改測試。不認得的鍵用一定不會成為設定名的假鍵；
# 「只收…」照對照表的順序列出全部的鍵。
UNKNOWN_KEY = "no_such_key"
KNOWN_KEYS = "、".join(evaluation_domain.EVAL_VARIANT_KEYS)


def expected_values(
    embedding: EmbeddingConfig, retrieval: RetrievalConfig, **overrides: object
) -> dict[str, object]:
    """`settings.values` 的期望值：對照表的每個鍵都在，值是設定裡實際的值（`Decimal` 存字串），
    `overrides` 是這組覆蓋過的值（由呼叫端照字面寫）。"""
    values: dict[str, object] = {}
    for key, spec in evaluation_domain.EVAL_VARIANT_KEYS.items():
        source = embedding if spec.target is EvalVariantTarget.EMBEDDING else retrieval
        value = getattr(source, spec.field)
        values[key] = str(value) if isinstance(value, Decimal) else value
    assert set(overrides) <= set(values)
    return values | overrides


def parse(text: str) -> tuple[EvalQuestion, ...]:
    return parse_eval_queries_csv((HEADER + text).encode("utf-8"), query_max_length=500).questions


def problems(text: str) -> tuple[str, ...]:
    with pytest.raises(EvalQueriesFileError) as caught:
        parse_eval_queries_csv((HEADER + text).encode("utf-8"), query_max_length=500)
    return caught.value.problems


def variant_problems(*texts: str) -> tuple[str, ...]:
    with pytest.raises(EvalVariantError) as caught:
        parse_eval_variants(texts, embedding=EMBEDDING, retrieval=RETRIEVAL)
    return caught.value.problems


# --- 分組標記 ---------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("note", "expected"),
    [
        ("split=tune", EvalSplit.TUNE),
        ("split=holdout", EvalSplit.HOLDOUT),
        ("測試資料 split=tune", EvalSplit.TUNE),
        ("split=holdout 這題比較難", EvalSplit.HOLDOUT),
        ("測試資料;split=tune", EvalSplit.TUNE),
        ("測試資料；split=holdout；其他", EvalSplit.HOLDOUT),
        ("測試資料\tsplit=tune", EvalSplit.TUNE),
        ("", None),
        ("測試資料：自己編的題目", None),
        ("splits are made-up", None),
    ],
)
def test_split_marker_is_read_from_the_note(note: str, expected: EvalSplit | None) -> None:
    assert parse_split_marker(note) is expected


@pytest.mark.parametrize(
    ("note", "problem"),
    [
        ("split=test", SplitMarkerProblem.UNKNOWN_VALUE),
        ("split=", SplitMarkerProblem.UNKNOWN_VALUE),
        ("split=Tune", SplitMarkerProblem.UNKNOWN_VALUE),
        ("Split=tune", SplitMarkerProblem.UNKNOWN_VALUE),
        ("SPLIT=holdout", SplitMarkerProblem.UNKNOWN_VALUE),
        ("split＝tune", SplitMarkerProblem.UNKNOWN_VALUE),
        ("split=tune=x", SplitMarkerProblem.UNKNOWN_VALUE),
        ("split=tune split=holdout", SplitMarkerProblem.TWICE),
        ("split=tune;split=tune", SplitMarkerProblem.TWICE),
        ("split = tune", SplitMarkerProblem.MALFORMED),
        ("備註split=tune", SplitMarkerProblem.MALFORMED),
    ],
)
def test_bad_split_markers_are_refused_not_treated_as_unsplit(
    note: str, problem: SplitMarkerProblem
) -> None:
    with pytest.raises(SplitMarkerError) as caught:
        parse_split_marker(note)

    assert caught.value.problem is problem
    assert note not in str(caught.value)


def test_marked_question_keeps_its_split_and_the_whole_note() -> None:
    questions = parse(
        "search,q1,平台採用,10.9999/fake.0001,測試資料；split=tune\n"
        "search,q1,平台採用,10.9999/fake.0002,split=tune\n"
        "search,q2,數位推力,10.9999/fake.0003,split=holdout\n"
        "search,q3,區塊鏈治理,10.9999/fake.0004,\n"
    )

    assert [(q.query_id, q.split) for q in questions] == [
        ("q1", EvalSplit.TUNE),
        ("q2", EvalSplit.HOLDOUT),
        ("q3", None),
    ]
    # note 整格存（去掉頭尾空白，沿用匯入規則；分組標記不從備註裡拿掉）。
    assert [item.note for item in questions[0].relevant] == ["測試資料；split=tune", "split=tune"]


def test_bad_marker_in_a_row_is_refused_with_its_line() -> None:
    found = problems(
        "search,q1,平台採用,10.9999/fake.0001,split=test\n"
        "search,q2,數位推力,10.9999/fake.0002,split=tune split=holdout\n"
        "search,q3,區塊鏈治理,10.9999/fake.0003,備註split=tune\n"
    )

    allowed = "只收 split=tune 或 split=holdout"
    assert found == (
        f"第 2 列：note 裡的分組標記不收（值不認得；{allowed}）",
        f"第 3 列：note 裡的分組標記不收（同一格寫了兩個；{allowed}）",
        f"第 4 列：note 裡的分組標記不收（寫法不對（要和其他字用空白或分號隔開、中間不能有空白）；"
        f"{allowed}）",
    )


def test_rows_of_one_question_must_share_the_same_split() -> None:
    found = problems(
        "search,q1,平台採用,10.9999/fake.0001,split=tune\n"
        "search,q2,數位推力,10.9999/fake.0005,split=tune\n"
        "search,q1,平台採用,10.9999/fake.0002,\n"
        "search,q1,平台採用,10.9999/fake.0003,split=holdout\n"
        "search,q2,數位推力,10.9999/fake.0006,測試資料 split=tune\n"
    )

    # 只有 q1 不一致；訊息有題號與各列的標記，不印查詢。
    assert found == (
        "第 2 列起的那一題（search q1）各列的分組標記不一樣："
        "split=tune在第 2 列；沒標在第 4 列；split=holdout在第 5 列",
    )
    assert not any("平台採用" in problem for problem in found)


def test_split_is_kept_by_the_import_plan() -> None:
    question = EvalQuestion(
        EvalQuerySet.SEARCH,
        "q1",
        "平台採用",
        (EvalRelevant("10.9999/fake.0001", None), EvalRelevant("10.9999/fake.0002", None)),
        split=EvalSplit.HOLDOUT,
    )

    kept, skips = plan_eval_import([question], frozenset({"10.9999/fake.0001"}))

    assert [q.split for q in kept] == [EvalSplit.HOLDOUT]
    assert len(skips) == 1


def _import_result(**changes: object) -> EvalImportResult:
    result = EvalImportResult(
        imported={EvalQuerySet.SEARCH: 4, EvalQuerySet.SIMILAR: 1},
        relevant=6,
        replaced=0,
        skips=(),
        blank_lines=0,
    )
    return replace(result, **changes)  # type: ignore[arg-type]


def test_import_lines_add_the_halves_only_when_there_are_markers() -> None:
    plain = render_eval_import(_import_result())
    marked = render_eval_import(_import_result(splits={EvalSplit.TUNE: 2, EvalSplit.HOLDOUT: 1}))

    assert plain == [
        "已匯入評估題目：search 4 題、similar 1 題，正解共 6 篇（整份取代原本的 0 題）"
    ]
    assert marked == [*plain, "分組：split=tune 2 題、split=holdout 1 題、沒分組 2 題"]


# --- --variant ------------------------------------------------------------------------------


def test_no_variant_is_one_group_without_overrides() -> None:
    (variant,) = parse_eval_variants([], embedding=EMBEDDING, retrieval=RETRIEVAL)

    assert (variant.number, variant.overrides) == (1, ())
    assert variant.embedding == EMBEDDING
    assert variant.retrieval == RETRIEVAL


def test_query_instruction_and_none_are_applied_to_the_embedding_config() -> None:
    with_text = EMBEDDING.model_copy(update={"query_instruction": "設定檔裡的指示"})
    first, second = parse_eval_variants(
        [f" query_instruction = {INSTRUCTION} ", "query_instruction=none"],
        embedding=with_text,
        retrieval=RETRIEVAL,
    )

    assert first.overrides == (("query_instruction", INSTRUCTION),)
    assert first.embedding.query_instruction == INSTRUCTION
    assert second.overrides == (("query_instruction", None),)
    assert second.embedding.query_instruction is None
    # 其他設定原樣沿用；沒覆蓋到的 retrieval 就是原本那一份。
    assert first.embedding.model_copy(update={"query_instruction": None}) == second.embedding
    assert second.embedding.model_id == EMBEDDING.model_id
    assert first.retrieval is RETRIEVAL


@pytest.mark.parametrize(
    ("texts", "expected"),
    [
        (("",), "第 1 組是空的"),
        (("query_instruction=none", "   "), "第 2 組是空的"),
        (("query_instruction=a;",), "第 1 組：第 2 段是空的（多了分號？）"),
        (("query_instruction",), "第 1 組：第 1 段不是「鍵=值」"),
        ((f"{UNKNOWN_KEY}=0.5",), f"第 1 組：不認得的鍵 '{UNKNOWN_KEY}'（只收 {KNOWN_KEYS}）"),
        (("x\x1b[2J=1",), f"第 1 組：不認得的鍵 'x\\x1b[2J'（只收 {KNOWN_KEYS}）"),
        (
            ("query_instruction=a;query_instruction=b",),
            "第 1 組：query_instruction 寫了兩次",
        ),
        (
            ("query_instruction=a\x07b",),
            "第 1 組：query_instruction 不收（有控制字元或看不見的格式字元）",
        ),
        (
            ("query_instruction=a​b",),
            "第 1 組：query_instruction 不收（有控制字元或看不見的格式字元）",
        ),
        (
            ("query_instruction=None",),
            "第 1 組：query_instruction 不收（不帶指示文字要寫小寫的 none）",
        ),
        (
            ("query_instruction=",),
            "第 1 組：query_instruction 不收（不符合 config/embeddings.yaml 的規則："
            "string_too_short）",
        ),
        (
            ("query_instruction=none", "query_instruction=" + "字" * 1001),
            "第 2 組：query_instruction 不收（不符合 config/embeddings.yaml 的規則："
            "string_too_long）",
        ),
        (
            ("query_instruction=a", "query_instruction=b", "query_instruction= a "),
            "第 3 組和第 1 組實際的設定完全一樣",
        ),
        (
            ("query_instruction=a",) * (MAX_EVAL_VARIANTS + 1),
            f"--variant 最多給 {MAX_EVAL_VARIANTS} 組（給了 {MAX_EVAL_VARIANTS + 1} 組）",
        ),
    ],
    ids=[
        "empty-group",
        "blank-second-group",
        "empty-segment",
        "no-equals",
        "unknown-key",
        "unknown-key-escaped",
        "key-twice",
        "control-character",
        "invisible-format-character",
        "capital-none",
        "empty-value",
        "too-long-value",
        "identical-groups",
        "too-many-groups",
    ],
)
def test_bad_variants_are_refused_with_group_and_key(texts: tuple[str, ...], expected: str) -> None:
    assert variant_problems(*texts) == (expected,)


def test_every_variant_problem_is_listed_at_once() -> None:
    assert variant_problems("foo=1", "query_instruction=a", "query_instruction=a") == (
        f"第 1 組：不認得的鍵 'foo'（只收 {KNOWN_KEYS}）",
        "第 3 組和第 2 組實際的設定完全一樣",
    )


def test_identical_means_the_same_effective_settings() -> None:
    # 設定檔本來就沒有指示文字：`none` 和設定檔的值一樣，但兩組都寫 none 才算重複；寫了不同的值
    # 是兩組。
    first, second = parse_eval_variants(
        ["query_instruction=none", f"query_instruction={INSTRUCTION}"],
        embedding=EMBEDDING,
        retrieval=RETRIEVAL,
    )
    assert EMBEDDING.query_instruction is None
    assert (first.number, second.number) == (1, 2)


def test_applying_a_variant_revalidates_the_whole_config() -> None:
    with pytest.raises(EvalVariantError) as caught:
        apply_eval_variant(4, [("query_instruction", "")], embedding=EMBEDDING, retrieval=RETRIEVAL)

    assert caught.value.problems == (
        "第 4 組：query_instruction 不收（不符合 config/embeddings.yaml 的規則：string_too_short）",
    )


def test_settings_json_lists_every_overridable_value() -> None:
    plain, chosen = (
        parse_eval_variants([], embedding=EMBEDDING, retrieval=RETRIEVAL)[0],
        parse_eval_variants(
            [f"query_instruction={INSTRUCTION}"], embedding=EMBEDDING, retrieval=RETRIEVAL
        )[0],
    )

    plain_json = eval_run_settings_json(plain, variant_count=1)
    chosen_json = eval_run_settings_json(chosen, variant_count=3)

    # 對照表的每個鍵都記下（不只覆蓋的那個），值是設定裡實際的值。
    plain_values, chosen_values = plain_json["values"], chosen_json["values"]
    assert isinstance(plain_values, dict)
    assert isinstance(chosen_values, dict)
    assert set(plain_values) == set(evaluation_domain.EVAL_VARIANT_KEYS)
    assert set(chosen_values) == set(evaluation_domain.EVAL_VARIANT_KEYS)
    assert plain_values["query_instruction"] is None
    assert chosen_values["query_instruction"] == INSTRUCTION
    assert plain_json == {
        "format_version": 1,
        "variant": 1,
        "variant_count": 1,
        "overridden": [],
        "values": expected_values(EMBEDDING, RETRIEVAL, query_instruction=None),
    }
    assert chosen_json == {
        "format_version": 1,
        "variant": 1,
        "variant_count": 3,
        "overridden": ["query_instruction"],
        "values": expected_values(EMBEDDING, RETRIEVAL, query_instruction=INSTRUCTION),
    }


def test_variant_heading_shortens_a_long_instruction_but_keeps_the_value() -> None:
    long = "長" * 50
    (variant,) = parse_eval_variants(
        [f"query_instruction={long}"], embedding=EMBEDDING, retrieval=RETRIEVAL
    )
    (none,) = parse_eval_variants(
        ["query_instruction=none"], embedding=EMBEDDING, retrieval=RETRIEVAL
    )
    (plain,) = parse_eval_variants([], embedding=EMBEDDING, retrieval=RETRIEVAL)

    assert variant_heading(variant, label=lambda value: f"<{value}>") == (
        f"第 1 組：query_instruction=<{'長' * 40}>…（共 50 字）"
    )
    assert variant.embedding.query_instruction == long
    assert variant_heading(none) == "第 1 組：query_instruction=none"
    assert variant_heading(plain) == "第 1 組：沒有覆蓋（用設定檔的值）"


# --- 報告 -------------------------------------------------------------------------------------


def _report(rank: int | None) -> SearchEvalReport:
    a, b = uuid.UUID(int=1), uuid.UUID(int=2)
    hits = (
        [] if rank is None else [RetrievalHit(paper_id=a, rank=rank, vector_rank=rank, text_rank=1)]
    )
    legs = (EvalLeg.TEXT, EvalLeg.VECTOR, EvalLeg.FUSED)
    search = EvalSetResult(
        EvalQuerySet.SEARCH,
        (question_outcome("q1", hits, [a], legs), question_outcome("q2", [], [b], legs)),
    )
    return SearchEvalReport(
        eval_run_id=uuid.UUID(int=7),
        model_id="fake-embedding",
        snapshot_id=uuid.UUID(int=9),
        snapshot_number=3,
        snapshot_changed=False,
        query_count=2,
        cjk_search_questions=0,
        floors=(EvalFloorResult(Decimal("0.2"), (search,)),),
        skips=(),
        started_at=datetime(2026, 11, 30, 1, 0, tzinfo=UTC),
        finished_at=datetime(2026, 11, 30, 1, 1, tzinfo=UTC),
    )


def _comparison(
    *texts: str, split: EvalSplit | None = None, ranks: tuple[int | None, ...] = (1,)
) -> SearchEvalComparison:
    variants = parse_eval_variants(list(texts), embedding=EMBEDDING, retrieval=RETRIEVAL)
    return SearchEvalComparison(
        runs=tuple(
            EvalVariantRun(variant, _report(rank))
            for variant, rank in zip(variants, ranks, strict=True)
        ),
        split=split,
        split_questions=0 if split is None else 2,
        unsplit_questions=0 if split is None else 3,
        search_questions=2,
        instructions=len({v.embedding.query_instruction for v in variants}),
    )


def test_one_group_without_overrides_prints_exactly_the_old_report() -> None:
    comparison = _comparison()

    assert comparison.plain
    assert render_search_eval_comparison(comparison, label=lambda v: f"<{v}>") == (
        render_search_eval(comparison.runs[0].report, label=lambda v: f"<{v}>")
    )


def test_split_run_says_which_half_and_how_many_questions() -> None:
    comparison = _comparison(split=EvalSplit.TUNE)

    lines = render_search_eval_comparison(comparison)

    old = render_search_eval(comparison.runs[0].report)
    assert lines == [
        "這次只跑調整用（tune）那一半：2 題（split=tune）",
        "有 3 題沒分組，這次沒算",
        "查詢向量：2 次（search 題 2 題 × 不同的指示文字 1 種）",
        "",
        "第 1 組：沒有覆蓋（用設定檔的值）",
        *old,
    ]


def test_several_groups_get_one_section_each_and_a_side_by_side_table() -> None:
    comparison = _comparison(
        f"query_instruction={INSTRUCTION}", "query_instruction=none", ranks=(1, None)
    )

    lines = render_search_eval_comparison(comparison)

    assert lines[:2] == [
        "查詢向量：4 次（search 題 2 題 × 不同的指示文字 2 種）",
        "比較 2 組設定",
    ]
    first = lines.index(f"第 1 組：query_instruction={INSTRUCTION}")
    second = lines.index("第 2 組：query_instruction=none")
    assert lines[first + 1 : second - 1] == render_search_eval(comparison.runs[0].report)
    table = lines[lines.index("== 並排比較（每格：命中率，MRR） ==") :]
    assert table == [
        "== 並排比較（每格：命中率，MRR） ==",
        "相似度下限 0.2：",
        "  search 只用全文檢索腿：第 1 組 1/2（50.0%），0.500｜第 2 組 0/2（0.0%），0.000",
        "  search 只用向量腿：第 1 組 1/2（50.0%），0.500｜第 2 組 0/2（0.0%），0.000",
        "  search 融合：第 1 組 1/2（50.0%），0.500｜第 2 組 0/2（0.0%），0.000",
    ]


def test_one_group_with_an_override_is_labelled_but_has_no_table() -> None:
    lines = render_search_eval_comparison(_comparison(f"query_instruction={INSTRUCTION}"))

    assert f"第 1 組：query_instruction={INSTRUCTION}" in lines
    assert not any(line.startswith("== 並排比較") for line in lines)
    assert "比較 1 組設定" not in lines


# --- 審查修正（epic-4c PR A 審查 M1～M5、M9） -----------------------------------------------------


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        (
            "query_instruction=詞\t",
            "第 1 組：query_instruction 不收（有控制字元或看不見的格式字元）",
        ),
        (
            "query_instruction=\t詞",
            "第 1 組：query_instruction 不收（有控制字元或看不見的格式字元）",
        ),
        (
            "query_instruction=none\n",
            "第 1 組：query_instruction 不收（有控制字元或看不見的格式字元）",
        ),
        (
            "query_instruction=\u200bnone",
            "第 1 組：query_instruction 不收（有控制字元或看不見的格式字元）",
        ),
        (
            "query_instruction\t=a",
            "第 1 組：query_instruction 的鍵名前後有控制字元或看不見的格式字元",
        ),
    ],
    ids=["trailing-tab", "leading-tab", "none-newline", "leading-invisible", "key-tab"],
)
def test_control_characters_at_either_end_are_refused_before_stripping(
    text: str, expected: str
) -> None:
    # 審查 M1：先看原始的字，頭尾的定位字元、換行不能被 strip 吃掉（`none\n` 不能變成不帶指示）。
    assert variant_problems(text) == (expected,)


def test_ordinary_spaces_around_a_value_are_still_trimmed() -> None:
    (variant,) = parse_eval_variants(
        ["query_instruction=  none  "], embedding=EMBEDDING, retrieval=RETRIEVAL
    )

    assert variant.overrides == (("query_instruction", None),)


def test_a_group_with_a_bad_segment_still_validates_its_other_keys() -> None:
    # 審查 M2：不認得的鍵和空的指示文字一次報。
    assert variant_problems("bad=1;query_instruction=") == (
        f"第 1 組：不認得的鍵 'bad'（只收 {KNOWN_KEYS}）",
        "第 1 組：query_instruction 不收（不符合 config/embeddings.yaml 的規則：string_too_short）",
    )


def test_too_many_groups_still_reports_each_groups_problems() -> None:
    texts = [f"query_instruction=指示{number}" for number in range(MAX_EVAL_VARIANTS)]
    texts += ["query_instruction=", "foo=1"]

    assert variant_problems(*texts) == (
        f"--variant 最多給 {MAX_EVAL_VARIANTS} 組（給了 {MAX_EVAL_VARIANTS + 2} 組）",
        f"第 {MAX_EVAL_VARIANTS + 1} 組：query_instruction 不收"
        "（不符合 config/embeddings.yaml 的規則：string_too_short）",
        f"第 {MAX_EVAL_VARIANTS + 2} 組：不認得的鍵 'foo'（只收 {KNOWN_KEYS}）",
    )


def _with_decimal_key(monkeypatch: pytest.MonkeyPatch) -> None:
    """模擬之後加的小數鍵（PR B 的權重之類）：拿 `vector_min_similarity` 當例子。"""
    keys = dict(evaluation_domain.EVAL_VARIANT_KEYS)
    keys["min_similarity_example"] = evaluation_domain.EvalVariantKey(
        evaluation_domain.EvalVariantTarget.RETRIEVAL, "vector_min_similarity", Decimal
    )
    monkeypatch.setattr(evaluation_domain, "EVAL_VARIANT_KEYS", MappingProxyType(keys))


def test_equal_decimals_written_differently_are_the_same_group(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # 審查 M5：0.5 和 0.50 是同一個值（比驗證後的值，不比存 JSON 的字串）。
    _with_decimal_key(monkeypatch)

    assert variant_problems("min_similarity_example=0.5", "min_similarity_example=0.50") == (
        "第 2 組和第 1 組實際的設定完全一樣",
    )
    first, second = parse_eval_variants(
        ["min_similarity_example=0.5", "min_similarity_example=0.6"],
        embedding=EMBEDDING,
        retrieval=RETRIEVAL,
    )
    # 寫入時才轉字串。
    assert first.values()["min_similarity_example"] == "0.5"
    assert second.effective()["min_similarity_example"] == Decimal("0.6")


def test_the_whole_config_is_revalidated_not_only_the_overridden_field() -> None:
    # 審查 M9：沒覆蓋的欄位不合法（基底的維度是 0），配上合法的指示文字也整組不收。
    broken = EMBEDDING.model_copy(update={"dimensions": 0})

    with pytest.raises(EvalVariantError) as caught:
        apply_eval_variant(
            1, [("query_instruction", INSTRUCTION)], embedding=broken, retrieval=RETRIEVAL
        )

    assert caught.value.problems == (
        "第 1 組：dimensions 不收（不符合 config/embeddings.yaml 的規則：greater_than_equal）",
    )


def _ran(comparison: SearchEvalComparison, ran: int) -> SearchEvalComparison:
    runs = tuple(
        replace(run, report=replace(run.report, query_count=ran)) for run in comparison.runs
    )
    return replace(comparison, runs=runs)


def test_split_report_says_how_many_actually_ran_when_some_were_skipped() -> None:
    # 審查 M3：選中 2 題、實際跑 1 題時另外寫出來，不讓開頭的題數高報。
    comparison = _ran(_comparison(split=EvalSplit.TUNE), 1)

    assert render_search_eval_comparison(comparison)[:3] == [
        "這次只跑調整用（tune）那一半：2 題（split=tune）",
        "實際跑 1 題（選中 2 題，1 題跳過，原因見各組報告的「跳過的」）",
        "有 3 題沒分組，這次沒算",
    ]


def test_split_report_prints_zero_unsplit_questions_too() -> None:
    # 審查 M3：沒分組的是 0 題也印。
    comparison = replace(_comparison(split=EvalSplit.HOLDOUT), unsplit_questions=0)

    assert render_search_eval_comparison(comparison)[:3] == [
        "這次只跑保留用（holdout）那一半：2 題（split=holdout）",
        "有 0 題沒分組，這次沒算",
        "查詢向量：2 次（search 題 2 題 × 不同的指示文字 1 種）",
    ]


def test_a_tab_between_note_and_marker_refuses_the_whole_file() -> None:
    # 審查 M4：題目檔裡 note 的定位字元照原本的匯入規則整格不收（不會被當成分隔）。
    assert problems("search,q1,平台採用,10.9999/fake.0001,測試資料\tsplit=tune\n") == (
        "第 2 列：note 有控制字元或看不見的格式字元",
    )


def test_note_is_trimmed_and_the_marker_still_counts() -> None:
    # 審查 M4：整格去掉頭尾空白後存（沿用原本的匯入規則），標記照樣讀得到；全形空白也能當分隔。
    (question,) = parse('search,q1,平台採用,10.9999/fake.0001,"  測試資料\u3000split=tune  "\n')

    assert question.split is EvalSplit.TUNE
    assert [item.note for item in question.relevant] == ["測試資料\u3000split=tune"]


# --- Gemini 審查 test 中1：不同鍵但實際生效的設定相同、合法的多鍵組 ---------------------------


def test_different_keys_that_end_up_the_same_are_refused(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # 兩組各覆蓋一個不同的鍵、值都等於設定檔的值：覆蓋的鍵不同，實際生效的設定卻一樣 → 不收。
    _with_decimal_key(monkeypatch)
    base_floor = str(RETRIEVAL.vector_min_similarity)
    assert EMBEDDING.query_instruction is None

    assert variant_problems("query_instruction=none", f"min_similarity_example={base_floor}") == (
        "第 2 組和第 1 組實際的設定完全一樣",
    )


def test_extra_key_equal_to_the_base_value_is_still_the_same_group(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # 一組只寫 a，另一組寫 a 再加一個等於設定檔值的鍵：多寫的鍵沒改到任何東西 → 不收。
    _with_decimal_key(monkeypatch)
    base_floor = str(RETRIEVAL.vector_min_similarity)

    assert variant_problems(
        f"query_instruction={INSTRUCTION}",
        f"query_instruction={INSTRUCTION};min_similarity_example={base_floor}",
    ) == ("第 2 組和第 1 組實際的設定完全一樣",)


def test_one_group_with_two_keys_applies_both_in_the_given_order(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # 單組帶兩個合法的鍵（分號分隔）：兩份設定都套用；覆蓋的順序照給的順序；標題用「、」連接。
    _with_decimal_key(monkeypatch)

    (forward,) = parse_eval_variants(
        [f"query_instruction={INSTRUCTION};min_similarity_example=0.5"],
        embedding=EMBEDDING,
        retrieval=RETRIEVAL,
    )
    (backward,) = parse_eval_variants(
        [f"min_similarity_example=0.5; query_instruction={INSTRUCTION}"],
        embedding=EMBEDDING,
        retrieval=RETRIEVAL,
    )

    for variant in (forward, backward):
        assert variant.embedding.query_instruction == INSTRUCTION
        assert variant.retrieval.vector_min_similarity == Decimal("0.5")
        # 沒覆蓋到的欄位原樣沿用。
        assert variant.embedding.model_copy(update={"query_instruction": None}) == EMBEDDING
        assert (
            variant.retrieval.model_copy(
                update={"vector_min_similarity": RETRIEVAL.vector_min_similarity}
            )
            == RETRIEVAL
        )
    assert forward.overrides == (
        ("query_instruction", INSTRUCTION),
        ("min_similarity_example", Decimal("0.5")),
    )
    assert backward.overrides == (
        ("min_similarity_example", Decimal("0.5")),
        ("query_instruction", INSTRUCTION),
    )
    assert eval_run_settings_json(forward, variant_count=2) == {
        "format_version": 1,
        "variant": 1,
        "variant_count": 2,
        "overridden": ["query_instruction", "min_similarity_example"],
        # 鍵不寫死（PR B 之後對照表會加鍵）：對照表的每個鍵都在，覆蓋的兩個是新的值。
        "values": expected_values(
            EMBEDDING, RETRIEVAL, query_instruction=INSTRUCTION, min_similarity_example="0.5"
        ),
    }
    assert eval_run_settings_json(backward, variant_count=2)["overridden"] == [
        "min_similarity_example",
        "query_instruction",
    ]
    assert variant_heading(forward) == (
        f"第 1 組：query_instruction={INSTRUCTION}、min_similarity_example=0.5"
    )
    assert variant_heading(backward) == (
        f"第 1 組：min_similarity_example=0.5、query_instruction={INSTRUCTION}"
    )
