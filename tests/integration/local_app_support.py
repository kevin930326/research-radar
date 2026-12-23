"""在測試行程裡起一套真的 api，聽 `127.0.0.1` 的隨機埠（Story 15.1、ADR-0084）。

本機 API 用戶端與之後的 AI 助理接口都用它走真的 HTTP。**不連 Kevin 本機正在跑的系統**：埠由作業系統
給，`Origin` 的允許清單只放這個隨機埠，資料庫是測試用的那一個，模型是假的。
"""

import socket
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager

import uvicorn
from fastapi import FastAPI

from radar.adapters.fake.login import pick_member_identity
from radar.domain.auth_settings import AuthSettings, Environment
from radar.entrypoints.api.app import create_app
from radar.entrypoints.api.auth import build_auth_routes
from radar.entrypoints.api.main import install_api_routes
from radar.entrypoints.api.qa import build_qa_routes
from radar.repo.db import Database
from radar.services.qa import QaSetup
from tests.integration.test_embeddings import NOW
from tests.integration.test_paper_search_api import search_setup
from tests.integration.test_retrieval import QueryVectors
from tests.llm_support import library_routes, paper_list_routes, paper_routes

STOP_LIMIT = 10.0  # 關伺服器最多等幾秒；等不到就讓測試失敗，不會整輪掛住


@contextmanager
def loopback_socket() -> Iterator[tuple[socket.socket, str]]:
    """綁在 `127.0.0.1` 隨機埠、已經在聽的 socket，與它的基底網址。先聽再起伺服器：連線會排隊等，
    不用猜伺服器起來了沒有。"""
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        sock.listen()
        yield sock, f"http://127.0.0.1:{sock.getsockname()[1]}"


def closed_port_url() -> str:
    """一個剛剛綁過、已經關掉的埠：「系統沒開」。"""
    with loopback_socket() as (_sock, base_url):
        return base_url


@contextmanager
def serving(build: Callable[[str], FastAPI]) -> Iterator[str]:
    """用 `build(基底網址)` 組 app、在背景執行緒跑 uvicorn，交出基底網址；離開時正常關掉。"""
    with loopback_socket() as (sock, base_url):
        server = uvicorn.Server(
            uvicorn.Config(build(base_url), log_config=None, access_log=False, lifespan="off")
        )
        thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
        thread.start()
        try:
            yield base_url
        finally:
            server.should_exit = True
            thread.join(timeout=STOP_LIMIT)
            assert not thread.is_alive(), "測試的 api 沒有關掉"


def member_app(
    database: Database, qa: QaSetup, *, site_origin: str | None, fake_login: bool = True
) -> FastAPI:
    """正式的 `install_api_routes` 組出來的 app：假登入、搜尋（假的向量）、論文頁、問答（`qa`）。"""
    settings = AuthSettings(
        environment=Environment.DEVELOPMENT, fake_login=fake_login, site_origin=site_origin
    )
    app = create_app(readiness_check=lambda: True)
    install_api_routes(
        app,
        auth_routes=build_auth_routes(database, settings, pick_member_identity, lambda: NOW),
        paper_routes=paper_routes(database),
        library_routes=library_routes(database),
        paper_list_routes=paper_list_routes(database, search=search_setup(QueryVectors())),
        qa_routes=build_qa_routes(database, qa, max_streams=4),
    )
    return app
