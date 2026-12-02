"""搜尋的評估（Story 4.4、FR-26、FR-27、FR-41、ADR-0005）：匯入題目、跑題、存 `eval_run`。規則與
算法在 `domain/evaluation.py`，SQL 在 `repo/evaluation.py`，指令是 `radar eval`。

- `import_eval_queries`：驗好的題目（`domain/evaluation.parse_eval_queries_csv`）→ 同一個交易裡
  查 DOI 對得到哪些論文（系統的 viewer，看得到全部）→ 對不到的正解跳過、起點對不到或正解一篇不剩的
  題目整題跳過（`plan_eval_import`）→ **整份取代**資料庫裡原本的全部題目（刪掉舊的、寫新的）。題目檔
  是唯一的來源：同一個 `query_id` 重匯就是換成這次的寫法與正解，題目檔裡拿掉的題目資料庫也不再有。
  跳過的列印出來，不中斷。
  - 交易一開始先拿匯入題目的交易級 advisory lock（`EVAL_QUERIES_LOCK_KEY`，審查 H3）：兩個匯入
    同時跑時第二個等第一個 commit 完才查 DOI、刪除、寫入，最後一定只留一份完整的題目檔。等鎖受連線的
    `statement_timeout` 限制。
  - 一題都匯不進去（DOI 全部對不到）時丟 `EvalImportNothingKeptError`（帶跳過的原因）、交易退回，
    **原本的題目不動**（審查 H4：例如匯到錯的環境時不會把舊題組清空）。
- 題目的分組（`eval_query.split`）跟著題目檔一起整份取代；匯入結果多帶各半的題數。
- `run_search_eval_variants`：讀題目（給了 `split` 只留那一半；一題都沒有丟
  `EvalSplitEmptyError`，沒分組的題數印在報告）→ DOI 換成論文 ID（這時才對不到的照樣跳過並印出）→
  每題跑 `services/retrieval.retrieve`（唯一入口；`tracked` 範圍、`actor`（系統的 viewer）的可見
  範圍；`k` 給到 `max_results`，拿到融合後的全部結果）→ 每組設定（`--variant`，epic-4c PR A、
  ADR-0066）× 每個相似度下限 × 每組排名算命中名次 → **一組一筆 `eval_run`**（`results` 的格式和
  單組一樣；`settings` 記這組實際生效的全部可覆蓋設定、`query_split` 記跑了哪一半），各組在同一個
  交易寫入。`run_search_eval` 是只有一組、沒有覆蓋、跑全部題目的單組版。
  - **同一題的全部組 × 全部下限在同一個唯讀、REPEATABLE READ 交易裡跑**（`retrieve(connection=…)`，
    審查 H2）：查詢向量在交易外先算好，交易裡只讀；量測中途有寫入時，同一題各組各個下限的數字仍
    出自同一份資料，差異只來自設定。不同題之間可能讀到不同的資料（快照換了會標
    `snapshot_changed`）。
  - 為什麼用系統的 viewer（不是管理者）：`radar eval` 是主機上的維運指令、不登入，沒有管理者的
    session。`tracked` 的候選對任何成員都一樣（`counted_paper`），差別只在找相似論文的起點，所以
    起點也要在 `tracked` 範圍裡（`repo/papers.find_counted_paper_ids`），不在就整題跳過（審查 M1）。
  - 正解也用同一個 `find_counted_paper_ids`、在同一個交易裡查在不在 `tracked` 範圍：不在的每篇
    在報告印一行警告（`SearchEvalReport.untracked_relevant`，只有題號與 DOI），那一題**照樣算進
    分母**，命中率的算法不變（Kevin 2026-11-28 選甲，K9）。
  - 可以跑的題目是 0 題（全部跳過）時丟 `EvalNothingToRunError`（帶跳過的原因），不存 `eval_run`
    （審查 M3）；中文搜尋題少於 `MIN_CJK_SEARCH_QUESTIONS` 題時照跑、報告印警告。
  - `search` 題：**一題、同一段實際送出的指示文字只轉一次查詢向量**（`embed_retrieval_query`，記帳、
    額度和搜尋一樣），各組與各個下限都用同一個向量重跑 `retrieve`（`query_vector`）。只有指示文字
    不同的組才多轉（不得不：指示文字不同，向量就不同）；其他設定不同的組一律重用。所以 Workers AI
    的用量是「`search` 題數 × 各組不同的指示文字有幾種」次，和下限的個數、其他設定無關。每組用自己
    的 `setup`（CLI 依每段不同的指示文字各建一個 provider，指示文字在 adapter 建立時帶入）；
    `retrieve` 核對向量的指示文字和這組的設定一樣（封條也把指示文字算進去）。每組 provider 的模型
    （`model_id`）與建立時帶的指示文字（唯讀屬性 `query_instruction`）要和這組的設定一樣，讀題目
    之前先全部核對，不同就丟 `EmbeddingModelMismatchError`、一題都不送（審查 H1、Gemini sec 低1；
    `embed_search_query` 送出前也再核對）。
  - **中文查詢的翻譯**（epic-4g、ADR-0068；`--variant` 的 `query_translate`、`vector_query`）：
    有任何一組打開翻譯時，有中日韓文字的 `search` 題**一題只翻一次**
    （`services/query_translation.translate_query`，在交易外、照第一個打開翻譯的組的設定），
    打開翻譯的各組共用同一次翻譯
    （`retrieve(translation=…)`）。翻譯成功、而且有組的向量腿要英文時，英文翻譯也照「每段不同的
    指示文字只轉一次」轉成向量（`english_vector`），各組共用。翻譯失敗的題照原文跑（和搜尋一樣），
    不算錯；英文向量轉不成照查詢向量的規則丟錯（不存半套的 `eval_run`）。報告開頭印翻譯呼叫了
    幾次、成功幾次、失敗幾次（照代碼）、帳本記的費用（`TranslationTally`），不印翻譯結果。
  - `similar` 題：起點 DOI 換成論文 ID 後用 `retrieve(paper_id=…)`（只有向量腿、用存好的向量、不呼叫
    Workers AI、不用額度）。起點被排除或看不到：整題跳過。
  - 額度用完或連不上：丟出原本的錯（不降級、不存半套的 `eval_run`）。
- 日誌只記題數與下限，不記查詢內容。
"""

