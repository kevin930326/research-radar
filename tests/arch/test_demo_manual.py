"""公開示範站的手冊 `docs/deploy/demo.md`：Kevin 會一步一步照貼，順序或名稱錯了，資料會在他看過之前
就公開；緊急下架的順序錯了，不該公開的東西會留著或又跑出來。
"""

import ast
import os
import re
import shutil
import subprocess
import tomllib
from pathlib import Path

import pytest

from radar.config import env_name
from radar.domain.demo_site import DEMO_SITE_FIELDS
from tests.arch.test_demo_worker import domains_in
from tests.arch.test_keyword_table_reads import _string_literals

ROOT = Path(__file__).resolve().parents[2]
MANUAL = (ROOT / "docs" / "deploy" / "demo.md").read_text(encoding="utf-8")
EMERGENCY = MANUAL[MANUAL.index("\n## 緊急下架\n") : MANUAL.index("\n## 之後每次重新部署前端\n")]
REDEPLOY = MANUAL[MANUAL.index("\n## 之後每次重新部署前端\n") : MANUAL.index("\n## 其他要知道的\n")]


def _blocks() -> list[tuple[str, str, str]]:
    """（前面那一行說明, 語言, 內容）。"""
    found = re.findall(r"([^\n]+)\n\n? *```(\w*)\n(.*?)\n *```", MANUAL, re.S)
    assert len(found) * 2 == MANUAL.count("```")
    return found


def _step(number: int) -> str:
    steps: list[str] = re.findall(rf"^## 第 {number} 步：.*?(?=^## |^---$)", MANUAL, re.M | re.S)
    [text] = steps
    return text


def _emergency(number: int) -> str:
    [text] = re.findall(rf"^### {number}\. .*?(?=^### )", EMERGENCY, re.M | re.S)
    return str(text)


def _assert_in_order(text: str, *marks: str) -> None:
    """每一句都在，而且照這個順序出現。"""
    at = -1
    for mark in marks:
        found = text.find(mark, at + 1)
        assert found > at, f"找不到，或順序不對：{mark}"
        at = found


def test_nothing_is_public_before_kevin_has_looked() -> None:
    """放空的網站 → 鎖起來 → 打開開關 → 看過 → 綁網域 → 公開。"""
    assert "wrangler deploy" in _step(6)
    assert "**All traffic**" in _step(7)
    assert "加一行 `RADAR_DEMO_PUBLISH=true`" in _step(8)
    assert "登入之後看一遍" in _step(9)
    assert "Add Custom Domain" in _step(10)
    assert "**Previews only**" in _step(11)

    before_publish = "".join(_step(number) for number in range(1, 8))
    assert "RADAR_DEMO_PUBLISH=true" not in before_publish
    assert "Previews only" not in "".join(_step(number) for number in range(1, 11))
    assert "Custom Domain" not in "".join(_step(number) for number in range(1, 10))


def test_the_other_way_to_lock_is_told_that_binding_the_domain_publishes() -> None:
    # 找不到 Access 分頁的人，第 10 步一綁就公開：開頭、第 10 步、第 11 步都要說，不能互相矛盾。
    introduction = MANUAL[: MANUAL.index("\n## 開始之前\n")]
    assert "用了替代做法的話，第 10 步一做就公開了" in introduction
    assert "先記下你用的是替代做法" in _step(7)
    _assert_in_order(_step(10), "第 7 步用替代做法的人先看這裡", "**在哪裡做**", "還是登入頁")
    _assert_in_order(_step(11), "第 7 步用替代做法的", "\n檢查：\n", "demo-smoke.sh")


def test_only_versions_kevin_has_seen_are_in_the_bucket_when_it_opens() -> None:
    # 公開之後，bucket 裡每一版都讀得到，不只線上那一版。
    _assert_in_order(
        _step(9), "**有任何一項不對**", "那一版的檔還在 bucket 裡", "第 4 步刪掉有問題的"
    )
    _assert_in_order(_step(10), "先做第 11 步的「公開之前再看兩件事」", "Add Custom Domain")
    _assert_in_order(
        _step(11),
        "公開之前再看兩件事",
        "有沒有過了一個週二清晨",
        "是不是只有你看過、沒問題的版次",
        "**Previews only**",
    )


def test_the_emergency_order_locks_first_and_deletes_last() -> None:
    titles = re.findall(r"^### (\d)\. (.+?)(?:（|$)", EMERGENCY, re.M)

    assert titles == [
        ("1", "整站鎖起來"),
        ("2", "指回沒問題的一版"),
        ("3", "關掉開關"),
        ("4", "刪掉有問題的檔"),
        ("5", "確認真的不見了"),
        ("6", "修好之後"),
    ]


def test_the_fallback_closes_both_addresses_and_keeps_them_closed() -> None:
    _assert_in_order(
        _emergency(1),
        "**All traffic**",
        "任何一個網址還看得到網站：馬上用備援",
        "**兩個都要關**：移除 demo 子網域，再把 `workers.dev` 那一列停用",
        "**之後不要跑 `wrangler deploy`**",
    )


