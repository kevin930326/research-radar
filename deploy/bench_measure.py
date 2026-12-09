#!/usr/bin/env python3
"""量測環境的記憶體量測（Story 6.3、ADR-0079；量法照 ADR-0003 2026-11-14 那一節）。

先 `deploy/bench.sh up`，再在 repo 根目錄執行（只用標準函式庫，不 import radar）：

    python3 deploy/bench_measure.py --out <輸出資料夾>            # 每項 3 次
    python3 deploy/bench_measure.py --out <資料夾> --runs 1 --scale 0.02 --idle-seconds 1   # 試跑

做的事：

1. 只碰 Compose 專案 `radar-bench`：每一個 docker 指令都是下面的 `COMPOSE`（`-p radar-bench`
   `-f compose.bench.yaml`、不讀 .env）。`tests/arch/test_bench_env.py` 確認這支腳本沒有別的
   docker 指令。
2. 開始之前在量測的 api 容器裡跑 `radar bench check`（api、worker 啟動時同一套三道保護），沒過就停。
3. `radar bench session` 在量測資料庫建 `bench@example.test` 與 session（不經 Tunnel、Access），
   之後經 `127.0.0.1:18000` 呼叫 api 建批次、上傳（沒勾下載聲明：讀完就刪，不進 `pdf/`）。
4. 執行時在暫存資料夾產生 PDF（一份接近 50 MiB、幾份大的而且圖多的），量完就刪，不進 repo。
5. 記憶體從 cgroup 讀：`sampler`（compose.bench.yaml 的特權容器，唯讀掛 `/sys/fs/cgroup`）每 50 ms
   讀一次 `memory.current` 取最大值，結束時讀 `memory.peak`（容器這次啟動以來的最大值；
   每一次量之前都重啟那個容器，所以是這一次的）。兩個數字都含檔案快取。
   只讀 `radar-bench` 的 api、worker 容器。
6. 每一項量 `--runs` 次（預設 3），結果寫成 JSON 與 Markdown 表到 `--out`。

項目：api 閒置、api 收 50 MiB、worker 閒置、worker 讀 50 MiB（子行程在 worker 容器裡，數字是
兩者合計）、同時兩個 `radar enqueue sweep`、worker 讀大的而且圖多的 PDF（兩種）。
"""

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, BinaryIO

ROOT = Path(__file__).resolve().parents[1]
PROJECT = "radar-bench"
COMPOSE_FILE = ROOT / "compose.bench.yaml"
# 唯一的 docker 指令開頭：一定是 radar-bench 這個專案、這份 compose 檔，不讀 repo 根目錄的 .env。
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
API_BASE = "http://127.0.0.1:18000"
SESSION_COOKIE = "__Host-radar_session"
BENCH_DATABASE = "radar_bench"
MIB = 1024 * 1024
# config/uploads.yaml 的 max_file_mib（50）；「50 MiB 的 PDF」做成比上限少 256 KiB，收得下。
MAX_FILE_BYTES = 50 * MIB
LIMITS_MIB = {"api": 350, "worker": 400}
SAMPLE_INTERVAL_MS = 50
READY_TIMEOUT_SECONDS = 180
JOB_TIMEOUT_SECONDS = 600
POLL_SECONDS = 0.5

# 在 sampler 容器裡跑（python -I -c）：找到每個容器的 cgroup，印 ready，之後每 interval 讀一次
# memory.current，stdin 收到東西或關掉就停，印一行 JSON。
SAMPLER_PY = r"""
import json, os, select, sys
interval = int(sys.argv[1]) / 1000
ids = sys.argv[2:]
def find(cid):
    candidates = ("/sys/fs/cgroup/docker/" + cid,
                  "/sys/fs/cgroup/system.slice/docker-" + cid + ".scope")
    for path in candidates:
        if os.path.isfile(path + "/memory.current"):
            return path
    for root, dirs, files in os.walk("/sys/fs/cgroup"):
        if root.count("/") > 7:
            dirs[:] = []
            continue
        if cid in os.path.basename(root) and "memory.current" in files:
            return root
    sys.exit("找不到容器的 cgroup：" + cid[:12])
def read(path, name):
    with open(path + "/" + name) as f:
        value = f.read().split()[0]
    return None if value == "max" else int(value)
paths = {cid: find(cid) for cid in ids}
start = {cid: read(p, "memory.current") for cid, p in paths.items()}
highest = dict(start)
samples = 0
print("ready", flush=True)
while True:
    ready, _, _ = select.select([sys.stdin], [], [], interval)
    for cid, p in paths.items():
        highest[cid] = max(highest[cid], read(p, "memory.current"))
    samples += 1
    if ready:
        break
result = {
    cid: {
        "start": start[cid],
        "max_current": highest[cid],
        "end": read(p, "memory.current"),
        "peak": read(p, "memory.peak"),
        "limit": read(p, "memory.max"),
    }
    for cid, p in paths.items()
}
print(json.dumps({"samples": samples, "containers": result}), flush=True)
"""


