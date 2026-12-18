"""Pure calculations shared by imports, dashboards and read-only Agent tools."""

from collections import defaultdict
from datetime import date, timedelta
from decimal import Decimal, ROUND_HALF_UP

from .workbook import AD

CENT = Decimal("0.01")


def money(n):
    return Decimal(str(n)).quantize(CENT, rounding=ROUND_HALF_UP)


def ratio(n, d):
    return round(Decimal(str(n)) / Decimal(str(d)), 6) if n is not None and d else None


def shift(day, delta):
    return (date.fromisoformat(day) + timedelta(days=delta)).isoformat()


def keyed(rows, *keys):
    return {tuple(r[k] for k in keys): r for r in rows}


def allocation_lines(d):
    """Target spend is conserved even for fractional shares."""
    keys = AD.split()
    targets = keyed(d[10], *keys, "date")
    groups = defaultdict(list)
    for r in d[26]:
        groups[tuple(r[k] for k in keys) + (r["report_date"],)].append(r)
    result = []
    for key, rows in groups.items():
        t = targets[key]
        values = [
            t["impressions"],
            t["clicks"],
            money(t["spend_eur"]),
            t["orders_7d"],
            money(t["ad_sales_eur"]),
        ]
        cumulative = Decimal(0)
        previous = [0] * 5
        for r in sorted(rows, key=lambda r: r["sku"]):
            cumulative += Decimal(str(r["allocation_share"]))
            current = [
                money(v * cumulative) if i in (2, 4) else int(v * cumulative) for i, v in enumerate(values)
            ]
            result.append((r, [a - b for a, b in zip(current, previous)]))
            previous = current
    return result


def allocate(d):
    result = defaultdict(list)
    for row, values in allocation_lines(d):
        result[row["sku"], row["report_date"]].append(values)
    return {
        k: dict(
            zip(("impressions", "clicks", "spend", "purchases", "ad_sales"), map(sum, zip(*v))),
            maturity="UNCONFIRMED",
        )
        for k, v in result.items()
    }


def build(d):
    rows = []
    allocations = allocate(d)
    costs = keyed(d[18], "sku", "effective_date")
    fees = keyed(d[20], "sku", "date")
    refunds = defaultdict(Decimal)
    for r in d[17]:
        refunds[r["sku"], r["return_date"]] += money(r["refund_eur"])
    cfg = {r["sku"]: r for r in d[27]}
    ads = keyed(d[29], "sku", "report_date")
    demand = keyed(d[28], "sku", "date")
    as_of = max(r["date"] for r in d[32])
    for sample, sales, stock in (("BASE", 4, 6), ("SIM90", 28, 30)):
        inventory = keyed(d[stock], "sku", "snapshot_date")
        for r in d[sales]:
            sku, day, units = r["sku"], r["date"], r["units_ordered"]
            key = sku, day
            inv = inventory.get(key)
            qty = avg = eta = None
            ad = {}
            financial = {}
            if sample == "BASE":
                gross = money(r["sales_eur"])
                ad = allocations.get(key, {})
                if inv:
                    qty, avg = inv["fulfillable_qty"], inv["avg_daily_units_7d"]
                    eta = min(
                        (x["eta"] for x in d[7] if x["sku"] == sku and x["in_transit_qty"]), default=None
                    )
                fee = fees.get(key)
                cost = costs.get((sku, fee["cost_date"])) if fee else None
                if cost and cost["effective_date"] <= day <= cost["valid_until"] and key in refunds:
                    unit_cost = sum(
                        money(cost[k + "_cost_eur"]) for k in ("purchase", "packaging", "inbound", "duty")
                    )
                    financial = dict(
                        refund=refunds[key],
                        vat=fee["vat_rate"],
                        cogs=unit_cost * units,
                        commission=money(fee["referral_fee_eur"]),
                        fba=money(fee["fba_fee_eur"]),
                        other=money(fee["other_cost_eur"]),
                    )
            else:
                c = cfg[sku]
                gross = units * money(c["price"])
                financial = dict(
                    refund=0,
                    vat=c["vat_rate"],
                    cogs=money(c["unit_cost"]) * units,
                    commission=money(gross * Decimal(str(c["fee_rate"]))),
                    fba=money(c["fba_fee"]) * units,
                    other=money(c["other_cost"]) * units,
                )
                a = ads.get(key)
                if a:
                    mature = a["maturity_status"] == "MATURE" and shift(day, a["attribution_days"]) <= as_of
                    ad = dict(
                        impressions=a["impressions"],
                        clicks=a["clicks"],
                        spend=money(a["spend"]),
                        purchases=a["attributed_purchases"],
                        ad_sales=money(a["ad_sales"]),
                        maturity="MATURE" if mature else "PENDING",
                    )
                if inv:
                    qty = inv["opening_qty"] + inv["received_qty"] - inv["shipped_qty"]
                    eta = inv["eta"]
                    history = [demand.get((sku, shift(day, -i))) for i in range(7)]
                    if all(history):
                        avg = ratio(sum(x["units_ordered"] for x in history), 7)
            net = profit = None
            if financial and ad:
                net = money((gross - financial["refund"]) / (1 + Decimal(str(financial["vat"]))))
                profit = net - ad["spend"] - sum(financial[k] for k in ("cogs", "commission", "fba", "other"))
            rows.append(
                dict(
                    sample=sample,
                    sku=sku,
                    date=day,
                    units=units,
                    sales=gross,
                    sessions=r["sessions"],
                    page_views=r["page_views"],
                    net=net,
                    profit=profit,
                    available=qty,
                    avg=avg,
                    cover=ratio(qty, avg),
                    eta=eta,
                    inbound=inv["inbound_qty"] if inv else None,
                    demand="UNKNOWN" if avg is None else "NO_DEMAND" if not avg else "OK",
                    **financial,
                    **ad
                )
            )
    return sorted(rows, key=lambda r: (r["date"], r["sku"]))


