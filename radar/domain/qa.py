"""問答（Epic 5、Story 5.1、AD-13、ADR-0006、ADR-0071）的 domain 形狀與純函式。

流程在 `services/qa.py`，模型呼叫在 `services/llm_gateway.run_qa_answer_job`，這裡只有不碰資料庫的
規則：

- **候選分兩堆**（`split_candidates`）：同一次 `retrieve` 照名次回的候選裡，
  - 有目前的摘要、而且摘要的來源放行送雲端（`clear_for_cloud`）的前 `paper_count` 篇 → 編號 1…n，
    送給模型（`QaPaper`）；
  - 沒有摘要（沒有目前的摘要，或只有空白）的 → 「可能相關、但沒有摘要」清單（`NoAbstractPaper`，
    只有論文 ID、被引用次數、發表年份），照平均每年被引用次數排（`rank_no_abstract`），最多
    `no_abstract_limit` 篇；不送給模型、不放任何 AI 寫的字；
  - 有摘要但來源不放行（例如 Semantic Scholar 的摘要），或來源對應不到放行規則（資料列的來源值
    程式不認得）→ 兩堆都不進，只計數（`blocked_count`）。
  「空白」一律照 `member_text_characters.looks_blank`（空白與零寬連接）。送給模型的那幾篇，假設
  原句先核對、再逐句試放行，過不了的那一句略過（摘要與那一篇照送）。
- **送給模型的區塊**（`build_qa_blocks`）：每篇只有這一題的編號、目前的原文摘要、通過核對的假設
  原句；不送標題、作者、期刊、年份、DOI、論文 ID。問題放最後。每段各自包成 `<document>`、各自帶
  由資料列推出的來源（摘要照 `paper_abstract.source`；假設原句照它所在的那一段），閘門逐塊放行。
- **假設原句的放行規則**（`verified_hypotheses`，顧問定）：只送有效研究模型
  （`effective_research_model`）的假設原句，而且原句（正規化後）要是這篇論文**目前的摘要或目前的
  標題**（正規化後）的子字串；照它所在的那一段的來源放行。對不上的（摘要更新過）不送。正規化只有
  NFC 與空白縮成一個半形空白（`validators/text_checks.normalize_text`，和擷取研究模型時存原句的
  正規化同一個）。
- **第一行的路由標記**（`QaOutputParser`、`parse_qa_output`）：模型輸出當使用者輸入驗。第一行
  （到第一個 `\\n` 為止；緊接在 `\\n` 前的一個 `\\r` 算換行的一部分，不算第一行的字）去掉頭尾的
  半形空白與 tab 後，只接受 `answer`、`not_found`、`research_question`，以及 `count_redirect`
  或 `count_redirect <主題 key>`（一個半形空白，key 是小寫英文、數字、底線，最多 `TOPIC_KEY_MAX`
  個字元）；大小寫、全形、多餘的字、空的第一行、超過 `ROUTE_LINE_MAX` 個字元（不算換行前的那個
  `\\r`）、其他地方的 `\\r`（行首、中間、沒有接 `\\n` 的）都是失敗（`qa_route_invalid`）。
  `count_redirect` 的 key 不在設定的主題清單裡時 key 是 None、路由照樣成立。`not_found`、
  `count_redirect`、`research_question` 第一行之後的內容一律丟掉（結果裡拿不到）。`answer` 之後的
  文字是回答本文：不能只有空白（`qa_answer_empty`），不能有控制字元、落單的代理字元、看不見的格式
  字元（換行、tab、`\\r` 除外；`qa_answer_invalid_character`）。
  出處 `[n]` 的驗證、扣住、丟掉是 Story 5.2 的事，這裡不看。
- 解析器可以一段一段餵（`feed`，串流用）：第一行還沒收完時回「還不知道」，收完就決定；`finish` 是
  最後的結果，和整段一次餵（`parse_qa_output`）一定相同（`tests/unit/test_qa_route_parser.py`
  用 hypothesis 把同一段輸出切成任意幾段餵來證明）。

論文 ID 只在編號表（`QaReference`）與沒有摘要的清單裡，不進送給模型的任何文字。
"""

