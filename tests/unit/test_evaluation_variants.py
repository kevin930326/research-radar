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

import pytest

from radar.config import load_embedding_config, load_retrieval_config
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
from radar.domain.retrieval import RetrievalHit

ROOT = Path(__file__).resolve().parents[2]
ENV = {"RADAR_CONFIG_DIR": str(ROOT / "config")}
EMBEDDING = load_embedding_config(ENV)
RETRIEVAL = load_retrieval_config(ENV)
HEADER = "set,query_id,query,relevant_doi,note\n"
INSTRUCTION = "Find made-up papers"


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
    # note 整格照原樣存（分組標記不從備註裡拿掉）。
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
        (("vector_weight=0.5",), "第 1 組：不認得的鍵 'vector_weight'（只收 query_instruction）"),
        (("x\x1b[2J=1",), "第 1 組：不認得的鍵 'x\\x1b[2J'（只收 query_instruction）"),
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
        "第 1 組：不認得的鍵 'foo'（只收 query_instruction）",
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

    assert eval_run_settings_json(plain, variant_count=1) == {
        "format_version": 1,
        "variant": 1,
        "variant_count": 1,
        "overridden": [],
        "values": {"query_instruction": None},
    }
    assert eval_run_settings_json(chosen, variant_count=3) == {
        "format_version": 1,
        "variant": 1,
        "variant_count": 3,
        "overridden": ["query_instruction"],
        "values": {"query_instruction": INSTRUCTION},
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
