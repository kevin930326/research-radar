# ADR-0082：用 DOI 查單篇與 Crossref

- 狀態：提議（Story 6.4a 的實作做法，等 Kevin 看過）
- 日期：2026-12-17
- 對應：epics Story 6.4（拆成 6.4a：只查得到書目，不改上傳項目的狀態）；PRD FR-12；架構文件 AD-5、AD-6、AD-25；ADR-0001（`PaperSource` 那一列的 2026-12-08 註）、ADR-0013「辨認」第 3 點、ADR-0014、ADR-0020、ADR-0021、ADR-0029、ADR-0031、ADR-0065（本 ADR 只寫「怎麼做」，不改這些 ADR 的決定）

## 背景

ADR-0013 定了上傳的 PDF 有 DOI 時「查資料庫 → 沒有就查 OpenAlex → 再沒有查 Crossref」。到 Story 6.4 之前只有每週更新會呼叫 OpenAlex（依期刊整本抓），Crossref 一行程式都還沒有。要先定的事：

- OpenAlex 要用哪個端點查一篇：架構測試只准 OpenAlex adapter 送網址結尾是 `/works` 的請求。
- Crossref 的速率、要不要留聯絡方式、DOI 放進網址怎麼編碼、回 200 時要驗什麼。
- Crossref 回來的資料能不能寫進論文、會不會蓋掉 OpenAlex 已經有的。論文上只有 `openalex_fetched_at` 一欄抓取時間（ADR-0020：每個來源一欄），這一輪的遷移只准動 `raw_fetch`、`api_call` 的來源 CHECK。
- OpenAlex 暫時連不上時要不要改問 Crossref。
- 服務函式要不要順便寫入論文。

### 查到的 Crossref 官方規定（2026-12-17）

- 「Access and authentication」頁（最後更新 2025-10-16）：「Anyone can access the REST API, no signup or registration is required.」三種用量：公開（不留聯絡方式）、polite（`mailto` 參數或 User-Agent 帶 email）、付費。表格：公開的 DOI 單篇查詢每秒 5 個、同時 1 個；清單查詢每秒 1 個、同時 1 個（polite 是 10 個／3 個、3 個／3 個）。超過回 429：「wait a short while and try your request again at a lower rate or with fewer simultaneous requests」。限制寫在回應標頭 `x-rate-limit-limit`、`x-rate-limit-interval`、`x-concurrency-limit`。被封鎖回 403。
- 同一頁：「we strongly recommend providing a `mailto` parameter」、「specify a `User-Agent` header that identifies you and your script」——列在建議做法，不是必要條件；沒有任何一頁說不留聯絡方式就不能用。
- 2025-11-05 的公告「announcing changes to REST API rate limits」：上面的數字從 2025-12-01 起生效。
- 舊版文件（GitHub `CrossRef/rest-api-doc`，已標為搬家）：「You should always url-encode DOIs and parameter values when using the API.」
- 沒有任何一頁提到 `Retry-After`。

所以這一輪**不用停下**：不留聯絡方式可以用，只是走公開用量。

## 考慮過的選項

**1. OpenAlex 查一篇用哪個端點**

| | 做法 | 缺點 |
|---|---|---|
| A | 單篇端點 `GET /works/doi:<DOI>` | 網址結尾不是 `/works`，要改守門測試的規則（這一輪不准動） |
| B | 清單端點 `GET /works?filter=doi:"<DOI>"`，值一律加雙引號 | 回的是清單，要自己挑出 DOI 一樣的那篇；DOI 本身有雙引號就包不起來 |

**2. Crossref 不留聯絡方式**

| | 做法 | 缺點 |
|---|---|---|
| A | 帶 `mailto`（polite 用量，速率高一倍） | 要放某個人的 email 進設定檔與每一個請求；Kevin 的規則不准 |
| B | 公開用量，User-Agent 用通用名稱（`doi-lookup/1.0`） | 速率低；對方無從聯絡，有問題時可能直接被擋（403） |

**3. Crossref 的資料怎麼寫進論文**

