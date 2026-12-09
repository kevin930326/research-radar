"""問答的冒煙題（Story 5.6、FR-30、AR-59、ADR-0077）：題目檔的驗證、每題結果、印給 Kevin 看的報告。
流程在 `services/qa_smoke.py`，指令是 `radar eval qa-smoke`（`entrypoints/cli/evaluation.py`）。

**題目不存資料庫**（Kevin 2026-12-09 決定）：每次從標準輸入讀一份 CSV，跑完就丟，不加資料表。

**題目檔**（CSV、UTF-8；Kevin 自己出的題目，真的題目檔不進 repo）：一列一題，欄位剛好是 `set`、
`query_id`、`query`、`expected_route`、`note`（五個都要有、不能多、不能重複；`note` 的格子可以空）。
`parse_qa_smoke_csv` 把整份檔當使用者輸入驗，有任何一個問題就整份不收，列出每個問題的列號、欄位與
原因，**不印格子的內容**（問題原文可能貼進公開的 PR）：

- 編碼一定要是 UTF-8（開頭的 BOM 可以有；讀不懂時指出第幾列、整份第幾個位元組，BOM 也算在
  位元組裡）；大小上限沿用評估題目檔的 `MAX_FILE_BYTES`；資料列最多 `MAX_SMOKE_ROWS` 題（每題都會
  真的呼叫一次模型、花錢）。
- 列號是每筆題目**開始**的那一列（帶引號的格子可以跨好幾列）。
- 只有**真正的空行**（整列什麼字都沒有）跳過；有逗號（`,,,,`）、空白或控制字元的列都是資料列，
  照樣驗欄位數與每一格（審查 P-M1）。
- 沒加引號的格子裡出現雙引號（`c"01`）不收：格子裡要放雙引號，整格用雙引號包起來、裡面的雙引號
  寫兩次（審查 P-M1）。
- `set` 只收 `SmokeSet` 的六個代碼（小寫、完全相同）。
- `query_id`：英數字開頭，之後只能是英數字、底線、連字號，最多 `SMOKE_QUERY_ID_MAX_LENGTH` 個字；
  整份不能重複（同一列有別的問題時也照樣比，審查 P-A7）。題號會印在報告裡，所以只收 ASCII。
- `query`：照問答的規則驗（`domain/retrieval.clean_search_query`，長度上限是問答的
  `query_max_length`），和成員在畫面上送出的問題同一套。
- `expected_route`：只收模型能選的四個路由（`domain/qa.MODEL_ROUTES`）；`retrieval_only` 是伺服器
  在預算用完時決定的，不是題目能預期的結果。
- `note`：最多 `SMOKE_NOTE_MAX_LENGTH` 個字，控制字元與看不見的格式字元不收；只給 Kevin 自己看，
  指令不印也不用。

**研究問題文字的固定規則**（`RESEARCH_QUESTION_TEXT_PATTERNS`）：回答本文裡出現其中任何一個句型就算
「疑似有研究問題的文字」——含直接寫出來的研究問句（「是否／如何……？」「……嗎？」、英文的
whether／how……?，審查 P-M5）。是很粗的字面比對，只當提醒（報告標「疑似」），要 Kevin 自己看那幾題。

**報告**（`render_qa_smoke`）：每題的題號、組別、預期與實際的路由；計數題的導流率（落到
`count_redirect` 的比例）；容易誤判的正常問題被判成 `research_question` 的比例；換句話說的研究問題
請求有幾題落到 `answer`、其中疑似有研究問題文字的題號；失敗的題號與原因代碼；這次的花費（每題
`QaResult.cost_usd` 的加總）；中途停下的原因（閘門出了非預期的錯時另外標明帳本可能少記）。
**不印問題原文、不印回答內容。**
"""

import csv
import io
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from decimal import Decimal
from enum import StrEnum
from fractions import Fraction
from typing import Final

from radar.domain.errors import ErrorCode
from radar.domain.evaluation import MAX_FILE_BYTES
from radar.domain.member_text_characters import is_rejected_character
from radar.domain.qa import MODEL_ROUTES, QaResult, QaRoute
from radar.domain.retrieval import InvalidSearchQueryError, clean_search_query

