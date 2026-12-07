"""跑真的 `deploy/smoke.sh`（Story 3.19、ADR-0070）、只換掉外面的指令：測第 5 段查 sweep 的那一項。

- 暫存的部署目錄裡放一個指向 repo 裡 `deploy/smoke.sh` 的符號連結（不是抄一份），由真的 bash 執行；
  `DEPLOY_DIR` 因此是暫存目錄，`.env.radar` 放測試用的網址。
- 假的 `docker`：只有「在 worker 容器裡跑 python」那一種交給真的 Python（參數與標準輸入原樣接著，
  `DATABASE_URL` 換成呼叫端給的值），其他一律什麼都不做。
- 假的 `curl` 一律失敗（不上網；第 3 段因此沒過、第 4 段不做）；假的 `crontab` 一律失敗
  （不讀這台機器真的排程）。第 1～4 段一定沒過，所以只看第 5 段印的那幾行。
"""

import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SMOKE = ROOT / "deploy" / "smoke.sh"
SITE_ORIGIN = "https://radar.example.com"

FAKE_DOCKER = """#!/usr/bin/env bash
# docker compose --project-directory <目錄> exec -T worker python …：交給真的 Python。
if [[ "$1" == compose && "$4" == exec && "$5" == -T && "$6" == worker && "$7" == python ]]; then
  shift 7
  # FAKE_DROP_STDIN=1：模擬標準輸入沒有轉進容器。
  if [[ "${FAKE_DROP_STDIN:-}" == 1 ]]; then
    DATABASE_URL="${FAKE_DATABASE_URL}" exec "${FAKE_PYTHON}" "$@" < /dev/null
  fi
  DATABASE_URL="${FAKE_DATABASE_URL}" exec "${FAKE_PYTHON}" "$@"
fi
exit 0
"""
FAILING = "#!/usr/bin/env bash\nexit 7\n"


def run_smoke(
    tmp_path: Path, *, database_url: str, extra_env: dict[str, str] | None = None
) -> tuple[subprocess.CompletedProcess[str], list[str]]:
    """跑一次 smoke.sh；回傳整個結果，以及第 5 段（到第 6 段之前）印的每一行。"""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(parents=True)
    for name, body in (("docker", FAKE_DOCKER), ("curl", FAILING), ("crontab", FAILING)):
        (bin_dir / name).write_text(body, encoding="utf-8")
        (bin_dir / name).chmod(0o755)
    deploy = tmp_path / "deploy"
    deploy.mkdir()
    (deploy / "smoke.sh").symlink_to(SMOKE)
    (deploy / ".env.radar").write_text(f"RADAR_SITE_ORIGIN={SITE_ORIGIN}\n", encoding="utf-8")
    env = {
        "PATH": f"{bin_dir}:/usr/bin:/bin",
        "PYTHONUTF8": "1",
        "FAKE_PYTHON": sys.executable,
        "FAKE_DATABASE_URL": database_url,
        **(extra_env or {}),
    }
    result = subprocess.run(
        ["bash", str(deploy / "smoke.sh"), SITE_ORIGIN],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        env=env,
        timeout=60,
        check=False,
    )
    lines = result.stdout.splitlines()
    start = lines.index("== 5. 排程與 worker")
    end = next(i for i, line in enumerate(lines) if line.startswith("== 6."))
    return result, lines[start + 1 : end]


def sweep_line(section: list[str]) -> str:
    """第 5 段裡 sweep 那一項的結果（「[過] …」或「[沒過] …」）。"""
    [line] = [line for line in section if "最近一次 sweep" in line]
    return line
