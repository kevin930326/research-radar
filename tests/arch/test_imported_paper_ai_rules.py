"""上傳的新論文馬上做 AI 的架構規則（Story 6.4c、ADR-0015「2026-12-18 補」）：

1. worker 的 `process_imported_paper` 工作把 `final_attempt=is_final_attempt()` 傳給服務：漏傳就是
   預設值真，暫時性失敗第一次就停下、不重試。
2. worker 的 `match_upload` 工作組 `MatchSetup` 時帶 `enqueue=parts.enqueue`：漏帶就是預設值
   None，上傳的新論文永遠等每週更新。
3. `PROCESS_IMPORTED_PAPER` 只在定義它的 `radar/domain/jobs.py`、排入它的
   `radar/services/uploads.py`（`match_upload`）與登記它的 `radar/entrypoints/worker/tasks.py`
   出現：別的路（例如之後的手填書目）不能排它。
4. `radar/services/imported_paper_ai.py` 不讀上傳項目從 PDF 讀出的欄位（`doi`、`title`、
   `page_count`、`original_filename`、`sha256`）：送模型的輸入只從論文的資料列推（閘門），PDF 讀出的
   東西不送外部。

每條都另外拿故意寫錯的原始碼證明抓得到。
"""

import ast
from collections.abc import Mapping
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
RADAR = ROOT / "radar"
TASKS = "radar/entrypoints/worker/tasks.py"
SERVICE = "radar/services/imported_paper_ai.py"
JOB_HOMES = frozenset({"radar/domain/jobs.py", "radar/services/uploads.py", TASKS})
PDF_FIELDS = frozenset({"doi", "title", "page_count", "original_filename", "sha256"})


def _sources() -> dict[str, str]:
    return {
        path.relative_to(ROOT).as_posix(): path.read_text(encoding="utf-8")
        for path in sorted(RADAR.rglob("*.py"))
    }


def _calls(source: str, name: str) -> list[ast.Call]:
    return [
        node
        for node in ast.walk(ast.parse(source))
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == name
    ]


def final_attempt_problems(source: str) -> list[str]:
    calls = _calls(source, "process_imported_paper")
    if not calls:
        return ["沒有呼叫 process_imported_paper"]
    problems: list[str] = []
    for call in calls:
        passed = [k.value for k in call.keywords if k.arg == "final_attempt"]
        if not (
            len(passed) == 1
            and isinstance(passed[0], ast.Call)
            and isinstance(passed[0].func, ast.Name)
            and passed[0].func.id == "is_final_attempt"
        ):
            problems.append(f"第 {call.lineno} 行沒有帶 final_attempt=is_final_attempt()")
    return problems


def enqueue_problems(source: str) -> list[str]:
    calls = _calls(source, "MatchSetup")
    if not calls:
        return ["沒有組 MatchSetup"]
    problems: list[str] = []
    for call in calls:
        passed = [k.value for k in call.keywords if k.arg == "enqueue"]
        if not (
            len(passed) == 1
            and isinstance(passed[0], ast.Attribute)
            and passed[0].attr == "enqueue"
            and isinstance(passed[0].value, ast.Name)
            and passed[0].value.id == "parts"
        ):
            problems.append(f"第 {call.lineno} 行沒有帶 enqueue=parts.enqueue")
    return problems


def job_use_problems(sources: Mapping[str, str]) -> list[str]:
    problems: list[str] = []
    for relative, source in sorted(sources.items()):
        if relative in JOB_HOMES:
            continue
        for node in ast.walk(ast.parse(source)):
            if (isinstance(node, ast.Name) and node.id == "PROCESS_IMPORTED_PAPER") or (
                isinstance(node, ast.Attribute) and node.attr == "PROCESS_IMPORTED_PAPER"
            ):
                problems.append(f"{relative}：第 {node.lineno} 行用了 PROCESS_IMPORTED_PAPER")
            elif isinstance(node, ast.alias) and node.name == "PROCESS_IMPORTED_PAPER":
                problems.append(f"{relative}：import 了 PROCESS_IMPORTED_PAPER")
    return problems


def pdf_field_problems(source: str) -> list[str]:
    return [
        f"第 {node.lineno} 行讀了 .{node.attr}"
        for node in ast.walk(ast.parse(source))
        if isinstance(node, ast.Attribute) and node.attr in PDF_FIELDS
    ]


def test_the_ai_job_tells_the_service_whether_it_is_the_last_attempt() -> None:
    assert final_attempt_problems(_sources()[TASKS]) == []


def test_the_final_attempt_check_catches_a_missing_or_fixed_value() -> None:
    assert final_attempt_problems("def job(i):\n    process_imported_paper(a, i)\n") == [
        "第 2 行沒有帶 final_attempt=is_final_attempt()"
    ]
    assert final_attempt_problems(
        "def job(i):\n    process_imported_paper(a, i, final_attempt=False)\n"
    ) == ["第 2 行沒有帶 final_attempt=is_final_attempt()"]
    assert final_attempt_problems("x = 1\n") == ["沒有呼叫 process_imported_paper"]


def test_the_match_job_hands_the_queue_to_the_service() -> None:
    assert enqueue_problems(_sources()[TASKS]) == []


def test_the_enqueue_check_catches_a_missing_or_other_value() -> None:
    assert enqueue_problems("MatchSetup(config=c)\n") == ["第 1 行沒有帶 enqueue=parts.enqueue"]
    assert enqueue_problems("MatchSetup(config=c, enqueue=None)\n") == [
        "第 1 行沒有帶 enqueue=parts.enqueue"
    ]
    assert enqueue_problems("x = 1\n") == ["沒有組 MatchSetup"]


def test_only_the_match_path_queues_the_ai_job() -> None:
    assert job_use_problems(_sources()) == []


def test_the_job_use_check_catches_other_modules() -> None:
    elsewhere = {
        "radar/services/manual.py": (
            "from radar.domain.jobs import PROCESS_IMPORTED_PAPER\n"
            "def f(q, i):\n    q(PROCESS_IMPORTED_PAPER, {'upload_item_id': i})\n"
        ),
        "radar/services/other.py": "import radar.domain.jobs as j\nx = j.PROCESS_IMPORTED_PAPER\n",
    }
    assert job_use_problems(elsewhere) == [
        "radar/services/manual.py：import 了 PROCESS_IMPORTED_PAPER",
        "radar/services/manual.py：第 3 行用了 PROCESS_IMPORTED_PAPER",
        "radar/services/other.py：第 2 行用了 PROCESS_IMPORTED_PAPER",
    ]


def test_the_ai_service_reads_nothing_the_pdf_gave() -> None:
    assert pdf_field_problems(_sources()[SERVICE]) == []


def test_the_pdf_field_check_catches_each_field() -> None:
    source = "def f(item):\n" + "".join(f"    x = item.{name}\n" for name in sorted(PDF_FIELDS))
    assert len(pdf_field_problems(source)) == len(PDF_FIELDS)
