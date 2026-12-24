"""worker 登記的工作。每個工作只呼叫一個 services 函式；參數只有 `*_id: UUID`（登記時檢查）。

新增工作：在 `radar/domain/jobs.py` 的 `JOBS` 加一列，再在這裡登記同名的工作
（架構測試檢查兩邊一致）。
"""

import uuid
from collections.abc import Iterator
from contextlib import ExitStack, contextmanager
from datetime import UTC, datetime, timedelta
from functools import partial
from pathlib import Path

import procrastinate

from radar.adapters.jobs import is_final_attempt, register_job
from radar.config import (
    ConfigError,
    env_name,
    load_budget_config,
    load_context_values,
    load_crossref_config,
    load_domain_config,
    load_embedding_config,
    load_llm_batch_config,
    load_models_config,
    load_taxonomy,
    load_trend_config,
    load_uploads_config,
    load_zh_summary_rules,
)
from radar.domain.ai_outputs import CallMode
from radar.domain.backup import BackupError, BackupMode
from radar.domain.contracts import build_trend_params
from radar.domain.demo_export import DemoExportFailure
from radar.domain.jobs import (
    BACKUP_DATABASE,
    EMBED_PAPERS,
    IDENTIFY_UPLOAD,
    MATCH_UPLOAD,
    PLAN_LLM_BATCHES,
    POLL_BATCHES,
    PROCESS_IMPORTED_PAPER,
    PURGE_TMP,
    RUN_DEMO_EXPORT,
    RUN_WEEKLY_UPDATE,
    SUBMIT_LLM_BATCH,
    SWEEP,
    WEEKLY_DEMO_EXPORT,
    WEEKLY_UPDATE,
)
from radar.domain.scope import ScopeSettings
from radar.domain.settings import Settings
from radar.domain.sweep import SWEEP_REGISTRY
from radar.domain.viewer import SystemViewer
from radar.entrypoints.bootstrap import (
    LazyObjectStore,
    WorkerParts,
    build_backup_tools,
    build_crossref_source,
    build_demo_site_store,
    build_embedding_provider,
    build_gateway_config,
    build_llm_provider,
    build_object_store,
    build_paper_source,
    build_pdf_head_reader,
    code_version,
)
from radar.ports import LlmProvider
from radar.services.backup import run_backup
from radar.services.demo_export import DemoExportSetup, fail_demo_export, run_demo_export
from radar.services.demo_schedule import report_demo_export, weekly_demo_export
from radar.services.doi_lookup import lookup_paper_by_doi
from radar.services.embeddings import embed_papers
from radar.services.imported_paper_ai import (
    ImportedPaperAiSetup,
    ImportedPaperRetryError,
    process_imported_paper,
)
from radar.services.llm_batches import (
    LlmBatchSetup,
    plan_llm_batches,
    poll_llm_batches,
    submit_llm_batch,
)
from radar.services.llm_gateway import expire_stale_runs
from radar.services.scheduled import run_checked_scheduled_job, run_scheduled_job
from radar.services.sweep import sweep
from radar.services.upload_purge import PurgeSetup, purge_uploads
from radar.services.uploads import (
    IdentifySetup,
    LookupDoi,
    MatchSetup,
    UploadTmpNotDiscardedError,
    identify_and_queue_match,
    match_upload,
)
from radar.services.weekly_update import (
    WeeklyFetchSetup,
    advance_weekly_update,
    weekly_update,
)


class EmbeddingJobFailedError(Exception):
    """向量化這次有一批失敗或有論文標成失敗（原因代碼已記在 `derivation_run` 與日誌）。
    讓工作層記成失敗（不重試）。"""

    def __init__(self, reason: str) -> None:
        self.reason = reason
        super().__init__(f"向量化失敗（{reason}）")


class DemoExportJobError(Exception):
    """示範站匯出工作失敗。訊息只有原本的錯誤類別（細節由 service 記在日誌、原因代碼記在
    `demo_export`）；不串原例外，理由同 `AdapterSetupError`。"""

    def __init__(self, error_type: str) -> None:
        self.error_type = error_type
        super().__init__(f"示範站匯出失敗（{error_type}）")


