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
   - 只用 `GET {base_url}/works/{DOI}`，DOI 整段 percent-encoding（`quote(doi, safe="")`，`/` 也編成 `%2F`），所以 DOI 裡的 `/..`、`?`、`#` 都不會變成別的路徑、查詢字串或錨點。不帶查詢參數、不帶 `mailto`、不帶任何人的 email 或專案名稱；User-Agent 是設定檔的 `doi-lookup/1.0`（設定檔驗證不收 `@`、`mailto`）。
   - 速率：每秒 1 個（設定檔驗證不收超過 5，官方公開用量的上限）；adapter 是同步的，同一個物件一次只送一個。
   - 不跟著轉址（`follow_redirects=False`）：任何 3xx 都當查詢失敗、不重試，比「只擋別的網域」更嚴。
   - 429、5xx、連線錯誤與逾時照 OpenAlex 的寫法重試（stamina 指數退避，照 `Retry-After` 等，超過 `retry_after_max_seconds` 就停、不提早重送）；404＝沒有；其他狀態碼不重試、算失敗。
   - 回 200 也要驗：本文邊讀邊數、超過 `max_response_bytes`（2 MiB）就停（`Content-Length` 已經超過的連讀都不讀）；UTF-8 的 JSON 物件、`status` 是 `ok`、`message-type` 是 `work`、`message` 是物件、`message.DOI` 正規化後和問的一樣。任何一項不符合都是查詢失敗（`PaperSourceError`，不重試）。
   - 找到時整份回應原樣當原始紀錄，外部鍵是正規化後的 DOI（`normalize_doi` 已經限定最長 500 字元、全部可印出、不含空白，`raw_fetch.external_key` 只要求非空）。每次嘗試記一筆 `ApiCall`（`operation` 是 `get_work`、`cost_usd` 是 0、沒有額度欄位）。錯誤訊息只有固定原因，不含網址與 DOI。
3. **只拿書目**（`radar/domain/parsers/crossref.py` 的 `parse_crossref_work`）：DOI、標題、作者、期刊、出版年、卷、期、頁、類型。摘要、全文與其他連結、授權、出版社、引用清單、被引用次數一概不讀；`ParsedPaper` 在 `source` 是 `crossref` 時直接擋下這些欄位（一定要有 DOI、不能有 OpenAlex ID）。架構測試 `tests/arch/test_crossref_requests.py` 守著 adapter 與解析函式的程式裡不出現 `abstract`、`link`、`mailto`、`@`（docstring 除外）；全文下載的禁用字清單不動。
   - 標題：`title` 陣列裡第一個清成純文字後不是空的。清法沿用既有的 `strip_invisible`（HTML 實體解碼、拿掉看不見的格式字元）與 `normalize_text`（NFC、空白縮成一個），中間拿掉標籤樣的寫法（`<` 後面接英文字母或 `/`，所以 `x < y` 不算）、控制字元換成空白。都清完是空的回 None，服務函式當作「沒有」。
   - 期刊：`ISSN` 與 `issn-type[].value` 依序正規化，第一個在追蹤期刊 ISSN-L 清單裡的才填；都對不上就留空，不自己猜 ISSN-L。
   - 其他欄位型別不對、空白或存不進資料庫時當作沒有，不讓一篇論文因為一個書目欄位整篇失敗；整份不是 JSON 物件、沒有 `message`、DOI 看不懂才丟 `ParseError`。
