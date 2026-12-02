"""論文列（清單上的一篇論文）的層間資料（Story 3.16；3.13 的論文清單也用同一份）。

`repo/paper_rows.find_paper_rows` 讀出來的欄位（`PaperRowFacts`）；API 回應的形狀是
`domain/contracts.PaperRow`，這裡不管 JSON。

- `authors` 只有前 `PAPER_ROW_AUTHOR_LIMIT` 位，`author_count` 是全部的人數。
- `doi` 是正規化後的寫法；一篇有好幾個時是最早記上的那一個（`external_id.created_at, id`），和論文頁
  一樣（ADR-0048 第 3 點）。
- `has_abstract`：有沒有目前的摘要（`paper_abstract.is_current` 那一筆）。
- `in_my_library`：這篇在不在讀的人自己的文獻庫（Story 3.17、ADR-0053）；系統與訪客讀時一律假。
  預設假：沒有算的地方不會說成「在」。
- `is_excluded`：這篇有沒有被排除（`excluded_reason` 有值）；只帶「有沒有」，不帶原因。不進 API
  回應（`contracts.PaperRow` 沒有這一欄）：呼叫端自己判斷要不要列——文獻庫照列，搜尋與找相似論文
  跳過（K-4e-1 甲、ADR-0050 第 3 節、ADR-0049 第 6 點）。預設假，和 `in_my_library` 一樣只有
  `find_paper_rows` 讀出時才是真的值。
- `summary_research_question`：論文頁**現在顯示的那一份**中文重點的第一欄（研究問題）；論文頁不顯示
  中文重點內容、或研究問題那一欄是空的時是 None（epic-4h PR A）。由
  `repo/ai_blocks.find_summary_research_questions` 判定（和論文頁的 `find_ai_block` 同一套）；
  文字是模型產生的，前端當純文字顯示。預設 None：沒有讀的地方不會說成「有」。
"""

import uuid
from dataclasses import dataclass
from typing import Final

# 論文列只列前幾位作者（其餘以人數表示）。
PAPER_ROW_AUTHOR_LIMIT: Final = 3


@dataclass(frozen=True, slots=True)
class PaperRowFacts:
    """論文列要的論文欄位（`repo/paper_rows.find_paper_rows` 回的一列）。

    Raises:
        ValueError: `authors` 不是字串的 tuple、超過 `PAPER_ROW_AUTHOR_LIMIT` 位、比 `author_count`
            多，或 `author_count` 是負的。
    """

    paper_id: uuid.UUID
    title: str
    authors: tuple[str, ...]
    author_count: int
    publication_year: int | None
    journal_issn_l: str | None
    doi: str | None
    has_abstract: bool
    in_scope: bool
    is_retracted: bool
    in_my_library: bool = False
    is_excluded: bool = False
    summary_research_question: str | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.authors, tuple) or not all(
            isinstance(author, str) for author in self.authors
        ):
            raise ValueError("authors 要是字串的 tuple")
        if len(self.authors) > PAPER_ROW_AUTHOR_LIMIT:
            raise ValueError(f"authors 最多 {PAPER_ROW_AUTHOR_LIMIT} 位")
        if type(self.author_count) is not int or self.author_count < len(self.authors):
            raise ValueError("author_count 要是整數，而且不少於 authors 的人數")
