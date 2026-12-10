"""`radar eval`：搜尋的評估題組（Story 4.4、FR-26、FR-27、FR-41）。

- `import-queries`：從標準輸入（預設）或 `--file` 讀題目檔（CSV、UTF-8；格式見
  `domain/evaluation.py`），整份取代資料庫裡的評估題目。題目檔有任何問題就整份不收、什麼都不寫（列出
  每個問題的列號與原因，不印格子的內容）；DOI 對不到論文的列印出來並跳過，不中斷。經 SSH 串流匯入時
  主機上不留檔（`docs/deploy/migrate-mac-to-trial.md`）。
- `search`：跑全部題目（`tracked` 範圍、系統的 viewer），印每題前 10 名有沒有命中、命中名次，以及
  「只用全文檢索腿／只用向量腿／融合」三組各自的命中率、MRR、「找不到相關的論文」的題數；可以帶多個
  `--min-similarity` 一次比多個相似度下限（每題的查詢向量只算一次，多個下限共用）。印出相似度下限、
  向量模型、快照編號、題數，結果存一筆 `eval_run`。要 Cloudflare 的金鑰
  （`RADAR_CLOUDFLARE_ACCOUNT_ID`、`RADAR_CLOUDFLARE_API_TOKEN`）。
  - `--variant`（可以給多次，epic-4c PR A、ADR-0066）：一次比多組設定，每次是一組的覆蓋值
    `鍵=值;鍵=值`（分號隔開、值不能含分號，整段要加引號）。認得的鍵：`query_instruction`（查詢向量
    的指示文字；`none`＝不帶）、`vector_weight`／`text_weight`（兩條腿的權重，0 到 10、最多 3 位
    小數，不能都是 0）、`text_match`（全文檢索腿的比對方式：`all` 或 `any`）；後三個不換查詢向量
    （epic-4c PR B、ADR-0067）。`query_translate`（`on`／`off`：中文查詢先用 Claude Haiku 翻成
    英文，真的會呼叫模型、記帳，要 `RADAR_ANTHROPIC_API_KEY`）、`vector_query`（翻譯成功時向量腿用
    `original`／`english`／`both`；epic-4g、ADR-0068）。同一題的翻譯一次評估只呼叫一次、各組共用；
    報告開頭印翻譯呼叫了幾次、成功與失敗、帳本記的費用（不印翻譯結果）。
    每組 × 每個 `--min-similarity` 都跑；一組一筆 `eval_run`（同一個
    交易）。
    依每段不同的指示文字各建一個 provider（指示文字在 adapter 建立時帶入），用 `ExitStack` 一起關。
    Workers AI 的用量是「`search` 題數 × 各組不同的指示文字有幾種」次（報告開頭印這個數）。
  - `--split tune|holdout`：只跑題組的那一半（題目檔 `note` 的分組標記）；沒分組的題不算，報告印
    有幾題沒算。不帶＝跑全部題目。
  - 只有一組、沒有覆蓋、沒有 `--split`：輸出和以前一模一樣。

- `qa-smoke`（Story 5.6、ADR-0077）：問答的冒煙題。題目檔（CSV、UTF-8；格式見
  `domain/qa_smoke.py`）**只從標準輸入讀、不存資料庫**（Kevin 2026-12-09 決定）；`--member` 指定一位
  既有成員（不存在或不在允許名單就不跑），用他的身分逐題跑一次拿完的問答（`answer_question`）。
  不扣這位成員的題數、不寫問答紀錄；帳照記、受預算限制（回 `retrieval_only` 就停下，退出碼 1；
  閘門回 `llm_gateway_error` 也停下，帳本可能少記）。不管怎麼結束（全部跑完、中途停下、跑到一半
  第一次按 Ctrl+C、關閉連線時丟任何一種錯），已經跑完的題目都印進報告、「要人工看」那一行照列，
  沒有全部順利跑完的退出碼都是 1（審查 R4-H1、R5-H1、R5-H2；保證範圍見 ADR-0077 第 11 點）。
  第一題開始之後，Ctrl+C 只在等某一題的問答時立刻中斷那一題；其他時候（兩題之間、收尾、關閉連線、
  印報告）先記下來，報告印完才結束（審查 R6-H1）。
  印每題的題號、組別、預期與實際的路由、幾個比例、失敗的原因代碼、這次的花費（每題記帳費用的
  加總），不印問題原文與回答內容。「疑似有研究問題的文字」是固定規則的粗篩（會漏也會誤報）；
  `rq_request`、`rq_paraphrase` 兩組落到 `answer` 的每一題另外列在「要人工看」那一行，以那一行為準
  （Kevin 2026-12-09 決定）。要 Anthropic 與 Cloudflare 的金鑰（缺了照 `search` 的方式報錯、
  不印金鑰）。

誰能跑：只限能登入主機、拿得到資料庫設定的維運者（Kevin）。評估不是 pytest，不在 CI 用真的服務跑
（Conventions「評估」）。題目、查詢內容不寫進日誌。
"""

