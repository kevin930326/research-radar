"""示範站自我檢查的全文比對（Story 13.1、ADR-0061）：純函式的部分。資料全部是自己編的。

對真的資料庫、整個匯出流程的測試在 `tests/integration/test_demo_export_home.py`。
"""

import json
import uuid
from pathlib import Path
from typing import Any

import pytest
from hypothesis import given
from hypothesis import strategies as st

from radar.domain.demo_text_check import (
    MIN_COMPARED_CHARS,
    WithheldText,
    WithheldTextIndex,
    check_withheld_text,
    comparable_text,
)
from radar.domain.fingerprints import demo_text_sha256

ROOT = Path(__file__).resolve().parents[2]
PREVIEW = ROOT / "web" / "e2e" / "fixtures" / "demo-preview"
INDEX = "2-1/papers-index.json"

PAPER = uuid.UUID(int=1)
OTHER = uuid.UUID(int=2)
SECRET = 'A "made up" abstract\nabout imaginary   widgets: 40% of them\tfail in 2025.'


def _index(*items: WithheldText) -> WithheldTextIndex:
    withheld = WithheldTextIndex()
    withheld.add_abstracts(items)
    return withheld


def _file(value: object, *, ascii_only: bool = False) -> bytes:
    return json.dumps(value, ensure_ascii=ascii_only).encode("utf-8")


@pytest.mark.parametrize(
    "content",
    [
        _file({"abstract": SECRET}),
        _file({"abstract": SECRET}, ascii_only=True),
        _file({SECRET: 1}),
        _file([[{"x": ["before", f"longer {SECRET.upper()} text"]}]]),
        _file({"url": "https://example.org/?q=" + SECRET.replace("%", "%25").replace(" ", "%20")}),
        SECRET.encode("utf-8"),
    ],
    ids=["字串值", "跳脫過", "鍵", "陣列裡、夾在中間", "百分比編碼", "不是 JSON"],
)
def test_the_whole_text_is_found_wherever_it_is(content: bytes) -> None:
    withheld = _index(WithheldText(PAPER, "Some title", SECRET))

    assert withheld.papers_in(content) == {PAPER}


def test_only_the_whole_text_counts() -> None:
    withheld = _index(WithheldText(PAPER, "Some title", SECRET))

    # 開頭一樣、後面不同（長度一樣）；被截斷；正規化後差一個字：都不算（已知限制）。
    assert withheld.papers_in(_file(SECRET[:-1] + "!")) == frozenset()
    assert withheld.papers_in(_file(SECRET[:-1])) == frozenset()
    assert withheld.papers_in(_file(SECRET.replace("widgets", "gadgets"))) == frozenset()
    assert withheld.papers_in(_file("")) == frozenset()


def test_texts_with_the_same_beginning_are_told_apart() -> None:
    longer = SECRET + " And one more made up sentence."
    withheld = _index(WithheldText(PAPER, "t", SECRET), WithheldText(OTHER, "t", longer))

    assert withheld.papers_in(_file(SECRET)) == {PAPER}
    assert withheld.papers_in(_file(longer)) == {PAPER, OTHER}


def test_the_same_text_names_every_paper_that_has_it() -> None:
    # 兩篇存著一模一樣的文字：兩篇都要報；開頭與長度一樣、內容不同的第三篇不報。
    similar = SECRET[:-2] + "6."
    third = uuid.UUID(int=3)
    withheld = _index(
        WithheldText(PAPER, "t", SECRET),
        WithheldText(OTHER, "t", SECRET.upper()),
        WithheldText(third, "t", similar),
    )

    assert withheld.papers_in(_file(SECRET)) == {PAPER, OTHER}
    assert withheld.papers_in(_file(similar)) == {third}


def test_short_texts_and_the_paper_s_own_title_are_skipped() -> None:
    assert MIN_COMPARED_CHARS == 40  # ADR-0061 寫的門檻：要改就兩邊一起改
    title = "A made up title that is clearly longer than the forty character limit"
    exactly = "x" * MIN_COMPARED_CHARS
    withheld = _index(
        WithheldText(uuid.UUID(int=1), title, "x" * (MIN_COMPARED_CHARS - 1)),
        WithheldText(uuid.UUID(int=2), title, exactly),
        WithheldText(uuid.UUID(int=3), title, title.upper()),
        WithheldText(uuid.UUID(int=4), title, title.removeprefix("A made up ")),
        WithheldText(uuid.UUID(int=5), title, f"{title}. And then some more text."),
        WithheldText(uuid.UUID(int=6), "Another title", title),
    )

    # 太短 1 篇、等於標題或被標題包含 2 篇；剛好 40 個字的、比標題長的、和別篇標題一樣的都照比。
    coverage = withheld.coverage
    assert (coverage.papers, coverage.skipped_short, coverage.skipped_title) == (6, 1, 2)
    assert withheld.papers_in(_file(exactly)) == {uuid.UUID(int=2)}
    assert withheld.papers_in(_file(f"{title}. And then some more text.")) == {
        uuid.UUID(int=5),
        uuid.UUID(int=6),
    }


