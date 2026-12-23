"""上傳的新論文馬上做 AI（Story 6.4c、ADR-0015「2026-12-18 補」）對真的 PostgreSQL、假的物件儲存、
假的外部查詢與依 schema 回覆的假模型（`tests/trial_support.py`，不連網路）：

- 排入：`match_upload` 經外部查到、寫進資料庫而對到論文的那一項，交易完成之後才排
  `process_imported_paper(upload_item_id)`；上傳者本來就看得到的、沒對到的、超額的不排；手填書目不排。
  別人私下匯入過的那一篇也排（日誌和第一次匯入一樣），工作裡全部略過、不付錢。
- 工作：照 `plan_for` 依序做中文重點、分類、研究模型（互動呼叫、同一個閘門），再排入
  `embed_papers`；沒有摘要的只做分類；被排除的、手填書目、不在的都不呼叫模型（也不建 provider）。
- 熔斷：三項都延後、不丟例外。暫時性失敗：還有重試就丟例外，重試用完就停下；做好的不重付。
- 重複排入、每週 Batch 正在做同一篇：不再送。沒做完的下一次每週規劃會排到，做好的不會。
- 跑到一半出錯再重跑：做好的不重付、結果一樣。
- 日誌沒有論文 ID、標題、DOI、上傳者、檔名。
- 佇列：同時只跑一篇（鎖）、每週 Batch 的工作先做（優先序）、重複排入只有一筆。
- worker 登記的那一個工作：讀設定、建 provider、做完關掉。

論文、DOI、標題、摘要、回覆都是測試自己編的。
"""

import asyncio
import contextlib
import dataclasses
import logging
import shutil
import threading
import time
import uuid
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from types import TracebackType
from typing import Any

import psycopg
import pytest
from structlog.testing import capture_logs

import radar.entrypoints.worker.tasks as worker_tasks
import radar.services.imported_paper_ai as imported_paper_ai
import radar.services.llm_gateway as llm_gateway
from radar.adapters.fake import FakeEmbeddingProvider, FakeObjectStore
from radar.adapters.fake.jobs import FakeJobQueue, QueuedJob
from radar.adapters.jobs import create_job_app, defer_job, is_final_attempt, register_job
from radar.domain.ai_outputs import LlmTask
from radar.domain.doi_lookup import DoiLookupOutcome, DoiLookupResult
from radar.domain.embeddings import EMBED_SEPARATOR
from radar.domain.jobs import EMBED_PAPERS, POLL_BATCHES, PROCESS_IMPORTED_PAPER, JobSpec
from radar.domain.llm import (
    LlmRequest,
    LlmResult,
    LlmTimeoutError,
    snapshot_llm_request,
    system_prompt,
)
from radar.domain.papers import ParsedPaper
from radar.domain.policy import CloudPolicy, cloud_text
from radar.domain.settings import Settings
from radar.domain.viewer import MemberViewer, SystemViewer
from radar.entrypoints.bootstrap import build_worker
from radar.entrypoints.worker.main import worker_options
from radar.ports import LlmProvider
from radar.repo.db import Database
from radar.services.ai_results import record_llm_result
from radar.services.classification import run_classification
from radar.services.embeddings import embed_papers
from radar.services.imported_paper_ai import (
    ImportedPaperAiSetup,
    ImportedPaperOutcome,
    ImportedPaperRetryError,
    ImportedPaperRun,
    process_imported_paper,
)
from radar.services.llm_batches import plan_llm_batches
from radar.services.llm_gateway import GatewayOutcome
from radar.services.uploads import MatchOutcome, match_upload
from radar.services.zh_summary import run_zh_summary
from tests.batch_support import NOW, batch_setup
from tests.database import TestDatabase, migrate
from tests.integration.test_embeddings import CONFIG as EMBED_CONFIG
from tests.integration.test_embeddings import DIMENSIONS, MODEL
from tests.integration.test_upload_match import (
    FETCHED,
    FakeLookup,
    _found,
    _item,
    _parsed,
    _setup,
    _tracked,
)
from tests.integration.upload_support import app_sql, counted_item, new_member
from tests.llm_support import CODE_VERSION, budget_config, execute, insert_ledger, table_counts
from tests.trial_support import (
    BANKING_ABSTRACT,
    BANKING_TITLE,
    Reply,
    SchemaReplyProvider,
    good_replies,
    reply,
    trial_setup,
)

SYSTEM = SystemViewer()
THREE = (LlmTask.ZH_SUMMARY, LlmTask.CLASSIFY, LlmTask.EXTRACT_MODEL)
ROOT = Path(__file__).resolve().parents[2]
WAIT = 20.0
# 上傳者的名稱（`alice`）、PDF 讀出的標題、檔名：都不能送出去，也不能進日誌（和論文標題不同）。
UPLOADER_NAME = "測試甲"
PDF_TITLE = "Canary Pdf Heading Read From Page One Qz7"
FILENAME = "canary-upload-file-9d4e.pdf"


@pytest.fixture
def db(fresh_database: TestDatabase) -> TestDatabase:
    migrate(fresh_database)
    return fresh_database


@pytest.fixture
def database(db: TestDatabase) -> Database:
    return Database(db.app_url, connect_timeout=5, pool_size=6)


@pytest.fixture
def alice(db: TestDatabase) -> MemberViewer:
    return new_member(db, UPLOADER_NAME)


@pytest.fixture
def bob(db: TestDatabase) -> MemberViewer:
    return new_member(db, "測試乙")


class OrderedProvider(SchemaReplyProvider):
    """`SchemaReplyProvider` 再記下被呼叫的順序；可以每個工作給一串回覆（用完就用最後一個）。"""

    def __init__(self, replies: Mapping[LlmTask, Reply | list[Reply]]) -> None:
        first = {task: (r[0] if isinstance(r, list) else r) for task, r in replies.items()}
        super().__init__(first)
        self._queues = {
            task: list(r) if isinstance(r, list) else [r] for task, r in replies.items()
        }
        self.order: list[LlmTask] = []

    def complete(self, request: LlmRequest) -> LlmResult:
        task = self._task_of[request.output_schema]  # type: ignore[index]
        self.order.append(task)
        queue = self._queues[task]
        self._replies[task] = queue.pop(0) if len(queue) > 1 else queue[0]
        return super().complete(request)


class RecordingProvider(OrderedProvider):
    """`OrderedProvider` 再記下每一次請求實際送出去的全部文字：系統提示、每個文件區塊、模型名稱、
    結構化輸出的 schema（和真的 adapter 送的是同一份）。"""

    def __init__(self, replies: Mapping[LlmTask, Reply | list[Reply]]) -> None:
        super().__init__(replies)
        self.sent: list[str] = []

    def complete(self, request: LlmRequest) -> LlmResult:
        checked = snapshot_llm_request(request)
        schema = checked.output_json_schema()
        self.sent.append(
            "\n".join(
                [
                    checked.model,
                    system_prompt(checked),
                    *(cloud_text(block) for block in checked.content),
                    repr(schema),
                ]
            )
        )
        return super().complete(request)


@dataclasses.dataclass
class Opened:
    """`open_provider` 的替身：記下建了幾次。"""

    provider: LlmProvider
    count: int = 0

    def __call__(self) -> LlmProvider:
        self.count += 1
        return self.provider


def _ai_setup(budget: Any = None) -> ImportedPaperAiSetup:
    trial = trial_setup(budget)
    return ImportedPaperAiSetup(
        gateway=trial.gateway,
        budget=trial.budget,
        zh_summary_rules=trial.zh_summary_rules,
        taxonomy=trial.taxonomy,
        context_values=trial.context_values,
    )


def _outside(doi: str, *, abstract: str | None = BANKING_ABSTRACT, n: int = 1) -> ParsedPaper:
    """外部（OpenAlex）查到的一篇：追蹤範圍外（ISSN 不在追蹤清單）、過得了三個驗證的書目。"""
    return ParsedPaper.model_validate(
        {
            "source": "openalex",
            "fetched_at": FETCHED,
            "doi": doi,
            "openalex_id": f"W{7000 + n}",
            "title": BANKING_TITLE,
            "journal_issn_l": None,
            "publication_year": 2024,
            "work_type": "article",
            "abstract": abstract,
            "abstract_source": "openalex" if abstract is not None else None,
        }
    )


