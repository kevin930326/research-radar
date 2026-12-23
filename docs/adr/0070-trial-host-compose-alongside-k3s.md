# ADR-0070：試用主機用 Compose 和 k3s 並存；compose 檔、秘密、資料庫密碼、不開埠

- 狀態：已接受（Kevin 2026-12-07）
- 日期：2026-12-06
- 更新：2026-12-08（選項表丙那一列的「Epic 13」是筆誤，K8s 部署是 Epic 14，就地加註；程式總審查 12C-L8）
- 對應：epics Story 3.19、AR-2、AR-32、AR-50、AR-58、AR-65；ADR-0003（部署拓撲）、ADR-0018（遷移與角色）、
  ADR-0019（worker 與佇列）、ADR-0023（compose 檔的位置）、ADR-0024（秘密進容器）、ADR-0046（假登入與
  Access）、ADR-0051（備份與還原）

## 背景

Story 3.19 要把當時的系統與資料部署到 Oracle 試用主機，只有 Kevin 連得進去（AR-65）。ADR-0003 決定
試用主機跑 Compose（`api`、`worker`、`cloudflared` 加一個 `db`）；ADR-0023 把試用主機的 compose 檔留給
這個 Story 決定檔名；ADR-0024 把正式主機的秘密怎麼進容器（沿用 env_file 或 Docker secrets）也留到這裡。

Kevin 2026-12-06 在主機上跑唯讀指令盤點（不寫主機名稱與 IP）：

- aarch64、2 核心、記憶體 11925 MB（已用 4256、可用 7668）、沒有 swap；磁碟 48G，已用 7.3G。
  Ubuntu 24.04 LTS，時區看起來是 UTC。**沒有裝 Docker。**
- k3s 已經跑了 26 天：`kube-system` 有 coredns、local-path-provisioner、metrics-server；`research-radar`
  命名空間有 GROBID（java 約 3.3 GB）、`postgres-0`（PVC 10Gi）、每天一次的備份。服務都是 ClusterIP，
  沒佔主機的埠。k3s-server 約 600 MB。
- 在聽的埠：22、111（rpcbind）、6443 與 10250（k3s）在所有網卡上；其餘只在 127.0.0.1。

## 考慮過的選項

### 和 k3s 的關係

| | 做法 | 好處 | 壞處 |
|---|---|---|---|
| 甲 | 並存：只多裝 Docker，k3s 完全不動 | 不碰 k3s 上的 GROBID、PostgreSQL 與它們的資料；記憶體夠（可用約 7.6 GB，這套上限合計約 1.9 GB） | Docker 會改 iptables 的 FORWARD 規則，可能影響 k3s 的 Pod 網路（手冊第 3 步裝完馬上確認）；兩套容器執行環境一起顧 |
| 乙 | 先停掉 k3s 的部分服務 | 少一套東西佔資源 | 要動 k3s；GROBID 之後的全文管線還要用；AR-65 規定不刪主機上的資料，停服務也要另外確認 |
| 丙 | 這套也放進 k3s | 和 Epic 13 的 K8s 方向一致 | ADR-0003 與 PRD 定的是試用先用 Compose，K8s 是後面的 epic；現在做等於把 Epic 13 提前（**2026-12-08 註**：K8s 部署是 Epic 14，Epic 13 是公開示範站；這一列的兩個「Epic 13」都是筆誤） |

### 秘密怎麼進容器（ADR-0024 留到這裡）

| | 做法 | 好處 | 壞處 |
|---|---|---|---|
| A | 沿用 env_file：主機上權限 600 的檔，`format: raw` | 程式不用改；和本機、CI 同一種做法；手冊步驟最少 | 秘密是容器的環境變數，`docker inspect`、容器裡的 `/proc/*/environ` 看得到（要有 docker 權限，而 docker 群組等於 root） |
| B | Docker secrets（compose 的 `secrets:` 掛成檔案） | 秘密不在環境變數裡，`docker inspect` 看不到 | 程式要改成從檔案讀（`radar/config.py` 與 Settings）；設兩個角色密碼的初始化腳本以 postgres 身分執行，讀不到擁有者是 Kevin、權限 600 的檔，要另外處理擁有者與權限 |

