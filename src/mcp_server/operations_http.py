"""Authenticated, stateless MCP transport for the operations workspace."""

from datetime import date
from typing import Literal

from fastapi import HTTPException, Request
from fastmcp import FastMCP
from fastmcp.server.dependencies import get_http_request
from starlette.middleware import Middleware
from starlette.responses import JSONResponse

from ..api_view.auth import bearer, require_user
from ..ecommerce.operations import service, workflow


class SessionMiddleware:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http":
            request = Request(scope)
            try:
                actor = await require_user(await bearer(request))
                access = service.access(actor)
                service.require("agent" in access.roles, "没有经营工具权限", 403)
            except (HTTPException, service.Problem) as exc:
                status = exc.status_code if isinstance(exc, HTTPException) else exc.status
                response = JSONResponse(
                    {"detail": "需要有效会话和经营工具权限"},
                    status_code=status,
                    headers={"WWW-Authenticate": "Bearer"} if status == 401 else {},
                )
                return await response(scope, receive, send)
            request.state.ops_actor = actor
        await self.app(scope, receive, send)


server = FastMCP("经营工作台", mask_error_details=True)


def access_for(store):
    a = service.access(get_http_request().state.ops_actor)
    a.check(store, "agent")
    a.check(store)
    return a


@server.tool
def query_store_metrics(
    store: str,
    role: Literal["business", "advertising", "inventory", "profit"],
    sample: Literal["BASE", "SIM90"] = "SIM90",
    sku: str | None = None,
    start: date | None = None,
    end: date | None = None,
) -> dict:
    """按店铺、周期和 SKU 查询模拟经营分析、数据覆盖与指标口径。"""
    a = access_for(store)
    with service.db().transaction() as c:
        return workflow.analysis(service.dashboard(c, a, store, sample, start, end, sku), role)


@server.tool
def get_channel_product(store: str, sku: str) -> dict:
    """读取指定店铺 SKU 的企业商品、平台商品标识与履约方式。"""
    a = access_for(store)
    with service.db().transaction() as c:
        rows = service.products(c, a, store, sku)
        service.require(rows)
        return rows[0]


@server.tool
def get_store_rules(store: str, as_of: date) -> dict:
    """查询指定经营日期生效的 SKU 巡检阈值。"""
    from ..ecommerce.operations import rules

    a = access_for(store)
    with service.db().transaction() as c:
        batch = service.workspace(c, a)["active_batch"]
        service.require(batch)
        return dict(
            store=store,
            batch=batch,
            as_of=as_of.isoformat(),
            rules=rules.effective(c, a.tenant, batch, store, as_of),
        )


app = server.http_app(
    path="/", stateless_http=True, json_response=True, middleware=[Middleware(SessionMiddleware)]
)
