"""S3 相容物件儲存的 `ObjectStore`（R2、本機 RustFS；ADR-0014、ADR-0021）。

- boto3 client 由 `create_s3_client` 建：端點、區域、金鑰、逾時都明確傳入（不讀 AWS 的環境變數
  與設定檔裡的金鑰），botocore 自己的重試關掉（`total_max_attempts=1`）。
- 連線錯誤、逾時、5xx、429／SlowDown 由這裡的 stamina 重試，最多 `attempts` 次（含第一次）。
  錯誤回應帶 `Retry-After` 時照對方給的秒數等（ADR-0004）；要等的超過 `retry_after_max` 秒就
  不再重試，原本的錯誤直接往上丟（不提早重送）。沒帶就指數退避：從 `wait_initial` 秒開始、
  每次加倍、最多 `wait_max` 秒，再加 0～`wait_jitter` 秒的抖動。
- 交給 stamina 的例外換成不含網址的 `_RetryableStoreError`（訊息只有錯誤類別、錯誤碼、狀態碼），
  所以重試日誌不帶主機（D12(c)）。次數用完時：`ClientError` 照舊丟原本的例外（訊息本來就不含
  主機）；連線類的錯誤丟 `ObjectStoreUnavailableError`（訊息只有原本的錯誤類別）。
- `ClientError` 以外的 botocore 錯誤（`BotoCoreError`，例如 `SSLError`、`ProxyConnectionError`），
  不論可不可重試，最後一律換成不含網址的 `ObjectStoreUnavailableError`，在 `except` 外面丟，
  `__cause__`、`__context__` 都是 None：這些錯誤的訊息常帶端點網址（R2 的帳號 ID），工作失敗的
  traceback 會印出來。
- 等待與次數的預設值和 `Settings` 的 `object_store_*` 一致；正式程式由 `bootstrap.py` 從設定傳入。
- 讀不到的鍵丟 `ObjectNotFoundError`。
- `delete`（Story 6.1）：刪一個不存在的鍵不算錯。
- `put_stream`（備份檔，Story 3.18）邊讀邊分段上傳、不重試；讀串流時丟出的例外原樣往上丟，
  boto3 會放棄這次分段上傳，bucket 裡不留這個鍵。
- `copy`（Story 6.2）：一個請求的 `copy_object`（不用會自動分段的 `copy`）；來源不在丟
  `ObjectNotFoundError`。`get_into`（Story 6.3）：一段一段寫進呼叫端給的檔案，讀到一半不重試。
  `discard_tmp`（Story 6.2）：只刪暫存區的鍵（`storage_keys.is_upload_tmp_key`），其他鍵丟
  `ValueError`、不送請求。
- `open_stream`（Story 6.7 開啟 PDF）：`get_object` 照 `_with_retry` 重試，回大小與一段一段
  （`GET_CHUNK_BYTES`）讀的內容；讀到一半斷掉不重試，換成不含網址的 `ObjectStoreUnavailableError`，
  讀完或關掉時放掉連線；`close` 直接關掉回應本文（還沒開始讀也關得到）。拿到本文之後、交出去之前
  出錯（大小欄位缺了或不是整數）先關本文再丟。這裡自己關本文時出的錯只記錯誤類別（訊息可能帶端點
  網址）：不蓋掉原本的錯，也不讓已經讀完的內容變成失敗（`_close_quietly`）。
- 定時清理（Story 6.6）：`list_objects` 列上傳的兩區之一（`ListObjectsV2`，一頁一頁接著列）；
  `list_pending_uploads` 列暫存區沒完成的分段上傳（`ListMultipartUploads`）；`abort_pending_upload`
  中止一個、`discard_tmp_leftover` 刪暫存區底下檔名不合格式的物件（兩個都只收暫存區底下的鍵；
  已經不在不算錯）。每一頁、每一次中止與刪除各照 `_with_retry` 重試；說沒列完卻沒給記號時丟錯。
  `is_store_error` 告訴清理哪些例外是這裡的存取錯誤：錯誤回應、連線與逾時類（其他的整輪停下）。
  送出前就發現的錯誤（例如 `ParamValidationError`：呼叫參數不合規，屬程式錯誤）照舊換成不含網址
  的 `ObjectStoreUnavailableError`，但 `access` 是 False，`is_store_error` 不認。
- 示範站的公開檔案（`list_site_objects`、`read_site_object`、`write_site_object`、
  `remove_site_object`）：先驗鍵（`domain/demo_site.py`）再送請求；重試照 `_with_retry`，任何存取
  錯誤最後都換成 `DemoSiteStoreError`（只有錯誤碼或類別）。
"""

