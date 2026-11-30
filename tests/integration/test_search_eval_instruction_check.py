"""評估一次比多組設定時，每組 provider 的模型在讀題目之前就核對（epic-4c PR A、Gemini 審查
sec 低1、ADR-0066 決定第 7 點）對真的 PostgreSQL。

- 兩組、指示文字不同，第 2 組的 provider 模型接錯：讀題目、送任何查詢之前就丟
  `EmbeddingModelMismatchError`（訊息指明第 2 組）；第 1 組也一次都沒送、讀題與占額度的函式一次
  都沒被呼叫、`api_call`、`embedding_quota_hold`、`eval_run` 都沒有列。以前要等第 1 組的查詢送出、
  占了額度才擋。

不需要資料庫就能測的預檢（五條 `ValueError`、provider 沒宣告指示文字、指示文字不是文字）在
`tests/unit/test_eval_variant_precheck.py`。向量、論文、DOI、查詢、指示文字都是測試自己編的；
provider 是假的，不連網路。
"""

import uuid
from decimal import Decimal

import pytest

import radar.services.embeddings as services_embeddings
import radar.services.evaluation as services_evaluation
from radar.domain.evaluation import apply_eval_variant
from radar.domain.viewer import SystemViewer
from radar.repo.db import Database
from radar.services.embeddings import EmbeddingModelMismatchError
from radar.services.evaluation import (
    EvalVariantSetup,
    import_eval_queries,
    run_search_eval_variants,
)
from tests.database import TestDatabase
from tests.integration.test_embeddings import CONFIG, MODEL
from tests.integration.test_retrieval import RETRIEVAL
from tests.integration.test_search_eval import SAMPLE, _parsed, database, db, env, papers
from tests.integration.test_search_eval_variants import (
    INSTRUCTION_B,
    Instructed,
    _count_calls,
    _instruction_setup,
)
from tests.llm_support import execute

__all__ = ["database", "db", "env", "papers"]  # pytest 的 fixture 從 test_search_eval 借來

OTHER_MODEL = "fake-embedding-other"


def test_eval_checks_every_groups_provider_model_before_reading_any_question(
    db: TestDatabase,
    database: Database,
    papers: dict[int, uuid.UUID],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Gemini 審查 sec 低1：第 2 組的指示文字和第 1 組不同（要各轉一次向量），provider 卻是另一個
    # 模型建的 → 讀題目之前就丟錯；第 1 組的查詢一次都沒送（以前會先送、占額度、記一列帳）。
    import_eval_queries(SystemViewer(), database, _parsed(SAMPLE.read_text(encoding="utf-8")))
    read = _count_calls(monkeypatch, services_evaluation, "list_eval_queries")
    reserved = _count_calls(monkeypatch, services_embeddings._QueryLedger, "start")
    holds = _count_calls(monkeypatch, services_embeddings, "create_embedding_quota_hold")
    first_provider, second_provider = Instructed(None), Instructed(INSTRUCTION_B)
    second_provider.model_id = OTHER_MODEL
    assert (CONFIG.model_id, first_provider.model_id) == (MODEL, MODEL)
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

    with pytest.raises(EmbeddingModelMismatchError) as caught:
        run_search_eval_variants(
            SystemViewer(), database, groups, min_similarities=[Decimal("0.2")]
        )

    assert str(caught.value) == "第 2 組的 provider 的模型和這組的 model_id 不同"
    assert (first_provider.queries, second_provider.queries) == ([], [])
    assert (read, reserved, holds) == ([], [], [])
    assert execute(db, "SELECT count(*) FROM api_call") == [(0,)]
    assert execute(db, "SELECT count(*) FROM embedding_quota_hold") == [(0,)]
    assert execute(db, "SELECT count(*) FROM eval_run") == [(0,)]
    # 包裝有效：兩組的模型都對時照常讀題目、送查詢、占額度。
    second_provider.model_id = MODEL
    comparison = run_search_eval_variants(
        SystemViewer(), database, groups, min_similarities=[Decimal("0.2")]
    )
    assert len(comparison.runs) == 2
    assert read == ["list_eval_queries"]
    assert first_provider.queries
    assert second_provider.queries == first_provider.queries
    assert reserved
    assert holds
