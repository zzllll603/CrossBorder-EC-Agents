"""Typed market datasets and an optional provider under an operator's control."""
import asyncio
from collections import Counter
from datetime import date, datetime, timezone
import os
import re
from typing import Annotated, Literal
import unicodedata
from urllib.parse import urlsplit

import httpx
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, TypeAdapter, ValidationError
from pymongo.errors import PyMongoError

from .catalog import (
    MARKETS, MarketItemID, Marketplace, demo_reference, normalize_market_item_ids, search_competitors, search_keywords,
    search_reviews,
)
from .repository import identity

DatasetKind = Literal["competitors", "keywords", "reviews"]
MarketSource = Literal["auto", "import", "simulator", "provider", "demo"]
SIMULATED_MARKET_SOURCES = frozenset({"simulator", "demo"})
Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]
MAX_ROWS = 1000
MAX_RESPONSE_BYTES = 4 * 1024 * 1024


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class CompetitorSnapshot(StrictModel):
    captured_at: date
    price: float = Field(ge=0, allow_inf_nan=False)
    rating: float | None = Field(default=None, ge=0, le=5, allow_inf_nan=False)
    review_count: int | None = Field(default=None, ge=0)


class CompetitorRecord(StrictModel):
    asin: MarketItemID
    title: Text
    brand: Text
    selling_points: list[Text] = Field(default_factory=list, max_length=10)
    snapshots: list[CompetitorSnapshot] = Field(min_length=1, max_length=90)


class KeywordMetric(StrictModel):
    captured_at: date
    search_volume: int | None = Field(default=None, ge=0)
    competition: float | None = Field(default=None, ge=0, le=1, allow_inf_nan=False)


class KeywordRecord(StrictModel):
    keyword: Text
    kind: Literal["core", "long_tail"]
    metrics: list[KeywordMetric] = Field(default_factory=list, max_length=90)


class ReviewRecord(StrictModel):
    asin: MarketItemID
    content: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=2500)]
    rating: int | None = Field(default=None, ge=1, le=5)
    captured_at: date


MODELS = {
    "competitors": TypeAdapter(list[CompetitorRecord]),
    "keywords": TypeAdapter(list[KeywordRecord]),
    "reviews": TypeAdapter(list[ReviewRecord]),
}
DEMO_TOOLS = {"competitors": search_competitors, "keywords": search_keywords, "reviews": search_reviews}
REVIEW_TOPICS = {
    "strap_fit": r"strap|wrist|fit|armband|bandlänge|handgelenk|bracelet|poignet|cinturino|polso|correa|muñeca|表带|手腕",
    "readability": r"dial|readab|luminous|zifferblatt|ables|zeiger|cadran|lisible|quadrante|leggibil|esfera|legib|表盘|读数|夜光",
    "accuracy": r"timekeeping|accurac|keeps time|ganggenau|uhrwerk|précision|precisione|precisión|走时|机芯",
    "water_resistance": r"water|wasserdicht|wasserfest|feucht|étanche|acqua|agua|防水|进水",
    "durability": r"durab|broke|scratch|haltbar|kaputt|kratzer|rayure|graffi|arañazo|耐用|损坏|划痕",
    "appearance": r"design|appearance|beautiful|aussehen|schön|élégant|elegante|diseño|款式|外观|好看",
}
POSITIVE = r"\b(?:great|love|excellent|perfekt|super|zufrieden|satisfait|satisfaite|ottimo|eccellente|excelente|encanta)\b|喜欢|满意|好看"
NEGATIVE = r"\b(?:poor|terrible|broke|bad|schlecht|enttäuscht|kaputt|déçu|déçue|deluso|delusa|decepcionante)\b|差劲|失望|损坏"


def normalize_keyword(value: str) -> str:
    return unicodedata.normalize("NFKC", value).casefold()


