"""Opt-in smoke test for the chart tool in a real read-only Docker sandbox."""

import os
import unittest
from importlib import import_module
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from uuid import uuid4


@unittest.skipUnless(os.getenv("ERP_TEST_CHART_SANDBOX") == "1", "requires local Docker")
class ChartSandboxTest(unittest.TestCase):
    def test_upload_and_render_under_seccomp(self):
        from src.agent.backends.sandbox_setup import SandboxConfig, create_secure_sandbox
        from src.agent.tools import chart_generator

        sandbox = create_secure_sandbox(
            SandboxConfig(
                image="erp-agent-chart-sandbox:local",
                name=f"erp-chart-test-{uuid4().hex[:12]}",
                network_mode="none",
                runtimes=[],
            )
        )
        try:
            host_config = sandbox._container.attrs["HostConfig"]
            self.assertTrue(host_config["ReadonlyRootfs"])
            self.assertTrue(any(opt.startswith("seccomp=") for opt in host_config["SecurityOpt"]))
            self.assertIn("noexec", host_config["Tmpfs"]["/workspace"])

            probe = "/workspace/new-output/probe.py"
            with patch.object(sandbox._container, "put_archive", wraps=sandbox._container.put_archive) as archive:
                upload, = sandbox.upload_files([(probe, b"print('SCRIPT_OK')\n")])
                archive.assert_not_called()
            self.assertIsNone(upload.error)
            script = sandbox.execute(f"python {probe}")
            self.assertEqual(script.exit_code, 0, script.output)
            self.assertIn("SCRIPT_OK", script.output)

            with patch.object(chart_generator, "get_sandbox", return_value=sandbox):
                result = chart_generator.generate_chart.invoke(
                    {"chart_type": "bar", "data": '[{"label":"A","value":3}]', "title": "test"}
                )
            self.assertIn("图表已生成", result)
            png = result.split("沙箱路径: ", 1)[1].splitlines()[0]
            expected = sandbox.read_file_bytes(png)
            self.assertTrue(expected.startswith(b"\x89PNG\r\n\x1a\n"))

            from src.agent.backends.sandbox_holder import bind_sandbox, reset_sandbox, set_sandbox

            download = import_module("src.agent.tools.download_sandbox_file")
            user_id = f"chart-test-{uuid4().hex}"
            set_sandbox(sandbox, user_id)
            token = bind_sandbox(user_id)
            try:
                filename = "火花塞单价对比.png"
                with TemporaryDirectory() as directory, patch.object(download, "DOWNLOAD_DIR", Path(directory)):
                    result = download.download_sandbox_file.invoke({"remote_path": png, "filename": filename})
                    self.assertIn("/api/download/%", result)
                    self.assertEqual((download.download_directory("default_user", Path(directory)) / filename).read_bytes(), expected)
                listing = download.list_sandbox_files.invoke({"path": "/workspace/charts"})
                self.assertIn(png.rsplit("/", 1)[1], listing)
            finally:
                reset_sandbox(token)
                set_sandbox(None, user_id)
        finally:
            sandbox.destroy_container()
