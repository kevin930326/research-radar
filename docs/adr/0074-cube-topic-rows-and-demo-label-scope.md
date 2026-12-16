# ADR-0074：計數方塊補主題、方法、主題組合、還沒分類四種列；示範站只算分類標籤公開的論文

- 狀態：提議（Story 9.2）
- 日期：2026-12-09
- 對應：epics Story 9.2、FR-22、FR-23、FR-42；架構文件 AD-5、AD-19、AD-20；ADR-0011（「哪些論文算數」
  「計數方塊」「點數字列出論文」、情境 18～22、「2026-11-27 更新」）、ADR-0007（寫出之前的自我檢查第 4 項）、
  ADR-0027（統計查詢的寫法）、ADR-0061（示範站的檔案、分類標籤公開的條件）、ADR-0062（計數方塊端點與 `cube.json`）

## 背景

ADR-0062 的計數方塊端點（成員版 `GET /api/v1/cube`）與示範站 `cube.json` 只有 `total`、`with_abstract`
兩種列；ADR-0011 定的六種列裡，`topic`、`method` 的查詢 Story 3.13 已經寫好（`list_cube_key_counts`）但沒有
放進回應，`topic_pair`、`pending_classification` 還沒有任何程式產生。Story 9.3 起的趨勢圖、主題交叉（2026-12-10 起畫面上叫「主題交集」，見 ADR-0080）都要用
這些列，所以這一輪要補。

補的時候有五件事 ADR-0011 沒寫清楚、或和示範站的白名單衝突，Kevin 2026-12-09 凌晨決定（下面「決定」1～5）。
最大的一件是示範站：摘要來源不允許公開的論文（現在是摘要來自 Semantic Scholar 的那些，`labels_allowed` 為否，
ADR-0061、AD-20），`papers-index.json` 不帶它們的分類標籤。如果 `cube.json` 的主題列照成員版一樣算進它們，
「每一格都要等於用 `papers-index.json` 重算的數字」（ADR-0007 第 4 項）就守不住；如果不算，「成員版的計數方塊
和示範站的 `cube.json` 逐列相同」（Story 9.1 的整合測試、ADR-0062）就守不住。兩條只能守一條。

## 考慮過的選項

### 一、這一輪加幾種列

| | 做法 | 選了會怎樣 |
|---|---|---|
| A | 只加驗收條件點名的 `topic_pair`、`pending_classification` | 9.3 的趨勢圖拿不到每個主題的篇數，還要再開一輪 |
| **B（選這個）** | 四種一起加：`topic`、`method`、`topic_pair`、`pending_classification` | 回應變大（見「量到的數字」）；9.3～9.5 要的列一次到位 |

### 二、示範站怎麼處理分類標籤不公開的論文

| | 做法 | 選了會怎樣 |
|---|---|---|
| A | 照成員版一樣算進主題類的列 | 示範站和成員版逐列相同；但 `papers-index.json` 沒有它們的標籤，重算對不上，要嘛把標籤放進索引（違反 AD-20），要嘛拿掉主題列的重算（ADR-0007 第 4 項守不住）；而且訪客可以用「主題格的篇數減掉索引裡數得到的」反推那幾篇的分類 |
| **B（選這個）** | 不算進 `topic`、`method`、`topic_pair`，也不算進 `pending_classification`；照舊算進 `total`、`with_abstract` | 重算只靠索引就做得到；示範站的主題篇數與占比比成員版少（刻意的）；成員版和示範站只有 `total`、`with_abstract` 兩種列整份相同 |
| C | 示範站的 `total` 也扣掉它們 | 示範站的總篇數、覆蓋率和成員版不同，論文清單點回去也對不上（清單照樣列出這些論文） |

### 三、「還沒分類」的定義

| | 做法 | 選了會怎樣 |
|---|---|---|
| **A（選這個）** | 算數的論文裡，有效分類沒有任何主題 key 的（沒有分類產出、AI 分類失敗只有被拒收那一筆、主題的有效值是空的都算）；有效主題是 `unclassified` 的**不**算；0 篇不產生列 | 「`total` ＝ 有主題的 ＋ 還沒分類」每一格都成立，可以寫成測試；`unclassified` 是 AI 看過、判定不屬於任何主題的結果，不是「還沒處理」 |
| B | 只算「AI 還沒跑完」的，失敗的另外算 | 要多一種列或多一種狀態；等式要多一項 |
| C | 0 篇也產生列（和 `with_abstract` 一樣） | 列數多一倍以上，而且前端看不出差別 |

### 四、主題組合含不含 `unclassified`

正常流程裡 `unclassified` 只會單獨出現（AI 輸出的驗證、人工修正都擋），所以含不含只影響不正常的資料。
**選不含**（兩個主題都不是 `unclassified`、`key_a < key_b`，"C" 定序）：主題交叉（2026-12-10 起畫面上叫「主題交集」）圖不會出現「某主題 × 未分類」這種
沒有意義的組合；一篇有三個主題就算進三格。

### 五、「還沒分類」那一格要不要點回論文清單

