"""Durable and deterministic research workflow on the existing LangGraph runtime."""
import asyncio
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path
from time import perf_counter
from traceback import extract_tb
from typing import Annotated, Callable, Literal, TypedDict

from langgraph.graph import END, START, StateGraph
from langgraph.runtime import Runtime
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

from .catalog import MARKETS, SKU, MarketItemID, Marketplace, normalize_market_item_ids
from .listing import FULL_LISTING, Section, create_draft
from .market import MarketService, MarketSource, MarketStore
from .policies import ListingPolicyStore
from .repository import EcommerceRepository, get_repository
from .task_repository import ACTIVE_STATUSES, LEASE_SECONDS, TaskRepository
from ..agent.log_utils import agent_logger

Operation = Literal["competitors", "keywords", "reviews", "listing"]
Keyword = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]
_RUNNING_GRAPHS: dict[tuple[str, str], asyncio.Task] = {}


def operations_task_state(task: dict) -> dict:
    """Expose durable task and step state without sending the report or draft."""
    steps = {}
    for name, step in task.get("steps", {}).items():
        details = {"status": step["status"], "attempts": step.get("attempts", 0),
                   "elapsed_ms": step.get("elapsed_ms") if step["status"] in {"completed", "failed", "blocked"} else None}
        if step["status"] in {"failed", "blocked"}:
            result = step.get("result", {})
            details.update(error=result.get("error"), message=result.get("message"))
        steps[name] = details
    return {"type": "operations_task_state", "task_id": task["_id"], "run_id": task.get("run_id"),
            "status": task["status"], "steps": steps, "draft_id": task.get("draft_id"), "error": task.get("error")}


def cancel_in_process(task: dict) -> None:
    """Interrupt an active worker in this process after MongoDB records cancellation."""
    graph = _RUNNING_GRAPHS.get((task["_id"], task.get("run_id")))
    if graph and not graph.done():
        graph.get_loop().call_soon_threadsafe(graph.cancel)


def _error_location(exc: BaseException) -> str:
    frames = extract_tb(exc.__traceback__)
    if not frames:
        return type(exc).__name__
    frame = frames[-1]
    return f"{type(exc).__name__} at {Path(frame.filename).name}:{frame.lineno} in {frame.name}"


class OperationsRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    marketplace: Marketplace
    operations: list[Operation] = Field(min_length=1, max_length=4)
    asins: list[MarketItemID] = Field(default_factory=list, max_length=10)
    seed_keywords: list[Keyword] = Field(default_factory=list, max_length=12)
    product_sku: SKU | None = None
    listing_sections: list[Section] = Field(default_factory=lambda: list(FULL_LISTING), min_length=1, max_length=3)
    required_keywords: list[Keyword] = Field(default_factory=list, max_length=6)
    instructions: str = Field(default="", max_length=2000)
    data_source: MarketSource = "auto"
    competitor_limit: int = Field(default=3, ge=1, le=10)

    @model_validator(mode="after")
    def validate_request(self):
        self.asins = normalize_market_item_ids(self.marketplace, self.asins)
        if "listing" in self.operations and not self.product_sku:
            raise ValueError("生成 Listing 时必须提供产品 SKU")
        return self

    def steps(self) -> list[Operation]:
        selected = set(self.operations)
        if "reviews" in selected and not self.asins:
            selected.add("competitors")
        return [name for name in ("competitors", "keywords", "reviews", "listing") if name in selected]


class CompetitorEvidence(BaseModel):
    asin: MarketItemID
    title: str
    brand: str
    selling_points: list[str]
    latest: dict


class KeywordEvidence(BaseModel):
    keyword: str
    kind: Literal["core", "long_tail"]
    latest: dict


class ReviewEvidence(BaseModel):
    sample_size: int = 0
    sentiment_counts: dict[str, int] = Field(default_factory=dict)
    topic_counts: dict[str, int] = Field(default_factory=dict)