import uuid
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass, replace
from decimal import Decimal

import structlog

from radar.domain.evaluation import (
    EVAL_QUERIES_LOCK_KEY,
    SET_LEGS,
    EvalFloorResult,
    EvalImportResult,
    EvalQuerySet,
    EvalQuestion,
    EvalQuestionOutcome,
    EvalRunKind,
    EvalSetResult,
    EvalSkip,
    EvalSkipReason,
    EvalSplit,
    EvalUntrackedRelevant,
    EvalVariant,
    EvalVariantRun,
    ParsedEvalQueries,
    SearchEvalComparison,
    SearchEvalReport,
    TranslationTally,
    apply_eval_variant,
    eval_doi_targets,
    eval_results_json,
    eval_run_settings_json,
    plan_eval_import,
    question_outcome,
)
from radar.domain.paper_list import PaperListFilters
from radar.domain.retrieval import (
    RetrievalAnchorNotFoundError,
    RetrievalConfig,
    RetrievalPage,
    RetrievalScope,
    VectorQuery,
    clean_search_query,
    needs_translation,
    query_log_facts,
)
from radar.domain.snapshot import Snapshot
from radar.domain.viewer import SystemViewer
from radar.repo.db import Database
from radar.repo.evaluation import (
    create_eval_queries,
    create_eval_run,
    delete_eval_queries,
    list_eval_queries,
)
from radar.repo.papers import find_counted_paper_ids, find_paper_ids_by_dois
from radar.services.embeddings import EmbeddingModelMismatchError, provider_query_instruction
from radar.services.query_translation import QueryTranslation, translate_query
from radar.services.retrieval import (
    RetrievalSetup,
    SearchQueryVector,
    embed_retrieval_query,
    retrieve,
)

log = structlog.get_logger(__name__)


class EvalQueriesMissingError(LookupError):
    """資料庫裡還沒有任何評估題目（先 `radar eval import-queries`）。"""

    def __init__(self) -> None:
        super().__init__("還沒有評估題目")


class EvalImportNothingKeptError(LookupError):
    """題目檔驗過了，但一題都匯不進去（DOI 都對不到論文）；原本的題目沒有動。`skips` 是原因。"""

    def __init__(self, skips: Sequence[EvalSkip]) -> None:
        self.skips = tuple(skips)
        super().__init__("沒有任何一題可以匯入")


