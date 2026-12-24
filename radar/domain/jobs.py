"""背景工作的清單：每個工作屬於哪一條佇列、有沒有排程（AD-14、AD-15、ADR-0004、ADR-0019）。

新增工作的 Story 在 `JOBS` 加一列；有排程的另外在 `deploy/crontab` 加一行
`radar enqueue <排程名稱>`，並在設定加這個排程的心跳網址（`RADAR_HEARTBEAT_URL_<排程名稱>`）。
架構測試檢查 crontab、`JOBS` 與 worker 登記的工作三者一致。
"""

import re
import uuid
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from enum import StrEnum


class Queue(StrEnum):
    """四條佇列（ADR-0004 決定第 6 點）。"""

    INGEST = "ingest"
    AI = "ai"
    PDF = "pdf"
    MAINTENANCE = "maintenance"


# `pdf` 佇列的工作排入時一律帶這把鎖：帶同一把鎖的工作同時只跑一個（解析 PDF 最吃記憶體）。
PDF_LOCK = "pdf"

# worker 每隔幾秒向資料庫報一次「我還活著」；超過 `worker_stalled_seconds` 沒報到的 worker，
# 它手上「執行中」的工作由 sweep 重試（Procrastinate 的 stalled job）。
WORKER_HEARTBEAT_SECONDS = 10

# 工作名稱：動詞_名詞（Conventions「背景工作命名」）；排程名稱：小寫加連字號（crontab 與心跳用）。
_JOB_NAME = re.compile(r"[a-z][a-z0-9_]*")
_SCHEDULE_NAME = re.compile(r"[a-z][a-z0-9-]*")
# 工作參數只有 ID：名稱一律 `*_id`。
_ID_PARAMETER = re.compile(r"[a-z][a-z0-9_]*_id")


@dataclass(frozen=True)
class JobSpec:
    """一個背景工作。`schedule` 是 cron 用的排程名稱（也是心跳的檢查名稱），沒有排程的是 None。

    `lock`：排入時帶的佇列鎖（帶同一把鎖的工作同時只跑一個），沒有是 None。`pdf` 佇列的工作
    不能另設，一律用 `PDF_LOCK`（由 `adapters/jobs.defer_job` 帶上）。

    `retry_when_stalled`：worker 不在了（被砍、重開）而停在「執行中」時，sweep 要不要把它改回排隊。
    False 的工作改成 failed、不再排（例如每晚備份：寧可少一晚，也不要在記憶體不夠時一直重跑）。

    `priority`：排入時帶的優先序（Procrastinate 的 `priority`：數字大的先做，同樣大的照排入順序）。
    預設 0；小於 0 的工作在 worker 有空位時讓其他工作先做（例如上傳的新論文一篇一個的 AI 處理，
    一次排很多篇時不擋住每週 Batch 的送出與匯入）。重試、卡住後重排都沿用排入時的優先序。
    """

    name: str
    queue: Queue
    schedule: str | None = None
    lock: str | None = None
    retry_when_stalled: bool = True
    priority: int = 0

    def __post_init__(self) -> None:
        if not _JOB_NAME.fullmatch(self.name):
            raise ValueError(f"工作名稱只能是小寫英文、數字與底線：{self.name!r}")
        if self.schedule is not None and not _SCHEDULE_NAME.fullmatch(self.schedule):
            raise ValueError(f"排程名稱只能是小寫英文、數字與連字號：{self.schedule!r}")
        if self.lock is not None:
            if not isinstance(self.lock, str) or not self.lock:
                raise ValueError(f"鎖的名稱要是非空字串：{self.lock!r}")
            if self.queue is Queue.PDF:
                raise ValueError(f"pdf 佇列的工作一律用 {PDF_LOCK!r} 這把鎖，不能另設：{self.name}")
        if type(self.priority) is not int:
            raise ValueError(f"優先序要是整數：{self.priority!r}")

    @property
    def check(self) -> str:
        """心跳的檢查名稱（就是排程名稱，一個排程一個心跳）。

        Raises:
            ValueError: 這個工作沒有排程，也就沒有心跳。
        """
        if self.schedule is None:
            raise ValueError(f"工作 {self.name} 沒有排程，沒有心跳的檢查名稱")
        return self.schedule


