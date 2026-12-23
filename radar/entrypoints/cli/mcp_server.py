"""AI 助理接口的 MCP 小程式：三個唯讀工具，走標準輸入輸出（Story 15.1、FR-51、ADR-0084）。

全專案只有這個模組匯入官方的 `mcp` 套件（匯入契約 `pkg-mcp`）；它只在 `radar mcp` 要啟動時才由
`mcp_command.py` 匯入，那時日誌已經改成只寫標準錯誤。

- 用低階的 `Server`，不用高階的 `MCPServer`：高階的會自己設日誌，參數不對或工具出錯時把例外的原文
  回給助理。低階的不檢查參數，由 `mcp_tools.read_argument` 檢查。
- 用戶端是同步的，每一次呼叫都放到另一條執行緒：等問答時照樣回應 ping 與別的工具。助理取消時不等那條
  執行緒：還沒送出的問題不會送（每次送之前都看有沒有取消，含重新登入後那一次），也不再補搜尋、補書目；
  登入（含重新登入）照樣會做完。已經送出的問題收不回來；剛看完、正要送的那一瞬間才取消，也還是會送出去。
- 三個工具共用一個用戶端，只登入一次。
- 任何失敗都變成固定的一句（`isError`），小程式不會因此結束。沒有預期的例外只記類別名稱：例外的內容
  與堆疊裡可能有問題與登入憑證。
"""

import json
import uuid
from collections.abc import Callable
from importlib.metadata import version as package_version
from typing import TYPE_CHECKING, Any, Final

import anyio
import anyio.from_thread
import anyio.to_thread
import structlog
from mcp import MCPError, stdio_server, types
from mcp.server import Server, ServerRequestContext

from radar.domain.local_api import (
    LocalApiError,
    LocalApiProblem,
    LocalPaper,
    LocalPaperRow,
    LocalQaDailyLimit,
    LocalQaReply,
)
from radar.domain.qa import QaRoute
from radar.entrypoints.cli import mcp_tools
from radar.entrypoints.cli.mcp_tools import Names, Result, Tool

if TYPE_CHECKING:
    from radar.entrypoints.bootstrap import LocalApiClient

log = structlog.get_logger(__name__)

SERVER_NAME: Final = "research-radar"
# 替出處補書目：最多補幾筆、全部加起來最多等幾秒。答案已經有了，補不到的只給編號。
MAX_CITED_PAPERS: Final = 12
CITED_PAPERS_SECONDS: Final = 15.0
# 這幾種是那一篇自己的問題，下一篇還是值得試；其他的（連不上、逾時、登入）每一篇都會一樣，不再試。
_ONE_PAPER_ONLY: Final = frozenset(
    {
        LocalApiProblem.PAPER_NOT_FOUND,
        LocalApiProblem.RESPONSE_INVALID,
        LocalApiProblem.SERVER_ERROR,
    }
)


async def _in_thread[T](call: Callable[[], T]) -> T:
    """在另一條執行緒跑用戶端的一個動作；取消時不等它。"""
    return await anyio.to_thread.run_sync(call, abandon_on_cancel=True)


def _still_wanted_check() -> Callable[[], bool]:
    """給用戶端在另一條執行緒問「助理還要不要這一題」的函式：那一次呼叫被取消了就回假。

    取消旗標在事件迴圈收到取消時就立起來；`abandon_on_cancel=True`、已經不等那條執行緒之後也
    看得到。
    """
    cancelled = anyio.get_cancelled_exc_class()  # 只有在事件迴圈裡問得到

    def still_wanted() -> bool:
        try:
            anyio.from_thread.check_cancelled()
        except cancelled:
            return False
        return True

    return still_wanted


def _note_failure(tool: Tool, exc: Exception) -> str:
    """記下失敗（只有代碼或例外的類別名稱），回要給助理的那一句。"""
    if isinstance(exc, LocalApiError):
        log.warning(
            "工具沒有完成", tool=tool.name, problem=exc.problem.value, http_status=exc.status
        )
        return mcp_tools.problem_sentence(exc)
    log.error("工具出錯", tool=tool.name, error_type=type(exc).__name__)
    if tool.read_only:
        return mcp_tools.UNEXPECTED
    return f"{mcp_tools.UNEXPECTED}。{mcp_tools.MAYBE_RECORDED}"