def _matched(
    database: Database,
    owner: MemberViewer,
    queue: Any,
    doi: str,
    *,
    paper: ParsedPaper | None = None,
    declared: bool = False,
    pdf_title: str = BANKING_TITLE,
    before_match: Callable[[uuid.UUID], object] | None = None,
    store: FakeObjectStore | None = None,
    sha: str = "a" * 64,
    expected: MatchOutcome = MatchOutcome.MATCHED,
) -> uuid.UUID:
    """這位成員上傳一份讀得到 `doi`、讀出的標題是 `pdf_title` 的 PDF，外部查到 `paper`，跑完
    `match_upload`（結果要是 `expected`）；回項目 ID。`before_match` 在對論文之前呼叫（例如換掉
    項目記的原始檔名）。"""
    store = store if store is not None else FakeObjectStore()
    lookup = FakeLookup({doi: _found(paper or _outside(doi))})
    item = _item(database, store, owner, declared=declared, doi=doi, title=pdf_title, sha=sha)
    if before_match is not None:
        before_match(item)
    setup = dataclasses.replace(_setup(store, lookup), enqueue=queue)
    assert match_upload(SYSTEM, database, setup, item) is expected
    return item


def _canary_filename(db: TestDatabase) -> Callable[[uuid.UUID], object]:
    """把項目記的原始檔名換成 `FILENAME`（`_item` 寫的是另一個固定檔名）。"""

    def rename(item: uuid.UUID) -> object:
        return execute(
            db, "UPDATE upload_item SET original_filename = %s WHERE id = %s", FILENAME, item
        )

    return rename


def _paper_of(db: TestDatabase, item: uuid.UUID) -> uuid.UUID:
    ((paper_id,),) = app_sql(db, "SELECT paper_id FROM upload_item WHERE id = %s", item)
    assert paper_id is not None
    return uuid.UUID(str(paper_id))


def _process(
    database: Database,
    provider: LlmProvider,
    item: uuid.UUID,
    *,
    queue: FakeJobQueue | None = None,
    final_attempt: bool = True,
    setup: ImportedPaperAiSetup | None = None,
    opened: Opened | None = None,
) -> ImportedPaperRun:
    return process_imported_paper(
        SYSTEM,
        database,
        opened or Opened(provider),
        setup or _ai_setup(),
        (queue or FakeJobQueue()).enqueue,
        item,
        clock=lambda: NOW,
        final_attempt=final_attempt,
    )


def _runs(db: TestDatabase, paper_id: uuid.UUID) -> list[tuple[Any, ...]]:
    return execute(
        db,
        "SELECT task, call_mode, status FROM derivation_run WHERE paper_id = %s"
        " ORDER BY created_at",
        paper_id,
    )


def _ai_jobs(queue: FakeJobQueue) -> list[QueuedJob]:
    return [job for job in queue.queued if job.job is PROCESS_IMPORTED_PAPER]


# --- 排入 ---------------------------------------------------------------------------------------


def test_a_new_paper_found_outside_is_queued_after_the_commit(
    db: TestDatabase, database: Database, alice: MemberViewer
) -> None:
    seen_at_enqueue: list[tuple[Any, ...]] = []

    def enqueue(job: JobSpec, ids: Mapping[str, uuid.UUID]) -> bool:
        # 排入的那一刻從另一條連線看：項目已經 commit 成 matched、記了論文。
        seen_at_enqueue.extend(
            app_sql(
                db,
                "SELECT status, paper_id IS NOT NULL FROM upload_item WHERE id = %s",
                ids["upload_item_id"],
            )
        )
        return queue.enqueue(job, ids)

    queue = FakeJobQueue()
    item = _matched(database, alice, enqueue, "10.1/new")

    assert queue.queued == [QueuedJob(PROCESS_IMPORTED_PAPER, {"upload_item_id": item})]
    assert seen_at_enqueue == [("matched", True)]


@pytest.mark.parametrize(
    "case",
    [
        "visible",
        "needs_manual",
        "needs_confirm",
        "over_quota",
        "lookup_error",
        "lookup_error_final",
        "lookup_unavailable",
    ],
)
def test_papers_not_written_by_this_upload_are_not_queued(
    db: TestDatabase, database: Database, alice: MemberViewer, case: str
) -> None:
    # 上傳者本來就看得到的（每週更新處理）、沒對到的、超額退回的、稍後再查的：都不排。稍後再查有
    # 三種：查詢出錯而工作層還會重試（留在 `identifying`）、查詢出錯而這是最後一次
    # （`lookup_deferred`）、外部暫時不能用（`lookup_deferred`，不丟例外）。
    store = FakeObjectStore()
    lookup = FakeLookup()
    doi: str | None = "10.1/case"
    title = BANKING_TITLE
    declared = False
    if case == "visible":
        _tracked(database, "10.1/case")
    elif case == "needs_confirm":
        _tracked(database, "10.1/other", title=BANKING_TITLE)
        doi = None
    elif case == "over_quota":
        lookup.results["10.1/case"] = _found(_outside("10.1/case"))
        counted_item(database, alice, mib=1536)
        declared = True
    elif case in ("lookup_error", "lookup_error_final"):
        lookup.results["10.1/case"] = RuntimeError("連不上")
    elif case == "lookup_unavailable":
        lookup.results["10.1/case"] = DoiLookupResult(DoiLookupOutcome.UNAVAILABLE)
    else:
        title = "x"
    item = _item(database, store, alice, declared=declared, doi=doi, title=title, size=60 * 2**20)
    queue = FakeJobQueue()
    setup = dataclasses.replace(_setup(store, lookup), enqueue=queue.enqueue)

    if case in ("lookup_error", "lookup_error_final"):
        with pytest.raises(RuntimeError):
            match_upload(SYSTEM, database, setup, item, final_attempt=case == "lookup_error_final")
    else:
        outcome = match_upload(SYSTEM, database, setup, item)
        expected = {
            "visible": MatchOutcome.MATCHED,
            "needs_manual": MatchOutcome.NEEDS_MANUAL,
            "needs_confirm": MatchOutcome.NEEDS_CONFIRM,
            "over_quota": MatchOutcome.OVER_QUOTA,
            "lookup_unavailable": MatchOutcome.LOOKUP_DEFERRED,
        }[case]
        assert outcome is expected

    status = {
        "visible": "matched",
        "needs_manual": "needs_manual",
        "needs_confirm": "needs_confirm",
        "over_quota": "over_quota",
        "lookup_error": "identifying",
        "lookup_error_final": "lookup_deferred",
        "lookup_unavailable": "lookup_deferred",
    }[case]
    assert app_sql(db, "SELECT status FROM upload_item WHERE id = %s", item) == [(status,)]
    assert queue.queued == []


def test_a_manual_paper_reached_by_the_upload_is_not_queued(
    db: TestDatabase, database: Database, alice: MemberViewer, bob: MemberViewer
) -> None:
    # 手填書目不做 AI：就算上傳經外部查到、寫入時對到的是一篇 `origin = manual` 的論文也不排。
    first = _matched(database, bob, FakeJobQueue().enqueue, "10.1/manual")
    execute(db, "UPDATE paper SET origin = 'manual' WHERE id = %s", _paper_of(db, first))
    queue = FakeJobQueue()

    item = _matched(database, alice, queue.enqueue, "10.1/manual")

    assert app_sql(db, "SELECT status FROM upload_item WHERE id = %s", item) == [("matched",)]
    assert queue.queued == []


def test_a_failed_enqueue_is_only_a_warning(
    db: TestDatabase, database: Database, alice: MemberViewer
) -> None:
    def broken(job: JobSpec, ids: Mapping[str, uuid.UUID]) -> bool:
        raise ConnectionError("佇列連不上")

    with capture_logs() as logs:
        item = _matched(database, alice, broken, "10.1/broken")

    assert app_sql(db, "SELECT status FROM upload_item WHERE id = %s", item) == [("matched",)]
    warnings = [entry for entry in logs if entry["log_level"] == "warning"]
    assert warnings == [
        {
            "event": "對論文：排入 AI 處理失敗，留給每週更新",
            "upload_item_id": str(item),
            "error_type": "ConnectionError",
            "log_level": "warning",
        }
    ]


class _BrokenDeleteStore(FakeObjectStore):
    """放掉保存的 PDF 那一步（刪除）一律出錯的物件儲存。"""

    def delete(self, key: str) -> None:
        raise OSError("物件儲存出錯")


def _out_of_library(
    db: TestDatabase, database: Database, owner: MemberViewer, doi: str
) -> uuid.UUID:
    """這位成員勾了聲明上傳、對到外部查到的那一篇（建了 `pdf_file`），再把它移出自己的文獻庫：那篇
    是私人論文，移出之後這位成員看不到它，但 `pdf_file` 還在。回論文 ID。"""
    first = _matched(database, owner, FakeJobQueue().enqueue, doi, declared=True)
    paper = _paper_of(db, first)
    removed = app_sql(
        db,
        "DELETE FROM library_item WHERE owner_id = %s AND paper_id = %s RETURNING id",
        owner.member_id,
        paper,
    )
    assert len(removed) == 1
    return paper


