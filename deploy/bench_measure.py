#!/usr/bin/env python3
"""量測環境的記憶體量測（Story 6.3、ADR-0079；量法照 ADR-0003 2026-11-14 那一節）。

先 `deploy/bench.sh up`，再在 repo 根目錄執行（只用標準函式庫，不 import radar）：

    python3 deploy/bench_measure.py --out <輸出資料夾>            # 每項 3 次
    python3 deploy/bench_measure.py --out <資料夾> --runs 1 --scale 0.02 --idle-seconds 1   # 試跑

做的事：

1. 只碰 Compose 專案 `radar-bench`：docker 指令只有兩種開頭——`COMPOSE`（`-p radar-bench`
   `-f compose.bench.yaml`、不讀 .env）與 `DOCKER_INSPECT`（只用固定的 `--format` 讀兩個 compose
   標籤與容器的狀態、啟動時間、重啟次數）。設了 `DOCKER_HOST`、`DOCKER_CONTEXT` 就不做。
   `tests/arch/test_bench_env.py` 守。
2. 開始之前：api、worker 容器的 compose 專案標籤是 `radar-bench`、工作目錄標籤是這個 clone；在 api、
   worker 容器裡各跑一次 `radar bench check`（啟動時同一套三道保護），沒過就停。
3. `radar bench session` 在量測資料庫建 `bench@example.test` 與 session（不經 Tunnel、Access），
   之後經 `127.0.0.1:18000` 呼叫 api 建批次、上傳（沒勾下載聲明：讀完就刪，不進 `pdf/`）。
   HTTP 不走代理、不跟轉址；結束時登出（撤銷 session），登出失敗結束碼非 0。
4. 執行時在暫存資料夾產生 PDF（一份接近 50 MiB、兩份大的而且圖多的、一份第一頁文字內容流很大的），
   量完就刪，不進 repo。
5. 每一項量之前重啟那個容器，確認是**新的一次啟動**（`StartedAt` 和重啟前不同）。記憶體從
   cgroup 讀：`sampler`（compose.bench.yaml 的容器，唯讀掛 `/sys/fs/cgroup`、不是特權容器）開始時讀
   `memory.max`、`memory.peak`、`memory.events`，**負載開始之前**核對 `memory.max` 是 api 300 MiB／
   worker 450 MiB（不是就停）；中間每 50 ms 讀一次 `memory.current` 取最大值；結束時再讀一次。
   `memory.peak` 從那次重啟算起，**包含重啟到量完之間的啟動峰值**。剩餘＝`memory.max −
   max(memory.peak, 取樣最大值)`。OOM 用重啟之後的絕對值：`oom`、`oom_kill` 分開記，都要是 0。
   `StartedAt`、`RestartCount` 在 `compose restart` 一回來、等就緒**之前**就讀（受控重啟不增加
   `RestartCount`，2026-12-10 在這台 Mac 實測），等就緒的每一輪、就緒時、量完時都要和它一樣。
6. 每一次讀檔都從**同一個項目**讀結果：資料庫（工作狀態、項目狀態、頁數、有沒有標題、暫存刪了沒）
   加 worker 日誌裡這個項目的「讀好了／讀不了」紀錄（讀不了的原因），再看 worker 本機的暫存資料夾
   清空了沒。全部符合才算成功；失敗的那一次不進餘裕表、另外列。第一頁文字內容流很大的 PDF 讀不了、
   原因是 `memory_limit`，而且其餘條件（工作 `succeeded`、項目 `failed`、暫存照規則留著、本機暫存
   清空）都成立時，照實另列（這本身就是要的數據），不算失敗。
7. 每一項開始前，procrastinate 佇列裡不能有任何 todo／doing 的工作（有就有期限地等它結束；
   等不到，那一次算失敗、之後的不量；不刪工作、不改佇列）。
   兩個 `radar enqueue sweep` 的項目（單獨跑、讀檔的同時跑）：worker 容器裡同一個 watcher（`sh`）
   不睡地一輪一輪看 `/proc`，用同一個時鐘（`date +%s%N`）記兩個 enqueue 行程與讀檔子行程各自的
   PID、第一次看到、最後一次看到。區間取保守的一側（第一次看到＝那一輪看完之後的時間、最後一次
   看到＝那一輪開始之前的時間），一定落在行程真正的生命期之內；watcher 沒看到的短暫重疊不算。
   判定只用這些區間：單獨那一項要兩個 enqueue 同時存活，讀檔那一項要三者同時存活；外層 shell
   記的時間只留著當參考。watcher 一輪的間隔（最大、平均）寫進結果。讀檔子行程只接受恰好一個，
   而且要「本次辨認工作開始之後才出現、本次工作結束時已經消失」（和資料庫的事件時間比；資料庫
   與 worker 容器在同一台 Docker 主機的核心上，同一個時鐘）。兩個 enqueue 逐行程收結束碼與輸出：
   一個排入、一個「已經在排隊」，或兩個都排入而且第二筆在第一筆離開 todo 之後才排入；排入的
   工作 ID 要恰好是開始之後的 sweep，而且都 `succeeded`；開始之後的辨認工作恰好一筆、是這次
   上傳的項目。
8. 某一次量測中途出錯（例如 worker 被核心砍掉、容器結束）：已經量好的結果照樣寫檔，那一次記失敗，
   之後的項目不量，結束碼 1。
9. 每一項量 `--runs` 次（預設 3），結果寫成 JSON 與 Markdown 表到 `--out`。`--scale` 不是 1 時，
   項目名稱與輸出都標「試跑」。有任何失敗、中途停下或登出失敗，結束碼是 1。
10. 最後一項（2026-12-19 加，epic-6e「決定 A」）：worker **行程**已經載入 Anthropic 程式庫時，
   讀 50 MiB 的同時跑兩個 `radar enqueue sweep`。正式的 worker 第一次做 LLM 工作時才 import 這個
   程式庫、之後一直留著；量測環境沒有金鑰（第三道保護），平常的路一定在建 provider 之前就停下、
   不會 import。所以重啟 worker 之前在 worker 容器裡放標記檔 `LLM_LIBRARY_MARKER`，
   compose.bench.yaml 的 worker 指令看到它就在同一個行程裡先 import `radar.adapters.anthropic`、
   印一行 `LLM_LIBRARY_EVENT`，再跑同一個 `main()`（三道保護照舊）。只 import，不建 client、
   不讀金鑰、不送請求。其他項目重啟 worker 之前一律先拿掉標記，就緒後確認這次啟動**沒有**那一行
   （要先在這次啟動的日誌看到 `WORKER_START_EVENT` 才算；日誌查不到就停、寫「無法確認」）；
   這一項確認恰好一行、PID 是 1（容器的主行程）、模組數大於 0，量完再確認一次（中間沒有又啟動
   一次），接著拿掉標記、重啟 worker 回到一般狀態。中途當掉留下標記（或 worker 行程還
   載入著）：下一次跑在前置檢查過了之後、第一項之前先拿掉標記，worker 行程載入過就重啟
   （api 收 50 MiB 那一項也要 worker 讀完），結果一樣。只有通過前置檢查（含三道保護）才會拿掉
   標記；被保護擋下（例如上一次留下的資料讓資料庫不是空的）就停在那裡、標記還留著，照
   docs/bench.md 重建量測環境（容器重建，標記也一起消失）再跑。這次啟動的紀錄查不到（例如日誌被
   輪替掉）也停，訊息寫怎麼處理（`START_RECORD_MISSING_HINT`）。報表另列一節：每次的證據、失敗那幾次
   已經量到的峰值與 OOM，和沒載入的同一情境比最少剩餘（只比較成功的輪次）少了多少。只 import、
   不建 client、不解析回應，所以量到的是**下限**：正式的 worker 做過 AI 工作之後還會多一些，
   判斷時要留安全距離。

項目：api 閒置、api 收 50 MiB、worker 閒置、worker 讀 50 MiB（子行程在 worker 容器裡，數字是
兩者合計）、同時兩個 `radar enqueue sweep`、worker 讀 50 MiB 的同時跑兩個 `radar enqueue sweep`、
worker 讀圖多的 PDF（兩種）、worker 讀第一頁文字很多的 PDF、讀它的同時跑兩個 `radar enqueue sweep`、
（最後）worker 行程已載入 Anthropic 程式庫時讀 50 MiB 的同時跑兩個 `radar enqueue sweep`。
"""

import argparse
import json
import os
import re
import select
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, BinaryIO

ROOT = Path(__file__).resolve().parents[1]
PROJECT = "radar-bench"
COMPOSE_FILE = ROOT / "compose.bench.yaml"
# docker 指令的開頭之一：一定是 radar-bench 這個專案、這份 compose 檔，不讀 repo 根目錄的 .env。
COMPOSE: tuple[str, ...] = (
    "docker",
    "compose",
    "--env-file",
    "/dev/null",
    "-p",
    PROJECT,
    "-f",
    str(COMPOSE_FILE),
)
# docker 指令的開頭之二：只讀容器的兩個 compose 標籤（專案、工作目錄）與狀態、啟動時間、重啟次數，
# 一定帶 --format（不帶會印出整份設定，含環境變數）。
DOCKER_INSPECT: tuple[str, ...] = (
    "docker",
    "inspect",
    "--format",
    '{{index .Config.Labels "com.docker.compose.project"}}'
    '|{{index .Config.Labels "com.docker.compose.project.working_dir"}}'
    "|{{.State.Status}}|{{.State.StartedAt}}|{{.RestartCount}}",
)
# 設了任何一個，docker 可能連到別台或別的 context：不量。
DOCKER_TARGET_VARIABLES = ("DOCKER_HOST", "DOCKER_CONTEXT")
API_BASE = "http://127.0.0.1:18000"
SESSION_COOKIE = "__Host-radar_session"
BENCH_DATABASE = "radar_bench"
MIB = 1024 * 1024
# config/uploads.yaml 的 max_file_mib（50）；「50 MiB 的 PDF」做成比上限少一點，收得下。
MAX_FILE_BYTES = 50 * MIB
# compose.bench.yaml 的 mem_limit（300m、450m＝MiB）：cgroup 的 memory.max 一定要是這兩個值。
EXPECTED_LIMIT_BYTES = {"api": 300 * MIB, "worker": 450 * MIB}
SAMPLE_INTERVAL_MS = 50
SAMPLER_NAME = "radar-bench-sampler"
SAMPLER_READY_TIMEOUT_SECONDS = 120
SAMPLER_EXIT_TIMEOUT_SECONDS = 60
READY_TIMEOUT_SECONDS = 180
JOB_TIMEOUT_SECONDS = 600
# 工作做完之後，等 worker 日誌出現這個項目的讀檔紀錄的上限（秒）。
LOG_TIMEOUT_SECONDS = 60
# 等子行程出現的上限（秒）：上傳 50 MiB 加上 worker 接到工作。
CHILD_TIMEOUT_SECONDS = 300
HTTP_TIMEOUT_SECONDS = 900
POLL_SECONDS = 0.5
CONTAINER_ID = re.compile(r"[0-9a-f]{64}")
# 讀檔子行程（radar/adapters/pdf 的 CHILD_MODULE）。寫成正規式，grep 自己的指令列不會對到自己。
CHILD_PATTERN = r"radar[.]adapters[.]pdf[.]child"
# 讀不了、但照實記錄的原因（第一頁文字很多的 PDF 超過子行程的記憶體上限）。
EXPECTED_READ_FAILURES = frozenset({"memory_limit"})
# `radar enqueue sweep` 印的結果（radar/entrypoints/cli 的 enqueue）。
QUEUED_TEXT = "已排入 sweep"
ALREADY_QUEUED_TEXT = "sweep 已經在排隊"
# 排入時的日誌（radar/adapters/jobs 的 enqueue）：帶排入的工作 ID。
QUEUED_LOG_EVENT = "已排入工作"
# worker 讀完一份的日誌（radar/services/uploads 的 identify_upload）。
READ_OK_EVENT = "辨認：讀好了"
READ_FAILED_EVENT = "辨認：讀不了"
# 「worker 已載入 Anthropic 程式庫」那一項（做的事第 10 點）：標記檔的位置（worker 容器裡）與
# worker 行程 import 完印的那一行（compose.bench.yaml 的 worker 指令；
# tests/arch/test_bench_llm_library.py 核對兩邊一樣）。
LLM_LIBRARY_MARKER = "/tmp/radar-bench-llm-library"
LLM_LIBRARY_EVENT = "量測：worker 行程已載入 Anthropic 程式庫"
# 這一項的名稱＝沒載入的同一情境的名稱加這個字尾（報表拿它找對照的那一項）。
LLM_LIBRARY_SUFFIX = "-llm-library"
# worker 開始接工作之前一定記的那一行（radar/entrypoints/worker/main.py 的 run_until_signal；
# tests/arch/test_bench_llm_library.py 核對兩邊一樣）：判「這次啟動沒有載入」的正面證據。
WORKER_START_EVENT = "worker 啟動"
# 等不到這次啟動的紀錄時停下的訊息最後那一段：怎麼處理（2026-12-19 第三輪）。日誌有輪替
# （compose.bench.yaml 的 `x-logging`），worker 跑很久、那一行被輪替掉也會走到這裡。
START_RECORD_MISSING_HINT = (
    "。這次啟動的日誌可能已經被輪替掉（compose.bench.yaml 每個容器只留 3 份、每份 10 MiB）："
    "先 deploy/bench.sh down 再 deploy/bench.sh up（容器重建，標記也一起消失）再重跑；"
    "up 時三道保護沒過，照 docs/bench.md「手動刪掉量測資料庫與 bench/ 底下的檔案」重建量測環境"
)

