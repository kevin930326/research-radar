"""上傳的架構規則（Story 6.1、ADR-0013、ADR-0075、AD-4、AD-24）：

1. `tmp/`、`pdf/` 的物件鍵只由 `radar/domain/storage_keys.py` 產生：`radar/` 其他地方的字串常值與
   f-string 不准以 `tmp/`、`pdf/` 開頭，也不准含 `/tmp/`、`/pdf/`。
2. 物件儲存的 `delete` 只有 `radar/services/uploads.py`（`release_stored_pdf`）呼叫：刪除保存的 PDF
   的唯一入口，而且呼叫不在任何 `with` 區塊裡（查詢的交易結束之後才刪）。FastAPI 的
   `router.delete(...)` 路由裝飾器不算。SDK 的 `delete_object`／`delete_objects` 只准在
   `radar/adapters/object_store/` 裡。
3. 改 `upload_item` 狀態的 SQL 只在 `repo/uploads.update_upload_item_status`；那個函式只有
   `radar/services/uploads.py` 呼叫。
4. 讀上傳三張表的 SQL 只在 `radar/repo/uploads.py`（它的讀取都帶 `visible_own_uploads`；
   `test_repo_rules.py` 另外檢查讀取函式把 viewer 交給可見條件）。三張表的 SQLAlchemy `Table`
   物件（`*_table`）也只准在那裡用。

SQL 的表名可以寫成 `public.pdf_file` 或加雙引號，掃描都認得；同一個函式裡分開的幾段字串會先接起來
再掃。

每條都另外拿故意寫錯的原始碼證明抓得到。
"""

import ast
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
RADAR = ROOT / "radar"
STORAGE_KEYS = "radar/domain/storage_keys.py"
UPLOAD_SERVICES = "radar/services/uploads.py"
UPLOAD_REPO = "radar/repo/uploads.py"
UPLOAD_TABLES = ("upload_batch", "upload_item", "pdf_file")
OBJECT_STORE_ADAPTER = "radar/adapters/object_store/"
# SQL 裡的表名：可以有 `public.`、可以加雙引號。
_TABLE_NAME = rf'(?:public\.)?"?({"|".join(UPLOAD_TABLES)})"?\b'
_UPDATE_ITEM = r'(?:public\.)?"?upload_item"?\b'


def _sources() -> dict[str, str]:
    return {
        path.relative_to(ROOT).as_posix(): path.read_text(encoding="utf-8")
        for path in sorted(RADAR.rglob("*.py"))
    }


def _docstring_ids(tree: ast.AST) -> set[int]:
    ids: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Module | ast.ClassDef | ast.FunctionDef | ast.AsyncFunctionDef):
            body = node.body
            if body and isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Constant):
                ids.add(id(body[0].value))
    return ids


def _string_parts(tree: ast.AST) -> list[tuple[int, str]]:
    """程式裡的字串常值（含 f-string 的固定部分），不含 docstring。"""
    docstrings = _docstring_ids(tree)
    return sorted(
        (node.lineno, node.value)
        for node in ast.walk(tree)
        if isinstance(node, ast.Constant)
        and isinstance(node.value, str)
        and id(node) not in docstrings
    )


# --- 1. 物件鍵只由 storage_keys.py 產生 ----------------------------------------------------------

_KEY_PATTERN = re.compile(r"(^|/)(tmp|pdf)/")


def object_key_strings(source: str) -> list[str]:
    tree = ast.parse(source)
    return [f"{line} {text!r}" for line, text in _string_parts(tree) if _KEY_PATTERN.search(text)]


def test_only_storage_keys_builds_upload_object_keys() -> None:
    offenders = {
        name: hits
        for name, source in _sources().items()
        if name != STORAGE_KEYS and (hits := object_key_strings(source))
    }
    assert offenders == {}


def test_object_key_scanner_catches_each_form() -> None:
    sample = (
        '"""說明可以寫 tmp/<id>.pdf。"""\n'
        "a = f'tmp/{item}'\n"
        "b = 'pdf/' + owner\n"
        "c = f'{prefix}pdf/{owner}/{item}'\n"
        "d = 'bench/tmp/x'\n"
        "e = 'temporary'\n"
    )
    assert [hit.split(" ")[0] for hit in object_key_strings(sample)] == ["2", "3", "4", "5"]


