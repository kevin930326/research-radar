# ADR-0075：上傳的三張表、狀態函式與資料庫各守哪幾條、放掉保存的 PDF 的流程、物件儲存的前綴

- 狀態：已接受（Kevin 2026-12-09，PR #220 合併；Story 6.1）
- 日期：2026-12-09
- 對應：epics Story 6.1、FR-7、FR-12、FR-49；架構文件 AD-4、AD-14、AD-18、AD-24、AD-26；ADR-0013（「每個檔案的
  狀態」「保存的 PDF」「傳到一半的檔案」「三道防線」「保存的檔案記錄什麼」，以及這一輪補上的「2026-12-09 補：
  狀態轉換表」）、ADR-0002（只給擁有者）、ADR-0004（sweep 的登記）、ADR-0049（`library_item` 的前例）

## 背景

Epic 6 的收檔、辨認、確認、清理（Story 6.2～6.7）都要改 `upload_item` 的狀態、都可能放掉保存的 PDF。ADR-0013 有
13 種狀態的意思與「保存的 PDF」那一節的規則，但轉換散在各節，也沒有說哪幾條由資料庫守、哪幾條只由程式守。
Story 6.1 先把表、狀態函式、「有沒有人要」「算不算配額」兩個查詢與放掉 PDF 的唯一入口做好，後面的 Story 只呼叫。

顧問 2026-12-09 已經定的六件事（照做，這份 ADR 只記怎麼做、為什麼這樣做）：三張表都有 NOT NULL 的 `owner_id`；
`upload_item` 多兩個欄位（暫存檔刪除時間、每次改狀態都更新的 NOT NULL 時間欄）；前綴是環境變數；物件儲存這一輪
只加刪除；這一輪不登記 sweep；`pdf_file` 的取得方式與授權可以空、版本預設不確定、處理方式只有只存不擷取。

## 考慮過的選項

**1. `upload_item.owner_id` 怎麼保證等於那一批的擁有者**

- **A. 複合外鍵**：`upload_batch` 加（`id`, `owner_id`）UNIQUE，`upload_item`（`batch_id`, `owner_id`）外鍵指過去。
- **B. 觸發器**：新增或修改時查批次的擁有者比對。
- **C. 不存 `owner_id`、讀的時候 JOIN 批次**：違反 AD-4「這些表都有 NOT NULL 的 `owner_id`」與 schema 體檢。

**2. 狀態轉換表放在哪裡、資料庫守多少**

- **甲. 轉換表只在 `domain/uploads.py`，資料庫只守「放掉了不能變回來」與值的範圍。**
- **乙. 資料庫用觸發器守整張轉換表。** 等於轉換表寫兩份（Python 一份、PL/pgSQL 一份），TASK 要求定稿只存在一個地方；
  而且之後 Story 補轉換要同時改遷移。
- **丙. 資料庫什麼都不守，全靠狀態函式。** 「有沒有人要」只查一次、不上鎖的前提是「只會從有人要變成沒人要」
  （ADR-0013「保存的 PDF」第 3 點）；這一條要是被一句手寫的 SQL 打破，`release_stored_pdf` 就可能刪掉還有人要的 PDF。

**3. 放掉 PDF 的函式怎麼知道物件的鍵**

- **I. 參數只有物件編號，函式自己查紀錄找擁有者。** 補刪（Story 6.6）會遇到「根本找不到紀錄」的物件（ADR-0013
  「保存的 PDF」第 6 點），這時查不到擁有者、組不出鍵。
- **II. 參數是擁有者＋物件編號（加前綴）。** 呼叫端本來就知道（剛改好的紀錄、或補刪從鍵解析出來的）。

**4. 前綴的格式**

- 空字串或「一段小寫英數與連字號、結尾一個斜線」（例如 `bench/`）；或允許多段（`a/b/`）。

## 決定

**1 選 A，2 選甲，3 選 II，4 只收一段。** 細節：

### 三張表（遷移 0028）

- `upload_batch`：`owner_id`（外鍵到 `member`）、`declared`、`share_out_of_scope`（預設假；CHECK：只有 `declared`
  為假時可以為真）、`created_at`、`results_seen_at`（看過結果的時間）。（`id`, `owner_id`）UNIQUE。