RUNNING_EXPORTS = "FROM demo_export WHERE status IN ('queued', 'running')"


def test_the_emergency_looks_before_every_step_that_cannot_be_taken_back() -> None:
    # 還在跑的匯出做完會蓋掉指回；線上是哪一版要在開關關掉之後看，看過才知道哪些可以刪。
    _assert_in_order(
        _emergency(2),
        RUNNING_EXPORTS,
        "才往下做",
        "停在一半：**不要指回**，直接做第 3 步",
        "用第 12 步的兩條指令指回它",
    )
    _assert_in_order(
        _emergency(3),
        "刪掉 `RADAR_DEMO_PUBLISH=true`",
        "`開關： None`",
        "`manifest.json` 那一列的 `…` →\n   Download",
        "`export_id`",
        "線上那一版",
    )
    before_delete = EMERGENCY[: EMERGENCY.index("### 4. ")]
    assert "→ Delete" not in before_delete
    _assert_in_order(
        _emergency(4),
        "→ Delete",
        "**線上那一版確定沒問題**：留著它和 `manifest.json`",
        "**線上那一版有問題，或不確定**",
        "**整個 `data/`** 刪掉",
    )


def test_both_ways_of_locking_can_be_followed_to_the_end() -> None:
    """「鎖的」網址還在、要登入；「關的」兩個網址都沒了，不能叫人去打開。"""
    assert "**「鎖的」**" in _emergency(1)
    assert "**「關的」**" in _emergency(1)
    _assert_in_order(
        _emergency(5),
        "**兩種都要做**：在 R2 控制台",
        "**「鎖的」才做**",
        "/papers/000.json`",
        '`{"error":"not_found"}`',
        "**「關的」**沒有網址可以開",
    )
    assert "/home.json" not in _emergency(5)  # 沒有摘要，看它不夠
    _assert_in_order(
        _emergency(6),
        "看到 `0` 才往下",
        "**「關的」才做**",
        "有問題的資料夾都不在",
        "應該看到 `開關： None`",
        "`workers.dev` 那一列啟用",
        "**馬上照第 7 步鎖好**",
        "從第 8 步開始重做",
        "本來就還沒綁的",
    )


def test_the_worker_is_tested_before_every_deploy() -> None:
    # Worker 自己的測試不在 CI：漏了這一步，改壞的 Worker 會直接上線。
    deploys = 0
    for section in re.split(r"^## ", MANUAL, flags=re.M):
        tested = False
        commands = "\n".join(re.findall(r"```bash\n(.*?)```", section, re.S))
        for step in re.findall(r"npm test|wrangler deploy", commands):
            if step == "wrangler deploy":
                deploys += 1
                assert tested, section.splitlines()[0]
            tested = step == "npm test"
        assert "npm test" not in commands or "`fail 0`" in section
    assert deploys == 2


def test_redeploying_says_what_it_changes() -> None:
    _assert_in_order(
        REDEPLOY,
        "**下架中不要部署**",
        "wrangler deploy",
        "demo 子網域還在",
        "同一頁的 `workers.dev`：部署一定會把它打開",
        "Access 分頁：",
    )


def test_wrangler_never_reports_usage() -> None:
    commands = [line for line in MANUAL.splitlines() if re.search(r"\.bin/wrangler \w+", line)]

    assert len(commands) == 3
    assert all("WRANGLER_SEND_METRICS=false ./node_modules" in line for line in commands)


def test_the_login_secret_does_not_stay_in_the_terminal() -> None:
    # 整條在括號裡跑：憑證只在那一次，跑完終端機裡就沒有了。
    lines = [line.strip() for line in MANUAL.splitlines() if "RADAR_DEMO_SMOKE_COOKIE" in line]

    # 從剪貼簿讀，跑完清掉。不用 `read`：終端機一行只收大約 1,000 個字，憑證貼進去可能會卡住。
    assert lines == [
        '( RADAR_DEMO_SMOKE_COOKIE="$(pbpaste)" '
        "./deploy/demo-smoke.sh '<預設網址>'; pbcopy < /dev/null )"
    ]
    # 指令要先貼好：後貼的話，剪貼簿裡是指令，不是憑證。
    _assert_in_order(
        _step(9), "先不要按 Enter", "RADAR_DEMO_SMOKE_COOKIE", "`CF_Authorization` 的值"
    )


BUILD_CHECKS = re.findall(r"^ *(if \[ -f web/dist-demo/index\.html \].*)$", MANUAL, re.M)


