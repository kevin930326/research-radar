"""出處驗證（Story 5.2、FR-29、ADR-0006「決定」第 3 點、ADR-0072）：邊讀模型的回答邊把 `[n]` 換成
驗證過的出處，沒通過的丟掉、計數。

接在 `domain/qa.QaOutputParser` 後面：路由判定是 `answer` 之後，`QaStep.text`（回答本文）一段一段
餵進 `CitationFilter.feed`，輸出結束時呼叫 `finish`。兩個解析器怎麼串、回答最後判定失敗時已經
送出的字怎麼辦，見 ADR-0072。

規則（prompt `qa_answer/v1` 只教 `[n]` 一種寫法，其他寫法一律當格式不對，**寧可丟掉也不放行**）：

- 讀到「`[` 後面接數字」（`str.isdigit()`，含全形數字與上標數字）開始扣住，等到 `]`：
  - 整段剛好是半形的 `[n]`（n 是 1 起的十進位整數、沒有前導 0），而且 n 在這一題的編號表裡 →
    出處段（編號＋論文 ID，ID 由編號表查）。
  - 其他（不在表裡、`[01]`、`[0]`、`[1, 2]`、`[１]`、`[1a]`…）→ 丟掉、計數加一。
- 扣住最多 `HOLD_LIMIT`（12）個字元（含 `[`；收尾的 `]` 不算，所以最長的出處是 `[` ＋ 11 位數字
  ＋ `]`）。扣著 12 個字元時再來一個不是 `]` 的字 → 扣住的那一段丟掉、計數加一，那一個字照一般文字
  處理（可能又是一個 `[`）。
- 扣住時遇到換行（`\\n`、`\\r`）：出處不會跨行，扣住的那一段丟掉、計數加一，換行照常送。
- 輸出結束時還在扣住（例如 `[12` 就結束）→ 丟掉、計數加一。
- `[` 後面不是數字（`[sic]`、`[-1]`、`[[1]]` 的第一個 `[`）→ 照一般文字送出，不扣、不丟、不計數。
  `[` 剛好是一段的最後一個字時先留著，等下一段的第一個字再決定。全形括號 `［` 不是 `[`，照一般文字。
- **丟掉一段之後不讓前後的字拼成出處**（審查 C1、N2）：丟掉之後，如果送出的文字最後一個字是 `[`
  （例如 `[[99]99]` 的第一個 `[`），後面緊接著的**數字**先扣住，**這段扣住只在數字期間**：
  - 遇到 `]` → 扣住的數字連 `]` 一起丟掉、計數加一（不會變成出處，即使編號在表裡）。
  - 遇到不是數字也不是 `]` 的字 → 只丟掉扣住的數字、計數加一，這個字照一般文字重新判斷（可能是
    `[`，開始一個新的出處）。所以 `[[99]2項發現 [1]` 後面的 `[1]` 照常是出處，不會被前面的垃圾吃掉。
  - 換行、扣住上限（一樣算進那個已經送出的 `[`）、結束的規則照舊。
  所以把文字段接起來（跳過丟掉的段）任何地方都不會出現 `[` 後面接數字。出處段會把文字隔開，`[[1]]`
  照舊是文字 `[`、出處 1、文字 `]`。

每次 `feed`／`finish` 回一串片段：`TextPiece`（照常送的字）、`CitationPiece`（驗證過的出處）、
`DroppedPiece`（丟掉的那一段，只給測試與計數，**不送給瀏覽器、不存**）。把全部片段的原文依序接起來
＝餵進來的全部文字（性質測試守）。內容不進 `repr`。
"""

import re
import uuid
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Final

# 扣住的上限（字元數，含開頭的 `[`；ADR-0006 第 3 點）。
HOLD_LIMIT: Final = 12

_OPEN: Final = "["
_CLOSE: Final = "]"
_LINE_BREAKS: Final = frozenset("\r\n")
# 唯一收的出處寫法：半形方括號、1 起的十進位整數、沒有前導 0。
_CITATION: Final = re.compile(r"\[([1-9][0-9]*)\]", re.ASCII)


@dataclass(frozen=True, slots=True)
class TextPiece:
    """照常送出的字。"""

    text: str = field(repr=False)


@dataclass(frozen=True, slots=True)
class CitationPiece:
    """驗證過的出處：這一題的編號與論文 ID（ID 由伺服器的編號表查，不是模型寫的）。"""

    number: int
    paper_id: uuid.UUID

    @property
    def source(self) -> str:
        """模型寫的原文（一定是 `[n]`）。"""
        return f"[{self.number}]"


@dataclass(frozen=True, slots=True)
class DroppedPiece:
    """丟掉的那一段（含開頭的 `[`）。只給測試與計數用，不送、不存。"""

    text: str = field(repr=False)


type CitationOutput = TextPiece | CitationPiece | DroppedPiece


