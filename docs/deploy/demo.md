# 公開示範站（Kevin 照著做）

Story 13.6、ADR-0086。這份帶你把示範站第一次公開，以及之後出事時怎麼馬上關掉。

**發現公開站有不該公開的東西：直接跳到「緊急下架」。**

最重要的一件事：**你看過之前，沒有任何「不用登入就打得開、而且有資料」的網址。** 所以順序是先放一個空的網站、鎖起來、
再放資料、你看過、最後才打開。每一步都照順序做，沒看到「應該看到」的就先停下來，把畫面貼給顧問。

- 整份大約 2～3 小時，可以分幾次做。第 11 步之前，隨時可以停，網站都還沒公開。
- 有三個地方：**Cloudflare 控制台**（瀏覽器）、**自己的電腦**（終端機，在 repo 的資料夾裡）、**主機**（SSH 視窗）。
- 主機上的指令寫在標「在主機的 SSH 視窗貼」的區塊，不要在自己的電腦上跑。
- `<…>` 是要你自己換掉的地方。這份檔是公開的，所以不寫網址、帳號與主機名稱；你也不要把它們寫進 repo、PR 或對話。
- Cloudflare 控制台常改版，按鈕的名字可能和這裡不同。找不到時不要猜，先看那一步的「找不到時」。

## 開始之前

- 這一輪的 PR 都合併了，main 上那一次 CI 是綠的。
- 主機照 `docs/deploy/trial-host.md` 部署好了，而且已經有發佈過的快照（每週更新成功過至少一次）。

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

## 第 6 步：放上空的網站（15 分鐘）

這時 bucket 是空的，網站打得開但沒有任何資料。

**在自己電腦的 repo 資料夾貼**（先切到和主機同一版的 main）：

```bash
cd web && npm ci && VITE_DEMO_DATA_BASE=/data/ npm run build:demo && cd ..
```

最後應該看到 `✓ built in …`。再確認沒有建錯：

```bash
grep -rl '/preview/' web/dist-demo || echo "沒有建錯"
```

應該看到 `沒有建錯`。印出檔名的話，是上一條漏了 `VITE_DEMO_DATA_BASE=/data/`，重做一次。

接著裝部署工具、登入、部署：

```bash
cd deploy/demo-worker && npm ci && ./node_modules/.bin/wrangler login
```

會打開瀏覽器，按允許。`npm ci` 提醒 install scripts 是正常的。

```bash
./node_modules/.bin/wrangler deploy && cd ../..
```

- **應該看到**：最後印出一個 `workers.dev` 結尾的網址。下面叫它「預設網址」，先記在自己的地方，不要寫進任何檔。
- 第一次用 Workers 的話，它會先請你取一個帳號的子網域名稱：不要用真名或學校的名字。
- 說找不到 bucket：第 1 步的名稱和 `wrangler.toml` 不一樣。

**馬上做第 7 步，中間不要停。**

## 第 7 步：鎖起來，只有你能登入（5 分鐘）

- **在哪裡做**：Cloudflare 控制台 → Workers & Pages → `research-radar-demo` → **Access** 分頁。
- **做什麼**：Protect this Worker behind Access → 選 **All traffic** → Authentication policy 選只有你自己的那一條 → Apply Access。
  - 可以選 `Cloudflare account`（帳號裡只有你一個人時），或之前替主機建的、只寫你自己信箱的那一條。
  - **不要選 `Email domain`**：填 `gmail.com` 的話，每個有 Gmail 的人都能登入。
- 這條規則管這個 Worker 的**每一個網址**，包括之後才綁的網域，所以第 10 步綁了網域也還不會公開。
- **應該看到**：開一個**無痕視窗**打開預設網址，看到的是 Cloudflare 的登入頁。再打開 `<預設網址>/data/manifest.json`，也要是
  登入頁。
- **找不到 Access 分頁時**：同一個 Worker → Settings → Domains & Routes → `workers.dev` 那一列，打開 Cloudflare Access。這種做法
  **只保護預設網址**，第 10 步一綁網域就是公開的：第 9 步一定要全部看完才綁，而且第 11 步就不用做了。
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
- 看到 `讀不到示範站的儲存空間` 或「儲存空間沒設好」：金鑰、端點或 bucket 填錯了，回第 3 步改，重建 worker 再排一次。
- 看到 `示範站沒有傳完公開站`：不用重跑，見最後面「傳到一半停下來」。
- **從這時候起，每週二清晨 04:13 會自動發佈一次。** 網站還鎖著，所以還沒有公開。

## 第 9 步：登入之後看一遍（30 分鐘）

先跑冒煙測試（自動檢查網站是不是好的；大約 1 分鐘）。它要借用你瀏覽器裡的登入憑證：

1. 用一般視窗打開預設網址，登入。
2. 打開開發者工具 → Application（Safari 叫 Storage）→ Cookies → 這個網址 → 複製 `CF_Authorization` 的值。
3. **在自己電腦的 repo 資料夾貼**，貼上剛才的值按 Enter（不會顯示，也不會留在指令紀錄裡）：

   ```bash
   read -rs RADAR_DEMO_SMOKE_COOKIE && export RADAR_DEMO_SMOKE_COOKIE
   ```

