# 公開示範站（Kevin 照著做）

Story 13.6、ADR-0086。這份帶你把示範站第一次公開，以及之後出事時怎麼馬上關掉。

**發現公開站有不該公開的東西：直接跳到「緊急下架」。**

最重要的一件事：**你看過之前，沒有任何「不用登入就打得開、而且有資料」的網址。** 所以順序是先放一個空的網站、鎖起來、
再放資料、你看過、最後才打開。每一步都照順序做，沒看到「應該看到」的就先停下來，把畫面貼給顧問。

- 整份大約 2～3 小時，可以分幾次做。第 11 步之前，隨時可以停，網站都還沒公開。只有一個例外：第 7 步找不到 Enable access、
  用了替代做法的話，第 10 步一做就公開了。
- 有三個地方：**Cloudflare 控制台**（瀏覽器）、**自己的電腦**（終端機，在 repo 的資料夾裡）、**主機**（SSH 視窗）。
- 主機上的指令寫在標「在主機的 SSH 視窗貼」的區塊，不要在自己的電腦上跑。
- `<…>` 是要你自己換掉的地方。這份檔是公開的，所以不寫網址、帳號與主機名稱；你也不要把它們寫進 repo、PR 或對話。
- Cloudflare 控制台常改版，按鈕的名字可能和這裡不同。找不到時不要猜，先看那一步的「找不到時」。

## 開始之前

- 這一輪的 PR 都合併了，main 上那一次 CI 是綠的。
- 主機照 `docs/deploy/trial-host.md` 部署好了，而且已經有發佈過的快照（每週更新成功過至少一次）。
- 自己電腦的 Node 版本和 `web/.nvmrc` 寫的一樣（在終端機打 `node --version`，看第一個數字）。

---

## 第 1 步：建示範站的 bucket（3 分鐘）

- **在哪裡做**：Cloudflare 控制台 → R2 object storage。
- **做什麼**：Create bucket → 名稱填 `research-radar-demo`（和 `deploy/demo-worker/wrangler.toml` 寫的一樣，要一字不差）→
  Location 用 Automatic → 建立。
- **應該看到**：一個空的 bucket。
- **三件事不要做**，每一件都會出事：
  - 不要打開 bucket 的公開網址（Public Development URL），也不要在 bucket 上綁網域：兩個都會繞過登入。
  - 不要設 lifecycle 規則：它可能把線上正在用的那一版刪掉。舊的版次由程式自己清。

## 第 2 步：建只能用這個 bucket 的金鑰（3 分鐘）

- **在哪裡做**：Cloudflare 控制台 → R2 object storage → Overview → Account Details → API Tokens 旁邊的 Manage。
- **做什麼**：Create Account API token → 權限選 **Object Read & Write** → 只套用到 `research-radar-demo` 這一個 bucket → 建立。
- **應該看到**：Access Key ID、Secret Access Key 與 S3 的端點網址。**這兩個值只會顯示這一次**，這一頁先不要關，第 3 步要用。
- 權限不要選只有讀的（Object Read only）：程式開始前只試讀，選錯了要傳第一個檔時才會失敗，那一次還要等 6 小時。
- 端點網址裡有你的帳號編號，不要貼到任何地方。

## 第 3 步：填主機的設定（10 分鐘）

先在 Healthchecks.io 建 `demo-export` 檢查、把網址填進主機：照 `docs/deploy/trial-host.md`「之後每次換版」裡「加上
`demo-export` 的那一版」第 1 點。已經做過就跳過。

再填第 2 步的值。**在主機的 SSH 視窗貼**：

```text
cd /opt/research-radar && ( umask 077; for name in RADAR_DEMO_OBJECT_STORE_ENDPOINT_URL RADAR_DEMO_OBJECT_STORE_REGION RADAR_DEMO_OBJECT_STORE_BUCKET RADAR_DEMO_OBJECT_STORE_ACCESS_KEY_ID RADAR_DEMO_OBJECT_STORE_SECRET_ACCESS_KEY; do if grep -q "^$name=." .env.radar; then echo "$name 已經有了，跳過"; elif grep -q "^$name=" .env.radar; then echo "$name 那一行的值是空的，用 nano .env.radar 補"; else read -r -s -p "$name（不會顯示）：" value; echo; [ -z "$value" ] || { { [ ! -s .env.radar ] || [ -z "$(tail -c 1 .env.radar)" ] || echo >> .env.radar; } && printf '%s=%s\n' "$name" "$value" >> .env.radar; }; fi; done )
```