class EvalSplitEmptyError(LookupError):
    """給了 `--split`，但資料庫裡這一半一題都沒有；沒有存 `eval_run`。`unsplit` 是沒分組的題數。"""

    def __init__(self, split: EvalSplit, unsplit: int) -> None:
        self.split = split
        self.unsplit = unsplit
        super().__init__("這一半沒有題目")


class EvalNothingToRunError(LookupError):
    """資料庫裡有題目，但這次一題都跑不了（全部跳過）；沒有存 `eval_run`。`skips` 是原因。"""

    def __init__(self, skips: Sequence[EvalSkip]) -> None:
        self.skips = tuple(skips)
        super().__init__("沒有任何一題可以跑")


def import_eval_queries(
    actor: SystemViewer, database: Database, parsed: ParsedEvalQueries
) -> EvalImportResult:
    """把驗好的題目整份取代資料庫裡的題目（見模組說明），回匯入的結果（含跳過的）。

    Raises:
        TypeError: `actor` 不是 `SystemViewer`。
        EvalImportNothingKeptError: 一題都匯不進去（原本的題目沒有動）。
    """
    if not isinstance(actor, SystemViewer):
        raise TypeError("匯入評估題目只用系統的 viewer")
    with database.transaction() as connection:
        Database.transaction_lock(connection, EVAL_QUERIES_LOCK_KEY)
        found = find_paper_ids_by_dois(actor, connection, eval_doi_targets(parsed.questions))
        kept, skips = plan_eval_import(parsed.questions, frozenset(found))
        if not kept:
            raise EvalImportNothingKeptError(skips)
        replaced = delete_eval_queries(connection)
        create_eval_queries(connection, kept)
    imported = {
        query_set: sum(1 for question in kept if question.query_set is query_set)
        for query_set in EvalQuerySet
    }
    splits = {
        split: count
        for split in EvalSplit
        if (count := sum(1 for question in kept if question.split is split))
    }
    log.info(
        "評估題目已匯入",
        search=imported[EvalQuerySet.SEARCH],
        similar=imported[EvalQuerySet.SIMILAR],
        skipped=len(skips),
        replaced=replaced,
        **{f"split_{split.value}": count for split, count in splits.items()},
    )
    return EvalImportResult(
        imported=imported,
        relevant=sum(len(question.relevant) for question in kept),
        replaced=replaced,
        skips=skips,
        blank_lines=parsed.blank_lines,
        splits=splits,
    )


@dataclass(frozen=True, slots=True)
class EvalVariantSetup:
    """一組設定（`domain/evaluation.EvalVariant`）和照它組好的 `RetrievalSetup`：`setup.embedding`、
    `setup.retrieval` 要就是這組套用後的設定，`setup.provider` 要是用這組的 `embedding` 建的（指示
    文字在 adapter 建立時帶入）。"""

    variant: EvalVariant
    setup: RetrievalSetup


@dataclass(frozen=True, slots=True)
class _Prepared:
    question: EvalQuestion
    relevant_ids: frozenset[uuid.UUID]
    relevant_dois: dict[uuid.UUID, str]  # 正解的論文 ID → DOI（印不在 tracked 範圍的警告用）
    anchor_id: uuid.UUID | None


@dataclass(frozen=True, slots=True)
class _Chosen:
    """這次要跑的題目（已經照 `split` 篩過）與分半的題數。"""

    prepared: list[_Prepared]
    skips: list[EvalSkip]
    split_questions: int
    unsplit_questions: int


def _prepare(actor: SystemViewer, database: Database, split: EvalSplit | None) -> _Chosen:
    with database.read_only_snapshot_transaction() as connection:
        questions = list_eval_queries(actor, connection)
        if not questions:
            raise EvalQueriesMissingError()
        unsplit = 0
        if split is not None:
            unsplit = sum(1 for question in questions if question.split is None)
            questions = [question for question in questions if question.split is split]
            if not questions:
                raise EvalSplitEmptyError(split, unsplit)
        found = find_paper_ids_by_dois(actor, connection, eval_doi_targets(questions))
    prepared: list[_Prepared] = []
    skips: list[EvalSkip] = []
    for question in questions:
        anchor_id = None
        if question.query_set is EvalQuerySet.SIMILAR:
            anchor_id = found.get(question.query)
            if anchor_id is None:
                skips.append(
                    EvalSkip(
                        question.query_set,
                        question.query_id,
                        question.query,
                        EvalSkipReason.ANCHOR_NOT_FOUND,
                    )
                )
                continue
        relevant_dois: dict[uuid.UUID, str] = {}
        for item in question.relevant:
            paper_id = found.get(item.doi)
            if paper_id is None:
                skips.append(
                    EvalSkip(
                        question.query_set,
                        question.query_id,
                        item.doi,
                        EvalSkipReason.RELEVANT_NOT_FOUND,
                    )
                )
            else:
                relevant_dois.setdefault(paper_id, item.doi)
        if not relevant_dois:
            skips.append(
                EvalSkip(
                    question.query_set, question.query_id, None, EvalSkipReason.NO_RELEVANT_LEFT
                )
            )
            continue
        prepared.append(_Prepared(question, frozenset(relevant_dois), relevant_dois, anchor_id))
    return _Chosen(
        prepared,
        skips,
        split_questions=len(questions) if split is not None else 0,
        unsplit_questions=unsplit,
    )


