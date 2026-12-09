"""Alembic 的執行環境：`radar migrate` 與 alembic 指令共用（AD-18）。

- `radar migrate`：`radar.repo.migrations.upgrade_to_head` 把開好交易的連線放在
  `config.attributes["connection"]`，這裡直接用它；交易由它負責提交或退回。
- alembic 指令（例如 CI 的 `alembic check`）：從 `radar.config` 讀 `RADAR_MIGRATION_DATABASE_URL`
  （擁有者角色）自己連線；不另外讀環境變數。
- 不支援離線模式（`--sql`）：第一個遷移要連到資料庫檢查功能。
- 每次遷移的交易一開始先檢查角色、再拿遷移鎖，才讀目前版本（ADR-0018 的更新段；03-H1、03-M1）。
"""

from alembic import context
from sqlalchemy import Connection, text

# 把各表的定義登記到 Base.metadata（alembic check 比對用）。
import radar.repo.ai_outputs  # zh_summary、classification、research_model
import radar.repo.api_calls  # api_call
import radar.repo.audit  # audit_event
import radar.repo.deleted_records  # deleted_record
import radar.repo.demo_exports  # demo_export
import radar.repo.embeddings  # embedding_model、embedding
import radar.repo.evaluation  # eval_query、eval_query_relevant、eval_run
import radar.repo.ingest_staging  # ingest_staging
import radar.repo.judgments  # judgment_event
import radar.repo.library  # library_item
import radar.repo.llm_batches  # batch_submission、batch_item
import radar.repo.llm_ledger  # derivation_run、llm_call
import radar.repo.members  # member、allowed_email
import radar.repo.papers  # paper、external_id、paper_abstract、paper_keyword
import radar.repo.qa_history  # qa_log、qa_usage
import radar.repo.raw_fetches  # raw_fetch
import radar.repo.retrieval  # paper_search_document
import radar.repo.sessions  # session
import radar.repo.snapshots  # snapshot
import radar.repo.uploads  # upload_batch、upload_item、pdf_file
import radar.repo.weekly_runs  # noqa: F401  # weekly_run、weekly_run_journal
from radar.domain.database_requirements import OWNER_ROLE, DatabaseRequirementsError
from radar.domain.settings import DEFAULT_MIGRATION_LOCK_TIMEOUT_SECONDS
from radar.repo.migrations import (
    ACQUIRE_MIGRATION_LOCK_SQL,
    LOCK_TIMEOUT_ATTRIBUTE,
    MIGRATION_LOCK_KEY,
    RUNS_AS_OWNER_ROLE_SQL,
    SET_LOCK_TIMEOUT_SQL,
    WRONG_ROLE_PROBLEM,
    include_name,
)
from radar.repo.models import Base

config = context.config
target_metadata = Base.metadata


def run_with_connection(connection: Connection, lock_timeout: int) -> None:
    """全部遷移在同一個交易裡：任何一步失敗就整個退回，連 alembic_version 都不留。

    `compare_server_default=True`：`alembic check` 也比對欄位預設值（Alembic 預設不比）。
    `include_name`：佇列（Procrastinate）的表不比對，它們不在模型裡（ADR-0019）。

    交易開始後、讀目前版本之前（放在 `begin_transaction()` 裡面：alembic 指令自己連線時，
    交易由 Alembic 開；`SET LOCAL` 與交易級的鎖跟著這個交易，commit 或退回時才放）：
    - 等鎖上限（03-H2）：`SET LOCAL lock_timeout`（`lock_timeout` 秒），之後每一句等鎖都受限，
      包含遷移鎖。不改連線字串的 `options`。
    - 角色檢查（03-H1）：不是擁有者角色就丟 `DatabaseRequirementsError`、整個退回；
      資料庫已經升過也一樣擋，所以不能只放在第一個遷移。
    - 遷移鎖（03-M1）：同時跑的另一個遷移拿著時排隊，等它 commit 後才讀版本，不會兩個都從舊版本
      開始做（連線是 READ COMMITTED，拿到鎖之後的查詢看得到它 commit 的版本）。
    """
    context.configure(
        connection=connection,
        target_metadata=target_metadata,
        compare_type=True,
        compare_server_default=True,
        include_name=include_name,
    )
    with context.begin_transaction():
        connection.execute(text(SET_LOCK_TIMEOUT_SQL), {"value": f"{lock_timeout}s"})
        runs_as_owner_role = connection.execute(
            text(f"SELECT {RUNS_AS_OWNER_ROLE_SQL}"), {"owner_role": OWNER_ROLE}
        ).scalar_one()
        if not runs_as_owner_role:
            raise DatabaseRequirementsError([WRONG_ROLE_PROBLEM])
        connection.execute(text(ACQUIRE_MIGRATION_LOCK_SQL), {"key": MIGRATION_LOCK_KEY})
        context.run_migrations()


def run_from_alembic_command() -> None:
    from radar.config import ConfigError, load_migration_settings
    from radar.entrypoints.logging_config import configure_logging
    from radar.repo.migrations import create_migration_engine

    configure_logging()
    try:
        settings = load_migration_settings()
    except ConfigError as exc:
        raise SystemExit(str(exc)) from None
    engine = create_migration_engine(
        settings.migration_database_url.get_secret_value(),
        connect_timeout=settings.database_connect_timeout,
    )
    try:
        with engine.connect() as connection:
            run_with_connection(connection, settings.migration_lock_timeout)
    finally:
        engine.dispose()


if context.is_offline_mode():
    raise SystemExit("不支援離線模式（--sql）：遷移要連到資料庫執行")

shared_connection = config.attributes.get("connection")
if shared_connection is None:
    run_from_alembic_command()
else:
    run_with_connection(
        shared_connection,
        config.attributes.get(LOCK_TIMEOUT_ATTRIBUTE, DEFAULT_MIGRATION_LOCK_TIMEOUT_SECONDS),
    )
