"""定時清理用到的物件儲存方法與鍵（Story 6.6），S3 adapter 對 moto、替身各一組；再加清理的純規則：

- `list_objects`：只列給的那一區（`<前綴>tmp/`、`<前綴>pdf/`），照鍵排序、帶最後修改時間；試用環境
  （空前綴）列不到 `bench/`，量測環境（`bench/`）列不到試用環境的物件；其他區丟 `ValueError`、不送
  請求；沒列完的一頁一頁接著列。
- `list_pending_uploads`／`abort_pending_upload`：只在暫存區；收到一半的分段上傳列得到、
  中止後列不到；中止一個不在的不算錯；別的鍵（含備份）丟 `ValueError`、不送請求。
- 鍵的拆解：形狀不對、前綴不是這一個回 None。
- `expires_with_tmp`、`retention_expired` 的每一種情況；設定的預設值和 `config/uploads.yaml` 一樣。
"""

import uuid
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from botocore.exceptions import ClientError

from radar.adapters.fake import FakeObjectStore
from radar.adapters.object_store import S3ObjectStore
from radar.config import load_uploads_config
from radar.domain.storage_keys import (
    is_upload_area,
    is_upload_tmp_area,
    parse_stored_pdf_key,
    parse_upload_tmp_key,
    stored_pdf_area,
    stored_pdf_key,
    upload_tmp_area,
    upload_tmp_key,
)
from radar.domain.uploads import (
    TERMINAL_STATUSES,
    TMP_EXPIRING_STATUSES,
    UploadItem,
    UploadItemState,
    UploadsConfig,
    UploadStatus,
    expires_with_tmp,
    retention_expired,
)
from radar.ports import ObjectStore
from tests.unit.test_object_store_upload_methods import BUCKET, _record_operations, s3_store

__all__ = ["s3_store"]

OWNER = uuid.UUID("01890000-0000-7000-8000-000000000001")
ITEM = uuid.UUID("01890000-0000-7000-8000-0000000000aa")
OTHER = uuid.UUID("01890000-0000-7000-8000-0000000000bb")
NOW = datetime(2026, 12, 19, 12, 0, tzinfo=UTC)


@pytest.fixture(params=["s3", "fake"])
def store(request: pytest.FixtureRequest) -> Iterator[ObjectStore]:
    if request.param == "fake":
        yield FakeObjectStore()
    else:
        yield request.getfixturevalue("s3_store")


def _put(store: ObjectStore, key: str) -> None:
    store.put(key, b"%PDF-1.7 x", content_type="application/pdf")


def _start_upload(store: ObjectStore, key: str) -> str:
    """收到一半就中斷的分段上傳：開始了、傳了一段、沒有完成。"""
    if isinstance(store, FakeObjectStore):
        return store.start_pending_upload(key)
    assert isinstance(store, S3ObjectStore)
    client: Any = store._client
    upload_id = str(client.create_multipart_upload(Bucket=BUCKET, Key=key)["UploadId"])
    client.upload_part(
        Bucket=BUCKET, Key=key, UploadId=upload_id, PartNumber=1, Body=b"x" * (5 * 1024 * 1024)
    )
    return upload_id


# --- 鍵與區 -------------------------------------------------------------------------------------


def test_the_two_areas_follow_the_prefix() -> None:
    assert upload_tmp_area("") == "tmp/"
    assert stored_pdf_area("") == "pdf/"
    assert upload_tmp_area("bench/") == "bench/tmp/"
    assert stored_pdf_area("bench/") == "bench/pdf/"
    with pytest.raises(ValueError, match="前綴"):
        upload_tmp_area("tmp/")


@pytest.mark.parametrize(
    ("area", "upload", "tmp"),
    [
        ("tmp/", True, True),
        ("pdf/", True, False),
        ("bench/tmp/", True, True),
        ("bench/pdf/", True, False),
        ("", False, False),
        ("bench/", False, False),
        ("raw/", False, False),
        ("backup/", False, False),
        ("tmp", False, False),
        ("tmp/x/", False, False),
        ("tmp/tmp/", False, False),
        ("Bench/tmp/", False, False),
        ("a/b/tmp/", False, False),
    ],
)
def test_only_the_upload_areas_are_listable(area: str, upload: bool, tmp: bool) -> None:
    assert is_upload_area(area) is upload
    assert is_upload_tmp_area(area) is tmp


