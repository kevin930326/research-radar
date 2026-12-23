// 本機看畫面與設計稿比對用的模擬後端（Story 3.5）：送出成員版的建置結果（web/dist，帶和正式環境同一份
// 安全標頭），並模擬登入相關的四個端點（/api/v1/me、/api/v1/auth/fake-login 的 GET 與 POST、
// /api/v1/auth/logout），回應的形狀照 openapi.json。不需要資料庫、不需要 docker。
// Story 3.8 加上論文頁的兩個端點（/api/v1/papers/{id}、/api/v1/display-names）：資料來自
// e2e/fixtures/papers.json（自己編的假論文，和 e2e 共用），每一種狀態是一個論文 ID，啟動時把網址印出來；
// 畫面上沒有切換列。
// Story 3.14 加上找論文的兩個端點（/api/v1/papers 清單、/api/v1/client-config）：資料來自
// e2e/fixtures/paper-list.json（自己編的假清單，和 e2e 共用），依網址參數篩選、用位移當 cursor 分頁。
// Story 3.17 加上我的文獻庫的四個端點（GET /api/v1/library、PUT／DELETE /api/v1/library/{id}、
// POST /api/v1/library/{id}/restore）：每位成員各有自己的文獻庫與封存（依成員 ID 分開；審查 F4）。
// 第一位假成員一開始是清單裡 personal 的那幾列，其他人一開始是空的；依加入時間新到舊。
// 找論文的 in_my_library、範圍「我的文獻庫」、論文頁的 in_my_library 都照目前登入那一位的算。
// 復原照 ADR-0049：已經在文獻庫 → 200、不動封存；不在 → 用最新一筆封存寫回原本的加入時間（回到原本的位置）；
// 沒有封存 → 404（審查 F13）。
// 畫面是真正的建置結果；這支只代替後端，不是給測試用的（Playwright 測試用 e2e/api-mock.ts 的 page.route）。
//
// 用法（在 web/ 底下，先 npm run build:member）：
//   node scripts/mock-api.mjs --port 4180
//   然後打開 http://127.0.0.1:4180/login
//
//   --port          埠，預設 4180
//   --dist          要送出的資料夾，預設 dist
//   --member-name   測試成員的顯示名稱，預設 Test Member A
//   --signed-in     一開始就是登入狀態（設計稿比對時，每次都是新的瀏覽器，沒有 cookie）
//   --papers-file   論文頁的假資料，預設 e2e/fixtures/papers.json（格式同那一份）
//   --list-file     找論文的假清單，預設 e2e/fixtures/paper-list.json（格式同那一份；可以多一個 displayNames，
//                   換掉論文頁假資料裡的顯示名稱）
//   --manual-entry  論文頁假資料多一篇照設計稿 paper-my-pdf.html「手填的書目」的手填書目（ID 結尾 907；Story 6.10，
//                   design-compare 與看畫面用；沒給就沒有這一篇）
//
// Story 3.15 加上計數方塊（/api/v1/cube，資料涵蓋範圍）：資料來自 --cube-file（預設 e2e/fixtures/cube.json；
// 那一份可以多一個 displayNames，換掉顯示名稱，給設計稿比對用 14 本期刊）。
// 資料涵蓋範圍：http://127.0.0.1:4180/__mock/coverage 列出每一種狀態怎麼看（啟動時也印出來）。
// 論文頁：http://127.0.0.1:4180/__mock/papers 列出每一種狀態的網址（啟動時也印出來）。
// 找論文：http://127.0.0.1:4180/__mock/search 列出每一種狀態怎麼看（啟動時也印出來）。
// 我的文獻庫：http://127.0.0.1:4180/__mock/library 列出每一種狀態怎麼看（啟動時也印出來）。
// 系統首頁（Story 4.5）：http://127.0.0.1:4180/__mock/home 列出每一種狀態怎麼看（啟動時也印出來）。清單多認得 has_abstract
// （true 只留有摘要的、false 只留沒有的）；論文列的 summary_research_question 照 --list-file 裡的（沒有就沒有這個欄位）。
//
// 切換情境（例如看登入失敗、登出失敗）：打開或 curl
//   http://127.0.0.1:4180/__mock?login=failed            登入：ok／failed（伺服器錯誤）／denied（不在名單裡）
//   http://127.0.0.1:4180/__mock?logout=failed           登出：ok／failed
//   http://127.0.0.1:4180/__mock?loginDelay=1500         登入要等幾毫秒（看「登入中…」）
//   http://127.0.0.1:4180/__mock?logoutDelay=5000        登出要等幾毫秒（看「登出中…」）
//   http://127.0.0.1:4180/__mock?signedIn=false          登出（或 true：登入）
//   http://127.0.0.1:4180/__mock?expire=1                讓目前的登入過期（下一次換頁回到登入頁）
//   http://127.0.0.1:4180/__mock?namesDelay=600000       顯示名稱要等幾毫秒（系統首頁「還沒有題目？」的骨架，Story 4.5）
//   http://127.0.0.1:4180/__mock?names=failed            論文頁的顯示名稱：ok／failed（伺服器錯誤：分類那一行是
//                                                        「沒有載入成功」＋「重試」）／expired（401：回登入頁）
//   http://127.0.0.1:4180/__mock?list=failed             找論文的清單：ok／failed（伺服器錯誤：「錯誤」狀態）／
//                                                        expired（401：回登入頁）
//   http://127.0.0.1:4180/__mock?listDelay=60000         找論文的清單要等幾毫秒（看載入中的骨架）
//   http://127.0.0.1:4180/__mock?listDelayAfter=1        前幾次清單請求不等，之後的才等 listDelay（先讀到一次資料、
//                                                        再換條件看骨架：資料日期那一行留著）
//   http://127.0.0.1:4180/__mock?list=failed&listFailAfter=1  前幾次清單請求照常回，之後的才失敗（先讀到一次資料、
//                                                        再換條件看錯誤：資料日期那一行留著）
//   http://127.0.0.1:4180/__mock?listTotal=126           清單回報的總篇數改成這個數字（設計稿比對時對齊設計稿的數字；
//                                                        0 是不改）
//   http://127.0.0.1:4180/__mock?search=quota            搜尋（清單帶 q）：ok／quota（503 search_quota_exhausted：今天的額度
//                                                        用完）／unavailable（503 search_embedding_unavailable：向量服務連不上）
//   http://127.0.0.1:4180/__mock?similar=none            找相似論文（清單帶 similar_to，Story 4.3）：ok（照篩選、不含那一篇）／
//                                                        none（0 篇：「沒有夠相似的論文」）。那一篇不在論文頁假資料、也不在假清單 → 404；
//                                                        q 和 similar_to 同時給 → 422
//   http://127.0.0.1:4180/__mock?searchAll=1             搜尋時每一篇都算找到（設計稿比對用：設計稿的查詢字是中文、假清單的
//                                                        標題是英文；0 是照標題篩）
//   http://127.0.0.1:4180/__mock?library=failed          我的文獻庫的清單：ok／failed（「錯誤」）／expired（401）
//   http://127.0.0.1:4180/__mock?libraryDelay=600000     我的文獻庫的清單要等幾毫秒（看載入中的骨架）
//   http://127.0.0.1:4180/__mock?libraryEmpty=1          文獻庫清空（看「空的」；0 是回到一開始的那幾篇）
//   http://127.0.0.1:4180/__mock?cube=failed             計數方塊：ok／failed（伺服器錯誤：「沒有載入成功」）／expired（401）
//   http://127.0.0.1:4180/__mock?cubeDelay=600000        計數方塊要等幾毫秒（看載入中的骨架）
//   http://127.0.0.1:4180/__mock?libraryTotal=128        文獻庫清單回報的總篇數改成這個數字（設計稿比對用；0 是不改）
//   http://127.0.0.1:4180/__mock?libraryChange=failed    加入、移出、復原：ok／failed（伺服器錯誤）／expired（401）
//   http://127.0.0.1:4180/__mock?libraryChangeDelay=5000 加入、移出、復原要等幾毫秒才回（看送出中：按鈕停用）
//   http://127.0.0.1:4180/__mock?libraryAll=1            第一位假成員的文獻庫換成假清單的每一篇（30 篇：有沒有 DOI 的、
//                                                        超過 10 篇、超過一頁；0 是回到一開始的那幾篇；和 libraryEmpty
//                                                        同時給時以 libraryAll 為準）
//   http://127.0.0.1:4180/__mock?select=1,3,6            打開我的文獻庫時自動勾這幾列（從 0 數；設計稿比對看「勾了 3 篇」
//                                                        等狀態，比對工具只能點文字，點不到勾選框；select= 是不勾）
//   http://127.0.0.1:4180/__mock?removeRow=0             打開我的文獻庫時自動按這一列的「移出」（-1 是不按）
//   http://127.0.0.1:4180/__mock?removeRows=0,1,6        同上，一次按好幾列（從 0 數；空字串是不按；Story 6.11 設計稿「移出」那一張：
//                                                        一列移出了、有 PDF 與手填書目的兩列寫著不能移出的原因）
//   http://127.0.0.1:4180/__mock?awaiting=2              我的狀態的等確認篇數改成這個數字（-1 是照假清單算；Story 6.11 我的文獻庫
//                                                        「有 N 篇等你確認」對齊設計稿的數字）
//   --list-file 的每一列可以多三個欄位（Story 6.11）：via（upload／shared_list／manual，沒寫是 manual）、hasMyPdf、manualEntry
//   （true／false）；我的文獻庫照它們回 added_via、has_my_pdf、is_manual_entry，並認得 added_via、has_my_pdf、out_of_scope 三個篩選
//   http://127.0.0.1:4180/__mock?openPicked=1            自動勾完之後再按選取列的「開啟全文」（看批次開啟的結果與說明；
//                                                        比對工具點「開啟全文」會點到每列自己的連結，所以用這個；沒有
//                                                        blockPopups 時不真的開分頁、不連到站外，只當作開了）
//   http://127.0.0.1:4180/__mock?blockPopups=1           讓瀏覽器「擋住新分頁」（window.open 一律回 null）
//   http://127.0.0.1:4180/__mock?libraryHang=1           文獻庫清單的請求在瀏覽器裡一直不回、也不送出（看載入中的骨架；
//                                                        libraryDelay 會讓比對工具等不到「網路安靜」）
//   select、openPicked、removeRow、blockPopups、libraryHang 是在頁面殼裡多載入一支 /__mock/inject.js（只有這支替身會送，正式建置沒有）。
//   http://127.0.0.1:4180/__mock?classificationFix=failed  修正分類的送出：ok／failed（伺服器錯誤：「沒有送出成功」）／
//                                                        expired（401：回登入頁）
//   http://127.0.0.1:4180/__mock?classificationFixDelay=600000  修正分類要等幾毫秒才回（看「送出中…」）
//   http://127.0.0.1:4180/__mock?fixReason=研究的是跨平台的評分  打開修正分類的表單時自動填這段理由（比對工具只能點文字、
//                                                        不能打字；空字串是不填）
//   http://127.0.0.1:4180/__mock?classificationReset=1   每一篇的修正分類回到假資料一開始的樣子
//   fixReason 也是在頁面殼裡多載入 /__mock/inject.js。
// Story 3.11 加上修正分類的兩個端點（GET／POST /api/v1/papers/{id}/classification-fixes）：歷史一開始是論文頁假資料每一篇的
// classificationHistory（沒有就是空的）；送出時檢查兩欄各至少一個、都是顯示名稱裡有的 key、和目前的不同（否則 422），
// 寫一筆在最前面（姓名是登入的那一位），論文頁的分類換成新的（已核對、人數照歷史裡不同的姓名算）。
// 論文頁：http://127.0.0.1:4180/__mock/classification 列出修正分類每一種狀態怎麼看（啟動時也印出來）。
//   http://127.0.0.1:4180/__mock?summaryReport=failed     回報錯誤的送出：ok／failed（伺服器錯誤：「沒有送出成功」）／
//                                                        expired（401：回登入頁）
//   http://127.0.0.1:4180/__mock?summaryReportDelay=600000  回報錯誤要等幾毫秒才回（看「送出中…」）
//   http://127.0.0.1:4180/__mock?reportNote=摘要沒有寫「明顯」  打開回報錯誤的表單時自動填這段說明（比對工具只能點文字、
//                                                        不能打字；空字串是不填；也是在頁面殼裡多載入 /__mock/inject.js）
//   http://127.0.0.1:4180/__mock?summaryReportReset=1    每一篇的回報回到假資料一開始的樣子
// Story 3.12 加上回報錯誤的端點（POST /api/v1/papers/{id}/summary-reports）：中文重點是 ready 才收；欄位是四欄之一、
// 說明去掉前後空白後有字而且最多 100 個 code point（否則 422）；送來的 zh_summary_id 不是現在那一筆 409 summary_changed；收下後那一篇的 reported_fields 多這一欄（照四欄的順序），
// 回中文重點區塊。論文頁：http://127.0.0.1:4180/__mock/summary-report 列出回報錯誤每一種狀態怎麼看（啟動時也印出來）。
// Story 5.4 加上問答：GET /api/v1/me/status、POST /api/v1/qa（SSE，一次整份回）與問答假資料的論文（e2e/fixtures/qa.json）。
//   http://127.0.0.1:4180/__mock?qa=failed               送出一題：ok（照問題挑一種回答）／failed（503）／limit（429：今天用完，之後的
//                                                        「我的狀態」剩 0 題）／broken（串流半路斷掉）
//   http://127.0.0.1:4180/__mock?qaAsk=answer            打開問答頁時自動填這一題並送出（比對工具不能打字）：answer、dropped、notFound、
//                                                        count、research 是假資料的題目，其他的照字面填；空字串是不填
//   http://127.0.0.1:4180/__mock?qaScope=personal        自動填之前先選這個範圍（tracked／lab／personal；空字串是不選）
//   http://127.0.0.1:4180/__mock?qaHang=1                送出後停在「正在整理回答…」（串流在瀏覽器裡一直不結束、也不真的送出）
//   http://127.0.0.1:4180/__mock?qaRetrieval=1           本月額度用完（qa_retrieval_only）
//   http://127.0.0.1:4180/__mock?qaRemaining=97          今天還能問幾題
//   qaAsk、qaScope、qaHang 也是在頁面殼裡多載入 /__mock/inject.js。
// Story 5.5 加上問答紀錄（GET／DELETE /api/v1/qa/history、/api/v1/qa/history/{id}；假資料 e2e/fixtures/qa-history.json），答完一題多一筆：
//   http://127.0.0.1:4180/__mock?qaHistory=many          每位成員的紀錄回到一開始：few（5 筆）／rest（不含最新那一筆，4 筆）／many（47 筆）／none
//   http://127.0.0.1:4180/__mock?qaHistoryFail=1         紀錄清單與單筆讀不到（500）
//   http://127.0.0.1:4180/__mock?qaDeleteFail=1          刪除沒有成功（500）
//   http://127.0.0.1:4180/__mock?qaOpen=1                打開問答頁時自動點第幾筆紀錄（從 0 數；-1 是不點；手機要開 /qa?tab=history）
//   http://127.0.0.1:4180/__mock?qaConfirm=2             自動按第幾筆的「刪除」（停在再確認一次；-1 是不按）
//   http://127.0.0.1:4180/__mock?qaDeleteAll=1           自動按「全部刪除」（停在視窗）
// 問答：http://127.0.0.1:4180/__mock/qa 列出每一種狀態怎麼看（啟動時也印出來）。
// Story 6.8 加上上傳頁（/upload）：上傳項目清單、已用空間、建一批、收一份 PDF、記成看過了、重試、刪除（假資料 e2e/fixtures/uploads.json）。
// 每位成員各自一份清單；收下的 PDF 先是「辨認中」，6 秒後照假資料裡同名的那一份變成結果（沒有同名的是「查不到」）。
//   http://127.0.0.1:4180/__mock?uploads=done            清單換成這一份：empty（沒有）／done（全部完成）／processing（辨認中）／overQuota（辨認完空間不夠）
//                                                        ／many（一次 25 個）／replace（要換 PDF 嗎；已用空間 full 時按「換成新的」回 409 空間不夠）
//                                                        ／expiredKept、expiredGone（等確認要不要換、滿 7 天到期的一列：這一篇還有自己的 PDF／已經沒有）
//   http://127.0.0.1:4180/__mock?uploadStorage=full      已用空間：normal（212 MB／1.5 GB）／full（1.46 GB／1.5 GB）／left12（只剩 12 MB）／
//                                                        nearlyFull（1.41 GB／1.5 GB）／zero（0 MB／1.5 GB）；後兩個是我的文獻庫設計稿的數字（Story 6.11）
//   http://127.0.0.1:4180/__mock?uploadsUnseen=1         我的狀態的「做完還沒看」（導覽列的小圓點）：算在假清單的第一批；記成看過了只扣那一批的，
//                                                         這一次收下的 PDF 那一批做完了也算（還有在辨認的批次不算、記看過了回 409；
//                                                         只能記自己清單上的批次，別人的回 404）
//   http://127.0.0.1:4180/__mock?uploadIdentified=4      收下的前幾份馬上有結果、其餘一直是「辨認中」（-1 是照 6 秒）
//   http://127.0.0.1:4180/__mock?uploadPick=12           打開上傳頁時自動選這幾個假 PDF（比對工具不能選檔；0 是不選）
//   http://127.0.0.1:4180/__mock?uploadPickKb=4096       自動選的每個 PDF 多大（KB；預設 64）
//   http://127.0.0.1:4180/__mock?uploadStart=1           自動選完再按「開始」
//   http://127.0.0.1:4180/__mock?uploadHang=4            第幾份起（從 0 數）一直傳不完，停在 82%、64%、31%、8%、0%…（-1 是不停）
//   http://127.0.0.1:4180/__mock?uploadCut=7             第幾份（從 0 數）網路中斷，同一批同時在傳的停在 0%，按「繼續上傳」（那一批再送）後照常傳；
//                                                         別批的不停、取消的不送（-1 是不斷）
//   http://127.0.0.1:4180/__mock?uploadQuota=0           第幾份（從 0 數）起收檔時回 409 空間不夠（upload_quota_exceeded；-1 是不回）
//   http://127.0.0.1:4180/__mock?uploadDeclare=1         自動選完先勾「這是我自己用學校權限下載的」（再按「開始」）
//   http://127.0.0.1:4180/__mock?uploadFill=平台信任…      第三段的手填書目一出現就把標題填成這段（比對工具不能打字；空字串是不填）
//   http://127.0.0.1:4180/__mock?uploadFillYear=1700     同上，填年份（1800～明年以外的，按「儲存」會回 422「年份請填四位數」）
//   http://127.0.0.1:4180/__mock?uploadFillDoi=abc       同上，填 DOI（不是「10.數字／…」的，按「儲存」會回 422「DOI 格式不對」）
//   uploadPick、uploadStart、uploadHang、uploadCut、uploadFill、uploadFillYear、uploadFillDoi 也是在頁面殼裡多載入 /__mock/inject.js。
// Story 6.9 加上第三段「要你確認的」：是這一篇、不是、存手填書目、換成新的（換成新的照已用空間算放不放得下，放不下回 409）。
// 上傳頁：http://127.0.0.1:4180/__mock/upload 列出每一種狀態怎麼看（啟動時也印出來）。
// Story 6.10 加上論文頁的「我的 PDF」：論文頁多帶 my_pdfs、is_my_manual_entry、manual_entry；刪 PDF（DELETE /api/v1/pdf-files/{id}）、
// 刪手填書目（DELETE /api/v1/manual-entries/{paper_id}）、論文頁上傳（建批帶 target_paper_id，讀那一批 ?batch_id=）、
// 「放在這一篇」（POST /api/v1/upload-items/{id}/place-on-paper）、開啟 PDF（GET /api/v1/pdf-files/{id}/content：標頭照後端的
// pdf_content_headers、內容是這支產生的小 PDF；找不到 303 到 /pdf-not-found、沒登入 303 到 /login?next=…）。
// 論文頁假資料的一篇有 manualEntry（{venue, doi}）時，那一篇就是這位成員自己手填的書目（一定在文獻庫裡）。
//   http://127.0.0.1:4180/__mock?myPdf=has               每一篇（手填的除外）一開始有沒有自己的 PDF：none／has
//   http://127.0.0.1:4180/__mock?myPdfPick=ok            論文頁的表單一出現就自動選一個假檔案：ok（是這一篇）／other（讀出來是另一篇）／
//                                                        notpdf（不是 PDF）／big（超過 50 MB）；空字串是不選
//   http://127.0.0.1:4180/__mock?myPdfResult=fail        按「上傳」之後：ok（成功）／fail（沒有上傳成功）／space（收檔時回 409 空間不夠）
//   http://127.0.0.1:4180/__mock?myPdfHang=40            送 PDF 停在這個百分比（看「上傳中」；-1 是不停）
//   http://127.0.0.1:4180/__mock?myPdfIdentifying=1      讀那一批時一直是辨認中（看「辨認中…」）
//   myPdfPick、myPdfHang 也是在頁面殼裡多載入 /__mock/inject.js。
// epic-6g PR 6 加上（預設都不改變既有的回應，只多欄位）：文獻庫每一列的出處 venue_name（--list-file 的列多寫 venue、手填書目用
// 自己填的出處；有期刊代號的是 null，同後端 ADR-0083）；「是另一篇」時從 PDF 讀出的標題；刪除與移出的失敗。
//   http://127.0.0.1:4180/__mock?myPdfTitle=某個標題      論文頁上傳的 PDF 讀出來的標題（空字串是沒讀出）
//   http://127.0.0.1:4180/__mock?myPdfDelete=failed      刪除 PDF、刪除這筆書目：ok／failed（500）／gone（404，已經不在了；下一次讀就沒有那一份、
//                                                        那筆書目，像別的分頁先刪掉了）
//   http://127.0.0.1:4180/__mock?refuseRemove=hasPdf     按「移出」時後端拒絕（409）：hasPdf（有 PDF）／manualEntry（手填書目）；空字串是不拒絕
//   http://127.0.0.1:4180/__mock?press=.a>>.b            打開頁面後照順序自動按這幾個（CSS 選擇器，`>>` 隔開；等它出現、按得到才按下一個；
//                                                        只在 pressOn 這個路徑，例如 pressOn=/upload；空字串是不按）
//   press 也是在頁面殼裡多載入 /__mock/inject.js。
// 論文頁的我的 PDF：http://127.0.0.1:4180/__mock/my-pdf 列出每一種狀態怎麼看（啟動時也印出來）。
// 參數可以一起給；回傳目前的情境（JSON）。
/* global process, URL, URLSearchParams, setTimeout, Buffer, structuredClone */
import { randomUUID } from "node:crypto";
import { readFileSync, statSync } from "node:fs";
import { createServer } from "node:http";
import { extname, join, normalize, resolve } from "node:path";
import { fileURLToPath } from "node:url";