## 決定

1. **並存（甲，Kevin 2026-12-06 決定）**。只多裝 Docker（Docker 官方的 apt 套件庫，因為要 Docker Compose
   2.30 以上），k3s 上的東西一律不停、不縮、不改、不刪。不用假負載避免 Oracle 回收。
2. **compose 檔是 `deploy/compose.trial.yaml`**，主機上放成 `/opt/research-radar/compose.yaml`。
   - 檔名帶 `trial`：在 repo 裡和根目錄的 `compose.yaml` 分得清楚，在 `deploy/` 裡也不會被 `docker compose`
     自動找到。主機上改名成 `compose.yaml`，是為了讓 `deploy/crontab` 的
     `docker compose --project-directory /opt/research-radar` 不用多加 `-f`。
   - 部署目錄 `/opt/research-radar` 定案（ADR-0019 原本寫「暫定」）。
   - compose 專案名稱 `radar-trial`：萬一在 Mac 上誤用，也不會蓋掉 Mac 上放真實資料的那一套。
   - 服務：`db`、`api`、`worker`、`cloudflared`；沒有 rustfs（物件儲存用 R2）。`mem_limit`：api `300m`、
     worker `450m`（AR-2，和本機相同；Kevin 2026-12-21 由 350／400 改，ADR-0003）、db `1g`、cloudflared `128m`。日誌上限和 `compose.yaml` 相同。
   - 映像是 CI 推到 GHCR 的 `ghcr.io/kevin930326/research-radar:<commit SHA>`，不在主機上 build。整份唯一的
     變數替換是 `RADAR_IMAGE_TAG`（`${RADAR_IMAGE_TAG:?…}`，沒設就解析失敗、不會退回 latest），值放在
     `/opt/research-radar/.env`，由 `deploy/release.sh` 在 `radar migrate` 成功之後寫入。本機的
     `compose.yaml`「不做變數替換」的規則不變。
   - `db`、`cloudflared` 的映像釘版本標籤（`pgvector/pgvector:0.8.7-pg18-trixie`，和本機相同；
     `cloudflare/cloudflared:2026.11.2`）。
3. **秘密照 A（沿用 env_file）**（Kevin 2026-12-07 確認，見「原本待決定的兩題」）。四個檔都在部署目錄、權限 600、只有 Kevin
   的帳號讀得到、不進 repo（`.gitignore` 的 `.env.*` 已經排除）：
   - `.env.radar`：api、worker。含 `DATABASE_URL`（radar_app 的密碼）、管理者 email、Access 的 team 網域與
     audience、站台來源、外部服務的金鑰。`DATABASE_URL` 不寫在 compose 的 `environment`（`environment` 會蓋掉
     env_file，ADR-0024 第 2 點）。
   - `.env.db`：db。`POSTGRES_PASSWORD`、`RADAR_OWNER_PASSWORD`、`RADAR_APP_PASSWORD`。
   - `.env.cloudflared`：cloudflared。`TUNNEL_TOKEN`。
   - `.env.migrate`：只有 `release.sh` 讀。擁有者的連線字串只在跑 `radar migrate` 的那一次容器裡用
     `-e RADAR_MIGRATION_DATABASE_URL`（只寫名稱）傳入，不進長駐的容器、不出現在指令列（照 `compose.yaml`
     檔頭的做法）。
   - 名稱與說明在 `deploy/trial.env.example`（值全空）。