class BackupJobError(Exception):
    """每晚備份失敗（`BackupError`、`ConfigError` 以外的錯誤）。訊息只有原本的錯誤類別：資料庫或
    物件儲存的錯誤訊息可能帶主機、帳號或端點網址；不串原例外，理由同 `AdapterSetupError`。"""

    def __init__(self, error_type: str) -> None:
        self.error_type = error_type
        super().__init__(f"每晚備份失敗（{error_type}）")


class ImportedPaperJobError(Exception):
    """上傳的新論文 AI 工作（`process_imported_paper`）遇到非預期的例外。訊息只有原本的錯誤類別：
    資料庫例外的 DETAIL 可能帶論文 ID（例如 `Key (paper_id)=(…)`），而 Procrastinate 記失敗時把例外
    和工作參數（上傳項目 ID）印在同一行，就接得起「這次上傳對到哪篇論文」；不串原例外，理由同
    `AdapterSetupError`。照工作層的重試策略重試（Procrastinate 對任何例外都重試）。"""

    def __init__(self, error_type: str) -> None:
        self.error_type = error_type
        super().__init__(f"上傳的新論文 AI 處理失敗（{error_type}）")


class UploadIdentifyJobError(Exception):
    """辨認上傳的 PDF 工作（`identify_upload`）遇到非預期的例外（`UploadTmpNotDiscardedError`、
    `ConfigError` 以外）。訊息只有原本的錯誤類別：資料庫例外的 DETAIL 可能帶整列（例如 check 約束的
    `Failing row contains (…)` 帶上傳者 ID、檔名、DOI、標題），而 Procrastinate 記失敗時把例外和工作
    參數（上傳項目 ID）印在同一行；不串原例外，理由同 `AdapterSetupError`。照工作層的重試策略
    重試。"""

    def __init__(self, error_type: str) -> None:
        self.error_type = error_type
        super().__init__(f"辨認上傳的 PDF 失敗（{error_type}）")


class UploadMatchJobError(Exception):
    """對論文工作（`match_upload`）遇到非預期的例外（`ConfigError` 以外）。訊息只有原本的錯誤類別：
    資料庫例外的 DETAIL 可能帶論文 ID（例如 `Key (paper_id)=(…)`），而 Procrastinate 記失敗時把例外
    和工作參數（上傳項目 ID）印在同一行，就接得起「這次上傳對到哪篇論文」；不串原例外，理由同
    `AdapterSetupError`。照工作層的重試策略重試（Procrastinate 對任何例外都重試）。"""

    def __init__(self, error_type: str) -> None:
        self.error_type = error_type
        super().__init__(f"對論文失敗（{error_type}）")


class UploadPurgeJobError(Exception):
    """定時清理（`purge_tmp`）遇到非預期的例外（`ConfigError` 以外）。訊息只有原本的錯誤類別：
    資料庫例外的 DETAIL 可能帶整列（上傳者 ID、檔名、DOI、標題），物件儲存的錯誤可能帶端點網址；
    不串原例外，理由同 `AdapterSetupError`。不重試（下一次 cron 15 分鐘後接著做）。"""

    def __init__(self, error_type: str) -> None:
        self.error_type = error_type
        super().__init__(f"定時清理失敗（{error_type}）")


class AdapterSetupError(Exception):
    """建 adapter 或讀領域設定失敗（`ConfigError` 以外）。訊息只有原本的錯誤類別。

    原例外的訊息可能帶設定值或網址（例如 botocore 的 `Invalid endpoint: <整個端點網址>`），
    Procrastinate 記失敗時會印出例外與它的 `__cause__`／`__context__`，所以不串原例外。
    """

    def __init__(self, error_type: str) -> None:
        self.error_type = error_type
        super().__init__(f"建立 adapter 失敗（{error_type}）")


