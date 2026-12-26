import base64
import io
import re
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any, List, Optional

import pikepdf
import pymupdf as fitz
from PIL import Image, ImageOps


class PdfError(ValueError):
    """Base domain error for PDF operations."""


class PdfInputError(PdfError):
    """Invalid, empty, encrypted, or unreadable user input."""


class PdfProcessingError(PdfError):
    """Unexpected failure while transforming a valid PDF or image."""


@dataclass(frozen=True)
class PdfMergeResult:
    data: bytes
    filename: str
    total_pages: int


@dataclass(frozen=True)
class PdfSplitResult:
    data: bytes
    filename: str
    media_type: str
    extracted_pages: int


@dataclass(frozen=True)
class PdfUnlockResult:
    data: bytes
    filename: str


@dataclass(frozen=True)
class PdfCompressResult:
    data: bytes
    filename: str
    original_size: int
    compressed_size: int
    saved_percent: float


@dataclass(frozen=True)
class ImagesToPdfResult:
    data: bytes
    filename: str
    total_pages: int


def parse_page_ranges(range_str: str, total_pages: int) -> List[int]:
    """Parse 1-based page range string like '1-3, 5, 8-10' into 0-based indices."""
    if not range_str or not range_str.strip():
        raise PdfInputError("請至少選擇或輸入一個頁碼")
    pages: List[int] = []
    seen = set()
    parts = [p.strip() for p in re.split(r"[,，\s]+", range_str.strip()) if p.strip()]
    for part in parts:
        if "-" in part:
            bounds = part.split("-", 1)
            try:
                start = int(bounds[0].strip())
                end = int(bounds[1].strip())
            except ValueError as exc:
                raise PdfInputError(f"無效的頁碼範圍：{part}") from exc
            if start < 1 or end < 1 or start > total_pages or end > total_pages:
                raise PdfInputError(f"頁碼範圍超出總頁數（1-{total_pages}）：{part}")
            step = 1 if start <= end else -1
            for p in range(start, end + step, step):
                idx = p - 1
                if idx not in seen:
                    seen.add(idx)
                    pages.append(idx)
        else:
            try:
                p = int(part)
            except ValueError as exc:
                raise PdfInputError(f"無效的頁碼：{part}") from exc
            if p < 1 or p > total_pages:
                raise PdfInputError(f"頁碼超出總頁數（1-{total_pages}）：{p}")
            idx = p - 1
            if idx not in seen:
                seen.add(idx)
                pages.append(idx)
    if not pages:
        raise PdfInputError("請至少選擇一頁")
    return pages


def _render_page_thumbnail_b64(doc: fitz.Document, page_index: int, max_width: int = 220) -> str:
    page = doc[page_index]
    rect = page.rect
    scale = min(max_width / max(rect.width, 1), 1.5)
    pix = page.get_pixmap(matrix=fitz.Matrix(scale, scale), alpha=False)
    jpg_bytes = pix.tobytes("jpeg", jpg_quality=75)
    return "data:image/jpeg;base64," + base64.b64encode(jpg_bytes).decode("ascii")


def _ensure_pdf_ext(name: str, default: str) -> str:
    clean = (name or "").strip() or default
    return clean if clean.lower().endswith(".pdf") else f"{clean}.pdf"


