"""領域設定的型別（AD-18）：`config/` 下的五個檔。

- `journals.yaml`：追蹤的期刊（`JournalsConfig`）。
- `openalex.yaml`：OpenAlex 的呼叫設定（`OpenAlexConfig`）。
- `exclusion_rules.yaml`：標記非研究文章的排除規則（`ExclusionRulesConfig`，PRD FR-8）。
- `keyword_sources.yaml`：目前用哪個關鍵字來源（`KeywordSourcesConfig`，ADR-0016）。
- `demo_publishers.yaml`：示範站不放完整內容的出版社與期刊（`DemoPublishersConfig`，ADR-0052）。

另外 `crossref.yaml`（`CrossrefConfig`，Story 6.4a、ADR-0082）不在 `DomainConfig` 裡，只有用 DOI
查單篇的地方讀（`radar.config.load_crossref_config`）。

檔案只由 `radar/config.py` 讀（YAML safe load、重複的鍵也算錯），讀進來後用這裡的模型驗證；
api、worker 啟動時與 CLI 每個指令執行前都驗證一次，錯了就不啟動。
"""

import dataclasses
import re
from decimal import Decimal
from typing import Self
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from radar.domain.identifiers import InvalidIdentifierError, normalize_issn_l, normalize_openalex_id
from radar.domain.papers import KeywordSource
from radar.domain.policy import PublisherExclusions, normalize_publisher_name
from radar.domain.scope import ScopeSettings, normalize_doi_prefix

_FROZEN = ConfigDict(frozen=True, extra="forbid")


class Journal(BaseModel):
    """一本追蹤的期刊。"""

    model_config = _FROZEN

    # 期刊代號：小寫英文開頭、只用小寫英文、數字、底線。
    key: str = Field(pattern=r"^[a-z][a-z0-9_]*$", max_length=64)
    name: str = Field(min_length=1, max_length=300)
    # OpenAlex 的 ISSN-L；經 `normalize_issn_l`（只檢查格式，ADR-0020）。
    issn_l: str
    # 正式版的 DOI 前綴（ADR-0065）：經 `normalize_doi_prefix`（去頭尾空白、ASCII 轉小寫、
    # 檢查形狀）；同一本裡重複算錯。空的或不寫＝這本不檢查 DOI。
    doi_prefixes: tuple[str, ...] = ()
    # 示範站首頁星系用的兩個選填欄位（ADR-0007 `home.json`、ADR-0061）。
    # - 簡稱：不寫就用代號的大寫（`display_short_name`）。
    # - 第幾條旋臂（從 1 起）：不寫就排在有寫的後面，照檔案的順序（`JournalsConfig.arm_journals`）。
    short_name: str | None = Field(default=None, min_length=1, max_length=20)
    arm_order: int | None = Field(default=None, ge=1, strict=True)

    @property
    def display_short_name(self) -> str:
        """畫面上的簡稱：有設定就用設定的，沒有就用代號的大寫。"""
        return self.key.upper() if self.short_name is None else self.short_name

    @field_validator("doi_prefixes")
    @classmethod
    def _normalize_doi_prefixes(cls, values: tuple[str, ...]) -> tuple[str, ...]:
        normalized: list[str] = []
        problems: list[str] = []
        for index, value in enumerate(values):
            try:
                prefix = normalize_doi_prefix(value)
            except ValueError as exc:
                problems.append(f"第 {index} 個：{exc}")
                continue
            if prefix in normalized:
                first = normalized.index(prefix)
                problems.append(f"第 {index} 個和第 {first} 個重複（{prefix!r}）")
            normalized.append(prefix)
        if problems:
            raise ValueError("；".join(problems))
        return tuple(normalized)

    @field_validator("name", "short_name")
    @classmethod
    def _check_name(cls, value: str | None) -> str | None:
        if value is not None and not value.strip():
            raise ValueError("不能是空白")
        return value

    @field_validator("issn_l", mode="before")
    @classmethod
    def _normalize_issn_l(cls, value: object) -> object:
        # 只處理字串；其他型別交給 pydantic 回報「要是字串」。
        return normalize_issn_l(value) if isinstance(value, str) else value