def register_tasks(app: procrastinate.App, parts: WorkerParts, settings: Settings) -> None:
    """把全部工作登記到 `app`。不註冊任何 Procrastinate 週期任務（排程只在 `deploy/crontab`）。"""
    retry = {"max_retries": settings.job_max_retries, "retry_wait": settings.job_retry_wait}

    def sweep_job() -> None:
        # 互動 LLM 呼叫超過 RADAR_LLM_RUN_STALE_AFTER 秒還是 running 的，改成 failed（ADR-0030）。
        sweep(
            parts.database,
            SWEEP_REGISTRY,
            parts.enqueue,
            parts.retry_stalled,
            parts.send_heartbeat,
            expire_runs=partial(
                expire_stale_runs,
                SystemViewer(),
                parts.database,
                timedelta(seconds=settings.llm_run_stale_after),
            ),
        )

    def weekly_update_job() -> None:
        # 心跳在 run_weekly_update 發佈快照、commit 之後才送（ADR-0026），這裡不送。
        # 找到的 fetching 已到失敗上限（上次收尾沒做成）時先收尾再建新的一筆（ADR-0028）。
        weekly_update(
            SystemViewer(),
            parts.database,
            parts.enqueue,
            max_failures=settings.weekly_update_max_failures,
        )

    def run_weekly_update_job(weekly_run_id: uuid.UUID) -> None:
        # service 先讀狀態，確認要抓才呼叫 open_setup：已經抓完、不是 fetching 時不讀設定、不建
        # adapter；建不起來（缺金鑰、設定壞掉）時 service 也會更新 updated_at（ADR-0025）。
        # 抓完了才呼叫 load_scope 讀追蹤範圍，接著套用、發佈快照，commit 後送心跳（ADR-0026）。
        # 每失敗一次記一次，累計到上限就標 failed、不再補排（ADR-0028）。
        advance_weekly_update(
            SystemViewer(),
            parts.database,
            open_setup,
            load_scope,
            parts.send_heartbeat,
            weekly_run_id,
            max_failures=settings.weekly_update_max_failures,
            enqueue=parts.enqueue,
        )

    def embed_papers_job() -> None:
        # 每週更新發佈快照後排入（Story 2.8）。執行時才讀 config/embeddings.yaml、建 Workers AI 的
        # adapter：沒有向量化工作時不佔記憶體。到今天的額度比例就停下、正常結束（不算失敗），
        # 下一次排入或 `radar embeddings backfill` 接著做。失敗時工作記成失敗、不重試（見登記處）。
        config = load_embedding_config()
        error_type: str | None = None
        try:
            provider = build_embedding_provider(settings, config)
        except ConfigError:
            raise
        except Exception as exc:
            error_type = type(exc).__name__
        if error_type is not None:
            # 在 except 外面丟，不串原例外（見 AdapterSetupError）。
            raise AdapterSetupError(error_type)
        with provider:
            result = embed_papers(
                SystemViewer(),
                parts.database,
                provider,
                config,
                settings.cloud_policy,
                code_version=code_version(),
                clock=lambda: datetime.now(UTC),
            )
        if result.has_failures:
            # 單篇被拒時其他論文照做、停下的原因可能是 completed，仍記成失敗（ADR-0040）。
            reason = "" if result.failure_reason is None else result.failure_reason.value
            raise EmbeddingJobFailedError(reason)

    def load_batch_setup() -> LlmBatchSetup:
        # 執行時才讀 AI 設定（AD-18；啟動時 check_ai_config 已檢查過一次）：改設定不用重開 worker。
        return LlmBatchSetup(
            gateway=build_gateway_config(settings, load_models_config(), call_mode=CallMode.BATCH),
            budget=load_budget_config(),
            batches=load_llm_batch_config(),
            zh_summary_rules=load_zh_summary_rules(),
            taxonomy=load_taxonomy(),
            context_values=load_context_values(),
        )

    def plan_llm_batches_job(weekly_run_id: uuid.UUID) -> None:
        # 每週更新發佈快照後排入（Story 2.9、ADR-0041）。只排批次、不呼叫供應商（不建 provider）；
        # 每建好一批排入 submit_llm_batch。設定沒開、月初窗口、熔斷都正常結束（不算失敗）。
        plan_llm_batches(
            SystemViewer(),
            parts.database,
            load_batch_setup(),
            weekly_run_id=weekly_run_id,
            clock=lambda: datetime.now(UTC),
            enqueue=parts.enqueue,
        )

    def submit_llm_batch_job(batch_submission_id: uuid.UUID) -> None:
        # 送出一個 queued 的批次（Story 2.9、ADR-0041）。provider 由 service 在確定要送出時才建
        # （open_provider）：過期的 submitting 標 needs_attention、已結束、延後這些只碰資料庫的路
        # 不建，所以缺金鑰時也做得完。真的要送才建：缺金鑰的 ConfigError 原樣丟出，列維持 queued，
        # sweep 1 小時後補排；不確定有沒有建好時丟 BatchSubmitUncertainError。送完關掉 provider。
        setup = load_batch_setup()
        with ExitStack() as stack:

            def open_provider() -> LlmProvider:
                error_type: str | None = None
                try:
                    provider = build_llm_provider(settings)
                except ConfigError:
                    raise
                except Exception as exc:
                    error_type = type(exc).__name__
                if error_type is not None:
                    # 在 except 外面丟，不串原例外（見 AdapterSetupError）。
                    raise AdapterSetupError(error_type)
                return stack.enter_context(provider)

            submit_llm_batch(
                SystemViewer(),
                parts.database,
                open_provider,
                setup,
                batch_submission_id,
                clock=lambda: datetime.now(UTC),
            )

    def open_llm_provider(stack: ExitStack) -> LlmProvider:
        """建 Anthropic 的 provider 並交給 `stack` 關。`ConfigError`（缺金鑰；訊息只列變數名稱）
        原樣往上丟；其他錯誤換成 `AdapterSetupError`（不串原例外）。"""
        error_type: str | None = None
        try:
            provider = build_llm_provider(settings)
        except ConfigError:
            raise
        except Exception as exc:
            error_type = type(exc).__name__
        if error_type is not None:
            raise AdapterSetupError(error_type)
        return stack.enter_context(provider)

    def poll_batches_job() -> None:
        # cron 每 15 分鐘排入（Story 2.11、ADR-0043）。查 submitted／ended 的批次、匯入已結束的；
        # provider 只在有要查的批次時才建（open_provider），沒有批次時缺金鑰也做得完。沒有錯誤、
        # 沒有 needs_attention，且全庫沒有待接續的論文，才送 poll-batches 心跳（不健康時 service
        # 已記錯誤日誌）。不做工作層的重試：供應商的暫時性錯誤 adapter 已重試過，下一次 cron
        # 會接著做（匯入是冪等的）。
        setup = load_batch_setup()
        with ExitStack() as stack:
            run_checked_scheduled_job(
                POLL_BATCHES.check,
                partial(
                    poll_llm_batches,
                    SystemViewer(),
                    parts.database,
                    partial(open_llm_provider, stack),
                    setup,
                    clock=lambda: datetime.now(UTC),
                ),
                lambda result: result.healthy,
                parts.send_heartbeat,
            )

    def backup_database_job() -> None:
        # 每晚備份（ADR-0073）：cron 每天台北 02:00 排入。做的就是 `radar backup` 的預設模式（含成員
        # 資料、不是 --shared-only），用應用程式角色（DATABASE_URL，ADR-0051 決定 1）；pg_dump → age
        # → 物件儲存的 backup/ 全程串流，不把備份放進記憶體或暫存檔。上傳完成才送 backup 心跳；任何
        # 失敗都不送（Kevin 因此收到「該報到沒報到」），也不重試（見登記處）。
        recipient = settings.backup_age_recipient
        if recipient is None:
            raise ConfigError(
                [
                    f"沒有設定 {env_name('backup_age_recipient')}（age 公鑰），沒有備份；"
                    "不會改成不加密的備份"
                ]
            )
        error_type: str | None = None
        try:
            store = build_object_store(settings)
            pg_dump_version, start_dump = build_backup_tools(settings)
        except ConfigError:
            raise
        except Exception as exc:
            error_type = type(exc).__name__
        if error_type is not None:
            # 在 except 外面丟，不串原例外（見 AdapterSetupError）。
            raise AdapterSetupError(error_type)
        try:
            run_scheduled_job(
                BACKUP_DATABASE.check,
                partial(
                    run_backup,
                    parts.database,
                    store,
                    mode=BackupMode.FULL,
                    recipient=recipient,
                    pg_dump_version=pg_dump_version,
                    start_dump=start_dump,
                    now=lambda: datetime.now(UTC),
                ),
                parts.send_heartbeat,
            )
        except BackupError, ConfigError:
            # 訊息是給 Kevin 看的固定句子（工具的輸出已去掉連線資訊），原樣往上丟。
            raise
        except Exception as exc:
            error_type = type(exc).__name__
        if error_type is not None:
            raise BackupJobError(error_type)

    def load_demo_export_setup() -> DemoExportSetup:
        # 執行時才讀設定檔：改排除清單或期刊不用重開 worker。
        domain_config = load_domain_config()
        return DemoExportSetup(
            models=load_models_config(),
            taxonomy=load_taxonomy(),
            context_values=load_context_values(),
            journals=domain_config.journals,
            exclusions=domain_config.demo_publishers.exclusions(),
            params=build_trend_params(load_trend_config(), domain_config.journals),
            publish=settings.demo_publish,
            keep=settings.demo_export_keep,
        )

    def weekly_demo_export_job() -> None:
        # 每週自動發佈示範站（ADR-0086）。設定不齊（沒設資料夾、開關開著卻沒設好儲存空間、設定檔讀
        # 不了）在連資料庫之前就丟 ConfigError：沒有新增匯出紀錄、不送心跳。其他例外只記類別名稱，
        # 理由同下面的 run_demo_export_job。
        if settings.demo_export_dir is None:
            raise ConfigError([f"缺少環境變數 {env_name('demo_export_dir')}"])
        site = build_demo_site_store(settings) if settings.demo_publish else None
        setup = load_demo_export_setup()
        error_type: str | None = None
        try:
            weekly_demo_export(
                SystemViewer(),
                parts.database,
                setup,
                Path(settings.demo_export_dir),
                clock=lambda: datetime.now(UTC),
                send_heartbeat=parts.send_heartbeat,
                site=site,
            )
        except Exception as exc:
            error_type = type(exc).__name__
        if error_type is not None:
            # 在 except 外面丟：Procrastinate 記失敗時會印 __context__。
            raise DemoExportJobError(error_type)

    def run_demo_export_job(demo_export_id: uuid.UUID) -> None:
        # 示範站匯出（Story 3.7、ADR-0061）：寫 RADAR_DEMO_EXPORT_DIR/preview/，RADAR_DEMO_PUBLISH
        # 開著時再傳到公開站。只有 sweep 補排停在 queued／running 的那一筆；這次做完也送心跳。
        # 開關開著、示範站的儲存空間卻沒設好時丟 ConfigError，**那一筆的狀態不改**：它可能本機已經
        # 換好、只差傳完，記成失敗就沒有人接著傳了；設定補好後下一次 sweep 接手。
        # 沒設資料夾時 service 把那一筆記成 failed（移出起始狀態，sweep 不再補排）。執行時才讀設定
        # 檔；讀失敗時也把那一筆記成 failed（config_error），不然 sweep 會一直補排；ConfigError 原樣
        # 往上丟（和其他工作一樣；訊息照設計只有環境變數或設定檔的名稱與原因，不含設定值）。進了
        # 匯出服務之後的例外只記類別名稱，不串原例外：訊息可能帶主機、帳號或被擋的內容。
        site = build_demo_site_store(settings) if settings.demo_publish else None
        try:
            setup = load_demo_export_setup()
        except ConfigError:
            fail_demo_export(
                SystemViewer(), parts.database, demo_export_id, DemoExportFailure.CONFIG_ERROR
            )
            raise
        error_type: str | None = None
        try:
            report_demo_export(
                partial(
                    run_demo_export,
                    SystemViewer(),
                    parts.database,
                    setup,
                    demo_export_id,
                    None if settings.demo_export_dir is None else Path(settings.demo_export_dir),
                    clock=lambda: datetime.now(UTC),
                    site=site,
                ),
                parts.send_heartbeat,
            )
        except Exception as exc:
            error_type = type(exc).__name__
        if error_type is not None:
            # 在 except 外面丟：Procrastinate 記失敗時會印 __context__。
            raise DemoExportJobError(error_type)

    def load_scope() -> ScopeSettings:
        # 執行時才讀 config/journals.yaml：抓完後才改設定也照新的追蹤範圍算 in_scope。
        # 一起帶 config/demo_publishers.yaml 的排除清單，寫入時算 demo_eligible（ADR-0052）。
        return load_domain_config().scope_settings()

    def enter_setup(stack: ExitStack) -> WeeklyFetchSetup:
        # 執行時才讀領域設定、建 OpenAlex 與物件儲存的 adapter：改 config/journals.yaml 不用重開
        # worker，沒有抓取工作時也不佔記憶體。
        domain_config = load_domain_config()
        store = build_object_store(settings)
        source = stack.enter_context(build_paper_source(settings, domain_config.openalex))
        return WeeklyFetchSetup(
            source=source,
            store=store,
            journals=domain_config.journals,
            exclusion_rules=domain_config.exclusion_rules,
            quota=domain_config.openalex.quota,
        )

    @contextmanager
    def open_setup() -> Iterator[WeeklyFetchSetup]:
        """`ConfigError`（訊息只列變數名稱與檔名）原樣往上丟；其他錯誤換成 `AdapterSetupError`。"""
        with ExitStack() as stack:
            setup: WeeklyFetchSetup | None = None
            error_type = ""
            try:
                setup = enter_setup(stack)
            except ConfigError:
                raise
            except Exception as exc:
                error_type = type(exc).__name__
            if setup is None:
                # 在 except 外面丟：`from None` 仍會留下 __context__，Procrastinate 照樣會印。
                raise AdapterSetupError(error_type)
            # 抓取時的錯誤不經過上面的轉換：由 service 處理、原樣往上丟。
            yield setup

    # 辨認上傳的 PDF 共用一個物件儲存：第一次辨認才建（worker 啟動時不連物件儲存、不載入 boto3），
    # 之後每一份都用同一個（不每份重建連線池）。
    upload_store = LazyObjectStore(settings)

    def identify_upload_job(upload_item_id: uuid.UUID) -> None:
        # 辨認上傳的 PDF（Story 6.2、6.3、ADR-0078）：api 收好一份之後排入、停在 received 太久的由
        # sweep 補排。上限每次從 config/uploads.yaml 讀（啟動時已驗證過一次）。
        error_type: str | None = None
        try:
            config = load_uploads_config()
            store = upload_store()
            read_head = build_pdf_head_reader(config)
        except ConfigError:
            raise
        except Exception as exc:
            error_type = type(exc).__name__
        if error_type is not None:
            # 在 except 外面丟，不串原例外（見 AdapterSetupError）。
            raise AdapterSetupError(error_type)
        # 非預期的例外換成只帶錯誤類別的 `UploadIdentifyJobError` 再丟（工作層照樣重試）：資料庫例外
        # 的 DETAIL 可能帶整列（`Failing row contains (…)`：上傳者 ID、檔名、DOI、標題），
        # Procrastinate 又把例外和工作參數（上傳項目 ID）記在同一行。
        try:
            # 讀完（或 sweep 補排時發現已經讀過）接著排 `match_upload`（Story 6.4）。
            identify_and_queue_match(
                SystemViewer(),
                parts.database,
                IdentifySetup(
                    config=config,
                    object_store=store,
                    read_head=read_head,
                    prefix=settings.object_store_prefix,
                ),
                parts.enqueue,
                upload_item_id,
            )
        except UploadTmpNotDiscardedError, ConfigError:
            # 前者是刻意交給工作層重試的（訊息只有上傳項目 ID，就是工作參數）；後者只列變數名稱與
            # 檔名。
            raise
        except Exception as exc:
            error_type = type(exc).__name__
        if error_type is not None:
            # 在 except 外面丟，不串原例外（見 AdapterSetupError）。
            raise UploadIdentifyJobError(error_type)

    def purge_tmp_job() -> None:
        # 定時清理上傳的 PDF（Story 6.6、ADR-0013「2026-12-19 補」）：cron 每 15 分鐘排入。
        # 清暫存區、中止沒完成的分段上傳、保留期到了的標成 expired、補刪 pdf/ 沒人要的。
        # 沒有物件刪不掉、pdf/ 也沒有多到整輪不清，才送 purge-tmp 心跳（不健康時 service 已記
        # 日誌）。設定每次讀。
        error_type: str | None = None
        try:
            config = load_uploads_config()
            store = upload_store()
        except ConfigError:
            raise
        except Exception as exc:
            error_type = type(exc).__name__
        if error_type is not None:
            # 在 except 外面丟，不串原例外（見 AdapterSetupError）。
            raise AdapterSetupError(error_type)
        try:
            purge_uploads(
                SystemViewer(),
                parts.database,
                PurgeSetup(
                    config=config,
                    object_store=store,
                    prefix=settings.object_store_prefix,
                    clock=lambda: datetime.now(UTC),
                ),
                parts.send_heartbeat,
            )
        except ConfigError:
            raise
        except Exception as exc:
            error_type = type(exc).__name__
        if error_type is not None:
            raise UploadPurgeJobError(error_type)

    def match_upload_job(upload_item_id: uuid.UUID) -> None:
        # 對論文（Story 6.4）：讀完的項目由 `identify_upload` 排入、`lookup_deferred` 一小時由 sweep
        # 補排。設定每次讀（改 config/journals.yaml、uploads.yaml 不用重開 worker）。
        error_type: str | None = None
        try:
            config = load_uploads_config()
            domain_config = load_domain_config()
            crossref_config = load_crossref_config()
            store = upload_store()
        except ConfigError:
            raise
        except Exception as exc:
            error_type = type(exc).__name__
        if error_type is not None:
            raise AdapterSetupError(error_type)

        @contextmanager
        def open_lookup() -> Iterator[LookupDoi]:
            # 要查外部時才建兩個 adapter，這個工作用完就關（不做成 worker 常駐的物件：adapter 會記住
            # 對方用 `Retry-After` 要求的等待時間，常駐時一次很長的要求會一直擋著之後的工作）。
            with ExitStack() as stack:
                openalex = stack.enter_context(build_paper_source(settings, domain_config.openalex))
                crossref = stack.enter_context(build_crossref_source(crossref_config))
                yield partial(
                    lookup_paper_by_doi,
                    SystemViewer(),
                    parts.database,
                    store,
                    openalex=openalex.lookup_doi,
                    crossref=crossref.lookup_doi,
                    quota=domain_config.openalex.quota,
                    journal_issn_ls=frozenset(j.issn_l for j in domain_config.journals.journals),
                )

        # 非預期的例外換成只帶錯誤類別的 `UploadMatchJobError` 再丟（工作層照樣重試；最後一次出錯
        # 時服務自己先把項目移出 `identifying` 才丟，不受這裡影響）：資料庫例外的 DETAIL 可能帶論文
        # ID，Procrastinate 又把例外和工作參數（上傳項目 ID）記在同一行。
        error_type = None
        try:
            match_upload(
                SystemViewer(),
                parts.database,
                MatchSetup(
                    config=config,
                    object_store=store,
                    prefix=settings.object_store_prefix,
                    open_lookup=open_lookup,
                    scope=domain_config.scope_settings(),
                    exclusion_rules=domain_config.exclusion_rules,
                    journal_names=frozenset(j.name for j in domain_config.journals.journals),
                    clock=partial(datetime.now, UTC),
                    # 外部查到、寫進資料庫而對到論文的，交易完成後排 `process_imported_paper`
                    # （Story 6.4c）。
                    enqueue=parts.enqueue,
                ),
                upload_item_id,
                # 只有最後一次重試出錯才把項目移出 `identifying`（還在重試的批次照樣算處理中）。
                final_attempt=is_final_attempt(),
            )
        except ConfigError:
            # 要查外部時才建 OpenAlex adapter（缺金鑰）；訊息只列變數名稱與檔名。
            raise
        except Exception as exc:
            error_type = type(exc).__name__
        if error_type is not None:
            # 在 except 外面丟，不串原例外（見 AdapterSetupError）。
            raise UploadMatchJobError(error_type)

    def process_imported_paper_job(upload_item_id: uuid.UUID) -> None:
        # 上傳的新論文馬上做 AI（Story 6.4c）：`match_upload` 對到外部查到的論文之後排入。AI 設定
        # 每次讀（和 Batch 一樣，改設定不用重開 worker），互動呼叫。provider 在計畫要做的第一項
        # 交給閘門之前才建（手填書目、被排除的、項目不在時不建、不需要金鑰；閘門之後略過或延後時也
        # 已經建了）；建了就在這個工作結束時關掉。
        setup = ImportedPaperAiSetup(
            gateway=build_gateway_config(
                settings, load_models_config(), call_mode=CallMode.INTERACTIVE
            ),
            budget=load_budget_config(),
            zh_summary_rules=load_zh_summary_rules(),
            taxonomy=load_taxonomy(),
            context_values=load_context_values(),
        )
        # 非預期的例外換成只帶錯誤類別的 `ImportedPaperJobError` 再丟（工作層照樣重試）：資料庫
        # 例外的 DETAIL 可能帶論文 ID，Procrastinate 又把例外和工作參數（上傳項目 ID）記在同一行。
        error_type: str | None = None
        try:
            with ExitStack() as stack:
                process_imported_paper(
                    SystemViewer(),
                    parts.database,
                    partial(open_llm_provider, stack),
                    setup,
                    parts.enqueue,
                    upload_item_id,
                    clock=lambda: datetime.now(UTC),
                    # 暫時性失敗：還有重試就丟例外讓工作層重試；最後一次就停下、留給每週規劃。
                    final_attempt=is_final_attempt(),
                )
        except ImportedPaperRetryError, ConfigError:
            # 前者訊息只有工作代碼；後者只列變數名稱與檔名。
            raise
        except Exception as exc:
            error_type = type(exc).__name__
        if error_type is not None:
            # 在 except 外面丟，不串原例外（見 AdapterSetupError）。
            raise ImportedPaperJobError(error_type)

    register_job(app, SWEEP, sweep_job, **retry)
    register_job(app, WEEKLY_UPDATE, weekly_update_job, **retry)
    register_job(app, RUN_WEEKLY_UPDATE, run_weekly_update_job, **retry)
    # 向量化不做工作層的重試：暫時性錯誤 adapter 已經重試過，設定錯（缺 token、401）重跑也一樣；
    # 停下的部分由下一次排入或 `radar embeddings backfill` 接著做（用輸入指紋挑，不會漏）。
    register_job(
        app, EMBED_PAPERS, embed_papers_job, max_retries=0, retry_wait=settings.job_retry_wait
    )
    register_job(app, PLAN_LLM_BATCHES, plan_llm_batches_job, **retry)
    # 送出不做工作層的重試：batch create 沒有冪等鍵，不確定有沒有建好時重送可能付兩次錢
    # （ADR-0041）；429 退回 queued、設定錯留在 queued，都由 sweep 補排。
    register_job(
        app,
        SUBMIT_LLM_BATCH,
        submit_llm_batch_job,
        max_retries=0,
        retry_wait=settings.job_retry_wait,
    )
    # 查結果不做工作層的重試：下一次 cron（15 分鐘後）接著做，匯入是冪等的。
    register_job(
        app, POLL_BATCHES, poll_batches_job, max_retries=0, retry_wait=settings.job_retry_wait
    )
    # 每晚備份不做工作層的重試（ADR-0073）：寧可少一晚，也不要在半夜一直重跑把主機記憶體吃光；
    # worker 在備份途中不在了也一樣（sweep 照 JobSpec.retry_when_stalled 改成 failed、不重排）。
    # 下一晚的 cron 會再排一次；沒送出的心跳會通知 Kevin。
    register_job(
        app,
        BACKUP_DATABASE,
        backup_database_job,
        max_retries=0,
        retry_wait=settings.job_retry_wait,
    )
    # 示範站匯出不做工作層的重試：失敗時那一筆已經記成 failed，再跑一次要重新排一筆（自我檢查沒過
    # 重跑也一樣）。每週的也不重試：等下一週，或由 Kevin 手動排一次
    # （`radar enqueue demo-export`）。
    register_job(
        app,
        WEEKLY_DEMO_EXPORT,
        weekly_demo_export_job,
        max_retries=0,
        retry_wait=settings.job_retry_wait,
    )
    register_job(
        app,
        RUN_DEMO_EXPORT,
        run_demo_export_job,
        max_retries=0,
        retry_wait=settings.job_retry_wait,
    )
    # 辨認上傳的 PDF 照一般的工作層重試（物件儲存或資料庫暫時出錯）：讀不了的 PDF 不會丟例外（項目
    # 已改成 failed），重跑不會重讀；已經讀過的項目重跑只收尾（ADR-0078）。
    register_job(app, IDENTIFY_UPLOAD, identify_upload_job, **retry)
    # 對論文照一般的工作層重試：還在重試的出錯留在 `identifying`（重試接著做）；最後一次也出錯時服務
    # 把項目改成 `lookup_deferred`（一小時後 sweep 補排），滿了放棄外部的時間就收尾成手動處理。
    register_job(app, MATCH_UPLOAD, match_upload_job, **retry)
    # 上傳的新論文的 AI 照一般的工作層重試（`job_max_retries` 次，第 n 次前等 n × `job_retry_wait`
    # 秒）：暫時性失敗、資料庫出錯時重跑；做好的那幾項被閘門的 `should_run` 略過，不重付。熔斷、
    # 預算用完、重試用完都正常結束，沒做完的由每週更新的 Batch 規劃補。
    register_job(app, PROCESS_IMPORTED_PAPER, process_imported_paper_job, **retry)
    # 定時清理不做工作層的重試：每一步都可以重做，下一次 cron（15 分鐘後）接著做；失敗不送心跳。
    register_job(app, PURGE_TMP, purge_tmp_job, max_retries=0, retry_wait=settings.job_retry_wait)
