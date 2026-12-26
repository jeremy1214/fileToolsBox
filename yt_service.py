import asyncio
import os
import sys
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from proc_utils import run_sync_command, stream_process_lines

VALID_MODES = ("best_mp4", "1080p_mp4", "mp3")

_PROG_PREFIX = "FILETOOLS_PROG|"
_PP_PREFIX = "FILETOOLS_PP|"
_FILE_PREFIX = "FILETOOLS_FILE|"


class YtDownloadCancelled(Exception):
    """Raised when a YouTube download job is cancelled."""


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


def _default_ffmpeg_exe() -> str:
    import imageio_ffmpeg  # type: ignore[import-untyped]

    return imageio_ffmpeg.get_ffmpeg_exe()


def _parse_float(raw: str) -> Optional[float]:
    text = (raw or "").strip()
    if not text or text.upper() in ("NA", "NONE", "N/A"):
        return None
    try:
        return float(text)
    except ValueError:
        return None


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


def _first_nonempty_line(text: Optional[str]) -> Optional[str]:
    lines = (text or "").strip().splitlines()
    return lines[0].strip() if lines else None


class YtService:
    def __init__(
        self,
        base_dir: Path,
        *,
        sync_runner: Optional[Callable[..., Any]] = None,
        async_process_factory: Optional[Any] = None,
        ffmpeg_resolver: Optional[Callable[[], str]] = None,
    ):
        self.base_dir = Path(base_dir).resolve()
        self._sync_runner = sync_runner or run_sync_command
        self._async_process_factory = async_process_factory
        self._ffmpeg_resolver = ffmpeg_resolver or _default_ffmpeg_exe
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
            # Query via subprocess so in-app pip upgrades take effect without restarting (ADR-0001).
            ver_res = self._sync_runner([sys.executable, "-m", "yt_dlp", "--version"], timeout=15)
            version = _first_nonempty_line(ver_res.stdout)
            if ver_res.returncode != 0 or not version:
                err = (ver_res.stderr or ver_res.stdout or "yt-dlp 無法執行").strip()
                return YtStatus(available=False, has_cookie=cookie, error=f"尚未安裝 yt-dlp：{err}")
        except Exception as exc:
            return YtStatus(available=False, has_cookie=cookie, error=f"尚未安裝 yt-dlp：{exc}")

        try:
            ffmpeg_path = self._ffmpeg_resolver()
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

    def build_command(
        self,
        url: str,
        mode: str,
        output_dir: Path,
        is_playlist: bool,
    ) -> List[str]:
        if mode not in VALID_MODES:
            raise ValueError(f"不支援的下載格式：{mode}")

        out_dir = Path(output_dir)
        outtmpl = (
            str(out_dir / "%(playlist_title)s" / "%(playlist_index)02d - %(title)s.%(ext)s")
            if is_playlist
            else str(out_dir / "%(title)s.%(ext)s")
        )

        cmd = [
            sys.executable,
            "-m",
            "yt_dlp",
            "--no-simulate",
            "--progress",
            "--newline",
            "--no-color",
            "--no-warnings",
            "--windows-filenames",
            "--yes-playlist" if is_playlist else "--no-playlist",
            "--ffmpeg-location",
            self._ffmpeg_resolver(),
            "-o",
            outtmpl,
            "--progress-template",
            f"download:{_PROG_PREFIX}%(progress.status)s|%(progress.downloaded_bytes)s|"
            "%(progress.total_bytes)s|%(progress.total_bytes_estimate)s|"
            "%(progress.speed)s|%(progress.eta)s|%(info.title)s",
            "--progress-template",
            f"postprocess:{_PP_PREFIX}%(progress.status)s|%(info.title)s",
            "--print",
            f"after_move:{_FILE_PREFIX}%(filepath)s",
        ]

        if self.has_cookie():
            cmd.extend(["--cookies", str(self.cookie_path)])

        if mode == "best_mp4":
            cmd.extend(["-f", "bv*+ba/b", "--merge-output-format", "mp4"])
        elif mode == "1080p_mp4":
            cmd.extend(["-f", "bv*[height<=1080]+ba/b[height<=1080]/b", "--merge-output-format", "mp4"])
        elif mode == "mp3":
            cmd.extend(["-f", "ba/b", "-x", "--audio-format", "mp3", "--audio-quality", "192K"])

        cmd.extend(["--", url])
        return cmd

    async def run_download(
        self,
        url: str,
        mode: str,
        output_dir: Path,
        is_playlist: bool,
        on_progress: Optional[Callable[[Dict[str, Any]], None]] = None,
        cancel_event: Optional[asyncio.Event] = None,
    ) -> List[Path]:
        if cancel_event is not None and cancel_event.is_set():
            raise YtDownloadCancelled("下載已取消")

        cmd = self.build_command(url, mode, output_dir, is_playlist)
        collected: List[Path] = []
        seen: set[str] = set()
        stderr_lines: List[str] = []

        def _on_line(text: str, is_stderr: bool) -> None:
            # yt-dlp emits postprocess templates on stderr when --print sets quiet=True; parse before stderr capture.
            if text.startswith(_PP_PREFIX):
                if on_progress is not None:
                    parts = text[len(_PP_PREFIX):].split("|", 1)
                    title = parts[1].strip() if len(parts) > 1 and parts[1].strip() != "NA" else None
                    on_progress(
                        {
                            "status": "processing",
                            "percent": 99,
                            "speed": None,
                            "eta": None,
                            "filename": title,
                        }
                    )
                return

            if is_stderr:
                stderr_lines.append(text)
                if len(stderr_lines) > 30:
                    stderr_lines.pop(0)
                return

            if text.startswith(_FILE_PREFIX):
                fp = text[len(_FILE_PREFIX):].strip()
                if fp and fp not in seen:
                    seen.add(fp)
                    collected.append(Path(fp))
                return

            if text.startswith(_PROG_PREFIX) and on_progress is not None:
                parts = text[len(_PROG_PREFIX):].split("|", 6)
                if len(parts) < 7:
                    return
                status, dl_s, tot_s, est_s, speed_s, eta_s, title = parts
                clean_title = title.strip() if title.strip() and title.strip() != "NA" else None
                if status == "downloading":
                    dl = _parse_float(dl_s) or 0.0
                    tot = _parse_float(tot_s) or _parse_float(est_s) or 0.0
                    pct = int(dl * 100 / tot) if tot > 0 else 0
                    on_progress(
                        {
                            "status": "downloading",
                            "percent": min(99, max(0, pct)),
                            "speed": _format_speed(_parse_float(speed_s)),
                            "eta": _format_eta(_parse_float(eta_s)),
                            "filename": clean_title,
                        }
                    )
                elif status == "finished":
                    on_progress(
                        {
                            "status": "processing",
                            "percent": 99,
                            "speed": None,
                            "eta": None,
                            "filename": clean_title,
                        }
                    )
                return

        utf8_env = {**os.environ, "PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8"}
        try:
            returncode = await stream_process_lines(
                cmd,
                on_line=_on_line,
                cancel_event=cancel_event,
                process_factory=self._async_process_factory,
                env=utf8_env,
            )
        except asyncio.CancelledError as exc:
            raise YtDownloadCancelled("下載已取消") from exc

        if returncode != 0:
            tail = " | ".join(stderr_lines[-3:]) if stderr_lines else ""
            detail = f"yt-dlp 下載失敗（exit {returncode}）：{tail}" if tail else f"yt-dlp 下載失敗（exit {returncode}）"
            raise RuntimeError(detail)

        return collected

    def update_ytdlp(self) -> Dict[str, Any]:
        if not self._update_lock.acquire(blocking=False):
            raise RuntimeError("yt-dlp 正在更新中，請稍候")
        try:
            res = self._sync_runner([sys.executable, "-m", "pip", "install", "-U", "yt-dlp"], timeout=300)
            if res.returncode != 0:
                detail = (res.stderr or res.stdout or "").strip()[-400:]
                raise RuntimeError(f"更新 yt-dlp 失敗：{detail or 'pip 回傳非零狀態碼'}")

            ver_res = self._sync_runner([sys.executable, "-m", "yt_dlp", "--version"], timeout=30)
            new_ver = _first_nonempty_line(ver_res.stdout)
            return {
                "ok": True,
                "version": new_ver,
                "message": f"yt-dlp 已更新至 {new_ver}" if new_ver else "yt-dlp 更新完成",
            }
        finally:
            self._update_lock.release()
