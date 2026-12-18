"""Repeatable Chapter 5 shadow import. Never creates executable jobs or rewrites source records."""

from collections import Counter
from datetime import datetime, timezone
from hashlib import sha256
import json
from zoneinfo import ZoneInfo

from pymongo import MongoClient

from . import service as ops
from .relational import dimension
from ...api_view.web_config import MONGODB_URI, MONGODB_DB_NAME
from ...amazon_simulator.models import MARKETPLACE_IDS
from ..catalog import MARKETS

ZONES = {
    "CN": "Asia/Shanghai",
    "DE": "Europe/Berlin",
    "UK": "Europe/London",
    "US": "America/Los_Angeles",
    "FR": "Europe/Paris",
    "IT": "Europe/Rome",
    "ES": "Europe/Madrid",
}


def encoded(value):
    return json.dumps(value, default=str, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def checksum(value):
    return sha256(encoded(value).encode()).hexdigest()


def remember(c, tenant, collection, key, data, target, status, updated=None):
    c.execute(
        "INSERT INTO legacy_identity_map (tenant_id,source_collection,source_key,source_hash,target_key,"
        "mapping_status,source_updated_at) VALUES(%s,%s,%s,%s,%s,%s,%s) ON DUPLICATE KEY UPDATE "
        "source_hash=VALUES(source_hash),target_key=VALUES(target_key),mapping_status=VALUES(mapping_status),"
        "source_updated_at=VALUES(source_updated_at),checked_at=UTC_TIMESTAMP(6)",
        (tenant, collection, key, checksum(data), target, status, updated),
    )


def prepare_account(c, actor):
    a = ops.access(actor)
    ops.workspace(c, a, True)
    c.execute("INSERT INTO tenant(id) VALUES(%s) ON DUPLICATE KEY UPDATE id=id", (a.tenant,))
    c.execute(
        "INSERT INTO app_user(id,identity_ref) VALUES(%s,%s) ON DUPLICATE KEY UPDATE id=id",
        (actor, "mongodb:auth_accounts/" + actor),
    )
    c.execute("DELETE FROM user_tenant_role WHERE tenant_id=%s AND user_id=%s", (a.tenant, actor))
    c.executemany(
        "INSERT INTO user_tenant_role(tenant_id,user_id,role_name,scope_json) VALUES (%s,%s,%s,%s)",
        [(a.tenant, actor, role, encoded(sorted(a.stores))) for role in sorted(a.roles)],
    )
    return a


def observed(value, zone):
    instant = datetime.fromisoformat(str(value))
    if instant.tzinfo is None:
        instant = instant.replace(tzinfo=ZoneInfo(zone))
    return instant.astimezone(timezone.utc).replace(tzinfo=None)


def migrate_account(c, m, actor, counts):
    a = prepare_account(c, actor)
    ids = {}
    stores = {}
    by_user = {"user_id": actor}
    records = list(m.ec_sim_amazon_products.find(by_user))
    duplicates = Counter((r["marketplace"], r["data"]["sku"]) for r in records)
    for name in (
        "ec_sim_amazon_products",
        "ec_sim_amazon_keywords",
        "ec_listings",
        "ec_operations_tasks",
        "ec_publications",
    ):
        for row in records if name == "ec_sim_amazon_products" else m[name].find(by_user):
            key = str(row["_id"])
            market = row.get("marketplace") or row.get("request", {}).get("marketplace")
            data = row.get("data", row)
            target = None
            status = "SOURCE_REFERENCE"
            if name in ("ec_sim_amazon_products", "ec_sim_amazon_keywords") and market in MARKETS:
                if market not in stores:
                    code = "legacy-" + ops.digest(actor)[:12] + "-" + market
                    stores[market] = dimension(
                        c,
                        "store_marketplace",
                        dict(
                            tenant_id=a.tenant,
                            platform="local" if market == "CN" else "amazon",
                            store_code=code,
                            seller_id="legacy-" + actor,
                            marketplace_id=MARKETPLACE_IDS.get(market) or "local/CN",
                            marketplace=market,
                            currency=MARKETS[market]["currency"],
                            timezone=ZONES[market],
                            status="MOCK",
                        ),
                        [],
                    )
                store = stores[market]
                if name == "ec_sim_amazon_products" and duplicates[market, data["sku"]] == 1:
                    ref = "legacy-" + checksum([actor, market, key])
                    master = dimension(
                        c,
                        "master_product",
                        dict(tenant_id=a.tenant, product_ref=ref, name=data["title"], status="MOCK"),
                        ["name"],
                    )
                    pid = dimension(
                        c,
                        "product_sku",
                        dict(
                            tenant_id=a.tenant,
                            store_id=store,
                            sku=data["sku"],
                            master_product_id=master,
                            platform_item_id=data["asin"],
                            asin=data["asin"] if market != "CN" else None,
                            parent_asin=data.get("parent_asin"),
                            product_name=data["title"],
                            category=data["product_type"],
                            status="MOCK",
                        ),
                        ["platform_item_id", "asin", "parent_asin", "product_name", "category"],
                    )
                    spec = {k: v for k, v in data.items() if k != "snapshots"}
                    c.execute(
                        "INSERT INTO product_spec(master_product_id,version,attribute_json,verification_status) "
                        "VALUES(%s,%s,%s,'MOCK') ON DUPLICATE KEY UPDATE version=version",
                        (master, checksum(spec), encoded(spec)),
                    )
                    for offer in data["snapshots"]:
                        c.execute(
                            "INSERT INTO channel_offer VALUES(%s,%s,%s,%s,%s,%s,%s,'MOCK') ON DUPLICATE KEY UPDATE "
                            "price=VALUES(price),stock=VALUES(stock),source_version=VALUES(source_version),offer_json=VALUES(offer_json)",
                            (
                                pid,
                                observed(offer["captured_at"], ZONES[market]),
                                MARKETS[market]["currency"],
                                offer["price"],
                                offer["stock"],
                                encoded(offer),
                                str(row["revision"]),
                            ),
                        )
                    ids[market, data["sku"]] = pid
                    target, status = str(pid), "SHADOW"
                elif name == "ec_sim_amazon_keywords":
                    for point in data["metrics"]:
                        c.execute(
                            "INSERT INTO market_keyword_observation VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,'MOCK') "
                            "ON DUPLICATE KEY UPDATE keyword=VALUES(keyword),asin=VALUES(asin),"
                            "search_volume=VALUES(search_volume),sponsored_cpc=VALUES(sponsored_cpc),metrics_json=VALUES(metrics_json)",
                            (
                                store,
                                key,
                                observed(point["captured_at"], ZONES[market]),
                                data["keyword"],
                                data.get("asin"),
                                point.get("search_volume"),
                                point.get("sponsored_cpc"),
                                MARKETS[market]["currency"],
                                encoded(point),
                            ),
                        )
                    target, status = key, "SHADOW"
                else:
                    status = "AMBIGUOUS_SKU"
            if name == "ec_listings":
                pid = ids.get((market, row.get("sku")))
                if pid:
                    target = ops.digest([actor, key])
                    c.execute(
                        "INSERT INTO listing_draft(draft_id,product_id,platform,content_json,spec_version,policy_version,"
                        "parent_id,content_hash,review_status) VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s) ON DUPLICATE KEY UPDATE "
                        "content_json=VALUES(content_json),review_status=VALUES(review_status),content_hash=VALUES(content_hash)",
                        (
                            target,
                            pid,
                            "local" if market == "CN" else "amazon",
                            encoded(row["content"]),
                            None,
                            (row.get("policy") or {}).get("id"),
                            (
                                ops.digest([actor, row["previous_draft_id"]])
                                if row.get("previous_draft_id")
                                else None
                            ),
                            checksum(row["content"]),
                            row["status"],
                        ),
                    )
                    status = "SHADOW"
                else:
                    status = "UNRESOLVED_SKU"
            remember(c, a.tenant, name, key, row, target, status, row.get("updated_at"))
            counts[name + "/" + status] += 1
    # Site-scoped RAG catalog keys carry the original actor digest. Preserve ambiguous old keys.
    c.execute(
        "SELECT tenant,sku,facts FROM rag_products WHERE tenant=%s OR " "tenant LIKE %s",
        (actor, "market:%:" + sha256(actor.encode()).hexdigest()),
    )
    for row in c.fetchall():
        prefix = row["tenant"].split(":")
        site = prefix[1] if len(prefix) == 3 else None
        pid = ids.get((site, row["sku"]))
        remember(
            c,
            a.tenant,
            "rag_products",
            checksum([row["tenant"], row["sku"]]),
            row,
            str(pid) if pid else None,
            "LINKED" if pid else "UNRESOLVED_SCOPE",
        )
        counts["rag_products/" + ("LINKED" if pid else "UNRESOLVED_SCOPE")] += 1
    return a


def run():
    counts = Counter()
    with MongoClient(MONGODB_URI, serverSelectionTimeoutMS=5000) as mongo:
        m = mongo[MONGODB_DB_NAME]
        actors = set(m.auth_accounts.distinct("user_id"))
        for name in (
            "ec_sim_amazon_products",
            "ec_sim_amazon_keywords",
            "ec_listings",
            "ec_operations_tasks",
            "ec_publications",
        ):
            actors.update(m[name].distinct("user_id"))
        for actor in sorted(actors):
            with ops.db().transaction() as c:
                migrate_account(c, m, actor, counts)
    return dict(counts)


if __name__ == "__main__":
    print(json.dumps(run(), ensure_ascii=False, indent=2))