def summarize(rows):
    totals = {}
    for k in (
        "units",
        "sales",
        "sessions",
        "page_views",
        "impressions",
        "clicks",
        "purchases",
        "spend",
        "ad_sales",
        "net",
        "profit",
        "refund",
        "cogs",
        "commission",
        "fba",
        "other",
    ):
        values = [r.get(k) for r in rows]
        totals[k] = sum((Decimal(str(v)) for v in values)) if values and None not in values else None
    for k, a, b in (
        ("acos", "spend", "ad_sales"),
        ("tacos", "spend", "sales"),
        ("roas", "ad_sales", "spend"),
        ("margin", "profit", "net"),
        ("conversion", "units", "sessions"),
        ("ctr", "clicks", "impressions"),
        ("cpc", "spend", "clicks"),
        ("cvr", "purchases", "clicks"),
    ):
        totals[k] = ratio(totals[a], totals[b])
    totals["acos_state"] = (
        "UNKNOWN" if totals["ad_sales"] is None else "NO_SALES" if not totals["ad_sales"] else "OBSERVED"
    )
    totals["pending"] = sum(r.get("maturity") != "MATURE" for r in rows)
    return totals


def grouped(rows, key):
    groups = defaultdict(list)
    for r in rows:
        groups[r[key]].append(r)
    return groups


def report(rows, start, end, skus, rules):
    selected = [r for r in rows if r["sku"] in skus and start <= r["date"] <= end]
    days = (date.fromisoformat(end) - date.fromisoformat(start)).days + 1
    daily = [
        {"date": k, "complete": len(v) == len(skus), **summarize(v)}
        for k, v in grouped(selected, "date").items()
    ]
    products = []
    for sku in sorted(skus):
        history = [r for r in rows if r["sku"] == sku and r["date"] <= end]
        period = [r for r in history if r["date"] >= start]
        latest = history[-1] if history and history[-1]["date"] == end else {}
        stock = {k: latest.get(k) for k in ("available", "avg", "cover", "eta", "inbound", "demand")}
        totals = summarize(period)
        current = [r for r in history if shift(end, -6) <= r["date"]]
        previous = [r for r in history if shift(end, -13) <= r["date"] < shift(end, -6)]
        comparison = {}
        if len(current) == len(previous) == 7:
            for k in ("units", "sessions"):
                a, b = sum(r[k] for r in previous), sum(r[k] for r in current)
                comparison[k] = dict(previous=a, current=b, change=ratio(b - a, a))
        mature = [r for r in history if r.get("maturity") == "MATURE"][-7:]
        if (
            len(mature) != 7
            or shift(mature[0]["date"], 6) != mature[-1]["date"]
            or shift(mature[-1]["date"], 7) < end
        ):
            mature = []
        window = (
            dict(start=mature[0]["date"], end=mature[-1]["date"], **summarize(mature)) if mature else None
        )
        rule = rules.get(sku, {})
        alerts = []

        def alert(code, message):
            alerts.append(dict(code=code, message=message, sku=sku))

        if len(period) == days and totals["profit"] is None:
            alert("COST", "缺少成本、退款或分摊数据，无法估算利润，暂缓扩量")
        if len(period) != days:
            alert("DATA", "销售覆盖不完整，未补零")
        if comparison:
            if comparison["units"]["previous"] >= 20 and (comparison["units"]["change"] or 0) <= Decimal(
                "-.30"
            ):
                alert("SALE-01", "近七天销量下降至少 30%，请核对促销和断货")
            if (comparison["sessions"]["change"] or 0) <= Decimal("-.20"):
                alert("TRAFFIC-01", "近七天访问量下降至少 20%，流量来源待核实")
        cover = stock["cover"]
        if cover is not None:
            if cover < 7 or (
                stock["eta"] and (date.fromisoformat(stock["eta"]) - date.fromisoformat(end)).days > cover
            ):
                alert("INV-02", "紧急核对到仓日期和补货计划，暂缓扩量")
            elif cover < rule.get("min_stock_days", 14):
                alert("INV-01", "可售天数不足，请核对在途")
        if (
            len(period) == days
            and totals["margin"] is not None
            and totals["margin"] < Decimal(str(rule.get("min_profit_margin", 0.25)))
        ):
            alert("PROFIT-01", "贡献利润率低于目标，请核对成本、退款和投放")
        target = Decimal(str(rule.get("max_acos", 0.25)))
        if (
            len(period) == days
            and window
            and window["clicks"] >= rule.get("min_clicks", 30)
            and window["spend"] >= 10
        ):
            if not window["ad_sales"]:
                alert("ADS-02", "成熟窗口有花费无归因销售，人工检查相关性")
            elif window["acos"] > target:
                alert("ADS-01", "最近完整成熟七天 ACOS 超标，请核对竞价及库存")
        elif totals["pending"] and (totals["acos"] or 0) > target:
            alert("ADS-OBS", "广告效率疑似偏低，归因或样本不足，仅观察")
        products.append(
            dict(
                sku=sku,
                days=len(period),
                comparison=comparison,
                stock=stock,
                mature=window,
                alerts=alerts,
                **totals
            )
        )
    return dict(
        start=start,
        end=end,
        currency="EUR",
        mode="MOCK",
        basis="MOCK_ESTIMATE",
        coverage="COMPLETE" if len(selected) == days * len(skus) else "PARTIAL",
        expected=days * len(skus),
        observed=len(selected),
        daily=daily,
        products=products,
        totals=summarize(selected),
        alerts=[a for p in products for a in p["alerts"]],
    )
