"""Regression coverage for the DeepSeek chat-completions request body."""

import json
import unittest

import httpx
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

from src.agent.deepseek_model import DeepSeekChatModel


def review_listing(draft_id: str) -> str:
    """Return the review status of a Listing draft."""
    return "approved"


class DeepSeekModelTests(unittest.IsolatedAsyncioTestCase):
    async def test_stream_replays_provider_reasoning_and_local_review_call(self):
        messages = [
            HumanMessage(content="Revise the draft."),
            AIMessage(content="Earlier reply.", additional_kwargs={"reasoning_content": "Earlier model reasoning"}),
            AIMessage(content="", additional_kwargs={"reasoning_content": "Reasoning before a tool call"},
                      tool_calls=[{"id": "model-review", "name": "review_listing", "args": {"draft_id": "a"}}]),
            ToolMessage(content="revision_requested", tool_call_id="model-review"),
            AIMessage(content="", tool_calls=[
                {"id": "listing-review-local", "name": "review_listing", "args": {"draft_id": "b"}},
            ]),
            ToolMessage(content="approved", tool_call_id="listing-review-local"),
        ]
        requests = []

        def complete(request):
            requests.append(json.loads(request.content))
            chunk = {"id": "completion-1", "object": "chat.completion.chunk", "model": "deepseek-flash",
                     "choices": [{"index": 0, "delta": {"role": "assistant", "content": "Approved."},
                                  "finish_reason": "stop"}]}
            return httpx.Response(200, headers={"content-type": "text/event-stream"},
                                  text=f"data: {json.dumps(chunk)}\n\ndata: [DONE]\n\n")

        async with httpx.AsyncClient(transport=httpx.MockTransport(complete)) as client:
            model = DeepSeekChatModel(model="deepseek-flash", api_key="offline-test", base_url="https://test.invalid",
                                      http_async_client=client, extra_body={"thinking": {"type": "enabled"}})
            stream = model.bind_tools([review_listing]).astream(messages)
            chunks = [chunk.text async for chunk in stream]

        self.assertEqual("".join(chunks), "Approved.")

        self.assertEqual(len(requests), 1)
        history = requests[0]["messages"]
        self.assertEqual([message["reasoning_content"] for message in history if message["role"] == "assistant"],
                         ["Earlier model reasoning", "Reasoning before a tool call", ""])
        self.assertEqual(history[-2]["tool_calls"][0]["id"], history[-1]["tool_call_id"])
        self.assertNotIn("reasoning_content", history[-1])
        self.assertNotIn("reasoning_content", messages[-2].additional_kwargs)

    def test_reasoning_passback_is_scoped_to_thinking_requests_with_tools(self):
        model = DeepSeekChatModel(model="deepseek-flash", api_key="offline-test",
                                  extra_body={"thinking": {"type": "enabled"}})
        messages = [AIMessage(content="Reply", additional_kwargs={"reasoning_content": "Earlier model reasoning"})]
        payload = model._get_request_payload(messages)
        self.assertNotIn("reasoning_content", payload["messages"][0])

        tools = model.bind_tools([review_listing]).kwargs["tools"]
        payload = model._get_request_payload(messages, tools=tools, extra_body={"thinking": {"type": "disabled"}})
        self.assertNotIn("reasoning_content", payload["messages"][0])