class ResearchEvidence(BaseModel):
    marketplace: Marketplace
    currency: str
    competitors: list[CompetitorEvidence]
    keywords: list[KeywordEvidence]
    reviews: ReviewEvidence | None
    sources: dict[str, dict]
    missing_asins: list[MarketItemID]
    suitability_note: str = "竞品和消费者评论可用于调研与选词，产品功能和规格应引用产品目录及对应资料。"

    @classmethod
    def from_results(cls, request: OperationsRequest, state: dict):
        competitors = state.get("competitors", {})
        keywords = state.get("keywords", {})
        reviews = state.get("reviews", {})
        sources = {
            step: {"source": result["source"], **result.get("provenance", {})}
            for step in ("competitors", "keywords", "reviews")
            if (result := state.get(step)) and "source" in result
        }
        return cls(
            marketplace=request.marketplace, currency=MARKETS[request.marketplace]["currency"],
            competitors=competitors.get("competitors", []), keywords=keywords.get("keywords", []),
            reviews=ReviewEvidence.model_validate(reviews) if reviews and not reviews.get("error") else None,
            sources=sources,
            missing_asins=list(dict.fromkeys(competitors.get("missing_asins", []) + reviews.get("missing_asins", []))),
        )


class GraphState(TypedDict, total=False):
    competitors: dict
    keywords: dict
    reviews: dict
    listing: dict


@dataclass
class Execution:
    task: dict
    request: OperationsRequest
    notify: Callable[[dict], None] | None


class TaskLeaseLost(RuntimeError):
    """The task stopped owning the current listing generation."""


class LeasedListingRepository:
    def __init__(self, products: EcommerceRepository, tasks: TaskRepository, task: dict):
        self.products = products
        self.tasks = tasks
        self.task = task

    def __getattr__(self, name):
        return getattr(self.products, name)

    async def put_draft(self, user_id: str, payload: dict) -> str:
        if not await self.tasks.active(self.task):
            raise TaskLeaseLost()
        return await self.products.put_draft(user_id, payload)