def _setup_for(setup: RetrievalSetup, min_similarity: Decimal) -> RetrievalSetup:
    """同一份設定、換一個相似度下限（照 `RetrievalConfig` 的規則重新驗）。"""
    values = setup.retrieval.model_dump()
    values["vector_min_similarity"] = min_similarity
    return replace(setup, retrieval=RetrievalConfig.model_validate(values))


def run_search_eval(
    actor: SystemViewer,
    database: Database,
    setup: RetrievalSetup,
    *,
    min_similarities: Sequence[Decimal],
) -> SearchEvalReport:
    """只有一組、沒有覆蓋、跑全部題目（以前的 `radar eval search`）：`run_search_eval_variants` 的
    單組版，回那一組的結果（存一筆 `eval_run`）。例外同 `run_search_eval_variants`。"""
    variant = apply_eval_variant(1, (), embedding=setup.embedding, retrieval=setup.retrieval)
    comparison = run_search_eval_variants(
        actor,
        database,
        [EvalVariantSetup(variant, setup)],
        min_similarities=min_similarities,
    )
    return comparison.runs[0].report


def run_search_eval_variants(
    actor: SystemViewer,
    database: Database,
    variants: Sequence[EvalVariantSetup],
    *,
    min_similarities: Sequence[Decimal],
    split: EvalSplit | None = None,
) -> SearchEvalComparison:
    """跑評估題目（`split` 給了只跑那一半）、每組設定存一筆 `eval_run`（同一個交易），回全部的
    結果（見模組說明）。`variants` 是要比的各組（至少一組，第幾組照順序 1 起）；`min_similarities`
    是要比的相似度下限（至少一個；由小到大、不重複，`domain/evaluation.parse_min_similarities`
    產生），每組都跑每個下限。

    Raises:
        TypeError: `actor` 不是 `SystemViewer`。
        ValueError: `min_similarities` 是空的、有重複，或有不合法的值；`variants` 是空的、編號不是
            1、2、3…、組的設定和它的 `setup` 對不上，或各組的向量模型不同。
        EmbeddingModelMismatchError: 某一組的 provider 的模型或建立時帶的指示文字和這組的設定不同
            （還沒讀題目、沒送任何查詢）。
        EvalQueriesMissingError: 還沒有任何評估題目。
        EvalSplitEmptyError: 給了 `split`，但這一半一題都沒有。
        EvalNothingToRunError: 有題目但一題都跑不了（沒有存 `eval_run`）。
        SearchQuotaExhaustedError: Workers AI 今天的額度用完了（沒有存 `eval_run`）。
        SearchEmbeddingUnavailableError: 查詢沒能轉成向量（沒有存 `eval_run`）。
    """
    if not isinstance(actor, SystemViewer):
        raise TypeError("評估只用系統的 viewer")
    floors = tuple(min_similarities)
    if not floors or len(set(floors)) != len(floors):
        raise ValueError("min_similarities 要至少一個、不重複")
    chosen_variants = tuple(variants)
    _check_variants(chosen_variants)
    split = None if split is None else EvalSplit(split)
    # 每組 × 每個下限的設定（照 `RetrievalConfig` 的規則重新驗）。
    setups = {
        (index, floor): _setup_for(item.setup, floor)
        for index, item in enumerate(chosen_variants)
        for floor in floors
    }
    # 每段不同的指示文字（照組的順序）→ 用哪一組的設定轉查詢向量（那一組的 provider 帶著這段
    # 指示文字）。只有指示文字不同才多轉；其他設定不同的組重用同一個向量。
    embedders: dict[str | None, RetrievalSetup] = {}
    for entry in chosen_variants:
        embedders.setdefault(entry.setup.embedding.query_instruction, entry.setup)
    # 中文查詢的翻譯（epic-4g）：照第一個打開翻譯的組的設定翻（一題一次，各組共用）；英文翻譯的向量
    # 也照每段不同的指示文字只轉一次（只算向量腿要英文的組）。
    translators = [
        entry.setup for entry in chosen_variants if entry.setup.retrieval.query_translate
    ]
    translator = translators[0] if translators else None
    english_embedders: dict[str | None, RetrievalSetup] = {}
    for setup in translators:
        if setup.retrieval.vector_query is not VectorQuery.ORIGINAL:
            english_embedders.setdefault(setup.embedding.query_instruction, setup)
    started_at = chosen_variants[0].setup.clock()
    chosen = _prepare(actor, database, split)
    prepared, skips = chosen.prepared, chosen.skips
    search_questions = sum(1 for item in prepared if item.question.query_set is EvalQuerySet.SEARCH)
    log.info(
        "評估：開始",
        questions=len(prepared),
        floors=[str(floor) for floor in floors],
        variants=len(chosen_variants),
        split=None if split is None else split.value,
        # 這次要轉幾次查詢向量（search 題數 × 不同的指示文字數）：Workers AI 的用量。
        planned_query_embeddings=search_questions * len(embedders),
        translating=translator is not None,
    )

    keys = list(setups)
    outcomes: dict[tuple[int, Decimal], dict[EvalQuerySet, list[EvalQuestionOutcome]]] = {
        key: {query_set: [] for query_set in EvalQuerySet} for key in keys
    }
    snapshots: list[Snapshot | None] = []
    filters = PaperListFilters()  # 預設的範圍就是 tracked，其他條件不限
    untracked: list[EvalUntrackedRelevant] = []
    ran = 0
    cjk_search = 0
    translations: list[QueryTranslation] = []
    for item in prepared:
        question = item.question
        legs = SET_LEGS[question.query_set]
        vectors: dict[str | None, SearchQueryVector] | None = None
        translated: _Translated | None = None
        if question.query_set is EvalQuerySet.SEARCH:
            # 查詢向量在交易外先算好：每段不同的指示文字只轉一次，各組與各個下限共用（不重複用
            # Workers AI 的額度）。
            vectors = {
                instruction: embed_retrieval_query(actor, database, embedder, question.query)
                for instruction, embedder in embedders.items()
            }
            if translator is not None:
                translated = _translate(actor, database, translator, english_embedders, question)
                if translated is not None:
                    translations.append(translated.translation)
        try:
            ran_question = _run_question(
                actor, database, setups, keys, item, vectors, filters, translated
            )
        except RetrievalAnchorNotFoundError:
            ran_question = EvalSkipReason.ANCHOR_UNAVAILABLE
        if isinstance(ran_question, EvalSkipReason):
            skips.append(
                EvalSkip(question.query_set, question.query_id, question.query, ran_question)
            )
            continue
        pages, untracked_ids = ran_question
        # 不在 tracked 範圍的正解只印警告，照樣算進分母（K9，見模組說明）。
        untracked += [
            EvalUntrackedRelevant(question.query_set, question.query_id, item.relevant_dois[pid])
            for pid in sorted(untracked_ids, key=lambda pid: item.relevant_dois[pid])
        ]
        ran += 1
        if (
            question.query_set is EvalQuerySet.SEARCH
            and query_log_facts(question.query)["query_has_cjk"]
        ):
            cjk_search += 1
        # 同一題的全部組與下限在同一個交易裡讀，快照一定相同，記一次就好。
        snapshots.append(pages[keys[0]].snapshot)
        for key in keys:
            outcomes[key][question.query_set].append(
                question_outcome(question.query_id, pages[key].hits, item.relevant_ids, legs)
            )
    if ran == 0:
        log.info("評估：沒有可以跑的題目", skipped=len(skips))
        raise EvalNothingToRunError(skips)

    first = snapshots[0] if snapshots else None
    snapshot_changed = len({None if s is None else s.id for s in snapshots}) > 1
    # 跑了哪幾組題目：這次要跑的題目裡有的組（整題跳過的也算，紀錄看得出那一組這次沒有可跑的題）。
    present = {item.question.query_set for item in prepared} | {s.query_set for s in skips}
    query_sets = [query_set for query_set in EvalQuerySet if query_set in present]
    finished_at = chosen_variants[0].setup.clock()
    drafts = [
        SearchEvalReport(
            eval_run_id=uuid.UUID(int=0),
            model_id=item.setup.embedding.model_id,
            snapshot_id=None if first is None else first.id,
            snapshot_number=None if first is None else first.number,
            snapshot_changed=snapshot_changed,
            query_count=ran,
            cjk_search_questions=cjk_search,
            floors=tuple(
                EvalFloorResult(
                    min_similarity=floor,
                    sets=tuple(
                        EvalSetResult(query_set, tuple(outcomes[(index, floor)][query_set]))
                        for query_set in EvalQuerySet
                        if outcomes[(index, floor)][query_set]
                    ),
                )
                for floor in floors
            ),
            skips=tuple(skips),
            started_at=started_at,
            finished_at=finished_at,
            untracked_relevant=tuple(untracked),
        )
        for index, item in enumerate(chosen_variants)
    ]
    # 各組一筆 `eval_run`，同一個交易寫入（要嘛全部存、要嘛都沒存）。
    with database.transaction() as connection:
        run_ids = [
            create_eval_run(
                connection,
                kind=EvalRunKind.SEARCH,
                query_sets=query_sets,
                min_similarities=floors,
                embedding_model_id=draft.model_id,
                snapshot_id=draft.snapshot_id,
                query_count=ran,
                results=eval_results_json(draft),
                settings=eval_run_settings_json(item.variant, variant_count=len(chosen_variants)),
                query_split=split,
                started_at=started_at,
                finished_at=finished_at,
            )
            for draft, item in zip(drafts, chosen_variants, strict=True)
        ]
    log.info(
        "評估：結束",
        eval_run_ids=[str(run_id) for run_id in run_ids],
        questions=ran,
        skipped=len(skips),
        untracked_relevant=len(untracked),
    )
    return SearchEvalComparison(
        runs=tuple(
            EvalVariantRun(item.variant, replace(draft, eval_run_id=run_id))
            for item, draft, run_id in zip(chosen_variants, drafts, run_ids, strict=True)
        ),
        split=split,
        split_questions=chosen.split_questions,
        unsplit_questions=chosen.unsplit_questions,
        search_questions=search_questions,
        instructions=len(embedders),
        translation=None if translator is None else _tally(translations),
    )


