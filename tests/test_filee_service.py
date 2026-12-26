import asyncio
import io
import json
import subprocess
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

import filee_service
from filee_service import FileeService


class _FakeHttpResp:
    def __init__(self, data: bytes):
        self._buf = io.BytesIO(data)
        self.headers = {"Content-Length": str(len(data))}

    def read(self, n: int = -1) -> bytes:
        return self._buf.read(n)

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


class _FakeStream:
    def __init__(self, lines: list[bytes], delay: float = 0.0):
        self._lines = list(lines)
        self._delay = delay

    async def readline(self) -> bytes:
        if self._delay:
            await asyncio.sleep(self._delay)
        if not self._lines:
            return b""
        return self._lines.pop(0)


class _FakeAsyncProcess:
    def __init__(self, stdout_lines=None, stderr_lines=None, returncode: int = 0, delay: float = 0.0):
        self.pid = 99999
        self.stdout = _FakeStream(stdout_lines or [], delay=delay)
        self.stderr = _FakeStream(stderr_lines or [], delay=delay)
        self.returncode = None
        self._final_rc = returncode
        self.killed = False
        self._done = asyncio.Event()
        if not delay:
            self._done.set()

    def kill(self) -> None:
        self.killed = True
        self.returncode = -9
        self._done.set()

    async def wait(self) -> int:
        if not self._done.is_set():
            await self._done.wait()
        if self.returncode is None:
            self.returncode = self._final_rc
        return self.returncode


