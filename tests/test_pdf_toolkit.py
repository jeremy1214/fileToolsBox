import io
import unittest
import zipfile

import pikepdf
import pymupdf as fitz
from PIL import Image

import pdf_toolkit
from pdf_toolkit import PdfInputError


def _make_pdf(num_pages: int = 2, with_image: bool = False) -> bytes:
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


def _make_encrypted_pdf(*, user: str = "", owner: str = "owner123") -> bytes:
    raw = _make_pdf(1)
    out = io.BytesIO()
    with pikepdf.open(io.BytesIO(raw)) as pdf:
        pdf.save(out, encryption=pikepdf.Encryption(user=user, owner=owner))
    return out.getvalue()


def _make_png(width: int = 120, height: int = 80, color=(200, 80, 80)) -> bytes:
    img = Image.new("RGB", (width, height), color=color)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


class TestPdfToolkit(unittest.TestCase):
    def test_parse_page_ranges_valid_and_invalid(self):
        self.assertEqual(pdf_toolkit.parse_page_ranges("1-3, 5", 6), [0, 1, 2, 4])
        self.assertEqual(pdf_toolkit.parse_page_ranges("3-1，5", 6), [2, 1, 0, 4])
        for bad in ("", "   ", "0-2", "1-9", "abc"):
            with self.assertRaises(PdfInputError, msg=bad):
                pdf_toolkit.parse_page_ranges(bad, 5)

    def test_inspect_pdf_plain_owner_locked_and_user_locked(self):
        with self.assertRaises(PdfInputError):
            pdf_toolkit.inspect_pdf(b"", "empty.pdf")

        plain = _make_pdf(3)
        info = pdf_toolkit.inspect_pdf(plain, "a.pdf", include_thumbnails=True, max_thumbs=2)
        self.assertEqual(info["page_count"], 3)
        self.assertEqual(len(info["thumbnails"]), 2)
        self.assertTrue(info["thumbnails_truncated"])
        self.assertFalse(info["is_encrypted"])

        owner_only = _make_encrypted_pdf(user="", owner="secret_owner")
        owner_info = pdf_toolkit.inspect_pdf(owner_only, "owner.pdf")
        self.assertTrue(owner_info["is_encrypted"])
        self.assertFalse(owner_info["needs_password"])
        self.assertTrue(owner_info["can_unlock_without_password"])

        user_locked = _make_encrypted_pdf(user="open42", owner="secret_owner")
        locked_info = pdf_toolkit.inspect_pdf(user_locked, "locked.pdf")
        self.assertTrue(locked_info["needs_password"])
        self.assertFalse(locked_info["can_unlock_without_password"])

        bad_pw = pdf_toolkit.inspect_pdf(user_locked, "locked.pdf", password="wrong")
        self.assertTrue(bad_pw.get("password_invalid"))
        self.assertTrue(bad_pw["needs_password"])

        good_pw = pdf_toolkit.inspect_pdf(user_locked, "locked.pdf", password="open42")
        self.assertFalse(good_pw["needs_password"])
        self.assertEqual(good_pw["page_count"], 1)

    def test_merge_pdfs_and_validation(self):
        pdf1 = _make_pdf(2)
        pdf2 = _make_pdf(2)
        res = pdf_toolkit.merge_pdfs([("a.pdf", pdf1), ("b.pdf", pdf2)], output_name="combined")
        self.assertEqual(res.filename, "combined.pdf")
        self.assertEqual(res.total_pages, 4)
        with fitz.open(stream=res.data, filetype="pdf") as doc:
            self.assertEqual(doc.page_count, 4)

        with self.assertRaises(PdfInputError):
            pdf_toolkit.merge_pdfs([("only.pdf", pdf1)])
        with self.assertRaises(PdfInputError):
            pdf_toolkit.merge_pdfs([("a.pdf", pdf1), ("locked.pdf", _make_encrypted_pdf(user="pw"))])

    def test_split_pdf_extract_and_each_page_zip(self):
        pdf3 = _make_pdf(3)
        ext = pdf_toolkit.split_pdf(pdf3, "doc.pdf", mode="extract", pages="1, 3", output_name="picked")
        self.assertEqual(ext.media_type, "application/pdf")
        self.assertEqual(ext.filename, "picked.pdf")
        self.assertEqual(ext.extracted_pages, 2)
        with fitz.open(stream=ext.data, filetype="pdf") as doc:
            self.assertEqual(doc.page_count, 2)

        zipped = pdf_toolkit.split_pdf(pdf3, "doc.pdf", mode="each_page", pages="1-2", output_name="pages.zip")
        self.assertEqual(zipped.media_type, "application/zip")
        self.assertEqual(zipped.filename, "pages.zip")
        self.assertEqual(zipped.extracted_pages, 2)
        with zipfile.ZipFile(io.BytesIO(zipped.data), "r") as zf:
            self.assertEqual(len(zf.namelist()), 2)

        with self.assertRaises(PdfInputError):
            pdf_toolkit.split_pdf(b"", "empty.pdf", mode="extract", pages="1")

    def test_unlock_pdf_owner_and_user_password(self):
        owner_only = _make_encrypted_pdf(user="", owner="secret")
        unlocked_owner = pdf_toolkit.unlock_pdf(owner_only, "perm.pdf", password="")
        self.assertEqual(unlocked_owner.filename, "perm_已解密.pdf")
        with pikepdf.open(io.BytesIO(unlocked_owner.data)) as pdf:
            self.assertFalse(pdf.is_encrypted)

        user_locked = _make_encrypted_pdf(user="secret42", owner="owner")
        with self.assertRaises(PdfInputError):
            pdf_toolkit.unlock_pdf(user_locked, "locked.pdf", password="")
        with self.assertRaises(PdfInputError):
            pdf_toolkit.unlock_pdf(user_locked, "locked.pdf", password="wrong")
        unlocked = pdf_toolkit.unlock_pdf(user_locked, "locked.pdf", password="secret42")
        with pikepdf.open(io.BytesIO(unlocked.data)) as pdf:
            self.assertFalse(pdf.is_encrypted)

    def test_compress_pdf_levels_and_empty_guard(self):
        with self.assertRaises(PdfInputError):
            pdf_toolkit.compress_pdf(b"", "empty.pdf", level="balanced")

        pdf_img = _make_pdf(1, with_image=True)
        for level in ("light", "balanced", "extreme"):
            res = pdf_toolkit.compress_pdf(pdf_img, "heavy.pdf", level=level)
            self.assertEqual(res.filename, "heavy_壓縮.pdf")
            self.assertLessEqual(res.compressed_size, res.original_size)
            with fitz.open(stream=res.data, filetype="pdf") as doc:
                self.assertEqual(doc.page_count, 1)

    def test_images_to_pdf_rotations_and_invalid_rotations(self):
        png1 = _make_png(120, 80)
        png2 = _make_png(80, 120)
        res = pdf_toolkit.images_to_pdf(
            [("p1.png", png1), ("p2.png", png2)],
            page_size="a4",
            orientation="auto",
            margin="small",
            rotations=[90, 0],
            output_name="album",
        )
        self.assertEqual(res.filename, "album.pdf")
        self.assertEqual(res.total_pages, 2)

        fit_res = pdf_toolkit.images_to_pdf([("p1.png", png1)], page_size="fit", output_name="fit.pdf")
        self.assertEqual(fit_res.total_pages, 1)

        for bad_rot in ("not-a-list", {"a": 1}, ["bad"], [True]):
            with self.assertRaises(PdfInputError, msg=repr(bad_rot)):
                pdf_toolkit.images_to_pdf([("p1.png", png1)], rotations=bad_rot)  # type: ignore[arg-type]


if __name__ == "__main__":
    unittest.main()
