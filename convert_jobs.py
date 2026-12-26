import asyncio
import mimetypes
import os
import re
import shutil
import tempfile
import threading
import uuid
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, AsyncIterator, Dict, List, Optional, Tuple

from job_runtime import JobHandle, JobHub
from local_fs import resolve_unique_path, validate_output_dir

CHUNK_SIZE = 1024 * 1024  # 1 MB streaming chunks
_INVALID_WIN_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f]')


def default_convert_output_dir() -> Path:
    """Return the default Windows local output directory for converted files."""
    return Path.home() / "Downloads" / "FileTools_Output"


def sanitize_filename(name: str) -> str:
    """Strip directory traversal and Windows-illegal characters while keeping CJK & extension."""
    raw = (name or "").replace("\\", "/")
    base = raw.rsplit("/", 1)[-1].strip()
    cleaned = _INVALID_WIN_CHARS.sub("_", base).strip(". ")
    return cleaned or "file"


@dataclass
class JobFileItem:
    index: int
    original_name: str
    input_path: Path
    size: int
    status: str = "pending"  # pending | running | done | failed | cancelled
    percent: int = 0
    message: str = ""
    error: Optional[str] = None
    output_files: List[Path] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "index": self.index,
            "original_name": self.original_name,
            "size": self.size,
            "status": self.status,
            "percent": self.percent,
            "message": self.message,
            "error": self.error,
            "output_files": [str(p) for p in self.output_files],
            "output_names": [p.name for p in self.output_files],
        }


@dataclass
class ConvertJob:
    job_id: str
    target_ext: str
    output_mode: str  # "download" | "local_folder"
    output_dir: Optional[Path]
    quality: Optional[int]
    job_dir: Path
    files: List[JobFileItem]
    status: str = "queued"  # queued | running | done | partial | failed | cancelled
    message: str = "準備中..."

    def to_snapshot(self) -> Dict[str, Any]:
        total = len(self.files)
        succeeded = sum(1 for f in self.files if f.status == "done")
        failed = sum(1 for f in self.files if f.status == "failed")
        cancelled = sum(1 for f in self.files if f.status == "cancelled")
        overall = int(sum(f.percent for f in self.files) / total) if total > 0 else 0
        if self.status in ("done", "partial", "failed"):
            overall = 100
        return {
            "job_id": self.job_id,
            "target_ext": self.target_ext,
            "output_mode": self.output_mode,
            "output_dir": str(self.output_dir) if self.output_dir else None,
            "quality": self.quality,
            "status": self.status,
            "message": self.message,
            "overall_percent": overall,
            "total_count": total,
            "succeeded_count": succeeded,
            "failed_count": failed,
            "cancelled_count": cancelled,
            "files": [f.to_dict() for f in self.files],
        }


