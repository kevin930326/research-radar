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
from collections.abc import Callable, Sequence
from decimal import Decimal
from pathlib import Path
from typing import Any

import httpx2
import pytest
from pydantic import SecretStr

import radar.entrypoints.cli.evaluation as cli_evaluation
import radar.services.embeddings as services_embeddings
import radar.services.evaluation as services_evaluation
from radar.adapters.fake import FakeEmbeddingProvider
from radar.adapters.workers_ai import WorkersAiEmbeddingProvider
from radar.config import load_embedding_config, load_retrieval_config
from radar.domain.embeddings import (
    EmbeddingConfig,
    EmbeddingTransientError,
    estimate_embedding_tokens,
)
from radar.domain.evaluation import (
    EVAL_VARIANT_KEYS,
    EvalLeg,
    EvalQuerySet,
    EvalVariant,
    EvalVariantTarget,
    apply_eval_variant,
)
from radar.domain.paper_list import PaperListFilters
from radar.domain.policy import CloudPolicy, CloudSafeText, cloud_text
from radar.domain.retrieval import RetrievalScope
from radar.domain.viewer import SystemViewer
from radar.repo.db import Database
from radar.repo.evaluation import create_eval_run
from radar.services.embeddings import EmbeddingModelMismatchError
from radar.services.evaluation import (
    EvalVariantSetup,
    import_eval_queries,
    run_search_eval_variants,
)
from radar.services.retrieval import RetrievalSetup, embed_retrieval_query, retrieve
from tests.database import TestDatabase
from tests.integration.test_embeddings import CONFIG, MODEL
from tests.integration.test_retrieval import FAR, QUERY, RETRIEVAL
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
from tests.integration.test_search_query_quota import FAKE_ACCOUNT, FAKE_TOKEN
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


# `--variant` 的鍵不寫死：對照表加鍵（PR B 之後）不用改測試。不認得的鍵用一定不會成為設定名的假鍵。
UNKNOWN_KEY = "no_such_key"


def _expected_values(env: Path, **overrides: object) -> dict[str, object]:
    """`eval_run.settings.values` 的期望值：對照表的每個鍵都在，值是 CLI 讀到的設定（`env` 那份
    設定資料夾）裡實際的值（`Decimal` 存字串），`overrides` 是這組覆蓋過的值（呼叫端照字面寫）。"""
    paths = {"RADAR_CONFIG_DIR": str(env)}
    embedding, retrieval = load_embedding_config(paths), load_retrieval_config(paths)
    values: dict[str, object] = {}
    for key, spec in EVAL_VARIANT_KEYS.items():
        source = embedding if spec.target is EvalVariantTarget.EMBEDDING else retrieval
        value = getattr(source, spec.field)
        values[key] = str(value) if isinstance(value, Decimal) else value
    assert set(overrides) <= set(values)
    return values | overrides


