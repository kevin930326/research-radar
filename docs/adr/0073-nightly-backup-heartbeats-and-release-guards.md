# ADR-0073：試用主機的每晚備份、四個心跳必填、cron 輸出進系統日誌、換版擋資料庫大版本與遷移前停 worker

- 狀態：提議
- 日期：2026-12-09
- 更新：2026-12-19（試用環境必填的心跳多一個 `RADAR_HEARTBEAT_URL_PURGE_TMP`（`purge-tmp`，Story 6.6），變五個：`release.sh` 的 `REQUIRED_NAMES`、`trial.env.example`、手冊一起改，見 ADR-0013「2026-12-19 補」；下面原文的「四個」不改）
- 2026-12-24：第六個心跳，見 ADR-0086
- 對應：epics Story 7.5（每晚備份那一段拆到這裡做）、AR-49、AR-50、FR-48、NFR-18；程式總審查 12A-M1、
  12A-M2、12A-M3、03-H3；ADR-0004（排程表、心跳一個排程一個）、ADR-0018（遷移；2026-12-08 的更新段）、
  ADR-0019（worker 與佇列、卡住的工作）、ADR-0051（備份與還原指令）、ADR-0070（試用主機）

（編號跳過 0072：留給同時在做的 Story 5.2。）

## 背景

試用主機（ADR-0070）已經放著真實資料，但 `deploy/crontab` 只有 sweep、weekly-update、poll-batches 三條，
**沒有備份**；三個心跳網址在試用環境是選填，手冊還寫「不用的整行刪掉」，所以排程沒跑、跑失敗都沒有人會
知道；cron 的輸出沒有接到任何地方。程式總審查另外找到兩個換版的洞：

- **12A-M2**：`compose.trial.yaml` 的資料卷掛在 `/var/lib/postgresql`，PostgreSQL 18 起的官方映像把資料放在
  `<大版本>/docker` 底下。2026-12-08 在 Mac 上用臨時的專案（`rf1-pgmajor`，資料放暫存資料夾，不是 `radar`
  也不是 `radar-ci`）實測：pg18 映像寫過的資料目錄，換 `postgres:19` 打開會拒絕啟動（偵測到 `18/docker`、
  要先 `pg_upgrade`）。換大版本的結果是「db 起不來、整站停擺」，不是「資料不見」。
- **03-H3**（部分屬實）：`release.sh` 第 4 步遷移時舊版的 worker 還開著，第 6 步才重啟。

Kevin 2026-12-08 決定：把 Story 7.5 的「每晚備份」拆出來現在做（7.5 只剩關假登入、開放試用）；心跳監看服務
用 Healthchecks.io，帳號 Kevin 自己開（AR-49）。

## 考慮過的選項

### 備份工作放哪條佇列、怎麼不重疊

| | 做法 | 好處 | 壞處 |
|---|---|---|---|
| **甲** | `maintenance` 佇列，帶自己的鎖 `backup`（加上預設的排隊鎖 `backup_database`） | 兩次備份不會同時跑（最多一個在跑、一個在排）；sweep 沒有鎖，備份跑的時候照樣拿得到另一格 | worker 並行數是 2（全部佇列共用一個池子，沒有「每條佇列各一格」）：另一格剛好也被長工作（例如每週更新）佔住時，sweep 要等其中一個做完 |
| 乙 | 和 sweep 共用一把鎖 | 備份時不會有任何維護工作同時跑 | 備份跑多久 sweep 就停多久 |
| 丙 | 另開一個 worker 行程只跑備份 | 不和別的工作搶格子 | 多佔記憶體（1 GB 主機，AR-2） |

### worker 在備份途中不在了（被砍、重開）

