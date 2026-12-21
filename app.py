import asyncio
import base64
from contextlib import asynccontextmanager
import io
import json
import os
import re
import urllib.parse
import zipfile
from pathlib import Path
from typing import List, Optional

import pymupdf as fitz
import pikepdf
from fastapi import Body, FastAPI, File, Form, HTTPException, Query, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from PIL import Image, ImageOps

from convert_jobs import ConvertJobManager
from filee_service import FileeService
from local_fs import (
    default_output_dir,
    default_yt_download_dir,
    open_folder_in_explorer,
    pick_folder_dialog,
)
from yt_jobs import YtJobManager
from yt_service import YtService

BASE_DIR = Path(__file__).resolve().parent
STATIC_DIR = BASE_DIR / "static"

filee_service = FileeService(BASE_DIR)
convert_manager = ConvertJobManager(filee_service)
yt_service = YtService(BASE_DIR)
yt_manager = YtJobManager(yt_service)


_ALLOWED_LOCAL_HOST_RE = re.compile(r"^(?:127\.0\.0\.1|localhost|\[::1\])(?::\d+)?$", re.IGNORECASE)


def is_allowed_local_host(host: str) -> bool:
    return bool(_ALLOWED_LOCAL_HOST_RE.match((host or "").strip()))


def is_allowed_local_origin(origin: str) -> bool:
    try:
        parsed = urllib.parse.urlparse((origin or "").strip())
    except ValueError:
        return False
    return parsed.scheme in ("http", "https") and (parsed.hostname or "").lower() in (
        "127.0.0.1",
        "localhost",
        "::1",
    )


@asynccontextmanager
async def lifespan(_app: FastAPI):
    convert_manager.cleanup_orphan_dirs()
    try:
        yield
    finally:
        await asyncio.gather(convert_manager.shutdown(), yt_manager.shutdown(), return_exceptions=True)


app = FastAPI(title="本機檔案職人工具箱", version="2.0.0", lifespan=lifespan)


@app.middleware("http")
async def enforce_local_only(request: Request, call_next):
    host = request.headers.get("host")
    if host and not is_allowed_local_host(host):
        return JSONResponse({"detail": "禁止非本機存取"}, status_code=403)

    if request.method.upper() not in ("GET", "HEAD", "OPTIONS"):
        origin = request.headers.get("origin") or request.headers.get("referer")
        if origin and not is_allowed_local_origin(origin):
            return JSONResponse({"detail": "禁止跨站請求"}, status_code=403)

    return await call_next(request)


def content_disposition(filename: str) -> str:
    safe_ascii = re.sub(r"[^\x20-\x7E]", "_", filename).replace('"', "_")
    encoded = urllib.parse.quote(filename, safe="")
    return f"attachment; filename=\"{safe_ascii}\"; filename*=UTF-8''{encoded}"


def parse_page_ranges(range_str: str, total_pages: int) -> List[int]:
    """Parse 1-based page range string like '1-3, 5, 8-10' into 0-based indices."""
    if not range_str or not range_str.strip():
        raise ValueError("請至少選擇或輸入一個頁碼")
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
                raise ValueError(f"無效的頁碼範圍：{part}") from exc
            if start < 1 or end < 1 or start > total_pages or end > total_pages:
                raise ValueError(f"頁碼範圍超出總頁數（1-{total_pages}）：{part}")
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
                raise ValueError(f"無效的頁碼：{part}") from exc
            if p < 1 or p > total_pages:
                raise ValueError(f"頁碼超出總頁數（1-{total_pages}）：{p}")
            idx = p - 1
            if idx not in seen:
                seen.add(idx)
                pages.append(idx)
    if not pages:
        raise ValueError("請至少選擇一頁")
    return pages


def render_page_thumbnail_b64(doc: fitz.Document, page_index: int, max_width: int = 220) -> str:
    page = doc[page_index]
    rect = page.rect
    scale = min(max_width / max(rect.width, 1), 1.5)
    pix = page.get_pixmap(matrix=fitz.Matrix(scale, scale), alpha=False)
    jpg_bytes = pix.tobytes("jpeg", jpg_quality=75)
    return "data:image/jpeg;base64," + base64.b64encode(jpg_bytes).decode("ascii")


@app.get("/api/health")
async def health():
    return {"status": "ok"}