| | 做法 | 缺點 |
|---|---|---|
| A | 論文加一欄 `crossref_fetched_at`，Crossref 跟 Crossref 比新舊 | 要再一個遷移動 `paper`（這一輪不准）；兩個來源的書目還是會互相蓋 |
| B | Crossref 只新增、不更新：DOI 已經有主人就什麼都不寫，回 `stale`；新增時 `openalex_fetched_at` 留 NULL，OpenAlex 之後查得到時照現有規則整篇補上 | Crossref 自己的書目更正寫不進已經存在的論文 |
| C | 這一輪 `upsert_by_external_id` 遇到 Crossref 直接丟錯，等寫入的 Story 再定 | `ParsedPaper` 收了 `crossref` 卻寫不進去，下一個 Story 一定要回頭改寫入函式 |

**4. OpenAlex 暫時查不了時**

| | 做法 | 缺點 |
|---|---|---|
| A | 改問 Crossref，有就定案 | 存到比較差的書目（沒有摘要、期刊常對不上），而且照第 3 點 B，之後只有 OpenAlex 能把它補好 |
| B | 回「暫時查不了」，等下次再從 OpenAlex 問起 | 那一份 PDF 要等比較久才認得出來 |

**5. 服務函式要不要寫入論文**

| | 做法 | 缺點 |
|---|---|---|
| A | 查到就順便 `upsert_by_external_id` | 要先定上傳的 `origin`、可見範圍、排除規則與追蹤範圍外的處理，那些是下一個 Story 的事 |
| B | 只回解析好的書目，寫入由下一個 Story 做 | 這一輪的程式還沒有正式的呼叫端 |

## 決定

全部選 B／B／B／B／B。

1. **OpenAlex 單篇**（`OpenAlexSource.lookup_doi`）：同一個 adapter 物件、同一個清單端點 `GET /works`，參數只有 `filter=doi:"<DOI>"` 與 `api_key`。值一律加雙引號（OpenAlex 官方文件：值裡有逗號要加雙引號，逗號編成 `%2C` 一樣會被當成分隔）；DOI 本身有 `"` 時不送出、當作沒有。節流、重試（409、429、5xx、連線錯誤、逾時，照 `Retry-After`）、重試途中的額度判斷、每次嘗試的 `ApiCall` 都和抓期刊同一套（抽成 `_send`），`operation` 記 `lookup_doi`。回應用 `slice_results` 切原文，取第一個 `doi` 正規化後和問的一樣的那篇當原始紀錄（外部鍵是那一篇的 W 開頭 ID）；沒有一樣的（含結果是空的）＝沒有，不是錯誤。對上的那篇 `id` 看不懂才算失敗。
2. **Crossref adapter**（`radar/adapters/crossref`，設定 `config/crossref.yaml`，由 `radar.config.load_crossref_config` 讀，不放進 `DomainConfig`）：
   - 只用 `GET {base_url}/works/{DOI}`，DOI 整段 percent-encoding（`quote(doi, safe="")`，`/` 也編成 `%2F`），所以 DOI 裡的 `/..`、`?`、`#` 都不會變成別的路徑、查詢字串或錨點。不帶查詢參數、不帶 `mailto`、不帶任何人的 email 或專案名稱。
   - `base_url` 只收官方的 `https://api.crossref.org`（程式裡的常數 `CROSSREF_API_BASE_URL`；結尾的 `/` 可有可無），別的主機、路徑前綴、`http`、埠號在讀設定時就擋，DOI 不會被送到別的地方（審查後修正）。
   - User-Agent 只收通用的「名稱/版本」一個字（小寫英文與連字號／數字與點，例如設定檔的 `doi-lookup/1.0`）；空白分隔的其他字（括號裡的網址、email、說明）、大寫、`mailto`、專案名稱都在讀設定時擋（審查後修正）。
   - 送 `Accept-Encoding: identity` 請對方不要壓縮；這只是請求，對方照樣回壓縮的 200（`Content-Encoding` 不是空的、也不是 `identity`）時當查詢失敗：不重試、不讀本文、不存原文，所以大小上限數的一定是實際收到的位元組，不會先在記憶體裡解壓才數（審查後修正；第二輪補上「照樣壓縮就失敗」）。
   - 速率：每秒 1 個（設定檔驗證不收超過 5，官方公開用量的上限）。同一個物件同時只有一個請求在路上：一把鎖包住「等節流＋送出＋讀完本文」，多條執行緒共用同一個物件也一樣（審查後修正）。
   - `Retry-After` 跨查詢有效：物件記住「最早可以再送的時間」，下一次查別的 DOI 也先等到那時；還要等的超過 `retry_after_max_seconds` 就不送、直接當暫時查不了。HTTP 日期格式的 `Retry-After` 用注入的時鐘算（審查後修正）。記住的時間最多是現在起 1 天（adapter 的常數 `NOT_BEFORE_MAX_SECONDS`）：對方給極大的秒數（例如 `1000000000`，或長到轉成 `inf` 的數字）時截成 1 天，物件不會在整個存活期間都不再送（第二輪修正）。
   - 不跟著轉址（`follow_redirects=False`）：任何 3xx 都當查詢失敗、不重試，比「只擋別的網域」更嚴。
   - 429、5xx、連線錯誤與逾時照 OpenAlex 的寫法重試（stamina 指數退避，照 `Retry-After` 等，超過 `retry_after_max_seconds` 就停、不提早重送）；404＝沒有；其他狀態碼不重試、算失敗。
   - 回 200 時 adapter 驗兩件事：本文邊讀邊數、超過 `max_response_bytes`（2 MiB）就停（`Content-Length` 已經超過的連讀都不讀；`Content-Length` 只認 ASCII 數字）；要是 UTF-8 的 JSON。不符合是查詢失敗（`PaperSourceError`，不重試、不存）。
   - 符合就把整份回應原樣當原始紀錄交出去，外部鍵是查詢用的正規化 DOI。外層形狀（`status` 是 `ok`、`message-type` 是 `work`、`message` 是物件）與 `message.DOI` 正規化後和問的一樣，**改由解析驗**：AD-25 要求先存再解析，所以「完整收到、大小合格、是 JSON 的 200」一律先存原文與 `raw_fetch`，驗不過照樣回暫時查不了（審查後修正；原本在 adapter 裡驗，不合格的 200 不留原文）（`normalize_doi` 已經限定最長 500 字元、全部可印出、不含空白，`raw_fetch.external_key` 只要求非空）。每次嘗試記一筆 `ApiCall`（`operation` 是 `get_work`、`cost_usd` 是 0、沒有額度欄位）。錯誤訊息只有固定原因，不含網址與 DOI。