Procrastinate 判斷「卡住」只看 worker 有沒有每 10 秒報到，不看工作跑了多久（ADR-0019 決定第 6 點）。備份是
同步工作、在另一個執行緒跑，worker 照常報到，所以**正常在跑的備份不會被 sweep 當成卡住**。但 worker 真的不在了
時，sweep 重排卡住的工作用的是全域上限（`RADAR_JOB_MAX_RETRIES`，預設 3），不看各工作自己登記的重試次數，
備份會被重排最多 3 次。

| | 做法 | 壞處 |
|---|---|---|
| **甲** | `JobSpec` 加 `retry_when_stalled`（預設 True），備份設 False：sweep 遇到它直接標成 failed | 多一個欄位 |
| 乙 | 照全域上限重排 | 半夜可能連跑 3 次，正好是記憶體不夠被砍的時候 |
| 丙 | 備份工作自己記「開始過」、第二次進來就不做 | 要多一張表或多一個狀態，ADR-0004 的「工作只把狀態往前推一步」用不上（備份沒有狀態表） |

### 心跳網址在試用環境要不要必填

| | 做法 | 壞處 |
|---|---|---|
| **甲** | 四個都必填：`release.sh` 的 `REQUIRED_NAMES`、`trial.env.example`、手冊一起改；本機的 `.env.radar.example` 照舊選填 | 換版前一定要先建好四個檢查 |
| 乙 | 維持選填 | 忘了填就沒有任何通知，等於沒有監看 |

### cron 的輸出

| | 做法 | 壞處 |
|---|---|---|
| **甲** | 每一行接 `2>&1 \| logger -t radar-cron`，進系統日誌（`journalctl -t radar-cron`） | cron 看到的是 logger 的結果，指令本身失敗 cron 不知道（本來 cron 的失敗也沒有人看，失敗靠心跳發現） |
| 乙 | 用 cron 的 `MAILTO` 寄信 | 主機要另外設寄信 |
| 丙 | 不接 | 失敗的原因只能猜 |

### 換版擋資料庫大版本

| | 做法 | 壞處 |
|---|---|---|
| **甲** | `release.sh` 在動任何容器之前，比對「現在的 db 容器的映像」與「新 compose 檔的 db 映像」（`docker compose config --images db`）的大版本；不同、或任何一邊讀不出就停下；沒有 db 容器、也沒有 `.env`（第一次部署）才放行 | 只看映像名稱，不看資料目錄本身 |
| 乙 | 進 db 容器讀 `PG_VERSION` | db 沒在跑時讀不到；要多開一個容器 |
| 丙 | 不擋，靠手冊 | 換了就整站停擺 |

### 遷移前停 worker

| | 做法 | 壞處 |
|---|---|---|
| **甲** | 第 4 步裡先記下 worker 有沒有在跑、`stop worker`，再遷移；遷移失敗時用 `start`（不重建、還是舊版本的同一個容器）開回，換版前本來就沒在跑的不開 | 換版期間背景工作停幾秒到幾十秒（已經排進佇列的工作留著，worker 起來後照做；這段時間 cron 的排入會失敗，見「取捨」） |
| 乙 | 不停（原本） | 舊版程式在遷移途中讀寫；也可能拿著表的鎖讓遷移等 |

## 決定

1. **每晚備份**（選項甲）：`radar/domain/jobs.py` 加 `BACKUP_DATABASE`（工作名稱 `backup_database`、排程名稱
   `backup`、`maintenance` 佇列、鎖 `backup`、`retry_when_stalled=False`）。worker 的工作做的就是
   `radar backup` 的預設模式（`run_backup(mode=FULL)`，含成員資料、不是 `--shared-only`），用應用程式角色
   （ADR-0051 決定 1）。外殼是 `run_scheduled_job`：上傳完成才送 `backup` 心跳，任何失敗都不送。沒設 age
   公鑰時丟設定錯誤、不備份。錯誤只往上丟 `BackupError`、`ConfigError` 原本的訊息（給人看的句子；工具的輸出已照 ADR-0051
   去掉連線資訊），其他例外只留類別名稱、不串原例外：建物件儲存或備份工具時的是 `AdapterSetupError`，備份途中
   的是 `BackupJobError`（物件儲存與資料庫的錯誤訊息可能帶端點網址或帳號；類別名稱看得出是哪一段出錯，例如
   `ObjectStoreUnavailableError` 是上傳）。