class JournalsConfig(BaseModel):
    """`config/journals.yaml`：從哪一年起抓、追蹤哪些期刊。"""

    model_config = _FROZEN

    start_year: int = Field(ge=1900, le=9999)
    journals: tuple[Journal, ...] = Field(min_length=1)

    @field_validator("journals")
    @classmethod
    def _no_duplicates(cls, journals: tuple[Journal, ...]) -> tuple[Journal, ...]:
        problems: list[str] = []
        for field in ("key", "issn_l", "arm_order"):
            first_index: dict[object, int] = {}
            for index, journal in enumerate(journals):
                value = getattr(journal, field)
                if value is None:  # 選填的欄位沒寫：不算重複
                    continue
                if value in first_index:
                    problems.append(
                        f"journals.{index}.{field} 和 journals.{first_index[value]}.{field}"
                        f" 重複（{value!r}）"
                    )
                else:
                    first_index[value] = index
        if problems:
            raise ValueError("；".join(problems))
        return journals

    def arm_journals(self) -> tuple[Journal, ...]:
        """全部期刊，照示範站首頁星系的旋臂順序：有寫 `arm_order` 的依它由小到大，沒寫的排在後面、
        照檔案裡的順序。"""
        placed = [journal for journal in self.journals if journal.arm_order is not None]
        rest = [journal for journal in self.journals if journal.arm_order is None]
        return (*sorted(placed, key=lambda journal: journal.arm_order or 0), *rest)

    def scope_settings(self) -> ScopeSettings:
        """追蹤範圍的設定：這些期刊的 ISSN-L、起始年與 DOI 前綴（`domain/scope.py` 的
        `is_in_scope` 用；DOI 前綴屬於追蹤範圍，ADR-0065）。

        **不帶示範站的排除清單**（`demo_publishers` 是 None）：拿它寫入的論文一律不算示範站可用。
        正式的寫入路徑（每週更新、reparse）要用 `DomainConfig.scope_settings()`；這個只留給只看
        追蹤範圍的地方與既有測試。
        """
        return ScopeSettings(
            frozenset(journal.issn_l for journal in self.journals),
            start_year=self.start_year,
            doi_prefixes=tuple(
                (journal.issn_l, journal.doi_prefixes)
                for journal in self.journals
                if journal.doi_prefixes
            ),
        )


class OpenAlexRetry(BaseModel):
    """409、429、5xx、連線錯誤與逾時的重試（只在 adapter 裡，stamina）。

    Crossref 的設定（`CrossrefConfig.retry`）也用這個形狀（Crossref 重試 429、5xx、連線錯誤
    與逾時）。
    """

    model_config = _FROZEN

    attempts: int = Field(ge=1, le=20)
    wait_initial_seconds: float = Field(gt=0, le=60)
    wait_max_seconds: float = Field(gt=0, le=600)
    wait_jitter_seconds: float = Field(ge=0, le=60)
    retry_after_max_seconds: float = Field(ge=0, le=3600)

    @model_validator(mode="after")
    def _check_waits(self) -> Self:
        if self.wait_max_seconds < self.wait_initial_seconds:
            raise ValueError("wait_max_seconds 不能小於 wait_initial_seconds")
        return self


class OpenAlexQuota(BaseModel):
    """每日額度（AD-29）。金額一律 `Decimal`。"""

    model_config = _FROZEN

    daily_budget_usd: Decimal = Field(gt=0, lt=1_000_000, allow_inf_nan=False)
    # 今天的用量到 `daily_budget_usd × stop_at_ratio` 就停下；0 < 比例 ≤ 1。
    stop_at_ratio: Decimal = Field(gt=0, le=1, allow_inf_nan=False)
    # 回應沒有 `x-ratelimit-cost-usd` 標頭時，一次請求算多少錢。
    default_request_cost_usd: Decimal = Field(ge=0, lt=1_000_000, allow_inf_nan=False)

    @property
    def stop_at_usd(self) -> Decimal:
        """今天的用量到這個金額就停下。"""
        return self.daily_budget_usd * self.stop_at_ratio


class OpenAlexConfig(BaseModel):
    """`config/openalex.yaml`。API key 不在這裡，放環境變數 `RADAR_OPENALEX_API_KEY`。"""

    model_config = _FROZEN

    base_url: str
    per_page: int = Field(ge=1, le=200)
    # OpenAlex 的上限是每秒 10 個請求（spikes/oq-02/check_coverage.py 的註解記載的官方限制）。
    requests_per_second: float = Field(gt=0, le=10)
    timeout_seconds: float = Field(gt=0, le=300)
    retry: OpenAlexRetry
    quota: OpenAlexQuota

    @field_validator("base_url")
    @classmethod
    def _check_base_url(cls, value: str) -> str:
        return _check_https_base_url(value)


