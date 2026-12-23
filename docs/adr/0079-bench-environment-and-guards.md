# ADR-0079：量測環境 `radar-bench` 與它的三道保護

- 狀態：已接受（Kevin 2026-12-10，PR #225 合併；Story 6.3 的量測環境部分）
- 日期：2026-12-10
- 對應：epics Story 6.3（量測環境與量測的驗收條件）、Story 6.12（之後在試用主機沿用）；ADR-0003（記憶體上限、
  實測紀錄的量法）、ADR-0013、ADR-0078 §6（子行程的記憶體上限，量過再定案）、ADR-0046（環境與假登入）

## 背景

Story 6.3 要量「讀 50 MB PDF 時 worker 加子行程放不放得進 400 MB」。量的時候只准用自己產生的測試資料
（Kevin 2026-11-14），而且這台 Mac 上開發用的 Compose 專案放的是真實資料，不准碰。所以要另開一個完全分開的
量測環境，並且在程式裡擋住「設定寫錯、量測環境連到真的資料庫或真的服務」的情況。

## 決定

### 1. 環境值沿用 `RADAR_ENVIRONMENT`，加一個 `bench`

- 考慮過：照驗收條件的字面另開 `RADAR_ENV`；沿用既有的 `RADAR_ENVIRONMENT`（`development`／`trial`／`production`）。
- 決定：沿用，加 `bench`（顧問已定，TASK「已經定的事」第 10 點）。和驗收條件的字面不同，列進 PR 的「沒照要求做的地方」。
- worker 原本不讀這個值（它只在 api 的登入設定裡）。新增 `EnvironmentSettings`（只有 `environment` 一個欄位）與
  `radar/config.py` 的 `load_environment()`，worker 與 `radar bench` 指令用它；api 照舊從登入設定拿。
- `bench` 不能開假登入（量測腳本直接在量測資料庫建 session，不需要）。

### 2. 三道保護：api、worker 啟動時都檢查，量測腳本開始前也呼叫同一套

一個函式 `radar/entrypoints/startup.py` 的 `bench_startup_problems(settings, environment)`，api 的 `main()`、
worker 的 `main()`、`radar bench check`／`session` 都呼叫它。不是 `bench` 時直接回空清單、不連線。

| 道 | 檢查 | 在哪裡 | 沒過 |
|---|---|---|---|
| 1 | `DATABASE_URL` 的資料庫名稱過白名單 `^[a-z0-9][a-z0-9_]*_bench$`、不超過 63 bytes（PostgreSQL 會截短更長的）；連線字串要是 PostgreSQL 的 scheme、一個非空的主機（不收逗號分隔的多主機）、合法的埠，沒有查詢參數、fragment（含尾端的 `?`、`#`）、控制字元與空白（libpq 的 `dbname`、`service`、`host`、`hostaddr` 參數可以換掉目標） | `radar/domain/bench.py` 的 `bench_database_target`、`bench_settings_problems`（純函式） | 不啟動，**而且不連資料庫** |
| 2 | 資料庫裡沒有論文，也沒有 email 不是 `@example.test` 的成員（沒有允許名單 email 的成員也算；允許名單裡任何非測試 email 的列都算，不管有沒有對到成員；同一位只算一次） | `radar/services/bench.py` 的 `bench_database_problems`：唯讀交易（`read_only_snapshot_transaction`）裡只看有沒有論文（數論文篇數只准在統計模組）、數非測試成員（`UNION` 去重） | 不啟動；建連線池、連不上或查不了也不啟動（不能確認是空的；訊息只有例外的類別名稱） |
| 3 | 沒設任何模型或向量服務的金鑰（`MODEL_SERVICE_KEY_FIELDS`：`RADAR_ANTHROPIC_API_KEY`、`RADAR_CLOUDFLARE_ACCOUNT_ID`、`RADAR_CLOUDFLARE_API_TOKEN`） | `bench_settings_problems` | 不啟動 |

- 另外保守多加：`RADAR_OBJECT_STORE_PREFIX` 一定要是 `bench/`（6.12 在試用主機和試用環境共用同一個 R2 bucket，
  前綴錯了量測的物件就會落進正式的 `tmp/`、`pdf/`）；`RADAR_OBJECT_STORE_BUCKET` 要以 `-bench` 結尾（2026-12-10 第一輪
  審查修正，Codex H2）。
- **兩種解析器要一致**（2026-12-10 補，審查 sec2-1）：第一道用 `urllib.parse.urlsplit` 讀主機與名稱；入口再用建連線池時
  同一個解析器（SQLAlchemy 的 `make_url`）讀一次，兩邊的主機與名稱不一樣就不啟動。SQLAlchemy 只准在 `radar.repo`
  （import-linter），而 repo 的公開函式命名規則（既有測試）不收「不讀資料的解析函式」，所以放成 `Database.url_target`
  靜態方法（`radar/repo/db.py`，`Database` 本來就在基礎設施例外清單），services 包一層給入口用。
