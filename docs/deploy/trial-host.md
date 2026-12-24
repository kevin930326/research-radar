# 第一次部署到 Oracle 試用主機（Kevin 照著貼）

Story 3.19、ADR-0070。這份給 Kevin 在試用主機上**照順序一條一條貼**。每一步寫了「預期看到」與
「不對的話」。不對的時候先停下來，把畫面貼給顧問，不要自己往下做。

- 主機上原本的 k3s（GROBID、k3s 裡的 PostgreSQL、每天的備份）**完全不動**：不停、不縮、不改、不刪
  （Kevin 2026-12-06 選「並存」）。這份裡碰到 k3s 的指令都是唯讀的。
- 這份不寫主機名稱、IP、email 或任何秘密的值。`<…>` 是要 Kevin 自己換掉的地方；秘密只放進主機上
  權限 600 的檔，不貼到任何地方（包括對話）。
- 「在主機上」的指令用 SSH 連進主機後貼；「在 Mac 上」的指令在 Mac 的終端機貼。
- 部署目錄固定是 `/opt/research-radar`，compose 檔在主機上叫 `/opt/research-radar/compose.yaml`
  （repo 裡是 `deploy/compose.trial.yaml`）。`deploy/crontab` 用的也是這個路徑。

## 開始之前

- Story 3.19 的 PR（`feat/trial-deploy`）已經合併，而且合併後 main 上那一次 CI 是綠的（綠的才有推到
  GHCR 的映像）。下面的 `<部署的 SHA>` 就是那一次的 40 碼 commit SHA。在 Mac 上查：

  ```sh
  gh run list -R kevin930326/research-radar --branch main --workflow CI --limit 1 --json headSha,conclusion
  ```

  預期看到：`"conclusion":"success"`，`headSha` 是 40 碼。不是 success 就先不要部署。

---

## 第 1 步：確認時區（在主機上）

```sh
timedatectl
```

- 預期看到：`Time zone: Etc/UTC (UTC, +0000)`。
- 不對的話：**不要改主機的時區**（k3s 的備份排程也照它跑）。停下來告訴顧問：`deploy/crontab` 的每週
  更新那一行要先改，才能在第 10 步裝 crontab。這一步是唯讀的，沒有要退回的東西。

## 第 2 步：裝 Docker（在主機上）

用 **Docker 官方的 apt 套件庫**，不用 Ubuntu 自己的 `docker.io`。理由：compose 檔用到 `format: raw`，
要 Docker Compose 2.30 以上（ADR-0024）；Ubuntu 套件庫的版本跟著 Ubuntu 的更新節奏，常常比較舊，
Docker 官方套件庫直接給新版。不用 `curl … | sh` 的安裝腳本。

### 2-1 先記下裝之前的狀態（唯讀，給第 3 步對照）

```sh
sudo k3s kubectl get pods -A -o wide > ~/k3s-pods-before.txt && cat ~/k3s-pods-before.txt
```

預期看到：`kube-system` 的 coredns、local-path-provisioner、metrics-server 與 `research-radar` 的
grobid、`postgres-0` 都是 `Running`（備份的 Job 是 `Completed`）。

```sh
sudo iptables -S FORWARD > ~/forward-before.txt && head -3 ~/forward-before.txt
```

預期看到：第一行是 `-P FORWARD ACCEPT` 或 `-P FORWARD DROP`。記住是哪一個，第 3 步退回時要用。

```sh
sudo k3s kubectl -n research-radar get svc
```

預期看到：grobid（8070）與 postgres（5432）兩個 `ClusterIP`。把兩個 `CLUSTER-IP` 抄下來（第 3 步用）。

```sh
ip -4 -o route | awk '{for (i = 1; i <= NF; i++) if ($i ~ /^[0-9]+\./) {print $i; break}}' | python3 -c 'import ipaddress, sys; new = [ipaddress.ip_network(n) for n in ("172.31.250.0/24", "172.17.0.0/16")]; hits = [r.strip() for r in sys.stdin if r.strip() and any(ipaddress.ip_network(r.strip(), strict=False).overlaps(n) for n in new)]; print("重疊：" + " ".join(hits) if hits else "沒有重疊")'
```

預期看到：`沒有重疊`（compose 檔固定用 `172.31.250.0/24`，Docker 預設的 `docker0` 用 `172.17.0.0/16`；
`172.31.0.0/16` 這種涵蓋它們的大網段也會算進去）。
有重疊就停下來告訴顧問。

### 2-2 加 Docker 的套件庫

```sh
sudo apt-get update
```

預期看到：最後是 `Reading package lists... Done`，沒有 `E:` 開頭的錯誤。

```sh
sudo apt-get install -y ca-certificates curl
```

預期看到：`ca-certificates is already the newest version` 之類，沒有錯誤。

```sh
sudo install -m 0755 -d /etc/apt/keyrings
```

預期看到：沒有輸出。

```sh
sudo curl -fsSL https://download.docker.com/linux/ubuntu/gpg -o /etc/apt/keyrings/docker.asc
```

預期看到：沒有輸出（這是下載簽章金鑰的檔案，不是執行腳本）。

```sh
gpg --show-keys /etc/apt/keyrings/docker.asc
```

- 預期看到：指紋 `9DC8 5822 9FC7 DD38 854A  E2D8 8D81 803C 0EBF CD88`，名稱是 Docker Release (CE deb)。
- 不對的話：指紋不一樣就**停下來**，刪掉這個檔（`sudo rm /etc/apt/keyrings/docker.asc`），告訴顧問。

```sh
sudo chmod a+r /etc/apt/keyrings/docker.asc
```

預期看到：沒有輸出。

```sh
sudo tee /etc/apt/sources.list.d/docker.sources > /dev/null <<EOF
Types: deb
URIs: https://download.docker.com/linux/ubuntu
Suites: $(. /etc/os-release && echo "${UBUNTU_CODENAME:-$VERSION_CODENAME}")
Components: stable
Signed-By: /etc/apt/keyrings/docker.asc
EOF
```

預期看到：沒有輸出。`cat /etc/apt/sources.list.d/docker.sources` 的 `Suites:` 是 `noble`。

```sh
sudo apt-get update
```

預期看到：多一行 `download.docker.com`，沒有 `NO_PUBKEY` 或 `E:` 的錯誤。

### 2-3 安裝

```sh
sudo apt-get install -y docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin
```

預期看到：最後沒有錯誤。Docker 裝完會自己啟動。

```sh
docker compose version
```

- 預期看到：`Docker Compose version v2.30` 以上（或 v5 之類更新的版本）。
- 不對的話：比 2.30 舊就停下來告訴顧問。

```sh
sudo usermod -aG docker "$USER"
```

預期看到：沒有輸出。**登出 SSH 再重新登入**才會生效；之後 `docker ps` 不用 sudo。
注意：在 `docker` 群組裡等於有 root 的權限，只把 Kevin 自己的帳號加進去。

- 第 2 步整個要退回（Docker 不要了）：先 `sudo systemctl disable --now docker.socket docker`，
  `sudo gpasswd -d "$USER" docker`，再
  `sudo apt-get remove -y docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin`，
  再 `sudo rm /etc/apt/sources.list.d/docker.sources /etc/apt/keyrings/docker.asc`。然後做第 3 步的
  「不對的話」把 FORWARD 規則改回來。

## 第 3 步：裝完馬上確認 k3s 沒受影響（在主機上，全部唯讀）

Docker 啟動時會改 iptables 的 FORWARD 規則（已知風險），可能讓 k3s 的 Pod 之間連不通。

```sh
sudo k3s kubectl get pods -A -o wide
```

