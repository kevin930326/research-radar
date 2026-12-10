# ADR-0076：每日題數與問答紀錄——存哪些、扣哪些、什麼時候擋、兩張表、五個端點

- 狀態：已接受（Kevin 2026-12-10，PR #221 合併）
- 日期：2026-12-09
- 對應：epics Story 5.3、FR-31、FR-35、NFR-16；架構文件 AD-4、AD-13、AD-18、AD-26、AD-27 與「背景進度」那一列（`GET /api/v1/me/status`）；
  ADR-0006（問答串流與出處驗證）、ADR-0072（問答的串流端點，`on_answer` 接點）

## 背景

Story 5.2（ADR-0072）交出了問答的串流端點，正常結束、送 `done` 之前會叫一次 `on_answer`，帶完整的
`QaAnswer`，但正式的組裝沒有傳它：問答不留紀錄、也不扣題數。5.3 要接上：

- 每位成員每天能問的題數有上限（預設 100），用完要擋；畫面要知道還剩幾題。
- 成員要能看、能刪自己的問答紀錄；只有本人讀得到；刪了就真的刪掉。
- 真實的提問不能被拿去做評估（FR-31）。

## Kevin 的決定（2026-12-09）

1. **問答紀錄存四種結果**：`answer`、`not_found`、`count_redirect`、`research_question`。
   `retrieval_only`（額度用完、改成找論文）不存。扣題數的規則不變（只有有出處的 `answer` 扣）。
2. **冒煙題的題目不存資料庫**：`radar eval qa-smoke` 每次從標準輸入讀 CSV（Story 5.6，這一輪不做；
   之後在這份 ADR 補一節或另開一份）。

## 顧問照文件定的事（每一條：考慮過的選項、決定、理由、取捨）

### 1. 哪些情況不存、不扣

- 選項：甲、照 ADR-0006「取捨」：中途離開、逾時、失敗都不存不扣；乙、失敗也存一筆「失敗」紀錄。
- 決定：甲。回答到最後沒有任何通過驗證的出處：紀錄的 `route` 記成 `not_found`、不扣（ADR-0006）。
  `on_answer` 已經叫過、`done` 才送不出去的那一刻：算已經回答，照存、照扣（ADR-0072）。
- 理由：使用者沒拿到完整回答，不該占他的題數，也不該在紀錄裡留一筆半截的回答。
- 取捨：失敗的題目沒有紀錄可查；費用照樣進帳本（帳本自己的交易，ADR-0009）。

### 2. 題數用完時擋在哪裡

- 選項：甲、開串流之前一律擋（不分路由）；乙、先問模型、知道路由之後只擋 `answer`。
- 決定：甲。回 429 與新的固定代碼 `qa_daily_limit_reached`（problem+json、`Cache-Control: no-store`）。
  不檢索、不呼叫模型、不建 run、不記帳。搜尋與其他頁面照常。題數看兩次：建串流回應之前一次（用完的人
  不必等名額），**拿到同時串流的名額之後、送標頭之前再一次**（工作執行緒裡查資料庫；用完一樣回一般的
  429，名額在同一個 `finally` 還）。第二次是審查 C-H1 補的：只看第一次時，前一題可能剛好在「第二題看完
  題數、還沒拿到名額」之間扣完最後一題、還掉名額，第二題照樣開串流——同時串流上限是 1 時也會多扣。
- 理由：事前不知道這一題會走哪一條路由；乙要先花一次模型呼叫才知道要不要擋。
- 取捨：題數用完時連不扣題數的計數題、研究問題請求也問不了（畫面會說明）。

### 3. 剩餘題數從哪裡拿

- 選項：甲、只放 `done`；乙、只放 `/me/status`；丙、兩邊都給。
- 決定：丙。`done` 多一個 `remaining_questions`（預設 null：沒有接題數的呼叫端不帶）；
  `GET /api/v1/me/status` 這一輪先建，只放問答的三個欄位（今天剩幾題、每天上限、問答是否熔斷）；
  上傳的欄位 Story 6.4 之後加。
- 理由：問完一題時畫面直接用 `done` 的數字更新；剛打開頁面時要另外問一次。
- 取捨：兩個地方的數字由同一個函式算（`services/qa_history`），不會各算各的。

### 4. 每天上限放哪裡

- 選項：甲、`config/retrieval.yaml`（問答的數字已經在這裡：`qa_candidate_count`、`qa_paper_count`、
  `qa_no_abstract_limit`）；乙、新開 `config/qa.yaml`；丙、環境變數。
