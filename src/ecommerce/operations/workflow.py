"""Transactional local inspections and explicitly isolated MOCK actions."""

import asyncio
import json
import logging
import os
from pathlib import Path
from datetime import datetime, timezone
from decimal import Decimal
from uuid import uuid4

from .metrics import money, summarize, shift
from .rules import revision_marker
from .service import (
    Problem,
    access,
    dashboard,
    db,
    digest,
    encode,
    event,
    events,
    products,
    require,
    source,
    workspace,
    import_next,
)

ROLES = {
    "business": ("units", "sessions", "conversion", "comparison", "sales"),
    "advertising": ("spend", "clicks", "ad_sales", "acos", "tacos", "pending", "mature"),
    "inventory": ("stock",),
    "profit": ("net", "cogs", "commission", "other", "fba", "refund", "profit", "margin"),
}


def analysis(report, role):
    return dict(
        role=role,
        **{
            k: report[k]
            for k in (
                "batch",
                "version",
                "sample",
                "mode",
                "start",
                "end",
                "currency",
                "coverage",
                "store",
                "basis",
            )
        },
        products=[{k: p[k] for k in ("sku", "days", *ROLES[role])} for p in report["products"]],
    )


def inspect(a, params):
    a.check(params["store"], "inspect")
    a.check(params["store"])
    with db().transaction() as c:
        batch = workspace(c, a, True)["active_batch"]
        require(batch, "请先导入样本", 409)
        if params.get("sku"):
            require(products(c, a, params["store"], params["sku"]), "店铺未登记该 SKU", 404)
        marker = revision_marker(c, a.tenant, batch, params["store"])
        params = dict(params, rule_marker=marker) if marker else params
        token = digest([batch, params])
        c.execute("SELECT id FROM ops_task WHERE tenant=%s AND dedup=%s", (a.tenant, token))
        old = c.fetchone()
        if old:
            return old
        ident = uuid4().hex
        c.execute(
            "INSERT INTO ops_task (id,tenant,store,batch,actor,params,state,dedup) "
            "VALUES(%s,%s,%s,%s,%s,%s,'QUEUED',%s)",
            (ident, a.tenant, params["store"], batch, a.actor, encode(params), token),
        )
        event(c, a, ident, "QUEUED", **params)
        return {"id": ident}


def task(c, a, ident, cancel=False):
    c.execute(
        "SELECT id,store,batch,params,state,result FROM ops_task WHERE tenant=%s AND id=%s FOR UPDATE",
        (a.tenant, ident),
    )
    row = c.fetchone()
    require(row)
    a.check(row["store"], "inspect" if cancel else "read")
    if cancel and row["state"] == "QUEUED":
        c.execute("UPDATE ops_task SET state='CANCELLED' WHERE id=%s", (ident,))
        event(c, a, ident, "CANCELLED")
        row["state"] = "CANCELLED"
    result = json.loads(row["result"] or "null")
    if result and "finance" not in a.roles:
        result["reports"].pop("profit", None)
        for product in result["reports"].get("advertising", {}).get("products", []):
            if product.get("mature"):
                from .service import FINANCIAL_FIELDS

                for key in FINANCIAL_FIELDS:
                    product["mature"].pop(key, None)
    return dict(row, params=json.loads(row["params"]), result=result)


def execute_task(c, a, row):
    ident = row["id"]
    a.check(row["store"], "inspect")
    params = json.loads(row["params"])
    marker = params.pop("rule_marker", 0)
    require(marker == revision_marker(c, a.tenant, row["batch"], row["store"]), "巡检规则已变化")
    report = dashboard(c, a, **params)
    results = {}
    for role in ROLES:
        results[role] = analysis(report, role)
        event(c, a, ident, "ANALYZED", role=role, count=len(report["products"]))
    for alert in report["alerts"]:
        key = digest(
            [
                a.tenant,
                row["batch"],
                row["store"],
                report["sample"],
                report["end"],
                alert["sku"],
                alert["code"],
                *([marker] if marker else []),
            ]
        )
        c.execute(
            "INSERT IGNORE INTO ops_alert (id,tenant,store,batch,sample,record) VALUES(%s,%s,%s,%s,%s,%s)",
            (
                key,
                a.tenant,
                row["store"],
                row["batch"],
                report["sample"],
                encode(dict(alert, end=report["end"])),
            ),
        )
    c.execute(
        "UPDATE ops_task SET state='DONE',result=%s WHERE id=%s",
        (encode(dict(reports=results, alerts=report["alerts"])), ident),
    )
    event(c, a, ident, "DONE", alerts=len(report["alerts"]))


