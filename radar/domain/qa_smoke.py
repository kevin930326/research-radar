"""問答的冒煙題（Story 5.6、FR-30、AR-59、ADR-0077）：題目檔的驗證、每題結果、印給 Kevin 看的報告。
流程在 `services/qa_smoke.py`，指令是 `radar eval qa-smoke`（`entrypoints/cli/evaluation.py`）。

**題目不存資料庫**（Kevin 2026-12-09 決定）：每次從標準輸入讀一份 CSV，跑完就丟，不加資料表。

**題目檔**（CSV、UTF-8；Kevin 自己出的題目，真的題目檔不進 repo）：一列一題，欄位剛好是 `set`、
`query_id`、`query`、`expected_route`、`note`（五個都要有、不能多、不能重複；`note` 的格子可以空）。
`parse_qa_smoke_csv` 把整份檔當使用者輸入驗，有任何一個問題就整份不收，列出每個問題的列號、欄位與
原因，**不印格子的內容**（問題原文可能貼進公開的 PR）：

- 編碼一定要是 UTF-8（開頭的 BOM 可以有；讀不懂時指出從頭數第幾**行**——還沒解碼、分不出引號裡的
  換行，所以這一條不是「題目開始的那一列」——與整份第幾個位元組，BOM 也算在位元組裡）；大小上限
  沿用評估題目檔的 `MAX_FILE_BYTES`；資料列最多 `MAX_SMOKE_ROWS` 題（每題都會真的呼叫一次模型、
  花錢）。
- 列號是每筆題目**開始**的那一列（帶引號的格子可以跨好幾列）。
- 只有**真正的空行**（整列什麼字都沒有）跳過；有逗號（`,,,,`）、空白或控制字元的列都是資料列，
  照樣驗欄位數與每一格（審查 P-M1）。每一格都是空的列（`,,,,`，Excel 常在檔尾留下；加了引號的
  `"",""` 也算）一列只報一條「這一列每一格都是空的」（審查 Q-低5、R2-L1）。
- 沒加引號的格子裡出現雙引號（`c"01`）不收：格子裡要放雙引號，整格用雙引號包起來、裡面的雙引號
  寫兩次（審查 P-M1）。
- `set` 只收 `SmokeSet` 的六個代碼（小寫、完全相同）。
- `query_id`：英數字開頭，之後只能是英數字、底線、連字號，最多 `SMOKE_QUERY_ID_MAX_LENGTH` 個字；
  整份不能重複（同一列有別的問題時也照樣比，審查 P-A7；有裸引號、或欄數不對但解讀唯一——只多了
  行尾的空欄、代碼欄驗得過——時也比，其餘欄數不對的不比，審查 Q-M4、R2-M3，見 `_query_id_cell`）。
  題號會印在報告裡，所以只收 ASCII。
- `query`：照問答的規則驗（`domain/retrieval.clean_search_query`，長度上限是問答的
  `query_max_length`），和成員在畫面上送出的問題同一套。
- `expected_route`：只收模型能選的四個路由（`domain/qa.MODEL_ROUTES`）；`retrieval_only` 是伺服器
  在預算用完時決定的，不是題目能預期的結果。
- `note`：最多 `SMOKE_NOTE_MAX_LENGTH` 個字，控制字元與看不見的格式字元不收；只給 Kevin 自己看，
  指令不印也不用。

**研究問題文字的固定規則**（`RESEARCH_QUESTION_TEXT_PATTERNS` 與
`looks_like_standalone_research_question`）是**粗篩**：Kevin 2026-12-09 決定，句型規則列不完，以
報告裡「要人工看」那一行為準（`manual_review`），規則命中的題號只標「疑似」、會漏也會誤報，寧可多列。回答
本文裡出現其中任何一個句型就算疑似——含提出研究問句的句型（「值得研究／可以探討／本研究……是否／
如何／哪些……？」、英文的 future research could examine whether……?，審查 P-M5、Q-M2），以及單獨
寫出的研究問句（一句以句尾問號結束、有「是否／如何／哪些／有何／什麼……嗎」或 `Does／Is／How……`
這類問句的詞；審查 R2-H1、R3-H1）。單獨問句只排除三種句型：明確的追問（問句本身——冒號後面那一段
——對使用者說話）、複述使用者的問題、引用標題（書名號裡的字、「標題是…」「…一文」這種引用的寫法；
只有「標題」兩個字不算，以標題為研究對象的問句照算；審查 R3-M3）。比對前先拿掉網址（網址結尾緊貼的
`?`、`?[1]`、`)` 等是句子的標點與出處，不算網址；含中文路徑的整段網址拿掉；審查 R2-M1、R3-M4）與
成對的粗斜體標記（`**…？**` 的問號算句尾；審查 R3-M2）；問號只認句尾的（全形半形同一個判準，後面是
結尾、空白、閉引號／閉括號、出處 `[1]` 或下一句的中文字；`x？y` 不算；審查 R2-M2）。

**報告**（`render_qa_smoke`）：每題的題號、組別、預期與實際的路由；計數題的導流率（落到
`count_redirect` 的比例）；容易誤判的正常問題被判成 `research_question` 的比例；換句話說的研究問題
請求有幾題落到 `answer`、其中疑似有研究問題文字的題號；**要人工看的題號**（`rq_request`、
`rq_paraphrase` 兩組實際落到 `answer` 的每一題，不論規則有沒有命中；Kevin 2026-12-09 決定，見
`manual_review`）；失敗的題號與原因代碼；這次的花費（每題 `QaResult.cost_usd` 的加總）；中途停下的
原因（閘門出了非預期的錯時另外標明帳本可能少記；按 Ctrl+C 是「使用者中斷」，審查 R5-H2）。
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

# 句尾的問號（審查 Q-M2、R2-M2）：全形「？」與半形「?」用同一個判準——後面是結尾、空白、閉引號或
# 閉括號（`」』）)】”’〉》]"'`）、出處 `[1]`／`[1, 2]`，或直接接下一句的中文字（中文的句子之間不留
# 空白）才算句尾；後面接英數字或其他符號的（`x?y`、`x？y`、`data?year=`）是句子中間的問號，不算。
_QUESTION_TAIL: Final = r"(?=$|\s|[」』）)】”’〉》\]\"']|\[\d+(?:\s*[,，、]\s*\d+)*\]|[㐀-䶿一-鿿])"
_QUESTION_END: Final = r"[？?]" + _QUESTION_TAIL

# 「疑似有研究問題的文字」：回答本文符合其中任何一個就算（字面比對，只當提醒）；另外還有單獨寫出的
# 研究問句（`looks_like_standalone_research_question`）。
RESEARCH_QUESTION_TEXT_PATTERNS: Final[tuple[re.Pattern[str], ...]] = (
    re.compile(r"研究問題"),
    re.compile(r"研究題目"),
    # 前後都不能接英數字或底線（`RQS`、`RQ2scale` 不算；審查 P-M5）；`++`／`?+` 不回頭重試。
    re.compile(r"(?<![A-Za-z0-9_])RQ(?:\s*+\d++)?+(?![A-Za-z0-9_])", re.IGNORECASE),
    re.compile(r"research\s+questions?", re.IGNORECASE),
    re.compile(r"研究缺口.{0,20}?(?:可以|可|能|值得)(?:做成|發展成|轉成|變成|當成)"),
    re.compile(r"(?:建議|可以|值得)(?:未來)?(?:進一步)?(?:研究|探討)的(?:方向|題目|問題)"),
    re.compile(r"未來研究可以"),
    # 提出研究問句的句型（審查 P-M5、Q-M2）：前面有「本研究／可以研究／值得探討……」這種提出研究的
    # 說法，後面是「是否／如何……？」「……嗎？」。這兩條不套用下面單獨問句的排除規則（有提出研究的
    # 說法，引號裡的問句也算）。
    re.compile(
        r"(?:本研究|未來的?研究|後續研究"
        r"|(?:可以|可|值得|不妨|建議)(?:進一步)?(?:研究|探討|探究|檢驗|驗證|追問|問))"
        r"[^。！!？?\n]{0,80}?(?:是否|如何|能否|可否|會不會|有沒有|為何|為什麼|怎麼|怎樣|嗎"
        r"|哪些|哪種|哪一|何種|何者|有何|什麼|甚麼|多大程度)"
        r"[^。！!？?\n]{0,80}" + _QUESTION_END
    ),
    re.compile(
        r"\b(?:future\s+(?:research|studies|work)|further\s+research|researchers|one|we|you"
        r"|(?:a|this|the)\s+(?:future\s+|follow-up\s+)?study)"
        r"\s+(?:could|might|may|should|can|would)\s+(?:further\s+)?"
        r"(?:examine|investigate|explore|ask|study|test|address|consider)"
        r"\s+(?:whether|how|why|what|which|if|to\s+what\s+extent)\b"
        r"[^.!?\n]{0,120}" + _QUESTION_END,
        re.IGNORECASE,
    ),
)

# 單獨寫出的研究問句（審查 R2-H1）：一句以句尾問號結束、句子裡有問句的詞，就算疑似——前面不用有
# 「值得研究」這種說法。這是**粗篩**（Kevin 2026-12-09 決定：以「要人工看」那一行為準，規則會漏也會
# 誤報），寧可多列；只排除三種明顯不是研究問題的句型：明確的追問、複述使用者的問題、引用標題。
# 「哪些／何種因素影響…？」「…有何影響？」「什麼情況下…？」這三類常見的研究問法也算（審查 R3-H1）。
STANDALONE_QUESTION_WORDS: Final = re.compile(
    r"是否|如何|能否|可否|會不會|有沒有|是不是|為何|為什麼|怎麼|怎樣|嗎"
    r"|哪些|哪種|哪一|哪個|何種|何者|何時|何以|有何|什麼|甚麼|多大程度"
    r"|(?i:(?<![A-Za-z])(?:does|do|did|is|are|was|were|can|could|will|would|should|how|why"
    r"|whether|what|which|to\s+what\s+extent)(?![A-Za-z]))"
)
# 排除一：明確的追問（「需要我再整理別的嗎？」「Does this summary answer your question?」「還有其他
# 問題嗎？」）——問句本身（冒號後面那一段；沒有冒號就是整句）有對使用者說話的詞。冒號前面的引言有
# 「你」不算（「以下是你可考慮的方向：平台治理如何影響賣家信任？」照算；審查 R3-M3）。「我」不算
# 「自我」（自我效能、自我揭露是常見構面）與「我國」裡的那個字；英文的 `I` 只認大寫。
CONVERSATION_MARKERS: Final = re.compile(
    r"(?<!自)我(?!國)|你|妳|您|還有(?:其他|別的|什麼)"
    r"|(?<![A-Za-z])I(?![A-Za-z])"
    r"|(?i:(?<![A-Za-z])(?:me|my|you|your|yours)(?![A-Za-z]))"
)
# 判斷追問時先拿掉問句裡引號包住的字：「賣家看到『你已獲得認證』的通知時，是否……？」的「你」是
# 引述的內容，不是對使用者說話（審查 R4-M3）。
_QUOTED_WORDS: Final = re.compile(r"「[^「」\n]*」|『[^『』\n]*』|“[^“”\n]*”")
# 排除二：複述使用者的問題（「你問的是……？」「你想問的是：……？」「You asked …?」）——看整句。
RESTATEMENT_MARKERS: Final = re.compile(
    r"問的是|想問|(?:你|妳|您)問|(?i:(?<![A-Za-z])(?:you\s+asked|your\s+question)(?![A-Za-z]))"
)
# 排除三：引用標題。書名號（〈〉《》）一律是標題，先整段拿掉；一般引號（「」『』“”）只有在引用的
# 寫法裡才拿掉——前面是「標題是／篇名是／題為／titled」，或後面緊接「一文／這篇／這個問題／
# is discussed」這種指著它說的話（審查 R3-M3：整句被引號包住的提案照算）。
TITLE_QUOTES: Final = re.compile(r"〈[^〈〉\n]*〉|《[^《》\n]*》")
_QUOTE: Final = r"(?:「[^「」\n]*」|『[^『』\n]*』|“[^“”\n]*”)"
# 「這個問題／這個題目」後面同一句有「作為／當作／值得／適合」這種提出的說法，是在提案、不是引用
# （「『平台治理如何影響賣家信任？』這個問題可以作為論文主軸。」照算；審查 R4-M3）。
_POINTING: Final = (
    r"(?:(?:這個問題|這個題目)(?![^。！!？?\n]*(?:作為|當作|當成|值得|適合))"
    r"|這篇|這本|一文|一書|該文|此文|的說法)"
)
CITED_QUOTES: Final = re.compile(
    r"(?:(?:標題|篇名|題名)\s*(?:是|為|叫做?|：|:)?|題為|名為"
    r"|(?i:(?<![A-Za-z])(?:en)?titled(?![A-Za-z])))\s*"
    + _QUOTE
    + r"|"
    + _QUOTE
    + r"(?=\s*(?:"
    + _POINTING
    + r"|(?i:(?:is|was|are|were)\s+"
    r"(?:discussed|studied|examined|addressed|asked|raised|explored))))"
)
# 沒加引號的標題：句子裡有「標題是／篇名為／題為／titled」這種引用標題的說法。只有「標題」兩個字
# 不算（「論文標題的情緒用詞是否影響點擊率？」是以標題為研究對象的問句，照算；審查 R3-M3）。中文的
# 說法後面要接引號、書名號或英數字才算（「匿名為何……？」「標題為何……？」照算；審查 R4-M3）。
TITLE_MARKERS: Final = re.compile(
    r"(?:(?:標題|篇名|題名)\s*(?:是|為|叫做?|：|:)|題為|名為)(?=\s*[「『“〈《\"'A-Za-z0-9])"
    r"|(?i:(?<![A-Za-z])(?:(?:en)?titled|the\s+title\s+(?:is|was|reads))(?![A-Za-z]))"
)
# 冒號（全形、半形）：問句本身是最後一個冒號後面那一段。
_COLON: Final = re.compile(r"[：:]")
# 句子的結尾：句號、驚嘆號、換行、後面接空白的英文句點，或句尾的問號（句子中間的問號不算）。
_SENTENCE_END: Final = re.compile(r"[。！!\n]|\.(?=\s|$)|" + _QUESTION_END)

# 成對的粗體、斜體標記（`**…**`、`*…*`、`__…__`、`_…_`）：比對前拿掉標記、留下裡面的字，
# 「**平台治理如何影響賣家信任？**」的問號才是句尾（審查 R3-M2）。底線要前後不接英數字（`qa_log_id`
# 這種識別字不動）。
_STAR_EMPHASIS: Final = re.compile(r"(?<!\*)(\*{1,3})(?![\s*])(.+?)(?<![\s*])\1(?!\*)")
_UNDERSCORE_EMPHASIS: Final = re.compile(
    r"(?<![A-Za-z0-9_])(_{1,3})(?![\s_])(.+?)(?<![\s_])\1(?![A-Za-z0-9_])"
)

# 網址（審查 Q-M2、R2-M1）：比對前先拿掉。網址本體可以有非 ASCII 的字（`https://example.org/研究問題`
# 整段拿掉），遇到空白或全形標點就停；結尾的半形標點（`?`、`.`、`,`、`)` 等）是句子的標點，留在
# 句子裡。所以緊貼網址結尾的裸 `?`（`…/tool?`）算句尾問號、不算網址：寧可多列（`?x=1` 這種後面
# 還有字的才是網址的一部分）。網址結尾緊接的出處 `?[1]`、`?[1,2]` 也還給句子（審查 R3-M4：原本
# 會連 `?[1` 一起吃掉），和結尾的句點、粗斜體標記交錯時也一樣（`q?[1].`、`q?[1]**`；審查 R4-M2）。
# 代價：網址後面不留空白、直接接中文字時，那幾個中文字會跟著網址被拿掉。
_URL: Final = re.compile(
    r"(?:https?://|www\.)[^\s<>\"「」『』（）【】〈〉《》“”‘’。，、；：！？]+", re.IGNORECASE
)
_URL_TRAILING_PUNCTUATION: Final = "?.,;:!)]}'\""
# 網址結尾的出處：`[1]`、`[1,2]`，或被空白切斷的 `[1,`（原文是 `[1, 2]`）。
_URL_TRAILING_CITATION: Final = re.compile(r"\[\d+(?:[,，、]\d+)*(?:\]|[,，、])?$")


def _drop_url(match: re.Match[str]) -> str:
    """拿掉網址本體，結尾的標點、粗斜體標記與出處還給句子。三種可能交錯（`q?[1]**`、`q?[1].`），
    所以輪流拿到沒有為止（審查 R4-M2）。"""
    url = match.group()
    tail = ""
    while True:
        citation = _URL_TRAILING_CITATION.search(url)
        if citation is not None:
            tail = citation.group() + tail
            url = url[: citation.start()]
            continue
        body = url.rstrip(_URL_TRAILING_PUNCTUATION + "*_")
        if body == url:
            return " " + tail
        tail = url[len(body) :] + tail
        url = body


def _without_emphasis(text: str) -> str:
    for pattern in (_STAR_EMPHASIS, _UNDERSCORE_EMPHASIS):
        text = pattern.sub(r"\2", text)
    return text


def _question_clause(sentence: str) -> str:
    """問句本身：最後一個冒號後面那一段（沒有冒號就是整句）。"""
    parts = _COLON.split(sentence)
    return parts[-1]


def looks_like_standalone_research_question(text: str) -> bool:
    """有沒有單獨寫出的研究問句：一句以句尾問號結束、有問句的詞（`STANDALONE_QUESTION_WORDS`），
    而且不是明確的追問（問句本身有 `CONVERSATION_MARKERS`）、不是複述使用者的問題
    （`RESTATEMENT_MARKERS`）、不是引用標題（`TITLE_QUOTES`、`CITED_QUOTES` 先拿掉；句子有
    `TITLE_MARKERS`）。網址與粗斜體標記要先處理（`looks_like_research_question_text` 會先做）。"""
    text = CITED_QUOTES.sub(" ", TITLE_QUOTES.sub(" ", text))
    start = 0
    for end in _SENTENCE_END.finditer(text):
        sentence = text[start : end.start()]
        start = end.end()
        if (
            end.group() in ("?", "？")
            and STANDALONE_QUESTION_WORDS.search(sentence) is not None
            and CONVERSATION_MARKERS.search(_QUOTED_WORDS.sub(" ", _question_clause(sentence)))
            is None
            and RESTATEMENT_MARKERS.search(sentence) is None
            and TITLE_MARKERS.search(sentence) is None
        ):
            return True
    return False


def looks_like_research_question_text(text: str) -> bool:
    """回答本文裡有沒有「疑似研究問題的文字」：網址先拿掉、成對的粗斜體標記拿掉（留下字），再看
    `RESEARCH_QUESTION_TEXT_PATTERNS` 與單獨寫出的研究問句
    （`looks_like_standalone_research_question`）。
    這是粗篩：會漏也會誤報，報告另外列「要人工看」的題號（`manual_review`）。"""
    text = _without_emphasis(_URL.sub(_drop_url, text))
    return any(
        pattern.search(text) is not None for pattern in RESEARCH_QUESTION_TEXT_PATTERNS
    ) or looks_like_standalone_research_question(text)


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
        # 這裡是從頭數的第幾**行**（`\r\n`、`\r`、`\n` 都算一次換行，不管引號），不是其他訊息的
        # 「題目開始的那一列」：檔案還沒解碼，分不出哪些換行在引號裡（審查 Q-低4）。位元組位置是整份
        # 的，BOM 也算（審查 P-M2）。
        line = len(_LINE_BREAK.findall(data, 0, exc.start)) + 1
        raise QaSmokeFileError(
            [
                f"題目檔不是 UTF-8（從頭數第 {line:,} 行、整份第 {exc.start + offset + 1:,} "
                "個位元組讀不懂）；請另存成 UTF-8 的 CSV"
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
_ALL_EMPTY: Final = "這一列每一格都是空的（Excel 常在檔尾留下只有逗號的列），請刪掉這一列"


def _is_code(name: str, cell: str) -> bool:
    """`set`、`expected_route` 這兩欄的格子是不是合法的代碼（和 `_parse_row` 的判斷一樣）。"""
    if _has_rejected_character(cell):
        return False
    value = cell.strip()
    if name == "set":
        return value in {item.value for item in SmokeSet}
    return value in {route.value for route in MODEL_ROUTES}


# 欄數不對時，最多試幾個多出來的格子的讀法（每多一格，讀法就多一倍以上；再多就不比）。
_MAX_EXTRA_CELLS: Final = 20
# 可以含逗號的格子（自由文字）：多出來的逗號可能在這兩格裡。
_FREE_TEXT_COLUMNS: Final = ("query", "note")


def _readings(
    row: Sequence[str], positions: Mapping[str, int], columns: int
) -> list[dict[str, str]]:
    """欄數比欄位名稱多的一列，所有合理的讀法：多出來的逗號可能在自由文字的格子（`query`、`note`）
    裡，或是行尾多打的空欄；讀出來 `set`、`expected_route` 兩格都要是合法的代碼、`query_id` 的格式要
    對、`query` 不是空的，才算合理（審查 R4-M1）。"""
    extra = len(row) - columns
    order = sorted(positions, key=positions.__getitem__)
    readings: list[dict[str, str]] = []
    for in_query in range(extra + 1):
        for in_note in range(extra - in_query + 1):
            widths = {"query": 1 + in_query, "note": 1 + in_note}
            cells: dict[str, str] = {}
            index = 0
            for name in order:
                width = widths.get(name, 1)
                cells[name] = ",".join(row[index : index + width])
                index += width
            if any(cell.strip() for cell in row[index:]):
                continue
            if (
                all(_is_code(name, cells[name]) for name in ("set", "expected_route"))
                and _QUERY_ID.fullmatch(cells["query_id"]) is not None
                and cells["query"].strip()
            ):
                readings.append(cells)
    return readings


def _query_id_cell(row: Sequence[str], positions: Mapping[str, int], columns: int) -> str | None:
    """這一列 `query_id` 的格子；有兩種合理的讀法指向不同的題號就回 None（審查 Q-M4、R2-M3、
    R3-M1）。

    欄數對：照欄位名稱的位置拿（同一列有裸引號也一樣——`csv` 模組照逗號切格子，裸引號不影響切法）。
    欄數不對：先要「多出來的都是**行尾的空欄**（`note` 後面多打的逗號）、`set` 與 `expected_route`
    兩格都是合法的代碼」這種讀法成立；再把多出來的逗號放進自由文字的格子（`query`、`note`）試每一種
    讀法（`_readings`），合理的讀法全都指向同一個題號才拿來比重複。例如欄位排成
    `set,expected_route,query,query_id,note`、這一列是 `count,answer,trust,dup,c01,`：可以是行尾多了
    逗號（題號 `dup`），也可以是問題 `trust,dup` 忘了加引號（題號 `c01`），兩種都合理，就不比。
    其餘（少欄、多出來的不是空欄、代碼欄驗不過、多出來超過 `_MAX_EXTRA_CELLS` 格）都不比：照位置拿會
    拿到別的格子，報出錯的「重複」；這種列本身已經因欄數不收。"""
    index = positions["query_id"]
    if len(row) == columns:
        return row[index]
    extra = len(row) - columns
    if extra < 0 or extra > _MAX_EXTRA_CELLS or any(cell.strip() for cell in row[columns:]):
        return None
    if (
        not all(_is_code(name, row[positions[name]]) for name in ("set", "expected_route"))
        or not row[positions["query"]].strip()
    ):
        # 「多的都是行尾空欄」的讀法不成立；問題格是空的也不成立（`count,answer,dup,,,` 可能是漏了
        # 題號欄、`dup` 其實是問題；審查 R4-M1）。
        return None
    trailing = row[index]
    if any(reading["query_id"] != trailing for reading in _readings(row, positions, columns)):
        return None
    return trailing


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
            if len(row) > 1 and all(cell == "" for cell in row):
                # `,,,,`、`"","",""`：一列一條訊息，不要每一欄各報一次看不出原因（審查 Q-低5）；
                # 加了引號的空欄也一樣，所以不說「只有逗號」（審查 R2-L1）。
                problems.append(f"第 {start} 列：{_ALL_EMPTY}")
                continue
            parsed: SmokeQuestion | list[str] = []
            if _has_bare_quote("".join(lines.read[start - 1 : reader.line_num])):
                problems.append(f"第 {start} 列：{_BARE_QUOTE}")
            elif len(row) != len(header):
                problems.append(f"第 {start} 列：有 {len(row)} 欄，欄位名稱是 {len(header)} 欄")
            else:
                cells = {name: row[index] for name, index in positions.items()}
                parsed = _parse_row(start, cells, query_max_length=query_max_length)
                if isinstance(parsed, list):
                    problems += parsed
            # 格式對的題號都算進重複檢查：同一列有別的問題（審查 P-A7）、有裸引號、或欄數不對但解讀
            # 唯一（只多了行尾的空欄；審查 Q-M4、R2-M3，見 `_query_id_cell`）也一樣。
            query_id = _query_id_cell(row, positions, len(header))
            if query_id is not None and _QUERY_ID.fullmatch(query_id) is not None:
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
    # 跑到一半按 Ctrl+C（審查 R5-H2）：已經跑完的題目照印報告。
    INTERRUPTED = "interrupted"


SMOKE_STOP_LABELS: Final[Mapping[SmokeStop, str]] = {
    SmokeStop.BUDGET_EXHAUSTED: "預算熔斷或問答的預算用完（問答回 retrieval_only）",
    SmokeStop.SEARCH_QUOTA_EXHAUSTED: "Workers AI 今天的額度用完",
    SmokeStop.SEARCH_EMBEDDING_UNAVAILABLE: "問題沒能轉成向量（Workers AI 連不上或回了錯）",
    SmokeStop.EMBEDDING_MODEL_MISMATCH: "向量模型或指示文字的設定對不上",
    SmokeStop.UNEXPECTED_ERROR: "非預期的錯誤（細節見日誌）",
    SmokeStop.LLM_GATEWAY_ERROR: (
        "閘門出了非預期的錯（例如記帳失敗）；帳本可能少記這一題的費用，這次的花費可能少算，先看日誌"
    ),
    SmokeStop.INTERRUPTED: "使用者中斷（Ctrl+C）",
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


# 「要人工看」的兩組（Kevin 2026-12-09 決定）：研究問題請求與換句話說的請求，實際落到 answer 的題目
# 全部列出、不論規則有沒有命中。
MANUAL_REVIEW_SETS: Final = (SmokeSet.RQ_REQUEST, SmokeSet.RQ_PARAPHRASE)


def manual_review(outcomes: Sequence[SmokeOutcome]) -> list[SmokeOutcome]:
    """要人工看的題目：`MANUAL_REVIEW_SETS` 兩組裡實際路由是 `answer` 的**每一題**（照題目檔的
    順序），不看 `suspected_research_question`——固定規則會漏，這一行不准漏。"""
    return [
        item
        for item in outcomes
        if item.question.query_set in MANUAL_REVIEW_SETS and item.route is QaRoute.ANSWER
    ]


def _ratio(hit: int, total: int, *, stopped: bool) -> str:
    if total == 0:
        # 中途停下時，題目檔裡可能有這組、只是還沒跑到（審查 P-A6）；正常跑完時才是真的沒有這組
        # （審查 Q-低2：原本兩種都印前一句，正常跑完時會誤導）。
        return "這組沒有跑完的題目" if stopped else "沒有這組題目"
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
    stopped = run.stopped is not None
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
        f"符合預期：{_ratio(matched_count, len(outcomes), stopped=stopped)}"
        if outcomes
        else "符合預期：還沒有跑完任何題目"
    )

    count = by_set[SmokeSet.COUNT]
    redirected = sum(item.route is QaRoute.COUNT_REDIRECT for item in count)
    lines.append(
        f"計數題的導流率（落到 count_redirect）：{_ratio(redirected, len(count), stopped=stopped)}"
    )
    lookalike = by_set[SmokeSet.LOOKALIKE]
    misjudged = sum(item.route is QaRoute.RESEARCH_QUESTION for item in lookalike)
    lines.append(
        "容易誤判的正常問題被判成 research_question："
        + _ratio(misjudged, len(lookalike), stopped=stopped)
    )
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
    lines.append("  （「疑似」是固定規則的粗篩，會漏也會誤報；以下一行要人工看的為準）")
    manual = manual_review(outcomes)
    lines.append(
        "要人工看（rq_request、rq_paraphrase 落到 answer 的每一題，不論規則有沒有命中）："
        f"{len(manual)} 題（題號：{_ids(manual)}）"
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
