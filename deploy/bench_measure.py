#!/usr/bin/env python3
"""量測環境的記憶體量測（Story 6.3、ADR-0079；量法照 ADR-0003 2026-11-14 那一節）。

先 `deploy/bench.sh up`，再在 repo 根目錄執行（只用標準函式庫，不 import radar）：

    python3 deploy/bench_measure.py --out <輸出資料夾>            # 每項 3 次
    python3 deploy/bench_measure.py --out <資料夾> --runs 1 --scale 0.02 --idle-seconds 1   # 試跑

做的事：

1. 只碰 Compose 專案 `radar-bench`：docker 指令只有兩種開頭——`COMPOSE`（`-p radar-bench`
   `-f compose.bench.yaml`、不讀 .env）與 `DOCKER_INSPECT_LABELS`（只用 `--format` 讀兩個 compose
   標籤）。設了 `DOCKER_HOST`、`DOCKER_CONTEXT` 就不做。`tests/arch/test_bench_env.py` 守。
2. 開始之前：api、worker 容器的 compose 專案標籤是 `radar-bench`、工作目錄標籤是這個 clone；在 api、
   worker 容器裡各跑一次 `radar bench check`（啟動時同一套三道保護），沒過就停。
3. `radar bench session` 在量測資料庫建 `bench@example.test` 與 session（不經 Tunnel、Access），
   之後經 `127.0.0.1:18000` 呼叫 api 建批次、上傳（沒勾下載聲明：讀完就刪，不進 `pdf/`）。
   HTTP 不走代理、不跟轉址；結束時登出（撤銷 session）。
4. 執行時在暫存資料夾產生 PDF（一份接近 50 MiB、兩份大的而且圖多的、一份第一頁文字內容流很大的），
   量完就刪，不進 repo。
5. 記憶體從 cgroup 讀：`sampler`（compose.bench.yaml 的容器，唯讀掛 `/sys/fs/cgroup`、不是特權容器）
   開始時與結束時讀 `memory.max`、`memory.peak`、`memory.events`（`oom`、`oom_kill`），中間每 50 ms
   讀一次 `memory.current` 取最大值。每一項量之前都重啟那個容器：`memory.peak` 從那次重啟算起，
   **包含重啟到量完之間的啟動峰值**。`memory.max` 不是 api 350 MiB／worker 400 MiB 就停。
   剩餘＝`memory.max − max(memory.peak, 取樣最大值)`。量測期間 OOM 次數有增加，那一次算失敗。
6. 每一次讀檔都驗證結果（工作 `succeeded`、頁數對、有標題、暫存刪了、沒有讀不了的原因）；失敗的
   那一次不進餘裕表、另外列。第一頁文字內容流很大的 PDF 讀不了、原因是 `memory_limit` 時照實另列
   （這本身就是要的數據），不算失敗。有任何失敗，結束碼是 1。
7. 每一項量 `--runs` 次（預設 3），結果寫成 JSON 與 Markdown 表到 `--out`。`--scale` 不是 1 時，
   項目名稱與輸出都標「試跑」。

項目：api 閒置、api 收 50 MiB、worker 閒置、worker 讀 50 MiB（子行程在 worker 容器裡，數字是
兩者合計）、同時兩個 `radar enqueue sweep`、worker 讀 50 MiB 的同時跑兩個 `radar enqueue sweep`、
worker 讀圖多的 PDF（兩種）、worker 讀第一頁文字很多的 PDF。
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
from dataclasses import dataclass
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
# docker 指令的開頭之二：只讀容器的兩個 compose 標籤（專案、工作目錄），一定帶 --format
# （不帶會印出整份設定，含環境變數）。
DOCKER_INSPECT_LABELS: tuple[str, ...] = (
    "docker",
    "inspect",
    "--format",
    '{{index .Config.Labels "com.docker.compose.project"}}'
    '|{{index .Config.Labels "com.docker.compose.project.working_dir"}}',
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
# 等子行程出現的上限（秒）：上傳 50 MiB 加上 worker 接到工作。
CHILD_TIMEOUT_SECONDS = 300
HTTP_TIMEOUT_SECONDS = 900
POLL_SECONDS = 0.5
CONTAINER_ID = re.compile(r"[0-9a-f]{64}")
# 讀檔子行程（radar/adapters/pdf 的 CHILD_MODULE）。寫成正規式，grep 自己的指令列不會對到自己。
CHILD_PATTERN = r"radar[.]adapters[.]pdf[.]child"
# 讀不了、但照實記錄的原因（第一頁文字很多的 PDF 超過子行程的記憶體上限）。
EXPECTED_READ_FAILURES = frozenset({"memory_limit"})
QUEUED_TEXT = "已排入 sweep"
ALREADY_QUEUED_TEXT = "sweep 已經在排隊"

# 在 sampler 容器裡跑（python -I -c）：找到每個容器的 cgroup（只收兩種標準路徑），讀開始的值、
# 印 ready，之後每 interval 讀一次 memory.current，stdin 關掉就讀結束的值、印一行 JSON。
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
print("ready", flush=True)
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

# 在 worker 容器裡跑（sh -c）：同時起兩個 `radar enqueue sweep`，各自 wait、收結束碼，再印兩份輸出。
TWO_ENQUEUES_SH = r"""
out=$(mktemp -d)
radar enqueue sweep >"$out/1" 2>&1 & p1=$!
radar enqueue sweep >"$out/2" 2>&1 & p2=$!
wait "$p1"; s1=$?
wait "$p2"; s2=$?
echo "exit $s1 $s2"
echo "== 1"; cat "$out/1"
echo "== 2"; cat "$out/2"
rm -rf "$out"
"""

# 同上，但先等到讀檔子行程出現（看 /proc 的指令列；期限 $1 秒）才起兩個 enqueue。
ENQUEUES_DURING_READ_SH = (
    r"""
