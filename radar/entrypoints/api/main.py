"""api 行程的進入點：單一 uvicorn 行程；收到 SIGTERM 做完手上的請求後以退出碼 0 結束。"""

import signal
from dataclasses import dataclass
from datetime import UTC, datetime
from functools import partial
from pathlib import Path
from types import FrameType

import structlog
import uvicorn
from fastapi import FastAPI

from radar.config import (
    ConfigError,
    database_pool_size,
    env_name,
    load_auth_settings,
    load_budget_config,
    load_context_values,
    load_domain_config,
    load_embedding_config,
    load_models_config,
    load_retrieval_config,
    load_settings,
    load_taxonomy,
    load_trend_config,
    load_uploads_config,
)
from radar.domain.auth_settings import AuthSettings
from radar.domain.contracts import build_client_config, build_display_names, build_trend_params
from radar.domain.errors import ErrorCode
from radar.domain.paper_page import journal_key_for
from radar.domain.settings import Settings
from radar.domain.taxonomy import Taxonomy, TaxonomyField
from radar.domain.trend_config import TrendConfig
from radar.entrypoints.api.app import create_app
from radar.entrypoints.api.auth import AuthRoutes, build_auth_routes, install_auth_routes
from radar.entrypoints.api.library import (
    LibraryRoutes,
    build_library_routes,
    install_library_routes,
)
from radar.entrypoints.api.paper_list import (
    PaperListRoutes,
    PaperSearchSetup,
    build_paper_list_routes,
    install_paper_list_routes,
)
from radar.entrypoints.api.papers import PaperRoutes, build_paper_routes, install_paper_routes
from radar.entrypoints.api.qa import (
    QaRoutes,
    build_qa_routes,
    install_qa_routes,
    qa_routes_unavailable,
)
from radar.entrypoints.api.uploads import (
    UploadRoutes,
    build_upload_routes,
    install_upload_routes,
    upload_routes_unavailable,
)
from radar.entrypoints.api.web import mount_web
from radar.entrypoints.bootstrap import (
    LazyJobEnqueuer,
    LazyObjectStore,
    MigrationsNotFoundError,
    build_embedding_provider,
    build_fake_login_confirm,
    build_gateway_config,
    build_llm_provider,
    build_query_translation_provider,
    build_readiness_probes,
    object_store_configured,
)
from radar.entrypoints.logging_config import configure_logging
from radar.entrypoints.startup import bench_startup_problems
from radar.services.health import check_readiness
from radar.services.paper_page import PaperPageSetup
from radar.services.qa import QaSetup
from radar.services.qa_history import QaHistorySetup
from radar.services.query_translation import QueryTranslationSetup, shutdown_translation_pool
from radar.services.retrieval import RetrievalSetup
from radar.services.uploads import UploadReceiveSetup

log = structlog.get_logger(__name__)

# 排入辨認工作的佇列連線池最多幾條（Story 6.2、ADR-0078）。
API_QUEUE_CONNECTIONS = 1

# 成員版前端的建置結果：和 migrations/、config/ 一樣固定在工作目錄下（映像的 WORKDIR 是 /app），
# 不另設設定欄位。不存在時 mount_web 記一筆警告，api 照常只提供 API。
WEB_DIST = Path("web/dist")


def install_api_routes(
    app: FastAPI,
    *,
    auth_routes: AuthRoutes,
    paper_routes: PaperRoutes,
    library_routes: LibraryRoutes,
    paper_list_routes: PaperListRoutes,
    qa_routes: QaRoutes | None = None,
    upload_routes: UploadRoutes | None = None,
) -> None:
    """把全部 API 路由裝到 `app` 上：登入路由、論文頁路由（Story 3.6）、文獻庫路由（Story 3.16）、
    找論文清單路由（Story 3.13）、問答路由（Story 5.2）、上傳路由（Story 6.2）。一定要在
    `mount_web` 之前呼叫。

    `qa_routes` 沒給（`openapi.json`、沒組問答的測試）：問答端點照樣在，一律回 `qa_not_configured`
    （端點清單不因為有沒有組問答而不同）。`upload_routes` 沒給：上傳端點照樣在，一律回
    `upload_not_configured`。

    正式組裝（下面的 `main`）與輸出 `openapi.json`（`openapi.py`）都只經這個函式裝路由，所以兩邊的
    端點清單一定相同；換人測試的登記表又和 `openapi.json` 比對，新的端點沒登記就失敗（ADR-0047）。
    之後的 Story 新增 router 時加在這裡，不要在 `main` 另外裝。
    """
    # 經模組層級的名稱呼叫（測試會把 install_auth_routes 換掉，確認 main() 走到組裝這一步）。
    install_auth_routes(app, auth_routes)
    install_paper_routes(app, paper_routes, auth_routes)
    install_library_routes(app, library_routes, auth_routes)
    install_paper_list_routes(app, paper_list_routes, auth_routes)
    install_qa_routes(app, qa_routes or qa_routes_unavailable(), auth_routes)
    install_upload_routes(app, upload_routes or upload_routes_unavailable(), auth_routes)


