"""DOI 前綴屬於追蹤範圍（ADR-0065）：`is_in_scope` 多看 DOI、前綴的比對與設定檔的驗證、
`radar rescope` 的重算與報表（純函式，不碰資料庫）。

DOI 都是自己編的、照真實資料庫查到的「長相」（顧問 2026-11-28 的統計表），不是真的論文。
"""

import shutil
import uuid
from pathlib import Path

import pytest

from radar.config import ConfigError, load_domain_config
from radar.domain.audit import AuditActorRole
from radar.domain.rescope import (
    MULTI_REGISTRANT_NOTE,
    NO_DOI,
    RESCOPE_ACTION,
    ScopeFacts,
    plan_rescope,
    render_rescope_report,
    rescope_audit,
    rescoped_in_scope,
)
from radar.domain.scope import (
    ScopeSettings,
    doi_matches_prefix,
    doi_registrant,
    is_in_scope,
    is_in_scope_for_dois,
    normalize_doi_prefix,
)

ROOT = Path(__file__).resolve().parents[2]
CONFIG = ROOT / "config"

JAIS = "1536-9323"
EJIS = "0960-085X"
ISR = "1047-7047"
DSS = "0167-9236"
MISQ = "0276-7783"

# 正式 `config/journals.yaml` 應該有的前綴（brief 的表，照抄；不從設定算）。
EXPECTED_PREFIXES = {
    "misq": ("10.25300",),
    "isr": ("10.1287",),
    "jmis": ("10.1080",),
    "jais": ("10.17705/1jais",),
    "ejis": ("10.1080", "10.1057"),
    "isj": ("10.1111",),
    "jit": ("10.1177", "10.1057"),
    "jsis": ("10.1016",),
    "dss": ("10.1016",),
    "im": ("10.1016",),
    "io": ("10.1016",),
    "pmj": ("10.1177", "10.1002"),
    "tem": ("10.1109",),
    "database": ("10.1145",),
}

SETTINGS = ScopeSettings(
    frozenset({JAIS, EJIS, ISR, DSS, MISQ}),
    doi_prefixes=(
        (JAIS, ("10.17705/1jais",)),
        (EJIS, ("10.1080", "10.1057")),
        (ISR, ("10.1287",)),
        (DSS, ("10.1016",)),
    ),
)


# --- is_in_scope 多看 DOI -------------------------------------------------------------------


@pytest.mark.parametrize(
    ("journal", "doi", "expected"),
    [
        # 情況一：JAIS 名下、AIS 別本期刊的 DOI。
        (JAIS, "10.17705/1cais.0000.0001", False),
        (JAIS, "10.17705/1relc.0000.0001", False),
        (JAIS, "10.17705/3jmwa.0000.0001", False),
        # JAIS 自己的。
        (JAIS, "10.17705/1jais.0000.0001", True),
        # 情況二：JAIS 名下、典藏庫／研討會論文集／ResearchGate／假 DOI。
        (JAIS, "10.18690/978-0-00-000000-0.1", False),
        (JAIS, "10.13140/rg.0.0.00000.00001", False),
        (JAIS, "10.24451/arbor.0000.0001", False),
        (JAIS, "10.1000/0000faketemporaryforimport", False),
        # 情況三：其他期刊名下、不是出版社前綴。
        (DSS, "10.2139/ssrn.0000001", False),
        (ISR, "10.18154/rwth-0000-00001", False),
        # DOI 符合。
        (DSS, "10.1016/j.dss.0000.000001", True),
        (ISR, "10.1287/isre.0000.0001", True),
        # EJIS 兩種合法前綴都算。
        (EJIS, "10.1080/0960085x.0000.0000001", True),
        (EJIS, "10.1057/ejis.0000.0001", True),
        (EJIS, "10.1111/ejis.1", False),
        # 前綴邊界：10.12870 不是 10.1287。
        (ISR, "10.12870/isre.1", False),
        (ISR, "10.128/isre.1", False),
        # 大小寫不分（DOI 與前綴都只轉 ASCII 小寫）。
        (JAIS, "10.17705/1JAIS.0000.0001", True),
        (JAIS, "10.17705/1CAIS.0000.0001", False),
        # 沒設前綴的期刊不檢查 DOI。
        (MISQ, "10.9999/anything", True),
        # 沒有 DOI：和加規則之前一樣。
        (JAIS, None, True),
        (DSS, None, True),
    ],
)
def test_is_in_scope_checks_doi_prefix(journal: str, doi: str | None, expected: bool) -> None:
    assert is_in_scope(journal, 2022, SETTINGS, doi=doi) is expected