def test_keys_parse_back_only_under_their_own_prefix() -> None:
    for prefix, other in (("", "bench/"), ("bench/", "")):
        tmp = upload_tmp_key(ITEM, prefix=prefix)
        stored = stored_pdf_key(OWNER, ITEM, prefix=prefix)
        assert parse_upload_tmp_key(tmp, prefix=prefix) == ITEM
        assert parse_stored_pdf_key(stored, prefix=prefix) == (OWNER, ITEM)
        assert parse_upload_tmp_key(tmp, prefix=other) is None
        assert parse_stored_pdf_key(stored, prefix=other) is None
        assert parse_upload_tmp_key(stored, prefix=prefix) is None
        assert parse_stored_pdf_key(tmp, prefix=prefix) is None


@pytest.mark.parametrize(
    "key",
    [
        f"pdf/{OWNER}.pdf",
        f"pdf/{OWNER}/{ITEM}.txt",
        f"pdf/{OWNER}/{str(ITEM).upper()}.pdf",
        f"pdf/{OWNER}/{ITEM}/x.pdf",
        f"pdf/{OWNER}/{ITEM}.pdf.pdf",
        f"pdf/{OWNER.hex}/{ITEM}.pdf",
        f"pdf//{ITEM}.pdf",
        "pdf/x.pdf",
    ],
)
def test_stored_keys_out_of_shape_parse_to_none(key: str) -> None:
    assert parse_stored_pdf_key(key, prefix="") is None


@pytest.mark.parametrize(
    "key", [f"tmp/{ITEM}", f"tmp/{str(ITEM).upper()}.pdf", f"tmp/{ITEM.hex}.pdf", "tmp/x.pdf"]
)
def test_tmp_keys_out_of_shape_parse_to_none(key: str) -> None:
    assert parse_upload_tmp_key(key, prefix="") is None


# --- 列物件 -------------------------------------------------------------------------------------


def test_listing_an_area_returns_only_its_keys_in_order_with_times(store: ObjectStore) -> None:
    keys = {
        "tmp": upload_tmp_key(OTHER, prefix=""),
        "tmp2": upload_tmp_key(ITEM, prefix=""),
        "pdf": stored_pdf_key(OWNER, ITEM, prefix=""),
        "bench_tmp": upload_tmp_key(ITEM, prefix="bench/"),
        "bench_pdf": stored_pdf_key(OWNER, ITEM, prefix="bench/"),
        "raw": "raw/openalex/x.json.gz",
        "backup": "backup/x.age",
    }
    for key in keys.values():
        _put(store, key)

    tmp = store.list_objects("tmp/")
    assert [listed.key for listed in tmp] == sorted([keys["tmp"], keys["tmp2"]])
    assert all(listed.last_modified.tzinfo is not None for listed in tmp)
    assert [listed.key for listed in store.list_objects("pdf/")] == [keys["pdf"]]
    assert [listed.key for listed in store.list_objects("bench/tmp/")] == [keys["bench_tmp"]]
    assert [listed.key for listed in store.list_objects("bench/pdf/")] == [keys["bench_pdf"]]


@pytest.mark.parametrize("area", ["", "bench/", "raw/", "backup/", "tmp", "a/b/tmp/"])
def test_listing_refuses_other_areas(store: ObjectStore, area: str) -> None:
    with pytest.raises(ValueError, match="兩區"):
        store.list_objects(area)


def test_s3_listing_sends_nothing_for_other_areas_and_one_request_per_page(
    s3_store: S3ObjectStore,
) -> None:
    operations = _record_operations(s3_store)
    with pytest.raises(ValueError, match="兩區"):
        s3_store.list_objects("raw/")
    assert operations == []
    s3_store.list_objects("tmp/")
    assert operations == ["ListObjectsV2"]


def test_s3_listing_follows_the_continuation_token(s3_store: S3ObjectStore) -> None:
    pages = [
        {
            "Contents": [{"Key": "tmp/b.pdf", "LastModified": NOW}],
            "IsTruncated": True,
            "NextContinuationToken": "next-page",
        },
        {"Contents": [{"Key": "tmp/a.pdf", "LastModified": NOW}], "IsTruncated": False},
    ]
    calls: list[dict[str, Any]] = []

    def listed(**kwargs: Any) -> dict[str, Any]:
        calls.append(kwargs)
        return pages[len(calls) - 1]

    s3_store._client.list_objects_v2 = listed

    found = s3_store.list_objects("tmp/")

    assert [entry.key for entry in found] == ["tmp/a.pdf", "tmp/b.pdf"]
    assert [call.get("ContinuationToken") for call in calls] == [None, "next-page"]
    assert all(call["Prefix"] == "tmp/" for call in calls)


