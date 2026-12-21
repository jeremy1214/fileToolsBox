import os
import subprocess
import sys
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

VALID_MODES = ("best_mp4", "1080p_mp4", "mp3")


class YtDownloadCancelled(Exception):
    """Raised inside yt-dlp progress hook when a download job is cancelled."""


@dataclass
class YtStatus:
    available: bool
    version: Optional[str] = None
    ffmpeg_available: bool = False
    has_cookie: bool = False
    error: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "available": self.available,
            "version": self.version,
            "ffmpeg_available": self.ffmpeg_available,
            "has_cookie": self.has_cookie,
            "error": self.error,
        }


def _import_yt_dlp():
    import yt_dlp  # type: ignore[import-untyped]
    return yt_dlp


def _get_ffmpeg_exe() -> str:
    import imageio_ffmpeg  # type: ignore[import-untyped]
    return imageio_ffmpeg.get_ffmpeg_exe()


def _format_speed(speed: Optional[float]) -> Optional[str]:
    if not speed or speed <= 0:
        return None
    if speed >= 1024 * 1024:
        return f"{speed / (1024 * 1024):.1f} MB/s"
    if speed >= 1024:
        return f"{speed / 1024:.0f} KB/s"
    return f"{speed:.0f} B/s"


def _format_eta(eta: Optional[float]) -> Optional[str]:
    if eta is None or eta < 0:
        return None
    secs = int(eta)
    m, s = divmod(secs, 60)
    h, m = divmod(m, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m:02d}:{s:02d}"


