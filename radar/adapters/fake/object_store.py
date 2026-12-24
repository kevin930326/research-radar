"""`ObjectStore` 的替身：放在記憶體的 dict，記下每次 put、delete、copy、discard_tmp 與
tmp_exists。

定時清理（Story 6.6）：每個物件記最後修改時間（`modified`，寫入與複製時取 `clock()`；測試可以
直接改）。沒完成的分段上傳放在 `pending_uploads`（測試用 `start_pending_upload` 做出「收到一半就
中斷」）。`list_objects`、`list_pending_uploads` 記在 `listings`，中止記在 `aborts`；
`discard_tmp_leftover`（暫存區不合格式的物件）和 `discard_tmp` 一樣記在 `discards`。

開啟 PDF（Story 6.7）：`open_stream` 記在 `opens`、關掉記在 `closes`，內容一段一段（64 KiB）給。

示範站的公開檔案：每一次操作依序記在 `site_calls`。
"""

import itertools
from collections.abc import Callable, Generator
from dataclasses import dataclass, field
from datetime import UTC, datetime
from io import Reader, Writer

from radar.domain.demo_site import DEMO_SITE_PREFIX, demo_site_export_id, is_demo_site_key
from radar.domain.storage_keys import (
    ListedObject,
    ObjectNotFoundError,
    OpenedObject,
    PendingUpload,
    is_upload_area,
    is_upload_tmp_area,
    is_upload_tmp_area_key,
    is_upload_tmp_key,
)


def _now() -> datetime:
    return datetime.now(UTC)


@dataclass(frozen=True)
class FakePut:
    key: str
    data: bytes
    content_type: str


