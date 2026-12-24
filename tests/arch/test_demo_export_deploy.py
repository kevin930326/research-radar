"""每週發佈示範站的部署檔（ADR-0086）：匯出目錄在三個地方要是同一個、每週只跑一次，以及試用主機手冊裡
寫死的排程數量與時間要跟得上 `deploy/crontab`。
"""

import re
from datetime import timedelta
from pathlib import Path
from typing import Any

import yaml

from radar.domain.jobs import scheduled_jobs
from radar.domain.settings import heartbeat_url_field
from radar.domain.sweep import DEMO_EXPORT_RUNNING_STUCK

ROOT = Path(__file__).resolve().parents[2]
CRONTAB = ROOT / "deploy" / "crontab"
MANUAL = ROOT / "docs" / "deploy" / "trial-host.md"
COUNTS = {5: "五", 6: "六", 7: "七", 8: "八", 9: "九", 10: "十"}


def _trial_compose() -> dict[str, Any]:
    text = (ROOT / "deploy" / "compose.trial.yaml").read_text(encoding="utf-8")
    compose: dict[str, Any] = yaml.safe_load(text)
    return compose


def _cron_lines() -> list[tuple[str, str]]:
    """（時間的五欄, 排程名稱），照檔案順序。"""
    lines: list[tuple[str, str]] = []
    for line in CRONTAB.read_text(encoding="utf-8").splitlines():
        if line.strip() and not line.lstrip().startswith("#"):
            schedule = re.search(r" radar enqueue ([a-z-]+) ", line)
            assert schedule, line
            lines.append((" ".join(line.split()[:5]), schedule[1]))
    return lines


# --- 匯出目錄 --------------------------------------------------------------------------------


def test_the_export_directory_is_the_same_in_all_three_places() -> None:
    """compose 的掛載點＝環境變數＝映像裡先建好的目錄。

    不一致時本機與 CI 都不會壞，要到主機第一次匯出才會因為沒有權限而失敗：空的具名資料卷會沿用映像
    裡同一個目錄的擁有者；沒有那個目錄，掛載點就是 root 的，uid 10001 寫不進去。
    """
    compose = _trial_compose()
    worker = compose["services"]["worker"]
    directory = worker["environment"]["RADAR_DEMO_EXPORT_DIR"]
    [mount] = worker["volumes"]
    volume, _, target = mount.partition(":")

    assert target == directory  # 沒有 `:ro` 之類的結尾
    assert re.fullmatch(r"[a-z-]+", volume)  # 具名的資料卷，不是主機上的路徑
    assert volume in compose["volumes"]
    assert volume != "db-data"

    dockerfile = (ROOT / "Dockerfile").read_text(encoding="utf-8")
    final_stage = dockerfile[dockerfile.rindex("\nFROM ") :]
    made = f"\nRUN install -d -o radar -g radar {directory}\n"
    assert final_stage.count(made) == 1
    # 要在切換成 radar 之前：之後就沒有權限建了。
    assert final_stage.index(made) < final_stage.index("\nUSER radar\n")


def test_only_the_worker_gets_the_export_directory() -> None:
    services = _trial_compose()["services"]

    for name in sorted(set(services) - {"worker"}):
        service = services[name]
        assert "RADAR_DEMO_EXPORT_DIR" not in service.get("environment", {}), name
        assert all("demo-export" not in volume for volume in service.get("volumes", [])), name


# --- 排程 -------------------------------------------------------------------------------------


def test_the_demo_site_is_published_once_a_week_after_the_weekly_update() -> None:
    times = {schedule: when for when, schedule in _cron_lines()}

    minute, hour, day, month, weekday = times["demo-export"].split()
    # 主機是 UTC：週一 20 點多＝台北週二清晨，在每週更新（UTC 週日 19:00）的 25 小時之後。
    assert (hour, day, month, weekday) == ("20", "*", "*", "1")
    assert minute.isdigit()
    assert times["weekly-update"] == "0 19 * * 0"


# --- 手冊裡寫死的數字 -------------------------------------------------------------------------


def test_the_manual_counts_and_lists_every_schedule() -> None:
    # Kevin 照手冊對數字：少改一處他就會以為裝錯了。加排程時這裡會提醒一起改。
    manual = MANUAL.read_text(encoding="utf-8")
    lines = _cron_lines()
    count = COUNTS[len(lines)]

    assert f"- 預期看到：`{len(lines)}`（" in manual
    in_text = CRONTAB.read_text(encoding="utf-8").splitlines()
    assert f"印 `{sum('radar enqueue' in line for line in in_text)}`" in manual
    for phrase in (
        f"只有這{count}行，刪掉就回到沒有排程",
        f"去掉註解與空行後{count}行",
        f"{count}個心跳網址（`RADAR_HEARTBEAT_URL_…`）是**必填**",
        f"試用主機上{count}個心跳網址",
        f"在 Healthchecks.io 建{count}個檢查",
        f"{count}個網址放在主機的 `.env.radar`",
        f"把{count}個網址放進主機的 `.env.radar`",
        f"{count}個名稱都在、長度都不是 0",
    ):
        assert phrase in manual, phrase

    [listed] = re.findall(r"^預期看到(\S)行（順序照檔案）：(.+?)。看到", manual, re.S | re.M)
    assert listed[0] == count
    assert re.findall(r"`([^`]+)`（([a-z-]+)）", listed[1].replace("\n", "")) == lines


def test_the_manual_sets_up_every_heartbeat() -> None:
    manual = MANUAL.read_text(encoding="utf-8")
    names = {
        job.check: f"RADAR_{heartbeat_url_field(job.check).upper()}" for job in scheduled_jobs()
    }

    # 一個一個問網址的那條指令：漏一個名稱，那個網址就不會寫進 `.env.radar`。
    [asked] = re.findall(r"for name in ((?:RADAR_HEARTBEAT_URL_[A-Z_]+ ?)+);", manual)
    assert sorted(asked.split()) == sorted(names.values())
    for check, name in names.items():
        assert re.search(rf"^   \| `{check}` \| .+ \| `{name}` \|$", manual, re.M), check


def test_the_demo_heartbeat_waits_for_a_takeover() -> None:
    # 停在一半的那一筆，6 小時後的下一次 sweep（每 15 分鐘）才接手，做完才報到：寬限剛好 6 小時的
    # 話，接手其實會成功，信卻一定先寄出來。
    manual = MANUAL.read_text(encoding="utf-8")
    [grace] = re.findall(r"^   \| `demo-export` \| 7 天 \| (\d+) 小時 \|", manual, re.M)

    assert timedelta(hours=int(grace)) > DEMO_EXPORT_RUNNING_STUCK + timedelta(minutes=30)
    assert f"建 `demo-export` 檢查（週期 7 天、寬限 {grace} 小時）" in manual
    assert f"重新算7天又{grace}小時" in re.sub(r"\s", "", manual)


def test_the_manual_never_exports_in_a_second_process() -> None:
    # 在 worker 的容器裡另外開行程匯出，兩個行程加起來貼近記憶體上限：手冊要用排入的。
    manual = MANUAL.read_text(encoding="utf-8")

    assert "`docker compose exec worker radar enqueue demo-export`，預期看到" in manual
    for line in manual.splitlines():
        if "exec worker radar export-demo" in line:
            assert "不要用" in line or "--point-to" in line, line