# 在 sampler 容器裡跑（python -I -c）：找到容器的 cgroup（只收兩種標準路徑），讀開始的值、印
# `ready <開始的值 JSON>`，之後每 interval 讀一次 memory.current，stdin 關掉就讀結束的值、
# 印一行 JSON。
SAMPLER_PY = r"""
import json, os, re, select, sys
interval = int(sys.argv[1]) / 1000
ids = sys.argv[2:]
def find(cid):
    if not re.fullmatch("[0-9a-f]{64}", cid):
        sys.exit("容器 ID 不對")
    for path in ("/sys/fs/cgroup/docker/" + cid,
                 "/sys/fs/cgroup/system.slice/docker-" + cid + ".scope"):
        if os.path.isfile(path + "/memory.current"):
            return path
    sys.exit("找不到容器的 cgroup：" + cid[:12])
def read(path, name):
    with open(path + "/" + name) as f:
        value = f.read().split()[0]
    return None if value == "max" else int(value)
def events(path):
    found = {}
    with open(path + "/memory.events") as f:
        for line in f:
            key, value = line.split()
            found[key] = int(value)
    return {"oom": found.get("oom", 0), "oom_kill": found.get("oom_kill", 0)}
def snapshot(path):
    return {"current": read(path, "memory.current"), "peak": read(path, "memory.peak"),
            "limit": read(path, "memory.max"), "events": events(path)}
paths = {cid: find(cid) for cid in ids}
start = {cid: snapshot(p) for cid, p in paths.items()}
highest = {cid: start[cid]["current"] for cid in ids}
samples = 0
print("ready " + json.dumps(start), flush=True)
while True:
    ready, _, _ = select.select([sys.stdin], [], [], interval)
    for cid, p in paths.items():
        highest[cid] = max(highest[cid], read(p, "memory.current"))
    samples += 1
    if ready:
        break
result = {cid: {"start": start[cid], "end": snapshot(p), "max_current": highest[cid]}
          for cid, p in paths.items()}
print(json.dumps({"samples": samples, "containers": result}), flush=True)
"""

# 在 worker 容器裡跑（sh -c）的 watcher。$1 是模式：`child`＝先等讀檔子行程出現再起兩個 enqueue、
# 一直看到子行程與兩個 enqueue 都結束；`none`＝直接起兩個 enqueue、看到它們都結束。$2 是期限（秒）。
#
# 每一輪：（`child` 模式）用 grep 找指令列是讀檔子行程的行程、讀每個看過的行程的 /proc/<pid>/stat，
# 再記一次時間（`date +%s%N`，同一個時鐘）。這一輪的檢查都落在上一輪的時間與這一輪的時間之間，所以
# 這一輪看到還活著的行程，「最後一次看到」記上一輪的時間（不晚於它真正結束）、第一次看到時「第一次
# 看到」記這一輪的時間（不早於它真正出現）；子行程另外記「出現在這個時間之後」（前一輪還沒看到它：
# 前一輪開始之前的時間）與「消失在這個時間之前」（第一輪看不到它的那一輪的時間）。行程用 PID 加
# /proc 的 starttime 認，不是殭屍才算活著；enqueue 要 comm 已經是 `radar`（exec 之後）才算。
# 期限到了印 `deadline`、結束碼 3。看完印：
#   watch <模式> <開始> <結束> <輪數> <最大間隔>
#   proc enqueue <1|2> <pid> <starttime> <第一次看到> <最後一次看到>
#   proc child <pid> <starttime> <第一次看到> <最後一次看到> <出現在這之後> <消失在這之前>
#   enqueue <1|2> <起的時間> <看到結束的時間> <結束碼>      （外層 shell 的時間，只當參考）
#   @@ output 1／@@ output 2（各自的輸出）、@@ end
# 沒有值的欄位印 `-`。第一輪看完印 `ready`（量測腳本看到才開始上傳）。
WATCH_SH = (
    r"""
mode=$1
out=$(mktemp -d)
kids=
p1=
p2=
e1_start=
e2_start=
e1_first=
e2_first=
e1_last=
e2_last=
g1=
g2=
l0=
status=0
rounds=0
maxgap=0
stat_of() {
  read -r _a s_comm s_state _b _c _d _e _f _g _h _i _j _k _l _m _n _o _p _q _r _s s_start _t \
    2>/dev/null <"/proc/$1/stat"
}
living() {
  stat_of "$1" || return 1
  case $s_state in Z|X|x) return 1 ;; esac
  return 0
}
enqueue_alive() {
  eval "pid=\$p$1 start=\$e$1_start"
  alive=0
  if [ -n "$pid" ] && living "$pid"; then
    if [ -z "$start" ]; then
      if [ "$s_comm" = "(radar)" ]; then start=$s_start; alive=1; fi
    elif [ "$s_start" = "$start" ]; then
      alive=1
    fi
  fi
  eval "e$1_start=\$start a$1=\$alive"
}
scan_kids() {
  for f in $(grep -a -l -e '"""
    + CHILD_PATTERN
    + r"""' /proc/[0-9]*/cmdline 2>/dev/null); do
    pid=${f#/proc/}
    pid=${pid%/cmdline}
    case $pid in ''|*[!0-9]*) continue ;; esac
    if stat_of "$pid"; then key=${pid}_$s_start; else key=${pid}_gone; fi
    case " $kids " in
      *" $key "*) ;;
      *) kids="$kids $key"; eval "k_${key}_after=\$before" ;;
    esac
  done
  alive_kids=
  for key in $kids; do
    pid=${key%%_*}
    start=${key#*_}
    if [ "$start" != gone ] && living "$pid" && [ "$s_start" = "$start" ]; then
      alive_kids="$alive_kids $key"
    else
      eval "[ -n \"\${k_${key}_gone-}\" ] || k_${key}_gone=now"
    fi
  done
}
launch() {
  l0=$(date +%s%N)
  (exec radar enqueue sweep >"$out/1" 2>&1) &
  p1=$!
  (exec radar enqueue sweep >"$out/2" 2>&1) &
  p2=$!
}
deadline=$(( $(date +%s) + $2 ))
begin=$(date +%s%N)
prev=$begin
before=-
while :; do
  alive_kids=
  if [ "$mode" = child ]; then scan_kids; fi
  enqueue_alive 1
  enqueue_alive 2
  now=$(date +%s%N)
  rounds=$((rounds + 1))
  gap=$((now - prev))
  if [ "$gap" -gt "$maxgap" ]; then maxgap=$gap; fi
  for key in $kids; do
    eval "[ \"\${k_${key}_gone-}\" != now ] || k_${key}_gone=\$now"
  done
  for key in $alive_kids; do
    eval "[ -n \"\${k_${key}_first-}\" ] || k_${key}_first=\$now; k_${key}_last=\$prev"
  done
  if [ "$a1" = 1 ]; then [ -n "$e1_first" ] || e1_first=$now; e1_last=$prev; fi
  if [ "$a2" = 1 ]; then [ -n "$e2_first" ] || e2_first=$now; e2_last=$prev; fi
  if [ "$rounds" = 1 ]; then echo ready; fi
  if [ -z "$p1" ]; then
    if [ "$mode" = none ] || [ -n "$alive_kids" ]; then launch; fi
  else
    if [ -z "$g1" ] && ! living "$p1"; then g1=$now; fi
    if [ -z "$g2" ] && ! living "$p2"; then g2=$now; fi
    if [ -n "$g1" ] && [ -n "$g2" ] && [ -z "$alive_kids" ]; then break; fi
  fi
  if [ $((now / 1000000000)) -gt "$deadline" ]; then
    echo deadline
    status=3
    break
  fi
  before=$prev
  prev=$now
done
c1=-
c2=-
if [ -n "$p1" ]; then wait "$p1"; c1=$?; wait "$p2"; c2=$?; fi
echo "watch $mode $begin $now $rounds $maxgap"
echo "proc enqueue 1 ${p1:--} ${e1_start:--} ${e1_first:--} ${e1_last:--}"
echo "proc enqueue 2 ${p2:--} ${e2_start:--} ${e2_first:--} ${e2_last:--}"
for key in $kids; do
  eval "first=\${k_${key}_first:--} last=\${k_${key}_last:--}"
  eval "after=\${k_${key}_after:--} gone=\${k_${key}_gone:--}"
  echo "proc child ${key%%_*} ${key#*_} $first $last $after $gone"
done
if [ -n "$p1" ]; then
  echo "enqueue 1 $l0 ${g1:--} $c1"
  echo "enqueue 2 $l0 ${g2:--} $c2"
fi
echo "@@ output 1"; cat "$out/1" 2>/dev/null
echo "@@ output 2"; cat "$out/2" 2>/dev/null
echo "@@ end"
rm -rf "$out"
exit "$status"
"""
)

# 在 worker 容器裡跑（sh -c）：$1 是 `on`（放標記檔）或 `off`（拿掉），做完印
# `marker on`／`marker off`（實際的狀態，不是收到的參數）。其他參數結束碼 2。
LLM_LIBRARY_SH = (
    r"""
case $1 in
  on) : >"""
    + LLM_LIBRARY_MARKER
    + r""" ;;
  off) rm -f """
    + LLM_LIBRARY_MARKER
    + r""" ;;
  *) echo "unknown $1"; exit 2 ;;
esac
if [ -e """
    + LLM_LIBRARY_MARKER
    + r""" ]; then echo "marker on"; else echo "marker off"; fi
"""
)

# worker 本機放讀檔暫存檔的資料夾（radar/entrypoints/bootstrap 的 PDF_WORK_DIR_NAME）裡還有
# 幾個東西：印 `count <數>`。資料夾不在是 0；在但不是資料夾、或列舉失敗（看 `ls` 自己的結束碼，
# 不經管線），印別的、結束碼 4（量測腳本判這一次失敗，不當成已清空）。
LOCAL_WORK_SH = r"""
d="${TMPDIR:-/tmp}/radar-upload"
if [ ! -e "$d" ]; then echo "count 0"; exit 0; fi
if [ ! -d "$d" ]; then echo "not-a-directory"; exit 4; fi
if ! list=$(ls -A "$d"); then echo "list-failed"; exit 4; fi
if [ -z "$list" ]; then
  echo "count 0"
else
  n=$(printf '%s\n' "$list" | wc -l)
  echo "count $((n))"
fi
"""


class BenchError(Exception):
    """量測沒辦法繼續（保護沒過、容器沒起來、上限不對、逾時、容器在量測中結束）。"""


class NotRunningError(BenchError):
    """`compose ps` 找不到服務的容器：確定沒在跑（`container_id`）。其他讀不到的情況是
    `BenchError`。"""


# --- docker（只經 COMPOSE 與 DOCKER_INSPECT） ---------------------------------------------------


def compose(*args: str, stdin: str | None = None, check: bool = True) -> str:
    result = subprocess.run(
        [*COMPOSE, *args], input=stdin, capture_output=True, text=True, check=False
    )
    if check and result.returncode != 0:
        raise BenchError(f"docker compose {args[0]} 失敗：{result.stderr.strip()[-800:]}")
    return result.stdout


@dataclass(frozen=True)
class ContainerInfo:
    """`docker inspect --format` 讀到的：compose 標籤（專案、工作目錄）、狀態、啟動時間、
    重啟次數。"""

    project: str
    working_dir: str
    status: str
    started_at: str
    restart_count: int


def parse_container_info(text: str) -> ContainerInfo:
    head, status, started_at, count = text.strip().rsplit("|", 3)
    project, _, working_dir = head.partition("|")
    return ContainerInfo(project, working_dir, status, started_at, int(count))


def container_info(cid: str) -> ContainerInfo:
    """容器的 compose 標籤與狀態（只讀 `DOCKER_INSPECT` 固定的那幾項）。"""
    if not CONTAINER_ID.fullmatch(cid):
        raise BenchError("容器 ID 不是 64 碼十六進位")
    result = subprocess.run([*DOCKER_INSPECT, cid], capture_output=True, text=True, check=False)
    if result.returncode != 0:
        raise BenchError(f"讀不到容器的狀態：{result.stderr.strip()[-300:]}")
    try:
        return parse_container_info(result.stdout)
    except ValueError:
        raise BenchError("容器的狀態讀不出來") from None


def psql(sql: str, **variables: str | int) -> list[list[str]]:
    """在量測的 db 容器裡、對量測資料庫跑唯讀查詢（`default_transaction_read_only`）；值一律經 psql
    變數（`:'名稱'`、`:名稱`）帶進去，不拼進 SQL。每列以 | 分隔。"""
    arguments = [
        "exec", "-T", "-e", "PGOPTIONS=-c default_transaction_read_only=on", "db",
        "psql", "--username", "postgres", "--dbname", BENCH_DATABASE, "--no-psqlrc",
        "--tuples-only", "--no-align", "--set", "ON_ERROR_STOP=1",
    ]  # fmt: skip
    for name, value in variables.items():
        arguments += ["--set", f"{name}={value}"]
    out = compose(*arguments, stdin=sql + "\n")
    return [line.split("|") for line in out.splitlines() if line]


def services() -> dict[str, dict[str, Any]]:
    rows: dict[str, dict[str, Any]] = {}
    for line in compose("ps", "--format", "json").splitlines():
        if line.strip():
            record = json.loads(line)
            rows[str(record["Service"])] = record
    return rows


def container_id(service: str) -> str:
    """服務的完整容器 ID（只收 64 碼十六進位的一個；沒在跑丟 BenchError）。"""
    cid = compose("ps", "--quiet", "--no-trunc", service).strip()
    if not cid:
        raise NotRunningError(f"radar-bench 的 {service} 沒在跑；先執行 deploy/bench.sh up")
    if not CONTAINER_ID.fullmatch(cid):
        raise BenchError(f"radar-bench 的 {service} 的容器 ID 不是一個 64 碼十六進位")
    return cid


Abort = Callable[[], list[str]]