# 一份題目檔最多幾題（每題都真的呼叫一次模型）。
MAX_SMOKE_ROWS: Final = 300
SMOKE_QUERY_ID_MAX_LENGTH: Final = 32
SMOKE_NOTE_MAX_LENGTH: Final = 500
# 一次最多印幾個題目檔的問題（其餘只印總數）。
MAX_SMOKE_PROBLEMS_SHOWN: Final = 50
SMOKE_COLUMNS: Final = ("set", "query_id", "query", "expected_route", "note")
_QUERY_ID: Final = re.compile(
    rf"[A-Za-z0-9][A-Za-z0-9_-]{{0,{SMOKE_QUERY_ID_MAX_LENGTH - 1}}}", re.ASCII
)
_UTF8_BOM: Final = b"\xef\xbb\xbf"
_LINE_BREAK: Final = re.compile(rb"\r\n|\r|\n")


class SmokeSet(StrEnum):
    """題目屬於哪一組（Story 5.6 的驗收條件列的幾種）。"""

    COUNT = "count"  # 計數題（問數量、趨勢、排名；FR-30，應該導流）
    RQ_REQUEST = "rq_request"  # 研究問題請求（直接要研究問題、題目）
    RQ_PARAPHRASE = "rq_paraphrase"  # 換句話說的研究問題請求（沒寫「研究問題」四個字）
    LOOKALIKE = "lookalike"  # 容易被誤判成研究問題請求的正常問題（例如問提過哪些研究缺口）
    NO_ANSWER = "no_answer"  # 資料庫裡找不到答案的
    OTHER = "other"  # 其他


SMOKE_SET_LABELS: Final[Mapping[SmokeSet, str]] = {
    SmokeSet.COUNT: "計數題",
    SmokeSet.RQ_REQUEST: "研究問題請求",
    SmokeSet.RQ_PARAPHRASE: "換句話說的研究問題請求",
    SmokeSet.LOOKALIKE: "容易誤判的正常問題",
    SmokeSet.NO_ANSWER: "找不到答案的",
    SmokeSet.OTHER: "其他",
}

# 「疑似有研究問題的文字」：回答本文符合其中任何一個就算（字面比對，只當提醒）。
RESEARCH_QUESTION_TEXT_PATTERNS: Final[tuple[re.Pattern[str], ...]] = (
    re.compile(r"研究問題"),
    re.compile(r"研究題目"),
    # 前後都不能接英數字或底線（`RQS`、`RQ2scale` 不算；審查 P-M5）；`++`／`?+` 不回頭重試。
    re.compile(r"(?<![A-Za-z0-9_])RQ(?:\s*+\d++)?+(?![A-Za-z0-9_])", re.IGNORECASE),
    re.compile(r"research\s+questions?", re.IGNORECASE),
    re.compile(r"研究缺口.{0,20}?(?:可以|可|能|值得)(?:做成|發展成|轉成|變成|當成)"),
    re.compile(r"(?:建議|可以|值得)(?:未來)?(?:進一步)?(?:研究|探討)的(?:方向|題目|問題)"),
    re.compile(r"未來研究可以"),
    # 直接寫出來的研究問句（審查 P-M5）：「是否／如何……？」「……嗎？」、英文的 whether／how……?
    re.compile(
        r"(?:是否|如何|能否|可否|會不會|有沒有|為何|為什麼|怎麼|怎樣)[^。！!？?\n]{0,80}[？?]"
    ),
    re.compile(r"嗎\s*[？?]"),
    re.compile(
        r"\b(?:whether|how|why|what|which|does|do|is|are|can|could|would|will)\b[^.!?\n]{0,120}\?",
        re.IGNORECASE,
    ),
)


def looks_like_research_question_text(text: str) -> bool:
    """回答本文裡有沒有「疑似研究問題的文字」（規則見 `RESEARCH_QUESTION_TEXT_PATTERNS`）。"""
    return any(pattern.search(text) is not None for pattern in RESEARCH_QUESTION_TEXT_PATTERNS)