4. **先存再解析（AD-25）**：兩種單篇查詢都先把原始內容 put 進 `raw/<來源>/<sha256>.json.gz`、寫 `raw_fetch`（同一個 sha256 已經有列就不再 put），才解析。`RawSource` 加 `crossref`，`RawRecord` 依來源檢查外部鍵（OpenAlex 是 W 開頭的 ID、Crossref 是正規化後的 DOI）。遷移 0031 只換 `raw_fetch`、`api_call` 的來源 CHECK；降版時有 `crossref` 的列就失敗、不刪資料。`radar reparse` 只讀來源是 `openalex` 的 `raw_fetch`，Crossref 的原始資料不讀、不算數（有測試）。
5. **寫入規則**（`upsert_by_external_id`）：`ParsedPaper.source` 收 `crossref`。Crossref 只新增、不更新——DOI 還沒有主人時新增一篇，`openalex_fetched_at` 留 NULL、不寫摘要；DOI 已經屬於某一篇（不論那篇有沒有 OpenAlex 的資料、Crossref 這份新不新）時什麼都不寫、不鎖、回 `stale`。OpenAlex 之後查得到同一篇時，因為 `openalex_fetched_at` 是 NULL，照原本的第 2 步整篇更新（書目換成 OpenAlex 的、掛上 OpenAlex ID、寫摘要）。新舊比較只在同一個來源內：OpenAlex 跟 `openalex_fetched_at` 比，Crossref 沒有可比的欄位所以不更新。
6. **服務函式**（`services/doi_lookup.lookup_paper_by_doi`，只給系統工作）：依序 OpenAlex → Crossref，回四種結果之一（`domain/doi_lookup.DoiLookupOutcome`）：找到（帶來源與 `ParsedPaper`）、兩邊都沒有、暫時查不了、今天額度用完。
   - 先用短交易讀今天 OpenAlex 的用量，和每週更新同一個算法、同一個上限（`config/openalex.yaml` 的 `quota`），到了就回「額度用完」，兩邊都不問。重試途中 OpenAlex 回報額度到了也是「額度用完」。
   - OpenAlex 其他失敗回「暫時查不了」，**不改問 Crossref**。
   - 解析失敗（OpenAlex 或 Crossref）、解析出來的 DOI 和問的不一樣，回「暫時查不了」；原始資料照樣已經存好。Crossref 的標題清完是空的回「沒有」。
   - 每次 HTTP 嘗試（成功、沒有、失敗）都用自己的短交易寫進 `api_call`；外部查詢與物件儲存的呼叫時都沒有開著的交易（整合測試檢查）。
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
- **節流只在單一行程內有效**（同 ADR-0021）：同時兩個工作在查時總速率會加倍；Crossref 的「同時 1 個」要靠呼叫端（下一個 Story 的工作佇列）保證同時只有一個工作在查。
- **用量標頭不讀**：Crossref 回應裡的 `x-rate-limit-*` 這一輪不看，只靠設定檔的保守速率與 429 重試。
- **這一輪沒有正式的呼叫端**：bootstrap 還沒建立 Crossref adapter，`config/crossref.yaml` 也只有測試會讀；啟動時不驗證這個檔，等寫入的 Story 接上工作時一起加。
- **什麼時候重新考慮**：Crossref 改速率或要求聯絡方式時；要讓 Crossref 的更正寫進既有論文時（加 `crossref_fetched_at` 一欄）；第二個單篇來源出現時（要不要把 `lookup_doi` 升級成 port）。

## 換版注意

- 遷移 0031 只換兩個 CHECK 約束（`DROP CONSTRAINT`＋`ADD CONSTRAINT`，會掃一次既有列驗證）：`raw_fetch` 與 `api_call` 會短暫拿 `ACCESS EXCLUSIVE` 鎖，換版時讀寫這兩張表的請求會等到驗證結束；列數越多驗證越久（這一輪沒有量主機上的列數）。
- 可以降版到 0030，但只要已經有 `crossref` 的列就會失敗（不刪資料），要先由管理者決定怎麼處理那些列。
- 主機不用新設定：`config/crossref.yaml` 跟著映像走，不用金鑰、`.env.example` 不用新的值。
- 第一次真的用 Crossref 查時，確認一個已知存在的 DOI 回 200（`%2F` 編碼被接受）。

## 名詞

- **Crossref**：替期刊發 DOI 的機構之一，也提供免費查書目的 API；這裡只拿書目，不拿摘要。
- **公開用量（public pool）**：不留聯絡方式時 Crossref 給的速率；留了 email 的叫 polite，速率高一點。
- **percent-encoding（網址編碼）**：把網址裡有特殊意思的字元換成 `%` 加兩位十六進位，例如 `/` 變 `%2F`，讓它只被當成一般文字。
- **轉址（redirect）**：伺服器回 3xx，叫程式改去另一個網址；這裡一律不跟。