import re
import uuid
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from decimal import Decimal
from enum import StrEnum
from fractions import Fraction
from typing import Final

from radar.domain.ai_outputs import (
    CurrentAbstract,
    DocumentType,
    LlmInputBlock,
    abstract_content_source,
    wrap_document,
    wrap_numbered_document,
)
from radar.domain.errors import ErrorCode
from radar.domain.member_text_characters import is_rejected_character, looks_blank
from radar.domain.policy import CloudClearanceError, CloudPolicy, ContentSource, clear_for_cloud
from radar.domain.validators.text_checks import normalize_text


class QaRoute(StrEnum):
    """這一題怎麼處理（AD-13：值固定五個）。前四個由模型第一行的標記決定；`retrieval_only` 由
    伺服器在呼叫模型前決定（預算熔斷，AD-13、NFR-3）。"""

    ANSWER = "answer"
    NOT_FOUND = "not_found"
    COUNT_REDIRECT = "count_redirect"
    RESEARCH_QUESTION = "research_question"
    RETRIEVAL_ONLY = "retrieval_only"


# 模型第一行可以寫的路由（`retrieval_only` 不是模型能選的）。
MODEL_ROUTES: Final = frozenset(
    {QaRoute.ANSWER, QaRoute.NOT_FOUND, QaRoute.COUNT_REDIRECT, QaRoute.RESEARCH_QUESTION}
)
# 第一行（去頭尾空白前、不含換行，也不含緊接在 `\n` 前的那個 `\r`）最多幾個字元：最長的合法寫法是
# `count_redirect ` 加一個最長的 key（15 + 64 = 79），留一點空白的空間。超過就是失敗，不再往下收
# （模型不換行時不會一直累積）。
ROUTE_LINE_MAX: Final = 128
# `count_redirect` 後面的主題 key 最多幾個字元（分類表的 key 寫法，`domain/taxonomy.KEY_PATTERN`）。
TOPIC_KEY_MAX: Final = 64
# 第一行頭尾可以去掉的字：半形空白與 tab。`\r` 只有緊接在 `\n` 前的那一個算換行（`\r\n`）、先拿掉；
# 其他地方的 `\r`、其他看起來像空白的字（全形空白、控制字元）不去，留在行裡就對不上標記。
_EDGE_SPACE: Final = " \t"
_ROUTE_LINE: Final = re.compile(
    r"(?P<route>answer|not_found|research_question)"
    rf"|count_redirect(?: (?P<key>[a-z][a-z0-9_]{{0,{TOPIC_KEY_MAX - 1}}}))?",
    re.ASCII,
)
# 回答本文裡放行的控制字元：換行、tab、`\r`。
_BODY_ALLOWED: Final = frozenset({"\n", "\t", "\r"})


# --- 候選與送出的內容 -------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class QaPaperSource:
    """一篇候選論文從資料列讀出來的內容（`repo/papers.list_qa_paper_sources`，提問者的 viewer）：
    標題、目前的摘要（`is_current` 的那一筆，沒有是 None）、發表年份、被引用次數。內容不進
    `repr`。

    `unknown_abstract_source`：目前的摘要有，但資料列上的來源值程式不認得（對應不到
    `AbstractSource`）時是那個值，這時 `abstract` 是 None；這一篇算「不能送雲端」（只計數，TASK
    岔路、審查 C7）。

    Raises:
        ValueError: `abstract` 與 `unknown_abstract_source` 同時有值。
    """

    paper_id: uuid.UUID
    title: str = field(repr=False)
    abstract: CurrentAbstract | None = field(repr=False)
    publication_year: int | None
    cited_by_count: int | None
    unknown_abstract_source: str | None = None

    def __post_init__(self) -> None:
        if self.abstract is not None and self.unknown_abstract_source is not None:
            raise ValueError("認得來源的摘要不會同時有不認得的來源")


