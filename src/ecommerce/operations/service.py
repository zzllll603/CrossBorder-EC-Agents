"""MySQL snapshots. Only the active pointer is mutable during import."""

import json
import os
from dataclasses import dataclass
from datetime import date
from functools import lru_cache
from hashlib import sha256
from pathlib import Path
from uuid import uuid4
from pymysql.err import DataError, IntegrityError

from ..rag.metadata import Metadata, Settings
from . import metrics, workbook, relational, rules as inspection_rules
from .migrate import install

STORES = {"S-DE", "S-UK", "S-FR", "S-ES", "S-IT", "S-DE-B", "T-DE", "L-CN"}
FINANCIAL_FIELDS = ("net", "refund", "cogs", "commission", "fba", "other", "vat", "profit", "margin")


class Problem(Exception):
    def __init__(self, message="资源不可用", status=404):
        super().__init__(message)
        self.status = status


def require(value, message="资源不可用", status=404):
    if not value:
        raise Problem(message, status)


def encode(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, default=float, separators=(",", ":"))


def digest(value):
    return sha256(encode(value).encode()).hexdigest()


@dataclass(frozen=True)
class Access:
    actor: str
    tenant: str
    stores: frozenset
    roles: frozenset

    def check(self, store, role="read"):
        require(store in self.stores and role in self.roles)


def access(actor):
    require(actor and actor not in ("anonymous", "guest", "default_user"), "请先登录", 401)
    path = os.getenv("OPS_ACCESS_FILE")
    if not path:
        return Access(
            actor,
            digest(["private", actor]),
            frozenset(STORES),
            frozenset(
                [
                    "read",
                    "import",
                    "inspect",
                    "propose",
                    "approve",
                    "agent",
                    "manage_rules",
                    "manage_knowledge",
                    "finance",
                ]
            ),
        )
    try:
        item = json.loads(Path(path).read_text(encoding="utf8"))[actor]
        require(isinstance(item["tenant"], str) and item["tenant"].strip())
        require(isinstance(item["stores"], list) and isinstance(item["roles"], list))
        return Access(
            actor,
            digest(["org", item["tenant"]]),
            frozenset(item["stores"]) & STORES,
            frozenset(item["roles"]),
        )
    except (OSError, ValueError, TypeError, KeyError):
        raise Problem("没有经营工作台访问权限", 403) from None


@lru_cache(maxsize=1)
def db():
    database = Metadata(Settings.load())
    with database.transaction() as c:
        for stmt in Path(__file__).with_name("schema.sql").read_text(encoding="utf8").split(";"):
            if stmt.strip():
                c.execute(stmt)
    install(database)
    return database


def event(c, a, object_id, stage, **detail):
    c.execute(
        "INSERT INTO ops_event (tenant,object_id,actor,stage,detail) VALUES(%s,%s,%s,%s,%s)",
        (a.tenant, object_id, a.actor, stage, encode(detail)),
    )


def events(c, a, object_id, after=0):
    c.execute(
        "SELECT seq,actor,stage,detail,created_at FROM ops_event WHERE tenant=%s AND object_id=%s "
        "AND seq>%s ORDER BY seq LIMIT 100",
        (a.tenant, object_id, after),
    )
    return [dict(r, detail=json.loads(r["detail"])) for r in c.fetchall()]


def workspace(c, a, lock=False):
    if lock:
        c.execute(
            "INSERT INTO ops_workspace(tenant) VALUES(%s) ON DUPLICATE KEY UPDATE tenant=tenant",
            (a.tenant,),
        )
    c.execute("SELECT * FROM ops_workspace WHERE tenant=%s" + (" FOR UPDATE" if lock else ""), (a.tenant,))
    return c.fetchone() or {"version": 0, "active_batch": None}


def source(c, a, batch, *sheets):
    # Limit reads to the requested sections of the immutable import.
    if sheets:
        fields = ",".join("%s,JSON_EXTRACT(source_rows,%s)" for _ in sheets)
        args = [v for i in sheets for v in (str(i), f'$."{i}"')]
        c.execute(
            f"SELECT JSON_OBJECT({fields}) AS source_rows FROM ops_batch WHERE tenant=%s AND id=%s",
            (*args, a.tenant, batch),
        )
    else:
        c.execute("SELECT source_rows FROM ops_batch WHERE tenant=%s AND id=%s", (a.tenant, batch))
    row = c.fetchone()
    require(row and row["source_rows"], "请先预检并导入 V2 工作簿", 409)
    return {int(k): v for k, v in json.loads(row["source_rows"]).items()}


def importer(a):
    require(a.stores == STORES and "import" in a.roles, "完整工作簿需要所有模拟店铺的导入权限", 403)


