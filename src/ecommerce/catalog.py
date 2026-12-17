"""站点、产品事实及可替换的市场样本数据查询。"""
from functools import lru_cache
import json
from pathlib import Path
from typing import Annotated, Literal

from pydantic import BaseModel, Field, StringConstraints, TypeAdapter

Marketplace = Literal["DE", "UK", "US", "FR", "IT", "ES", "CN"]
ProductCategory = Literal["women_watches"]
CaseShape = Literal["rectangular", "round", "square", "oval"]
SKU = Annotated[str, StringConstraints(strip_whitespace=True, to_upper=True,
                                       pattern=r"^[A-Za-z0-9][A-Za-z0-9_-]{0,39}$")]
ASIN = Annotated[str, StringConstraints(strip_whitespace=True, to_upper=True,
                                        pattern=r"^[A-Z0-9]{10}$")]
MarketItemID = Annotated[str, StringConstraints(strip_whitespace=True,
                                                pattern=r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")]
_ASINS = TypeAdapter(list[ASIN])
_MARKET_ITEM_IDS = TypeAdapter(list[MarketItemID])
MARKETS = {
    "DE": {"locale": "de-DE", "currency": "EUR", "language": "德语"},
    "UK": {"locale": "en-GB", "currency": "GBP", "language": "英式英语"},
    "US": {"locale": "en-US", "currency": "USD", "language": "美式英语"},
    "FR": {"locale": "fr-FR", "currency": "EUR", "language": "法语"},
    "IT": {"locale": "it-IT", "currency": "EUR", "language": "意大利语"},
    "ES": {"locale": "es-ES", "currency": "EUR", "language": "西班牙语"},
    "CN": {"locale": "zh-CN", "currency": "CNY", "language": "简体中文"},
}
DEMO_LISTING_LIMITS = {"title": 200, "bullets": 200, "description": 2000}


def normalize_market_item_ids(marketplace: Marketplace, values: list[str]) -> list[str]:
    if marketplace == "CN":
        return _MARKET_ITEM_IDS.validate_python(values)
    return _ASINS.validate_python(values)


class ProductFacts(BaseModel):
    sku: SKU
    name: str = Field(min_length=1, max_length=200)
    category: ProductCategory = "women_watches"
    case_diameter_mm: Annotated[float, Field(gt=0, le=100, allow_inf_nan=False)] | None
    case_thickness_mm: Annotated[float, Field(gt=0, le=50, allow_inf_nan=False)] | None
    strap_width_mm: Annotated[float, Field(gt=0, le=80, allow_inf_nan=False)] | None
    weight_g: Annotated[float, Field(gt=0, le=2000, allow_inf_nan=False)] | None
    water_resistance_atm: float = Field(ge=0, le=100, allow_inf_nan=False)
    strap_material: Literal["silicone", "leather", "stainless_steel", "nylon"] | None
    movement: Literal["quartz", "mechanical", "automatic", "digital"]
    case_shape: CaseShape | None
    luminous_hands: bool | None
    removable_strap: bool | None
    hidden_strap_end: bool | None
    swimming_suitable: bool | None = False
    diving_suitable: bool | None = False
    gps: bool | None = False
    bluetooth: bool | None = False
    heart_rate_monitoring: bool | None = False
    step_counter: bool | None = False
    touchscreen: bool | None = False
    cellular: bool | None = False
    solar_charging: bool | None = False
    smart_notifications: bool | None = False


DEMO_FACTS = ProductFacts(
    sku="WATCH-33", name="女士矩形硅胶手表", case_diameter_mm=33, case_thickness_mm=11,
    strap_width_mm=11, weight_g=34.8, water_resistance_atm=3, strap_material="silicone",
    movement="quartz", case_shape="rectangular", luminous_hands=True,
    removable_strap=True, hidden_strap_end=True,
)


@lru_cache(maxsize=1)
def _market_data() -> dict:
    path = Path(__file__).with_name("market_demo.json")
    return json.loads(path.read_text(encoding="utf-8"))


def demo_reference(marketplace: Marketplace) -> str:
    return "market_demo.json" if marketplace in _market_data() else "amazon_simulator/seed.py"


@lru_cache(maxsize=len(MARKETS))
def _demo_market(marketplace: Marketplace) -> dict:
    if marketplace in _market_data():
        return _market_data()[marketplace]

    from ..amazon_simulator.projections import competitor_row, keyword_row, review_row
    from ..amazon_simulator.seed import seed_dataset
    from .market import label_review

    dataset = seed_dataset(marketplace)
    reviews_by_asin: dict[str, list[dict]] = {}
    for review in dataset["reviews"]:
        reviews_by_asin.setdefault(review["asin"], []).append(label_review(review_row(review)))
    return {
        "competitors": [{**competitor_row(product), "reviews": reviews_by_asin.get(product["asin"], [])}
                        for product in dataset["products"]],
        "keywords": [keyword_row(keyword) for keyword in dataset["keywords"]],
    }


def search_competitors(
    marketplace: Marketplace, asins: Annotated[list[MarketItemID], Field(max_length=10)] | None = None,
    limit: Annotated[int, Field(ge=1, le=10)] = 3,
) -> dict:
    """查询站点女士手表的竞品样本。asins 接收 Amazon ASIN 或中国站商品编号。"""
    market = _demo_market(marketplace)
    index = {item["asin"]: item for item in market["competitors"]}
    requested = list(dict.fromkeys(normalize_market_item_ids(marketplace, asins or [])))
    selected = [index[asin] for asin in requested if asin in index] if requested else list(index.values())[:limit]
    rows = [
        {**item, "latest": max(item["snapshots"], key=lambda snapshot: snapshot["captured_at"])}
        for item in selected
    ]
    return {
        "marketplace": marketplace, "source": "demo", **MARKETS[marketplace],
        "competitors": rows, "missing_asins": [asin for asin in requested if asin not in index],
    }


def search_keywords(
    marketplace: Marketplace,
    seed_keywords: Annotated[list[Annotated[str, StringConstraints(min_length=1, max_length=100)]],
                             Field(max_length=12)] | None = None,
    limit: Annotated[int, Field(ge=1, le=20)] = 10,
) -> dict:
    """查询女士手表的核心词、长尾词及历史搜索量和竞争度。种子词需使用站点语言。"""
    rows = _demo_market(marketplace)["keywords"]
    seeds = [word.strip().casefold() for word in seed_keywords or [] if word.strip()]
    if seeds:
        rows = [row for row in rows if any(
            seed in row["keyword"].casefold() or row["keyword"].casefold() in seed for seed in seeds
        )]
    for_sort = [{**row, "latest": max(row["metrics"], key=lambda value: value["captured_at"])} for row in rows]
    for_sort.sort(key=lambda row: (-row["latest"]["search_volume"], row["keyword"]))
    return {"marketplace": marketplace, "source": "demo", **MARKETS[marketplace],
            "seed_keywords": seed_keywords or [], "keywords": for_sort[:limit]}


def search_reviews(
    marketplace: Marketplace, asins: Annotated[list[MarketItemID], Field(max_length=10)] | None = None,
) -> dict:
    """获取该站点竞品的评论样本及评分、情感和主题标签。"""
    result = search_competitors(marketplace, asins)
    reviews = [
        {"asin": row["asin"], **review}
        for row in result["competitors"] for review in row["reviews"]
    ]
    return {"marketplace": marketplace, "source": "demo", **MARKETS[marketplace], "sample_size": len(reviews),
            "reviews": reviews, "missing_asins": result["missing_asins"]}


MARKET_TOOLS = (search_competitors, search_keywords, search_reviews)
