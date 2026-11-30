"""`radar eval search` 一次比多組設定、題組分兩半、每筆 `eval_run` 記下設定（epic-4c PR A、
ADR-0066）對真的 PostgreSQL（`CliRunner`＋環境變數，和 `test_search_eval.py` 同一套假資料）。

- 查詢向量的重用：兩組指示文字不同 → 每題轉 2 次（每段指示文字一個 provider、各自帶自己的指示
  文字）；一組加兩個下限、或兩組只差在不換向量的設定 → 每題 1 次。`api_call` 的筆數對得上，帶指示
  文字的那幾筆估計 token 比較多（額度估計有算進指示文字）。
- 一組一筆 `eval_run`：`settings` 記實際生效的全部可覆蓋設定、`results` 的格式和單組一樣；各組在同
  一個交易寫入（寫到一半失敗一筆都不留）。
- `--split`：只跑那一半、印沒分組的題數、`query_split` 記下來；不帶時跑全部、`query_split` 是
  NULL、`settings` 有值；這一半沒有題目時退出碼 1、不送查詢。
- 匯入：分組標記存進 `eval_query.split`、印各半的題數；同一題標記不一致整份不收、原本的題目不動。
- 同一題的全部組 × 全部下限讀同一份資料。
- 封條綁指示文字：A 指示算的向量交給 B 指示的設定一律丟錯。
- `--variant`、`--split` 不收：退出碼 1、不送任何查詢、不存 `eval_run`。

向量、論文、DOI（`10.9999/fake.*`）、查詢、指示文字都是測試自己編的；provider 是假的，不連網路。
"""

import dataclasses
import uuid
from collections.abc import Sequence
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

import radar.entrypoints.cli.evaluation as cli_evaluation
from radar.config import load_embedding_config
from radar.domain.embeddings import EmbeddingConfig, estimate_embedding_tokens
from radar.domain.evaluation import EvalLeg, EvalQuerySet, EvalVariant, apply_eval_variant
from radar.domain.paper_list import PaperListFilters
from radar.domain.policy import CloudPolicy, CloudSafeText, cloud_text
from radar.domain.retrieval import RetrievalScope
from radar.domain.viewer import SystemViewer
from radar.repo.db import Database
from radar.repo.evaluation import create_eval_run
from radar.services.evaluation import (
    EvalVariantSetup,
    import_eval_queries,
    run_search_eval_variants,
)
from radar.services.retrieval import RetrievalSetup, embed_retrieval_query, retrieve
from tests.database import TestDatabase
from tests.integration.test_embeddings import CONFIG
from tests.integration.test_retrieval import RETRIEVAL
from tests.integration.test_search_eval import (
    NOW,
    QUERY_VECTORS,
    SAMPLE,
    FakeQueries,
    _invoke,
    _lines,
    _parsed,
    _questions,
    _setup,
    database,
    db,
    env,
    papers,
)
from tests.llm_support import execute

__all__ = ["database", "db", "env", "papers"]  # pytest 的 fixture 從 test_search_eval 借來

INSTRUCTION_A = "Find made-up papers about this made-up query"
INSTRUCTION_B = "Retrieve made-up abstracts"
SEARCH_QUERIES = sorted(QUERY_VECTORS)
# 範例檔加上分組標記：q01（兩列都標）、q04 是 tune，q02、s01 是 holdout，q03 沒分組。
MARKED = (
    "set,query_id,query,relevant_doi,note\n"
    "search,q01,平台採用,10.9999/fake.0001,測試資料；split=tune\n"
    "search,q01,平台採用,10.9999/fake.0002,split=tune\n"
    "search,q02,online reviews trust,10.9999/fake.0002,split=holdout\n"
    "search,q03,數位推力,10.9999/fake.0003,\n"
    "search,q04,區塊鏈治理,10.9999/fake.0001,split=tune 自己編的\n"
    "similar,s01,10.9999/fake.0001,10.9999/fake.0002,split=holdout\n"
)


