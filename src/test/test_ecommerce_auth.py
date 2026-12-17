"""Web 层身份校验和归属检查，不依赖运行中的模型。"""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import AsyncMock, Mock, patch

from fastapi.testclient import TestClient

from src.agent.artifacts import download_directory
from src.api_view.api.chat import agent_loader
from src.api_view.auth import require_user
from src.api_view.web_main import app


class EcommerceAuthorizationTests(unittest.TestCase):
    def setUp(self):
        self.client = TestClient(app)

    def test_protected_endpoints_require_account(self):
        routes = [
            ("GET", "/api/history"),
            ("GET", "/api/chat/a/state"),
            ("GET", "/api/chat/a/history"),
            ("POST", "/api/chat/a/resume"),
            ("GET", "/api/ecommerce/products/WATCH-33"),
            ("GET", "/api/ecommerce/knowledge"),
            ("GET", "/api/download/example.md"),
        ]
        for method, route in routes:
            with self.subTest(method=method, route=route):
                response = self.client.request(method, route, json={"resume": {}} if method == "POST" else None)
                self.assertEqual(response.status_code, 401)
                self.assertEqual(response.headers["WWW-Authenticate"], "Bearer")

    def test_identity_is_taken_from_authenticated_session(self):
        with (
            patch.dict(app.dependency_overrides, {require_user: lambda: "owner"}),
            patch.object(agent_loader, "get_conversations", AsyncMock(return_value=[])) as conversations,
            patch("src.api_view.api.ecommerce.get_repository") as repository,
        ):
            repository.return_value.product = AsyncMock(return_value={"source": "catalog", "facts": {}})
            self.assertEqual(self.client.get("/api/history?user_id=another-account").status_code, 200)
            self.assertEqual(self.client.get("/api/ecommerce/products/WATCH-33?user_id=another-account").status_code, 200)
            conversations.assert_awaited_once_with("owner")
        repository.return_value.product.assert_awaited_once_with("owner", "WATCH-33", None)

    def test_other_users_cannot_read_or_resume_a_thread(self):
        with (
            patch.dict(app.dependency_overrides, {require_user: lambda: "other"}),
            patch.object(agent_loader, "get_conversation_user_id", AsyncMock(return_value="owner")),
            patch.object(agent_loader, "get_session", AsyncMock()) as get_session,
        ):
            for route in ("/api/chat/a/state", "/api/chat/a/history", "/api/history/a/messages"):
                self.assertEqual(self.client.get(route).status_code, 404)
            response = self.client.post("/api/chat/a/resume", json={"resume": {"decision": "approve"}})
            self.assertEqual(response.status_code, 404)
            self.assertEqual(self.client.delete("/api/history/a").status_code, 404)
            get_session.assert_not_awaited()

    def test_download_is_scoped_to_authenticated_owner(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            path = download_directory("owner", root)
            path.mkdir()
            (path / "report.txt").write_text("owner report", encoding="utf-8")
            directory = lambda user_id: download_directory(user_id, root)
            with patch("src.api_view.web_main.download_directory", directory):
                with patch.dict(app.dependency_overrides, {require_user: lambda: "owner"}):
                    self.assertEqual(self.client.get("/api/download/report.txt").text, "owner report")
                with patch.dict(app.dependency_overrides, {require_user: lambda: "other"}):
                    self.assertEqual(self.client.get("/api/download/report.txt").status_code, 404)

    def test_only_active_sessions_return_an_identity(self):
        mock_sessions = Mock()
        mock_sessions.find_one = AsyncMock(side_effect=[None, {"user_id": "owner", "login": "owner", "expires_at": "test"}])
        with patch("src.api_view.auth.get_db", return_value=Mock(auth_sessions=mock_sessions)):
            headers = {"Authorization": "Bearer " + "a" * 43}
            self.assertEqual(self.client.get("/api/auth/me", headers=headers).status_code, 401)
            self.assertEqual(self.client.get("/api/auth/me", headers=headers).json()["login"], "owner")
        first_query = mock_sessions.find_one.await_args_list[0].args[0]
        self.assertEqual(len(first_query["_id"]), 64)
        self.assertIn("$gt", first_query["expires_at"])
