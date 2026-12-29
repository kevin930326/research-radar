"""示範站匯出的首頁資料與全文比對（Story 13.1、ADR-0007、ADR-0061）對真的 PostgreSQL。

- `home.json`、`galaxy.json` 和其他檔用同一份論文清單組；`titles.json` 帶識別碼。
- 排除清單的出版社（IEEE）的論文只有書目與分類標籤；它的摘要或 AI 產出就算被放進**別篇**論文的欄位，
  全文比對也擋得下。
- 摘要來源是 Semantic Scholar 的論文，摘要、AI 產出與分類標籤都不輸出（FR-11）。
- 首頁沒有發現卡：匯出照常完成（AR-60）。

測試資料全部是自己編的假論文，每個測試一個全新、已遷移的資料庫。
"""

import dataclasses
import gc
import json
import logging
import uuid
import weakref
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from structlog.testing import capture_logs
from typer.testing import CliRunner, Result

from radar.domain.contracts import doi_url
from radar.domain.demo_export import (
    CUBE_FILE,
    GALAXY_FILE,
    HOME_FILE,
    MANIFEST_FILE,
    PREVIEW_DIR,
    DemoExportFailure,
)
from radar.domain.demo_text_check import MIN_COMPARED_CHARS, WithheldText
from radar.domain.papers import AbstractSource
from radar.domain.viewer import PublicViewer
from radar.entrypoints.cli import app
from radar.repo.ai_outputs import list_demo_withheld_ai_texts
from radar.repo.db import Database
from radar.repo.papers import (
    find_paper_llm_source,
    list_demo_paper_facts,
    list_demo_withheld_abstracts,
)
from radar.services import demo_export as service
from radar.services.demo_export import DemoExportCheckError, queue_demo_export, run_demo_export
from tests.database import ROOT, TestDatabase, migrate
from tests.demo_export_support import (
    IEEE_ID,
    IEEE_NAME,
    IO,
    TEM,
    PaperSpec,
    demo_doi,
    demo_setup,
    preview_specs,
    publish_snapshots,
    real_scope,
    seed_papers,
)
from tests.integration.test_demo_export import (
    SYSTEM,
    _all_text,
    _assert_unchanged,
    _clock,
    _export,
    _files,
    _papers,
    _rows,
)
from tests.integration.test_effective_views import (
    insert_header,
    insert_research_model,
    insert_run,
)
from tests.llm_support import execute

# 編的 IEEE 摘要：有大小寫、換行、連續空白，比 `MIN_COMPARED_CHARS` 長得多。
IEEE_ABSTRACT = (
    "Made Up Abstract about widget portfolios.\n\n"
    "We surveyed 212 imaginary Engineering Managers,\n"
    "and found that   fictional widgets align with (invented) roadmaps 50% of the time."
)
IEEE_OLD_ABSTRACT = "An older made up abstract from the other source, no longer the current one."
# 編的 AI 產出，每一欄一段，都比 `MIN_COMPARED_CHARS` 長。
AI_TEXTS = {
    "research_question": (
        "（假資料一）想像中的工程主管在什麼情況下，會把虛構的小工具組合排進下一年度的產品藍圖裡面？"
    ),
    "method": (
        "（假資料二）對兩百一十二位想像中的工程主管發問卷，再用編出來的結構方程模型分析每一個構面。"
    ),
    "theory": (
        "（假資料三）以虛構的資源配置理論為基礎，加上想像中的動態能力觀點，"
        "解釋小工具組合怎麼和藍圖對齊。"
    ),
    "findings": (
        "（假資料四）小工具組合和編出來的產品藍圖對齊的時候，想像中的專案績效"
        "會比較好，沒對齊就看不出差別。"
    ),
    "definition": "The degree to which an imaginary widget portfolio matches the made up roadmap.",
    "sentence": "H1: Widget portfolio alignment is positively related to imaginary performance.",
    "result_quote": "alignment had a positive effect on imaginary performance (beta = .31)",
}


@pytest.fixture
def db(fresh_database: TestDatabase) -> TestDatabase:
    migrate(fresh_database)
    return fresh_database


@pytest.fixture
def database(db: TestDatabase) -> Database:
    return Database(db.app_url, connect_timeout=5, pool_size=2)


def _set_abstract(db: TestDatabase, paper_id: uuid.UUID, content: str) -> None:
    execute(
        db,
        "UPDATE paper_abstract SET content = %s WHERE paper_id = %s AND is_current",
        content,
        paper_id,
    )


def _add_ai_texts(db: TestDatabase, paper_id: uuid.UUID, texts: dict[str, str]) -> None:
    """這一篇有效的中文重點與研究模型（構面、假設），文字用 `texts`。"""
    summary = {key: texts[key] for key in ("research_question", "method", "theory", "findings")}
    insert_header(db, paper_id, "zh_summary", summary)
    model_id = insert_research_model(db, paper_id, country="taiwan")
    execute(
        db,
        "UPDATE construct_mention SET definition = %s"
        " WHERE research_model_id = %s AND name_en = 'Trust'",
        texts["definition"],
        model_id,
    )
    execute(
        db,
        "UPDATE hypothesis SET sentence = %s, result_quote = %s WHERE research_model_id = %s",
        texts["sentence"],
        texts["result_quote"],
        model_id,
    )