def _inspect_pdf_bytes(
    data: bytes,
    filename: Optional[str],
    include_thumbnails: bool,
    max_thumbs: int,
    password: Optional[str],
) -> dict:
    size = len(data)
    needs_password = False
    is_encrypted = False
    can_unlock_without_password = False

    # Check encryption with pikepdf first for accurate distinction between
    # user password (required to open) vs owner password (restrictions only)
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
        raise HTTPException(status_code=400, detail=f"無法讀取 PDF 檔案：{exc}")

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
            first_thumb = render_page_thumbnail_b64(doc, 0, max_width=180) if page_count > 0 else None
            thumbnails = []
            if include_thumbnails:
                limit = min(page_count, max_thumbs)
                for i in range(limit):
                    thumbnails.append(
                        {
                            "page": i + 1,
                            "thumb": render_page_thumbnail_b64(doc, i, max_width=220),
                        }
                    )
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"解析 PDF 失敗：{exc}")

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


@app.post("/api/inspect")
async def inspect_pdf(
    file: UploadFile = File(...),
    include_thumbnails: bool = Form(False),
    max_thumbs: int = Form(80),
    password: Optional[str] = Form(None),
):
    data = await file.read()
    if len(data) == 0:
        raise HTTPException(status_code=400, detail="檔案是空的")
    result = await asyncio.to_thread(
        _inspect_pdf_bytes, data, file.filename, include_thumbnails, max_thumbs, password
    )
    return JSONResponse(result)


def _merge_pdf_bytes(file_blobs: List[tuple[str, bytes]]) -> tuple[bytes, int]:
    total_pages = 0
    try:
        with fitz.open() as merged:
            for filename, data in file_blobs:
                if not data:
                    continue
                try:
                    src = fitz.open(stream=data, filetype="pdf")
                except Exception as exc:
                    raise HTTPException(
                        status_code=400, detail=f"無法開啟「{filename}」：{exc}"
                    )
                with src:
                    if src.needs_pass:
                        raise HTTPException(
                            status_code=400,
                            detail=f"「{filename}」已加密，請先使用「解密碼」功能解除密碼再合併",
                        )
                    merged.insert_pdf(src)
                    total_pages += src.page_count

            out_buf = io.BytesIO()
            merged.save(out_buf, garbage=3, deflate=True)
            return out_buf.getvalue(), total_pages
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"合併過程發生錯誤：{exc}")


@app.post("/api/merge")
async def merge_pdfs(
    files: List[UploadFile] = File(...),
    output_name: str = Form("merged.pdf"),
):
    if len(files) < 2:
        raise HTTPException(status_code=400, detail="請至少選擇 2 個 PDF 檔案進行合併")

    file_blobs: List[tuple[str, bytes]] = []
    for upload in files:
        file_blobs.append((upload.filename or "document.pdf", await upload.read()))

    out_bytes, total_pages = await asyncio.to_thread(_merge_pdf_bytes, file_blobs)

    clean_name = output_name.strip() or "merged.pdf"
    if not clean_name.lower().endswith(".pdf"):
        clean_name += ".pdf"

    return StreamingResponse(
        io.BytesIO(out_bytes),
        media_type="application/pdf",
        headers={
            "Content-Disposition": content_disposition(clean_name),
            "X-Total-Pages": str(total_pages),
            "X-Output-Size": str(len(out_bytes)),
            "Access-Control-Expose-Headers": "Content-Disposition, X-Total-Pages, X-Output-Size",
        },
    )


def _split_pdf_bytes(
    data: bytes, filename: str, mode: str, pages: str, output_name: str
) -> tuple[bytes, str, str, int]:
    try:
        src = fitz.open(stream=data, filetype="pdf")
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"無法開啟 PDF：{exc}")

    stem = Path(filename or "document.pdf").stem
    try:
        with src:
            if src.needs_pass:
                raise HTTPException(status_code=400, detail="此 PDF 已加密，請先解除密碼")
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
                return zip_buf.getvalue(), "application/zip", zip_name, len(target_indices)
            else:
                target_indices = parse_page_ranges(pages, total)
                with fitz.open() as out_doc:
                    for idx in target_indices:
                        out_doc.insert_pdf(src, from_page=idx, to_page=idx)
                    out_buf = io.BytesIO()
                    out_doc.save(out_buf, garbage=3, deflate=True)
                clean_name = output_name.strip() or f"{stem}_擷取.pdf"
                if not clean_name.lower().endswith(".pdf"):
                    clean_name += ".pdf"
                return out_buf.getvalue(), "application/pdf", clean_name, len(target_indices)
    except HTTPException:
        raise
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"拆分失敗：{exc}")


