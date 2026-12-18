"""
MCP 工具加载模块
使用 langchain-mcp-adapters 通过 SSE 加载 MCP 工具

生产级实现：
- 连接重试（指数退避）
- 连接健康检查
- 优雅降级（MCP不可用时返回空工具列表，Agent仍可对话）
"""
import asyncio
import os
import time
from typing import List
from urllib.parse import urlparse
from langchain_core.tools import BaseTool
from langchain_mcp_adapters.client import MultiServerMCPClient

from ..config import MCP_SERVER_URL, MCP_SSE_URL
from ..log_utils import mcp_logger

# 重试配置
MAX_RETRIES = 3
RETRY_BASE_DELAY = 1.0  # 秒
RETRY_BACKOFF_FACTOR = 2.0

# 缓存（避免重复连接）
_cached_tools: List[BaseTool] | None = None
_cache_time: float = 0
CACHE_TTL = 300  # 5分钟缓存


def _bypass_proxy_for_local_mcp() -> None:
    """Prevent a system HTTP proxy from intercepting the local SSE endpoint.

    ``mcp`` creates its own HTTP client, so the reliable portable mechanism is
    to ensure loopback names are present in the standard NO_PROXY variables
    before the client is constructed.
    """
    host = (urlparse(MCP_SSE_URL).hostname or "").lower()
    if host not in {"localhost", "127.0.0.1", "::1"}:
        return
    required = {"localhost", "127.0.0.1", "::1"}
    for name in ("NO_PROXY", "no_proxy"):
        current = {item.strip() for item in os.getenv(name, "").split(",") if item.strip()}
        os.environ[name] = ",".join(sorted(current | required))


async def _load_operations_tools(force_refresh: bool = False) -> List[BaseTool]:
    """
    异步加载 MCP 工具列表（带重试和缓存）.

    Args:
        force_refresh: 强制刷新缓存

    Returns:
        MCP 工具列表，连接失败时返回空列表
    """
    global _cached_tools, _cache_time

    # 检查缓存
    if not force_refresh and _cached_tools is not None:
        if time.time() - _cache_time < CACHE_TTL:
            return _cached_tools

    mcp_logger.info(f"Connecting to MCP Server: {MCP_SSE_URL}")
    _bypass_proxy_for_local_mcp()

    last_error = None
    for attempt in range(MAX_RETRIES):
        try:
            client = MultiServerMCPClient(
                {
                    "operations": {
                        "url": MCP_SSE_URL,
                        "transport": "sse",
                    }
                }
            )

            tools = await asyncio.wait_for(client.get_tools(), timeout=5)

            if tools:
                _cached_tools = tools
                _cache_time = time.time()
                mcp_logger.info(
                    f"Loaded {len(tools)} MCP tools: {[t.name for t in tools]}"
                )
                return tools
            else:
                mcp_logger.warning("MCP Server returned 0 tools")
                return []

        except Exception as e:
            last_error = e
            delay = RETRY_BASE_DELAY * (RETRY_BACKOFF_FACTOR ** attempt)
            mcp_logger.warning(
                f"MCP connection attempt {attempt + 1}/{MAX_RETRIES} failed: {e}. "
                f"Retrying in {delay:.1f}s...",
                exc_info=True,
            )
            if attempt < MAX_RETRIES - 1:
                await asyncio.sleep(delay)

    mcp_logger.error(
        f"All {MAX_RETRIES} MCP connection attempts failed. Last error: {last_error}. "
        f"Agent may use local tools."
    )
    return []


_xydc_tools: List[BaseTool] | None = None
_xydc_cache_time = 0.0


async def _load_xydc_tools(force_refresh: bool = False) -> List[BaseTool]:
    """Load the optional Xiyou connection independently of the local server."""
    global _xydc_tools, _xydc_cache_time
    token = os.getenv("XYDC_MCP_TOKEN", "").strip()
    if not token:
        return []
    if not force_refresh and _xydc_tools is not None and time.time() - _xydc_cache_time < CACHE_TTL:
        return _xydc_tools
    try:
        client = MultiServerMCPClient({"xydc": {
            "url": os.getenv("XYDC_MCP_URL", "https://mcp.xydc.com/mcp"),
            "transport": "streamable_http",
            "headers": {"Authorization": f"Bearer {token}"},
        }})
        tools = await asyncio.wait_for(client.get_tools(), timeout=20)
        for tool in tools:
            tool.name = "xydc_" + tool.name
        from langchain_core.tools import StructuredTool

        async def read_resource(uri: str) -> str:
            """Read a Xiyou resource, such as xiyou://guides/category-insight-workflow-v2."""
            resources = await client.get_resources(server_name="xydc", uris=[uri])
            return "\n".join(item.as_string() for item in resources)

        tools.append(StructuredTool.from_function(
            coroutine=read_resource, name="xydc_read_resource",
        ))
        _xydc_tools, _xydc_cache_time = tools, time.time()
        mcp_logger.info("Loaded %s Xiyou MCP tools", len(tools))
        return tools
    except Exception as exc:
        mcp_logger.warning("Xiyou MCP unavailable (%s)", type(exc).__name__)
        return []


async def load_mcp_tools(force_refresh: bool = False) -> List[BaseTool]:
    operations, xiyou = await asyncio.gather(
        _load_operations_tools(force_refresh), _load_xydc_tools(force_refresh)
    )
    return [*operations, *xiyou]


def load_mcp_tools_sync(force_refresh: bool = False) -> List[BaseTool]:
    """
    同步包装：加载 MCP 工具列表

    处理各种事件循环状态：
    - 无事件循环 → asyncio.run()
    - 有运行中的事件循环 → ThreadPoolExecutor + asyncio.run()
    """
    # 先检查缓存
    global _cached_tools, _cache_time
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        loop = None

    if loop and loop.is_running():
        # 在异步上下文中（如 FastAPI startup）
        import concurrent.futures
        with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(asyncio.run, load_mcp_tools(force_refresh))
            return future.result(timeout=30)
    else:
        # 无运行中的事件循环
        return asyncio.run(load_mcp_tools(force_refresh))


def invalidate_cache():
    """清除工具缓存（MCP Server 重启后调用）"""
    global _cached_tools, _cache_time, _xydc_tools, _xydc_cache_time
    _xydc_tools = None
    _xydc_cache_time = 0
    _cached_tools = None
    _cache_time = 0
    mcp_logger.info("MCP tools cache invalidated")