4. **資料庫三個角色都要密碼，沒有 trust。** `POSTGRES_INITDB_ARGS` 把本機 socket 與 TCP 都設成
   `scram-sha-256`、`POSTGRES_HOST_AUTH_METHOD=scram-sha-256`。`deploy/db-init/` 的兩個腳本不改（本機、CI 照舊
   用 trust），試用另外掛兩個檔：`deploy/db-init-trial/05-check-passwords.sh` 先在 shell 裡檢查三個密碼
   （至少 32 個字元、前後沒有空白、互不相同；不把密碼送進 SQL），不合格就讓初始化失敗；
   `30-role-passwords.sql` 用 psql 的 `\getenv` 從環境變數讀兩個密碼（不出現在指令列），在不寫任何 SQL 日誌的
   連線裡、同一筆交易設好。
5. **不對主機開任何埠。** compose 檔沒有 `ports:`；對外只走 cloudflared 主動連出去的 Tunnel，Tunnel 的公開
   主機名稱指到 `api:8000`。compose 的網路固定用 `172.31.250.0/24`，避開 k3s 的 `10.42.0.0/16` 與
   `10.43.0.0/16`。主機上 111、6443、10250 這三個 k3s／系統的埠從外面連不連得到，手冊第 11 步檢查；要關的話
   是改雲端或主機防火牆的設定，由 Kevin 決定。
6. **假登入照 AR-65 選項 A**：compose 只寫 `RADAR_ENVIRONMENT=trial`、`RADAR_FAKE_LOGIN=true`；四個試用必填
   的值（`RADAR_ADMIN_EMAIL`、`RADAR_ACCESS_TEAM_DOMAIN`、`RADAR_ACCESS_AUDIENCE`、`RADAR_SITE_ORIGIN`）只放主機
   的 `.env.radar`。少一個 api 就不啟動（`load_auth_settings`）。
7. **api、worker、cloudflared 加 `cap_drop: [ALL]` 與 `no-new-privileges`**（三個都以非 root 跑，不需要任何
   Linux 權限）。db 不加：PostgreSQL 映像的啟動腳本要先以 root 調整資料夾權限再切換使用者。
8. **換版是 `deploy/release.sh <SHA>`**（AR-32，只由 Kevin 執行）：檢查檔案與權限 → 拉映像 → 確認 db →
   `radar migrate` → 寫 `.env` → 重啟 api、worker、cloudflared → 等 `/readyz`。失敗就停、印停在哪一步，不自動退回
   資料庫，不刪 volume、不 `down`、不 `prune`。退回程式是把 `.env` 的 SHA 改回上一版再 `up`（ADR-0003 第 9 點）。
9. **冒煙測試是 `deploy/smoke.sh <網址>`**：經 Tunnel 的未登入請求要被 Access 擋下；帶 Kevin 的
   `CF_Authorization` cookie（不顯示的提示輸入、只經標準輸入交給 curl）檢查 `/healthz`、`/readyz`、前端外殼、
   六個安全標頭；crontab 三個排程、最近一次 sweep 成功；印 api、worker 的實際記憶體。
10. **靜態檢查**：`tests/arch/test_trial_deploy.py` 守住記憶體上限、沒有 `ports`、沒有 trust、沒有 `build`、
    映像不是 latest、唯一的變數是映像的 SHA、秘密不在 `environment`、範本只有已知名稱、crontab 與手冊的
    部署目錄一致。這些檔不在 Mac 或 CI 上真的起（會和本機的真實資料搶名稱），第一次真的跑是 Kevin 照手冊部署。

## 理由

1. **並存最不會弄壞現有的東西**：k3s 上有資料（PostgreSQL 的 PVC），AR-65 規定不刪；記憶體也夠。
2. **env_file 先做**：程式不用改、手冊最短，而且本機與 CI 已經驗證過 `format: raw` 的行為。Docker secrets
   擋的是「有 docker 權限的人看得到環境變數」，但有 docker 權限的人本來就能進容器讀任何東西，對這台只有
   Kevin 一個人的主機，多擋的有限。
