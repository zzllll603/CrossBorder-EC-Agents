"""Durable, user-facing progress for a single assistant message."""
import json
import re
from datetime import datetime, timezone


PHASES = {"planning": "规划中", "executing": "执行中", "reviewing": "审查中", "result": "已完成"}
AGENTS = {"business": "经营分析", "advertising": "广告优化", "inventory": "库存分析", "profit": "利润分析",
          "competitor": "竞品分析", "keyword": "关键词调研",
          "review-analyst": "评论分析", "listing": "Listing 文案"}
STEPS = {"competitors": "竞品分析", "keywords": "关键词调研",
         "reviews": "评论分析", "listing": "生成并校验 Listing"}
STEP_TOOLS = {"run_store_inspection": "发起经营巡检", "get_store_inspection": "查看巡检结果",
              "query_business": "查询经营分析指标", "query_advertising": "查询广告优化指标", "query_inventory": "查询库存分析指标", "query_profit": "查询利润分析指标",
              "search_competitors": "查询竞品", "search_keywords": "查询关键词",
              "search_reviews": "查询评论", "search_product": "查询产品事实",
              "get_publication_status": "查询商品上架状态",
              "retrieve_knowledge": "检索知识库", "draft_listing": "生成并校验 Listing"}
OPERATIONS_TOOLS = {"run_operations_task", "retry_operations_task", "get_operations_task"}
STATUSES = {"pending", "in_progress", "completed", "failed", "cancelled", "blocked",
            "awaiting_review", "revision_requested", "rejected", "approved", "interrupted"}
LISTING_LABELS = {"initial": "委派 Listing 首稿", "revision": "委派 Listing 重修"}
REVISION_DRAFT = re.compile(r"\bprevious_draft_id[\x60\s]*[:：=][\x60\s\"']*[0-9a-f]{64}\b", re.I)


def _status(value: str, default: str = "pending") -> str:
    aliases = {"queued": "pending", "running": "in_progress", "complete": "completed",
               "stale": "blocked"}
    value = aliases.get(value, value)
    return value if value in STATUSES else default


def _object(value):
    if isinstance(value, list) and len(value) == 1 and isinstance(value[0], dict):
        value = value[0].get("text")
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError:
            return {}
    return value if isinstance(value, dict) else {}


