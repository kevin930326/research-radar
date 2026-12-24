"""`deploy/demo-smoke.sh`（示範站的冒煙測試、Story 13.6）：真的 bash 跑真的腳本，只有 `curl` 是
假的，照一份「網站現在回什麼」作答。

正常的網站要過；每一種壞法各壞一樣，都要沒過，而且指得出是哪一項。排除清單讀的是 repo 真的設定檔。
"""

import base64
import hashlib
import json
import os
import shutil
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = Path("deploy") / "demo-smoke.sh"
SECURITY_FILE = Path("radar") / "entrypoints" / "api" / "security_headers.json"
PREVIEW = ROOT / "web" / "e2e" / "fixtures" / "demo-preview"
SITE = "https://demo.example"
SECURITY = json.loads((ROOT / SECURITY_FILE).read_text(encoding="utf-8"))
SCRIPT_PATH = "/assets/index-a1.js"
SHELL = f'<!doctype html><script src="{SCRIPT_PATH}"></script><div id="root"></div>'
HTML = {
    **SECURITY,
    "Content-Type": "text/html",
    "Cache-Control": "public, max-age=0, must-revalidate",
}
JSON = {**SECURITY, "Content-Type": "application/json; charset=utf-8"}
IMMUTABLE = "private, max-age=31536000, immutable"


def _cookie(issuer: str) -> str:
    """登入憑證的樣子（JWT）：中間那一段寫著是哪個登入頁發的。"""
    payload = base64.urlsafe_b64encode(json.dumps({"iss": issuer}).encode()).decode().rstrip("=")
    return f"test-header.{payload}.test-signature"


TEAM = "https://team.cloudflareaccess.com"
COOKIE = _cookie(TEAM)

# 照 FAKE_SITE 回答；把參數與標準輸入（`--config -`）記進 FAKE_LOG。
# `*login`：有這一項的網站要登入，沒帶 cookie 的請求都拿到它。`*early`：正式的回應之前先送的標頭
# （HTTP 103）。狀態碼 0：連不上。
FAKE_CURL = f"""#!{sys.executable}
import json
import os
import sys

args, config = sys.argv[1:], sys.stdin.read()
with open(os.environ["FAKE_LOG"], "a", encoding="utf-8") as log:
    print(json.dumps([args, config]), file=log)
site = json.load(open(os.environ["FAKE_SITE"], encoding="utf-8"))
path = args[-1].removeprefix("{SITE}")
answer = site.get(path) or site["*data" if path.startswith("/data/") else "*"]
if "*login" in site and "Cookie" not in config:
    answer = site["*login"]
status, headers, body = answer
if status == 0:
    sys.exit(6)
early = headers.pop("*early", None)
with open(args[args.index("--output") + 1], "w", encoding="utf-8") as out:
    out.write(body)
with open(args[args.index("--dump-header") + 1], "w", encoding="utf-8") as out:
    for code, sent in [(103, early), (status, headers)]:
        if sent is not None:
            out.write(f"HTTP/2 {{code}}\\r\\n")
            # 名稱結尾有冒號的：冒號後面不加空格，和前面同名的一起送。
            for name, value in sent.items():
                between = "" if name.endswith(":") else ": "
                out.write(f"{{name.lower()}}{{between}}{{value}}\\r\\n")
            out.write("\\r\\n")
print(status, end="")
"""

type Answer = tuple[int, dict[str, Any], str]
type Site = dict[str, Answer]
type Change = Callable[[Site], None]

LOGIN: Answer = (
    302,
    {"Location": f"{TEAM}/cdn-cgi/access/login/demo.example?kid=x"},
    "",
)


