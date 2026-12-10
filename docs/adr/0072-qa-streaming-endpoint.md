# ADR-0072：問答的串流端點——兩個解析器怎麼串、閘門的串流入口、中途停掉的記帳、SSE 事件進 `openapi.json`、同時串流的上限、問答不翻譯

- 狀態：已接受（Kevin 2026-12-09，PR #217 合併）
- 日期：2026-12-08
- 對應：epics Story 5.2、FR-28、FR-29、FR-31、NFR-2、NFR-3、NFR-15、NFR-19；架構文件 AD-8、AD-11、AD-13、AD-21；
  ADR-0006（問答串流與出處驗證，**這份照它做**）、ADR-0009（模型與閘門）、ADR-0068（查詢翻譯）、ADR-0071（問答的閘門入口與候選）

## 背景

ADR-0006 決定了問答「邊串流邊驗證出處」與六種 SSE 事件；Story 5.1（ADR-0071）交出一次拿完的版本：
`services/qa.answer_question` 經閘門 `run_qa_answer_job` 呼叫 `provider.complete`。5.2 要把它變成瀏覽器
看得到的串流端點，還有幾件事 ADR-0006 沒寫到：

- 路由解析器（5.1 的 `QaOutputParser`）與出處驗證（這一輪新寫的 `domain/citations.py`）怎麼接；解析器在
  結尾才做最後判定（`finish()`），判定失敗時已經送出的字怎麼辦。
- `LlmProvider` 只有一次拿完的 `complete`；閘門要怎麼加串流，5.1 的測試一條都不准動。
- 串流中途停掉（`research_question` 讀到第一行就停、瀏覽器離開）時已經花了錢，帳一定要記，但拿不到
  供應商結尾的累計用量。
- OpenAPI 不描述 SSE，事件模型要怎麼進 `openapi.json` 讓前端產生型別。
- api 主機只有 350 MB、前面是 Cloudflare Tunnel：同時幾條串流、回應標頭怎麼設。
- Kevin 2026-12-08 決定：問答的檢索一律不翻譯（翻譯開關只管「找論文」）。

## 考慮過的選項

### 閘門的串流入口

| | 做法 | 好處 | 壞處 |
|---|---|---|---|
| 甲 | 另開 `run_qa_stream_job`，複製固定步驟 | 5.1 那條一行不動 | 放行、預算、prompt、建 run 的步驟兩份，改一邊容易漏另一邊 |
| 乙 | `run_qa_answer_job` 加一個可選的 `on_step`；給了就串流，沒給照 5.1 呼叫 `complete` | 固定步驟只有一份；5.1 的測試照跑（沒給 `on_step`） | 同一個函式兩種呼叫方式（差在第 5～7 步） |
| 丙 | 全部改成串流，`complete` 不用了 | 只有一條路 | 5.1 的測試替身只有 `complete`，測試要改（不准） |

### 事件怎麼進 `openapi.json`

| | 做法 | 好處 | 壞處 |
|---|---|---|---|
| 甲 | 200 的內容型別寫 `text/event-stream`，schema 指向事件目錄 | 規格檔最貼近實際 | orval 會替「不是 JSON 的內容型別」產生一段判斷 `content-type` 的程式；前端的 Tailwind 建置檢查把那個字串當成不存在的類別，前端測試全紅（`web/` 這一輪不准改） |
| 乙 | 200 不列內容型別，事件目錄 `QaStreamEvents` 與保存用的 `QaAnswer` 直接放進 components | 前端照樣產生每種事件的型別；產生的程式乾淨 | 規格檔的 200 沒寫內容型別（只在說明裡寫 `text/event-stream`） |
| 丙 | 每種事件另開一個假端點 | 型別也產生得出來 | 多了不存在的端點，換人測試的登記表與端點清單都要跟著假 |

### 同時串流的上限

| | 做法 | 好處 | 壞處 |
|---|---|---|---|
| 甲 | 不設 | 簡單 | 一條串流占一條工作執行緒（anyio 預設 40 條，所有同步端點共用）；串流多了，找論文、論文頁也排不到執行緒 |
| 乙 | 設上限，超過排隊 | 不拒絕 | 排隊的請求一樣占著連線與 Cloudflare 那一段，等的人看不到任何東西 |
| 丙 | 設上限，超過馬上回 429 | 其他端點永遠有執行緒；前端可以說「稍後再問」 | 尖峰時有人要再按一次 |

