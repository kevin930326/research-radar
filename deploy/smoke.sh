#!/usr/bin/env bash
# 試用主機的冒煙測試（Story 3.19、AR-65、ADR-0070）。Kevin 在主機上、release.sh 之後執行：
#
#   cd /opt/research-radar && ./smoke.sh https://<公開的主機名稱>
#
# 網址只當參數傳入，不寫進 repo；要和 .env.radar 的 RADAR_SITE_ORIGIN 一字不差（避免把 cookie 送到別的主機）。
# 經過 Access 的檢查要用 Kevin 瀏覽器裡的 CF_Authorization cookie：在終端機執行時，會用不顯示輸入的提示
# 問一次（建議用這個）。環境變數 RADAR_SMOKE_ACCESS_COOKIE 只給非互動的情況用；不要在指令列直接寫
# `RADAR_SMOKE_ACCESS_COOKIE=...`，會留在 shell 歷史裡。
# cookie 只經標準輸入交給 curl（不出現在指令列與程序清單），不印出來；curl 一律加 -q，不讀使用者的 .curlrc。
#
# 檢查（全部做完才判斷；任何一項沒過，退出碼 1）：
#  1. 四個容器在跑；沒有對主機開任何埠；api、worker 的記憶體上限是 350 MiB、400 MiB。
#  2. 容器裡的 /healthz、/readyz 回 200。
#  3. 經過 Tunnel、沒帶 Access 憑證：首頁、/healthz、/api/v1/me、假登入的入口都要被轉去
#     *.cloudflareaccess.com 的登入頁。任何一個沒被轉走，第 4 段就不做（不送 cookie）。
#  4. 經過 Tunnel、帶 Access 憑證：/healthz、/readyz 回 200；/ 回前端外殼，六個安全標頭的值和 api 的設定
#     一字不差；/api/v1/not-found 回 404。
#  5. 裝好的 crontab 和部署目錄裡的 crontab 一行一行相同；最近一次做完的 sweep 是 succeeded，而且最後的紀錄在
#     20 分鐘內（cron 每 15 分鐘排一次）。
#  6. 印 api、worker 的實際記憶體（只印容器名稱與數字），抄進 PR 說明與 ADR-0003。
set -Euo pipefail

DEPLOY_DIR=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
API_MEMORY_LIMIT_BYTES=$((350 * 1024 * 1024))
WORKER_MEMORY_LIMIT_BYTES=$((400 * 1024 * 1024))
SWEEP_MAX_AGE_MINUTES=20
# 沒帶 Access 憑證時一定要被擋的路徑：首頁、健康檢查、要登入的 API、假登入的入口。
UNAUTHENTICATED_PATHS=(/ /healthz /api/v1/me /api/v1/auth/fake-login)
# 和 radar/entrypoints/api/security_headers.json 一字不差（tests/arch/test_trial_deploy.py 檢查）。
SECURITY_HEADERS=(
  "Content-Security-Policy: default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self'; font-src 'self'; connect-src 'self'; object-src 'none'; base-uri 'self'; form-action 'self'; frame-ancestors 'none'"
  "X-Content-Type-Options: nosniff"
  "Referrer-Policy: strict-origin-when-cross-origin"
  "X-Frame-Options: DENY"
  "Cross-Origin-Opener-Policy: same-origin"
  "Permissions-Policy: camera=(), microphone=(), geolocation=()"
)

