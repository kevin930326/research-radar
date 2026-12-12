"""檢查 checks 的 run 與五個 npm script，讀取設定但不執行裡面的指令（ADR-0036）。"""

import json
import re
import shlex
from pathlib import Path
from typing import Any

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
# 只在沒有 pipefail 的管線裡，才用這些指令名稱辨認被檢查的那一段。
CHECKS = {
    "ruff": ("ruff check",),
    "ruff-format": ("ruff format",),
    "mypy": ("mypy",),
    "import-linter": ("lint-imports",),
    "pytest-unit": ("pytest",),
    "openapi-drift": ("radar export-schema", "git diff"),
    "pytest-integration": ("pytest",),
    "pytest-arch": ("pytest",),
    "alembic-check": ("radar migrate", "alembic check"),
    "gitleaks": ("gitleaks", "sha256sum --check"),
    "pip-audit": ("uv export", "pip-audit"),
}
WEB_SCRIPTS = {
    "lint": ("eslint",),
    "typecheck": ("tsc",),
    "test": ("vitest run",),
    "build:member": ("vite build",),
    "build:demo": ("vite build",),
}

# 保留引號裡的符號，區分管線、背景執行和 2>&1 這類重新導向。
TOKEN = re.compile(
    r"""(?P<skip>[^\S\n]+|\#[^\n]*|\\\n)
      | (?P<redirect>&>>?|[<>]&|>>?|<)
      | (?P<operator>\|\||&&|\|&|[\n;|&])
      | (?P<word>(?:'[^']*'|"(?:\\.|[^"\\])*"|\\[\s\S]|[^\s;&|<>()'"`\\])+)
      | (?P<unknown>.)""",
    re.VERBOSE,
)
ASSIGNMENT = re.compile(r"[A-Za-z_][A-Za-z0-9_]*=")
COMPOUND = {"!", "if", "for", "while", "until", "case", "select", "function", "{", "}"}
PIPES = {"|", "|&"}


def _commands(script: str) -> list[tuple[list[str], str]]:
    """讀取平鋪的指令與後面的分隔符。遇到複合指令就請人確認。"""
    commands: list[tuple[list[str], str]] = []
    words: list[str] = []
    for match in TOKEN.finditer(script):
        token = match[0]
        match match.lastgroup:
            case "skip":
                continue
            case "operator":
                if words:
                    commands.append((words, token))
                    words = []
                elif token != "\n":
                    raise ValueError("無法判斷分隔符")
            case "word":
                unquoted_or_double = re.sub(r"""("(?:\\.|[^"\\])*")|'[^']*'|\\.""", r"\1", token)
                if re.search(r"""\$\(|`""", unquoted_or_double):
                    raise ValueError("無法判斷巢狀指令")
                words.extend(shlex.split(token.replace("\\\n", "")))
            case "redirect":
                words.append(token)
            case _:
                raise ValueError("無法判斷複合指令")
    if words:
        commands.append((words, ""))
    return commands


def _set_options(args: list[str], fail_fast: bool, pipefail: bool) -> tuple[bool, bool]:
    options = iter(args)
    for arg in options:
        if arg == "--" or not arg.startswith(("-", "+")):
            break
        enabled = arg.startswith("-")
        for flag in arg[1:]:
            option = next(options, "") if flag == "o" else flag
            match option:
                case "e" | "errexit":
                    fail_fast = enabled
                    if not fail_fast:
                        raise ValueError("set 關掉遇錯即停")
                case "pipefail":
                    pipefail = enabled
    return fail_fast, pipefail


def _is_check(words: list[str], prefixes: tuple[str, ...]) -> bool:
    # npm 建置有環境變數前綴；checks 常透過 uv run；gitleaks 以完整路徑執行。
    start = next((i for i, word in enumerate(words) if not ASSIGNMENT.match(word)), len(words))
    command = words[start:]
    if command[:3] == ["uv", "run", "--no-sync"]:
        command = command[3:]
    if command:
        command[0] = command[0].rsplit("/", 1)[-1]
    return any(command[: len(prefix.split())] == prefix.split() for prefix in prefixes)


def _problem(
    script: str, prefixes: tuple[str, ...], *, fail_fast: bool, pipefail: bool = False
) -> str | None:
    try:
        commands = _commands(script)
        if not commands:
            return "缺少指令"
        pipeline: list[list[str]] = []
        in_and_list = False
        for index, (words, after) in enumerate(commands):
            if after == "||":
                return "|| 接手原指令的失敗"
            if after == "&":
                return "& 把指令放到背景"
            if words[0] in {"true", ":"} or words[:2] == ["exit", "0"]:
                return "明確回報成功"
            if words[0] in COMPOUND:
                return "無法判斷複合指令"
            if words[0] == "set":
                if pipeline or in_and_list or after in PIPES | {"&&"}:
                    return "無法判斷 set 是否留在目前的 shell"
                fail_fast, pipefail = _set_options(words[1:], fail_fast, pipefail)
            pipeline.append(words)
            if after in PIPES:
                continue
            if (
                len(pipeline) > 1
                and not pipefail
                and (
                    not _is_check(pipeline[-1], prefixes)
                    or any(_is_check(part, prefixes) for part in pipeline[:-1])
                )
            ):
                return "管線沒有 pipefail，前段失敗可能被蓋掉"
            pipeline.clear()
            if after == "&&":
                in_and_list = True
                continue
            if index < len(commands) - 1 and (not fail_fast or in_and_list):
                return "後面的指令可能蓋掉前段失敗"
            in_and_list = False
        if pipeline or in_and_list:
            return "缺少接續的指令"
    except ValueError as error:
        return str(error)
    return None


