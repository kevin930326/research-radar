"""檢索的唯一入口（Story 4.1、FR-26、FR-27、AD-11、ADR-0005）：搜尋、找相似論文、問答、展示問答都
呼叫 `retrieve`，其他地方不自己寫向量或全文檢索的 SQL（SQL 只在 `repo/retrieval.py`）。

`retrieve(viewer, database, setup, *, query 或 paper_id, scope, filters, k, offset)`：

- **搜尋（`query`）**：查詢字串當使用者輸入驗（`domain/retrieval.clean_search_query`）→ 日誌只記
  長度與有沒有中文 → `clear_for_cloud`（來源 `user_query`）→
  `services/embeddings.embed_search_query`
  （`embed_query`、記帳、額度可以用到 100%；額度用完或連不上丟固定的錯，不降級成只用關鍵字）→
  一個唯讀、REPEATABLE READ 的交易裡讀目前已發佈的快照（`this_week` 用）並跑兩條腿＋RRF
  （`repo/retrieval.search_papers`；兩條腿的權重與全文檢索腿的比對方式照 `setup.retrieval`，
  epic-4c PR B、ADR-0067）。權重 0 的腿不跑；`vector_weight` 是 0 時查詢照樣轉成向量（呼叫流程
  不變），只是向量腿不進結果。
- **找相似論文（`paper_id`）**：不呼叫 provider、不占額度。同一個交易裡讀起點
  （`repo/embeddings.find_visible_paper_embedding`：看不到、不存在、被排除都丟
  `RetrievalAnchorNotFoundError`）→ 起點沒有這個模型的向量回空結果（不是錯誤）→ 只用向量腿、拿存好的
  向量查、不含起點自己。不看兩條腿的權重與比對方式（只有一條腿；`vector_weight` 是 0 也照樣找）。
- 向量一律只比 `setup.embedding.model_id`（設定指定的那一個模型）。
- 範圍：先套 viewer 的可見條件、再套 `scope`；`demo` 只給 `PublicViewer`（overload 讓型別檢查擋；
  執行時 `retrieve` 一進來、送查詢向量或讀起點之前就擋，`repo/visibility.visible_demo_papers`
  組條件時再擋一次）。`filters` 的期刊、年份、主題、方法、
  `has_abstract`、`this_week` 和找論文清單同一套；`filters.scope` 要和 `scope` 同名（`demo` 時要是
  預設的 `tracked`），對不上就丟錯（不默默以其中一個為準）。
- 結果：融合後全部的結果（最多 2 × `leg_limit` 篇）在 Python 切出 `offset` 之後的 `k` 篇；`total` 是
  融合後的篇數。兩者出自同一句查詢，所以 `total` 等於翻得到的篇數。結果帶著排名那個交易讀到的
  已發佈快照（`RetrievalPage.snapshot`；找相似論文的起點沒有向量時也照樣讀），呼叫端的回應用它，
  不另外重讀（PR B 審查 M3）。

- **同一句查詢、不同的設定重跑（評估用，Story 4.4）**：`embed_retrieval_query` 先把查詢驗過、
  轉成向量（記帳與額度和搜尋同一條路），回 `SearchQueryVector`；之後把它當 `query_vector` 和同一
  句 `query` 一起交給 `retrieve`，就不再呼叫 provider（例如 `radar eval search` 用多個相似度下限
  重跑同一題時，查詢向量只算一次）。`query_vector` 要和這次的 `query`（驗過的字）、
  `setup.embedding.model_id` 與 `setup.embedding.query_instruction`（實際送出的指示文字，epic-4c
  PR A）都對得上，對不上就丟錯；沒給時行為和原本一樣。指示文字也要對：同一句查詢帶不同的指示文字
  轉出來的向量不同，`radar eval search` 一次比多組指示文字時，用 A 的向量跑 B 的設定會量錯。
  - **只收這個模組算出來的向量**（PR C 審查 H1）：`embed_retrieval_query` 產生物件時用行程內的
    亂數（`_SEAL_SALT`，只在這個模組）對「查詢字、模型、指示文字、向量」算一個 HMAC 封條
    （`seal`）；`retrieve` 重算比對，對不上（呼叫端自己建的、`dataclasses.replace` 換過向量的）一律
    丟錯。所以重用的向量一定是這個行程裡、經過驗字、外送檢查與記帳算出來的。API 不傳這個參數
    （架構測試 `tests/arch/test_query_vector_reuse.py`：只有 `services/evaluation.py` 傳）。
- **呼叫端開好的唯讀交易（評估用，PR C 審查 H2）**：`connection` 給了就在那個交易裡讀（呼叫端要用
  `Database.read_only_snapshot_transaction()` 開），不另開交易；同一題的多個相似度下限因此讀同一份
  資料。給 `connection` 的搜尋一定要同時給 `query_vector`（交易裡不呼叫 provider）。

- **中文查詢先翻成英文**（epic-4g、ADR-0068；`setup.retrieval.query_translate`，預設關）：打開、
  而且查詢裡有中日韓文字（`domain/retrieval.needs_translation`）時，翻譯和原文轉向量同時跑
  （`services/query_translation.translate_alongside`，最多等翻譯的總時限）。翻譯成功：全文檢索腿的
  查詢字換成英文（「換那條腿的輸入」，不是第三條腿）；向量腿照 `vector_query`：`original` 用原文的
  向量、`english` 用英文翻譯轉的向量、`both` 兩個都查（同一條向量腿裡每篇取比較小的距離，
  `repo/retrieval.search_papers` 的 `extra_vector`）。英文向量在翻譯回來之後才轉（額度、記帳和
  原文同一條路；向量腿權重是 0 時不轉）；轉不成（任何一種錯誤）就退回原文的向量（日誌記
  `query_translate_english_vector_unavailable`）。`both` 兩個向量的 SQL 遇到查詢逾時
  （`statement_timeout`）時，在新的交易裡改用原文的向量重查一次（日誌記
  `query_translate_both_query_timeout`；只限自己開交易的搜尋，評估給的交易不重查）。
  翻譯失敗、沒翻或關著：和原本一模一樣（全文腿用原文、只用原文的向量；關著時 `search_papers`
  收到的參數和原本逐欄一樣，不建執行緒、不呼叫模型）。翻譯結果只當查詢字（參數綁定），不回給呼叫端、
  不進日誌。翻譯失敗不丟錯。
  - 評估重用（同查詢向量）：`translation`（`services/query_translation.translate_query` 產生、帶
    封條）與 `english_vector`（英文翻譯的 `SearchQueryVector`）只能和 `query_vector` 一起給；翻譯
    打開、查詢要翻時一定要給 `translation`（交易裡不呼叫模型），翻譯成功而且向量腿要英文時一定要給
    `english_vector`。只有 `services/evaluation.py` 傳
    （`tests/arch/test_query_translation_reuse.py`）。

`setup` 由行程啟動時讀好的設定組成（services 不讀設定檔）。
"""