@pytest.mark.parametrize(
    ("files", "printed"),
    [
        ({}, "沒有建好"),
        ({"other.html": ""}, "沒有建好"),
        ({"index.html": "", "assets/a.js": 'fetch("/data/")'}, "沒有建錯"),
        ({"index.html": "", "assets/a.js": 'fetch("/preview/")'}, "建錯了"),
        ({"index.html": "", "../../bin/grep": "#!/bin/sh\nexit 2\n"}, "搜尋失敗"),
    ],
    ids=["no folder", "no page", "built for data", "built for preview", "search fails"],
)
@pytest.mark.parametrize("shell", ["bash", "zsh"])
def test_the_build_check_tells_the_outcomes_apart(
    files: dict[str, str], printed: str, shell: str, tmp_path: Path
) -> None:
    for name, content in files.items():
        path = tmp_path / "web" / "dist-demo" / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
        path.chmod(0o755)
    [command, again] = BUILD_CHECKS
    assert command == again

    result = subprocess.run(
        # Mac 的終端機是 zsh；CI 沒有，就兩次都用 bash。
        [shutil.which(shell) or "bash", "-c", command],
        cwd=tmp_path,
        env={"PATH": f"{tmp_path / 'bin'}:{os.environ['PATH']}"},
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.stdout.splitlines()[-1].startswith(printed)


def test_host_commands_cannot_be_run_on_the_laptop_by_mistake() -> None:
    # `bash` 區塊在編輯器裡有執行按鈕：主機的指令一律用 `text`，並寫明貼在哪裡。
    for note, language, command in _blocks():
        on_host = "/opt/research-radar" in command
        assert language == ("text" if on_host else "bash"), command
        assert not on_host or "**在主機的 SSH 視窗貼**：" in note, note
        assert on_host or "docker" not in command, command


def test_the_manual_uses_the_real_names() -> None:
    bucket = tomllib.loads(
        (ROOT / "deploy" / "demo-worker" / "wrangler.toml").read_text(encoding="utf-8")
    )["r2_buckets"][0]["bucket_name"]
    [asked] = re.findall(r"for name in ((?:RADAR_DEMO_[A-Z_]+ ?)+);", MANUAL)

    assert asked.split() == [env_name(field) for field in DEMO_SITE_FIELDS]
    assert f"名稱填 `{bucket}`" in MANUAL
    assert f"| `BUCKET` | `{bucket}` |" in MANUAL
    assert "VITE_DEMO_DATA_BASE=/data/ npm run build:demo" in MANUAL


EXPORT_LOG = "radar/services/demo_export.py"
PUBLISH_LOG = "radar/services/demo_publish.py"
COMMAND = "radar/entrypoints/cli/demo_export.py"
SMOKE = "deploy/demo-smoke.sh"


@pytest.mark.parametrize(
    ("message", "printed_by"),
    [
        # worker 的日誌
        ("示範站匯出比對了排除清單的論文的摘要與 AI 產出", EXPORT_LOG),
        ("這次示範站匯出沒有發現卡", EXPORT_LOG),
        ("示範站匯出完成", EXPORT_LOG),
        ("示範站匯出失敗", EXPORT_LOG),
        ("示範站已經傳到公開站", PUBLISH_LOG),
        ("示範站沒有傳完公開站", PUBLISH_LOG),
        ("讀不到示範站的儲存空間", "radar/services/demo_schedule.py"),
        ("缺少環境變數 ", "radar/domain/demo_site.py"),
        (" 格式不對", "radar/domain/demo_site.py"),
        # 指令印的
        ("已排入 ", "radar/entrypoints/cli/__init__.py"),
        ("示範站已經指到", COMMAND),
        ("下一次每週匯出會再發佈新的一版", COMMAND),
        ("公開站還沒確認換好", COMMAND),
        ("沒有換", COMMAND),
        # 冒煙腳本印的
        ("冒煙測試通過。", SMOKE),
        ("匯出編號", SMOKE),
        ("這個網址沒有要登入，憑證沒有送出去", SMOKE),
        ("被轉去 Cloudflare Access 的登入頁", SMOKE),
        ("瀏覽器會留著舊的頁面", SMOKE),
    ],
)
def test_every_message_to_look_for_is_really_printed(message: str, printed_by: str) -> None:
    source = (ROOT / printed_by).read_text(encoding="utf-8")
    # Python 只看字串，註解與說明文字裡有同一句不算；腳本不看註解。
    texts = (
        _string_literals(ast.parse(source))
        if printed_by.endswith(".py")
        else [line for line in source.splitlines() if not line.startswith("#")]
    )

    assert message in MANUAL
    assert any(message in text for text in texts)


def test_the_manual_never_exports_in_a_second_process() -> None:
    # 另外開行程匯出會貼近 worker 的記憶體上限；只有指回舊版非用指令不可。
    for line in MANUAL.splitlines():
        if "radar export-demo" in line:
            assert "--point-to" in line or "不要改用" in line, line


def test_the_manual_names_no_real_address() -> None:
    addresses = re.findall(r"https?://[^\s`'）)]+", MANUAL)

    assert addresses == ["https://<帳號編號>.r2.cloudflarestorage.com"]
    assert domains_in(MANUAL) == {
        "r2.cloudflarestorage.com",
        "workers.dev",
        "Healthchecks.io",
        "gmail.com",
        "s.id",  # SQL 的欄位
    }
    assert not re.search(r"[\w.-]+@[\w-]+\.\w+|\b[0-9a-f]{32}\b", MANUAL)
