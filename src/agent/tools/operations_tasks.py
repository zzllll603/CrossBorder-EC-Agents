"""Start a durable operations workflow from the normal Supervisor entry point."""
from typing import Annotated

from langchain.tools import ToolRuntime
from langchain_core.tools import tool
from pydantic import StringConstraints

from ...ecommerce.task_repository import ACTIVE_STATUSES, RETRYABLE_STATUSES, TaskConflict
from ...ecommerce.tasks import OperationsRequest, get_task_runner, operations_task_state, wait_for_task
from ..runtime_context import get_current_user_id

TaskID = Annotated[str, StringConstraints(pattern=r"^[a-f0-9]{32}(?:[a-f0-9]{32})?$")]


def _result(task: dict) -> dict:
    return {"task_id": task["_id"], "status": task["status"], "draft_id": task.get("draft_id"),
            "report": task.get("report"), "review": task.get("review")}


async def _run(runner, user_id: str, task: dict, runtime: ToolRuntime) -> dict:
    writer = runtime.stream_writer
    last_snapshot = None

    def publish_state(current: dict) -> None:
        nonlocal last_snapshot
        if writer:
            snapshot = operations_task_state(current)
            if snapshot != last_snapshot:
                writer(snapshot)
                last_snapshot = snapshot

    publish_state(task)
    if task["status"] not in ACTIVE_STATUSES:
        return _result(task)
    claimed = await runner.tasks.claim(task["_id"], user_id)
    if claimed:
        publish_state(claimed)
        await runner.execute(claimed, writer)
        task = await runner.tasks.get(user_id, task["_id"]) or claimed
    else:
        task = await wait_for_task(runner, user_id, task["_id"], initial=task, on_snapshot=publish_state)
    publish_state(task)
    return _result(task)


@tool
async def run_operations_task(request: OperationsRequest, runtime: ToolRuntime) -> dict:
    """用户要求后台执行、创建运营任务或获取任务 ID 时，提交可恢复的电商调研或 Listing 工作流。"""
    runner = get_task_runner()
    user_id = get_current_user_id()
    thread_id = runtime.config.get("configurable", {}).get("thread_id")
    call_id = runtime.tool_call_id
    try:
        task = await runner.tasks.create(
            user_id, request.model_dump(mode="json"), request.steps(),
            f"chat:{thread_id}:{call_id}" if call_id else None, thread_id,
        )
    except TaskConflict as exc:
        return {"error": "TASK_CONFLICT", "message": str(exc)}
    return await _run(runner, user_id, task, runtime)


@tool
async def get_operations_task(task_id: TaskID, runtime: ToolRuntime) -> dict:
    """按已返回的任务 ID 查询当前状态、结构化调研结果和最新草稿 ID。"""
    runner = get_task_runner()
    task = await runner.tasks.get(get_current_user_id(), task_id)
    if task and runtime.stream_writer:
        runtime.stream_writer(operations_task_state(task))
    return _result(task) if task else {"error": "TASK_NOT_FOUND"}


@tool
async def retry_operations_task(task_id: TaskID, runtime: ToolRuntime) -> dict:
    """使用同一任务 ID 重试失败、取消或要求修改的任务，保留已完成的调研步骤。"""
    runner = get_task_runner()
    user_id = get_current_user_id()
    task = await runner.tasks.get(user_id, task_id)
    if not task:
        return {"error": "TASK_NOT_FOUND"}
    if task["status"] in RETRYABLE_STATUSES:
        updated = await runner.tasks.retry(task)
        if updated is None:
            return {"error": "TASK_STATE_CHANGED", "task_id": task_id}
        task = updated
    return await _run(runner, user_id, task, runtime)


OPERATIONS_TASK_TOOLS = [run_operations_task, get_operations_task, retry_operations_task]
