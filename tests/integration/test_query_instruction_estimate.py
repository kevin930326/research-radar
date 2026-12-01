"""查詢向量的額度估計把指示文字算進去（epic-4c PR B 第 3 點、ADR-0040）對真的 PostgreSQL：同一句
查詢、同一個 provider，設定帶指示文字時帳上（`api_call`）的估計 token 比不帶時剛好多出「指示文字
那一段的估計」（照 `config/embeddings.yaml` 的 `token_estimate`）。

查詢、指示文字都是測試自己編的；provider 是假的，不連網路。帶指示文字的那一次用 `_Instructed`
（宣告自己建立時帶的指示文字），才過得了送出前「provider 的指示＝設定」的核對（PR A、ADR-0066）。
"""

import dataclasses
import uuid

from radar.domain.embeddings import estimate_embedding_tokens
from radar.domain.viewer import MemberViewer
from radar.repo.db import Database
from tests.database import TestDatabase
from tests.integration.test_embeddings import CONFIG
from tests.integration.test_retrieval import (
    QueryVectors,
    database,
    db,
    owner,
    published,
    search,
    setup_with,
)
from tests.llm_support import execute

__all__ = ["database", "db", "owner", "published"]  # fixture 從 test_retrieval 借來

INSTRUCTION = "Find made-up papers that answer this made-up question"
QUERY = "made-up trust query"


class _Instructed(QueryVectors):
    """和 `QueryVectors` 一樣，另外宣告建立時帶的指示文字。"""

    query_instruction = INSTRUCTION


def test_instruction_adds_exactly_its_own_estimate_to_the_query_tokens(
    db: TestDatabase, database: Database, published: uuid.UUID, owner: MemberViewer
) -> None:
    with_instruction = CONFIG.model_copy(update={"query_instruction": INSTRUCTION})
    plain = setup_with(QueryVectors())
    instructed = dataclasses.replace(setup_with(_Instructed()), embedding=with_instruction)

    search(owner, database, QUERY, setup=plain)
    search(owner, database, QUERY, setup=instructed)

    rows = execute(
        db,
        "SELECT estimated_input_tokens FROM api_call WHERE operation = 'embed_query'"
        " ORDER BY called_at, id",
    )
    (without_tokens,), (with_tokens,) = rows
    estimate = CONFIG.token_estimate
    assert without_tokens == estimate_embedding_tokens([QUERY], estimate)
    assert with_tokens - without_tokens == estimate_embedding_tokens([INSTRUCTION], estimate)
    assert with_tokens - without_tokens > 0