def bid_payload(target, desired):
    # §18.1 independent mature evidence. Never infer a bid from BASE/SIM90.
    current = money("0.80")
    change = abs(desired - current) / current
    evidence = dict(
        clicks=80,
        spend="48.00",
        attributed_sales="99.95",
        mature_days=7,
        min_clicks=30,
        stock_ok=True,
        cost_reduction_allowed=True,
    )
    reason = ""
    if not (
        evidence["mature_days"] >= 7
        and evidence["clicks"] >= evidence["min_clicks"]
        and evidence["stock_ok"]
        and evidence["cost_reduction_allowed"]
        and Decimal(evidence["spend"]) > Decimal(evidence["attributed_sales"]) * Decimal(".25")
    ):
        reason = "未满足成熟窗口、样本量、降本和库存条件"
    elif desired >= current or desired <= 0 or change > Decimal(".15"):
        reason = "仅允许降竞价，单次降幅不得超过 15%"
    return (
        dict(
            action_type="BID_SET",
            resource=target,
            rule_version="R3",
            before=str(current),
            desired=str(desired),
            change_rate=float(change),
            evidence=evidence,
            currency="EUR",
        ),
        reason,
    )


def propose(a, store, sku, key, target=None, desired=None, scenario="normal", task_id=None):
    a.check(store, "propose")
    a.check(store)
    with db().transaction() as c:
        batch = workspace(c, a, True)["active_batch"]
        items = products(c, a, store, sku)
        require(len(items) == 1)
        item = items[0]
        if target:
            require(
                store == "S-DE"
                and sku == "W-SIL-PK"
                and target in {"TG-TEST", "TG-TEST-B", "TG-TEST-C", "TG-TEST-D"}
            )
            content, reason = bid_payload(target, desired)
        else:
            require(store in ("S-DE", "T-DE"))
            spec = next(
                (
                    r
                    for r in source(c, a, batch, 34)[34]
                    if r["product_ref"] == item["product_ref"] and r["seller_sku"] == sku
                ),
                None,
            )
            reason = ""
            if item["fulfillment"] == "FBA" or item["listing_state"] != "DRAFT" or item["platform_item_id"]:
                reason = "存量商品禁止重复创建，请走变更流程"
            elif not spec or spec["fulfillment_channel"] != "FBM" or not spec["price"] or not spec["stock"]:
                reason = "缺少完整的新品规格、报价或库存"
            content = dict(
                action_type="CREATE_LISTING",
                resource=sku,
                rule_version="V1",
                before=None,
                desired={k: spec[k] for k in ("title", "price", "stock", "currency")} if spec else None,
                content_hash=digest(spec),
                fulfillment=item["fulfillment"],
            )
        payload = dict(
            mode="MOCK",
            sample="SANDBOX",
            batch=batch,
            store=store,
            sku=sku,
            platform=item["platform"],
            product_ref=item["product_ref"],
            scenario=scenario,
            **content,
        )
        if task_id:
            parent = task(c, a, task_id)
            require(
                parent["store"] == store
                and parent["batch"] == batch
                and parent["state"] == "DONE"
                and parent["params"].get("sku") in (None, sku),
                "巡检与当前店铺、商品或批次不匹配",
                409,
            )
            payload["task_id"] = task_id
        resource = digest([store, content["action_type"], content["resource"]])
        fingerprint = digest(payload)
        c.execute(
            "SELECT id,payload_hash FROM ops_action WHERE tenant=%s AND request_key=%s", (a.tenant, key)
        )
        old = c.fetchone()
        if old:
            require(old["payload_hash"] == fingerprint, "相同幂等键的方案不一致", 409)
            return action(c, a, old["id"])
        c.execute(
            "SELECT id FROM ops_action WHERE tenant=%s AND resource=%s AND "
            "(state IN ('WAITING_GRAPH','QUEUED','VERIFYING','UNKNOWN','PARTIAL') OR "
            "(decision='PENDING' AND expires_at>UTC_TIMESTAMP() AND batch=%s)) LIMIT 1",
            (a.tenant, resource, batch),
        )
        require(not c.fetchone(), "该资源已有待审、在途或待核对动作", 409)
        ident = uuid4().hex
        decision = "BLOCKED" if reason else "PENDING"
        c.execute(
            "INSERT INTO ops_action(id,tenant,store,batch,actor,resource,request_key,payload,payload_hash,"
            "proposal_version,decision,state,reason,expires_at) VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,"
            "1,%s,'NOT_EXECUTED',%s,DATE_ADD(UTC_TIMESTAMP(),INTERVAL 24 HOUR))",
            (
                ident,
                a.tenant,
                store,
                batch,
                a.actor,
                resource,
                key,
                encode(payload),
                fingerprint,
                decision,
                reason,
            ),
        )
        event(c, a, ident, decision, reason=reason, payload_hash=fingerprint)
        if task_id:
            from .approval_graph import notify

            c.execute("INSERT INTO inspection_action(action_id,task_id) VALUES(%s,%s)", (ident, task_id))
            event(c, a, task_id, "PROPOSAL_CREATED", action_id=ident, decision=decision)
            if decision == "PENDING":
                notify(c, a.tenant, ident)
        return action(c, a, ident)


