# ADR-0068：中文查詢先用 Claude Haiku 翻成英文再檢索（預設關）

- 狀態：已接受（epic-4g PR B；PR #191 合併；這一輪不打開；內文列給 Kevin 的事項另計，見索引說明）
- 日期：2026-12-02
- 對應：Story 4.1、4.4（FR-26、FR-27）；ADR-0005 決定第 9 點與「2026-12 補：中文查詢的全文檢索腿」；ADR-0009（模型與閘門）、ADR-0029（送雲端放行）、ADR-0030（閘門的帳本與 prompt）、ADR-0031（預算）、ADR-0066、ADR-0067；架構文件 AD-8、AD-11；PR A（遷移 0027：帳本能記不屬於論文的呼叫）

## 背景

全文檢索的資料是英文設定的 `tsvector`，論文的標題與摘要是英文；中文查詢在全文檢索腿幾乎對不到東西，「融合」實際上只剩向量腿（數字見 ADR-0005 的 2026-12 補記）。2026-11-28 用舊題組手動把中文題翻成英文量過，全文腿救得回題目，所以 Kevin 2026-12-01 選 K-C 甲：搜尋時先把中文查詢翻成英文，再拿英文去查全文檢索腿。

這件事碰到幾條既有的規則：模型呼叫一律經閘門、記帳、受預算管（AD-8、ADR-0030、ADR-0031）；搜尋的反應時間（NFR-19 的 2 秒）；查詢字不進日誌；模型的輸出要當使用者輸入驗。

## 考慮過的選項

**翻譯結果怎麼用**

- **A. 換全文檢索腿的輸入。** 翻譯成功時全文檢索腿改查英文；向量腿另外選要用哪個查詢向量。RRF 的形狀、兩條腿、可見範圍的 SQL 都不動。
- **B. 加第三條腿（英文全文檢索）。** 原文與英文各一條全文腿。中文的那條本來就對不到東西，多一條只多一份雜訊與一次查詢；ADR-0005 第 9 點的「第三條腿」講的是中文結構化摘要進檢索，和這裡不同。
- **C. 不翻，換多語言的全文檢索設定。** PostgreSQL 內建的設定沒有中文斷詞；裝擴充套件（zhparser 等）要改映像，而且論文本身是英文，中文斷得再好也對不到英文標題。

**怎麼呼叫模型**

- **a. 擴充既有的 `run_llm_job`，讓它收沒有論文的工作。** 它的每一步（鎖、`should_run`、AI 結果表、接續）都以論文為鍵，改動的漣漪太大。
- **b. 閘門另開一個「不屬於論文、文字進文字出」的入口。** 同一個檔案、同樣的固定順序，重用放行、prompt、指紋、記帳的既有函式；不寫任何 AI 結果表。
- **c. 翻譯服務自己呼叫 provider。** 違反 AD-8（`provider.complete` 只能在閘門裡），架構測試也擋。

**等多久、怎麼等**

- **甲. 先翻完再轉向量（依序）。** 最簡單，但搜尋時間＝翻譯＋轉向量。
- **乙. 翻譯和原文轉向量同時跑（有上限的執行緒池）。** 搜尋多等的只有「翻譯比轉向量慢的那一段」，最多到總時限。
- **丙. 用 asyncio 改寫搜尋流程。** 既有流程全是同步的，改寫範圍太大。

## 決定

**A ＋ b ＋ 乙**，整個功能用開關控制，**預設關**（`config/retrieval.yaml`）：

1. **設定**（`RetrievalConfig` 驗證；其他既有設定值一個都沒改）：
   - `query_translate`：開關，嚴格的布林，預設 `false`。這一輪不打開，Kevin 用 `radar eval search` 量過才開。
   - `query_translate_timeout_seconds`：翻譯的總時限（含重試），只收字串或 `Decimal`，大於 0、不超過 3、最多 3 位小數，預設 `"1.5"`。
   - `vector_query`：翻譯成功時向量腿用哪個查詢向量，`original`（預設，原文的向量）／`english`（英文翻譯轉的向量）／`both`（兩個都查）。翻譯失敗、沒翻或關著時一律用原文的向量；**翻譯關著時這個值不看**。
