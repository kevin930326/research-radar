"""本機 API 用戶端的基底網址、設定與例外（Story 15.1、ADR-0084）。不連網路。

- 基底網址只收 `http://127.0.0.1:<埠>`、`http://localhost:<埠>`；其他寫法（別的主機、IP 的各種寫法、
  IPv6、帳號密碼、路徑、沒有埠、全形字、空白與控制字元）一律拒絕，訊息不帶收到的值。
- `localhost` 要全部解析到回送位址、而且有 `127.0.0.1`；連線一律用 `127.0.0.1`。
- `config/local_api.yaml` 的數字與驗證。
"""

import shutil
import uuid
from pathlib import Path
from typing import Any

import httpx2
import pytest
from pydantic import ValidationError

from radar.adapters.local_api import LocalApiClient
from radar.config import ConfigError, load_local_api_config
from radar.domain.local_api import (
    LocalApiConfig,
    LocalApiError,
    LocalApiProblem,
    LocalCitation,
    LocalMember,
    LocalQaReply,
    parse_local_base_url,
)
from radar.domain.qa import QaRoute
from tests.database import ROOT
from tests.local_api_support import (
    MEMBER,
    PAPERS,
    local_api_config,
    paper_list,
    signed_in_server,
)

# --- 基底網址 -----------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("value", "origin"),
    [
        ("http://127.0.0.1:43210", "http://127.0.0.1:43210"),
        ("http://127.0.0.1:43210/", "http://127.0.0.1:43210"),
        ("http://localhost:43210", "http://localhost:43210"),
        ("HTTP://LocalHost:43210/", "http://localhost:43210"),
        ("http://127.0.0.1:1", "http://127.0.0.1:1"),
        ("http://127.0.0.1:65535", "http://127.0.0.1:65535"),
    ],
)
def test_the_two_local_forms_are_accepted(value: str, origin: str) -> None:
    assert parse_local_base_url(value).origin == origin


@pytest.mark.parametrize(
    "value",
    [
        "",
        "127.0.0.1:43210",
        "//127.0.0.1:43210",
        "https://127.0.0.1:43210",
        "ftp://127.0.0.1:43210",
        # 別的主機，包含看起來像本機的。
        "http://example.test:43210",
        "http://localhost.example.test:43210",
        "http://127.0.0.1.example.test:43210",
        "http://localhost.:43210",
        "http://0.0.0.0:43210",
        "http://127.0.0.2:43210",
        # 同一個位址的別種寫法。
        "http://127.1:43210",
        "http://0x7f000001:43210",
        "http://2130706433:43210",
        "http://0177.0.0.1:43210",
        "http://127.000.000.001:43210",
        "http://[::1]:43210",
        "http://[::ffff:127.0.0.1]:43210",
        "http://::1:43210",
        # 帳號密碼、路徑、查詢字串、片段。
        "http://user:word@127.0.0.1:43210",
        "http://127.0.0.1:43210@example.test:80",
        "http://127.0.0.1:43210/api",
        "http://127.0.0.1:43210//",
        "http://127.0.0.1:43210/..",
        "http://127.0.0.1:43210?x=1",
        "http://127.0.0.1:43210#x",
        "http://127.0.0.1\\@example.test:43210",
        # 埠：沒有、空的、0、超過、正負號、補零、別種數字。
        "http://127.0.0.1",
        "http://localhost/",
        "http://127.0.0.1:",
        "http://127.0.0.1:0",
        "http://127.0.0.1:65536",
        "http://127.0.0.1:99999",
        "http://127.0.0.1:432100",
        "http://127.0.0.1:+4321",
        "http://127.0.0.1:-1",
        "http://127.0.0.1:04321",
        "http://127.0.0.1:４３２１",
        # 全形字、轉小寫會變成英文字母的字、空白與控制字元。
        "http://ｌocalhost:43210",
        "http://１27.0.0.1:43210",
        "http://127。0。0。1:43210",
        "http://loca\u017fhost:43210",
        " http://127.0.0.1:43210",
        "http://127.0.0.1:43210 ",
        "http://127.0.0.1:43210\n",
        "http://127.0.0.1:43210/\n",
        "http://127.0.0.1:43210\r\nX: 1",
        "http://local\thost:43210",
        "http://127.0.0.1\x00:43210",
    ],
)
def test_everything_else_is_refused_without_repeating_it(value: str) -> None:
    with pytest.raises(LocalApiError) as caught:
        parse_local_base_url(value)

    assert caught.value.problem is LocalApiProblem.BASE_URL_INVALID
    assert str(caught.value) == "base_url_invalid"


@pytest.mark.parametrize(
    ("addresses", "accepted"),
    [
        (["127.0.0.1"], True),
        (["::1", "127.0.0.1"], True),
        # 實際連的是 127.0.0.1：沒解析到它就不收。
        (["::1"], False),
        (["127.0.0.2"], False),
        (["127.0.0.1", "192.0.2.10"], False),
        (["192.0.2.10"], False),
        (["0.0.0.0"], False),
        (["not-an-address"], False),
        ([], False),
    ],
)
def test_localhost_must_resolve_to_loopback_only(addresses: list[str], accepted: bool) -> None:
    asked: list[str] = []

    def resolve(host: str) -> list[str]:
        asked.append(host)
        return addresses

    def build() -> LocalApiClient:
        return LocalApiClient("http://localhost:43210", local_api_config(), resolve=resolve)

    if accepted:
        build().close()
    else:
        with pytest.raises(LocalApiError) as caught:
            build()
        assert caught.value.problem is LocalApiProblem.BASE_URL_INVALID
    assert asked == ["localhost"]