class RadarTools:
    """三個工具：呼叫用戶端、把結果整理成 `mcp_tools` 的樣子。"""

    def __init__(self, client: LocalApiClient, names: Names, *, max_length: int) -> None:
        self._client = client
        self._names = names
        self._max_length = max_length

    async def call(self, tool: Tool, arguments: dict[str, Any] | None) -> types.CallToolResult:
        try:
            text = mcp_tools.read_argument(tool, arguments, max_length=self._max_length)
            result = await self._run(tool, text)
            # 文字那一份是同一份結果的 JSON：說明、欄位、內容都一樣，內容裡的字跑不出它的欄位。
            as_text = json.dumps(result, ensure_ascii=False, indent=2)
        except mcp_tools.ToolInputError as exc:
            return _error(str(exc))
        except Exception as exc:
            return _error(_note_failure(tool, exc))
        return types.CallToolResult(
            content=[types.TextContent(type="text", text=as_text)], structured_content=result
        )

    async def _run(self, tool: Tool, text: str) -> Result:
        if tool is mcp_tools.SEARCH:
            return mcp_tools.search_result(await self._search(text), self._names)
        if tool is mcp_tools.READ:
            return mcp_tools.paper_result(await self._read(text), self._names)
        return await self._ask(text)

    async def _search(self, text: str) -> tuple[LocalPaperRow, ...]:
        return await _in_thread(lambda: self._client.search_papers(text))

    async def _read(self, paper_id: str) -> LocalPaper:
        return await _in_thread(lambda: self._client.read_paper(paper_id))

    async def _ask(self, question: str) -> Result:
        still_wanted = _still_wanted_check()
        reply = await _in_thread(lambda: self._client.ask(question, still_wanted=still_wanted))
        if isinstance(reply, LocalQaDailyLimit):
            return mcp_tools.daily_limit_result(reply.remaining_questions)
        if reply.route is QaRoute.ANSWER:
            return mcp_tools.answer_result(reply, await self._cited_papers(reply), self._names)
        if reply.route is QaRoute.RETRIEVAL_ONLY:
            # 和網頁一樣，用同一個問題搜尋一次；搜尋失敗時，這一題的結果照給。
            try:
                found: tuple[LocalPaperRow, ...] | str = await self._search(question)
            except Exception as exc:
                found = _note_failure(mcp_tools.SEARCH, exc)
            return mcp_tools.month_limit_result(reply, found, self._names)
        return mcp_tools.no_answer_result(reply, self._names)

    async def _cited_papers(self, reply: LocalQaReply) -> dict[uuid.UUID, LocalPaper]:
        """替前幾個出處補書目，一篇一篇讀。一篇讀不到不影響別的，也不影響答案。"""
        papers: dict[uuid.UUID, LocalPaper] = {}
        with anyio.move_on_after(CITED_PAPERS_SECONDS):
            for cited in reply.citations[:MAX_CITED_PAPERS]:
                try:
                    papers[cited.paper_id] = await self._read(str(cited.paper_id))
                except Exception as exc:
                    _note_failure(mcp_tools.READ, exc)
                    if not isinstance(exc, LocalApiError) or exc.problem not in _ONE_PAPER_ONLY:
                        break
        return papers


def _error(sentence: str) -> types.CallToolResult:
    return types.CallToolResult(
        content=[types.TextContent(type="text", text=sentence)], is_error=True
    )


def _listed(tool: Tool, *, max_length: int) -> types.Tool:
    """列給助理看的樣子。標註四項都明確填：沒填時規格的預設是「可能破壞資料、會碰外部」。"""
    return types.Tool(
        name=tool.name,
        title=tool.title,
        description=tool.description,
        input_schema=tool.input_schema(max_length=max_length),
        annotations=types.ToolAnnotations(
            title=tool.title,
            read_only_hint=tool.read_only,
            destructive_hint=False,
            idempotent_hint=tool.read_only,
            open_world_hint=False,
        ),
    )


def build_server(client: LocalApiClient, names: Names, *, max_length: int) -> Server[Any]:
    """三個工具的 MCP 伺服器。`max_length` 是搜尋字與問題最多幾個字。"""
    tools = RadarTools(client, names, max_length=max_length)

    async def list_tools(
        _ctx: ServerRequestContext[Any], _params: types.PaginatedRequestParams | None
    ) -> types.ListToolsResult:
        return types.ListToolsResult(
            tools=[_listed(tool, max_length=max_length) for tool in mcp_tools.TOOLS.values()]
        )

    async def call_tool(
        _ctx: ServerRequestContext[Any], params: types.CallToolRequestParams
    ) -> types.CallToolResult:
        tool = mcp_tools.TOOLS.get(params.name)
        if tool is None:
            raise MCPError(code=types.INVALID_PARAMS, message=mcp_tools.UNKNOWN_TOOL)
        return await tools.call(tool, params.arguments)

    server: Server[Any] = Server(
        SERVER_NAME,
        version=package_version("radar"),
        title="Research Radar",
        instructions=mcp_tools.SERVER_INSTRUCTIONS,
        on_list_tools=list_tools,
        on_call_tool=call_tool,
    )
    # 套件預設會替每個訊息記一段 OpenTelemetry 追蹤（可能送到別處）；這裡不用。
    server.middleware.clear()
    return server


def serve(client: LocalApiClient, names: Names, *, max_length: int) -> None:
    """用標準輸入輸出服務一個 AI 助理，直到它把輸入關掉。"""
    server = build_server(client, names, max_length=max_length)

    async def run() -> None:
        async with stdio_server() as (read_stream, write_stream):
            await server.run(read_stream, write_stream, server.create_initialization_options())

    anyio.run(run)
