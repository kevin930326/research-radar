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

import dataclasses
import uuid
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from types import TracebackType
from typing import Any

import psycopg
import pytest
from structlog.testing import capture_logs

import radar.entrypoints.worker.tasks as worker_tasks
from radar.adapters.fake import FakeObjectStore
from radar.adapters.fake.jobs import FakeJobQueue, QueuedJob
from radar.adapters.jobs import create_job_app, defer_job
from radar.domain.ai_outputs import LlmTask
from radar.domain.jobs import EMBED_PAPERS, POLL_BATCHES, PROCESS_IMPORTED_PAPER, JobSpec
from radar.domain.llm import LlmRequest, LlmResult, LlmTimeoutError
from radar.domain.papers import ParsedPaper
from radar.domain.settings import Settings
from radar.domain.viewer import MemberViewer, SystemViewer
from radar.entrypoints.bootstrap import build_worker
from radar.ports import LlmProvider
from radar.repo.db import Database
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
from tests.batch_support import NOW, batch_setup
from tests.database import TestDatabase, migrate
from tests.integration.test_upload_match import (
    FETCHED,
    FakeLookup,
    _found,
    _item,
    _setup,
    _tracked,
)
from tests.integration.upload_support import app_sql, counted_item, new_member
from tests.llm_support import budget_config, execute, insert_ledger, table_counts
from tests.trial_support import (
    BANKING_ABSTRACT,
    BANKING_TITLE,
    Reply,
    SchemaReplyProvider,
    good_replies,
    trial_setup,
)

SYSTEM = SystemViewer()
THREE = (LlmTask.ZH_SUMMARY, LlmTask.CLASSIFY, LlmTask.EXTRACT_MODEL)
ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture
def db(fresh_database: TestDatabase) -> TestDatabase:
    migrate(fresh_database)
    return fresh_database


@pytest.fixture
def database(db: TestDatabase) -> Database:
    return Database(db.app_url, connect_timeout=5, pool_size=6)


@pytest.fixture
def alice(db: TestDatabase) -> MemberViewer:
    return new_member(db, "測試甲")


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
) -> uuid.UUID:
    """這位成員上傳一份讀得到 `doi` 的 PDF，外部查到 `paper`，跑完 `match_upload`；回項目 ID。"""
    store = FakeObjectStore()
    lookup = FakeLookup({doi: _found(paper or _outside(doi))})
    item = _item(database, store, owner, declared=declared, doi=doi, title=BANKING_TITLE)
    setup = dataclasses.replace(_setup(store, lookup), enqueue=queue)
    match_upload(SYSTEM, database, setup, item)
    return item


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
    "case", ["visible", "needs_manual", "needs_confirm", "over_quota", "deferred"]
)
def test_papers_not_written_by_this_upload_are_not_queued(
    db: TestDatabase, database: Database, alice: MemberViewer, case: str
) -> None:
    # 上傳者本來就看得到的（每週更新處理）、沒對到的、超額退回的、稍後再查的：都不排。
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
        counted_item(database, alice, mib=1500)
        declared = True
    elif case == "deferred":
        lookup.results["10.1/case"] = RuntimeError("連不上")
    else:
        title = "x"
    item = _item(database, store, alice, declared=declared, doi=doi, title=title, size=60 * 2**20)
    queue = FakeJobQueue()
    setup = dataclasses.replace(_setup(store, lookup), enqueue=queue.enqueue)

    if case == "deferred":
        with pytest.raises(RuntimeError):
            match_upload(SYSTEM, database, setup, item)
    else:
        outcome = match_upload(SYSTEM, database, setup, item)
        expected = {
            "visible": MatchOutcome.MATCHED,
            "needs_manual": MatchOutcome.NEEDS_MANUAL,
            "needs_confirm": MatchOutcome.NEEDS_CONFIRM,
            "over_quota": MatchOutcome.OVER_QUOTA,
        }[case]
        assert outcome is expected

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


def test_a_used_up_task_budget_defers_only_that_task(
    db: TestDatabase, database: Database, alice: MemberViewer
) -> None:
    other = _tracked(database, "10.1/ledger")
    insert_ledger(db, other, LlmTask.CLASSIFY, "1", NOW)
    item = _matched(database, alice, FakeJobQueue().enqueue, "10.1/task-budget")
    provider = OrderedProvider(good_replies())

    run = _process(database, provider, item, setup=_ai_setup(budget_config(classify="1")))

    assert run.tasks == (
        (LlmTask.ZH_SUMMARY, GatewayOutcome.ACTIVE),
        (LlmTask.CLASSIFY, GatewayOutcome.DEFERRED_BUDGET),
        (LlmTask.EXTRACT_MODEL, GatewayOutcome.ACTIVE),
    )
    assert provider.order == [LlmTask.ZH_SUMMARY, LlmTask.EXTRACT_MODEL]


