"""評估一次比多組設定的預檢（`services/evaluation._check_variants`）與 provider 指示文字的核對
（`services/embeddings.provider_query_instruction`、`embed_search_query`），不連資料庫（epic-4c
PR A、Gemini 審查 test 中2、test 低4、ADR-0066 決定第 7 點）。

- `_check_variants` 的五條 `ValueError`（沒有組、編號不是 1、2、3…、`setup.embedding` 或
  `setup.retrieval` 和這組的設定對不上、各組的向量模型不同）都在讀題目之前丟。
- provider 沒宣告 `query_instruction` 或報 None、設定卻有指示文字：送出前擋（沒碰資料庫、沒占
  額度、provider 沒被呼叫），Workers AI adapter 一個請求都沒送。
- provider 的 `query_instruction` 不是文字或 None（忘了加 `@property` 的方法、整數）：丟
  `EmbeddingModelMismatchError`；評估在讀題目之前就擋。

資料庫用一個「碰到就丟錯」的替身：測試若碰到資料庫（讀題、占額度、記帳）就會紅。指示文字、查詢、
帳號都是測試自己編的；Workers AI 用 `httpx2.MockTransport`，不連網路。
"""

from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any, cast

import httpx2
import pytest
from pydantic import SecretStr

import radar.services.embeddings as services_embeddings
import radar.services.evaluation as services_evaluation
from radar.adapters.fake import FakeEmbeddingProvider
from radar.adapters.workers_ai import WorkersAiEmbeddingProvider
from radar.config import load_embedding_config, load_retrieval_config
from radar.domain.embeddings import EmbeddingConfig
from radar.domain.evaluation import apply_eval_variant
from radar.domain.policy import CloudPolicy, CloudSafeText
from radar.domain.retrieval import RetrievalConfig
from radar.domain.viewer import SystemViewer
from radar.repo.db import Database
from radar.services.embeddings import EmbeddingModelMismatchError, provider_query_instruction
from radar.services.evaluation import EvalVariantSetup, run_search_eval_variants
from radar.services.retrieval import RetrievalSetup, embed_retrieval_query

ROOT = Path(__file__).resolve().parents[2]
ENV = {"RADAR_CONFIG_DIR": str(ROOT / "config")}
EMBEDDING = load_embedding_config(ENV)
RETRIEVAL = load_retrieval_config(ENV)
INSTRUCTION = "Find made-up papers (test-only)"
OTHER_INSTRUCTION = "Retrieve made-up abstracts (test-only)"
NOW = datetime(2026, 11, 30, 12, 0, tzinfo=UTC)
FLOORS = [Decimal("0.2")]
FAKE_ACCOUNT = "0123456789abcdef0123456789abcdef"
FAKE_TOKEN = "fake-token-for-tests"


class _NoDatabase:
    """碰到任何東西就丟錯的資料庫替身（讀題、占額度、記帳都要經過它）。"""

    def __getattr__(self, name: str) -> Any:
        raise AssertionError(f"預檢沒過之前不該碰資料庫（{name}）")


NO_DATABASE = cast(Database, _NoDatabase())


class _Bare:
    """沒宣告 `query_instruction` 的 provider（舊的測試替身就是這樣）：記下每次 `embed_query`。"""

    def __init__(self, model_id: str = EMBEDDING.model_id) -> None:
        self.model_id = model_id
        self.queries: list[CloudSafeText] = []

    def embed_documents(self, texts: Sequence[CloudSafeText]) -> list[list[float]]:
        raise AssertionError("評估不該呼叫 embed_documents")

    def embed_query(self, text: CloudSafeText) -> list[float]:
        self.queries.append(text)
        return [1.0] * EMBEDDING.dimensions


class _MethodNotProperty(_Bare):
    """忘了加 `@property`：`query_instruction` 是一般方法（讀到的是 bound method，不是文字）。"""

    def query_instruction(self) -> str | None:
        return None


class _IntegerInstruction(_Bare):
    """`query_instruction` 是整數（不是文字也不是 None）。"""

    query_instruction = 7


class _Requests:
    """記下 Workers AI adapter 送出的請求（不該有任何一個）。"""

    def __init__(self) -> None:
        self.requests: list[httpx2.Request] = []

    def __call__(self, request: httpx2.Request) -> httpx2.Response:
        self.requests.append(request)
        raise AssertionError("指示文字對不上時不該送出")


