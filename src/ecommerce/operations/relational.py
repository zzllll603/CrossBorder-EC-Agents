"""Chapter 5 mappings. Identifiers in SQL are compile-time schema identifiers."""

from collections import defaultdict
from datetime import datetime, timezone
from decimal import Decimal
import json
from zoneinfo import ZoneInfo

from . import workbook, metrics

TABLES = (
    "",
    "store_marketplace",
    "product_sku",
    "listing_snapshot",
    "sales_traffic_daily",
    "order_item",
    "inventory_snapshot",
    "replenishment_order",
    "ad_campaign",
    "ad_group_product",
    "ad_target_daily",
    "ad_search_term_daily",
    "search_query_weekly",
    "market_keyword_snapshot",
    "keyword_rank_snapshot",
    "competitor_snapshot",
    "review_topic_snapshot",
    "return_item",
    "sku_cost",
    "financial_transaction",
    "profit_daily",
    "operation_rule",
    "promotion_event",
    "agent_task_audit",
    "own_offer_snapshot",
    "data_sync_log",
    "ad_product_daily",
)
ALIASES = {
    "date": "business_date",
    "sales_eur": "sales_amount",
    "orders_7d": "attributed_purchases",
    "ad_sales_eur": "attributed_sales",
    "buy_box_pct": "featured_offer_pct",
}


# Only fields with observed source values are copied. Derived values are filled by the common metric service.
def col(i, k):
    if k == "date" and i in (10, 11):
        return "report_date"
    return ALIASES.get(k, k.removesuffix("_eur"))


def fields(i):
    return workbook.SCHEMA[workbook.SHEETS[i]]


def insert_rows(c, table, rows):
    if not rows:
        return
    keys = sorted(set().union(*(r.keys() for r in rows)))
    names = ",".join(f"`{k}`" for k in keys)
    c.executemany(
        f"INSERT INTO {table} ({names}) VALUES (" + ",".join(["%s"] * len(keys)) + ")",
        [tuple(r.get(k) for k in keys) for r in rows],
    )


def dimension(c, table, row, update):
    cols = list(row)
    c.execute(
        f"INSERT INTO {table} ("
        + ",".join(cols)
        + ") VALUES ("
        + ",".join(["%s"] * len(cols))
        + ") ON DUPLICATE KEY UPDATE id=LAST_INSERT_ID(id)"
        + "".join(f",{k}=VALUES({k})" for k in update),
        tuple(row.values()),
    )
    return c.lastrowid


