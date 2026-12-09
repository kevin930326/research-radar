# ADR-0079：量測環境 `radar-bench` 與它的三道保護

- 狀態：提議（Story 6.3 的量測環境部分）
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
| 1 | `DATABASE_URL` 的資料庫名稱以 `_bench` 結尾（前面還要有字）；連線字串帶查詢參數一律不收（libpq 的 `dbname`、`service` 可以換掉路徑裡的資料庫） | `radar/domain/bench.py` 的 `bench_settings_problems`（純函式） | 不啟動，**而且不連資料庫** |
| 2 | 資料庫裡沒有論文，也沒有 email 不是 `@example.test` 的成員（沒有允許名單 email 的成員也算） | `radar/services/bench.py` 的 `bench_database_problems`：唯讀交易（`read_only_snapshot_transaction`）裡只看有沒有論文（數論文篇數只准在統計模組）、數非測試成員 | 不啟動；連不上或查不了也不啟動（不能確認是空的） |
| 3 | 沒設任何模型或向量服務的金鑰（`MODEL_SERVICE_KEY_FIELDS`：`RADAR_ANTHROPIC_API_KEY`、`RADAR_CLOUDFLARE_ACCOUNT_ID`、`RADAR_CLOUDFLARE_API_TOKEN`） | `bench_settings_problems` | 不啟動 |

- 另外保守多加一條：`RADAR_OBJECT_STORE_PREFIX` 一定要是 `bench/`（6.12 在試用主機和試用環境共用同一個 R2 bucket，
  前綴錯了量測的物件就會落進正式的 `tmp/`、`pdf/`）。
- 順序：先看設定（1、3 與前綴），設定不對就停，不開連線；設定對了才開一條連線做第 2 道，做完關掉。
- 訊息只有環境變數名稱、原因與數量，不含任何設定值與 email。
- 金鑰清單沒漏：`tests/arch/test_bench_env.py` 要求 Settings 每個秘密欄位（`SecretStr`，或名字像金鑰的）都歸到
  `MODEL_SERVICE_KEY_FIELDS` 或測試裡寫明理由的「不是模型或向量服務」清單；並掃 `bootstrap.py` 的
  `build_llm_provider`、`build_query_translation_provider`、`build_embedding_provider` 讀的秘密欄位，都要在清單裡。
  OpenAlex 的金鑰不算（不是模型或向量服務；6.12 的量測要查 OpenAlex）。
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
- `mem_limit`：api 350m、worker 400m，和 `compose.yaml`、`compose.trial.yaml` 一樣（測試比對三份）。
- 資料庫：`deploy/db-init/10-roles.sql` 寫死資料庫 `radar`（`ALTER DATABASE radar OWNER …`），這份檔不能改（開發、
  CI、試用共用）。所以量測的 db 容器第一次初始化時仍然有一個空的 `radar`，量測用的 `radar_bench` 由
  `deploy/bench.sh up` 建（已經有就不動）並建同一份擴充套件；api、worker 只連 `radar_bench`（第一道保護也擋）。
  考慮過用 compose 的 `configs` 加一支初始化 SQL，但要把 `db-init` 改成逐檔掛載，而且只在第一次初始化跑；
  bench.sh 每次 `up` 都補建比較好懂，也測得到。
- `sampler`：只給量測腳本用（`profiles: [measure]`，`up` 不會起它）。特權容器、`cgroup: host`、唯讀掛
  `/sys/fs/cgroup`、沒有網路，照 ADR-0003 2026-11-14 那一節的量法讀容器的記憶體。量測腳本只給它 `radar-bench`
  的 api、worker 容器 ID。
- 測試（`tests/arch/test_bench_env.py`）證明：專案名、服務、volume 只有自己的；沒有 `env_file`、`.env`、變數替換；
  資料庫主機是自己的 `db`、名稱以 `_bench` 結尾；物件儲存是自己的 `rustfs`、前綴 `bench/`；埠只綁本機而且和開發、
  測試不撞；沒傳模型與向量的金鑰；compose 寫的值本身過得了第一、三道保護。

### 4. `deploy/bench.sh up`／`down`

- 每一個 docker 指令都經 `bench_compose`：`docker compose --env-file /dev/null -p radar-bench -f compose.bench.yaml`。
  `--env-file /dev/null` 讓 compose 不讀 repo 根目錄的 `.env`。測試掃這支腳本只有這一個 docker 指令，並用假的
  `docker` 跑 `up`、`down`，確認每一次呼叫都帶這三個參數。
- `up`：建映像 → 起 db 與 RustFS（`--wait`）→ 建 `radar_bench` 與擴充套件 → 在量測的 api 映像裡對量測資料庫
  `radar migrate`（擁有者角色，trust，沒有密碼）→ 建 bucket → 起 api 與 worker（`--wait`；三道保護沒過時容器退出，
  `--wait` 失敗）。