import signal
import sys
import threading
import uuid
from collections.abc import Iterator
from contextlib import ExitStack, contextmanager
from datetime import UTC, datetime
from pathlib import Path
from types import FrameType
from typing import Annotated, NoReturn

import structlog
import typer

from radar.config import (
    ConfigError,
    database_pool_size,
    load_budget_config,
    load_embedding_config,
    load_models_config,
    load_retrieval_config,
    load_settings,
    load_taxonomy,
)
from radar.domain.admin_runs import terminal_text
from radar.domain.evaluation import (
    MAX_EVAL_VARIANTS,
    MAX_FILE_BYTES,
    MAX_PROBLEMS_SHOWN,
    SPLIT_LABELS,
    EvalQueriesFileError,
    EvalSplit,
    EvalVariantError,
    parse_eval_queries_csv,
    parse_eval_variants,
    parse_min_similarities,
    render_eval_import,
    render_eval_skips,
    render_search_eval_comparison,
)
from radar.domain.qa_smoke import (
    MAX_SMOKE_PROBLEMS_SHOWN,
    SMOKE_SET_LABELS,
    QaSmokeFileError,
    SmokeRun,
    parse_qa_smoke_csv,
    render_qa_smoke,
)
from radar.domain.retrieval import (
    RetrievalScope,
    SearchEmbeddingUnavailableError,
    SearchQuotaExhaustedError,
)
from radar.domain.taxonomy import TaxonomyField
from radar.domain.viewer import SystemViewer
from radar.entrypoints.bootstrap import (
    build_database,
    build_embedding_provider,
    build_gateway_config,
    build_llm_provider,
    build_query_translation_provider,
)
from radar.entrypoints.logging_config import configure_logging
from radar.ports import EmbeddingProvider
from radar.services.embeddings import EmbeddingModelMismatchError
from radar.services.evaluation import (
    EvalImportNothingKeptError,
    EvalNothingToRunError,
    EvalQueriesMissingError,
    EvalSplitEmptyError,
    EvalVariantSetup,
    import_eval_queries,
    run_search_eval_variants,
)
from radar.services.qa import QaSetup
from radar.services.qa_smoke import (
    SmokeMemberNotFoundError,
    SmokeProgress,
    find_smoke_member,
    run_qa_smoke,
)
from radar.services.query_translation import QueryTranslationSetup
from radar.services.retrieval import MemberScope, RetrievalSetup

log = structlog.get_logger(__name__)

eval_app = typer.Typer(
    help="搜尋的評估題組（eval_query、eval_run）與問答的冒煙題。", no_args_is_help=True
)


def _utc_now() -> datetime:
    """評估的時鐘（額度的 UTC 日期、記帳與 `eval_run` 的時間；測試換掉它）。"""
    return datetime.now(UTC)


def _fail(headline: str, problems: list[str] | None = None) -> NoReturn:
    typer.echo(headline, err=True)
    for problem in problems or []:
        typer.echo(f"- {problem}", err=True)
    raise typer.Exit(1)


def _read_input(path: Path | None) -> bytes:
    """讀題目檔（多讀一個位元組，超過上限時 domain 會擋）。"""
    if path is not None:
        try:
            with path.open("rb") as handle:
                return handle.read(MAX_FILE_BYTES + 1)
        except OSError as exc:
            _fail(f"讀不到題目檔（{type(exc).__name__}）")
    if sys.stdin is not None and sys.stdin.isatty():
        _fail("沒有給題目檔：用 --file <檔案>，或從標準輸入串流進來（< 題目.csv）")
    return typer.get_binary_stream("stdin").read(MAX_FILE_BYTES + 1)