- 決定：甲，欄位 `qa_daily_question_limit`，預設 100，只收 1 到 10000 的整數（不收字串、布林），
  啟動時讀檔驗證（AD-18）。正式組裝把它放進 `QaHistorySetup`；串流用的 `QaSetup` 也帶著同一份設定，
  所以 `build_qa_routes` 不用多必填參數。
- 理由：問答的設定已經集中在這個檔；新開一個檔只放一個數字，多一個讀檔的地方。
- 取捨：檔名叫「retrieval」卻放了題數；檔裡的註解寫明這一欄是問答的。

### 5. 「原始回應只存在 `qa_log`」怎麼讀

- 選項：甲、存供應商的原始回應；乙、存 `QaAnswer`。
- 決定：乙。存的是 `QaAnswer`（驗證過的段落、出處、來歷），不存供應商的原始回應（串流拿不到完整的
  原始回應，也不為此改閘門）。ADR-0006 加註。
- 理由：串流時拿到的是一段一段的事件；`QaAnswer` 才是畫面要重現的東西。
- 取捨：之後要查「模型原本寫了什麼」只能靠帳本的長度與 request ID（NFR-15），沒有全文。

### 6. 什麼時候檢查、什麼時候加一；同時串流會多幾題

- 選項：甲、開始時檢查、正常結束才加一；乙、開始時先預扣、失敗再退回。
- 決定：甲。加一用一句原子的 `INSERT … ON CONFLICT (owner_id, usage_date) DO UPDATE SET
  question_count = qa_usage.question_count + 1 RETURNING question_count`：兩條同時結束時第二條等第一條
  的列鎖、再加一，兩題都算到。
- 理由：乙要處理「預扣之後中途離開」的退回，失敗的路徑都要記得退，容易漏。
- 取捨：同一位成員同時開好幾條串流時，每一條開始時都看到「還有題數」，一天最多會超過上限
  「同時串流上限 − 1」題（`RADAR_QA_MAX_CONCURRENT_STREAMS` 預設 4 → 最多 103 題）。接受：這是全站的
  串流上限，一個人要同時開 4 條才會發生，多出的費用有預算熔斷擋著。這個上界成立的前提是「拿到名額之後
  再看一次」（第 2 點）：在那一刻之前扣完的題都看得到；之後才扣的題，一定是當時也占著名額、和這一題
  同時在跑的，最多「上限 − 1」條。已用的比上限多時，剩餘題數夾在 0（`/me/status` 與 `done` 都不會是
  負數），照樣擋。
- 「照存照扣」的分界：`_done` 最後一次看取消旗標時，伺服器還沒觀察到取消的那一刻（`services/qa.py`
  的 `_QaStream._done`）。在那之前已經離開的，不存、不扣；在那之後才到的斷線，一律當成「回答已經產生之後
  才離開」，照存照扣（ADR-0072 的取捨），`done` 送不出去也一樣。要交出去的東西先組好、再看旗標（審查
  C-H2），讓看完旗標到開始存紀錄之間沒有別的步驟。
- 看完旗標、還沒開始存的那一小段不加鎖（審查 R-H1）：斷線訊號本來就是非同步從網路到達，在這一小段
  才到的離開，和存紀錄已經在跑時才到的離開，伺服器分不出來（兩種都是最後一次檢查時，伺服器還沒觀察到
  取消），資料上也一樣（都存了、扣了）；加鎖只是把同一條分界換個名字，不會讓哪一種離開少扣一題。這裡
  不保證瀏覽器已經收到出處：`send()` 做完只代表事件交給了伺服器（ADR-0072），瀏覽器可能更早就離線了
  （審查 R2-L1）。

### 7. 存紀錄與加一在同一個交易

- 決定：同一個交易；失敗就照現在的行為送 `error`、不送 `done`，兩邊都不留。
- 理由：只存不扣（或只扣不存）都會讓紀錄和題數對不起來。
- 取捨：加一失敗時，這一題的紀錄也不見了（使用者看到錯誤，可以再問一次）。

### 8. 紀錄存什麼、端點怎麼分

- 決定：紀錄存 `QaAnswer`、問題原文、範圍、「可能相關、但沒有摘要」清單、時間（應用程式的時鐘寫入）。
  清單端點回摘要（每筆的 ID、問題、路由、時間）＋ `next_cursor` ＋ `total`，一次 20 筆、新到舊；
  單筆端點回完整內容。