def wait_until(
    what: str,
    condition: Callable[[], bool],
    timeout: float = READY_TIMEOUT_SECONDS,
    abort: Abort | None = None,
) -> None:
    """有條件的等：每 POLL_SECONDS 看一次 `condition()`，到了就回，超過 `timeout` 秒就停。

    `abort()` 回非空的問題清單時（例如量測中的容器結束或重啟了）立刻停，不等到期限。
    """
    deadline = time.monotonic() + timeout
    while not condition():
        if abort is not None:
            problems = abort()
            if problems:
                raise BenchError(f"等 {what} 時：{'；'.join(problems)}")
        if time.monotonic() > deadline:
            raise BenchError(f"等 {what} 超過 {timeout:g} 秒")
        time.sleep(POLL_SECONDS)


# --- 容器的這一次啟動 ----------------------------------------------------------------------------


@dataclass(frozen=True)
class Instance:
    """量一項之前重啟出來的那一次啟動：之後的檢查都對它比。"""

    service: str
    cid: str
    started_at: str
    restart_count: int


# 受控的 `compose restart` 讓 `RestartCount` 增加多少：2026-12-10 在這台 Mac（Docker Desktop）實測，
# api、worker 各重啟兩次都還是 0（`RestartCount` 只算重啟策略自己重啟的次數）。
CONTROLLED_RESTART_COUNT_STEP = 0


def new_start_problems(before: ContainerInfo, after: ContainerInfo) -> list[str]:
    """重啟之後是不是新的一次啟動（`StartedAt` 變了）、在跑，而且 `RestartCount` 只照受控重啟的規則
    變（多出來的是重啟策略自己又重啟過，例如就緒前被 OOM 砍掉）。"""
    problems: list[str] = []
    if after.started_at == before.started_at:
        problems.append(f"重啟後 StartedAt 沒變（{after.started_at}），不是新的一次啟動")
    if after.status != "running":
        problems.append(f"重啟後狀態是 {after.status}")
    expected_count = before.restart_count + CONTROLLED_RESTART_COUNT_STEP
    if after.restart_count != expected_count:
        problems.append(
            f"重啟後 RestartCount 是 {after.restart_count}，應該是 {expected_count}"
            "（容器自己又重啟過）"
        )
    return problems


def instance_problems(expected: Instance, cid: str | None, info: ContainerInfo | None) -> list[str]:
    """量完時容器還是同一次啟動：在跑、沒換容器、`StartedAt` 與 `RestartCount` 沒變。"""
    name = expected.service
    if cid is None or info is None:
        return [f"{name} 沒在跑（量測中結束了）"]
    problems: list[str] = []
    if cid != expected.cid:
        problems.append(f"{name} 換了容器")
    if info.status != "running":
        problems.append(f"{name} 的狀態是 {info.status}")
    if info.started_at != expected.started_at:
        problems.append(f"{name} 在量測中重啟了（StartedAt {info.started_at}）")
    if info.restart_count != expected.restart_count:
        problems.append(
            f"{name} 的 RestartCount 從 {expected.restart_count} 變成 {info.restart_count}"
        )
    return problems


def check_instance(expected: Instance) -> list[str]:
    try:
        cid = container_id(expected.service)
    except BenchError:
        return instance_problems(expected, None, None)
    return instance_problems(expected, cid, container_info(cid))


def latest_worker_row() -> int:
    rows = psql("SELECT coalesce(max(id), 0) FROM procrastinate_workers;")
    return int(rows[0][0])


def restart(service: str) -> Instance:
    """重啟 `service`、等它好了（api：健康檢查；worker：**這次重啟之後**才登記的那一列），回這一次
    啟動。

    `compose restart` 一回來、等就緒**之前**就讀容器的 `StartedAt`、`RestartCount`，確認是新的一次
    啟動、沒換容器、`RestartCount` 照受控重啟的規則；等就緒的每一輪與就緒時都要和它一樣（就緒前
    又重啟過，就不會被當成這一次的起點）。

    worker：重啟之前先拿掉 `LLM_LIBRARY_MARKER`，就緒後確認這次啟動**沒有**載入 Anthropic 程式庫
    （上一次中途當掉留下標記，也不會混進其他項目）。"""
    return _restart(service, llm_library=False)


def restart_with_llm_library() -> Instance:
    """重啟 worker，這一次啟動的 worker 行程先載入 Anthropic 程式庫（做的事第 10 點）：重啟之前
    放 `LLM_LIBRARY_MARKER`，就緒後確認這次啟動的日誌恰好有一行 `LLM_LIBRARY_EVENT`（等到出現，
    有期限）。其餘和 `restart("worker")` 一樣。"""
    return _restart("worker", llm_library=True)


def set_llm_library_marker(on: bool) -> None:
    """在 worker 容器裡放（`on`）或拿掉 `LLM_LIBRARY_MARKER`；印出來的實際狀態不對就停。

    worker 容器沒在跑（例如上一次量到一半被砍、停著）就停，不硬跑 `compose exec`：標記在容器的
    可寫層，先 `deploy/bench.sh up` 讓它跑起來，重跑時前置檢查之後會先拿掉
    （`worker_back_to_normal`）。"""
    word = "on" if on else "off"
    try:
        container_id("worker")
    except NotRunningError:
        # 只有確定停著才給 `bench.sh up` 的提示；其他讀不到的原因（compose 失敗、ID 不對）
        # 照原訊息往上丟。
        raise BenchError(
            f"worker 沒在跑，沒辦法把載入標記設成 {word}（上一次量到一半可能還留著）；"
            "先執行 deploy/bench.sh up 再重跑：重跑時會先拿掉標記，worker 行程載入過就重啟"
        ) from None
    out = compose(
        "exec", "-T", "worker", "sh", "-c", LLM_LIBRARY_SH, "radar-bench-llm-library", word
    )
    if out.strip() != f"marker {word}":
        raise BenchError(f"worker 容器裡的載入標記沒有設成 {word}：{out.strip()[-200:]}")


def worker_logs(since: str) -> str:
    """worker 容器 `since`（這次啟動的 `StartedAt`）之後的日誌。"""
    return compose("logs", "--no-color", "--no-log-prefix", "--since", since, "worker")


def worker_start_record(since: str, abort: Abort | None = None) -> str:
    """worker 這次啟動（`since` 之後）的日誌，等到有正面證據才回：`LLM_LIBRARY_EVENT`（載入了）或
    `WORKER_START_EVENT`（行程進到開始接工作那一步；載入的話那一行一定在它前面）。等不到（日誌是空的、
    讀不到這次啟動的紀錄）就停、寫「無法確認」，不當成沒載入。"""
    text = ""

    def found() -> bool:
        nonlocal text
        text = worker_logs(since)
        return bool(llm_library_events(text) or log_events(text, WORKER_START_EVENT))

    try:
        wait_until("worker 這次啟動的紀錄", found, LOG_TIMEOUT_SECONDS, abort=abort)
    except BenchError as exc:
        raise BenchError(
            f"無法確認 worker 這次啟動有沒有載入 Anthropic 程式庫：{exc}{START_RECORD_MISSING_HINT}"
        ) from None
    return text


def worker_back_to_normal() -> bool:
    """worker 回到一般狀態：拿掉 `LLM_LIBRARY_MARKER`；這次啟動的 worker 行程載入過 Anthropic
    程式庫（上一次量到一半當掉，或剛量完最後一項）就等佇列空了再 `restart("worker")`（照它的
    確認方式：新的一次啟動、就緒、這次啟動沒有載入）。回有沒有重啟。worker 沒在跑就停
    （`set_llm_library_marker`）；這次啟動的日誌查不到正面證據也停（`worker_start_record`）。"""
    set_llm_library_marker(False)
    started_at = container_info(container_id("worker")).started_at
    if not llm_library_events(worker_start_record(started_at)):
        return False
    wait_queue_idle()
    restart("worker")
    return True


def llm_library_record(since: str) -> tuple[list[str], dict[str, Any] | None]:
    """這次啟動載入 Anthropic 程式庫的紀錄（見 `judge_llm_library`；要恰好一行）。"""
    return judge_llm_library(worker_logs(since), expected=True)


def _restart(service: str, *, llm_library: bool) -> Instance:
    if service == "worker":
        set_llm_library_marker(llm_library)
    elif llm_library:
        raise BenchError("只有 worker 能先載入 Anthropic 程式庫")
    before_cid = container_id(service)
    before = container_info(before_cid)
    worker_row = latest_worker_row() if service == "worker" else 0
    compose("restart", service)
    cid = container_id(service)
    first = container_info(cid)
    problems = new_start_problems(before, first)
    if cid != before_cid:
        problems.append("重啟換了容器")
    if problems:
        raise BenchError(f"{service}：{'；'.join(problems)}")
    instance = Instance(service, cid, first.started_at, first.restart_count)

    def changed() -> list[str]:
        return check_instance(instance)

    if service == "api":
        wait_until(
            "api 健康",
            lambda: services().get("api", {}).get("Health") == "healthy",
            abort=changed,
        )
    else:
        wait_until(
            "worker 接上佇列",
            lambda: (
                services().get("worker", {}).get("State") == "running"
                and latest_worker_row() > worker_row
            ),
            abort=changed,
        )
    problems = changed()
    if problems:
        raise BenchError(f"就緒時：{'；'.join(problems)}")
    if service == "worker":
        if llm_library:
            # worker 行程 import 完才進 main()，就緒（登記到佇列）時通常已經在日誌裡；
            # 等到出現，有期限。
            wait_until(
                "worker 載入 Anthropic 程式庫的紀錄",
                lambda: bool(llm_library_events(worker_logs(instance.started_at))),
                LOG_TIMEOUT_SECONDS,
                abort=changed,
            )
            log = worker_logs(instance.started_at)
        else:
            # 判「沒有載入」要先看到這次啟動的正面證據（`WORKER_START_EVENT`），日誌空的不算。
            log = worker_start_record(instance.started_at, abort=changed)
        problems, _ = judge_llm_library(log, expected=llm_library)
        if problems:
            raise BenchError(f"就緒時：{'；'.join(problems)}")
    return instance


# --- 取樣 -------------------------------------------------------------------------------------


@dataclass
class Sample:
    samples: int
    containers: dict[str, dict[str, Any]]


def check_limit(service: str, limit: int | None) -> None:
    """`memory.max` 一定要是 compose 的 mem_limit（api 300 MiB／worker 450 MiB）；不是就停。"""
    expected = EXPECTED_LIMIT_BYTES[service]
    if limit != expected:
        raise BenchError(
            f"{service} 的 memory.max 是 {limit}，不是 {expected}（compose 的 mem_limit）"
        )


def start_snapshot(line: str, cid: str, service: str) -> dict[str, Any]:
    """取樣容器印的 `ready <JSON>`：讀出開始時的數字，**負載開始之前**核對 `memory.max`。"""
    word, _, payload = line.strip().partition(" ")
    if word != "ready":
        raise BenchError(f"取樣的容器沒有開始：{line.strip()[-300:]}")
    try:
        loaded = json.loads(payload)
    except ValueError:
        loaded = None
    snapshot = loaded.get(cid) if isinstance(loaded, dict) else None
    if not isinstance(snapshot, dict):
        raise BenchError("取樣的容器開始時的數字讀不出來")
    check_limit(service, snapshot.get("limit"))
    return snapshot


def _remove_sampler() -> None:
    """停掉並移除取樣容器（出錯或逾時時收拾；本來就沒有也不算錯）。

    `run --rm` 起的容器是 Docker 的自動移除（AutoRemove）：`compose kill` 停掉它，Docker 就移除。
    （`compose rm` 不處理 `run` 起的一次性容器，2026-12-10 在 Docker Compose v5.6 試過。）
    """
    compose("--profile", "measure", "kill", "sampler", check=False)


def _read_ready(process: subprocess.Popen[str]) -> str:
    """等取樣的容器印 ready，有期限。"""
    assert process.stdout is not None
    ready, _, _ = select.select([process.stdout], [], [], SAMPLER_READY_TIMEOUT_SECONDS)
    if not ready:
        return ""
    return process.stdout.readline()


@contextmanager
def sampling(instance: Instance) -> Iterator[list[Sample]]:
    """區塊執行期間每 50 ms 讀一次這個容器的 memory.current；離開區塊後結果放進回傳的串列。

    進區塊之前（負載開始之前）就核對 `memory.max`。取樣的容器名稱固定（`radar-bench-sampler`）；
    沒在期限內開始、上限不對、結束不了、區塊出錯時都用 COMPOSE 停掉並移除。區塊本身出錯時保留那個
    錯誤（取樣這邊的錯不蓋掉它）。
    """
    cid = instance.cid
    if not CONTAINER_ID.fullmatch(cid):
        raise BenchError("容器 ID 不是 64 碼十六進位")
    process = subprocess.Popen(
        [*COMPOSE, "--profile", "measure", "run", "--rm", "-T", "--name", SAMPLER_NAME,
         "sampler", "python", "-I", "-c", SAMPLER_PY, str(SAMPLE_INTERVAL_MS), cid],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
    )  # fmt: skip
    assert process.stdin is not None
    line = _read_ready(process)
    try:
        start_snapshot(line, cid, instance.service)
    except BenchError as exc:
        process.kill()
        _remove_sampler()
        _, err = process.communicate()
        detail = f"（{err.strip()[-500:]}）" if err.strip() else ""
        raise BenchError(f"{exc}{detail}") from None
    result: list[Sample] = []
    body_failed = False
    try:
        yield result
    except BaseException:
        body_failed = True
        raise
    finally:
        process.stdin.close()  # 取樣的程式看到 stdin 關掉就印結果、結束
        process.stdin = None  # communicate 不要再碰已經關掉的 stdin
        try:
            out, err = process.communicate(timeout=SAMPLER_EXIT_TIMEOUT_SECONDS)
        except subprocess.TimeoutExpired:
            process.kill()
            _remove_sampler()
            process.communicate()
            if not body_failed:
                raise BenchError("取樣的容器結束不了") from None
        else:
            if process.returncode != 0 or not out.strip():
                _remove_sampler()
                if not body_failed:
                    raise BenchError(f"取樣的容器失敗：{err.strip()[-800:]}")
            else:
                record = json.loads(out.strip().splitlines()[-1])
                result.append(Sample(record["samples"], record["containers"]))