import re
from collections.abc import Callable, Generator
from io import Reader, Writer
from typing import Any

import boto3
import stamina
import structlog
from boto3.exceptions import S3UploadFailedError
from boto3.s3.transfer import TransferConfig
from botocore.config import Config
from botocore.exceptions import (
    BotoCoreError,
    ClientError,
    ConnectionClosedError,
    ConnectTimeoutError,
    EndpointConnectionError,
    HTTPClientError,
    IncompleteReadError,
    ReadTimeoutError,
    ResponseStreamingError,
)
from botocore.exceptions import ConnectionError as BotoConnectionError

from radar.adapters.heartbeat import parse_retry_after
from radar.domain.demo_site import (
    DEMO_SITE_PREFIX,
    DemoSiteStoreError,
    demo_site_export_id,
    is_demo_site_key,
)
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

log = structlog.get_logger(__name__)

# `put_stream` 的分段大小與並行數：一次只在記憶體放一段（容器有 mem_limit，AD-17）。
STREAM_PART_BYTES = 8 * 1024 * 1024
_STREAM_TRANSFER = TransferConfig(
    multipart_threshold=STREAM_PART_BYTES,
    multipart_chunksize=STREAM_PART_BYTES,
    max_concurrency=1,
    use_threads=False,
)

# `get_into` 一次從回應讀多少位元組寫進檔案（記憶體裡同時只有這麼一段）。
GET_CHUNK_BYTES = 1024 * 1024

# 這些錯誤碼不論狀態碼都值得再試一次（S3／R2 的節流與暫時性錯誤）。
RETRYABLE_ERROR_CODES = frozenset(
    {
        "SlowDown",
        "Throttling",
        "ThrottlingException",
        "RequestTimeout",
        "InternalError",
        "ServiceUnavailable",
        "TooManyRequests",
    }
)
NOT_FOUND_ERROR_CODES = frozenset({"NoSuchKey", "404", "NotFound"})
# 中止一個已經不在的分段上傳（另一邊已經完成或中止）時的錯誤碼：不算錯。
NO_SUCH_UPLOAD_ERROR_CODES = frozenset({"NoSuchUpload", "404", "NotFound"})
# 示範站的錯誤只寫錯誤碼：大寫開頭的純英文字母（`AccessDenied`）或三位數字（`403`）。其他的可能是
# 一段文字、bucket 名稱或帳號編號，改寫例外的類別名稱。
_ERROR_CODE = re.compile(r"[A-Z][A-Za-z]{0,63}|[0-9]{3}")
_TRANSIENT_ERRORS = (
    ConnectionClosedError,
    ConnectTimeoutError,
    EndpointConnectionError,
    IncompleteReadError,
    ReadTimeoutError,
    ResponseStreamingError,
)
# 定時清理當成「物件儲存暫時出錯、記一筆接著做」的 botocore 錯誤：連線類（連不上、連線逾時、
# SSL、代理）、HTTP 層（讀取逾時、連線被關、讀到一半斷掉）。其他 botocore 錯誤（例如
# `ParamValidationError`、`NoCredentialsError`）是程式或設定的錯，清理整輪停下。
_ACCESS_ERRORS = (BotoConnectionError, HTTPClientError, IncompleteReadError)


class ObjectStoreUnavailableError(Exception):
    """連線類的錯誤（連不上、逾時、讀到一半斷掉）重試用完，或其他不重試的 botocore 錯誤
    （例如 `SSLError`）。訊息只有原本的錯誤類別，不含網址。

    `access`：是不是存取錯誤（連線、逾時、物件儲存的回應不對）。`_with_retry` 遇到送出前就發現的
    botocore 錯誤（例如 `ParamValidationError`）時是 False，`is_store_error` 不認（Story 6.6
    第三輪修正）。
    """

    def __init__(self, error_type: str, *, retried: bool = True, access: bool = True) -> None:
        message = (
            f"物件儲存連線失敗（{error_type}），重試用完"
            if retried
            else f"物件儲存存取失敗（{error_type}），不重試"
        )
        super().__init__(message)
        self.error_type = error_type
        self.access = access


