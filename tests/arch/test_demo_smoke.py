"""`deploy/demo-smoke.sh`（示範站的冒煙測試、Story 13.6）：真的 bash 跑真的腳本，只有 `curl` 是
假的，照一份「網站現在回什麼」作答。

正常的網站要過；每一種壞法各壞一樣，都要沒過，而且指得出是哪一項。排除清單讀的是 repo 真的設定檔。
"""

import hashlib
import json
import os
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "deploy" / "demo-smoke.sh"
PREVIEW = ROOT / "web" / "e2e" / "fixtures" / "demo-preview"
SITE = "https://demo.example"
SECURITY = json.loads(
    (ROOT / "radar" / "entrypoints" / "api" / "security_headers.json").read_text(encoding="utf-8")
)
SHELL = '<!doctype html><script src="/assets/index-a1.js"></script><div id="root"></div>'
HTML = {**SECURITY, "Content-Type": "text/html"}
JSON = {**SECURITY, "Content-Type": "application/json; charset=utf-8"}
COOKIE = "test-cookie-value"

# 照 FAKE_SITE 回答；把參數與標準輸入（`--config -`）記進 FAKE_LOG。
FAKE_CURL = f"""#!{sys.executable}
import json
import os
import sys

args, config = sys.argv[1:], sys.stdin.read()
with open(os.environ["FAKE_LOG"], "a", encoding="utf-8") as log:
    print(json.dumps([args, config]), file=log)
site = json.load(open(os.environ["FAKE_SITE"], encoding="utf-8"))
path = args[-1].removeprefix("{SITE}")
status, headers, body = site.get(path) or site["*data" if path.startswith("/data/") else "*"]
with open(args[args.index("--output") + 1], "w", encoding="utf-8") as out:
    out.write(body)
with open(args[args.index("--dump-header") + 1], "w", encoding="utf-8") as out:
    out.write(f"HTTP/2 {{status}}\\r\\n")
    out.writelines(f"{{name.lower()}}: {{value}}\\r\\n" for name, value in headers.items())
    out.write("\\r\\n")
print(status, end="")
"""

type Answer = tuple[int, dict[str, str], str]
type Site = dict[str, Answer]


def _healthy() -> Site:
    """部署好、發佈過的樣子。`*data`、`*` 是沒列到的 `/data/` 與其他路徑。"""
    missing = (404, {**JSON, "Cache-Control": "no-store"}, '{"error":"not_found"}\n')
    site: Site = {
        "/": (200, HTML, SHELL),
        "/assets/index-a1.js": (200, HTML, 'fetch("/data/" + path)'),
        "/preview/manifest.json": missing,
        "*data": missing,
        "*": (200, HTML, SHELL),
    }
    for file in PREVIEW.rglob("*.json"):
        path = file.relative_to(PREVIEW).as_posix()
        cache = "no-cache" if path == "manifest.json" else "private, max-age=31536000, immutable"
        body = file.read_text(encoding="utf-8")
        site[f"/data/{path}"] = (200, {**JSON, "Cache-Control": cache}, body)
    return site