2. **時間**：`deploy/crontab` 加 `0 18 * * * … radar enqueue backup`。主機是 UTC，18:00＝台北 02:00（ADR-0004
   排程表原本寫的時間；Story 7.5 驗收條件的「預設 03:30」是 `[ASSUMPTION]`），和台北週一 03:00 的每週更新錯開。
3. **不重試**：工作層 `max_retries=0`；worker 在備份途中不在了，sweep 標成 failed、不重排（選項甲）。
   寧可少一晚，不要半夜一直重跑把主機記憶體吃光；下一晚的 cron 會再排，沒送出的心跳會通知 Kevin。
4. **串流**：沿用 ADR-0051 決定 5：`pg_dump` 的輸出經 64 KiB 的緩衝交給 age，再用 boto3 分段上傳（每段
   8 MiB、一次一段、不開執行緒），整份備份不進記憶體、不寫暫存檔。
5. **四個心跳網址在試用環境必填**（選項甲）。名稱 `RADAR_HEARTBEAT_URL_{SWEEP,WEEKLY_UPDATE,POLL_BATCHES,BACKUP}`；
   本機開發照舊選填。Healthchecks.io 的四個檢查、週期與寬限時間寫在 `docs/deploy/trial-host.md`「設定心跳監看」。
6. **cron 的輸出進系統日誌**（選項甲）：每一行行尾都是 ` 2>&1 | logger -t radar-cron`，架構測試要求每一行都接
   （之後新加的排程忘了接會擋）。失敗靠心跳沒到發現，logger 只留原因。
7. **擋資料庫大版本**（選項甲）：`release.sh` 第 3 步；訊息指向 `docs/deploy/db-major-upgrade.md`（大綱，還沒
   演練過）。只認兩種完整的映像寫法（`pgvector/pgvector:<版本>-pg<大版本>-<發行版>`、`postgres:<大版本>[.<小版本>][-<發行版>]`，
   可以帶 `docker.io/`），帶 digest 或別的寫法一律當成讀不出、停下。有 `.env`（換過版）卻找不到 db 容器也停下：
   容器被刪了、資料卷多半還在，不能當成第一次部署跳過檢查。試用環境的大版本在架構測試釘成常數 `TRIAL_POSTGRES_MAJOR = 18`，改它要一起改測試與那份手冊。
8. **遷移前停 worker**（選項甲）：放在第 4 步裡面，步驟號不重編。遷移失敗的訊息寫明 worker 開回了沒有
   （「已把換版前的 worker 容器開回（沒換版本）」「換版前 worker 就沒有在跑，沒有開回」「worker 開不回來，請執行 …」）。
   第 4 步開始停 worker、第 6 步還沒重啟之前任何一步失敗，錯誤訊息都多一行「第 4 步停過 worker（或停到一半），
   還沒用新版本重啟」，請 Kevin 用 `docker compose ps worker` 看實際狀態（腳本記的是做到哪一步，不是 worker 的
   實際狀態；`start` 成功之後也沒有等著確認它一直在跑）。
9. **和 ADR-0018 的等鎖上限（2026-12-08 的更新，`RADAR_MIGRATION_LOCK_TIMEOUT` 預設 5 秒）怎麼配合**：先停
   worker，遷移就不會排在 worker 拿著的鎖後面（正在跑的每晚備份也會在 worker 停掉時一起結束、放掉鎖，
   見「取捨」），比較不容易等不到鎖；真的等不到（例如另開視窗手動跑的 `radar backup`、還沒結束的 api 查詢正拿著
   表的鎖）時，遷移 5 秒就整個退回、版本不變，`release.sh` 照第 8 點把舊版 worker 開回，訊息請 Kevin 等那個
   連線結束再重跑。反過來，備份等遷移的鎖最多 1 分鐘（ADR-0051 決定 16 的 `PG_DUMP_LOCK_WAIT_TIMEOUT_MS`），
   等不到就失敗、不送心跳、等下一晚。