def piece_source(piece: CitationOutput) -> str:
    """片段對應的模型原文（把全部片段的原文接起來＝餵進來的全部文字）。"""
    if isinstance(piece, CitationPiece):
        return piece.source
    return piece.text


class CitationFilter:
    """一段一段讀回答本文，把 `[n]` 換成驗證過的出處（見模組說明）。

    `references`：這一題的編號表（編號 → 論文 ID）。`dropped` 是到目前為止丟掉幾個。
    """

    def __init__(self, references: Mapping[int, uuid.UUID]) -> None:
        table = dict(references)
        for number, paper_id in table.items():
            if type(number) is not int or number < 1:
                raise ValueError("編號表的編號要是 ≥ 1 的整數")
            if not isinstance(paper_id, uuid.UUID):
                raise TypeError("編號表的論文 ID 要是 UUID")
        self._references = table
        self._held = ""  # 扣住的字（以 `[` 開頭）；只有一個 `[` 時還不知道後面是不是數字
        # 扣住的是「已經當文字送出的 `[`」後面的數字（丟掉之後，見模組說明）：`_held` 的第一個 `[`
        # 已經送出，不算這一段的原文；只扣數字，收尾一律丟掉。
        self._orphan = False
        self._last_text = ""  # 送出的文字最後一個字（出處段之後重來）
        self._dropped = 0
        self._finished = False

    @property
    def dropped(self) -> int:
        """到目前為止丟掉幾個出處。"""
        return self._dropped

    def feed(self, chunk: str) -> list[CitationOutput]:
        """讀一段本文，回這一段能決定的片段（扣住的留到之後）。

        Raises:
            TypeError: `chunk` 不是字串。
            ValueError: 已經 `finish` 過。
        """
        if not isinstance(chunk, str):
            raise TypeError("回答本文要是字串")
        if self._finished:
            raise ValueError("已經結束，不能再讀")
        out: list[CitationOutput] = []
        text: list[str] = []
        for char in chunk:
            self._step(char, out, text)
        _flush(out, text)
        return out

    def finish(self) -> list[CitationOutput]:
        """本文結束：還扣著的處理掉（只有一個 `[` → 照一般文字；扣住的出處 → 丟掉、計數）。重複呼叫
        回空的。"""
        if self._finished:
            return []
        self._finished = True
        held, self._held = self._held, ""
        if not held:
            return []
        if held == _OPEN:
            self._last_text = held
            return [TextPiece(held)]
        return [self._drop(held)]

    def _text(self, char: str, text: list[str]) -> None:
        text.append(char)
        self._last_text = char

    def _drop(self, held: str) -> DroppedPiece:
        """丟掉扣住的那一段、計數加一（接在已送出的 `[` 後面的，只丟它自己的字）。"""
        self._dropped += 1
        source = held[1:] if self._orphan else held
        self._orphan = False
        return DroppedPiece(source)

    def _step(self, char: str, out: list[CitationOutput], text: list[str]) -> None:
        held = self._held
        if not held:
            if char == _OPEN:
                self._held = char
            elif self._last_text == _OPEN and char.isdigit():
                # 已經送出的 `[` 後面緊接著數字（中間是丟掉的段）：扣住、收尾一律丟掉（審查 C1）。
                self._held = _OPEN + char
                self._orphan = True
            else:
                self._text(char, text)
            return
        if held == _OPEN and not char.isdigit():
            # `[` 後面不是數字：不是出處，照一般文字；這個字重新判斷（可能又是 `[`）。
            self._text(held, text)
            self._held = ""
            self._step(char, out, text)
            return
        if self._orphan and char != _CLOSE and not char.isdigit():
            # 防拼接的扣住只在數字期間（審查 N2）：只丟掉扣住的數字，這個字照一般文字重新判斷。
            self._held = ""
            _flush(out, text)
            out.append(self._drop(held))
            self._step(char, out, text)
            return
        if char == _CLOSE:
            self._held = ""
            _flush(out, text)
            out.append(self._close(held + char))
            return
        if char in _LINE_BREAKS or len(held) >= HOLD_LIMIT:
            # 換行或超過上限：扣住的丟掉，這個字照一般文字重新判斷。
            self._held = ""
            _flush(out, text)
            out.append(self._drop(held))
            self._step(char, out, text)
            return
        self._held = held + char

    def _close(self, held: str) -> CitationPiece | DroppedPiece:
        if not self._orphan:
            match = _CITATION.fullmatch(held)
            if match is not None:
                number = int(match.group(1))
                paper_id = self._references.get(number)
                if paper_id is not None:
                    self._last_text = ""
                    return CitationPiece(number, paper_id)
        return self._drop(held)


def _flush(out: list[CitationOutput], text: list[str]) -> None:
    if text:
        out.append(TextPiece("".join(text)))
        text.clear()