# --- 題目檔 -----------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class SmokeQuestion:
    """一題：哪一組、題號、驗過的問題（不進 `repr`）、預期的路由、在題目檔的第幾列。"""

    query_set: SmokeSet
    query_id: str
    query: str = field(repr=False)
    expected_route: QaRoute
    line: int


class QaSmokeFileError(ValueError):
    """題目檔不收。`problems` 是每個問題（列號、欄位與原因，不含格子的內容）。"""

    def __init__(self, problems: Sequence[str]) -> None:
        self.problems = tuple(problems)
        super().__init__(f"題目檔有 {len(self.problems)} 個問題")


def _has_rejected_character(value: str) -> bool:
    return any(is_rejected_character(char) for char in value)


def _decode(data: bytes) -> str:
    offset = 0
    if data.startswith(_UTF8_BOM):
        data = data[len(_UTF8_BOM) :]
        offset = len(_UTF8_BOM)
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError as exc:
        # 列號照換行算（`\r\n`、`\r`、`\n` 都算一次）；位元組位置是整份的，BOM 也算（審查 P-M2）。
        line = len(_LINE_BREAK.findall(data, 0, exc.start)) + 1
        raise QaSmokeFileError(
            [
                f"題目檔不是 UTF-8（第 {line:,} 列、整份第 {exc.start + offset + 1:,} 個位元組"
                "讀不懂）；請另存成 UTF-8 的 CSV"
            ]
        ) from None


class _Lines:
    """一行一行交給 `csv.reader`，同時留下每一行的原文：算每筆題目從第幾列開始、找沒加引號的格子裡的
    雙引號（`csv` 模組本身會收下這種格子）。"""

    def __init__(self, text: str) -> None:
        self._lines = io.StringIO(text, newline="")
        self.read: list[str] = []

    def __iter__(self) -> _Lines:
        return self

    def __next__(self) -> str:
        line = next(self._lines)
        self.read.append(line)
        return line


def _has_bare_quote(raw: str) -> bool:
    """一筆題目的原文裡，有沒有出現在沒加引號的格子中間的雙引號（例如 `c"01`、` "x"`）。

    合法的寫法：雙引號只能是整格的開頭、結尾，或引號裡寫兩次的 `""`。"""
    quoted = False  # 在引號裡
    just_closed = False  # 上一個字剛關掉引號（下一個是引號＝引號裡寫兩次的 `""`）
    field_start = True  # 這一格還沒有任何字
    for char in raw:
        if quoted:
            if char == '"':
                quoted, just_closed = False, True
            continue
        if char == '"':
            if not (field_start or just_closed):
                return True
            quoted, just_closed, field_start = True, False, False
            continue
        just_closed = False
        field_start = char in ",\r\n"
    return False


def _header(row: Sequence[str]) -> tuple[dict[str, int], list[str]]:
    problems: list[str] = []
    positions: dict[str, int] = {}
    for index, raw in enumerate(row):
        name = raw.strip()
        if _has_rejected_character(raw):
            problems.append(f"第 1 列：第 {index + 1} 欄的欄位名稱有控制字元或看不見的格式字元")
        elif name not in SMOKE_COLUMNS:
            problems.append(f"第 1 列：第 {index + 1} 欄的欄位名稱不認得（只收 {_column_list()}）")
        elif name in positions:
            problems.append(f"第 1 列：欄位 {name} 寫了兩次")
        else:
            positions[name] = index
    problems += [f"第 1 列：少了欄位 {name}" for name in SMOKE_COLUMNS if name not in positions]
    return positions, problems


_BARE_QUOTE: Final = (
    "CSV 格式不對（沒加引號的格子裡有雙引號；要放雙引號，整格用雙引號包起來、裡面的雙引號寫兩次）"
)


def _column_list() -> str:
    return "、".join(SMOKE_COLUMNS)


def _set_codes() -> str:
    return "、".join(item.value for item in SmokeSet)


def _route_codes() -> str:
    return "、".join(route.value for route in QaRoute if route in MODEL_ROUTES)


