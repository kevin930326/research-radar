"""`deploy/history-check.sh`（Story 13.6 的歷史檢查）：在臨時的 repo 上由真的 bash、真的 git 跑。

該列的都列出來：刪掉的檔、只在別的分支上的、只在合併的 commit 裡出現的、路徑含空白與中文的。
檔案內容與找到的信箱一個字都不印。
"""

import os
import shutil
import subprocess
from pathlib import Path

import pytest

pytestmark = pytest.mark.arch

SCRIPT = Path(__file__).resolve().parents[2] / "deploy" / "history-check.sh"
# 內容不能出現在輸出裡。信箱分開寫，這個測試檔自己才不會被歷史檢查列出來。
CONTENT = "content-must-not-be-printed"
MAILBOX = "someone.private"
MAIL = f"{MAILBOX}{chr(64)}mail.history-check.org"
TEST_MAIL = f"someone{chr(64)}example.com"


def _run(
    *args: str, cwd: Path, clock: int = 0, tools: Path | None = None
) -> subprocess.CompletedProcess[str]:
    # 不讀執行的人自己的 git 設定；提交者寫死成測試的。
    env = {
        # tools：先找這個資料夾裡的指令（放假的 git）。
        "PATH": os.environ["PATH"] if tools is None else f"{tools}:{os.environ['PATH']}",
        "HOME": str(cwd),
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_AUTHOR_NAME": "Test",
        "GIT_AUTHOR_EMAIL": "test@example.test",
        "GIT_COMMITTER_NAME": "Test",
        "GIT_COMMITTER_EMAIL": "test@example.test",
        # 每個 commit 差一分鐘：兩個分支上的先後才固定。
        "GIT_AUTHOR_DATE": f"2026-01-01T00:{clock:02}:00Z",
        "GIT_COMMITTER_DATE": f"2026-01-01T00:{clock:02}:00Z",
    }
    return subprocess.run(
        args, cwd=cwd, env=env, capture_output=True, text=True, timeout=60, check=False
    )


def _git(repo: Path, *args: str, clock: int = 0) -> str:
    result = _run("git", *args, cwd=repo, clock=clock)
    assert result.returncode == 0, result.stderr
    return result.stdout.strip()


def _commit(repo: Path, files: dict[str, str]) -> str:
    for name, text in files.items():
        path = repo / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f"{CONTENT}\n{text}\n", encoding="utf-8")
        _git(repo, "add", "--", name)
    _git(
        repo, "commit", "-q", "-m", "commit", clock=int(_git(repo, "rev-list", "--all", "--count"))
    )
    return _git(repo, "rev-parse", "HEAD")[:12]


def _sections(output: str) -> dict[str, tuple[int, list[str]]]:
    """每一類的標題開頭 → （印的筆數，逐筆）。"""
    sections: dict[str, tuple[int, list[str]]] = {}
    for block in output.split("\n== ")[1:]:
        title, *lines = block.rstrip("\n").split("\n")
        name, count = title.rsplit("：", 1)
        sections[name.split("（")[0]] = (int(count.removesuffix(" 筆")), lines)
    return sections


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    (root / "deploy").mkdir(parents=True)
    shutil.copy2(SCRIPT, root / "deploy" / SCRIPT.name)
    _git(root, "init", "-q", "-b", "main")
    return root


def test_lists_every_kind_of_path_with_its_first_commit_and_never_prints_content(
    repo: Path,
) -> None:
    first = _commit(
        repo,
        {
            ".env": "KEY=1",
            "deploy/.env.radar": "KEY=1",
            ".env.example": "KEY=",
            "deploy/trial.env.example": "KEY=",
            "資料/標註 表.CSV": "a,b",
            "exports/gold_label.json": "{}",
            "tests/golden/gold_label.json": "{}",
            "tests/fixtures/own.pdf": "pdf",
            "papers/外部 論文.pdf": "pdf",
            "notes/聯絡 人.txt": MAIL,
            "notes/test-domain.txt": TEST_MAIL,
        },
    )
    # 之後改過、刪掉、改名：仍然列第一次出現的 commit。
    _git(repo, "rm", "-q", "--", ".env")
    _git(repo, "mv", "papers/外部 論文.pdf", "papers/renamed.pdf")
    second = _commit(repo, {"exports/gold_label.json": "{1}"})
    # 沒有合併的分支上的檔；從另一個分支合併進來的檔；合併的 commit 裡才加進來的檔。
    _git(repo, "checkout", "-q", "-b", "unmerged")
    unmerged = _commit(repo, {"data/unmerged.sqlite": "db", "notes/unmerged.txt": MAIL})
    _git(repo, "checkout", "-q", "-b", "side", "HEAD~1")
    side = _commit(repo, {"shots/side.PNG": "png", "notes/side.txt": MAIL})
    _git(repo, "checkout", "-q", "main")
    _git(repo, "merge", "-q", "--no-ff", "--no-commit", "side")
    merge = _commit(repo, {"backup.dump": "dump"})

    result = _run("bash", str(repo / "deploy" / SCRIPT.name), cwd=repo.parent)

    assert result.returncode == 0, result.stderr
    assert _sections(result.stdout) == {
        ".env": (2, [f"  {first}  .env", f"  {first}  deploy/.env.radar"]),
        "試算表與 CSV": (1, [f"  {first}  資料/標註 表.CSV"]),
        "資料庫的傾印檔、資料庫檔與 SQL": (
            2,
            [f"  {unmerged}  data/unmerged.sqlite", f"  {merge}  backup.dump"],
        ),
        "金標準標註 gold_label": (1, [f"  {first}  exports/gold_label.json"]),
        "圖片與影片": (1, [f"  {side}  shots/side.PNG"]),
        "PDF": (
            3,
            [
                f"  {first}  papers/外部 論文.pdf　← 不在 tests/fixtures/",
                f"  {first}  tests/fixtures/own.pdf",
                f"  {second}  papers/renamed.pdf　← 不在 tests/fixtures/",
            ],
        ),
        "看起來像信箱的字串": (
            3,
            [
                f"  {first}  notes/聯絡 人.txt",
                f"  {unmerged}  notes/unmerged.txt",
                f"  {side}  notes/side.txt",
            ],
        ),
    }
    printed = result.stdout + result.stderr
    assert CONTENT not in printed
    assert MAILBOX not in printed
    assert "history-check.org" not in printed
    # 找信箱最久：先說一聲，才不會以為當掉了。
    assert "正在找看起來像信箱的字串" in result.stderr


