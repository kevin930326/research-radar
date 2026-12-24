"""示範站匯出的白名單與自我檢查（Story 3.7、ADR-0007、ADR-0061、AD-20）。

- **白名單**：每一種資料檔一個「多餘欄位即報錯」的模型（`DEMO_FILE_MODELS`），全部列在
  `demo-openapi.json`（`build_demo_openapi` 產生，repo 裡放一份，測試檢查兩邊一致）。論文只有兩層：
  `DemoPaperBiblio`（全部 `counted_paper`）與 `DemoPaperFull`（只有示範站有完整內容的論文）。
  書目、分類、中文重點、研究模型照 ADR-0007 第 4 點逐欄列（`DemoBiblio` 等），不整個套成員版的
  共用模型；本身整個在清單裡的形狀（快照、來歷、顯示名稱、原文摘要、全文連結、構面與假設）才共用
  `domain/contracts.py` 的模型（ADR-0010 第 12 項、ADR-0061）。
- **目錄**：本機是 `preview/manifest.json` 與 `preview/<匯出編號>/…`；`RADAR_DEMO_PUBLISH` 開著時
  同一批檔再原樣傳到公開站的 `data/`（結構相同，鍵的規則在 `domain/demo_site.py`）。資料檔的路徑
  由 `data_file_path`、`shard_file_name` 決定。
- **自我檢查**（`check_demo_files`，寫 manifest 之前）：ADR-0007 第 1、2、3 項，與第 6 項的分片
  與索引部分（排除清單裡的出版社或期刊的論文沒有完整內容）；第 4 項的計數方塊部分（`cube.json`
  每一格用 `papers-index.json` 重算，Story 3.15）；第 4 項的首頁讀數、第 5 項與第 6 項的首頁部分，
  以及首頁兩個檔與標題檔的逐列核對（Story 13.1；標題是不是那一篇的在 `check_demo_titles`）。第 4 項
  的趨勢、關係部分、第 5 項與第 6 項的關係、問答部分由之後的 Story 補（ADR-0061「留到之後」）。排除
  清單的論文的摘要與 AI 產出有沒有出現在別的地方，由 `domain/demo_text_check.py` 檢查。
- 這裡只有純函式與模型；讀資料庫、寫檔在 `services/demo_export.py`。
"""

import contextlib
import json
import re
import unicodedata
import uuid
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum
from typing import Annotated, Any, Final, Self, get_args
from urllib.parse import unquote

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StrictBool,
    StringConstraints,
    ValidationError,
    model_validator,
)
from pydantic.json_schema import GenerateJsonSchema, JsonSchemaValue, models_json_schema
from pydantic_core import core_schema

from radar.domain.ai_blocks import (
    AiBlock,
    AiBlockState,
    AiProduct,
    ClassificationFieldValue,
    ClassificationValue,
    ResearchModelValue,
    ZhSummaryValue,
)
from radar.domain.contracts import (
    ConstructItem,
    CubeDim,
    CubeRow,
    DisplayNames,
    FullTextLinks,
    HypothesisItem,
    PaperAbstract,
    Provenance,
    SnapshotRef,
    TrendParams,
    UtcDateTime,
    doi_url,
    openalex_url,
)
from radar.domain.papers import AbstractSource
from radar.domain.policy import PublisherExclusions
from radar.domain.snapshot import DATA_TIMEZONE
from radar.domain.taxonomy import UNCLASSIFIED

# --- 目錄與檔名 ---------------------------------------------------------------------------------

# 匯出一律先寫到這個目錄；`RADAR_DEMO_PUBLISH` 開著時再傳到公開站的 `data/`，結構相同
# （`domain/demo_site.py`）。
PREVIEW_DIR: Final = "preview"
MANIFEST_FILE: Final = "manifest.json"
TAXONOMY_FILE: Final = "taxonomy.json"
PAPERS_INDEX_FILE: Final = "papers-index.json"
TITLES_FILE: Final = "titles.json"
# 計數方塊（Story 3.15、ADR-0062）：和成員版 `GET /api/v1/cube` 同一個形狀，多 `export_id`。
CUBE_FILE: Final = "cube.json"
# 首頁（Story 13.1、ADR-0007「檔案」）：期刊清單與發現卡；星系圖的一篇一點。
HOME_FILE: Final = "home.json"
GALAXY_FILE: Final = "galaxy.json"
PAPERS_DIR: Final = "papers"
# 論文詳情每 200 篇一個分片檔（ADR-0007「檔案」）：第 i 列在第 ⌊i÷200⌋ 個分片。
SHARD_SIZE: Final = 200
# 分片檔名的位數（`000.json`）：一萬篇是 50 個分片，三位數夠到 20 萬篇。
_SHARD_DIGITS: Final = 3
_MAX_SHARDS: Final = 10**_SHARD_DIGITS

# 匯出編號＝快照編號加這個快照的第幾次匯出（例如 `12-2`）。
EXPORT_ID_PATTERN: Final = r"^[1-9][0-9]{0,8}-[1-9][0-9]{0,8}$"
ExportId = Annotated[str, StringConstraints(pattern=EXPORT_ID_PATTERN)]
_EXPORT_ID = re.compile(EXPORT_ID_PATTERN)

# 分類標籤可以公開的「目前的摘要」來源（AD-20：摘要來源是 Semantic Scholar 的論文，完整內容與分類
# 標籤都不輸出）。沒有目前的摘要的論文（分類只看標題）也輸出標籤。這和 view `demo_full_paper` 的
# 「摘要來源允許公開」是同一個清單（遷移 0021）；整合測試檢查兩邊一致（ADR-0061）。
DEMO_LABEL_ABSTRACT_SOURCES: Final = frozenset({AbstractSource.OPENALEX})

# 示範站論文清單一頁幾篇（epics Story 3.14）：放在 manifest 的 `client_config`，前端不另外寫一份
# （AD-21、ADR-0061）。成員版的找論文清單一頁篇數不變。
DEMO_PAPER_LIST_PAGE_SIZE: Final = 50


def export_id_for(snapshot_number: int, sequence: int) -> str:
    """快照編號與序號 → 匯出編號（`12-2`）。

    Raises:
        ValueError: 任一個不是正整數。
    """
    for name, value in (("snapshot_number", snapshot_number), ("sequence", sequence)):
        if type(value) is not int or value < 1:
            raise ValueError(f"{name} 要是正整數")
    return f"{snapshot_number}-{sequence}"


def shard_file_name(shard: int) -> str:
    """第 `shard` 個分片的檔名（`000.json`）。

    Raises:
        ValueError: 不是 0 到 999 的整數。
    """
    if type(shard) is not int or not 0 <= shard < _MAX_SHARDS:
        raise ValueError(f"分片編號要是 0 到 {_MAX_SHARDS - 1} 的整數")
    return f"{shard:0{_SHARD_DIGITS}d}.json"


def export_order(export_id: str) -> tuple[int, int]:
    """匯出編號 → （快照編號, 序號），用來比哪一次比較新（大的比較新）。

    Raises:
        ValueError: 匯出編號的格式不對。
    """
    if not isinstance(export_id, str) or not _EXPORT_ID.fullmatch(export_id):
        raise ValueError("匯出編號的格式不對")
    snapshot_number, _, sequence = export_id.partition("-")
    return int(snapshot_number), int(sequence)


def data_file_path(export_id: str, name: str) -> str:
    """資料檔相對於 `preview/`（或 `data/`）的路徑：`<匯出編號>/<name>`。

    Raises:
        ValueError: 匯出編號的格式不對。
    """
    if not _EXPORT_ID.fullmatch(export_id):
        raise ValueError("匯出編號的格式不對")
    return f"{export_id}/{name}"


# --- 狀態表 `demo_export`（AD-14、AR-17）------------------------------------------------------


class DemoExportStatus(StrEnum):
    """一次匯出的狀態。同一個快照同時只能有一筆 `queued` 或 `running`（部分唯一索引）。"""

    QUEUED = "queued"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"


class DemoExportFailure(StrEnum):
    """匯出失敗的原因代碼（`demo_export.failure_reason`；細節只在日誌）。"""

    NO_OUTPUT_DIR = "no_output_dir"  # 沒有設定匯出資料夾（RADAR_DEMO_EXPORT_DIR）
    CONFIG_ERROR = "config_error"  # worker 讀設定檔失敗（還沒開始匯出）
    SNAPSHOT_CHANGED = "snapshot_changed"  # 排入之後發佈了新的快照（照新的快照再排一次）
    SELF_CHECK_FAILED = "self_check_failed"  # 寫 manifest 之前的自我檢查沒過
    OUTPUT_EXISTS = "output_exists"  # 這個匯出編號的目錄已經存在（不覆寫）
    OUTPUT_UNSAFE = "output_unsafe"  # 輸出位置是符號連結或跑出輸出資料夾（不寫）
    SUPERSEDED = "superseded"  # manifest 已經指向比這次新的匯出（不蓋回舊的）
    MANIFEST_UNREADABLE = "manifest_unreadable"  # 現有的 manifest 讀不懂（不知道新舊，不蓋）
    OUTPUT_BUSY = "output_busy"  # 等發佈的鎖超過時限（拿著的一方卡住了）
    # 下面四個只在 RADAR_DEMO_PUBLISH 開著、同步到公開站時會有；再試一次也不會好，要重新匯出或由人
    # 處理。這時本機的 manifest 已經換好，公開站維持原來那一版。
    PUBLISH_CONFLICT = "publish_conflict"  # 公開站已經有同名、內容卻不同的檔（不覆寫）
    SITE_MANIFEST_UNREADABLE = "site_manifest_unreadable"  # 公開站的 manifest 讀不懂（不蓋）
    PUBLISH_OLD_FORMAT = "publish_old_format"  # 這一批是舊格式（少了幾項檢查，不上傳）
    PUBLISH_SOURCE_MISMATCH = "publish_source_mismatch"  # 本機的檔和它的 manifest 對不上
    # 行程被中斷（Ctrl-C 這類變成例外的中斷）。SIGTERM 不會變成例外：被系統結束的那一筆停在
    # running，6 小時後由 sweep 補排。
    INTERRUPTED = "interrupted"
    ERROR = "error"  # 其他錯誤（類別記在日誌）


class DemoExportBusyError(Exception):
    """最新的快照已經有一筆排隊中或執行中的匯出。"""


class DemoExportError(Exception):
    """匯出失敗（`failure` 是記進 `demo_export` 的原因代碼）。"""

    def __init__(self, failure: DemoExportFailure, message: str) -> None:
        self.failure = failure
        super().__init__(message)


@dataclass(frozen=True, slots=True)
class DemoExportRun:
    """`demo_export` 的一列（含它的快照編號）。`run_token`：接手執行的那一次的代號（`running` 才有；
    只有拿著這個代號的行程能寫檔、能把它結束）。"""

    id: uuid.UUID
    snapshot_id: uuid.UUID
    snapshot_number: int
    sequence: int
    status: DemoExportStatus
    run_token: uuid.UUID | None = None

    @property
    def export_id(self) -> str:
        return export_id_for(self.snapshot_number, self.sequence)


# --- 匯出要讀的論文欄位（repo 讀、services 組）------------------------------------------------


def _check_text_tuple(name: str, value: object) -> None:
    if not isinstance(value, tuple) or not all(isinstance(item, str) for item in value):
        raise ValueError(f"{name} 要是字串的 tuple")


