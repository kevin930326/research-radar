# ADR-0065：DOI 不符合期刊前綴的論文不算數：DOI 前綴是追蹤範圍的一部分，`radar rescope` 重算既有論文

- 狀態：已接受（epic-4d；PR #177 合併；內文列給 Kevin 的事項另計，見索引說明）
- 日期：2026-11-29
- 對應：ADR-0011「哪些論文算數」第 1 點（設定改了用 `radar rescope` 重算）；ADR-0027（`counted_paper`、計數方塊、覆蓋率）；ADR-0022（reparse）；ADR-0026（寫入鎖）；ADR-0028（變動偵測）；ADR-0052（示範站可用，同類的「設定改了重判」先例）；ADR-0061（示範站匯出）；AD-5（追蹤範圍只有一個判定）；epic-4d 任務檔

## 背景

2026-11-28 Kevin 在真實資料庫唯讀查到：算數的 10,525 篇裡約 253 篇（2.4%）不是 14 本追蹤期刊的正式版，卻被算進去：

- 掛在 JAIS（1536-9323）名下、DOI 是 AIS 旗下別的期刊（`10.17705/1cais…`、`1relc…`、`3jmwa…` 等）：94 篇。
- 掛在 JAIS 名下、DOI 是典藏庫、研討會論文集、ResearchGate、假 DOI（`10.18690/978-961-…`、`10.13140/rg.…`、`10.24451/arbor.…`、`10.1000/…faketemporaryforimport`）：141 篇。
- 其他期刊名下、DOI 不是出版社前綴（例如 DSS 名下的 `10.2139/ssrn…`）：18 篇。

原因推測是 OpenAlex 把 AIS 電子圖書館的各種東西都掛到 JAIS 這個來源。各期刊篇數、趨勢、覆蓋率因此多算，搜尋的 `tracked` 範圍混進不是這 14 本的東西，評估題組 q01 有兩篇正解是這一類。Kevin 決定：**標成不算數，不刪資料**；設定拿掉或放寬之後要能改回。

## 考慮過的選項

### 「不算數」用什麼表達

- **A. 新的 `excluded_reason` 代碼**：最直覺（非研究文章也是這樣標的），但被排除的論文會在幾個成員看得到的地方**消失**：成員的文獻庫清單（`repo/paper_list.py` 的 `personal` 範圍不含被排除的）、論文頁（`repo/papers.find_paper_page_facts` 只讀 `excluded_reason IS NULL`）、加進文獻庫（`repo/library.create_library_item`）、檢索。違反「成員文獻庫裡的論文不能消失」。另外 `excluded_reason` 是非研究文章規則每次從暫存列整欄覆寫的，兩種原因擠一欄會互相蓋掉；AI 與向量化的計畫（`domain/processing.plan_for`）也會跳過被排除的論文。
- **B. 把 DOI 前綴當成追蹤範圍的一部分**（選這個）：`domain/scope.is_in_scope` 多看 DOI，不符合的 `paper.in_scope` 是 false（「追蹤範圍外」）。`counted_paper` 本來就要求 `in_scope`，所以統計、計數方塊、覆蓋率、`tracked` 搜尋、示範站匯出都自動不算；成員文獻庫、論文頁、`lab` 範圍照「追蹤範圍外的論文」既有的規則還看得到（`lab_visible` 只會由 false 變 true、不會變回 false）。不用遷移。
- **C. 新欄位＋改 view**：分得出「為什麼不算數」，但要遷移、改 `counted_paper`、`demo_full_paper` 兩個 view、重建權限；「為什麼」用 `radar rescope` 的試跑報表重算就分得出，不值得。
- **D. 刪除**：Kevin 明確不要。

### 既有資料怎麼重算

- **甲. 沿用 `radar reparse`**：reparse 沒有試跑模式、會重寫摘要與書目、只重寫「有原始資料、解析得過、不是 STALE」的論文（其餘維持舊的 `in_scope`，重算不完整），也印不出這次要的報表（每本期刊×每個前綴、在文獻庫裡的、評估題組正解）。
- **乙. 新指令 `radar rescope`**（選這個）：ADR-0011「哪些論文算數」第 1 點本來就把「設定改了重算 `in_scope`」分給 `rescope`，ADR-0027 也寫了「`radar rescope` 還沒做」；這一輪把它做出來。

## 決定

