#!/usr/bin/env bash
# 示範站的冒煙測試（Story 13.6、ADR-0086）。Kevin 在自己的電腦上、部署或發佈之後執行：
#
#   ./deploy/demo-smoke.sh <示範站網址>
#
# 網址只當參數傳入，不寫進 repo，也不印出來。只發 GET，不改任何東西。
# 還要登入才看得到的時候（公開之前）：把瀏覽器裡的 CF_Authorization cookie 放進環境變數
# RADAR_DEMO_SMOKE_COOKIE（docs/deploy/demo.md 有不留在指令紀錄裡的做法）。cookie 只經標準輸入交給
# curl，不出現在指令列與程序清單，不印出來；不跟著轉址走，所以不會送到別的主機。
#
# 需要 curl 與 python3（只用標準函式庫）；要在 repo 裡跑，會讀 config/ 與安全標頭的設定。
#
# 檢查（全部做完才判斷；任何一項沒過，退出碼 1）：
#  1. 首頁是頁面殼、六個安全標頭一字不差；它載入的程式讀 /data/，不讀 /preview/。
#  2. data/manifest.json 讀得到、每次都重新確認、三個讀數是數字。
#  3. manifest 列的每個檔都拿得到，大小與 SHA-256 相符，標成長期快取。
#  4. 直接打開一篇論文的網址，回的是頁面殼。
#  5. 不存在的 /data/ 路徑與 /preview/manifest.json 回 404 的 JSON，不快取。
#  6. 排除清單（config/demo_publishers.yaml）的期刊：每一篇都只有書目，沒有完整內容。
#
# Python 的段落用 here-doc 直接接指令，不放進 $(…)：macOS 的 bash 3.2 會把裡面的引號配錯。
set -euo pipefail

ROOT=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)

