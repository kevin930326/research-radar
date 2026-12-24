"""公開站儲存空間的規則（`radar/domain/demo_site.py`）：物件的鍵、設定齊不齊、保留哪幾版。"""

import pytest

from radar.config import env_name
from radar.domain.demo_site import (
    DEMO_SITE_FIELDS,
    DEMO_SITE_MANIFEST_KEY,
    demo_site_export_id,
    demo_site_key,
    demo_site_problems,
    exports_to_remove,
    is_demo_site_key,
)
from radar.domain.settings import Settings

COMPLETE = {
    "demo_object_store_endpoint_url": "https://storage.example.org",
    "demo_object_store_region": "auto",
    "demo_object_store_bucket": "test-public-bucket",
    "demo_object_store_access_key_id": "test-access-key",
    "demo_object_store_secret_access_key": "test-secret-key",
}


def _settings(**changes: object) -> Settings:
    return Settings.model_validate(
        {"database_url": "postgresql://nobody@127.0.0.1:9/none", **COMPLETE, **changes}
    )


# --- 鍵 -----------------------------------------------------------------------------------------


@pytest.mark.parametrize("path", ["12-3/home.json", "2-10/papers/000.json", "1-1/cube.json"])
def test_data_file_keys_use_the_same_path_under_data(path: str) -> None:
    key = demo_site_key(path)

    assert key == f"data/{path}"
    assert demo_site_export_id(key) == path.partition("/")[0]
    assert is_demo_site_key(key)


@pytest.mark.parametrize(
    "path",
    [
        "manifest.json",
        "12-3/manifest.json",
        "12-3/../13-1/home.json",
        "/12-3/home.json",
        "12-3/unknown.json",
        "12-3/papers/0.json",
        "0-1/home.json",
        "12-3/home.json\n",
        "data/12-3/home.json",
        "",
    ],
)
def test_only_known_data_files_have_a_key(path: str) -> None:
    with pytest.raises(ValueError, match="不是認得的示範站資料檔"):
        demo_site_key(path)


@pytest.mark.parametrize(
    "key",
    [
        "12-3/home.json",
        "data/",
        "data/12-3/",
        "data/12-3/unknown.json",
        "data/data/12-3/home.json",
        "database/12-3/home.json",
        "backups/12-3/home.json",
        "openalex/12-3/home.json",
        "",
    ],
)
def test_keys_outside_the_demo_site_are_not_recognized(key: str) -> None:
    assert demo_site_export_id(key) is None
    assert not is_demo_site_key(key)


def test_the_manifest_can_be_read_and_written_but_belongs_to_no_export() -> None:
    assert DEMO_SITE_MANIFEST_KEY == "data/manifest.json"
    assert is_demo_site_key(DEMO_SITE_MANIFEST_KEY)
    # 沒有編號＝移除時不收（清理碰不到它）。
    assert demo_site_export_id(DEMO_SITE_MANIFEST_KEY) is None


# --- 設定 ---------------------------------------------------------------------------------------


def test_complete_settings_have_no_problem() -> None:
    assert demo_site_problems(_settings(object_store_bucket="test-private"), env_name) == []


@pytest.mark.parametrize("field", DEMO_SITE_FIELDS)
@pytest.mark.parametrize("empty", [None, "  "], ids=["missing", "blank"])
def test_every_missing_field_is_named(field: str, empty: str | None) -> None:
    problems = demo_site_problems(_settings(**{field: empty}), env_name)

    assert problems == [f"缺少環境變數 {env_name(field)}"]
    assert env_name(field).startswith("RADAR_DEMO_OBJECT_STORE_")


@pytest.mark.parametrize(
    "other",
    ["test-public-bucket", " test-public-bucket ", "Test-Public-Bucket"],
    ids=["same", "spaces", "case"],
)
def test_the_public_bucket_must_not_be_the_private_one(other: str) -> None:
    # 示範站的內容任何人都讀得到：和原始資料、備份、PDF 用同一個 bucket 就拒絕。
    problems = demo_site_problems(_settings(object_store_bucket=other), env_name)

    assert problems == [
        "環境變數 RADAR_DEMO_OBJECT_STORE_BUCKET 和 RADAR_OBJECT_STORE_BUCKET 是同一個 bucket"
        "（示範站是公開的，要分開）"
    ]