import hmac
import secrets
import uuid
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime
from functools import partial
from typing import Final, Literal, overload

import structlog

from radar.domain.embeddings import EmbeddingConfig
from radar.domain.errors import ErrorCode
from radar.domain.fingerprints import query_vector_seal
from radar.domain.paper_list import PaperListFilters, PaperListScope
from radar.domain.policy import CloudPolicy, ContentSource, clear_for_cloud
from radar.domain.retrieval import (
    FusedMatch,
    RetrievalAnchorNotFoundError,
    RetrievalConfig,
    RetrievalHit,
    RetrievalPage,
    RetrievalScope,
    VectorQuery,
    clean_search_query,
    needs_translation,
    query_log_facts,
    uses_english_vector,
)
from radar.domain.snapshot import Snapshot
from radar.domain.viewer import PublicViewer, SystemViewer, Viewer
from radar.ports import EmbeddingProvider
from radar.repo.db import Database, DbConnection
from radar.repo.embeddings import find_visible_paper_embedding
from radar.repo.retrieval import search_papers
from radar.repo.snapshots import find_latest_published_snapshot
from radar.services.embeddings import embed_search_query
from radar.services.query_translation import (
    QueryTranslation,
    QueryTranslationSetup,
    check_translation,
    translate_alongside,
)

log = structlog.get_logger(__name__)

type MemberScope = Literal[RetrievalScope.PERSONAL, RetrievalScope.LAB, RetrievalScope.TRACKED]