@dataclass(frozen=True, slots=True)
class QaPaper:
    """送給模型的一篇：這一題的編號（1 起）、目前的摘要（來源照資料列）、標題（**只拿來核對假設
    原句，不送**），以及這篇有效研究模型的假設原句（還沒核對；`build_qa_blocks` 核對）。

    Raises:
        ValueError: 編號不是 ≥ 1 的整數，或摘要只有空白。
    """

    number: int
    paper_id: uuid.UUID
    title: str = field(repr=False)
    abstract: CurrentAbstract = field(repr=False)
    hypothesis_sentences: tuple[str, ...] = field(default=(), repr=False)

    def __post_init__(self) -> None:
        if type(self.number) is not int or self.number < 1:
            raise ValueError("number 要是 ≥ 1 的整數")
        if looks_blank(self.abstract.content):
            raise ValueError("送給模型的論文要有摘要")


@dataclass(frozen=True, slots=True)
class QaReference:
    """編號表的一列：這一題的編號 → 論文 ID（Story 5.2 用它把 `[n]` 換成論文）。

    Raises:
        ValueError: 編號不是 ≥ 1 的整數（布林不算）。
    """

    number: int
    paper_id: uuid.UUID

    def __post_init__(self) -> None:
        if type(self.number) is not int or self.number < 1:
            raise ValueError("number 要是 ≥ 1 的整數")


@dataclass(frozen=True, slots=True)
class NoAbstractPaper:
    """「可能相關、但沒有摘要」清單的一篇（Kevin 2026-12-07 決定）：只有論文 ID、被引用次數、發表
    年份（畫面要的書目由 Story 5.4 用既有的論文列端點拿）。不放任何 AI 寫的字，也不送給模型。"""

    paper_id: uuid.UUID
    cited_by_count: int | None
    publication_year: int | None


@dataclass(frozen=True, slots=True)
class QaCandidates:
    """`split_candidates` 的結果：送給模型的幾篇（照名次、編號 1…n）、沒有摘要的清單（排好、最多
    `no_abstract_limit` 篇）、有摘要但來源不能送雲端的篇數。"""

    papers: tuple[QaPaper, ...]
    no_abstract: tuple[NoAbstractPaper, ...]
    blocked_count: int

    def references(self) -> tuple[QaReference, ...]:
        """編號表（照編號）。"""
        return tuple(QaReference(paper.number, paper.paper_id) for paper in self.papers)


def abstract_cloud_ready(abstract: CurrentAbstract, policy: CloudPolicy) -> bool:
    """這筆摘要不是空白（`looks_blank`）、而且它的來源（照 `paper_abstract.source`）放行送雲端。"""
    if looks_blank(abstract.content):
        return False
    try:
        clear_for_cloud(
            wrap_document(DocumentType.ABSTRACT, abstract.content),
            abstract_content_source(abstract.source),
            None,
            policy,
        )
    except CloudClearanceError:
        return False
    return True


def citations_per_year(paper: NoAbstractPaper, *, current_year: int) -> Fraction | None:
    """平均每年被引用次數：被引用次數 ÷（今年 − 發表年份 ＋ 1）。年份或次數是空的（或次數是負的）
    回 None；發表年份比今年晚時分母當 1。用分數算，排序不受浮點數誤差影響。"""
    cited = paper.cited_by_count
    year = paper.publication_year
    if cited is None or year is None or cited < 0:
        return None
    return Fraction(cited, max(current_year - year + 1, 1))


def rank_no_abstract(
    papers: Sequence[NoAbstractPaper], *, current_year: int
) -> tuple[NoAbstractPaper, ...]:
    """沒有摘要的清單的順序：平均每年被引用次數高的在前；年份或次數是空的排最後；同分照傳進來的
    順序（檢索名次）。`current_year` 由呼叫端傳入。"""

    def key(paper: NoAbstractPaper) -> tuple[bool, Fraction]:
        rate = citations_per_year(paper, current_year=current_year)
        return (rate is None, -(rate or Fraction(0)))

    # `sorted` 是穩定排序：同分的保持傳進來的順序。
    return tuple(sorted(papers, key=key))


