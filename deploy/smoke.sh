#!/usr/bin/env bash
# 試用主機的冒煙測試（Story 3.19、AR-65、ADR-0070）。Kevin 在主機上、release.sh 之後執行：
#
#   cd /opt/research-radar && ./smoke.sh https://<公開的主機名稱>
#
# 網址只當參數傳入，不寫進 repo。經過 Access 的檢查要用 Kevin 瀏覽器裡的 CF_Authorization cookie：
# 先設環境變數 RADAR_SMOKE_ACCESS_COOKIE；沒設而且是在終端機執行時，會用不顯示輸入的提示問一次。
# cookie 只經標準輸入交給 curl（不出現在指令列與程序清單），不印出來。
#
# 檢查（全部做完才判斷；任何一項沒過，退出碼 1）：
#  1. 四個容器在跑；沒有對主機開任何埠；api、worker 的記憶體上限是 350 MiB、400 MiB。
#  2. 容器裡的 /healthz、/readyz 回 200。
#  3. 經過 Tunnel、沒帶 Access 憑證的請求進不來（轉去 Access 登入頁，或 401／403）。
#  4. 經過 Tunnel、帶 Access 憑證：/healthz、/readyz 回 200；/ 回前端外殼並帶六個安全標頭；
#     /api/v1/not-found 回 404。
#  5. crontab 裝了三個排程；最近一次 sweep 是 succeeded，而且最後的紀錄在 20 分鐘內（cron 每 15 分鐘排一次）。
#  6. 印 api、worker 的實際記憶體（只印容器名稱與數字），抄進 PR 說明與 ADR-0003。
set -Euo pipefail

DEPLOY_DIR=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
API_MEMORY_LIMIT_BYTES=$((350 * 1024 * 1024))
WORKER_MEMORY_LIMIT_BYTES=$((400 * 1024 * 1024))
SWEEP_MAX_AGE_MINUTES=20
# 和 radar/entrypoints/api/security_headers.json 的鍵相同（tests/arch/test_trial_deploy.py 檢查）。
SECURITY_HEADERS=(
  Content-Security-Policy
  X-Content-Type-Options
  Referrer-Policy
  X-Frame-Options
  Cross-Origin-Opener-Policy
  Permissions-Policy
)

if [[ $# -ne 1 ]] || [[ ! "$1" =~ ^https://[a-z0-9.-]+(:[0-9]+)?$ ]]; then
  echo "用法：$0 https://<公開的主機名稱>（小寫、沒有路徑與結尾斜線）" >&2
  exit 2
fi
URL=$1

compose() {
  docker compose --project-directory "${DEPLOY_DIR}" "$@"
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
published=$(compose ps --format '{{.Service}} {{.Ports}}' | grep -e '->' || true)
if [[ -z "${published}" ]]; then
  pass "沒有對主機開任何埠"
else
  fail "有對主機開的埠：${published}"
fi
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
  status=$(compose exec -T api python -c '
import sys
import urllib.error
import urllib.request

try:
    with urllib.request.urlopen("http://127.0.0.1:8000" + sys.argv[1], timeout=5) as response:
        print(response.status)
except urllib.error.HTTPError as exc:
    print(exc.code)
except (urllib.error.URLError, OSError):
    print("連不上")
' "${path}" 2>/dev/null || echo "連不上")
  if [[ "${status}" == 200 ]]; then pass "容器裡 ${path} → 200"; else fail "容器裡 ${path} → ${status}"; fi
done

echo "== 3. 經過 Tunnel、沒帶 Access 憑證"
read -r code redirect < <(curl --silent --output /dev/null --max-time 15 \
  --write-out '%{http_code} %{redirect_url}\n' "${URL}/healthz" || echo "000 -")
redirect_host=$(sed -E 's#^https://([^/:]+).*#\1#' <<< "${redirect:-}")
if [[ "${code}" =~ ^30[1278]$ && "${redirect_host}" == *.cloudflareaccess.com ]]; then
  pass "轉去 Access 登入頁（${code}）"
elif [[ "${code}" == 401 || "${code}" == 403 ]]; then
  pass "被擋下（${code}）"
else
  fail "沒帶 Access 憑證的請求回 ${code}（應該轉去 Access 登入頁或回 401／403）"
fi

echo "== 4. 經過 Tunnel、帶 Access 憑證"
cookie=${RADAR_SMOKE_ACCESS_COOKIE:-}
if [[ -z "${cookie}" && -t 0 ]]; then
  read -r -s -p "貼上瀏覽器的 CF_Authorization cookie 值（不會顯示）：" cookie
  echo
fi
if [[ -z "${cookie}" ]]; then
  fail "沒有提供 CF_Authorization cookie，經過 Access 的檢查沒做"
elif [[ ! "${cookie}" =~ ^[A-Za-z0-9._-]+$ ]]; then
  fail "CF_Authorization cookie 的格式不對（只會有英數字、點、底線、減號）"
else
  # cookie 寫進 curl 的設定（從標準輸入讀），不放在指令列。
  access_curl() {
    printf 'header = "Cookie: CF_Authorization=%s"\n' "${cookie}" \
      | curl --config - --silent --max-time 15 "$@"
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
  else
    fail "/ → ${status}，或內容不是前端外殼"
  fi
  for header in "${SECURITY_HEADERS[@]}"; do
    if grep -qi "^${header}:" "${headers_file}"; then pass "有 ${header}"; else fail "沒有 ${header}"; fi
  done
  rm -f "${shell_file}" "${headers_file}"
  status=$(access_status /api/v1/not-found)
  if [[ "${status}" == 404 ]]; then pass "/api/v1/not-found → 404"; else fail "/api/v1/not-found → ${status}"; fi
fi
unset cookie RADAR_SMOKE_ACCESS_COOKIE

echo "== 5. 排程與 worker"
scheduled=$(crontab -l 2>/dev/null | grep -c -E '^[^#].*radar enqueue (sweep|weekly-update|poll-batches)$' || true)
if [[ "${scheduled}" == 3 ]]; then pass "crontab 有三個排程"; else fail "crontab 的排程是 ${scheduled} 個，不是 3 個"; fi
# 用 worker 自己的連線（容器裡的 DATABASE_URL）查佇列，不另外拿密碼。
sweep=$(compose exec -T worker python -c '
import os
import sys

import psycopg

query = """
    SELECT j.status::text,
           now() - max(e.at) < make_interval(mins => %s)
      FROM procrastinate_jobs AS j
      JOIN procrastinate_events AS e ON e.job_id = j.id
     WHERE j.task_name = %s
     GROUP BY j.id, j.status
     ORDER BY j.id DESC
     LIMIT 1
"""
with psycopg.connect(os.environ["DATABASE_URL"], connect_timeout=5) as connection:
    row = connection.execute(query, (int(sys.argv[1]), "sweep")).fetchone()
print("沒有紀錄" if row is None else f"{row[0]} {'recent' if row[1] else 'old'}")
' "${SWEEP_MAX_AGE_MINUTES}" 2>/dev/null || echo "查不到")
if [[ "${sweep}" == "succeeded recent" ]]; then
  pass "最近一次 sweep 是 succeeded，在 ${SWEEP_MAX_AGE_MINUTES} 分鐘內"
else
  fail "最近一次 sweep：${sweep}（要 succeeded 而且在 ${SWEEP_MAX_AGE_MINUTES} 分鐘內；剛裝 crontab 的話等下一個 15 分鐘整點過後再跑）"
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
