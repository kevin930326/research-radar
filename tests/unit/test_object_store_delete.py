"""物件儲存的「刪除」（Story 6.1）：S3 adapter 對 moto、替身；刪不存在的鍵都不算錯。"""

from collections.abc import Iterator
from typing import Any

import pytest
from moto import mock_aws

from radar.adapters.fake import FakeObjectStore
from radar.adapters.object_store import S3ObjectStore, create_s3_client
from radar.domain.storage_keys import ObjectNotFoundError

BUCKET = "radar-test"
KEY = "pdf/01890000-0000-7000-8000-000000000001/01890000-0000-7000-8000-0000000000aa.pdf"


@pytest.fixture
def store() -> Iterator[S3ObjectStore]:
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


def test_s3_delete_removes_only_that_key(store: S3ObjectStore) -> None:
    store.put(KEY, b"%PDF-1.7 a", content_type="application/pdf")
    store.put(KEY + ".other", b"%PDF-1.7 b", content_type="application/pdf")

    store.delete(KEY)

    with pytest.raises(ObjectNotFoundError):
        store.get(KEY)
    assert store.get(KEY + ".other") == b"%PDF-1.7 b"


def test_s3_delete_of_a_missing_key_is_not_an_error(store: S3ObjectStore) -> None:
    store.delete(KEY)


def test_fake_delete_records_and_tolerates_missing_keys() -> None:
    fake = FakeObjectStore()
    fake.put(KEY, b"%PDF-1.7 a", content_type="application/pdf")

    fake.delete(KEY)
    fake.delete(KEY)

    assert fake.deletes == [KEY, KEY]
    assert KEY not in fake.objects
    assert KEY not in fake.content_types
