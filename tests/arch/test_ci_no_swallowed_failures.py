"""架構測試讀取 CI 設定，確認受管的檢查會執行且保留失敗狀態（ADR-0036）。"""

import json
import re
import shlex
from pathlib import Path
from typing import Any

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
# 每一條都必須出現在指令位置。列的是指令開頭，工具本身的旗標由審查確認。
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
UNCHECKED_SETUP_NAMES = {
    "安裝相依套件",  # 照鎖定檔準備 Python 套件。
    "起 compose 的 db（測試資料庫與 alembic check 用）",  # 只啟動後面測試需要的資料庫。
}
WEB_SCRIPTS = {
    "lint": ("eslint",),
    "typecheck": ("tsc",),
    "test": ("vitest run",),
    "build:member": ("vite build",),
    "build:demo": ("vite build",),
    "generate:api": ("orval",),
}

# 安裝用戶端前會驗證 PGDG 金鑰，直接比完整 run。
POSTGRES_TOOLS_NAME = "裝 PostgreSQL 18 的用戶端與 age（備份與還原的整合測試用）"
POSTGRES_TOOLS_RUN = (
    r"""set -euo pipefail
key="${RUNNER_TEMP}/pgdg.asc"
curl --fail --silent --show-error --location --proto '=https' --retry 3 \
  --output "${key}" https://www.postgresql.org/media/keys/ACCC4CF8.asc
gpg --show-keys --with-colons "${key}" > "${RUNNER_TEMP}/pgdg-keys.txt"
test "$(grep -c '^pub:' "${RUNNER_TEMP}/pgdg-keys.txt")" = 1
test "$(awk -F: '$1 == "fpr" { print $10; exit }' "${RUNNER_TEMP}/pgdg-keys.txt")" \
  = "${PGDG_SIGNER_FPR}"
sudo install -D --mode 0644 "${key}" /usr/share/postgresql-common/pgdg/apt.postgresql.org.asc
"""
    'echo "deb [signed-by=/usr/share/postgresql-common/pgdg/apt.postgresql.org.asc] '
    'https://apt.postgresql.org/pub/repos/apt $(lsb_release -cs)-pgdg main" \\\n'
    r'''  | sudo tee /etc/apt/sources.list.d/pgdg.list > /dev/null
sudo apt-get update
sudo apt-get install --yes --no-install-recommends postgresql-client-18 age
echo "/usr/lib/postgresql/18/bin" >> "${GITHUB_PATH}"'''
)
POSTGRES_TOOLS_CHANGED = (
    f"{POSTGRES_TOOLS_NAME}的 run 是整段鎖定的。"
    "要改 CI 的這一步，請先和 Kevin 確認，再同步更新這個測試檔裡鎖定的內容。"
)

# 這一步用指令替換與 if 檢查未追蹤檔，直接比完整 run。
WEB_GENERATED_DRIFT_RUN = """set -euo pipefail
npm run generate:api
git diff --exit-code -- src/generated
changed=$(git status --porcelain --untracked-files=all -- src/generated)
if [ -n "${changed}" ]; then echo "${changed}" >&2; exit 1; fi"""
WEB_GENERATED_DRIFT_CHANGED = (
    "web-generated-drift 的 run 是整段鎖定的。"
    "要改 CI 的這一步，請先和 Kevin 確認，再同步更新這個測試檔裡鎖定的內容。"
)
PREPARE_CUSTOM_SHELL = "準備步驟不要自訂 shell；請使用未指定時的預設值或 bash"


# 保留引號裡的符號；把 2>&1 這類重新導向和指令的字分開。
TOKEN = re.compile(
    r"""(?P<skip>[^\S\n]+|\#[^\n]*|\\\n)
      | (?P<unsupported_redirect>[0-9]*(?:<<|>\||<>))
      | (?P<redirect>[0-9]*(?:[<>]&|>>?|<)|&>>?)
      | (?P<operator>\|\||&&|\|&|[\n;|&])
      | (?P<word>(?:'[^']*'|"(?:\\.|[^"\\])*"|\\[\s\S]|[^\s;&|<>()'"`\\])+)
      | (?P<unknown>.)""",
    re.VERBOSE,
)
QUOTING = re.compile(r"""(?P<ansi>\$')|(?P<single>'[^']*')|(?P<double>"(?:\\.|[^"\\])*")|\\.""")
ASSIGNMENT = re.compile(r"[A-Za-z_][A-Za-z0-9_]*=")
COMPOUND = {"!", "if", "for", "while", "until", "case", "select", "function", "{", "}"}
WRAPPERS = {
    "trap",
    "eval",
    "bash",
    "sh",
    "zsh",
    "shopt",
    "command",
    "exec",
    "coproc",
    "builtin",
    "time",
}
PIPES = {"|", "|&"}
REVIEW_HINT = "請改成平鋪的指令，或和 Kevin 確認後在這個測試檔加案例"