- `upload_item`：`batch_id`＋`owner_id`（複合外鍵 → `upload_batch`）；`status`（預設 `received`）、`prior_status`；
  `sha256`、`size_bytes`、`original_filename`；讀出的 `doi`、`title`、`page_count`；`stored_at`、`released_at`；
  **`tmp_deleted_at`**（暫存檔刪除時間，ADR-0013「三道防線」第 1 道）；**`retention_started_at`**（最後一次變成
  `failed` 或開始等確認取代的時間，驗收條件的「最後一次失敗或開始等確認的時間」，保留 7 天從這裡起算）；
  **`status_changed_at`**（NOT NULL、每次改狀態都更新，6.2 登記 sweep 用）；`created_at`。（`id`, `owner_id`）UNIQUE。
  主鍵預設照全專案用 `uuidv7()`，api 在開始收檔時自己產生 ID 寫進來（ADR-0013「傳到一半的檔案」第 1 點的明列例外）。
- `pdf_file`：`owner_id`、`paper_id`（外鍵到 `paper`）、`object_id`（當初那個上傳項目的 ID；UNIQUE；複合外鍵
  （`object_id`, `owner_id`）→ `upload_item`，所以擁有者一定等於那個項目的擁有者，存放位置 `pdf/<擁有者>/<物件編號>.pdf`
  一定對得上）；`sha256`、`size_bytes`、`original_filename`、`page_count`、`uploaded_at`、`acquisition`（空或
  `open_access`／`subscription`／`other`）、`license`（可空的文字）、`declared_at`、`processing`（只有
  `store_only`）、`version`（`preprint`／`accepted`／`published`／`unknown`，預設 `unknown`）、`created_at`、
  `deleted_at`。對（擁有者, 論文）只算 `deleted_at IS NULL` 的部分唯一索引。
- 每個外鍵都有完整的索引（schema 體檢）：`upload_batch(owner_id, created_at)`、`upload_item(batch_id, owner_id)`、
  `pdf_file(paper_id)`、`pdf_file(object_id, owner_id)`；另有配額用的 `upload_item(owner_id, status)`。
- **權限**：照 `library_item`（遷移 0020）的前例用預設權限，再收回不需要的。三張表的列都不整列刪除（只新增、改狀態、
  記看過的時間、標成已刪除），所以**收回應用程式角色的 DELETE**。UPDATE 要留：改狀態、記時間，而且 PostgreSQL 鎖列
  （`FOR UPDATE`）要 UPDATE 權限。測試：`tests/integration/test_migration_0028.py` 的權限兩條。
- 備份歸類：三張表都是成員資料（`MEMBER_TABLES`）；也都列進 schema 體檢的私人表清單。

### 狀態轉換表只在一個地方

`radar/domain/uploads.py` 的 `TRANSITIONS` 是唯一一份；ADR-0013 的「2026-12-09 補：狀態轉換表」逐列寫依據，
`tests/unit/test_upload_states.py` 把 ADR 那張表照抄一份逐列對照（改表時兩邊一起改）。`plan_transition` 是唯一決定
「這一步可不可以、改完長什麼樣」的函式；寫入在 `repo/uploads.update_upload_item_status`（它自己先呼叫
`plan_transition`，所以程式裡沒有不經檢查的寫法）；交易在 `services/uploads.py`（鎖住那一列重讀、再改）。

### 哪幾條由資料庫擋、哪幾條只由狀態函式擋