- **libpq 換目標的環境變數**：`PGHOSTADDR`、`PGSERVICE`、`PGSERVICEFILE` 設了就不啟動（網址寫了主機與資料庫，這幾個
  仍然能把連線導到別的位址或帶進 `hostaddr`）。
- **主機不檢查**（Codex H2 的另一半）：資料庫主機與物件儲存端點不比對固定值。要限定主機，整合測試（`127.0.0.1:55432`）
  就要一個只給測試用的開關，規則不准；量測環境的主機是 compose 自己的 `db`、`rustfs` 服務名稱，`tests/arch` 逐服務守住
  （並禁止 `extra_hosts`、`network_mode: host`、`include`、`extends` 等能把服務名稱指到別處的寫法）。
- **所有 `radar` 指令共用**（2026-12-10 補，審查 sec2-4）：`RADAR_ENVIRONMENT=bench` 時 CLI 的共用入口先跑不連線的那幾道
  （名稱、兩種解析器一致、金鑰、前綴、bucket、libpq 變數），`RADAR_MIGRATION_DATABASE_URL` 有設也要指到量測資料庫；
  沒過退出碼 1。`bench.sh up` 跑的 `radar migrate` 因此也守住。`RADAR_ENVIRONMENT` 認不得時所有指令都不執行（訊息不含值）。
- 順序：先看設定（1、3 與前綴），設定不對就停，不開連線；設定對了才開一條連線做第 2 道，做完關掉。
- 訊息只有環境變數名稱、原因與數量，不含任何設定值與 email。
- 金鑰清單沒漏：`tests/arch/test_bench_env.py` 要求 Settings 每個秘密欄位（`SecretStr`，或名字像金鑰、供應商、網址的）
  都**逐欄**歸到 `MODEL_SERVICE_KEY_FIELDS`、「不是模型或向量服務的秘密」或「名字像但不是秘密」三份清單之一（沒有前綴
  整批放過；新增普通字串的金鑰會失敗，有測試）；並掃 `bootstrap.py` 裡所有 `build_*llm*`／`*embedding*`／`*translation*`
  函式（連同它們呼叫的 bootstrap 函式）讀的秘密欄位，都要在清單裡。
  OpenAlex 的金鑰不算（不是模型或向量服務；6.12 的量測要查 OpenAlex）。
- `start_bench_session`：先驗身分（不是 `SystemViewer` 就在碰資料庫前拒絕），再在**同一個交易**裡重查第二道、建（或
  沿用）成員、寫稽核、建 session；任何一步失敗整個退回，不留成員（2026-12-10 補，Codex H3）。沒有另外加鎖擋「盤點之後
  別的行程同時寫進論文」：量測環境只有量測腳本會寫，ADR 記為限制。
- 不改 LLM 與向量的閘門。驗收條件寫的「閘門一律跳過，只記一筆『量測環境跳過』」留給第一個會在量測環境呼叫模型的
  Story（顧問已定第 12 點）；6.1～6.3 不呼叫模型。
- 「worker 沒有金鑰起不來的地方換成替身」：查過不需要。worker 啟動時不建 LLM 與向量的 provider（每個工作執行時才
  建，缺金鑰時那個工作記 `ConfigError`）；api 沒有金鑰時照常啟動（搜尋、問答回明確的錯誤代碼）。所以 bootstrap
  不用加替身。量測環境沒有排程，不會有工作去建 provider。

### 3. `compose.bench.yaml`：另一個 Compose 專案

- `name: radar-bench`；自己的 `db`、`rustfs`、volume（`bench-db-data`、`bench-rustfs-data`，實際名稱是
  `radar-bench_…`，和開發的 `db-data`、`rustfs-data` 不同）。
- 不讀任何 `env_file`、不做變數替換；量測不需要秘密：資料庫用 trust、db 與 RustFS 都不對主機開埠，RustFS 的帳密是
  固定的本機測試值（`bench-local` 這類低熵值，gitleaks 不會誤報）。
- api 只綁 `127.0.0.1:18000`（開發是 8000、5432、9000、9001，測試資料庫 55432）；`RADAR_SITE_ORIGIN` 是
  `http://127.0.0.1:18000`（會改資料的請求要帶這個 `Origin`）。api 有健康檢查（`/readyz`），bench.sh 與量測腳本
  等它，不等固定秒數。
- `mem_limit`：api 300m、worker 450m，和 `compose.yaml`、`compose.trial.yaml` 一樣（測試比對三份；Kevin 2026-12-21
  由 350／400 改，ADR-0003）。