它會一個一個問，貼上值按 Enter（畫面不顯示）：

| 名稱結尾 | 填什麼 |
|---|---|
| `ENDPOINT_URL` | 端點網址，**只留到主機名稱**：`https://<帳號編號>.r2.cloudflarestorage.com`。控制台給的網址後面常常接著 `/research-radar-demo`，要去掉，不然會被拒絕 |
| `REGION` | `auto` |
| `BUCKET` | `research-radar-demo` |
| `ACCESS_KEY_ID`、`SECRET_ACCESS_KEY` | 第 2 步的兩個值 |

檢查（只印名稱與長度）。**在主機的 SSH 視窗貼**：

```text
awk -F= '/^RADAR_DEMO_/ {print $1, length($0) - length($1) - 1}' /opt/research-radar/.env.radar
```

- **應該看到**：五個名稱都在，數字都不是 0。
- **不要填 `RADAR_DEMO_PUBLISH`**：它是發佈的開關，第 8 步才打開。

## 第 4 步：換版（20 分鐘）

- **在哪裡做**：主機。照 `docs/deploy/trial-host.md`「之後每次換版」，加上「加上 `demo-export` 的那一版」第 2、3 點。
- **應該看到**：換版完成、`./smoke.sh` 通過、排程表有六行。

## 第 5 步：開關還關著，先匯出一次（10 分鐘）

這一次只寫主機上的資料夾，**什麼都不會公開**。先用真的資料走一遍，是因為「不能公開的摘要有沒有混進去」這個檢查，可能因為
兩篇論文剛好有一樣的一整段文字而擋下來；也順便看記憶體夠不夠。

**在主機的 SSH 視窗貼**：

```text
cd /opt/research-radar && docker compose exec worker radar enqueue demo-export
```

應該看到 `已排入 demo-export`。等幾分鐘再看結果。**在主機的 SSH 視窗貼**：

```text
cd /opt/research-radar && docker compose logs --since 30m worker | grep -E '示範站|RADAR_DEMO_'
```

- **應該看到**這三行（前後可能還有別的），把數字記下來：

  | 開頭 | 看什麼 |
  |---|---|
  | `示範站匯出比對了排除清單的論文的摘要與 AI 產出` | `excluded` 是不公開內容的論文有幾篇，應該是兩三千，**不是 0**；`papers` 是讀到幾篇的摘要；`papers_not_compared` 是太短、沒有比的，只會有幾篇；`ai_texts` 與 `ai_texts_compared` 是 AI 寫的文字讀到幾段、比了幾段 |
  | `這次示範站匯出沒有發現卡` | 現在固定會有，不是錯 |
  | `示範站匯出完成` | 匯出編號、論文篇數、有完整內容的篇數。這一行的時間減掉你排入的時間，就是花了多久 |

- 不要改用 `radar export-demo`：它會另外開一個行程，記憶體很容易不夠。

再看 worker 有沒有被系統砍掉過，與記憶體用到多少。**在主機的 SSH 視窗貼**：

```text
cd /opt/research-radar && docker inspect --format 'worker 重開過 {{.RestartCount}} 次' "$(docker compose ps -q worker)" && docker compose exec -T worker python -c "print(round(int(open('/sys/fs/cgroup/memory.peak').read()) / 1048576), 'MiB（上限 450）')"
```

- **應該看到**：重開過 0 次。記憶體的數字含系統順便留著的檔案，會比程式真的用的多（在開發用的電腦上量，程式最高約 303），
  所以重點看有沒有重開過；超過 400 就記下來告訴顧問。
- **記憶體不夠時會看到什麼**：重開次數變多、日誌沒有 `示範站匯出完成`；如果是你自己在視窗裡跑的指令，它會突然斷掉，
  `echo $?` 印 137。
- **這一步沒過就停**：看到 `示範站匯出失敗`、一直沒有完成、或 worker 重開過，都不要往下做，把那幾行貼給顧問（日誌裡只有
  編號、篇數與原因，沒有論文內容）。
- **`failure=self_check_failed`，而且原因是「論文 … 的不公開文字（摘要，在論文 … 裡找到）」、兩個論文編號相同時**：先確認主機
  跑的版本有 2026-12-27 的修正（摘要欄放的是自己的 DOI 時不擋）；不確定是哪一版，就在主機的 SSH 視窗跑
  `grep '^RADAR_IMAGE_TAG=' /opt/research-radar/.env`，把印出來的那一行貼給顧問。沒有的話，先換版再重做這一步；已經有了還是這樣，就停下來告訴顧問。