- 理由：5.5 要「點一筆看當時的回答」「再載入 20 筆」；清單只要標題列，不必一次帶 20 份回答。
- 取捨：看一筆要多打一次請求。

### 9. `QaAnswer` 加 `topic_key`

- 決定：可空、預設 None（計數題導流帶的主題 key，只有 `count_redirect` 能帶，模型驗證擋住其他路由）。
  寫法是 `Field(default_factory=…)` 而不是 `= None`：`= None` 時 Pydantic 產生的 schema 帶
  `"default": null`、FastAPI 替回應模型（單筆紀錄）產生的不帶，`openapi.json` 裡的 `QaAnswer` 會和
  單元測試逐字比對的結果不同；`default_factory` 兩邊都不寫進 schema（`json_schema_extra` 被架構測試
  禁止）。
- 架構文件不改；**AD-13 的 `qa_log` 欄位清單少了 `topic_key`**（它在 `answer` 的 JSON 裡，不是獨立的欄）。

### 10. `qa_usage` 的主鍵

- 選項：甲、複合主鍵（成員, 日期）；乙、uuid 主鍵＋（成員, 日期）UNIQUE。
- 決定：乙。日期欄叫 `usage_date`（`*_at` 一定是 timestamptz）。
- 理由：架構文件允許複合主鍵，但 schema 體檢的例外清單要跟著改；乙不用改。
- 取捨：多一個用不到的 `id` 欄與一個索引。

### 11. 只給擁有者讀

- 決定：兩張表都有 NOT NULL 的 `owner_id`，列進 `PRIVATE_TABLES` 與 `MEMBER_TABLES`；讀取只走
  `repo/visibility.visible_owner_only_rows`：成員只看自己的列（管理者也一樣），系統與公開身分**直接丟錯**
  （這兩張表沒有任何系統或公開的讀法，評估指令也就讀不到，FR-31）。架構測試另外確認評估的模組沿著
  import 走不到問答紀錄的模組、也不寫兩張表的名稱。
- 取捨：之後真的要讓系統工作讀（例如成員離開時的刪除），要另外寫並記稽核。

### 12. 刪除

- 決定：直接刪，不複製到 `deleted_record`（AD-26 的例外）；稽核事件只記「有刪除」：動作
  （`delete_qa_log`／`delete_all_qa_logs`）、目標類型 `qa_log`、`target_id` 是 null、`detail` 只有
  `deleted_count`（不記問題、回答、紀錄 ID）。「全部刪除」在後端刪這個人的全部紀錄（包含畫面還沒載入的），
  一筆都沒刪到時不寫稽核。刪紀錄不動 `qa_usage`；遷移另外收回應用程式角色對 `qa_usage` 的 DELETE、
  對 `qa_log` 的 UPDATE，`qa_usage` 的 UPDATE 只給 `question_count` 一欄（加一的 upsert 只改它，成員與
  日期改不了；審查 A3）。TRUNCATE、REFERENCES、TRIGGER 本來就沒有（0001 的預設權限），遷移測試逐項核對。
- 取捨：稽核看不出刪的是哪一筆（這正是要的）。

## 執行端定的細節

- **日期**：台北時間（`domain/snapshot.DATA_TIMEZONE`）。加一時取「結束那一刻」的時鐘：跨過午夜才結束的
  題算在新的一天；開始時的檢查用開始那一刻。台北午夜＝UTC 16:00。
- **沒有 Anthropic 金鑰時**：問答本身回 503 `qa_not_configured`；紀錄端點與 `/me/status` 照樣用資料庫組好
  （`build_qa_routes` 的 `setup` 是 None 時，給了 `history` 就照樣組）。`install_api_routes` 沒有多必填參數。
- **權限**：新動作 `ask_question`（任何成員）、`delete_qa_log`（只有本人）；會改資料的 services 動手前
  `require(...)`（AD-27）。
- **讀回的內容當使用者輸入驗**：`answer`、`no_abstract` 讀回時再經 Pydantic 模型驗；單筆驗不過當成不存在
  （和真的不存在一樣的 404），記一筆只有錯誤類別的警告。資料表的 CHECK 另外擋 `retrieval_only`、`answer`
  裡的 `route` 和欄位不一致、範圍不是三種、問題超過 2000 字。清單的四個欄位（ID、問題、路由、時間）都有
  資料表的型別與 CHECK 擋著，正常讀回不會驗不過；萬一驗不過（例如約束被拿掉），記同一種只有錯誤類別的
  警告後回 500 `internal_error`（帶 `no-store`），不當成 cursor 不對（審查 A5）。這個 500 在 api 就轉好，
  不交給全站的未處理錯誤（那裡會記 traceback）；services 丟的錯誤不帶 pydantic 的訊息、也沒有例外鏈
  （在 `except` 外面才丟——只寫 `from None` 仍留著 `__context__`，Starlette 的中介層會把它接回來），
  所以日誌裡不會出現驗證訊息裡的 `input_value`（可能是問題原文，審查 R-H2）。單筆那一路不往外丟例外，
  只記錯誤類別。