3. **只拿書目**（`radar/domain/parsers/crossref.py` 的 `parse_crossref_work`）：DOI、標題、作者、期刊、出版年、卷、期、頁、類型。摘要、全文與其他連結、授權、出版社、引用清單、被引用次數一概不讀；`ParsedPaper` 在 `source` 是 `crossref` 時直接擋下這些欄位（一定要有 DOI、不能有 OpenAlex ID）。架構測試 `tests/arch/test_crossref_requests.py` 守著 adapter 與解析函式的程式裡不出現 `abstract`、`link`、`mailto`、`@`（docstring 除外）；全文下載的禁用字清單不動。
   - 標題：`title` 可以沒有、是字串、或字串陣列；其他型別（數字、物件、陣列裡有不是字串的）是形狀錯，丟 `ParseError`（暫時查不了）。取第一個清成純文字後不是空的。清法沿用既有的 `strip_invisible`（HTML 實體解碼、拿掉看不見的格式字元）與 `normalize_text`（NFC、空白縮成一個），中間拿掉標籤樣的寫法（`<` 後面接英文字母或 `/`，所以 `x < y` 不算；屬性值認得 `"…"`、`'…'`，裡面的 `>` 不算標籤結尾）、控制字元換成空白。專案裡沒有現成「拿掉標籤」的函式（既有的檢查是「有標籤就拒收」），所以標籤這一步是新寫的。格式對、但都清完是空的回 None，服務函式當作「沒有」。
   - 期刊：`ISSN` 與 `issn-type[].value` 依序正規化，第一個在追蹤期刊 ISSN-L 清單裡的才填；都對不上就留空，不自己猜 ISSN-L。
   - 類型（`type`）要整個字串符合格式（`fullmatch`，結尾帶換行的不收）才填。
   - 其他欄位型別不對、空白或存不進資料庫時當作沒有，不讓一篇論文因為一個書目欄位整篇失敗；整份不是 JSON 物件、`status`／`message-type` 不對、沒有 `message`、DOI 看不懂或和問的不一樣、標題型別不對才丟 `ParseError`。
   - `ParsedPaper` 在 `source` 是 `crossref` 時也擋撤稿標記（`is_retracted` 一定是 false；撤稿與否只看 OpenAlex，審查後修正）。