## 第 6 步：放上空的網站（15 分鐘）

這時 bucket 是空的，網站打得開但沒有任何資料。

**在自己電腦的 repo 資料夾貼**（先切到和主機同一版的 main）：

```bash
( cd web && npm ci && VITE_DEMO_DATA_BASE=/data/ npm run build:demo )
```

最後應該看到 `✓ built in …`。再確認沒有建錯：

```bash
if [ -f web/dist-demo/index.html ]; then grep -rl '/preview/' web/dist-demo; case $? in 0) echo "建錯了" ;; 1) echo "沒有建錯" ;; *) echo "搜尋失敗，再貼一次" ;; esac; else echo "沒有建好：上一條失敗了，或現在不在 repo 資料夾"; fi
```

應該看到 `沒有建錯`。看到 `建錯了` 的話，是上一條漏了 `VITE_DEMO_DATA_BASE=/data/`，重做一次。

接著裝部署工具，並檢查網站的程式：

```bash
( cd deploy/demo-worker && npm ci && npm test )
```

最後幾行應該有 `fail 0`。**不是 0，或沒有這一行，就不要部署**，把畫面貼給顧問。`npm ci` 提醒 install scripts 是正常的。

登入 Cloudflare（會打開瀏覽器，按允許）。Safari 按了允許之後會連不上 `localhost:8976`：改用 Chrome 打開終端機印的那個網址，
或把下面這條指令的 `login` 改成 `login --device`（不經過 localhost，照終端機的說明輸入代碼）：

```bash
( cd deploy/demo-worker && WRANGLER_SEND_METRICS=false ./node_modules/.bin/wrangler login )
```

部署：

```bash
( cd deploy/demo-worker && WRANGLER_SEND_METRICS=false ./node_modules/.bin/wrangler deploy )
```

- **應該看到**：最後印出一個 `workers.dev` 結尾的網址。下面叫它「預設網址」，先記在自己的地方，不要寫進任何檔。
- 第一次用 Workers 的話，它會先請你取一個帳號的子網域名稱：不要用真名或學校的名字。
- 輸出裡有 `Creating new R2 Bucket`：第 1 步的名稱不一樣，或登入錯帳號。它找不到 bucket，就自己建了一個新的。停下來回第 1 步看。
- 說 `missing` … `scopes`、裡面有 `billing:write` 的警告：可以不理（`whoami` 也會印）。

**馬上做第 7 步，中間不要停。**

## 第 7 步：鎖起來，只有你能登入（5 分鐘）

- **在哪裡做**：Cloudflare 控制台 → Workers & Pages → `research-radar-demo` → **Security** 分頁（以前叫 Access 分頁）。
- **做什麼**：**Enable access**（以前叫 Protect this Worker behind Access）→ 選 **All traffic** → Authentication policy 選只有你自己的那一條 → Apply Access。
  - 可以選 `Cloudflare account`（帳號裡只有你一個人時），或之前替主機建的、只寫你自己信箱的那一條。
  - **不要選 `Email domain`**：填 `gmail.com` 的話，每個有 Gmail 的人都能登入。
- 這條規則管這個 Worker 的**每一個網址**，包括之後才綁的網域，所以第 10 步綁了網域也還不會公開。
- **應該看到**：開一個**無痕視窗**打開預設網址，看到的是 Cloudflare 的登入頁。再打開 `<預設網址>/data/manifest.json`，也要是
  登入頁。
- **找不到 Enable access 時**：同一個 Worker → Domains 分頁（舊版畫面在 Settings → Domains & Routes）→ `workers.dev` 那一列，打開 Cloudflare Access。這種做法
  **只保護預設網址**，第 10 步一綁網域就是公開的：第 9 步一定要全部看完才綁。先記下你用的是替代做法，後面會問。
- 無痕視窗不用登入就看得到網站：停下來，不要做第 8 步。

## 第 8 步：打開開關，第一次發佈（10 分鐘）

**在主機的 SSH 視窗貼**：

```text
cd /opt/research-radar && nano .env.radar
```

加一行 `RADAR_DEMO_PUBLISH=true`（不加引號），存檔。設定要重建 worker 才會生效。**在主機的 SSH 視窗貼**：