@dataclass(frozen=True, slots=True)
class _Translated:
    """一題的翻譯（各組共用）與英文翻譯的向量（每段不同的指示文字一個；翻譯失敗時是空的）。"""

    translation: QueryTranslation
    english_vectors: dict[str | None, SearchQueryVector]


def _translate(
    actor: SystemViewer,
    database: Database,
    translator: RetrievalSetup,
    english_embedders: dict[str | None, RetrievalSetup],
    question: EvalQuestion,
) -> _Translated | None:
    """（交易外）有中日韓文字的 `search` 題翻一次、翻譯成功時把英文轉成向量；不用翻回 None。"""
    text = clean_search_query(question.query, max_length=translator.retrieval.query_max_length)
    if not needs_translation(text):
        return None
    translation = translate_query(database, translator.translation, translator.retrieval, text)
    english: dict[str | None, SearchQueryVector] = {}
    if translation.text is not None:
        english = {
            instruction: embed_retrieval_query(actor, database, embedder, translation.text)
            for instruction, embedder in english_embedders.items()
        }
    return _Translated(translation, english)


def _tally(translations: Sequence[QueryTranslation]) -> TranslationTally:
    """這次評估的翻譯統計（題數、呼叫幾次、成功與失敗、帳本的費用）。"""
    failures = Counter(item.reason.value for item in translations if item.reason is not None)
    return TranslationTally(
        questions=len(translations),
        calls=sum(1 for item in translations if item.called),
        succeeded=sum(1 for item in translations if item.succeeded),
        failures=tuple(sorted(failures.items())),
        cost_usd=sum(
            (item.cost_usd for item in translations if item.cost_usd is not None), Decimal(0)
        ),
    )


