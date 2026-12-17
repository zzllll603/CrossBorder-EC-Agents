"""Executable, immutable Listing policy versions and their provenance."""
from datetime import date, datetime, timezone
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from .catalog import DEMO_LISTING_LIMITS, MARKETS, Marketplace, ProductCategory
from .repository import identity

PolicyTerm = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)]


class ListingPolicyInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    marketplace: Marketplace
    category: ProductCategory = "women_watches"
    version: Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,49}$")]
    effective_date: date
    reference: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=500)]
    title_max_chars: int = Field(ge=1, le=1000)
    bullet_max_chars: int = Field(ge=1, le=1000)
    description_max_chars: int = Field(ge=1, le=5000)
    required_phrases: list[PolicyTerm] = Field(default_factory=list, max_length=30)
    banned_phrases: list[PolicyTerm] = Field(default_factory=list, max_length=50)
    minimum_quality_score: int = Field(default=3, ge=1, le=5)


class ListingPolicy(ListingPolicyInput):
    id: str
    locale: str
    source: str

    @property
    def field_limits(self) -> dict[str, int]:
        return {"title": self.title_max_chars, "bullets": self.bullet_max_chars,
                "description": self.description_max_chars}


def demo_policy(marketplace: Marketplace, category: ProductCategory = "women_watches") -> ListingPolicy:
    return ListingPolicy(
        id=f"demo-{marketplace.lower()}-{category}-v1", marketplace=marketplace, category=category,
        locale=MARKETS[marketplace]["locale"], source="demo", version="demo-v1",
        effective_date=date(2000, 1, 1), reference="本地演示规则",
        title_max_chars=DEMO_LISTING_LIMITS["title"], bullet_max_chars=DEMO_LISTING_LIMITS["bullets"],
        description_max_chars=DEMO_LISTING_LIMITS["description"],
    )


class PolicyVersionConflict(ValueError):
    pass


class ListingPolicyStore:
    def __init__(self, db):
        self.collection = db.ec_listing_policies

    async def put(self, user_id: str, payload: ListingPolicyInput) -> ListingPolicy:
        policy_id = identity(user_id, payload.marketplace, payload.category, payload.version)
        policy = ListingPolicy(
            **payload.model_dump(), id=policy_id, locale=MARKETS[payload.marketplace]["locale"], source="import",
        )
        serialized = policy.model_dump(mode="json")
        await self.collection.update_one(
            {"_id": policy_id}, {"$setOnInsert": {"user_id": user_id, "policy": serialized,
                                                 "created_at": datetime.now(timezone.utc)}},
            upsert=True,
        )
        saved = await self.collection.find_one({"_id": policy_id, "user_id": user_id}, {"policy": 1})
        if saved["policy"] != serialized:
            raise PolicyVersionConflict("此版本的规则已存在，请使用新版本号")
        return policy

    async def active(self, user_id: str, marketplace: Marketplace, category: ProductCategory = "women_watches",
                     on_date: date | None = None) -> ListingPolicy:
        day = on_date or datetime.now(timezone.utc).date()
        document = await self.collection.find_one(
            {"user_id": user_id, "policy.marketplace": marketplace, "policy.category": category,
             "policy.effective_date": {"$lte": day.isoformat()}},
            {"_id": 0, "policy": 1}, sort=[("policy.effective_date", -1), ("created_at", -1), ("_id", 1)],
        )
        return ListingPolicy.model_validate(document["policy"]) if document else demo_policy(marketplace, category)

    async def versions(self, user_id: str, marketplace: Marketplace, category: ProductCategory) -> list[dict]:
        documents = await self.collection.find(
            {"user_id": user_id, "policy.marketplace": marketplace, "policy.category": category},
            {"_id": 0, "policy": 1},
        ).sort([("policy.effective_date", -1), ("created_at", -1), ("_id", 1)]).limit(50).to_list(length=50)
        return [doc["policy"] for doc in documents]
