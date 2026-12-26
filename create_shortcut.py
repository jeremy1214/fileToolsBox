import base64
import subprocess
from pathlib import Path

from PIL import Image, ImageDraw

BASE_DIR = Path(__file__).resolve().parent
ICO_PATH = BASE_DIR / "app.ico"
TARGET_BAT = BASE_DIR / "start.bat"


def create_icon(path: Path) -> None:
    size = 256
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)

    # Rounded blue background
    draw.rounded_rectangle([16, 16, 240, 240], radius=52, fill=(37, 99, 235, 255))

    # White document silhouette with folded corner
    draw.polygon([(72, 54), (156, 54), (192, 90), (192, 202), (72, 202)], fill=(255, 255, 255, 255))
    draw.polygon([(156, 54), (156, 90), (192, 90)], fill=(191, 219, 254, 255))

    # Red PDF accent bar & text lines
    draw.rounded_rectangle([88, 114, 176, 146], radius=8, fill=(220, 38, 38, 255))
    draw.rounded_rectangle([88, 160, 172, 170], radius=5, fill=(148, 163, 184, 255))
    draw.rounded_rectangle([88, 178, 148, 188], radius=5, fill=(148, 163, 184, 255))

    img.save(
        path,
        format="ICO",
        sizes=[(256, 256), (128, 128), (64, 64), (48, 48), (32, 32), (16, 16)],
    )


def build_shortcut_ps_script(base_dir: Path, target_bat: Path, ico_path: Path) -> str:
    esc_target = str(target_bat).replace("'", "''")
    esc_base = str(base_dir).replace("'", "''")
    esc_ico = str(ico_path).replace("'", "''")
    return f"""
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
$ws = New-Object -ComObject WScript.Shell
$desktop = [Environment]::GetFolderPath('Desktop')
$lnkPath = Join-Path $desktop '檔案職人工具箱.lnk'
$lnk = $ws.CreateShortcut($lnkPath)
$lnk.TargetPath = '{esc_target}'
$lnk.WorkingDirectory = '{esc_base}'
$lnk.IconLocation = '{esc_ico}'
$lnk.Description = '檔案職人工具箱（PDF 編輯 + Filee 萬用轉檔 + YouTube 下載）'
$lnk.Save()
Write-Output $lnkPath
"""


def create_desktop_shortcut() -> None:
    create_icon(ICO_PATH)

    ps_script = build_shortcut_ps_script(BASE_DIR, TARGET_BAT, ICO_PATH)
    encoded = base64.b64encode(ps_script.encode("utf-16-le")).decode("ascii")
    res = subprocess.run(
        ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-EncodedCommand", encoded],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=True,
    )
    print(f"[完成] 已產生圖示：{ICO_PATH}")
    print(f"[完成] 已建立桌面捷徑：{(res.stdout or '').strip()}")


if __name__ == "__main__":
    create_desktop_shortcut()