# --- 2. 物件儲存的 delete 只在 release_stored_pdf ------------------------------------------------


def delete_calls(source: str) -> list[int]:
    """`X.delete(...)` 的行號；`router.delete(...)`（FastAPI 的路由裝飾器）不算。"""
    tree = ast.parse(source)
    return [
        node.lineno
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "delete"
        and not (isinstance(node.func.value, ast.Name) and node.func.value.id == "router")
    ]


def sdk_delete_calls(source: str) -> list[int]:
    """`X.delete_object(...)`、`X.delete_objects(...)`（S3 SDK 直接刪）的行號。"""
    tree = ast.parse(source)
    return [
        node.lineno
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr in {"delete_object", "delete_objects"}
    ]


def calls_inside_with(source: str, lines: list[int]) -> list[int]:
    """`lines` 裡落在某個 `with`／`async with` 區塊裡的行號。"""
    tree = ast.parse(source)
    blocks = [
        (node.lineno, node.end_lineno or node.lineno)
        for node in ast.walk(tree)
        if isinstance(node, ast.With | ast.AsyncWith)
    ]
    return [line for line in lines if any(start <= line <= end for start, end in blocks)]


def test_only_release_stored_pdf_calls_object_store_delete() -> None:
    sources = _sources()
    callers = {name: lines for name, source in sources.items() if (lines := delete_calls(source))}
    assert set(callers) == {UPLOAD_SERVICES}
    assert len(callers[UPLOAD_SERVICES]) == 1
    tree = ast.parse(sources[UPLOAD_SERVICES])
    (function,) = [
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.FunctionDef)
        and node.lineno <= callers[UPLOAD_SERVICES][0] <= (node.end_lineno or 0)
    ]
    assert function.name == "release_stored_pdf"
    # 查詢的交易結束之後才刪：刪除不在任何 `with`（例如 `database.transaction()`）裡。
    assert calls_inside_with(sources[UPLOAD_SERVICES], callers[UPLOAD_SERVICES]) == []


def test_sdk_deletes_stay_in_the_object_store_adapter() -> None:
    offenders = {
        name: lines
        for name, source in _sources().items()
        if not name.startswith(OBJECT_STORE_ADAPTER) and (lines := sdk_delete_calls(source))
    }
    assert offenders == {}


def test_sdk_delete_and_with_scanners_catch_each_form() -> None:
    sample = (
        "client.delete_object(Bucket=b, Key=k)\n"
        "self._client.delete_objects(Bucket=b, Delete=d)\n"
        "store.delete(key)\n"
        "with database.transaction() as connection:\n"
        "    store.delete(key)\n"
    )
    assert sdk_delete_calls(sample) == [1, 2]
    assert calls_inside_with(sample, delete_calls(sample)) == [5]


def test_delete_call_scanner_catches_each_form() -> None:
    sample = (
        "store.delete(key)\n"
        "self._store.delete(key)\n"
        "@router.delete('/x')\n"
        "def f(): ...\n"
        "store.delete_object(Key=key)\n"
    )
    assert delete_calls(sample) == [1, 2]


# --- 3. 改 upload_item 的狀態只經一個函式 ---------------------------------------------------

_STATUS_UPDATE = re.compile(rf"UPDATE\s+{_UPDATE_ITEM}[^;]*\bstatus\s*=", re.IGNORECASE | re.DOTALL)


def status_update_functions(source: str) -> list[str]:
    """字串裡有「UPDATE upload_item … status =」的函式名稱（模組層級的寫 `<module>`）。"""
    tree = ast.parse(source)
    found: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
            texts = " ".join(text for _line, text in _string_parts(node))
            if _STATUS_UPDATE.search(texts):
                found.append(node.name)
    module_level = " ".join(
        text
        for line, text in _string_parts(tree)
        if not any(
            isinstance(n, ast.FunctionDef | ast.AsyncFunctionDef)
            and n.lineno <= line <= (n.end_lineno or 0)
            for n in ast.walk(tree)
        )
    )
    if _STATUS_UPDATE.search(module_level):
        found.append("<module>")
    return found


def callers_of(source: str, name: str) -> list[int]:
    tree = ast.parse(source)
    return [
        node.lineno
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and (
            (isinstance(node.func, ast.Name) and node.func.id == name)
            or (isinstance(node.func, ast.Attribute) and node.func.attr == name)
        )
    ]