class YtService:
    def __init__(self, base_dir: Path):
        self.base_dir = Path(base_dir).resolve()
        self._update_lock = threading.Lock()

    @property
    def cookie_path(self) -> Path:
        return self.base_dir / "cookie.txt"

    def has_cookie(self) -> bool:
        p = self.cookie_path
        return p.is_file() and p.stat().st_size > 0

    def get_status(self) -> YtStatus:
        cookie = self.has_cookie()
        try:
            yt_dlp = _import_yt_dlp()
            version = getattr(getattr(yt_dlp, "version", None), "__version__", None)
        except Exception as exc:
            return YtStatus(available=False, has_cookie=cookie, error=f"尚未安裝 yt-dlp：{exc}")

        try:
            ffmpeg_path = _get_ffmpeg_exe()
            ffmpeg_ok = bool(ffmpeg_path and os.path.isfile(ffmpeg_path))
        except Exception as exc:
            return YtStatus(
                available=False,
                version=version,
                ffmpeg_available=False,
                has_cookie=cookie,
                error=f"尚未安裝 imageio-ffmpeg：{exc}",
            )

        return YtStatus(
            available=ffmpeg_ok,
            version=version,
            ffmpeg_available=ffmpeg_ok,
            has_cookie=cookie,
            error=None if ffmpeg_ok else "找不到內建 FFmpeg 執行檔",
        )

    def build_options(
        self,
        mode: str,
        output_dir: Path,
        is_playlist: bool,
        progress_hook: Optional[Callable[[Dict[str, Any]], None]] = None,
    ) -> Dict[str, Any]:
        if mode not in VALID_MODES:
            raise ValueError(f"不支援的下載格式：{mode}")

        out_dir = Path(output_dir)
        outtmpl = (
            str(out_dir / "%(playlist_title)s" / "%(playlist_index)02d - %(title)s.%(ext)s")
            if is_playlist
            else str(out_dir / "%(title)s.%(ext)s")
        )

        opts: Dict[str, Any] = {
            "outtmpl": outtmpl,
            "ffmpeg_location": _get_ffmpeg_exe(),
            "noplaylist": not is_playlist,
            "windowsfilenames": True,
            "quiet": True,
            "no_warnings": True,
            "noprogress": True,
        }

        if self.has_cookie():
            opts["cookiefile"] = str(self.cookie_path)

        if mode == "best_mp4":
            opts["format"] = "bv*+ba/b"
            opts["merge_output_format"] = "mp4"
        elif mode == "1080p_mp4":
            opts["format"] = "bv*[height<=1080]+ba/b[height<=1080]/b"
            opts["merge_output_format"] = "mp4"
        elif mode == "mp3":
            opts["format"] = "ba/b"
            opts["postprocessors"] = [
                {
                    "key": "FFmpegExtractAudio",
                    "preferredcodec": "mp3",
                    "preferredquality": "192",
                }
            ]

        if progress_hook is not None:
            opts["progress_hooks"] = [progress_hook]

        return opts

    def download(
        self,
        url: str,
        mode: str,
        output_dir: Path,
        is_playlist: bool,
        on_progress: Optional[Callable[[Dict[str, Any]], None]] = None,
        cancel_event: Optional[threading.Event] = None,
    ) -> List[Path]:
        if cancel_event is not None and cancel_event.is_set():
            raise YtDownloadCancelled("下載已取消")

        yt_dlp = _import_yt_dlp()
        collected: List[Path] = []
        seen: set[str] = set()

        def _record_file(path_str: Optional[str]) -> None:
            if path_str and path_str not in seen:
                seen.add(path_str)
                collected.append(Path(path_str))

        def _hook(d: Dict[str, Any]) -> None:
            if cancel_event is not None and cancel_event.is_set():
                raise YtDownloadCancelled("下載已取消")

            status = d.get("status")
            filename = d.get("filename")
            title = Path(filename).name if filename else None

            if status == "downloading":
                downloaded = d.get("downloaded_bytes") or 0
                total = d.get("total_bytes") or d.get("total_bytes_estimate") or 0
                percent = int(downloaded * 100 / total) if total > 0 else 0
                if on_progress is not None:
                    on_progress(
                        {
                            "status": "downloading",
                            "percent": min(99, max(0, percent)),
                            "speed": _format_speed(d.get("speed")),
                            "eta": _format_eta(d.get("eta")),
                            "filename": title,
                            "downloaded_bytes": downloaded,
                            "total_bytes": total,
                        }
                    )
            elif status == "finished":
                _record_file(filename)
                if on_progress is not None:
                    on_progress(
                        {
                            "status": "processing",
                            "percent": 99,
                            "speed": None,
                            "eta": None,
                            "filename": title,
                        }
                    )

        def _pp_hook(d: Dict[str, Any]) -> None:
            if cancel_event is not None and cancel_event.is_set():
                raise YtDownloadCancelled("下載已取消")
            if d.get("status") == "finished":
                info = d.get("info_dict") or {}
                fp = info.get("filepath")
                if fp:
                    # Replace pre-merged fragment path if final merged/extracted filepath is reported
                    collected.clear()
                    seen.clear()
                    _record_file(fp)

        opts = self.build_options(mode, output_dir, is_playlist, progress_hook=_hook)
        opts["postprocessor_hooks"] = [_pp_hook]

        with yt_dlp.YoutubeDL(opts) as ydl:
            ydl.download([url])

        return collected

    def update_ytdlp(self) -> Dict[str, Any]:
        if not self._update_lock.acquire(blocking=False):
            raise RuntimeError("yt-dlp 正在更新中，請稍候")
        try:
            creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
            res = subprocess.run(
                [sys.executable, "-m", "pip", "install", "-U", "yt-dlp"],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                creationflags=creationflags,
                timeout=300,
            )
            if res.returncode != 0:
                detail = (res.stderr or res.stdout or "").strip()[-400:]
                raise RuntimeError(f"更新 yt-dlp 失敗：{detail or 'pip 回傳非零狀態碼'}")

            ver_res = subprocess.run(
                [sys.executable, "-c", "import yt_dlp; print(yt_dlp.version.__version__)"],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                creationflags=creationflags,
                timeout=30,
            )
            new_ver = (ver_res.stdout or "").strip() or None
            return {
                "ok": True,
                "version": new_ver,
                "message": f"yt-dlp 已更新至 {new_ver}" if new_ver else "yt-dlp 更新完成",
            }
        finally:
            self._update_lock.release()
