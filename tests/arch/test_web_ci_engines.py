"""CI 一定跑齊三種瀏覽器引擎，而且失敗會讓整次變紅（ADR-0036「2026-12-12 更新」）。

`test_web_ci.py` 管 chromium 那個工作（`web`）的步驟與安裝；這裡管「三種引擎合起來有沒有少跑」。
跑 e2e 的那一步、工作的環境變數、matrix、整份的環境變數只認得一種寫法；其他步驟只擋列出來的幾種。
不檢查 `web/playwright.config.ts` 裡面怎麼照 `E2E_BROWSER` 挑引擎。
"""

import copy
import json
import re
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
E2E_RUN = re.compile(r"npm run e2e|playwright test")
MATRIX_BROWSER = "${{ matrix.browser }}"
# 會傳到後面步驟的兩個檔：`$GITHUB_ENV`、`${{ github.env }}` 與 PATH 的那一個。
PASSED_ON = re.compile(r"github[._](env|path)", re.IGNORECASE)

Workflow = dict[Any, Any]
Step = dict[str, Any]


def _workflow() -> Workflow:
    data: Workflow = yaml.safe_load(WORKFLOW_PATH.read_text(encoding="utf-8"))
    return data


def _is_e2e(step: Step) -> bool:
    return E2E_RUN.search(str(step.get("run", ""))) is not None


def _e2e_step(workflow: Workflow, job: str) -> Step:
    found: list[Step] = [step for step in workflow["jobs"][job]["steps"] if _is_e2e(step)]
    assert len(found) == 1
    return found[0]


def _runs_engines(job: dict[str, Any]) -> list[str]:
    """這個工作會用哪幾種引擎跑（matrix 展開）。"""
    wanted = job.get("env", {}).get("E2E_BROWSER")
    if wanted == MATRIX_BROWSER:
        return list(job.get("strategy", {}).get("matrix", {}).get("browser", []))
    return [str(wanted)]


def _swallows(item: dict[str, Any]) -> bool:
    return item.get("continue-on-error", False) is not False


def _job_problems(job: dict[str, Any]) -> list[str]:
    """跑 e2e 的工作：會不會被跳過、失敗會不會不算數、跑的是不是這次的程式。"""
    found: list[str] = []
    # needs：前一個工作被跳過（例如只在 push 跑的 manifest），這個工作也會跟著跳過。
    found += [key for key in ("if", "needs") if key in job]
    if _swallows(job):
        found.append("continue-on-error")
    if "shell" in job.get("defaults", {}).get("run", {}):
        found.append("shell")
    if set(job.get("env", {})) != {"E2E_BROWSER"}:
        found.append("env")
    # matrix 只認 browser 一個維度（include、exclude 會多跑或少跑），而且 E2E_BROWSER 要看它；
    # fail-fast 一定是 false：一種引擎失敗時另一種仍跑完（ADR-0036）。
    strategy = job.get("strategy")
    if strategy is not None and (
        set(strategy) != {"fail-fast", "matrix"}
        or strategy["fail-fast"] is not False
        or set(strategy["matrix"]) != {"browser"}
        or job["env"].get("E2E_BROWSER") != MATRIX_BROWSER
    ):
        found.append("strategy")
    for step in job["steps"]:
        if "if" in step:
            found.append("step if")
        if _swallows(step):
            found.append("step continue-on-error")
        # 中途改掉 E2E_BROWSER、CI，或換掉 npm。
        if PASSED_ON.search(str(step.get("run", ""))):
            found.append("step passes variables on")
        # 取出別的版本來測。
        if "ref" in step.get("with", {}):
            found.append("checkout ref")
    e2e = [step for step in job["steps"] if _is_e2e(step)]
    if (
        len(e2e) != 1
        or not set(e2e[0]) <= {"id", "name", "run", "continue-on-error"}
        or e2e[0]["run"].strip() != E2E_COMMAND
    ):
        found.append("e2e command")
    return found