def _utc_now() -> datetime:
    """session 與論文頁（預算的台北月份）的時鐘。"""
    return datetime.now(UTC)


def main() -> int:
    configure_logging()
    try:
        # 領域設定（config/*.yaml）錯了也不啟動（AD-18）。
        domain_config = load_domain_config()
        settings = load_settings()
        # 論文頁要的設定（Story 3.6）：模型與分類表、情境值清單判定 AI 區塊的「目前這組鍵」，
        # 預算判定 `deferred_budget`，期刊與分類表也給顯示名稱。錯了一樣不啟動。
        taxonomy = load_taxonomy()
        paper_setup = PaperPageSetup(
            models=load_models_config(),
            budget=load_budget_config(),
            taxonomy=taxonomy,
            context_values=load_context_values(),
            journals=domain_config.journals,
        )
        # 登入設定的組合不合法（正式環境開假登入、假登入與 Google 登入同時開、試用環境缺 Access
        # 設定等）也不啟動（ADR-0046）。
        auth_settings = load_auth_settings()
        # 量測環境（RADAR_ENVIRONMENT=bench，Story 6.3、ADR-0079）的三道保護：資料庫名稱、
        # 資料庫是空的、沒有模型與向量服務的金鑰。任何一道沒過就不啟動（名稱不對時不連資料庫）。
        bench_problems = bench_startup_problems(settings, auth_settings.environment)
        if bench_problems:
            raise ConfigError(bench_problems)
        # 計數方塊的 params（Story 3.15、ADR-0062）：分界日、每組幾年、低覆蓋率門檻等。
        trend_config = load_trend_config()
        # 搜尋與找相似論文（Story 4.1 PR B）：檢索的數字、查詢向量的模型、額度與時限。查詢向量
        # 一定要有自己較短的時限（embeddings.yaml 的 query_request），否則搜尋最久要等 8 分鐘。
        retrieval_config = load_retrieval_config()
        embedding_config = load_embedding_config()
        if embedding_config.query_request is None:
            raise ConfigError(["embeddings.yaml：query_request：api 行程要有查詢向量自己的時限"])
        # Cloudflare 金鑰（PR B 審查 M6）：兩個都有 → 搜尋照常；兩個都沒有 → 照常啟動、寫一筆警告，
        # 搜尋回 search_embedding_unavailable、找相似論文照常（本機開發、CI、只看論文的部署都沒有
        # 金鑰）；只有一個 → 設定寫錯，不啟動（訊息只有變數名稱、不含值）。
        key_fields = ("cloudflare_account_id", "cloudflare_api_token")
        missing = [env_name(field) for field in key_fields if getattr(settings, field) is None]
        embedding_provider = None
        if len(missing) == len(key_fields):
            log.warning(
                "沒有 Cloudflare 金鑰，搜尋會回 search_embedding_unavailable",
                service="api",
                missing=missing,
            )
        elif missing:
            raise ConfigError(
                [f"缺少環境變數 {name}（Cloudflare 的兩個金鑰要一起設定）" for name in missing]
            )
        else:
            embedding_provider = build_embedding_provider(settings, embedding_config)
        # 中文查詢翻成英文（epic-4g、ADR-0068）：只有 retrieval.yaml 打開時才建翻譯專用的 provider
        # （才載入 Anthropic SDK）。打開但沒有 Anthropic 金鑰 → 照常啟動、寫一筆警告，搜尋照原文
        # 繼續（比照 Cloudflare 金鑰沒設的做法）。
        translation = None
        translation_provider = None
        if retrieval_config.query_translate:
            if settings.anthropic_api_key is None:
                log.warning(
                    "沒有 Anthropic 金鑰，中文查詢不翻譯、照原文搜尋",
                    service="api",
                    missing=[env_name("anthropic_api_key")],
                )
            else:
                # 閘門設定先組（可能丟 ConfigError），provider 最後建：建了就一定走到下面的收尾。
                gateway = build_gateway_config(settings, paper_setup.models)
                translation_provider = build_query_translation_provider(
                    settings, retrieval_config.query_translate_timeout_seconds
                )
                translation = QueryTranslationSetup(
                    provider=translation_provider,
                    gateway=gateway,
                    budget=paper_setup.budget,
                    clock=_utc_now,
                )
        # 問答（Story 5.2、ADR-0072）：要 Anthropic 金鑰（問答的模型）與 Cloudflare 金鑰（檢索的
        # 查詢向量）。缺一個 → 照常啟動、寫一筆警告，問答端點回明確的錯誤代碼（比照翻譯與搜尋）。
        # 問答的檢索一律不翻譯（`services/qa` 自己關掉），這裡不給翻譯的設定。
        qa_setup = None
        qa_provider = None
        qa_unavailable = ErrorCode.QA_NOT_CONFIGURED
        if settings.anthropic_api_key is None:
            log.warning(
                "沒有 Anthropic 金鑰，問答會回 qa_not_configured",
                service="api",
                missing=[env_name("anthropic_api_key")],
            )
        elif embedding_provider is None:
            qa_unavailable = ErrorCode.SEARCH_EMBEDDING_UNAVAILABLE
        else:
            qa_gateway = build_gateway_config(settings, paper_setup.models)
            qa_provider = build_llm_provider(settings)
            qa_setup = QaSetup(
                retrieval=RetrievalSetup(
                    embedding=embedding_config,
                    retrieval=retrieval_config,
                    cloud_policy=settings.cloud_policy,
                    provider=embedding_provider,
                    clock=_utc_now,
                ),
                provider=qa_provider,
                gateway=qa_gateway,
                budget=paper_setup.budget,
                clock=_utc_now,
                topic_keys=frozenset(item.key for item in taxonomy.items(TaxonomyField.TOPIC)),
            )
    except ConfigError as exc:
        log.error("設定錯誤，無法啟動", service="api", problems=exc.problems)
        return 1

    search_setup = PaperSearchSetup(
        embedding=embedding_config,
        retrieval=retrieval_config,
        cloud_policy=settings.cloud_policy,
        provider=embedding_provider,
        clock=_utc_now,
        translation=translation,
    )
    try:
        return _serve(
            settings,
            auth_settings,
            paper_setup,
            taxonomy,
            trend_config,
            search_setup,
            _QaAssembly(
                qa_setup,
                qa_unavailable,
                settings.qa_max_concurrent_streams,
                # 問答紀錄與每日題數（Story 5.3、ADR-0076）：沒有問答的金鑰也照樣組（紀錄端點與
                # `/me/status` 只要資料庫）；上限是 retrieval.yaml 的 qa_daily_question_limit。
                history=QaHistorySetup(
                    daily_limit=retrieval_config.qa_daily_question_limit,
                    budget=paper_setup.budget,
                    clock=_utc_now,
                ),
            ),
        )
    finally:
        # 收工（正常關機或啟動失敗）：關翻譯的執行緒池（還沒開始的取消、正在呼叫或記帳的做完），
        # 再關翻譯專用的 provider（Codex 審查 M4）。翻譯關著時兩件都是空動作。問答的 provider
        # 最後關（uvicorn 已經等手上的串流做完或取消）。
        shutdown_translation_pool()
        if translation_provider is not None:
            translation_provider.close()
        if qa_provider is not None:
            qa_provider.close()