@dataclass(frozen=True)
class RetrievalSetup:
    """檢索要的設定與依賴（行程啟動時組好）：查詢向量的模型與額度（`embeddings.yaml`）、檢索的數字
    （`retrieval.yaml`）、送雲端的放行設定、provider、時鐘（額度的 UTC 日期與記帳時間）。

    `translation`：中文查詢翻成英文要的設定與 provider（epic-4g、ADR-0068）。None＝沒有組（翻譯
    關著，或 api 沒有 Anthropic 金鑰）：`retrieval.query_translate` 打開時每次要翻都當成
    `query_translate_not_configured`、照原文繼續。"""

    embedding: EmbeddingConfig
    retrieval: RetrievalConfig
    cloud_policy: CloudPolicy
    provider: EmbeddingProvider
    clock: Callable[[], datetime]
    translation: QueryTranslationSetup | None = None


# 查詢向量封條的亂數（每個行程各自產生、不存不印；見模組說明）。
_SEAL_SALT: Final = secrets.token_bytes(32)


def _seal(text: str, model_id: str, instruction: str | None, vector: Sequence[float]) -> bytes:
    return query_vector_seal(_SEAL_SALT, text, model_id, vector, instruction=instruction)


@dataclass(frozen=True, slots=True)
class SearchQueryVector:
    """驗過的查詢字串（去掉頭尾空白）與它的查詢向量（`model_id` 這個模型、帶 `instruction` 這段
    指示文字轉的；None＝沒帶指示文字）。只由 `embed_retrieval_query` 產生（帶封條 `seal`）；交給
    `retrieve(query_vector=…)` 重用，不再呼叫 provider。自己建的物件封條對不上，`retrieve` 不收。"""

    text: str
    model_id: str
    vector: tuple[float, ...]
    seal: bytes = field(repr=False)
    # 放在最後、有預設值：既有的呼叫（含測試故意自己建的假物件）不用改；封條把它算進去，
    # 預設的 None 對不上真的封條。
    instruction: str | None = None


def embed_retrieval_query(
    viewer: Viewer, database: Database, setup: RetrievalSetup, query: object
) -> SearchQueryVector:
    """把搜尋的查詢驗過、轉成向量（和 `retrieve` 的搜尋同一條路：驗字 → 日誌只記長度與有沒有
    中文 → `clear_for_cloud` → `services/embeddings.embed_search_query` 記帳、占額度）。

    Raises:
        InvalidSearchQueryError: 查詢字串不收（不呼叫 provider）。
        SearchQuotaExhaustedError: Workers AI 今天的額度用完了。
        SearchEmbeddingUnavailableError: 查詢沒能轉成向量（連不上等）。
        EmbeddingModelMismatchError: provider 的模型或指示文字和設定不同（沒送、沒記帳）。
    """
    text = clean_search_query(query, max_length=setup.retrieval.query_max_length)
    log.info("檢索：查詢向量", **query_log_facts(text))
    values = tuple(float(v) for v in _embed_cleaned_query(viewer, database, setup, text))
    model_id = setup.embedding.model_id
    # `embed_search_query` 送出前已核對 provider 建立時帶的指示文字＝`setup.embedding` 的（不同就
    # 丟錯、不送；審查 H1），記帳也照它估 token，所以這就是實際送出的指示文字。
    instruction = setup.embedding.query_instruction
    return SearchQueryVector(
        text=text,
        model_id=model_id,
        instruction=instruction,
        vector=values,
        seal=_seal(text, model_id, instruction, values),
    )


def _embed_cleaned_query(
    viewer: Viewer, database: Database, setup: RetrievalSetup, text: str
) -> list[float]:
    # 驗過的查詢字串照「使用者打的字」放行（空字串在呼叫前已經擋下）。
    safe = clear_for_cloud(text, ContentSource.USER_QUERY, None, setup.cloud_policy)
    return embed_search_query(
        viewer, database, setup.provider, setup.embedding, safe, clock=setup.clock
    )


@overload
def retrieve(
    viewer: PublicViewer,
    database: Database,
    setup: RetrievalSetup,
    *,
    query: str | None = None,
    query_vector: SearchQueryVector | None = None,
    translation: QueryTranslation | None = None,
    english_vector: SearchQueryVector | None = None,
    paper_id: uuid.UUID | None = None,
    scope: Literal[RetrievalScope.DEMO],
    filters: PaperListFilters,
    k: int,
    offset: int = 0,
    connection: DbConnection | None = None,
) -> RetrievalPage: ...


