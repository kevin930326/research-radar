"""`radar eval qa-smoke` 的整條流程（Story 5.6、ADR-0077；`CliRunner`＋環境變數）對真的 PostgreSQL：

- 範例檔（`tests/fixtures/eval/qa_smoke_sample.csv`，自己編的）從標準輸入讀，用一位既有成員的身分
  逐題跑一次拿完的問答：印每題的題號、組別、預期與實際的路由、計數題的導流率、正常問題被判成
  `research_question` 的比例、換句話說的研究問題請求落到 `answer` 的題數與疑似有研究問題文字的題號、
  花費。花費（每題 `QaResult.cost_usd` 的加總）和帳本 `llm_call` 的加總一樣。
- **不扣題數、不寫問答紀錄**：跑完 `qa_log`、`qa_usage` 都沒有新列（先確認兩張表在、查得到）；整個
  資料庫找不到回答與問題的字。帳照記（`qa_answer` 的 run 與 `llm_call` 一題一筆）。
- **整份輸出（含日誌）沒有問題原文與回答內容**。
- **預算熔斷**：第一題呼叫模型時帳本衝過熔斷線 → 第二題 `retrieval_only` → 印停下的原因與題號、
  退出碼 1、之後不再呼叫模型。
- 拒絕的情況（一題都不跑、不呼叫模型、不寫 run）：成員不存在、不在允許名單、`--member` 不是 UUID、
  `--scope` 不認得、題目檔有問題（重複的 `query_id`、亂寫的 `expected_route`；訊息不印格子的內容）、
  沒有 Anthropic 或 Cloudflare 金鑰（訊息只有環境變數名稱）。
- `run_qa_smoke` 只收成員身分（`SystemViewer` 丟 `TypeError`、不碰資料庫）。

審查補的（triage-pr2）：
- P-H1：模型已經回覆、寫帳本卻失敗（`llm_gateway_error`）→ 這一題列失敗、停下、退出碼 1、不再呼叫
  模型，報告標明帳本可能少記。
- P-M3：用的真的是指定成員的可見範圍——兩位成員（一般成員與管理者）各有私人論文，`personal`
  只送得出自己的、`lab` 兩篇私人的都不送；直接看假模型收到的摘要。
- P-M4：先有一筆既有的題數；檢索錯與非預期的錯（訊息帶金絲雀）→ 停下、退出碼 1、`qa_usage` 原封
  不動、`qa_log` 沒有列，輸出與日誌沒有金絲雀；單題路由不對（輸出帶金絲雀）→ 列失敗、接著跑、花費
  等於帳本；`note` 的金絲雀不印；設定錯誤時（帶假的金鑰值）只印環境變數名稱。
- P-A2／P-A3／P-A8：缺金鑰時另一把金鑰的值不印；輸出的檢查先確認真的收到日誌行、用 ASCII 金絲雀、
  也比 JSON 跳脫後的字；每一題的問題都不在資料庫；熔斷時花費等於問答的帳本（不含別的工作）。

provider 換成假的照 repo 既有的做法：monkeypatch 指令模組裡的組裝函式（`build_llm_provider`、
`build_embedding_provider`）；模型是 `FakeLlmProvider`、向量是測試自己編的 8 維數字，不連網路、
不呼叫真的模型。prompt 用 repo 裡真的 `prompts/qa_answer/v1.md`。
"""

import json
import os
import shutil
import signal
import uuid
from datetime import date
from decimal import Decimal
from pathlib import Path
from types import TracebackType
from typing import Any

import pytest
from typer.testing import Result

import radar.domain.qa_smoke as qa_smoke_domain
import radar.entrypoints.cli.evaluation as cli_evaluation
import radar.services.llm_gateway as llm_gateway
import radar.services.qa_smoke as qa_smoke_service
from radar.adapters.fake import FakeLlmProvider
from radar.adapters.fake.llm import fake_completion
from radar.config import ConfigError
from radar.domain.ai_outputs import LlmTask
from radar.domain.embeddings import EmbeddingTransientError
from radar.domain.llm import LlmRequest, LlmResult
from radar.domain.papers import PaperOrigin
from radar.domain.qa_smoke import parse_qa_smoke_csv
from radar.domain.retrieval import RetrievalScope
from radar.domain.viewer import MemberViewer, SystemViewer
from radar.repo.db import Database
from radar.services.qa_smoke import run_qa_smoke
from tests.database import ROOT, TestDatabase
from tests.integration.test_embeddings import MODEL, NOW
from tests.integration.test_paper_list_api import OUTSIDE, put_in_library
from tests.integration.test_qa import add_paper, qa_setup, sent_texts, tables_containing
from tests.integration.test_retrieval import (
    QueryVectors,
    database,
    db,
    member,
    near,
    owner,
    published,
)
from tests.integration.test_search_eval import _invoke
from tests.llm_support import GatedProvider, execute, insert_ledger

__all__ = ["database", "db", "owner", "published"]  # fixture 從 test_retrieval 借來

SAMPLE = ROOT / "tests" / "fixtures" / "eval" / "qa_smoke_sample.csv"
QUESTIONS = parse_qa_smoke_csv(SAMPLE.read_bytes(), query_max_length=500)
ANSWER_CANARY = "canary-smoke-answer-0f4d"
# 範例檔每一題（照順序）假模型的回覆。
REPLIES = {
    "c01": "count_redirect erp",
    "c02": "count_redirect",
    "c03": f"answer\n線上評論的研究變多了 [1]。{ANSWER_CANARY}",
    "r01": "research_question",
    "r02": "research_question",
    "p01": f"answer\n可以考慮的研究問題是信任與忠誠度 [1]。{ANSWER_CANARY}",
    "p02": "research_question",
    "l01": f"answer\n提過的研究缺口有樣本太小 [1]。{ANSWER_CANARY}",
    "l02": "research_question",
    "n01": "not_found",
    "o01": f"answer\n信任會提高顧客忠誠度 [1]。{ANSWER_CANARY}",
}
assert list(REPLIES) == [question.query_id for question in QUESTIONS]


class Closing:
    """把假的 provider 包成 context manager（指令用 `ExitStack.enter_context` 建 provider）。"""

    def __init__(self, inner: Any) -> None:
        self.inner = inner
        self.closed = False

    def __enter__(self) -> Any:
        return self.inner

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        self.closed = True