def test_doi_does_not_rescue_other_conditions() -> None:
    # 期刊不在清單、出版年太早，DOI 符合也不算。
    assert is_in_scope("1234-5679", 2022, SETTINGS, doi="10.1287/isre.1") is False
    assert is_in_scope(ISR, 2015, SETTINGS, doi="10.1287/isre.1") is False
    assert is_in_scope(None, 2022, SETTINGS, doi="10.1287/isre.1") is False
    assert is_in_scope(ISR, None, SETTINGS, doi="10.1287/isre.1") is False


def test_doi_is_a_required_keyword() -> None:
    with pytest.raises(TypeError):
        is_in_scope(ISR, 2022, SETTINGS)  # type: ignore[call-arg]
    with pytest.raises(TypeError):
        is_in_scope(ISR, 2022, SETTINGS, "10.1287/x")  # type: ignore[call-arg]


def test_default_settings_check_no_doi() -> None:
    settings = ScopeSettings(frozenset({JAIS}))

    assert settings.doi_prefixes == ()
    assert is_in_scope(JAIS, 2022, settings, doi="10.13140/rg.2.2.1") is True


@pytest.mark.parametrize(
    ("doi", "prefix", "expected"),
    [
        ("10.1287/isre.1", "10.1287", True),
        ("10.12870/isre.1", "10.1287", False),
        ("10.1287/isre.1", "10.12870", False),
        ("10.17705/1jais.0000.0001", "10.17705/1jais", True),
        ("10.17705/1cais.0000.0001", "10.17705/1jais", False),
        ("10.17705/1jais.0000.0001", "10.17705", True),
        ("10.1287/ISRE.1", "10.1287", True),
        ("10.17705/1JAIS.1", "10.17705/1jais", True),
        ("10.17705/1jais.1", "10.17705/1JAIS", True),
    ],
)
def test_doi_matches_prefix(doi: str, prefix: str, expected: bool) -> None:
    assert doi_matches_prefix(doi, prefix) is expected


def test_doi_registrant() -> None:
    assert doi_registrant("10.17705/1jais.0000.0001") == "10.17705"
    assert doi_registrant("10.18690/978-0-00-000000-0.1") == "10.18690"
    assert doi_registrant("10.1000.10/x/y") == "10.1000.10"
    assert doi_registrant("10.1287/ISRE") == "10.1287"


# --- 設定的正規化與驗證 -------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("raw", "normalized"),
    [
        ("10.1287", "10.1287"),
        ("  10.17705/1JAIS ", "10.17705/1jais"),
        ("10.1000.5", "10.1000.5"),
        ("10.1000.5/abc", "10.1000.5/abc"),
    ],
)
def test_normalize_doi_prefix(raw: str, normalized: str) -> None:
    assert normalize_doi_prefix(raw) == normalized


@pytest.mark.parametrize(
    "raw", ["", "   ", "10.", "10", "11.1287", "10.1287/", "10.12a7", "10.1287/a b", "doi:10.1"]
)
def test_normalize_doi_prefix_rejects(raw: str) -> None:
    with pytest.raises(ValueError, match="DOI 前綴"):
        normalize_doi_prefix(raw)


def test_settings_normalize_prefixes() -> None:
    settings = ScopeSettings(
        frozenset({JAIS}), doi_prefixes=(("15369323", (" 10.17705/1JAIS ", "10.17705/1jais")),)
    )

    assert settings.doi_prefixes == ((JAIS, ("10.17705/1jais",)),)
    assert settings.prefixes_for("1536-9323") == ("10.17705/1jais",)
    assert settings.prefixes_for(MISQ) == ()
    # 可 hash（frozen dataclass 拿來當設定傳）。
    assert hash(settings) == hash(
        ScopeSettings(frozenset({JAIS}), doi_prefixes=((JAIS, ("10.17705/1jais",)),))
    )


def test_settings_reject_same_journal_twice() -> None:
    with pytest.raises(ValueError, match="兩次"):
        ScopeSettings(
            frozenset({JAIS}), doi_prefixes=((JAIS, ("10.17705/1jais",)), ("15369323", ("10.1",)))
        )


def test_settings_reject_single_string_prefixes() -> None:
    with pytest.raises(TypeError):
        ScopeSettings(frozenset({JAIS}), doi_prefixes=((JAIS, "10.17705/1jais"),))  # type: ignore[arg-type]