def test_name_variants_are_listed(repo: Path) -> None:
    env = [".env-prod", ".env_backup", ".envrc", "trial.env.local"]
    dumps = [
        "20260101-full.radar-backup.age",
        "a.sql.age",
        "b.dump.bz2",
        "b.sql.tar.gz",
        "c.pgsql",
        "d.sql.lz4",
        "e.db.7z",
    ]
    media = ["f.heif", "g.mpg", "h.mpeg", "i.wmv"]
    # 大小寫不同的資料夾不是 tests/fixtures/。
    pdf = "Tests/Fixtures/own.pdf"
    others = [".env.example", ".environment", "trial.env-local.sample", "notes.tar.gz", "page.md"]
    commit = _commit(repo, dict.fromkeys([*env, *dumps, *media, pdf, *others], "text"))

    result = _run("bash", str(repo / "deploy" / SCRIPT.name), cwd=repo)

    assert result.returncode == 0, result.stderr
    sections = _sections(result.stdout)
    listed = {name: sorted(lines) for name, (_, lines) in sections.items() if lines}
    assert listed == {
        ".env": [f"  {commit}  {name}" for name in sorted(env)],
        "資料庫的傾印檔、資料庫檔與 SQL": [f"  {commit}  {name}" for name in sorted(dumps)],
        "圖片與影片": [f"  {commit}  {name}" for name in sorted(media)],
        "PDF": [f"  {commit}  {pdf}　← 不在 tests/fixtures/"],
    }


def test_mail_in_a_path_that_cannot_be_matched_is_still_counted(repo: Path) -> None:
    commit = _commit(repo, {"notes/換\n行.txt": MAIL, "notes/plain.txt": MAIL})

    result = _run("bash", str(repo / "deploy" / SCRIPT.name), cwd=repo)

    assert result.returncode == 0, result.stderr
    assert _sections(result.stdout)["看起來像信箱的字串"] == (
        2,
        [f"  {commit}  notes/plain.txt", "  ????????????  行.txt"],
    )


@pytest.mark.parametrize("command", ["for-each-ref", "rev-list", "log"])
def test_a_failing_git_command_stops_before_any_result(
    repo: Path, tmp_path: Path, command: str
) -> None:
    _commit(repo, {".env": "KEY=1"})
    # 假的 git：這一個指令照樣印出結果，最後才失敗（只列到一半的樣子）；其他的照常。
    tools = tmp_path / "tools"
    tools.mkdir()
    fake = tools / "git"
    fake.write_text(
        f"""#!/bin/sh
"{shutil.which("git")}" "$@" || exit
for word in "$@"; do
  if [ "$word" = {command} ]; then exit 3; fi
done
""",
        encoding="utf-8",
    )
    fake.chmod(0o755)

    result = _run("bash", str(repo / "deploy" / SCRIPT.name), cwd=repo, tools=tools)

    assert result.returncode != 0
    assert result.stdout == ""


def test_a_repo_without_branches_is_refused(repo: Path) -> None:
    result = _run("bash", str(repo / "deploy" / SCRIPT.name), cwd=repo)

    assert result.returncode == 1
    assert result.stdout == ""
    assert "沒有任何分支或 tag" in result.stderr


def test_nothing_found_prints_zero_for_every_kind(repo: Path) -> None:
    _commit(repo, {"readme.txt": "text"})

    result = _run("bash", str(repo / "deploy" / SCRIPT.name), cwd=repo)

    assert result.returncode == 0, result.stderr
    sections = _sections(result.stdout)
    assert len(sections) == 7
    assert set(map(str, sections.values())) == {"(0, [])"}


def test_partial_history_is_refused(repo: Path, tmp_path: Path) -> None:
    _commit(repo, {".env": "KEY=1"})
    _git(repo, "add", "--", "deploy")
    _commit(repo, {"readme.txt": "text"})
    _git(tmp_path, "clone", "-q", "--depth", "1", repo.as_uri(), str(tmp_path / "shallow"))

    result = _run("bash", str(tmp_path / "shallow" / "deploy" / SCRIPT.name), cwd=tmp_path)

    assert result.returncode == 1
    assert result.stdout == ""
    assert "git fetch --unshallow" in result.stderr