- 資料庫：`deploy/db-init/10-roles.sql` 寫死資料庫 `radar`（`ALTER DATABASE radar OWNER …`），這份檔不能改（開發、
  CI、試用共用）。所以量測的 db 容器第一次初始化時仍然有一個空的 `radar`，量測用的 `radar_bench` 由
  `deploy/bench.sh up` 建（已經有就不動）並建同一份擴充套件；api、worker 只連 `radar_bench`（第一道保護也擋）。
  考慮過用 compose 的 `configs` 加一支初始化 SQL，但要把 `db-init` 改成逐檔掛載，而且只在第一次初始化跑；
  bench.sh 每次 `up` 都補建比較好懂，也測得到。
- `sampler`：只給量測腳本用（`profiles: [measure]`，`up` 不會起它）。**不是特權容器**（2026-12-10 補，審查 sec1-2）：
  `cgroup: host`、唯讀掛 `/sys/fs/cgroup`、`cap_drop: [ALL]`、`no-new-privileges`、`read_only`、沒有網路。2026-12-10
  在這台 Mac（Docker Desktop）實測，以一般使用者（uid 10001）讀得到 api、worker 的 `memory.current`、`memory.peak`、
  `memory.max`、`memory.events`，所以拿掉 `privileged`（ADR-0003 2026-11-14 的前例是特權容器，那時沒試過不用）。
  量測腳本只給它 `radar-bench` 的 api、worker 的完整容器 ID（64 碼十六進位），cgroup 只接受
  `/sys/fs/cgroup/docker/<ID>`、`/sys/fs/cgroup/system.slice/docker-<ID>.scope` 兩種標準路徑，找不到就停。
- 測試（`tests/arch/test_bench_env.py`）證明：專案名、服務、volume 只有自己的；沒有 `env_file`、`.env`、變數替換；
  資料庫主機是自己的 `db`、名稱以 `_bench` 結尾；物件儲存是自己的 `rustfs`、前綴 `bench/`；埠只綁本機而且和開發、
  測試不撞；沒傳模型與向量的金鑰；compose 寫的值本身過得了第一、三道保護。

### 4. `deploy/bench.sh up`／`down`

- 每一個 docker 指令都經 `bench_compose`：`docker compose --env-file /dev/null -p radar-bench -f compose.bench.yaml`。
  `--env-file /dev/null` 讓 compose 不讀 repo 根目錄的 `.env`。測試掃這支腳本只有這一個 docker 指令，並用假的
  `docker` 跑 `up`、`down`，確認每一次呼叫都帶這三個參數。
- `up`：建映像 → 起 db 與 RustFS（`--wait`）→ 建 `radar_bench` 與擴充套件 → 在量測的 api 映像裡對量測資料庫
  `radar migrate`（擁有者角色，trust，沒有密碼）→ 建 bucket → 起 api 與 worker（`--wait`；三道保護沒過時容器退出，
  `--wait` 失敗）→ 在 api、worker 容器裡各跑一次 `radar bench check`（worker 沒有健康檢查，`--wait` 只看得到「在跑」）。
- `down`：`docker compose … --profile measure down --remove-orphans`（連取樣容器一起停），不帶 `-v`：volume 留著。手動刪的
  方式寫在 `docs/bench.md`。
- 設了 `DOCKER_HOST` 或 `DOCKER_CONTEXT` 就不做（可能連到別台）。沒有改用固定的 context：Docker Desktop 的 context 名稱
  （`desktop-linux`）每台不一樣；這台 Mac 只有本機 context，限制寫在這裡。

### 5. 量測腳本 `deploy/bench_measure.py`

- 放 `deploy/`：和 `bench.sh` 一起，都是在主機上跑的工具。只用 Python 標準函式庫、不 import radar（主機上不需要
  radar 的設定與相依），`ruff` 與 `mypy --strict` 照樣檢查。
- 開始前：設了 `DOCKER_HOST`、`DOCKER_CONTEXT` 就停；api、worker 容器的 compose 專案標籤是 `radar-bench`、工作目錄
  標籤是這個 clone（只用 `docker inspect --format` 讀這兩個標籤，不帶 `--format` 會印出環境變數）；在 api、worker 兩個
  容器裡各跑一次 `radar bench check`（同一套三道保護），沒過就不量。再 `radar bench session` 在量測資料庫建
  `bench@example.test` 與 session（不經 Tunnel、Access），經 `127.0.0.1:18000` 建批次、上傳（沒勾下載聲明：讀完就刪，
  不進 `pdf/`）。HTTP 不走代理、不跟轉址；結束時登出（撤銷 session）。查量測資料庫用 `psql` 變數帶值（項目 ID 先用
  `uuid.UUID` 驗過）、`default_transaction_read_only`。
