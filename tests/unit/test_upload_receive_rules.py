"""收檔與讀 PDF 的純規則（Story 6.2、6.3、ADR-0013、ADR-0078），不連資料庫：

- 原始檔名的標頭：百分比編碼的 UTF-8 解得回原字串（property）；不收的寫法一律丟同一個例外，訊息
  不帶檔名。
- 配額的兩道檢查：ADR-0013「一次傳多份的測試情境」表的算式。
- 子行程輸出的驗證：形狀、型別、長度、頁數範圍；DOI 正規化、看不懂的當成沒有。
- 暫存區的鍵：`upload_tmp_key` 產生的一律認得（property），保存的位置、別的區域、壞的寫法不認。
- `config/uploads.yaml`：數字和 TASK 定的一樣，寫錯的設定擋下。
- 邊收邊算的 SHA-256 和一次算的一樣（property）。
"""

import hashlib
import json
import uuid
from pathlib import Path
from urllib.parse import quote

import pytest
from hypothesis import given
from hypothesis import strategies as st
from pydantic import ValidationError

from radar.config import ConfigError, load_uploads_config
from radar.domain.fingerprints import StreamingSha256
from radar.domain.member_text_characters import is_rejected_character, looks_blank
from radar.domain.storage_keys import is_upload_tmp_key, stored_pdf_key, upload_tmp_key
from radar.domain.uploads import (
    MAX_FILENAME_LENGTH,
    MAX_READ_OUTPUT_BYTES,
    MAX_READ_TITLE_LENGTH,
    MIB,
    InvalidUploadFilenameError,
    PdfHead,
    PdfReadError,
    PdfReadFailure,
    QuotaUsage,
    UploadsConfig,
    counted_quota_allows,
    decode_upload_filename,
    parse_pdf_head,
    receive_quota_allows,
    upload_owner_lock_key,
)

CONFIG = UploadsConfig(
    max_files_per_batch=100,
    max_file_mib=50,
    quota_mib=1500,
    grace_mib=50,
    read_pages=3,
    reader_memory_mib=200,
    reader_timeout_seconds=30,
)


# --- 原始檔名 ---------------------------------------------------------------------------------

_NAME_CHARS = st.characters(
    exclude_characters="/\\",
    codec="utf-8",
).filter(lambda char: not is_rejected_character(char))
_NAMES = (
    st.text(_NAME_CHARS, min_size=1, max_size=MAX_FILENAME_LENGTH)
    .map(lambda text: text.strip())
    .filter(lambda text: bool(text) and not looks_blank(text))
)


@given(_NAMES)
def test_percent_encoded_names_decode_back(name: str) -> None:
    import unicodedata

    expected = unicodedata.normalize("NFC", name).strip()
    if not expected or looks_blank(expected) or len(expected) > MAX_FILENAME_LENGTH:
        return
    assert decode_upload_filename(quote(name, safe="")) == expected


@pytest.mark.parametrize(
    "header",
    [
        "",
        "%20%20",
        "a%2Fb.pdf",
        "a%5Cb.pdf",
        "%E2%80%8B",  # 只有零寬空白
        "bad%00name.pdf",
        "bad%0Aname.pdf",
        "%E2%80%AEevil.pdf",  # 方向控制字元
        "%FF%FE.pdf",  # 不是 UTF-8
        "論文.pdf",  # 標頭要是 ASCII
        "a" * (MAX_FILENAME_LENGTH + 1),
        "%41" * (MAX_FILENAME_LENGTH * 4 + 1),
    ],
)
def test_rejected_names(header: str) -> None:
    with pytest.raises(InvalidUploadFilenameError) as caught:
        decode_upload_filename(header)
    assert header not in str(caught.value) or header == ""


def test_name_at_the_limit_is_accepted() -> None:
    name = "論" * MAX_FILENAME_LENGTH
    assert decode_upload_filename(quote(name)) == name


# --- 配額（ADR-0013「一次傳多份的測試情境」） -----------------------------------------------------


@pytest.mark.parametrize(
    ("counted", "pending", "allowed"),
    [
        (1480, 0, True),  # 第 1 份：1,510 ≤ 1,550
        (1480, 30, True),  # 第 2 份：1,540 ≤ 1,550
        (1480, 60, False),  # 第 3 份：1,570 > 1,550
        (1485, 0, True),  # 之後再傳第 3 份：1,515 ≤ 1,550
    ],
)
def test_receive_quota_follows_the_adr_table(counted: int, pending: int, allowed: bool) -> None:
    usage = QuotaUsage(counted=counted * MIB, pending=pending * MIB)
    assert receive_quota_allows(usage, 30 * MIB, CONFIG) is allowed


def test_receive_quota_is_inclusive_at_quota_plus_grace() -> None:
    assert receive_quota_allows(QuotaUsage(counted=1500 * MIB, pending=0), 50 * MIB, CONFIG)
    assert not receive_quota_allows(QuotaUsage(counted=1500 * MIB, pending=0), 50 * MIB + 1, CONFIG)


def test_counted_quota_has_no_grace() -> None:
    # 第 2 份認出是新的一篇：1,480 ＋ 30 ＝ 1,510 > 1,500。
    assert not counted_quota_allows(
        QuotaUsage(counted=1480 * MIB, pending=60 * MIB), 30 * MIB, CONFIG
    )
    assert counted_quota_allows(QuotaUsage(counted=1470 * MIB, pending=60 * MIB), 30 * MIB, CONFIG)


