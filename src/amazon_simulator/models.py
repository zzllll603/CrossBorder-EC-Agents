"""Typed records for simulated Amazon watches and their market observations."""

from datetime import date, datetime
from typing import Annotated, Literal

from pydantic import AnyHttpUrl, BaseModel, ConfigDict, Field, StringConstraints, ValidationError, model_validator

from ..ecommerce.catalog import SKU, CaseShape, MarketItemID, Marketplace, normalize_market_item_ids

AmazonMarket = Marketplace
Resource = Literal["products", "reviews", "keywords"]
MARKETPLACE_IDS = {
    "DE": "A1PA6795UKMFR9", "UK": "A1F83G8C2ARO7P", "US": "ATVPDKIKX0DER",
    "FR": "A13V1IB3VIYZZH", "IT": "APJ6JRA9NG5V4", "ES": "A1RKKUPIHCS9HS",
}
Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]
Money = Annotated[float, Field(ge=0, le=1_000_000, multiple_of=0.01, allow_inf_nan=False)]
Measure = Annotated[float, Field(gt=0, le=5000, allow_inf_nan=False)]


class RecordModel(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class OfferSnapshot(RecordModel):
    captured_at: date
    price: Money
    list_price: Money | None = None
    shipping_price: Money
    stock: int = Field(ge=0)
    condition: Literal["new", "used_like_new", "used_good"]
    fulfillment_channel: Literal["FBA", "FBM"]
    seller_name: Text
    featured_offer: bool
    sales_rank: int = Field(ge=1)
    rating: float = Field(ge=0, le=5, allow_inf_nan=False)
    review_count: int = Field(ge=0)

    @model_validator(mode="after")
    def validate_rating(self):
        if (self.review_count == 0 and self.rating != 0) or (self.review_count > 0 and self.rating < 1):
            raise ValueError("无评分的快照使用 0 分，有评分的快照使用 1 至 5 分")
        return self


class ProductImage(RecordModel):
    variant: Literal["MAIN", "PT01", "PT02", "PT03", "PT04", "PT05", "PT06", "PT07", "PT08"]
    url: AnyHttpUrl
    width: int = Field(gt=0, le=20000)
    height: int = Field(gt=0, le=20000)


class Product(RecordModel):
    asin: MarketItemID
    sku: SKU
    title: Text
    brand: Text
    manufacturer: Text
    model_number: Text
    product_type: Literal["WATCH"] = "WATCH"
    browse_node: str = Field(pattern=r"^[0-9]{1,20}$")
    category_path: Text
    bullet_points: list[Text] = Field(min_length=1, max_length=5)
    description: str = Field(min_length=1, max_length=2000)
    country_of_origin: str = Field(pattern=r"^[A-Z]{2}$")
    color: Text
    case_material: Text
    case_shape: CaseShape | None = None
    strap_material: Text
    strap_color: Text
    movement: Literal["quartz", "automatic", "mechanical", "digital"]
    display_type: Literal["analog", "digital", "analog_digital"]
    case_diameter_mm: Measure
    case_thickness_mm: Measure
    strap_width_mm: Measure
    water_resistance_atm: float = Field(ge=0, le=100, allow_inf_nan=False)
    weight_g: Measure
    luminous_hands: bool | None = None
    removable_strap: bool | None = None
    hidden_strap_end: bool | None = None
    swimming_suitable: bool | None = None
    diving_suitable: bool | None = None
    gps: bool | None = None
    bluetooth: bool | None = None
    heart_rate_monitoring: bool | None = None
    step_counter: bool | None = None
    touchscreen: bool | None = None
    cellular: bool | None = None
    solar_charging: bool | None = None
    smart_notifications: bool | None = None
    package_length_mm: Measure
    package_width_mm: Measure
    package_height_mm: Measure
    package_weight_g: Measure
    warranty_months: int = Field(ge=0, le=240)
    external_id_type: Literal["UPC", "EAN"] | None = None
    external_id: str | None = Field(default=None, pattern=r"^[0-9]{12,13}$")
    parent_asin: MarketItemID | None = None
    variation_theme: Text | None = None
    images: list[ProductImage] = Field(default_factory=list, max_length=9)
    snapshots: list[OfferSnapshot] = Field(min_length=1, max_length=90)

    @model_validator(mode="after")
    def validate_record(self):
        if (self.external_id is None) != (self.external_id_type is None):
            raise ValueError("商品编码与编码类型须同时填写")
        if self.external_id:
            expected = 12 if self.external_id_type == "UPC" else 13
            weighted = sum(int(digit) * (3 if pos % 2 else 1)
                           for pos, digit in enumerate(reversed(self.external_id)))
            if len(self.external_id) != expected or weighted % 10 != 0:
                raise ValueError("UPC 或 EAN 长度或校验位无效")
        if self.parent_asin == self.asin:
            raise ValueError("父体 ASIN 须与当前 ASIN 不同")
        if self.parent_asin and not self.variation_theme:
            raise ValueError("填写父体 ASIN 时须注明变体主题")
        if self.package_weight_g < self.weight_g:
            raise ValueError("包装重量须大于或等于商品重量")
        if len({image.variant for image in self.images}) != len(self.images):
            raise ValueError("同一商品的图片位置必须唯一")
        check_dates(self.snapshots)
        return self


class Review(RecordModel):
    asin: MarketItemID
    review_title: Text
    content: str = Field(min_length=1, max_length=2500)
    rating: int = Field(ge=1, le=5)
    captured_at: date
    reviewer_alias: Text
    verified_purchase: bool
    helpful_votes: int = Field(ge=0)
    variant_label: Text | None = None
    vine: bool


class KeywordMetric(RecordModel):
    captured_at: date
    search_volume: int = Field(ge=0)
    competition: float = Field(ge=0, le=1, allow_inf_nan=False)
    impressions: int = Field(ge=0)
    clicks: int = Field(ge=0)
    cart_adds: int = Field(ge=0)
    purchases: int = Field(ge=0)
    sponsored_cpc: Money | None = None
    search_frequency_rank: int | None = Field(default=None, ge=1)

    @model_validator(mode="after")
    def validate_funnel(self):
        if not self.purchases <= self.cart_adds <= self.clicks <= self.impressions:
            raise ValueError("指标须满足 购买量 ≤ 加购量 ≤ 点击量 ≤ 曝光量")
        return self


class Keyword(RecordModel):
    keyword: Text
    kind: Literal["core", "long_tail"]
    asin: MarketItemID | None = None
    search_intent: Literal["category", "feature", "style", "brand", "use_case"]
    metrics: list[KeywordMetric] = Field(min_length=1, max_length=90)

    @model_validator(mode="after")
    def validate_dates(self):
        check_dates(self.metrics)
        return self


def check_dates(values: list[OfferSnapshot] | list[KeywordMetric]) -> None:
    if len({value.captured_at for value in values}) != len(values):
        raise ValueError("同一商品或关键词的历史日期必须唯一")


Record = Product | Review | Keyword
RESOURCE_MODELS = {"products": Product, "reviews": Review, "keywords": Keyword}


class InvalidMarketplaceRecord(ValueError):
    pass


def normalize_record_identifiers(marketplace: AmazonMarket, data: Record) -> Record:
    ids = {field: getattr(data, field, None) for field in ("asin", "parent_asin")}
    ids = {field: value for field, value in ids.items() if value is not None}
    try:
        normalized = normalize_market_item_ids(marketplace, list(ids.values()))
    except ValidationError as exc:
        raise InvalidMarketplaceRecord("Amazon ASIN 须为 10 位字母或数字") from exc
    return data.model_copy(update=dict(zip(ids, normalized, strict=True)))


class Edit(RecordModel):
    revision: int = Field(ge=1)
    data: Record


class StoredRecord(RecordModel):
    id: str
    revision: int
    data: Record
    created_at: datetime
    updated_at: datetime


class RecordPage(RecordModel):
    items: list[StoredRecord]
    total: int