# 把卡住的狀態列與卡住的工作重新排入（ADR-0004 決定第 9 點）。
SWEEP = JobSpec("sweep", Queue.MAINTENANCE, schedule="sweep")

# 每週更新（ADR-0004 決定第 2、5 點、ADR-0025）：cron 排入的 `weekly_update` 寫（或找到）那筆
# `fetching` 的 `weekly_run`、交易結束後排入 `run_weekly_update(weekly_run_id)`；後者逐本、逐頁
# 推進。`run_weekly_update` 帶 `weekly_update` 這把鎖，同時只跑一個（手動再排、sweep 補排時，
# 第二個等第一個做完，接著只會看到已抓完的進度）。
WEEKLY_UPDATE = JobSpec("weekly_update", Queue.INGEST, schedule="weekly-update")
RUN_WEEKLY_UPDATE = JobSpec("run_weekly_update", Queue.INGEST, lock="weekly_update")

# 向量化（Story 2.8、AD-12、ADR-0040）：每週更新發佈快照、commit 之後排入（沒有參數、沒有排程）。
# 工作本身照 `plan_for` 找出還沒有向量或輸入變了的論文，一批一批做到完或到今天的額度比例為止；
# 帶 `embed_papers` 這把鎖，同時只跑一個（和 `radar embeddings backfill` 之間靠 `derivation_run`
# 的 running 唯一索引避免重送同一篇）。
EMBED_PAPERS = JobSpec("embed_papers", Queue.AI, lock="embed_papers")

# Batch（Story 2.9、ADR-0041）：每週更新發佈快照、commit 之後，在向量化之後排入
# `plan_llm_batches(weekly_run_id)`：照 `plan_for` 與 `should_run` 把 AI 工作排成一個個
# `batch_submission`（帶 `plan_llm_batches` 這把鎖，同時只跑一個；兩個同時跑也靠資料層擋）。
# 每建好一批排入 `submit_llm_batch(batch_submission_id)`（帶 `llm_batches` 這把鎖、不重試：
# batch create 沒有冪等鍵）；停在 `queued`／`submitting` 的由 sweep 補排。
PLAN_LLM_BATCHES = JobSpec("plan_llm_batches", Queue.AI, lock="plan_llm_batches")
SUBMIT_LLM_BATCH = JobSpec("submit_llm_batch", Queue.AI, lock="llm_batches")

# Batch 結果（Story 2.11、ADR-0043）：cron 每 15 分鐘排入 `poll_batches`，查 `submitted`／`ended`
# 的批次、匯入已結束的（和 `radar batches poll`／`wait` 共用 `poll_llm_batches`）。帶
# `poll_batches` 這把鎖，同時只跑一個；兩個同時匯入也靠資料層擋（唯一索引、條件式更新）。
# 沒有錯誤、沒有 `needs_attention` 的批次、也沒有等接續的論文（AI 結果已付費、還沒寫進去）才送
# `poll-batches` 心跳。
POLL_BATCHES = JobSpec("poll_batches", Queue.AI, schedule="poll-batches", lock="poll_batches")

# 示範站匯出（Story 3.7、AD-14、AD-20、ADR-0061、ADR-0086）：cron 每週台北週二 04:13 排入
# `weekly_demo_export`，為最新已發佈的快照新增一筆匯出、在同一個工作裡做完（寫 `preview/`，
# `RADAR_DEMO_PUBLISH` 開著時再傳到公開站）。`run_demo_export(demo_export_id)` 接手停在
# `queued`／`running` 太久的那一筆，只有 sweep 會排入它；`radar export-demo` 直接在 CLI 裡做、
# 不經佇列。兩個工作帶同一把 `demo_export` 鎖，同時只跑一個。三條路都用 `demo-export` 心跳，
# 這一次真的完成發佈才送（`services/demo_schedule.py`）。
WEEKLY_DEMO_EXPORT = JobSpec(
    "weekly_demo_export", Queue.MAINTENANCE, schedule="demo-export", lock="demo_export"
)
RUN_DEMO_EXPORT = JobSpec("run_demo_export", Queue.MAINTENANCE, lock="demo_export")

