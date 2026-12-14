import asyncio
import json
import socket
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path

import uvicorn

import app as app_module
import create_shortcut
from convert_jobs import ConvertJobManager
from tests.test_convert_jobs import FakeFileeService, FakeUpload


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class TestLocalOriginMiddleware(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.port = _free_port()
        cls.base_url = f"http://127.0.0.1:{cls.port}"
        config = uvicorn.Config(app_module.app, host="127.0.0.1", port=cls.port, log_level="error")
        cls.server = uvicorn.Server(config)
        cls.thread = threading.Thread(target=cls.server.run, daemon=True)
        cls.thread.start()
        for _ in range(50):
            try:
                with urllib.request.urlopen(f"{cls.base_url}/api/health", timeout=1) as r:
                    if r.status == 200:
                        break
            except Exception:
                time.sleep(0.1)

    @classmethod
    def tearDownClass(cls):
        cls.server.should_exit = True
        cls.thread.join(timeout=5)

    def _raw_request(self, method: str, path: str, headers=None, body=None) -> int:
        req = urllib.request.Request(
            f"{self.base_url}{path}",
            data=body,
            headers=headers or {},
            method=method,
        )
        try:
            with urllib.request.urlopen(req, timeout=5) as resp:
                return resp.status
        except urllib.error.HTTPError as e:
            return e.code

    def test_rejects_non_local_host_header(self):
        status = self._raw_request("GET", "/api/health", headers={"Host": "evil.example:8765"})
        self.assertEqual(status, 403)

    def test_rejects_cross_origin_post(self):
        payload = json.dumps({"path": "Z:\\missing"}).encode("utf-8")
        status = self._raw_request(
            "POST",
            "/api/open-folder",
            headers={"Content-Type": "application/json", "Origin": "https://evil.example"},
            body=payload,
        )
        self.assertEqual(status, 403)

    def test_allows_local_origin_post_and_local_get(self):
        self.assertEqual(self._raw_request("GET", "/api/health"), 200)
        payload = json.dumps({"path": "Z:\\definitely_missing_dir"}).encode("utf-8")
        status = self._raw_request(
            "POST",
            "/api/open-folder",
            headers={"Content-Type": "application/json", "Origin": self.base_url},
            body=payload,
        )
        self.assertEqual(status, 400)


class TestConvertJobShutdown(unittest.IsolatedAsyncioTestCase):
    async def test_shutdown_cancels_running_jobs_and_cleans_dirs(self):
        with tempfile.TemporaryDirectory() as td:
            temp_root = Path(td) / "tmp"
            mgr = ConvertJobManager(FakeFileeService(delay=2.0), temp_root=temp_root)
            snap = await mgr.create_job([FakeUpload("slow.mov", b"data")], "mp4", "download")
            await asyncio.sleep(0.05)
            await mgr.shutdown()
            self.assertFalse((temp_root / snap["job_id"]).exists())


class TestCreateShortcut(unittest.TestCase):
    def test_build_shortcut_ps_script_escapes_single_quotes_and_targets_start_bat(self):
        base = Path(r"C:\Users\O'Brien\FilesTools")
        script = create_shortcut.build_shortcut_ps_script(base, base / "start.bat", base / "app.ico")
        self.assertIn("O''Brien", script)
        self.assertIn("start.bat", script)
        self.assertIn("UTF8", script)
        self.assertEqual(create_shortcut.TARGET_BAT.name, "start.bat")


if __name__ == "__main__":
    unittest.main()