def test_localhost_that_cannot_be_resolved_is_refused() -> None:
    def resolve(host: str) -> list[str]:
        raise OSError("解析不了")

    with pytest.raises(LocalApiError) as caught:
        LocalApiClient("http://localhost:43210", local_api_config(), resolve=resolve)

    assert caught.value.problem is LocalApiProblem.BASE_URL_INVALID
    assert caught.value.__context__ is None


def test_localhost_connects_to_the_checked_address_and_keeps_its_name_in_the_host() -> None:
    # 解析只問一次；之後就算 localhost 改指到別處，連的還是 127.0.0.1。
    server = signed_in_server().on("GET", PAPERS, paper_list())
    answers = [["127.0.0.1"]]
    client = LocalApiClient(
        "http://localhost:43210",
        local_api_config(),
        transport=httpx2.MockTransport(server),
        resolve=lambda _host: answers.pop(),
    )

    with client:
        client.search_papers("trust")

    assert len(server.requests) == 3
    for request in server.requests:
        assert (request.url.host, request.url.port) == ("127.0.0.1", 43210)
        assert request.headers.get_list("Host") == ["localhost:43210"]
    # 伺服器比對的來源也是原本寫的主機。
    assert server.requests[1].headers.get_list("Origin") == ["http://localhost:43210"]
    assert answers == []


# --- 設定 ---------------------------------------------------------------------------------------


def test_committed_config_uses_the_web_numbers_for_the_stream() -> None:
    config = local_api_config()

    assert config.qa_idle_timeout_seconds == 60
    assert config.qa_max_response_bytes == 2_000_000
    web = (ROOT / "web/src/datasource/api/qa.ts").read_text(encoding="utf-8")
    assert "const STREAM_IDLE_MS = 60_000;" in web
    assert "const STREAM_MAX_BYTES = 2_000_000;" in web


@pytest.mark.parametrize(
    ("old", "new"),
    [
        ("connect_timeout_seconds: 5", "connect_timeout_seconds: 0"),
        ("  attempts: 3", "  attempts: 0"),
        ("  wait_max_seconds: 2", "  wait_max_seconds: 0.1"),
        ("qa_max_response_bytes: 2000000", "qa_max_response_bytes: 0"),
        ("qa_idle_timeout_seconds: 60", "base_url: http://127.0.0.1:43210"),
    ],
)
def test_bad_config_is_refused_with_the_file_name(tmp_path: Path, old: str, new: str) -> None:
    text = (ROOT / "config" / "local_api.yaml").read_text(encoding="utf-8")
    assert old in text
    (tmp_path / "local_api.yaml").write_text(text.replace(old, new), encoding="utf-8")

    with pytest.raises(ConfigError) as caught:
        load_local_api_config({"RADAR_CONFIG_DIR": str(tmp_path)})

    assert all(problem.startswith("local_api.yaml：") for problem in caught.value.problems)


def test_missing_config_file_is_refused(tmp_path: Path) -> None:
    shutil.copytree(ROOT / "config", tmp_path / "config")
    (tmp_path / "config" / "local_api.yaml").unlink()

    with pytest.raises(ConfigError, match=r"local_api\.yaml"):
        load_local_api_config({"RADAR_CONFIG_DIR": str(tmp_path / "config")})


def test_config_has_no_place_for_an_address() -> None:
    values: dict[str, Any] = local_api_config().model_dump()

    with pytest.raises(ValidationError):
        LocalApiConfig.model_validate(values | {"base_url": "http://127.0.0.1:43210"})


# --- 例外與結果的 repr --------------------------------------------------------------------------


def test_errors_only_carry_a_code_and_a_status() -> None:
    error = LocalApiError(LocalApiProblem.SERVER_ERROR, status=500, maybe_recorded=True)

    assert str(error) == "server_error（HTTP 500）"
    assert (error.problem, error.status, error.maybe_recorded) == ("server_error", 500, True)


def test_paper_not_found_never_tells_which_kind_it_was() -> None:
    assert LocalApiError(LocalApiProblem.PAPER_NOT_FOUND, status=404).status is None
    assert str(LocalApiError(LocalApiProblem.PAPER_NOT_FOUND, status=404)) == "paper_not_found"


def test_results_do_not_show_their_content_in_repr() -> None:
    member = LocalMember(MEMBER, "canary-name")
    reply = LocalQaReply(
        route=QaRoute.ANSWER,
        answer="canary-answer",
        citations=(LocalCitation(1, uuid.UUID(int=5)),),
        dropped_citations=0,
        topic_key=None,
        remaining_questions=3,
    )

    shown = repr([member, reply])

    assert "canary" not in shown
    assert str(MEMBER) not in shown
