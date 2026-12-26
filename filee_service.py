import asyncio
import json
import os
import platform
import shutil
import tempfile
import threading
import urllib.request
import zipfile
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from proc_utils import run_sync_command, stream_process_lines

GITHUB_LATEST_RELEASE_API = "https://api.github.com/repos/KnifeLemon/Filee/releases/latest"
USER_AGENT = "FileTools-Local-Toolkit/2.0"


@dataclass
class FileeStatus:
    installed: bool
    executable: Optional[str] = None
    source: Optional[str] = None  # "portable" | "path" | "localappdata" | None
    version: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


class FileeService:
    def __init__(
        self,
        base_dir: Path,
        *,
        sync_runner: Optional[Callable[..., Any]] = None,
        async_process_factory: Optional[Any] = None,
        http_opener: Optional[Callable[..., Any]] = None,
    ):
        self.base_dir = Path(base_dir).resolve()
        self.bin_dir = self.base_dir / "bin" / "filee"
        self._sync_runner = sync_runner or run_sync_command
        self._async_process_factory = async_process_factory
        self._http_opener = http_opener or urllib.request.urlopen
        self._format_cache: Dict[str, Dict[str, Any]] = {}
        self._cache_lock = threading.Lock()
        self._install_lock = threading.Lock()

    def clear_cache(self) -> None:
        with self._cache_lock:
            self._format_cache.clear()

    def _find_exe_in_dir(self, directory: Path) -> Optional[Path]:
        if not directory.is_dir():
            return None
        # NTFS is case-insensitive; never match GUI "Filee.exe" via lowercase comparison.
        cli_direct = directory / "filee-cli.exe"
        if cli_direct.is_file():
            return cli_direct

        cli_candidates: List[Path] = []
        exact_lowercase_candidates: List[Path] = []
        for p in directory.rglob("*.exe"):
            if p.name.lower() == "filee-cli.exe":
                cli_candidates.append(p)
            elif p.name == "filee.exe":
                exact_lowercase_candidates.append(p)

        if cli_candidates:
            cli_candidates.sort(key=lambda x: len(x.parts))
            return cli_candidates[0]
        if exact_lowercase_candidates:
            exact_lowercase_candidates.sort(key=lambda x: len(x.parts))
            return exact_lowercase_candidates[0]
        return None

    def _discover_executable(self) -> tuple[Optional[Path], Optional[str]]:
        portable = self._find_exe_in_dir(self.bin_dir)
        if portable:
            return portable, "portable"

        for cmd_name in ("filee-cli", "filee"):
            which = shutil.which(cmd_name)
            if which:
                p = Path(which)
                sibling_cli = p.parent / "filee-cli.exe"
                if sibling_cli.is_file():
                    return sibling_cli, "path"
                return p, "path"

        local_app = os.environ.get("LOCALAPPDATA")
        if local_app:
            for sub in ("Programs\\Filee", "Filee"):
                found = self._find_exe_in_dir(Path(local_app) / sub)
                if found:
                    return found, "localappdata"

        return None, None

    def _query_version(self, exe: Path) -> Optional[str]:
        for args in ([str(exe), "--version"], [str(exe), "version"]):
            try:
                res = self._sync_runner(args, timeout=8)
                out = (res.stdout or res.stderr or "").strip()
                if res.returncode == 0 and out:
                    return out.splitlines()[0].strip()[:64]
            except Exception:
                continue
        return None

    def get_status(self) -> FileeStatus:
        exe, source = self._discover_executable()
        if not exe:
            return FileeStatus(installed=False)
        return FileeStatus(
            installed=True,
            executable=str(exe),
            source=source,
            version=self._query_version(exe),
        )

    def _require_executable(self) -> Path:
        exe, _ = self._discover_executable()
        if not exe:
            raise RuntimeError("尚未安裝 Filee，請先點擊「一鍵下載 Filee Portable 版」或透過 winget 安裝")
        return exe

    def _select_portable_asset(self, assets: List[Dict[str, Any]]) -> Dict[str, Any]:
        machine = platform.machine().lower()
        is_arm64 = "arm64" in machine or "aarch64" in machine

        preferred_keywords = ["win-arm64-portable", "arm64-portable"] if is_arm64 else ["win-portable", "win-x64-portable"]
        for kw in preferred_keywords:
            for asset in assets:
                name = str(asset.get("name", "")).lower()
                if name.endswith(".zip") and kw in name:
                    return asset

        for asset in assets:
            name = str(asset.get("name", "")).lower()
            if name.endswith(".zip") and "win" in name and "portable" in name:
                if not is_arm64 and "arm64" in name:
                    continue
                return asset

        raise RuntimeError("在 GitHub Releases 找不到適用的 Windows Portable ZIP 檔案")

    def install_portable(
        self, progress_cb: Optional[Callable[[int, str], None]] = None
    ) -> FileeStatus:
        with self._install_lock:
            if progress_cb:
                progress_cb(5, "正在查詢 Filee 最新版本...")

            req = urllib.request.Request(
                GITHUB_LATEST_RELEASE_API,
                headers={"User-Agent": USER_AGENT, "Accept": "application/vnd.github+json"},
            )
            try:
                with self._http_opener(req, timeout=30) as resp:
                    release = json.loads(resp.read().decode("utf-8"))
            except Exception as exc:
                raise RuntimeError(f"無法連線至 GitHub 查詢 Filee 版本：{exc}") from exc

            assets = release.get("assets") or []
            asset = self._select_portable_asset(assets)
            download_url = asset.get("browser_download_url")
            asset_name = Path(str(asset.get("name") or "filee-portable.zip")).name
            if not download_url:
                raise RuntimeError("無法取得 Filee 下載連結")

            if progress_cb:
                progress_cb(15, f"正在下載 {asset_name}...")

            with tempfile.TemporaryDirectory(prefix="filee_dl_") as td:
                zip_path = Path(td) / asset_name
                dl_req = urllib.request.Request(download_url, headers={"User-Agent": USER_AGENT})
                try:
                    with self._http_opener(dl_req, timeout=300) as resp, open(zip_path, "wb") as out_f:
                        total = int(resp.headers.get("Content-Length") or 0)
                        downloaded = 0
                        while True:
                            chunk = resp.read(256 * 1024)
                            if not chunk:
                                break
                            out_f.write(chunk)
                            downloaded += len(chunk)
                            if progress_cb and total > 0:
                                pct = 15 + int((downloaded / total) * 65)
                                progress_cb(min(80, pct), f"正在下載 {asset_name}...")
                except Exception as exc:
                    raise RuntimeError(f"下載 Filee 失敗：{exc}") from exc

                if progress_cb:
                    progress_cb(85, "正在解壓縮 Filee...")

                staging_dir = self.base_dir / "bin" / "filee_staging"
                if staging_dir.exists():
                    shutil.rmtree(staging_dir, ignore_errors=True)
                staging_dir.mkdir(parents=True, exist_ok=True)

                try:
                    with zipfile.ZipFile(zip_path, "r") as zf:
                        staging_resolved = staging_dir.resolve()
                        for member in zf.infolist():
                            dest = (staging_dir / member.filename).resolve()
                            if not dest.is_relative_to(staging_resolved):
                                raise RuntimeError("壓縮檔包含不安全的路徑")
                        zf.extractall(staging_dir)
                except Exception as exc:
                    shutil.rmtree(staging_dir, ignore_errors=True)
                    raise RuntimeError(f"解壓縮 Filee 失敗：{exc}") from exc

                preserved_data: Optional[Path] = None
                existing_data = self.bin_dir / "data"
                try:
                    if existing_data.is_dir():
                        preserved_data = self.base_dir / "bin" / "filee_data_backup"
                        if preserved_data.exists():
                            shutil.rmtree(preserved_data, ignore_errors=True)
                        shutil.move(str(existing_data), str(preserved_data))

                    if self.bin_dir.exists():
                        shutil.rmtree(self.bin_dir)
                    self.bin_dir.parent.mkdir(parents=True, exist_ok=True)
                    staging_dir.rename(self.bin_dir)
                    if preserved_data and preserved_data.is_dir():
                        target_data = self.bin_dir / "data"
                        if not target_data.exists():
                            shutil.move(str(preserved_data), str(target_data))
                except OSError as exc:
                    shutil.rmtree(staging_dir, ignore_errors=True)
                    backup_note = ""
                    if preserved_data and preserved_data.is_dir():
                        if self.bin_dir.is_dir() and not (self.bin_dir / "data").exists():
                            try:
                                shutil.move(str(preserved_data), str(self.bin_dir / "data"))
                            except OSError:
                                backup_note = f"（原有引擎備份保留於 {preserved_data}）"
                        else:
                            backup_note = f"（原有引擎備份保留於 {preserved_data}）"
                    raise RuntimeError(f"無法更新 Filee 目錄（可能有轉檔正在執行中）：{exc}{backup_note}") from exc

            self.clear_cache()
            status = self.get_status()
            if not status.installed:
                raise RuntimeError("解壓縮完成，但找不到 Filee CLI 執行檔（filee-cli.exe）")

            if progress_cb:
                progress_cb(100, "Filee 安裝完成")
            return status

    def _normalize_format_payload(self, payload: Any) -> Dict[str, Any]:
        targets: List[str] = []
        needs_engines: Dict[str, List[str]] = {}

        def _consume_list(items: List[Any]) -> None:
            for item in items:
                if isinstance(item, str):
                    ext = item.lower().lstrip(".")
                    if ext and ext not in targets:
                        targets.append(ext)
                elif isinstance(item, dict):
                    ext = str(item.get("ext") or item.get("format") or item.get("name") or "").lower().lstrip(".")
                    if ext and ext not in targets:
                        targets.append(ext)
                    eng = item.get("needsEngines") or item.get("needs_engines") or item.get("engines")
                    if ext and isinstance(eng, list):
                        needs_engines[ext] = [str(e) for e in eng]

        if isinstance(payload, dict):
            raw_needs = payload.get("needsEngines") or payload.get("needs_engines") or {}
            if isinstance(raw_needs, dict):
                for k, v in raw_needs.items():
                    ext_k = str(k).lower().lstrip(".")
                    if isinstance(v, list):
                        needs_engines[ext_k] = [str(e) for e in v]
                    elif isinstance(v, str) and v:
                        needs_engines[ext_k] = [v]

            raw_targets = (
                payload.get("targets")
                or payload.get("formats")
                or payload.get("to")
                or payload.get("outputs")
                or []
            )
            if isinstance(raw_targets, list):
                _consume_list(raw_targets)
        elif isinstance(payload, list):
            _consume_list(payload)

        return {"targets": targets, "needsEngines": needs_engines}

    def _query_single_format(self, ext: str) -> Dict[str, Any]:
        clean = ext.lower().lstrip(".")
        with self._cache_lock:
            cached = self._format_cache.get(clean)
            if cached is not None:
                return cached

        exe = self._require_executable()
        res = self._sync_runner([str(exe), "formats", clean, "--json"], timeout=20)
        raw = (res.stdout or "").strip()
        if res.returncode != 0 and not raw:
            err_msg = (res.stderr or "").strip() or f"查詢格式 .{clean} 失敗（exit {res.returncode}）"
            raise RuntimeError(err_msg)

        try:
            payload = json.loads(raw) if raw else {}
        except json.JSONDecodeError:
            payload = {}
            for line in raw.splitlines():
                parsed = self.parse_progress_line(line)
                if parsed is not None:
                    payload = parsed
                    break

        normalized = self._normalize_format_payload(payload)
        with self._cache_lock:
            self._format_cache[clean] = normalized
        return normalized

    def get_formats_for_extensions(self, exts: List[str]) -> Dict[str, Any]:
        cleaned: List[str] = []
        for e in exts:
            c = str(e).strip().lower().lstrip(".")
            if c and c not in cleaned:
                cleaned.append(c)

        if not cleaned:
            return {"common_targets": [], "per_extension": {}, "has_common": False}

        per_extension: Dict[str, List[str]] = {}
        needs_per_ext: Dict[str, Dict[str, List[str]]] = {}

        for ext in cleaned:
            data = self._query_single_format(ext)
            per_extension[ext] = list(data.get("targets", []))
            needs_per_ext[ext] = dict(data.get("needsEngines", {}))

        first_targets = per_extension[cleaned[0]]
        common_set = set(first_targets)
        for ext in cleaned[1:]:
            common_set &= set(per_extension[ext])

        common_targets: List[Dict[str, Any]] = []
        for target in first_targets:
            if target in common_set:
                engines: List[str] = []
                for ext in cleaned:
                    for eng in needs_per_ext[ext].get(target, []):
                        if eng not in engines:
                            engines.append(eng)
                common_targets.append({"ext": target, "needs_engines": engines})

        return {
            "common_targets": common_targets,
            "per_extension": per_extension,
            "has_common": len(common_targets) > 0,
        }

    def parse_progress_line(self, line: str) -> Optional[Dict[str, Any]]:
        text = (line or "").strip()
        if not text or not (text.startswith("{") and text.endswith("}")):
            return None
        try:
            obj = json.loads(text)
        except json.JSONDecodeError:
            return None
        if not isinstance(obj, dict):
            return None

        result: Dict[str, Any] = dict(obj)
        if "percent" not in result:
            for key in ("fraction", "progress", "percentage"):
                if key in result and isinstance(result[key], (int, float)):
                    val = float(result[key])
                    if key == "fraction" or (0.0 < val <= 1.0):
                        result["percent"] = max(0, min(100, int(round(val * 100))))
                    else:
                        result["percent"] = max(0, min(100, int(round(val))))
                    break
        return result

    def _build_convert_cmd(
        self,
        exe: Path,
        input_path: Path,
        target_ext: str,
        output_dir: Path,
        quality: Optional[int] = None,
    ) -> List[str]:
        base_cmd = ["cmd.exe", "/c", str(exe)] if exe.suffix.lower() in (".cmd", ".bat") else [str(exe)]
        cmd = base_cmd + [
            "convert",
            str(input_path),
            "--to",
            target_ext.lower().lstrip("."),
            "-o",
            str(output_dir),
            "--json",
        ]
        if quality is not None:
            cmd.extend(["--quality", str(int(quality))])
        return cmd

    async def run_convert(
        self,
        input_path: Path,
        target_ext: str,
        output_dir: Path,
        quality: Optional[int] = None,
        on_progress: Optional[Callable[[Dict[str, Any]], None]] = None,
        cancel_event: Optional[asyncio.Event] = None,
    ) -> List[Path]:
        exe = self._require_executable()
        output_dir.mkdir(parents=True, exist_ok=True)
        before_files = {p.resolve() for p in output_dir.iterdir() if p.is_file()}

        cmd = self._build_convert_cmd(exe, input_path, target_ext, output_dir, quality)
        last_error: Optional[str] = None
        stderr_lines: List[str] = []

        def _on_line(text: str, is_stderr: bool) -> None:
            nonlocal last_error
            if is_stderr:
                stderr_lines.append(text)
                if len(stderr_lines) > 30:
                    stderr_lines.pop(0)
            parsed = self.parse_progress_line(text)
            if parsed:
                if parsed.get("error"):
                    last_error = str(parsed["error"])
                if on_progress:
                    on_progress(parsed)

        returncode = await stream_process_lines(
            cmd,
            on_line=_on_line,
            cancel_event=cancel_event,
            process_factory=self._async_process_factory,
        )

        if returncode != 0:
            stderr_tail = " | ".join(stderr_lines[-3:]) if stderr_lines else ""
            if last_error:
                detail = f"{last_error}（exit {returncode}）"
            elif stderr_tail:
                detail = f"Filee 轉檔失敗（exit {returncode}）：{stderr_tail}"
            else:
                detail = f"Filee 轉檔失敗（exit {returncode}）"
            raise RuntimeError(detail)

        after_files = [
            p for p in output_dir.iterdir() if p.is_file() and p.resolve() not in before_files
        ]
        if not after_files:
            expected = output_dir / f"{input_path.stem}.{target_ext.lower().lstrip('.')}"
            if expected.is_file():
                after_files = [expected]
            else:
                raise RuntimeError("轉檔程序結束，但找不到輸出檔案")

        return after_files