def test_real_config_prefixes_match_the_table() -> None:
    config = load_domain_config({"RADAR_CONFIG_DIR": str(CONFIG)})

    assert {journal.key: journal.doi_prefixes for journal in config.journals.journals} == (
        EXPECTED_PREFIXES
    )
    # 兩個 scope_settings 都帶前綴（DOI 前綴屬於追蹤範圍）。
    by_key = {journal.key: journal.issn_l for journal in config.journals.journals}
    expected = tuple(sorted((by_key[key], value) for key, value in EXPECTED_PREFIXES.items()))
    assert config.journals.scope_settings().doi_prefixes == expected
    assert config.scope_settings().doi_prefixes == expected
    assert config.scope_settings().demo_publishers is not None


@pytest.fixture
def config_copy(tmp_path: Path) -> Path:
    target = tmp_path / "config"
    shutil.copytree(CONFIG, target)
    return target


def _problems(directory: Path) -> list[str]:
    with pytest.raises(ConfigError) as caught:
        load_domain_config({"RADAR_CONFIG_DIR": str(directory)})
    return caught.value.problems


def _replace(path: Path, old: str, new: str) -> None:
    text = path.read_text(encoding="utf-8")
    assert old in text, old
    path.write_text(text.replace(old, new, 1), encoding="utf-8")


@pytest.mark.parametrize(
    "bad",
    [
        '["10.1080", "10.1080"]',  # 重複
        '["10.1080", " 10.1080 "]',  # 正規化後重複
        '[""]',  # 空字串
        '["10.1080/"]',  # 斜線後面是空的
        '["doi.org/10.1080"]',  # 形狀不對
        "[10.1080]",  # 沒加引號，YAML 讀成數字
        '"10.1080"',  # 單一字串不是清單
    ],
)
def test_bad_doi_prefixes_are_rejected(config_copy: Path, bad: str) -> None:
    _replace(
        config_copy / "journals.yaml",
        'doi_prefixes: ["10.1080", "10.1057"]',
        f"doi_prefixes: {bad}",
    )

    problems = _problems(config_copy)

    assert len(problems) == 1
    # EJIS 是第 4 筆（從 0 算）。
    assert problems[0].startswith("journals.yaml：journals.4.doi_prefixes"), problems


def test_empty_or_missing_prefixes_mean_no_check(config_copy: Path) -> None:
    path = config_copy / "journals.yaml"
    _replace(path, '    doi_prefixes: ["10.17705/1jais"]\n', "    doi_prefixes: []\n")
    _replace(path, '    doi_prefixes: ["10.1287"]\n', "")

    config = load_domain_config({"RADAR_CONFIG_DIR": str(config_copy)})
    scope = config.scope_settings()

    assert scope.prefixes_for(JAIS) == ()
    assert scope.prefixes_for(ISR) == ()
    assert is_in_scope(JAIS, 2022, scope, doi="10.13140/rg.2.2.1") is True


# --- rescope 的重算與報表 -----------------------------------------------------------------------


def _facts(
    n: int,
    journal: str | None,
    dois: tuple[str, ...],
    *,
    in_scope: bool,
    year: int | None = 2022,
    counted: bool = False,
    in_library: bool = False,
    eval_relevant: bool = False,
) -> ScopeFacts:
    return ScopeFacts(
        paper_id=uuid.UUID(int=n),
        journal_issn_l=journal,
        publication_year=year,
        in_scope=in_scope,
        dois=dois,
        counted=counted,
        in_library=in_library,
        eval_relevant=eval_relevant,
    )


def test_rescoped_in_scope_any_doi_matches() -> None:
    both = _facts(1, ISR, ("10.1287/isre.1", "10.18154/rwth-1"), in_scope=True)
    neither = _facts(2, ISR, ("10.2139/ssrn.1", "10.18154/rwth-1"), in_scope=True)
    none = _facts(3, ISR, (), in_scope=False)

    assert rescoped_in_scope(both, SETTINGS) is True
    assert rescoped_in_scope(neither, SETTINGS) is False
    assert rescoped_in_scope(none, SETTINGS) is True


