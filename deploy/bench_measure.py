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
   `memory.max`、`memory.peak`、`memory.events`，**負載開始之前**核對 `memory.max` 是 api 350 MiB／
   worker 400 MiB（不是就停）；中間每 50 ms 讀一次 `memory.current` 取最大值；結束時再讀一次。
   `memory.peak` 從那次重啟算起，**包含重啟到量完之間的啟動峰值**。剩餘＝`memory.max −
   max(memory.peak, 取樣最大值)`。OOM 用重啟之後的絕對值：`oom`、`oom_kill` 分開記，都要是 0。
   量完再確認容器沒換、`StartedAt` 與 `RestartCount` 沒變（量測期間沒有重啟）。
6. 每一次讀檔都從**同一個項目**讀結果：資料庫（工作狀態、項目狀態、頁數、有沒有標題、暫存刪了沒）
   加 worker 日誌裡這個項目的「讀好了／讀不了」紀錄（讀不了的原因），再看 worker 本機的暫存資料夾
   清空了沒。全部符合才算成功；失敗的那一次不進餘裕表、另外列。第一頁文字內容流很大的 PDF 讀不了、
   原因是 `memory_limit`，而且其餘條件（工作 `succeeded`、項目 `failed`、暫存照規則留著、本機暫存
   清空）都成立時，照實另列（這本身就是要的數據），不算失敗。
7. 重疊項目（讀檔的同時跑兩個 `radar enqueue sweep`）：worker 容器裡同一個 `sh -c` 用同一個時鐘
   （`date +%s%N`）記讀檔子行程（看 `/proc`）與兩個 enqueue 各自的開始、結束；三者沒有共同區間，
   那一次算失敗。兩個 enqueue 逐行程收結束碼與輸出：一個排入、一個「已經在排隊」，排入的工作 ID
   （從它的輸出讀）要恰好是開始之後唯一的一筆 sweep，而且 `succeeded`；開始之後的辨認工作恰好一筆、
   是這次上傳的項目（這段時間只有這一份在讀）。
8. 某一次量測中途出錯（例如 worker 被核心砍掉、容器結束）：已經量好的結果照樣寫檔，那一次記失敗，
   之後的項目不量，結束碼 1。
9. 每一項量 `--runs` 次（預設 3），結果寫成 JSON 與 Markdown 表到 `--out`。`--scale` 不是 1 時，
   項目名稱與輸出都標「試跑」。有任何失敗、中途停下或登出失敗，結束碼是 1。

項目：api 閒置、api 收 50 MiB、worker 閒置、worker 讀 50 MiB（子行程在 worker 容器裡，數字是
兩者合計）、同時兩個 `radar enqueue sweep`、worker 讀 50 MiB 的同時跑兩個 `radar enqueue sweep`、
worker 讀圖多的 PDF（兩種）、worker 讀第一頁文字很多的 PDF、讀它的同時跑兩個 `radar enqueue sweep`。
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
from dataclasses import dataclass, field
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
# compose.bench.yaml 的 mem_limit（350m、400m＝MiB）：cgroup 的 memory.max 一定要是這兩個值。
EXPECTED_LIMIT_BYTES = {"api": 350 * MIB, "worker": 400 * MIB}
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

# 在 worker 容器裡跑（sh -c）的兩個 enqueue：每個在自己的子 shell 裡，開始前、結束後各記一次
# `date +%s%N`（同一個時鐘），收 `radar enqueue sweep` 自己的結束碼；輸出各自寫一個檔。
_ENQUEUES_START_SH = r"""
out=$(mktemp -d)
enqueue() {
  s=$(date +%s%N)
  radar enqueue sweep >"$out/$1" 2>&1
  c=$?
  echo "enqueue $1 $s $(date +%s%N) $c" >"$out/t$1"
}
enqueue 1 & p1=$!
enqueue 2 & p2=$!
"""
# 收尾：等兩個子 shell，印兩個 enqueue 的區間與結束碼，再逐個印輸出。
_ENQUEUES_FINISH_SH = r"""
wait "$p1"
wait "$p2"
cat "$out/t1" "$out/t2" 2>/dev/null
echo "@@ output 1"; cat "$out/1" 2>/dev/null
echo "@@ output 2"; cat "$out/2" 2>/dev/null
echo "@@ end"
rm -rf "$out"
"""
TWO_ENQUEUES_SH = _ENQUEUES_START_SH + _ENQUEUES_FINISH_SH