def test_a_transient_failure_retries_then_stops_and_done_tasks_are_not_paid_again(
    db: TestDatabase, database: Database, alice: MemberViewer
) -> None:
    item = _matched(database, alice, FakeJobQueue().enqueue, "10.1/flaky")
    paper = _paper_of(db, item)
    replies = good_replies()
    replies[LlmTask.ZH_SUMMARY] = LlmTimeoutError("逾時")
    provider = OrderedProvider(replies)

    with pytest.raises(ImportedPaperRetryError) as caught:
        _process(database, provider, item, final_attempt=False)
    assert caught.value.tasks == (LlmTask.ZH_SUMMARY,)
    assert provider.order == list(THREE)

    # 重試也逾時，而這是最後一次：停下、不丟例外；分類與研究模型做好了，不再呼叫。
    run = _process(database, provider, item, final_attempt=True)

    assert run.tasks == (
        (LlmTask.ZH_SUMMARY, GatewayOutcome.TRANSIENT_FAILURE),
        (LlmTask.CLASSIFY, GatewayOutcome.SKIPPED),
        (LlmTask.EXTRACT_MODEL, GatewayOutcome.SKIPPED),
    )
    assert run.gave_up is True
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
    replies = good_replies()
    replies[LlmTask.EXTRACT_MODEL] = LlmTimeoutError("逾時")
    with capture_logs() as logs:
        item = _matched(database, alice, FakeJobQueue().enqueue, "10.1/quiet-log")
        with pytest.raises(ImportedPaperRetryError):
            _process(database, SchemaReplyProvider(replies), item, final_attempt=False)
        _process(database, SchemaReplyProvider(replies), item, final_attempt=True)
    paper = _paper_of(db, item)

    text = repr(logs)
    for secret in (
        str(paper),
        BANKING_TITLE,
        "10.1/quiet-log",
        str(alice.member_id),
        "canary-filename",
    ):
        assert secret not in text
    ours = [entry for entry in logs if str(entry.get("event", "")).startswith("上傳的新論文")]
    assert {key for entry in ours for key in entry} <= {
        "event",
        "log_level",
        "upload_item_id",
        "tasks",
    }
    assert {entry["upload_item_id"] for entry in ours} == {str(item)}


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
    db: TestDatabase, monkeypatch: pytest.MonkeyPatch, queue: FakeJobQueue
) -> tuple[Callable[..., None], list[_ClosingProvider], Any]:
    """worker 登記的那一個工作函式（`build_llm_provider` 換成假的）、建過的 provider、重試策略。"""
    monkeypatch.setenv("RADAR_CONFIG_DIR", str(ROOT / "config"))
    settings = Settings.model_validate({"database_url": db.app_url})
    parts = build_worker(settings, queue_pool_size=1, app_pool_size=1, heartbeat_urls={})
    parts = dataclasses.replace(parts, enqueue=queue.enqueue)
    built: list[_ClosingProvider] = []

    def build(_settings: Settings) -> _ClosingProvider:
        provider = _ClosingProvider(good_replies())
        built.append(provider)
        return provider

    monkeypatch.setattr(worker_tasks, "build_llm_provider", build)
    worker_tasks.register_tasks(parts.job_app.app, parts, settings)
    task = parts.job_app.app.tasks[PROCESS_IMPORTED_PAPER.name]
    func: Callable[..., None] = task.func
    return func, built, task.retry_strategy


def test_the_worker_job_reads_the_settings_builds_and_closes_the_provider(
    db: TestDatabase, database: Database, alice: MemberViewer, monkeypatch: pytest.MonkeyPatch
) -> None:
    item = _matched(database, alice, FakeJobQueue().enqueue, "10.1/worker")
    queue = FakeJobQueue()
    func, built, strategy = _worker_task(db, monkeypatch, queue)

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


def test_logs_from_a_first_import_and_a_known_skip_look_the_same(
    db: TestDatabase, database: Database, alice: MemberViewer, bob: MemberViewer
) -> None:
    # 工作自己的日誌不分「全部新做」與「全部略過」（看不出之前有沒有人處理過這一篇）。
    first = _matched(database, bob, FakeJobQueue().enqueue, "10.1/look")
    with capture_logs() as first_logs:
        _process(database, SchemaReplyProvider(good_replies()), first)
    second = _matched(database, alice, FakeJobQueue().enqueue, "10.1/look")
    with capture_logs() as second_logs:
        _process(database, SchemaReplyProvider(good_replies()), second)

    def ours(logs: Sequence[Mapping[str, Any]], item: uuid.UUID) -> list[dict[str, Any]]:
        return _comparable(
            [entry for entry in logs if str(entry.get("event", "")).startswith("上傳的新論文")],
            item,
        )

    assert (
        ours(first_logs, first)
        == ours(second_logs, second)
        == [{"event": "上傳的新論文：AI 處理問過閘門", "log_level": "info"}]
    )
