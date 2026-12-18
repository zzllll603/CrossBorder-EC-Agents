"""V2 workspace routes share the existing authentication dependency."""

import asyncio
from datetime import date
from decimal import Decimal
from math import ceil
import json
from typing import Literal
from uuid import uuid4

from fastapi import APIRouter, Depends, Header, Query, Request, UploadFile
from fastapi.exceptions import RequestValidationError
from pymysql import MySQLError
from fastapi.encoders import jsonable_encoder
from fastapi.responses import JSONResponse, StreamingResponse
from fastapi.routing import APIRoute
from pydantic import BaseModel, ConfigDict, Field

from ...ecommerce.operations import service as ops, workflow as flow, sync, workbook, metrics
from ...ecommerce.operations import rules
from ..auth import CurrentUser


class OperationsRoute(APIRoute):
    def get_route_handler(self):
        handler = super().get_route_handler()

        async def dispatch(request):
            try:
                return await handler(request)
            except MySQLError:
                return JSONResponse(
                    {
                        "code": "OPS_DB",
                        "message": "经营数据库暂不可用，请检查 MySQL 连接和权限",
                        "request_id": uuid4().hex,
                    },
                    status_code=503,
                )
            except RequestValidationError as exc:
                fields = [".".join(map(str, r["loc"])) for r in exc.errors()[:5]]
                return JSONResponse(
                    {
                        "code": "OPS_INPUT",
                        "message": "请检查参数 " + "、".join(fields),
                        "request_id": uuid4().hex,
                    },
                    status_code=422,
                )
            except ops.Problem as exc:
                return JSONResponse(
                    {"code": f"OPS_{exc.status}", "message": str(exc), "request_id": uuid4().hex},
                    status_code=exc.status,
                )

        return dispatch


router = APIRouter(prefix="/api/v1", tags=["经营工作台"], route_class=OperationsRoute)
Sample = Literal["SIM90", "BASE"]


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Commit(Strict):
    digest: str = Field(pattern="^[a-f0-9]{64}$")
    preflight_version: int = Field(ge=0)
    idempotency_key: str = Field(min_length=1, max_length=100)


class Filter(Strict):
    store: str = "S-DE"
    sample: Sample = "SIM90"
    start: date | None = None
    end: date | None = None
    sku: str | None = Field(None, max_length=128)


class Proposal(Strict):
    store: str
    sku: str
    key: str = Field(min_length=1, max_length=100)
    task_id: str | None = Field(None, pattern="^[0-9a-f]{32}$")


class Bid(Proposal):
    target: Literal["TG-TEST", "TG-TEST-B", "TG-TEST-C", "TG-TEST-D"]
    desired: Decimal = Field(gt=0, decimal_places=2, max_digits=6)
    scenario: Literal["normal", "timeout", "stale"] = "normal"


class Publication(Proposal):
    scenario: Literal["normal", "mismatch", "refused"] = "normal"


class Decision(Strict):
    store: str
    decision: Literal["APPROVE", "REJECT"]
    proposal_version: int
    payload_hash: str
    comment: str = Field("", max_length=500)


@router.get("/stores")
def stores(user: CurrentUser):
    a = ops.access(user)
    with ops.db().transaction() as c:
        ws = ops.workspace(c, a)
        return dict(
            stores=sorted(a.stores),
            roles=sorted(a.roles),
            version=ws["version"],
            batch=ws["active_batch"],
            mode="MOCK",
        )


@router.post("/imports/preflight")
def preflight(user: CurrentUser, file: UploadFile | None = None, version: Literal["V2"] = "V2"):
    ops.require(not file or (file.filename or "").lower().endswith(".xlsx"), "请选择 .xlsx 文件", 422)
    raw = file.file.read(workbook.MAX_BYTES + 1) if file else workbook.TEMPLATE.read_bytes()
    return ops.preflight(ops.access(user), raw)


@router.get("/imports/{ident}")
def batch(user: CurrentUser, ident: str):
    with ops.db().transaction() as c:
        return ops.batch_info(c, ops.access(user), ident)


@router.post("/imports/{ident}/commit")
def commit(user: CurrentUser, ident: str, body: Commit, prefer: str = Header("")):
    if prefer == "respond-async":
        result = ops.queue_import(
            ops.access(user), ident, body.digest, body.preflight_version, body.idempotency_key
        )
        return JSONResponse(
            jsonable_encoder(result), status_code=200 if result["state"] == "COMMITTED" else 202
        )
    return ops.commit(ops.access(user), ident, body.digest, body.preflight_version, body.idempotency_key)