## 決定

### 1 兩個解析器怎麼串

- 閘門（`services/llm_gateway._stream_qa_call`）每收到一段文字，先餵 5.1 的 `QaOutputParser.feed`：第一行
  扣住、判定路由，之後的字逐字檢查（控制字元等，5.1 的規則）。判定失敗（第一行不在清單、出現不收的字）
  → 馬上停止向模型要字，run 記那個原因。
- 通過的那一段（`step.text`）交給呼叫端的 `on_step`（`services/qa._QaStream._on_step`）：第一次拿到路由時
  送 `route`；`answer` 的字再餵 `domain/citations.CitationFilter.feed`，產生文字段、出處段、丟掉的片段，
  依序送 `text`、`citation`（丟掉的不送、只計數）。非回答路由的字一個都不送。
- 結尾：閘門呼叫 `parser.finish()` 做最後判定（例如 `answer` 後面只有空白 → `qa_answer_empty`）；通過了
  `services/qa` 才呼叫 `CitationFilter.finish()`（扣著的 `[數字` 沒等到 `]` → 丟掉、計數），組 `QaAnswer`、
  送 `done`。
- **判定在送出一部分文字之後才失敗**（中途出現不收的字、`finish()` 不過、模型中途出錯）：送 `error`，
  之後不送 `done`，不產生 `QaAnswer`。已經送出的 `text` 收不回來；前端收到 `error` 要把這一題已經畫出的
  字換成錯誤畫面（5.4 的事）。出處段不受影響：送出去的每一個 `citation` 都已經查過編號表。
- 出處驗證的細節（`domain/citations.py` 的模組說明是準）：扣住上限 12 個字元含開頭的 `[`、收尾的 `]`
  不算（最長的出處是 `[`＋11 位數字＋`]`）。**丟掉一段之後，前後的字不准拼成出處**（審查 C1）：丟掉之後
  如果送出的文字最後一個字是 `[`（例如 `[[99]99]` 的第一個 `[`），後面緊接著的數字先扣住，**這段扣住只在
  數字期間**（審查 N2）：遇到 `]` → 扣住的數字連 `]` 一起丟掉、計數，不會變成出處；遇到不是數字也不是
  `]` 的字 → 只丟掉扣住的數字（計數），這個字照一般文字重新判斷。所以 `[[99]2項發現 [1]` 後面的 `[1]`
  照常是出處，不會被前面的垃圾吃掉（否則唯一的出處沒了，整題會變成 `not_found`）。扣住上限（算進那個
  已經送出的 `[`）、換行、結束的規則照舊。所以把文字段接起來（跳過丟掉的段）任何地方都不會出現 `[`
  後面接數字（性質測試守）。`[[1]]` 照舊是文字 `[`＋出處 1＋文字 `]`。一般的扣住（`[` 後面接數字）
  照 ADR-0006 扣到 `]`、換行或上限，這一輪沒有改。
- `answer` 結束時一個出處都沒通過：`done.grounded` 為假；`QaAnswer.route` 記成 `not_found`、`segments`
  是空的（ADR-0006）。已經送出的文字由前端換成「找不到」的畫面。

### 2 閘門的串流入口與 `answer_question` 的去留

