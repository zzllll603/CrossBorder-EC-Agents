"""MinIO、DashScope 与 Milvus 服务适配。"""
from functools import cached_property
from io import BytesIO
import math
import threading
from uuid import UUID

import httpx

from .config import ANALYZERS, EMBEDDING_MODEL, MAX_FILE_BYTES, RERANK_MODEL, RagError, Settings


class OriginalFiles:
    def __init__(self, settings: Settings):
        self.settings = settings

    @cached_property
    def client(self):
        from minio import Minio
        import urllib3

        cfg = self.settings
        if not cfg.minio_access_key or not cfg.minio_secret_key:
            raise RagError("MINIO_CREDENTIALS_REQUIRED")
        return Minio(cfg.minio_endpoint, access_key=cfg.minio_access_key, secret_key=cfg.minio_secret_key,
                     secure=cfg.minio_secure, http_client=urllib3.PoolManager(
                         timeout=urllib3.Timeout(connect=4, read=15), retries=2,
                     ))

    def put(self, key, content):
        self.client.put_object(self.settings.minio_bucket, key, BytesIO(content), len(content))

    def get(self, key):
        response = self.client.get_object(self.settings.minio_bucket, key)
        try:
            body = response.read(MAX_FILE_BYTES + 1)
            if len(body) > MAX_FILE_BYTES:
                raise RagError("OBJECT_SIZE_EXCEEDED")
            return body
        finally:
            response.close()
            response.release_conn()

    def remove(self, key):
        from minio.error import S3Error
        self.client.remove_object(self.settings.minio_bucket,key)
        try:
            self.client.stat_object(self.settings.minio_bucket,key)
        except S3Error as exc:
            if exc.code in ("NoSuchKey","NoSuchObject","NotFound"):
                return
            raise
        raise RagError("OBJECT_DELETE_UNCONFIRMED")


class DashScope:
    def __init__(self, settings: Settings):
        self.settings = settings

    async def _post(self, endpoint, model, body):
        import asyncio

        if not self.settings.dashscope_key:
            raise RagError("DASHSCOPE_API_KEY_REQUIRED")
        if not self.settings.dashscope_url.startswith("https://"):
            raise RagError("DASHSCOPE_REQUIRES_HTTPS")
        headers = {"Authorization": f"Bearer {self.settings.dashscope_key}"}
        async with httpx.AsyncClient(timeout=httpx.Timeout(18, connect=4), headers=headers) as client:
            for attempt in range(3):
                try:
                    response = await client.post(f"{self.settings.dashscope_url}/{endpoint}",
                                                 json={"model": model, **body})
                except (httpx.TimeoutException, httpx.TransportError) as exc:
                    if attempt == 2:
                        raise RagError("DASHSCOPE_TRANSPORT") from exc
                else:
                    if response.is_success:
                        try:
                            return response.json()["output"]
                        except (ValueError, KeyError, TypeError) as exc:
                            raise RagError("DASHSCOPE_INVALID_RESPONSE") from exc
                    if response.status_code not in (408, 429, 500, 502, 503, 504) or attempt == 2:
                        raise RagError(f"DASHSCOPE_HTTP_{response.status_code}")
                await asyncio.sleep(0.5 * (2 ** attempt))
        raise RagError("DASHSCOPE_UNAVAILABLE")

    async def embeddings(self, texts, text_type="document"):
        result = await self._post(
            "services/embeddings/text-embedding/text-embedding", EMBEDDING_MODEL,
            {"input": {"texts": texts}, "parameters": {"text_type": text_type}},
        )
        try:
            rows = sorted(result["embeddings"], key=lambda row: row["text_index"])
            vectors = [row["embedding"] for row in rows]
            if [row["text_index"] for row in rows] != list(range(len(texts))) or not vectors:
                raise ValueError("index mismatch")
            dimension = len(vectors[0])
            if not dimension or any(len(v) != dimension or not all(map(math.isfinite, v)) for v in vectors):
                raise ValueError("invalid vector")
        except (ValueError, KeyError, TypeError) as exc:
            raise RagError("DASHSCOPE_INVALID_EMBEDDING") from exc
        return vectors

    async def rerank(self, query, hits, limit):
        result = await self._post(
            "services/rerank/text-rerank/text-rerank", RERANK_MODEL,
            {"input": {"query": query, "documents": [hit["text"] for hit in hits]},
             "parameters": {"top_n": limit, "return_documents": False}},
        )
        try:
            rows = result["results"]
            seen = set()
            ranked = []
            for row in rows:
                i, score = row["index"], float(row["relevance_score"])
                if not isinstance(i, int) or not 0 <= i < len(hits) or i in seen or not 0 <= score <= 1:
                    raise ValueError("invalid rerank result")
                seen.add(i)
                ranked.append({**hits[i], "reranker_score": score})
            if len(ranked) != min(len(hits), limit):
                raise ValueError("missing rerank results")
        except (ValueError, KeyError, TypeError) as exc:
            raise RagError("DASHSCOPE_INVALID_RERANK") from exc
        return sorted(ranked, key=lambda hit: -hit["reranker_score"])


HIT_FIELDS = ("tenant", "index_id", "doc_id", "chunk_id", "product_id", "marketplace",
              "locale", "doc_type", "source", "text", "section", "location", "page", "version", "chunk_index")