def _unsupported(detail: str) -> ValueError:
    return ValueError(f"這份測試判斷不了{detail}。{REVIEW_HINT}")


def _whitespace_problem(script: str) -> str | None:
    if re.search(r"[^\S \t\n]", script):
        return str(_unsupported("含有空格、tab、換行以外的空白字元的腳本"))
    return None


def _command_words(words: list[str]) -> list[str]:
    if not words:
        return words
    return [words[0].rsplit("/", 1)[-1], *words[1:]]


def _commands(script: str) -> list[tuple[list[str], str]]:
    """切出平鋪的指令與分隔符，重新導向和它的目標不算指令的字。"""
    commands: list[tuple[list[str], str]] = []
    words: list[str] = []
    has_prefix = needs_target = False
    for match in TOKEN.finditer(script):
        token = match[0]
        match match.lastgroup:
            case "skip":
                continue
            case "operator":
                if needs_target:
                    raise _unsupported("沒有目標的重新導向")
                if words or has_prefix:
                    commands.append((_command_words(words), token))
                    words = []
                    has_prefix = False
                elif token != "\n":
                    raise _unsupported("缺少指令的分隔符")
            case "word":
                if any(part.lastgroup == "ansi" for part in QUOTING.finditer(token)):
                    raise _unsupported(" $'…' 引號")
                unquoted_or_double = QUOTING.sub(lambda part: part["double"] or "", token)
                if re.search(r"""\$\(|`""", unquoted_or_double):
                    raise _unsupported("巢狀指令")
                if needs_target:
                    needs_target = False
                elif not words and ASSIGNMENT.match(token):
                    has_prefix = True
                else:
                    words.extend(shlex.split(token.replace("\\\n", "")))
            case "redirect":
                if needs_target:
                    raise _unsupported("沒有目標的重新導向")
                has_prefix = needs_target = True
            case "unsupported_redirect":
                raise _unsupported(f" {token} 重新導向")
            case _:
                raise _unsupported("複合指令或引號")
    if needs_target:
        raise _unsupported("沒有目標的重新導向")
    if words or has_prefix:
        commands.append((_command_words(words), ""))
    return commands


def _set_options(args: list[str], fail_fast: bool, pipefail: bool) -> tuple[bool, bool]:
    if any("$" in arg for arg in args):
        raise _unsupported(" set 的變數參數")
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
                case "n" | "noexec" | "t" | "onecmd" if enabled:
                    raise _unsupported(" set 讓後續指令不執行的選項")
    return fail_fast, pipefail


def _command_problem(words: list[str]) -> str | None:
    if not words:
        return None
    name = words[0]
    if name in {"true", ":"}:
        return f"{name} 明確回報成功"
    if words[:2] == ["exit", "0"]:
        return "exit 0 明確回報成功"
    if name in COMPOUND | WRAPPERS | {"exit"}:
        return str(_unsupported(f" {name} 指令"))
    return None


def _executed_check(words: list[str]) -> list[str]:
    # 同一個檢查可以直接跑或透過 uv run。只比真正要執行的指令，不搜尋參數的文字。
    if words[:2] == ["uv", "run"]:
        start = 3 if words[2:3] == ["--no-sync"] else 2
        return _command_words(words[start:])
    return words