- `down`：`docker compose … down`，不帶 `-v`：volume 留著。手動刪的方式寫在 `docs/bench.md`。

### 5. 量測腳本 `deploy/bench_measure.py`

- 放 `deploy/`：和 `bench.sh` 一起，都是在主機上跑的工具。只用 Python 標準函式庫、不 import radar（主機上不需要
  radar 的設定與相依），`ruff` 與 `mypy --strict` 照樣檢查。
- 開始前 `docker compose … exec api radar bench check`（同一套三道保護），沒過就不量；再
  `radar bench session` 在量測資料庫建 `bench@example.test` 與 session（不經 Tunnel、Access），經
  `127.0.0.1:18000` 建批次、上傳（沒勾下載聲明：讀完就刪，不進 `pdf/`）。
- PDF 在執行時產生到暫存資料夾，量完就刪：`large-50mib`（3 頁、12 張圖，約 49.7 MiB，比單檔上限小一點）、
  `images-many`（1,000 頁、每頁 3 張小圖，約 36 MiB）、`images-huge`（1 頁、2 張巨大的圖，約 48 MiB）。圖是隨機
  內容、不壓縮；第一頁有標題與測試用的 DOI（`10.5555/…`）。
- 量法：每一次量之前重啟那個容器（`memory.peak` 才是這一次的），`sampler` 每 50 ms 讀一次 `memory.current` 取最大值，
  結束時讀 `memory.peak`；兩者都含檔案快取。子行程在 worker 容器的 cgroup 裡，所以 worker 的數字就是兩者合計。
- 項目：api 閒置、api 收 50 MiB、worker 閒置、worker 讀 50 MiB、同時兩個 `radar enqueue sweep`、worker 讀兩份圖多的
  PDF。每項 `--runs` 次（預設 3），結果寫成 JSON（含每次的辨認結果與讀不了的原因）與 Markdown 表。
- 等待都有條件：api 等健康檢查、worker 等 `procrastinate_workers` 多一列、辨認等工作變成 `succeeded`／`failed`，
  都有上限；只有「閒置量多久」是固定的量測時間窗。

### 6. crontab

- 不動 `deploy/crontab`。新測試：沒有一行提到 `bench`；每一行只有一個 `docker compose`，都是
  `--project-directory /opt/research-radar`，沒有 `-p`、`--project-name`、`-f`、`--file`、`--env-file`、`COMPOSE_*`
  這些能換專案或 compose 檔的寫法；`compose.trial.yaml` 的專案名是 `radar-trial`。
- 證明不了的一段：主機上 `/opt/research-radar/compose.yaml` 是不是真的是 `compose.trial.yaml`，是安裝步驟
  （`docs/deploy/trial-host.md`），repo 的測試看不到主機。

## 理由

- 三道保護放在 api、worker 自己的啟動流程裡，而不是只放在量測腳本：設定寫錯時，連「起來」都不會，不會有任何寫入。
- 第一道不連線就判斷：名稱不對的資料庫一次都不連，連「數一數裡面有沒有論文」都不做。
- 量測環境沒有任何秘密，所以 compose 檔可以完全不讀 `.env` 類的檔；這比「讀了再檢查」容易證明。

## 取捨

- 量測環境的 db 容器裡多一個空的 `radar` 資料庫（共用的初始化腳本要它）。api、worker 不會連它（第一道保護）。
- `sampler` 是特權容器：只在量測時用 `run --rm` 起來、沒有網路、只唯讀掛 cgroup。
- 每次量之前重啟容器：`memory.peak` 會含容器剛啟動那一段；取樣的最大值只算量測那一段，兩個都記。
- 「開發資料庫量測前後完全一樣」做不了（不准連開發資料庫、不准跑 `-p radar` 的指令）：改用上面的靜態測試加三道
  保護的測試證明量測環境碰不到它；Kevin 事後可以照 `docs/bench.md` 自己數（唯讀）。
- 數字（量到多少、子行程上限要不要調）由主對話量完寫進 ADR-0003、ADR-0013 的實測紀錄，不在這份。

## 名詞

- **量測環境（`radar-bench`）**：專門拿來量記憶體的一套服務，有自己的資料庫和儲存，只放自己產生的測試資料。
- **cgroup**：Linux 把一群行程圈起來、記帳與限制資源的機制；容器的記憶體上限和用量都在這裡讀。
- **`memory.current`／`memory.peak`**：cgroup 裡「現在用了多少記憶體」與「這次啟動以來最多用到多少」兩個數字。
- **特權容器**：拿到主機大部分權限的容器；這裡只用來唯讀看記憶體數字。
