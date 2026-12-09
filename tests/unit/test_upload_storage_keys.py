"""上傳的 PDF 的物件鍵與前綴（Story 6.1、ADR-0013「上傳」第 2 點、ADR-0075）。"""

import string
import uuid

import pytest
from hypothesis import given
from hypothesis import strategies as st

from radar.config import ConfigError, load_settings
from radar.domain.storage_keys import check_object_prefix, stored_pdf_key, upload_tmp_key

OWNER = uuid.UUID("01890000-0000-7000-8000-000000000001")
ITEM = uuid.UUID("01890000-0000-7000-8000-0000000000aa")
ALNUM = string.ascii_lowercase + string.digits
RESERVED = ("raw/", "backup/", "tmp/", "pdf/")

# 合規的前綴用「規則的描述」組出來，不抄程式的正規式：頭尾是小寫英數、中間可以有連字號、
# 一段長 1～63、結尾一個斜線、不是已經有的區域。
valid_segments = st.builds(
    lambda head, middle, tail: head + middle + tail,
    st.sampled_from(ALNUM),
    st.text(alphabet=ALNUM + "-", max_size=61),
    st.sampled_from(ALNUM),
) | st.sampled_from(ALNUM)
valid_prefixes = valid_segments.map(lambda segment: segment + "/").filter(
    lambda prefix: prefix not in RESERVED
)


def test_keys_without_prefix() -> None:
    assert upload_tmp_key(ITEM, prefix="") == f"tmp/{ITEM}.pdf"
    assert stored_pdf_key(OWNER, ITEM, prefix="") == f"pdf/{OWNER}/{ITEM}.pdf"


def test_keys_with_bench_prefix() -> None:
    assert upload_tmp_key(ITEM, prefix="bench/") == f"bench/tmp/{ITEM}.pdf"
    assert stored_pdf_key(OWNER, ITEM, prefix="bench/") == f"bench/pdf/{OWNER}/{ITEM}.pdf"


@pytest.mark.parametrize(
    "prefix",
    [
        "bench",
        "Bench/",
        "bench//",
        "/bench/",
        "a/b/",
        "-bench/",
        "bench-/",
        "ben ch/",
        "../",
        "/",
        "a" * 64 + "/",
        "bench/\n",
        "bénch/",
        *RESERVED,
    ],
)
def test_bad_prefix_is_rejected(prefix: str) -> None:
    with pytest.raises(ValueError, match="前綴"):
        check_object_prefix(prefix)
    with pytest.raises(ValueError, match="前綴"):
        upload_tmp_key(ITEM, prefix=prefix)
    with pytest.raises(ValueError, match="前綴"):
        stored_pdf_key(OWNER, ITEM, prefix=prefix)


@pytest.mark.parametrize("bad", [str(ITEM), "../x", 1, None, ITEM.hex])
def test_ids_must_be_uuids(bad: object) -> None:
    with pytest.raises(ValueError, match="UUID"):
        upload_tmp_key(bad, prefix="")  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="UUID"):
        stored_pdf_key(bad, ITEM, prefix="")  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="UUID"):
        stored_pdf_key(OWNER, bad, prefix="")  # type: ignore[arg-type]


@pytest.mark.parametrize("prefix", ["", "a/", "0/", "a-b/", "a" * 63 + "/", "bench/", "pdfs/"])
def test_boundary_prefixes_are_accepted(prefix: str) -> None:
    assert check_object_prefix(prefix) == prefix


@given(valid_prefixes)
def test_every_valid_prefix_is_accepted_unchanged(prefix: str) -> None:
    assert check_object_prefix(prefix) == prefix


@given(
    valid_prefixes,
    st.sampled_from(["upper", "slash_front", "double_slash", "no_slash", "dash_edge", "char"]),
    st.sampled_from(string.ascii_uppercase + " ./_\\:\n\té"),
)
def test_breaking_any_rule_gets_the_prefix_rejected(prefix: str, how: str, char: str) -> None:
    segment = prefix[:-1]
    broken = {
        "upper": segment.upper() + "/" if segment != segment.upper() else segment + "A/",
        "slash_front": "/" + prefix,
        "double_slash": prefix + "/",
        "no_slash": segment,
        "dash_edge": "-" + prefix,
        "char": segment + char + "x/",
    }[how]
    with pytest.raises(ValueError, match="前綴"):
        check_object_prefix(broken)


@given(valid_prefixes | st.just(""), st.uuids(), st.uuids())
def test_keys_start_with_prefix_and_stay_inside_their_area(
    prefix: str, owner: uuid.UUID, item: uuid.UUID
) -> None:
    tmp = upload_tmp_key(item, prefix=prefix)
    stored = stored_pdf_key(owner, item, prefix=prefix)

    rest_tmp = tmp.removeprefix(prefix)
    rest_stored = stored.removeprefix(prefix)
    assert tmp.startswith(prefix)
    assert stored.startswith(prefix)
    assert rest_tmp.split("/") == ["tmp", f"{item}.pdf"]
    assert rest_stored.split("/") == ["pdf", str(owner), f"{item}.pdf"]
    assert ".." not in tmp + stored


def test_settings_prefix_defaults_to_empty_and_rejects_bad_values() -> None:
    base = {"DATABASE_URL": "postgresql://radar_app@db:5432/radar"}

    assert load_settings(base).object_store_prefix == ""
    assert load_settings(base | {"RADAR_OBJECT_STORE_PREFIX": "bench/"}).object_store_prefix == (
        "bench/"
    )
    with pytest.raises(ConfigError):
        load_settings(base | {"RADAR_OBJECT_STORE_PREFIX": "Bench"})
    with pytest.raises(ConfigError):
        load_settings(base | {"RADAR_OBJECT_STORE_PREFIX": "raw/"})