class Built:
    """假的 `build_embedding_provider`：每次建立記下帶的指示文字，回一個記得自己指示文字的假
    provider（每次 `embed_query` 記下（指示文字, 查詢））。"""

    def __init__(self) -> None:
        self.instructions: list[str | None] = []
        self.calls: list[tuple[str | None, str]] = []
        self.providers: list[FakeQueries] = []

    def __call__(self, settings: object, embedding: EmbeddingConfig) -> FakeQueries:
        del settings
        instruction = embedding.query_instruction
        self.instructions.append(instruction)
        calls = self.calls

        class WithInstruction(FakeQueries):
            def embed_query(self, text: CloudSafeText) -> list[float]:
                calls.append((instruction, cloud_text(text)))
                return super().embed_query(text)

        provider = WithInstruction()
        self.providers.append(provider)
        return provider


def _built(monkeypatch: pytest.MonkeyPatch) -> Built:
    built = Built()
    monkeypatch.setattr(cli_evaluation, "build_embedding_provider", built)
    return built


def _api_calls(db: TestDatabase) -> list[tuple[Any, ...]]:
    return execute(
        db,
        "SELECT operation, outcome, estimated_input_tokens FROM api_call ORDER BY called_at, id",
    )


def _runs(db: TestDatabase) -> list[tuple[Any, ...]]:
    return execute(
        db,
        "SELECT settings, query_split, min_similarities, query_count, results FROM eval_run"
        " ORDER BY (settings->>'variant')::int, id",
    )


# --- 查詢向量的重用 -----------------------------------------------------------------------------


def test_two_instructions_embed_each_search_question_twice_once_per_instruction(
    db: TestDatabase, env: Path, papers: dict[int, uuid.UUID], monkeypatch: pytest.MonkeyPatch
) -> None:
    assert _invoke("import-queries", input=SAMPLE.read_bytes()).exit_code == 0
    built = _built(monkeypatch)

    result = _invoke(
        "search",
        "--variant",
        f"query_instruction={INSTRUCTION_A}",
        "--variant",
        "query_instruction=none",
        "--min-similarity",
        "0.2",
        "--min-similarity",
        "0.9",
    )

    assert result.exit_code == 0, result.output
    # 每段指示文字一個 provider（各自帶自己的指示文字），都關掉了。
    assert built.instructions == [INSTRUCTION_A, None]
    assert all(provider.closed for provider in built.providers)
    # 4 題 search × 2 段指示文字＝8 次；兩個下限不多轉；similar 題不轉。
    assert sorted(built.calls, key=repr) == sorted(
        [(instruction, query) for instruction in (INSTRUCTION_A, None) for query in SEARCH_QUERIES],
        key=repr,
    )
    calls = _api_calls(db)
    assert [(operation, outcome) for operation, outcome, _ in calls] == [
        ("embed_query", "succeeded")
    ] * 8
    # 額度的估計把指示文字算進去（照設定檔的估法）：每題先轉 A 指示、再轉不帶指示的。
    estimate = load_embedding_config({"RADAR_CONFIG_DIR": str(env)}).token_estimate
    in_order = ["平台採用", "online reviews trust", "數位推力", "區塊鏈治理"]
    assert [tokens for _, _, tokens in calls] == [
        estimate_embedding_tokens(texts, estimate)
        for query in in_order
        for texts in ([query, INSTRUCTION_A], [query])
    ]
    assert "查詢向量：8 次（search 題 4 題 × 不同的指示文字 2 種）" in _lines(result.output)


def test_one_group_and_two_floors_embed_each_question_once(
    db: TestDatabase, env: Path, papers: dict[int, uuid.UUID], monkeypatch: pytest.MonkeyPatch
) -> None:
    assert _invoke("import-queries", input=SAMPLE.read_bytes()).exit_code == 0
    built = _built(monkeypatch)

    result = _invoke(
        "search",
        "--variant",
        f"query_instruction={INSTRUCTION_B}",
        "--min-similarity",
        "0.2",
        "--min-similarity",
        "0.9",
    )

    assert result.exit_code == 0, result.output
    assert built.instructions == [INSTRUCTION_B]
    assert sorted(built.calls) == [(INSTRUCTION_B, query) for query in SEARCH_QUERIES]
    assert len(_api_calls(db)) == 4
    lines = _lines(result.output)
    assert "查詢向量：4 次（search 題 4 題 × 不同的指示文字 1 種）" in lines
    assert f"第 1 組：query_instruction={INSTRUCTION_B}" in lines