2. **什麼時候翻**：開關打開，而且查詢裡有中日韓文字（漢字、假名、諺文；`domain/retrieval.needs_translation`；假名區段的標點、單獨的半形濁點與半濁點不算文字）。純英文查詢不翻、不建執行緒、不呼叫模型、不寫任何列。關著時 `search_papers` 收到的參數和原本逐欄一樣（integration 測試用 spy 比對），也不碰執行緒池。
3. **閘門的新入口** `llm_gateway.run_paperless_text_job`（工作代碼 `query_translate`，PR A 加的；不建 interface 或 factory）。固定順序和 AD-8 一樣：
   1. 查詢字包成 `<document type="query">…</document>`（新的文件類型 `query`），來源固定 `user_query`，經 `clear_for_cloud` 放行。
   2. 預算檢查（正式程式一律傳 `BudgetGuard(...)`，新的架構測試 `tests/arch/test_paperless_budget_guard_wiring.py` 守著，規則和 `run_llm_job` 一樣）。
   3. 讀 `prompts/query_translate/v1.md`（雜湊登記）、算 `input_sha256`、組請求、估輸入 token。
   4. 截止時間已經過了就不建 run、不呼叫。
   5. 建 `running` 的 `derivation_run`（`paper_id` NULL、`input_kind = 'query'`，遷移 0027）。建完要呼叫前再看一次截止時間，過了就不呼叫，run 記 `query_translate_not_started`。
   6. 呼叫 provider（不給工具、沒有 `output_schema`＝一般文字），收到回應那一刻記下時間。
   7. 記 `llm_call`（重用閘門既有的記帳函式，輸出與原始回應照其他工作的做法存，ADR-0030 決定 14）。
   8. 收到回應那一刻已經過了截止時間 → run 記 `query_translate_late`（晚不晚看收到回應的時間，不看記完帳的時間）；否則驗證輸出 → run 改 `succeeded` 或 `failed`（帶原因代碼）。**provider 直接回失敗的不改記晚到**：拒答、截斷、格式不對、請求不合法（有回應的照樣記帳），以及逾時、連不上等，就算晚於截止時間才回來，run 也記它們自己的代碼——它們本來就是失敗，代碼比「晚到」有資訊；`query_translate_late` 只用在模型正常回答、但回得太晚（integration 測試 `test_late_refusal_or_truncation_keeps_its_own_code` 鎖住拒答、截斷）。
   9. 呼叫之後出了非預期的錯（記帳、驗證、改 run 的交易失敗等）：run 盡量改 `failed`（`llm_gateway_error`），入口回「失敗」而不丟錯，並保留「呼叫過」與已經記帳的費用（評估的統計才不會少算）。
