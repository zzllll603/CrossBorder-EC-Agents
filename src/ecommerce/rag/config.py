from dataclasses import dataclass
import os
from typing import Literal

from ..catalog import MARKETS, Marketplace

Locale = Literal["de-DE", "en-GB", "en-US", "fr-FR", "it-IT", "es-ES", "zh-CN"]
RagMarketplace = Marketplace
DocType = Literal["product_manual", "product_spec", "platform_policy", "keyword_sheet",
                  "competitor_report", "customer_review", "faq", "operations_manual"]
ANALYZERS = {"de-DE": "german", "en-GB": "english", "en-US": "english", "fr-FR": "french",
             "it-IT": "italian", "es-ES": "spanish", "zh-CN": "chinese"}
MARKET_LOCALE = {marketplace: market["locale"] for marketplace, market in MARKETS.items()}
KIND_TYPES = {
    "product": ("product_manual", "product_spec", "faq"),
    "policy": ("platform_policy", "operations_manual"),
    "keywords": ("keyword_sheet",),
    "research": ("competitor_report", "customer_review"),
}
MAX_FILE_BYTES = 25 * 1024 * 1024
MAX_CHUNKS = 2000
LEASE_SECONDS = 120
EMBEDDING_MODEL = "text-embedding-v1"
RERANK_MODEL = "gte-rerank-v2"


class RagError(RuntimeError):
    pass


class RagConflict(ValueError):
    pass


@dataclass(frozen=True)
class Settings:
    mysql_host: str
    mysql_port: int
    mysql_database: str
    mysql_user: str
    mysql_password: str
    milvus_uri: str
    milvus_token: str
    minio_endpoint: str
    minio_access_key: str
    minio_secret_key: str
    minio_bucket: str
    minio_secure: bool
    dashscope_url: str
    dashscope_key: str
    mysql_tls_ca: str = ""

    @classmethod
    def load(cls):
        return cls(
            os.getenv("RAG_MYSQL_HOST", "127.0.0.1"), int(os.getenv("RAG_MYSQL_PORT", "3306")),
            os.getenv("RAG_MYSQL_DATABASE", "ecommerce_rag"), os.getenv("RAG_MYSQL_USER", "ecommerce_rag"),
            os.getenv("RAG_MYSQL_PASSWORD", ""), os.getenv("RAG_MILVUS_URI", "http://127.0.0.1:19530"),
            os.getenv("RAG_MILVUS_TOKEN", ""), os.getenv("RAG_MINIO_ENDPOINT", "127.0.0.1:9900"),
            os.getenv("RAG_MINIO_ACCESS_KEY", ""), os.getenv("RAG_MINIO_SECRET_KEY", ""),
            os.getenv("RAG_MINIO_BUCKET", "ecommerce-knowledge"),
            os.getenv("RAG_MINIO_SECURE", "true").lower() in {"true", "1"},
            os.getenv("DASHSCOPE_HTTP_BASE_URL", "https://dashscope.aliyuncs.com/api/v1").rstrip("/"),
            os.getenv("DASHSCOPE_API_KEY", ""),
            os.getenv("RAG_MYSQL_TLS_CA", ""),
        )