def action(c, a, ident, lock=False):
    c.execute(
        "SELECT *,expires_at<=UTC_TIMESTAMP() AS expired FROM ops_action WHERE tenant=%s AND id=%s"
        + (" FOR UPDATE" if lock else ""),
        (a.tenant, ident),
    )
    row = c.fetchone()
    require(row)
    a.check(row["store"])
    for k in ("request_key", "tenant", "resource"):
        row.pop(k)
    return dict(
        row,
        payload=json.loads(row["payload"]),
        verification=json.loads(row["verification"] or "null"),
        events=events(c, a, ident),
    )


def decide(a, ident, store, decision, proposal_version, payload_hash, comment):
    a.check(store, "approve")
    with db().transaction() as c:
        batch = workspace(c, a, True)["active_batch"]
        row = action(c, a, ident, True)
        require(row["store"] == store)
        require(
            row["proposal_version"] == proposal_version
            and row["payload_hash"] == payload_hash == digest(row["payload"]),
            "审批版本或摘要不匹配",
            409,
        )
        result = {"APPROVE": "APPROVED", "REJECT": "REJECTED"}[decision]
        if row["decision"] == result:
            return row
        require(row["decision"] == "PENDING", "方案已审批或已拦截", 409)
        require(not row["expired"] and row["batch"] == batch, "方案已过期，请重新发起", 409)
        state = "QUEUED" if result == "APPROVED" else "NOT_EXECUTED"
        if row["payload"].get("task_id"):
            from .approval_graph import notify

            notify(c, a.tenant, ident)
            if result == "APPROVED":
                state = "WAITING_GRAPH"
        c.execute(
            "UPDATE ops_action SET decision=%s,approver=%s,state=%s WHERE id=%s",
            (result, a.actor, state, ident),
        )
        event(c, a, ident, result, comment=comment)
        return action(c, a, ident)


def finish(c, a, ident, state, reason, verification=None):
    c.execute(
        "UPDATE ops_action SET state=%s,reason=%s,verification=%s WHERE id=%s",
        (state, reason, encode(verification), ident),
    )
    event(c, a, ident, state, reason=reason, verification=verification)


