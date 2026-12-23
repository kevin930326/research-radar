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


def _run(*args: str, cwd: Path, clock: int = 0) -> subprocess.CompletedProcess[str]:
    # 不讀執行的人自己的 git 設定；提交者寫死成測試的。
    env = {
        "PATH": os.environ["PATH"],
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
