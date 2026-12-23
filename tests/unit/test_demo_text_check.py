"""示範站自我檢查的全文比對（Story 13.1、ADR-0061）：純函式的部分。資料全部是自己編的。

對真的資料庫、整個匯出流程的測試在 `tests/integration/test_demo_export_home.py`。
"""

import json
import uuid
from pathlib import Path

import pytest
from hypothesis import given
from hypothesis import strategies as st

from radar.domain import demo_text_check
from radar.domain.demo_text_check import (
    MIN_COMPARED_CHARS,
    WithheldKind,
    WithheldText,
    WithheldTextIndex,
    check_withheld_text,
    comparable_text,
)
from radar.domain.fingerprints import demo_text_sha256

ROOT = Path(__file__).resolve().parents[2]
PREVIEW = ROOT / "web" / "e2e" / "fixtures" / "demo-preview"
INDEX = "2-1/papers-index.json"
SHARD = "2-1/papers/000.json"

PAPER = uuid.UUID(int=1)
OTHER = uuid.UUID(int=2)
SECRET = 'A "made up" abstract\nabout imaginary   widgets: 40% of them\tfail in 2025.'


def _index(*items: WithheldText) -> WithheldTextIndex:
    withheld = WithheldTextIndex()
    withheld.add_abstracts(items)
    return withheld


def _papers_in(withheld: WithheldTextIndex, value: object) -> set[uuid.UUID]:
    """`value` 裡找到的是哪幾篇的文字。"""
    return {paper_id for paper_id, _ in withheld.found_in(value)}


def _file(value: object, *, ascii_only: bool = False) -> bytes:
    return json.dumps(value, ensure_ascii=ascii_only).encode("utf-8")


@pytest.mark.parametrize(
    "content",
    [
        _file({"abstract": SECRET}),
        _file({SECRET: 1}),
        _file([[{"x": ["before", f"longer {SECRET.upper()} text"]}]]),
        _file({"url": "https://example.org/?q=" + SECRET.replace("%", "%25").replace(" ", "%20")}),
    ],
    ids=["字串值", "鍵", "陣列裡、夾在中間", "百分比編碼"],
)
def test_the_whole_text_is_found_wherever_it_is(content: bytes) -> None:
    withheld = _index(WithheldText(PAPER, "Some title", SECRET))

    assert _papers_in(withheld, json.loads(content)) == {PAPER}


def test_a_plain_percent_sign_is_not_read_twice(monkeypatch: pytest.MonkeyPatch) -> None:
    # 摘要常有「25%」：還原百分比編碼之後沒有變的，不再掃第二次。
    read: list[str] = []

    def spy(text: str) -> str:
        read.append(text)
        return comparable_text(text)

    monkeypatch.setattr(demo_text_check, "comparable_text", spy)
    _index().found_in(["about 25% of them", "a%20b"])

    assert read == ["about 25% of them", "a%20b", "a b"]


def test_only_the_whole_text_counts() -> None:
    withheld = _index(WithheldText(PAPER, "Some title", SECRET))

    # 開頭一樣、後面不同（長度一樣）；被截斷；正規化後差一個字：都不算（已知限制）。
    assert _papers_in(withheld, SECRET[:-1] + "!") == set()
    assert _papers_in(withheld, SECRET[:-1]) == set()
    assert _papers_in(withheld, SECRET.replace("widgets", "gadgets")) == set()
    assert _papers_in(withheld, "") == set()


def test_texts_with_the_same_beginning_are_told_apart() -> None:
    longer = SECRET + " And one more made up sentence."
    withheld = _index(WithheldText(PAPER, "t", SECRET), WithheldText(OTHER, "t", longer))

    assert _papers_in(withheld, SECRET) == {PAPER}
    assert _papers_in(withheld, longer) == {PAPER, OTHER}


def test_the_same_text_names_every_paper_that_has_it() -> None:
    # 兩篇存著一模一樣的文字：兩篇都要報；開頭與長度一樣、內容不同的第三篇不報。
    similar = SECRET[:-2] + "6."
    third = uuid.UUID(int=3)
    withheld = _index(
        WithheldText(PAPER, "t", SECRET),
        WithheldText(OTHER, "t", SECRET.upper()),
        WithheldText(third, "t", similar),
    )

    assert _papers_in(withheld, SECRET) == {PAPER, OTHER}
    assert _papers_in(withheld, similar) == {third}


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

    # 太短 1 篇、等於標題或被標題包含 2 篇：這三篇一筆都沒比。剛好 40 個字的、比標題長的、和別篇
    # 標題一樣的都照比。
    assert (withheld.coverage.papers, withheld.coverage.papers_not_compared) == (6, 3)
    assert _papers_in(withheld, exactly) == {uuid.UUID(int=2)}
    assert _papers_in(withheld, f"{title}. And then some more text.") == {
        uuid.UUID(int=5),
        uuid.UUID(int=6),
    }