def inspect_pdf(
    data: bytes,
    filename: Optional[str] = None,
    include_thumbnails: bool = False,
    max_thumbs: int = 80,
    password: Optional[str] = None,
) -> dict[str, Any]:
    if not data:
        raise PdfInputError("檔案是空的")

    size = len(data)
    needs_password = False
    is_encrypted = False
    can_unlock_without_password = False

    # pikepdf distinguishes user password (required to open) vs owner password (restrictions only)
    try:
        with pikepdf.open(io.BytesIO(data)) as pdf:
            is_encrypted = pdf.is_encrypted
            can_unlock_without_password = is_encrypted
    except pikepdf.PasswordError:
        is_encrypted = True
        needs_password = True
        if password:
            try:
                with pikepdf.open(io.BytesIO(data), password=password):
                    needs_password = False
            except pikepdf.PasswordError:
                return {
                    "filename": filename,
                    "size": size,
                    "is_encrypted": True,
                    "needs_password": True,
                    "can_unlock_without_password": False,
                    "password_invalid": True,
                    "page_count": 0,
                    "thumbnail": None,
                    "thumbnails": [],
                }
    except Exception as exc:
        raise PdfInputError(f"無法讀取 PDF 檔案：{exc}") from exc

    if needs_password:
        return {
            "filename": filename,
            "size": size,
            "is_encrypted": True,
            "needs_password": True,
            "can_unlock_without_password": False,
            "page_count": 0,
            "thumbnail": None,
            "thumbnails": [],
        }

    try:
        with fitz.open(stream=data, filetype="pdf") as doc:
            if doc.needs_pass and password:
                doc.authenticate(password)
            page_count = doc.page_count
            first_thumb = _render_page_thumbnail_b64(doc, 0, max_width=180) if page_count > 0 else None
            thumbnails = [
                {"page": i + 1, "thumb": _render_page_thumbnail_b64(doc, i, max_width=220)}
                for i in range(min(page_count, max_thumbs) if include_thumbnails else 0)
            ]
    except Exception as exc:
        raise PdfInputError(f"解析 PDF 失敗：{exc}") from exc

    return {
        "filename": filename,
        "size": size,
        "is_encrypted": is_encrypted,
        "needs_password": False,
        "can_unlock_without_password": can_unlock_without_password,
        "page_count": page_count,
        "thumbnail": first_thumb,
        "thumbnails": thumbnails,
        "thumbnails_truncated": include_thumbnails and page_count > max_thumbs,
    }


def merge_pdfs(
    files: List[tuple[str, bytes]],
    output_name: str = "merged.pdf",
) -> PdfMergeResult:
    if len(files) < 2:
        raise PdfInputError("請至少選擇 2 個 PDF 檔案進行合併")

    total_pages = 0
    try:
        with fitz.open() as merged:
            for filename, data in files:
                if not data:
                    continue
                try:
                    src = fitz.open(stream=data, filetype="pdf")
                except Exception as exc:
                    raise PdfInputError(f"無法開啟「{filename}」：{exc}") from exc
                with src:
                    if src.needs_pass:
                        raise PdfInputError(
                            f"「{filename}」已加密，請先使用「解密碼」功能解除密碼再合併"
                        )
                    merged.insert_pdf(src)
                    total_pages += src.page_count

            out_buf = io.BytesIO()
            merged.save(out_buf, garbage=3, deflate=True)
            out_bytes = out_buf.getvalue()
    except PdfError:
        raise
    except Exception as exc:
        raise PdfProcessingError(f"合併過程發生錯誤：{exc}") from exc

    return PdfMergeResult(
        data=out_bytes,
        filename=_ensure_pdf_ext(output_name, "merged.pdf"),
        total_pages=total_pages,
    )


def split_pdf(
    data: bytes,
    filename: str = "document.pdf",
    mode: str = "extract",
    pages: str = "",
    output_name: str = "",
) -> PdfSplitResult:
    if not data:
        raise PdfInputError("檔案是空的")

    try:
        src = fitz.open(stream=data, filetype="pdf")
    except Exception as exc:
        raise PdfInputError(f"無法開啟 PDF：{exc}") from exc

    stem = Path(filename or "document.pdf").stem
    try:
        with src:
            if src.needs_pass:
                raise PdfInputError("此 PDF 已加密，請先解除密碼")
            total = src.page_count
            if mode == "each_page":
                target_indices = (
                    parse_page_ranges(pages, total) if pages.strip() else list(range(total))
                )
                zip_buf = io.BytesIO()
                with zipfile.ZipFile(zip_buf, "w", zipfile.ZIP_DEFLATED) as zf:
                    pad = max(2, len(str(total)))
                    for idx in target_indices:
                        with fitz.open() as single:
                            single.insert_pdf(src, from_page=idx, to_page=idx)
                            pdf_bytes = single.tobytes(garbage=3, deflate=True)
                        zf.writestr(f"{stem}_page_{idx + 1:0{pad}d}.pdf", pdf_bytes)
                zip_name = (output_name.strip() or f"{stem}_拆分頁面") + ".zip"
                if zip_name.lower().endswith(".zip.zip"):
                    zip_name = zip_name[:-4]
                return PdfSplitResult(
                    data=zip_buf.getvalue(),
                    filename=zip_name,
                    media_type="application/zip",
                    extracted_pages=len(target_indices),
                )

            target_indices = parse_page_ranges(pages, total)
            with fitz.open() as out_doc:
                for idx in target_indices:
                    out_doc.insert_pdf(src, from_page=idx, to_page=idx)
                out_buf = io.BytesIO()
                out_doc.save(out_buf, garbage=3, deflate=True)
            return PdfSplitResult(
                data=out_buf.getvalue(),
                filename=_ensure_pdf_ext(output_name, f"{stem}_擷取.pdf"),
                media_type="application/pdf",
                extracted_pages=len(target_indices),
            )
    except PdfError:
        raise
    except Exception as exc:
        raise PdfProcessingError(f"拆分失敗：{exc}") from exc