# --- 沒完成的分段上傳 ---------------------------------------------------------------------------


def test_an_interrupted_multipart_upload_is_listed_until_aborted(store: ObjectStore) -> None:
    key = upload_tmp_key(ITEM, prefix="")
    bench_key = upload_tmp_key(OTHER, prefix="bench/")
    upload_id = _start_upload(store, key)
    _start_upload(store, bench_key)

    pending = store.list_pending_uploads("tmp/")
    assert [(entry.key, entry.upload_id) for entry in pending] == [(key, upload_id)]
    assert pending[0].initiated.tzinfo is not None
    assert [entry.key for entry in store.list_pending_uploads("bench/tmp/")] == [bench_key]
    assert store.list_objects("tmp/") == []

    store.abort_pending_upload(key, upload_id)
    assert store.list_pending_uploads("tmp/") == []
    store.abort_pending_upload(key, upload_id)  # 已經不在不算錯
    assert [entry.key for entry in store.list_pending_uploads("bench/tmp/")] == [bench_key]


@pytest.mark.parametrize("area", ["pdf/", "bench/pdf/", "backup/", ""])
def test_pending_uploads_are_listed_only_in_the_tmp_area(store: ObjectStore, area: str) -> None:
    with pytest.raises(ValueError, match="暫存區"):
        store.list_pending_uploads(area)


@pytest.mark.parametrize(
    "key", [stored_pdf_key(OWNER, ITEM, prefix=""), "backup/2026-12-19.age", "tmp/x.pdf"]
)
def test_aborting_refuses_keys_outside_the_tmp_area(store: ObjectStore, key: str) -> None:
    with pytest.raises(ValueError, match="暫存區"):
        store.abort_pending_upload(key, "upload-1")


def test_s3_abort_sends_nothing_for_other_keys(s3_store: S3ObjectStore) -> None:
    operations = _record_operations(s3_store)
    with pytest.raises(ValueError, match="暫存區"):
        s3_store.abort_pending_upload("backup/2026-12-19.age", "upload-1")
    with pytest.raises(ValueError, match="暫存區"):
        s3_store.list_pending_uploads("backup/")
    assert operations == []


def test_s3_abort_does_not_swallow_other_errors(s3_store: S3ObjectStore) -> None:
    def denied(**_kwargs: Any) -> None:
        raise ClientError({"Error": {"Code": "AccessDenied"}}, "AbortMultipartUpload")

    s3_store._client.abort_multipart_upload = denied
    with pytest.raises(ClientError):
        s3_store.abort_pending_upload(upload_tmp_key(ITEM, prefix=""), "upload-1")


def test_s3_pending_uploads_follow_the_markers(s3_store: S3ObjectStore) -> None:
    pages = [
        {
            "Uploads": [{"Key": "tmp/a.pdf", "UploadId": "u1", "Initiated": NOW}],
            "IsTruncated": True,
            "NextKeyMarker": "tmp/a.pdf",
            "NextUploadIdMarker": "u1",
        },
        {
            "Uploads": [{"Key": "tmp/b.pdf", "UploadId": "u2", "Initiated": NOW}],
            "IsTruncated": False,
        },
    ]
    calls: list[dict[str, Any]] = []

    def listed(**kwargs: Any) -> dict[str, Any]:
        calls.append(kwargs)
        return pages[len(calls) - 1]

    s3_store._client.list_multipart_uploads = listed

    found = s3_store.list_pending_uploads("tmp/")

    assert [(entry.key, entry.upload_id) for entry in found] == [
        ("tmp/a.pdf", "u1"),
        ("tmp/b.pdf", "u2"),
    ]
    assert [(call.get("KeyMarker"), call.get("UploadIdMarker")) for call in calls] == [
        (None, None),
        ("tmp/a.pdf", "u1"),
    ]


def test_the_fake_records_modified_times_listings_and_aborts() -> None:
    times = iter([NOW, NOW + timedelta(minutes=5)])
    fake = FakeObjectStore(clock=lambda: next(times))
    key = upload_tmp_key(ITEM, prefix="")
    fake.put(key, b"%PDF-1.7 x", content_type="application/pdf")
    fake.copy(key, stored_pdf_key(OWNER, ITEM, prefix=""))
    assert fake.modified == {key: NOW, stored_pdf_key(OWNER, ITEM, prefix=""): NOW + 5 * MINUTE}
    fake.discard_tmp(key)
    assert key not in fake.modified
    fake.list_objects("pdf/")
    assert fake.listings == ["pdf/"]


MINUTE = timedelta(minutes=1)


