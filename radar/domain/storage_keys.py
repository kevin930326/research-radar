"""物件儲存的鍵（ADR-0014）：原始資料存在 `raw/<來源>/<內容的 SHA-256>.json.gz`。

上傳的 PDF（Story 6.1、ADR-0075）：`<前綴>tmp/<項目 ID>.pdf` 與
`<前綴>pdf/<上傳者 ID>/<項目 ID>.pdf` 只由這裡產生（架構測試守著）。`is_upload_tmp_key` 認暫存區的鍵
（Story 6.2：物件儲存刪暫存檔前的守門）。

定時清理（Story 6.6、ADR-0013「2026-12-19 補」）：`upload_tmp_area`、`stored_pdf_area` 是要列的兩區
（`<前綴>tmp/`、`<前綴>pdf/`），`is_upload_area` 認這兩種；`parse_upload_tmp_key`、
`parse_stored_pdf_key` 把列出來的鍵拆回 ID，形狀不對（不認得的東西）回 None（`pdf/` 的不刪；
`tmp/` 的照刪，守門是 `is_upload_tmp_area_key`）。列出來的物件與沒完成的分段上傳是 `ListedObject`、
`PendingUpload`。

開啟 PDF（Story 6.7、ADR-0013「開啟 PDF」）：`OpenedObject` 是物件儲存打開、還沒讀的物件（大小與
一段一段的內容），api 一邊讀一邊送。
"""

import re
import uuid
from collections.abc import Callable, Generator
from dataclasses import dataclass
from datetime import datetime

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


# --- 定時清理要列的兩區（Story 6.6、ADR-0013「保存的 PDF」第 6 點、「三道防線」第 2 道）
# ---------------

_UPLOAD_UUID = r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"
_UPLOAD_AREA = re.compile(r"(?P<prefix>(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?/)?)(?:tmp|pdf)/")


@dataclass(frozen=True)
class OpenedObject:
    """打開、還沒讀的物件：`size` 是物件儲存回報的位元組數，`chunks` 一段一段給內容（讀完或
    `chunks.close()` 之後放掉連線）。讀到一半失敗時 `chunks` 丟出各實作自己的存取錯誤
    （`ObjectStore.is_store_error` 認得）。

    `close` 直接關掉底層的回應本文：還沒讀、讀到一半、讀完都可以呼叫，呼叫幾次都一樣。還沒開始的
    產生器 `chunks.close()` 不會跑它的 `finally`，所以還沒送第一段就結束（瀏覽器斷線、組回應時出錯）
    要靠這一個放掉連線。"""

    size: int
    chunks: Generator[bytes]
    close: Callable[[], None]


@dataclass(frozen=True)
class ListedObject:
    """物件儲存列出來的一個物件：鍵與最後修改時間（物件儲存回報的，有時區）。"""

    key: str
    last_modified: datetime


@dataclass(frozen=True)
class PendingUpload:
    """還沒完成的分段上傳：鍵、物件儲存給的上傳 ID、開始的時間（有時區）。"""

    key: str
    upload_id: str
    initiated: datetime


def upload_tmp_area(prefix: str) -> str:
    """暫存區：`<前綴>tmp/`（清理列這一區的物件與沒完成的分段上傳）。

    Raises:
        ValueError: 前綴不合規。
    """
    return f"{check_object_prefix(prefix)}tmp/"


def stored_pdf_area(prefix: str) -> str:
    """保存的 PDF 那一區：`<前綴>pdf/`（清理列這一區補刪沒人要的）。

    Raises:
        ValueError: 前綴不合規。
    """
    return f"{check_object_prefix(prefix)}pdf/"


def is_upload_area(area: str) -> bool:
    """`area` 是不是 `upload_tmp_area` 或 `stored_pdf_area` 產生的那種（前綴合規、結尾是 `tmp/` 或
    `pdf/`）。物件儲存的列物件只收這兩種，列不到 `raw/`、`backup/` 與別的前綴。"""
    if not isinstance(area, str):
        return False
    match = _UPLOAD_AREA.fullmatch(area)
    if match is None:
        return False
    try:
        check_object_prefix(match["prefix"])
    except ValueError:
        return False
    return True


def is_upload_tmp_area(area: str) -> bool:
    """`area` 是不是 `upload_tmp_area` 產生的暫存區（前綴合規、結尾是 `tmp/`）。沒完成的分段上傳只在
    這一區列與中止。"""
    return is_upload_area(area) and area.endswith("tmp/")


def is_upload_tmp_area_key(key: str) -> bool:
    """`key` 在某個合規前綴的暫存區底下（`<前綴>tmp/` 後面接什麼都可以，含不合格式的）。定時清理
    刪暫存區不認得的物件、中止不認得的分段上傳時的守門（Story 6.6 審查後：epics「`tmp/` 底下的
    全部刪除」「一律中止」）；`pdf/`、`raw/`、`backup/` 底下與保留的區域當前綴的一律不認。"""
    if not isinstance(key, str):
        return False
    if key.startswith(upload_tmp_area("")):
        return True
    head, slash, rest = key.partition("/")
    if not slash or not rest.startswith(upload_tmp_area("")):
        return False
    try:
        check_object_prefix(f"{head}/")
    except ValueError:
        return False
    return True


def _canonical_uuid(text: str) -> uuid.UUID | None:
    value = uuid.UUID(text)
    return value if str(value) == text else None


def parse_upload_tmp_key(key: str, *, prefix: str) -> uuid.UUID | None:
    """`<前綴>tmp/<upload_item ID>.pdf` 拆回項目 ID；前綴不是這一個、形狀不對、ID 不是小寫標準寫法
    的 UUID 回 None。

    Raises:
        ValueError: 前綴不合規。
    """
    area = upload_tmp_area(prefix)
    if not isinstance(key, str) or not key.startswith(area):
        return None
    match = re.fullmatch(f"(?P<item>{_UPLOAD_UUID}){re.escape(_UPLOAD_SUFFIX)}", key[len(area) :])
    return None if match is None else _canonical_uuid(match["item"])


def parse_stored_pdf_key(key: str, *, prefix: str) -> tuple[uuid.UUID, uuid.UUID] | None:
    """`<前綴>pdf/<上傳者 ID>/<upload_item ID>.pdf` 拆回（上傳者 ID, 項目 ID）；前綴不是這一個、形狀
    不對、任一個 ID 不是小寫標準寫法的 UUID 回 None。

    Raises:
        ValueError: 前綴不合規。
    """
    area = stored_pdf_area(prefix)
    if not isinstance(key, str) or not key.startswith(area):
        return None
    match = re.fullmatch(
        f"(?P<owner>{_UPLOAD_UUID})/(?P<item>{_UPLOAD_UUID}){re.escape(_UPLOAD_SUFFIX)}",
        key[len(area) :],
    )
    if match is None:
        return None
    owner = _canonical_uuid(match["owner"])
    item = _canonical_uuid(match["item"])
    return None if owner is None or item is None else (owner, item)
