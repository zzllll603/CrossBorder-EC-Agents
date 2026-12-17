"""Business regression checks for imported data, provider contracts and Listing rules."""
from datetime import date
from io import BytesIO, StringIO
from types import SimpleNamespace
import csv
import unittest
from unittest.mock import AsyncMock, patch

from fastapi import FastAPI
from fastapi.testclient import TestClient
import httpx
from openpyxl import Workbook
from pymongo.errors import PyMongoError

from src.api_view.api.market import router
from src.api_view.auth import require_user
from src.ecommerce.catalog import DEMO_FACTS
from src.ecommerce.listing import (
    ListingDraft, QualityAssessment, QualityMetrics, _document_specs, _keyword_selection, create_draft, validate,
)
from src.ecommerce.market import HTTPSMarketProvider, MarketService, MarketStore, validate_rows
from src.ecommerce.policies import ListingPolicy, ListingPolicyInput, ListingPolicyStore, demo_policy
from src.ecommerce.product_import import ProductImportError, parse_product_table
from src.ecommerce.tasks import OperationsRequest


class MarketDataTests(unittest.IsolatedAsyncioTestCase):
    async def test_market_simulator_precedence_provenance_and_empty_matches(self):
        rows = [{"keyword": "Ladies Ｗａｔｃｈ", "kind": "core", "metrics": [
            {"captured_at": "2026-10-01", "search_volume": 1800, "competition": 0.35},
        ]}]
        store = AsyncMock(spec=MarketStore)
        store.current.return_value = {"id": "authorized-import", "imported_at": "2026-12-01",
                                      "reference": "授权导出", "records": rows}
        store.simulator_rows.return_value = rows
        service = MarketService(store)

        with patch.object(HTTPSMarketProvider, "from_env") as provider:
            imported = await service.query("owner", "keywords", "UK", limit=3)
            self.assertEqual(imported["source"], "import")
            store.simulator_rows.assert_not_awaited()
            simulated = await service.query("owner", "keywords", "UK", source="simulator",
                                            seed_keywords=["watch"], limit=3)
            self.assertEqual(simulated["source"], "simulator")
            self.assertTrue(simulated["provenance"]["simulated"])
            self.assertEqual(simulated["keywords"][0]["latest"]["search_volume"], 1800)

            store.current.return_value = None
            store.simulator_rows.return_value = []
            missing = await service.query("owner", "keywords", "UK", seed_keywords=["missing"], limit=3)
            self.assertEqual((missing["source"], missing["keywords"]), ("simulator", []))
            store.simulator_rows.assert_awaited_with("owner", "UK", "keywords", asins=[], seed_keywords=["missing"])
            provider.assert_not_called()

    async def test_explicit_simulator_errors_do_not_fall_back(self):
        store = AsyncMock(spec=MarketStore)
        store.current.return_value = None
        store.simulator_rows.return_value = None
        service = MarketService(store)
        with patch.object(HTTPSMarketProvider, "from_env") as provider:
            for marketplace in ("CN", "FR", "IT", "ES", "US"):
                absent = await service.query("owner", "reviews", marketplace, source="simulator", limit=10)
                self.assertEqual(absent["error"], "MARKET_SIMULATOR_NOT_INITIALIZED")
            store.simulator_rows.side_effect = PyMongoError("simulated test database failure")
            failure = await service.query("owner", "reviews", "US", limit=10)
            self.assertEqual((failure["error"], failure["source"]), ("MARKET_SIMULATOR_UNAVAILABLE", "simulator"))
            provider.assert_not_called()

    async def test_china_market_fixtures_and_imported_native_ids(self):
        store = AsyncMock(spec=MarketStore)
        store.current.return_value = None
        store.simulator_rows.return_value = None
        service = MarketService(store)
        with patch.object(HTTPSMarketProvider, "from_env") as provider:
            competitors = await service.query("owner", "competitors", "CN", limit=3)
            keywords = await service.query("owner", "keywords", "CN", seed_keywords=["女士手表"], limit=10)
            reviews = await service.query("owner", "reviews", "CN", asins=["CN-DEMO-WATCH-01"], limit=10)
            provider.assert_not_called()
        self.assertEqual((competitors["source"], competitors["currency"], competitors["locale"]),
                         ("demo", "CNY", "zh-CN"))
        self.assertEqual(len(competitors["competitors"]), 3)
        self.assertEqual(keywords["keywords"][0]["keyword"], "女士手表")
        self.assertEqual(reviews["sample_size"], 2)

        item_id = "ShopA-123456789012"
        rows = validate_rows("reviews", [{"asin": item_id, "content": "表带太短", "rating": 2,
                                         "captured_at": "2026-12-01"}], "CN")
        store.current.return_value = {"id": "cn1", "reference": "授权导出", "imported_at": "2026-12-01",
                                      "records": rows}
        request = OperationsRequest(marketplace="CN", operations=["reviews"], asins=[item_id])
        imported = await service.query("owner", "reviews", request.marketplace, asins=request.asins, limit=10)
        self.assertEqual((imported["source"], imported["reviews"][0]["asin"]), ("import", item_id))
        invalid = await service.query("owner", "reviews", "DE", asins=[item_id], limit=10)
        self.assertEqual(invalid["error"], "INVALID_MARKET_ITEM_ID")

    async def test_authorized_provider_request_and_provenance(self):
        calls = []

        def transport_handler(request: httpx.Request):
            calls.append(request)
            return httpx.Response(200, json={"items": [{
                "keyword": "rechteckige damenuhr", "kind": "long_tail",
                "metrics": [{"captured_at": "2026-11-27", "search_volume": 901, "competition": 0.42}],
            }]})

        provider = HTTPSMarketProvider(
            "https://authorized.example/v1", "test-token", "示例授权接口",
            transport=httpx.MockTransport(transport_handler),
        )
        store = AsyncMock(spec=MarketStore)
        store.current.return_value = None
        store.simulator_rows.return_value = None
        with patch.object(HTTPSMarketProvider, "from_env", return_value=provider):
            result = await MarketService(store).query("operator", "keywords", "DE",
                                                      seed_keywords=["damenuhr"], limit=10)
        self.assertEqual(result["source"], "provider")
        self.assertEqual(result["provenance"]["reference"], "示例授权接口")
        self.assertEqual(result["keywords"][0]["latest"]["search_volume"], 901)
        self.assertEqual(calls[0].headers["authorization"], "Bearer test-token")
        self.assertEqual(calls[0].url.path, "/v1/keywords")
        self.assertEqual(calls[0].url.params.get("marketplace"), "DE")
        self.assertEqual(calls[0].url.params.get("keyword"), "damenuhr")
        store.current.assert_awaited_once_with("operator", "DE", "keywords")

    async def test_provider_failure_does_not_mix_in_demo_rows(self):
        provider = HTTPSMarketProvider(
            "https://authorized.example", "test-token", "示例授权接口",
            transport=httpx.MockTransport(lambda request: httpx.Response(401)),
        )
        store = AsyncMock(spec=MarketStore)
        store.current.return_value = None
        store.simulator_rows.return_value = None
        with patch.object(HTTPSMarketProvider, "from_env", return_value=provider):
            result = await MarketService(store).query("operator", "competitors", "UK", limit=3)
        self.assertEqual(result["error"], "MARKET_PROVIDER_UNAVAILABLE")
        self.assertNotIn("competitors", result)

    async def test_explicit_listing_source_failure_does_not_write_draft(self):
        repository = AsyncMock()
        repository.product.return_value = {"source": "catalog", "facts": DEMO_FACTS.model_dump()}
        market = AsyncMock(spec=MarketService)
        market.query.return_value = {"error": "MARKET_PROVIDER_UNAVAILABLE", "source": "provider"}
        result = await create_draft(repository, None, "owner", "DE", "WATCH-33", ["title"], [], "",
                                    market_service=market, market_source="provider")
        self.assertEqual(result["error"], "MARKET_PROVIDER_UNAVAILABLE")
        market.query.assert_awaited_once_with("owner", "keywords", "DE", source="provider", limit=12)
        repository.put_draft.assert_not_called()

    async def test_listing_does_not_use_simulator_when_explicit_source_is_unavailable(self):
        repository = AsyncMock()
        repository.product.return_value = {"source": "catalog", "facts": DEMO_FACTS.model_dump()}
        market = AsyncMock(spec=MarketService)
        market.query.return_value = {"error": "MARKET_SIMULATOR_NOT_INITIALIZED", "source": "simulator"}
        result = await create_draft(repository, None, "owner", "US", "WATCH-33", ["title"], [], "",
                                    market_service=market, market_source="simulator")
        self.assertEqual(result["error"], "MARKET_SIMULATOR_NOT_INITIALIZED")
        repository.put_draft.assert_not_called()

    def test_simulated_keyword_cannot_shadow_identical_knowledge_keyword(self):
        keyword = "ladies watch"
        selection = _keyword_selection(
            {"source": "simulator", "keywords": [{"keyword": keyword, "kind": "core",
                                                     "latest": {"search_volume": 3000}}]},
            [{"citation": "approved-watch-keywords@v1#1", "text": f"keyword: {keyword}"}], DEMO_FACTS,
        )
        self.assertEqual([row["source"] for row in selection], ["approved-watch-keywords@v1#1"])

    async def test_imported_raw_reviews_are_labeled_and_counted(self):
        store = AsyncMock(spec=MarketStore)
        store.current.return_value = {
            "id": "reviews-001", "reference": "合法来源报告", "imported_at": "2026-12-01T00:00:00Z",
            "records": validate_rows("reviews", [
                {"asin": "B0EXAMPLE1", "content": "Das Armband ist schlecht", "rating": 2,
                 "captured_at": "2026-11-30"},
                {"asin": "B0EXAMPLE1", "content": "Great design", "captured_at": "2026-11-20"},
            ]),
        }
        result = await MarketService(store).query("operator", "reviews", "DE",
                                                  asins=["B0EXAMPLE1", "B0MISSING1"], limit=1)
        self.assertEqual(result["source"], "import")
        self.assertEqual(result["missing_asins"], ["B0MISSING1"])
        self.assertEqual(result["sample_size"], 2)
        self.assertEqual(result["returned_count"], 1)
        self.assertEqual(result["sentiment_counts"], {"negative": 1, "positive": 1})
        self.assertEqual(result["topic_counts"], {"strap_fit": 1, "appearance": 1})
        self.assertEqual(result["reviews"][0]["sentiment_method"], "rating")


