import io
import json
import socket
import threading
import time
import unittest
import urllib.error
import urllib.request
import zipfile

import pikepdf
import pymupdf as fitz
import uvicorn
from PIL import Image

import app as app_module
from tests.test_convert_api import _multipart_body


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _make_sample_pdf(num_pages: int = 2, with_image: bool = False) -> bytes:
    with fitz.open() as doc:
        for i in range(num_pages):
            page = doc.new_page(width=400, height=400)
            page.insert_text((50, 50), f"Page {i + 1}")
            if with_image:
                img = Image.new("RGB", (600, 600), color=(40 + i * 30, 120, 200))
                buf = io.BytesIO()
                img.save(buf, format="PNG")
                page.insert_image(fitz.Rect(20, 80, 380, 380), stream=buf.getvalue())
        return doc.tobytes()


def _make_encrypted_pdf(user_pwd: str) -> bytes:
    raw = _make_sample_pdf(1)
    out = io.BytesIO()
    with pikepdf.open(io.BytesIO(raw)) as pdf:
        pdf.save(out, encryption=pikepdf.Encryption(user=user_pwd, owner="owner123"))
    return out.getvalue()


def _make_png(width: int = 120, height: int = 80, color=(200, 80, 80)) -> bytes:
    img = Image.new("RGB", (width, height), color=color)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


class TestParsePageRanges(unittest.TestCase):
    def test_valid_and_invalid_ranges(self):
        self.assertEqual(app_module.parse_page_ranges("1-3, 5", 6), [0, 1, 2, 4])
        self.assertEqual(app_module.parse_page_ranges("3-1，5", 6), [2, 1, 0, 4])
        with self.assertRaises(ValueError):
            app_module.parse_page_ranges("", 5)
        with self.assertRaises(ValueError):
            app_module.parse_page_ranges("0-2", 5)
        with self.assertRaises(ValueError):
            app_module.parse_page_ranges("1-9", 5)
        with self.assertRaises(ValueError):
            app_module.parse_page_ranges("abc", 5)


class TestPdfApi(unittest.TestCase):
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

    def _post_multipart(self, path: str, fields: dict, files: list):
        body, ctype = _multipart_body(fields, files)
        req = urllib.request.Request(
            f"{self.base_url}{path}",
            data=body,
            headers={"Content-Type": ctype},
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=15) as resp:
                return resp.status, {k.lower(): v for k, v in resp.headers.items()}, resp.read()
        except urllib.error.HTTPError as e:
            return e.code, {k.lower(): v for k, v in e.headers.items()}, e.read()

    def test_inspect_and_merge_pdfs(self):
        pdf1 = _make_sample_pdf(2)
        pdf2 = _make_sample_pdf(2)

        st, _, raw = self._post_multipart(
            "/api/inspect",
            {"include_thumbnails": "true", "max_thumbs": "10"},
            [("file", "a.pdf", pdf1)],
        )
        self.assertEqual(st, 200)
        info = json.loads(raw.decode("utf-8"))
        self.assertEqual(info["page_count"], 2)
        self.assertEqual(len(info["thumbnails"]), 2)
        self.assertFalse(info["needs_password"])

        st, headers, merged_bytes = self._post_multipart(
            "/api/merge",
            {"output_name": "combined"},
            [("files", "a.pdf", pdf1), ("files", "b.pdf", pdf2)],
        )
        self.assertEqual(st, 200)
        self.assertEqual(headers.get("x-total-pages"), "4")
        with fitz.open(stream=merged_bytes, filetype="pdf") as out_doc:
            self.assertEqual(out_doc.page_count, 4)

    def test_split_extract_and_each_page_zip(self):
        pdf3 = _make_sample_pdf(3)

        st, headers, out_pdf = self._post_multipart(
            "/api/split",
            {"mode": "extract", "pages": "1, 3", "output_name": "picked"},
            [("file", "doc.pdf", pdf3)],
        )
        self.assertEqual(st, 200)
        self.assertEqual(headers.get("x-extracted-pages"), "2")
        with fitz.open(stream=out_pdf, filetype="pdf") as doc:
            self.assertEqual(doc.page_count, 2)

        st, headers, out_zip = self._post_multipart(
            "/api/split",
            {"mode": "each_page", "pages": "1-2"},
            [("file", "doc.pdf", pdf3)],
        )
        self.assertEqual(st, 200)
        self.assertEqual(headers.get("x-extracted-pages"), "2")
        with zipfile.ZipFile(io.BytesIO(out_zip), "r") as zf:
            self.assertEqual(len(zf.namelist()), 2)

    def test_unlock_user_password(self):
        enc = _make_encrypted_pdf("secret42")

        st, _, raw = self._post_multipart("/api/inspect", {}, [("file", "locked.pdf", enc)])
        self.assertEqual(st, 200)
        self.assertTrue(json.loads(raw.decode("utf-8"))["needs_password"])

        st_bad, _, _ = self._post_multipart(
            "/api/unlock", {"password": "wrong"}, [("file", "locked.pdf", enc)]
        )
        self.assertEqual(st_bad, 400)

        st_ok, _, unlocked_bytes = self._post_multipart(
            "/api/unlock", {"password": "secret42"}, [("file", "locked.pdf", enc)]
        )
        self.assertEqual(st_ok, 200)
        with pikepdf.open(io.BytesIO(unlocked_bytes)) as pdf:
            self.assertFalse(pdf.is_encrypted)

    def test_compress_pdf_returns_valid_pdf_and_headers(self):
        pdf_img = _make_sample_pdf(1, with_image=True)
        st, headers, comp_bytes = self._post_multipart(
            "/api/compress",
            {"level": "balanced"},
            [("file", "heavy.pdf", pdf_img)],
        )
        self.assertEqual(st, 200)
        self.assertIn("x-original-size", headers)
        self.assertIn("x-compressed-size", headers)
        self.assertIn("x-saved-percent", headers)
        with fitz.open(stream=comp_bytes, filetype="pdf") as doc:
            self.assertEqual(doc.page_count, 1)

    def test_images_to_pdf_with_rotation(self):
        png1 = _make_png(120, 80)
        png2 = _make_png(80, 120)
        st, headers, pdf_bytes = self._post_multipart(
            "/api/images-to-pdf",
            {
                "page_size": "a4",
                "orientation": "auto",
                "margin": "small",
                "rotations": "[90, 0]",
                "output_name": "album",
            },
            [("files", "p1.png", png1), ("files", "p2.png", png2)],
        )
        self.assertEqual(st, 200)
        self.assertEqual(headers.get("x-total-pages"), "2")
        with fitz.open(stream=pdf_bytes, filetype="pdf") as doc:
            self.assertEqual(doc.page_count, 2)


if __name__ == "__main__":
    unittest.main()
