"""定時清理用到的物件儲存方法與鍵（Story 6.6），S3 adapter 對 moto、替身各一組；再加清理的純規則：

- `list_objects`：只列給的那一區（`<前綴>tmp/`、`<前綴>pdf/`），照鍵排序、帶最後修改時間；試用環境
  （空前綴）列不到 `bench/`，量測環境（`bench/`）列不到試用環境的物件；其他區丟 `ValueError`、不送
  請求；沒列完的一頁一頁接著列。
- `list_pending_uploads`／`abort_pending_upload`：只在暫存區；收到一半的分段上傳列得到、
  中止後列不到；中止一個不在的不算錯；暫存區底下檔名不合格式的也中止得了；別的鍵（含備份、保留的
  區域當前綴）丟 `ValueError`、不送請求。沒列完卻沒給記號的回應丟錯（不會一直重列）。
- `discard_tmp_leftover`：只刪暫存區底下的鍵（含檔名不合格式的），`pdf/` 與其他區丟 `ValueError`、
  不送請求。
- 鍵的拆解：形狀不對、前綴不是這一個回 None。
- `expires_with_tmp`、`retention_expired` 的每一種情況；設定的預設值和 `config/uploads.yaml` 一樣；
  暫存區的 60 分鐘不能經設定放寬；`purge-tmp` 的心跳網址從 `RADAR_HEARTBEAT_URL_PURGE_TMP` 來。
"""

import uuid
from collections.abc import Iterator
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from botocore.exceptions import (
    ClientError,
    EndpointConnectionError,
    NoCredentialsError,
    ParamValidationError,
    SSLError,
)

from radar.adapters.fake import FakeObjectStore
from radar.adapters.object_store import ObjectStoreUnavailableError, S3ObjectStore
from radar.config import ConfigError, heartbeat_urls, load_settings, load_uploads_config
from radar.domain.jobs import PURGE_TMP
from radar.domain.storage_keys import (
    PendingUpload,
    is_upload_area,
    is_upload_tmp_area,
    is_upload_tmp_area_key,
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
    UPLOAD_TMP_PURGE_MINUTES,
    UploadItem,
    UploadItemState,
    UploadsConfig,
    UploadStatus,
    expires_with_tmp,
    retention_expired,
)
from radar.ports import ObjectStore
from radar.services.uploads import discard_upload_tmp
from tests.unit.test_config import DB_URL, HEARTBEAT_URL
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
    for bad in ("tmp/", "pdf/", "raw/", "backup/", "Bench/", "a/b/", "bench"):
        with pytest.raises(ValueError, match="前綴"):
            upload_tmp_area(bad)
        with pytest.raises(ValueError, match="前綴"):
            stored_pdf_area(bad)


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


@pytest.mark.parametrize(
    ("key", "inside"),
    [
        ("tmp/x.pdf", True),
        ("tmp/", True),
        (f"tmp/{ITEM}", True),
        ("tmp/tmp/x", True),
        ("bench/tmp/x.pdf", True),
        (f"bench/tmp/{ITEM}.pdf", True),
        (f"pdf/{OWNER}/{ITEM}.pdf", False),
        (f"bench/pdf/{OWNER}/{ITEM}.pdf", False),
        ("raw/tmp/x.pdf", False),
        ("pdf/tmp/x.pdf", False),
        ("backup/tmp/x.pdf", False),
        ("a/b/tmp/x.pdf", False),
        ("Bench/tmp/x.pdf", False),
        ("/tmp/x.pdf", False),
        ("tmp", False),
        ("backup/2026-12-19.age", False),
        ("", False),
    ],
)
def test_the_tmp_area_guard_takes_any_key_under_a_valid_prefix(key: str, inside: bool) -> None:
    # 定時清理刪暫存區底下不合格式的物件、中止不合格式的分段上傳時的守門：`<前綴>tmp/` 底下的都收；
    # pdf/、raw/、backup/ 與保留的區域當前綴的不收。
    assert is_upload_tmp_area_key(key) is inside