def validate_rows(kind: DatasetKind, rows: list, marketplace: Marketplace = "US") -> list[dict]:
    if len(rows) > MAX_ROWS:
        raise ValueError(f"市场数据最多允许 {MAX_ROWS} 行")
    parsed = [row.model_dump(mode="json") for row in MODELS[kind].validate_python(rows)]
    if kind in {"competitors", "reviews"}:
        item_ids = normalize_market_item_ids(marketplace, [row["asin"] for row in parsed])
        for row, item_id in zip(parsed, item_ids, strict=True):
            row["asin"] = item_id
    keys = {"competitors": "asin", "keywords": "keyword"}
    if kind in keys:
        field = keys[kind]
        unique_keys = {row[field].casefold() if kind == "keywords" else row[field] for row in parsed}
        if len(unique_keys) != len(parsed):
            raise ValueError(f"市场数据包含重复的 {field}")
        field = "snapshots" if kind == "competitors" else "metrics"
        if any(len({value["captured_at"] for value in row[field]}) != len(row[field]) for row in parsed):
            raise ValueError("同一竞品或关键词存在重复快照日期")
    if len({identity(row) for row in parsed}) != len(parsed):
        raise ValueError("市场数据包含重复记录")
    return parsed


class MarketStore:
    def __init__(self, db):
        self.db = db
        self.collection = db.ec_market_imports

    async def import_records(self, user_id: str, marketplace: Marketplace, kind: DatasetKind,
                             reference: str, records: list[dict]) -> dict:
        dataset_id = identity(user_id, marketplace, kind, reference, records)
        document = {"id": dataset_id, "user_id": user_id, "marketplace": marketplace, "kind": kind,
                    "reference": reference, "records": records, "imported_at": datetime.now(timezone.utc)}
        await self.collection.update_one({"_id": dataset_id}, {"$setOnInsert": document}, upsert=True)
        return {key: document[key] for key in ("id", "marketplace", "kind", "reference")} | {"count": len(records)}

    async def current(self, user_id: str, marketplace: Marketplace, kind: DatasetKind) -> dict | None:
        return await self.collection.find_one(
            {"user_id": user_id, "marketplace": marketplace, "kind": kind},
            {"_id": 0, "user_id": 0}, sort=[("imported_at", -1), ("_id", 1)],
        )

    async def simulator_rows(self, user_id: str, marketplace: Marketplace, kind: DatasetKind, *,
                             asins: list[str] | None = None,
                             seed_keywords: list[str] | None = None) -> list[dict] | None:
        from ..amazon_simulator.store import SimulatorStore

        simulator = SimulatorStore(self.db)
        if not await simulator.available(user_id, marketplace):
            return None
        return await simulator.feed(user_id, marketplace, kind, asins=asins, seed_keywords=seed_keywords)


class MarketProviderError(Exception):
    """Provider configuration, response or availability failure."""


