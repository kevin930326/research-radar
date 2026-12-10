"""`sweep` 的登記清單：哪張狀態表停在哪個狀態太久要重新排入哪個工作（AD-14、ADR-0004 決定第 9 點）。

新增狀態表的 Story 必須在 `SWEEP_REGISTRY` 加一列，否則架構測試失敗
（資料庫裡有 `status` 欄的表，不是在清單裡，就是在例外清單裡寫明理由）。
重新排入時工作的參數是 `<表名>_id`，值是那一列的 `id`。

登記一張表時，後面的 Story 必須做到：
- `time_column` 是 NOT NULL（時間是 NULL 的列永遠不會被找到）。
- 表的 `id` 是 UUID（工作參數只收 UUID）。
- `stuck_after` 要比工作最長的執行時間加上所有重試的等待還長：排隊鎖只擋「排隊中」的同一件事，
  工作還在「執行中」時，那一列會被再排一次。
- 工作最後放棄（failed）時，要把那一列移出 `start_status`；否則每次 sweep 都會再排一次。
- 工作登記的參數剛好是 `id_parameter`（架構測試檢查）。
"""

import re
from dataclasses import dataclass
from datetime import timedelta

from radar.domain.jobs import (
    IDENTIFY_UPLOAD,
    RUN_DEMO_EXPORT,
    RUN_WEEKLY_UPDATE,
    SUBMIT_LLM_BATCH,
    JobSpec,
)
from radar.domain.llm_batches import QUEUED_STUCK_AFTER, SUBMITTING_STALE_AFTER

# 表名與欄名直接組進 SQL，所以只收小寫識別字（PostgreSQL 的名稱上限 63 個字元）；
# 開頭要是英文字母，`<表名>_id` 才會是合法的工作參數名稱。
_IDENTIFIER = re.compile(r"[a-z][a-z0-9_]{0,62}")

# 示範站匯出停在排隊中、執行中多久算卡住（Story 3.7）。
DEMO_EXPORT_QUEUED_STUCK = timedelta(hours=1)
DEMO_EXPORT_RUNNING_STUCK = timedelta(hours=6)

# 上傳的項目停在 `received` 多久算卡住（Story 6.2、ADR-0078）。
UPLOAD_RECEIVED_STUCK = timedelta(minutes=30)

# 一張表一次最多重新排入幾列；剩下的下一輪（15 分鐘後）再排。
SWEEP_BATCH_LIMIT = 500


@dataclass(frozen=True)
class SweepEntry:
    """一張狀態表的掃描規則：`status_column` 是 `start_status`、而且 `time_column` 早於
    「現在減 `stuck_after`」的列，重新排入 `job`。

    登記時要符合模組說明列的條件（`time_column` NOT NULL、`id` 是 UUID、`stuck_after`
    夠長、工作放棄時把列移出 `start_status`）。
    """

    table: str
    status_column: str
    start_status: str
    time_column: str
    job: JobSpec
    stuck_after: timedelta

    def __post_init__(self) -> None:
        for label, name in (
            ("表名", self.table),
            ("狀態欄", self.status_column),
            ("時間欄", self.time_column),
        ):
            if not _IDENTIFIER.fullmatch(name):
                raise ValueError(f"{label}只能是小寫識別字：{name!r}")
        if not self.start_status:
            raise ValueError("起始狀態不能是空字串")
        if self.stuck_after <= timedelta(0):
            raise ValueError("多久算卡住要大於 0")

    @property
    def id_parameter(self) -> str:
        """重新排入時工作的參數名稱。"""
        return f"{self.table}_id"