def test_groups_that_keep_the_instruction_reuse_one_vector(
    db: TestDatabase, database: Database, papers: dict[int, uuid.UUID]
) -> None:
    # 這個 PR 只有指示文字一個鍵；PR B、C 加的鍵（例如兩腿權重）不換查詢向量。這裡直接給服務兩組
    # 只差在檢索設定的組（模擬之後的鍵），每題只轉一次，兩組都用同一個向量。
    import_eval_queries(SystemViewer(), database, _parsed(SAMPLE.read_text(encoding="utf-8")))
    provider = FakeQueries()
    base = _setup(provider)
    other_retrieval = RETRIEVAL.model_copy(update={"rrf_k": 10})
    first = apply_eval_variant(1, (), embedding=CONFIG, retrieval=RETRIEVAL)
    second = EvalVariant(2, (("rrf_k", 10),), CONFIG, other_retrieval)

    comparison = run_search_eval_variants(
        SystemViewer(),
        database,
        [
            EvalVariantSetup(first, base),
            EvalVariantSetup(second, dataclasses.replace(base, retrieval=other_retrieval)),
        ],
        min_similarities=[Decimal("0.2"), Decimal("0.9")],
    )

    assert sorted(provider.queries) == SEARCH_QUERIES
    assert execute(db, "SELECT count(*) FROM api_call") == [(4,)]
    assert (comparison.search_questions, comparison.instructions) == (4, 1)
    assert comparison.query_embeddings == 4
    assert [run.variant.number for run in comparison.runs] == [1, 2]


# --- 一組一筆 eval_run ---------------------------------------------------------------------------


def test_each_group_saves_its_own_run_with_settings_and_the_usual_results(
    db: TestDatabase, env: Path, papers: dict[int, uuid.UUID], monkeypatch: pytest.MonkeyPatch
) -> None:
    assert _invoke("import-queries", input=SAMPLE.read_bytes()).exit_code == 0
    _built(monkeypatch)
    plain = _invoke("search", "--min-similarity", "0.2")
    assert plain.exit_code == 0, plain.output
    [(plain_settings, plain_split, _, _, plain_results)] = _runs(db)
    execute(db, "DELETE FROM eval_run")  # 測試用的擁有者連線才刪得掉（應用程式角色不能刪）

    result = _invoke(
        "search",
        "--variant",
        f"query_instruction={INSTRUCTION_A}",
        "--variant",
        f"query_instruction={INSTRUCTION_B}",
        "--min-similarity",
        "0.2",
    )

    assert result.exit_code == 0, result.output
    assert (plain_settings, plain_split) == (
        {
            "format_version": 1,
            "variant": 1,
            "variant_count": 1,
            "overridden": [],
            "values": {"query_instruction": None},
        },
        None,
    )
    runs = _runs(db)
    assert [row[:4] for row in runs] == [
        (
            {
                "format_version": 1,
                "variant": number,
                "variant_count": 2,
                "overridden": ["query_instruction"],
                "values": {"query_instruction": instruction},
            },
            None,
            [Decimal("0.2")],
            5,
        )
        for number, instruction in ((1, INSTRUCTION_A), (2, INSTRUCTION_B))
    ]
    # 假 provider 不管指示文字都回同一個向量：兩組的結果和單組跑的一模一樣（格式也一樣）。
    assert [row[4] for row in runs] == [plain_results, plain_results]
    lines = _lines(result.output)
    run_ids = [row[0] for row in execute(db, "SELECT id FROM eval_run ORDER BY id")]
    assert [line for line in lines if line.startswith("搜尋評估（eval_run ")] == [
        f"搜尋評估（eval_run {run_id}）" for run_id in run_ids
    ]
    assert "比較 2 組設定" in lines
    assert lines[lines.index("== 並排比較（每格：命中率，MRR） ==") :][:3] == [
        "== 並排比較（每格：命中率，MRR） ==",
        "相似度下限 0.2：",
        "  search 只用全文檢索腿：第 1 組 1/4（25.0%），0.250｜第 2 組 1/4（25.0%），0.250",
    ]
    for query in QUERY_VECTORS:
        assert query not in result.output