@app.post("/api/split")
async def split_pdf(
    file: UploadFile = File(...),
    mode: str = Form("extract"),  # "extract" (single PDF) or "each_page" (zip of individual pages)
    pages: str = Form(""),
    output_name: str = Form(""),
):
    data = await file.read()
    if not data:
        raise HTTPException(status_code=400, detail="檔案是空的")

    out_bytes, media_type, dl_name, extracted_count = await asyncio.to_thread(
        _split_pdf_bytes, data, file.filename or "document.pdf", mode, pages, output_name
    )
    return StreamingResponse(
        io.BytesIO(out_bytes),
        media_type=media_type,
        headers={
            "Content-Disposition": content_disposition(dl_name),
            "X-Extracted-Pages": str(extracted_count),
            "X-Output-Size": str(len(out_bytes)),
            "Access-Control-Expose-Headers": "Content-Disposition, X-Extracted-Pages, X-Output-Size",
        },
    )


def _unlock_pdf_bytes(data: bytes, filename: str, password: str) -> tuple[bytes, str]:
    stem = Path(filename or "document.pdf").stem
    out_buf = io.BytesIO()
    try:
        with pikepdf.open(io.BytesIO(data), password=password) as pdf:
            pdf.save(out_buf, encryption=False)
    except pikepdf.PasswordError:
        if not password:
            raise HTTPException(
                status_code=400,
                detail="此 PDF 需要輸入開啟密碼才能解密，請輸入密碼後再試一次",
            )
        raise HTTPException(status_code=400, detail="密碼不正確，請確認後重新輸入")
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"無法解密此檔案：{exc}")

    return out_buf.getvalue(), f"{stem}_已解密.pdf"


@app.post("/api/unlock")
async def unlock_pdf(
    file: UploadFile = File(...),
    password: str = Form(""),
):
    data = await file.read()
    if not data:
        raise HTTPException(status_code=400, detail="檔案是空的")

    out_bytes, clean_name = await asyncio.to_thread(
        _unlock_pdf_bytes, data, file.filename or "document.pdf", password
    )
    return StreamingResponse(
        io.BytesIO(out_bytes),
        media_type="application/pdf",
        headers={
            "Content-Disposition": content_disposition(clean_name),
            "X-Output-Size": str(len(out_bytes)),
            "Access-Control-Expose-Headers": "Content-Disposition, X-Output-Size",
        },
    )


def _compress_pdf_bytes(
    data: bytes, filename: str, level: str
) -> tuple[bytes, str, int, int, float]:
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
        raise HTTPException(status_code=400, detail=f"無法開啟 PDF：{exc}")

    try:
        with doc:
            if doc.needs_pass:
                raise HTTPException(status_code=400, detail="此 PDF 已加密，請先使用「解密碼」功能")

            processed_xrefs = set()
            for page in doc:
                for img_info in page.get_images(full=True):
                    xref = img_info[0]
                    smask = img_info[1]
                    if xref in processed_xrefs:
                        continue
                    processed_xrefs.add(xref)
                    # Skip images with transparency masks to avoid visual artifacts
                    if smask != 0:
                        continue
                    try:
                        base = doc.extract_image(xref)
                        img_bytes = base.get("image")
                        if not img_bytes or len(img_bytes) < 12_000:
                            continue
                        pil_img = Image.open(io.BytesIO(img_bytes))
                        if pil_img.mode in ("RGBA", "LA", "P"):
                            if pil_img.mode == "P" and "transparency" in pil_img.info:
                                continue
                            pil_img = pil_img.convert("RGB")
                        elif pil_img.mode != "RGB":
                            pil_img = pil_img.convert("RGB")

                        w, h = pil_img.size
                        max_dim = cfg["max_dim"]
                        if max(w, h) > max_dim:
                            ratio = max_dim / float(max(w, h))
                            new_size = (max(1, int(w * ratio)), max(1, int(h * ratio)))
                            pil_img = pil_img.resize(new_size, Image.Resampling.LANCZOS)

                        comp_buf = io.BytesIO()
                        pil_img.save(
                            comp_buf,
                            format="JPEG",
                            quality=cfg["quality"],
                            optimize=True,
                        )
                        new_bytes = comp_buf.getvalue()
                        if len(new_bytes) < len(img_bytes) * 0.92:
                            page.replace_image(xref, stream=new_bytes)
                    except Exception:
                        continue

            out_buf = io.BytesIO()
            doc.save(out_buf, garbage=4, deflate=True, clean=True)
            out_bytes = out_buf.getvalue()

        # Fallback: never return a larger file than original
        if len(out_bytes) >= orig_size:
            out_bytes = data
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"壓縮過程發生錯誤：{exc}")

    stem = Path(filename or "document.pdf").stem
    clean_name = f"{stem}_壓縮.pdf"
    new_size = len(out_bytes)
    saved_pct = max(0.0, (orig_size - new_size) / orig_size * 100.0)
    return out_bytes, clean_name, orig_size, new_size, saved_pct


