"""Deterministic workflow dependencies, durable step recovery and task access."""
import asyncio
from copy import deepcopy
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from src.api_view.api import tasks as task_api
from src.api_view.auth import require_user
from src.agent.tools.operations_tasks import _run as run_chat_task
from src.ecommerce.repository import apply_listing_decision
from src.ecommerce.task_repository import TaskRepository
from src.ecommerce.tasks import Execution, OperationsRequest, TaskRunner, cancel_in_process, wait_for_task

ASIN = "DEMO123456"


class InMemoryExecution:
    def __init__(self, request: OperationsRequest):
        self.task = {
            "_id": "task", "run_id": "run-1", "user_id": "owner",
            "request": request.model_dump(mode="json"),
            "steps": {name: {"status": "pending", "attempts": 0} for name in request.steps()},
        }
        self.history = []

    async def start_step(self, task, name):
        slot = self.task["steps"][name]
        self.history.append((task["run_id"], name))
        slot["status"] = "running"
        slot["attempts"] += 1
        return True

    async def finish_step(self, task, name, status, data, *, elapsed_ms):
        self.task["steps"][name].update(status=status, result=data, elapsed_ms=elapsed_ms)
        return True

    async def finish(self, task, status, **data):
        self.task.update(status=status, **data)
        return True

    async def sync_listing(self, *_args):
        pass

    async def release(self, task):
        self.history.append((task["run_id"], "lease_released"))


def market_result(kind):
    base = {"source": "provider", "provenance": {"reference": "authorized fixture"}}
    return {
        **base, **{
            "competitors": {"competitors": [{
                "asin": ASIN, "brand": "Example", "title": "Example watch", "selling_points": ["Readability"],
                "latest": {"price": 45, "captured_at": "2026-10-10"},
                "snapshots": [{"price": 45, "captured_at": "2026-10-10"}],
            }], "missing_asins": []},
            "keywords": {"keywords": [{"keyword": "Damenuhr", "kind": "core", "latest": {"search_volume": 100}}]},
            "reviews": {"reviews": [], "sample_size": 8, "sentiment_counts": {"positive": 6},
                        "topic_counts": {"readability": 4}, "missing_asins": []},
        }[kind],
    }


