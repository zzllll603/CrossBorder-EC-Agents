
"""跨境产品目录、文档入库和知识检索 HTTP 接口。"""
import asyncio
from hashlib import sha256
from typing import Annotated, Literal
from urllib.parse import quote

from fastapi import APIRouter, File, Form, HTTPException, Query, UploadFile
from fastapi.responses import Response
from pydantic import BaseModel, Field, StringConstraints

from ...ecommerce.catalog import DEMO_FACTS, ProductFacts, SKU
from ...ecommerce.knowledge import answer_knowledge, retrieve
from ...ecommerce.rag.config import (
    DocType, KIND_TYPES, Locale, MARKET_LOCALE, MAX_FILE_BYTES, RagConflict, RagError, RagMarketplace,
)
from ...ecommerce.rag.service import get_knowledge_service
from ...ecommerce.repository import AmbiguousProductSKU, get_repository
from ..auth import CurrentUser

router = APIRouter(prefix="/api/ecommerce", tags=["ecommerce"])
rag_router = APIRouter(prefix="/api/v1/knowledge", tags=["knowledge"])
Market = RagMarketplace


@router.get("/products/template")
async def product_template(user_id: CurrentUser):
    return {"facts": DEMO_FACTS}


@router.get("/products/{sku}")
async def get_product(sku: SKU, user_id: CurrentUser, marketplace: Market | None = None):
    try:
        product = await get_repository().product(user_id, sku, marketplace)
    except AmbiguousProductSKU as exc:
        raise HTTPException(409, str(exc)) from exc
    if product is None:
        raise HTTPException(404, "未找到产品")
    return product


@router.put("/products")
async def put_product(facts: ProductFacts, user_id: CurrentUser):
    await get_repository().put_product(user_id, facts)
    return {"source": "catalog", "facts": facts}


def summary(row):
    fields = ("id", "name", "marketplace", "sku", "locale", "doc_type", "version", "label",
              "status", "error_code", "chunk_count", "uploaded_at", "indexed_at", "deleted_at")
    return {**{key: row.get(key) for key in fields},
            "kind": next(kind for kind, types in KIND_TYPES.items() if row["doc_type"] in types),
            "semantic_index_status": {
                "COMPLETED": "ready", "FAILED": "needs_index",
            }.get(row["status"], "processing")}


