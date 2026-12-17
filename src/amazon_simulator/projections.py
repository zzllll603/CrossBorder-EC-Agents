"""Convert maintenance records to catalog facts and market research rows."""

import unicodedata

from pydantic import ValidationError

from ..ecommerce.catalog import ProductFacts

MEASUREMENTS = ("case_diameter_mm", "case_thickness_mm", "strap_width_mm", "weight_g")
STRAP_MATERIALS = {
    alias: value
    for value, aliases in {
        "silicone": ("silicone", "silikon", "silicona", "硅胶"),
        "leather": ("leather", "leder", "cuir", "pelle", "piel", "皮革", "真皮"),
        "stainless_steel": ("stainless_steel", "stainless steel", "stainless steel mesh", "edelstahl",
                            "edelstahl-milanaise", "acier inoxydable", "acciaio inossidabile",
                            "acero inoxidable", "不锈钢", "不锈钢编织网带"),
        "nylon": ("nylon", "nailon", "尼龙"),
    }.items() for alias in aliases
}


def product_facts(product: dict) -> ProductFacts:
    material = unicodedata.normalize("NFKC", product["strap_material"]).strip().casefold()
    facts = {field: product.get(field) for field in ProductFacts.model_fields if field != "category"}
    facts.update(name=product["title"], strap_material=STRAP_MATERIALS.get(material))
    try:
        return ProductFacts.model_validate(facts)
    except ValidationError as exc:
        unknown = {error["loc"][0] for error in exc.errors()}
        if not unknown.issubset(MEASUREMENTS):
            raise
        # Older records can contain dimensions outside the product specification range.
        return ProductFacts.model_validate({**facts, **dict.fromkeys(unknown)})


def competitor_row(product: dict) -> dict:
    return {
        "asin": product["asin"], "brand": product["brand"], "title": product["title"],
        "selling_points": product["bullet_points"],
        "snapshots": [{key: snap[key] for key in ("captured_at", "price", "rating", "review_count")}
                      for snap in product["snapshots"]],
    }


def keyword_row(keyword: dict) -> dict:
    return {
        "keyword": keyword["keyword"], "kind": keyword["kind"],
        "metrics": [{key: metric[key] for key in ("captured_at", "search_volume", "competition")}
                    for metric in keyword["metrics"]],
    }


def review_row(review: dict) -> dict:
    return {key: review[key] for key in ("asin", "content", "rating", "captured_at")}
