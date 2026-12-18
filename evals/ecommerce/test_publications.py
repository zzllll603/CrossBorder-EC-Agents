"""Run with python -m unittest evals.ecommerce.test_publications. Only touches a fresh localhost DB."""
import asyncio
import hashlib
import hmac
import json
import os
import tempfile
import unittest
from datetime import timedelta
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

import httpx
from fastapi import FastAPI
from motor.motor_asyncio import AsyncIOMotorClient

from src.amazon_simulator.models import Product
from src.amazon_simulator.projections import product_facts
from src.amazon_simulator.seed import seed_dataset
from src.api_view.api import publications as api
from src.api_view.auth import require_user
from src.ecommerce.policies import ListingPolicyInput, ListingPolicyStore, demo_policy
from src.ecommerce.publications import Publications, PublishError, now
from src.ecommerce.repository import EcommerceRepository


class PublicationTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.mongo = AsyncIOMotorClient("mongodb://127.0.0.1:27017", serverSelectionTimeoutMS=2500)
        self.db = self.mongo["test_publications_" + uuid4().hex]
        self.addCleanup(self.mongo.close)
        self.addAsyncCleanup(self.mongo.drop_database, self.db.name)
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.file = Path(self.tmp.name) / "shops.json"
        self.file.write_text("[]")
        self.enterContext(patch.dict(os.environ, PUBLISH_SHOPS_FILE=str(self.file), PUBLISH_LIVE_ENABLED="1", OPS_STOP_WRITES="0"))
        self.worker = Publications(self.db, httpx.MockTransport(self.remote))
        self.repo = EcommerceRepository(self.db)
        self.calls = []
        self.product = p = Product.model_validate(seed_dataset("DE")["products"][0]).model_dump(mode="json")
        p.update(sku="TEST001", external_id_type="EAN", external_id="4006381333931",
                 parent_asin=None, variation_theme=None,
                 images=[{"url": "https://example.invalid/main.jpg", "variant": "MAIN", "width": 900, "height": 900}])
        for offer in p["snapshots"]:
            offer.update(fulfillment_channel="FBM", condition="new")
        await self.db.ec_sim_amazon_products.insert_one({
            "user_id": "alice", "marketplace": "DE", "data": p, "revision": 1, "created_at": now()})
        self.policy = demo_policy("DE")
        self.content = {"title": "Test Uhr", "description": "Test <Uhr>", "bullets": list("ABCDE")}

    async def approve(self):
        key = await self.repo.put_draft("alice", {
            "sku": "TEST001", "marketplace": "DE", "content": self.content,
            "policy": self.policy.model_dump(mode="json"), "validation": {"passed": True},
            "product": {"facts": product_facts(self.product).model_dump(mode="json")}})
        await self.repo.decide_listing("alice", key, "approved", "")
        return key

    async def submit(self, shop_id, draft=None):
        options = await self.worker.options("alice", "DE", "TEST001")
        shop = next(s for s in options["shops"] if s["id"] == shop_id)
        return await self.worker.enqueue("alice", "DE", "TEST001", shop_id, shop["version"], shop["live"], draft)

    async def due(self):
        await self.worker.jobs.update_many({}, {"$set": {"next_at": now() - timedelta(seconds=1)}})
        await self.worker.tick()
        return await self.worker.jobs.find_one({})

    async def test_wait_for_new_approval_then_publish_once(self):
        await self.approve()
        await self.submit("sim-amazon")
        self.assertEqual((await self.due())["state"], "waiting")
        await asyncio.sleep(.005)
        self.content["title"] = "Neue Uhr"
        key = await self.approve()
        self.assertEqual((await self.due())["draft_id"], key)
        await asyncio.gather(self.worker.tick(), self.worker.tick())
        self.assertEqual((await self.worker.jobs.find_one({}))["state"], "published")
        self.assertEqual((await self.db.ec_simulated_offers.find_one({}))["content"], self.content)
        with self.assertRaises(PublishError):
            await self.submit("sim-amazon", key)
        self.assertFalse(self.calls)

    async def test_access_cancel_and_stale_offer(self):
        job = await self.submit("sim-tiktok")
        self.assertEqual(await self.worker.history("bob", "DE", "TEST001"), [])
        with self.assertRaises(PublishError):
            await self.worker.cancel("bob", job["id"])
        await self.worker.cancel("alice", job["id"])
        with self.assertRaises(PublishError):
            await self.submit("sim-tiktok", "0" * 64)
        await self.submit("sim-tiktok", await self.approve())
        await self.db.ec_sim_amazon_products.update_one({}, {"$inc": {"revision": 1}})
        await self.worker.tick()
        self.assertEqual(await self.worker.jobs.count_documents({"state": "failed"}), 1)
        self.assertFalse(await self.db.ec_simulated_offers.find_one({}))

    async def test_http_api(self):
        app = FastAPI()
        app.include_router(api.router)
        app.dependency_overrides[require_user] = lambda: "alice"
        self.enterContext(patch.object(api, "get_db", return_value=self.db))
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            path = "/api/ecommerce/publications"
            params = {"marketplace": "DE", "sku": "TEST001"}
            options = (await client.get(path + "/options", params=params)).json()
            shop = options["shops"][0]
            data = dict(params, shop_id=shop["id"], version=shop["version"], live=False)
            self.assertEqual((await client.post(path, json=data)).status_code, 422)
            data["draft_id"] = None
            self.assertEqual((await client.post(path, json={**data, "live": True})).status_code, 409)
            result = await client.post(path, json=data)
            self.assertEqual(result.status_code, 202)
            self.assertEqual((await client.post(path, json=data)).status_code, 409)
            job = (await client.get(path, params=params)).json()[0]
            self.assertNotIn("user_id", job)
            self.assertEqual((await client.post(path + "/" + job["id"] + "/cancel")).status_code, 204)

    async def configure(self, platform):
        settings = {"id": "live", "user_id": "alice", "name": "Test", "marketplace": "DE",
                    "platform": platform, "seller_id": "seller", "client_id": "client", "client_secret": "secret",
                    "refresh_token": "refresh", "shop_cipher": "cipher", "access_token": "token",
                    "products": {"TEST001": {"max_stock": 10000, "max_price": 10000, "category_id": "12", "warehouse_id": "34", "image_uris": ["img"]}}}
        self.file.write_text(json.dumps([settings]))
        with self.assertRaises(PublishError):
            await self.submit("live", await self.approve())
        fields = self.policy.model_dump(exclude={"id", "locale", "source"})
        self.policy = await ListingPolicyStore(self.db).put("alice", ListingPolicyInput(**fields))
        await self.submit("live", await self.approve())

    def remote(self, request):
        self.calls.append(request)
        if request.url.host == "api.amazon.com":
            return httpx.Response(200, json={"access_token": "token"})
        if request.url.host == "sellingpartnerapi-eu.amazon.com":
            if request.method == "PUT":
                return httpx.Response(200, json={"submissionId": "abc", "status": "ACCEPTED"})
            if "includedData" not in request.url.params:
                return httpx.Response(404)
            return httpx.Response(200, json={"summaries": [{"marketplaceId": "A1PA6795UKMFR9", "status": ["BUYABLE"]}]})
        data = {"product_id": "987"} if request.method == "POST" else {"status": "ACTIVATE"}
        return httpx.Response(200, json={"code": 0, "data": data})

    async def test_emergency_stop_and_binding(self):
        await self.configure("amazon")
        with self.assertRaisesRegex(PublishError, "必须绑定"):
            await self.submit("live")
        with patch.dict(os.environ, OPS_STOP_WRITES="1"):
            self.assertEqual((await self.due())["state"], "failed")
        self.assertFalse(self.calls)

    async def test_amazon_acceptance_and_buyable(self):
        await self.configure("amazon")
        self.assertEqual((await self.due())["state"], "processing")
        put = self.calls[-1]
        self.assertEqual(put.method, "PUT")
        self.assertEqual(put.headers["x-amz-access-token"], "token")
        attrs = json.loads(put.content)["attributes"]
        self.assertEqual(attrs["item_name"][0]["value"], "Test Uhr")
        self.assertEqual(attrs["purchasable_offer"][0]["currency"], "EUR")
        self.assertEqual((await self.due())["state"], "published")

    async def test_tiktok_signature_and_activation(self):
        await self.configure("tiktok")
        self.assertEqual((await self.due())["state"], "processing")
        req = self.calls[-1]
        stamp = req.url.params["timestamp"]
        signed = f"secret/product/202309/productsapp_keyclientshop_cipherciphertimestamp{stamp}".encode() + req.content + b"secret"
        self.assertEqual(req.url.params["sign"], hmac.new(b"secret", signed, hashlib.sha256).hexdigest())
        body = json.loads(req.content)
        self.assertIn("&lt;Uhr&gt;", body["description"])
        self.assertEqual(body["skus"][0]["inventory"][0]["warehouse_id"], "34")
        self.assertEqual((await self.due())["state"], "published")

    async def test_uncertain_result_is_not_replayed(self):
        await self.configure("tiktok")
        def timeout(request):
            self.calls.append(request)
            raise httpx.ReadTimeout("connection lost")
        self.worker.transport = httpx.MockTransport(timeout)
        self.assertEqual((await self.due())["state"], "attention")
        await self.due()
        self.assertEqual(len(self.calls), 1)
        with self.assertRaises(PublishError):
            await self.submit("live", await self.approve())

    async def test_crash_in_submit_never_resends(self):
        await self.configure("tiktok")
        await self.worker.jobs.update_one({}, {"$set": {"state": "submitting"}})
        row = await self.due()
        self.assertEqual(row["state"], "attention")
        with self.assertRaises(PublishError):
            await self.worker.recheck("alice", row["_id"])
        self.assertFalse(self.calls)

    async def test_recheck_after_audit_only_reads(self):
        await self.configure("tiktok")
        row = await self.due()
        await self.worker.jobs.update_one({}, {"$set": {"state": "attention"}})
        with self.assertRaises(PublishError):
            await self.worker.recheck("bob", row["_id"])
        await self.worker.recheck("alice", row["_id"])
        self.assertEqual((await self.due())["state"], "published")
        self.assertEqual([r.method for r in self.calls], ["POST", "GET"])

    async def test_existing_amazon_sku_is_not_overwritten(self):
        await self.configure("amazon")
        def existing(request):
            if request.method == "GET":
                self.calls.append(request)
                return httpx.Response(200, json={"sku": "TEST001"})
            return self.remote(request)
        self.worker.transport = httpx.MockTransport(existing)
        self.assertEqual((await self.due())["state"], "failed")
        self.assertEqual([r.method for r in self.calls], ["POST", "GET"])

    async def test_cn_and_pagination(self):
        await self.db.ec_sim_amazon_products.insert_one({
            "user_id": "alice", "marketplace": "CN", "data": self.product, "revision": 1, "created_at": now()})
        options = await self.worker.options("alice", "CN", "TEST001")
        self.assertEqual([s["platform"] for s in options["shops"]], ["local"])
        self.assertEqual(options["currency"], "CNY")
        await self.submit("sim-amazon")
        await self.submit("sim-tiktok")
        self.assertEqual(len(await self.worker.history("alice", "DE")), 2)
        self.assertEqual(len(await self.worker.history("alice", "DE", offset=1)), 1)
        self.assertEqual(len(await self.worker.history("alice", "CN")), 0)