class BenchError(Exception):
    """量測沒辦法繼續（保護沒過、容器沒起來、逾時）。"""


# --- docker（只經 COMPOSE） ------------------------------------------------------------------


def compose(*args: str, stdin: str | None = None, check: bool = True) -> str:
    result = subprocess.run(
        [*COMPOSE, *args], input=stdin, capture_output=True, text=True, check=False
    )
    if check and result.returncode != 0:
        raise BenchError(f"docker compose {args[0]} 失敗：{result.stderr.strip()[-800:]}")
    return result.stdout


def psql(sql: str) -> list[list[str]]:
    """在量測的 db 容器裡、對量測資料庫跑一句唯讀查詢；每列以 | 分隔。"""
    out = compose(
        "exec", "-T", "db", "psql", "--username", "postgres", "--dbname", BENCH_DATABASE,
        "--no-psqlrc", "--tuples-only", "--no-align", "--set", "ON_ERROR_STOP=1",
        "--command", sql,
    )  # fmt: skip
    return [line.split("|") for line in out.splitlines() if line]


def services() -> dict[str, dict[str, Any]]:
    rows: dict[str, dict[str, Any]] = {}
    for line in compose("ps", "--format", "json").splitlines():
        if line.strip():
            record = json.loads(line)
            rows[str(record["Service"])] = record
    return rows


def container_id(service: str) -> str:
    cid = compose("ps", "--quiet", service).strip()
    if not cid:
        raise BenchError(f"radar-bench 的 {service} 沒在跑；先執行 deploy/bench.sh up")
    full = compose("ps", "--quiet", "--no-trunc", service).strip()
    return full or cid


def wait_until(what: str, condition: Any, timeout: float = READY_TIMEOUT_SECONDS) -> None:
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
    rows = psql("SELECT coalesce(max(id), 0) FROM procrastinate_workers")
    return int(rows[0][0])


def restart_worker() -> None:
    before = latest_worker_row()
    compose("restart", "worker")
    # worker 開始接工作時會在 procrastinate_workers 登記一列。
    wait_until("worker 接上佇列", lambda: latest_worker_row() > before)


# --- 取樣 -------------------------------------------------------------------------------------


@dataclass
class Sample:
    samples: int
    containers: dict[str, dict[str, int | None]]


@contextmanager
def sampling(*cids: str) -> Iterator[list[Sample]]:
    """區塊執行期間每 50 ms 讀一次這些容器的 memory.current；離開區塊後結果放進回傳的串列。"""
    process = subprocess.Popen(
        [*COMPOSE, "run", "--rm", "-T", "sampler", "python", "-I", "-c", SAMPLER_PY,
         str(SAMPLE_INTERVAL_MS), *cids],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
    )  # fmt: skip
    assert process.stdin is not None
    assert process.stdout is not None
    line = process.stdout.readline()
    if line.strip() != "ready":
        process.kill()
        _, err = process.communicate()
        raise BenchError(f"取樣的容器沒有開始：{(line + err).strip()[-800:]}")
    result: list[Sample] = []
    try:
        yield result
    finally:
        process.stdin.close()  # 取樣的程式看到 stdin 關掉就印結果、結束
        process.stdin = None  # communicate 不要再碰已經關掉的 stdin
        out, err = process.communicate(timeout=60)
        if process.returncode != 0:
            raise BenchError(f"取樣的容器失敗：{err.strip()[-800:]}")
        record = json.loads(out.strip().splitlines()[-1])
        result.append(Sample(record["samples"], record["containers"]))


# --- api ---------------------------------------------------------------------------------------


def bench_session() -> str:
    out = compose("exec", "-T", "api", "radar", "bench", "session")
    for line in reversed(out.splitlines()):
        if '"session_token"' in line:
            return str(json.loads(line)["session_token"])
    raise BenchError("radar bench session 沒有回 session")