def test_a_paper_with_one_compared_abstract_counts_as_compared() -> None:
    # 一篇有兩筆摘要、一筆太短：另一筆有比，不算「一筆都沒比到」。順序反過來也一樣。
    long, short = WithheldText(PAPER, "t", SECRET), WithheldText(PAPER, "t", "No abstract.")

    for items in ((long, short), (short, long)):
        coverage = _index(*items).coverage
        assert (coverage.papers, coverage.papers_not_compared) == (1, 0)


def test_ai_texts_are_compared_but_not_counted_as_abstracts() -> None:
    withheld = WithheldTextIndex()
    withheld.add_ai_texts(
        [WithheldText(PAPER, "t", SECRET), WithheldText(OTHER, "t", "短的一欄"), _long_title_text()]
    )

    assert withheld.found_in(SECRET) == {(PAPER, WithheldKind.AI_TEXT)}
    assert _papers_in(withheld, "短的一欄") == set()
    assert _papers_in(withheld, _long_title_text().text) == set()
    assert withheld.abstract_paper_ids == frozenset()
    # 讀到 3 段、比了 1 段；篇數只算摘要。
    coverage = withheld.coverage
    assert (coverage.papers, coverage.papers_not_compared) == (0, 0)
    assert (coverage.ai_texts, coverage.ai_texts_compared) == (3, 1)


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
    assert withheld.coverage.papers_not_compared == 0

    # 前後用空白隔開：緊貼著的組合字元會和頭尾的字合成另一個字，那是不同的文字。
    assert _papers_in(withheld, {"x": f"{before} {text} {after}"}) == {PAPER}


# --- check_withheld_text --------------------------------------------------------------------


_LEAKED = "出現排除清單裡的出版社或期刊的論文"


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
    files = _files()

    assert check_withheld_text(files, withheld, excluded_paper_ids=[first, second]) == []
    for path, content in files.items():
        reason = f"{path}：{_LEAKED} {first} 的不公開文字（摘要）"
        # 原本的內容多一個鍵；整個檔不是合法的 JSON。
        for broken in (_file({**json.loads(content), "planted": SECRET}), SECRET.encode("utf-8")):
            problems = check_withheld_text(
                {**files, path: broken}, withheld, excluded_paper_ids=[first, second]
            )
            if path == INDEX:  # 索引的形狀不對，會多報一條
                assert reason in problems
            else:
                assert problems == [reason]


def test_text_that_is_escaped_in_the_file_is_found() -> None:
    # 中文在檔案裡寫成跳脫過的樣子：比的是 JSON 解開之後的字，不是檔案裡的原樣。
    first, second = _with_abstract()[:2]
    secret = "這是一段自己編的摘要，說的是不存在的研究。" * 3
    withheld = _index(WithheldText(first, "t", secret), WithheldText(second, "t", "short"))
    files = _files()
    planted = _file({**json.loads(files[SHARD]), "planted": secret}, ascii_only=True)

    assert secret.encode("utf-8") not in planted
    assert check_withheld_text(
        {**files, SHARD: planted}, withheld, excluded_paper_ids=[first, second]
    ) == [f"{SHARD}：{_LEAKED} {first} 的不公開文字（摘要）"]


def test_the_reason_says_which_kind_and_in_which_paper() -> None:
    # 分片檔一個有 200 篇：原因要說在哪一篇裡找到，也要分得出是摘要還是 AI 產出的文字。
    first, second = _with_abstract()[:2]
    withheld = _index(WithheldText(first, "t", SECRET), WithheldText(second, "t", "short"))
    ai_text = "A made up definition of an imaginary construct that is long enough."
    withheld.add_ai_texts([WithheldText(second, "t", ai_text)])
    shard = json.loads(_files()[SHARD])
    papers = shard["papers"]
    hosts = [paper["biblio"]["biblio"]["id"] for paper in papers]
    papers[3]["made_up"] = SECRET
    papers[5]["made_up"] = [f"before {SECRET} after"]
    papers[7]["made_up"] = ai_text

    def check() -> list[str]:
        files = {**_files(), SHARD: _file(shard)}
        return check_withheld_text(files, withheld, excluded_paper_ids=[first, second])

    abstract_reason = (
        f"{SHARD}：{_LEAKED} {first} 的不公開文字（摘要，在論文 {hosts[3]} 等 2 篇裡找到）"
    )
    ai_reason = (
        f"{SHARD}：{_LEAKED} {second} 的不公開文字（AI 產出的文字，在論文 {hosts[7]} 裡找到）"
    )
    assert sorted(check()) == sorted([abstract_reason, ai_reason])
    # 識別碼看不懂時只寫第幾列，不回顯檔裡的值。
    papers[7]["biblio"]["biblio"]["id"] = "not-an-id"
    assert "在第 7 列（ID 看不懂）的論文 裡找到" in "".join(check())
    assert "not-an-id" not in "".join(check())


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