# 每晚備份（Story 7.5 拆出的那一段、ADR-0051、ADR-0073）：cron 每天台北 02:00 排入
# `backup_database`，做 `radar backup` 的預設模式（含成員資料，不是 `--shared-only`），
# 加密串流上傳到物件儲存的 `backup/`，成功才送 `backup` 心跳。帶 `backup` 這把鎖，同時只跑一個；
# 不重試（工作失敗與 worker 不在了都不重跑，等下一晚、由心跳的「該報到沒報到」通知 Kevin）。
BACKUP_DATABASE = JobSpec(
    "backup_database",
    Queue.MAINTENANCE,
    schedule="backup",
    lock="backup",
    retry_when_stalled=False,
)

# 辨認上傳的 PDF（Story 6.2、6.3、ADR-0013「傳到一半的檔案」第 4 點、ADR-0078）：api 收好一份、
# 寫好紀錄（勾了聲明的另外搬好）之後排入 `identify_upload(upload_item_id)`；停在 `received` 太久的
# 由 sweep 補排。`pdf` 佇列，一律帶 `PDF_LOCK`（同時只讀一份）。服務只做到「讀前幾頁、存 DOI／
# 標題／頁數」，狀態留在 `identifying`；讀好了（或補排時發現已經讀過）由同一個工作接著排入
# `match_upload`（Story 6.4）。停在 `identifying` 太久的也由 sweep 排這個工作當入口（看頁數決定讀檔
# 還是排對論文）。
IDENTIFY_UPLOAD = JobSpec("identify_upload", Queue.PDF)

# 對論文（Story 6.4、ADR-0013「2026-12-17 補」）：用讀出的 DOI 查資料庫、OpenAlex、Crossref，或用標
# 題比對，再把項目改成對到、等確認、手動處理或稍後再查。放 `ingest` 佇列（等外部服務時不佔 `pdf` 佇
# 列的鎖），帶 `match_upload` 這把鎖、同時只跑一個：worker 同時跑兩個工作，所以另一個位置一定留給每
# 週更新或讀 PDF；Crossref「同時一個請求」也靠它（ADR-0082）。停在 `lookup_deferred` 一小時的由
# sweep 補排。
MATCH_UPLOAD = JobSpec("match_upload", Queue.INGEST, lock="match_upload")

# 上傳的新論文馬上做 AI（Story 6.4c、ADR-0015「2026-12-18 補」）：`match_upload` 經外部查到、
# 寫進資料庫而對到的那一項，交易完成後排入 `process_imported_paper(upload_item_id)`：照 `plan_for`
# 用互動呼叫做中文重點、分類、研究模型，再排入 `embed_papers` 做向量。參數是上傳項目 ID、不是
# 論文 ID：Procrastinate 的日誌會印工作參數，上傳這條路的日誌不記論文 ID（PR 1 定的規則）。
# `ai` 佇列、帶 `process_imported_paper` 這把鎖（同時只跑一篇）；優先序 -1：一次傳 100 篇時一篇
# 一個工作，每做完一篇 worker 先挑優先序 0 的工作（每週 Batch 的規劃、送出、匯入），不讓它們排在
# 100 篇後面。沒做完的由每週更新的 Batch 規劃補（它掃全部論文），所以沒有 sweep 那一條。
PROCESS_IMPORTED_PAPER = JobSpec(
    "process_imported_paper", Queue.AI, lock="process_imported_paper", priority=-1
)