1. **設定**：`config/journals.yaml` 每本期刊加 `doi_prefixes`（字串清單，要加引號）。值是顧問 2026-11-28 依真實資料庫唯讀查詢的 DOI 前綴統計推的初稿（MISQ `10.25300`；ISR `10.1287`；JMIS `10.1080`；JAIS `10.17705/1jais`；EJIS `10.1080`、`10.1057`；ISJ `10.1111`；JIT `10.1177`、`10.1057`；JSIS、DSS、I&M、I&O `10.1016`；PMJ `10.1177`、`10.1002`；IEEE TEM `10.1109`；DATA BASE `10.1145`），實作端無法確認真假，**上線前用 `radar rescope` 的試跑報表核對**。空的或不寫＝那一本不檢查 DOI。驗證（錯了啟動檢查列出問題、不啟動）：去頭尾空白、ASCII 轉小寫；形狀 `10.<數字>(.<數字>)*`，後面可以接 `/<不是空的後段>`；同一本裡重複、空字串、不是字串（例如沒加引號被讀成數字）都算錯。
2. **判定（全專案唯一）**：`is_in_scope(期刊, 出版年, 設定, *, doi)`。`doi` 是**必填**的關鍵字參數（可以傳 None）：有預設值會讓新的呼叫端忘了帶。規則是原本的兩個條件**而且**（`doi` 是 None，或那本期刊沒設前綴，或 DOI 符合其中一個前綴）。**沒有 DOI 的論文行為和以前完全一樣。** 比對（`domain/scope.doi_matches_prefix`）：前綴沒有 `/`（`10.1287`）→ DOI 第一個 `/` 前面那段要完全相同（`10.12870/…` 不算）；前綴有 `/`（`10.17705/1jais`）→ DOI 以它開頭就算（`10.17705/1cais…` 不算）。大小寫不分。`ScopeSettings` 多一個 `doi_prefixes`（依 ISSN-L，預設空的＝不檢查任何期刊）；`JournalsConfig.scope_settings()` 與 `DomainConfig.scope_settings()` 都帶。
3. **新資料**：`repo/papers.upsert_by_external_id` 用這篇論文**寫完之後保有的全部 DOI** 判定（`domain/scope.is_in_scope_for_dois`：任一個符合就算、都沒有 DOI 時照 `doi=None`；`radar rescope` 的重算也只經它）。新論文是這筆資料帶的 DOI；既有論文是已經存下的 DOI ∪ 這次認領到的，在鎖住論文列、認領完識別碼之後、寫論文之前算（鎖的順序不變）。每週更新（第一次匯入就是第一次每週更新）與 `radar reparse` 都經過它、都用 `DomainConfig.scope_settings()`（worker 的 `load_scope`、CLI 的 `reparse`）。STALE 照舊什麼都不寫；`lab_visible`＝原本的值 OR `in_scope` OR expansion；`first_snapshot_id` 照舊只指給 `in_scope` 的論文。
4. **既有資料：`radar rescope`**。
   - 預設是**試跑**：一個唯讀、REPEATABLE READ 的交易讀完所有論文（不分 `origin`），用存下的 `journal_issn_l`、`publication_year` 與這篇所有 DOI 重算完整的判定（`is_in_scope_for_dois`：期刊清單、起始年、DOI 前綴，任一個 DOI 符合就算），印報表、不寫任何東西（也不寫稽核）。
   - 加 `--apply` 才寫：照 `radar reparse` 先拿寫入鎖（拿不到、或每週更新正在抓取，就拒絕、不寫）；讀論文時用 `SELECT … FOR NO KEY UPDATE OF paper` 把每一頁的論文列鎖到交易結束（試跑不鎖）。寫入鎖只擋得住每週更新與 reparse；改既有論文的寫入（`upsert_by_external_id`）一定先用 `FOR UPDATE` 鎖論文列，和 `FOR NO KEY UPDATE` 互斥，所以之後若有沒拿寫入鎖的寫入路徑（例如 Epic 6 的上傳），也會和套用排隊：套用讀完到 commit 之間別人改不了這幾篇的期刊、出版年、`in_scope` 或替它掛 DOI；別人先拿著鎖的，套用等它 commit 再讀（讀事實的那一句在鎖住之後另外執行，讀得到它寫完的樣子）。**一個交易**裡重算 → 只改值會變的列的 `in_scope`（false → true 時 `lab_visible` 一起設成 true，CHECK `in_scope_implies_lab_visible`；true → false 時 `lab_visible` 不動）→ 寫一筆稽核（`rescope_papers`、系統身分，`detail` 只有兩個篇數）。不寫 `first_snapshot_id`、`updated_at` 或其他欄位（`updated_at` 照 ADR-0052 第 9 點重判 `demo_eligible` 的先例不動）。跑第二次不會再改任何列，仍記一筆 0 的稽核。套用後印同一份報表、標明「已套用」。
   - 報表只印 DOI 與數字（不印標題、不印任何成員資料）：會從算數變成不算數的、會變回算數的（每本期刊×DOI 登記者前綴、合計；一篇有兩個以上不同前綴時每個前綴各算一次、合計照篇數，這時分組下面多印一行說明）；前者裡目前在 `counted_paper` 的、在至少一位成員文獻庫裡的、是評估題組正解的；追蹤期刊裡沒有 DOI、**存下的** `in_scope` 為真的（不用重算後的值：試跑還沒寫入）；有兩個以上 DOI 的；每一篇的 DOI。
