#!/usr/bin/env bash
# 試用主機的換版（Story 3.19、AR-32、ADR-0003 決定第 9 點、ADR-0070）。只由 Kevin 在主機上執行：
#
#   cd /opt/research-radar && ./release.sh <40 碼的 commit SHA>
#
# 步驟：檢查檔案與必填的設定 → 拉這個 SHA 的映像 → 確認 db 映像的 PostgreSQL 大版本沒變、db 健康
# → 停 worker、radar migrate（擁有者角色）→ 把 SHA 寫進 .env → 用這個 SHA 重啟 api、worker、
# cloudflared → 等 /readyz、worker、Tunnel 都就緒，並確認跑的是這個 SHA 的映像。
#
# - 任何一步失敗就停下，印出停在哪一步。不自動退回資料庫，也不自動退回程式（退回方式見
#   docs/deploy/trial-host.md「退回上一版」）。
# - 不刪任何資料卷、不 down、不 prune。
# - 擁有者的連線字串只從 .env.migrate 當文字讀進一個子 shell（不執行那個檔，讀之前先清掉外層同名的變數），用
#   `-e RADAR_MIGRATION_DATABASE_URL`（只寫名稱）傳進執行 radar migrate 的那一次容器：不進長駐的
#   容器、不出現在指令列、不印出來。
# - 映像的標籤只在 migrate 成功之後才寫進 .env；在那之前失敗，.env 不動。
# - db 的映像換了 PostgreSQL 大版本（或讀不出大版本）就在動任何容器之前停下：新大版本的映像讀不了
#   舊大版本的資料目錄，db 會起不來（ADR-0073；換大版本照 docs/deploy/db-major-upgrade.md）。
# - 遷移前先停 worker（舊版的程式不在遷移途中讀寫，也不拿著表的鎖讓遷移等）；遷移失敗時把同一個 worker
#   容器（舊版本）開回來，換版前本來就沒在跑的不開。遷移是單一交易，失敗時結構沒變，舊版 worker 可以照常跑。
#   遷移等鎖最多約 5 秒（ADR-0018 的更新）：等不到就整個退回、照上面開回 worker（ADR-0073）。
# -E：函式與子 shell 裡的失敗也會觸發下面的 ERR 處理。
set -Eeuo pipefail

READY_TIMEOUT_SECONDS=120
IMAGE_REPOSITORY=ghcr.io/kevin930326/research-radar
DEPLOY_DIR=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
STEP="開始之前"
previous_tag=""
tmp_env=""
# 每個秘密檔一定要有、而且不能是空值的變數（「檔名:名稱 名稱…」；只檢查名稱與有沒有值，不印值）。
# 四個排程的心跳網址也是必填（ADR-0073）：排程沒跑或跑失敗時，監看服務才會通知。
REQUIRED_NAMES=(
  ".env.db:POSTGRES_PASSWORD RADAR_OWNER_PASSWORD RADAR_APP_PASSWORD"
  ".env.radar:DATABASE_URL RADAR_ADMIN_EMAIL RADAR_ACCESS_TEAM_DOMAIN RADAR_ACCESS_AUDIENCE RADAR_SITE_ORIGIN RADAR_HEARTBEAT_URL_SWEEP RADAR_HEARTBEAT_URL_WEEKLY_UPDATE RADAR_HEARTBEAT_URL_POLL_BATCHES RADAR_HEARTBEAT_URL_BACKUP"
  ".env.cloudflared:TUNNEL_TOKEN"
  ".env.migrate:RADAR_MIGRATION_DATABASE_URL"
)

usage() {
  echo "用法：$0 <40 碼的 commit SHA>（CI 推到 GHCR 的映像標籤）" >&2
  exit 2
}