- PDF 在執行時產生到暫存資料夾，量完就刪：`large-50mib`（3 頁、12 張圖，約 49.7 MiB，比單檔上限小一點）、
  `images-many`（1,000 頁、每頁 3 張小圖，約 36 MiB）、`images-huge`（1 頁、2 張巨大的圖，約 48 MiB）、`text-heavy`
  （第一頁的內容流約 45 MiB 的文字繪製指令，不壓縮：讀前 3 頁抽文字時 pypdf 真的要配置記憶體；2026-12-10 補，Codex M11）。
  圖是隨機內容、不壓縮；第一頁有標題與測試用的 DOI（`10.5555/…`）。
- 量法（2026-12-10 改，Codex H6）：每一項量之前重啟那個容器，`memory.peak` 從那次重啟算起，**包含重啟到量完之間的啟動
  峰值**。`sampler` 開始與結束時讀 `memory.max`、`memory.peak`、`memory.events`（`oom`、`oom_kill`），中間每 50 ms 讀一次
  `memory.current` 取最大值；都含檔案快取。子行程在 worker 容器的 cgroup 裡，所以 worker 的數字就是兩者合計。
  `memory.max` 不是 api 300 MiB（314,572,800 bytes）／worker 450 MiB 就停。**剩餘＝`memory.max − max(memory.peak,
  取樣最大值)`**；表格分列取樣最大值、核心峰值、上限、剩餘、量測期間增加的 OOM 次數；OOM 有增加，那一次算失敗。
- 項目：api 閒置、api 收 50 MiB、worker 閒置、worker 讀 50 MiB、同時兩個 `radar enqueue sweep`、**worker 讀 50 MiB 的
  同時跑兩個 `radar enqueue sweep`**（Codex H7：ADR-0003「取捨」的重疊情境；先在 worker 容器裡看 `/proc` 等到
  `radar.adapters.pdf.child` 的行程出現，同一個 `sh -c` 再同時起兩個 enqueue、各自 `wait`、收兩個結束碼；要兩個都 0、
  一個排入一個「已經在排隊」（或兩個都排入、而且第二筆是第一筆離開 `todo` 之後才排入，見下面「逐行程判斷」）、`id` 比
  開始時大的 sweep 都離開 todo／doing 而且全部 `succeeded`、PDF 讀成功、worker 還活著
  且沒換容器）、worker 讀兩份圖多的 PDF、worker 讀 `text-heavy`。每項 `--runs` 次（預設 3），結果寫成 JSON 與
  Markdown 表。
- 2026-12-10 第二輪（Codex 複查 N1～N7、Opus L6）：
  - **重啟要是新的一次啟動**：重啟前後用 `docker inspect --format` 讀 `.State.StartedAt`，沒變就停；記下這次的
    `StartedAt` 與 `RestartCount`，量完（與等待的每一輪）再比一次，容器結束、換了、重啟過，那一次算失敗。
    `memory.max` 在**負載開始之前**就核對（取樣容器一開始印的那一行）。OOM 改用重啟之後的絕對值，`oom`、`oom_kill`
    分開記、都要是 0（就緒前、取樣開始前發生的也算）。Docker 若沒有在重啟時重建 cgroup，舊的 OOM 次數與峰值會留著，
    結果只會偏保守（判失敗、剩餘偏少）。
  - **重疊要證明**：worker 容器裡同一個 `sh -c` 用 `date +%s%N`（同一個時鐘）記讀檔子行程與兩個 enqueue 的區間。
    子行程的開始是「第一次在 `/proc` 看到它之後」、結束是「最後一次還看得到它的那一輪開始時」，一定落在它真正的生命期
    之內；enqueue 的區間是子 shell 在啟動 `radar enqueue` 前後記的，比行程本身多出啟動與回收的那一點時間（毫秒以下）。
    三者沒有共同區間（或長度不是正的），那一次算失敗；結果 JSON 記三個區間與共同區間長度，表格多一欄。子行程綁到這次
    上傳的方法是「這段時間只有這一份在讀」：`id` 比開始時大的 `identify_upload` 工作恰好一筆、而且是這次上傳的項目
    （`pdf` 佇列同時只跑一個；子行程的指令列只有隨機的本機暫存路徑，沒有項目 ID）。
  - **兩個 enqueue 逐行程判斷**：各自的結束碼與輸出分開收，兩個結束碼都要 0、外層 `sh` 的結束碼也要 0。算正常的只有
    兩種（主對話選第二輪岔路 1 的 (b)）：
    - 一個印「已排入」（日誌帶工作 ID）、另一個印「已經在排隊」（沒有工作 ID）；`id` 比開始時大的 sweep 恰好是那一筆。
    - 兩個都印「已排入」、工作 ID 不同；`id` 比開始時大的 sweep 恰好是這兩筆，而且資料庫證明第二筆是第一筆**已經離開
      `todo`** 之後才排入：`procrastinate_events` 裡第二筆的 `deferred` 時間嚴格晚於第一筆第一次 `started`（或
      `cancelled`）的時間。兩個時間是同一個資料庫時鐘；缺任何一個、同一刻、或第二筆在第一筆還是 `todo` 時就排入
      （去重沒擋住），都算失敗。（2026-12-23 起先後改看事件編號，見第 8 節。）
    其他情形（兩個都已經在排隊、兩種訊息混在一起、ID 一樣或沒有……）都失敗；新排入的每一筆 sweep 都要 `succeeded`。
    結果 JSON 的 `enqueue_outcome` 記是哪一種與每一筆的排入、離開 `todo` 時間（微秒），表格多一欄。
  - **讀檔結果從同一個項目讀**：成功、失敗都讀 worker 日誌裡這個項目的「讀好了／讀不了」紀錄（等到出現，有期限），
    再看 worker 本機的暫存資料夾清空了沒；有讀不了的紀錄就不算成功。`text-heavy` 的 `memory_limit` 只在工作
    `succeeded`、項目與紀錄都是 `failed`、沒有頁數、暫存照規則留著給重試、本機暫存清空時才算「照實記錄」。
  - 重疊情境另外用 `text-heavy` 再跑一組（`worker-read-text-heavy-with-two-enqueues`，同樣每項 `--runs` 次）。
  - 某一次量測中途出錯（例如 worker 被核心砍掉、容器結束）：已經量好的結果照寫，那一次記失敗、之後的不量，結束碼 1。
    登出失敗也讓結束碼變 1（報告照寫）。