5. **同一個標題兩篇**（例：ISR 名下一篇典藏庫的 `10.18154/…` 與一篇出版社的 `10.1287/…`）：前綴規則把典藏版標掉，正式版還在 `counted_paper`；不另外做「合併重複」。

## 會怎麼影響已經看得到的東西（逐項）

- **已發佈快照的數字會變少**：ADR-0011 乙是「統計即時算」——快照列只記編號與截至時間，篇數每次從 `counted_paper` 算。所以套用 `rescope --apply` 之後（或部署後第一次每週更新、reparse 重寫到那篇時），**同一個快照編號下**的總篇數、各期刊篇數、趨勢、覆蓋率都會少掉這些論文；快照列本身不變。「本週新增」同理（被標掉的那幾篇如果是本週新增，本週新增也少）。
- **示範站**：`demo_eligible` 的判定（授權、出版社、期刊排除清單，ADR-0052）不因為這一輪改變，`radar rescope` 不寫這一欄。`demo_full_paper` 與匯出都從 `counted_paper` 出發，所以**下一次匯出**就不含這些論文；已經匯出的檔案是凍結的，不變。
- **每週更新的變動偵測（ADR-0028）**：`in_scope` 不算進 `source_hash`，所以不觸發 AI 或向量化重做。這些論文的 AI 產出、向量、原始資料、摘要都留著。AI 與向量化的計畫不看 `in_scope`（`domain/processing.plan_for` 只看 `origin`、`excluded_reason` 與目前的摘要；向量化的選取只看 `excluded_reason`），所以之後照舊會處理這些論文。
- **部署順序**：部署後，每週更新與 reparse 重寫到的論文會**自動**照新規則判定（不用等 rescope），所以要先用新程式碼跑 `radar rescope` 試跑、核對前綴表，再換上新的 worker 與套用。
- **搜尋**：`tracked` 範圍從 `counted_paper` 出發，會少這些論文；`lab`、個人文獻庫範圍照舊（檢索的程式與設定沒動）。
- **成員文獻庫、論文頁**：被標掉的論文 `lab_visible` 不動，照「追蹤範圍外的論文」的規則還在成員的文獻庫清單與 `personal` 範圍、論文頁看得到、修正過的分類還在（`judgment_event` 不動）。論文列與論文頁回應裡的 `in_scope` 欄位值會變成 false（欄位本來就有，API 的形狀不變）。
- **上傳／成員加入**：目前沒有上傳 PDF 建立論文的路徑（`AddedVia.UPLOAD` 是 Epic 6 預留的），寫論文的只有每週更新與 reparse 兩條。成員加入文獻庫（`create_library_item`）不改 `in_scope`。之後 Epic 6 的上傳如果經 `upsert_by_external_id`，對到這種論文時 `in_scope` 會是 false，照「追蹤範圍外」的規則不自動分享。
- **每週更新本來就不收沒有 DOI 的論文**（`domain/collection.py`）：所以「沒有 DOI 不檢查」只影響更早寫入或其他路徑的論文；試跑報表第 4 項列出有幾篇。
- **`radar coverage` 的提示**：計數裡有設定沒有的期刊時，原本提示「rescope 還沒做、先把期刊加回設定」；改成請對方跑 `radar rescope`（不加參數先試跑看報表，確認後加 `--apply` 套用）（Kevin 2026-11-29 決定）。

## 理由