@app.post("/api/compress")
async def compress_pdf(
    file: UploadFile = File(...),
    level: str = Form("balanced"),  # "light", "balanced", "extreme"
):
    data = await file.read()
    if len(data) == 0:
        raise HTTPException(status_code=400, detail="檔案是空的")

    out_bytes, clean_name, orig_size, new_size, saved_pct = await asyncio.to_thread(
        _compress_pdf_bytes, data, file.filename or "document.pdf", level
    )
    return StreamingResponse(
        io.BytesIO(out_bytes),
        media_type="application/pdf",
        headers={
            "Content-Disposition": content_disposition(clean_name),
            "X-Original-Size": str(orig_size),
            "X-Compressed-Size": str(new_size),
            "X-Saved-Percent": f"{saved_pct:.1f}",
            "Access-Control-Expose-Headers": "Content-Disposition, X-Original-Size, X-Compressed-Size, X-Saved-Percent",
        },
    )


def _images_to_pdf_bytes(
    image_blobs: List[tuple[str, bytes]],
    page_size: str,
    orientation: str,
    margin: str,
    rot_list: List[int],
    output_name: str,
) -> tuple[bytes, str, int]:
    margin_pts = {"none": 0, "small": 24, "normal": 50}.get(margin, 24)
    page_dims = {
        "a4": (595.28, 841.89),
        "letter": (612.0, 792.0),
    }

    try:
        with fitz.open() as doc:
            for i, (filename, raw) in enumerate(image_blobs):
                if not raw:
                    continue
                try:
                    img = Image.open(io.BytesIO(raw))
                    img = ImageOps.exif_transpose(img)
                except Exception as exc:
                    raise HTTPException(
                        status_code=400, detail=f"無法讀取圖片「{filename}」：{exc}"
                    )

                deg = int(rot_list[i]) % 360 if i < len(rot_list) else 0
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
                    rect = fitz.Rect(0, 0, pw, ph)
                    page.insert_image(rect, stream=img_bytes)
                else:
                    pw, ph = page_dims.get(page_size, page_dims["a4"])
                    is_img_landscape = iw > ih
                    if orientation == "landscape" or (orientation == "auto" and is_img_landscape):
                        pw, ph = max(pw, ph), min(pw, ph)
                    else:
                        pw, ph = min(pw, ph), max(pw, ph)

                    page = doc.new_page(width=pw, height=ph)
                    avail_w = max(10.0, pw - 2 * margin_pts)
                    avail_h = max(10.0, ph - 2 * margin_pts)
                    scale = min(avail_w / iw, avail_h / ih)
                    draw_w = iw * scale
                    draw_h = ih * scale
                    x0 = (pw - draw_w) / 2.0
                    y0 = (ph - draw_h) / 2.0
                    rect = fitz.Rect(x0, y0, x0 + draw_w, y0 + draw_h)
                    page.insert_image(rect, stream=img_bytes)

            if doc.page_count == 0:
                raise HTTPException(status_code=400, detail="沒有有效的圖片可轉換")

            out_buf = io.BytesIO()
            doc.save(out_buf, garbage=3, deflate=True)
            total_pages = doc.page_count
            out_bytes = out_buf.getvalue()
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"照片轉 PDF 失敗：{exc}")

    clean_name = output_name.strip() or "photos.pdf"
    if not clean_name.lower().endswith(".pdf"):
        clean_name += ".pdf"
    return out_bytes, clean_name, total_pages


