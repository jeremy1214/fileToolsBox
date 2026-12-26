import asyncio
import threading
import urllib.parse
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, AsyncIterator, Dict, List, Optional

from job_runtime import JobHandle, JobHub, TERMINAL_STATUSES
from local_fs import validate_output_dir
from yt_service import VALID_MODES, YtDownloadCancelled


def default_yt_download_dir() -> Path:
    """Return the default Windows local output directory for YouTube downloads."""
    return Path.home() / "Downloads"


def validate_youtube_url(url: str) -> str:
    cleaned = (url or "").strip()
    if not cleaned:
        raise ValueError("請貼上有效的 YouTube 網址")
    try:
        parsed = urllib.parse.urlparse(cleaned)
    except ValueError as exc:
        raise ValueError("無效的網址格式") from exc
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise ValueError("網址必須以 http:// 或 https:// 開頭且包含有效網域")
    return cleaned


@dataclass
class YtDownloadJob:
    job_id: str
    url: str
    mode: str
    is_playlist: bool
    output_dir: Path
    status: str = "queued"
    percent: int = 0
    message: str = "準備中..."
    speed: Optional[str] = None
    eta: Optional[str] = None
    current_title: Optional[str] = None
    output_files: List[Path] = field(default_factory=list)
    error: Optional[str] = None

    def to_snapshot(self) -> Dict[str, Any]:
        return {
            "job_id": self.job_id,
            "url": self.url,
            "mode": self.mode,
            "is_playlist": self.is_playlist,
            "output_dir": str(self.output_dir),
            "status": self.status,
            "percent": self.percent,
            "message": self.message,
            "speed": self.speed,
            "eta": self.eta,
            "current_title": self.current_title,
            "output_files": [str(p) for p in self.output_files],
            "output_names": [p.name for p in self.output_files],
            "error": self.error,
        }


class YtJobManager:
    def __init__(self, yt_service: Any, ttl_seconds: int = 1800):
        self.yt_service = yt_service
        self._hub = JobHub(ttl_seconds=ttl_seconds)

    async def create_job(
        self,
        url: str,
        mode: str = "best_mp4",
        is_playlist: bool = False,
        output_dir: Optional[str] = None,
    ) -> Dict[str, Any]:
        status = await asyncio.to_thread(self.yt_service.get_status)
        if not status.available:
            raise ValueError(
                status.error or "尚未安裝 yt-dlp 或 FFmpeg 元件，請重新執行 start.bat 或 pip install -r requirements.txt"
            )

        clean_url = validate_youtube_url(url)
        clean_mode = (mode or "best_mp4").strip()
        if clean_mode not in VALID_MODES:
            raise ValueError(f"不支援的下載格式：{clean_mode}")

        target_dir_str = (output_dir or "").strip() or str(default_yt_download_dir())
        resolved_dir = await asyncio.to_thread(validate_output_dir, target_dir_str, True)

        job = YtDownloadJob(
            job_id=uuid.uuid4().hex[:12],
            url=clean_url,
            mode=clean_mode,
            is_playlist=bool(is_playlist),
            output_dir=resolved_dir,
        )
        return self._hub.submit(
            job.job_id,
            job.to_snapshot(),
            lambda handle: self._run_job(job, handle),
        )

    async def _run_job(self, job: YtDownloadJob, handle: JobHandle) -> None:
        loop = asyncio.get_running_loop()
        job.status = "running"
        job.message = "正在連線並解析影片..."
        handle.publish(job.to_snapshot())

        def _apply_progress(evt: Dict[str, Any]) -> None:
            if job.status in TERMINAL_STATUSES:
                return
            st = evt.get("status")
            if isinstance(evt.get("percent"), (int, float)):
                job.percent = max(0, min(99, int(evt["percent"])))
            job.speed = evt.get("speed")
            job.eta = evt.get("eta")
            if evt.get("filename"):
                job.current_title = str(evt["filename"])
            job.message = "正在合併／轉檔處理中..." if st == "processing" else f"下載中... {job.percent}%"
            handle.publish(job.to_snapshot())

        def _on_progress(evt: Dict[str, Any]) -> None:
            loop.call_soon_threadsafe(_apply_progress, evt)

        thread_cancel = threading.Event()
        if handle.cancel_event.is_set():
            thread_cancel.set()

        async def _bridge_cancel() -> None:
            await handle.cancel_event.wait()
            thread_cancel.set()

        bridge = asyncio.create_task(_bridge_cancel())
        try:
            produced = await asyncio.to_thread(
                self.yt_service.download,
                job.url,
                job.mode,
                job.output_dir,
                job.is_playlist,
                _on_progress,
                thread_cancel,
            )
            job.output_files = produced
            job.status = "done"
            job.percent = 100
            job.speed = None
            job.eta = None
            job.message = "下載完成！"
        except (YtDownloadCancelled, asyncio.CancelledError):
            job.status = "cancelled"
            job.speed = None
            job.eta = None
            job.message = "下載已取消"
        except Exception as exc:
            job.status = "failed"
            job.speed = None
            job.eta = None
            job.error = str(exc)
            job.message = f"下載失敗：{exc}"
        finally:
            if not bridge.done():
                bridge.cancel()
                try:
                    await bridge
                except asyncio.CancelledError:
                    pass
            handle.finish(job.to_snapshot())

    def get_job(self, job_id: str) -> Optional[Dict[str, Any]]:
        return self._hub.get(job_id)

    async def wait_job(self, job_id: str) -> None:
        await self._hub.wait(job_id)

    async def cancel_job(self, job_id: str) -> Optional[Dict[str, Any]]:
        return self._hub.cancel(
            job_id,
            on_cancel=lambda s: {**s, "message": "正在取消下載..."},
        )

    async def subscribe(self, job_id: str) -> AsyncIterator[Dict[str, Any]]:
        async for snap in self._hub.subscribe(job_id):
            yield snap

    async def shutdown(self) -> None:
        await self._hub.shutdown()
