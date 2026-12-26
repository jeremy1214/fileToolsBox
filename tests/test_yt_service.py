import asyncio
import subprocess
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from tests.test_filee_service import _FakeAsyncProcess
from yt_service import YtDownloadCancelled, YtService


class TestYtService(unittest.TestCase):
    def test_build_command_modes_playlist_and_cookie(self):
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            out_dir = base / "out"
            svc = YtService(base, ffmpeg_resolver=lambda: "C:/ffmpeg.exe")

            cmd_best = svc.build_command("https://youtu.be/abc", "best_mp4", out_dir, is_playlist=False)
            self.assertIn("yt_dlp", cmd_best)
            self.assertIn("--no-playlist", cmd_best)
            self.assertIn("--windows-filenames", cmd_best)
            self.assertIn("bv*+ba/b", cmd_best)
            self.assertIn("--merge-output-format", cmd_best)
            self.assertIn("C:/ffmpeg.exe", cmd_best)
            self.assertNotIn("--cookies", cmd_best)

            cmd_pl = svc.build_command("https://youtube.com/playlist?list=1", "1080p_mp4", out_dir, is_playlist=True)
            self.assertIn("--yes-playlist", cmd_pl)
            self.assertIn("bv*[height<=1080]+ba/b[height<=1080]/b", cmd_pl)
            self.assertTrue(any("%(playlist_title)s" in arg for arg in cmd_pl))

            cmd_mp3 = svc.build_command("https://youtu.be/abc", "mp3", out_dir, is_playlist=False)
            self.assertIn("-x", cmd_mp3)
            self.assertIn("mp3", cmd_mp3)
            self.assertIn("192K", cmd_mp3)

            cookie = base / "cookie.txt"
            cookie.write_text("", encoding="utf-8")
            self.assertNotIn("--cookies", svc.build_command("https://youtu.be/abc", "best_mp4", out_dir, False))
            cookie.write_text("# Netscape HTTP Cookie File\n", encoding="utf-8")
            cmd_cookie = svc.build_command("https://youtu.be/abc", "best_mp4", out_dir, False)
            self.assertIn("--cookies", cmd_cookie)
            self.assertIn(str(cookie.resolve()), cmd_cookie)

            with self.assertRaises(ValueError):
                svc.build_command("https://youtu.be/abc", "invalid_mode", out_dir, False)

    def test_get_status_reflects_subprocess_version_and_missing_ytdlp(self):
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            ffmpeg_file = base / "ffmpeg.exe"
            ffmpeg_file.write_bytes(b"ff")

            svc_ok = YtService(
                base,
                sync_runner=lambda cmd, timeout=30.0: subprocess.CompletedProcess(cmd, 0, stdout="2026.12.20\n", stderr=""),
                ffmpeg_resolver=lambda: str(ffmpeg_file),
            )
            st_ok = svc_ok.get_status()
            self.assertTrue(st_ok.available)
            self.assertEqual(st_ok.version, "2026.12.20")
            self.assertTrue(st_ok.ffmpeg_available)

            svc_ws = YtService(
                base,
                sync_runner=lambda cmd, timeout=30.0: subprocess.CompletedProcess(cmd, 0, stdout="   \n\n", stderr=""),
                ffmpeg_resolver=lambda: str(ffmpeg_file),
            )
            st_ws = svc_ws.get_status()
            self.assertFalse(st_ws.available)
            self.assertIsNone(st_ws.version)
            up_ws = svc_ws.update_ytdlp()
            self.assertTrue(up_ws["ok"])
            self.assertIsNone(up_ws["version"])

            svc_missing = YtService(
                base,
                sync_runner=lambda cmd, timeout=30.0: subprocess.CompletedProcess(cmd, 1, stdout="", stderr="No module named yt_dlp"),
                ffmpeg_resolver=lambda: str(ffmpeg_file),
            )
            st_missing = svc_missing.get_status()
            self.assertFalse(st_missing.available)
            self.assertIsNone(st_missing.version)
            self.assertTrue(st_missing.error)

    def test_update_ytdlp_rejects_concurrent_call_via_threads(self):
        with tempfile.TemporaryDirectory() as td:
            entered = threading.Event()
            release = threading.Event()

            def _blocking_runner(cmd, timeout=30.0):
                if "pip" in cmd:
                    entered.set()
                    release.wait(timeout=5.0)
                    return subprocess.CompletedProcess(cmd, 0, stdout="Successfully installed yt-dlp", stderr="")
                return subprocess.CompletedProcess(cmd, 0, stdout="2026.12.27\n", stderr="")

            svc = YtService(Path(td), sync_runner=_blocking_runner)
            results = {}

            def _first():
                results["first"] = svc.update_ytdlp()

            t = threading.Thread(target=_first)
            t.start()
            self.assertTrue(entered.wait(timeout=2.0))
            with self.assertRaises(RuntimeError) as ctx:
                svc.update_ytdlp()
            self.assertIn("正在更新中", str(ctx.exception))
            release.set()
            t.join(timeout=5.0)
            self.assertEqual(results["first"]["version"], "2026.12.27")