```text
cd /opt/research-radar && docker compose up -d --no-build --no-deps --force-recreate worker && docker compose exec -T worker python -c "import os; print('開關：', os.environ.get('RADAR_DEMO_PUBLISH'))"
```

應該看到 `開關： true`。接著排一次。**在主機的 SSH 視窗貼**：

```text
cd /opt/research-radar && docker compose exec worker radar enqueue demo-export
```

等幾分鐘看結果，用第 5 步那一條 `docker compose logs …`。

- **應該看到**：比第 5 步多一行 `示範站已經傳到公開站`，然後才是 `示範站匯出完成`。再用第 5 步最後那一條看一次重開次數與記憶體。
- 看到 `讀不到示範站的儲存空間`、`缺少環境變數 RADAR_DEMO_…` 或 `環境變數 RADAR_DEMO_… 格式不對`：第 3 步的值漏了或填錯了，
  回去改，重建 worker 再排一次。
- 看到 `示範站沒有傳完公開站`：不用重跑，見最後面「傳到一半停下來」。
- **從這時候起，每週二清晨 04:13 會自動發佈一次。** 網站還鎖著，所以還沒有公開。

## 第 9 步：登入之後看一遍（30 分鐘）

先跑冒煙測試（自動檢查網站是不是好的；大約 1 分鐘）。它要借用你瀏覽器裡的登入憑證：

1. 先把這條指令**貼進終端機**（在自己電腦的 repo 資料夾），把 `<預設網址>` 換掉，**先不要按 Enter**：

   ```bash
   ( RADAR_DEMO_SMOKE_COOKIE="$(pbpaste)" ./deploy/demo-smoke.sh '<預設網址>'; pbcopy < /dev/null )
   ```

2. 用一般視窗打開預設網址，登入。打開開發者工具 → Application（Safari 叫 Storage）→ Cookies → 這個網址 → 複製
   `CF_Authorization` 的值。
3. 回到終端機按 Enter。它會直接讀剛才複製的值，不用貼上。

憑證只在這一次用，不會留在終端機與指令紀錄裡，跑完也會清掉剛才複製的東西。腳本會先確認這個網址真的要登入，才把憑證送出去。

- **應該看到**：每一行都是 `[過]`，最後是 `冒煙測試通過。`最後一項會印它看了哪幾本期刊、各幾篇，要和 `config/demo_publishers.yaml`
  排除的一樣。`0 篇` 是這一版沒有那一本的論文，沒有東西可以看。
- 說「這個網址沒有要登入，憑證沒有送出去」：先看網址有沒有打錯。沒有打錯的話，用無痕視窗打開它：
  直接看到網站，是沒有鎖好，馬上回第 7 步；看到的是登入頁，是腳本認不得這個登入頁，停下來告訴顧問。
- 說「這張憑證不是這個網址的登入頁發的」：網址打錯了，或複製到別的值，從第 1 點重來。
- 說「被轉去 Cloudflare Access 的登入頁」：值貼錯或過期了，從第 1 點重來。
- 說「瀏覽器會留著舊的頁面」：Cloudflare 改了頁面的快取時間。到那個網域的 Caching → Configuration → Browser Cache TTL，改成
  Respect Existing Headers，再跑一次。

再用眼睛看一遍，每一項都要對：

- [ ] 首頁的數字，和冒煙測試印的論文篇數、有摘要、本週新增一樣；資料日期是最近一次每週更新。
- [ ] 論文清單、趨勢、涵蓋範圍三頁都打得開。
- [ ] 隨便打開三篇有完整內容的論文，看得到摘要與 AI 整理的內容。
- [ ] 打開冒煙測試最後一項印的那一篇（不公開內容的期刊），**只有書目與分類標籤**：沒有摘要、中文重點、研究模型。再從論文清單挑
      同一本期刊的另外兩篇看。
- [ ] 從頭到尾沒有看到任何人的姓名、信箱、上傳的 PDF 或問答紀錄。
- [ ] 每一頁的導覽列與頁尾連結都點一次。
- [ ] 用手機看一次首頁與論文清單。

**有任何一項不對**：不要往下做。把 `.env.radar` 的 `RADAR_DEMO_PUBLISH=true` 那一行刪掉，用第 8 步那一條重建 worker（應該看到
`開關： None`），把看到的告訴顧問。網站一直鎖著，所以沒有任何東西公開過。

**但是那一版的檔還在 bucket 裡，等網站公開就跟著讀得到。** 修好、重做第 8 步之前，先照「緊急下架」第 3 步的後半段看線上是哪一版，
再照它的第 4 步刪掉有問題的。