const WEB_ROOT = fileURLToPath(new URL("../", import.meta.url));
const SECURITY_HEADERS = JSON.parse(
  readFileSync(new URL("../../radar/entrypoints/api/security_headers.json", import.meta.url), "utf-8"),
);
const COOKIE = "mock_session";
const TYPES = {
  ".html": "text/html; charset=utf-8",
  ".js": "text/javascript; charset=utf-8",
  ".css": "text/css; charset=utf-8",
  ".woff": "font/woff",
  ".woff2": "font/woff2",
  ".svg": "image/svg+xml",
  ".png": "image/png",
  ".ico": "image/x-icon",
  ".json": "application/json",
};

function parseArgs(argv) {
  const args = {
    port: 4180,
    dist: "dist",
    memberName: "Test Member A",
    signedIn: false,
    manualEntry: false,
    papersFile: "e2e/fixtures/papers.json",
    listFile: "e2e/fixtures/paper-list.json",
    cubeFile: "e2e/fixtures/cube.json",
    qaFile: "e2e/fixtures/qa.json",
    qaHistoryFile: "e2e/fixtures/qa-history.json",
    uploadsFile: "e2e/fixtures/uploads.json",
  };
  for (let i = 0; i < argv.length; i += 1) {
    const key = argv[i];
    if (key === "--signed-in") {
      args.signedIn = true;
      continue;
    }
    if (key === "--manual-entry") {
      args.manualEntry = true;
      continue;
    }
    const value = argv[i + 1];
    if (key === "--port") args.port = Number(value);
    else if (key === "--dist") args.dist = value;
    else if (key === "--member-name") args.memberName = value;
    else if (key === "--papers-file") args.papersFile = value;
    else if (key === "--list-file") args.listFile = value;
    else if (key === "--cube-file") args.cubeFile = value;
    else if (key === "--qa-file") args.qaFile = value;
    else throw new Error(`unknown option: ${key}`);
    i += 1;
  }
  return args;
}

const args = parseArgs(process.argv.slice(2));
const DIST = resolve(WEB_ROOT, args.dist);
const MEMBERS = [
  { member_id: "00000000-0000-4000-8000-00000000000a", display_name: args.memberName },
  { member_id: "00000000-0000-4000-8000-00000000000b", display_name: "Test Member B" },
];
const PAPERS = JSON.parse(readFileSync(resolve(WEB_ROOT, args.papersFile), "utf-8"));
/** --manual-entry：照設計稿 paper-my-pdf.html「手填的書目」的一篇（中文照百分比編碼寫；作者、標題、出處是設計稿上的假資料）。 */
const DESIGN_MANUAL_ENTRY_ID = "38000000-0000-4000-8000-000000000907";
if (args.manualEntry && PAPERS.papers[DESIGN_MANUAL_ENTRY_ID] === undefined) {
  const notApplicable = { state: "not_applicable", value: null, provenance: null };
  PAPERS.papers[DESIGN_MANUAL_ENTRY_ID] = {
    label: "design-manual",
    note: "design: manual entry (paper-my-pdf.html)",
    page: {
      paper: {
        id: DESIGN_MANUAL_ENTRY_ID,
        title: decodeURIComponent(
          "%E5%B9%B3%E5%8F%B0%E4%BF%A1%E4%BB%BB%E6%A9%9F%E5%88%B6%E5%B0%8D%E6%8C%81%E7%BA%8C%E4%BD%BF%E7%94%A8%E6%84%8F%E5%9C%96%E4%B9%8B%E5%BD%B1%E9%9F%BF%EF%BC%9A%E4%BB%A5%E5%85%B1%E4%BA%AB%E7%B6%93%E6%BF%9F%E7%82%BA%E4%BE%8B",
        ),
        authors: [decodeURIComponent("%E9%99%B3%E5%B0%8F%E5%AE%89")],
        publication_year: 2023,
        journal: null,
        journal_issn_l: null,
        volume: null,
        issue: null,
        first_page: null,
        last_page: null,
        doi: null,
        doi_url: null,
        openalex_id: null,
        openalex_url: null,
        cited_by_count: null,
        in_scope: false,
        origin: "manual",
        is_retracted: false,
      },
      abstract: null,
      zh_summary: notApplicable,
      classification: notApplicable,
      research_model: notApplicable,
      full_text_links: { doi_url: null, open_access_url: null },
      snapshot: { number: 12, as_of: "2026-11-11T17:30:00Z" },
    },
    manualEntry: { venue: decodeURIComponent("%E7%A2%A9%E5%A3%AB%E8%AB%96%E6%96%87"), doi: null },
  };
}
const LIST = JSON.parse(readFileSync(resolve(WEB_ROOT, args.listFile), "utf-8"));
if (LIST.displayNames !== undefined) PAPERS.displayNames = LIST.displayNames;
const CUBE = JSON.parse(readFileSync(resolve(WEB_ROOT, args.cubeFile), "utf-8"));
if (CUBE.displayNames !== undefined) PAPERS.displayNames = CUBE.displayNames;
const QA = JSON.parse(readFileSync(resolve(WEB_ROOT, args.qaFile), "utf-8"));
const QA_HISTORY = JSON.parse(readFileSync(resolve(WEB_ROOT, args.qaHistoryFile), "utf-8"));
const UPLOADS = JSON.parse(readFileSync(resolve(WEB_ROOT, args.uploadsFile), "utf-8"));
/** 每位成員的問答紀錄（member_id → 新到舊）；第一次讀時從假資料來。 */
const qaRecords = new Map();
const QA_HISTORY_PAGE = 20;
const QA_DAILY_LIMIT = 100;
const scenario = {
  login: "ok",
  logout: "ok",
  names: "ok",
  namesDelay: 0,
  list: "ok",
  loginDelay: 0,
  logoutDelay: 0,
  listDelay: 0,
  listDelayAfter: 0,
  listTotal: 0,
  listFailAfter: 0,
  search: "ok",
  similar: "ok",
  searchAll: 0,
  cube: "ok",
  cubeDelay: 0,
  library: "ok",
  libraryDelay: 0,
  libraryTotal: 0,
  libraryChange: "ok",
  libraryChangeDelay: 0,
  select: "",
  removeRow: -1,
  removeRows: "",
  awaiting: -1,
  openPicked: 0,
  blockPopups: 0,
  libraryHang: 0,
  classificationFix: "ok",
  classificationFixDelay: 0,
  fixReason: "",
  summaryReport: "ok",
  summaryReportDelay: 0,
  reportNote: "",
  qa: "ok",
  qaAsk: "",
  qaScope: "",
  qaHang: 0,
  qaRetrieval: 0,
  qaRemaining: 97,
  qaHistory: "few",
  qaHistoryFail: 0,
  qaDeleteFail: 0,
  qaOpen: -1,
  qaConfirm: -1,
  qaDeleteAll: 0,
  uploads: "empty",
  uploadStorage: "normal",
  uploadsUnseen: 0,
  uploadIdentified: -1,
  uploadPick: 0,
  uploadPickKb: 64,
  uploadStart: 0,
  uploadHang: -1,
  uploadCut: -1,
  uploadQuota: -1,
  uploadDeclare: 0,
  uploadFill: "",
  uploadFillYear: "",
  uploadFillDoi: "",
  myPdf: "none",
  myPdfPick: "",
  myPdfResult: "ok",
  myPdfHang: -1,
  myPdfIdentifying: 0,
  myPdfTitle: "",
  myPdfDelete: "ok",
  refuseRemove: "",
  press: "",
  pressOn: "",
  alwaysSignedIn: args.signedIn,
};
/** 每一篇的修正歷史（新的在前）與修正後的分類區塊（論文 ID → 那一篇的）。 */
let fixHistories = new Map();
let fixedBlocks = new Map();
function resetClassificationFixes() {
  fixHistories = new Map(Object.entries(PAPERS.papers).map(([id, entry]) => [id, [...(entry.classificationHistory ?? [])]]));
  fixedBlocks = new Map();
}
resetClassificationFixes();
/** 每一篇收到的回報欄位（論文 ID → 欄位的集合；一開始是假資料的 reported_fields）。 */
const SUMMARY_FIELDS = ["research_question", "method", "theory", "findings"];
let reportedFields = new Map();
function resetSummaryReports() {
  reportedFields = new Map();
}
/** 這一篇現在的中文重點區塊（有人回報過就多那幾欄）。 */
function zhSummaryOf(id) {
  const block = PAPERS.papers[id]?.page.zh_summary;
  const extra = reportedFields.get(id);
  if (block === undefined || extra === undefined || block.state !== "ready") return block;
  const fields = new Set([...(block.value.reported_fields ?? []), ...extra]);
  return { ...block, value: { ...block.value, reported_fields: SUMMARY_FIELDS.filter((field) => fields.has(field)) } };
}
/** 這一篇現在的分類區塊（修正過就是修正後的）。 */
function classificationOf(id) {
  return fixedBlocks.get(id) ?? PAPERS.papers[id]?.page.classification;
}
/** 第一位假成員一開始在文獻庫裡的（清單裡 personal 的那幾列）。 */
const INITIAL_LIBRARY = LIST.rows.filter((entry) => entry.personal).map((entry) => entry.row.id);
const INITIAL_ADDED_AT = Date.parse("2026-11-01T00:00:00.000Z");
/** 一開始就在的那幾篇的加入時間：第 i 篇早 i 小時（新的在前）。 */
function initialRecords(ids) {
  return ids.map((id, index) => ({ id, addedAt: new Date(INITIAL_ADDED_AT - index * 3_600_000).toISOString() }));
}
/** 成員 ID → { items：文獻庫（依加入時間新到舊）, removed：封存（最新的在最後） }。 */
let libraries = new Map();
/** 加入時間用的時鐘（每加入一篇往後 1 秒）。 */
let libraryClock = 0;
/** `contents`：empty（空的）／initial（一開始那幾篇）／all（假清單的每一篇，依清單順序）。 */
function resetLibraries(contents) {
  const ids = contents === "empty" ? [] : contents === "all" ? LIST.rows.map((entry) => entry.row.id) : INITIAL_LIBRARY;
  libraries = new Map([[MEMBERS[0].member_id, { items: initialRecords(ids), removed: [] }]]);
}
resetLibraries("initial");
/** 這位成員的文獻庫（沒有就建一個空的）。 */
function libraryOf(member) {
  if (!libraries.has(member.member_id)) libraries.set(member.member_id, { items: [], removed: [] });
  return libraries.get(member.member_id);
}
/** 這位成員文獻庫裡的論文 ID。 */
function libraryIdsOf(member) {
  return libraryOf(member).items.map((record) => record.id);
}
/** 依加入時間新到舊放進去（復原時回到原本的位置）。 */
function insertRecord(items, record) {
  const index = items.findIndex((entry) => entry.addedAt < record.addedAt);
  return index < 0 ? [...items, record] : [...items.slice(0, index), record, ...items.slice(index)];
}
/** 收過幾次清單請求（listDelayAfter 用）。 */
let listRequests = 0;
/** 有效的 session token → 成員。 */
const sessions = new Map();