4. **先存再解析（AD-25）**：兩種單篇查詢都先把原始內容 put 進 `raw/<來源>/<sha256>.json.gz`、寫 `raw_fetch`（同一個 sha256 已經有列就不再 put），才解析。`RawSource` 加 `crossref`，`RawRecord` 依來源檢查外部鍵（OpenAlex 是 W 開頭的 ID、Crossref 是正規化後的 DOI）。遷移 0031 只換 `raw_fetch`、`api_call` 的來源 CHECK；降版時有 `crossref` 的列就失敗、不刪資料。`radar reparse` 只讀來源是 `openalex` 的 `raw_fetch`，Crossref 的原始資料不讀、不算數（有測試）。
   - **Crossref 的 `external_key` 是問的 DOI，不保證原文就是那一篇**：先存再驗，所以 DOI 不一樣的 200、甚至不是 work 的 JSON（例如 `[]`）也會以問的 DOI 存成 `raw_fetch`。要用原文一定要經過 `parse_crossref_work(doi=external_key)`；不能把「Crossref 的 `raw_fetch` 裡有這個 DOI」當成「Crossref 有這篇」（第二輪補記）。
   - **reparse 會讀到哪些**：OpenAlex 單篇查詢存的原始檔和每週更新的是同一種（一篇 work 的原樣切片、`source=openalex`、外部鍵是 W 開頭的 ID），放在同一個池子裡，可能就是某個 W 最新的那一份；`radar reparse` 讀得到、照每週匯入的規則重寫那篇（`excluded_reason` 照排除規則整欄重算、`in_scope` 照追蹤範圍算），有整合測試確認不會出事。Crossref 的原始檔不讀。下一個 Story 替上傳的論文定自己的 `excluded_reason` 時，要一起想 reparse 會不會把它蓋掉。
   - **沒存的**：OpenAlex 那邊照每週更新的做法，只存「DOI 對上的那一篇」的切片；回應整份看不懂、或沒有一篇對得上時不存原文（每週更新也是只存切得出來的每一篇）。Crossref 不合格到「不是 JSON、太大、斷線」的也不存。
5. **寫入規則**（`upsert_by_external_id`）：`ParsedPaper.source` 收 `crossref`。Crossref 只新增、不更新——DOI 還沒有主人時新增一篇，`openalex_fetched_at` 留 NULL、不寫摘要；DOI 已經屬於某一篇（不論那篇有沒有 OpenAlex 的資料、Crossref 這份新不新）時什麼都不寫、不鎖、回 `stale`。OpenAlex 之後查得到同一篇時，因為 `openalex_fetched_at` 是 NULL，照原本的第 2 步整篇更新（書目換成 OpenAlex 的、掛上 OpenAlex ID、寫摘要）。新舊比較只在同一個來源內：OpenAlex 跟 `openalex_fetched_at` 比，Crossref 沒有可比的欄位所以不更新。
6. **服務函式**（`services/doi_lookup.lookup_paper_by_doi`，只給系統工作）：依序 OpenAlex → Crossref，回四種結果之一（`domain/doi_lookup.DoiLookupOutcome`）：找到（帶來源與 `ParsedPaper`）、兩邊都沒有、暫時查不了、今天額度用完。
   - 先用短交易讀今天 OpenAlex 的用量，和每週更新同一個算法、同一個上限（`config/openalex.yaml` 的 `quota`），到了就回「額度用完」，兩邊都不問。重試途中 OpenAlex 回報額度到了也是「額度用完」。
   - OpenAlex 其他失敗回「暫時查不了」，**不改問 Crossref**。
   - 解析失敗（OpenAlex 或 Crossref）、解析出來的 DOI 和問的不一樣，回「暫時查不了」；原始資料照樣已經存好。Crossref 的標題清完是空的回「沒有」。
   - 每次 HTTP 嘗試（成功、沒有、失敗）都用自己的短交易寫進 `api_call`；寫的時間點和每週更新一樣：一次查詢（含重試）結束、adapter 回傳或丟錯之後一起寫。外部查詢與物件儲存的呼叫時都沒有開著的交易（整合測試檢查）。
   - 額度共用：讀的是今天 OpenAlex 所有 `api_call` 的用量（每週更新的 `list_works` 也算，有整合測試），門檻是呼叫端傳進來的 `quota`。每週更新的接法是建 adapter 和傳 `quota` 都用同一份 `load_domain_config().openalex`；下一個 Story 接上這個函式時要照一樣的接法（不另開一份設定）。
   - 兩個來源用函式注入（`Callable[[str], SourceLookup]`，真的函式是 adapter 的 `lookup_doi`），照 ADR-0001 不另建 port；`PaperSource` 的 Protocol 不動。
   - 只回解析好的書目，不寫論文、不改上傳項目的狀態；查資料庫那一步也由呼叫端做。

