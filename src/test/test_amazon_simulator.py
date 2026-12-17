"""Regression checks for seed coherence and simulator API boundaries."""

from copy import deepcopy
import unittest
from unittest.mock import AsyncMock

from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import ValidationError

from src.amazon_simulator.models import RESOURCE_MODELS, InvalidMarketplaceRecord, Keyword, Product, normalize_record_identifiers
from src.amazon_simulator.projections import product_facts
from src.amazon_simulator.seed import seed_dataset
from src.amazon_simulator.store import SimulatorStore
from src.api_view.api.amazon_simulator import get_store, router
from src.api_view.auth import require_user
from src.ecommerce.catalog import MARKETS, search_competitors, search_keywords, search_reviews
from src.ecommerce.listing import ListingDraft, validate
from src.ecommerce.rag.config import MARKET_LOCALE


class SeedValidationTests(unittest.TestCase):
    def test_all_markets_have_valid_and_related_records(self):
        self.assertEqual(set(MARKETS), set(MARKET_LOCALE))
        for market in MARKET_LOCALE:
            with self.subTest(market=market):
                dataset = seed_dataset(market)
                checked = {kind: [normalize_record_identifiers(market, model.model_validate(row))
                                  for row in dataset[kind]]
                           for kind, model in RESOURCE_MODELS.items()}
                asins = {item.asin for item in checked["products"]}
                self.assertEqual(len(asins), 8)
                self.assertEqual(sum(len(item.snapshots) for item in checked["products"]), 40)
                self.assertEqual(len(checked["reviews"]), 64)
                self.assertEqual(len(checked["keywords"]), 28)
                self.assertEqual(sum(len(item.metrics) for item in checked["keywords"]), 112)
                self.assertTrue(all(item.asin in asins for item in checked["reviews"]))
                self.assertTrue(all(item.asin is None or item.asin in asins for item in checked["keywords"]))

    def test_new_amazon_market_defaults_are_localized_before_seed_loading(self):
        for market, locale in (("FR", "fr-FR"), ("IT", "it-IT"), ("ES", "es-ES")):
            with self.subTest(market=market):
                competitors = search_competitors(market)
                item_id = competitors["competitors"][0]["asin"]
                self.assertEqual((competitors["locale"], competitors["currency"]), (locale, "EUR"))
                self.assertTrue(search_keywords(market)["keywords"])
                reviews = search_reviews(market, [item_id])["reviews"]
                self.assertTrue(reviews and all(row["asin"] == item_id and row.get("sentiment") for row in reviews))

    def test_local_item_identifier_preserves_case_and_scope(self):
        product = Product.model_validate({**seed_dataset("US")["products"][0], "asin": "ShopA-123456789012"})
        self.assertEqual(normalize_record_identifiers("CN", product).asin, "ShopA-123456789012")
        with self.assertRaisesRegex(InvalidMarketplaceRecord, "Amazon ASIN"):
            normalize_record_identifiers("FR", product)

    def test_maintained_product_facts_keep_unrecorded_features_unknown(self):
        row = seed_dataset("CN")["products"][0]
        facts = product_facts(row)
        self.assertEqual((facts.sku, facts.strap_material, facts.case_diameter_mm), (row["sku"], "silicone", 33))
        self.assertIsNone(facts.case_shape)
        self.assertIsNone(facts.gps)
        self.assertFalse(validate(ListingDraft(title="女士手表无卫星定位"), facts, ["title"], [])["passed"])

        confirmed = product_facts({**row, "luminous_hands": True, "case_shape": "rectangular"})
        self.assertTrue(validate(ListingDraft(title="矩形女士手表配有夜光指针"), confirmed, ["title"], [])["passed"])

    def test_invalid_history_and_funnel_are_rejected(self):
        data = deepcopy(seed_dataset("US"))
        product = data["products"][0]
        product["snapshots"].append(product["snapshots"][0])
        with self.assertRaisesRegex(ValidationError, "历史日期必须唯一"):
            Product.model_validate(product)
        keyword = data["keywords"][0]
        keyword["metrics"][0]["purchases"] = keyword["metrics"][0]["clicks"] + 1
        with self.assertRaisesRegex(ValidationError, "指标须满足"):
            Keyword.model_validate(keyword)


class SimulatorRouteTests(unittest.TestCase):
    def test_feed_uses_authenticated_market_scope_and_marks_simulation(self):
        store = AsyncMock(spec=SimulatorStore)
        store.available.return_value = True
        store.feed.return_value = []
        app = FastAPI()
        app.include_router(router)
        app.dependency_overrides[get_store] = lambda: store
        path = "/api/amazon-simulator/feed/reviews?marketplace=DE&asin=Z0SDE00001"
        with TestClient(app) as client:
            self.assertEqual(client.get(path).status_code, 401)
            app.dependency_overrides[require_user] = lambda: "test-owner"
            result = client.get(path)
            self.assertEqual(result.json(), {"source": "simulator", "simulated": True, "items": []})
        store.available.assert_awaited_once_with("test-owner", "DE")
        store.feed.assert_awaited_once_with("test-owner", "DE", "reviews", asins=["Z0SDE00001"],
                                            seed_keywords=None)
