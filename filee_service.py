import asyncio
import json
import os
import platform
import shutil
import subprocess
import tempfile
import threading
import urllib.request
import zipfile
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional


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


@dataclass
class FormatInfo:
    ext: str
    needs_engines: List[str]


class FileeService:
    def __init__(self, base_dir: Path):
        self.base_dir = Path(base_dir).resolve()
        self.bin_dir = self.base_dir / "bin" / "filee"
        self._format_cache: Dict[str, Dict[str, Any]] = {}
        self._install_lock = threading.Lock()

    def clear_cache(self) -> None:
        self._format_cache.clear()

    def _find_exe_in_dir(self, directory: Path) -> Optional[Path]:
        if not directory.is_dir():
            return None
        # Official Windows Filee ships BOTH Filee.exe (GUI) and filee-cli.exe (CLI).
        # Because NTFS is case-insensitive, never match GUI "Filee.exe" via "filee.exe".
        cli_direct = directory / "filee-cli.exe"
        if cli_direct.is_file():
            return cli_direct

        cli_candidates: List[Path] = []
        exact_lowercase_candidates: List[Path] = []
        for p in directory.rglob("*.exe"):
            if p.name.lower() == "filee-cli.exe":
                cli_candidates.append(p)
            elif p.name == "filee.exe":
                # Exact lowercase only; skips GUI "Filee.exe"
                exact_lowercase_candidates.append(p)

        if cli_candidates:
            cli_candidates.sort(key=lambda x: len(x.parts))
            return cli_candidates[0]
        if exact_lowercase_candidates:
            exact_lowercase_candidates.sort(key=lambda x: len(x.parts))
            return exact_lowercase_candidates[0]
        return None

    def _discover_executable(self) -> tuple[Optional[Path], Optional[str]]:
        # 1. Project Portable directory
        portable = self._find_exe_in_dir(self.bin_dir)
        if portable:
            return portable, "portable"

        # 2. System PATH (prefer filee-cli over filee wrapper)
        for cmd_name in ("filee-cli", "filee"):
            which = shutil.which(cmd_name)
            if which:
                p = Path(which)
                # If PATH points to a wrapper or Filee.exe, prefer sibling filee-cli.exe if present
                sibling_cli = p.parent / "filee-cli.exe"
                if sibling_cli.is_file():
                    return sibling_cli, "path"
                return p, "path"

        # 3. Standard Windows per-user install locations
        local_app = os.environ.get("LOCALAPPDATA")
        if local_app:
            for sub in ("Programs\\Filee", "Filee"):
                found = self._find_exe_in_dir(Path(local_app) / sub)
                if found:
                    return found, "localappdata"

        return None, None

    def _query_version(self, exe: Path) -> Optional[str]:
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        for args in ([str(exe), "--version"], [str(exe), "version"]):
            try:
                res = subprocess.run(
                    args,
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    creationflags=creationflags,
                    timeout=8,
                )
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
        version = self._query_version(exe)
        return FileeStatus(
            installed=True,
            executable=str(exe),
            source=source,
            version=version,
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

        # Fallback: any Windows portable zip (avoiding arm64 on x64)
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
                with urllib.request.urlopen(req, timeout=30) as resp:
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
                    with urllib.request.urlopen(dl_req, timeout=300) as resp, open(zip_path, "wb") as out_f:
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

                # Preserve existing portable downloaded engines in bin/filee/data if upgrading
                preserved_data = None
                existing_data = self.bin_dir / "data"
                if existing_data.is_dir():
                    preserved_data = self.base_dir / "bin" / "filee_data_backup"
                    if preserved_data.exists():
                        shutil.rmtree(preserved_data, ignore_errors=True)
                    shutil.move(str(existing_data), str(preserved_data))

                try:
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
                    raise RuntimeError(f"無法更新 Filee 目錄（可能有轉檔正在執行中）：{exc}") from exc

            self.clear_cache()
            status = self.get_status()
            if not status.installed:
                raise RuntimeError("解壓縮完成，但找不到 Filee CLI 執行檔（filee-cli.exe）")

            if progress_cb:
                progress_cb(100, "Filee 安裝完成")
            return status

    def _normalize_format_payload(self, payload: Any) -> Dict[str, Any]:
        """Normalize various JSON shapes from `filee formats <ext> --json`."""
        targets: List[str] = []
        needs_engines: Dict[str, List[str]] = {}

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
                for item in raw_targets:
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
        elif isinstance(payload, list):
            for item in payload:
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

        return {"targets": targets, "needsEngines": needs_engines}

    def _query_single_format(self, ext: str) -> Dict[str, Any]:
        clean = ext.lower().lstrip(".")
        if clean in self._format_cache:
            return self._format_cache[clean]

        exe = self._require_executable()
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        res = subprocess.run(
            [str(exe), "formats", clean, "--json"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            creationflags=creationflags,
            timeout=20,
        )
        raw = (res.stdout or "").strip()
        if res.returncode != 0 and not raw:
            err_msg = (res.stderr or "").strip() or f"查詢格式 .{clean} 失敗（exit {res.returncode}）"
            raise RuntimeError(err_msg)

        try:
            payload = json.loads(raw) if raw else {}
        except json.JSONDecodeError:
            # Fallback: try finding JSON object/array in output
            payload = {}
            for line in raw.splitlines():
                parsed = self.parse_progress_line(line)
                if parsed is not None:
                    payload = parsed
                    break

        normalized = self._normalize_format_payload(payload)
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

        # Preserve order from first extension while intersecting across all extensions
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
        base_cmd: List[str]
        if exe.suffix.lower() in (".cmd", ".bat"):
            base_cmd = ["cmd.exe", "/c", str(exe)]
        else:
            base_cmd = [str(exe)]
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

    def _kill_process_tree(self, pid: int) -> None:
        if os.name == "nt":
            creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
            try:
                subprocess.run(
                    ["taskkill", "/F", "/T", "/PID", str(pid)],
                    capture_output=True,
                    creationflags=creationflags,
                    timeout=5,
                )
            except Exception:
                pass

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
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        proc = await asyncio.create_subprocess_exec(
            *cmd,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            limit=4 * 1024 * 1024,
            creationflags=creationflags,
        )

        last_error: Optional[str] = None
        stderr_lines: List[str] = []

        async def _read_stream(stream: Optional[asyncio.StreamReader], is_stderr: bool) -> None:
            nonlocal last_error
            if stream is None:
                return
            while True:
                try:
                    raw = await stream.readline()
                except ValueError:
                    # Handle overlong line (> limit) without crashing conversion
                    continue
                if not raw:
                    break
                text = raw.decode("utf-8", errors="replace").strip()
                if not text:
                    continue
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

        reader_tasks = [
            asyncio.create_task(_read_stream(proc.stdout, False)),
            asyncio.create_task(_read_stream(proc.stderr, True)),
        ]

        async def _watch_cancel() -> None:
            if cancel_event is None:
                return
            await cancel_event.wait()
            if proc.returncode is None:
                # Kill entire process tree on Windows so child encoders (ffmpeg/soffice) release locks
                await asyncio.to_thread(self._kill_process_tree, proc.pid)
                try:
                    proc.kill()
                except ProcessLookupError:
                    pass
            for rt in reader_tasks:
                if not rt.done():
                    rt.cancel()

        watcher = asyncio.create_task(_watch_cancel()) if cancel_event else None

        try:
            await asyncio.gather(*reader_tasks, return_exceptions=True)
            returncode = await proc.wait()
        finally:
            if watcher and not watcher.done():
                watcher.cancel()
                try:
                    await watcher
                except asyncio.CancelledError:
                    pass

        if cancel_event and cancel_event.is_set():
            raise asyncio.CancelledError("轉檔已取消")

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