# 讀檔的同時跑兩個 enqueue（期限 $1 秒）：先看 /proc 等到讀檔子行程出現，記第一次看到之後的
# 時間（不早於它真的開始）；起兩個 enqueue；之後每一輪先記時間、再確認同一個行程還在，最後一次
# 還在的那一輪的時間是它的結束（不晚於它真的結束）。子行程的區間因此一定在它真正的生命期之內。
ENQUEUES_DURING_READ_SH = (
    r"""
deadline=$(( $(date +%s) + $1 ))
pid=
while [ -z "$pid" ]; do
  hit=$(grep -a -l -e '"""
    + CHILD_PATTERN
    + r"""' /proc/[0-9]*/cmdline 2>/dev/null | head -n 1)
  if [ -n "$hit" ]; then
    first=$(date +%s%N)
    pid=${hit#/proc/}
    pid=${pid%/cmdline}
  elif [ "$(date +%s)" -gt "$deadline" ]; then
    echo "child-not-seen"
    exit 3
  fi
done
"""
    + _ENQUEUES_START_SH
    + r"""
last=$first
while :; do
  t=$(date +%s%N)
  grep -a -q -e '"""
    + CHILD_PATTERN
    + r"""' "/proc/$pid/cmdline" 2>/dev/null || break
  last=$t
  if [ "$(date +%s)" -gt "$deadline" ]; then echo "child-still-running"; break; fi
done
echo "child $pid $first $last"
"""
    + _ENQUEUES_FINISH_SH
)

# worker 本機放讀檔暫存檔的資料夾（radar/entrypoints/bootstrap 的 PDF_WORK_DIR_NAME）裡
# 還有幾個東西。
LOCAL_WORK_SH = r"""
d="${TMPDIR:-/tmp}/radar-upload"
if [ -d "$d" ]; then ls -A "$d" | wc -l; else echo 0; fi
"""


class BenchError(Exception):
    """量測沒辦法繼續（保護沒過、容器沒起來、上限不對、逾時、容器在量測中結束）。"""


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
        raise BenchError(f"radar-bench 的 {service} 沒在跑；先執行 deploy/bench.sh up")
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


def new_start_problems(before: ContainerInfo, after: ContainerInfo) -> list[str]:
    """重啟之後是不是新的一次啟動（`StartedAt` 變了）而且在跑。"""
    problems: list[str] = []
    if after.started_at == before.started_at:
        problems.append(f"重啟後 StartedAt 沒變（{after.started_at}），不是新的一次啟動")
    if after.status != "running":
        problems.append(f"重啟後狀態是 {after.status}")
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
    """重啟 `service`、等它好了（api：健康檢查；worker：**這次重啟之後**才登記的那一列），確認是新的
    一次啟動（`StartedAt` 和重啟前不同），回這一次啟動。"""
    before = container_info(container_id(service))
    worker_row = latest_worker_row() if service == "worker" else 0
    compose("restart", service)
    if service == "api":
        wait_until("api 健康", lambda: services().get("api", {}).get("Health") == "healthy")
    else:
        wait_until(
            "worker 接上佇列",
            lambda: (
                services().get("worker", {}).get("State") == "running"
                and latest_worker_row() > worker_row
            ),
        )
    cid = container_id(service)
    after = container_info(cid)
    problems = new_start_problems(before, after)
    if problems:
        raise BenchError(f"{service}：{'；'.join(problems)}")
    return Instance(service, cid, after.started_at, after.restart_count)


# --- 取樣 -------------------------------------------------------------------------------------


@dataclass
class Sample:
    samples: int
    containers: dict[str, dict[str, Any]]


def check_limit(service: str, limit: int | None) -> None:
    """`memory.max` 一定要是 compose 的 mem_limit（api 350 MiB／worker 400 MiB）；不是就停。"""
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