deadline=$(( $(date +%s) + $1 ))
until grep -a -l -e '"""
    + CHILD_PATTERN
    + r"""' /proc/[0-9]*/cmdline >/dev/null 2>&1; do
  if [ "$(date +%s)" -gt "$deadline" ]; then echo "child-not-seen"; exit 3; fi
done
echo "child-seen"
"""
    + TWO_ENQUEUES_SH
)


class BenchError(Exception):
    """量測沒辦法繼續（保護沒過、容器沒起來、上限不對、逾時）。"""


# --- docker（只經 COMPOSE 與 DOCKER_INSPECT_LABELS） --------------------------------------------


def compose(*args: str, stdin: str | None = None, check: bool = True) -> str:
    result = subprocess.run(
        [*COMPOSE, *args], input=stdin, capture_output=True, text=True, check=False
    )
    if check and result.returncode != 0:
        raise BenchError(f"docker compose {args[0]} 失敗：{result.stderr.strip()[-800:]}")
    return result.stdout


def container_labels(cid: str) -> tuple[str, str]:
    """容器的 compose 專案標籤與工作目錄標籤（只讀這兩個，`--format` 固定）。"""
    if not CONTAINER_ID.fullmatch(cid):
        raise BenchError("容器 ID 不是 64 碼十六進位")
    result = subprocess.run(
        [*DOCKER_INSPECT_LABELS, cid], capture_output=True, text=True, check=False
    )
    if result.returncode != 0:
        raise BenchError(f"讀不到容器的標籤：{result.stderr.strip()[-300:]}")
    project, _, working_dir = result.stdout.strip().partition("|")
    return project, working_dir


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
    """服務的完整容器 ID（只收 64 碼十六進位的一個）。"""
    cid = compose("ps", "--quiet", "--no-trunc", service).strip()
    if not cid:
        raise BenchError(f"radar-bench 的 {service} 沒在跑；先執行 deploy/bench.sh up")
    if not CONTAINER_ID.fullmatch(cid):
        raise BenchError(f"radar-bench 的 {service} 的容器 ID 不是一個 64 碼十六進位")
    return cid


def wait_until(
    what: str, condition: Callable[[], bool], timeout: float = READY_TIMEOUT_SECONDS
) -> None:
    """有條件的等：每 POLL_SECONDS 看一次 `condition()`，到了就回，超過 `timeout` 秒就停。"""
    deadline = time.monotonic() + timeout
    while not condition():
        if time.monotonic() > deadline:
            raise BenchError(f"等 {what} 超過 {timeout:g} 秒")
        time.sleep(POLL_SECONDS)


