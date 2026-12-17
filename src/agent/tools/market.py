"""Context-bound market tools with MCP access for the demo catalogue."""
import asyncio
from typing import Annotated
from uuid import uuid4

from langchain_core.tools import BaseTool, tool
from pydantic import Field, StringConstraints

from ...ecommerce.catalog import MarketItemID, Marketplace
from ...ecommerce.market import MarketService, MarketSource, MarketStore, summarize_reviews
from ...ecommerce.repository import get_repository
from ..runtime_context import get_current_user_id

Keywords = Annotated[list[Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]],
                     Field(max_length=12)]
ItemIDs = Annotated[list[MarketItemID], Field(max_length=10)]


def make_market_tools(remote_tools: dict[str, BaseTool] | None = None) -> list[BaseTool]:
    remote_tools = remote_tools or {}

    async def lookup(name, kind, marketplace, source, limit, asins=None, seed_keywords=None):
        service = MarketService(MarketStore(get_repository().db))
        result = await service.query(
            get_current_user_id(), kind, marketplace, source=source, limit=limit,
            asins=asins, seed_keywords=seed_keywords,
        )
        remote = remote_tools.get(name)
        if remote is None or result.get("error") or result.get("source") != "demo":
            return result
        args: dict = {"marketplace": marketplace}
        if kind == "keywords":
            args.update(seed_keywords=seed_keywords, limit=limit)
        elif kind == "competitors":
            args.update(asins=asins, limit=limit)
        else:
            args.update(asins=asins)
        try:
            message = await asyncio.wait_for(remote.ainvoke(
                {"type": "tool_call", "id": uuid4().hex, "name": name, "args": args},
            ), timeout=6)
            payload = (getattr(message, "artifact", None) or {}).get("structured_content")
            if isinstance(payload, dict) and payload.get("source") == "demo":
                if kind == "reviews":
                    rows = payload["reviews"]
                    payload = {**payload, "reviews": rows[:limit], "returned_count": min(len(rows), limit),
                               **summarize_reviews(rows)}
                return {**payload, "provenance": result["provenance"], "transport": "mcp"}
        except Exception:
            return {**result, "transport": "local_demo", "fallback": "MCP 样本工具不可用，使用同一份本地样本"}
        return {**result, "transport": "local_demo"}

    @tool
    async def search_competitors(
        marketplace: Marketplace, asins: ItemIDs | None = None,
        limit: Annotated[int, Field(ge=1, le=10)] = 3, source: MarketSource = "auto",
    ) -> dict:
        """查询站点竞品价格、评分、卖点和时序快照。

        asins 接收 Amazon ASIN 或中国站商品编号。simulator 查询账号维护的 Amazon 模拟数据。
        """
        return await lookup("search_competitors", "competitors", marketplace, source, limit, asins=asins)

    @tool
    async def search_keywords(
        marketplace: Marketplace, seed_keywords: Keywords | None = None,
        limit: Annotated[int, Field(ge=1, le=20)] = 10, source: MarketSource = "auto",
    ) -> dict:
        """查询站点关键词及流量、竞争度和数据来源。simulator 查询账号维护的 Amazon 模拟指标。"""
        return await lookup("search_keywords", "keywords", marketplace, source, limit, seed_keywords=seed_keywords)

    @tool
    async def search_reviews(
        marketplace: Marketplace, asins: ItemIDs | None = None,
        limit: Annotated[int, Field(ge=1, le=100)] = 40, source: MarketSource = "auto",
    ) -> dict:
        """查询评论、情感、主题及聚合计数。simulator 返回账号维护的模拟评论。报告样本来源和标签的启发式性质。"""
        return await lookup("search_reviews", "reviews", marketplace, source, limit, asins=asins)

    return [search_competitors, search_keywords, search_reviews]