# 定時清理上傳的 PDF（Story 6.6、ADR-0013「保存的 PDF」第 6 點、「三道防線」、「保留 7 天」）：
# cron 每 15 分鐘排入 `purge_tmp`（2、17、32、47 分，和其他排程錯開）。清暫存區放滿 60 分鐘的、
# 中止沒完成的分段上傳、保留期到了的標成 `expired`、補刪 `pdf/` 底下沒人要的。帶 `purge_tmp`
# 這把鎖，同時只跑一個。有物件刪不掉、或 `pdf/` 沒人要的太多而整輪不清時不送 `purge-tmp` 心跳。
PURGE_TMP = JobSpec("purge_tmp", Queue.MAINTENANCE, schedule="purge-tmp", lock="purge_tmp")

JOBS: tuple[JobSpec, ...] = (
    SWEEP,
    WEEKLY_UPDATE,
    RUN_WEEKLY_UPDATE,
    EMBED_PAPERS,
    PLAN_LLM_BATCHES,
    SUBMIT_LLM_BATCH,
    POLL_BATCHES,
    WEEKLY_DEMO_EXPORT,
    RUN_DEMO_EXPORT,
    BACKUP_DATABASE,
    IDENTIFY_UPLOAD,
    MATCH_UPLOAD,
    PROCESS_IMPORTED_PAPER,
    PURGE_TMP,
)


def jobs_never_retried_when_stalled() -> frozenset[str]:
    """worker 不在了也不重排的工作名稱（`retry_when_stalled` 是 False 的；sweep 改成 failed）。"""
    return frozenset(job.name for job in JOBS if not job.retry_when_stalled)


# 排入一個工作：（工作, 參數）→ True＝新排入；False＝同一件事已經在排隊，沒有再排一筆。
# 參數只有 ID（名稱 `*_id`、值是 UUID）。
# 真實的函式在 `radar/adapters/jobs/`，替身在 `radar/adapters/fake/`。
type Enqueue = Callable[[JobSpec, Mapping[str, uuid.UUID]], bool]


class UnknownJobError(Exception):
    """不認得的工作或排程名稱。`available` 是可以用的名稱。"""

    def __init__(self, name: str, available: list[str]) -> None:
        self.name = name
        self.available = available
        super().__init__(f"不認得的工作：{name!r}（可用：{'、'.join(available)}）")


def scheduled_jobs() -> list[JobSpec]:
    """有排程的工作，依排程名稱排序。"""
    return sorted((job for job in JOBS if job.schedule is not None), key=lambda job: job.check)


def find_scheduled_job(schedule: str) -> JobSpec:
    """用排程名稱找工作（`radar enqueue <排程名稱>`）。

    Raises:
        UnknownJobError: 沒有這個排程。
    """
    jobs = scheduled_jobs()
    for job in jobs:
        if job.schedule == schedule:
            return job
    raise UnknownJobError(schedule, [job.check for job in jobs])


def find_job(name: str) -> JobSpec:
    """用工作名稱找工作。

    Raises:
        UnknownJobError: 沒有這個工作。
    """
    for job in JOBS:
        if job.name == name:
            return job
    raise UnknownJobError(name, sorted(job.name for job in JOBS))


def is_id_parameter(name: str) -> bool:
    """工作參數的名稱是不是 `*_id`（小寫英文、數字與底線）。"""
    return _ID_PARAMETER.fullmatch(name) is not None


def check_job_ids(ids: Mapping[str, object]) -> None:
    """工作參數只有 ID：名稱是 `*_id`、值是 UUID；不符就丟 `ValueError`。"""
    for key, value in ids.items():
        if not is_id_parameter(key):
            raise ValueError(f"工作參數名稱要是 *_id：{key!r}")
        if not isinstance(value, uuid.UUID):
            raise ValueError(f"工作參數 {key} 要是 UUID（現在是 {type(value).__name__}）")


def queueing_lock(job: JobSpec, ids: Mapping[str, uuid.UUID]) -> str:
    """排隊鎖：同一件事在排隊中只會有一筆。沒有參數是 `<工作>`，有參數是 `<工作>:<ID…>`
    （依參數名稱排序，和傳入順序無關）。
    """
    check_job_ids(ids)
    if not ids:
        return job.name
    return ":".join([job.name, *(str(ids[key]) for key in sorted(ids))])
