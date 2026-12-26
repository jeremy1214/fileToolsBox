import asyncio
from contextlib import asynccontextmanager
import io
import json
import os
import re
import urllib.parse
from pathlib import Path
from typing import Any, List, Optional

from fastapi import Body, FastAPI, File, Form, HTTPException, Query, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles

from convert_jobs import ConvertJobManager, default_convert_output_dir
from filee_service import FileeService
from local_fs import open_folder_in_explorer, pick_folder_dialog
import pdf_toolkit
from pdf_toolkit import PdfInputError, PdfProcessingError
from yt_jobs import YtJobManager, default_yt_download_dir
from yt_service import YtService

BASE_DIR = Path(__file__).resolve().parent
STATIC_DIR = BASE_DIR / "static"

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


def content_disposition(filename: str) -> str:
    safe_ascii = re.sub(r"[^\x20-\x7E]", "_", filename).replace('"', "_")
    encoded = urllib.parse.quote(filename, safe="")
    return f'attachment; filename="{safe_ascii}"; filename*=UTF-8\'\'{encoded}'


def binary_download_response(
    data: bytes,
    filename: str,
    media_type: str,
    extra_headers: Optional[dict[str, str]] = None,
) -> StreamingResponse:
    headers = {"Content-Disposition": content_disposition(filename)}
    if extra_headers:
        headers.update(extra_headers)
    headers["Access-Control-Expose-Headers"] = ", ".join(headers.keys())
    return StreamingResponse(io.BytesIO(data), media_type=media_type, headers=headers)


def _raise_pdf_http_error(exc: Exception) -> None:
    if isinstance(exc, PdfInputError):
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if isinstance(exc, PdfProcessingError):
        raise HTTPException(status_code=500, detail=str(exc)) from exc
    raise HTTPException(status_code=500, detail=str(exc)) from exc