def test_only_one_function_updates_upload_item_status() -> None:
    sources = _sources()
    writers = {
        name: functions
        for name, source in sources.items()
        if (functions := status_update_functions(source))
    }
    assert writers == {UPLOAD_REPO: ["update_upload_item_status"]}
    callers = {
        name for name, source in sources.items() if callers_of(source, "update_upload_item_status")
    }
    assert callers == {UPLOAD_SERVICES}


def test_status_update_scanner_catches_each_form() -> None:
    sample = (
        "def a():\n"
        "    text('UPDATE upload_item SET status = :s')\n"
        "def b():\n"
        "    text('UPDATE upload_item SET stored_at = now()')\n"
        "def c():\n"
        "    text('UPDATE upload_item' ' SET prior_status = 1, status = 2')\n"
        "def d():\n"
        "    text('UPDATE public.upload_item SET status = :s')\n"
        "def e():\n"
        "    sql = 'UPDATE \"upload_item\"'\n"
        "    sql += ' SET status = :s'\n"
        "X = 'update upload_item set status=1'\n"
    )
    assert status_update_functions(sample) == ["a", "c", "d", "e", "<module>"]


# --- 4. 讀上傳三張表的 SQL 只在 repo/uploads.py --------------------------------------------------

_TABLE_READ = re.compile(rf"\b(FROM|JOIN)\s+{_TABLE_NAME}", re.IGNORECASE)
_TABLE_OBJECTS = {f"{table}_table" for table in UPLOAD_TABLES}


def upload_table_reads(source: str) -> list[str]:
    """字串裡讀上傳三張表的地方：每一段字串，以及每個函式裡所有字串接起來（分開拼的也抓得到）。"""
    tree = ast.parse(source)
    hits = [f"{line} {text!r}" for line, text in _string_parts(tree) if _TABLE_READ.search(text)]
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
            parts = [text for _line, text in _string_parts(node)]
            single = any(_TABLE_READ.search(text) for text in parts)
            if not single and _TABLE_READ.search(" ".join(parts)):
                hits.append(f"{node.lineno} <{node.name}>")
    return hits


def upload_table_objects(source: str) -> list[str]:
    """用到三張表的 SQLAlchemy `Table` 物件（`upload_item_table` 這種名字）的地方。"""
    tree = ast.parse(source)
    found: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            found += [f"{node.lineno} {a.name}" for a in node.names if a.name in _TABLE_OBJECTS]
        elif isinstance(node, ast.Attribute) and node.attr in _TABLE_OBJECTS:
            found.append(f"{node.lineno} {node.attr}")
    return sorted(found)


def test_upload_tables_are_read_only_in_repo_uploads() -> None:
    offenders = {
        name: hits
        for name, source in _sources().items()
        if name != UPLOAD_REPO and (hits := upload_table_reads(source))
    }
    assert offenders == {}


def test_upload_table_objects_are_used_only_in_repo_uploads() -> None:
    offenders = {
        name: hits
        for name, source in _sources().items()
        if name != UPLOAD_REPO and (hits := upload_table_objects(source))
    }
    assert offenders == {}


def test_upload_table_read_scanner_catches_each_form() -> None:
    sample = (
        "a = 'SELECT * FROM pdf_file WHERE id = 1'\n"
        "b = 'x JOIN upload_batch ON y'\n"
        "c = 'FROM upload_items_view'\n"
        "d = 'from upload_item'\n"
        "e = 'SELECT 1 FROM public.pdf_file'\n"
        "f = 'SELECT 1 FROM \"upload_item\"'\n"
        "def g():\n"
        "    sql = 'SELECT 1 FROM '\n"
        "    sql += 'upload_batch'\n"
    )
    assert [hit.split(" ")[0] for hit in upload_table_reads(sample)] == [
        "1",
        "2",
        "4",
        "5",
        "6",
        "7",
    ]


def test_upload_table_object_scanner_catches_each_form() -> None:
    sample = (
        "from radar.repo.uploads import pdf_file_table, count_upload_quota\n"
        "import radar.repo.uploads as uploads\n"
        "q = uploads.upload_item_table.select()\n"
    )
    assert upload_table_objects(sample) == ["1 pdf_file_table", "3 upload_item_table"]
