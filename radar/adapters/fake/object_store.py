"""`ObjectStore` 的替身：放在記憶體的 dict，記下每次 put、delete、copy、discard_tmp 與
tmp_exists。"""

from dataclasses import dataclass, field
from io import Reader, Writer

from radar.domain.storage_keys import ObjectNotFoundError, is_upload_tmp_key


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

    def put(self, key: str, data: bytes, *, content_type: str) -> None:
        self.puts.append(FakePut(key, data, content_type))
        self.objects[key] = data
        self.content_types[key] = content_type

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

    def copy(self, source: str, target: str) -> None:
        """複製一份（同一份 bytes）；來源不在丟 `ObjectNotFoundError`、什麼都不寫。"""
        try:
            data = self.objects[source]
        except KeyError:
            raise ObjectNotFoundError(source) from None
        self.copies.append((source, target))
        self.objects[target] = data
        self.content_types[target] = self.content_types.get(source, "application/octet-stream")

    def get_into(self, key: str, target: Writer[bytes]) -> None:
        """一段一段（64 KiB）寫進 `target`。"""
        data = self.get(key)
        for start in range(0, len(data), 64 * 1024):
            target.write(data[start : start + 64 * 1024])

    def discard_tmp(self, key: str) -> None:
        """只收暫存區的鍵（和真的物件儲存一樣丟 `ValueError`）；沒有這個鍵不算錯。"""
        if not is_upload_tmp_key(key):
            raise ValueError("只能刪暫存區的物件")
        self.discards.append(key)
        self.objects.pop(key, None)
        self.content_types.pop(key, None)

    def tmp_exists(self, key: str) -> bool:
        """只收暫存區的鍵（和真的物件儲存一樣丟 `ValueError`）；回這個鍵在不在。"""
        if not is_upload_tmp_key(key):
            raise ValueError("只能查暫存區的物件")
        self.tmp_checks.append(key)
        return key in self.objects