const sleep = (ms) => new Promise((done) => setTimeout(done, ms));

function send(res, status, body, headers = {}) {
  res.writeHead(status, { "Cache-Control": "no-store", ...headers });
  res.end(body);
}

function json(res, status, value, headers = {}) {
  send(res, status, JSON.stringify(value), { "Content-Type": "application/json", ...headers });
}

const TITLES = {
  401: "Unauthorized",
  403: "Forbidden",
  400: "Bad Request",
  404: "Not Found",
  409: "Conflict",
  422: "Unprocessable Entity",
  500: "Internal Server Error",
  503: "Service Unavailable",
};

function problem(res, status, code) {
  json(res, status, { type: "about:blank", title: TITLES[status], status, code }, {
    "Content-Type": "application/problem+json",
  });
}

function cookieToken(req) {
  const header = req.headers.cookie ?? "";
  const match = header.split(/;\s*/).find((part) => part.startsWith(`${COOKIE}=`));
  return match === undefined ? null : match.slice(COOKIE.length + 1);
}

// 文獻庫寫入與成員專屬的讀取（論文頁、找論文清單、文獻庫清單）帶的「這個分頁以為的成員」（ADR-0055）：和登入的人不同 409、
// 值不是成員 ID 400，都不讀不寫；沒帶照常。
const EXPECTED_MEMBER_HEADER = "x-radar-expected-member";
const MEMBER_ID_PATTERN = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;

/** 帶的預期成員不對時回錯誤（回 true 表示已經回了）；沒帶或和登入的人相同回 false。登入檢查之後才呼叫。 */
function rejectExpectedMember(req, res, member) {
  const expected = req.headers[EXPECTED_MEMBER_HEADER];
  if (expected === undefined) return false;
  if (typeof expected !== "string" || !MEMBER_ID_PATTERN.test(expected)) {
    problem(res, 400, "expected_member_invalid");
    return true;
  }
  if (expected.toLowerCase() === member.member_id) return false;
  problem(res, 409, "member_changed");
  return true;
}

function currentMember(req) {
  if (scenario.alwaysSignedIn) return MEMBERS[0];
  const token = cookieToken(req);
  return token === null ? null : (sessions.get(token) ?? null);
}

/** 後端的 safe_next_path 的簡化版：只收站內路徑。 */
function safeNext(value) {
  return typeof value === "string" && value.startsWith("/") && !value.startsWith("//") && !value.includes("\\")
    ? value
    : "/";
}

async function readJson(req) {
  let raw = "";
  for await (const chunk of req) raw += chunk;
  try {
    return JSON.parse(raw);
  } catch {
    return {};
  }
}

async function api(req, res, path, query) {
  if (req.method === "GET" && path === "/api/v1/me") {
    const member = currentMember(req);
    return member === null ? problem(res, 401, "not_authenticated") : json(res, 200, member);
  }
  if (req.method === "GET" && path === "/api/v1/auth/fake-login") {
    return json(res, 200, { mode: "pick_member", members: MEMBERS });
  }
  if (req.method === "POST" && path === "/api/v1/auth/fake-login") {
    const body = await readJson(req);
    // 結果在收到請求時就決定；等待中瀏覽器關掉了就什麼都不改（不然會影響下一次比對）。
    const outcome = scenario.login;
    await sleep(scenario.loginDelay);
    if (res.destroyed || req.socket.destroyed) return undefined;
    if (outcome === "failed") return problem(res, 500, "internal_error");
    const member = MEMBERS.find((candidate) => candidate.member_id === body.member_id);
    if (outcome === "denied" || member === undefined) return problem(res, 403, "login_rejected");
    const token = randomUUID();
    sessions.set(token, member);
    return json(res, 200, { next: safeNext(body.next) }, {
      "Set-Cookie": `${COOKIE}=${token}; Path=/; HttpOnly; SameSite=Lax`,
    });
  }
  if (req.method === "GET" && path === "/api/v1/display-names") {
    if (scenario.namesDelay > 0) await sleep(scenario.namesDelay);
    if (currentMember(req) === null || scenario.names === "expired") return problem(res, 401, "not_authenticated");
    if (scenario.names === "failed") return problem(res, 500, "internal_error");
    return json(res, 200, PAPERS.displayNames);
  }
  if (req.method === "GET" && path === "/api/v1/client-config") {
    if (currentMember(req) === null) return problem(res, 401, "not_authenticated");
    return json(res, 200, LIST.clientConfig);
  }
  if (req.method === "GET" && path === "/api/v1/papers") {
    return paperList(req, res, query);
  }
  if (req.method === "GET" && path === "/api/v1/cube") {
    await sleep(scenario.cubeDelay);
    if (currentMember(req) === null || scenario.cube === "expired") return problem(res, 401, "not_authenticated");
    if (scenario.cube === "failed") return problem(res, 500, "internal_error");
    return json(res, 200, { rows: CUBE.rows, params: CUBE.params, snapshot: CUBE.snapshot });
  }
  if (req.method === "GET" && path === "/api/v1/me/status") {
    const member = currentMember(req);
    if (member === null) return problem(res, 401, "not_authenticated");
    if (rejectExpectedMember(req, res, member)) return undefined;
    // 上傳的三個數字（ADR-0013「2026-12-19 補：畫面要讀的端點」）：處理中、等確認照這位成員的清單算，做完還沒看照情境。
    const items = uploadItemsOf(member);
    const count = (statuses) => items.filter((item) => statuses.includes(item.status)).length;
    return json(res, 200, {
      remaining_questions: scenario.qaRemaining,
      daily_question_limit: QA_DAILY_LIMIT,
      qa_retrieval_only: scenario.qaRetrieval > 0,
      processing_uploads: count(["received", "identifying"]),
      unseen_uploads: unseenUploads(items),
      awaiting_confirmation: scenario.awaiting >= 0 ? scenario.awaiting : count(["needs_confirm", "needs_manual", "replace_confirm", "mismatch_confirm"]),
    });
  }
  if (req.method === "POST" && path === "/api/v1/qa") {
    return ask(req, res);
  }
  if ((req.method === "GET" || req.method === "DELETE") && (path === "/api/v1/qa/history" || path.startsWith("/api/v1/qa/history/"))) {
    return qaHistory(req, res, path.slice("/api/v1/qa/history/".length), query);
  }
  const fixMatch = /^\/api\/v1\/papers\/([^/]+)\/classification-fixes$/.exec(path);
  if (fixMatch !== null) {
    return classificationFix(req, res, decodeURIComponent(fixMatch[1]));
  }
  const reportMatch = /^\/api\/v1\/papers\/([^/]+)\/summary-reports$/.exec(path);
  if (reportMatch !== null && req.method === "POST") {
    return summaryReport(req, res, decodeURIComponent(reportMatch[1]));
  }
  if (req.method === "GET" && path.startsWith("/api/v1/papers/")) {
    const member = currentMember(req);
    if (member === null) return problem(res, 401, "not_authenticated");
    if (rejectExpectedMember(req, res, member)) return undefined;
    return paper(res, decodeURIComponent(path.slice("/api/v1/papers/".length)), member);
  }
  if (req.method === "GET" && path === "/api/v1/library") {
    return libraryList(req, res, query);
  }
  const libraryMatch = /^\/api\/v1\/library\/([^/]+)(\/restore)?$/.exec(path);
  if (libraryMatch !== null) {
    return libraryChange(req, res, decodeURIComponent(libraryMatch[1]), libraryMatch[2] !== undefined);
  }
  const content = /^\/api\/v1\/pdf-files\/([^/]+)\/content$/.exec(path);
  if (req.method === "GET" && content !== null) return pdfContent(req, res, decodeURIComponent(content[1]));
  const pdfMatch = /^\/api\/v1\/(pdf-files|manual-entries)\/([^/]+)$/.exec(path);
  if (req.method === "DELETE" && pdfMatch !== null) return myPdfDelete(req, res, pdfMatch[1], decodeURIComponent(pdfMatch[2]));
  if (path === "/api/v1/upload-items" || path.startsWith("/api/v1/upload-items/") || path === "/api/v1/uploads" || path.startsWith("/api/v1/uploads/") || path === "/api/v1/me/storage") {
    return upload(req, res, path, query);
  }
  if (req.method === "POST" && path === "/api/v1/auth/logout") {
    const outcome = scenario.logout;
    await sleep(scenario.logoutDelay);
    if (res.destroyed || req.socket.destroyed) return undefined;
    if (outcome === "failed") return problem(res, 500, "internal_error");
    const token = cookieToken(req);
    if (token !== null) sessions.delete(token);
    scenario.alwaysSignedIn = false;
    return send(res, 204, "", { "Set-Cookie": `${COOKIE}=; Path=/; Max-Age=0; HttpOnly; SameSite=Lax` });
  }
  return problem(res, 404, "not_found");
}

/** 論文頁：ID 對到假資料的一篇、一種錯誤，或「很慢」（等一下再回某一篇）；其他 ID 都是 404（同後端）。 */
async function paper(res, id, member) {
  const error = PAPERS.errors?.[id];
  if (error !== undefined) {
    const codes = { 401: "not_authenticated", 404: "not_found", 500: "internal_error" };
    return problem(res, error.status, codes[error.status]);
  }
  const slow = PAPERS.slow?.[id];
  if (slow !== undefined) {
    await sleep(slow.delayMs);
    if (res.destroyed) return undefined;
    return paper(res, slow.of, member);
  }
  const asked = QA.papers.find((candidate) => candidate.id === id);
  if (asked !== undefined) {
    // 問答假資料的論文：只有書目是它自己的，其他借論文頁假資料的第一篇。
    const base = Object.values(PAPERS.papers)[0].page;
    return json(res, 200, { ...base, paper: { ...base.paper, ...asked, doi_url: `https://doi.org/${asked.doi}` }, in_my_library: false });
  }
  const entry = PAPERS.papers[id];
  if (entry === undefined || deletedManualEntries.has(id)) return problem(res, 404, "not_found");
  myPdfsOf(id);
  const page = { ...entry.page, classification: classificationOf(id), zh_summary: zhSummaryOf(id), in_my_library: libraryIdsOf(member).includes(entry.page.paper.id) };
  return json(res, 200, withMyPdf(page, entry));
}

/** 問答：照問題挑一種回答，整份事件一次回（規則見檔頭）；有出處的回答少一題，其他不扣（同後端）。 */
async function ask(req, res) {
  const member = currentMember(req);
  const body = await readJson(req);
  if (member === null) return problem(res, 401, "not_authenticated");
  if (rejectExpectedMember(req, res, member)) return undefined;
  if (scenario.qa === "failed") return problem(res, 503, "qa_not_configured");
  if (scenario.qa === "limit" || scenario.qaRemaining <= 0) {
    scenario.qaRemaining = 0;
    return problem(res, 429, "qa_daily_limit_reached");
  }
  const picked = Object.values(QA.answers).find((answer) => answer.question === body.question) ?? QA.answers.answer;
  let events = scenario.qaRetrieval > 0 ? QA.answers.retrieval.events : picked.events;
  if (scenario.qa === "broken") events = events.slice(0, 5);
  if (events.some(([name, data]) => name === "done" && data.grounded === true)) scenario.qaRemaining -= 1;
  if (scenario.qaRetrieval === 0 && events.some(([name]) => name === "done")) {
    const records = qaRecordsOf(member);
    records.unshift(qaRecord(records.length === 0 ? 1 : Number(records[0].id.slice(-12)) + 1, body.question, body.scope, new Date().toISOString(), events));
  }
  const text = events
    .map(([name, data]) => `event: ${name}\ndata: ${JSON.stringify(name === "done" ? { remaining_questions: scenario.qaRemaining, ...data } : data)}\n\n`)
    .join("");
  return send(res, 200, text, { "Content-Type": "text/event-stream; charset=utf-8", "Cache-Control": "no-store" });
}

/** 一題的事件收成存下來的那一筆（同 e2e/qa-mock.ts）。 */
function qaRecord(number, question, scope, createdAt, events) {
  const of = (name) => events.find(([event]) => event === name)[1];
  const { no_abstract, ...done } = of("done");
  const segments = events.filter(([name]) => name === "text" || name === "citation").map(([, data]) => data);
  return { id: `5f1e0000-0000-4000-8000-${String(number).padStart(12, "0")}`, question, scope, created_at: createdAt, answer: { ...of("route"), ...done, segments }, no_abstract };
}

/** 這一位的紀錄（第一次讀時放進去，之後的新增與刪除都改它）。 */
function qaRecordsOf(member) {
  if (!qaRecords.has(member.member_id)) {
    const rows = scenario.qaHistory === "rest" ? QA_HISTORY.few.slice(1) : (QA_HISTORY[scenario.qaHistory] ?? []);
    qaRecords.set(member.member_id, rows.map((row, index) => qaRecord(rows.length - index, row.question, row.scope ?? "tracked", row.created_at, QA.answers[row.answer].events)));
  }
  return qaRecords.get(member.member_id);
}

/** 問答紀錄：清單（一頁 20 筆，cursor 是上一頁最後一筆的 ID）、單筆、刪一筆、全部刪除。 */
function qaHistory(req, res, id, query) {
  const member = currentMember(req);
  if (member === null) return problem(res, 401, "not_authenticated");
  if (rejectExpectedMember(req, res, member)) return undefined;
  const deleting = req.method === "DELETE";
  if (deleting ? scenario.qaDeleteFail > 0 : scenario.qaHistoryFail > 0) return problem(res, 500, "internal_error");
  const records = qaRecordsOf(member);
  if (id === "") {
    if (deleting) return json(res, 200, { deleted_count: records.splice(0).length });
    const cursor = query.get("cursor");
    const rest = cursor === null ? records : records.filter((record) => record.id < cursor);
    const items = rest.slice(0, QA_HISTORY_PAGE).map((record) => ({ id: record.id, question: record.question, route: record.answer.route, created_at: record.created_at }));
    return json(res, 200, { items, next_cursor: rest.length > QA_HISTORY_PAGE ? items.at(-1).id : null, total: records.length });
  }
  const at = records.findIndex((record) => record.id === decodeURIComponent(id));
  if (at < 0) return problem(res, 404, "not_found");
  return json(res, 200, deleting ? { deleted_count: records.splice(at, 1).length } : records[at]);
}

/** 一個欄位送來的 key：字串的清單、不重複、都在顯示名稱裡；不合格是 null。 */
function fixKeys(value, entries) {
  if (!Array.isArray(value) || value.length === 0 || value.some((key) => typeof key !== "string")) return null;
  if (new Set(value).size !== value.length || value.some((key) => !(entries ?? []).some((entry) => entry.key === key))) return null;
  return [...value].sort();
}

function sameKeys(a, b) {
  return a !== null && b !== null && a.join("|") === b.join("|");
}