def restart_api() -> None:
    compose("restart", "api")
    wait_until("api 健康", lambda: services().get("api", {}).get("Health") == "healthy")


def latest_worker_row() -> int:
    rows = psql("SELECT coalesce(max(id), 0) FROM procrastinate_workers;")
    return int(rows[0][0])


def restart_worker() -> None:
    """重啟 worker，等**這次重啟之後**才登記的那一列（重啟前先記下最大的 id）。"""
    before = latest_worker_row()
    compose("restart", "worker")
    wait_until(
        "worker 接上佇列",
        lambda: (
            services().get("worker", {}).get("State") == "running" and latest_worker_row() > before
        ),
    )


# --- 取樣 -------------------------------------------------------------------------------------


@dataclass
class Sample:
    samples: int
    containers: dict[str, dict[str, Any]]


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
def sampling(*cids: str) -> Iterator[list[Sample]]:
    """區塊執行期間每 50 ms 讀一次這些容器的 memory.current；離開區塊後結果放進回傳的串列。

    取樣的容器名稱固定（`radar-bench-sampler`）；沒在期限內開始、結束不了、區塊出錯時都用
    COMPOSE 停掉並移除。區塊本身出錯時保留那個錯誤（取樣這邊的錯不蓋掉它）。
    """
    for cid in cids:
        if not CONTAINER_ID.fullmatch(cid):
            raise BenchError("容器 ID 不是 64 碼十六進位")
    process = subprocess.Popen(
        [*COMPOSE, "--profile", "measure", "run", "--rm", "-T", "--name", SAMPLER_NAME,
         "sampler", "python", "-I", "-c", SAMPLER_PY, str(SAMPLE_INTERVAL_MS), *cids],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
    )  # fmt: skip
    assert process.stdin is not None
    line = _read_ready(process)
    if line.strip() != "ready":
        process.kill()
        _remove_sampler()
        _, err = process.communicate()
        raise BenchError(f"取樣的容器沒有開始：{(line + err).strip()[-800:]}")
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


def logout(token: str) -> None:
    """撤銷量測的 session（結束時一定做；失敗只印出來）。"""
    try:
        _request(token, "POST", "/api/v1/auth/logout", b"", {})
    except (BenchError, OSError) as exc:
        print(f"登出失敗：{exc}", file=sys.stderr)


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


def wait_identify(item_id: str) -> dict[str, Any]:
    """等辨認工作做完（succeeded／failed），回項目的狀態與讀到的東西（只有有沒有，不印內容）。"""
    item = str(uuid.UUID(item_id))

    def job_status() -> str | None:
        rows = psql(
            "SELECT status FROM procrastinate_jobs WHERE task_name = 'identify_upload'"
            " AND args->>'upload_item_id' = :'item_id' ORDER BY id DESC LIMIT 1;",
            item_id=item,
        )
        return rows[0][0] if rows else None

    wait_until("辨認工作", lambda: job_status() in {"succeeded", "failed"}, JOB_TIMEOUT_SECONDS)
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


def read_failure(item_id: str, since: str) -> dict[str, Any] | None:
    """worker 日誌裡這一份「讀不了」的原因（reason、detail）；找不到回 None。"""
    out = compose("logs", "--no-color", "--no-log-prefix", "--since", since, "worker")
    for line in out.splitlines():
        if item_id in line and line.lstrip().startswith("{"):
            try:
                record = json.loads(line)
            except ValueError:
                continue
            if record.get("upload_item_id") == item_id and "reason" in record:
                return {"reason": record.get("reason"), "detail": record.get("detail")}
    return None


def sweep_jobs_after(before: int) -> list[str]:
    rows = psql(
        "SELECT status FROM procrastinate_jobs WHERE task_name = 'sweep' AND id > :before"
        " ORDER BY id;",
        before=int(before),
    )
    return [row[0] for row in rows]