def _request(token: str, method: str, path: str, body: Any, headers: dict[str, str]) -> Any:
    if not path.startswith("/api/"):
        raise BenchError("只呼叫量測 api 的路徑")
    request = urllib.request.Request(
        API_BASE + path,
        data=body,
        method=method,
        headers={"Cookie": f"{SESSION_COOKIE}={token}", "Origin": API_BASE, **headers},
    )
    try:
        with _OPENER.open(request, timeout=HTTP_TIMEOUT_SECONDS) as response:
            data = response.read()
            return json.loads(data) if data else None
    except urllib.error.HTTPError as exc:
        raise BenchError(f"{method} {path} 回 {exc.code}：{exc.read()[:300]!r}") from None


def logout(token: str) -> bool:
    """撤銷量測的 session（結束時一定做）。失敗印出來、回 False（結束碼非 0，報告照寫）。"""
    try:
        _request(token, "POST", "/api/v1/auth/logout", b"", {})
    except (BenchError, OSError) as exc:
        print(f"登出失敗：{exc}", file=sys.stderr)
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


def local_work_files() -> int:
    """worker 本機的讀檔暫存資料夾裡還有幾個東西（讀完不管成不成功都要清空）。"""
    out = compose("exec", "-T", "worker", "sh", "-c", LOCAL_WORK_SH).strip()
    try:
        return int(out)
    except ValueError:
        raise BenchError("讀不到 worker 本機暫存資料夾的內容數") from None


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


def max_job_id() -> int:
    return int(psql("SELECT coalesce(max(id), 0) FROM procrastinate_jobs;")[0][0])


# 一筆 sweep：（id、狀態、排入的時間、離開 todo 的時間）；時間是 procrastinate_events 的 `at`
# （資料庫的時鐘，微秒），沒有那個事件是 None。
SweepJob = tuple[int, str, int | None, int | None]