@app.post("/api/images-to-pdf")
async def images_to_pdf(
    files: List[UploadFile] = File(...),
    page_size: str = Form("a4"),  # "fit", "a4", "letter"
    orientation: str = Form("auto"),  # "auto", "portrait", "landscape"
    margin: str = Form("small"),  # "none", "small", "normal"
    rotations: str = Form("[]"),  # JSON list of degrees per image (0, 90, 180, 270)
    output_name: str = Form("photos.pdf"),
):
    if not files:
        raise HTTPException(status_code=400, detail="請至少選擇一張圖片")

    try:
        rot_list = json.loads(rotations) if rotations else []
    except Exception:
        rot_list = []

    image_blobs: List[tuple[str, bytes]] = []
    for upload in files:
        image_blobs.append((upload.filename or "image", await upload.read()))

    out_bytes, clean_name, total_pages = await asyncio.to_thread(
        _images_to_pdf_bytes, image_blobs, page_size, orientation, margin, rot_list, output_name
    )
    return StreamingResponse(
        io.BytesIO(out_bytes),
        media_type="application/pdf",
        headers={
            "Content-Disposition": content_disposition(clean_name),
            "X-Total-Pages": str(total_pages),
            "X-Output-Size": str(len(out_bytes)),
            "Access-Control-Expose-Headers": "Content-Disposition, X-Total-Pages, X-Output-Size",
        },
    )


# ==================== Universal File Converter (Filee) ====================


@app.get("/api/filee/status")
async def filee_status():
    status = await asyncio.to_thread(filee_service.get_status)
    payload = status.to_dict()
    payload["default_output_dir"] = str(default_output_dir())
    return JSONResponse(payload)


@app.post("/api/filee/install")
async def filee_install():
    try:
        status = await asyncio.to_thread(filee_service.install_portable)
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc))
    payload = status.to_dict()
    payload["default_output_dir"] = str(default_output_dir())
    return JSONResponse(payload)


@app.get("/api/convert/formats")
async def convert_formats(exts: str = Query(..., description="逗號分隔的副檔名清單，例如 mov,avi")):
    ext_list = [e.strip() for e in exts.split(",") if e.strip()]
    if not ext_list:
        raise HTTPException(status_code=400, detail="請提供至少一個副檔名")
    try:
        result = await asyncio.to_thread(filee_service.get_formats_for_extensions, ext_list)
    except RuntimeError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"查詢支援格式失敗：{exc}")
    return JSONResponse(result)


@app.post("/api/convert/jobs")
async def create_convert_job(
    files: List[UploadFile] = File(...),
    target_ext: str = Form(...),
    output_mode: str = Form("download"),
    output_dir: Optional[str] = Form(None),
    quality: Optional[str] = Form(None),
):
    q_val: Optional[int] = None
    if quality is not None and str(quality).strip() != "":
        try:
            q_val = int(str(quality).strip())
        except ValueError:
            raise HTTPException(status_code=400, detail="品質參數必須為整數")
    try:
        snap = await convert_manager.create_job(
            uploads=files,
            target_ext=target_ext,
            output_mode=output_mode,
            output_dir=output_dir,
            quality=q_val,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"建立轉檔任務失敗：{exc}")
    return JSONResponse(snap)


@app.get("/api/convert/jobs/{job_id}")
async def get_convert_job(job_id: str):
    snap = convert_manager.get_job(job_id)
    if not snap:
        raise HTTPException(status_code=404, detail="找不到指定的轉檔任務")
    return JSONResponse(snap)


@app.get("/api/convert/jobs/{job_id}/events")
async def stream_convert_job_events(job_id: str):
    if not convert_manager.get_job(job_id):
        raise HTTPException(status_code=404, detail="找不到指定的轉檔任務")

    async def _gen():
        async for snap in convert_manager.subscribe(job_id):
            yield f"data: {json.dumps(snap, ensure_ascii=False)}\n\n"

    return StreamingResponse(
        _gen(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


@app.get("/api/convert/jobs/{job_id}/download")
async def download_convert_job(job_id: str):
    try:
        file_path, filename, media_type = await asyncio.to_thread(
            convert_manager.prepare_download, job_id
        )
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"準備下載檔案失敗：{exc}")

    # Retain output until TTL expiry / server restart so retries or re-clicks never 400
    return FileResponse(
        path=str(file_path),
        media_type=media_type,
        headers={
            "Content-Disposition": content_disposition(filename),
            "Access-Control-Expose-Headers": "Content-Disposition",
        },
    )


@app.post("/api/convert/jobs/{job_id}/cancel")
async def cancel_convert_job(job_id: str):
    snap = await convert_manager.cancel_job(job_id)
    if not snap:
        raise HTTPException(status_code=404, detail="找不到指定的轉檔任務")
    return JSONResponse(snap)


# ==================== YouTube Downloader (yt-dlp) ====================


@app.get("/api/yt/status")
async def yt_status():
    status = await asyncio.to_thread(yt_service.get_status)
    payload = status.to_dict()
    payload["default_output_dir"] = str(default_yt_download_dir())
    return JSONResponse(payload)


@app.post("/api/yt/update")
async def yt_update():
    try:
        result = await asyncio.to_thread(yt_service.update_ytdlp)
    except RuntimeError as exc:
        msg = str(exc)
        if "正在更新中" in msg:
            raise HTTPException(status_code=409, detail=msg)
        raise HTTPException(status_code=500, detail=msg)
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"更新 yt-dlp 失敗：{exc}")
    return JSONResponse(result)