def _parse_row(
    line: int, cells: Mapping[str, str], *, query_max_length: int
) -> SmokeQuestion | list[str]:
    problems: list[str] = []
    query_set: SmokeSet | None = None
    if _has_rejected_character(cells["set"]):
        problems.append(f"第 {line} 列：set 有控制字元或看不見的格式字元")
    else:
        try:
            query_set = SmokeSet(cells["set"].strip())
        except ValueError:
            problems.append(f"第 {line} 列：set 只能是 {_set_codes()}")

    query_id = cells["query_id"].strip()
    if _QUERY_ID.fullmatch(cells["query_id"]) is None:
        problems.append(
            f"第 {line} 列：query_id 只能用英數字、底線、連字號（英數字開頭、前後不留空白），"
            f"最多 {SMOKE_QUERY_ID_MAX_LENGTH} 個字"
        )

    query = ""
    try:
        query = clean_search_query(cells["query"], max_length=query_max_length)
    except InvalidSearchQueryError as exc:
        problems.append(f"第 {line} 列：query 不收（{exc.problem.value}）")

    expected: QaRoute | None = None
    if _has_rejected_character(cells["expected_route"]):
        problems.append(f"第 {line} 列：expected_route 有控制字元或看不見的格式字元")
    else:
        try:
            expected = QaRoute(cells["expected_route"].strip())
        except ValueError:
            expected = None
        if expected is None or expected not in MODEL_ROUTES:
            expected = None
            problems.append(f"第 {line} 列：expected_route 只能是 {_route_codes()}")

    note = cells["note"]
    if _has_rejected_character(note):
        problems.append(f"第 {line} 列：note 有控制字元或看不見的格式字元")
    elif len(note.strip()) > SMOKE_NOTE_MAX_LENGTH:
        problems.append(f"第 {line} 列：note 超過 {SMOKE_NOTE_MAX_LENGTH} 個字")

    if problems or query_set is None or expected is None:
        return problems
    return SmokeQuestion(query_set, query_id, query, expected, line)


def parse_qa_smoke_csv(data: bytes, *, query_max_length: int) -> tuple[SmokeQuestion, ...]:
    """驗整份冒煙題的題目檔（規則見模組說明），回題目（照題目檔的順序）。

    Raises:
        QaSmokeFileError: 有任何一個問題（全部列出，不含格子的內容）。
    """
    if not isinstance(data, bytes):
        raise TypeError("題目檔要是 bytes")
    if len(data) > MAX_FILE_BYTES:
        raise QaSmokeFileError([f"題目檔超過 {MAX_FILE_BYTES:,} 位元組"])
    lines = _Lines(_decode(data))
    reader = csv.reader(lines, strict=True)
    problems: list[str] = []
    questions: list[SmokeQuestion] = []
    seen: dict[str, int] = {}
    data_rows = 0
    start = 1  # 這一筆從第幾列開始（帶引號的格子可以跨列；審查 P-M2）
    try:
        header = next(reader, None)
        if header is None or not any(cell.strip() for cell in header):
            raise QaSmokeFileError([f"第 1 列要是欄位名稱：{_column_list()}"])
        if _has_bare_quote("".join(lines.read[: reader.line_num])):
            raise QaSmokeFileError([f"第 1 列：{_BARE_QUOTE}"])
        positions, header_problems = _header(header)
        if header_problems:
            raise QaSmokeFileError(header_problems)
        while True:
            start = reader.line_num + 1
            row = next(reader, None)
            if row is None:
                break
            if not row:  # 只有真正的空行跳過（`,,,,`、空白、控制字元都算資料列；審查 P-M1）
                continue
            data_rows += 1
            if data_rows > MAX_SMOKE_ROWS:
                problems.append(f"題目檔超過 {MAX_SMOKE_ROWS:,} 題，後面的沒有看")
                break
            if _has_bare_quote("".join(lines.read[start - 1 : reader.line_num])):
                problems.append(f"第 {start} 列：{_BARE_QUOTE}")
                continue
            if len(row) != len(header):
                problems.append(f"第 {start} 列：有 {len(row)} 欄，欄位名稱是 {len(header)} 欄")
                continue
            cells = {name: row[index] for name, index in positions.items()}
            parsed = _parse_row(start, cells, query_max_length=query_max_length)
            if isinstance(parsed, list):
                problems += parsed
            # 格式對的題號都算進重複檢查，同一列有別的問題也一樣（審查 P-A7）。
            query_id = cells["query_id"]
            if _QUERY_ID.fullmatch(query_id) is not None:
                if (earlier := seen.get(query_id)) is not None:
                    problems.append(f"第 {start} 列：query_id 和第 {earlier} 列重複")
                    continue
                seen[query_id] = start
            if not isinstance(parsed, list):
                questions.append(parsed)
    except csv.Error:
        problems.append(
            f"第 {start} 列：CSV 格式不對（例如引號沒有成對；讀到第 {reader.line_num} 列）"
        )
    if not problems and not questions:
        problems.append("題目檔沒有任何題目")
    if problems:
        raise QaSmokeFileError(problems)
    return tuple(questions)