@pytest.mark.parametrize(
    "endpoint",
    ["storage.example.org", "ftp://storage.example.org", "https://", "https://x.example.org:99999"],
)
def test_a_malformed_endpoint_is_a_problem(endpoint: str) -> None:
    problems = demo_site_problems(_settings(demo_object_store_endpoint_url=endpoint), env_name)

    assert len(problems) == 1
    assert "RADAR_DEMO_OBJECT_STORE_ENDPOINT_URL 格式不對" in problems[0]


@pytest.mark.parametrize(
    "extra",
    ["/test-public-bucket", "/test-public-bucket/", "//", "?x=1", "?", "#x", "#"],
)
def test_an_endpoint_with_more_than_the_host_is_a_problem(extra: str) -> None:
    # 從後台複製網址時常會連 bucket 名稱一起貼上：檔會寫到別的位置，讀回來也都對，公開站卻不更新。
    problems = demo_site_problems(
        _settings(demo_object_store_endpoint_url=f"https://storage.example.org{extra}"), env_name
    )

    assert problems == [
        "環境變數 RADAR_DEMO_OBJECT_STORE_ENDPOINT_URL 格式不對"
        "（要是 https:// 或 http:// 開頭，只填到主機名稱，後面不要接 bucket）"
    ]


@pytest.mark.parametrize("user", ["someone@", "someone:test-secret@", "@"])
def test_an_endpoint_with_a_user_name_is_a_problem(user: str) -> None:
    endpoint = f"https://{user}storage.example.org"

    [problem] = demo_site_problems(_settings(demo_object_store_endpoint_url=endpoint), env_name)

    assert "格式不對" in problem
    assert "test-secret" not in problem


@pytest.mark.parametrize("extra", ["", "/", ":9000", ":9000/"])
def test_an_endpoint_with_only_the_host_is_fine(extra: str) -> None:
    endpoint = f"https://storage.example.org{extra}"

    assert demo_site_problems(_settings(demo_object_store_endpoint_url=endpoint), env_name) == []


def test_problems_never_contain_the_values() -> None:
    settings = _settings(
        demo_object_store_endpoint_url="ftp://hidden.example.org",
        demo_object_store_region=None,
        object_store_bucket=COMPLETE["demo_object_store_bucket"],
    )

    text = " ".join(demo_site_problems(settings, env_name))

    for value in ("hidden", "test-public-bucket", "test-access-key", "test-secret-key"):
        assert value not in text


# --- 保留哪幾版 ---------------------------------------------------------------------------------


def test_the_latest_successful_exports_are_kept() -> None:
    succeeded = ["5-1", "4-1", "3-2", "3-1", "2-1"]  # 由新到舊

    assert exports_to_remove(succeeded, succeeded, {"5-1"}, keep=4) == ["2-1"]
    assert exports_to_remove(succeeded, succeeded, {"5-1"}, keep=9) == []


def test_the_pointed_version_is_kept_even_when_it_is_old() -> None:
    succeeded = ["5-1", "4-1", "3-1", "2-1", "1-1"]

    assert exports_to_remove(succeeded, succeeded, {"1-1"}, keep=2) == ["2-1", "3-1"]


def test_unfinished_exports_are_removed_and_do_not_use_up_the_quota() -> None:
    present = ["5-1", "4-9", "4-2", "4-1", "3-1"]

    assert exports_to_remove(present, ["5-1", "4-1", "3-1"], {"5-1"}, keep=3) == ["4-2", "4-9"]


def test_only_versions_that_exist_on_that_side_count_towards_the_quota() -> None:
    # 開關關著時匯出過的 6-1、7-1 只在本機成功：公開站上算它自己有的最近兩版。
    succeeded = ["7-1", "6-1", "5-1", "4-1", "3-1"]

    assert exports_to_remove(["5-1", "4-1", "3-1"], succeeded, {"5-1"}, keep=2) == ["3-1"]


def test_similar_numbers_are_different_exports() -> None:
    # 清 `12-2` 不能連 `12-20` 一起清；排序照數字（`2-9` 比 `2-10` 舊）。
    assert exports_to_remove(["12-2", "12-20", "1-2"], ["12-20", "1-2"], {"12-20"}, keep=2) == [
        "12-2"
    ]
    assert exports_to_remove(["2-10", "2-9", "3-1"], ["3-1"], {"3-1"}, keep=1) == ["2-9", "2-10"]


def test_keeping_none_is_refused() -> None:
    with pytest.raises(ValueError, match="至少是 1"):
        exports_to_remove(["1-1"], ["1-1"], set(), keep=0)
