"""Alembic 遷移：找遷移檔、讀遷移狀態、讀資料庫功能、遷移到最新版本（AD-15、AD-18）。

`migrations/env.py` 與 `radar migrate` 共用：`radar migrate` 把開好交易的連線放進
`config.attributes["connection"]` 交給 env.py；alembic 指令則由 env.py 自己連線。

每次遷移（env.py）的交易一開始先做兩件事，再讀目前版本（ADR-0018 的更新段）：
1. 角色檢查（`RUNS_AS_OWNER_ROLE_SQL`）：目前使用者就是擁有者角色、是這個資料庫的擁有者、
   不是超級使用者（03-H1）。
2. 拿遷移鎖（`MIGRATION_LOCK_KEY`）：同時跑的第二個遷移排在後面，不會重做同一版（03-M1）。
交易的第一句先 `SET LOCAL lock_timeout`：等任何鎖超過上限就放棄、整個交易退回（03-H2）。
遷移的連線固定 READ COMMITTED：第二個遷移拿到遷移鎖後，讀得到第一個 commit 的版本。
系統表與函式一律寫 `pg_catalog.`，不受 search_path 影響。
"""

from dataclasses import dataclass
from pathlib import Path
from typing import Final, Self

from alembic import command
from alembic.config import Config
from alembic.runtime.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlalchemy import Connection, Engine, create_engine, text
from sqlalchemy.exc import OperationalError
from sqlalchemy.pool import NullPool

from radar.domain.database_requirements import (
    APP_ROLE,
    OWNER_ROLE,
    DatabaseFeatures,
    MigrationLockTimeoutError,
)
from radar.domain.fingerprints import named_lock_key
from radar.domain.schema import SchemaState, classify_schema
from radar.domain.settings import DEFAULT_MIGRATION_LOCK_TIMEOUT_SECONDS
from radar.repo.db import Database

# 背景工作佇列（Procrastinate）自己的表都以這個前綴開頭。它們由遷移 0002 執行凍結的 SQL 建立，
# 不在 `Base.metadata` 裡，`alembic check` 不比對（AD-18、ADR-0019）。
QUEUE_TABLE_PREFIX = "procrastinate_"

# 遷移鎖（03-M1）：每次遷移的交易一開始拿這把交易級獨佔 advisory lock，拿到才讀目前版本。
# 兩個遷移同時跑時，第二個等第一個 commit 後才讀版本，讀到最新就什麼都不做；交易結束自動放掉。
MIGRATION_LOCK_KEY: Final = named_lock_key("migrations")

ACQUIRE_MIGRATION_LOCK_SQL: Final = "SELECT pg_catalog.pg_advisory_xact_lock(:key)"

# 等鎖上限（03-H2）：交易的第一句，`set_config(…, true)` 就是 `SET LOCAL`（交易結束就失效）。
# 不用連線參數 `options`：那會整段蓋掉連線字串或 PGOPTIONS 原本的 options。
SET_LOCK_TIMEOUT_SQL: Final = "SELECT pg_catalog.set_config('lock_timeout', :value, true)"
# `radar migrate` 把等鎖上限放在 Alembic 設定的這個屬性交給 env.py（alembic 指令則讀設定）。
LOCK_TIMEOUT_ATTRIBUTE: Final = "lock_timeout"

# PostgreSQL 的 lock_not_available：等鎖超過 lock_timeout。
_LOCK_NOT_AVAILABLE = "55P03"


# 「目前使用者就是擁有者角色、是這個資料庫的擁有者、不是超級使用者」（03-H1），參數 `:owner_role`。
# 只看「是不是資料庫擁有者」不夠：資料庫建成歸 radar_app 時，radar_app 也會通過。登入的帳號
# （session_user）也要是擁有者角色：超級使用者登入後 SET ROLE radar_owner 也擋（之後 RESET ROLE
# 就回到超級使用者）。
# env.py 每次遷移一開始用它檢查（不符就丟 `WRONG_ROLE_PROBLEM`）；第一個遷移讀功能時也用同一段。
RUNS_AS_OWNER_ROLE_SQL: Final = (
    "current_user = :owner_role AND session_user = :owner_role"
    " AND EXISTS (SELECT 1 FROM pg_catalog.pg_database d"
    " JOIN pg_catalog.pg_roles r ON r.oid = d.datdba"
    " WHERE d.datname = pg_catalog.current_database() AND r.rolname = current_user"
    " AND NOT r.rolsuper)"
)
WRONG_ROLE_PROBLEM: Final = (
    f"執行遷移的不是擁有者角色 {OWNER_ROLE}（要是這個資料庫的擁有者、不是超級使用者）："
    f"RADAR_MIGRATION_DATABASE_URL 要用 {OWNER_ROLE}，不能用超級使用者或其他帳號"
)


def include_name(name: str | None, type_: str, _parent_names: object) -> bool:
    """`alembic check`（autogenerate）要不要比對這個物件：佇列的表不比對，其他都比對。

    表被排除時，它的欄位、索引、約束也跟著不比對。
    """
    return not (type_ == "table" and name is not None and name.startswith(QUEUE_TABLE_PREFIX))