def _check_https_base_url(value: str) -> str:
    """`https://` 開頭、有主機名稱、不帶查詢字串／錨點／帳號密碼；去掉結尾的 `/`。"""
    parts = urlsplit(value)
    if parts.scheme != "https":
        raise ValueError("開頭必須是 https://")
    if not parts.hostname:
        raise ValueError("缺少主機名稱")
    if parts.query or parts.fragment or parts.username or parts.password:
        raise ValueError("不能帶查詢字串、錨點或帳號密碼")
    return value.rstrip("/")


# Crossref 官方 REST API 的基底網址（ADR-0082）：`base_url` 只收這一個（不收別的主機、不收路徑
# 前綴），DOI 不會被送到別的地方。
CROSSREF_API_BASE_URL = "https://api.crossref.org"
# User-Agent：只收通用的「名稱/版本」一個字（例如 `doi-lookup/1.0`），不收空白分隔的其他字（括號裡的
# 網址、email、專案說明都放不進來，ADR-0082）。
_USER_AGENT = re.compile(r"[a-z][a-z0-9-]{0,39}/[0-9]+(?:\.[0-9]+){0,3}")
# 「名稱」也不能是這個專案的名字。
_PROJECT_NAME_PARTS = ("radar",)


class CrossrefConfig(BaseModel):
    """`config/crossref.yaml`（Story 6.4a、ADR-0082）。Crossref 不用 key，也不帶任何聯絡方式。"""

    model_config = _FROZEN

    base_url: str
    # Crossref 公開（不留聯絡方式）的用量：DOI 單篇查詢每秒 5 個、同時 1 個（2026-12-17 查官方
    # 文件，ADR-0082）；設定檔驗證不收超過 5 的值。
    requests_per_second: float = Field(gt=0, le=5)
    timeout_seconds: float = Field(gt=0, le=300)
    # 一份回應最多幾個位元組；超過就當查詢失敗（不讀完）。
    max_response_bytes: int = Field(ge=1024, le=10 * 1024 * 1024)
    # 送出的 User-Agent：通用的「名稱/版本」，不放人名、email、專案名稱。
    user_agent: str = Field(min_length=1, max_length=60)
    retry: OpenAlexRetry

    @field_validator("base_url")
    @classmethod
    def _check_base_url(cls, value: str) -> str:
        if _check_https_base_url(value) != CROSSREF_API_BASE_URL:
            raise ValueError(f"只能是 Crossref 官方的 {CROSSREF_API_BASE_URL}")
        return CROSSREF_API_BASE_URL

    @field_validator("user_agent")
    @classmethod
    def _check_user_agent(cls, value: str) -> str:
        if not _USER_AGENT.fullmatch(value):
            raise ValueError("只收通用的「名稱/版本」（小寫英文與連字號／數字與點），不收其他字")
        if "mailto" in value or any(part in value for part in _PROJECT_NAME_PARTS):
            raise ValueError("不能放 mailto 或專案名稱")
        return value


class ExclusionRule(BaseModel):
    """一條排除規則：標題符合 `title_equals` 或 `title_starts_with` 其中一個字串就標成 `reason`。

    比對前標題與規則字串都做同一個正規化（`domain/exclusion.py` 的 `normalize_title`）。
    """

    model_config = _FROZEN

    # 寫進 `paper.excluded_reason` 的代碼：小寫英文開頭、只用小寫英文、數字、底線。
    reason: str = Field(pattern=r"^[a-z][a-z0-9_]*$", max_length=64)
    title_equals: tuple[str, ...] = ()
    title_starts_with: tuple[str, ...] = ()

    @field_validator("title_equals", "title_starts_with")
    @classmethod
    def _no_blank_strings(cls, values: tuple[str, ...]) -> tuple[str, ...]:
        for index, value in enumerate(values):
            if not value.strip():
                raise ValueError(f"第 {index} 個字串是空白")
        return values

    @model_validator(mode="after")
    def _require_a_pattern(self) -> Self:
        if not self.title_equals and not self.title_starts_with:
            raise ValueError("title_equals 與 title_starts_with 至少要有一個非空白字串")
        return self


class ExclusionRulesConfig(BaseModel):
    """`config/exclusion_rules.yaml`：依檔案順序比對，第一條符合的勝出；可以是空清單。"""

    model_config = _FROZEN

    rules: tuple[ExclusionRule, ...]


class KeywordSourcesConfig(BaseModel):
    """`config/keyword_sources.yaml`：目前畫面與統計用哪個關鍵字來源（ADR-0016）。

    寫入不看這個值：OpenAlex 的關鍵字一律以 `openalex` 寫入；換來源時先寫新來源、再改 `active`。
    """

    model_config = _FROZEN

    active: KeywordSource


