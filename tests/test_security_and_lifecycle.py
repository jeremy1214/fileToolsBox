import asyncio
import json
import tempfile
import unittest
from pathlib import Path

import app as app_module
import create_shortcut
from convert_jobs import ConvertJobManager
from tests._http_test_utils import LocalTestServer
from tests.test_convert_jobs import FakeFileeService, FakeUpload


class TestLocalOriginMiddleware(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.srv = LocalTestServer(app_module.create_app()).start()

    @classmethod
    def tearDownClass(cls):
        cls.srv.stop()

    def test_rejects_non_local_host_header(self):
        status, _, _ = self.srv.raw_request("GET", "/api/health", headers={"Host": "evil.example:8765"})
        self.assertEqual(status, 403)

    def test_rejects_cross_origin_post(self):
        payload = json.dumps({"path": "Z:\\missing"}).encode("utf-8")
        status, _, _ = self.srv.raw_request(
            "POST",
            "/api/open-folder",
            headers={"Content-Type": "application/json", "Origin": "https://evil.example"},
            body=payload,
        )
        self.assertEqual(status, 403)

    def test_rejects_cross_site_sec_fetch_site_without_origin(self):
        payload = json.dumps({"path": "Z:\\missing"}).encode("utf-8")
        status, _, _ = self.srv.raw_request(
            "POST",
            "/api/open-folder",
            headers={"Content-Type": "application/json", "Sec-Fetch-Site": "cross-site"},
            body=payload,
        )
        self.assertEqual(status, 403)

    def test_allows_same_origin_sec_fetch_site(self):
        payload = json.dumps({"path": "Z:\\definitely_missing_dir"}).encode("utf-8")
        status, _, _ = self.srv.raw_request(
            "POST",
            "/api/open-folder",
            headers={"Content-Type": "application/json", "Sec-Fetch-Site": "same-origin"},
            body=payload,
        )
        self.assertEqual(status, 400)

    def test_allows_local_origin_post_and_local_get(self):
        status, _, _ = self.srv.raw_request("GET", "/api/health")
        self.assertEqual(status, 200)
        payload = json.dumps({"path": "Z:\\definitely_missing_dir"}).encode("utf-8")
        status, _, _ = self.srv.raw_request(
            "POST",
            "/api/open-folder",
            headers={"Content-Type": "application/json", "Origin": self.srv.base_url},
            body=payload,
        )
        self.assertEqual(status, 400)

    def test_static_assets_return_no_cache_header(self):
        status, headers, _ = self.srv.raw_request("GET", "/static/utils.js")
        self.assertEqual(status, 200)
        self.assertIn("no-cache", headers.get("cache-control", "").lower())

        idx_status, idx_headers, _ = self.srv.raw_request("GET", "/")
        self.assertEqual(idx_status, 200)
        self.assertIn("no-cache", idx_headers.get("cache-control", "").lower())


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
        self.assertIn("YouTube", script)
        self.assertEqual(create_shortcut.TARGET_BAT.name, "start.bat")


if __name__ == "__main__":
    unittest.main()
