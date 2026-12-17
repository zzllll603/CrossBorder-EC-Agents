"""
MCP Server 入口
FastMCP 实例创建，注册所有 tools，SSE 传输协议
"""
import sys
import os

# 确保项目根目录在 path 中
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', '..'))

from fastmcp import FastMCP
from src.mcp_server.server_config import MCP_HOST, MCP_PORT
from src.ecommerce.catalog import MARKET_TOOLS

if os.getenv("MCP_DOMAIN") == "erp":
    from src.mcp_server.tools.suppliers_tools import register_supplier_tools
    from src.mcp_server.tools.parts_tools import register_parts_tools
    from src.mcp_server.tools.order_tools import register_order_tools
    from src.mcp_server.tools.inventory_tools import register_inventory_tools

    mcp = FastMCP(name="ERP-Procurement-MCP")
    for register in (register_supplier_tools, register_parts_tools, register_order_tools, register_inventory_tools):
        register(mcp)
else:
    mcp = FastMCP(
        name="Ecommerce-Operations-MCP",
        instructions="查询指定站点女士手表的竞品、关键词及评论样本。",
    )
    for function in MARKET_TOOLS:
        mcp.tool(function)


if __name__ == "__main__":
    print(f"🚀 Starting MCP Server on {MCP_HOST}:{MCP_PORT} (SSE transport)")
    mcp.run(transport="sse", host=MCP_HOST, port=MCP_PORT)
