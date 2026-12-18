"""Opt-in read-only gateway for licensed daily reports. Never shares a namespace with MOCK."""

import asyncio
import logging
import json
import os
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from typing import Literal
from uuid import uuid4

import httpx
from pydantic import BaseModel, ConfigDict, Field, HttpUrl, SecretStr, TypeAdapter

from . import service as ops
from . import amazon_reports


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Binding(Strict):
    actor: str
    store: str = Field(pattern=r"^[A-Za-z0-9_-]{1,64}$")
    dataset: Literal["sales", "ads", "ad_products"]
    seller: str
    profile: str = ""
    marketplace: str
    currency: str = Field(pattern="^[A-Z]{3}$")
    provider: Literal["gateway", "sp_api", "amazon_ads"] = "gateway"
    url: HttpUrl | None = None
    report_id: str = Field(default="", pattern=r"^[A-Za-z0-9_-]{0,128}$")
    report_start: date | None = None
    report_end: date | None = None
    client_id: str = ""
    token: SecretStr
    retention_days: int = Field(ge=1, le=365)
    overlap_days: int = Field(ge=1, le=31, default=7)
    min_interval: int = Field(ge=1, le=86400, default=60)
    auto_sync_minutes: int | None = Field(None, ge=1, le=10080)

    def fingerprint(self, a):
        return ops.digest(
            [
                a.tenant,
                self.store,
                self.dataset,
                self.seller,
                self.profile,
                self.marketplace,
                self.currency,
                str(self.url) if self.provider == "gateway" else [self.provider, self.client_id],
            ]
        )


class Fact(Strict):
    day: date
    revision: int = Field(gt=0, strict=True)
    sku: str = Field(min_length=1, max_length=128)


class Sales(Fact):
    units: int = Field(ge=0, strict=True)
    sessions: int = Field(ge=0, strict=True)
    sales: Decimal = Field(ge=0, max_digits=18, decimal_places=2)


class Ads(Fact):
    campaign_id: str
    ad_group_id: str
    target_id: str
    clicks: int = Field(ge=0, strict=True)
    spend: Decimal = Field(ge=0, max_digits=18, decimal_places=2)
    ad_sales: Decimal = Field(ge=0, max_digits=18, decimal_places=2)
    attribution_days: int = Field(ge=1, le=90)
    scope: Literal["SAME_SKU"]
    mature: bool = Field(strict=True)


class AdProduct(Fact):
    campaign_id: str
    ad_group_id: str
    ad_id: str
    clicks: int = Field(ge=0, strict=True)
    spend: Decimal = Field(ge=0, max_digits=18, decimal_places=4)
    ad_sales: Decimal = Field(ge=0, max_digits=18, decimal_places=4)
    attribution_days: Literal[7]
    scope: Literal["SAME_SKU"]
    mature: bool


class Report(Strict):
    dataset: str
    seller: str
    profile: str = ""
    marketplace: str
    currency: str
    start: date
    end: date
    complete: Literal[True]
    rows: list[dict] = Field(max_length=10000)


def today():
    return datetime.now(timezone.utc).date()


def bindings(a):
    path = os.getenv("OPS_REPORTS_FILE")
    if not path or "sync" not in a.roles:
        return {}
    try:
        items = TypeAdapter(list[Binding]).validate_json(Path(path).read_bytes())
        result = {}
        for cfg in items:
            if cfg.actor != a.actor or cfg.store not in a.stores:
                continue
            if not cfg.token.get_secret_value():
                raise ValueError
            if cfg.provider == "gateway" and (
                not cfg.url
                or cfg.url.scheme != "https"
                or cfg.url.username
                or cfg.url.password
                or cfg.url.query
                or cfg.url.fragment
                or cfg.dataset == "ad_products"
                or (cfg.dataset == "ads" and not cfg.profile)
            ):
                raise ValueError
            if cfg.provider != "gateway" and (
                cfg.url
                or not cfg.report_id
                or not cfg.report_start
                or not cfg.report_end
                or cfg.marketplace != "DE"
                or cfg.currency != "EUR"
                or not cfg.seller
                or not 0 <= (cfg.report_end - cfg.report_start).days < 31
                or (
                    cfg.provider == "sp_api"
                    and (cfg.dataset != "sales" or cfg.report_start != cfg.report_end)
                )
                or (
                    cfg.provider == "amazon_ads"
                    and (cfg.dataset != "ad_products" or not cfg.profile.isdecimal() or not cfg.client_id)
                )
            ):
                raise ValueError
            key = cfg.fingerprint(a)
            if key in result:
                raise ValueError
            result[key] = cfg
        return result
    except (OSError, ValueError):
        raise ops.Problem("报表授权配置不可用", 503) from None