- 2026-12-10 第三輪（Codex 第二次複查 N8～N13；上一條「重疊要證明」裡 enqueue 用外層 shell 時間的做法由這一條取代）：
  - **重疊只看行程本身的生命期**：worker 容器裡一個 watcher（`sh`，`WATCH_SH`）不睡地一輪一輪看 `/proc`，用同一個
    時鐘（`date +%s%N`）記兩個 `radar enqueue` 行程與讀檔子行程各自的 PID、第一次看到、最後一次看到。行程用 PID 加
    `/proc/<pid>/stat` 的 starttime 認，不是殭屍才算活著；enqueue 由 watcher 自己用 `(exec radar enqueue sweep) &`
    起，comm 變成 `radar`（exec 之後）才算。每一輪的檢查落在前後兩次記時間之間，所以「第一次看到」記那一輪之後的時間、
    「最後一次看到」記那一輪之前的時間：區間一定在行程真正的生命期之內，watcher 沒看到的短暫重疊不算（保守）。判定只用
    這些區間：單獨的「兩個 enqueue」那一項要兩者同時存活，讀檔那兩項要三者同時存活；外層 shell 記的起訖只放進結果當參考。
    watcher 一輪的間隔（最長、平均）與輪數寫進 JSON，表格多一欄「watcher 最長間隔」。
  - **讀檔子行程要是這一次的**：每一項開始前 procrastinate 佇列裡不能有 `todo`／`doing`（與已不用的 `aborting`）工作，
    有就等它結束（有期限）；等不到，那一次記失敗、之後的不量。不刪工作、不改佇列。watcher 第一輪看完印 `ready`，之後才
    上傳；它記下看過的每一個讀檔子行程，以及「出現在這之後」（前一輪還沒看到它的那一輪開始之前的時間）、「消失在這之前」
    （第一次看不到它的那一輪的時間）。只接受恰好一個子行程，而且「出現在這之後」不早於這次辨認工作的 `started` 事件、
    「消失在這之前」不晚於它的結束事件（`succeeded`／`failed`…），辨認工作恰好一筆、開始與結束各一次。資料庫的事件時間
    與 watcher 的時間都是同一台 Docker 主機核心的 `CLOCK_REALTIME`（容器沒有自己的時鐘）；事件時間是交易開始的時間，
    `started` 不晚於子行程出現、結束事件不早於子行程消失，比較的方向是保守的。
  - **重啟的身分在等就緒之前就固定**：`compose restart` 一回來就用 `docker inspect --format` 讀 `StartedAt`、
    `RestartCount`（`StartedAt` 要變、在跑、沒換容器、`RestartCount` 照受控重啟的規則），等就緒的每一輪、就緒時、量完時
    都要和它一樣。受控的 `compose restart` 不增加 `RestartCount`：2026-12-10 在這台 Mac（Docker Desktop）把 api、worker
    各重啟兩次，`RestartCount` 都還是 0；多出來就是重啟策略自己又重啟過（例如就緒前被 OOM 砍掉），那一次算失敗。
  - **兩筆都排入的事件順序要完整**：「第一筆 deferred ≤ 第一筆離開 todo < 第二筆 deferred」（第二筆自己也要 deferred ≤
    離開 todo）；兩筆同一刻排入、事件倒置、缺任何一個時間都算失敗。（2026-12-23 起比的是事件編號、不是時間，見第 8 節。）
  - **本機暫存資料夾的列舉失敗判失敗**：`ls -A` 自己的結束碼不是 0、路徑在但不是資料夾，印別的、結束碼 4；量測腳本只收
    「結束碼 0、恰好一行 `count <數>`」，其他都當列舉失敗（不當成已清空），那一次讀檔算失敗。
  - **登出只看狀態碼**：不解析回應；2xx 算成功，其他狀態碼與任何例外都記 `logout_failed`，報告照寫、結束碼 1。
