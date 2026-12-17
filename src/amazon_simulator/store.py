"""Persist simulator data in the account's existing MongoDB workspace."""

import asyncio
from collections import defaultdict
from datetime import datetime, timezone
from functools import cached_property
import re
from uuid import uuid4

from pymongo import ReturnDocument, UpdateOne
from pymongo.errors import BulkWriteError, DuplicateKeyError

from ..ecommerce.catalog import MARKETS
from ..ecommerce.market import normalize_keyword
from ..ecommerce.repository import identity
from .models import (
    MARKETPLACE_IDS, RESOURCE_MODELS, AmazonMarket, Keyword, Product, Record, Resource, Review,
    normalize_record_identifiers,
)
from .projections import competitor_row, keyword_row

MAX_REVIEWS_PER_PRODUCT = 300
FEED_LIMIT = 1000
SEARCH_FIELDS = {
    "products": ("asin", "sku", "title", "brand"),
    "reviews": ("asin", "review_title", "content", "reviewer_alias"),
    "keywords": ("keyword", "asin"),
}


class MissingRecord(LookupError):
    pass


class RecordConflict(ValueError):
    pass


def _entry(record_id: str, data: Record) -> dict:
    now = datetime.now(timezone.utc)
    return {"id": record_id, "revision": 1, "data": data.model_dump(mode="json"),
            "created_at": now, "updated_at": now}


def _present(row: dict) -> dict:
    return {key: row[key] for key in ("id", "revision", "data", "created_at", "updated_at")}


def _text_filter(kind: Resource, text: str) -> dict:
    if not text:
        return {}
    pattern = re.escape(text)
    return {"$or": [{f"data.{field}": {"$regex": pattern, "$options": "i"}} for field in SEARCH_FIELDS[kind]]}