def _check_variants(variants: Sequence[EvalVariantSetup]) -> None:
    """各組要編號 1、2、3…，`setup` 用的就是這組套用後的設定，向量模型都一樣（比的是同一個模型的
    不同設定；`retrieve` 只比 `setup.embedding.model_id` 的向量）。

    每組 provider 的模型（`model_id`）與建立時帶的指示文字也要和這組的設定一樣（審查 H1；模型是
    Gemini 審查 sec 低1）：這裡在讀題目、送任何查詢之前先全部核對一次，任何一組對不上就丟
    `EmbeddingModelMismatchError`（一次都不送、不記帳；不會第 1 組送完才發現第 2 組接錯）；
    `services/embeddings.embed_search_query` 送出前還會再核對一次。"""
    if not variants:
        raise ValueError("variants 要至少一組")
    if [item.variant.number for item in variants] != list(range(1, len(variants) + 1)):
        raise ValueError("variants 的編號要是 1、2、3…")
    for item in variants:
        if item.setup.embedding != item.variant.embedding:
            raise ValueError(f"第 {item.variant.number} 組的 embedding 設定和 setup 對不上")
        if item.setup.retrieval != item.variant.retrieval:
            raise ValueError(f"第 {item.variant.number} 組的 retrieval 設定和 setup 對不上")
    if len({item.setup.embedding.model_id for item in variants}) != 1:
        raise ValueError("各組的向量模型要一樣")
    for item in variants:
        if item.setup.provider.model_id != item.setup.embedding.model_id:
            raise EmbeddingModelMismatchError(
                f"第 {item.variant.number} 組的 provider 的模型和這組的 model_id 不同"
            )
        instruction = item.setup.embedding.query_instruction
        if provider_query_instruction(item.setup.provider) != instruction:
            raise EmbeddingModelMismatchError(
                f"第 {item.variant.number} 組的 provider 帶的指示文字和這組的"
                " query_instruction 不同"
            )


