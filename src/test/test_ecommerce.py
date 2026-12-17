"""跨境电商的市场工具、资料上传、校验返工与审核恢复回归。"""
import asyncio
import json
from contextlib import ExitStack
from io import BytesIO
from types import SimpleNamespace
from typing import TypedDict
import unittest
from unittest.mock import AsyncMock, patch

from deepagents import create_deep_agent
from fastapi.testclient import TestClient
from httpx import ASGITransport, AsyncClient
from langchain_core.language_models.fake_chat_models import FakeMessagesListChatModel
from langchain_core.messages import AIMessage
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import Command
from openpyxl import Workbook
from PIL import Image

from src.agent.middlewares.listing_revision import ListingRevisionMiddleware
from src.agent.runtime_context import bind_runtime, get_request_state, reset_runtime
from src.agent.tools.ecommerce import make_listing_tool, review_listing
from src.agent.backends.sandbox_manager import sandbox_manager
from src.api_view.api.chat import agent_loader, interrupt_payload
from src.api_view.auth import require_user
from src.api_view.web_main import app
from src.ecommerce.catalog import DEMO_FACTS, search_competitors, search_keywords, search_reviews
from src.ecommerce.listing import ListingDraft, QualityAssessment, QualityMetrics, create_draft, validate


class ReviewState(TypedDict, total=False):
    draft_id: str
    result: dict


def review_graph():
    async def review(state: ReviewState):
        return {"result": await review_listing.ainvoke({"draft_id": state["draft_id"]})}

    builder = StateGraph(ReviewState)
    builder.add_node("review", review)
    builder.add_edge(START, "review")
    builder.add_edge("review", END)
    return builder.compile(checkpointer=InMemorySaver())


class ToolModel(FakeMessagesListChatModel):
    def bind_tools(self, tools, **kwargs):
        return self


class EcommerceTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.facts = {"source": "demo", "facts": DEMO_FACTS.model_dump()}
        self.repository = AsyncMock()
        self.repository.product.return_value = self.facts

    def mock_knowledge(self):
        return patch("src.ecommerce.listing.retrieve", AsyncMock(return_value={"matches": [], "truncated": False}))

    async def test_site_data_and_missing_asins(self):
        result = search_competitors("DE", ["B0DEWATCH1", "B0UKWATCH1"])
        self.assertEqual(result["currency"], "EUR")
        self.assertEqual(result["missing_asins"], ["B0UKWATCH1"])
        self.assertEqual(len(result["competitors"][0]["snapshots"]), 2)
        self.assertNotIn("reviews", search_keywords("DE", ["damenuhr"])["keywords"][0])
        self.assertEqual(search_reviews("UK")["sample_size"], 6)
        self.assertEqual(search_keywords("DE", ["watches"])["keywords"], [])

    async def test_listing_detects_conflicting_dimensions_claim_and_missing_keyword(self):
        draft = ListingDraft(title="Uhr mit 34 mm Durchmesser für Schwimmen, 5 ATM")
        check = validate(draft, DEMO_FACTS, ["title"], ["damenuhr"])
        self.assertFalse(check["passed"])
        self.assertEqual(len(check["issues"]), 4)
        self.assertEqual(check["keyword_coverage"], 0)
        check = validate(ListingDraft(title="Damenuhr mit 33 mm Durchmesser und 3 ATM"),
                         DEMO_FACTS, ["title"], ["damenuhr"])
        self.assertTrue(check["passed"], check["issues"])

    async def test_two_rule_revisions_then_quality_pass(self):
        maker, grader = AsyncMock(), AsyncMock()
        maker.ainvoke.side_effect = [
            ListingDraft(title="Damenuhr 5 ATM"),
            ListingDraft(title="Damenuhr zum Schwimmen"),
            ListingDraft(title="Rechteckige Damenuhr, 33 mm"),
        ]
        grader.ainvoke.return_value = QualityAssessment(
            passed=True, issues=[], citations=["PRODUCT_CATALOG"],
            metrics=QualityMetrics(language=5, localization=4, readability=4, evidence_grounding=5, compliance=5),
        )
        self.repository.put_draft.return_value = "a" * 64

        class Model:
            def with_structured_output(self, schema, **kwargs):
                return maker if schema is ListingDraft else grader

        with self.mock_knowledge():
            result = await create_draft(self.repository, Model(), "owner", "DE", "WATCH-33", ["title"], [], "")
        self.assertTrue(result["validation"]["passed"])
        self.assertEqual(result["validation"]["attempts"], 3)
        grader.ainvoke.assert_awaited_once()
        self.repository.put_draft.assert_awaited_once()

    async def test_approval_resumes_original_draft_and_saves_once(self):
        draft_id = "a" * 64
        draft = {"status": "draft", "sku": "WATCH-33", "marketplace": "DE", "product": self.facts,
                 "content": {"title": "Rechteckige Damenuhr"}, "validation": {"passed": True, "issues": []}}
        self.repository.listing.return_value = draft
        self.repository.decide_listing.return_value = {**draft, "status": "approved"}
        config = {"configurable": {"thread_id": "approved-test"}}
        graph = review_graph()
        with patch("src.agent.tools.ecommerce.get_repository", return_value=self.repository):
            paused = await graph.ainvoke({"draft_id": draft_id}, config)
            self.assertEqual(interrupt_payload(paused["__interrupt__"][0])["content"], draft["content"])
            self.assertTrue((await graph.aget_state(config)).interrupts)
            self.repository.decide_listing.assert_not_called()
            result = await graph.ainvoke(Command(resume={"draft_id": draft_id, "decision": "approve"}), config)
        self.assertEqual(result["result"]["status"], "approved")
        self.repository.decide_listing.assert_awaited_once_with("default_user", draft_id, "approved", "")

    async def test_failed_validation_can_be_revised_but_cannot_be_approved(self):
        draft_id = "b" * 64
        draft = {"status": "draft", "sku": "WATCH-33", "marketplace": "DE", "product": self.facts,
                 "content": {"title": "Falscher Entwurf"},
                 "validation": {"passed": False, "issues": ["核对产品规格"]}}
        self.repository.listing.return_value = draft
        self.repository.decide_listing.return_value = {**draft, "status": "revision_requested",
                                                      "human_feedback": "请核对参数"}
        config = {"configurable": {"thread_id": "revision-test"}}
        graph = review_graph()
        with patch("src.agent.tools.ecommerce.get_repository", return_value=self.repository):
            await graph.ainvoke({"draft_id": draft_id}, config)
            paused = await graph.ainvoke(Command(resume={"draft_id": draft_id, "decision": "approve"}), config)
            self.assertNotIn("approve", interrupt_payload(paused["__interrupt__"][0])["allowed_decisions"])
            self.repository.decide_listing.assert_not_called()
            result = await graph.ainvoke(Command(resume={"draft_id": draft_id, "decision": "revise",
                                                       "feedback": "请核对参数"}), config)
        self.assertEqual(result["result"]["status"], "revision_requested")
        self.assertEqual(result["result"]["feedback"], "请核对参数")

    async def test_human_revision_delegates_once_and_acknowledges_new_draft_in_graph(self):
        original, revised = "a" * 64, "b" * 64
        draft = {"status": "draft", "sku": "WATCH-33", "marketplace": "DE", "product": self.facts,
                 "content": {"title": "Damenuhr"}, "validation": {"passed": True}}
        self.repository.listing.side_effect = lambda user, draft_id: (
            draft if draft_id == original else {**draft, "content": {"title": "Damenuhr, Quarz"}}
        )
        self.repository.decide_listing.return_value = {**draft, "status": "revision_requested",
                                                      "human_feedback": "加上机芯类型"}
        args = {"description": "按审核意见修订", "subagent_type": "listing"}
        main = ToolModel(responses=[
            AIMessage(content="", tool_calls=[{"name": "review_listing", "id": "review-request",
                                               "args": {"draft_id": original}}]),
            AIMessage(content="", tool_calls=[
                {"name": "task", "id": "revise", "args": args},
                {"name": "task", "id": "duplicate", "args": args},
            ]),
            AIMessage(content="修订稿已批准并保存。"),
        ])
        draft_args = {"marketplace": "DE", "sku": "WATCH-33", "previous_draft_id": original}
        child = ToolModel(responses=[
            AIMessage(content="", tool_calls=[
                {"name": "draft_listing", "id": "generate", "args": draft_args},
                {"name": "draft_listing", "id": "duplicate-generation", "args": draft_args},
            ]),
            AIMessage(content="修订完成"),
        ])
        graph = create_deep_agent(
            model=main, tools=[review_listing], middleware=[ListingRevisionMiddleware()],
            subagents=[{"name": "listing", "description": "生成文案", "system_prompt": "修订草稿", "model": child,
                        "tools": [make_listing_tool(None)]}],
            checkpointer=InMemorySaver(),
        )
        config = {"configurable": {"thread_id": "manual-revision-test"}}
        with (
            patch("src.agent.tools.ecommerce.get_repository", return_value=self.repository),
            patch("src.agent.tools.ecommerce.TaskRepository.task_id_for_draft", AsyncMock(return_value=None)),
            patch("src.agent.tools.ecommerce.create_draft", AsyncMock(return_value={"draft_id": revised})) as generate,
        ):
            paused = await graph.ainvoke({"messages": [("user", "审查手表文案")]}, config)
            self.assertEqual(interrupt_payload(paused["__interrupt__"][0])["draft_id"], original)
            tokens = bind_runtime("owner", None)
            try:
                stream = graph.astream(
                    Command(resume={"draft_id": original, "decision": "revise", "feedback": "加上机芯类型"}),
                    config, stream_mode=["values", "messages"], subgraphs=True,
                )
                events = [event async for event in stream]
                result = [value for path, mode, value in events if not path and mode == "values"][-1]
                self.assertEqual(interrupt_payload(result["__interrupt__"][0])["draft_id"], revised)
                self.assertTrue(any(
                    call["name"] == "review_listing" and call["args"] == {"draft_id": revised}
                    for path, mode, payload in events if not path and mode == "messages"
                    for call in getattr(payload[0], "tool_calls", ())
                ))
                self.assertEqual(main.i, 2)
                self.assertEqual(get_request_state().listing_revision.draft_id, revised)
                duplicate = next(msg for msg in result["messages"] if getattr(msg, "tool_call_id", "") == "duplicate")
                self.assertEqual(duplicate.status, "error")
                generate.assert_awaited_once()
                self.assertEqual(generate.await_args.args[9], original)
            finally:
                reset_runtime(tokens)

            revised_content = {"title": "Damenuhr, Quarz"}
            self.repository.decide_listing.return_value = {**draft, "content": revised_content, "status": "approved"}
            tokens = bind_runtime("owner", None)
            try:
                finished = await graph.ainvoke(Command(resume={"draft_id": revised, "decision": "approve"}), config)
                approval = json.loads(finished["messages"][-2].content)
                self.assertEqual(approval["status"], "approved")
                self.assertEqual(approval["content"], revised_content)
                self.assertEqual(finished["messages"][-1].content, "修订稿已批准并保存。")
                self.assertFalse((await graph.aget_state(config)).interrupts)
                self.repository.decide_listing.assert_awaited_with("owner", revised, "approved", "")
                self.assertEqual(self.repository.decide_listing.await_count, 2)
                generate.assert_awaited_once()
            finally:
                reset_runtime(tokens)

    async def test_revision_failure_can_retry_in_a_fresh_request(self):
        original, revised = "a" * 64, "b" * 64
        args = {"marketplace": "DE", "sku": "WATCH-33", "previous_draft_id": original}
        self.repository.listing.return_value = {
            "status": "revision_requested", "sku": "WATCH-33", "marketplace": "DE",
        }
        tool = make_listing_tool(None)
        with (
            patch("src.agent.tools.ecommerce.get_repository", return_value=self.repository),
            patch("src.agent.tools.ecommerce.get_stream_writer"),
            patch("src.agent.tools.ecommerce.TaskRepository.task_id_for_draft", AsyncMock(return_value=None)),
            patch("src.agent.tools.ecommerce.create_draft",
                  AsyncMock(side_effect=[{"error": "GENERATION_FAILED"}, {"draft_id": revised}])) as generate,
        ):
            tokens = bind_runtime("owner", None)
            try:
                self.assertEqual((await tool.ainvoke(args))["error"], "GENERATION_FAILED")
                self.assertEqual((await tool.ainvoke(args))["error"], "REVISION_ALREADY_DISPATCHED")
                generate.assert_awaited_once()
            finally:
                reset_runtime(tokens)
            tokens = bind_runtime("owner", None)
            try:
                self.assertEqual((await tool.ainvoke(args))["draft_id"], revised)
            finally:
                reset_runtime(tokens)
        self.assertEqual(generate.await_count, 2)

    async def test_linked_draft_revision_returns_original_task_for_retry(self):
        draft_id = "b" * 64
        task_id = "c" * 64
        draft = {"status": "draft", "sku": "WATCH-33", "marketplace": "DE",
                 "content": {"title": "Damenuhr"}, "validation": {"passed": True}}
        self.repository.listing.return_value = draft
        self.repository.decide_listing.return_value = {**draft, "status": "revision_requested"}
        graph = review_graph()
        config = {"configurable": {"thread_id": "linked-operations-task"}}
        with (
            patch("src.agent.tools.ecommerce.get_repository", return_value=self.repository),
            patch("src.agent.tools.ecommerce.TaskRepository.task_id_for_draft",
                  AsyncMock(return_value=task_id)) as linked,
        ):
            await graph.ainvoke({"draft_id": draft_id}, config)
            tokens = bind_runtime("owner", None)
            try:
                result = await graph.ainvoke(Command(resume={"draft_id": draft_id, "decision": "revise",
                                                             "feedback": "添加颜色"}), config)
                self.assertEqual(result["result"]["task_id"], task_id)
                self.assertIsNone(get_request_state().listing_revision)
                linked.assert_awaited_once_with("owner", draft_id)
            finally:
                reset_runtime(tokens)

    async def test_chat_state_and_resume_endpoints_restore_pending_listing(self):
        draft_id = "c" * 64
        draft = {"status": "draft", "sku": "WATCH-33", "marketplace": "DE", "product": self.facts,
                 "content": {"title": "Rechteckige Damenuhr"}, "validation": {"passed": True, "issues": []}}
        self.repository.listing.return_value = draft
        self.repository.decide_listing.return_value = {**draft, "status": "approved"}
        graph = review_graph()
        thread_id = "web-review-test"
        session = SimpleNamespace(agent=graph, run_lock=asyncio.Lock())
        with ExitStack() as patches:
            patches.enter_context(patch.dict(app.dependency_overrides, {require_user: lambda: "owner"}))
            patches.enter_context(patch("src.agent.tools.ecommerce.get_repository", return_value=self.repository))
            patches.enter_context(patch("src.agent.observability.client", return_value=None))
            patches.enter_context(patch.object(sandbox_manager, "acquire_lease", return_value=False))
            for method, value in {
                "initialize": None, "get_conversation_user_id": "owner", "get_session": session,
                "get_display_messages": [], "save_display_messages": None, "save_harness_trace": None,
            }.items():
                patches.enter_context(patch.object(agent_loader, method, AsyncMock(return_value=value)))
            await graph.ainvoke({"draft_id": draft_id}, agent_loader.create_config(thread_id, "owner"))
            async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
                state = (await client.get(f"/api/chat/{thread_id}/state")).json()
                self.assertTrue(state["interrupted"])
                self.assertEqual(state["interrupt_data"]["draft_id"], draft_id)
                response = await client.post(f"/api/chat/{thread_id}/resume", json={
                    "resume": {"draft_id": draft_id, "decision": "approve"},
                })
                self.assertEqual(response.status_code, 200)
                self.assertIn('"interrupted": false', response.text)
                self.assertFalse((await client.get(f"/api/chat/{thread_id}/state")).json()["interrupted"])
        self.repository.decide_listing.assert_awaited_once_with("owner", draft_id, "approved", "")

    def test_upload_xlsx_and_image_and_readable_pdf(self):
        workbook = Workbook()
        workbook.active.title = "产品参数"
        workbook.active.append(("规格", "33 mm"))
        sheet = BytesIO()
        workbook.save(sheet)
        image = BytesIO()
        Image.new("RGB", (2, 2)).save(image, format="PNG")
        from pypdf import PdfWriter
        from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

        pdf = PdfWriter()
        page = pdf.add_blank_page(width=100, height=100)
        font = DictionaryObject({NameObject("/Type"): NameObject("/Font"),
                                 NameObject("/Subtype"): NameObject("/Type1"),
                                 NameObject("/BaseFont"): NameObject("/Helvetica")})
        page[NameObject("/Resources")] = DictionaryObject({
            NameObject("/Font"): DictionaryObject({NameObject("/F1"): font}),
        })
        text = DecodedStreamObject()
        text.set_data(b"BT /F1 12 Tf 8 8 Td (Watch manual) Tj ET")
        page[NameObject("/Contents")] = text
        pdf_bytes = BytesIO()
        pdf.write(pdf_bytes)

        from src.ecommerce.rag.parsing import parse_chunks
        cases = [
            ("specs.xlsx", sheet.getvalue(), "", "33 mm"),
            ("front.png", image.getvalue(), "Removable strap", "Removable strap"),
            ("manual.pdf", pdf_bytes.getvalue(), "", "Watch manual"),
        ]
        for name, content, note, expected in cases:
            with self.subTest(name=name):
                chunks = parse_chunks(name, content, note, "product_manual")
                self.assertIn(expected, chunks[0].page_content)
                self.assertTrue(chunks[0].metadata["location"])
