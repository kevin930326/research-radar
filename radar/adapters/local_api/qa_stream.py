"""把問答的串流（SSE）收成一整段結果（Story 15.1、ADR-0084；規則對照網頁的 `qa-stream.ts`）。

只做解析與檢查，不碰網路。串流裡的字是模型寫的，照不可信的輸入處理：

- 一個事件是 `event: <名稱>`、`data: <一行 JSON>`、一個空行；`:` 開頭的是註解（keep-alive）。
- 只有收到 `done` 才有結果；`error` 事件、沒有 `done` 就結束，都是「這一題沒有完成」
  （`qa_incomplete`），已經收到的文字不交出去。`error` 事件另外分得出來（`QaNotRecordedError`）：
  伺服器送它時沒有存問答紀錄。
- 順序與內容不對（`route` 兩次、`done` 之前沒有 `route`、不是 `answer` 卻有文字或出處、同一個編號
  指到兩篇、JSON 或型別不對、空字串的文字）是 `response_invalid`。
- 認不得的事件名稱略過；`status` 只驗是 JSON 物件，內容不看。
- `route` 是 `answer` 但沒有依據（`grounded` 是否、一個出處都沒有）→ 改成 `not_found`，文字整段
  拿掉。
- 出處不用伺服器的編號：照第一次出現的順序從 1 重編，同一篇只有一個編號。
"""

import uuid
from dataclasses import dataclass, field
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field

from radar.adapters.local_api.responses import WIRE, WireText, WireUuid, parse_wire
from radar.domain.local_api import (
    LocalApiError,
    LocalApiProblem,
    LocalCitation,
    LocalQaReply,
)
from radar.domain.qa import QaRoute


@dataclass(frozen=True)
class SseMessage:
    """一個完整的事件（`data` 有好幾行時用換行接起來）。"""

    event: str
    data: str = field(repr=False)  # 可能是答案的片段


class SseReader:
    """把收到的字拆成事件：事件可能被切在兩塊中間，也可能幾個黏在一起。行尾可以是 `\\n` 或
    `\\r\\n`。沒有收完的一行留到下一塊。"""

    def __init__(self) -> None:
        self._partial: list[str] = []
        self._event = ""
        self._data: list[str] = []

    def push(self, chunk: str) -> list[SseMessage]:
        """收一塊，回這一塊收完的事件。"""
        *ended, tail = chunk.split("\n")
        messages: list[SseMessage] = []
        for end in ended:
            line = "".join([*self._partial, end]).removesuffix("\r")
            self._partial.clear()
            message = self._line(line)
            if message is not None:
                messages.append(message)
        if tail:
            self._partial.append(tail)
        return messages

    def _line(self, line: str) -> SseMessage | None:
        if line == "":
            # 空行：一個事件結束。沒有 data 的（只有註解行）不算事件。
            message = SseMessage(self._event, "\n".join(self._data)) if self._data else None
            self._event, self._data = "", []
            return message
        # `:` 開頭的註解行：名稱是空的，下面兩個都對不上。
        name, _, value = line.partition(":")
        value = value.removeprefix(" ")
        if name == "event":
            self._event = value
        elif name == "data":
            self._data.append(value)
        return None


class _StatusData(BaseModel):
    model_config = WIRE


class _RouteData(BaseModel):
    model_config = WIRE

    route: QaRoute
    topic_key: WireText | None = None


class _TextData(BaseModel):
    model_config = WIRE

    kind: Literal["text"] | None = None
    text: WireText


class _CitationData(BaseModel):
    model_config = WIRE

    kind: Literal["citation"] | None = None
    number: int = Field(ge=1)
    paper_id: WireUuid


class _ProvenanceData(BaseModel):
    """來歷：模型寫的字一定要有來歷才交出去。只驗形狀，不往外給。"""

    model_config = WIRE

    model: WireText | None = None
    generated_at: datetime
    human_verified: bool


class _DoneData(BaseModel):
    """`no_abstract` 清單這一版不給，所以不定義。"""

    model_config = WIRE

    dropped_citations: int = Field(ge=0)
    grounded: bool
    provenance: _ProvenanceData | None = None
    remaining_questions: int | None = Field(default=None, ge=0)


class QaNotRecordedError(LocalApiError):
    """伺服器送了 `error` 事件：這一題沒有完成，不標「可能已經記了一筆」。存紀錄失敗會整個退回再送
    `error`，其他的 `error` 幾乎都在存紀錄之前；極少見的例外是存好之後、組 `done` 時才出錯，那時會少
    提醒一次。"""

    def __init__(self) -> None:
        super().__init__(LocalApiProblem.QA_INCOMPLETE)


def _invalid() -> LocalApiError:
    return LocalApiError(LocalApiProblem.RESPONSE_INVALID)


class QaCollector:
    """把一題的事件照順序收起來；`add` 收到 `done` 時回整段結果，其他時候回 None。"""

    def __init__(self) -> None:
        self._route: _RouteData | None = None
        self._pieces: list[str] = []
        # 伺服器的編號 → 論文（同一個編號不能指到兩篇）；論文 → 重編的編號。
        self._papers: dict[int, uuid.UUID] = {}
        self._numbers: dict[uuid.UUID, int] = {}

    def add(self, message: SseMessage) -> LocalQaReply | None:
        """收一個事件。

        Raises:
            QaNotRecordedError: `error` 事件（`qa_incomplete`）。
            LocalApiError: `response_invalid`（內容或順序不對）。
        """
        match message.event:
            case "status":
                parse_wire(_StatusData, message.data)
            case "route":
                if self._route is not None:
                    raise _invalid()
                self._route = parse_wire(_RouteData, message.data)
            case "text":
                text = parse_wire(_TextData, message.data)
                self._require_answer()
                self._pieces.append(text.text)
            case "citation":
                self._cite(parse_wire(_CitationData, message.data))
            case "done":
                return self._result(parse_wire(_DoneData, message.data))
            case "error":
                raise QaNotRecordedError
            case _:
                pass  # 認不得的事件：之後多一種時照樣能用
        return None

    def _require_answer(self) -> None:
        if self._route is None or self._route.route is not QaRoute.ANSWER:
            raise _invalid()

    def _cite(self, citation: _CitationData) -> None:
        self._require_answer()
        if self._papers.setdefault(citation.number, citation.paper_id) != citation.paper_id:
            raise _invalid()
        number = self._numbers.setdefault(citation.paper_id, len(self._numbers) + 1)
        self._pieces.append(f"[{number}]")

    def _result(self, done: _DoneData) -> LocalQaReply:
        if self._route is None:
            raise _invalid()
        route = self._route.route
        if route is QaRoute.ANSWER and done.grounded and self._numbers:
            if done.provenance is None:
                raise _invalid()
            return LocalQaReply(
                route=route,
                answer="".join(self._pieces),
                citations=tuple(
                    LocalCitation(number, paper_id) for paper_id, number in self._numbers.items()
                ),
                dropped_citations=done.dropped_citations,
                topic_key=None,
                remaining_questions=done.remaining_questions,
            )
        return LocalQaReply(
            # 回答沒有依據：當成找不到（伺服器的紀錄也是這樣記）。
            route=QaRoute.NOT_FOUND if route is QaRoute.ANSWER else route,
            answer=None,
            citations=(),
            dropped_citations=None,
            topic_key=self._route.topic_key if route is QaRoute.COUNT_REDIRECT else None,
            remaining_questions=done.remaining_questions,
        )