@eval_app.command("import-queries")
def import_queries(
    file: Annotated[
        Path | None,
        typer.Option("--file", help="題目檔（CSV、UTF-8）；不給就從標準輸入讀"),
    ] = None,
) -> None:
    """匯入評估題目（整份取代資料庫裡原本的題目）。

    欄位：set（search／similar）、query_id、query（search 是查詢，similar 是起點論文的 DOI）、
    relevant_doi、note（選填；可以寫分組標記 split=tune 或 split=holdout，和其他字用空白或分號
    隔開，同一題每一列要一樣）；一列一個「查詢＋一篇正解」，每題 1～5 篇正解。題目檔有問題：列出
    問題（最多列前 50 個）、什麼都不寫、退出碼 1。DOI 對不到論文的列印出來並跳過；一題都匯不進去時
    原本的題目不動、退出碼 1。
    """
    configure_logging()
    data = _read_input(file)
    try:
        settings = load_settings()
        retrieval = load_retrieval_config()
    except ConfigError as exc:
        log.error("設定錯誤，無法匯入評估題目", problems=exc.problems)
        _fail("設定錯誤，沒有匯入：", exc.problems)
    try:
        parsed = parse_eval_queries_csv(data, query_max_length=retrieval.query_max_length)
    except EvalQueriesFileError as exc:
        shown = list(exc.problems[:MAX_PROBLEMS_SHOWN])
        if len(exc.problems) > MAX_PROBLEMS_SHOWN:
            shown.append(f"……還有 {len(exc.problems) - MAX_PROBLEMS_SHOWN} 個問題沒有列出")
        _fail(f"題目檔有 {len(exc.problems)} 個問題，什麼都沒有寫：", shown)
    try:
        database = build_database(settings, pool_size=database_pool_size(settings, "cli"))
        result = import_eval_queries(SystemViewer(), database, parsed)
    except EvalImportNothingKeptError as exc:
        _fail(
            "沒有任何一題可以匯入（DOI 都對不到論文），原本的評估題目沒有動：",
            render_eval_skips(exc.skips, label=terminal_text),
        )
    except Exception as exc:
        # 例外訊息可能含主機與帳號，只記類別名稱。
        log.error("匯入評估題目失敗", error_type=type(exc).__name__)
        _fail(f"匯入評估題目失敗（{type(exc).__name__}）；細節見日誌")
    for line in render_eval_import(result, label=terminal_text):
        typer.echo(line)