預期看到：和 `~/k3s-pods-before.txt` 一樣都是 `Running`／`Completed`，`RESTARTS` 沒有變多。

```sh
curl -s -o /dev/null -w '%{http_code}\n' --max-time 5 http://<grobid 的 CLUSTER-IP>:8070/api/isalive
```

預期看到：`200`。

```sh
timeout 5 bash -c '</dev/tcp/<postgres 的 CLUSTER-IP>/5432' && echo 連得到
```

預期看到：`連得到`。

```sh
sudo k3s kubectl -n research-radar exec postgres-0 -- getent hosts grobid
```

預期看到：一行 IP 加 `grobid…`（Pod 裡查得到別的服務，表示 Pod 之間的網路與 DNS 還通）。
這個指令只在 Pod 裡查一次名稱，不改 k3s 的任何設定。

```sh
sudo iptables -S FORWARD | head -3
```

預期看到：第一行可能從 `ACCEPT` 變成 `-P FORWARD DROP`（Docker 改的）。上面四項都正常就沒關係。

- 不對的話（Pod 不是 Running、GROBID 或 postgres 連不到、`getent` 查不到）：
  1. 停掉 Docker，而且重開機也不自己起來：`sudo systemctl disable --now docker.socket docker`
  2. `~/forward-before.txt` 第一行原本是 `-P FORWARD ACCEPT` 的話，改回來：`sudo iptables -P FORWARD ACCEPT`
  3. 重做上面四項確認。
  - **不要重開機、不要動 k3s**（不要 restart、不要刪 Pod）。做完把畫面貼給顧問。
- 隔天早上再看一次 k3s 每天的備份有沒有成功：`sudo k3s kubectl -n research-radar get jobs`，最新的一筆是
  `Complete`。

## 第 4 步：建部署目錄、放檔案（在主機上）

做法：從 GitHub 直接下載 `<部署的 SHA>` 那一版的幾個部署檔（repo 是公開的），不把整個 repo 與 `.git`
放上主機。網址裡寫死 SHA，所以拿到的就是那一版。

```sh
sudo install -d -o "$USER" -g "$USER" -m 750 /opt/research-radar
```

預期看到：沒有輸出。`ls -ld /opt/research-radar` 的擁有者是 Kevin 的帳號、權限 `drwxr-x---`。

```sh
cd /opt/research-radar && mkdir -p db-init db-init-trial
```

預期看到：沒有輸出。

```sh
SHA=<部署的 SHA>
```

預期看到：沒有輸出（SHA 不是秘密，只是版本號）。之後每一條都在同一個 SSH 視窗裡貼。

```sh
ok=1; for f in compose.trial.yaml release.sh smoke.sh crontab trial.env.example db-init/10-roles.sql db-init/20-extensions.sql db-init-trial/05-check-passwords.sh db-init-trial/30-role-passwords.sql; do curl -q -fsSL -o "$f" "https://raw.githubusercontent.com/kevin930326/research-radar/$SHA/deploy/$f" || { echo "下載失敗：$f"; ok=0; }; done; [ "$ok" = 1 ] && echo 全部下載成功
```

預期看到：`全部下載成功`。有「下載失敗」就重貼這一條（第一次部署，目錄裡還沒有別的東西）。

```sh
mv compose.trial.yaml compose.yaml && chmod 755 release.sh smoke.sh && ls -lR
```

預期看到：`compose.yaml`、`release.sh`（`-rwxr-xr-x`）、`smoke.sh`、`crontab`、`trial.env.example`、
`db-init/` 兩個 `.sql`、`db-init-trial/` 的 `05-check-passwords.sh` 與 `30-role-passwords.sql`。

```sh
printf 'RADAR_IMAGE_TAG=%s\n' "$SHA" > .env && cat .env
```

預期看到：`RADAR_IMAGE_TAG=` 加 40 碼 SHA。這個 `.env` 只放版本號，沒有秘密；之後由 `release.sh` 更新。

### 4-1 能不能拉到映像（GHCR）

GHCR 上 `kevin930326/research-radar` 這個套件已由 Kevin 改成公開（ADR-0070），主機不用登入，直接做下一條。
（2026-12-06 查到時是私有的。之後萬一改回私有，才需要下面的「主機登入」。）

- **主機登入 GHCR（只在套件是私有時）**：在 GitHub 建一把只有 `read:packages` 權限、有到期日的 token，在主機上：

  ```sh
  read -rs GHCR_TOKEN && printf '%s' "$GHCR_TOKEN" | docker login ghcr.io -u kevin930326 --password-stdin; unset GHCR_TOKEN
  ```

  預期看到：（貼上 token 時不會顯示）`Login Succeeded`。token 會存在 `~/.docker/config.json`。

```sh
docker pull "ghcr.io/kevin930326/research-radar:$SHA" && docker image inspect --format '{{.Architecture}}' "ghcr.io/kevin930326/research-radar:$SHA"
```

- 預期看到：下載完，最後一行 `arm64`。
- 不對的話：`denied` 或 `unauthorized` 表示套件不是公開的（照上面「主機登入」做，或請 Kevin 改回公開）；`manifest unknown` 表示那個 SHA 的 CI
  沒有推映像（回到「開始之前」重查）。
- 第 4 步要退回：`rm -r /opt/research-radar` 底下這一步放的檔（目錄裡還沒有任何資料），
  `docker image rm "ghcr.io/kevin930326/research-radar:$SHA"`。

## 第 5 步：建放秘密的檔（在主機上）

四個檔、每個變數去哪裡拿，見 `/opt/research-radar/trial.env.example`（只有名稱，值是空的）。
**用編輯器寫，不要用 `echo` 寫值**（會留在 shell 歷史；下面「另一種寫法」的指令裡不寫值，不受這條限制）。值不加引號、同一行不寫註解；只有 `.env.migrate`
的值要用單引號包起來。

```sh
cd /opt/research-radar && for f in .env.db .env.radar .env.cloudflared .env.migrate; do [ -e "$f" ] || install -m 600 /dev/null "$f"; done && chmod 600 .env.db .env.radar .env.cloudflared .env.migrate && ls -l .env.*
```

預期看到：四個檔都是 `-rw-------`、擁有者是 Kevin 的帳號。第一次大小是 0；重貼這一條時，已經有的檔**不會被清空**
（只建立還沒有的檔）。

密碼與連線字串有兩種寫法，擇一：照下面用 `nano` 手抄，或用後面「另一種寫法（選填）」的兩條指令直接寫進檔、
不經畫面。

```sh
openssl rand -hex 32
```

預期看到：一行 64 個字元。**跑三次**，分別當 `POSTGRES_PASSWORD`、`RADAR_OWNER_PASSWORD`、
`RADAR_APP_PASSWORD`（畫面上的輸出不會進 shell 歷史；寫進檔之後就不用再留著）。

```sh
nano .env.db
```

寫三行：`POSTGRES_PASSWORD=…`、`RADAR_OWNER_PASSWORD=…`、`RADAR_APP_PASSWORD=…`。

```sh
nano .env.migrate
```

寫一行：`RADAR_MIGRATION_DATABASE_URL='postgresql://radar_owner:<RADAR_OWNER_PASSWORD 的值>@db:5432/radar'`

```sh
nano .env.radar
```

先寫 `DATABASE_URL=postgresql://radar_app:<RADAR_APP_PASSWORD 的值>@db:5432/radar`、`RADAR_ADMIN_EMAIL`
（Kevin 自己的 email，小寫；和第 6 步 Access 政策裡填的是同一個）、OpenAlex、Anthropic、Workers AI、age 公鑰
（和 Mac 的 `.env.radar` 同一組）。
Access 的兩個值、`RADAR_SITE_ORIGIN`、R2 的五個值，等第 6 步拿到再補。`.env.cloudflared` 也等第 6 步。
`RADAR_ENVIRONMENT` 不用寫（api 的 compose 已經設成 `trial`）；要寫的話值只能是空的、`trial` 或 `production`，
不加引號。值認不得時 worker 與所有 `radar` 指令（含排程的 `radar enqueue`）都會失敗（ADR-0079）。

