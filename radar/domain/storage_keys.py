"""物件儲存的鍵（ADR-0014）：原始資料存在 `raw/<來源>/<內容的 SHA-256>.json.gz`。

上傳的 PDF（Story 6.1、ADR-0075）：`<前綴>tmp/<項目 ID>.pdf` 與
`<前綴>pdf/<上傳者 ID>/<項目 ID>.pdf` 只由這裡產生（架構測試守著）。`is_upload_tmp_key` 認暫存區的鍵
（Story 6.2：物件儲存刪暫存檔前的守門）。
"""

import re
import uuid

from radar.domain.raw_records import RawSource

# 原始資料物件的 Content-Type（內容是 `compress_raw` 壓過的 JSON）。
RAW_CONTENT_TYPE = "application/gzip"

_SHA256 = re.compile(r"[0-9a-f]{64}")


class ObjectNotFoundError(Exception):
    """物件儲存裡沒有這個鍵。"""

    def __init__(self, key: str) -> None:
        super().__init__(f"物件不存在：{key}")
        self.key = key


def raw_object_key(source: RawSource | str, sha256: str) -> str:
    """原始資料的物件鍵，例如 `raw/openalex/<64 位小寫十六進位>.json.gz`。

    Raises:
        ValueError: 不認得的來源，或 `sha256` 不是 64 位小寫十六進位。
    """
    kind = RawSource(source)
    if not isinstance(sha256, str) or not _SHA256.fullmatch(sha256):
        raise ValueError(f"sha256 要是 64 位小寫十六進位：{sha256!r}")
    return f"raw/{kind.value}/{sha256}.json.gz"


# --- 上傳的 PDF（Story 6.1、ADR-0013「上傳」第 2 點、AD-24、ADR-0075） --------------------------

# 物件儲存的前綴（`RADAR_OBJECT_STORE_PREFIX`）：空字串（正式與試用），或一段小寫英數與連字號、結尾
# 一個斜線（量測環境的 `bench/`）。只有這一段，不收多段、不收開頭的斜線。
_OBJECT_PREFIX = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?/")
_UPLOAD_SUFFIX = ".pdf"
# 已經有的頂層區域不能當前綴：量測環境和正式環境共用一個 bucket 時，設成這些會讓量測的物件落進
# 正式環境的區域（`raw/` 原始資料、`backup/` 備份、上傳的兩區）。
_RESERVED_PREFIXES = frozenset({"raw/", "backup/", "tmp/", "pdf/"})


def check_object_prefix(prefix: str) -> str:
    """前綴合規就原樣回傳。

    Raises:
        ValueError: 不是空字串，也不是「一段小寫英數與連字號、結尾一個斜線」；或是已經有的區域
            （`raw/`、`backup/`、`tmp/`、`pdf/`）。
    """
    if not isinstance(prefix, str) or (prefix and not _OBJECT_PREFIX.fullmatch(prefix)):
        raise ValueError(
            "物件儲存的前綴要是空字串，或一段小寫英數與連字號加結尾斜線（例如 bench/）"
        )
    if prefix in _RESERVED_PREFIXES:
        raise ValueError(f"物件儲存的前綴不能用已經有的區域：{prefix}")
    return prefix


def _checked_uuid(value: uuid.UUID, label: str) -> str:
    if not isinstance(value, uuid.UUID):
        raise ValueError(f"{label}要是 UUID")
    return str(value)


def upload_tmp_key(upload_item_id: uuid.UUID, *, prefix: str) -> str:
    """傳輸中與沒勾聲明的 PDF 的鍵：`<前綴>tmp/<upload_item ID>.pdf`。

    Raises:
        ValueError: ID 不是 UUID，或前綴不合規。
    """
    item = _checked_uuid(upload_item_id, "upload_item ID ")
    return f"{check_object_prefix(prefix)}tmp/{item}{_UPLOAD_SUFFIX}"


def stored_pdf_key(owner_id: uuid.UUID, upload_item_id: uuid.UUID, *, prefix: str) -> str:
    """勾了聲明、保存的 PDF 的鍵：`<前綴>pdf/<上傳者 ID>/<upload_item ID>.pdf`（一筆紀錄一個檔）。

    Raises:
        ValueError: 任一個 ID 不是 UUID，或前綴不合規。
    """
    owner = _checked_uuid(owner_id, "上傳者 ID ")
    item = _checked_uuid(upload_item_id, "upload_item ID ")
    return f"{check_object_prefix(prefix)}pdf/{owner}/{item}{_UPLOAD_SUFFIX}"


# 暫存區的鍵（不管前綴是什麼）：`<前綴>tmp/<小寫標準寫法的 UUID>.pdf`。給 `ObjectStore.discard_tmp`
# 守門用（Story 6.2、ADR-0078）：只收這個形狀，其他鍵（含 `pdf/` 底下保存的 PDF）一律不刪。
_UPLOAD_TMP_KEY = re.compile(
    r"(?P<prefix>(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?/)?)tmp/"
    r"(?P<item>[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})"
    + re.escape(_UPLOAD_SUFFIX)
)


def is_upload_tmp_key(key: str) -> bool:
    """`key` 是不是 `upload_tmp_key` 產生的那種鍵（前綴合規、ID 是小寫標準寫法的 UUID）。"""
    if not isinstance(key, str):
        return False
    match = _UPLOAD_TMP_KEY.fullmatch(key)
    if match is None:
        return False
    try:
        check_object_prefix(match["prefix"])
    except ValueError:
        return False
    return str(uuid.UUID(match["item"])) == match["item"]