def integrations(a):
    items = []
    with ops.db().transaction() as c:
        for ident, cfg in bindings(a).items():
            c.execute("SELECT last_day,last_success_at FROM ops_sync_cursor WHERE integration=%s", (ident,))
            items.append(
                dict(
                    id=ident,
                    store=cfg.store,
                    dataset=cfg.dataset,
                    provider=cfg.provider,
                    report_start=cfg.report_start,
                    report_end=cfg.report_end,
                    marketplace=cfg.marketplace,
                    currency=cfg.currency,
                    mode="READ_ONLY",
                    **(c.fetchone() or {}),
                )
            )
    return items


def enqueue(a, integration, key, start=None, end=None):
    cfg = bindings(a).get(integration)
    ops.require(cfg)
    if cfg.provider != "gateway":
        start, end = start or cfg.report_start, end or cfg.report_end
        ops.require((start, end) == (cfg.report_start, cfg.report_end), "同步日期与授权报告不一致", 422)
    with ops.db().transaction() as c:
        c.execute(
            "INSERT INTO ops_sync_cursor (integration) VALUES (%s) ON DUPLICATE KEY UPDATE integration=integration",
            (integration,),
        )
        c.execute("SELECT last_day FROM ops_sync_cursor WHERE integration=%s FOR UPDATE", (integration,))
        watermark = c.fetchone()["last_day"]
        c.execute(
            "SELECT id,integration,window_start,window_end FROM ops_sync_job WHERE tenant=%s AND request_key=%s",
            (a.tenant, key),
        )
        prev = c.fetchone()
        if prev:
            ops.require(
                prev["integration"] == integration
                and (not start or prev["window_start"] == start)
                and (not end or prev["window_end"] == end),
                "同步幂等键冲突",
                409,
            )
            return {"id": prev["id"]}
        cutoff = today() - timedelta(days=cfg.retention_days - 1)
        if not start:
            start = max(cutoff, (watermark or today()) - timedelta(days=cfg.overlap_days - 1))
        end = end or min(today(), start + timedelta(days=30))
        ops.require(
            cutoff <= start <= end <= today() and (end - start).days < 31, "窗口超出保留期或超过 31 天", 422
        )
        ops.require(
            not watermark or start <= max(cutoff, watermark + timedelta(days=1)),
            "请先补齐水位后的缺口",
            409,
        )
        ident = uuid4().hex
        c.execute(
            "INSERT INTO ops_sync_job (id,tenant,actor,integration,store,dataset,request_key,window_start,"
            "window_end,state) VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,'QUEUED')",
            (ident, a.tenant, a.actor, integration, cfg.store, cfg.dataset, key, start, end),
        )
        if cfg.provider != "gateway":
            c.execute(
                "INSERT INTO sync_report_reference(job_id,provider,report_id) VALUES(%s,%s,%s)",
                (ident, cfg.provider, cfg.report_id),
            )
        return {"id": ident}


def job(a, ident):
    with ops.db().transaction() as c:
        c.execute(
            "SELECT id,integration,store,dataset,state,attempts,window_start,window_end,rows_changed,reason "
            "FROM ops_sync_job WHERE tenant=%s AND id=%s",
            (a.tenant, ident),
        )
        row = c.fetchone()
        ops.require(row and row["integration"] in bindings(a))
        return row


def read(cfg, row, transport):
    if cfg.provider != "gateway":
        if (cfg.report_start, cfg.report_end, cfg.report_id) != (
            row["window_start"],
            row["window_end"],
            row["report_id"],
        ):
            raise ValueError
        try:
            with httpx.Client(timeout=12, trust_env=False, transport=transport) as client:
                rows = (
                    amazon_reports.sales_report(client, cfg)
                    if cfg.provider == "sp_api"
                    else amazon_reports.ads_report(client, cfg)
                )
            if len(rows) > 10000:
                raise ValueError
            return normalize(cfg.dataset, rows, cfg.report_start, cfg.report_end)
        except (KeyError, TypeError, AttributeError, EOFError, OSError) as exc:
            raise ValueError("官方报表结构无效") from exc
    params = dict(
        dataset=cfg.dataset,
        seller=cfg.seller,
        profile=cfg.profile,
        marketplace=cfg.marketplace,
        currency=cfg.currency,
        start=row["window_start"].isoformat(),
        end=row["window_end"].isoformat(),
    )
    with httpx.Client(timeout=12, trust_env=False, transport=transport) as client:
        with client.stream(
            "GET",
            str(cfg.url),
            params=params,
            headers={"Authorization": "Bearer " + cfg.token.get_secret_value()},
        ) as response:
            response.raise_for_status()
            raw = bytearray()
            for chunk in response.iter_bytes(chunk_size=65536):
                raw.extend(chunk)
                if len(raw) > 4_000_000:
                    raise ValueError
    report = Report.model_validate_json(raw)
    if report.model_dump(mode="json", exclude={"rows", "complete"}) != params:
        raise ValueError
    return normalize(cfg.dataset, report.rows, report.start, report.end)


