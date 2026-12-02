"""中文查詢先翻成英文再檢索（epic-4g、ADR-0068）對真的 PostgreSQL：

- 閘門（`llm_gateway.run_paperless_text_job`，經 `services/query_translation.translate_query`）：
  成功時寫一筆沒有論文的 run（`paper_id` NULL、`input_kind = 'query'`、`succeeded`）和一筆
  `llm_call`（輸出與原始回應照其他工作的做法存，ADR-0030 決定 14）；`input_sha256` 是標準的
  `domain/fingerprints.input_sha256`（區塊類型 query、來源 user_query，不是查詢字的 SHA-256）。
  建了 run 之後的每一種失敗記在 `failure_reason`；建 run 之前就停下的（預算、放行、沒設定、設定錯、
  已過截止時間）不寫任何列、不呼叫模型。
- 檢索（`services/retrieval.retrieve`）：關著時和原本逐欄一樣（`search_papers` 收到的參數、
  結果、不建執行緒、不呼叫模型、不寫列）；英文查詢不翻；翻譯成功時全文檢索腿用英文；每一種失敗
  的結果和關著時一樣；翻譯和原文轉向量真的同時跑（用事件證明，不用固定的等待）；等不到就照原文、
  翻譯那條執行緒之後自己記 `query_translate_late`；翻頁不重翻（失敗也不重翻）、分頁接得起來；
  可見範圍照舊；向量腿的三種用法（`both` 每篇取比較小的距離）；英文向量轉不成退回原文的向量。
- API：翻頁經 `GET /api/v1/papers` 也只翻一次，回應裡沒有翻譯；翻譯失敗（逾時、預算）時每一頁和
  關著一樣。
- 日誌不記查詢字與翻譯（失敗時也不記模型回的文字）。
- Codex 主審查後補的：建 run 時跨過截止不呼叫（M1）、記帳慢不算晚到（M2）、收尾失敗保留呼叫與
  費用（M9）、排不進執行緒池照原文（H1）、等候逾時取消還沒開始的工作（M3）、英文向量任何錯誤都退回
  原文（H2）、向量腿權重 0 不轉英文（M8）、關著時原文只轉一次向量且沒有第二個向量（M14）、`both`
  的第二個向量照樣受可見範圍與排除管、全文腿的翻譯只經參數綁定（M15）。翻譯的總時限用正式的預設
  1.5 秒（M16）。
- Codex 複查一後補的：`both` 兩個向量的 SQL 遇到真的查詢逾時（`statement_timeout`）→ 新的交易裡用
  原文的向量重查、其他資料庫錯誤照舊丟出（H2'）；拒答、截斷晚到時記自己的代碼、不記晚到（N4）；
  全文查詢的參數鎖定檢索那一句（N6）；API 失敗翻頁逐頁比狀態碼與整份 JSON（N7）；失敗日誌每組斷言
  呼叫一次與預期的代碼（N8）。
- Codex 複查二後補的：讀已發佈快照時的查詢逾時照丟、不重查（R1）；重查在第一個交易結束後才開始，
  兩次之間換了已發佈快照時回應的快照與 `this_week` 用重查讀到的、viewer 兩次一樣、personal 範圍與
  排除照樣擋（R2）。
- Codex 複查三後補的：重查時只靠私人可見性擋住的對照——`lab` 範圍、兩篇都只在別人的文獻庫、只差
  `lab_visible`，私人的不出現、非私人的出現（T1）。

模型一律是假的（`FakeLlmProvider`／`GatedProvider`），prompt 用 repo 裡真的
`prompts/query_translate/v1.md`（登記表照正式的）；查詢、翻譯、標題、向量都是測試自己編的。
"""

import hashlib
import threading
import time
import uuid
from collections.abc import Callable, Iterator, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import event, text
from sqlalchemy.exc import DBAPIError, OperationalError
from structlog.testing import capture_logs

import radar.repo.llm_ledger as llm_ledger
import radar.repo.retrieval as retrieval_repo
import radar.repo.snapshots as snapshots_repo
import radar.services.llm_gateway as llm_gateway
import radar.services.retrieval as retrieval_service
from radar.adapters.fake import FakeLlmProvider
from radar.adapters.fake.llm import fake_completion
from radar.domain.ai_outputs import DocumentType, LlmInputBlock, LlmTask, wrap_document
from radar.domain.embeddings import EmbeddingTransientError
from radar.domain.errors import ErrorCode
from radar.domain.fingerprints import input_sha256
from radar.domain.llm import (
    Completion,
    LlmConfigurationError,
    LlmConnectionError,
    LlmError,
    LlmRateLimitedError,
    LlmServerError,
    LlmTimeoutError,
)
from radar.domain.paper_list import PaperListFilters, PaperListScope
from radar.domain.papers import PaperOrigin
from radar.domain.policy import (
    CloudClearanceError,
    CloudPolicy,
    CloudSafeText,
    ContentSource,
    cloud_text,
)
from radar.domain.retrieval import RetrievalConfig, RetrievalPage, RetrievalScope
from radar.domain.viewer import MemberViewer, SystemViewer
from radar.entrypoints.api.paper_list import PaperSearchSetup
from radar.repo.db import Database
from radar.services import query_translation
from radar.services.budget import BudgetGuard
from radar.services.llm_gateway import TextJobOutcome, run_paperless_text_job
from radar.services.query_translation import (
    QueryTranslationSetup,
    translate_query,
)
from radar.services.retrieval import MemberScope, RetrievalSetup, retrieve
from tests.database import ROOT, TestDatabase
from tests.integration.test_embeddings import CONFIG, NOW
from tests.integration.test_paper_list_api import OUTSIDE, make_paper, make_snapshot, put_in_library
from tests.integration.test_paper_search_api import Api
from tests.integration.test_retrieval import (
    FAR,
    QUERY,
    RETRIEVAL,
    QueryVectors,
    database,
    db,
    near,
    other,
    owner,
    published,
    put_vector,
)
from tests.llm_support import (
    GatedProvider,
    budget_config,
    create_paper,
    execute,
    gateway_config,
    insert_ledger,
    models_config,
)

__all__ = ["database", "db", "other", "owner", "published"]  # fixture 從 test_retrieval 借來

PROMPTS = ROOT / "prompts"
CHINESE = "平台採用"  # 假查詢
ENGLISH = "made-up platform adoption"  # 假翻譯
OUTPUT = f"{ENGLISH}\nsecond line the model should not have written"
BUDGET = budget_config(query_translate="1")
# 翻譯的總時限用正式的預設 1.5 秒（Codex 審查 M16：不比正式設定寬）；要測時間邊界的用事件與可控
# 時鐘。
ON = RetrievalConfig.model_validate(RETRIEVAL.model_dump() | {"query_translate": True})
assert ON.query_translate_timeout_seconds == Decimal("1.5")
ENGLISH_VECTOR = (0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 0.0, 0.0)
FAR_DEADLINE = 3600.0


def _with(config: RetrievalConfig, **changes: object) -> RetrievalConfig:
    return RetrievalConfig.model_validate(config.model_dump() | changes)


def translation_setup(
    provider: Any, *, prompts: Path = PROMPTS, models: Any = None
) -> QueryTranslationSetup:
    return QueryTranslationSetup(
        provider=provider,
        gateway=gateway_config(prompts, models=models),
        budget=BUDGET,
        clock=lambda: NOW,
    )


def replies(*items: Completion | LlmError) -> FakeLlmProvider:
    return FakeLlmProvider(list(items))


def setup_with(
    provider: Any = None,
    *,
    retrieval: RetrievalConfig = ON,
    translation: QueryTranslationSetup | None = None,
) -> RetrievalSetup:
    return RetrievalSetup(
        embedding=CONFIG,
        retrieval=retrieval,
        cloud_policy=CloudPolicy(),
        provider=provider if provider is not None else QueryVectors(),
        clock=lambda: NOW,
        translation=translation,
    )


def search(
    viewer: Any,
    database: Database,
    setup: RetrievalSetup,
    query: str = CHINESE,
    *,
    scope: MemberScope = RetrievalScope.TRACKED,
    k: int = 200,
    offset: int = 0,
) -> RetrievalPage:
    return retrieve(
        viewer,
        database,
        setup,
        query=query,
        scope=scope,
        filters=PaperListFilters(scope=PaperListScope(scope)),
        k=k,
        offset=offset,
    )


def ids(page: RetrievalPage) -> list[uuid.UUID]:
    return [hit.paper_id for hit in page.hits]


def runs(db: TestDatabase) -> list[tuple[Any, ...]]:
    return execute(
        db,
        "SELECT paper_id, input_kind, status, failure_reason, input_sha256 FROM derivation_run"
        " WHERE task = 'query_translate' ORDER BY created_at, id",
    )


def calls(db: TestDatabase) -> list[tuple[Any, ...]]:
    return execute(
        db,
        "SELECT c.output_text, c.output_reject_reason, c.raw_response, c.cost_usd"
        " FROM llm_call c JOIN derivation_run r ON r.id = c.run_id"
        " WHERE r.task = 'query_translate' ORDER BY c.created_at, c.id",
    )


def outcomes(logs: Sequence[Mapping[str, Any]], event: str = "檢索：翻譯") -> list[object]:
    return [entry["outcome"] for entry in logs if entry["event"] == event]