def _problem(
    script: str, prefixes: tuple[str, ...], *, fail_fast: bool, pipefail: bool = False
) -> str | None:
    if reason := _whitespace_problem(script):
        return reason
    try:
        commands = _commands(script)
        if not commands:
            return "缺少指令"
        for words, _ in commands:
            if reason := _command_problem(words):
                return reason

        in_pipeline = in_and_list = False
        for index, (words, after) in enumerate(commands):
            if after == "||":
                return "|| 接手原指令的失敗"
            if after == "&":
                return "& 把指令放到背景"
            if words[:1] == ["set"]:
                if in_pipeline or after in PIPES:
                    return str(_unsupported("管線中的 set 設定會不會留在目前的 shell"))
                fail_fast, pipefail = _set_options(words[1:], fail_fast, pipefail)
            in_pipeline = after in PIPES
            if in_pipeline:
                if not pipefail:
                    return "管線沒有 pipefail，前段失敗可能被蓋掉"
                continue
            if after == "&&":
                in_and_list = True
                continue
            if index < len(commands) - 1 and (not fail_fast or in_and_list):
                return "後面的指令可能蓋掉前段失敗"
            in_and_list = False
        if in_pipeline or in_and_list:
            return "缺少接續的指令"
    except ValueError as error:
        return str(error)

    executed = [_executed_check(words) for words, _ in commands]
    for prefix in prefixes:
        expected = prefix.split()
        size = len(expected)
        if any(words[:size] == expected for words in executed):
            continue
        if any(
            words
            and words[0] in {"timeout", "--", "--frozen"}
            and any(
                words[index : index + size] == expected for index in range(1, len(words) - size + 1)
            )
            for words in executed
        ):
            return str(_unsupported(f"這種指令包法是否有實際執行 {prefix}"))
        return f"缺少實際執行的指令：{prefix}"
    return None


def _configuration() -> tuple[dict[str, Any], dict[str, str]]:
    workflow = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8"))
    package = json.loads((ROOT / "web/package.json").read_text(encoding="utf-8"))
    return workflow, package["scripts"]


def _shell_default(scope: dict[str, Any], fallback: str | None = None) -> str | None:
    defaults = (scope.get("defaults") or {}).get("run") or {}
    shell: str | None = defaults.get("shell")
    return fallback if shell is None else shell


def _locked_run_problem(run: object, expected: str, changed: str) -> str | None:
    if not isinstance(run, str):
        return changed
    if reason := _whitespace_problem(run):
        return reason
    return None if run.removesuffix("\n") == expected else changed


def _problems(workflow: dict[str, Any], scripts: dict[str, str]) -> dict[str, str]:
    job = workflow["jobs"]["checks"]
    job_shell = _shell_default(job, _shell_default(workflow))
    found: dict[str, str] = {}
    seen: set[str] = set()
    seen_setup_names: set[str] = set()
    steps = job["steps"]
    postgres_target = f"checks/{POSTGRES_TOOLS_NAME}"
    if sum(step.get("name") == POSTGRES_TOOLS_NAME for step in steps) != 1:
        found[postgres_target] = POSTGRES_TOOLS_CHANGED
    for index, step in enumerate(steps, start=1):
        name = step.get("name")
        shell = step.get("shell")
        if shell is None:
            shell = job_shell
        if name == POSTGRES_TOOLS_NAME:
            run = step.get("run")
            if "id" in step:
                found[postgres_target] = "這一步不要有 id"
            elif shell not in (None, "bash"):
                found.setdefault(postgres_target, PREPARE_CUSTOM_SHELL)
            elif reason := _locked_run_problem(run, POSTGRES_TOOLS_RUN, POSTGRES_TOOLS_CHANGED):
                found.setdefault(postgres_target, reason)
            continue
        if "run" not in step:
            continue
        step_id = step.get("id")
        if name in UNCHECKED_SETUP_NAMES:
            if name in seen_setup_names:
                found[f"checks/{name}"] = "準備步驟名稱重複"
            elif shell not in (None, "bash"):
                found[f"checks/{name}"] = PREPARE_CUSTOM_SHELL
            seen_setup_names.add(name)
            if step_id is None:
                continue
        if step_id not in CHECKS:
            label = step_id or name or f"第 {index} 步（沒有 id 或名稱）"
            found.setdefault(
                f"checks/{label}",
                "準備步驟不要有 id；或把這個 id 加進 CHECKS"
                if name in UNCHECKED_SETUP_NAMES
                else "新 run 步驟需用 id 加入 CHECKS；純準備步驟則用名稱加入 UNCHECKED_SETUP_NAMES",
            )
            continue
        target = f"checks/{step_id}"
        if step_id in seen:
            found[target] = "重複的步驟 id"
            continue
        seen.add(step_id)
        reason = (
            _problem(
                step.get("run") or "", CHECKS[step_id], fail_fast=True, pipefail=shell == "bash"
            )
            if shell in (None, "bash", "sh")
            else str(_unsupported("自訂 shell 是否保留失敗"))
        )
        if reason:
            found[target] = reason
    for step_id in CHECKS.keys() - seen:
        found[f"checks/{step_id}"] = "缺少對應的 run 步驟"
    drift_runs = [
        step.get("run")
        for step in workflow["jobs"]["web"]["steps"]
        if step.get("id") == "web-generated-drift"
    ]
    if len(drift_runs) != 1:
        found["web/web-generated-drift"] = WEB_GENERATED_DRIFT_CHANGED
    elif reason := _locked_run_problem(
        drift_runs[0], WEB_GENERATED_DRIFT_RUN, WEB_GENERATED_DRIFT_CHANGED
    ):
        found["web/web-generated-drift"] = reason
    for name, prefixes in WEB_SCRIPTS.items():
        # npm 的 /bin/sh 沒帶 -e，獨立的前段指令要自己開啟遇錯即停。
        reason = _problem(scripts.get(name, ""), prefixes, fail_fast=False)
        if reason:
            found[f"web/{name}"] = reason
    return found