@router.get("/products")
def products(
    user: CurrentUser,
    store: str = "S-DE",
    sku: str | None = None,
    asin: str | None = None,
    status: str | None = None,
    limit: int = Query(50, gt=0, le=100),
    offset: int = Query(0, ge=0),
):
    with ops.db().transaction() as c:
        return ops.products(c, ops.access(user), store, sku, asin, status, limit, offset)


@router.get("/products/{sku}")
def product(user: CurrentUser, sku: str, store: str = "S-DE"):
    with ops.db().transaction() as c:
        items = ops.products(c, ops.access(user), store, sku)
    ops.require(items)
    return items[0]


@router.get("/products/{sku}/listing-history")
def listing_history(
    user: CurrentUser,
    sku: str,
    store: str = "S-DE",
    offset: int = Query(0, ge=0),
    limit: int = Query(50, ge=1, le=100),
):
    a = ops.access(user)
    with ops.db().transaction() as c:
        ops.require(ops.products(c, a, store, sku))
        c.execute(
            "SELECT f.version,f.title,f.bullet_1,f.backend_terms,f.price,f.a_plus_status,f.updated_at,"
            "f.snapshot_kind,f.content_status,f.sample_set,f.mode,s.currency FROM listing_snapshot f "
            "JOIN store_marketplace s ON s.id=f.store_id WHERE f.tenant_id=%s AND f.batch_id=%s "
            "AND s.store_code=%s AND f.sku=%s ORDER BY f.version DESC LIMIT %s OFFSET %s",
            (a.tenant, ops.workspace(c, a)["active_batch"], store, sku, limit, offset),
        )
        return c.fetchall()


@router.get("/audit/events")
def audit_events(
    user: CurrentUser,
    store: str = "S-DE",
    before: int | None = Query(None, gt=0),
    limit: int = Query(50, ge=1, le=100),
):
    a = ops.access(user)
    a.check(store)
    with ops.db().transaction() as c:
        c.execute(
            "SELECT e.seq,e.object_id,e.actor,e.stage,e.detail,e.created_at FROM ops_event e "
            "LEFT JOIN ops_task t ON t.id=e.object_id AND t.tenant=e.tenant "
            "LEFT JOIN ops_action p ON p.id=e.object_id AND p.tenant=e.tenant "
            "WHERE e.tenant=%s AND (t.store=%s OR p.store=%s OR (e.stage='RULE_REVISED' "
            "AND JSON_UNQUOTE(JSON_EXTRACT(e.detail,'$.store'))=%s)) AND (%s IS NULL OR e.seq<%s) "
            "ORDER BY e.seq DESC LIMIT %s",
            (a.tenant, store, store, store, before, before, limit),
        )
        return [dict(r, detail=json.loads(r["detail"])) for r in c.fetchall()]


class RuleRevision(Strict):
    store: str
    sku: str = Field(min_length=1, max_length=128)
    batch: str = Field(pattern="^[0-9a-f]{32}$")
    expected_revision: int = Field(ge=0)
    valid_from: date
    valid_until: date
    max_acos: Decimal = Field(gt=0, le=10, decimal_places=6)
    min_profit_margin: Decimal = Field(ge=-1, le=1, decimal_places=6)
    min_stock_days: int = Field(ge=1, le=366)
    min_clicks: int = Field(ge=1, le=1000000)


@router.post("/rules", status_code=201)
def revise_rule(user: CurrentUser, body: RuleRevision):
    a = ops.access(user)
    a.check(body.store, "manage_rules")
    ops.require(body.valid_until >= body.valid_from, "规则有效期无效", 422)
    with ops.db().transaction() as c:
        ops.require(ops.workspace(c, a, True)["active_batch"] == body.batch, "数据批次已变化", 409)
        c.execute(
            "SELECT r.id " + rules.BASE_SCOPE + " AND r.sku=%s",
            (a.tenant, body.batch, body.store, body.sku),
        )
        row = c.fetchone()
        ops.require(row)
        c.execute(
            "SELECT COALESCE(MAX(revision),0) AS latest FROM inspection_rule_revision "
            "WHERE base_rule_id=%s",
            (row["id"],),
        )
        revision = c.fetchone()["latest"] + 1
        ops.require(revision == body.expected_revision + 1, "规则版本已变化，请刷新后重试", 409)
        c.execute(
            "INSERT INTO inspection_rule_revision (base_rule_id,revision,actor,valid_from,valid_until,"
            "max_acos,min_profit_margin,min_stock_days,min_clicks) VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s)",
            (
                row["id"],
                revision,
                a.actor,
                body.valid_from,
                body.valid_until,
                body.max_acos,
                body.min_profit_margin,
                body.min_stock_days,
                body.min_clicks,
            ),
        )
        ops.event(
            c,
            a,
            uuid4().hex,
            "RULE_REVISED",
            store=body.store,
            sku=body.sku,
            batch=body.batch,
            revision=revision,
        )
        return {"revision": revision}


