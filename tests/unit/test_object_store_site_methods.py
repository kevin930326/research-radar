"""物件儲存給公開站用的四個方法（`*_site_object*`）：S3 adapter 對 moto、替身各跑一組。

- 只收示範站的鍵（`data/manifest.json` 與認得的資料檔），別的鍵丟 `ValueError`、不送任何請求；
  移除不收 `data/manifest.json`。
- 列出會一頁一頁接著列，不認得的鍵不會讓整次失敗。
- 只有「沒有這個物件」是 `ObjectNotFoundError`；bucket 不存在、沒有權限、逾時都是
  `DemoSiteStoreError`，只帶錯誤碼或類別，不帶端點、bucket 名稱，也不串原本的例外。
"""

from collections.abc import Callable, Iterator
from typing import Any

import pytest
from botocore.exceptions import ClientError, EndpointConnectionError, ReadTimeoutError
from moto import mock_aws

from radar.adapters.fake import FakeObjectStore
from radar.adapters.object_store import S3ObjectStore, create_s3_client
from radar.domain.demo_site import DEMO_SITE_MANIFEST_KEY, DemoSiteStoreError
from radar.domain.storage_keys import ObjectNotFoundError
from radar.ports import ObjectStore

BUCKET = "test-public-bucket"
ENDPOINT = "https://hidden.example.org"
HOME = "data/12-3/home.json"
NOT_SITE_KEYS = [
    "openalex/works/1.json",
    "backups/db.age",
    "data/12-3/unknown.json",
    "data/../pdf-area/x",
    "12-3/home.json",
]


def _s3(client: Any, *, bucket: str = BUCKET, attempts: int = 1) -> S3ObjectStore:
    return S3ObjectStore(
        client, bucket, attempts=attempts, wait_initial=0, wait_max=0, wait_jitter=0
    )


@pytest.fixture
def client() -> Iterator[Any]:
    with mock_aws():
        client: Any = create_s3_client(
            endpoint_url="https://s3.us-east-1.amazonaws.com",
            region="us-east-1",
            access_key_id="test-access-key",
            secret_access_key="test-secret-key",
            timeout=5,
        )
        client.create_bucket(Bucket=BUCKET)
        yield client


@pytest.fixture(params=["s3", "fake"])
def store(request: pytest.FixtureRequest) -> ObjectStore:
    if request.param == "fake":
        return FakeObjectStore()
    return _s3(request.getfixturevalue("client"))


def test_write_read_list_and_remove(store: ObjectStore) -> None:
    store.write_site_object(HOME, b"{}")
    store.write_site_object(DEMO_SITE_MANIFEST_KEY, b'{"a":1}')
    store.write_site_object(DEMO_SITE_MANIFEST_KEY, b'{"a":2}')  # manifest 可以蓋

    assert store.read_site_object(HOME) == b"{}"
    assert store.read_site_object(DEMO_SITE_MANIFEST_KEY) == b'{"a":2}'
    assert store.list_site_objects() == [HOME, DEMO_SITE_MANIFEST_KEY]

    store.remove_site_object(HOME)
    store.remove_site_object(HOME)  # 已經不在不算錯

    assert store.list_site_objects() == [DEMO_SITE_MANIFEST_KEY]


def test_list_returns_only_data_and_keeps_unknown_keys(store: ObjectStore) -> None:
    for key in ("data/notes.txt", HOME, "backups/db.age", "database.json"):
        store.put(key, b"x", content_type="text/plain")

    assert store.list_site_objects() == [HOME, "data/notes.txt"]


def test_a_missing_object_is_not_found(store: ObjectStore) -> None:
    with pytest.raises(ObjectNotFoundError):
        store.read_site_object(HOME)


@pytest.mark.parametrize("key", NOT_SITE_KEYS)
def test_other_keys_are_refused(store: ObjectStore, key: str) -> None:
    store.put(key, b"private", content_type="text/plain")

    with pytest.raises(ValueError, match="不是示範站的物件"):
        store.read_site_object(key)
    with pytest.raises(ValueError, match="不是示範站的物件"):
        store.write_site_object(key, b"x")
    with pytest.raises(ValueError, match="只能移除示範站某一次匯出的資料檔"):
        store.remove_site_object(key)

    assert store.get(key) == b"private"


def test_the_manifest_cannot_be_removed(store: ObjectStore) -> None:
    store.write_site_object(DEMO_SITE_MANIFEST_KEY, b"{}")

    with pytest.raises(ValueError, match="只能移除示範站某一次匯出的資料檔"):
        store.remove_site_object(DEMO_SITE_MANIFEST_KEY)

    assert store.read_site_object(DEMO_SITE_MANIFEST_KEY) == b"{}"


def test_s3_objects_are_json(client: Any) -> None:
    _s3(client).write_site_object(HOME, b"{}")

    assert client.head_object(Bucket=BUCKET, Key=HOME)["ContentType"] == "application/json"


# --- 只有 S3：錯誤、分頁、不送請求 ---------------------------------------------------------------


class _ScriptedClient:
    """每個請求丟給的錯誤；列出時一頁一頁回給的內容。記下每個請求與參數。"""

    def __init__(
        self, *, errors: list[Exception] | None = None, pages: list[dict[str, Any]] | None = None
    ) -> None:
        self.errors = errors or []
        self.pages = pages or []
        self.calls: list[tuple[str, dict[str, Any]]] = []

    def _request(self, name: str, kwargs: dict[str, Any]) -> dict[str, Any]:
        self.calls.append((name, kwargs))
        if self.errors:
            raise self.errors.pop(0)
        return self.pages.pop(0) if name == "list_objects_v2" else {}

    def get_object(self, **kwargs: Any) -> dict[str, Any]:
        return self._request("get_object", kwargs)

    def put_object(self, **kwargs: Any) -> dict[str, Any]:
        return self._request("put_object", kwargs)

    def delete_object(self, **kwargs: Any) -> dict[str, Any]:
        return self._request("delete_object", kwargs)

    def list_objects_v2(self, **kwargs: Any) -> dict[str, Any]:
        return self._request("list_objects_v2", kwargs)


