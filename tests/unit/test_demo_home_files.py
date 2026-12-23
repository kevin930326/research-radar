"""示範站首頁的檔（Story 13.1）：`home.json`、`galaxy.json`、`titles.json` 的識別碼、manifest 的
「本週新增」，與三種格式的 manifest。

拿給前端的範例資料（`web/e2e/fixtures/demo-preview/`，全部是假論文）當作一份正常的匯出，逐項改壞，
確認擋下它的就是說的那一項（問題清單只有那一條）。
"""

import json
import uuid
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from radar.domain.demo_export import (
    MANIFEST_FILE,
    PREVIEW_DIR,
    DemoGalaxy,
    DemoHome,
    DemoManifest,
    DemoManifestV1,
    DemoManifestV2,
    DemoTitles,
    check_demo_files,
    check_demo_titles,
)
from radar.services import demo_export as service

ROOT = Path(__file__).resolve().parents[2]
PREVIEW = ROOT / "web" / "e2e" / "fixtures" / "demo-preview"
# 真的由舊版程式寫出來的範例 manifest（假論文），從 git 歷史逐字取出：格式 1 是 b8298c2e、格式 2 是
# d340a7ee 的 `web/e2e/fixtures/demo-preview/manifest.json`。
OLD_MANIFESTS = ROOT / "tests" / "fixtures" / "demo_manifests"
INDEX = "2-1/papers-index.json"
TITLES = "2-1/titles.json"
HOME = "2-1/home.json"
GALAXY = "2-1/galaxy.json"
SHARD = "2-1/papers/000.json"
JOURNAL_KEYS = [journal["key"] for journal in json.loads((PREVIEW / HOME).read_bytes())["journals"]]

_Change = Callable[[Any], None]


def _files() -> dict[str, bytes]:
    return {
        path.relative_to(PREVIEW).as_posix(): path.read_bytes()
        for path in sorted(PREVIEW.rglob("*"))
        if path.is_file()
    }


def _load(path: str) -> Any:
    return json.loads(_files()[path])


def _edited(path: str, change: _Change) -> dict[str, bytes]:
    files = _files()
    data = json.loads(files[path])
    change(data)
    return {**files, path: json.dumps(data, ensure_ascii=False).encode("utf-8")}


def _ids(flag: str | None = None) -> list[uuid.UUID]:
    index = _load(INDEX)
    flags = [True] * len(index["id"]) if flag is None else index[flag]
    return [uuid.UUID(paper_id) for paper_id, keep in zip(index["id"], flags, strict=True) if keep]


def _problems(files: dict[str, bytes], *, excluded: tuple[uuid.UUID, ...] = ()) -> list[str]:
    return check_demo_files(
        files,
        full_paper_ids=_ids("has_full_content"),
        forbidden=[],
        eligible_paper_ids=_ids(),
        excluded_paper_ids=excluded,
        journal_keys=JOURNAL_KEYS,
    )


def test_the_example_passes() -> None:
    assert _problems(_files()) == []


# --- manifest：本週新增 -----------------------------------------------------------------------


def test_a_wrong_new_this_week_count_fails() -> None:
    want = sum(_load(INDEX)["is_new_this_week"])
    assert want > 0

    def bump(data: dict[str, Any]) -> None:
        data["summary"]["new_this_week_count"] += 1

    assert _problems(_edited(MANIFEST_FILE, bump)) == [
        f"{MANIFEST_FILE}：summary.new_this_week_count（{want + 1}）和 papers-index.json 重算的"
        f"（{want}）不同"
    ]


# --- titles.json 的識別碼 ----------------------------------------------------------------------


def _swap(column: str, first: int = 0, second: int = 1) -> _Change:
    def change(data: dict[str, Any]) -> None:
        values = data[column]
        assert values[first] != values[second]
        values[first], values[second] = values[second], values[first]

    return change


def test_titles_whose_ids_are_not_the_index_rows_fail() -> None:
    first = _load(INDEX)["id"][0]

    assert _problems(_edited(TITLES, _swap("id"))) == [
        f"{TITLES}：識別碼和 papers-index.json 不同（2 列，第一個是論文 {first}）"
    ]