class _RetryableStoreError(Exception):
    """交給 stamina 的可重試錯誤：訊息只有錯誤類別、錯誤碼與狀態碼，不含網址（stamina 重試時
    會把例外寫進日誌）。原本的例外放在 `original`，次數用完時再決定丟什麼。
    """

    def __init__(self, original: Exception) -> None:
        super().__init__(_describe(original))
        self.original = original


def _describe(error: Exception) -> str:
    """錯誤的固定描述：類別名稱，`ClientError` 再加錯誤碼與狀態碼。"""
    if isinstance(error, ClientError):
        response = error.response
        code = str(response.get("Error", {}).get("Code", ""))
        status = response.get("ResponseMetadata", {}).get("HTTPStatusCode")
        return f"{type(error).__name__}（{code}，HTTP {status}）"
    return type(error).__name__


def create_s3_client(
    *,
    endpoint_url: str,
    region: str,
    access_key_id: str,
    secret_access_key: str,
    timeout: float,
) -> Any:
    """建一個 S3 client；botocore 自己不重試（重試只在 `S3ObjectStore`）。不連線。"""
    return boto3.client(
        "s3",
        endpoint_url=endpoint_url,
        region_name=region,
        aws_access_key_id=access_key_id,
        aws_secret_access_key=secret_access_key,
        config=Config(
            connect_timeout=timeout,
            read_timeout=timeout,
            retries={"total_max_attempts": 1, "mode": "standard"},
        ),
    )


def is_retryable(error: Exception) -> bool:
    """連線錯誤、逾時、讀到一半斷掉、5xx、429 與 S3 的節流錯誤碼值得再試一次。"""
    if isinstance(error, _TRANSIENT_ERRORS):
        return True
    if isinstance(error, ClientError):
        response = error.response
        code = str(response.get("Error", {}).get("Code", ""))
        status = response.get("ResponseMetadata", {}).get("HTTPStatusCode")
        return code in RETRYABLE_ERROR_CODES or (
            isinstance(status, int) and (status == 429 or status >= 500)
        )
    return False