class SimulatorStore:
    def __init__(self, db):
        self.db = db

    @cached_property
    def products(self):
        return self.db.ec_sim_amazon_products

    @cached_property
    def keywords(self):
        return self.db.ec_sim_amazon_keywords

    @cached_property
    def registry(self):
        return self.db.ec_sim_amazon_markets

    @staticmethod
    def _scope(user_id: str, marketplace: AmazonMarket) -> dict:
        return {"user_id": user_id, "marketplace": marketplace}

    def _collection(self, kind: Resource):
        return self.keywords if kind == "keywords" else self.products

    async def products_by_sku(self, user_id: str, sku: str, marketplace: AmazonMarket | None) -> list[dict]:
        scope = {"user_id": user_id, "data.sku": sku}
        if marketplace is not None:
            scope["marketplace"] = marketplace
        projection = {"_id": 0, "marketplace": 1, "data": 1, "created_at": 1, "revision": 1}
        return await self.products.find(scope, projection).limit(2).to_list(length=2)

    async def _activate_market(self, user_id: str, marketplace: AmazonMarket, *, seeded: bool = False) -> None:
        changes = {"$setOnInsert": self._scope(user_id, marketplace)}
        if seeded:
            changes["$set"] = {"seeded_at": datetime.now(timezone.utc)}
        await self.registry.update_one({"_id": identity(user_id, marketplace)}, changes, upsert=True)

    async def ensure_indexes(self) -> None:
        await asyncio.gather(
            self.products.create_index([("user_id", 1), ("marketplace", 1), ("data.sku", 1)],
                                       unique=True, name="sim_market_sku"),
            self.products.create_index([("user_id", 1), ("marketplace", 1), ("reviews.id", 1)],
                                       name="sim_market_review"),
            self.keywords.create_index([("user_id", 1), ("marketplace", 1), ("term_key", 1)],
                                       unique=True, name="sim_market_keyword"),
        )

    async def available(self, user_id: str, marketplace: AmazonMarket) -> bool:
        scope = self._scope(user_id, marketplace)
        if await self.registry.find_one({"_id": identity(user_id, marketplace)}, {"_id": 1}):
            return True
        products, keywords = await asyncio.gather(
            self.products.find_one(scope, {"_id": 1}), self.keywords.find_one(scope, {"_id": 1}),
        )
        return bool(products or keywords)

    async def status(self, user_id: str, marketplace: AmazonMarket) -> dict:
        scope = self._scope(user_id, marketplace)
        products, keywords, reviews, seeded = await asyncio.gather(
            self.products.count_documents(scope), self.keywords.count_documents(scope),
            self.products.aggregate([
                {"$match": scope}, {"$group": {"_id": None, "count": {"$sum": {"$size": "$reviews"}}}},
            ]).to_list(length=1),
            self.registry.find_one({"_id": identity(user_id, marketplace), "seeded_at": {"$exists": True}},
                                   {"_id": 1}),
        )
        return {"marketplace": marketplace, "marketplace_id": MARKETPLACE_IDS.get(marketplace), **MARKETS[marketplace],
                "counts": {"products": products, "reviews": reviews[0]["count"] if reviews else 0,
                           "keywords": keywords}, "seeded": seeded is not None}

    async def list_records(self, user_id: str, marketplace: AmazonMarket, kind: Resource,
                           text: str, limit: int, offset: int) -> dict:
        scope = self._scope(user_id, marketplace)
        text_filter = _text_filter(kind, text)
        if kind == "reviews":
            pipeline = [{"$match": scope}, {"$unwind": "$reviews"}, {"$replaceWith": "$reviews"}]
            if text_filter:
                pipeline.append({"$match": text_filter})
            pipeline.append({"$facet": {
                "items": [{"$sort": {"data.captured_at": -1, "id": 1}}, {"$skip": offset}, {"$limit": limit}],
                "total": [{"$count": "value"}],
            }})
            result = (await self.products.aggregate(pipeline).to_list(length=1))[0]
            return {"items": result["items"], "total": result["total"][0]["value"] if result["total"] else 0}
        collection = self._collection(kind)
        query = {**scope, **text_filter}
        rows, total = await asyncio.gather(
            collection.find(query, {"reviews": 0}).sort([("updated_at", -1), ("_id", 1)])
            .skip(offset).limit(limit).to_list(length=limit), collection.count_documents(query),
        )
        return {"items": [_present(row) for row in rows], "total": total}

    async def get(self, user_id: str, marketplace: AmazonMarket, kind: Resource, record_id: str) -> dict:
        scope = self._scope(user_id, marketplace)
        if kind == "reviews":
            row = await self.products.find_one({**scope, "reviews.id": record_id},
                                               {"reviews": {"$elemMatch": {"id": record_id}}})
            if row:
                return row["reviews"][0]
        else:
            row = await self._collection(kind).find_one({**scope, "_id": record_id}, {"reviews": 0})
            if row:
                return _present(row)
        raise MissingRecord("未找到该记录")

    async def create(self, user_id: str, marketplace: AmazonMarket, data: Record) -> dict:
        data = normalize_record_identifiers(marketplace, data)
        scope = self._scope(user_id, marketplace)
        if isinstance(data, Review):
            row = _entry(uuid4().hex, data)
            parent = {**scope, "_id": identity(user_id, marketplace, data.asin)}
            result = await self.products.update_one(
                {**parent, f"reviews.{MAX_REVIEWS_PER_PRODUCT - 1}": {"$exists": False}},
                {"$push": {"reviews": row}},
            )
            if not result.modified_count:
                if await self.products.find_one(parent, {"_id": 1}):
                    raise RecordConflict(f"每个商品最多维护 {MAX_REVIEWS_PER_PRODUCT} 条评论样本")
                raise MissingRecord("请先在当前站点登记该商品编号")
            return row
        await self.ensure_indexes()
        if isinstance(data, Product):
            row = _entry(identity(user_id, marketplace, data.asin), data)
            extra = {"reviews": []}
            collection = self.products
        else:
            row = _entry(uuid4().hex, data)
            extra = {"term_key": normalize_keyword(data.keyword)}
            collection = self.keywords
        try:
            await collection.insert_one({**scope, **row, **extra, "_id": row["id"]})
        except DuplicateKeyError as exc:
            raise RecordConflict("当前站点已存在相同 ASIN、SKU 或关键词") from exc
        await self._activate_market(user_id, marketplace)
        return row

    async def update(self, user_id: str, marketplace: AmazonMarket, kind: Resource, record_id: str,
                     revision: int, data: Record) -> dict:
        data = normalize_record_identifiers(marketplace, data)
        scope = self._scope(user_id, marketplace)
        current = await self.get(user_id, marketplace, kind, record_id)
        if current["revision"] != revision:
            raise RecordConflict("记录已更新，请刷新后重试")
        if isinstance(data, (Product, Review)) and data.asin != current["data"]["asin"]:
            raise RecordConflict("已登记的商品编号固定，修改时请保留原编号")
        payload = data.model_dump(mode="json")
        now = datetime.now(timezone.utc)
        if isinstance(data, Review):
            found = await self.products.find_one_and_update(
                {**scope, "reviews": {"$elemMatch": {"id": record_id, "revision": revision}}},
                {"$set": {"reviews.$.data": payload, "reviews.$.updated_at": now},
                 "$inc": {"reviews.$.revision": 1}}, return_document=ReturnDocument.AFTER,
                projection={"reviews": 1},
            )
            if found:
                return next(review for review in found["reviews"] if review["id"] == record_id)
        else:
            updates = {"data": payload, "updated_at": now}
            if isinstance(data, Keyword):
                updates["term_key"] = normalize_keyword(data.keyword)
            try:
                found = await self._collection(kind).find_one_and_update(
                    {**scope, "_id": record_id, "revision": revision},
                    {"$set": updates, "$inc": {"revision": 1}}, return_document=ReturnDocument.AFTER,
                    projection={"reviews": 0},
                )
            except DuplicateKeyError as exc:
                raise RecordConflict("当前站点已存在相同 SKU 或关键词") from exc
            if found:
                return _present(found)
        raise RecordConflict("记录已更新或删除，请刷新后重试")

    async def delete(self, user_id: str, marketplace: AmazonMarket, kind: Resource,
                     record_id: str, revision: int) -> None:
        scope = self._scope(user_id, marketplace)
        if kind == "reviews":
            match = {"id": record_id, "revision": revision}
            result = await self.products.update_one({**scope, "reviews": {"$elemMatch": match}},
                                                    {"$pull": {"reviews": match}})
            if result.modified_count:
                return
        else:
            query = {**scope, "_id": record_id, "revision": revision}
            if kind == "products":
                query["reviews.0"] = {"$exists": False}
            result = await self._collection(kind).delete_one(query)
            if result.deleted_count:
                return
        current = await self.get(user_id, marketplace, kind, record_id)
        if kind == "products" and current["revision"] == revision:
            raise RecordConflict("该商品仍有关联评论，请先删除这些评论")
        raise RecordConflict("记录已更新，请刷新后重试")

    async def seed(self, user_id: str, marketplace: AmazonMarket) -> dict:
        from .seed import seed_dataset

        scope = self._scope(user_id, marketplace)
        fixture = seed_dataset(marketplace)
        dataset = {kind: [normalize_record_identifiers(marketplace, model.model_validate(row))
                          for row in fixture[kind]]
                   for kind, model in RESOURCE_MODELS.items()}
        reviews = defaultdict(list)
        for review in dataset["reviews"]:
            key = identity(user_id, marketplace, "seed-review", review.model_dump(mode="json"))
            reviews[review.asin].append(_entry(key, review))
        products = []
        for product in dataset["products"]:
            record_id = identity(user_id, marketplace, product.asin)
            products.append(UpdateOne({"_id": record_id}, {"$setOnInsert": {
                **scope, **_entry(record_id, product), "reviews": reviews[product.asin],
            }}, upsert=True))
        keywords = []
        for keyword in dataset["keywords"]:
            term_key = normalize_keyword(keyword.keyword)
            key = identity(user_id, marketplace, "seed-keyword", term_key)
            keywords.append(UpdateOne(
                {**scope, "$or": [{"_id": key}, {"term_key": term_key}]},
                {"$setOnInsert": {**scope, **_entry(key, keyword), "_id": key, "term_key": term_key}},
                upsert=True,
            ))
        await self.ensure_indexes()
        try:
            await self.products.bulk_write(products, ordered=False)
            await self.keywords.bulk_write(keywords, ordered=False)
        except BulkWriteError as exc:
            errors = (exc.details or {}).get("writeErrors", [])
            if errors and all(error["code"] == 11000 for error in errors):
                raise RecordConflict("种子数据遇到重复的 SKU 或关键词，可在检查后重试，已有记录会保留") from exc
            raise
        await self._activate_market(user_id, marketplace, seeded=True)
        return await self.status(user_id, marketplace)

    async def feed(self, user_id: str, marketplace: AmazonMarket, kind: str, *,
                   asins: list[str] | None = None, seed_keywords: list[str] | None = None) -> list[dict]:
        scope = self._scope(user_id, marketplace)
        if kind == "keywords":
            seeds = [normalize_keyword(word.strip()) for word in seed_keywords or [] if word.strip()]
            rows = []
            async for row in self.keywords.find(scope, {"data": 1, "term_key": 1}).sort("term_key", 1):
                data = row["data"]
                if not seeds or any(seed in row["term_key"] or row["term_key"] in seed for seed in seeds):
                    rows.append(keyword_row(data))
                    if len(rows) == FEED_LIMIT:
                        break
            return rows
        if asins:
            scope["data.asin"] = {"$in": asins}
        if kind == "competitors":
            products = await self.products.find(scope, {"data": 1}).sort("data.asin", 1).limit(FEED_LIMIT).to_list(
                length=FEED_LIMIT,
            )
            return [competitor_row(product["data"]) for product in products]
        return await self.products.aggregate([
            {"$match": scope}, {"$unwind": "$reviews"}, {"$sort": {"reviews.data.captured_at": -1, "reviews.id": 1}},
            {"$limit": FEED_LIMIT}, {"$replaceWith": "$reviews.data"},
            {"$project": {"_id": 0, "asin": 1, "content": 1, "rating": 1, "captured_at": 1}},
        ]).to_list(length=FEED_LIMIT)