@dataclass(frozen=True, slots=True)
class DemoPaperFacts:
    """`repo/papers.list_demo_paper_facts` 讀出的一篇論文（`PublicViewer` 看得到的，也就是
    `counted_paper` 裡的）。不含摘要內容：摘要只對 `in_demo_full_paper` 的論文另外讀。

    - `doi`、`openalex_id`：正規化後的值；一篇有好幾個時是最早記上的那一個。
    - `publisher_ids`、`publisher_names`：出版社自己那一版的出版社 ID 與名稱（含上層出版社），
      匯出時再用排除清單直接判一次（ADR-0007 第 6 項、ADR-0061）；不寫進任何檔。
    - `abstract_source`：目前的摘要的來源；沒有目前的摘要是 None。
    - `demo_eligible`：資料庫存的 `paper.demo_eligible`（寫入時由 `policy.is_demo_eligible` 判定，
      view `demo_full_paper` 用的就是這一欄）。匯出時還要再對排除清單擋一次（`demo_eligible_for`）。
    - `in_demo_full_paper`：在 view `demo_full_paper` 裡（示範站有完整內容）。
    - `is_new_this_week`：第一次算進的快照（`first_snapshot_id`）就是最新已發佈的快照。

    Raises:
        ValueError: `authors`、`publisher_ids`、`publisher_names` 不是字串的 tuple、
            被引用次數是負的。
    """

    paper_id: uuid.UUID
    title: str
    authors: tuple[str, ...]
    publication_year: int | None
    journal_issn_l: str | None
    volume: str | None
    issue: str | None
    first_page: str | None
    last_page: str | None
    cited_by_count: int | None
    doi: str | None
    openalex_id: str | None
    publisher_ids: tuple[str, ...]
    publisher_names: tuple[str, ...]
    abstract_source: AbstractSource | None
    demo_eligible: bool
    in_demo_full_paper: bool
    is_new_this_week: bool

    def __post_init__(self) -> None:
        _check_text_tuple("authors", self.authors)
        _check_text_tuple("publisher_ids", self.publisher_ids)
        _check_text_tuple("publisher_names", self.publisher_names)
        if self.cited_by_count is not None and self.cited_by_count < 0:
            raise ValueError("cited_by_count 不能是負的")

    @property
    def labels_allowed(self) -> bool:
        """分類標籤可以公開：沒有目前的摘要，或目前的摘要來源在 `DEMO_LABEL_ABSTRACT_SOURCES`。"""
        return self.abstract_source is None or self.abstract_source in DEMO_LABEL_ABSTRACT_SOURCES


@dataclass(frozen=True, slots=True)
class DemoPublisherFacts:
    """`repo/papers.list_demo_publisher_facts` 讀出的一篇論文的出版社與期刊欄位（自我檢查第 6 項：
    直接用出版社欄位查，不經過 `demo_eligible`，ADR-0007），以及資料庫存的 `demo_eligible`（自我
    檢查核對匯出的 `demo_eligible` 用，`demo_eligible_paper_ids`）。

    Raises:
        ValueError: `publisher_ids`、`publisher_names` 不是字串的 tuple。
    """

    paper_id: uuid.UUID
    publisher_ids: tuple[str, ...]
    publisher_names: tuple[str, ...]
    journal_issn_l: str | None
    demo_eligible: bool = False

    def __post_init__(self) -> None:
        _check_text_tuple("publisher_ids", self.publisher_ids)
        _check_text_tuple("publisher_names", self.publisher_names)


def demo_eligible_for(
    stored: bool,
    publisher_ids: Sequence[str],
    publisher_names: Sequence[str],
    journal_issn_l: str | None,
    exclusions: PublisherExclusions,
) -> bool:
    """匯出寫進 `DemoPaperBiblio.demo_eligible` 的值：資料庫存的 `demo_eligible`
    （`is_demo_eligible` 寫入時判的，含授權、出版社、期刊排除清單；view `demo_full_paper` 用
    同一欄），而且出版社與期刊這時直接對排除清單也沒有對上（清單改了還沒 `radar reparse` 時，
    舊的 true 在這裡擋掉；和不給完整內容的那一道是同一次判定，兩者不會矛盾）。不另外判授權：
    授權只在 `is_demo_eligible` 判（ADR-0007 第 5 點）。
    """
    return stored and not exclusions.matches(
        publisher_ids, publisher_names, journal_issn_l=journal_issn_l
    )


def demo_eligible_paper_ids(
    papers: Iterable[DemoPublisherFacts], exclusions: PublisherExclusions
) -> frozenset[uuid.UUID]:
    """自我檢查用：`demo_eligible` 可以是 true 的論文 id（`demo_eligible_for` 同一個判定，但用另外
    一句讀出的出版社欄位算，不拿組檔用的那份結果檢查自己）。"""
    return frozenset(
        paper.paper_id
        for paper in papers
        if demo_eligible_for(
            paper.demo_eligible,
            paper.publisher_ids,
            paper.publisher_names,
            paper.journal_issn_l,
            exclusions,
        )
    )


def excluded_publisher_paper_ids(
    papers: Iterable[DemoPublisherFacts], exclusions: PublisherExclusions
) -> frozenset[uuid.UUID]:
    """出版社（ID 或名稱，含上層出版社）或期刊 ISSN-L 對上「示範站不放完整內容」清單的論文 id。

    直接用 `PublisherExclusions.matches` 判（和 `is_demo_eligible` 同一份清單、同一個比對規則），
    不看資料庫存的 `demo_eligible`：清單改了卻還沒 `radar reparse` 時，舊的 `demo_eligible` 可能
    還是 true（ADR-0052），這一道照樣擋得住。
    """
    return frozenset(
        paper.paper_id
        for paper in papers
        if exclusions.matches(
            paper.publisher_ids, paper.publisher_names, journal_issn_l=paper.journal_issn_l
        )
    )


# --- 白名單模型 ---------------------------------------------------------------------------------
#
# 每一個欄位都照 ADR-0007 第 4 點的清單逐欄列出（ADR-0061「欄位」）：不直接套成員版的共用模型，
# 免得成員版多出來的欄位（修正人數、意見不一、回報的欄位、`in_scope`、`origin`、`is_retracted`、
# 內部的產出 ID）跟著出去。只有本身就整個在清單裡的形狀（快照、來歷、顯示名稱、原文摘要、全文連結、
# 構面與假設）才共用成員版的模型。

_WHITELIST = ConfigDict(frozen=True, extra="forbid")
_Text = Annotated[str, StringConstraints(min_length=1)]
_JournalKey = Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9_]*$", max_length=64)]
_WITH_PROVENANCE: Final = frozenset({AiBlockState.READY, AiBlockState.EMPTY})


def _check_demo_envelope(
    state: AiBlockState,
    value: object | None,
    provenance: Provenance | None,
    *,
    classification: bool,
) -> None:
    """AI 區塊信封的不變式（和 `domain/ai_blocks.AiBlock` 相同）：只有 `ready`、`empty` 帶來歷而且
    一定要帶；只有 `ready` 帶值而且一定要帶；分類不會是 `empty`。"""
    if (state in _WITH_PROVENANCE) != (provenance is not None):
        raise ValueError("只有 ready 與 empty 帶 provenance，而且一定要帶")
    if (state is AiBlockState.READY) != (value is not None):
        raise ValueError("只有 ready 帶 value，而且一定要帶")
    if classification and state is AiBlockState.EMPTY:
        raise ValueError("分類不會是 empty（至少有 unclassified）")


def _demo_provenance(block: AiBlock) -> Provenance | None:
    return None if block.provenance is None else Provenance.from_domain(block.provenance)


def _checked(block: AiBlock, product: AiProduct) -> AiBlock:
    if not isinstance(block, AiBlock) or block.product is not product:
        raise ValueError(f"要是 {product.value} 的 AiBlock")
    return block


class DemoBiblio(BaseModel):
    """論文的書目（ADR-0007 第 4 點）：論文 ID（內部 ID，和成員版的網址一致）、標題、作者、期刊、
    年份、卷期頁碼、DOI 與 OpenAlex 連結、被引用次數。`doi_url`、`openalex_url` 由 `doi`、
    `openalex_id` 產生，和它們一起有值或一起是 null。"""

    model_config = _WHITELIST

    id: uuid.UUID
    title: _Text
    authors: tuple[str, ...]
    publication_year: int | None = Field(strict=True)
    journal: _JournalKey | None
    journal_issn_l: str | None
    volume: str | None
    issue: str | None
    first_page: str | None
    last_page: str | None
    doi: _Text | None
    doi_url: str | None
    openalex_id: _Text | None
    openalex_url: str | None
    cited_by_count: int | None = Field(ge=0, strict=True)

    @model_validator(mode="after")
    def _check_links(self) -> Self:
        if self.doi_url != (None if self.doi is None else doi_url(self.doi)):
            raise ValueError("doi_url 要由 doi 產生（沒有 doi 時是 null）")
        expected = None if self.openalex_id is None else openalex_url(self.openalex_id)
        if self.openalex_url != expected:
            raise ValueError("openalex_url 要由 openalex_id 產生（沒有 openalex_id 時是 null）")
        return self


class DemoClassificationField(BaseModel):
    """分類的一欄（主題或方法）：代號（排序過、不重複，可能是 `unclassified`）與是否已核對
    （人工值）。
    誰修正的、幾位成員修正過、意見是否不同都不在白名單裡（ADR-0007 第 6 點）。"""

    model_config = _WHITELIST

    keys: tuple[_Text, ...]
    human_verified: StrictBool

    @classmethod
    def from_domain(cls, value: ClassificationFieldValue) -> Self:
        return cls(keys=value.keys, human_verified=value.human_verified)


class DemoClassificationContent(BaseModel):
    """有效的分類：主題與方法兩欄；沒有值的那一欄是 null。"""

    model_config = _WHITELIST

    topic: DemoClassificationField | None
    method: DemoClassificationField | None


class DemoClassificationBlock(BaseModel):
    """分類標籤與它的 AI 標章資料（來歷含是否已核對；`input_kind` 是 `title`＝只根據標題分類）。"""

    model_config = _WHITELIST

    state: AiBlockState
    value: DemoClassificationContent | None
    provenance: Provenance | None

    @model_validator(mode="after")
    def _check(self) -> Self:
        _check_demo_envelope(self.state, self.value, self.provenance, classification=True)
        return self

    @classmethod
    def from_block(cls, block: AiBlock) -> Self:
        """`repo/ai_blocks.find_ai_block` 判定的分類區塊 → 示範站的形狀（逐欄挑，不整個帶）。

        Raises:
            ValueError: 區塊不是分類。
        """
        block = _checked(block, AiProduct.CLASSIFICATION)
        value = block.value
        assert value is None or isinstance(value, ClassificationValue)
        return cls(
            state=block.state,
            value=None
            if value is None
            else DemoClassificationContent(
                topic=None
                if value.topic is None
                else DemoClassificationField.from_domain(value.topic),
                method=None
                if value.method is None
                else DemoClassificationField.from_domain(value.method),
            ),
            provenance=_demo_provenance(block),
        )


class DemoZhSummaryContent(BaseModel):
    """有效的中文重點：研究問題、方法、理論、發現（成員回報的欄位、內部 ID 不在白名單裡）。"""

    model_config = _WHITELIST

    research_question: str | None
    method: str | None
    theory: str | None
    findings: str | None


class DemoZhSummaryBlock(BaseModel):
    """中文重點區塊（狀態、內容、來歷）。"""

    model_config = _WHITELIST

    state: AiBlockState
    value: DemoZhSummaryContent | None
    provenance: Provenance | None

    @model_validator(mode="after")
    def _check(self) -> Self:
        _check_demo_envelope(self.state, self.value, self.provenance, classification=False)
        return self

    @classmethod
    def from_block(cls, block: AiBlock) -> Self:
        """中文重點區塊 → 示範站的形狀。

        Raises:
            ValueError: 區塊不是中文重點。
        """
        block = _checked(block, AiProduct.ZH_SUMMARY)
        value = block.value
        assert value is None or isinstance(value, ZhSummaryValue)
        return cls(
            state=block.state,
            value=None
            if value is None
            else DemoZhSummaryContent(
                research_question=value.research_question,
                method=value.method,
                theory=value.theory,
                findings=value.findings,
            ),
            provenance=_demo_provenance(block),
        )