@overload
def retrieve(
    viewer: Viewer,
    database: Database,
    setup: RetrievalSetup,
    *,
    query: str | None = None,
    query_vector: SearchQueryVector | None = None,
    translation: QueryTranslation | None = None,
    english_vector: SearchQueryVector | None = None,
    paper_id: uuid.UUID | None = None,
    scope: MemberScope,
    filters: PaperListFilters,
    k: int,
    offset: int = 0,
    connection: DbConnection | None = None,
) -> RetrievalPage: ...


def retrieve(
    viewer: Viewer,
    database: Database,
    setup: RetrievalSetup,
    *,
    query: str | None = None,
    query_vector: SearchQueryVector | None = None,
    translation: QueryTranslation | None = None,
    english_vector: SearchQueryVector | None = None,
    paper_id: uuid.UUID | None = None,
    scope: RetrievalScope,
    filters: PaperListFilters,
    k: int,
    offset: int = 0,
    connection: DbConnection | None = None,
) -> RetrievalPage:
    """依 `query`（搜尋）或 `paper_id`（找相似論文）檢索，回融合後名次 `offset + 1` 起最多 `k` 篇的
    論文 ID 與名次，以及 `total`（見模組說明）。

    Raises:
        ValueError: `translation`／`english_vector` 沒和 `query_vector` 一起給、翻譯打開而查詢要翻時
            重用查詢向量卻沒給 `translation`（或給了不需要的、不是這個查詢的、不是
            `translate_query` 產生的）、翻譯成功而向量腿要英文時沒給 `english_vector`（或它和翻譯、
            設定對不上）。
        ValueError: `query` 與 `paper_id` 不是剛好給一個、給了 `query_vector` 卻沒有 `query`
            （或它和 `query`、設定的模型或指示文字對不上，或不是 `embed_retrieval_query` 算出來
            的）、給了 `connection` 的搜尋沒有 `query_vector`、`k` 不是正整數或超過
            `RetrievalConfig.max_results`、`offset` 不是非負整數，或 `filters.scope` 和 `scope`
            對不上。
        TypeError: `scope` 是 `demo` 但 `viewer` 不是 `PublicViewer`。
        InvalidSearchQueryError: 查詢字串不收（不呼叫 provider）。
        RetrievalAnchorNotFoundError: 找相似論文的起點不存在、看不到或被排除。
        SearchQuotaExhaustedError: Workers AI 今天的額度用完了。
        SearchEmbeddingUnavailableError: 查詢沒能轉成向量（連不上等）。
        EmbeddingModelMismatchError: provider 的模型或建立時帶的指示文字和設定不同（傳 `query`、
            沒給 `query_vector` 時；沒送任何請求、沒占額度、沒記帳）。
    """
    config = setup.retrieval
    scope = RetrievalScope(scope)
    if scope is RetrievalScope.DEMO and not isinstance(viewer, PublicViewer):
        # 分流之前就擋（審查 H1）：不送查詢向量、不占額度、不讀起點。repo 組條件時會再擋一次。
        raise TypeError(f"demo 範圍只給 PublicViewer（現在是 {type(viewer).__name__}）")
    if (query is None) == (paper_id is None):
        raise ValueError("query 與 paper_id 要剛好給一個")
    if query_vector is not None and query is None:
        raise ValueError("query_vector 只能和 query 一起給")
    if (translation is not None or english_vector is not None) and query_vector is None:
        raise ValueError("translation 與 english_vector 只能和 query_vector 一起給（評估重用）")
    if connection is not None and query is not None and query_vector is None:
        raise ValueError("給了 connection 的搜尋要同時給 query_vector（交易裡不呼叫 provider）")
    if type(k) is not int or not 1 <= k <= config.max_results:
        raise ValueError(f"k 要是 1 到 {config.max_results} 的整數")
    if type(offset) is not int or offset < 0:
        raise ValueError("offset 要是非負整數")
    expected = PaperListScope.TRACKED if scope is RetrievalScope.DEMO else PaperListScope(scope)
    if filters.scope is not expected:
        raise ValueError("filters.scope 和 scope 對不上")

    if paper_id is not None:
        matches, snapshot = _similar(viewer, database, setup, paper_id, scope, filters, connection)
    else:
        matches, snapshot = _search(
            viewer,
            database,
            setup,
            query,
            _Reuse(query_vector, translation, english_vector),
            scope,
            filters,
            connection,
        )
    page = matches[offset : offset + k]
    return RetrievalPage(
        hits=tuple(
            RetrievalHit(
                paper_id=match.paper_id,
                rank=offset + index + 1,
                vector_rank=match.vector_rank,
                text_rank=match.text_rank,
            )
            for index, match in enumerate(page)
        ),
        total=len(matches),
        offset=offset,
        k=k,
        snapshot=snapshot,
    )