class S3ObjectStore:
    """`put`／`get`／`delete`／`copy`／`get_into`／`discard_tmp`／`discard_tmp_leftover`／
    `tmp_exists`／`list_objects`／`list_pending_uploads`／`abort_pending_upload` 一個 bucket 裡的
    物件。"""

    def __init__(
        self,
        client: Any,
        bucket: str,
        *,
        attempts: int,
        wait_initial: float = 0.5,
        wait_max: float = 5.0,
        wait_jitter: float = 0.5,
        retry_after_max: float = 30.0,
    ) -> None:
        if not bucket:
            raise ValueError("bucket 不能是空的")
        self._client = client
        self._bucket = bucket
        self._attempts = attempts
        self._wait_initial = wait_initial
        self._wait_max = wait_max
        self._wait_jitter = wait_jitter
        self._retry_after_max = retry_after_max

    def put(self, key: str, data: bytes, *, content_type: str) -> None:
        self._with_retry(
            lambda: self._client.put_object(
                Bucket=self._bucket, Key=key, Body=data, ContentType=content_type
            )
        )

    def put_stream(self, key: str, stream: Reader[bytes], *, content_type: str) -> None:
        """邊讀 `stream` 邊上傳（超過一段時分段上傳）。不重試：串流讀過就回不去。

        `stream.read` 丟出的例外原樣往上丟（例如備份的子程序失敗）；boto3 在完成上傳之前放棄這次
        分段上傳，bucket 裡不留這個鍵。

        Raises:
            ObjectStoreUnavailableError: 上傳失敗（S3 的錯誤回應或連線錯誤）；不帶原本的例外
                （訊息可能含端點網址）。
        """
        error: Exception
        try:
            self._client.upload_fileobj(
                stream,
                self._bucket,
                key,
                ExtraArgs={"ContentType": content_type},
                Config=_STREAM_TRANSFER,
            )
            return
        except (S3UploadFailedError, ClientError, BotoCoreError) as exc:
            error = ObjectStoreUnavailableError(type(exc).__name__, retried=False)
        raise error from None

    def get(self, key: str) -> bytes:
        """讀出整個物件（讀到一半斷掉也重試）。

        Raises:
            ObjectNotFoundError: 沒有這個鍵。
        """
        return self._read_object(key, NOT_FOUND_ERROR_CODES)

    def _read_object(self, key: str, not_found_codes: frozenset[str]) -> bytes:
        """`get`；錯誤碼在 `not_found_codes` 裡的才算「沒有這個鍵」。"""

        def read() -> bytes:
            response = self._client.get_object(Bucket=self._bucket, Key=key)
            body: bytes = response["Body"].read()
            return body

        try:
            return self._with_retry(read)
        except ClientError as exc:
            if str(exc.response.get("Error", {}).get("Code", "")) in not_found_codes:
                raise ObjectNotFoundError(key) from None
            raise

    def delete(self, key: str) -> None:
        """刪掉這個鍵（`delete_object`，一個請求；可重試的錯誤照 `_with_retry` 重試）。

        S3 與 R2 刪一個不存在的鍵本來就回成功；有的相容服務回「找不到」，這裡也當成功（刪不存在的
        物件不算錯，ADR-0013「保存的 PDF」第 5 點）。

        Raises:
            ClientError: 不重試的錯誤回應（例如沒有權限），或可重試的錯誤回應次數用完。
            ObjectStoreUnavailableError: 連線類的錯誤次數用完，或其他不重試的 botocore 錯誤。
        """
        try:
            self._with_retry(lambda: self._client.delete_object(Bucket=self._bucket, Key=key))
        except ClientError as exc:
            if str(exc.response.get("Error", {}).get("Code", "")) not in NOT_FOUND_ERROR_CODES:
                raise

    def copy(self, source: str, target: str) -> None:
        """在 bucket 裡把 `source` 複製到 `target`：一個 `copy_object` 請求
        （5 GB 以下的物件都做得到；上傳有 50 MB 的上限）。可重試的錯誤照 `_with_retry` 重試
        （重做只是同樣的內容再蓋一次）。

        Raises:
            ObjectNotFoundError: `source` 不在。
            ClientError: 其他不重試的錯誤回應，或可重試的錯誤回應次數用完。
            ObjectStoreUnavailableError: 連線類的錯誤次數用完，或其他不重試的 botocore 錯誤。
        """
        missing = False
        try:
            self._with_retry(
                lambda: self._client.copy_object(
                    Bucket=self._bucket,
                    Key=target,
                    CopySource={"Bucket": self._bucket, "Key": source},
                )
            )
        except ClientError as exc:
            if str(exc.response.get("Error", {}).get("Code", "")) not in NOT_FOUND_ERROR_CODES:
                raise
            missing = True
        if missing:
            raise ObjectNotFoundError(source) from None

    def get_into(self, key: str, target: Writer[bytes]) -> None:
        """把物件一段一段（每段最多 `GET_CHUNK_BYTES`）寫進 `target`。開始讀之前的請求照
        `_with_retry` 重試；讀到一半斷掉不重試（`target` 已經寫了一部分），呼叫端丟掉 `target`。

        Raises:
            ObjectNotFoundError: 沒有這個鍵。
            ObjectStoreUnavailableError: 讀到一半失敗（不帶原本的例外）。
        """
        missing = False
        response: Any = None
        try:
            response = self._with_retry(
                lambda: self._client.get_object(Bucket=self._bucket, Key=key)
            )
        except ClientError as exc:
            if str(exc.response.get("Error", {}).get("Code", "")) not in NOT_FOUND_ERROR_CODES:
                raise
            missing = True
        if missing:
            raise ObjectNotFoundError(key) from None
        error: Exception | None = None
        body = response["Body"]
        try:
            for chunk in body.iter_chunks(GET_CHUNK_BYTES):
                target.write(chunk)
        except (ClientError, BotoCoreError) as exc:
            error = ObjectStoreUnavailableError(type(exc).__name__, retried=False)
        finally:
            body.close()
        if error is not None:
            raise error from None

    def open_stream(self, key: str) -> OpenedObject:
        """打開物件（`get_object`，開始讀之前照 `_with_retry` 重試），回大小與還沒讀的內容。

        Raises:
            ObjectNotFoundError: 沒有這個鍵。
        """
        missing = False
        response: Any = None
        try:
            response = self._with_retry(
                lambda: self._client.get_object(Bucket=self._bucket, Key=key)
            )
        except ClientError as exc:
            if str(exc.response.get("Error", {}).get("Code", "")) not in NOT_FOUND_ERROR_CODES:
                raise
            missing = True
        if missing:
            raise ObjectNotFoundError(key) from None
        body = response["Body"]
        try:
            return OpenedObject(
                size=int(response["ContentLength"]), chunks=_chunks(body), close=body.close
            )
        except BaseException:
            _close_quietly(body)  # 大小欄位缺了或轉不成整數：還沒交出去，這裡關
            raise

    def discard_tmp(self, key: str) -> None:
        """刪掉暫存區的一個物件（`delete_object`；沒有這個鍵不算錯，可重試的錯誤照
        `_with_retry` 重試）。

        Raises:
            ValueError: `key` 不是暫存區的鍵（不送任何請求）。
            ClientError: 不重試的錯誤回應，或可重試的錯誤回應次數用完。
            ObjectStoreUnavailableError: 連線類的錯誤次數用完，或其他不重試的 botocore 錯誤。
        """
        if not is_upload_tmp_key(key):
            raise ValueError("只能刪暫存區的物件")
        try:
            self._with_retry(lambda: self._client.delete_object(Bucket=self._bucket, Key=key))
        except ClientError as exc:
            if str(exc.response.get("Error", {}).get("Code", "")) not in NOT_FOUND_ERROR_CODES:
                raise

    def discard_tmp_leftover(self, key: str) -> None:
        """刪掉暫存區底下一個檔名不合格式的物件（定時清理，Story 6.6 審查後；`delete_object`，沒有
        這個鍵不算錯，可重試的錯誤照 `_with_retry` 重試）。只收 `is_upload_tmp_area_key` 認得的鍵：
        `pdf/` 底下保存的 PDF 與其他區刪不到。

        Raises:
            ValueError: `key` 不在暫存區底下（不送任何請求）。
            ClientError: 不重試的錯誤回應，或可重試的錯誤回應次數用完。
            ObjectStoreUnavailableError: 連線類的錯誤次數用完，或其他不重試的 botocore 錯誤。
        """
        if not is_upload_tmp_area_key(key):
            raise ValueError("只能刪暫存區的物件")
        try:
            self._with_retry(lambda: self._client.delete_object(Bucket=self._bucket, Key=key))
        except ClientError as exc:
            if str(exc.response.get("Error", {}).get("Code", "")) not in NOT_FOUND_ERROR_CODES:
                raise

    def tmp_exists(self, key: str) -> bool:
        """暫存區的這個物件在不在（`head_object`，一個請求；可重試的錯誤照 `_with_retry` 重試）。

        Raises:
            ValueError: `key` 不是暫存區的鍵（不送任何請求）。
            ClientError: 「找不到」以外不重試的錯誤回應，或可重試的錯誤回應次數用完。
            ObjectStoreUnavailableError: 連線類的錯誤次數用完，或其他不重試的 botocore 錯誤。
        """
        if not is_upload_tmp_key(key):
            raise ValueError("只能查暫存區的物件")
        try:
            self._with_retry(lambda: self._client.head_object(Bucket=self._bucket, Key=key))
        except ClientError as exc:
            if str(exc.response.get("Error", {}).get("Code", "")) not in NOT_FOUND_ERROR_CODES:
                raise
            return False
        return True

    def list_objects(self, area: str) -> list[ListedObject]:
        """列出 `area` 底下的每一個物件（`ListObjectsV2`，沒列完就帶續傳記號接著列；每一頁照
        `_with_retry` 重試），照鍵排序。

        Raises:
            ValueError: `area` 不是上傳的兩區之一（不送任何請求）。
            ClientError: 不重試的錯誤回應，或可重試的錯誤回應次數用完。
            ObjectStoreUnavailableError: 連線類的錯誤次數用完，或其他不重試的 botocore 錯誤；回應說
                沒列完卻沒給續傳記號。
        """
        if not is_upload_area(area):
            raise ValueError("只能列上傳的兩區")
        found: list[ListedObject] = []
        token: str | None = None
        while True:
            extra: dict[str, str] = {} if token is None else {"ContinuationToken": token}

            def list_page(extra: dict[str, str] = extra) -> Any:
                return self._client.list_objects_v2(Bucket=self._bucket, Prefix=area, **extra)

            page: Any = self._with_retry(list_page)
            found.extend(
                ListedObject(key=str(entry["Key"]), last_modified=entry["LastModified"])
                for entry in page.get("Contents", [])
            )
            if not page.get("IsTruncated"):
                break
            token = page.get("NextContinuationToken")
            if not token:
                # 說沒列完卻沒給續傳記號：再列會從頭來、一直重複，當成物件儲存出錯。
                raise ObjectStoreUnavailableError("TruncatedWithoutToken", retried=False)
        return sorted(found, key=lambda listed: listed.key)

    def list_pending_uploads(self, area: str) -> list[PendingUpload]:
        """列出暫存區 `area` 底下沒完成的分段上傳（`ListMultipartUploads`，沒列完就接著列；每一頁照
        `_with_retry` 重試）。

        Raises:
            ValueError: `area` 不是暫存區（不送任何請求）。
            ClientError、ObjectStoreUnavailableError：同 `list_objects`。
        """
        if not is_upload_tmp_area(area):
            raise ValueError("只能列暫存區沒完成的分段上傳")
        found: list[PendingUpload] = []
        markers: dict[str, str] = {}
        while True:

            def list_page(markers: dict[str, str] = markers) -> Any:
                return self._client.list_multipart_uploads(
                    Bucket=self._bucket, Prefix=area, **markers
                )

            page: Any = self._with_retry(list_page)
            found.extend(
                PendingUpload(
                    key=str(entry["Key"]),
                    upload_id=str(entry["UploadId"]),
                    initiated=entry["Initiated"],
                )
                for entry in page.get("Uploads", [])
            )
            if not page.get("IsTruncated"):
                break
            key_marker = page.get("NextKeyMarker")
            if not key_marker:
                # 說沒列完卻沒給下一頁的記號：再列會從頭來、一直重複，當成物件儲存出錯。
                raise ObjectStoreUnavailableError("TruncatedWithoutMarker", retried=False)
            markers = {"KeyMarker": str(key_marker)}
            upload_marker = page.get("NextUploadIdMarker")
            if upload_marker:
                markers["UploadIdMarker"] = str(upload_marker)
        return found

    def abort_pending_upload(self, key: str, upload_id: str) -> None:
        """中止暫存區的一個分段上傳（`AbortMultipartUpload`；已經不在不算錯，可重試的錯誤照
        `_with_retry` 重試）。暫存區底下的鍵都收（含檔名不合格式的，`is_upload_tmp_area_key`）。

        Raises:
            ValueError: `key` 不在暫存區底下（不送任何請求）。
            ClientError: 不重試的錯誤回應，或可重試的錯誤回應次數用完。
            ObjectStoreUnavailableError: 連線類的錯誤次數用完，或其他不重試的 botocore 錯誤。
        """
        if not is_upload_tmp_area_key(key):
            raise ValueError("只能中止暫存區的分段上傳")
        try:
            self._with_retry(
                lambda: self._client.abort_multipart_upload(
                    Bucket=self._bucket, Key=key, UploadId=upload_id
                )
            )
        except ClientError as exc:
            if str(exc.response.get("Error", {}).get("Code", "")) not in NO_SUCH_UPLOAD_ERROR_CODES:
                raise

    def list_site_objects(self) -> list[str]:
        """列出 `data/` 底下的每一個鍵（一頁一頁接著列）。

        Raises:
            DemoSiteStoreError: 存取錯誤；回應說沒列完卻沒給續傳記號。
        """
        return self._for_site(lambda: sorted(self._list_keys(DEMO_SITE_PREFIX)))

    def _list_keys(self, prefix: str) -> Generator[str]:
        token: str | None = None
        while True:
            extra: dict[str, str] = {} if token is None else {"ContinuationToken": token}

            def list_page(extra: dict[str, str] = extra) -> Any:
                return self._client.list_objects_v2(Bucket=self._bucket, Prefix=prefix, **extra)

            page: Any = self._with_retry(list_page)
            yield from (str(entry["Key"]) for entry in page.get("Contents", []))
            if not page.get("IsTruncated"):
                return
            token = page.get("NextContinuationToken")
            if not token:
                raise ObjectStoreUnavailableError("TruncatedWithoutToken", retried=False)

    def read_site_object(self, key: str) -> bytes:
        """讀回一個示範站的物件。

        Raises:
            ValueError: 鍵不是示範站的物件（不送請求）。
            ObjectNotFoundError: 沒有這個物件。只認 `NoSuchKey`：端點填成別的網站時，對方回的是一般
                的 404，那是「讀不到」，不能當成公開站還沒有 manifest。
            DemoSiteStoreError: 其他存取錯誤（含 bucket 不存在）。
        """
        if not is_demo_site_key(key):
            raise ValueError("不是示範站的物件")
        return self._for_site(lambda: self._read_object(key, frozenset({"NoSuchKey"})))

    def write_site_object(self, key: str, data: bytes) -> None:
        """寫一個示範站的物件（都是 JSON）。

        Raises:
            ValueError: 鍵不是示範站的物件（不送請求）。
            DemoSiteStoreError: 存取錯誤。
        """
        if not is_demo_site_key(key):
            raise ValueError("不是示範站的物件")
        self._for_site(lambda: self.put(key, data, content_type="application/json"))

    def remove_site_object(self, key: str) -> None:
        """移除某一次匯出的一個資料檔；`data/manifest.json` 與其他鍵都不收。

        Raises:
            ValueError: 鍵不是某一次匯出的資料檔（不送請求）。
            DemoSiteStoreError: 存取錯誤。
        """
        if demo_site_export_id(key) is None:
            raise ValueError("只能移除示範站某一次匯出的資料檔")
        # S3 刪不存在的鍵不算錯。
        self._for_site(
            lambda: self._with_retry(
                lambda: self._client.delete_object(Bucket=self._bucket, Key=key)
            )
        )

    @staticmethod
    def _for_site[T](operation: Callable[[], T]) -> T:
        """做 `operation`；「沒有這個物件」以外的錯誤都換成只有錯誤碼或類別的 `DemoSiteStoreError`，
        在 `except` 外面丟，原本的例外不會跟著串出去。"""
        try:
            return operation()
        except ObjectNotFoundError:
            raise
        except Exception as exc:
            error_type = _site_error_type(exc)
        raise DemoSiteStoreError(error_type)

    @staticmethod
    def is_store_error(error: BaseException) -> bool:
        """`error` 是不是這裡丟得出來的存取錯誤：`ClientError`（錯誤回應）、連線與逾時類的
        botocore 錯誤、`access` 為真的 `ObjectStoreUnavailableError`。`ParamValidationError` 這類
        送出前就發現的錯誤（換成 `access` 為假的 `ObjectStoreUnavailableError`）、`ValueError`
        （鍵不合規）與其他例外都不是。"""
        if isinstance(error, ObjectStoreUnavailableError):
            return error.access
        return isinstance(error, (ClientError, *_ACCESS_ERRORS))

    def _backoff(self, error: Exception) -> bool | float:
        """stamina 的退避判斷：不重試回 False；照一般退避回 True；照 `Retry-After` 回秒數。

        `Retry-After` 要等的超過 `retry_after_max` 秒時回 False：不等也不提早重送（那會違反
        對方的要求），原本的錯誤直接往上丟，這次存取算失敗（ADR-0021）。
        `_RetryableStoreError` 依它包著的原本的例外判斷。
        """
        if isinstance(error, _RetryableStoreError):
            error = error.original
        if not is_retryable(error):
            return False
        retry_after = parse_retry_after(_retry_after_header(error))
        if retry_after is None:
            return True
        if retry_after > self._retry_after_max:
            return False
        return retry_after

    def _with_retry[T](self, operation: Callable[[], T]) -> T:
        """重試 `operation`；可重試的錯誤換成不含網址的 `_RetryableStoreError` 交給 stamina。

        Raises:
            ClientError: 不重試的錯誤回應，或可重試的錯誤回應次數用完（原本的例外）。
            ObjectStoreUnavailableError: 連線類的錯誤次數用完，或其他不重試的 botocore 錯誤
                （`BotoCoreError`）；都不帶原本的例外（訊息可能含端點網址）。

        換成的例外都在 `except` 區塊外面丟：在裡面丟時 `from None` 只設 `__suppress_context__`，
        `__context__` 仍串著原本含網址的例外，Procrastinate 與日誌可能沿著它印出來。
        """

        def once() -> T:
            error: Exception
            try:
                return operation()
            except Exception as exc:
                if is_retryable(exc):
                    error = _RetryableStoreError(exc)
                elif isinstance(exc, BotoCoreError):
                    error = ObjectStoreUnavailableError(
                        type(exc).__name__,
                        retried=False,
                        access=isinstance(exc, _ACCESS_ERRORS),
                    )
                else:
                    raise
            raise error from None

        original: Exception | None = None
        try:
            for attempt in stamina.retry_context(
                on=self._backoff,
                attempts=self._attempts,
                timeout=None,
                wait_initial=self._wait_initial,
                wait_max=self._wait_max,
                wait_jitter=self._wait_jitter,
            ):
                with attempt:
                    return once()
        except _RetryableStoreError as exc:
            original = exc.original
        if original is None:
            raise AssertionError("stamina 用完次數時會丟出最後一個例外，不會走到這裡")
        if isinstance(original, ClientError):
            raise original from None
        raise ObjectStoreUnavailableError(type(original).__name__) from None