10. **12A-M1**：`docs/deploy/migrate-mac-to-trial.md` 第 9 步（刪 Mac 上的真實資料）改成：試用主機第一次每晚
    備份成功、而且用那份備份還原演練過一次之前不要做。

## 理由

- 備份放 `maintenance`、帶自己的鎖：不重疊是鎖本來就保證的事，不用另寫；sweep 不被擋住，卡住的上傳與 AI
  工作照常被補排。
- 卡住不重排：worker 在備份途中不在了，最可能的原因是記憶體不夠被砍，這時候重跑只會再被砍一次。
- 心跳必填：試用主機只有 Kevin 一個人顧，沒有心跳就沒有任何人知道排程停了；換版時擋下比上線後才發現好。
- logger：不用另外設寄信或檔案輪替，`journalctl` 本來就有保存期限。
- 大版本只看映像名稱：這台主機的 db 映像一律寫成 `pgvector/pgvector:<版本>-pg<大版本>-<發行版>`（或官方的
  `postgres:<大版本>…`），只認這兩種完整的寫法，讀不出來就停，錯在「多擋一次」的方向。

## 取捨

- **sweep 可能要等**：worker 並行數 2，備份佔一格；另一格同時被每週更新這類長工作佔住時，sweep 要等其中
  一個做完。備份與每週更新錯開一小時，碰上的機會小。
- **備份開始輸出之後卡住沒有上限**（ADR-0051 已知限制）：`pg_dump` 開始輸出後連線斷了卻沒有斷線訊號時，
  工作會一直佔著一格與 `backup` 鎖，下一晚的備份排得進去但拿不到。心跳會因此一直不到，Kevin 會收到通知；
  要手動 `docker compose restart worker`（之後 sweep 把那筆標成 failed）。之後可以在工作外面加整體時限。
- **換版時背景工作停一下**：第 4 步停 worker 到第 6 步重啟之間，cron 的 `docker compose exec worker …` 會失敗
  （logger 記得到），那一輪排程少一次；sweep、poll-batches 15 分鐘後就會再排。換版時剛好在跑的工作有
  45 秒（`stop_grace_period`）收尾，超過就被砍，由 sweep 照規則處理（備份標成 failed）。
- **logger 讓 cron 看不到失敗**：接受，失敗靠心跳。
- **大版本檢查只看映像名稱**：有人用別的名稱、標籤或 digest（`postgres:18@sha256:…`、`…-pg18-trixie@sha256:…`）
  寫 db 映像時會被擋下，要先改回慣例的寫法。標籤和映像內容不一致（標籤寫 18、內容其實是 19）擋不到；這台主機
  不自己做映像，接受。
- **沒有 `.env`、也沒有 db 容器就當第一次部署**：第一次部署在第 5 步之前失敗、之後又有人刪了 db 容器時，
  留下的資料卷不會被認出來（要讀資料卷才知道，這一輪不做）。
- **有 `.env` 卻沒有 db 容器就停**：Kevin 自己移除過 db 容器（例如 `docker compose down`）之後，換版會停在
  第 3 步，要先照 `db-major-upgrade.md`「找不到 db 容器時」用原本的 compose 檔把 db 起回來。
- **sweep 判斷卡住和實際狀態之間有時間差**（Procrastinate 用心跳判斷失聯本來就有的）：worker 其實還活著、只是
  超過 60 秒沒報到（例如主機被記憶體壓到很慢）時，正在跑的備份會被 sweep 標成 failed、放掉 `backup` 鎖；
  備份本身照跑完、心跳照送。這時只有「已經有下一筆備份在排隊」（備份跑超過一天、或 Kevin 手動排了一筆）才會
  有兩份備份同時跑：鍵不同（帶時間）、不會互蓋，最壞是記憶體多用一份（本機量的峰值約 209 MiB，見「實測」）。
  不另外加資料庫層的互斥鎖。