- `LlmProvider` 加一個方法 `stream_complete(request)`（同一個 port 加方法，不是新的 interface），回一個
  generator：`LlmStreamOpened`（HTTP 串流開好了，帶回應標頭的 request ID；審查 C4）→ `LlmStreamStarted`
  （`message_start` 的確切輸入 token、response ID、request ID）→ `LlmStreamText`…（中間穿插
  `LlmStreamUsage`：`message_delta` 的累計用量，審查 C6）→ `LlmStreamFinished`（和 `complete` 一樣判讀過的
  `LlmResult`，拒答、截斷在結尾丟，帶結尾的累計用量）。任何地方都可以夾沒有內容的
  `LlmStreamProgress`（審查 C2）：Anthropic adapter 對**每一個供應商事件**都交一個事件出去，沒有東西要交
  的（`ping`、區塊開關、思考的字、不認得的事件）就交進度；開串流的每次重試之前（退避等完之後）也交一個。
  它只是把控制權交回閘門，讓閘門看取消旗標；假模型不送（5.1 的測試與假模型吃的 `Completion` 都不變）。
  呼叫端 `close()` 就關掉連線（不再向模型要字，也不再重試）。重試只在開串流那一刻（和 `complete` 同一套
  stamina 設定）；`LlmStreamOpened` 之後出錯不重試（重試會重送已經送給瀏覽器的字）。
  - Anthropic adapter 照 SDK 2.7.0 的正式寫法：`messages.create(..., stream=True)`，參數和 `complete` 一樣
    （不給工具、不開思考）；原始事件用自己的 Pydantic 模型驗過才用，**終止事件也驗**（`content_block_stop`
    的 `index`、`message_stop` 的資料；審查 C7），並追蹤文字區塊開關：`content_block_stop` 之後同一個區塊
    又來字 → 格式不對。串流中途的 `error` 事件 → 對應的 `LlmError`；沒有 `message_stop` 就結束 →
    `llm_connection_error`；中途讀取逾時 → `llm_timeout`、連線斷掉 → `llm_connection_error`；
    `message_stop` 之前沒有 `message_delta` → `llm_malformed_response`（**不帶用量**，開始時的輸出數字
    不當確切值，審查 A2）。中途的錯誤都帶 request ID（審查 A5）；不論怎麼結束，回應都關掉。
  - `FakeLlmProvider.stream_complete` 吃同一種排好的 `Completion`，照 `stream_chunk_size` 切段；測試可以
    指定第幾段之後丟錯、每段之前叫一個回呼（用來數開著的交易）、看被要了幾段。
- 閘門選**乙**：`run_qa_answer_job(..., on_step=None)`。給了 `on_step` 就走串流（第 5～7 步在
  `_stream_qa_call`），沒給照 5.1 呼叫 `complete`。放行 → 預算 → prompt → 建 run → 呼叫 → 記帳的固定順序
  只有一份。取得 generator（`provider.stream_complete(request)` 這個呼叫本身）也在錯誤處理裡：包裝器在
  回 generator 之前就丟，一樣照第 3 節收尾、run 不留在 `running`（審查 C8）。呼叫模型期間不開著資料庫交易（整段串流都算；整合測試在每一段之前查 `pg_stat_activity`）。
- **端點走 `stream_question`**（`services/qa.py`）。`answer_question` 留著當「一次拿完」的版本：兩條共用
  第 1～6 步（`_candidates`，含不翻譯）與同一個閘門入口，規則只有一份。它現在沒有正式的呼叫端；留著是因為
  5.1 的測試（不准改）用只有 `complete` 的替身測它，而且 Story 5.6 的評估不需要串流、可以直接用它。要不要
  之後刪掉（連同改寫 5.1 的測試）列成 Kevin 的決定。

### 3 中途停掉怎麼記帳

- 正常收完：照供應商結尾的累計用量記（`message_delta` 的 `usage` 是累計的），`stop_reason` 是供應商給的。
- 中途停掉的四種情況，`llm_call.stop_reason` 記這個系統自己的標記（不是供應商的值）：
  - `stream_stopped_after_route`：`research_question`，讀到第一行就停（run 是 `succeeded`）。
  - `stream_stopped_client_left`：瀏覽器離開（run 是 `failed`，原因 `qa_client_disconnected`；這個代碼不
    送給瀏覽器）。
  - `stream_stopped_invalid`：解析器判定失敗，不再要字（run 記那個原因）。
  - `stream_stopped_error`：收字途中供應商出錯，或呼叫端丟了例外（run 記錯誤代碼）。
- 這四種的用量是**估的，寧可多記不少記**（審查 C4、C6 之後分三層）：
  - 輸入 token：有 `message_delta` 的累計用量就用它的、否則用 `message_start` 的確切數字；**HTTP 串流已經
    開了、`message_start` 卻還沒到**（例如只收到 `ping` 就斷）→ 用送出前估的輸入 token（閘門算大小時的
    同一個數字）。
  - 輸出 token 取「最近一次 `message_delta` 的累計數」、「`message_start` 給的數字」與「已收到的字照估輸入
    的同一個公式估出來的數字（UTF-8 位元組 ÷ `bytes_per_token` ＋ `overhead_tokens`）」的最大者。只有
    `message_start` 的數字時一律走估算，不當確切值。
  - request ID：`message_start` 有就用它的，否則用 HTTP 串流開好時拿到的（`LlmStreamOpened`）。
  - 費用照這個用量與送出的模型計價。
