"""Integration boundaries for staged RAG indexing and business retrieval."""
from dataclasses import replace
from hashlib import sha256
import unittest
from unittest.mock import AsyncMock, Mock, patch

from fastapi.testclient import TestClient

from src.api_view.auth import require_user
from src.api_view.web_main import app
from src.ecommerce.rag.config import RagError, Settings
from src.ecommerce.rag.providers import DashScope
from src.ecommerce.rag.service import KnowledgeService
from src.ecommerce.knowledge import answer_knowledge


class RagPipelineTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.service = KnowledgeService(Settings.load())
        self.service.metadata = Mock()
        self.service.originals = Mock()
        self.service.index = Mock()
        self.service.model = AsyncMock()

    async def test_worker_verifies_original_then_writes_dense_only_before_publish(self):
        content = b"# Product\nRemovable silicone watch strap."
        task = {"tenant": "owner", "index_id": "a" * 32, "doc_id": "b" * 64, "sku": "WATCH-33",
                "marketplace": "DE", "locale": "de-DE", "doc_type": "product_manual", "name": "manual.md",
                "version": 2, "object_key": "file", "note": "", "digest": sha256(content).hexdigest()}
        self.service.originals.get.return_value = content
        self.service.model.embeddings.return_value = [[.1, .2]]
        await self.service.ingest(task)
        self.assertEqual(self.service.index.insert.call_args.args[2], 2)
        stored = self.service.index.insert.call_args.args[1][0]
        self.assertEqual(stored["dense_vector"], [.1, .2])
        self.assertNotIn("sparse_vector", stored)
        self.assertEqual(stored["section"], "Product")
        self.service.index.flush.assert_called_once_with("de-DE")
        self.service.metadata.publish.assert_called_once()
        self.service.originals.get.return_value = b"tampered"
        with self.assertRaisesRegex(RagError, "ORIGINAL_HASH_MISMATCH"):
            await self.service.ingest(task)

    async def test_scoped_milvus_hybrid_and_gte_preserve_reference(self):
        self.service.metadata.active_indexes.return_value = ["a" * 32]
        self.service.model.embeddings.return_value = [[.4, .6]]
        hit = {"doc_id": "b" * 64, "version": 3, "chunk_index": 1, "text": "Abnehmbares Armband",
               "source": "manual.txt", "product_id": "WATCH-33", "marketplace": "DE", "locale": "de-DE",
               "index_id": "a" * 32, "tenant": "owner", "doc_type": "product_manual", "section": "Armband"}
        self.service.index.search.return_value = [hit]
        self.service.model.rerank.return_value = [dict(hit, reranker_score=.8)]
        result = await self.service.search("owner", "DE", "WATCH-33", "表带能换吗", kinds=["product"])
        self.assertEqual(self.service.metadata.active_indexes.call_args.args[:4],
                         ("owner", "DE", "de-DE", "WATCH-33"))
        self.assertEqual(result["matches"][0]["citation"], f"{'b' * 64}@v3#1")
        self.assertNotIn("tenant", result["matches"][0])
        self.assertEqual(result["reranker"], "gte-rerank-v2")

    async def test_unindexed_scope_does_not_use_unrelated_documents_or_local_fallback(self):
        self.service.metadata.active_indexes.return_value = []
        result = await self.service.search("owner", "DE", "WATCH-33", "防水等级")
        self.assertEqual(result["status"], "no_indexed_evidence")
        self.service.index.search.assert_not_called()
        self.service.model.embeddings.assert_not_called()

    async def test_dashscope_requests_use_native_models_and_validate_vectors(self):
        client = DashScope(replace(Settings.load(), dashscope_key="fixture"))
        with patch.object(client, "_post", AsyncMock(return_value={
            "embeddings": [{"text_index": 1, "embedding": [.3]}, {"text_index": 0, "embedding": [.2]}],
        })) as post:
            self.assertEqual(await client.embeddings(["first", "second"]), [[.2], [.3]])
            self.assertEqual(post.await_args.args[1], "text-embedding-v1")
            post.return_value = {"results": [{"index": 0, "relevance_score": .9}]}
            await client.rerank("question", [{"text": "evidence"}], 3)
            self.assertEqual(post.await_args.args[1], "gte-rerank-v2")

    async def test_answer_does_not_return_invented_citations(self):
        catalog = AsyncMock()
        catalog.product.return_value = {"source": "catalog", "facts": {"water_resistance_atm": 3}}
        model = Mock()
        model.with_structured_output.return_value.ainvoke = AsyncMock(return_value={
            "claims": [{"text": "3 ATM", "citations": ["missing"]}], "insufficient_evidence": False,
        })
        with patch("src.ecommerce.knowledge.retrieve", AsyncMock(return_value={"matches": []})):
            with self.assertRaisesRegex(RagError, "RAG_INVALID_CITATION"):
                await answer_knowledge(catalog, "owner", "DE", "WATCH-33", "防水等级", model=model)


class KnowledgeRouteTests(unittest.TestCase):
    def test_upload_returns_202_and_authenticated_owner(self):
        service = Mock()
        service.upload = AsyncMock(return_value={"id": "d", "version": 1, "status": "UPLOADED",
                                                 "doc_type": "product_manual"})
        with (patch("src.api_view.api.ecommerce.get_knowledge_service", return_value=service),
              patch.dict(app.dependency_overrides, {require_user: lambda: "owner"})):
            response = TestClient(app).post(
                "/api/v1/knowledge/documents?user_id=other",
                data={"marketplace": "DE", "locale": "de-DE", "doc_type": "product_manual",
                      "product_id": "WATCH_001", "version": "2026-12"},
                files={"file": ("manual.txt", b"original content")},
            )
        self.assertEqual(response.status_code, 202, response.text)
        self.assertEqual(response.json()["status"], "UPLOADED")
        self.assertEqual(service.upload.await_args.args[0], "owner")