def test_runs_of_one_command_are_written_in_one_transaction(
    db: TestDatabase, env: Path, papers: dict[int, uuid.UUID], monkeypatch: pytest.MonkeyPatch
) -> None:
    # 第二組寫入失敗：第一組那一筆也不留。
    assert _invoke("import-queries", input=SAMPLE.read_bytes()).exit_code == 0
    _built(monkeypatch)
    written: list[uuid.UUID] = []

    def create_then_fail(connection: Any, **kwargs: Any) -> uuid.UUID:
        if written:
            raise RuntimeError("寫第二筆時壞掉（測試）")
        written.append(create_eval_run(connection, **kwargs))
        return written[-1]

    monkeypatch.setattr("radar.services.evaluation.create_eval_run", create_then_fail)

    result = _invoke(
        "search",
        "--variant",
        f"query_instruction={INSTRUCTION_A}",
        "--variant",
        "query_instruction=none",
    )

    assert result.exit_code == 1
    assert len(written) == 1
    assert execute(db, "SELECT count(*) FROM eval_run") == [(0,)]


# --- 題組分兩半 -------------------------------------------------------------------------------


def test_import_stores_the_split_and_prints_the_halves(
    db: TestDatabase, env: Path, papers: dict[int, uuid.UUID]
) -> None:
    result = _invoke("import-queries", input=MARKED.encode("utf-8"))

    assert result.exit_code == 0, result.output
    assert _lines(result.output) == [
        "已匯入評估題目：search 4 題、similar 1 題，正解共 6 篇（整份取代原本的 0 題）",
        "分組：split=tune 2 題、split=holdout 2 題、沒分組 1 題",
    ]
    assert execute(db, "SELECT query_set, query_key, split FROM eval_query ORDER BY query_key") == [
        ("search", "q01", "tune"),
        ("search", "q02", "holdout"),
        ("search", "q03", None),
        ("search", "q04", "tune"),
        ("similar", "s01", "holdout"),
    ]
    # 備註照原樣存（分組標記不從備註拿掉）。
    assert ("search", "q01", "平台採用", "10.9999/fake.0001", "測試資料；split=tune") in _questions(
        db
    )


def test_split_tune_runs_only_that_half(
    db: TestDatabase, env: Path, papers: dict[int, uuid.UUID], monkeypatch: pytest.MonkeyPatch
) -> None:
    assert _invoke("import-queries", input=MARKED.encode("utf-8")).exit_code == 0
    built = _built(monkeypatch)

    result = _invoke("search", "--split", "tune", "--min-similarity", "0.2")

    assert result.exit_code == 0, result.output
    lines = _lines(result.output)
    assert lines[:3] == [
        "這次只跑調整用（tune）那一半：2 題（split=tune）",
        "有 1 題沒分組，這次沒算",
        "查詢向量：2 次（search 題 2 題 × 不同的指示文字 1 種）",
    ]
    assert "題數：2（範圍 tracked；看前 10 名）" in lines
    assert sorted(query for _, query in built.calls) == ["區塊鏈治理", "平台採用"]
    assert not any(line.startswith(("    q02：", "    q03：", "    s01：")) for line in lines)
    [(settings, split, _, count, results)] = _runs(db)
    assert (split, count) == ("tune", 2)
    assert settings["values"] == {"query_instruction": None}
    assert list(results["floors"][0]["sets"]) == ["search"]
    assert execute(db, "SELECT query_sets FROM eval_run") == [(["search"],)]


def test_split_holdout_includes_its_similar_question(
    db: TestDatabase, env: Path, papers: dict[int, uuid.UUID], monkeypatch: pytest.MonkeyPatch
) -> None:
    assert _invoke("import-queries", input=MARKED.encode("utf-8")).exit_code == 0
    built = _built(monkeypatch)

    result = _invoke("search", "--split", "holdout", "--min-similarity", "0.2")

    assert result.exit_code == 0, result.output
    assert built.calls == [(None, "online reviews trust")]
    [(_, split, _, count, results)] = _runs(db)
    assert (split, count) == ("holdout", 2)
    assert sorted(results["floors"][0]["sets"]) == ["search", "similar"]