def test_current_ci_checks_do_not_swallow_failures() -> None:
    assert _problems(*_configuration()) == {}


def _check_step(workflow: dict[str, Any], step_id: str, *, job: str = "checks") -> dict[str, Any]:
    return next(step for step in workflow["jobs"][job]["steps"] if step.get("id") == step_id)


@pytest.mark.parametrize(
    ("line", "replacement"),
    [
        pytest.param(
            '  = "${PGDG_SIGNER_FPR}"',
            '  = "${PGDG_SIGNER_FPR}" || echo skipped',
            id="ignore-fingerprint",
        ),
        pytest.param(
            """test "$(grep -c '^pub:' "${RUNNER_TEMP}/pgdg-keys.txt")" = 1\n""",
            "",
            id="remove-key-count-check",
        ),
        pytest.param("set -euo pipefail", "set -uo pipefail", id="disable-fail-fast"),
        pytest.param(None, "echo skip", id="replace-entire-run"),
    ],
)
def test_postgres_tools_requires_the_full_run(line: str | None, replacement: str) -> None:
    workflow, scripts = _configuration()
    step = next(
        step
        for step in workflow["jobs"]["checks"]["steps"]
        if step.get("name") == POSTGRES_TOOLS_NAME
    )
    if line is None:
        step["run"] = replacement
    else:
        assert step["run"].count(line) == 1
        step["run"] = step["run"].replace(line, replacement, 1)

    assert _problems(workflow, scripts) == {f"checks/{POSTGRES_TOOLS_NAME}": POSTGRES_TOOLS_CHANGED}


@pytest.mark.parametrize("remove", [True, False], ids=["remove-step", "rename-step"])
def test_postgres_tools_requires_the_named_step(remove: bool) -> None:
    workflow, scripts = _configuration()
    steps = workflow["jobs"]["checks"]["steps"]
    step = next(step for step in steps if step.get("name") == POSTGRES_TOOLS_NAME)
    if remove:
        steps.remove(step)
    else:
        step["name"] = "安裝備份與還原工具"

    problems = _problems(workflow, scripts)
    assert problems[f"checks/{POSTGRES_TOOLS_NAME}"] == POSTGRES_TOOLS_CHANGED


@pytest.mark.parametrize("step_id", ["pg-tools", ""], ids=["named-id", "empty-id"])
def test_postgres_tools_rejects_an_id_with_one_message(step_id: str) -> None:
    workflow, scripts = _configuration()
    step = next(
        step
        for step in workflow["jobs"]["checks"]["steps"]
        if step.get("name") == POSTGRES_TOOLS_NAME
    )
    step["id"] = step_id

    assert _problems(workflow, scripts) == {f"checks/{POSTGRES_TOOLS_NAME}": "這一步不要有 id"}


@pytest.mark.parametrize(
    ("name", "shell"),
    [
        *((name, "true {0}") for name in sorted(UNCHECKED_SETUP_NAMES)),
        (POSTGRES_TOOLS_NAME, "true {0}"),
        (POSTGRES_TOOLS_NAME, "sh"),
    ],
)
def test_prepare_steps_reject_a_custom_shell(name: str, shell: str) -> None:
    workflow, scripts = _configuration()
    step = next(step for step in workflow["jobs"]["checks"]["steps"] if step.get("name") == name)
    step["shell"] = shell

    assert _problems(workflow, scripts) == {f"checks/{name}": PREPARE_CUSTOM_SHELL}