def _run_question(
    actor: SystemViewer,
    database: Database,
    setups: dict[tuple[int, Decimal], RetrievalSetup],
    keys: Sequence[tuple[int, Decimal]],
    item: _Prepared,
    vectors: dict[str | None, SearchQueryVector] | None,
    filters: PaperListFilters,
    translated: _Translated | None,
) -> tuple[dict[tuple[int, Decimal], RetrievalPage], frozenset[uuid.UUID]] | EvalSkipReason:
    """一題的全部組 × 全部下限在同一個唯讀、REPEATABLE READ 交易裡跑（見模組說明）；回（每組每個
    下限的結果, 不在 `tracked` 範圍的正解 ID）。起點不在 `tracked` 範圍時回跳過的原因。

    Raises:
        RetrievalAnchorNotFoundError: 找相似論文的起點被排除或看不到。
    """
    pages: dict[tuple[int, Decimal], RetrievalPage] = {}
    with database.read_only_snapshot_transaction() as connection:
        if vectors is not None:
            for key in keys:
                setup = setups[key]
                instruction = setup.embedding.query_instruction
                # 打開翻譯的組才帶翻譯（共用同一次）；向量腿要英文的組再帶英文翻譯的向量。
                translation: QueryTranslation | None = None
                english_vector: SearchQueryVector | None = None
                if translated is not None and setup.retrieval.query_translate:
                    translation = translated.translation
                    if (
                        translation.text is not None
                        and setup.retrieval.vector_query is not VectorQuery.ORIGINAL
                    ):
                        english_vector = translated.english_vectors[instruction]
                pages[key] = retrieve(
                    actor,
                    database,
                    setup,
                    query=item.question.query,
                    # 這組實際送出的指示文字轉的那一個（`retrieve` 也會核對）。
                    query_vector=vectors[instruction],
                    translation=translation,
                    english_vector=english_vector,
                    scope=RetrievalScope.TRACKED,
                    filters=filters,
                    k=setup.retrieval.max_results,
                    connection=connection,
                )
        else:
            assert item.anchor_id is not None
            for key in keys:
                setup = setups[key]
                pages[key] = retrieve(
                    actor,
                    database,
                    setup,
                    paper_id=item.anchor_id,
                    scope=RetrievalScope.TRACKED,
                    filters=filters,
                    k=setup.retrieval.max_results,
                    connection=connection,
                )
            # 起點也要在 tracked 範圍（候選本來就只有 tracked 的論文；審查 M1）。
            if item.anchor_id not in find_counted_paper_ids(actor, connection, [item.anchor_id]):
                return EvalSkipReason.ANCHOR_NOT_TRACKED
        # 正解不在 tracked 範圍：只回來印警告，不跳過（K9）。
        counted = find_counted_paper_ids(actor, connection, item.relevant_ids)
        return pages, item.relevant_ids - counted