@pytest.fixture(autouse=True)
def executor(monkeypatch: pytest.MonkeyPatch) -> Iterator[ThreadPoolExecutor]:
    """每個測試自己的翻譯執行緒池與空的快取；結束時等執行緒做完（不留背景工作）。"""
    pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix="test-translate")
    monkeypatch.setattr(query_translation, "_executor", pool)
    # 別的測試跑過 api 的 main() 會把池子標成收工（Codex 複查 N1）；這裡每個測試都是還沒收工。
    monkeypatch.setattr(query_translation, "_closed", False)
    query_translation.clear_translation_cache()
    yield pool
    pool.shutdown(wait=True)
    query_translation.clear_translation_cache()


def _no_submit(*args: object, **kwargs: object) -> Any:
    raise AssertionError("不該建翻譯的執行緒、送翻譯工作")


@pytest.fixture
def two_papers(db: TestDatabase, database: Database, published: uuid.UUID) -> dict[str, uuid.UUID]:
    """`by_text`：標題有翻譯的字、向量離查詢很遠（只有翻成英文的全文檢索腿找得到）；
    `by_vector`：向量和查詢很像、標題沒有翻譯的字。"""
    by_text = make_paper(
        database, db, 1, snapshot_id=published, title="Made-up platform adoption study"
    )
    by_vector = make_paper(database, db, 2, snapshot_id=published, title="Ledger governance")
    put_vector(db, by_text, FAR)
    put_vector(db, by_vector, near(0))
    return {"by_text": by_text, "by_vector": by_vector}


# --- 閘門 -------------------------------------------------------------------------------------


def test_success_writes_a_paperless_run_and_stores_the_output(
    db: TestDatabase, database: Database
) -> None:
    provider = replies(fake_completion(OUTPUT, raw={"made_up": "raw"}))

    result = translate_query(
        database,
        translation_setup(provider),
        ON,
        CHINESE,
        deadline=time.monotonic() + FAR_DEADLINE,
    )

    assert (result.text, result.reason, result.called) == (ENGLISH, None, True)
    assert result.cost_usd is not None
    assert result.cost_usd > 0
    [(paper_id, input_kind, status, failure, fingerprint)] = runs(db)
    assert (paper_id, input_kind, status, failure) == (None, "query", "succeeded", None)
    block = LlmInputBlock(
        DocumentType.QUERY, ContentSource.USER_QUERY, wrap_document(DocumentType.QUERY, CHINESE)
    )
    assert fingerprint == input_sha256(
        (block,), LlmTask.QUERY_TRANSLATE, taxonomy_version=None, context_values_version=None
    )
    assert fingerprint != hashlib.sha256(CHINESE.encode()).hexdigest()
    # 帳本存模型回的整段文字與原始回應（和其他工作一樣）；只有驗過的第一行拿去搜尋。
    [(output_text, reject_reason, raw, cost)] = calls(db)
    assert (output_text, reject_reason, raw) == (OUTPUT, None, {"made_up": "raw"})
    assert cost == result.cost_usd
    # 送出去的是包成 query 文件區塊的查詢字，用設定的模型。
    [request] = provider.requests
    assert request.model == models_config().task_model(LlmTask.QUERY_TRANSLATE).model
    assert [cloud_text(item) for item in request.content] == [
        wrap_document(DocumentType.QUERY, CHINESE)
    ]


@pytest.mark.parametrize(
    ("reply", "reason", "recorded"),
    [
        (LlmTimeoutError("逾時（測試）"), ErrorCode.LLM_TIMEOUT, False),
        (LlmRateLimitedError("限流（測試）", status=429), ErrorCode.LLM_RATE_LIMITED, False),
        (LlmServerError("伺服器錯（測試）", status=500), ErrorCode.LLM_SERVER_ERROR, False),
        (LlmConnectionError("連不上（測試）"), ErrorCode.LLM_CONNECTION_ERROR, False),
        (LlmConfigurationError("HTTP 401", status=401), ErrorCode.LLM_CONFIGURATION, False),
        (fake_completion("no", stop_reason="refusal"), ErrorCode.LLM_REFUSAL, True),
        (fake_completion("made-up", stop_reason="max_tokens"), ErrorCode.LLM_TRUNCATED, True),
        (fake_completion(None), ErrorCode.LLM_MALFORMED_RESPONSE, True),
        (fake_completion("\nmade-up trust"), ErrorCode.QUERY_TRANSLATE_EMPTY, True),
        (fake_completion("a" * 51), ErrorCode.QUERY_TRANSLATE_TOO_LONG, True),
        (fake_completion("made-up\x07trust"), ErrorCode.QUERY_TRANSLATE_INVALID_CHARACTER, True),
        (fake_completion("平台的採用"), ErrorCode.QUERY_TRANSLATE_NOT_LATIN, True),
    ],
    ids=[
        "timeout",
        "rate-limited",
        "server-error",
        "connection-error",
        "configuration",
        "refusal",
        "truncated",
        "malformed",
        "empty",
        "too-long",
        "invalid-character",
        "not-latin",
    ],
)
def test_each_failure_after_the_run_is_recorded_on_the_run(
    db: TestDatabase,
    database: Database,
    reply: Completion | LlmError,
    reason: ErrorCode,
    recorded: bool,
) -> None:
    result = translate_query(
        database,
        translation_setup(replies(reply)),
        ON,
        CHINESE,
        deadline=time.monotonic() + FAR_DEADLINE,
    )

    assert (result.text, result.reason, result.called) == (None, reason, True)
    [(paper_id, input_kind, status, failure, _sha)] = runs(db)
    assert (paper_id, input_kind, status, failure) == (None, "query", "failed", reason.value)
    # 模型有回應（拒答、截斷、格式不對、驗不過）才記帳；連不上、逾時、金鑰錯沒有帳。
    assert len(calls(db)) == (1 if recorded else 0)


def test_unexpected_provider_error_fails_the_run_and_search_goes_on(
    db: TestDatabase, database: Database
) -> None:
    class Broken:
        def complete(self, request: object) -> object:
            raise RuntimeError("非預期（測試）")

    result = translate_query(
        database,
        translation_setup(Broken()),
        ON,
        CHINESE,
        deadline=time.monotonic() + FAR_DEADLINE,
    )

    assert (result.text, result.reason) == (None, ErrorCode.QUERY_TRANSLATE_ERROR)
    [(_paper, _kind, status, failure, _sha)] = runs(db)
    assert (status, failure) == ("failed", ErrorCode.LLM_GATEWAY_ERROR.value)


def test_model_answering_after_the_deadline_is_recorded_as_late(
    db: TestDatabase, database: Database
) -> None:
    provider = replies(fake_completion(ENGLISH))
    # 讀時鐘三次：建 run 前、呼叫前（Codex 審查 M1 加的）、收到回應那一刻（M2）。
    clock = iter([0.0, 0.0, 10.0])

    result = run_paperless_text_job(
        SystemViewer(),
        database,
        provider,
        gateway_config(PROMPTS),
        LlmTask.QUERY_TRANSLATE,
        CHINESE,
        validate_output=lambda text: text,
        budget_allows=BudgetGuard(database, BUDGET, lambda: NOW),
        deadline=5.0,
        monotonic=lambda: next(clock),
    )

    assert (result.outcome, result.reason) == (
        TextJobOutcome.FAILED,
        ErrorCode.QUERY_TRANSLATE_LATE,
    )
    [(_paper, _kind, status, failure, _sha)] = runs(db)
    assert (status, failure) == ("failed", "query_translate_late")
    # 帳照記，輸出也存。
    [(output_text, _reason, _raw, _cost)] = calls(db)
    assert output_text == ENGLISH


def _ledger_at_limit(db: TestDatabase, database: Database) -> None:
    """`query_translate` 本月已經花到 1 美元（沒有論文的帳）。"""
    run_id = execute(
        db,
        "INSERT INTO derivation_run (paper_id, task, prompt_version, prompt_sha256, model,"
        " input_sha256, input_kind, params, code_version, call_mode, status, finished_at,"
        " created_at) VALUES (NULL, 'query_translate', 1, %s, 'claude-haiku-5-5', %s, 'query',"
        " '{}'::jsonb, 'test', 'interactive', 'succeeded', %s, %s) RETURNING id",
        "a" * 64,
        "c" * 64,
        NOW,
        NOW,
    )[0][0]
    execute(
        db,
        "INSERT INTO llm_call (run_id, input_tokens, output_tokens, cache_creation_input_tokens,"
        " cache_read_input_tokens, cost_usd, price_tier, is_batch, created_at)"
        " VALUES (%s, 0, 0, 0, 0, 1, 'standard', false, %s)",
        run_id,
        NOW,
    )


def _breaker_tripped(db: TestDatabase, database: Database) -> None:
    """全部工作本月合計到熔斷線（50 美元，記在一篇論文的分類上）。"""
    insert_ledger(db, create_paper(database), LlmTask.CLASSIFY, "50", NOW)


@pytest.mark.parametrize("spend", [_ledger_at_limit, _breaker_tripped], ids=["task", "breaker"])
def test_budget_stops_before_the_run_without_rows_or_calls(
    db: TestDatabase,
    database: Database,
    spend: Callable[[TestDatabase, Database], None],
) -> None:
    spend(db, database)
    before = execute(db, "SELECT count(*) FROM derivation_run")
    provider = replies(fake_completion(ENGLISH))

    result = translate_query(
        database, translation_setup(provider), ON, CHINESE, deadline=time.monotonic() + 60
    )

    assert (result.text, result.reason, result.called) == (
        None,
        ErrorCode.QUERY_TRANSLATE_BUDGET_DEFERRED,
        False,
    )
    assert provider.requests == []
    assert execute(db, "SELECT count(*) FROM derivation_run") == before


