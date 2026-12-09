# ADR-0078：收檔的端點與順序、配額怎麼鎖、讀 PDF 的子行程

- 狀態：提議（Story 6.2、6.3 的程式部分）
- 日期：2026-12-09
- 對應：epics Story 6.2、6.3、FR-7、FR-12、FR-49；架構文件 AD-4、AD-14、AD-18、AD-24、AD-26、AD-27；ADR-0013
  （「上傳」「傳到一半的檔案」「保存的 PDF」「三道防線」「一次傳多份的測試情境」）、ADR-0075（三張表、狀態函式、
  `release_stored_pdf`）、ADR-0004（sweep 的登記）、ADR-0001（只有四個 port）

## 背景

6.1 建好了表與狀態函式，但還沒有任何程式把 PDF 收進來、也沒有程式讀它。這一輪要做到：成員建一批上傳、一份一份
送 PDF，api 邊收邊檢查、串流寫進物件儲存的暫存區，寫好紀錄後排入辨認工作；辨認工作開子行程讀前幾頁，拿到 DOI、
標題、頁數。拿 DOI 對論文、加入文獻庫是 6.4。

## 端點與錯誤代碼

| 端點 | 成功 | 意思 |
|---|---|---|
| `POST /api/v1/uploads` | 201 | 建一批：`declared`、`share_out_of_scope`、`file_count`（≥1）。回批次的 ID |
| `PUT /api/v1/uploads/{batch_id}/items` | 201 | 收一份：本文是 PDF 原始內容（`application/pdf`），檔名放 `X-Radar-Filename`（百分比編碼的 UTF-8）。回項目的 ID、狀態、大小 |

| 錯誤代碼 | HTTP | 什麼時候 |
|---|---|---|
| `upload_not_configured` | 503 | 沒設定物件儲存 |
| `upload_too_many_files` | 422 | 一批的份數超過上限（建批次時看宣告的份數；收檔時看已經收了幾份） |
| `upload_too_large` | 413 | `Content-Length` 宣告的或實際收到的超過單檔上限 |
| `upload_not_pdf` | 422 | 開頭不是 `%PDF-` |
| `upload_quota_exceeded` | 409 | 勾了聲明、收下這份會超過配額加寬限 |
| `request_invalid` | 422 | 勾了聲明又要分享範圍外的、份數 0、檔名不收、`Content-Length` 不是數字 |
| `not_found` | 404 | 批次不存在或是別人的（兩者一樣，一個位元組都不讀） |
| `request_rejected` | 400 | 瀏覽器中途斷線 |

## 決定

### 1. 一份一個 `PUT`，本文是原始內容

- 考慮過：multipart 表單；一個請求傳整批；原始內容的 `PUT`。
- 決定：一份一個 `PUT`，本文就是 PDF，檔名放標頭。
- 理由：multipart 要先解析表單，FastAPI 會把檔案整個先收進暫存檔；原始內容可以直接用 `request.stream()` 一塊一塊
  交給物件儲存，記憶體不隨檔案大小增加。一份一個請求，一份失敗不影響其他份。
- 取捨：檔名不能放本文，只能放標頭（要百分比編碼）；前端要自己一份一份送。

### 2. 邊收邊檢查，超過就停

- 收一塊就累計大小、算 SHA-256、查開頭；超過上限的那一塊就丟錯，不再讀後面的內容。`Content-Length` 先宣告超過的，
  一個位元組都不讀。
- 交給物件儲存的那一層每次最多拿 8 MiB（`upload_fileobj` 分段上傳要的大小），所以 api 的記憶體上限固定。
- 檢查沒過、斷線、寫入失敗：作廢這次寫入、刪暫存檔、不建列。
- 取捨：開頭只看 `%PDF-`，內容是不是真的 PDF 留給子行程判斷（讀不了就 `failed`）。

### 3. 配額：鎖住上傳者再寫紀錄

- 考慮過：不鎖、靠事後清理；整張表鎖；每位上傳者一把交易層級的 advisory lock。
- 決定：寫 `upload_item` 的交易先拿 `upload_owner:<成員 ID>` 這把鎖（`named_lock_key`），重新確認批次、份數，
  勾了聲明的再用 `count_upload_quota` 判斷「已算的＋等著的＋這份 ≤ 配額＋寬限」。辨認讀不了、要變 `failed` 時
  同一把鎖、判斷「已算的＋這份 ≤ 配額」，放不下改 `over_quota` 並放掉保存的那一份（ADR-0013「保存的 PDF」第 9 點）。
- 理由：三份同時送出時，沒有鎖會三份都看到「還放得下」；鎖只鎖同一位上傳者，不同成員互不影響。
- 取捨：同一位成員同時送的檔，寫紀錄那一步排隊（毫秒級）。沒勾聲明的不檢查配額（不會留檔）。

### 4. 收完之後的固定順序與誰來收拾

勾了聲明的：寫紀錄（`received`）並完成交易 → 複製到 `pdf/` → 短交易鎖住重讀、還沒放掉才記 `stored_at`（已經放掉就
把剛複製的放掉）→ 刪暫存 → 排入 `pdf` 佇列。沒勾聲明的：寫紀錄 → 排入。交易之後任何一步失敗只記警告、不排入，
交給 sweep（`received` 卡 30 分鐘）與辨認工作補做。