def _problems(workflow: Workflow) -> list[str]:
    found: list[str] = []
    # 整份的 env 會傳進每個工作：CI 設成空的，Playwright 會照本機的樣子只跑 chromium；
    # npm_config_script_shell 會讓 `npm run …` 什麼都沒跑就成功。
    if set(workflow.get("env", {})) != {"IMAGE"}:
        found.append("workflow: env")
    if "shell" in workflow.get("defaults", {}).get("run", {}):
        found.append("workflow: shell")
    ran: Counter[str] = Counter()
    for name, job in workflow["jobs"].items():
        timeout = job.get("timeout-minutes")
        if type(timeout) is not int or timeout <= 0:
            found.append(f"{name}: timeout-minutes")
        if any(_is_e2e(step) for step in job.get("steps", [])):
            found += [f"{name}: {problem}" for problem in _job_problems(job)]
            ran.update(_runs_engines(job))
    if ran != Counter(ENGINES):
        found.append("engines")
    return found


def test_every_engine_runs_e2e_once_and_a_failure_is_never_hidden() -> None:
    assert _problems(_workflow()) == []


def test_e2e_script_runs_playwright_and_nothing_else() -> None:
    # 指令在 package.json 裡面：`|| true`、`--project`、`--pass-with-no-tests` 加在那裡也會少跑。
    scripts = json.loads(PACKAGE_JSON.read_text(encoding="utf-8"))["scripts"]

    assert scripts["e2e"] == "playwright test"
    assert "pree2e" not in scripts
    assert "poste2e" not in scripts


Change = Callable[[Workflow], None]


def _set(*path: Any, value: Any) -> Change:
    def change(workflow: Workflow) -> None:
        target: Any = workflow
        for key in path[:-1]:
            target = target[key]
        target[path[-1]] = value

    return change


def _drop(*path: Any) -> Change:
    def change(workflow: Workflow) -> None:
        target: Any = workflow
        for key in path[:-1]:
            target = target[key]
        del target[path[-1]]

    return change


def _e2e(job: str, key: str, value: Any) -> Change:
    def change(workflow: Workflow) -> None:
        _e2e_step(workflow, job)[key] = value

    return change


def _delete_e2e(workflow: Workflow) -> None:
    workflow["jobs"]["web-engines"]["steps"].remove(_e2e_step(workflow, "web-engines"))