@app.post("/api/yt/jobs")
async def create_yt_job(payload: dict = Body(...)):
    if not isinstance(payload, dict):
        raise HTTPException(status_code=400, detail="無效的請求格式")
    try:
        snap = await yt_manager.create_job(
            url=str(payload.get("url") or ""),
            mode=str(payload.get("mode") or "best_mp4"),
            is_playlist=bool(payload.get("is_playlist", False)),
            output_dir=payload.get("output_dir"),
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"建立下載任務失敗：{exc}")
    return JSONResponse(snap)


@app.get("/api/yt/jobs/{job_id}")
async def get_yt_job(job_id: str):
    snap = yt_manager.get_job(job_id)
    if not snap:
        raise HTTPException(status_code=404, detail="找不到指定的下載任務")
    return JSONResponse(snap)


@app.get("/api/yt/jobs/{job_id}/events")
async def stream_yt_job_events(job_id: str):
    if not yt_manager.get_job(job_id):
        raise HTTPException(status_code=404, detail="找不到指定的下載任務")

    async def _gen():
        async for snap in yt_manager.subscribe(job_id):
            yield f"data: {json.dumps(snap, ensure_ascii=False)}\n\n"

    return StreamingResponse(
        _gen(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


@app.post("/api/yt/jobs/{job_id}/cancel")
async def cancel_yt_job(job_id: str):
    snap = await yt_manager.cancel_job(job_id)
    if not snap:
        raise HTTPException(status_code=404, detail="找不到指定的下載任務")
    return JSONResponse(snap)


@app.post("/api/pick-folder")
async def api_pick_folder(payload: dict = Body(default_factory=dict)):
    initial_dir = payload.get("initial_dir") if isinstance(payload, dict) else None
    try:
        selected = await asyncio.to_thread(pick_folder_dialog, initial_dir)
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"開啟資料夾選擇視窗失敗：{exc}")
    return JSONResponse({"path": selected})


@app.post("/api/open-folder")
async def api_open_folder(payload: dict = Body(...)):
    path_str = payload.get("path") if isinstance(payload, dict) else None
    try:
        resolved = await asyncio.to_thread(open_folder_in_explorer, str(path_str or ""))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"無法開啟資料夾：{exc}")
    return JSONResponse({"ok": True, "path": str(resolved)})


if STATIC_DIR.exists():
    app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


@app.get("/")
async def index():
    return FileResponse(str(STATIC_DIR / "index.html"))


if __name__ == "__main__":
    import socket
    import threading
    import time
    import webbrowser

    import uvicorn

    port = int(os.environ.get("FILETOOLS_PORT") or os.environ.get("PDFTOOLS_PORT") or "8765")
    # Find an available port if default port is taken
    for candidate in range(port, port + 20):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            if s.connect_ex(("127.0.0.1", candidate)) != 0:
                port = candidate
                break

    url = f"http://127.0.0.1:{port}"
    print(f"\n==========================================")
    print(f"  檔案職人工具箱已啟動：{url}")
    print(f"  PDF 編輯 + Filee 萬用轉檔 + YouTube 下載皆於本機處理")
    print(f"  按 Ctrl+C 即可關閉工具箱")
    print(f"==========================================\n")

    no_browser = os.environ.get("FILETOOLS_NO_BROWSER") or os.environ.get("PDFTOOLS_NO_BROWSER")
    if no_browser != "1":
        def open_browser():
            time.sleep(0.8)
            webbrowser.open(url)

        threading.Thread(target=open_browser, daemon=True).start()

    uvicorn.run(app, host="127.0.0.1", port=port, log_level="warning")