@router.get("/rules/history")
def rule_history(
    user: CurrentUser,
    sku: str,
    store: str = "S-DE",
    limit: int = Query(50, gt=0, le=100),
    offset: int = Query(0, ge=0),
):
    a = ops.access(user)
    a.check(store)
    with ops.db().transaction() as c:
        c.execute(
            "SELECT revision,actor,valid_from,valid_until,max_acos,min_profit_margin,min_stock_days,"
            "min_clicks,created_at FROM inspection_rule_revision WHERE base_rule_id IN "
            "(SELECT r.id " + rules.BASE_SCOPE + " AND r.sku=%s) ORDER BY revision DESC LIMIT %s OFFSET %s",
            (a.tenant, ops.workspace(c, a)["active_batch"], store, sku, limit, offset),
        )
        return c.fetchall()


@router.get("/dashboard/overview")
@router.get("/analytics/sales")
@router.get("/analytics/ads")
@router.get("/inventory")
def dashboard(user: CurrentUser, params: Filter = Depends()):
    with ops.db().transaction() as c:
        return ops.dashboard(c, ops.access(user), **params.model_dump())


@router.get("/finance/profit")
def profit(user: CurrentUser, params: Filter = Depends()):
    ops.access(user).check(params.store, "finance")
    return dashboard(user, params)


@router.get("/ads/performance")
def ad_performance(
    user: CurrentUser,
    params: Filter = Depends(),
    offset: int = Query(0, ge=0),
    limit: int = Query(50, gt=0, le=100),
):
    a = ops.access(user)
    a.check(params.store)
    with ops.db().transaction() as c:
        batch = ops.workspace(c, a)["active_batch"]
        ops.require(batch, "请先导入工作簿", 409)
        c.execute(
            "SELECT start_date,end_date FROM dataset_coverage WHERE batch_id=%s AND sample_set=%s",
            (batch, params.sample),
        )
        coverage = c.fetchone()
        ops.require(coverage)
        start, end = params.start or coverage["start_date"], params.end or coverage["end_date"]
        ops.require(0 <= (end - start).days < 366, "日期范围应为 1 至 366 天", 422)
        c.execute(
            "SELECT f.profile_id,f.campaign_id,f.ad_group_id,f.target_id,f.attribution_days,f.report_scope,"
            "f.currency,f.maturity_status,MIN(f.report_date) AS start,MAX(f.report_date) AS end,"
            "SUM(f.clicks) AS clicks,SUM(f.ad_spend) AS spend,SUM(f.attributed_sales) AS ad_sales "
            "FROM ad_product_daily f JOIN store_marketplace s ON s.id=f.store_id "
            "WHERE f.tenant_id=%s AND f.batch_id=%s AND s.store_code=%s AND f.sample_set=%s "
            "AND f.report_date BETWEEN %s AND %s AND (%s IS NULL OR f.sku=%s) GROUP BY f.profile_id,f.campaign_id,"
            "f.ad_group_id,f.target_id,f.attribution_days,f.report_scope,f.currency,f.maturity_status "
            "ORDER BY spend DESC,f.profile_id,f.campaign_id,f.ad_group_id,f.target_id,f.maturity_status "
            "LIMIT %s OFFSET %s",
            (
                a.tenant,
                batch,
                params.store,
                params.sample,
                start,
                end,
                params.sku,
                params.sku,
                limit,
                offset,
            ),
        )
        return [
            dict(
                r,
                acos=metrics.ratio(r["spend"], r["ad_sales"]),
                roas=metrics.ratio(r["ad_sales"], r["spend"]),
            )
            for r in c.fetchall()
        ]