@contextmanager
def _reading(database: Database, connection: DbConnection | None) -> Iterator[DbConnection]:
    """呼叫端給了唯讀交易的連線就用它（不另開、不結束），沒給就自己開一個唯讀、REPEATABLE READ
    的交易。"""
    if connection is not None:
        yield connection
        return
    with database.read_only_snapshot_transaction() as opened:
        yield opened


@dataclass(frozen=True, slots=True)
class _Reuse:
    """評估先算好、要重用的東西（API 一律全是 None）。"""

    query_vector: SearchQueryVector | None
    translation: QueryTranslation | None
    english_vector: SearchQueryVector | None


def _check_vector(
    setup: RetrievalSetup, value: SearchQueryVector, text: str, *, name: str
) -> tuple[float, ...]:
    """重用的查詢向量要是這個模組算的（封條對得上）、這句查詢、同一個模型、同一段指示文字的。"""
    if not isinstance(value, SearchQueryVector) or not hmac.compare_digest(
        value.seal, _seal(value.text, value.model_id, value.instruction, value.vector)
    ):
        raise ValueError(f"{name} 不是 embed_retrieval_query 算出來的")
    if value.text != text or value.model_id != setup.embedding.model_id:
        raise ValueError(f"{name} 和這次的 query 或設定的模型對不上")
    if value.instruction != setup.embedding.query_instruction:
        raise ValueError(f"{name} 和這次設定的指示文字（query_instruction）對不上")
    return value.vector


def _search(
    viewer: Viewer,
    database: Database,
    setup: RetrievalSetup,
    query: object,
    reuse: _Reuse,
    scope: RetrievalScope,
    filters: PaperListFilters,
    connection: DbConnection | None,
) -> tuple[list[FusedMatch], Snapshot | None]:
    config = setup.retrieval
    text = clean_search_query(query, max_length=config.query_max_length)
    log.info("檢索：搜尋", scope=scope.value, **query_log_facts(text))
    translate = config.query_translate and needs_translation(text)
    if not translate and reuse.translation is not None:
        raise ValueError("翻譯關著或這句查詢不用翻，不能給 translation")
    vector: Sequence[float]
    extra_vector: Sequence[float] | None = None
    text_query = text
    if not translate:
        if reuse.query_vector is None:
            vector = _embed_cleaned_query(viewer, database, setup, text)
        else:
            # 重用先算好的查詢向量（不呼叫 provider、不記帳）。
            vector = _check_vector(setup, reuse.query_vector, text, name="query_vector")
        if reuse.english_vector is not None:
            raise ValueError("沒有翻譯時不能給 english_vector")
    else:
        vector, translation, english = _translated(viewer, database, setup, text, reuse)
        if translation.text is not None:
            # 全文檢索腿換成英文（換那條腿的輸入，不是第三條腿）。
            text_query = translation.text
        if english is not None:
            if config.vector_query is VectorQuery.ENGLISH:
                vector = english
            elif config.vector_query is VectorQuery.BOTH:
                extra_vector = english
    if extra_vector is not None and connection is None:
        return _search_two_vectors(
            viewer, database, setup, vector, extra_vector, text_query, scope, filters
        )
    with _reading(database, connection) as reading:
        snapshot = find_latest_published_snapshot(SystemViewer(), reading)
        current_snapshot_id = None if snapshot is None else snapshot.id
        if extra_vector is None:
            matches = search_papers(
                viewer,
                reading,
                model_id=setup.embedding.model_id,
                vector=vector,
                text_query=text_query,
                scope=scope,
                filters=filters,
                current_snapshot_id=current_snapshot_id,
                leg_limit=config.leg_limit,
                rrf_k=config.rrf_k,
                max_distance=config.vector_max_distance,
                vector_weight=config.vector_weight,
                text_weight=config.text_weight,
                text_match=config.text_match,
            )
        else:
            matches = search_papers(
                viewer,
                reading,
                model_id=setup.embedding.model_id,
                vector=vector,
                text_query=text_query,
                scope=scope,
                filters=filters,
                current_snapshot_id=current_snapshot_id,
                leg_limit=config.leg_limit,
                rrf_k=config.rrf_k,
                max_distance=config.vector_max_distance,
                vector_weight=config.vector_weight,
                text_weight=config.text_weight,
                text_match=config.text_match,
                extra_vector=extra_vector,
            )
    return matches, snapshot


