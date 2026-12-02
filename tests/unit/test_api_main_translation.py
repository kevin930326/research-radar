"""api 的 main() 怎麼組中文查詢的翻譯（epic-4g、ADR-0068；不起 uvicorn、不連資料庫、不建真的
provider）：

- 翻譯關著（正式設定）：不建翻譯專用的 provider（不載入 Anthropic SDK）。
- 打開但沒有 Anthropic 金鑰：照常往下啟動、寫一筆只有變數名稱的警告，不建 provider。
- 打開而且有金鑰：用設定的翻譯總時限建 provider。
- 收工（這裡是啟動失敗那一條路；正常關機走同一個 `finally`）：關翻譯的執行緒池、關 provider
  （Codex 審查 M4）。
"""

import json
from decimal import Decimal
from pathlib import Path
from typing import Any, ClassVar

import pytest

import radar.entrypoints.api.main as api_main
from radar.config import load_retrieval_config
from radar.domain.retrieval import RetrievalConfig
from radar.entrypoints.bootstrap import MigrationsNotFoundError
from radar.services import query_translation

ROOT = Path(__file__).resolve().parents[2]
FAKE_KEY = "sk-ant-FAKE-api-main-key"


class ClosableProvider:
    """假的翻譯 provider：記下有沒有被關。"""

    instances: ClassVar[list[ClosableProvider]] = []

    def __init__(self) -> None:
        self.closed = False
        ClosableProvider.instances.append(self)

    def close(self) -> None:
        self.closed = True


@pytest.fixture(autouse=True)
def restore_pool_state(monkeypatch: pytest.MonkeyPatch) -> None:
    """`main()` 收工時把翻譯的執行緒池標成收工（Codex 複查 N1）；測試結束後還原，不影響別的測試。"""
    monkeypatch.setattr(query_translation, "_closed", False)


def _start(monkeypatch: pytest.MonkeyPatch, *, translate: bool) -> list[Decimal]:
    """把 main() 跑到就緒檢查那一步（換成丟錯，回 1）；回翻譯 provider 被建了幾次、各帶的時限。"""
    real = load_retrieval_config({"RADAR_CONFIG_DIR": str(ROOT / "config")})
    config = RetrievalConfig.model_validate(
        real.model_dump() | {"query_translate": translate, "query_translate_timeout_seconds": "2.5"}
    )
    built: list[Decimal] = []

    def fake_provider(_settings: Any, timeout_seconds: Decimal) -> object:
        built.append(timeout_seconds)
        return ClosableProvider()

    def stop(_settings: Any, *, pool_size: int, migrations_dir: Path | None = None) -> Any:
        raise MigrationsNotFoundError("測試：不起 uvicorn")

    monkeypatch.setattr(api_main, "load_retrieval_config", lambda: config)
    monkeypatch.setattr(api_main, "build_query_translation_provider", fake_provider)
    monkeypatch.setattr(api_main, "build_readiness_probes", stop)
    monkeypatch.setenv("DATABASE_URL", "postgresql://radar_app@db:5432/radar")
    return built


def test_translation_off_builds_no_provider(monkeypatch: pytest.MonkeyPatch) -> None:
    built = _start(monkeypatch, translate=False)
    monkeypatch.setenv("RADAR_ANTHROPIC_API_KEY", FAKE_KEY)

    assert api_main.main() == 1
    assert built == []


def _logs(output: str) -> list[dict[str, Any]]:
    """main() 設好的日誌是一行一筆 JSON（印在標準輸出）。"""
    return [json.loads(line) for line in output.splitlines() if line.startswith("{")]


def test_translation_on_without_a_key_warns_and_keeps_starting(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    built = _start(monkeypatch, translate=True)
    monkeypatch.delenv("RADAR_ANTHROPIC_API_KEY", raising=False)

    assert api_main.main() == 1

    assert built == []
    logs = _logs(capsys.readouterr().out)
    warned = [
        (entry["level"], entry["missing"])
        for entry in logs
        if entry["event"] == "沒有 Anthropic 金鑰，中文查詢不翻譯、照原文搜尋"
    ]
    assert warned == [("warning", ["RADAR_ANTHROPIC_API_KEY"])]
    # 走到就緒檢查那一步（不是在設定錯誤就停下）。
    assert any("找不到遷移檔" in entry["event"] for entry in logs)


def test_translation_on_with_a_key_builds_the_provider_with_the_limit(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    built = _start(monkeypatch, translate=True)
    monkeypatch.setenv("RADAR_ANTHROPIC_API_KEY", FAKE_KEY)

    assert api_main.main() == 1

    assert built == [Decimal("2.5")]
    output = capsys.readouterr().out
    assert FAKE_KEY not in output
    assert "沒有 Anthropic 金鑰" not in output
    # 收工之後不再收新的翻譯（Codex 複查 N1）。
    assert query_translation._closed is True


def test_stopping_shuts_the_translation_pool_then_closes_the_provider(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    built = _start(monkeypatch, translate=True)
    monkeypatch.setenv("RADAR_ANTHROPIC_API_KEY", FAKE_KEY)
    monkeypatch.setattr(ClosableProvider, "instances", [])
    order: list[str] = []

    def shutdown() -> None:
        order.append("pool")
        assert not any(provider.closed for provider in ClosableProvider.instances)

    monkeypatch.setattr(api_main, "shutdown_translation_pool", shutdown)

    assert api_main.main() == 1

    assert built == [Decimal("2.5")]
    assert order == ["pool"]
    assert [provider.closed for provider in ClosableProvider.instances] == [True]


def test_stopping_with_translation_off_only_shuts_the_unused_pool(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    built = _start(monkeypatch, translate=False)
    order: list[str] = []
    monkeypatch.setattr(api_main, "shutdown_translation_pool", lambda: order.append("pool"))

    assert api_main.main() == 1

    assert built == []
    assert order == ["pool"]
