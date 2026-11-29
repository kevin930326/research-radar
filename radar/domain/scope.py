"""追蹤範圍的判定：`paper.in_scope` 只由這裡的 `is_in_scope` 算（AD-5、ADR-0065）。

追蹤範圍＝期刊在設定的 ISSN-L 集合裡、出版年 ≥ 起始年，而且（有 DOI 時）DOI 符合那本期刊設定的
DOI 前綴（`config/journals.yaml` 的 `doi_prefixes`，ADR-0065）。DOI 前綴的比對
（`doi_matches_prefix`）、一篇有好幾個 DOI 時的判定（`is_in_scope_for_dois`，寫入與
`radar rescope` 共用）與「登記者前綴」（`doi_registrant`，`radar rescope` 試跑報表分組用）
也只在這裡。
"""

import re
import string
from collections.abc import Iterable
from dataclasses import dataclass

from radar.domain.identifiers import normalize_issn_l
from radar.domain.policy import PublisherExclusions

# 追蹤範圍的起始年（含）。起點固定，不是「往回推 N 年」；沒有上限（PRD FR-8）。
TRACKING_START_YEAR = 2016

# DOI 前綴的形狀：`10.<數字>(.<數字>)*`，後面可以接 `/<不是空的後段>`（例如 `10.17705/1jais`）。
_DOI_PREFIX_SHAPE = re.compile(r"10\.[0-9]+(?:\.[0-9]+)*(?:/.+)?", re.DOTALL)
_ASCII_LOWER = str.maketrans(string.ascii_uppercase, string.ascii_lowercase)

# 每本期刊的 DOI 前綴：（ISSN-L, 前綴們）。不可變、可 hash。
type DoiPrefixes = tuple[tuple[str, tuple[str, ...]], ...]


def normalize_doi_prefix(value: str) -> str:
    """設定檔的一個 DOI 前綴 → 去頭尾空白、ASCII 字母轉小寫後的寫法。

    形狀要是 `10.<數字>(.<數字>)*`，後面可以接 `/<不是空的後段>`；全部可印出、不含空白。

    Raises:
        TypeError: 不是 `str`。
        ValueError: 空字串或形狀不對。
    """
    if not isinstance(value, str):
        raise TypeError(f"DOI 前綴要是 str（現在是 {type(value).__name__}）")
    text = value.strip().translate(_ASCII_LOWER)
    if not text:
        raise ValueError("DOI 前綴不能是空字串")
    if (
        not _DOI_PREFIX_SHAPE.fullmatch(text)
        or not text.isprintable()
        or any(character.isspace() for character in text)
    ):
        shown = value if len(value) <= 80 else value[:80] + "…"
        raise ValueError(f"看不懂的 DOI 前綴：{shown!r}（要像 10.1287 或 10.17705/1jais）")
    return text


def doi_registrant(doi: str) -> str:
    """DOI 的登記者前綴：第一個 `/` 前面那段（ASCII 轉小寫），例如 `10.17705/1jais.00500` →
    `10.17705`。`doi` 是正規化後的 DOI（`normalize_doi` 的結果）。
    """
    return doi.translate(_ASCII_LOWER).split("/", 1)[0]


def doi_matches_prefix(doi: str, prefix: str) -> bool:
    """DOI 符不符合一個前綴（ADR-0065）。兩邊都先 ASCII 轉小寫。

    - 前綴沒有 `/`（例如 `10.1287`）：DOI 的登記者前綴要**完全等於**它
      （`10.12870/x` 不符合 `10.1287`）。
    - 前綴有 `/`（例如 `10.17705/1jais`）：DOI 以它開頭就算符合
      （`10.17705/1jais.00500` 符合，`10.17705/1cais.04501` 不符合）。
    """
    lowered = doi.translate(_ASCII_LOWER)
    wanted = prefix.translate(_ASCII_LOWER)
    if "/" in wanted:
        return lowered.startswith(wanted)
    return doi_registrant(lowered) == wanted


