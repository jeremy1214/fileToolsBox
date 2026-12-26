import asyncio
import threading
import time
import urllib.parse
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, AsyncIterator, Dict, List, Optional

from local_fs import validate_output_dir
from yt_service import VALID_MODES, YtDownloadCancelled

TERMINAL_STATUSES = ("done", "failed", "cancelled")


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
    status: str = "queued"  # queued | running | done | failed | cancelled
    percent: int = 0
    message: str = "準備中..."
    speed: Optional[str] = None
    eta: Optional[str] = None
    current_title: Optional[str] = None
    output_files: List[Path] = field(default_factory=list)
    error: Optional[str] = None
    created_at: float = field(default_factory=time.time)
    finished_at: Optional[float] = None
    cancel_event: threading.Event = field(default_factory=threading.Event)
    task: Optional[asyncio.Task] = None
    subscribers: List[asyncio.Queue] = field(default_factory=list)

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
        self.ttl_seconds = ttl_seconds
        self._jobs: Dict[str, YtDownloadJob] = {}

    def _evict_expired(self) -> None:
        now = time.time()
        for jid, job in list(self._jobs.items()):
            if job.finished_at is not None and (now - job.finished_at) > self.ttl_seconds:
                self._jobs.pop(jid, None)

    def _broadcast(self, job: YtDownloadJob) -> None:
        snap = job.to_snapshot()
        for q in list(job.subscribers):
            if q.full():
                try:
                    q.get_nowait()
                except asyncio.QueueEmpty:
                    pass
            try:
                q.put_nowait(snap)
            except asyncio.QueueFull:
                pass

    async def create_job(
        self,
        url: str,
        mode: str = "best_mp4",
        is_playlist: bool = False,
        output_dir: Optional[str] = None,
    ) -> Dict[str, Any]:
        self._evict_expired()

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
        self._jobs[job.job_id] = job
        job.task = asyncio.create_task(self._run_job(job))
        return job.to_snapshot()

    async def _run_job(self, job: YtDownloadJob) -> None:
        loop = asyncio.get_running_loop()
        job.status = "running"
        job.message = "正在連線並解析影片..."
        self._broadcast(job)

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
            if st == "processing":
                job.message = "正在合併／轉檔處理中..."
            else:
                job.message = f"下載中... {job.percent}%"
            self._broadcast(job)

        def _on_progress(evt: Dict[str, Any]) -> None:
            loop.call_soon_threadsafe(_apply_progress, evt)

        try:
            produced = await asyncio.to_thread(
                self.yt_service.download,
                job.url,
                job.mode,
                job.output_dir,
                job.is_playlist,
                _on_progress,
                job.cancel_event,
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
            job.finished_at = time.time()
            self._broadcast(job)

    def get_job(self, job_id: str) -> Optional[Dict[str, Any]]:
        job = self._jobs.get(job_id)
        return job.to_snapshot() if job else None

    async def wait_job(self, job_id: str) -> None:
        job = self._jobs.get(job_id)
        if job and job.task:
            await job.task

    async def cancel_job(self, job_id: str) -> Optional[Dict[str, Any]]:
        job = self._jobs.get(job_id)
        if not job:
            return None
        job.cancel_event.set()
        if job.status in ("queued", "running"):
            job.message = "正在取消下載..."
        self._broadcast(job)
        return job.to_snapshot()

    async def subscribe(self, job_id: str) -> AsyncIterator[Dict[str, Any]]:
        job = self._jobs.get(job_id)
        if not job:
            return
        q: asyncio.Queue = asyncio.Queue(maxsize=64)
        job.subscribers.append(q)
        try:
            snap = job.to_snapshot()
            yield snap
            if snap["status"] in TERMINAL_STATUSES:
                return
            while True:
                try:
                    event = await asyncio.wait_for(q.get(), timeout=15.0)
                    yield event
                    if event["status"] in TERMINAL_STATUSES:
                        return
                except asyncio.TimeoutError:
                    cur = job.to_snapshot()
                    yield cur
                    if cur["status"] in TERMINAL_STATUSES:
                        return
        finally:
            if q in job.subscribers:
                job.subscribers.remove(q)

    async def shutdown(self) -> None:
        tasks: List[asyncio.Task] = []
        for job in list(self._jobs.values()):
            job.cancel_event.set()
            if job.task is not None and not job.task.done():
                tasks.append(job.task)
        if tasks:
            try:
                await asyncio.wait_for(
                    asyncio.gather(*tasks, return_exceptions=True),
                    timeout=5.0,
                )
            except asyncio.TimeoutError:
                for t in tasks:
                    if not t.done():
                        t.cancel()
        self._jobs.clear()
