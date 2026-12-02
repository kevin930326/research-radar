"""`radar eval search` 的中文查詢翻譯（epic-4g、ADR-0068）對真的 PostgreSQL（和
`test_search_eval.py` 同一套假資料）：

- 兩組都打開翻譯時，同一題只翻一次、各組共用；英文翻譯的向量也只轉一次（只有向量腿要英文的組用）。
- 報告開頭印要翻幾題、呼叫幾次、成功與失敗（照代碼）、帳本的費用；報告與輸出都沒有翻譯結果。
- 翻譯失敗的題照原文跑（和翻譯關著的組同一個結果），不算錯。
- 評估重用的翻譯：打開翻譯時重用查詢向量一定要帶翻譯；別處自己建的、換過內容的、別句查詢的都不收；
  向量腿要英文時一定要帶英文翻譯的向量。
- CLI：`--variant query_translate=…` 寫錯、或打開翻譯卻沒有 Anthropic 金鑰：退出碼 1、不存
  `eval_run`、不呼叫模型。
- Codex 主審查後補的：向量腿權重 0 的組不轉英文向量（M8）、收尾失敗的翻譯照樣算呼叫與費用（M9）、
  翻譯失敗時整份輸出沒有題目原文與模型回的文字（M15）。翻譯的總時限用正式的預設 1.5 秒（M16）。

模型是假的（照查詢回準備好的假翻譯），向量 provider 也是假的；查詢、翻譯、論文、DOI 都是
測試自己編的。
"""

import dataclasses
import uuid
from collections.abc import Mapping, Sequence
from decimal import Decimal
from pathlib import Path
from types import TracebackType
from typing import Any

import pytest

import radar.entrypoints.cli.evaluation as cli_evaluation
import radar.services.llm_gateway as llm_gateway
from radar.adapters.fake.llm import fake_completion
from radar.domain.evaluation import (
    TranslationTally,
    apply_eval_variant,
    render_search_eval_comparison,
)
from radar.domain.llm import LlmRequest, LlmResult, interpret_completion
from radar.domain.paper_list import PaperListFilters
from radar.domain.policy import CloudPolicy, CloudSafeText, cloud_text
from radar.domain.retrieval import RetrievalConfig, RetrievalScope
from radar.domain.viewer import SystemViewer
from radar.repo.db import Database
from radar.services import query_translation
from radar.services.evaluation import (
    EvalVariantSetup,
    import_eval_queries,
    run_search_eval_variants,
)
from radar.services.query_translation import QueryTranslationSetup
from radar.services.retrieval import RetrievalSetup, embed_retrieval_query, retrieve
from tests.database import ROOT, TestDatabase
from tests.integration.test_embeddings import CONFIG
from tests.integration.test_retrieval import RETRIEVAL
from tests.integration.test_search_eval import (
    NOW,
    SAMPLE,
    FakeQueries,
    _invoke,
    _lines,
    _parsed,
    database,
    db,
    env,
    papers,
)
from tests.llm_support import budget_config, execute, gateway_config

__all__ = ["database", "db", "env", "papers"]  # pytest 的 fixture 從 test_search_eval 借來

# 範例檔的三題中文搜尋題 → 假模型的回答（數位推力故意回中文：驗不過、照原文跑）。
ANSWERS: Mapping[str, str] = {
    "平台採用": "made-up platform adoption",
    "數位推力": "數位的推力",
    "區塊鏈治理": "made-up ledger governance",
}
TRANSLATED = ("made-up platform adoption", "made-up ledger governance")
ENGLISH_VECTORS: Mapping[str, Sequence[float]] = {
    "made-up platform adoption": (0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 0.0, 0.0),
    "made-up ledger governance": (0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 0.0),
}


def _config(**changes: object) -> RetrievalConfig:
    # 翻譯的總時限用正式的預設 1.5 秒（Codex 審查 M16）。
    return RetrievalConfig.model_validate(RETRIEVAL.model_dump() | changes)


class WithEnglish(FakeQueries):
    """`FakeQueries` 加上假翻譯的向量。"""

    def embed_query(self, text: CloudSafeText) -> list[float]:
        value = cloud_text(text)
        if value in ENGLISH_VECTORS:
            self.queries.append(value)
            return list(ENGLISH_VECTORS[value])
        return super().embed_query(text)


