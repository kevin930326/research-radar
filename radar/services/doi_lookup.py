"""用 DOI 查一篇論文的書目：依序 OpenAlex → Crossref（Story 6.4a、FR-12、AD-25、ADR-0013 第 3 點、
ADR-0082）。

只查、存原始資料、解析，回傳解析好的書目；**不寫論文、不改上傳項目的狀態**（寫入由之後的
Story 用 `upsert_by_external_id` 做）。查資料庫那一步也由呼叫端先做（這裡只問外部）。

- 外部查詢不包在開著的資料庫交易裡：每一步各用自己的短交易（讀用量、寫 `api_call`、查原始資料
  存過沒有、寫 `raw_fetch`）。
- 先存再解析（AD-25）：找到的原始內容先 put 進物件儲存、寫 `raw_fetch`，再解析。Crossref 完整
  收到、大小合格、是 JSON 的 200 都算「找到的原始內容」：形狀或 DOI 不對也先存、再回暫時查不了。
- 每次 HTTP 嘗試（成功、沒有、失敗都算）都寫進 `api_call`；寫的時間點和每週更新一樣，是一次查詢
  （含重試）結束後一起寫（ADR-0082 的取捨）。
- OpenAlex 的額度和每週更新共用同一個上限：今天（UTC）OpenAlex 所有 `api_call`（每週更新的
  `list_works` 也算）的用量到 `stop_at_usd` 就停，不另開。`quota` 要傳 `config/openalex.yaml` 的
  那一份（`load_domain_config().openalex.quota`，和建 OpenAlex adapter 的是同一份，每週更新也是
  這樣接）。
"""

from collections.abc import Callable, Collection
from datetime import UTC, datetime

import structlog

from radar.domain.doi_lookup import DoiLookupOutcome, DoiLookupResult
from radar.domain.domain_config import OpenAlexQuota
from radar.domain.identifiers import normalize_doi
from radar.domain.papers import ParsedPaper
from radar.domain.parsers import ParseError
from radar.domain.parsers.crossref import parse_crossref_work
from radar.domain.parsers.openalex import parse_openalex_work
from radar.domain.permissions import Action, require
from radar.domain.raw_records import (
    ApiCall,
    PaperSourceError,
    QuotaReachedError,
    RawRecord,
    RawSource,
    SourceLookup,
    compress_raw,
)
from radar.domain.storage_keys import RAW_CONTENT_TYPE, raw_object_key
from radar.domain.viewer import SystemViewer, Viewer
from radar.ports import ObjectStore
from radar.repo.api_calls import create_api_calls, get_api_usage_since
from radar.repo.db import Database
from radar.repo.raw_fetches import create_raw_fetches, find_stored_sha256s
from radar.services.ingest import start_of_utc_day

log = structlog.get_logger(__name__)

# 一個來源的單篇查詢：收正規化後的 DOI，回 `SourceLookup`；失敗丟 `PaperSourceError`
# （OpenAlex 的額度到了丟 `QuotaReachedError`）。真的函式是 adapter 的 `lookup_doi`（ADR-0001：
# 不另建 port，用函式注入）。
type DoiLookupFunction = Callable[[str], SourceLookup]


def _utc_now() -> datetime:
    return datetime.now(UTC)