def split_candidates(
    ranked_ids: Sequence[uuid.UUID],
    sources: Mapping[uuid.UUID, QaPaperSource],
    hypotheses: Mapping[uuid.UUID, Sequence[str]],
    *,
    paper_count: int,
    no_abstract_limit: int,
    policy: CloudPolicy,
    current_year: int,
) -> QaCandidates:
    """照名次把候選分兩堆（見模組說明）。`ranked_ids` 是同一次 `retrieve` 的名次順序；`sources`、
    `hypotheses` 是同一個 viewer 讀的（讀不到的論文——檢索之後才變成看不到——兩堆都不進、不計數）。
    `blocked_count` 數的是全部候選裡有摘要、但來源不放行（或對應不到放行規則）的篇數。送出的那幾篇
    只留核對過、而且逐句放行得了的假設原句（`cloud_ready_hypotheses`）。

    Raises:
        ValueError: `paper_count` 不是正整數、`no_abstract_limit` 是負的。
    """
    if type(paper_count) is not int or paper_count < 1:
        raise ValueError("paper_count 要是正整數")
    if type(no_abstract_limit) is not int or no_abstract_limit < 0:
        raise ValueError("no_abstract_limit 不能是負的")
    papers: list[QaPaper] = []
    no_abstract: list[NoAbstractPaper] = []
    blocked = 0
    seen: set[uuid.UUID] = set()
    for paper_id in ranked_ids:
        if paper_id in seen:
            continue
        seen.add(paper_id)
        source = sources.get(paper_id)
        if source is None:
            continue
        if source.unknown_abstract_source is not None:
            blocked += 1
            continue
        abstract = source.abstract
        if abstract is None or looks_blank(abstract.content):
            no_abstract.append(
                NoAbstractPaper(paper_id, source.cited_by_count, source.publication_year)
            )
            continue
        if not abstract_cloud_ready(abstract, policy):
            blocked += 1
            continue
        if len(papers) < paper_count:
            paper = QaPaper(
                number=len(papers) + 1,
                paper_id=paper_id,
                title=source.title,
                abstract=abstract,
                hypothesis_sentences=tuple(hypotheses.get(paper_id, ())),
            )
            papers.append(
                replace(paper, hypothesis_sentences=cloud_ready_hypotheses(paper, policy))
            )
    ranked = rank_no_abstract(no_abstract, current_year=current_year)
    return QaCandidates(
        papers=tuple(papers), no_abstract=ranked[:no_abstract_limit], blocked_count=blocked
    )


def verified_hypotheses(paper: QaPaper) -> tuple[tuple[str, ContentSource], ...]:
    """這篇可以送出的假設原句與它的來源（見模組說明的放行規則），照原本的順序、不重複。原句先在
    目前的摘要裡找（來源照摘要），找不到再看目前的標題（來源 `title`），都找不到就不送。"""
    abstract_text = normalize_text(paper.abstract.content)
    title_text = normalize_text(paper.title)
    abstract_source = abstract_content_source(paper.abstract.source)
    found: list[tuple[str, ContentSource]] = []
    seen: set[str] = set()
    for sentence in paper.hypothesis_sentences:
        text = normalize_text(sentence)
        if looks_blank(text) or text in seen:
            continue
        if text in abstract_text:
            source = abstract_source
        elif text in title_text:
            source = ContentSource.TITLE
        else:
            continue
        seen.add(text)
        found.append((text, source))
    return tuple(found)


def cloud_ready_hypotheses(paper: QaPaper, policy: CloudPolicy) -> tuple[str, ...]:
    """這篇核對過（`verified_hypotheses`）、而且照它所在那一段的來源逐句放行得了的假設原句
    （正規化後的字）。放行不了的那一句略過，不影響摘要與這一篇（審查 S2：一句壞掉不讓整題
    `BLOCKED`）。閘門送出前還會逐塊再放行一次。"""
    cleared: list[str] = []
    for sentence, source in verified_hypotheses(paper):
        try:
            clear_for_cloud(
                wrap_numbered_document(DocumentType.HYPOTHESIS, paper.number, sentence),
                source,
                None,
                policy,
            )
        except CloudClearanceError:
            continue
        cleared.append(sentence)
    return tuple(cleared)


