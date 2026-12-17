"""Crossref 只用單篇端點、只拿書目（Story 6.4a、ADR-0082）。

AST 掃 `radar/adapters/crossref/__init__.py` 與 `radar/domain/parsers/crossref.py`：
1. adapter 對 HTTP client 送出的請求只有 `stream("GET", …)`，網址由 `work_path`（`/works/` 接整段
   編碼的 DOI）組出來；`config/crossref.yaml` 的 `base_url` 是 `https://api.crossref.org`。
2. 兩個檔的識別字與字串常數（docstring 除外）不出現 `abstract`、`link`、`mailto`、`@`：摘要、
   全文與其他連結不讀，也不帶聯絡方式。全文下載相關的禁用字另外由
   `test_no_paywalled_download.py` 掃整個 `radar/`。

掃描函式另外用 tmp 裡的假檔證明抓得到。
"""

import ast
from pathlib import Path

import yaml

from tests.arch.test_no_paywalled_download import openalex_requests

ROOT = Path(__file__).resolve().parents[2]
ADAPTER = ROOT / "radar" / "adapters" / "crossref" / "__init__.py"
PARSER = ROOT / "radar" / "domain" / "parsers" / "crossref.py"
FORBIDDEN = ("abstract", "link", "mailto", "@")


def test_crossref_only_streams_get() -> None:
    requests = openalex_requests(ADAPTER)

    assert requests == [("stream", "GET")]


def test_crossref_url_is_built_from_the_encoded_work_path() -> None:
    tree = ast.parse(ADAPTER.read_text(encoding="utf-8"))
    calls = [
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id == "quote"
    ]
    [quote_call] = calls
    assert [keyword.arg for keyword in quote_call.keywords] == ["safe"]
    safe = quote_call.keywords[0].value
    assert isinstance(safe, ast.Constant)
    assert safe.value == ""
    texts = [
        node.value
        for node in ast.walk(tree)
        if isinstance(node, ast.Constant) and isinstance(node.value, str)
    ]
    assert "/works/" in texts


def test_crossref_config_points_at_the_official_api() -> None:
    config = yaml.safe_load((ROOT / "config" / "crossref.yaml").read_text(encoding="utf-8"))

    assert config["base_url"] == "https://api.crossref.org"


def _docstrings(tree: ast.Module) -> set[int]:
    ids: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            body = node.body
            if (
                body
                and isinstance(body[0], ast.Expr)
                and isinstance(body[0].value, ast.Constant)
                and isinstance(body[0].value.value, str)
            ):
                ids.add(id(body[0].value))
    return ids


def forbidden_mentions(path: Path) -> list[str]:
    """識別字與字串常數（docstring 除外）裡的禁用字（「行號 字」）。"""
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    docstrings = _docstrings(tree)
    found: list[str] = []
    for node in ast.walk(tree):
        texts: list[str] = []
        if isinstance(node, ast.Name):
            texts.append(node.id)
        elif isinstance(node, ast.Attribute):
            texts.append(node.attr)
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            texts.append(node.name)
        elif isinstance(node, ast.arg):
            texts.append(node.arg)
        elif (
            isinstance(node, ast.Constant)
            and isinstance(node.value, str)
            and id(node) not in docstrings
        ):
            texts.append(node.value)
        for text in texts:
            lowered = text.lower()
            found.extend(
                f"{getattr(node, 'lineno', 0)} {word}" for word in FORBIDDEN if word in lowered
            )
    return found


def test_crossref_code_never_mentions_abstracts_links_or_contacts() -> None:
    offenders = {
        path.relative_to(ROOT).as_posix(): hits
        for path in (ADAPTER, PARSER)
        if (hits := forbidden_mentions(path))
    }

    assert offenders == {}


def test_forbidden_mention_scanner_catches_each_form(tmp_path: Path) -> None:
    sample = tmp_path / "sample.py"
    sample.write_text(
        '"""說明可以提 abstract 與 link。"""\n'
        "x = message.get('abstract')\n"
        "def read_links(): pass\n"
        "y = {'mailto': 'a'}\n"
        "z = 'a@b'\n"
        "message.abstract\n",
        encoding="utf-8",
    )

    assert sorted(forbidden_mentions(sample)) == sorted(
        ["2 abstract", "3 link", "4 mailto", "5 @", "6 abstract"]
    )