class HTTPSMarketProvider:
    """Calls an authorized market-data integration with a stable contract."""
    def __init__(self, base_url: str, token: str, name: str,
                 transport: httpx.AsyncBaseTransport | None = None):
        try:
            url = urlsplit(base_url)
            _ = url.port
        except ValueError as exc:
            raise MarketProviderError("市场数据服务地址无效") from exc
        if url.scheme != "https" or not url.hostname or url.username or url.password or url.query or url.fragment:
            raise MarketProviderError("市场数据服务地址必须是无凭据的 HTTPS 地址")
        if not token.strip() or not name.strip():
            raise MarketProviderError("市场数据服务凭据或来源名称缺失")
        self.base_url = base_url.rstrip("/")
        self.token = token
        self.name = name
        self.transport = transport

    @classmethod
    def from_env(cls):
        address = os.getenv("ECOMMERCE_MARKET_PROVIDER_URL", "").strip()
        token = os.getenv("ECOMMERCE_MARKET_PROVIDER_TOKEN", "").strip()
        if not address and not token:
            return None
        name = os.getenv("ECOMMERCE_MARKET_PROVIDER_NAME", "").strip() or "授权市场数据服务"
        return cls(address, token, name)

    async def query(self, kind: DatasetKind, marketplace: Marketplace, *,
                    asins: list[str] | None = None, seed_keywords: list[str] | None = None) -> list[dict]:
        params: dict[str, str | list[str]] = {"marketplace": marketplace, "category": "women_watches"}
        if asins:
            params["asin"] = asins
        if seed_keywords:
            params["keyword"] = seed_keywords
        try:
            async with asyncio.timeout(10), httpx.AsyncClient(
                timeout=5, follow_redirects=False, transport=self.transport,
                headers={"Authorization": f"Bearer {self.token}", "Accept": "application/json"},
            ) as client:
                for attempt in range(2):
                    async with client.stream("GET", f"{self.base_url}/{kind}", params=params) as response:
                        if response.status_code in {429, 502, 503, 504} and attempt == 0:
                            await asyncio.sleep(0.25)
                            continue
                        response.raise_for_status()
                        body = bytearray()
                        async for chunk in response.aiter_bytes():
                            body.extend(chunk)
                            if len(body) > MAX_RESPONSE_BYTES:
                                raise MarketProviderError("市场数据返回体过大")
                        records = ProviderResponse.model_validate_json(body).items
                        return validate_rows(kind, records, marketplace)
        except (httpx.HTTPError, TimeoutError, ValidationError, ValueError) as exc:
            raise MarketProviderError("授权市场数据服务暂不可用，或数据格式无效") from exc
        raise MarketProviderError("授权市场数据服务暂不可用")


class ProviderResponse(BaseModel):
    items: list[dict] = Field(max_length=MAX_ROWS)


def label_review(row: dict) -> dict:
    text = row["content"].casefold()
    rating = row.get("rating")
    if rating is not None:
        sentiment = "negative" if rating <= 2 else "positive" if rating >= 4 else "neutral"
        method = "rating"
    else:
        positive = bool(re.search(POSITIVE, text))
        negative = bool(re.search(NEGATIVE, text))
        sentiment = "mixed" if positive and negative else "positive" if positive else "negative" if negative else "unknown"
        method = "text_cues"
    topics = [key for key, pattern in REVIEW_TOPICS.items() if re.search(pattern, text)]
    return {**row, "sentiment": sentiment, "topic": topics[0] if topics else "other",
            "topics": topics or ["other"], "sentiment_method": method}


def summarize_reviews(rows: list[dict]) -> dict:
    sentiments = Counter(row["sentiment"] for row in rows)
    topics = Counter(topic for row in rows for topic in row.get("topics", [row["topic"]]))
    return {"sentiment_counts": dict(sentiments), "topic_counts": dict(topics)}


def format_results(kind: DatasetKind, marketplace: Marketplace, source: str, provenance: dict, rows: list[dict],
                   asins: list[str] | None, seed_keywords: list[str] | None, limit: int) -> dict:
    result = {"marketplace": marketplace, "source": source, "provenance": provenance, **MARKETS[marketplace]}
    requested = list(dict.fromkeys(asins or []))
    if kind == "competitors":
        selected = [row for row in rows if not requested or row["asin"] in requested]
        result["competitors"] = [
            {**row, "latest": max(row["snapshots"], key=lambda value: value["captured_at"])}
            for row in selected[:limit]
        ]
    elif kind == "keywords":
        seeds = [normalize_keyword(word.strip()) for word in seed_keywords or [] if word.strip()]
        selected = []
        for row in rows:
            term = normalize_keyword(row["keyword"])
            if not seeds or any(seed in term or term in seed for seed in seeds):
                latest = max(row["metrics"], key=lambda value: value["captured_at"], default={})
                selected.append({**row, "latest": latest})
        selected.sort(key=lambda row: (-(row["latest"].get("search_volume") or 0), row["keyword"]))
        return {**result, "keywords": selected[:limit], "seed_keywords": seed_keywords or []}
    else:
        selected = [row for row in rows if not requested or row["asin"] in requested]
        ratings = [label_review(row) for row in selected]
        result.update(reviews=ratings[:limit], sample_size=len(ratings), returned_count=min(len(ratings), limit),
                      **summarize_reviews(ratings))
    seen = {row["asin"] for row in selected}
    return {**result, "missing_asins": [asin for asin in requested if asin not in seen]}


