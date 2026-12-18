"""Agent-facing projections share the same tenant checks and metric implementation as REST."""

from datetime import date
from typing import Literal

from langchain_core.tools import tool
from pymysql import MySQLError

from ..runtime_context import get_current_user_id
from ...ecommerce.operations import service, workflow


def make_tool(role, description):
    @tool("query_" + role, description=description)
    def query(
        store: str = "S-DE",
        sample: Literal["BASE", "SIM90"] = "SIM90",
        sku: str | None = None,
        start: date | None = None,
        end: date | None = None,
    ) -> str:
        try:
            a = service.access(get_current_user_id())
            a.check(store, "agent")
            with service.db().transaction() as c:
                info = service.dashboard(c, a, store, sample, start, end, sku)
            return service.encode(workflow.analysis(info, role))
        except service.Problem as exc:
            return service.encode({"unavailable": str(exc)})
        except MySQLError:
            return service.encode({"unavailable": "经营数据库不可用"})

    return query


OPERATIONS_TOOLS = [
    make_tool(
        "business",
        "经营分析。分析销量、访问量、转化与近七天变化。区分访问量和自然流量，先确认覆盖天数和基期，检查促销和缺货的可能影响。",
    ),
    make_tool(
        "advertising",
        "广告优化。检查点击、花费、归因销售与 ACOS。按成熟窗口判断，注明未成熟行数。没有销售时仅说明花费。缺库存、利润、回读竞价或完整归因不可建议扩量。",
    ),
    make_tool(
        "inventory",
        "库存分析。核对期末可售、在途、预计到仓、近七天日均销量和可售天数。在途不算可售，区分零需求和缺少历史，指出预计到货前断货风险。",
    ),
    make_tool(
        "profit",
        "利润分析。按未税净额、货品成本、佣金、履约、广告、退款及其他费用拆解贡献利润和利润率。说明模拟估算不能替代结算，费用缺失不推断盈利。",
    ),
]


@tool
def run_store_inspection(
    store: str = "S-DE",
    sample: Literal["BASE", "SIM90"] = "SIM90",
    sku: str | None = None,
    start: date | None = None,
    end: date | None = None,
) -> str:
    """用户明确要求后台巡检时，建立可追踪的模拟经营巡检。不会调价、发布或连接外部平台。"""
    try:
        a = service.access(get_current_user_id())
        a.check(store, "agent")
        service.require(store == "S-DE", "店铺暂无样本", 404)
        params = dict(
            store=store,
            sample=sample,
            sku=sku,
            start=start.isoformat() if start else None,
            end=end.isoformat() if end else None,
        )
        result = workflow.inspect(a, params)
        with service.db().transaction() as c:
            task = workflow.task(c, a, result["id"])
        return service.encode(dict(task_id=task["id"], mode="MOCK", state=task["state"], params=params))
    except service.Problem as exc:
        return service.encode({"unavailable": str(exc)})
    except MySQLError:
        return service.encode({"unavailable": "经营数据库不可用"})


@tool
def get_store_inspection(task_id: str) -> str:
    """按经营巡检 ID 读取授权范围内的执行状态、告警与批次信息。"""
    try:
        a = service.access(get_current_user_id())
        with service.db().transaction() as c:
            task = workflow.task(c, a, task_id)
        a.check(task["store"], "agent")
        data = task.pop("result") or {}
        return service.encode(dict(task, mode="MOCK", alerts=data.get("alerts", [])[:30]))
    except service.Problem as exc:
        return service.encode({"unavailable": str(exc)})
    except MySQLError:
        return service.encode({"unavailable": "经营数据库不可用"})