論文清單沒有「還沒分類」這個條件。**選不加條件、也不做這一格的點回測試**（點回測試照舊涵蓋其他五種列與情境 22）。
畫面上這一格的數字目前不做成連結（留給前端的 Story）。

## 決定

1B、2B、3A、4（不含）、5（不加）。

### 成員版

- `repo/stats.py` 新增 `list_cube_topic_pair_counts`（每個（期刊, 年份, 主題 A, 主題 B）一列）與
  `list_cube_pending_counts`（每個（期刊, 年份）一列，0 篇沒有列）。兩個都只從 view `counted_paper` 出發、
  接 `repo/visibility.visible_papers`、不讀 `paper` 表；「論文有這個主題」用 `repo/paper_filters.CLASSIFICATION_KEYS`
  （和 `list_cube_key_counts`、論文清單同一個片段）；別名帶 `topic`／`classification`，架構測試認得出它們不是
  第二個「全部篇數」查詢（ADR-0027）。`list_cube_counts`、`list_cube_key_counts` 不動。
- 新資料形狀另開類別：`domain/cube.CountedPairCell`（建構時檢查 `key_a < key_b`、兩個都不是 `unclassified`）、
  `CountedPendingCell`；`build_cube_rows` 多 `pair_cells`、`pending_cells` 兩個參數，預設空、有傳才產生那種列。
- `services/cube.get_cube` 在同一個唯讀 REPEATABLE READ 交易裡讀四個查詢，回應放六種列。
- **排序**（`build_cube_rows` 的說明、測試守著）：期刊照設定的順序、年份遞增；同一格依 `total`、`with_abstract`、
  `pending_classification`、`topic`、`topic_pair`、`method`（`CubeDim` 的順序）；`topic`、`method` 依 key，
  `topic_pair` 依（`key_a`, `key_b`），都用 "C" 定序。
- **每一格的等式**：同一個（期刊, 年份），`total` ＝ 有效分類至少有一個主題 key 的篇數 ＋ `pending_classification`。
  測試用自己的 SQL 數「至少有一個主題 key」（不經過 `repo/stats.py`）逐格比
  （`tests/integration/test_cube_topic_rows.py`）。

### 示範站

- 「分類標籤公開」只有一個來源：`domain/demo_export.DEMO_LABEL_ABSTRACT_SOURCES`（`labels_allowed`、view
  `demo_full_paper` 用的同一份）。`repo/stats.py` 的示範站版本 `list_demo_cube_key_counts`、
  `list_demo_cube_topic_pair_counts`、`list_demo_cube_pending_counts` 在成員版的條件上多一句「沒有目前的摘要，
  或目前的摘要來源在這份清單裡」（同一篇最多一筆目前的摘要），清單以參數傳進 SQL，不另寫一份。
- `services/demo_export` 照舊直接呼叫 `build_cube_rows`（`total`、`with_abstract` 用 `list_cube_counts`，和成員版
  同一個查詢）。
- `DemoCube` 收六種列，檢查：每一格一定有 `total`（大於 0）與 `with_abstract`（不超過 `total`）；同一格同一列
  （種類加 key）不重複；主題類的列篇數大於 0、不超過那一格的 `total`，而且那一格一定有 `total`；
  `topic_pair` 不含 `unclassified`（`key_a < key_b` 由 `CubeRow` 檢查），篇數不超過兩個主題各自的 `topic` 列
  （兩列都要有）。
- **自我檢查第 4 項擴到四種新列**：寫出 `cube.json` 之前只用同一次匯出的 `papers-index.json` 逐列重算。
  索引分得出兩種「沒有主題」：`classification_state` 是 null＝標籤不公開（不算主題、也不算還沒分類）；
  不是 null、`topics` 是 null 或空陣列＝還沒分類。`topic`、`method` 是 `topics`／`methods` 有那個 key 的篇數，
  `topic_pair` 是同時有兩個不是 `unclassified` 的主題的篇數。只有一邊有的列也算不同；原因裡不印 key
  （檔裡的值，ADR-0061 的日誌限制）。**不為了重算把任何不公開的資訊加進索引**——索引現有的欄位就分得出來。
- 示範站每一格的等式：`total` ＝ 有主題的 ＋ `pending_classification` ＋ 標籤不公開的篇數
  （`tests/unit/test_cube_topic_cells.py` 用範例資料、`tests/integration/test_cube_topic_rows.py` 用資料庫各測一次）。
- `DEMO_FORMAT_VERSION` 不加一：列的形狀（`CubeRow`）與檔案的欄位都沒變，只是列的種類變多；在常數的註解寫明。

### 成員版和示範站的對照

- `total`、`with_abstract` 兩種列整份相等（`tests/integration/test_cube_api.py::test_member_cube_matches_the_demo_cube`，
  原本比整份 `rows` 的那一句改成只比這兩種，Kevin 2026-12-09 准改）。
- 主題類四種列：成員版扣掉標籤不公開的那幾篇（測試自己用 SQL 找出來、自己算它們佔的列）之後，和示範站逐列相等；
  範例資料裡至少有一列兩邊真的不同（摘要來自 Semantic Scholar、主題 `erp` 的那一篇）。

### 點回論文清單

