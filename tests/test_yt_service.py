import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

import yt_service
from yt_service import YtDownloadCancelled, YtService


class TestYtService(unittest.TestCase):
    def test_build_options_best_mp4_single(self):
        with tempfile.TemporaryDirectory() as td:
            svc = YtService(Path(td))
            out_dir = Path(td) / "out"
            with patch.object(yt_service, "_get_ffmpeg_exe", return_value="C:/ffmpeg.exe"):
                opts = svc.build_options("best_mp4", out_dir, is_playlist=False)
            self.assertEqual(opts["format"], "bv*+ba/b")
            self.assertEqual(opts["merge_output_format"], "mp4")
            self.assertTrue(opts["noplaylist"])
            self.assertTrue(opts["windowsfilenames"])
            self.assertEqual(opts["ffmpeg_location"], "C:/ffmpeg.exe")
            self.assertTrue(opts["outtmpl"].endswith("%(title)s.%(ext)s"))
            self.assertNotIn("cookiefile", opts)

    def test_build_options_1080p_and_playlist(self):
        with tempfile.TemporaryDirectory() as td:
            svc = YtService(Path(td))
            out_dir = Path(td) / "out"
            with patch.object(yt_service, "_get_ffmpeg_exe", return_value="C:/ffmpeg.exe"):
                opts = svc.build_options("1080p_mp4", out_dir, is_playlist=True)
            self.assertEqual(opts["format"], "bv*[height<=1080]+ba/b[height<=1080]/b")
            self.assertEqual(opts["merge_output_format"], "mp4")
            self.assertFalse(opts["noplaylist"])
            self.assertIn("%(playlist_title)s", opts["outtmpl"])
            self.assertIn("%(playlist_index)02d - %(title)s.%(ext)s", opts["outtmpl"])

    def test_build_options_mp3(self):
        with tempfile.TemporaryDirectory() as td:
            svc = YtService(Path(td))
            out_dir = Path(td) / "out"
            with patch.object(yt_service, "_get_ffmpeg_exe", return_value="C:/ffmpeg.exe"):
                opts = svc.build_options("mp3", out_dir, is_playlist=False)
            self.assertEqual(opts["format"], "ba/b")
            self.assertEqual(
                opts["postprocessors"],
                [
                    {
                        "key": "FFmpegExtractAudio",
                        "preferredcodec": "mp3",
                        "preferredquality": "192",
                    }
                ],
            )

    def test_build_options_with_cookie_file(self):
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            svc = YtService(base)
            cookie = base / "cookie.txt"
            cookie.write_text("", encoding="utf-8")
            with patch.object(yt_service, "_get_ffmpeg_exe", return_value="C:/ffmpeg.exe"):
                opts_empty = svc.build_options("best_mp4", base, is_playlist=False)
            self.assertNotIn("cookiefile", opts_empty)

            cookie.write_text("# Netscape HTTP Cookie File\n", encoding="utf-8")
            with patch.object(yt_service, "_get_ffmpeg_exe", return_value="C:/ffmpeg.exe"):
                opts_valid = svc.build_options("best_mp4", base, is_playlist=False)
            self.assertEqual(opts_valid["cookiefile"], str(cookie.resolve()))

    def test_build_options_invalid_mode_raises(self):
        with tempfile.TemporaryDirectory() as td:
            svc = YtService(Path(td))
            with patch.object(yt_service, "_get_ffmpeg_exe", return_value="C:/ffmpeg.exe"):
                with self.assertRaises(ValueError):
                    svc.build_options("invalid_mode", Path(td), is_playlist=False)

    def test_download_cancel_event_raises_cancelled(self):
        with tempfile.TemporaryDirectory() as td:
            svc = YtService(Path(td))
            cancel_evt = threading.Event()

            class _FakeYdl:
                def __init__(self, opts):
                    self.opts = opts

                def __enter__(self):
                    return self

                def __exit__(self, *args):
                    return False

                def download(self, urls):
                    cancel_evt.set()
                    for hook in self.opts.get("progress_hooks", []):
                        hook({"status": "downloading", "downloaded_bytes": 100, "total_bytes": 1000})

            fake_mod = MagicMock()
            fake_mod.YoutubeDL = _FakeYdl
            with patch.object(yt_service, "_import_yt_dlp", return_value=fake_mod), patch.object(
                yt_service, "_get_ffmpeg_exe", return_value="C:/ffmpeg.exe"
            ):
                with self.assertRaises(YtDownloadCancelled):
                    svc.download(
                        url="https://www.youtube.com/watch?v=dQw4w9WgXcQ",
                        mode="best_mp4",
                        output_dir=Path(td),
                        is_playlist=False,
                        cancel_event=cancel_evt,
                    )

    def test_get_status_when_ytdlp_missing(self):
        with tempfile.TemporaryDirectory() as td:
            svc = YtService(Path(td))
            with patch.object(yt_service, "_import_yt_dlp", side_effect=ImportError("no yt_dlp")):
                st = svc.get_status()
            self.assertFalse(st.available)
            self.assertIsNone(st.version)
            self.assertTrue(st.error)

    def test_update_ytdlp_rejects_concurrent_call(self):
        with tempfile.TemporaryDirectory() as td:
            svc = YtService(Path(td))
            svc._update_lock.acquire()
            try:
                with self.assertRaises(RuntimeError):
                    svc.update_ytdlp()
            finally:
                svc._update_lock.release()


if __name__ == "__main__":
    unittest.main()