def test_titles_on_the_wrong_rows_fail() -> None:
    # 識別碼都對、只有標題對調：訪客會看到別篇的標題。原因不印標題。
    first = _load(INDEX)["id"][0]
    swapped = _edited(TITLES, _swap("titles"))

    assert _problems(swapped) == []  # 識別碼的核對看不出來
    assert check_demo_titles(swapped) == [
        f"{TITLES}：標題和分片檔的書目不同（2 列，第一個是論文 {first}）"
    ]
    assert check_demo_titles(_files()) == []


def test_titles_are_compared_with_the_shards_of_every_paper() -> None:
    # 分片檔裡沒有那一篇也算不同；標題檔壞掉、少一列時由識別碼那一項報，這裡不重複報。
    files = _files()
    without_shards = {path: content for path, content in files.items() if path != SHARD}
    count = len(_load(INDEX)["id"])

    (problem,) = check_demo_titles(without_shards)
    assert problem.startswith(f"{TITLES}：標題和分片檔的書目不同（{count} 列")
    assert check_demo_titles({**files, TITLES: b"not json"}) == []
    assert check_demo_titles(_edited(TITLES, lambda data: data["titles"].pop())) == []


def test_a_missing_title_row_fails_even_when_the_model_accepts_it() -> None:
    def drop(data: dict[str, Any]) -> None:
        data["id"].pop()
        data["titles"].pop()

    assert _problems(_edited(TITLES, drop)) == [
        f"{TITLES}：列數和 papers-index.json 不同，或欄位的形狀不對"
    ]


def test_titles_need_one_unique_id_per_row() -> None:
    data = _load(TITLES)

    with pytest.raises(ValidationError, match="篇數要一樣"):
        DemoTitles.model_validate({**data, "id": data["id"][1:]})
    with pytest.raises(ValidationError, match="不能重複"):
        DemoTitles.model_validate({**data, "id": [data["id"][1], *data["id"][1:]]})
    with pytest.raises(ValidationError, match="id"):
        DemoTitles.model_validate({key: value for key, value in data.items() if key != "id"})


# --- galaxy.json 逐列核對 -----------------------------------------------------------------------


def _set(column: str, value: object, row: int = 0) -> _Change:
    def change(data: dict[str, Any]) -> None:
        assert data[column][row] != value
        data[column][row] = value

    return change


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        (_set("year", 1999), "year 和 papers-index.json 不同"),
        (_set("year", None), "year 和 papers-index.json 不同"),
        (_set("has_abstract", False), "has_abstract 和 papers-index.json 不同"),
        (_set("journal", 0), "期刊換回代號和 papers-index.json 不同"),
        (_set("journal", None), "期刊換回代號和 papers-index.json 不同"),
        (_set("journal", 14), "期刊的位置不在 home.json 的期刊清單裡"),
        (_set("cited_by_count", 3), "被引用次數和分片檔的書目不同"),
        (_set("cited_by_count", None), "被引用次數和分片檔的書目不同"),
    ],
    ids=[
        "年份",
        "少了年份",
        "有沒有摘要",
        "別本期刊",
        "少了期刊",
        "期刊超出範圍",
        "被引用次數",
        "少了被引用次數",
    ],
)
def test_a_galaxy_row_that_does_not_match_fails(change: _Change, reason: str) -> None:
    first = _load(INDEX)["id"][0]

    assert _problems(_edited(GALAXY, change)) == [
        f"{GALAXY}：{reason}（1 列，第一個是論文 {first}）"
    ]