def test_the_tmp_area_guard_refuses_non_strings() -> None:
    assert not is_upload_tmp_area_key(b"tmp/x.pdf")  # type: ignore[arg-type]
    assert not is_upload_tmp_area_key(None)  # type: ignore[arg-type]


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


def test_s3_listing_that_says_truncated_without_a_token_fails(s3_store: S3ObjectStore) -> None:
    # 說沒列完卻沒給續傳記號：當成物件儲存出錯（不會悄悄只列一半、也不會從頭一直重列）。
    calls: list[dict[str, Any]] = []

    def listed(**kwargs: Any) -> dict[str, Any]:
        calls.append(kwargs)
        return {"Contents": [{"Key": "tmp/a.pdf", "LastModified": NOW}], "IsTruncated": True}

    s3_store._client.list_objects_v2 = listed

    with pytest.raises(ObjectStoreUnavailableError):
        s3_store.list_objects("tmp/")
    assert len(calls) == 1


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


def test_a_prefixed_multipart_upload_is_aborted_under_its_own_prefix(store: ObjectStore) -> None:
    key = upload_tmp_key(ITEM, prefix="")
    bench_key = upload_tmp_key(OTHER, prefix="bench/")
    upload_id = _start_upload(store, key)
    bench_upload_id = _start_upload(store, bench_key)

    store.abort_pending_upload(bench_key, bench_upload_id)

    assert store.list_pending_uploads("bench/tmp/") == []
    assert [(entry.key, entry.upload_id) for entry in store.list_pending_uploads("tmp/")] == [
        (key, upload_id)
    ]


def test_a_multipart_upload_with_a_key_out_of_shape_is_aborted(store: ObjectStore) -> None:
    # epics 6.6「一律中止」：暫存區底下檔名不合格式的分段上傳也中止得了。
    key = "bench/tmp/odd-name.bin"
    upload_id = _start_upload(store, key)

    store.abort_pending_upload(key, upload_id)

    assert store.list_pending_uploads("bench/tmp/") == []


@pytest.mark.parametrize("area", ["pdf/", "bench/pdf/", "backup/", ""])
def test_pending_uploads_are_listed_only_in_the_tmp_area(store: ObjectStore, area: str) -> None:
    with pytest.raises(ValueError, match="暫存區"):
        store.list_pending_uploads(area)


_OUTSIDE_TMP = [
    stored_pdf_key(OWNER, ITEM, prefix=""),
    stored_pdf_key(OWNER, ITEM, prefix="bench/"),
    "backup/2026-12-19.age",
    "raw/tmp/x.pdf",
    "pdf/tmp/x.pdf",
    "backup/tmp/x.pdf",
    "a/b/tmp/x.pdf",
    "Bench/tmp/x.pdf",
]


@pytest.mark.parametrize("key", _OUTSIDE_TMP)
def test_aborting_refuses_keys_outside_the_tmp_area(store: ObjectStore, key: str) -> None:
    with pytest.raises(ValueError, match="暫存區"):
        store.abort_pending_upload(key, "upload-1")


@pytest.mark.parametrize("key", _OUTSIDE_TMP)
def test_discarding_a_leftover_refuses_keys_outside_the_tmp_area(
    store: ObjectStore, key: str
) -> None:
    _put(store, key)
    with pytest.raises(ValueError, match="暫存區"):
        store.discard_tmp_leftover(key)
    assert store.get(key) == b"%PDF-1.7 x"


@pytest.mark.parametrize("key", ["tmp/odd-name.pdf", "bench/tmp/x", f"bench/tmp/{ITEM}"])
def test_discarding_a_leftover_removes_any_key_under_the_tmp_area(
    store: ObjectStore, key: str
) -> None:
    kept = stored_pdf_key(OWNER, ITEM, prefix="bench/")
    _put(store, key)
    _put(store, kept)

    store.discard_tmp_leftover(key)
    store.discard_tmp_leftover(key)  # 已經不在不算錯

    assert store.list_objects(key[: key.index("tmp/") + len("tmp/")]) == []
    assert store.get(kept) == b"%PDF-1.7 x"


