"""中文查詢先翻成英文（epic-4g、ADR-0068）的 domain 規則：模型輸出當使用者輸入驗。

`validate_translation(輸出, max_length=…)` 依序：

1. 只取第一行（`\\r\\n`、`\\r`、`\\n` 切開；後面幾行不看、不存進結果）。
2. 去掉頭尾空白。
3. 不能是空的（只有空白與零寬連接也算空的）→ `query_translate_empty`。
4. 長度不超過 `max_length`（和查詢字串同一個上限 `RetrievalConfig.query_max_length`）
   → `query_translate_too_long`。
5. 不能有控制字元與看不見的格式字元（`domain/member_text_characters` 的共用清單，和查詢字串、
   成員的一行輸入同一份）→ `query_translate_invalid_character`。
6. 大部分是拉丁字母：字母（Unicode 的 L 類）裡拉丁字母至少 `MIN_LATIN_LETTER_SHARE`，而且至少
   一個拉丁字母（照抄中文、只有數字或符號都不過）→ `query_translate_not_latin`。

驗不過丟 `OutputRejectedError(原因代碼)`（訊息不含輸出內容）。驗過的字只當全文檢索腿與英文向量的
查詢字：一律以參數帶進 SQL、不回給前端、不顯示、不進日誌。
"""

import re
import unicodedata
from fractions import Fraction
from typing import Final

from radar.domain.ai_outputs import OutputRejectedError
from radar.domain.errors import ErrorCode
from radar.domain.member_text_characters import is_rejected_character, looks_blank

# 字母裡拉丁字母至少要佔幾成（4/5）：英文的學術用語偶爾夾一個希臘字母（例如 α）或專有名詞的變音
# 字母（é 也是拉丁字母）還過得了；照抄中文、中英各半都不過。
MIN_LATIN_LETTER_SHARE: Final = Fraction(4, 5)
_FIRST_LINE: Final = re.compile(r"\r\n|\r|\n")


def _is_latin_letter(char: str) -> bool:
    return unicodedata.name(char, "").startswith("LATIN ")


def validate_translation(output: str, *, max_length: int) -> str:
    """驗模型回的翻譯（見模組說明），回第一行去掉頭尾空白的字。

    Raises:
        OutputRejectedError: 驗不過（`code` 分得出是哪一條）。
        TypeError: `output` 不是字串。
    """
    if not isinstance(output, str):
        raise TypeError("翻譯的輸出要是字串")
    text = _FIRST_LINE.split(output, maxsplit=1)[0].strip()
    if looks_blank(text):
        raise OutputRejectedError(ErrorCode.QUERY_TRANSLATE_EMPTY)
    if len(text) > max_length:
        raise OutputRejectedError(ErrorCode.QUERY_TRANSLATE_TOO_LONG)
    if any(is_rejected_character(char) for char in text):
        raise OutputRejectedError(ErrorCode.QUERY_TRANSLATE_INVALID_CHARACTER)
    letters = [char for char in text if unicodedata.category(char).startswith("L")]
    latin = sum(1 for char in letters if _is_latin_letter(char))
    if latin == 0 or Fraction(latin, len(letters)) < MIN_LATIN_LETTER_SHARE:
        raise OutputRejectedError(ErrorCode.QUERY_TRANSLATE_NOT_LATIN)
    return text