def _setup(
    provider: Any,
    embedding: EmbeddingConfig = EMBEDDING,
    retrieval: RetrievalConfig = RETRIEVAL,
) -> RetrievalSetup:
    return RetrievalSetup(
        embedding=embedding,
        retrieval=retrieval,
        cloud_policy=CloudPolicy(),
        provider=provider,
        clock=lambda: NOW,
    )


def _group(
    number: int,
    overrides: Sequence[tuple[str, object]] = (),
    *,
    provider: Any = None,
    embedding: EmbeddingConfig = EMBEDDING,
) -> EvalVariantSetup:
    """一組：照 `overrides` 套用後的設定，`setup` 用同一份設定（provider 沒給時建一個對得上的）。"""
    variant = apply_eval_variant(number, overrides, embedding=embedding, retrieval=RETRIEVAL)
    if provider is None:
        provider = FakeEmbeddingProvider(
            dimensions=variant.embedding.dimensions,
            model_id=variant.embedding.model_id,
            query_instruction=variant.embedding.query_instruction,
        )
    return EvalVariantSetup(variant, _setup(provider, variant.embedding, variant.retrieval))


def _count_calls(monkeypatch: pytest.MonkeyPatch, owner: object, name: str) -> list[object]:
    """把 `owner.name` 包一層：照常呼叫原本的函式，並記下每次呼叫（直接觀察有沒有被呼叫）。"""
    original: Callable[..., Any] = getattr(owner, name)
    calls: list[object] = []

    def counted(*args: Any, **kwargs: Any) -> Any:
        calls.append(name)
        return original(*args, **kwargs)

    monkeypatch.setattr(owner, name, counted)
    return calls


def _bad_groups() -> dict[str, tuple[list[EvalVariantSetup], str]]:
    first = _group(1)
    numbered_two = _group(2)
    with_instruction = _group(1, (("query_instruction", INSTRUCTION),))
    other_model = EMBEDDING.model_copy(update={"model_id": "fake-embedding-other"})
    return {
        "no-groups": ([], "variants 要至少一組"),
        "starts-at-two": ([numbered_two], "編號要是 1、2、3"),
        "skips-a-number": ([first, _group(3)], "編號要是 1、2、3"),
        "embedding-differs-from-setup": (
            # 這組的設定有指示文字，`setup` 卻用沒有指示文字的那一份。
            [
                first,
                EvalVariantSetup(
                    _group(2, (("query_instruction", INSTRUCTION),)).variant, first.setup
                ),
            ],
            "第 2 組的 embedding 設定和 setup 對不上",
        ),
        "retrieval-differs-from-setup": (
            [
                EvalVariantSetup(
                    with_instruction.variant,
                    _setup(
                        with_instruction.setup.provider,
                        with_instruction.variant.embedding,
                        RETRIEVAL.model_copy(update={"vector_min_similarity": Decimal("0.3")}),
                    ),
                )
            ],
            "第 1 組的 retrieval 設定和 setup 對不上",
        ),
        "different-models": (
            [first, _group(2, (("query_instruction", INSTRUCTION),), embedding=other_model)],
            "各組的向量模型要一樣",
        ),
    }