class ByQuery:
    """假的 `LlmProvider`：看送出的 query 文件區塊是哪一句，回準備好的假翻譯；記下每次是哪一句。
    可以當 context manager（CLI 用 `with`）。"""

    def __init__(self) -> None:
        self.asked: list[str] = []

    def complete(self, request: LlmRequest) -> LlmResult:
        sent = cloud_text(request.content[0])
        [query] = [query for query in ANSWERS if f">{query}<" in sent]
        self.asked.append(query)
        return interpret_completion(request, fake_completion(ANSWERS[query]))

    def __enter__(self) -> ByQuery:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        return None


@pytest.fixture(autouse=True)
def fresh_cache() -> None:
    query_translation.clear_translation_cache()


def _translation(provider: Any) -> QueryTranslationSetup:
    return QueryTranslationSetup(
        provider=provider,
        gateway=gateway_config(ROOT / "prompts"),
        budget=budget_config(query_translate="1"),
        clock=lambda: NOW,
    )


def _setup(provider: Any, retrieval: RetrievalConfig, translation: Any) -> RetrievalSetup:
    return RetrievalSetup(
        embedding=CONFIG,
        retrieval=retrieval,
        cloud_policy=CloudPolicy(),
        provider=provider,
        clock=lambda: NOW,
        translation=translation,
    )


def _ledger_cost(db: TestDatabase) -> Decimal:
    [(total,)] = execute(
        db,
        "SELECT COALESCE(sum(c.cost_usd), 0) FROM llm_call c JOIN derivation_run r"
        " ON r.id = c.run_id WHERE r.task = 'query_translate'",
    )
    return Decimal(total)


def test_groups_share_one_translation_per_question(
    db: TestDatabase, database: Database, papers: dict[int, uuid.UUID]
) -> None:
    import_eval_queries(SystemViewer(), database, _parsed(SAMPLE.read_text(encoding="utf-8")))
    vectors = WithEnglish()
    llm = ByQuery()
    translation = _translation(llm)
    off = _config()
    original = _config(query_translate=True)
    english = _config(query_translate=True, vector_query="english")
    variants = [
        EvalVariantSetup(
            apply_eval_variant(1, (), embedding=CONFIG, retrieval=off),
            _setup(vectors, off, translation),
        ),
        EvalVariantSetup(
            apply_eval_variant(2, (("query_translate", True),), embedding=CONFIG, retrieval=off),
            _setup(vectors, original, translation),
        ),
        EvalVariantSetup(
            apply_eval_variant(
                3,
                (("query_translate", True), ("vector_query", "english")),
                embedding=CONFIG,
                retrieval=off,
            ),
            _setup(vectors, english, translation),
        ),
    ]

    comparison = run_search_eval_variants(
        SystemViewer(), database, variants, min_similarities=[Decimal("0.2")]
    )

    # 三題中文搜尋題各翻一次（兩組打開翻譯也只翻一次）；英文翻譯成功的兩題各轉一次向量。
    assert sorted(llm.asked) == sorted(ANSWERS)
    assert sorted(vectors.queries) == sorted(
        ["平台採用", "online reviews trust", "數位推力", "區塊鏈治理", *TRANSLATED]
    )
    assert execute(
        db,
        "SELECT status, failure_reason, count(*) FROM derivation_run"
        " WHERE task = 'query_translate' GROUP BY 1, 2 ORDER BY 1",
    ) == [("failed", "query_translate_not_latin", 1), ("succeeded", None, 2)]
    assert comparison.translation == TranslationTally(
        questions=3,
        calls=3,
        succeeded=2,
        failures=(("query_translate_not_latin", 1),),
        cost_usd=_ledger_cost(db),
    )
    assert comparison.translation.cost_usd > 0
    # 每組記下自己的翻譯設定。
    settings = [
        row[0] for row in execute(db, "SELECT settings FROM eval_run ORDER BY created_at, id")
    ]
    assert sorted(
        (item["values"]["query_translate"], item["values"]["vector_query"]) for item in settings
    ) == [(False, "original"), (True, "english"), (True, "original")]
    # 報告開頭兩行是翻譯的統計；整份報告沒有翻譯結果。
    lines = render_search_eval_comparison(comparison)
    assert lines[:2] == [
        "查詢翻譯：要翻 3 題（同一題各組共用一次翻譯），呼叫模型 3 次，成功 2 次，失敗 1 次"
        "（query_translate_not_latin 1）",
        f"查詢翻譯的費用（帳本）：{_ledger_cost(db)} 美元；翻譯失敗的題照原文搜尋",
    ]
    report = "\n".join(lines)
    assert all(text not in report for text in (*TRANSLATED, "數位的推力"))