def test_plan_and_render_report() -> None:
    facts = [
        _facts(
            1, JAIS, ("10.17705/1cais.0000.0001",), in_scope=True, counted=True, in_library=True
        ),
        _facts(2, JAIS, ("10.17705/1relc.0000.0001",), in_scope=True, counted=True),
        _facts(3, JAIS, ("10.13140/rg.2.2.1",), in_scope=True, eval_relevant=True),
        _facts(4, DSS, ("10.2139/ssrn.0000001",), in_scope=True),
        _facts(5, JAIS, ("10.17705/1jais.0000.0001",), in_scope=True),
        # 沒有 DOI、在追蹤範圍內：不變，只列數字。
        _facts(6, DSS, (), in_scope=True),
        # 之前被標掉、現在符合：變回算數。
        _facts(7, ISR, ("10.1287/isre.0000.0001",), in_scope=False),
        # 兩個 DOI，一個符合。
        _facts(8, ISR, ("10.1287/isre.2", "10.18154/rwth-2"), in_scope=True),
        # 追蹤範圍外、沒有期刊：不變。
        _facts(9, None, ("10.5555/x",), in_scope=False),
    ]

    report = plan_rescope(facts, SETTINGS)

    assert report.papers == 9
    assert [c.paper_id.int for c in report.to_out_of_scope] == [1, 2, 3, 4]
    assert [c.paper_id.int for c in report.to_in_scope] == [7]
    assert report.no_doi_in_scope == 1
    assert report.multi_doi == 1

    keys = {JAIS: "jais", DSS: "dss", ISR: "isr"}
    lines = render_rescope_report(report, keys)
    text = "\n".join(lines)
    assert lines[0].startswith("radar rescope：試跑")
    assert "1. 會從算數變成不算數（in_scope true → false）：合計 4" in lines
    assert "   jais（1536-9323）　10.17705：2" in lines
    assert "   jais（1536-9323）　10.13140：1" in lines
    assert "   dss（0167-9236）　10.2139：1" in lines
    assert "2. 會從不算數變回算數（in_scope false → true）：合計 1" in lines
    assert "   isr（1047-7047）　10.1287：1" in lines
    assert "   目前在 counted_paper（已發佈的數字會少幾篇）：2" in lines
    assert "   在至少一位成員的文獻庫裡：1" in lines
    assert "   是評估題組的正解：1" in lines
    assert "4. 追蹤期刊裡沒有 DOI、in_scope 為真（不檢查 DOI，行為不變）：1" in lines
    # 每一篇的 DOI，依期刊 key、前綴、DOI 排序。
    listed = [line for line in lines if line.startswith("   ") and "/" in line]
    assert listed == [
        "   dss（0167-9236）　10.2139/ssrn.0000001",
        "   jais（1536-9323）　10.13140/rg.2.2.1",
        "   jais（1536-9323）　10.17705/1cais.0000.0001",
        "   jais（1536-9323）　10.17705/1relc.0000.0001",
        "   isr（1047-7047）　10.1287/isre.0000.0001",
    ]
    assert "稽核事件" not in text


def test_report_groups_papers_without_doi_and_unknown_journals() -> None:
    # 設定拿掉一本期刊後，沒有 DOI 的也會變成不算數；期刊不在設定裡時 key 印「設定沒有」。
    facts = [_facts(1, "1234-5679", (), in_scope=True)]

    lines = render_rescope_report(plan_rescope(facts, SETTINGS), {})

    assert f"   （設定沒有）（1234-5679）　{NO_DOI}：1" in lines
    assert f"   （設定沒有）（1234-5679）　{NO_DOI}" in lines


def test_applied_report_is_labelled() -> None:
    report = plan_rescope([_facts(1, JAIS, ("10.17705/1cais.1",), in_scope=True)], SETTINGS)
    report.applied = True
    report.audit_event_id = uuid.UUID(int=99)

    lines = render_rescope_report(report, {JAIS: "jais"})

    assert lines[0].startswith("radar rescope：已套用")
    assert "1. 已從算數改成不算數（in_scope true → false）：合計 1" in lines
    assert lines[-1] == f"稽核事件：{uuid.UUID(int=99)}"


def test_rescope_audit_only_has_counts() -> None:
    event = rescope_audit(to_out_of_scope=3, to_in_scope=1)

    assert event.actor_role is AuditActorRole.SYSTEM
    assert event.actor_member_id is None
    assert event.action == RESCOPE_ACTION
    assert event.target_type == "paper"
    assert event.target_id is None
    assert dict(event.detail) == {"to_out_of_scope": 3, "to_in_scope": 1}
    with pytest.raises(ValueError, match="篇數"):
        rescope_audit(to_out_of_scope=-1, to_in_scope=0)


# --- 第 1 輪修正（Codex H1、M1、M2） -------------------------------------------------------------


