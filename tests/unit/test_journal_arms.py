"""`config/journals.yaml` 給首頁星系用的兩個選填欄位：簡稱與旋臂順序（Story 13.1、首頁規格
§5.2）。"""

from pathlib import Path

import pytest
from pydantic import ValidationError

from radar.config import load_domain_config
from radar.domain.domain_config import Journal, JournalsConfig

CONFIG = Path(__file__).resolve().parents[2] / "config"


def _journal(key: str, issn_l: str, **extra: object) -> Journal:
    return Journal.model_validate({"key": key, "name": key, "issn_l": issn_l, **extra})


def test_the_configured_journals_follow_the_order_in_the_design() -> None:
    journals = load_domain_config({"RADAR_CONFIG_DIR": str(CONFIG)}).journals

    # 首頁規格 §5.2 的順序，寫死在這裡。
    assert [journal.display_short_name for journal in journals.arm_journals()] == [
        "MISQ",
        "DSS",
        "ISR",
        "JSIS",
        "JMIS",
        "TEM",
        "I&M",
        "JAIS",
        "EJIS",
        "I&O",
        "ISJ",
        "PMJ",
        "JIT",
        "DATABASE",
    ]
    assert {journal.key for journal in journals.arm_journals()} == {
        journal.key for journal in journals.journals
    }


def test_both_fields_are_optional() -> None:
    # 沒填簡稱用代號的大寫；沒填順序的排在有填的後面，照檔案的順序。
    journals = JournalsConfig(
        start_year=2016,
        journals=(
            _journal("later_b", "0276-7783"),
            _journal("second", "1047-7047", arm_order=7, short_name="Snd"),
            _journal("later_a", "0742-1222"),
            _journal("first", "1536-9323", arm_order=2),
        ),
    )

    assert [journal.display_short_name for journal in journals.arm_journals()] == [
        "FIRST",
        "Snd",
        "LATER_B",
        "LATER_A",
    ]


def test_two_journals_cannot_share_an_arm() -> None:
    with pytest.raises(ValidationError, match=r"journals\.1\.arm_order 和 journals\.0\.arm_order"):
        JournalsConfig(
            start_year=2016,
            journals=(
                _journal("a", "0276-7783", arm_order=1),
                _journal("b", "1047-7047", arm_order=1),
            ),
        )


@pytest.mark.parametrize(
    "extra", [{"arm_order": 0}, {"arm_order": "1"}, {"short_name": ""}, {"short_name": "  "}]
)
def test_odd_values_are_refused(extra: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        _journal("a", "0276-7783", **extra)
