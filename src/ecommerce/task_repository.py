"""MongoDB task state, leases and append-only execution history."""
from datetime import datetime, timedelta, timezone
from uuid import uuid4

from pymongo import ReturnDocument

from .repository import identity

LEASE_SECONDS = 60
ACTIVE_STATUSES = ("queued", "running")
RETRYABLE_STATUSES = ("failed", "cancelled", "revision_requested")


def now() -> datetime:
    return datetime.now(timezone.utc)


def event(kind: str, run_id: str | None = None, **details) -> dict:
    return {"type": kind, "run_id": run_id, "timestamp": now(), **details}


class TaskConflict(Exception):
    """The requested operation conflicts with the current task state."""


class TaskRepository:
    def __init__(self, db):
        self.collection = db.ec_operations_tasks
        self.reports = db.ec_operations_task_reports

    async def ensure_indexes(self) -> None:
        await self.collection.create_index([("status", 1), ("lease_until", 1), ("created_at", 1)])
        await self.collection.create_index([("user_id", 1), ("created_at", -1), ("_id", -1)])
        await self.collection.create_index([("user_id", 1), ("draft_id", 1), ("status", 1)])

    async def create(self, user_id: str, request: dict, steps: list[str],
                     idempotency_key: str | None = None, thread_id: str | None = None) -> dict:
        task_id = identity(user_id, idempotency_key) if idempotency_key else uuid4().hex
        timestamp = now()
        initial = {
            "_id": task_id, "user_id": user_id, "request": request, "thread_id": thread_id,
            "status": "queued", "created_at": timestamp, "updated_at": timestamp,
            "steps": {step: {"status": "pending", "attempts": 0} for step in steps},
            "history": [event("queued")], "version": 0,
        }
        task = await self.collection.find_one_and_update(
            {"_id": task_id, "user_id": user_id}, {"$setOnInsert": initial},
            upsert=True, return_document=ReturnDocument.AFTER,
        )
        if task["request"] != request or task.get("thread_id") != thread_id:
            raise TaskConflict("此幂等键已用于其他任务")
        return task

    async def get(self, user_id: str, task_id: str) -> dict | None:
        return await self.collection.find_one({"_id": task_id, "user_id": user_id})

    async def task_id_for_draft(self, user_id: str, draft_id: str) -> str | None:
        task = await self.collection.find_one({"user_id": user_id, "draft_id": draft_id}, {"_id": 1})
        return task["_id"] if task else None

    async def list(self, user_id: str, limit: int, offset: int) -> list[dict]:
        projection = {"request": 1, "status": 1, "thread_id": 1, "created_at": 1, "updated_at": 1, "draft_id": 1}
        return await self.collection.find({"user_id": user_id}, projection).sort(
            [("created_at", -1), ("_id", -1)]
        ).skip(offset).limit(limit).to_list(limit)

    async def claim(self, task_id: str | None = None, user_id: str | None = None) -> dict | None:
        timestamp = now()
        run_id = uuid4().hex
        query = {"$or": [{"status": "queued"}, {"status": "running", "lease_until": {"$lte": timestamp}}]}
        if task_id is not None:
            query["_id"] = task_id
            query["user_id"] = user_id
        return await self.collection.find_one_and_update(
            query,
            {"$set": {"status": "running", "run_id": run_id,
                      "lease_until": timestamp + timedelta(seconds=LEASE_SECONDS), "updated_at": timestamp},
             "$inc": {"version": 1}, "$push": {"history": event("run_started", run_id)}},
            sort=[("created_at", 1), ("_id", 1)], return_document=ReturnDocument.AFTER,
        )

    @staticmethod
    def _lease(task: dict) -> dict:
        return {"_id": task["_id"], "user_id": task["user_id"], "status": "running",
                "run_id": task["run_id"], "lease_until": {"$gt": now()}}

    async def active(self, task: dict) -> bool:
        return bool(await self.collection.find_one(self._lease(task), {"_id": 1}))

    async def renew(self, task: dict) -> bool:
        result = await self.collection.update_one(
            self._lease(task), {"$set": {"lease_until": now() + timedelta(seconds=LEASE_SECONDS)}},
        )
        return bool(result.matched_count)

    async def release(self, task: dict) -> None:
        await self.collection.update_one(self._lease(task), {"$set": {"lease_until": now()}})

    async def start_step(self, task: dict, step: str) -> bool:
        result = await self.collection.update_one(
            {**self._lease(task), f"steps.{step}.status": {"$ne": "completed"}},
            {"$set": {f"steps.{step}.status": "running", "updated_at": now()},
             "$inc": {"version": 1, f"steps.{step}.attempts": 1},
             "$push": {"history": event("step_started", task["run_id"], step=step)}},
        )
        return bool(result.matched_count)

    async def finish_step(self, task: dict, step: str, status: str, data: dict, *, elapsed_ms: int) -> bool:
        result = await self.collection.update_one(
            self._lease(task),
            {"$set": {f"steps.{step}.status": status, f"steps.{step}.result": data,
                      f"steps.{step}.elapsed_ms": elapsed_ms, "updated_at": now()},
             "$inc": {"version": 1}, "$push": {"history": event(
                 f"step_{status}", task["run_id"], step=step, elapsed_ms=elapsed_ms,
                 error_code=data.get("error"),
             )}},
        )
        return bool(result.matched_count)

    async def finish(self, task: dict, status: str, **data) -> bool:
        history = {"history": event(f"run_{status}", task["run_id"])}
        if (report := data.get("report")) is not None:
            if not await self.active(task):
                return False
            timestamp = now()
            run = {"run_id": task["run_id"], "created_at": timestamp, "status": status}
            await self.reports.update_one(
                {"_id": task["run_id"]},
                {"$setOnInsert": {**run, "user_id": task["user_id"], "task_id": task["_id"], "report": report}},
                upsert=True,
            )
            history["report_runs"] = run
        result = await self.collection.update_one(
            self._lease(task),
            {"$set": {"status": status, "updated_at": now(), **data}, "$unset": {"lease_until": ""},
             "$inc": {"version": 1}, "$push": history},
        )
        return bool(result.matched_count)

    async def report(self, user_id: str, task_id: str, run_id: str) -> dict | None:
        artifact = await self.reports.find_one(
            {"_id": run_id, "task_id": task_id, "user_id": user_id}, {"_id": 0, "report": 1},
        )
        return artifact["report"] if artifact else None

    async def cancel(self, user_id: str, task_id: str) -> dict | None:
        return await self.collection.find_one_and_update(
            {"_id": task_id, "user_id": user_id, "status": {"$in": ACTIVE_STATUSES}},
            [{"$set": {
                "status": "cancelled", "updated_at": now(), "version": {"$add": ["$version", 1]},
                "history": {"$concatArrays": ["$history", [event("cancelled", "$run_id")]]},
                "steps": {"$arrayToObject": {"$map": {
                    "input": {"$objectToArray": "$steps"}, "as": "step",
                    "in": {"k": "$$step.k", "v": {"$cond": [
                        {"$in": ["$$step.v.status", ["pending", "running", "blocked"]]},
                        {"$mergeObjects": ["$$step.v", {"status": "cancelled"}]},
                        "$$step.v",
                    ]}},
                }}},
            }}, {"$unset": "lease_until"}],
            return_document=ReturnDocument.AFTER,
        )

    async def retry(self, task: dict) -> dict | None:
        if task["status"] not in RETRYABLE_STATUSES:
            return None
        previous_draft_id = task.get("previous_draft_id")
        if task["status"] == "revision_requested":
            previous_draft_id = task["draft_id"]
        regenerate = task["status"] == "revision_requested" or task.get("review", {}).get("status") == "stale"
        reset = {
            f"steps.{name}.status": "pending" for name, state in task["steps"].items()
            if state["status"] != "completed" or (regenerate and name == "listing")
        }
        return await self.collection.find_one_and_update(
            {"_id": task["_id"], "user_id": task["user_id"], "version": task["version"], "status": task["status"]},
            {"$set": {"status": "queued", "updated_at": now(), "previous_draft_id": previous_draft_id, **reset},
             "$unset": {"lease_until": "", "draft_id": "", "error": "", "review": ""},
             "$inc": {"version": 1}, "$push": {"history": event("retry_requested", task.get("run_id"))}},
            return_document=ReturnDocument.AFTER,
        )

    async def sync_listing(self, user_id: str, draft_id: str, listing: dict) -> None:
        statuses = {
            "approved": "completed", "rejected": "rejected", "revision_requested": "revision_requested",
            "stale": "failed",
        }
        status = statuses.get(listing.get("status"))
        if status is None:
            return
        review = {"status": listing["status"], "feedback": listing.get("human_feedback", "")}
        await self.collection.update_many(
            {"user_id": user_id, "draft_id": draft_id, "status": "awaiting_review"},
            {"$set": {"status": status, "review": review, "updated_at": now()},
             "$inc": {"version": 1}, "$push": {"history": event("review_decided", **review)}},
        )