/** 修正分類：GET 讀分類區塊與歷史、POST 送出（規則見檔頭）。是誰送的、結果是什麼在收到時就決定。 */
async function classificationFix(req, res, id) {
  const member = currentMember(req);
  if (req.method === "GET") {
    if (member === null) return problem(res, 401, "not_authenticated");
    if (rejectExpectedMember(req, res, member)) return undefined;
    if (PAPERS.papers[id] === undefined) return problem(res, 404, "not_found");
    return json(res, 200, { classification: classificationOf(id), history: fixHistories.get(id) ?? [] });
  }
  if (req.method !== "POST") return problem(res, 404, "not_found");
  const body = await readJson(req);
  const outcome = scenario.classificationFix;
  await sleep(scenario.classificationFixDelay);
  if (res.destroyed || req.socket.destroyed) return undefined;
  if (member === null || outcome === "expired") return problem(res, 401, "not_authenticated");
  if (rejectExpectedMember(req, res, member)) return undefined;
  if (outcome === "failed") return problem(res, 500, "internal_error");
  const block = classificationOf(id);
  if (block === undefined) return problem(res, 404, "not_found");
  const topic = fixKeys(body.topic, PAPERS.displayNames.topics);
  const method = fixKeys(body.method, PAPERS.displayNames.methods);
  const reason = typeof body.reason === "string" && body.reason.trim() !== "" ? body.reason.trim() : null;
  const current = block.state === "ready" ? block.value : null;
  const unchanged = sameKeys(topic, current?.topic ? [...current.topic.keys].sort() : null) && sameKeys(method, current?.method ? [...current.method.keys].sort() : null);
  if (topic === null || method === null || unchanged || (reason !== null && [...reason].length > 100)) {
    return problem(res, 422, "request_invalid");
  }
  const history = [{ fixed_at: new Date().toISOString(), member_name: member.display_name, topic, method, reason }, ...(fixHistories.get(id) ?? [])];
  fixHistories.set(id, history);
  // 每位成員最新的一次（依姓名；替身沒有成員 ID 可以分）：人數與意見不同照這個算。
  const latest = new Map();
  for (const entry of history) if (!latest.has(entry.member_name)) latest.set(entry.member_name, entry);
  const picks = [...latest.values()];
  const disagree = picks.some((entry) => `${entry.topic}/${entry.method}` !== `${picks[0].topic}/${picks[0].method}`);
  const count = picks.length;
  const field = (keys) => ({ keys, human_verified: true, fix_member_count: count, members_disagree: disagree });
  const updated = {
    state: "ready",
    value: { topic: field(topic), method: field(method), fix_member_count: count },
    provenance: { ...(block.provenance ?? { model: null, generated_at: new Date().toISOString(), input_kind: null }), human_verified: true },
  };
  fixedBlocks.set(id, updated);
  return json(res, 200, { classification: updated, history });
}

/** 回報錯誤：POST 送出（規則見檔頭）。是誰送的、結果是什麼在收到時就決定。 */
async function summaryReport(req, res, id) {
  const member = currentMember(req);
  const body = await readJson(req);
  const outcome = scenario.summaryReport;
  await sleep(scenario.summaryReportDelay);
  if (res.destroyed || req.socket.destroyed) return undefined;
  if (member === null || outcome === "expired") return problem(res, 401, "not_authenticated");
  if (rejectExpectedMember(req, res, member)) return undefined;
  if (outcome === "failed") return problem(res, 500, "internal_error");
  const block = zhSummaryOf(id);
  if (block === undefined) return problem(res, 404, "not_found");
  const note = typeof body.note === "string" ? body.note.trim() : "";
  if (block.state !== "ready" || typeof body.zh_summary_id !== "string" || !SUMMARY_FIELDS.includes(body.field) || note === "" || [...note].length > 100) {
    return problem(res, 422, "request_invalid");
  }
  if (body.zh_summary_id !== block.value.zh_summary_id) return problem(res, 409, "summary_changed");
  reportedFields.set(id, new Set([...(reportedFields.get(id) ?? []), body.field]));
  return json(res, 200, { zh_summary: zhSummaryOf(id) });
}

/** 文獻庫的一筆：先找清單，再找論文頁假資料；都沒有是 undefined（404）。 */
function libraryItem(id, addedAt = new Date(INITIAL_ADDED_AT).toISOString()) {
  let row = LIST.rows.find((entry) => entry.row.id === id)?.row;
  const page = PAPERS.papers[id]?.page;
  if (row === undefined && page !== undefined) {
    const p = page.paper;
    row = {
      id: p.id,
      title: p.title,
      authors: p.authors.slice(0, 3),
      author_count: p.authors.length,
      publication_year: p.publication_year,
      journal: p.journal,
      journal_issn_l: p.journal_issn_l,
      doi: p.doi,
      doi_url: p.doi_url,
      has_abstract: page.abstract !== null,
      in_scope: p.in_scope,
      is_retracted: p.is_retracted,
    };
  }
  if (row === undefined) return undefined;
  // 清單假資料可以多寫怎麼加入的、有沒有自己的 PDF、是不是手填書目（Story 6.11；沒寫照 6.11 之前：manual、沒有、不是）。
  const entry = LIST.rows.find((candidate) => candidate.row.id === id);
  return {
    paper: { ...row, in_my_library: true },
    added_via: entry?.via ?? "manual",
    added_at: addedAt,
    has_my_pdf: entry?.hasMyPdf === true || (PAPERS.papers[id] !== undefined && myPdfsOf(id).length > 0),
    is_manual_entry: entry?.manualEntry === true || PAPERS.papers[id]?.manualEntry !== undefined,
    venue_name: row.journal !== null ? null : (PAPERS.papers[id]?.manualEntry?.venue ?? entry?.venue ?? null),
  };
}

/** 我的文獻庫的清單：一頁 client-config 的 library_page_size 篇，cursor 是位移。 */
async function libraryList(req, res, query) {
  const member = currentMember(req);
  if (member === null) return problem(res, 401, "not_authenticated");
  const outcome = scenario.library;
  await sleep(scenario.libraryDelay);
  if (res.destroyed || req.socket.destroyed) return undefined;
  if (outcome === "expired") return problem(res, 401, "not_authenticated");
  if (rejectExpectedMember(req, res, member)) return undefined;
  if (outcome === "failed") return problem(res, 500, "internal_error");
  const size = LIST.clientConfig.library_page_size;
  const cursor = query.get("cursor");
  const offset = cursor !== null && /^o\d+$/.test(cursor) ? Number(cursor.slice(1)) : 0;
  // 篩選（Story 6.11，同後端：先篩再分頁，total 是符合的篇數）。沒有篩選時照 6.11 之前：整份清單（找不到資料的 ID 也算進
  // total 與分頁，回應和以前一樣）。
  const via = query.get("added_via");
  const filtered = via !== null || query.get("has_my_pdf") === "true" || query.get("out_of_scope") === "true";
  const all = libraryOf(member).items;
  const matches = (record) => {
    const item = libraryItem(record.id, record.addedAt);
    if (item === undefined) return false;
    return (
      (via === null || item.added_via === via) &&
      (query.get("has_my_pdf") !== "true" || item.has_my_pdf) &&
      (query.get("out_of_scope") !== "true" || !item.paper.in_scope)
    );
  };
  const records = filtered ? all.filter(matches) : all;
  const items = records.slice(offset, offset + size).flatMap((record) => libraryItem(record.id, record.addedAt) ?? []);
  return json(res, 200, {
    items,
    next_cursor: offset + size < records.length ? `o${offset + size}` : null,
    total: scenario.libraryTotal > 0 ? scenario.libraryTotal : records.length,
  });
}

/** 加入（PUT）、移出（DELETE）、復原（POST …/restore）。是誰送的、結果是什麼在收到時就決定，等 libraryChangeDelay 之後才寫、才回。 */

async function libraryChange(req, res, id, restore) {
  const member = currentMember(req);
  const expected = req.headers[EXPECTED_MEMBER_HEADER];
  const outcome = scenario.libraryChange;
  await sleep(scenario.libraryChangeDelay);
  if (res.destroyed || req.socket.destroyed) return undefined;
  if (member === null || outcome === "expired") return problem(res, 401, "not_authenticated");
  if (expected !== undefined && (typeof expected !== "string" || !MEMBER_ID_PATTERN.test(expected))) {
    return problem(res, 400, "expected_member_invalid");
  }
  if (expected !== undefined && expected.toLowerCase() !== member.member_id) return problem(res, 409, "member_changed");
  if (outcome === "failed") return problem(res, 500, "internal_error");
  if (libraryItem(id) === undefined) return problem(res, 404, "not_found");
  const library = libraryOf(member);
  const current = library.items.find((record) => record.id === id);
  const respond = (record) => json(res, 200, libraryItem(id, record.addedAt));
  if (req.method === "PUT" && !restore) {
    if (current !== undefined) return respond(current);
    libraryClock += 1;
    const added = { id, addedAt: new Date(Date.parse("2026-11-10T00:00:00.000Z") + libraryClock * 1000).toISOString() };
    library.items = insertRecord(library.items, added);
    return respond(added);
  }
  if (req.method === "DELETE" && !restore) {
    if (current === undefined) return problem(res, 404, "not_found");
    if (scenario.refuseRemove === "hasPdf") return problem(res, 409, "library_item_has_pdf");
    if (scenario.refuseRemove === "manualEntry") return problem(res, 409, "library_item_manual_entry");
    // 有自己的 PDF、或是自己手填的書目：不移出（Story 6.7）。兩種都符合時先回有 PDF（同後端 services/library.py）。
    if (myPdfsOf(id).length > 0) return problem(res, 409, "library_item_has_pdf");
    if (PAPERS.papers[id]?.manualEntry !== undefined) return problem(res, 409, "library_item_manual_entry");
    library.items = library.items.filter((record) => record !== current);
    library.removed = [...library.removed, current];
    // 回移出前的那一筆，只有 in_my_library 是 false（和後端一樣，ADR-0053 更新 2026-11-21）。
    const removed = libraryItem(id, current.addedAt);
    return json(res, 200, { ...removed, paper: { ...removed.paper, in_my_library: false } });
  }
  if (req.method === "POST" && restore) {
    // 已經在文獻庫 → 回現在那一筆、不動封存；不在 → 用最新一筆封存、寫回原本的加入時間。
    if (current !== undefined) return respond(current);
    const latest = library.removed.findLastIndex((record) => record.id === id);
    if (latest < 0) return problem(res, 404, "not_found");
    const record = library.removed[latest];
    library.removed = library.removed.filter((_, index) => index !== latest);
    library.items = insertRecord(library.items, record);
    return respond(record);
  }
  return problem(res, 404, "not_found");
}

/** 追蹤範圍的第一年（同 config/journals.yaml 的 start_year）：更早的年份後端回 422。 */
const START_YEAR = 2016;

/** 搜尋的查詢字最多幾個字（同 config/retrieval.yaml 的 query_max_length）。 */
const QUERY_MAX_LENGTH = 500;

/**
 * 搜尋（q，Story 4.2）的簡化版，和 e2e/api-mock.ts 同一套規則：有控制字元、去掉頭尾空白後是空的或超過 500 字是 null（422）；
 * 收的話回「標題（不分大小寫）要含的詞」（以空白切開）。沒有 q、或 searchAll 時是空陣列（不篩）。
 */
function queryWords(query) {
  const raw = query.get("q");
  if (raw === null) return [];
  const control = [...raw].some((char) => {
    const code = char.codePointAt(0);
    return code <= 0x1f || (code >= 0x7f && code <= 0x9f);
  });
  const text = raw.trim();
  if (control || text === "" || [...text].length > QUERY_MAX_LENGTH) return null;
  return scenario.searchAll > 0 ? [] : text.toLowerCase().split(/\s+/);
}

/**
 * 依網址參數篩選假清單（後端的簡化版，和 e2e/api-mock.ts 的 filterListRows 同一套規則）；年份不合、
 * 不認得的期刊／主題／方法代號（顯示名稱裡沒有）是 null（422）。
 */
function filterRows(query, member) {
  const journals = query.getAll("journal");
  const years = query.getAll("year").map(Number);
  const topics = query.getAll("topic");
  const methods = query.getAll("method");
  const scope = query.get("scope") ?? "tracked";
  // 主題、方法多值預設「或」，*_match=all 時「且」；其他值 422（Story 3.20，同後端）。
  const topicMatch = query.get("topic_match") ?? "any";
  const methodMatch = query.get("method_match") ?? "any";
  if (![topicMatch, methodMatch].every((mode) => mode === "any" || mode === "all")) return null;
  if (years.some((year) => !Number.isInteger(year) || year < START_YEAR)) return null;
  const names = PAPERS.displayNames;
  const known = (entries, keys, extra = []) =>
    keys.every((key) => extra.includes(key) || (entries ?? []).some((entry) => entry.key === key));
  if (!known(names.journals, journals) || !known(names.topics, topics, ["unclassified"]) || !known(names.methods, methods)) {
    return null;
  }
  const words = queryWords(query);
  if (words === null) return null;
  // 找相似論文（Story 4.3）：後端不收 q 和 similar_to 同時給（422）；結果不含那一篇。
  const similarTo = query.get("similar_to");
  if (similarTo !== null && query.has("q")) return null;
  return LIST.rows
    .filter(
      (entry) =>
        words.every((word) => entry.row.title.toLowerCase().includes(word)) &&
        (journals.length === 0 || journals.includes(entry.row.journal ?? "")) &&
        (years.length === 0 || years.includes(entry.row.publication_year ?? 0)) &&
        (topics.length === 0 ||
          topics[topicMatch === "all" ? "every" : "some"]((topic) =>
            topic === "unclassified" ? entry.topics.length === 0 : entry.topics.includes(topic),
          )) &&
        (methods.length === 0 || methods[methodMatch === "all" ? "every" : "some"]((method) => (entry.methods ?? []).includes(method))) &&
        (query.get("this_week") !== "true" || entry.this_week) &&
        // 系統首頁第三步與「有摘要 N 篇」（Story 4.5）：has_abstract=true 只留有摘要的、false 只留沒有的（同後端）。
        (!query.has("has_abstract") || entry.row.has_abstract === (query.get("has_abstract") === "true")) &&
        (scope === "tracked" || (scope === "lab" ? entry.lab : libraryIdsOf(member).includes(entry.row.id))) &&
        entry.row.id !== similarTo,
    )
    // 搜尋（q）與找相似論文時照相關度排：假清單的順序當作相關度的順序（不改）；都沒有照舊依年份新到舊。
    .sort((a, b) => (query.has("q") || similarTo !== null ? 0 : (b.row.publication_year ?? 0) - (a.row.publication_year ?? 0)));
}

/** 找相似論文的那一篇認不認得（論文頁假資料或假清單裡有）；不認得的後端回 404（Story 4.3）。 */
function knownSimilarAnchor(id) {
  return PAPERS.papers[id] !== undefined || LIST.rows.some((entry) => entry.row.id === id);
}

/** 找論文的清單：篩選、分頁（cursor 是位移「o20」）。 */
async function paperList(req, res, query) {
  const member = currentMember(req);
  if (member === null) return problem(res, 401, "not_authenticated");
  listRequests += 1;
  const outcome = listRequests > scenario.listFailAfter ? scenario.list : "ok";
  if (listRequests > scenario.listDelayAfter) await sleep(scenario.listDelay);
  if (res.destroyed || req.socket.destroyed) return undefined;
  if (outcome === "expired") return problem(res, 401, "not_authenticated");
  if (rejectExpectedMember(req, res, member)) return undefined;
  if (outcome === "failed") return problem(res, 500, "internal_error");
  const filtered = filterRows(query, member);
  if (filtered === null) return problem(res, 422, "request_invalid");
  const similarTo = query.get("similar_to");
  if (similarTo !== null && !knownSimilarAnchor(similarTo)) return problem(res, 404, "not_found");
  const rows = similarTo !== null && scenario.similar === "none" ? [] : filtered;
  if (query.has("q") && scenario.search === "quota") return problem(res, 503, "search_quota_exhausted");
  if (query.has("q") && scenario.search === "unavailable") return problem(res, 503, "search_embedding_unavailable");
  const size = LIST.clientConfig.paper_list_page_size;
  const cursor = query.get("cursor");
  const offset = cursor !== null && /^o\d+$/.test(cursor) ? Number(cursor.slice(1)) : 0;
  const total = scenario.listTotal > 0 ? scenario.listTotal : rows.length;
  return json(res, 200, {
    items: rows.slice(offset, offset + size).map((entry) => ({ ...entry.row, in_my_library: libraryIdsOf(member).includes(entry.row.id) })),
    next_cursor: offset + size < rows.length ? `o${offset + size}` : null,
    total,
    snapshot: LIST.snapshot,
  });
}