# 之後的狀態表由各自的 Story 加進來。
SWEEP_REGISTRY: tuple[SweepEntry, ...] = (
    # 每週更新（Story 1.8、ADR-0025）：`updated_at` 每抓完一頁、額度停下、失敗時都更新，活著的
    # 工作通常不會被當成卡住（一頁平常幾秒）。最壞時（物件存取每次都照 `Retry-After` 等到上限、
    # 重試用完）一頁可能超過 2 小時，sweep 會多排一筆；但佇列鎖讓它等前一筆做完、接著看到已保存
    # 的進度，不會兩個同時抓（ADR-0025 理由 4）。
    # 失敗會累計（跨工作重試、sweep 補排、下一週 cron 接著同一筆）；到上限
    # （`weekly_update_max_failures`）那一筆改成 `failed`、移出 `fetching`，sweep 不再補排
    # （Story 1.11、ADR-0028）。額度停下不算失敗，仍是 `fetching`，每 2 小時補排一次接著抓。
    SweepEntry(
        "weekly_run", "status", "fetching", "updated_at", RUN_WEEKLY_UPDATE, timedelta(hours=2)
    ),
    # Batch 送出（Story 2.9、ADR-0041）。`queued`：429 退回、排入送出失敗、建 provider 時設定錯
    # （`ConfigError`）留著的列，1 小時後補排送出。送出工作會先把列改走 `queued`（`submitting`），
    # 工作還在跑時被再排一次也只會搶輸、不做事。
    SweepEntry(
        "batch_submission",
        "status",
        "queued",
        "updated_at",
        SUBMIT_LLM_BATCH,
        QUEUED_STUCK_AFTER,
    ),
    # `submitting` 而且沒有 batch ID 超過 `SUBMITTING_STALE_AFTER`：送出的工作已經不在（送出不重試，
    # 最久約一次 `RADAR_ANTHROPIC_TIMEOUT`）。補排的送出工作只把它標 `needs_attention`、不重送
    # （移出 `submitting`，sweep 不再補排）。
    SweepEntry(
        "batch_submission",
        "status",
        "submitting",
        "updated_at",
        SUBMIT_LLM_BATCH,
        SUBMITTING_STALE_AFTER,
    ),
    # 示範站匯出（Story 3.7、AD-14 第 264 行）。`queued`：`radar export-demo` 建好列、還沒開始就中斷
    # 的，1 小時後交給 worker 做。`running`：做到一半行程不在了的（一次匯出約一萬篇、平常幾分鐘），
    # 6 小時後再排一次；匯出工作不管成功失敗最後都把列改成 `succeeded`／`failed`（移出起始狀態）。
    # 工作帶 `demo_export` 這把鎖，同時只跑一個。
    SweepEntry(
        "demo_export", "status", "queued", "updated_at", RUN_DEMO_EXPORT, DEMO_EXPORT_QUEUED_STUCK
    ),
    SweepEntry(
        "demo_export", "status", "running", "updated_at", RUN_DEMO_EXPORT, DEMO_EXPORT_RUNNING_STUCK
    ),
    # 上傳的項目（Story 6.2、ADR-0013「傳到一半的檔案」第 4 點、ADR-0078）：api 寫好紀錄、還沒排入
    # 就當掉的，停在 `received`。`status_changed_at` 每次改狀態都更新、NOT NULL（遷移 0028）。
    # 辨認工作一開始就把項目改成 `identifying`（移出起始狀態），所以「執行中被再排一次」只會發生在
    # 工作剛開始、還在補搬的那一小段。工作最長：補搬的複製、刪暫存，加上把 PDF 下載到本機（50 MB）
    # 再交給子行程讀（30 秒）；物件儲存每個請求最多重試 3 次、每次連線與讀取各有逾時、照
    # `Retry-After` 最多等 30 秒，所以一次約 3～4 分鐘；工作層重試 3 次、等 30＋60＋90 秒，合計約
    # 15～20 分鐘，30 分鐘比它長。收檔那一側（api）寫好紀錄之後的複製、記 `stored_at`、刪暫存、排入
    # 都在同一個請求裡做完（幾秒到一分鐘），不會被當成卡住。`pdf` 佇列排隊中的同一項由排隊鎖擋住，
    # 不會多排；執行中的再排一次，工作開頭會看狀態，已經不是 `received` 的不做。
    # 補排的工作找不到暫存檔（勾了聲明而 `stored_at` 空的、或沒勾聲明的）會把項目標成 `expired`，
    # 移出 `received`。限制：物件儲存一直連不上時同一項每 30 分鐘被補排一次，直到 6.6 的清理。
    # `identifying` 卡住的補排留給 6.4（那時工作才有終點；現在登記會讓讀好的項目每一輪都被重讀）。
    SweepEntry(
        "upload_item",
        "status",
        "received",
        "status_changed_at",
        IDENTIFY_UPLOAD,
        UPLOAD_RECEIVED_STUCK,
    ),
)
