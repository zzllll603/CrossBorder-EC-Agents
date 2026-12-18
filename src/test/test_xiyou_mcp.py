"""Regression checks for optional Xiyou MCP loading and server isolation."""
import asyncio
import os
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from src.agent.tools import mcp_client
from src.agent.subagents.loader import load_subagent_configs, resolve_subagent_tools, get_delegation_context_prompt
from src.agent.subagents.xiyou import prepare_xiyou_subagents, SUPERVISOR_TOOL, EXCLUDED_TOOLS

CONFIG_DIR = Path(__file__).parents[1] / "agent/subagents/ecommerce"


class XiyouMCPTests(unittest.TestCase):
    def tearDown(self):
        mcp_client.invalidate_cache()

    def test_missing_token_does_not_connect(self):
        with patch.dict(os.environ, {"XYDC_MCP_TOKEN": ""}), patch.object(
            mcp_client, "MultiServerMCPClient"
        ) as client:
            self.assertEqual(asyncio.run(mcp_client._load_xydc_tools()), [])
            client.assert_not_called()

    def test_xiyou_failure_preserves_local_tools(self):
        with patch.dict(os.environ, {"XYDC_MCP_TOKEN": "test"}), patch.object(
            mcp_client, "MultiServerMCPClient"
        ) as client, patch.object(
            mcp_client, "_load_operations_tools", new=AsyncMock(return_value=["local"])
        ):
            client.return_value.get_tools = AsyncMock(side_effect=RuntimeError("unavailable"))
            self.assertEqual(asyncio.run(mcp_client.load_mcp_tools(True)), ["local"])

    def test_sync_path_includes_xiyou_with_local_cache(self):
        mcp_client._cached_tools = ["local"]
        mcp_client._cache_time = mcp_client.time.time()
        with patch.object(mcp_client, "_load_xydc_tools", new=AsyncMock(return_value=["xiyou"])):
            self.assertEqual(mcp_client.load_mcp_tools_sync(), ["local", "xiyou"])


class XiyouAllocationTests(unittest.TestCase):
    def setUp(self):
        self.configs = load_subagent_configs(CONFIG_DIR)
        self.names = {name for c in self.configs for name in c["tools"] if name.startswith("xydc_")}

    def test_roles_receive_only_declared_tools(self):
        tools = [SimpleNamespace(name=name) for name in self.names | {
            SUPERVISOR_TOOL, *EXCLUDED_TOOLS, "xydc_future_unreviewed_tool"}]
        configs = prepare_xiyou_subagents(self.configs, tools)
        specs = resolve_subagent_tools(configs, tools)
        by_role = {c["name"]: {t.name for t in c["tools"]} for c in specs}
        expected = {
            "competitor": "xydc_get_asin_info",
            "keyword": "xydc_get_asin_keywords",
            "advertising": "xydc_get_parent_asin_ad_campaigns",
            "review-analyst": "xydc_get_category_review_analysis",
            "market-insight": "xydc_generate_category_insight_resource",
        }
        for role, tool in expected.items():
            self.assertIn(tool, by_role[role])
        self.assertNotIn("xiyou", by_role)
        for config in configs:
            declared = {name for name in config["tools"] if name.startswith("xydc_")}
            self.assertEqual(by_role[config["name"]], declared)
            self.assertTrue(by_role[config["name"]].isdisjoint(EXCLUDED_TOOLS | {SUPERVISOR_TOOL}))
        for role in ["listing", "business", "inventory", "profit"]:
            self.assertFalse(by_role[role])
        for role, names in by_role.items():
            if role != "market-insight":
                self.assertNotIn("xydc_generate_category_insight_resource", names)

    def test_missing_remote_tool_cannot_expand_to_other_permissions(self):
        configs = [{"name": "test", "description": "test", "system_prompt": "test",
                    "tools": ["xydc_get_asin_info"]}]
        lookalike = SimpleNamespace(name="xydc_get_asin_info_trends")
        self.assertFalse(resolve_subagent_tools(configs, [lookalike])[0]["tools"])

    def test_local_pattern_cannot_grant_xiyou_tools(self):
        config = {"name": "listing", "description": "test", "system_prompt": "test",
                  "tools": ["search_product"]}
        remote = SimpleNamespace(name="xydc_search_products")
        self.assertFalse(resolve_subagent_tools([config], [remote])[0]["tools"])

    def test_unavailable_service_preserves_existing_roles_and_local_tools(self):
        configs = prepare_xiyou_subagents(self.configs, [])
        self.assertNotIn("market-insight", {c["name"] for c in configs})
        for config in configs:
            self.assertFalse(any(n.startswith("xydc_") for n in config["tools"]))
        competitor = next(c for c in configs if c["name"] == "competitor")
        self.assertIn("search_competitors", competitor["tools"])
        # Preparing a request must not mutate the catalog for later requests.
        self.assertIn("xydc_get_asin_info", next(c for c in self.configs if c["name"] == "competitor")["tools"])

    def test_shared_context_contains_original_task_and_resource_dependency(self):
        tools = [SimpleNamespace(name=name) for name in self.names]
        configs = prepare_xiyou_subagents(self.configs, tools)
        prompt = get_delegation_context_prompt(configs)
        for name in ["competitor", "keyword", "advertising", "review-analyst", "market-insight"]:
            config = next(c for c in configs if c["name"] == name)
            self.assertIn("intent_summary", config["system_prompt"])
            fields = {f["field"] for f in config["context_protocol"]["input_context"]}
            self.assertTrue({"user_task", "source", "scope", "resource_context"} <= fields)
            self.assertIn(name, prompt)


if __name__ == "__main__":
    unittest.main()
