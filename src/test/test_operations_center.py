"""V2 working examples. Set OPS_TEST_MYSQL=1 for isolated transactional integration tests."""

import tempfile
from pathlib import Path
from unittest.mock import patch

import httpx
from decimal import Decimal as D
from io import BytesIO
import json
import os
import unittest
from uuid import uuid4

from fastapi import FastAPI
from fastapi.testclient import TestClient
from openpyxl import load_workbook

from src.agent import env_utils
from src.api_view.api.operations import router
from src.api_view.auth import require_user
from src.ecommerce.operations import workbook, service, metrics, workflow, sync


class WorkbookTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.data, errors = workbook.parse(workbook.TEMPLATE.read_bytes())
        assert not errors, errors
        cls.rows = metrics.build(cls.data)

    def test_acceptance_sheet(self):
        d = self.data
        daily = metrics.grouped(self.rows, "sample")
        base, period = daily["BASE"], daily["SIM90"]
        t = metrics.summarize(period)
        self.assertEqual(
            (t["units"], t["sales"], t["spend"], t["ad_sales"], t["profit"]),
            (3365, D("97457.35"), D("4998.21"), D("44048.98"), D("25855.20")),
        )
        a = metrics.summarize(base)
        actual = [
            a["units"],
            sum(r["quantity"] for r in d[5]),
            round(a["acos"] * 10000),
            sum(metrics.ratio(r["spend_eur"], r["ad_sales_eur"]) is None for r in d[11]),
            next(r["profit"] * 100 for r in base if r["sku"] == "W-SIL-PK"),
            len(d[33]),
            len(set(r["date"] for r in period)),
            t["pending"],
            t["units"] - sum(r["shipped_qty"] for r in d[30]),
            (t["spend"] - sum(metrics.money(r["spend"]) for r in d[29])) * 100,
            sum(r["cover"] is None for r in period),
            sum(
                bool(workflow.bid_payload(r["resource"], D(str(r["desired_bid"])))[1])
                for r in d[35]
                if r["desired_bid"]
            ),
            sum(r["executable"] for r in d[35]),
            len(d[37]),
            sum(r["profit"] is not None for r in period),
            sum(r["fulfillment"] == "FBA" for r in d[2]),
        ]
        self.assertEqual(actual, [r["expected"] for r in d[36]])
        self.assertEqual(sum(len(d[i]) for i in range(1, 26)), 125)
        self.assertEqual(len(service.replay(d)), 1)
        self.assertEqual(service.replay(d)[0]["spend"], 16.56)
        self.assertEqual(service.replay(d)[0]["revision"], 2)

    def test_diagnostics(self):
        rows = [r for r in self.rows if r["sample"] == "SIM90"]
        skus = {"W-RECT-GD", "W-SET-GD"}
        report = metrics.report(rows, "2026-12-02", "2026-12-15", skus, {})
        self.assertEqual(
            report["products"][0]["comparison"]["units"],
            {"previous": 62, "current": 30, "change": D("-0.516129")},
        )
        self.assertEqual(report["products"][1]["stock"]["cover"], D("2.222222"))
        removed = [r for r in rows if r["date"] != "2026-12-08"]
        partial = metrics.report(removed, "2026-12-02", "2026-12-15", skus, {})
        self.assertEqual(partial["coverage"], "PARTIAL")
        self.assertFalse(partial["products"][0]["comparison"])
        self.assertNotIn("SALE-01", [a["code"] for a in partial["alerts"]])
        self.assertIsNone(metrics.ratio(1, 0))
        self.assertIsNone(metrics.ratio(None, 4))

    def test_invalid_cells(self):
        wb = load_workbook(workbook.TEMPLATE)
        wb[workbook.SHEETS[4]]["H2"] = "=1+1"
        wb[workbook.SHEETS[28]]["K2"] = "BASE"
        wb[workbook.SHEETS[35]]["O2"] = True
        buf = BytesIO()
        wb.save(buf)
        _, errors = workbook.parse(buf.getvalue())
        self.assertEqual(
            {(e["row"], e["column"]) for e in errors},
            {(2, "units_ordered"), (2, "sample_set"), (2, "executable")},
        )

    def test_agent_permissions(self):
        from src.agent.tools.operations import OPERATIONS_TOOLS
        from src.agent.subagents.loader import load_subagent_configs, resolve_subagent_tools

        configs = load_subagent_configs(workbook.TEMPLATE.parents[2] / "src/agent/subagents/ecommerce")
        selected = [c for c in configs if c["name"] in workflow.ROLES]
        self.assertEqual(len(selected), 4)
        for agent in resolve_subagent_tools(selected, OPERATIONS_TOOLS):
            self.assertEqual([t.name for t in agent["tools"]], ["query_" + agent["name"]])
            self.assertIn("unavailable", json.loads(agent["tools"][0].invoke({})))


