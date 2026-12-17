"""Run one direct Listing revision, then return the stored draft to human review."""
import json
from uuid import uuid4

from langchain.agents.middleware import AgentMiddleware, ModelResponse
from langchain_core.messages import AIMessage, SystemMessage, ToolMessage

from ..runtime_context import get_request_state


def _tool_name(tool):
    return tool.get("name") if isinstance(tool, dict) else tool.name


class ListingRevisionMiddleware(AgentMiddleware):
    @staticmethod
    def _prepare_model(request):
        state = get_request_state()
        revision = state.listing_revision if state is not None else None
        if revision is None or not revision.delegated:
            return request, None

        if revision.draft_id and not revision.review_call_id:
            if any(_tool_name(tool) == "review_listing" for tool in request.tools):
                revision.review_call_id = f"listing-review-{uuid4().hex}"
                return request, ModelResponse(result=[AIMessage(content="", tool_calls=[{
                    "name": "review_listing", "id": revision.review_call_id,
                    "args": {"draft_id": revision.draft_id},
                }])])

        guidance = ("本轮修订已生成，按已提交的审核结果继续。"
                    if revision.draft_id else "本轮已完成一次修订委派，按工具返回说明结果。失败时提示用户在新消息中重试。")
        blocks = list(request.system_message.content_blocks) if request.system_message else []
        return request.override(
            tools=[tool for tool in request.tools if _tool_name(tool) != "task"],
            system_message=SystemMessage(content=[*blocks, {"type": "text", "text": guidance}]),
        ), None

    @staticmethod
    def _guard_tool(call):
        state = get_request_state()
        revision = state.listing_revision if state is not None else None
        if revision is None:
            return None

        name = call["name"]
        if name == "task" and call["args"].get("subagent_type") == "listing":
            if not revision.delegated:
                revision.delegated = True
                return None
            payload = revision.duplicate_result()
        elif name == "review_listing" and revision.draft_id:
            if call.get("id") == revision.review_call_id and not revision.review_started:
                revision.review_started = True
                return None
            payload = {"error": "REVISION_REVIEW_ALREADY_SCHEDULED", "draft_id": revision.draft_id,
                       "message": "本轮只审核刚生成的修订草稿，等待该草稿的审核结果。"}
        else:
            return None
        return ToolMessage(content=json.dumps(payload, ensure_ascii=False), name=name,
                           tool_call_id=call.get("id", ""), status="error")

    def wrap_model_call(self, request, handler):
        request, response = self._prepare_model(request)
        return response if response is not None else handler(request)

    async def awrap_model_call(self, request, handler):
        request, response = self._prepare_model(request)
        return response if response is not None else await handler(request)

    def wrap_tool_call(self, request, handler):
        blocked = self._guard_tool(request.tool_call)
        return blocked if blocked is not None else handler(request)

    async def awrap_tool_call(self, request, handler):
        blocked = self._guard_tool(request.tool_call)
        return blocked if blocked is not None else await handler(request)