4. **`input_sha256` 照 ADR-0030 決定 5 的同一個函式算**（`domain/fingerprints.input_sha256`；區塊的文件類型 `query`、來源 `user_query`），不加 HMAC。
5. **模型輸出當使用者輸入驗**（`domain/query_translation.validate_translation`，純函式），依序：只取第一行 → 去頭尾空白 → 不能是空的（`query_translate_empty`）→ 長度不超過 `query_max_length`（`query_translate_too_long`）→ 不能有控制字元與看不見的格式字元（沿用 `domain/member_text_characters` 的同一份清單；`query_translate_invalid_character`）→ 字母（Unicode 的 L 類）裡拉丁字母至少 4/5，而且至少一個（照抄中文、只有數字都不過；`query_translate_not_latin`）。驗過的字只當全文檢索腿與英文向量的查詢字：一律以參數帶進 SQL、不回給前端、不進日誌。
6. **同時進行**（`services/query_translation.translate_alongside`）：翻譯丟進模組層級的執行緒池（最多 4 條，第一次要翻時才建），請求那條執行緒同時把原文轉成向量；做完後最多等到總時限（從丟出翻譯那一刻算），等不到就是 `query_translate_wait_timeout`、照原文繼續，還沒開始的翻譯工作取消。翻譯那條執行緒自己也知道截止時間（閘門的 `deadline`）：排到時已經過了就不查預算、不借資料庫連線、不呼叫（`query_translate_not_started`），模型晚回來就記 `query_translate_late`（帳照記）。翻譯排不進執行緒池、或取結果時出了非預期的錯，也照原文繼續（`query_translate_error`）；工作自己丟的 `TimeoutError` 算非預期的錯，不算等候逾時（先確認工作做完了、丟的是它自己的例外）。翻譯工作開始時先確認搜尋那一邊「送出成功」才碰資料庫、呼叫模型：執行緒起不來時 `submit` 會丟錯，但工作可能已經排進池子、之後被別的執行緒撿去做，這種工作直接放棄。搜尋那一邊送件失敗時先通知工作放棄、再寫日誌；工作等確認最多等到截止時間，確認被拒的記 `query_translate_error`，到截止還沒收到確認的（送件拖過截止）記 `query_translate_not_started`，兩種都不碰資料庫、不呼叫（Codex 複查二 R5）。api 收工時先在鎖裡標「已經收工」（之後不再建新池、不再收新的翻譯，收尾期間還在跑的請求照原文搜尋；「看有沒有收工、建池、送件」和標記用同一把鎖，標記之後不可能再送件成功，Codex 複查二 R4），再關執行緒池（還沒開始的取消、正在呼叫或記帳的做完），最後關翻譯專用的 provider；worker 與 CLI 不變。
7. **翻譯專用的 provider**：bootstrap 另建一個 `AnthropicLlmProvider`（同一個類別），單次逾時與含重試的總時限都取「現有設定」與「翻譯總時限」比較小的那個；重試次數與退避照 `RADAR_ANTHROPIC_*`，不調高。api 只有開關打開、而且有 `RADAR_ANTHROPIC_API_KEY` 時才建；打開但沒有金鑰 → 照常啟動、寫一筆只有變數名稱的警告，每次要翻都記 `query_translate_not_configured`、照原文搜尋（比照 Cloudflare 金鑰沒設的做法）。
8. **翻譯結果怎麼用**：
   - 全文檢索腿：翻譯成功就一律用英文（換那條腿的輸入，不是第三條腿）；失敗用原文（＝原本的行為）。
   - 向量腿：`original` 用原文的向量；`english` 用英文翻譯轉的向量；`both` 兩個都查，**在同一條向量腿裡**每篇取比較小的距離再排名、比下限，不改 RRF。英文的向量在翻譯回來之後才轉（額度、記帳走既有的 `embed_search_query`）；向量腿權重是 0（沒有向量腿）時不轉。轉不成（任何一種錯誤：額度用完、連不上、寫帳的資料庫錯誤等）就退回原文的向量，日誌記 `query_translate_english_vector_unavailable`（加錯誤的類別名稱）。