| 規則 | 誰擋 | 測試 |
|---|---|---|
| `status`、`prior_status` 只收 13 個值 | 資料庫（CHECK） | `test_migration_0028.py::test_status_checks_hold_without_the_trigger` |
| 新建的列一定是 `received`、沒有上一個狀態、還沒放掉 | 資料庫（觸發器管新增；CHECK `initial_status` 是第二道）；`create_upload_item` 也只寫 `received` | `test_new_item_must_start_received_with_nothing_before`、同上 |
| `prior_status` 不會等於 `status` | 資料庫（CHECK） | `test_status_checks_hold_without_the_trigger` |
| 改狀態時 `prior_status` 一定是改之前的值；狀態沒變時 `prior_status` 不能改 | 資料庫（觸發器）＋狀態函式 | `test_prior_status_must_be_the_status_before`、`test_uploads.py` 的性質測試 |
| `released_at` 填了不能清空或改 | 資料庫（觸發器）＋狀態函式（已放掉的不能再轉換） | `test_released_item_cannot_be_brought_back_or_changed`、`test_upload_states.py` |
| 終點狀態（`matched`、`duplicate`、`declined`、`expired`、`over_quota`）不能再變 | 資料庫（觸發器）＋狀態函式 | 同上兩處、`test_terminal_state_cannot_change` |
| 放掉 ⇔ 終點狀態（進終點那一步同時填 `released_at`） | 資料庫（CHECK `released_iff_terminal`）＋狀態函式 | `test_terminal_item_must_be_released`（五個終點各一）、`test_each_allowed_transition_records_prior_and_release` |
| `failed`、`replace_confirm` 一定有保留期起算時間 | 資料庫（CHECK）＋狀態函式（進這兩個狀態時設成現在） | `test_status_checks_hold_without_the_trigger`、`test_transition_records_prior_status_time_release_and_retention`、`test_replace_confirm_starts_the_retention_clock` |
| `received`、`identifying` 的項目 `stored_at` 有值就不會變成 `expired` | 資料庫（CHECK `expired_unstored`，看同一列的 `prior_status`）＋狀態函式 | `test_stored_item_cannot_expire_from_receiving_or_identifying`、`test_stored_item_does_not_expire_while_receiving_or_identifying` |
| 項目的 `stored_at`、`tmp_deleted_at` 填了不能清空或改 | 資料庫（觸發器） | `test_stored_and_tmp_deleted_times_cannot_be_cleared_or_moved` |
| `pdf_file` 標成已刪除不能還原 | 資料庫（觸發器） | `test_deleted_pdf_file_cannot_be_restored` |
| `upload_item` 的 `id`／`owner_id`／`batch_id`、`pdf_file` 的 `id`／`owner_id`／`object_id`／`paper_id`／`sha256`／`size_bytes` 不能改 | 資料庫（觸發器） | `test_item_owner_cannot_be_changed_to_follow_another_batch`、`test_pdf_file_identity_and_content_cannot_change` |
| 批次建好之後只能記看過結果的時間（`declared`、`share_out_of_scope`、擁有者不能改） | 資料庫（觸發器） | `test_batch_cannot_change_after_it_is_created` |
| **`pdf_file` 只能交接還沒放掉、勾了聲明、已經保存好的項目**（查不到來源也擋） | 資料庫（`pdf_file` 新增的觸發器，`FOR SHARE` 鎖住來源項目） | `test_released_item_cannot_get_a_pdf_file`、`test_undeclared_item_cannot_get_a_pdf_file`、`test_unstored_item_cannot_get_a_pdf_file`、`test_pdf_file_for_a_missing_item_is_refused`、`test_pdf_file_insert_waits_for_a_concurrent_release_and_is_refused` |
| **勾了聲明的項目要先有還沒刪的 `pdf_file` 指著它，才能變成 `matched`** | 資料庫（項目的觸發器；同一個交易裡先建的 `pdf_file` 看得到） | `test_declared_item_cannot_become_matched_without_a_live_pdf_file`、`test_handover_in_one_transaction_is_accepted`、`test_declared_item_cannot_be_matched_before_its_pdf_file_exists` |
| 擁有者一致（項目＝批次、`pdf_file`＝項目） | 資料庫（複合外鍵） | `test_item_owner_must_be_the_batch_owner`、`test_pdf_file_owner_must_be_the_item_owner` |
| `share_out_of_scope` 只有沒勾聲明時可以為真；SHA-256 格式；大小正數；`pdf_file` 的固定選項 | 資料庫（CHECK） | `test_declared_batch_cannot_share_out_of_scope`、`test_upload_item_value_checks`、`test_pdf_file_checks` |
| 物件編號唯一；（擁有者, 論文）只算還沒刪的唯一 | 資料庫（UNIQUE、部分唯一索引） | `test_object_id_is_unique`、`test_one_live_pdf_per_owner_and_paper` |
| **哪一步可以走**（轉換表本身） | **只由狀態函式** | `test_table_matches_adr_row_by_row`、`test_every_other_transition_is_rejected`、兩個性質測試 |
| **勾了聲明、`stored_at` 是空的不能變成 `matched`、`duplicate`、`replace_confirm`** | **只由狀態函式**（`declared` 在批次那一列，CHECK 只能看同一列） | `test_declared_but_not_stored_cannot_become_matched_duplicate_or_replace_confirm`、`test_declared_item_without_stored_at_cannot_be_matched` |
| **沒勾聲明的不能變成 `duplicate`、`replace_confirm`** | **只由狀態函式**（同上） | `test_undeclared_item_never_compares_with_saved_pdfs`、`test_undeclared_item_never_becomes_duplicate_or_replace_confirm` |
| **兩個交易同時改同一項：後到的照提交後的狀態判斷** | **服務層的列鎖**（`find_upload_item_state(lock=True)` 鎖住重讀，UPDATE 再比一次舊狀態） | `test_concurrent_change_waits_and_decides_on_the_committed_state`、`test_stale_state_changes_nothing` |
| **`status_changed_at` 每次改狀態都更新** | **只由狀態函式**（`update_upload_item_status` 寫 `clock_timestamp()`） | `test_transition_records_prior_status_time_release_and_retention` |