### 另一種寫法（選填）：不經畫面產生密碼

用這個寫法就跳過上面的 `openssl rand` 與三個 `nano`。密碼只放在括號裡那個子 shell 的變數裡，不顯示、不出現在
指令列，所以不會進 shell 歷史；括號結束變數就消失。四個檔要先照本步第一條建好（權限 600）。

```sh
cd /opt/research-radar && ( umask 077; if [ -s .env.db ] || [ -s .env.migrate ] || grep -q '^DATABASE_URL=' .env.radar; then echo "已經有值，什麼都沒寫"; exit 1; fi; pg=$(openssl rand -hex 32) && owner=$(openssl rand -hex 32) && app=$(openssl rand -hex 32) && printf 'POSTGRES_PASSWORD=%s\nRADAR_OWNER_PASSWORD=%s\nRADAR_APP_PASSWORD=%s\n' "$pg" "$owner" "$app" > .env.db && printf "RADAR_MIGRATION_DATABASE_URL='postgresql://radar_owner:%s@db:5432/radar'\n" "$owner" > .env.migrate && { [ ! -s .env.radar ] || [ -z "$(tail -c 1 .env.radar)" ] || echo >> .env.radar; } && printf 'DATABASE_URL=postgresql://radar_app:%s@db:5432/radar\n' "$app" >> .env.radar && echo "寫好了：.env.db 三個密碼、.env.migrate、.env.radar 的 DATABASE_URL" )
```

- 預期看到：`寫好了：…`。`.env.db` 寫三個密碼；`.env.migrate` 與 `.env.radar` 的 `DATABASE_URL` 用同一組密碼
  組好連線字串。
- 看到 `已經有值，什麼都沒寫`：`.env.db`、`.env.migrate` 已經有內容，或 `.env.radar` 已經有 `DATABASE_URL`。
  這條只在檔還是空的時候寫，不會蓋掉已有的值；要重來先問顧問。

其他值用不顯示的提示一個一個輸入，附加到 `.env.radar` 的最後：

```sh
cd /opt/research-radar && ( umask 077; for name in RADAR_ADMIN_EMAIL RADAR_OPENALEX_API_KEY RADAR_ANTHROPIC_API_KEY RADAR_CLOUDFLARE_ACCOUNT_ID RADAR_CLOUDFLARE_API_TOKEN RADAR_BACKUP_AGE_RECIPIENT; do if grep -q "^$name=." .env.radar; then echo "$name 已經有了，跳過"; elif grep -q "^$name=" .env.radar; then echo "$name 那一行的值是空的，用 nano .env.radar 補"; else read -r -s -p "$name（不會顯示；沒有就直接按 Enter）：" value; echo; [ -z "$value" ] || { { [ ! -s .env.radar ] || [ -z "$(tail -c 1 .env.radar)" ] || echo >> .env.radar; } && printf '%s=%s\n' "$name" "$value" >> .env.radar; }; fi; done )
```

- 預期看到：每個名稱問一次，貼上值按 Enter（畫面不顯示）。已經有值的名稱印 `… 已經有了，跳過`；有這一行
  但值是空的，印 `… 那一行的值是空的，用 nano .env.radar 補`；直接按 Enter 的不寫（之後重貼這一條會再問）。
  `RADAR_ADMIN_EMAIL` 用小寫。
- 第 6 步拿到的值也可以用同一條：把 `for name in` 後面的名稱整串換成
  `RADAR_ACCESS_TEAM_DOMAIN RADAR_ACCESS_AUDIENCE RADAR_SITE_ORIGIN RADAR_OBJECT_STORE_ENDPOINT_URL RADAR_OBJECT_STORE_REGION RADAR_OBJECT_STORE_BUCKET RADAR_OBJECT_STORE_ACCESS_KEY_ID RADAR_OBJECT_STORE_SECRET_ACCESS_KEY`
  （`TUNNEL_TOKEN` 放在另一個檔 `.env.cloudflared`，照第 6 步用 `nano` 寫）。
- 貼錯了：用 `nano .env.radar` 改那一行。

- 檢查（只印名稱與值的長度，不印值）：

  ```sh
  awk -F= '/^#/ || !NF {next} $1 ~ /^[A-Z][A-Z0-9_]*$/ && /=/ {print FILENAME, $1, length($0) - length($1) - 1; next} {print FILENAME, "第 " FNR " 行格式不對"}' .env.db .env.radar .env.migrate
  ```

  - 預期看到：每個名稱後面的數字都不是 0；`.env.db` 三個都是 64；`RADAR_BACKUP_AGE_RECIPIENT` 是 62（長很多、
    `age1pq` 開頭的是後量子版的公鑰，程式不收，api 起不來；照 `migrate-mac-to-trial.md` 事前準備第 1 點重產一般版）。
    不用的選填名稱整行刪掉。六個心跳網址（`RADAR_HEARTBEAT_URL_…`）是**必填**，少一個 `release.sh` 就不換版：
    照下面「設定心跳監看」拿到網址再補。
  - 出現「格式不對」：那一行貼錯了（可能是單獨貼了一個值），用 `nano` 修掉。這個檢查不會印出那一行的內容。
- 寫錯了：重開 `nano` 改就好，這一步還沒有任何程式讀這些檔。

## 第 6 步：**等 Kevin 操作**：Cloudflare 後台（在瀏覽器）

程式不建立也不修改任何雲端設定（AD-29），這一步全部由 Kevin 在 Cloudflare 後台手動做。選單名稱可能
和這裡寫的略有不同。抄回來的值只填進主機的檔，不貼到任何地方。

1. **Tunnel**：Zero Trust → Networks → Tunnels → Create a tunnel → 選 Cloudflared → 名稱例如
   `radar-trial` → 環境選 Docker。畫面上的指令裡 `--token` 後面那一長串就是 token：
   - 抄進主機的 `.env.cloudflared`：一行 `TUNNEL_TOKEN=<token>`。
   - **不要**照畫面跑它給的 `docker run` 指令（我們用 compose 起）。
2. **公開的主機名稱**：Networking → Tunnels → 這個 Tunnel → Routes（以前的後台叫 Public Hostname）→ 新增
   一條：子網域＋網域 → Service URL 填完整的 `http://api:8000`。這個網址就是之後的 `https://<公開的主機名稱>`。
3. **Access（只放行 Kevin）**：
   - 登入方式用哪一種都可以（One-time PIN、Cloudflare 帳號、Google……）：程式只驗 Access 簽的憑證與裡面的
     email，不分登入方式（Kevin 2026-12-07 用 One-time PIN／Cloudflare 帳號登入，一樣通）。
   - **重點是政策**：Access → Applications → Add an application → Self-hosted → 網域填第 2 點的主機名稱 → Policy：
     Action `Allow`，Include 選 `Emails`，**只填 Kevin 自己的 email** → 存檔。
   - 抄回：這個 Application 的 **Application Audience (AUD) Tag** → `.env.radar` 的 `RADAR_ACCESS_AUDIENCE`；
     **team 網域**（Settings → Custom Pages 或 General 裡的 `<team>.cloudflareaccess.com`）→
     `RADAR_ACCESS_TEAM_DOMAIN`（不含 `https://`）；`RADAR_SITE_ORIGIN=https://<公開的主機名稱>`。
