# ADR-0066：`radar eval search` 一次比多組設定、題組分兩半、每筆評估紀錄記下設定

- 狀態：已接受（epic-4c PR A；PR #185 合併；內文列給 Kevin 的事項另計，見索引說明）
- 日期：2026-11-30
- 對應：Story 4.4（FR-26、FR-27、FR-41）；ADR-0005「2026-11 實作更新」第 8 點（評估題組）；ADR-0040（Workers AI adapter、查詢的指示文字）；ADR-0042（另一套「調整組／測試組」是給 AI 產出的，和這裡無關）；epic-4c 任務檔

## 背景

`radar eval search` 原本只能用多個 `--min-similarity` 比相似度下限。這一輪要調檢索（PR B 加兩腿權重與全文腿的比對方式、PR C 加中文查詢先翻英文），但實作端連不到真實資料，所以先把評估指令做成「一次比多組設定」的骨架，Kevin 合併後在真實資料上量。這個 PR 只放一個已經存在的設定：`query_instruction`（`config/embeddings.yaml`，查詢向量的指示文字，現在是 null）。

調設定時如果用同一批題目挑設定、又用同一批題目報成績，數字會偏高（只是剛好對這批題目好）。所以題組要能分兩半：調整用（tune）拿來挑，保留用（holdout）挑完才跑一次確認。

## 考慮過的選項

### 分組標記放哪裡

- **A. 題目檔加一欄 `split`**：最直白，但題目檔的欄位是固定的（多了不認得的欄位整份不收），Kevin 手上的題目檔、範例檔、說明都要改，舊的檔案也要補欄位。
- **B. 寫在既有的 `note` 欄**（選這個）：題目檔格式不變，沒標＝沒分組，舊檔照樣能匯入。`note` 本來就是 Kevin 自己的備註，加一段 `split=tune` 不影響其他備註。
- **C. 用 `query_id` 的前綴（例如 `t-q01`）**：題號就會跟著分組變，換組時歷史紀錄對不起來。

### 一次比多組設定的格式

- **甲. 每個鍵一個選項（`--query-instruction`、之後 `--vector-weight`…）**：每加一個鍵就要改 CLI，而且「組」的概念不清楚（給兩個 `--query-instruction` 和兩個 `--vector-weight` 是 2 組還是 4 組？）。
- **乙. `--variant 鍵=值;鍵=值`，給幾次就是幾組**（選這個）：一個選項，組的界線清楚；加鍵只在 domain 的對照表加一列。
- **丙. 讀一份設定檔（YAML）**：彈性最大，但要多一份檔案與驗證，指令列看不出這次比了什麼。

### 存法

- **一次指令存一筆 `eval_run`、`results` 裡分組**：`results` 的格式要改，既有讀它的程式與測試都要跟著改。
- **一組一筆 `eval_run`**（選這個）：`results` 的格式完全不變，每筆多記這組的設定；同一次指令的各組在同一個交易寫入。

### 指示文字怎麼帶進 provider

- **改 adapter，讓 `embed_query` 每次帶指示文字**：每次呼叫都能換，但 adapter 是對外的程式，改它的風險比較高（ADR-0040 的嚴格檢查、重試、記帳都在那裡），這一輪不值得。
- **每段不同的指示文字各建一個 provider**（選這個）：指示文字照舊在 adapter 建立時帶入（`build_embedding_provider(settings, embedding_config)`），CLI 依每段不同的指示文字各建一個、用 `contextlib.ExitStack` 一起關。adapter 送出、重試、記帳的做法都不動，只加一個唯讀屬性 `query_instruction` 報出建立時帶的指示文字，讓服務核對（見決定第 7 點，審查 H1）。

## 決定