def _make_zip_bytes(entries: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for name, data in entries.items():
            zf.writestr(name, data)
    return buf.getvalue()


class TestFileeService(unittest.TestCase):
    def test_format_info_removed(self):
        self.assertFalse(hasattr(filee_service, "FormatInfo"))

    def test_discovery_prefers_filee_cli_over_gui_filee_exe(self):
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            bin_dir = base / "bin" / "filee"
            bin_dir.mkdir(parents=True)
            (bin_dir / "Filee.exe").write_bytes(b"gui")
            cli_exe = bin_dir / "filee-cli.exe"
            cli_exe.write_bytes(b"cli")

            def _runner(cmd, timeout=30.0):
                return subprocess.CompletedProcess(cmd, 0, stdout="1.2.3\n", stderr="")

            svc = FileeService(base, sync_runner=_runner)
            status = svc.get_status()
            self.assertTrue(status.installed)
            self.assertEqual(status.source, "portable")
            self.assertEqual(Path(status.executable).resolve(), cli_exe.resolve())
            self.assertEqual(status.version, "1.2.3")

    def test_discovery_ignores_gui_only_filee_exe(self):
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            bin_dir = base / "bin" / "filee"
            bin_dir.mkdir(parents=True)
            (bin_dir / "Filee.exe").write_bytes(b"gui")
            svc = FileeService(base)
            with patch("filee_service.shutil.which", return_value=None), patch.dict("os.environ", {"LOCALAPPDATA": ""}):
                status = svc.get_status()
            self.assertFalse(status.installed)

    def test_formats_intersection_and_empty_intersection(self):
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            bin_dir = base / "bin" / "filee"
            bin_dir.mkdir(parents=True)
            (bin_dir / "filee-cli.exe").write_bytes(b"cli")

            fake_map = {
                "mov": {"targets": ["mp4", "webm", "gif"], "needsEngines": {"mp4": ["ffmpeg"], "webm": ["ffmpeg"]}},
                "avi": {"targets": ["mp4", "mkv"], "needsEngines": {"mp4": ["ffmpeg"]}},
                "xlsx": {"targets": ["pdf", "csv"], "needsEngines": {"pdf": ["libreoffice"]}},
            }

            def _runner(cmd, timeout=30.0):
                ext = cmd[2]
                return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps(fake_map[ext]), stderr="")

            svc = FileeService(base, sync_runner=_runner)
            res = svc.get_formats_for_extensions(["mov", "avi"])
            self.assertTrue(res["has_common"])
            self.assertEqual([t["ext"] for t in res["common_targets"]], ["mp4"])
            self.assertEqual(res["common_targets"][0]["needs_engines"], ["ffmpeg"])

            empty = svc.get_formats_for_extensions(["mov", "xlsx"])
            self.assertFalse(empty["has_common"])
            self.assertEqual(empty["common_targets"], [])
            self.assertIn("mov", empty["per_extension"])
            self.assertIn("xlsx", empty["per_extension"])

    def test_install_portable_success_and_zip_slip_rejection(self):
        release_json = json.dumps(
            {
                "assets": [
                    {
                        "name": "filee-win-portable.zip",
                        "browser_download_url": "https://example.invalid/filee-win-portable.zip",
                    }
                ]
            }
        ).encode("utf-8")

        good_zip = _make_zip_bytes({"filee-cli.exe": b"cli-bin"})
        bad_zip = _make_zip_bytes({"../escape.exe": b"evil"})

        def _make_opener(zip_bytes: bytes):
            def _open(req, timeout=30):
                url = req.full_url if hasattr(req, "full_url") else str(req)
                if "releases/latest" in url:
                    return _FakeHttpResp(release_json)
                return _FakeHttpResp(zip_bytes)

            return _open

        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            svc = FileeService(
                base,
                http_opener=_make_opener(good_zip),
                sync_runner=lambda cmd, timeout=30.0: subprocess.CompletedProcess(cmd, 0, stdout="2.0.0\n", stderr=""),
            )
            st = svc.install_portable()
            self.assertTrue(st.installed)
            self.assertEqual(st.version, "2.0.0")
            self.assertTrue((base / "bin" / "filee" / "filee-cli.exe").is_file())

        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            svc = FileeService(base, http_opener=_make_opener(bad_zip))
            with self.assertRaises(RuntimeError) as ctx:
                svc.install_portable()
            self.assertIn("不安全", str(ctx.exception))

    def test_install_portable_restores_data_dir_when_rmtree_fails(self):
        release_json = json.dumps(
            {
                "assets": [
                    {
                        "name": "filee-win-portable.zip",
                        "browser_download_url": "https://example.invalid/filee-win-portable.zip",
                    }
                ]
            }
        ).encode("utf-8")
        good_zip = _make_zip_bytes({"filee-cli.exe": b"new-cli"})

        def _opener(req, timeout=30):
            url = req.full_url if hasattr(req, "full_url") else str(req)
            return _FakeHttpResp(release_json if "releases/latest" in url else good_zip)

        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            existing_data = base / "bin" / "filee" / "data"
            existing_data.mkdir(parents=True)
            (existing_data / "ffmpeg.exe").write_bytes(b"engine")
            (base / "bin" / "filee" / "filee-cli.exe").write_bytes(b"old-cli")

            svc = FileeService(base, http_opener=_opener)
            real_rmtree = filee_service.shutil.rmtree

            def _flaky_rmtree(path, *args, **kwargs):
                if Path(path).resolve() == (base / "bin" / "filee").resolve() and not kwargs.get("ignore_errors"):
                    raise PermissionError("file locked by running encoder")
                return real_rmtree(path, *args, **kwargs)

            with patch("filee_service.shutil.rmtree", side_effect=_flaky_rmtree):
                with self.assertRaises(RuntimeError):
                    svc.install_portable()

            # Existing engines inside bin/filee/data must be rolled back intact
            self.assertTrue((base / "bin" / "filee" / "data" / "ffmpeg.exe").is_file())
            self.assertFalse((base / "bin" / "filee_data_backup").exists())

    def test_install_portable_wraps_locked_data_move_error_as_runtime_error(self):
        release_json = json.dumps(
            {
                "assets": [
                    {
                        "name": "filee-win-portable.zip",
                        "browser_download_url": "https://example.invalid/filee-win-portable.zip",
                    }
                ]
            }
        ).encode("utf-8")
        good_zip = _make_zip_bytes({"filee-cli.exe": b"new-cli"})

        def _opener(req, timeout=30):
            url = req.full_url if hasattr(req, "full_url") else str(req)
            return _FakeHttpResp(release_json if "releases/latest" in url else good_zip)

        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            existing_data = base / "bin" / "filee" / "data"
            existing_data.mkdir(parents=True)
            (existing_data / "ffmpeg.exe").write_bytes(b"engine")

            svc = FileeService(base, http_opener=_opener)
            with patch("filee_service.shutil.move", side_effect=PermissionError("locked")):
                with self.assertRaises(RuntimeError) as ctx:
                    svc.install_portable()
            self.assertIn("無法更新 Filee 目錄", str(ctx.exception))
            self.assertTrue((existing_data / "ffmpeg.exe").is_file())

    def test_parse_progress_line_ignores_non_json_and_extracts_fraction_and_events(self):
        svc = FileeService(Path("."))
        self.assertIsNone(svc.parse_progress_line("not json output"))
        self.assertIsNone(svc.parse_progress_line(""))
        parsed = svc.parse_progress_line('{"event":"progress","percent":42,"message":"converting"}')
        self.assertEqual(parsed["percent"], 42)
        frac = svc.parse_progress_line('{"event":"progress","source":"a.mov","fraction":0.67}')
        self.assertEqual(frac["percent"], 67)
        err = svc.parse_progress_line('{"error":"unsupported format","errorKey":"cli.unsupported"}')
        self.assertEqual(err["error"], "unsupported format")