@unittest.skipUnless(os.getenv("OPS_TEST_MYSQL") == "1", "Requires configured MySQL")
class WorkspaceTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(
            patch.dict(os.environ, OPS_ACCESS_FILE="", OPS_STOP_WRITES="0", OPS_REPORTS_FILE="")
        )
        self.owner = "test-" + uuid4().hex
        self.actor = self.owner
        self.scope = service.access(self.owner)
        app = FastAPI()
        app.include_router(router)
        app.dependency_overrides[require_user] = lambda: self.actor
        self.client = TestClient(app, base_url="http://testserver/api/v1/")
        self.addCleanup(self.cleanup)
        p = self.post("imports/preflight", {})
        self.body = dict(
            digest=p["digest"], preflight_version=p["preflight_version"], idempotency_key=p["import_id"]
        )
        self.url = "imports/" + p["import_id"] + "/commit"
        self.post(self.url, self.body)

    def cleanup(self):
        self.client.close()
        with service.db().transaction() as c:
            for table in (
                "ops_event",
                "ops_alert",
                "ops_task",
                "ops_mock_resource",
                "ops_action",
                "ops_daily",
                "ops_product",
                "ops_batch",
                "ops_workspace",
            ):
                c.execute(f"DELETE FROM {table} WHERE tenant=%s", (self.scope.tenant,))

    def post(self, path, body):
        r = self.client.post(path, json=body)
        self.assertTrue(r.is_success, (path, r.text[:300]))
        return r.json()

    def get(self, path):
        r = self.client.get(path)
        self.assertTrue(r.is_success, (path, r.text[:300]))
        return r.json()

    def drain(self):
        while workflow.tick(self.scope.tenant):
            pass

    def test_gateway(self):
        with tempfile.TemporaryDirectory() as tmp:
            members = Path(tmp) / "members.json"
            providers = Path(tmp) / "reports.json"
            members.write_text(
                json.dumps(
                    {self.owner: {"tenant": self.actor, "roles": ["read", "sync"], "stores": ["S-DE"]}}
                )
            )
            cfg = dict(
                actor=self.owner,
                store="S-DE",
                dataset="ads",
                seller="DE1",
                profile="P1",
                marketplace="DE",
                currency="EUR",
                url="https://example.invalid/reports",
                token="test",
                retention_days=20,
            )
            providers.write_text(json.dumps([cfg]))
            with patch.dict(os.environ, OPS_ACCESS_FILE=str(members), OPS_REPORTS_FILE=str(providers)):
                a = service.access(self.owner)
                ids = self.get("integrations")
                self.assertEqual(len(ids), 1)
                ident = ids[0]["id"]

                def cleanup():
                    with service.db().transaction() as c:
                        for t in ("ops_sync_job", "ops_sync_cursor", "ops_read_fact"):
                            c.execute(f"DELETE FROM {t} WHERE integration=%s", (ident,))

                self.addCleanup(cleanup)

                def release():
                    with service.db().transaction() as c:
                        for t in ("ops_sync_job", "ops_sync_cursor"):
                            c.execute(
                                f"UPDATE {t} SET next_at=UTC_TIMESTAMP() WHERE integration=%s", (ident,)
                            )

                def pull(key, status=200, extra=None):
                    job = self.post("sync/jobs", {"integration": ident, "key": key})

                    def handler(req):
                        self.assertEqual(req.method, "GET")
                        data = dict(req.url.params)
                        fact = dict(
                            sku="A",
                            campaign_id="C",
                            target_id="T",
                            ad_group_id="G",
                            scope="SAME_SKU",
                            day=data["start"],
                            attribution_days=7,
                            clicks=24,
                            spend=16.56,
                            ad_sales=0,
                            mature=False,
                            revision=1,
                        )
                        data.update(complete=True, rows=[fact, dict(fact, **(extra or {}))])
                        return httpx.Response(status, json=data)

                    self.assertTrue(sync.tick(a.tenant, httpx.MockTransport(handler)))
                    return self.get("sync/jobs/" + job["id"])

                self.assertEqual(pull("one", 429)["state"], "RETRY")
                self.assertIsNone(self.get("integrations")[0]["last_day"])
                release()
                self.assertEqual(pull("one", extra={"buyer": "not allowed"})["state"], "FAILED")
                self.assertIsNone(self.get("integrations")[0]["last_day"])
                release()
                self.assertEqual(
                    pull("two", extra={"revision": 2, "mature": True, "ad_sales": 19.99})["state"], "DONE"
                )
                self.assertEqual(self.get("integrations")[0]["last_day"], str(sync.today()))
                release()
                self.assertEqual(pull("three")["rows_changed"], 0)
                rows = self.get("integrations/" + ident + "/facts")
                self.assertEqual(len(rows), 1)
                self.assertEqual(rows[0]["revision"], 2)
                self.assertEqual(self.client.post("imports/preflight").status_code, 403)
                self.assertEqual(self.client.get("products?store=T-DE").status_code, 404)
                members.write_text("{}")
                self.assertEqual(self.client.get("integrations/" + ident + "/facts").status_code, 403)

    def test_import_scope(self):
        self.post(self.url, self.body)
        self.assertEqual(self.get("stores")["version"], 1)
        self.assertEqual(self.get("dashboard/overview?sample=BASE")["totals"]["units"], 39)
        self.assertEqual(self.get("dashboard/overview")["totals"]["units"], 3365)
        self.assertEqual(len(self.get("products")), 7)
        self.assertEqual(self.get("products/W-NUR-WH?store=S-DE-B")["product_ref"], "P-101")
        self.assertEqual(self.get("analytics/replay")[0]["revision"], 2)
        self.assertEqual(self.get("approvals"), [])
        self.actor = uuid4().hex
        self.assertEqual(self.get("products"), [])
        self.assertEqual(self.client.post(self.url, json=self.body).status_code, 404)

    def test_inspect(self):
        task = self.post("agent/tasks", {})
        self.assertEqual(task, self.post("agent/tasks", {}))
        self.drain()
        path = "agent/tasks/" + task["id"]
        result = self.get(path)
        self.assertEqual(result["state"], "DONE")
        self.assertEqual(len(result["result"]["reports"]), 4)
        cursor = result["events"][-2]["seq"]
        self.assertEqual(
            self.client.get(path + "/events", headers={"Last-Event-ID": str(cursor)}).text.count("data: "),
            1,
        )
        alerts = self.get("alerts")
        self.assertEqual(len(alerts), len({a["id"] for a in alerts}))
        self.assertTrue(
            self.post("alerts/" + alerts[0]["id"] + "/acknowledge?store=S-DE", {})["acknowledged"]
        )

    def test_linked_approval_recovers_from_checkpoint(self):
        from src.ecommerce.operations import approval_graph

        task = self.post("agent/tasks", {})
        self.drain()
        proposal = self.post(
            "actions/bid",
            dict(
                store="S-DE",
                sku="W-SIL-PK",
                target="TG-TEST",
                desired=".68",
                key="linked",
                task_id=task["id"],
            ),
        )
        self.addCleanup(approval_graph.close)
        self.addCleanup(lambda: approval_graph.graph().checkpointer.delete_thread("ops:"+proposal["id"]))
        self.assertTrue(approval_graph.dispatch(self.scope.tenant))
        self.assertTrue(
            approval_graph.graph().get_state({"configurable": {"thread_id": "ops:" + proposal["id"]}}).next
        )
        self.post(
            "actions/" + proposal["id"] + "/decision",
            dict(
                store="S-DE", decision="APPROVE", proposal_version=1, payload_hash=proposal["payload_hash"]
            ),
        )
        self.assertFalse(workflow.tick(self.scope.tenant))
        approval_graph.close()
        self.assertTrue(approval_graph.dispatch(self.scope.tenant))
        self.drain()
        self.assertEqual(self.get("actions/" + proposal["id"])["state"], "SUCCEEDED")

    def test_inspection_rule_revision(self):
        task = self.post("agent/tasks", {})
        params = dict(
            store="S-DE",
            sku="W-NUR-WH",
            batch=self.get("stores")["batch"],
            valid_from="2026-12-15",
            valid_until="2026-12-15",
            expected_revision=0,
            max_acos=0.01,
            min_profit_margin=1,
            min_stock_days=300,
            min_clicks=1,
        )
        self.assertEqual(self.post("rules", params)["revision"], 1)
        self.assertEqual(self.client.post("rules", json=params).status_code, 409)
        self.assertEqual(self.get("rules/history?sku=W-NUR-WH")[0]["revision"], 1)
        new_task = self.post("agent/tasks", {})
        self.assertNotEqual(task, new_task)
        self.drain()
        self.assertEqual(self.get("agent/tasks/" + task["id"])["state"], "STALE")
        self.assertEqual(self.get("agent/tasks/" + new_task["id"])["state"], "DONE")
        self.assertIn("RULE_REVISED", [r["stage"] for r in self.get("audit/events")])
        self.assertEqual(self.get("audit/events?store=T-DE"), [])
        rule_rows = self.get("dashboard/overview?sku=W-NUR-WH")["alerts"]
        self.assertIn("PROFIT-01", [r["code"] for r in rule_rows])

    def test_ad_performance_listing_and_supply(self):
        self.assertTrue(self.get("products/W-NUR-WH/listing-history")[0]["title"])
        self.assertEqual(self.get("products/W-NUR-WH/listing-history?store=S-DE-B"), [])
        rows = self.get("ads/performance")
        self.assertEqual(sum(D(str(r["spend"])) for r in rows), D("4998.21"))
        self.assertEqual({r["maturity_status"] for r in rows}, {"MATURE", "PENDING"})
        p = dict(
            store="S-DE",
            sku="W-SET-GD",
            review_days=10,
            procurement_days=2,
            transit_days=3,
            receiving_days=1,
            safety_stock=4,
            minimum_order=12,
            case_size=12,
        )
        plan = self.post("inventory/plan", p)
        self.assertEqual(plan["target"], 148)
        self.assertEqual(plan["conservative"], 132)
        self.assertLessEqual(plan["optimistic"], plan["conservative"])
        self.assertEqual(self.post("inventory/plan", dict(p, budget_eur="0.01"))["conservative"], 0)
        self.assertEqual(
            self.post("inventory/plan", dict(p, end="2026-09-18"))["status"], "INSUFFICIENT_HISTORY"
        )
        from src.api_view.api.operations import SOURCES

        for path in SOURCES:
            with self.subTest(path=path):
                self.assertTrue(self.get(path))
        limited = service.Access(self.owner, self.scope.tenant, self.scope.stores, frozenset({"read"}))
        with patch.object(service, "access", return_value=limited):
            self.assertIsNone(self.get("dashboard/overview")["totals"]["profit"])
            self.assertEqual(self.client.get("finance/transactions").status_code, 404)
            self.assertEqual(self.client.get("finance/profit").status_code, 404)

    def test_mcp_transport(self):
        from src.mcp_server.operations_http import app
        from unittest.mock import AsyncMock

        request = dict(
            jsonrpc="2.0",
            id=1,
            method="tools/call",
            params=dict(name="get_channel_product", arguments={"store": "S-DE", "sku": "W-NUR-WH"}),
        )
        with TestClient(app, base_url="http://localhost") as client:
            headers = {"Accept": "application/json, text/event-stream"}
            self.assertEqual(client.post("/", json=request, headers=headers).status_code, 401)
            headers["Authorization"] = "Bearer fixture"
            with patch("src.mcp_server.operations_http.require_user", AsyncMock(return_value=self.owner)):
                result = client.post("/", json=request, headers=headers).json()
                self.assertEqual(result["result"]["structuredContent"]["product_ref"], "P-001")
            with patch("src.mcp_server.operations_http.require_user", AsyncMock(return_value=uuid4().hex)):
                result = client.post("/", json=request, headers=headers).json()
                self.assertTrue(result["result"]["isError"])
                self.assertNotIn("P-001", json.dumps(result))

    @unittest.skipUnless(os.getenv("OPS_TEST_MINIO") == "1", "Requires local document bucket")
    def test_store_knowledge_license(self):
        import asyncio
        from src.api_view.api.store_knowledge import router as knowledge_router
        from src.ecommerce.rag.service import get_knowledge_service
        from minio.error import S3Error

        self.client.app.include_router(knowledge_router)
        svc = get_knowledge_service()
        endpoint = "stores/S-DE/knowledge/documents"
        response = self.client.post(
            endpoint,
            files={"file": ("sample.txt", b"Synthetic fixture for retention testing.")},
            data=dict(
                doc_type="operations_manual",
                valid_from="2090-01-01",
                expires_at="2091-01-01",
                source_ref="internal-test",
                permission_scope="STORE_RAG_EMBED_RERANK",
            ),
        )
        self.assertEqual(response.status_code, 202, response.text)
        ident = response.json()["id"]
        self.assertTrue(any(r["doc_id"] == ident for r in self.get(endpoint)))
        self.assertEqual(self.get("stores/T-DE/knowledge/documents"), [])
        self.assertEqual(
            self.client.delete("stores/T-DE/knowledge/documents/" + ident + "?version=1").status_code, 404
        )
        self.assertEqual(
            self.post("stores/S-DE/knowledge/search", dict(query="sample"))["status"], "no_indexed_evidence"
        )
        self.assertEqual(self.client.delete(endpoint + "/" + ident + "?version=1").status_code, 202)
        record = next(r for r in svc.metadata.licensed_cleanup() if r["doc_id"] == ident)
        original = svc.metadata.versions(record["tenant"], ident)[0]["object_key"]
        asyncio.run(svc.purge_licensed(record))
        with self.assertRaises(S3Error) as gone:
            svc.originals.get(original)
        self.assertEqual(gone.exception.code, "NoSuchKey")
        self.assertIsNotNone(self.get(endpoint)[0]["purged_at"])
        with svc.metadata.transaction() as c:
            for table in ("rag_document_license", "rag_versions"):
                c.execute("DELETE FROM " + table + " WHERE doc_id=%s", (ident,))
            c.execute("DELETE FROM rag_documents WHERE id=%s", (ident,))

    def approve(self, row):
        path = "actions/" + row["id"] + "/decision"
        data = dict(
            decision="APPROVE", store=row["store"], payload_hash=row["payload_hash"], proposal_version=1
        )
        self.assertEqual(self.client.post(path, json=dict(data, payload_hash="forged")).status_code, 409)
        self.assertEqual(
            self.client.post(
                path, json=dict(data, store="T-DE" if row["store"] == "S-DE" else "S-DE")
            ).status_code,
            404,
        )
        self.post(path, data)
        self.post(path, data)
        self.drain()
        updated = self.get("actions/" + row["id"])
        self.assertEqual([r["stage"] for r in updated["events"]].count("APPROVED"), 1)
        return updated

    def test_bid_cases(self):
        for name, price, scenario, status in [
            ("TG-TEST", "0.68", "normal", "SUCCEEDED"),
            ("TG-TEST-B", "0.65", "normal", "BLOCKED"),
            ("TG-TEST-C", "0.68", "stale", "STALE"),
            ("TG-TEST-D", "0.68", "timeout", "UNKNOWN"),
        ]:
            body = dict(
                store="S-DE", sku="W-SIL-PK", key=name, target=name, desired=price, scenario=scenario
            )
            row = self.post("actions/bid", body)
            if status == "BLOCKED":
                self.assertEqual(row["decision"], status)
            else:
                self.assertEqual(self.approve(row)["state"], status)
            if status == "SUCCEEDED":
                path = "actions/" + row["id"] + "/effects"
                self.assertEqual(self.get(path)["state"], "WAITING_FOR_MATURE_DATA")
                self.post(path + "/replay?store=S-DE", {})
                self.post(path + "/replay?store=S-DE", {})
                result = self.get(path)
                self.assertEqual(result["state"], "SIMULATED")
                self.assertLess(result["after"]["profit"], result["before"]["profit"])
            if status == "UNKNOWN":
                self.assertEqual(
                    self.client.post("actions/bid", json=dict(body, key="dup")).status_code, 409
                )
                self.assertEqual(
                    self.post("actions/" + row["id"] + "/verify?store=S-DE", {})["state"], "SUCCEEDED"
                )

    def test_publish_cases(self):
        amazon, tiktok, existing = [
            self.post("publication-intents", dict(store=s, sku=k, key=s + k))
            for s, k in [("S-DE", "W-FBM-001"), ("T-DE", "W-FBM-001"), ("S-DE", "W-NUR-WH")]
        ]
        self.assertEqual(self.approve(amazon)["state"], "VERIFYING")
        self.assertEqual(self.get("actions/" + tiktok["id"])["decision"], "PENDING")
        self.assertEqual(existing["decision"], "BLOCKED")
        self.assertEqual(
            self.post("actions/" + amazon["id"] + "/verify?store=S-DE", {})["state"], "SUCCEEDED"
        )

    def test_agent_queries_and_saved_inspection(self):
        from src.agent.runtime_context import bind_runtime, reset_runtime
        from src.agent.tools.operations import OPERATIONS_TOOLS, run_store_inspection, get_store_inspection

        token = bind_runtime(self.owner, None)
        try:
            for tool in OPERATIONS_TOOLS:
                report = json.loads(tool.invoke({"sku": "W-SIL-PK"}))
                self.assertEqual(report["sample"], "SIM90")
                self.assertEqual(len(report["products"]), 1)
            result = json.loads(run_store_inspection.invoke({}))
            self.drain()
            self.assertIn(result["task_id"], self.get("agent/tasks"))
            report = json.loads(get_store_inspection.invoke({"task_id": result["task_id"]}))
            self.assertEqual(report["state"], "DONE")
            self.assertTrue(report["alerts"])
        finally:
            reset_runtime(token)

    def test_emergency_stop_rejection_and_expiration(self):
        def propose(target):
            return self.post(
                "actions/bid", dict(store="S-DE", sku="W-SIL-PK", key=target, target=target, desired=".68")
            )

        row = propose("TG-TEST")
        data = dict(store="S-DE", proposal_version=1, payload_hash=row["payload_hash"], decision="REJECT")
        self.assertEqual(self.post("actions/" + row["id"] + "/decision", data)["decision"], "REJECTED")
        row = propose("TG-TEST-C")
        with service.db().transaction() as c:
            c.execute(
                "UPDATE ops_action SET expires_at=DATE_SUB(UTC_TIMESTAMP(),INTERVAL 1 HOUR) WHERE id=%s",
                (row["id"],),
            )
        self.assertEqual(
            self.client.post(
                "actions/" + row["id"] + "/decision",
                json=dict(data, decision="APPROVE", payload_hash=row["payload_hash"]),
            ).status_code,
            409,
        )
        with patch.dict(os.environ, OPS_STOP_WRITES="1"):
            result = self.approve(propose("TG-TEST-D"))
            self.assertEqual(result["state"], "STALE")
            self.assertEqual(result["reason"], "紧急停写")

    def test_parallel_decisions(self):
        from concurrent.futures import ThreadPoolExecutor

        a = self.scope
        row = workflow.propose(a, "S-DE", "W-SIL-PK", "concurrent", "TG-TEST", D(".68"))

        def decide(index):
            return workflow.decide(a, row["id"], "S-DE", "APPROVE", 1, row["payload_hash"], "ok")

        with ThreadPoolExecutor(max_workers=4) as pool:
            approvals = list(pool.map(decide, range(8)))
            runs = list(pool.map(workflow.tick, [a.tenant] * 8))
        self.assertTrue(all(r["decision"] == "APPROVED" for r in approvals))
        self.assertEqual(sum(runs), 1)
        current = self.get("actions/" + row["id"])
        for name in ["APPROVED", "SUBMITTED", "SUCCEEDED"]:
            self.assertEqual(sum(r["stage"] == name for r in current["events"]), 1)

    def test_automated_scan_and_rollback(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "subscriptions.json"
            path.write_text(json.dumps([dict(actor=self.actor, store="S-DE", sample="BASE")]))
            with patch.dict(os.environ, OPS_INSPECTIONS_FILE=str(path)):
                workflow.scheduled_inspections()
                self.drain()
                workflow.scheduled_inspections()
        self.assertEqual(len(self.get("agent/tasks?sample=BASE")), 1)
        wb = load_workbook(workbook.TEMPLATE)
        wb[workbook.SHEETS[4]]["H2"] = 13
        buf = BytesIO()
        wb.save(buf)
        p = service.preflight(self.scope, buf.getvalue())
        values = (self.scope, p["import_id"], p["digest"], p["preflight_version"], "rollback")
        with patch.object(service, "event", side_effect=RuntimeError("fail after insert")):
            with self.assertRaises(RuntimeError):
                service.commit(*values)
        self.assertEqual(self.get("dashboard/overview?sample=BASE")["totals"]["units"], 39)
        endpoint = "imports/" + p["import_id"] + "/commit"
        body = dict(
            digest=p["digest"], preflight_version=p["preflight_version"], idempotency_key="rollback"
        )
        for _ in range(2):
            self.assertEqual(
                self.client.post(endpoint, json=body, headers={"Prefer": "respond-async"}).status_code, 202
            )
        self.assertTrue(service.import_next(self.scope.tenant))
        self.assertFalse(service.import_next(self.scope.tenant))
        self.assertEqual(self.get("imports/" + p["import_id"])["job"]["state"], "DONE")
        self.assertEqual(self.get("dashboard/overview?sample=BASE")["totals"]["units"], 40)
        self.assertEqual(self.client.post(self.url, json=self.body).status_code, 409)

    def test_verify(self):
        for store, scenario, expected in (("S-DE", "mismatch", "PARTIAL"), ("T-DE", "refused", "FAILED")):
            row = self.post(
                "publication-intents", dict(store=store, sku="W-FBM-001", key=store, scenario=scenario)
            )
            self.approve(row)
            self.assertEqual(
                self.post("actions/" + row["id"] + "/verify?store=" + store, {})["state"], expected
            )