def materialize(c, tenant, batch, d, daily):
    c.execute("INSERT INTO tenant(id) VALUES(%s) ON DUPLICATE KEY UPDATE id=id", (tenant,))
    stores, products, masters = {}, {}, {}
    catalogs = {r["sku"]: r for r in d[2]}
    sites = {r["store_code"]: r for r in d[1]}
    for r in d[33]:
        sites.setdefault(r["store_code"], r)
    for code, r in sites.items():
        site = next((s for s in d[1] if s["marketplace"] == r["marketplace"]), {})
        stores[code] = dimension(
            c,
            "store_marketplace",
            dict(
                tenant_id=tenant,
                store_code=code,
                platform=r["platform"],
                seller_id=r["seller_id"],
                marketplace=r["marketplace"],
                marketplace_id=r.get("marketplace_id")
                or (
                    site.get("marketplace_id")
                    if r["platform"] == "amazon"
                    else r["platform"] + "/" + r["marketplace"]
                ),
                currency=site.get("currency", "CNY"),
                timezone=site.get("timezone", "Asia/Shanghai"),
                status=r.get("status", "MAPPING_ONLY"),
            ),
            ["currency", "timezone", "status"],
        )
    for r in d[33]:
        code, sku, ref = r["store_code"], r["seller_sku"], r["product_ref"]
        base = catalogs.get(sku, {}) if r["sample_set"] == "BASE" else {}
        spec = next((s for s in d[34] if s["product_ref"] == ref), {})
        if ref not in masters:
            masters[ref] = dimension(
                c,
                "master_product",
                dict(
                    tenant_id=tenant,
                    product_ref=ref,
                    name=base.get("product_name") or spec.get("title") or ref,
                    status=base.get("spec_status", "MAPPED"),
                ),
                ["name", "status"],
            )
        row = dict(
            tenant_id=tenant,
            store_id=stores[code],
            master_product_id=masters[ref],
            sku=sku,
            platform_item_id=r["platform_item_id"],
            asin=r["platform_item_id"] if r["platform"] == "amazon" else None,
            parent_asin=base.get("parent_asin"),
            product_name=base.get("product_name") or spec.get("title") or sku,
            category=base.get("category"),
            fulfillment=r["fulfillment"],
            status=r["listing_state"],
        )
        products[code, sku] = dimension(
            c, "product_sku", row, [k for k in row if k not in ("tenant_id", "store_id", "sku")]
        )
        insert_rows(
            c,
            "product_batch_mapping",
            [dict(batch_id=batch, product_id=products[code, sku], sample_set=r["sample_set"])],
        )
    for r in d[34]:
        insert_rows(
            c,
            "product_spec",
            [
                dict(
                    batch_id=batch,
                    master_product_id=masters[r["product_ref"]],
                    version=batch,
                    attribute_json=json.dumps(r, ensure_ascii=False),
                    verification_status="MOCK",
                )
            ],
        )
    staged = defaultdict(list)

    def add(i, r, sample="BASE", **derived):
        code = r.get("store_id", "S-DE")
        row = {col(i, k): r[k] for k in fields(i) if k in r and k not in ("store_id", "mode", "sample_set")}
        for k in ("purchase_date", "updated_at", "synced_at", "trigger_at"):
            if row.get(k):
                local = datetime.fromisoformat(str(row[k]))
                if not local.tzinfo:
                    local = local.replace(tzinfo=ZoneInfo(sites[code]["timezone"]))
                row[k] = local.astimezone(timezone.utc).replace(tzinfo=None)
        row.update(
            tenant_id=tenant,
            batch_id=batch,
            store_id=stores[code],
            mode="MOCK",
            sample_set=sample,
            product_id=products.get((code, r.get("sku"))),
            source_row=r.get("_row"),
        )
        row.setdefault("source_system", "WORKBOOK_V2")
        row.setdefault("sync_id", batch)
        row.update(derived)
        staged[TABLES[i]].append(row)

    computed = {(r["sample"], r["sku"], r["date"]): r for r in daily}
    shares = {r["_row"]: v for r, v in metrics.allocation_lines(d)}
    for i in range(3, 27):
        for r in d[i]:
            extra = {}
            if i == 4:
                extra.update(quality_status=r["coverage"])
            if i == 20:
                continue
            if i == 6:
                f = computed.get(("BASE", r["sku"], r["snapshot_date"]), {})
                extra.update(days_of_cover=f.get("cover"), demand_status=f.get("demand"), eta=f.get("eta"))
            if i == 26:
                t = next(
                    x
                    for x in d[10]
                    if x["date"] == r["report_date"] and all(x[k] == r[k] for k in workbook.AD.split())
                )
                imp, click, spend, orders, sales = shares[r["_row"]]
                extra.update(
                    spend=t["spend_eur"],
                    ad_spend=spend,
                    clicks=click,
                    impressions=imp,
                    attributed_purchases=orders,
                    attributed_sales=sales,
                    maturity_status=t["maturity_status"],
                )
            add(i, r, **extra)
    for sample, configs in (("BASE", d[8]), ("SIM90", d[27])):
        common = dict(batch_id=batch, sample_set=sample, store_id=stores["S-DE"])
        profiles = {r["profile_id"]: r for r in configs}
        insert_rows(
            c,
            "ad_profile",
            [
                dict(
                    common,
                    profile_id=k,
                    currency=r["currency"],
                    timezone=r.get("report_timezone", sites["S-DE"]["timezone"]),
                )
                for k, r in profiles.items()
            ],
        )
        groups = {
            tuple(r[k] for k in ("profile_id", "campaign_id", "ad_group_id")): r
            for r in (d[9] if sample == "BASE" else configs)
        }
        insert_rows(
            c,
            "ad_group",
            [
                dict(
                    common,
                    profile_id=k[0],
                    campaign_id=k[1],
                    ad_group_id=k[2],
                    default_bid=r.get("default_bid_eur"),
                    state=r.get("status"),
                )
                for k, r in groups.items()
            ],
        )
        targets = {tuple(r[k] for k in workbook.AD.split()) for r in (d[10] if sample == "BASE" else configs)}
        insert_rows(
            c,
            "ad_target",
            [dict(common, **dict(zip(workbook.AD.split(), k)), mapping_state="UNRESOLVED") for k in targets],
        )
    for r in d[27]:
        add(
            18,
            r,
            "SIM90",
            effective_date=r["valid_from"],
            valid_until=r["valid_until"],
            cost_version="V2",
            landed_cost=r["unit_cost"],
        )
        add(9, r, "SIM90", mapping_state="SINGLE_SKU_MOCK")
    for r in d[29]:
        add(
            26,
            r,
            "SIM90",
            allocation_share=1,
            allocation_basis="SAME_SKU",
            spend=r["spend"],
            ad_spend=r["spend"],
            impressions=r["impressions"],
            clicks=r["clicks"],
            attributed_purchases=r["attributed_purchases"],
            attributed_sales=r["ad_sales"],
            maturity_status=computed.get(("SIM90", r["sku"], r["report_date"]), {}).get(
                "maturity", "PENDING"
            ),
        )
    fee_by_day = {(r["sku"], r["date"]): r for r in d[20]}
    for r in d[28]:
        f = computed["SIM90", r["sku"], r["date"]]
        add(4, r, "SIM90", granularity="SKU", sales_amount=f["sales"], quality_status="COMPLETE")
    for r in d[29] + d[37]:
        add(
            10,
            r,
            r["sample_set"],
            report_date=r["report_date"],
            spend=r["spend"],
            attributed_purchases=r["attributed_purchases"],
            attributed_sales=r["ad_sales"],
            currency="EUR",
            source_updated_at=r.get("observed_date"),
            source_record_id=str(r.get("revision", 1)),
        )
    insert_rows(
        c,
        "attribution_revision",
        [
            dict(
                {k: v for k, v in r.items() if k not in ("sku", "_row", "store_id")},
                batch_id=batch,
                store_id=stores[r["store_id"]],
                product_id=products[r["store_id"], r["sku"]],
                currency="EUR",
            )
            for r in d[37]
        ],
    )
    # Retain the latest revision in the fact table for aggregation.
    target_rows = staged["ad_target_daily"]
    replay = {}
    for r in target_rows:
        if r["sample_set"] == "REPLAY":
            k = tuple(
                r[col] for col in (*workbook.AD.split(), "report_date", "attribution_days", "report_scope")
            )
            if k not in replay or int(r["source_record_id"]) > int(replay[k]["source_record_id"]):
                replay[k] = r
    staged["ad_target_daily"] = [r for r in target_rows if r["sample_set"] != "REPLAY"] + list(
        replay.values()
    )
    for r in d[30]:
        f = computed.get(("SIM90", r["sku"], r["snapshot_date"]), {})
        add(
            6,
            r,
            "SIM90",
            fulfillable_qty=r["opening_qty"] + r["received_qty"] - r["shipped_qty"],
            avg_daily_units_7d=f.get("avg"),
            days_of_cover=f.get("cover"),
            demand_status=f.get("demand"),
            eta=r["eta"],
            opening_qty=r["opening_qty"],
            received_qty=r["received_qty"],
            shipped_qty=r["shipped_qty"],
        )
    for f in daily:
        add(
            20,
            (
                fee_by_day.get((f["sku"], f["date"]), {})
                if f["sample"] == "BASE" and (f["sku"], f["date"]) in fee_by_day
                else dict(
                    sku=f["sku"],
                    date=f["date"],
                    currency="EUR",
                    accounting_basis="MOCK_ESTIMATE",
                    calc_version="V2",
                )
            ),
            f["sample"],
            units_ordered=f["units"],
            sales_amount=f["sales"],
            profit=f["profit"],
            net_sales=f["net"],
            cogs=f.get("cogs"),
            vat_rate=f.get("vat"),
            refund=f.get("refund"),
            referral_fee=f.get("commission"),
            fba_fee=f.get("fba"),
            ad_spend=f.get("spend"),
            other_cost=f.get("other"),
            profit_margin=metrics.ratio(f["profit"], f["net"]),
            tacos=metrics.ratio(f.get("spend"), f["sales"]),
        )
    for row in staged["sales_traffic_daily"]:
        row["unit_session_rate"] = metrics.ratio(row["units_ordered"], row["sessions"])
    for table in ("ad_target_daily", "ad_search_term_daily"):
        for row in staged[table]:
            row["acos"] = metrics.ratio(row["spend"], row["attributed_sales"])
            row["acos_state"] = "NO_SALES" if not row["attributed_sales"] else "OBSERVED"
            if table == "ad_target_daily":
                row["cpc"] = metrics.ratio(row["spend"], row.get("clicks"))
                row["ctr"] = metrics.ratio(row.get("clicks"), row.get("impressions"))
                row["cvr"] = metrics.ratio(row["attributed_purchases"], row.get("clicks"))
                row["roas"] = metrics.ratio(row["attributed_sales"], row["spend"])
    for row in staged["search_query_weekly"]:
        row["purchase_share"] = metrics.ratio(row["asin_purchases"], row["total_purchases"])
    for row in staged["market_keyword_snapshot"]:
        row["competition_ratio"] = metrics.ratio(row["competition_index"], row["index_base"])
    for row in staged["financial_transaction"]:
        row["net_amount"] = sum(
            Decimal(str(row[k])) for k in ("principal", "referral_fee", "fba_fee", "tax_withheld")
        )
    for row in staged["sku_cost"]:
        if row["sample_set"] == "BASE":
            row["landed_cost"] = sum(
                Decimal(str(row[k])) for k in ("purchase_cost", "packaging_cost", "inbound_cost", "duty_cost")
            )
    for table, rows in staged.items():
        insert_rows(c, table, rows)
    for sample, dates, skus in (("BASE", d[4], d[2]), ("SIM90", d[32], d[27])):
        insert_rows(
            c,
            "dataset_coverage",
            [
                dict(
                    batch_id=batch,
                    sample_set=sample,
                    start_date=min(r["date"] for r in dates),
                    end_date=max(r["date"] for r in dates),
                    sku_count=len(skus),
                )
            ],
        )