資料庫守的是「放掉了不能變回來」、交接的前提與值的範圍：這幾條一被打破，不上鎖的 `release_stored_pdf` 就可能
刪錯，所以多一道。CHECK 在資料庫裡的名稱照專案的命名規則是 `ck_<表>_` 再接上表裡寫的名字（例如
`ck_upload_item_ck_upload_item_expired_unstored`，和遷移 0022 一樣）。
轉換表交給狀態函式：寫兩份會不一致，而且後面的 Story 補轉換時只改一個地方。

**沒勾聲明的項目怎麼算**：一樣進終點那一步填 `released_at`（`expired`、`declined` 是 ADR-0013 明寫的；`matched` 是這裡
定的：它沒有保存的 PDF 要交給誰，填了表示「這個項目不再要任何物件」，和 CHECK 一致）。它沒有 `pdf/` 的物件，所以
「有沒有人要」對它沒有作用；它的暫存檔由 `tmp_deleted_at` 與 6.3、6.6 管。

### 兩個查詢

- `repo/uploads.find_object_wanted(SystemViewer, 連線, 物件編號)`：項目存在而且 `released_at` 是空的（**不看
  `stored_at`**），或有 `deleted_at` 是空的 `pdf_file` 物件編號是它。只給 `SystemViewer`。
- `repo/uploads.count_upload_quota(viewer, 連線, owner_id=…)`：回（已經算進配額的, 收進來還沒算的），單位位元組。
  已經算的＝還沒刪的 `pdf_file` ＋ `needs_manual`／`mismatch_confirm`／`failed` 的項目；還沒算的＝`received`／
  `identifying`／`needs_confirm`／`lookup_deferred`／`replace_confirm` 的項目。項目與 `pdf_file` 都只算勾了聲明的
  批次（`pdf_file` 看來源項目的批次；觸發器本來就不讓沒勾聲明的建 `pdf_file`，查詢再擋一次）；項目只算還沒放掉的；
  有 `pdf_file` 指著的項目不算（交接的交易裡 `pdf_file` 先建、項目才放掉，一個物件只算一次）。配額的上限、鎖住上傳者、`over_quota` 的判斷是 6.2、6.4 的事。

### 放掉保存的 PDF

`services/uploads.release_stored_pdf(database, object_store, *, prefix, owner_id, object_id)`：

