import subprocess
import sys
import shutil
from pathlib import Path
from tempfile import TemporaryDirectory

from PySide6.QtGui import QImage

# NAME 決定 EXE 和輸出資料夾的名稱。SCRIPT 是程式入口。
NAME = "My_wallpaper"
SCRIPT = "My_wallpaper.py"
PROJECT_DIR = Path(__file__).resolve().parent

# 用目前的 Python 執行 PyInstaller。--clean 清除打包快取，--noconfirm 允許重建輸出。
# --onedir 保留 EXE 和相依檔案的資料夾，--noconsole 讓 EXE 啟動時隱藏終端。
# --collect-all 收集 PySide6 元件和外掛，供打包後的圖片與影片功能使用。
with TemporaryDirectory() as temporary:
    icon_path = Path(temporary) / "settings.ico"
    icon = QImage(str(PROJECT_DIR / "settings-icon.png"))
    if icon.isNull() or not icon.save(str(icon_path), "ICO"):
        raise SystemExit("Cannot create the EXE icon from settings-icon.png.")
    subprocess.check_call([
        sys.executable, "-m", "PyInstaller",
        "--noconfirm", "--clean",
        "--onedir",
        "--noconsole",
        "--name", NAME,
        "--icon", str(icon_path),
        "--collect-all", "PySide6",
        "--collect-data", "imageio_ffmpeg",
        SCRIPT,
    ], cwd=PROJECT_DIR)

# EXE 旁保留選用的備用背景和 Settings.cmd。Inno Setup 使用這裡的圖示。
# 個別 Set 的素材由程式依設定讀取。
out = PROJECT_DIR / "dist" / NAME
for filename in ("bg.jpg", "settings-icon.png"):
    source = PROJECT_DIR / filename
    if source.is_file():
        shutil.copy2(source, out)
shutil.copy2(PROJECT_DIR / "Settings.cmd", out)

# 顯示打包資料夾和 EXE 的完整路徑。
print("完成：", out)