def test_ai_texts_are_compared_but_not_counted_as_abstracts() -> None:
    withheld = WithheldTextIndex()
    withheld.add_ai_texts(
        [WithheldText(PAPER, "t", SECRET), WithheldText(OTHER, "t", "短的一欄"), _long_title_text()]
    )

    assert withheld.papers_in(_file(SECRET)) == {PAPER}
    assert withheld.papers_in(_file("短的一欄")) == frozenset()
    assert withheld.papers_in(_file(_long_title_text().text)) == frozenset()
    assert withheld.abstract_paper_ids == frozenset()
    coverage = withheld.coverage
    assert (coverage.papers, coverage.skipped_short, coverage.skipped_title) == (0, 0, 0)


def _long_title_text() -> WithheldText:
    title = "A hypothesis that happens to be the whole made up title of the paper"
    return WithheldText(OTHER, title, title)


def test_objects_never_print_the_text() -> None:
    item = WithheldText(PAPER, "Hidden title", SECRET)

    assert "Hidden" not in repr(item)
    assert "widgets" not in repr(item)
    assert "widgets" not in repr(_index(item))
    assert "widgets" not in repr(vars(_index(item))["_by_prefix"].values())


# 夾帶的文字：任何字（含組合字元、各種空白），正規化後夠長；放在任何字串的中間都要找得到。
_ANY_CHARACTER = st.characters(codec="utf-8")
_PADDING = st.text(alphabet=_ANY_CHARACTER, max_size=20)


@given(
    text=st.text(alphabet=_ANY_CHARACTER, min_size=30, max_size=120),
    before=_PADDING,
    after=_PADDING,
)
def test_any_long_text_between_spaces_is_found(text: str, before: str, after: str) -> None:
    if len(comparable_text(text)) < MIN_COMPARED_CHARS:
        text += " made up padding so that it is long enough"
    withheld = _index(WithheldText(PAPER, "", text))
    if withheld.coverage.skipped_short:
        return

    # 前後用空白隔開：緊貼著的組合字元會和頭尾的字合成另一個字，那是不同的文字。
    assert withheld.papers_in(_file({"x": f"{before} {text} {after}"})) == {PAPER}


# --- check_withheld_text --------------------------------------------------------------------


def _files() -> dict[str, bytes]:
    return {
        path.relative_to(PREVIEW).as_posix(): path.read_bytes()
        for path in sorted(PREVIEW.rglob("*"))
        if path.is_file()
    }


def _with_abstract() -> list[uuid.UUID]:
    index = json.loads(_files()[INDEX])
    return [
        uuid.UUID(paper_id)
        for paper_id, has in zip(index["id"], index["has_abstract"], strict=True)
        if has
    ]


def test_every_file_is_searched_and_named() -> None:
    first, second = _with_abstract()[:2]
    withheld = _index(WithheldText(first, "t", SECRET), WithheldText(second, "t", "short"))
    planted: dict[str, Any] = {"planted": SECRET}
    files = _files()

    assert check_withheld_text(files, withheld, excluded_paper_ids=[first, second]) == []
    for path in files:
        if path == INDEX:  # 索引壞掉時另外報（下一條）
            continue
        broken = {**files, path: _file(planted)}
        assert check_withheld_text(broken, withheld, excluded_paper_ids=[first, second]) == [
            f"{path}：出現排除清單裡的出版社或期刊的論文 {first} 的摘要或 AI 產出的文字"
        ]


def test_an_abstract_that_was_not_read_fails() -> None:
    first, second = _with_abstract()[:2]
    # 一篇讀到了、一篇沒讀到；太短沒比的也算讀到。
    withheld = _index(WithheldText(first, "t", "short"))

    assert check_withheld_text(_files(), withheld, excluded_paper_ids=[first, second]) == [
        f"{INDEX}：排除清單裡的出版社或期刊有 2 篇有摘要，其中 1 篇的摘要沒有讀到，全文比對不完整"
    ]
    assert check_withheld_text(_files(), withheld, excluded_paper_ids=[first]) == []


def test_only_excluded_papers_with_an_abstract_must_be_read() -> None:
    index = json.loads(_files()[INDEX])
    without = [
        uuid.UUID(paper_id)
        for paper_id, has in zip(index["id"], index["has_abstract"], strict=True)
        if not has
    ]
    assert without

    # 排除清單的論文全部都沒有摘要：讀到 0 篇是正常的。
    assert check_withheld_text(_files(), _index(), excluded_paper_ids=without) == []


def test_a_missing_or_broken_index_cannot_confirm_the_reading() -> None:
    files = _files()
    missing = {path: content for path, content in files.items() if path != INDEX}

    assert check_withheld_text(missing, _index(), excluded_paper_ids=[]) == [
        "papers-index.json：沒有這個檔，無法確認該比對的摘要都讀到了"
    ]
    assert check_withheld_text({**files, INDEX: b"{}"}, _index(), excluded_paper_ids=[]) == [
        f"{INDEX}：形狀不對，無法確認該比對的摘要都讀到了"
    ]


def test_the_digest_only_takes_text() -> None:
    assert len(demo_text_sha256("x")) == 32
    demo_text_sha256("\ud800")  # 落單的代理字元不丟例外
    with pytest.raises(TypeError, match="只收 str"):
        demo_text_sha256(b"x")  # type: ignore[arg-type]