class MilvusIndex:
    def __init__(self, settings: Settings):
        self.settings = settings
        self._provision_lock = threading.Lock()
        self._ready: dict[str, int] = {}

    @cached_property
    def client(self):
        from pymilvus import MilvusClient

        return MilvusClient(uri=self.settings.milvus_uri, token=self.settings.milvus_token, timeout=10)

    @staticmethod
    def name(locale):
        if locale not in ANALYZERS:
            raise ValueError("Unsupported Milvus locale")
        return "ecommerce_knowledge_" + locale.lower().replace("-", "_")

    def provision(self, locale, dimension):
        from pymilvus import DataType, Function, FunctionType
        from pymilvus.exceptions import MilvusException

        name = self.name(locale)
        with self._provision_lock:
            if self._ready.get(name) == dimension:
                return name
            if not self.client.has_collection(name, timeout=10):
                schema = self.client.create_schema(auto_id=False, enable_dynamic_field=False)
                schema.add_field("chunk_id", DataType.VARCHAR, is_primary=True, max_length=80)
                for field, length in {
                    "tenant": 128, "index_id": 32, "doc_id": 64, "product_id": 64, "marketplace": 2,
                    "locale": 10, "doc_type": 32, "source": 800, "section": 1000, "location": 1200,
                }.items():
                    schema.add_field(field, DataType.VARCHAR, max_length=length)
                for field in ("page", "version", "chunk_index"):
                    schema.add_field(field, DataType.INT64)
                language = ANALYZERS[locale]
                analyzer = ({"type": language} if language in {"english", "chinese"} else
                            {"tokenizer": "standard", "filter": [
                                "lowercase", {"type": "stemmer", "language": language},
                                "asciifolding",
                            ]})
                schema.add_field("text", DataType.VARCHAR, max_length=6000, enable_analyzer=True,
                                 enable_match=True, analyzer_params=analyzer)
                schema.add_field("dense_vector", DataType.FLOAT_VECTOR, dim=dimension)
                schema.add_field("sparse_vector", DataType.SPARSE_FLOAT_VECTOR)
                schema.add_function(Function(name="text_bm25", function_type=FunctionType.BM25,
                                             input_field_names=["text"], output_field_names=["sparse_vector"]))
                indexes = self.client.prepare_index_params()
                indexes.add_index(field_name="dense_vector", index_type="AUTOINDEX", metric_type="COSINE")
                indexes.add_index(field_name="sparse_vector", index_type="SPARSE_INVERTED_INDEX", metric_type="BM25")
                for field in ("tenant", "index_id"):
                    indexes.add_index(field_name=field, index_type="INVERTED")
                try:
                    self.client.create_collection(name, schema=schema, index_params=indexes,
                                                  consistency_level="Strong", timeout=45)
                except MilvusException:
                    if not self.client.has_collection(name, timeout=10):
                        raise
            schema_info = self.client.describe_collection(name, timeout=10)
            dense = next(field for field in schema_info["fields"] if field["name"] == "dense_vector")
            if int(dense["params"]["dim"]) != dimension:
                raise RagError("MILVUS_EMBEDDING_DIMENSION_MISMATCH")
            self.client.load_collection(name, timeout=45)
            self._ready[name] = dimension
        return name

    def insert(self, locale, rows, dimension):
        from pymilvus.exceptions import MilvusException

        try:
            name = self.provision(locale, dimension)
            self.client.upsert(name, rows, timeout=25)
        except MilvusException as exc:
            # The SDK may surface a transient transport failure as a MilvusException.
            reason = str(exc).lower()
            if any(term in reason for term in ("unavailable", "deadline", "timeout", "connection")):
                raise RagError("MILVUS_UNAVAILABLE") from exc
            raise

    def flush(self, locale):
        self.client.flush(self.name(locale), timeout=45)

    def delete(self, locale, index_id):
        name = self.name(locale)
        safe_id = UUID(index_id).hex
        if self.client.has_collection(name, timeout=10):
            self.client.delete(name, filter=f'index_id == "{safe_id}"', timeout=20)
            remaining=self.client.query(name,filter=f'index_id == "{safe_id}"',output_fields=["index_id"],
                                        limit=1,consistency_level="Strong",timeout=20)
            if remaining:
                raise RagError("VECTOR_DELETE_UNCONFIRMED")

    def search(self, locale, tenant, marketplace, active_indexes, query, vector, mode="hybrid"):
        from pymilvus import AnnSearchRequest, RRFRanker

        name = self.name(locale)
        params = {"tenant": tenant, "market": marketplace, "locale": locale, "indices": active_indexes}
        expr = "tenant == {tenant} and marketplace == {market} and locale == {locale} and index_id in {indices}"
        specs = {"dense": ("dense_vector", vector, "COSINE"), "bm25": ("sparse_vector", query, "BM25")}
        if mode == "hybrid":
            requests = [AnnSearchRequest([data], field, {"metric_type": metric, "params": {}}, 20,
                                         expr=expr, expr_params=params) for field, data, metric in specs.values()]
            raw = self.client.hybrid_search(name, requests, RRFRanker(k=60), limit=20,
                                            output_fields=list(HIT_FIELDS), timeout=20,
                                            consistency_level="Strong")
        else:
            field, data, metric = specs[mode]
            raw = self.client.search(name, [data], anns_field=field, search_params={"metric_type": metric},
                                     filter=expr, filter_params=params, limit=20, output_fields=list(HIT_FIELDS),
                                     timeout=20, consistency_level="Strong")
        visible = set(active_indexes)
        return [{**row["entity"], "retrieval_score": row["distance"], "retrieval_mode": mode}
                for row in raw[0] if row["entity"]["index_id"] in visible
                and row["entity"]["tenant"] == tenant and row["entity"]["locale"] == locale
                and row["entity"]["marketplace"] == marketplace]