def create_app(
    *,
    base_dir: Path = BASE_DIR,
    filee_service: Optional[Any] = None,
    convert_manager: Optional[Any] = None,
    yt_service: Optional[Any] = None,
    yt_manager: Optional[Any] = None,
    temp_root: Optional[Path] = None,
    static_dir: Optional[Path] = None,
) -> FastAPI:
    filee_svc = filee_service if filee_service is not None else FileeService(base_dir)
    convert_mgr = (
        convert_manager
        if convert_manager is not None
        else ConvertJobManager(filee_svc, temp_root=temp_root)
    )
    yt_svc = yt_service if yt_service is not None else YtService(base_dir)
    yt_mgr = yt_manager if yt_manager is not None else YtJobManager(yt_svc)
    resolved_static_dir = static_dir if static_dir is not None else (base_dir / "static")

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        convert_mgr.cleanup_orphan_dirs()
        try:
            yield
        finally:
            await asyncio.gather(convert_mgr.shutdown(), yt_mgr.shutdown(), return_exceptions=True)

    application = FastAPI(title="本機檔案職人工具箱", version="2.0.0", lifespan=lifespan)
    application.state.filee_service = filee_svc
    application.state.convert_manager = convert_mgr
    application.state.yt_service = yt_svc
    application.state.yt_manager = yt_mgr

    async def _drain_small_body(request: Request, limit: int = 65536) -> None:
        # Drain small unread POST bodies before returning 403 so Windows TCP sends FIN instead of RST.
        try:
            cl = int(request.headers.get("content-length") or "0")
        except ValueError:
            return
        if 0 < cl <= limit:
            await request.body()

    @application.middleware("http")
    async def enforce_local_only(request: Request, call_next):
        host = request.headers.get("host")
        if host and not is_allowed_local_host(host):
            await _drain_small_body(request)
            return JSONResponse({"detail": "禁止非本機存取"}, status_code=403)

        if request.method.upper() not in ("GET", "HEAD", "OPTIONS"):
            origin = request.headers.get("origin") or request.headers.get("referer")
            if origin and not is_allowed_local_origin(origin):
                await _drain_small_body(request)
                return JSONResponse({"detail": "禁止跨站請求"}, status_code=403)
            sec_fetch_site = (request.headers.get("sec-fetch-site") or "").strip().lower()
            if sec_fetch_site == "cross-site":
                await _drain_small_body(request)
                return JSONResponse({"detail": "禁止跨站請求"}, status_code=403)

        return await call_next(request)

    @application.get("/api/health")
    async def health():
        return {"status": "ok"}

    # ==================== PDF Operations ====================

    @application.post("/api/inspect")
    async def inspect_pdf(
        file: UploadFile = File(...),
        include_thumbnails: bool = Form(False),
        max_thumbs: int = Form(80),
        password: Optional[str] = Form(None),
    ):
        data = await file.read()
        try:
            result = await asyncio.to_thread(
                pdf_toolkit.inspect_pdf, data, file.filename, include_thumbnails, max_thumbs, password
            )
        except Exception as exc:
            _raise_pdf_http_error(exc)
        return JSONResponse(result)

    @application.post("/api/merge")
    async def merge_pdfs(
        files: List[UploadFile] = File(...),
        output_name: str = Form("merged.pdf"),
    ):
        if len(files) < 2:
            raise HTTPException(status_code=400, detail="請至少選擇 2 個 PDF 檔案進行合併")
        file_blobs = [(u.filename or "document.pdf", await u.read()) for u in files]
        try:
            res = await asyncio.to_thread(pdf_toolkit.merge_pdfs, file_blobs, output_name)
        except Exception as exc:
            _raise_pdf_http_error(exc)
        return binary_download_response(
            res.data,
            res.filename,
            "application/pdf",
            {"X-Total-Pages": str(res.total_pages), "X-Output-Size": str(len(res.data))},
        )

    @application.post("/api/split")
    async def split_pdf(
        file: UploadFile = File(...),
        mode: str = Form("extract"),
        pages: str = Form(""),
        output_name: str = Form(""),
    ):
        data = await file.read()
        try:
            res = await asyncio.to_thread(
                pdf_toolkit.split_pdf, data, file.filename or "document.pdf", mode, pages, output_name
            )
        except Exception as exc:
            _raise_pdf_http_error(exc)
        return binary_download_response(
            res.data,
            res.filename,
            res.media_type,
            {"X-Extracted-Pages": str(res.extracted_pages), "X-Output-Size": str(len(res.data))},
        )

    @application.post("/api/unlock")
    async def unlock_pdf(
        file: UploadFile = File(...),
        password: str = Form(""),
    ):
        data = await file.read()
        try:
            res = await asyncio.to_thread(
                pdf_toolkit.unlock_pdf, data, file.filename or "document.pdf", password
            )
        except Exception as exc:
            _raise_pdf_http_error(exc)
        return binary_download_response(
            res.data, res.filename, "application/pdf", {"X-Output-Size": str(len(res.data))}
        )

    @application.post("/api/compress")
    async def compress_pdf(
        file: UploadFile = File(...),
        level: str = Form("balanced"),
    ):
        data = await file.read()
        try:
            res = await asyncio.to_thread(
                pdf_toolkit.compress_pdf, data, file.filename or "document.pdf", level
            )
        except Exception as exc:
            _raise_pdf_http_error(exc)
        return binary_download_response(
            res.data,
            res.filename,
            "application/pdf",
            {
                "X-Original-Size": str(res.original_size),
                "X-Compressed-Size": str(res.compressed_size),
                "X-Saved-Percent": f"{res.saved_percent:.1f}",
            },
        )

    @application.post("/api/images-to-pdf")
    async def images_to_pdf(
        files: List[UploadFile] = File(...),
        page_size: str = Form("a4"),
        orientation: str = Form("auto"),
        margin: str = Form("small"),
        rotations: str = Form("[]"),
        output_name: str = Form("photos.pdf"),
    ):
        if not files:
            raise HTTPException(status_code=400, detail="請至少選擇一張圖片")

        rot_list: Optional[List[int]] = []
        if rotations and rotations.strip():
            try:
                rot_list = json.loads(rotations)
            except json.JSONDecodeError as exc:
                raise HTTPException(status_code=400, detail="無效的旋轉角度參數") from exc
            if rot_list is None:
                raise HTTPException(status_code=400, detail="無效的旋轉角度參數")

        image_blobs = [(u.filename or "image", await u.read()) for u in files]
        try:
            res = await asyncio.to_thread(
                pdf_toolkit.images_to_pdf,
                image_blobs,
                page_size,
                orientation,
                margin,
                rot_list,
                output_name,
            )
        except Exception as exc:
            _raise_pdf_http_error(exc)
        return binary_download_response(
            res.data,
            res.filename,
            "application/pdf",
            {"X-Total-Pages": str(res.total_pages), "X-Output-Size": str(len(res.data))},
        )

    # ==================== Universal File Converter (Filee) ====================

    @application.get("/api/filee/status")
    async def filee_status():
        status = await asyncio.to_thread(filee_svc.get_status)
        payload = status.to_dict()
        payload["default_output_dir"] = str(default_convert_output_dir())
        return JSONResponse(payload)

    @application.post("/api/filee/install")
    async def filee_install():
        try:
            status = await asyncio.to_thread(filee_svc.install_portable)
        except Exception as exc:
            raise HTTPException(status_code=500, detail=str(exc))
        payload = status.to_dict()
        payload["default_output_dir"] = str(default_convert_output_dir())
        return JSONResponse(payload)

    @application.get("/api/convert/formats")
    async def convert_formats(exts: str = Query(..., description="逗號分隔的副檔名清單，例如 mov,avi")):
        ext_list = [e.strip() for e in exts.split(",") if e.strip()]
        if not ext_list:
            raise HTTPException(status_code=400, detail="請提供至少一個副檔名")
        try:
            result = await asyncio.to_thread(filee_svc.get_formats_for_extensions, ext_list)
        except RuntimeError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
        except Exception as exc:
            raise HTTPException(status_code=500, detail=f"查詢支援格式失敗：{exc}")
        return JSONResponse(result)

    @application.post("/api/convert/jobs")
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
            snap = await convert_mgr.create_job(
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

    @application.get("/api/convert/jobs/{job_id}")
    async def get_convert_job(job_id: str):
        snap = convert_mgr.get_job(job_id)
        if not snap:
            raise HTTPException(status_code=404, detail="找不到指定的轉檔任務")
        return JSONResponse(snap)

    @application.get("/api/convert/jobs/{job_id}/events")
    async def stream_convert_job_events(job_id: str):
        if not convert_mgr.get_job(job_id):
            raise HTTPException(status_code=404, detail="找不到指定的轉檔任務")

        async def _gen():
            async for snap in convert_mgr.subscribe(job_id):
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

    @application.get("/api/convert/jobs/{job_id}/download")
    async def download_convert_job(job_id: str):
        try:
            file_path, filename, media_type = await asyncio.to_thread(
                convert_mgr.prepare_download, job_id
            )
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc))
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
        except Exception as exc:
            raise HTTPException(status_code=500, detail=f"準備下載檔案失敗：{exc}")

        return FileResponse(
            path=str(file_path),
            media_type=media_type,
            headers={
                "Content-Disposition": content_disposition(filename),
                "Access-Control-Expose-Headers": "Content-Disposition",
            },
        )

    @application.post("/api/convert/jobs/{job_id}/cancel")
    async def cancel_convert_job(job_id: str):
        snap = await convert_mgr.cancel_job(job_id)
        if not snap:
            raise HTTPException(status_code=404, detail="找不到指定的轉檔任務")
        return JSONResponse(snap)

    # ==================== YouTube Downloader (yt-dlp) ====================

    @application.get("/api/yt/status")
    async def yt_status():
        status = await asyncio.to_thread(yt_svc.get_status)
        payload = status.to_dict()
        payload["default_output_dir"] = str(default_yt_download_dir())
        return JSONResponse(payload)

    @application.post("/api/yt/update")
    async def yt_update():
        try:
            result = await asyncio.to_thread(yt_svc.update_ytdlp)
        except RuntimeError as exc:
            msg = str(exc)
            if "正在更新中" in msg:
                raise HTTPException(status_code=409, detail=msg)
            raise HTTPException(status_code=500, detail=msg)
        except Exception as exc:
            raise HTTPException(status_code=500, detail=f"更新 yt-dlp 失敗：{exc}")
        return JSONResponse(result)

    @application.post("/api/yt/jobs")
    async def create_yt_job(payload: dict = Body(...)):
        if not isinstance(payload, dict):
            raise HTTPException(status_code=400, detail="無效的請求格式")
        try:
            snap = await yt_mgr.create_job(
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

    @application.get("/api/yt/jobs/{job_id}")
    async def get_yt_job(job_id: str):
        snap = yt_mgr.get_job(job_id)
        if not snap:
            raise HTTPException(status_code=404, detail="找不到指定的下載任務")
        return JSONResponse(snap)

    @application.get("/api/yt/jobs/{job_id}/events")
    async def stream_yt_job_events(job_id: str):
        if not yt_mgr.get_job(job_id):
            raise HTTPException(status_code=404, detail="找不到指定的下載任務")

        async def _gen():
            async for snap in yt_mgr.subscribe(job_id):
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

    @application.post("/api/yt/jobs/{job_id}/cancel")
    async def cancel_yt_job(job_id: str):
        snap = await yt_mgr.cancel_job(job_id)
        if not snap:
            raise HTTPException(status_code=404, detail="找不到指定的下載任務")
        return JSONResponse(snap)

    # ==================== Local Folder Controls ====================

    @application.post("/api/pick-folder")
    async def api_pick_folder(payload: dict = Body(default_factory=dict)):
        initial_dir = payload.get("initial_dir") if isinstance(payload, dict) else None
        title = payload.get("title") if isinstance(payload, dict) else None
        try:
            selected = await asyncio.to_thread(
                pick_folder_dialog, initial_dir, str(title) if title else "選擇輸出資料夾"
            )
        except Exception as exc:
            raise HTTPException(status_code=500, detail=f"開啟資料夾選擇視窗失敗：{exc}")
        return JSONResponse({"path": selected})

    @application.post("/api/open-folder")
    async def api_open_folder(payload: dict = Body(...)):
        path_str = payload.get("path") if isinstance(payload, dict) else None
        try:
            resolved = await asyncio.to_thread(open_folder_in_explorer, str(path_str or ""))
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
        except Exception as exc:
            raise HTTPException(status_code=500, detail=f"無法開啟資料夾：{exc}")
        return JSONResponse({"ok": True, "path": str(resolved)})

    if resolved_static_dir.exists():
        application.mount("/static", StaticFiles(directory=str(resolved_static_dir)), name="static")

    @application.get("/")
    async def index():
        return FileResponse(str(resolved_static_dir / "index.html"))

    return application


app = create_app()


def _find_available_port(start_port: int, span: int = 20) -> int:
    import socket

    for candidate in range(start_port, start_port + span):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            try:
                s.bind(("127.0.0.1", candidate))
                return candidate
            except OSError:
                continue
    raise RuntimeError(f"埠號 {start_port}–{start_port + span - 1} 皆已被占用，請指定 FILETOOLS_PORT")


if __name__ == "__main__":
    import threading
    import time
    import webbrowser

    import uvicorn

    base_port = int(os.environ.get("FILETOOLS_PORT") or os.environ.get("PDFTOOLS_PORT") or "8765")
    port = _find_available_port(base_port)

    url = f"http://127.0.0.1:{port}"
    print("\n==========================================")
    print(f"  檔案職人工具箱已啟動：{url}")
    print("  PDF 編輯 + Filee 萬用轉檔 + YouTube 下載皆於本機處理")
    print("  按 Ctrl+C 即可關閉工具箱")
    print("==========================================\n")

    no_browser = os.environ.get("FILETOOLS_NO_BROWSER") or os.environ.get("PDFTOOLS_NO_BROWSER")
    if no_browser != "1":
        def open_browser():
            time.sleep(0.8)
            webbrowser.open(url)

        threading.Thread(target=open_browser, daemon=True).start()

    uvicorn.run(app, host="127.0.0.1", port=port, log_level="warning")
