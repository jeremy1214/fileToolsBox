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
from yt_jobs import YtJobManager
from yt_service import YtStatus


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class _MockYtService:
    def __init__(self, update_behavior=None):
        self.update_behavior = update_behavior

    def get_status(self):
        return YtStatus(available=True, version="2026.12.12", ffmpeg_available=True, has_cookie=False)

    def download(self, url, mode, output_dir, is_playlist, on_progress=None, cancel_event=None):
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

    def setUp(self):
        self._orig_svc = app_module.yt_service
        self._orig_mgr = app_module.yt_manager
        self.mock_svc = _MockYtService()
        app_module.yt_service = self.mock_svc
        app_module.yt_manager = YtJobManager(self.mock_svc)

    def tearDown(self):
        app_module.yt_service = self._orig_svc
        app_module.yt_manager = self._orig_mgr

    def _request_json(self, method: str, path: str, payload=None):
        if payload is not None:
            body = json.dumps(payload).encode("utf-8")
            headers = {"Content-Type": "application/json"}
        else:
            body = b"" if method == "POST" else None
            headers = {}
        req = urllib.request.Request(f"{self.base_url}{path}", data=body, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=10) as resp:
                return resp.status, json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            raw = e.read().decode("utf-8", errors="replace")
            try:
                return e.code, json.loads(raw)
            except Exception:
                return e.code, {"raw": raw}

    def test_yt_status_endpoint(self):
        status, data = self._request_json("GET", "/api/yt/status")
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
            status, _ = self._request_json("POST", "/api/yt/jobs", payload)
            self.assertEqual(status, 400, f"expected 400 for {payload}")

    def test_yt_job_lifecycle_and_sse(self):
        with tempfile.TemporaryDirectory() as td:
            status, created = self._request_json(
                "POST",
                "/api/yt/jobs",
                {
                    "url": "https://youtu.be/dQw4w9WgXcQ",
                    "mode": "best_mp4",
                    "is_playlist": False,
                    "output_dir": td,
                },
            )
            self.assertEqual(status, 200)
            job_id = created["job_id"]

            events = []
            with urllib.request.urlopen(f"{self.base_url}/api/yt/jobs/{job_id}/events", timeout=10) as resp:
                for raw_line in resp:
                    line = raw_line.decode("utf-8").strip()
                    if line.startswith("data: "):
                        events.append(json.loads(line[6:]))
            self.assertTrue(events)
            self.assertEqual(events[-1]["status"], "done")
            self.assertEqual(events[-1]["output_names"], ["demo.mp4"])

            status, snap = self._request_json("GET", f"/api/yt/jobs/{job_id}")
            self.assertEqual(status, 200)
            self.assertEqual(snap["status"], "done")

    def test_yt_cancel_unknown_job_returns_404(self):
        status, _ = self._request_json("POST", "/api/yt/jobs/does-not-exist/cancel")
        self.assertEqual(status, 404)

    def test_yt_update_endpoint_and_conflict(self):
        status, data = self._request_json("POST", "/api/yt/update")
        self.assertEqual(status, 200)
        self.assertTrue(data["ok"])

        self.mock_svc.update_behavior = lambda: (_ for _ in ()).throw(RuntimeError("yt-dlp 正在更新中，請稍候"))
        status, _ = self._request_json("POST", "/api/yt/update")
        self.assertEqual(status, 409)


if __name__ == "__main__":
    unittest.main()