1. 先組出鍵（前綴或 ID 不合規就丟 `ValueError`，什麼都還沒碰）。
2. 開一個交易只做 `find_object_wanted`，交易結束。
3. 有人要：記一筆只有 ID 的日誌，什麼都不做，回 False。
4. 沒人要：交易外呼叫 `object_store.delete(鍵)`（刪不存在的不算錯），回 True。

不上鎖、不在開著的交易裡呼叫物件儲存。查一次就夠，是因為「沒人要」一旦成立就不會再變回「有人要」（Codex 與 agy
審查 PR 220 指出原本少了第三點，補上）：

1. 項目放掉之後不能變回沒放掉（觸發器守 `released_at`），項目的 ID 不重用（主鍵、收回 DELETE）。
2. `pdf_file` 標成已刪除之後不能還原，`object_id` 不能改（觸發器）。
3. **已經放掉的項目不能再建 `pdf_file`**：`pdf_file` 新增的觸發器用 `FOR SHARE` 鎖住來源項目，要求它還沒放掉
   （還要勾了聲明、已經保存好）。正在放掉它的交易還沒提交時，新增要等，提交後看到已經放掉就被擋。

交接（6.4、6.5 會寫）的**順序**由資料庫守（Codex 複查 PR 220 時補上後兩點）：

- 先放掉再建 `pdf_file`：`pdf_file` 的觸發器擋。
- 勾了聲明的項目沒有還沒刪的 `pdf_file` 就要改成 `matched`：項目的觸發器擋。它用 `FOR SHARE` 讀那筆 `pdf_file`，
  同時有交易正在把它標成已刪除時，等那個交易提交、看到已刪除就擋。
- 所以勾了聲明的項目改成 `matched` 時，一定有一筆沒刪的 `pdf_file` 指著它的物件，而且這筆被 `FOR SHARE` 鎖到
  交易提交，別的交易在那之前標不成已刪除；不會出現「項目放掉了、也沒有 `pdf_file`」而讓清理把正在交接的物件判成
  沒人要、刪掉的情況。同一個交易改完狀態又自己把它標成已刪除，資料庫不擋，由呼叫端負責。

資料庫不保證兩步在**同一個交易**提交：呼叫端（6.4、6.5）要把「建 `pdf_file`、改 `matched`」放在同一個交易裡。萬一
分兩個交易、第二步失敗，留下的是「`pdf_file` 已建、項目還沒放掉」，物件兩邊都要，不會被刪；配額也只算一次（有
`pdf_file` 指著的項目不算）。`owner_id` 只用來組鍵：「有沒有人要」
只看物件編號，所以傳錯的擁有者也刪不到別人還要的物件（測試 `test_release_with_a_wrong_owner_cannot_delete_a_wanted_object`）。

架構測試（`tests/arch/test_upload_rules.py`）：`radar/` 裡呼叫 `.delete(` 的只有 `release_stored_pdf`（FastAPI 的
`router.delete` 路由裝飾器除外），而且不在任何 `with` 區塊裡；SDK 的 `delete_object`／`delete_objects` 只在
`radar/adapters/object_store/`；`tmp/`、`pdf/` 的鍵只由 `storage_keys.py` 產生；改 `upload_item` 狀態的 SQL 只在
`update_upload_item_status`，它只有 `services/uploads.py` 呼叫；讀三張表的 SQL 與三個 `Table` 物件只在
`repo/uploads.py`。SQL 的表名寫成 `public.pdf_file` 或加雙引號也抓得到。另有整合測試證明它不等別人的列鎖。

物件儲存的 `delete`：S3 adapter 用一個 `delete_object` 請求，可重試的錯誤照既有的重試；回「找不到」也當成功（S3 與 R2
本來就回成功，有的相容服務回 404）。替身刪不存在的鍵也不丟錯，並記在 `deletes`。

### 前綴

`RADAR_OBJECT_STORE_PREFIX`（`Settings.object_store_prefix`，預設空字串）。`storage_keys.check_object_prefix` 只收空
字串或 `[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?/`，而且不能是已經有的頂層區域（`raw/`、`backup/`、`tmp/`、`pdf/`：
量測環境與正式環境共用 bucket 時，設成這些會讓量測的物件落進正式的區域）；設定讀取與每次產生鍵都檢查。產生鍵的兩個函式
`upload_tmp_key(項目 ID, prefix=…)`、`stored_pdf_key(上傳者 ID, 項目 ID, prefix=…)` 只收 `uuid.UUID`。上限類的設定
（份數、大小、配額、保留期）是 `config/` 的 YAML，這一輪用不到、不加。