@pytest.mark.parametrize("scope", ["job", "workflow"])
def test_prepare_steps_check_the_inherited_shell(scope: str) -> None:
    workflow, scripts = _configuration()
    job = workflow["jobs"]["checks"]
    selected_scope = job if scope == "job" else workflow
    selected_scope["defaults"] = {"run": {"shell": "true {0}"}}

    problems = _problems(workflow, scripts)
    for name in (*UNCHECKED_SETUP_NAMES, POSTGRES_TOOLS_NAME):
        assert problems[f"checks/{name}"] == PREPARE_CUSTOM_SHELL

    for step in job["steps"]:
        if step.get("name") in (*UNCHECKED_SETUP_NAMES, POSTGRES_TOOLS_NAME):
            step["shell"] = "bash"
    problems = _problems(workflow, scripts)
    for name in (*UNCHECKED_SETUP_NAMES, POSTGRES_TOOLS_NAME):
        assert f"checks/{name}" not in problems


@pytest.mark.parametrize("name", sorted(UNCHECKED_SETUP_NAMES))
def test_unchecked_setup_names_must_be_unique(name: str) -> None:
    workflow, scripts = _configuration()
    workflow["jobs"]["checks"]["steps"].append({"name": name, "run": "echo extra setup"})

    assert _problems(workflow, scripts) == {f"checks/{name}": "準備步驟名稱重複"}


@pytest.mark.parametrize(
    ("before", "after"),
    [
        pytest.param(
            "git diff --exit-code -- src/generated",
            "git diff --exit-code -- src/generated || true",
            id="ignore-git-diff",
        ),
        pytest.param("exit 1", "exit 0", id="ignore-untracked-files"),
        pytest.param(None, "echo skip", id="replace-entire-run"),
        pytest.param(
            'if [ -n "${changed}" ]; then echo "${changed}" >&2; exit 1; fi',
            "",
            id="remove-untracked-file-check",
        ),
        pytest.param(
            "npm run generate:api\ngit diff",
            "npm run generate:api \ngit diff",
            id="change-whitespace",
        ),
    ],
)
def test_web_generated_drift_requires_the_full_run(before: str | None, after: str) -> None:
    workflow, scripts = _configuration()
    step = _check_step(workflow, "web-generated-drift", job="web")
    if before is None:
        step["run"] = after
    else:
        assert step["run"].count(before) == 1
        step["run"] = step["run"].replace(before, after, 1)

    assert _problems(workflow, scripts) == {"web/web-generated-drift": WEB_GENERATED_DRIFT_CHANGED}


def test_web_generated_drift_allows_missing_final_newline() -> None:
    workflow, scripts = _configuration()
    step = _check_step(workflow, "web-generated-drift", job="web")
    step["run"] = step["run"].removesuffix("\n")

    assert _problems(workflow, scripts) == {}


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

    assert _problems(workflow, scripts) == {target: "true 明確回報成功"}


@pytest.mark.parametrize(
    ("fields", "label"),
    [
        pytest.param({"id": "extra-check"}, "extra-check", id="new-id"),
        pytest.param({"name": "新增的檢查"}, "新增的檢查", id="name-without-id"),
        pytest.param({}, None, id="no-id-or-name"),
    ],
)
def test_every_new_run_needs_a_list_entry(fields: dict[str, str], label: str | None) -> None:
    workflow, scripts = _configuration()
    steps = workflow["jobs"]["checks"]["steps"]
    steps.append({**fields, "run": "echo done"})
    name = label or f"第 {len(steps)} 步（沒有 id 或名稱）"

    assert _problems(workflow, scripts) == {
        f"checks/{name}": (
            "新 run 步驟需用 id 加入 CHECKS；純準備步驟則用名稱加入 UNCHECKED_SETUP_NAMES"
        )
    }


def test_unchecked_setup_name_with_id_explains_next_step() -> None:
    workflow, scripts = _configuration()
    step = next(
        step for step in workflow["jobs"]["checks"]["steps"] if step.get("name") == "安裝相依套件"
    )
    step["id"] = "install-dependencies"

    assert _problems(workflow, scripts) == {
        "checks/install-dependencies": "準備步驟不要有 id；或把這個 id 加進 CHECKS"
    }


