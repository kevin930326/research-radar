"""對論文的純規則（Story 6.4、ADR-0013「2026-12-17 補」）：標題能不能拿來比對、相似度的區間、
`config/uploads.yaml` 的新設定、兩個新的 sweep 登記、`match_upload` 工作、`/me/status` 的新欄位、
「這一批還在處理」的錯誤代碼。
"""

import pytest
from pydantic import ValidationError

from radar.config import load_uploads_config
from radar.domain.contracts import MemberStatus
from radar.domain.errors import ErrorCode
from radar.domain.jobs import IDENTIFY_UPLOAD, JOBS, MATCH_UPLOAD, Queue
from radar.domain.sweep import (
    SWEEP_REGISTRY,
    UPLOAD_IDENTIFYING_STUCK,
    UPLOAD_LOOKUP_RETRY_AFTER,
    SweepEntry,
)
from radar.domain.uploads import (
    AWAITING_MEMBER_STATUSES,
    PROCESSING_STATUSES,
    TRANSITIONS,
    ManualReason,
    UploadsConfig,
    UploadStatus,
    normalize_match_title,
    title_similarity_band,
    usable_match_title,
)
from radar.entrypoints.api.problems import PROBLEM_STATUS

pytestmark = pytest.mark.unit

CONFIG = load_uploads_config()
JOURNALS = frozenset({"MIS Quarterly", "Information Systems Research"})


@pytest.mark.parametrize(
    "title",
    [
        None,
        "",
        "Short Title",  # 11 個字元
        "Supercalifragilistic",  # 一個字
        "Editorial",
        "  EDITORIAL.  ",
        "Book Reviews",
        "MIS Quarterly",
        "information   systems research.",
    ],
)
def test_titles_that_are_not_compared(title: str | None) -> None:
    assert usable_match_title(title, CONFIG, journal_names=JOURNALS) is None


@pytest.mark.parametrize(
    "title", ["Platform Governance", "Trust in “AI” Advisors", "A Study Of Things"]
)
def test_titles_that_are_compared_come_back_unchanged(title: str) -> None:
    assert usable_match_title(title, CONFIG, journal_names=JOURNALS) == title


def test_normalizing_ignores_case_quotes_spaces_and_the_final_period() -> None:
    assert normalize_match_title("  Trust in “AI”\n Advisors. ") == "trust in “ai” advisors"
    assert normalize_match_title("Trust in ‘AI’  Advisors.") == "trust in 'ai' advisors"
    assert normalize_match_title("ＡＢＣ") == "abc"


@pytest.mark.parametrize(
    ("score", "band"),
    [(None, "none"), (0.0, "0-0.2"), (0.2, "0.2-0.4"), (0.59, "0.4-0.6"), (0.8, "0.8-1")],
)
def test_similarity_bands(score: float | None, band: str) -> None:
    assert title_similarity_band(score) == band


def test_the_new_settings_have_their_defaults_in_the_yaml() -> None:
    assert CONFIG.title_match_min_similarity == 0.5
    assert CONFIG.title_match_min_chars == 12
    assert CONFIG.title_match_min_words == 2
    assert CONFIG.lookup_give_up_hours == 48


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("title_match_min_similarity", 0),
        ("title_match_min_similarity", 1),
        ("title_match_min_chars", 0),
        ("title_match_min_words", 0),
        ("lookup_give_up_hours", 0),
        ("lookup_give_up_hours", "48"),
    ],
)
def test_bad_settings_are_refused(field: str, value: object) -> None:
    with pytest.raises(ValidationError):
        UploadsConfig.model_validate({**CONFIG.model_dump(), field: value})


def test_manual_reasons_are_the_three_codes() -> None:
    assert {reason.value for reason in ManualReason} == {
        "not_found",
        "non_research",
        "identifier_conflict",
    }


def test_status_groups_for_the_member_numbers() -> None:
    s = UploadStatus
    assert {s.RECEIVED, s.IDENTIFYING} == PROCESSING_STATUSES
    assert {
        s.NEEDS_CONFIRM,
        s.NEEDS_MANUAL,
        s.REPLACE_CONFIRM,
        s.MISMATCH_CONFIRM,
    } == AWAITING_MEMBER_STATUSES
    assert s.DECLINED not in AWAITING_MEMBER_STATUSES


def test_match_upload_job_and_sweep_entries() -> None:
    assert MATCH_UPLOAD in JOBS
    assert (MATCH_UPLOAD.queue, MATCH_UPLOAD.lock) == (Queue.INGEST, "match_upload")
    upload_entries = [entry for entry in SWEEP_REGISTRY if entry.table == "upload_item"]
    assert (
        SweepEntry(
            "upload_item",
            "status",
            "identifying",
            "status_changed_at",
            IDENTIFY_UPLOAD,
            UPLOAD_IDENTIFYING_STUCK,
        )
        in upload_entries
    )
    assert (
        SweepEntry(
            "upload_item",
            "status",
            "lookup_deferred",
            "status_changed_at",
            MATCH_UPLOAD,
            UPLOAD_LOOKUP_RETRY_AFTER,
        )
        in upload_entries
    )
    assert UPLOAD_LOOKUP_RETRY_AFTER.total_seconds() == 3600
    # 卡住的時間要比對論文最久的一次（約 20 分鐘）乘上 4 次加重試等待還長。
    assert UPLOAD_IDENTIFYING_STUCK.total_seconds() > 4 * 1190 + 180


def test_lookup_deferred_only_goes_back_to_identifying() -> None:
    assert TRANSITIONS[UploadStatus.LOOKUP_DEFERRED] == {UploadStatus.IDENTIFYING}
    assert UploadStatus.LOOKUP_DEFERRED in TRANSITIONS[UploadStatus.IDENTIFYING]


def test_member_status_upload_fields_are_required_and_not_negative() -> None:
    base = {"remaining_questions": 1, "daily_question_limit": 2, "qa_retrieval_only": False}
    full = {**base, "processing_uploads": 0, "unseen_uploads": 0, "awaiting_confirmation": 0}
    assert MemberStatus.model_validate(full).awaiting_confirmation == 0
    for name in ("processing_uploads", "unseen_uploads", "awaiting_confirmation"):
        missing = {key: value for key, value in full.items() if key != name}
        with pytest.raises(ValidationError):
            MemberStatus.model_validate(missing)
        with pytest.raises(ValidationError):
            MemberStatus.model_validate({**full, name: -1})
        with pytest.raises(ValidationError):
            MemberStatus.model_validate({**full, name: "1"})


def test_batch_processing_is_a_conflict() -> None:
    assert PROBLEM_STATUS[ErrorCode.UPLOAD_BATCH_PROCESSING] == 409