def preflight(a, raw):
    importer(a)
    checksum = sha256(raw).hexdigest()
    try:
        data, errors = workbook.parse(raw)
        if not errors:
            metrics.build(data)
    except Exception as exc:
        raise Problem("无法读取 V2 工作簿，请检查文件格式、大小和字段类型", 422) from exc
    info = dict(
        errors=errors,
        counts={workbook.SHEETS[i]: len(rows) for i, rows in data.items()},
        base_rows=sum(len(data[i]) for i in range(1, 26)),
        ambiguous_skus=sorted(k for k, v in metrics.grouped(data[33], "seller_sku").items() if len(v) > 1),
    )
    with db().transaction() as c:
        ws = workspace(c, a, True)
        c.execute(
            "SELECT id FROM ops_batch WHERE tenant=%s AND digest=%s AND "
            "(id=%s OR (base_version=%s AND state='READY')) LIMIT 1",
            (a.tenant, checksum, ws["active_batch"], ws["version"]),
        )
        prior = c.fetchone()
        if prior:
            return batch_info(c, a, prior["id"])
        ident = uuid4().hex
        c.execute(
            "INSERT INTO ops_batch (id,tenant,actor,digest,base_version,state,report,source_rows) "
            "VALUES (%s,%s,%s,%s,%s,%s,%s,%s)",
            (
                ident,
                a.tenant,
                a.actor,
                checksum,
                ws["version"],
                "INVALID" if errors else "READY",
                encode(info),
                None if errors else encode(data),
            ),
        )
        return batch_info(c, a, ident)


def batch_info(c, a, ident):
    importer(a)
    c.execute(
        "SELECT id AS import_id,digest,base_version AS preflight_version,state,report,committed_at "
        "FROM ops_batch WHERE tenant=%s AND id=%s",
        (a.tenant, ident),
    )
    row = c.fetchone()
    require(row)
    row.update(json.loads(row.pop("report")))
    c.execute(
        "SELECT state,error_message FROM ops_import_job WHERE batch_id=%s AND tenant=%s", (ident, a.tenant)
    )
    row["job"] = c.fetchone()
    return row


def commit(a, ident, digest_value, version, key):
    importer(a)
    with db().transaction() as c:
        return commit_locked(c, a, ident, digest_value, version, key, workspace(c, a, True))


def commit_locked(c, a, ident, digest_value, version, key, ws):
    result = batch_info(c, a, ident)
    c.execute(
        "SELECT batch_id,request_key FROM ops_import_job WHERE tenant=%s AND (request_key=%s OR batch_id=%s)",
        (a.tenant, key, ident),
    )
    for reserved in c.fetchall():
        require(
            reserved["batch_id"] == ident and reserved["request_key"] == key, "导入队列的幂等键冲突", 409
        )
    require(
        result["digest"] == digest_value and result["preflight_version"] == version,
        "预检版本或文件摘要不匹配",
        409,
    )
    c.execute("SELECT id FROM ops_batch WHERE tenant=%s AND commit_key=%s", (a.tenant, key))
    prior = c.fetchone()
    require(not prior or prior["id"] == ident, "幂等键已用于其他批次", 409)
    if ws["active_batch"] == ident:
        return result
    require(
        result["state"] == "READY" and ws["version"] == version, "数据已变化或预检失败，请重新预检", 409
    )
    data = source(c, a, ident)
    facts = metrics.build(data)
    relational.materialize(c, a.tenant, ident, data, facts)
    c.execute(
        "UPDATE ops_batch SET state='COMMITTED',commit_key=%s,committed_at=UTC_TIMESTAMP() "
        "WHERE tenant=%s AND id=%s",
        (key, a.tenant, ident),
    )
    c.execute(
        "UPDATE ops_workspace SET active_batch=%s,version=version+1 WHERE tenant=%s", (ident, a.tenant)
    )
    event(c, a, ident, "COMMITTED", facts=len(facts), products=len(data[33]))
    return batch_info(c, a, ident)


def queue_import(a, ident, digest_value, version, key):
    importer(a)
    with db().transaction() as c:
        ws = workspace(c, a, True)
        row = batch_info(c, a, ident)
        require(
            row["digest"] == digest_value and row["preflight_version"] == version,
            "预检版本或摘要不匹配",
            409,
        )
        if row["state"] == "COMMITTED":
            require(ws["active_batch"] == ident, "批次已替换", 409)
            return row
        require(ws["version"] == version and row["state"] == "READY", "数据或预检状态已变化", 409)
        c.execute(
            "SELECT batch_id,request_key FROM ops_import_job WHERE tenant=%s AND "
            "(batch_id=%s OR request_key=%s)",
            (a.tenant, ident, key),
        )
        existing = c.fetchone()
        if existing:
            require(existing["batch_id"] == ident and existing["request_key"] == key, "导入幂等键冲突", 409)
            c.execute(
                "UPDATE ops_import_job SET state='QUEUED',actor=%s,error_message=NULL "
                "WHERE batch_id=%s AND state='FAILED'",
                (a.actor, ident),
            )
        else:
            c.execute(
                "INSERT INTO ops_import_job(batch_id,tenant,actor,request_key,state) "
                "VALUES(%s,%s,%s,%s,'QUEUED')",
                (ident, a.tenant, a.actor, key),
            )
        return batch_info(c, a, ident)


