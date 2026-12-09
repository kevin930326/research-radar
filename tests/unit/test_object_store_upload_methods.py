"""物件儲存為上傳加的三個方法（Story 6.2、6.3、ADR-0078），S3 adapter 對 moto、替身各一組：

- `copy`：一個請求複製；來源不在丟 `ObjectNotFoundError`、目的地不出現。
- `get_into`：一段一段寫進給的檔案（S3 每段最多 `GET_CHUNK_BYTES`）；不在丟 `ObjectNotFoundError`。
- `discard_tmp`：只刪暫存區的鍵；保存的位置與其他鍵丟 `ValueError`、不刪；不存在不算錯。
"""

import io
import uuid
from collections.abc import Iterator
from typing import Any

import pytest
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