## 理由

1. **清單端點加篩選**：守門測試「OpenAlex 只送 `/works`」不用改，額度、重試、節流全部沿用；挑同 DOI 的那篇也順便擋掉 OpenAlex 回錯篇的情況。
2. **公開用量**：官方文件明寫不用註冊、聯絡方式是建議不是必要；每秒 1 個已經遠低於公開上限（5 個），上傳的 PDF 一批最多 100 份（`config/uploads.yaml`）、而且只有 OpenAlex 查不到的才問 Crossref。
3. **Crossref 只新增**：不用動 `paper` 表，也不會出現「兩個來源的書目互相蓋來蓋去」；OpenAlex 的資料比較完整（摘要、引用、授權），讓它永遠可以補上、Crossref 永遠不會蓋掉它，正是 ADR-0020「每個來源一欄、只跟同來源比」想避免的問題。
4. **OpenAlex 失敗不改問 Crossref**：照第 5 點，Crossref 先寫進去的書目之後只靠 OpenAlex 補；暫時失敗就改問，會把很多本來 OpenAlex 查得到的論文先存成比較差的版本。
5. **整段編碼 DOI**：DOI 常有 `;`、`#`、`?`、`/`、括號，舊版官方文件要求一律編碼；`/` 也編，才不會被 HTTP 程式庫當成路徑的 `..` 整理掉、跑到別的端點。

## 取捨

- **DOI 裡有雙引號的，OpenAlex 一律當沒有**：包不進篩選值；會直接問 Crossref。這種 DOI 極少見，但碰到時書目會比較差、也拿不到摘要。
- **`|` 在雙引號裡的意思官方文件沒寫**：如果 OpenAlex 把它當成「或」，會回兩組結果；靠「DOI 要一樣」的比對擋下，最壞是當成沒有、改問 Crossref。
- **Crossref 的 `%2F` 編碼沒有真的打過 API 驗證**（這一輪不准呼叫外部）：官方舊文件要求一律編碼，新文件的例子都沒編。第一次在主機上真的查時要看一次（見下面「換版注意」）；如果 Crossref 不認 `%2F`，會一律回 404，服務函式會把 OpenAlex 查不到的都當成「兩邊都沒有」。
- **不跟任何轉址**：Crossref 如果哪天把單篇端點改成轉址，這裡會全部失敗（暫時查不了），不會默默跟到別的地方。
- **Crossref 只新增、不更新**：Crossref 自己的書目更正寫不進已經存在的論文；OpenAlex 查得到之前，那篇論文就停在第一次查到的樣子。
- **Crossref 的類型照原字串存**（例如 `journal-article`，OpenAlex 是 `article`）：每週匯入的收錄過濾看的是 OpenAlex 的類型；寫入上傳的論文時要不要對照，留給下一個 Story。
- **解析失敗回「暫時查不了」**：如果是來源資料本身一直壞，下次重查還是失敗；原始資料已經存著，可以等解析程式修好後再處理。
- **節流與「同時一個」只在同一個 adapter 物件內有效**（同 ADR-0021）：同一個物件給多條執行緒共用沒問題（有鎖）；不同行程或不同物件各自有節流，同時兩個工作在查時總速率會加倍。Crossref 的「同時 1 個」要靠呼叫端（下一個 Story 的工作佇列）只在一個地方呼叫。
- **重試途中程序被停，那幾次嘗試會漏記 `api_call`**：嘗試先記在記憶體，一次查詢結束才寫進資料庫；在等 `Retry-After` 或退避時程序被停，已經送出的那幾次不會進 `api_call`，OpenAlex 的本地用量也會少算一點。每週更新也是這樣寫（`ingest.fetch_journal` 在每一頁查完後一起寫），這一輪照同一種做法、不另改；要改就兩條路徑一起改（adapter 每次嘗試後回呼寫入）。
- **OpenAlex 回永久性的 4xx（例如篩選值看不懂的 400）也算暫時查不了**，到不了 Crossref：照「OpenAlex 暫時查不了不問 Crossref」，寧可不存比較差的書目；那一份 PDF 每次重查都一樣，下一個 Story 要設重查上限或讓管理者看得到。
- **DOI 裡有 `\` 時 OpenAlex 可能回 400**（雙引號裡的 `\` 官方文件沒寫）：照上一條會一直是暫時查不了；機率極低，沒有另外擋。
- **沒有整體時間上限**：一次查詢最壞約幾分鐘（每次嘗試的逾時＋最多三次 `Retry-After` 等待）；多條執行緒共用同一個 adapter 物件時，還要加上排在前面的查詢的等待（等鎖沒有上限，排 N 個就可能等 N 倍）。下一個 Story 不要在使用者的請求當下同步呼叫。
- **Crossref 新建的論文的追蹤範圍、排除規則、類型對照，以及和「當初沒有 DOI 的 OpenAlex 那篇」重複**：這一輪不寫論文，交給下一個 Story（寫入時）。
- **`journal_issn_ls` 由呼叫端給**：傳錯（例如沒正規化）期刊會一律留空、不會報錯；下一個 Story 從 `ScopeSettings` 取。
- **Crossref 回應裡有一直在變的時間戳（例如 `indexed`）**：同一個 DOI 每查一次內容幾乎都不同，「同內容只存一次」對 Crossref 很少生效；量很小，不處理。
- **OpenAlex 回的 DOI 網址如果沒編碼 `#`、`?`、`%`**（官方原始碼看起來是直接把 `https://doi.org/` 接上小寫 DOI），`normalize_doi` 會把 `#`、`?` 後面當錨點與查詢字串切掉、把 `%xx` 解碼，比對不上：這類 DOI（例如舊 Wiley SICI 結尾的 `;2-#`）OpenAlex 那邊會當成沒有、改問 Crossref。要修得改 OpenAlex 的 DOI 正規化，會連每週更新存進真資料的 DOI 一起變，這一輪沒有改，等 Kevin 決定。
- **用量標頭不讀**：Crossref 回應裡的 `x-rate-limit-*` 這一輪不看，只靠設定檔的保守速率與 429 重試。
- **這一輪沒有正式的呼叫端**：bootstrap 還沒建立 Crossref adapter，`config/crossref.yaml` 也只有測試會讀；啟動時不驗證這個檔，等寫入的 Story 接上工作時一起加。
- **什麼時候重新考慮**：Crossref 改速率或要求聯絡方式時；要讓 Crossref 的更正寫進既有論文時（加 `crossref_fetched_at` 一欄）；第二個單篇來源出現時（要不要把 `lookup_doi` 升級成 port）。