| 在哪一步之後當掉 | 留下什麼 | 誰收拾 |
|---|---|---|
| 寫紀錄之後、複製之前 | `received`、沒有 `stored_at`、暫存在 | sweep 補排；辨認工作先補搬 |
| 複製之後、記 `stored_at` 之前 | 同上，`pdf/` 也有一份 | 辨認工作補搬（重複複製覆蓋同一份） |
| 記 `stored_at` 之後、刪暫存之前 | `stored_at` 有值、暫存在 | 辨認工作再刪一次暫存 |
| 刪暫存之後、排入之前 | `stored_at` 有值、只有 `pdf/` 那份 | sweep 補排 |
| 寫紀錄之前 | 暫存檔（沒有列） | ADR-0013 第 2 道防線（清孤兒暫存，6.7） |

補搬時來源不在：鎖住重讀，`stored_at` 有值就當搬好了；已經放掉就不動；都不是才標 `expired`。

- 取捨：sweep 只看 `received`；`identifying` 卡住（讀到一半 worker 死掉）留給 6.4 一起處理。物件儲存長時間不通時，
  sweep 會每輪重排同一份（工作本身會先查狀態、不會重讀）。

### 5. 辨認工作 `identify_upload(upload_item_id)`（這一輪做到讀前幾頁）

`received` → `identifying` → 讀。讀好了存 DOI、標題、頁數，狀態留在 `identifying`；沒勾聲明的立刻刪暫存並記
`tmp_deleted_at`（FR-49）。讀不了 → `failed`（暫存不刪，留給重試）。沒勾聲明而暫存已經不在 → `expired`；勾了
聲明而保存的那一份不在 → 當成讀不了。已經讀過（頁數有值）的不重讀。

### 6. 讀 PDF 的子行程

- 考慮過：在 worker 行程裡直接用 pypdf；用 `multiprocessing`；用 `subprocess` 開一個乾淨的 Python。
- 決定：`subprocess` 開 `python -I -m radar.adapters.pdf.child <檔案> <頁數>`。
  - 環境只有 `PATH` 與 `MALLOC_ARENA_MAX=1`，不繼承任何秘密；`-I` 不讀使用者的 site-packages 與環境變數。
  - 新的行程群組（`start_new_session`）；時間到用 `killpg(SIGKILL)` 結束整個群組並 `wait` 回收（不留殭屍）。
  - 記憶體：子行程自己開一條監看執行緒（每 20 ms 看 `ru_maxrss`，超過就以代碼 4 結束）；Linux 另外設
    `RLIMIT_AS`。macOS 沒有可靠的 `RLIMIT_AS`，所以兩個平台都靠監看執行緒。
  - 輸出：只回一行 JSON（`doi`、`title`、`page_count`），父行程最多讀 16 KiB，並當使用者輸入驗證：鍵完全一樣、
    標題 ≤ 500 字、頁數 1～100,000、DOI 用 `normalize_doi`（不對就當沒有）。其他不對都算 `output_invalid`。
  - PDF 從物件儲存一段一段（1 MiB）寫進本機暫存資料夾給子行程讀，讀完（成功或失敗）都刪。
- 理由：pypdf 解析惡意 PDF 可能吃光記憶體或卡住；放在子行程裡，最壞只是這一份 `failed`，worker 照常處理下一份。
  pypdf 只在子行程 import，api 與 worker 都不載入。
- 取捨：每份多開一個 Python 行程（約 0.2 秒）；記憶體上限靠取樣，可能超過一點才被發現（20 ms 內）。真的峰值
  在第二個 PR 量。

上限都在 `config/uploads.yaml`：一批 100 份、單檔 50 MiB、配額 1500 MiB、寬限 50 MiB、讀 3 頁、子行程 200 MiB、
30 秒。

### 7. 只有四個 port

讀 PDF 不加 port（ADR-0001）：services 收一個 `ReadPdfHead` 型別的函式，worker 組裝時給子行程的版本，測試給假的。
物件儲存的 port 加 `copy`、`get_into`、`discard_tmp`；`discard_tmp` 動手前先擋非暫存區的鍵，只有
`discard_upload_tmp` 呼叫（架構測試守）。

### 8. api 多一條佇列連線

api 排入工作要一條 Procrastinate 連線。它是第一次排入時才開（`LazyJobEnqueuer`），最多 1 條，沒有算進原本
8 條的連線預算；要不要把預算改成 9 或從資料庫連線池分一條出來，留給主對話決定。

## pypdf

版本 7.3.1，BSD-3-Clause。架構文件寫的 7.0.1 已經過時，以這裡為準。

## 名詞

- **原始內容的上傳**：請求的本文就是檔案本身，不包一層表單。
- **advisory lock（建議鎖）**：PostgreSQL 依一個數字給的鎖，不鎖任何一列；同一個數字同時只有一個交易拿得到。
- **行程群組**：一個行程和它開出來的子孫；結束群組就一次全部結束。
- **殭屍行程**：已經結束、但父行程還沒回收的行程。
