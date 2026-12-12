"""CI 一定跑齊三種瀏覽器引擎，而且失敗會讓整次變紅（ADR-0036「2026-12-12 更新」）。

`test_web_ci.py` 管 chromium 那個工作（`web`）的步驟與安裝；這裡管「三種引擎合起來有沒有少跑」。
寫法是只認得一種樣子（指令剛好是 `npm run e2e`、環境變數只有 `E2E_BROWSER`……），
不是列出不准的寫法：吞掉失敗的寫法列不完。
"""

import copy
import json
from collections import Counter
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
WORKFLOW_PATH = ROOT / ".github" / "workflows" / "ci.yml"
PACKAGE_JSON = ROOT / "web" / "package.json"
# ADR-0036：三種引擎各跑一次。
ENGINES = ("chromium", "firefox", "webkit")
E2E_COMMAND = "npm run e2e"
MATRIX_BROWSER = "${{ matrix.browser }}"

Workflow = dict[Any, Any]


def _workflow() -> Workflow:
    data: Workflow = yaml.safe_load(WORKFLOW_PATH.read_text(encoding="utf-8"))
    return data


def _is_e2e(step: dict[str, Any]) -> bool:
    run = str(step.get("run", ""))
    return "e2e" in run or "playwright test" in run


def _web_jobs(workflow: Workflow) -> dict[str, dict[str, Any]]:
    """前端的工作：名字是 web 開頭的，或有一步在跑 e2e 的。"""
    return {
        name: job
        for name, job in workflow["jobs"].items()
        if name.startswith("web") or any(_is_e2e(step) for step in job.get("steps", []))
    }


def _engines_of(job: dict[str, Any]) -> list[str]:
    """這個工作實際會用哪幾種引擎跑（matrix 展開）。"""
    wanted = job.get("env", {}).get("E2E_BROWSER")
    if wanted == MATRIX_BROWSER:
        return list(job.get("strategy", {}).get("matrix", {}).get("browser", []))
    return [str(wanted)]


def _problems(workflow: Workflow) -> list[str]:
    found: list[str] = []
    ran: Counter[str] = Counter()
    # 整份 workflow 的 env 會傳進每個工作：CI 設成空的話 Playwright 會照本機的樣子只跑 chromium。
    for key in ("CI", "E2E_BROWSER"):
        if key in workflow.get("env", {}):
            found.append(f"workflow: env {key}")
    if "shell" in workflow.get("defaults", {}).get("run", {}):
        found.append("workflow: shell")
    for name, job in _web_jobs(workflow).items():
        timeout = job.get("timeout-minutes")
        if type(timeout) is not int or timeout <= 0:
            found.append(f"{name}: timeout-minutes")
        # 工作或步驟跳過、失敗不算數。值是什麼都不准寫（字串、運算式也一樣）。
        # needs：前一個工作被跳過（例如只在 push 跑的 manifest），這個工作也會跟著跳過。
        found += [f"{name}: {key}" for key in ("if", "needs", "continue-on-error") if key in job]
        if "shell" in job.get("defaults", {}).get("run", {}):
            found.append(f"{name}: shell")
        # 只認 fail-fast 與 browser 一個維度：include、exclude 會多跑或少跑。
        strategy = job.get("strategy", {})
        if strategy and (
            not set(strategy) <= {"fail-fast", "matrix"} or set(strategy["matrix"]) != {"browser"}
        ):
            found.append(f"{name}: strategy")
        steps = job.get("steps", [])
        for step in steps:
            label = step.get("name", step.get("id"))
            found += [
                f"{name} / {label}: {key}" for key in ("if", "continue-on-error") if key in step
            ]
            # 中途改掉 E2E_BROWSER 或 CI。
            if "GITHUB_ENV" in str(step.get("run", "")):
                found.append(f"{name} / {label}: GITHUB_ENV")
        e2e = [step for step in steps if _is_e2e(step)]
        if len(e2e) != 1:
            found.append(f"{name}: {len(e2e)} e2e steps")
            continue
        if not set(e2e[0]) <= {"id", "name", "run"} or e2e[0]["run"].strip() != E2E_COMMAND:
            found.append(f"{name}: e2e step is not exactly `{E2E_COMMAND}`")
        if set(job.get("env", {})) != {"E2E_BROWSER"}:
            found.append(f"{name}: env")
        ran.update(_engines_of(job))
    if ran != Counter(ENGINES):
        found.append(f"engines: {sorted(ran.elements())}")
    return found