class ConvertJobManager:
    def __init__(
        self,
        filee_service: Any,
        temp_root: Optional[Path] = None,
        ttl_seconds: int = 1800,
    ):
        self.filee_service = filee_service
        self.temp_root = Path(temp_root) if temp_root else Path(tempfile.gettempdir()) / "filetools_jobs"
        self._hub = JobHub(ttl_seconds=ttl_seconds)
        self._job_meta: Dict[str, ConvertJob] = {}
        self._move_lock = threading.Lock()
        self._zip_lock = threading.Lock()

    def cleanup_orphan_dirs(self) -> int:
        if not self.temp_root.is_dir():
            return 0
        removed = 0
        for child in list(self.temp_root.iterdir()):
            if child.is_dir():
                shutil.rmtree(child, ignore_errors=True)
                removed += 1
        return removed

    async def create_job(
        self,
        uploads: List[Any],
        target_ext: str,
        output_mode: str = "download",
        output_dir: Optional[str] = None,
        quality: Optional[int] = None,
    ) -> Dict[str, Any]:
        if not uploads:
            raise ValueError("請至少選擇一個檔案")

        status = await asyncio.to_thread(self.filee_service.get_status)
        if not status.installed:
            raise ValueError("尚未安裝 Filee，請先點擊「一鍵下載 Filee Portable 版」或透過 winget 安裝")

        clean_ext = (target_ext or "").strip().lower().lstrip(".")
        if not clean_ext or not re.match(r"^[a-z0-9][a-z0-9._+-]{0,20}$", clean_ext):
            raise ValueError(f"無效的目標格式：{target_ext}")

        if output_mode not in ("download", "local_folder"):
            raise ValueError(f"不支援的輸出模式：{output_mode}")

        resolved_out_dir: Optional[Path] = None
        if output_mode == "local_folder":
            resolved_out_dir = await asyncio.to_thread(validate_output_dir, output_dir or "", True)

        if quality is not None:
            q_int = int(quality)
            if q_int < 1 or q_int > 100:
                raise ValueError("品質數值必須介於 1 至 100 之間")
            quality = q_int

        job_id = uuid.uuid4().hex[:12]
        job_dir = self.temp_root / job_id
        input_dir = job_dir / "input"
        input_dir.mkdir(parents=True, exist_ok=True)

        items: List[JobFileItem] = []
        try:
            for idx, upload in enumerate(uploads):
                orig_name = getattr(upload, "filename", None) or f"file_{idx + 1}"
                dest_path = resolve_unique_path(input_dir, sanitize_filename(orig_name))

                total_bytes = 0
                with open(dest_path, "wb") as out_f:
                    while True:
                        chunk = await upload.read(CHUNK_SIZE)
                        if not chunk:
                            break
                        out_f.write(chunk)
                        total_bytes += len(chunk)

                if total_bytes == 0:
                    dest_path.unlink(missing_ok=True)
                    raise ValueError(f"檔案「{orig_name}」是空的")

                items.append(
                    JobFileItem(index=idx, original_name=orig_name, input_path=dest_path, size=total_bytes)
                )
        except Exception:
            shutil.rmtree(job_dir, ignore_errors=True)
            raise

        job = ConvertJob(
            job_id=job_id,
            target_ext=clean_ext,
            output_mode=output_mode,
            output_dir=resolved_out_dir,
            quality=quality,
            job_dir=job_dir,
            files=items,
        )
        self._job_meta[job_id] = job

        def _evict() -> None:
            self._job_meta.pop(job_id, None)
            if job.job_dir.exists():
                shutil.rmtree(job.job_dir, ignore_errors=True)

        return self._hub.submit(
            job_id,
            job.to_snapshot(),
            lambda handle: self._run_job(job, handle),
            on_evict=_evict,
        )

    async def _run_job(self, job: ConvertJob, handle: JobHandle) -> None:
        job.status = "running"
        job.message = "開始轉檔..."
        handle.publish(job.to_snapshot())

        final_output_bucket = job.job_dir / "output"
        if job.output_mode == "download":
            final_output_bucket.mkdir(parents=True, exist_ok=True)

        for idx, item in enumerate(job.files):
            if handle.cancel_event.is_set():
                item.status = "cancelled"
                item.message = "已取消"
                try:
                    item.input_path.unlink(missing_ok=True)
                except OSError:
                    pass
                continue

            item.status = "running"
            item.percent = 5
            item.message = "轉檔中..."
            job.message = f"正在處理（{idx + 1}/{len(job.files)}）：{item.original_name}"
            handle.publish(job.to_snapshot())

            step_out_dir = job.job_dir / f"step_{idx}"
            step_out_dir.mkdir(parents=True, exist_ok=True)

            def _on_progress(evt: Dict[str, Any], _item: JobFileItem = item) -> None:
                if "percent" in evt and isinstance(evt["percent"], (int, float)):
                    _item.percent = max(_item.percent, min(99, int(evt["percent"])))
                msg = evt.get("message") or evt.get("stage") or evt.get("event")
                if msg:
                    _item.message = str(msg)
                handle.publish(job.to_snapshot())

            try:
                produced = await self.filee_service.run_convert(
                    input_path=item.input_path,
                    target_ext=job.target_ext,
                    output_dir=step_out_dir,
                    quality=job.quality,
                    on_progress=_on_progress,
                    cancel_event=handle.cancel_event,
                )

                dest_dir = job.output_dir if job.output_mode == "local_folder" else final_output_bucket
                assert dest_dir is not None

                def _move_outputs() -> List[Path]:
                    moved_local: List[Path] = []
                    with self._move_lock:
                        for src_file in produced:
                            unique_dest = resolve_unique_path(dest_dir, src_file.name)
                            shutil.move(str(src_file), str(unique_dest))
                            moved_local.append(unique_dest)
                    return moved_local

                item.output_files = await asyncio.to_thread(_move_outputs)
                item.status = "done"
                item.percent = 100
                item.message = "已完成"
            except asyncio.CancelledError:
                item.status = "cancelled"
                item.message = "已取消"
            except Exception as exc:
                item.status = "failed"
                item.error = str(exc)
                item.message = f"失敗：{exc}"
            finally:
                try:
                    item.input_path.unlink(missing_ok=True)
                except OSError:
                    pass
                shutil.rmtree(step_out_dir, ignore_errors=True)
                handle.publish(job.to_snapshot())

        succeeded = sum(1 for f in job.files if f.status == "done")
        failed = sum(1 for f in job.files if f.status == "failed")
        cancelled = sum(1 for f in job.files if f.status == "cancelled")

        if handle.cancel_event.is_set() or cancelled > 0:
            job.status = "cancelled"
            job.message = f"已取消（已完成 {succeeded} 個檔案）" if succeeded else "轉檔已取消"
        elif failed == 0 and succeeded > 0:
            job.status = "done"
            job.message = f"全部完成（共 {succeeded} 個檔案）"
        elif succeeded > 0 and failed > 0:
            job.status = "partial"
            job.message = f"部分完成：{succeeded} 個成功、{failed} 個失敗"
        else:
            job.status = "failed"
            job.message = "轉檔失敗"

        if job.output_mode == "local_folder":
            shutil.rmtree(job.job_dir, ignore_errors=True)

        handle.finish(job.to_snapshot())

    def get_job(self, job_id: str) -> Optional[Dict[str, Any]]:
        return self._hub.get(job_id)

    async def wait_job(self, job_id: str) -> None:
        await self._hub.wait(job_id)

    async def cancel_job(self, job_id: str) -> Optional[Dict[str, Any]]:
        return self._hub.cancel(job_id)

    async def subscribe(self, job_id: str) -> AsyncIterator[Dict[str, Any]]:
        async for snap in self._hub.subscribe(job_id):
            yield snap

    def prepare_download(self, job_id: str) -> Tuple[Path, str, str]:
        job = self._job_meta.get(job_id)
        if not job:
            raise KeyError("找不到指定的轉檔任務")
        if job.output_mode != "download":
            raise ValueError("此任務為本機資料夾輸出模式，請直接開啟輸出資料夾")
        if job.status in ("queued", "running"):
            raise ValueError("轉檔仍在進行中，請稍候")

        outputs = [
            p for item in job.files if item.status == "done" for p in item.output_files if p.is_file()
        ]
        if not outputs:
            raise ValueError("沒有可下載的成功轉檔檔案")

        if len(outputs) == 1:
            single = outputs[0]
            mime, _ = mimetypes.guess_type(single.name)
            return single, single.name, mime or "application/octet-stream"

        zip_path = job.job_dir / f"converted_{job.job_id}.zip"
        with self._zip_lock:
            if not zip_path.is_file():
                tmp_zip = job.job_dir / f".converted_{job.job_id}_{uuid.uuid4().hex}.tmp"
                try:
                    with zipfile.ZipFile(tmp_zip, "w", zipfile.ZIP_STORED) as zf:
                        seen_names: set[str] = set()
                        for p in outputs:
                            arcname = p.name
                            idx = 1
                            while arcname in seen_names:
                                arcname = f"{p.stem}_{idx}{p.suffix}"
                                idx += 1
                            seen_names.add(arcname)
                            zf.write(p, arcname=arcname)
                    os.replace(tmp_zip, zip_path)
                except Exception:
                    tmp_zip.unlink(missing_ok=True)
                    raise

        return zip_path, f"轉檔結果_{job.target_ext}.zip", "application/zip"

    async def shutdown(self) -> None:
        await self._hub.shutdown()