/** 找論文每一種狀態怎麼看（給人看的清單）。 */
function searchIndex() {
  const base = `http://127.0.0.1:${args.port}`;
  return [
    { label: "start", url: `${base}/search`, note: "還沒有任何條件：本週新增前 3 篇" },
    { label: "linked", url: `${base}/search?this_week=true`, note: "從「看全部 N 篇」帶進來的條件" },
    { label: "filtered", url: `${base}/search?journal=misq,isr,jmis,jais,ejis,isj,jit,jsis,dss,im,io&from=2022&to=2026`, note: "篩選中" },
    { label: "results", url: `${base}/search?topic=e_commerce`, note: "有結果（多於一頁時有「再載入」）" },
    { label: "row-actions", url: `${base}/search?topic=it_project_management`, note: "每列右側三種樣子：加入我的文獻庫、● 已加入＋移出、沒有 DOI（沒有「開啟全文」）" },
    { label: "personal", url: `${base}/search?scope=personal`, note: "範圍「我的文獻庫」：按「移出」那一列留在原地變回「加入」、篇數不變" },
    { label: "sending", url: `${base}/__mock?libraryChangeDelay=5000`, note: "先打開這個，再按加入或移出：送出中（按鈕停用 5 秒）；0 是不等" },
    { label: "change-failed", url: `${base}/__mock?libraryChange=failed`, note: "先打開這個，再按加入或移出：失敗（按鈕回到原樣、不出字）；ok 是回來" },
    { label: "method", url: `${base}/search?method=experiment`, note: "從論文頁的方法標籤帶進來的條件" },
    { label: "zero", url: `${base}/search?journal=misq&from=2016&to=2016`, note: "沒有結果" },
    { label: "loading", url: `${base}/__mock?listDelay=600000`, note: "先打開這個，再開任何找論文的網址：骨架" },
    { label: "error", url: `${base}/__mock?list=failed`, note: "先打開這個，再開任何找論文的網址：錯誤" },
    { label: "query", url: `${base}/search?q=trust`, note: "搜尋：標題含 trust 的論文，依相關度排序（Story 4.2）" },
    { label: "query-none", url: `${base}/search?q=quantum`, note: "搜尋沒有找到：找不到相關的論文" },
    { label: "query-quota", url: `${base}/__mock?search=quota`, note: "先打開這個，再搜尋：額度用完（503，畫面是錯誤）；ok 是回來" },
    { label: "query-down", url: `${base}/__mock?search=unavailable`, note: "先打開這個，再搜尋：向量服務連不上（503，畫面是錯誤）" },
    { label: "query-all", url: `${base}/__mock?searchAll=1`, note: "先打開這個，再搜尋：每一篇都算找到（設計稿比對用）；0 是照標題篩" },
    { label: "similar", url: `${base}/search?similar_to=38000000-0000-4000-8000-000000000001`, note: "找相似論文：相似的條件標籤、不含那一篇、依相關度排序（Story 4.3）" },
    { label: "similar-none", url: `${base}/__mock?similar=none`, note: "先打開這個，再打開上一個網址：沒有夠相似的論文；ok 是回來" },
    { label: "has-abstract", url: `${base}/search?has_abstract=true`, note: "從系統首頁「有摘要 N 篇」帶進來的條件「有摘要」（Story 4.5）" },
    { label: "similar-missing", url: `${base}/search?similar_to=38000000-0000-4000-8000-000000000090`, note: "找相似論文的那一篇看不到或不存在（404）：找不到這一頁" },
  ];
}

/** 系統首頁每一種狀態怎麼看（給人看的清單；Story 4.5）。 */
function homeIndex() {
  const base = `http://127.0.0.1:${args.port}`;
  return [
    { label: "home", url: `${base}/`, note: "系統首頁：文獻庫有論文（「我的文獻庫」排在「還沒有題目？」上面）；點一個領域看第二、三步" },
    { label: "lib-empty", url: `${base}/__mock?libraryEmpty=1`, note: "先打開這個，再開 /：文獻庫是空的（「你的文獻庫還沒有論文。」）；libraryEmpty=0 回到一開始" },
    { label: "loading", url: `${base}/__mock?namesDelay=600000&libraryDelay=600000&cubeDelay=600000`, note: "先打開這個，再開 /：三個區塊的骨架（搜尋框照樣可以用）；各自設 0 回來" },
    { label: "lib-error", url: `${base}/__mock?library=failed`, note: "先打開這個，再開 /：只有「我的文獻庫」沒有載入成功；ok 回來" },
    { label: "data-error", url: `${base}/__mock?cube=failed`, note: "先打開這個，再開 /：只有「資料現況」沒有載入成功；ok 回來" },
    { label: "week-0", url: `${base}/`, note: "本週新增 0 篇：--list-file 裡沒有 this_week 的論文時（例如 D 的 design-data/home.json）就是 0 篇、不是連結" },
  ];
}

/** 資料涵蓋範圍每一種狀態怎麼看（給人看的清單）。 */
function coverageIndex() {
  const base = `http://127.0.0.1:${args.port}`;
  return [
    { label: "ok", url: `${base}/__mock?cube=ok&cubeDelay=0&list=ok&listDelay=0`, note: "先打開這個，再開 /coverage：正常（三個讀數、覆蓋率表、名詞說明）" },
    { label: "page", url: `${base}/coverage`, note: "資料涵蓋範圍" },
    { label: "loading", url: `${base}/__mock?cubeDelay=600000`, note: "先打開這個，再開 /coverage：讀數與表格的骨架" },
    { label: "error", url: `${base}/__mock?cube=failed`, note: "先打開這個，再開 /coverage：沒有載入成功" },
    { label: "expired", url: `${base}/__mock?cube=expired`, note: "先打開這個，再開 /coverage：回登入頁（登入已經過期）" },
  ];
}

/** 我的文獻庫每一種狀態怎麼看（給人看的清單）。 */
function libraryIndex() {
  const base = `http://127.0.0.1:${args.port}`;
  return [
    { label: "list", url: `${base}/library`, note: "可以操作（每列「移出」＋「開啟全文」、勾選、選取列、移出、復原）" },
    { label: "many", url: `${base}/__mock?libraryAll=1`, note: "先打開這個，再開 /library：30 篇（有沒有 DOI 的列、「再載入」）；libraryAll=0 回到一開始" },
    { label: "selected", url: `${base}/__mock?select=0,1`, note: "先打開這個，再開 /library：勾了 2 篇（選取列「已選 2 篇」＋「開啟全文」＋「取消」）" },
    { label: "skipped", url: `${base}/__mock?libraryAll=1&select=7,8,9&openPicked=1`, note: "先打開這個，再開 /library：勾 3 篇、按了「開啟全文」：1 篇沒有全文連結，已跳過（手機寬度是一篇一篇點開的連結）" },
    { label: "over", url: `${base}/__mock?libraryAll=1&select=0,1,2,3,4,5,6,7,8,9,10`, note: "先打開這個，再開 /library：勾了 11 篇（按鈕停用、一次最多開 10 篇）" },
    { label: "blocked", url: `${base}/__mock?select=0,1&blockPopups=1&openPicked=1`, note: "先打開這個，再開 /library：勾 2 篇、按了「開啟全文」：擋住新分頁（桌機）；手機寬度是一篇一篇點開的連結" },
    { label: "remove", url: `${base}/__mock?removeRow=0`, note: "先打開這個，再開 /library：第一列移出了（已移出＋復原）" },
    { label: "empty", url: `${base}/__mock?libraryEmpty=1`, note: "先打開這個，再開 /library：空的；/search?scope=personal 是找論文的「文獻庫是空的」" },
    { label: "loading", url: `${base}/__mock?libraryDelay=600000`, note: "先打開這個，再開 /library：骨架" },
    { label: "error", url: `${base}/__mock?library=failed`, note: "先打開這個，再開 /library：錯誤" },
    { label: "filters", url: `${base}/library?has_my_pdf=true`, note: "篩選寫在網址上（Story 6.11）：added_via=upload|shared_list|manual、has_my_pdf=true、out_of_scope=true；每列怎麼加入的、有沒有 PDF 照 --list-file 的 via、hasMyPdf、manualEntry" },
    { label: "no-match", url: `${base}/library?added_via=manual&has_my_pdf=true`, note: "篩到 0 篇：「沒有符合的論文」＋「清除篩選」（看 --list-file 有沒有這種組合）" },
    { label: "refused", url: `${base}/__mock?removeRows=0,1,6`, note: "先打開這個，再開 /library：自動按這幾列的「移出」（有 PDF、手填書目的寫原因，其他的移出了）；removeRows= 是不按" },
    { label: "empty-await", url: `${base}/__mock?awaiting=2&libraryEmpty=1`, note: "先打開這個，再開 /library：空的，「還沒有論文」上面「有 2 篇等你確認」" },
    { label: "search-refused", url: `${base}/__mock?refuseRemove=hasPdf`, note: "先打開這個，再開 /search：按已加入那一列的「移出」，那一列下面寫原因（manualEntry 是手填書目那一句）" },
    { label: "awaiting", url: `${base}/__mock?awaiting=2`, note: "先打開這個，再開 /library：清單上方「有 2 篇等你確認」；awaiting=-1 照上傳的假清單算" },
    { label: "nearly-full", url: `${base}/__mock?uploadStorage=nearlyFull`, note: "先打開這個，再開 /library：已用 1.41 GB，超過九成（金色＋「快滿了…」）；normal 回來" },
    { label: "change-failed", url: `${base}/__mock?libraryChange=failed`, note: "加入、移出、復原都失敗（回到按之前的樣子）" },
    { label: "sending", url: `${base}/__mock?libraryChangeDelay=5000`, note: "移出、復原要等 5 秒才回（按鈕停用）" },
    { label: "reset", url: `${base}/__mock?library=ok&libraryDelay=0&libraryTotal=0&libraryHang=0&libraryChange=ok&libraryChangeDelay=0&select=&removeRow=-1&removeRows=&awaiting=-1&uploadStorage=normal&openPicked=0&blockPopups=0&libraryEmpty=0&libraryAll=0&refuseRemove=&press=&pressOn=`, note: "我的文獻庫每個情境都回到預設（文獻庫回到一開始那幾篇）" },
  ];
}

// --- 上傳（Story 6.8）-----------------------------------------------------------------------------------
/** 每位成員的上傳項目（member_id → 舊到新）；第一位假成員一開始是情境的那一份。 */
let uploadItems = new Map();
/** 收下的 PDF：項目 ID → 收下的時間與第幾份（決定什麼時候有結果）。 */
let uploadReceived = new Map();
/** 收到第幾份 PDF（從 0 數；uploadQuota 用）。 */
let uploadPuts = 0;
/** 做完還沒看的（批次 ID → 個數；後端照批次記，記成看過了只扣那一批）：假清單的第一批是 uploadsUnseen 個。 */
let uploadUnseen = new Map();
/** 記成看過了的批次（這一次收下的 PDF 那一批做完時不再算）。 */
let uploadSeen = new Set();
function resetUploadUnseen() {
  const first = uploadItems.get(MEMBERS[0].member_id)?.[0]?.batch_id;
  uploadUnseen = first === undefined || scenario.uploadsUnseen <= 0 ? new Map() : new Map([[first, scenario.uploadsUnseen]]);
  uploadSeen = new Set();
}
function resetUploads() {
  uploadItems = new Map([[MEMBERS[0].member_id, structuredClone(UPLOADS.scenarios[scenario.uploads] ?? [])]]);
  uploadReceived = new Map();
  uploadPuts = 0;
  resetUploadUnseen();
}
resetUploads();

/** 批次裡還有在辨認的（後端的 received、identifying）。 */
function busyBatches(items) {
  return new Set(items.filter((item) => item.status === "received" || item.status === "identifying").map((item) => item.batch_id));
}

/** 我的狀態的「做完還沒看」：做完的批次才算（假清單的照 uploadUnseen，這一次收下的照個數），記成看過了的不算。 */
function unseenUploads(items) {
  const busy = busyBatches(items);
  const batches = new Set(items.map((item) => item.batch_id));
  let total = 0;
  for (const batch of batches) {
    if (busy.has(batch) || uploadSeen.has(batch)) continue;
    total += uploadUnseen.get(batch) ?? items.filter((item) => item.batch_id === batch && uploadReceived.has(item.id)).length;
  }
  return total;
}
const UPLOAD_SETTLE_MS = 6000;

/** 已用空間：normal、full，或 left12（只剩 12 MB，論文頁「空間不夠」照設計稿的數字）。 */
function storageNow() {
  if (scenario.uploadStorage === "left12") return { ...UPLOADS.storageFull, used_bytes: UPLOADS.storageFull.limit_bytes - 12 * 1024 * 1024 - 100 };
  // 我的文獻庫設計稿「空的」的數字（已用 0 MB；Story 6.11）。
  if (scenario.uploadStorage === "zero") return { ...UPLOADS.storage, used_bytes: 0 };
  // 我的文獻庫設計稿「空間快滿」的數字（1.41 GB／1.5 GB，超過九成；Story 6.11）。
  if (scenario.uploadStorage === "nearlyFull") return { ...UPLOADS.storageFull, used_bytes: Math.round(1.41 * 1024 * 1024 * 1024) };
  return scenario.uploadStorage === "full" ? UPLOADS.storageFull : UPLOADS.storage;
}

/** 這位成員的清單：收下的 PDF 到時間（或照 uploadIdentified）就換成假資料裡同名那一份的結果。 */
function uploadItemsOf(member) {
  if (!uploadItems.has(member.member_id)) uploadItems.set(member.member_id, []);
  const items = uploadItems.get(member.member_id);
  for (const item of items) {
    const received = uploadReceived.get(item.id);
    if (received === undefined || item.status !== "identifying" || item.target_paper !== null) continue;
    const ready = scenario.uploadIdentified >= 0 ? received.order < scenario.uploadIdentified : Date.now() - received.at >= UPLOAD_SETTLE_MS;
    if (!ready) continue;
    const same = UPLOADS.scenarios.done.find((candidate) => candidate.filename === item.filename);
    Object.assign(item, same === undefined ? { status: "needs_manual", prior_status: "identifying", manual_reason: "not_found" } : { status: same.status, prior_status: "identifying", paper: same.paper, manual_reason: same.manual_reason });
  }
  return items;
}