- 開串流之前就失敗（連不上、限流，重試用完；或 provider 在第一個事件之前就丟）：供應商沒收下請求、沒有
  用量，不記帳（和 5.1 一樣）。閘門建好 run 之後、開串流之前瀏覽器就離開：不呼叫、不記帳，run 記
  `qa_client_disconnected`。結尾判讀不過（拒答、截斷）：供應商有給確切用量，照確切的記、只存原因代碼。
  `message_stop` 之前沒有 `message_delta`：照上面估的記，拒收原因記 `llm_malformed_response`。
- `llm_call` 的 `output_text`、`raw_response` 一律是 NULL（ADR-0006、ADR-0071）。
- `not_found`、`count_redirect` 照常讀到結尾（拿得到確切用量；模型通常只寫一兩行），但模型寫的字一個都
  不送。

### 4 SSE 事件怎麼進 `openapi.json`

- 端點 `POST /api/v1/qa`（operationId `ask_question`），請求內容 `QaQuestionBody`（`question`、`scope` 是
  `personal`／`lab`／`tracked`，多帶欄位 422；提問的人一律是 session 的成員）。
- 六種事件各一個具名的 Pydantic 模型（`radar/domain/contracts.py`）：`route` → `QaRouteEvent`、`status` →
  `QaStatusEvent`（只帶代碼 `searching`／`composing`，字在前端）、`text` → `QaTextSegment`、`citation` →
  `QaCitationSegment`、`done` → `QaDoneEvent`、`error` → `QaErrorEvent`（只帶 21 個代碼之一，清單外的一律
  `internal_error`）。`text`、`citation` 就是 `QaAnswer.segments` 的兩種段落，同一個模型。
- 選**乙**：200 不列內容型別；事件目錄 `QaStreamEvents`（欄位名＝SSE 的 `event:` 名稱、型別＝那種事件的
  `data:`）與保存用的 `QaAnswer` 由 `entrypoints/api/qa.qa_openapi` 放進 components；錯誤回應（`default`、
  429、503）是 `application/problem+json`。單元測試核對事件名稱表＝目錄的欄位、components 裡的定義和
  Pydantic 產生的一樣、整份規格檔沒有 `text/event-stream` 的內容型別。
- 每個事件是 `event: <名稱>` 一行加 `data: <一行 JSON>` 一行加空行；JSON 會跳脫換行，所以 `data` 一定只有
  一行。
- **`text` 事件的字不加 HTML、不轉義**：它照樣是不可信的字，淨化在前端的 `AiText`（ADR-0006 第 5 點、
  ADR-0010）。

### 5 開串流之前與之後的失敗

- 開串流之前回一般的錯誤回應（RFC 9457）：沒登入 401、`Origin` 不對 403、預期成員不同 409／400（和文獻庫
  同一個比對）、問題空的或超過 500 字或範圍不合法 422 `request_invalid`、問答沒組 503（沒有 Anthropic
  金鑰 `qa_not_configured`，沒有 Cloudflare 金鑰 `search_embedding_unavailable`）、同時串流到上限 429
  `request_rejected`（帶 `Retry-After: 5`）。
- 開串流之後一律用 `error` 事件（不改狀態碼）；`services/qa.stream_question` 把所有例外都換成 `error`
  （日誌只記錯誤類別）。

### 6 瀏覽器離開與工作執行緒

- 端點是同步函式的寫法；回應類別 `QaEventStreamResponse`（`StreamingResponse` 的子類別）自己寫
  `__call__`：問答在一條工作執行緒裡跑（`anyio.to_thread.run_sync`）。
- **送事件**（審查 C5）：工作執行緒的 `emit` 用 `anyio.from_thread.run` 叫事件迴圈上的 `send()`，**等到
  ASGI `send()` 做完（或失敗）才回來**。全站的 `@app.middleware("http")`（Starlette 的
  `BaseHTTPMiddleware`）在中間用一條不留緩衝的通道轉送、還會先多拿一則訊息，所以每個事件後面再送一則空的
  本文：它回來時，前一個事件一定已經交給最外層的伺服器。所以第一個 `status: searching` 真的送出去之前，
  不會開始檢索。
