"""Licensed store documents use a separate RAG namespace from personal uploads."""

import asyncio
from datetime import date, datetime, timezone
from typing import Annotated, Literal
from uuid import uuid4

from fastapi import APIRouter, Form, UploadFile, Query
from pydantic import BaseModel, Field

from ...ecommerce.operations import service as ops
from ...ecommerce.rag.config import MARKET_LOCALE, MAX_FILE_BYTES, DocType
from ...ecommerce.rag.service import get_knowledge_service
from ..auth import CurrentUser
from .operations import OperationsRoute

router = APIRouter(prefix="/api/v1/stores/{store}/knowledge", route_class=OperationsRoute)


def document_scope(user, store, role):
    a = ops.access(user)
    a.check(store, role)
    with ops.db().transaction() as c:
        c.execute(
            "SELECT marketplace FROM store_marketplace WHERE tenant_id=%s AND store_code=%s",
            (a.tenant, store),
        )
        market = c.fetchone()
        ops.require(market and market["marketplace"] in MARKET_LOCALE)
    return a, "store:" + ops.digest([a.tenant, store]), market["marketplace"]


@router.post("/documents", status_code=202)
async def upload(
    store: str,
    user: CurrentUser,
    file: UploadFile,
    source_ref: Annotated[str, Form(min_length=1, max_length=400)],
    valid_from: Annotated[date, Form()],
    expires_at: Annotated[date, Form()],
    permission_scope: Annotated[Literal["STORE_RAG_EMBED_RERANK"], Form()],
    doc_type: Annotated[DocType, Form()],
    sku: Annotated[str | None, Form(max_length=128)] = None,
):
    a, namespace, market = await asyncio.to_thread(document_scope, user, store, "manage_knowledge")
    ops.require(
        valid_from < expires_at and expires_at > datetime.now(timezone.utc).date(), "许可有效期无效", 422
    )
    scope = dict(
        marketplace=market,
        locale=MARKET_LOCALE[market],
        sku=sku,
        doc_type=doc_type,
        license=dict(
            tenant_id=a.tenant,
            store_code=store,
            source_ref=source_ref,
            permission_scope=permission_scope,
            valid_from=valid_from.isoformat(),
            expires_at=expires_at.isoformat(),
            granted_by=user,
        ),
    )

    def product_exists():
        with ops.db().transaction() as c:
            return ops.products(c, a, store, sku)

    async def lookup(*_):
        return await asyncio.to_thread(product_exists)

    try:
        body = await file.read(MAX_FILE_BYTES + 1)
        row = await get_knowledge_service().upload(
            namespace, scope, file.filename or "", body, "", doc_id=uuid4().hex, product_lookup=lookup
        )
    except ValueError as exc:
        raise ops.Problem(str(exc), 422) from exc
    finally:
        await file.close()
    return dict(id=row["id"], version=row["version"], status=row["status"])


@router.get("/documents")
def documents(
    store: str, user: CurrentUser, offset: int = Query(0, ge=0), limit: int = Query(50, gt=0, le=100)
):
    a, namespace, _ = document_scope(user, store, "read")
    with ops.db().transaction() as c:
        c.execute(
            "SELECT doc_id,version,source_uri,permission_scope,valid_from,expires_at,index_state,"
            "deleted_at,purged_at FROM knowledge_document WHERE namespace=%s AND tenant_id=%s "
            "AND store_code=%s ORDER BY doc_id,version DESC LIMIT %s OFFSET %s",
            (namespace, a.tenant, store, limit, offset),
        )
        return c.fetchall()


class Search(BaseModel):
    query: str = Field(min_length=2, max_length=600)
    sku: str | None = Field(None, max_length=128)


@router.post("/search")
async def search(store: str, user: CurrentUser, body: Search):
    _, namespace, market = await asyncio.to_thread(document_scope, user, store, "agent")
    ops.access(user).check(store)
    result = await get_knowledge_service().search(namespace, market, body.sku, body.query)
    current = ops.access(user)
    current.check(store)
    current.check(store, "agent")
    ops.require(namespace == "store:" + ops.digest([current.tenant, store]))
    return result


@router.delete("/documents/{doc_id}", status_code=202)
def remove(store: str, user: CurrentUser, doc_id: str, version: int = Query(ge=1)):
    _, namespace, _ = document_scope(user, store, "manage_knowledge")
    from ...ecommerce.rag.config import RagConflict

    try:
        archived = get_knowledge_service().metadata.archive(namespace, doc_id, version)
    except RagConflict as exc:
        raise ops.Problem(str(exc), 409) from exc
    ops.require(archived)
    return {"status": "CLEANUP_QUEUED"}
