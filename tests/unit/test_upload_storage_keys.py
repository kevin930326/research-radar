"""上傳的 PDF 的物件鍵與前綴（Story 6.1、ADR-0013「上傳」第 2 點、ADR-0075）。"""

import re
import uuid

import pytest
from hypothesis import given
from hypothesis import strategies as st

from radar.config import ConfigError, load_settings
from radar.domain.storage_keys import check_object_prefix, stored_pdf_key, upload_tmp_key

OWNER = uuid.UUID("01890000-0000-7000-8000-000000000001")
ITEM = uuid.UUID("01890000-0000-7000-8000-0000000000aa")
VALID_PREFIX = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?/")


def test_keys_without_prefix() -> None:
    assert upload_tmp_key(ITEM, prefix="") == f"tmp/{ITEM}.pdf"
    assert stored_pdf_key(OWNER, ITEM, prefix="") == f"pdf/{OWNER}/{ITEM}.pdf"


def test_keys_with_bench_prefix() -> None:
    assert upload_tmp_key(ITEM, prefix="bench/") == f"bench/tmp/{ITEM}.pdf"
    assert stored_pdf_key(OWNER, ITEM, prefix="bench/") == f"bench/pdf/{OWNER}/{ITEM}.pdf"


@pytest.mark.parametrize(
    "prefix",
    ["bench", "Bench/", "bench//", "/bench/", "a/b/", "-bench/", "bench-/", "ben ch/", "../", "/"],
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


@given(st.text(max_size=70))
def test_prefix_accepted_exactly_when_it_is_one_lowercase_segment(prefix: str) -> None:
    expected = prefix == "" or VALID_PREFIX.fullmatch(prefix) is not None
    try:
        check_object_prefix(prefix)
    except ValueError:
        assert not expected
    else:
        assert expected


@given(st.from_regex(VALID_PREFIX, fullmatch=True), st.uuids(), st.uuids())
def test_keys_start_with_prefix_and_stay_inside_their_area(
    prefix: str, owner: uuid.UUID, item: uuid.UUID
) -> None:
    tmp = upload_tmp_key(item, prefix=prefix)
    stored = stored_pdf_key(owner, item, prefix=prefix)

    assert tmp == f"{prefix}tmp/{item}.pdf"
    assert stored == f"{prefix}pdf/{owner}/{item}.pdf"
    assert ".." not in tmp + stored


def test_settings_prefix_defaults_to_empty_and_rejects_bad_values() -> None:
    base = {"DATABASE_URL": "postgresql://radar_app@db:5432/radar"}

    assert load_settings(base).object_store_prefix == ""
    assert load_settings(base | {"RADAR_OBJECT_STORE_PREFIX": "bench/"}).object_store_prefix == (
        "bench/"
    )
    with pytest.raises(ConfigError):
        load_settings(base | {"RADAR_OBJECT_STORE_PREFIX": "Bench"})
