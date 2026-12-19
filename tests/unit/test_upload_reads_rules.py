"""畫面要讀的端點的規則（ADR-0013「2026-12-19 補：畫面要讀的端點」；不連資料庫）：

- `config/uploads.yaml` 的兩個新數字（清單看幾天內的批次、前端多久問一次狀態）在檔案裡寫明、和
  設定類別的預設值一樣，都要是正整數；`client-config` 帶「多久問一次」，正式組裝讀的是
  `uploads.yaml` 的那一個。
- 清單的形狀：一次最多 `UPLOAD_LIST_LIMIT` 項、總數不會比項數少。
- 已用空間只讀配額的函式（`services/uploads.storage_usage` 除了 `count_upload_quota` 不查別的，回的
  是它的 `counted`；路由經它讀）。
- 上傳沒組時兩個新端點都回 503 `upload_not_configured`。
- 示範站的 OpenAPI 沒有任何「我的 PDF」「手填書目」的欄位、沒有上傳的端點。
"""

import ast
import json
import uuid
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import yaml
from fastapi.testclient import TestClient
from pydantic import ValidationError

import radar.entrypoints.api.main as api_main
from radar.config import load_uploads_config
from radar.domain.contracts import ClientConfig, build_client_config
from radar.domain.uploads import (
    DEFAULT_UPLOAD_STATUS_POLL_SECONDS,
    UPLOAD_LIST_LIMIT,
    UploadItem,
    UploadList,
    UploadListEntry,
    UploadsConfig,
    UploadStatus,
)
from radar.entrypoints.api.uploads import upload_routes_unavailable
from tests.unit.test_api_auth import ORIGIN
from tests.unit.test_api_uploads import _app, _headers

ROOT = Path(__file__).resolve().parents[2]
NOW = datetime(2026, 12, 19, 9, 0, tzinfo=UTC)


def test_the_yaml_numbers_equal_the_class_defaults() -> None:
    config = load_uploads_config({"RADAR_CONFIG_DIR": str(ROOT / "config")})
    defaults = UploadsConfig.model_fields

    assert config.list_recent_days == defaults["list_recent_days"].default == 7
    assert config.status_poll_seconds == defaults["status_poll_seconds"].default
    assert config.status_poll_seconds == DEFAULT_UPLOAD_STATUS_POLL_SECONDS == 5


def test_uploads_yaml_spells_out_both_new_numbers() -> None:
    # 讀檔案原文：設定類別有預設值，yaml 漏寫鍵時 `load_uploads_config` 照樣讀得出 7 與 5。
    raw = yaml.safe_load((ROOT / "config" / "uploads.yaml").read_text(encoding="utf-8"))
    defaults = UploadsConfig.model_fields

    assert raw["list_recent_days"] == defaults["list_recent_days"].default
    assert raw["status_poll_seconds"] == defaults["status_poll_seconds"].default


@pytest.mark.parametrize("name", ["list_recent_days", "status_poll_seconds"])
@pytest.mark.parametrize("bad", [0, -1])
def test_both_new_numbers_must_be_positive(name: str, bad: int) -> None:
    real = load_uploads_config({"RADAR_CONFIG_DIR": str(ROOT / "config")})

    with pytest.raises(ValidationError, match=name):
        UploadsConfig.model_validate(real.model_dump() | {name: bad})


def test_client_config_carries_the_poll_seconds() -> None:
    assert build_client_config().upload_status_poll_seconds == 5
    shown = build_client_config(upload_status_poll_seconds=9).model_dump(mode="json")
    assert shown["upload_status_poll_seconds"] == 9
    with pytest.raises(ValidationError):
        ClientConfig.model_validate(
            build_client_config().model_dump() | {"upload_status_poll_seconds": 0}
        )


class _Stop(BaseException):
    """裝好路由就停（不起 uvicorn）。"""


