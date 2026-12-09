"""worker 與 CLI 啟動時的 AI 設定檢查（AD-18、Story 2.9、ADR-0041）。

`check_ai_config` 一次檢查 AI 工作要用的全部設定，有問題就把每一條一起列出、丟 `ConfigError`，
呼叫端拒絕啟動：

- prompt 檔與 `domain/prompt_hashes.py` 的登記（`registry_problems`）。
- `models.yaml`、`budget.yaml`、`zh_summary.yaml`（含 `zh_summary_acronyms.yaml`）、
  `taxonomy.yaml`（含雜湊登記）、`context_values.yaml`（含雜湊登記）、`llm_batches.yaml`。

只讀設定檔與 prompt 檔，不讀秘密、不連線；訊息只有檔名、欄位路徑與原因。api 不接（之後由主對話
決定）。

`bench_startup_problems`：量測環境（`RADAR_ENVIRONMENT=bench`）的三道保護（Story 6.3、ADR-0079），
api、worker 啟動時與 `radar bench check` 都呼叫這一個。
"""

from collections.abc import Callable
from pathlib import Path

from radar.config import (
    ConfigError,
    env_name,
    load_budget_config,
    load_context_values,
    load_llm_batch_config,
    load_models_config,
    load_taxonomy,
    load_zh_summary_rules,
)
from radar.domain.auth_settings import Environment
from radar.domain.bench import bench_settings_problems
from radar.domain.settings import Settings
from radar.entrypoints.bootstrap import DEFAULT_PROMPTS_DIR, build_database
from radar.services.bench import bench_database_problems
from radar.services.prompt_loader import registry_problems

_LOADERS: tuple[Callable[[], object], ...] = (
    load_models_config,
    load_budget_config,
    load_zh_summary_rules,
    load_taxonomy,
    load_context_values,
    load_llm_batch_config,
)


def check_ai_config(prompts_root: Path = DEFAULT_PROMPTS_DIR) -> None:
    """檢查 AI 設定（見模組說明），全部問題一起回報。

    Raises:
        ConfigError: 任何一項有問題；`problems` 列出每一條。
    """
    problems = [f"prompt 登記：{problem}" for problem in registry_problems(prompts_root)]
    for load in _LOADERS:
        try:
            load()
        except ConfigError as exc:
            problems.extend(exc.problems)
    if problems:
        raise ConfigError(problems)


def bench_startup_problems(settings: Settings, environment: Environment) -> list[str]:
    """量測環境的三道保護（空清單＝可以啟動）。不是量測環境：空清單、不連線。

    先看設定（資料庫名稱、金鑰、物件儲存前綴）；設定不對就到此為止，**不連資料庫**（名稱不是
    `_bench` 結尾的資料庫一次都不連）。設定對了才開一條連線、在唯讀交易裡數論文與非測試成員；
    連不上或查不了也不啟動（不能確認是空的）。訊息不含任何設定值。
    """
    if environment is not Environment.BENCH:
        return []
    problems = bench_settings_problems(settings, env_name)
    if problems:
        return problems
    database = build_database(settings, pool_size=1)
    try:
        return bench_database_problems(database)
    except Exception as exc:
        # 例外訊息可能含主機與帳號，只留類別名稱。
        return [f"量測環境：查不了資料庫是不是空的（{type(exc).__name__}），不啟動"]
    finally:
        database.close_idle_connections()