async def _upload(file, user_id, scope, note, label, doc_id=None, expected=None):
    try:
        body = await file.read(MAX_FILE_BYTES + 1)
    finally:
        await file.close()
    if len(body) > MAX_FILE_BYTES:
        raise HTTPException(413, "文件超过 25 MB")
    try:
        row = await get_knowledge_service().upload(
            user_id, scope, file.filename or "", body, note, label, doc_id, expected,
            product_lookup=get_repository().product,
        )
    except RagConflict as exc:
        raise HTTPException(409, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    return summary(row)


@rag_router.post("/documents", status_code=202)
@router.post("/knowledge", status_code=202)
async def upload_knowledge(
    file: Annotated[UploadFile, File()], marketplace: Annotated[Market, Form()], user_id: CurrentUser,
    sku: Annotated[SKU | None, Form()] = None, product_id: Annotated[SKU | None, Form()] = None,
    locale: Annotated[Locale | None, Form()] = None, doc_type: Annotated[DocType | None, Form()] = None,
    kind: Annotated[Literal["product", "policy", "keywords", "research"] | None, Form()] = None,
    version: Annotated[str | None, Form(max_length=80)] = None, note: Annotated[str, Form(max_length=10000)] = "",
):
    if sku and product_id and sku != product_id:
        raise HTTPException(422, "SKU 与 product_id 不一致")
    if not doc_type and not kind:
        raise HTTPException(422, "请提供 doc_type")
    if kind and doc_type and doc_type not in KIND_TYPES[kind]:
        raise HTTPException(422, "资料类型与类别不一致")
    scope = {"marketplace": marketplace, "locale": locale or MARKET_LOCALE[marketplace],
             "sku": product_id or sku, "doc_type": doc_type or KIND_TYPES[kind][0]}
    return await _upload(file, user_id, scope, note, version)


@rag_router.get("/documents")
@router.get("/knowledge")
async def list_knowledge(user_id: CurrentUser, archived: bool = False,
                         limit: Annotated[int, Query(ge=1, le=100)] = 50,
                         offset: Annotated[int, Query(ge=0)] = 0):
    rows = await asyncio.to_thread(get_knowledge_service().metadata.documents, user_id, archived, limit, offset)
    return {"documents": [summary(row) for row in rows],
            "next_offset": offset + limit if len(rows) == limit else None}


async def _owned_versions(user_id, document_id, version=None):
    rows = await asyncio.to_thread(get_knowledge_service().metadata.versions, user_id, document_id, version)
    if not rows:
        raise HTTPException(404, "未找到资料版本")
    return rows


@rag_router.get("/documents/{document_id}")
async def get_document(document_id: str, user_id: CurrentUser):
    return summary((await _owned_versions(user_id, document_id))[0])


@rag_router.put("/documents/{document_id}", status_code=202)
@router.put("/knowledge/{document_id}", status_code=202)
async def replace_knowledge(document_id: str, user_id: CurrentUser, version: Annotated[int, Form(ge=1)],
                            file: Annotated[UploadFile, File()], note: Annotated[str, Form(max_length=10000)] = "",
                            label: Annotated[str | None, Form(max_length=80)] = None):
    current = (await _owned_versions(user_id, document_id))[0]
    scope = {key: current[key] for key in ("marketplace", "locale", "sku", "doc_type")}
    return await _upload(file, user_id, scope, note, label, document_id, version)


@rag_router.delete("/documents/{document_id}", status_code=204)
@router.delete("/knowledge/{document_id}", status_code=204)
async def archive_knowledge(document_id: str, user_id: CurrentUser, version: Annotated[int, Query(ge=1)]):
    try:
        found = await asyncio.to_thread(get_knowledge_service().metadata.archive, user_id, document_id, version)
    except RagConflict as exc:
        raise HTTPException(409, str(exc)) from exc
    if not found:
        raise HTTPException(404, "未找到活跃资料")
    return Response(status_code=204)


@rag_router.get("/documents/{document_id}/versions")
@router.get("/knowledge/{document_id}/versions")
async def versions(document_id: str, user_id: CurrentUser):
    return {"versions": [summary(row) for row in await _owned_versions(user_id, document_id)]}


@rag_router.get("/documents/{document_id}/download")
@router.get("/knowledge/{document_id}/download")
async def download(document_id: str, user_id: CurrentUser, version: Annotated[int | None, Query(ge=1)] = None):
    record = (await _owned_versions(user_id, document_id, version))[0]
    if version is None and record["deleted_at"]:
        raise HTTPException(404, "请指定归档资料的版本")
    body = await asyncio.to_thread(get_knowledge_service().originals.get, record["object_key"])
    if sha256(body).hexdigest() != record["digest"]:
        raise RagError("ORIGINAL_HASH_MISMATCH")
    return Response(body, media_type="application/octet-stream", headers={
        "Content-Disposition": f"attachment; filename*=UTF-8''{quote(record['name'], safe='')}",
        "X-Content-Type-Options": "nosniff",
    })


@rag_router.post("/documents/{document_id}/retry", status_code=202)
async def retry(document_id: str, user_id: CurrentUser):
    await _owned_versions(user_id, document_id)
    if not await asyncio.to_thread(get_knowledge_service().metadata.retry, user_id, document_id):
        raise HTTPException(409, "仅可重试最近一次失败的入库版本")
    return {"status": "UPLOADED"}


class SearchInput(BaseModel):
    question: Annotated[str, StringConstraints(strip_whitespace=True, min_length=2, max_length=600)]
    marketplace: Market
    product_id: SKU | None = None
    locale: Locale | None = None
    reply_locale: Locale = "zh-CN"
    kinds: list[Literal["product", "policy", "keywords", "research"]] | None = Field(
        default=None, min_length=1, max_length=4,
    )


@rag_router.post("/search")
async def search(request: SearchInput, user_id: CurrentUser):
    return await retrieve(get_repository(), user_id, request.marketplace, request.product_id, request.question,
                          kinds=request.kinds, locale=request.locale)


@rag_router.post("/answer")
async def answer(request: SearchInput, user_id: CurrentUser):
    return await answer_knowledge(get_repository(), user_id, request.marketplace, request.product_id, request.question,
                                  kinds=request.kinds, locale=request.locale, reply_locale=request.reply_locale)


@router.get("/listings")
async def list_approved(user_id: CurrentUser):
    return {"listings": await get_repository().approved_listings(user_id)}
