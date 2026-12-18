"""Durable, opt-in first publication. Waiting for approval works across both chat and tasks."""
import asyncio
import logging
import os
from datetime import datetime, timedelta, timezone
from uuid import uuid4

import httpx
from pymongo import ReturnDocument
from pymongo.errors import DuplicateKeyError

from ..amazon_simulator.projections import product_facts
from ..amazon_simulator.store import SimulatorStore
from .catalog import MARKETS
from .channels import CHANNELS, PublishError, offer_of, shops_for, validate_product
from .policies import ListingPolicyStore
from .repository import identity

logger = logging.getLogger(__name__)
ACTIVE = ["waiting", "queued", "submitting", "processing"]


def now():
    return datetime.now(timezone.utc)


def public(job):
    fields = ("shop_id", "shop_name", "platform", "live", "marketplace", "sku", "draft_id", "state",
              "message", "external_id", "submission_id", "price", "currency", "stock", "automatic")
    return {"id": job["_id"], **{k: job[k] for k in fields if k in job},
            "updated_at": job["updated_at"].replace(tzinfo=timezone.utc)}


class Publications:
    def __init__(self, db, transport=None):
        self.db, self.jobs, self.transport = db, db.ec_publications, transport

    async def indexes(self):
        await self.jobs.create_index("reserved", unique=True, sparse=True)
        await self.jobs.create_index([("state", 1), ("next_at", 1)])
        await self.jobs.create_index([("user_id", 1), ("marketplace", 1), ("sku", 1), ("updated_at", -1)])
        await self.jobs.create_index([("user_id", 1), ("marketplace", 1), ("updated_at", -1), ("_id", -1)])
        await self.db.ec_listings.create_index([
            ("user_id", 1), ("marketplace", 1), ("sku", 1), ("status", 1), ("reviewed_at", 1)])

    async def product(self, user, market, sku):
        rows = await SimulatorStore(self.db).products_by_sku(user, sku, market)
        if len(rows) != 1:
            raise PublishError("请在商品数据维护中确认当前站点下有且仅有一条该 SKU 的记录")
        row = rows[0]
        return row["data"], identity(row["created_at"].isoformat(), row["revision"], row["data"])

    async def options(self, user, market, sku):
        p, version = await self.product(user, market, sku)
        offer = offer_of(p)
        shops = await asyncio.to_thread(shops_for, user, market, sku)
        drafts = await self.db.ec_listings.find(
            {"user_id": user, "marketplace": market, "sku": sku, "status": "approved", "validation.passed": True},
            {"content.title": 1, "reviewed_at": 1}
        ).sort("reviewed_at", -1).limit(50).to_list(50)
        return {"price": offer["price"], "stock": offer["stock"], "captured_at": offer["captured_at"],
                "currency": MARKETS[market]["currency"],
                "shops": [{"id": s.id, "name": s.name, "platform": s.platform, "live": s.live,
                           "version": identity(version, s.fingerprint(sku))} for s in shops],
                "drafts": [{"id": d["_id"], "title": d["content"].get("title") or "部分文案",
                            "reviewed_at": d["reviewed_at"].replace(tzinfo=timezone.utc)} for d in drafts]}

    async def history(self, user, market, sku=None, offset=0, limit=50):
        query = {"user_id": user, "marketplace": market}
        if sku:
            query["sku"] = sku
        rows = await self.jobs.find(query).sort(
            [("updated_at", -1), ("_id", -1)]).skip(offset).limit(limit).to_list(limit)
        return [public(j) for j in rows]

    async def inputs(self, job):
        user, market, sku = job["user_id"], job["marketplace"], job["sku"]
        shops = await asyncio.to_thread(shops_for, user, market, sku)
        shop = next((s for s in shops if s.id == job["shop_id"]), None)
        if not shop or shop.live != job["live"]:
            raise PublishError("店铺授权已变化，请重新选择店铺并确认真实上架选项")
        if shop.live:
            if os.getenv("PUBLISH_LIVE_ENABLED") != "1" or os.getenv("OPS_STOP_WRITES","0") != "0":
                raise PublishError("真实店铺写入已关闭")
            if job.get("automatic") or not job.get("draft_id"):
                raise PublishError("真实上架必须绑定明确的已批准文案")
            if job["created_at"].replace(tzinfo=timezone.utc) + timedelta(hours=24) <= now():
                raise PublishError("上架授权超过 24 小时，请重新确认")
        p, version = await self.product(user, market, sku)
        if identity(version, shop.fingerprint(sku)) != job["version"]:
            raise PublishError("商品、报价或店铺配置已变化，请刷新后重新确认")
        validate_product(shop, p)
        if job.get("draft_id"):
            draft = await self.db.ec_listings.find_one({
                "_id": job["draft_id"], "user_id": user, "sku": sku, "marketplace": market,
                "status": "approved", "validation.passed": True})
            if not draft:
                raise PublishError("未找到当前站点和 SKU 对应的已批准 Listing")
            content = draft["content"]
            if not (content.get("title", "").strip() and content.get("description", "").strip()
                    and len(content.get("bullets", [])) == 5 and all(b.strip() for b in content["bullets"])):
                raise PublishError("上架需要完整的标题、五点和商品描述，请重新生成并审核")
            if draft["product"]["facts"] != product_facts(p).model_dump(mode="json"):
                raise PublishError("商品规格已变化，请重新生成并审核 Listing")
            policy = await ListingPolicyStore(self.db).active(user, market, draft["product"]["facts"]["category"])
            if (draft.get("policy") or {}).get("id") != policy.id:
                raise PublishError("站点规则已更新，请重新生成并审核 Listing")
            if shop.live and policy.source != "import":
                raise PublishError("真实上架须使用已导入的生效规则重新生成并审核 Listing")
            return shop, p, content
        return shop, p, None

    async def enqueue(self, user, marketplace, sku, shop_id, version, live, draft_id):
        stamp = now()
        job = {"_id": uuid4().hex, "user_id": user, "marketplace": marketplace, "sku": sku,
               "shop_id": shop_id, "live": live, "version": version, "draft_id": draft_id,
               "automatic": draft_id is None, "created_at": stamp, "updated_at": stamp, "next_at": stamp}
        shop, p, content = await self.inputs(job)
        if shop.live:
            job["approved_hash"] = identity(version, draft_id, content)
        offer = offer_of(p)
        job.update(reserved=shop.target(sku), shop_name=shop.name, platform=shop.platform,
                   price=offer["price"], stock=offer["stock"], currency=MARKETS[marketplace]["currency"],
                   state="queued" if draft_id else "waiting",
                   message="已加入上架队列" if draft_id else "等待下一份审核通过的 Listing，7 天内有效")
        # Protect first requests even if the background worker is still starting.
        await self.jobs.create_index("reserved", unique=True, sparse=True)
        try:
            await self.jobs.insert_one(job)
        except DuplicateKeyError:
            raise PublishError("该店铺和 SKU 已有上架记录或待处理任务，请查看上架进度") from None
        return public(job)

    async def cancel(self, user, job_id):
        result = await self.jobs.update_one({"_id": job_id, "user_id": user, "state": {"$in": ["waiting", "queued"]}},
            {"$set": {"state": "cancelled", "updated_at": now(), "message": "已取消上架"}, "$unset": {"reserved": ""}})
        if not result.modified_count:
            raise PublishError("找不到可取消的任务，已提交平台的商品不能在此取消")

    async def recheck(self, user, job_id):
        stamp = now()
        result = await self.jobs.update_one(
            {"_id": job_id, "user_id": user, "state": "attention", "live": True,
             "external_id": {"$exists": True}},
            {"$set": {"state": "processing", "updated_at": stamp, "next_at": stamp, "polls": 0,
                      "errors": 0, "message": "正在重新查询平台状态，不会再次提交商品"}})
        if not result.modified_count:
            raise PublishError("该任务暂时无法重新查询，请到店铺核对")

    async def update(self, job, state, message, delay=0, **result):
        stamp = now()
        changes = {"$set": {"state": state, "message": message, "updated_at": stamp,
                            "next_at": stamp + timedelta(seconds=delay), **result}}
        if state == "failed":
            changes["$unset"] = {"reserved": ""}
        saved = await self.jobs.update_one({"_id": job["_id"], "state": job["state"], "lease": job["lease"]}, changes)
        if saved.matched_count:
            job["state"] = state
        return saved.matched_count

    async def tick(self):
        stamp = now()
        job = await self.jobs.find_one_and_update(
            {"state": {"$in": ACTIVE}, "next_at": {"$lte": stamp}},
            {"$set": {"next_at": stamp + timedelta(seconds=120), "lease": uuid4().hex}},
            sort=[("next_at", 1)], return_document=ReturnDocument.AFTER)
        if not job:
            return False
        try:
            async with asyncio.timeout(60):
                await self.execute(job)
        except PublishError as exc:
            if job["state"] == "processing":
                await self.poll_error(job, str(exc))
            else:
                await self.update(job, "failed", str(exc))
        except Exception as exc:
            logger.warning("Publication %s %s: %s", job["_id"], job["state"], type(exc).__name__)
            if job["state"] == "processing":
                await self.poll_error(job, "状态查询暂不可用")
            elif job["state"] == "submitting":
                await self.update(job, "attention", "提交结果不确定，请核对店铺，系统不会重复提交")
            else:
                await self.update(job, "failed", "提交前检查异常，请检查凭证、商品配置和网络后重试")
        return True

    async def poll_error(self, job, message):
        errors = job.get("errors", 0) + 1
        await self.update(job, "attention" if errors >= 10 else "processing", message,
                          delay=min(30 * 2 ** errors, 1800), errors=errors)

    async def execute(self, job):
        market, sku, user = job["marketplace"], job["sku"], job["user_id"]
        if job["state"] == "submitting":
            # Lost acknowledgement after a crash. Never replay an external POST.
            if not job["live"] and await self.db.ec_simulated_offers.find_one({"_id": job["reserved"]}):
                await self.update(job, "published", "本地模拟已上架", external_id="SIM-" + job["_id"][:12])
            else:
                await self.update(job, "attention", "提交时服务中断，请人工核对店铺")
            return
        if job["state"] == "waiting":
            if job["live"]:
                raise PublishError("真实店铺不再自动匹配后续文案，请重新确认")
            if job["created_at"].replace(tzinfo=timezone.utc) + timedelta(days=7) < now():
                raise PublishError("等待审核已超过 7 天，请重新设置")
            draft = await self.db.ec_listings.find_one({
                "user_id": user, "sku": sku, "marketplace": market, "status": "approved",
                "validation.passed": True, "reviewed_at": {"$gt": job["created_at"]}},
                {"_id": 1}, sort=[("reviewed_at", 1), ("_id", 1)])
            if not draft:
                await self.jobs.update_one({"_id": job["_id"], "lease": job["lease"], "state": "waiting"},
                                           {"$set": {"next_at": now() + timedelta(seconds=10)}})
                return
            await self.update(job, "queued", "审核通过，已加入上架队列", draft_id=draft["_id"])
            return
        if job["state"] == "processing":
            shops = await asyncio.to_thread(shops_for, user, market, sku)
            shop = next((s for s in shops if s.id == job["shop_id"] and s.target(sku) == job["reserved"]), None)
            if not shop:
                raise PublishError("请恢复原店铺授权以查询上架结果")
            async with httpx.AsyncClient(timeout=12, transport=self.transport, trust_env=False) as client:
                adapter = CHANNELS[shop.platform][0](client, shop, sku)
                await adapter.prepare()
                state, message = await adapter.status(job["external_id"])
            polls = job.get("polls", 0) + 1
            if state == "processing" and polls >= 144:
                state, message = "attention", "长时间未确认上架，请核对店铺审核进度"
            await self.update(job, state, message, delay=min(30 * polls, 1800), polls=polls, errors=0)
            return

        shop, p, content = await self.inputs(job)
        if not shop.live:
            if await self.update(job, "submitting", "正在写入模拟店铺", delay=120):
                await self.db.ec_simulated_offers.insert_one({
                    "_id": job["reserved"], "user_id": user, "sku": sku, "marketplace": market,
                    "platform": shop.platform, "product": p, "content": content, "draft_id": job["draft_id"],
                    "published_at": now(), "currency": job["currency"], "price": job["price"], "stock": job["stock"]})
                await self.update(job, "published", "本地模拟已上架，未发送到外部平台", external_id="SIM-" + job["_id"][:12])
            return
        adapter_cls, build = CHANNELS[shop.platform]
        async with httpx.AsyncClient(timeout=12, transport=self.transport, trust_env=False) as client:
            adapter = adapter_cls(client, shop, sku)
            await adapter.prepare(check_existing=True)
            # Authorization and remote SKU checks can take seconds. Recheck the approved
            # inputs after those calls, while the job is still safe to cancel.
            shop, p, content = await self.inputs(job)
            if job.get("approved_hash") != identity(job["version"], job["draft_id"], content):
                raise PublishError("授权内容已变化，请重新确认")
            payload = build(shop, p, content)
            if await self.update(job, "submitting", "正在提交平台", delay=120):
                external, submission = await adapter.submit(payload)
                await self.update(job, "processing", "平台已受理，等待确认在售", delay=30,
                                  external_id=external, submission_id=submission)


async def run_publications(stop):
    from ..api_view.web_config import get_db
    worker = Publications(get_db())
    ready = False
    while not stop.is_set():
        try:
            if not ready:
                await worker.indexes()
                ready = True
            if await worker.tick():
                continue
        except Exception as exc:
            logger.warning("Publication queue unavailable: %s", type(exc).__name__)
        try:
            await asyncio.wait_for(stop.wait(), 3)
        except TimeoutError:
            pass