def execute_mock(c, a, row):
    ident = row["id"]
    p = json.loads(row["payload"])
    reviewer = access(row["approver"])
    reviewer.check(row["store"], "approve")
    a.check(row["store"], "propose")
    require(
        a.tenant == reviewer.tenant
        and p["mode"] == "MOCK"
        and p["sample"] == "SANDBOX"
        and row["decision"] == "APPROVED"
        and row["payload_hash"] == digest(p),
        "审批校验失败",
    )
    require(os.getenv("OPS_STOP_WRITES", "0") == "0", "紧急停写")
    require(row["expires_at"] > datetime.now(timezone.utc).replace(tzinfo=None), "审批已过期")
    args = (a.tenant, row["resource"])
    c.execute(
        "SELECT current_value,last_change>DATE_SUB(UTC_TIMESTAMP(),INTERVAL 72 HOUR) AS cooling "
        "FROM ops_mock_resource WHERE tenant=%s AND resource=%s FOR UPDATE",
        args,
    )
    existing = c.fetchone()
    before = json.loads(existing["current_value"]) if existing else p["before"]
    if p["scenario"] == "stale":
        before = "0.75"
    if existing and p["action_type"] == "CREATE_LISTING":
        raise Problem("模拟平台回读发现该商品已存在")
    if existing and existing["cooling"]:
        raise Problem("资源尚在 72 小时冷却期")
    if p["action_type"] == "CREATE_LISTING":
        specs = source(c, a, row["batch"], 34)[34]
        require(any(digest(spec) == p["content_hash"] for spec in specs), "上架规格已变化")
    elif p["action_type"] == "BID_SET":
        proposal, blocked = bid_payload(p["resource"], Decimal(p["desired"]))
        require(not blocked and all(p[k] == v for k, v in proposal.items()), "竞价规则复检失败")
    evidence = dict(expected=p["desired"], actual=before, submission_id=None)
    if before != p["before"]:
        return finish(c, a, ident, "STALE", "执行前回读值已变化", evidence)
    evidence.update(submission_id="mock-" + ident, actual=None)
    event(c, a, ident, "SUBMITTED", submission_id=evidence["submission_id"])
    desired = p["desired"]
    if p["action_type"] == "CREATE_LISTING":
        return finish(c, a, ident, "VERIFYING", "模拟平台已受理，等待字段回读", evidence)
    c.execute(
        "INSERT INTO ops_mock_resource VALUES(%s,%s,%s,UTC_TIMESTAMP()) "
        "ON DUPLICATE KEY UPDATE current_value=%s,last_change=UTC_TIMESTAMP()",
        (*args, encode(desired), encode(desired)),
    )
    if p["scenario"] == "timeout":
        return finish(c, a, ident, "UNKNOWN", "提交后超时，已冻结该资源，请回读", evidence)
    verify(c, a, ident, row["resource"], evidence)


def verify(c, a, ident, resource, evidence):
    c.execute(
        "SELECT current_value FROM ops_mock_resource WHERE tenant=%s AND resource=%s", (a.tenant, resource)
    )
    value = c.fetchone()
    require(value, "尚未收到平台回读", 409)
    evidence["actual"] = json.loads(value["current_value"])
    expected, actual = evidence["expected"], evidence["actual"]
    if isinstance(expected, dict):
        evidence["differences"] = [k for k, v in expected.items() if actual.get(k) != v]
    if expected == actual:
        finish(c, a, ident, "SUCCEEDED", "模拟回读与方案一致", evidence)
    else:
        finish(c, a, ident, "PARTIAL", "已上架，部分字段不一致，请核对", evidence)


def reconcile(a, ident, store):
    a.check(store, "approve")
    with db().transaction() as c:
        workspace(c, a, True)
        row = action(c, a, ident, True)
        require(row["store"] == store)
        if row["state"] not in ("UNKNOWN", "VERIFYING"):
            return row
        p = row["payload"]
        resource = digest([store, p["action_type"], p["resource"]])
        if row["state"] == "VERIFYING":
            if p["scenario"] == "refused":
                finish(c, a, ident, "FAILED", "模拟平台异步拒绝", row["verification"])
                return action(c, a, ident)
            result = p["desired"].copy()
            if p["scenario"] == "mismatch":
                result["price"] = float(money(result["price"]) + 1)
            c.execute(
                "INSERT INTO ops_mock_resource VALUES(%s,%s,%s,UTC_TIMESTAMP())",
                (a.tenant, resource, encode(result)),
            )
        verify(c, a, ident, resource, row["verification"])
        return action(c, a, ident)


