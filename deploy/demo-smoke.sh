#!/usr/bin/env bash
# 示範站的冒煙測試（Story 13.6、ADR-0086）。Kevin 在自己的電腦上、部署或發佈之後執行：
#
#   ./deploy/demo-smoke.sh <示範站網址>
#
# 網址只當參數傳入，不寫進 repo，也不印出來。只發 GET，不改任何東西。
#
# 還要登入才看得到的時候（公開之前）：把瀏覽器裡的 CF_Authorization cookie 放進環境變數
# RADAR_DEMO_SMOKE_COOKIE（docs/deploy/demo.md 有不留在終端機裡的做法）。它是登入憑證，所以：
#  - 先不帶它問一次首頁，真的被轉去 Cloudflare Access 的登入頁、而且這張憑證就是那個登入頁發的，才開始
#    送；網址填錯時一次都不會送（填到別人的、也用 Access 登入的網站也一樣）。
#  - 只送 https，不跟著轉址走。
#  - 只經標準輸入交給 curl，不出現在指令列與程序清單，也不印出來。
#
# 需要 curl 與 python3（只用標準函式庫）；要在 repo 裡跑，會讀 config/、安全標頭的設定與
# demo-openapi.json（示範站每一種資料檔有哪些欄位）。
#
# 檢查（全部做完才判斷；任何一項沒過，退出碼 1）：
#  1. 首頁是頁面殼、六個安全標頭一字不差、每次都重新確認；它載入的程式真的是程式，讀 /data/，不讀 /preview/。
#  2. data/manifest.json 讀得到、每次都重新確認、三個讀數是數字；列的檔都是同一版，而且一個都沒少。
#  3. manifest 列的每個檔都拿得到，大小與 SHA-256 相符，標成長期快取，安全標頭都在。
#  4. 直接打開一篇論文的網址，回的是頁面殼，每次都重新確認。
#  5. 不存在的 /data/ 路徑與 /preview/manifest.json 回 404 的 JSON，不快取，安全標頭都在。
#  6. 排除清單（config/demo_publishers.yaml）的期刊：每一篇都只有書目，沒有完整內容，也沒有多出來的欄位。
#
# Python 的段落用 here-doc 直接接指令，不放進 $(…)：macOS 的 bash 3.2 會把裡面的引號配錯。
set -euo pipefail

ROOT=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)