- B 只動一個判定函式與一個新指令，不改 schema、不改 view、不改 API 形狀，而且「看得到」的規則照既有的「追蹤範圍外」走，不用為這一類另外寫規則。
- 判定只有 `domain/scope.py` 一份（`is_in_scope`，多個 DOI 時 `is_in_scope_for_dois` 逐一呼叫它；AD-5），試跑報表也呼叫同一個純函式（不在 SQL 另寫一份比對），套用和新資料兩條路不會算出不一樣的結果。
- `doi` 必填：上一輪的教訓是「有預設值會讓新的呼叫端忘了帶」，必填時漏帶在型別檢查與執行時都會失敗。
- 試跑預設、`--apply` 才寫：前綴表是推的初稿，先讓 Kevin 看報表再寫。

## 取捨

- 分不出「為什麼不算數」：資料庫裡只有 `in_scope` false，看不出是期刊不在清單、太早，還是 DOI 不符合；要知道就跑試跑報表（或用 `config/` 對照 DOI）。
- 已發佈的數字會在同一個快照編號下變少（見上面第一點），不另建快照；要「凍結的歷史數字」得等 ADR-0011 乙以外的設計。
- 試跑在一個唯讀交易裡讀完所有論文（真實資料約一萬篇，每頁 500 篇），報表只留會變的那幾百篇，記憶體不大；套用持有寫入鎖的期間每週更新的套用與 reparse 會被擋下（和 reparse 一樣）。
- `updated_at` 不動：之後「最近改過」之類的查詢看不到 rescope 改過的論文；稽核有篇數，試跑報表有每一篇。

## 已知限制

- **一篇有兩個以上 DOI 時任一個符合就算符合**（`external_id` 只有 `(scheme, value_norm)` 唯一，理論上可能）；報表另外印有幾篇是這種情況。
- **寫入與重算看的是同一組 DOI**：`upsert_by_external_id` 用這篇寫完之後保有的全部 DOI（已存的 ∪ 這次認領到的），不只看這筆來源資料帶的那一個。來源資料沒有 DOI、而資料庫裡那篇有一個不符合的 DOI 時，reparse 重寫後仍是追蹤範圍外；這次帶來的 DOI 不符合、但存下的另一個符合時，判成追蹤範圍內。兩種都和 `rescope` 的結論相同。STALE、「識別碼分屬兩篇」、「同一種識別碼對不上」照舊什麼都不寫。
- **套用和沒拿寫入鎖的寫入者會死結的情況**：套用依 id 由小到大鎖論文列；一個交易寫很多篇、順序不固定的寫入者（沒拿寫入鎖時）可能和它死結，PostgreSQL 會退回其中一個，被退回的整個重跑即可。每週更新與 reparse 有寫入鎖，不會和它同時跑。
- **套用期間別的寫入要等多久**：套用鎖論文列用 `FOR NO KEY UPDATE`、不用 `FOR UPDATE`。差別在外鍵：新增一筆指向論文的列（成員加文獻庫、`llm_ledger` 等）時 PostgreSQL 會對論文列拿 `FOR KEY SHARE`，它和 `FOR UPDATE` 衝突、和 `FOR NO KEY UPDATE` 不衝突，所以這類新增不用等套用。和 `FOR UPDATE` 互斥這點不變：改既有論文的 `upsert_by_external_id`、AI 結果切換（`repo/papers.find_paper_llm_source(for_update=True)`）、向量寫入（`repo/embeddings`）都先用 `FOR UPDATE` 鎖論文列，仍會等套用 commit（一篇一個短交易，只是等，不會死結）。套用自己的 `UPDATE` 只改 `in_scope`、`lab_visible`（不在任何唯一索引裡），PostgreSQL 也只拿 `FOR NO KEY UPDATE`，不會升級。
- **前綴表是推的初稿**，要用試跑報表核對；期刊沒設前綴＝不檢查。
- 期刊不在設定裡（被拿掉的期刊）的論文，報表的期刊 key 印「（設定沒有）」。

## 名詞

- **DOI 前綴設定（`doi_prefixes`）**：`config/journals.yaml` 每本期刊「正式版的 DOI 長什麼樣」的清單；有 DOI 卻不符合的論文不算數。
- **DOI 登記者前綴**：DOI 第一個斜線前面那段（例如 `10.17705`），代表是哪個單位登記的；試跑報表依它分組。
- **`radar rescope`**：依目前的設定重算既有論文「在不在追蹤範圍內」；不加 `--apply` 是試跑，只讀、印報表；加了才寫。
- **試跑（`radar rescope`）**：只讀、不寫任何東西，先印出「會改哪些」的報表給人核對。