@pytest.mark.parametrize("expected", [MatchOutcome.DUPLICATE, MatchOutcome.REPLACE_CONFIRM])
def test_a_kept_pdf_of_a_paper_out_of_the_library_is_queued_too(
    db: TestDatabase, database: Database, alice: MemberViewer, expected: MatchOutcome
) -> None:
    # 外部寫入那一條路也走得到 `duplicate`／`replace_confirm`：上傳者把私人論文移出文獻庫（看不到
    # 那一篇、`pdf_file` 還在）之後再上傳同一篇（同一份 → duplicate、不同份 → replace_confirm）。
    # 項目記了論文，照樣排。
    paper = _out_of_library(db, database, alice, "10.1/kept")
    queue = FakeJobQueue()
    sha = "a" * 64 if expected is MatchOutcome.DUPLICATE else "b" * 64

    item = _matched(
        database, alice, queue.enqueue, "10.1/kept", declared=True, sha=sha, expected=expected
    )

    assert _paper_of(db, item) == paper
    assert queue.queued == [QueuedJob(PROCESS_IMPORTED_PAPER, {"upload_item_id": item})]


def test_a_failed_release_after_a_duplicate_still_queues_the_ai(
    db: TestDatabase, database: Database, alice: MemberViewer
) -> None:
    # `duplicate` 交易完成之後放掉新的這一份 PDF 出錯：例外照舊往上丟（工作層重試；重跑時
    # `_release_again_if_settled` 補放），而 AI 已經在那之前排入（重跑會 `SKIPPED`，排不回來）。
    _out_of_library(db, database, alice, "10.1/dup-release")
    store = _BrokenDeleteStore()
    lookup = FakeLookup({"10.1/dup-release": _found(_outside("10.1/dup-release"))})
    item = _item(database, store, alice, declared=True, doi="10.1/dup-release", title=BANKING_TITLE)
    queue = FakeJobQueue()
    setup = dataclasses.replace(_setup(store, lookup), enqueue=queue.enqueue)

    with pytest.raises(OSError, match="物件儲存出錯"):
        match_upload(SYSTEM, database, setup, item)

    assert app_sql(db, "SELECT status FROM upload_item WHERE id = %s", item) == [("duplicate",)]
    assert queue.queued == [QueuedJob(PROCESS_IMPORTED_PAPER, {"upload_item_id": item})]


def _comparable(logs: Sequence[Mapping[str, Any]], item: uuid.UUID) -> list[dict[str, Any]]:
    return [{key: value for key, value in entry.items() if value != str(item)} for entry in logs]


def test_someone_elses_private_import_is_queued_and_logged_like_a_first_import(
    db: TestDatabase, database: Database, alice: MemberViewer, bob: MemberViewer
) -> None:
    # 乙先私下匯入、做完 AI；甲之後上傳同一篇：排入、日誌都和乙那一次一樣（看不出之前有人匯入過）；
    # 甲的那一次工作全部略過、不付錢。
    bob_queue = FakeJobQueue()
    with capture_logs() as bob_logs:
        bob_item = _matched(database, bob, bob_queue.enqueue, "10.1/shared")
    _process(database, SchemaReplyProvider(good_replies()), bob_item)
    counts = table_counts(db)
    alice_queue = FakeJobQueue()

    with capture_logs() as alice_logs:
        alice_item = _matched(database, alice, alice_queue.enqueue, "10.1/shared")

    assert _paper_of(db, alice_item) == _paper_of(db, bob_item)
    assert _ai_jobs(alice_queue) == [
        QueuedJob(PROCESS_IMPORTED_PAPER, {"upload_item_id": alice_item})
    ]
    assert _comparable(alice_logs, alice_item) == _comparable(bob_logs, bob_item)

    provider = SchemaReplyProvider(good_replies())
    with capture_logs() as alice_ai_logs:
        run = _process(database, provider, alice_item)

    assert run.tasks == tuple((task, GatewayOutcome.SKIPPED) for task in THREE)
    assert provider.total_calls == 0
    assert table_counts(db) == counts
    assert _comparable(alice_ai_logs, alice_item) == [
        {"event": "上傳的新論文：AI 處理問過閘門", "log_level": "info"}
    ]


# --- 工作照 plan_for 做 -------------------------------------------------------------------------


def test_with_an_abstract_the_three_tasks_run_in_plan_order_then_embedding_is_queued(
    db: TestDatabase, database: Database, alice: MemberViewer
) -> None:
    item = _matched(database, alice, FakeJobQueue().enqueue, "10.1/full")
    paper = _paper_of(db, item)
    provider = OrderedProvider(good_replies())
    queue = FakeJobQueue()

    run = _process(database, provider, item, queue=queue)

    assert run.outcome is ImportedPaperOutcome.PROCESSED
    assert run.tasks == tuple((task, GatewayOutcome.ACTIVE) for task in THREE)
    assert provider.order == list(THREE)
    assert (run.embed_queued, run.gave_up) == (True, False)
    assert queue.queued == [QueuedJob(EMBED_PAPERS, {})]
    assert _runs(db, paper) == [(task.value, "interactive", "succeeded") for task in THREE]
    counts = table_counts(db)
    assert (counts["zh_summary"], counts["classification"], counts["research_model"]) == (1, 1, 1)
    assert counts["llm_call"] == 3


def test_without_an_abstract_only_the_classification_and_the_title_vector(
    db: TestDatabase, database: Database, alice: MemberViewer
) -> None:
    item = _matched(
        database,
        alice,
        FakeJobQueue().enqueue,
        "10.1/bare",
        paper=_outside("10.1/bare", abstract=None),
    )
    provider = OrderedProvider(good_replies())
    queue = FakeJobQueue()

    run = _process(database, provider, item, queue=queue)

    assert run.tasks == ((LlmTask.CLASSIFY, GatewayOutcome.ACTIVE),)
    assert provider.order == [LlmTask.CLASSIFY]
    assert queue.queued == [QueuedJob(EMBED_PAPERS, {})]
    assert _runs(db, _paper_of(db, item)) == [("classify", "interactive", "succeeded")]


def _embed(db: TestDatabase, database: Database) -> FakeEmbeddingProvider:
    """真的跑一次 `embed_papers`（假向量服務，8 維的 `fake-embedding` 由超級使用者登記）；回假服務
    （`document_calls` 記著每一批送出的文字）。"""
    execute(
        db,
        "INSERT INTO embedding_model (model_id, provider, dimensions) VALUES (%s, 'fake', %s)",
        MODEL,
        DIMENSIONS,
    )
    provider = FakeEmbeddingProvider(DIMENSIONS)
    result = embed_papers(
        SYSTEM,
        database,
        provider,
        EMBED_CONFIG,
        CloudPolicy(),
        code_version=CODE_VERSION,
        clock=lambda: NOW,
    )
    assert (result.embedded, result.has_failures) == (1, False)
    return provider


@pytest.mark.parametrize("source", ["openalex", "crossref"])
def test_only_the_bibliography_from_outside_is_sent_to_the_model_and_the_vector_service(
    db: TestDatabase, database: Database, alice: MemberViewer, source: str
) -> None:
    # 紅線：送給模型與向量服務的只有外部查到的書目（OpenAlex 的標題與摘要；Crossref 只有標題），
    # PDF 讀出的標題、檔名、上傳者 ID 與名稱都不在任何一次請求裡。假模型記下每一次請求實際送出的
    # 全部文字，假向量服務記下每一批文字；之後真的跑一次 `embed_papers`。
    doi = f"10.1/sent-{source}"
    if source == "openalex":
        paper, title, abstract = _outside(doi), BANKING_TITLE, BANKING_ABSTRACT
    else:
        paper = _parsed(doi, title="Crossref Only Title About Mobile Banking", source="crossref")
        title, abstract = "Crossref Only Title About Mobile Banking", None
    item = _matched(
        database,
        alice,
        FakeJobQueue().enqueue,
        doi,
        paper=paper,
        pdf_title=PDF_TITLE,
        before_match=_canary_filename(db),
    )
    paper_id = _paper_of(db, item)
    assert app_sql(db, "SELECT title, original_filename FROM upload_item WHERE id = %s", item) == [
        (PDF_TITLE, FILENAME)
    ]
    provider = RecordingProvider(good_replies())
    queue = FakeJobQueue()

    run = _process(database, provider, item, queue=queue)
    embedder = _embed(db, database)

    expected_tasks = list(THREE) if abstract is not None else [LlmTask.CLASSIFY]
    assert [task for task, _outcome in run.tasks] == expected_tasks
    assert queue.queued == [QueuedJob(EMBED_PAPERS, {})]
    [vector_texts] = embedder.document_calls
    embedded = [cloud_text(text) for text in vector_texts]
    # 有摘要的做「標題＋空行＋摘要」的向量，只有標題的只做標題向量。
    assert embedded == [title if abstract is None else f"{title}{EMBED_SEPARATOR}{abstract}"]
    sent = [*provider.sent, *embedded]
    assert len(provider.sent) == len(expected_tasks)
    for text in provider.sent:
        assert title in text
        assert abstract is None or abstract in text
    for text in sent:
        for secret in (PDF_TITLE, FILENAME, "canary", str(alice.member_id), UPLOADER_NAME):
            assert secret not in text
        assert str(item) not in text
        assert str(paper_id) not in text