def _retype(column: str, before: object, after: object) -> _Change:
    """第一列原本是 `before`，換成相等、但型別不同的 `after`。"""

    def change(data: dict[str, Any]) -> None:
        assert data[column][0] == before == after
        assert type(data[column][0]) is type(before) is not type(after)
        data[column][0] = after

    return change


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        (_set("journal", -1), "期刊的位置不在 home.json 的期刊清單裡"),
        (_set("journal", True), "期刊的位置不在 home.json 的期刊清單裡"),
        (_retype("has_abstract", True, 1), "has_abstract 和 papers-index.json 不同"),
        (_retype("year", 2025, 2025.0), "year 和 papers-index.json 不同"),
        (_set("cited_by_count", "0"), "被引用次數和分片檔的書目不同"),
    ],
    ids=["負的位置", "位置是 True", "1 當成 True", "2025.0 當成 2025", "次數是字串"],
)
def test_values_the_model_would_also_refuse_fail_the_row_check(
    change: _Change, reason: str
) -> None:
    # 直接看 JSON，不靠模型：True 不等於 1、2025.0 不等於 2025、負的位置不會從清單尾端數回來。
    first = _load(INDEX)["id"][0]

    problems = [p for p in _problems(_edited(GALAXY, change)) if "白名單模型" not in p]

    assert problems == [f"{GALAXY}：{reason}（1 列，第一個是論文 {first}）"]


def test_a_galaxy_with_one_row_missing_fails() -> None:
    def drop(data: dict[str, Any]) -> None:
        for column in ("year", "has_abstract", "cited_by_count", "journal"):
            data[column].pop()

    assert _problems(_edited(GALAXY, drop)) == [
        f"{GALAXY}：列數和 papers-index.json 不同，或欄位的形狀不對"
    ]


def test_an_untracked_journal_is_null_on_both_sides() -> None:
    # 沒對到追蹤的期刊：索引與 galaxy.json 都是 null 才算一樣（計數方塊那一項會另外報，這裡不看）。
    def no_journal(data: dict[str, Any]) -> None:
        data["journal"][0] = None

    files = _edited(INDEX, no_journal)
    galaxy = _load(GALAXY)
    no_journal(galaxy)
    both = {**files, GALAXY: json.dumps(galaxy).encode()}

    assert [p for p in _problems(both) if p.startswith(GALAXY)] == []
    assert [p for p in _problems(files) if p.startswith(GALAXY)] != []


@pytest.mark.parametrize("path", [HOME, GALAXY, TITLES])
def test_home_files_from_another_export_fail(path: str) -> None:
    def other(data: dict[str, Any]) -> None:
        data["snapshot"]["number"] = 1
        data["export_id"] = "1-1"

    assert _problems(_edited(path, other)) == [
        f"{path}：snapshot 和 papers-index.json 不同",
        f"{path}：export_id 和 papers-index.json 不同",
    ]


@pytest.mark.parametrize("path", [HOME, GALAXY, TITLES])
def test_broken_home_files_are_reported_without_echoing_them(path: str) -> None:
    problems = _problems({**_files(), path: b'{"secret": "hidden-text"'})

    reason = "無法和 papers-index.json 對照（沒有索引或不是合法的 JSON）"
    assert f"{path}：{reason}" in problems
    assert all("hidden-text" not in problem for problem in problems)


def test_galaxy_cannot_be_checked_without_home() -> None:
    files = {path: content for path, content in _files().items() if path != HOME}

    assert f"{GALAXY}：讀不到 home.json 的期刊清單，無法核對期刊" in _problems(files)


# --- home.json ------------------------------------------------------------------------------


def _mention(text: str) -> _Change:
    # 欄位名是編的（模型會先報多了欄位）：檢查不看欄位名，只看字串長得像不像識別碼。
    def change(data: dict[str, Any]) -> None:
        data["made_up"] = {"anything": [text]}

    return change


def _home_reasons(files: dict[str, bytes], **options: Any) -> list[str]:
    return [p for p in _problems(files, **options) if p.startswith(HOME) and "白名單模型" not in p]


@pytest.mark.parametrize(
    "written",
    [
        str,
        lambda paper_id: f"/papers/{paper_id}?from=home",
        lambda paper_id: str(paper_id).upper(),
        lambda paper_id: paper_id.hex,
    ],
    ids=["原樣", "夾在網址裡", "大寫", "沒有連字號"],
)
def test_home_may_only_mention_papers_with_full_content(
    written: Callable[[uuid.UUID], str],
) -> None:
    full = _ids("has_full_content")[0]
    biblio_only = next(paper_id for paper_id in _ids() if paper_id not in _ids("has_full_content"))

    assert _home_reasons(_edited(HOME, _mention(written(full)))) == []
    # 不在 demo_full_paper 的論文（ADR-0007 第 5 項的首頁部分）。
    assert _home_reasons(_edited(HOME, _mention(written(biblio_only)))) == [
        f"{HOME}：不在 demo_full_paper 的論文 {biblio_only} 出現在首頁的資料裡"
    ]
    # 有完整內容、但出版社在排除清單裡的（第 6 項的首頁部分）。
    assert _home_reasons(_edited(HOME, _mention(written(full))), excluded=(full,)) == [
        f"{HOME}：排除清單裡的出版社或期刊的論文 {full} 出現在首頁的資料裡"
    ]