- 每一次讀檔都驗證：工作 `succeeded`、項目 `identifying`、頁數對、有標題、暫存刪了、沒有讀不了的原因（2026-12-10
  第二輪起從同一個項目的日誌讀，見上一條）。任何一次不對就
  不進餘裕表、另列「失敗」，腳本結束碼 1（2026-12-10 補，審查 test3-1）。`text-heavy` 讀不了而原因是 `memory_limit` 時
  照實另列「讀不了」（這本身是要的數據），不算失敗。`--scale` 不是 1 時，項目名稱前加「試跑-」、檔名 `trial-bench-…`、
  表格第一行標明「試跑，不是正式量測」。
- 等待都有條件：api 等健康檢查、worker 等**這次重啟之後**才登記的 `procrastinate_workers`（重啟前先記下最大的 id）、
  辨認等工作變成 `succeeded`／`failed`、取樣容器等 `ready`、每一項開始前等佇列清空、watcher 等子行程出現與結束，都有上限；取樣容器名稱固定（`radar-bench-sampler`），沒在
  期限內開始、結束不了或出錯時用 `compose kill` 停掉（`run --rm` 起的容器由 Docker 自動移除；`compose rm` 不處理
  `run` 起的一次性容器）。只有「閒置量多久」是固定的量測時間窗。

### 6. crontab

- 不動 `deploy/crontab`。新測試：沒有一行提到 `bench`；每一行只有一個 `docker compose`，都是
  `--project-directory /opt/research-radar`，沒有 `-p`、`--project-name`、`-f`、`--file`、`--env-file`、`COMPOSE_*`
  這些能換專案或 compose 檔的寫法；`compose.trial.yaml` 的專案名是 `radar-trial`。
- 證明不了的一段：主機上 `/opt/research-radar/compose.yaml` 是不是真的是 `compose.trial.yaml`，是安裝步驟
  （`docs/deploy/trial-host.md`），repo 的測試看不到主機。

### 7. 2026-12-19 補：worker 已載入 Anthropic 程式庫的那一項（epic-6e 的決定 A）

- **項目清單多一項，放最後**：`worker-read-50mib-with-two-enqueues-llm-library`，和「worker 讀 50 MiB 的同時跑兩個
  `radar enqueue sweep`」同一個情境，但這一次啟動的 worker 行程先載入 Anthropic 程式庫（正式的 worker 第一次做 LLM
  工作時才載入、之後一直留著）。前面十項的順序與次數不動；正式量測共 11 項。
- **worker 指令改成 `sh -c`，多一條標記分支**（上面第 3 節的 worker 指令原本是 `python -m radar.entrypoints.worker`）：
  容器裡沒有 `/tmp/radar-bench-llm-library` → `exec python -m radar.entrypoints.worker`（和以前一樣）；有 → `exec python -c`
  在同一個行程裡 `import anthropic`、`import radar.adapters.anthropic`，印一行紀錄（PID、版本、模組數），再跑同一個
  `main()`（三道保護照舊在裡面）。只 import：不建 client、不讀金鑰、不送請求；量測環境本來就沒有金鑰（第三道保護），
  平常建 provider 的路在 import 之前就停下，所以只能這樣載入。沒有 `init`，`exec` 之後 python 是容器的主行程（PID 1）。
- **量測腳本**：只有最後一項在重啟 worker 前放標記，就緒後要看到這次啟動恰好一行紀錄、PID 是 1，量完再確認一次，接著
  拿掉標記、重啟 worker 回到一般狀態。其他 worker 項目重啟前一律拿掉標記，並確認那次啟動沒有載入（要先在那次啟動的日誌看到「worker 啟動」
  那一行才算；日誌查不到就停、寫「無法確認」，不當成沒載入）。前置檢查過了之後、
  第一項之前也先拿掉標記；worker 行程還載入著（上一次量到一半當掉）就重啟，所以重跑結果一樣。worker 沒在跑就停、
  請先 `deploy/bench.sh up`。只有通過前置檢查（含三道保護）才會拿掉標記：被保護擋下（例如上一次留下的資料讓資料庫
  不是空的）就停、標記還留著，照 `docs/bench.md` 重建量測環境（容器重建，標記也一起消失）。這次啟動的紀錄查不到
  （例如日誌被輪替掉）也停，訊息寫怎麼處理（先 `down` 再 `up`，保護沒過就重建）。
