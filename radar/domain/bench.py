"""量測環境（`RADAR_ENVIRONMENT=bench`）的三道保護（Story 6.3、ADR-0079）。

量測環境是另一個 Compose 專案（`radar-bench`），只放自己產生的測試資料。api 與 worker 在這個環境
啟動時都檢查下面三道，任何一道沒過就不啟動；量測腳本開始量之前也經 `radar bench check` 呼叫同一套：

1. 連線字串的資料庫名稱以 `_bench` 結尾（`bench_settings_problems`）。名稱不對就不連資料庫。
2. 資料庫裡沒有論文，也沒有 email 不是 `@example.test` 的成員（`census_problems`；查詢是唯讀、只算
   數量，在 `radar/services/bench.py`）。
3. 沒有設定任何模型或向量服務的金鑰（`MODEL_SERVICE_KEY_FIELDS`；架構測試確認清單沒漏）。

另外（保守多加的一條）：物件儲存的前綴一定要是 `bench/`，量測寫的物件不會落到正式的 `tmp/`、`pdf/`。

訊息只有環境變數名稱與原因，不含任何設定值（連線字串有帳密）。
"""

from collections.abc import Callable
from dataclasses import dataclass
from typing import Final
from urllib.parse import unquote, urlsplit

from radar.domain.settings import Settings

# 量測資料庫的名稱要以這個結尾（`radar_bench`）。
BENCH_DATABASE_SUFFIX: Final = "_bench"
# 量測環境的物件儲存前綴（Story 6.3）。
BENCH_OBJECT_PREFIX: Final = "bench/"
# 量測環境只准有這個網域的成員（RFC 2606 保留給測試的網域，寄不出去）。
TEST_EMAIL_DOMAIN: Final = "@example.test"
# 量測腳本建的成員。
BENCH_MEMBER_EMAIL: Final = "bench@example.test"
BENCH_MEMBER_NAME: Final = "量測"

# 模型或向量服務的金鑰：Anthropic（LLM）、Cloudflare Workers AI（向量化，兩個一組）。
# 量測環境設了任何一個就不啟動（第三道保護：不花錢、不用 Workers AI 額度）。新增這類服務時加在這裡；
# `tests/arch/test_bench_guards.py` 檢查 Settings 每個秘密欄位都歸了類、建 LLM／向量 provider 讀的
# 秘密欄位都在這份清單。
MODEL_SERVICE_KEY_FIELDS: Final = (
    "anthropic_api_key",
    "cloudflare_account_id",
    "cloudflare_api_token",
)


@dataclass(frozen=True)
class BenchCensus:
    """量測開始前資料庫裡「不該有」的東西：有沒有論文、幾位非測試成員（不含任何內容）。"""

    # 論文只看有沒有（不數篇數：數論文篇數只准在統計模組，`tests/arch/test_stats_queries.py`）。
    has_papers: bool
    non_test_members: int


def database_name(url: str) -> str | None:
    """連線字串指到的資料庫名稱；認不出來（沒有名稱、路徑不只一段、帶查詢參數、解析不了）回 None。

    帶查詢參數一律當認不出來：libpq 的 `dbname`、`service` 等參數可以換掉路徑裡的資料庫，
    量測環境用不到查詢參數，寧可拒絕。
    """
    try:
        parts = urlsplit(url)
    except ValueError:
        return None
    if parts.query or parts.fragment:
        return None
    path = parts.path
    if not path.startswith("/") or "/" in path[1:]:
        return None
    name = unquote(path[1:], errors="strict") if "%" in path else path[1:]
    return name or None


def is_bench_database_name(name: str | None) -> bool:
    """名稱以 `_bench` 結尾，而且前面還有字（光是 `_bench` 不算）。"""
    return (
        name is not None
        and name.endswith(BENCH_DATABASE_SUFFIX)
        and len(name) > len(BENCH_DATABASE_SUFFIX)
    )


def bench_settings_problems(settings: Settings, env_name: Callable[[str], str]) -> list[str]:
    """第一道（資料庫名稱）、第三道（金鑰）與物件儲存前綴的問題；空清單＝可以啟動。不連線。

    `env_name` 把欄位名稱換成環境變數名稱（`radar/config.py` 的 `env_name`；domain 不能 import
    config）。訊息不含任何設定值。
    """
    problems: list[str] = []
    try:
        name = database_name(settings.database_url.get_secret_value())
    except UnicodeDecodeError:
        name = None
    if not is_bench_database_name(name):
        problems.append(
            f"量測環境：{env_name('database_url')} 的資料庫名稱要以 {BENCH_DATABASE_SUFFIX} 結尾"
            "（不能帶查詢參數），不啟動"
        )
    problems.extend(
        f"量測環境：不能設定模型或向量服務的金鑰 {env_name(field)}，不啟動"
        for field in MODEL_SERVICE_KEY_FIELDS
        if getattr(settings, field) is not None
    )
    if settings.object_store_prefix != BENCH_OBJECT_PREFIX:
        problems.append(
            f"量測環境：{env_name('object_store_prefix')} 要是 {BENCH_OBJECT_PREFIX}，不啟動"
        )
    return problems


def census_problems(census: BenchCensus) -> list[str]:
    """第二道：資料庫裡已經有論文或非測試成員就不准開始。訊息只有數量。"""
    problems: list[str] = []
    if census.has_papers:
        problems.append("量測環境：資料庫裡已經有論文，不是空的量測資料庫")
    if census.non_test_members:
        problems.append(
            f"量測環境：資料庫裡有 {census.non_test_members} 位 email 不是 {TEST_EMAIL_DOMAIN}"
            " 的成員，不是量測資料庫"
        )
    return problems