# --- api ---------------------------------------------------------------------------------------


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """不跟轉址：session cookie 只送到 API_BASE。"""

    def redirect_request(self, *_args: Any, **_kwargs: Any) -> None:
        return None


# 不用代理（環境或系統設定的都不用）、不跟轉址。
_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect())


def bench_session() -> str:
    out = compose("exec", "-T", "api", "radar", "bench", "session")
    for line in reversed(out.splitlines()):
        if '"session_token"' in line:
            return str(json.loads(line)["session_token"])
    raise BenchError("radar bench session 沒有回 session")


def _api_request(
    token: str, method: str, path: str, body: Any, headers: dict[str, str]
) -> urllib.request.Request:
    if not path.startswith("/api/"):
        raise BenchError("只呼叫量測 api 的路徑")
    return urllib.request.Request(
        API_BASE + path,
        data=body,
        method=method,
        headers={"Cookie": f"{SESSION_COOKIE}={token}", "Origin": API_BASE, **headers},
    )


def _request(token: str, method: str, path: str, body: Any, headers: dict[str, str]) -> Any:
    request = _api_request(token, method, path, body, headers)
    try:
        with _OPENER.open(request, timeout=HTTP_TIMEOUT_SECONDS) as response:
            data = response.read()
            return json.loads(data) if data else None
    except urllib.error.HTTPError as exc:
        raise BenchError(f"{method} {path} 回 {exc.code}：{exc.read()[:300]!r}") from None


def logout(token: str) -> bool:
    """撤銷量測的 session（結束時一定做）。只看狀態碼（2xx 算成功），不解析回應內容；任何例外都印
    出來、回 False（報告照寫，記 `logout_failed`、結束碼非 0）。"""
    try:
        request = _api_request(token, "POST", "/api/v1/auth/logout", b"", {})
        with _OPENER.open(request, timeout=HTTP_TIMEOUT_SECONDS) as response:
            status = int(response.status)
    except Exception as exc:
        print(f"登出失敗：{type(exc).__name__}：{str(exc)[:300]}", file=sys.stderr)
        return False
    if not 200 <= status < 300:
        print(f"登出失敗：回 {status}", file=sys.stderr)
        return False
    return True


def upload(token: str, pdf: Path) -> str:
    """建一批（沒勾下載聲明）、傳一份，回項目 ID。"""
    batch = _request(
        token,
        "POST",
        "/api/v1/uploads",
        json.dumps({"declared": False, "share_out_of_scope": False, "file_count": 1}).encode(),
        {"Content-Type": "application/json"},
    )
    size = pdf.stat().st_size
    batch_id = str(uuid.UUID(str(batch["id"])))
    with pdf.open("rb") as body:
        item = _request(
            token,
            "PUT",
            f"/api/v1/uploads/{batch_id}/items",
            body,
            {
                "Content-Type": "application/pdf",
                "Content-Length": str(size),
                "X-Radar-Filename": urllib.parse.quote(pdf.name),
            },
        )
    return str(uuid.UUID(str(item["id"])))


# --- 讀檔的結果（同一個項目：資料庫＋worker 日誌＋本機暫存） --------------------------------


def wait_identify(item_id: str, abort: Abort | None = None) -> dict[str, Any]:
    """等辨認工作做完（succeeded／failed），回資料庫裡這個項目的狀態與讀到的東西（只有有沒有，不印
    內容）。"""
    item = str(uuid.UUID(item_id))

    def job_status() -> str | None:
        rows = psql(
            "SELECT status FROM procrastinate_jobs WHERE task_name = 'identify_upload'"
            " AND args->>'upload_item_id' = :'item_id' ORDER BY id DESC LIMIT 1;",
            item_id=item,
        )
        return rows[0][0] if rows else None

    wait_until(
        "辨認工作", lambda: job_status() in {"succeeded", "failed"}, JOB_TIMEOUT_SECONDS, abort
    )
    row = psql(
        "SELECT status, coalesce(page_count::text, ''), doi IS NOT NULL, title IS NOT NULL,"
        " tmp_deleted_at IS NOT NULL FROM upload_item WHERE id = :'item_id';",
        item_id=item,
    )[0]
    return {
        "job": job_status(),
        "item_status": row[0],
        "page_count": int(row[1]) if row[1] else None,
        "has_doi": row[2] == "t",
        "has_title": row[3] == "t",
        "tmp_deleted": row[4] == "t",
    }


def read_events(log_text: str, item_id: str) -> dict[str, Any]:
    """worker 日誌裡這個項目的讀檔紀錄：`read_logged`（"ok"、"failed"、兩種都有是 "both"、沒有是
    None）與 `failure`（最後一筆「讀不了」的 reason、detail、status；沒有是 None）。"""
    ok = False
    failure: dict[str, Any] | None = None
    for line in log_text.splitlines():
        if item_id not in line or not line.lstrip().startswith("{"):
            continue
        try:
            record = json.loads(line)
        except ValueError:
            continue
        if not isinstance(record, dict) or record.get("upload_item_id") != item_id:
            continue
        if record.get("event") == READ_OK_EVENT:
            ok = True
        elif record.get("event") == READ_FAILED_EVENT:
            failure = {key: record.get(key) for key in ("reason", "detail", "status")}
    logged = {(True, False): "ok", (False, True): "failed", (True, True): "both"}.get(
        (ok, failure is not None)
    )
    return {"read_logged": logged, "failure": failure}


def read_record(item_id: str, since: str) -> dict[str, Any]:
    """worker 日誌（`since` 之後）裡這個項目的讀檔紀錄（見 `read_events`）。"""
    out = compose("logs", "--no-color", "--no-log-prefix", "--since", since, "worker")
    return read_events(out, item_id)


def parse_local_work(output: str, returncode: int) -> int | None:
    """`LOCAL_WORK_SH` 的結果：結束碼 0 而且恰好一行 `count <數>` 才算列舉成功，回數量；其他（列舉
    失敗、不是資料夾、格式不對）回 None（`judge_read` 判失敗，不當成已清空）。"""
    lines = output.strip().splitlines()
    if returncode != 0 or len(lines) != 1:
        return None
    word, _, number = lines[0].partition(" ")
    if word != "count" or not number.isdigit():
        return None
    return int(number)


def local_work_files() -> int | None:
    """worker 本機的讀檔暫存資料夾裡還有幾個東西（讀完不管成不成功都要清空）；列舉失敗是 None。"""
    result = subprocess.run(
        [*COMPOSE, "exec", "-T", "worker", "sh", "-c", LOCAL_WORK_SH],
        capture_output=True,
        text=True,
        check=False,
    )
    return parse_local_work(result.stdout, result.returncode)


def collect_read_outcome(item_id: str, since: str, database: Mapping[str, Any]) -> dict[str, Any]:
    """同一個項目的讀檔結果：資料庫那幾欄（`wait_identify`）＋worker 日誌的讀檔紀錄（等到出現，有
    期限；成功、失敗都讀，不直接當成沒有失敗）＋本機暫存清空了沒。"""
    record: dict[str, Any] = {"read_logged": None, "failure": None}
    deadline = time.monotonic() + LOG_TIMEOUT_SECONDS
    while True:
        record = read_record(item_id, since)
        if record["read_logged"] is not None or time.monotonic() > deadline:
            break
        time.sleep(POLL_SECONDS)
    return {**database, **record, "local_work_files": local_work_files()}


# --- 工作佇列 -----------------------------------------------------------------------------------


def jobs_after(task: str, before: int) -> list[tuple[int, str, str]]:
    """`id > before` 的某種工作：（id、狀態、`upload_item_id` 參數，沒有是空字串）。"""
    rows = psql(
        "SELECT id, status, coalesce(args->>'upload_item_id', '') FROM procrastinate_jobs"
        " WHERE task_name = :'task' AND id > :before ORDER BY id;",
        task=task,
        before=int(before),
    )
    return [(int(row[0]), row[1], row[2]) for row in rows]


def busy_jobs() -> list[tuple[int, str, str]]:
    """procrastinate 佇列裡還沒做完的工作：（id、狀態、工作名稱）。`aborting` 在 procrastinate v3
    已經不用，仍一起算（保守）。"""
    rows = psql(
        "SELECT id, status, task_name FROM procrastinate_jobs"
        " WHERE status::text IN ('todo', 'doing', 'aborting') ORDER BY id;"
    )
    return [(int(row[0]), row[1], row[2]) for row in rows]


def wait_queue_idle(timeout: float = JOB_TIMEOUT_SECONDS) -> None:
    """每一項開始前：佇列裡不能有任何 todo／doing 的工作（例如前一次失敗留下的辨認工作）。有就等它
    結束（有期限）；等不到丟 BenchError（那一次算失敗、之後的不量）。不刪工作、不改佇列。"""
    try:
        wait_until("佇列裡的工作做完", lambda: not busy_jobs(), timeout)
    except BenchError as exc:
        left = busy_jobs()
        raise BenchError(f"{exc}；還沒做完的工作：{left[:5]}") from None


# 這次上傳的辨認工作與它的事件時間（資料庫的時鐘，微秒）：（id、started 幾筆、第一筆 started、
# 結束事件幾筆、最後一筆結束事件）；沒有那個事件是 None。
IdentifyJob = tuple[int, int, int | None, int, int | None]


def identify_jobs_of(item_id: str) -> list[IdentifyJob]:
    rows = psql(
        "SELECT j.id,"
        " count(*) FILTER (WHERE e.type = 'started'),"
        " coalesce((extract(epoch FROM min(e.at) FILTER (WHERE e.type = 'started'))"
        " * 1000000)::bigint::text, ''),"
        " count(*) FILTER (WHERE e.type::text IN ('succeeded', 'failed', 'aborted', 'cancelled')),"
        " coalesce((extract(epoch FROM max(e.at) FILTER"
        " (WHERE e.type::text IN ('succeeded', 'failed', 'aborted', 'cancelled')))"
        " * 1000000)::bigint::text, '')"
        " FROM procrastinate_jobs AS j LEFT JOIN procrastinate_events AS e ON e.job_id = j.id"
        " WHERE j.task_name = 'identify_upload' AND j.args->>'upload_item_id' = :'item_id'"
        " GROUP BY j.id ORDER BY j.id;",
        item_id=str(uuid.UUID(item_id)),
    )
    return [
        (
            int(row[0]),
            int(row[1]),
            int(row[2]) if row[2] else None,
            int(row[3]),
            int(row[4]) if row[4] else None,
        )
        for row in rows
    ]


def max_job_id() -> int:
    return int(psql("SELECT coalesce(max(id), 0) FROM procrastinate_jobs;")[0][0])


# 一筆 sweep：（id、狀態、排入的時間、離開 todo 的時間、排入的事件編號、離開 todo 的事件編號）。
# 兩個編號是 procrastinate_events 的 `id`：真的寫那一列時才取號，先後用它判定。兩個時間是同一列的
# `at`（資料庫的時鐘，微秒），記的是**交易開始**的時間、不是寫入的時間，只留著當紀錄。沒有那個事件
# 都是 None。
SweepJob = tuple[int, str, int | None, int | None, int | None, int | None]


def sweep_jobs_after(before: int) -> list[SweepJob]:
    """`id > before` 的 sweep 工作與它們的兩個事件：`deferred`（排入）與第一次離開 todo 的那一個
    （編號最小的 `started`／`cancelled`）。編號與時間取自同一列事件。"""
    rows = psql(
        "SELECT j.id, j.status,"
        " coalesce((extract(epoch FROM (array_agg(e.at ORDER BY e.id)"
        " FILTER (WHERE e.type = 'deferred'))[1]) * 1000000)::bigint::text, ''),"
        " coalesce((extract(epoch FROM (array_agg(e.at ORDER BY e.id)"
        " FILTER (WHERE e.type IN ('started', 'cancelled')))[1]) * 1000000)::bigint::text, ''),"
        " coalesce((min(e.id) FILTER (WHERE e.type = 'deferred'))::text, ''),"
        " coalesce((min(e.id) FILTER (WHERE e.type IN ('started', 'cancelled')))::text, '')"
        " FROM procrastinate_jobs AS j LEFT JOIN procrastinate_events AS e ON e.job_id = j.id"
        " WHERE j.task_name = 'sweep' AND j.id > :before GROUP BY j.id, j.status ORDER BY j.id;",
        before=int(before),
    )

    def number(text: str) -> int | None:
        return int(text) if text else None

    return [
        (int(row[0]), row[1], number(row[2]), number(row[3]), number(row[4]), number(row[5]))
        for row in rows
    ]


# --- 產生 PDF -------------------------------------------------------------------------------


@dataclass(frozen=True)
class PdfKind:
    name: str
    pages: int
    images_per_page: int
    total_image_bytes: int
    # 第一頁另外放多少 bytes 的文字繪製指令（不壓縮；pypdf 抽文字時整段解析）。
    first_page_text_bytes: int = 0


def pdf_kinds(scale: float) -> list[PdfKind]:
    def size(value: int) -> int:
        return max(64 * 1024, int(value * scale))

    def pages(value: int) -> int:
        return max(3, int(value * scale))

    return [
        # 接近單檔上限：3 頁、每頁 4 張大圖。
        PdfKind("large-50mib", 3, 4, size(MAX_FILE_BYTES - 256 * 1024 - 64 * 1024)),
        # 很多頁、很多小圖（頁面樹大）：1000 頁、每頁 3 張。
        PdfKind("images-many", pages(1000), 3, size(36 * MIB)),
        # 第一頁兩張巨大的圖。
        PdfKind("images-huge", 1, 2, size(48 * MIB)),
        # 第一頁的文字內容流很大（約 45 MiB 的 Tj 指令）：讀前 3 頁抽文字時真的要配置記憶體。
        PdfKind("text-heavy", 3, 1, 64 * 1024, size(45 * MIB)),
    ]