def test_reused_vectors_need_the_matching_translation(
    db: TestDatabase, database: Database, papers: dict[int, uuid.UUID]
) -> None:
    vectors = WithEnglish()
    on = _setup(vectors, _config(query_translate=True), _translation(ByQuery()))
    english = _setup(
        vectors, _config(query_translate=True, vector_query="english"), _translation(ByQuery())
    )
    viewer = SystemViewer()
    query_vector = embed_retrieval_query(viewer, database, on, "平台採用")
    made = query_translation.translate_query(database, on.translation, on.retrieval, "平台採用")
    other = query_translation.translate_query(database, on.translation, on.retrieval, "數位推力")
    assert made.text == "made-up platform adoption"

    def run(setup: RetrievalSetup, **reuse: Any) -> object:
        return retrieve(
            viewer,
            database,
            setup,
            query="平台採用",
            query_vector=query_vector,
            scope=RetrievalScope.TRACKED,
            filters=PaperListFilters(),
            k=20,
            **reuse,
        )

    with pytest.raises(ValueError, match="要同時給 translation"):
        run(on)
    with pytest.raises(ValueError, match="不是 translate_query 產生的"):
        run(on, translation=dataclasses.replace(made, text="made-up other words"))
    with pytest.raises(ValueError, match="不是這句查詢的翻譯"):
        run(on, translation=other)
    with pytest.raises(ValueError, match="要給 english_vector"):
        run(english, translation=made)
    with pytest.raises(ValueError, match="不能給 english_vector"):
        run(on, translation=made, english_vector=query_vector)
    with pytest.raises(ValueError, match="english_vector 和這次的 query"):
        run(english, translation=made, english_vector=query_vector)
    # 翻譯關著時不收翻譯。
    with pytest.raises(ValueError, match="不能給 translation"):
        run(_setup(vectors, _config(), None), translation=made)
    english_vector = embed_retrieval_query(viewer, database, english, made.text)
    assert run(english, translation=made, english_vector=english_vector) == run(
        english, translation=made, english_vector=english_vector
    )


# --- CLI ---------------------------------------------------------------------------------------