4. 把 `<預設網址>` 換掉再貼：

   ```bash
   ./deploy/demo-smoke.sh '<預設網址>'
   ```

- **應該看到**：每一行都是 `[過]`，最後是 `冒煙測試通過。`
- 說「被轉去 Cloudflare Access 的登入頁」：值貼錯或過期了，從第 1 點重來。

再用眼睛看一遍，每一項都要對：

- [ ] 首頁的數字，和冒煙測試印的論文篇數、有摘要、本週新增一樣；資料日期是最近一次每週更新。
- [ ] 論文清單、趨勢、涵蓋範圍三頁都打得開。
- [ ] 隨便打開三篇有完整內容的論文，看得到摘要與 AI 整理的內容。
- [ ] 打開冒煙測試最後印的那一篇（不公開內容的期刊），**只有書目與分類標籤**：沒有摘要、中文重點、研究模型。再從論文清單挑
      同一本期刊的另外兩篇看。
- [ ] 從頭到尾沒有看到任何人的姓名、信箱、上傳的 PDF 或問答紀錄。
- [ ] 每一頁的導覽列與頁尾連結都點一次。
- [ ] 用手機看一次首頁與論文清單。

**有任何一項不對**：不要往下做。把 `.env.radar` 的 `RADAR_DEMO_PUBLISH=true` 那一行刪掉，用第 8 步那一條重建 worker（應該看到
`開關： None`），把看到的告訴顧問。網站一直鎖著，所以沒有任何東西公開過。

## 第 10 步：綁上 demo 子網域（5 分鐘）

- **在哪裡做**：Cloudflare 控制台 → Workers & Pages → `research-radar-demo` → Settings → Domains & Routes。
- **做什麼**：Add → Custom Domain → 填 demo 子網域 → Add Custom Domain。
- **應該看到**：清單多一列。等幾分鐘憑證好了，用**無痕視窗**打開 `<示範站網址>`，**還是登入頁**。
- 無痕視窗直接看到網站：代表鎖沒有管到這個網域。先回同一頁把這個網域移除，再告訴顧問。
- 綁網域時 Cloudflare 會申請憑證，網域名稱會出現在任何人都查得到的憑證紀錄裡。這時候有人找到也只看得到登入頁。

登入之後，用 `<示範站網址>` 再跑一次第 9 步的冒煙測試。**憑證是跟著網址的，要重新複製一次**；然後把首頁、論文清單、一篇論文再看一眼。

## 第 11 步：公開（5 分鐘）

**這一步之後，任何人都看得到。** 第 9、10 步都沒問題才做。

- **在哪裡做**：Cloudflare 控制台 → Workers & Pages → `research-radar-demo` → Access 分頁。
- **做什麼**：把 All traffic 改成 **Previews only** → 套用。找不到可以改的地方，就把這條規則停用（Disable）：這個 Worker 沒有開預覽
  網址，效果一樣。
- **應該看到**：無痕視窗打開 `<示範站網址>`，不用登入就看得到首頁。預設網址這時也打得開，內容一樣。

對公開的網址再跑一次冒煙測試，這次不用登入憑證。**在自己電腦的 repo 資料夾貼**：

```bash
unset RADAR_DEMO_SMOKE_COOKIE; ./deploy/demo-smoke.sh '<示範站網址>'
```

應該看到 `冒煙測試通過。`最後用無痕視窗把每一頁的導覽列與頁尾連結再點一次。

## 第 12 步：練習退回上一版（15 分鐘）

出事時才第一次用會慌，所以現在先練一次。先看有哪幾版。**在主機的 SSH 視窗貼**：