def _ieee_and_open(db: TestDatabase, database: Database) -> dict[str, uuid.UUID]:
    """一篇 IEEE（CC BY、有摘要、三種 AI 產出都備齊，另外有一筆沒在用的 Semantic Scholar 摘要）與
    一篇可以公開的論文。"""
    ids = seed_papers(
        db,
        database,
        [
            PaperSpec("ieee", 1, issn_l=IO, publisher_id=IEEE_ID, publisher_name=IEEE_NAME),
            PaperSpec("open", 2, zh_summary=True, research_model=True),
        ],
        snapshots=publish_snapshots(db),
    )
    _set_abstract(db, ids["ieee"], IEEE_ABSTRACT)
    execute(
        db,
        "INSERT INTO paper_abstract (paper_id, source, content, is_current)"
        " VALUES (%s, 'semantic_scholar', %s, false)",
        ids["ieee"],
        IEEE_OLD_ABSTRACT,
    )
    _add_ai_texts(db, ids["ieee"], AI_TEXTS)
    return ids


def _leak(monkeypatch: pytest.MonkeyPatch, into: uuid.UUID, text: str) -> None:
    """組檔那一側出錯：讀 `into` 這一篇的摘要時拿到 `text`。"""
    real = find_paper_llm_source

    def wrong(viewer: Any, connection: Any, paper_id: uuid.UUID, *, for_update: bool) -> Any:
        source = real(viewer, connection, paper_id, for_update=for_update)
        if paper_id != into or source is None or source.abstract is None:
            return source
        abstract = dataclasses.replace(source.abstract, content=text)
        return dataclasses.replace(source, abstract=abstract)

    monkeypatch.setattr(service, "find_paper_llm_source", wrong)


def _problems(database: Database, output: Path) -> list[str]:
    run = queue_demo_export(SYSTEM, database)
    with pytest.raises(DemoExportCheckError) as caught:
        run_demo_export(SYSTEM, database, demo_setup(), run.id, output, clock=_clock)
    return caught.value.problems


def _withheld_reason(
    ids: dict[str, uuid.UUID],
    path: str = "2-2/papers/000.json",
    *,
    of: str = "ieee",
    kind: str = "摘要",
) -> str:
    """`of` 那一篇的文字，在可以公開的那一篇（`open`）裡找到。"""
    return (
        f"{path}：出現排除清單裡的出版社或期刊的論文 {ids[of]} 的不公開文字"
        f"（{kind}，在論文 {ids['open']} 裡找到）"
    )


def _cli(db: TestDatabase, output: Path) -> Result:
    env = {
        "DATABASE_URL": db.app_url,
        "RADAR_CONFIG_DIR": str(ROOT / "config"),
        "RADAR_DEMO_EXPORT_DIR": str(output),
    }
    # 指令會設定日誌：結束後把 root logger 的 handler 換回原本的（見 test_coverage_cli）。
    root = logging.getLogger()
    before = list(root.handlers)
    try:
        return CliRunner().invoke(app, ["export-demo"], env=env)
    finally:
        root.handlers[:] = before


# --- home.json、galaxy.json、titles.json ------------------------------


def test_home_and_galaxy_describe_the_same_papers_as_the_index(
    db: TestDatabase, database: Database, tmp_path: Path
) -> None:
    specs = preview_specs(count=20)
    specs[0] = dataclasses.replace(specs[0], extra={"cited_by_count": 57})
    specs[1] = dataclasses.replace(specs[1], extra={"cited_by_count": None})
    seed_papers(db, database, specs, snapshots=publish_snapshots(db))

    _export(database, tmp_path)

    files = {path: json.loads(content) for path, content in _files(tmp_path).items()}
    home, galaxy = files[f"2-1/{HOME_FILE}"], files[f"2-1/{GALAXY_FILE}"]
    index, titles = files["2-1/papers-index.json"], files["2-1/titles.json"]
    # 期刊清單是設定檔裡全部的期刊（不只有論文的那幾本），照旋臂順序。
    configured = demo_setup().journals
    assert [journal["key"] for journal in home["journals"]] == [
        journal.key for journal in configured.arm_journals()
    ]
    assert len(home["journals"]) == len(configured.journals) == 14
    assert home["journals"][6] == {
        "key": "im",
        "short_name": "I&M",
        "name": "Information & Management",
        "arm_order": 6,
    }
    # 星系的每一列和索引同一篇；期刊存清單裡的位置。
    assert len(index["id"]) == 20
    assert titles["id"] == index["id"]
    assert galaxy["year"] == index["year"]
    assert galaxy["has_abstract"] == index["has_abstract"]
    assert [home["journals"][position]["key"] for position in galaxy["journal"]] == index["journal"]
    by_title = {title: at for at, title in enumerate(titles["titles"])}
    first, second = by_title["Fake Paper 1: full content"], by_title[_title(specs[1])]
    assert (galaxy["cited_by_count"][first], galaxy["cited_by_count"][second]) == (57, None)
    # 只有畫星星要的欄位：不含標題、摘要、識別碼（ADR-0007「檔案」）。
    assert set(galaxy) == {
        "snapshot",
        "export_id",
        "year",
        "has_abstract",
        "cited_by_count",
        "journal",
    }
    assert set(home) == {"snapshot", "export_id", "journals", "discovery"}


def _title(spec: PaperSpec) -> str:
    return f"Fake Paper {spec.number}: {spec.name.replace('_', ' ')}"