class _TwoVectorQueryCanceledError(Exception):
    """`both` 兩個向量的那一句檢索 SQL（`search_papers`）被取消（57014）。在交易裡丟出，讓交易照
    一般的例外退回、連線還回連線池；`_search_two_vectors` 在交易外面接住再重查。原本的資料庫例外是
    `__cause__`。"""


def _search_two_vectors(
    viewer: Viewer,
    database: Database,
    setup: RetrievalSetup,
    vector: Sequence[float],
    extra_vector: Sequence[float],
    text_query: str,
    scope: RetrievalScope,
    filters: PaperListFilters,
) -> tuple[list[FusedMatch], Snapshot | None]:
    """`vector_query=both`、自己開交易（API）的搜尋：兩個向量的 SQL 比原本重，**那一句**遇到查詢逾時
    （`statement_timeout`，`Database.is_query_canceled`）就在**新的交易**裡改用原文的向量重查一次
    （全文腿照樣用英文，＝`vector_query=original` 的結果），記 warning（結果代碼與錯誤類別，
    不記查詢字；Codex 複查 H2'）。

    只接那一句（Codex 複查二 R1）：開交易、讀已發佈快照時的 57014 照舊往外丟，其他錯誤也照丟。
    重查在第一個交易完整結束（退回、連線還回連線池）之後才開始。快照與排名出自同一個交易（重查時
    兩個都重讀），可見範圍、範圍、篩選和第一次一樣。重查的參數和沒給 `extra_vector` 時逐欄一樣。

    評估（呼叫端給了交易）不走這裡：那個交易被取消後不能再用，而且量測不該默默換成另一種查法。"""
    try:
        return _fused_search(
            viewer, database, setup, vector, text_query, scope, filters, extra_vector=extra_vector
        )
    except _TwoVectorQueryCanceledError as canceled:
        # 例外訊息可能含連線資訊或 SQL，只記類別名稱。
        log.warning(
            "檢索：兩個向量的查詢逾時，改用原文的向量重查",
            outcome=ErrorCode.QUERY_TRANSLATE_BOTH_QUERY_TIMEOUT.value,
            error_type=type(canceled.__cause__).__name__,
        )
    return _fused_search(viewer, database, setup, vector, text_query, scope, filters)


def _fused_search(
    viewer: Viewer,
    database: Database,
    setup: RetrievalSetup,
    vector: Sequence[float],
    text_query: str,
    scope: RetrievalScope,
    filters: PaperListFilters,
    *,
    extra_vector: Sequence[float] | None = None,
) -> tuple[list[FusedMatch], Snapshot | None]:
    """自己開一個唯讀交易：讀目前已發佈的快照、跑兩條腿＋RRF。`extra_vector` 是 None 時不傳這個參數
    （和原本的呼叫逐欄一樣）。有 `extra_vector` 時，只有檢索那一句丟的查詢取消（57014）換成
    `_TwoVectorQueryCanceledError`（交易照樣退回）；其他錯誤、讀快照時的錯誤原樣往外丟。"""
    config = setup.retrieval
    search = (
        search_papers if extra_vector is None else partial(search_papers, extra_vector=extra_vector)
    )
    with _reading(database, None) as reading:
        snapshot = find_latest_published_snapshot(SystemViewer(), reading)
        try:
            matches = search(
                viewer,
                reading,
                model_id=setup.embedding.model_id,
                vector=vector,
                text_query=text_query,
                scope=scope,
                filters=filters,
                current_snapshot_id=None if snapshot is None else snapshot.id,
                leg_limit=config.leg_limit,
                rrf_k=config.rrf_k,
                max_distance=config.vector_max_distance,
                vector_weight=config.vector_weight,
                text_weight=config.text_weight,
                text_match=config.text_match,
            )
        except Exception as exc:
            if extra_vector is None or not Database.is_query_canceled(exc):
                raise
            raise _TwoVectorQueryCanceledError() from exc
    return matches, snapshot


