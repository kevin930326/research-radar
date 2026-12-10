"""收檔與讀 PDF 的純規則（Story 6.2、6.3、ADR-0013、ADR-0078），不連資料庫：

- 原始檔名的標頭：百分比編碼的 UTF-8 解得回原字串（property）；不收的寫法（含不合規的 `%`、頭尾的
  控制字元、只有點、沒編碼的斜線）一律丟同一個例外，訊息不帶檔名（每一條都夾金絲雀，原樣與解碼後
  都不能出現）。
- 配額的兩道檢查：ADR-0013「一次傳多份的測試情境」表的算式。
- 子行程輸出的驗證：形狀、型別、長度（剛好等於上限的合法 JSON 收、多一個位元組的合法 JSON 不收）、
  頁數範圍、超長整數、編不成 UTF-8 的字串；DOI 正規化、看不懂的當成沒有。
- Linux 位址空間上限的算式：讀不到目前用量、比既有硬上限高 → 設不了。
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

from radar.adapters.pdf.limits import plan_address_space_limit
from radar.config import ConfigError, load_uploads_config
from radar.domain.fingerprints import StreamingSha256
from radar.domain.member_text_characters import is_rejected_character, looks_blank
from radar.domain.storage_keys import is_upload_tmp_key, stored_pdf_key, upload_tmp_key
from radar.domain.uploads import (
    MAX_FILENAME_LENGTH,
    MAX_READ_OUTPUT_BYTES,
    MAX_READ_PAGE_COUNT,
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
    max_concurrent_uploads=2,
    receive_idle_seconds=30,
    receive_total_seconds=600,
)
CANARY = "canary7f3e"


# --- 原始檔名 ---------------------------------------------------------------------------------

_NAME_CHARS = st.characters(
    exclude_characters="/\\",
    codec="utf-8",
).filter(lambda char: not is_rejected_character(char))
_NAMES = (
    st.text(_NAME_CHARS, min_size=1, max_size=MAX_FILENAME_LENGTH)
    .map(lambda text: text.strip())
    # 只有點的（`.`、`..`）不收（另有反例測試）。
    .filter(lambda text: bool(text) and not looks_blank(text) and text not in {".", ".."})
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
        f"{CANARY}%2Fb.pdf",
        f"{CANARY}%5Cb.pdf",
        f"{CANARY}/b.pdf",  # 沒編碼的斜線
        f"{CANARY}\\b.pdf",
        "%E2%80%8B",  # 只有零寬空白
        f"bad%00{CANARY}.pdf",
        f"bad%0A{CANARY}.pdf",
        f"%0A{CANARY}.pdf",  # 開頭的換行（不能被去頭尾空白默默拿掉）
        f"{CANARY}.pdf%0D%0A",  # 結尾的換行
        f"%09{CANARY}.pdf",  # 開頭的 tab
        f"%E2%80%AE{CANARY}.pdf",  # 方向控制字元
        f"%FF%FE{CANARY}.pdf",  # 不是 UTF-8
        f"論文{CANARY}.pdf",  # 標頭要是 ASCII
        f"{CANARY}%.pdf",  # % 後面沒有兩個十六進位字元
        f"{CANARY}%4.pdf",
        f"{CANARY}%G1.pdf",
        f"{CANARY}%",
        ".",
        "..",
        "%2E%2E",
        " .. ",
        CANARY + "a" * (MAX_FILENAME_LENGTH + 1),
        "%41" * (MAX_FILENAME_LENGTH * 4 + 1),
    ],
)
def test_rejected_names(header: str) -> None:
    with pytest.raises(InvalidUploadFilenameError) as caught:
        decode_upload_filename(header)
    message = str(caught.value)
    assert CANARY not in message
    assert header not in message or header == ""


@pytest.mark.parametrize(
    ("header", "name"),
    [
        ("a%2Bb.pdf", "a+b.pdf"),  # `+` 不會變成空白
        ("a+b.pdf", "a+b.pdf"),
        ("%20paper.pdf%20", "paper.pdf"),  # 頭尾的空白去掉
        ("...pdf", "...pdf"),  # 只有點的才不收
        ("%e8%ab%96%e6%96%87.pdf", "論文.pdf"),  # 小寫的十六進位
    ],
)
def test_accepted_names(header: str, name: str) -> None:
    assert decode_upload_filename(header) == name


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
        # 超過長度的合法 JSON（只差前面多一個空白）：只可能是長度那一道擋下的。
        b" " * (MAX_READ_OUTPUT_BYTES - len(_payload()) + 1) + _payload(),
        # 超過 Python 整數位數上限的數字（JSON 解析丟 ValueError，不是 JSONDecodeError）。
        b'{"doi": null, "title": null, "page_count": ' + b"9" * 5000 + b"}",
        # JSON 跳脫解出落單的代理字元：資料庫存不進去。
        b'{"doi": null, "title": "bad \\ud800 title", "page_count": 1}',
        b'{"doi": "10.1234/\\udfff", "title": null, "page_count": 1}',
    ],
)
def test_invalid_output_is_rejected(payload: bytes) -> None:
    with pytest.raises(PdfReadError) as caught:
        parse_pdf_head(payload)
    assert caught.value.reason is PdfReadFailure.OUTPUT_INVALID


def test_output_exactly_at_the_length_limit_is_accepted() -> None:
    payload = b" " * (MAX_READ_OUTPUT_BYTES - len(_payload())) + _payload()
    assert len(payload) == MAX_READ_OUTPUT_BYTES
    assert parse_pdf_head(payload) == PdfHead(doi=None, title=None, page_count=3)


@pytest.mark.parametrize("pages", [1, MAX_READ_PAGE_COUNT])
def test_page_count_bounds_are_inclusive(pages: int) -> None:
    assert parse_pdf_head(_payload(page_count=pages)).page_count == pages


def test_title_at_the_limit_is_kept() -> None:
    title = "t" * MAX_READ_TITLE_LENGTH
    assert parse_pdf_head(_payload(title=title)).title == title


# --- Linux 位址空間上限的算式（ADR-0078「子行程的記憶體上限」） ---------------------------------

UNLIMITED = -1


@pytest.mark.parametrize(
    ("current", "peak", "hard", "expected"),
    [
        (100 * MIB, 40 * MIB, UNLIMITED, 260 * MIB),  # 現在 100 ＋ 還剩 160
        (100 * MIB, 40 * MIB, 260 * MIB, 260 * MIB),  # 剛好等於既有的硬上限：設得了
        (100 * MIB, 40 * MIB, 260 * MIB - 1, None),  # 比既有的硬上限高：設不了
        (None, 40 * MIB, UNLIMITED, None),  # 讀不到目前的位址空間：設不了
        (100 * MIB, 250 * MIB, UNLIMITED, 100 * MIB),  # 已經超過：不能再長（看門那一道會結束它）
    ],
)
def test_address_space_limit_plan(
    current: int | None, peak: int, hard: int, expected: int | None
) -> None:
    assert (
        plan_address_space_limit(
            current=current, peak_rss=peak, limit=200 * MIB, hard=hard, unlimited=UNLIMITED
        )
        == expected
    )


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
        f"tmp/{uuid.uuid4()}.pdf\n",
        f"tmp/{uuid.uuid4()}.PDF",
        f"bench/../tmp/{uuid.uuid4()}.pdf",
        f"../tmp/{uuid.uuid4()}.pdf",
        f"tmp/../pdf/{uuid.uuid4()}.pdf",
        f"-a/tmp/{uuid.uuid4()}.pdf",
        f"a-/tmp/{uuid.uuid4()}.pdf",
        f"tmp/tmp/{uuid.uuid4()}.pdf",
        f"backup/tmp/{uuid.uuid4()}.pdf",
        "",
    ],
)
def test_other_keys_are_not_tmp_keys(key: str) -> None:
    assert not is_upload_tmp_key(key)


def test_non_strings_are_not_tmp_keys() -> None:
    assert not is_upload_tmp_key(uuid.uuid4())  # type: ignore[arg-type]
    assert not is_upload_tmp_key(b"tmp/x.pdf")  # type: ignore[arg-type]


# --- config/uploads.yaml ---------------------------------------------------------------------


def test_repository_config_has_the_decided_limits() -> None:
    assert load_uploads_config() == CONFIG
    assert CONFIG.max_concurrent_uploads == 2
    assert CONFIG.receive_total_seconds == 600
    assert CONFIG.max_file_bytes == 50 * MIB
    assert CONFIG.quota_bytes + CONFIG.grace_bytes == 1550 * MIB
    assert CONFIG.reader_memory_bytes == 200 * MIB


@pytest.mark.parametrize(
    "text",
    [
        "max_files_per_batch: 0",
        'max_file_mib: "50"',
        "max_file_mib: true",
        "quota_mib: 0",
        "grace_mib: -1",
        "read_pages: 0",
        "reader_memory_mib: 0",
        "reader_timeout_seconds: 0",
        "max_concurrent_uploads: 0",
        # 上限 4：超過 api 的記憶體預算（ADR-0078 §2a）。
        "max_concurrent_uploads: 5",
        "receive_idle_seconds: 0",
        "receive_total_seconds: 0",
        "receive_total_seconds: 3601",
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


@pytest.mark.parametrize(
    "missing", ["max_concurrent_uploads", "quota_mib", "receive_total_seconds"]
)
def test_config_with_a_missing_key_is_rejected(tmp_path: Path, missing: str) -> None:
    base = (Path("config") / "uploads.yaml").read_text(encoding="utf-8")
    lines = [line for line in base.splitlines() if not line.startswith(f"{missing}:")]
    (tmp_path / "uploads.yaml").write_text("\n".join(lines) + "\n", encoding="utf-8")
    with pytest.raises(ConfigError):
        load_uploads_config({"RADAR_CONFIG_DIR": str(tmp_path)})


def test_missing_or_broken_config_is_rejected(tmp_path: Path) -> None:
    with pytest.raises(ConfigError):
        load_uploads_config({"RADAR_CONFIG_DIR": str(tmp_path)})
    (tmp_path / "uploads.yaml").write_text("max_files_per_batch: [\n", encoding="utf-8")
    with pytest.raises(ConfigError):
        load_uploads_config({"RADAR_CONFIG_DIR": str(tmp_path)})
    (tmp_path / "uploads.yaml").write_text(
        "max_files_per_batch: 1\nmax_files_per_batch: 2\n", encoding="utf-8"
    )
    with pytest.raises(ConfigError):
        load_uploads_config({"RADAR_CONFIG_DIR": str(tmp_path)})


def test_config_model_forbids_extra_and_strings() -> None:
    with pytest.raises(ValidationError):
        UploadsConfig.model_validate({**CONFIG.model_dump(), "quota_mib": "1500"})


# --- 邊收邊算的 SHA-256 -----------------------------------------------------------------------


def test_streaming_sha256_of_nothing_is_the_empty_digest() -> None:
    assert StreamingSha256().hexdigest() == hashlib.sha256(b"").hexdigest()


@given(st.lists(st.binary(max_size=256), max_size=20))
def test_streaming_sha256_matches_one_shot(chunks: list[bytes]) -> None:
    digest = StreamingSha256()
    for chunk in chunks:
        digest.update(chunk)
    assert digest.hexdigest() == hashlib.sha256(b"".join(chunks)).hexdigest()