url=${1:-}
url=${url%/}
# http 只給本機模式用。
if [[ $# -ne 1 ]] ||
  [[ ! "${url}" =~ ^(https://[a-z0-9.-]+|http://(127\.0\.0\.1|localhost))(:[0-9]+)?$ ]]; then
  echo "用法：$0 <示範站網址>（https:// 開頭、小寫，後面不要接路徑）" >&2
  exit 2
fi
secret=${RADAR_DEMO_SMOKE_COOKIE:-}
unset RADAR_DEMO_SMOKE_COOKIE
if [[ -n "${secret}" && ! "${secret}" =~ ^[A-Za-z0-9._-]+$ ]]; then
  echo "RADAR_DEMO_SMOKE_COOKIE 的格式不對（只會有英數字、點、底線、減號；只貼值，不貼名稱）。" >&2
  exit 2
fi
if [[ -n "${secret}" && "${url}" != https://* ]]; then
  echo "帶登入憑證時，網址要是 https:// 開頭：憑證不能不加密送出去。" >&2
  exit 2
fi
# get 只送這一個；下面確認過目的地，才把憑證放進來。
cookie=""

work=$(mktemp -d)
trap 'rm -rf "${work:?}"' EXIT

FAILED=0
pass() { echo "  [過] $*"; }
fail() {
  echo "  [沒過] $*"
  FAILED=1
}

# get <路徑> <名稱>：內容放 $work/<名稱>.body、標頭放 $work/<名稱>.headers，狀態碼放 status。
get() {
  # 先清空：連不上時 curl 不會寫檔，不能看到上一次的內容。
  : > "${work}/$2.body"
  : > "${work}/$2.headers"
  status=$(
    { [[ -z "${cookie}" ]] || printf 'header = "Cookie: CF_Authorization=%s"\n' "${cookie}"; } |
      curl -q --config - --silent --max-time 60 --output "${work}/$2.body" \
        --dump-header "${work}/$2.headers" --write-out '%{http_code}' "${url}$1"
  ) || status="連不上"
}

# header <名稱> <標頭>：那一次回應的標頭值；沒有就是空的，同名的接在一起。
# 前面可能先送了別的回應（例如 103），標頭檔裡會有好幾段，只看最後一段。
header() {
  tr -d '\r' < "${work}/$1.headers" | awk -v want="$2" '
    /^HTTP\// { value = ""; next }
    { at = index($0, ":") }
    at && tolower(substr($0, 1, at - 1)) == tolower(want) {
      one = substr($0, at + 1)
      gsub(/^[ \t]+|[ \t]+$/, "", one)
      value = value (value == "" ? "" : ", ") one
    }
    END { print value }'
}

# wrong_security_header <名稱>：第一個不對或沒有的安全標頭；都對就是空的。
wrong_security_header() {
  local name expected
  while IFS=$'\t' read -r name expected; do
    if [[ "$(header "$1" "${name}")" != "${expected}" ]]; then
      echo "${name}"
      return
    fi
  done < "${work}/security-headers"
}

check_security_headers() { # <名稱> <說明>
  local wrong
  wrong=$(wrong_security_header "$1")
  if [[ -z "${wrong}" ]]; then
    pass "$2：安全標頭都對"
  else
    fail "$2：${wrong} 不對或沒有"
  fi
}

# 頁面殼不能被瀏覽器留住：前端換版之後，舊的頁面會去拿已經不在的程式。
check_revalidated() { # <名稱> <說明>
  local cache
  cache=$(header "$1" Cache-Control)
  case ", ${cache}," in
    *", no-cache,"* | *", max-age=0,"*) pass "$2：每次打開都重新確認" ;;
    *) fail "$2：瀏覽器會留著舊的頁面（Cache-Control：${cache:-沒有}）" ;;
  esac
}

is_shell() { grep -q 'id="root"' "${work}/$1.body"; }

to_login() { [[ "$(header "$1" Location)" =~ ^https://[a-z0-9-]+\.cloudflareaccess\.com/ ]]; }

python3 - "${ROOT}/radar/entrypoints/api/security_headers.json" > "${work}/security-headers" <<'PYTHON'
import json
import sys

for name, value in json.load(open(sys.argv[1], encoding="utf-8")).items():
    print(name, value, sep="\t")
PYTHON

if [[ -n "${secret}" ]]; then
  echo "== 0. 先確認這個網址要登入，才送登入憑證"
  get / login
  if [[ "${status}" == "連不上" ]]; then
    fail "連不上這個網址，憑證沒有送出去"
    exit 1
  elif [[ "${status}" != 30[1-8] ]] || ! to_login login; then
    fail "這個網址沒有要登入，憑證沒有送出去：檢查網址，或已經公開就不要帶憑證"
    exit 1
  fi
  # 憑證（JWT）中間那一段寫著是哪個登入頁發的（iss）。
  issuer=$(printf '%s' "${secret}" | python3 -c '
import base64
import json
import sys

payload = sys.stdin.read().split(".")[1]
print(json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))["iss"])' \
    2> /dev/null) || issuer=""
  if [[ -z "${issuer}" || "$(header login Location)" != "${issuer%/}/"* ]]; then
    fail "這張憑證不是這個網址的登入頁發的，憑證沒有送出去：檢查網址，或重新複製一次"
    exit 1
  fi
  pass "不帶憑證會被轉去 Cloudflare Access 的登入頁，憑證也是它發的"
  cookie=${secret}
fi

echo "== 1. 首頁"
get / home
if to_login home; then
  fail "被轉去 Cloudflare Access 的登入頁：沒有給 cookie，或 cookie 過期了。後面沒有做"
  exit 1
fi
if [[ "${status}" == 200 ]] && is_shell home; then
  pass "/ → 200，是頁面殼"
else
  fail "/ → ${status}，或內容不是頁面殼"
fi
check_security_headers home "首頁"
check_revalidated home "首頁"
: > "${work}/scripts"
javascript='^(text|application)/javascript *(;|$)'
scripts=$(grep -oE '/assets/[A-Za-z0-9._-]+\.js' "${work}/home.body" | sort -u) || scripts=""
for script in ${scripts}; do
  get "${script}" script
  if [[ "${status}" != 200 ]]; then
    fail "首頁載入的程式拿不到（${status}）"
  elif [[ ! "$(header script Content-Type)" =~ ${javascript} ]]; then
    fail "${script} 不是程式：檔不見的時候，拿到的會是一頁 HTML"
  fi
  cat "${work}/script.body" >> "${work}/scripts"
done
if [[ -z "${scripts}" ]]; then
  fail "首頁沒有載入任何程式"
elif grep -q '/preview/' "${work}/scripts"; then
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
# 要有哪些檔，照 demo-openapi.json 列的。
if python3 - "${work}/manifest.body" "${ROOT}/demo-openapi.json" "${work}/files" \
  > "${work}/summary" 2> /dev/null <<'PYTHON'
import json
import re
import sys

manifest, openapi = (json.load(open(path, encoding="utf-8")) for path in sys.argv[1:3])


def stop(reason: str) -> None:
    print(reason)
    sys.exit(1)


summary = [
    manifest["summary"][name]
    for name in ("paper_count", "with_abstract_count", "new_this_week_count")
]
if not all(type(value) is int for value in summary):
    stop("三個讀數不是數字")
export_id, files = manifest["export_id"], manifest["files"]
paths = [f["path"] for f in files]
if not re.fullmatch(r"[0-9]+-[0-9]+", export_id) or not all(
    re.fullmatch(rf"{export_id}/(papers/)?[a-z0-9-]+\.json", path) for path in paths
):
    stop("列的檔不是同一版的，或路徑不合規則")
if len(set(paths)) != len(paths):
    stop("同一個檔列了兩次")
for path in openapi["paths"]:
    if "{export_id}/" in path and "{shard}" not in path:
        name = path.rpartition("/")[2]
        if f"{export_id}/{name}" not in paths:
            stop(f"少了 {name}")
if not any(path.startswith(f"{export_id}/papers/") for path in paths):
    stop("沒有任何一個論文檔")
with open(sys.argv[3], "w", encoding="utf-8") as out:
    for f in files:
        print(f["path"], int(f["size"]), f["sha256"], file=out)
print(
    f"匯出編號 {export_id}，資料截至 {manifest['snapshot']['as_of']}："
    "論文 {} 篇、有摘要 {} 篇、本週新增 {} 篇".format(*summary)
)
PYTHON
then
  pass "$(< "${work}/summary")"
else
  reason=$(< "${work}/summary")
  fail "manifest 的內容不對：${reason:-不是 JSON，或少了欄位}"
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
  wrong=$(wrong_security_header file)
  if [[ "${status}" != 200 || "${actual}" != "${size} ${sha256}" ]]; then
    fail "${path} → ${status}，或內容和 manifest 對不上"
  elif [[ "$(header file Cache-Control)" != "private, max-age=31536000, immutable" ]]; then
    fail "${path} 沒有照規定標成長期快取"
  elif [[ -n "${wrong}" ]]; then
    fail "${path}：${wrong} 不對或沒有"
  else
    good=$((good + 1))
    mv "${work}/file.body" "${work}/data/$(tr / _ <<< "${path#*/}")"
  fi
done < "${work}/files"
if [[ "${total}" -gt 0 && "${good}" -eq "${total}" ]]; then
  pass "${total} 個檔的大小、雜湊與標頭都相符"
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
  check_revalidated paper "論文頁"
fi

echo "== 5. 不該有的路徑"
is_not_found() {
  python3 -c '
import json
import sys

sys.exit(json.load(open(sys.argv[1], encoding="utf-8")) != {"error": "not_found"})' \
    "${work}/missing.body" 2> /dev/null
}
for path in /data/999999999-1/home.json /data/not-a-file.json /preview/manifest.json; do
  get "${path}" missing
  wrong=$(wrong_security_header missing)
  if [[ "${status}" != 404 || "$(header missing Content-Type)" != application/json* ||
    "$(header missing Cache-Control)" != no-store ]] || ! is_not_found; then
    fail "${path} → ${status}，要是 404 的 JSON，而且不快取"
  elif [[ -n "${wrong}" ]]; then
    fail "${path}：${wrong} 不對或沒有"
  else
    pass "${path} → 404 的 JSON，不快取，安全標頭都對"
  fi
done

echo "== 6. 不公開完整內容的期刊"
# 資料檔裡沒有出版社：把排除清單的期刊換成代號，再看那幾本的每一篇。
if python3 - "${ROOT}/config" "${work}/data" "${ROOT}/demo-openapi.json" \
  > "${work}/result" 2> /dev/null <<'PYTHON'
import json
import re
import sys
from pathlib import Path

config, data, openapi = map(Path, sys.argv[1:])


def issn(text: str) -> str:
    return re.sub(r"[^0-9X]", "", text.upper())


def stop(reason: str) -> None:
    print(reason)
    sys.exit(1)


ISSN_LINE = r"""\s*(?:- )?issn_l: ["']?([0-9]{4}-?[0-9]{3}[0-9Xx])\b"""
publishers = (config / "demo_publishers.yaml").read_text(encoding="utf-8")
listed = publishers.partition("\nexcluded_journals:\n")[2]
# 只讀到下一個頂層的鍵為止；行首可以是空白、註解或清單的 `-`。
listed = re.split(r"^[^\s#-]", listed, maxsplit=1, flags=re.M)[0]
found = re.findall(rf"^{ISSN_LINE}", listed, re.M)
if not found or len(found) != len(re.findall(r"^\s*- ", listed, re.M)):
    stop("config/demo_publishers.yaml 裡排除的期刊讀不到，或有一筆讀不懂")
excluded = {issn(value) for value in found}
journals = {}  # ISSN-L → 期刊代號
key = ""
for line in (config / "journals.yaml").read_text(encoding="utf-8").splitlines():
    if match := re.match(r"\s*- key: (\S+)", line):
        key = match[1]
    elif (match := re.match(ISSN_LINE, line)) and issn(match[1]) in excluded:
        journals[issn(match[1])] = key
if lost := excluded - journals.keys():
    stop(f"config/journals.yaml 裡找不到排除的期刊：{'、'.join(sorted(lost))}")
keys = set(journals.values())

index = json.loads((data / "papers-index.json").read_text(encoding="utf-8"))
papers = [
    paper
    for shard in sorted(data.glob("papers_*.json"))
    for paper in json.loads(shard.read_text(encoding="utf-8"))["papers"]
]
by_id = {paper["biblio"]["biblio"]["id"]: paper for paper in papers}
if len(by_id) != len(papers) or sorted(by_id) != sorted(index["id"]):
    stop("論文索引和論文檔裡的論文不是同一批")
# 索引用期刊代號找、論文檔用 ISSN-L 找，要找到同一批：其中一邊把某一篇標成別的期刊時才抓得到。
in_index = {
    at for at, journal in zip(index["id"], index["journal"], strict=True) if journal in keys
}
in_papers = {
    at
    for at, paper in by_id.items()
    if issn(paper["biblio"]["biblio"]["journal_issn_l"] or "") in excluded
}
if differ := in_index ^ in_papers:
    stop(f"/papers/{min(differ)} 是哪一本期刊，論文索引和論文檔寫的不一樣")
if not in_index:
    stop("這一版沒有這些期刊的論文，沒辦法確認")

schemas = json.loads(openapi.read_text(encoding="utf-8"))["components"]["schemas"]
KINDS = {
    "object": dict,
    "array": list,
    "string": str,
    "integer": int,
    "boolean": bool,
    "null": type(None),
}


def odd(value: object, schema: dict, where: str) -> str:
    """第一個規格裡沒有的欄位、或型別不對的值在哪裡（往下每一層都看）；都對就是空的。"""
    for option in schema.get("anyOf", [schema]):
        if "$ref" in option:
            option = schemas[option["$ref"].rpartition("/")[2]]
        if type(value) is not KINDS.get(option["type"]):
            continue
        inside = []
        if isinstance(value, dict):
            known = option["properties"]
            inside = [(f"{where}.{name}", item, known.get(name)) for name, item in value.items()]
        elif isinstance(value, list):
            inside = [(where, item, option["items"]) for item in value]
        for place, item, expected in inside:
            if expected is None:
                return place
            if found := odd(item, expected, place):
                return found
        return ""
    return where


in_full = dict(zip(index["id"], index["has_full_content"], strict=True))
for at in sorted(in_index):
    paper = by_id[at]
    biblio = paper["biblio"]
    if (
        set(paper) != {"biblio", "full"}
        or paper["full"] is not None
        or in_full[at] is not False
        or biblio["has_full_content"] is not False
        or biblio["demo_eligible"] is not False
    ):
        stop(f"/papers/{at} 有不該公開的完整內容：馬上照「緊急下架」做")
    if place := odd(biblio, {"$ref": "DemoPaperBiblio"}, "biblio"):
        stop(f"/papers/{at} 的書目多了不該有的東西（{place}）：馬上照「緊急下架」做")
looked = "、".join(f"{key} {index['journal'].count(key)} 篇" for key in sorted(keys))
print(f"{len(in_index)} 篇都只有書目（{looked}），例如 /papers/{min(in_index)}")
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
