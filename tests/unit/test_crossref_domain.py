"""Crossref 加進領域型別（Story 6.4a、ADR-0082）：`RawSource.CROSSREF` 的原始紀錄用正規化後的 DOI 當
外部鍵、`ParsedPaper` 的 Crossref 資料只能有書目、`config/crossref.yaml` 的驗證（不帶聯絡方式、
速率上限）、`DoiLookupResult` 的形狀。
"""

import shutil
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from radar.config import ConfigError, load_crossref_config
from radar.domain.doi_lookup import DoiLookupOutcome, DoiLookupResult
from radar.domain.domain_config import CROSSREF_API_BASE_URL, CrossrefConfig
from radar.domain.papers import AbstractSource, ParsedKeyword, ParsedPaper
from radar.domain.raw_records import RawFetchRef, RawRecord, RawSource, SourceLookup
from radar.domain.storage_keys import raw_object_key

ROOT = Path(__file__).resolve().parents[2]
NOW = datetime(2026, 12, 17, 3, 0, tzinfo=UTC)
DOI = "10.1234/test.0001"


# --- RawSource / RawRecord ----------------------------------------------------------------------


def test_crossref_is_a_raw_source_with_its_own_object_area() -> None:
    assert RawSource("crossref") is RawSource.CROSSREF
    assert raw_object_key("crossref", "a" * 64) == f"raw/crossref/{'a' * 64}.json.gz"


def test_crossref_record_uses_the_normalized_doi_as_key() -> None:
    record = RawRecord(RawSource.CROSSREF, DOI, b"{}", NOW)

    assert record.external_key == DOI
    assert RawFetchRef(DOI, record.sha256, NOW).external_key == DOI


@pytest.mark.parametrize(
    "key",
    [
        "10.1234/TEST.0001",
        "https://doi.org/10.1234/test.0001",
        "W123",
        "",
        " 10.1/x",
        "10.1/" + "x" * 500,
    ],
)
def test_crossref_record_rejects_keys_that_are_not_normalized_dois(key: str) -> None:
    with pytest.raises(ValueError, match="DOI"):
        RawRecord(RawSource.CROSSREF, key, b"{}", NOW)


def test_openalex_record_still_rejects_a_doi_key() -> None:
    with pytest.raises(ValueError, match="W"):
        RawRecord(RawSource.OPENALEX, DOI, b"{}", NOW)


def test_source_lookup_checks_its_parts() -> None:
    assert SourceLookup(None).calls == ()
    with pytest.raises(TypeError):
        SourceLookup("record")  # type: ignore[arg-type]
    with pytest.raises(TypeError):
        SourceLookup(None, ("call",))  # type: ignore[arg-type]


# --- ParsedPaper 的 Crossref 資料 ---------------------------------------------------------------


def _crossref(**changes: Any) -> ParsedPaper:
    values: dict[str, Any] = {
        "source": "crossref",
        "fetched_at": NOW,
        "doi": DOI,
        "openalex_id": None,
        "title": "A Test Title",
        "journal_issn_l": None,
        "publication_year": 2021,
    }
    values.update(changes)
    return ParsedPaper.model_validate(values)


def test_crossref_paper_with_bibliography_only_is_accepted() -> None:
    paper = _crossref(authors=("A B",), volume="1", issue="2", first_page="3", work_type="x-y")

    assert paper.source == "crossref"
    assert paper.external_ids()[0].value_norm == DOI


@pytest.mark.parametrize(
    "changes",
    [
        {"doi": None, "openalex_id": "W1"},
        {"openalex_id": "W1"},
        {"is_retracted": True},
        {"abstract": "text", "abstract_source": AbstractSource.OPENALEX},
        {"referenced_works": ("W2",)},
        {"cited_by_count": 3},
        {"keywords": (ParsedKeyword(key="k", display_name="K"),)},
        {"primary_license": "cc-by"},
        {"publisher_ids": ("P1",)},
        {"publisher_names": ("Press",)},
    ],
)
def test_crossref_paper_rejects_anything_beyond_bibliography(changes: dict[str, Any]) -> None:
    with pytest.raises(ValidationError, match="Crossref"):
        _crossref(**changes)


def test_openalex_paper_is_not_affected() -> None:
    paper = ParsedPaper.model_validate(
        {
            "source": "openalex",
            "fetched_at": NOW,
            "doi": None,
            "openalex_id": "W1",
            "title": "t",
            "journal_issn_l": None,
            "publication_year": None,
            "cited_by_count": 1,
        }
    )

    assert paper.cited_by_count == 1


# --- config/crossref.yaml -----------------------------------------------------------------------