def sweep_jobs_after(before: int) -> list[SweepJob]:
    """`id > before` 的 sweep 工作與它們的事件時間：`deferred`（排入）與第一個
    `started`／`cancelled`（離開 todo）。"""
    rows = psql(
        "SELECT j.id, j.status,"
        " coalesce((extract(epoch FROM min(e.at) FILTER (WHERE e.type = 'deferred'))"
        " * 1000000)::bigint::text, ''),"
        " coalesce((extract(epoch FROM min(e.at) FILTER (WHERE e.type IN ('started', 'cancelled')))"
        " * 1000000)::bigint::text, '')"
        " FROM procrastinate_jobs AS j LEFT JOIN procrastinate_events AS e ON e.job_id = j.id"
        " WHERE j.task_name = 'sweep' AND j.id > :before GROUP BY j.id, j.status ORDER BY j.id;",
        before=int(before),
    )
    return [
        (int(row[0]), row[1], int(row[2]) if row[2] else None, int(row[3]) if row[3] else None)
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
            f"worker 本機暫存還有 {outcome.get('local_work_files')} 個",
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


@dataclass
class EnqueueReport:
    """worker 容器裡那個 `sh -c` 印的：子行程與兩個 enqueue 的區間（同一個時鐘，ns）、結束碼、
    輸出。"""

    # 讀檔子行程：（第一次看到之後的時間, 最後一次還在的那一輪的時間）；沒有這一項是 None。
    child: tuple[int, int] | None = None
    # "1"、"2" →（開始, 結束, 結束碼）。
    runs: dict[str, tuple[int, int, int]] = field(default_factory=dict)
    outputs: dict[str, str] = field(default_factory=dict)
    # child-not-seen、child-still-running 這類標記。
    notes: list[str] = field(default_factory=list)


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
        words = line.split()
        try:
            if len(words) == 4 and words[0] == "child":
                report.child = (int(words[2]), int(words[3]))
            elif len(words) == 5 and words[0] == "enqueue" and words[1] in {"1", "2"}:
                report.runs[words[1]] = (int(words[2]), int(words[3]), int(words[4]))
            elif line.strip():
                report.notes.append(line.strip()[:200])
        except ValueError:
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
      事件證明後排入的那一筆是在先排入的那一筆**離開 todo 之後**才排入（排隊鎖只在 todo 時擋，
      這時排第二筆是對的）。第二筆在第一筆還是 todo 時就排入：去重沒擋住，失敗。
    兩種都要兩個結束碼是 0、開始之後的每一筆 sweep 都 `succeeded`。回（問題, 結果的種類與兩筆的
    時間）。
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
            {"id": job[0], "status": job[1], "deferred_us": job[2], "left_todo_us": job[3]}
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
    """兩筆 sweep：後排入的那一筆的 `deferred` 時間晚於先排入那一筆離開 todo 的時間。"""
    if any(job[2] is None for job in sweeps):
        return ["資料庫沒有兩筆 sweep 的排入時間，證明不了第二筆是第一筆離開 todo 之後才排入"]
    first, second = sorted(sweeps, key=lambda job: (job[2], job[0]))
    if first[3] is None or second[2] is None or not second[2] > first[3]:
        return [
            f"兩個都排入，但第二筆 {second[0]}（排入 {second[2]}）在第一筆 {first[0]} 還是 todo 時"
            f"（離開 todo {first[3]}）就排入了：去重沒擋住"
        ]
    return []


def judge_overlap(report: EnqueueReport) -> tuple[list[str], dict[str, Any]]:
    """讀檔子行程與兩個 enqueue 的區間（同一個時鐘）要有共同區間。回（問題, 三個區間與共同區間
    長度）。"""
    intervals: dict[str, tuple[int, int]] = {}
    problems: list[str] = []
    if report.child is None:
        problems.append("沒有記到讀檔子行程的區間")
    else:
        intervals["child"] = report.child
    for n in ("1", "2"):
        run = report.runs.get(n)
        if run is None:
            problems.append(f"沒有記到第 {n} 個 enqueue 的區間")
        else:
            intervals[f"enqueue_{n}"] = (run[0], run[1])
    for name, (begin, end) in intervals.items():
        if begin > end:
            problems.append(f"{name} 的區間開始比結束晚")
    common_ns: int | None = None
    if not problems:
        common_ns = min(end for _, end in intervals.values()) - max(
            begin for begin, _ in intervals.values()
        )
        if common_ns <= 0:
            problems.append("讀檔子行程與兩個 enqueue 沒有共同區間（沒有真的重疊）")
    detail = {
        "intervals_ns": {name: list(span) for name, span in intervals.items()},
        "common_ns": common_ns,
        "common_ms": None if common_ns is None else round(common_ns / 1e6, 1),
    }
    return problems, detail


def judge_binding(identify_jobs: Sequence[tuple[int, str, str]], item_id: str) -> list[str]:
    """這段時間只有這一份在讀：開始之後的辨認工作恰好一筆，而且是這次上傳的項目。"""
    items = [job[2] for job in identify_jobs]
    if items != [item_id]:
        return [f"開始之後的辨認工作有 {len(items)} 筆（應該只有這次上傳的一筆）"]
    return []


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
        "剩餘＝memory.max − max(peak, 取樣最大值)；OOM 是重啟之後的次數。",
        "",
        "| 項目 | 成功次數 | 取樣最大值 MiB（每次） | memory.peak MiB（每次） | 上限 MiB"
        " | 剩餘 MiB（最少） | OOM（oom／oom_kill） | 共同區間 ms（每次） | 兩個 enqueue（每次） |",
        "|---|---|---|---|---|---|---|---|---|",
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
            lines.append(f"| {item} | 0／{len(runs)} | — | — | — | — | — | — | — |")
            continue
        overlaps = [run.get("overlap", {}).get("common_ms") for run in good]
        outcomes = [run.get("enqueue_outcome", {}).get("kind") for run in good]
        lines.append(
            f"| {item} | {len(good)}／{len(runs)}"
            f" | {'、'.join(str(run['max_current_mib']) for run in good)}"
            f" | {'、'.join(str(run['peak_since_restart_mib']) for run in good)}"
            f" | {good[0]['limit_mib']}"
            f" | {min(run['remaining_mib'] for run in good)}"
            f" | {sum(run['oom'] for run in good)}／{sum(run['oom_kill'] for run in good)}"
            f" | {'、'.join('—' if ms is None else str(ms) for ms in overlaps)}"
            f" | {'、'.join(kind or '—' for kind in outcomes)} |"
        )
    lines += ["", "## 失敗（不進上表）", ""] + (failures or ["（沒有）"])
    lines += ["", "## 讀不了、照實記錄（不算失敗、不進上表）", ""] + (expected or ["（沒有）"])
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
    instance = restart(service)
    with sampling(instance) as result:
        time.sleep(seconds)  # 量測的時間窗（閒置多久），不是等東西
    problems = check_instance(instance)
    return finish_run(container_result(result[0], instance.cid, service), problems)


def measure_api_receive(token: str, pdf: Path, kind: PdfKind) -> dict[str, Any]:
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
    """等 `id > before` 的 sweep 工作全部離開 todo／doing，回它們（含事件時間）。"""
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
        "runs": {n: list(run) for n, run in report.runs.items()},
        "outputs_tail": {n: out[-600:] for n, out in report.outputs.items()},
        "notes": report.notes,
    }


