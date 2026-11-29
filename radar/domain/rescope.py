"""`radar rescope`：依目前的設定重算既有論文的 `in_scope`（ADR-0011「哪些論文算數」第 1 點、
ADR-0065）。

判定只經 `domain/scope.is_in_scope_for_dois`（期刊清單、起始年、DOI 前綴；寫入論文時也用它），用
存下的 `journal_issn_l`、`publication_year` 與這篇所有 DOI（`external_id` 裡 scheme 是 doi 的
`value_norm`）。一篇有兩個以上 DOI 時任一個符合就算符合；沒有 DOI 時不檢查 DOI。

報表只印 DOI 與數字：不印標題、作者，也不印任何成員資料（成員的文獻庫只用「有沒有」這個布林值）。
"""

import uuid
from collections import Counter
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field

from radar.domain.audit import NewAuditEvent, system_audit_event
from radar.domain.identifiers import normalize_issn_l
from radar.domain.scope import ScopeSettings, doi_registrant, is_in_scope_for_dois

RESCOPE_ACTION = "rescope_papers"
RESCOPE_TARGET = "paper"
# 報表裡沒有 DOI、期刊不在設定裡、沒有期刊時的寫法。
NO_DOI = "（沒有 DOI）"
UNKNOWN_JOURNAL_KEY = "（設定沒有）"
NO_JOURNAL = "（沒有期刊）"


@dataclass(frozen=True)
class ScopeFacts:
    """重算一篇論文的 `in_scope` 要的、存下的欄位（`repo/papers.list_scope_facts` 讀）。

    - `dois`：這篇所有 DOI（正規化後的值，排序過）；可以是空的。
    - `counted`：現在在 view `counted_paper` 裡。
    - `in_library`：在至少一位成員的文獻庫（`library_item`）裡；不帶是誰的。
    - `eval_relevant`：至少一個 DOI 是評估題組的正解（`eval_query_relevant`）。
    """

    paper_id: uuid.UUID
    journal_issn_l: str | None
    publication_year: int | None
    in_scope: bool
    dois: tuple[str, ...]
    counted: bool
    in_library: bool
    eval_relevant: bool


def rescoped_in_scope(facts: ScopeFacts, settings: ScopeSettings) -> bool:
    """這篇照目前的設定重算後的 `in_scope`：沒有 DOI 時 `doi=None`；有 DOI 時任一個符合就算
    （`is_in_scope_for_dois`，和寫入論文時同一個判定）。"""
    return is_in_scope_for_dois(facts.journal_issn_l, facts.publication_year, settings, facts.dois)


@dataclass(frozen=True)
class ScopeChange:
    """一篇 `in_scope` 會變的論文（報表只用到 DOI、期刊與三個布林值）。"""

    paper_id: uuid.UUID
    journal_issn_l: str | None
    dois: tuple[str, ...]
    counted: bool
    in_library: bool
    eval_relevant: bool

    @property
    def registrants(self) -> tuple[str, ...]:
        """分組用的 DOI 登記者前綴（去重、排序過；有兩個以上不同前綴時每個都列）；沒有 DOI 是
        `(NO_DOI,)`。"""
        if not self.dois:
            return (NO_DOI,)
        return tuple(sorted({doi_registrant(doi) for doi in self.dois}))


@dataclass
class RescopeReport:
    """重算的結果（試跑與套用印同一份）。

    - `to_out_of_scope`：`in_scope` true → false（會從算數變成不算數）。
    - `to_in_scope`：false → true（會從不算數變回算數；放寬設定後改回走這一條）。
    - `no_doi_in_scope`：追蹤期刊（`settings.journals`）裡沒有 DOI、**存下的** `in_scope` 為真的
      篇數（不檢查 DOI，行為不變）。用存下的值、不用重算後的：試跑還沒寫入，改了起始年之類的設定
      也不該讓這個數字先變。
    - `multi_doi`：有兩個以上 DOI 的篇數（任一個符合就算符合）。
    - `applied`：已經寫進資料庫；`audit_event_id`：套用時寫的稽核事件。
    """

    papers: int = 0
    to_out_of_scope: list[ScopeChange] = field(default_factory=list)
    to_in_scope: list[ScopeChange] = field(default_factory=list)
    no_doi_in_scope: int = 0
    multi_doi: int = 0
    applied: bool = False
    audit_event_id: uuid.UUID | None = None

    def add(self, facts: ScopeFacts, settings: ScopeSettings) -> None:
        """算一篇：數進總數、沒有 DOI、多個 DOI，`in_scope` 會變的記下來。"""
        self.papers += 1
        if len(facts.dois) > 1:
            self.multi_doi += 1
        new = rescoped_in_scope(facts, settings)
        if not facts.dois and facts.in_scope and _tracked_journal(facts.journal_issn_l, settings):
            self.no_doi_in_scope += 1
        if new == facts.in_scope:
            return
        change = ScopeChange(
            paper_id=facts.paper_id,
            journal_issn_l=facts.journal_issn_l,
            dois=facts.dois,
            counted=facts.counted,
            in_library=facts.in_library,
            eval_relevant=facts.eval_relevant,
        )
        (self.to_in_scope if new else self.to_out_of_scope).append(change)


