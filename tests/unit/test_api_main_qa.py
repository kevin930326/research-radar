"""api 的 main() 怎麼組問答（Story 5.2、ADR-0072；比照 `test_api_main_translation.py`，不起
uvicorn、不連資料庫、不建真的 provider）：

- 沒有 Anthropic 金鑰：照常往下啟動、寫一筆只有變數名稱的警告，不建問答的 provider；問答端點回
  `qa_not_configured`。
- 有 Anthropic 金鑰、沒有 Cloudflare 金鑰：不建 provider；問答端點回 `search_embedding_unavailable`
  （問答要先檢索）。
- 兩個都有：建一個問答的 provider，組好 `QaSetup`（主題 key 來自分類表、檢索設定不帶翻譯、
  同時串流的上限照設定，而且真的交給問答路由的組裝）；收工時關掉它。
金鑰都是假的字串。
"""

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any, ClassVar

import pytest

import radar.entrypoints.api.main as api_main
from radar.config import load_taxonomy
from radar.domain.errors import ErrorCode
from radar.domain.taxonomy import TaxonomyField
from radar.services import query_translation

ROOT = Path(__file__).resolve().parents[2]
REAL_SERVE = api_main._serve
FAKE_KEY = "sk-ant-FAKE-api-main-qa-key"
FAKE_ACCOUNT = "0123456789abcdef0123456789abcdef"
FAKE_TOKEN = "test-token"


class ClosableProvider:
    """假的問答 provider：記下有沒有被關。"""

    instances: ClassVar[list[ClosableProvider]] = []

    def __init__(self) -> None:
        self.closed = False
        ClosableProvider.instances.append(self)

    def close(self) -> None:
        self.closed = True


class Served:
    """換掉 `_serve`：記下 main() 交給它的問答設定（與那時 provider 有沒有被關），回 0。"""

    def __init__(self) -> None:
        self.qa: Any = None
        self.closed_while_serving: list[bool] = []

    def __call__(self, *args: Any) -> int:
        self.qa = args[-1]
        self.closed_while_serving = [provider.closed for provider in ClosableProvider.instances]
        return 0


@pytest.fixture(autouse=True)
def restore_pool_state(monkeypatch: pytest.MonkeyPatch) -> None:
    """`main()` 收工時把翻譯的執行緒池標成收工；測試結束後還原，不影響別的測試。"""
    monkeypatch.setattr(query_translation, "_closed", False)


def _start(
    monkeypatch: pytest.MonkeyPatch, *, anthropic: bool, cloudflare: bool, max_streams: str = ""
) -> Served:
    served = Served()
    monkeypatch.setattr(ClosableProvider, "instances", [])
    monkeypatch.setattr(api_main, "_serve", served)
    monkeypatch.setattr(api_main, "build_llm_provider", lambda _settings: ClosableProvider())
    monkeypatch.setattr(api_main, "build_embedding_provider", lambda *_args: object())
    monkeypatch.setenv("DATABASE_URL", "postgresql://radar_app@db:5432/radar")
    for name, value, present in (
        ("RADAR_ANTHROPIC_API_KEY", FAKE_KEY, anthropic),
        ("RADAR_CLOUDFLARE_ACCOUNT_ID", FAKE_ACCOUNT, cloudflare),
        ("RADAR_CLOUDFLARE_API_TOKEN", FAKE_TOKEN, cloudflare),
    ):
        if present:
            monkeypatch.setenv(name, value)
        else:
            monkeypatch.delenv(name, raising=False)
    if max_streams:
        monkeypatch.setenv("RADAR_QA_MAX_CONCURRENT_STREAMS", max_streams)
    else:
        monkeypatch.delenv("RADAR_QA_MAX_CONCURRENT_STREAMS", raising=False)
    return served


def _logs(output: str) -> list[dict[str, Any]]:
    return [json.loads(line) for line in output.splitlines() if line.startswith("{")]


def test_without_an_anthropic_key_qa_is_not_configured(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    served = _start(monkeypatch, anthropic=False, cloudflare=True)

    assert api_main.main() == 0

    assert (served.qa.setup, served.qa.unavailable) == (None, ErrorCode.QA_NOT_CONFIGURED)
    assert ClosableProvider.instances == []
    warned = [
        (entry["level"], entry["missing"])
        for entry in _logs(capsys.readouterr().out)
        if entry["event"] == "沒有 Anthropic 金鑰，問答會回 qa_not_configured"
    ]
    assert warned == [("warning", ["RADAR_ANTHROPIC_API_KEY"])]


def test_without_cloudflare_keys_qa_says_the_embedding_is_unavailable(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    served = _start(monkeypatch, anthropic=True, cloudflare=False)

    assert api_main.main() == 0

    assert (served.qa.setup, served.qa.unavailable) == (
        None,
        ErrorCode.SEARCH_EMBEDDING_UNAVAILABLE,
    )
    assert ClosableProvider.instances == []
    assert FAKE_KEY not in capsys.readouterr().out


def test_with_both_keys_qa_is_assembled_and_its_provider_closed_at_the_end(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    served = _start(monkeypatch, anthropic=True, cloudflare=True)

    assert api_main.main() == 0

    setup = served.qa.setup
    assert setup is not None
    (provider,) = ClosableProvider.instances
    assert setup.provider is provider
    assert served.closed_while_serving == [False]  # 服務期間開著
    assert provider.closed  # 收工時關掉
    assert setup.retrieval.translation is None  # 問答的檢索不帶翻譯
    assert served.qa.max_streams == 4  # 沒設定時的預設上限
    taxonomy = load_taxonomy({"RADAR_CONFIG_DIR": str(ROOT / "config")})
    assert setup.topic_keys == frozenset(item.key for item in taxonomy.items(TaxonomyField.TOPIC))
    output = capsys.readouterr().out
    for secret in (FAKE_KEY, FAKE_ACCOUNT, FAKE_TOKEN):
        assert secret not in output


@pytest.mark.parametrize(("value", "expected"), [("", 4), ("2", 2), ("16", 16)])
def test_concurrent_stream_limit_comes_from_the_settings(
    monkeypatch: pytest.MonkeyPatch, value: str, expected: int
) -> None:
    # 審查 A14：真的跑 main()，看交給路由組裝的上限是設定值（不是寫死的）。
    served = _start(monkeypatch, anthropic=True, cloudflare=True, max_streams=value)

    assert api_main.main() == 0

    assert served.qa.setup is not None
    assert served.qa.max_streams == expected


class _StopAssemblyError(Exception):
    """組到問答路由就停（不起 uvicorn）。"""


def test_the_limit_reaches_the_endpoint(monkeypatch: pytest.MonkeyPatch) -> None:
    # 審查 A14：`_serve` 把 main() 交的上限接進問答路由（`build_qa_routes(..., max_streams=...)`）。
    built: list[int] = []

    def spy(*_args: Any, max_streams: int, **_kwargs: Any) -> Any:
        built.append(max_streams)
        raise _StopAssemblyError

    _start(monkeypatch, anthropic=True, cloudflare=True, max_streams="3")
    monkeypatch.setattr(api_main, "_serve", REAL_SERVE)
    monkeypatch.setattr(
        api_main,
        "build_readiness_probes",
        lambda *_args, **_kwargs: SimpleNamespace(
            database=object(), ping=lambda: True, schema_state=lambda: None
        ),
    )
    monkeypatch.setattr(api_main, "build_qa_routes", spy)

    with pytest.raises(_StopAssemblyError):
        api_main.main()

    assert built == [3]