def test_owner_lock_keys_differ_per_owner() -> None:
    first, second = uuid.uuid4(), uuid.uuid4()
    assert upload_owner_lock_key(first) == upload_owner_lock_key(first)
    assert upload_owner_lock_key(first) != upload_owner_lock_key(second)


# --- 子行程輸出的驗證 -------------------------------------------------------------------------


def _payload(**overrides: object) -> bytes:
    value: dict[str, object] = {"doi": None, "title": None, "page_count": 3}
    value.update(overrides)
    return json.dumps(value).encode()


def test_valid_output_is_parsed_and_the_doi_normalized() -> None:
    head = parse_pdf_head(
        _payload(doi="https://doi.org/10.1234/ABC", title="A Title", page_count=7)
    )
    assert head == PdfHead(doi="10.1234/abc", title="A Title", page_count=7)


def test_unreadable_doi_is_dropped_not_failed() -> None:
    assert parse_pdf_head(_payload(doi="not a doi")).doi is None


@pytest.mark.parametrize(
    "payload",
    [
        b"",
        b"[]",
        b"not json",
        b"\xff\xfe",
        _payload(page_count=0),
        _payload(page_count=-1),
        _payload(page_count=100_001),
        _payload(page_count=True),
        _payload(page_count=3.0),
        _payload(page_count="3"),
        _payload(title=""),
        _payload(title="   "),
        _payload(title="x" * (MAX_READ_TITLE_LENGTH + 1)),
        _payload(title="bad\u0000title"),
        _payload(title="bad‮title"),
        _payload(title=7),
        _payload(doi=7),
        _payload(doi="10.1/" + "x" * 400),
        _payload(extra=1),
        json.dumps({"doi": None, "page_count": 1}).encode(),
        b" " * (MAX_READ_OUTPUT_BYTES + 1),
    ],
)
def test_invalid_output_is_rejected(payload: bytes) -> None:
    with pytest.raises(PdfReadError) as caught:
        parse_pdf_head(payload)
    assert caught.value.reason is PdfReadFailure.OUTPUT_INVALID


def test_title_at_the_limit_is_kept() -> None:
    title = "t" * MAX_READ_TITLE_LENGTH
    assert parse_pdf_head(_payload(title=title)).title == title


# --- 暫存區的鍵 -------------------------------------------------------------------------------

_PREFIXES = st.sampled_from(["", "bench/", "a/", "x-1/"])


@given(st.uuids(), _PREFIXES)
def test_every_tmp_key_is_recognized(item: uuid.UUID, prefix: str) -> None:
    assert is_upload_tmp_key(upload_tmp_key(item, prefix=prefix))


@given(st.uuids(), st.uuids(), _PREFIXES)
def test_stored_keys_are_never_tmp_keys(owner: uuid.UUID, item: uuid.UUID, prefix: str) -> None:
    assert not is_upload_tmp_key(stored_pdf_key(owner, item, prefix=prefix))


@pytest.mark.parametrize(
    "key",
    [
        "tmp/not-a-uuid.pdf",
        f"tmp/{str(uuid.uuid4()).upper()}.pdf",
        f"tmp/{uuid.uuid4().hex}.pdf",
        f"tmp/{uuid.uuid4()}.bin",
        f"raw/tmp/{uuid.uuid4()}.pdf",
        f"pdf/tmp/{uuid.uuid4()}.pdf",
        f"Bench/tmp/{uuid.uuid4()}.pdf",
        f"a/b/tmp/{uuid.uuid4()}.pdf",
        f"/tmp/{uuid.uuid4()}.pdf",
        f"tmp/{uuid.uuid4()}.pdf/",
        "",
    ],
)
def test_other_keys_are_not_tmp_keys(key: str) -> None:
    assert not is_upload_tmp_key(key)


# --- config/uploads.yaml ---------------------------------------------------------------------


def test_repository_config_has_the_decided_limits() -> None:
    assert load_uploads_config() == CONFIG
    assert CONFIG.max_file_bytes == 50 * MIB
    assert CONFIG.quota_bytes + CONFIG.grace_bytes == 1550 * MIB
    assert CONFIG.reader_memory_bytes == 200 * MIB


@pytest.mark.parametrize(
    "text",
    [
        "max_files_per_batch: 0",
        'max_file_mib: "50"',
        "reader_timeout_seconds: 0",
        "unknown_key: 1",
    ],
)
def test_bad_config_is_rejected(tmp_path: Path, text: str) -> None:
    base = (Path("config") / "uploads.yaml").read_text(encoding="utf-8")
    key = text.split(":", 1)[0]
    lines = [line for line in base.splitlines() if not line.startswith(f"{key}:")]
    (tmp_path / "uploads.yaml").write_text("\n".join([*lines, text]) + "\n", encoding="utf-8")
    with pytest.raises(ConfigError) as caught:
        load_uploads_config({"RADAR_CONFIG_DIR": str(tmp_path)})
    assert all(problem.startswith("uploads.yaml") for problem in caught.value.problems)


def test_config_model_forbids_extra_and_strings() -> None:
    with pytest.raises(ValidationError):
        UploadsConfig.model_validate({**CONFIG.model_dump(), "quota_mib": "1500"})


# --- 邊收邊算的 SHA-256 -----------------------------------------------------------------------


@given(st.lists(st.binary(max_size=256), max_size=20))
def test_streaming_sha256_matches_one_shot(chunks: list[bytes]) -> None:
    digest = StreamingSha256()
    for chunk in chunks:
        digest.update(chunk)
    assert digest.hexdigest() == hashlib.sha256(b"".join(chunks)).hexdigest()