def daily_rows(c, tenant, batch, store, sample):
    c.execute(
        """
        SELECT s.sample_set sample,p.sku,s.business_date date,s.units_ordered units,s.sessions,s.page_views,
               s.sales_amount sales,f.net_sales net,f.profit,f.refund,f.cogs,f.referral_fee commission,
               f.fba_fee fba,f.other_cost other,f.vat_rate vat,
               i.fulfillable_qty available,i.avg_daily_units_7d avg,i.days_of_cover cover,
               i.eta,i.inbound_qty inbound,i.demand_status demand,
               a.spend,a.clicks,a.impressions,a.ad_sales,a.purchases,a.maturity
        FROM sales_traffic_daily s JOIN product_sku p ON s.product_id=p.id
        JOIN store_marketplace st ON s.store_id=st.id
        LEFT JOIN profit_daily f ON f.product_id=s.product_id AND f.business_date=s.business_date
          AND f.batch_id=s.batch_id AND f.sample_set=s.sample_set AND f.calc_version='V2'
          AND f.accounting_basis='MOCK_ESTIMATE'
        LEFT JOIN inventory_snapshot i ON i.product_id=s.product_id AND i.snapshot_date=s.business_date
          AND i.batch_id=s.batch_id AND i.sample_set=s.sample_set AND i.scope_key='DE-FBA'
        LEFT JOIN (SELECT product_id,report_date,SUM(ad_spend) spend,SUM(clicks) clicks,
              SUM(impressions) impressions,SUM(attributed_sales) ad_sales,SUM(attributed_purchases) purchases,
              CASE WHEN COUNT(*)=SUM(maturity_status='MATURE') THEN 'MATURE'
                   WHEN SUM(maturity_status='PENDING')>0 THEN 'PENDING' ELSE 'UNCONFIRMED' END maturity FROM ad_product_daily
              WHERE tenant_id=%s AND batch_id=%s AND sample_set=%s GROUP BY product_id,report_date) a
          ON a.product_id=s.product_id AND s.business_date=a.report_date
        WHERE s.tenant_id=%s AND s.batch_id=%s AND s.sample_set=%s AND st.store_code=%s
        ORDER BY s.business_date,p.sku
    """,
        (tenant, batch, sample, tenant, batch, sample, store),
    )
    rows = c.fetchall()
    for r in rows:
        r["date"] = r["date"].isoformat()
        if r["eta"]:
            r["eta"] = r["eta"].isoformat()
    return rows


