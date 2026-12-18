"""Platform mappings and authenticated listing APIs. Only explicit shop bindings enable writes."""
import hashlib
import hmac
import html
import json
import os
import time
from decimal import Decimal
from pathlib import Path
from typing import Literal
from urllib.parse import quote

import httpx
from pydantic import BaseModel, ConfigDict, Field, SecretStr, TypeAdapter

from ..amazon_simulator.models import MARKETPLACE_IDS
from .catalog import MARKETS, Marketplace
from .repository import identity


class PublishError(Exception):
    """Safe operator-facing error. Never relay raw vendor responses or credentials."""


class Mapping(BaseModel):
    model_config = ConfigDict(extra="forbid")

    max_stock: int | None = Field(None, gt=0)
    max_price: float | None = Field(None, gt=0, allow_inf_nan=False)
    attributes: dict[str, list] = Field(default_factory=dict)
    category_id: str = ""
    category_version: Literal["v1", "v2"] = "v2"
    brand_id: str = ""
    warehouse_id: str = ""
    image_uris: list[str] = Field(default_factory=list, max_length=9)
    product_attributes: list[dict] = Field(default_factory=list)


class Shop(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    id: str = Field(pattern=r"^[A-Za-z0-9_-]{1,50}$")
    name: str = Field(min_length=1, max_length=80)
    user_id: str = Field(min_length=1)
    marketplace: Marketplace
    platform: Literal["amazon", "tiktok", "local"]
    seller_id: str = ""
    client_id: str = ""
    client_secret: SecretStr = SecretStr("")
    refresh_token: SecretStr = SecretStr("")
    shop_cipher: str = ""
    access_token: SecretStr = SecretStr("")
    products: dict[str, Mapping] = Field(default_factory=dict)

    @property
    def live(self):
        return not self.id.startswith("sim-")

    @property
    def account(self):
        return self.seller_id if self.platform == "amazon" else self.shop_cipher

    def target(self, sku):
        account = self.account if self.live else self.user_id
        return identity(self.live, self.platform, self.marketplace, account, sku)

    def fingerprint(self, sku):
        return identity(self.target(sku), self.id, self.name, self.client_id,
                        self.products.get(sku, Mapping()).model_dump())


def shops_for(user_id, market, sku) -> list[Shop]:
    names = {"local": "中国站"} if market == "CN" else {"amazon": "Amazon", "tiktok": "TikTok Shop"}
    result = [Shop(id="sim-" + key, name=name + "（本地模拟）", platform=key,
                   user_id=user_id, marketplace=market) for key, name in names.items()]
    path = os.getenv("PUBLISH_SHOPS_FILE")
    if not path:
        return result
    try:
        shops = TypeAdapter(list[Shop]).validate_json(Path(path).read_bytes())
        if len({s.id for s in shops}) != len(shops):
            raise ValueError
        for s in shops:
            if (not s.live or s.marketplace == "CN" or s.platform == "local" or not s.account
                    or not s.client_id or not s.client_secret.get_secret_value()
                    or not (s.refresh_token if s.platform == "amazon" else s.access_token).get_secret_value()):
                raise ValueError
            if s.user_id == user_id and s.marketplace == market and sku in s.products:
                result.append(s)
    except (OSError, ValueError):
        raise PublishError("上架店铺配置不可用，请联系管理员检查授权文件") from None
    return result


def offer_of(p):
    return max(p["snapshots"], key=lambda row: row["captured_at"])


def validate_product(shop, p):
    offer = offer_of(p)
    if offer["price"] <= 0 or offer["stock"] <= 0:
        raise PublishError("请先维护大于零的售价和可售库存")
    if not shop.live:
        return
    if offer["condition"] != "new" or offer["fulfillment_channel"] != "FBM" or p.get("parent_asin") or p.get("variation_theme"):
        raise PublishError("真实上架暂支持卖家自发货的单规格新品")
    mapping = shop.products[p["sku"]]
    if mapping.max_stock is None or mapping.max_price is None:
        raise PublishError("真实上架须配置 SKU 的价格和库存上限")
    if offer["stock"] > mapping.max_stock or offer["price"] > mapping.max_price:
        raise PublishError("商品库存或价格超出授权上限")
    if shop.platform == "amazon":
        if not any(i["variant"] == "MAIN" for i in p["images"]) or any(
                not i["url"].startswith("https://") for i in p["images"]):
            raise PublishError("Amazon 需要商品主图，所有图片须使用 HTTPS")
        if not p.get("external_id") and not mapping.attributes.get("supplier_declared_has_product_identifier_exemption"):
            raise PublishError("请维护 UPC / EAN 或配置已获批的商品编码豁免")
    elif not (mapping.category_id and mapping.warehouse_id and mapping.image_uris and all(mapping.image_uris)):
        raise PublishError("请配置 TikTok Shop 类目、仓库和已上传的图片 URI")


def amazon_payload(shop, p, content):
    market = MARKETPLACE_IDS[shop.marketplace]
    language = MARKETS[shop.marketplace]["locale"].replace("-", "_")
    offer = offer_of(p)

    def value(v, localized=True):
        return {"value": v, "marketplace_id": market, **({"language_tag": language} if localized else {})}

    attrs = {
        **shop.products[p["sku"]].attributes,
        "item_name": [value(content["title"])],
        "bullet_point": [value(b) for b in content["bullets"]],
        "product_description": [value(content["description"])],
        "brand": [value(p["brand"])], "manufacturer": [value(p["manufacturer"])],
        "model_number": [value(p["model_number"], False)],
        "country_of_origin": [value(p["country_of_origin"], False)],
        "condition_type": [value("new_new", False)],
        "purchasable_offer": [{"marketplace_id": market, "currency": MARKETS[shop.marketplace]["currency"],
                               "our_price": [{"schedule": [{"value_with_tax": offer["price"]}]}]}],
        "fulfillment_availability": [{"fulfillment_channel_code": "DEFAULT", "quantity": offer["stock"]}],
    }
    if p.get("external_id"):
        attrs["externally_assigned_product_identifier"] = [
            {**value(p["external_id"], False), "type": p["external_id_type"].lower()}]
    for img in p["images"]:
        key = ("main_product_image_locator" if img["variant"] == "MAIN"
               else "other_product_image_locator_" + str(int(img["variant"][2:])))
        attrs[key] = [{"marketplace_id": market, "media_location": img["url"]}]
    return {"productType": p["product_type"], "requirements": "LISTING", "attributes": attrs}


def tiktok_payload(shop, p, content):
    m = shop.products[p["sku"]]
    offer = offer_of(p)
    body = "".join(f"<p>{html.escape(line)}</p>" for line in [*content["bullets"], *content["description"].splitlines()] if line)
    return {
        "save_mode": "LISTING", "external_product_id": shop.target(p["sku"])[:32],
        "title": content["title"], "description": body, "category_id": m.category_id,
        "category_version": m.category_version, **({"brand_id": m.brand_id} if m.brand_id else {}),
        "main_images": [{"uri": uri} for uri in m.image_uris], "product_attributes": m.product_attributes,
        "package_weight": {"unit": "KILOGRAM", "value": str(Decimal(str(p["package_weight_g"])) / 1000)},
        "package_dimensions": {"unit": "CENTIMETER", **{
            dim: str(Decimal(str(p[f"package_{dim}_mm"])) / 10) for dim in ("length", "width", "height")}},
        "skus": [{"seller_sku": p["sku"], "inventory": [{"warehouse_id": m.warehouse_id, "quantity": offer["stock"]}],
                  "price": {"amount": f'{offer["price"]:.2f}', "currency": MARKETS[shop.marketplace]["currency"]}}],
    }


def response_json(response):
    if 400 <= response.status_code < 500 and response.status_code not in (408, 409):
        raise PublishError(f"平台拒绝请求（HTTP {response.status_code}），请检查授权、限流和商品配置")
    response.raise_for_status()
    return response.json()


class Amazon:
    def __init__(self, client, shop, sku):
        self.client, self.shop, self.sku = client, shop, sku
        region = "na" if shop.marketplace == "US" else "eu"
        self.url = (f"https://sellingpartnerapi-{region}.amazon.com/listings/2021-08-01/items/"
                    f"{quote(shop.seller_id, safe='')}/{quote(sku, safe='')}")
        self.params = {"marketplaceIds": MARKETPLACE_IDS[shop.marketplace]}

    async def prepare(self, check_existing=False):
        result = response_json(await self.client.post("https://api.amazon.com/auth/o2/token", data={
            "grant_type": "refresh_token", "client_id": self.shop.client_id,
            "client_secret": self.shop.client_secret.get_secret_value(),
            "refresh_token": self.shop.refresh_token.get_secret_value(),
        }))
        self.headers = {"x-amz-access-token": result["access_token"], "user-agent": "ECOperations/1.0 (Language=Python)"}
        if check_existing:
            existing = await self.client.get(self.url, params=self.params, headers=self.headers)
            if existing.status_code != 404:
                response_json(existing)
                raise PublishError("Amazon 店铺已有此 SKU，已停止首次上架以免覆盖")

    async def submit(self, payload):
        data = response_json(await self.client.put(self.url, params=self.params, headers=self.headers, json=payload))
        if data.get("status") == "INVALID":
            codes = ", ".join(str(i.get("code", "")) for i in data.get("issues", []))[:120]
            raise PublishError(f"Amazon 商品校验失败，请核对类目属性（{codes}）")
        if data.get("status") != "ACCEPTED":
            raise ValueError
        return self.sku, data["submissionId"]

    async def status(self, external_id):
        data = response_json(await self.client.get(self.url, headers=self.headers, params={
            **self.params, "includedData": "summaries,issues"}))
        if any(r["marketplaceId"] == self.params["marketplaceIds"] and "BUYABLE" in r["status"]
               for r in data.get("summaries", [])):
            return "published", "Amazon 已确认可购买"
        if any(i.get("severity") == "ERROR" for i in data.get("issues", [])):
            return "attention", "Amazon 报告商品错误，请前往卖家后台核对"
        return "processing", "Amazon 已受理，等待商品可购买"


class TikTok:
    path = "/product/202309/products"

    def __init__(self, client, shop, sku):
        self.client, self.shop = client, shop

    async def prepare(self, check_existing=False):
        # No LWA exchange. Shop access tokens are rotated by the credential provider.
        pass

    async def request(self, path, payload=None):
        query = {"app_key": self.shop.client_id, "shop_cipher": self.shop.shop_cipher, "timestamp": str(int(time.time()))}
        secret = self.shop.client_secret.get_secret_value().encode()
        body = b"" if payload is None else json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode()
        canonical = path + "".join(key + query[key] for key in sorted(query))
        query["sign"] = hmac.new(secret, secret + canonical.encode() + body + secret, hashlib.sha256).hexdigest()
        response = await self.client.request("GET" if payload is None else "POST",
            "https://open-api.tiktokglobalshop.com" + path, params=query, content=body,
            headers={"x-tts-access-token": self.shop.access_token.get_secret_value(), "content-type": "application/json"})
        result = response_json(response)
        if result["code"] != 0:
            raise PublishError(f"TikTok Shop 返回错误码 {int(result['code'])}，请核对授权和商品资料")
        return result["data"]

    async def submit(self, payload):
        data = await self.request(self.path, payload)
        if not data.get("product_id"):
            raise ValueError
        return str(data["product_id"]), ""

    async def status(self, external_id):
        data = await self.request(self.path + "/" + quote(external_id, safe=""))
        if data["status"] == "ACTIVATE":
            return "published", "TikTok Shop 已确认在售"
        if data["status"] in {"FREEZE", "DELETED", "SELLER_DEACTIVATED", "PLATFORM_DEACTIVATED"} or (
                data.get("audit") or {}).get("status") == "FAILED":
            return "attention", "商品未激活，请前往 TikTok Shop 核对审核结果"
        return "processing", "TikTok Shop 已受理，等待商品激活"


CHANNELS = {"amazon": (Amazon, amazon_payload), "tiktok": (TikTok, tiktok_payload)}