# --- 清理的純規則 -------------------------------------------------------------------------------


def _state(status: UploadStatus, *, stored: bool, released: bool = False) -> UploadItemState:
    return UploadItemState(
        id=ITEM,
        owner_id=OWNER,
        declared=True,
        status=status,
        prior_status=None,
        stored_at=NOW if stored else None,
        released_at=NOW if released else None,
    )


@pytest.mark.parametrize("status", list(UploadStatus))
@pytest.mark.parametrize("stored", [False, True])
def test_only_unread_unstored_items_expire_with_their_tmp(
    status: UploadStatus, stored: bool
) -> None:
    released = status in TERMINAL_STATUSES
    expected = (
        status in {UploadStatus.RECEIVED, UploadStatus.IDENTIFYING, UploadStatus.FAILED}
        and not stored
    )
    assert expires_with_tmp(_state(status, stored=stored, released=released)) is expected


def test_the_tmp_expiring_statuses_are_the_three_from_the_adr() -> None:
    expected = {UploadStatus.RECEIVED, UploadStatus.IDENTIFYING, UploadStatus.FAILED}
    assert expected == TMP_EXPIRING_STATUSES


def _item(
    status: UploadStatus,
    *,
    stored: bool = True,
    started: datetime | None = NOW,
    released: bool = False,
) -> UploadItem:
    return UploadItem(
        id=ITEM,
        batch_id=OTHER,
        owner_id=OWNER,
        status=status,
        prior_status=UploadStatus.IDENTIFYING,
        sha256="a" * 64,
        size_bytes=1,
        original_filename="x.pdf",
        doi=None,
        title=None,
        page_count=None,
        stored_at=NOW if stored else None,
        released_at=NOW if released else None,
        tmp_deleted_at=None,
        retention_started_at=started,
        status_changed_at=NOW,
        created_at=NOW,
        paper_id=None,
        manual_reason=None,
    )


@pytest.mark.parametrize(
    ("item", "declared", "cutoff", "expected"),
    [
        (_item(UploadStatus.FAILED), True, NOW, True),
        (_item(UploadStatus.FAILED), True, NOW + MINUTE, True),
        (_item(UploadStatus.FAILED), True, NOW - MINUTE, False),
        (_item(UploadStatus.FAILED), False, NOW + MINUTE, False),
        (_item(UploadStatus.FAILED, stored=False), True, NOW + MINUTE, False),
        (_item(UploadStatus.FAILED, started=None), True, NOW + MINUTE, False),
        (_item(UploadStatus.REPLACE_CONFIRM), True, NOW + MINUTE, True),
        (_item(UploadStatus.REPLACE_CONFIRM), True, NOW - MINUTE, False),
        (_item(UploadStatus.NEEDS_MANUAL), True, NOW + MINUTE, False),
        (_item(UploadStatus.EXPIRED, released=True), True, NOW + MINUTE, False),
    ],
    ids=[
        "failed-at-cutoff",
        "failed-past",
        "failed-not-yet",
        "failed-undeclared",
        "failed-unstored",
        "failed-no-start",
        "replace-past",
        "replace-not-yet",
        "needs-manual",
        "expired",
    ],
)
def test_retention_expires_only_stored_failures_and_waiting_replacements(
    item: UploadItem, declared: bool, cutoff: datetime, expected: bool
) -> None:
    assert retention_expired(item, declared=declared, cutoff=cutoff) is expected


def test_the_purge_settings_default_to_the_values_in_the_yaml() -> None:
    loaded = load_uploads_config()
    names = (
        "purge_tmp_after_minutes",
        "purge_pdf_after_minutes",
        "purge_max_unwanted_pdfs",
        "retention_days",
    )
    defaults = UploadsConfig.model_fields
    assert {name: defaults[name].default for name in names} == {
        name: getattr(loaded, name) for name in names
    }
    assert (loaded.purge_tmp_after_minutes, loaded.purge_pdf_after_minutes) == (60, 60)
    assert (loaded.purge_max_unwanted_pdfs, loaded.retention_days) == (20, 7)


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("purge_tmp_after_minutes", 59),
        ("purge_pdf_after_minutes", 59),
        ("purge_tmp_after_minutes", 24 * 60 + 1),
        ("purge_max_unwanted_pdfs", 0),
        ("retention_days", 0),
    ],
)
def test_the_purge_settings_refuse_values_that_would_drop_a_protection(
    name: str, value: int
) -> None:
    raw = load_uploads_config().model_dump() | {name: value}
    with pytest.raises(ValueError, match=name):
        UploadsConfig.model_validate(raw)