def details(c, tenant, batch, store, i, offset, limit):
    sample = "REPLAY" if i == 37 else "BASE"
    table = TABLES[10 if i == 37 else i]
    cols = []
    for k, t in fields(i).items():
        if t == "f" and (i,k) not in {(19,"net_amount_eur"),(12,"purchase_share"),(13,"competition_ratio")}:
            continue
        if k == "store_id":
            expr = "s.store_code"
        elif i == 37 and k == "sku":
            expr = "p.sku"
        elif i == 37 and k == "revision":
            expr = "CAST(f.source_record_id AS UNSIGNED)"
        elif i == 37 and k == "ad_sales":
            expr = "f.attributed_sales"
        elif i == 37 and k == "observed_date":
            expr = "DATE(f.source_updated_at)"
        else:
            expr = "f.`" + col(i, k) + "`"
        cols.append(expr + " AS `" + k + "`")
    c.execute(
        "SELECT "
        + ",".join(cols)
        + f" FROM {table} f JOIN store_marketplace s ON f.store_id=s.id LEFT JOIN product_sku p ON p.id=f.product_id "
        "WHERE f.tenant_id=%s AND f.batch_id=%s AND f.sample_set=%s AND s.store_code=%s "
        "ORDER BY f.source_row LIMIT %s OFFSET %s",
        (tenant, batch, sample, store, limit, offset),
    )
    return c.fetchall()