class OperationsTests(unittest.IsolatedAsyncioTestCase):
    async def test_chat_observes_task_claimed_by_a_different_worker(self):
        queued = {"_id": "task", "status": "queued", "steps": {"keywords": {"status": "pending", "attempts": 0}}}
        running = {**queued, "status": "running", "run_id": "worker-run",
                   "steps": {"keywords": {"status": "running", "attempts": 1}}}
        finished = {**running, "status": "failed", "steps": {
            "keywords": {"status": "failed", "attempts": 1, "elapsed_ms": 42,
                         "result": {"error": "STEP_TIMEOUT", "message": "步骤超时", "keywords": ["private record"]}},
        }}
        repo = AsyncMock()
        repo.claim.return_value = None
        repo.get.side_effect = [running, running, finished]
        events = []
        with patch("src.ecommerce.tasks.asyncio.sleep", new_callable=AsyncMock):
            output = await run_chat_task(SimpleNamespace(tasks=repo), "owner", queued,
                                         SimpleNamespace(stream_writer=events.append))
        self.assertEqual(output["task_id"], "task")
        self.assertEqual([event["status"] for event in events], ["queued", "running", "failed"])
        self.assertEqual({event["type"] for event in events}, {"operations_task_state"})
        self.assertEqual(events[-1]["run_id"], "worker-run")
        self.assertEqual(events[-1]["steps"]["keywords"], {
            "status": "failed", "attempts": 1, "elapsed_ms": 42, "error": "STEP_TIMEOUT", "message": "步骤超时",
        })

    async def test_wait_timeout_returns_latest_known_snapshot(self):
        runner = SimpleNamespace(tasks=AsyncMock())

        async def never_returns(*_args):
            await asyncio.Event().wait()

        runner.tasks.get.side_effect = never_returns
        current = {"_id": "task", "status": "running", "run_id": "worker-run", "steps": {}}
        found = await wait_for_task(runner, "owner", "task", timeout=0.01, initial=current)
        self.assertEqual(found, current)

    async def test_step_events_report_timeout_without_leaking_exception_details(self):
        request = OperationsRequest(marketplace="DE", operations=["keywords"])
        store = InMemoryExecution(request)
        runner = TaskRunner(store, AsyncMock(), AsyncMock())
        events = []

        async def never_returns():
            await asyncio.Event().wait()

        result = await runner._step(Execution(deepcopy(store.task), request, events.append),
                                    "keywords", never_returns, timeout=0.01)
        self.assertEqual(result["keywords"]["error"], "STEP_TIMEOUT")
        self.assertEqual([event["status"] for event in events], ["running", "failed"])
        self.assertEqual([event["attempt"] for event in events], [1, 1])
        self.assertEqual(events[-1]["error"], "STEP_TIMEOUT")
        self.assertGreaterEqual(events[-1]["elapsed_ms"], 0)

    async def test_parallel_branches_then_typed_listing_handoff(self):
        request = OperationsRequest(
            marketplace="DE", product_sku="WATCH-33", data_source="provider",
            operations=["competitors", "keywords", "reviews", "listing"],
        )
        store = InMemoryExecution(request)
        competitors_started = asyncio.Event()
        keywords_started = asyncio.Event()
        seen = []

        async def query(owner, kind, marketplace, **kwargs):
            self.assertEqual((owner, marketplace, kwargs["source"]), ("owner", "DE", "provider"))
            if kind == "competitors":
                competitors_started.set()
                await asyncio.wait_for(keywords_started.wait(), 1)
            if kind == "keywords":
                keywords_started.set()
                await asyncio.wait_for(competitors_started.wait(), 1)
            if kind == "reviews":
                self.assertIn("competitors", seen)
                self.assertEqual(kwargs["asins"], [ASIN])
            seen.append(kind)
            return market_result(kind)

        market = AsyncMock()
        market.query.side_effect = query
        products = AsyncMock()
        products.listing.return_value = {"status": "draft"}
        runner = TaskRunner(store, products, market, listing_model=object)
        events = []

        async def generate(*_args, notify, **_kwargs):
            notify("drafting", 1)
            notify("validating", 1)
            return {"draft_id": "draft"}

        with patch("src.ecommerce.tasks.create_draft", AsyncMock(side_effect=generate)) as generator:
            await runner.execute(deepcopy(store.task), events.append)
        stages = [event for event in events if event["type"] == "listing_progress"]
        self.assertEqual([(event["stage"], event["attempt"]) for event in stages],
                         [("drafting", 1), ("validating", 1)])
        self.assertTrue(all(event["task_id"] == "task" and event["run_id"] == "run-1" for event in stages))
        self.assertEqual(store.task["status"], "awaiting_review")
        self.assertEqual(store.task["report"]["review_scope"], [ASIN])
        self.assertEqual(generator.call_args.kwargs["market_source"], "provider")
        evidence = generator.call_args.kwargs["research_context"]
        self.assertEqual(evidence["reviews"]["sample_size"], 8)
        self.assertEqual(evidence["sources"]["keywords"]["reference"], "authorized fixture")

    async def test_recovered_run_reuses_completed_steps(self):
        request = OperationsRequest(
            marketplace="UK", product_sku="WATCH-33", operations=["competitors", "keywords", "reviews", "listing"],
        )
        store = InMemoryExecution(request)
        market = AsyncMock()
        products = AsyncMock()
        products.listing.return_value = {"status": "draft"}

        async def failing_query(_owner, kind, _marketplace, **_kwargs):
            return {"error": "MARKET_DOWN"} if kind == "keywords" else market_result(kind)

        market.query.side_effect = failing_query
        runner = TaskRunner(store, products, market, listing_model=object)
        with patch("src.ecommerce.tasks.create_draft", AsyncMock(return_value={"draft_id": "draft"})) as generator:
            await runner.execute(deepcopy(store.task))
            self.assertEqual(store.task["status"], "failed")
            self.assertEqual(store.task["steps"]["listing"]["status"], "blocked")
            generator.assert_not_called()
            store.task["run_id"] = "run-2"

            async def recovered_query(_owner, kind, _marketplace, **_kwargs):
                return market_result(kind)

            market.query.side_effect = recovered_query
            await runner.execute(deepcopy(store.task))
        self.assertEqual(store.task["status"], "awaiting_review")
        self.assertEqual(store.task["steps"]["competitors"]["attempts"], 1)
        self.assertEqual(store.task["steps"]["reviews"]["attempts"], 1)
        self.assertEqual(store.task["steps"]["keywords"]["attempts"], 2)
        generator.assert_awaited_once()

    async def test_retry_stale_listing_preserves_original_research(self):
        db = AsyncMock()
        repository = TaskRepository(db)
        task = {"_id": "id", "user_id": "owner", "status": "failed", "version": 6,
                "review": {"status": "stale"}, "steps": {
                    "listing": {"status": "completed"}, "keywords": {"status": "completed"},
                }}
        await repository.retry(task)
        query, update = db.ec_operations_tasks.find_one_and_update.call_args.args
        self.assertEqual(query["user_id"], "owner")
        self.assertEqual(query["version"], 6)
        self.assertEqual(update["$set"]["steps.listing.status"], "pending")
        self.assertNotIn("steps.keywords.status", update["$set"])

    async def test_cancellation_interrupts_an_in_process_market_step(self):
        store = InMemoryExecution(OperationsRequest(marketplace="DE", operations=["competitors"]))
        initiated = asyncio.Event()
        cancelled = asyncio.Event()
        market = AsyncMock()

        async def await_provider(*_args, **_kwargs):
            initiated.set()
            try:
                await asyncio.Event().wait()
            finally:
                cancelled.set()

        market.query.side_effect = await_provider
        runner = TaskRunner(store, AsyncMock(), market, listing_model=object)
        execution = asyncio.create_task(runner.execute(deepcopy(store.task)))
        await asyncio.wait_for(initiated.wait(), timeout=1)
        store.task["status"] = "cancelled"
        cancel_in_process(store.task)
        await asyncio.wait_for(execution, timeout=1)
        self.assertTrue(cancelled.is_set())
        self.assertEqual(store.task["status"], "cancelled")
        self.assertNotIn("report", store.task)

    async def test_changed_policy_blocks_native_and_chat_approval(self):
        repository = AsyncMock()
        draft = {
            "status": "draft", "sku": "WATCH-33", "marketplace": "DE", "product": {},
            "validation": {"passed": True}, "policy": {"id": "v1", "category": "women_watches"},
        }
        repository.product.return_value = {}
        with patch("src.ecommerce.policies.ListingPolicyStore") as store:
            store.return_value.active = AsyncMock(return_value=type("Policy", (), {"id": "v2"})())
            result = await apply_listing_decision(repository, "owner", draft, "draft", "approve", "")
        self.assertEqual(result["error"], "STALE_LISTING_POLICY")
        repository.decide_listing.assert_awaited_once_with("owner", "draft", "stale", "站点规则已更新")

    async def test_task_endpoint_queries_authenticated_owner(self):
        api = FastAPI()
        api.include_router(task_api.router)
        api.dependency_overrides[require_user] = lambda: "owner"
        tasks, products = AsyncMock(), AsyncMock()
        tasks.get.return_value = None
        with patch.object(task_api, "_repositories", return_value=(tasks, products)):
            async with AsyncClient(transport=ASGITransport(app=api), base_url="http://test") as client:
                response = await client.get("/api/ecommerce/tasks/hidden?user_id=someone-else")
        self.assertEqual(response.status_code, 404)
        tasks.get.assert_awaited_once_with("owner", "hidden")

    async def test_listing_submission_validates_sku_before_queueing_and_preserves_replay(self):
        api = FastAPI()
        api.include_router(task_api.router)
        api.dependency_overrides[require_user] = lambda: "owner"
        tasks, products = AsyncMock(), AsyncMock()
        tasks.get.return_value = None
        products.product.return_value = None
        tasks.create.return_value = {"_id": "task", "status": "queued", "history": [], "steps": {}}
        request = {"marketplace": "CN", "operations": ["listing"], "product_sku": "item-001"}
        headers = {"Idempotency-Key": "listing-001"}
        with patch.object(task_api, "_repositories", return_value=(tasks, products)):
            async with AsyncClient(transport=ASGITransport(app=api), base_url="http://test") as client:
                response = await client.post("/api/ecommerce/tasks", json=request, headers=headers)
                self.assertEqual(response.status_code, 422)
                self.assertIn("商品数据维护", response.json()["detail"])
                tasks.create.assert_not_called()
                products.product.assert_awaited_once_with("owner", "ITEM-001", "CN", sync_catalog=False)

                products.product.return_value = {"source": "catalog"}
                request["product_sku"] = "watch-33"
                response = await client.post("/api/ecommerce/tasks", json=request, headers=headers)
                self.assertEqual(response.status_code, 202)
                self.assertEqual(tasks.create.await_args.args[1]["product_sku"], "WATCH-33")

                products.product.reset_mock(return_value=True)
                tasks.get.return_value = tasks.create.return_value
                response = await client.post("/api/ecommerce/tasks", json=request, headers=headers)
                self.assertEqual(response.status_code, 202)
                products.product.assert_not_called()