## 第 10 步：綁上 demo 子網域（5 分鐘）

**第 7 步用替代做法的人先看這裡**：這一步做完就是公開的，所以先做第 11 步的「公開之前再看兩件事」。綁好之後，無痕視窗不用登入就看得到網站，這是對的，不用移除。這一步
剩下的都不用做，直接去**第 11 步的「檢查」，那幾項都要做**（包含冒煙測試）。

- **在哪裡做**：Cloudflare 控制台 → Workers & Pages → `research-radar-demo` → Domains 分頁（舊版畫面在 Settings → Domains & Routes）。
- **做什麼**：Add → Custom Domain → 填 demo 子網域 → Add Custom Domain。
- **應該看到**：清單多一列。等幾分鐘憑證好了，用**無痕視窗**打開 `<示範站網址>`，**還是登入頁**。
- 無痕視窗直接看到網站：代表鎖沒有管到這個網域。先回同一頁把這個網域移除，再告訴顧問。
- 綁網域時 Cloudflare 會申請憑證，網域名稱會出現在任何人都查得到的憑證紀錄裡。這時候有人找到也只看得到登入頁。

登入之後，用 `<示範站網址>` 再跑一次第 9 步的冒煙測試（同一條指令，換掉網址）。**憑證是跟著網址的，要重新複製一次**；然後把首頁、
論文清單、一篇論文再看一眼。

## 第 11 步：公開（5 分鐘）

**這一步之後，任何人都看得到。** 第 9、10 步都沒問題才做。（第 7 步用替代做法的：已經公開了，從「檢查」開始。）

公開之前再看兩件事：

1. **看過之後，有沒有過了一個週二清晨？** 有的話，線上已經自動換成你沒看過的一版，先重做第 9 步。
2. **bucket 裡是不是只有你看過、沒問題的版次？** 到 R2 控制台 → `research-radar-demo` → `data/`，每個資料夾的名稱就是匯出編號
   （冒煙測試會印你看的是哪一個）。有沒看過或有問題的，現在就刪掉：公開之後，每一個資料夾都讀得到，不只線上那一版。線上那一版不要刪。

再打開：

- **在哪裡做**：Cloudflare 控制台 → Workers & Pages → `research-radar-demo` → Security 分頁。
- **做什麼**：把 All traffic 改成 **Previews only** → 套用。找不到可以改的地方，就把這條規則停用（Disable）：這個 Worker 沒有開預覽
  網址，效果一樣。
- **應該看到**：無痕視窗打開 `<示範站網址>`，不用登入就看得到首頁。預設網址這時也打得開，內容一樣。

檢查：

1. 無痕視窗打開 `http://` 開頭的示範站網址，要自動變成 `https://`。沒有的話，到那個網域的 SSL/TLS → Edge Certificates，打開
   Always Use HTTPS。
2. 對公開的網址再跑一次冒煙測試，這次不用登入憑證。**在自己電腦的 repo 資料夾貼**：

   ```bash
   ./deploy/demo-smoke.sh '<示範站網址>'
   ```

   應該看到 `冒煙測試通過。`
3. 用無痕視窗把每一頁的導覽列與頁尾連結再點一次。

## 第 12 步：練習退回上一版（15 分鐘）

出事時才第一次用會慌，所以現在先練一次。先看有哪幾版。**在主機的 SSH 視窗貼**：

```text
cd /opt/research-radar && docker compose exec -T db sh -c 'PGPASSWORD="$POSTGRES_PASSWORD" psql -U postgres -d radar -tA' <<'SQL'
SELECT s.number || '-' || e.sequence, e.finished_at FROM demo_export e JOIN snapshot s ON s.id = e.snapshot_id WHERE e.status = 'succeeded' ORDER BY e.finished_at DESC LIMIT 5;
SQL
```

最上面的是現在這一版。第 5 步那一版只在主機上、沒有傳到公開站，**不能用**。所以公開站上只有一版時，先照第 8 步再排一次、等它
完成，再重看清單。

把 `<上一版的編號>` 換掉（例如 `12-2`）。**在主機的 SSH 視窗貼**：

```text
cd /opt/research-radar && docker compose exec worker radar export-demo --point-to <上一版的編號>
```