JOB = ("jobs", "web-engines")
BROWSERS = (*JOB, "strategy", "matrix", "browser")
FIRST_STEP = (*JOB, "steps", 0)
# 每一種改壞要因為它自己的那個原因被抓到：檢查寫鬆了，這裡會先紅。
BREAKAGES: dict[str, tuple[str, Change]] = {
    "firefox dropped from the matrix": ("engines", _set(*BROWSERS, value=["webkit"])),
    "webkit dropped from the matrix": ("engines", _set(*BROWSERS, value=["firefox"])),
    "engine name misspelled": ("engines", _set(*BROWSERS, value=["firefox", "webkti"])),
    "engine listed twice": ("engines", _set(*BROWSERS, value=["firefox", "webkit", "webkit"])),
    "whole engines job deleted": ("engines", _drop(*JOB)),
    "e2e step deleted": ("engines", _delete_e2e),
    "chromium job runs another engine": (
        "engines",
        _set("jobs", "web", "env", "E2E_BROWSER", value="firefox"),
    ),
    "chromium job has no engine": ("web: env", _drop("jobs", "web", "env", "E2E_BROWSER")),
    "engines job ignores the matrix": (
        "web-engines: strategy",
        _set(*JOB, "env", "E2E_BROWSER", value="firefox"),
    ),
    "chromium job gets a matrix it ignores": (
        "web: strategy",
        _set(
            "jobs",
            "web",
            "strategy",
            value={"fail-fast": False, "matrix": {"browser": ["chromium", "firefox"]}},
        ),
    ),
    "matrix exclude": (
        "web-engines: strategy",
        _set(*JOB, "strategy", "matrix", "exclude", value=[{"browser": "webkit"}]),
    ),
    "one engine cancels the other": (
        "web-engines: strategy",
        _set(*JOB, "strategy", "fail-fast", value=True),
    ),
    "CI turned off for a job": ("web-engines: env", _set(*JOB, "env", "CI", value="")),
    "CI turned off for the workflow": ("workflow: env", _set("env", "CI", value="")),
    "npm scripts run by /bin/true": (
        "workflow: env",
        _set("env", "npm_config_script_shell", value="/bin/true"),
    ),
    "|| true": ("web-engines: e2e command", _e2e("web-engines", "run", "npm run e2e || true")),
    "|| :": ("web-engines: e2e command", _e2e("web-engines", "run", "npm run e2e || :")),
    "; exit 0": ("web-engines: e2e command", _e2e("web-engines", "run", "npm run e2e; exit 0")),
    "set +e": (
        "web-engines: e2e command",
        _e2e("web-engines", "run", "set +e\nnpm run e2e\necho done\n"),
    ),
    "|| true on chromium": ("web: e2e command", _e2e("web", "run", "npm run e2e || true")),
    "only some tests": (
        "web-engines: e2e command",
        _e2e("web-engines", "run", "npm run e2e -- --grep nothing"),
    ),
    "step shell that swallows the exit code": (
        "web-engines: e2e command",
        _e2e("web-engines", "shell", "bash -c 'bash {0} || true'"),
    ),
    "job shell": ("web-engines: shell", _set(*JOB, "defaults", "run", "shell", value="bash {0}")),
    "workflow shell": (
        "workflow: shell",
        _set("defaults", value={"run": {"shell": "bash -c 'bash {0} || true'"}}),
    ),
    "continue-on-error on the step": (
        "web-engines: step continue-on-error",
        _e2e("web-engines", "continue-on-error", True),
    ),
    "continue-on-error on the job": (
        "web-engines: continue-on-error",
        _set(*JOB, "continue-on-error", value=True),
    ),
    "continue-on-error as an expression": (
        "web: continue-on-error",
        _set("jobs", "web", "continue-on-error", value="${{ true }}"),
    ),
    "if on the job": ("web-engines: if", _set(*JOB, "if", value="github.event_name == 'push'")),
    "if on the step": ("web-engines: step if", _e2e("web-engines", "if", "false")),
    "waits for a job that PRs skip": ("web-engines: needs", _set(*JOB, "needs", value="manifest")),
    "engine changed halfway": (
        "web-engines: step passes variables on",
        _set(*FIRST_STEP, "run", value='echo "E2E_BROWSER=chromium" >> "$GITHUB_ENV"'),
    ),
    "CI turned off halfway": (
        "web-engines: step passes variables on",
        _set(*FIRST_STEP, "run", value='echo "CI=" >> "${{ github.env }}"'),
    ),
    "npm replaced halfway": (
        "web-engines: step passes variables on",
        _set(*FIRST_STEP, "run", value='echo /tmp/fake-npm >> "$GITHUB_PATH"'),
    ),
    "tests another revision": (
        "web-engines: checkout ref",
        _set(*FIRST_STEP, "with", "ref", value="main"),
    ),
    "no time limit on engines": (
        "web-engines: timeout-minutes",
        _drop(*JOB, "timeout-minutes"),
    ),
    "no time limit on chromium": ("web: timeout-minutes", _drop("jobs", "web", "timeout-minutes")),
    "time limit of zero": (
        "web-engines: timeout-minutes",
        _set(*JOB, "timeout-minutes", value=0),
    ),
    "new job without a time limit": (
        "web-lint: timeout-minutes",
        _set("jobs", "web-lint", value={"steps": [{"run": "npm run lint"}]}),
    ),
}


@pytest.mark.parametrize(("expected", "breakage"), BREAKAGES.values(), ids=BREAKAGES.keys())
def test_the_check_catches(expected: str, breakage: Change) -> None:
    workflow = copy.deepcopy(_workflow())
    breakage(workflow)

    assert expected in _problems(workflow)


def test_harmless_changes_stay_green() -> None:
    workflow = copy.deepcopy(_workflow())
    jobs = workflow["jobs"]
    # e2e 後面多一步、npm ci 的字裡提到 e2e、另外拆一個不跑 e2e 的前端工作、寫明失敗要算數。
    jobs["web-engines"]["steps"].append({"run": "du -sh playwright-report"})
    jobs["web-engines"]["steps"].insert(1, {"run": 'echo "npm ci done, e2e is next"'})
    jobs["web-lint"] = {"timeout-minutes": 10, "steps": [{"run": "npm run lint"}]}
    _e2e_step(workflow, "web")["continue-on-error"] = False

    assert _problems(workflow) == []
