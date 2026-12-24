"""示範站的儲存空間（公開站讀的那個 bucket）的規則：物件的鍵、設定齊不齊、保留哪幾版。純函式。

- 公開站上只有兩種物件：`data/manifest.json`，與 `data/<匯出編號>/<認得的資料檔>`。每一個鍵都先過
  這裡才送請求，寫不到、也刪不到別的東西。
- 鍵的路徑和本機的 `preview/` 相對路徑一樣（`12-3/home.json` ↔ `data/12-3/home.json`），所以
  manifest 列的路徑兩邊通用。
"""

import re
from collections.abc import Callable, Collection, Iterable, Sequence
from typing import Final
from urllib.parse import urlsplit

from pydantic import SecretStr

from radar.domain.demo_export import DEMO_FILE_PATH_PATTERN, MANIFEST_FILE, export_order
from radar.domain.settings import OBJECT_STORE_URL_SCHEMES, Settings

DEMO_SITE_PREFIX: Final = "data/"
DEMO_SITE_MANIFEST_KEY: Final = f"{DEMO_SITE_PREFIX}{MANIFEST_FILE}"
_DATA_FILE = re.compile(DEMO_FILE_PATH_PATTERN)

# 示範站的儲存空間一定要有的設定（`RADAR_DEMO_OBJECT_STORE_*`）。
DEMO_SITE_FIELDS: Final = (
    "demo_object_store_endpoint_url",
    "demo_object_store_region",
    "demo_object_store_bucket",
    "demo_object_store_access_key_id",
    "demo_object_store_secret_access_key",
)


class DemoSiteStoreError(Exception):
    """讀寫示範站的儲存空間失敗。只帶錯誤類別或錯誤碼：不帶原本的例外，它的訊息可能有端點網址。"""

    def __init__(self, error_type: str) -> None:
        self.error_type = error_type
        super().__init__(f"示範站的儲存空間存取失敗（{error_type}）")


def demo_site_key(path: str) -> str:
    """資料檔的路徑（`12-3/home.json`）→ 公開站的鍵（`data/12-3/home.json`）。

    Raises:
        ValueError: 不是認得的資料檔。
    """
    if not _DATA_FILE.fullmatch(path):
        raise ValueError("不是認得的示範站資料檔")
    return f"{DEMO_SITE_PREFIX}{path}"


def demo_site_export_id(key: str) -> str | None:
    """公開站一個資料檔的鍵屬於哪一次匯出；`manifest.json` 與不認得的鍵回 None。"""
    path = key.removeprefix(DEMO_SITE_PREFIX)
    if path == key or not _DATA_FILE.fullmatch(path):
        return None
    return path.partition("/")[0]


def is_demo_site_key(key: str) -> bool:
    """這個鍵可不可以讀寫：`data/manifest.json` 或認得的資料檔。"""
    return key == DEMO_SITE_MANIFEST_KEY or demo_site_export_id(key) is not None


def demo_site_problems(settings: Settings, env_name: Callable[[str], str]) -> list[str]:
    """示範站的儲存空間哪裡沒設好；空的＝可以用。不連線。

    開關開著時，匯出的每個入口在連資料庫之前檢查，**不放進整份設定的驗證**：示範站沒設好時，api 與
    worker 的其他工作要照常。訊息只有環境變數名稱，不含任何值。

    bucket 和原始資料、備份、PDF 共用的那一個同名也算沒設好（前後空白、大小寫不同也算同名）：公開站
    的內容任何人都讀得到。
    """
    missing = [field for field in DEMO_SITE_FIELDS if not _text(settings, field)]
    problems = [f"缺少環境變數 {env_name(field)}" for field in missing]
    endpoint = _text(settings, "demo_object_store_endpoint_url")
    if endpoint and not _is_endpoint(endpoint):
        problems.append(
            f"環境變數 {env_name('demo_object_store_endpoint_url')} 格式不對"
            "（要是 https:// 或 http:// 開頭，只填到主機名稱，後面不要接 bucket）"
        )
    bucket = _text(settings, "demo_object_store_bucket")
    if bucket and bucket.casefold() == _text(settings, "object_store_bucket").casefold():
        problems.append(
            f"環境變數 {env_name('demo_object_store_bucket')} 和"
            f" {env_name('object_store_bucket')} 是同一個 bucket（示範站是公開的，要分開）"
        )
    return problems


def _text(settings: Settings, field: str) -> str:
    value = getattr(settings, field)
    raw = value.get_secret_value() if isinstance(value, SecretStr) else value
    return "" if raw is None else str(raw).strip()


def _is_endpoint(value: str) -> bool:
    """只收到主機名稱（可以有埠、結尾可以有一個 `/`）。後面多接了 bucket 名稱時，檔會整批寫到
    `data/` 以外，讀回來也都相符，卻沒有人讀得到。"""
    try:
        parts = urlsplit(value)
        _ = parts.port
    except ValueError:
        return False
    return (
        parts.scheme in OBJECT_STORE_URL_SCHEMES
        and bool(parts.hostname)
        and parts.path in ("", "/")
        and not any(mark in value for mark in "@?#")
    )


def exports_to_remove(
    present: Collection[str],
    succeeded: Sequence[str],
    protected: Iterable[str],
    *,
    keep: int,
) -> list[str]:
    """某一邊（本機或公開站）有的匯出編號裡，哪幾個可以清掉（照編號由舊到新）。

    - `present`：那一邊真的有檔的編號。
    - `succeeded`：成功的匯出，照完成時間由新到舊。只算**那一邊真的有**的前 `keep` 個：只在本機成功
      過的版次，不會擠掉公開站上還能指回的那幾版。
    - `protected`：一定留的：兩邊的 `manifest.json` 正指著的，與還沒做完的那幾次。
    - 沒有成功紀錄的（做到一半失敗留下的）會清掉，不佔 `keep` 的名額。

    Raises:
        ValueError: `keep` 小於 1，或 `present` 有格式不對的編號。
    """
    if keep < 1:
        raise ValueError("保留的次數至少是 1")
    kept = {*[export_id for export_id in succeeded if export_id in present][:keep], *protected}
    return sorted((item for item in present if item not in kept), key=export_order)
