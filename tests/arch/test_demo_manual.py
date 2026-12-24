"""公開示範站的手冊 `docs/deploy/demo.md`：Kevin 會一步一步照貼，順序或名稱錯了，資料會在他看過之前
就公開。
"""

import re
import tomllib
from pathlib import Path

import pytest

from radar.config import env_name
from radar.domain.demo_site import DEMO_SITE_FIELDS

ROOT = Path(__file__).resolve().parents[2]
MANUAL = (ROOT / "docs" / "deploy" / "demo.md").read_text(encoding="utf-8")
RADAR = "\n".join(path.read_text(encoding="utf-8") for path in (ROOT / "radar").rglob("*.py"))


def _blocks() -> list[tuple[str, str, str]]:
    """（前面那一行說明, 語言, 內容）。"""
    found = re.findall(r"([^\n]+)\n\n? *```(\w*)\n(.*?)\n *```", MANUAL, re.S)
    assert len(found) * 2 == MANUAL.count("```")
    return found


def _step(number: int) -> str:
    steps: list[str] = re.findall(rf"^## 第 {number} 步：.*?(?=^## |^---$)", MANUAL, re.M | re.S)
    [text] = steps
    return text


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


def test_the_emergency_order_locks_first_and_deletes_last() -> None:
    emergency = MANUAL[
        MANUAL.index("\n## 緊急下架\n") : MANUAL.index("\n## 之後每次重新部署前端\n")
    ]
    titles = re.findall(r"^### (\d)\. (.+?)(?:（|$)", emergency, re.M)

    assert titles == [
        ("1", "整站鎖起來"),
        ("2", "指回沒問題的一版"),
        ("3", "關掉開關"),
        ("4", "刪掉有問題的檔"),
        ("5", "確認真的不見了"),
        ("6", "修好之後"),
    ]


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


@pytest.mark.parametrize(
    "message",
    [
        "示範站匯出比對了排除清單的論文的摘要與 AI 產出",
        "這次示範站匯出沒有發現卡",
        "示範站匯出完成",
        "示範站匯出失敗",
        "示範站已經傳到公開站",
        "示範站沒有傳完公開站",
        "讀不到示範站的儲存空間",
        "示範站已經指到",
        "下一次每週匯出會再發佈新的一版",
        "公開站還沒確認換好",
    ],
)
def test_every_message_to_look_for_is_really_printed(message: str) -> None:
    assert message in MANUAL
    assert message in RADAR


def test_the_manual_never_exports_in_a_second_process() -> None:
    # 另外開行程匯出會貼近 worker 的記憶體上限；只有指回舊版非用指令不可。
    for line in MANUAL.splitlines():
        if "radar export-demo" in line:
            assert "--point-to" in line or "不要改用" in line, line


def test_the_manual_names_no_real_address() -> None:
    addresses = re.findall(r"https?://[^\s`'）)]+", MANUAL)

    assert addresses == ["https://<帳號編號>.r2.cloudflarestorage.com"]
    assert not re.search(r"[\w.-]+@[\w-]+\.\w+|\b[0-9a-f]{32}\b", MANUAL)