def _healthy() -> Site:
    """部署好、發佈過的樣子。`*data`、`*` 是沒列到的 `/data/` 與其他路徑。"""
    missing = (404, {**JSON, "Cache-Control": "no-store"}, '{"error":"not_found"}\n')
    site: Site = {
        "/": (200, HTML, SHELL),
        SCRIPT_PATH: (200, {**HTML, "Content-Type": "text/javascript"}, 'fetch("/data/" + path)'),
        "/preview/manifest.json": missing,
        "*data": missing,
        "*": (200, HTML, SHELL),
    }
    for file in PREVIEW.rglob("*.json"):
        path = file.relative_to(PREVIEW).as_posix()
        cache = "no-cache" if path == "manifest.json" else IMMUTABLE
        body = file.read_text(encoding="utf-8")
        site[f"/data/{path}"] = (200, {**JSON, "Cache-Control": cache}, body)
    return site


def _run(
    tmp_path: Path, site: Site, *args: str, cookie: str | None = None, root: Path = ROOT
) -> tuple[subprocess.CompletedProcess[str], list[tuple[list[str], str]]]:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "curl").write_text(FAKE_CURL, encoding="utf-8")
    (bin_dir / "curl").chmod(0o755)
    (tmp_path / "site.json").write_text(json.dumps(site), encoding="utf-8")
    log = tmp_path / "log"
    log.touch()
    result = subprocess.run(
        ["bash", str(root / SCRIPT), *(args or (SITE,))],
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


def _failed(result: subprocess.CompletedProcess[str]) -> list[str]:
    return [line for line in result.stdout.splitlines() if line.startswith("  [沒過]")]


def test_a_healthy_site_passes(tmp_path: Path) -> None:
    result, calls = _run(tmp_path, _healthy(), f"{SITE}/")

    assert result.returncode == 0, result.stdout + result.stderr
    assert _failed(result) == []
    assert result.stdout.endswith("冒煙測試通過。\n")
    assert "論文 60 篇、有摘要 51 篇、本週新增 11 篇" in result.stdout
    assert "1 篇都只有書目（tem 1 篇），例如 /papers/" in result.stdout
    # 只發 GET，不跟著轉址走，不寫任何東西出去。
    for args, _ in calls:
        used = {"-X", "-L", "-d", "-T", "-F", "--request", "--location", "--data"} & set(args)
        assert not used, args


def test_the_expected_cache_header_is_the_one_the_worker_sends() -> None:
    rules = (ROOT / "deploy" / "demo-worker" / "src" / "rules.js").read_text(encoding="utf-8")

    assert f'"{IMMUTABLE}"' in rules
    assert f'"{IMMUTABLE}"' in (ROOT / SCRIPT).read_text(encoding="utf-8")


# --- 登入憑證 ---------------------------------------------------------------------------------


def test_the_cookie_only_goes_through_standard_input(tmp_path: Path) -> None:
    result, calls = _run(tmp_path, {**_healthy(), "*login": LOGIN}, cookie=COOKIE)

    assert result.returncode == 0, result.stdout
    # 第一次不帶，看到登入頁之後才帶。
    assert calls[0][1] == ""
    assert len(calls) > 1
    assert COOKIE not in json.dumps([args for args, _ in calls])
    for _, config in calls[1:]:
        assert config == f'header = "Cookie: CF_Authorization={COOKIE}"\n'
    assert COOKIE not in result.stdout + result.stderr
    # 網址不印出來：這份輸出可能被貼到公開的地方。
    assert "demo.example" not in result.stdout + result.stderr


def _redirect(location: str) -> Answer:
    return (302, {"Location": location}, "")


@pytest.mark.parametrize(
    ("home", "reason"),
    [
        ((200, HTML, SHELL), "這個網址沒有要登入，憑證沒有送出去"),
        ((404, HTML, "nothing here"), "這個網址沒有要登入，憑證沒有送出去"),
        (_redirect("https://demo.example/login"), "這個網址沒有要登入，憑證沒有送出去"),
        (
            _redirect("https://team.cloudflareaccess.com.other.example/"),
            "這個網址沒有要登入，憑證沒有送出去",
        ),
        (
            _redirect("https://other.example/https://team.cloudflareaccess.com/"),
            "這個網址沒有要登入，憑證沒有送出去",
        ),
        (
            _redirect("http://team.cloudflareaccess.com/"),
            "這個網址沒有要登入，憑證沒有送出去",
        ),
        ((200, LOGIN[1], SHELL), "這個網址沒有要登入，憑證沒有送出去"),
        ((0, {}, ""), "連不上這個網址，憑證沒有送出去"),
    ],
    ids=[
        "open site",
        "not found",
        "own login page",
        "look-alike host",
        "access in the path",
        "login page without tls",
        "not a redirect",
        "no answer",
    ],
)
def test_the_cookie_is_never_sent_to_a_site_that_does_not_ask_for_login(
    home: Answer, reason: str, tmp_path: Path
) -> None:
    result, calls = _run(tmp_path, {**_healthy(), "/": home}, cookie=COOKIE)

    assert result.returncode == 1
    assert [reason in line for line in _failed(result)] == [True], result.stdout
    assert len(calls) == 1
    assert COOKIE not in json.dumps(calls)
    assert COOKIE not in result.stdout + result.stderr


@pytest.mark.parametrize(
    "cookie",
    [
        _cookie("https://other-team.cloudflareaccess.com"),
        _cookie("https://team.cloudflareaccess.co"),
        _cookie(""),
        "test-cookie-value",
        "test.cookie.value",
    ],
    ids=["another team", "only the start is the same", "no issuer", "not a token", "unreadable"],
)
def test_the_cookie_only_goes_to_the_site_it_was_issued_for(cookie: str, tmp_path: Path) -> None:
    # 填到別人的網站、對方剛好也用 Cloudflare Access 登入：看起來一樣是登入頁。
    result, calls = _run(tmp_path, {**_healthy(), "*login": LOGIN}, cookie=cookie)

    assert result.returncode == 1
    [failed] = _failed(result)
    assert "這張憑證不是這個網址的登入頁發的，憑證沒有送出去" in failed
    assert len(calls) == 1
    assert cookie not in json.dumps(calls)
    assert cookie not in result.stdout + result.stderr


@pytest.mark.parametrize("address", ["http://127.0.0.1:8787", "http://localhost"])
def test_the_cookie_is_never_sent_without_tls(address: str, tmp_path: Path) -> None:
    result, calls = _run(tmp_path, _healthy(), address, cookie=COOKIE)

    assert (result.returncode, calls) == (2, [])
    assert "憑證不能不加密送出去" in result.stderr


def test_an_expired_cookie_stops_it_right_away(tmp_path: Path) -> None:
    site = {**_healthy(), "*login": LOGIN, "/": LOGIN}

    result, calls = _run(tmp_path, site, cookie=COOKIE)

    assert result.returncode == 1
    assert "沒有給 cookie，或 cookie 過期了" in result.stdout
    assert len(calls) == 2


def test_a_login_page_stops_it_right_away(tmp_path: Path) -> None:
    result, calls = _run(tmp_path, {**_healthy(), "*login": LOGIN})

    assert result.returncode == 1
    assert "沒有給 cookie，或 cookie 過期了" in result.stdout
    assert len(calls) == 1


def test_a_malformed_cookie_is_refused_without_printing_it(tmp_path: Path) -> None:
    result, calls = _run(tmp_path, _healthy(), cookie=f'{COOKIE}"\nurl = "x')

    assert (result.returncode, calls) == (2, [])
    assert COOKIE not in result.stdout + result.stderr


# --- 每一種壞法 -------------------------------------------------------------------------------


def _answer(path: str, **changes: Any) -> Change:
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


def _set(path: str, answer_of: str) -> Change:
    """這個路徑改成回另一個路徑的回答。"""
    return lambda site: site.update({path: site[answer_of]})


def _edit(path: str, edit: Callable[[dict[str, Any]], None]) -> Change:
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


def _both(*changes: Change) -> Change:
    def change(site: Site) -> None:
        for one in changes:
            one(site)

    return change


def _mix_in_an_older_file(site: Site) -> None:
    """manifest 指到上一版的 `home.json`：檔在、雜湊也對，只是不是同一版。"""
    site["/data/1-1/home.json"] = site["/data/2-1/home.json"]
    _edit(
        "manifest.json",
        lambda content: next(
            item for item in content["files"] if item["path"] == "2-1/home.json"
        ).update(path="1-1/home.json"),
    )(site)


def _without(name: str) -> Change:
    """manifest 沒有列這個檔（檔本身還在）。"""

    def edit(content: dict[str, Any]) -> None:
        kept = [item for item in content["files"] if item["path"] != f"2-1/{name}"]
        assert len(kept) == len(content["files"]) - 1
        content["files"] = kept

    return _edit("manifest.json", edit)


INDEX = "2-1/papers-index.json"
SHARD = "2-1/papers/000.json"


def _positions(journal: str) -> list[int]:
    index = json.loads((PREVIEW / INDEX).read_text(encoding="utf-8"))
    return [at for at, key in enumerate(index["journal"]) if key == journal]


[EXCLUDED] = _positions("tem")
# 再找一篇沒有完整內容的，當成第二篇排除期刊的論文。
SECOND = next(
    at
    for at, paper in enumerate(json.loads((PREVIEW / SHARD).read_text(encoding="utf-8"))["papers"])
    if paper["full"] is None and at != EXCLUDED
)


def _in_shard(edit: Callable[[dict[str, Any]], None], at: int = EXCLUDED) -> Change:
    """改論文檔裡的一篇（預設是排除期刊的那一篇）。"""
    return _edit(SHARD, lambda content: edit(content["papers"][at]))


def _in_index(column: str, value: object, at: int = EXCLUDED) -> Change:
    return _edit(INDEX, lambda content: content[column].__setitem__(at, value))


def _move_to_tem(paper: dict[str, Any]) -> None:
    paper["biblio"]["biblio"].update(journal="tem", journal_issn_l="0018-9391")


def _move_to_misq(paper: dict[str, Any]) -> None:
    paper["biblio"]["biblio"].update(journal="misq", journal_issn_l="0276-7783")


def _give_full_content(content: dict[str, Any]) -> None:
    paper = content["papers"][EXCLUDED]
    assert paper["full"] is None
    paper["full"] = next(item["full"] for item in content["papers"] if item["full"])


def _add(value: object, *path: str) -> Change:
    """在排除期刊那一篇的書目裡放一個值。"""

    def edit(paper: dict[str, Any]) -> None:
        *parents, name = path
        for parent in parents:
            paper = paper[parent]
        paper[name] = value

    return _in_shard(edit)


SECOND_EXCLUDED_PAPER = _both(_in_shard(_move_to_tem, SECOND), _in_index("journal", "tem", SECOND))
ABSTRACT = "Text of the abstract."
LEAK = "有不該公開的完整內容"
EXTRA = "的書目多了不該有的東西"
MANIFEST = "manifest 的內容不對："
FIXED_FILES = ("taxonomy", "papers-index", "titles", "cube", "home", "galaxy")
MISSING_PATHS = {
    "/data/999999999-1/home.json": "/data/999999999-1/home.json",
    "/data/not-a-file.json": "*data",
    "/preview/manifest.json": "/preview/manifest.json",
}
FAULTS: dict[str, tuple[Change, str]] = {
    "home is down": (_answer("/", status=503, body=""), "/ → 503"),
    "home has no csp": (
        _answer("/", headers={"Content-Security-Policy": None}),
        "首頁：Content-Security-Policy 不對或沒有",
    ),
    "home has csp only in an early answer": (
        _answer("/", headers={"Content-Security-Policy": None, "*early": SECURITY}),
        "首頁：Content-Security-Policy 不對或沒有",
    ),
    "home is kept by the browser": (
        _answer("/", headers={"Cache-Control": "public, max-age=14400, must-revalidate"}),
        "首頁：瀏覽器會留著舊的頁面（Cache-Control：public, max-age=14400, must-revalidate）",
    ),
    "home says nothing about caching": (
        _answer("/", headers={"Cache-Control": None}),
        "首頁：瀏覽器會留著舊的頁面（Cache-Control：沒有）",
    ),
    "built for the preview path": (
        _answer(SCRIPT_PATH, body='fetch("/preview/" + path)'),
        "首頁的程式讀 /preview/",
    ),
    "the program is gone and falls back to the shell": (
        _both(
            _answer(
                "/", body=SHELL.replace("<div", '<script src="/assets/other-b2.js"></script><div')
            ),
            _set("/assets/other-b2.js", "*"),
        ),
        "/assets/other-b2.js 不是程式",
    ),
    "the program is almost javascript": (
        _answer(SCRIPT_PATH, headers={"Content-Type": "text/javascript-invalid"}),
        f"{SCRIPT_PATH} 不是程式",
    ),
    "the program cannot be read": (
        _answer(SCRIPT_PATH, status=503),
        "首頁載入的程式拿不到（503）",
    ),
    "home loads no program": (
        _answer("/", body='<div id="root"></div>'),
        "首頁沒有載入任何程式",
    ),
    "never published": (
        _answer("/data/manifest.json", status=404, body='{"error":"not_found"}'),
        "/data/manifest.json → 404",
    ),
    "manifest is cached": (
        _answer("/data/manifest.json", headers={"Cache-Control": "max-age=31536000"}),
        "manifest 沒有標成每次重新確認",
    ),
    "manifest is not json": (
        _answer("/data/manifest.json", body=SHELL),
        f"{MANIFEST}不是 JSON，或少了欄位",
    ),
    "a reading is not a number": (
        _edit("manifest.json", lambda content: content["summary"].update(paper_count="60")),
        f"{MANIFEST}三個讀數不是數字",
    ),
    "a path leaves the folder": (
        _edit("manifest.json", lambda content: content["files"][0].update(path="../x.json")),
        f"{MANIFEST}列的檔不是同一版的，或路徑不合規則",
    ),
    "a file of another version": (
        _mix_in_an_older_file,
        f"{MANIFEST}列的檔不是同一版的，或路徑不合規則",
    ),
    "a file is listed twice": (
        _edit("manifest.json", lambda content: content["files"].append(content["files"][0])),
        f"{MANIFEST}同一個檔列了兩次",
    ),
    **{
        f"the manifest leaves out {name}": (_without(f"{name}.json"), f"{MANIFEST}少了 {name}.json")
        for name in FIXED_FILES
    },
    "the manifest leaves out the papers": (
        _without("papers/000.json"),
        f"{MANIFEST}沒有任何一個論文檔",
    ),
    "a file is missing": (_set("/data/2-1/cube.json", "*data"), "2-1/cube.json → 404"),
    "a file was changed": (_answer("/data/2-1/home.json", body="{}"), "2-1/home.json → 200"),
    "a file is not kept": (
        _answer("/data/2-1/home.json", headers={"Cache-Control": "no-cache"}),
        "2-1/home.json 沒有照規定標成長期快取",
    ),
    "a file is kept by shared caches": (
        _answer(
            "/data/2-1/home.json", headers={"Cache-Control": IMMUTABLE.replace("private", "public")}
        ),
        "2-1/home.json 沒有照規定標成長期快取",
    ),
    "a file has a second cache rule": (
        _answer("/data/2-1/home.json", headers={"Cache-Control:": "no-store"}),
        "2-1/home.json 沒有照規定標成長期快取",
    ),
    "a file has no csp": (
        _answer("/data/2-1/home.json", headers={"Content-Security-Policy": None}),
        "2-1/home.json：Content-Security-Policy 不對或沒有",
    ),
    "a paper cannot be opened directly": (_answer("*", status=404), " → 404，或內容不是頁面殼"),
    "a paper page is kept by the browser": (
        _answer("*", headers={"Cache-Control": "max-age=14400"}),
        "論文頁：瀏覽器會留著舊的頁面（Cache-Control：max-age=14400）",
    ),
    "missing data falls back to the shell": (_set("*data", "*"), "/data/not-a-file.json → 200"),
    "preview falls back to the shell": (
        _set("/preview/manifest.json", "*"),
        "/preview/manifest.json → 200",
    ),
    "404 is cached": (
        _answer("*data", headers={"Cache-Control": "max-age=60"}),
        "/data/not-a-file.json → 404，要是",
    ),
    "404 is not json": (_answer("*data", body="not found"), "/data/not-a-file.json → 404，要是"),
    "404 is another json": (
        _answer("*data", body='{"error":"unavailable"}'),
        "/data/not-a-file.json → 404，要是",
    ),
    **{
        f"404 has no csp: {path}": (
            _both(
                _set("/data/999999999-1/home.json", "*data"),
                _answer(answer, headers={"Content-Security-Policy": None}),
            ),
            f"{path}：Content-Security-Policy 不對或沒有",
        )
        for path, answer in MISSING_PATHS.items()
    },
    "an excluded paper has full content": (_edit(SHARD, _give_full_content), LEAK),
    "an excluded paper is marked full": (_in_index("has_full_content", True), LEAK),
    "an excluded paper is marked full in its own file": (
        _add(True, "biblio", "has_full_content"),
        LEAK,
    ),
    "an excluded paper is marked eligible": (_add(True, "biblio", "demo_eligible"), LEAK),
    "an extra field next to the biblio": (
        _add(ABSTRACT, "biblio", "abstract"),
        f"{EXTRA}（biblio.abstract）",
    ),
    "an extra field inside the biblio": (
        _add(ABSTRACT, "biblio", "biblio", "abstract"),
        f"{EXTRA}（biblio.biblio.abstract）",
    ),
    "an extra field in the links": (
        _add(ABSTRACT, "biblio", "links", "abstract"),
        f"{EXTRA}（biblio.links.abstract）",
    ),
    "an extra field in the classification": (
        _add(ABSTRACT, "biblio", "classification", "value", "topic", "evidence"),
        f"{EXTRA}（biblio.classification.value.topic.evidence）",
    ),
    "text where the classification should be": (
        _add(ABSTRACT, "biblio", "classification"),
        f"{EXTRA}（biblio.classification）",
    ),
    "text inside a list of names": (
        _add([{"text": ABSTRACT}], "biblio", "biblio", "authors"),
        f"{EXTRA}（biblio.biblio.authors）",
    ),
    "one of two excluded papers is under another journal in the index": (
        _both(SECOND_EXCLUDED_PAPER, _in_index("journal", "misq", SECOND)),
        "是哪一本期刊，論文索引和論文檔寫的不一樣",
    ),
    "one of two excluded papers is under another journal in its own file": (
        _both(SECOND_EXCLUDED_PAPER, _in_shard(_move_to_misq, SECOND)),
        "是哪一本期刊，論文索引和論文檔寫的不一樣",
    ),
    "a paper is written twice": (
        _edit(SHARD, lambda content: content["papers"].append(content["papers"][EXCLUDED])),
        "論文索引和論文檔裡的論文不是同一批",
    ),
    "no excluded paper to look at": (
        _both(_in_index("journal", "misq"), _in_shard(_move_to_misq)),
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
    assert any(reason in line for line in _failed(result)), result.stdout
    assert "冒煙測試通過" not in result.stdout


HARMLESS: dict[str, tuple[Change, str]] = {
    # 前面先送的回應不算數，只看最後一個。
    "an early answer with other headers": (
        _answer("/", headers={"*early": {"Content-Security-Policy": "x", "Cache-Control": "x"}}),
        "首頁：安全標頭都對",
    ),
    "home is never stored": (
        _answer("/", headers={"Cache-Control": "no-cache"}),
        "首頁：每次打開都重新確認",
    ),
    "two excluded papers": (SECOND_EXCLUDED_PAPER, "2 篇都只有書目"),
}


@pytest.mark.parametrize("name", HARMLESS)
def test_a_harmless_difference_still_passes(name: str, tmp_path: Path) -> None:
    change, expected = HARMLESS[name]
    site = _healthy()
    change(site)

    result, _ = _run(tmp_path, site)

    assert result.returncode == 0, result.stdout
    assert expected in result.stdout


# --- 排除清單 ---------------------------------------------------------------------------------


def _repo_with(tmp_path: Path, publishers: str) -> Path:
    """只有腳本要讀的那幾個檔的 repo，排除清單換成 `publishers`。"""
    root = tmp_path / "repo"
    for path in (SCRIPT, SECURITY_FILE, Path("demo-openapi.json"), Path("config/journals.yaml")):
        (root / path).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(ROOT / path, root / path)
    (root / "config" / "demo_publishers.yaml").write_text(publishers, encoding="utf-8")
    return root


TEM = "  - issn_l: 0018-9391\n    name: x\n"
NO_PAPERS, NO_PAPERS_ISSN = "database", "0095-0033"  # 範例資料裡沒有這一本的論文
LIST = f"excluded:\n  - name: x\nexcluded_journals:\n{TEM}"


@pytest.mark.parametrize(
    ("publishers", "reason"),
    [
        (f"{LIST}  - issn_l: 1234-567X\n", "config/journals.yaml 裡找不到排除的期刊：1234567X"),
        (f"{LIST}  - name: y\n    issn: 1234-567X\n", "或有一筆讀不懂"),
        ("excluded:\n  - name: x\nexcluded_journals: []\n", "排除的期刊讀不到"),
    ],
    ids=["not a tracked journal", "unreadable entry", "empty"],
)
def test_every_excluded_journal_has_to_be_looked_at(
    publishers: str, reason: str, tmp_path: Path
) -> None:
    result, _ = _run(tmp_path, _healthy(), root=_repo_with(tmp_path, publishers))

    assert result.returncode == 1
    [failed] = _failed(result)
    assert reason in failed


def test_the_list_ends_at_the_next_setting(tmp_path: Path) -> None:
    # 清單後面的別的設定不是排除的期刊；中間的註解不算結束。
    listed = f"{LIST}# note\nwatched_journals:\n  - issn_l: 0276-7783\n"
    result, _ = _run(tmp_path, _healthy(), root=_repo_with(tmp_path, listed))

    assert result.returncode == 0, result.stdout
    assert "（tem 1 篇）" in result.stdout


def test_a_journal_without_papers_is_shown_as_zero(tmp_path: Path) -> None:
    # 清單有兩本、這一版只有一本有論文：不能看起來像兩本都看過了。
    listed = f"{LIST}  - issn_l: {NO_PAPERS_ISSN}\n"
    result, _ = _run(tmp_path, _healthy(), root=_repo_with(tmp_path, listed))

    assert result.returncode == 0, result.stdout
    assert f"（{NO_PAPERS} 0 篇、tem 1 篇）" in result.stdout


def test_a_comment_does_not_end_the_list(tmp_path: Path) -> None:
    listed = f"{LIST}# note\n  - issn_l: 1234-567X\n"
    result, _ = _run(tmp_path, _healthy(), root=_repo_with(tmp_path, listed))

    assert "找不到排除的期刊：1234567X" in result.stdout


# --- 網址 -------------------------------------------------------------------------------------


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
