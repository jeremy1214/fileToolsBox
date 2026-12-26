import json
import tempfile
import unittest
import urllib.request
from pathlib import Path

import app as app_module
from tests._http_test_utils import LocalTestServer
from yt_service import YtStatus


class _MockYtService:
    def __init__(self, update_behavior=None):
        self.update_behavior = update_behavior

    def get_status(self):
        return YtStatus(available=True, version="2026.12.12", ffmpeg_available=True, has_cookie=False)

    async def run_download(self, url, mode, output_dir, is_playlist, on_progress=None, cancel_event=None):
        if on_progress:
            on_progress({"status": "downloading", "percent": 50, "speed": "1.2 MB/s", "eta": "00:05", "filename": "demo.mp4"})
        out = Path(output_dir) / "demo.mp4"
        out.write_bytes(b"demo")
        return [out]

    def update_ytdlp(self):
        if self.update_behavior:
            return self.update_behavior()
        return {"ok": True, "version": "2026.12.12", "message": "yt-dlp 已更新至 2026.12.12"}


class TestYtApi(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.mock_svc = _MockYtService()
        cls.srv = LocalTestServer(app_module.create_app(yt_service=cls.mock_svc)).start()

    @classmethod
    def tearDownClass(cls):
        cls.srv.stop()

    def setUp(self):
        self.mock_svc.update_behavior = None

    def test_yt_status_endpoint(self):
        status, data = self.srv.request_json("GET", "/api/yt/status")
        self.assertEqual(status, 200)
        self.assertTrue(data["available"])
        self.assertEqual(data["default_output_dir"], str(Path.home() / "Downloads"))
        self.assertIn("has_cookie", data)

    def test_yt_create_job_validation_errors(self):
        for payload in (
            {"url": ""},
            {"url": "javascript:alert(1)"},
            {"url": "https://youtu.be/dQw4w9WgXcQ", "mode": "bad_mode"},
        ):
            status, _ = self.srv.request_json("POST", "/api/yt/jobs", payload=payload)
            self.assertEqual(status, 400, f"expected 400 for {payload}")

    def test_yt_job_lifecycle_and_sse(self):
        with tempfile.TemporaryDirectory() as td:
            status, created = self.srv.request_json(
                "POST",
                "/api/yt/jobs",
                payload={
                    "url": "https://youtu.be/dQw4w9WgXcQ",
                    "mode": "best_mp4",
                    "is_playlist": False,
                    "output_dir": td,
                },
            )
            self.assertEqual(status, 200)
            job_id = created["job_id"]

            events = []
            with urllib.request.urlopen(f"{self.srv.base_url}/api/yt/jobs/{job_id}/events", timeout=10) as resp:
                for raw_line in resp:
                    line = raw_line.decode("utf-8").strip()
                    if line.startswith("data: "):
                        events.append(json.loads(line[6:]))
            self.assertTrue(events)
            self.assertEqual(events[-1]["status"], "done")
            self.assertEqual(events[-1]["output_names"], ["demo.mp4"])

            status, snap = self.srv.request_json("GET", f"/api/yt/jobs/{job_id}")
            self.assertEqual(status, 200)
            self.assertEqual(snap["status"], "done")

    def test_yt_cancel_unknown_job_returns_404(self):
        status, _ = self.srv.request_json("POST", "/api/yt/jobs/does-not-exist/cancel")
        self.assertEqual(status, 404)

    def test_yt_update_endpoint_and_conflict(self):
        status, data = self.srv.request_json("POST", "/api/yt/update")
        self.assertEqual(status, 200)
        self.assertTrue(data["ok"])

        self.mock_svc.update_behavior = lambda: (_ for _ in ()).throw(RuntimeError("yt-dlp 正在更新中，請稍候"))
        status, _ = self.srv.request_json("POST", "/api/yt/update")
        self.assertEqual(status, 409)


if __name__ == "__main__":
    unittest.main()