- **取消旗標**（審查 C2、C3）：另一個工作同時讀 `receive()`，收到 `http.disconnect` 就設一個工作執行緒
  看得到的旗標（`threading.Event`），並打斷正在進行的 `send()`。旗標在這幾個地方檢查：送每個事件之前、
  開串流之前（閘門）、閘門**每收到一個事件**（不管有沒有東西要送給瀏覽器：非回答路由送完 `route` 之後、
  第一行還沒收完、出處扣住中都算；供應商只送 `ping` 時靠 adapter 交的 `LlmStreamProgress`，開串流的重試
  之前也一樣，審查 C2）、叫 `on_answer` 之前。看到旗標 → 閘門關掉 provider 的串流（連線一起關，不再向
  模型要字、不再重試），照第 3 節記帳。回應等工作執行緒做完才結束（不留背景工作；uvicorn 關機時也等它）。
- **送東西失敗**（審查 N1）：伺服器的 `send()` 丟錯（事件或保持連線的註解行都一樣）→ 當成瀏覽器離開：設
  旗標，**同時收掉等斷線與保持連線那一組工作**；保持連線的工作送失敗就結束，不回頭再試（`deliver` 看到旗標
  直接回 False、中間沒有等待點，回頭再試會變成卡住整個 api 事件迴圈的空轉）。回應照樣等工作執行緒收尾、
  名額照樣還。現在的 uvicorn＋全站中介層在斷線時不會讓 `send()` 丟錯，這是為換伺服器或拿掉中介層準備的；
  單元測試直接呼叫回應的 ASGI 介面（不經過中介層）重現。
- 檢索完、交給閘門之前就發現離開：不建 run、不呼叫，日誌照樣記一筆「問答：結束」（`client_left`，不含
  問題，審查 O3）。
- 離開時不送 `error`、不產生 `QaAnswer`、不叫 `on_answer`（最後一段文字送出之後、`done` 之前離開也一樣，
  已經花的錢照確切用量記）。
- 工作執行緒裡丟出非預期的例外：日誌只記錯誤類別，送 `error`（`internal_error`），名額照樣還回來。

### 7 同時串流的上限

- 選**丙**：設定值 `RADAR_QA_MAX_CONCURRENT_STREAMS`（預設 4，範圍 1～16），到上限的下一個請求馬上回
  429，不排隊（problem＋`Retry-After: 5`＋`no-store`）。**名額的取得與歸還都在回應的 `__call__` 裡、同一個
  try／finally**（審查 A6）：端點函式只建回應物件、不拿名額，所以請求在 `__call__` 之前就被取消也不會漏掉
  名額；回應結束（含瀏覽器離開、工作執行緒丟例外）時還回來。設定值經 `main()` 的組裝傳到端點（審查 A14）。
- 本機量測（假的回答、不連資料庫、不載入 Anthropic SDK；同一個行程裡同時開 N 條、都停在回答中間）：
  基準 RSS 約 127 MB；N＝4 多 1.8 MB、N＝16 多 3.4 MB、N＝32 多 5.5 MB；每條串流多一條執行緒。記憶體不是
  瓶頸，限制的理由是：
  - 每條串流整段占一條工作執行緒，anyio 預設 40 條、所有同步端點共用；上限 4 留 36 條給其他請求。
  - 每條串流占一條 Anthropic 連線與一份速率額度；實驗室同時問答的人很少，4 條夠用。
  - 資料庫連線只在檢索與記帳的短交易裡用（連線池 8 條），不跟著串流占著。
- 沒有量到的：真的 Anthropic 連線（TLS 與 SDK 的緩衝）每條多多少、正式主機上的數字。api 有 Anthropic
  金鑰時會載入 SDK，峰值 RSS 約多 48 MB（ADR-0029 量的數字），換版後要在主機量一次 api 的記憶體。

### 8 回應標頭與保持連線

- `Content-Type: text/event-stream; charset=utf-8`、`Cache-Control: no-store, no-transform`（不快取、中間的代理不改寫或
  壓縮）、`X-Accel-Buffering: no`（叫反向代理不要攢著）；全站的安全標頭與 request ID 照舊。
