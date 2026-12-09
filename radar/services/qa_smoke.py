"""問答的冒煙題（Story 5.6、ADR-0077）：用一位既有成員的身分，逐題跑一次拿完的問答
（`services/qa.answer_question`），收成 `domain/qa_smoke.SmokeRun`。指令是 `radar eval qa-smoke`。

- **身分**：`find_smoke_member` 由維運者（`SystemViewer`）照成員 ID 查允許名單上的成員，組成
  `MemberViewer`；不存在、不在允許名單（被移出＝停用）就丟 `SmokeMemberNotFoundError`。
  `answer_question` 只收成員身分的檢查不放寬；檢索與讀內容都照這位成員看得到的範圍。
- **不扣題數、不寫問答紀錄**：`answer_question` 本來就不接每日題數與紀錄（那是串流端點的
  `on_answer` 才做的事），這裡也不呼叫任何紀錄或題數的函式
  （`tests/arch/test_qa_history_isolation.py` 守評估走得到的模組）。
- **費用照記、受預算限制**：閘門照常寫 `derivation_run` 與帳本；`answer_question` 回
  `retrieval_only`（預算熔斷或問答的預算用完）就停下，之後的題目不跑。檢索的錯（Workers AI
  額度用完、連不上、向量模型對不上）與其他非預期的錯也停下（只記錯誤的類別名稱），已經跑完的題目照樣回給呼叫端印報告。
- **閘門出了非預期的錯也停下**（審查 P-H1）：`answer_question` 回 `llm_gateway_error`（例如模型已經
  回覆、寫帳本卻失敗）時，這一題照失敗列進報告，然後停下——帳本可能少記這一題，報告的花費會少算，
  下一題的預算檢查也看不到它，不能接著花錢。其他原因的失敗（路由不對、截斷、逾時等，帳都記好了）
  照常列失敗、接著跑下一題。
- 日誌只記題數與停下的原因，不記問題與回答（NFR-15）。
"""

import uuid
from collections.abc import Sequence

import structlog

from radar.domain.errors import ErrorCode
from radar.domain.qa import QaRoute
from radar.domain.qa_smoke import SmokeOutcome, SmokeQuestion, SmokeRun, SmokeStop, smoke_outcome
from radar.domain.retrieval import SearchEmbeddingUnavailableError, SearchQuotaExhaustedError
from radar.domain.viewer import MemberViewer, SystemViewer
from radar.repo.db import Database
from radar.repo.members import find_allowed_member_by_id
from radar.services.embeddings import EmbeddingModelMismatchError
from radar.services.qa import QaSetup, answer_question
from radar.services.retrieval import MemberScope

log = structlog.get_logger(__name__)


class SmokeMemberNotFoundError(LookupError):
    """指定的成員不存在或不在允許名單（訊息不含成員 ID 以外的東西）。"""


def find_smoke_member(
    actor: SystemViewer, database: Database, member_id: uuid.UUID
) -> MemberViewer:
    """冒煙題要用的成員身分（見模組說明）。

    Raises:
        TypeError: `actor` 不是 `SystemViewer`（這是主機上的維運指令）。
        SmokeMemberNotFoundError: 成員不存在或不在允許名單。
    """
    if not isinstance(actor, SystemViewer):
        raise TypeError("冒煙題由維運者（SystemViewer）指定成員")
    with database.transaction() as connection:
        member = find_allowed_member_by_id(connection, member_id)
    if member is None:
        raise SmokeMemberNotFoundError("找不到這位成員，或他不在允許名單")
    return MemberViewer(member_id=member.member_id, is_admin=member.is_admin)


def run_qa_smoke(
    viewer: MemberViewer,
    database: Database,
    setup: QaSetup,
    questions: Sequence[SmokeQuestion],
    *,
    scope: MemberScope,
) -> SmokeRun:
    """照順序逐題跑 `answer_question`（見模組說明），回每題的結果與停下的原因。

    Raises:
        TypeError: `viewer` 不是 `MemberViewer`（還沒跑任何一題）。
    """
    if not isinstance(viewer, MemberViewer):
        raise TypeError("冒煙題要用成員的身分（MemberViewer）")
    outcomes: list[SmokeOutcome] = []
    stopped: SmokeStop | None = None
    stopped_at: str | None = None
    for question in questions:
        try:
            result = answer_question(viewer, database, setup, question=question.query, scope=scope)
        except SearchQuotaExhaustedError:
            stopped = SmokeStop.SEARCH_QUOTA_EXHAUSTED
        except SearchEmbeddingUnavailableError:
            stopped = SmokeStop.SEARCH_EMBEDDING_UNAVAILABLE
        except EmbeddingModelMismatchError:
            stopped = SmokeStop.EMBEDDING_MODEL_MISMATCH
        except Exception as exc:
            # 例外訊息可能含問題或連線字串，只記類別名稱。
            log.error("冒煙題：非預期的錯誤", error_type=type(exc).__name__)
            stopped = SmokeStop.UNEXPECTED_ERROR
        else:
            if result.route is QaRoute.RETRIEVAL_ONLY:
                stopped = SmokeStop.BUDGET_EXHAUSTED
            else:
                outcomes.append(smoke_outcome(question, result))
                if result.failure_reason is ErrorCode.LLM_GATEWAY_ERROR:
                    stopped = SmokeStop.LLM_GATEWAY_ERROR
        if stopped is not None:
            stopped_at = question.query_id
            break
    log.info(
        "冒煙題：結束",
        total=len(questions),
        finished=len(outcomes),
        stopped=stopped.value if stopped is not None else None,
    )
    return SmokeRun(tuple(outcomes), len(questions), stopped, stopped_at)