9. **`both` 的 SQL**（`repo/retrieval.search_papers` 的 `extra_vector`）：`personal` 在撈出來的向量上直接算兩個距離取 `LEAST`；其他範圍兩個向量各走一次 HNSW 取前 N 名（兩個 `MATERIALIZED` 的 CTE，iterative scan 的設定和原本一樣），`UNION ALL` 後每篇取 `MIN(distance)`，再照（距離, 論文 id）取前 N 名。某篇照最小距離排得進前 N，它和那個向量的距離一定也排得進那個向量自己的前 N 名，所以**距離比第 N 名近的**不會漏（HNSW 本來就是近似搜尋的取捨照舊）。例外是第 N 名剛好有好幾篇同距離：兩個候選查詢只照距離截斷，同距離的那幾篇誰被截掉不保證照論文 id，所以合起來的前 N 名在這個邊界上不一定和「全部照（距離, id）排」一樣。沒給 `extra_vector` 時 SQL 和原本一模一樣。執行計畫測試（`tests/integration/test_retrieval_two_vectors_plan.py`）證明兩個向量都用得到索引。**兩個向量的 SQL 遇到查詢逾時**（`statement_timeout`，SQLSTATE 57014；`repo/db.Database.is_query_canceled`）：搜尋自己開交易時（API），在**新的交易**裡改用原文的向量重查一次（全文腿照樣用英文，結果＝`vector_query=original`；快照與排名出自重查的同一個交易，可見範圍、範圍、篩選照舊；重查的參數和沒給 `extra_vector` 時逐欄一樣），日誌記 warning `query_translate_both_query_timeout`（加錯誤類別，不記查詢字）。其他資料庫錯誤照舊往外丟；單向量的查詢逾時照舊回錯誤（一行沒改）；評估給的交易被取消後不能再用，而且量測不該默默換查法，所以評估不重查。
10. **翻頁不重翻**：行程內的小快取，**最多 256 筆、每筆存活 10 分鐘**（一頁 20 篇，翻到第 5 頁大約一兩分鐘；10 分鐘夠翻完一次搜尋，又不會讓一次失敗擋太久）。鍵是行程內亂數當鑰匙的 HMAC（不存查詢原文），值只有翻譯或失敗代碼；**失敗也存**，存活期間同一句查詢都照原文，翻頁的排名才一致。存的是搜尋那一邊「最後用了什麼」（逾時就存逾時）。翻譯結果帶封條（同查詢向量的做法），`retrieve` 只收翻譯服務產生的。
11. **失敗一律照原文繼續**，API 不回錯誤、回應形狀不變（`openapi.json` 沒變）。每一種失敗都有一個結果代碼：
    - **建了 run 之後**（記在 `derivation_run.failure_reason`）：`query_translate_not_started`（建完 run 才過了截止時間，沒呼叫）、`llm_timeout`、`llm_rate_limited`、`llm_server_error`、`llm_connection_error`、`llm_configuration`（這六種沒有 `llm_call`）；`llm_refusal`、`llm_truncated`、`llm_malformed_response`、`llm_invalid_request`、`llm_output_unstorable`、`query_translate_empty`、`query_translate_too_long`、`query_translate_invalid_character`、`query_translate_not_latin`、`query_translate_late`（模型有回應的記 `llm_call`）；非預期的錯誤記 `llm_gateway_error`。
    - **建 run 之前就停下**（不寫 run，**只在日誌看得到次數**：數事件「翻譯：結束」的 `outcome`，每真的跑一次翻譯寫一筆；不要數「檢索：翻譯」，它每次搜尋與翻頁都寫一筆、快取命中也算，會重複算同一次失敗）：`query_translate_budget_deferred`（全域熔斷或 `query_translate` 自己的預算）、`cloud_blocked_*`（放行擋下）、`query_translate_not_configured`（沒有金鑰）、`query_translate_misconfigured`（`models.yaml` 沒有這個工作、prompt 檔或登記不對）、`query_translate_not_started`、`llm_input_too_large`、`query_translate_error`（非預期的錯誤）。
    - **只在搜尋那一邊**：`query_translate_wait_timeout`（搜尋不等了；翻譯那條執行緒照樣做完並自己記 run；數「檢索：翻譯」裡 `cached` 是 false 的）、`query_translate_english_vector_unavailable`（翻譯成功、英文向量轉不成；它自己的警告事件，一次搜尋或翻頁一筆）、`query_translate_both_query_timeout`（`both` 兩個向量的 SQL 查詢逾時、改用原文的向量重查；它自己的警告事件）。
12. **評估**（`radar eval search --variant`）：加兩個鍵 `query_translate=on|off`、`vector_query=original|english|both`，可以和既有的鍵組合；沒給時照 `retrieval.yaml`。有任何一組打開翻譯時，有中日韓文字的 `search` 題**一題只翻一次**（在交易外、照第一個打開翻譯的組的設定），打開翻譯的各組共用；英文翻譯的向量也照「每段不同的指示文字只轉一次」共用。報告開頭印要翻幾題、呼叫模型幾次、成功幾次、失敗幾次（照代碼）、帳本記的費用；**報告與日誌不印翻譯結果與題目文字**。`eval_run.settings` 記這兩個鍵（布林存布林、`vector_query` 存它的值）。評估打開翻譯但沒有金鑰 → 退出碼 1、不評估。
13. **日誌**只記長度、有沒有中文、結果代碼、有沒有呼叫模型、是不是快取；不記查詢字與翻譯。