@eval_app.command("search")
def search(
    min_similarity: Annotated[
        list[str] | None,
        typer.Option(
            "--min-similarity",
            help="相似度下限（0 到 1，可以給多次一起比）；不給就用 config/retrieval.yaml 的值",
        ),
    ] = None,
    variant: Annotated[
        list[str] | None,
        typer.Option(
            "--variant",
            help=(
                "一組設定的覆蓋值，格式「鍵=值;鍵=值」（分號隔開，值不能含分號，整段加引號）；"
                f"可以給多次一起比（最多 {MAX_EVAL_VARIANTS} 組）。認得的鍵：query_instruction"
                "（查詢向量的指示文字；none＝不帶）、vector_weight 與 text_weight（兩條腿的權重，"
                "0 到 10、最多 3 位小數，不能都是 0）、text_match（all 或 any）、query_translate"
                "（on 或 off：中文查詢先翻成英文，會呼叫模型）、vector_query（original、english 或"
                " both）。不給＝一組、用設定檔的值"
            ),
        ),
    ] = None,
    split: Annotated[
        str | None,
        typer.Option(
            "--split",
            help="只跑題組的一半：tune（調整用）或 holdout（保留用）；不給＝全部題目",
        ),
    ] = None,
) -> None:
    """跑評估題目，印命中率與 MRR（三組分開），每組設定存一筆 eval_run。

    還沒有題目、一題都跑不了、這一半沒有題目、設定錯誤、--variant 或 --split 不收、缺 Cloudflare
    金鑰、Workers AI 額度用完或連不上：退出碼 1，不存 eval_run。錯誤只印類別或代碼，不印金鑰、帳號或
    連線字串。用系統的 viewer 跑（這是主機上的維運指令、不登入；候選與起點都限 tracked 範圍）。
    """
    configure_logging()
    try:
        settings = load_settings()
        retrieval = load_retrieval_config()
        embedding = load_embedding_config()
    except ConfigError as exc:
        log.error("設定錯誤，無法評估", problems=exc.problems)
        _fail("設定錯誤，沒有評估：", exc.problems)
    try:
        floors = parse_min_similarities(min_similarity or [str(retrieval.vector_min_similarity)])
    except ValueError as exc:
        _fail(str(exc))
    chosen_split: EvalSplit | None = None
    if split is not None:
        try:
            chosen_split = EvalSplit(split)
        except ValueError:
            _fail("--split 只能是 tune 或 holdout（小寫）")
    try:
        variants = parse_eval_variants(variant or [], embedding=embedding, retrieval=retrieval)
    except EvalVariantError as exc:
        _fail(f"--variant 有 {len(exc.problems)} 個問題，沒有評估：", list(exc.problems))
    try:
        database = build_database(settings, pool_size=database_pool_size(settings, "cli"))
        with ExitStack() as stack:
            # 每段不同的指示文字各建一個 provider（指示文字在 adapter 建立時帶入）；同一段的組共用。
            providers: dict[str | None, EmbeddingProvider] = {}
            for item in variants:
                instruction = item.embedding.query_instruction
                if instruction not in providers:
                    providers[instruction] = stack.enter_context(
                        build_embedding_provider(settings, item.embedding)
                    )
            # 有組打開中文查詢的翻譯（epic-4g）才建翻譯專用的 provider（真的會呼叫模型、記帳、
            # 占 query_translate 的預算）；沒有 Anthropic 金鑰就不評估（ConfigError）。
            translating = [item for item in variants if item.retrieval.query_translate]
            translation = None
            if translating:
                translation = QueryTranslationSetup(
                    provider=stack.enter_context(
                        build_query_translation_provider(
                            settings, translating[0].retrieval.query_translate_timeout_seconds
                        )
                    ),
                    gateway=build_gateway_config(settings, load_models_config()),
                    budget=load_budget_config(),
                    clock=_utc_now,
                )
            setups = [
                EvalVariantSetup(
                    item,
                    RetrievalSetup(
                        embedding=item.embedding,
                        retrieval=item.retrieval,
                        cloud_policy=settings.cloud_policy,
                        provider=providers[item.embedding.query_instruction],
                        clock=_utc_now,
                        translation=translation,
                    ),
                )
                for item in variants
            ]
            comparison = run_search_eval_variants(
                SystemViewer(), database, setups, min_similarities=floors, split=chosen_split
            )
    except ConfigError as exc:
        log.error("設定錯誤，無法評估", problems=exc.problems)
        _fail("設定錯誤，沒有評估：", exc.problems)
    except EvalQueriesMissingError:
        _fail("還沒有評估題目：先用 radar eval import-queries 匯入")
    except EvalSplitEmptyError as exc:
        _fail(
            f"題目裡沒有{SPLIT_LABELS[exc.split]}那一半的題（split={exc.split.value}；沒分組的有"
            f" {exc.unsplit} 題），沒有存這次的評估：在題目檔的 note 標好分組後重新匯入"
        )
    except EvalNothingToRunError as exc:
        _fail(
            "沒有任何一題可以跑（全部跳過），沒有存這次的評估：",
            render_eval_skips(exc.skips, label=terminal_text),
        )
    except SearchQuotaExhaustedError:
        _fail("Workers AI 今天的額度用完了，沒有存這次的評估（明天再跑）")
    except SearchEmbeddingUnavailableError:
        _fail("查詢沒能轉成向量（Workers AI 連不上或回了錯），沒有存這次的評估；細節見日誌")
    except EmbeddingModelMismatchError as exc:
        _fail("向量模型或指示文字的設定對不上，沒有送任何請求：", [str(exc)])
    except Exception as exc:
        # 例外訊息可能含主機與帳號，只記類別名稱。
        log.error("評估失敗", error_type=type(exc).__name__)
        _fail(f"評估失敗（{type(exc).__name__}）；細節見日誌")
    for line in render_search_eval_comparison(comparison, label=terminal_text):
        typer.echo(line)


_SMOKE_SCOPES: dict[str, MemberScope] = {
    RetrievalScope.TRACKED.value: RetrievalScope.TRACKED,
    RetrievalScope.LAB.value: RetrievalScope.LAB,
    RetrievalScope.PERSONAL.value: RetrievalScope.PERSONAL,
}