4. **R2（AR-50）**：R2 → Create bucket → 試用用的 bucket（例如 `radar-trial`）→ 設 lifecycle：`tmp/` 1 天、
   沒完成的分段上傳 1 天、`backup/` 30 天。**上傳 PDF 上線前一定要確認這兩條（`tmp/` 1 天、沒完成的分段上傳
   1 天）已經設好**：這是「沒勾聲明的 PDF 一定會消失」的第 3 道防線（ADR-0013「三道防線」；第 2 道是 Story 6.6
   的 `purge-tmp`，整台主機掛了時只剩這一道）。程式不改雲端設定，只有 Kevin 在後台設（Story 6.6）。→ Manage R2 API Tokens → Create API token → 權限
   Object Read & Write、只限這個 bucket。抄回 `.env.radar`：
   `RADAR_OBJECT_STORE_ENDPOINT_URL=https://<account id>.r2.cloudflarestorage.com`、
   `RADAR_OBJECT_STORE_REGION=auto`、`RADAR_OBJECT_STORE_BUCKET=<bucket 名稱>`、Access Key ID、Secret Access Key。

做完再跑一次第 5 步的 `awk` 檢查（加上 `.env.cloudflared`），每個名稱的長度都不是 0。

- 不對的話：Cloudflare 後台的設定可以隨時改；改了值就重新編輯主機上的檔。

## 第 7 步：只起 db，確認角色、密碼、擴充套件（在主機上）

```sh
cd /opt/research-radar && docker compose up -d --wait db
```

- 預期看到：`Container radar-trial-db-1  Healthy`（第一次初始化通常一分鐘內；最多等大約 3 分半才會報錯）。
- 不對的話（報錯、不是 Healthy）：看 `docker compose logs --tail 30 db`。看到
  `POSTGRES_PASSWORD、RADAR_OWNER_PASSWORD、RADAR_APP_PASSWORD 都要設` 就是 `.env.db` 少了、太短、前後有空白，
  或三個密碼有重複；健康檢查要兩個角色都有密碼才算健康，所以初始化只做一半時會一直不健康。這時照下面
  「第一次初始化失敗時」做，**不要直接刪資料卷**。

### 第一次初始化失敗時（只有這種情況）

PostgreSQL 映像的初始化只在資料卷是空的時候跑一次；失敗後要讓它重跑，只能刪掉這個資料卷。**先確認它真的是
這一次剛建、從來沒有還原過資料**，下面五條都對才刪；任何一條不對就停下來找顧問。

```sh
docker inspect --format '{{range .Mounts}}{{if eq .Destination "/var/lib/postgresql"}}{{.Name}}{{end}}{{end}}' "$(docker compose ps -a -q db)"
```

預期看到：`radar-trial_db-data`（db 容器實際掛的就是下面要查、要刪的那一個資料卷）。不是就停。

```sh
docker volume inspect --format '{{.CreatedAt}}' radar-trial_db-data
```

預期看到：今天、幾分鐘前的時間（UTC），也就是這次第 7 步才建的。不是就停。

```sh
docker compose exec db psql -U postgres -d postgres -tAc "SELECT string_agg(datname, ',' ORDER BY datname) FROM pg_database WHERE NOT datistemplate"
```

（會問 postgres 的密碼。）預期看到：`postgres,radar`。多了別的資料庫就停。

```sh
docker compose exec db psql -U postgres -d radar -tAc "SELECT count(*) FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace WHERE n.nspname NOT IN ('pg_catalog', 'information_schema') AND n.nspname NOT LIKE 'pg_toast%'"
```

預期看到：`0`（radar 裡沒有任何資料表、檢視、序列、索引；vector 與 pg_trgm 不建這類物件；第 8 步的還原會建出幾十張表）。
不是 0 就停：**資料庫裡已經有資料，絕對不要刪**。

```sh
docker compose exec db psql -U postgres -d postgres -tAc "SELECT count(*) FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace WHERE n.nspname NOT IN ('pg_catalog', 'information_schema') AND n.nspname NOT LIKE 'pg_toast%'"
```

預期看到：`0`（postgres 這個資料庫裡也沒有任何人建的東西）。不是 0 就停，不要刪。

五條都對、而且第 8 步還沒做過，Kevin 自己決定要刪，才貼：

```sh
docker compose rm -sf db && docker volume rm radar-trial_db-data
```

改好 `.env.db` 之後回到第 7 步第一條重來。

```sh
docker compose exec db psql -U postgres -d radar -c '\du' -c '\dx' -c "SELECT rolname, rolpassword IS NOT NULL AS has_password FROM pg_authid WHERE rolname IN ('postgres', 'radar_owner', 'radar_app') ORDER BY 1" -c 'SELECT type, user_name, auth_method FROM pg_hba_file_rules'
```

（會問 `Password for user postgres:`，貼上 `POSTGRES_PASSWORD` 的值，不會顯示。）

- 預期看到：
  - `\du` 有 `radar_app`、`radar_owner`、`postgres`；
  - `\dx` 有 `vector`（0.8.7）與 `pg_trgm`；
  - 三個角色的 `has_password` 都是 `t`；
  - `pg_hba_file_rules` 的 `auth_method` 全部是 `scram-sha-256`，**沒有 `trust`**。
- 不對的話：停下來貼給顧問（還沒有資料，可以照上面的方式重建）。

```sh
docker compose ps --format '{{.Name}} {{.Ports}}'
```

預期看到：`radar-trial-db-1 5432/tcp`。只有 `5432/tcp`、沒有 `0.0.0.0:` 或 `->`，表示沒有對主機開埠。

compose 的網路這時才建立，所以**再做一次第 3 步的四項 k3s 確認**（Pod、GROBID、postgres、`getent`）。
不對的話照第 3 步的「不對的話」做（先 `docker compose stop db`）。

## 第 8 步：搬家（Mac → 試用主機）

照 `docs/deploy/migrate-mac-to-trial.md` 做，裡面的部署目錄已經寫成 `/opt/research-radar`；`<試用主機>`
是 Kevin 自己 SSH 設定裡的主機別名。補充：

- 那份「事前準備」第 2 步（建資料庫、兩個角色、兩個擴充套件）就是上面第 7 步，已經做完。
  **不要先跑 `radar migrate`**。
- 那份第 3 步的 `~/radar-restore.env` 內容和 `.env.migrate` 一樣，可以直接複製：
  `install -m 600 /opt/research-radar/.env.migrate ~/radar-restore.env`（第 5 步最後照那份的說明刪掉）。
- 那份第 4 步執行時，api、worker 都還沒起（第 7 步只起了 db），符合「沒有別的程式連著」。
- 那份第 6 步的 `radar migrate`，由下面第 10 步的 `release.sh` 做；第 7 步（`raw/` 複製到 R2）照做；
  第 8 步（確認）在第 10 步之後做；第 9 步（Mac 刪真實資料）**要等試用主機第一次每晚備份成功、而且
  還原演練過一次才做**（見那份第 9 步、下面「設定心跳監看」；ADR-0073），第 10 步通過還不夠。

## 第 9 步：建管理者（在主機上）

email 不寫進 repo。這裡用不顯示的提示輸入一次、放在這個 SSH 視窗的變數裡，不會留在 shell 歷史；
執行下面兩條時會以參數傳給 `docker compose run`，那幾秒主機上的 `ps` 與臨時容器的設定看得到，和
`.env.radar` 裡的 `RADAR_ADMIN_EMAIL` 是同一份。

```sh
cd /opt/research-radar && read -r -s -p "Kevin 的 email（不會顯示）：" ADMIN_EMAIL && echo
```

預期看到：提示出現，貼上 email 按 Enter，畫面不顯示 email。