def measure_two_enqueues() -> dict[str, Any]:
    instance = restart("worker")
    before = max_job_id()
    with sampling(instance) as result:
        completed = subprocess.run(
            [*COMPOSE, "exec", "-T", "worker", "sh", "-c", TWO_ENQUEUES_SH],
            capture_output=True,
            text=True,
            check=False,
        )
        report = parse_enqueue_report(completed.stdout)
        sweeps = _wait_sweeps(before, abort=lambda: check_instance(instance))
    problems: list[str] = []
    if completed.returncode != 0:
        problems.append(f"跑兩個 enqueue 的 sh 結束碼 {completed.returncode}")
    enqueue_problems, enqueue_outcome = judge_enqueues(report, sweeps)
    problems += enqueue_problems + check_instance(instance)
    memory = container_result(result[0], instance.cid, "worker")
    return {
        **finish_run(memory, problems),
        "enqueue": _enqueue_detail(report),
        "enqueue_outcome": enqueue_outcome,
    }


def measure_read_with_two_enqueues(
    token: str, pdf: Path, kind: PdfKind, *, allow_memory_limit: bool = False
) -> dict[str, Any]:
    """worker 讀一份 PDF 的同時跑兩個 `radar enqueue sweep`（ADR-0003「取捨」那一條的重疊情境）。

    worker 容器裡同一個 `sh -c` 看 `/proc` 等到讀檔子行程出現，再同時起兩個 enqueue；三者的區間用
    同一個時鐘記，沒有共同區間就算失敗。開始之後的辨認工作恰好一筆、是這次上傳的項目（這段時間只有
    這一份在讀，看到的子行程就是讀它的）。"""
    instance = restart("worker")

    def alive() -> list[str]:
        return check_instance(instance)

    before = max_job_id()
    with sampling(instance) as result:
        watcher = subprocess.Popen(
            [*COMPOSE, "exec", "-T", "worker", "sh", "-c", ENQUEUES_DURING_READ_SH,
             "enqueues-during-read", str(CHILD_TIMEOUT_SECONDS)],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        )  # fmt: skip
        try:
            item_id = upload(token, pdf)
            output, err = watcher.communicate(timeout=CHILD_TIMEOUT_SECONDS + 120)
        except BaseException:
            watcher.kill()
            watcher.communicate()
            raise
        database = wait_identify(item_id, abort=alive)
        report = parse_enqueue_report(output)
        sweeps = _wait_sweeps(before, abort=alive)
    problems: list[str] = []
    if watcher.returncode != 0:
        problems.append(
            f"等子行程與兩個 enqueue 的 sh 結束碼 {watcher.returncode}"
            f"（{(output + err).strip()[-200:]}）"
        )
    overlap_problems, overlap = judge_overlap(report)
    enqueue_problems, enqueue_outcome = judge_enqueues(report, sweeps)
    problems += overlap_problems + enqueue_problems
    problems += judge_binding(jobs_after("identify_upload", before), item_id)
    problems += check_instance(instance)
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
    }


# --- 主程式 --------------------------------------------------------------------------------------


def preflight() -> None:
    """量之前：本機 Docker、這個 clone 的 radar-bench、api 與 worker 都過三道保護。"""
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