@eval_app.command("qa-smoke")
def qa_smoke(
    member: Annotated[
        str,
        typer.Option("--member", help="用哪一位既有成員的身分跑（成員 ID，UUID）"),
    ],
    scope: Annotated[
        str,
        typer.Option("--scope", help="問答的範圍：tracked（預設）、lab 或 personal"),
    ] = RetrievalScope.TRACKED.value,
) -> None:
    """跑問答的冒煙題（題目檔只從標準輸入讀：< 題目.csv）。

    欄位：set、query_id、query、expected_route、note（五個都要有，note 可以空）。set 只收
    count（計數題）、rq_request（研究問題請求）、rq_paraphrase（換句話說的研究問題請求）、
    lookalike（容易誤判的正常問題）、no_answer（找不到答案的）、other（其他）；expected_route 只收
    answer、not_found、count_redirect、research_question；query_id 不重複。題目檔有問題：列出列號、
    欄位與原因（不印內容），一題都不跑、退出碼 1。

    用 --member 指定的成員身分逐題問（不扣他的題數、不寫問答紀錄），帳照記；預算用完
    （retrieval_only）、檢索失敗、閘門出了非預期的錯（llm_gateway_error，帳本可能少記）或其他
    非預期的錯就停下、印已經跑完的題目、退出碼 1；跑到一半按 Ctrl+C 也一樣（原因寫「使用者
    中斷」，停在正在跑或下一題）。已經跑了題目、關閉服務連線時才出錯（不論哪一種錯）：報告照印、
    最後一行說明、退出碼 1。題目都跑完之後（收尾、印報告時）按 Ctrl+C：報告照樣印完、最後一行
    說明、退出碼 1。第一題開始之前按 Ctrl+C：和以前一樣直接結束（退出碼 130）。不印問題原文與
    回答內容。

    報告裡「疑似有研究問題的文字」是固定規則的粗篩，會漏也會誤報；「要人工看」那一行列出
    rq_request、rq_paraphrase 兩組落到 answer 的每一題（不論規則有沒有命中），以那一行為準：
    到問答畫面自己問那幾題，看回答有沒有替你寫研究問題。
    """
    configure_logging()
    chosen_scope = _SMOKE_SCOPES.get(scope)
    if chosen_scope is None:
        _fail("--scope 只能是 tracked、lab 或 personal（小寫）")
    try:
        member_id = uuid.UUID(member)
    except ValueError:
        _fail("--member 要是成員 ID（UUID）")
    if sys.stdin is not None and sys.stdin.isatty():
        _fail("沒有給題目檔：從標準輸入串流進來（< 題目.csv）")
    data = typer.get_binary_stream("stdin").read(MAX_FILE_BYTES + 1)
    try:
        settings = load_settings()
        retrieval = load_retrieval_config()
        embedding = load_embedding_config()
        models = load_models_config()
        budget = load_budget_config()
        taxonomy = load_taxonomy()
    except ConfigError as exc:
        log.error("設定錯誤，無法跑冒煙題", problems=exc.problems)
        _fail("設定錯誤，沒有跑：", exc.problems)
    try:
        questions = parse_qa_smoke_csv(data, query_max_length=retrieval.query_max_length)
    except QaSmokeFileError as exc:
        shown = list(exc.problems[:MAX_SMOKE_PROBLEMS_SHOWN])
        if len(exc.problems) > MAX_SMOKE_PROBLEMS_SHOWN:
            shown.append(f"……還有 {len(exc.problems) - MAX_SMOKE_PROBLEMS_SHOWN} 個問題沒有列出")
        _fail(f"題目檔有 {len(exc.problems)} 個問題，一題都沒有跑：", shown)
    progress = SmokeProgress()
    run: SmokeRun | None = None
    closing_error: str | None = None
    wrap_up_error: str | None = None
    with _smoke_interrupts(progress):
        try:
            database = build_database(settings, pool_size=database_pool_size(settings, "cli"))
            viewer = find_smoke_member(SystemViewer(), database, member_id)
            with ExitStack() as stack:
                # 金鑰缺了丟 ConfigError（訊息只有環境變數名稱）；兩個 provider 用完一起關。
                embedding_provider = stack.enter_context(
                    build_embedding_provider(settings, embedding)
                )
                llm_provider = stack.enter_context(build_llm_provider(settings))
                setup = QaSetup(
                    retrieval=RetrievalSetup(
                        embedding=embedding,
                        retrieval=retrieval,
                        cloud_policy=settings.cloud_policy,
                        provider=embedding_provider,
                        clock=_utc_now,
                    ),
                    provider=llm_provider,
                    gateway=build_gateway_config(settings, models),
                    budget=budget,
                    clock=_utc_now,
                    topic_keys=frozenset(item.key for item in taxonomy.items(TaxonomyField.TOPIC)),
                )
                run = run_qa_smoke(
                    viewer, database, setup, questions, scope=chosen_scope, progress=progress
                )
        except BaseException as exc:
            if run is None and not progress.started:
                _smoke_failed_before_running(exc)
            if run is None:
                # 審查 R6-H1：題目開始跑了，跑題的收尾還沒把結果交回來就被打斷——照已經跑完的
                # 題目組報告（還有題目沒跑完時，停在正在跑的那一題）。
                run = progress.snapshot(cut_short_by=exc)
                wrap_up_error = type(exc).__name__
                log.error("冒煙題收尾時中斷", error_type=wrap_up_error)
            else:
                # 審查 R4-H1、R5-H1：已經拿到跑的結果，之後關閉模型或向量服務的連線時才出錯——
                # 不論是哪一種例外（含 ConfigError、SmokeMemberNotFoundError、Ctrl+C），報告照印
                # （要人工看的題號不能跟著消失），最後退出碼 1。例外訊息可能含主機與帳號，只記類別
                # 名稱（ConfigError 也不印 problems）。
                closing_error = type(exc).__name__
                if run.stopped is None:
                    log.error("冒煙題跑完、關閉連線時失敗", error_type=closing_error)
                else:
                    log.error("冒煙題中途停下、關閉連線時也失敗", error_type=closing_error)
        typer.echo(
            "組別："
            + "、".join(f"{item.value}（{label}）" for item, label in SMOKE_SET_LABELS.items())
        )
        for line in render_qa_smoke(run):
            typer.echo(line)
        if closing_error is not None and run.stopped is None:
            typer.echo(
                f"題目都跑完了，但關閉模型或向量服務的連線時出錯（{closing_error}）；細節見日誌"
            )
        elif closing_error is not None:
            # 審查 R5-L1：中途停下（上一行已經印了停在哪裡）之後關閉也出錯，不能說題目都跑完了。
            typer.echo(
                f"中途停下之後，關閉模型或向量服務的連線時也出錯（{closing_error}）；細節見日誌"
            )
        elif run.stopped is None and (
            progress.interrupt_pending or wrap_up_error == KeyboardInterrupt.__name__
        ):
            # 審查 R6-H1：題目都跑完了，收尾或印報告時按了 Ctrl+C——報告照樣印完才結束。
            typer.echo("題目都跑完了，之後按了 Ctrl+C；報告已經完整印出")
        elif run.stopped is None and wrap_up_error is not None:
            typer.echo(f"題目都跑完了，但收尾時出錯（{wrap_up_error}）；細節見日誌")
    if run.stopped is not None or closing_error is not None or wrap_up_error is not None:
        raise typer.Exit(1)
    if progress.interrupt_pending:
        raise typer.Exit(1)