def test_blocked_clearance_stops_before_the_run(
    db: TestDatabase, database: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    def blocked(text: str, source: ContentSource, *args: object) -> CloudSafeText:
        raise CloudClearanceError(source, ErrorCode.CLOUD_BLOCKED_PAYWALLED)

    monkeypatch.setattr(llm_gateway, "clear_for_cloud", blocked)
    provider = replies(fake_completion(ENGLISH))

    result = translate_query(
        database, translation_setup(provider), ON, CHINESE, deadline=time.monotonic() + 60
    )

    assert (result.text, result.reason, result.called) == (
        None,
        ErrorCode.CLOUD_BLOCKED_PAYWALLED,
        False,
    )
    assert provider.requests == []
    assert runs(db) == []


def test_deadline_passed_before_the_run_does_not_call(db: TestDatabase, database: Database) -> None:
    provider = replies(fake_completion(ENGLISH))

    result = translate_query(
        database, translation_setup(provider), ON, CHINESE, deadline=time.monotonic() - 1
    )

    assert (result.reason, result.called) == (ErrorCode.QUERY_TRANSLATE_NOT_STARTED, False)
    assert provider.requests == []
    assert runs(db) == []


def test_missing_setup_prompt_or_model_task_is_misconfiguration_without_rows(
    db: TestDatabase, database: Database, tmp_path: Path
) -> None:
    provider = replies()
    models = models_config()
    without_task = models.model_copy(
        update={
            "tasks": {
                task: model
                for task, model in models.tasks.items()
                if task is not LlmTask.QUERY_TRANSLATE
            }
        }
    )

    assert translate_query(database, None, ON, CHINESE).reason is (
        ErrorCode.QUERY_TRANSLATE_NOT_CONFIGURED
    )
    empty_prompts = tmp_path / "prompts"
    empty_prompts.mkdir()
    assert translate_query(
        database, translation_setup(provider, prompts=empty_prompts), ON, CHINESE
    ).reason is (ErrorCode.QUERY_TRANSLATE_MISCONFIGURED)
    assert translate_query(
        database, translation_setup(provider, models=without_task), ON, CHINESE
    ).reason is (ErrorCode.QUERY_TRANSLATE_MISCONFIGURED)
    assert provider.requests == []
    assert runs(db) == []


# --- 檢索：關著、英文、成功 -------------------------------------------------------------------


def _spy_search_papers(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    seen: list[dict[str, Any]] = []
    original = retrieval_repo.search_papers

    def spy(viewer: Any, connection: Any, **kwargs: Any) -> Any:
        seen.append(kwargs)
        return original(viewer, connection, **kwargs)

    monkeypatch.setattr(retrieval_service, "search_papers", spy)
    return seen


ORIGINAL_KEYWORDS = {
    "model_id",
    "vector",
    "text_query",
    "scope",
    "filters",
    "current_snapshot_id",
    "leg_limit",
    "rrf_k",
    "max_distance",
    "vector_weight",
    "text_weight",
    "text_match",
}


def test_off_is_exactly_the_old_search(
    db: TestDatabase,
    database: Database,
    owner: MemberViewer,
    two_papers: dict[str, uuid.UUID],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen = _spy_search_papers(monkeypatch)
    monkeypatch.setattr(query_translation, "_submit", _no_submit)
    provider = replies()  # 一被呼叫就失敗（沒有準備回覆）
    off = _with(ON, query_translate=False, vector_query="both")

    plain = search(owner, database, setup_with(retrieval=RETRIEVAL))
    page = search(
        owner, database, setup_with(retrieval=off, translation=translation_setup(provider))
    )

    assert page == plain
    assert ids(page) == [two_papers["by_vector"]]
    assert seen[0] == seen[1]
    assert set(seen[1]) == ORIGINAL_KEYWORDS
    assert seen[1]["text_query"] == CHINESE
    assert provider.requests == []
    assert runs(db) == []


def test_english_query_is_not_translated(
    db: TestDatabase,
    database: Database,
    owner: MemberViewer,
    two_papers: dict[str, uuid.UUID],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(query_translation, "_submit", _no_submit)
    provider = replies()

    page = search(
        owner,
        database,
        setup_with(translation=translation_setup(provider)),
        "platform adoption",
    )

    assert two_papers["by_text"] in ids(page)
    assert provider.requests == []
    assert runs(db) == []


def test_translated_text_leg_finds_english_titles(
    db: TestDatabase,
    database: Database,
    owner: MemberViewer,
    two_papers: dict[str, uuid.UUID],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen = _spy_search_papers(monkeypatch)
    vectors = QueryVectors()
    provider = replies(fake_completion(OUTPUT))

    with capture_logs() as logs:
        page = search(owner, database, setup_with(vectors, translation=translation_setup(provider)))

    by_id = {hit.paper_id: hit for hit in page.hits}
    assert by_id[two_papers["by_text"]].text_rank == 1
    assert by_id[two_papers["by_text"]].vector_rank is None
    assert by_id[two_papers["by_vector"]].vector_rank == 1
    # 全文檢索腿換成驗過的第一行；向量腿照原文（vector_query 預設 original），只轉一次向量。
    assert seen[0]["text_query"] == ENGLISH
    assert set(seen[0]) == ORIGINAL_KEYWORDS
    assert vectors.queries == [CHINESE]
    assert [row[2] for row in runs(db)] == ["succeeded"]
    assert outcomes(logs) == ["succeeded"]
    # 日誌不記查詢字與翻譯。
    assert CHINESE not in repr(logs)
    assert ENGLISH not in repr(logs)
    assert "second line" not in repr(logs)


# --- 檢索：失敗一律照原文 ---------------------------------------------------------------------


@pytest.mark.parametrize(
    ("make", "code"),
    [
        (lambda: translation_setup(replies(LlmTimeoutError("逾時（測試）"))), "llm_timeout"),
        (
            lambda: translation_setup(replies(fake_completion("平台的採用"))),
            "query_translate_not_latin",
        ),
        (
            lambda: translation_setup(replies(fake_completion("x", stop_reason="refusal"))),
            "llm_refusal",
        ),
        (lambda: None, "query_translate_not_configured"),
    ],
    ids=["timeout", "not-latin", "refusal", "not-configured"],
)
def test_every_failure_gives_the_same_page_as_off(
    db: TestDatabase,
    database: Database,
    owner: MemberViewer,
    two_papers: dict[str, uuid.UUID],
    make: Callable[[], QueryTranslationSetup | None],
    code: str,
) -> None:
    plain = search(owner, database, setup_with(retrieval=RETRIEVAL))

    with capture_logs() as logs:
        page = search(owner, database, setup_with(translation=make()))

    assert page == plain
    assert outcomes(logs) == [code]


def test_misconfiguration_and_budget_give_the_same_page_as_off(
    db: TestDatabase,
    database: Database,
    owner: MemberViewer,
    two_papers: dict[str, uuid.UUID],
    tmp_path: Path,
) -> None:
    plain = search(owner, database, setup_with(retrieval=RETRIEVAL))
    empty = tmp_path / "prompts"
    empty.mkdir()

    with capture_logs() as logs:
        broken = search(
            owner, database, setup_with(translation=translation_setup(replies(), prompts=empty))
        )
        query_translation.clear_translation_cache()
        _ledger_at_limit(db, database)
        budget = search(owner, database, setup_with(translation=translation_setup(replies())))

    assert broken == plain
    assert budget == plain
    assert outcomes(logs) == ["query_translate_misconfigured", "query_translate_budget_deferred"]


# --- 檢索：同時進行、逾時 ----------------------------------------------------------------------


class WaitsForTranslation(QueryVectors):
    """原文轉向量時先確認翻譯已經在呼叫模型（證明兩件事同時在跑），再決定要不要放行翻譯。"""

    def __init__(
        self,
        gated: GatedProvider,
        *,
        release: bool,
        vectors: Mapping[str, Sequence[float]] | None = None,
    ) -> None:
        super().__init__(vectors)
        self.gated = gated
        self.release = release

    def embed_query(self, text: CloudSafeText) -> list[float]:
        vector = super().embed_query(text)
        if len(self.queries) == 1:
            if not self.gated.entered.wait(10):
                raise AssertionError("翻譯沒有和原文轉向量同時在跑")
            if self.release:
                self.gated.release.set()
        return vector


def test_translation_runs_alongside_the_query_vector(
    db: TestDatabase,
    database: Database,
    owner: MemberViewer,
    two_papers: dict[str, uuid.UUID],
) -> None:
    gated = GatedProvider(replies(fake_completion(ENGLISH)))
    vectors = WaitsForTranslation(gated, release=True)

    page = search(owner, database, setup_with(vectors, translation=translation_setup(gated)))

    assert gated.calls == 1
    assert two_papers["by_text"] in ids(page)
    assert [row[2] for row in runs(db)] == ["succeeded"]


def test_waiting_too_long_searches_the_original_and_the_late_answer_is_recorded(
    db: TestDatabase,
    database: Database,
    owner: MemberViewer,
    two_papers: dict[str, uuid.UUID],
    executor: ThreadPoolExecutor,
) -> None:
    plain = search(owner, database, setup_with(retrieval=RETRIEVAL))
    gated = GatedProvider(replies(fake_completion(ENGLISH)))
    vectors = WaitsForTranslation(gated, release=False)
    config = _with(ON, query_translate_timeout_seconds="1")

    with capture_logs() as logs:
        page = search(
            owner,
            database,
            setup_with(vectors, retrieval=config, translation=translation_setup(gated)),
        )
        # 搜尋已經照原文回來了；這時才讓模型回答，等翻譯那條執行緒做完。
        gated.release.set()
        executor.shutdown(wait=True)

    assert page == plain
    assert outcomes(logs) == ["query_translate_wait_timeout"]
    assert outcomes(logs, "翻譯：結束") == ["query_translate_late"]
    [(_paper, _kind, status, failure, _sha)] = runs(db)
    assert (status, failure) == ("failed", "query_translate_late")
    assert len(calls(db)) == 1


# --- 檢索：翻頁、快取 -------------------------------------------------------------------------


def test_paging_translates_once_and_pages_join_up(
    db: TestDatabase,
    database: Database,
    owner: MemberViewer,
    published: uuid.UUID,
) -> None:
    for number in range(5):
        paper = make_paper(
            database,
            db,
            10 + number,
            snapshot_id=published,
            title=f"Made-up platform adoption {number}",
        )
        put_vector(db, paper, near(number))
    provider = replies(fake_completion(ENGLISH))
    setup = setup_with(translation=translation_setup(provider))

    pages = [search(owner, database, setup, k=2, offset=offset) for offset in (0, 2, 4)]
    full = search(owner, database, setup)

    assert len(provider.requests) == 1
    assert [paper for page in pages for paper in ids(page)] == ids(full)
    assert all(page.total == full.total for page in pages)
    assert any(hit.text_rank is not None for hit in full.hits)
    assert len(runs(db)) == 1


def test_failures_are_cached_too(
    db: TestDatabase,
    database: Database,
    owner: MemberViewer,
    two_papers: dict[str, uuid.UUID],
) -> None:
    provider = replies(LlmTimeoutError("逾時（測試）"))
    setup = setup_with(translation=translation_setup(provider))

    with capture_logs() as logs:
        first = search(owner, database, setup, k=1)
        second = search(owner, database, setup, k=1, offset=1)

    assert len(provider.requests) == 1
    assert len(runs(db)) == 1
    assert ids(first) + ids(second) == ids(search(owner, database, setup_with(retrieval=RETRIEVAL)))
    used = [(entry["outcome"], entry["cached"]) for entry in logs if entry["event"] == "檢索：翻譯"]
    assert used == [("llm_timeout", False), ("llm_timeout", True)]


# --- 檢索：可見範圍 ---------------------------------------------------------------------------


CANARY = "canary-5d2a91 Made-up platform adoption private"


def test_translated_text_leg_keeps_visibility(
    db: TestDatabase,
    database: Database,
    owner: MemberViewer,
    other: MemberViewer,
    published: uuid.UUID,
) -> None:
    private = make_paper(
        database, db, 1, snapshot_id=None, issn_l=OUTSIDE, origin=PaperOrigin.IMPORT, title=CANARY
    )
    put_in_library(database, owner.member_id, private)
    put_vector(db, private, FAR)
    tracked = make_paper(
        database, db, 2, snapshot_id=published, title="Made-up platform adoption tracked"
    )
    put_vector(db, tracked, FAR)
    # 一句查詢只翻一次（快取），所以每一次搜尋都可以共用同一個假模型的一個回覆。
    setup = setup_with(translation=translation_setup(replies(fake_completion(ENGLISH))))

    with capture_logs() as logs:
        mine = search(owner, database, setup, scope=RetrievalScope.PERSONAL)
        theirs = {
            scope: search(other, database, setup, scope=scope)
            for scope in (RetrievalScope.PERSONAL, RetrievalScope.LAB, RetrievalScope.TRACKED)
        }

    assert ids(mine) == [private]
    assert mine.hits[0].text_rank == 1
    assert theirs[RetrievalScope.PERSONAL].hits == ()
    assert private not in ids(theirs[RetrievalScope.LAB])
    assert ids(theirs[RetrievalScope.TRACKED]) == [tracked]
    assert "canary-5d2a91" not in repr(logs)


# --- 檢索：向量腿的三種用法 ---------------------------------------------------------------------


def _unit(*values: float) -> tuple[float, ...]:
    norm = sum(value * value for value in values) ** 0.5
    padded = (*values, *(0.0,) * (8 - len(values)))
    return tuple(value / norm for value in padded)


@pytest.fixture
def vector_papers(
    db: TestDatabase, database: Database, published: uuid.UUID
) -> dict[str, uuid.UUID]:
    """標題都沒有翻譯的字（全文檢索腿是空的），只看向量腿：

    - `original`：就是原文的向量（和英文的相似度 0）。
    - `english`：和英文的向量幾乎一樣（和原文的相似度 0.05，低於下限）。
    - `between`：和兩個都是 0.6 左右。
    """
    made = {
        "original": make_paper(database, db, 1, snapshot_id=published, title="Ledger one"),
        "english": make_paper(database, db, 2, snapshot_id=published, title="Ledger two"),
        "between": make_paper(database, db, 3, snapshot_id=published, title="Ledger three"),
    }
    put_vector(db, made["original"], QUERY)
    put_vector(db, made["english"], _unit(0.05, 0.0, 1.0))
    put_vector(db, made["between"], _unit(1.0, 0.0, 1.0))
    return made


@pytest.mark.parametrize(
    ("mode", "expected", "embedded"),
    [
        ("original", ["original", "between"], [CHINESE]),
        ("english", ["english", "between"], [CHINESE, ENGLISH]),
        ("both", ["original", "english", "between"], [CHINESE, ENGLISH]),
    ],
)
def test_vector_query_picks_which_vector_the_vector_leg_uses(
    db: TestDatabase,
    database: Database,
    owner: MemberViewer,
    vector_papers: dict[str, uuid.UUID],
    monkeypatch: pytest.MonkeyPatch,
    mode: str,
    expected: list[str],
    embedded: list[str],
) -> None:
    seen = _spy_search_papers(monkeypatch)
    vectors = QueryVectors({ENGLISH: ENGLISH_VECTOR})
    setup = setup_with(
        vectors,
        retrieval=_with(ON, vector_query=mode),
        translation=translation_setup(replies(fake_completion(ENGLISH))),
    )

    page = search(owner, database, setup)

    assert ids(page) == [vector_papers[name] for name in expected]
    assert all(hit.text_rank is None for hit in page.hits)
    assert vectors.queries == embedded
    # 只有 both 多帶一個向量；其他兩種和原本的參數一模一樣。
    assert ("extra_vector" in seen[0]) is (mode == "both")


def test_both_takes_the_smaller_distance_of_the_two_vectors(
    db: TestDatabase,
    database: Database,
    owner: MemberViewer,
    vector_papers: dict[str, uuid.UUID],
) -> None:
    vectors = QueryVectors({ENGLISH: ENGLISH_VECTOR})
    setup = setup_with(
        vectors,
        retrieval=_with(ON, vector_query="both"),
        translation=translation_setup(replies(fake_completion(ENGLISH))),
    )

    page = search(owner, database, setup)

    # original 對原文的距離 0、english 對英文的距離約 0.001：兩篇都排在只有 0.3 左右的 between
    # 前面；只算其中一個向量的話，另一篇會低於下限、根本不在結果裡。
    assert [(hit.paper_id, hit.vector_rank) for hit in page.hits] == [
        (vector_papers["original"], 1),
        (vector_papers["english"], 2),
        (vector_papers["between"], 3),
    ]
    assert page.total == 3


def test_english_vector_unavailable_falls_back_to_the_original_vector(
    db: TestDatabase,
    database: Database,
    owner: MemberViewer,
    vector_papers: dict[str, uuid.UUID],
) -> None:
    class EnglishFails(QueryVectors):
        def embed_query(self, text: CloudSafeText) -> list[float]:
            vector = super().embed_query(text)
            if len(self.queries) > 1:
                raise EmbeddingTransientError("連不上（測試）")
            return vector

    plain = search(owner, database, setup_with(retrieval=RETRIEVAL))
    setup = setup_with(
        EnglishFails(),
        retrieval=_with(ON, vector_query="english"),
        translation=translation_setup(replies(fake_completion(ENGLISH))),
    )

    with capture_logs() as logs:
        page = search(owner, database, setup)

    assert ids(page) == ids(plain) == [vector_papers["original"], vector_papers["between"]]
    assert outcomes(logs, "檢索：英文翻譯沒能轉成向量，向量腿用原文的向量") == [
        "query_translate_english_vector_unavailable"
    ]
    assert outcomes(logs) == ["succeeded"]


# --- 評估重用的參數只收自己產生的 ----------------------------------------------------------------


def test_translation_and_english_vector_need_a_query_vector(
    database: Database, owner: MemberViewer
) -> None:
    made = query_translation._make(CHINESE, ENGLISH, None)

    with pytest.raises(ValueError, match="只能和 query_vector 一起給"):
        retrieve(
            owner,
            database,
            setup_with(),
            query=CHINESE,
            translation=made,
            scope=RetrievalScope.TRACKED,
            filters=PaperListFilters(),
            k=20,
        )


# --- API ---------------------------------------------------------------------------------------


def test_api_pages_translate_once_and_never_return_the_translation(
    db: TestDatabase, database: Database, published: uuid.UUID
) -> None:
    for number in range(25):
        paper = make_paper(
            database,
            db,
            100 + number,
            snapshot_id=published,
            title=f"Made-up platform adoption {number}",
        )
        put_vector(db, paper, near(number % 10))
    provider = replies(fake_completion(ENGLISH))
    api = Api(
        database,
        PaperSearchSetup(
            embedding=CONFIG,
            retrieval=ON,
            cloud_policy=CloudPolicy(),
            provider=QueryVectors(),
            clock=lambda: NOW,
            translation=translation_setup(provider),
        ),
    )
    owner, _token = api.owner

    pages = api.walk([("q", CHINESE)])

    assert len(provider.requests) == 1
    assert [len(page["items"]) for page in pages] == [20, 5]
    expected = search(owner, database, setup_with(translation=translation_setup(replies())))
    assert [uuid.UUID(item["id"]) for page in pages for item in page["items"]] == ids(expected)
    assert all(ENGLISH not in repr(page) for page in pages)


# --- Codex 主審查後的修正（H1、H2、M1、M2、M3、M8、M9、M14、M15） ------------------------------


class _Clock:
    """可控的 `monotonic`：測試自己決定什麼時候跨過截止時間（不用真的等）。"""

    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


def _paperless(database: Database, provider: Any, clock: _Clock, *, deadline: float = 5.0) -> Any:
    return run_paperless_text_job(
        SystemViewer(),
        database,
        provider,
        gateway_config(PROMPTS),
        LlmTask.QUERY_TRANSLATE,
        CHINESE,
        validate_output=lambda text: text,
        budget_allows=BudgetGuard(database, BUDGET, lambda: NOW),
        deadline=deadline,
        monotonic=clock,
    )


def test_deadline_passing_while_the_run_is_created_does_not_call(
    db: TestDatabase, database: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    """M1：建 run 的交易跨過截止時間 → 不呼叫，run 記 `query_translate_not_started`、沒有帳。"""
    clock = _Clock()
    original = llm_ledger.create_paperless_derivation_run

    def slow_create(*args: Any, **kwargs: Any) -> Any:
        clock.now = 10.0
        return original(*args, **kwargs)

    monkeypatch.setattr(llm_gateway, "create_paperless_derivation_run", slow_create)
    provider = replies(fake_completion(ENGLISH))

    result = _paperless(database, provider, clock)

    assert (result.outcome, result.reason, result.called, result.cost_usd) == (
        TextJobOutcome.FAILED,
        ErrorCode.QUERY_TRANSLATE_NOT_STARTED,
        False,
        None,
    )
    assert provider.requests == []
    [(_paper, _kind, status, failure, _sha)] = runs(db)
    assert (status, failure) == ("failed", "query_translate_not_started")
    assert calls(db) == []


def test_slow_ledger_write_after_a_timely_answer_is_not_late(
    db: TestDatabase, database: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    """M2：模型在截止前回來、記帳的交易才跨過截止 → 照樣成功（晚不晚看收到回應那一刻）。"""
    clock = _Clock()
    original = llm_gateway._record_call

    def slow_record(*args: Any, **kwargs: Any) -> Any:
        clock.now = 10.0
        return original(*args, **kwargs)

    monkeypatch.setattr(llm_gateway, "_record_call", slow_record)

    result = _paperless(database, replies(fake_completion(ENGLISH)), clock)

    assert (result.outcome, result.text, result.reason) == (
        TextJobOutcome.SUCCEEDED,
        ENGLISH,
        None,
    )
    assert [row[2:4] for row in runs(db)] == [("succeeded", None)]


def test_finishing_error_after_the_ledger_keeps_called_and_cost(
    db: TestDatabase, database: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    """M9：記帳成功、把 run 改成 succeeded 的交易失敗 → 照原文繼續，但保留「呼叫過」與帳本的
    費用（評估的統計不少算）；run 收成 `llm_gateway_error`。"""

    def broken(*args: Any, **kwargs: Any) -> None:
        raise RuntimeError("收尾失敗（測試）")

    monkeypatch.setattr(llm_gateway, "update_derivation_run_succeeded", broken)

    with capture_logs() as logs:
        result = translate_query(
            database,
            translation_setup(replies(fake_completion(ENGLISH))),
            ON,
            CHINESE,
            deadline=time.monotonic() + FAR_DEADLINE,
        )

    [(_output, _reason, _raw, cost)] = calls(db)
    assert (result.text, result.reason, result.called) == (
        None,
        ErrorCode.QUERY_TRANSLATE_ERROR,
        True,
    )
    assert result.cost_usd == cost
    assert cost > 0
    [(_paper, _kind, status, failure, _sha)] = runs(db)
    assert (status, failure) == ("failed", "llm_gateway_error")
    assert outcomes(logs, "翻譯：結束") == ["query_translate_error"]
    assert CHINESE not in repr(logs)
    assert ENGLISH not in repr(logs)


class _RefusingPool:
    def submit(self, *args: object, **kwargs: object) -> object:
        raise RuntimeError("cannot schedule new futures after shutdown")


def test_pool_refusing_the_job_searches_the_original(
    db: TestDatabase,
    database: Database,
    owner: MemberViewer,
    two_papers: dict[str, uuid.UUID],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """H1：翻譯排不進執行緒池 → 搜尋照原文、結果和關著一樣，不丟錯、不呼叫模型。"""
    plain = search(owner, database, setup_with(retrieval=RETRIEVAL))
    monkeypatch.setattr(query_translation, "_executor", _RefusingPool())
    provider = replies(fake_completion(ENGLISH))

    with capture_logs() as logs:
        page = search(owner, database, setup_with(translation=translation_setup(provider)))

    assert page == plain
    assert outcomes(logs) == ["query_translate_error"]
    assert provider.requests == []
    assert runs(db) == []


def test_waiting_too_long_cancels_a_job_that_has_not_started(
    db: TestDatabase,
    database: Database,
    owner: MemberViewer,
    two_papers: dict[str, uuid.UUID],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """M3：執行緒都在忙、搜尋等到總時限 → 還沒開始的翻譯工作被取消：之後不查預算、不寫列、
    不呼叫（翻譯那一邊連「翻譯：結束」都沒有）。"""
    busy = ThreadPoolExecutor(max_workers=1, thread_name_prefix="test-translate-busy")
    monkeypatch.setattr(query_translation, "_executor", busy)
    started, release = threading.Event(), threading.Event()

    def occupy() -> None:
        started.set()
        if not release.wait(10):
            raise AssertionError("沒有被放行")

    blocker = busy.submit(occupy)
    assert started.wait(10)
    plain = search(owner, database, setup_with(retrieval=RETRIEVAL))
    provider = replies(fake_completion(ENGLISH))
    config = _with(ON, query_translate_timeout_seconds="0.2")

    with capture_logs() as logs:
        page = search(
            owner, database, setup_with(retrieval=config, translation=translation_setup(provider))
        )
        release.set()
        busy.shutdown(wait=True)

    assert blocker.result(timeout=0) is None
    assert page == plain
    assert outcomes(logs) == ["query_translate_wait_timeout"]
    assert outcomes(logs, "翻譯：結束") == []
    assert provider.requests == []
    assert runs(db) == []


@pytest.mark.parametrize(
    "error",
    [
        RuntimeError("非預期（測試）"),
        OperationalError("SELECT 1", {}, Exception("canceling statement due to timeout")),
    ],
    ids=["unexpected", "database"],
)
def test_any_english_vector_error_falls_back_to_the_original_vector(
    db: TestDatabase,
    database: Database,
    owner: MemberViewer,
    vector_papers: dict[str, uuid.UUID],
    error: Exception,
) -> None:
    """H2：英文向量是多出來的，轉不成（任何一種錯誤）都退回原文的向量，搜尋不出錯。"""

    class EnglishBreaks(QueryVectors):
        def embed_query(self, text: CloudSafeText) -> list[float]:
            vector = super().embed_query(text)
            if len(self.queries) > 1:
                raise error
            return vector

    plain = search(owner, database, setup_with(retrieval=RETRIEVAL))
    setup = setup_with(
        EnglishBreaks(),
        retrieval=_with(ON, vector_query="both"),
        translation=translation_setup(replies(fake_completion(ENGLISH))),
    )

    with capture_logs() as logs:
        page = search(owner, database, setup)

    assert ids(page) == ids(plain) == [vector_papers["original"], vector_papers["between"]]
    [warned] = [
        entry
        for entry in logs
        if entry["event"] == "檢索：英文翻譯沒能轉成向量，向量腿用原文的向量"
    ]
    assert (warned["outcome"], warned["error_type"]) == (
        "query_translate_english_vector_unavailable",
        type(error).__name__,
    )
    assert "canceling statement" not in repr(logs)


def test_zero_vector_weight_does_not_embed_the_english_translation(
    db: TestDatabase,
    database: Database,
    owner: MemberViewer,
    two_papers: dict[str, uuid.UUID],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """M8：向量腿權重是 0（沒有向量腿）時，`english`／`both` 不多轉英文向量（不多用額度）。"""
    seen = _spy_search_papers(monkeypatch)
    vectors = QueryVectors({ENGLISH: ENGLISH_VECTOR})
    setup = setup_with(
        vectors,
        retrieval=_with(ON, vector_query="both", vector_weight="0"),
        translation=translation_setup(replies(fake_completion(ENGLISH))),
    )

    page = search(owner, database, setup)

    assert vectors.queries == [CHINESE]
    assert "extra_vector" not in seen[0]
    assert seen[0]["text_query"] == ENGLISH
    assert ids(page) == [two_papers["by_text"]]


def test_off_embeds_the_original_once_per_search_without_a_second_vector(
    db: TestDatabase,
    database: Database,
    owner: MemberViewer,
    two_papers: dict[str, uuid.UUID],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """M14：關著時（就算 `vector_query` 寫 english／both）每次搜尋、每一頁原文都只轉一次向量，
    `search_papers` 從沒收到 `extra_vector`，參數和原本的鍵一樣、全文腿用原文。"""
    seen = _spy_search_papers(monkeypatch)
    monkeypatch.setattr(query_translation, "_submit", _no_submit)
    vectors = QueryVectors({ENGLISH: ENGLISH_VECTOR})
    provider = replies()
    pages = []
    for mode in ("original", "english", "both"):
        setup = setup_with(
            vectors,
            retrieval=_with(ON, query_translate=False, vector_query=mode),
            translation=translation_setup(provider),
        )
        pages.append([search(owner, database, setup, k=1, offset=offset) for offset in (0, 1)])

    assert vectors.queries == [CHINESE] * 6
    assert len(seen) == 6
    assert all(set(kwargs) == ORIGINAL_KEYWORDS for kwargs in seen)
    assert all(kwargs["text_query"] == CHINESE for kwargs in seen)
    assert pages[0] == pages[1] == pages[2]
    assert provider.requests == []
    assert runs(db) == []


def test_both_second_vector_keeps_visibility_and_exclusions(
    db: TestDatabase,
    database: Database,
    owner: MemberViewer,
    other: MemberViewer,
    published: uuid.UUID,
) -> None:
    """M15：`both` 的第二個向量（英文）找得到的論文，照樣受可見範圍與排除的條件管：B 看不到 A 的
    私人論文；被排除的（含加進文獻庫之後才被排除的）在任何範圍都不出現。這幾篇只有英文向量
    找得到（離原文的向量很遠），所以擋下它們的是第二個向量那一段的條件。"""
    private = make_paper(
        database, db, 1, snapshot_id=None, issn_l=OUTSIDE, origin=PaperOrigin.IMPORT, title=CANARY
    )
    kept = make_paper(database, db, 2, snapshot_id=published, title="Ledger kept")
    excluded = make_paper(
        database, db, 3, snapshot_id=published, title="Ledger erratum", excluded_reason="erratum"
    )
    later = make_paper(database, db, 4, snapshot_id=published, title="Ledger later")
    for paper in (private, kept, later):
        put_in_library(database, owner.member_id, paper)
    execute(db, "UPDATE paper SET excluded_reason = 'erratum' WHERE id = %s", later)
    put_vector(db, private, ENGLISH_VECTOR)
    put_vector(db, kept, _unit(0.05, 0.0, 1.0))
    put_vector(db, excluded, ENGLISH_VECTOR)
    put_vector(db, later, ENGLISH_VECTOR)
    setup = setup_with(
        QueryVectors({ENGLISH: ENGLISH_VECTOR}),
        retrieval=_with(ON, vector_query="both"),
        translation=translation_setup(replies(fake_completion(ENGLISH))),
    )

    with capture_logs() as logs:
        mine = {
            scope: search(owner, database, setup, scope=scope)
            for scope in (RetrievalScope.PERSONAL, RetrievalScope.LAB, RetrievalScope.TRACKED)
        }
        theirs = {
            scope: search(other, database, setup, scope=scope)
            for scope in (RetrievalScope.PERSONAL, RetrievalScope.LAB, RetrievalScope.TRACKED)
        }

    # 對照：A 自己的 personal 經英文向量找得到私人論文（證明這幾篇是第二個向量找到的）。
    assert ids(mine[RetrievalScope.PERSONAL]) == [private, kept]
    assert all(hit.vector_rank is not None for hit in mine[RetrievalScope.PERSONAL].hits)
    assert ids(mine[RetrievalScope.LAB]) == [kept]
    assert ids(mine[RetrievalScope.TRACKED]) == [kept]
    assert theirs[RetrievalScope.PERSONAL].hits == ()
    assert ids(theirs[RetrievalScope.LAB]) == [kept]
    assert ids(theirs[RetrievalScope.TRACKED]) == [kept]
    for page in (*mine.values(), *theirs.values()):
        assert excluded not in ids(page)
        assert later not in ids(page)
    assert "canary-5d2a91" not in repr(logs)


@pytest.mark.parametrize("text_match", ["all", "any"])
def test_translation_reaches_the_text_leg_only_as_a_bound_parameter(
    db: TestDatabase,
    database: Database,
    owner: MemberViewer,
    two_papers: dict[str, uuid.UUID],
    text_match: str,
) -> None:
    """M15：兩種全文查詢（`all`、`any`）的翻譯都只經參數綁定進資料庫：送出的 SQL 文字裡沒有
    翻譯，參數裡有。N6：鎖定實際執行的那一句檢索（有 `text_leg` 的），各自斷言它用的是那種比對方式、
    綁定的全文查詢字是翻譯（帳本寫入也會綁定模型輸出，不能拿它們湊數）。"""
    statements: list[tuple[str, object]] = []

    def record(
        _conn: object, _cursor: object, statement: str, parameters: object, *_rest: object
    ) -> None:
        statements.append((statement, parameters))

    setup = setup_with(
        retrieval=_with(ON, text_match=text_match),
        translation=translation_setup(replies(fake_completion(ENGLISH))),
    )
    engine = database._engine
    event.listen(engine, "before_cursor_execute", record)
    try:
        page = search(owner, database, setup)
    finally:
        event.remove(engine, "before_cursor_execute", record)

    assert two_papers["by_text"] in ids(page)
    assert statements
    assert all(ENGLISH not in statement for statement, _params in statements)
    [(sql, params)] = [(sql, params) for sql, params in statements if "text_leg" in sql]
    assert isinstance(params, Mapping)
    assert params["text_query"] == ENGLISH
    assert CHINESE not in repr(params)
    expected, other_match = (
        ("websearch_to_tsquery", "string_agg")
        if text_match == "all"
        else ("string_agg", "websearch")
    )
    assert expected in sql
    assert other_match not in sql


def _walk_raw(api: Api) -> list[tuple[int, Any]]:
    """經 API 翻完一次搜尋的每一頁：（狀態碼, 整份 JSON）。"""
    pages: list[tuple[int, Any]] = []
    params: list[tuple[str, str]] = [("q", CHINESE)]
    while True:
        response = api.get(params)
        pages.append((response.status_code, response.json()))
        cursor = pages[-1][1].get("next_cursor") if response.status_code == 200 else None
        if cursor is None:
            return pages
        params = [("q", CHINESE), ("cursor", cursor)]


@pytest.mark.parametrize(
    ("failure", "code"),
    [("timeout", "llm_timeout"), ("budget", "query_translate_budget_deferred")],
)
def test_api_pages_after_a_failed_translation_match_off(
    db: TestDatabase,
    database: Database,
    published: uuid.UUID,
    failure: str,
    code: str,
) -> None:
    """M15：API 翻頁時翻譯失敗（逾時、預算）→ 每一頁都和關著時一樣（照原文），只試一次。N7：關著時
    也走一次 API，逐頁比狀態碼與整份 JSON（欄位、分頁資訊、有沒有多出譯文都要一樣）。"""
    for number in range(25):
        paper = make_paper(
            database,
            db,
            100 + number,
            snapshot_id=published,
            title=f"Made-up platform adoption {number}",
        )
        put_vector(db, paper, near(number % 10))
    if failure == "budget":
        _ledger_at_limit(db, database)
        provider = replies(fake_completion(ENGLISH))
    else:
        provider = replies(LlmTimeoutError("逾時（測試）"))
    before = len(runs(db))
    api = Api(
        database,
        PaperSearchSetup(
            embedding=CONFIG,
            retrieval=ON,
            cloud_policy=CloudPolicy(),
            provider=QueryVectors(),
            clock=lambda: NOW,
            translation=translation_setup(provider),
        ),
    )
    off = Api(
        database,
        PaperSearchSetup(
            embedding=CONFIG,
            retrieval=RETRIEVAL,
            cloud_policy=CloudPolicy(),
            provider=QueryVectors(),
            clock=lambda: NOW,
        ),
    )
    owner, _token = api.owner

    with capture_logs() as logs:
        pages = _walk_raw(api)
    plain_pages = _walk_raw(off)

    assert [status for status, _body in pages] == [200, 200]
    assert pages == plain_pages
    assert [len(body["items"]) for _status, body in pages] == [20, 5]
    plain = search(owner, database, setup_with(retrieval=RETRIEVAL))
    assert [uuid.UUID(item["id"]) for _status, body in pages for item in body["items"]] == ids(
        plain
    )
    assert all(ENGLISH not in repr(body) for _status, body in pages)
    assert [
        (entry["outcome"], entry["cached"]) for entry in logs if entry["event"] == "檢索：翻譯"
    ] == [
        (code, False),
        (code, True),
    ]
    # 逾時：呼叫一次、記一筆 failed 的 run；預算：不呼叫、不寫列。翻頁都不再試。
    assert len(provider.requests) == (1 if failure == "timeout" else 0)
    assert len(runs(db)) - before == (1 if failure == "timeout" else 0)


@pytest.mark.parametrize(
    ("output", "code"),
    [
        ("平台採用的譯文", "query_translate_not_latin"),  # 驗不過：拉丁字母不夠多
        (f"{ENGLISH} " * 3, "query_translate_too_long"),  # 驗不過：太長
    ],
    ids=["not-latin", "too-long"],
)
def test_failure_logs_never_contain_the_query_or_the_model_output(
    db: TestDatabase,
    database: Database,
    owner: MemberViewer,
    two_papers: dict[str, uuid.UUID],
    output: str,
    code: str,
) -> None:
    """M15：翻譯失敗時，搜尋與翻譯兩邊的日誌同時不含原題與模型回的文字。N8：每組都確認模型真的被
    呼叫一次、回了測試的文字，而且是預期的拒收代碼（不是預算、排隊逾時等別的失敗）。"""
    provider = replies(fake_completion(output))
    setup = setup_with(translation=translation_setup(provider))

    with capture_logs() as logs:
        search(owner, database, setup)

    assert len(provider.requests) == 1
    assert outcomes(logs) == [code]
    assert outcomes(logs, "翻譯：結束") == [code]
    [(_paper, _kind, status, failure, _sha)] = runs(db)
    assert (status, failure) == ("failed", code)
    [(output_text, _reason, _raw, _cost)] = calls(db)
    assert output_text == output
    logged = repr(logs)
    assert CHINESE not in logged
    assert output.strip() not in logged
    assert ENGLISH not in logged


# --- Codex 複查一後的修正（H2'、N4） -------------------------------------------------------------


@pytest.mark.parametrize(
    ("reply", "code"),
    [
        (fake_completion("no", stop_reason="refusal"), ErrorCode.LLM_REFUSAL),
        (fake_completion("made-up", stop_reason="max_tokens"), ErrorCode.LLM_TRUNCATED),
    ],
    ids=["refusal", "truncated"],
)
def test_late_refusal_or_truncation_keeps_its_own_code(
    db: TestDatabase, database: Database, reply: Completion, code: ErrorCode
) -> None:
    """N4（ADR-0068 決定 3 第 8 步）：拒答、截斷本來就是失敗，晚於截止才回來時照樣記自己的代碼
    （比「晚到」有資訊），不記 `query_translate_late`；帳照記。"""
    clock = _Clock()
    fake = replies(reply)

    class LateProvider:
        def complete(self, request: Any) -> Any:
            clock.now = 10.0
            return fake.complete(request)

    result = _paperless(database, LateProvider(), clock)

    assert (result.outcome, result.reason, result.called) == (TextJobOutcome.FAILED, code, True)
    [(_paper, _kind, status, failure, _sha)] = runs(db)
    assert (status, failure) == ("failed", code.value)
    [(_output, reject_reason, _raw, cost)] = calls(db)
    assert reject_reason == code.value
    assert cost > 0


def _both_sql_fails(
    monkeypatch: pytest.MonkeyPatch, failing_sql: Sequence[str]
) -> list[dict[str, Any]]:
    """`search_papers` 收到 `extra_vector`（`both` 的兩個向量）時，在那個交易裡先跑 `failing_sql`
    （讓資料庫真的丟錯），沒有就照常查。回每次收到的參數。"""
    seen: list[dict[str, Any]] = []
    original = retrieval_repo.search_papers

    def spy(viewer: Any, connection: Any, **kwargs: Any) -> Any:
        seen.append(kwargs)
        if "extra_vector" in kwargs:
            for statement in failing_sql:
                connection.execute(text(statement))
        return original(viewer, connection, **kwargs)

    monkeypatch.setattr(retrieval_service, "search_papers", spy)
    return seen


# 只在這個交易裡把 `statement_timeout` 設成 1 毫秒，再跑一句一定超過的查詢：PostgreSQL 真的取消它
# （SQLSTATE 57014 query_canceled），測試不用等。
STATEMENT_TIMEOUT_SQL = (
    "SELECT set_config('statement_timeout', '1ms', true)",
    "SELECT pg_sleep(30)",
)


def test_both_query_timeout_retries_with_the_original_vector_in_a_new_transaction(
    db: TestDatabase,
    database: Database,
    owner: MemberViewer,
    vector_papers: dict[str, uuid.UUID],
    published: uuid.UUID,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """H2'：`both` 兩個向量的 SQL 遇到查詢逾時 → 在新的交易裡改用原文的向量重查一次（全文腿照樣用
    英文），結果、快照和 `vector_query=original` 一模一樣；重查的參數和沒給 `extra_vector` 時逐欄
    一樣；記 warning（結果代碼與錯誤類別，不記查詢字與譯文）。"""
    original_setup = setup_with(
        QueryVectors({ENGLISH: ENGLISH_VECTOR}),
        retrieval=_with(ON, vector_query="original"),
        translation=translation_setup(replies(fake_completion(ENGLISH))),
    )
    expected = search(owner, database, original_setup)
    query_translation.clear_translation_cache()
    seen = _both_sql_fails(monkeypatch, STATEMENT_TIMEOUT_SQL)
    vectors = QueryVectors({ENGLISH: ENGLISH_VECTOR})
    setup = setup_with(
        vectors,
        retrieval=_with(ON, vector_query="both"),
        translation=translation_setup(replies(fake_completion(ENGLISH))),
    )

    with capture_logs() as logs:
        page = search(owner, database, setup)

    assert page == expected
    assert ids(page) == [vector_papers["original"], vector_papers["between"]]
    assert page.snapshot is not None
    assert page.snapshot.id == published
    assert vectors.queries == [CHINESE, ENGLISH]
    first, retry = seen
    assert list(first["extra_vector"]) == list(ENGLISH_VECTOR)
    assert set(retry) == ORIGINAL_KEYWORDS
    assert {key: retry[key] for key in ORIGINAL_KEYWORDS} == {
        key: first[key] for key in ORIGINAL_KEYWORDS
    }
    assert retry["text_query"] == ENGLISH
    [warned] = [
        entry for entry in logs if entry["event"] == "檢索：兩個向量的查詢逾時，改用原文的向量重查"
    ]
    assert (warned["log_level"], warned["outcome"], warned["error_type"]) == (
        "warning",
        "query_translate_both_query_timeout",
        "OperationalError",
    )
    logged = repr(logs)
    assert CHINESE not in logged
    assert ENGLISH not in logged
    assert "statement timeout" not in logged


def test_both_other_database_errors_still_raise(
    db: TestDatabase,
    database: Database,
    owner: MemberViewer,
    vector_papers: dict[str, uuid.UUID],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """H2'：只有查詢逾時會改用原文的向量重查；其他資料庫錯誤（這裡是除以零）照舊往外丟、不重查。"""
    seen = _both_sql_fails(monkeypatch, ("SELECT 1 / 0",))
    setup = setup_with(
        QueryVectors({ENGLISH: ENGLISH_VECTOR}),
        retrieval=_with(ON, vector_query="both"),
        translation=translation_setup(replies(fake_completion(ENGLISH))),
    )

    with capture_logs() as logs, pytest.raises(DBAPIError) as caught:
        search(owner, database, setup)

    assert getattr(caught.value.orig, "sqlstate", None) == "22012"
    assert len(seen) == 1
    assert "extra_vector" in seen[0]
    assert not any(entry["event"].startswith("檢索：兩個向量的查詢逾時") for entry in logs)


def test_both_without_extra_vector_never_retries(
    db: TestDatabase,
    database: Database,
    owner: MemberViewer,
    vector_papers: dict[str, uuid.UUID],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """H2'：單向量（沒有 `extra_vector`）的檢索遇到查詢逾時照舊往外丟（原本的行為，一行都沒改）。"""
    seen: list[dict[str, Any]] = []
    original = retrieval_repo.search_papers

    def spy(viewer: Any, connection: Any, **kwargs: Any) -> Any:
        seen.append(kwargs)
        for statement in STATEMENT_TIMEOUT_SQL:
            connection.execute(text(statement))
        return original(viewer, connection, **kwargs)

    monkeypatch.setattr(retrieval_service, "search_papers", spy)

    with pytest.raises(OperationalError) as caught:
        search(owner, database, setup_with(retrieval=RETRIEVAL))

    assert getattr(caught.value.orig, "sqlstate", None) == "57014"
    assert len(seen) == 1


# --- Codex 複查二：只接檢索那一句的逾時（R1）、重查換快照與可見範圍（R2） ------------------------


def test_both_timeout_while_reading_the_snapshot_still_raises(
    db: TestDatabase,
    database: Database,
    owner: MemberViewer,
    vector_papers: dict[str, uuid.UUID],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """R1：`both` 只有「兩個向量的那一句檢索 SQL」遇到查詢逾時才重查。讀已發佈快照時資料庫真的
    丟 57014（同樣用 `statement_timeout`＋`pg_sleep`）→ 照舊往外丟：快照只讀一次、檢索 SQL 沒跑、
    不記重查的 warning。"""
    reads: list[str] = []
    original = snapshots_repo.find_latest_published_snapshot

    def timed_out(viewer: Any, connection: Any) -> Any:
        reads.append("snapshot")
        for statement in STATEMENT_TIMEOUT_SQL:
            connection.execute(text(statement))
        return original(viewer, connection)

    monkeypatch.setattr(retrieval_service, "find_latest_published_snapshot", timed_out)
    seen = _spy_search_papers(monkeypatch)
    setup = setup_with(
        QueryVectors({ENGLISH: ENGLISH_VECTOR}),
        retrieval=_with(ON, vector_query="both"),
        translation=translation_setup(replies(fake_completion(ENGLISH))),
    )

    with capture_logs() as logs, pytest.raises(OperationalError) as caught:
        search(owner, database, setup)

    assert getattr(caught.value.orig, "sqlstate", None) == "57014"
    assert reads == ["snapshot"]
    assert seen == []
    assert not any(entry["event"].startswith("檢索：兩個向量的查詢逾時") for entry in logs)


def test_both_retry_reads_the_new_snapshot_and_keeps_the_viewer_and_visibility(
    db: TestDatabase,
    database: Database,
    owner: MemberViewer,
    other: MemberViewer,
    published: uuid.UUID,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """R2：`both` 兩個向量的 SQL 逾時後重查——

    - 第一個交易完整結束（退回、連線還回）之後、重查的交易開始之前，另一條連線發佈新的快照、把幾篇
      改成新快照的論文。回應的快照、`this_week` 用的快照 id 與結果都是重查那個交易讀到的（新的）；
      第一次讀到的是舊的。
    - `search_papers` 兩次收到的 viewer（位置參數）是同一個。
    - 重查（只有原文的向量）照樣是 personal 範圍：別人的私人論文、被排除的、不在自己文獻庫的都不
      出現，雖然它們的向量就是原文的向量、標題也有翻譯的字。
    """
    title = "Made-up platform adoption"  # 英文的全文檢索腿也找得到
    mine_private = make_paper(
        database, db, 1, snapshot_id=None, issn_l=OUTSIDE, origin=PaperOrigin.IMPORT, title=title
    )
    mine_tracked = make_paper(database, db, 2, snapshot_id=None, title=title)
    mine_old = make_paper(database, db, 3, snapshot_id=published, title=title)
    mine_excluded = make_paper(database, db, 4, snapshot_id=None, title=title)
    theirs_private = make_paper(
        database, db, 5, snapshot_id=None, issn_l=OUTSIDE, origin=PaperOrigin.IMPORT, title=CANARY
    )
    not_mine = make_paper(database, db, 6, snapshot_id=None, title=title)
    for paper in (mine_private, mine_tracked, mine_old, mine_excluded):
        put_in_library(database, owner.member_id, paper)
    put_in_library(database, other.member_id, theirs_private)
    execute(db, "UPDATE paper SET excluded_reason = 'erratum' WHERE id = %s", mine_excluded)
    new_snapshot_papers = (mine_private, mine_tracked, mine_excluded, theirs_private, not_mine)
    for paper in (*new_snapshot_papers, mine_old):
        put_vector(db, paper, QUERY)

    calls: list[tuple[Any, dict[str, Any]]] = []
    original_search = retrieval_repo.search_papers

    def spy(*args: Any, **kwargs: Any) -> Any:
        viewer = args[0] if args else kwargs["viewer"]
        calls.append((viewer, dict(kwargs)))
        if "extra_vector" in kwargs:
            connection = args[1] if len(args) > 1 else kwargs["connection"]
            for statement in STATEMENT_TIMEOUT_SQL:
                connection.execute(text(statement))
        return original_search(*args, **kwargs)

    monkeypatch.setattr(retrieval_service, "search_papers", spy)

    transactions: list[str] = []
    switched: list[uuid.UUID] = []
    at_switch: list[list[str]] = []
    real_transaction = database.read_only_snapshot_transaction

    def switch_snapshot() -> None:
        new = make_snapshot(db, 2)
        for paper in new_snapshot_papers:
            execute(db, "UPDATE paper SET first_snapshot_id = %s WHERE id = %s", new, paper)
        switched.append(new)

    @contextmanager
    def watched(**kwargs: Any) -> Iterator[Any]:
        if calls and "extra_vector" in calls[-1][1] and not switched:
            # 兩個向量的那一句已經被取消、這是重查的交易：先記下之前的交易都結束了沒，再換快照。
            at_switch.append(list(transactions))
            switch_snapshot()
        transactions.append("enter")
        try:
            with real_transaction(**kwargs) as connection:
                yield connection
        finally:
            # 真的交易已經退回或 commit、連線已經還回連線池。
            transactions.append("exit")

    monkeypatch.setattr(database, "read_only_snapshot_transaction", watched)
    setup = setup_with(
        QueryVectors({ENGLISH: ENGLISH_VECTOR}),
        retrieval=_with(ON, vector_query="both"),
        translation=translation_setup(replies(fake_completion(ENGLISH))),
    )
    this_week = PaperListFilters(scope=PaperListScope.PERSONAL, this_week=True)

    with capture_logs() as logs:
        page = retrieve(
            owner,
            database,
            setup,
            query=CHINESE,
            scope=RetrievalScope.PERSONAL,
            filters=this_week,
            k=200,
            offset=0,
        )

    [new] = switched
    # 換快照時，第一個（被取消的）交易已經完整結束；重查是另一個交易。
    assert at_switch == [["enter", "exit"]]
    assert transactions == ["enter", "exit", "enter", "exit"]
    first, retry = calls
    assert first[0] is owner
    assert retry[0] is owner
    assert first[1]["current_snapshot_id"] == published
    assert retry[1]["current_snapshot_id"] == new
    assert "extra_vector" in first[1]
    assert set(retry[1]) == ORIGINAL_KEYWORDS
    assert retry[1]["scope"] is RetrievalScope.PERSONAL
    assert retry[1]["filters"] == this_week
    assert retry[1]["text_query"] == ENGLISH
    assert page.snapshot is not None
    assert page.snapshot.id == new
    assert set(ids(page)) == {mine_private, mine_tracked}
    for hidden in (mine_old, mine_excluded, theirs_private, not_mine):
        assert hidden not in ids(page)
    assert outcomes(logs, "檢索：兩個向量的查詢逾時，改用原文的向量重查") == [
        "query_translate_both_query_timeout"
    ]
    assert "canary-5d2a91" not in repr(logs)

    # 對照：新快照之後，`vector_query=original` 查到的就是這一頁（同一個快照、同樣的結果）；
    # 別人自己的 personal 找得到那篇私人論文（證明擋下它的是可見範圍，不是向量或全文）。
    original_setup = setup_with(
        QueryVectors({ENGLISH: ENGLISH_VECTOR}),
        retrieval=_with(ON, vector_query="original"),
        translation=translation_setup(replies(fake_completion(ENGLISH))),
    )
    control = retrieve(
        owner,
        database,
        original_setup,
        query=CHINESE,
        scope=RetrievalScope.PERSONAL,
        filters=this_week,
        k=200,
        offset=0,
    )
    assert page == control
    theirs = retrieve(
        other,
        database,
        original_setup,
        query=CHINESE,
        scope=RetrievalScope.PERSONAL,
        filters=this_week,
        k=200,
        offset=0,
    )
    assert ids(theirs) == [theirs_private]


# --- Codex 複查三：重查時只靠私人可見性擋住的對照（T1） ------------------------------------------


def test_both_retry_hides_other_members_private_paper_by_visibility_alone(
    db: TestDatabase,
    database: Database,
    owner: MemberViewer,
    other: MemberViewer,
    published: uuid.UUID,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """T1：上一個測試裡別人的私人論文同時不在搜尋者的文獻庫，分不出擋住它的是私人可見性還是
    `personal` 的文獻庫條件。這裡用 `lab` 範圍（範圍條件不看任何人的文獻庫）：兩篇都只在別人的
    文獻庫、都不在搜尋者的、都不在追蹤範圍、期刊與向量一樣、標題都有翻譯的字，只差 `lab_visible`——

    - `theirs_private`：上傳的（`import`），`lab_visible` 假＝別人的私人論文。
    - `theirs_shared`：引用擴展的（`expansion`），`lab_visible` 真（非私人的版本，正面對照）。

    `both` 兩個向量的 SQL 逾時、改用原文的向量重查（降級）後：非私人的那篇出現、私人的那篇不
    出現；和沒有降級的 `vector_query=original` 同一頁；別人自己搜得到那篇私人論文（不是向量或
    全文找不到）。`lab` 範圍裡 `lab_visible` 有兩道：範圍條件（`visible_lab_papers`）和可見條件
    （`visible_papers`）；只拿掉其中一道這裡仍擋得住（另一道單獨擋），兩道都拿掉才會出現。
    """
    shared_title = "Made-up platform adoption shared"
    theirs_private = make_paper(
        database, db, 1, snapshot_id=None, issn_l=OUTSIDE, origin=PaperOrigin.IMPORT, title=CANARY
    )
    theirs_shared = make_paper(
        database,
        db,
        2,
        snapshot_id=None,
        issn_l=OUTSIDE,
        origin=PaperOrigin.EXPANSION,
        title=shared_title,
    )
    for paper in (theirs_private, theirs_shared):
        put_in_library(database, other.member_id, paper)
        put_vector(db, paper, QUERY)
    # 兩篇只差 `lab_visible`（都不在追蹤範圍、都沒有排除、都不在搜尋者的文獻庫）。
    assert execute(
        db,
        "SELECT p.id, p.lab_visible, p.in_scope, p.excluded_reason,"
        " ARRAY(SELECT li.owner_id FROM library_item AS li WHERE li.paper_id = p.id)"
        " FROM paper AS p WHERE p.id IN (%s, %s) ORDER BY p.lab_visible",
        theirs_private,
        theirs_shared,
    ) == [
        (theirs_private, False, False, None, [other.member_id]),
        (theirs_shared, True, False, None, [other.member_id]),
    ]

    seen = _both_sql_fails(monkeypatch, STATEMENT_TIMEOUT_SQL)
    setup = setup_with(
        QueryVectors({ENGLISH: ENGLISH_VECTOR}),
        retrieval=_with(ON, vector_query="both"),
        translation=translation_setup(replies(fake_completion(ENGLISH))),
    )

    with capture_logs() as logs:
        page = search(owner, database, setup, scope=RetrievalScope.LAB)

    first, retry = seen
    assert "extra_vector" in first
    assert set(retry) == ORIGINAL_KEYWORDS
    assert retry["scope"] is RetrievalScope.LAB
    assert outcomes(logs, "檢索：兩個向量的查詢逾時，改用原文的向量重查") == [
        "query_translate_both_query_timeout"
    ]
    assert ids(page) == [theirs_shared]
    assert theirs_private not in ids(page)
    assert "canary-5d2a91" not in repr(logs)

    # 對照：沒有降級的 `vector_query=original` 查到同一頁；別人自己的 personal 找得到那篇私人論文。
    original_setup = setup_with(
        QueryVectors({ENGLISH: ENGLISH_VECTOR}),
        retrieval=_with(ON, vector_query="original"),
        translation=translation_setup(replies(fake_completion(ENGLISH))),
    )
    assert search(owner, database, original_setup, scope=RetrievalScope.LAB) == page
    theirs = search(other, database, original_setup, scope=RetrievalScope.PERSONAL)
    assert set(ids(theirs)) == {theirs_private, theirs_shared}