def _translated(
    viewer: Viewer, database: Database, setup: RetrievalSetup, text: str, reuse: _Reuse
) -> tuple[Sequence[float], QueryTranslation, Sequence[float] | None]:
    """翻譯打開、查詢要翻時：回（原文的向量, 翻譯, 英文翻譯的向量或 None）。

    API：翻譯和原文轉向量同時跑；翻譯成功而且向量腿要英文時再轉英文的向量，轉不成就是 None（退回
    原文的向量）。評估：全部用重用的（核對封條與內容），不呼叫任何 provider。"""
    config = setup.retrieval
    wants_english = uses_english_vector(config)
    if reuse.query_vector is not None:
        vector: Sequence[float] = _check_vector(
            setup, reuse.query_vector, text, name="query_vector"
        )
        if reuse.translation is None:
            raise ValueError("翻譯打開時重用查詢向量要同時給 translation（交易裡不呼叫模型）")
        translation = check_translation(reuse.translation, text)
        if translation.text is None or not wants_english:
            if reuse.english_vector is not None:
                raise ValueError("翻譯失敗或向量腿不用英文時不能給 english_vector")
            return vector, translation, None
        if reuse.english_vector is None:
            raise ValueError("翻譯成功而且向量腿要英文時要給 english_vector")
        english = _check_vector(
            setup, reuse.english_vector, translation.text, name="english_vector"
        )
        return vector, translation, english
    vector, translation = translate_alongside(
        database,
        setup.translation,
        config,
        text,
        lambda: _embed_cleaned_query(viewer, database, setup, text),
    )
    if translation.text is None or not wants_english:
        return vector, translation, None
    try:
        return vector, translation, _embed_cleaned_query(viewer, database, setup, translation.text)
    except Exception as exc:
        # 英文向量是多出來的：任何一種失敗（額度、連不上、等額度鎖或寫帳的資料庫錯誤等）都退回原文
        # 的向量，不讓搜尋出錯（Codex 審查 H2）。例外訊息可能含連線資訊，只記類別名稱。
        log.warning(
            "檢索：英文翻譯沒能轉成向量，向量腿用原文的向量",
            outcome=ErrorCode.QUERY_TRANSLATE_ENGLISH_VECTOR_UNAVAILABLE.value,
            error_type=type(exc).__name__,
        )
        return vector, translation, None


def _similar(
    viewer: Viewer,
    database: Database,
    setup: RetrievalSetup,
    paper_id: uuid.UUID,
    scope: RetrievalScope,
    filters: PaperListFilters,
    connection: DbConnection | None,
) -> tuple[list[FusedMatch], Snapshot | None]:
    config = setup.retrieval
    model_id = setup.embedding.model_id
    with _reading(database, connection) as reading:
        anchor = find_visible_paper_embedding(viewer, reading, paper_id, model_id=model_id)
        if anchor is None:
            raise RetrievalAnchorNotFoundError()
        log.info("檢索：找相似論文", scope=scope.value, has_vector=anchor.embedding is not None)
        snapshot = find_latest_published_snapshot(SystemViewer(), reading)
        if anchor.embedding is None:
            return [], snapshot
        matches = search_papers(
            viewer,
            reading,
            model_id=model_id,
            vector=anchor.embedding.vector,
            text_query=None,
            scope=scope,
            filters=filters,
            current_snapshot_id=None if snapshot is None else snapshot.id,
            leg_limit=config.leg_limit,
            rrf_k=config.rrf_k,
            max_distance=config.vector_max_distance,
            exclude_paper_id=paper_id,
        )
    return matches, snapshot