- **應該看到**：`示範站已經指到 …`，和一行提醒「下一次每週匯出會再發佈新的一版」。
- 確認網站真的換了：再跑一次第 11 步的冒煙測試，`匯出編號` 是上一版。
- 看到「沒有換」：上面會寫原因，兩邊都沒有動。看到「公開站還沒確認換好」：再跑一次同一個指令。
- 指令突然斷掉、`echo $?` 印 137：記憶體不夠，見第 5 步。

最後用同一個指令指回最新的那一版，再跑一次冒煙測試確認。

## 第 13 步：點一次「架構與評估」（1 分鐘）

在首頁點「架構與評估」，應該打開 GitHub 上的 README。程式不會自動檢查這個連結。
要連到別的地方時，第 6 步建前端的那一條多設一個 `VITE_DEMO_ABOUT_URL`（要連到的完整網址），再部署一次。

## 第 14 步：之後的狀態

- 開關開著，**每週二清晨 04:13 自動發佈**。成功會向 Healthchecks.io 報到，沒報到會寄信給你。
- **想暫停更新**：先用「緊急下架」第 2 步的第一條指令看到 `0`，再照它的第 3 步關開關（看線上是哪一版那一段不用做）。網站停在
  最後一版，不會消失。
- 沒有「只手動發佈」這種模式：開關開著就是每週自動發佈，關著就是完全不發佈。

---

## 緊急下架

發現公開站有不該公開的東西時。**先做第 1 步，原因之後再查。** 做完第 1 步，訪客就看不到了，後面可以慢慢做。

**從現在到第 6 步，都不要部署前端**（不要跑 `wrangler deploy`）。

### 1. 整站鎖起來（1 分鐘，最快，也最好復原）

1. Cloudflare 控制台 → Workers & Pages → `research-radar-demo` → Security 分頁 → 改回 **All traffic**（停用過的話，重新按
   Enable access）→ 套用。
2. 開一個**新的無痕視窗**，打開示範站網址**和**預設網址（還沒綁 demo 子網域的話，只有預設網址）。**應該看到**：兩個都是登入頁。

**找不到 Security 分頁裡的 Access 設定，或任何一個網址還看得到網站：馬上用備援，不要再試。** 備援是把兩個網址都關掉：

1. 同一個 Worker → Domains 分頁（舊版畫面在 Settings → Domains & Routes）。**兩個都要關**：移除 demo 子網域，再把 `workers.dev` 那一列停用（Disable）。只關一個，
   另一個還打得開。新版畫面裡，`workers.dev` 那一列是不是也在 Domains 分頁，還沒有人親眼確認過；Domains 分頁找不到就看 Settings。
2. 開一個新的無痕視窗，兩個網址都打開看。**應該看到**：錯誤頁或打不開，沒有網站的畫面。還看得到就等一分鐘再重新整理。
3. **之後不要跑 `wrangler deploy`**：它一定會把 `workers.dev` 重新打開，網站又看得到。

記下你用的是哪一種，第 5、6 步會問：**「鎖的」**（網址還在，要登入）或**「關的」**（兩個網址都沒了）。

### 2. 指回沒問題的一版（5 分鐘）

**先看有沒有匯出正在跑**，不管後面要不要指回都要看。它做完會換成新的一版，把你指回的蓋掉。**在主機的 SSH 視窗貼**：

```text
cd /opt/research-radar && docker compose exec -T db sh -c 'PGPASSWORD="$POSTGRES_PASSWORD" psql -U postgres -d radar -tA' <<'SQL'
SELECT count(*) FROM demo_export WHERE status IN ('queued', 'running');
SQL
```

- **應該看到** `0`，才往下做。
- 不是 `0`：等幾分鐘再貼一次，直到變成 `0`。等了一小時還不是 `0`，或一直出現錯誤，就當作停在一半：**不要指回**，直接做第 3 步。
  記下來，第 6 步會用到。

再想一下哪一版沒問題：

- **很確定**某一版沒有這個問題：用第 12 步的兩條指令指回它。開關要還開著，指回才會換到公開站。**應該看到** `示範站已經指到 …`。
  看到別的，照第 12 步的說明；說「沒有換」就不用再試，直接做第 3 步。
- **不確定**，或每一版都有問題：就當作沒有，直接做第 3 步。

### 3. 關掉開關（5 分鐘）

用 `nano` 刪掉 `RADAR_DEMO_PUBLISH=true` 那一行，存檔，worker 會跟著重建。**在主機的 SSH 視窗貼**：

