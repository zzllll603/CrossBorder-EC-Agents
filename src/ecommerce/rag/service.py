"""可持久化资料入库及限定业务范围的检索。"""
import asyncio
from functools import lru_cache
from hashlib import sha256
import json
from pathlib import PurePosixPath

from .config import KIND_TYPES, MARKET_LOCALE, MAX_FILE_BYTES, RagConflict, RagError, Settings
from .metadata import Metadata
from .parsing import SUPPORTED, parse_chunks
from .providers import DashScope, MilvusIndex, OriginalFiles


def document_id(tenant, *fields):
    return sha256(json.dumps([tenant, *fields], ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def context_rows(matches):
    return [{key: row[key] for key in ("citation", "text", "document", "section", "location",
                                      "page", "version", "doc_type", "marketplace", "locale")}
            for row in matches]


class KnowledgeService:
    def __init__(self, settings):
        self.metadata = Metadata(settings)
        self.originals = OriginalFiles(settings)
        self.index = MilvusIndex(settings)
        self.model = DashScope(settings)

    async def upload(self, tenant, scope, filename, body, note, label=None, doc_id=None, expected=None, *,
                     product_lookup=None):
        filename = PurePosixPath(filename.replace("\\", "/")).name[:200]
        suffix = PurePosixPath(filename).suffix.lower()
        if not body or len(body) > MAX_FILE_BYTES or suffix not in SUPPORTED:
            raise ValueError("资料需为支持的格式且大小在 1 字节至 25 MB 之间")
        if suffix == ".pdf" and b"%PDF-" not in body[:1024]:
            raise ValueError("PDF 签名无效")
        if suffix in {".xlsx", ".docx"} and not body.startswith(b"PK\x03\x04"):
            raise ValueError("Office 文件签名无效")
        if scope["marketplace"] not in MARKET_LOCALE:
            raise ValueError("不支持该站点")
        if scope["doc_type"] in KIND_TYPES["product"] and not scope["sku"]:
            raise ValueError("产品资料需关联 SKU")
        if scope["doc_type"] in KIND_TYPES["policy"] and scope["sku"]:
            raise ValueError("站点规则不能关联 SKU")
        if scope["sku"]:
            product = await (
                product_lookup(tenant, scope["sku"], scope["marketplace"]) if product_lookup is not None
                else asyncio.to_thread(self.metadata.product, tenant, scope["sku"])
            )
            if not product:
                raise ValueError("当前站点找不到该产品 SKU，请核对商品数据维护中的站点和 SKU")
        digest = sha256(body).hexdigest()
        if not doc_id:
            doc_id = document_id(tenant, scope, digest, label, note)
        key = f"{document_id(tenant)}/{doc_id}/{digest}{suffix}"
        upload = {"name": filename, "object_key": key, "digest": digest, "note": note, "label": label}
        await asyncio.to_thread(self.originals.put, key, body)
        return await asyncio.to_thread(self.metadata.enqueue, tenant, doc_id, scope, upload, expected)

    async def ingest(self, task):
        stage = self.metadata.stage
        body = await asyncio.to_thread(self.originals.get, task["object_key"])
        if sha256(body).hexdigest() != task["digest"]:
            raise RagError("ORIGINAL_HASH_MISMATCH")
        await asyncio.to_thread(stage, task, "CHUNKING")
        try:
            chunks = await asyncio.to_thread(parse_chunks, task["name"], body, task["note"], task["doc_type"])
        except (ValueError, OSError, ImportError) as exc:
            raise RagError(f"DOCUMENT_PARSE_{type(exc).__name__.upper()}") from exc
        vectors = []
        for offset in range(0, len(chunks), 8):
            await asyncio.to_thread(stage, task, "EMBEDDING")
            batch = [f"{chunk.metadata['section']}\n{chunk.page_content}".strip()
                     for chunk in chunks[offset:offset + 8]]
            vectors.extend(await self.model.embeddings(batch))
        dimension = len(vectors[0])
        if any(len(vector) != dimension for vector in vectors):
            raise RagError("DASHSCOPE_INCONSISTENT_DIMENSION")
        await asyncio.to_thread(stage, task, "INDEXING")
        for offset in range(0, len(chunks), 100):
            rows = []
            for i, (chunk, vector) in enumerate(zip(chunks[offset:offset + 100], vectors[offset:offset + 100],
                                                    strict=True), offset + 1):
                rows.append({
                    "tenant": task["tenant"], "index_id": task["index_id"], "doc_id": task["doc_id"],
                    "chunk_id": f"{task['index_id']}:{i}", "product_id": task["sku"] or "",
                    "marketplace": task["marketplace"], "locale": task["locale"], "doc_type": task["doc_type"],
                    "source": task["name"], "text": chunk.page_content, "version": task["version"],
                    "chunk_index": i, **chunk.metadata, "dense_vector": vector,
                })
            await asyncio.to_thread(self.metadata.record_batch, task, rows, "EMBEDDED")
            await self._index_batch(task, rows, dimension)
            await asyncio.to_thread(self.metadata.record_batch, task, rows, "INDEXED")
            await asyncio.to_thread(stage, task, "INDEXING")
        await asyncio.to_thread(self.index.flush, task["locale"])
        await asyncio.to_thread(self.metadata.publish, task, chunks)

    async def _index_batch(self, task, rows, dimension):
        for attempt in range(3):
            try:
                await asyncio.to_thread(self.index.insert, task["locale"], rows, dimension)
                return
            except (OSError, TimeoutError, RagError) as exc:
                if attempt == 2 or isinstance(exc, RagError) and str(exc) != "MILVUS_UNAVAILABLE":
                    raise
                await asyncio.sleep(0.5 * 2 ** attempt)
                await asyncio.to_thread(self.metadata.stage, task, "INDEXING")

    async def purge_licensed(self,row):
        if row["deleted_at"] is None:
            await asyncio.to_thread(self.metadata.archive,row["tenant"],row["doc_id"],row["latest_version"])
        versions = await asyncio.to_thread(self.metadata.versions,row["tenant"],row["doc_id"])
        for version in versions:
            await asyncio.to_thread(self.originals.remove,version["object_key"])
        await asyncio.to_thread(self.metadata.finish_purge,row["doc_id"])

    async def search(self, tenant, marketplace, sku, query, limit=5, *, kinds=None, locale=None,
                     mode="hybrid", rerank=True, evaluation=False):
        locale = locale or MARKET_LOCALE[marketplace]
        types = [typ for kind in (tuple(KIND_TYPES) if kinds is None else kinds) for typ in KIND_TYPES[kind]]
        active = await asyncio.to_thread(self.metadata.active_indexes, tenant, marketplace, locale, sku, types)
        result = {"marketplace": marketplace, "locale": locale, "sku": sku, "matches": [], "truncated": False}
        if not active:
            return {**result, "status": "no_indexed_evidence"}
        vector = [] if mode == "bm25" else (await self.model.embeddings([query], "query"))[0]
        hits = await asyncio.to_thread(self.index.search, locale, tenant, marketplace, active, query, vector, mode)
        if tenant.startswith("store:"):
            visible=set(await asyncio.to_thread(self.metadata.active_indexes,tenant,marketplace,locale,sku,types))
            hits=[r for r in hits if r["index_id"] in visible]
        limit = max(1, min(20 if evaluation else 5, limit))
        chosen = await self.model.rerank(query, hits, limit) if hits and rerank else hits[:limit]
        if chosen and tenant.startswith("store:"):
            visible=set(await asyncio.to_thread(self.metadata.active_indexes,tenant,marketplace,locale,sku,types))
            chosen=[r for r in chosen if r["index_id"] in visible]
        for row in chosen:
            row["citation"] = f"{row['doc_id']}@v{row['version']}#{row['chunk_index']}"
            row["document"] = row["source"]
            row["source"] = "knowledge"
            row["kind"] = next(kind for kind, group in KIND_TYPES.items() if row["doc_type"] in group)
            row["heading"] = row["section"]
            row["sku"] = row.pop("product_id")
            row.pop("tenant")
            row.pop("index_id")
        return {**result, "matches": chosen, "status": "ok" if chosen else "no_match",
                "retrievers": ["dense", "bm25"] if mode == "hybrid" else [mode],
                "reranker": "gte-rerank-v2" if hits and rerank else None}


@lru_cache(maxsize=1)
def get_knowledge_service():
    return KnowledgeService(Settings.load())


async def run_ingestion(stop: asyncio.Event):
    from ...agent.log_utils import agent_logger

    service = get_knowledge_service()
    while not stop.is_set():
        try:
            task = await asyncio.to_thread(service.metadata.claim)
            if task:
                try:
                    await service.ingest(task)
                except Exception as exc:
                    error = str(exc) if isinstance(exc, RagError) else type(exc).__name__
                    await asyncio.to_thread(service.metadata.fail, task, error)
                    agent_logger.warning(f"Knowledge indexing failed: {task['doc_id']} v{task['version']} {error}")
            for row in await asyncio.to_thread(service.metadata.pending_gc):
                await asyncio.to_thread(service.index.delete, row["locale"], row["index_id"])
                await asyncio.to_thread(service.metadata.clear_gc, row["index_id"])
            for row in await asyncio.to_thread(service.metadata.licensed_cleanup):
                await service.purge_licensed(row)
            if task:
                continue
        except Exception as exc:
            agent_logger.warning(f"Knowledge ingestion worker unavailable: {type(exc).__name__}")
            interval = 15
        else:
            interval = 2
        try:
            await asyncio.wait_for(stop.wait(), timeout=interval)
        except TimeoutError:
            pass
