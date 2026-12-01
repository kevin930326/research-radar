"""評估與兩條腿的設定（epic-4c PR B、ADR-0067）對真的 PostgreSQL（和 `test_search_eval.py` 同一套
假資料）。

- 兩組只差在兩條腿的權重或全文檢索腿的比對方式：查詢向量不多轉（每題 provider 只被呼叫 1 次、
  `api_call` 一題一筆），兩組各自照自己的設定跑（只用向量腿的那一組，全文檢索腿的排名是空的）。

`--variant` 的鍵（`vector_weight`、`text_weight`、`text_match`）已加進對照表（ADR-0067 決定第 5
點），從 CLI 走的那一條由 `test_search_eval_variants.py` 的
`test_groups_differing_in_leg_settings_embed_once_and_rank_by_their_own_settings` 守著。這裡刻意
不經 `--variant` 的解析，直接把套好的設定交給服務層（`run_search_eval_variants`）：只驗「只差這三個
值時查詢向量不多轉、各組照自己的設定跑」這件事，和鍵怎麼寫、怎麼驗分開（鍵的解析壞了，這支不會跟著
紅，問題比較好找）。

向量、論文、DOI（`10.9999/fake.*`）、查詢都是測試自己編的；provider 是假的，不連網路。
"""

import dataclasses
import uuid
from decimal import Decimal

from radar.domain.evaluation import EvalLeg, EvalQuerySet, EvalVariant, apply_eval_variant
from radar.domain.retrieval import RetrievalConfig, TextMatch
from radar.domain.viewer import SystemViewer
from radar.repo.db import Database
from radar.services.evaluation import (
    EvalVariantSetup,
    import_eval_queries,
    run_search_eval_variants,
)
from tests.database import TestDatabase
from tests.integration.test_embeddings import CONFIG
from tests.integration.test_retrieval import RETRIEVAL
from tests.integration.test_search_eval import (
    QUERY_VECTORS,
    SAMPLE,
    FakeQueries,
    _parsed,
    _setup,
    database,
    db,
    papers,
)
from tests.llm_support import execute

__all__ = ["database", "db", "papers"]  # pytest 的 fixture 從 test_search_eval 借來

SEARCH_QUERIES = sorted(QUERY_VECTORS)


def test_groups_that_differ_only_in_leg_settings_embed_each_question_once(
    db: TestDatabase, database: Database, papers: dict[int, uuid.UUID]
) -> None:
    import_eval_queries(SystemViewer(), database, _parsed(SAMPLE.read_text(encoding="utf-8")))
    provider = FakeQueries()
    base = _setup(provider)
    configs = [
        RetrievalConfig.model_validate(RETRIEVAL.model_dump() | update)
        for update in (
            {"vector_weight": "2", "text_weight": "0.5"},
            {"text_match": "any"},
            {"text_weight": "0"},
        )
    ]
    variants = [
        EvalVariantSetup(apply_eval_variant(1, (), embedding=CONFIG, retrieval=RETRIEVAL), base),
        *(
            EvalVariantSetup(
                EvalVariant(number, (("legs", number),), CONFIG, config),
                dataclasses.replace(base, retrieval=config),
            )
            for number, config in enumerate(configs, start=2)
        ),
    ]

    comparison = run_search_eval_variants(
        SystemViewer(), database, variants, min_similarities=[Decimal("0.2"), Decimal("0.9")]
    )

    # 4 題 search 各轉 1 次（4 組 × 2 個下限都重用），similar 題不轉。
    assert sorted(provider.queries) == SEARCH_QUERIES
    assert execute(db, "SELECT count(*) FROM api_call") == [(4,)]
    assert (comparison.search_questions, comparison.instructions) == (4, 1)
    assert [run.variant.retrieval for run in comparison.runs] == [RETRIEVAL, *configs]
    assert comparison.runs[2].variant.retrieval.text_match is TextMatch.ANY
    # 每組照自己的設定跑：只用向量腿的第 4 組，全文檢索腿一篇都沒有；第 1 組（預設）有。
    for number, expect_text in ((1, True), (4, False)):
        for floor in comparison.runs[number - 1].report.floors:
            (searches,) = [s for s in floor.sets if s.query_set is EvalQuerySet.SEARCH]
            found = [o.legs[EvalLeg.TEXT].has_results for o in searches.outcomes]
            assert any(found) is expect_text, (number, found)