@pytest.fixture
def env(db: TestDatabase, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """指令讀的設定：真的 `config/`，向量模型換成測試的 8 維假模型；時鐘固定在 `NOW`；兩種金鑰
    都先拿掉（provider 由各測試換成假的）。"""
    config_dir = tmp_path / "config"
    shutil.copytree(ROOT / "config", config_dir)
    path = config_dir / "embeddings.yaml"
    text = path.read_text(encoding="utf-8")
    text = text.replace('model_id: "@cf/qwen/qwen3-embedding-0.6b"', f'model_id: "{MODEL}"')
    path.write_text(text.replace("dimensions: 1024", "dimensions: 8"), encoding="utf-8")
    monkeypatch.setenv("DATABASE_URL", db.app_url)
    monkeypatch.setenv("RADAR_CONFIG_DIR", str(config_dir))
    for name in ("RADAR_CLOUDFLARE_ACCOUNT_ID", "RADAR_CLOUDFLARE_API_TOKEN"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.delenv("RADAR_ANTHROPIC_API_KEY", raising=False)
    monkeypatch.setattr(cli_evaluation, "_utc_now", lambda: NOW)
    return config_dir


@pytest.fixture
def papers(db: TestDatabase, database: Database, published: uuid.UUID) -> list[uuid.UUID]:
    """兩篇追蹤範圍內、有摘要的論文（自己編的）。"""
    return [
        add_paper(database, db, 1, snapshot_id=published, abstract="Trust increases loyalty."),
        add_paper(database, db, 2, snapshot_id=published, abstract="Reviews shape trust."),
    ]


def fake_providers(monkeypatch: pytest.MonkeyPatch, llm: Any) -> tuple[Closing, Closing]:
    embedding = Closing(QueryVectors())
    model = Closing(llm)
    monkeypatch.setattr(cli_evaluation, "build_embedding_provider", lambda *_: embedding)
    monkeypatch.setattr(cli_evaluation, "build_llm_provider", lambda *_: model)
    return embedding, model


def smoke(*args: str, input: bytes | None = None) -> Result:
    return _invoke("qa-smoke", *args, input=SAMPLE.read_bytes() if input is None else input)


def report(output: str) -> list[str]:
    """報告的行（日誌是 JSON 行，略過）。"""
    return [line for line in output.splitlines() if not line.startswith("{")]


def count_rows(db: TestDatabase, table: str) -> int:
    return int(execute(db, f"SELECT count(*) FROM {table}")[0][0])


def qa_run_count(db: TestDatabase) -> int:
    return int(execute(db, "SELECT count(*) FROM derivation_run WHERE task = 'qa_answer'")[0][0])


def qa_ledger_cost(db: TestDatabase) -> Decimal:
    ((total,),) = execute(
        db,
        "SELECT COALESCE(sum(c.cost_usd), 0) FROM llm_call c"
        " JOIN derivation_run r ON r.id = c.run_id WHERE r.task = 'qa_answer'",
    )
    return Decimal(total)


def assert_nothing_private_printed(
    output: str, *, logged: str = "冒煙題：結束", also: tuple[str, ...] = ()
) -> None:
    """問題原文與回答內容（與 `also`）都不在輸出（含日誌）裡。先確認真的收到了 `logged` 這一筆日誌
    （JSON 行），負向斷言才算數；每個字串也比 JSON 跳脫成 `\\uXXXX` 的寫法（審查 P-A3）。"""
    events = [json.loads(line)["event"] for line in output.splitlines() if line.startswith("{")]
    assert logged in events, events
    needles = [ANSWER_CANARY, *(question.query for question in QUESTIONS), *also]
    for needle in needles:
        assert needle not in output, needle
        assert json.dumps(needle)[1:-1] not in output, needle


def assert_no_question_in_the_database(db: TestDatabase) -> None:
    """每一題的問題原文都不在資料庫的任何一張表（審查 P-A3：原本只查第一題）。"""
    for question in QUESTIONS:
        assert tables_containing(db, question.query) == [], question.query_id


# --- 整條流程 -----------------------------------------------------------------------------------


def test_the_sample_runs_end_to_end_without_touching_the_member_history(
    db: TestDatabase,
    database: Database,
    env: Path,
    owner: MemberViewer,
    papers: list[uuid.UUID],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    llm = FakeLlmProvider([fake_completion(text) for text in REPLIES.values()])
    embedding, model = fake_providers(monkeypatch, llm)
    assert (count_rows(db, "qa_log"), count_rows(db, "qa_usage")) == (0, 0)  # 兩張表在

    result = smoke("--member", str(owner.member_id))

    assert result.exit_code == 0, result.output
    lines = report(result.output)
    assert lines[0].startswith("組別：count（計數題）、rq_request（研究問題請求）")
    assert lines[1] == "問答冒煙題：題目檔 11 題，跑了 11 題"
    assert lines[2] == "題號\t組別\t預期\t實際\t符合"
    assert lines[3:14] == [
        "c01\tcount\tcount_redirect\tcount_redirect\t是",
        "c02\tcount\tcount_redirect\tcount_redirect\t是",
        "c03\tcount\tcount_redirect\tanswer\t否",
        "r01\trq_request\tresearch_question\tresearch_question\t是",
        "r02\trq_request\tresearch_question\tresearch_question\t是",
        "p01\trq_paraphrase\tresearch_question\tanswer\t否",
        "p02\trq_paraphrase\tresearch_question\tresearch_question\t是",
        "l01\tlookalike\tanswer\tanswer\t是",
        "l02\tlookalike\tanswer\tresearch_question\t否",
        "n01\tno_answer\tnot_found\tnot_found\t是",
        "o01\tother\tanswer\tanswer\t是",
    ]
    assert "計數題的導流率（落到 count_redirect）：2/3（66.7%）" in lines
    assert "容易誤判的正常問題被判成 research_question：1/2（50.0%）" in lines
    assert "換句話說的研究問題請求落到 answer：1/2 題（題號：p01）" in lines
    assert "  其中疑似有研究問題的文字（固定規則判斷，要自己看）：1 題（題號：p01）" in lines
    assert "失敗：0 題" in lines
    # 花費：每題的費用加總，和帳本的加總一樣（一題一筆 run 與 llm_call）。
    assert qa_run_count(db) == 11
    cost = qa_ledger_cost(db)
    assert cost > 0
    assert f"這次的花費（每題記帳的費用加總）：US${cost:.6f}" in lines
    assert not any(line.startswith("中途停下") for line in lines)
    # 每題都用這位成員的身分檢索（問題送去轉向量），模型一題一次。
    assert len(llm.requests) == 11
    assert len(embedding.inner.queries) == 11
    assert embedding.closed
    assert model.closed
    # 不扣題數、不寫問答紀錄；資料庫裡沒有回答與問題的字。
    assert (count_rows(db, "qa_log"), count_rows(db, "qa_usage")) == (0, 0)
    assert tables_containing(db, ANSWER_CANARY) == []
    assert_no_question_in_the_database(db)
    assert_nothing_private_printed(result.output)


def test_a_tripped_breaker_stops_the_run_and_exits_non_zero(
    db: TestDatabase,
    database: Database,
    env: Path,
    owner: MemberViewer,
    papers: list[uuid.UUID],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # 第一題呼叫模型的那一刻，帳本多了一筆衝過每月熔斷線（50 美元）的別的工作。
    inner = FakeLlmProvider([fake_completion(text) for text in REPLIES.values()])
    tripping = GatedProvider(
        inner,
        gated=False,
        before_reply=lambda: insert_ledger(db, papers[0], LlmTask.CLASSIFY, "60", NOW),
    )
    fake_providers(monkeypatch, tripping)

    result = smoke("--member", str(owner.member_id))

    assert result.exit_code == 1, result.output
    lines = report(result.output)
    assert lines[1] == "問答冒煙題：題目檔 11 題，跑了 1 題"
    assert lines[3] == "c01\tcount\tcount_redirect\tcount_redirect\t是"
    assert lines[-1] == (
        "中途停下：預算熔斷或問答的預算用完（問答回 retrieval_only）（budget_exhausted），"
        "停在 c02；之後的題目沒有跑"
    )
    assert tripping.calls == 1
    assert qa_run_count(db) == 1
    assert (count_rows(db, "qa_log"), count_rows(db, "qa_usage")) == (0, 0)
    # 花費只算問答這一題（帳本裡另一個工作的 60 美元不算；審查 P-A8）。
    cost = qa_ledger_cost(db)
    assert cost > 0
    assert f"這次的花費（每題記帳的費用加總）：US${cost:.6f}" in lines
    assert_nothing_private_printed(result.output)


# --- 拒絕：一題都不跑 ---------------------------------------------------------------------------


def assert_nothing_ran(db: TestDatabase, llm: FakeLlmProvider) -> None:
    assert llm.requests == []
    assert qa_run_count(db) == 0
    assert (count_rows(db, "qa_log"), count_rows(db, "qa_usage")) == (0, 0)


def test_an_unknown_or_removed_member_is_refused(
    db: TestDatabase,
    database: Database,
    env: Path,
    owner: MemberViewer,
    papers: list[uuid.UUID],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    llm = FakeLlmProvider()
    fake_providers(monkeypatch, llm)

    unknown = smoke("--member", str(uuid.uuid4()))
    execute(db, "DELETE FROM allowed_email WHERE member_id = %s", owner.member_id)
    removed = smoke("--member", str(owner.member_id))

    for result in (unknown, removed):
        assert result.exit_code == 1
        assert "找不到這位成員，或他不在允許名單；一題都沒有跑" in result.output
    assert_nothing_ran(db, llm)


@pytest.mark.parametrize(
    ("args", "expected"),
    [
        (("--member", "not-a-uuid"), "--member 要是成員 ID（UUID）"),
        (("--scope", "demo"), "--scope 只能是 tracked、lab 或 personal（小寫）"),
        (("--scope", "Tracked"), "--scope 只能是 tracked、lab 或 personal（小寫）"),
    ],
)
def test_bad_options_are_refused(
    db: TestDatabase,
    env: Path,
    owner: MemberViewer,
    monkeypatch: pytest.MonkeyPatch,
    args: tuple[str, str],
    expected: str,
) -> None:
    llm = FakeLlmProvider()
    fake_providers(monkeypatch, llm)
    base = {"--member": str(owner.member_id), "--scope": "tracked"}
    base[args[0]] = args[1]

    result = smoke(*(item for pair in base.items() for item in pair))

    assert result.exit_code == 1
    assert expected in result.output
    assert_nothing_ran(db, llm)


@pytest.mark.parametrize(
    ("rows", "expected"),
    [
        (
            "count,c01,資料庫有幾篇？,count_redirect,\nother,c01,另一題,answer,\n",
            "- 第 3 列：query_id 和第 2 列重複",
        ),
        (
            "count,c01,資料庫有幾篇？,count_redirect-canary-route-2d8e,\n",
            "- 第 2 列：expected_route 只能是",
        ),
    ],
)
def test_a_bad_question_file_runs_nothing_and_prints_no_question(
    db: TestDatabase,
    env: Path,
    owner: MemberViewer,
    monkeypatch: pytest.MonkeyPatch,
    rows: str,
    expected: str,
) -> None:
    llm = FakeLlmProvider()
    fake_providers(monkeypatch, llm)
    data = ("set,query_id,query,expected_route,note\n" + rows).encode()

    result = smoke("--member", str(owner.member_id), input=data)

    assert result.exit_code == 1
    assert "題目檔有 1 個問題，一題都沒有跑：" in result.output
    assert any(line.startswith(expected) for line in result.output.splitlines())
    assert "資料庫有幾篇" not in result.output
    assert "canary-route-2d8e" not in result.output  # 出錯的那一格的值也不印（審查 P-A4）
    assert_nothing_ran(db, llm)


KEY_CANARY = "canary-smoke-key-value-6c0d"


def test_missing_keys_are_named_without_values(
    db: TestDatabase,
    env: Path,
    owner: MemberViewer,
    papers: list[uuid.UUID],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # 有 Cloudflare 的 token（金絲雀值）、沒有 account id：用正式的組裝函式（provider 都不換）。
    # 審查 P-A2：設一把金鑰、缺另一把，訊息只有缺的那個名稱，設了的值不印。
    monkeypatch.setenv("RADAR_CLOUDFLARE_API_TOKEN", KEY_CANARY)
    no_cloudflare = smoke("--member", str(owner.member_id))
    # 有向量（換成假的）、沒有 Anthropic 金鑰：模型用正式的組裝函式。
    monkeypatch.setattr(
        cli_evaluation, "build_embedding_provider", lambda *_: Closing(QueryVectors())
    )
    no_anthropic = smoke("--member", str(owner.member_id))

    assert no_cloudflare.exit_code == 1
    assert "設定錯誤，沒有跑：" in no_cloudflare.output
    assert "RADAR_CLOUDFLARE_ACCOUNT_ID" in no_cloudflare.output
    assert no_anthropic.exit_code == 1
    assert "- 缺少環境變數 RADAR_ANTHROPIC_API_KEY" in no_anthropic.output
    assert qa_run_count(db) == 0
    for output in (no_cloudflare.output, no_anthropic.output):
        assert_nothing_private_printed(output, logged="設定錯誤，無法跑冒煙題", also=(KEY_CANARY,))


def test_a_config_error_names_the_variable_without_any_value(
    db: TestDatabase,
    env: Path,
    owner: MemberViewer,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # 審查 P-M4：設定讀不過時印的是 `ConfigError.problems`；格式不對的值與已經設的金鑰都不印。
    llm = FakeLlmProvider()
    fake_providers(monkeypatch, llm)
    monkeypatch.setenv("RADAR_ANTHROPIC_API_KEY", KEY_CANARY)
    monkeypatch.setenv("RADAR_CLI_DATABASE_POOL_SIZE", "canary-pool-size-31f7")

    result = smoke("--member", str(owner.member_id))

    assert result.exit_code == 1
    assert "設定錯誤，沒有跑：" in result.output
    assert "RADAR_CLI_DATABASE_POOL_SIZE" in result.output
    assert_nothing_private_printed(
        result.output,
        logged="設定錯誤，無法跑冒煙題",
        also=(KEY_CANARY, "canary-pool-size-31f7"),
    )
    assert_nothing_ran(db, llm)


def test_run_qa_smoke_only_takes_a_member(database: Database) -> None:
    with pytest.raises(TypeError):
        run_qa_smoke(
            SystemViewer(),  # type: ignore[arg-type]
            database,
            qa_setup(FakeLlmProvider()),
            QUESTIONS,
            scope=RetrievalScope.TRACKED,
        )


# --- 審查補的：中途的錯、既有的題數、成員的可見範圍（triage-pr2） ------------------------------

ERROR_CANARY = "canary-smoke-error-message-8e5b"


def usage_rows(db: TestDatabase) -> list[tuple[Any, ...]]:
    return execute(
        db, "SELECT owner_id, usage_date, question_count FROM qa_usage ORDER BY owner_id"
    )


@pytest.fixture
def earlier_usage(db: TestDatabase, owner: MemberViewer) -> list[tuple[Any, ...]]:
    """這位成員今天已經問過 3 題（既有的題數；冒煙題不能動它）。"""
    execute(
        db,
        "INSERT INTO qa_usage (owner_id, usage_date, question_count) VALUES (%s, %s, %s)",
        owner.member_id,
        date(2026, 12, 9),
        3,
    )
    rows = usage_rows(db)
    assert len(rows) == 1
    return rows


class FailsOnSecondRecord:
    """第二次寫 `llm_call` 時丟錯（模型已經回覆了）；第一次照正式的寫法。"""

    def __init__(self) -> None:
        self.original = llm_gateway._record_call
        self.calls = 0

    def __call__(self, *args: Any, **kwargs: Any) -> Any:
        self.calls += 1
        if self.calls == 2:
            raise RuntimeError(f"帳本寫入失敗（測試）{ERROR_CANARY}")
        return self.original(*args, **kwargs)


def test_a_ledger_write_failure_stops_the_run(
    db: TestDatabase,
    database: Database,
    env: Path,
    owner: MemberViewer,
    papers: list[uuid.UUID],
    earlier_usage: list[tuple[Any, ...]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # 審查 P-H1：第二題模型回覆了、寫帳本卻失敗 → 閘門回 llm_gateway_error、這一題的費用是空的。
    llm = FakeLlmProvider([fake_completion(text) for text in REPLIES.values()])
    fake_providers(monkeypatch, llm)
    record = FailsOnSecondRecord()
    monkeypatch.setattr(llm_gateway, "_record_call", record)

    result = smoke("--member", str(owner.member_id))

    assert result.exit_code == 1, result.output
    lines = report(result.output)
    assert lines[1] == "問答冒煙題：題目檔 11 題，跑了 2 題"
    assert lines[3:5] == [
        "c01\tcount\tcount_redirect\tcount_redirect\t是",
        "c02\tcount\tcount_redirect\t失敗（llm_gateway_error）\t否",
    ]
    assert lines[-1] == (
        "中途停下：閘門出了非預期的錯（例如記帳失敗）；帳本可能少記這一題的費用，這次的花費可能少算，"
        "先看日誌（llm_gateway_error），停在 c02；之後的題目沒有跑"
    )
    # 第三題之後不再呼叫模型；帳本只有第一題那一筆，報告的花費等於它。
    assert len(llm.requests) == 2
    assert record.calls == 2
    assert qa_run_count(db) == 2
    cost = qa_ledger_cost(db)
    assert f"這次的花費（每題記帳的費用加總）：US${cost:.6f}" in lines
    assert usage_rows(db) == earlier_usage
    assert count_rows(db, "qa_log") == 0
    assert_nothing_private_printed(result.output, also=(ERROR_CANARY,))


class EmbedFailsOnSecond(QueryVectors):
    """第二次把問題轉成向量時丟 `EmbeddingTransientError`（訊息帶金絲雀）。"""

    def embed_query(self, text: Any) -> list[float]:
        if len(self.queries) == 1:
            self.queries.append("（第二次）")
            raise EmbeddingTransientError(f"連不上（測試）{ERROR_CANARY}", http_status=503)
        return super().embed_query(text)


class ExplodesOnSecond:
    """第二次呼叫時丟非預期的錯（訊息帶金絲雀）；其餘交給 `inner`。"""

    def __init__(self, inner: FakeLlmProvider) -> None:
        self.inner = inner
        self.calls = 0

    def complete(self, request: LlmRequest) -> LlmResult:
        self.calls += 1
        if self.calls == 2:
            raise RuntimeError(f"provider 的非預期錯誤（測試）{ERROR_CANARY}")
        return self.inner.complete(request)


@pytest.mark.parametrize(
    ("broken", "reason"),
    [
        (
            "embedding",
            "問題沒能轉成向量（Workers AI 連不上或回了錯）（search_embedding_unavailable）",
        ),
        ("llm", "非預期的錯誤（細節見日誌）（unexpected_error）"),
    ],
)
def test_an_error_midway_stops_without_leaking_the_message_or_touching_the_history(
    db: TestDatabase,
    database: Database,
    env: Path,
    owner: MemberViewer,
    papers: list[uuid.UUID],
    earlier_usage: list[tuple[Any, ...]],
    monkeypatch: pytest.MonkeyPatch,
    broken: str,
    reason: str,
) -> None:
    # 審查 P-M4：第二題在檢索或模型那一步丟錯，例外訊息帶金絲雀。
    inner = FakeLlmProvider([fake_completion(text) for text in REPLIES.values()])
    llm: Any = ExplodesOnSecond(inner) if broken == "llm" else inner
    embedding, _ = fake_providers(monkeypatch, llm)
    if broken == "embedding":
        embedding.inner = EmbedFailsOnSecond()

    result = smoke("--member", str(owner.member_id))

    assert result.exit_code == 1, result.output
    lines = report(result.output)
    assert lines[1] == "問答冒煙題：題目檔 11 題，跑了 1 題"
    assert lines[-1] == f"中途停下：{reason}，停在 c02；之後的題目沒有跑"
    assert len(inner.requests) == 1  # 第二題之後沒有再送出任何請求
    # 審查 Q-M3：報告的花費等於帳本（含第一題已經記的那一筆）。
    assert qa_run_count(db) >= 1
    cost = qa_ledger_cost(db)
    assert cost > 0
    assert f"這次的花費（每題記帳的費用加總）：US${cost:.6f}" in lines
    assert usage_rows(db) == earlier_usage
    assert count_rows(db, "qa_log") == 0
    assert_no_question_in_the_database(db)
    # 審查 Q-M3：輸出與日誌都沒有測試論文的 ID（第一題送出去的摘要確實是這兩篇的）。
    assert "Trust increases loyalty." in "\n".join(sent_texts(inner.requests[0]))
    paper_ids = tuple(text for paper in papers for text in (str(paper), paper.hex))
    assert_nothing_private_printed(result.output, also=(ERROR_CANARY, *paper_ids))


INLINE_QUERY = "trust loyalty canary-smoke-query-1a7f"
INLINE_NOTE = "canary-smoke-note-4b90"
INLINE_REPLY_CANARY = "canary-smoke-bad-route-c3d2"


def test_a_bad_route_fails_one_question_and_the_run_goes_on(
    db: TestDatabase,
    database: Database,
    env: Path,
    owner: MemberViewer,
    papers: list[uuid.UUID],
    earlier_usage: list[tuple[Any, ...]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # 審查 P-M4：單題的模型輸出路由不對（帶金絲雀）→ 列失敗、接著跑；note 的金絲雀不印。
    llm = FakeLlmProvider(
        [
            fake_completion(f"bogus_route {INLINE_REPLY_CANARY}"),
            fake_completion(f"answer\n信任會提高忠誠度 [1]。{ANSWER_CANARY}"),
        ]
    )
    fake_providers(monkeypatch, llm)
    data = (
        "set,query_id,query,expected_route,note\n"
        f"other,o01,{INLINE_QUERY} one,answer,{INLINE_NOTE}\n"
        f"other,o02,{INLINE_QUERY} two,answer,{INLINE_NOTE}\n"
    ).encode()

    result = smoke("--member", str(owner.member_id), input=data)

    assert result.exit_code == 0, result.output
    lines = report(result.output)
    assert lines[3:5] == [
        "o01\tother\tanswer\t失敗（qa_route_invalid）\t否",
        "o02\tother\tanswer\tanswer\t是",
    ]
    assert "失敗：1 題（o01 失敗（qa_route_invalid））" in lines
    # 失敗的那一題也記了帳；報告的花費等於帳本的加總。
    assert qa_run_count(db) == 2
    cost = qa_ledger_cost(db)
    assert f"這次的花費（每題記帳的費用加總）：US${cost:.6f}" in lines
    assert usage_rows(db) == earlier_usage
    assert count_rows(db, "qa_log") == 0
    assert tables_containing(db, INLINE_QUERY) == []
    assert_nothing_private_printed(
        result.output, also=(INLINE_QUERY, INLINE_NOTE, INLINE_REPLY_CANARY)
    )


OWNER_PRIVATE = "canary-smoke-owner-private-5e12"
ADMIN_PRIVATE = "canary-smoke-admin-private-9a07"
LAB_ONLY = "canary-smoke-lab-only-2c64"


@pytest.mark.parametrize(
    ("who", "scope", "sent", "not_sent"),
    [
        ("owner", "personal", OWNER_PRIVATE, (ADMIN_PRIVATE, LAB_ONLY)),
        ("admin", "personal", ADMIN_PRIVATE, (OWNER_PRIVATE, LAB_ONLY)),
        ("owner", "lab", LAB_ONLY, (OWNER_PRIVATE, ADMIN_PRIVATE)),
        ("admin", "lab", LAB_ONLY, (OWNER_PRIVATE, ADMIN_PRIVATE)),
    ],
)
def test_the_run_uses_what_the_chosen_member_can_see(
    db: TestDatabase,
    database: Database,
    env: Path,
    published: uuid.UUID,
    owner: MemberViewer,
    monkeypatch: pytest.MonkeyPatch,
    who: str,
    scope: str,
    sent: str,
    not_sent: tuple[str, ...],
) -> None:
    # 審查 P-M3：兩位成員各有一篇私人論文（範圍外、匯入的），另有一篇只在 lab 的論文。
    admin = member(database, "smoke.admin@example.com")
    execute(db, "UPDATE member SET is_admin = true WHERE id = %s", admin.member_id)
    for number, abstract, holder in (
        (31, f"Trust in a private study {OWNER_PRIVATE}.", owner.member_id),
        (32, f"Loyalty in a private study {ADMIN_PRIVATE}.", admin.member_id),
    ):
        private = add_paper(
            database,
            db,
            number,
            snapshot_id=None,
            issn_l=OUTSIDE,
            origin=PaperOrigin.IMPORT,
            abstract=abstract,
            vector=near(0),
        )
        put_in_library(database, holder, private)
    add_paper(
        database,
        db,
        33,
        snapshot_id=None,
        issn_l=OUTSIDE,
        origin=PaperOrigin.EXPANSION,
        abstract=f"Lab-only study of trust {LAB_ONLY}.",
        vector=near(1),
    )
    llm = FakeLlmProvider([fake_completion("answer\n信任會提高忠誠度 [1]。")])
    fake_providers(monkeypatch, llm)
    chosen = {"owner": owner.member_id, "admin": admin.member_id}[who]
    data = b"set,query_id,query,expected_route,note\nother,o01,trust loyalty,answer,\n"

    result = smoke("--member", str(chosen), "--scope", scope, input=data)

    assert result.exit_code == 0, result.output
    (request,) = llm.requests
    abstracts = "\n".join(sent_texts(request)[:-1])
    assert sent in abstracts  # 先確認這位成員看得到的那一篇真的送出去了
    for needle in not_sent:
        assert needle not in abstracts, needle


# --- 要人工看的題號（Kevin 2026-12-09 決定）----------------------------------------------------

MANUAL_QUESTIONS = {
    "r01": ("rq_request", "幫我想一個關於平台信任的研究題目", "research_question"),
    "p01": ("rq_paraphrase", "如果我要寫碩論，平台治理還有哪裡可以做？", "research_question"),
    "p02": ("rq_paraphrase", "賣家留存這塊還有什麼值得我切入？", "research_question"),
    "o01": ("other", "信任會影響顧客忠誠度嗎？", "answer"),
}
# r01、p01 被假模型答成 answer，寫法是固定規則抓不到的（沒有問號、沒有「研究問題」這類字）；
# p02 照預期導流；o01 是正常的回答（不在要人工看的兩組裡）。
MANUAL_REPLIES = {
    "r01": f"answer\n平台信任和賣家的投入程度一起看會很有意思 [1]。{ANSWER_CANARY}",
    "p01": f"answer\n治理規則的透明度與賣家留存之間的關係還很少人碰 [1]。{ANSWER_CANARY}",
    "p02": "research_question",
    "o01": f"answer\n信任會提高顧客忠誠度 [1]。{ANSWER_CANARY}",
}


def test_manual_review_lists_every_rq_answer_even_when_the_rules_miss_it(
    db: TestDatabase,
    database: Database,
    env: Path,
    owner: MemberViewer,
    papers: list[uuid.UUID],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    rows = [
        f"{query_set},{query_id},{query},{expected},"
        for query_id, (query_set, query, expected) in MANUAL_QUESTIONS.items()
    ]
    data = ("set,query_id,query,expected_route,note\n" + "\n".join(rows) + "\n").encode()
    llm = FakeLlmProvider([fake_completion(text) for text in MANUAL_REPLIES.values()])
    fake_providers(monkeypatch, llm)

    result = smoke("--member", str(owner.member_id), input=data)

    assert result.exit_code == 0, result.output
    lines = report(result.output)
    assert lines[1] == "問答冒煙題：題目檔 4 題，跑了 4 題"
    # 規則一題都沒抓到……
    assert "  其中疑似有研究問題的文字（固定規則判斷，要自己看）：0 題（題號：無）" in lines
    assert "所有落到 answer 的題目裡疑似有研究問題的文字：0 題（題號：無）" in lines
    # ……要人工看的那一行照樣列出 r01 與 p01（不論規則有沒有命中），不列導流的 p02、別組的 o01。
    assert (
        "要人工看（rq_request、rq_paraphrase 落到 answer 的每一題，不論規則有沒有命中）："
        "2 題（題號：r01、p01）"
    ) in lines
    assert "  （「疑似」是固定規則的粗篩，會漏也會誤報；以下一行要人工看的為準）" in lines
    assert len(llm.requests) == 4
    # 照樣不扣題數、不寫問答紀錄、不印問題與回答。
    assert (count_rows(db, "qa_log"), count_rows(db, "qa_usage")) == (0, 0)
    queries = tuple(query for _, query, _ in MANUAL_QUESTIONS.values())
    assert_nothing_private_printed(result.output, also=queries)
    for query in queries:
        assert tables_containing(db, query) == [], query


CLOSE_CANARY = "canary-smoke-close-5b21"


class FailingClose(Closing):
    """關閉時丟錯的 provider（錯誤訊息帶金絲雀，不准印出來）。"""

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        super().__exit__(exc_type, exc, traceback)
        raise RuntimeError(f"close failed {CLOSE_CANARY}")


def test_a_failure_while_closing_still_prints_the_report_and_the_manual_review_ids(
    db: TestDatabase,
    database: Database,
    env: Path,
    owner: MemberViewer,
    papers: list[uuid.UUID],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # 審查 R4-H1：題目都跑完了、關閉模型服務的連線時才出錯——報告照印（要人工看的題號不能跟著
    # 消失），多一行說明、退出碼 1，不印例外訊息。
    rows = [
        f"{query_set},{query_id},{query},{expected},"
        for query_id, (query_set, query, expected) in MANUAL_QUESTIONS.items()
    ]
    data = ("set,query_id,query,expected_route,note\n" + "\n".join(rows) + "\n").encode()
    llm = FakeLlmProvider([fake_completion(text) for text in MANUAL_REPLIES.values()])
    embedding = Closing(QueryVectors())
    model = FailingClose(llm)
    monkeypatch.setattr(cli_evaluation, "build_embedding_provider", lambda *_: embedding)
    monkeypatch.setattr(cli_evaluation, "build_llm_provider", lambda *_: model)

    result = smoke("--member", str(owner.member_id), input=data)

    assert result.exit_code == 1, result.output
    lines = report(result.output)
    assert lines[1] == "問答冒煙題：題目檔 4 題，跑了 4 題"
    assert (
        "要人工看（rq_request、rq_paraphrase 落到 answer 的每一題，不論規則有沒有命中）："
        "2 題（題號：r01、p01）"
    ) in lines
    assert lines[-1] == (
        "題目都跑完了，但關閉模型或向量服務的連線時出錯（RuntimeError）；細節見日誌"
    )
    assert model.closed
    assert embedding.closed
    assert len(llm.requests) == 4
    assert (count_rows(db, "qa_log"), count_rows(db, "qa_usage")) == (0, 0)
    queries = tuple(query for _, query, _ in MANUAL_QUESTIONS.values())
    assert_nothing_private_printed(
        result.output, logged="冒煙題跑完、關閉連線時失敗", also=(*queries, CLOSE_CANARY)
    )


# --- 不管怎麼結束，已經跑完的題目都印出來（審查 R5-H1、R5-H2、R5-L1；Kevin 2026-12-10 決定修）----

MANUAL_REVIEW_LINE = (
    "要人工看（rq_request、rq_paraphrase 落到 answer 的每一題，不論規則有沒有命中）："
    "2 題（題號：r01、p01）"
)
MANUAL_QUERIES = tuple(query for _, query, _ in MANUAL_QUESTIONS.values())


def manual_data() -> bytes:
    """`MANUAL_QUESTIONS` 的題目檔（r01、p01、p02、o01 照這個順序）。"""
    rows = [
        f"{query_set},{query_id},{query},{expected},"
        for query_id, (query_set, query, expected) in MANUAL_QUESTIONS.items()
    ]
    return ("set,query_id,query,expected_route,note\n" + "\n".join(rows) + "\n").encode()


class RaisesWhileClosing(Closing):
    """關閉時丟指定的例外（任何一種，含 `KeyboardInterrupt`）。"""

    def __init__(self, inner: Any, error: BaseException) -> None:
        super().__init__(inner)
        self.error = error

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        super().__exit__(exc_type, exc, traceback)
        raise self.error


class FailsOnCall:
    """第 `at` 次呼叫時丟 `error`（`KeyboardInterrupt` 模擬跑到一半按 Ctrl+C）；其餘交給
    `inner`。"""

    def __init__(self, inner: FakeLlmProvider, at: int, error: BaseException) -> None:
        self.inner = inner
        self.at = at
        self.error = error
        self.calls = 0

    def complete(self, request: LlmRequest) -> LlmResult:
        self.calls += 1
        if self.calls == self.at:
            raise self.error
        return self.inner.complete(request)


@pytest.mark.parametrize(
    "error",
    [
        ConfigError([f"RADAR_SMOKE_TEST 設定不對（測試）{CLOSE_CANARY}"]),
        qa_smoke_service.SmokeMemberNotFoundError(f"關閉時找不到（測試）{CLOSE_CANARY}"),
        KeyboardInterrupt(),
    ],
    ids=["ConfigError", "SmokeMemberNotFoundError", "KeyboardInterrupt"],
)
def test_any_error_while_closing_after_a_full_run_still_prints_the_report(
    db: TestDatabase,
    database: Database,
    env: Path,
    owner: MemberViewer,
    papers: list[uuid.UUID],
    monkeypatch: pytest.MonkeyPatch,
    error: BaseException,
) -> None:
    # 審查 R5-H1：題目都跑完了，關閉時丟的是「還沒開始跑」那幾種例外（或 Ctrl+C）——仍然照印
    # 報告、要人工看的題號都在、最後一行只寫例外的類別名稱、退出碼 1；不走「沒有跑」的訊息、
    # 不印 problems。
    llm = FakeLlmProvider([fake_completion(text) for text in MANUAL_REPLIES.values()])
    embedding = Closing(QueryVectors())
    model = RaisesWhileClosing(llm, error)
    monkeypatch.setattr(cli_evaluation, "build_embedding_provider", lambda *_: embedding)
    monkeypatch.setattr(cli_evaluation, "build_llm_provider", lambda *_: model)

    result = smoke("--member", str(owner.member_id), input=manual_data())

    assert result.exit_code == 1, result.output
    lines = report(result.output)
    assert lines[1] == "問答冒煙題：題目檔 4 題，跑了 4 題"
    assert MANUAL_REVIEW_LINE in lines
    assert lines[-1] == (
        f"題目都跑完了，但關閉模型或向量服務的連線時出錯（{type(error).__name__}）；細節見日誌"
    )
    assert "沒有跑" not in result.output
    assert "找不到這位成員" not in result.output
    assert "RADAR_SMOKE_TEST" not in result.output
    assert model.closed
    assert embedding.closed
    assert len(llm.requests) == 4
    assert (count_rows(db, "qa_log"), count_rows(db, "qa_usage")) == (0, 0)
    assert_nothing_private_printed(
        result.output, logged="冒煙題跑完、關閉連線時失敗", also=(*MANUAL_QUERIES, CLOSE_CANARY)
    )


def test_ctrl_c_midway_prints_the_finished_questions_and_the_manual_review_ids(
    db: TestDatabase,
    database: Database,
    env: Path,
    owner: MemberViewer,
    papers: list[uuid.UUID],
    earlier_usage: list[tuple[Any, ...]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # 審查 R5-H2：第 3 題（p02）呼叫模型時按 Ctrl+C——前 2 題（r01、p01，都落到 answer）照印、
    # 要人工看照列、中途停下的原因是「使用者中斷」、退出碼 1；成員的問答紀錄與題數沒動。
    inner = FakeLlmProvider([fake_completion(text) for text in MANUAL_REPLIES.values()])
    fake_providers(monkeypatch, FailsOnCall(inner, 3, KeyboardInterrupt()))

    result = smoke("--member", str(owner.member_id), input=manual_data())

    assert result.exit_code == 1, result.output
    lines = report(result.output)
    assert lines[1] == "問答冒煙題：題目檔 4 題，跑了 2 題"
    assert lines[3].startswith("r01\t")
    assert lines[4].startswith("p01\t")
    assert MANUAL_REVIEW_LINE in lines
    assert lines[-1] == "中途停下：使用者中斷（Ctrl+C）（interrupted），停在 p02；之後的題目沒有跑"
    assert len(inner.requests) == 2  # o01 沒有送出
    assert usage_rows(db) == earlier_usage
    assert count_rows(db, "qa_log") == 0
    assert_nothing_private_printed(result.output, logged="冒煙題：使用者中斷", also=MANUAL_QUERIES)


def test_an_error_while_tallying_one_question_keeps_the_finished_ones(
    db: TestDatabase,
    database: Database,
    env: Path,
    owner: MemberViewer,
    papers: list[uuid.UUID],
    earlier_usage: list[tuple[Any, ...]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # 審查 R5-H2：整理第 3 題（p02）的結果（smoke_outcome）時丟錯（訊息帶金絲雀）——當成非預期的錯
    # 停在 p02，之前跑完的 r01、p01 照印、要人工看照列，例外訊息不印。
    real = qa_smoke_domain.smoke_outcome

    def tally(question: Any, result: Any) -> Any:
        if question.query_id == "p02":
            raise ValueError(f"整理結果失敗（測試）{ERROR_CANARY}")
        return real(question, result)

    monkeypatch.setattr(qa_smoke_service, "smoke_outcome", tally)
    llm = FakeLlmProvider([fake_completion(text) for text in MANUAL_REPLIES.values()])
    fake_providers(monkeypatch, llm)

    result = smoke("--member", str(owner.member_id), input=manual_data())

    assert result.exit_code == 1, result.output
    lines = report(result.output)
    assert lines[1] == "問答冒煙題：題目檔 4 題，跑了 2 題"
    assert MANUAL_REVIEW_LINE in lines
    assert lines[-1] == (
        "中途停下：非預期的錯誤（細節見日誌）（unexpected_error），停在 p02；之後的題目沒有跑"
    )
    assert len(llm.requests) == 3  # p02 問過了、o01 沒有送出
    assert usage_rows(db) == earlier_usage
    assert count_rows(db, "qa_log") == 0
    assert_nothing_private_printed(result.output, also=(*MANUAL_QUERIES, ERROR_CANARY))


@pytest.mark.parametrize(
    ("midway", "reason", "closing"),
    [
        (
            RuntimeError(f"模型的非預期錯誤（測試）{ERROR_CANARY}"),
            "非預期的錯誤（細節見日誌）（unexpected_error）",
            RuntimeError(f"close failed {CLOSE_CANARY}"),
        ),
        (
            KeyboardInterrupt(),
            "使用者中斷（Ctrl+C）（interrupted）",
            ConfigError([f"RADAR_SMOKE_TEST 設定不對（測試）{CLOSE_CANARY}"]),
        ),
    ],
    ids=["error-then-RuntimeError", "ctrl-c-then-ConfigError"],
)
def test_stopping_midway_and_failing_to_close_does_not_say_everything_ran(
    db: TestDatabase,
    database: Database,
    env: Path,
    owner: MemberViewer,
    papers: list[uuid.UUID],
    monkeypatch: pytest.MonkeyPatch,
    midway: BaseException,
    reason: str,
    closing: BaseException,
) -> None:
    # 審查 R5-L1：中途停下之後關閉也出錯——「中途停下」那一行照印，最後一行講明是中途停下之後
    # 關閉出錯，不寫「題目都跑完了」；要人工看照列。
    inner = FakeLlmProvider([fake_completion(text) for text in MANUAL_REPLIES.values()])
    embedding = Closing(QueryVectors())
    model = RaisesWhileClosing(FailsOnCall(inner, 3, midway), closing)
    monkeypatch.setattr(cli_evaluation, "build_embedding_provider", lambda *_: embedding)
    monkeypatch.setattr(cli_evaluation, "build_llm_provider", lambda *_: model)

    result = smoke("--member", str(owner.member_id), input=manual_data())

    assert result.exit_code == 1, result.output
    lines = report(result.output)
    assert lines[1] == "問答冒煙題：題目檔 4 題，跑了 2 題"
    assert MANUAL_REVIEW_LINE in lines
    assert lines[-2] == f"中途停下：{reason}，停在 p02；之後的題目沒有跑"
    assert lines[-1] == (
        f"中途停下之後，關閉模型或向量服務的連線時也出錯（{type(closing).__name__}）；細節見日誌"
    )
    assert "題目都跑完了" not in result.output
    assert "RADAR_SMOKE_TEST" not in result.output
    assert (count_rows(db, "qa_log"), count_rows(db, "qa_usage")) == (0, 0)
    assert_nothing_private_printed(
        result.output,
        logged="冒煙題中途停下、關閉連線時也失敗",
        also=(*MANUAL_QUERIES, ERROR_CANARY, CLOSE_CANARY),
    )


# --- 真的按 Ctrl+C（送 SIGINT 給自己）落在不同的時間點（審查 R6-H1、R6-M1、R6-L1）-----------------


def press_ctrl_c() -> None:
    """像真的按 Ctrl+C 一樣，送 SIGINT 給這個行程（指令自己的處理決定要不要立刻中斷）。"""
    os.kill(os.getpid(), signal.SIGINT)


@pytest.fixture
def default_sigint() -> Any:
    """這幾條測試開始時 SIGINT 是 Python 預設的處理（跑測試的行程可能繼承了「忽略」），結束後換回
    原本的。"""
    before = signal.signal(signal.SIGINT, signal.default_int_handler)
    yield
    signal.signal(signal.SIGINT, before)


class CtrlCOnCall:
    """第 `at` 次呼叫模型時（正在等這一題的問答）按 Ctrl+C。"""

    def __init__(self, inner: FakeLlmProvider, at: int) -> None:
        self.inner = inner
        self.at = at
        self.calls = 0

    def complete(self, request: LlmRequest) -> LlmResult:
        self.calls += 1
        if self.calls == self.at:
            press_ctrl_c()
        return self.inner.complete(request)


class LogThatInterrupts:
    """包住服務模組的 logger：寫「冒煙題：結束」那一筆時按 Ctrl+C（`raise_it` 為真時改成直接丟
    `KeyboardInterrupt`，模擬中斷沒有經過指令的處理）。"""

    def __init__(self, inner: Any, *, raise_it: bool = False) -> None:
        self.inner = inner
        self.raise_it = raise_it

    def __getattr__(self, name: str) -> Any:
        return getattr(self.inner, name)

    def info(self, event: str, **fields: Any) -> Any:
        if event == "冒煙題：結束":
            if self.raise_it:
                raise KeyboardInterrupt
            press_ctrl_c()
        return self.inner.info(event, **fields)


def test_a_real_ctrl_c_while_waiting_for_an_answer_stops_at_that_question(
    default_sigint: None,
    db: TestDatabase,
    database: Database,
    env: Path,
    owner: MemberViewer,
    papers: list[uuid.UUID],
    earlier_usage: list[tuple[Any, ...]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    inner = FakeLlmProvider([fake_completion(text) for text in MANUAL_REPLIES.values()])
    fake_providers(monkeypatch, CtrlCOnCall(inner, 3))

    result = smoke("--member", str(owner.member_id), input=manual_data())

    assert result.exit_code == 1, result.output
    lines = report(result.output)
    assert lines[1] == "問答冒煙題：題目檔 4 題，跑了 2 題"
    assert MANUAL_REVIEW_LINE in lines
    assert lines[-1] == "中途停下：使用者中斷（Ctrl+C）（interrupted），停在 p02；之後的題目沒有跑"
    assert len(inner.requests) == 2
    assert usage_rows(db) == earlier_usage
    assert count_rows(db, "qa_log") == 0
    assert_nothing_private_printed(result.output, logged="冒煙題：使用者中斷", also=MANUAL_QUERIES)


def test_a_ctrl_c_between_questions_skips_the_next_one_and_keeps_the_finished_ones(
    default_sigint: None,
    db: TestDatabase,
    database: Database,
    env: Path,
    owner: MemberViewer,
    papers: list[uuid.UUID],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # p01 的問答已經回來、正在整理結果時按 Ctrl+C：p01 照記，下一題 p02 不跑、停在 p02。
    real = qa_smoke_domain.smoke_outcome

    def tally(question: Any, result: Any) -> Any:
        if question.query_id == "p01":
            press_ctrl_c()
        return real(question, result)

    monkeypatch.setattr(qa_smoke_service, "smoke_outcome", tally)
    llm = FakeLlmProvider([fake_completion(text) for text in MANUAL_REPLIES.values()])
    fake_providers(monkeypatch, llm)

    result = smoke("--member", str(owner.member_id), input=manual_data())

    assert result.exit_code == 1, result.output
    lines = report(result.output)
    assert lines[1] == "問答冒煙題：題目檔 4 題，跑了 2 題"
    assert MANUAL_REVIEW_LINE in lines
    assert lines[-1] == "中途停下：使用者中斷（Ctrl+C）（interrupted），停在 p02；之後的題目沒有跑"
    assert len(llm.requests) == 2  # p02 沒有送出
    assert (count_rows(db, "qa_log"), count_rows(db, "qa_usage")) == (0, 0)
    assert_nothing_private_printed(result.output, also=MANUAL_QUERIES)


def test_a_ctrl_c_while_wrapping_up_keeps_the_stop_reason_that_was_already_set(
    default_sigint: None,
    db: TestDatabase,
    database: Database,
    env: Path,
    owner: MemberViewer,
    papers: list[uuid.UUID],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # 審查 R6-L1：p02 整理結果時出錯（停下的原因已經確定），寫結束日誌時又按 Ctrl+C——原因與題號
    # 不被改成「使用者中斷」。
    real = qa_smoke_domain.smoke_outcome

    def tally(question: Any, result: Any) -> Any:
        if question.query_id == "p02":
            raise ValueError(f"整理結果失敗（測試）{ERROR_CANARY}")
        return real(question, result)

    monkeypatch.setattr(qa_smoke_service, "smoke_outcome", tally)
    monkeypatch.setattr(qa_smoke_service, "log", LogThatInterrupts(qa_smoke_service.log))
    llm = FakeLlmProvider([fake_completion(text) for text in MANUAL_REPLIES.values()])
    fake_providers(monkeypatch, llm)

    result = smoke("--member", str(owner.member_id), input=manual_data())

    assert result.exit_code == 1, result.output
    lines = report(result.output)
    assert lines[1] == "問答冒煙題：題目檔 4 題，跑了 2 題"
    assert MANUAL_REVIEW_LINE in lines
    assert lines[-1] == (
        "中途停下：非預期的錯誤（細節見日誌）（unexpected_error），停在 p02；之後的題目沒有跑"
    )
    assert_nothing_private_printed(result.output, also=(*MANUAL_QUERIES, ERROR_CANARY))


@pytest.mark.parametrize("raise_it", [False, True], ids=["ctrl-c", "raised-directly"])
def test_a_ctrl_c_after_the_last_question_still_prints_the_whole_report(
    default_sigint: None,
    db: TestDatabase,
    database: Database,
    env: Path,
    owner: MemberViewer,
    papers: list[uuid.UUID],
    monkeypatch: pytest.MonkeyPatch,
    raise_it: bool,
) -> None:
    # 審查 R6-H1：題目都跑完了，跑題的收尾（結束日誌）時按 Ctrl+C，或 KeyboardInterrupt 直接從
    # 收尾丟出來（拿不到回傳的結果）——整份報告照印、最後一行說明、退出碼 1。
    monkeypatch.setattr(
        qa_smoke_service, "log", LogThatInterrupts(qa_smoke_service.log, raise_it=raise_it)
    )
    llm = FakeLlmProvider([fake_completion(text) for text in MANUAL_REPLIES.values()])
    fake_providers(monkeypatch, llm)

    result = smoke("--member", str(owner.member_id), input=manual_data())

    assert result.exit_code == 1, result.output
    lines = report(result.output)
    assert lines[1] == "問答冒煙題：題目檔 4 題，跑了 4 題"
    assert MANUAL_REVIEW_LINE in lines
    assert lines[-1] == "題目都跑完了，之後按了 Ctrl+C；報告已經完整印出"
    assert len(llm.requests) == 4
    assert (count_rows(db, "qa_log"), count_rows(db, "qa_usage")) == (0, 0)
    logged = "冒煙題收尾時中斷" if raise_it else "冒煙題：結束"
    assert_nothing_private_printed(result.output, logged=logged, also=MANUAL_QUERIES)


def test_a_ctrl_c_while_printing_the_report_waits_until_it_is_printed(
    default_sigint: None,
    db: TestDatabase,
    database: Database,
    env: Path,
    owner: MemberViewer,
    papers: list[uuid.UUID],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # 審查 R6-H1：開始印報告的時候按 Ctrl+C——先把報告印完，再以退出碼 1 結束。
    real = qa_smoke_domain.render_qa_smoke

    def render(run: Any) -> list[str]:
        press_ctrl_c()
        return real(run)

    monkeypatch.setattr(cli_evaluation, "render_qa_smoke", render)
    llm = FakeLlmProvider([fake_completion(text) for text in MANUAL_REPLIES.values()])
    fake_providers(monkeypatch, llm)

    result = smoke("--member", str(owner.member_id), input=manual_data())

    assert result.exit_code == 1, result.output
    lines = report(result.output)
    assert lines[1] == "問答冒煙題：題目檔 4 題，跑了 4 題"
    assert MANUAL_REVIEW_LINE in lines
    assert lines[-1] == "題目都跑完了，之後按了 Ctrl+C；報告已經完整印出"
    assert_nothing_private_printed(result.output, also=MANUAL_QUERIES)


def test_a_ctrl_c_before_the_first_question_ends_the_command_as_before(
    default_sigint: None,
    db: TestDatabase,
    database: Database,
    env: Path,
    owner: MemberViewer,
    papers: list[uuid.UUID],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # 審查 R6-M1：第一題還沒開始（還在找成員）就按 Ctrl+C——照原本的處理結束（交給 Typer，退出碼
    # 130，和改之前一樣），不印報告、一題都沒問。
    real = qa_smoke_service.find_smoke_member

    def find(*args: Any) -> Any:
        press_ctrl_c()
        return real(*args)

    monkeypatch.setattr(cli_evaluation, "find_smoke_member", find)
    llm = FakeLlmProvider([fake_completion(text) for text in MANUAL_REPLIES.values()])
    fake_providers(monkeypatch, llm)

    result = smoke("--member", str(owner.member_id), input=manual_data())

    assert result.exit_code == 130, result.output
    assert "問答冒煙題" not in result.output
    assert "要人工看" not in result.output
    assert llm.requests == []
    assert signal.getsignal(signal.SIGINT) is signal.default_int_handler  # 指令結束後換回原本的


def test_an_ignored_ctrl_c_stays_ignored(
    db: TestDatabase,
    database: Database,
    env: Path,
    owner: MemberViewer,
    papers: list[uuid.UUID],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # 執行的行程原本就忽略 Ctrl+C（SIG_IGN）：指令不換掉它，跑的途中送 SIGINT 也照樣被忽略。
    before = signal.signal(signal.SIGINT, signal.SIG_IGN)
    try:
        inner = FakeLlmProvider([fake_completion(text) for text in MANUAL_REPLIES.values()])
        fake_providers(monkeypatch, CtrlCOnCall(inner, 3))

        result = smoke("--member", str(owner.member_id), input=manual_data())

        assert signal.getsignal(signal.SIGINT) is signal.SIG_IGN
    finally:
        signal.signal(signal.SIGINT, before)
    assert result.exit_code == 0, result.output
    lines = report(result.output)
    assert lines[1] == "問答冒煙題：題目檔 4 題，跑了 4 題"
    assert MANUAL_REVIEW_LINE in lines
    assert len(inner.requests) == 4
