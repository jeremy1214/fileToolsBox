import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import convert_jobs
import local_fs
import yt_jobs


class TestLocalFs(unittest.TestCase):
    def test_feature_defaults_moved_out_of_local_fs(self):
        self.assertFalse(hasattr(local_fs, "default_output_dir"))
        self.assertFalse(hasattr(local_fs, "default_yt_download_dir"))
        self.assertEqual(convert_jobs.default_convert_output_dir(), Path.home() / "Downloads" / "FileTools_Output")
        self.assertEqual(yt_jobs.default_yt_download_dir(), Path.home() / "Downloads")

    def test_pick_folder_script_uses_custom_title_and_escapes_quotes(self):
        default_script = local_fs.build_pick_folder_ps_script()
        self.assertIn("選擇輸出資料夾", default_script)

        custom = local_fs.build_pick_folder_ps_script(title="選擇 YouTube '下載' 資料夾")
        self.assertIn("選擇 YouTube ''下載'' 資料夾", custom)

    def test_resolve_unique_path_disambiguates_collisions(self):
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            self.assertEqual(local_fs.resolve_unique_path(d, "影片.mp4"), d / "影片.mp4")
            (d / "影片.mp4").write_bytes(b"1")
            self.assertEqual(local_fs.resolve_unique_path(d, "影片.mp4"), d / "影片_1.mp4")
            (d / "影片_1.mp4").write_bytes(b"2")
            self.assertEqual(local_fs.resolve_unique_path(d, "影片.mp4"), d / "影片_2.mp4")

    def test_validate_output_dir_creates_missing_and_rejects_file_or_empty(self):
        with tempfile.TemporaryDirectory() as td:
            new_dir = Path(td) / "sub" / "out"
            resolved = local_fs.validate_output_dir(str(new_dir), create=True)
            self.assertTrue(resolved.is_dir())

            file_path = Path(td) / "not_a_dir.txt"
            file_path.write_text("x", encoding="utf-8")
            with self.assertRaises(ValueError):
                local_fs.validate_output_dir(str(file_path), create=True)
            with self.assertRaises(ValueError):
                local_fs.validate_output_dir("   ", create=True)

    def test_open_folder_rejects_missing_or_file(self):
        with tempfile.TemporaryDirectory() as td:
            f = Path(td) / "a.txt"
            f.write_text("x", encoding="utf-8")
            with self.assertRaises(ValueError):
                local_fs.open_folder_in_explorer(str(f))
            with self.assertRaises(ValueError):
                local_fs.open_folder_in_explorer(str(Path(td) / "missing"))
            with patch("local_fs.os.startfile") as mock_start:
                res = local_fs.open_folder_in_explorer(td)
                self.assertEqual(res, Path(td).resolve())
                mock_start.assert_called_once_with(str(Path(td).resolve()))


if __name__ == "__main__":
    unittest.main()