@pytest.mark.parametrize("case", list(_bad_groups()))
def test_bad_variant_setups_are_refused_before_reading_any_question(
    case: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Gemini 審查 test 低4：五條 ValueError 都在讀題目、送任何查詢之前丟（讀題的函式一次都沒被
    # 呼叫、沒碰資料庫）。
    groups, message = _bad_groups()[case]
    read = _count_calls(monkeypatch, services_evaluation, "_prepare")

    with pytest.raises(ValueError, match=message):
        run_search_eval_variants(SystemViewer(), NO_DATABASE, groups, min_similarities=FLOORS)

    assert read == []
    for group in groups:
        provider = group.setup.provider
        assert isinstance(provider, FakeEmbeddingProvider)
        assert provider.query_calls == []


def test_the_good_groups_used_above_pass_the_check(monkeypatch: pytest.MonkeyPatch) -> None:
    # 對照：同一套做法組出的正常兩組會過預檢、走到讀題目（這裡讀題目被換成丟一個記號例外）。
    class ReachedError(Exception):
        """過了預檢、走到讀題目的記號。"""

    def reached(*args: Any, **kwargs: Any) -> Any:
        raise ReachedError

    monkeypatch.setattr(services_evaluation, "_prepare", reached)
    groups = [_group(1), _group(2, (("query_instruction", INSTRUCTION),))]

    with pytest.raises(ReachedError):
        run_search_eval_variants(SystemViewer(), NO_DATABASE, groups, min_similarities=FLOORS)


def _no_instruction_providers(sent: _Requests) -> list[Any]:
    return [
        _Bare(),
        FakeEmbeddingProvider(
            dimensions=EMBEDDING.dimensions, model_id=EMBEDDING.model_id, query_instruction=None
        ),
        WorkersAiEmbeddingProvider(
            SecretStr(FAKE_ACCOUNT),
            SecretStr(FAKE_TOKEN),
            EMBEDDING.api,
            model_id=EMBEDDING.model_id,
            dimensions=EMBEDDING.dimensions,
            query_instruction=None,
            transport=httpx2.MockTransport(sent),
        ),
    ]


def test_provider_without_an_instruction_is_refused_when_the_config_has_one(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Gemini 審查 test 中2（反向）：provider 沒宣告 `query_instruction`（當成不帶）或報 None，設定
    # 卻有指示文字 → 送出前丟錯；沒占額度（占額度的函式一次都沒被呼叫、沒碰資料庫）、沒送。
    reserved = _count_calls(monkeypatch, services_embeddings._QueryLedger, "start")
    holds = _count_calls(monkeypatch, services_embeddings, "create_embedding_quota_hold")
    sent = _Requests()
    providers = _no_instruction_providers(sent)
    instructed = EMBEDDING.model_copy(update={"query_instruction": INSTRUCTION})

    for provider in providers:
        assert provider_query_instruction(provider) is None
        with pytest.raises(EmbeddingModelMismatchError, match="指示文字"):
            embed_retrieval_query(
                SystemViewer(), NO_DATABASE, _setup(provider, instructed), "平台採用"
            )

    bare, fake, adapter = providers
    assert bare.queries == []
    assert fake.query_calls == []
    assert sent.requests == []
    assert (reserved, holds) == ([], [])
    adapter.close()


def test_eval_refuses_a_group_whose_provider_has_no_instruction_before_reading(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Gemini 審查 test 中2（反向，評估）：第 2 組設定有指示文字、provider 沒宣告或報 None → 讀題目
    # 之前就丟錯，第 1 組也一次都沒送。
    sent = _Requests()
    read = _count_calls(monkeypatch, services_evaluation, "_prepare")
    first = _group(1)

    for provider in _no_instruction_providers(sent):
        second = _group(2, (("query_instruction", INSTRUCTION),), provider=provider)
        with pytest.raises(EmbeddingModelMismatchError, match=r"第 2 組.*指示文字"):
            run_search_eval_variants(
                SystemViewer(), NO_DATABASE, [first, second], min_similarities=FLOORS
            )
        if isinstance(provider, WorkersAiEmbeddingProvider):
            provider.close()

    assert read == []
    assert sent.requests == []
    first_provider = first.setup.provider
    assert isinstance(first_provider, FakeEmbeddingProvider)
    assert first_provider.query_calls == []


@pytest.mark.parametrize(
    "provider_type", [_MethodNotProperty, _IntegerInstruction], ids=["method", "integer"]
)
def test_instruction_that_is_not_text_or_none_is_refused(
    provider_type: type[_Bare], monkeypatch: pytest.MonkeyPatch
) -> None:
    # Gemini 審查 test 中2：`query_instruction` 不是文字或 None（忘了 `@property`、整數）→ 丟
    # `EmbeddingModelMismatchError`：直接讀、搜尋送出前、評估讀題目之前都一樣（不管設定有沒有
    # 指示文字），provider 沒被呼叫。
    read = _count_calls(monkeypatch, services_evaluation, "_prepare")
    reserved = _count_calls(monkeypatch, services_embeddings._QueryLedger, "start")
    provider = provider_type()
    message = "query_instruction 要是文字或 None"

    with pytest.raises(EmbeddingModelMismatchError, match=message):
        provider_query_instruction(provider)
    for instruction in (None, INSTRUCTION):
        embedding = EMBEDDING.model_copy(update={"query_instruction": instruction})
        with pytest.raises(EmbeddingModelMismatchError, match=message):
            embed_retrieval_query(SystemViewer(), NO_DATABASE, _setup(provider, embedding), "平台")
    with pytest.raises(EmbeddingModelMismatchError, match=message):
        run_search_eval_variants(
            SystemViewer(),
            NO_DATABASE,
            [_group(1), _group(2, (("query_instruction", OTHER_INSTRUCTION),), provider=provider)],
            min_similarities=FLOORS,
        )

    assert provider.queries == []
    assert (read, reserved) == ([], [])
