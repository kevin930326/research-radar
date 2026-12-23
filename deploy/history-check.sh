#!/usr/bin/env bash
# 公開之前檢查 git 歷史（Story 13.6）：整個歷史（所有分支與 tag）裡出現過哪些不該公開的檔案。
# Kevin 在自己的電腦上執行，大約一、兩分鐘：
#
#   ./deploy/history-check.sh
#
# **只印路徑、commit 與筆數，不印任何檔案內容**：只用列路徑與 commit 的 git 指令；找信箱時比對到的字只在管線裡判斷是不是測試網域，
# 印出來的只有檔名。印出來的清單等於指路，不要貼到公開的地方（PR、issue、commit 訊息）。
#
# 只列出來給人判斷，不分好壞：退出碼 0 是「查完了」，不是「沒有問題」。不改寫歷史、不刪任何東西。
#
# 六類檔案看整個歷史（刪掉的也算）；「看起來像信箱的字串」只看每個分支與 tag 的最新版，不看二進位檔。
# 掃不到的：GitHub 上每個 PR 的 refs/pull/*、已經刪掉的分支。金鑰與密碼另外用 gitleaks 掃（CI 每次都掃整個歷史）。
set -euo pipefail

cd "$(dirname "${BASH_SOURCE[0]}")"
cd "$(git rev-parse --show-toplevel)"
if [[ "$(git rev-parse --is-shallow-repository)" != "false" ]]; then
  echo "這份 clone 只有一部分歷史，查不完整：先跑 git fetch --unshallow" >&2
  exit 1
fi

# 固定用位元組比對，中文路徑在每一種語系設定下結果都一樣。
export LC_ALL=C
SEP=$'\001'
TAB=$'\t'

# 每個路徑第一次出現的 commit，一行一個「commit<TAB>路徑」，舊的在前。
# -z：路徑含空白、中文、引號都照原樣；-c：只在合併的 commit 裡才出現的檔也算。
# tr 把分隔用的 NUL 換成換行，路徑裡真的有換行時換成 SEP，還是同一行。
first_seen() {
  git --no-replace-objects -c log.showRoot=true log --all --date-order --reverse --no-show-signature \
    -c --no-relative --name-only -z --format='%x02%H' |
    tr '\000\n' "\n$SEP" |
    awk -v sep="$SEP" '
      { while (substr($0, 1, 1) == sep) $0 = substr($0, 2) }
      $0 == "" { next }
      substr($0, 1, 1) == "\002" { commit = substr($0, 2, 40); next }
      !($0 in seen) { seen[$0] = 1; print commit "\t" $0 }
    '
}
HISTORY=$(first_seen)

# 印一類：標題、筆數、逐筆「commit 路徑」。條件是 awk 的式子：path 是小寫的路徑，base 是小寫的檔名。
report() {
  local title=$1 condition=$2 mark=${3:-'""'}
  printf '%s\n' "$HISTORY" | awk -F "$TAB" -v title="$title" '
    {
      original = substr($0, length($1) + 2)
      path = tolower(original)
      base = path
      sub(/^.*\//, "", base)
    }
    path != "" && ('"$condition"') { lines[++count] = "  " substr($1, 1, 12) "  " original '"$mark"' }
    END {
      printf "\n== %s：%d 筆\n", title, count
      for (i = 1; i <= count; i++) print lines[i]
    }
  '
}

echo "檢查的範圍：$(git rev-list --all --count) 個 commit、$(git for-each-ref refs/heads refs/remotes refs/tags | wc -l | tr -d ' ') 個分支與 tag、$(printf '%s\n' "$HISTORY" | wc -l | tr -d ' ') 個出現過的路徑"
echo "每一行是「第一次出現的 commit　路徑」"

report ".env（.example、.sample、.template 結尾的範本除外）" \
  '(base ~ /^\.env($|\.|rc$)/ || base ~ /\.env$/) && base !~ /\.(example|sample|template)$/'
report "試算表與 CSV" 'base ~ /\.(xls|xlsx|xlsm|xlsb|ods|numbers|csv|tsv)(\.(gz|zip))?$/'
report "資料庫的傾印檔、資料庫檔與 SQL" 'base ~ /\.(sql|dump|pgdump|backup|bak|db|sqlite|sqlite3)(\.(gz|zip|xz|zst))?$/'
report "金標準標註 gold_label（tests/golden/ 除外）" 'path ~ /gold[-_ ]?label|金標準/ && path !~ /^tests\/golden\//'
report "圖片與影片" \
  'base ~ /\.(png|jpg|jpeg|gif|webp|avif|svg|heic|bmp|tif|tiff|ico|psd|mp4|m4v|mov|webm|mkv|avi)$/'
report "PDF" 'base ~ /\.pdf$/' '(path ~ /^tests\/fixtures\// ? "" : "　← 不在 tests/fixtures/")'

# 看起來像信箱的字串：比對到的字只進 awk 判斷網域，不印。
TIPS=()
while IFS= read -r tip; do TIPS+=("$tip"); done < <(git for-each-ref --format='%(objectname)' refs/heads refs/remotes refs/tags | sort -u)

mail_paths() {
  local status=0
  # 一個比對結果一行：「<版本>:<路徑><NUL><比對到的字>」。找不到任何一筆時 git grep 的退出碼是 1，不是錯誤。
  # @ 前面只比一個字：只要網域就夠判斷，而且設計稿裡內嵌字型那種很長的一行也不會變慢。
  git --no-replace-objects grep -I -o -z --full-name --no-line-number --no-column --no-color \
    -E '[A-Za-z0-9._%+-]@[A-Za-z0-9.-]+\.[A-Za-z][A-Za-z]+' "${TIPS[@]}" || status=$?
  [[ $status -le 1 ]]
}
MAIL=$(
  mail_paths | tr '\000' "$SEP" | awk -F "$SEP" '
    NF < 2 { next }
    {
      domain = tolower($2)
      sub(/^.*@/, "", domain)
      if (domain ~ /(^|\.)example\.(com|org|net)$/ || domain ~ /\.(test|invalid|example|localhost)$/) next
      path = $1
      sub(/^[^:]*:/, "", path)
      if (!(path in seen)) { seen[path] = 1; print path }
    }
  '
)
# 路徑第一次出現的 commit 從上面那一份查。
printf '%s\n' "$MAIL" | awk -F "$TAB" -v title="看起來像信箱的字串（每個分支與 tag 的最新版；example.com、.test、.invalid 這類測試網域除外）" '
  NR == FNR { if ($0 != "") wanted[$0] = 1; next }
  { path = substr($0, length($1) + 2) }
  path in wanted { lines[++count] = "  " substr($1, 1, 12) "  " path }
  END {
    printf "\n== %s：%d 筆\n", title, count
    for (i = 1; i <= count; i++) print lines[i]
  }
' - <(printf '%s\n' "$HISTORY")