class TestFileeServiceAsync(unittest.IsolatedAsyncioTestCase):
    async def test_run_convert_failure_includes_exit_code_and_stderr(self):
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            (base / "bin" / "filee").mkdir(parents=True)
            (base / "bin" / "filee" / "filee-cli.exe").write_bytes(b"cli")
            inp = base / "a.mov"
            inp.write_bytes(b"x")
            out_dir = base / "out"

            async def _factory(*cmd, **kwargs):
                return _FakeAsyncProcess(
                    stderr_lines=[b"diag line\n", b"actual failure detail\n"],
                    returncode=7,
                )

            svc = FileeService(base, async_process_factory=_factory)
            with self.assertRaises(RuntimeError) as ctx:
                await svc.run_convert(inp, "mp4", out_dir)
            msg = str(ctx.exception)
            self.assertIn("7", msg)
            self.assertIn("actual failure detail", msg)

    async def test_run_convert_cancellation_kills_process_and_raises_cancelled(self):
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            (base / "bin" / "filee").mkdir(parents=True)
            (base / "bin" / "filee" / "filee-cli.exe").write_bytes(b"cli")
            inp = base / "a.mov"
            inp.write_bytes(b"x")
            out_dir = base / "out"

            proc = _FakeAsyncProcess(stdout_lines=[b'{"percent":10}\n'] * 20, delay=0.1)

            async def _factory(*cmd, **kwargs):
                return proc

            svc = FileeService(base, async_process_factory=_factory)
            cancel_evt = asyncio.Event()

            async def _trigger():
                await asyncio.sleep(0.05)
                cancel_evt.set()

            asyncio.create_task(_trigger())
            with patch("proc_utils.kill_process_tree"):
                with self.assertRaises(asyncio.CancelledError):
                    await svc.run_convert(inp, "mp4", out_dir, cancel_event=cancel_evt)
            self.assertTrue(proc.killed)

    async def test_outer_task_cancellation_kills_child_process(self):
        import proc_utils

        proc = _FakeAsyncProcess(stdout_lines=[b"tick\n"] * 50, delay=0.1)

        async def _factory(*cmd, **kwargs):
            return proc

        with patch("proc_utils.kill_process_tree") as mock_kill_tree:
            task = asyncio.create_task(
                proc_utils.stream_process_lines(
                    ["fake-cmd"], on_line=lambda *_: None, process_factory=_factory
                )
            )
            await asyncio.sleep(0.05)
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
            self.assertTrue(proc.killed)
            mock_kill_tree.assert_called_once_with(proc.pid)


if __name__ == "__main__":
    unittest.main()