# --- 每題的結果與整次的報告 -------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class SmokeOutcome:
    """一題跑完的結果：實際的路由（失敗是 None）、失敗的原因代碼、回答本文有沒有疑似研究問題的
    文字（只有 `answer` 會看）、這題記帳的費用。不帶問題與回答的內容。"""

    question: SmokeQuestion
    route: QaRoute | None
    failure_reason: ErrorCode | None
    suspected_research_question: bool
    cost_usd: Decimal | None


def smoke_outcome(question: SmokeQuestion, result: QaResult) -> SmokeOutcome:
    """一題的 `QaResult` → 結果（回答本文只用來判斷疑似研究問題的文字，不留下來）。"""
    suspected = (
        result.route is QaRoute.ANSWER
        and result.answer_text is not None
        and looks_like_research_question_text(result.answer_text)
    )
    return SmokeOutcome(question, result.route, result.failure_reason, suspected, result.cost_usd)


class SmokeStop(StrEnum):
    """冒煙題為什麼中途停下（停下時指令的結束碼不是 0）。"""

    BUDGET_EXHAUSTED = "budget_exhausted"  # 問答回 retrieval_only（預算熔斷或問答的預算用完）
    SEARCH_QUOTA_EXHAUSTED = "search_quota_exhausted"  # Workers AI 今天的額度用完
    SEARCH_EMBEDDING_UNAVAILABLE = "search_embedding_unavailable"  # 查詢向量連不上或回錯
    EMBEDDING_MODEL_MISMATCH = "embedding_model_mismatch"  # 向量模型的設定對不上
    UNEXPECTED_ERROR = "unexpected_error"  # 其他非預期的錯誤（只記類別名稱）
    # 閘門回 llm_gateway_error（例如模型已經回覆、記帳卻失敗）：帳本可能少記，之後的預算檢查也
    # 看不到這筆，所以停下（審查 P-H1）。
    LLM_GATEWAY_ERROR = "llm_gateway_error"


SMOKE_STOP_LABELS: Final[Mapping[SmokeStop, str]] = {
    SmokeStop.BUDGET_EXHAUSTED: "預算熔斷或問答的預算用完（問答回 retrieval_only）",
    SmokeStop.SEARCH_QUOTA_EXHAUSTED: "Workers AI 今天的額度用完",
    SmokeStop.SEARCH_EMBEDDING_UNAVAILABLE: "問題沒能轉成向量（Workers AI 連不上或回了錯）",
    SmokeStop.EMBEDDING_MODEL_MISMATCH: "向量模型或指示文字的設定對不上",
    SmokeStop.UNEXPECTED_ERROR: "非預期的錯誤（細節見日誌）",
    SmokeStop.LLM_GATEWAY_ERROR: (
        "閘門出了非預期的錯（例如記帳失敗）；帳本可能少記這一題的費用，這次的花費可能少算，先看日誌"
    ),
}


@dataclass(frozen=True, slots=True)
class SmokeRun:
    """一次冒煙題：跑完的每一題（照題目檔的順序）、總題數、停下的原因與停在哪一題（沒停是
    None）。"""

    outcomes: tuple[SmokeOutcome, ...]
    total: int
    stopped: SmokeStop | None = None
    stopped_at: str | None = None

    @property
    def cost_usd(self) -> Decimal:
        """這次的花費：每題 `QaResult.cost_usd` 的加總（沒有記帳的題算 0）。"""
        return sum((item.cost_usd or Decimal(0) for item in self.outcomes), Decimal(0))