def test_a_failed_embedding_enqueue_is_only_a_warning(
    db: TestDatabase, database: Database, alice: MemberViewer
) -> None:
    # 排入向量化失敗：三項 AI 照樣做完、不丟例外；下一次每週更新排入的那一次補做。
    item = _matched(database, alice, FakeJobQueue().enqueue, "10.1/no-embed")

    def broken(job: JobSpec, ids: Mapping[str, uuid.UUID]) -> bool:
        raise ConnectionError("佇列連不上")

    with capture_logs() as logs:
        run = process_imported_paper(
            SYSTEM,
            database,
            Opened(SchemaReplyProvider(good_replies())),
            _ai_setup(),
            broken,
            item,
            clock=lambda: NOW,
            final_attempt=False,
        )

    assert run.tasks == tuple((task, GatewayOutcome.ACTIVE) for task in THREE)
    assert run.embed_queued is False
    assert [entry for entry in logs if entry["log_level"] == "warning"] == [
        {
            "event": "上傳的新論文：排入向量化失敗，留給下一次每週更新",
            "upload_item_id": str(item),
            "error_type": "ConnectionError",
            "log_level": "warning",
        }
    ]


def test_an_excluded_paper_calls_nothing_and_builds_no_provider(
    db: TestDatabase, database: Database, alice: MemberViewer
) -> None:
    item = _matched(database, alice, FakeJobQueue().enqueue, "10.1/excluded")
    execute(
        db,
        "UPDATE paper SET excluded_reason = 'editors_comments' WHERE id = %s",
        _paper_of(db, item),
    )
    opened = Opened(SchemaReplyProvider(good_replies()))
    queue = FakeJobQueue()
    counts = table_counts(db)

    run = _process(database, opened.provider, item, queue=queue, opened=opened)

    assert (run.outcome, run.tasks, run.embed_queued) == (ImportedPaperOutcome.PROCESSED, (), False)
    assert opened.count == 0
    assert queue.queued == []
    assert table_counts(db) == counts


def test_a_manual_paper_is_left_alone_without_calling_any_model(
    db: TestDatabase, database: Database, alice: MemberViewer
) -> None:
    item = _matched(database, alice, FakeJobQueue().enqueue, "10.1/handmade")
    execute(db, "UPDATE paper SET origin = 'manual' WHERE id = %s", _paper_of(db, item))
    opened = Opened(SchemaReplyProvider(good_replies()))
    queue = FakeJobQueue()
    counts = table_counts(db)

    run = _process(database, opened.provider, item, queue=queue, opened=opened, final_attempt=False)

    assert run == ImportedPaperRun(ImportedPaperOutcome.MANUAL)
    assert opened.count == 0
    assert queue.queued == []
    assert table_counts(db) == counts


@pytest.mark.parametrize("case", ["no_item", "no_paper"])
def test_an_item_without_a_paper_is_not_found(
    db: TestDatabase, database: Database, alice: MemberViewer, case: str
) -> None:
    if case == "no_item":
        item = uuid.uuid7()
    else:
        item = _item(database, FakeObjectStore(), alice, declared=False, doi=None)
    opened = Opened(SchemaReplyProvider(good_replies()))

    run = _process(database, opened.provider, item, opened=opened)

    assert run == ImportedPaperRun(ImportedPaperOutcome.NOT_FOUND)
    assert opened.count == 0


# --- 熔斷、暫時性失敗、重試 ---------------------------------------------------------------------


def test_a_tripped_breaker_defers_every_task_without_raising(
    db: TestDatabase, database: Database, alice: MemberViewer
) -> None:
    other = _tracked(database, "10.1/ledger")
    insert_ledger(db, other, LlmTask.QA_ANSWER, "50", NOW)
    item = _matched(database, alice, FakeJobQueue().enqueue, "10.1/breaker")
    provider = SchemaReplyProvider(good_replies())
    queue = FakeJobQueue()
    counts = table_counts(db)

    run = _process(database, provider, item, queue=queue, final_attempt=False)

    assert run.tasks == tuple((task, GatewayOutcome.DEFERRED_BUDGET) for task in THREE)
    assert provider.total_calls == 0
    assert table_counts(db) == counts
    assert (run.embed_queued, run.gave_up) == (True, False)
    # 熔斷不擋向量化（另一個服務、另一份額度）。
    assert queue.queued == [QueuedJob(EMBED_PAPERS, {})]


def test_a_used_up_task_budget_defers_only_that_task(
    db: TestDatabase, database: Database, alice: MemberViewer
) -> None:
    other = _tracked(database, "10.1/ledger")
    insert_ledger(db, other, LlmTask.CLASSIFY, "1", NOW)
    item = _matched(database, alice, FakeJobQueue().enqueue, "10.1/task-budget")
    provider = OrderedProvider(good_replies())
    queue = FakeJobQueue()

    # 還有重試（`final_attempt=False`）也不丟例外：預算用完不是暫時性失敗，重試也一樣用完。
    run = _process(
        database,
        provider,
        item,
        queue=queue,
        final_attempt=False,
        setup=_ai_setup(budget_config(classify="1")),
    )

    assert run.tasks == (
        (LlmTask.ZH_SUMMARY, GatewayOutcome.ACTIVE),
        (LlmTask.CLASSIFY, GatewayOutcome.DEFERRED_BUDGET),
        (LlmTask.EXTRACT_MODEL, GatewayOutcome.ACTIVE),
    )
    assert provider.order == [LlmTask.ZH_SUMMARY, LlmTask.EXTRACT_MODEL]
    assert (run.embed_queued, run.gave_up) == (True, False)
    assert queue.queued == [QueuedJob(EMBED_PAPERS, {})]


def test_a_transient_failure_retries_then_stops_and_done_tasks_are_not_paid_again(
    db: TestDatabase, database: Database, alice: MemberViewer
) -> None:
    item = _matched(database, alice, FakeJobQueue().enqueue, "10.1/flaky")
    paper = _paper_of(db, item)
    replies = good_replies()
    replies[LlmTask.ZH_SUMMARY] = LlmTimeoutError("逾時")
    provider = OrderedProvider(replies)
    first_queue = FakeJobQueue()

    with pytest.raises(ImportedPaperRetryError) as caught:
        _process(database, provider, item, queue=first_queue, final_attempt=False)
    assert caught.value.tasks == (LlmTask.ZH_SUMMARY,)
    assert provider.order == list(THREE)
    # 丟重試例外之前照樣排向量化（向量不看 AI 的結果）。
    assert first_queue.queued == [QueuedJob(EMBED_PAPERS, {})]

    # 重試也逾時，而這是最後一次：停下、不丟例外；分類與研究模型做好了，不再呼叫。
    last_queue = FakeJobQueue()
    run = _process(database, provider, item, queue=last_queue, final_attempt=True)

    assert run.tasks == (
        (LlmTask.ZH_SUMMARY, GatewayOutcome.TRANSIENT_FAILURE),
        (LlmTask.CLASSIFY, GatewayOutcome.SKIPPED),
        (LlmTask.EXTRACT_MODEL, GatewayOutcome.SKIPPED),
    )
    assert (run.gave_up, run.embed_queued) == (True, True)
    assert last_queue.queued == [QueuedJob(EMBED_PAPERS, {})]
    assert provider.order == [*THREE, LlmTask.ZH_SUMMARY]
    assert execute(db, "SELECT count(*) FROM llm_call") == [(2,)]
    assert sorted(_runs(db, paper)) == sorted(
        [
            ("zh_summary", "interactive", "failed"),
            ("classify", "interactive", "succeeded"),
            ("extract_model", "interactive", "succeeded"),
            ("zh_summary", "interactive", "failed"),
        ]
    )

    # 之後重排（例如再一次排入）：暫時性失敗沒有留下結果，這次做得成。
    again = OrderedProvider(good_replies())
    done = _process(database, again, item)
    assert done.tasks[0] == (LlmTask.ZH_SUMMARY, GatewayOutcome.ACTIVE)
    assert again.order == [LlmTask.ZH_SUMMARY]