- **心跳通知有時間窗**：sweep、poll-batches 週期 15 分鐘、寬限 15 分鐘，漏一次、下一次在 30 分鐘內報到就不會
  通知；超過 30 分鐘沒報到才通知。漏一次的原因只能回頭看 `journalctl -t radar-cron`（logger 的標記不分排程，
  看訊息內容分；`docker compose exec` 失敗時印的是 `service "worker" is not running` 這類訊息）。
- **`db-major-upgrade.md` 只有大綱、沒演練過**：真的要換大版本時，先找顧問寫成可以直接貼的步驟、在 Mac 上用
  測試資料演練。
- **真實資料的記憶體峰值還沒量**：本機用測試資料量的結果寫在下面「實測」；主機上的峰值由 Kevin 第一次手動
  觸發備份時用 `docker stats` 看（手冊「設定心跳監看」第 4 點）。

## 這一輪不做

- 從外面打 `/readyz` 的監看、api／worker 的容器健康檢查（Kevin 2026-12-08 的範圍）。
- R2 的 lifecycle（`backup/` 30 天、清掉沒完成的分段上傳）：Kevin 在 Cloudflare 後台手動設（AR-50，手冊第 6 步）。
- 建 Healthchecks.io 的帳號與檢查、改主機上的任何設定：都由 Kevin 照手冊做。

## 實測

2026-12-09 在 Mac 上量一次（測試資料，不是真實資料）：

- **資料**：在測試專用的 PostgreSQL（`radar-ci`）建一個臨時資料庫，灌自己產生的 3,002 篇假論文：每篇有
  約 220 個英文字的摘要、中文摘要、分類、研究模型、1,024 維向量（共 3,001 筆中文摘要、2,998 筆向量、
  12,000 筆推導紀錄），另有兩位假成員的文獻庫、session、修正紀錄。資料庫 55 MB。
- **環境**：臨時的 compose 專案（自己的 RustFS，不是本機開發用的那一個），worker 用現有的 `radar-worker`
  映像、掛這個分支的程式碼，`mem_limit: 400m`（和試用主機一樣）；沒有設心跳網址。
- **做法**：`radar enqueue backup` 排一次，worker 跑完後讀容器 cgroup 的 `memory.peak`。
- **結果**：工作成功、0.95 秒；上傳的 `.age` 檔 5.1 MiB（傾印 5.1 MiB），用測試私鑰解得開、`pg_restore --list`
  讀得出 41 張表的資料，清單的筆數對得上。**worker 記憶體峰值 208.7 MiB**（worker 剛起來、還沒跑工作時
  108 MiB；峰值是整個容器從啟動到備份結束的最高值）。沒有超過 300 MiB 的門檻。
- **限制**：資料量比主機上的真實資料小；pg_dump 的串流與 8 MiB 分段上傳讓記憶體不隨資料量成比例長，
  但主機上的峰值仍由 Kevin 第一次手動觸發時用 `docker stats` 看（`trial-host.md`「設定心跳監看」）。

## 名詞

- **心跳監看服務（Healthchecks.io）**：每個排程跑成功就向它報到一次；超過「週期＋寬限」沒報到，它寄信通知。
- **寬限（grace）**：週期到了之後再多等多久才算沒報到，留給排程晚一點跑完的時間。
- **logger**：Linux 把一行文字寫進系統日誌的指令；`-t radar-cron` 是標籤，`journalctl -t radar-cron` 只看這個標籤。
- **資料庫大版本**：PostgreSQL 版本號的第一個數字（18、19）；不同大版本的資料目錄格式不同，不能直接拿來開。