@dataclass(frozen=True)
class ScopeSettings:
    """寫入論文時要的設定：追蹤期刊的 ISSN-L（建立時正規化）與起始年、每本期刊的 DOI 前綴，以及
    示範站排除的出版社。

    `demo_publishers` 是 `config/demo_publishers.yaml` 的排除清單（`domain/policy.py` 的
    `is_demo_eligible` 用）；None＝沒有載入，寫入的論文一律不算示範站可用。正式的寫入路徑
    （每週更新、reparse）用 `DomainConfig.scope_settings()` 建，一定帶清單（ADR-0052）。
    放在這裡而不另開參數：寫入函式與每週更新、reparse 本來就一路傳這個設定。

    `doi_prefixes` 是 `config/journals.yaml` 每本期刊的 `doi_prefixes`（ADR-0065）：（ISSN-L,
    前綴們）。建立時 ISSN-L 經 `normalize_issn_l`、前綴經 `normalize_doi_prefix`、依 ISSN-L 排序，
    前綴是空的那本拿掉。預設空的＝不檢查任何期刊的 DOI。同一本期刊出現兩次丟 `ValueError`。
    """

    journals: frozenset[str]
    start_year: int = TRACKING_START_YEAR
    demo_publishers: PublisherExclusions | None = None
    doi_prefixes: DoiPrefixes = ()

    def __post_init__(self) -> None:
        object.__setattr__(
            self, "journals", frozenset(normalize_issn_l(issn) for issn in self.journals)
        )
        object.__setattr__(self, "doi_prefixes", _normalized_prefixes(self.doi_prefixes))

    def prefixes_for(self, journal_issn_l: str) -> tuple[str, ...]:
        """這本期刊設定的 DOI 前綴；沒設是空的（＝不檢查）。

        Raises:
            InvalidIdentifierError: `journal_issn_l` 不是看得懂的 ISSN-L。
        """
        wanted = normalize_issn_l(journal_issn_l)
        for issn_l, prefixes in self.doi_prefixes:
            if issn_l == wanted:
                return prefixes
        return ()


def _normalized_prefixes(entries: Iterable[tuple[str, Iterable[str]]]) -> DoiPrefixes:
    by_issn: dict[str, tuple[str, ...]] = {}
    for issn_l, prefixes in entries:
        key = normalize_issn_l(issn_l)
        if isinstance(prefixes, str):
            # 單一字串會被逐字拆開，當成寫錯。
            raise TypeError("一本期刊的 DOI 前綴要是字串的序列，不是單一字串")
        if key in by_issn:
            raise ValueError(f"DOI 前綴裡同一本期刊出現兩次（{key}）")
        normalized = tuple(dict.fromkeys(normalize_doi_prefix(prefix) for prefix in prefixes))
        by_issn[key] = normalized
    return tuple(sorted((key, value) for key, value in by_issn.items() if value))


def is_in_scope(
    journal_issn_l: str | None,
    publication_year: int | None,
    settings: ScopeSettings,
    *,
    doi: str | None,
) -> bool:
    """期刊在設定的 ISSN-L 集合裡、而且出版年 ≥ 起始年（沒有上限），而且 DOI 符合那本期刊的
    前綴（ADR-0065）。期刊或出版年是 None 就是 False。

    `doi` 是必填的關鍵字參數（可以傳 None）：None、或那本期刊沒設前綴，就不檢查 DOI（沒有 DOI 的
    論文和加前綴規則之前一樣）；有設前綴時要符合其中一個（`doi_matches_prefix`）。`doi` 是正規化
    後的 DOI（`normalize_doi` 的結果）。

    Raises:
        InvalidIdentifierError: `journal_issn_l` 不是看得懂的 ISSN-L。
    """
    if journal_issn_l is None or publication_year is None:
        return False
    issn_l = normalize_issn_l(journal_issn_l)
    if issn_l not in settings.journals or publication_year < settings.start_year:
        return False
    if doi is None:
        return True
    prefixes = settings.prefixes_for(issn_l)
    return not prefixes or any(doi_matches_prefix(doi, prefix) for prefix in prefixes)


def is_in_scope_for_dois(
    journal_issn_l: str | None,
    publication_year: int | None,
    settings: ScopeSettings,
    dois: Iterable[str],
) -> bool:
    """一篇論文所有 DOI 的追蹤範圍判定（ADR-0065）：沒有 DOI 時照 `doi=None`（不檢查 DOI）；
    有 DOI 時任一個 `is_in_scope` 為真就算。

    寫入論文（`repo/papers.upsert_by_external_id`，用這篇寫完之後保有的全部 DOI）與
    `radar rescope` 的重算（`domain/rescope.rescoped_in_scope`，用存下的全部 DOI）都只經這裡，
    兩條路對同一篇、同一份設定算出一樣的結果。

    Raises:
        InvalidIdentifierError: `journal_issn_l` 不是看得懂的 ISSN-L。
    """
    values = tuple(dois)
    if not values:
        return is_in_scope(journal_issn_l, publication_year, settings, doi=None)
    return any(is_in_scope(journal_issn_l, publication_year, settings, doi=doi) for doi in values)
