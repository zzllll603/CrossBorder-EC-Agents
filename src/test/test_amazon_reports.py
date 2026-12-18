"""Native completed-report readers with offline provider responses."""

from datetime import date
import gzip
import json
import unittest

import httpx

from src.ecommerce.operations import sync


class AmazonReportTests(unittest.TestCase):
    def read(self, provider, payload, *, wrong_market=False):
        ads = provider == "amazon_ads"
        day = date(2026, 12, 1)
        cfg = sync.Binding(
            actor="operator",
            store="S-DE",
            dataset="ad_products" if ads else "sales",
            seller="seller1",
            currency="EUR",
            marketplace="DE",
            profile="123" if ads else "",
            client_id="client",
            provider=provider,
            token="fixture",
            retention_days=30,
            report_id="R1",
            report_start=day,
            report_end=day,
        )
        url = "https://fixture.s3.amazonaws.com/download"

        def handler(req):
            self.assertEqual(req.method, "GET")
            if req.url.host == "fixture.s3.amazonaws.com":
                self.assertNotIn("Authorization", req.headers)
                self.assertNotIn("x-amz-access-token", req.headers)
                return httpx.Response(200, content=gzip.compress(json.dumps(payload).encode()))
            if ads:
                self.assertEqual(req.headers["Amazon-Advertising-API-Scope"], "123")
                if req.url.path.startswith("/v2/profiles"):
                    return httpx.Response(
                        200,
                        json=dict(
                            profileId=123,
                            countryCode="FR" if wrong_market else "DE",
                            currencyCode="EUR",
                            accountInfo={"id": "seller1"},
                        ),
                    )
                return httpx.Response(
                    200,
                    json=dict(
                        reportId="R1",
                        status="COMPLETED",
                        generatedAt="2026-12-15T12:00:00Z",
                        startDate=str(day),
                        endDate=str(day),
                        url=url,
                        configuration=dict(
                            timeUnit="DAILY",
                            reportTypeId="spAdvertisedProduct",
                            format="GZIP_JSON",
                            adProduct="SPONSORED_PRODUCTS",
                        ),
                    ),
                )
            self.assertEqual(req.headers["x-amz-access-token"], "fixture")
            if "/documents/" in req.url.path:
                return httpx.Response(
                    200, json=dict(reportDocumentId="D1", url=url, compressionAlgorithm="GZIP")
                )
            return httpx.Response(
                200,
                json=dict(
                    reportId="R1",
                    processingStatus="DONE",
                    reportDocumentId="D1",
                    reportType="GET_SALES_AND_TRAFFIC_REPORT",
                    marketplaceIds=["A1PA6795UKMFR9"],
                    processingEndTime="2026-12-04T12:00:00Z",
                ),
            )

        return list(
            sync.read(
                cfg, dict(window_start=day, window_end=day, report_id="R1"), httpx.MockTransport(handler)
            ).values()
        )

    def test_sales_requires_day_and_sku_grain(self):
        payload = dict(
            reportSpecification=dict(
                reportType="GET_SALES_AND_TRAFFIC_REPORT",
                marketplaceIds=["A1PA6795UKMFR9"],
                reportOptions=dict(dateGranularity="DAY", asinGranularity="SKU"),
            ),
            salesAndTrafficByDate=[{"date": "2026-12-01"}],
            salesAndTrafficByAsin=[
                dict(
                    sku="SKU1",
                    salesByAsin=dict(
                        unitsOrdered=4, orderedProductSales=dict(currencyCode="EUR", amount="19.99")
                    ),
                    trafficByAsin={"sessions": 10},
                )
            ],
        )
        self.assertEqual(self.read("sp_api", payload)[0].units, 4)
        payload["reportSpecification"]["reportOptions"]["asinGranularity"] = "CHILD"
        with self.assertRaises(ValueError):
            self.read("sp_api", payload)

    def test_ads_preserves_product_grain_and_profile(self):
        r = dict(
            date="2026-12-01",
            campaignId=1,
            adGroupId=2,
            adId=3,
            advertisedSku="SKU1",
            clicks=10,
            cost=2.50,
            attributedSalesSameSku7d=20,
        )
        facts = self.read("amazon_ads", [r, r])
        self.assertEqual(len(facts), 1)
        self.assertEqual(facts[0].ad_id, "3")
        self.assertTrue(facts[0].mature)
        with self.assertRaises(ValueError):
            self.read("amazon_ads", [r], wrong_market=True)