def _request(token: str, method: str, path: str, body: Any, headers: dict[str, str]) -> Any:
    request = urllib.request.Request(
        API_BASE + path,
        data=body,
        method=method,
        headers={"Cookie": f"{SESSION_COOKIE}={token}", "Origin": API_BASE, **headers},
    )
    try:
        with urllib.request.urlopen(request, timeout=900) as response:
            return json.loads(response.read())
    except urllib.error.HTTPError as exc:
        raise BenchError(f"{method} {path} 回 {exc.code}：{exc.read()[:300]!r}") from None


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
    with pdf.open("rb") as body:
        item = _request(
            token,
            "PUT",
            f"/api/v1/uploads/{batch['id']}/items",
            body,
            {
                "Content-Type": "application/pdf",
                "Content-Length": str(size),
                "X-Radar-Filename": urllib.parse.quote(pdf.name),
            },
        )
    return str(item["id"])


def wait_identify(item_id: str) -> dict[str, Any]:
    """等辨認工作做完（succeeded／failed），回項目的狀態與讀到的東西（只有有沒有，不印內容）。"""
    uuid_literal = str(item_id).replace("'", "")

    def job_status() -> str | None:
        rows = psql(
            "SELECT status FROM procrastinate_jobs WHERE task_name = 'identify_upload'"
            f" AND args->>'upload_item_id' = '{uuid_literal}' ORDER BY id DESC LIMIT 1"
        )
        return rows[0][0] if rows else None

    wait_until("辨認工作", lambda: job_status() in {"succeeded", "failed"}, JOB_TIMEOUT_SECONDS)
    row = psql(
        "SELECT status, coalesce(page_count::text, ''), doi IS NOT NULL, title IS NOT NULL,"
        f" tmp_deleted_at IS NOT NULL FROM upload_item WHERE id = '{uuid_literal}'"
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
    """worker 日誌裡這一份「讀不了」的原因（reason、detail）；讀成功回 None。"""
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


# --- 產生 PDF -------------------------------------------------------------------------------


@dataclass(frozen=True)
class PdfKind:
    name: str
    pages: int
    images_per_page: int
    total_image_bytes: int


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
    ]


def write_pdf(path: Path, kind: PdfKind) -> None:
    """寫一份合法的 PDF：第一頁有標題與測試用的 DOI（10.5555 是測試用的前綴），每頁放幾張隨機內容
    的圖（不壓縮，所以檔案大小約等於圖的總量）。一段一段寫，不整份放進記憶體。"""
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
            writer.object(
                offsets,
                page_object + 1,
                b"<< /Length %d >>\nstream\n" % len(content) + content + b"\nendstream",
            )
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


# --- 量測項目 -----------------------------------------------------------------------------------


def _mib(value: int | None) -> float | None:
    return None if value is None else round(value / MIB, 1)


def _container_result(sample: Sample, cid: str) -> dict[str, Any]:
    data = sample.containers[cid]
    return {
        "samples": sample.samples,
        "start_mib": _mib(data["start"]),
        "max_current_mib": _mib(data["max_current"]),
        "end_mib": _mib(data["end"]),
        "peak_since_restart_mib": _mib(data["peak"]),
        "limit_mib": _mib(data["limit"]),
        "max_current_bytes": data["max_current"],
        "peak_bytes": data["peak"],
    }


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
    return _container_result(result[0], cid)


def measure_api_receive(token: str, pdf: Path) -> dict[str, Any]:
    restart_api()
    cid = container_id("api")
    started = time.monotonic()
    with sampling(cid) as result:
        item_id = upload(token, pdf)
    seconds = round(time.monotonic() - started, 2)
    # 等 worker 讀完，下一項才不會疊在一起。
    outcome = wait_identify(item_id)
    return {**_container_result(result[0], cid), "upload_seconds": seconds, **outcome}


def measure_worker_read(token: str, pdf: Path) -> dict[str, Any]:
    restart_worker()
    cid = container_id("worker")
    since = _now_iso()
    started = time.monotonic()
    with sampling(cid) as result:
        item_id = upload(token, pdf)
        outcome = wait_identify(item_id)
    seconds = round(time.monotonic() - started, 2)
    failure = (
        read_failure(item_id, since)
        if outcome["job"] != "succeeded" or (outcome["item_status"] == "failed")
        else None
    )
    return {
        **_container_result(result[0], cid),
        "upload_and_read_seconds": seconds,
        **outcome,
        "failure": failure,
    }