@pytest.mark.parametrize(
    ("step_id", "script", "command"),
    [
        ("pytest-unit", "timeout 40m uv run --no-sync python -m pytest -m unit", "pytest"),
        ("pytest-unit", "uv run --frozen python -m pytest -m unit", "pytest"),
        ("ruff", "uv run --no-sync -- ruff check .", "ruff check"),
    ],
)
def test_unsupported_check_wrapping_explains_next_step(
    step_id: str, script: str, command: str
) -> None:
    workflow, scripts = _configuration()
    _check_step(workflow, step_id)["run"] = script

    assert _problems(workflow, scripts) == {
        f"checks/{step_id}": f"這份測試判斷不了這種指令包法是否有實際執行 {command}。{REVIEW_HINT}"
    }


@pytest.mark.parametrize(
    ("step_id", "script", "command"),
    [
        ("ruff", "timeout 5s echo skip", "ruff check"),
        ("ruff", "timeout 5s echo ruff skip check", "ruff check"),
        (
            "openapi-drift",
            "uv run --no-sync radar export-schema\ntimeout 1m echo hi",
            "git diff",
        ),
    ],
)
def test_wrapper_must_mention_the_missing_check_in_order(
    step_id: str, script: str, command: str
) -> None:
    workflow, scripts = _configuration()
    _check_step(workflow, step_id)["run"] = script

    assert _problems(workflow, scripts) == {f"checks/{step_id}": f"缺少實際執行的指令：{command}"}


@pytest.mark.parametrize(
    ("scope", "target", "script", "missing"),
    [
        ("checks", "ruff", "echo skip", "ruff check"),
        ("checks", "ruff", 'echo "uv run --no-sync ruff check ."', "ruff check"),
        ("checks", "ruff", "echo uv run --no-sync ruff check .", "ruff check"),
        ("checks", "ruff", "echo ok > ruff check", "ruff check"),
        ("checks", "ruff", '"X=1" ruff check .', "ruff check"),
        ("checks", "openapi-drift", "uv run --no-sync radar export-schema", "git diff"),
        ("web", "generate:api", "echo orval", "orval"),
    ],
)
def test_the_expected_command_must_actually_run(
    scope: str, target: str, script: str, missing: str
) -> None:
    workflow, scripts = _configuration()
    if scope == "checks":
        _check_step(workflow, target)["run"] = script
    else:
        scripts[target] = script

    assert _problems(workflow, scripts) == {f"{scope}/{target}": f"缺少實際執行的指令：{missing}"}


def test_yaml_folding_cannot_turn_checks_into_set_arguments() -> None:
    workflow, scripts = _configuration()
    folded = yaml.safe_load(
        "run: >\n"
        "  set -euo pipefail\n"
        "  uv run --no-sync radar export-schema\n"
        "  git diff --exit-code -- openapi.json\n"
    )
    _check_step(workflow, "openapi-drift")["run"] = folded["run"]

    assert _problems(workflow, scripts) == {
        "checks/openapi-drift": "缺少實際執行的指令：radar export-schema"
    }