- 15 秒沒有事件就送一行 SSE 註解 `: keep-alive`（瀏覽器的 `EventSource` 與讀串流的程式都會略過它），
  避免模型很久沒出字時中間的連線被當成閒置關掉。
- 主機上隔著 Cloudflare Tunnel 實際通不通，這一輪驗不了；換版後由 Kevin 試（做法寫在 SUMMARY）。

### 9 問答的檢索不翻譯（Kevin 2026-12-08 決定）

- `services/qa._without_translation` 把檢索設定的 `query_translate` 關掉、拿掉翻譯的 provider；`answer_question`
  與 `stream_question` 共用的 `_candidates` 一律經它呼叫 `retrieve`。所以問答不呼叫翻譯的模型、不經過翻譯的
  行程內快取、問題的譯文不會存進 `llm_call`（刪問答紀錄刪不到的問題就不存在）。
- 翻譯開關（`retrieval.yaml` 的 `query_translate`）只管「找論文」。api 的 `main()` 組問答時也不給翻譯的設定。
- 守法：架構測試 `tests/arch/test_qa_retrieval_no_translation.py`（`services/qa.py` 的每個 `retrieve(...)`
  的檢索設定都是 `_without_translation(...)` 這個呼叫本身、不帶已經翻好的譯文與向量；`services/qa.py` 與
  `entrypoints/api/qa.py` 都不 import 翻譯的模組，含相對匯入，審查 A13）。架構測試守不到的寫法（間接包裝、
  動態匯入、把模組當參數傳進來）寫在測試的說明裡，靠下面的整合測試；整合測試 `test_qa_stream.py::test_qa_retrieval_is_never_translated_but_paper_search_still_is`（把
  翻譯打開也組好 provider，串流與一次拿完兩條都問：翻譯的模型沒被呼叫、沒有 run 與帳、資料庫找不到譯文、
  沒經過快取；對照組「找論文」照樣翻譯）。
- 之後用評估工具量過翻譯對問答有幫助，再另外做「問答也翻譯但不存譯文」。

### 10 給 5.3 的接點

- `stream_question(..., on_answer=...)`：正常結束時、送 `done` **之前**叫一次，帶 `QaCompleted`（完整的
  `QaAnswer`、這一題的 run——模型、prompt 版本、`derivation_run` 的 ID，沒呼叫模型時是 None——與帳本的
  費用）。中途離開、失敗時不叫。
- `build_qa_routes` 現在不帶 `on_answer`；5.3 存問答紀錄與扣題數時接在這裡（`done` 的剩餘題數也是 5.3）。

## 理由

- 兩個解析器各管一件事：路由與字元規則在 5.1 已經有測試，出處驗證是新的純函式（含 hypothesis 性質測試），
  串起來只需要「第一個餵第二個」，不必改 5.1 的解析器。
- 閘門只加一個可選參數：固定步驟、預算、放行、帳本的寫法都不用複製，5.1 的測試證明舊路沒變。
- 估的帳寧可多記：輸入用確切數字，輸出用「已收到的字」估，再取大者，不會比實際收到的少。
- 200 不列內容型別是為了讓產生的前端程式通過既有的建置檢查；型別本身照樣產生，前端讀串流要自己寫
  （產生的 `askQuestion` 用 `fetch` 一次讀完整條，不適合串流）。
- 上限 4、超過回 429：記憶體量起來不是問題，真正會被占滿的是共用的工作執行緒與 Anthropic 的速率。

## 取捨

- **已經送出的字收不回來**：判定在中途才失敗時，瀏覽器已經畫了一部分；靠前端收到 `error` 時換掉。
  出處永遠是驗證過的，所以不會出現假的出處，只會出現一段之後被收回的文字。
- **估的帳可能少記「關掉連線那一刻模型還在產生」的那幾個 token**：這幾個 token 我們沒收到、估不到；
  `overhead_tokens` 補一點。Haiku 的輸出單價下，差額是幾分之一美分。