def test_export_over_a_manifest_without_the_home_files_upgrades_it(
    db: TestDatabase, database: Database, tmp_path: Path
) -> None:
    # 格式版本 2（有 cube.json、沒有首頁的兩個檔）的 manifest 讀得懂它指向 2-1，照常換成新版。
    seed_papers(db, database, [PaperSpec("a", 1)], snapshots=publish_snapshots(db))
    _export(database, tmp_path)
    preview = tmp_path / PREVIEW_DIR
    old = {f"2-1/{HOME_FILE}", f"2-1/{GALAXY_FILE}"}
    for path in old:
        (preview / path).unlink()
    manifest = json.loads((preview / MANIFEST_FILE).read_bytes())
    manifest["files"] = [entry for entry in manifest["files"] if entry["path"] not in old]
    assert f"2-1/{CUBE_FILE}" in {entry["path"] for entry in manifest["files"]}
    (preview / MANIFEST_FILE).write_bytes(json.dumps(manifest).encode())

    result = _export(database, tmp_path)

    assert result.export_id == "2-2"
    upgraded = json.loads((preview / MANIFEST_FILE).read_bytes())
    listed = {entry["path"] for entry in upgraded["files"]}
    assert {f"2-2/{HOME_FILE}", f"2-2/{GALAXY_FILE}"} <= listed
    assert _rows(db)[-1] == (2, "succeeded", None)


# --- 排除清單的出版社（IEEE）------------------------------------------------------------------


def test_an_ieee_paper_has_only_biblio_and_labels(
    db: TestDatabase, database: Database, tmp_path: Path
) -> None:
    # 授權是 CC BY、有摘要、三種 AI 產出都備齊：匯出後仍然只有書目與分類標籤。
    ids = _ieee_and_open(db, database)

    result = _export(database, tmp_path)

    papers = {paper["biblio"]["biblio"]["id"]: paper for paper in _papers(tmp_path).values()}
    ieee = papers[str(ids["ieee"])]
    assert ieee["full"] is None
    assert ieee["biblio"]["has_abstract"] is True
    assert (ieee["biblio"]["has_full_content"], ieee["biblio"]["demo_eligible"]) == (False, False)
    assert ieee["biblio"]["classification"]["value"]["topic"]["keys"] == ["erp"]
    assert papers[str(ids["open"])]["full"] is not None
    text = _all_text(tmp_path)
    for secret in ("widget", "Widget", "假資料一", "假資料二", "假資料三", "假資料四"):
        assert secret not in text
    # 比對真的讀到了這一篇的摘要與七段 AI 產出，沒有跳過。
    assert result.excluded_count == 1
    assert result.withheld is not None
    assert dataclasses.astuple(result.withheld) == (1, 0, 7, 7)


def _as_is(text: str) -> str:
    return text


def _collapsed(text: str) -> str:
    return " ".join(text.split())


def _full_width(text: str) -> str:
    return "".join(chr(ord(char) + 0xFEE0) if "!" <= char <= "~" else char for char in text)


def _inside_other_text(text: str) -> str:
    return f"An open abstract that goes on.{text} And then it ends."


@pytest.mark.parametrize(
    "written",
    [_as_is, _collapsed, str.upper, _full_width, _inside_other_text],
    ids=["原樣", "換行收掉", "大小寫", "全形", "夾在別的文字中間"],
)
def test_an_ieee_abstract_inside_another_paper_fails_the_check(
    db: TestDatabase,
    database: Database,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    written: Callable[[str], str],
) -> None:
    # 組檔那一側出錯：可以公開的那一篇，摘要欄放的是 IEEE 那一篇的摘要。那一篇自己的欄位都合規，
    # 所以只有全文比對擋得下；原因要印出是哪一篇、在哪個檔。
    ids = _ieee_and_open(db, database)
    _export(database, tmp_path)
    before = _files(tmp_path)
    _leak(monkeypatch, ids["open"], written(IEEE_ABSTRACT))

    with capture_logs() as logs:
        problems = _problems(database, tmp_path)

    assert problems == [_withheld_reason(ids)]
    _assert_unchanged(db, tmp_path, before)
    # 日誌記了這次失敗與原因，但沒有摘要的內容。
    failed = [entry["problems"] for entry in logs if entry["event"] == "示範站匯出失敗"]
    assert failed == [problems]
    assert "widget" not in repr(logs).casefold()


@pytest.mark.parametrize("name", ["old_abstract", *AI_TEXTS])
def test_other_withheld_texts_inside_another_paper_fail_the_check(
    db: TestDatabase,
    database: Database,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    name: str,
) -> None:
    # 沒在用的那一筆摘要、中文重點的每一欄、構面的定義、假設的原句與結果原文也都比。
    ids = _ieee_and_open(db, database)
    _export(database, tmp_path)
    before = _files(tmp_path)
    old = name == "old_abstract"
    _leak(monkeypatch, ids["open"], IEEE_OLD_ABSTRACT if old else AI_TEXTS[name])

    kind = "摘要" if old else "AI 產出的文字"
    assert _problems(database, tmp_path) == [_withheld_reason(ids, kind=kind)]
    _assert_unchanged(db, tmp_path, before)


def _another(text: str) -> str:
    """另一篇的文字：中間插兩個字，兩段互相不包含。"""
    return f"{text[:20]}乙乙{text[20:]}"