- **量到的是下限**：沒有建 client、沒有解析回應；正式的 worker 做過 AI 工作之後還會多一些。
- 守的測試：`tests/arch/test_bench_llm_library.py`（指令寫法、只 import 不連線不建 client、有標記時同一個 `main()`
  先過三道保護才啟動、只有最後一項放標記）與 `tests/unit/test_bench_measure_report.py` 檔尾那一段。

### 8. 2026-12-23 補：兩筆 sweep 的先後改看事件編號（epic-6g PR 2）

- **起因**：2026-12-20 正式量測的 `worker-two-enqueues` 第 3 次判成「去重沒擋住」：第二筆（375）排入的時間比第一筆
  （374）離開 `todo` 的時間早 503 微秒。查出來是判讀看錯，產品的去重沒有問題，去重邏輯與套件原版 SQL 都沒動。
- **那一次的證據**（2026-12-23 唯讀查同一個量測資料庫，那兩筆還在，時間和當時的失敗訊息逐位相同）：374 排入是事件 1084、
  離開 `todo` 是 1085，375 排入是 1086、離開 `todo` 是 1087。順序是對的，只有 375 排入的時間比 374 離開的早；兩筆是同一把
  排隊鎖 `sweep`，唯一索引也在。
- **為什麼時間會看錯**：`procrastinate_events.at` 的預設值是 `NOW()`，在 PostgreSQL 是**交易開始**的時間；套件的觸發器
  寫事件時沒有另外給時間。排入的那條路先送 `BEGIN`、再送一句排入的 SQL，全新的連線從 `BEGIN` 到真的寫入約 1 毫秒；這段時間裡第一筆
  離開 `todo`、送出，第二筆就排得進去，但它的時間仍是比較早的 `BEGIN`。
- **改看事件編號**：`procrastinate_events.id` 在真的寫那一列時才取號。同一把排隊鎖的第二筆要過「只能有一筆 `todo`」的唯一
  索引才寫得進去，第一筆離開 `todo` 的交易還沒送出時它會等；過了之後才寫自己的 `deferred` 事件。所以去重有效時，一定是
  「第一筆排入 < 第一筆第一次離開 `todo` < 第二筆排入 < 第二筆離開 `todo`」。去重沒擋住、第二筆在第一筆還是 `todo` 時就
  排進去的話，它的編號幾乎都比較小（例外見下面「看不到的一段」），判失敗。缺任何一個事件、同一筆的兩個事件倒置、
  工作 ID 不符，照舊算失敗。
- **前提**：事件編號的序列是預設的一次領一個號（`bigserial`，`CACHE 1`；套件原版 SQL 與遷移都沒有改它）。改成一次領一批的話，
  不同連線拿到的號碼就不照寫入的先後，這個判讀不能用。
- **同一刻與時間倒置**：只有時間相同或倒置、編號順序對，現在算**正常**（第 5 節寫的「同一刻、事件倒置算失敗」改成只看編號）。
- **時間只留著當紀錄**：結果 JSON 的 `enqueue_outcome` 每一筆同時寫 `deferred_us`、`left_todo_us` 與 `deferred_event_id`、
  `left_todo_event_id`；失敗訊息兩者都寫。只看時間在另一個方向也會錯：worker 的交易先開始時，真的沒擋住也會看起來正常。
- **看不到的一段**（都要唯一索引不見了、或兩筆的排隊鎖不同才碰得到）：第二筆的列在第一筆離開 `todo` 的交易送出之前
  就寫進去，但第一筆的事件先取到號（不管取號在第二筆寫進去之前或之後）時分不出來；第一筆重試回到 `todo` 之後才排入的也分不出來（只看第一次離開 `todo`）。這兩種這裡都
  不會判失敗。去重本身由 `tests/integration/test_job_queue.py` 與凍結 SQL 的測試守，量測只是附帶檢查。
- 守的測試：`tests/integration/test_bench_two_enqueues.py`（真的 PostgreSQL：重現時間倒置、還沒送出時會等、拿掉索引或
  換一把排隊鎖時抓得到）與 `tests/unit/test_bench_measure_report.py`。
- **改完之後的正式量測**（2026-12-23，ADR-0013「實測紀錄」）：有兩個 `radar enqueue` 的 12 次裡，8 次兩個都排入，編號的先後都對。
  其中 `worker-two-enqueues` 第 1 次又碰到時間倒置：437 排入的時間比 436 離開 `todo` 早 1,331 微秒，事件編號是 1414、1415、
  1416、1417。照舊的判讀會再失敗一次。

### Kevin 2026-12-10 的決定

- **`RADAR_ENVIRONMENT` 認不得時所有 `radar` 指令都不跑**（上面「所有 `radar` 指令共用」那一條）：接受。部署前要確認主機 `.env.radar` 裡那一行的寫法（沒有這一行，或值是空的、`trial`、`production`）。
- **`radar/repo/db.py` 的 `Database.url_target`**（上面「兩種解析器要一致」那一條；是任務清單以外的改動，只加不改）：接受。

