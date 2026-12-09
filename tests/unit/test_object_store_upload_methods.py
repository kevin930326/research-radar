"""物件儲存為上傳加的三個方法（Story 6.2、6.3、ADR-0078），S3 adapter 對 moto、替身各一組：

- `copy`：一個請求複製；來源不在丟 `ObjectNotFoundError`、目的地不出現。
- `get_into`：一段一段寫進給的檔案（S3 每段最多 `GET_CHUNK_BYTES`）；不在丟 `ObjectNotFoundError`。
- `discard_tmp`：只刪暫存區的鍵；保存的位置與其他鍵丟 `ValueError`、不刪、不送任何請求；
  不存在不算錯。
- `copy` 覆寫目的地、S3 只送一個 `CopyObject`；`get_into` 空物件、讀到一半斷掉不重試且關掉回應
  （`ObjectStoreUnavailableError`）；404 以外的錯誤不會被當成「不在」。
"""

import io
import uuid
from collections.abc import Callable, Iterator
from typing import Any

import pytest
from botocore.exceptions import ClientError, ReadTimeoutError
from moto import mock_aws

from radar.adapters import object_store as s3
from radar.adapters.fake import FakeObjectStore
from radar.adapters.object_store import S3ObjectStore, create_s3_client
from radar.domain.storage_keys import ObjectNotFoundError, stored_pdf_key, upload_tmp_key
from radar.ports import ObjectStore

BUCKET = "radar-test"
ITEM = uuid.UUID("01890000-0000-7000-8000-0000000000aa")
OWNER = uuid.UUID("01890000-0000-7000-8000-000000000001")
TMP = upload_tmp_key(ITEM, prefix="")
STORED = stored_pdf_key(OWNER, ITEM, prefix="")


@pytest.fixture
def s3_store() -> Iterator[S3ObjectStore]:
    with mock_aws():
        client: Any = create_s3_client(
            endpoint_url="https://s3.us-east-1.amazonaws.com",
            region="us-east-1",
            access_key_id="test-access-key",
            secret_access_key="test-secret-key",
            timeout=5,
        )
        client.create_bucket(Bucket=BUCKET)
        yield S3ObjectStore(client, BUCKET, attempts=1)


@pytest.fixture(params=["s3", "fake"])
def store(request: pytest.FixtureRequest) -> Iterator[ObjectStore]:
    if request.param == "fake":
        yield FakeObjectStore()
    else:
        yield request.getfixturevalue("s3_store")


def test_copy_copies_and_keeps_the_source(store: ObjectStore) -> None:
    store.put(TMP, b"%PDF-1.7 body", content_type="application/pdf")
    store.copy(TMP, STORED)
    assert store.get(STORED) == b"%PDF-1.7 body"
    assert store.get(TMP) == b"%PDF-1.7 body"


def test_copy_of_a_missing_source_is_told_apart(store: ObjectStore) -> None:
    with pytest.raises(ObjectNotFoundError):
        store.copy(TMP, STORED)
    with pytest.raises(ObjectNotFoundError):
        store.get(STORED)


def test_get_into_writes_the_whole_object(store: ObjectStore) -> None:
    data = bytes(range(256)) * 20_000  # 約 5 MB，比一段大
    store.put(TMP, data, content_type="application/pdf")
    target = io.BytesIO()
    store.get_into(TMP, target)
    assert target.getvalue() == data


def test_get_into_a_missing_key(store: ObjectStore) -> None:
    with pytest.raises(ObjectNotFoundError):
        store.get_into(TMP, io.BytesIO())


def test_s3_get_into_writes_bounded_pieces(s3_store: S3ObjectStore) -> None:
    s3_store.put(TMP, b"x" * (3 * s3.GET_CHUNK_BYTES + 5), content_type="application/pdf")
    sizes: list[int] = []

    class Recorder(io.RawIOBase):
        def writable(self) -> bool:
            return True

        def write(self, data: Any) -> int:
            sizes.append(len(data))
            return len(data)

    s3_store.get_into(TMP, Recorder())
    assert sum(sizes) == 3 * s3.GET_CHUNK_BYTES + 5
    assert max(sizes) <= s3.GET_CHUNK_BYTES


def test_discard_tmp_removes_only_tmp_keys(store: ObjectStore) -> None:
    store.put(TMP, b"%PDF-1.7 a", content_type="application/pdf")
    store.put(STORED, b"%PDF-1.7 b", content_type="application/pdf")
    store.discard_tmp(TMP)
    store.discard_tmp(TMP)  # 不存在不算錯
    with pytest.raises(ObjectNotFoundError):
        store.get(TMP)
    for key in (STORED, "raw/openalex/x.json.gz", f"bench/{STORED}", "tmp/x.pdf"):
        with pytest.raises(ValueError, match="暫存區"):
            store.discard_tmp(key)
    assert store.get(STORED) == b"%PDF-1.7 b"


def test_discard_tmp_with_a_prefix(store: ObjectStore) -> None:
    key = upload_tmp_key(ITEM, prefix="bench/")
    store.put(key, b"%PDF-1.7 a", content_type="application/pdf")
    store.discard_tmp(key)
    with pytest.raises(ObjectNotFoundError):
        store.get(key)


# --- 補充（第一輪審查）：覆寫、只送一個請求、讀到一半斷掉、不合的鍵不送請求 -----------------------


def test_copy_overwrites_the_target(store: ObjectStore) -> None:
    store.put(TMP, b"%PDF-1.7 new", content_type="application/pdf")
    store.put(STORED, b"%PDF-1.7 old", content_type="application/pdf")
    store.copy(TMP, STORED)
    assert store.get(STORED) == b"%PDF-1.7 new"