async function upload(req, res, path, query) {
  const member = currentMember(req);
  if (member === null) return problem(res, 401, "not_authenticated");
  if (rejectExpectedMember(req, res, member)) return undefined;
  const items = uploadItemsOf(member);
  if (req.method === "GET" && path === "/api/v1/upload-items" && query.has("batch_id")) return targetBatch(res, member, items, query.get("batch_id"));
  if (req.method === "GET" && path === "/api/v1/upload-items") return json(res, 200, { items, total: items.length });
  if (req.method === "GET" && path === "/api/v1/me/storage") return json(res, 200, storageNow());
  if (req.method === "POST" && path === "/api/v1/uploads") {
    const body = await readJson(req);
    if (typeof body.declared !== "boolean" || (body.declared && body.share_out_of_scope === true)) return problem(res, 422, "request_invalid");
    // 論文頁上傳（ADR-0013「2026-12-18 補」第 4 點）：要聲明、只放一個 PDF。
    if (body.target_paper_id !== undefined && (body.declared !== true || body.file_count !== 1)) return problem(res, 422, "request_invalid");
    const batch = randomUUID();
    if (body.target_paper_id !== undefined) uploadTargets.set(batch, body.target_paper_id);
    return json(res, 201, { id: batch, declared: body.declared, share_out_of_scope: body.share_out_of_scope === true, created_at: new Date().toISOString() });
  }
  const put = /^\/api\/v1\/uploads\/([^/]+)\/items$/.exec(path);
  if (req.method === "PUT" && put !== null) {
    // 內容讀完就丟（替身不存 PDF）。
    let size = 0;
    for await (const chunk of req) size += chunk.length;
    let filename = "upload.pdf";
    try {
      filename = decodeURIComponent(String(req.headers["x-radar-filename"] ?? filename));
    } catch {
      // 檔名編碼壞掉時用預設的名字。
    }
    const order = uploadPuts;
    uploadPuts += 1;
    if (scenario.uploadQuota >= 0 && order >= scenario.uploadQuota) return problem(res, 409, "upload_quota_exceeded");
    const target = uploadTargets.get(decodeURIComponent(put[1]));
    if (target !== undefined && scenario.myPdfResult === "space") return problem(res, 409, "upload_quota_exceeded");
    const id = randomUUID();
    uploadReceived.set(id, { at: Date.now(), order: uploadReceived.size });
    const targetPaper = target === undefined ? null : paperRef(target);
    if (target !== undefined) uploadReceived.delete(id);
    items.push({ id, batch_id: decodeURIComponent(put[1]), filename, status: "identifying", prior_status: "received", manual_reason: null, declared: true, size_bytes: size, page_count: null, created_at: new Date().toISOString(), paper: null, candidate: null, target_paper: targetPaper, replace: null, pdf_title: null, is_manual_entry: false });
    return json(res, 201, { id, batch_id: decodeURIComponent(put[1]), status: "identifying", size_bytes: size });
  }
  const seen = /^\/api\/v1\/uploads\/([^/]+)\/seen$/.exec(path);
  if (req.method === "POST" && seen !== null) {
    // 還有項目在處理中的批次照後端回 409、不記（ADR-0013；Story 6.4）。
    // 只准記目前這一位自己的批次（清單上有那一批的項目）；別人的、不存在的照後端回同一個 404，不動別人的未讀。
    const batch = decodeURIComponent(seen[1]);
    if (!items.some((item) => item.batch_id === batch)) return problem(res, 404, "not_found");
    if (busyBatches(items).has(batch)) return problem(res, 409, "upload_batch_processing");
    uploadSeen.add(batch);
    uploadUnseen.delete(batch);
    return json(res, 200, {});
  }
  const retry = /^\/api\/v1\/upload-items\/([^/]+)\/retry$/.exec(path);
  if (req.method === "POST" && retry !== null) {
    const item = items.find((candidate) => candidate.id === decodeURIComponent(retry[1]));
    if (item === undefined) return problem(res, 404, "not_found");
    Object.assign(item, { prior_status: item.status, status: "identifying" });
    uploadReceived.set(item.id, { at: Date.now(), order: Number.MAX_SAFE_INTEGER });
    return json(res, 200, {});
  }
  if (req.method === "POST" && path === "/api/v1/upload-items/decline") {
    const ids = (await readJson(req)).item_ids ?? [];
    for (const item of items.filter((candidate) => ids.includes(candidate.id))) Object.assign(item, { prior_status: item.status, status: "declined" });
    return json(res, 200, { items: items.filter((item) => ids.includes(item.id)).map(({ id, status, prior_status }) => ({ id, status, prior_status })) });
  }
  const place = /^\/api\/v1\/upload-items\/([^/]+)\/place-on-paper$/.exec(path);
  if (req.method === "POST" && place !== null) {
    const item = items.find((candidate) => candidate.id === decodeURIComponent(place[1]));
    if (item === undefined) return problem(res, 404, "not_found");
    if (item.status !== "mismatch_confirm") return problem(res, 409, "upload_item_status_changed");
    placePdf(member, item);
    Object.assign(item, { prior_status: item.status, status: "matched", paper: item.target_paper });
    return json(res, 200, { id: item.id, status: item.status, prior_status: item.prior_status });
  }
  // 第三段的決定（Story 6.9）：狀態不對回 409 upload_item_status_changed（另一個分頁先處理掉）。
  const decision = /^\/api\/v1\/upload-items\/([^/]+)\/(confirm-candidate|reject-candidate|manual-entry|confirm-replace)$/.exec(path);
  if (req.method === "POST" && decision !== null) {
    const item = items.find((candidate) => candidate.id === decodeURIComponent(decision[1]));
    if (item === undefined) return problem(res, 404, "not_found");
    const body = decision[2] === "manual-entry" ? await readJson(req) : null;
    const expected = { "confirm-candidate": "needs_confirm", "reject-candidate": "needs_confirm", "manual-entry": "needs_manual", "confirm-replace": "replace_confirm" }[decision[2]];
    if (item.status !== expected) return problem(res, 409, "upload_item_status_changed");
    if (decision[2] === "manual-entry" && (typeof body?.title !== "string" || body.title.trim() === "")) return problem(res, 422, "upload_manual_title_invalid");
    // 年份、DOI（同後端 parse_manual_entry 的順序：先年份；沒給就不看。年份是整數、1800～明年；DOI 只有空白等於沒填，格式是後端規則的簡化版）。
    if (decision[2] === "manual-entry" && body.year != null && (!Number.isInteger(body.year) || body.year < 1800 || body.year > new Date().getFullYear() + 1)) return problem(res, 422, "upload_manual_year_invalid");
    if (decision[2] === "manual-entry" && body.doi != null && String(body.doi).trim() !== "" && !/^(https?:\/\/(dx\.)?doi\.org\/|doi:\s*)?10\.\d{4,9}\/\S+$/i.test(String(body.doi).trim())) return problem(res, 422, "upload_manual_doi_invalid");
    if (decision[2] === "confirm-replace") {
      // 換成新的：新的比原本的多的放不放得下（照這個替身的已用空間）。放不下兩份都不動。
      const storage = storageNow();
      const more = item.replace.incoming.size_bytes - (item.replace.current?.size_bytes ?? 0);
      if (more > storage.limit_bytes - storage.used_bytes) return problem(res, 409, "upload_quota_exceeded");
    }
    const next =
      decision[2] === "confirm-candidate"
        ? { status: "matched", paper: item.candidate, candidate: null }
        : decision[2] === "reject-candidate"
          ? { status: "needs_manual", candidate: null, manual_reason: "not_found" }
          : decision[2] === "manual-entry"
            ? { status: "matched", paper: { id: randomUUID(), title: body.title.trim(), journal: null, journal_issn_l: null, publication_year: body.year ?? null }, is_manual_entry: true }
            : { status: "matched", replace: null };
    Object.assign(item, { prior_status: item.status, ...next });
    return json(res, 200, { id: item.id, status: item.status, prior_status: item.prior_status });
  }
  return problem(res, 404, "not_found");
}

