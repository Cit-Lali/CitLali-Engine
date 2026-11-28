import subprocess, sys
subprocess.check_call([sys.executable, "-m", "pip", "install", "PySide6", "pyinstaller", "imageio-ffmpeg"])
print("=== 安裝全部完成！ ===")