@dataclass(frozen=True)
class _QaAssembly:
    """`main` 組好的問答設定：`setup` 是 None 時問答端點一律回 `unavailable`；`max_streams` 是同時
    串流的上限（`RADAR_QA_MAX_CONCURRENT_STREAMS`）；`history` 是問答紀錄與每日題數的設定（Story
    5.3；None 時紀錄端點與 `/me/status` 回 503）。"""

    setup: QaSetup | None
    unavailable: ErrorCode
    max_streams: int
    history: QaHistorySetup | None = None


def _serve(
    settings: Settings,
    auth_settings: AuthSettings,
    paper_setup: PaperPageSetup,
    taxonomy: Taxonomy,
    trend_config: TrendConfig,
    search_setup: PaperSearchSetup,
    qa: _QaAssembly,
) -> int:
    """組好路由、起 uvicorn，回退出碼（`main` 收工時關翻譯的執行緒池與 provider；這裡收工時關
    上傳排入工作用的佇列連線池）。"""
    try:
        # 上傳（Story 6.2、ADR-0078）：上限（config/uploads.yaml）錯了不啟動。物件儲存的設定一個都
        # 沒有 → 照常啟動、寫一筆警告，上傳端點回 upload_not_configured；只設了一部分 → 不啟動。
        # 物件儲存與佇列的連線都等第一次收檔才建（LazyObjectStore、LazyJobEnqueuer）。
        uploads_config = load_uploads_config()
        uploads_ready = object_store_configured(settings)
    except ConfigError as exc:
        log.error("設定錯誤，無法啟動", service="api", problems=exc.problems)
        return 1
    if not uploads_ready:
        log.warning("沒有物件儲存的設定，上傳會回 upload_not_configured", service="api")
    try:
        probes = build_readiness_probes(settings, pool_size=database_pool_size(settings, "api"))
    except MigrationsNotFoundError:
        # /readyz 要拿資料庫的版本和程式帶的遷移檔比對；找不到就無法判斷，不啟動。
        log.error("找不到遷移檔（工作目錄下的 migrations/），無法啟動", service="api")
        return 1
    # 排入辨認工作的佇列連線池：最多 1 條，第一次收檔才開（ADR-0078：在 api 的連線數預算 8 條之外
    # 多 1 條，總數仍在託管 PostgreSQL 的 35 條裡）。
    enqueuer = LazyJobEnqueuer(settings, max_connections=API_QUEUE_CONNECTIONS)
    upload_setup = None
    if uploads_ready:
        upload_setup = UploadReceiveSetup(
            config=uploads_config,
            object_store=LazyObjectStore(settings),
            enqueue=enqueuer,
            prefix=settings.object_store_prefix,
            # 「是這一篇」重算候選時，標題等於追蹤期刊名的不比對（和 worker 的 MatchSetup 同值）。
            journal_names=frozenset(journal.name for journal in paper_setup.journals.journals),
        )
    app = create_app(readiness_check=partial(check_readiness, probes.ping, probes.schema_state))
    # 全部 API 路由只經 install_api_routes 裝（openapi.json 也用它，端點清單一致）；登入、論文頁、
    # 文獻庫與找論文清單路由用就緒檢查的同一個連線池。一定要在 mount_web 之前裝（install_*_routes
    # 會檢查）。
    install_api_routes(
        app,
        auth_routes=build_auth_routes(
            probes.database, auth_settings, build_fake_login_confirm(auth_settings), _utc_now
        ),
        paper_routes=build_paper_routes(
            probes.database,
            paper_setup,
            build_display_names(paper_setup.journals, taxonomy),
            build_client_config(upload_status_poll_seconds=uploads_config.status_poll_seconds),
            _utc_now,
        ),
        library_routes=build_library_routes(probes.database, paper_setup.journals),
        paper_list_routes=build_paper_list_routes(
            probes.database,
            paper_setup.journals,
            taxonomy,
            build_trend_params(trend_config, paper_setup.journals),
            search_setup,
        ),
        qa_routes=build_qa_routes(
            probes.database,
            qa.setup,
            max_streams=qa.max_streams,
            unavailable=qa.unavailable,
            history=qa.history,
        ),
        upload_routes=build_upload_routes(
            probes.database,
            upload_setup,
            journal_key=partial(journal_key_for, paper_setup.journals),
        ),
    )
    # 頁面殼另外掛、不經 create_app 的 web_dist 參數：關機的整合測試會把 create_app 換成只收
    # readiness_check 的版本、再加自己的路由；分開掛，那些路由才排在「其餘路徑」之前。
    mount_web(app, WEB_DIST)

    server = uvicorn.Server(
        uvicorn.Config(
            app,
            host=settings.api_host,
            port=settings.api_port,
            workers=1,
            log_config=None,
            access_log=False,
            timeout_graceful_shutdown=settings.api_shutdown_graceful_timeout,
        )
    )

    def request_exit(_signum: int, _frame: FrameType | None) -> None:
        """在 uvicorn 接手訊號前收到 SIGTERM，也照樣請 uvicorn 收工。

        uvicorn 關完後會把收到的訊號再丟一次，會落在這裡：此時伺服器已經停了，
        設旗標沒有作用，行程也不會被訊號殺掉（退出碼 143）。
        """
        server.should_exit = True

    # 必須在 uvicorn 啟動前裝好：uvicorn 結束時會還原成這裡的 handler。
    signal.signal(signal.SIGTERM, request_exit)
    signal.signal(signal.SIGINT, request_exit)

    log.info("api 啟動", service="api", port=settings.api_port)
    try:
        server.run()
    except SystemExit:
        # uvicorn 啟動失敗（例如連接埠被占用）時會呼叫 sys.exit。
        log.error("api 沒有成功啟動", service="api")
        return 1
    finally:
        # 收檔排入工作用的佇列連線池（第一次收檔才開）；沒開過是空動作。
        enqueuer.close()
    log.info("正常關機", service="api")
    return 0