3. **db 用 scram 而不是 trust**：試用主機上的資料是真的；就算只有容器網路連得到，也不留「不用密碼」的路。

## 取捨

- **秘密在環境變數裡**（A）：`docker inspect` 看得到。只有 docker 群組的帳號能看，而 docker 群組等於 root；
  接受。
- **db 容器一直帶著兩個角色的密碼**：`.env.db` 的 `RADAR_OWNER_PASSWORD`、`RADAR_APP_PASSWORD` 只有第一次初始化
  用得到，之後仍在 db 容器的環境變數裡。接受（同上）。
- **初始化失敗時資料卷會留半套**：PostgreSQL 映像的初始化腳本失敗後，下次啟動不會重跑。手冊寫明：第 7 步、
  先確認五條（實際掛載的資料卷、建立時間、只有 postgres 與 radar 兩個資料庫、兩個資料庫都沒有任何人建的
  東西），Kevin 自己決定才刪掉這個新的資料卷重來；搬完家之後絕對不刪。
- **`ALTER ROLE … PASSWORD` 仍把兩個應用角色的明文密碼送進 PostgreSQL**：那個連線已經關掉所有 SQL 日誌，
  只有資料庫在那一刻發生 PANIC（最嚴重、會讓整個資料庫停下的錯誤）時，日誌才會附上那一句。要完全不送明文，
  得在主機上先算好 SCRAM 驗證資料，多一套要維護的程式。**Kevin 2026-12-07 接受這點殘留**，不另做主機端先算雜湊。
- **沒有在真的主機或 PostgreSQL 上跑過**：compose 檔、`release.sh`、`smoke.sh`、`05-check-passwords.sh`、`30-role-passwords.sql` 都只有
  靜態檢查（`bash -n`、YAML 解析），`release.sh` 與 `05-check-passwords.sh` 另外在測試裡用假的指令跑過。本機沒有 `shellcheck`，沒跑。第一次部署時照手冊每一步的「預期看到」確認。（2026-12-07 已在主機上第一次部署，見「第一次部署的結果」。）
- **cron 用 Kevin 帳號的 crontab**：要在 docker 群組裡才能 `docker compose exec`。
- **GHCR 的套件已由 Kevin 改成公開**：主機匿名下載映像，不用登入、不存 token。映像裡沒有秘密，原始碼本來就公開。

## 原本待決定的兩題（Kevin 2026-12-07 決定）

- 秘密進容器：**維持 env_file（A）**。不改 Docker secrets（B），`radar/config.py` 不用改。
- GHCR：**套件已由 Kevin 改成公開**，主機不用登入。

## 第一次部署的結果

- 2026-12-07 完成（Kevin 照 `docs/deploy/trial-host.md` 做完第 1～11 步）。
- db 初始化的三支腳本（`05-check-passwords.sh`、`10-roles.sql`／`20-extensions.sql`、`30-role-passwords.sql`）
  第一次在真的 PostgreSQL 上跑，沒有錯。
- k3s 的 Pod、GROBID、PostgreSQL、DNS 與 FORWARD 規則在裝 Docker 前後都對照過，沒有變；隔天 k3s 的每日備份
  照常 Complete。
- Access 的登入方式不限 Google：程式只驗 Access 簽的憑證與 email，用 One-time PIN／Cloudflare 帳號登入一樣通；
  只放行 Kevin 靠的是政策的 Include 只填 Kevin 自己的 email。

## 名詞

- **並存**：同一台主機上同時跑 k3s 與 Docker Compose 兩套，各管各的容器，互不停用。
- **scram-sha-256**：PostgreSQL 的密碼驗證方式，密碼不以明文在網路上傳。
- **`\getenv`**：psql 的指令，把一個環境變數的值讀進 psql 的變數，不用寫在指令列。
- **CF_Authorization cookie**：通過 Cloudflare Access 之後，瀏覽器拿到的登入憑證；冒煙測試拿它代表 Kevin 通過 Access。