def _site_error_type(error: Exception) -> str:
    """錯誤的短名稱：S3 的錯誤碼（`AccessDenied`、`NoSuchBucket`），沒有就是例外的類別名稱。"""
    if isinstance(error, ObjectStoreUnavailableError):
        return error.error_type
    if isinstance(error, ClientError):
        code = str(error.response.get("Error", {}).get("Code", ""))
        if _ERROR_CODE.fullmatch(code):
            return code
    return type(error).__name__


def _retry_after_header(error: Exception) -> str | None:
    """錯誤回應的 `Retry-After` 標頭；不是錯誤回應或沒帶時是 None。

    botocore 通常把標頭名稱轉成小寫，這裡不分大小寫比對。
    """
    if not isinstance(error, ClientError):
        return None
    headers = error.response.get("ResponseMetadata", {}).get("HTTPHeaders", {})
    if not isinstance(headers, dict):
        return None
    for name, value in headers.items():
        if str(name).lower() == "retry-after":
            return str(value)
    return None


def _close_quietly(body: Any) -> None:
    """關掉要開啟的 PDF 的回應本文：關的時候自己出錯只記錯誤類別（不帶訊息），不往外丟（同 api 開啟
    PDF 的 `_close_quietly`，事件名稱也一樣）。"""
    try:
        body.close()
    except Exception as exc:
        log.warning("關掉 PDF 的連線時出錯", error_type=type(exc).__name__)


def _chunks(body: Any) -> Generator[bytes]:
    """一段一段（每段最多 `GET_CHUNK_BYTES`）讀 `get_object` 的回應；讀完、丟錯或被關掉時放掉連線。

    Raises:
        ObjectStoreUnavailableError: 讀到一半失敗（不帶原本的例外，訊息不含網址）。
    """
    error: Exception | None = None
    try:
        yield from body.iter_chunks(GET_CHUNK_BYTES)
    except (ClientError, BotoCoreError) as exc:
        error = ObjectStoreUnavailableError(type(exc).__name__, retried=False)
    finally:
        _close_quietly(body)
    if error is not None:
        raise error from None