def test_s3_discarding_a_leftover_sends_nothing_for_other_keys(s3_store: S3ObjectStore) -> None:
    operations = _record_operations(s3_store)
    for key in _OUTSIDE_TMP:
        with pytest.raises(ValueError, match="暫存區"):
            s3_store.discard_tmp_leftover(key)
    assert operations == []
    s3_store.discard_tmp_leftover("tmp/odd-name.pdf")
    assert operations == ["DeleteObject"]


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
    assert all(call["Prefix"] == "tmp/" for call in calls)


def test_s3_pending_uploads_that_say_truncated_without_a_marker_fail(
    s3_store: S3ObjectStore,
) -> None:
    # 說沒列完卻沒給下一頁的記號：以前會從頭一直重列；改成當成物件儲存出錯。
    calls: list[dict[str, Any]] = []

    def listed(**kwargs: Any) -> dict[str, Any]:
        calls.append(kwargs)
        if len(calls) > 1:
            raise AssertionError("沒有記號卻又從頭列了一次")
        return {
            "Uploads": [{"Key": "tmp/a.pdf", "UploadId": "u1", "Initiated": NOW}],
            "IsTruncated": True,
        }

    s3_store._client.list_multipart_uploads = listed

    with pytest.raises(ObjectStoreUnavailableError):
        s3_store.list_pending_uploads("tmp/")
    assert len(calls) == 1


@pytest.mark.parametrize(
    ("error", "expected"),
    [
        (ClientError({"Error": {"Code": "AccessDenied"}}, "DeleteObject"), True),
        (EndpointConnectionError(endpoint_url="test-endpoint"), True),
        (ObjectStoreUnavailableError("EndpointConnectionError"), True),
        (ValueError("只能刪暫存區的物件"), False),
        (RuntimeError("程式錯誤"), False),
        (TimeoutError("不是 botocore 的"), False),
        (ParamValidationError(report="測試：參數不合規"), False),
        (ObjectStoreUnavailableError("ParamValidationError", retried=False, access=False), False),
    ],
    ids=[
        "client-error",
        "botocore-error",
        "unavailable",
        "value-error",
        "runtime",
        "os-error",
        "param-validation",
        "unavailable-not-access",
    ],
)
def test_s3_store_errors_are_only_its_own_access_errors(error: Exception, expected: bool) -> None:
    # 第二輪修正（Codex R4）：清理只把這些當成「物件儲存暫時出錯、記一筆接著做」，其他整輪停下。
    # 第三輪（Codex R2）：送出前就發現的參數錯誤是程式錯誤，不算。
    assert S3ObjectStore.is_store_error(error) is expected


@pytest.mark.parametrize(
    ("error", "counted"),
    [
        (ParamValidationError(report="測試：參數不合規"), False),
        (NoCredentialsError(), False),
        (SSLError(endpoint_url="test-endpoint", error="測試"), True),
        (EndpointConnectionError(endpoint_url="test-endpoint"), True),
        (ClientError({"Error": {"Code": "AccessDenied"}}, "DeleteObject"), True),
    ],
    ids=["param-validation", "no-credentials", "ssl", "endpoint-connection", "access-denied"],
)
def test_s3_errors_from_a_real_call_count_only_when_they_are_access_errors(
    s3_store: S3ObjectStore, error: Exception, counted: bool
) -> None:
    # 第三輪修正（Codex R2）：經過重試那一層換過之後再分類。參數不合規、沒有金鑰是程式或設定的錯
    # （清理整輪停下）；連線、SSL、錯誤回應才是物件儲存的存取錯誤（記一筆接著做）。
    def failing(**_kwargs: Any) -> Any:
        raise error

    s3_store._client.delete_object = failing

    with pytest.raises((ObjectStoreUnavailableError, ClientError)) as raised:
        s3_store.discard_tmp_leftover("tmp/odd.pdf")

    assert S3ObjectStore.is_store_error(raised.value) is counted


@pytest.mark.parametrize(
    ("error", "expected"),
    [
        (TimeoutError("暫時連不上"), True),
        (ConnectionError("暫時連不上"), True),
        (RuntimeError("程式錯誤"), False),
        (ValueError("只能刪暫存區的物件"), False),
    ],
)
def test_the_fake_store_errors_are_os_errors(error: Exception, expected: bool) -> None:
    assert FakeObjectStore.is_store_error(error) is expected