## 理由

- 三道保護放在 api、worker 自己的啟動流程裡，而不是只放在量測腳本：設定寫錯時，連「起來」都不會，不會有任何寫入。
- 第一道不連線就判斷：名稱不對的資料庫一次都不連，連「數一數裡面有沒有論文」都不做。
- 量測環境沒有任何秘密，所以 compose 檔可以完全不讀 `.env` 類的檔；這比「讀了再檢查」容易證明。

## 取捨

- 量測環境的 db 容器裡多一個空的 `radar` 資料庫（共用的初始化腳本要它）。api、worker 不會連它（第一道保護）。
- `sampler` 用 `cgroup: host` 看得到這台 Docker 主機上所有容器的 cgroup（唯讀）：沒有特權、沒有 capability、沒有網路、
  根目錄唯讀，只在量測時用 `run --rm` 起來。
- 兩個同時的 `radar enqueue` 在 worker 容器裡跑，它們的記憶體也算進 worker 的 cgroup（這正是要量的）；重疊項目裡等子行程
  的 `sh` 迴圈與 `grep` 也在 worker 的 cgroup 裡，只多幾 MiB。
- 重疊項目的 `sh` 迴圈不睡、一直用 `grep` 看 `/proc`（要記得準），會吃一點 CPU、讓讀檔慢一點；記憶體只多幾 MiB。
  2026-12-10 第三輪的 watcher 一輪約 0.5～1 ms（試跑最長 2.8～6.7 ms）：比這更短的重疊看不到、不算，只會讓結果偏保守。
  單獨的「兩個 enqueue」那一項也由同一個 watcher 起 enqueue，所以它的 `sh` 也算進 worker 的 cgroup（只多幾 MiB）。
- `radar bench session` 建量測成員改呼叫既有的 `allow_member`：它只收 `Database`、自己開交易，所以用一個把外層同一條
  連線直接交出去的小包裝（`services/bench.py` 的 `_OpenTransaction`，只支援 `transaction()`），既有函式不用改。
- 盤點的兩句（有沒有論文、非測試成員數）在同一個快照：`count_bench_blockers` 第一句把交易設成 REPEATABLE READ（不合成
  一句查詢：讀 `paper` 又帶 `count` 的字串只准在統計模組，`tests/arch/test_stats_queries.py`）。
- 排隊鎖只在第一筆 sweep 還是 `todo` 時擋第二筆：worker 一拿走第一筆，晚幾毫秒的第二個 enqueue 就會再排一筆。
  2026-12-10 第二輪兩次試跑六組裡四組是「兩個都排入」。主對話選 (b)（`docs/runs/epic-6b/reviews/fix-notes-pr2.md`
  第二輪岔路 1）：用 `procrastinate_events` 的時間（2026-12-23 起改用事件編號，見第 8 節）證明第二筆是第一筆離開 `todo` 之後才排入，就算正常；量的是「兩個
  enqueue 行程同時在 worker 裡」的記憶體，去重是附帶檢查。代價：多讀一張事件表，判定比「一個排入一個已經在排隊」複雜。
- 2026-12-10 用 `--runs 1 --scale 0.02` 試跑（數字不是正式量測）：九項都成功，重疊項目看到子行程、一個排入一個
  「已經在排隊」、sweep 都 `succeeded`；試跑的兩個 enqueue 讓 worker 到約 280～290 MiB、和讀檔重疊時約 335 MiB
  （每個 enqueue 都是完整的 Python 行程；試跑的 PDF 只有 1 MiB 左右）。正式數字由主對話量。
- 每次量之前重啟容器：`memory.peak` 會含容器剛啟動那一段；取樣的最大值只算量測那一段，兩個都記。
- 「開發資料庫量測前後完全一樣」做不了（不准連開發資料庫、不准跑 `-p radar` 的指令）：改用上面的靜態測試加三道
  保護的測試證明量測環境碰不到它；Kevin 事後可以照 `docs/bench.md` 自己數（唯讀）。
- 數字（量到多少、子行程上限要不要調）由主對話量完寫進 ADR-0003、ADR-0013 的實測紀錄，不在這份。

## 名詞

- **量測環境（`radar-bench`）**：專門拿來量記憶體的一套服務，有自己的資料庫和儲存，只放自己產生的測試資料。
- **cgroup**：Linux 把一群行程圈起來、記帳與限制資源的機制；容器的記憶體上限和用量都在這裡讀。
- **`memory.current`／`memory.peak`**：cgroup 裡「現在用了多少記憶體」與「這次啟動以來最多用到多少」兩個數字。
- **特權容器**：拿到主機大部分權限的容器；這裡只用來唯讀看記憶體數字。