_TEXT_LINE = b"BT /F1 9 Tf 72 700 Td (radar bench text heavy line of words) Tj ET\n"


def write_pdf(path: Path, kind: PdfKind) -> None:
    """寫一份合法的 PDF：第一頁有標題與測試用的 DOI（10.5555 是測試用的前綴），每頁放幾張隨機內容
    的圖（不壓縮，所以檔案大小約等於圖的總量），第一頁可以另外接一段很大的文字內容流。
    一段一段寫，不整份放進記憶體。"""
    image_count = kind.pages * kind.images_per_page
    per_image = max(3 * 16, kind.total_image_bytes // image_count)
    width = 256
    height = max(1, per_image // (width * 3))
    first_image = 5
    page_objects = [first_image + image_count + 2 * i for i in range(kind.pages)]
    total_objects = first_image + image_count + 2 * kind.pages
    offsets: dict[int, int] = {}
    with path.open("wb") as fh:
        writer = _Writer(fh)
        writer.write(b"%PDF-1.7\n%\xe2\xe3\xcf\xd3\n")
        writer.object(offsets, 1, b"<< /Type /Catalog /Pages 2 0 R >>")
        kids = b" ".join(f"{n} 0 R".encode() for n in page_objects)
        writer.object(
            offsets, 2, b"<< /Type /Pages /Kids [" + kids + b"] /Count %d >>" % kind.pages
        )
        writer.object(offsets, 3, b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>")
        title = f"Bench {kind.name}".encode()
        writer.object(offsets, 4, b"<< /Title (" + title + b") /Producer (radar bench) >>")
        for index in range(image_count):
            header = (
                b"<< /Type /XObject /Subtype /Image /Width %d /Height %d"
                b" /ColorSpace /DeviceRGB /BitsPerComponent 8 /Length %d >>"
                % (width, height, width * height * 3)
            )
            writer.stream(offsets, first_image + index, header, width * height * 3)
        for page in range(kind.pages):
            page_object = page_objects[page]
            images = range(page * kind.images_per_page, (page + 1) * kind.images_per_page)
            resources = b" ".join(b"/Im%d %d 0 R" % (i, first_image + i) for i in images)
            content = b"BT /F1 18 Tf 72 740 Td (Bench page %d) Tj ET\n" % (page + 1)
            if page == 0:
                content += (
                    b"BT /F1 24 Tf 72 700 Td (" + title + b") Tj ET\n"
                    b"BT /F1 12 Tf 72 680 Td (doi:10.5555/bench."
                    + kind.name.encode()
                    + b") Tj ET\n"
                )
            for slot, i in enumerate(images):
                content += b"q 120 0 0 90 %d %d cm /Im%d Do Q\n" % (
                    72 + 130 * (slot % 4),
                    400 - 100 * (slot // 4),
                    i,
                )
            writer.object(
                offsets,
                page_object,
                b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792]"
                b" /Resources << /Font << /F1 3 0 R >> /XObject << " + resources + b" >> >>"
                b" /Contents %d 0 R >>" % (page_object + 1),
            )
            extra = kind.first_page_text_bytes if page == 0 else 0
            repeats = extra // len(_TEXT_LINE)
            writer.text_stream(offsets, page_object + 1, content, repeats)
        xref = writer.position
        writer.write(b"xref\n0 %d\n0000000000 65535 f \n" % total_objects)
        for number in range(1, total_objects):
            writer.write(b"%010d 00000 n \n" % offsets[number])
        writer.write(
            b"trailer\n<< /Size %d /Root 1 0 R /Info 4 0 R >>\nstartxref\n%d\n%%%%EOF\n"
            % (total_objects, xref)
        )


class _Writer:
    def __init__(self, fh: BinaryIO) -> None:
        self._fh = fh
        self.position = 0

    def write(self, data: bytes) -> None:
        self._fh.write(data)
        self.position += len(data)

    def object(self, offsets: dict[int, int], number: int, body: bytes) -> None:
        offsets[number] = self.position
        self.write(b"%d 0 obj\n" % number + body + b"\nendobj\n")

    def stream(self, offsets: dict[int, int], number: int, header: bytes, length: int) -> None:
        offsets[number] = self.position
        self.write(b"%d 0 obj\n" % number + header + b"\nstream\n")
        remaining = length
        while remaining:
            chunk = min(remaining, MIB)
            self.write(os.urandom(chunk))
            remaining -= chunk
        self.write(b"\nendstream\nendobj\n")

    def text_stream(
        self, offsets: dict[int, int], number: int, content: bytes, repeats: int
    ) -> None:
        """頁面的內容流：`content` 之後再接 `repeats` 行同樣的文字指令（一段一段寫）。"""
        offsets[number] = self.position
        length = len(content) + repeats * len(_TEXT_LINE)
        self.write(b"%d 0 obj\n<< /Length %d >>\nstream\n" % (number, length) + content)
        block = _TEXT_LINE * 4096
        remaining = repeats
        while remaining:
            count = min(remaining, 4096)
            self.write(block if count == 4096 else _TEXT_LINE * count)
            remaining -= count
        self.write(b"\nendstream\nendobj\n")


# --- 判讀（純函式，tests/unit/test_bench_measure_report.py 守） ---------------------------------


def _mib(value: int | None) -> float | None:
    return None if value is None else round(value / MIB, 1)


def container_result(sample: Sample, cid: str, service: str) -> dict[str, Any]:
    """一次量測的記憶體數字。`memory.max` 不是預期的上限就停（BenchError）。

    剩餘＝`memory.max − max(memory.peak, 取樣最大值)`。OOM 是重啟之後的絕對值（不是結束減開始）：
    `oom`、`oom_kill` 分開記，`finish_run` 要兩個都是 0。
    """
    data = sample.containers[cid]
    start, end = data["start"], data["end"]
    expected = EXPECTED_LIMIT_BYTES[service]
    for when in (start, end):
        check_limit(service, when["limit"])
    worst = max(end["peak"], data["max_current"])
    return {
        "samples": sample.samples,
        "start_mib": _mib(start["current"]),
        # 開始取樣時的 memory.peak：重啟後的啟動峰值；結束時比它高，代表量測那一段創了新高。
        "peak_at_start_mib": _mib(start["peak"]),
        "peak_rose_during": end["peak"] > start["peak"],
        "max_current_mib": _mib(data["max_current"]),
        "end_mib": _mib(end["current"]),
        "peak_since_restart_mib": _mib(end["peak"]),
        "limit_mib": _mib(expected),
        "remaining_mib": _mib(expected - worst),
        "oom_at_start": start["events"]["oom"],
        "oom_kill_at_start": start["events"]["oom_kill"],
        "oom": end["events"]["oom"],
        "oom_kill": end["events"]["oom_kill"],
        "max_current_bytes": data["max_current"],
        "peak_bytes": end["peak"],
        "limit_bytes": expected,
    }


def judge_read(
    outcome: Mapping[str, Any], *, expected_pages: int, allow_memory_limit: bool = False
) -> tuple[str, str | None]:
    """一次讀檔的判定：("ok", None)、("expected", 原因) 或 ("failed", 原因)。

    成功要全部符合：工作 `succeeded`、項目 `identifying`、頁數對、有標題、暫存刪了、日誌只有
    「讀好了」而且沒有讀不了的紀錄、本機暫存清空。`allow_memory_limit` 時，讀不了而原因是
    `memory_limit`、其餘條件（工作 `succeeded`、項目與紀錄都是 `failed`、日誌只有「讀不了」、
    沒有頁數、暫存照規則留著給重試、本機暫存清空）也都成立，才算「照實記錄」；有任何一條不成立
    就是失敗。
    """
    failure = outcome.get("failure")
    reason = failure.get("reason") if isinstance(failure, Mapping) else None
    common = [
        (outcome.get("job") == "succeeded", f"工作是 {outcome.get('job')}"),
        (
            outcome.get("local_work_files") == 0,
            "worker 本機暫存列舉失敗（不當成已清空）"
            if outcome.get("local_work_files") is None
            else f"worker 本機暫存還有 {outcome.get('local_work_files')} 個",
        ),
    ]
    if allow_memory_limit and reason in EXPECTED_READ_FAILURES:
        assert isinstance(failure, Mapping)
        checks = [
            *common,
            (outcome.get("item_status") == "failed", f"項目是 {outcome.get('item_status')}"),
            (failure.get("status") == "failed", f"讀不了的紀錄寫的狀態是 {failure.get('status')}"),
            (
                outcome.get("read_logged") == "failed",
                f"日誌的讀檔紀錄是 {outcome.get('read_logged')}",
            ),
            (outcome.get("page_count") is None, "讀不了卻有頁數"),
            (outcome.get("tmp_deleted") is False, "讀不了卻刪了暫存（應該留給重試）"),
        ]
        problems = [message for ok, message in checks if not ok]
        if not problems:
            return "expected", f"讀不了：{reason}"
        return "failed", "；".join([f"讀不了：{reason}", *problems])
    checks = [
        *common,
        (outcome.get("item_status") == "identifying", f"項目是 {outcome.get('item_status')}"),
        (
            outcome.get("page_count") == expected_pages,
            f"頁數 {outcome.get('page_count')}，應該是 {expected_pages}",
        ),
        (outcome.get("has_title") is True, "沒有標題"),
        (outcome.get("tmp_deleted") is True, "暫存沒刪"),
        (outcome.get("read_logged") == "ok", f"日誌的讀檔紀錄是 {outcome.get('read_logged')}"),
        (failure is None, f"讀不了：{reason}"),
    ]
    problems = [message for ok, message in checks if not ok]
    return ("ok", None) if not problems else ("failed", "；".join(problems))


@dataclass(frozen=True)
class ProcSpan:
    """watcher 看到的一個行程：PID、/proc 的 starttime（認同一個行程用；沒讀到是 "-" 或 "gone"）、
    第一次看到、最後一次看到（ns；都在它真正的生命期之內）。子行程另外有「出現在這之後」與「消失在
    這之前」（ns）。沒有值是 None。"""

    pid: int | None
    start_ticks: str
    first_ns: int | None
    last_ns: int | None
    appeared_after_ns: int | None = None
    gone_before_ns: int | None = None

    def interval(self) -> tuple[int, int] | None:
        """看到它活著的區間；沒有長度（只看到一輪或沒看到）是 None。"""
        if self.first_ns is None or self.last_ns is None or self.first_ns >= self.last_ns:
            return None
        return (self.first_ns, self.last_ns)


@dataclass
class EnqueueReport:
    """worker 容器裡 watcher（`WATCH_SH`）印的：watcher 自己的輪數與間隔、兩個 enqueue 與讀檔子行程
    各自的區間（同一個時鐘，ns）、外層 shell 的時間與結束碼（參考）、各自的輸出。"""

    # {"mode", "begin_ns", "end_ns", "rounds", "max_gap_ns"}；沒有這一行是 None。
    watch: dict[str, Any] | None = None
    # "1"、"2" → watcher 看到的 enqueue 行程。
    enqueue_procs: dict[str, ProcSpan] = field(default_factory=dict)
    # watcher 看到的每一個讀檔子行程。
    children: list[ProcSpan] = field(default_factory=list)
    # "1"、"2" →（外層 shell 起的時間, 看到結束的時間, 結束碼）；時間只當參考，沒有是 None。
    runs: dict[str, tuple[int | None, int | None, int]] = field(default_factory=dict)
    outputs: dict[str, str] = field(default_factory=dict)
    # deadline 這類標記。
    notes: list[str] = field(default_factory=list)


def _number(word: str) -> int | None:
    """watcher 印的數字欄位；`-` 是沒有值。"""
    if word == "-":
        return None
    if not word.isdigit():
        raise ValueError(word)
    return int(word)


def _parse_report_line(report: EnqueueReport, words: list[str]) -> bool:
    """一行 watcher 的紀錄；認得回 True。"""
    if len(words) == 6 and words[0] == "watch":
        numbers = [_number(word) for word in words[2:]]
        if any(number is None for number in numbers):
            raise ValueError("watch")
        begin, end, rounds, max_gap = numbers
        report.watch = {
            "mode": words[1],
            "begin_ns": begin,
            "end_ns": end,
            "rounds": rounds,
            "max_gap_ns": max_gap,
        }
    elif len(words) == 7 and words[:2] == ["proc", "enqueue"] and words[2] in {"1", "2"}:
        report.enqueue_procs[words[2]] = ProcSpan(
            _number(words[3]), words[4], _number(words[5]), _number(words[6])
        )
    elif len(words) == 8 and words[:2] == ["proc", "child"]:
        report.children.append(
            ProcSpan(
                _number(words[2]),
                words[3],
                _number(words[4]),
                _number(words[5]),
                _number(words[6]),
                _number(words[7]),
            )
        )
    elif len(words) == 5 and words[0] == "enqueue" and words[1] in {"1", "2"}:
        code = _number(words[4])
        if code is None:
            raise ValueError("code")
        report.runs[words[1]] = (_number(words[2]), _number(words[3]), code)
    else:
        return False
    return True


def parse_enqueue_report(text: str) -> EnqueueReport:
    report = EnqueueReport()
    current: str | None = None
    buffer: list[str] = []
    for line in text.splitlines():
        if line.startswith("@@ "):
            if current is not None:
                report.outputs[current] = "\n".join(buffer)
            words = line.split()
            current = words[2] if len(words) == 3 and words[1] == "output" else None
            buffer = []
            continue
        if current is not None:
            buffer.append(line)
            continue
        if line.strip() in {"", "ready"}:
            continue
        try:
            known = _parse_report_line(report, line.split())
        except ValueError:
            known = False
        if not known:
            report.notes.append(line.strip()[:200])
    if current is not None:
        report.outputs[current] = "\n".join(buffer)
    return report


def queued_job_ids(output: str) -> list[int]:
    """一個 `radar enqueue sweep` 的輸出裡，排入 sweep 時日誌記的工作 ID。"""
    found: list[int] = []
    for line in output.splitlines():
        if not line.lstrip().startswith("{"):
            continue
        try:
            record = json.loads(line)
        except ValueError:
            continue
        if (
            isinstance(record, dict)
            and record.get("event") == QUEUED_LOG_EVENT
            and record.get("job_name") == "sweep"
            and type(record.get("queued_job_id")) is int
        ):
            found.append(record["queued_job_id"])
    return found


def _enqueue_kind(output: str) -> str:
    queued, already = output.count(QUEUED_TEXT), output.count(ALREADY_QUEUED_TEXT)
    if (queued, already) == (1, 0):
        return "排入"
    if (queued, already) == (0, 1):
        return "已經在排隊"
    return f"不明（排入 {queued}、已經在排隊 {already}）"


# 兩個同時的 `radar enqueue sweep` 正常的兩種結果（2026-12-10 主對話選岔路 1 的 (b)）。
ONE_QUEUED_ONE_ALREADY = "一個排入、一個已經在排隊"
BOTH_QUEUED_AFTER_FIRST_LEFT_TODO = "兩個都排入（第二筆在第一筆離開 todo 之後才排入）"


def judge_enqueues(
    report: EnqueueReport, sweeps: Sequence[SweepJob]
) -> tuple[list[str], dict[str, Any]]:
    """兩個同時的 `radar enqueue sweep`，逐行程看，再對資料庫裡開始之後的 sweep 工作。

    兩種結果算正常，其他都是失敗：
    - 一個排入、一個「已經在排隊」：排入的那個的輸出恰好一個工作 ID、另一個沒有；開始之後的 sweep
      恰好是那一筆。
    - 兩個都排入：各自的輸出恰好一個工作 ID、兩個不同；開始之後的 sweep 恰好是這兩筆；資料庫的
      事件編號證明後排入的那一筆是在先排入的那一筆**離開 todo 之後**才排入（排隊鎖只在 todo 時擋，
      這時排第二筆是對的）。第二筆在第一筆還是 todo 時就排入：去重沒擋住，失敗。
    兩種都要兩個結束碼是 0、開始之後的每一筆 sweep 都 `succeeded`。回（問題, 結果的種類與兩筆的
    事件編號、時間）。
    """
    problems: list[str] = []
    for n in ("1", "2"):
        run = report.runs.get(n)
        if run is None:
            problems.append(f"第 {n} 個 enqueue 沒有結束碼")
        elif run[2] != 0:
            problems.append(f"第 {n} 個 enqueue 結束碼 {run[2]}")
    kinds = {n: _enqueue_kind(report.outputs.get(n, "")) for n in ("1", "2")}
    ids = {n: queued_job_ids(report.outputs.get(n, "")) for n in ("1", "2")}
    detail: dict[str, Any] = {
        "kind": None,
        "jobs": [
            {
                "id": job[0],
                "status": job[1],
                "deferred_us": job[2],
                "left_todo_us": job[3],
                "deferred_event_id": job[4],
                "left_todo_event_id": job[5],
            }
            for job in sweeps
        ],
    }
    for job in sweeps:
        if job[1] != "succeeded":
            problems.append(f"sweep 工作 {job[0]} 是 {job[1]}")
    sweep_ids = [job[0] for job in sweeps]
    if sorted(kinds.values()) == ["已經在排隊", "排入"]:
        queued = next(n for n, kind in kinds.items() if kind == "排入")
        other = "2" if queued == "1" else "1"
        if len(ids[queued]) != 1 or ids[other]:
            problems.append(
                f"排入的工作 ID：第 1 個 {ids['1']}、第 2 個 {ids['2']}（應該只有排入的那個有一個）"
            )
        elif sweep_ids != ids[queued]:
            problems.append(f"開始之後的 sweep 工作是 {sweep_ids}，應該只有排入的 {ids[queued]}")
        else:
            detail["kind"] = ONE_QUEUED_ONE_ALREADY
    elif list(kinds.values()) == ["排入", "排入"]:
        if len(ids["1"]) != 1 or len(ids["2"]) != 1 or ids["1"] == ids["2"]:
            problems.append(
                f"排入的工作 ID：第 1 個 {ids['1']}、第 2 個 {ids['2']}"
                "（兩個都排入時應該各一個、不同）"
            )
        elif sorted(sweep_ids) != sorted(ids["1"] + ids["2"]):
            problems.append(
                f"開始之後的 sweep 工作是 {sweep_ids}，應該恰好是排入的 {ids['1'] + ids['2']}"
            )
        else:
            problems += _second_after_first_left_todo(sweeps)
            if not problems:
                detail["kind"] = BOTH_QUEUED_AFTER_FIRST_LEFT_TODO
    else:
        problems.append(
            f"兩個 enqueue 是「{kinds['1']}」「{kinds['2']}」"
            "（應該一個排入一個已經在排隊，或兩個都排入）"
        )
    if problems:
        detail["kind"] = None
    return problems, detail


def _second_after_first_left_todo(sweeps: Sequence[SweepJob]) -> list[str]:
    """兩筆 sweep 的事件編號：第一筆排入 < 第一筆離開 todo < 第二筆排入 < 第二筆離開 todo。缺任何
    一個事件、同一筆的兩個事件倒置、第二筆排入的編號比較小，都證明不了，算失敗。

    用編號、不用 `at`：去重有效時，第二筆要等第一筆離開 todo 的那個交易送出才寫得進去，寫進去之後
    才輪到它的事件取號，所以第二筆的編號一定比較大（前提：事件編號的序列是預設的一次領一個號）。
    去重沒擋住、第二筆在第一筆還是 todo 時就排進去的話，它的編號幾乎都比較小；分不出來的幾種見
    ADR-0079 第 8 節。`at` 是交易開始的時間，兩個方向都會看錯：先開始、後寫入的會顯得太早
    （2026-12-20 那次差 503 微秒的誤判），反過來也可能把真的沒擋住看成正常。所以時間相同或倒置、
    編號順序對，是正常。"""
    if len(sweeps) != 2 or any(value is None for job in sweeps for value in job[2:]):
        return [
            "資料庫沒有兩筆 sweep 完整的排入與離開 todo 事件，"
            "證明不了第二筆是第一筆離開 todo 之後才排入"
            f"（{'；'.join(_sweep_events(job) for job in sweeps) or '一筆都沒有'}）"
        ]
    first, second = sorted(sweeps, key=lambda job: job[4] or 0)
    d1, l1, d2, l2 = first[4], first[5], second[4], second[5]
    if d1 is None or l1 is None or d2 is None or l2 is None:  # 上面已經擋過；給型別檢查看
        return ["sweep 的事件不完整"]
    if not d1 < l1 or not d2 < l2:
        return [f"sweep 的事件倒置：{_sweep_events(first)}；{_sweep_events(second)}"]
    if not l1 < d2:
        return [
            f"兩個都排入，但第二筆在第一筆還是 todo 時就排入了：去重沒擋住"
            f"（第一筆 {_sweep_events(first)}；第二筆 {_sweep_events(second)}）"
        ]
    return []


def _sweep_events(job: SweepJob) -> str:
    """失敗訊息裡的一筆 sweep：兩個事件的編號與交易開始的時間（µs），缺的寫「沒有」。"""
    deferred_us, left_us, deferred_id, left_id = (
        "沒有" if value is None else str(value) for value in job[2:]
    )
    return (
        f"{job[0]} 排入是事件 {deferred_id}（交易開始 {deferred_us}）、"
        f"離開 todo 是事件 {left_id}（交易開始 {left_us}）"
    )


def _gap_detail(watch: Mapping[str, Any] | None) -> dict[str, Any]:
    """watcher 一輪的間隔：最大、平均（ms）與輪數。"""
    if watch is None:
        return {"rounds": None, "max_gap_ms": None, "mean_gap_ms": None}
    rounds = int(watch["rounds"])
    span = int(watch["end_ns"]) - int(watch["begin_ns"])
    return {
        "rounds": rounds,
        "max_gap_ms": round(int(watch["max_gap_ns"]) / 1e6, 2),
        "mean_gap_ms": round(span / rounds / 1e6, 3) if rounds else None,
    }


def judge_overlap(report: EnqueueReport, *, with_child: bool) -> tuple[list[str], dict[str, Any]]:
    """只用 watcher 看到的行程區間判定重疊：兩個 enqueue（`with_child` 時再加恰好一個讀檔子行程）
    要同時存活（共同區間長度是正的）。watcher 沒看到的短暫重疊不算。外層 shell 的時間只放進結果當
    參考。回（問題, 區間、共同區間長度、watcher 的間隔）。"""
    problems: list[str] = []
    spans: dict[str, ProcSpan] = {}
    if report.watch is None:
        problems.append("沒有 watcher 的紀錄")
    for n in ("1", "2"):
        proc = report.enqueue_procs.get(n)
        if proc is None:
            problems.append(f"watcher 沒有第 {n} 個 enqueue 的紀錄")
        else:
            spans[f"enqueue_{n}"] = proc
    if with_child:
        if len(report.children) == 1:
            spans["child"] = report.children[0]
        else:
            problems.append(f"watcher 看到 {len(report.children)} 個讀檔子行程（應該恰好一個）")
    intervals: dict[str, tuple[int, int]] = {}
    for name, proc in spans.items():
        interval = proc.interval()
        if interval is None:
            problems.append(f"watcher 沒有看到 {name} 有長度的存活區間")
        else:
            intervals[name] = interval
    common_ns: int | None = None
    if not problems:
        common_ns = min(end for _, end in intervals.values()) - max(
            begin for begin, _ in intervals.values()
        )
        if common_ns <= 0:
            who = "讀檔子行程與兩個 enqueue" if with_child else "兩個 enqueue"
            problems.append(f"watcher 沒有看到{who}同時存活（沒有真的重疊）")
    detail = {
        "intervals_ns": {name: list(span) for name, span in intervals.items()},
        "pids": {name: proc.pid for name, proc in spans.items()},
        "common_ns": common_ns,
        "common_ms": None if common_ns is None else round(common_ns / 1e6, 1),
        "watcher": _gap_detail(report.watch),
        "shell_reference_ns": {n: list(run) for n, run in report.runs.items()},
    }
    return problems, detail


def judge_child(children: Sequence[ProcSpan], jobs: Sequence[IdentifyJob]) -> list[str]:
    """讀檔子行程是這一次的：這次上傳恰好一筆辨認工作、它恰好開始一次又結束一次；watcher 恰好看到
    一個讀檔子行程，而且它在這筆工作開始之後才出現（前一輪還沒看到它的時間不早於工作開始）、工作
    結束時已經消失（看到它不見的那一輪的時間不晚於工作結束）。兩邊的時間是同一台 Docker 主機核心的
    時鐘（資料庫微秒、watcher 奈秒）。"""
    if len(jobs) != 1:
        return [f"這次上傳的辨認工作有 {len(jobs)} 筆（應該恰好一筆）"]
    job_id, started_count, started_us, end_count, ended_us = jobs[0]
    if started_count != 1 or end_count != 1 or started_us is None or ended_us is None:
        return [
            f"辨認工作 {job_id} 開始 {started_count} 次、結束 {end_count} 次（應該各一次），"
            "對不上子行程"
        ]
    if len(children) != 1:
        return [f"watcher 看到 {len(children)} 個讀檔子行程（應該恰好一個）"]
    child = children[0]
    problems: list[str] = []
    if child.appeared_after_ns is None or child.appeared_after_ns < started_us * 1000:
        problems.append(
            f"讀檔子行程 {child.pid} 不能確定是辨認工作 {job_id} 開始之後才出現"
            f"（出現在 {child.appeared_after_ns} 之後，工作開始 {started_us * 1000}）"
        )
    if child.gone_before_ns is None or child.gone_before_ns > ended_us * 1000:
        problems.append(
            f"讀檔子行程 {child.pid} 不能確定在辨認工作 {job_id} 結束時已經消失"
            f"（消失在 {child.gone_before_ns} 之前，工作結束 {ended_us * 1000}）"
        )
    return problems


def judge_binding(identify_jobs: Sequence[tuple[int, str, str]], item_id: str) -> list[str]:
    """這段時間只有這一份在讀：開始之後的辨認工作恰好一筆，而且是這次上傳的項目。"""
    items = [job[2] for job in identify_jobs]
    if items != [item_id]:
        return [f"開始之後的辨認工作有 {len(items)} 筆（應該只有這次上傳的一筆）"]
    return []


def log_events(log_text: str, event: str) -> list[dict[str, Any]]:
    """日誌裡 `event` 是 `event` 的那幾行（JSON）。"""
    found: list[dict[str, Any]] = []
    for line in log_text.splitlines():
        if not line.lstrip().startswith("{"):
            continue
        try:
            record = json.loads(line)
        except ValueError:
            continue
        if isinstance(record, dict) and record.get("event") == event:
            found.append(record)
    return found


def llm_library_events(log_text: str) -> list[dict[str, Any]]:
    """worker 日誌裡 `LLM_LIBRARY_EVENT` 那幾行（JSON；compose.bench.yaml 的 worker 指令印的）。"""
    return log_events(log_text, LLM_LIBRARY_EVENT)


def judge_llm_library(log_text: str, *, expected: bool) -> tuple[list[str], dict[str, Any] | None]:
    """這次啟動有沒有在 worker 行程裡載入 Anthropic 程式庫，要和 `expected` 一樣。

    `expected` 為真：恰好一行紀錄，`pid` 是 1（容器的主行程：worker 指令是 `sh -c` 再
    `exec python`，compose.bench.yaml 的 worker 沒有 `init`）、`anthropic_modules` 是大於 0 的整數、
    `anthropic_version` 是字串，回（[], 證據）。為假：一行都不能有（標記沒拿掉、混進其他項目），
    而且要有這次啟動的正面證據（`WORKER_START_EVENT`；日誌是空的不算沒載入）。
    其他都回（問題, None）。"""
    events = llm_library_events(log_text)
    if not expected:
        if events:
            return [
                f"這次啟動載入了 Anthropic 程式庫（{len(events)} 行紀錄），這一項不該載入"
            ], None
        if not log_events(log_text, WORKER_START_EVENT):
            return [
                "無法確認這次啟動沒有載入 Anthropic 程式庫（日誌裡沒有這次啟動的"
                f"「{WORKER_START_EVENT}」那一行）"
            ], None
        return [], None
    if len(events) != 1:
        return [f"這次啟動載入 Anthropic 程式庫的紀錄有 {len(events)} 行（應該恰好一行）"], None
    record = events[0]
    pid, modules, version = (
        record.get("pid"),
        record.get("anthropic_modules"),
        record.get("anthropic_version"),
    )
    if type(pid) is not int or pid != 1:
        return [f"載入 Anthropic 程式庫的不是容器的主行程（pid {pid}）"], None
    if type(modules) is not int or modules <= 0:
        return [f"載入 Anthropic 程式庫的紀錄不對（模組 {modules}）"], None
    if not isinstance(version, str):
        return ["載入 Anthropic 程式庫的紀錄沒有版本"], None
    return [], {"pid": pid, "anthropic_modules": modules, "anthropic_version": version[:40]}


def finish_run(
    memory: dict[str, Any], problems: list[str], expected: str | None = None
) -> dict[str, Any]:
    """把一次量測的記憶體數字與問題合起來：重啟之後 `oom` 或 `oom_kill` 不是 0 也算失敗。"""
    problems = list(problems)
    if memory["oom"]:
        problems.append(f"重啟之後 memory.events 的 oom 是 {memory['oom']}")
    if memory["oom_kill"]:
        problems.append(f"重啟之後 memory.events 的 oom_kill 是 {memory['oom_kill']}")
    status = "failed" if problems else ("expected" if expected else "ok")
    return {
        **memory,
        "status": status,
        "problem": "；".join(problems) if problems else expected,
    }


def summarize(report: Mapping[str, Any]) -> str:
    """Markdown 報表：成功的才進餘裕表；失敗、照實記錄的讀不了、中途停下、登出失敗各列一節。"""
    trial = report["scale"] != 1
    lines: list[str] = []
    if trial:
        lines += [
            f"**試跑（--scale {report['scale']}、--runs {report['runs']}），不是正式量測。**",
            "",
        ]
    lines += [
        f"每項 {report['runs']} 次；取樣每 {report['sample_interval_ms']} ms；"
        "memory.peak 從量測前那次重啟算起（含啟動峰值）；"
        "剩餘＝memory.max − max(peak, 取樣最大值)；OOM 是重啟之後的次數；"
        "共同區間是 worker 容器裡的 watcher 看到兩個 enqueue（與讀檔子行程）同時存活的長度，"
        "watcher 一輪最長的間隔另列（比它短的重疊看不到，不算）。",
        "",
        "| 項目 | 成功次數 | 取樣最大值 MiB（每次） | memory.peak MiB（每次） | 上限 MiB"
        " | 剩餘 MiB（最少） | OOM（oom／oom_kill） | 共同區間 ms（每次）"
        " | watcher 最長間隔 ms（每次） | 兩個 enqueue（每次） |",
        "|---|---|---|---|---|---|---|---|---|---|",
    ]
    failures: list[str] = []
    expected: list[str] = []
    for item, runs in report["results"].items():
        good = [run for run in runs if run["status"] == "ok"]
        for index, run in enumerate(runs, start=1):
            if run["status"] == "failed":
                failures.append(f"- {item} 第 {index} 次：{run['problem']}")
            elif run["status"] == "expected":
                expected.append(
                    f"- {item} 第 {index} 次：{run['problem']}"
                    f"（peak {run['peak_since_restart_mib']} MiB、剩餘 {run['remaining_mib']} MiB）"
                )
        if not good:
            lines.append(f"| {item} | 0／{len(runs)} | — | — | — | — | — | — | — | — |")
            continue
        overlaps = [run.get("overlap", {}).get("common_ms") for run in good]
        gaps = [run.get("overlap", {}).get("watcher", {}).get("max_gap_ms") for run in good]
        outcomes = [run.get("enqueue_outcome", {}).get("kind") for run in good]
        lines.append(
            f"| {item} | {len(good)}／{len(runs)}"
            f" | {'、'.join(str(run['max_current_mib']) for run in good)}"
            f" | {'、'.join(str(run['peak_since_restart_mib']) for run in good)}"
            f" | {good[0]['limit_mib']}"
            f" | {min(run['remaining_mib'] for run in good)}"
            f" | {sum(run['oom'] for run in good)}／{sum(run['oom_kill'] for run in good)}"
            f" | {'、'.join('—' if ms is None else str(ms) for ms in overlaps)}"
            f" | {'、'.join('—' if ms is None else str(ms) for ms in gaps)}"
            f" | {'、'.join(kind or '—' for kind in outcomes)} |"
        )
    lines += ["", "## 失敗（不進上表）", ""] + (failures or ["（沒有）"])
    lines += ["", "## 讀不了、照實記錄（不算失敗、不進上表）", ""] + (expected or ["（沒有）"])
    library = llm_library_summary(report["results"])
    if library:
        lines += [
            "",
            "## worker 行程先載入 Anthropic 程式庫"
            "（只 import，不建 client、不送請求；量到的是下限）",
            "",
            "- 只把程式庫讀進 worker 行程，沒有建 client、沒有解析回應；"
            "正式的 worker 做過 AI 工作之後還會多一些，判斷時要留安全距離。",
            *library,
        ]
    if report.get("stopped"):
        lines += ["", "## 中途停下（之後的項目沒有量）", "", f"- {report['stopped']}"]
    if report.get("logout_failed"):
        lines += [
            "",
            "## 登出失敗",
            "",
            "- 量測的 session 沒有確定撤銷（`radar bench session` 建的）",
        ]
    return "\n".join(lines) + "\n"


# 失敗那一次有沒有量到記憶體數字：這幾欄有任何一個不是空的就列數字（`llm_library_summary`）。
FAILED_MEMORY_KEYS = (
    "peak_since_restart_mib",
    "max_current_mib",
    "remaining_mib",
    "oom",
    "oom_kill",
)


def _mib_text(run: Mapping[str, Any], key: str) -> str:
    value = run.get(key)
    return "—" if value is None else f"{value} MiB"


def _count_text(run: Mapping[str, Any], key: str) -> str:
    value = run.get(key)
    return "—" if value is None else str(value)


def _least_remaining(runs: Sequence[Mapping[str, Any]]) -> float | None:
    remaining = [run["remaining_mib"] for run in runs if run["status"] == "ok"]
    return min(remaining) if remaining else None


def llm_library_summary(results: Mapping[str, Sequence[Mapping[str, Any]]]) -> list[str]:
    """報表的「先載入 Anthropic 程式庫」那一節：名稱以 `LLM_LIBRARY_SUFFIX` 結尾的項目，每次成功的
    證據（版本、模組數、worker 行程的 PID）；每次失敗已經量到的峰值、取樣最大值、剩餘與 OOM（OOM 的
    那幾次最重要；中途停下、沒有數字的照實寫）；和沒載入的同一情境（去掉字尾的那一項）比最少剩餘
    少了多少——**只比較成功的輪次**，句子裡寫明。全部失敗也列失敗的數字。沒有這一項回空清單（不加
    這一節）。"""
    lines: list[str] = []
    for item, runs in results.items():
        if not item.endswith(LLM_LIBRARY_SUFFIX):
            continue
        for index, run in enumerate(runs, start=1):
            evidence = run.get("llm_library")
            if run["status"] == "ok" and isinstance(evidence, Mapping):
                lines.append(
                    f"- {item} 第 {index} 次：Anthropic {evidence['anthropic_version']}、"
                    f"{evidence['anthropic_modules']} 個模組、worker 行程 PID {evidence['pid']}"
                )
            elif run["status"] == "failed" and any(
                run.get(key) is not None for key in FAILED_MEMORY_KEYS
            ):
                # 只量到一部分（某幾欄是空的）也照列已知的數字與 OOM，空的寫「—」。
                lines.append(
                    f"- {item} 第 {index} 次失敗："
                    f"memory.peak {_mib_text(run, 'peak_since_restart_mib')}、"
                    f"取樣最大值 {_mib_text(run, 'max_current_mib')}、"
                    f"剩餘 {_mib_text(run, 'remaining_mib')}、"
                    f"OOM {_count_text(run, 'oom')}／{_count_text(run, 'oom_kill')}"
                )
            elif run["status"] == "failed":
                lines.append(
                    f"- {item} 第 {index} 次失敗：沒有量到記憶體數字（中途停下，見「失敗」）"
                )
        base = item.removesuffix(LLM_LIBRARY_SUFFIX)
        loaded, plain = _least_remaining(runs), _least_remaining(results.get(base, []))
        if loaded is None:
            lines.append(f"- {item}：沒有成功的一次，不比較（失敗那幾次的數字見上）")
        elif plain is None:
            lines.append(
                f"- 沒有 {base} 成功的輪次可以比（{item} 成功輪次的最少剩餘 {loaded} MiB）"
            )
        else:
            lines.append(
                f"- 和沒載入的 {base} 比（只比較成功的輪次）：最少剩餘 {plain} → {loaded} MiB"
                f"（少了 {round(plain - loaded, 1)} MiB）"
            )
    return lines


def has_failures(results: Mapping[str, Sequence[Mapping[str, Any]]]) -> bool:
    return any(run["status"] == "failed" for runs in results.values() for run in runs)


def exit_code(report: Mapping[str, Any]) -> int:
    """有任何失敗、中途停下或登出失敗：1；否則 0。"""
    bad = has_failures(report["results"]) or report.get("stopped") or report.get("logout_failed")
    return 1 if bad else 0


# --- 量測項目 -----------------------------------------------------------------------------------


def _read_problems(
    outcome: Mapping[str, Any], kind: PdfKind, allow_memory_limit: bool
) -> tuple[list[str], str | None]:
    """讀檔判定換成（問題, 照實記錄的原因）。"""
    status, problem = judge_read(
        outcome, expected_pages=kind.pages, allow_memory_limit=allow_memory_limit
    )
    if status == "expected":
        return [], problem
    return ([problem] if problem else []), None


def measure_idle(service: str, seconds: float) -> dict[str, Any]:
    wait_queue_idle()
    instance = restart(service)
    with sampling(instance) as result:
        time.sleep(seconds)  # 量測的時間窗（閒置多久），不是等東西
    problems = check_instance(instance)
    return finish_run(container_result(result[0], instance.cid, service), problems)


def measure_api_receive(token: str, pdf: Path, kind: PdfKind) -> dict[str, Any]:
    wait_queue_idle()
    instance = restart("api")
    started = time.monotonic()
    with sampling(instance) as result:
        item_id = upload(token, pdf)
    seconds = round(time.monotonic() - started, 2)
    problems = check_instance(instance)
    # 等 worker 讀完（下一項才不會疊在一起），收的這一份也要讀得成功。
    worker_since = container_info(container_id("worker")).started_at
    outcome = collect_read_outcome(item_id, worker_since, wait_identify(item_id))
    read_problems, _ = _read_problems(outcome, kind, allow_memory_limit=False)
    memory = container_result(result[0], instance.cid, "api")
    run = finish_run(memory, problems + read_problems)
    return {**run, "upload_seconds": seconds, **outcome}


def measure_worker_read(
    token: str, pdf: Path, kind: PdfKind, *, allow_memory_limit: bool = False
) -> dict[str, Any]:
    wait_queue_idle()
    instance = restart("worker")
    started = time.monotonic()
    with sampling(instance) as result:
        item_id = upload(token, pdf)
        database = wait_identify(item_id, abort=lambda: check_instance(instance))
    seconds = round(time.monotonic() - started, 2)
    problems = check_instance(instance)
    outcome = collect_read_outcome(item_id, instance.started_at, database)
    read_problems, expected = _read_problems(outcome, kind, allow_memory_limit)
    memory = container_result(result[0], instance.cid, "worker")
    run = finish_run(memory, problems + read_problems, expected=expected)
    return {**run, "upload_and_read_seconds": seconds, **outcome}


def _wait_sweeps(before: int, abort: Abort) -> list[SweepJob]:
    """等 `id > before` 的 sweep 工作全部離開 todo／doing，回它們（含事件編號與時間）。"""
    wait_until(
        "sweep 做完",
        lambda: not any(job[1] in {"todo", "doing"} for job in sweep_jobs_after(before)),
        JOB_TIMEOUT_SECONDS,
        abort,
    )
    return sweep_jobs_after(before)


def _enqueue_detail(report: EnqueueReport) -> dict[str, Any]:
    """JSON 結果裡留下的 enqueue 紀錄（輸出只留最後一段）。"""
    return {
        "watch": report.watch,
        "enqueue_procs": {n: asdict(proc) for n, proc in report.enqueue_procs.items()},
        "children": [asdict(proc) for proc in report.children],
        "shell_runs": {n: list(run) for n, run in report.runs.items()},
        "outputs_tail": {n: out[-600:] for n, out in report.outputs.items()},
        "notes": report.notes,
    }


def _read_watch_ready(watcher: subprocess.Popen[str]) -> None:
    """等 watcher 印 `ready`（第一輪看完），有期限；之後才開始上傳，子行程才不會在 watcher 開始之前
    就出現。"""
    assert watcher.stdout is not None
    ready, _, _ = select.select([watcher.stdout], [], [], SAMPLER_READY_TIMEOUT_SECONDS)
    line = watcher.stdout.readline() if ready else ""
    if line.strip() != "ready":
        raise BenchError(f"worker 容器裡的 watcher 沒有開始：{line.strip()[-200:]}")


def _start_watcher(mode: str) -> subprocess.Popen[str]:
    return subprocess.Popen(
        [*COMPOSE, "exec", "-T", "worker", "sh", "-c", WATCH_SH,
         "radar-bench-watch", mode, str(CHILD_TIMEOUT_SECONDS)],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
    )  # fmt: skip


def _watcher_problems(watcher: subprocess.Popen[str], output: str, err: str) -> list[str]:
    if watcher.returncode == 0:
        return []
    return [f"watcher 的 sh 結束碼 {watcher.returncode}（{(output + err).strip()[-200:]}）"]


def measure_two_enqueues() -> dict[str, Any]:
    """同時兩個 `radar enqueue sweep`：worker 容器裡的 watcher 起兩個、看 `/proc` 記它們的區間，
    要兩者真的同時存活。"""
    wait_queue_idle()
    instance = restart("worker")
    before = max_job_id()
    with sampling(instance) as result:
        watcher = _start_watcher("none")
        try:
            output, err = watcher.communicate(timeout=CHILD_TIMEOUT_SECONDS + 120)
        except BaseException:
            watcher.kill()
            watcher.communicate()
            raise
        report = parse_enqueue_report(output)
        sweeps = _wait_sweeps(before, abort=lambda: check_instance(instance))
    problems = _watcher_problems(watcher, output, err)
    overlap_problems, overlap = judge_overlap(report, with_child=False)
    enqueue_problems, enqueue_outcome = judge_enqueues(report, sweeps)
    problems += overlap_problems + enqueue_problems + check_instance(instance)
    memory = container_result(result[0], instance.cid, "worker")
    return {
        **finish_run(memory, problems),
        "overlap": overlap,
        "enqueue": _enqueue_detail(report),
        "enqueue_outcome": enqueue_outcome,
    }


def measure_read_with_two_enqueues(
    token: str, pdf: Path, kind: PdfKind, *, allow_memory_limit: bool = False
) -> dict[str, Any]:
    """worker 讀一份 PDF 的同時跑兩個 `radar enqueue sweep`（ADR-0003「取捨」那一條的重疊情境）。

    開始前佇列是空的。worker 容器裡的 watcher 第一輪看完才上傳；它看到讀檔子行程出現就起兩個
    enqueue，記三者的區間（同一個時鐘），三者沒有同時存活就算失敗。子行程只接受恰好一個，而且要在
    這次上傳的辨認工作開始之後才出現、工作結束時已經消失；開始之後的辨認工作恰好一筆、是這次的項目。"""
    wait_queue_idle()
    return _read_with_two_enqueues(
        token, pdf, kind, allow_memory_limit=allow_memory_limit, llm_library=False
    )


def measure_read_with_two_enqueues_llm_library(
    token: str, pdf: Path, kind: PdfKind
) -> dict[str, Any]:
    """和 `measure_read_with_two_enqueues` 同一個情境，但 worker 行程這次啟動時先載入 Anthropic
    程式庫（`restart_with_llm_library`，做的事第 10 點）。量完再讀一次這次啟動的紀錄，要仍然恰好
    一行（中間沒有又啟動一次）；證據放進結果的 `llm_library`。最後拿掉標記、重啟 worker 回到一般
    狀態（`worker_back_to_normal`）；做不到（任何錯，不只 `BenchError`）這一次記失敗（量到的數字
    照留）。量到一半丟錯時不收拾，由下一次跑的前置檢查收（`preflight`）。"""
    wait_queue_idle()
    result = _read_with_two_enqueues(token, pdf, kind, allow_memory_limit=False, llm_library=True)
    try:
        worker_back_to_normal()
    except Exception as exc:
        reason = str(exc) if isinstance(exc, BenchError) else f"{type(exc).__name__}：{exc}"
        problem = f"量完之後 worker 沒回到一般狀態：{reason[:800]}"
        earlier = result["problem"] if result["status"] == "failed" else None
        result = {
            **result,
            "status": "failed",
            "problem": f"{earlier}；{problem}" if earlier else problem,
        }
    return result


def _read_with_two_enqueues(
    token: str, pdf: Path, kind: PdfKind, *, allow_memory_limit: bool, llm_library: bool
) -> dict[str, Any]:
    """`measure_read_with_two_enqueues` 與 `measure_read_with_two_enqueues_llm_library` 共用的本體
    （佇列已經確認是空的之後）。"""
    instance = restart_with_llm_library() if llm_library else restart("worker")

    def alive() -> list[str]:
        return check_instance(instance)

    before = max_job_id()
    with sampling(instance) as result:
        watcher = _start_watcher("child")
        try:
            _read_watch_ready(watcher)
            item_id = upload(token, pdf)
            output, err = watcher.communicate(timeout=CHILD_TIMEOUT_SECONDS + 120)
        except BaseException:
            watcher.kill()
            watcher.communicate()
            raise
        database = wait_identify(item_id, abort=alive)
        report = parse_enqueue_report(output)
        sweeps = _wait_sweeps(before, abort=alive)
    problems = _watcher_problems(watcher, output, err)
    overlap_problems, overlap = judge_overlap(report, with_child=True)
    enqueue_problems, enqueue_outcome = judge_enqueues(report, sweeps)
    problems += overlap_problems + enqueue_problems
    problems += judge_binding(jobs_after("identify_upload", before), item_id)
    identify_jobs = identify_jobs_of(item_id)
    problems += judge_child(report.children, identify_jobs)
    problems += check_instance(instance)
    library: dict[str, Any] = {}
    if llm_library:
        library_problems, evidence = llm_library_record(instance.started_at)
        problems += library_problems
        library["llm_library"] = evidence
    outcome = collect_read_outcome(item_id, instance.started_at, database)
    read_problems, expected = _read_problems(outcome, kind, allow_memory_limit)
    memory = container_result(result[0], instance.cid, "worker")
    run = finish_run(memory, problems + read_problems, expected=expected)
    return {
        **run,
        **outcome,
        "overlap": overlap,
        "enqueue": _enqueue_detail(report),
        "enqueue_outcome": enqueue_outcome,
        # 這次上傳的辨認工作：id、started 幾筆、第一筆 started（µs）、結束事件幾筆、最後一筆（µs）。
        "identify_jobs": [list(job) for job in identify_jobs],
        **library,
    }


# --- 主程式 --------------------------------------------------------------------------------------


def preflight() -> None:
    """量之前：本機 Docker、這個 clone 的 radar-bench、api 與 worker 都過三道保護；都過了之後讓
    worker 回到一般狀態（`worker_back_to_normal`：上一次量到一半留下的載入標記拿掉，必要時
    重啟）。"""
    for variable in DOCKER_TARGET_VARIABLES:
        if os.environ.get(variable):
            raise BenchError(f"有設定 {variable}（可能連到別台 Docker），不量")
    if not COMPOSE_FILE.is_file():
        raise BenchError(f"找不到 {COMPOSE_FILE}")
    running = services()
    for service in ("db", "api", "worker"):
        if running.get(service, {}).get("State") != "running":
            raise BenchError(f"radar-bench 的 {service} 沒在跑；先執行 deploy/bench.sh up")
    for service in ("api", "worker"):
        info = container_info(container_id(service))
        if info.project != PROJECT or Path(info.working_dir).resolve() != ROOT:
            raise BenchError(
                f"{service} 容器不是這個 clone 的 {PROJECT}（{info.project}、{info.working_dir}）"
            )
    # 三道保護：和 api、worker 啟動時同一套（radar bench check），兩個容器都跑。
    for service in ("api", "worker"):
        check = subprocess.run(
            [*COMPOSE, "exec", "-T", service, "radar", "bench", "check"],
            capture_output=True,
            text=True,
            check=False,
        )
        if check.returncode != 0:
            raise BenchError(f"{service} 的三道保護沒過，不量：{check.stderr.strip()[-800:]}")
    # 三道保護都過了、第一項之前：上一次量到一半留下的載入標記拿掉；worker 行程還載入著就重啟
    # （api 收 50 MiB 那一項也要 worker 讀完、讀成功，不能讓它帶著程式庫讀）。
    if worker_back_to_normal():
        print("上一次留下的載入標記已拿掉，worker 行程載入過 Anthropic 程式庫，已重啟", flush=True)


def item_name(name: str, scale: float) -> str:
    """`--scale` 不是 1 時，項目名稱標「試跑」（大小不是名稱寫的那樣）。"""
    return name if scale == 1 else f"試跑-{name}"


Plan = Sequence[tuple[str, Callable[[], dict[str, Any]]]]


def measure_plan(
    plan: Plan, *, runs: int, scale: float, results: dict[str, list[dict[str, Any]]]
) -> str | None:
    """照順序量，每項 `runs` 次，結果放進 `results`。某一次出錯（例如容器在量測中結束）：那一次
    記失敗、之後的不量，回停下的原因（已經量好的留著，照樣寫檔）。全部量完回 None。"""
    for name, measure in plan:
        label = item_name(name, scale)
        for attempt in range(1, runs + 1):
            print(f"量 {label}（第 {attempt}／{runs} 次）", flush=True)
            try:
                result = measure()
            except Exception as exc:
                reason = str(exc) if isinstance(exc, BenchError) else f"{type(exc).__name__}：{exc}"
                reason = f"{label} 第 {attempt} 次：{reason[:800]}"
                results.setdefault(label, []).append(
                    {"status": "failed", "problem": f"量測中途停下：{reason}"}
                )
                return reason
            results.setdefault(label, []).append(result)
    return None


def write_report(out: Path, report: Mapping[str, Any]) -> str:
    """結果寫成 JSON 與 Markdown 到 `out`，回 Markdown。"""
    out.mkdir(parents=True, exist_ok=True)
    prefix = "trial-bench" if report["trial"] else "bench"
    stamp = report["measured_at"]
    (out / f"{prefix}-{stamp}.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    table = summarize(report)
    (out / f"{prefix}-{stamp}.md").write_text(table, encoding="utf-8")
    return table


def run(args: argparse.Namespace) -> int:
    preflight()
    token = bench_session()
    work_dir = Path(tempfile.mkdtemp(prefix="radar-bench-pdf-", dir=args.work_dir))
    results: dict[str, list[dict[str, Any]]] = {}
    sizes: dict[str, int] = {}
    stopped: str | None = None
    logged_out = False
    try:
        pdfs: dict[str, tuple[Path, PdfKind]] = {}
        for kind in pdf_kinds(args.scale):
            path = work_dir / f"{kind.name}.pdf"
            write_pdf(path, kind)
            pdfs[kind.name] = (path, kind)
            sizes[kind.name] = path.stat().st_size
        print("PDF：" + "、".join(f"{n} {s / MIB:.1f} MiB" for n, s in sizes.items()))
        large = pdfs["large-50mib"]
        text_heavy = pdfs["text-heavy"]
        plan: Plan = (
            ("api-idle", lambda: measure_idle("api", args.idle_seconds)),
            ("api-receive-50mib", lambda: measure_api_receive(token, *large)),
            ("worker-idle", lambda: measure_idle("worker", args.idle_seconds)),
            ("worker-read-50mib", lambda: measure_worker_read(token, *large)),
            ("worker-two-enqueues", measure_two_enqueues),
            (
                "worker-read-50mib-with-two-enqueues",
                lambda: measure_read_with_two_enqueues(token, *large),
            ),
            (
                "worker-read-images-many",
                lambda: measure_worker_read(token, *pdfs["images-many"]),
            ),
            (
                "worker-read-images-huge",
                lambda: measure_worker_read(token, *pdfs["images-huge"]),
            ),
            (
                "worker-read-text-heavy",
                lambda: measure_worker_read(token, *text_heavy, allow_memory_limit=True),
            ),
            (
                "worker-read-text-heavy-with-two-enqueues",
                lambda: measure_read_with_two_enqueues(token, *text_heavy, allow_memory_limit=True),
            ),
            # 一定放最後（2026-12-19 加）：前面各項的順序與次數不動。
            (
                "worker-read-50mib-with-two-enqueues" + LLM_LIBRARY_SUFFIX,
                lambda: measure_read_with_two_enqueues_llm_library(token, *large),
            ),
        )
        stopped = measure_plan(plan, runs=args.runs, scale=args.scale, results=results)
    finally:
        shutil.rmtree(work_dir, ignore_errors=True)
        logged_out = logout(token)
    trial = args.scale != 1
    report = {
        "trial": trial,
        "measured_at": datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ"),
        "runs": args.runs,
        "scale": args.scale,
        "idle_seconds": args.idle_seconds,
        "sample_interval_ms": SAMPLE_INTERVAL_MS,
        "expected_limit_bytes": EXPECTED_LIMIT_BYTES,
        "pdf_bytes": sizes,
        "results": results,
        "stopped": stopped,
        "logout_failed": not logged_out,
    }
    print(write_report(args.out, report))
    return exit_code(report)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="量測環境的記憶體量測（只碰 radar-bench）")
    parser.add_argument("--out", type=Path, required=True, help="結果寫到這個資料夾")
    parser.add_argument("--runs", type=int, default=3, help="每一項量幾次（預設 3）")
    parser.add_argument("--idle-seconds", type=float, default=10.0, help="閒置量多久（秒）")
    parser.add_argument(
        "--scale", type=float, default=1.0, help="PDF 大小的倍數（試跑用小的，例如 0.02）"
    )
    parser.add_argument("--work-dir", type=Path, default=None, help="產生 PDF 的暫存資料夾")
    args = parser.parse_args(argv)
    if args.runs < 1 or not 0 < args.scale <= 1 or args.idle_seconds <= 0:
        parser.error("--runs 至少 1；--scale 在 0～1 之間；--idle-seconds 要大於 0")
    try:
        return run(args)
    except BenchError as exc:
        print(f"量測停下：{exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
