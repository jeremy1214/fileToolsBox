import asyncio
import io
import tempfile
import unittest
import zipfile
from pathlib import Path

from convert_jobs import ConvertJobManager, sanitize_filename
from filee_service import FileeStatus


class FakeUpload:
    def __init__(self, filename: str, data: bytes):
        self.filename = filename
        self._buf = io.BytesIO(data)

    async def read(self, size: int = -1) -> bytes:
        return self._buf.read(size)


class FakeFileeService:
    def __init__(self, fail_on=None, delay: float = 0.0, installed: bool = True):
        self.fail_on = fail_on or set()
        self.delay = delay
        self.installed = installed

    def get_status(self):
        return FileeStatus(
            installed=self.installed,
            executable="fake-filee" if self.installed else None,
            source="portable" if self.installed else None,
            version="1.0.0" if self.installed else None,
        )

    async def run_convert(
        self,
        input_path,
        target_ext,
        output_dir,
        quality=None,
        on_progress=None,
        cancel_event=None,
    ):
        if self.delay:
            await asyncio.sleep(self.delay)
        if cancel_event and cancel_event.is_set():
            raise asyncio.CancelledError()
        if input_path.name in self.fail_on:
            raise RuntimeError(f"failed on {input_path.name}")
        if on_progress:
            on_progress({"percent": 50, "message": "converting"})
        out = output_dir / f"{input_path.stem}.{target_ext}"
        out.write_bytes(b"converted:" + input_path.read_bytes())
        return [out]


class TestConvertJobs(unittest.IsolatedAsyncioTestCase):
    def test_sanitize_filename_strips_traversal_and_preserves_cjk(self):
        self.assertEqual(sanitize_filename("../../重要影片 01.mov"), "重要影片 01.mov")
        self.assertEqual(sanitize_filename("bad:name*?.mov"), "bad_name__.mov")

    async def test_create_job_rejects_missing_filee_before_writing_temp_files(self):
        with tempfile.TemporaryDirectory() as td:
            temp_root = Path(td) / "tmp"
            mgr = ConvertJobManager(FakeFileeService(installed=False), temp_root=temp_root)
            with self.assertRaises(ValueError):
                await mgr.create_job([FakeUpload("huge.mov", b"123456")], "mp4", "download")
            self.assertFalse(temp_root.exists())
            await mgr.shutdown()

    async def test_local_folder_mode_incremental_move_and_partial_success(self):
        with tempfile.TemporaryDirectory() as td:
            temp_root = Path(td) / "tmp"
            out_dir = Path(td) / "out"
            out_dir.mkdir()
            (out_dir / "a.mp4").write_bytes(b"existing")

            mgr = ConvertJobManager(FakeFileeService(fail_on={"b.mov"}), temp_root=temp_root)
            snap = await mgr.create_job(
                uploads=[
                    FakeUpload("a.mov", b"111"),
                    FakeUpload("b.mov", b"222"),
                    FakeUpload("a.mov", b"333"),
                ],
                target_ext="mp4",
                output_mode="local_folder",
                output_dir=str(out_dir),
            )
            await mgr.wait_job(snap["job_id"])
            final = mgr.get_job(snap["job_id"])

            self.assertEqual(final["status"], "partial")
            self.assertEqual(final["succeeded_count"], 2)
            self.assertEqual(final["failed_count"], 1)
            self.assertEqual((out_dir / "a.mp4").read_bytes(), b"existing")
            self.assertTrue((out_dir / "a_1.mp4").exists())
            produced = [p.name for p in out_dir.iterdir() if p.is_file()]
            self.assertEqual(len(produced), 3)
            self.assertFalse((temp_root / snap["job_id"]).exists())
            await mgr.shutdown()

    async def test_browser_download_mode_single_and_zip(self):
        with tempfile.TemporaryDirectory() as td:
            mgr = ConvertJobManager(FakeFileeService(), temp_root=Path(td) / "tmp")
            s1 = await mgr.create_job([FakeUpload("clip.mov", b"abc")], "mp4", "download")
            await mgr.wait_job(s1["job_id"])
            path1, name1, mime1 = mgr.prepare_download(s1["job_id"])
            self.assertEqual(name1, "clip.mp4")
            self.assertTrue(path1.exists())

            s2 = await mgr.create_job(
                [FakeUpload("c1.mov", b"1"), FakeUpload("c2.mov", b"2")],
                "mp4",
                "download",
            )
            await mgr.wait_job(s2["job_id"])
            path2, name2, mime2 = mgr.prepare_download(s2["job_id"])
            self.assertTrue(name2.endswith(".zip"))
            self.assertEqual(mime2, "application/zip")
            await mgr.shutdown()

    async def test_prepare_download_concurrent_zip_creation_is_atomic(self):
        with tempfile.TemporaryDirectory() as td:
            temp_root = Path(td) / "tmp"
            mgr = ConvertJobManager(FakeFileeService(), temp_root=temp_root)
            snap = await mgr.create_job(
                [FakeUpload("c1.mov", b"1" * 1024), FakeUpload("c2.mov", b"2" * 1024)],
                "mp4",
                "download",
            )
            await mgr.wait_job(snap["job_id"])

            results = await asyncio.gather(
                *[asyncio.to_thread(mgr.prepare_download, snap["job_id"]) for _ in range(6)]
            )
            zip_path = results[0][0]
            for path, name, mime in results:
                self.assertEqual(path, zip_path)
                self.assertEqual(mime, "application/zip")
                with zipfile.ZipFile(path, "r") as zf:
                    self.assertEqual(sorted(zf.namelist()), ["c1.mp4", "c2.mp4"])
            tmp_leftovers = list((temp_root / snap["job_id"]).glob("*.tmp"))
            self.assertEqual(tmp_leftovers, [])
            await mgr.shutdown()

    async def test_cancel_job_stops_remaining_files_and_cleans_queued_inputs(self):
        with tempfile.TemporaryDirectory() as td:
            temp_root = Path(td) / "tmp"
            mgr = ConvertJobManager(FakeFileeService(delay=0.15), temp_root=temp_root)
            snap = await mgr.create_job(
                [FakeUpload("f1.mov", b"1"), FakeUpload("f2.mov", b"2")],
                "mp4",
                "download",
            )
            await asyncio.sleep(0.05)
            await mgr.cancel_job(snap["job_id"])
            await mgr.wait_job(snap["job_id"])
            final = mgr.get_job(snap["job_id"])
            self.assertEqual(final["status"], "cancelled")
            input_dir = temp_root / snap["job_id"] / "input"
            remaining_inputs = list(input_dir.iterdir()) if input_dir.exists() else []
            self.assertEqual(remaining_inputs, [])
            await mgr.shutdown()


if __name__ == "__main__":
    unittest.main()