class DemoExcludedPublisher(BaseModel):
    """一家示範站不放完整內容的出版社：OpenAlex 的出版社 ID 或名稱，任一個對上就排除。

    `id` 可以是 None（還沒查證）；`name` 用 OpenAlex `host_organization_name` 的完整寫法，比對前
    做 `normalize_publisher_name`（只比字母與數字；兩筆名稱得到同一個鍵不算錯，合併成一筆）。
    `note` 寫來源或為什麼列（只給人看）。
    """

    model_config = _FROZEN

    id: str | None
    name: str = Field(min_length=1, max_length=300)
    note: str = Field(min_length=1, max_length=500)

    @field_validator("id", mode="before")
    @classmethod
    def _normalize_id(cls, value: object) -> object:
        # 只處理字串；其他型別交給 pydantic 回報。
        if not isinstance(value, str):
            return value
        try:
            normalized = normalize_openalex_id(value)
        except InvalidIdentifierError:
            raise ValueError("要是 OpenAlex 的出版社 ID（P 開頭）") from None
        if not normalized.startswith("P"):
            raise ValueError("要是 OpenAlex 的出版社 ID（P 開頭）")
        return normalized

    @field_validator("name", "note")
    @classmethod
    def _not_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("不能是空白")
        return value

    @field_validator("name")
    @classmethod
    def _has_letters_or_digits(cls, value: str) -> str:
        # 比對只看字母與數字（ADR-0052 第 5 點）；一個都沒有的名稱什麼都對不上，當成寫錯。
        if not normalize_publisher_name(value):
            raise ValueError("至少要有一個字母或數字")
        return value


class DemoExcludedJournal(BaseModel):
    """一本示範站不放完整內容的期刊：論文的期刊 ISSN-L 對上就排除（ADR-0052 更新 2026-11-22）。

    `issn_l` 經 `normalize_issn_l`（有無連字號、小寫 x 都收；看不懂算寫錯）；兩筆正規化後相同不算
    錯（合併成一筆）。`name`、`note` 只給人看，不參與比對。
    """

    model_config = _FROZEN

    issn_l: str
    name: str = Field(min_length=1, max_length=300)
    note: str = Field(min_length=1, max_length=500)

    @field_validator("issn_l", mode="before")
    @classmethod
    def _normalize_issn_l(cls, value: object) -> object:
        # 只處理字串；其他型別交給 pydantic 回報「要是字串」。
        return normalize_issn_l(value) if isinstance(value, str) else value

    @field_validator("name", "note")
    @classmethod
    def _not_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("不能是空白")
        return value


class DemoPublishersConfig(BaseModel):
    """`config/demo_publishers.yaml`：示範站不放完整內容的出版社與期刊（ADR-0007 第 5 點、
    ADR-0052）。

    `excluded`（出版社）至少一筆（Kevin 2026-11-14 決定先放 IEEE；整個清單不見等於全部放行，所以
    不收空清單）。`excluded_journals`（期刊）可以是空的或不寫＝不依期刊排除；和出版社那一道是
    「任一個對上就排除」（ADR-0052 更新 2026-11-22）。
    """

    model_config = _FROZEN

    excluded: tuple[DemoExcludedPublisher, ...] = Field(min_length=1)
    excluded_journals: tuple[DemoExcludedJournal, ...] = ()

    def exclusions(self) -> PublisherExclusions:
        """`is_demo_eligible` 用的排除清單（`PublisherExclusions` 建立時自己正規化 ID、名稱、
        ISSN-L）。
        """
        return PublisherExclusions(
            ids=frozenset(entry.id for entry in self.excluded if entry.id is not None),
            names=frozenset(entry.name for entry in self.excluded),
            journal_issn_ls=frozenset(entry.issn_l for entry in self.excluded_journals),
        )


class DomainConfig(BaseModel):
    """五個領域設定檔合在一起。"""

    model_config = _FROZEN

    journals: JournalsConfig
    openalex: OpenAlexConfig
    exclusion_rules: ExclusionRulesConfig
    keyword_sources: KeywordSourcesConfig
    demo_publishers: DemoPublishersConfig

    def scope_settings(self) -> ScopeSettings:
        """寫入論文用的設定：追蹤範圍（`journals.yaml`，含 DOI 前綴）＋示範站排除的出版社與期刊。

        正式的寫入路徑（每週更新、reparse）一律用這個，不用 `JournalsConfig.scope_settings()`
        （那個不帶排除清單，寫入的論文一律不算示範站可用）。
        """
        return dataclasses.replace(
            self.journals.scope_settings(), demo_publishers=self.demo_publishers.exclusions()
        )