def test_an_error_halfway_rolls_forward_on_the_rerun_without_paying_twice(
    db: TestDatabase, database: Database, alice: MemberViewer
) -> None:
    # 跑到一半出非預期的錯（這裡是分類那一次呼叫）：例外往上丟（工作層重試）；重跑時做好的中文重點
    # 被略過、不再付錢，其他照做，結果和一次做完一樣。
    item = _matched(database, alice, FakeJobQueue().enqueue, "10.1/crash")
    replies = good_replies()
    replies[LlmTask.CLASSIFY] = RuntimeError("行程出錯")
    broken = OrderedProvider(replies)

    with pytest.raises(RuntimeError):
        _process(database, broken, item, final_attempt=False)
    assert broken.order == [LlmTask.ZH_SUMMARY, LlmTask.CLASSIFY]

    again = OrderedProvider(good_replies())
    run = _process(database, again, item)

    assert run.tasks == (
        (LlmTask.ZH_SUMMARY, GatewayOutcome.SKIPPED),
        (LlmTask.CLASSIFY, GatewayOutcome.ACTIVE),
        (LlmTask.EXTRACT_MODEL, GatewayOutcome.ACTIVE),
    )
    assert again.order == [LlmTask.CLASSIFY, LlmTask.EXTRACT_MODEL]
    counts = table_counts(db)
    assert (counts["zh_summary"], counts["classification"], counts["research_model"]) == (1, 1, 1)
    assert counts["llm_call"] == 3


def test_a_rejected_output_is_not_retried_and_the_other_tasks_still_run(
    db: TestDatabase, database: Database, alice: MemberViewer
) -> None:
    # 中文重點的輸出過不了驗證（`REJECTED`，帳照記）：不是暫時性失敗，還有重試也不丟例外；分類與
    # 研究模型照做。之後再排一次也不重送（平常流程的 rejected 被 `should_run` 擋）。
    item = _matched(database, alice, FakeJobQueue().enqueue, "10.1/rejected")
    replies = good_replies()
    replies[LlmTask.ZH_SUMMARY] = reply({"unexpected": "不是中文重點的格式"})
    provider = OrderedProvider(replies)

    run = _process(database, provider, item, final_attempt=False)

    assert run.tasks == (
        (LlmTask.ZH_SUMMARY, GatewayOutcome.REJECTED),
        (LlmTask.CLASSIFY, GatewayOutcome.ACTIVE),
        (LlmTask.EXTRACT_MODEL, GatewayOutcome.ACTIVE),
    )
    assert (run.gave_up, run.embed_queued) == (False, True)
    assert provider.order == list(THREE)
    assert execute(db, "SELECT count(*) FROM llm_call") == [(3,)]

    again = OrderedProvider(good_replies())
    rerun = _process(database, again, item, final_attempt=False)
    assert rerun.tasks == tuple((task, GatewayOutcome.SKIPPED) for task in THREE)
    assert again.order == []


def test_a_paper_deleted_while_processing_is_not_found(
    db: TestDatabase, database: Database, alice: MemberViewer, monkeypatch: pytest.MonkeyPatch
) -> None:
    # 工作讀到論文之後、第一個服務讀論文之前，論文不見了（這裡用超級使用者清掉 `paper` 與指著它的
    # 表）：服務丟「找不到論文」，再讀一次也真的不在 → `NOT_FOUND` 安靜結束，沒有呼叫模型。
    item = _matched(database, alice, FakeJobQueue().enqueue, "10.1/deleted")
    original = run_zh_summary

    def delete_first(*args: Any, **kwargs: Any) -> Any:
        execute(db, "TRUNCATE paper CASCADE")
        return original(*args, **kwargs)

    monkeypatch.setattr(imported_paper_ai, "run_zh_summary", delete_first)
    provider = SchemaReplyProvider(good_replies())

    with capture_logs() as logs:
        run = _process(database, provider, item, final_attempt=False)

    assert run == ImportedPaperRun(ImportedPaperOutcome.NOT_FOUND)
    assert provider.total_calls == 0
    assert [entry["event"] for entry in logs] == ["上傳的新論文：論文在處理期間不見了，不做"]


def test_a_key_error_inside_a_task_is_raised_not_taken_as_a_missing_paper(
    db: TestDatabase, database: Database, alice: MemberViewer
) -> None:
    # `KeyError` 也是 `LookupError`：論文還在時不能當成「論文不見了」安靜結束，要原樣往上丟（工作層
    # 重試）；重跑時做好的不重付、沒做的照做。
    item = _matched(database, alice, FakeJobQueue().enqueue, "10.1/key-error")
    replies = good_replies()
    replies[LlmTask.CLASSIFY] = KeyError("壞掉的鍵")
    broken = OrderedProvider(replies)

    with capture_logs() as logs, pytest.raises(KeyError, match="壞掉的鍵"):
        _process(database, broken, item, final_attempt=False)

    assert broken.order == [LlmTask.ZH_SUMMARY, LlmTask.CLASSIFY]
    assert "上傳的新論文：論文在處理期間不見了，不做" not in [entry["event"] for entry in logs]
    again = OrderedProvider(good_replies())
    run = _process(database, again, item)
    assert run.tasks == (
        (LlmTask.ZH_SUMMARY, GatewayOutcome.SKIPPED),
        (LlmTask.CLASSIFY, GatewayOutcome.ACTIVE),
        (LlmTask.EXTRACT_MODEL, GatewayOutcome.ACTIVE),
    )
    assert again.order == [LlmTask.CLASSIFY, LlmTask.EXTRACT_MODEL]


def test_an_error_after_paying_and_before_the_result_resumes_without_calling_again(
    db: TestDatabase, database: Database, alice: MemberViewer, monkeypatch: pytest.MonkeyPatch
) -> None:
    # 閘門記完帳、寫結果之前出錯（第二項＝分類寫表頭那一步）：例外往上丟，分類的 run 停在
    # `failed`／`llm_result_pending`；重跑時從存下的輸出接續、**不再呼叫模型**、不再記帳，結果
    # 寫進去。
    item = _matched(database, alice, FakeJobQueue().enqueue, "10.1/pending")
    paper = _paper_of(db, item)
    original = record_llm_result
    writes: list[int] = []

    def fail_second_write(*args: Any, **kwargs: Any) -> Any:
        writes.append(1)
        if len(writes) == 2:
            raise RuntimeError("寫結果出錯")
        return original(*args, **kwargs)

    monkeypatch.setattr(llm_gateway, "record_llm_result", fail_second_write)
    broken = OrderedProvider(good_replies())

    with pytest.raises(RuntimeError, match="寫結果出錯"):
        _process(database, broken, item, final_attempt=False)

    assert broken.order == [LlmTask.ZH_SUMMARY, LlmTask.CLASSIFY]
    assert execute(
        db,
        "SELECT status, failure_reason FROM derivation_run"
        " WHERE paper_id = %s AND task = 'classify'",
        paper,
    ) == [("failed", "llm_result_pending")]
    assert execute(db, "SELECT count(*) FROM llm_call") == [(2,)]

    again = OrderedProvider(good_replies())
    run = _process(database, again, item)

    assert run.tasks == (
        (LlmTask.ZH_SUMMARY, GatewayOutcome.SKIPPED),
        (LlmTask.CLASSIFY, GatewayOutcome.ACTIVE),
        (LlmTask.EXTRACT_MODEL, GatewayOutcome.ACTIVE),
    )
    assert again.order == [LlmTask.EXTRACT_MODEL]
    counts = table_counts(db)
    assert (counts["zh_summary"], counts["classification"], counts["research_model"]) == (1, 1, 1)
    assert counts["llm_call"] == 3
    assert sorted(_runs(db, paper)) == sorted(
        (task.value, "interactive", "succeeded") for task in THREE
    )