def test_the_fake_records_modified_times_listings_and_aborts() -> None:
    times = iter([NOW, NOW + timedelta(minutes=5), NOW + timedelta(minutes=9)])
    fake = FakeObjectStore(clock=lambda: next(times))
    key = upload_tmp_key(ITEM, prefix="")
    fake.put(key, b"%PDF-1.7 x", content_type="application/pdf")
    fake.copy(key, stored_pdf_key(OWNER, ITEM, prefix=""))
    assert fake.modified == {key: NOW, stored_pdf_key(OWNER, ITEM, prefix=""): NOW + 5 * MINUTE}
    fake.discard_tmp(key)
    assert key not in fake.modified
    fake.list_objects("pdf/")
    assert fake.listings == ["pdf/"]
    pending_key = upload_tmp_key(OTHER, prefix="")
    upload_id = fake.start_pending_upload(pending_key, initiated=NOW)
    assert fake.pending_uploads == {(pending_key, upload_id): NOW}
    assert fake.list_pending_uploads("tmp/") == [
        PendingUpload(key=pending_key, upload_id=upload_id, initiated=NOW)
    ]
    assert fake.listings == ["pdf/", "tmp/"]
    fake.abort_pending_upload(pending_key, upload_id)
    assert fake.aborts == [(pending_key, upload_id)]
    assert fake.pending_uploads == {}
    fake.put("tmp/odd.pdf", b"x", content_type="application/pdf")
    fake.discard_tmp_leftover("tmp/odd.pdf")
    assert fake.discards == [key, "tmp/odd.pdf"]
    assert "tmp/odd.pdf" not in fake.modified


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


@pytest.mark.parametrize("status", sorted(TMP_EXPIRING_STATUSES))
@pytest.mark.parametrize("declared", [False, True])
def test_a_released_item_never_expires_with_its_tmp_and_the_declaration_does_not_matter(
    status: UploadStatus, declared: bool
) -> None:
    state = _state(status, stored=False)
    assert expires_with_tmp(replace(state, declared=declared))
    assert not expires_with_tmp(replace(state, declared=declared, released_at=NOW))
    assert not expires_with_tmp(replace(state, declared=declared, stored_at=NOW))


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
        (_item(UploadStatus.FAILED, released=True), True, NOW + MINUTE, False),
        (_item(UploadStatus.REPLACE_CONFIRM), True, NOW, True),
        (_item(UploadStatus.REPLACE_CONFIRM), True, NOW + MINUTE, True),
        (_item(UploadStatus.REPLACE_CONFIRM), True, NOW - MINUTE, False),
        (_item(UploadStatus.REPLACE_CONFIRM, started=None), True, NOW + MINUTE, False),
        (_item(UploadStatus.REPLACE_CONFIRM, released=True), True, NOW + MINUTE, False),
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
        "failed-released",
        "replace-at-cutoff",
        "replace-past",
        "replace-not-yet",
        "replace-no-start",
        "replace-released",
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
    names = ("purge_pdf_after_minutes", "purge_max_unwanted_pdfs", "retention_days")
    defaults = UploadsConfig.model_fields
    assert {name: defaults[name].default for name in names} == {
        name: getattr(loaded, name) for name in names
    }
    assert loaded.purge_pdf_after_minutes == 60
    assert (loaded.purge_max_unwanted_pdfs, loaded.retention_days) == (20, 7)
    assert UPLOAD_TMP_PURGE_MINUTES == 60


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("purge_pdf_after_minutes", 59),
        ("purge_pdf_after_minutes", 24 * 60 + 1),
        ("purge_max_unwanted_pdfs", 0),
        ("purge_max_unwanted_pdfs", 1001),
        ("retention_days", 0),
        ("retention_days", 366),
        # 收一份最多 30 分鐘：暫存區放滿 60 分鐘就清，收完之後至少留 30 分鐘給辨認工作讀。
        ("receive_total_seconds", 1801),
    ],
)
def test_the_purge_settings_refuse_values_that_would_drop_a_protection(
    name: str, value: int
) -> None:
    raw = load_uploads_config().model_dump() | {name: value}
    with pytest.raises(ValueError, match=name):
        UploadsConfig.model_validate(raw)