```sh
docker compose run --rm api radar members allow "$ADMIN_EMAIL" --name <顯示名稱>
```

預期看到：`已加入允許名單：成員 ID …`（不會印 email）。

```sh
docker compose run --rm api radar members set-admin "$ADMIN_EMAIL"
```

- 預期看到：成功的訊息（不會印 email）。

```sh
unset ADMIN_EMAIL
```

- 預期看到：沒有輸出。
- 不對的話：email 打錯就再 `allow` 一次正確的；打錯的那一位之後由顧問列為要處理的事，不要自己動資料庫。

## 第 10 步：起全部、裝 crontab、冒煙測試（在主機上）

```sh
cd /opt/research-radar && ./release.sh "$SHA"
```

- 預期看到：第 1～8 步依序跑完，最後 `換版完成：<SHA> → <SHA>`（第 4 步已經把同一個 SHA 寫進 `.env`，
  所以前後一樣）。第 4 步的 `radar migrate` 應該是
  「沒有要做的遷移」（剛還原的結構已經是最新的）。
- 不對的話：畫面會寫「停在第幾步」。資料庫不會被自動退回。把那段畫面貼給顧問；要先把服務停掉就
  `docker compose stop api worker cloudflared`（不要 `down`，db 不要停）。

```sh
crontab -l
```

- 預期看到：`no crontab for <帳號>`。
- 不對的話：已經有別的排程時，不要做下一條（會整份蓋掉），先告訴顧問。

```sh
crontab /opt/research-radar/crontab && crontab -l | grep --invert-match -e '^#' -e '^[[:space:]]*$' | grep -c 'radar enqueue'
```

- 預期看到：`6`（sweep、weekly-update、poll-batches、purge-tmp、backup、demo-export；先去掉註解與空行再數，和 `smoke.sh`
  第 5 段的比法一樣；直接數會把註解裡的 `radar enqueue` 也算進去，印 `8`）。
- 要退回：`crontab -r`（只有這六行，刪掉就回到沒有排程）。
- 每一行的輸出都接到系統日誌（`logger -t radar-cron`），看法見下面「設定心跳監看」的「排程的紀錄」。

等到**下一次 sweep 跑過之後**（sweep 在每小時的 5、20、35、50 分啟動；例如 10:20 過了一兩分鐘），在瀏覽器打開 `https://<公開的主機名稱>`，登入
Access，然後在開發者工具 → Application（或「儲存空間」）→ Cookies 找到 `CF_Authorization`，複製它的值。

```sh
./smoke.sh https://<公開的主機名稱>
```

（會問 cookie，貼上時不會顯示。網址要和 `.env.radar` 的 `RADAR_SITE_ORIGIN` 一字不差，不然腳本直接停下，
避免把 cookie 送到別的主機。）

- 預期看到：每一項都是 `[過]`，最後 `冒煙測試通過。`；第 6 段印出 api、worker 的記憶體，例如
  `radar-trial-api-1 120MiB / 300MiB`。**把這兩行抄下來**（收尾的 PR 寫回 ADR-0003）。
- 不對的話：把標「沒過」的那幾行貼給顧問。

最後在瀏覽器裡：用假登入進去，打開論文頁、找論文、資料涵蓋範圍、我的文獻庫，看得到真實資料
（也就是 `migrate-mac-to-trial.md` 第 8 步）。

## 第 11 步：NFR-18 檢查表與「外面連不連得到」

### NFR-18（AR-58 的九項）

| # | 項目 | 怎麼確認 |
|---|---|---|
| 1 | 設定只從環境變數讀，經 `radar/config.py` | compose 檔只用 `environment` 與 `env_file`；架構測試 `tests/arch/test_env_access.py` 守著 |
| 2 | api、worker 無狀態，重啟不掉資料 | 照表格下面「第 2 項：重啟不掉資料」做 |
| 3 | `/healthz`、`/readyz`；資料庫連不上時 `/readyz` 回未就緒 | 冒煙測試第 2、4 段；資料庫連不上：照表格下面「第 3 項：資料庫連不上」三條做 |
| 4 | 收到 SIGTERM 時工作做完或放回佇列 | 照表格下面「第 4 項：worker 正常關機」做；工作「做完或放回佇列」的行為由既有的整合測試守著（ADR-0004） |
| 5 | 日誌只寫 stdout | `docker compose logs --tail 5 api` 看得到日誌；容器裡沒有日誌檔 |
| 6 | 遷移與排程是獨立的 `radar` 指令，服務啟動時不自動跑 | `release.sh` 第 4 步另外跑 `radar migrate`；排程在 crontab |
| 7 | 排程只經外部的 `radar enqueue` | `crontab -l` 去掉註解與空行後六行，都是 `radar enqueue`（輸出接 `logger -t radar-cron`） |
| 8 | CI 每個 commit 建出 amd64 與 arm64 的映像 | `docker buildx imagetools inspect "ghcr.io/kevin930326/research-radar:$SHA"` 列出 `linux/amd64` 與 `linux/arm64` |
| 9 | 資料庫在叢集外，只靠連線字串 | `DATABASE_URL` 指向 compose 的 `db`，不是 k3s 裡那一個；k3s 沒有動 |

### 第 2 項：重啟不掉資料（在主機上）

先在瀏覽器記下系統首頁「收錄 N 篇」的數字。

```sh
cd /opt/research-radar && docker compose restart api worker
```

- 預期看到：`Container radar-trial-api-1 Started`、`Container radar-trial-worker-1 Started`。
- 不對的話：`docker compose up -d --no-build --no-deps api worker`。`--no-deps` 讓它只處理點名的服務、不動資料庫；資料庫如果沒在跑，這一條也不會幫你開：先 `docker compose ps db` 看狀態，停著就 `docker compose start db`（和第 3 項的退回同一條），不要用 `up` 開資料庫。

```sh
./smoke.sh https://<公開的主機名稱>
```

預期看到：`冒煙測試通過。`；瀏覽器重新整理，首頁的數字和剛才一樣。

### 第 3 項：資料庫連不上（在主機上；停 db 的這一兩分鐘網站會回未就緒）

```sh
cd /opt/research-radar && docker compose stop db
```

- 預期看到：`Container radar-trial-db-1 Stopped`。
- 退回：`docker compose start db`。

```sh
docker compose exec -T api python -c "import http.client; c = http.client.HTTPConnection('127.0.0.1', 8000, timeout=30); c.request('GET', '/readyz'); print(c.getresponse().status)"
```

預期看到：`503`。

```sh
docker compose start db
```

預期看到：`Container radar-trial-db-1 Started`；過幾秒再貼上一條，印出 `200`。

### 第 4 項：worker 正常關機（在主機上）

```sh
cd /opt/research-radar && docker compose stop worker
```

- 預期看到：`Container radar-trial-worker-1 Stopped`（最多等 45 秒）。
- 退回：`docker compose up -d --no-build --no-deps worker`。

```sh
docker compose logs --tail 5 worker
```

預期看到：最後幾行有「正常關機」。

```sh
docker inspect --format '{{.State.ExitCode}}' radar-trial-worker-1
```

預期看到：`0`。

```sh
docker compose up -d --no-build --no-deps worker
```

預期看到：`Container radar-trial-worker-1 Started`。

### 111、6443、10250 三個埠從外面連不連得到（在 Mac 上）

先在 Mac 的終端機設主機的公開 IP（只在這個視窗裡，不寫進任何檔）：

```sh
TRIAL_IP=<主機的公開 IP>
```

```sh
for port in 22 111 6443 10250 8000 5432; do nc -vz -w 5 "$TRIAL_IP" "$port"; done
```