class ProductAndPolicyTests(unittest.IsolatedAsyncioTestCase):
    def test_product_manual_fills_missing_listing_specs_and_warnings_do_not_claim_suitability(self):
        facts = DEMO_FACTS.model_copy(update={
            "case_shape": "round", "strap_width_mm": None, "case_thickness_mm": 9,
            "swimming_suitable": None, "diving_suitable": None,
        })
        manual = {"marketplace": "CN", "sku": facts.sku, "doc_type": "product_manual",
                  "text": "**表盘形状：** 矩形\n**表盘厚度：** 11 mm\n**表带宽度：** 11 mm"}
        draft = ListingDraft(
            title="女士手表 矩形表盘 圆形表壳",
            description="表盘厚度11毫米，表壳厚度9毫米，表带宽度11毫米。"
                        "请勿在游泳、潜水、淋浴（尤其是热水澡）或桑拿时佩戴。",
        )
        sections = ["title", "description"]
        policy = demo_policy("CN")
        specs = _document_specs([manual], "CN", facts.sku)
        check = validate(draft, facts, sections, [], policy, document_specs=specs)
        self.assertEqual(check["issues"], [])

        for text in ("适合游泳和潜水。", "请勿在淋浴时佩戴，但支持游泳和潜水。"):
            broad_claim = draft.model_copy(update={"description": draft.description + text})
            check = validate(broad_claim, facts, sections, [], policy, document_specs=specs)
            self.assertEqual(len(check["issues"]), 2)

        for other_source in ({"sku": "OTHER"}, {"marketplace": "DE"}, {"doc_type": "competitor_report"}):
            unrelated = _document_specs([{**manual, **other_source}], "CN", facts.sku)
            self.assertEqual(unrelated, {})
            self.assertFalse(validate(draft, facts, sections, [], policy, document_specs=unrelated)["passed"])

        conflicting = _document_specs([manual, {**manual, "text": "**表带宽度：** 12 mm"}], "CN", facts.sku)
        self.assertFalse(validate(draft, facts, sections, [], policy, document_specs=conflicting)["passed"])
        catalog_width = facts.model_copy(update={"strap_width_mm": 12})
        self.assertFalse(validate(draft, catalog_width, sections, [], policy, document_specs=specs)["passed"])

    def test_chinese_listing_checks_contiguous_keywords_and_local_units(self):
        policy = demo_policy("CN").model_copy(update={"banned_phrases": ["限时优惠"]})
        self.assertEqual(policy.locale, "zh-CN")
        draft = ListingDraft(title="矩形女士手表，表壳直径33毫米，表带宽度11毫米")
        self.assertTrue(validate(draft, DEMO_FACTS, ["title"], ["女士手表"], policy)["passed"])
        invalid = ListingDraft(title="限时优惠女士手表，表壳直径11毫米，表带宽度33毫米")
        result = validate(invalid, DEMO_FACTS, ["title"], ["女士手表"], policy)
        self.assertFalse(result["passed"])
        self.assertEqual(len(result["issues"]), 3)

    def test_csv_and_xlsx_validate_every_product_before_write(self):
        values = {**DEMO_FACTS.model_dump(), "sku": "WATCH-NEW"}
        output = StringIO()
        writer = csv.DictWriter(output, fieldnames=list(values))
        writer.writeheader()
        writer.writerow(values)
        self.assertEqual(parse_product_table("products.csv", output.getvalue().encode())[0].sku, "WATCH-NEW")
        writer.writerow({**values, "sku": "WATCH-BAD", "case_diameter_mm": "invalid"})
        with self.assertRaises(ProductImportError) as invalid:
            parse_product_table("products.csv", output.getvalue().encode())
        self.assertEqual(invalid.exception.issues[0]["row"], 3)
        workbook = Workbook()
        workbook.active.append(list(values))
        workbook.active.append(list(values.values()))
        stream = BytesIO()
        workbook.save(stream)
        self.assertEqual(parse_product_table("products.xlsx", stream.getvalue())[0].sku, "WATCH-NEW")

    def test_deterministic_shape_features_negation_and_policy_limit(self):
        old_failure = ListingDraft(title="Runde Damenuhr mit Bluetooth und GPS")
        result = validate(old_failure, DEMO_FACTS, ["title"], [])
        self.assertFalse(result["passed"])
        self.assertEqual(len(result["issues"]), 3)
        negated = ListingDraft(title="Damenuhr ohne Bluetooth. Nicht zum Schwimmen geeignet.")
        self.assertTrue(validate(negated, DEMO_FACTS, ["title"], [])["passed"])
        self.assertTrue(validate(ListingDraft(title="长方形表壳女士腕表"), DEMO_FACTS, ["title"], [])["passed"])
        policy = demo_policy("DE").model_copy(update={"title_max_chars": 15, "banned_phrases": ["Sonderangebot"]})
        self.assertFalse(validate(ListingDraft(title="Damenuhr Sonderangebot"), DEMO_FACTS, ["title"], [], policy)["passed"])

    def test_adjacent_dimensions_do_not_reuse_neighboring_labels(self):
        for title in (
            "33 mm Durchmesser, 11 mm Gehäusehöhe und 11 mm Armbandbreite",
            "33 mm Durchmesser und 11 mm dickes Gehäuse, Bandbreite 11 mm",
            "Durchmesser: 33 mm, Gehäusedicke: 11 mm und Armbandbreite 11 mm",
            "33 mm case diameter and case thickness 11 mm, strap width 11 mm",
        ):
            with self.subTest(title=title):
                self.assertTrue(validate(ListingDraft(title=title), DEMO_FACTS, ["title"], [])["passed"])
        for title in (
            "11 mm Durchmesser, 11 mm Gehäusehöhe und 11 mm Armbandbreite",
            "33 mm Durchmesser, 33 mm Gehäusehöhe und 11 mm Armbandbreite",
            "11 mm case diameter and case thickness 11 mm, strap width 33 mm",
        ):
            with self.subTest(title=title):
                self.assertFalse(validate(ListingDraft(title=title), DEMO_FACTS, ["title"], [])["passed"])

    async def test_policy_is_selected_by_market_category_and_date(self):
        policy = demo_policy("UK").model_copy(update={"id": "eng-rules1", "source": "import", "version": "v1"})
        collection = AsyncMock()
        collection.find_one.return_value = {"policy": policy.model_dump(mode="json")}
        store = ListingPolicyStore(SimpleNamespace(ec_listing_policies=collection))
        actual = await store.active("operator", "UK", on_date=date(2026, 12, 9))
        self.assertEqual(actual.id, "eng-rules1")
        filters = collection.find_one.await_args.args[0]
        self.assertEqual(filters["user_id"], "operator")
        self.assertEqual(filters["policy.marketplace"], "UK")
        self.assertEqual(filters["policy.effective_date"], {"$lte": "2026-12-09"})

    async def test_separate_evidence_policy_and_quality_metrics_drive_iteration(self):
        repository = AsyncMock()
        repository.product.return_value = {"source": "catalog", "facts": DEMO_FACTS.model_dump()}
        repository.put_draft.return_value = "draft-001"
        policy = ListingPolicy(**ListingPolicyInput(
            marketplace="DE", version="editorial-1", effective_date=date(2026, 12, 1),
            reference="导入规则", title_max_chars=40, bullet_max_chars=80, description_max_chars=120,
            minimum_quality_score=4,
        ).model_dump(), id="rules-001", locale="de-DE", source="import")
        policy_store = AsyncMock(spec=ListingPolicyStore)
        policy_store.active.return_value = policy
        provider = AsyncMock(spec=MarketService)
        provider.query.return_value = {"source": "import", "keywords": []}
        maker, grader = AsyncMock(), AsyncMock()
        maker.ainvoke.return_value = ListingDraft(title="Schmale Damenuhr")
        scores = QualityMetrics(language=5, localization=5, readability=5, evidence_grounding=4, compliance=5)
        grader.ainvoke.side_effect = [
            QualityAssessment(passed=True, issues=[], metrics=scores, citations=["not-provided"]),
            QualityAssessment(passed=True, issues=[], metrics=scores.model_copy(update={"localization": 2})),
            QualityAssessment(passed=True, issues=[], metrics=scores, citations=["PRODUCT_CATALOG", policy.id]),
        ]

        async def fake_retrieve(*args, kinds, **kwargs):
            matches = [{"text": "keyword: schmale damenuhr", "citation": "keywords-doc#1",
                        "document": "关键词表", "location": "第 2 行", "source": "upload"}] if kinds == ("keywords",) else []
            return {"matches": matches, "truncated": False}

        model = SimpleNamespace(with_structured_output=lambda schema, **kwargs: maker if schema is ListingDraft else grader)
        with patch("src.ecommerce.listing.retrieve", side_effect=fake_retrieve) as retrieve:
            result = await create_draft(repository, model, "operator", "DE", "WATCH-33", ["title"], [], "",
                                        market_service=provider, policy_store=policy_store,
                                        research_context={"competitors": [{"asin": "B0EXAMPLE1"}]})
        self.assertEqual({args.kwargs["kinds"][0] for args in retrieve.await_args_list},
                         {"product", "policy", "keywords"})
        self.assertEqual(result["policy"]["id"], "rules-001")
        self.assertEqual(result["keyword_selection"][0]["source"], "keywords-doc#1")
        self.assertEqual(result["validation"]["attempts"], 3)
        self.assertTrue(result["validation"]["passed"], result)
        self.assertEqual(result["validation"]["quality"]["metrics"]["evidence_grounding"], 4)

    async def test_scoped_revision_preserves_other_fields_and_style_suggestions_do_not_block(self):
        repository = AsyncMock()
        repository.product.return_value = {"source": "catalog", "facts": DEMO_FACTS.model_dump()}
        repository.put_draft.return_value = "revision-002"
        repository.listing.return_value = {
            "sku": "WATCH-33", "marketplace": "DE", "status": "revision_requested",
            "sections": ["title", "description"], "validation": {"rules": {"required_keywords": ["damenuhr"]}},
            "content": {"title": "Rechteckige Damenuhr", "description": "Ein schlichtes Design für den Alltag."},
            "human_feedback": "Bitte nur den Titel kürzer formulieren.",
        }
        maker, grader = AsyncMock(), AsyncMock()
        maker.ainvoke.return_value = ListingDraft(title="Schmale Damenuhr", description="Diese Beschreibung wurde geändert.")
        grader.ainvoke.return_value = QualityAssessment(
            passed=True, issues=[], suggestions=["Eine formale Alternative ist möglich."],
            citations=["PRODUCT_CATALOG"],
            metrics=QualityMetrics(language=5, localization=5, readability=5, evidence_grounding=5, compliance=5),
        )
        model = SimpleNamespace(with_structured_output=lambda schema, **kwargs: maker if schema is ListingDraft else grader)
        with patch("src.ecommerce.listing.retrieve", new=AsyncMock(return_value={"matches": [], "truncated": False})):
            result = await create_draft(repository, model, "operator", "DE", "WATCH-33", ["title"], [], "",
                                        previous_draft_id="draft-001")
        self.assertTrue(result["validation"]["passed"])
        self.assertEqual(result["content"]["title"], "Schmale Damenuhr")
        self.assertEqual(result["content"]["description"], "Ein schlichtes Design für den Alltag.")
        self.assertEqual(result["validation"]["issues"], [])
        self.assertEqual(result["validation"]["quality"]["suggestions"], ["Eine formale Alternative ist möglich."])

    def test_bulk_route_uses_authenticated_owner(self):
        app = FastAPI()
        app.include_router(router)
        app.dependency_overrides[require_user] = lambda: "session-owner"
        store = AsyncMock(return_value=["WATCH-BULK"])
        values = {**DEMO_FACTS.model_dump(), "sku": "WATCH-BULK"}
        output = StringIO()
        writer = csv.DictWriter(output, fieldnames=values)
        writer.writeheader()
        writer.writerow(values)
        with patch("src.api_view.api.market.put_products", store):
            response = TestClient(app).post("/api/ecommerce/products/import?user_id=other",
                                            files={"file": ("facts.csv", output.getvalue().encode())})
        self.assertEqual(response.status_code, 201, response.text)
        self.assertEqual(response.json()["skus"], ["WATCH-BULK"])
        self.assertEqual(store.await_args.args[0], "session-owner")
        self.assertEqual(store.await_args.args[1][0].sku, "WATCH-BULK")