class ChatTaskProgress:
    def __init__(self, entries=()):
        self._entries = {entry["id"]: entry for entry in entries}
        self._listing_results: dict[str, str | None] = {}

    @property
    def entries(self) -> list[dict]:
        return list(self._entries.values())

    def record(self, item_id, kind, label, status, *, detail=None, **fields):
        previous = self._entries.get(item_id, {})
        update = {"id": item_id, "kind": kind, "label": label, "status": status, **fields}
        if detail:
            update["detail"] = detail[:500]
        if update == {k: v for k, v in previous.items() if k not in {"history", "updatedAt"}}:
            return None
        at = datetime.now(timezone.utc).isoformat()
        history = previous.get("history", [])
        history_fields = ("status", "detail", "attempt", "elapsedMs")
        if not history or any(previous.get(key) != update.get(key) for key in history_fields):
            history = [*history[-19:], {"at": at, **{key: update[key] for key in history_fields if key in update}}]
        update.update(updatedAt=at, history=history)
        self._entries[item_id] = update
        return update

    def phase(self, name, *, status=None, detail=None):
        status = status or ("completed" if name == "result" else "in_progress")
        return self.record("phase", "phase", "执行阶段", status,
                           detail=detail or PHASES.get(name))

    def review(self, status, detail=None):
        return self.record("human-review", "phase", "人工审核", status, detail=detail)

    def resume_review(self):
        if "human-review" in self._entries:
            return self.review("in_progress", "已收到审核意见")
        return None

    def plan(self, todos):
        keys = {}
        for todo in todos:
            label = todo.get("content")
            if not isinstance(label, str) or not label.strip():
                continue
            keys[label] = keys.get(label, 0) + 1
            item_id = f"plan:{keys[label]}:{label}"
            if entry := self.record(item_id, "plan", label, _status(todo.get("status", "pending"))):
                yield entry
        retained = {f"plan:{index}:{label}" for label, count in keys.items() for index in range(1, count + 1)}
        for previous in self.entries:
            if previous["kind"] == "plan" and previous["id"] not in retained and previous["status"] in {
                "pending", "in_progress",
            }:
                if entry := self.record(previous["id"], "plan", previous["label"], "cancelled", detail="计划已调整"):
                    yield entry

    def tool(self, call_id, name, args, *, status="in_progress", detail=None):
        if name == "task":
            parsed = _object(args)
            agent = parsed.get("subagent_type")
            title = f"委派给 {AGENTS.get(agent, agent)}" if isinstance(agent, str) and agent else "委派子智能体"
            description = parsed.get("description")
            extra = {"subagentType": agent} if isinstance(agent, str) else {}
            item_id = f"delegation:{call_id}"
            if agent == "listing":
                action = self._entries.get(item_id, {}).get("listingAction") or (
                    "revision" if isinstance(description, str) and REVISION_DRAFT.search(description) else "initial"
                )
                extra["listingAction"] = action
                title = LISTING_LABELS[action]
            return self.record(item_id, "delegation", title, status,
                               detail=detail or (description if isinstance(description, str) else None), **extra)
        if name in STEP_TOOLS:
            return self.record(f"tool:{call_id}", "step", STEP_TOOLS[name], status, detail=detail)
        return None

    def tool_result(self, call_id, name, args, result, *, failed=False, scope="main", parent_task_id=None):
        result = _object(result)
        failed = failed or bool(result.get("error"))
        detail = result.get("message") if failed and isinstance(result.get("message"), str) else None
        if name in OPERATIONS_TOOLS and isinstance(result.get("task_id"), str):
            yield from self.operations(result["task_id"], _status(result.get("status", ""), "failed"))
        elif name == "review_listing":
            status = _status(result.get("status", ""), "failed" if failed else "completed")
            detail = result.get("feedback") or result.get("message")
            if isinstance(detail, str) or detail is None:
                if entry := self.review(status, detail):
                    yield entry
        else:
            if name == "task" and (listing_error := self._listing_results.pop(call_id, None)):
                failed = True
                detail = listing_error
            if name == "draft_listing":
                parent = self._entries.get(f"delegation:{parent_task_id}")
                if parent and parent.get("subagentType") == "listing":
                    action = "revision" if _object(args).get("previous_draft_id") else "initial"
                    if not failed and isinstance(result.get("draft_id"), str):
                        self._listing_results[parent_task_id] = None
                    elif failed and (parent_task_id not in self._listing_results
                                     or self._listing_results[parent_task_id] is not None):
                        self._listing_results[parent_task_id] = detail or "文案生成失败"
                    if entry := self.record(parent["id"], "delegation", LISTING_LABELS[action],
                                            parent["status"], detail=parent.get("detail"),
                                            subagentType="listing", listingAction=action):
                        yield entry
                validated = result.get("validation")
                if isinstance(validated, dict) and validated.get("passed") is False:
                    failed = True
                    detail = detail or "自动校验未通过"
                item_id = f"listing:{scope}"
                if item_id in self._entries:
                    previous = self._entries[item_id]
                    draft_attempt = {"attempt": previous["attempt"]} if "attempt" in previous else {}
                    if entry := self.record(item_id, "listing", "Listing 草稿", "failed" if failed else "completed",
                                            detail=(detail or "文案生成失败") if failed else "草稿已生成",
                                            **draft_attempt):
                        yield entry
            if entry := self.tool(call_id, name, args, status="failed" if failed else "completed", detail=detail):
                yield entry

    def operations(self, task_id, status, steps=None, detail=None):
        if entry := self.record(f"operations:{task_id}", "task", "运营任务", _status(status),
                                taskId=task_id, detail=detail):
            yield entry
        for step, data in (steps or {}).items():
            yield from self.operation_step(task_id, step, data)

    def operation_step(self, task_id, step, data):
        if step not in STEPS:
            return
        item_id = f"operations:{task_id}:{step}"
        status = _status(data.get("status", "pending"))
        attempt = data.get("attempts", data.get("attempt"))
        elapsed_ms = data.get("elapsed_ms")
        fields = {}
        if isinstance(attempt, int) and attempt > 0:
            fields["attempt"] = attempt
        if isinstance(elapsed_ms, (int, float)):
            fields["elapsedMs"] = elapsed_ms
        message = data.get("message")
        detail = message if isinstance(message, str) else None
        if entry := self.record(item_id, "step", STEPS[step], status, taskId=task_id, step=step,
                                detail=detail, **fields):
            yield entry
        listing_id = f"listing:{task_id}"
        if step == "listing" and listing_id in self._entries and status not in {"pending", "in_progress"}:
            previous = self._entries[listing_id]
            draft_attempt = {"attempt": previous["attempt"]} if "attempt" in previous else {}
            if entry := self.record(listing_id, "listing", "Listing 草稿", status,
                                    taskId=task_id, detail=detail or previous.get("detail"), **draft_attempt):
                yield entry

    def listing(self, scope, stage, attempt, *, task_id=None):
        label = "校验 Listing" if stage == "validating" else "生成 Listing"
        fields = {"taskId": task_id} if task_id else {}
        return self.record(f"listing:{scope}", "listing", "Listing 草稿", "in_progress",
                           detail=label, attempt=attempt, **fields)

    def grading(self, verdict=None, iteration=0):
        statuses = {"satisfied": ("completed", "审查通过"), "needs_revision": ("revision_requested", "需要修改"),
                    "max_iterations_reached": ("failed", "已达审查轮次上限"),
                    "failed": ("failed", "审查未通过")}
        status, detail = statuses.get(verdict, ("in_progress", "正在审查") if verdict is None
                                      else ("failed", "审查已结束"))
        return self.record("grading", "phase", "结果审查", status, detail=detail, attempt=iteration + 1)

    def finish(self, status):
        for previous in self.entries:
            if previous["status"] != "in_progress" or "taskId" in previous:
                continue
            kind = previous["kind"]
            final = status if status != "completed" or kind in {"phase", "listing"} else "interrupted"
            fields = {key: previous[key] for key in ("subagentType", "listingAction", "attempt", "elapsedMs")
                      if key in previous}
            if entry := self.record(previous["id"], kind, previous["label"], final,
                                    detail=previous.get("detail"), **fields):
                yield entry