def _config(**changes: Any) -> CrossrefConfig:
    values: dict[str, Any] = {
        "base_url": CROSSREF_API_BASE_URL + "/",
        "requests_per_second": 1,
        "timeout_seconds": 20,
        "max_response_bytes": 4096,
        "user_agent": "doi-lookup/1.0",
        "retry": {
            "attempts": 3,
            "wait_initial_seconds": 1,
            "wait_max_seconds": 30,
            "wait_jitter_seconds": 0,
            "retry_after_max_seconds": 120,
        },
    }
    values.update(changes)
    return CrossrefConfig.model_validate(values)


def test_config_strips_the_trailing_slash() -> None:
    assert _config().base_url == CROSSREF_API_BASE_URL
    assert _config(base_url=CROSSREF_API_BASE_URL).base_url == CROSSREF_API_BASE_URL


@pytest.mark.parametrize(
    "changes",
    [
        {"base_url": "http://api.crossref.example"},
        {"base_url": "https://api.crossref.example/?mailto=x"},
        # 只收官方的那一個：別的網域、別的主機、路徑前綴、http、帶埠號都擋。
        {"base_url": "https://api.crossref.example"},
        {"base_url": "https://crossref.org"},
        {"base_url": CROSSREF_API_BASE_URL.replace("https://", "https://evil.example/")},
        {"base_url": CROSSREF_API_BASE_URL + "/v1"},
        {"base_url": CROSSREF_API_BASE_URL + "/works/10.1/x?"},
        {"base_url": CROSSREF_API_BASE_URL.replace("https://", "http://")},
        {"base_url": CROSSREF_API_BASE_URL + ":8443"},
        {"base_url": CROSSREF_API_BASE_URL + ".example"},
        {"requests_per_second": 6},
        {"requests_per_second": 0},
        {"max_response_bytes": 10},
        {"user_agent": "a@b"},
        {"user_agent": "tool/1.0 (mailto:x)"},
        {"user_agent": "MailTo-tool"},
        {"user_agent": "two  spaces"},
        {"user_agent": "tab\there"},
        {"user_agent": "中文"},
        {"user_agent": ""},
        {"user_agent": "x" * 101},
        # 只收通用的「名稱/版本」：帶專案名稱、網址、空白分隔的其他字都擋。
        {"user_agent": "research-radar/1.0"},
        {"user_agent": "doi-lookup/1.0 (+https://example.org/x)"},
        {"user_agent": "doi-lookup/1.0 lab-tool"},
        {"user_agent": "Doi-Lookup/1.0"},
        {"user_agent": "doi-lookup"},
        {"user_agent": "doi-lookup/1.0/extra"},
        {"user_agent": "mailto/1.0"},
        {"unexpected": 1},
    ],
)
def test_config_rejects_bad_values(changes: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        _config(**changes)


def test_repo_config_loads_and_stays_conservative() -> None:
    config = load_crossref_config({"RADAR_CONFIG_DIR": str(ROOT / "config")})

    assert config.base_url == CROSSREF_API_BASE_URL
    assert config.user_agent == "doi-lookup/1.0"
    assert config.requests_per_second <= 1
    assert "@" not in config.user_agent
    assert "mailto" not in config.user_agent.lower()


def test_missing_or_broken_config_file_is_a_config_error(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match=r"crossref\.yaml"):
        load_crossref_config({"RADAR_CONFIG_DIR": str(tmp_path)})

    shutil.copy(ROOT / "config" / "crossref.yaml", tmp_path / "crossref.yaml")
    text = (tmp_path / "crossref.yaml").read_text(encoding="utf-8")
    (tmp_path / "crossref.yaml").write_text(
        text.replace("requests_per_second: 1", "requests_per_second: 50"), encoding="utf-8"
    )
    with pytest.raises(ConfigError, match="requests_per_second"):
        load_crossref_config({"RADAR_CONFIG_DIR": str(tmp_path)})


# --- DoiLookupResult ----------------------------------------------------------------------------


def test_found_needs_a_source_and_a_matching_paper() -> None:
    paper = _crossref()
    found = DoiLookupResult(DoiLookupOutcome.FOUND, source=RawSource.CROSSREF, paper=paper)

    assert found.paper is paper
    with pytest.raises(ValueError, match="FOUND"):
        DoiLookupResult(DoiLookupOutcome.FOUND)
    with pytest.raises(ValueError, match=r"paper\.source"):
        DoiLookupResult(DoiLookupOutcome.FOUND, source=RawSource.OPENALEX, paper=paper)
    with pytest.raises(ValueError, match="FOUND"):
        DoiLookupResult(DoiLookupOutcome.NOT_FOUND, source=RawSource.CROSSREF, paper=paper)


@pytest.mark.parametrize(
    "outcome",
    [DoiLookupOutcome.NOT_FOUND, DoiLookupOutcome.UNAVAILABLE, DoiLookupOutcome.QUOTA_EXHAUSTED],
)
def test_other_outcomes_carry_nothing(outcome: DoiLookupOutcome) -> None:
    result = DoiLookupResult(outcome)

    assert result.source is None
    assert result.paper is None