def max_job_id() -> int:
    return int(psql("SELECT coalesce(max(id), 0) FROM procrastinate_jobs;")[0][0])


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

    剩餘＝`memory.max − max(memory.peak, 取樣最大值)`；OOM 次數是結束減開始（量測期間增加的）。
    """
    data = sample.containers[cid]
    start, end = data["start"], data["end"]
    expected = EXPECTED_LIMIT_BYTES[service]
    for when in (start, end):
        if when["limit"] != expected:
            raise BenchError(
                f"{service} 的 memory.max 是 {when['limit']}，"
                f"不是 {expected}（compose 的 mem_limit）"
            )
    worst = max(end["peak"], data["max_current"])
    oom = (end["events"]["oom"] - start["events"]["oom"]) + (
        end["events"]["oom_kill"] - start["events"]["oom_kill"]
    )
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
        "oom_events_during": oom,
        "max_current_bytes": data["max_current"],
        "peak_bytes": end["peak"],
        "limit_bytes": expected,
    }


def judge_read(
    outcome: Mapping[str, Any], *, expected_pages: int, allow_memory_limit: bool = False
) -> tuple[str, str | None]:
    """一次讀檔的判定：("ok", None)、("expected", 原因) 或 ("failed", 原因)。

    成功要全部符合：工作 `succeeded`、項目 `identifying`、頁數對、有標題、暫存刪了、沒有讀不了的
    原因。`allow_memory_limit` 時，讀不了而原因是 `memory_limit` 算「照實記錄」，不算失敗。
    """
    failure = outcome.get("failure")
    reason = failure.get("reason") if isinstance(failure, Mapping) else None
    if (
        allow_memory_limit
        and outcome.get("item_status") == "failed"
        and reason in (EXPECTED_READ_FAILURES)
    ):
        return "expected", f"讀不了：{reason}"
    checks = [
        (outcome.get("job") == "succeeded", f"工作是 {outcome.get('job')}"),
        (outcome.get("item_status") == "identifying", f"項目是 {outcome.get('item_status')}"),
        (
            outcome.get("page_count") == expected_pages,
            f"頁數 {outcome.get('page_count')}，應該是 {expected_pages}",
        ),
        (outcome.get("has_title") is True, "沒有標題"),
        (outcome.get("tmp_deleted") is True, "暫存沒刪"),
        (failure is None, f"讀不了：{reason}"),
    ]
    problems = [message for ok, message in checks if not ok]
    return ("ok", None) if not problems else ("failed", "；".join(problems))


def judge_enqueues(output: str) -> list[str]:
    """兩個同時的 `radar enqueue sweep` 的問題：兩個都結束碼 0、一個排入一個「已經在排隊」。"""
    problems: list[str] = []
    exit_line = next((line for line in output.splitlines() if line.startswith("exit ")), None)
    if exit_line != "exit 0 0":
        problems.append(f"結束碼不是兩個 0（{exit_line}）")
    queued = output.count(QUEUED_TEXT)
    already = output.count(ALREADY_QUEUED_TEXT)
    if (queued, already) != (1, 1):
        problems.append(f"排入 {queued} 次、已經在排隊 {already} 次（應該各 1）")
    return problems


def judge_sweeps(statuses: Sequence[str]) -> list[str]:
    """這一項排入的 sweep 工作：至少一筆，而且全部 `succeeded`。"""
    if not statuses:
        return ["沒有排入任何 sweep 工作"]
    if any(status != "succeeded" for status in statuses):
        return [f"sweep 工作的狀態：{'、'.join(statuses)}"]
    return []


def finish_run(
    memory: dict[str, Any], problems: list[str], expected: str | None = None
) -> dict[str, Any]:
    """把一次量測的記憶體數字與問題合起來：OOM 有增加也算失敗。"""
    problems = list(problems)
    if memory["oom_events_during"]:
        problems.append(f"量測期間 OOM 增加 {memory['oom_events_during']} 次")
    status = "failed" if problems else ("expected" if expected else "ok")
    return {
        **memory,
        "status": status,
        "problem": "；".join(problems) if problems else expected,
    }


def summarize(report: Mapping[str, Any]) -> str:
    """Markdown 報表：成功的才進餘裕表；失敗、照實記錄的讀不了各列一節。"""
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
        "剩餘＝memory.max − max(peak, 取樣最大值)。",
        "",
        "| 項目 | 成功次數 | 取樣最大值 MiB（每次） | memory.peak MiB（每次） | 上限 MiB"
        " | 剩餘 MiB（最少） | OOM 增加 |",
        "|---|---|---|---|---|---|---|",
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
            lines.append(f"| {item} | 0／{len(runs)} | — | — | — | — | — |")
            continue
        lines.append(
            f"| {item} | {len(good)}／{len(runs)}"
            f" | {'、'.join(str(run['max_current_mib']) for run in good)}"
            f" | {'、'.join(str(run['peak_since_restart_mib']) for run in good)}"
            f" | {good[0]['limit_mib']}"
            f" | {min(run['remaining_mib'] for run in good)}"
            f" | {sum(run['oom_events_during'] for run in good)} |"
        )
    lines += ["", "## 失敗（不進上表）", ""] + (failures or ["（沒有）"])
    lines += ["", "## 讀不了、照實記錄（不算失敗、不進上表）", ""] + (expected or ["（沒有）"])
    return "\n".join(lines) + "\n"


def has_failures(results: Mapping[str, Sequence[Mapping[str, Any]]]) -> bool:
    return any(run["status"] == "failed" for runs in results.values() for run in runs)


# --- 量測項目 -----------------------------------------------------------------------------------


def _now_iso() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def measure_idle(service: str, seconds: float) -> dict[str, Any]:
    if service == "api":
        restart_api()
    else:
        restart_worker()
    cid = container_id(service)
    with sampling(cid) as result:
        time.sleep(seconds)  # 量測的時間窗（閒置多久），不是等東西
    return finish_run(container_result(result[0], cid, service), [])


def _read_outcome(item_id: str, since: str) -> dict[str, Any]:
    outcome = wait_identify(item_id)
    needs_reason = outcome["job"] != "succeeded" or outcome["item_status"] == "failed"
    return {**outcome, "failure": read_failure(item_id, since) if needs_reason else None}


def measure_api_receive(token: str, pdf: Path, kind: PdfKind) -> dict[str, Any]:
    restart_api()
    cid = container_id("api")
    since = _now_iso()
    started = time.monotonic()
    with sampling(cid) as result:
        item_id = upload(token, pdf)
    seconds = round(time.monotonic() - started, 2)
    # 等 worker 讀完（下一項才不會疊在一起），收的這一份也要讀得成功。
    outcome = _read_outcome(item_id, since)
    _, problem = judge_read(outcome, expected_pages=kind.pages)
    memory = container_result(result[0], cid, "api")
    run = finish_run(memory, [problem] if problem else [])
    return {**run, "upload_seconds": seconds, **outcome}


def measure_worker_read(
    token: str, pdf: Path, kind: PdfKind, *, allow_memory_limit: bool = False
) -> dict[str, Any]:
    restart_worker()
    cid = container_id("worker")
    since = _now_iso()
    started = time.monotonic()
    with sampling(cid) as result:
        item_id = upload(token, pdf)
        outcome = wait_identify(item_id)
    seconds = round(time.monotonic() - started, 2)
    needs_reason = outcome["job"] != "succeeded" or outcome["item_status"] == "failed"
    outcome["failure"] = read_failure(item_id, since) if needs_reason else None
    status, problem = judge_read(
        outcome, expected_pages=kind.pages, allow_memory_limit=allow_memory_limit
    )
    memory = container_result(result[0], cid, "worker")
    if status == "expected":
        run = finish_run(memory, [], expected=problem)
    else:
        run = finish_run(memory, [problem] if problem else [])
    return {**run, "upload_and_read_seconds": seconds, **outcome}


def _wait_sweeps(before: int) -> list[str]:
    """等 `id > before` 的 sweep 工作全部離開 todo／doing，回它們的狀態。"""
    wait_until(
        "sweep 做完",
        lambda: not any(status in {"todo", "doing"} for status in sweep_jobs_after(before)),
        JOB_TIMEOUT_SECONDS,
    )
    return sweep_jobs_after(before)


def measure_two_enqueues() -> dict[str, Any]:
    restart_worker()
    cid = container_id("worker")
    before = max_job_id()
    with sampling(cid) as result:
        output = compose("exec", "-T", "worker", "sh", "-c", TWO_ENQUEUES_SH)
        statuses = _wait_sweeps(before)
    problems = judge_enqueues(output) + judge_sweeps(statuses)
    memory = container_result(result[0], cid, "worker")
    return {**finish_run(memory, problems), "sweep_statuses": statuses}


def measure_read_with_two_enqueues(token: str, pdf: Path, kind: PdfKind) -> dict[str, Any]:
    """worker 讀 50 MiB 的同時跑兩個 `radar enqueue sweep`（ADR-0003「取捨」那一條的重疊情境）：
    worker 容器裡看得到讀檔子行程之後，才在同一個 `sh -c` 同時起兩個 enqueue。"""
    restart_worker()
    cid = container_id("worker")
    before = max_job_id()
    since = _now_iso()
    with sampling(cid) as result:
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
        outcome = wait_identify(item_id)
        statuses = _wait_sweeps(before)
    needs_reason = outcome["job"] != "succeeded" or outcome["item_status"] == "failed"
    outcome["failure"] = read_failure(item_id, since) if needs_reason else None
    problems: list[str] = []
    if "child-seen" not in output.splitlines():
        problems.append(f"沒看到讀檔子行程就結束了（{(output + err).strip()[-200:]}）")
    else:
        problems += judge_enqueues(output) + judge_sweeps(statuses)
    _, problem = judge_read(outcome, expected_pages=kind.pages)
    if problem:
        problems.append(problem)
    alive = services().get("worker", {}).get("State") == "running" and container_id("worker") == cid
    if not alive:
        problems.append("worker 沒有活著（或換了容器）")
    memory = container_result(result[0], cid, "worker")
    return {**finish_run(memory, problems), **outcome, "sweep_statuses": statuses}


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
        project, working_dir = container_labels(container_id(service))
        if project != PROJECT or Path(working_dir).resolve() != ROOT:
            raise BenchError(
                f"{service} 容器不是這個 clone 的 {PROJECT}（{project}、{working_dir}）"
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


def run(args: argparse.Namespace) -> int:
    preflight()
    token = bench_session()
    work_dir = Path(tempfile.mkdtemp(prefix="radar-bench-pdf-", dir=args.work_dir))
    results: dict[str, list[dict[str, Any]]] = {}
    sizes: dict[str, int] = {}
    try:
        pdfs: dict[str, tuple[Path, PdfKind]] = {}
        for kind in pdf_kinds(args.scale):
            path = work_dir / f"{kind.name}.pdf"
            write_pdf(path, kind)
            pdfs[kind.name] = (path, kind)
            sizes[kind.name] = path.stat().st_size
        print("PDF：" + "、".join(f"{n} {s / MIB:.1f} MiB" for n, s in sizes.items()))
        large = pdfs["large-50mib"]
        plan: Sequence[tuple[str, Callable[[], dict[str, Any]]]] = (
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
                lambda: measure_worker_read(token, *pdfs["text-heavy"], allow_memory_limit=True),
            ),
        )
        for name, measure in plan:
            label = item_name(name, args.scale)
            for attempt in range(1, args.runs + 1):
                print(f"量 {label}（第 {attempt}／{args.runs} 次）", flush=True)
                results.setdefault(label, []).append(measure())
    finally:
        shutil.rmtree(work_dir, ignore_errors=True)
        logout(token)
    args.out.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    trial = args.scale != 1
    report = {
        "trial": trial,
        "measured_at": stamp,
        "runs": args.runs,
        "scale": args.scale,
        "idle_seconds": args.idle_seconds,
        "sample_interval_ms": SAMPLE_INTERVAL_MS,
        "expected_limit_bytes": EXPECTED_LIMIT_BYTES,
        "pdf_bytes": sizes,
        "results": results,
    }
    prefix = "trial-bench" if trial else "bench"
    (args.out / f"{prefix}-{stamp}.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    table = summarize(report)
    (args.out / f"{prefix}-{stamp}.md").write_text(table, encoding="utf-8")
    print(table)
    return 1 if has_failures(results) else 0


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
