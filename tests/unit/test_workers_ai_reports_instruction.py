"""Workers AI adapter 報出的指示文字＝實際送出的指示文字（epic-4c PR A、Codex 複查、ADR-0066）。

查詢向量送出前，服務核對 provider 的 `query_instruction` 和設定一樣；這個核對只在「報出來的值就是
真的送出去的值」時才有意義。這裡從正式的建立入口（`entrypoints/bootstrap.build_embedding_provider`）
與 adapter 本身兩邊驗：

- 建立入口照設定的 `query_instruction` 建 adapter，adapter 報出同一個值（有指示、沒有指示各一次）。
- adapter 報出的值和請求本體裡的 `instruction` 一樣；報 None 時請求不帶 `instruction`。

`httpx2.MockTransport`，一個真的請求都不送。帳號與金鑰是假的。
"""

import json
from pathlib import Path

import httpx2
import pytest
from pydantic import SecretStr

from radar.adapters.workers_ai import WorkersAiEmbeddingProvider
from radar.config import load_embedding_config, load_settings
from radar.domain.policy import CloudPolicy, ContentSource, clear_for_cloud
from radar.entrypoints.bootstrap import build_embedding_provider
from tests.unit.test_workers_ai_adapter import _envelope, _vectors

ROOT = Path(__file__).resolve().parents[2]
REAL_ENV = {"RADAR_CONFIG_DIR": str(ROOT / "config")}
FAKE_ACCOUNT = "0123456789abcdef0123456789abcdef"
FAKE_TOKEN = "fake-token-for-tests"
INSTRUCTION = "Given a research question, retrieve relevant paper abstracts (test-only)"


@pytest.mark.parametrize("instruction", [INSTRUCTION, None])
def test_the_bootstrap_builds_a_provider_that_reports_the_configured_instruction(
    instruction: str | None,
) -> None:
    settings = load_settings(
        {
            "DATABASE_URL": "postgresql://radar@db:5432/radar",
            "RADAR_CLOUDFLARE_ACCOUNT_ID": FAKE_ACCOUNT,
            "RADAR_CLOUDFLARE_API_TOKEN": FAKE_TOKEN,
        }
    )
    config = load_embedding_config(REAL_ENV).model_copy(update={"query_instruction": instruction})

    with build_embedding_provider(settings, config) as provider:
        assert provider.query_instruction == instruction


@pytest.mark.parametrize("instruction", [INSTRUCTION, None])
def test_the_reported_instruction_is_the_one_sent(instruction: str | None) -> None:
    bodies: list[dict[str, object]] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        bodies.append(json.loads(request.content))
        return httpx2.Response(200, json=_envelope(_vectors(1)))

    config = load_embedding_config(REAL_ENV)
    with WorkersAiEmbeddingProvider(
        SecretStr(FAKE_ACCOUNT),
        SecretStr(FAKE_TOKEN),
        config.api,
        model_id=config.model_id,
        dimensions=len(_vectors(1)[0]),
        query_instruction=instruction,
        transport=httpx2.MockTransport(handler),
    ) as provider:
        text = clear_for_cloud("how teams adopt IS", ContentSource.USER_QUERY, None, CloudPolicy())
        provider.embed_query(text)
        reported = provider.query_instruction

    assert len(bodies) == 1
    assert bodies[0].get("instruction") == reported
    assert ("instruction" in bodies[0]) is (reported is not None)