url=${1:-}
url=${url%/}
# http 只給本機模式用，cookie 才不會不加密送出去。
if [[ $# -ne 1 ]] ||
  [[ ! "${url}" =~ ^(https://[a-z0-9.-]+|http://(127\.0\.0\.1|localhost))(:[0-9]+)?$ ]]; then
  echo "用法：$0 <示範站網址>（https:// 開頭、小寫，後面不要接路徑）" >&2
  exit 2
fi
cookie=${RADAR_DEMO_SMOKE_COOKIE:-}
unset RADAR_DEMO_SMOKE_COOKIE
if [[ -n "${cookie}" && ! "${cookie}" =~ ^[A-Za-z0-9._-]+$ ]]; then
  echo "RADAR_DEMO_SMOKE_COOKIE 的格式不對（只會有英數字、點、底線、減號；只貼值，不貼名稱）。" >&2
  exit 2
fi

work=$(mktemp -d)
trap 'rm -rf "${work}"' EXIT

FAILED=0
pass() { echo "  [過] $*"; }
fail() {
  echo "  [沒過] $*"
  FAILED=1
}

# get <路徑> <名稱>：內容放 $work/<名稱>.body、標頭放 $work/<名稱>.headers，狀態碼放 status。
get() {
  rm -f "${work}/$2.body" "${work}/$2.headers"
  status=$(
    { [[ -z "${cookie}" ]] || printf 'header = "Cookie: CF_Authorization=%s"\n' "${cookie}"; } |
      curl -q --config - --silent --max-time 60 --output "${work}/$2.body" \
        --dump-header "${work}/$2.headers" --write-out '%{http_code}' "${url}$1"
  ) || status="連不上"
  touch "${work}/$2.body" "${work}/$2.headers"
}

# header <名稱> <標頭>：那一次回應的標頭值（沒有就是空的）。
header() {
  tr -d '\r' < "${work}/$1.headers" | awk -v want="$2" '
    { at = index($0, ": ") }
    at && tolower(substr($0, 1, at - 1)) == tolower(want) { print substr($0, at + 2); exit }'
}

check_security_headers() { # <名稱> <說明>
  local expected name
  while IFS=$'\t' read -r name expected; do
    if [[ "$(header "$1" "${name}")" != "${expected}" ]]; then
      fail "$2：${name} 不對或沒有"
      return
    fi
  done < "${work}/security-headers"
  pass "$2：安全標頭都對"
}

is_shell() { grep -q 'id="root"' "${work}/$1.body"; }

python3 - "${ROOT}/radar/entrypoints/api/security_headers.json" > "${work}/security-headers" <<'PYTHON'
import json
import sys

for name, value in json.load(open(sys.argv[1], encoding="utf-8")).items():
    print(name, value, sep="\t")
PYTHON

echo "== 1. 首頁"
get / home
if [[ "$(header home Location)" =~ ^https://[a-z0-9-]+\.cloudflareaccess\.com/ ]]; then
  fail "被轉去 Cloudflare Access 的登入頁：沒有給 cookie，或 cookie 過期了。後面沒有做"
  exit 1
fi
if [[ "${status}" == 200 ]] && is_shell home; then
  pass "/ → 200，是頁面殼"
else
  fail "/ → ${status}，或內容不是頁面殼"
fi
check_security_headers home "首頁"
: > "${work}/scripts"
for script in $(grep -oE '/assets/[A-Za-z0-9._-]+\.js' "${work}/home.body" | sort -u); do
  get "${script}" script
  [[ "${status}" == 200 ]] || fail "首頁載入的程式拿不到（${status}）"
  cat "${work}/script.body" >> "${work}/scripts"
done
if grep -q '/preview/' "${work}/scripts"; then
  fail "首頁的程式讀 /preview/：建置時沒有設 VITE_DEMO_DATA_BASE=/data/"
elif grep -q '/data/' "${work}/scripts"; then
  pass "首頁的程式讀 /data/"
else
  fail "首頁的程式裡找不到 /data/"
fi

echo "== 2. data/manifest.json"
get /data/manifest.json manifest
if [[ "${status}" == 200 ]]; then
  pass "/data/manifest.json → 200"
else
  fail "/data/manifest.json → ${status}（還沒有發佈過的話，先匯出一次）"
fi
[[ "$(header manifest Cache-Control)" == no-cache ]] || fail "manifest 沒有標成每次重新確認"
check_security_headers manifest "manifest"
# 印匯出編號與三個讀數；檔案清單（路徑、大小、雜湊）放進 $work/files。路徑不合規則的不去拿。
if python3 - "${work}/manifest.body" "${work}/files" > "${work}/summary" 2> /dev/null <<'PYTHON'
import json
import re
import sys

manifest = json.load(open(sys.argv[1], encoding="utf-8"))
summary = [
    manifest["summary"][name]
    for name in ("paper_count", "with_abstract_count", "new_this_week_count")
]
files = manifest["files"]
assert all(type(value) is int for value in summary) and files
assert all(re.fullmatch(r"[0-9]+-[0-9]+/(papers/)?[a-z0-9-]+\.json", f["path"]) for f in files)
with open(sys.argv[2], "w", encoding="utf-8") as out:
    for f in files:
        print(f["path"], int(f["size"]), f["sha256"], file=out)
print(
    f"匯出編號 {manifest['export_id']}，資料截至 {manifest['snapshot']['as_of']}："
    "論文 {} 篇、有摘要 {} 篇、本週新增 {} 篇".format(*summary)
)
PYTHON
then
  pass "$(< "${work}/summary")"
else
  fail "manifest 的內容不對（不是 JSON、三個讀數不是數字，或檔案清單有問題）"
  : > "${work}/files"
fi

echo "== 3. manifest 列的檔"
mkdir "${work}/data"
total=0
good=0
while read -r path size sha256; do
  total=$((total + 1))
  get "/data/${path}" file
  actual=$(python3 -c '
import hashlib
import sys

content = open(sys.argv[1], "rb").read()
print(len(content), hashlib.sha256(content).hexdigest())' "${work}/file.body")
  if [[ "${status}" != 200 || "${actual}" != "${size} ${sha256}" ]]; then
    fail "${path} → ${status}，或內容和 manifest 對不上"
  elif [[ "$(header file Cache-Control)" != *immutable* ]]; then
    fail "${path} 沒有標成長期快取"
  else
    good=$((good + 1))
    mv "${work}/file.body" "${work}/data/$(tr / _ <<< "${path#*/}")"
  fi
done < "${work}/files"
if [[ "${total}" -gt 0 && "${good}" -eq "${total}" ]]; then
  pass "${total} 個檔的大小與雜湊都相符"
else
  fail "${total} 個檔裡只有 ${good} 個沒問題"
fi

echo "== 4. 直接打開一篇論文"
paper=$(python3 -c '
import json
import sys

print(json.load(open(sys.argv[1], encoding="utf-8"))["id"][0])' \
  "${work}/data/papers-index.json" 2> /dev/null) || paper=""
if [[ ! "${paper}" =~ ^[0-9a-f-]{36}$ ]]; then
  fail "論文索引讀不到，沒有論文可以打開"
else
  get "/papers/${paper}" paper
  if [[ "${status}" == 200 ]] && is_shell paper; then
    pass "/papers/${paper} → 200，是頁面殼"
  else
    fail "/papers/${paper} → ${status}，或內容不是頁面殼"
  fi
  check_security_headers paper "論文頁"
fi

echo "== 5. 不該有的路徑"
for path in /data/999999999-1/home.json /data/not-a-file.json /preview/manifest.json; do
  get "${path}" missing
  if [[ "${status}" == 404 && "$(header missing Content-Type)" == application/json* &&
    "$(header missing Cache-Control)" == no-store ]] && ! is_shell missing; then
    pass "${path} → 404 的 JSON，不快取"
  else
    fail "${path} → ${status}，要是 404 的 JSON，而且不快取"
  fi
done
check_security_headers missing "404"

echo "== 6. 不公開完整內容的期刊"
# 資料檔裡沒有出版社：把排除清單的期刊換成代號，再看那幾本的每一篇。
if python3 - "${ROOT}/config" "${work}/data" > "${work}/result" 2> /dev/null <<'PYTHON'
import json
import re
import sys
from pathlib import Path

config, data = map(Path, sys.argv[1:])


def issn(text: str) -> str:
    return re.sub(r"[^0-9X]", "", text.upper())


def stop(reason: str) -> None:
    print(reason)
    sys.exit(1)


ISSN_LINE = r"""\s*(?:- )?issn_l: ["']?([0-9]{4}-?[0-9]{3}[0-9Xx])\b"""
publishers = (config / "demo_publishers.yaml").read_text(encoding="utf-8")
_, found, listed = publishers.partition("\nexcluded_journals:\n")
excluded = {issn(value) for value in re.findall(rf"^{ISSN_LINE}", listed, re.M)}
if not found or not excluded:
    stop("config/demo_publishers.yaml 裡讀不到排除的期刊")
keys = set()
key = ""
for line in (config / "journals.yaml").read_text(encoding="utf-8").splitlines():
    if match := re.match(r"\s*- key: (\S+)", line):
        key = match[1]
    elif (match := re.match(ISSN_LINE, line)) and issn(match[1]) in excluded:
        keys.add(key)
if not keys:
    stop("config/journals.yaml 裡找不到排除的期刊")

index = json.loads((data / "papers-index.json").read_text(encoding="utf-8"))
positions = [at for at, journal in enumerate(index["journal"]) if journal in keys]
if not positions:
    stop("這一版沒有這些期刊的論文，沒辦法確認")
papers = {}
for shard in sorted(data.glob("papers_*.json")):
    for paper in json.loads(shard.read_text(encoding="utf-8"))["papers"]:
        papers[paper["biblio"]["biblio"]["id"]] = paper
for at in positions:
    paper = papers[index["id"][at]]
    if set(paper) != {"biblio", "full"} or paper["full"] is not None or index["has_full_content"][at]:
        stop(f"/papers/{index['id'][at]} 有不該公開的完整內容：馬上照「緊急下架」做")
print(f"{len(positions)} 篇都只有書目，例如 /papers/{index['id'][positions[0]]}")
PYTHON
then
  pass "$(< "${work}/result")"
else
  result=$(< "${work}/result")
  fail "${result:-資料檔讀不懂，沒辦法確認}"
fi

echo
if [[ "${FAILED}" -eq 0 ]]; then
  echo "冒煙測試通過。"
else
  echo "冒煙測試沒過：上面標「沒過」的項目。"
fi
exit "${FAILED}"