- 預期看到：`22` 是 `succeeded`（SSH）；其他五個是 `Connection refused` 或逾時（`Operation timed out`）。
- 不對的話：任何一個（除了 22）是 `succeeded`，表示從外面連得到。**先不要自己改防火牆或 Oracle 的安全清單**
  （那是改雲端設定），把結果貼給顧問，由 Kevin 決定怎麼關。
- 111 也有 UDP，`nc -vzu` 對 UDP 的結果不可靠，所以這裡只看 TCP；Oracle 安全清單有沒有放行 UDP 111，到
  Oracle 後台的 Security List 看（唯讀）。

---

## 設定心跳監看（Kevin 手動；Healthchecks.io）

每個排程跑成功才向監看服務報到一次（心跳）；該報到卻沒報到，監看服務寄信通知 Kevin。試用主機上六個心跳網址
都是必填（ADR-0073）：少一個 `release.sh` 第 1 步就停下、什麼都不動。程式不建也不改監看服務的設定，這一段
全部由 Kevin 在瀏覽器裡做。網址本身就是通行證：只放進主機的 `.env.radar`，不貼到任何地方（包括對話）。

1. 在 Healthchecks.io 建六個檢查（Kevin 自己的帳號），週期與寬限時間：

   | 檢查名稱 | 週期（Period） | 寬限（Grace） | 對應的設定名稱 |
   |---|---|---|---|
   | `backup` | 1 天 | 2 小時 | `RADAR_HEARTBEAT_URL_BACKUP` |
   | `sweep` | 15 分鐘 | 15 分鐘 | `RADAR_HEARTBEAT_URL_SWEEP` |
   | `poll-batches` | 15 分鐘 | 15 分鐘 | `RADAR_HEARTBEAT_URL_POLL_BATCHES` |
   | `purge-tmp` | 15 分鐘 | 15 分鐘 | `RADAR_HEARTBEAT_URL_PURGE_TMP` |
   | `weekly-update` | 7 天 | 6 小時 | `RADAR_HEARTBEAT_URL_WEEKLY_UPDATE` |
   | `demo-export` | 7 天 | 8 小時 | `RADAR_HEARTBEAT_URL_DEMO_EXPORT` |

   - `poll-batches` 遇到有批次卡在「需要處理」，或有論文的 AI 結果已付費、還沒寫進去時，每一輪都不報到
     （ADR-0004、ADR-0043）。收到通知後，在主機執行 `cd /opt/research-radar && docker compose exec -T worker radar batches poll`。
     如果列出待接續的論文，從同一目錄執行 `docker compose exec worker radar runs trial <論文 ID>`，先看預估再確認。
     待接續的項目會用已保存的結果，同篇其他缺結果的工作仍可能呼叫模型。`runs trial` 一次最多 100 篇，
     超過就分幾次跑。
   - 如果 `batches poll` 印出 `needs_attention：1 批`（或更多），表示有批次要人工確認。這一次才卡住的會在上面的
     明細列出批次 id；先前就卡住的只算進數字。要看 id，從同一目錄執行
     `docker compose exec worker radar batches wait`：沒有還在跑的批次時，它會列出卡住的批次 id 與處理的指令
     （`radar batches resolve`）就結束。還有批次在跑時，它會先查一次、把跑完的匯入，再開始等；按 Ctrl-C 停就好，
     供應商那邊的批次照常跑，已經匯入的也留著，等跑完再執行一次。
     看到 id 之後先不要執行 `resolve`，回報 Kevin：`--fail` 會讓這批沒做完的下一週自動重送、再算一次錢。
   - 如果待接續的論文後來接續不了（被排除、不再需要那項工作、輸入被擋，`runs trial` 會略過它；或接續時
     又失敗），`batches poll` 會一直列著它、這個檢查一直是沒報到；這段期間 `poll-batches` 的其他問題不會
     再寄一次信。先不要自己處理，回報 Kevin。
   - 每月 1 日剛好是星期一的那一週（下一次是 2027-02-01，再來是 2027-03-01），每週自動送 AI 的規劃會整次延後到
     下一週，不會通知；下一週會自己補上（一樣受預算限制）。要當週就有，在那天台北 08:00 之後從同一目錄手動執行
     `docker compose exec worker radar batches create`，先看預估再確認。
   - 2026-12-10 起 sweep 在每小時的 5、20、35、50 分、poll-batches 在 10、25、40、55 分啟動（原本都在 0、15、
     30、45 分；ADR-0004「2026-12-10 更新：排程錯開」）。兩個仍是每 15 分鐘一次、間隔沒變，所以週期與寬限
     不用改。裝新排程表的那一次，前後兩次**預定啟動**最多隔約 25 分鐘（poll-batches：舊的 45 分啟動過、新的
     下一個 10 分才啟動；sweep 最多約 20 分鐘），在「週期＋寬限」30 分鐘內；指令拖很久或失敗時，實際報到
     會再晚，那就和平常一樣照通知處理。
   - 通知有時間窗：超過「週期＋寬限」沒報到才寄信。sweep、poll-batches 漏一次、下一次成功不會通知（漏一次
     沒有關係），只要下一次在上一次報到後 30 分鐘內報到，就不會通知；backup 漏一晚，大約在那天台北 04:00
     （上一次報到再過 1 天又 2 小時）通知。
   - `purge-tmp`（Story 6.6，定時清理上傳的 PDF）有物件刪不掉，或 `pdf/` 底下沒人要的 PDF 一次超過 20 個而
     整輪不清時不報到（ADR-0013「2026-12-19 補」）。後者比較可能是資料庫被還原到舊的時間點或接錯了資料庫：
     先不要自己處理，回報 Kevin。看原因：`docker compose logs --since 1h worker | grep purge-tmp`（日誌只有
     ID 與個數，不帶檔名）。
   - `demo-export`（發佈示範站，ADR-0086）每週二台北 04:13 跑一次，**真的完成**才報到：`RADAR_DEMO_PUBLISH` 開著時
     公開站也傳完了，關著時主機上的匯出目錄寫好了。手動多排一次（換版那一節「加上 `demo-export` 的那一版」第 4 點）、
     上一次停住的那一筆由 worker 接手做完，也報到同一個。所以手動排過的那一週，下一次通知會從那時候重新算 7 天又
     8 小時。寬限是 8 小時、不是 6 小時：停在一半的那一筆，6 小時多一點之後才由 worker 接手，寬限太短的話每次都會先寄
     一封不必要的信。還沒有發佈過任何快照、同一個快照已經有一筆在做、自我檢查沒過、公開站沒傳完、`--point-to`
     都不報到。
     看原因：`docker compose logs --since 24h worker | grep -E '示範站|RADAR_DEMO_'`（日誌只有匯出編號、篇數、
     錯誤代碼與環境變數的名稱）。
   - 帳號記進 FR-46 的帳號與秘密清單：只記「有這個帳號、六個網址放在主機的 `.env.radar`」，不記網址。