```text
cd /opt/research-radar && docker compose exec -T db psql -U postgres -d radar -tAc "SELECT s.number || '-' || e.sequence, e.finished_at FROM demo_export e JOIN snapshot s ON s.id = e.snapshot_id WHERE e.status = 'succeeded' ORDER BY e.finished_at DESC LIMIT 5"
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

## 第 14 步：之後的狀態

- 開關開著，**每週二清晨 04:13 自動發佈**。成功會向 Healthchecks.io 報到，沒報到會寄信給你。
- **想暫停更新**：照「緊急下架」第 3 步關開關。網站停在最後一版，不會消失。
- 沒有「只手動發佈」這種模式：開關開著就是每週自動發佈，關著就是完全不發佈。

---

## 緊急下架

發現公開站有不該公開的東西時。**先做第 1 步，原因之後再查。**

### 1. 整站鎖起來（1 分鐘，最快，也最好復原）

Cloudflare 控制台 → Workers & Pages → `research-radar-demo` → Access 分頁 → 改回 **All traffic**（停用過的話，重新 Protect this Worker
behind Access）→ 套用。用無痕視窗打開示範站網址**和**預設網址，都要是登入頁。

找不到 Access 分頁時：Settings → Domains & Routes，**兩個都要關**：移除 demo 子網域，再把 `workers.dev` 那一列停用。只移除子網域的話，
預設網址還打得開。

到這裡訪客就看不到了，下面可以慢慢做。

### 2. 指回沒問題的一版（5 分鐘）

**開關還開著的時候做**，用第 12 步的兩條指令。每一版都有問題、沒有可以指回的，就跳過，改在第 4 步多刪一個檔。

### 3. 關掉開關（5 分鐘）

先確認沒有匯出正在跑。**在主機的 SSH 視窗貼**：

```text
cd /opt/research-radar && docker compose exec -T db psql -U postgres -d radar -tAc "SELECT count(*) FROM demo_export WHERE status IN ('queued', 'running')"
```

應該看到 `0`。不是 0 就等幾分鐘再看；等了一小時還不是 0，是停在一半，直接往下做，但修好之前都不要打開開關。

用 `nano` 刪掉 `RADAR_DEMO_PUBLISH=true` 那一行，再重建 worker。**在主機的 SSH 視窗貼**：

```text
cd /opt/research-radar && nano .env.radar && docker compose up -d --no-build --no-deps --force-recreate worker && docker compose exec -T worker python -c "import os; print('開關：', os.environ.get('RADAR_DEMO_PUBLISH'))"
```

應該看到 `開關： None`。

### 4. 刪掉有問題的檔（5 分鐘）

指回只是讓頁面不讀，有問題的檔還在，知道路徑的人拿得到。Cloudflare 控制台 → R2 → `research-radar-demo` → 勾 View prefixes as
directories → 進 `data/`，把**每一個**有問題的 `<匯出編號>/` 資料夾刪掉。同樣的問題可能好幾版都有，不確定就把舊的都刪掉，
只留現在指著的那一版。

第 2 步沒有可以指回的：連 `data/manifest.json` 一起刪。網站會變成沒有資料，不會壞。

### 5. 確認真的不見了（2 分鐘）

開一個新的**無痕視窗**、登入，打開 `<示範站網址>/data/<刪掉的編號>/home.json`，應該看到 `{"error":"not_found"}`。不要用平常的視窗看：
它可能拿自己存過的那一份給你看。

### 6. 修好之後

查清楚原因、修好、換版，再從第 8 步開始重做一次（打開開關、匯出、登入看過、最後才公開）。

### 為什麼是這個順序

- **先鎖**：只要一個開關，全部的網址一起關，馬上有效。
- **先指回、再關開關**：開關關著時，指回只換主機上的那一份，碰不到公開站。
- **關了開關才刪檔**：開關還開著的話，下一次匯出會再放上去。只刪 `manifest.json` 也一樣，會被當成第一次發佈、重新上線。

### 收不回來的部分

- **已經下載過的人，瀏覽器裡還有一份。** 帶編號的資料檔標成可以留一年，這是為了讓網站快，沒有辦法從外面清掉。
- Cloudflare 那一層**沒有**存這些回應（那個功能要另外打開，這個 Worker 沒有開），所以不用去清快取。

---

## 之後每次重新部署前端

前端改版（或換版說明寫要重新部署）時：

1. 切到和主機同一版的 main，照第 6 步建置、確認「沒有建錯」、`wrangler deploy`。
2. 到控制台看一眼兩個地方，因為 Cloudflare 的文件沒有寫清楚部署會不會動到它們：
   - Settings → Domains & Routes：demo 子網域還在。
   - Access 分頁：和部署前一樣（公開之後是 Previews only 或停用；下架中要是 All traffic）。
3. 跑一次第 11 步的冒煙測試。

部署前端不會動到資料；發佈資料也不用重新部署前端。

## 其他要知道的

- **傳到一半停下來**：訪客看到的還是完整的上一版。那一筆會停在「執行中」，約 6 小時後 worker 自己接手傳完，不用管它。這段
  時間同一個快照不能再匯出一次。
- **金鑰能讀、不能寫**：開始之前看不出來，會停在傳第一個檔。換成對的金鑰、重建 worker，等它接手。
- **開關關著時的「成功」，不代表公開站更新過**：那只是主機上的資料夾寫好了。公開站是哪一版，看冒煙測試印的 `匯出編號`。
- **資料庫還原成較舊的備份之後**：新匯出的編號可能比公開站上的小，每次都會被記成「被取代」，公開站不更新，直到編號追過去。
  急著更新就用第 12 步的 `--point-to`。
- **同時只能有一台主機開著開關**：搬主機時，先關掉舊主機的開關，再打開新的。兩台一起發佈會互相刪掉對方的檔。
- **出版社加進排除清單之後**：重新匯出只換新的一版，舊的幾版還在 bucket 裡。要立刻撤掉，照「緊急下架」第 4 步刪掉舊的。
- **流量**：免費方案每天 100,000 次請求，頁面、圖、資料都算。超過的話網站會暫時打不開，台北早上 8 點重新計算。