def test_every_engine_runs_e2e_once_and_a_failure_is_never_hidden() -> None:
    assert _problems(_workflow()) == []


def test_e2e_script_runs_playwright_and_nothing_else() -> None:
    # 指令在 package.json 裡面：`|| true`、`--project`、`--pass-with-no-tests` 加在那裡也會少跑。
    scripts = json.loads(PACKAGE_JSON.read_text(encoding="utf-8"))["scripts"]

    assert scripts["e2e"] == "playwright test"
    assert "pree2e" not in scripts
    assert "poste2e" not in scripts


def _set(*path: Any, value: Any) -> Callable[[Workflow], None]:
    def change(workflow: Workflow) -> None:
        target: Any = workflow
        for key in path[:-1]:
            target = target[key]
        target[path[-1]] = value

    return change


def _drop(*path: Any) -> Callable[[Workflow], None]:
    def change(workflow: Workflow) -> None:
        target: Any = workflow
        for key in path[:-1]:
            target = target[key]
        del target[path[-1]]

    return change


ENGINE_JOB = ("jobs", "web-engines")
BROWSERS = (*ENGINE_JOB, "strategy", "matrix", "browser")
LAST_STEP = (*ENGINE_JOB, "steps", -1)
CHROMIUM_LAST_STEP = ("jobs", "web", "steps", -1)
# 每一種改壞都要被抓到：檢查本身寫鬆了，這裡會先紅。
BREAKAGES: dict[str, Callable[[Workflow], None]] = {
    "firefox dropped from the matrix": _set(*BROWSERS, value=["webkit"]),
    "webkit dropped from the matrix": _set(*BROWSERS, value=["firefox"]),
    "engine name misspelled": _set(*BROWSERS, value=["firefox", "webkti"]),
    "engine listed twice": _set(*BROWSERS, value=["firefox", "firefox"]),
    "whole engines job deleted": _drop(*ENGINE_JOB),
    "chromium job runs another engine": _set("jobs", "web", "env", "E2E_BROWSER", value="firefox"),
    "chromium job has no engine": _drop("jobs", "web", "env", "E2E_BROWSER"),
    "engines job ignores the matrix": _set(*ENGINE_JOB, "env", "E2E_BROWSER", value="firefox"),
    "matrix exclude": _set(
        *ENGINE_JOB, "strategy", "matrix", "exclude", value=[{"browser": "webkit"}]
    ),
    "CI turned off for a job": _set(*ENGINE_JOB, "env", "CI", value=""),
    "CI turned off for the workflow": _set("env", "CI", value=""),
    "|| true": _set(*LAST_STEP, "run", value="npm run e2e || true"),
    "|| :": _set(*LAST_STEP, "run", value="npm run e2e || :"),
    "; exit 0": _set(*LAST_STEP, "run", value="npm run e2e; exit 0"),
    "set +e": _set(*LAST_STEP, "run", value="set +e\nnpm run e2e\necho done\n"),
    "|| true on chromium": _set(*CHROMIUM_LAST_STEP, "run", value="npm run e2e || true"),
    "only some tests": _set(*LAST_STEP, "run", value="npm run e2e -- --grep nothing"),
    "e2e step deleted": _drop(*LAST_STEP),
    "shell that swallows the exit code": _set(
        *LAST_STEP, "shell", value="bash -c 'bash {0} || true'"
    ),
    "continue-on-error on the step": _set(*LAST_STEP, "continue-on-error", value=True),
    "continue-on-error on the job": _set(*ENGINE_JOB, "continue-on-error", value=True),
    "continue-on-error as an expression": _set(
        "jobs", "web", "continue-on-error", value="${{ true }}"
    ),
    "if on the job": _set(*ENGINE_JOB, "if", value="github.event_name == 'push'"),
    "waits for a job that PRs skip": _set(*ENGINE_JOB, "needs", value="manifest"),
    "if on the step": _set(*LAST_STEP, "if", value="false"),
    "engine changed halfway": _set(
        *ENGINE_JOB, "steps", 2, "run", value='echo "E2E_BROWSER=chromium" >> "$GITHUB_ENV"'
    ),
    "no time limit on engines": _drop(*ENGINE_JOB, "timeout-minutes"),
    "no time limit on chromium": _drop("jobs", "web", "timeout-minutes"),
}


@pytest.mark.parametrize("breakage", BREAKAGES.values(), ids=BREAKAGES.keys())
def test_the_check_catches(breakage: Callable[[Workflow], None]) -> None:
    workflow = copy.deepcopy(_workflow())
    breakage(workflow)

    assert _problems(workflow) != []