2. 把六個網址放進主機的 `.env.radar`（在主機上；用不顯示的提示輸入，和第 5 步同一種寫法）：

   ```sh
   cd /opt/research-radar && ( umask 077; for name in RADAR_HEARTBEAT_URL_BACKUP RADAR_HEARTBEAT_URL_SWEEP RADAR_HEARTBEAT_URL_POLL_BATCHES RADAR_HEARTBEAT_URL_WEEKLY_UPDATE RADAR_HEARTBEAT_URL_PURGE_TMP RADAR_HEARTBEAT_URL_DEMO_EXPORT; do if grep -q "^$name=." .env.radar; then echo "$name 已經有了，跳過"; elif grep -q "^$name=" .env.radar; then echo "$name 那一行的值是空的，用 nano .env.radar 補"; else read -r -s -p "$name（不會顯示）：" value; echo; [ -z "$value" ] || { { [ ! -s .env.radar ] || [ -z "$(tail -c 1 .env.radar)" ] || echo >> .env.radar; } && printf '%s=%s\n' "$name" "$value" >> .env.radar; }; fi; done ) && chmod 600 .env.radar && ls -l .env.radar
   ```

   - 預期看到：每個名稱問一次，貼上網址按 Enter（畫面不顯示）；最後 `.env.radar` 是 `-rw-------`。
   - 檢查（只印名稱與長度）：`awk -F= '/^RADAR_HEARTBEAT_URL_/ {print $1, length($0) - length($1) - 1}' .env.radar`，
     六個名稱都在、長度都不是 0。
   - 網址要到下一次換版（`release.sh` 會重建 api、worker）才會被讀到；不換版時用
     `docker compose up -d --no-build --no-deps --force-recreate api worker` 讓它們重讀設定（`--no-deps`：只處理 api、worker，不動資料庫；見第 11 步第 2 項）。

3. **排程的紀錄**：crontab 每一行的輸出都接到 `logger -t radar-cron`，進主機的系統日誌：

   ```sh
   journalctl -t radar-cron --since "1 hour ago" --no-pager | tail -20
   ```

   - 預期看到：sweep 在每小時的 5、20、35、50 分，poll-batches 在 10、25、40、55 分，purge-tmp 在 2、17、32、
     47 分，各一兩行（`radar enqueue` 印的「已排入」之類）。三個預定在不同的分鐘啟動；紀錄的時間是指令印出那一刻，可能比啟動晚幾秒。
   - 接了 logger 之後，cron 看到的是 logger 的結果：**排程指令本身失敗，cron 不會知道**。失敗要靠「心跳沒到」
     （Healthchecks.io 寄信）來發現；這裡的紀錄只是讓你回頭看失敗的原因（例如 worker 沒在跑時，
     `docker compose exec` 會印 `service "worker" is not running`）。
   - 工作本身做得怎樣（例如備份上傳了哪個鍵、筆數）在 worker 的日誌：`docker compose logs --since 1h worker`。

4. **第一次啟用每晚備份**：換版、裝好新的 crontab 之後，手動觸發一次，確認備份與心跳都通：

   ```sh
   cd /opt/research-radar && docker compose exec -T worker radar enqueue backup
   ```

   - 預期看到：`已排入`之類的一行。幾分鐘後 `docker compose logs --since 30m worker | grep 備份完成` 看得到
     「備份完成」與物件的鍵（`backup/<時間>-full.radar-backup.age`）、論文數；R2 的 `backup/` 多一個檔；
     Healthchecks.io 的 `backup` 變綠。
   - 看到「備份完成」之後，讀 worker 容器從啟動到現在的記憶體最高值（MiB；上限 450）：

     ```sh
     cd /opt/research-radar && docker compose exec -T worker python -c "p = int(open('/sys/fs/cgroup/memory.peak').read()); print(round(p / 1048576, 1), 'MiB', '超過 300 MiB' if p > 300 * 1048576 else '沒超過 300 MiB')"
     ```

     - 印出「超過 300 MiB」就先停下來告訴顧問（用原始的位元組數比，不看四捨五入後的數字）。讀不到（`No such file`）時改在備份跑的期間另開一個視窗貼幾次
       `docker stats --no-stream`，記下 worker 最高的 `MEM USAGE`（只看得到當下，可能漏掉最高點）。
     - 這是 worker 起來之後的最高值（含備份以外的工作）；Mac 上用 3,002 篇測試資料量到 209 MiB（ADR-0073）。
   - 失敗時：`docker compose logs --since 30m worker | grep backup_database` 看得到那一筆 `ended with status: Error`
     與錯誤的類別、原因（例如 `pg_dump` 的訊息，或只有類別的「每晚備份失敗（…）」）；備份**不會自動重試**
     （等下一晚），`backup` 心跳不會到。

## 之後每次換版（在主機上）

```sh
cd /opt/research-radar && SHA=<新的 SHA>
```

先把新版的部署檔整套下載到暫存資料夾，**全部成功才換進來**；換之前把現在這一套留在 `previous/`，退回時用。

上一次換版確定成功（冒煙測試通過、用了一陣子沒問題），才清掉上一次留下的 `previous/`：

```sh
rm -rf previous
```

預期看到：沒有輸出。**這一輪換版途中失敗、要重試時，不要貼這一條**（`previous/` 是退回用的那一套）。

```sh
rm -rf incoming && mkdir -p incoming/db-init incoming/db-init-trial && ok=1; for f in compose.trial.yaml release.sh smoke.sh crontab trial.env.example db-init/10-roles.sql db-init/20-extensions.sql db-init-trial/05-check-passwords.sh db-init-trial/30-role-passwords.sql; do curl -q -fsSL -o "incoming/$f" "https://raw.githubusercontent.com/kevin930326/research-radar/$SHA/deploy/$f" || { echo "下載失敗：$f"; ok=0; }; done; [ "$ok" = 1 ] && echo 全部下載成功
```

預期看到：`全部下載成功`。有「下載失敗」就停在這裡（現在跑著的那一套完全沒動），之後重貼這一條。

先備份現在這一套。備份先寫進 `previous.tmp/`，全部複製成功才改名成 `previous/`，所以 `previous/` 存在就表示
備份是完整的：

```sh
[ ! -e previous ] || { echo "previous/ 已經是完整的備份：不要再貼這一條，接著貼下一條"; false; } && rm -rf previous.tmp && mkdir previous.tmp && cp -p compose.yaml release.sh smoke.sh crontab .env previous.tmp/ && cp -pr db-init db-init-trial previous.tmp/ && crontab -l > previous.tmp/crontab.installed && mv previous.tmp previous && echo 已備份到 previous/
```

- 預期看到：`已備份到 previous/`。
- 看到「previous/ 已經是完整的備份」：這一輪之前已經備份過（例如換版失敗後重試），不要動 `previous/`，
  直接貼下一條。
- 中途出錯：`previous/` 不會出現（半成品留在 `previous.tmp/`，重貼這一條會先清掉）。

再把新版換進來。這一條可以重貼（每次都從 `incoming/` 整套複製）；沒有完整的 `previous/` 就不會換：

```sh
[ -d previous ] && cp -p incoming/compose.trial.yaml compose.yaml && cp -p incoming/release.sh incoming/smoke.sh incoming/crontab incoming/trial.env.example . && cp -p incoming/db-init/* db-init/ && cp -p incoming/db-init-trial/* db-init-trial/ && chmod 755 release.sh smoke.sh && echo 已換成新版的部署檔
```

- 預期看到：`已換成新版的部署檔`。
- 沒有任何輸出：還沒有 `previous/`，先貼上一條。

換版前確認 `.env.radar` 的 `RADAR_ENVIRONMENT`（只印檢查結果，不印任何設定的值）：

```sh
cd /opt/research-radar && [ -r .env.radar ] && out=$(awk '/^[ \t]*RADAR_ENVIRONMENT[ \t]*(=|$)/ {n++; if ($0 == "RADAR_ENVIRONMENT=" || $0 == "RADAR_ENVIRONMENT=trial" || $0 == "RADAR_ENVIRONMENT=production") ok++} END {if (n == 0) print "沒有 RADAR_ENVIRONMENT 這一行：可以"; else if (n == 1 && ok == 1) print "RADAR_ENVIRONMENT 的寫法：可以"; else print "RADAR_ENVIRONMENT 的寫法不對（有 " n " 行設定它）：要改"}' .env.radar) && echo "$out"
```