def test_is_in_scope_for_dois_any_doi_matches_and_no_doi_is_not_checked() -> None:
    # 寫入與 rescope 共用的判定：任一個符合就算；沒有 DOI 照 doi=None。
    assert is_in_scope_for_dois(ISR, 2022, SETTINGS, ("10.1287/isre.1", "10.18154/rwth-1")) is True
    assert is_in_scope_for_dois(ISR, 2022, SETTINGS, ["10.18154/rwth-1"]) is False
    assert is_in_scope_for_dois(ISR, 2022, SETTINGS, ()) is True
    assert is_in_scope_for_dois(ISR, 2010, SETTINGS, ()) is False
    assert is_in_scope_for_dois("1234-5679", 2022, SETTINGS, ()) is False
    assert is_in_scope_for_dois(ISR, 2022, SETTINGS, iter(["10.1287/isre.1"])) is True


def test_no_doi_count_uses_the_stored_in_scope() -> None:
    # 起始年調高到 2020：一篇 2018 年、沒有 DOI、存下的 in_scope 為真的論文會變成不算數，
    # 但試跑還沒寫入，第 4 項照存下的值仍把它算進去。
    later = ScopeSettings(SETTINGS.journals, start_year=2020, doi_prefixes=SETTINGS.doi_prefixes)
    facts = [
        _facts(1, DSS, (), in_scope=True, year=2018),
        _facts(2, DSS, (), in_scope=True, year=2022),
        # 存下的 in_scope 是 false：不算。
        _facts(3, DSS, (), in_scope=False, year=2022),
        # 期刊不在設定裡：不算（雖然存下的是 true）。
        _facts(4, "1234-5679", (), in_scope=True, year=2022),
        # 有 DOI：不算。
        _facts(5, DSS, ("10.1016/j.dss.1",), in_scope=True, year=2022),
    ]

    report = plan_rescope(facts, later)

    assert report.no_doi_in_scope == 2
    assert [c.paper_id.int for c in report.to_out_of_scope] == [1, 4]
    lines = render_rescope_report(report, {DSS: "dss"})
    assert "4. 追蹤期刊裡沒有 DOI、in_scope 為真（不檢查 DOI，行為不變）：2" in lines
    # 第 3 篇存下 false、重算後會變 true（列在第 2 項），但第 4 項照存下的值不算它；第 1 篇存下
    # true、重算後會變 false，第 4 項照存下的值算它。各自單獨一組時，用重算後的值就會數錯。
    assert [c.paper_id.int for c in report.to_in_scope] == [3]
    assert plan_rescope([facts[2]], later).no_doi_in_scope == 0
    assert plan_rescope([facts[0]], later).no_doi_in_scope == 1


def test_each_registrant_of_a_paper_is_counted_once_and_the_total_is_per_paper() -> None:
    facts = [
        # 兩個不同登記者前綴、都不符合 ISR 的前綴：兩個前綴各算一次。
        _facts(1, ISR, ("10.18154/rwth-1", "10.2139/ssrn.1"), in_scope=True),
        # 同一個登記者前綴的兩個 DOI：只算一次。
        _facts(2, ISR, ("10.18154/rwth-2", "10.18154/rwth-3"), in_scope=True),
        _facts(3, ISR, ("10.2139/ssrn.2",), in_scope=True),
    ]

    report = plan_rescope(facts, SETTINGS)
    lines = render_rescope_report(report, {ISR: "isr"})

    assert "1. 會從算數變成不算數（in_scope true → false）：合計 3" in lines
    start = lines.index("1. 會從算數變成不算數（in_scope true → false）：合計 3")
    assert lines[start + 1 : start + 4] == [
        "   isr（1047-7047）　10.18154：2",
        "   isr（1047-7047）　10.2139：2",
        MULTI_REGISTRANT_NOTE,
    ]
    # 第 2 項沒有兩個前綴的論文：不印說明。
    back = lines.index("2. 會從不算數變回算數（in_scope false → true）：合計 0")
    assert lines[back + 1] == "3. 第 1 項裡："
    assert lines.count(MULTI_REGISTRANT_NOTE) == 1


def test_report_without_multi_registrant_papers_has_no_note() -> None:
    report = plan_rescope([_facts(1, JAIS, ("10.17705/1cais.1",), in_scope=True)], SETTINGS)

    assert MULTI_REGISTRANT_NOTE not in render_rescope_report(report, {JAIS: "jais"})