class MigrationsNotFoundError(Exception):
    """找不到遷移檔的資料夾（裡面要有 `env.py`）。"""


@dataclass(frozen=True)
class MigrationScripts:
    """程式帶的遷移檔：最新版本（heads）與認得的全部版本。"""

    directory: Path
    heads: frozenset[str]
    known: frozenset[str]

    @classmethod
    def load(cls, directory: Path) -> Self:
        """讀 `directory` 裡的遷移檔。

        Raises:
            MigrationsNotFoundError: `directory/env.py` 不存在。
        """
        directory = directory.resolve()
        if not (directory / "env.py").is_file():
            raise MigrationsNotFoundError(f"找不到遷移檔：{directory} 裡沒有 env.py")
        script = ScriptDirectory.from_config(_alembic_config(directory))
        return cls(
            directory=directory,
            heads=frozenset(script.get_heads()),
            known=frozenset(revision.revision for revision in script.walk_revisions()),
        )

    def alembic_config(self) -> Config:
        return _alembic_config(self.directory)


def _alembic_config(directory: Path) -> Config:
    """不讀 alembic.ini（映像裡沒有）；只指定遷移檔的位置。"""
    config = Config()
    config.set_main_option("script_location", str(directory))
    return config


def create_migration_engine(url: str, *, connect_timeout: int) -> Engine:
    """遷移用的 Engine：不留連線（NullPool），只設連線逾時；例外訊息不附查詢參數（同 `Database`）。

    隔離級別固定 READ COMMITTED（03-M1）：伺服器的預設若改成 REPEATABLE READ，等遷移鎖的第二個
    遷移會沿用拿鎖之前的快照、讀到舊版本。等鎖上限由 env.py 在交易一開始 `SET LOCAL`（03-H2）。
    不設 statement_timeout：之後的遷移（例如建索引）可能要跑比較久。
    """
    return create_engine(
        url,
        poolclass=NullPool,
        hide_parameters=True,
        isolation_level="READ COMMITTED",
        connect_args={"connect_timeout": connect_timeout},
    )


def read_schema_state(database: Database, scripts: MigrationScripts) -> SchemaState:
    """資料庫的遷移版本和程式比起來的狀態。只讀，不建 `alembic_version`。"""
    return classify_schema(database.schema_revisions(), heads=scripts.heads, known=scripts.known)


def read_database_features(connection: Connection) -> DatabaseFeatures:
    """讀第一個遷移要檢查的功能（`uuidv7()`、pgvector 版本、`pg_trgm`、應用程式角色、
    執行遷移的是不是資料庫擁有者）。
    """
    row = (
        connection.execute(
            text(
                "SELECT"
                " to_regprocedure('pg_catalog.uuidv7()') IS NOT NULL AS has_uuidv7,"
                " (SELECT extversion FROM pg_extension WHERE extname = 'vector')"
                " AS pgvector_version,"
                " EXISTS (SELECT 1 FROM pg_extension WHERE extname = 'pg_trgm') AS has_pg_trgm,"
                " EXISTS (SELECT 1 FROM pg_roles WHERE rolname = :app_role) AS has_app_role,"
                f" ({RUNS_AS_OWNER_ROLE_SQL}) AS runs_as_database_owner"
            ),
            {"app_role": APP_ROLE, "owner_role": OWNER_ROLE},
        )
        .mappings()
        .one()
    )
    return DatabaseFeatures(
        has_uuidv7=bool(row["has_uuidv7"]),
        pgvector_version=row["pgvector_version"],
        has_pg_trgm=bool(row["has_pg_trgm"]),
        has_app_role=bool(row["has_app_role"]),
        runs_as_database_owner=bool(row["runs_as_database_owner"]),
    )


def upgrade_to_head(
    url: str,
    scripts: MigrationScripts,
    *,
    connect_timeout: int,
    lock_timeout: int = DEFAULT_MIGRATION_LOCK_TIMEOUT_SECONDS,
) -> frozenset[str]:
    """在一個交易裡遷移到最新版本，回傳遷移後的版本。

    任何一步失敗（包含角色檢查、第一個遷移的功能檢查、等鎖超過上限）整個交易退回，
    連 `alembic_version` 都不留。

    Raises:
        DatabaseRequirementsError: 角色不對，或資料庫缺少需要的功能。
        MigrationLockTimeoutError: 等鎖超過 `lock_timeout` 秒。
        SQLAlchemyError: 連不上或執行失敗。
    """
    engine = create_migration_engine(url, connect_timeout=connect_timeout)
    try:
        with engine.begin() as connection:
            config = scripts.alembic_config()
            config.attributes["connection"] = connection
            config.attributes[LOCK_TIMEOUT_ATTRIBUTE] = lock_timeout
            command.upgrade(config, "head")
            return frozenset(MigrationContext.configure(connection).get_current_heads())
    except OperationalError as exc:
        if getattr(exc.orig, "sqlstate", None) == _LOCK_NOT_AVAILABLE:
            raise MigrationLockTimeoutError(lock_timeout) from exc
        raise
    finally:
        engine.dispose()