`tests/integration/test_paper_list_click_back.py` 擴到 `topic_pair`（查清單帶兩個 `topic` 與 `topic_match=all`）
與 ADR-0011 情境 22（「另有 N 篇」的條件：選的期刊、比當年度晚的每一年；N 照 `web/src/stats/trend.ts` 的
`laterPapers` 算），`pending_classification` 只比方塊那一邊。

## 理由

- 四種一起加，9.3～9.5 不用再回頭改端點與匯出；查詢都是既有片段的組合，成本低。
- 示範站不算標籤不公開的論文，是唯一同時守得住 AD-20（不公開的標籤不出現在示範站）與 ADR-0007 第 4 項（每格都能
  用公開的索引重算）的做法；而且排除得乾淨，訪客無法從主題格的數字反推那幾篇的分類（主題格裡根本沒有它們）。
  它們是「標籤不公開」這件事本身，索引早就看得到（`classification_state` 是 null），不是新的資訊。
- 「還沒分類」照「沒有任何主題 key」定義，等式才單純、才測得出來；`unclassified` 是有結果的判定。

## 取捨

- **示範站的主題篇數、占比比成員版少**：同一年同一個主題，示範站的分子少了標籤不公開的論文、分母（`total`）沒少，
  所以占比會偏低一點。使用者看得到的影響：示範站的趨勢圖和成員版不會完全一樣；「還沒分類」的篇數也不含這些論文，
  所以示範站同一格「有主題的＋還沒分類的」比 `total` 少。畫面上要怎麼說明，留給前端的 Story（9.3／9.6）。
- 這一點**取代** ADR-0062「示範站：`DemoCube` 只收 `total` 與 `with_abstract`」那一句，以及 Story 9.1 驗收條件
  「成員版計數方塊端點的回應與示範站匯出的 `cube.json`，列排序後逐列相同」裡主題類四種列的部分（`total`、
  `with_abstract` 仍然逐列相同）。舊 ADR 只加註、不改原文。
- 回應變大：首頁與資料涵蓋範圍頁每次載入都打這個端點（見下面量到的數字）。這一輪不加篩選參數、不拆端點。
- 「還沒分類」那一格點不回清單；之後要點回，得在論文清單加一個條件。
- 理論上的不一致：`find_ai_block` 先看處理計畫再看有效值，手填書目（`origin = manual`）的論文分類一律是
  `not_applicable`；如果哪天有算數的手填論文又被人修正過分類，示範站的 SQL 會算它有主題、索引卻沒有標籤，
  自我檢查會擋下那次匯出（失敗是安全的那一邊）。現在沒有任何程式會建手填論文（`create_manual` 還沒有），先不處理。

## 量到的數字（只量、不改設計）

2026-12-09 在測試用的資料庫（radar-ci）用自己產生的假資料量一次：14 本期刊、2002～2026 共 25 年、10,000 篇、
每篇 1～3 個主題（19 個主題、9 個方法）、5% 沒有分類產出；灌完資料**不做 ANALYZE**（最壞的情況）。

| 項目 | 數字 |
|---|---|
| 成員版 `get_cube`（四個查詢＋序列化），5 次 | 0.32～0.36 秒，中位數 0.34 秒 |
| 列數 | 21,416（`total` 350、`with_abstract` 350、`pending_classification` 35、`topic` 6,258、`topic_pair` 11,434、`method` 2,989） |
| 成員版回應 JSON | 2,227,336 位元組（約 2.2 MB）；gzip 後 94,247 位元組 |
| 示範站 `cube.json`（假資料全部標籤公開） | 2,227,354 位元組；gzip 後 94,225 位元組 |

時間低於 1 秒；**大小超過 1 MB**，一半以上是 `topic_pair`。API 目前沒有開壓縮。這一輪不改設計，要不要處理由 Kevin
決定（`docs/runs/epic-9b/SUMMARY.md`）。

量測時發現：「還沒分類」原本用 `NOT EXISTS (有效分類有主題 key)`，統計資訊還沒更新時（剛大量寫入、從備份還原後
autovacuum 還沒跑）規劃器選巢狀迴圈反連接，每篇重算一次有效分類的 view，1 萬篇超過 30 秒（預設
`statement_timeout` 是 5 秒）；ANALYZE 之後 0.05 秒。改成「篇數 − 有主題 key 的篇數」（`LEFT JOIN` 有效分類、
兩個 `count(DISTINCT …)` 相減，和 `list_cube_key_counts` 同一個 JOIN 形狀），兩種情況都 0.05～0.07 秒，結果相同。
定義沒變。

## 名詞

- **主題組合（`topic_pair`）**：同一篇論文同時屬於的兩個主題；一篇有三個主題就有三個組合。
- **還沒分類（`pending_classification`）**：算數的論文裡，有效分類一個主題都沒有的篇數（還沒跑、跑失敗都算；
  `unclassified` 不算）。
- **標籤不公開**：摘要來源不允許公開的論文，示範站不放它的分類標籤，也不把它算進主題類的計數。

2026-12-16 註：回應大小要不要處理這一題在 ADR-0081 結案（不處理）；成員版端點的三種計數改由一句合併的查詢算，定義不變。