class DemoResearchModelContent(BaseModel):
    """有效的研究模型：研究情境、樣本數、限制、未來研究、構面與假設（構面與假設和成員版同一個形狀；
    研究模型本身的內部 ID 不在白名單裡）。"""

    model_config = _WHITELIST

    is_review_or_meta_analysis: StrictBool | None
    country: str | None
    industry: str | None
    research_design: str | None
    unit_of_analysis: str | None
    sample_size: int | None = Field(strict=True)
    limitations: str | None
    future_research: str | None
    constructs: tuple[ConstructItem, ...]
    hypotheses: tuple[HypothesisItem, ...]


class DemoResearchModelBlock(BaseModel):
    """研究模型區塊（狀態、內容、來歷）。"""

    model_config = _WHITELIST

    state: AiBlockState
    value: DemoResearchModelContent | None
    provenance: Provenance | None

    @model_validator(mode="after")
    def _check(self) -> Self:
        _check_demo_envelope(self.state, self.value, self.provenance, classification=False)
        return self

    @classmethod
    def from_block(cls, block: AiBlock) -> Self:
        """研究模型區塊 → 示範站的形狀。

        Raises:
            ValueError: 區塊不是研究模型。
        """
        block = _checked(block, AiProduct.RESEARCH_MODEL)
        value = block.value
        assert value is None or isinstance(value, ResearchModelValue)
        return cls(
            state=block.state,
            value=None
            if value is None
            else DemoResearchModelContent(
                is_review_or_meta_analysis=value.is_review_or_meta_analysis,
                country=value.country,
                industry=value.industry,
                research_design=value.research_design,
                unit_of_analysis=value.unit_of_analysis,
                sample_size=value.sample_size,
                limitations=value.limitations,
                future_research=value.future_research,
                constructs=tuple(ConstructItem.from_domain(item) for item in value.constructs),
                hypotheses=tuple(HypothesisItem.from_domain(item) for item in value.hypotheses),
            ),
            provenance=_demo_provenance(block),
        )


class DemoPaperBiblio(BaseModel):
    """第一層：全部論文（`counted_paper`）都有（ADR-0007 第 4 點）。

    - `biblio`：書目（`DemoBiblio`）。
    - `links`：取得全文的連結（開放取用版本目前一律是 null：成員版也還沒有來源，ADR-0061）。
    - `classification`：分類標籤與 AI 標章的資料；摘要來源不允許公開的論文是 null（AD-20）。
    - `has_abstract`：有沒有目前的摘要；`has_full_content`：示範站有沒有完整內容；
      `demo_eligible`：授權允許示範站轉載完整內容（`demo_eligible_for`：和 view `demo_full_paper`
      同一欄判定，再對排除清單擋一次；只是是或否，不帶授權字串或出版社比對細節，ADR-0007、ADR-0061）。
      有完整內容的一定是 true；true 但沒有完整內容＝授權允許、沒有可公開的摘要。
      `is_new_this_week`：本週新增。
    """

    model_config = _WHITELIST

    biblio: DemoBiblio
    links: FullTextLinks
    classification: DemoClassificationBlock | None
    has_abstract: StrictBool
    has_full_content: StrictBool
    demo_eligible: StrictBool
    is_new_this_week: StrictBool

    @model_validator(mode="after")
    def _check(self) -> Self:
        if self.has_full_content and not self.has_abstract:
            raise ValueError("有完整內容的論文一定有摘要")
        if self.has_full_content and not self.demo_eligible:
            raise ValueError("有完整內容的論文一定是 demo_eligible")
        if self.links.doi_url != self.biblio.doi_url:
            raise ValueError("links.doi_url 要和書目的 doi_url 一樣")
        return self


class DemoPaperFull(BaseModel):
    """第二層：只有示範站有完整內容的論文才有（ADR-0007 第 4 點）。原文摘要、中文重點、研究模型
    （構面與假設），後兩者帶各自的 AI 區塊狀態與來歷。關鍵字的代號與名稱還沒輸出（ADR-0061）。"""

    model_config = _WHITELIST

    paper_id: uuid.UUID
    abstract: PaperAbstract
    zh_summary: DemoZhSummaryBlock
    research_model: DemoResearchModelBlock


class DemoPaper(BaseModel):
    """分片檔裡的一篇：第一層一定有；第二層只有 `has_full_content` 的論文有，其他一律是 null。"""

    model_config = _WHITELIST

    biblio: DemoPaperBiblio
    full: DemoPaperFull | None

    @model_validator(mode="after")
    def _check(self) -> Self:
        if self.biblio.has_full_content != (self.full is not None):
            raise ValueError("只有 has_full_content 的論文有 full，其他一律是 null")
        if self.full is not None and self.full.paper_id != self.biblio.biblio.id:
            raise ValueError("full 的 paper_id 要和書目的 id 一樣")
        return self


class DemoPaperShard(BaseModel):
    """`papers/NNN.json`：第 `shard` 個分片，`papers-index.json` 第 `shard × 200` 列起的論文。"""

    model_config = _WHITELIST

    snapshot: SnapshotRef
    export_id: ExportId
    shard: int = Field(ge=0, lt=_MAX_SHARDS, strict=True)
    papers: tuple[DemoPaper, ...] = Field(min_length=1, max_length=SHARD_SIZE)


_Year = Annotated[int, Field(strict=True)]
_Key = Annotated[str, StringConstraints(min_length=1)]


class DemoPapersIndex(BaseModel):
    """`papers-index.json`：論文清單篩選與每一列要用的欄位，一欄一個陣列（ADR-0007「檔案」）。
    每一欄的第 i 個值是同一篇；列順序和 `titles.json`、分片檔相同（AD-20「列順序是契約」）。

    - `provenances`：分類的 AI 標章資料的對照表；`classification_provenance` 存它的位置（沒有來歷
      是 null）。「是否只根據標題分類」就是來歷的 `input_kind` 是 `title`。
    - `classification_state`：分類區塊的狀態；摘要來源不允許公開的論文是 null（沒有標籤）。
    - `topics`、`methods`：有效分類的代號；沒有值（狀態不是 `ready`、或那一欄沒有值）是 null。
    - `topics_verified`、`methods_verified`：那一欄是不是人工核對過的值；沒有值是 null。
    """

    model_config = _WHITELIST

    snapshot: SnapshotRef
    export_id: ExportId
    provenances: tuple[Provenance, ...]
    id: tuple[uuid.UUID, ...]
    doi: tuple[str | None, ...]
    journal: tuple[_JournalKey | None, ...]
    year: tuple[_Year | None, ...]
    classification_state: tuple[AiBlockState | None, ...]
    classification_provenance: tuple[Annotated[int, Field(ge=0, strict=True)] | None, ...]
    topics: tuple[tuple[_Key, ...] | None, ...]
    methods: tuple[tuple[_Key, ...] | None, ...]
    topics_verified: tuple[StrictBool | None, ...]
    methods_verified: tuple[StrictBool | None, ...]
    has_abstract: tuple[StrictBool, ...]
    has_full_content: tuple[StrictBool, ...]
    is_new_this_week: tuple[StrictBool, ...]

    @model_validator(mode="after")
    def _check(self) -> Self:
        count = len(self.id)
        for name in _INDEX_COLUMNS:
            if len(getattr(self, name)) != count:
                raise ValueError(f"每一欄的長度要一樣（{name}）")
        if len(set(self.id)) != count:
            raise ValueError("論文 ID 不能重複")
        for position in self.classification_provenance:
            if position is not None and position >= len(self.provenances):
                raise ValueError("classification_provenance 超出對照表")
        # `classification_state` 是 null＝標籤不公開（ADR-0061）：同一篇的標籤欄一定也是 null。
        # 計數方塊的重算靠這一點把它排除在主題類的列之外（ADR-0074），所以在這裡擋，
        # 不只信組檔的程式。
        for position, state in enumerate(self.classification_state):
            if state is None and any(
                getattr(self, name)[position] is not None for name in _LABEL_COLUMNS
            ):
                raise ValueError("classification_state 是 null 的論文不能有標籤欄的值")
        return self


_INDEX_COLUMNS: Final = (
    "doi",
    "journal",
    "year",
    "classification_state",
    "classification_provenance",
    "topics",
    "methods",
    "topics_verified",
    "methods_verified",
    "has_abstract",
    "has_full_content",
    "is_new_this_week",
)
# 標籤不公開（`classification_state` 是 null）時一定是 null 的欄。
_LABEL_COLUMNS: Final = (
    "classification_provenance",
    "topics",
    "methods",
    "topics_verified",
    "methods_verified",
)


class DemoTitles(BaseModel):
    """`titles.json`：論文標題與識別碼，列順序和 `papers-index.json` 相同。

    論文清單用標題裡的字篩選；首頁在背景載入，逐列核對識別碼之後才把標題配到星星上。
    """

    model_config = _WHITELIST

    snapshot: SnapshotRef
    export_id: ExportId
    id: tuple[uuid.UUID, ...]
    titles: tuple[Annotated[str, StringConstraints(min_length=1)], ...]

    @model_validator(mode="after")
    def _check(self) -> Self:
        if len(self.id) != len(self.titles):
            raise ValueError("識別碼與標題的篇數要一樣")
        if len(set(self.id)) != len(self.id):
            raise ValueError("論文 ID 不能重複")
        return self


class DemoTaxonomy(BaseModel):
    """`taxonomy.json`：期刊、主題、方法的代號與顯示名稱（和成員版同一個形狀）。"""

    model_config = _WHITELIST

    snapshot: SnapshotRef
    export_id: ExportId
    names: DisplayNames


# 示範站的計數方塊：每一格一定有 total、with_abstract 兩種列（Story 1.10 的定義；ADR-0062），另外
# 可以有主題類的四種列（Story 9.2、ADR-0074：只算分類標籤公開的論文；篇數都大於 0、不超過那一格的
# `total`）。
_DEMO_CUBE_KEYED_DIMS: Final = frozenset(
    {CubeDim.PENDING_CLASSIFICATION, CubeDim.TOPIC, CubeDim.TOPIC_PAIR, CubeDim.METHOD}
)
# 示範站收的種類明確列出來（白名單）：`CubeDim` 以後多一種成員版才有的列，示範站不會自動放行。
_DEMO_CUBE_DIMS: Final = frozenset({CubeDim.TOTAL, CubeDim.WITH_ABSTRACT}) | _DEMO_CUBE_KEYED_DIMS
_DEMO_CUBE_KNOWN_DIM_VALUES: Final = frozenset(dim.value for dim in _DEMO_CUBE_DIMS)
# 一列在一格裡的身分：（種類, key_a, key_b）。
_RowKey = tuple[str, str | None, str | None]