def test_without_split_every_question_runs_and_the_split_is_null(
    db: TestDatabase, env: Path, papers: dict[int, uuid.UUID], monkeypatch: pytest.MonkeyPatch
) -> None:
    assert _invoke("import-queries", input=MARKED.encode("utf-8")).exit_code == 0
    built = _built(monkeypatch)

    result = _invoke("search", "--min-similarity", "0.2")

    assert result.exit_code == 0, result.output
    lines = _lines(result.output)
    # 只有一組、沒有覆蓋、沒有分半：開頭和以前一樣，沒有分半與查詢向量那幾行。
    assert lines[0].startswith("搜尋評估（eval_run ")
    assert not any(line.startswith(("這次只跑", "查詢向量：", "第 1 組")) for line in lines)
    assert "題數：5（範圍 tracked；看前 10 名）" in lines
    assert sorted(query for _, query in built.calls) == SEARCH_QUERIES
    [(settings, split, _, count, _)] = _runs(db)
    assert (split, count) == (None, 5)
    assert settings["variant_count"] == 1


def test_split_with_no_question_in_that_half_sends_nothing(
    db: TestDatabase, env: Path, papers: dict[int, uuid.UUID], monkeypatch: pytest.MonkeyPatch
) -> None:
    assert _invoke("import-queries", input=SAMPLE.read_bytes()).exit_code == 0
    built = _built(monkeypatch)

    result = _invoke("search", "--split", "holdout")

    assert result.exit_code == 1
    assert _lines(result.output) == [
        "題目裡沒有保留用（holdout）那一半的題（split=holdout；沒分組的有 5 題），沒有存這次的"
        "評估：在題目檔的 note 標好分組後重新匯入"
    ]
    assert built.calls == []
    assert execute(db, "SELECT count(*) FROM eval_run") == [(0,)]


def test_inconsistent_split_refuses_the_whole_file_and_keeps_the_old_questions(
    db: TestDatabase, env: Path, papers: dict[int, uuid.UUID]
) -> None:
    assert _invoke("import-queries", input=SAMPLE.read_bytes()).exit_code == 0
    before = _questions(db)
    mixed = (
        "set,query_id,query,relevant_doi,note\n"
        "search,q01,平台採用,10.9999/fake.0001,split=tune\n"
        "search,q01,平台採用,10.9999/fake.0002,\n"
        "search,q02,online reviews trust,10.9999/fake.0002,split=holdout\n"
    )

    result = _invoke("import-queries", input=mixed.encode("utf-8"))

    assert result.exit_code == 1
    assert _lines(result.output) == [
        "題目檔有 1 個問題，什麼都沒有寫：",
        "- 第 2 列起的那一題（search q01）各列的分組標記不一樣：split=tune在第 2 列；沒標在第 3 列",
    ]
    assert "平台採用" not in result.output
    assert _questions(db) == before
    assert execute(db, "SELECT count(*) FROM eval_query WHERE split IS NOT NULL") == [(0,)]


# --- 同一份資料、封條、不收的選項 -----------------------------------------------------------------