## 理由

1. **複合外鍵比觸發器簡單、而且是宣告式的**：PostgreSQL 自己保證，`alembic check` 也比得到；代價只是兩個 UNIQUE
   （小表，可以忽略）。
2. **轉換表一份**：後面六個 Story 都會碰到它；兩份一定會漂。
3. **資料庫只守單向的那幾條**：它們是「不上鎖刪 PDF」安全的前提，寫錯的代價是刪掉成員的 PDF，值得多一道。
4. **放掉時傳擁有者**：補刪會遇到沒有紀錄的物件；而且安全性不靠它（只看物件編號）。

## 取捨

- `upload_item` 的終點狀態在資料庫裡寫了一份（CHECK 與觸發器的清單），和 `domain/uploads.TERMINAL_STATUSES` 要一致；
  `test_upload_states.py` 與 `test_migration_0028.py` 各從一邊測，改的話兩邊一起改（要新的遷移）。
- 收回 DELETE 之後，之後要整列刪（例如成員離開後刪私人資料，AD-26）得另外開權限或用維運身分，那時再決定。
- `release_stored_pdf` 的參數多了 `owner_id` 與 `prefix`（TASK 寫的是 `release_stored_pdf(物件編號)`），理由見選項 3。
- 觸發器擋下時錯誤碼是 `check_violation`、約束名稱是觸發器的名稱；應用程式不靠這個錯誤做事（狀態函式先擋）。
- `status_changed_at` 用 `clock_timestamp()`（拿到列鎖之後的這一刻），同一個交易裡連改兩次也分得出先後。

## 留給後面的 Story

- 項目對到的是哪一篇論文、等確認取代時比的是哪一筆、對不上時讀出的是哪一篇：6.4、6.5 視需要加欄位（ADR-0013
  說候選不存進 `upload_item`、顯示時即時查）。
- `library_item` 記來源的 `upload_item`（AD-4）：6.4 加入文獻庫時加。
- 「從論文頁上傳」這件事記在哪裡（`mismatch_confirm` 要知道是哪一篇）：6.5。
- sweep 的登記與 `STATUS_TABLE_EXCEPTIONS` 那一行：6.2。
- 物件儲存的「複製」與 `tmp/` 的刪除函式：6.2、6.3。
- **交接要在一個交易裡、先建 `pdf_file` 再改 `matched`**（上面「放掉保存的 PDF」；觸發器只守順序，同一個交易由
  呼叫端負責）：6.4、
  6.5。
- **清理工作把 `failed`、`replace_confirm` 標成 `expired` 時，要在鎖住重讀的列上用 `retention_started_at` 判斷有沒有
  到期**（重試之後起算時間會重設；保留天數是設定值，狀態函式不知道）：6.6。狀態函式已經擋住「收檔、辨認中的已保存
  項目被標成過期」。
- 呼叫端傳錯擁有者時 `release_stored_pdf` 刪的是不存在的鍵、回 True（agy 審查提的低）：安全不受影響（只看物件編號），
  漏刪的由 6.6 的補刪找到；6.6 補刪時若需要，再讓它比對紀錄上的擁有者。

## 名詞

- **複合外鍵**：用兩個欄位一起指向另一張表的兩個欄位；這裡用來保證「項目的擁有者」和「批次的擁有者」是同一個人。
- **觸發器**：資料庫在改資料之前自動執行的一小段檢查；這裡用來擋「放掉了又改回來」、擋對已放掉的項目補建
  `pdf_file`。
- **`FOR SHARE` 鎖**：讀一列時順便放一個「別人可以讀、不能改」的鎖；有人正在改那一列時要等它提交，才看得到最新值。
- **部分唯一索引**：只對符合條件的列要求唯一；這裡只算還沒刪的 `pdf_file`。