```text
cd /opt/research-radar && nano .env.radar && docker compose up -d --no-build --no-deps --force-recreate worker && docker compose exec -T worker python -c "import os; print('開關：', os.environ.get('RADAR_DEMO_PUBLISH'))"
```

**應該看到** `開關： None`。之後沒有東西會再放上去。

**現在看公開站到底是哪一版**：

1. Cloudflare 控制台 → R2 → `research-radar-demo` → 勾 View prefixes as directories → 進 `data/` → `manifest.json` 那一列的 `…` →
   Download。
2. 用文字編輯器打開，找 `export_id`，後面像 `12-3` 的就是。記下來，下一步叫它「線上那一版」。

一定要看這個檔，不要用第 12 步的清單猜：清單最上面的，不一定是公開站現在這一版。沒有 `manifest.json` 的話，就當作「不確定」。

### 4. 刪掉有問題的檔（5 分鐘）

指回只是讓頁面不讀，有問題的檔還在，重新公開之後，知道路徑的人拿得到。

回到 R2 控制台的同一個地方。每一版是 `data/` 裡的一個資料夾，名稱就是匯出編號（例如 `12-3`）。
勾選要刪的 → Delete。**先把要刪的編號記下來**，第 5 步要用。要刪哪些，看線上那一版：

- **線上那一版確定沒問題**：留著它和 `manifest.json`，把其他有問題的資料夾都刪掉。不確定有沒有問題的也刪。
- **線上那一版有問題，或不確定**：回到最外層，把**整個 `data/`** 刪掉，`manifest.json` 也在裡面。網站會變成沒有資料，不會壞；修好之後
  重新匯出就有了。

不要只刪線上那一版的資料夾、卻留著 `manifest.json`：它會指到不見的檔，網站會出錯。

### 5. 確認真的不見了（5 分鐘）

1. **兩種都要做**：在 R2 控制台重新整理，剛才刪的資料夾都不在了。檔很多時可能只刪到一半，還在就再刪一次。
2. **「鎖的」才做**：開一個新的無痕視窗、登入，打開 `<示範站網址>/data/<刪掉的編號>/papers/000.json`。**應該看到**
   `{"error":"not_found"}`。刪了好幾版的話，每一版都看一次。
   - 要看 `papers/000.json`，摘要在這裡面；`home.json` 沒有摘要，看它不夠。
   - 不要用平常的視窗看：它可能拿自己存過的那一份給你看。

**「關的」**沒有網址可以開，做完第 1 點就好。

### 6. 修好之後

照順序，前一點沒好就不要做下一點：

1. 查清楚原因、修好，主機照 `docs/deploy/trial-host.md` 換版。開關先不要打開。
2. 用第 2 步的第一條指令，看到 `0` 才往下。不是 `0`，就是有一筆停在一半：這時打開開關，worker 會把**舊的那一版**傳上去。
   等它自己收尾，大約 6 小時；開關關著，它只會寫主機上的資料夾。隔天還不是 `0`，告訴顧問。
3. **「關的」才做**，把預設網址鎖著打開：
   1. 再看一次 R2 控制台，有問題的資料夾都不在。
   2. 再看一次開關是關的。**在主機的 SSH 視窗貼**：

      ```text
      cd /opt/research-radar && docker compose exec -T worker python -c "import os; print('開關：', os.environ.get('RADAR_DEMO_PUBLISH'))"
      ```

      應該看到 `開關： None`。
   3. Domains 分頁（舊版畫面在 Settings → Domains & Routes）→ `workers.dev` 那一列啟用（Enable），**馬上照第 7 步鎖好**，無痕視窗看到登入頁才往下。
4. 前端也改過的話，現在才部署：照「之後每次重新部署前端」，只有它最後的冒煙測試先不跑（這時還沒有新的資料）。部署完，用無痕
   視窗打開每一個還在的網址，都是登入頁才往下；不是的話，回第 1 步。
5. 從第 8 步開始重做：打開開關、匯出、登入看過、最後才公開。第 10 步的 demo 子網域，到 Domains 分頁（舊版畫面在 Settings → Domains & Routes）看還在不在：還綁著的，
   確認無痕視窗是登入頁就好；「關的」和本來就還沒綁的，照第 10 步綁。

### 為什麼是這個順序