def build_qa_blocks(question: str, papers: Sequence[QaPaper]) -> tuple[LlmInputBlock, ...]:
    """送給模型的文件區塊（還沒放行；閘門逐塊 `clear_for_cloud`）：每篇照編號依序放摘要
    （`<document type="abstract" number="n">`，來源照 `paper_abstract.source`）與通過核對的假設原句
    （`type="hypothesis"`，來源照它所在的那一段），最後是問題（`type="query"`，來源 `user_query`）。

    Raises:
        ValueError: 沒有論文、編號不是從 1 起連號，或問題只有空白。
    """
    if not papers:
        raise ValueError("至少要有一篇論文")
    if [paper.number for paper in papers] != list(range(1, len(papers) + 1)):
        raise ValueError("論文的編號要從 1 起連號")
    if looks_blank(question):
        raise ValueError("問題不能只有空白")
    blocks: list[LlmInputBlock] = []
    for paper in papers:
        abstract = paper.abstract
        blocks.append(
            LlmInputBlock(
                DocumentType.ABSTRACT,
                abstract_content_source(abstract.source),
                wrap_numbered_document(DocumentType.ABSTRACT, paper.number, abstract.content),
            )
        )
        for sentence, source in verified_hypotheses(paper):
            blocks.append(
                LlmInputBlock(
                    DocumentType.HYPOTHESIS,
                    source,
                    wrap_numbered_document(DocumentType.HYPOTHESIS, paper.number, sentence),
                )
            )
    query = wrap_document(DocumentType.QUERY, question)
    blocks.append(LlmInputBlock(DocumentType.QUERY, ContentSource.USER_QUERY, query))
    return tuple(blocks)


# --- 第一行的路由標記 -------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class QaParse:
    """解析模型輸出的結果：`route`（成功）或 `failure`（失敗的原因代碼）剛好一個有值。

    - `topic_key`：只有 `count_redirect`、而且 key 在主題清單裡時有值。
    - `answer_text`：只有 `answer` 有，是第一行之後的全部文字（原樣，不去空白）；其他路由第一行
      之後的內容不在這裡。內容不進 `repr`。

    Raises:
        ValueError: 欄位組合不對（`route` 與 `failure` 不是剛好一個、`answer` 沒有本文、別的路由帶了
            本文、`count_redirect` 以外帶了 key）。
    """

    route: QaRoute | None
    failure: ErrorCode | None = None
    topic_key: str | None = None
    answer_text: str | None = field(default=None, repr=False)

    def __post_init__(self) -> None:
        if (self.route is None) == (self.failure is None):
            raise ValueError("route 與 failure 要剛好一個有值")
        if self.route is not None and self.route not in MODEL_ROUTES:
            raise ValueError("模型的第一行選不了 retrieval_only")
        if (self.route is QaRoute.ANSWER) != (self.answer_text is not None):
            raise ValueError("只有 answer 帶本文，而且一定要帶")
        if self.topic_key is not None and self.route is not QaRoute.COUNT_REDIRECT:
            raise ValueError("只有 count_redirect 能帶主題 key")


@dataclass(frozen=True, slots=True)
class QaStep:
    """餵一段之後知道的事：`decided` 是目前的判定（第一行還沒收完是 None＝還不知道）；`text` 是
    這一段裡屬於回答本文的字（只有判定是 `answer` 時有，其他是空字串）。判定是 `answer` 時
    `decided.answer_text` 在 `finish` 之前是空字串（本文一段一段在 `text` 給）。判定之後還可能變成
    失敗（本文出現不收的字元、`finish` 時本文是空的）：最後的結果以 `finish` 為準。"""

    decided: QaParse | None
    text: str = field(default="", repr=False)


_PENDING_ANSWER: Final = ""  # `answer` 判定之後、`finish` 之前，`QaParse.answer_text` 暫放的值