class Instructed(FakeQueries):
    """帶指示文字的 `FakeQueries`（和真的 adapter 一樣報出建立時帶的指示文字，審查 H1）。"""

    def __init__(self, instruction: str | None, *, fail: bool = False) -> None:
        super().__init__(fail=fail)
        self.query_instruction = instruction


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
            # 和真的 adapter 一樣報出建立時帶的指示文字（服務送出前核對，審查 H1）。
            query_instruction = instruction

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
    # 對照表的每個鍵都記下（不只覆蓋的那個），值是設定裡實際的值。
    assert set(plain_settings["values"]) == set(EVAL_VARIANT_KEYS)
    assert plain_settings["values"]["query_instruction"] is None
    assert (plain_settings, plain_split) == (
        {
            "format_version": 1,
            "variant": 1,
            "variant_count": 1,
            "overridden": [],
            "values": _expected_values(env, query_instruction=None),
        },
        None,
    )
    runs = _runs(db)
    assert [set(row[0]["values"]) for row in runs] == [set(EVAL_VARIANT_KEYS)] * 2
    assert [row[0]["values"]["query_instruction"] for row in runs] == [INSTRUCTION_A, INSTRUCTION_B]
    assert [row[:4] for row in runs] == [
        (
            {
                "format_version": 1,
                "variant": number,
                "variant_count": 2,
                "overridden": ["query_instruction"],
                "values": _expected_values(env, query_instruction=instruction),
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
    # 備註整格存（去頭尾空白，沿用匯入規則；分組標記不從備註拿掉）。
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
    assert set(settings["values"]) == set(EVAL_VARIANT_KEYS)
    assert settings["values"] == _expected_values(env, query_instruction=None)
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
    with_a = CONFIG.model_copy(update={"query_instruction": INSTRUCTION_A})
    groups = [
        EvalVariantSetup(
            apply_eval_variant(1, (), embedding=CONFIG, retrieval=RETRIEVAL),
            _setup(Instructed(None)),
        ),
        EvalVariantSetup(
            apply_eval_variant(
                2, (("query_instruction", INSTRUCTION_A),), embedding=CONFIG, retrieval=RETRIEVAL
            ),
            dataclasses.replace(_setup(Instructed(INSTRUCTION_A)), embedding=with_a),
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
    provider = Instructed(INSTRUCTION_A)
    with_a = _instruction_setup(provider, INSTRUCTION_A)
    with_b = _instruction_setup(Instructed(INSTRUCTION_B), INSTRUCTION_B)
    without = _instruction_setup(Instructed(None), None)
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
            ("--variant", f"{UNKNOWN_KEY}=0.5"),
            [
                "--variant 有 1 個問題，沒有評估：",
                f"- 第 1 組：不認得的鍵 '{UNKNOWN_KEY}'（只收 {'、'.join(EVAL_VARIANT_KEYS)}）",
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


# --- 審查修正（epic-4c PR A 審查 H1、M6、M7、M8） ----------------------------------------------


class _Requests:
    """記下 Workers AI adapter 送出的請求（不該有任何一個）。"""

    def __init__(self) -> None:
        self.requests: list[httpx2.Request] = []

    def __call__(self, request: httpx2.Request) -> httpx2.Response:
        self.requests.append(request)
        raise AssertionError("指示文字對不上時不該送出")


def _count_calls(monkeypatch: pytest.MonkeyPatch, owner: object, name: str) -> list[object]:
    """把 `owner.name` 包一層：照常呼叫原本的函式，並記下每次呼叫（直接觀察「有沒有被呼叫」，
    不只看事後留下的紀錄；先占再釋放、先讀再丟錯都抓得到）。"""
    original = getattr(owner, name)
    calls: list[object] = []

    def counted(*args: Any, **kwargs: Any) -> Any:
        calls.append(name)
        return original(*args, **kwargs)

    monkeypatch.setattr(owner, name, counted)
    return calls


def test_provider_built_for_another_instruction_is_refused_before_sending(
    db: TestDatabase,
    database: Database,
    papers: dict[int, uuid.UUID],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # 審查 H1：B 指示的設定配上 A 指示建的 provider（假的與真的 adapter 都試）→ 丟錯、provider 沒被
    # 呼叫、沒占額度（占額度的函式一次都沒被呼叫）、`api_call` 沒有新的列。
    reserved = _count_calls(monkeypatch, services_embeddings._QueryLedger, "start")
    holds = _count_calls(monkeypatch, services_embeddings, "create_embedding_quota_hold")
    fake = FakeEmbeddingProvider(dimensions=8, model_id=MODEL, query_instruction=INSTRUCTION_A)
    sent = _Requests()
    adapter = WorkersAiEmbeddingProvider(
        SecretStr(FAKE_ACCOUNT),
        SecretStr(FAKE_TOKEN),
        CONFIG.api,
        model_id=MODEL,
        dimensions=8,
        query_instruction=INSTRUCTION_A,
        transport=httpx2.MockTransport(sent),
    )
    instructed = Instructed(INSTRUCTION_A)

    with adapter:
        for provider in (fake, adapter, instructed):
            for instruction in (INSTRUCTION_B, None):
                with pytest.raises(EmbeddingModelMismatchError, match="指示文字"):
                    embed_retrieval_query(
                        SystemViewer(),
                        database,
                        _instruction_setup(provider, instruction),
                        "平台採用",
                    )

    assert fake.query_calls == []
    assert sent.requests == []
    assert instructed.queries == []
    assert execute(db, "SELECT count(*) FROM api_call") == [(0,)]
    assert execute(db, "SELECT count(*) FROM embedding_quota_hold") == [(0,)]
    assert (reserved, holds) == ([], [])
    # 對的配對照常送（同一個 provider、A 指示的設定）；占額度的函式這時才被呼叫（包裝有效）。
    embed_retrieval_query(
        SystemViewer(), database, _instruction_setup(instructed, INSTRUCTION_A), "平台採用"
    )
    assert instructed.queries == ["平台採用"]
    assert (reserved, holds) == (["start"], ["create_embedding_quota_hold"])


def test_eval_checks_every_groups_provider_before_reading_any_question(
    db: TestDatabase,
    database: Database,
    papers: dict[int, uuid.UUID],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # 審查 H1：第 2 組的設定是 B 指示、provider 卻是 A 指示建的 → 讀題目、送任何查詢之前就丟錯
    # （第 1 組也一次都沒送；讀題與占額度的函式一次都沒被呼叫）、不存 eval_run。
    import_eval_queries(SystemViewer(), database, _parsed(SAMPLE.read_text(encoding="utf-8")))
    read = _count_calls(monkeypatch, services_evaluation, "list_eval_queries")
    reserved = _count_calls(monkeypatch, services_embeddings._QueryLedger, "start")
    holds = _count_calls(monkeypatch, services_embeddings, "create_embedding_quota_hold")
    first_provider, second_provider = Instructed(None), Instructed(INSTRUCTION_A)
    groups = [
        EvalVariantSetup(
            apply_eval_variant(1, (), embedding=CONFIG, retrieval=RETRIEVAL),
            _instruction_setup(first_provider, None),
        ),
        EvalVariantSetup(
            apply_eval_variant(
                2, (("query_instruction", INSTRUCTION_B),), embedding=CONFIG, retrieval=RETRIEVAL
            ),
            _instruction_setup(second_provider, INSTRUCTION_B),
        ),
    ]

    with pytest.raises(EmbeddingModelMismatchError, match="第 2 組"):
        run_search_eval_variants(
            SystemViewer(), database, groups, min_similarities=[Decimal("0.2")]
        )

    assert (first_provider.queries, second_provider.queries) == ([], [])
    assert (read, reserved, holds) == ([], [], [])
    assert execute(db, "SELECT count(*) FROM api_call") == [(0,)]
    assert execute(db, "SELECT count(*) FROM eval_run") == [(0,)]
    # 包裝有效：評估讀題目走的就是被包的函式。
    services_evaluation._prepare(SystemViewer(), database, None)
    assert read == ["list_eval_queries"]


class _Fixed(Instructed):
    """不管查詢是什麼都回同一個向量（每段指示文字一個，排出不同的名次）。"""

    def __init__(self, instruction: str | None, vector: Sequence[float]) -> None:
        super().__init__(instruction)
        self._vector = list(vector)

    def embed_query(self, text: CloudSafeText) -> list[float]:
        self.queries.append(cloud_text(text))
        return list(self._vector)


def test_each_group_is_ranked_with_its_own_instructions_vector(
    db: TestDatabase, database: Database, papers: dict[int, uuid.UUID]
) -> None:
    # 審查 M6：A 指示回 FAR、不帶指示回 QUERY，兩組排出不同的名次；逐組核對存下來的名次。
    # 正解 fake.0003 和 FAR 的相似度 0.87（向量腿第 1 名）、和 QUERY 的 0.5（第 4 名）。
    import_eval_queries(
        SystemViewer(),
        database,
        _parsed("set,query_id,query,relevant_doi\nsearch,q01,平台採用,10.9999/fake.0003\n"),
    )
    with_a, without = _Fixed(INSTRUCTION_A, FAR), _Fixed(None, QUERY)
    groups = [
        EvalVariantSetup(
            apply_eval_variant(
                1, (("query_instruction", INSTRUCTION_A),), embedding=CONFIG, retrieval=RETRIEVAL
            ),
            _instruction_setup(with_a, INSTRUCTION_A),
        ),
        EvalVariantSetup(
            apply_eval_variant(
                2, (("query_instruction", None),), embedding=CONFIG, retrieval=RETRIEVAL
            ),
            _instruction_setup(without, None),
        ),
    ]

    comparison = run_search_eval_variants(
        SystemViewer(), database, groups, min_similarities=[Decimal("0.2")]
    )

    assert (with_a.queries, without.queries) == (["平台採用"], ["平台採用"])
    ranks = [
        run.report.floors[0].sets[0].outcomes[0].legs[EvalLeg.VECTOR].rank
        for run in comparison.runs
    ]
    assert ranks == [1, 4]
    stored = [
        (settings["values"]["query_instruction"], results["floors"][0]["sets"]["search"])
        for settings, _, _, _, results in _runs(db)
    ]
    assert [(instruction, s["questions"][0]["ranks"]["vector"]) for instruction, s in stored] == [
        (INSTRUCTION_A, 1),
        (None, 4),
    ]


class _FailLater:
    """假的 `build_embedding_provider`：每段指示文字一個 provider；全部 provider 合計的前 `ok` 次
    呼叫照常回向量（第 `ok` 次回完之後呼叫 `after_ok`），之後的呼叫都丟 `error`。"""

    def __init__(
        self, error: Exception, *, ok: int, after_ok: Callable[[], None] | None = None
    ) -> None:
        self.error = error
        self.ok = ok
        self.after_ok = after_ok
        self.calls = 0
        self.providers: list[Instructed] = []

    def __call__(self, settings: object, embedding: EmbeddingConfig) -> Instructed:
        del settings
        owner = self

        class Failing(Instructed):
            def embed_query(self, text: CloudSafeText) -> list[float]:
                owner.calls += 1
                if owner.calls > owner.ok:
                    raise owner.error
                vector = super().embed_query(text)
                if owner.calls == owner.ok and owner.after_ok is not None:
                    owner.after_ok()
                return vector

        provider = Failing(embedding.query_instruction)
        self.providers.append(provider)
        return provider


def _use_up_todays_quota(db: TestDatabase) -> Callable[[], None]:
    """今天（UTC）的額度在這之後就放不下任何查詢（背景向量化記了一大筆用量）。"""

    def use_up() -> None:
        execute(
            db,
            "INSERT INTO api_call (source, operation, http_status, cost_usd,"
            " estimated_input_tokens, called_at)"
            " VALUES ('workers_ai', 'embed_documents', 200, 0, 1000000000, %s)",
            NOW,
        )

    return use_up


@pytest.mark.parametrize("failure", ["quota", "unreachable"])
def test_failure_after_the_first_question_saves_nothing_and_closes_every_provider(
    db: TestDatabase,
    env: Path,
    papers: dict[int, uuid.UUID],
    monkeypatch: pytest.MonkeyPatch,
    failure: str,
) -> None:
    # 審查 M7：第一題兩段指示文字都轉成功，第二題轉第一段時額度用完（送出前占不到額度、不呼叫
    # provider）／連不上 → 一筆 eval_run 都不存、已建的 provider 都關掉；已經送出的照樣記帳。
    assert _invoke("import-queries", input=SAMPLE.read_bytes()).exit_code == 0
    if failure == "quota":
        built = _FailLater(
            AssertionError("額度用完後不該再送"), ok=2, after_ok=_use_up_todays_quota(db)
        )
        message = "Workers AI 今天的額度用完了，沒有存這次的評估（明天再跑）"
        outcome, calls = "quota_exhausted", 2
    else:
        built = _FailLater(EmbeddingTransientError("連不上（測試）"), ok=2)
        message = "查詢沒能轉成向量（Workers AI 連不上或回了錯），沒有存這次的評估；細節見日誌"
        outcome, calls = "unreachable", 3
    monkeypatch.setattr(cli_evaluation, "build_embedding_provider", built)

    result = _invoke(
        "search",
        "--variant",
        f"query_instruction={INSTRUCTION_A}",
        "--variant",
        "query_instruction=none",
    )

    assert result.exit_code == 1
    assert _lines(result.output) == [message]
    assert built.calls == calls
    assert len(built.providers) == 2
    assert all(provider.closed for provider in built.providers)
    assert execute(db, "SELECT count(*) FROM eval_run") == [(0,)]
    queries = [row[1] for row in _api_calls(db) if row[0] == "embed_query"]
    assert queries == ["succeeded", "succeeded", outcome]


def test_retrieve_runs_inside_a_read_only_repeatable_read_transaction(
    db: TestDatabase,
    database: Database,
    papers: dict[int, uuid.UUID],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # 審查 M8：交給 retrieve 的那條連線上，交易一定是唯讀＋REPEATABLE READ（search 與 similar 題、
    # 每組每個下限都看）。
    import_eval_queries(SystemViewer(), database, _parsed(SAMPLE.read_text(encoding="utf-8")))
    real_retrieve = retrieve
    seen: list[tuple[str, str]] = []

    def checking(*args: Any, **kwargs: Any) -> Any:
        connection = kwargs["connection"]
        seen.append(
            (
                str(connection.exec_driver_sql("SHOW transaction_isolation").scalar()),
                str(connection.exec_driver_sql("SHOW transaction_read_only").scalar()),
            )
        )
        return real_retrieve(*args, **kwargs)

    monkeypatch.setattr("radar.services.evaluation.retrieve", checking)
    groups = [
        EvalVariantSetup(
            apply_eval_variant(1, (), embedding=CONFIG, retrieval=RETRIEVAL),
            _instruction_setup(Instructed(None), None),
        ),
        EvalVariantSetup(
            apply_eval_variant(
                2, (("query_instruction", INSTRUCTION_A),), embedding=CONFIG, retrieval=RETRIEVAL
            ),
            _instruction_setup(Instructed(INSTRUCTION_A), INSTRUCTION_A),
        ),
    ]

    comparison = run_search_eval_variants(
        SystemViewer(), database, groups, min_similarities=[Decimal("0.2"), Decimal("0.3")]
    )

    questions = comparison.ran_questions
    assert questions == 5
    # 5 題（search 4、similar 1）× 2 組 × 2 個下限。
    assert seen == [("repeatable read", "on")] * (questions * 4)


def test_cli_names_the_instruction_when_the_provider_does_not_match(
    db: TestDatabase, env: Path, papers: dict[int, uuid.UUID], monkeypatch: pytest.MonkeyPatch
) -> None:
    # 確認審查新問題 2：指示文字對不上時，CLI 的開頭不能只說是「向量模型」的問題。設定沒有指示文字、
    # 建出來的 provider 卻帶 A 指示 → 退出碼 1、沒送、沒存。
    assert _invoke("import-queries", input=SAMPLE.read_bytes()).exit_code == 0
    provider = Instructed(INSTRUCTION_A)
    monkeypatch.setattr(
        cli_evaluation, "build_embedding_provider", lambda settings, embedding: provider
    )

    result = _invoke("search", "--min-similarity", "0.2")

    assert result.exit_code == 1
    assert _lines(result.output) == [
        "向量模型或指示文字的設定對不上，沒有送任何請求：",
        "- 第 1 組的 provider 帶的指示文字和這組的 query_instruction 不同",
    ]
    assert provider.queries == []
    assert execute(db, "SELECT count(*) FROM eval_run") == [(0,)]
    assert execute(db, "SELECT count(*) FROM api_call") == [(0,)]


# --- 兩條腿的權重與比對方式（epic-4c PR B、ADR-0067） --------------------------------------------

# 兩題的正解都是 fake.0002（標題 "Made-up trust in online reviews"）。q01 的每個字 fake.0002 都有；
# q02 沒有任何一篇三個字都有（`all` 對不到）；`any` 時 fake.0002 對到兩個字、fake.0004 對到一個。
LEG_QUESTIONS = (
    "set,query_id,query,relevant_doi\n"
    "search,q01,online reviews trust,10.9999/fake.0002\n"
    "search,q02,trust online cloud,10.9999/fake.0002\n"
)
# 假 provider 照這張表回向量。q01 用 FAR：向量腿只有 3（0.87）、2（0.8）過下限，2 排第 2；q02 用
# QUERY：向量腿 1、4、2、3，2 排第 3。
LEG_VECTORS: dict[str, tuple[float, ...]] = {
    "online reviews trust": FAR,
    "trust online cloud": QUERY,
}


class _LegVectors:
    """假的 `build_embedding_provider`：每次建立記下帶的指示文字，回一個照 `LEG_VECTORS` 回向量的
    假 provider（每次 `embed_query` 記下查詢）。"""

    def __init__(self) -> None:
        self.instructions: list[str | None] = []
        self.queries: list[str] = []
        self.providers: list[Instructed] = []

    def __call__(self, settings: object, embedding: EmbeddingConfig) -> Instructed:
        del settings
        self.instructions.append(embedding.query_instruction)
        queries = self.queries

        class Legs(Instructed):
            def embed_query(self, text: CloudSafeText) -> list[float]:
                queries.append(cloud_text(text))
                return list(LEG_VECTORS[cloud_text(text)])

        provider = Legs(embedding.query_instruction)
        self.providers.append(provider)
        return provider


def _search_ranks(results: dict[str, Any]) -> dict[str, dict[str, int | None]]:
    """一筆 `eval_run.results` 的 search 題：題號 → 三組排名的命中名次。"""
    questions = results["floors"][0]["sets"]["search"]["questions"]
    return {question["query_id"]: question["ranks"] for question in questions}


@pytest.mark.parametrize(
    ("first", "second", "key", "values", "ranks"),
    [
        (
            "text_weight=1",
            "text_weight=0",
            "text_weight",
            ("1", "0"),
            (
                # 等權：q01 的 2 兩條腿都有，融合第 1；q02 全文檢索腿沒結果，只剩向量腿的第 3。
                {
                    "q01": {"text": 1, "vector": 2, "fused": 1},
                    "q02": {"text": None, "vector": 3, "fused": 3},
                },
                # 全文檢索腿權重 0＝沒有那條腿：q01 只剩向量腿的第 2。
                {
                    "q01": {"text": None, "vector": 2, "fused": 2},
                    "q02": {"text": None, "vector": 3, "fused": 3},
                },
            ),
        ),
        (
            "text_match=all",
            "text_match=any",
            "text_match",
            ("all", "any"),
            (
                {
                    "q01": {"text": 1, "vector": 2, "fused": 1},
                    "q02": {"text": None, "vector": 3, "fused": 3},
                },
                # any：q02 的全文檢索腿 2 排第 1（對到兩個字），融合後從第 3 升到第 1。
                {
                    "q01": {"text": 1, "vector": 2, "fused": 1},
                    "q02": {"text": 1, "vector": 3, "fused": 1},
                },
            ),
        ),
    ],
    ids=["leg-weight", "text-match"],
)
def test_groups_differing_in_leg_settings_embed_once_and_rank_by_their_own_settings(
    db: TestDatabase,
    env: Path,
    papers: dict[int, uuid.UUID],
    monkeypatch: pytest.MonkeyPatch,
    first: str,
    second: str,
    key: str,
    values: tuple[str, str],
    ranks: tuple[dict[str, dict[str, int | None]], dict[str, dict[str, int | None]]],
) -> None:
    # 兩組只差權重或比對方式：只建一個 provider、每題只轉一次向量；兩筆 eval_run 各記自己的設定，
    # 結果照各自的設定排（兩組排出不同的名次）。
    assert _invoke("import-queries", input=LEG_QUESTIONS.encode("utf-8")).exit_code == 0
    built = _LegVectors()
    monkeypatch.setattr(cli_evaluation, "build_embedding_provider", built)

    result = _invoke("search", "--variant", first, "--variant", second, "--min-similarity", "0.2")

    assert result.exit_code == 0, result.output
    assert built.instructions == [None]
    assert all(provider.closed for provider in built.providers)
    assert sorted(built.queries) == sorted(LEG_VECTORS)
    assert [(operation, outcome) for operation, outcome, _ in _api_calls(db)] == [
        ("embed_query", "succeeded")
    ] * 2
    lines = _lines(result.output)
    assert "查詢向量：2 次（search 題 2 題 × 不同的指示文字 1 種）" in lines
    assert [f"第 1 組：{first}", f"第 2 組：{second}"] == [
        line for line in lines if line.startswith("第 ") and "組：" in line
    ]
    runs = _runs(db)
    assert [settings for settings, *_ in runs] == [
        {
            "format_version": 1,
            "variant": number,
            "variant_count": 2,
            "overridden": [key],
            "values": _expected_values(env, **{key: value}),
        }
        for number, value in ((1, values[0]), (2, values[1]))
    ]
    assert [_search_ranks(results) for *_, results in runs] == list(ranks)