def tick(tenant=None):
    # All effects are MySQL-local, so rollback also rolls back the mock platform.
    with db().transaction() as c:
        for table in ("ops_action", "ops_task"):
            # Lock the workspace first, in the same order as import and approval.
            c.execute(
                f"SELECT tenant FROM {table} WHERE state='QUEUED' AND (%s IS NULL OR tenant=%s) "
                "ORDER BY created_at LIMIT 1",
                (tenant, tenant),
            )
            candidate = c.fetchone()
            if not candidate:
                continue
            c.execute(
                "SELECT active_batch FROM ops_workspace WHERE tenant=%s FOR UPDATE SKIP LOCKED",
                (candidate["tenant"],),
            )
            ws = c.fetchone()
            if not ws:
                continue
            c.execute(
                f"SELECT * FROM {table} WHERE state='QUEUED' AND tenant=%s ORDER BY created_at "
                "LIMIT 1 FOR UPDATE SKIP LOCKED",
                (candidate["tenant"],),
            )
            row = c.fetchone()
            if not row:
                continue
            try:
                a = access(row["actor"])
                require(a.tenant == row["tenant"], "授权已变化")
                require(ws["active_batch"] == row["batch"], "数据批次已变化")
                if table == "ops_task":
                    execute_task(c, a, row)
                else:
                    execute_mock(c, a, row)
            except Problem as exc:
                if table == "ops_action":
                    c.execute(
                        "UPDATE ops_action SET state='STALE',reason=%s WHERE id=%s", (str(exc), row["id"])
                    )
                else:
                    c.execute("UPDATE ops_task SET state='STALE' WHERE id=%s", (row["id"],))
                c.execute(
                    "INSERT INTO ops_event(tenant,object_id,actor,stage,detail) VALUES(%s,%s,'worker','STALE',%s)",
                    (row["tenant"], row["id"], encode(dict(reason=str(exc)))),
                )
            return True
    return False


def scheduled_inspections():
    """Subscribe selected MOCK workspaces. Reuse the task for an unchanged snapshot."""
    path = os.getenv("OPS_INSPECTIONS_FILE")
    if not path:
        return
    for rule in json.loads(Path(path).read_text(encoding="utf8")):
        try:
            a = access(rule["actor"])
            store, sample = rule["store"], rule["sample"]
            require(store == "S-DE" and sample in ("SIM90", "BASE"))
            inspect(a, dict(store=store, sample=sample, sku=None, start=None, end=None))
        except Problem as exc:
            logging.getLogger(__name__).warning("Skipping inspection (%s)", str(exc))


async def worker(stop):
    from .approval_graph import dispatch

    next_scan = 0
    while not stop.is_set():
        try:
            now = asyncio.get_running_loop().time()
            if now >= next_scan:
                next_scan = now + 300
                await asyncio.to_thread(scheduled_inspections)
            if (
                await asyncio.to_thread(import_next)
                or await asyncio.to_thread(dispatch)
                or await asyncio.to_thread(tick)
            ):
                continue
            delay = 3
        except Exception as exc:
            logging.getLogger(__name__).warning("Operations worker unavailable (%s)", type(exc).__name__)
            delay = 30
        try:
            await asyncio.wait_for(stop.wait(), timeout=delay)
        except TimeoutError:
            pass


def replay_effects(a, ident, store):
    """Explicit D+14 replay for BID-01 only. Persist alongside the verified action."""
    a.check(store, "inspect")
    with db().transaction() as c:
        row = action(c, a, ident, True)
        require(row["store"] == store)
        p = row["payload"]
        require(
            row["state"] == "SUCCEEDED"
            and p["mode"] == "MOCK"
            and p["resource"] == "TG-TEST"
            and money(p["desired"]) == money(".68"),
            "该动作没有匹配的复盘样本",
            409,
        )
        prior = next((e for e in row["events"] if e["stage"] == "EFFECT_REPLAY"), None)
        if prior:
            return prior["detail"]
        # Static, explicitly synthetic outcomes for the isolated exercise, never BASE/SIM90.
        day = row["updated_at"].date().isoformat()
        evidence = p["evidence"]

        def window(offset, units, spend, sales, profit, stock):
            values = dict(
                units=units,
                sales=money("19.99") * units,
                spend=money(spend),
                ad_sales=money(sales),
                profit=money(profit),
                maturity="MATURE",
            )
            summary = summarize([values])
            return dict(
                start=shift(day, offset),
                end=shift(day, offset + 6),
                available=stock,
                **{
                    k: summary[k]
                    for k in ("units", "sales", "spend", "ad_sales", "acos", "tacos", "profit")
                },
            )

        before = window(-7, 28, evidence["spend"], evidence["attributed_sales"], "68.40", 150)
        after = window(1, 22, "36.00", "79.96", "55.60", 128)
        result = dict(
            state="SIMULATED",
            mode="MOCK",
            source="BID-01-D14",
            before=before,
            after=after,
            simulated_as_of=shift(day, 14),
            currency="EUR",
            message="模拟观察期内 ACOS 下降，销量和利润也下降。需核对促销、流量和断货，不能据此推断因果。",
        )
        event(c, a, ident, "EFFECT_REPLAY", **result)
        return result