def import_next(tenant=None):
    with db().transaction() as c:
        c.execute(
            "SELECT tenant FROM ops_import_job WHERE state='QUEUED' AND (%s IS NULL OR tenant=%s) "
            "ORDER BY requested_at LIMIT 1",
            (tenant, tenant),
        )
        candidate = c.fetchone()
        if not candidate:
            return False
        c.execute(
            "SELECT * FROM ops_workspace WHERE tenant=%s FOR UPDATE SKIP LOCKED", (candidate["tenant"],)
        )
        ws = c.fetchone()
        if not ws:
            return False
        c.execute(
            "SELECT j.*,b.digest,b.base_version FROM ops_import_job j JOIN ops_batch b ON b.id=j.batch_id "
            "WHERE j.tenant=%s AND j.state='QUEUED' ORDER BY j.requested_at LIMIT 1 FOR UPDATE",
            (candidate["tenant"],),
        )
        job = c.fetchone()
        if not job:
            return False
        c.execute("SAVEPOINT before_import")
        try:
            a = access(job["actor"])
            require(a.tenant == job["tenant"], "工作区授权已变化", 403)
            importer(a)
            commit_locked(c, a, job["batch_id"], job["digest"], job["base_version"], job["request_key"], ws)
        except (Problem, DataError, IntegrityError, KeyError, ValueError) as exc:
            c.execute("ROLLBACK TO SAVEPOINT before_import")
            message = str(exc) if isinstance(exc, Problem) else "工作簿字段或关联不满足数据库约束"
            c.execute(
                "UPDATE ops_import_job SET state='FAILED',error_message=%s WHERE batch_id=%s",
                (message, job["batch_id"]),
            )
        else:
            c.execute("UPDATE ops_import_job SET state='DONE' WHERE batch_id=%s", (job["batch_id"],))
        return True


def products(c, a, store, sku=None, asin=None, status=None, limit=100, offset=0):
    a.check(store)
    c.execute(
        "SELECT s.platform,s.seller_id,s.marketplace,s.store_code,p.sku AS seller_sku,"
        "m.product_ref,p.platform_item_id,p.fulfillment,p.status AS listing_state,b.sample_set,"
        "'MOCK' AS mode,'DEMO-01' AS tenant_code FROM product_batch_mapping b "
        "JOIN product_sku p ON p.id=b.product_id JOIN store_marketplace s ON s.id=p.store_id "
        "JOIN master_product m ON m.id=p.master_product_id WHERE p.tenant_id=%s AND b.batch_id=%s "
        "AND s.store_code=%s AND (%s IS NULL OR p.sku=%s) AND (%s IS NULL OR p.asin=%s) "
        "AND (%s IS NULL OR p.status=%s) ORDER BY p.sku LIMIT %s OFFSET %s",
        (
            a.tenant,
            workspace(c, a)["active_batch"],
            store,
            sku,
            sku,
            asin,
            asin,
            status,
            status,
            limit,
            offset,
        ),
    )
    return c.fetchall()


def dashboard(c, a, store="S-DE", sample="SIM90", start=None, end=None, sku=None):
    a.check(store)
    require(store == "S-DE" and sample in ("BASE", "SIM90"), "该店铺或样本暂无日报", 404)
    ws = workspace(c, a)
    batch = ws["active_batch"]
    require(batch, "请先导入 V2 工作簿", 409)
    rows = relational.daily_rows(c, a.tenant, batch, store, sample)
    require(rows)
    c.execute(
        "SELECT DISTINCT p.sku FROM product_batch_mapping m JOIN product_sku p ON p.id=m.product_id "
        "JOIN store_marketplace s ON p.store_id=s.id WHERE m.batch_id=%s AND p.tenant_id=%s "
        "AND s.store_code=%s AND m.sample_set='BASE'",
        (batch, a.tenant, store),
    )
    skus = {r["sku"] for r in c.fetchall()}
    if sku:
        require(sku in skus)
        skus = {sku}
    c.execute(
        "SELECT start_date,end_date FROM dataset_coverage WHERE batch_id=%s AND sample_set=%s",
        (batch, sample),
    )
    bounds = c.fetchone()
    start, end = str(start or bounds["start_date"]), str(end or bounds["end_date"])
    require(
        "2000-01-01" <= start <= end < "2100-01-01"
        and 0 <= (date.fromisoformat(end) - date.fromisoformat(start)).days < 366,
        "日期范围应为 1 至 366 天",
        422,
    )
    result = dict(
        store=store,
        sample=sample,
        batch=batch,
        version=ws["version"],
        **metrics.report(
            rows, start, end, skus, inspection_rules.effective(c, a.tenant, batch, store, end)
        ),
    )
    if "finance" not in a.roles:
        for row in [result["totals"], *result["daily"], *result["products"]]:
            for key in FINANCIAL_FIELDS:
                if key in row:
                    row[key] = None
            if row.get("mature"):
                for key in FINANCIAL_FIELDS:
                    row["mature"].pop(key, None)
    return result


def replay(data):
    by_target = {}
    for r in data[37]:
        key = tuple(
            r[k] for k in ("store_id report_date " + workbook.AD + " attribution_days report_scope").split()
        )
        if key not in by_target or by_target[key]["revision"] < r["revision"]:
            by_target[key] = r
    return [dict(r, acos=metrics.ratio(r["spend"], r["ad_sales"])) for r in by_target.values()]