def test_cli_prints_the_tally_and_never_the_translation(
    db: TestDatabase,
    env: Path,
    papers: dict[int, uuid.UUID],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert _invoke("import-queries", input=SAMPLE.read_bytes()).exit_code == 0
    llm = ByQuery()
    monkeypatch.setattr(cli_evaluation, "build_embedding_provider", lambda *_: WithEnglish())
    monkeypatch.setattr(cli_evaluation, "build_query_translation_provider", lambda *_: llm)
    monkeypatch.setenv("RADAR_ANTHROPIC_API_KEY", "sk-ant-FAKE-eval-key")

    result = _invoke(
        "search",
        "--variant",
        "query_translate=on",
        "--variant",
        "query_translate=off",
        "--min-similarity",
        "0.2",
    )

    assert result.exit_code == 0, result.output
    lines = _lines(result.output)
    assert lines[0].startswith("查詢翻譯：要翻 3 題（同一題各組共用一次翻譯），呼叫模型 3 次")
    assert sorted(llm.asked) == sorted(ANSWERS)
    assert "第 1 組：query_translate=on" in lines
    assert "第 2 組：query_translate=off" in lines
    # 報告與日誌（含 JSON 那幾行）都沒有翻譯結果。
    assert all(text not in result.output for text in (*TRANSLATED, "數位的推力"))
    assert execute(db, "SELECT count(*) FROM eval_run") == [(2,)]


@pytest.mark.parametrize(
    ("variant", "message"),
    [
        ("query_translate=yes", "--variant 有 1 個問題"),
        ("vector_query=chinese", "--variant 有 1 個問題"),
        ("query_translate=on", "RADAR_ANTHROPIC_API_KEY"),
    ],
    ids=["bad-switch", "bad-vector-query", "no-key"],
)
def test_cli_refuses_bad_variants_and_a_missing_key(
    db: TestDatabase,
    env: Path,
    papers: dict[int, uuid.UUID],
    monkeypatch: pytest.MonkeyPatch,
    variant: str,
    message: str,
) -> None:
    assert _invoke("import-queries", input=SAMPLE.read_bytes()).exit_code == 0
    vectors = WithEnglish()
    monkeypatch.setattr(cli_evaluation, "build_embedding_provider", lambda *_: vectors)
    monkeypatch.delenv("RADAR_ANTHROPIC_API_KEY", raising=False)

    result = _invoke("search", "--variant", variant, "--min-similarity", "0.2")

    assert result.exit_code == 1
    assert message in result.output
    assert vectors.queries == []
    assert execute(db, "SELECT count(*) FROM eval_run") == [(0,)]
    assert execute(db, "SELECT count(*) FROM derivation_run WHERE task = 'query_translate'") == [
        (0,)
    ]


# --- Codex 主審查後的修正（M8、M9、M15） ---------------------------------------------------------


def test_zero_vector_weight_groups_get_no_english_vectors(
    db: TestDatabase, database: Database, papers: dict[int, uuid.UUID]
) -> None:
    """M8：打開翻譯、`vector_query=english` 但向量腿權重是 0 的組，不為它轉英文向量。"""
    import_eval_queries(SystemViewer(), database, _parsed(SAMPLE.read_text(encoding="utf-8")))
    vectors = WithEnglish()
    llm = ByQuery()
    off = _config()
    no_vector = _config(query_translate=True, vector_query="english", vector_weight="0")
    overrides = (("query_translate", True), ("vector_query", "english"), ("vector_weight", "0"))
    variants = [
        EvalVariantSetup(
            apply_eval_variant(1, (), embedding=CONFIG, retrieval=off),
            _setup(vectors, off, _translation(llm)),
        ),
        EvalVariantSetup(
            apply_eval_variant(2, overrides, embedding=CONFIG, retrieval=off),
            _setup(vectors, no_vector, _translation(llm)),
        ),
    ]

    run_search_eval_variants(SystemViewer(), database, variants, min_similarities=[Decimal("0.2")])

    assert sorted(llm.asked) == sorted(ANSWERS)
    # 只有原文的查詢向量，沒有英文翻譯的。
    assert all(text not in vectors.queries for text in TRANSLATED)
    assert sorted(vectors.queries) == sorted(
        ["平台採用", "online reviews trust", "數位推力", "區塊鏈治理"]
    )


def test_tally_keeps_calls_and_cost_when_finishing_the_run_fails(
    db: TestDatabase,
    database: Database,
    papers: dict[int, uuid.UUID],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """M9：記帳成功、收尾失敗的翻譯，評估的統計照樣算「呼叫過」與帳本的費用。"""

    def broken(*args: Any, **kwargs: Any) -> None:
        raise RuntimeError("收尾失敗（測試）")

    monkeypatch.setattr(llm_gateway, "update_derivation_run_succeeded", broken)
    import_eval_queries(SystemViewer(), database, _parsed(SAMPLE.read_text(encoding="utf-8")))
    on = _config(query_translate=True)
    variants = [
        EvalVariantSetup(
            apply_eval_variant(
                1, (("query_translate", True),), embedding=CONFIG, retrieval=_config()
            ),
            _setup(WithEnglish(), on, _translation(ByQuery())),
        )
    ]

    comparison = run_search_eval_variants(
        SystemViewer(), database, variants, min_similarities=[Decimal("0.2")]
    )

    assert comparison.translation == TranslationTally(
        questions=3,
        calls=3,
        succeeded=0,
        failures=(("query_translate_error", 2), ("query_translate_not_latin", 1)),
        cost_usd=_ledger_cost(db),
    )
    assert comparison.translation.cost_usd > 0


class Refuses(ByQuery):
    """每一句都回「驗不過」的輸出（帶可辨認的假字，確認不會被印出來）。"""

    def complete(self, request: LlmRequest) -> LlmResult:
        sent = cloud_text(request.content[0])
        [query] = [query for query in ANSWERS if f">{query}<" in sent]
        self.asked.append(query)
        return interpret_completion(request, fake_completion(f"{query} canary-譯文-7f3c"))


def test_cli_output_never_contains_the_questions_or_failed_outputs(
    db: TestDatabase,
    env: Path,
    papers: dict[int, uuid.UUID],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """M15：翻譯失敗時，評估的整份輸出（報告與日誌）同時不含題目原文與模型回的文字。"""
    assert _invoke("import-queries", input=SAMPLE.read_bytes()).exit_code == 0
    llm = Refuses()
    monkeypatch.setattr(cli_evaluation, "build_embedding_provider", lambda *_: WithEnglish())
    monkeypatch.setattr(cli_evaluation, "build_query_translation_provider", lambda *_: llm)
    monkeypatch.setenv("RADAR_ANTHROPIC_API_KEY", "sk-ant-FAKE-eval-key")

    result = _invoke(
        "search",
        "--variant",
        "query_translate=on",
        "--variant",
        "query_translate=off",
        "--min-similarity",
        "0.2",
    )

    assert result.exit_code == 0, result.output
    assert sorted(llm.asked) == sorted(ANSWERS)
    assert "失敗 3 次" in _lines(result.output)[0]
    assert "canary-譯文-7f3c" not in result.output
    assert all(query not in result.output for query in ANSWERS)