- **清單與總筆數同一份快照**：兩句查詢在同一個唯讀、REPEATABLE READ 的交易
  （`Database.read_only_snapshot_transaction`）裡讀，中間有別的請求刪紀錄時這一頁的筆數和 `total` 仍對得上
  （審查 C-M6）。
- **分頁位置**：和文獻庫同一種寫法（時間＋ID 的 URL 安全 base64），不是它產生的字串回 422；位置字串本身不帶
  擁有者，拿別人的位置來翻也只翻得到自己的紀錄。
- **清單的 `route` 只列四種**：`QaHistoryItem.route` 是四種值的 Literal（和 `QaRoute` 的四種一樣，單元測試
  核對），`openapi.json` 與前端型別不會出現 `retrieval_only`（審查 C-L1）；串流共用的 `QaRoute` 仍是五種。
- **刪單筆回 200 與 `{"deleted_count": 1}`**：不是 204，權限框架要求成員 A 的對照是 200 而且有本文。

## 端點

| 方法與路徑 | 名稱 | 回應 | 別人的／不存在 |
|---|---|---|---|
| `GET /api/v1/qa/history?cursor=` | `list_qa_history` | `QaHistoryPage`：`items`（ID、問題、路由、時間）、`next_cursor`、`total` | 空清單、`total` 0 |
| `GET /api/v1/qa/history/{entry_id}` | `get_qa_history_entry` | `QaHistoryEntry`：問題、範圍、`QaAnswer`、沒有摘要的清單、時間 | 404 `not_found` |
| `DELETE /api/v1/qa/history/{entry_id}` | `delete_qa_history_entry` | `QaHistoryDeleted`：`{"deleted_count": 1}` | 404 `not_found`（別人的那筆不動） |
| `DELETE /api/v1/qa/history` | `delete_all_qa_history` | `QaHistoryDeleted`：刪了幾筆 | 只刪自己的 |
| `GET /api/v1/me/status` | `get_member_status` | `MemberStatus`：`remaining_questions`、`daily_question_limit`、`qa_retrieval_only` | 只回自己的數字 |

都要登入（401）、比對 `X-Radar-Expected-Member`（409／400）、回應不快取；兩個刪除要本站的 `Origin`（403）。
問答紀錄沒有組進來時（`openapi.json`、沒組問答的測試）五個端點照樣在，一律回 503 `qa_not_configured`。
權限框架：清單、單筆、刪單筆登記換人測試＋金絲雀；「全部刪除」與 `/me/status` 登記豁免（比照登出），
另有整合測試守住「只刪自己的 45 筆、別人的 3 筆不少」與「A 用掉的題數不影響 B 看到的剩餘題數」。

## 存下來的論文 ID 之後變成看不到時

紀錄裡只有論文 ID（出處段與沒有摘要的清單），沒有標題。畫面要顯示標題時用既有的論文端點另外查；那篇論文
之後變成本人看不到（例如從私人文獻庫移除、被隱藏），查回 404，畫面顯示「這篇論文已看不到」之類的固定字，
不會從紀錄裡洩漏標題或摘要。紀錄裡的 ID 本來就是本人當時看得到的，不另外清掉。

## 後果

- 問答每一題正常結束多一個交易（一句 INSERT、一句 upsert）；開始時多兩句查詢（建回應前、拿到名額後各一）。
- 前端（5.4、5.5）拿得到：`done.remaining_questions`、`/me/status`、紀錄清單與單筆、兩個刪除、429 的固定代碼。
- `openapi.json` 的 `QaAnswer` 多了 `topic_key`，`QaDoneEvent` 多了 `remaining_questions`。

## 名詞

- **每日題數（`qa_usage`）**：每位成員每天（台北時間）用掉幾題問答的計數；只有有出處的回答才算一題。
- **問答紀錄（`qa_log`）**：成員自己問過的題目與當時的回答，只有本人看得到，可以刪。
- **原子的加一（upsert）**：「沒有就新增、有就加一」用一句 SQL 做完，兩個請求同時來也不會少算。