def test_queueing_the_same_paper_again_pays_nothing(
    db: TestDatabase, database: Database, alice: MemberViewer
) -> None:
    item = _matched(database, alice, FakeJobQueue().enqueue, "10.1/twice")
    _process(database, SchemaReplyProvider(good_replies()), item)
    counts = table_counts(db)
    provider = SchemaReplyProvider(good_replies())

    run = _process(database, provider, item)

    assert run.tasks == tuple((task, GatewayOutcome.SKIPPED) for task in THREE)
    assert provider.total_calls == 0
    assert table_counts(db) == counts


# --- 和每週規劃 ---------------------------------------------------------------------------------


def _weekly_run(db: TestDatabase) -> uuid.UUID:
    [(run_id,)] = execute(db, "INSERT INTO weekly_run (status) VALUES ('published') RETURNING id")
    return uuid.UUID(str(run_id))


def _planned(db: TestDatabase) -> set[tuple[uuid.UUID, str]]:
    return {
        (uuid.UUID(str(paper_id)), str(task))
        for paper_id, task in execute(
            db,
            "SELECT r.paper_id, r.task FROM batch_item AS i"
            " JOIN derivation_run AS r ON r.id = i.run_id",
        )
    }


def _batch_items(db: TestDatabase) -> list[tuple[uuid.UUID, str]]:
    """每一列 Batch 項目的（論文, 工作），一列一筆（不合併）。"""
    return [
        (uuid.UUID(str(paper_id)), str(task))
        for paper_id, task in execute(
            db,
            "SELECT r.paper_id, r.task FROM batch_item AS i"
            " JOIN derivation_run AS r ON r.id = i.run_id",
        )
    ]


def test_a_weekly_batch_running_the_same_paper_is_not_sent_again(
    db: TestDatabase, database: Database, alice: MemberViewer
) -> None:
    item = _matched(database, alice, FakeJobQueue().enqueue, "10.1/batched")
    plan_llm_batches(
        SYSTEM,
        database,
        batch_setup(),
        weekly_run_id=_weekly_run(db),
        clock=lambda: NOW,
        enqueue=FakeJobQueue().enqueue,
    )
    assert {task for _paper, task in _planned(db)} == {task.value for task in THREE}
    provider = SchemaReplyProvider(good_replies())

    run = _process(database, provider, item)

    assert run.tasks == tuple((task, GatewayOutcome.SKIPPED) for task in THREE)
    assert provider.total_calls == 0
    assert execute(db, "SELECT call_mode, count(*) FROM derivation_run GROUP BY call_mode") == [
        ("batch", 3)
    ]


def test_the_weekly_planning_while_the_job_waits_on_the_model_sends_each_task_once(
    db: TestDatabase, database: Database, alice: MemberViewer
) -> None:
    # 真的重疊：這個工作在另一條執行緒（另一條連線）停在「等模型回中文重點」的時候，每週 Batch 規劃
    # 跑完同一篇。閘門（run 鍵的 advisory lock＋`running` 列＋部分唯一索引＋`should_run`）讓每一項
    # 只有一邊拿得到：Batch 跳過正在跑的中文重點、排分類與研究模型；工作放行之後中文重點做完，
    # 分類與研究模型被略過。同步點用事件，不固定等待。
    item = _matched(database, alice, FakeJobQueue().enqueue, "10.1/overlap")
    paper = _paper_of(db, item)
    provider = SchemaReplyProvider(good_replies(), gated=True)
    outcome: list[ImportedPaperRun | BaseException] = []

    def work() -> None:
        try:
            outcome.append(_process(database, provider, item))
        except BaseException as exc:
            outcome.append(exc)

    worker = threading.Thread(target=work)
    worker.start()
    try:
        assert provider.entered.wait(WAIT)
        plan_llm_batches(
            SYSTEM,
            database,
            batch_setup(),
            weekly_run_id=_weekly_run(db),
            clock=lambda: NOW,
            enqueue=FakeJobQueue().enqueue,
        )
    finally:
        provider.release.set()
        worker.join(WAIT)
    assert not worker.is_alive()

    [run] = outcome
    assert isinstance(run, ImportedPaperRun)
    assert run.tasks == (
        (LlmTask.ZH_SUMMARY, GatewayOutcome.ACTIVE),
        (LlmTask.CLASSIFY, GatewayOutcome.SKIPPED),
        (LlmTask.EXTRACT_MODEL, GatewayOutcome.SKIPPED),
    )
    # 每一項：互動呼叫的次數＋Batch 項目的列數＝1（直接數列，不先轉成集合：同一項多一列也抓得到）。
    items = _batch_items(db)
    assert {paper_id for paper_id, _task in items} == {paper}
    for task in THREE:
        assert provider.calls[task] + items.count((paper, task.value)) == 1, task
    assert sorted(task for _paper, task in items) == [
        LlmTask.CLASSIFY.value,
        LlmTask.EXTRACT_MODEL.value,
    ]
    assert sorted(
        execute(
            db,
            "SELECT task, call_mode, status FROM derivation_run WHERE paper_id = %s",
            paper,
        )
    ) == [
        ("classify", "batch", "running"),
        ("extract_model", "batch", "running"),
        ("zh_summary", "interactive", "succeeded"),
    ]


def test_the_weekly_planning_picks_up_what_was_left_and_not_what_was_done(
    db: TestDatabase, database: Database, alice: MemberViewer
) -> None:
    # 每週更新的 Batch 規劃掃全部論文，是最後的補救：做完的那一篇不再排；重試用完而沒做完的那一項、
    # 排入失敗而一項都沒做的那一篇，下一次規劃會排到。
    done_item = _matched(
        database, alice, FakeJobQueue().enqueue, "10.1/done", paper=_outside("10.1/done", n=1)
    )
    _process(database, SchemaReplyProvider(good_replies()), done_item)
    left_item = _matched(
        database, alice, FakeJobQueue().enqueue, "10.1/left", paper=_outside("10.1/left", n=2)
    )
    replies = good_replies()
    replies[LlmTask.EXTRACT_MODEL] = LlmTimeoutError("逾時")
    assert _process(database, SchemaReplyProvider(replies), left_item).gave_up

    def broken(job: JobSpec, ids: Mapping[str, uuid.UUID]) -> bool:
        raise ConnectionError("佇列連不上")

    never_item = _matched(database, alice, broken, "10.1/never", paper=_outside("10.1/never", n=3))

    result = plan_llm_batches(
        SYSTEM,
        database,
        batch_setup(),
        weekly_run_id=_weekly_run(db),
        clock=lambda: NOW,
        enqueue=FakeJobQueue().enqueue,
    )

    left, never = _paper_of(db, left_item), _paper_of(db, never_item)
    assert _planned(db) == {(left, "extract_model")} | {(never, task.value) for task in THREE}
    assert result.planned == 4
    assert result.skipped == 5


# --- 日誌 ---------------------------------------------------------------------------------------


def test_logs_carry_no_paper_title_doi_uploader_or_filename(
    db: TestDatabase, database: Database, alice: MemberViewer
) -> None:
    # 對論文、排入、AI 工作（含暫時性失敗的兩行警告）整段的日誌：沒有論文 ID、論文標題、摘要、DOI、
    # PDF 讀出的標題、檔名、上傳者 ID 與名稱。檔名與 PDF 標題真的寫進了項目（先確認）。
    replies = good_replies()
    replies[LlmTask.EXTRACT_MODEL] = LlmTimeoutError("逾時")
    with capture_logs() as logs:
        item = _matched(
            database,
            alice,
            FakeJobQueue().enqueue,
            "10.1/quiet-log",
            pdf_title=PDF_TITLE,
            before_match=_canary_filename(db),
        )
        with pytest.raises(ImportedPaperRetryError):
            _process(database, SchemaReplyProvider(replies), item, final_attempt=False)
        _process(database, SchemaReplyProvider(replies), item, final_attempt=True)
    paper = _paper_of(db, item)
    assert app_sql(db, "SELECT title, original_filename FROM upload_item WHERE id = %s", item) == [
        (PDF_TITLE, FILENAME)
    ]

    text = repr(logs)
    for secret in (
        str(paper),
        BANKING_TITLE,
        BANKING_ABSTRACT,
        BANKING_ABSTRACT[:30],
        "10.1/quiet-log",
        PDF_TITLE,
        FILENAME,
        "canary",
        str(alice.member_id),
        UPLOADER_NAME,
    ):
        assert secret not in text
    # 每一行帶的上傳項目 ID 都是這一項（日誌接得起來的只有 `match_upload` 本來就記的這個 ID）。
    assert {entry["upload_item_id"] for entry in logs if "upload_item_id" in entry} == {str(item)}
    # 工作自己的那幾行（含暫時性失敗的兩行警告）只帶允許的欄位：上傳項目 ID、工作代碼、錯誤類別。
    mine = [entry for entry in logs if str(entry["event"]).startswith("上傳的新論文")]
    warnings = [entry for entry in mine if entry["log_level"] == "warning"]
    assert len(warnings) == 2, mine
    for entry in mine:
        assert set(entry) <= {"event", "log_level", "upload_item_id", "tasks", "error_type"}, entry
    # 兩行警告逐欄比值（不只看欄位名稱）：工作代碼只有逾時的那一項、上傳項目 ID 是這一項、
    # 沒有錯誤類別。
    assert [
        {key: value for key, value in entry.items() if key != "event"} for entry in warnings
    ] == [
        {
            "log_level": "warning",
            "upload_item_id": str(item),
            "tasks": [LlmTask.EXTRACT_MODEL.value],
        }
    ] * 2