## 理由

- 換全文腿的輸入是最小的改法：可見範圍、範圍、篩選、RRF 都不動，換人與金絲雀測試照樣守著，結果的形狀也不變。
- 閘門另開入口，閘門的固定順序、預算、記帳、prompt 登記全部沿用，不用改 `run_llm_job` 的論文鎖與接續。
- 同時跑讓搜尋多等的時間只剩「翻譯比轉向量慢的那一段」；總時限 1.5 秒加上查詢向量本身的時間，仍在 NFR-19 的 2 秒附近。
- 失敗一律照原文：最差的情況就是原本的行為，不會因為翻譯讓搜尋壞掉。

## 取捨

- **帳本會存翻譯結果與原始回應**（`llm_call.output_text`、`raw_response`；資料庫裡，只有擁有者與系統讀得到），照 ADR-0030 決定 14 的既有做法；不進日誌、不進評估報告。`input_sha256` 照 ADR-0030 決定 5，短查詢理論上可以用字典反推；要不要改成不存或改用 HMAC 是改那兩條決定的範圍，主對話交給 Kevin 決定。
- **建 run 之前就停下的失敗只在日誌看得到次數**：AD-8 的順序是「放行 → 預算 → prompt → 寫 run → 呼叫」，在預算或放行那一步寫一筆 `failed` 的 run 等於改這個順序。日誌沒有長期保存，要數這幾種得在日誌還在時數。
- **帳本與搜尋可能對不上**：搜尋那一邊在總時限到時就不等了（`query_translate_wait_timeout`），翻譯那條執行緒的截止判斷是「收到模型回應那一刻有沒有超過截止時間」（不看記完帳的時間，帳本的交易慢不算模型晚）。模型剛好在截止前一點點回來、記帳與收尾的幾毫秒跨過截止，帳上會是 `succeeded`，搜尋卻已經用了原文。這種時候快取存的是「逾時」，同一句查詢 10 分鐘內都照原文。
- **晚到的回答照樣花錢**：搜尋不等了，模型的費用照記（`query_translate_late`）；呼叫不會被取消（同步 SDK 沒有取消）。翻譯專用 provider 的總時限不超過翻譯的總時限，所以多花的時間有上限。這個總時限是建 provider 時給的固定值（Anthropic adapter 沒有「這一次最多用幾秒」的參數），不扣掉排隊、查預算、建 run 已經用掉的時間；要每次嘗試只用剩下的時間得改 adapter 的介面，這一輪不改，只在呼叫前再看一次截止時間。
- **`english`／`both` 多一次 Workers AI 呼叫**：每次中文搜尋多用一次查詢向量的額度與記帳（`api_call` 多一筆），而且這一次在翻譯回來之後才轉（不能同時跑），反應時間多一次 Workers AI 往返。預設 `original` 不多這一次。**這一次的等待沒有限制在翻譯的總時限內**：Workers AI 的 adapter 只有建立時給的總時限（`embeddings.yaml` 的 `query_request`，3 秒），沒有「這一次最多用幾秒」的參數；要讓英文向量只用剩下的時間得改 adapter 的介面，這一輪不改。最壞情況搜尋多等一段完整的查詢向量時限，打開 `english`／`both` 前要量反應時間。
- **`english`／`both` 每一頁都重轉英文向量**：快取只存翻譯，不存英文向量（原文的向量本來也是每頁重轉）。第一頁英文向量轉成功、下一頁轉不成（限流、額度剩不多）時，那一頁退回原文的向量，排名可能和第一頁對不起來，位移分頁可能重複或漏列。原文路徑遇到同樣的情況是整頁回錯誤，退回原文比較溫和；打開 `english`／`both` 前由 Kevin 量。
- **`both` 的 SQL 遇到查詢逾時時多等一輪**：`both` 多查一次 HNSW 與一句兩個向量的 SQL，比原本重；查詢逾時時改用原文的向量重查（Codex 複查 H2'：多出來的負載不該讓原本單向量查得完的搜尋回錯）。代價是這次搜尋先等滿資料庫的 `statement_timeout`（`database_connect_timeout`，預設 3 秒）才重查，反應時間會超過 NFR-19 的 2 秒；兩次查詢依序用連線（第一個交易退回、連線還回去才借下一條），不多占。只認查詢逾時這一種錯誤（被 `pg_cancel_backend` 取消也是同一個代碼），其他資料庫錯誤照舊回錯誤；評估不重查。而且只認**兩個向量的那一句檢索 SQL** 丟的查詢逾時：開交易、讀已發佈快照時遇到的查詢逾時照舊回錯誤，不改查法（Codex 複查二 R1）。`both` 預設不開，打開前要量查詢時間，數 `query_translate_both_query_timeout` 的次數。
- **`both` 只有某幾頁降級時，翻頁可能重複或漏列**（Codex 複查二 R3）：翻頁是每一頁一個新的請求、在融合後的排名上切位移（`offset`）。第一頁遇到資料庫逾時改用原文的向量重查、第二頁沒逾時用兩個向量（或反過來）時，兩頁的位移切在兩份不同的排名上，可能同一篇出現兩次、或有一篇兩頁都沒出現。只在打開 `both`、而且其中一頁遇到資料庫逾時時發生；比整頁回錯誤溫和，所以不另外處理（要處理得把「這次搜尋用了哪一種查法」跨頁記住，多一套狀態）。打開 `both` 前要量的項目加一條：第二頁以後的請求裡出現 `query_translate_both_query_timeout` 的比例（日誌不記查詢字，分不出是不是同一次搜尋，只能看同一段時間的整體比例；接近 0 才接受這個取捨）。**這一條只抓得到「首頁正常、後續頁降級」**（Codex 複查三 T2）：反過來「首頁降級、後續頁正常」時，第二頁以後的比例可以是 0，翻頁照樣可能重複或漏列。所以打開 `both` 前改成**首頁與後續頁分開量**，兩種順序都要驗：首頁（位移 0）降級、第二頁正常；首頁正常、第二頁降級。現在的警告 `query_translate_both_query_timeout` 本身不帶頁碼或位移，單靠這筆警告算不出上面兩個比例；這一輪不改程式（加欄位要再動 `radar/`、要再審查），改靠評估與測試查詢驗：評估不重查（第 9 點），用 `vector_query=both` 跑評估時，兩個向量的 SQL 碰到查詢逾時不會被默默換成原文的查法，看得到有沒有發生（評估不記查詢時間，離 `statement_timeout` 多近要另外量）；兩種降級順序用自己編的測試查詢在測試環境造出來（做法同 integration 測試：只在那一個交易把 `statement_timeout` 設很小），每一頁記下位移與結果代碼，數重複與漏列的篇數。
- **截止之後才確認送件被拒時，工作回哪個代碼看執行順序**（Codex 複查三 T3）：搜尋那一邊送件失敗、而且失敗發生在截止時間之後時，翻譯工作如果先開始等、先到截止，回 `query_translate_not_started`，並多寫一筆「翻譯：結束」日誌；如果工作在拒絕通知之後才開始等，馬上讀到拒絕，回 `query_translate_error`，不寫那一筆。兩種都不碰資料庫、不呼叫模型，搜尋都照原文繼續，回應與帳本都一樣，只差結果代碼與那一筆日誌（照日誌數建 run 之前就停下的次數時，這種情況可能記在兩個代碼之一）。這一輪不改程式：要改得用確認時間與截止時間判定結果、再動 `radar/`，又要再送一次審查，而代價只是極少見的情況下日誌代碼不一致。
- **同一句查詢同時進來會各翻一次**：快取在第一個翻譯回來之後才有，兩個人在同一瞬間搜同一句時兩邊都沒命中、各自呼叫模型，後回來的覆蓋快取。實驗室規模很少發生；代價是多一次約萬分之一美元，翻頁的排名可能換一次。不做「共用進行中的工作」（要多一套同步機制）。
- **第一行合格、後面的行存不進資料庫時整個翻譯放棄**：閘門先看整段回覆能不能存進 `text` 欄位，存不進（只有 NUL 之類的字元）就記 `llm_output_unstorable`（ADR-0030 決定 14 照舊），不再取第一行。機率極低，放棄＝照原文，是安全的方向。
- **記憶體快取**：只在單一行程、重啟就清空；不同的 api 行程各有各的（現在只有一個）。失敗也存，所以一次逾時會讓同一句查詢 10 分鐘內都照原文；換到的是翻頁一致與不重複花錢。快取鍵是行程內亂數的 HMAC，離開行程就對不回查詢字。
- **執行緒池與連線池**：api 的連線池 8 條、不多開（`max_overflow=0`）。一次中文搜尋最多同時用 2 條（請求那條轉向量時寫 `api_call`、翻譯那條每一步一個短交易）；兩邊都不會拿著連線等對方（請求那條等翻譯時沒有開著交易，翻譯那條呼叫模型時也沒有開著交易），所以不會互等。翻譯最多 4 條執行緒，最多占 4 條連線，搜尋自己的讀取永遠有連線。評估是 CLI（連線池 2 條），翻譯在主執行緒、交易外依序跑，不另開執行緒。
- **api 行程打開翻譯會載入 Anthropic SDK**：峰值 RSS 約多 48 MB（ADR-0029 量的數字），api 的 `mem_limit` 是 350 MB。關著時不載入（既有測試 `test_api_process_does_not_load_the_anthropic_sdk` 守著 import 時不載入，新的 unit 測試守著關著時不建 provider）。打開前要在正式主機量一次 api 的記憶體。
- **`vector_query` 在翻譯關著時不看**：`--variant vector_query=english` 單獨給（沒打開翻譯）時，那一組的結果和沒覆蓋的組一樣，但兩組的設定「看起來不同」，不會被「兩組設定完全一樣」擋下。
- **評估用第一個打開翻譯的組的設定翻**：各組的翻譯總時限不同時，只有第一組的那個算數（現在只有 `query_translate`、`vector_query` 兩個鍵會影響翻譯，總時限不是 `--variant` 的鍵）。
- **拉丁字母 4/5 的門檻是自己訂的**：英文學術用語偶爾夾一個希臘字母（α）或變音字母（é 也是拉丁字母）還過得了；照抄中文、中英各半都不過。
- **2026-12-08 補（Story 5.2、ADR-0072）：翻譯開關只管「找論文」**。Kevin 2026-12-08 決定問答的檢索一律不翻譯：`query_translate` 打開時，問答的問題也不送去翻譯（`services/qa` 呼叫 `retrieve` 前把翻譯關掉、拿掉翻譯的 provider），所以問題的譯文不會照上面第一條存進 `llm_call`（問答紀錄刪除時刪不到的問題就不存在，FR-31）。之後用評估工具量過翻譯對問答有幫助，再另外做「問答也翻譯但不存譯文」。

## 名詞

- **不屬於論文的工作（paperless task）**：AI 帳本裡不針對某一篇論文的呼叫（例如把查詢翻成英文、問答），它的執行紀錄沒有論文編號。
- **換那條腿的輸入**：翻譯只換全文檢索腿要查的字，不另外多一條腿。
- **`vector_query`**：翻譯成功時向量腿用哪個查詢向量：原文的、英文翻譯的，或兩個都查、每篇取比較像的那個。
- **晚到（`query_translate_late`）與逾時（`query_translate_wait_timeout`）**：前者是翻譯那條執行緒看到模型晚於截止時間才回來（帳上記），後者是搜尋那一邊不等了（只在日誌）。