class SupplyPlan(Filter):
    sample: Literal["SIM90"] = "SIM90"
    sku: str = Field(min_length=1, max_length=128)
    procurement_days: int = Field(ge=0, le=365)
    transit_days: int = Field(ge=0, le=365)
    receiving_days: int = Field(ge=0, le=365)
    review_days: int = Field(ge=1, le=365)
    safety_stock: int = Field(ge=0, le=1000000)
    minimum_order: int = Field(ge=1, le=1000000)
    case_size: int = Field(ge=1, le=1000000)
    warehouse_capacity: int | None = Field(None, ge=0, le=10000000)
    budget_eur: Decimal | None = Field(None, ge=0, decimal_places=2, max_digits=14)


@router.post("/inventory/plan")
def supply_plan(user: CurrentUser, body: SupplyPlan):
    a = ops.access(user)
    with ops.db().transaction() as c:
        report = ops.dashboard(c, a, **body.model_dump(include=set(Filter.model_fields)))
        stock = report["products"][0]["stock"]
        horizon = body.procurement_days + body.transit_days + body.receiving_days + body.review_days
        end = report["end"]
        result = dict(
            store=body.store,
            sku=body.sku,
            sample=body.sample,
            batch=report["batch"],
            as_of=end,
            horizon_days=horizon,
            stock=stock,
            mode="MOCK",
        )
        if stock["avg"] is None or stock["available"] is None:
            return dict(result, status="INSUFFICIENT_HISTORY", conservative=None, optimistic=None)
        c.execute(
            "SELECT COUNT(*) n FROM inventory_snapshot i JOIN store_marketplace s ON s.id=i.store_id "
            "WHERE i.batch_id=%s AND i.tenant_id=%s AND s.store_code=%s AND i.sample_set=%s "
            "AND i.sku=%s AND i.scope_key='DE-FBA' AND i.snapshot_date BETWEEN %s AND %s "
            "AND i.fulfillable_qty=0",
            (report["batch"], a.tenant, body.store, body.sample, body.sku, metrics.shift(end, -6), end),
        )
        if c.fetchone()["n"]:
            return dict(result, status="STOCKOUT_IN_DEMAND_WINDOW", conservative=None, optimistic=None)
        c.execute(
            "SELECT COUNT(*) AS days,SUM(units_ordered) AS units FROM sales_traffic_daily f "
            "JOIN store_marketplace s ON s.id=f.store_id WHERE f.batch_id=%s AND f.tenant_id=%s "
            "AND s.store_code=%s AND f.sample_set=%s AND f.sku=%s AND f.business_date BETWEEN %s AND %s",
            (report["batch"], a.tenant, body.store, body.sample, body.sku, metrics.shift(end, -6), end),
        )
        demand = c.fetchone()
        if demand["days"] != 7:
            return dict(result, status="INSUFFICIENT_HISTORY", conservative=None, optimistic=None)
        target = ceil(demand["units"] * horizon / 7) + body.safety_stock
        cap = body.warehouse_capacity
        if body.budget_eur is not None:
            a.check(body.store, "finance")
            c.execute(
                "SELECT landed_cost FROM sku_cost f JOIN store_marketplace s ON s.id=f.store_id "
                "WHERE f.batch_id=%s AND f.tenant_id=%s AND s.store_code=%s AND f.sample_set=%s "
                "AND f.sku=%s AND %s BETWEEN f.effective_date AND f.valid_until ORDER BY f.effective_date DESC LIMIT 1",
                (report["batch"], a.tenant, body.store, body.sample, body.sku, end),
            )
            cost = c.fetchone()
            ops.require(cost and cost["landed_cost"] and cost["landed_cost"] > 0, "缺少有效到仓成本", 409)
            affordable = int(body.budget_eur // cost["landed_cost"])
            cap = affordable if cap is None else min(cap, affordable)

        def order(inbound):
            need = target - stock["available"] - inbound
            if need <= 0:
                return 0
            quantity = (
                (max(body.minimum_order, need) + body.case_size - 1) // body.case_size
            ) * body.case_size
            if cap is not None:
                quantity = min(quantity, cap // body.case_size * body.case_size)
            return quantity if quantity >= body.minimum_order else 0

        eligible = (
            stock["inbound"] if stock["eta"] and end < stock["eta"] <= metrics.shift(end, horizon) else 0
        )
        return dict(
            result,
            status="ESTIMATE",
            target=target,
            eligible_inbound=eligible,
            conservative=order(0),
            optimistic=order(eligible),
        )


SOURCES = {
    "ads/campaigns": 8,
    "ads/targets": 10,
    "ads/search-terms": 11,
    "analytics/keywords": 12,
    "analytics/competitors": 15,
    "inventory/replenishments": 7,
    "rules": 21,
    "analytics/ranks": 14,
    "analytics/market-keywords": 13,
    "analytics/replay": 37,
    "finance/transactions": 19,
    "analytics/returns": 17,
    "analytics/topics": 16,
}


def lookup(
    request: Request,
    user: CurrentUser,
    store: str = "S-DE",
    offset: int = Query(0, ge=0),
    limit: int = Query(50, gt=0, le=100),
):
    a = ops.access(user)
    a.check(store)
    ops.require(store == "S-DE")
    i = SOURCES[request.scope["route"].path.split("/api/v1/")[-1]]
    if i == 19:
        a.check(store, "finance")
    with ops.db().transaction() as c:
        batch = ops.workspace(c, a)["active_batch"]
        ops.require(batch, "请先导入 V2 工作簿", 409)
        rows = ops.relational.details(c, a.tenant, batch, store, i, offset, limit)
    if i == 37:
        rows = [dict(r, acos=metrics.ratio(r["spend"], r["ad_sales"])) for r in rows]
    if i in (10, 11):
        rows = [dict(r, acos=metrics.ratio(r["spend_eur"], r["ad_sales_eur"])) for r in rows]
    return rows


for path in SOURCES:
    router.add_api_route("/" + path, lookup, methods=["GET"], name=path.replace("/", "_"))


@router.get("/alerts")
def alerts(user: CurrentUser, store: str = "S-DE", sample: Sample = "SIM90"):
    a = ops.access(user)
    a.check(store)
    with ops.db().transaction() as c:
        c.execute(
            "SELECT id,record,acknowledged_by FROM ops_alert WHERE tenant=%s AND batch=%s "
            "AND store=%s AND sample=%s ORDER BY created_at DESC LIMIT 100",
            (a.tenant, ops.workspace(c, a)["active_batch"], store, sample),
        )
        return [
            dict(id=r["id"], acknowledged_by=r["acknowledged_by"], **json.loads(r["record"]))
            for r in c.fetchall()
        ]


@router.post("/alerts/{ident}/acknowledge")
def acknowledge(user: CurrentUser, ident: str, store: str):
    a = ops.access(user)
    a.check(store, "inspect")
    with ops.db().transaction() as c:
        c.execute(
            "UPDATE ops_alert SET acknowledged_by=%s WHERE tenant=%s AND store=%s AND id=%s "
            "AND acknowledged_by IS NULL AND batch=%s",
            (user, a.tenant, store, ident, ops.workspace(c, a)["active_batch"]),
        )
        return {"acknowledged": bool(c.rowcount)}


@router.post("/agent/tasks", status_code=202)
def create_task(user: CurrentUser, body: Filter):
    ops.require(body.store == "S-DE", "该店铺暂无日报", 404)
    if body.start and body.end:
        ops.require(0 <= (body.end - body.start).days < 366, "日期范围无效", 422)
    return flow.inspect(ops.access(user), body.model_dump(mode="json"))


@router.get("/agent/tasks")
def recent_tasks(user: CurrentUser, store: str = "S-DE", sample: Sample = "SIM90"):
    a = ops.access(user)
    a.check(store)
    with ops.db().transaction() as c:
        batch = ops.workspace(c, a)["active_batch"]
        c.execute(
            "SELECT id FROM ops_task WHERE tenant=%s AND store=%s AND batch=%s "
            "AND JSON_UNQUOTE(JSON_EXTRACT(params,'$.sample'))=%s ORDER BY created_at DESC LIMIT 20",
            (a.tenant, store, batch, sample),
        )
        return [r["id"] for r in c.fetchall()]


@router.get("/agent/tasks/{ident}")
def task(user: CurrentUser, ident: str):
    with ops.db().transaction() as c:
        a = ops.access(user)
        return dict(flow.task(c, a, ident), events=ops.events(c, a, ident))


@router.post("/agent/tasks/{ident}/cancel")
def cancel(user: CurrentUser, ident: str):
    with ops.db().transaction() as c:
        return flow.task(c, ops.access(user), ident, True)


@router.get("/agent/tasks/{ident}/events")
async def stream(user: CurrentUser, ident: str, last_event_id: int = Header(0, ge=0)):
    def read_page(after):
        a = ops.access(user)
        with ops.db().transaction() as c:
            state = flow.task(c, a, ident)["state"]
            return state, ops.events(c, a, ident, after)

    initial = await asyncio.to_thread(read_page, last_event_id)

    async def generate():
        cursor = last_event_id
        state, rows = initial
        while True:
            for r in rows:
                cursor = r["seq"]
                yield f"id: {cursor}\ndata: {json.dumps(jsonable_encoder(r))}\n\n"
            if len(rows) < 100:
                if state != "QUEUED":
                    break
                await asyncio.sleep(1)
            state, rows = await asyncio.to_thread(read_page, cursor)

    return StreamingResponse(
        generate(), media_type="text/event-stream", headers={"Cache-Control": "no-cache"}
    )


@router.post("/actions/bid")
def bid(user: CurrentUser, body: Bid):
    return flow.propose(ops.access(user), **body.model_dump())


@router.post("/publication-intents")
def publication(user: CurrentUser, body: Publication):
    return flow.propose(ops.access(user), **body.model_dump())


@router.get("/approvals")
def approvals(user: CurrentUser, store: str = "S-DE"):
    a = ops.access(user)
    a.check(store)
    with ops.db().transaction() as c:
        c.execute(
            "SELECT id FROM ops_action WHERE tenant=%s AND store=%s ORDER BY created_at DESC LIMIT 50",
            (a.tenant, store),
        )
        return [flow.action(c, a, r["id"]) for r in c.fetchall()]


@router.get("/actions/{ident}")
def action(user: CurrentUser, ident: str):
    with ops.db().transaction() as c:
        return flow.action(c, ops.access(user), ident)


@router.get("/actions/{ident}/verification")
def verification(user: CurrentUser, ident: str):
    row = action(user, ident)
    return dict(state=row["state"], verification=row["verification"], updated_at=row["updated_at"])


@router.get("/actions/{ident}/effects")
def effects(user: CurrentUser, ident: str):
    row = action(user, ident)
    for entry in row["events"]:
        if entry["stage"] == "EFFECT_REPLAY":
            return entry["detail"]
    return dict(
        state="WAITING_FOR_MATURE_DATA" if row["state"] == "SUCCEEDED" else "NOT_READY",
        mode="MOCK",
        observations=[],
        message="演练与经营样本隔离，暂无动作后的成熟归因数据",
    )


@router.post("/actions/{ident}/effects/replay")
def replay_effects(user: CurrentUser, ident: str, store: str):
    return flow.replay_effects(ops.access(user), ident, store)


@router.post("/actions/{ident}/decision")
def decide(user: CurrentUser, ident: str, body: Decision):
    return flow.decide(ops.access(user), ident, **body.model_dump())


@router.post("/actions/{ident}/verify")
def verify(user: CurrentUser, ident: str, store: str):
    return flow.reconcile(ops.access(user), ident, store)


class SyncJob(Strict):
    integration: str = Field(pattern="^[a-f0-9]{64}$")
    key: str = Field(min_length=1, max_length=100)
    start: date | None = None
    end: date | None = None


@router.get("/integrations")
def integrations(user: CurrentUser):
    return sync.integrations(ops.access(user))


@router.post("/sync/jobs", status_code=202)
def sync_job(user: CurrentUser, body: SyncJob):
    return sync.enqueue(ops.access(user), **body.model_dump())


@router.get("/sync/jobs/{ident}")
def sync_status(user: CurrentUser, ident: str):
    return sync.job(ops.access(user), ident)


@router.get("/integrations/{ident}/facts")
def read_facts(
    user: CurrentUser, ident: str, limit: int = Query(50, gt=0, le=100), offset: int = Query(0, ge=0)
):
    a = ops.access(user)
    binding = sync.bindings(a).get(ident)
    ops.require(binding)
    with ops.db().transaction() as c:
        c.execute(
            "SELECT payload FROM ops_read_fact WHERE tenant=%s AND integration=%s AND expires_on>UTC_DATE() "
            "AND day>DATE_SUB(UTC_DATE(),INTERVAL %s DAY) ORDER BY day DESC,item_key LIMIT %s OFFSET %s",
            (a.tenant, ident, binding.retention_days, limit, offset),
        )
        return [json.loads(r["payload"]) for r in c.fetchall()]
