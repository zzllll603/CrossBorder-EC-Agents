"""Authenticated maintenance and read-only feed for Amazon simulation data."""

from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Path, Query
from pydantic import BaseModel, StringConstraints, ValidationError

from ...amazon_simulator.models import (
    RESOURCE_MODELS, AmazonMarket, Edit, InvalidMarketplaceRecord, Record, RecordPage, Resource, StoredRecord,
)
from ...amazon_simulator.store import MissingRecord, RecordConflict, SimulatorStore
from ...ecommerce.catalog import MarketItemID, normalize_market_item_ids
from ..auth import CurrentUser
from ..web_config import get_db

router = APIRouter(prefix="/api/amazon-simulator", tags=["amazon-simulator"])
RecordID = Annotated[str, Path(pattern=r"^(?:[a-f0-9]{32}|[a-f0-9]{64})$")]
SeedKeyword = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]


class Counts(BaseModel):
    products: int
    reviews: int
    keywords: int


class MarketStatus(BaseModel):
    marketplace: AmazonMarket
    marketplace_id: str | None
    locale: str
    currency: str
    language: str
    counts: Counts
    seeded: bool


def get_store() -> SimulatorStore:
    return SimulatorStore(get_db())


Store = Annotated[SimulatorStore, Depends(get_store)]


def _check_resource(kind: Resource, data: Record) -> None:
    if not isinstance(data, RESOURCE_MODELS[kind]):
        raise HTTPException(422, "记录字段与资源类型不一致")


@router.get("/feed/{kind}")
async def read_feed(kind: Literal["competitors", "keywords", "reviews"], marketplace: AmazonMarket,
                    user_id: CurrentUser, store: Store, category: Literal["women_watches"] = "women_watches",
                    asin: Annotated[list[MarketItemID] | None, Query(max_length=10)] = None,
                    keyword: Annotated[list[SeedKeyword] | None, Query(max_length=12)] = None):
    try:
        asin = normalize_market_item_ids(marketplace, asin) if asin is not None else None
    except ValidationError as exc:
        raise HTTPException(422, "Amazon ASIN 须为 10 位字母或数字") from exc
    if not await store.available(user_id, marketplace):
        raise HTTPException(404, "当前账号的站点模拟数据尚未初始化")
    return {"source": "simulator", "simulated": True, "items": await store.feed(
        user_id, marketplace, kind, asins=asin, seed_keywords=keyword,
    )}


@router.get("/{marketplace}", response_model=MarketStatus)
async def market_status(marketplace: AmazonMarket, user_id: CurrentUser, store: Store):
    return await store.status(user_id, marketplace)


@router.post("/{marketplace}/seed", response_model=MarketStatus)
async def seed(marketplace: AmazonMarket, user_id: CurrentUser, store: Store):
    try:
        return await store.seed(user_id, marketplace)
    except RecordConflict as exc:
        raise HTTPException(409, str(exc)) from exc


@router.get("/{marketplace}/{kind}", response_model=RecordPage)
async def list_records(marketplace: AmazonMarket, kind: Resource, user_id: CurrentUser, store: Store,
                       q: Annotated[str, Query(max_length=120)] = "",
                       limit: Annotated[int, Query(ge=1, le=100)] = 25,
                       offset: Annotated[int, Query(ge=0, le=100_000)] = 0):
    return await store.list_records(user_id, marketplace, kind, q.strip(), limit, offset)


@router.get("/{marketplace}/{kind}/{record_id}", response_model=StoredRecord)
async def get_record(marketplace: AmazonMarket, kind: Resource, record_id: RecordID,
                     user_id: CurrentUser, store: Store):
    try:
        return await store.get(user_id, marketplace, kind, record_id)
    except MissingRecord as exc:
        raise HTTPException(404, str(exc)) from exc


@router.post("/{marketplace}/{kind}", response_model=StoredRecord, status_code=201)
async def create_record(marketplace: AmazonMarket, kind: Resource, data: Record,
                        user_id: CurrentUser, store: Store):
    _check_resource(kind, data)
    try:
        return await store.create(user_id, marketplace, data)
    except InvalidMarketplaceRecord as exc:
        raise HTTPException(422, str(exc)) from exc
    except MissingRecord as exc:
        raise HTTPException(404, str(exc)) from exc
    except RecordConflict as exc:
        raise HTTPException(409, str(exc)) from exc


@router.put("/{marketplace}/{kind}/{record_id}", response_model=StoredRecord)
async def update_record(marketplace: AmazonMarket, kind: Resource, record_id: RecordID, edit: Edit,
                        user_id: CurrentUser, store: Store):
    _check_resource(kind, edit.data)
    try:
        return await store.update(user_id, marketplace, kind, record_id, edit.revision, edit.data)
    except InvalidMarketplaceRecord as exc:
        raise HTTPException(422, str(exc)) from exc
    except MissingRecord as exc:
        raise HTTPException(404, str(exc)) from exc
    except RecordConflict as exc:
        raise HTTPException(409, str(exc)) from exc


@router.delete("/{marketplace}/{kind}/{record_id}", status_code=204)
async def delete_record(marketplace: AmazonMarket, kind: Resource, record_id: RecordID,
                        revision: Annotated[int, Query(ge=1)], user_id: CurrentUser, store: Store):
    try:
        await store.delete(user_id, marketplace, kind, record_id, revision)
    except MissingRecord as exc:
        raise HTTPException(404, str(exc)) from exc
    except RecordConflict as exc:
        raise HTTPException(409, str(exc)) from exc