class DemoCube(BaseModel):
    """`cube.json`：計數方塊（Story 3.15、9.2、AD-19、ADR-0062、ADR-0074），和成員版 `CubeResponse`
    同一個形狀，多 `export_id`。只有計數、不給比例；比例由前端的 `web/src/stats/` 算。

    - `rows`：每個有論文的（期刊, 年份）剛好一列 `total`（大於 0）與一列 `with_abstract`（不超過
      `total`）；另外可以有 `pending_classification`、`topic`、`topic_pair`、`method`（只算分類
      標籤公開的論文）。同一格的同一列（種類加 key）不重複；主題類的列篇數大於 0、不超過那一格的
      `total`，而且那一格一定有 `total`；`pending_classification` 加上任一個 `topic` 不超過
      `total`；`topic_pair` 的兩個主題都不是 `unclassified`（`key_a` 排在 `key_b` 前面由 `CubeRow`
      檢查），篇數不超過兩個主題各自的 `topic` 列（兩列都要有）。只收這六種列（`_DEMO_CUBE_DIMS`）。
    - `params`：規則用到的設定值（`TrendParams`）。
    """

    model_config = _WHITELIST

    snapshot: SnapshotRef
    export_id: ExportId
    params: TrendParams
    rows: tuple[CubeRow, ...]

    @model_validator(mode="after")
    def _check(self) -> Self:
        counts: dict[tuple[str, int], dict[_RowKey, int]] = {}
        for row in self.rows:
            cell = counts.setdefault((row.journal, row.year), {})
            key = (row.dim.value, row.key_a, row.key_b)
            if row.dim not in _DEMO_CUBE_DIMS:
                raise ValueError("示範站不收這種列")
            if key in cell:
                raise ValueError("同一個期刊、年份的同一種列不能重複")
            if row.dim in _DEMO_CUBE_KEYED_DIMS and row.n == 0:
                raise ValueError("主題、方法、主題組合、還沒分類的列篇數要大於 0")
            if row.dim is CubeDim.TOPIC_PAIR and UNCLASSIFIED in (row.key_a, row.key_b):
                raise ValueError("主題組合不含 unclassified")
            cell[key] = row.n
        total_key: _RowKey = (CubeDim.TOTAL.value, None, None)
        abstract_key: _RowKey = (CubeDim.WITH_ABSTRACT.value, None, None)
        for cell in counts.values():
            if total_key not in cell or abstract_key not in cell:
                raise ValueError("每個期刊、年份都要有 total 與 with_abstract")
            total = cell[total_key]
            if total == 0:
                raise ValueError("沒有論文的期刊、年份不列")
            if cell[abstract_key] > total:
                raise ValueError("with_abstract 不能比 total 多")
            # 還沒分類的論文沒有任何主題，所以和每一個主題的論文都不重疊（方法不算：有方法、
            # 沒有主題的論文兩邊都算）。
            pending = cell.get((CubeDim.PENDING_CLASSIFICATION.value, None, None), 0)
            for (dim, key_a, key_b), n in cell.items():
                if dim in (total_key[0], abstract_key[0]):
                    continue
                if n > total:
                    raise ValueError(f"{dim} 的篇數不能比 total 多")
                if dim == CubeDim.TOPIC.value and pending + n > total:
                    raise ValueError("還沒分類加上任一個主題的篇數不能比 total 多")
                if dim == CubeDim.TOPIC_PAIR.value:
                    topics = [cell.get((CubeDim.TOPIC.value, key, None)) for key in (key_a, key_b)]
                    if any(topic is None or n > topic for topic in topics):
                        raise ValueError("主題組合的篇數不能比兩個主題各自的篇數多")
        return self


class DemoHomeJournal(BaseModel):
    """首頁星系的一條旋臂＝一本追蹤的期刊：代號、簡稱、全名、第幾條旋臂（從 0 起，就是它在
    `DemoHome.journals` 裡的位置）。"""

    model_config = _WHITELIST

    key: _JournalKey
    short_name: _Text
    name: _Text
    arm_order: int = Field(ge=0, strict=True)


class DemoHome(BaseModel):
    """`home.json`：首頁要的期刊清單與發現卡（ADR-0007「檔案」）。

    - `journals`：設定檔裡**全部**追蹤中的期刊，照旋臂順序；`galaxy.json` 的期刊存這裡的位置。
      畫面上的「N 本期刊」就是清單的長度（還沒有論文的期刊也算）。
    - `discovery`：發現卡。現在固定是 null，這裡也只收 null：它的形狀等真的有卡時再定。
    """

    model_config = _WHITELIST

    snapshot: SnapshotRef
    export_id: ExportId
    journals: tuple[DemoHomeJournal, ...]
    discovery: None

    @model_validator(mode="after")
    def _check(self) -> Self:
        if len({journal.key for journal in self.journals}) != len(self.journals):
            raise ValueError("期刊代號不能重複")
        if any(item.arm_order != position for position, item in enumerate(self.journals)):
            raise ValueError("期刊要照旋臂順序排，arm_order 就是它的位置")
        return self


class DemoGalaxy(BaseModel):
    """`galaxy.json`：首頁星系圖的一篇一點，一欄一個陣列，列順序和 `papers-index.json` 相同。

    `titles.json` 也是同一個順序（首頁規格 §5.2）。只有畫星星要的四欄，**不含標題、摘要、識別碼**。

    - `journal`：這一篇的期刊在 `home.json` 的 `journals` 裡的位置；沒對到追蹤的期刊是 null。
    - `cited_by_count`：累計被引用次數（沒有資料是 null）。平均每年的次數與空心圈由前端算，不存。
    """

    model_config = _WHITELIST

    snapshot: SnapshotRef
    export_id: ExportId
    year: tuple[_Year | None, ...]
    has_abstract: tuple[StrictBool, ...]
    cited_by_count: tuple[Annotated[int, Field(ge=0, strict=True)] | None, ...]
    journal: tuple[Annotated[int, Field(ge=0, strict=True)] | None, ...]

    @model_validator(mode="after")
    def _check(self) -> Self:
        columns = (self.year, self.has_abstract, self.cited_by_count, self.journal)
        if len({len(column) for column in columns}) != 1:
            raise ValueError("每一欄的長度要一樣")
        return self


# manifest 列的資料檔路徑：`<匯出編號>/` 加上認得的檔名，或 `<匯出編號>/papers/NNN.json`（不會有
# `..` 這種路徑段）。
DEMO_FILE_PATH_PATTERN: Final = (
    r"^[1-9][0-9]{0,8}-[1-9][0-9]{0,8}/"
    r"(?:taxonomy\.json|papers-index\.json|titles\.json|cube\.json|home\.json|galaxy\.json"
    r"|papers/[0-9]{3}\.json)$"
)


class DemoFileEntry(BaseModel):
    """manifest 列的一個資料檔：路徑（相對於 `preview/`，只能是認得的資料檔）、SHA-256、
    位元組數。"""

    model_config = _WHITELIST

    path: Annotated[str, StringConstraints(pattern=DEMO_FILE_PATH_PATTERN)]
    sha256: Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{64}$")]
    size: int = Field(ge=0, strict=True)


class DemoSummary(BaseModel):
    """首頁一次請求就拿到的讀數（ADR-0007「檔案」）。年份範圍沒有論文時是 null。"""

    model_config = _WHITELIST

    paper_count: int = Field(ge=0, strict=True)
    with_abstract_count: int = Field(ge=0, strict=True)
    new_this_week_count: int = Field(ge=0, strict=True)
    full_content_count: int = Field(ge=0, strict=True)
    first_year: _Year | None
    last_year: _Year | None


class DemoClientConfig(BaseModel):
    """示範站前端要用的設定值（AD-18、AD-21：前端不另外寫一份）。

    - `timezone`：畫面上的日期換成哪個時區（IANA 名稱）。
    - `paper_list_page_size`：示範站論文清單一頁幾篇（Story 3.14，`DEMO_PAPER_LIST_PAGE_SIZE`）。

    成員版的 `ClientConfig` 不變（示範站沒有文獻庫，不帶它的篇數）。
    """

    model_config = _WHITELIST

    timezone: _Text
    paper_list_page_size: int = Field(ge=1, strict=True)


def build_demo_client_config() -> DemoClientConfig:
    """示範站的設定值：時區和成員版同一個（`domain/snapshot.DATA_TIMEZONE`）；清單一頁
    `DEMO_PAPER_LIST_PAGE_SIZE` 篇。"""
    return DemoClientConfig(
        timezone=DATA_TIMEZONE.key, paper_list_page_size=DEMO_PAPER_LIST_PAGE_SIZE
    )


# 每一種格式版本的 manifest 要列的檔（分片以外）：前兩個是舊格式。
_FORMAT_1_FILES: Final = (TAXONOMY_FILE, PAPERS_INDEX_FILE, TITLES_FILE)
_FORMAT_2_FILES: Final = (*_FORMAT_1_FILES, CUBE_FILE)
_FORMAT_3_FILES: Final = (*_FORMAT_2_FILES, HOME_FILE, GALAXY_FILE)


class DemoManifest(BaseModel):
    """`manifest.json`：現在該讀哪一次匯出（最後才寫，只有它會被覆寫）。列的每個檔都在這次的匯出
    目錄底下（路徑開頭是自己的 `export_id`），不重複，而且是完整的一批：分類表、索引、標題、計數
    方塊、首頁的兩個檔與每一個分片（個數照 `summary.paper_count` 算）都列了。"""

    model_config = _WHITELIST

    snapshot: SnapshotRef
    export_id: ExportId
    exported_at: UtcDateTime
    files: tuple[DemoFileEntry, ...]
    summary: DemoSummary
    client_config: DemoClientConfig

    @model_validator(mode="after")
    def _check(self) -> Self:
        _check_manifest_files(self, _FORMAT_3_FILES)
        return self


class DemoManifestV2(DemoManifest):
    """格式版本 2（Story 13.1 之前）的 `manifest.json`：沒有 `home.json`、`galaxy.json`，其他和
    `DemoManifest` 相同。**只用來讀「現在的 manifest」**（`services/demo_export._read_manifest`）：
    升版後第一次匯出時，舊環境的 manifest 還是舊版寫的，讀得懂才知道它指向哪一次、能不能蓋
    （ADR-0062「升版」）。寫出的 manifest 一律是 `DemoManifest`。"""

    @model_validator(mode="after")
    def _check(self) -> Self:
        _check_manifest_files(self, _FORMAT_2_FILES)
        return self


class DemoManifestV1(DemoManifest):
    """格式版本 1（Story 3.15 之前）的 `manifest.json`：連 `cube.json` 也沒有。用途同
    `DemoManifestV2`。"""

    @model_validator(mode="after")
    def _check(self) -> Self:
        _check_manifest_files(self, _FORMAT_1_FILES)
        return self


def parse_demo_manifest(content: bytes) -> DemoManifest | None:
    """讀懂一份 `manifest.json`：現在的格式，或兩種舊格式（回各自的類別）；都不符合回 None。

    升版後第一次匯出時，現有的 manifest 是舊版寫的；讀得懂才知道它指向哪一次、能不能蓋（ADR-0062
    「升版」）。寫出的一律是現在的格式。"""
    for model in (DemoManifest, DemoManifestV2, DemoManifestV1):
        with contextlib.suppress(ValidationError):
            return model.model_validate_json(content)
    return None


def is_current_format(manifest: DemoManifest) -> bool:
    """是不是現在的格式。舊格式的兩個類別是 `DemoManifest` 的子類別，`isinstance` 分不出來。"""
    return type(manifest) is DemoManifest