def _client_error(code: str) -> ClientError:
    return ClientError({"Error": {"Code": code, "Message": f"{BUCKET} at {ENDPOINT}"}}, "Op")


OPERATIONS: dict[str, Callable[[ObjectStore], object]] = {
    "list": lambda store: store.list_site_objects(),
    "read": lambda store: store.read_site_object(HOME),
    "write": lambda store: store.write_site_object(HOME, b"{}"),
    "remove": lambda store: store.remove_site_object(HOME),
}


@pytest.mark.parametrize("operation", OPERATIONS)
@pytest.mark.parametrize(
    ("error", "error_type"),
    [
        (_client_error("AccessDenied"), "AccessDenied"),
        (_client_error("NoSuchBucket"), "NoSuchBucket"),
        (_client_error("503"), "503"),
        (_client_error(f"see {ENDPOINT}"), "ClientError"),
        # 看起來像一個字，但可能是 bucket 名稱或帳號編號：只寫類別。
        (_client_error("testpublicbucket"), "ClientError"),
        (_client_error("Bucket1"), "ClientError"),
        (_client_error("0123456789abcdef0123456789abcdef"), "ClientError"),
        (_client_error("12345"), "ClientError"),
        (ReadTimeoutError(endpoint_url=ENDPOINT), "ReadTimeoutError"),
        (EndpointConnectionError(endpoint_url=ENDPOINT), "EndpointConnectionError"),
    ],
    ids=[
        "denied",
        "no-bucket",
        "status",
        "sentence",
        "bucket-name",
        "letters-and-digits",
        "hex-id",
        "long-number",
        "timeout",
        "unreachable",
    ],
)
def test_s3_errors_carry_only_the_code_or_class(
    operation: str, error: Exception, error_type: str
) -> None:
    store = _s3(_ScriptedClient(errors=[error]))

    with pytest.raises(DemoSiteStoreError) as caught:
        OPERATIONS[operation](store)

    assert caught.value.error_type == error_type
    assert caught.value.__cause__ is None
    assert caught.value.__context__ is None
    assert "hidden" not in str(caught.value)
    assert BUCKET not in str(caught.value)


def test_s3_missing_bucket_is_an_error_not_an_empty_site(client: Any) -> None:
    # 填錯 bucket 名稱時不能當成「公開站還沒有 manifest」，不然會以為是第一次發佈。
    store = _s3(client, bucket="test-other-bucket")

    for operation in ("read", "list"):
        with pytest.raises(DemoSiteStoreError) as caught:
            OPERATIONS[operation](store)
        assert caught.value.error_type == "NoSuchBucket"


@pytest.mark.parametrize("code", ["404", "NotFound"])
def test_s3_a_plain_404_is_not_a_missing_object(code: str) -> None:
    # 端點填成別的網站時回的就是一般的 404：當成「還沒有 manifest」會以為是第一次發佈。
    store = _s3(_ScriptedClient(errors=[_client_error(code)]))

    with pytest.raises(DemoSiteStoreError):
        store.read_site_object(HOME)
    # 其他地方讀檔照舊。
    with pytest.raises(ObjectNotFoundError):
        _s3(_ScriptedClient(errors=[_client_error(code)])).get(HOME)


@pytest.mark.parametrize("operation", OPERATIONS)
def test_s3_temporary_errors_are_retried(operation: str) -> None:
    client = _ScriptedClient(errors=[_client_error("SlowDown")] * 3)

    with pytest.raises(DemoSiteStoreError) as caught:
        OPERATIONS[operation](_s3(client, attempts=3))

    assert len(client.calls) == 3
    assert caught.value.error_type == "SlowDown"


def test_s3_list_follows_every_page() -> None:
    client = _ScriptedClient(
        pages=[
            {"Contents": [{"Key": HOME}], "IsTruncated": True, "NextContinuationToken": "next"},
            {"Contents": [{"Key": "data/12-20/home.json"}], "IsTruncated": False},
        ]
    )

    assert _s3(client).list_site_objects() == ["data/12-20/home.json", HOME]
    assert [kwargs for _, kwargs in client.calls] == [
        {"Bucket": BUCKET, "Prefix": "data/"},
        {"Bucket": BUCKET, "Prefix": "data/", "ContinuationToken": "next"},
    ]


def test_s3_incomplete_list_without_a_token_is_an_error() -> None:
    # 當成列完的話，清理會以為那些版次不存在。
    client = _ScriptedClient(pages=[{"Contents": [{"Key": HOME}], "IsTruncated": True}])

    with pytest.raises(DemoSiteStoreError) as caught:
        _s3(client).list_site_objects()

    assert caught.value.error_type == "TruncatedWithoutToken"


@pytest.mark.parametrize("key", NOT_SITE_KEYS)
def test_s3_refused_keys_send_no_request(key: str) -> None:
    client = _ScriptedClient()
    store = _s3(client)

    for call in (
        lambda: store.read_site_object(key),
        lambda: store.write_site_object(key, b"x"),
        lambda: store.remove_site_object(key),
    ):
        with pytest.raises(ValueError, match="示範站"):
            call()

    assert client.calls == []