def unlock_pdf(
    data: bytes,
    filename: str = "document.pdf",
    password: str = "",
) -> PdfUnlockResult:
    if not data:
        raise PdfInputError("檔案是空的")

    stem = Path(filename or "document.pdf").stem
    out_buf = io.BytesIO()
    try:
        with pikepdf.open(io.BytesIO(data), password=password) as pdf:
            pdf.save(out_buf, encryption=False)
    except pikepdf.PasswordError as exc:
        if not password:
            raise PdfInputError("此 PDF 需要輸入開啟密碼才能解密，請輸入密碼後再試一次") from exc
        raise PdfInputError("密碼不正確，請確認後重新輸入") from exc
    except Exception as exc:
        raise PdfInputError(f"無法解密此檔案：{exc}") from exc

    return PdfUnlockResult(data=out_buf.getvalue(), filename=f"{stem}_已解密.pdf")


def compress_pdf(
    data: bytes,
    filename: str = "document.pdf",
    level: str = "balanced",
) -> PdfCompressResult:
    if not data:
        raise PdfInputError("檔案是空的")

    orig_size = len(data)
    presets = {
        "light": {"max_dim": 1800, "quality": 85},
        "balanced": {"max_dim": 1300, "quality": 70},
        "extreme": {"max_dim": 900, "quality": 50},
    }
    cfg = presets.get(level, presets["balanced"])

    try:
        doc = fitz.open(stream=data, filetype="pdf")
    except Exception as exc:
        raise PdfInputError(f"無法開啟 PDF：{exc}") from exc

    try:
        with doc:
            if doc.needs_pass:
                raise PdfInputError("此 PDF 已加密，請先使用「解密碼」功能")

            processed_xrefs = set()
            for page in doc:
                for img_info in page.get_images(full=True):
                    xref, smask = img_info[0], img_info[1]
                    if xref in processed_xrefs or smask != 0:
                        continue
                    processed_xrefs.add(xref)
                    try:
                        img_bytes = doc.extract_image(xref).get("image")
                        if not img_bytes or len(img_bytes) < 12_000:
                            continue
                        pil_img = Image.open(io.BytesIO(img_bytes))
                        if pil_img.mode == "P" and "transparency" in pil_img.info:
                            continue
                        if pil_img.mode != "RGB":
                            pil_img = pil_img.convert("RGB")

                        w, h = pil_img.size
                        max_dim = cfg["max_dim"]
                        if max(w, h) > max_dim:
                            ratio = max_dim / float(max(w, h))
                            pil_img = pil_img.resize(
                                (max(1, int(w * ratio)), max(1, int(h * ratio))),
                                Image.Resampling.LANCZOS,
                            )

                        comp_buf = io.BytesIO()
                        pil_img.save(comp_buf, format="JPEG", quality=cfg["quality"], optimize=True)
                        new_bytes = comp_buf.getvalue()
                        if len(new_bytes) < len(img_bytes) * 0.92:
                            page.replace_image(xref, stream=new_bytes)
                    except Exception:
                        continue

            out_buf = io.BytesIO()
            doc.save(out_buf, garbage=4, deflate=True, clean=True)
            out_bytes = out_buf.getvalue()

        if len(out_bytes) >= orig_size:
            out_bytes = data
    except PdfError:
        raise
    except Exception as exc:
        raise PdfProcessingError(f"壓縮過程發生錯誤：{exc}") from exc

    stem = Path(filename or "document.pdf").stem
    new_size = len(out_bytes)
    saved_pct = max(0.0, (orig_size - new_size) / orig_size * 100.0)
    return PdfCompressResult(
        data=out_bytes,
        filename=f"{stem}_壓縮.pdf",
        original_size=orig_size,
        compressed_size=new_size,
        saved_percent=saved_pct,
    )