1. **分組標記的確切寫法**（題目檔 `note` 欄）：
   - `note` 用空白、半形分號 `;` 或全形分號 `；` 切成幾段；以 `split=` 開頭的那一段就是分組標記，值只能是 `tune` 或 `holdout`（小寫、完全相同）。例：`split=tune`、`測試資料；split=holdout`、`split=tune 這題比較難`。其餘的字照舊是備註。
   - `note` 沿用原本的匯入規則（這個 PR 沒改）：格子裡有控制字元（含定位字元、換行）或看不見的格式字元，整份題目檔不收，所以能當分隔的「空白」實際上只有一般空白（半形）與全形空白；整格去掉頭尾空白後存進 `eval_query_relevant.note`（標記不從備註拿掉；例如 ` split=tune ` 存成 `split=tune`）。
   - 不收（整份題目檔不收、什麼都不寫，問題訊息有列號、不印格子的內容）：值不認得（`split=test`、`split=`、`split=Tune`、`Split=tune`、全形 `split＝tune`）；同一格兩個標記（即使值一樣）；看得出想寫標記卻寫歪了（`split = tune`、`備註split=tune`：`split` 後面接 `=` 或 `＝`、卻不是獨立的一段）。
   - 同一題（`set`＋`query_id`）每一列的標記要一樣，都沒標也算一樣；不一樣整份不收，訊息列出題號與每種標記在哪幾列（不印 `query`）。
   - 存：`eval_query.split`（`tune`／`holdout`／NULL＝沒分組，CHECK `ck_eval_query_split`）。不另建第二套題目表。匯入有標記時多印一行各半的題數；沒有任何標記時輸出和以前一模一樣。
2. **`--split tune|holdout`**：只跑那一半；沒分組的題不算，報告開頭印「這次只跑調整用（tune）那一半：N 題」（N＝選中的題數）與「有 K 題沒分組，這次沒算」（K 是 0 也印）；選中的題有跳過的（起點或正解對不到）時，多印一行「實際跑 M 題（選中 N 題，L 題跳過…）」，不讓開頭的題數高報（審查 M3）。這一半一題都沒有：退出碼 1、不送查詢、不存。不帶：跑全部題目（含沒分組的），輸出和以前一模一樣。值不是小寫的 `tune`／`holdout`：退出碼 1。
3. **`--variant` 的格式**：可以給多次，每次是一組的覆蓋值 `鍵=值;鍵=值`（分號隔開，值不能含分號，整段在 shell 裡要加引號；鍵與值去頭尾空白，但控制字元與看不見的格式字元先看原始的字，頭尾的也不收）。不給＝一組、沒有覆蓋（以前的行為）。`--min-similarity` 套用在每一組（組 × 下限）。最多 `MAX_EVAL_VARIANTS`＝8 組。不收（退出碼 1、一次列出全部問題，訊息指出第幾組、哪個鍵）：不認得的鍵、同一組同一鍵兩次、空的組、空的一段（多了分號）、不是「鍵=值」、值不收、套用後設定不合規則、兩組**實際生效的設定**完全一樣（用驗證後的值比，`0.5` 和 `0.50` 算一樣）、組數超過上限。一組裡有一段寫錯時，其他讀得懂的鍵照樣套用、重新驗，欄位的問題一次列齊（整份設定的問題這時不報，見第 4 點）；組數超過上限時每組照樣驗，只是不比兩組是否一樣。
4. **鍵的對照表**（`domain/evaluation.EVAL_VARIANT_KEYS`，純資料）：每個鍵一列，寫「改哪一份設定（`embedding`＝`EmbeddingConfig`、`retrieval`＝`RetrievalConfig`）的哪個欄位、值的文字怎麼讀」。讀完之後整份設定用 `model_validate` 重新驗（照換相似度下限的 `_setup_for` 做法），長度、範圍等規則只寫在設定的模型裡。PR A 只有第一列，PR B（ADR-0067）加了後三列：

   | 鍵 | 設定 | 欄位 | 值 |
   |---|---|---|---|
   | `query_instruction` | `embedding` | `query_instruction` | 指示文字（1～1000 字，`EmbeddingConfig` 驗）；`none`＝不帶；控制字元與看不見的格式字元不收（`member_text_characters.is_rejected_character`）；`None`、`NONE` 這種大小寫不同的不收（避免被當成指示文字） |
   | `vector_weight` | `retrieval` | `vector_weight` | 向量腿的權重：原字串交給 `RetrievalConfig` 驗（0 到 10、最多 3 位小數；空的或看不懂的字是「不是合法的數字」）；和 `text_weight` 不能都是 0。不換查詢向量 |
   | `text_weight` | `retrieval` | `text_weight` | 全文檢索腿的權重，規則同上。不換查詢向量 |
   | `text_match` | `retrieval` | `text_match` | `all` 或 `any`（小寫，照 `TextMatch` 的值比）。不換查詢向量 |

   PR C 會加翻譯的兩個鍵，也是在這張表加一列。不是 interface 或 factory（還沒有第二種實作）。
   - **錯誤訊息**：欄位不合規則時寫「第 N 組：鍵 不收（不符合 設定檔 的規則：原因）」；原因是設定模型自己驗證函式的說明（我們寫的、不含值），pydantic 內建的規則只寫錯誤種類（它的訊息可能帶值）。整份設定不合規則（沒有欄位位置，例如兩個權重都是 0）寫「第 N 組：套用後 config/retrieval.yaml 整份不合規則：vector_weight 與 text_weight 不能都是 0（至少要留一條腿）」，不寫成設定的代號 `retrieval`。讀值的函式丟 `decimal.InvalidOperation`（`Decimal` 讀不懂的字）也列成「不是合法的數字」，不會讓指令當掉。
   - **一組裡有一段寫錯時**（PR B 補充）：其他讀得懂的鍵照樣套用、報欄位的問題，但**整份設定的問題不報**——少了寫錯的那一段，整份設定本來就不是使用者要的樣子（例如想改 `text_weight` 卻拼錯鍵名，配上 `vector_weight=0` 就會多一條假的「兩個權重都是 0」）。代價：那一組真的兩個權重都寫 0、又有另一段寫錯時，要改好那一段再跑一次才會看到。