# --- 佇列 ---------------------------------------------------------------------------------------


def _fetch(db: TestDatabase) -> str | None:
    with psycopg.connect(db.admin_url, autocommit=True) as connection:
        row = connection.execute(
            "SELECT task_name FROM procrastinate_fetch_job_v2(NULL, NULL) WHERE id IS NOT NULL"
        ).fetchone()
    return None if row is None else str(row[0])


def _finish_doing(db: TestDatabase, task_name: str) -> None:
    with psycopg.connect(db.admin_url, autocommit=True) as connection:
        connection.execute(
            "SELECT procrastinate_finish_job_v1(id, 'succeeded', false) FROM procrastinate_jobs"
            " WHERE status = 'doing' AND task_name = %s",
            (task_name,),
        )


def test_the_queue_runs_one_paper_at_a_time_and_lets_the_weekly_batch_go_first(
    db: TestDatabase,
) -> None:
    # 真的 Procrastinate（凍結的 SQL）：好幾篇排在前面、每週 Batch 的工作排在後面。worker 每次找
    # 工作，優先序 0 的先拿；這個工作同時只有一篇在做（鎖），做完一篇才輪到下一篇；同一項重複排
    # 只有一筆。
    items = [uuid.uuid7() for _ in range(3)]
    job_app = create_job_app(db.app_url, max_connections=2, connect_timeout=5)
    with job_app.opened() as app:
        for item in items:
            assert defer_job(app, PROCESS_IMPORTED_PAPER, {"upload_item_id": item}) is True
        assert defer_job(app, PROCESS_IMPORTED_PAPER, {"upload_item_id": items[0]}) is False
        assert defer_job(app, POLL_BATCHES, {}) is True

    assert _fetch(db) == POLL_BATCHES.name
    assert _fetch(db) == PROCESS_IMPORTED_PAPER.name
    assert _fetch(db) is None  # 第二篇等第一篇（同一把鎖）
    _finish_doing(db, PROCESS_IMPORTED_PAPER.name)
    assert _fetch(db) == PROCESS_IMPORTED_PAPER.name
    with psycopg.connect(db.admin_url, autocommit=True) as connection:
        rows = connection.execute(
            "SELECT args->>'upload_item_id', status::text, priority, lock FROM procrastinate_jobs"
            " WHERE task_name = %s ORDER BY id",
            (PROCESS_IMPORTED_PAPER.name,),
        ).fetchall()
    assert rows == [
        (str(items[0]), "succeeded", -1, "process_imported_paper"),
        (str(items[1]), "doing", -1, "process_imported_paper"),
        (str(items[2]), "todo", -1, "process_imported_paper"),
    ]


# --- worker 登記的工作 --------------------------------------------------------------------------


class _ClosingProvider(SchemaReplyProvider):
    """可以 `with` 的假模型；記下有沒有關。"""

    closed = False

    def __enter__(self) -> _ClosingProvider:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        self.closed = True


def _worker_task(
    db: TestDatabase,
    monkeypatch: pytest.MonkeyPatch,
    queue: FakeJobQueue,
    *,
    config_dir: Path = ROOT / "config",
    replies: Mapping[LlmTask, Reply] | None = None,
) -> tuple[Callable[..., None], list[_ClosingProvider], Any]:
    """worker 登記的那一個工作函式（`build_llm_provider` 換成假的，回 `replies`）、建過的
    provider、重試策略。"""
    monkeypatch.setenv("RADAR_CONFIG_DIR", str(config_dir))
    settings = Settings.model_validate({"database_url": db.app_url})
    parts = build_worker(settings, queue_pool_size=1, app_pool_size=1, heartbeat_urls={})
    parts = dataclasses.replace(parts, enqueue=queue.enqueue)
    built: list[_ClosingProvider] = []

    def build(_settings: Settings) -> _ClosingProvider:
        provider = _ClosingProvider(replies or good_replies())
        built.append(provider)
        return provider

    monkeypatch.setattr(worker_tasks, "build_llm_provider", build)
    worker_tasks.register_tasks(parts.job_app.app, parts, settings)
    task = parts.job_app.app.tasks[PROCESS_IMPORTED_PAPER.name]
    func: Callable[..., None] = task.func
    return func, built, task.retry_strategy


def _config_with_weekly_planning(tmp_path: Path, enabled: bool) -> Path:
    """repo 的 `config/` 複製一份，只改 `llm_batches.yaml` 的 `weekly_planning_enabled`。"""
    target = tmp_path / "config"
    shutil.copytree(ROOT / "config", target)
    path = target / "llm_batches.yaml"
    text = path.read_text(encoding="utf-8")
    assert text.count("weekly_planning_enabled: true") == 1
    path.write_text(
        text.replace(
            "weekly_planning_enabled: true", f"weekly_planning_enabled: {str(enabled).lower()}"
        ),
        encoding="utf-8",
    )
    return target


@pytest.mark.parametrize("weekly_planning", [True, False])
def test_the_worker_job_reads_the_settings_builds_and_closes_the_provider(
    db: TestDatabase,
    database: Database,
    alice: MemberViewer,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    weekly_planning: bool,
) -> None:
    # `weekly_planning_enabled` 只管每週的 Batch：關掉時這個工作照常做（不讀那個開關）。
    item = _matched(database, alice, FakeJobQueue().enqueue, "10.1/worker")
    queue = FakeJobQueue()
    config_dir = _config_with_weekly_planning(tmp_path, weekly_planning)
    func, built, strategy = _worker_task(db, monkeypatch, queue, config_dir=config_dir)

    func(upload_item_id=str(item))

    assert len(built) == 1
    assert built[0].closed
    assert built[0].total_calls == 3
    assert queue.queued == [QueuedJob(EMBED_PAPERS, {})]
    assert _runs(db, _paper_of(db, item)) == [
        (task.value, "interactive", "succeeded") for task in THREE
    ]
    # 照一般的工作層重試（預設 3 次、第 n 次前等 n × 30 秒），次數有上限。
    defaults = Settings.model_validate({"database_url": db.app_url})
    assert (strategy.max_attempts, strategy.linear_wait) == (
        defaults.job_max_retries,
        defaults.job_retry_wait,
    )


def test_the_worker_job_on_a_manual_paper_builds_no_provider(
    db: TestDatabase, database: Database, alice: MemberViewer, monkeypatch: pytest.MonkeyPatch
) -> None:
    item = _matched(database, alice, FakeJobQueue().enqueue, "10.1/worker-manual")
    execute(db, "UPDATE paper SET origin = 'manual' WHERE id = %s", _paper_of(db, item))
    queue = FakeJobQueue()
    func, built, _strategy = _worker_task(db, monkeypatch, queue)

    func(upload_item_id=str(item))

    assert built == []
    assert queue.queued == []


def _checked_item_replaced(
    logs: Sequence[Mapping[str, Any]], item: uuid.UUID
) -> list[dict[str, Any]]:
    """整段日誌（每一行、每一個欄位都留著），只把已經核對過的 `upload_item_id`（等於 `item`）換成
    `<item>`；其他值（含別的 UUID、時間）照原樣。"""
    return [
        {
            key: ("<item>" if key == "upload_item_id" and value == str(item) else value)
            for key, value in entry.items()
        }
        for entry in logs
    ]


def _ai_job(db: TestDatabase) -> tuple[str, int] | None:
    with psycopg.connect(db.admin_url, autocommit=True) as connection:
        rows = connection.execute(
            "SELECT status::text, attempts FROM procrastinate_jobs WHERE task_name = %s",
            (PROCESS_IMPORTED_PAPER.name,),
        ).fetchall()
    if not rows:
        return None
    ((status, attempts),) = rows
    return str(status), int(attempts)