class TaskRunner:
    def __init__(self, tasks: TaskRepository, products: EcommerceRepository, market: MarketService,
                 listing_model: Callable | None = None):
        self.tasks = tasks
        self.products = products
        self.market = market
        self.listing_model = listing_model or _listing_model
        graph = StateGraph(GraphState, context_schema=Execution)
        graph.add_node("competitors", self.competitors)
        graph.add_node("keywords", self.keywords)
        graph.add_node("reviews", self.reviews)
        graph.add_node("listing", self.listing)
        graph.add_edge(START, "competitors")
        graph.add_edge(START, "keywords")
        graph.add_edge("competitors", "reviews")
        graph.add_edge(["keywords", "reviews"], "listing")
        graph.add_edge("listing", END)
        self.graph = graph.compile()

    async def _step(self, ctx: Execution, step: Operation, action, *, timeout: float = 30) -> dict:
        if step not in ctx.task["steps"]:
            return {}
        persisted = ctx.task["steps"][step]
        if persisted["status"] == "completed":
            return {step: persisted["result"]}
        attempt = persisted.get("attempts", 0) + 1
        if not await self.tasks.start_step(ctx.task, step):
            return {}
        self._notify(ctx, step, "running", attempt=attempt)
        started = perf_counter()
        try:
            async with asyncio.timeout(timeout):
                status, result = await action()
        except TaskLeaseLost:
            return {}
        except Exception as exc:
            agent_logger.warning(f"Operations task step {step} failed: {_error_location(exc)}")
            status = "failed"
            result = {"error": "STEP_TIMEOUT" if isinstance(exc, TimeoutError) else "STEP_FAILED",
                      "message": "步骤超时" if isinstance(exc, TimeoutError) else "步骤执行失败"}
        elapsed_ms = round((perf_counter() - started) * 1000)
        if await self.tasks.finish_step(ctx.task, step, status, result, elapsed_ms=elapsed_ms):
            self._notify(ctx, step, status, attempt=attempt, elapsed_ms=elapsed_ms,
                         error=result.get("error"), message=result.get("message"))
            return {step: result}
        return {}

    @staticmethod
    def _notify(ctx: Execution, step: str, status: str, **details) -> None:
        if ctx.notify:
            ctx.notify({"type": "operations_task_progress", "task_id": ctx.task["_id"],
                        "run_id": ctx.task["run_id"], "step": step, "status": status,
                        **{key: value for key, value in details.items() if value is not None}})

    async def _market(self, ctx: Execution, step: str, **params) -> tuple[str, dict]:
        request = ctx.request
        result = await self.market.query(
            ctx.task["user_id"], step, request.marketplace, source=request.data_source, **params,
        )
        if result.get("error"):
            return "failed", result
        # Normalize and validate the typed outputs before any downstream step consumes them.
        if step == "competitors":
            for row in result["competitors"]:
                CompetitorEvidence.model_validate(row)
        elif step == "keywords":
            for row in result["keywords"]:
                KeywordEvidence.model_validate(row)
        else:
            ReviewEvidence.model_validate(result)
        return "completed", result

    async def competitors(self, state: GraphState, runtime: Runtime[Execution]) -> dict:
        ctx = runtime.context
        request = ctx.request
        return await self._step(ctx, "competitors", lambda: self._market(
            ctx, "competitors", asins=request.asins or None,
            limit=max(len(request.asins), request.competitor_limit),
        ))

    async def keywords(self, state: GraphState, runtime: Runtime[Execution]) -> dict:
        ctx = runtime.context
        return await self._step(ctx, "keywords", lambda: self._market(
            ctx, "keywords", seed_keywords=ctx.request.seed_keywords, limit=10,
        ))

    async def reviews(self, state: GraphState, runtime: Runtime[Execution]) -> dict:
        ctx = runtime.context

        async def action():
            selected = state.get("competitors", {})
            if selected.get("error") and not ctx.request.asins:
                return "blocked", {"error": "COMPETITORS_REQUIRED", "message": "等待竞品查询成功后确定商品编号"}
            # Explicit identifiers remain authoritative. Otherwise reviews are restricted to the
            # exact selection returned by the upstream competitor query.
            asins = ctx.request.asins or [row["asin"] for row in selected.get("competitors", [])]
            if not asins:
                return "completed", {"reviews": [], "sample_size": 0, "retained_asins": [],
                                     "message": "没有匹配的竞品编号"}
            status, result = await self._market(ctx, "reviews", asins=asins, limit=30)
            return status, {**result, "retained_asins": asins}

        return await self._step(ctx, "reviews", action)

    async def listing(self, state: GraphState, runtime: Runtime[Execution]) -> dict:
        ctx = runtime.context
        request = ctx.request

        def notify_draft(stage: str, attempt: int) -> None:
            ctx.notify({"type": "listing_progress", "task_id": ctx.task["_id"], "run_id": ctx.task["run_id"],
                        "stage": stage, "attempt": attempt})

        async def action():
            if any(result.get("error") for name, result in state.items() if name != "listing"):
                return "blocked", {"error": "RESEARCH_REQUIRED", "message": "等待已选择的调研步骤成功"}
            evidence = ResearchEvidence.from_results(request, state)
            result = await create_draft(
                LeasedListingRepository(self.products, self.tasks, ctx.task),
                self.listing_model(), ctx.task["user_id"], request.marketplace,
                request.product_sku, list(dict.fromkeys(request.listing_sections)),
                list(dict.fromkeys(request.required_keywords)), request.instructions,
                notify=notify_draft if ctx.notify else None,
                previous_draft_id=ctx.task.get("previous_draft_id"), market_service=self.market,
                policy_store=ListingPolicyStore(self.products.db),
                market_source=request.data_source,
                research_context=evidence.model_dump(mode="json"),
            )
            return ("failed" if result.get("error") else "completed"), result

        return await self._step(ctx, "listing", action, timeout=360)

    async def _heartbeat(self, task: dict, graph_run: asyncio.Task) -> None:
        while not graph_run.done():
            await asyncio.sleep(LEASE_SECONDS / 3)
            try:
                valid = await self.tasks.renew(task)
            except Exception as exc:
                agent_logger.warning(f"Operations task lease renewal failed: {type(exc).__name__}")
                valid = False
            if not valid:
                graph_run.cancel()
                return

    async def execute(self, task: dict, notify: Callable[[dict], None] | None = None) -> None:
        request = OperationsRequest.model_validate(task["request"])
        ctx = Execution(task, request, notify)
        graph_run = asyncio.create_task(self.graph.ainvoke({}, context=ctx))
        run_key = (task["_id"], task["run_id"])
        _RUNNING_GRAPHS[run_key] = graph_run
        heartbeat = asyncio.create_task(self._heartbeat(task, graph_run))
        try:
            state = await graph_run
            report = self.report(ctx, state)
            result = state.get("listing", {})
            draft_id = result.get("draft_id")
            failed = any(output.get("error") for output in state.values())
            status = "failed" if failed else "awaiting_review" if draft_id else "completed"
            saved = await self.tasks.finish(task, status, report=report, draft_id=draft_id)
            if saved and draft_id:
                listing = await self.products.listing(task["user_id"], draft_id)
                if listing:
                    await self.tasks.sync_listing(task["user_id"], draft_id, listing)
        except asyncio.CancelledError:
            try:
                async with asyncio.timeout(2):
                    await self.tasks.release(task)
            except Exception as exc:
                agent_logger.warning(f"Operations task lease release deferred: {_error_location(exc)}")
            if asyncio.current_task().cancelling():
                raise
        except Exception as exc:
            agent_logger.warning(f"Operations task run failed: {_error_location(exc)}")
            await self.tasks.finish(task, "failed", error="TASK_EXECUTION_FAILED")
        finally:
            _RUNNING_GRAPHS.pop(run_key, None)
            heartbeat.cancel()
            with suppress(asyncio.CancelledError):
                await heartbeat

    @staticmethod
    def report(ctx: Execution, state: GraphState) -> dict:
        evidence = ResearchEvidence.from_results(ctx.request, state).model_dump(mode="json")
        return {
            "schema_version": 1, "task_id": ctx.task["_id"], "run_id": ctx.task["run_id"],
            "research": evidence,
            "historical_snapshots": [
                {"asin": row["asin"], "snapshots": row.get("snapshots", [])}
                for row in state.get("competitors", {}).get("competitors", [])
            ],
            "keyword_history": [
                {"keyword": row["keyword"], "metrics": row.get("metrics", [])}
                for row in state.get("keywords", {}).get("keywords", [])
            ],
            "review_scope": state.get("reviews", {}).get("retained_asins", []),
            "listing": {key: value for key, value in state.get("listing", {}).items()
                        if key in ("draft_id", "content", "sections", "validation", "evidence", "policy")},
            "errors": {step: result for step, result in state.items() if result.get("error")},
        }


