import io
import json
import unittest
import zipfile

import pikepdf
import pymupdf as fitz
from PIL import Image

import app as app_module
from tests._http_test_utils import LocalTestServer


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


class TestPdfApi(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.srv = LocalTestServer(app_module.create_app()).start()

    @classmethod
    def tearDownClass(cls):
        cls.srv.stop()

    def test_inspect_and_merge_pdfs(self):
        pdf1 = _make_sample_pdf(2)
        pdf2 = _make_sample_pdf(2)

        st, _, raw = self.srv.post_multipart(
            "/api/inspect",
            {"include_thumbnails": "true", "max_thumbs": "10"},
            [("file", "a.pdf", pdf1)],
        )
        self.assertEqual(st, 200)
        info = json.loads(raw.decode("utf-8"))
        self.assertEqual(info["page_count"], 2)
        self.assertEqual(len(info["thumbnails"]), 2)
        self.assertFalse(info["needs_password"])

        st, headers, merged_bytes = self.srv.post_multipart(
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

        st, headers, out_pdf = self.srv.post_multipart(
            "/api/split",
            {"mode": "extract", "pages": "1, 3", "output_name": "picked"},
            [("file", "doc.pdf", pdf3)],
        )
        self.assertEqual(st, 200)
        self.assertEqual(headers.get("x-extracted-pages"), "2")
        with fitz.open(stream=out_pdf, filetype="pdf") as doc:
            self.assertEqual(doc.page_count, 2)

        st, headers, out_zip = self.srv.post_multipart(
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

        st, _, raw = self.srv.post_multipart("/api/inspect", {}, [("file", "locked.pdf", enc)])
        self.assertEqual(st, 200)
        self.assertTrue(json.loads(raw.decode("utf-8"))["needs_password"])

        st_bad, _, _ = self.srv.post_multipart(
            "/api/unlock", {"password": "wrong"}, [("file", "locked.pdf", enc)]
        )
        self.assertEqual(st_bad, 400)

        st_ok, _, unlocked_bytes = self.srv.post_multipart(
            "/api/unlock", {"password": "secret42"}, [("file", "locked.pdf", enc)]
        )
        self.assertEqual(st_ok, 200)
        with pikepdf.open(io.BytesIO(unlocked_bytes)) as pdf:
            self.assertFalse(pdf.is_encrypted)

    def test_compress_pdf_returns_valid_pdf_and_headers(self):
        pdf_img = _make_sample_pdf(1, with_image=True)
        st, headers, comp_bytes = self.srv.post_multipart(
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

    def test_images_to_pdf_with_rotation_and_malformed_rotations(self):
        png1 = _make_png(120, 80)
        png2 = _make_png(80, 120)
        st, headers, pdf_bytes = self.srv.post_multipart(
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

        for bad in ("null", "{}", '["bad"]', "[true]", "{not-json"):
            st_bad, _, _ = self.srv.post_multipart(
                "/api/images-to-pdf",
                {"rotations": bad},
                [("files", "p1.png", png1)],
            )
            self.assertEqual(st_bad, 400, f"expected 400 for rotations={bad!r}")


if __name__ == "__main__":
    unittest.main()