@pytest.mark.parametrize("batch", ["第一批", "最後一批"])
@pytest.mark.parametrize("kind", ["摘要", "AI 產出的文字"])
def test_every_batch_of_excluded_papers_is_compared(
    db: TestDatabase,
    database: Database,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    batch: str,
    kind: str,
) -> None:
    # 正式的資料有好幾千篇排除論文，分很多批讀。這裡一批一篇、兩篇 IEEE（文字各不相同），第一批與
    # 最後一批那一篇的摘要、AI 產出放進可以公開的那一篇，都要擋下。
    ieee = PaperSpec("ieee", 1, issn_l=IO, publisher_id=IEEE_ID, publisher_name=IEEE_NAME)
    specs = [ieee, dataclasses.replace(ieee, name="other", number=2), PaperSpec("open", 3)]
    ids = seed_papers(db, database, specs, snapshots=publish_snapshots(db))
    texts = {
        "ieee": (IEEE_ABSTRACT, AI_TEXTS),
        "other": (_another(IEEE_ABSTRACT), {key: _another(AI_TEXTS[key]) for key in AI_TEXTS}),
    }
    for name, (abstract, ai_texts) in texts.items():
        _set_abstract(db, ids[name], abstract)
        _add_ai_texts(db, ids[name], ai_texts)
    sizes: list[int] = []

    def spy(viewer: Any, connection: Any, paper_ids: Any) -> list[WithheldText]:
        sizes.append(len(paper_ids))
        return list_demo_withheld_ai_texts(viewer, connection, paper_ids)

    monkeypatch.setattr(service, "_WITHHELD_BATCH_SIZE", 1)
    monkeypatch.setattr(service, "list_demo_withheld_ai_texts", spy)
    in_order = sorted(texts, key=lambda name: ids[name])  # 一批一批讀的順序
    leaked = in_order[0 if batch == "第一批" else -1]
    abstract, ai_texts = texts[leaked]
    _leak(monkeypatch, ids["open"], abstract if kind == "摘要" else ai_texts["findings"])

    problems = _problems(database, tmp_path)

    assert problems == [_withheld_reason(ids, "2-1/papers/000.json", of=leaked, kind=kind)]
    assert sizes == [1, 1]