- **先鎖**：只要一個開關，全部的網址一起關，馬上有效。
- **先等匯出跑完、再指回**：還在跑的那一次做完，會換成它自己那一版。
- **先指回、再關開關**：開關關著時，指回只換主機上的那一份，碰不到公開站。
- **關了開關，才看線上是哪一版**：開關還開著的話，看完之後還可能再變。
- **最後才刪檔**：開關還開著的話，下一次匯出會再放上去。只刪 `manifest.json` 也一樣，會被當成第一次發佈、重新上線。

### 收不回來的部分

- **已經下載過的人，瀏覽器裡還有一份。** 帶編號的資料檔標成可以留一年，這是為了讓網站快，沒有辦法從外面清掉。
- Cloudflare 那一層**沒有**存這些回應（那個功能要另外打開，這個 Worker 沒有開），所以不用去清快取。

---

## 之後每次重新部署前端

**下架中不要部署**：部署一定會把 `workers.dev` 重新打開。先做完「緊急下架」，部署是它第 6 步裡面的一點。

前端改版（或換版說明寫要重新部署）時：

1. 切到和主機同一版的 main。**在自己電腦的 repo 資料夾貼**，指令和第 6 步一樣。先建置：

   ```bash
   ( cd web && npm ci && VITE_DEMO_DATA_BASE=/data/ npm run build:demo )
   ```

   確認沒有建錯：

   ```bash
   if [ -f web/dist-demo/index.html ]; then grep -rl '/preview/' web/dist-demo; case $? in 0) echo "建錯了" ;; 1) echo "沒有建錯" ;; *) echo "搜尋失敗，再貼一次" ;; esac; else echo "沒有建好：上一條失敗了，或現在不在 repo 資料夾"; fi
   ```

   應該看到 `沒有建錯`。再檢查網站的程式：

   ```bash
   ( cd deploy/demo-worker && npm ci && npm test )
   ```

   最後幾行應該有 `fail 0`。**不是 0，或沒有這一行，就不要部署。** 部署：

   ```bash
   ( cd deploy/demo-worker && WRANGLER_SEND_METRICS=false ./node_modules/.bin/wrangler deploy )
   ```

   說沒有登入的話，用第 6 步的登入指令。

2. 到控制台看三個地方，都要和部署前一樣：
   - Domains 分頁（舊版畫面在 Settings → Domains & Routes）：demo 子網域還在。
   - 同一頁的 `workers.dev`：部署一定會把它打開。你之前關掉它的話，要再關一次；它的 Cloudflare Access 開著的話，要還是開著。
   - Security 分頁裡的 Access（以前是 Access 分頁：設定一樣）：公開之後是 Previews only 或停用；還沒公開是 All traffic。
3. 跑一次冒煙測試：公開之後用第 11 步的指令，還要登入的話用第 9 步的。

部署會動到什麼（查過 Wrangler 4.172.1 的原始碼）：`workers.dev` 一定會打開，預覽網址一定會關掉，控制台綁的 demo 子網域不會動。
Access 會不會動，沒有查到，所以要看。

部署前端不會動到資料；發佈資料也不用重新部署前端。

## 其他要知道的

- **傳到一半停下來**：訪客看到的還是完整的上一版。那一筆會停在「執行中」，約 6 小時後 worker 自己接手傳完，不用管它。這段
  時間同一個快照不能再匯出一次。
- **金鑰能讀、不能寫**：開始之前看不出來，會停在傳第一個檔。換成對的金鑰、重建 worker，等它接手。
- **開關關著時的「成功」，不代表公開站更新過**：那只是主機上的資料夾寫好了。公開站是哪一版，看冒煙測試印的 `匯出編號`。
- **資料庫還原成較舊的備份之後**：新匯出的編號可能比公開站上的小，每次都會被記成「被取代」，公開站不更新，直到編號追過去。
  急著更新就用第 12 步的 `--point-to`。還有，編號可能重複用到：看過舊檔的瀏覽器，會繼續用它留著的舊的一份，最久一年。
- **同時只能有一台主機開著開關**：搬主機時，先關掉舊主機的開關，再打開新的。兩台一起發佈會互相刪掉對方的檔。
- **出版社加進排除清單之後**：重新匯出只換新的一版，舊的幾版還在 bucket 裡。要立刻撤掉：重新匯出成功之後，
  用「緊急下架」第 2 步的第一條指令看到 `0`，照第 3 步的後半段看線上是哪一版（開關不用關），再照第 4 步把其他的刪掉。
- **流量**：免費方案每天 100,000 次請求，頁面、圖、資料都算。超過的話網站會暫時打不開，台北早上 8 點重新計算。