def lookup_paper_by_doi(
    actor: Viewer,
    database: Database,
    store: ObjectStore,
    doi: str,
    *,
    openalex: DoiLookupFunction,
    crossref: DoiLookupFunction,
    quota: OpenAlexQuota,
    journal_issn_ls: Collection[str],
    clock: Callable[[], datetime] = _utc_now,
) -> DoiLookupResult:
    """依序問 OpenAlex、Crossref，回四種結果之一（`DoiLookupOutcome`）。

    1. 短交易讀今天（UTC）OpenAlex 的用量（和每週更新同一個算法、同一個上限）；到
       `quota.stop_at_usd` 就回 `QUOTA_EXHAUSTED`，兩邊都不問。
    2. 問 OpenAlex。不論結果，這次的 `calls` 都用自己的短交易寫進 `api_call`。重試途中額度到了
       （`QuotaReachedError`）回 `QUOTA_EXHAUSTED`；其他失敗回 `UNAVAILABLE`，**不改問 Crossref**
       （不然會存到比較差的書目，之後 OpenAlex 回來了也不會被換掉的情況會變多）。
    3. OpenAlex 找到：原始內容先存（物件儲存＋`raw_fetch`）再解析；解析失敗回 `UNAVAILABLE`。
    4. OpenAlex 沒有：問 Crossref（`calls` 一樣寫進 `api_call`）。失敗回 `UNAVAILABLE`；沒有
       回 `NOT_FOUND`；收到 200 就先存再解析（`journal_issn_ls` 是追蹤期刊的 ISSN-L，只有對得上
       才填期刊），解析失敗（形狀不對、DOI 不一樣、標題型別不對）回 `UNAVAILABLE`，標題格式對但
       清完是空的回 `NOT_FOUND`。

    解析出來的 DOI 和問的不一樣也當解析失敗（OpenAlex 的 adapter 已經比過一次、Crossref 由解析比；
    這裡再守一次）。

    Raises:
        PermissionDeniedError: `actor` 不是系統工作（不碰資料庫與外部）。
        InvalidIdentifierError: `doi` 看不懂（不碰資料庫與外部）。
        Exception: 物件儲存與資料庫的錯誤原樣往上丟（已經寫進 `api_call` 的照樣留著）。
    """
    require(actor, Action.INGEST_PAPERS, None)
    wanted = normalize_doi(doi)
    viewer = SystemViewer()

    with database.transaction() as connection:
        usage = get_api_usage_since(
            viewer, connection, RawSource.OPENALEX, start_of_utc_day(clock())
        )
    if usage.used_usd >= quota.stop_at_usd:
        log.warning(
            "今天的 OpenAlex 額度用到設定的比例，先不查 DOI",
            used_usd=str(usage.used_usd),
            daily_budget_usd=str(quota.daily_budget_usd),
            stop_at_ratio=str(quota.stop_at_ratio),
        )
        return DoiLookupResult(DoiLookupOutcome.QUOTA_EXHAUSTED)

    try:
        found = openalex(wanted)
    except QuotaReachedError as exc:
        _record_calls(database, exc.calls)
        log.warning("查 DOI 時 OpenAlex 回報額度已到停下的比例")
        return DoiLookupResult(DoiLookupOutcome.QUOTA_EXHAUSTED)
    except PaperSourceError as exc:
        _record_calls(database, exc.calls)
        return _unavailable(RawSource.OPENALEX, exc.reason)
    _record_calls(database, found.calls)
    if found.record is not None:
        return _store_and_parse(
            database,
            store,
            found.record,
            wanted,
            lambda content, fetched_at: parse_openalex_work(content, fetched_at=fetched_at),
        )

    try:
        found = crossref(wanted)
    except PaperSourceError as exc:
        _record_calls(database, exc.calls)
        return _unavailable(RawSource.CROSSREF, exc.reason)
    _record_calls(database, found.calls)
    if found.record is None:
        log.info("用 DOI 查論文", outcome=DoiLookupOutcome.NOT_FOUND.value)
        return DoiLookupResult(DoiLookupOutcome.NOT_FOUND)
    return _store_and_parse(
        database,
        store,
        found.record,
        wanted,
        lambda content, fetched_at: parse_crossref_work(
            content, doi=wanted, fetched_at=fetched_at, journal_issn_ls=journal_issn_ls
        ),
    )


def _unavailable(source: RawSource, reason: str) -> DoiLookupResult:
    # 原因只有固定的句子（狀態碼、錯誤類別），不含網址與 DOI。
    log.warning(
        "用 DOI 查論文暫時查不了",
        outcome=DoiLookupOutcome.UNAVAILABLE.value,
        source=source.value,
        reason=reason,
    )
    return DoiLookupResult(DoiLookupOutcome.UNAVAILABLE)


def _store_and_parse(
    database: Database,
    store: ObjectStore,
    record: RawRecord,
    wanted: str,
    parse: Callable[[bytes, datetime], ParsedPaper | None],
) -> DoiLookupResult:
    """先存原始內容（AD-25），再解析。"""
    _store_raw(database, store, record)
    try:
        paper = parse(record.content, record.fetched_at)
    except ParseError as exc:
        return _unavailable(record.source, f"解析失敗：{exc.path}：{exc.reason}")
    if paper is None:
        log.info(
            "用 DOI 查論文",
            outcome=DoiLookupOutcome.NOT_FOUND.value,
            source=record.source.value,
            reason="標題清完是空的",
        )
        return DoiLookupResult(DoiLookupOutcome.NOT_FOUND)
    if paper.doi != wanted:
        return _unavailable(record.source, "解析出來的 DOI 和查詢的不一樣")
    log.info("用 DOI 查論文", outcome=DoiLookupOutcome.FOUND.value, source=record.source.value)
    return DoiLookupResult(DoiLookupOutcome.FOUND, source=record.source, paper=paper)


def _record_calls(database: Database, calls: tuple[ApiCall, ...]) -> None:
    """這次的 API 呼叫紀錄用自己的短交易立刻 commit（Conventions 的例外，同 `ingest`）。"""
    if calls:
        with database.transaction() as connection:
            create_api_calls(connection, calls)


def _store_raw(database: Database, store: ObjectStore, record: RawRecord) -> None:
    """內容還沒存過就 put 進物件儲存，接著寫一列 `raw_fetch`（先 put 再寫列，ADR-0021 第 5 點）。"""
    viewer = SystemViewer()
    with database.transaction() as connection:
        stored = find_stored_sha256s(viewer, connection, record.source, [record.sha256])
    if record.sha256 not in stored:
        store.put(
            raw_object_key(record.source, record.sha256),
            compress_raw(record.content),
            content_type=RAW_CONTENT_TYPE,
        )
    with database.transaction() as connection:
        create_raw_fetches(connection, [record])