class QaOutputParser:
    """一段一段讀模型的輸出（串流用；整段一次讀用 `parse_qa_output`）。

    - `feed(段落)`：回 `QaStep`。第一行還沒收完時 `decided` 是 None；收完就決定路由。`answer` 之後
      每一段的本文原樣回在 `text`；其他路由之後的內容直接丟掉，不累積。
    - `finish()`：輸出結束，回最後的結果（第一行沒有換行就結束時照那一行判定；`answer` 的本文只有
      空白就是 `qa_answer_empty`）。之後不能再 `feed`。

    只累積第一行（最多 `ROUTE_LINE_MAX` 個字元，再加一個可能是 `\\r\\n` 前半的 `\\r`；超過立刻判定
    失敗，先算長度、不先接字串）與 `answer` 的本文。`\\r`、`\\n` 被切在兩段也一樣：還沒收到 `\\n`
    時結尾的 `\\r` 先留著，下一段開頭是 `\\n` 才當換行。
    """

    def __init__(self, topic_keys: Iterable[str]) -> None:
        self._topic_keys = frozenset(topic_keys)
        self._line = ""
        self._decided: QaParse | None = None
        self._body: list[str] = []
        self._body_has_text = False
        self._finished = False

    def feed(self, chunk: str) -> QaStep:
        """讀一段輸出（見類別說明）。

        Raises:
            TypeError: `chunk` 不是字串。
            ValueError: 已經 `finish` 過。
        """
        if not isinstance(chunk, str):
            raise TypeError("模型輸出要是字串")
        if self._finished:
            raise ValueError("已經結束，不能再讀")
        if self._decided is None:
            newline = chunk.find("\n")
            if newline < 0:
                length = len(self._line) + len(chunk)
                last = chunk[-1:] if chunk else self._line[-1:]
                # 還沒換行：長度只可能再多一個 `\r`（下一段開頭是 `\n` 時算換行）。
                if length > ROUTE_LINE_MAX + 1 or (length > ROUTE_LINE_MAX and last != "\r"):
                    self._fail(ErrorCode.QA_ROUTE_INVALID)
                    return QaStep(self._decided)
                self._line += chunk
                return QaStep(None)
            if len(self._line) + newline > ROUTE_LINE_MAX + 1:
                self._fail(ErrorCode.QA_ROUTE_INVALID)
                return QaStep(self._decided)
            self._decided = self._decide(self._line + chunk[:newline], ended_by_newline=True)
            self._line = ""
            chunk = chunk[newline + 1 :]
        if self._decided.route is not QaRoute.ANSWER:
            return QaStep(self._decided)
        # 先讀本文（本文有不收的字元時判定會變成失敗），再回目前的判定。
        text = self._take_body(chunk)
        return QaStep(self._decided, text)

    def finish(self) -> QaParse:
        """輸出結束，回最後的結果（見類別說明）。重複呼叫回同一個結果。"""
        if not self._finished:
            self._finished = True
            if self._decided is None:
                self._decided = self._decide(self._line, ended_by_newline=False)
                self._line = ""
            if self._decided.route is QaRoute.ANSWER:
                if self._body_has_text:
                    self._decided = QaParse(QaRoute.ANSWER, answer_text="".join(self._body))
                else:
                    self._fail(ErrorCode.QA_ANSWER_EMPTY)
        assert self._decided is not None
        return self._decided

    def _fail(self, reason: ErrorCode) -> None:
        self._decided = QaParse(None, failure=reason)
        self._body.clear()
        self._line = ""

    def _decide(self, line: str, *, ended_by_newline: bool) -> QaParse:
        if ended_by_newline and line.endswith("\r"):
            # `\r\n` 換行：只拿掉緊接在 `\n` 前的那一個 `\r`；其他地方的 `\r` 留著（對不上標記）。
            line = line[:-1]
        if len(line) > ROUTE_LINE_MAX:
            return QaParse(None, failure=ErrorCode.QA_ROUTE_INVALID)
        match = _ROUTE_LINE.fullmatch(line.strip(_EDGE_SPACE))
        if match is None:
            return QaParse(None, failure=ErrorCode.QA_ROUTE_INVALID)
        route = match.group("route")
        if route is not None:
            route_value = QaRoute(route)
            if route_value is QaRoute.ANSWER:
                return QaParse(QaRoute.ANSWER, answer_text=_PENDING_ANSWER)
            return QaParse(route_value)
        key = match.group("key")
        return QaParse(QaRoute.COUNT_REDIRECT, topic_key=key if key in self._topic_keys else None)

    def _take_body(self, text: str) -> str:
        if not text:
            return ""
        if any(char not in _BODY_ALLOWED and is_rejected_character(char) for char in text):
            self._fail(ErrorCode.QA_ANSWER_INVALID_CHARACTER)
            return ""
        self._body.append(text)
        if not looks_blank(text):
            self._body_has_text = True
        return text