5. **一組一筆 `eval_run`**：`results` 的格式不變（`eval_results_json`）；遷移 0026 加 `settings`（jsonb NOT NULL，舊的列是 `'{}'`＝那時還沒記；CHECK 一定是 JSON 物件）與 `query_split`（text，NULL＝全部題目，CHECK 兩個值）。`settings` 存這組**實際生效的全部可覆蓋設定**：`{"format_version": 1, "variant": 第幾組, "variant_count": 共幾組, "overridden": [這組覆蓋了哪些鍵], "values": {對照表的每個鍵: 值}}`（`Decimal` 存字串）。之後加的鍵自動進 `values`，不用升格式版本。同一次指令的各組在同一個交易寫入，寫到一半失敗一筆都不留。`settings` 的預設值 `'{}'` 留著：寫入的程式一定明寫這欄（`create_eval_run` 的 `settings`、`query_split` 是必填參數），預設值只讓沒帶這欄的舊寫法（例如遷移 0024 的測試）照樣寫得進去。權限照 0024：應用程式角色對 `eval_run` 只能新增與讀。
6. **查詢向量的重用規則**：一題、同一段**實際送出的指示文字**只轉一次查詢向量，所有組與所有下限共用；只有指示文字不同才多轉（不得不：指示文字不同，向量就不同）。其他鍵（之後 B、C 加的）一律重用，不多呼叫 provider。做法：每題先照各組的指示文字（照組的順序去重）各轉一次，放在以指示文字為鍵的字典裡，跑每組時拿它自己那段指示文字的向量。Workers AI 的用量是「`search` 題數 × 不同的指示文字有幾種」次，開始前記在日誌（`planned_query_embeddings`），報告開頭也印。
7. **封條綁指示文字**：`SearchQueryVector` 加 `instruction`（轉向量時實際帶的指示文字；provider 由同一份 `setup.embedding` 建，記帳也照它估 token）。`domain/fingerprints.query_vector_seal` 加必填的關鍵字參數 `instruction`（可以是 None），封條把它算進去（前面一個位元組標有沒有，後面接長度與內容；向量前也加個數，每段都分得開）。`retrieve` 先核對封條，再核對 `query_vector.instruction == setup.embedding.query_instruction`，對不上丟 `ValueError`（和模型對不上同一種處理）。所以 A 指示算的向量交給 B 指示的設定一定被擋。
   - **provider 和設定接錯也擋（審查 H1）**：封條只能保證「向量和設定記的指示文字一樣」；如果呼叫端把 A 指示建的 provider 配上 B 的設定，向量其實是 A 轉的、卻會被記成 B。所以 provider 用唯讀屬性 `query_instruction` 報出建立時帶的指示文字（Workers AI adapter 與 `FakeEmbeddingProvider` 都有），`services/embeddings.embed_search_query` 送出前（還沒占額度、沒記帳）核對它等於設定的 `query_instruction`，不同就丟 `EmbeddingModelMismatchError`（和 provider 模型對不上同一種處理）；`run_search_eval_variants` 在讀題目之前也先把每一組的指示文字與 provider 的模型（`model_id`，Gemini 審查 sec 低1：多組、指示文字不同時，第 2 組的 provider 模型接錯不能等第 1 組送完才擋）都核對一次，一題都不送。這個屬性沒有列成 `ports.EmbeddingProvider` Protocol 的必填成員，是為了相容既有測試的替身（它們沒有這個屬性，列進去型別檢查會擋；這一輪不改既有測試）；服務讀屬性時「沒有」當成不帶指示文字，設定有指示文字時就對不上、不送。剩下的缺口（Codex 複查）：一個真的會送指示文字、卻沒宣告這個屬性的 provider，配上不帶指示的設定會通過核對。改成「沒宣告就擋」會讓 82 支既有測試的替身失敗，所以分兩道守正式程式：(1) 架構測試 `tests/arch/test_embedding_provider_instruction.py` 檢查**寫法**：`radar/` 裡每個定義 `embed_query` 的類別都要在同一個類別裡給值地宣告 `query_instruction`（Workers AI adapter、`FakeEmbeddingProvider`、api 的 `_ProviderNotConfigured` 都有；後者報 None）；它看不到繼承與轉送。(2) 行為測試 `tests/unit/test_workers_ai_reports_instruction.py` 檢查**值**：正式的建立入口照設定建 adapter、adapter 報出的值就是請求本體裡送出的 `instruction`。服務在送出前比對的是執行時讀到的值。要不要再嚴格到「沒宣告就擋」，等 Kevin 決定能不能在那些替身各加一行。背景整批向量化（`embed_documents`）不看這個屬性，行為不變。
