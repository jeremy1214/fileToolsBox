import asyncio
import tempfile
import unittest
from pathlib import Path

from yt_jobs import YtJobManager, validate_youtube_url
from yt_service import YtDownloadCancelled, YtStatus


class _MockYtService:
    def __init__(self, available: bool = True, behavior=None):
        self.available = available
        self.behavior = behavior

    def get_status(self):
        return YtStatus(available=self.available, version="2026.12.12", ffmpeg_available=self.available)

    async def run_download(self, url, mode, output_dir, is_playlist, on_progress=None, cancel_event=None):
        if self.behavior:
            return await self.behavior(url, mode, output_dir, is_playlist, on_progress, cancel_event)
        if on_progress:
            on_progress({"status": "downloading", "percent": 45, "speed": "2.5 MB/s", "eta": "00:12", "filename": "video.mp4"})
        out = Path(output_dir) / "video.mp4"
        out.write_bytes(b"mp4")
        return [out]


class TestYtJobManager(unittest.IsolatedAsyncioTestCase):
    def test_validate_youtube_url_rejects_invalid_schemes(self):
        for bad in ("", "   ", "not-a-url", "javascript:alert(1)", "file:///C:/Windows", "https://"):
            with self.assertRaises(ValueError, msg=f"should reject {bad!r}"):
                validate_youtube_url(bad)
        self.assertEqual(
            validate_youtube_url("  https://www.youtube.com/watch?v=dQw4w9WgXcQ  "),
            "https://www.youtube.com/watch?v=dQw4w9WgXcQ",
        )
        self.assertEqual(
            validate_youtube_url("https://youtu.be/dQw4w9WgXcQ"),
            "https://youtu.be/dQw4w9WgXcQ",
        )

    async def test_create_job_rejects_unavailable_service(self):
        mgr = YtJobManager(_MockYtService(available=False))
        with self.assertRaises(ValueError):
            await mgr.create_job(url="https://youtu.be/dQw4w9WgXcQ", mode="best_mp4")
        await mgr.shutdown()

    async def test_create_job_rejects_invalid_mode(self):
        mgr = YtJobManager(_MockYtService(available=True))
        with self.assertRaises(ValueError):
            await mgr.create_job(url="https://youtu.be/dQw4w9WgXcQ", mode="avi")
        await mgr.shutdown()

    async def test_create_job_and_stream_progress_to_done(self):
        with tempfile.TemporaryDirectory() as td:
            mgr = YtJobManager(_MockYtService())
            snap = await mgr.create_job(
                url="https://youtu.be/dQw4w9WgXcQ",
                mode="best_mp4",
                is_playlist=False,
                output_dir=td,
            )
            events = []
            async for ev in mgr.subscribe(snap["job_id"]):
                events.append(ev)
            await mgr.wait_job(snap["job_id"])
            self.assertEqual(events[-1]["status"], "done")
            self.assertEqual(events[-1]["percent"], 100)
            self.assertEqual(events[-1]["output_names"], ["video.mp4"])
            await mgr.shutdown()

    async def test_cancel_running_job_sets_cancelled_status(self):
        started = asyncio.Event()

        async def _blocking(url, mode, output_dir, is_playlist, on_progress, cancel_event):
            started.set()
            await cancel_event.wait()
            raise YtDownloadCancelled("cancelled")

        with tempfile.TemporaryDirectory() as td:
            mgr = YtJobManager(_MockYtService(behavior=_blocking))
            snap = await mgr.create_job(url="https://youtu.be/dQw4w9WgXcQ", output_dir=td)
            await asyncio.wait_for(started.wait(), timeout=2.0)
            await mgr.cancel_job(snap["job_id"])
            await mgr.wait_job(snap["job_id"])
            final = mgr.get_job(snap["job_id"])
            self.assertEqual(final["status"], "cancelled")
            await mgr.shutdown()

    async def test_download_exception_sets_failed_status(self):
        async def _boom(*args):
            raise RuntimeError("network error")

        with tempfile.TemporaryDirectory() as td:
            mgr = YtJobManager(_MockYtService(behavior=_boom))
            snap = await mgr.create_job(url="https://youtu.be/dQw4w9WgXcQ", output_dir=td)
            await mgr.wait_job(snap["job_id"])
            final = mgr.get_job(snap["job_id"])
            self.assertEqual(final["status"], "failed")
            self.assertIn("network error", final["error"])
            await mgr.shutdown()

    async def test_shutdown_cancels_active_jobs(self):
        started = asyncio.Event()

        async def _blocking(url, mode, output_dir, is_playlist, on_progress, cancel_event):
            started.set()
            await cancel_event.wait()
            raise YtDownloadCancelled("cancelled")

        with tempfile.TemporaryDirectory() as td:
            mgr = YtJobManager(_MockYtService(behavior=_blocking))
            snap = await mgr.create_job(url="https://youtu.be/dQw4w9WgXcQ", output_dir=td)
            await asyncio.wait_for(started.wait(), timeout=2.0)
            await mgr.shutdown()
            self.assertIsNone(mgr.get_job(snap["job_id"]))


if __name__ == "__main__":
    unittest.main()