def parse_qa_output(text: str, topic_keys: Iterable[str]) -> QaParse:
    """整段模型輸出一次解析（＝`QaOutputParser` 餵一次再 `finish`）。

    Raises:
        TypeError: `text` 不是字串。
    """
    parser = QaOutputParser(topic_keys)
    parser.feed(text)
    return parser.finish()


# --- 結果 -------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class QaProvenance:
    """這一題的來歷（AI 標章、Story 5.2 的 `done` 用）：模型、prompt 版本、`derivation_run`
    的 ID。"""

    model: str
    prompt_version: int
    run_id: uuid.UUID


@dataclass(frozen=True, slots=True)
class QaResult:
    """一題問答的結果（`services/qa.answer_question` 回的；Story 5.2 接著做串流、出處驗證與保存）。

    - `route` 與 `failure_reason` 剛好一個有值（失敗＝`route` 是 None，帶全站共用的錯誤代碼）。
    - `topic_key`：只有 `count_redirect`、而且 key 在主題清單裡時有。
    - `answer_text`：只有 `answer` 有（模型第一行之後的文字；出處 `[n]` 還沒驗證）。內容不進
      `repr`。
    - `references`：編號表（這一題的編號 → 論文 ID，照編號）；有送給模型才有。
    - `no_abstract`：「可能相關、但沒有摘要」清單；`retrieval_only` 沒有（沒有檢索）。
    - `blocked_count`：候選裡有摘要、但來源不能送雲端的篇數。
    - `provenance`：有建 `derivation_run`（呼叫過或差一點呼叫）時才有。
    - `cost_usd`：有記 `llm_call` 時的費用。

    Raises:
        ValueError: 欄位組合不對（含 `answer` 的本文看起來空白、`retrieval_only` 帶了計數或費用）。
    """

    route: QaRoute | None
    failure_reason: ErrorCode | None = None
    topic_key: str | None = None
    answer_text: str | None = field(default=None, repr=False)
    references: tuple[QaReference, ...] = ()
    no_abstract: tuple[NoAbstractPaper, ...] = ()
    blocked_count: int = 0
    provenance: QaProvenance | None = None
    cost_usd: Decimal | None = None

    def __post_init__(self) -> None:
        if (self.route is None) == (self.failure_reason is None):
            raise ValueError("route 與 failure_reason 要剛好一個有值")
        if (self.route is QaRoute.ANSWER) != (self.answer_text is not None):
            raise ValueError("只有 answer 帶本文，而且一定要帶")
        if self.answer_text is not None and looks_blank(self.answer_text):
            raise ValueError("answer 的本文不能只有空白")
        if self.topic_key is not None and self.route is not QaRoute.COUNT_REDIRECT:
            raise ValueError("只有 count_redirect 能帶主題 key")
        if self.route is QaRoute.ANSWER and not self.references:
            raise ValueError("answer 一定有編號表")
        if self.route is QaRoute.RETRIEVAL_ONLY and (
            self.references
            or self.no_abstract
            or self.provenance is not None
            or self.blocked_count != 0
            or self.cost_usd is not None
        ):
            raise ValueError("retrieval_only 沒有檢索、沒有呼叫模型")
        if [reference.number for reference in self.references] != list(
            range(1, len(self.references) + 1)
        ):
            raise ValueError("編號表要從 1 起連號")
        if type(self.blocked_count) is not int or self.blocked_count < 0:
            raise ValueError("blocked_count 要是 ≥ 0 的整數")