def normalize(dataset, rows, start, end):
    facts = {}
    model = {"sales": Sales, "ads": Ads, "ad_products": AdProduct}[dataset]
    for data in rows:
        fact = model.model_validate(data)
        if not start <= fact.day <= end:
            raise ValueError
        target = (
            [fact.campaign_id, fact.ad_group_id, fact.target_id, fact.attribution_days, fact.scope]
            if model is Ads
            else []
        )
        if model is AdProduct:
            target = [fact.campaign_id, fact.ad_group_id, fact.ad_id, fact.attribution_days, fact.scope]
        key = (fact.day, ops.digest([fact.sku, *target]))
        old = facts.get(key)
        if old and old.revision == fact.revision and old != fact:
            raise ValueError
        if not old or fact.revision > old.revision:
            facts[key] = fact
    return facts


def publish(c, row, cfg, facts):
    integration = row["integration"]
    changed = 0
    for (day, item), fact in sorted(facts.items()):
        key = (integration, day, item)
        c.execute(
            "SELECT revision,payload FROM ops_read_fact WHERE integration=%s AND day=%s AND item_key=%s FOR UPDATE",
            key,
        )
        prior = c.fetchone()
        payload = fact.model_dump(mode="json")
        if prior and prior["revision"] >= fact.revision:
            if prior["revision"] == fact.revision and json.loads(prior["payload"]) != payload:
                raise ValueError
            continue
        c.execute(
            "INSERT INTO ops_read_fact(integration,day,item_key,tenant,revision,payload,expires_on) "
            "VALUES(%s,%s,%s,%s,%s,%s,%s) ON DUPLICATE KEY UPDATE revision=%s,payload=%s,"
            "expires_on=LEAST(expires_on,%s)",
            (
                *key,
                row["tenant"],
                fact.revision,
                ops.encode(payload),
                day + timedelta(days=cfg.retention_days),
                fact.revision,
                ops.encode(payload),
                day + timedelta(days=cfg.retention_days),
            ),
        )
        changed += 1
    c.execute(
        "UPDATE ops_sync_cursor SET last_day=GREATEST(COALESCE(last_day,%s),%s),last_success_at=UTC_TIMESTAMP() "
        "WHERE integration=%s",
        (row["window_end"], row["window_end"], integration),
    )
    c.execute(
        "UPDATE ops_sync_job SET state='DONE',rows_changed=%s,reason=NULL WHERE id=%s", (changed, row["id"])
    )