def _tracked_journal(issn_l: str | None, settings: ScopeSettings) -> bool:
    return issn_l is not None and normalize_issn_l(issn_l) in settings.journals


def plan_rescope(facts: Iterable[ScopeFacts], settings: ScopeSettings) -> RescopeReport:
    """把每篇的事實照 `settings` 重算，回報表（不碰資料庫）。"""
    report = RescopeReport()
    for item in facts:
        report.add(item, settings)
    return report


def rescope_audit(*, to_out_of_scope: int, to_in_scope: int) -> NewAuditEvent:
    """套用的稽核事件：系統身分，`detail` 只有兩個篇數（不放 DOI 清單或任何論文、成員資料）。

    Raises:
        ValueError: 篇數不是 ≥ 0 的整數。
    """
    for count in (to_out_of_scope, to_in_scope):
        if type(count) is not int or count < 0:
            raise ValueError("篇數要是 ≥ 0 的整數")
    return system_audit_event(
        action=RESCOPE_ACTION,
        target_type=RESCOPE_TARGET,
        target_id=None,
        detail={"to_out_of_scope": to_out_of_scope, "to_in_scope": to_in_scope},
    )


def _journal_label(issn_l: str | None, keys: Mapping[str, str]) -> str:
    if issn_l is None:
        return NO_JOURNAL
    return f"{keys.get(issn_l, UNKNOWN_JOURNAL_KEY)}（{issn_l}）"


def _sort_key(change: ScopeChange, keys: Mapping[str, str]) -> tuple[str, str, str, str]:
    issn_l = change.journal_issn_l or ""
    return (keys.get(issn_l, "￿"), issn_l, change.registrants[0], "、".join(change.dois))


# 分組下面的說明：只在真的有一篇兩個以上不同前綴時印。
MULTI_REGISTRANT_NOTE = "   （一篇有兩個以上前綴時各算一次，分組加總可能大於合計）"


def _grouped(changes: list[ScopeChange], keys: Mapping[str, str]) -> list[str]:
    """每本期刊×每個登記者前綴的篇數。一篇有兩個以上不同前綴時每個前綴各算一次（合計仍照篇數），
    這時多印一行說明。"""
    groups: list[tuple[tuple[str, str, str], str, str]] = []
    for change in changes:
        journal = _journal_label(change.journal_issn_l, keys)
        issn_l = change.journal_issn_l or ""
        for registrant in change.registrants:
            groups.append(((keys.get(issn_l, "￿"), issn_l, registrant), journal, registrant))
    counts = Counter((journal, registrant) for _, journal, registrant in sorted(groups))
    lines = [
        f"   {journal}　{registrant}：{count:,}" for (journal, registrant), count in counts.items()
    ]
    if any(len(change.registrants) > 1 for change in changes):
        lines.append(MULTI_REGISTRANT_NOTE)
    return lines


def _listed(changes: list[ScopeChange], keys: Mapping[str, str]) -> list[str]:
    return [
        f"   {_journal_label(change.journal_issn_l, keys)}　"
        f"{'、'.join(change.dois) if change.dois else NO_DOI}"
        for change in sorted(changes, key=lambda change: _sort_key(change, keys))
    ]


def render_rescope_report(report: RescopeReport, journal_keys: Mapping[str, str]) -> list[str]:
    """`radar rescope` 印的報表。`journal_keys` 是 ISSN-L → 期刊 key（`config/journals.yaml`）。

    只印 DOI、期刊 key、ISSN-L 與篇數；不印標題，也不印任何成員資料。
    """
    out, back = report.to_out_of_scope, report.to_in_scope
    if report.applied:
        header = "radar rescope：已套用（追蹤範圍已重算、寫進資料庫）"
        verb_out, verb_back = "已從算數改成不算數", "已從不算數改回算數"
    else:
        header = "radar rescope：試跑（只讀，沒有寫入任何東西；要寫入請加 --apply）"
        verb_out, verb_back = "會從算數變成不算數", "會從不算數變回算數"
    lines = [
        header,
        f"看過的論文：{report.papers:,}",
        f"有兩個以上 DOI 的論文（任一個符合就算符合）：{report.multi_doi:,}",
        f"1. {verb_out}（in_scope true → false）：合計 {len(out):,}",
        *_grouped(out, journal_keys),
        f"2. {verb_back}（in_scope false → true）：合計 {len(back):,}",
        *_grouped(back, journal_keys),
        "3. 第 1 項裡：",
        f"   目前在 counted_paper（已發佈的數字會少幾篇）：{sum(c.counted for c in out):,}",
        f"   在至少一位成員的文獻庫裡：{sum(c.in_library for c in out):,}",
        f"   是評估題組的正解：{sum(c.eval_relevant for c in out):,}",
        f"4. 追蹤期刊裡沒有 DOI、in_scope 為真（不檢查 DOI，行為不變）：{report.no_doi_in_scope:,}",
        "5. 每一篇的 DOI（依期刊、前綴、DOI 排序）",
        f"   {verb_out}：",
        *_listed(out, journal_keys),
        f"   {verb_back}：",
        *_listed(back, journal_keys),
    ]
    if report.applied and report.audit_event_id is not None:
        lines.append(f"稽核事件：{report.audit_event_id}")
    return lines