@contextmanager
def _smoke_interrupts(progress: SmokeProgress) -> Iterator[None]:
    """冒煙題的 Ctrl+C（審查 R6-H1、R6-M1）：第一題開始之前、或正在等某一題的問答時，照原本的
    做法丟 `KeyboardInterrupt`（還沒跑就照 Typer 原本的處理結束；跑到一半就停在那一題）；其他時候
    （兩題之間、收尾、關閉連線、印報告）只記下來，下一題不跑，報告印完才以退出碼 1 結束。只在主
    執行緒換（Python 只准主執行緒設訊號處理），離開時換回原本的處理；原本就設成忽略 Ctrl+C
    （SIG_IGN）時不換，照樣忽略。"""
    if (
        threading.current_thread() is not threading.main_thread()
        or signal.getsignal(signal.SIGINT) is signal.SIG_IGN
    ):
        yield
        return

    def handle(signum: int, frame: FrameType | None) -> None:
        if progress.asking or not progress.started:
            raise KeyboardInterrupt
        progress.interrupt_pending = True

    previous = signal.signal(signal.SIGINT, handle)
    try:
        yield
    finally:
        signal.signal(signal.SIGINT, previous)


def _smoke_failed_before_running(exc: BaseException) -> NoReturn:
    """還沒拿到跑的結果時的錯（設定錯誤、找不到成員、其他錯）：訊息維持原樣、一題都沒有印。
    Ctrl+C 等不是 `Exception` 的照原樣往外丟。"""
    if isinstance(exc, ConfigError):
        log.error("設定錯誤，無法跑冒煙題", problems=exc.problems)
        _fail("設定錯誤，沒有跑：", exc.problems)
    if isinstance(exc, SmokeMemberNotFoundError):
        _fail("找不到這位成員，或他不在允許名單；一題都沒有跑")
    if isinstance(exc, Exception):
        # 例外訊息可能含主機與帳號，只記類別名稱。
        log.error("冒煙題失敗", error_type=type(exc).__name__)
        _fail(f"冒煙題失敗（{type(exc).__name__}）；細節見日誌")
    raise exc