if [[ $# -ne 1 ]] || [[ ! "$1" =~ ^https://[a-z0-9.-]+(:[0-9]+)?$ ]]; then
  echo "用法：$0 https://<公開的主機名稱>（小寫、沒有路徑與結尾斜線）" >&2
  exit 2
fi
URL=$1
site_origin=$(sed -n 's/^RADAR_SITE_ORIGIN=//p' "${DEPLOY_DIR}/.env.radar" 2>/dev/null | tail -n 1)
if [[ "${URL}" != "${site_origin}" ]]; then
  echo "網址要和 .env.radar 的 RADAR_SITE_ORIGIN 一字不差（避免把 Access 的 cookie 送到別的主機）。" >&2
  exit 2
fi

compose() {
  docker compose --project-directory "${DEPLOY_DIR}" "$@"
}

# 暫存檔（回應的標頭可能有 Set-Cookie）在任何情況結束都刪掉。
shell_file=""
headers_file=""
cleanup() { rm -f "${shell_file}" "${headers_file}"; }
trap cleanup EXIT

# 容器裡直接讀 api 的狀態碼（不跟著轉址走，轉到別頁的 200 不算）。
container_status() {
  compose exec -T api python -c '
import http.client
import sys

try:
    connection = http.client.HTTPConnection("127.0.0.1", 8000, timeout=5)
    connection.request("GET", sys.argv[1])
    print(connection.getresponse().status)
except OSError:
    print("連不上")
' "$1" 2>/dev/null || echo "連不上"
}

FAILED=0
pass() { echo "  [過] $*"; }
fail() { echo "  [沒過] $*"; FAILED=1; }

echo "== 1. 容器、埠、記憶體上限"
for service in db api worker cloudflared; do
  if [[ -n "$(compose ps --status running --quiet "${service}")" ]]; then
    pass "${service} 在跑"
  else
    fail "${service} 沒有在跑"
  fi
done
if ports=$(compose ps --format '{{.Service}} {{.Ports}}'); then
  if [[ -z "${ports}" ]]; then
    fail "docker compose ps 沒有列出任何容器"
  elif grep -q -e '->' <<< "${ports}"; then
    fail "有對主機開的埠：$(grep -e '->' <<< "${ports}" | tr '\n' ' ')"
  else
    pass "沒有對主機開任何埠"
  fi
else
  fail "docker compose ps 執行失敗，查不了埠"
fi
# 也直接看每個容器的設定：不能用主機的網路，也不能有埠對應。
for service in db api worker cloudflared; do
  container=$(compose ps --quiet "${service}")
  network=$(docker inspect --format '{{.HostConfig.NetworkMode}} {{json .HostConfig.PortBindings}}' \
    "${container}" 2>/dev/null || echo "查不到")
  if [[ -n "${container}" && "${network}" != host* && "${network}" =~ \ (\{\}|null)$ ]]; then
    pass "${service} 沒有用主機網路、沒有埠對應"
  else
    fail "${service} 的網路設定：${network}"
  fi
done
check_memory_limit() {
  local service=$1 expected=$2 container actual
  container=$(compose ps --quiet "${service}")
  actual=$(docker inspect --format '{{.HostConfig.Memory}}' "${container}" 2>/dev/null || echo "?")
  if [[ "${actual}" == "${expected}" ]]; then
    pass "${service} 的記憶體上限 ${actual} bytes"
  else
    fail "${service} 的記憶體上限是 ${actual}，不是 ${expected} bytes"
  fi
}
check_memory_limit api "${API_MEMORY_LIMIT_BYTES}"
check_memory_limit worker "${WORKER_MEMORY_LIMIT_BYTES}"

echo "== 2. 容器裡的 /healthz、/readyz"
for path in /healthz /readyz; do
  status=$(container_status "${path}")
  if [[ "${status}" == 200 ]]; then pass "容器裡 ${path} → 200"; else fail "容器裡 ${path} → ${status}"; fi
done

echo "== 3. 經過 Tunnel、沒帶 Access 憑證"
ACCESS_BLOCKS=1
for path in "${UNAUTHENTICATED_PATHS[@]}"; do
  read -r code redirect < <(curl -q --silent --output /dev/null --max-time 15 \
    --write-out '%{http_code} %{redirect_url}\n' "${URL}${path}" || echo "000 -")
  # 轉址目標的主機名稱整段要是 <團隊>.cloudflareaccess.com（後面只能接 / 或結束）。
  if [[ "${code}" =~ ^30[1278]$ && "${redirect:-}" =~ ^https://[a-z0-9-]+\.cloudflareaccess\.com(/|$) ]]; then
    pass "${path} 被轉去 Access 登入頁（${code}）"
  else
    fail "${path} 沒有被轉去 Access 登入頁（回 ${code}）"
    ACCESS_BLOCKS=0
  fi
done

echo "== 4. 經過 Tunnel、帶 Access 憑證"
cookie=""
if [[ "${ACCESS_BLOCKS}" -ne 1 ]]; then
  fail "第 3 段沒有全部擋下，不送 cookie，這一段沒做"
else
  cookie=${RADAR_SMOKE_ACCESS_COOKIE:-}
  if [[ -z "${cookie}" && -t 0 ]]; then
    read -r -s -p "貼上瀏覽器的 CF_Authorization cookie 值（不會顯示）：" cookie
    echo
  fi
fi
if [[ "${ACCESS_BLOCKS}" -eq 1 && -z "${cookie}" ]]; then
  fail "沒有提供 CF_Authorization cookie，經過 Access 的檢查沒做"
elif [[ "${ACCESS_BLOCKS}" -eq 1 && ! "${cookie}" =~ ^[A-Za-z0-9._-]+$ ]]; then
  fail "CF_Authorization cookie 的格式不對（只會有英數字、點、底線、減號）"
elif [[ "${ACCESS_BLOCKS}" -eq 1 ]]; then
  # cookie 寫進 curl 的設定（從標準輸入讀），不放在指令列；-q 不讀使用者的 .curlrc。
  access_curl() {
    printf 'header = "Cookie: CF_Authorization=%s"\n' "${cookie}" \
      | curl -q --config - --silent --max-time 15 "$@"
  }
  access_status() {
    access_curl --output /dev/null --write-out '%{http_code}' "${URL}$1" || echo "000"
  }
  for path in /healthz /readyz; do
    status=$(access_status "${path}")
    if [[ "${status}" == 200 ]]; then pass "${path} → 200"; else fail "${path} → ${status}"; fi
  done
  shell_file=$(mktemp)
  headers_file=$(mktemp)
  status=$(access_curl --dump-header "${headers_file}" --output "${shell_file}" \
    --write-out '%{http_code}' "${URL}/" || echo "000")
  if [[ "${status}" == 200 ]] && grep -q 'id="root"' "${shell_file}"; then
    pass "/ → 200，是前端外殼"
    for expected in "${SECURITY_HEADERS[@]}"; do
      name=${expected%%: *}
      # 標頭名稱不分大小寫、值一字不差（去掉行尾的 CR）。
      actual=$(tr -d '\r' < "${headers_file}" | grep -i "^${name}: " | head -n 1 | cut -d' ' -f2-)
      if [[ "${actual}" == "${expected#*: }" ]]; then
        pass "${name} 正確"
      else
        fail "${name} 不對或沒有"
      fi
    done
  else
    # 不是 api 回的外殼（例如 cookie 過期被轉去登入頁），標頭不是 api 的，不檢查。
    fail "/ → ${status}，或內容不是前端外殼；安全標頭沒檢查"
  fi
  cleanup
  status=$(access_status /api/v1/not-found)
  if [[ "${status}" == 404 ]]; then pass "/api/v1/not-found → 404"; else fail "/api/v1/not-found → ${status}"; fi
fi
unset cookie RADAR_SMOKE_ACCESS_COOKIE

echo "== 5. 排程與 worker"
installed=$(crontab -l 2>/dev/null | grep --invert-match -e '^#' -e '^[[:space:]]*$' || true)
expected_cron=$(grep --invert-match -e '^#' -e '^[[:space:]]*$' "${DEPLOY_DIR}/crontab" || true)
if [[ -n "${expected_cron}" && "${installed}" == "${expected_cron}" ]]; then
  pass "裝好的 crontab 和 ${DEPLOY_DIR}/crontab 相同（$(wc -l <<< "${installed}" | tr -d ' ') 行）"
else
  fail "裝好的 crontab 和 ${DEPLOY_DIR}/crontab 不一樣（crontab -l 看一下）"
fi
# 用 worker 自己的連線（容器裡的 DATABASE_URL）查佇列，不另外拿密碼。
# 程式用加引號的 here-doc 從標準輸入交給 Python：bash 不展開裡面的任何字，SQL 的引號原樣送到。
# 出錯時只印例外的類別名稱（例外的訊息可能帶連線字串）；Python 的錯誤輸出也不印。
latest_sweep() {
  compose exec -T worker python - "${SWEEP_MAX_AGE_MINUTES}" 2>/dev/null <<'PYTHON'
import os
import sys

import psycopg

query = """
    SELECT j.status::text,
           now() - max(e.at) < make_interval(mins => %s)
      FROM procrastinate_jobs AS j
      JOIN procrastinate_events AS e ON e.job_id = j.id
     WHERE j.task_name = %s
       AND j.status::text NOT IN ('todo', 'doing')
     GROUP BY j.id, j.status
     ORDER BY j.id DESC
     LIMIT 1
"""
try:
    connection = psycopg.connect(os.environ["DATABASE_URL"], connect_timeout=5)
except Exception as error:
    print(f"連不上資料庫（{type(error).__name__}）")
    sys.exit()
try:
    with connection:
        row = connection.execute(query, (int(sys.argv[1]), "sweep")).fetchone()
except Exception as error:
    print(f"查詢出錯（{type(error).__name__}）")
    sys.exit()
print("沒有紀錄" if row is None else f"{row[0]} {'recent' if row[1] else 'old'}")
PYTHON
}
sweep=$(latest_sweep) || sweep="worker 容器裡的查詢沒有跑完（docker compose exec 或 Python 本身出錯）"
[[ -n "${sweep}" ]] || sweep="查詢沒有任何輸出（程式可能沒有經標準輸入送進 worker 容器）"
if [[ "${sweep}" == "succeeded recent" ]]; then
  pass "最近一次 sweep 是 succeeded，在 ${SWEEP_MAX_AGE_MINUTES} 分鐘內"
else
  fail "最近一次 sweep：${sweep}（要 succeeded 而且在 ${SWEEP_MAX_AGE_MINUTES} 分鐘內；剛裝 crontab 的話等下一次 sweep（每小時的 5、20、35、50 分）過後再跑）"
fi

echo "== 6. 實際記憶體（抄進 PR 說明與 ADR-0003）"
docker stats --no-stream --format '{{.Name}} {{.MemUsage}}' \
  "$(compose ps --quiet api)" "$(compose ps --quiet worker)" || fail "讀不到 docker stats"

echo
if [[ "${FAILED}" -eq 0 ]]; then
  echo "冒煙測試通過。"
else
  echo "冒煙測試沒過：上面標「沒過」的項目。"
fi
exit "${FAILED}"