def test_an_id_used_as_a_field_name_is_found_too() -> None:
    unknown = uuid.uuid4()

    def as_key(data: dict[str, Any]) -> None:
        data[str(unknown)] = 1

    assert _home_reasons(_edited(HOME, as_key)) == [
        f"{HOME}：不在 demo_full_paper 的論文 {unknown} 出現在首頁的資料裡"
    ]


def test_home_only_accepts_an_empty_discovery_card() -> None:
    data = _load(HOME)
    assert data["discovery"] is None

    with pytest.raises(ValidationError, match="discovery"):
        DemoHome.model_validate({**data, "discovery": {"title": "x"}})
    with pytest.raises(ValidationError, match="discovery"):
        DemoHome.model_validate({key: value for key, value in data.items() if key != "discovery"})


def test_home_journals_are_listed_once_in_arm_order() -> None:
    data = _load(HOME)
    journals = data["journals"]

    with pytest.raises(ValidationError, match="旋臂順序"):
        DemoHome.model_validate({**data, "journals": journals[::-1]})
    with pytest.raises(ValidationError, match="代號不能重複"):
        DemoHome.model_validate(
            {**data, "journals": [{**journal, "key": "misq"} for journal in journals]}
        )


@pytest.mark.parametrize("column", ["id", "titles", "doi"])
def test_galaxy_has_no_room_for_ids_or_titles(column: str) -> None:
    data = _load(GALAXY)

    DemoGalaxy.model_validate(data)
    with pytest.raises(ValidationError, match="Extra inputs"):
        DemoGalaxy.model_validate({**data, column: ["x"] * len(data["year"])})
    with pytest.raises(ValidationError, match="每一欄的長度要一樣"):
        DemoGalaxy.model_validate({**data, "year": data["year"][1:]})


# --- 三種格式的 manifest --------------------------------------------------------------------------

_HOME_FILES = (HOME, GALAXY)


@pytest.mark.parametrize(
    ("model", "without"),
    [
        (DemoManifest, ()),
        (DemoManifestV2, _HOME_FILES),
        (DemoManifestV1, (*_HOME_FILES, "2-1/cube.json")),
    ],
    ids=["格式 3", "格式 2", "格式 1"],
)
def test_each_manifest_format_is_read_by_its_own_model_only(
    model: type[DemoManifest], without: tuple[str, ...]
) -> None:
    manifest = _load(MANIFEST_FILE)
    listed = [entry for entry in manifest["files"] if entry["path"] not in without]
    assert len(listed) == len(manifest["files"]) - len(without)
    old = {**manifest, "files": listed}

    assert model.model_validate(old).export_id == "2-1"
    for other in {DemoManifest, DemoManifestV2, DemoManifestV1} - {model}:
        with pytest.raises(ValidationError, match="不齊全"):
            other.model_validate(old)


@pytest.mark.parametrize(
    ("name", "model"),
    [("format-1.json", DemoManifestV1), ("format-2.json", DemoManifestV2)],
    ids=["格式 1", "格式 2"],
)
def test_manifests_written_by_older_versions_are_read(
    tmp_path: Path, name: str, model: type[DemoManifest]
) -> None:
    # 上一條的舊格式是拿新版刪欄位造的；這裡讀真的舊檔。
    (tmp_path / PREVIEW_DIR).mkdir()
    (tmp_path / PREVIEW_DIR / MANIFEST_FILE).write_bytes((OLD_MANIFESTS / name).read_bytes())

    with service._open_output(tmp_path) as out:
        manifest = service._read_manifest(out)

    assert type(manifest) is model
    assert (manifest.export_id, manifest.summary.paper_count) == ("2-1", 60)