8. **同一題的全部組 × 全部下限在同一個唯讀、REPEATABLE READ 交易裡跑**（向量在交易外先算好），各組的差異只來自設定。
9. **報告**：只有一組、沒有覆蓋、沒有 `--split`：和以前一模一樣（就是 `render_search_eval`）。其他情況：開頭印這次跑哪一半（有 `--split` 時）與查詢向量的次數；每組一段，開頭一行「第 N 組：鍵=值、…」（指示文字超過 40 字截短顯示、標總字數，存的值不截；沒有覆蓋寫「沒有覆蓋（用設定檔的值）」），接那一組的報告；兩組以上最後印並排表：每個下限 × 每組題目 × 每組排名一行，一行裡各組的命中數、命中率與 MRR 並排。

## 理由

- 標記放 `note`：題目檔格式不變、舊檔照樣能用；寫歪的標記一律不收，不會默默把該分組的題目當成沒分組（「明明有卻沒算」比多擋一次嚴重）。
- 一組一筆 `eval_run`：`results` 不用改格式，既有讀它的程式不動；每筆都看得出當時用了什麼設定，之後比較不同天跑的結果也對得起來。
- 向量以「實際送出的指示文字」為鍵：重用規則只有一條、和其他鍵無關，B、C 加鍵時不用再想要不要多轉；封條與 `retrieve` 的核對讓「拿錯向量」在程式裡就擋下，而不是量出錯的數字。
- 不改 adapter 的送出方式：指示文字本來就是 adapter 建立時帶入，多建一個 provider 的成本只有一個 HTTP 用戶端；改 adapter 會碰到重試、記帳、回應檢查，風險比這個 PR 的目的大。只加一個唯讀屬性讓服務核對（不碰送出、重試、記帳），換來「provider 和設定接錯」在送出前就擋下。

## 取捨

- 每段不同的指示文字多一個 HTTP 用戶端（最多 8 個），指令結束時一起關。
- `--variant` 的值不能含 `;`：指示文字裡要用分號的話，這次做不到（要改成別的分隔或跳脫規則時再說）。
- 「兩組實際設定一樣」用套用後的值比：設定檔的 `query_instruction` 是 null 時，一組寫 `none`、另一組不寫鍵（沒有覆蓋）也算一樣——但 `--variant` 給了就每組都要寫，所以實際上只會是兩組都寫了同一個值。
- 舊的 `eval_run` 的 `settings` 是 `{}`，看不出當時的設定（那時只有設定檔的值，可以從當時的設定檔推）。
- 降版會丟掉 `settings`、`query_split`、`eval_query.split`；題目的分組重新匯入就回來，評估紀錄的設定丟了就回不來（遷移說明有寫，降版前先 `radar backup`）。
- 一次指令要等全部組都跑完才一起寫入；中途額度用完或連不上，這次全部組都不存（和以前「不存半套」一樣）。
- 報告裡只有「指示文字」這種可能很長的值會截短；之後加的數字類的鍵照原樣印。
