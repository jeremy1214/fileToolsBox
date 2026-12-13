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


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _multipart_body(fields: dict, files: list[tuple[str, str, bytes]]) -> tuple[bytes, str]:
    boundary = "----FileToolsTestBoundary7MA4YWxkTrZu0gW"
    lines: list[bytes] = []
    for k, v in fields.items():
        lines.append(f"--{boundary}\r\n".encode())
        lines.append(f'Content-Disposition: form-data; name="{k}"\r\n\r\n'.encode())
        lines.append(f"{v}\r\n".encode())
    for field_name, filename, content in files:
        lines.append(f"--{boundary}\r\n".encode())
        lines.append(
            f'Content-Disposition: form-data; name="{field_name}"; filename="{filename}"\r\n'.encode()
        )
        lines.append(b"Content-Type: application/octet-stream\r\n\r\n")
        lines.append(content + b"\r\n")
    lines.append(f"--{boundary}--\r\n".encode())
    return b"".join(lines), f"multipart/form-data; boundary={boundary}"


class _MockFilee:
    async def run_convert(self, input_path, target_ext, output_dir, quality=None, on_progress=None, cancel_event=None):
        out = output_dir / f"{input_path.stem}.{target_ext}"
        out.write_bytes(b"ok:" + input_path.read_bytes())
        return [out]


class TestConvertApi(unittest.TestCase):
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

    def _request_json(self, method: str, path: str, body=None, headers=None):
        req = urllib.request.Request(
            f"{self.base_url}{path}",
            data=body,
            headers=headers or {},
            method=method,
        )
        try:
            with urllib.request.urlopen(req, timeout=10) as resp:
                return resp.status, json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            raw = e.read().decode("utf-8", errors="replace")
            try:
                return e.code, json.loads(raw)
            except Exception:
                return e.code, {"raw": raw}

    def test_existing_health_and_pdf_merge_validation(self):
        status, data = self._request_json("GET", "/api/health")
        self.assertEqual(status, 200)
        self.assertEqual(data["status"], "ok")

        body, ctype = _multipart_body({}, [("files", "only_one.pdf", b"%PDF-1.4")])
        status, data = self._request_json("POST", "/api/merge", body=body, headers={"Content-Type": ctype})
        self.assertEqual(status, 400)

    def test_filee_status_endpoint(self):
        status, data = self._request_json("GET", "/api/filee/status")
        self.assertEqual(status, 200)
        self.assertIn("installed", data)
        self.assertIn("default_output_dir", data)

    def test_open_folder_rejects_invalid_path(self):
        payload = json.dumps({"path": "Z:\\definitely_nonexistent_dir_12345"}).encode("utf-8")
        status, _ = self._request_json(
            "POST",
            "/api/open-folder",
            body=payload,
            headers={"Content-Type": "application/json"},
        )
        self.assertEqual(status, 400)

    def test_convert_job_rejects_file_as_output_dir(self):
        with tempfile.TemporaryDirectory() as td:
            f = Path(td) / "file.txt"
            f.write_text("x", encoding="utf-8")
            body, ctype = _multipart_body(
                {"target_ext": "mp4", "output_mode": "local_folder", "output_dir": str(f)},
                [("files", "demo.mov", b"12345")],
            )
            status, _ = self._request_json(
                "POST", "/api/convert/jobs", body=body, headers={"Content-Type": ctype}
            )
            self.assertEqual(status, 400)

    def test_convert_job_end_to_end_download(self):
        orig_svc = app_module.convert_manager.filee_service
        app_module.convert_manager.filee_service = _MockFilee()
        try:
            body, ctype = _multipart_body(
                {"target_ext": "mp4", "output_mode": "download"},
                [("files", "clip.mov", b"hello")],
            )
            status, job = self._request_json(
                "POST", "/api/convert/jobs", body=body, headers={"Content-Type": ctype}
            )
            self.assertEqual(status, 200)
            job_id = job["job_id"]

            for _ in range(40):
                st, cur = self._request_json("GET", f"/api/convert/jobs/{job_id}")
                self.assertEqual(st, 200)
                if cur["status"] in ("done", "partial", "failed", "cancelled"):
                    break
                time.sleep(0.05)

            self.assertEqual(cur["status"], "done")
            with urllib.request.urlopen(f"{self.base_url}/api/convert/jobs/{job_id}/download", timeout=10) as dl:
                self.assertEqual(dl.status, 200)
                self.assertEqual(dl.read(), b"ok:hello")
            # Second download (retry or re-click) must still succeed instead of 400 JSON
            with urllib.request.urlopen(f"{self.base_url}/api/convert/jobs/{job_id}/download", timeout=10) as dl2:
                self.assertEqual(dl2.status, 200)
                self.assertEqual(dl2.read(), b"ok:hello")
        finally:
            app_module.convert_manager.filee_service = orig_svc


if __name__ == "__main__":
    unittest.main()
