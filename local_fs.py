import base64
import os
import subprocess
import uuid
from pathlib import Path
from typing import Optional


def default_output_dir() -> Path:
    """Return the default Windows local output directory for converted files."""
    return Path.home() / "Downloads" / "FileTools_Output"


def default_yt_download_dir() -> Path:
    """Return the default Windows local output directory for YouTube downloads."""
    return Path.home() / "Downloads"


def validate_output_dir(path_str: str, create: bool = True) -> Path:
    """Validate that path_str is a writable directory (creating it if allowed)."""
    if not path_str or not path_str.strip():
        raise ValueError("請指定有效的本機輸出資料夾路徑")

    raw = os.path.expandvars(path_str.strip())
    target = Path(raw).expanduser()

    if target.exists():
        if not target.is_dir():
            raise ValueError(f"指定的路徑不是資料夾：{target}")
    else:
        if not create:
            raise ValueError(f"資料夾不存在：{target}")
        try:
            target.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            raise ValueError(f"無法建立資料夾「{target}」：{exc}") from exc

    try:
        resolved = target.resolve()
    except (OSError, RuntimeError) as exc:
        raise ValueError(f"無效的資料夾路徑「{target}」：{exc}") from exc

    # Probe write permission safely
    probe = resolved / f".filetools_write_probe_{uuid.uuid4().hex}.tmp"
    try:
        probe.write_bytes(b"")
    except OSError as exc:
        raise ValueError(f"資料夾無法寫入「{resolved}」：{exc}") from exc
    finally:
        try:
            if probe.exists():
                probe.unlink()
        except OSError:
            pass

    return resolved


def resolve_unique_path(directory: Path, filename: str) -> Path:
    """Return a non-colliding file path inside directory by appending _1, _2, ..."""
    candidate = directory / filename
    if not candidate.exists():
        return candidate

    stem = Path(filename).stem
    suffix = Path(filename).suffix
    idx = 1
    while True:
        alt = directory / f"{stem}_{idx}{suffix}"
        if not alt.exists():
            return alt
        idx += 1


def open_folder_in_explorer(path_str: str) -> Path:
    """Open an existing local directory in Windows File Explorer."""
    if not path_str or not path_str.strip():
        raise ValueError("請提供有效的資料夾路徑")

    target = Path(os.path.expandvars(path_str.strip())).expanduser()
    if not target.exists():
        raise ValueError(f"資料夾不存在：{target}")
    if not target.is_dir():
        raise ValueError(f"指定的路徑不是資料夾：{target}")

    try:
        resolved = target.resolve()
        os.startfile(str(resolved))  # type: ignore[attr-defined]
    except (OSError, RuntimeError) as exc:
        raise ValueError(f"無法開啟資料夾「{target}」：{exc}") from exc
    return resolved


def pick_folder_dialog(initial_dir: Optional[str] = None) -> Optional[str]:
    """Open a native Windows FolderBrowserDialog via PowerShell STA subprocess."""
    init_path = ""
    if initial_dir and initial_dir.strip():
        p = Path(os.path.expandvars(initial_dir.strip())).expanduser()
        if p.is_dir():
            init_path = str(p.resolve())

    escaped_init = init_path.replace("'", "''")
    ps_script = f"""
Add-Type -AssemblyName System.Windows.Forms
$owner = New-Object System.Windows.Forms.Form
$owner.TopMost = $true
$owner.StartPosition = 'CenterScreen'
$owner.Opacity = 0
$owner.ShowInTaskbar = $false
$dlg = New-Object System.Windows.Forms.FolderBrowserDialog
$dlg.Description = '選擇轉檔輸出資料夾'
$dlg.ShowNewFolderButton = $true
if ('{escaped_init}' -ne '') {{ $dlg.SelectedPath = '{escaped_init}' }}
$result = $dlg.ShowDialog($owner)
$owner.Dispose()
if ($result -eq [System.Windows.Forms.DialogResult]::OK) {{
    [Console]::OutputEncoding = [System.Text.Encoding]::UTF8
    Write-Output $dlg.SelectedPath
}}
"""
    encoded = base64.b64encode(ps_script.encode("utf-16-le")).decode("ascii")
    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    res = subprocess.run(
        ["powershell", "-NoProfile", "-STA", "-EncodedCommand", encoded],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        creationflags=creationflags,
        timeout=300,
    )
    selected = (res.stdout or "").strip()
    return selected if selected else None