@dataclass
class FakeObjectStore:
    objects: dict[str, bytes] = field(default_factory=dict)
    content_types: dict[str, str] = field(default_factory=dict)
    puts: list[FakePut] = field(default_factory=list)
    deletes: list[str] = field(default_factory=list)
    copies: list[tuple[str, str]] = field(default_factory=list)
    discards: list[str] = field(default_factory=list)
    tmp_checks: list[str] = field(default_factory=list)
    modified: dict[str, datetime] = field(default_factory=dict)
    pending_uploads: dict[tuple[str, str], datetime] = field(default_factory=dict)
    listings: list[str] = field(default_factory=list)
    aborts: list[tuple[str, str]] = field(default_factory=list)
    opens: list[str] = field(default_factory=list)
    closes: list[str] = field(default_factory=list)
    # 示範站的公開檔案（`*_site_object*`）的每一次操作：（動作, 鍵）；列出的鍵是前綴。
    site_calls: list[tuple[str, str]] = field(default_factory=list)
    clock: Callable[[], datetime] = _now
    _upload_ids: itertools.count[int] = field(default_factory=itertools.count, repr=False)

    def put(self, key: str, data: bytes, *, content_type: str) -> None:
        self.puts.append(FakePut(key, data, content_type))
        self.objects[key] = data
        self.content_types[key] = content_type
        self.modified[key] = self.clock()

    def put_stream(self, key: str, stream: Reader[bytes], *, content_type: str) -> None:
        """整個讀完才存；讀到一半丟出例外時什麼都不存（和真的物件儲存放棄分段上傳一樣）。"""
        chunks: list[bytes] = []
        while chunk := stream.read(64 * 1024):
            chunks.append(chunk)
        self.put(key, b"".join(chunks), content_type=content_type)

    def get(self, key: str) -> bytes:
        try:
            return self.objects[key]
        except KeyError:
            raise ObjectNotFoundError(key) from None

    def delete(self, key: str) -> None:
        """刪掉這個鍵；沒有這個鍵不算錯（和真的物件儲存一樣）。"""
        self.deletes.append(key)
        self.objects.pop(key, None)
        self.content_types.pop(key, None)
        self.modified.pop(key, None)

    def copy(self, source: str, target: str) -> None:
        """複製一份（同一份 bytes）；來源不在丟 `ObjectNotFoundError`、什麼都不寫。"""
        try:
            data = self.objects[source]
        except KeyError:
            raise ObjectNotFoundError(source) from None
        self.copies.append((source, target))
        self.objects[target] = data
        self.content_types[target] = self.content_types.get(source, "application/octet-stream")
        self.modified[target] = self.clock()

    def get_into(self, key: str, target: Writer[bytes]) -> None:
        """一段一段（64 KiB）寫進 `target`。"""
        data = self.get(key)
        for start in range(0, len(data), 64 * 1024):
            target.write(data[start : start + 64 * 1024])

    def open_stream(self, key: str) -> OpenedObject:
        """沒有這個鍵丟 `ObjectNotFoundError`；有就記在 `opens`，回大小與一段一段（64 KiB）的
        內容；`close` 每呼叫一次記一筆在 `closes`。"""
        data = self.get(key)
        self.opens.append(key)
        return OpenedObject(
            size=len(data), chunks=_chunks(data), close=lambda: self.closes.append(key)
        )

    def discard_tmp(self, key: str) -> None:
        """只收暫存區的鍵（和真的物件儲存一樣丟 `ValueError`）；沒有這個鍵不算錯。"""
        if not is_upload_tmp_key(key):
            raise ValueError("只能刪暫存區的物件")
        self.discards.append(key)
        self.objects.pop(key, None)
        self.content_types.pop(key, None)
        self.modified.pop(key, None)

    def discard_tmp_leftover(self, key: str) -> None:
        """只收暫存區底下的鍵（和真的物件儲存一樣丟 `ValueError`、什麼都不記）；記在 `discards`。"""
        if not is_upload_tmp_area_key(key):
            raise ValueError("只能刪暫存區的物件")
        self.discards.append(key)
        self.objects.pop(key, None)
        self.content_types.pop(key, None)
        self.modified.pop(key, None)

    def tmp_exists(self, key: str) -> bool:
        """只收暫存區的鍵（和真的物件儲存一樣丟 `ValueError`）；回這個鍵在不在。"""
        if not is_upload_tmp_key(key):
            raise ValueError("只能查暫存區的物件")
        self.tmp_checks.append(key)
        return key in self.objects

    def list_objects(self, area: str) -> list[ListedObject]:
        """只收上傳的兩區（和真的物件儲存一樣丟 `ValueError`）；列出鍵以 `area` 開頭的物件，
        照鍵排序。測試直接放進 `objects`、沒有修改時間的，第一次列出時記成現在。"""
        if not is_upload_area(area):
            raise ValueError("只能列上傳的兩區")
        self.listings.append(area)
        listed = [key for key in sorted(self.objects) if key.startswith(area)]
        for key in listed:
            if key not in self.modified:
                self.modified[key] = self.clock()
        return [ListedObject(key=key, last_modified=self.modified[key]) for key in listed]

    def list_pending_uploads(self, area: str) -> list[PendingUpload]:
        """只收暫存區（和真的物件儲存一樣丟 `ValueError`）；列出鍵以 `area` 開頭、還沒完成的
        分段上傳。"""
        if not is_upload_tmp_area(area):
            raise ValueError("只能列暫存區沒完成的分段上傳")
        self.listings.append(area)
        return [
            PendingUpload(key=key, upload_id=upload_id, initiated=initiated)
            for (key, upload_id), initiated in sorted(self.pending_uploads.items())
            if key.startswith(area)
        ]

    def abort_pending_upload(self, key: str, upload_id: str) -> None:
        """只收暫存區底下的鍵（和真的物件儲存一樣丟 `ValueError`）；已經不在不算錯。"""
        if not is_upload_tmp_area_key(key):
            raise ValueError("只能中止暫存區的分段上傳")
        self.aborts.append((key, upload_id))
        self.pending_uploads.pop((key, upload_id), None)

    def list_site_objects(self) -> list[str]:
        self.site_calls.append(("list", DEMO_SITE_PREFIX))
        return [key for key in sorted(self.objects) if key.startswith(DEMO_SITE_PREFIX)]

    def read_site_object(self, key: str) -> bytes:
        """只收示範站的鍵（和真的物件儲存一樣丟 `ValueError`、什麼都不記）；寫入、移除也是。"""
        if not is_demo_site_key(key):
            raise ValueError("不是示範站的物件")
        self.site_calls.append(("read", key))
        return self.get(key)

    def write_site_object(self, key: str, data: bytes) -> None:
        if not is_demo_site_key(key):
            raise ValueError("不是示範站的物件")
        self.site_calls.append(("write", key))
        self.put(key, data, content_type="application/json")

    def remove_site_object(self, key: str) -> None:
        if demo_site_export_id(key) is None:
            raise ValueError("只能移除示範站某一次匯出的資料檔")
        self.site_calls.append(("remove", key))
        self.objects.pop(key, None)
        self.content_types.pop(key, None)
        self.modified.pop(key, None)

    @staticmethod
    def is_store_error(error: BaseException) -> bool:
        """替身自己不會出錯；測試模擬物件儲存暫時出錯時丟 `OSError`（`TimeoutError`、
        `ConnectionError`），這裡只把它當成物件儲存的錯誤，其他例外（程式錯誤）都不是。"""
        return isinstance(error, OSError)

    def start_pending_upload(self, key: str, *, initiated: datetime | None = None) -> str:
        """（測試用）開一個沒完成的分段上傳（收到一半就中斷：物件不出現、只留分段）；回上傳 ID。"""
        upload_id = f"upload-{next(self._upload_ids)}"
        self.pending_uploads[(key, upload_id)] = self.clock() if initiated is None else initiated
        return upload_id


def _chunks(data: bytes) -> Generator[bytes]:
    for start in range(0, len(data), 64 * 1024):
        yield data[start : start + 64 * 1024]
