import json
import tempfile
import time
import unittest
import urllib.request
from pathlib import Path

import app as app_module
from filee_service import FileeStatus
from tests._http_test_utils import LocalTestServer, multipart_body


class _MockFilee:
    def get_status(self):
        return FileeStatus(installed=True, executable="mock-filee", source="portable", version="1.0.0")

    async def run_convert(self, input_path, target_ext, output_dir, quality=None, on_progress=None, cancel_event=None):
        out = output_dir / f"{input_path.stem}.{target_ext}"
        out.write_bytes(b"ok:" + input_path.read_bytes())
        return [out]


class TestConvertApi(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._td = tempfile.TemporaryDirectory()
        cls.srv = LocalTestServer(
            app_module.create_app(filee_service=_MockFilee(), temp_root=Path(cls._td.name) / "jobs")
        ).start()

    @classmethod
    def tearDownClass(cls):
        cls.srv.stop()
        cls._td.cleanup()

    def test_existing_health_and_pdf_merge_validation(self):
        status, data = self.srv.request_json("GET", "/api/health")
        self.assertEqual(status, 200)
        self.assertEqual(data["status"], "ok")

        body, ctype = multipart_body({}, [("files", "only_one.pdf", b"%PDF-1.4")])
        status, _ = self.srv.request_json("POST", "/api/merge", body=body, headers={"Content-Type": ctype})
        self.assertEqual(status, 400)

    def test_filee_status_endpoint(self):
        status, data = self.srv.request_json("GET", "/api/filee/status")
        self.assertEqual(status, 200)
        self.assertIn("installed", data)
        self.assertIn("default_output_dir", data)

    def test_open_folder_rejects_invalid_path(self):
        status, _ = self.srv.request_json(
            "POST", "/api/open-folder", payload={"path": "Z:\\definitely_nonexistent_dir_12345"}
        )
        self.assertEqual(status, 400)

    def test_convert_job_rejects_file_as_output_dir(self):
        with tempfile.TemporaryDirectory() as td:
            f = Path(td) / "file.txt"
            f.write_text("x", encoding="utf-8")
            body, ctype = multipart_body(
                {"target_ext": "mp4", "output_mode": "local_folder", "output_dir": str(f)},
                [("files", "demo.mov", b"12345")],
            )
            status, _ = self.srv.request_json("POST", "/api/convert/jobs", body=body, headers={"Content-Type": ctype})
            self.assertEqual(status, 400)

    def test_convert_job_end_to_end_download(self):
        body, ctype = multipart_body(
            {"target_ext": "mp4", "output_mode": "download"},
            [("files", "clip.mov", b"hello")],
        )
        status, job = self.srv.request_json("POST", "/api/convert/jobs", body=body, headers={"Content-Type": ctype})
        self.assertEqual(status, 200)
        job_id = job["job_id"]

        for _ in range(40):
            st, cur = self.srv.request_json("GET", f"/api/convert/jobs/{job_id}")
            self.assertEqual(st, 200)
            if cur["status"] in ("done", "partial", "failed", "cancelled"):
                break
            time.sleep(0.05)

        self.assertEqual(cur["status"], "done")
        with urllib.request.urlopen(f"{self.srv.base_url}/api/convert/jobs/{job_id}/download", timeout=10) as dl:
            self.assertEqual(dl.status, 200)
            self.assertEqual(dl.read(), b"ok:hello")
        with urllib.request.urlopen(f"{self.srv.base_url}/api/convert/jobs/{job_id}/download", timeout=10) as dl2:
            self.assertEqual(dl2.status, 200)
            self.assertEqual(dl2.read(), b"ok:hello")


if __name__ == "__main__":
    unittest.main()