def tick(tenant=None, transport=None):
    with ops.db().transaction() as c:
        c.execute(
            "SELECT j.* FROM ops_sync_job j JOIN ops_sync_cursor w ON j.integration=w.integration "
            "WHERE j.state IN ('QUEUED','RUNNING','RETRY') AND j.next_at<=UTC_TIMESTAMP() "
            "AND w.next_at<=UTC_TIMESTAMP() AND (%s IS NULL OR j.tenant=%s) "
            "ORDER BY j.created_at LIMIT 1 FOR UPDATE SKIP LOCKED",
            (tenant, tenant),
        )
        row = c.fetchone()
        if not row:
            return False
        run_id = uuid4().hex
        c.execute("SELECT report_id FROM sync_report_reference WHERE job_id=%s", (row["id"],))
        row["report_id"] = (c.fetchone() or {}).get("report_id")
        c.execute(
            "UPDATE ops_sync_job SET state='RUNNING',run_id=%s,attempts=attempts+1,"
            "next_at=DATE_ADD(UTC_TIMESTAMP(),INTERVAL 90 SECOND) WHERE id=%s",
            (run_id, row["id"]),
        )
        c.execute(
            "UPDATE ops_sync_cursor SET next_at=DATE_ADD(UTC_TIMESTAMP(),INTERVAL 90 SECOND) "
            "WHERE integration=%s",
            (row["integration"],),
        )
    delay = 30 * 2 ** min(row["attempts"], 6)
    retry = False
    try:
        a = ops.access(row["actor"])
        cfg = bindings(a).get(row["integration"])
        ops.require(cfg and a.tenant == row["tenant"])
        ops.require(row["window_start"] > today() - timedelta(days=cfg.retention_days))
        facts = read(cfg, row, transport)
        with ops.db().transaction() as c:
            c.execute(
                "SELECT id FROM ops_sync_job WHERE id=%s AND run_id=%s FOR UPDATE", (row["id"], run_id)
            )
            if not c.fetchone():
                return True
            ops.require(bindings(ops.access(row["actor"])).get(row["integration"]) == cfg)
            c.execute(
                "UPDATE ops_sync_cursor SET next_at=DATE_ADD(UTC_TIMESTAMP(),INTERVAL %s SECOND) "
                "WHERE integration=%s",
                (cfg.min_interval, row["integration"]),
            )
            publish(c, row, cfg, facts)
        return True
    except httpx.HTTPStatusError as exc:
        status = exc.response.status_code
        reason = f"上游报表 HTTP {status}"
        retry = status == 429 or status >= 500
        hint = exc.response.headers.get("retry-after", "")
        if hint.isdigit() and len(hint) < 8:
            delay = max(delay, int(hint))
    except httpx.RequestError:
        reason, retry = "读取超时或网络故障", True
    except ops.Problem:
        reason = "授权已撤销或已超保留期"
    except ValueError:
        reason = "报表范围、字段或版本校验失败"
    with ops.db().transaction() as c:
        state = "RETRY" if retry and row["attempts"] < 4 else "FAILED"
        c.execute(
            "UPDATE ops_sync_job SET state=%s,reason=%s,next_at=DATE_ADD(UTC_TIMESTAMP(),INTERVAL %s SECOND) "
            "WHERE id=%s AND run_id=%s",
            (state, reason, delay, row["id"], run_id),
        )
        if c.rowcount:
            c.execute(
                "UPDATE ops_sync_cursor SET next_at=DATE_ADD(UTC_TIMESTAMP(),INTERVAL %s SECOND) WHERE integration=%s",
                (delay, row["integration"]),
            )
    return True


def cleanup():
    with ops.db().transaction() as c:
        c.execute("DELETE FROM ops_read_fact WHERE expires_on<=UTC_DATE() LIMIT 1000")
        c.execute(
            "DELETE FROM ops_batch WHERE state IN ('READY','INVALID') "
            "AND created_at<DATE_SUB(UTC_TIMESTAMP(),INTERVAL 7 DAY) LIMIT 100"
        )
        c.execute(
            "UPDATE ops_action SET decision='EXPIRED',reason='审批已过期' "
            "WHERE decision='PENDING' AND expires_at<=UTC_TIMESTAMP() LIMIT 100"
        )


def schedule_reports():
    path = os.getenv("OPS_REPORTS_FILE")
    if not path:
        return
    configs = TypeAdapter(list[Binding]).validate_json(Path(path).read_bytes())
    for actor in {cfg.actor for cfg in configs if cfg.auto_sync_minutes}:
        try:
            a = ops.access(actor)
            for ident, cfg in bindings(a).items():
                if not cfg.auto_sync_minutes:
                    continue
                with ops.db().transaction() as c:
                    c.execute(
                        "SELECT 1 FROM ops_sync_job WHERE integration=%s AND state IN "
                        "('QUEUED','RUNNING','RETRY') LIMIT 1",
                        (ident,),
                    )
                    if c.fetchone():
                        continue
                slot = int(datetime.now(timezone.utc).timestamp()) // (cfg.auto_sync_minutes * 60)
                enqueue(a, ident, ops.digest(["schedule", ident, cfg.report_id, slot]))
        except ops.Problem as exc:
            logging.getLogger(__name__).warning("Report subscription unavailable (%s)", exc.status)


async def worker(stop):
    next_cleanup = 0
    next_schedule = 0
    while not stop.is_set():
        try:
            now = asyncio.get_running_loop().time()
            if now >= next_cleanup:
                await asyncio.to_thread(cleanup)
                next_cleanup = now + 3600
            if now >= next_schedule:
                next_schedule = now + 60
                await asyncio.to_thread(schedule_reports)
            if os.getenv("OPS_REPORTS_FILE") and await asyncio.to_thread(tick):
                continue
            delay = 10
        except Exception as exc:
            logging.getLogger(__name__).warning("Report worker unavailable (%s)", type(exc).__name__)
            delay = 60
        try:
            await asyncio.wait_for(stop.wait(), timeout=delay)
        except TimeoutError:
            pass