def _through_the_real_worker(
    db: TestDatabase, item: uuid.UUID, func: Callable[..., None]
) -> list[tuple[bool, str | None]]:
    """真的 Procrastinate worker 跑 worker 登記的那一個工作函式（`func.__wrapped__`）一次：重試策略
    照 `register_job`（這裡重試 1 次、等 1 秒，只為了測試快）。回每一次執行的（是不是最後一次,
    丟出的例外類別）。工作一到 succeeded／failed 就停（不等湊滿次數；提早結束由呼叫端的斷言馬上
    報出來）。"""
    inner: Callable[..., None] = func.__wrapped__  # type: ignore[attr-defined]
    seen: list[tuple[bool, str | None]] = []

    def process_imported_paper_job(upload_item_id: uuid.UUID) -> None:
        final = is_final_attempt()
        try:
            inner(upload_item_id=upload_item_id)
        except BaseException as exc:
            seen.append((final, type(exc).__name__))
            raise
        seen.append((final, None))

    job_app = create_job_app(db.app_url, max_connections=2, connect_timeout=5)
    register_job(
        job_app.app, PROCESS_IMPORTED_PAPER, process_imported_paper_job, max_retries=1, retry_wait=1
    )
    with job_app.opened() as app:
        assert defer_job(app, PROCESS_IMPORTED_PAPER, {"upload_item_id": item}) is True
    settings = Settings.model_validate({"database_url": db.app_url, "worker_concurrency": 1})
    # 重試排在 1 秒之後；worker 預設每 5 秒才再找一次到期的工作，改成 0.1 秒只是讓測試快一點。
    options: dict[str, Any] = {**worker_options(settings), "fetch_job_polling_interval": 0.1}

    async def run_worker_until_done() -> None:
        async with job_app.opened_async() as app:
            worker = asyncio.create_task(app.run_worker_async(**options))
            deadline = time.monotonic() + 60
            # 工作一結束（succeeded／failed）就停：每一次執行在工作函式裡就記下了，比狀態先寫。
            while (_ai_job(db) or ("todo", 0))[0] not in ("succeeded", "failed"):
                assert time.monotonic() < deadline, (seen, _ai_job(db))
                assert not worker.done(), worker
                await asyncio.sleep(0.1)
            worker.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await worker

    asyncio.run(run_worker_until_done())
    return seen


def test_through_the_real_worker_a_transient_failure_retries_once_then_stops_quietly(
    db: TestDatabase, database: Database, alice: MemberViewer, monkeypatch: pytest.MonkeyPatch
) -> None:
    # 真的 Procrastinate worker 跑 worker 登記的那一個工作函式（`register_tasks` 組的，provider
    # 換成假的；中文重點每次都逾時）。第一次不是最後一次 → 丟 `ImportedPaperRetryError`、工作層
    # 重排；第二次是最後一次 → 停下、不丟，工作記成 succeeded。兩次都建了 provider、做完都關掉。
    item = _matched(database, alice, FakeJobQueue().enqueue, "10.1/real-worker")
    replies = good_replies()
    replies[LlmTask.ZH_SUMMARY] = LlmTimeoutError("逾時")
    func, built, _strategy = _worker_task(db, monkeypatch, FakeJobQueue(), replies=replies)

    seen = _through_the_real_worker(db, item, func)

    assert seen == [(False, "ImportedPaperRetryError"), (True, None)]
    assert _ai_job(db) == ("succeeded", 2)
    assert len(built) == 2
    assert all(provider.closed for provider in built)
    assert [provider.calls[LlmTask.ZH_SUMMARY] for provider in built] == [1, 1]
    assert sum(provider.total_calls for provider in built) == 4  # 第二次只重送中文重點


def test_through_the_real_worker_a_database_error_is_retried_without_the_paper_id_in_the_logs(
    db: TestDatabase,
    database: Database,
    alice: MemberViewer,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    # 服務第一次丟真的資料庫例外（PostgreSQL 丟的 `UniqueViolation`，DETAIL 帶這篇的論文 ID，和
    # 唯一鍵衝突時的寫法一樣）。Procrastinate 記失敗時把例外（含 traceback）和工作參數（上傳項目
    # ID）印在同一行：工作層換成只帶錯誤類別的例外，所以 Procrastinate（標準 logging）與 structlog
    # 的日誌裡都沒有論文 ID；工作照樣重試，第二次做完。
    item = _matched(database, alice, FakeJobQueue().enqueue, "10.1/db-error")
    paper = _paper_of(db, item)
    func, built, _strategy = _worker_task(db, monkeypatch, FakeJobQueue())
    raised: list[str] = []

    def classify_failing_once(*args: Any, **kwargs: Any) -> Any:
        if not raised:
            try:
                with psycopg.connect(db.admin_url, autocommit=True) as connection:
                    connection.execute(
                        "DO $$ BEGIN RAISE unique_violation USING"
                        " MESSAGE = 'duplicate key value violates unique constraint',"
                        f" DETAIL = 'Key (paper_id)=({paper}) already exists.'; END $$"
                    )
            except psycopg.Error as exc:
                raised.append(str(exc))
                raise
        return run_classification(*args, **kwargs)

    monkeypatch.setattr(imported_paper_ai, "run_classification", classify_failing_once)
    caplog.set_level(logging.DEBUG)

    with capture_logs() as logs:
        seen = _through_the_real_worker(db, item, func)

    # 原本的例外訊息真的帶論文 ID（不然這條測試什麼都沒驗到）。
    [message] = raised
    assert str(paper) in message
    # 先看日誌：Procrastinate（標準 logging，含 traceback 與每一筆的附加欄位）、structlog 都沒有
    # 論文 ID 與原本的 DETAIL。
    text = "\n".join(
        [caplog.text, *(repr(record.__dict__) for record in caplog.records), repr(logs)]
    )
    assert str(paper) not in text
    assert "already exists" not in text
    # Procrastinate 真的記了那一次失敗（例外與 traceback 在同一行、帶上傳項目 ID），只有錯誤類別。
    [failed] = [record for record in caplog.records if "Error, to retry" in record.getMessage()]
    assert str(item) in failed.getMessage()
    assert failed.exc_info is not None
    assert str(failed.exc_info[1]) == "上傳的新論文 AI 處理失敗（UniqueViolation）"
    # 不串原例外：`raise … from None` 只把 `__suppress_context__` 設成真，`__context__` 還留著
    # 原例外。
    error = failed.exc_info[1]
    assert error is not None
    assert error.__cause__ is None
    assert error.__context__ is None
    assert "UniqueViolation" in caplog.text
    # 工作照樣重試，第二次做完。
    assert seen == [(False, "ImportedPaperJobError"), (True, None)]
    assert _ai_job(db) == ("succeeded", 2)
    assert len(built) == 2
    assert _runs(db, paper) == [(task.value, "interactive", "succeeded") for task in THREE]


def test_logs_from_a_first_import_and_a_known_skip_look_the_same(
    db: TestDatabase, database: Database, alice: MemberViewer, bob: MemberViewer
) -> None:
    # 工作執行期間的**整段**日誌（不只這個模組的那幾行：閘門、預算、服務的也算）不分「全部新做」
    # 與「全部略過」（看不出之前有沒有人處理過這一篇）；只扣掉每次不同的 ID 與時間。
    first = _matched(database, bob, FakeJobQueue().enqueue, "10.1/look")
    with capture_logs() as first_logs:
        first_run = _process(database, SchemaReplyProvider(good_replies()), first)
    second = _matched(database, alice, FakeJobQueue().enqueue, "10.1/look")
    with capture_logs() as second_logs:
        second_run = _process(database, SchemaReplyProvider(good_replies()), second)

    assert first_run.tasks == tuple((task, GatewayOutcome.ACTIVE) for task in THREE)
    assert second_run.tasks == tuple((task, GatewayOutcome.SKIPPED) for task in THREE)
    # 先核對每一行的 `upload_item_id` 是那一次的上傳項目（不是論文 ID 或別的），再只把這些已核對
    # 的值換掉；其餘的 UUID 還在，下面整段比對時不同就會不一樣。
    for logs, item in ((first_logs, first), (second_logs, second)):
        assert logs, item
        assert all(entry.get("upload_item_id") == str(item) for entry in logs), logs
    assert (
        _checked_item_replaced(first_logs, first)
        == _checked_item_replaced(second_logs, second)
        == [
            {
                "event": "上傳的新論文：AI 處理問過閘門",
                "upload_item_id": "<item>",
                "log_level": "info",
            }
        ]
    )