def measure_two_enqueues() -> dict[str, Any]:
    restart_worker()
    cid = container_id("worker")
    before = int(psql("SELECT coalesce(max(id), 0) FROM procrastinate_jobs")[0][0])

    def sweep_done() -> bool:
        rows = psql(
            "SELECT status FROM procrastinate_jobs WHERE task_name = 'sweep'"
            f" AND id > {before} ORDER BY id DESC LIMIT 1"
        )
        return bool(rows) and rows[0][0] in {"succeeded", "failed"}

    with sampling(cid) as result:
        outputs: list[str] = []

        def enqueue() -> None:
            outputs.append(compose("exec", "-T", "worker", "radar", "enqueue", "sweep"))

        threads = [threading.Thread(target=enqueue) for _ in range(2)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        wait_until("sweep 做完", sweep_done, JOB_TIMEOUT_SECONDS)
    return {**_container_result(result[0], cid), "enqueue_calls": len(outputs)}


# --- 主程式 --------------------------------------------------------------------------------------


def preflight() -> None:
    if not COMPOSE_FILE.is_file():
        raise BenchError(f"找不到 {COMPOSE_FILE}")
    running = services()
    for service in ("db", "api", "worker"):
        if running.get(service, {}).get("State") != "running":
            raise BenchError(f"radar-bench 的 {service} 沒在跑；先執行 deploy/bench.sh up")
    # 三道保護：和 api、worker 啟動時同一套（radar bench check）。
    check = subprocess.run(
        [*COMPOSE, "exec", "-T", "api", "radar", "bench", "check"],
        capture_output=True,
        text=True,
        check=False,
    )
    if check.returncode != 0:
        raise BenchError(f"量測環境的三道保護沒過，不量：{check.stderr.strip()[-800:]}")


def summarize(results: dict[str, list[dict[str, Any]]]) -> str:
    lines = [
        "| 項目 | 每 50 ms 取樣的最大值（MiB，每次） | memory.peak（MiB，每次）"
        " | 上限 MiB | 還剩 MiB |",
        "|---|---|---|---|---|",
    ]
    for item, runs in results.items():
        service = "api" if item.startswith("api") else "worker"
        limit = LIMITS_MIB[service]
        maxes = [run["max_current_mib"] for run in runs]
        peaks = [run["peak_since_restart_mib"] for run in runs]
        worst = max(value for value in maxes if value is not None)
        lines.append(
            f"| {item} | {'、'.join(map(str, maxes))} | {'、'.join(map(str, peaks))}"
            f" | {limit} | {round(limit - worst, 1)} |"
        )
    return "\n".join(lines) + "\n"


def run(args: argparse.Namespace) -> int:
    preflight()
    token = bench_session()
    work_dir = Path(tempfile.mkdtemp(prefix="radar-bench-pdf-", dir=args.work_dir))
    results: dict[str, list[dict[str, Any]]] = {}
    try:
        pdfs: dict[str, Path] = {}
        for kind in pdf_kinds(args.scale):
            path = work_dir / f"{kind.name}.pdf"
            write_pdf(path, kind)
            pdfs[kind.name] = path
        print("PDF：" + "、".join(f"{n} {p.stat().st_size / MIB:.1f} MiB" for n, p in pdfs.items()))
        plan: Sequence[tuple[str, Any]] = (
            ("api-idle", lambda: measure_idle("api", args.idle_seconds)),
            ("api-receive-50mib", lambda: measure_api_receive(token, pdfs["large-50mib"])),
            ("worker-idle", lambda: measure_idle("worker", args.idle_seconds)),
            ("worker-read-50mib", lambda: measure_worker_read(token, pdfs["large-50mib"])),
            ("worker-two-enqueues", measure_two_enqueues),
            ("worker-read-images-many", lambda: measure_worker_read(token, pdfs["images-many"])),
            ("worker-read-images-huge", lambda: measure_worker_read(token, pdfs["images-huge"])),
        )
        for name, measure in plan:
            for attempt in range(1, args.runs + 1):
                print(f"量 {name}（第 {attempt}／{args.runs} 次）", flush=True)
                results.setdefault(name, []).append(measure())
    finally:
        shutil.rmtree(work_dir, ignore_errors=True)
    args.out.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    report = {
        "measured_at": stamp,
        "runs": args.runs,
        "scale": args.scale,
        "idle_seconds": args.idle_seconds,
        "sample_interval_ms": SAMPLE_INTERVAL_MS,
        "limits_mib": LIMITS_MIB,
        "results": results,
    }
    (args.out / f"bench-{stamp}.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    table = summarize(results)
    (args.out / f"bench-{stamp}.md").write_text(table, encoding="utf-8")
    print(table)
    return 0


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