def _validate_rotations(rotations: Optional[List[int]]) -> List[int]:
    if rotations is None:
        return []
    if not isinstance(rotations, list):
        raise PdfInputError("無效的旋轉角度參數")
    validated: List[int] = []
    for item in rotations:
        if isinstance(item, bool) or not isinstance(item, int):
            raise PdfInputError("無效的旋轉角度參數")
        validated.append(item)
    return validated


def images_to_pdf(
    images: List[tuple[str, bytes]],
    page_size: str = "a4",
    orientation: str = "auto",
    margin: str = "small",
    rotations: Optional[List[int]] = None,
    output_name: str = "photos.pdf",
) -> ImagesToPdfResult:
    if not images:
        raise PdfInputError("請至少選擇一張圖片")

    rot_list = _validate_rotations(rotations)
    margin_pts = {"none": 0, "small": 24, "normal": 50}.get(margin, 24)
    page_dims = {"a4": (595.28, 841.89), "letter": (612.0, 792.0)}

    try:
        with fitz.open() as doc:
            for i, (filename, raw) in enumerate(images):
                if not raw:
                    continue
                try:
                    img = ImageOps.exif_transpose(Image.open(io.BytesIO(raw)))
                except Exception as exc:
                    raise PdfInputError(f"無法讀取圖片「{filename}」：{exc}") from exc

                deg = rot_list[i] % 360 if i < len(rot_list) else 0
                if deg:
                    img = img.rotate(-deg, expand=True)

                if img.mode in ("RGBA", "LA", "P"):
                    bg = Image.new("RGB", img.size, (255, 255, 255))
                    if img.mode == "P":
                        img = img.convert("RGBA")
                    bg.paste(img, mask=img.split()[-1] if "A" in img.mode else None)
                    img = bg
                elif img.mode != "RGB":
                    img = img.convert("RGB")

                img_buf = io.BytesIO()
                img.save(img_buf, format="JPEG", quality=90, optimize=True)
                img_bytes = img_buf.getvalue()
                iw, ih = img.size

                if page_size == "fit":
                    pw = iw * 72.0 / 150.0
                    ph = ih * 72.0 / 150.0
                    page = doc.new_page(width=pw, height=ph)
                    page.insert_image(fitz.Rect(0, 0, pw, ph), stream=img_bytes)
                else:
                    pw, ph = page_dims.get(page_size, page_dims["a4"])
                    if orientation == "landscape" or (orientation == "auto" and iw > ih):
                        pw, ph = max(pw, ph), min(pw, ph)
                    else:
                        pw, ph = min(pw, ph), max(pw, ph)

                    page = doc.new_page(width=pw, height=ph)
                    avail_w = max(10.0, pw - 2 * margin_pts)
                    avail_h = max(10.0, ph - 2 * margin_pts)
                    scale = min(avail_w / iw, avail_h / ih)
                    draw_w, draw_h = iw * scale, ih * scale
                    x0, y0 = (pw - draw_w) / 2.0, (ph - draw_h) / 2.0
                    page.insert_image(fitz.Rect(x0, y0, x0 + draw_w, y0 + draw_h), stream=img_bytes)

            if doc.page_count == 0:
                raise PdfInputError("沒有有效的圖片可轉換")

            out_buf = io.BytesIO()
            doc.save(out_buf, garbage=3, deflate=True)
            total_pages = doc.page_count
            out_bytes = out_buf.getvalue()
    except PdfError:
        raise
    except Exception as exc:
        raise PdfProcessingError(f"照片轉 PDF 失敗：{exc}") from exc

    return ImagesToPdfResult(
        data=out_bytes,
        filename=_ensure_pdf_ext(output_name, "photos.pdf"),
        total_pages=total_pages,
    )
