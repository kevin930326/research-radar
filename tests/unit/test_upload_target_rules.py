"""論文頁上傳與確認取代的純規則（Story 6.5b、`radar/domain/uploads.py`）：

- `fits_target`（Kevin 2026-12-18 決定 6）：兩邊都有 DOI 只看 DOI；任何一邊沒有 DOI 看標題（不能比
  → 直接放；能比 → 分數**大於**門檻才是）。
- `replace_quota_allows`（ADR-0013「同一篇的第二份 PDF」第 4 點）：已經算進配額的 − 舊的 ＋ 新的
  ≤ 配額（不含寬限）；1,480／25／50 拒絕、1,475／25／50 放行；和 `counted_quota_allows` 對照：
  舊的只扣一次。
"""

import pytest
from hypothesis import given
from hypothesis import strategies as st

from radar.config import load_uploads_config
from radar.domain.uploads import (
    MIB,
    QuotaUsage,
    counted_quota_allows,
    fits_target,
    replace_quota_allows,
)

CONFIG = load_uploads_config()
TARGET = frozenset({"10.1/target"})


@pytest.mark.parametrize(
    ("item_doi", "fits"),
    [("10.1/target", True), ("10.1/elsewhere", False)],
)
@pytest.mark.parametrize("title", ["Some usable title", None])
@pytest.mark.parametrize("score", [0.99, 0.0, None])
def test_dois_on_both_sides_decide_alone(
    item_doi: str, fits: bool, title: str | None, score: float | None
) -> None:
    assert (
        fits_target(
            item_doi=item_doi,
            target_dois=TARGET,
            usable_title=title,
            title_score=score,
            min_similarity=0.5,
        )
        is fits
    )


@pytest.mark.parametrize(
    ("item_doi", "target_dois"),
    [(None, TARGET), ("10.1/elsewhere", frozenset()), (None, frozenset())],
    ids=["pdf_without_doi", "target_without_doi", "neither"],
)
def test_without_a_doi_on_one_side_the_title_decides(
    item_doi: str | None, target_dois: frozenset[str]
) -> None:
    def fits(title: str | None, score: float | None) -> bool:
        return fits_target(
            item_doi=item_doi,
            target_dois=target_dois,
            usable_title=title,
            title_score=score,
            min_similarity=0.5,
        )

    # 不能比（讀不到、太短、太通用：呼叫端給 None）→ 相信使用者、直接放。
    assert fits(None, None)
    # 能比：大於門檻才是；等於門檻、低於門檻、論文不在（分數 None）都問。
    assert fits("A usable title", 0.51)
    assert not fits("A usable title", 0.5)
    assert not fits("A usable title", 0.1)
    assert not fits("A usable title", None)


def test_the_replace_quota_cases_from_the_adr() -> None:
    def allows(counted_mib: int, old_mib: int, new_mib: int) -> bool:
        return replace_quota_allows(
            QuotaUsage(counted=counted_mib * MIB, pending=new_mib * MIB),
            old_size=old_mib * MIB,
            new_size=new_mib * MIB,
            config=CONFIG,
        )

    assert (CONFIG.quota_mib, CONFIG.grace_mib) == (1500, 50)
    assert not allows(1480, 25, 50)  # 1,505：拒絕（先標刪再算會變成 1,480 而放行）
    assert allows(1475, 25, 50)  # 1,500：剛好
    assert allows(1480, 25, 30)  # 1,485：「一次傳多份」那一列
    assert allows(1450, 0, 50)  # 舊的已經不在：1,500
    assert not allows(1451, 0, 50)


@given(
    rest=st.integers(min_value=0, max_value=2000 * MIB),
    old=st.integers(min_value=0, max_value=60 * MIB),
    new=st.integers(min_value=1, max_value=60 * MIB),
    pending=st.integers(min_value=0, max_value=200 * MIB),
)
def test_the_replace_quota_is_the_counted_check_without_the_old_one(
    rest: int, old: int, new: int, pending: int
) -> None:
    # 審查 Q14：不抄實作的算式，和「變成算進配額」的那一條檢查（`counted_quota_allows`）對照——確認
    # 取代等於「先把舊的拿掉（只拿一次）、再把新的算進去」；舊的是已經算進配額的一部分，等著的
    # （`pending`）不影響。
    replaced = replace_quota_allows(
        QuotaUsage(counted=rest + old, pending=pending), old_size=old, new_size=new, config=CONFIG
    )
    assert replaced is counted_quota_allows(QuotaUsage(counted=rest, pending=0), new, CONFIG)
