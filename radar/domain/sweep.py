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
    MATCH_UPLOAD,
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

# 上傳的項目停在 `identifying` 多久算卡住（Story 6.4）。要比兩個工作最長的執行時間加全部重試都長：
# - 讀檔（`identify_upload`）：約 15～20 分鐘（見下面 `received` 那一列的算式）。
# - 對論文（`match_upload`）一次最久：OpenAlex 5 次嘗試 × 逾時 30 秒＋4 次等待 × `Retry-After` 上限
#   120 秒 ＝ 630 秒；OpenAlex 回「沒有」才問 Crossref：4 × 20 ＋ 3 × 120 ＝ 440 秒；Crossref 上一次
#   留下的 `Retry-After` 最多再等 120 秒；合計約 1,190 秒（約 20 分鐘），資料庫幾秒。
# - 工作層重試 3 次（`job_max_retries`）、等 30＋60＋90 秒：4 × 20 分鐘 ＋ 3 分鐘 ≈ 83 分鐘。
# 2 小時比它長。
# 排隊等待不算卡住，但 `status_changed_at` 在排隊期間不會變：`match_upload` 同時只跑一個，上傳
# 一多、外部又慢時，排在後面的項目也會在 `identifying` 停超過 2 小時。這一條排的是入口
# `identify_upload`（不是 `match_upload`）：每 15 分鐘對這種項目各排一次，讀過的不重讀、只再排
# `match_upload`，同一項還在排隊就被排隊鎖擋下，所以結果不變，只是白做工（短暫佔 `pdf` 佇列的鎖、
# 呼叫一次刪暫存檔）。副作用：這一項的 `match_upload` 正在執行時，補排的那一筆排得進去；執行中的
# 那一筆結果是 `lookup_deferred` 時，後面那一筆馬上又查一次外部，沒有隔 1 小時（每次補排最多多查
# 一次）。
UPLOAD_IDENTIFYING_STUCK = timedelta(hours=2)

# 外部暫時查不了（`lookup_deferred`）的項目多久再查一次（Story 6.4；預設 1 小時）。工作一開始就把項
# 目改回 `identifying`（移出起始狀態），所以不會在執行中被再排。外部一直連不上時：每一項大約每小時查
# 一次，從收下算起滿 `lookup_give_up_hours`（預設 48）就不再查外部、改用標題比對；額度用完時服務先看
# 用量、一個請求都不送。工作丟例外（資料庫、物件儲存這一側出錯）時每一輪還有工作層的 3 次重試。
# 估算，不是保證——**前提是每一輪最後的收尾交易成功（項目真的改成 `lookup_deferred`、
# `needs_manual` 或 `over_quota`），而且 `match_upload` 排隊不長**：一項大約 48 輪、每輪最多 4 次
# （約 192 次執行；上面 `identifying` 那一條的補排每次最多再多一輪），滿 48 小時之後最後一次重試
# 也出錯就收尾成 `needs_manual`（`not_found`；勾了聲明而放不進配額的是 `over_quota`，交易之後
# 放掉），佔著寬限約
# 48 小時＋1 小時＋一輪 sweep 15 分鐘＋一次工作含重試約 83 分鐘 ≈ 51 小時。前提不成立時：
# - 收尾交易自己也一直失敗（資料庫這一側一直出錯）：項目留在 `identifying`，由上面那一條每 2 小時
#   補排一輪，沒有上限，直到資料庫恢復；這段期間一直佔著寬限。
# - 重試時撞到排隊鎖、提前記成失敗（那一次不是最後一次）：同樣留在 `identifying`、由上面那一條補排。
# - 排隊很長：每一輪往後延，48 小時從收下算起不變，所以問外部的輪數變少、佔著寬限的時間變長。
# （ADR-0013「2026-12-17 補」第 9 點。）
UPLOAD_LOOKUP_RETRY_AFTER = timedelta(hours=1)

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
    SweepEntry(
        "upload_item",
        "status",
        "received",
        "status_changed_at",
        IDENTIFY_UPLOAD,
        UPLOAD_RECEIVED_STUCK,
    ),
    # `identifying`（Story 6.4）：兩種卡住的都排 `identify_upload` 當入口——還沒讀（頁數空的）就讀，
    # 已經讀過就不重讀、直接排 `match_upload`（同一個工作看頁數決定，sweep 不用分兩種）。
    # `match_upload` 成功時把項目移出 `identifying`；出錯時只有工作層最後一次重試才移出（還沒滿放棄
    # 外部的時間改成 `lookup_deferred`，滿了收尾成 `needs_manual`，勾了聲明而放不進配額的是
    # `over_quota`）。會留在這裡等這一條補排的：行程整個不在了、收尾交易自己也失敗（資料庫一直出錯；
    # 沒有上限，見上面 `UPLOAD_LOOKUP_RETRY_AFTER` 那段）、重試撞到排隊鎖而提前記成失敗。
    SweepEntry(
        "upload_item",
        "status",
        "identifying",
        "status_changed_at",
        IDENTIFY_UPLOAD,
        UPLOAD_IDENTIFYING_STUCK,
    ),
    # `lookup_deferred`（Story 6.4）：到了再查的時間就排 `match_upload`。
    SweepEntry(
        "upload_item",
        "status",
        "lookup_deferred",
        "status_changed_at",
        MATCH_UPLOAD,
        UPLOAD_LOOKUP_RETRY_AFTER,
    ),
)