def _listing_model():
    from ..agent.config import get_llm

    return get_llm(thinking=False, timeout=25, max_retries=1)


def get_task_runner() -> TaskRunner:
    products = get_repository()
    repository = TaskRepository(products.db)
    return TaskRunner(repository, products, MarketService(MarketStore(products.db)))


async def run_task_queue(stop: asyncio.Event) -> None:
    """Resume queued work or an expired lease after a server restart."""
    runner = get_task_runner()
    indexed = False
    while not stop.is_set():
        try:
            if not indexed:
                await runner.tasks.ensure_indexes()
                indexed = True
            job = await runner.tasks.claim()
            if job is not None:
                await runner.execute(job)
                continue
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            agent_logger.warning(f"Operations queue unavailable: {type(exc).__name__}")
        with suppress(TimeoutError):
            await asyncio.wait_for(stop.wait(), timeout=2)


async def wait_for_task(runner: TaskRunner, user_id: str, task_id: str, timeout: float = 35, *,
                        initial: dict | None = None, on_snapshot: Callable[[dict], None] | None = None) -> dict:
    """Briefly wait for a claimed task, with the durable ID available for later polling."""
    latest = initial if initial is not None else {"_id": task_id, "status": "queued"}
    try:
        async with asyncio.timeout(timeout):
            while True:
                task = await runner.tasks.get(user_id, task_id)
                if not task:
                    return {"_id": task_id, "status": "missing"}
                latest = task
                if on_snapshot:
                    on_snapshot(task)
                if task["status"] not in ACTIVE_STATUSES:
                    return task
                await asyncio.sleep(0.4)
    except TimeoutError:
        return latest