@pytest.mark.parametrize(
    ("script", "scope", "expected"),
    [
        ("{run} || :", "checks", ": 明確回報成功"),
        ("{run} || exit 0", "web", "exit 0 明確回報成功"),
        ("{run} || echo failed", "checks", "|| 接手原指令的失敗"),
        ("{run}; true", "checks", "true 明確回報成功"),
        ("{run}; exit 0", "web", "exit 0 明確回報成功"),
        ("{run}\nexit 0", "checks", "exit 0 明確回報成功"),
        ("{run}\n:", "checks", ": 明確回報成功"),
        ("{run}; /bin/true", "checks", "true 明確回報成功"),
        ("{run}; >/dev/null true", "checks", "true 明確回報成功"),
        ("{run}; true >/dev/null ignored", "checks", "true 明確回報成功"),
        ("{run}; exit >/dev/null 0", "checks", "exit 0 明確回報成功"),
        ("set +e\n{run}\necho done", "checks", "set 關掉遇錯即停"),
        ("set +o errexit\n{run}\necho done", "checks", "set 關掉遇錯即停"),
        ("X=1 set +e\n{run}", "checks", "set 關掉遇錯即停"),
        (">/dev/null set +e\n{run}", "checks", "set 關掉遇錯即停"),
        ("set >/dev/null +e\n{run}", "checks", "set 關掉遇錯即停"),
        ("{run}\necho done", "web", "後面的指令可能蓋掉前段失敗"),
        ("{run}; echo done", "web", "後面的指令可能蓋掉前段失敗"),
        ("{run} && echo done\necho end", "checks", "後面的指令可能蓋掉前段失敗"),
        ("eslint . && true; echo ok", "web", "true 明確回報成功"),
        ("set +e && eslint .; echo ok", "web", "set 關掉遇錯即停"),
        ("set -e >/dev/null && {run}; echo ok", "web", "後面的指令可能蓋掉前段失敗"),
        ("X=1 set -e && {run}; echo ok", "web", "後面的指令可能蓋掉前段失敗"),
        (
            "set -e $options && {run}; echo ok",
            "web",
            "這份測試判斷不了 set 的變數參數。" + REVIEW_HINT,
        ),
        ("set -eZ && {run}; echo ok", "web", "後面的指令可能蓋掉前段失敗"),
        ("/tmp/set -e && {run}; echo ok", "web", "後面的指令可能蓋掉前段失敗"),
        ("{run} && set -e && echo ok; echo end", "web", "後面的指令可能蓋掉前段失敗"),
        ("{run}; set -e &&", "checks", "缺少接續的指令"),
        ("{run} & echo done", "checks", "& 把指令放到背景"),
        ("{run} &", "web", "& 把指令放到背景"),
        ("{run} | tee report", "checks", "管線沒有 pipefail，前段失敗可能被蓋掉"),
        ("{run} | tee report", "web", "管線沒有 pipefail，前段失敗可能被蓋掉"),
        ("printf '' | {run}", "checks", "管線沒有 pipefail，前段失敗可能被蓋掉"),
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


def test_pipefail_is_required_even_if_the_last_command_matches() -> None:
    workflow, scripts = _configuration()
    step = _check_step(workflow, "pytest-unit")
    step["run"] += " | pytest --version"

    assert _problems(workflow, scripts) == {
        "checks/pytest-unit": "管線沒有 pipefail，前段失敗可能被蓋掉"
    }


@pytest.mark.parametrize(
    ("snippet", "detail"),
    [
        ("trap 'exit 0' EXIT", "trap 指令"),
        ("eval 'echo done'", "eval 指令"),
        ("bash -c 'echo done'", "bash 指令"),
        ("sh -ec 'echo done'", "sh 指令"),
        ("zsh -c 'echo done'", "zsh 指令"),
        ("shopt -uo errexit", "shopt 指令"),
        ("command set +e", "command 指令"),
        ("exec echo done", "exec 指令"),
        ("coproc echo done", "coproc 指令"),
        ("echo $'done'", "$'…' 引號"),
        ("builtin set +e", "builtin 指令"),
        ("time echo done", "time 指令"),
        ("set $opt", "set 的變數參數"),
        ("set -- $opt", "set 的變數參數"),
        ("set -n", "set 讓後續指令不執行的選項"),
        ("if true; then echo done; fi", "if 指令"),
        ('echo "$(date)"', "巢狀指令"),
        ("command -v uv || exit 1", "command 指令"),
        ("cat <<EOF\n內容\nEOF", "<< 重新導向"),
        ("echo done >|report", ">| 重新導向"),
    ],
)
def test_unsupported_shell_syntax_explains_next_step(snippet: str, detail: str) -> None:
    workflow, scripts = _configuration()
    step = _check_step(workflow, "ruff")
    step["run"] = f"{snippet}\n{step['run']}"

    reason = _problems(workflow, scripts)["checks/ruff"]
    assert detail in reason
    assert reason.endswith(REVIEW_HINT)


@pytest.mark.parametrize("defaults", [None, {"run": None}])
def test_null_shell_defaults_use_the_actions_default(defaults: dict[str, None] | None) -> None:
    workflow, scripts = _configuration()
    workflow["defaults"] = defaults
    workflow["jobs"]["checks"]["defaults"] = defaults

    assert _problems(workflow, scripts) == {}


def test_harmless_changes_stay_green() -> None:
    workflow, scripts = _configuration()
    _check_step(workflow, "ruff")["run"] = (
        "# 這些符號只是文字：|| true & |\n"
        'echo "|| true ; true" 2>&1\n'
        ">/dev/null uv run --no-sync ruff check . # set +e\n"
    )
    _check_step(workflow, "ruff-format")["run"] += " \\\n  | cat\n"
    _check_step(workflow, "ruff-format")["shell"] = "bash"
    _check_step(workflow, "mypy")["run"] = "set -euo pipefail && uv run --no-sync mypy | cat\n"
    scripts["lint"] = "set -e && eslint ."
    scripts["typecheck"] += ' && echo "done"'

    assert _problems(workflow, scripts) == {}


def test_set_and_list_cannot_be_followed_by_another_command() -> None:
    workflow, scripts = _configuration()
    _check_step(workflow, "ruff")["run"] = "set -e && uv run --no-sync ruff check .\necho ok"
    scripts["lint"] = "set -e && eslint .; echo ok"

    assert _problems(workflow, scripts) == {
        "checks/ruff": "後面的指令可能蓋掉前段失敗",
        "web/lint": "後面的指令可能蓋掉前段失敗",
    }


@pytest.mark.parametrize("scope", ["checks", "web"])
@pytest.mark.parametrize(
    "set_command",
    [
        pytest.param("'set\\\n' -e", id="new-line-inside-single-quoted-set"),
        pytest.param("set '-e\\\n'", id="new-line-inside-single-quoted-option"),
        pytest.param('"set" -e', id="double-quoted-set"),
        pytest.param("'set' -e", id="single-quoted-set"),
        pytest.param("se\\\nt -e", id="line-continuation-in-set"),
        pytest.param('set "-e"', id="double-quoted-option"),
    ],
)
def test_other_set_spellings_cannot_hide_a_failure(scope: str, set_command: str) -> None:
    workflow, scripts = _configuration()
    if scope == "checks":
        _check_step(workflow, "ruff")["run"] = (
            f"{set_command} && uv run --no-sync ruff check .; echo ok"
        )
        target = "checks/ruff"
    else:
        scripts["lint"] = f"{set_command} && eslint .; echo ok"
        target = "web/lint"

    assert _problems(workflow, scripts) == {target: "後面的指令可能蓋掉前段失敗"}


@pytest.mark.parametrize(
    "separator",
    [
        pytest.param("\u3000", id="ideographic-space"),
        pytest.param("\u00a0", id="no-break-space"),
        pytest.param("\r", id="carriage-return"),
        pytest.param("\v", id="vertical-tab"),
        pytest.param("\f", id="form-feed"),
    ],
)
def test_rejects_other_whitespace_between_set_and_options(separator: str) -> None:
    workflow, scripts = _configuration()
    _check_step(workflow, "ruff")["run"] = (
        f"set{separator}-e && uv run --no-sync ruff check .; echo ok"
    )
    scripts["lint"] = f"set{separator}-e && eslint .; echo ok"

    reason = f"這份測試判斷不了含有空格、tab、換行以外的空白字元的腳本。{REVIEW_HINT}"
    assert _problems(workflow, scripts) == {"checks/ruff": reason, "web/lint": reason}


def test_rejects_other_whitespace_without_and_list() -> None:
    workflow, scripts = _configuration()
    _check_step(workflow, "ruff")["run"] = "uv run --no-sync ruff\u3000check ."
    scripts["lint"] = "set\u3000-e\neslint .\necho ok"
    scripts["typecheck"] = "set -e\r\ntsc --noEmit -p tsconfig.json\r\n"

    reason = f"這份測試判斷不了含有空格、tab、換行以外的空白字元的腳本。{REVIEW_HINT}"
    assert _problems(workflow, scripts) == {
        "checks/ruff": reason,
        "web/lint": reason,
        "web/typecheck": reason,
    }


def test_rejects_other_whitespace_in_locked_runs() -> None:
    workflow, scripts = _configuration()
    postgres_step = next(
        step
        for step in workflow["jobs"]["checks"]["steps"]
        if step.get("name") == POSTGRES_TOOLS_NAME
    )
    postgres_step["run"] += "\u3000"
    _check_step(workflow, "web-generated-drift", job="web")["run"] += "\u00a0"

    reason = f"這份測試判斷不了含有空格、tab、換行以外的空白字元的腳本。{REVIEW_HINT}"
    assert _problems(workflow, scripts) == {
        f"checks/{POSTGRES_TOOLS_NAME}": reason,
        "web/web-generated-drift": reason,
    }