- **等模型下一個事件時打斷不了那一次讀取**：取消旗標在閘門每收到一個事件時檢查，但工作執行緒正卡在
  「等供應商的下一個事件」時，那一次讀取打斷不了（同步的 HTTP 讀取沒有可取消的寫法）。Anthropic 沒字可送
  時也會送 `ping`，adapter 對 `ping` 也交進度（審查 C2），所以最長等到下一個事件（或讀取逾時）；開串流的
  重試之間要等那一次退避等完才看得到旗標——一般退避最多 `RADAR_ANTHROPIC_RETRY_WAIT_MAX` 秒（預設 10，
  另加一點 jitter），供應商回了 `Retry-After` 時照它等、最多 `RADAR_ANTHROPIC_RETRY_AFTER_MAX` 秒（預設
  60），兩者取大的；還在檢索時要等檢索做完（或檢索的時限）。這段期間名額還占著。
- **離開之後供應商才送錯誤，照「離開」記**（Codex 第二次複查）：閘門看過旗標、送出一段之後瀏覽器才
  離開，供應商下一個事件剛好是 `error`（或連線斷掉）時，閘門在錯誤處理裡再看一次旗標：已經離開就標
  `stream_stopped_client_left`、run 改 `qa_client_disconnected`，和其他「離開」的結束一致；已經拿到的
  確切用量照留，沒有就照估的記。
- **存紀錄的那一刻不保證瀏覽器收到 `done`**（審查 C3，給 5.3）：`on_answer` 之前看一次旗標（已經離開就
  不叫），但「送 `done` 才發現斷線」時 `on_answer` 已經叫過——送出之前沒辦法知道送不送得到（`send()` 做完
  也只代表交給了伺服器）。所以 5.3 存問答紀錄、扣題數時，要當成「答案已經產生」而不是「瀏覽器一定看到
  了」；前端沒收到 `done` 的那一題，重新整理後應該能從紀錄看到。
- **工作執行緒最多比瀏覽器多走一步**：`emit` 等到送出完成才回來，但旗標是在送出之後、下一次檢查時才看到；
  所以離開之後最多再多要一個事件（已經在路上的那一個）。
- **`not_found`、`count_redirect` 讀到結尾**：模型若在第一行後面寫很多字，會多花一點；換到確切的帳。
- **`answer_question` 現在沒有正式的呼叫端**：留著給 5.6 的評估與 5.1 的測試；它和串流版共用候選與閘門，
  規則不會分岔。
- **規格檔的 200 沒有內容型別**：讀規格檔的工具看不出它是 SSE，只看得到說明文字；事件型別在 components。
- **429 不排隊**：尖峰時第 5 個人要再按一次（前端說「稍後再問」，5.4 的事）。
- **權限框架的換人測試放不進串流端點**：框架只收 404 或 JSON 空清單，`POST /api/v1/qa` 回的是 200 的
  串流；照規定登記成不豁免後，框架產生的兩條測試會紅（換人測試的 app 沒有組問答，回 503）。串流版的換人
  檢查在 `tests/integration/test_qa_stream.py`（用框架的登記、送法與「打到登記的端點」核對）。框架要不要加
  串流的判定，列成 Kevin 的決定。
- **api 有 Anthropic 金鑰時會載入 SDK**（約多 48 MB）：以前只有打開查詢翻譯才載入；問答一定要它。

## 名詞

- **事件目錄（`QaStreamEvents`）**：只用來把六種事件的型別列進 `openapi.json` 的模型，欄位名就是事件名稱；
  回應本身不是這個物件。
- **同時串流的上限**：api 同一時間最多讓幾條問答串流在跑，超過的馬上回 429。
- **保持連線的註解行（`: keep-alive`）**：SSE 裡以冒號開頭的一行，瀏覽器會略過，只是讓連線不被當成閒置。
- **取消旗標**：瀏覽器離開時，回應這一側設好、工作執行緒那一側看得到的一個開關；工作執行緒每收到模型的
  一個事件就看一次，看到了就停止向模型要字。
- **估的用量**：串流中途停掉、拿不到供應商結尾的累計數字時，照已收到的字估輸出 token；`stop_reason` 標出是
  哪一種停法。
- **進度事件（`LlmStreamProgress`）**：串流時 provider 交出的沒有內容的事件（供應商的 `ping`、區塊開關、
  開串流的重試之前），只是讓閘門有機會看取消旗標。
- **防拼接的扣住**：丟掉一段之後，已經送出的 `[` 後面緊接著的數字先扣住；只在數字期間扣，遇到 `]` 連它一起
  丟，遇到別的字只丟數字。