## 換版注意

- 遷移 0031 只換兩個 CHECK 約束，但**會鎖表並掃全表**：`DROP CONSTRAINT`＋`ADD CONSTRAINT` 拿 `ACCESS EXCLUSIVE` 鎖（連讀都擋），`ADD CONSTRAINT` 會把 `raw_fetch`、`api_call` 的每一列掃一次驗證，驗完才放鎖；換版時讀寫這兩張表的請求（每週更新、向量化記 `api_call`）會等到驗證結束。`api_call` 每次 API 嘗試都記一列、會一直長大，列數越多鎖越久（這一輪沒有量主機上的列數；換版前可以先數一下，太多就改成 `NOT VALID`＋`VALIDATE CONSTRAINT`）。遷移整個在一個交易裡，做到一半失敗（例如等鎖等到 `lock_timeout`）會整個退回、重跑就好（有測試）。
- 可以降版到 0030，但只要已經有 `crossref` 的列就會失敗（不刪資料），要先由管理者決定怎麼處理那些列。
- 主機不用新設定：`config/crossref.yaml` 跟著映像走，不用金鑰、`.env.example` 不用新的值。
- 第一次真的用 Crossref 查時，確認一個已知存在的 DOI 回 200（`%2F` 編碼被接受）。

## 名詞

- **Crossref**：登記 DOI 的機構之一（替期刊論文發 DOI），也提供免費查書目的 API；這裡只拿書目，不拿摘要。
- **公開用量（public pool）**：不留聯絡方式時 Crossref 給的速率；留了 email 的叫 polite，速率高一點。
- **percent-encoding（網址編碼）**：把網址裡有特殊意思的字元換成 `%` 加兩位十六進位，例如 `/` 變 `%2F`，讓它只被當成一般文字。
- **轉址（redirect）**：伺服器回 3xx，叫程式改去另一個網址；這裡一律不跟。