def test_nothing_else_catches_the_leaked_abstract(
    db: TestDatabase, database: Database, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # 反過來證明上面那幾條是全文比對擋下的：同一個情境，把全文比對換成什麼都不報，匯出就會通過，
    # IEEE 的摘要真的在輸出檔裡。
    ids = _ieee_and_open(db, database)
    _leak(monkeypatch, ids["open"], IEEE_ABSTRACT)
    monkeypatch.setattr(service, "check_withheld_text", lambda *_args, **_kwargs: [])

    _export(database, tmp_path)

    papers = {paper["biblio"]["biblio"]["id"]: paper for paper in _papers(tmp_path).values()}
    assert papers[str(ids["open"])]["full"]["abstract"]["content"] == IEEE_ABSTRACT


def test_the_command_fails_and_names_the_paper_and_the_file(
    db: TestDatabase, database: Database, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ids = _ieee_and_open(db, database)
    _export(database, tmp_path)
    before = _files(tmp_path)
    _leak(monkeypatch, ids["open"], IEEE_ABSTRACT)

    result = _cli(db, tmp_path)

    assert result.exit_code == 1
    assert "自我檢查沒過，沒有寫任何檔、manifest.json 沒換：" in result.output
    assert f"- {_withheld_reason(ids)}" in result.output
    assert "widget" not in result.output.casefold()
    _assert_unchanged(db, tmp_path, before)


def test_titles_on_the_wrong_rows_fail_the_export(
    db: TestDatabase, database: Database, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # 組檔那一側出錯：標題檔的識別碼都對，只有標題對調。
    seed_papers(db, database, preview_specs(count=3), snapshots=publish_snapshots(db))
    real = service._data_files

    def wrong(*args: Any) -> dict[str, bytes]:
        files = real(*args)
        titles = json.loads(files["2-1/titles.json"])
        titles["titles"][:2] = titles["titles"][1::-1]
        return {**files, "2-1/titles.json": json.dumps(titles).encode("utf-8")}

    monkeypatch.setattr(service, "_data_files", wrong)

    (problem,) = _problems(database, tmp_path)

    assert problem.startswith("2-1/titles.json：標題和分片檔的書目不同（2 列，第一個是論文 ")
    assert "Fake Paper" not in problem
    assert _files(tmp_path) == {}


def test_ignoring_the_exclusion_list_while_building_fails_the_command(
    db: TestDatabase, database: Database, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # 組檔那一側漏看排除設定（資料庫裡又留著舊的 demo_eligible = true）：IEEE 那一篇會帶著完整
    # 內容。這一種由既有的第 6、7 項擋下（全文比對也會報）。設定檔本身寫錯或少列時不是這樣：自我檢查
    # 用同一份清單，擋不住；正式的設定一定有 IEEE 由 tests/unit/test_demo_eligible.py 鎖住。
    ids = _ieee_and_open(db, database)
    _export(database, tmp_path)
    before = _files(tmp_path)
    execute(db, "UPDATE paper SET demo_eligible = true WHERE id = %s", ids["ieee"])
    monkeypatch.setattr(service, "demo_eligible_for", lambda stored, *_args: stored)

    result = _cli(db, tmp_path)

    paper = f"排除清單裡的出版社或期刊的論文 {ids['ieee']}"
    assert result.exit_code == 1
    assert f"- 2-2/papers/000.json：{paper} 帶了完整內容" in result.output
    assert f"- 2-2/papers/000.json：{paper} 標成 demo_eligible" in result.output
    assert f"- 2-2/papers-index.json：{paper} 標成有完整內容" in result.output
    _assert_unchanged(db, tmp_path, before)


# --- 全文比對不能空轉、跳過的篇數 ------------------------------


def test_reading_no_excluded_abstract_fails_the_check(
    db: TestDatabase, database: Database, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # 索引說那一篇 IEEE 有摘要，讀到的卻是 0 篇（查詢寫壞了）：不能當成「沒有東西要比，通過」。
    _ieee_and_open(db, database)
    _export(database, tmp_path)
    before = _files(tmp_path)
    monkeypatch.setattr(service, "list_demo_withheld_abstracts", lambda *_args: [])

    problems = _problems(database, tmp_path)

    assert problems == [
        "2-2/papers-index.json：排除清單裡的出版社或期刊有 1 篇有摘要，"
        "其中 1 篇的摘要沒有讀到，全文比對不完整"
    ]
    _assert_unchanged(db, tmp_path, before)


def test_excluded_papers_without_abstracts_are_fine(
    db: TestDatabase, database: Database, tmp_path: Path
) -> None:
    spec = PaperSpec("ieee", 1, issn_l=TEM, abstract=False)
    seed_papers(db, database, [spec], snapshots=publish_snapshots(db))

    result = _export(database, tmp_path)

    assert result.excluded_count == 1
    assert result.withheld is not None
    assert dataclasses.astuple(result.withheld) == (0, 0, 0, 0)


def test_an_exclusion_list_that_matches_nothing_is_pointed_out(
    db: TestDatabase, database: Database, tmp_path: Path
) -> None:
    # 清單寫錯、一篇都沒對到時，和排除清單有關的檢查都沒有東西可以比。清單沒錯時也可能剛好沒有，
    # 所以不擋，只在日誌與指令的輸出說一聲。
    seed_papers(db, database, [PaperSpec("open", 1)], snapshots=publish_snapshots(db))

    with capture_logs() as logs:
        result = _export(database, tmp_path)

    assert result.excluded_count == 0
    warnings = [entry["event"] for entry in logs if entry["log_level"] == "warning"]
    assert "示範站的排除清單沒有對到任何論文，請確認清單的內容" in warnings
    printed = _cli(db, tmp_path)
    assert printed.exit_code == 0, printed.output
    lines = printed.output.splitlines()
    assert "排除清單的論文：共 0 篇" in lines
    assert "排除清單沒有對到任何論文：請確認 config/demo_publishers.yaml 沒有寫錯" in lines


def test_the_withheld_texts_are_read_before_any_check(
    db: TestDatabase, database: Database, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # 讀要比對的文字時出錯，會丟別的例外；那時還沒開始檢查，才不會有已經找到的問題跟著不見。
    _ieee_and_open(db, database)
    checked: list[str] = []

    def check(files: dict[str, bytes], **_kwargs: Any) -> list[str]:
        checked.extend(files)
        return []

    def broken(*_args: Any) -> list[WithheldText]:
        raise RuntimeError("made up")

    monkeypatch.setattr(service, "list_demo_withheld_ai_texts", broken)
    monkeypatch.setattr(service, "check_demo_files", check)
    run = queue_demo_export(SYSTEM, database)

    with pytest.raises(RuntimeError, match="made up"):
        run_demo_export(SYSTEM, database, demo_setup(), run.id, tmp_path, clock=_clock)

    assert checked == []


class _Facts(list[Any]):
    """讀出來的那一份論文清單；一般的 list 不能用弱參照看有沒有被放掉。"""


def test_paper_objects_are_released_before_the_withheld_texts_are_read(
    db: TestDatabase, database: Database, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # 一萬篇論文的物件不和檢查用的東西同時留在記憶體裡：開始讀要比對的文字時，讀出來的清單與每一篇
    # 的物件都已經放掉。
    _ieee_and_open(db, database)
    papers: list[weakref.ref[Any]] = []
    facts: list[weakref.ref[Any]] = []
    alive: list[tuple[int, int]] = []
    real_paper = service._paper
    real_withheld = service._withheld_texts

    def paper(*args: Any) -> Any:
        built = real_paper(*args)
        papers.append(weakref.ref(built))
        return built

    def paper_facts(*args: Any) -> Any:
        read = _Facts(list_demo_paper_facts(*args))
        facts.append(weakref.ref(read))
        return read

    def withheld(*args: Any) -> Any:
        gc.collect()
        alive.append(
            (
                sum(1 for ref in facts if ref() is not None),
                sum(1 for ref in papers if ref() is not None),
            )
        )
        return real_withheld(*args)

    monkeypatch.setattr(service, "_paper", paper)
    monkeypatch.setattr(service, "list_demo_paper_facts", paper_facts)
    monkeypatch.setattr(service, "_withheld_texts", withheld)

    result = _export(database, tmp_path)

    assert (len(facts), len(papers), alive) == (1, 2, [(0, 0)])
    assert (result.paper_count, result.full_content_count) == (2, 1)


def test_texts_that_are_too_short_or_the_title_are_skipped_and_counted(
    db: TestDatabase, database: Database, tmp_path: Path
) -> None:
    # 三篇 IEEE：摘要太短的、摘要就是標題的、一般的。前兩篇一筆都沒比（標題與短句會合法地出現在
    # 輸出檔）；第三篇另外有一筆太短的舊摘要，還是算有比。AI 產出七段、一段太短。數字印在指令的輸出
    # 與日誌裡。
    title = "Fake Paper 2: a made up title that is clearly longer than forty characters"
    specs = [
        PaperSpec("short", 1, issn_l=TEM),
        PaperSpec("title", 2, issn_l=TEM, title=title),
        PaperSpec("long", 3, issn_l=TEM),
        PaperSpec("open", 4),
    ]
    ids = seed_papers(db, database, specs, snapshots=publish_snapshots(db))
    _set_abstract(db, ids["short"], "No abstract.")
    _set_abstract(db, ids["title"], title.upper())
    _set_abstract(db, ids["long"], IEEE_ABSTRACT)
    execute(
        db,
        "INSERT INTO paper_abstract (paper_id, source, content, is_current)"
        " VALUES (%s, 'semantic_scholar', 'Too short.', false)",
        ids["long"],
    )
    _add_ai_texts(db, ids["long"], AI_TEXTS | {"method": "短的一欄"})
    _set_abstract(db, ids["open"], "No abstract. This one is open and says something else.")

    with capture_logs() as logs:
        _export(database, tmp_path)
    (entry,) = [item for item in logs if "papers_not_compared" in item]
    assert (entry["excluded"], entry["papers"], entry["papers_not_compared"]) == (3, 3, 2)
    assert (entry["ai_texts"], entry["ai_texts_compared"]) == (7, 6)
    # 指令的輸出也有同樣的數字；清單有對到論文，不印提醒。
    result = _cli(db, tmp_path)
    assert result.exit_code == 0, result.output
    lines = result.output.splitlines()
    assert "排除清單的論文：共 3 篇" in lines
    assert (
        "全文比對：讀到 3 篇的摘要，其中 2 篇一筆都沒比（太短或和標題一樣）；"
        "AI 產出的文字讀到 7 段、比了 6 段。比過的都沒有整段出現在輸出檔"
    ) in lines
    assert "排除清單沒有對到任何論文" not in result.output


# --- 摘要整段就是自己的 DOI ------------------------------


def _ieee_with_doi_abstract(
    db: TestDatabase, database: Database, written: Callable[[str], str]
) -> tuple[dict[str, uuid.UUID], str, str]:
    """一篇 IEEE，目前的摘要由 `written` 從它自己的 DOI 寫成；另外一篇可以公開。回（識別碼, DOI,
    摘要）。DOI 是編的，有連結裡會被編碼的括號。"""
    url = demo_doi(real_scope(), IO, 1) + ".made-up(long-enough)"
    ieee = PaperSpec(
        "ieee",
        1,
        issn_l=IO,
        publisher_id=IEEE_ID,
        publisher_name=IEEE_NAME,
        extra={"doi": url},
    )
    ids = seed_papers(db, database, [ieee, PaperSpec("open", 2)], snapshots=publish_snapshots(db))
    doi = url.removeprefix("https://doi.org/")
    abstract = written(doi)
    assert len(abstract) >= MIN_COMPARED_CHARS
    _set_abstract(db, ids["ieee"], abstract)
    return ids, doi, abstract


def _plain_url(doi: str) -> str:
    return f"https://doi.org/{doi}"


@pytest.mark.parametrize("written", [_plain_url, doi_url], ids=["沒有編碼", "編碼後"])
def test_an_abstract_that_is_the_paper_s_own_doi_does_not_block_the_export(
    db: TestDatabase, database: Database, tmp_path: Path, written: Callable[[str], str]
) -> None:
    # OpenAlex 有時候把 DOI 連結放在摘要欄。書目裡本來就有同一個連結，不能當成摘要外洩。
    ids, doi, _ = _ieee_with_doi_abstract(db, database, written)

    result = _export(database, tmp_path)

    papers = {paper["biblio"]["biblio"]["id"]: paper for paper in _papers(tmp_path).values()}
    ieee = papers[str(ids["ieee"])]
    assert ieee["full"] is None
    assert ieee["biblio"]["has_abstract"] is True
    assert ieee["biblio"]["biblio"]["doi"] == doi
    assert ieee["biblio"]["biblio"]["doi_url"] == doi_url(doi)
    # 讀到了那一篇的摘要，沒有比。
    assert result.withheld is not None
    assert dataclasses.astuple(result.withheld) == (1, 1, 0, 0)


@pytest.mark.parametrize("written", [_plain_url, doi_url], ids=["沒有編碼", "編碼後"])
def test_without_the_paper_s_doi_the_same_abstract_blocks_the_export(
    db: TestDatabase,
    database: Database,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    written: Callable[[str], str],
) -> None:
    # 反過來證明上面那一條會過，是因為讀取時帶著那一篇的 DOI：拿掉 DOI，同一份資料就會被第 13 項
    # 擋下，說是那一篇的摘要在它自己那一筆裡。
    ids, _, _ = _ieee_with_doi_abstract(db, database, written)

    def without_dois(*args: Any) -> list[WithheldText]:
        return [dataclasses.replace(item, dois=()) for item in list_demo_withheld_abstracts(*args)]

    monkeypatch.setattr(service, "list_demo_withheld_abstracts", without_dois)

    assert _problems(database, tmp_path) == [
        f"2-1/papers/000.json：出現排除清單裡的出版社或期刊的論文 {ids['ieee']} 的不公開文字"
        f"（摘要，在論文 {ids['ieee']} 裡找到）"
    ]
    assert _files(tmp_path) == {}


def test_a_real_abstract_after_the_own_doi_still_fails_the_check(
    db: TestDatabase, database: Database, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ids, _, abstract = _ieee_with_doi_abstract(
        db, database, lambda doi: f"{_plain_url(doi)} A made up sentence about imaginary widgets."
    )
    result = _export(database, tmp_path)  # 沒有跑到別的地方：照常匯出，而且有比
    assert result.withheld is not None
    assert dataclasses.astuple(result.withheld) == (1, 0, 0, 0)
    before = _files(tmp_path)
    _leak(monkeypatch, ids["open"], abstract)

    assert _problems(database, tmp_path) == [_withheld_reason(ids)]
    _assert_unchanged(db, tmp_path, before)


# --- 不公開的摘要有百分比編碼 ------------------------------

ENCODED_ABSTRACT = (
    "Made up abstract %28about widget portfolios%29: we surveyed%20212 imaginary managers and found"
    " nothing at all."
)
DECODED_ABSTRACT = (
    "Made up abstract (about widget portfolios): we surveyed 212 imaginary managers and found"
    " nothing at all."
)


def test_an_encoded_abstract_written_plainly_in_another_paper_fails_the_check(
    db: TestDatabase, database: Database, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ids = _ieee_and_open(db, database)
    _set_abstract(db, ids["ieee"], ENCODED_ABSTRACT)
    result = _export(database, tmp_path)  # 沒有跑到別的地方：照常匯出
    # 摘要一篇、有比；AI 產出七段、都有比。還原後的那一份不多算。
    assert result.withheld is not None
    assert dataclasses.astuple(result.withheld) == (1, 0, 7, 7)
    before = _files(tmp_path)
    _leak(monkeypatch, ids["open"], DECODED_ABSTRACT)

    assert _problems(database, tmp_path) == [_withheld_reason(ids)]
    _assert_unchanged(db, tmp_path, before)


# --- 給全文比對用的兩個讀取函式 ------------------------------


def _dois(
    database: Database, reader: Callable[..., list[WithheldText]], paper_id: uuid.UUID
) -> list[tuple[str, ...]]:
    """每一筆文字帶著的 DOI。"""
    with database.read_only_snapshot_transaction() as connection:
        items = reader(PublicViewer(), connection, [paper_id])
    return [item.dois for item in items]


def test_only_withheld_abstracts_come_with_the_paper_s_own_dois(
    db: TestDatabase, database: Database
) -> None:
    ids = _ieee_and_open(db, database)
    first = demo_doi(real_scope(), IO, 1).removeprefix("https://doi.org/")
    # 兩筆摘要（目前的、沒在用的）都帶。
    assert _dois(database, list_demo_withheld_abstracts, ids["ieee"]) == [(first,)] * 2

    # 一篇有好幾個 DOI 就全部帶上；別種識別碼與別篇的 DOI 不帶。
    execute(
        db,
        "INSERT INTO external_id (paper_id, scheme, value_norm) VALUES (%s, 'doi', %s)",
        ids["ieee"],
        "10.5555/a-second-made-up-doi",
    )
    both = tuple(sorted([first, "10.5555/a-second-made-up-doi"]))
    assert _dois(database, list_demo_withheld_abstracts, ids["ieee"]) == [both] * 2
    # AI 產出的文字不帶 DOI：「整段是自己的 DOI 就不比」只給摘要。
    assert _dois(database, list_demo_withheld_ai_texts, ids["ieee"]) == [()] * len(AI_TEXTS)
    # 一個 DOI 都沒有的論文，摘要照樣讀得到。
    execute(db, "DELETE FROM external_id WHERE paper_id = %s AND scheme = 'doi'", ids["ieee"])
    assert _dois(database, list_demo_withheld_abstracts, ids["ieee"]) == [()] * 2


def _read(
    database: Database, reader: Callable[..., list[WithheldText]], *paper_ids: uuid.UUID
) -> list[tuple[uuid.UUID, str]]:
    with database.read_only_snapshot_transaction() as connection:
        items = reader(PublicViewer(), connection, list(paper_ids))
    return [(item.paper_id, item.text) for item in items]


def test_withheld_abstracts_come_from_the_public_sources_of_counted_papers(
    db: TestDatabase, database: Database
) -> None:
    ids = _ieee_and_open(db, database)
    member_text = "A made up abstract that only exists in a PDF uploaded by a member."
    execute(
        db,
        "INSERT INTO paper_abstract (paper_id, source, content, is_current)"
        " VALUES (%s, 'uploaded_pdf', %s, false)",
        ids["ieee"],
        member_text,
    )

    # 目前在用的與沒在用的都讀；成員上傳的 PDF 不讀；只讀指定的論文。
    assert sorted(
        text for _, text in _read(database, list_demo_withheld_abstracts, ids["ieee"])
    ) == (sorted([IEEE_ABSTRACT, IEEE_OLD_ABSTRACT]))
    assert _read(database, list_demo_withheld_abstracts) == []
    # 訪客看不到的論文（還沒算進已發佈的快照）不讀。
    execute(db, "UPDATE paper SET first_snapshot_id = NULL WHERE id = %s", ids["ieee"])
    assert _read(database, list_demo_withheld_abstracts, ids["ieee"]) == []
    assert _read(database, list_demo_withheld_ai_texts, ids["ieee"]) == []


def test_withheld_ai_texts_leave_out_what_members_uploaded(
    db: TestDatabase, database: Database
) -> None:
    ids = _ieee_and_open(db, database)
    # 被取代的舊中文重點、只看標題做的也讀；看成員上傳的 PDF 或全文做的不讀。
    old_run = insert_run(db, ids["ieee"], "zh_summary")
    insert_header(
        db, ids["ieee"], "zh_summary", {"method": "舊的一筆"}, status="superseded", run_id=old_run
    )
    title_run = insert_run(db, ids["ieee"], "zh_summary", input_kind="title")
    insert_header(
        db,
        ids["ieee"],
        "zh_summary",
        {"method": "只看標題做的一筆"},
        status="superseded",
        run_id=title_run,
        input_kind="title",
    )
    pdf_run = insert_run(db, ids["ieee"], "zh_summary")
    execute(db, "UPDATE derivation_run SET abstract_source = 'uploaded_pdf' WHERE id = %s", pdf_run)
    full_text_run = insert_run(db, ids["ieee"], "zh_summary", input_kind="fulltext")
    for run_id, kind in ((pdf_run, "abstract"), (full_text_run, "fulltext")):
        insert_header(
            db,
            ids["ieee"],
            "zh_summary",
            {"method": f"不該讀的一筆（{kind}）"},
            status="superseded",
            run_id=run_id,
            input_kind=kind,
        )

    found = _read(database, list_demo_withheld_ai_texts, ids["ieee"])

    assert {paper_id for paper_id, _ in found} == {ids["ieee"]}
    assert sorted(text for _, text in found) == sorted(
        [*AI_TEXTS.values(), "舊的一筆", "只看標題做的一筆"]
    )


def test_the_test_texts_are_long_enough_to_be_compared() -> None:
    assert all(
        len(text) >= MIN_COMPARED_CHARS
        for text in (IEEE_ABSTRACT, IEEE_OLD_ABSTRACT, *AI_TEXTS.values())
    )


# --- 摘要來源是 Semantic Scholar 的論文（FR-11）--------------------------------------------------


def test_nothing_derived_from_a_semantic_scholar_abstract_is_exported(
    db: TestDatabase, database: Database, tmp_path: Path
) -> None:
    # 授權與出版社都可以公開，但目前的摘要來自 Semantic Scholar：三種 AI 產出都備齊，匯出後任何檔
    # 都沒有它的摘要與 AI 產出（含分類標籤）。
    ids = seed_papers(
        db,
        database,
        [
            PaperSpec("s2", 1, abstract=False, s2_abstract=True, topics=("health_it",)),
            PaperSpec("open", 2),
        ],
        snapshots=publish_snapshots(db),
    )
    s2_abstract = IEEE_ABSTRACT.replace("Widget", "Gadget").replace("widget", "gadget")
    _set_abstract(db, ids["s2"], s2_abstract)
    _add_ai_texts(db, ids["s2"], AI_TEXTS)
    sources = execute(
        db, "SELECT source FROM paper_abstract WHERE paper_id = %s AND is_current", ids["s2"]
    )
    assert sources == [(AbstractSource.SEMANTIC_SCHOLAR.value,)]

    _export(database, tmp_path)

    papers = {paper["biblio"]["biblio"]["id"]: paper for paper in _papers(tmp_path).values()}
    s2 = papers[str(ids["s2"])]
    assert s2["full"] is None
    assert s2["biblio"]["classification"] is None
    assert (s2["biblio"]["has_abstract"], s2["biblio"]["has_full_content"]) == (True, False)
    # 每個檔 JSON 解開後的字串都找不到（不受跳脫寫法影響）。
    everything = json.dumps(
        [json.loads(content) for content in _files(tmp_path).values()], ensure_ascii=False
    )
    for secret in (*AI_TEXTS.values(), "Trust", "信任", "gadget", "Gadget"):
        assert secret not in everything, secret
    index = json.loads(_files(tmp_path)["2-1/papers-index.json"])
    row = index["id"].index(str(ids["s2"]))
    assert (index["classification_state"][row], index["topics"][row]) == (None, None)
    # 分類標籤也沒有從計數方塊漏出去。
    assert "health_it" not in _files(tmp_path)[f"2-1/{CUBE_FILE}"].decode("utf-8")


# --- 首頁沒有發現卡（AR-60）---------------------------------------------------------------------


def test_an_export_without_a_discovery_card_completes_and_says_so(
    db: TestDatabase, database: Database, tmp_path: Path
) -> None:
    # 有一篇在排除清單裡，才不會多一筆「清單沒有對到任何論文」的警告。
    specs = [PaperSpec("a", 1), PaperSpec("ieee", 2, issn_l=TEM)]
    seed_papers(db, database, specs, snapshots=publish_snapshots(db))

    with capture_logs() as logs:
        result = _export(database, tmp_path)

    files = _files(tmp_path)
    assert json.loads(files[f"2-1/{HOME_FILE}"])["discovery"] is None
    assert result.has_discovery_card is False
    # 照常完成、照常換 manifest.json。
    assert json.loads(files[MANIFEST_FILE])["export_id"] == "2-1"
    assert _rows(db) == [(1, "succeeded", None)]
    warnings = [entry for entry in logs if entry["log_level"] == "warning"]
    assert [(entry["event"], entry["export_id"]) for entry in warnings] == [
        ("這次示範站匯出沒有發現卡", "2-1")
    ]
    # 指令的輸出也說一聲。
    printed = _cli(db, tmp_path)
    assert printed.exit_code == 0, printed.output
    assert "這次沒有發現卡" in printed.output.splitlines()
    assert json.loads(_files(tmp_path)[MANIFEST_FILE])["export_id"] == "2-2"


def test_failures_are_recorded_as_a_failed_self_check(
    db: TestDatabase, database: Database, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # 還沒有任何一版時，全文比對沒過：連 preview/ 底下都沒有檔，那一筆記成 self_check_failed。
    ids = _ieee_and_open(db, database)
    _leak(monkeypatch, ids["open"], IEEE_ABSTRACT)

    problems = _problems(database, tmp_path)

    assert problems == [_withheld_reason(ids, "2-1/papers/000.json")]
    assert _files(tmp_path) == {}
    assert _rows(db) == [(1, "failed", DemoExportFailure.SELF_CHECK_FAILED.value)]
