"""Authenticated operations task history, recovery and report endpoints."""
from typing import Annotated, Literal

from fastapi import APIRouter, Header, HTTPException, Query
from fastapi.encoders import jsonable_encoder
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

from ..auth import CurrentUser
from ...ecommerce.repository import apply_listing_decision, get_repository, identity
from ...ecommerce.task_repository import TaskConflict, TaskRepository
from ...ecommerce.tasks import OperationsRequest, cancel_in_process

router = APIRouter(prefix="/api/ecommerce/tasks", tags=["operations-tasks"])


def _repositories():
    products = get_repository()
    return TaskRepository(products.db), products


def _summary(task: dict) -> dict:
    return {"id": task["_id"], **{
        key: task[key] for key in ("request", "status", "created_at", "updated_at", "draft_id", "thread_id")
        if key in task
    }}


def _detail(task: dict, draft: dict | None = None) -> dict:
    return {
        **_summary(task), "report_available": bool(task.get("report")), "history": task["history"],
        "report_runs": task.get("report_runs", []),
        "steps": {
            name: {"status": step["status"], "attempts": step["attempts"], "elapsed_ms": step.get("elapsed_ms"), **(
                {"error": step.get("result", {}).get("error"),
                 "message": step.get("result", {}).get("message")}
                if step["status"] in ("failed", "blocked") else {}
            )}
            for name, step in task["steps"].items()
        },
        "draft": {key: draft[key] for key in ("id", "content", "status", "validation") if key in draft} if draft else None,
        "review": task.get("review"), "error": task.get("error"),
    }


async def _load(tasks: TaskRepository, user_id: str, task_id: str) -> dict:
    task = await tasks.get(user_id, task_id)
    if not task:
        raise HTTPException(404, "未找到运营任务")
    return task


async def _reconcile(tasks, products, user_id, task):
    if draft_id := task.get("draft_id"):
        draft = await products.listing(user_id, draft_id)
        if draft and task["status"] == "awaiting_review" and draft["status"] != "draft":
            await tasks.sync_listing(user_id, draft_id, draft)
            task = await _load(tasks, user_id, task["_id"])
        return task, draft
    return task, None


@router.post("", status_code=202)
async def create_task(request: OperationsRequest, user_id: CurrentUser,
                      idempotency_key: Annotated[str | None, Header(min_length=1, max_length=100)] = None):
    tasks, products = _repositories()
    if "listing" in request.operations and request.product_sku:
        existing = idempotency_key and await tasks.get(user_id, identity(user_id, idempotency_key))
        if not existing and not await products.product(user_id, request.product_sku, request.marketplace,
                                                       sync_catalog=False):
            raise HTTPException(422, f"所选站点找不到产品 SKU「{request.product_sku}」。"
                                     "请复制「商品数据维护」记录中的「产品 SKU」。")
    try:
        task = await tasks.create(user_id, request.model_dump(mode="json"), request.steps(), idempotency_key)
    except TaskConflict as exc:
        raise HTTPException(409, str(exc)) from exc
    return _detail(task)


@router.get("")
async def list_tasks(user_id: CurrentUser, limit: Annotated[int, Query(ge=1, le=100)] = 30,
                     offset: Annotated[int, Query(ge=0)] = 0):
    tasks, _ = _repositories()
    return {"items": [_summary(task) for task in await tasks.list(user_id, limit, offset)]}


@router.get("/{task_id}")
async def get_task(task_id: str, user_id: CurrentUser):
    tasks, products = _repositories()
    task, draft = await _reconcile(tasks, products, user_id, await _load(tasks, user_id, task_id))
    return _detail(task, draft)


@router.get("/{task_id}/report")
async def get_report(task_id: str, user_id: CurrentUser, run_id: str | None = None):
    tasks, products = _repositories()
    task, _ = await _reconcile(tasks, products, user_id, await _load(tasks, user_id, task_id))
    if run_id:
        version = next((item for item in task.get("report_runs", []) if item["run_id"] == run_id), None)
        result = await tasks.report(user_id, task_id, run_id) if version else None
        if result is None:
            raise HTTPException(404, "未找到该轮报告")
        report = {**result, "status": version["status"]}
    elif task.get("report"):
        report = {**task["report"], "status": task["status"], "review": task.get("review")}
    else:
        raise HTTPException(404, "此任务尚无可下载的报告")
    return JSONResponse(jsonable_encoder(report), headers={
        "Content-Disposition": f'attachment; filename="operations-{task["_id"]}.json"',
    })


@router.post("/{task_id}/cancel")
async def cancel_task(task_id: str, user_id: CurrentUser):
    tasks, _ = _repositories()
    await _load(tasks, user_id, task_id)
    updated = await tasks.cancel(user_id, task_id)
    if not updated:
        raise HTTPException(409, "只能取消排队中或执行中的任务")
    cancel_in_process(updated)
    return _detail(updated)


@router.post("/{task_id}/retry", status_code=202)
async def retry_task(task_id: str, user_id: CurrentUser):
    tasks, products = _repositories()
    task, _ = await _reconcile(tasks, products, user_id, await _load(tasks, user_id, task_id))
    updated = await tasks.retry(task)
    if not updated:
        raise HTTPException(409, "当前任务状态不可重试")
    return _detail(updated)


class ReviewDecision(BaseModel):
    model_config = ConfigDict(extra="forbid")
    draft_id: Annotated[str, StringConstraints(pattern=r"^[a-f0-9]{64}$")]
    decision: Literal["approve", "revise", "reject"]
    feedback: str = Field(default="", max_length=2000)

    @model_validator(mode="after")
    def require_revision_feedback(self):
        if self.decision == "revise" and not self.feedback.strip():
            raise ValueError("退回修改时须填写意见")
        return self


@router.post("/{task_id}/review")
async def review_task(task_id: str, request: ReviewDecision, user_id: CurrentUser):
    tasks, products = _repositories()
    task, draft = await _reconcile(tasks, products, user_id, await _load(tasks, user_id, task_id))
    if not draft or task.get("draft_id") != request.draft_id or task["status"] != "awaiting_review":
        raise HTTPException(409, "该草稿已处理或不属于此任务")
    result = await apply_listing_decision(products, user_id, draft, request.draft_id,
                                          request.decision, request.feedback)
    if result.get("error"):
        raise HTTPException(409, result.get("message", result["error"]))
    await tasks.sync_listing(user_id, request.draft_id, result)
    return _detail(await _load(tasks, user_id, task_id), result)
