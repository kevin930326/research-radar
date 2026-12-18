"""物件儲存的 `tmp_exists`（Story 6.5a：重試前看沒勾聲明的暫存檔還在不在），S3 adapter 對 moto、
替身各一組：

- 在回 True、不在回 False（S3 的 `HeadObject` 回 404 不算錯）；只看有沒有，不讀內容。
- 只收暫存區的鍵：保存的位置與其他鍵丟 `ValueError`、不送任何請求。
- 「找不到」以外的錯誤回應照樣丟出（不當成「不在」）。
"""

from collections.abc import Iterator
from typing import Any

import pytest
from botocore.exceptions import ClientError

from radar.adapters.fake import FakeObjectStore
from radar.adapters.object_store import S3ObjectStore
from radar.domain.storage_keys import upload_tmp_key
from radar.ports import ObjectStore
from tests.unit.test_object_store_upload_methods import (
    ITEM,
    STORED,
    TMP,
    _record_operations,
    s3_store,
)

__all__ = ["s3_store"]


@pytest.fixture(params=["s3", "fake"])
def store(request: pytest.FixtureRequest) -> Iterator[ObjectStore]:
    if request.param == "fake":
        yield FakeObjectStore()
    else:
        yield request.getfixturevalue("s3_store")


def test_tmp_exists_tells_present_from_missing(store: ObjectStore) -> None:
    assert store.tmp_exists(TMP) is False
    store.put(TMP, b"%PDF-1.7 a", content_type="application/pdf")
    assert store.tmp_exists(TMP) is True
    store.discard_tmp(TMP)
    assert store.tmp_exists(TMP) is False


def test_tmp_exists_with_a_prefix(store: ObjectStore) -> None:
    key = upload_tmp_key(ITEM, prefix="bench/")
    store.put(key, b"%PDF-1.7 a", content_type="application/pdf")
    assert store.tmp_exists(key) is True
    assert store.tmp_exists(TMP) is False


def test_tmp_exists_refuses_other_keys(store: ObjectStore) -> None:
    store.put(STORED, b"%PDF-1.7 b", content_type="application/pdf")
    for key in (STORED, "raw/openalex/x.json.gz", f"bench/{STORED}", "tmp/x.pdf"):
        with pytest.raises(ValueError, match="暫存區"):
            store.tmp_exists(key)


def test_s3_tmp_exists_is_one_head_request_and_none_for_other_keys(
    s3_store: S3ObjectStore,
) -> None:
    operations = _record_operations(s3_store)
    with pytest.raises(ValueError, match="暫存區"):
        s3_store.tmp_exists(STORED)
    assert operations == []
    s3_store.tmp_exists(TMP)
    assert operations == ["HeadObject"]


def test_s3_tmp_exists_does_not_treat_other_errors_as_missing(s3_store: S3ObjectStore) -> None:
    def denied(**_kwargs: Any) -> None:
        raise ClientError({"Error": {"Code": "AccessDenied"}}, "HeadObject")

    s3_store._client.head_object = denied
    with pytest.raises(ClientError):
        s3_store.tmp_exists(TMP)


def test_fake_tmp_exists_records_only_tmp_keys() -> None:
    fake = FakeObjectStore()
    with pytest.raises(ValueError, match="暫存區"):
        fake.tmp_exists(STORED)
    fake.tmp_exists(TMP)
    assert fake.tmp_checks == [TMP]