def _run(
    tmp_path: Path, site: Site, *args: str, cookie: str | None = None
) -> tuple[subprocess.CompletedProcess[str], list[tuple[list[str], str]]]:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "curl").write_text(FAKE_CURL, encoding="utf-8")
    (bin_dir / "curl").chmod(0o755)
    (tmp_path / "site.json").write_text(json.dumps(site), encoding="utf-8")
    log = tmp_path / "log"
    log.touch()
    result = subprocess.run(
        ["bash", str(SCRIPT), *(args or (SITE,))],
        env={
            "PATH": f"{bin_dir}:{os.environ['PATH']}",
            "PYTHONUTF8": "1",
            "FAKE_SITE": str(tmp_path / "site.json"),
            "FAKE_LOG": str(log),
            **({} if cookie is None else {"RADAR_DEMO_SMOKE_COOKIE": cookie}),
        },
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    calls = [tuple(json.loads(line)) for line in log.read_text(encoding="utf-8").splitlines()]
    return result, calls


def test_a_healthy_site_passes(tmp_path: Path) -> None:
    result, calls = _run(tmp_path, _healthy(), f"{SITE}/")

    assert result.returncode == 0, result.stdout + result.stderr
    assert "[沒過]" not in result.stdout
    assert result.stdout.endswith("冒煙測試通過。\n")
    assert "論文 60 篇、有摘要 51 篇、本週新增 11 篇" in result.stdout
    assert "1 篇都只有書目，例如 /papers/" in result.stdout
    # 只發 GET，不跟著轉址走，不寫任何東西出去。
    for args, _ in calls:
        used = {"-X", "-L", "-d", "-T", "-F", "--request", "--location", "--data"} & set(args)
        assert not used, args


def test_the_cookie_only_goes_through_standard_input(tmp_path: Path) -> None:
    result, calls = _run(tmp_path, _healthy(), cookie=COOKIE)

    assert result.returncode == 0, result.stdout
    assert calls
    for args, config in calls:
        assert COOKIE not in " ".join(args)
        assert config == f'header = "Cookie: CF_Authorization={COOKIE}"\n'
    assert COOKIE not in result.stdout + result.stderr
    # 網址不印出來：這份輸出可能被貼到公開的地方。
    assert "demo.example" not in result.stdout + result.stderr


def _answer(path: str, **changes: Any) -> Callable[[Site], None]:
    """把某個路徑的回答換掉幾樣：`status`、`body`、`headers`（值是 None＝拿掉那個標頭）。"""

    def change(site: Site) -> None:
        status, headers, body = site[path]
        merged = {**headers, **changes.get("headers", {})}
        site[path] = (
            changes.get("status", status),
            {name: value for name, value in merged.items() if value is not None},
            changes.get("body", body),
        )

    return change


def _edit(path: str, edit: Callable[[dict[str, Any]], None]) -> Callable[[Site], None]:
    """改一個資料檔的內容，並照改完的重算 manifest 的大小與雜湊（只有內容那一項該紅）。"""

    def change(site: Site) -> None:
        status, headers, body = site[f"/data/{path}"]
        content = json.loads(body)
        edit(content)
        text = json.dumps(content)
        site[f"/data/{path}"] = (status, headers, text)
        if path == "manifest.json":
            return
        manifest = json.loads(site["/data/manifest.json"][2])
        for item in manifest["files"]:
            if item["path"] == path:
                item["size"] = len(text.encode())
                item["sha256"] = hashlib.sha256(text.encode()).hexdigest()
        site["/data/manifest.json"] = (*site["/data/manifest.json"][:2], json.dumps(manifest))

    return change


def _excluded_position(content: dict[str, Any]) -> int:
    position: int = content["journal"].index("tem")
    return position


def _give_excluded_paper_full_content(content: dict[str, Any]) -> None:
    index = json.loads((PREVIEW / "2-1" / "papers-index.json").read_text(encoding="utf-8"))
    paper = content["papers"][_excluded_position(index)]
    assert paper["full"] is None
    paper["full"] = next(item["full"] for item in content["papers"] if item["full"])


def _mark_excluded_paper_full(content: dict[str, Any]) -> None:
    content["has_full_content"][_excluded_position(content)] = True


def _drop_excluded_journal(content: dict[str, Any]) -> None:
    content["journal"][_excluded_position(content)] = "misq"


LEAK = "有不該公開的完整內容"
FAULTS: dict[str, tuple[Callable[[Site], None], str]] = {
    "home is down": (_answer("/", status=503, body=""), "/ → 503"),
    "home has no csp": (
        _answer("/", headers={"Content-Security-Policy": None}),
        "首頁：Content-Security-Policy 不對或沒有",
    ),
    "built for the preview path": (
        _answer("/assets/index-a1.js", body='fetch("/preview/" + path)'),
        "首頁的程式讀 /preview/",
    ),
    "never published": (
        _answer("/data/manifest.json", status=404, body='{"error":"not_found"}'),
        "/data/manifest.json → 404",
    ),
    "manifest is cached": (
        _answer("/data/manifest.json", headers={"Cache-Control": "max-age=31536000"}),
        "manifest 沒有標成每次重新確認",
    ),
    "a reading is not a number": (
        _edit("manifest.json", lambda content: content["summary"].update(paper_count="60")),
        "manifest 的內容不對",
    ),
    "a path leaves the folder": (
        _edit("manifest.json", lambda content: content["files"][0].update(path="../x.json")),
        "manifest 的內容不對",
    ),
    "a file is missing": (
        lambda site: site.update({"/data/2-1/cube.json": site["*data"]}),
        "2-1/cube.json → 404",
    ),
    "a file was changed": (_answer("/data/2-1/home.json", body="{}"), "2-1/home.json → 200"),
    "a file is not kept": (
        _answer("/data/2-1/home.json", headers={"Cache-Control": "no-cache"}),
        "2-1/home.json 沒有標成長期快取",
    ),
    "a paper cannot be opened directly": (_answer("*", status=404), " → 404，或內容不是頁面殼"),
    "missing data falls back to the shell": (
        lambda site: site.update({"*data": site["*"]}),
        "/data/not-a-file.json → 200",
    ),
    "preview falls back to the shell": (
        lambda site: site.update({"/preview/manifest.json": site["*"]}),
        "/preview/manifest.json → 200",
    ),
    "404 is cached": (
        _answer("*data", headers={"Cache-Control": "max-age=60"}),
        "/data/not-a-file.json → 404，要是",
    ),
    "404 has no csp": (
        _answer("/preview/manifest.json", headers={"Content-Security-Policy": None}),
        "404：Content-Security-Policy 不對或沒有",
    ),
    "an excluded paper has full content": (
        _edit("2-1/papers/000.json", _give_excluded_paper_full_content),
        LEAK,
    ),
    "an excluded paper is marked full": (
        _edit("2-1/papers-index.json", _mark_excluded_paper_full),
        LEAK,
    ),
    "no excluded paper to look at": (
        _edit("2-1/papers-index.json", _drop_excluded_journal),
        "這一版沒有這些期刊的論文",
    ),
}


@pytest.mark.parametrize("name", FAULTS)
def test_each_fault_fails_and_is_named(name: str, tmp_path: Path) -> None:
    break_it, reason = FAULTS[name]
    site = _healthy()
    break_it(site)

    result, _ = _run(tmp_path, site)

    assert result.returncode == 1, result.stdout
    failed = [line for line in result.stdout.splitlines() if line.startswith("  [沒過]")]
    assert any(reason in line for line in failed), result.stdout
    assert "冒煙測試通過" not in result.stdout


def test_a_login_page_stops_it_right_away(tmp_path: Path) -> None:
    site = _healthy()
    site["/"] = (302, {"Location": "https://team.cloudflareaccess.com/cdn-cgi/access/login"}, "")

    result, calls = _run(tmp_path, site)

    assert result.returncode == 1
    assert "沒有給 cookie，或 cookie 過期了" in result.stdout
    assert len(calls) == 1


@pytest.mark.parametrize(
    "args",
    [
        (),
        (SITE, SITE),
        ("http://demo.example",),
        ("https://demo.example/papers",),
        ("https://demo.example?x=1",),
        ("https://user@demo.example",),
        ("demo.example",),
    ],
)
def test_a_wrong_address_is_refused_before_any_request(
    args: tuple[str, ...], tmp_path: Path
) -> None:
    result, calls = _run(tmp_path, _healthy(), *(args or ("",)))

    assert (result.returncode, calls) == (2, [])


def test_a_malformed_cookie_is_refused_without_printing_it(tmp_path: Path) -> None:
    result, calls = _run(tmp_path, _healthy(), cookie=f'{COOKIE}"\nurl = "x')

    assert (result.returncode, calls) == (2, [])
    assert COOKIE not in result.stdout + result.stderr