class TestYtServiceAsync(unittest.IsolatedAsyncioTestCase):
    async def test_run_download_accumulates_all_playlist_files_and_parses_progress(self):
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            out_dir = base / "out"
            out_dir.mkdir()
            f1 = out_dir / "01 - First.mp4"
            f2 = out_dir / "02 - Second.mp4"

            stdout_lines = [
                b"FILETOOLS_PROG|downloading|500|1000|NA|2097152|12|First Video\n",
                f"FILETOOLS_FILE|{f1}\n".encode("utf-8"),
                b"FILETOOLS_PROG|downloading|1000|1000|NA|NA|NA|Second Video\n",
                f"FILETOOLS_FILE|{f2}\n".encode("utf-8"),
            ]
            # Real yt-dlp writes postprocess templates to stderr when --print enables quiet mode.
            stderr_lines = [
                b"FILETOOLS_PP|started|First Video\n",
                b"FILETOOLS_PP|finished|Second Video\n",
            ]

            async def _factory(*cmd, **kwargs):
                return _FakeAsyncProcess(stdout_lines=stdout_lines, stderr_lines=stderr_lines, returncode=0)

            svc = YtService(
                base,
                async_process_factory=_factory,
                ffmpeg_resolver=lambda: "C:/ffmpeg.exe",
            )
            progress_events = []
            produced = await svc.run_download(
                url="https://www.youtube.com/playlist?list=PL123",
                mode="best_mp4",
                output_dir=out_dir,
                is_playlist=True,
                on_progress=progress_events.append,
            )

            # Must preserve ALL playlist videos, not wipe prior items on postprocessing
            self.assertEqual(produced, [f1, f2])
            self.assertTrue(any(e["status"] == "downloading" and e["percent"] == 50 and e["speed"] == "2.0 MB/s" for e in progress_events))
            self.assertTrue(any(e["status"] == "processing" for e in progress_events))

    async def test_run_download_cancel_event_kills_process_and_raises_cancelled(self):
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            proc = _FakeAsyncProcess(
                stdout_lines=[b"FILETOOLS_PROG|downloading|100|1000|NA|1024|10|Demo\n"] * 20,
                delay=0.1,
            )

            async def _factory(*cmd, **kwargs):
                return proc

            svc = YtService(base, async_process_factory=_factory, ffmpeg_resolver=lambda: "C:/ffmpeg.exe")
            cancel_evt = asyncio.Event()

            async def _trigger():
                await asyncio.sleep(0.05)
                cancel_evt.set()

            asyncio.create_task(_trigger())
            with patch("proc_utils.kill_process_tree"):
                with self.assertRaises(YtDownloadCancelled):
                    await svc.run_download(
                        url="https://www.youtube.com/watch?v=dQw4w9WgXcQ",
                        mode="best_mp4",
                        output_dir=base,
                        is_playlist=False,
                        cancel_event=cancel_evt,
                    )
            self.assertTrue(proc.killed)


if __name__ == "__main__":
    unittest.main()