- 預期看到：`沒有 RADAR_ENVIRONMENT 這一行：可以` 或 `RADAR_ENVIRONMENT 的寫法：可以`（可以的寫法只有
  `RADAR_ENVIRONMENT=`、`RADAR_ENVIRONMENT=trial`、`RADAR_ENVIRONMENT=production` 三種：沒有引號、等號前後
  沒有空格、只有一行；`#` 開頭的註解行與名稱只是開頭相同的別的設定不算）。
- 沒有任何輸出：讀不到 `.env.radar`（或讀到一半出錯），先停下。
- 看到「寫法不對」：先用 `nano .env.radar` 改成 `RADAR_ENVIRONMENT=trial`（或刪掉那一行）再往下。值認不得時 worker
  與所有 `radar` 指令（含排程的 `radar enqueue`）都會失敗（ADR-0079）。

```sh
./release.sh "$SHA"
```

- 預期看到：第 1～8 步依序跑完，最後 `換版完成：<舊 SHA> → <新 SHA>`。第 4 步會先停 worker 再遷移
  （ADR-0073）。
- 不對的話：畫面會寫「停在第幾步」與上一版的 SHA。重試就重貼這一條（不要再貼上面的備份）；要退回就照下面
  「退回上一版」做。
  - 停在第 4 步、訊息有「radar migrate 沒有完成」：遷移已經整個退回、資料庫沒變、`.env` 還是舊版本。同一段
    寫了 worker 怎麼了：「已把換版前的 worker 容器開回」→ 貼 `docker compose ps worker` 確認是 running（不是就
    `docker compose start worker`）；「換版前 worker 就沒有在跑」→ 不用處理；「worker 開不回來」→ 貼它給的指令。
    再往上看 `radar migrate` 自己印的原因：是「遷移等不到鎖（有別人拿著鎖）」就等那個連線結束（例如另開視窗
    手動跑的 `radar backup`）再重貼這一條；別的原因先貼給顧問。
  - 停在第 4 步、沒有「radar migrate 沒有完成」：是停 worker 那一步就失敗了，還沒遷移。
  - 錯誤訊息有「第 4 步停過 worker」：worker 可能停著，排程都不會跑。先 `docker compose ps worker` 看；照上面
    處理完重貼這一條，或照「退回上一版」做，最後確認 worker 是 running。
  - 看到「db 映像的 PostgreSQL 大版本不同」「讀不出 db 映像的 PostgreSQL 大版本」或「找不到 db 容器，但這不是
    第一次部署」：什麼容器都沒動。不要硬換，照 `docs/deploy/db-major-upgrade.md` 找顧問。

`crontab` 這次有改的話（`diff crontab previous/crontab` 有輸出）才貼：

```sh
crontab /opt/research-radar/crontab
```

預期看到：沒有輸出。退回：`crontab previous/crontab.installed`。

**多一個排程與心跳的版本**（例如 Story 6.6 加的 `purge-tmp`）：換版**之前**先照「設定心跳監看」在
Healthchecks.io 建那個檢查、把網址加進主機的 `.env.radar`（少一個 `release.sh` 第 1 步就停下、什麼都不動）；
`purge-tmp` 那一版另外先確認 R2 的兩條 lifecycle 規則（`tmp/` 1 天、沒完成的分段上傳 1 天，第 6 步第 4 點）
已經設好。換版後照下一段重裝排程表。

**加上 `demo-export` 的那一版**（每週自動發佈示範站，ADR-0086），照順序（這裡只到「主機上會匯出」；要把示範站公開、
或出事時緊急下架，照 `docs/deploy/demo.md`）：

1. **換版之前**：在 Healthchecks.io 建 `demo-export` 檢查（週期 7 天、寬限 8 小時），把網址加進主機的 `.env.radar`
   （名稱 `RADAR_HEARTBEAT_URL_DEMO_EXPORT`，用「設定心跳監看」第 2 點那一條，已經有的五個會跳過）。沒先做，
   `release.sh` 第 1 步就停下、什麼都不動。
2. 換版：`compose.yaml` 多一個資料卷 `radar-trial_demo-export`（示範站的匯出目錄），起 worker 時自動建好，不用手動建。
   `RADAR_DEMO_PUBLISH` 不用填：預設關，每週只寫主機上的匯出目錄，不會動到公開站。
3. 換版後照下一段重裝排程表，看到六行。
4. 想馬上確認寫得進去，不等下週二：`docker compose exec worker radar enqueue demo-export`，預期看到
   `已排入 demo-export`，由 worker 去做。等一兩分鐘，`docker compose logs --since 10m worker | grep -E '示範站|RADAR_DEMO_'`
   要看到 `示範站匯出完成`（`RADAR_DEMO_PUBLISH` 開著時前面還有 `示範站已經傳到公開站`），Healthchecks.io 的
   `demo-export` 也收到一次。看到 `示範站匯出失敗` 或 `每週發佈示範站：…` 就照那一行的原因處理。
   不要用 `docker compose exec worker radar export-demo`：那會在同一個容器裡另外開一個行程，加上常駐的 worker 最高約
   435 MiB，很接近 450 的上限（ADR-0086）。只有指回舊版（`--point-to`）要用那個指令，它用得比較少（加上常駐的約 378 MiB）。

**排程表有變的版本**（例如 2026-12-10 把 sweep、poll-batches 錯開的那一版）：換版後一定要照上面那一條（或第 10 步）
重裝一次排程表，不然主機還是照舊的時間跑。裝完確認（只印每一行的時間欄）：

```sh
crontab -l | grep --invert-match -e '^#' -e '^[[:space:]]*$' | cut -d ' ' -f 1-5
```

預期看到六行（順序照檔案）：`5-59/15 * * * *`（sweep）、`0 19 * * 0`（weekly-update）、`10-59/15 * * * *`
（poll-batches）、`2-59/15 * * * *`（purge-tmp）、`0 18 * * *`（backup）、`13 20 * * 1`（demo-export）。看到 `*/15` 時先確認部署目錄裡的檔
是新版：`grep -c -e '^5-59/15 ' -e '^10-59/15 ' -e '^2-59/15 ' /opt/research-radar/crontab` 應該印 `3`；是 `3`
就再貼一次上面那一條；是 `0`、`1` 或 `2` 表示換進來的 `crontab` 不是這一版（下載的 SHA 不對或檔被改過），不要重裝，先找顧問。

```sh
./smoke.sh https://<公開的主機名稱>
```

預期看到：`冒煙測試通過。`

## 退回上一版（在主機上）

`release.sh` 會印出「目前的版本」（換版前的 SHA）。資料庫**不會**退回；能退回程式，是因為資料庫的破壞性
變更一律分三步做，上一版的程式在新的結構上還跑得動（ADR-0003 決定第 9 點）。不要用 `release.sh <舊的 SHA>`
退回（它會用舊的程式跑 `radar migrate`）。

換版前留在 `previous/` 的那一套（部署檔、`.env` 的版本、裝好的 crontab）整套放回去：

```sh
cd /opt/research-radar && cp -p previous/compose.yaml previous/release.sh previous/smoke.sh previous/crontab previous/.env . && cp -p previous/db-init/* db-init/ && cp -p previous/db-init-trial/* db-init-trial/ && crontab previous/crontab.installed && cat .env
```

預期看到：`RADAR_IMAGE_TAG=` 後面是上一版的 SHA。

```sh
docker compose up -d --no-build api worker cloudflared
```

預期看到：api、worker、cloudflared 重新建立；`./smoke.sh https://<公開的主機名稱>` 通過。
第一次部署之後還沒有 `previous/`：那時要退回就是 `docker compose stop api worker cloudflared`（db 不要停）。