on_error() {
  local status=$?
  # 子 shell 與 $(…) 裡失敗時只把退出碼交回外層，由外層印一次。
  [[ ${BASH_SUBSHELL} -eq 0 ]] || exit "${status}"
  echo >&2
  echo "換版沒有完成：停在「${STEP}」（退出碼 ${status}）。" >&2
  echo "資料庫沒有自動退回。服務要退回上一版，照 docs/deploy/trial-host.md「退回上一版」做。" >&2
  [[ -z "${previous_tag}" ]] || echo "上一版的 SHA：${previous_tag}" >&2
  [[ -z "${tmp_env}" ]] || rm -f "${tmp_env}"
  exit "${status}"
}

step() {
  STEP=$1
  echo
  echo "== ${STEP}"
}

stop_here() {
  echo "$*" >&2
  false
}

[[ $# -eq 1 ]] || usage
SHA=$1
[[ "${SHA}" =~ ^[0-9a-f]{40}$ ]] || {
  echo "SHA 要是 40 個小寫十六進位字元（git rev-parse HEAD 的輸出），不接受 latest 或縮寫。" >&2
  exit 2
}

trap on_error ERR
cd "${DEPLOY_DIR}"

compose() {
  docker compose --project-directory "${DEPLOY_DIR}" "$@"
}

# 這一次指定的 SHA 蓋過 .env 與外層 shell 裡的標籤；寫進 .env 是 migrate 成功之後才做。
compose_new() {
  RADAR_IMAGE_TAG="${SHA}" compose "$@"
}

# 從映像名稱讀 PostgreSQL 的大版本：pgvector 的映像（pgvector/pgvector:<版本>-pg18-trixie）或官方
# 映像（postgres:18…）。讀不出就印空字串。
postgres_major() {
  if [[ "$1" =~ :[^/]*-pg([0-9]+)(-|$) ]]; then
    echo "${BASH_REMATCH[1]}"
  elif [[ "$1" =~ (^|/)postgres:([0-9]+)([.-]|$) ]]; then
    echo "${BASH_REMATCH[2]}"
  fi
}

step "第 1 步：檢查部署目錄的檔案與必填的設定"
[[ -f compose.yaml ]] || stop_here "找不到 ${DEPLOY_DIR}/compose.yaml"
# db 第一次初始化要掛的四個檔（少了 Docker 會建成空資料夾，留下半成品的資料庫）。
for file in db-init-trial/05-check-passwords.sh db-init/10-roles.sql db-init/20-extensions.sql \
  db-init-trial/30-role-passwords.sql; do
  [[ -f "${file}" ]] || stop_here "找不到 ${DEPLOY_DIR}/${file}（見手冊第 4 步）"
done
for entry in "${REQUIRED_NAMES[@]}"; do
  file=${entry%%:*}
  [[ -f "${file}" ]] || stop_here "找不到 ${file}（見 trial.env.example）"
  mode=$(stat -c '%a' "${file}")
  owner=$(stat -c '%u' "${file}")
  [[ "${mode}" == 600 ]] || stop_here "${file} 的權限是 ${mode}，要是 600（chmod 600 ${file}）"
  [[ "${owner}" == "$(id -u)" ]] || stop_here "${file} 不是目前的使用者擁有的"
  for name in ${entry#*:}; do
    # 只看「名稱=」後面有沒有東西（不印值）。.env.migrate 的值要包在單引號裡（第 4 步照這個格式讀），
    # 空的單引號也算沒有值；其他三個檔是 format: raw，值不加引號。
    if [[ "${file}" == .env.migrate ]]; then
      pattern="^${name}='[^']+'\$"
    else
      pattern="^${name}=[^'[:space:]]"
    fi
    grep -Eq "${pattern}" "${file}" \
      || stop_here "${file} 裡沒有 ${name}、它的值是空的，或引號不對（見 trial.env.example）"
  done
done
# 擁有者與超級使用者的密碼不能進長駐容器讀的 .env.radar。
if grep -Eq '^(RADAR_MIGRATION_DATABASE_URL|POSTGRES_PASSWORD|RADAR_OWNER_PASSWORD)=' .env.radar; then
  stop_here ".env.radar 不能有 RADAR_MIGRATION_DATABASE_URL、POSTGRES_PASSWORD、RADAR_OWNER_PASSWORD（只放 .env.migrate、.env.db）"
fi
if [[ -f .env ]]; then
  previous_tag=$(sed -n 's/^RADAR_IMAGE_TAG=\([0-9a-f]\{40\}\)$/\1/p' .env)
fi
echo "目前的版本：${previous_tag:-（還沒有）}"
echo "這次的版本：${SHA}"

step "第 2 步：拉映像 ${IMAGE_REPOSITORY}:${SHA}（與 cloudflared 的映像）"
compose_new pull api worker cloudflared

step "第 3 步：確認 db 映像的 PostgreSQL 大版本沒變、db 在跑而且健康"
# 在動任何容器之前比對：現在的 db 容器（在跑或停著）的映像 vs. 新的 compose 檔的 db 映像。
db_container=$(compose_new ps --all --quiet db)
if [[ -n "${db_container}" ]]; then
  current_db_image=$(docker inspect --format '{{.Config.Image}}' "${db_container}")
  new_db_image=$(compose_new config --images db)
  current_major=$(postgres_major "${current_db_image}")
  new_major=$(postgres_major "${new_db_image}")
  if [[ -z "${current_major}" || -z "${new_major}" ]]; then
    stop_here "讀不出 db 映像的 PostgreSQL 大版本（現在：${current_db_image:-（讀不到）}；新的：${new_db_image:-（讀不到）}），沒有動任何容器。見 docs/deploy/db-major-upgrade.md"
  fi
  if [[ "${current_major}" != "${new_major}" ]]; then
    stop_here "db 映像的 PostgreSQL 大版本不同（現在 ${current_major}、新的 ${new_major}），沒有動任何容器。新大版本讀不了舊的資料目錄，要照 docs/deploy/db-major-upgrade.md 搬資料"
  fi
  echo "db 映像的 PostgreSQL 大版本：${current_major}（沒變）"
else
  echo "還沒有 db 容器（第一次部署），不比對大版本"
fi
compose_new up --detach --wait db

step "第 4 步：停 worker、radar migrate（擁有者角色）"
# 先停 worker：舊版的程式不在遷移途中讀寫（停的是容器，遷移失敗時把同一個容器開回來）。
# 先記下換版前 worker 有沒有在跑：沒在跑的（第一次部署、Kevin 自己停的）遷移失敗時也不開。
worker_was_running=$(compose_new ps --quiet --status running worker)
compose_new stop worker
if ! (
  # 外層 shell 萬一已經有這個變數，不能沿用（可能指到別的資料庫）。
  unset RADAR_MIGRATION_DATABASE_URL
  # 當文字讀（不用 `.` 執行秘密檔）：取最後一行「名稱='值'」的值。
  RADAR_MIGRATION_DATABASE_URL=$(sed -n "s/^RADAR_MIGRATION_DATABASE_URL='\(.*\)'\$/\1/p" .env.migrate | tail -n 1)
  export RADAR_MIGRATION_DATABASE_URL
  # 只接受試用 compose 裡的 db、擁有者角色、radar 資料庫（不印值）。
  [[ "${RADAR_MIGRATION_DATABASE_URL:-}" =~ ^postgresql://radar_owner:[^@/]+@db:5432/radar$ ]] || {
    echo ".env.migrate 的 RADAR_MIGRATION_DATABASE_URL 要是 postgresql://radar_owner:<密碼>@db:5432/radar" >&2
    exit 1
  }
  compose_new run --rm --no-deps -T -e RADAR_MIGRATION_DATABASE_URL api radar migrate
); then
  # 遷移是單一交易，失敗時結構沒變：把剛才停掉的 worker 開回來（.env 還是舊版本）。`start` 只把停著的
  # 同一個容器開回來、不換映像，所以開回來的仍是換版前的版本。
  if [[ -z "${worker_was_running}" ]]; then
    worker_note="換版前 worker 就沒有在跑，沒有開回。"
  elif compose_new start worker; then
    worker_note="worker 已用舊版本（${previous_tag:-換版前的版本}）開回。"
  else
    worker_note="worker 開不回來，請執行：cd ${DEPLOY_DIR} && docker compose start worker"
  fi
  stop_here "radar migrate 沒有完成（或 .env.migrate 的連線字串不對）。${worker_note}看到「遷移等不到鎖」就等別的連線（例如每晚備份）結束，再重跑一次 release.sh。"
fi

step "第 5 步：把版本寫進 .env"
tmp_env=$(mktemp "${DEPLOY_DIR}/.env.XXXXXX")
printf 'RADAR_IMAGE_TAG=%s\n' "${SHA}" > "${tmp_env}"
chmod 644 "${tmp_env}"
mv -f "${tmp_env}" .env
tmp_env=""

step "第 6 步：用這個版本重啟 api、worker、cloudflared"
compose_new up --detach --no-build --pull never api worker cloudflared

step "第 7 步：等 /readyz 回 200、worker 在跑、Tunnel 連上（最多 ${READY_TIMEOUT_SECONDS} 秒）"
api_ready() {
  # 直接讀狀態碼，不跟著轉址走。
  compose_new exec -T api python -c '
import http.client
import sys

try:
    connection = http.client.HTTPConnection("127.0.0.1", 8000, timeout=3)
    connection.request("GET", "/readyz")
    sys.exit(0 if connection.getresponse().status == 200 else 1)
except OSError:
    sys.exit(1)
' >/dev/null 2>&1
}
running() {
  [[ -n "$(compose_new ps --status running --quiet "$1")" ]]
}
# cloudflared 的 /ready：現在至少有一條連到 Cloudflare 的連線才回 200（從 api 容器經內部網路問）。
tunnel_connected() {
  compose_new exec -T api python -c '
import http.client
import sys

try:
    connection = http.client.HTTPConnection("cloudflared", 20241, timeout=3)
    connection.request("GET", "/ready")
    sys.exit(0 if connection.getresponse().status == 200 else 1)
except OSError:
    sys.exit(1)
' >/dev/null 2>&1
}
deadline=$((SECONDS + READY_TIMEOUT_SECONDS))
until api_ready && running worker && running cloudflared && tunnel_connected; do
  if ((SECONDS >= deadline)); then
    api_ready || echo "api 的 /readyz 沒有回 200：docker compose logs --tail 50 api" >&2
    running worker || echo "worker 沒有在跑：docker compose logs --tail 50 worker" >&2
    running cloudflared || echo "cloudflared 沒有在跑：docker compose logs --tail 50 cloudflared" >&2
    tunnel_connected || echo "Tunnel 沒有連上（TUNNEL_TOKEN？）：docker compose logs --tail 50 cloudflared" >&2
    stop_here "${READY_TIMEOUT_SECONDS} 秒內沒有全部就緒"
  fi
  sleep 2
done
echo "/readyz → 200；worker、cloudflared 在跑；Tunnel 已連上"

step "第 8 步：確認 api、worker 跑的是這個版本"
for service in api worker; do
  image=$(docker inspect --format '{{.Config.Image}}' "$(compose_new ps --quiet "${service}")")
  [[ "${image}" == "${IMAGE_REPOSITORY}:${SHA}" ]] \
    || stop_here "${service} 跑的映像是 ${image}，不是 ${IMAGE_REPOSITORY}:${SHA}"
  echo "${service}：${image}"
done

trap - ERR
echo
echo "換版完成：${previous_tag:-（第一次部署）} → ${SHA}"
echo "接著跑冒煙測試：./smoke.sh https://<公開的主機名稱>"
