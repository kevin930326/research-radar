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

provider 換成假的照 repo 既有的做法：monkeypatch 指令模組裡的組裝函式（`build_llm_provider`、
`build_embedding_provider`）；模型是 `FakeLlmProvider`、向量是測試自己編的 8 維數字，不連網路、
不呼叫真的模型。prompt 用 repo 裡真的 `prompts/qa_answer/v1.md`。
"""

import shutil
import uuid
from decimal import Decimal
from pathlib import Path
from types import TracebackType
from typing import Any

import pytest
from typer.testing import Result

import radar.entrypoints.cli.evaluation as cli_evaluation
from radar.adapters.fake import FakeLlmProvider
from radar.adapters.fake.llm import fake_completion
from radar.domain.ai_outputs import LlmTask
from radar.domain.qa_smoke import parse_qa_smoke_csv
from radar.domain.retrieval import RetrievalScope
from radar.domain.viewer import MemberViewer, SystemViewer
from radar.repo.db import Database
from radar.services.qa_smoke import run_qa_smoke
from tests.database import ROOT, TestDatabase
from tests.integration.test_embeddings import MODEL, NOW
from tests.integration.test_qa import add_paper, qa_setup, tables_containing
from tests.integration.test_retrieval import QueryVectors, database, db, owner, published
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


def assert_nothing_private_printed(output: str) -> None:
    """問題原文與回答內容都不在輸出（含日誌）裡。"""
    assert ANSWER_CANARY not in output
    for question in QUESTIONS:
        assert question.query not in output, question.query_id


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
    assert tables_containing(db, QUESTIONS[0].query) == []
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
        ("count,c01,資料庫有幾篇？,count_redirectt,\n", "- 第 2 列：expected_route 只能是"),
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
    assert_nothing_ran(db, llm)


def test_missing_keys_are_named_without_values(
    db: TestDatabase,
    env: Path,
    owner: MemberViewer,
    papers: list[uuid.UUID],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # 沒有 Cloudflare 金鑰：用正式的組裝函式（provider 都不換）。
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
    assert_nothing_private_printed(no_cloudflare.output + no_anthropic.output)


def test_run_qa_smoke_only_takes_a_member(database: Database) -> None:
    with pytest.raises(TypeError):
        run_qa_smoke(
            SystemViewer(),  # type: ignore[arg-type]
            database,
            qa_setup(FakeLlmProvider()),
            QUESTIONS,
            scope=RetrievalScope.TRACKED,
        )