// --- 論文頁的我的 PDF（Story 6.10）----------------------------------------------------------------------
/** 論文頁上傳的批次 → 目標論文 ID。 */
const uploadTargets = new Map();
/** 每一篇自己的 PDF（論文 ID → 清單）；第一次讀時照 myPdf 情境。 */
let myPdfs = new Map();
/** 刪掉了的手填書目（之後論文頁 404，同後端）。 */
const deletedManualEntries = new Set();
const MY_PDF_FILENAME = "Mixed_Signals_JMIS_2025.pdf";
function resetMyPdfs() {
  myPdfs = new Map();
  deletedManualEntries.clear();
}
function myPdfsOf(paperId) {
  if (!myPdfs.has(paperId)) {
    const has = scenario.myPdf === "has" && PAPERS.papers[paperId] !== undefined && PAPERS.papers[paperId].manualEntry === undefined;
    myPdfs.set(paperId, has ? [{ id: `00000000-0000-4000-8000-${paperId.slice(-12)}`, filename: MY_PDF_FILENAME, uploaded_at: "2026-12-01T09:00:00Z" }] : []);
    // 有 PDF 的一定在文獻庫裡（放上 PDF 時就加進去，同後端）；刪掉 PDF 之後還在。
    if (has) addToLibrary(MEMBERS[0], paperId);
  }
  return myPdfs.get(paperId);
}
/** 論文頁的資料加上這位成員自己的三欄。手填的書目一定在自己的文獻庫裡。 */
function withMyPdf(page, entry) {
  if (entry.manualEntry !== undefined) return { ...page, in_my_library: true, is_my_manual_entry: true, manual_entry: entry.manualEntry, my_pdfs: myPdfsOf(page.paper.id) };
  // 有自己的 PDF 的一定在自己的文獻庫裡（放上 PDF 時就加進去，同後端）。
  const pdfs = myPdfsOf(page.paper.id);
  return { ...page, in_my_library: page.in_my_library || pdfs.length > 0, is_my_manual_entry: false, manual_entry: null, my_pdfs: pdfs };
}
function paperRef(paperId) {
  const paper = PAPERS.papers[paperId]?.page.paper;
  return { id: paperId, title: paper?.title ?? "", journal: paper?.journal ?? null, journal_issn_l: paper?.journal_issn_l ?? null, publication_year: paper?.publication_year ?? null };
}
function addToLibrary(member, paperId) {
  const library = libraryOf(member);
  if (library.items.some((record) => record.id === paperId)) return;
  libraryClock += 1;
  library.items = insertRecord(library.items, { id: paperId, addedAt: new Date(Date.parse("2026-11-10T00:00:00.000Z") + libraryClock * 1000).toISOString() });
}
/** 放上目標那一篇：換掉原本的 PDF（一篇一份）、算進這位成員的文獻庫。 */
function placePdf(member, item) {
  const paperId = item.target_paper.id;
  myPdfs.set(paperId, [{ id: randomUUID(), filename: item.filename, uploaded_at: new Date().toISOString() }]);
  addToLibrary(member, paperId);
}
/** 讀論文頁上傳的那一批：辨認中的照 myPdfResult 變成結果（myPdfIdentifying 時一直是辨認中）。 */
function targetBatch(res, member, items, batchId) {
  const mine = items.filter((item) => item.batch_id === batchId);
  for (const item of mine) {
    if (item.status !== "identifying" || item.target_paper === null || scenario.myPdfIdentifying > 0) continue;
    if (scenario.myPdfResult === "fail") Object.assign(item, { prior_status: "identifying", status: "failed" });
    else if (scenario.myPdfPick === "other") Object.assign(item, { prior_status: "identifying", status: "mismatch_confirm", pdf_title: scenario.myPdfTitle === "" ? null : scenario.myPdfTitle });
    else {
      placePdf(member, item);
      Object.assign(item, { prior_status: "identifying", status: "matched", paper: item.target_paper });
    }
  }
  return json(res, 200, { items: mine, total: mine.length });
}
/** 刪 PDF、刪手填書目（Story 6.7）：要登入、預期成員要對；不是自己的回 404。 */
async function myPdfDelete(req, res, kind, id) {
  const member = currentMember(req);
  if (member === null) return problem(res, 401, "not_authenticated");
  if (rejectExpectedMember(req, res, member)) return undefined;
  if (scenario.myPdfDelete === "failed") return problem(res, 500, "internal_error");
  // gone：像別的分頁先刪掉了：照樣拿掉，但回 404。
  const gone = scenario.myPdfDelete === "gone";
  if (kind === "pdf-files") {
    for (const [paperId, list] of myPdfs) {
      const found = list.find((pdf) => pdf.id === id);
      if (found === undefined) continue;
      myPdfs.set(paperId, list.filter((pdf) => pdf !== found));
      if (gone) return problem(res, 404, "not_found");
      return json(res, 200, { id, paper_id: paperId, deleted_at: new Date().toISOString() });
    }
    return problem(res, 404, "not_found");
  }
  if (PAPERS.papers[id]?.manualEntry === undefined || deletedManualEntries.has(id)) return problem(res, 404, "not_found");
  deletedManualEntries.add(id);
  const library = libraryOf(member);
  library.items = library.items.filter((record) => record.id !== id);
  if (gone) return problem(res, 404, "not_found");
  return json(res, 200, { paper_id: id });
}
/** 後端 ascii_filename() 的備用檔名規則（英數字、`.`、`_`、`-` 以外換成 `_`；主檔名沒有英數字時換成 document；審查 C7）。 */
function asciiFilename(filename) {
  const dot = filename.lastIndexOf(".");
  const stem = dot < 0 ? filename : filename.slice(0, dot);
  const extension = dot < 0 ? "" : filename.slice(dot);
  const safe = stem.replace(/[^A-Za-z0-9._-]/g, "_");
  return `${/[A-Za-z0-9]/.test(safe) ? safe : "document"}${extension.replace(/[^A-Za-z0-9._-]/g, "_")}`;
}
/** 後端 quote(filename, safe='') 的百分比編碼（encodeURIComponent 另外補編 !'()*）。 */
function quoteFilename(filename) {
  return encodeURIComponent(filename).replace(/[!'()*]/g, (char) => `%${char.charCodeAt(0).toString(16).toUpperCase()}`);
}
/** 測試用的小 PDF（這支產生，不放進 repo）。 */
const PDF_BYTES = Buffer.from("%PDF-1.4\n1 0 obj<</Type/Catalog/Pages 2 0 R>>endobj\n2 0 obj<</Type/Pages/Kids[3 0 R]/Count 1>>endobj\n3 0 obj<</Type/Page/Parent 2 0 R/MediaBox[0 0 200 200]>>endobj\ntrailer<</Root 1 0 R>>\n%%EOF\n");
/** 開啟 PDF：標頭照後端 radar/entrypoints/api/uploads.py 的 pdf_content_headers()（加上全站安全標頭）。 */
function pdfContent(req, res, id) {
  const member = currentMember(req);
  if (member === null) {
    const next = /^[0-9a-f-]{36}$/i.test(id) ? `?next=${encodeURIComponent(`/api/v1/pdf-files/${id.toLowerCase()}/content`)}` : "";
    return send(res, 303, "", { Location: `/login${next}`, "Cache-Control": "no-store" });
  }
  // 還沒讀過的那幾篇先照 myPdf 情境補上（直接開網址時論文頁還沒打開過）。
  for (const paperId of Object.keys(PAPERS.papers)) myPdfsOf(paperId);
  const found = [...myPdfs.values()].flat().find((pdf) => pdf.id === id);
  if (found === undefined) return send(res, 303, "", { Location: "/pdf-not-found", "Cache-Control": "no-store" });
  res.writeHead(200, {
    ...SECURITY_HEADERS,
    "Content-Type": "application/pdf",
    "Content-Disposition": `inline; filename="${asciiFilename(found.filename)}"; filename*=UTF-8''${quoteFilename(found.filename)}`,
    "X-Content-Type-Options": "nosniff",
    "Cache-Control": "private, no-store",
    "Content-Length": String(PDF_BYTES.length),
  });
  return res.end(PDF_BYTES);
}

/** 論文頁我的 PDF 每一種狀態怎麼看：先打開 url，再開那一篇（手機一樣）。 */
function myPdfIndex() {
  const base = `http://127.0.0.1:${args.port}`;
  const reset = "myPdf=none&myPdfPick=&myPdfResult=ok&myPdfHang=-1&myPdfIdentifying=0&uploadStorage=normal&myPdfTitle=&myPdfDelete=ok&refuseRemove=&press=&pressOn=";
  const rows = [
    ["none", "", "還沒上傳（按「換成我自己下載的版本」出現表單）"],
    ["has", "myPdf=has", "已上傳（按「刪除 PDF」再確認；按「移出」寫原因）"],
    ["picked", "myPdfPick=ok", "選到的 PDF 是這一篇：按「換成我自己下載的版本」就自動選好（再勾聲明、按「上傳」是成功）"],
    ["other", "myPdfPick=other", "選到的 PDF 是另一篇：勾聲明、按「上傳」"],
    ["othertitle", "myPdfPick=other&myPdfTitle=Unveiling+Knowledge+Hiding+in+Interorganizational+Projects", "是另一篇、PDF 讀出了標題：勾聲明、按「上傳」，兩句中間是標題"],
    ["delfail", "myPdf=has&myPdfDelete=failed", "刪除 PDF、刪除這筆書目沒有成功：按「確定刪除」，下面「沒有刪除成功，再試一次」"],
    ["delgone", "myPdf=has&myPdfDelete=gone", "刪除時已經不見了（像別的分頁先刪了）：按「確定刪除」，PDF 變成還沒上傳的樣子、不寫「已刪除 PDF」；手填書目回到我的文獻庫"],
    ["notpdf", "myPdfPick=notpdf", "選到的不是 PDF"],
    ["big", "myPdfPick=big", "選到的超過 50 MB"],
    ["uploading", "myPdfPick=ok&myPdfHang=40", "上傳中：勾聲明、按「上傳」，停在 40%"],
    ["identifying", "myPdfPick=ok&myPdfIdentifying=1", "辨認中：勾聲明、按「上傳」"],
    ["fail", "myPdfPick=ok&myPdfResult=fail", "沒有上傳成功：勾聲明、按「上傳」"],
    ["space", "myPdfPick=ok&myPdfResult=space&uploadStorage=left12", "空間不夠：勾聲明、按「上傳」"],
    ["reset", "", "我的 PDF 每個情境都回到預設"],
  ];
  const manual = Object.entries(PAPERS.papers).filter(([, entry]) => entry.manualEntry !== undefined).map(([id]) => `${base}/papers/${id}`);
  return [
    ...rows.map(([label, extra, note]) => ({ label, url: `${base}/__mock?${extra === "" ? reset : `${dropKeys(reset, extra)}&${extra}`}`, note })),
    ...manual.map((url) => ({ label: "manual", url, note: "手填的書目（按「刪除這筆書目」再確認，刪完回到我的文獻庫）" })),
  ];
}

/** 上傳頁每一種狀態怎麼看（給人看的清單）：先打開 url，再開 /upload（手機一樣）。 */
function uploadIndex() {
  const base = `http://127.0.0.1:${args.port}`;
  const reset = "uploads=empty&uploadStorage=normal&uploadsUnseen=0&uploadIdentified=-1&uploadPick=0&uploadPickKb=64&uploadStart=0&uploadHang=-1&uploadCut=-1&uploadQuota=-1&uploadDeclare=0&uploadFill=&uploadFillYear=&uploadFillDoi=&press=&pressOn=";
  const rows = [
    ["empty", "", "可以操作（只有第一段）"],
    ["chosen", "uploadPick=12", "選好 PDF：已選 12 個（勾了聲明：再點「這是我自己用學校權限下載的」）"],
    ["toomany", "uploadPick=132", "超過 100 個"],
    ["nospace", "uploadStorage=full&uploadPick=12&uploadPickKb=4096&uploadDeclare=1&uploadStart=1&uploadQuota=0", "空間不夠：勾了聲明、按了「開始」，伺服器收檔時回 409（前端不先擋）"],
    ["uploading", "uploadPick=12&uploadStart=1&uploadIdentified=0&uploadHang=4", "上傳中 4／12"],
    ["processing", "uploads=processing", "處理中 5／12"],
    ["cut", "uploadPick=12&uploadStart=1&uploadIdentified=4&uploadCut=7", "網路中斷（按「繼續上傳」會把停住的再傳一次）"],
    ["done", "uploads=done", "全部完成"],
    ["overquota", "uploads=overQuota&uploadStorage=full", "辨認完空間不夠"],
    ["formerror", "uploads=done", "沒填標題：在第三段的手填書目按「儲存」"],
    ["badyear", "uploads=done&uploadFill=平台信任機制對持續使用意圖之影響：以共享經濟為例&uploadFillYear=1700", "年份不能用：在第三段的手填書目按「儲存」，年份欄下面「年份請填四位數」"],
    ["baddoi", "uploads=done&uploadFill=平台信任機制對持續使用意圖之影響：以共享經濟為例&uploadFillDoi=abc", "DOI 不能用：按「儲存」，DOI 欄下面「DOI 格式不對」"],
    ["resolved", "uploads=done&uploadFill=平台信任機制對持續使用意圖之影響：以共享經濟為例", "確認完：按「是這一篇」，再按手填書目的「儲存」（標題自動填好）"],
    ["skipped", "uploads=done", "不加入：按手填書目的「不加入」（再按「復原」回來）"],
    ["many", "uploads=many", "一次 25 個：第三段 6 張、「全部儲存（4 篇）」"],
    ["replace", "uploads=replace", "要換 PDF 嗎（按「換成新的」會換掉；按「不換」直接送）"],
    ["replacenospace", "uploads=replace&uploadStorage=full", "換的時候空間不夠：按「換成新的」"],
    ["expiredkept", "uploads=expiredKept", "等確認要不要換、滿 7 天到期，這一篇還有自己的 PDF：「沒有換，原本的 PDF 還在」"],
    ["expiredgone", "uploads=expiredGone", "同上，這一篇已經沒有自己的 PDF：「沒有換」"],
    ["dot", "uploads=done&uploadsUnseen=1", "導覽列的小圓點：開 /notice 或首頁；進到上傳頁後消失"],
    ["real", "uploadIdentified=-1", "自己選 PDF 上傳：6 秒後照檔名變成結果（沒有同名的是查不到）"],
    ["reset", "", "上傳每個情境都回到預設"],
  ];
  return rows.map(([label, extra, note]) => ({ label, url: `${base}/__mock?${extra === "" ? reset : `${dropKeys(reset, extra)}&${extra}`}`, note }));
}

/** 頁面殼多載入的一支（select、openPicked、removeRow、blockPopups、fixReason、reportNote）：修正分類的表單自動填理由、回報錯誤的表單自動填說明、自動勾幾列（再按「開啟全文」）、按一列的「移出」、讓 window.open 回 null。只有這支替身會送。 */
function injectScript() {
  const picks = String(scenario.select)
    .split(",")
    .map(Number)
    .filter((index) => Number.isInteger(index) && index >= 0);
  return `(() => {
  if (${Number(scenario.blockPopups) > 0}) window.open = () => null;
  // openPicked 而沒有擋住新分頁時：假裝開了分頁、不真的連到站外（看「已開啟 N 篇」）。
  else if (${Number(scenario.openPicked) > 0}) window.open = () => ({ opener: null, location: { replace() {} } });
  if (${Number(scenario.libraryHang) > 0}) {
    // 文獻庫清單的請求一直不回（也不真的送出：網路是安靜的，比對工具才等得到「網路安靜」）。
    const send = window.fetch.bind(window);
    window.fetch = (input, init) =>
      String(input instanceof Request ? input.url : input).includes("/api/v1/library") ? new Promise(() => {}) : send(input, init);
  }
  // 修正分類／回報錯誤的表單一打開就填好理由／說明（照 React 的寫法：用原生的 setter 再送 input 事件）。
  const autofill = (selector, text) => {
    if (text === "") return;
    const filled = new WeakSet();
    new MutationObserver(() => {
      const input = document.querySelector(selector);
      if (input === null || filled.has(input)) return;
      filled.add(input);
      Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value").set.call(input, text);
      input.dispatchEvent(new Event("input", { bubbles: true }));
    }).observe(document.documentElement, { childList: true, subtree: true });
  };
  autofill("[data-fix-form] input[type=text]", ${JSON.stringify(String(scenario.fixReason))});
  autofill("[data-report-form] input[type=text]", ${JSON.stringify(String(scenario.reportNote))});
  autofill("[data-confirm-field=title]", ${JSON.stringify(String(scenario.uploadFill))});
  autofill("[data-confirm-field=year]", ${JSON.stringify(String(scenario.uploadFillYear))});
  autofill("[data-confirm-field=doi]", ${JSON.stringify(String(scenario.uploadFillDoi))});
  if (${Number(scenario.qaHang) > 0}) {
    const send = window.fetch.bind(window);
    const started = ${JSON.stringify(QA.answers.answer.events.slice(0, 2).map(([name, data]) => `event: ${name}\ndata: ${JSON.stringify(data)}\n\n`).join(""))};
    window.fetch = (input, init) =>
      String(input instanceof Request ? input.url : input).endsWith("/api/v1/qa")
        ? Promise.resolve(new Response(new ReadableStream({ start: (controller) => controller.enqueue(new TextEncoder().encode(started)) }), { headers: { "Content-Type": "text/event-stream" } }))
        : send(input, init);
  }
  const question = ${JSON.stringify(QA.answers[scenario.qaAsk]?.question ?? String(scenario.qaAsk))};
  const askScope = ${JSON.stringify(String(scenario.qaScope))};
  if ((question !== "" || askScope !== "") && location.pathname === "/qa") {
    // 等「我的狀態」讀到了（題數或最上面那條出現）才填、才送出，本月用完時才會走找論文那一條。
    const timer = setInterval(() => {
      const input = document.querySelector("[data-qa-input]");
      if (input === null || input.disabled || document.querySelector("[data-qa-remaining], [data-state=month]") === null) return;
      clearInterval(timer);
      if (askScope !== "") document.querySelector(\`[data-qa-scope="\${askScope}"]\`)?.click();
      if (question === "") return;
      Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, "value").set.call(input, question);
      input.dispatchEvent(new Event("input", { bubbles: true }));
      requestAnimationFrame(() => requestAnimationFrame(() => document.querySelector("[data-qa-send]").click()));
    }, 50);
  }
  const steps = ${JSON.stringify([
    ...(scenario.qaOpen < 0 ? [] : [`[data-qa-record]:nth-child(${scenario.qaOpen + 1}) [data-qa-record-open]`]),
    ...(scenario.qaConfirm < 0 ? [] : [`[data-qa-record]:nth-child(${scenario.qaConfirm + 1}) [data-qa-record-delete]`]),
    ...(scenario.qaDeleteAll > 0 ? ["[data-qa-delete-all]"] : []),
  ])};
  if (steps.length > 0 && location.pathname === "/qa") {
    // 一步一步按：前一步畫好了、下一個按鈕出現才按。
    const timer = setInterval(() => {
      const target = document.querySelector(steps[0]);
      if (target === null) return;
      steps.shift();
      if (steps.length === 0) clearInterval(timer);
      target.click();
    }, 50);
  }
  const uploadFiles = ${JSON.stringify(UPLOADS.scenarios.done.map((item) => item.filename))};
  const uploadPick = ${Number(scenario.uploadPick)};
  const uploadHang = ${Number(scenario.uploadHang)};
  const uploadCut = ${Number(scenario.uploadCut)};
  if ((uploadHang >= 0 || uploadCut >= 0) && location.pathname === "/upload") {
    // 收一份 PDF 的請求：第 uploadCut 份網路中斷，同一批同時在傳的停住（別批的照常送），按「繼續上傳」（那一批再送一份）時
    // 停住的接著送；停住期間取消的不送。第 uploadHang 份起停在固定的百分比（不真的送出：網路是安靜的）。
    const HANG = [82, 64, 31, 8];
    const open = XMLHttpRequest.prototype.open;
    const sendXhr = XMLHttpRequest.prototype.send;
    const abortXhr = XMLHttpRequest.prototype.abort;
    let sent = 0;
    let cutBatch = null;
    const held = [];
    const release = (batch) => {
      for (const entry of held.filter(([xhr]) => batch === null || xhr.__mockBatch === batch)) {
        held.splice(held.indexOf(entry), 1);
        sendXhr.call(entry[0], entry[1]);
      }
    };
    XMLHttpRequest.prototype.open = function (method, url, ...rest) {
      const put = method === "PUT" ? new RegExp("/uploads/([^/]+)/items$").exec(String(url)) : null;
      this.__mockPut = put !== null;
      this.__mockBatch = put?.[1] ?? null;
      return open.call(this, method, url, ...rest);
    };
    XMLHttpRequest.prototype.abort = function () {
      const index = held.findIndex(([xhr]) => xhr === this);
      if (index < 0) return abortXhr.call(this);
      // 停住的還沒真的送出：拿掉、照瀏覽器中止的樣子通知。
      held.splice(index, 1);
      setTimeout(() => this.onabort?.(), 0);
    };
    XMLHttpRequest.prototype.send = function (body) {
      if (!this.__mockPut) return sendXhr.call(this, body);
      const index = sent;
      sent += 1;
      if (uploadCut >= 0 && index === uploadCut) {
        return void setTimeout(() => {
          cutBatch = this.__mockBatch;
          // 別批的不跟著停。
          for (const entry of held.filter(([xhr]) => xhr.__mockBatch !== cutBatch)) release(entry[0].__mockBatch);
          this.onerror?.();
        }, 0);
      }
      if (uploadCut >= 0 && index > uploadCut && cutBatch === null) return void held.push([this, body]);
      if (cutBatch !== null && this.__mockBatch === cutBatch) release(cutBatch);
      if (uploadHang >= 0 && index >= uploadHang) {
        const percent = HANG[index - uploadHang] ?? 0;
        return void setTimeout(() => this.upload.onprogress?.({ lengthComputable: true, loaded: percent, total: 100 }), 0);
      }
      return sendXhr.call(this, body);
    };
  }
  if (uploadPick > 0 && location.pathname === "/upload") {
    // 等上傳區出來再選檔（照 React 的寫法：換掉 input 的 files 再送 change 事件），要的話再按「開始」。
    const timer = setInterval(() => {
      const input = document.querySelector("[data-upload-form] input[type=file]");
      if (input === null) return;
      clearInterval(timer);
      const files = new DataTransfer();
      for (let index = 0; index < uploadPick; index += 1) {
        const name = uploadFiles[index] ?? \`extra-\${String(index + 1).padStart(3, "0")}.pdf\`;
        files.items.add(new File([new Uint8Array(${Number(scenario.uploadPickKb)} * 1024)], name, { type: "application/pdf" }));
      }
      input.files = files.files;
      input.dispatchEvent(new Event("change", { bubbles: true }));
      const declare = ${Number(scenario.uploadDeclare) > 0};
      const startNow = ${Number(scenario.uploadStart) > 0};
      requestAnimationFrame(() => {
        if (declare) document.querySelector("[data-upload=declare]")?.click();
        requestAnimationFrame(() => requestAnimationFrame(() => (startNow ? document.querySelector("[data-upload=start]")?.click() : undefined)));
      });
    }, 50);
  }
  // 照順序自動按（press、pressOn）：每一個等它出現、看得到、沒停用才按，再等下一個；表單那一格（勾選框）也一樣。
  const presses = ${JSON.stringify(String(scenario.press).split(">>").map((part) => part.trim()).filter((part) => part !== ""))};
  if (presses.length > 0 && location.pathname === ${JSON.stringify(String(scenario.pressOn))}) {
    const pressing = setInterval(() => {
      const next = [...document.querySelectorAll(presses[0])].find((element) => element.getClientRects().length > 0 && !element.matches(":disabled"));
      if (next === undefined) return;
      presses.shift();
      if (presses.length === 0) clearInterval(pressing);
      next.click();
    }, 120);
  }
  const myPdfPick = ${JSON.stringify(String(scenario.myPdfPick))};
  const myPdfHang = ${Number(scenario.myPdfHang)};
  if (myPdfHang >= 0 && location.pathname.startsWith("/papers/")) {
    // 論文頁送 PDF：停在固定的百分比（不真的送出：網路是安靜的）。
    const sendXhr = XMLHttpRequest.prototype.send;
    const open = XMLHttpRequest.prototype.open;
    XMLHttpRequest.prototype.open = function (method, url, ...rest) {
      this.__mockPut = method === "PUT" && new RegExp("/uploads/[^/]+/items$").test(String(url));
      return open.call(this, method, url, ...rest);
    };
    XMLHttpRequest.prototype.send = function (body) {
      if (!this.__mockPut) return sendXhr.call(this, body);
      return void setTimeout(() => this.upload.onprogress?.({ lengthComputable: true, loaded: myPdfHang, total: 100 }), 0);
    };
  }
  if (myPdfPick !== "" && location.pathname.startsWith("/papers/")) {
    // 論文頁的表單第一次出現時選一個假檔案（照 React 的寫法：換掉 input 的 files 再送 change 事件）；之後不再選
    // （「換一個 PDF」回到表單時是空的）。檔名照設計稿。
    const FILES = {
      ok: ["Mixed_Signals_JMIS_2025.pdf", "application/pdf", 64 * 1024],
      other: ["Mixed_Signals_JMIS_2025.pdf", "application/pdf", 64 * 1024],
      notpdf: [decodeURIComponent("%E6%9C%83%E8%AD%B0%E7%B0%A1%E5%A0%B1_final.pptx"), "application/vnd.openxmlformats-officedocument.presentationml.presentation", 64 * 1024],
      big: [decodeURIComponent("scan_%E5%85%A8%E6%9B%B8.pdf"), "application/pdf", 50 * 1024 * 1024 + 1],
    };
    const [name, type, size] = FILES[myPdfPick] ?? FILES.ok;
    const observer = new MutationObserver(() => {
      const inputs = document.querySelectorAll("[data-my-pdf='file']");
      if (inputs.length > 0) observer.disconnect();
      for (const input of inputs) {
        const files = new DataTransfer();
        const bytes = new Uint8Array(size);
        bytes.set(new TextEncoder().encode("%PDF-1.4 "));
        files.items.add(new File([bytes], name, { type }));
        input.files = files.files;
        input.dispatchEvent(new Event("change", { bubbles: true }));
      }
    });
    observer.observe(document.documentElement, { childList: true, subtree: true });
  }
  const picks = ${JSON.stringify(picks)};
  const removeRow = ${Number(scenario.removeRow)};
  const removeRows = ${JSON.stringify(String(scenario.removeRows).split(",").filter((part) => /^\d+$/.test(part)).map(Number))};
  const openPicked = ${Number(scenario.openPicked) > 0};
  if ((picks.length === 0 && removeRow < 0 && removeRows.length === 0) || location.pathname !== "/library") return;
  const visible = (element) => element !== null && element.offsetParent !== null;
  const timer = setInterval(() => {
    const rows = [...document.querySelectorAll("[data-library-rows] > li")];
    if (rows.length === 0) return;
    clearInterval(timer);
    picks.forEach((index) => rows[index]?.querySelector("input[type=checkbox]")?.click());
    if (openPicked && picks.length > 0) {
      // 勾選之後畫面要先換出選取列，下一個畫格再按。
      requestAnimationFrame(() => requestAnimationFrame(() => [...document.querySelectorAll("[data-library=open]")].find(visible)?.click()));
    }
    if (removeRow >= 0) [...(rows[removeRow]?.querySelectorAll("[data-library=remove]") ?? [])].find(visible)?.click();
    removeRows.forEach((index) => [...(rows[index]?.querySelectorAll("[data-library=remove]") ?? [])].find(visible)?.click());
  }, 50);
})();
`;
}

/** 問答每一種狀態怎麼看（給人看的清單）：先打開 url，再開 /qa。 */
function qaIndex() {
  const base = `http://127.0.0.1:${args.port}`;
  const reset = "qa=ok&qaAsk=&qaScope=&qaHang=0&qaRetrieval=0&qaRemaining=97&libraryEmpty=0&search=ok&searchAll=0&listTotal=0&qaHistory=few&qaHistoryFail=0&qaDeleteFail=0&qaOpen=-1&qaConfirm=-1&qaDeleteAll=0";
  const rows = [
    ["ask", "", "可以操作（第一次進來的說明關掉後不再出現）"],
    ["answer", "qaAsk=answer", "回答（5 篇出處、可能相關但沒有摘要 3 篇）"],
    ["dropped", "qaAsk=dropped", "有出處被拿掉"],
    ["loading", "qaAsk=answer&qaHang=1", "正在整理回答…"],
    ["error", "qaAsk=answer&qa=failed", "這一題沒有完成（broken 是串流半路斷掉）"],
    ["notfound", "qaAsk=notFound", "找不到"],
    ["count", "qaAsk=count", "計數題"],
    ["rq", "qaAsk=research", "研究問題"],
    ["limit", "qaAsk=answer&qa=limit", "今天用完"],
    ["month", "qaAsk=dropped&qaRetrieval=1&searchAll=1&listTotal=126", "本月用完：按了「找論文」"],
    ["libempty", "qaAsk=answer&qaScope=personal&libraryEmpty=1", "範圍是我的文獻庫、文獻庫是空的"],
    ["many", "qaHistory=many", "紀錄 47 筆（手機開 /qa?tab=history）"],
    ["record", "qaHistory=rest&qaOpen=0", "看一筆紀錄：有出處被拿掉"],
    ["recanswer", "qaOpen=0", "看一筆紀錄：有沒有摘要的那幾篇"],
    ["recnotfound", "qaHistory=rest&qaOpen=1", "看一筆紀錄：找不到"],
    ["reccount", "qaHistory=rest&qaOpen=2", "看一筆紀錄：計數題"],
    ["recrq", "qaHistory=rest&qaOpen=3", "看一筆紀錄：研究問題"],
    ["norecords", "qaHistory=none", "還沒有紀錄"],
    ["histfail", "qaHistoryFail=1", "紀錄讀不到"],
    ["delete", "qaOpen=1&qaConfirm=2", "刪除一筆：再確認一次（手機開 /qa?tab=history，不帶 qaOpen）"],
    ["delfail", "qaDeleteFail=1", "刪除沒有成功"],
    ["deleteall", "qaOpen=1&qaDeleteAll=1", "全部刪除（手機同上）"],
    ["reset", "", "問答每個情境都回到預設"],
  ];
  return rows.map(([label, extra, note]) => ({ label, url: `${base}/__mock?${extra === "" ? reset : `${dropKeys(reset, extra)}&${extra}`}`, note }));
}

/** 預設那一串裡拿掉 extra 已經有的參數（同一個參數給兩次時只看第一個）。 */
function dropKeys(defaults, extra) {
  const given = new Set(new URLSearchParams(extra).keys());
  return defaults.split("&").filter((pair) => !given.has(pair.split("=")[0])).join("&");
}

/** 修正分類每一種狀態怎麼看（給人看的清單）。 */
function classificationIndex() {
  const base = `http://127.0.0.1:${args.port}`;
  const ids = Object.entries(PAPERS.papers);
  const labelled = (label) => ids.find(([, entry]) => entry.label === label)?.[0];
  const normal = labelled("normal") ?? ids[0]?.[0];
  const fixed = labelled("fixed");
  const reported = labelled("reported");
  return [
    { label: "form", url: `${base}/papers/${normal}`, note: "按「修正分類」：表單在分類那一行下面展開（目前的分類先選好）" },
    { label: "sending", url: `${base}/__mock?classificationFixDelay=600000`, note: "先打開這個，再改選一個標籤、按「送出修正」：送出中…（0 是不等）" },
    { label: "failed", url: `${base}/__mock?classificationFix=failed`, note: "先打開這個，再送出：沒有送出成功，選的與寫的都留著（ok 是回來）" },
    { label: "draft", url: `${base}/__mock?fixReason=研究的是跨平台的評分`, note: "先打開這個，表單一打開就填好理由（空字串是不填）" },
    { label: "done", url: `${base}/papers/${fixed ?? normal}`, note: "有 1 位成員修正過（◆ 已核對）；按人數展開歷史" },
    { label: "differ", url: `${base}/papers/${reported ?? normal}`, note: "有 2 位成員修正過，意見不同；按人數展開歷史（第一筆標「目前採用」）" },
    { label: "reset", url: `${base}/__mock?classificationFix=ok&classificationFixDelay=0&fixReason=&classificationReset=1`, note: "修正分類每個情境都回到預設" },
  ];
}

/** 回報錯誤每一種狀態怎麼看（給人看的清單）。 */
function summaryReportIndex() {
  const base = `http://127.0.0.1:${args.port}`;
  const ids = Object.entries(PAPERS.papers);
  const labelled = (label) => ids.find(([, entry]) => entry.label === label)?.[0];
  const normal = labelled("normal") ?? ids[0]?.[0];
  const reported = labelled("reported");
  const note = "摘要沒有寫「明顯」";
  return [
    { label: "form", url: `${base}/__mock?summaryReport=ok&summaryReportDelay=0&reportNote=`, note: `先打開這個，再開 ${base}/papers/${normal}、按「回報錯誤」：表單在中文重點標題下面展開` },
    { label: "sending", url: `${base}/__mock?summaryReport=ok&summaryReportDelay=600000&reportNote=${note}`, note: "先打開這個，再按「回報錯誤」、選一欄、按「送出回報」：送出中…（說明自動填好）" },
    { label: "failed", url: `${base}/__mock?summaryReport=failed&summaryReportDelay=0&reportNote=${note}`, note: "先打開這個，再送出：沒有送出成功，選的與寫的都留著" },
    { label: "done", url: `${base}/papers/${reported ?? normal}`, note: "「方法」下面有「有成員回報此欄可能有誤」；在 form 送出成功後那一欄也會多這一行" },
    { label: "reset", url: `${base}/__mock?summaryReport=ok&summaryReportDelay=0&reportNote=&summaryReportReset=1`, note: "回報錯誤每個情境都回到預設（收到的回報清掉）" },
  ];
}

/** 每一種狀態的網址（給人看的清單）。 */
function paperIndex() {
  const base = `http://127.0.0.1:${args.port}/papers/`;
  const rows = [
    ...Object.entries(PAPERS.papers).map(([id, entry]) => [entry.label, id, entry.note]),
    ...Object.entries(PAPERS.slow ?? {}).map(([id, entry]) => [entry.label, id, entry.note]),
    ...Object.entries(PAPERS.errors ?? {}).map(([id, entry]) => [entry.label, id, entry.note]),
    ["bad-id", "not-a-uuid", "網址上的 ID 不是 UUID（不送請求，直接找不到這一頁）"],
  ];
  return rows.map(([label, id, note]) => ({ label, url: `${base}${id}`, note }));
}

function control(res, query) {
  for (const key of ["login", "logout", "names", "list", "search", "similar", "cube", "library", "libraryChange", "select", "classificationFix", "fixReason", "summaryReport", "reportNote", "qa", "qaAsk", "qaScope", "qaHistory", "uploads", "uploadStorage", "uploadFill", "uploadFillYear", "uploadFillDoi", "myPdf", "myPdfPick", "myPdfResult", "removeRows", "myPdfTitle", "myPdfDelete", "refuseRemove", "press", "pressOn"]) {
    if (query.has(key)) scenario[key] = query.get(key);
  }
  for (const key of ["namesDelay", "searchAll", "loginDelay", "logoutDelay", "listDelay", "listDelayAfter", "listTotal", "listFailAfter", "cubeDelay", "libraryDelay", "libraryTotal", "libraryChangeDelay", "removeRow", "awaiting", "openPicked", "blockPopups", "libraryHang", "classificationFixDelay", "summaryReportDelay", "qaHang", "qaRetrieval", "qaRemaining", "qaHistoryFail", "qaDeleteFail", "qaOpen", "qaConfirm", "qaDeleteAll", "uploadsUnseen", "uploadIdentified", "uploadPick", "uploadPickKb", "uploadStart", "uploadHang", "uploadCut", "uploadQuota", "uploadDeclare", "myPdfHang", "myPdfIdentifying"]) {
    if (query.has(key)) scenario[key] = Number(query.get(key));
  }
  if (query.has("qaHistory")) qaRecords.clear();
  if (query.has("myPdf")) resetMyPdfs();
  if (query.has("uploads") || query.has("uploadQuota")) resetUploads();
  else if (query.has("uploadsUnseen")) resetUploadUnseen();
  if (query.has("listDelayAfter") || query.has("listFailAfter")) listRequests = 0;
  if (query.has("libraryEmpty")) {
    // 每位成員的文獻庫都回到一開始的樣子（第一位假成員是空的或一開始那幾篇，其他人是空的）。
    resetLibraries(query.get("libraryEmpty") === "1" ? "empty" : "initial");
  }
  // libraryEmpty 和 libraryAll 同時給時，libraryAll 後套用、以它為準。
  if (query.has("libraryAll")) resetLibraries(query.get("libraryAll") === "1" ? "all" : "initial");
  if (query.get("classificationReset") === "1") resetClassificationFixes();
  if (query.get("summaryReportReset") === "1") resetSummaryReports();
  if (query.has("signedIn")) scenario.alwaysSignedIn = query.get("signedIn") === "true";
  if (query.has("expire")) {
    sessions.clear();
    scenario.alwaysSignedIn = false;
  }
  json(res, 200, { ...scenario, sessions: sessions.size, libraryCount: libraryOf(MEMBERS[0]).items.length });
}

function staticFile(res, path) {
  let decoded;
  try {
    decoded = decodeURIComponent(path);
  } catch {
    return send(res, 400, "bad path");
  }
  const file = normalize(join(DIST, decoded));
  const inside = file.startsWith(`${DIST}/`);
  const exists = inside && (() => {
    try {
      return statSync(file).isFile();
    } catch {
      return false;
    }
  })();
  // 找不到的路徑回頁面殼（ADR-0010 第 11 點），由瀏覽器裡的路由決定顯示什麼。
  const target = exists ? file : join(DIST, "index.html");
  const type = TYPES[extname(target)] ?? "application/octet-stream";
  let body = readFileSync(target);
  // select、blockPopups：頁面殼多載入 /__mock/inject.js（同源的檔案，安全標頭的 CSP 照樣放行），放在最前面。
  if (target.endsWith("index.html") && (scenario.select !== "" || scenario.removeRow >= 0 || scenario.removeRows !== "" || scenario.openPicked > 0 || scenario.blockPopups > 0 || scenario.libraryHang > 0 || scenario.fixReason !== "" || scenario.reportNote !== "" || scenario.qaAsk !== "" || scenario.qaScope !== "" || scenario.qaHang > 0 || scenario.qaOpen >= 0 || scenario.qaConfirm >= 0 || scenario.qaDeleteAll > 0 || scenario.uploadPick > 0 || scenario.uploadHang >= 0 || scenario.uploadCut >= 0 || scenario.uploadFill !== "" || scenario.uploadFillYear !== "" || scenario.uploadFillDoi !== "" || scenario.myPdfPick !== "" || scenario.myPdfHang >= 0 || scenario.press !== "")) {
    body = Buffer.from(String(body).replace("<head>", '<head><script src="/__mock/inject.js"></script>'));
  }
  send(res, 200, body, { ...SECURITY_HEADERS, "Content-Type": type });
}

createServer((req, res) => {
  const url = new URL(req.url ?? "/", "http://127.0.0.1");
  if (url.pathname === "/__mock") return control(res, url.searchParams);
  if (url.pathname === "/__mock/papers") return json(res, 200, paperIndex());
  if (url.pathname === "/__mock/search") return json(res, 200, searchIndex());
  if (url.pathname === "/__mock/library") return json(res, 200, libraryIndex());
  if (url.pathname === "/__mock/coverage") return json(res, 200, coverageIndex());
  if (url.pathname === "/__mock/home") return json(res, 200, homeIndex());
  if (url.pathname === "/__mock/classification") return json(res, 200, classificationIndex());
  if (url.pathname === "/__mock/summary-report") return json(res, 200, summaryReportIndex());
  if (url.pathname === "/__mock/qa") return json(res, 200, qaIndex());
  if (url.pathname === "/__mock/upload") return json(res, 200, uploadIndex());
  if (url.pathname === "/__mock/my-pdf") return json(res, 200, myPdfIndex());
  if (url.pathname === "/__mock/inject.js") return send(res, 200, injectScript(), { ...SECURITY_HEADERS, "Content-Type": TYPES[".js"] });
  if (url.pathname.startsWith("/api/")) {
    api(req, res, url.pathname, url.searchParams).catch((error) => {
      process.stderr.write(`${error}\n`);
      problem(res, 500, "internal_error");
    });
    return undefined;
  }
  return staticFile(res, url.pathname);
}).listen(args.port, "127.0.0.1", () => {
  process.stdout.write(`mock api: http://127.0.0.1:${args.port}/login (dist: ${DIST})\n`);
  for (const row of paperIndex()) process.stdout.write(`  ${row.label.padEnd(18)} ${row.url}\n`);
  for (const row of searchIndex()) process.stdout.write(`  search ${row.label.padEnd(11)} ${row.url}\n`);
  for (const row of libraryIndex()) process.stdout.write(`  library ${row.label.padEnd(13)} ${row.url}\n`);
  for (const row of coverageIndex()) process.stdout.write(`  coverage ${row.label.padEnd(12)} ${row.url}\n`);
  for (const row of homeIndex()) process.stdout.write(`  home ${row.label.padEnd(16)} ${row.url}\n`);
  for (const row of classificationIndex()) process.stdout.write(`  classification ${row.label.padEnd(8)} ${row.url}\n`);
  for (const row of qaIndex()) process.stdout.write(`  qa ${row.label.padEnd(8)} ${row.url}\n`);
  for (const row of summaryReportIndex()) process.stdout.write(`  summary-report ${row.label.padEnd(8)} ${row.url}\n`);
  for (const row of uploadIndex()) process.stdout.write(`  upload ${row.label.padEnd(12)} ${row.url}\n`);
  for (const row of myPdfIndex()) process.stdout.write(`  my-pdf ${row.label.padEnd(12)} ${row.url}\n`);
});