def test_every_group_and_floor_of_a_question_reads_the_same_data(
    db: TestDatabase,
    database: Database,
    papers: dict[int, uuid.UUID],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # 第一組第一個下限跑完之後，另一條連線把正解排除（commit）；同一題的兩組 × 兩個下限仍讀同一份
    # 資料，四個名次一樣。
    import_eval_queries(
        SystemViewer(),
        database,
        _parsed("set,query_id,query,relevant_doi\nsearch,q01,平台採用,10.9999/fake.0001\n"),
    )
    real_retrieve = retrieve
    calls: list[int] = []

    def retrieve_then_write(*args: Any, **kwargs: Any) -> Any:
        page = real_retrieve(*args, **kwargs)
        calls.append(1)
        if len(calls) == 1:
            execute(db, "UPDATE paper SET excluded_reason = 'erratum' WHERE id = %s", papers[1])
        return page

    monkeypatch.setattr("radar.services.evaluation.retrieve", retrieve_then_write)
    provider = FakeQueries()
    with_a = CONFIG.model_copy(update={"query_instruction": INSTRUCTION_A})
    groups = [
        EvalVariantSetup(
            apply_eval_variant(1, (), embedding=CONFIG, retrieval=RETRIEVAL), _setup(provider)
        ),
        EvalVariantSetup(
            apply_eval_variant(
                2, (("query_instruction", INSTRUCTION_A),), embedding=CONFIG, retrieval=RETRIEVAL
            ),
            dataclasses.replace(_setup(provider), embedding=with_a),
        ),
    ]

    comparison = run_search_eval_variants(
        SystemViewer(), database, groups, min_similarities=[Decimal("0.2"), Decimal("0.3")]
    )

    assert len(calls) == 4
    ranks = [
        floor.sets[0].outcomes[0].legs[EvalLeg.FUSED].rank
        for run in comparison.runs
        for floor in run.report.floors
    ]
    assert ranks == [1, 1, 1, 1]
    assert [floor.sets[0].query_set for floor in comparison.runs[1].report.floors] == [
        EvalQuerySet.SEARCH
    ] * 2


def _instruction_setup(provider: Any, instruction: str | None) -> RetrievalSetup:
    return RetrievalSetup(
        embedding=CONFIG.model_copy(update={"query_instruction": instruction}),
        retrieval=RETRIEVAL,
        cloud_policy=CloudPolicy(),
        provider=provider,
        clock=lambda: NOW,
    )


def test_query_vector_is_sealed_to_its_instruction(
    db: TestDatabase, database: Database, papers: dict[int, uuid.UUID]
) -> None:
    provider = FakeQueries()
    with_a = _instruction_setup(provider, INSTRUCTION_A)
    with_b = _instruction_setup(provider, INSTRUCTION_B)
    without = _instruction_setup(provider, None)
    viewer = SystemViewer()
    vector = embed_retrieval_query(viewer, database, with_a, "平台採用")
    common: dict[str, Any] = {
        "query": "平台採用",
        "scope": RetrievalScope.TRACKED,
        "filters": PaperListFilters(),
        "k": 20,
    }

    assert vector.instruction == INSTRUCTION_A
    for other in (with_b, without):
        with pytest.raises(ValueError, match="指示文字"):
            retrieve(viewer, database, other, query_vector=vector, **common)
    # 只換掉物件上的指示文字（假裝是 B 的向量）：封條對不上。
    with pytest.raises(ValueError, match="不是 embed_retrieval_query 算出來的"):
        retrieve(
            viewer,
            database,
            with_b,
            query_vector=dataclasses.replace(vector, instruction=INSTRUCTION_B),
            **common,
        )
    # 對的設定照樣收、不再呼叫 provider。
    page = retrieve(viewer, database, with_a, query_vector=vector, **common)
    assert page.hits
    assert provider.queries == ["平台採用"]


@pytest.mark.parametrize(
    ("args", "expected"),
    [
        (
            ("--variant", "vector_weight=0.5"),
            [
                "--variant 有 1 個問題，沒有評估：",
                "- 第 1 組：不認得的鍵 'vector_weight'（只收 query_instruction）",
            ],
        ),
        (
            ("--variant", "query_instruction=a", "--variant", "query_instruction=a"),
            ["--variant 有 1 個問題，沒有評估：", "- 第 2 組和第 1 組實際的設定完全一樣"],
        ),
        (("--split", "Tune"), ["--split 只能是 tune 或 holdout（小寫）"]),
    ],
    ids=["unknown-key", "identical-groups", "capital-split"],
)
def test_bad_options_stop_before_sending(
    db: TestDatabase,
    env: Path,
    papers: dict[int, uuid.UUID],
    monkeypatch: pytest.MonkeyPatch,
    args: Sequence[str],
    expected: list[str],
) -> None:
    assert _invoke("import-queries", input=SAMPLE.read_bytes()).exit_code == 0
    built = _built(monkeypatch)

    result = _invoke("search", *args)

    assert result.exit_code == 1
    assert _lines(result.output) == expected
    assert built.instructions == []
    assert execute(db, "SELECT count(*) FROM eval_run") == [(0,)]
    assert execute(db, "SELECT count(*) FROM api_call") == [(0,)]