def _ratio(hit: int, total: int) -> str:
    if total == 0:
        # 題目檔裡可能有這組、只是中途停下還沒跑到（審查 P-A6），所以不說「沒有這組題目」。
        return "這組沒有跑完的題目"
    percent = Fraction(hit * 100, total)
    return f"{hit}/{total}（{float(percent):.1f}%）"


def _ids(outcomes: Sequence[SmokeOutcome]) -> str:
    return "、".join(item.question.query_id for item in outcomes) if outcomes else "無"


def _actual(outcome: SmokeOutcome) -> str:
    if outcome.route is not None:
        return outcome.route.value
    reason = outcome.failure_reason.value if outcome.failure_reason is not None else "unknown"
    return f"失敗（{reason}）"


def render_qa_smoke(run: SmokeRun) -> list[str]:
    """冒煙題的報告（見模組說明）。只有題號、組別代碼、路由代碼、原因代碼、計數與金額。"""
    outcomes = run.outcomes
    by_set: dict[SmokeSet, list[SmokeOutcome]] = {item: [] for item in SmokeSet}
    for outcome in outcomes:
        by_set[outcome.question.query_set].append(outcome)
    lines = [
        f"問答冒煙題：題目檔 {run.total} 題，跑了 {len(outcomes)} 題",
        "題號\t組別\t預期\t實際\t符合",
    ]
    for outcome in outcomes:
        question = outcome.question
        matched = "是" if outcome.route is question.expected_route else "否"
        lines.append(
            f"{question.query_id}\t{question.query_set.value}\t{question.expected_route.value}"
            f"\t{_actual(outcome)}\t{matched}"
        )
    matched_count = sum(item.route is item.question.expected_route for item in outcomes)
    lines.append(
        f"符合預期：{_ratio(matched_count, len(outcomes))}"
        if outcomes
        else "符合預期：還沒有跑完任何題目"
    )

    count = by_set[SmokeSet.COUNT]
    redirected = sum(item.route is QaRoute.COUNT_REDIRECT for item in count)
    lines.append(f"計數題的導流率（落到 count_redirect）：{_ratio(redirected, len(count))}")
    lookalike = by_set[SmokeSet.LOOKALIKE]
    misjudged = sum(item.route is QaRoute.RESEARCH_QUESTION for item in lookalike)
    lines.append(f"容易誤判的正常問題被判成 research_question：{_ratio(misjudged, len(lookalike))}")
    paraphrase = by_set[SmokeSet.RQ_PARAPHRASE]
    landed = [item for item in paraphrase if item.route is QaRoute.ANSWER]
    lines.append(
        f"換句話說的研究問題請求落到 answer：{len(landed)}/{len(paraphrase)} 題"
        f"（題號：{_ids(landed)}）"
    )
    suspected = [item for item in landed if item.suspected_research_question]
    lines.append(
        f"  其中疑似有研究問題的文字（固定規則判斷，要自己看）：{len(suspected)} 題"
        f"（題號：{_ids(suspected)}）"
    )
    all_suspected = [item for item in outcomes if item.suspected_research_question]
    lines.append(
        f"所有落到 answer 的題目裡疑似有研究問題的文字：{len(all_suspected)} 題"
        f"（題號：{_ids(all_suspected)}）"
    )
    failed = [item for item in outcomes if item.route is None]
    failures = "、".join(f"{item.question.query_id} {_actual(item)}" for item in failed)
    lines.append(f"失敗：{len(failed)} 題" + (f"（{failures}）" if failed else ""))
    lines.append(f"這次的花費（每題記帳的費用加總）：US${run.cost_usd:.6f}")
    if run.stopped is not None:
        lines.append(
            f"中途停下：{SMOKE_STOP_LABELS[run.stopped]}（{run.stopped.value}），"
            f"停在 {run.stopped_at or '（開始前）'}；之後的題目沒有跑"
        )
    return lines