@pytest.mark.parametrize("minutes", [60, 120, 24 * 60])
def test_the_tmp_purge_time_cannot_be_set_at_all(minutes: int) -> None:
    # 暫存區的 60 分鐘是固定的：設定檔與設定類別都不收（多出來的鍵一律拒絕），放寬不了。
    raw = load_uploads_config().model_dump() | {"purge_tmp_after_minutes": minutes}
    with pytest.raises(ValueError, match="purge_tmp_after_minutes"):
        UploadsConfig.model_validate(raw)


def test_the_yaml_cannot_loosen_the_tmp_purge_time(tmp_path: Path) -> None:
    base = (Path("config") / "uploads.yaml").read_text(encoding="utf-8")
    assert "purge_tmp_after_minutes" not in base
    (tmp_path / "uploads.yaml").write_text(
        base + "\npurge_tmp_after_minutes: 1440\n", encoding="utf-8"
    )
    with pytest.raises(ConfigError):
        load_uploads_config({"RADAR_CONFIG_DIR": str(tmp_path)})


def test_the_purge_heartbeat_comes_from_its_own_setting() -> None:
    # Codex 8：worker 的心跳照排程名稱對網址；purge-tmp 對到 RADAR_HEARTBEAT_URL_PURGE_TMP。
    settings = load_settings(
        {"DATABASE_URL": DB_URL, "RADAR_HEARTBEAT_URL_PURGE_TMP": HEARTBEAT_URL}
    )
    assert PURGE_TMP.check == "purge-tmp"
    assert heartbeat_urls(settings) == {"purge-tmp": HEARTBEAT_URL}


# --- 刪暫存區不合格式的物件只經 discard_upload_tmp ---------------------------------------------


@pytest.mark.parametrize(
    ("prefix", "key"),
    [
        ("bench/", "tmp/odd.pdf"),
        ("", "bench/tmp/odd.pdf"),
        ("bench/", f"bench/pdf/{OWNER}/{ITEM}.pdf"),
        ("", f"pdf/{OWNER}/{ITEM}.pdf"),
        ("", "raw/tmp/odd.pdf"),
    ],
)
def test_discard_upload_tmp_refuses_a_leftover_outside_its_own_tmp_area(
    prefix: str, key: str
) -> None:
    # 只刪這個前綴的暫存區底下的：別的前綴的暫存區、保存的 PDF、其他區一律 ValueError、不送請求。
    fake = FakeObjectStore()
    fake.put(key, b"%PDF-1.7 x", content_type="application/pdf")
    with pytest.raises(ValueError, match="暫存區"):
        discard_upload_tmp(fake, prefix=prefix, leftover_key=key)
    assert key in fake.objects
    assert fake.discards == []


def test_discard_upload_tmp_takes_exactly_one_of_the_two() -> None:
    fake = FakeObjectStore()
    with pytest.raises(ValueError, match="剛好給一個"):
        discard_upload_tmp(fake, prefix="")
    with pytest.raises(ValueError, match="剛好給一個"):
        discard_upload_tmp(fake, prefix="", item_id=ITEM, leftover_key="tmp/odd.pdf")
    assert fake.discards == []


def test_discard_upload_tmp_removes_a_leftover_and_reports_a_failure() -> None:
    fake = FakeObjectStore()
    fake.put("bench/tmp/odd.pdf", b"x", content_type="application/pdf")
    assert discard_upload_tmp(fake, prefix="bench/", leftover_key="bench/tmp/odd.pdf")
    assert fake.discards == ["bench/tmp/odd.pdf"]

    class Broken(FakeObjectStore):
        def discard_tmp_leftover(self, key: str) -> None:
            raise TimeoutError("暫時連不上")

    assert not discard_upload_tmp(Broken(), prefix="", leftover_key="tmp/odd.pdf")
