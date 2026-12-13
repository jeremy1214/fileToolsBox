import asyncio
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from filee_service import FileeService


class TestFileeService(unittest.TestCase):
    def test_discovery_prefers_filee_cli_over_gui_filee_exe(self):
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            bin_dir = base / "bin" / "filee"
            bin_dir.mkdir(parents=True)
            # Official Portable ZIP ships BOTH Filee.exe (GUI) and filee-cli.exe (CLI)
            (bin_dir / "Filee.exe").write_bytes(b"gui")
            cli_exe = bin_dir / "filee-cli.exe"
            cli_exe.write_bytes(b"cli")
            svc = FileeService(base)
            with patch.object(svc, "_query_version", return_value="1.2.3"):
                status = svc.get_status()
            self.assertTrue(status.installed)
            self.assertEqual(status.source, "portable")
            self.assertEqual(Path(status.executable).resolve(), cli_exe.resolve())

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
            svc = FileeService(Path(td))
            fake_map = {
                "mov": {
                    "targets": ["mp4", "webm", "gif"],
                    "needsEngines": {"mp4": ["ffmpeg"], "webm": ["ffmpeg"]},
                },
                "avi": {
                    "targets": ["mp4", "mkv"],
                    "needsEngines": {"mp4": ["ffmpeg"]},
                },
                "xlsx": {
                    "targets": ["pdf", "csv"],
                    "needsEngines": {"pdf": ["libreoffice"]},
                },
            }
            with patch.object(svc, "_query_single_format", side_effect=lambda e: fake_map[e]):
                res = svc.get_formats_for_extensions(["mov", "avi"])
                self.assertTrue(res["has_common"])
                self.assertEqual([t["ext"] for t in res["common_targets"]], ["mp4"])
                self.assertEqual(res["common_targets"][0]["needs_engines"], ["ffmpeg"])

                empty = svc.get_formats_for_extensions(["mov", "xlsx"])
                self.assertFalse(empty["has_common"])
                self.assertEqual(empty["common_targets"], [])
                self.assertIn("mov", empty["per_extension"])
                self.assertIn("xlsx", empty["per_extension"])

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
            inp = base / "a.mov"
            inp.write_bytes(b"x")
            out_dir = base / "out"
            svc = FileeService(base)
            # Run python -c to emit non-JSON stderr and exit 7
            with patch.object(svc, "_require_executable", return_value=Path(sys.executable)):
                # Patch command builder indirectly by mocking _build_convert_cmd
                with patch.object(
                    svc,
                    "_build_convert_cmd",
                    return_value=[
                        sys.executable,
                        "-c",
                        "import sys; sys.stderr.write('diag line\\nactual failure detail\\n'); sys.exit(7)",
                    ],
                ):
                    with self.assertRaises(RuntimeError) as ctx:
                        await svc.run_convert(inp, "mp4", out_dir)
            msg = str(ctx.exception)
            self.assertIn("7", msg)
            self.assertIn("actual failure detail", msg)


if __name__ == "__main__":
    unittest.main()
