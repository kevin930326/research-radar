"""用 DOI 查一篇論文的結果（Story 6.4a、ADR-0082）。

`services/doi_lookup.lookup_paper_by_doi` 回 `DoiLookupResult`。
"""

from dataclasses import dataclass
from enum import StrEnum

from radar.domain.papers import ParsedPaper
from radar.domain.raw_records import RawSource


class DoiLookupOutcome(StrEnum):
    """用 DOI 查論文的四種結果。"""

    FOUND = "found"  # 找到（`source` 是哪個來源）
    NOT_FOUND = "not_found"  # OpenAlex 與 Crossref 都沒有（含 Crossref 那篇的標題清完是空的）
    UNAVAILABLE = "unavailable"  # 暫時查不了（重試之後還是失敗、回應看不懂）
    QUOTA_EXHAUSTED = "quota_exhausted"  # 今天的 OpenAlex 額度用完


@dataclass(frozen=True)
class DoiLookupResult:
    """`FOUND` 時 `source` 與 `paper` 都有值（`paper.source` 就是 `source`），其他結果都是 None。"""

    outcome: DoiLookupOutcome
    source: RawSource | None = None
    paper: ParsedPaper | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "outcome", DoiLookupOutcome(self.outcome))
        found = self.outcome is DoiLookupOutcome.FOUND
        if found != (self.source is not None) or found != (self.paper is not None):
            raise ValueError("只有 FOUND 時有 source 與 paper")
        if self.paper is not None and self.paper.source != self.source:
            raise ValueError("paper.source 要和 source 一樣")
