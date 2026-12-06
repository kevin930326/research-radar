#!/usr/bin/env bash
# 試用主機的換版（Story 3.19、AR-32、ADR-0003 決定第 9 點、ADR-0070）。只由 Kevin 在主機上執行：
#
#   cd /opt/research-radar && ./release.sh <40 碼的 commit SHA>
#
# 步驟：檢查檔案 → 拉這個 SHA 的映像 → 確認 db 在跑 → radar migrate（擁有者角色）→
# 把 SHA 寫進 .env → 重啟 api、worker、cloudflared → 等 /readyz 回 200。
#
# - 任何一步失敗就停下，印出停在哪一步。不自動退回資料庫，也不自動退回程式（退回方式見
#   docs/deploy/trial-host.md「退回上一版」）。
# - 不刪任何資料卷、不 down、不 prune。
# - 擁有者的連線字串只從 .env.migrate 讀進一個子 shell，用 `-e RADAR_MIGRATION_DATABASE_URL`
#   （只寫名稱）傳進執行 radar migrate 的那一次容器：不進長駐的容器、不出現在指令列、不印出來。
# - 映像的標籤只在 migrate 成功之後才寫進 .env；在那之前失敗，現在跑著的服務與 .env 都不動。
# -E：函式與子 shell 裡的失敗也會觸發下面的 ERR 處理。
set -Eeuo pipefail

READY_TIMEOUT_SECONDS=120
DEPLOY_DIR=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
SECRET_FILES=(.env.radar .env.db .env.cloudflared .env.migrate)
STEP="開始之前"

usage() {
  echo "用法：$0 <40 碼的 commit SHA>（CI 推到 GHCR 的映像標籤）" >&2
  exit 2
}

on_error() {
  local status=$?
  # 子 shell（第 4 步）裡失敗時只把退出碼交回外層，由外層印一次。
  [[ ${BASH_SUBSHELL} -eq 0 ]] || exit "${status}"
  echo >&2
  echo "換版沒有完成：停在「${STEP}」（退出碼 ${status}）。" >&2
  echo "資料庫沒有自動退回。服務要退回上一版，照 docs/deploy/trial-host.md「退回上一版」做。" >&2
  exit "${status}"
}

step() {
  STEP=$1
  echo
  echo "== ${STEP}"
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

# 這一次指定的 SHA 蓋過 .env 裡舊的標籤（shell 的環境變數優先於 .env）；寫進 .env 是最後才做。
compose_new() {
  RADAR_IMAGE_TAG="${SHA}" compose "$@"
}

step "第 1 步：檢查部署目錄的檔案"
[[ -f compose.yaml ]] || { echo "找不到 ${DEPLOY_DIR}/compose.yaml" >&2; false; }
for file in "${SECRET_FILES[@]}"; do
  [[ -f "${file}" ]] || { echo "找不到 ${file}（見 deploy/trial.env.example）" >&2; false; }
  mode=$(stat -c '%a' "${file}")
  owner=$(stat -c '%u' "${file}")
  [[ "${mode}" == 600 ]] || { echo "${file} 的權限是 ${mode}，要是 600（chmod 600 ${file}）" >&2; false; }
  [[ "${owner}" == "$(id -u)" ]] || { echo "${file} 不是目前的使用者擁有的" >&2; false; }
done
previous_tag=""
if [[ -f .env ]]; then
  previous_tag=$(sed -n 's/^RADAR_IMAGE_TAG=\([0-9a-f]\{40\}\)$/\1/p' .env)
fi
echo "目前的版本：${previous_tag:-（還沒有）}"
echo "這次的版本：${SHA}"

step "第 2 步：拉映像 ghcr.io/kevin930326/research-radar:${SHA}（與 cloudflared 的映像）"
compose_new pull api worker cloudflared

step "第 3 步：確認 db 在跑而且健康"
compose_new up --detach --wait db

step "第 4 步：radar migrate（擁有者角色）"
(
  set -a
  # shellcheck disable=SC1091  # 主機上的秘密檔，repo 裡沒有。
  . ./.env.migrate
  set +a
  [[ -n "${RADAR_MIGRATION_DATABASE_URL:-}" ]] || {
    echo ".env.migrate 裡沒有 RADAR_MIGRATION_DATABASE_URL" >&2
    exit 1
  }
  compose_new run --rm --no-deps -T -e RADAR_MIGRATION_DATABASE_URL api radar migrate
)

step "第 5 步：把版本寫進 .env"
tmp_env=$(mktemp "${DEPLOY_DIR}/.env.XXXXXX")
printf 'RADAR_IMAGE_TAG=%s\n' "${SHA}" > "${tmp_env}"
chmod 644 "${tmp_env}"
mv -f "${tmp_env}" .env

step "第 6 步：重啟 api、worker、cloudflared"
compose up --detach --no-build --pull never api worker cloudflared

step "第 7 步：等 /readyz 回 200（最多 ${READY_TIMEOUT_SECONDS} 秒）"
ready() {
  compose exec -T api python -c '
import sys
import urllib.error
import urllib.request

try:
    with urllib.request.urlopen("http://127.0.0.1:8000/readyz", timeout=3) as response:
        sys.exit(0 if response.status == 200 else 1)
except (urllib.error.URLError, OSError):
    sys.exit(1)
' >/dev/null 2>&1
}
deadline=$((SECONDS + READY_TIMEOUT_SECONDS))
until ready; do
  if ((SECONDS >= deadline)); then
    echo "/readyz 沒有在 ${READY_TIMEOUT_SECONDS} 秒內回 200。看日誌：docker compose logs --tail 50 api" >&2
    false
  fi
  sleep 2
done
echo "/readyz → 200"

trap - ERR
echo
echo "換版完成：${previous_tag:-（第一次部署）} → ${SHA}"
echo "接著跑冒煙測試：./smoke.sh https://<公開的主機名稱>"