def test_get_into_an_empty_object(store: ObjectStore) -> None:
    store.put(TMP, b"", content_type="application/pdf")
    target = io.BytesIO()
    store.get_into(TMP, target)
    assert target.getvalue() == b""


def _record_operations(s3_store: S3ObjectStore) -> list[str]:
    operations: list[str] = []

    def record(model: Any, **_kwargs: Any) -> None:
        operations.append(model.name)

    s3_store._client.meta.events.register("before-call.s3", record)
    return operations


def test_s3_copy_is_a_single_copy_object_request(s3_store: S3ObjectStore) -> None:
    s3_store.put(TMP, b"%PDF-1.7 body", content_type="application/pdf")
    operations = _record_operations(s3_store)
    s3_store.copy(TMP, STORED)
    assert operations == ["CopyObject"]


def test_s3_discard_tmp_sends_nothing_for_other_keys(s3_store: S3ObjectStore) -> None:
    operations = _record_operations(s3_store)
    for key in (STORED, f"tmp/{ITEM}.pdf\n", f"../tmp/{ITEM}.pdf"):
        with pytest.raises(ValueError, match="暫存區"):
            s3_store.discard_tmp(key)
    assert operations == []


def test_fake_discard_tmp_records_nothing_for_other_keys() -> None:
    fake = FakeObjectStore()
    with pytest.raises(ValueError, match="暫存區"):
        fake.discard_tmp(STORED)
    assert fake.discards == []


class _BrokenBody:
    """交出一段就斷掉的回應本文；記下有沒有被關掉。"""

    def __init__(self) -> None:
        self.closed = False

    def iter_chunks(self, _size: int) -> Iterator[bytes]:
        yield b"%PDF-1.7 part"
        raise ReadTimeoutError(endpoint_url="https://s3.invalid")

    def close(self) -> None:
        self.closed = True


class _ScriptedClient:
    """只做這幾個測試要的請求：`get_object` 回 `_BrokenBody` 或丟給的錯誤；記下呼叫次數。"""

    def __init__(self, *, error: Exception | None = None) -> None:
        self.error = error
        self.calls: list[str] = []
        self.body = _BrokenBody()

    def get_object(self, **_kwargs: Any) -> dict[str, Any]:
        self.calls.append("get_object")
        if self.error is not None:
            raise self.error
        return {"Body": self.body}

    def copy_object(self, **_kwargs: Any) -> dict[str, Any]:
        self.calls.append("copy_object")
        if self.error is not None:
            raise self.error
        return {}

    def delete_object(self, **_kwargs: Any) -> dict[str, Any]:
        self.calls.append("delete_object")
        if self.error is not None:
            raise self.error
        return {}


def _scripted(client: _ScriptedClient) -> S3ObjectStore:
    return S3ObjectStore(client, BUCKET, attempts=3, wait_initial=0, wait_max=0, wait_jitter=0)


def test_s3_get_into_does_not_retry_a_broken_stream_and_closes_it() -> None:
    client = _ScriptedClient()
    target = io.BytesIO()
    with pytest.raises(s3.ObjectStoreUnavailableError) as caught:
        _scripted(client).get_into(TMP, target)
    assert caught.value.error_type == "ReadTimeoutError"
    assert client.calls == ["get_object"]  # 讀到一半斷掉不重試
    assert client.body.closed
    assert target.getvalue() == b"%PDF-1.7 part"  # 呼叫端丟掉這個半成品


ACCESS_DENIED = ClientError({"Error": {"Code": "AccessDenied", "Message": "no"}}, "Op")


@pytest.mark.parametrize("method", ["get_into", "copy", "discard_tmp"])
def test_s3_other_errors_are_not_mistaken_for_missing(method: str) -> None:
    store = _scripted(_ScriptedClient(error=ACCESS_DENIED))
    calls: dict[str, Callable[[], None]] = {
        "get_into": lambda: store.get_into(TMP, io.BytesIO()),
        "copy": lambda: store.copy(TMP, STORED),
        "discard_tmp": lambda: store.discard_tmp(TMP),
    }
    with pytest.raises(ClientError) as caught:
        calls[method]()
    assert caught.value.response["Error"]["Code"] == "AccessDenied"


class _SlowDownOnce(_ScriptedClient):
    """第一次回可重試的 `SlowDown`，之後成功。"""

    def __init__(self) -> None:
        super().__init__()
        self.failed = False

    def _maybe_slow_down(self) -> None:
        if not self.failed:
            self.failed = True
            raise ClientError({"Error": {"Code": "SlowDown", "Message": "slow"}}, "Op")

    def copy_object(self, **kwargs: Any) -> dict[str, Any]:
        self.calls.append("copy_object")
        self._maybe_slow_down()
        return {}

    def delete_object(self, **kwargs: Any) -> dict[str, Any]:
        self.calls.append("delete_object")
        self._maybe_slow_down()
        return {}


@pytest.mark.parametrize("method", ["copy", "discard_tmp"])
def test_s3_retryable_errors_are_retried(method: str) -> None:
    client = _SlowDownOnce()
    store = _scripted(client)
    if method == "copy":
        store.copy(TMP, STORED)
    else:
        store.discard_tmp(TMP)
    assert client.calls == ["copy_object" if method == "copy" else "delete_object"] * 2


def test_s3_copy_keeps_the_content_type(s3_store: S3ObjectStore) -> None:
    s3_store.put(TMP, b"%PDF-1.7 body", content_type="application/pdf")
    s3_store.copy(TMP, STORED)
    head = s3_store._client.head_object(Bucket=BUCKET, Key=STORED)
    assert head["ContentType"] == "application/pdf"