def test_the_api_assembly_reads_the_poll_seconds_from_uploads_yaml(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    real = load_uploads_config({"RADAR_CONFIG_DIR": str(ROOT / "config")})
    changed = real.model_copy(update={"status_poll_seconds": 9})
    installed: dict[str, Any] = {}

    def fake_probes(_settings: Any, *, pool_size: int, migrations_dir: Path | None = None) -> Any:
        return SimpleNamespace(database=object(), ping=lambda: True, schema_state=lambda: None)

    def capture(_app: Any, **routes: Any) -> None:
        installed.update(routes)
        raise _Stop

    monkeypatch.setattr(api_main, "load_uploads_config", lambda: changed)
    monkeypatch.setattr(api_main, "build_readiness_probes", fake_probes)
    monkeypatch.setattr(api_main, "install_api_routes", capture)
    monkeypatch.setenv("DATABASE_URL", "postgresql://radar_app@db:5432/radar")

    with pytest.raises(_Stop):
        api_main.main()

    assert installed["paper_routes"].client_config.upload_status_poll_seconds == 9


def _item(index: int) -> UploadItem:
    return UploadItem(
        id=uuid.UUID(int=index + 1),
        batch_id=uuid.UUID(int=0xBA7C),
        owner_id=uuid.UUID(int=0xA),
        status=UploadStatus.RECEIVED,
        prior_status=None,
        sha256="a" * 64,
        size_bytes=1000,
        original_filename="test.pdf",
        doi=None,
        title=None,
        page_count=None,
        stored_at=None,
        released_at=None,
        tmp_deleted_at=None,
        retention_started_at=None,
        status_changed_at=NOW,
        created_at=NOW,
    )


def test_a_list_holds_at_most_the_limit_and_the_total_is_never_smaller() -> None:
    full = tuple(
        UploadListEntry(item=_item(index), declared=True) for index in range(UPLOAD_LIST_LIMIT)
    )

    assert UPLOAD_LIST_LIMIT == 200
    assert UploadList(entries=full, total=UPLOAD_LIST_LIMIT + 5).total == 205
    assert UploadList(entries=(), total=0).entries == ()
    with pytest.raises(ValueError, match="最多 200 項"):
        UploadList(entries=(*full, UploadListEntry(item=_item(999), declared=True)), total=201)
    with pytest.raises(ValueError, match="不少於項數"):
        UploadList(entries=full[:3], total=2)


def test_the_demo_openapi_has_nothing_about_my_pdfs_or_manual_entries() -> None:
    demo = json.loads((ROOT / "demo-openapi.json").read_text(encoding="utf-8"))
    text = json.dumps(demo)

    for name in ("my_pdfs", "is_my_manual_entry", "manual_entry", "has_my_pdf", "is_manual_entry"):
        assert name not in text
    for path in demo["paths"]:
        assert "upload" not in path
        assert "storage" not in path
        assert "pdf" not in path


def _function(path: str, name: str) -> ast.FunctionDef:
    tree = ast.parse((ROOT / path).read_text(encoding="utf-8"))
    (found,) = [
        node for node in ast.walk(tree) if isinstance(node, ast.FunctionDef) and node.name == name
    ]
    return found


def _called(function: ast.FunctionDef) -> set[str]:
    return {
        node.func.id if isinstance(node.func, ast.Name) else node.func.attr
        for node in ast.walk(function)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name | ast.Attribute)
    }


def test_storage_usage_reads_only_the_quota_function() -> None:
    # 「已用空間」不准另寫算法（紅線：配額的數字全站只有一個算法）：services 的函式除了開交易、
    # `count_upload_quota`、組結果之外不呼叫別的，回的是它的 `counted`；api 的路由經這個函式讀。
    service = _function("radar/services/uploads.py", "storage_usage")
    route = _function("radar/entrypoints/api/uploads.py", "storage")

    assert _called(service) == {"transaction", "count_upload_quota", "StorageUsage"}
    assert "counted" in {
        node.attr
        for node in ast.walk(service)
        if isinstance(node, ast.Attribute) and isinstance(node.ctx, ast.Load)
    }
    assert _called(route) == {"storage_usage"}


def test_the_two_new_endpoints_answer_503_when_uploads_are_not_set_up() -> None:
    client = TestClient(_app(upload_routes_unavailable()), base_url=ORIGIN)

    for path in ("/api/v1/upload-items", "/api/v1/me/storage"):
        client.cookies.clear()
        response = client.get(path, headers=_headers())
        assert (response.status_code, response.json()["code"]) == (
            503,
            "upload_not_configured",
        ), path