class MarketService:
    def __init__(self, store: MarketStore):
        self.store = store

    async def query(self, user_id: str, kind: DatasetKind, marketplace: Marketplace, *,
                    source: MarketSource = "auto", asins: list[str] | None = None,
                    seed_keywords: list[str] | None = None, limit: int) -> dict:
        try:
            asins = normalize_market_item_ids(marketplace, asins or [])
        except ValidationError:
            message = ("中国站商品编号须为 1 至 64 位字母、数字、连字符或下划线，并以字母或数字开头"
                       if marketplace == "CN" else "Amazon ASIN 须为 10 位字母或数字")
            return {"error": "INVALID_MARKET_ITEM_ID", "message": message,
                    "marketplace": marketplace, "source": source}
        if source in ("auto", "import"):
            imported = await self.store.current(user_id, marketplace, kind)
            if imported:
                imported_at = imported["imported_at"]
                if isinstance(imported_at, datetime):
                    if imported_at.tzinfo is None:
                        imported_at = imported_at.replace(tzinfo=timezone.utc)
                    imported_at = imported_at.isoformat()
                return format_results(kind, marketplace, "import",
                                      {"id": imported["id"], "reference": imported["reference"], "imported_at": imported_at},
                                      imported["records"], asins, seed_keywords, limit)
            if source == "import":
                return {"error": "NO_IMPORTED_MARKET_DATA", "marketplace": marketplace, "source": "import"}
        if source in ("auto", "simulator"):
            try:
                rows = await self.store.simulator_rows(user_id, marketplace, kind, asins=asins,
                                                       seed_keywords=seed_keywords)
            except PyMongoError:
                return {"error": "MARKET_SIMULATOR_UNAVAILABLE", "message": "Amazon 模拟数据维护平台暂不可用",
                        "marketplace": marketplace, "source": "simulator"}
            if rows is not None:
                reference = "中国站商品维护数据" if marketplace == "CN" else "商品维护数据"
                provenance = {"reference": reference, "simulated": True}
                return format_results(kind, marketplace, "simulator", provenance, rows, asins, seed_keywords, limit)
        if source == "simulator":
            return {"error": "MARKET_SIMULATOR_NOT_INITIALIZED", "message": "请先在数据维护页面为该站点添加或初始化数据",
                    "marketplace": marketplace, "source": source}
        if source == "provider" or (source == "auto" and marketplace != "CN"):
            try:
                provider = HTTPSMarketProvider.from_env()
                if provider:
                    rows = await provider.query(kind, marketplace, asins=asins, seed_keywords=seed_keywords)
                    return format_results(kind, marketplace, "provider", {"reference": provider.name},
                                          rows, asins, seed_keywords, limit)
            except MarketProviderError as exc:
                return {"error": "MARKET_PROVIDER_UNAVAILABLE", "message": str(exc),
                        "marketplace": marketplace, "source": "provider"}
            if source == "provider":
                return {"error": "MARKET_PROVIDER_NOT_CONFIGURED", "marketplace": marketplace, "source": "provider"}
        if kind == "keywords":
            result = DEMO_TOOLS[kind](marketplace, seed_keywords, limit)
        elif kind == "competitors":
            result = DEMO_TOOLS[kind](marketplace, asins, limit)
        else:
            result = DEMO_TOOLS[kind](marketplace, asins)
            rows = result["reviews"]
            result.update(reviews=rows[:limit], returned_count=min(len(rows), limit), **summarize_reviews(rows))
        return {**result, "provenance": {"reference": demo_reference(marketplace)}}
