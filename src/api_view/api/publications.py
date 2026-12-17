"""Authenticated, per-product publication controls."""
from typing import Annotated

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field, StrictBool

from ..auth import CurrentUser
from ..web_config import get_db
from ...ecommerce.catalog import Marketplace, SKU
from ...ecommerce.publications import Publications, PublishError

router = APIRouter(prefix="/api/ecommerce/publications", tags=["publications"])
Digest = Annotated[str, Field(pattern="^[a-f0-9]{64}$")]


class PublicationRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    marketplace: Marketplace
    sku: SKU
    shop_id: str = Field(pattern=r"^[A-Za-z0-9_-]{1,50}$")
    version: Digest
    live: StrictBool
    # Explicit null opts into the next approval. Missing fields fail validation.
    draft_id: Digest | None


@router.get("/options")
async def options(user_id: CurrentUser, marketplace: Marketplace, sku: SKU):
    try:
        return await Publications(get_db()).options(user_id, marketplace, sku)
    except PublishError as exc:
        raise HTTPException(409, str(exc)) from None


@router.get("")
async def history(user_id: CurrentUser, marketplace: Marketplace, sku: SKU | None = None,
                  offset: int = Query(0, ge=0, le=100000), limit: int = Query(50, ge=1, le=100)):
    return await Publications(get_db()).history(user_id, marketplace, sku, offset, limit)


@router.post("", status_code=202)
async def enqueue(user_id: CurrentUser, request: PublicationRequest):
    try:
        return await Publications(get_db()).enqueue(user_id, **request.model_dump())
    except PublishError as exc:
        raise HTTPException(409, str(exc)) from None


@router.post("/{job_id}/cancel", status_code=204)
async def cancel(user_id: CurrentUser, job_id: str):
    try:
        await Publications(get_db()).cancel(user_id, job_id)
    except PublishError as exc:
        raise HTTPException(409, str(exc)) from None


@router.post("/{job_id}/recheck", status_code=204)
async def recheck(user_id: CurrentUser, job_id: str):
    try:
        await Publications(get_db()).recheck(user_id, job_id)
    except PublishError as exc:
        raise HTTPException(409, str(exc)) from None
