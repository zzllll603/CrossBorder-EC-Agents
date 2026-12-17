"""Exercise the actual SSE adapter without Docker, MongoDB or model calls."""
import asyncio
import json
import unittest
from contextlib import ExitStack
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from langchain_core.messages import AIMessageChunk, ToolMessage
from src.api_view.api import chat
from src.agent.backends.sandbox_manager import sandbox_manager


class ChatInterruptTests(unittest.IsolatedAsyncioTestCase):
    async def run_stream(self, key=None, value=None, message_chunks=(), *,
                         graph_chunks=(), history=None, resume=None, stop_at=None):
        async def stream(**kwargs):
            yield (), 'values', {key:[SimpleNamespace(value=value)]} if key else {}
            for payload in graph_chunks:
                yield payload
            for token in message_chunks:
                yield (), 'messages', (token, {})
        session=SimpleNamespace(agent=SimpleNamespace(astream=stream),run_lock=asyncio.Lock())
        with ExitStack() as stack:
            stack.enter_context(patch.object(chat.agent_loader,'get_session',AsyncMock(return_value=session)))
            stack.enter_context(patch.object(chat.agent_loader,'get_display_messages',
                                             AsyncMock(return_value=list(history or []))))
            for name in ['save_display_messages','save_harness_trace','save_conversation']:
                stack.enter_context(patch.object(chat.agent_loader,name,AsyncMock()))
            stack.enter_context(patch.object(sandbox_manager,'acquire_lease',return_value=False))
            output = chat.stream_chat_response.__wrapped__('test', 'test-thread', 'test-user', resume_data=resume)
            chunks = []
            async for chunk in output:
                chunks.append(chunk)
                if stop_at and chunk.startswith(f"event: {stop_at}\n"):
                    await output.aclose()
                    break
            saved = chat.agent_loader.save_display_messages.await_args
            self.saved_messages = saved.args[1] if saved else []
        self.assertFalse(session.run_lock.locked())
        return [(c.split('\n')[0][7:],json.loads(c.split('\n')[1][6:])) for c in chunks]

    async def test_modern_approval_interrupt(self):
        actions=[{'name':'order_create','args':{'order_data':'{}'}}]
        events=await self.run_stream('__interrupt__',{'action_requests':actions})
        self.assertEqual([v for k,v in events if k=='interrupt'][0]['order_data'],actions)
        self.assertTrue(events[-1][1]['interrupted'])

    async def test_legacy_interrupt(self):
        events=await self.run_stream('interrupts',{'action_requests':[]})
        self.assertTrue(events[-1][1]['interrupted'])

    async def test_missing_fields_interrupt(self):
        events=await self.run_stream('__interrupt__',{'type':'order_info_request','missing_fields':['quantity']})
        payload=[v for k,v in events if k=='interrupt'][0]
        self.assertEqual(payload['interrupt_type'],'order_info_supplement')
        self.assertEqual(payload['missing_fields'],['quantity'])

    async def test_uninterrupted_completion(self):
        events=await self.run_stream()
        self.assertFalse(events[-1][1]['interrupted'])
        self.assertFalse(any(k=='interrupt' for k,v in events))

    async def test_parallel_delegation_keeps_arguments_and_results_on_the_right_call(self):
        events = await self.run_stream(message_chunks=[
            AIMessageChunk(content="", tool_call_chunks=[
                {"name": "task", "id": "a", "index": 0, "args": '{"subagent_type": '},
                {"name": "task", "id": "b", "index": 1, "args": '{"subagent_type": '},
            ]),
            AIMessageChunk(content="", tool_call_chunks=[
                {"index": 0, "args": '"competitor"}'},
                {"index": 1, "args": '"keyword"}'},
            ]),
            ToolMessage(content="关键词结果", name="task", tool_call_id="b"),
            ToolMessage(content="竞品结果", name="task", tool_call_id="a"),
        ])
        args = {}
        for kind, event in events:
            if kind == "tool_args":
                args[event["id"]] = args.get(event["id"], "") + event["args"]
        self.assertEqual({key: json.loads(value)["subagent_type"] for key, value in args.items()},
                         {"a": "competitor", "b": "keyword"})
        self.assertEqual({event["id"]: event["content"] for kind, event in events if kind == "tool_result"},
                         {"b": "关键词结果", "a": "竞品结果"})
        delegations = {item["id"]: item for item in self.saved_messages[-1]["taskProgress"]
                       if item["kind"] == "delegation"}
        self.assertEqual(delegations["delegation:a"]["subagentType"], "competitor")
        self.assertEqual(delegations["delegation:b"]["subagentType"], "keyword")
        self.assertEqual([item["status"] for item in delegations["delegation:a"]["history"]],
                         ["in_progress", "completed"])

    async def test_listing_revision_progress_uses_the_child_result_instead_of_the_task_summary(self):
        parent = AIMessageChunk(content="", tool_call_chunks=[
            {"name": "task", "id": "revision", "index": 0,
             "args": json.dumps({"subagent_type": "listing", "description": "按审核意见处理"})},
        ])
        child = AIMessageChunk(content="", tool_call_chunks=[
            {"name": "draft_listing", "id": "draft", "index": 0,
             "args": json.dumps({"previous_draft_id": "a" * 64})},
        ])
        child_meta = {"lc_subagent_tool_call_id": "revision"}
        events = await self.run_stream(graph_chunks=[
            ((), "messages", (parent, {})),
            (("tools:listing",), "messages", (child, child_meta)),
            (("tools:listing",), "messages", (
                ToolMessage(name="draft_listing", tool_call_id="draft",
                            content=json.dumps({"error": "INVALID_REVISION", "message": "此草稿尚未退回"})),
                child_meta,
            )),
            ((), "messages", (ToolMessage(name="task", tool_call_id="revision", content="处理结束"), {})),
        ])
        message = self.saved_messages[-1]
        delegation = next(item for item in message["taskProgress"] if item["id"] == "delegation:revision")
        self.assertEqual(delegation["listingAction"], "revision")
        self.assertEqual(delegation["label"], "委派 Listing 重修")
        self.assertEqual(delegation["status"], "failed")
        self.assertEqual(delegation["detail"], "此草稿尚未退回")
        tool_statuses = {event["id"]: event["status"] for kind, event in events if kind == "tool_result"}
        self.assertEqual(tool_statuses, {"draft": "error", "revision": "error"})

    async def test_operations_and_plan_progress_persist_without_reply_text(self):
        events = await self.run_stream(graph_chunks=[
            ((), "values", {"phase": "planning", "todos": [{"content": "调研", "status": "pending"}]}),
            ((), "custom", {"type": "operations_task_state", "task_id": "task1", "status": "running",
                            "steps": {"keywords": {"status": "pending", "attempts": 0}}}),
            ((), "custom", {"type": "operations_task_progress", "task_id": "task1", "step": "keywords",
                            "status": "running", "attempt": 1}),
            ((), "custom", {"type": "operations_task_state", "task_id": "task1", "status": "completed",
                            "steps": {"keywords": {"status": "completed", "attempts": 1, "elapsed_ms": 45}}}),
            ((), "values", {"phase": "result", "todos": [{"content": "调研", "status": "completed"}]}),
        ])
        message = self.saved_messages[-1]
        self.assertEqual(message["content"], "")
        entries = {item["id"]: item for item in message["taskProgress"]}
        self.assertEqual(entries["operations:task1"]["status"], "completed")
        self.assertEqual(entries["operations:task1:keywords"]["step"], "keywords")
        self.assertEqual(entries["operations:task1:keywords"]["attempt"], 1)
        self.assertEqual(entries["operations:task1:keywords"]["elapsedMs"], 45)
        self.assertEqual([item["status"] for item in entries["operations:task1:keywords"]["history"]],
                         ["pending", "in_progress", "completed"])
        self.assertEqual(entries["plan:1:调研"]["status"], "completed")
        self.assertTrue(all(event["messageId"] == message["id"] for kind, event in events
                            if kind == "task_progress"))

    async def test_durable_listing_does_not_finish_when_the_chat_stream_ends(self):
        await self.run_stream(graph_chunks=[
            ((), "custom", {"type": "operations_task_state", "task_id": "task1", "status": "running",
                            "steps": {"listing": {"status": "running", "attempts": 1}}}),
            ((), "custom", {"type": "listing_progress", "task_id": "task1", "stage": "validating", "attempt": 2}),
        ])
        entries = {item["id"]: item for item in self.saved_messages[-1]["taskProgress"]}
        self.assertEqual(entries["listing:task1"]["status"], "in_progress")
        self.assertEqual(entries["listing:task1"]["taskId"], "task1")
        self.assertEqual(entries["listing:task1"]["attempt"], 2)

    async def test_resume_updates_the_original_visible_review(self):
        first = await self.run_stream("__interrupt__", {"type": "listing_review", "draft_id": "draft"})
        self.assertTrue(first[-1][1]["interrupted"])
        self.assertTrue(self.saved_messages[-1]["interrupted"])
        message_id = self.saved_messages[-1]["id"]
        history = list(self.saved_messages)
        events = await self.run_stream(
            history=history, resume={"draft_id": "draft", "decision": "approve"},
            message_chunks=[
                ToolMessage(name="review_listing", tool_call_id="review",
                            content=json.dumps({"draft_id": "draft", "status": "approved"})),
                AIMessageChunk(content="草稿已批准"),
            ],
        )
        self.assertEqual(events[0][1]["messageId"], message_id)
        self.assertEqual(len(self.saved_messages), 2)
        saved = self.saved_messages[-1]
        self.assertEqual(saved["id"], message_id)
        self.assertFalse(saved["interrupted"])
        review = next(item for item in saved["taskProgress"] if item["id"] == "human-review")
        self.assertEqual([item["status"] for item in review["history"]],
                         ["awaiting_review", "in_progress", "approved"])

    async def test_client_disconnect_still_persists_progress(self):
        await self.run_stream(
            graph_chunks=[((), "values", {"phase": "planning"})],
            stop_at="task_progress",
        )
        message = self.saved_messages[-1]
        self.assertEqual(message["taskProgress"][0]["status"], "interrupted")