def _configuration() -> tuple[dict[str, Any], dict[str, str]]:
    workflow = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8"))
    package = json.loads((ROOT / "web/package.json").read_text(encoding="utf-8"))
    return workflow, package["scripts"]


def _problems(workflow: dict[str, Any], scripts: dict[str, str]) -> dict[str, str]:
    job = workflow["jobs"]["checks"]
    default_shell = workflow.get("defaults", {}).get("run", {}).get("shell")
    job_shell = job.get("defaults", {}).get("run", {}).get("shell", default_shell)
    steps = {step.get("id"): step for step in job["steps"]}
    found: dict[str, str] = {}
    for step_id, prefixes in CHECKS.items():
        step = steps.get(step_id, {})
        shell = step.get("shell", job_shell)
        reason = (
            _problem(step.get("run", ""), prefixes, fail_fast=True, pipefail=shell == "bash")
            if shell in (None, "bash", "sh")
            else "無法判斷自訂 shell 是否保留失敗"
        )
        if reason:
            found[f"checks/{step_id}"] = reason
    for name, prefixes in WEB_SCRIPTS.items():
        # npm 的 /bin/sh 沒帶 -e，獨立的前段指令要自己開啟遇錯即停。
        reason = _problem(scripts.get(name, ""), prefixes, fail_fast=False)
        if reason:
            found[f"web/{name}"] = reason
    return found


def test_current_ci_checks_do_not_swallow_failures() -> None:
    assert _problems(*_configuration()) == {}


def _check_step(workflow: dict[str, Any], step_id: str) -> dict[str, Any]:
    return next(step for step in workflow["jobs"]["checks"]["steps"] if step.get("id") == step_id)


@pytest.mark.parametrize(
    "target",
    [*(f"checks/{name}" for name in CHECKS), *(f"web/{name}" for name in WEB_SCRIPTS)],
)
def test_each_target_is_checked(target: str) -> None:
    workflow, scripts = _configuration()
    scope, name = target.split("/")
    if scope == "checks":
        step = _check_step(workflow, name)
        step["run"] = step["run"].rstrip() + " || true"
    else:
        scripts[name] += " || true"

    assert _problems(workflow, scripts) == {target: "|| 接手原指令的失敗"}


@pytest.mark.parametrize(
    ("script", "scope", "expected"),
    [
        ("{run} || :", "checks", "|| 接手原指令的失敗"),
        ("{run} || exit 0", "web", "|| 接手原指令的失敗"),
        ("{run} || echo failed", "checks", "|| 接手原指令的失敗"),
        ("{run}; true", "checks", "明確回報成功"),
        ("{run}; exit 0", "web", "後面的指令可能蓋掉前段失敗"),
        ("set +e\n{run}\necho done", "checks", "set 關掉遇錯即停"),
        ("set +o errexit\n{run}\necho done", "checks", "set 關掉遇錯即停"),
        ("{run}\necho done", "web", "後面的指令可能蓋掉前段失敗"),
        ("{run}; echo done", "web", "後面的指令可能蓋掉前段失敗"),
        ("{run} && echo done\necho end", "checks", "後面的指令可能蓋掉前段失敗"),
        ("{run} & echo done", "checks", "& 把指令放到背景"),
        ("{run} &", "web", "& 把指令放到背景"),
        ("{run} | tee report", "checks", "管線沒有 pipefail，前段失敗可能被蓋掉"),
        ("{run} | tee report", "web", "管線沒有 pipefail，前段失敗可能被蓋掉"),
        (
            "set -euo pipefail\nset +o pipefail\n{run} | tee report",
            "checks",
            "管線沒有 pipefail，前段失敗可能被蓋掉",
        ),
    ],
)
def test_each_failure_pattern_is_caught(script: str, scope: str, expected: str) -> None:
    workflow, scripts = _configuration()
    step = _check_step(workflow, "ruff")
    if scope == "checks":
        step["run"] = script.format(run=step["run"])
        target = "checks/ruff"
    else:
        scripts["lint"] = script.format(run=scripts["lint"])
        target = "web/lint"

    assert _problems(workflow, scripts) == {target: expected}


def test_harmless_changes_stay_green() -> None:
    workflow, scripts = _configuration()
    _check_step(workflow, "ruff")["run"] = (
        "# 這些符號只是文字：|| true & |\n"
        'echo "|| true ; true" >&2\n'
        'printf "" |\n  uv run --no-sync ruff check . # set +e\n'
    )
    _check_step(workflow, "ruff-format")["run"] += " \\\n  | cat\n"
    _check_step(workflow, "ruff-format")["shell"] = "bash"
    _check_step(workflow, "mypy")["run"] = "set -o pipefail\nuv run --no-sync mypy | cat\n"
    scripts["lint"] = 'set -e\necho "lint"\neslint .\n'
    scripts["typecheck"] += ' && echo "done"'

    assert _problems(workflow, scripts) == {}