def _check_manifest_files(manifest: DemoManifest, names: tuple[str, ...]) -> None:
    """manifest 列的每個檔都在自己這次的匯出目錄底下、不重複，而且是完整的一批（G7）：`names`
    都在，分片從 000 起連號、個數和篇數對得上（每 SHARD_SIZE 篇一個；0 篇沒有分片）。

    Raises:
        ValueError: 任何一項不符合。
    """
    paths = [entry.path for entry in manifest.files]
    if any(not path.startswith(f"{manifest.export_id}/") for path in paths):
        raise ValueError("manifest 列的檔要在自己這次的匯出目錄底下")
    if len(set(paths)) != len(paths):
        raise ValueError("manifest 列的檔不能重複")
    shard_count = -(-manifest.summary.paper_count // SHARD_SIZE)
    expected = {data_file_path(manifest.export_id, name) for name in names} | {
        data_file_path(manifest.export_id, f"{PAPERS_DIR}/{shard_file_name(shard)}")
        for shard in range(min(shard_count, _MAX_SHARDS))
    }
    if set(paths) != expected:
        raise ValueError("manifest 列的檔不齊全，或和篇數對不上")


# 每一種資料檔對應的模型；順序也是 `demo-openapi.json` 的端點順序。
DEMO_FILE_MODELS: Final[tuple[tuple[str, type[BaseModel]], ...]] = (
    (MANIFEST_FILE, DemoManifest),
    (TAXONOMY_FILE, DemoTaxonomy),
    (PAPERS_INDEX_FILE, DemoPapersIndex),
    (TITLES_FILE, DemoTitles),
    (CUBE_FILE, DemoCube),
    (HOME_FILE, DemoHome),
    (GALAXY_FILE, DemoGalaxy),
    (f"{PAPERS_DIR}/{{shard}}.json", DemoPaperShard),
)

_SHARD_PATH = re.compile(rf"^{PAPERS_DIR}/[0-9]{{{_SHARD_DIGITS}}}\.json$")


def model_for_path(path: str) -> type[BaseModel] | None:
    """相對於 `preview/` 的路徑 → 它的白名單模型；不是認得的資料檔回 None。"""
    if path == MANIFEST_FILE:
        return DemoManifest
    export_id, _, name = path.partition("/")
    if not _EXPORT_ID.fullmatch(export_id):
        return None
    if _SHARD_PATH.fullmatch(name):
        return DemoPaperShard
    for file_name, model in DEMO_FILE_MODELS[1:]:
        if name == file_name and "{" not in file_name:
            return model
    return None


# --- demo-openapi.json --------------------------------------------------------------------------

DEMO_OPENAPI_TITLE: Final = "Research Radar 示範站資料檔"
# 資料檔格式的版本：改了任何一個白名單模型的形狀就加一。
# 2：加了 `cube.json`（Story 3.15）。
# （Story 9.2 的 `cube.json` 多了 `pending_classification`、`topic`、`topic_pair`、`method` 四種列：
# 列的形狀（`CubeRow`）與檔案的欄位都沒變，只是列的種類變多，所以不加一；ADR-0074。）
# 3：加了 `home.json`、`galaxy.json`，`titles.json` 多了識別碼（Story 13.1）。
DEMO_FORMAT_VERSION: Final = "3"


def _operation_id(file_name: str) -> str:
    words = re.split(r"[^a-z0-9]+", file_name.removesuffix(".json").replace("{shard}", "shard"))
    return "getDemo" + "".join(word.capitalize() for word in words if word)


class _MemberLikeJsonSchema(GenerateJsonSchema):
    """預設值是 null 的欄位不列 `default`：和 FastAPI 產生的成員版 `openapi.json` 一樣，共用的形狀
    （例如 `CubeRow` 的 `key_a`、`key_b`）兩邊才會完全相同（Story 3.15）。其他預設值照常列。"""

    def default_schema(self, schema: core_schema.WithDefaultSchema) -> JsonSchemaValue:
        if self.get_default_value(schema) is None:
            return self.generate_inner(schema["schema"])
        return super().default_schema(schema)


def build_demo_openapi() -> dict[str, Any]:
    """把示範站的每一種靜態檔描述成一個只能讀取的端點（ADR-0010 第 4 點），格式和成員版的
    `openapi.json` 相同，前端可以用同一個工具產生型別。輸出固定（同一份程式每次一樣）。"""
    _, top = models_json_schema(
        [(model, "serialization") for _, model in DEMO_FILE_MODELS],
        ref_template="#/components/schemas/{model}",
        schema_generator=_MemberLikeJsonSchema,
    )
    schemas = top.get("$defs", {})
    paths: dict[str, Any] = {}
    for file_name, model in DEMO_FILE_MODELS:
        parameters: list[dict[str, Any]] = []
        if file_name == MANIFEST_FILE:
            path = f"/{file_name}"
        else:
            path = f"/{{export_id}}/{file_name}"
            parameters.append(
                {
                    "name": "export_id",
                    "in": "path",
                    "required": True,
                    "schema": {"type": "string", "pattern": EXPORT_ID_PATTERN},
                }
            )
        if "{shard}" in file_name:
            parameters.append(
                {
                    "name": "shard",
                    "in": "path",
                    "required": True,
                    "schema": {"type": "string", "pattern": rf"^[0-9]{{{_SHARD_DIGITS}}}$"},
                }
            )
        operation: dict[str, Any] = {
            "operationId": _operation_id(file_name),
            "summary": (model.__doc__ or "").strip().splitlines()[0],
            "responses": {
                "200": {
                    "description": "Successful Response",
                    "content": {
                        "application/json": {
                            "schema": {"$ref": f"#/components/schemas/{model.__name__}"}
                        }
                    },
                }
            },
        }
        if parameters:
            operation["parameters"] = parameters
        paths[path] = {"get": operation}
    return {
        "openapi": "3.1.0",
        "info": {"title": DEMO_OPENAPI_TITLE, "version": DEMO_FORMAT_VERSION},
        "paths": paths,
        "components": {"schemas": dict(sorted(schemas.items()))},
    }


def render_demo_openapi() -> str:
    """`demo-openapi.json` 的內容：縮排 2、中文不跳脫、結尾換行（和 `openapi.json` 同一個寫法）。"""
    return json.dumps(build_demo_openapi(), ensure_ascii=False, indent=2) + "\n"


# --- 序列化 -------------------------------------------------------------------------------------


def dump_demo_file(model: BaseModel) -> bytes:
    """白名單模型 → 寫進檔案的 UTF-8 JSON（中文不跳脫、不縮排、鍵照模型的欄位順序）。"""
    return model.model_dump_json().encode("utf-8")


def index_columns(
    papers: Sequence[DemoPaperBiblio],
) -> tuple[tuple[Provenance, ...], dict[str, tuple[Any, ...]]]:
    """全部論文的第一層 → `papers-index.json` 的來歷對照表與各欄（列順序照 `papers`）。"""
    provenances: list[Provenance] = []
    position: dict[Provenance, int] = {}
    columns: dict[str, list[Any]] = {name: [] for name in ("id", *_INDEX_COLUMNS)}
    for paper in papers:
        block = paper.classification
        value = None if block is None else block.value
        provenance = None if block is None else block.provenance
        slot: int | None = None
        if provenance is not None:
            if provenance not in position:
                position[provenance] = len(provenances)
                provenances.append(provenance)
            slot = position[provenance]
        topic = None if value is None else value.topic
        method = None if value is None else value.method
        columns["id"].append(paper.biblio.id)
        columns["doi"].append(paper.biblio.doi)
        columns["journal"].append(paper.biblio.journal)
        columns["year"].append(paper.biblio.publication_year)
        columns["classification_state"].append(None if block is None else block.state)
        columns["classification_provenance"].append(slot)
        columns["topics"].append(None if topic is None else topic.keys)
        columns["methods"].append(None if method is None else method.keys)
        columns["topics_verified"].append(None if topic is None else topic.human_verified)
        columns["methods_verified"].append(None if method is None else method.human_verified)
        columns["has_abstract"].append(paper.has_abstract)
        columns["has_full_content"].append(paper.has_full_content)
        columns["is_new_this_week"].append(paper.is_new_this_week)
    return tuple(provenances), {name: tuple(values) for name, values in columns.items()}


# --- 自我檢查 -----------------------------------------------------------------------------------


@dataclass(frozen=True)
class ForbiddenText:
    """自我檢查要找的字串。`label` 印在失敗原因裡（不印字串本身：成員 email 不該進日誌）。"""

    label: str
    text: str


def fold_text(text: str) -> str:
    """比對用的寫法：Unicode NFKC 正規化（全形與半形、組合字元與合成字元統一）後 casefold，再做
    一次 NFKC（casefold 之後可能又出現可以合成的組合，Unicode 的 NFKC_Casefold 做法）。"""
    return unicodedata.normalize("NFKC", unicodedata.normalize("NFKC", text).casefold())


def _searchable_text(content: bytes) -> str:
    """檔案的原始文字，加上 JSON 解開後的每一個字串（鍵與值；跳脫過的寫法在這裡已經還原），每一段
    再多一份百分比編碼還原後的寫法（`%40` → `@`）；全部經 `fold_text`。"""
    raw = content.decode("utf-8", errors="replace")
    parts = [raw]
    with contextlib.suppress(ValueError):  # 不是合法的 JSON：只找原始文字（模型那一項會報）
        parts.extend(json_strings(json.loads(content)))
    parts.extend([unquote(part) for part in parts])
    return "\n".join(fold_text(part) for part in parts)


def json_strings(value: object) -> Iterable[str]:
    """JSON 解開後的每一個字串：物件的鍵與值、陣列的每一項，一層一層往下。"""
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for key, item in value.items():
            yield str(key)
            yield from json_strings(item)
    elif isinstance(value, list):
        for item in value:
            yield from json_strings(item)


def _model_field_names(models: Iterable[type[BaseModel]]) -> frozenset[str]:
    """這些模型（含巢狀的模型）的全部欄位名稱：失敗原因的位置只印這些已知的名稱。"""
    names: set[str] = set()
    seen: set[type[BaseModel]] = set()
    pending = list(models)
    while pending:
        model = pending.pop()
        if model in seen:
            continue
        seen.add(model)
        for name, info in model.model_fields.items():
            names.add(name)
            pending.extend(_nested_models(info.annotation))
    return frozenset(names)


def _nested_models(annotation: object) -> list[type[BaseModel]]:
    if isinstance(annotation, type) and issubclass(annotation, BaseModel):
        return [annotation]
    return [model for arg in get_args(annotation) for model in _nested_models(arg)]


def _safe_location(location: Sequence[object], known: frozenset[str]) -> str:
    """驗證錯誤的位置：陣列位置與已知的欄位名稱照印，其他（多出來的鍵名等）一律印成 `?`，免得被擋下
    的字串跟著鍵名進日誌（F12）。"""
    parts = [
        str(part) if isinstance(part, int) or (isinstance(part, str) and part in known) else "?"
        for part in location
    ]
    return ".".join(parts) or "?"


def _safe_error_type(value: object) -> str:
    text = str(value)
    return text if re.fullmatch(r"[a-z_]{1,64}", text) else "?"


def check_demo_files(
    files: Mapping[str, bytes],
    *,
    full_paper_ids: Iterable[uuid.UUID],
    forbidden: Sequence[ForbiddenText],
    eligible_paper_ids: Iterable[uuid.UUID],
    excluded_paper_ids: Iterable[uuid.UUID] = (),
    journal_keys: Iterable[str] = (),
) -> list[str]:
    """寫 `manifest.json` 之前的自我檢查（ADR-0007「寫出之前的自我檢查」第 1、2、3 項，第 4 項
    的計數方塊與讀數，第 5、6 項的分片、索引與首頁部分）。

    回傳失敗原因（空的＝全部通過）；原因只寫檔名、已知的欄位名稱與陣列位置、錯誤代碼、解析得出的
    論文 ID，不印檔案內容、多出來的鍵名或看不懂的 ID（檔名由匯出程式自己組，照印）。

    1. 每個檔都是認得的資料檔，而且通過它的白名單模型（多一個欄位就失敗）。
    2. 不在 `full_paper_ids`（view `demo_full_paper`）的論文沒有完整內容：分片檔裡它的 `full` 是
       null、`has_full_content` 是假；`papers-index.json` 的 `has_full_content` 也是假。`full` 的
       `paper_id` 也要是這一篇自己的 ID。這一項直接看 JSON，不經過模型（模型壞掉時照樣檢查得到）。
    3. 每個檔的文字裡都找不到 `forbidden` 的任何一個（Unicode NFKC 正規化、不分大小寫；原始文字、
       JSON 解開後的每個字串、百分比編碼還原後的寫法都找）。
    6. `excluded_paper_ids`（出版社或期刊在「示範站不放完整內容」清單裡的論文，直接用出版社欄位查）
       沒有完整內容，就算它在 `full_paper_ids` 裡。
    7. 分片檔裡 `demo_eligible` 是 true 的論文一定在 `eligible_paper_ids`（`demo_eligible_paper_ids`
       另外算的），而且不在 `excluded_paper_ids`；不是布林也算失敗。直接看 JSON，不經過模型。
    4. （計數方塊的部分，Story 3.15）`cube.json` 的每一格用 `papers-index.json` 重算：每個（期刊,
       年份）的 `total` 等於索引裡那一格的篇數、`with_abstract` 等於其中 `has_abstract` 為真的篇數，
       索引有的格子 `cube.json` 都有、反過來也是（`cube.json` 多一格也失敗，就算那格是 0 篇）；
       每一格剛好一列 `total`、一列 `with_abstract`，重複的列、不認得種類的列、不是整數（含布林）或
       負的篇數都失敗；兩個檔的快照編號與匯出編號相同。直接看 JSON，不經過模型（`_cube_problems`）。
       主題類的四種列（Story 9.2、ADR-0074）也逐列重算：只看索引裡分類標籤公開的論文
       （`classification_state` 不是 null；是 null 的＝標籤不公開，不算主題也不算還沒分類）——
       `topic`、`method` 是 `topics`／`methods` 有那個 key 的篇數，`topic_pair` 是同時有兩個主題
       （都不是 `unclassified`）的篇數，`pending_classification` 是 `topics` 是 null 或空的篇數；
       0 篇的不列。只有一邊有的列也算不同。
       失敗原因裡的期刊只印 `journal_keys`（設定檔的期刊代號）裡有的，其他的只印第幾格，不回顯檔裡
       的值。
    8. `manifest.json` 列的檔和實際要寫的檔（`manifest.json` 以外）剛好是同一批：列了卻沒有、認得的
       資料檔有了卻沒列都失敗（manifest 的模型只檢查它列得齊不齊，不知道實際有哪些檔）。
    9. `manifest.json` 的 `summary` 的 `paper_count`、`with_abstract_count`、`full_content_count`、
       `new_this_week_count` 用同一次匯出的 `papers-index.json` 重算（ADR-0007 第 4 項「可點的
       讀數」；首頁的三個讀數都在裡面），讀數要是 JSON 的整數（`60.0`、布林都失敗）。8、9 直接看
       JSON，不經過模型（`_manifest_problems`）；沒有 `manifest.json` 也失敗。
    10. `titles.json` 的識別碼逐列等於 `papers-index.json` 的（首頁靠它把標題配到星星上）。
    11. `galaxy.json` 逐列核對：`year`、`has_abstract` 等於 `papers-index.json` 的；`journal` 的位置
       在 `home.json` 的期刊清單裡，換回代號等於索引的（沒對到追蹤的期刊兩邊都是 null）；
       `cited_by_count` 等於分片檔書目的。
    12. `home.json`（ADR-0007 第 5、6 項的首頁部分）：裡面**所有長得像識別碼（UUID）的字串**，不看
       放在哪個欄位，都要是 `full_paper_ids` 的論文，而且不在 `excluded_paper_ids`。
    10～12 也核對那三個檔的快照與匯出編號和索引相同；直接看 JSON，不經過模型。

    「不公開的文字有沒有出現在別的地方」（第 13 項）要另外讀資料庫，由 `domain/demo_text_check.py`
    檢查；標題是不是那一篇的（第 14 項）由 `check_demo_titles` 檢查。匯出時三個都要跑。
    """
    allowed = frozenset(full_paper_ids)
    eligible = frozenset(eligible_paper_ids)
    excluded = frozenset(excluded_paper_ids)
    known = _model_field_names(model for _, model in DEMO_FILE_MODELS)
    needles = [(item.label, fold_text(item.text)) for item in forbidden if item.text]
    problems: list[str] = []
    for path in sorted(files):
        content = files[path]
        model = model_for_path(path)
        if model is None:
            problems.append(f"{path}：不是認得的資料檔")
        else:
            try:
                model.model_validate_json(content)
            except ValidationError as exc:
                errors = exc.errors(include_input=False, include_url=False, include_context=False)
                first = errors[0] if errors else None
                where = "?" if first is None else _safe_location(first["loc"], known)
                kind = "?" if first is None else _safe_error_type(first["type"])
                problems.append(
                    f"{path}：不符合白名單模型 {model.__name__}"
                    f"（{len(errors)} 個錯誤，第一個在 {where}：{kind}）"
                )
        problems.extend(_full_content_problems(path, content, allowed, excluded))
        problems.extend(_eligible_problems(path, content, eligible, excluded))
        text = _searchable_text(content)
        problems.extend(f"{path}：出現{label}" for label, needle in needles if needle in text)
    problems.extend(_cube_problems(files, frozenset(journal_keys)))
    problems.extend(_manifest_problems(files))
    problems.extend(_titles_problems(files))
    problems.extend(_galaxy_problems(files))
    problems.extend(_home_problems(files, allowed, excluded))
    return problems


# 重算時一格的鍵：（期刊代號, 年份）。
_Cell = tuple[str, int]


def _cube_problems(files: Mapping[str, bytes], journal_keys: frozenset[str]) -> list[str]:
    """第 4 項的計數方塊部分：`cube.json` 的每一格用同一次匯出的 `papers-index.json` 重算。

    失敗原因只寫檔名、年份、篇數，期刊只印 `journal_keys` 裡有的代號（其他的寫「第幾格」，不回顯
    檔裡的值：自我檢查也會處理欄位壞掉的檔，ADR-0061 的日誌限制）；兩個檔之一不是合法 JSON 或形狀
    不對時只報一句（白名單模型那一項另外會報細節）。沒有 `cube.json` 時這裡不檢查（manifest 列了卻
    沒有這個檔由 `_manifest_problems` 擋）。
    """
    cube_paths = [path for path in sorted(files) if model_for_path(path) is DemoCube]
    index_paths = [path for path in sorted(files) if model_for_path(path) is DemoPapersIndex]
    problems: list[str] = []
    for cube_path in cube_paths:
        export_id = cube_path.partition("/")[0]
        index_path = data_file_path(export_id, PAPERS_INDEX_FILE)
        if index_path not in index_paths:
            problems.append(f"{cube_path}：同一次匯出沒有 {PAPERS_INDEX_FILE}，無法重算計數")
            continue
        cube = _json_object(files[cube_path])
        index = _json_object(files[index_path])
        if cube is None or index is None:
            problems.append(f"{cube_path}：無法和 {PAPERS_INDEX_FILE} 對照重算（不是合法的 JSON）")
            continue
        for key in ("snapshot", "export_id"):
            if cube.get(key) != index.get(key):
                problems.append(f"{cube_path}：{key} 和 {PAPERS_INDEX_FILE} 不同")
        expected = _index_cells(index)
        parsed = _cube_cells(cube)
        if expected is None or isinstance(parsed, str):
            reason = "欄位的形狀不對" if expected is None else parsed
            problems.append(f"{cube_path}：無法和 {PAPERS_INDEX_FILE} 對照重算（{reason}）")
            continue
        expected_cells, expected_keyed = expected
        found, found_keyed = parsed
        # 雙向核對：只有一邊有的格子也算不同（就算那格是 0 篇），不拿 0 補缺的那一邊。
        for position, cell in enumerate(sorted(set(expected_cells) | set(found)), start=1):
            want = expected_cells.get(cell)
            got = found.get(cell)
            if want == got:
                continue
            journal, year = cell
            where = journal if journal in journal_keys else f"第 {position} 格（期刊不在設定檔）"
            want_total, want_abstract = want or (0, 0)
            got_total, got_abstract = got or (0, 0)
            if got is None:
                detail = f"cube.json 沒有這一格，{PAPERS_INDEX_FILE} 有 {want_total} 篇"
            elif want is None:
                detail = f"{PAPERS_INDEX_FILE} 沒有這一格，cube.json 列了 total {got_total}"
            else:
                detail = (
                    f"total {got_total}／{want_total}，"
                    f"with_abstract {got_abstract}／{want_abstract}"
                )
            problems.append(
                f"{cube_path}：{where} {year} 的計數和 {PAPERS_INDEX_FILE} 重算的不同（{detail}）"
            )
        problems.extend(
            _keyed_problems(cube_path, expected_keyed, found_keyed, journal_keys=journal_keys)
        )
        index_ids = index.get("id")
        total = sum(count for count, _ in found.values())
        if isinstance(index_ids, list) and total != len(index_ids):
            problems.append(
                f"{cube_path}：total 的合計（{total}）和 {PAPERS_INDEX_FILE} 的篇數"
                f"（{len(index_ids)}）不同"
            )
    return problems


# manifest 的 summary 用索引重算的讀數：（summary 的欄位, 索引的欄）。`paper_count` 是 `id` 的個數，
# 不在這裡。
_SUMMARY_FROM_INDEX: Final = (
    ("with_abstract_count", "has_abstract"),
    ("full_content_count", "has_full_content"),
    ("new_this_week_count", "is_new_this_week"),
)


def _manifest_problems(files: Mapping[str, bytes]) -> list[str]:
    """第 8、9 項：manifest 列的檔和實際的檔是同一批；summary 的四個讀數用索引重算。

    失敗原因只寫程式自己組的檔名、summary 的欄位名稱與整數；manifest 裡看不懂的路徑或值不回顯
    （寫「第幾個」或「?」）。沒有 `manifest.json` 就失敗（沒有它就核對不了「實際有卻沒列」）；
    manifest 不是合法 JSON 或形狀不對時只報一句（白名單模型那一項另外會報細節）。
    """
    if MANIFEST_FILE not in files:
        return [f"{MANIFEST_FILE}：沒有這個檔，無法核對列的檔與讀數"]
    manifest = _json_object(files[MANIFEST_FILE])
    entries = None if manifest is None else manifest.get("files")
    if manifest is None or not isinstance(entries, list):
        return [f"{MANIFEST_FILE}：無法核對列的檔與讀數（不是合法的 JSON 或形狀不對）"]
    problems: list[str] = []
    listed: set[str] = set()
    for position, entry in enumerate(entries, start=1):
        path = entry.get("path") if isinstance(entry, dict) else None
        if not isinstance(path, str):
            problems.append(f"{MANIFEST_FILE}：列的第 {position} 個檔沒有路徑")
            continue
        listed.add(path)
        if path not in files:
            shown = path if re.fullmatch(DEMO_FILE_PATH_PATTERN, path) else f"第 {position} 個檔"
            problems.append(f"{MANIFEST_FILE}：列了 {shown}，實際沒有這個檔")
    for path in sorted(set(files) - listed - {MANIFEST_FILE}):
        # 不認得的檔第 1 項已經報了（「不是認得的資料檔」），這裡只報認得卻沒列的。
        if model_for_path(path) is not None:
            problems.append(f"{path}：manifest.json 沒有列")
    problems.extend(_summary_problems(manifest, files))
    return problems


def _summary_problems(manifest: Mapping[str, Any], files: Mapping[str, bytes]) -> list[str]:
    export_id = manifest.get("export_id")
    summary = manifest.get("summary")
    if not (isinstance(export_id, str) and _EXPORT_ID.fullmatch(export_id)):
        return [f"{MANIFEST_FILE}：export_id 不對，無法用 {PAPERS_INDEX_FILE} 重算讀數"]
    index_path = data_file_path(export_id, PAPERS_INDEX_FILE)
    index = _json_object(files[index_path]) if index_path in files else None
    if index is None or not isinstance(summary, dict):
        return [f"{MANIFEST_FILE}：無法用 {PAPERS_INDEX_FILE} 重算 summary 的讀數"]
    ids = index.get("id")
    expected: dict[str, int | None] = {"paper_count": len(ids) if isinstance(ids, list) else None}
    for field_name, column in _SUMMARY_FROM_INDEX:
        values = index.get(column)
        # 欄要是長度和 `id` 一樣、全部是布林的陣列；有一個不是布林就算形狀不對（不默默當成沒有）。
        well_formed = (
            isinstance(values, list)
            and isinstance(ids, list)
            and len(values) == len(ids)
            and all(isinstance(value, bool) for value in values)
        )
        expected[field_name] = (
            sum(1 for value in values if value is True)
            if well_formed and isinstance(values, list)
            else None
        )
    problems: list[str] = []
    for field_name, want in expected.items():
        got = summary.get(field_name)
        if want is None:
            problems.append(
                f"{MANIFEST_FILE}：{PAPERS_INDEX_FILE} 的形狀不對，無法重算 {field_name}"
            )
        elif type(got) is not int or got != want:
            # 只收 JSON 的整數：`60.0` 和 60 相等、布林是 int 的子類別，都要擋。
            shown = got if type(got) is int else "?"
            problems.append(
                f"{MANIFEST_FILE}：summary.{field_name}（{shown}）和 {PAPERS_INDEX_FILE} 重算的"
                f"（{want}）不同"
            )
    return problems


# --- 首頁的檔與標題檔逐列核對（第 10～12 項，Story 13.1）--------------------------------------


def _with_index(
    files: Mapping[str, bytes], model: type[BaseModel]
) -> Iterable[tuple[str, dict[str, Any], dict[str, Any], list[str]]]:
    """每一個 `model` 的檔，連同同一次匯出的 `papers-index.json`：（路徑, 檔的內容, 索引的內容,
    到這裡為止的失敗原因）。缺索引或不是合法的 JSON 時內容是空的、原因只有一句，不能再往下核對。"""
    for path in sorted(files):
        if model_for_path(path) is not model:
            continue
        index_path = data_file_path(path.partition("/")[0], PAPERS_INDEX_FILE)
        data = _json_object(files[path])
        index = _json_object(files[index_path]) if index_path in files else None
        if data is None or index is None:
            reason = f"{path}：無法和 {PAPERS_INDEX_FILE} 對照（沒有索引或不是合法的 JSON）"
            yield path, {}, {}, [reason]
            continue
        yield (
            path,
            data,
            index,
            [
                f"{path}：{key} 和 {PAPERS_INDEX_FILE} 不同"
                for key in ("snapshot", "export_id")
                if data.get(key) != index.get(key)
            ],
        )


def _columns(data: Mapping[str, Any], names: Sequence[str]) -> list[list[Any]] | None:
    """`data` 的這幾欄；有一欄不是陣列、或長度不一樣時回 None。"""
    columns = [data.get(name) for name in names]
    lists = [column for column in columns if isinstance(column, list)]
    if len(lists) != len(columns) or len({len(column) for column in lists}) > 1:
        return None
    return lists


def _same(left: object, right: object) -> bool:
    """型別與值都一樣：`True` 和 1、`2024.0` 和 2024 不算一樣。"""
    return type(left) is type(right) and left == right


def _row_problem(path: str, what: str, bad: Sequence[int], ids: Sequence[object]) -> list[str]:
    """`bad`（哪幾列不對）合成一句：整欄位移時會有上萬列，只印幾列與第一列是哪一篇。"""
    if not bad:
        return []
    who = paper_label(_as_uuid(ids[bad[0]]), bad[0])
    return [f"{path}：{what}（{len(bad)} 列，第一個是{who}）"]


def _titles_problems(files: Mapping[str, bytes]) -> list[str]:
    """第 10 項：`titles.json` 的識別碼逐列等於索引。原因不印標題。"""
    problems: list[str] = []
    for path, data, index, found in _with_index(files, DemoTitles):
        problems.extend(found)
        if not data:
            continue
        columns = _columns(data, ("id", "titles"))
        ids = index.get("id")
        if columns is None or not isinstance(ids, list) or len(columns[0]) != len(ids):
            problems.append(f"{path}：列數和 {PAPERS_INDEX_FILE} 不同，或欄位的形狀不對")
            continue
        bad = [i for i, value in enumerate(columns[0]) if not _same(value, ids[i])]
        problems.extend(_row_problem(path, f"識別碼和 {PAPERS_INDEX_FILE} 不同", bad, ids))
    return problems


def check_demo_titles(files: Mapping[str, bytes]) -> list[str]:
    """自我檢查第 14 項：`titles.json` 的標題逐列等於分片檔書目裡同一篇的。識別碼都對（第 10 項）、
    只有標題那一欄錯開時，訪客會看到別篇的標題，標題搜尋也會找到別篇。

    回傳失敗原因（空的＝通過），只寫幾列與第一列是哪一篇，不印標題。檔壞掉或列數不對時不重複報，
    `check_demo_files` 已經報了。
    """
    problems: list[str] = []
    for path, data, index, _ in _with_index(files, DemoTitles):
        titles, ids = data.get("titles"), index.get("id")
        if not isinstance(titles, list) or not isinstance(ids, list) or len(titles) != len(ids):
            continue
        shown = _shard_column(files, path.partition("/")[0], "title")
        bad = _unlike_shards(titles, ids, shown)
        problems.extend(_row_problem(path, "標題和分片檔的書目不同", bad, ids))
    return problems


def _shard_column(files: Mapping[str, bytes], export_id: str, name: str) -> dict[uuid.UUID, object]:
    """同一次匯出的分片檔書目的一個欄位：論文 ID → 值（一次只解開一個分片）。"""
    values: dict[uuid.UUID, object] = {}
    for path in sorted(files):
        if model_for_path(path) is not DemoPaperShard or path.partition("/")[0] != export_id:
            continue
        shard = _json_object(files[path])
        papers = None if shard is None else shard.get("papers")
        for item in papers if isinstance(papers, list) else []:
            paper_id = paper_id_of(item)
            if paper_id is not None:
                values[paper_id] = item["biblio"]["biblio"].get(name)
    return values


def _unlike_shards(
    column: Sequence[object], ids: Sequence[object], shown: Mapping[uuid.UUID, object]
) -> list[int]:
    """`column` 裡和分片檔書目（`shown`）同一篇的值不同的是哪幾列；分片檔裡沒有那一篇也算。"""
    bad: list[int] = []
    for i, value in enumerate(column):
        paper_id = _as_uuid(ids[i])
        if paper_id is None or paper_id not in shown or not _same(value, shown[paper_id]):
            bad.append(i)
    return bad


def _home_journal_keys(files: Mapping[str, bytes], export_id: str) -> list[object] | None:
    """同一次匯出的 `home.json` 的期刊代號（照清單的位置）；沒有這個檔或形狀不對時回 None。"""
    path = data_file_path(export_id, HOME_FILE)
    home = _json_object(files[path]) if path in files else None
    journals = None if home is None else home.get("journals")
    if not isinstance(journals, list) or not all(isinstance(item, dict) for item in journals):
        return None
    return [item.get("key") for item in journals]


def _galaxy_problems(files: Mapping[str, bytes]) -> list[str]:
    """第 11 項：`galaxy.json` 逐列核對索引、`home.json` 的期刊清單與分片檔的書目。"""
    problems: list[str] = []
    for path, data, index, found in _with_index(files, DemoGalaxy):
        problems.extend(found)
        if not data:
            continue
        columns = _columns(data, ("year", "has_abstract", "cited_by_count", "journal"))
        expected = _columns(index, ("year", "has_abstract", "journal", "id"))
        if columns is None or expected is None or len(columns[0]) != len(expected[0]):
            problems.append(f"{path}：列數和 {PAPERS_INDEX_FILE} 不同，或欄位的形狀不對")
            continue
        years, abstracts, cited, positions = columns
        index_years, index_abstracts, index_journals, ids = expected
        for name, got, want in (
            ("year", years, index_years),
            ("has_abstract", abstracts, index_abstracts),
        ):
            bad = [i for i, value in enumerate(got) if not _same(value, want[i])]
            problems.extend(_row_problem(path, f"{name} 和 {PAPERS_INDEX_FILE} 不同", bad, ids))
        export_id = path.partition("/")[0]
        journal_keys = _home_journal_keys(files, export_id)
        if journal_keys is None:
            problems.append(f"{path}：讀不到 {HOME_FILE} 的期刊清單，無法核對期刊")
        else:
            outside: list[int] = []
            different: list[int] = []
            for i, position in enumerate(positions):
                if position is None:
                    key: object = None
                elif type(position) is int and 0 <= position < len(journal_keys):
                    key = journal_keys[position]
                else:
                    outside.append(i)
                    continue
                if not _same(key, index_journals[i]):
                    different.append(i)
            problems.extend(
                _row_problem(path, f"期刊的位置不在 {HOME_FILE} 的期刊清單裡", outside, ids)
            )
            problems.extend(
                _row_problem(path, f"期刊換回代號和 {PAPERS_INDEX_FILE} 不同", different, ids)
            )
        bad = _unlike_shards(cited, ids, _shard_column(files, export_id, "cited_by_count"))
        problems.extend(_row_problem(path, "被引用次數和分片檔的書目不同", bad, ids))
    return problems


# 長得像識別碼的字串：有沒有連字號、前後接著什麼都算（寧可多抓；`home.json` 裡沒有別種長串的
# 十六進位字）。比對之前已經轉小寫。
_UUID_LIKE = re.compile(r"[0-9a-f]{8}-?[0-9a-f]{4}-?[0-9a-f]{4}-?[0-9a-f]{4}-?[0-9a-f]{12}")


def _home_problems(
    files: Mapping[str, bytes], allowed: frozenset[uuid.UUID], excluded: frozenset[uuid.UUID]
) -> list[str]:
    """第 12 項：`home.json` 裡提到的每一篇論文都要在示範站有完整內容，而且不是排除清單裡的出版社或
    期刊的（ADR-0007 第 5、6 項的首頁部分）。"""
    problems: list[str] = []
    for path, _, _, found in _with_index(files, DemoHome):
        problems.extend(found)
        mentioned = {uuid.UUID(text) for text in _UUID_LIKE.findall(_searchable_text(files[path]))}
        for paper_id in sorted(mentioned):
            if paper_id in allowed and paper_id not in excluded:
                continue
            reason = _reason(paper_id, excluded, paper_label(paper_id, 0))
            problems.append(f"{path}：{reason}出現在首頁的資料裡")
    return problems


def _json_object(content: bytes) -> dict[str, Any] | None:
    try:
        data = json.loads(content)
    except ValueError:
        return None
    return data if isinstance(data, dict) else None


# 主題類的一列：（（期刊代號, 年份）, （種類, key_a, key_b））→ 篇數。
_KeyedCounts = dict[tuple[_Cell, _RowKey], int]


def _keyed_problems(
    cube_path: str,
    expected: _KeyedCounts,
    found: _KeyedCounts,
    *,
    journal_keys: frozenset[str],
) -> list[str]:
    """主題類四種列的逐列核對（雙向：只有一邊有的列也算不同）。原因裡只印種類（認得的那六種之一）、
    年份、篇數與設定檔的期刊代號；key 是檔裡的值，不印（ADR-0061 的日誌限制）。"""
    problems: list[str] = []
    ordered = sorted(
        set(expected) | set(found),
        key=lambda item: (item[0], item[1][0], item[1][1] or "", item[1][2] or ""),
    )
    for position, item in enumerate(ordered, start=1):
        want = expected.get(item)
        got = found.get(item)
        if want == got:
            continue
        (journal, year), (dim, _, _) = item
        where = journal if journal in journal_keys else f"第 {position} 列（期刊不在設定檔）"
        if got is None:
            detail = f"cube.json 沒有這一列，{PAPERS_INDEX_FILE} 有 {want} 篇"
        elif want is None:
            detail = f"{PAPERS_INDEX_FILE} 沒有這一列，cube.json 列了 {got} 篇"
        else:
            detail = f"{got}／{want}"
        problems.append(
            f"{cube_path}：{where} {year} 的 {dim} 列和 {PAPERS_INDEX_FILE} 重算的不同（{detail}）"
        )
    return problems


def _key_list(value: object) -> frozenset[str] | None:
    """索引的 `topics`／`methods` 一格：null 或空陣列是沒有 key；不是字串的陣列回 None
    （形狀不對）。"""
    if value is None:
        return frozenset()
    if not isinstance(value, list) or not all(isinstance(key, str) for key in value):
        return None
    return frozenset(value)


def _index_cells(
    index: Mapping[str, Any],
) -> tuple[dict[_Cell, tuple[int, int]], _KeyedCounts] | None:
    """索引的（期刊, 年份）→（篇數, 有摘要的篇數），以及主題類四種列的篇數；沒有期刊或年份（null）的
    論文不算進任何一格。

    主題類只算分類標籤公開的論文（`classification_state` 不是 null，ADR-0074）：`topics` 的每個
    key 一列 `topic`、每兩個不是 `unclassified` 的主題一列 `topic_pair`（字母順序在前的放
    `key_a`）、`methods` 的每個 key 一列 `method`；`topics` 是 null 或空的算
    `pending_classification`。

    期刊不是字串也不是 null、年份不是整數（布林不算）也不是 null、`has_abstract` 不是布林、
    `classification_state` 不是字串也不是 null、`topics`／`methods` 不是 null 也不是字串陣列時，
    整份算形狀不對（回傳 None），不默默略過。
    """
    journals, years, abstracts = index.get("journal"), index.get("year"), index.get("has_abstract")
    states, topics, methods = (
        index.get("classification_state"),
        index.get("topics"),
        index.get("methods"),
    )
    if not (
        isinstance(journals, list)
        and isinstance(years, list)
        and isinstance(abstracts, list)
        and isinstance(states, list)
        and isinstance(topics, list)
        and isinstance(methods, list)
    ):
        return None
    if len({len(column) for column in (journals, years, abstracts, states, topics, methods)}) != 1:
        return None
    cells: dict[_Cell, tuple[int, int]] = {}
    keyed: _KeyedCounts = {}
    for journal, year, has_abstract, state, paper_topics, paper_methods in zip(
        journals, years, abstracts, states, topics, methods, strict=True
    ):
        if not isinstance(has_abstract, bool):
            return None
        if journal is not None and not isinstance(journal, str):
            return None
        if year is not None and type(year) is not int:
            return None
        if state is not None and not isinstance(state, str):
            return None
        topic_keys, method_keys = _key_list(paper_topics), _key_list(paper_methods)
        if topic_keys is None or method_keys is None:
            return None
        if journal is None or year is None:
            continue
        cell = (journal, year)
        total, with_abstract = cells.get(cell, (0, 0))
        cells[cell] = (total + 1, with_abstract + (1 if has_abstract is True else 0))
        if state is None:
            continue  # 分類標籤不公開：不算主題、也不算還沒分類
        rows: list[_RowKey] = [(CubeDim.TOPIC.value, key, None) for key in topic_keys]
        rows += [(CubeDim.METHOD.value, key, None) for key in method_keys]
        paired = sorted(key for key in topic_keys if key != UNCLASSIFIED)
        rows += [
            (CubeDim.TOPIC_PAIR.value, key_a, key_b)
            for position, key_a in enumerate(paired)
            for key_b in paired[position + 1 :]
        ]
        if not topic_keys:
            rows.append((CubeDim.PENDING_CLASSIFICATION.value, None, None))
        for row in rows:
            keyed[(cell, row)] = keyed.get((cell, row), 0) + 1
    return cells, keyed


# 每一種列的 key：不帶 key 的三種、只有 key_a 的兩種、兩個都有的一種（同 `CubeRow`）。
_NO_KEY_DIM_VALUES: Final = frozenset(
    {CubeDim.TOTAL.value, CubeDim.WITH_ABSTRACT.value, CubeDim.PENDING_CLASSIFICATION.value}
)
_KEY_A_DIM_VALUES: Final = frozenset({CubeDim.TOPIC.value, CubeDim.METHOD.value})


def _row_keys_ok(dim: str, key_a: object, key_b: object) -> bool:
    if dim in _NO_KEY_DIM_VALUES:
        return key_a is None and key_b is None
    if dim in _KEY_A_DIM_VALUES:
        return isinstance(key_a, str) and key_a != "" and key_b is None
    if dim == CubeDim.TOPIC_PAIR.value:
        return isinstance(key_a, str) and isinstance(key_b, str) and "" < key_a < key_b
    return False


def _cube_cells(
    cube: Mapping[str, Any],
) -> tuple[dict[_Cell, tuple[int, int]], _KeyedCounts] | str:
    """`cube.json` 的（期刊, 年份）→（`total`, `with_abstract`），以及主題類四種列的篇數；形狀不對時
    回傳原因（不含檔裡的值）。

    和 `DemoCube` 的規則各自檢查一次（這裡不經過模型）：每一格剛好一列 `total`、一列
    `with_abstract`；認不得的種類、key 的形狀和種類對不上（`topic_pair` 要 `key_a` 排在 `key_b`
    前面）、重複的列（同一格、同一種、同樣的 key）、缺 `total` 或 `with_abstract`（只有主題類的列也
    算）、年份或篇數不是整數（布林不算）、篇數是負的，都算形狀不對。
    """
    rows = cube.get("rows")
    if not isinstance(rows, list):
        return "rows 不是陣列"
    seen: dict[_Cell, dict[_RowKey, int]] = {}
    for row in rows:
        if not isinstance(row, dict):
            return "有一列不是物件"
        journal, year, dim, n = row.get("journal"), row.get("year"), row.get("dim"), row.get("n")
        if not isinstance(journal, str) or type(year) is not int or type(n) is not int or n < 0:
            return "有一列的期刊、年份或篇數形狀不對"
        if not isinstance(dim, str) or dim not in _DEMO_CUBE_KNOWN_DIM_VALUES:
            return "有認不得的種類的列"
        key_a, key_b = row.get("key_a"), row.get("key_b")
        if not _row_keys_ok(dim, key_a, key_b):
            return "有一列的 key 和種類對不上"
        cell = seen.setdefault((journal, year), {})
        row_key = (dim, key_a, key_b)
        if row_key in cell:
            return "同一格的同一種列重複"
        cell[row_key] = n
    cells: dict[_Cell, tuple[int, int]] = {}
    keyed: _KeyedCounts = {}
    total_key: _RowKey = (CubeDim.TOTAL.value, None, None)
    abstract_key: _RowKey = (CubeDim.WITH_ABSTRACT.value, None, None)
    for key, cell in seen.items():
        if total_key not in cell or abstract_key not in cell:
            return "有一格缺 total 或 with_abstract 的列"
        cells[key] = (cell[total_key], cell[abstract_key])
        for row_key, n in cell.items():
            if row_key not in (total_key, abstract_key):
                keyed[(key, row_key)] = n
    return cells, keyed


def _full_content_problems(
    path: str, content: bytes, allowed: frozenset[uuid.UUID], excluded: frozenset[uuid.UUID]
) -> list[str]:
    model = model_for_path(path)
    if model not in (DemoPaperShard, DemoPapersIndex):
        return []
    try:
        data = json.loads(content)
    except ValueError:
        return [f"{path}：不是合法的 JSON"]
    problems: list[str] = []
    if model is DemoPaperShard:
        papers = data.get("papers") if isinstance(data, dict) else None
        for position, item in enumerate(papers if isinstance(papers, list) else []):
            paper_id = paper_id_of(item)
            who = paper_label(paper_id, position)
            full = item.get("full") if isinstance(item, dict) else None
            if isinstance(full, dict) and _as_uuid(full.get("paper_id")) != paper_id:
                problems.append(f"{path}：{who} 的完整內容不是它自己的（paper_id 對不上）")
            if paper_id in allowed and paper_id not in excluded:
                continue
            biblio = item.get("biblio") if isinstance(item, dict) else None
            has_full = isinstance(biblio, dict) and biblio.get("has_full_content") is not False
            if not isinstance(item, dict) or item.get("full") is not None or has_full:
                problems.append(f"{path}：{_reason(paper_id, excluded, who)}帶了完整內容")
    else:
        ids = data.get("id") if isinstance(data, dict) else None
        flags = data.get("has_full_content") if isinstance(data, dict) else None
        if isinstance(ids, list) and isinstance(flags, list):
            for position, (raw_id, flag) in enumerate(zip(ids, flags, strict=False)):
                paper_id = _as_uuid(raw_id)
                if flag is False or (paper_id in allowed and paper_id not in excluded):
                    continue
                who = paper_label(paper_id, position)
                problems.append(f"{path}：{_reason(paper_id, excluded, who)}標成有完整內容")
    return problems


def _eligible_problems(
    path: str, content: bytes, eligible: frozenset[uuid.UUID], excluded: frozenset[uuid.UUID]
) -> list[str]:
    """第 7 項：分片檔裡標成 `demo_eligible` 的論文，另外算的判定也要是可以（不合法的 JSON 由
    `_full_content_problems` 報）。"""
    if model_for_path(path) is not DemoPaperShard:
        return []
    try:
        data = json.loads(content)
    except ValueError:
        return []
    problems: list[str] = []
    papers = data.get("papers") if isinstance(data, dict) else None
    for position, item in enumerate(papers if isinstance(papers, list) else []):
        paper_id = paper_id_of(item)
        biblio = item.get("biblio") if isinstance(item, dict) else None
        flag = biblio.get("demo_eligible") if isinstance(biblio, dict) else None
        if flag is False or (flag is True and paper_id in eligible and paper_id not in excluded):
            continue
        who = paper_label(paper_id, position)
        if flag is True:
            problems.append(
                f"{path}：{_eligible_reason(paper_id, excluded, who)}標成 demo_eligible"
            )
        else:
            problems.append(f"{path}：{who} 的 demo_eligible 不是布林")
    return problems


def paper_label(paper_id: uuid.UUID | None, position: int) -> str:
    """失敗原因裡指一篇論文：看得懂的 ID 照印；看不懂的只印第幾列（不印原字串）。"""
    return f"論文 {paper_id}" if paper_id is not None else f"第 {position} 列（ID 看不懂）的論文"


def _reason(paper_id: uuid.UUID | None, excluded: frozenset[uuid.UUID], who: str) -> str:
    if paper_id is not None and paper_id in excluded:
        return f"排除清單裡的出版社或期刊的{who} "
    return f"不在 demo_full_paper 的{who} "


def _eligible_reason(paper_id: uuid.UUID | None, excluded: frozenset[uuid.UUID], who: str) -> str:
    if paper_id is not None and paper_id in excluded:
        return f"排除清單裡的出版社或期刊的{who} "
    return f"授權不允許轉載的{who} "


def paper_id_of(item: object) -> uuid.UUID | None:
    if not isinstance(item, dict):
        return None
    biblio = item.get("biblio")
    inner = biblio.get("biblio") if isinstance(biblio, dict) else None
    return _as_uuid(inner.get("id")) if isinstance(inner, dict) else None


def _as_uuid(value: object) -> uuid.UUID | None:
    if not isinstance(value, str):
        return None
    try:
        return uuid.UUID(value)
    except ValueError:
        return None
