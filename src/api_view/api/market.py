"""Authenticated datasets, Listing policies and structured product imports."""
import asyncio
from csv import Error as CSVError
from typing import Annotated
from zipfile import BadZipFile

from fastapi import APIRouter, File, HTTPException, UploadFile
from pydantic import BaseModel, Field, StringConstraints, ValidationError

from ...ecommerce.catalog import MarketItemID, Marketplace, ProductCategory
from ...ecommerce.market import DatasetKind, MAX_ROWS, MarketService, MarketSource, MarketStore, validate_rows
from ...ecommerce.policies import ListingPolicyInput, ListingPolicyStore, PolicyVersionConflict
from ...ecommerce.product_import import MAX_PRODUCT_IMPORT_BYTES, ProductImportError, parse_product_table, put_products
from ..auth import CurrentUser
from ..web_config import get_db

router = APIRouter(prefix="/api/ecommerce", tags=["ecommerce-data"])


class DatasetImport(BaseModel):
    marketplace: Marketplace
    reference: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=500)]
    records: list[dict] = Field(min_length=1, max_length=MAX_ROWS)


class MarketQuery(BaseModel):
    marketplace: Marketplace
    source: MarketSource = "auto"
    asins: list[MarketItemID] = Field(default_factory=list, max_length=10)
    seed_keywords: list[Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]] = Field(
        default_factory=list, max_length=12,
    )
    limit: int = Field(default=10, ge=1, le=100)


@router.post("/market/{kind}/import", status_code=201)
async def import_market_data(kind: DatasetKind, body: DatasetImport, user_id: CurrentUser):
    try:
        rows = validate_rows(kind, body.records, body.marketplace)
    except ValidationError as exc:
        raise HTTPException(422, detail=[
            {"loc": ["records", *error["loc"]], "msg": error["msg"], "type": error["type"]}
            for error in exc.errors()
        ]) from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    return await MarketStore(get_db()).import_records(user_id, body.marketplace, kind, body.reference, rows)


@router.post("/market/{kind}/query")
async def query_market_data(kind: DatasetKind, body: MarketQuery, user_id: CurrentUser):
    result = await MarketService(MarketStore(get_db())).query(
        user_id, kind, body.marketplace, source=body.source, asins=body.asins,
        seed_keywords=body.seed_keywords, limit=body.limit,
    )
    if result.get("error") == "MARKET_PROVIDER_UNAVAILABLE":
        raise HTTPException(502, result)
    if result.get("error") == "MARKET_SIMULATOR_UNAVAILABLE":
        raise HTTPException(503, result)
    if result.get("error") == "INVALID_MARKET_ITEM_ID":
        raise HTTPException(422, result["message"])
    if result.get("error"):
        raise HTTPException(404, result)
    return result


@router.post("/listing-policies", status_code=201)
async def import_listing_policy(body: ListingPolicyInput, user_id: CurrentUser):
    try:
        return await ListingPolicyStore(get_db()).put(user_id, body)
    except PolicyVersionConflict as exc:
        raise HTTPException(409, str(exc)) from exc


@router.get("/listing-policies/{marketplace}")
async def get_listing_policies(marketplace: Marketplace, user_id: CurrentUser,
                               category: ProductCategory = "women_watches"):
    store = ListingPolicyStore(get_db())
    active, versions = await asyncio.gather(store.active(user_id, marketplace, category),
                                           store.versions(user_id, marketplace, category))
    return {"active": active, "versions": versions}


@router.post("/products/import", status_code=201)
async def import_product_facts(file: Annotated[UploadFile, File()], user_id: CurrentUser):
    try:
        raw = await file.read(MAX_PRODUCT_IMPORT_BYTES + 1)
    finally:
        await file.close()
    if len(raw) > MAX_PRODUCT_IMPORT_BYTES:
        raise HTTPException(413, "产品表超过 2 MB")
    try:
        products = await asyncio.to_thread(parse_product_table, file.filename or "", raw)
    except ProductImportError as exc:
        raise HTTPException(422, {"message": str(exc), "issues": exc.issues}) from exc
    except (OSError, ValueError, BadZipFile, CSVError) as exc:
        raise HTTPException(422, "无法读取产品表，请检查文件格式") from exc
    skus = await put_products(user_id, products)
    return {"count": len(skus), "skus": skus}
