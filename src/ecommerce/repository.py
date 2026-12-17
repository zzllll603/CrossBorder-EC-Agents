"""跨境业务数据持久化，复用 Web 的 MongoDB 连接。"""
from datetime import datetime, timezone
from hashlib import sha256
import json

from pymongo import ReturnDocument
from pymongo.errors import PyMongoError

import asyncio

from .catalog import Marketplace, ProductFacts
from .rag.service import get_knowledge_service


def identity(*parts) -> str:
    payload = json.dumps(parts, ensure_ascii=False, sort_keys=True).encode("utf-8")
    return sha256(payload).hexdigest()


class AmbiguousProductSKU(ValueError):
    pass


class EcommerceRepository:
    def __init__(self, db):
        self.db = db

    async def product(self, user_id: str, sku: str, marketplace: Marketplace | None = None, *,
                      sync_catalog: bool = True) -> dict | None:
        from ..amazon_simulator.projections import product_facts
        from ..amazon_simulator.store import SimulatorStore

        maintained = await SimulatorStore(self.db).products_by_sku(user_id, sku, marketplace)
        metadata = get_knowledge_service().metadata
        if len(maintained) == 1:
            row = maintained[0]
            current = product_facts(row["data"])
            if sync_catalog:
                version = (row["created_at"].isoformat(timespec="milliseconds"), row["revision"])
                facts = await asyncio.to_thread(metadata.market_product, user_id, row["marketplace"], current, version)
            else:
                facts = current.model_dump(mode="json")
            return {"source": "catalog", "marketplace": row["marketplace"], "facts": facts}

        legacy = await asyncio.to_thread(metadata.product, user_id, sku)
        if not legacy and maintained:
            raise AmbiguousProductSKU("多个站点使用了这个 SKU，请指定站点")
        return legacy

    async def put_product(self, user_id: str, facts: ProductFacts) -> None:
        await asyncio.to_thread(get_knowledge_service().metadata.save_products, user_id, [facts])

    async def put_draft(self, user_id: str, payload: dict) -> str:
        draft_id = identity(user_id, payload)
        await self.db.ec_listings.update_one(
            {"_id": draft_id},
            {"$setOnInsert": {"user_id": user_id, "id": draft_id, **payload,
                              "status": "draft", "created_at": datetime.now(timezone.utc)}},
            upsert=True,
        )
        return draft_id

    async def listing(self, user_id: str, draft_id: str) -> dict | None:
        return await self.db.ec_listings.find_one({"_id": draft_id, "user_id": user_id}, {"_id": 0})

    async def decide_listing(self, user_id: str, draft_id: str, status: str, feedback: str) -> dict | None:
        query = {"_id": draft_id, "user_id": user_id, "status": "draft"}
        if status == "approved":
            query["validation.passed"] = True
        saved = await self.db.ec_listings.find_one_and_update(
            query,
            {"$set": {"status": status, "human_feedback": feedback, "reviewed_at": datetime.now(timezone.utc)}},
            projection={"_id": 0}, return_document=ReturnDocument.AFTER,
        )
        if saved:
            from .task_repository import TaskRepository

            try:
                await TaskRepository(self.db).sync_listing(user_id, draft_id, saved)
            except PyMongoError as exc:
                from ..agent.log_utils import agent_logger

                agent_logger.warning(f"Task review synchronization deferred: {type(exc).__name__}")
        return saved

    async def approved_listings(self, user_id: str) -> list[dict]:
        listings = await self.db.ec_listings.find(
            {"user_id": user_id, "status": "approved"},
            {"_id": 0, "user_id": 0, "evidence": 0, "product": 0},
        ).sort("reviewed_at", -1).limit(50).to_list(50)
        for listing in listings:
            date = listing["reviewed_at"]
            if date.tzinfo is None:
                listing["reviewed_at"] = date.replace(tzinfo=timezone.utc)
        return listings


def get_repository() -> EcommerceRepository:
    from ..api_view.web_config import get_db

    return EcommerceRepository(get_db())


async def apply_listing_decision(repository, user_id: str, draft: dict,
                                 draft_id: str, decision: str, feedback: str) -> dict:
    """Apply the same immutable draft checks from chat and authenticated task review."""
    if draft["status"] != "draft":
        return draft
    if decision == "approve":
        if not draft["validation"]["passed"]:
            return {"error": "APPROVAL_DISABLED", "message": "校验未通过，请退回修改或拒绝"}
        current = await repository.product(user_id, draft["sku"], draft["marketplace"])
        if current != draft["product"]:
            await repository.decide_listing(user_id, draft_id, "stale", "产品事实已更新")
            return {"error": "STALE_PRODUCT_FACTS", "message": "产品事实已更新，请重新生成草稿"}
        if (policy := draft.get("policy")):
            from .policies import ListingPolicyStore

            active = await ListingPolicyStore(repository.db).active(
                user_id, draft["marketplace"], policy["category"],
            )
            if active.id != policy["id"]:
                await repository.decide_listing(user_id, draft_id, "stale", "站点规则已更新")
                return {"error": "STALE_LISTING_POLICY", "message": "站点规则已更新，请重新生成草稿"}
    status = {"approve": "approved", "revise": "revision_requested", "reject": "rejected"}[decision]
    saved = await repository.decide_listing(user_id, draft_id, status, feedback.strip())
    return saved or await repository.listing(user_id, draft_id) or {"error": "DRAFT_NOT_FOUND"}
