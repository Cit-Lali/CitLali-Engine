# 標準函式庫處理啟動參數、檔案路徑和播放順序。PySide6 提供視窗、圖片和影片播放功能。
import sys
import os
import signal
import faulthandler
import subprocess
from bisect import bisect_right
from collections import deque
from pathlib import Path
from threading import Lock
from time import monotonic
from PySide6.QtWidgets import (
    QApplication, QDialog, QGraphicsOpacityEffect, QLabel, QMenu, QMessageBox, QStyle,
    QSystemTrayIcon, QWidget,
)
from PySide6.QtGui import QCursor, QImageReader, QMovie, QPainter, QPainterPath, QPixmap, QTransform
from PySide6.QtCore import QObject, QEasingCurve, QProcess, QProcessEnvironment, QPropertyAnimation, QRect, QRectF, QSize, QSizeF, Qt, QTimer, QUrl, Signal, Slot
from PySide6.QtMultimedia import QMediaPlayer, QAudioOutput, QVideoFrame, QVideoSink
from wallpaper_settings import (
    AUDIO_EXT, DEFAULT_BACKGROUND_FIT, DEFAULT_CONST_ZOOM, DEFAULT_FADE_MS,
    DEFAULT_OPTIMIZE_RESOLUTION, DEFAULT_VIDEO_ACTIONS, DEFAULT_VOLUME,
    FULLSCREEN_RELEASE_SECONDS, VIDEO_ACTION_OPTIONS,
    IMAGE_EXT, PLAYBACK_START_STEP_MS, SUPPORTED_EXT, SettingsDialog, const_files, load_settings, load_settings_icon,
    apply_settings_theme, background_aspect_mode, background_files, const_file_path, const_rotations, const_zooms,
    is_const_image, media_folder, save_settings, scan_media, video_capacity_usage,
    CONST_FOLDER_EXTENSIONS, const_audio_settings, const_folder_settings, const_is_video, enabled_box_indices,
)
from video_proxy import video_proxy_cache

# =========================================================
# 【設定區 1：基本設定】
# =========================================================
BG_IMAGE = "bg.jpg"       # 素材的 bg 子資料夾沒有可用圖片時使用的背景
VIDEO_FOLDER = "list1"    # 舊版素材資料夾與 --screen 的命名前綴
EMPTY_BOX_RETRY_MS = 1500
VIDEO_FIRST_FRAME_TIMEOUT_MS = 8000

# =========================================================
# 【設定區 2：桌布 Set 的預設設定】
# 日常調整請雙擊 Settings.cmd，設定會寫入 wallpaper_settings.json。
# 螢幕可配對任一 Set。folder 是素材資料夾，--folder 可在啟動時覆蓋。
# box_count 只取 boxes 的前幾筆，上限是 boxes 的筆數。0 代表只顯示背景。
# box_size 是統一邊長占螢幕短邊的比例，例如 0.40 等於 40%。None 沿用原有尺寸。
# boxes 每筆依序是（左距占螢幕寬度、上距占螢幕高度）。
# =========================================================
MONITOR_CONFIGS = {
    1: {
        **DEFAULT_VIDEO_ACTIONS,
        "fade_out_ms": 2000,
        "image_fade_in_ms": 1000,
        "video_fade_in_ms": 1000,
        "optimize_resolution": DEFAULT_OPTIMIZE_RESOLUTION,
        "rounded_corners": True,
        "folder": "",
        "bg_seconds": 30,
        "background_fit": DEFAULT_BACKGROUND_FIT,
        "box_image_seconds": 30,
        "box_video_seconds": 30,
        "box_count": 0,
        "boxes": [],
    },
}

# 原始三框版面。第三項是原寬度比例，邊長為原寬度的 1.5 倍。
DEFAULT_BOX_RECTS = [
    (0.22, 0.06, 0.15),  # 左上角
    (0.35, 0.60, 0.15),  # 中下方
    (0.78, 0.26, 0.15),  # 右側
]


def interval_ms(seconds, name):
    if type(seconds) not in (int, float) or not 0.001 <= seconds <= 2147483.647:
        raise ValueError(f"{name} 必須是介於 0.001 和 2147483.647 之間的秒數。")
    return round(seconds * 1000)


def fade_timings(config):
    timings = {key: config.get(key, default) for key, default in DEFAULT_FADE_MS.items()}
    for key, duration in timings.items():
        if type(duration) is not int or not 0 <= duration <= 2147483647:
            raise ValueError(f"{key} 必須是大於等於 0 的毫秒整數（上限 2147483647）。")
    return timings


def video_actions(config):
    actions = {key: config.get(key, default) for key, default in DEFAULT_VIDEO_ACTIONS.items()}
    for key, action in actions.items():
        if action not in {value for _, value in VIDEO_ACTION_OPTIONS[key]}:
            raise ValueError(f"{key} 的播放選項無效。")
    return actions


def get_box_layout(config):
    custom_rects = config.get("boxes")
    rects = DEFAULT_BOX_RECTS if custom_rects is None else custom_rects
    count = config.get("box_count", len(rects))
    size = config.get("box_size")
    if type(count) is not int or not 0 <= count <= len(rects):
        raise ValueError(f"box_count 必須是 0 到 {len(rects)} 的整數。")
    if size is not None and (type(size) not in (int, float) or not 0 < size <= 1):
        raise ValueError("box_size 必須大於 0 且小於等於 1。")

    rects = rects[:count]
    if size is not None:
        return [(x, y, size) for x, y, *_ in rects], True
    if all(len(rect) == 2 for rect in rects):
        return [(x, y, DEFAULT_BOX_RECTS[0][2]) for x, y in rects], False
    # 舊的三欄設定仍能使用個別邊長。
    if custom_rects is not None and any(len(rect) != 3 for rect in rects):
        raise ValueError("使用個別邊長時，boxes 的每一筆都需要填寫左距、上距和邊長。")
    return rects, custom_rects is not None


def box_geometry(rect, use_short_edge, width, height):
    left, top, ratio = rect
    if use_short_edge:
        side = int(min(width, height) * ratio)
    else:
        side = int(int(width * ratio) * 1.5)
    # 播放框靠近邊緣時往內移，避免超出畫面。
    x = min(int(width * left), max(0, width - side))
    y = min(int(height * top), max(0, height - side))
    return QRect(x, y, side, side)


def preview_box_geometry(config, screen_size):
    rects, use_short_edge = get_box_layout(config)
    return [
        box_geometry(rect, use_short_edge, screen_size.width(), screen_size.height())
        for rect in rects
    ]


# =========================================================
# 啟動參數
#   --monitor N   鋪在第 N 個螢幕（從 1 開始，預設主螢幕）
#   --all-monitors  直接執行 .py 時測試所有螢幕。EXE 預設使用所有螢幕。
#   --settings    開啟設定視窗。
#   --folder DIR  指定此螢幕的素材資料夾，例如 --folder "桌布素材 2"
#   --screen N    優先使用帶編號的共用資料夾，例如 list1_2（沒有就用預設資料夾）
#   --windowed    不掛到桌面，當一般視窗開（測試用）
#   --attach      即使不是 exe 也掛到桌面
# =========================================================
def get_arg(name):
    # 讀取帶值的參數，支援 --monitor 2 和 --monitor=2 兩種寫法。
    args = sys.argv[1:]
    for i, a in enumerate(args):
        if a == name and i + 1 < len(args):
            return args[i + 1]
        if a.startswith(name + "="):
            return a.split("=", 1)[1]
    return None


def has_flag(name):
    # 檢查 --attach 這類無須帶值的開關。
    return name in sys.argv[1:]


def get_base_dir():
    """取得程式所在目錄（支援直接執行 .py 或打包後的 .exe）"""
    if getattr(sys, 'frozen', False):
        return os.path.dirname(sys.executable)
    return os.path.dirname(os.path.abspath(__file__))


def get_video_base_dir(base_dir):
    # 專案內的 dist/<程式名稱> 共用原始碼旁的影片資料夾。
    if getattr(sys, "frozen", False):
        dist_dir = os.path.dirname(base_dir)
        project_dir = os.path.dirname(dist_dir)
        if (
            os.path.basename(dist_dir).lower() == "dist"
            and os.path.isfile(os.path.join(project_dir, "My_wallpaper.py"))
        ):
            return project_dir
    # 直接執行原始碼或把 EXE 搬到別處時，讀取程式旁的資料夾。
    return base_dir


def get_video_folder(base_dir, monitor_number, configs=MONITOR_CONFIGS):
    video_base_dir = get_video_base_dir(base_dir)
    selected = get_arg("--folder")
    if selected is None and has_flag("--folder"):
        raise ValueError("請在 --folder 後面輸入素材資料夾名稱。")

    if selected is None:
        # 保留既有的 --screen 編號資料夾。找不到時使用該螢幕設定或預設資料夾。
        screen_id = get_arg("--screen")
        if screen_id:
            numbered = os.path.join(video_base_dir, f"{VIDEO_FOLDER}_{screen_id}")
            if os.path.isdir(numbered):
                return numbered
        selected = configs.get(monitor_number, {}).get("folder")

    if selected is None:
        return os.path.join(video_base_dir, VIDEO_FOLDER)
    if selected == "" and not has_flag("--folder"):
        return None
    folder = os.path.normpath(os.path.join(video_base_dir, selected))
    if (not selected or not os.path.isdir(folder)) and (selected != VIDEO_FOLDER or has_flag("--folder")):
        raise ValueError(f"找不到素材資料夾：{folder}")
    return folder


# =========================================================
# Windows：把視窗掛到桌面圖示後面
# =========================================================
if sys.platform == "win32":
    import ctypes
    from ctypes import wintypes

    # 宣告 Windows API 的參數和回傳型別，供下方查找、嵌入和定位桌面視窗。
    user32 = ctypes.WinDLL("user32", use_last_error=True)

    class DisplayDevice(ctypes.Structure):
        _fields_ = [
            ("cb", wintypes.DWORD), ("name", wintypes.WCHAR * 32),
            ("description", wintypes.WCHAR * 128), ("flags", wintypes.DWORD),
            ("device_id", wintypes.WCHAR * 128), ("device_key", wintypes.WCHAR * 128),
        ]

    user32.EnumDisplayDevicesW.argtypes = [
        wintypes.LPCWSTR, wintypes.DWORD, ctypes.POINTER(DisplayDevice), wintypes.DWORD]
    user32.EnumDisplayDevicesW.restype = wintypes.BOOL
    user32.FindWindowW.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR]
    user32.FindWindowW.restype = wintypes.HWND
    user32.FindWindowExW.argtypes = [wintypes.HWND, wintypes.HWND, wintypes.LPCWSTR, wintypes.LPCWSTR]
    user32.FindWindowExW.restype = wintypes.HWND
    user32.SetParent.argtypes = [wintypes.HWND, wintypes.HWND]
    user32.SetParent.restype = wintypes.HWND
    user32.GetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int]
    user32.GetWindowLongW.restype = wintypes.LONG
    user32.SetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int, wintypes.LONG]
    user32.SetWindowLongW.restype = wintypes.LONG
    user32.SetLayeredWindowAttributes.argtypes = [
        wintypes.HWND, wintypes.DWORD, wintypes.BYTE, wintypes.DWORD]
    user32.SetLayeredWindowAttributes.restype = wintypes.BOOL
    user32.SendMessageTimeoutW.argtypes = [
        wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM,
        wintypes.UINT, wintypes.UINT, ctypes.POINTER(ctypes.c_size_t)]
    user32.SetWindowPos.argtypes = [
        wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int,
        ctypes.c_int, ctypes.c_int, wintypes.UINT]
    user32.SetWindowPos.restype = wintypes.BOOL
    user32.GetParent.argtypes = [wintypes.HWND]
    user32.GetParent.restype = wintypes.HWND
    user32.IsWindowVisible.argtypes = [wintypes.HWND]
    user32.IsWindowVisible.restype = wintypes.BOOL
    user32.GetShellWindow.restype = wintypes.HWND
    user32.IsIconic.argtypes = [wintypes.HWND]
    user32.IsIconic.restype = wintypes.BOOL
    user32.IsZoomed.argtypes = [wintypes.HWND]
    user32.IsZoomed.restype = wintypes.BOOL
    user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    user32.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    dwmapi = ctypes.WinDLL("dwmapi")
    dwmapi.DwmGetWindowAttribute.argtypes = [
        wintypes.HWND, wintypes.DWORD, wintypes.LPVOID, wintypes.DWORD]
    dwmapi.DwmGetWindowAttribute.restype = wintypes.LONG
    user32.GetSystemMetrics.argtypes = [ctypes.c_int]
    WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    def desktop_covering_windows():
        shell = user32.GetShellWindow()
        if not shell:
            return []
        windows = []
        own_pid = os.getpid()

        def inspect(hwnd, _):
            if not user32.IsWindowVisible(hwnd) or user32.IsIconic(hwnd):
                return True
            name = ctypes.create_unicode_buffer(64)
            user32.GetClassNameW(hwnd, name, len(name))
            # 枚舉到桌面圖示層為止，略過被「顯示桌面」切到桌布後方的視窗。
            if hwnd == shell or (
                name.value == "WorkerW"
                and user32.FindWindowExW(hwnd, None, "SHELLDLL_DefView", None)
            ):
                return False
            if name.value in {"Progman", "WorkerW", "Shell_TrayWnd", "Shell_SecondaryTrayWnd"}:
                return True
            pid = wintypes.DWORD()
            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            if pid.value == own_pid:
                return True
            cloaked = wintypes.DWORD()
            dwmapi.DwmGetWindowAttribute(hwnd, 14, ctypes.byref(cloaked), ctypes.sizeof(cloaked))
            if cloaked.value:
                return True
            rect = wintypes.RECT()
            # 只取 DWM 的可見邊界，排除看不見的縮放邊框。
            if dwmapi.DwmGetWindowAttribute(hwnd, 9, ctypes.byref(rect), ctypes.sizeof(rect)) == 0:
                windows.append(((rect.left, rect.top, rect.right, rect.bottom), bool(user32.IsZoomed(hwnd))))
            return True

        user32.EnumWindows(WNDENUMPROC(inspect), 0)
        return windows

    def find_desktop_parent():
        # 找出桌布視窗要掛載的父視窗，以及用來排序的桌面圖示視窗。
        progman = user32.FindWindowW("Progman", None)
        if not progman:
            return None, None
        res = ctypes.c_size_t()
        # 要求系統建立 WorkerW 圖層
        user32.SendMessageTimeoutW(progman, 0x052C, 0, 0, 0, 1000, ctypes.byref(res))

        # 新版桌面把圖示和原桌布放在 Progman 的不同子視窗。
        icons = user32.FindWindowExW(progman, None, "SHELLDLL_DefView", None)
        worker = user32.FindWindowExW(progman, None, "WorkerW", None)
        if icons and worker:
            return progman, icons

        # 舊版桌面的 WorkerW 可能是獨立的頂層視窗，改用列舉方式查找。
        found = []

        def enum_proc(top, _):
            view = user32.FindWindowExW(top, None, "SHELLDLL_DefView", None)
            if view and user32.IsWindowVisible(view):
                w = user32.FindWindowExW(None, top, "WorkerW", None)
                if w and user32.IsWindowVisible(w):
                    found.append(w)
            return True

        cb = WNDENUMPROC(enum_proc)
        user32.EnumWindows(cb, 0)

        if found:                       # 舊版 Windows / Win11 24H2 之前
            return found[0], None
        if icons:
            return progman, icons
        return None, None

    def attach_to_desktop(hwnd, px, py, pw, ph):
        """掛到桌面並放到指定螢幕（px, py, pw, ph 為實際像素的螢幕範圍）"""
        parent, icons = find_desktop_parent()
        if not parent:
            return False

        # 將 Qt 的彈出視窗切換成 Windows 子視窗，再掛到桌面。
        GWL_STYLE = -16
        WS_CHILD = 0x40000000
        WS_POPUP = 0x80000000
        style = ctypes.c_ulong(user32.GetWindowLongW(hwnd, GWL_STYLE)).value
        ctypes.set_last_error(0)
        if not user32.SetWindowLongW(hwnd, GWL_STYLE, (style & ~WS_POPUP) | WS_CHILD):
            if ctypes.get_last_error():
                return False

        # 掛載失敗時恢復原本的樣式，讓它維持一般視窗。
        ctypes.set_last_error(0)
        user32.SetParent(hwnd, parent)
        if user32.GetParent(hwnd) != parent:
            user32.SetWindowLongW(hwnd, GWL_STYLE, style)
            return False

        # 新版桌面使用不透明的分層視窗，讓程式背景能覆蓋 Windows 原桌布。
        if icons:
            GWL_EXSTYLE = -20
            WS_EX_LAYERED = 0x00080000
            LWA_ALPHA = 0x00000002
            ex_style = user32.GetWindowLongW(hwnd, GWL_EXSTYLE)
            user32.SetWindowLongW(hwnd, GWL_EXSTYLE, ex_style | WS_EX_LAYERED)
            user32.SetLayeredWindowAttributes(hwnd, 0, 255, LWA_ALPHA)
        return position_desktop_window(hwnd, icons, px, py, pw, ph)

    def position_desktop_window(hwnd, icons, px, py, pw, ph):
        # 子視窗座標是相對於整個虛擬桌面左上角
        vx = user32.GetSystemMetrics(76)   # SM_XVIRTUALSCREEN
        vy = user32.GetSystemMetrics(77)   # SM_YVIRTUALSCREEN
        # SWP_NOACTIVATE | SWP_FRAMECHANGED。視窗完成掛載後才由 Qt 顯示。
        flags = 0x0010 | 0x0020
        if not icons:
            flags |= 0x0004  # SWP_NOZORDER
        # 新版將桌布排在桌面圖示下一層。舊版沿用 WorkerW 的原有層級。
        return bool(user32.SetWindowPos(hwnd, icons, px - vx, py - vy, pw, ph, flags))


# 同一螢幕上的播放框共用一份依檔名排序的播放清單。
class VideoPlaylist:
    def __init__(self, folder, extensions=SUPPORTED_EXT + IMAGE_EXT):
        self.folder = folder
        self.extensions = extensions
        self.last_video = ""
        self.failed_videos = set()
        self.reservations = {}

    def scan(self):
        # 換片時重新掃描，讓執行期間新增的影片也能加入。
        return [
            path for path in scan_media(self.folder, self.extensions)
            if path not in self.failed_videos
        ]

    def take_next(self, box, current=None, *, images_only=False, after=None, preferred=None):
        videos = self.scan()
        if images_only:
            videos = [path for path in videos if path.lower().endswith(IMAGE_EXT)]
        if not videos:
            return None
        if preferred in videos and (preferred not in self.reservations or preferred == current):
            self.reservations[preferred] = box
            if preferred > self.last_video:
                self.last_video = preferred
            return preferred
        # 從最後分配的檔名往下找，抵達尾端後從頭開始。
        index = bisect_right(videos, self.last_video if after is None else after)
        for path in videos[index:] + videos[:index]:
            if path not in self.reservations:
                self.reservations[path] = box
                self.last_video = path
                return path
        # 每個檔案都被占用時，可重播自己目前的檔案。
        if current in videos and self.reservations.get(current) is box:
            return current
        return None

    def release_other(self, box, keep):
        for path, owner in list(self.reservations.items()):
            if owner is box and path != keep:
                del self.reservations[path]


class LatestFrameSink(QVideoSink):
    frame_ready = Signal()

    def __init__(self, parent):
        super().__init__(parent)
        self.lock = Lock()
        self.latest_frame = None
        self.videoFrameChanged.connect(self.capture_frame, Qt.DirectConnection)

    @Slot(QVideoFrame)
    def capture_frame(self, frame):
        if not frame.isValid():
            return
        with self.lock:
            notify = self.latest_frame is None
            self.latest_frame = QVideoFrame(frame)
        if notify:
            self.frame_ready.emit()

    def take_frame(self):
        with self.lock:
            frame, self.latest_frame = self.latest_frame, None
        return frame


class MediaLabel(QLabel):
    def __init__(self, parent):
        super().__init__(parent)
        self.frame = None
        self.rounded_corners = False
        self.image_zoom = DEFAULT_CONST_ZOOM
        self.clip_bounds = QRectF()
        self.clip_path = QPainterPath()
        self.video_options = QVideoFrame.PaintOptions()
        self.video_options.backgroundColor = Qt.transparent
        self.video_options.aspectRatioMode = Qt.KeepAspectRatio

    def set_video_frame(self, frame):
        self.frame = frame
        self.update()

    def paintEvent(self, event):
        custom_image = self.rounded_corners or self.image_zoom != DEFAULT_CONST_ZOOM
        pixmap = self.pixmap() if self.frame is None and custom_image else None
        if self.frame is None and (pixmap is None or pixmap.isNull()):
            super().paintEvent(event)
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.SmoothPixmapTransform)
        bounds = QRectF(self.rect())
        if self.frame is None or self.rounded_corners:
            if self.frame is None:
                size = pixmap.deviceIndependentSize()
                if self.image_zoom != DEFAULT_CONST_ZOOM:
                    size = size.scaled(bounds.size(), Qt.KeepAspectRatio) * (self.image_zoom / DEFAULT_CONST_ZOOM)
            else:
                format = self.frame.surfaceFormat()
                source = format.viewport().size()
                if not source.isValid():
                    source = self.frame.size()
                rotation = format.rotation().value + self.frame.rotation().value
                if rotation % 180:
                    source.transpose()
                size = QSizeF(source).scaled(bounds.size(), Qt.KeepAspectRatio)
            content = QRectF(0, 0, size.width(), size.height())
            content.moveCenter(bounds.center())
        if self.rounded_corners:
            visible = content.intersected(bounds)
            if visible != self.clip_bounds:
                radius = min(24, min(visible.width(), visible.height()) * 0.08)
                self.clip_bounds = visible
                self.clip_path = QPainterPath()
                self.clip_path.addRoundedRect(visible, radius, radius)
            painter.setRenderHint(QPainter.Antialiasing)
            painter.setClipPath(self.clip_path)
        if self.frame is None:
            painter.drawPixmap(content, pixmap, QRectF(pixmap.rect()))
        else:
            self.frame.paint(painter, bounds, self.video_options)
        painter.end()


class MediaTransitions(QObject):
    """Serialize media changes across every wallpaper window in this process."""

    def __init__(self, parent):
        super().__init__(parent)
        self.owner = None
        self.pending = {}
        self.video_limit = None
        self.reserved_fixed = 0
        self.videos = {}
        self.waiting_screens = {}
        self.slot_waiters = {}
        self.timer = QTimer(self)
        self.timer.setSingleShot(True)
        self.timer.timeout.connect(self.advance)

    def request(self, owner, callback):
        if self.owner is owner:
            callback()
            return
        self.pending.setdefault(owner, callback)
        self.schedule_advance()

    def release(self, owner):
        self.pending.pop(owner, None)
        if self.owner is owner:
            self.owner = None
            self.schedule_advance()

    def schedule_advance(self):
        if self.owner is None and not self.timer.isActive() and (self.pending or self.slot_waiters):
            self.timer.start(0)

    def advance(self):
        if self.owner is not None:
            return
        # 名額保留給等候中的螢幕，從已到換片點的框接手。
        handoff = None
        for box in tuple(self.slot_waiters):
            if box not in self.pending and box.ready_for_video_slot() and self.video_available(box):
                del self.slot_waiters[box]
                handoff = box
                box.use_video_slot()
                break
        if self.pending:
            self.owner = handoff if handoff in self.pending else next(iter(self.pending))
            callback = self.pending.pop(self.owner)
            callback()
        elif handoff is not None:
            self.schedule_advance()

    def video_available(self, owner, *, fixed=False):
        if self.video_limit is None:
            return True
        free = self.video_limit - len(self.videos)
        if fixed:
            return owner in self.videos or free > 0
        active = sum(not fixed_slot for fixed_slot in self.videos.values())
        free = min(free, self.video_limit - self.reserved_fixed - active)
        display = owner.parent()
        if owner in self.videos:
            return not any(other is not display for other in self.waiting_screens)
        return free > 0 and (
            not self.waiting_screens or display in list(self.waiting_screens)[:free])

    def defer_video(self, owner, path):
        if self.video_limit is not None and self.video_limit > self.reserved_fixed:
            self.waiting_screens.setdefault(owner.parent(), path)
            self.slot_waiters[owner] = None
            self.schedule_advance()

    def clear_video_turn(self, display):
        self.waiting_screens.pop(display, None)
        for box in tuple(self.slot_waiters):
            if box.parent() is display:
                del self.slot_waiters[box]
        self.schedule_advance()

    def release_video_slot(self, owner):
        if self.videos.pop(owner, None) is not None:
            self.schedule_advance()

    def suspend_video_turn(self, owner, path):
        display = owner.parent()
        if self.waiting_screens.get(display) == path:
            del self.waiting_screens[display]
            self.schedule_advance()
            return True
        return False


def media_transitions():
    app = QApplication.instance()
    if not hasattr(app, "wallpaper_transitions"):
        app.wallpaper_transitions = MediaTransitions(app)
    return app.wallpaper_transitions


class VideoBox(QObject):
    def __init__(self, parent, playlist, rect, *, use_short_edge=False, image_ms=5000,
                 video_ms=None, fades=None, actions=None, optimize_resolution=False, fixed_path=None, fixed_rotation=0,
                 play_audio=False, fixed_mode="file", fixed_interval=None):
        super().__init__(parent)
        self.fixed_interval = fixed_interval
        self.playlist = (VideoPlaylist(fixed_path, CONST_FOLDER_EXTENSIONS[fixed_mode])
                         if fixed_interval is not None else playlist)
        self.fixed_path = fixed_path
        self.fixed_rotation = fixed_rotation
        self.play_audio = play_audio
        self.movie = None
        self.rect = rect
        self.use_short_edge = use_short_edge
        self.image_ms = image_ms
        self.video_ms = video_ms
        self.actions = DEFAULT_VIDEO_ACTIONS if actions is None else actions
        self.timed_video = False
        self.loop_video = False
        self.proxies = video_proxy_cache() if optimize_resolution else None
        self.fades = DEFAULT_FADE_MS if fades is None else fades
        self.video_path = None
        self.last_frame = None
        self.fade_phase = None
        self.pending_path = None
        self.waiting_next_proxy = False
        self.deferred_proxy_path = None
        self.replayed_while_queued = False
        self.disposed = False
        self.resume_position = 0
        self.transitions = parent.transitions
        self.load_timer = QTimer(self)
        self.load_timer.setSingleShot(True)
        self.load_timer.timeout.connect(self.transition_timed_out)

        self.video_sink = QVideoSink(self)
        self.sampled_frame = QVideoFrame()
        self.frame_timer = QTimer(self)
        self.frame_timer.setInterval(16)
        self.frame_timer.setTimerType(Qt.PreciseTimer)
        self.frame_timer.timeout.connect(self.on_video_frame)

        self.image_label = MediaLabel(parent)
        self.image_label.setAlignment(Qt.AlignCenter)
        self.image_label.hide()
        self.image = QPixmap()
        # 圖片和影片共用同一個繪製表面，淡出時可保留影片的最後一幀。
        self.opacity = QGraphicsOpacityEffect(self.image_label)
        self.opacity.setOpacity(1)
        self.image_label.setGraphicsEffect(self.opacity)
        self.fade = QPropertyAnimation(self.opacity, b"opacity", self.image_label)
        self.fade.setEasingCurve(QEasingCurve.InOutSine)
        self.fade.finished.connect(self.finish_fade)
        self.media_timer = QTimer(self.image_label)
        self.media_timer.setSingleShot(True)
        self.media_timer.setTimerType(Qt.PreciseTimer)
        self.media_timer.timeout.connect(self.fade_out)
        self.wait_timer = QTimer(self)
        self.wait_timer.setSingleShot(True)
        self.wait_timer.timeout.connect(self.on_wait_finished)

        # 只有啟用聲音的框才建立音訊輸出。
        self.player = QMediaPlayer(self)
        if self.play_audio:
            self.audio = QAudioOutput(self)
            self.player.setAudioOutput(self.audio)
        self.player.setVideoSink(self.video_sink)
        self.player.mediaStatusChanged.connect(self.on_status_changed)
        self.player.durationChanged.connect(self.configure_video_timing)
        self.player.errorOccurred.connect(self.on_error)

    def relayout(self, sw, sh):
        self.image_label.setGeometry(box_geometry(self.rect, self.use_short_edge, sw, sh))
        self.fit_image()

    def fit_image(self):
        if not self.image.isNull():
            if self.image_label.image_zoom != DEFAULT_CONST_ZOOM:
                self.image_label.setPixmap(self.image)
                return
            # 用螢幕的實際像素縮圖，避免 Windows 顯示縮放時二次放大。
            dpr = self.image_label.devicePixelRatioF()
            pixmap = self.image.scaled(
                self.image_label.size() * dpr, Qt.KeepAspectRatio,
                Qt.SmoothTransformation)
            pixmap.setDevicePixelRatio(dpr)
            self.image_label.setPixmap(pixmap)

    def read_image(self, path):
        if self.proxies is None:
            return QPixmap(path)
        reader = QImageReader(path)
        reader.setAutoTransform(True)
        physical_size = self.image_label.size() * self.image_label.devicePixelRatioF()
        original = reader.size()
        if original.isValid() and not physical_size.isEmpty():
            side = min(max(original.width(), original.height()), max(physical_size.width(), physical_size.height()))
            reader.setScaledSize(original.scaled(QSize(side, side), Qt.KeepAspectRatio))
        return QPixmap.fromImage(reader.read())

    def play_next(self):
        if not self.disposed:
            if self.fixed_interval is not None:
                path = self.playlist.take_next(self)
            else:
                path = self.fixed_path or self.take_next_media()
            self.start_media(path)

    def take_next_media(self, current=None):
        preferred = self.transitions.waiting_screens.get(self.parent())
        if preferred and (preferred in self.playlist.failed_videos or not os.path.isfile(preferred)):
            self.transitions.clear_video_turn(self.parent())
            preferred = None
        path = self.playlist.take_next(self, current, preferred=preferred)
        return self.media_with_available_slot(path, current)

    def media_with_available_slot(self, path, current):
        if path and path.lower().endswith(SUPPORTED_EXT) and not self.transitions.video_available(self):
            self.transitions.defer_video(self, path)
            self.playlist.release_other(self, current)
            return self.playlist.take_next(self, current, images_only=True, after=path)
        return path

    def wait_for_video_slot(self):
        if self in self.transitions.videos:
            # 沒有圖片可接替時，保留一張畫面並釋放解碼器，讓下一台螢幕可以播放影片。
            frame = self.image_label.frame
            still = frame.toImage() if frame is not None else None
            self.release_video_source()
            if still is not None and not still.isNull():
                self.image = QPixmap.fromImage(still)
                self.fit_image()
        self.media_timer.start(EMPTY_BOX_RETRY_MS)

    def ready_for_video_slot(self):
        return (not self.disposed and self.parent() in self.transitions.waiting_screens
                and not self.waiting_next_proxy and self.fade_phase is None
                and self not in self.transitions.videos)

    def use_video_slot(self):
        if self.video_path is None:
            self.play_next()
        else:
            self.fade_out()

    def on_wait_finished(self):
        if self.video_path is None:
            self.play_next()

    def show_movie_frame(self, _frame_number):
        self.image = self.movie.currentPixmap()
        if self.fixed_rotation:
            self.image = self.image.transformed(QTransform().rotate(self.fixed_rotation), Qt.SmoothTransformation)
        self.fit_image()

    def release_movie(self):
        if self.movie is not None:
            self.movie.blockSignals(True)
            self.movie.stop()
            self.movie.setFileName("")
            self.movie.deleteLater()
            self.movie = None

    def release_video_source(self):
        self.load_timer.stop()
        self.frame_timer.stop()
        self.sampled_frame = QVideoFrame()
        self.last_frame = None
        self.image_label.set_video_frame(None)
        self.player.setVideoSink(None)
        self.video_sink.setVideoFrame(QVideoFrame())
        source = self.player.source()
        if not source.isEmpty():
            tracing = has_flag("--trace-media")
            if tracing:
                print(f"[media] Close small video: {source.toLocalFile()}", flush=True)
            self.player.stop()
            self.player.setSource(QUrl())
            if tracing:
                print(f"[media] Small video closed: {source.toLocalFile()}", flush=True)
        self.transitions.release_video_slot(self)

    def stop_scheduling(self):
        if self.disposed:
            return
        self.disposed = True
        self.media_timer.stop()
        self.wait_timer.stop()
        self.load_timer.stop()
        self.frame_timer.stop()
        self.fade.stop()
        self.player.blockSignals(True)
        self.video_sink.blockSignals(True)
        audio = self.player.audioOutput()
        if audio is not None:
            audio.setMuted(True)
        self.transitions.release(self)

    def dispose(self):
        self.stop_scheduling()
        waiting = self in self.transitions.slot_waiters or self.transitions.owner is self
        self.transitions.slot_waiters.pop(self, None)
        display = self.parent()
        if waiting and not self.fixed_path and not any(
            box.parent() is display for box in self.transitions.slot_waiters
        ):
            self.transitions.clear_video_turn(display)
        self.release_movie()
        if self.proxies is not None:
            self.proxies.cancel(self)
        self.video_path = None
        self.fade_phase = None
        self.release_video_source()
        self.player.setAudioOutput(None)
        self.playlist.release_other(self, None)
        self.image = QPixmap()
        self.image_label.clear()
        self.image_label.hide()
        self.image_label.deleteLater()
        self.deleteLater()

    def start_media(self, path, position=0):
        self.transitions.request(self, lambda: self.load_media(path, position))

    def load_media(self, path, position):
        if path and path.lower().endswith(SUPPORTED_EXT) and not self.transitions.video_available(
            self, fixed=bool(self.fixed_path)
        ):
            if self.fixed_path:
                self.video_path = None
                self.fade_phase = None
                self.wait_timer.start(EMPTY_BOX_RETRY_MS)
                self.transitions.release(self)
                return
            path = self.media_with_available_slot(path, self.video_path)
            position = 0
        if path and has_flag("--trace-media"):
            print(f"[media] {'Const' if self.fixed_path else 'Active'}: {path}", flush=True)
        self.release_movie()
        self.waiting_next_proxy = False
        self.deferred_proxy_path = None
        self.pending_path = None
        self.wait_timer.stop()
        if self.proxies is not None and (path is None or path.lower().endswith(IMAGE_EXT)):
            self.proxies.cancel(self)
        self.fade.stop()
        self.fade_phase = None
        self.last_frame = None
        self.media_timer.stop()
        self.image_label.hide()
        self.opacity.setOpacity(0)
        self.image_label.set_video_frame(None)
        self.image_label.clear()
        self.playlist.release_other(self, path)
        self.image = QPixmap()
        self.video_path = path
        if self.video_path is None:
            self.release_video_source()
            if self.playlist.folder is not None and (not self.fixed_path or self.fixed_interval is not None):
                self.wait_timer.start(EMPTY_BOX_RETRY_MS)
            self.transitions.release(self)
            return
        if self.video_path.lower().endswith(IMAGE_EXT):
            self.release_video_source()
            if self.fixed_path and self.video_path.lower().endswith(".gif"):
                self.movie = QMovie(self.video_path, parent=self)
                if self.movie.isValid():
                    self.movie.frameChanged.connect(self.show_movie_frame)
                    self.movie.finished.connect(self.movie.start)
                    self.movie.start()
                    self.fade_phase = "image_in"
                    self.fade_in(self.fades["image_fade_in_ms"])
                    if self.fixed_interval is not None:
                        self.media_timer.start(self.fixed_interval)
                    return
            self.image = self.read_image(self.video_path)
            if self.image.isNull():
                self.skip_failed()
                return
            if self.fixed_rotation and is_const_image(self.video_path):
                self.image = self.image.transformed(QTransform().rotate(self.fixed_rotation), Qt.SmoothTransformation)
            self.fit_image()
            self.fade_phase = "image_in"
            self.fade_in(self.fades["image_fade_in_ms"])
            if self.fixed_interval is not None:
                self.media_timer.start(self.fixed_interval)
            elif not self.fixed_path:
                self.media_timer.start(self.image_ms)
            return

        self.start_video(path, position)

    def start_video(self, path, position=0):
        self.video_path = path
        self.last_frame = None
        self.fade_phase = "waiting_for_video"
        self.resume_position = position
        self.timed_video = False
        self.loop_video = False
        self.replayed_while_queued = False
        if not self.image_label.isHidden():
            self.animate_opacity(0, self.fades["fade_out_ms"])
        self.player.setLoops(
            QMediaPlayer.Loops.Infinite.value if self.fixed_path and self.fixed_interval != 0
            else QMediaPlayer.Loops.Once.value
        )
        if self.proxies is not None:
            self.proxies.cancel(self)
            side = round(self.image_label.width() * self.image_label.devicePixelRatioF())
            result = self.proxies.request(self, path, side, self.proxy_ready, with_audio=self.play_audio)
            if result is None:
                if not self.fixed_path and self.transitions.suspend_video_turn(self, path):
                    self.deferred_proxy_path = path
                self.fade_phase = "waiting_for_proxy"
                self.release_video_source()
                if self.image_label.isHidden():
                    self.transitions.release(self)
                return
            path = result
        self.play_video_source(path)

    def proxy_ready(self, path):
        if not self.disposed and self.fade_phase == "waiting_for_proxy":
            if path == self.video_path:
                self.deferred_proxy_path = None
                self.skip_failed()
                return
            self.restore_video_turn()
            self.wait_timer.stop()
            self.transitions.request(self, lambda: self.start_ready_video(path))

    def start_ready_video(self, path):
        if not self.transitions.video_available(self, fixed=bool(self.fixed_path)):
            self.load_media(self.video_path, 0)
            return
        self.fade_phase = "waiting_for_video"
        self.play_video_source(path)

    def play_video_source(self, path):
        if has_flag("--trace-media"):
            print(f"[media] Open video: {path}", flush=True)
        source = QUrl.fromLocalFile(path)
        if self.player.source() == source:
            self.player.setPosition(0)
        else:
            self.release_video_source()
            self.player.setVideoSink(self.video_sink)
            self.player.setSource(source)
        self.transitions.videos[self] = bool(self.fixed_path)
        if not self.fixed_path:
            self.transitions.clear_video_turn(self.parent())
        self.frame_timer.start()
        self.load_timer.start(VIDEO_FIRST_FRAME_TIMEOUT_MS)
        self.configure_video_timing(self.player.duration())
        self.player.play()

    def configure_video_timing(self, duration):
        if (duration <= 0 or self.fixed_path or self.video_ms is None or not self.video_path
                or self.fade_phase not in ("waiting_for_video", "out_to_video", "video_in", None)):
            return
        full_slot_ms = self.video_ms + self.fades["fade_out_ms"]
        short = duration < full_slot_ms
        self.loop_video = short and self.actions["short_video_action"] == "loop"
        self.timed_video = self.loop_video if short else self.actions["long_video_action"] == "cut"
        self.player.setLoops(
            QMediaPlayer.Loops.Infinite.value if self.loop_video else QMediaPlayer.Loops.Once.value
        )
        if self.last_frame is not None and self.fade_phase in ("video_in", None):
            if self.timed_video and not self.media_timer.isActive():
                self.media_timer.start(self.video_ms)
            elif not self.timed_video:
                self.media_timer.stop()

    @Slot()
    def on_video_frame(self):
        frame = self.video_sink.videoFrame()
        if (
            self.disposed or not frame.isValid() or frame == self.sampled_frame
            or self.fade_phase == "waiting_for_proxy"
            or not self.video_path or not self.video_path.lower().endswith(SUPPORTED_EXT)
        ):
            return
        self.sampled_frame = frame
        if self.fade_phase in ("out", "out_at_end"):
            self.image_label.set_video_frame(frame)
            return
        self.load_timer.stop()
        if self.last_frame is None:
            self.configure_video_timing(self.player.duration())
        if self.resume_position:
            position, self.resume_position = self.resume_position, 0
            # 等播放器實際解出影格才定位，避免載入過程重設播放位置。
            if self.player.isSeekable():
                self.player.setPosition(position)
                return
        self.last_frame = frame
        if self.fade_phase == "waiting_for_video" and not self.image_label.isHidden():
            # 舊畫面已在淡出，先保留新影片的影格，等淡出完成再顯示。
            self.fade_phase = "out_to_video"
            return
        if self.fade_phase != "out_to_video":
            self.show_video_frame(frame)
        if (not self.fixed_path or self.fixed_interval == 0) and not self.timed_video and self.fade_phase in (None, "video_in"):
            duration = self.player.duration()
            fade_duration = min(self.fades["fade_out_ms"], duration // 2)
            frame_end = frame.endTime() // 1000
            if duration > 0 and fade_duration > 0 and frame_end >= 0:
                remaining = max(0, duration - frame_end)
                if remaining <= fade_duration:
                    # 自然播完的影片先從片尾淡出，播放結束且淡出完成後才換片。
                    self.fade_out(until_end=True, duration=max(1, remaining))

    def show_video_frame(self, frame):
        self.image_label.set_video_frame(frame)
        if self.fade_phase in ("waiting_for_video", "out_to_video"):
            self.playlist.release_other(self, self.video_path)
            self.image = QPixmap()
            self.image_label.clear()
            self.fade_phase = "video_in"
            if self.fixed_interval:
                self.media_timer.start(self.fixed_interval)
            elif self.timed_video:
                self.media_timer.start(self.video_ms)
            self.fade_in(self.fades["video_fade_in_ms"])

    def fade_in(self, duration):
        self.image_label.show()
        self.animate_opacity(1, duration)

    def animate_opacity(self, target, duration):
        self.fade.stop()
        self.fade.setDuration(duration)
        self.fade.setStartValue(self.opacity.opacity())
        self.fade.setEndValue(target)
        self.fade.start()

    def fade_out(self, *, until_end=False, duration=None):
        if self.waiting_next_proxy or self in self.transitions.pending:
            return
        self.media_timer.stop()
        # 先保留下一個檔案，淡出中的舊檔案則保留到畫面切換完成。
        if self.fixed_interval is not None:
            self.pending_path = self.playlist.take_next(self, self.video_path)
            if self.fixed_interval and self.pending_path == self.video_path:
                self.media_timer.start(self.fixed_interval)
                return
        else:
            self.pending_path = self.take_next_media(self.video_path)
        if (self.pending_path in (None, self.video_path)
                and not self.transitions.video_available(self, fixed=bool(self.fixed_path))):
            self.wait_for_video_slot()
            return
        path = self.pending_path
        if self.proxies is not None and path and path != self.video_path and path.lower().endswith(SUPPORTED_EXT):
            side = round(self.image_label.width() * self.image_label.devicePixelRatioF())
            result = self.proxies.request(self, path, side, self.next_proxy_ready, with_audio=self.play_audio)
            if result is None:
                if self.transitions.suspend_video_turn(self, path):
                    self.deferred_proxy_path = path
                self.waiting_next_proxy = True
                self.restart_current_video(self.player.source())
                return
        self.begin_fade_out(until_end=until_end, duration=duration)

    def next_proxy_ready(self, path):
        if self.disposed or not self.waiting_next_proxy:
            return
        self.waiting_next_proxy = False
        if path == self.pending_path:
            self.deferred_proxy_path = None
            self.playlist.failed_videos.add(path)
            self.playlist.release_other(self, self.video_path)
            self.fade_out()
            return
        self.restore_video_turn()
        self.begin_fade_out()

    def restore_video_turn(self):
        if self.deferred_proxy_path is not None:
            self.transitions.defer_video(self, self.deferred_proxy_path)
            self.deferred_proxy_path = None

    def begin_fade_out(self, *, until_end=False, duration=None):
        self.transitions.request(self, lambda: self.run_fade_out(until_end, duration))

    def run_fade_out(self, until_end, duration):
        if (self.pending_path and self.pending_path.lower().endswith(SUPPORTED_EXT)
                and not self.transitions.video_available(self, fixed=bool(self.fixed_path))):
            self.pending_path = self.media_with_available_slot(self.pending_path, self.video_path)
            if self.pending_path in (None, self.video_path):
                self.wait_for_video_slot()
                self.transitions.release(self)
                return
        if self.replayed_while_queued:
            # 排隊時已經開始下一輪，輪到就用完整淡出時間切換。
            until_end, duration = False, None
            self.replayed_while_queued = False
        if until_end:
            remaining = self.player.duration() - self.player.position()
            if self.player.mediaStatus() == QMediaPlayer.EndOfMedia or remaining <= 0:
                until_end, duration = False, None
            else:
                duration = min(duration, remaining)
        self.fade_phase = "out_at_end" if until_end else "out"
        if self.image_label.isHidden():
            self.finish_fade()
        elif (self.image_label.frame is None and self.pending_path
              and self.pending_path.lower().endswith(SUPPORTED_EXT)):
            # 圖片淡出時可以同時載入下一支影片；影片淡出時保留原播放器更新影格。
            path, self.pending_path = self.pending_path, None
            self.start_video(path)
        else:
            self.animate_opacity(0, self.fades["fade_out_ms"] if duration is None else duration)

    def finish_fade(self):
        if self.fade_phase in ("out", "out_at_end"):
            if self.fade_phase == "out_at_end" and self.player.mediaStatus() != QMediaPlayer.EndOfMedia:
                self.load_timer.start(EMPTY_BOX_RETRY_MS)
                return
            path, self.pending_path = self.pending_path, None
            self.start_media(path)
        elif self.fade_phase == "out_to_video":
            self.show_video_frame(self.last_frame)
        elif self.fade_phase in ("image_in", "video_in"):
            video = self.fade_phase == "video_in"
            self.fade_phase = None
            self.transitions.release(self)
            if video and self.player.mediaStatus() == QMediaPlayer.EndOfMedia:
                self.on_status_changed(QMediaPlayer.EndOfMedia)
        elif self.fade_phase in ("waiting_for_proxy", "waiting_for_video"):
            self.image_label.hide()
            self.image_label.set_video_frame(None)
            self.image_label.clear()
            self.image = QPixmap()
            if self.fade_phase == "waiting_for_proxy":
                self.transitions.release(self)

    def transition_timed_out(self):
        if self.fade_phase == "out_at_end":
            self.fade_phase = "out"
            self.finish_fade()
        else:
            self.skip_failed()

    @Slot(QMediaPlayer.Error, str)
    def on_error(self, err, msg):
        if (self.fade_phase not in ("out", "waiting_for_proxy") and self.video_path
                and self.video_path.lower().endswith(SUPPORTED_EXT)):
            print(f"[{self.video_path}] 播放錯誤: {err} {msg}")
            self.skip_failed()

    def skip_failed(self):
        # 本次執行略過無法顯示的檔案，等 Qt 處理完目前的事件再接續。
        self.playlist.failed_videos.add(self.video_path)
        if self.waiting_next_proxy:
            self.waiting_next_proxy = False
            self.proxies.cancel(self)
        self.deferred_proxy_path = None
        self.video_path = None
        self.playlist.release_other(self, None)
        self.media_timer.stop()
        self.fade.stop()
        self.fade_phase = None
        self.release_video_source()
        self.transitions.release(self)
        if not self.fixed_path or self.fixed_interval is not None:
            QTimer.singleShot(0, self, self.play_next)

    @Slot(QMediaPlayer.MediaStatus)
    def on_status_changed(self, status):
        if (self.fixed_path and self.fixed_interval != 0) or status != QMediaPlayer.EndOfMedia:
            return
        if self.fade_phase == "out_at_end":
            if self.fade.state() == QPropertyAnimation.State.Stopped:
                self.finish_fade()
            return
        if not self.video_path or not self.video_path.lower().endswith(SUPPORTED_EXT):
            return
        if self.player.duration() <= 0 and not self.loop_video:
            frame_end = self.last_frame.endTime() // 1000 if self.last_frame is not None else 0
            self.configure_video_timing(max(self.player.position(), frame_end))
        if (not self.loop_video and not self.waiting_next_proxy
                and self.fade_phase not in ("out", "out_to_video", "waiting_for_proxy")):
            self.fade_out()
        if self.loop_video or self.waiting_next_proxy or self in self.transitions.pending:
            # 延後到播放後端處理完片尾事件，再用同一個來源接續播放。
            source = self.player.source()
            QTimer.singleShot(0, self, lambda: self.restart_current_video(source))

    def restart_current_video(self, source):
        pending = self.transitions.pending
        # 第一個項目即將取得空閒名額時，讓它直接淡出。
        queued = self in pending and (self.transitions.owner is not None or next(iter(pending)) is not self)
        if (not self.disposed and (self.loop_video or self.waiting_next_proxy or queued)
                and self.player.source() == source
                and self.player.mediaStatus() == QMediaPlayer.EndOfMedia):
            if queued:
                self.replayed_while_queued = True
            self.player.setPosition(0)
            self.player.play()


# 主視窗負責顯示背景圖、建立影片框，以及在視窗尺寸變動時重新排版。
class WallpaperWindow(QWidget):
    def __init__(self, screen, configs, profile):
        super().__init__()
        self.transitions = media_transitions()
        self.setAttribute(Qt.WA_DeleteOnClose, True)
        self.setWindowFlags(Qt.FramelessWindowHint | Qt.Tool)
        self.setGeometry(screen.geometry())

        base_dir = get_base_dir()
        self.profile = profile
        folder = get_video_folder(base_dir, profile, configs)
        config = self.applied_config = configs.get(profile, {})
        self.bg_ms = interval_ms(config.get("bg_seconds", 30), "bg_seconds")
        media_root = Path(get_video_base_dir(base_dir))
        audio_path = config.get("external_audio") if config.get("external_audio_enabled", True) else None
        self.external_audio_path = media_root / audio_path if audio_path else None
        self.external_player = None
        self.background_volume = config.get("background_volume", DEFAULT_VOLUME)
        self.box_volume = config.get("box_volume", DEFAULT_VOLUME)
        self.fullscreen_audio_muted = False
        self.background_audio = config.get("background_audio", False) and not audio_path
        self.box_audio = config.get("box_audio", False) and not (self.background_audio or audio_path)
        self.image_ms = max(1000, interval_ms(config.get("box_image_seconds", 5), "box_image_seconds"))
        video_seconds = config.get("box_video_seconds")
        self.video_ms = None if video_seconds is None else interval_ms(video_seconds, "box_video_seconds")
        self.video_actions = video_actions(config)
        self.fades = fade_timings(config)
        self.optimize_resolution = config.get("optimize_resolution", DEFAULT_OPTIMIZE_RESOLUTION)
        self.rounded_corners = config.get("rounded_corners", False)
        self.paused = False
        self.paused_positions = None

        # 背景使用素材資料夾內的 bg，原有背景作為備用。
        self.bg_label = MediaLabel(self)
        self.bg_label.setAlignment(Qt.AlignCenter)
        self.bg_label.video_options.aspectRatioMode = background_aspect_mode(config.get("background_fit"))
        self.bg_label.setStyleSheet("background-color: black;")
        self.bg_folder = media_folder(media_root, folder, config.get("bg_folder"), "bg")
        self.bg_single = self.bg_folder is not None and Path(self.bg_folder).is_file()
        self.bg_player = None
        self.bg_failed = set()
        self.bg_disposed = False
        self.bg_path = ""
        self.bg_fallback = os.path.join(base_dir, BG_IMAGE)
        self.bg_pixmap = QPixmap()
        self.bg_timer = QTimer(self)
        self.bg_timer.setSingleShot(True)
        self.bg_timer.timeout.connect(self.advance_background)
        self.bg_watchdog = QTimer(self)
        self.bg_watchdog.setInterval(1000)
        self.bg_watchdog.timeout.connect(self.check_background_video)
        self.bg_last_frame_at = 0
        self.bg_retried = False

        # 同一個螢幕上的播放框共用所選的素材資料夾。
        active_folder = media_folder(media_root, folder, config.get("active_folder"), "active")
        self.playlist = VideoPlaylist(active_folder)
        const_folder = Path(folder) / "const" if folder else None
        rects, self.use_short_edge = get_box_layout(config)
        indices = enabled_box_indices(config, len(rects))
        filenames = const_files(config)
        angles = const_rotations(config)
        zooms = const_zooms(config)
        self.box_rects = [rects[index] for index in indices]
        self.const_paths = [const_file_path(const_folder, filenames[index]) if index < len(filenames) else None
                            for index in indices]
        self.const_sources = [const_folder_settings(config, index) for index in indices]
        self.const_audio = [const_audio_settings(config, index) for index in indices]
        self.const_angles = [angles[index] if index < len(angles) else 0 for index in indices]
        self.const_zooms = [zooms[index] if index < len(zooms) else DEFAULT_CONST_ZOOM for index in indices]
        self.boxes = [self.make_box(index, rect) for index, rect in enumerate(self.box_rects)]
        self.relayout()

    def has_visual_media(self):
        if Path(self.bg_fallback).is_file() or background_files(self.bg_folder):
            return True
        count = len(self.box_rects)
        fixed = self.const_paths[:count]
        if any(path is not None and (bool(scan_media(path, CONST_FOLDER_EXTENSIONS[mode]))
                                    if mode in CONST_FOLDER_EXTENSIONS else path.is_file())
               for path, (mode, _) in zip(fixed, self.const_sources)):
            return True
        has_active_box = len(fixed) < count or any(path is None for path in fixed)
        return has_active_box and bool(self.playlist.scan())

    def make_box(self, index, rect):
        path = self.const_paths[index] if index < len(self.const_paths) else None
        angle = self.const_angles[index] if index < len(self.const_angles) else 0
        mode, seconds = self.const_sources[index] if index < len(self.const_sources) else ("file", 0)
        interval = None
        if path is not None and mode != "file":
            interval = interval_ms(seconds, "Const interval") if seconds else 0
        active_count = len(self.box_rects) - sum(p is not None for p in self.const_paths[:len(self.box_rects)])
        if path is None:
            play_audio, volume = self.box_audio and active_count == 1, self.box_volume
        else:
            enabled, volume = self.const_audio[index]
            play_audio = (enabled and const_is_video(os.fspath(path), mode)
                          and not (self.background_audio or self.external_audio_path))
        box = VideoBox(self, self.playlist, rect, use_short_edge=self.use_short_edge,
                       image_ms=self.image_ms, video_ms=self.video_ms, fades=self.fades,
                       actions=self.video_actions, optimize_resolution=self.optimize_resolution,
                       fixed_path=os.fspath(path) if path is not None else None, fixed_rotation=angle,
                       play_audio=play_audio,
                       fixed_mode=mode, fixed_interval=interval)
        box.image_label.rounded_corners = self.rounded_corners
        if box.player.audioOutput() is not None:
            output = box.player.audioOutput()
            output.setMuted(self.fullscreen_audio_muted)
            output.setVolume(volume / 100)
        if path is not None and (mode == "images" or is_const_image(os.fspath(path))) and index < len(self.const_zooms):
            box.image_label.image_zoom = self.const_zooms[index]
        return box

    def set_rounded_corners(self, enabled):
        self.rounded_corners = enabled
        for box in self.boxes:
            box.image_label.rounded_corners = enabled
            box.image_label.update()

    def start_playback(self, *, delay_ms=0, step_ms=0):
        if self.paused:
            return
        if not self.bg_path:
            self.advance_background()
        else:
            self.resume_background()
        starts = []
        if self.paused_positions is not None:
            positions, self.paused_positions = self.paused_positions, None
            available = set(self.playlist.scan())
            resumed = {}
            for box, (path, position) in zip(self.boxes, positions):
                if box.fixed_path and (path == box.fixed_path or (
                    box.fixed_interval is not None and path in box.playlist.scan()
                )):
                    if box.fixed_interval is not None:
                        box.playlist.last_video = path
                    resumed[box] = (path, position)
                elif not box.fixed_path and path in available and path not in self.playlist.reservations:
                    self.playlist.reservations[path] = box
                    resumed[box] = (path, position)
            for box in self.boxes:
                if box in resumed:
                    path, position = resumed[box]
                    starts.append((box, path, position))
                else:
                    starts.append((box, None, 0))
        else:
            # 暫時沒有可用檔案的框也會啟動，之後自行重試分配。
            starts = [(box, None, 0) for box in self.boxes]
        for index, (box, path, position) in enumerate(starts):
            self.schedule_box_start(box, path, position, delay_ms + index * step_ms)

    @staticmethod
    def schedule_box_start(box, path, position, delay):
        if delay:
            QTimer.singleShot(delay, box, lambda: WallpaperWindow.start_box(box, path, position))
        else:
            WallpaperWindow.start_box(box, path, position)

    @staticmethod
    def start_box(box, path, position):
        if not box.disposed:
            if path is None:
                box.play_next()
            else:
                box.start_media(path, position)

    def apply_resolution_mode(self, optimize, delay_ms, step_ms):
        if self.paused:
            self.optimize_resolution = optimize
            return
        self.paused_positions = [(box.video_path, box.player.position()) for box in self.boxes]
        self.dispose_boxes()
        self.optimize_resolution = optimize
        self.boxes = [self.make_box(index, rect) for index, rect in enumerate(self.box_rects)]
        self.relayout()
        if self.isVisible():
            self.start_playback(delay_ms=delay_ms, step_ms=step_ms)

    def pause_playback(self, pending_disposal=None):
        if self.paused:
            return
        self.paused = True
        self.transitions.clear_video_turn(self)
        self.bg_timer.stop()
        self.bg_watchdog.stop()
        if self.bg_player is not None:
            self.bg_player.pause()
        self.transitions.release(self)
        if self.external_player is not None:
            self.external_player.pause()
        self.paused_positions = [(box.video_path, box.player.position()) for box in self.boxes]
        if pending_disposal is None:
            self.dispose_boxes()
        else:
            for box in self.boxes:
                box.stop_scheduling()
            pending_disposal.extend(self.boxes)
            self.boxes.clear()

    def resume_playback(self, delay_ms=0, step_ms=0):
        if not self.paused:
            return
        self.paused = False
        self.boxes = [self.make_box(index, rect) for index, rect in enumerate(self.box_rects)]
        self.relayout()
        if self.isVisible():
            self.start_playback(delay_ms=delay_ms, step_ms=step_ms)

    def apply_box_count(self, rects, use_short_edge, delay_ms, step_ms):
        self.box_rects = rects
        self.use_short_edge = use_short_edge
        if self.paused:
            return
        count = len(rects)
        for box in self.boxes[count:]:
            box.dispose()
        del self.boxes[count:]
        # 少掉的框獨立回收。保留的播放器可繼續播放當前素材。
        first_new = len(self.boxes)
        for index in range(first_new, count):
            box = self.make_box(index, rects[index])
            box.relayout(self.width(), self.height())
            self.boxes.append(box)
            if self.isVisible():
                self.schedule_box_start(box, None, 0, delay_ms + (index - first_new) * step_ms)
        if all(box.fixed_path for box in self.boxes):
            self.transitions.clear_video_turn(self)

    def dispose_boxes(self):
        for box in self.boxes:
            box.dispose()
        self.boxes.clear()

    def dispose(self):
        self.bg_disposed = True
        self.transitions.clear_video_turn(self)
        self.bg_timer.stop()
        self.stop_background_video()
        if self.external_player is not None:
            self.external_player.stop()
            self.external_player.setSource(QUrl())
        self.dispose_boxes()
        self.transitions.release(self)
        self.bg_pixmap = QPixmap()
        self.bg_label.clear()
        self.hide()
        self.deleteLater()

    def advance_background(self):
        if self.paused or self.bg_disposed:
            return
        self.bg_timer.stop()
        self.transitions.request(self, self.switch_background)

    def switch_background(self):
        files = background_files(self.bg_folder)
        index = bisect_right(files, self.bg_path)
        blocked_video = False
        for path in files[index:] + files[:index]:
            if path in self.bg_failed:
                continue
            if path.lower().endswith(SUPPORTED_EXT):
                if path == self.bg_path and self.bg_player is not None:
                    self.resume_background()
                    if not self.bg_single and not self.bg_timer.isActive():
                        self.bg_timer.start(self.bg_ms)
                    self.transitions.release(self)
                    return
                if not self.transitions.video_available(self, fixed=True):
                    blocked_video = True
                    continue
                self.set_background_video(path)
                return
            if path == self.bg_path:
                self.resume_background()
                self.transitions.release(self)
                return
            tracing = has_flag("--trace-media")
            if tracing:
                print(f"[media] Read background: {path}", flush=True)
            pixmap = QPixmap(path)
            if tracing:
                print(f"[media] Background read {'failed' if pixmap.isNull() else 'finished'}: {path}", flush=True)
            if not pixmap.isNull():
                self.stop_background_video()
                self.bg_path, self.bg_pixmap = path, pixmap
                self.fit_background()
                self.resume_background()
                self.transitions.release(self)
                return
        if self.bg_path != self.bg_fallback:
            self.stop_background_video()
            self.bg_path = self.bg_fallback
            self.bg_pixmap = QPixmap(self.bg_fallback)
            self.fit_background()
        self.resume_background()
        if self.bg_single and blocked_video:
            self.bg_timer.start(EMPTY_BOX_RETRY_MS)
        self.transitions.release(self)

    def resume_background(self):
        if self.isVisible() and self.external_audio_path is not None:
            if self.external_player is None:
                self.external_player = QMediaPlayer(self)
                self.external_player.setAudioOutput(self.make_background_audio_output(self.external_player))
                self.external_player.setLoops(QMediaPlayer.Loops.Infinite.value)
                self.external_player.setSource(QUrl.fromLocalFile(os.fspath(self.external_audio_path)))
            self.external_player.play()
        if self.bg_player is not None and not self.bg_player.source().isEmpty():
            if self.bg_path in self.bg_failed:
                self.advance_background()
            elif self.isVisible():
                self.play_background_video()
        elif self.bg_folder is not None and not self.bg_single and not self.bg_timer.isActive():
            self.bg_timer.start(self.bg_ms)

    def set_background_video(self, path):
        self.stop_background_video()
        self.transitions.videos[self] = True
        if has_flag("--trace-media"):
            print(f"[media] Open background video: {path}", flush=True)
        self.bg_player = QMediaPlayer(self)
        if self.background_audio:
            self.bg_player.setAudioOutput(self.make_background_audio_output(self.bg_player))
        sink = LatestFrameSink(self.bg_player)
        sink.frame_ready.connect(self.show_background_frame, Qt.QueuedConnection)
        self.bg_player.setVideoSink(sink)
        self.bg_player.mediaStatusChanged.connect(self.background_status_changed)
        self.bg_player.errorOccurred.connect(self.background_video_failed)
        self.bg_timer.stop()
        self.bg_watchdog.stop()
        self.bg_retried = False
        self.bg_pixmap = QPixmap()
        self.bg_label.clear()
        self.bg_path = path
        self.bg_player.setLoops(QMediaPlayer.Loops.Once.value)
        self.bg_player.setSource(QUrl.fromLocalFile(path))
        if self.isVisible():
            self.play_background_video()

    def play_background_video(self):
        if not self.bg_watchdog.isActive():
            self.bg_last_frame_at = monotonic()
            self.bg_watchdog.start()
        self.bg_player.play()

    def stop_background_video(self):
        self.bg_watchdog.stop()
        self.transitions.release_video_slot(self)
        self.bg_label.set_video_frame(None)
        player = self.bg_player
        self.bg_player = None
        if player is None:
            return
        tracing = has_flag("--trace-media")
        if tracing:
            print(f"[media] Close background video: {self.bg_path}", flush=True)
        player.blockSignals(True)
        sink = player.videoSink()
        if sink is not None:
            sink.blockSignals(True)
            sink.take_frame()
            sink.setVideoFrame(QVideoFrame())
            player.setVideoSink(None)
        player.stop()
        player.setSource(QUrl())
        player.deleteLater()
        if tracing:
            print(f"[media] Background video closed: {self.bg_path}", flush=True)

    @Slot()
    def show_background_frame(self):
        sink = self.sender()
        if self.bg_player is None or sink is not self.bg_player.videoSink():
            return
        frame = sink.take_frame()
        if frame is not None and not self.paused and not self.bg_disposed:
            self.bg_last_frame_at = monotonic()
            self.bg_label.set_video_frame(frame)
            if self.transitions.owner is self:
                self.transitions.release(self)
            if not self.bg_single and not self.bg_timer.isActive() and self not in self.transitions.pending:
                self.bg_timer.start(self.bg_ms)

    def background_status_changed(self, status):
        if self.sender() is self.bg_player and status == QMediaPlayer.EndOfMedia:
            QTimer.singleShot(0, self, self.restart_background_video)

    def restart_background_video(self):
        if (self.bg_player is not None and not self.paused and not self.bg_disposed and self.isVisible()
                and self.bg_player.mediaStatus() == QMediaPlayer.EndOfMedia):
            self.bg_player.setPosition(0)
            self.bg_player.play()

    def background_video_failed(self, _error, _message):
        player = self.bg_player
        if player is None or self.sender() is not player:
            return
        self.bg_failed.add(self.bg_path)
        QTimer.singleShot(0, self, lambda: self.advance_background() if self.bg_player is player else None)

    def check_background_video(self):
        if monotonic() - self.bg_last_frame_at < 3:
            return
        self.transitions.request(self, self.retry_background_video)

    def retry_background_video(self):
        if monotonic() - self.bg_last_frame_at < 3:
            self.transitions.release(self)
            return
        if self.bg_retried:
            self.bg_failed.add(self.bg_path)
            self.advance_background()
            return
        self.bg_retried = True
        self.bg_last_frame_at = monotonic()
        source = self.bg_player.source()
        position = self.bg_player.position()
        self.bg_player.stop()
        if self.bg_player.isSeekable():
            self.bg_player.setPosition(position)
        if self.bg_player.source() == source:
            self.bg_player.play()

    def fit_background(self):
        # 圖片和影片使用同一種背景縮放方式。
        if self.bg_pixmap.isNull():
            self.bg_label.clear()
        else:
            dpr = self.bg_label.devicePixelRatioF()
            pixmap = self.bg_pixmap.scaled(
                self.bg_label.size() * dpr, self.bg_label.video_options.aspectRatioMode, Qt.SmoothTransformation)
            pixmap.setDevicePixelRatio(dpr)
            self.bg_label.setPixmap(pixmap)

    def set_background_fit(self, mode):
        self.bg_label.video_options.aspectRatioMode = background_aspect_mode(mode)
        self.fit_background()
        self.bg_label.update()

    def make_background_audio_output(self, player):
        output = QAudioOutput(player)
        output.setVolume(self.background_volume / 100)
        output.setMuted(self.fullscreen_audio_muted)
        return output

    def set_fullscreen_audio_muted(self, muted):
        if muted == self.fullscreen_audio_muted:
            return
        self.fullscreen_audio_muted = muted
        for player in (self.bg_player, self.external_player, *(box.player for box in self.boxes)):
            if player is not None and player.audioOutput() is not None:
                player.audioOutput().setMuted(muted)

    def set_background_volume(self, volume):
        self.background_volume = volume
        for player in (self.bg_player, self.external_player):
            if player is not None and player.audioOutput() is not None:
                player.audioOutput().setVolume(volume / 100)

    def set_box_volume(self, volume):
        self.box_volume = volume
        for box in self.boxes:
            output = box.player.audioOutput()
            if output is not None and not box.fixed_path:
                output.setVolume(volume / 100)

    def relayout(self):
        sw, sh = self.width(), self.height()
        self.bg_label.setGeometry(0, 0, sw, sh)
        self.fit_background()
        for b in self.boxes:
            b.relayout(sw, sh)
        self.bg_label.lower()  # 只調整程式內的順序，讓背景排在影片框下方。

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self.relayout()

    def closeEvent(self, event):
        # 關閉桌布視窗時一併結束 Qt，讓 VS Code 可以重新執行程式。
        super().closeEvent(event)
        if event.isAccepted():
            QApplication.quit()


def ordered_screens():
    # 只有初次配對和 --monitor 的索引使用這個順序。
    primary = QApplication.primaryScreen()
    return sorted(QApplication.screens(), key=lambda screen: screen != primary)


def display_identity(screen):
    name = screen.name()
    label = screen.model() or name
    if sys.platform == "win32":
        device = DisplayDevice()
        device.cb = ctypes.sizeof(device)
        # EDD_GET_DEVICE_INTERFACE_NAME 取得實體螢幕的識別碼。
        if user32.EnumDisplayDevicesW(name, 0, ctypes.byref(device), 1) and device.device_id:
            return device.device_id.casefold(), screen.model() or device.description or name
    serial = screen.serialNumber()
    if serial:
        return f"edid:{screen.manufacturer()}:{screen.model()}:{serial}".casefold(), label
    return f"qt:{name}".casefold(), label


def default_assignments(displays, assignments, configs):
    first = min(configs)
    paired = {key: number for key, number in assignments.items() if number == 0 or number in configs}
    for number, (key, _) in enumerate(displays, 1):
        paired.setdefault(key, number if number in configs else first)
    return paired


def pick_screen():
    # --monitor 從 1 開始編號。沒有指定或編號無效時使用主螢幕。
    screens = ordered_screens()
    mon = get_arg("--monitor")
    try:
        n = int(mon) if mon else None
    except ValueError:
        n = None
    if n and 1 <= n <= len(screens):
        return screens[n - 1]
    return QApplication.primaryScreen()


def pick_screens():
    if not QApplication.screens():
        return []
    # 有指定 --monitor 時只使用該螢幕，方便單獨測試。
    args = sys.argv[1:]
    if any(arg == "--monitor" or arg.startswith("--monitor=") for arg in args):
        return [pick_screen()]
    if getattr(sys, "frozen", False) or has_flag("--all-monitors"):
        return ordered_screens()
    return [QApplication.primaryScreen()]


def startup_task_command():
    script = r"""
    $ErrorActionPreference = 'Stop'
    $user = [Security.Principal.WindowsIdentity]::GetCurrent().User.Value
    $taskName = 'Citlali Engine - ' + $user
    $exe = $env:CITLALI_STARTUP_EXE
    $scheduler = New-Object -ComObject Schedule.Service
    $scheduler.Connect()
    $root = $scheduler.GetFolder('\')
    $existing = $root.GetTasks(1) | Where-Object { $_.Name -eq $taskName }
    if ($null -eq $existing -or $existing.Definition.Actions.Item(1).Path -ne $exe) {
        $task = $scheduler.NewTask(0)
        $task.RegistrationInfo.Description = 'Starts Citlali Engine at sign-in'
        $task.Principal.UserId = $user
        $task.Principal.LogonType = 3 # TASK_LOGON_INTERACTIVE_TOKEN
        $task.Principal.RunLevel = 0 # TASK_RUNLEVEL_LUA
        $trigger = $task.Triggers.Create(9) # TASK_TRIGGER_LOGON
        $trigger.UserId = $user
        $task.Settings.DisallowStartIfOnBatteries = $false
        $task.Settings.StopIfGoingOnBatteries = $false
        $task.Settings.ExecutionTimeLimit = 'PT0S'
        $task.Settings.MultipleInstances = 2 # TASK_INSTANCES_IGNORE_NEW
        $action = $task.Actions.Create(0) # TASK_ACTION_EXEC
        $action.Path = $exe
        $action.WorkingDirectory = Split-Path -LiteralPath $exe
        # TASK_CREATE_OR_UPDATE and TASK_LOGON_INTERACTIVE_TOKEN
        $root.RegisterTaskDefinition($taskName, $task, 6, $user, $null, 3, $null) | Out-Null
    }

    # Migrate the shortcut created by earlier versions after registration succeeds.
    $shell = New-Object -ComObject WScript.Shell
    $startup = $shell.SpecialFolders.Item('Startup')
    $shortcutPath = Join-Path $startup 'Citlali Engine.lnk'
    if (Test-Path -LiteralPath $shortcutPath) {
        $shortcut = $shell.CreateShortcut($shortcutPath)
        if ($shortcut.Description -eq 'Citlali Engine' -or $shortcut.TargetPath -eq $exe) {
            Remove-Item -LiteralPath $shortcutPath
        }
    }
    """
    powershell = Path(os.environ.get("SystemRoot", r"C:\Windows")) / (
        "System32/WindowsPowerShell/v1.0/powershell.exe"
    )
    return [str(powershell), "-NoProfile", "-NonInteractive", "-WindowStyle", "Hidden", "-Command", script]


def startup_task_failed():
    QMessageBox.warning(None, "開機啟動設定失敗", "桌布設定已儲存。無法完成登入排程設定，下次儲存時會再試一次。")


def register_startup_task():
    if sys.platform != "win32" or not getattr(sys, "frozen", False):
        return
    try:
        subprocess.run(
            startup_task_command(),
            env={**os.environ, "CITLALI_STARTUP_EXE": sys.executable},
            creationflags=subprocess.CREATE_NO_WINDOW,
            capture_output=True,
            check=True,
            timeout=10,
        )
    except (OSError, subprocess.SubprocessError):
        startup_task_failed()


def make_settings_dialog(path, configs, assignments, media_root, wallpaper_enabled, video_limit):
    def validate(values):
        for number, config in values.items():
            try:
                if config["folder"] and config["folder"] != VIDEO_FOLDER and not (media_root / config["folder"]).is_dir():
                    raise ValueError(f"找不到素材資料夾：{config['folder']}")
                if config.get("bg_folder"):
                    background = media_root / config["bg_folder"]
                    if not background.is_dir() and not (
                        background.is_file() and background.suffix.lower() in IMAGE_EXT + SUPPORTED_EXT
                    ):
                        raise ValueError(f"找不到可用的 Background 資料夾或檔案：{background}")
                if config.get("active_folder") and not (media_root / config["active_folder"]).is_dir():
                    raise ValueError(f"找不到 Active 資料夾：{config['active_folder']}")
                if config.get("external_audio"):
                    audio = media_root / config["external_audio"]
                    if not audio.is_file() or audio.suffix.lower() not in AUDIO_EXT:
                        raise ValueError(f"找不到可用的外部音效：{audio}")
                rects, _ = get_box_layout(config)
                const_rotations(config)
                const_zooms(config)
                const_folder = media_root / config["folder"] / "const" if config["folder"] else None
                files = const_files(config)
                for index in enabled_box_indices(config, len(rects)):
                    if index >= len(files):
                        continue
                    filename = files[index]
                    path = const_file_path(const_folder, filename)
                    mode, _ = const_folder_settings(config, index)
                    const_audio_settings(config, index)
                    if filename and (path is None or (
                        not scan_media(path, CONST_FOLDER_EXTENSIONS[mode])
                        if mode in CONST_FOLDER_EXTENSIONS else not path.is_file()
                    )):
                        raise ValueError(f"找不到 Const 素材：{filename}")
                fade_timings(config)
                video_actions(config)
                for key in ("bg_seconds", "box_image_seconds", "box_video_seconds"):
                    if config[key] is not None:
                        interval_ms(config[key], key)
            except ValueError as error:
                raise ValueError(f"Set {number}：{error}") from error

    screens = ordered_screens()
    identities = [display_identity(screen) for screen in screens]
    assignments = default_assignments(identities, assignments, configs)
    displays = [(f"{label} · {screen.name()}" if label != screen.name() else label,
                 screen.geometry().size(), key, screen.geometry().size() * screen.devicePixelRatio())
                for screen, (key, label) in zip(screens, identities)]
    defaults = MONITOR_CONFIGS[1]
    current_screen = QApplication.screenAt(QCursor.pos()) or QApplication.primaryScreen()
    initial_display_key = identities[screens.index(current_screen)][0] if current_screen in screens else None
    dialog = SettingsDialog(path, configs, displays, assignments, media_root, defaults, validate,
                            preview_box_geometry, wallpaper_enabled=wallpaper_enabled,
                            initial_display_key=initial_display_key, video_limit=video_limit)
    dialog.ensurePolished()
    dialog.layout().activate()
    return dialog


class WallpaperSession:
    def __init__(self, app, configs, assignments, settings_path, should_attach, wallpaper_enabled,
                 waiting_for_first_save=False, video_limit=None):
        # 桌布是工具視窗，設定視窗關閉時仍應留在系統匣繼續執行。
        app.setQuitOnLastWindowClosed(False)
        self.screens = []
        self.screen_keys = []
        self.windows = []
        self.configs = configs
        self.assignments = assignments
        self.transitions = media_transitions()
        self.transitions.video_limit = video_limit
        self.waiting_for_first_save = waiting_for_first_save
        self.wallpaper_enabled = wallpaper_enabled and not waiting_for_first_save
        self.settings_path = settings_path
        self.should_attach = should_attach
        self.settings_dialog = None
        self.settings_above_fullscreen = False
        self.settings_cleanup = deque()
        self.settings_cleanup_timer = QTimer(app)
        self.settings_cleanup_timer.setSingleShot(True)
        self.settings_cleanup_timer.timeout.connect(self.clean_up_settings_playback)
        self.startup_registration = None
        self.tray = None
        self.covered_since = {}
        self.covered = set()
        self.last_signature = None
        self.sync_screens()
        self.update_proxy_sources()
        self.reload_settings()
        self.exit_requested = False
        self.reload_timer = QTimer(app)
        self.reload_timer.timeout.connect(self.on_tick)
        self.reload_timer.start(1000)
        if QSystemTrayIcon.isSystemTrayAvailable():
            icon = load_settings_icon(self.settings_path.parent)
            if icon.isNull():
                icon = app.style().standardIcon(QStyle.SP_DesktopIcon)
            self.tray = QSystemTrayIcon(icon, app)
            self.tray.setToolTip("CitLali Engine")
            self.update_tray_status(self.covered)
            self.tray_menu = QMenu()
            self.tray_menu.addAction("開啟設定", self.open_settings)
            self.tray_menu.addSeparator()
            self.tray_menu.addAction("結束桌布", self.exit_from_tray)
            self.tray.setContextMenu(self.tray_menu)
            self.tray.activated.connect(self.tray_activated)
            app.aboutToQuit.connect(self.tray.hide)
            self.tray.show()
            self.update_tray_status(self.covered)

    def tray_activated(self, reason):
        if reason == QSystemTrayIcon.Trigger:
            self.open_settings()

    def open_settings(self):
        if self.settings_dialog is None:
            try:
                configs, assignments, enabled, video_limit = load_settings(self.settings_path, MONITOR_CONFIGS)
                self.settings_dialog = make_settings_dialog(
                    self.settings_path, configs, assignments, self.settings_path.parent, enabled, video_limit)
            except (OSError, TypeError, ValueError) as error:
                QMessageBox.critical(None, "桌布設定錯誤", str(error))
                return
            self.settings_dialog.setAttribute(Qt.WA_DeleteOnClose, True)
            self.settings_dialog.finished.connect(self.settings_closed)
            self.update_settings_layer()
            self.settings_dialog.show()
        else:
            if self.settings_dialog.isMinimized():
                self.settings_dialog.setWindowState(self.settings_dialog.windowState() & ~Qt.WindowMinimized)
            self.update_settings_layer()
        dialog = self.settings_dialog

        def bring_to_front():
            if dialog is self.settings_dialog and dialog.isVisible() and not dialog.isActiveWindow():
                dialog.raise_()
                dialog.activateWindow()

        # After showing/restoring, let Windows finish mapping the native window first.
        QTimer.singleShot(0, dialog, bring_to_front)

    def settings_closed(self, result):
        self.settings_dialog = None
        self.settings_above_fullscreen = False
        if result == QDialog.Accepted:
            self.register_startup_task_async()
        QTimer.singleShot(0, self.on_tick)

    def update_settings_layer(self):
        if sys.platform != "win32" or self.settings_dialog is None:
            return
        dialog = self.settings_dialog
        screen = QApplication.screenAt(dialog.geometry().center()) or dialog.screen()
        covered = self.screen_is_covered(screen, desktop_covering_windows())
        if covered != self.settings_above_fullscreen:
            # 改變層級時保留原生視窗和尺寸，避免重新建立標題列。
            hwnd_topmost = -1
            hwnd_notopmost = -2
            keep_geometry_and_focus = 0x0001 | 0x0002 | 0x0010
            if user32.SetWindowPos(int(dialog.winId()), hwnd_topmost if covered else hwnd_notopmost,
                                   0, 0, 0, 0, keep_geometry_and_focus):
                self.settings_above_fullscreen = covered

    def stage_settings_playback(self, indices):
        for index in indices:
            window = self.windows[index]
            if window.boxes:
                window.pause_playback(self.settings_cleanup)
        if not self.settings_cleanup:
            return False
        self.last_signature = None
        self.settings_cleanup_timer.start(50)
        return True

    def clean_up_settings_playback(self):
        if self.settings_cleanup:
            self.settings_cleanup.popleft().dispose()
            # 讓 Qt 在每個播放器之間處理原生解碼器及視窗的清理事件。
            self.settings_cleanup_timer.start(50)
        elif self.settings_dialog is None:
            self.on_tick()

    def register_startup_task_async(self):
        if sys.platform != "win32" or not getattr(sys, "frozen", False) or self.startup_registration is not None:
            return
        process = QProcess(QApplication.instance())
        self.startup_registration = process
        environment = QProcessEnvironment.systemEnvironment()
        environment.insert("CITLALI_STARTUP_EXE", sys.executable)
        process.setProcessEnvironment(environment)
        process.setStandardOutputFile(QProcess.nullDevice())
        process.setStandardErrorFile(QProcess.nullDevice())
        timeout = QTimer(process)
        timeout.setSingleShot(True)
        timeout.timeout.connect(process.kill)

        def complete(success):
            if self.startup_registration is not process:
                return
            self.startup_registration = None
            timeout.stop()
            process.deleteLater()
            if not success and not self.exit_requested:
                startup_task_failed()

        process.finished.connect(lambda code, status: complete(code == 0 and status == QProcess.NormalExit))
        process.errorOccurred.connect(lambda error: complete(False) if error == QProcess.FailedToStart else None)
        program, *arguments = startup_task_command()
        timeout.start(10000)
        process.start(program, arguments)

    def exit_from_tray(self):
        self.exit_requested = True
        self.on_tick()

    def request_exit(self, signum, frame):
        # Python 的 Ctrl+C 交給事件迴圈處理，避免在繪製中關閉 Qt 物件。
        self.exit_requested = True

    def on_tick(self):
        if has_flag("--trace-media") and sys.stderr is not None:
            faulthandler.dump_traceback_later(12, repeat=True)
        if self.exit_requested:
            self.reload_timer.stop()
            self.settings_cleanup_timer.stop()
            while self.settings_cleanup:
                self.settings_cleanup.popleft().dispose()
            for window in self.windows:
                window.dispose()
            QApplication.quit()
            return
        if self.settings_cleanup or (self.settings_dialog is None and self.settings_cleanup_timer.isActive()):
            return
        if self.settings_above_fullscreen:
            self.update_settings_layer()
        self.sync_screens()
        # 用單調時間計算連續遮蔽，每個螢幕分開計時。
        now = monotonic()
        covering = self.covered_screens()
        for index, window in enumerate(self.windows):
            window.set_fullscreen_audio_muted(index in covering)
        self.covered_since = {
            index: self.covered_since.get(index, now) for index in covering
        }
        covered = {index for index, since in self.covered_since.items()
                   if now - since >= FULLSCREEN_RELEASE_SECONDS}
        for index in covered:
            self.windows[index].pause_playback()
        if self.covered - covered:
            self.last_signature = None
        self.covered = covered
        if self.settings_dialog is None:
            self.reload_settings()
            if self.settings_cleanup:
                return
        for index, window in enumerate(self.windows):
            if window.paused and index not in self.covered:
                window.resume_playback(*self.playback_start_delays(index))
        self.show_pending_windows()
        self.update_tray_status(self.covered)

    def fixed_video_demand(self, configs, assignments, screens):
        base_dir = get_base_dir()
        demand = 0
        for screen in screens:
            profile = assignments.get(display_identity(screen)[0])
            if profile:
                config = configs[profile]
                main = get_video_folder(base_dir, profile, configs)
                count = len(get_box_layout(config)[0])
                background, const, _ = video_capacity_usage(
                    self.settings_path.parent, {**config, "box_count": count}, main)
                demand += background + const
        return demand

    def sync_screens(self, *, rebuild=False):
        screens = pick_screens() if self.wallpaper_enabled else []
        ordered = ordered_screens()
        identities = [display_identity(screen) for screen in ordered]
        assignments = default_assignments(identities, self.assignments, self.configs)
        screens = [screen for screen in screens if assignments[identities[ordered.index(screen)][0]] != 0]
        keys = [(id(screen), identities[ordered.index(screen)][0], screen.geometry(), screen.devicePixelRatio())
                for screen in screens]
        if not rebuild and keys == self.screen_keys:
            return
        if self.transitions.video_limit is not None:
            demand = self.fixed_video_demand(self.configs, assignments, screens)
            rebuild = rebuild or demand > self.transitions.reserved_fixed
            self.transitions.reserved_fixed = demand

        # 螢幕、位置或縮放比例改變時，重建受影響的桌布視窗。
        previous = {key[:2]: index for index, key in enumerate(self.screen_keys)}
        kept = {}
        for index, key in enumerate(keys):
            old_index = previous.get(key[:2])
            if not rebuild and old_index is not None and key == self.screen_keys[old_index]:
                kept[index] = old_index

        windows = [self.windows[kept[index]] if index in kept else
                   WallpaperWindow(screen, self.configs, assignments[keys[index][1]])
                   for index, screen in enumerate(screens)]
        kept_indices = set(kept.values())
        for index, window in enumerate(self.windows):
            if index not in kept_indices:
                window.dispose()
        self.covered_since = {index: self.covered_since[old] for index, old in kept.items()
                              if old in self.covered_since}
        self.covered = {index for index, old in kept.items() if old in self.covered}
        self.screens = screens
        self.screen_keys = keys
        self.windows = windows
        self.update_proxy_sources()
        self.last_signature = None
        new_indices = set(range(len(windows))) - kept.keys()
        # 第一次輪詢前可能已經有全螢幕視窗，先更新靜音再啟動播放。
        covering = self.covered_screens() & new_indices if new_indices else set()
        if covering:
            now = monotonic()
            for index in covering:
                self.covered_since[index] = now
        for index, (screen, window) in enumerate(zip(screens, windows)):
            if index in new_indices:
                window.set_fullscreen_audio_muted(index in covering)
                self.show_window(screen, window, index)

    def update_proxy_sources(self):
        folders = {window.playlist.folder for window in self.windows}
        for window in self.windows:
            for path, (mode, _) in zip(window.const_paths[:len(window.box_rects)], window.const_sources):
                if path is not None:
                    if mode == "videos":
                        folders.add(path)
                    elif mode == "file" and path.suffix.lower() in SUPPORTED_EXT:
                        folders.add(path.parent)
        video_proxy_cache().set_active_folders(folders)

    def update_tray_status(self, covered):
        if self.tray is None:
            return
        screens = ordered_screens()
        numbers = [str(screens.index(self.screens[index]) + 1) for index in sorted(covered)]
        tooltip = "CitLali Engine"
        if self.waiting_for_first_save:
            tooltip += "\n點一下開啟設定"
        elif not self.wallpaper_enabled:
            tooltip += "\n目前使用 Windows 桌布"
        elif numbers:
            tooltip += "\n已暫停輪播的螢幕：" + "、".join(numbers)
        if tooltip != self.tray.toolTip():
            self.tray.setToolTip(tooltip)

    @staticmethod
    def desktop_bounds(screen):
        geometry = screen.geometry()
        dpr = screen.devicePixelRatio()
        return (geometry.x(), geometry.y(), round(geometry.width() * dpr),
                round(geometry.height() * dpr))

    def covered_screens(self):
        if not self.screens or not self.should_attach or sys.platform != "win32":
            return set()
        windows = desktop_covering_windows()
        if not windows:
            return set()
        active_screens = QApplication.screens()
        return {index for index, screen in enumerate(self.screens)
                if screen in active_screens and self.screen_is_covered(screen, windows)}

    @classmethod
    def screen_is_covered(cls, screen, windows):
        if screen is None:
            return False
        x, y, width, height = cls.desktop_bounds(screen)
        geometry = screen.geometry()
        work = screen.availableGeometry()
        dpr = screen.devicePixelRatio()
        work_left = x + round((work.x() - geometry.x()) * dpr)
        work_top = y + round((work.y() - geometry.y()) * dpr)
        work_right = work_left + round(work.width() * dpr)
        work_bottom = work_top + round(work.height() * dpr)
        for (left, top, right, bottom), maximized in windows:
            # 容許 Qt 和 Windows 的 DPI 取整相差 1 像素。
            if left <= x + 1 and top <= y + 1 and right >= x + width - 1 and bottom >= y + height - 1:
                return True
            if (maximized and left <= work_left + 1 and top <= work_top + 1
                    and right >= work_right - 1 and bottom >= work_bottom - 1):
                return True
        return False

    def prepare_window(self, screen, window):
        if not self.should_attach:
            return True
        window.setAttribute(Qt.WA_ShowWithoutActivating, True)
        return attach_to_desktop(int(window.winId()), *self.desktop_bounds(screen))

    def activate_window(self, screen, window):
        window.show()
        if self.should_attach:
            # Qt 顯示時會重設位置與層級，完成顯示後套回桌面座標與圖示層級。
            hwnd = int(window.winId())
            parent = user32.GetParent(hwnd)
            icons = user32.FindWindowExW(parent, None, "SHELLDLL_DefView", None) if parent else None
            is_child = user32.GetWindowLongW(hwnd, -16) & 0x40000000
            if not parent or not is_child or not position_desktop_window(hwnd, icons, *self.desktop_bounds(screen)):
                window.hide()
                return False
        return True

    def playback_start_delays(self, index):
        # 交錯不同螢幕的播放器啟動，先讓舊的解碼器和轉檔工作釋放。
        return (index + 1) * PLAYBACK_START_STEP_MS, len(self.screens) * PLAYBACK_START_STEP_MS

    def show_window(self, screen, window, index):
        if not window.has_visual_media():
            return False
        if self.prepare_window(screen, window) and self.activate_window(screen, window):
            delay, step = self.playback_start_delays(index)
            window.start_playback(delay_ms=delay, step_ms=step)
            return True
        return False

    def show_pending_windows(self):
        screens = QApplication.screens()
        for index, (screen, window) in enumerate(zip(self.screens, self.windows)):
            if screen in screens and not window.isVisible():
                self.show_window(screen, window, index)

    def reload_settings(self):
        # 儲存時會替換整份 JSON，因此每次檢查檔案狀態，無須重啟 EXE。
        try:
            stat = self.settings_path.stat()
            signature = (stat.st_mtime_ns, stat.st_size, stat.st_ino)
        except FileNotFoundError:
            if self.waiting_for_first_save:
                return
            signature = ()
        except OSError:
            return
        if signature == self.last_signature:
            return
        self.last_signature = signature

        replacements = {}
        counts = {}
        resolution_switches = {}
        corner_updates = {}
        background_fit_updates = {}
        background_volume_updates = {}
        box_volume_updates = {}
        try:
            configs, saved_assignments, enabled, video_limit = load_settings(self.settings_path, MONITOR_CONFIGS)
            self.waiting_for_first_save = False
            identities = [display_identity(screen) for screen in ordered_screens()]
            assignments = default_assignments(identities, saved_assignments, configs)
            if assignments != saved_assignments:
                try:
                    save_settings(self.settings_path, None, assignments)
                except OSError as error:
                    if sys.stderr is not None:
                        print(f"無法記住螢幕桌布配對：{error}", file=sys.stderr)
            fixed_demand = self.fixed_video_demand(configs, assignments, pick_screens()) if enabled and video_limit else 0
            rebuild = (video_limit != self.transitions.video_limit
                       or fixed_demand != self.transitions.reserved_fixed)
            if enabled != self.wallpaper_enabled or rebuild:
                if self.stage_settings_playback(range(len(self.windows))):
                    return
                self.configs = configs
                self.assignments = assignments
                self.wallpaper_enabled = enabled
                self.transitions.video_limit = video_limit
                self.transitions.reserved_fixed = fixed_demand
                self.sync_screens(rebuild=rebuild)
                return
            applied = {}
            for index, screen in enumerate(self.screens):
                number = assignments[self.screen_keys[index][1]]
                if number == 0:
                    continue
                previous = self.windows[index]
                previous_config = previous.applied_config
                config = configs.get(number, {})
                # 遮蔽時保留目前的背景與版面，解除遮蔽後再套用該螢幕的新設定。
                if index in self.covered:
                    continue
                applied[index] = config
                if previous.profile != number:
                    replacements[index] = number
                    continue
                changed = {key for key in previous_config.keys() | config.keys()
                           if previous_config.get(key) != config.get(key)}
                changed.difference_update(("custom_set_name", "set_name"))
                for key, updates in (("background_volume", background_volume_updates),
                                     ("box_volume", box_volume_updates)):
                    volume = config.get(key, DEFAULT_VOLUME)
                    changed.discard(key)
                    if previous_config.get(key, DEFAULT_VOLUME) != volume:
                        updates[index] = volume
                if previous_config.get("background_fit", DEFAULT_BACKGROUND_FIT) == config.get(
                    "background_fit", DEFAULT_BACKGROUND_FIT
                ):
                    changed.discard("background_fit")
                for key in ("bg_folder", "active_folder", "box_const_rotations", "box_const_zooms",
                            "background_audio", "box_audio", "external_audio", "box_const_modes", "box_const_seconds",
                            "box_const_audio", "box_const_volumes", "box_bypass"):
                    if not (previous_config.get(key) or config.get(key)):
                        changed.discard(key)
                if not (previous_config.get("external_audio") or config.get("external_audio")):
                    changed.discard("external_audio_enabled")
                if "box_const_files" in changed and not (const_files(previous_config) or const_files(config)):
                    changed.remove("box_const_files")
                if "boxes" in changed:
                    previous_boxes = previous_config.get("boxes")
                    boxes = config.get("boxes")
                    if previous_boxes is not None and boxes is not None and (
                        list(map(tuple, previous_boxes)) == list(map(tuple, boxes))
                    ):
                        changed.remove("boxes")
                if (changed == {"box_count"} and not config.get("box_audio") and not any(config.get("box_bypass", []))
                        and not (const_files(config) or const_files(previous_config))):
                    counts[index] = get_box_layout(config)
                elif changed == {"optimize_resolution"}:
                    resolution_switches[index] = config.get("optimize_resolution", DEFAULT_OPTIMIZE_RESOLUTION)
                elif changed == {"rounded_corners"}:
                    corner_updates[index] = config.get("rounded_corners", False)
                elif changed == {"background_fit"}:
                    background_fit_updates[index] = config.get("background_fit", DEFAULT_BACKGROUND_FIT)
                elif changed:
                    replacements[index] = number
        except (OSError, TypeError, ValueError) as error:
            if sys.stderr is not None:
                print(f"無法重新載入桌布設定：{error}", file=sys.stderr)
            return

        if self.stage_settings_playback(replacements.keys() | resolution_switches.keys()):
            return
        new_windows = {}
        try:
            for index, number in replacements.items():
                new_windows[index] = WallpaperWindow(self.screens[index], configs, number)
        except (OSError, TypeError, ValueError) as error:
            for window in new_windows.values():
                window.dispose()
            if sys.stderr is not None:
                print(f"無法重新建立桌布視窗：{error}", file=sys.stderr)
            return

        for index, window in new_windows.items():
            screen = self.screens[index]
            window.set_fullscreen_audio_muted(index in self.covered_since)
            if not window.has_visual_media():
                continue
            if not self.prepare_window(screen, window) or not self.activate_window(screen, window):
                for unused in new_windows.values():
                    unused.dispose()
                self.last_signature = None
                return

        for index, (rects, use_short_edge) in counts.items():
            self.windows[index].apply_box_count(rects, use_short_edge, *self.playback_start_delays(index))
        for index, enabled in corner_updates.items():
            self.windows[index].set_rounded_corners(enabled)
        for index, mode in background_fit_updates.items():
            self.windows[index].set_background_fit(mode)
        for index, volume in background_volume_updates.items():
            if index not in replacements:
                self.windows[index].set_background_volume(volume)
        for index, volume in box_volume_updates.items():
            if index not in replacements:
                self.windows[index].set_box_volume(volume)
        for index, optimize in resolution_switches.items():
            self.windows[index].apply_resolution_mode(optimize, *self.playback_start_delays(index))
        for index, window in new_windows.items():
            # 先停掉舊播放器，再啟動新版面，避免兩批解碼器同時播放。
            previous = self.windows[index]
            previous.dispose()
            self.windows[index] = window
            delay, step = self.playback_start_delays(index)
            if window.isVisible():
                window.start_playback(delay_ms=delay, step_ms=step)
        for index, config in applied.items():
            self.windows[index].applied_config = config
        self.configs = configs
        self.assignments = assignments
        self.sync_screens()
        self.update_proxy_sources()


def register_taskbar_application():
    if sys.platform == "win32":
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("CitlaliEngine.Desktop")


def register_installer_mutex():
    if sys.platform == "win32" and getattr(sys, "frozen", False):
        create_mutex = ctypes.windll.kernel32.CreateMutexW
        create_mutex.argtypes = [wintypes.LPVOID, wintypes.BOOL, wintypes.LPCWSTR]
        create_mutex.restype = wintypes.HANDLE
        # 讓 Windows 在程序完全結束時釋放，避免解除安裝時仍有檔案被占用。
        create_mutex(None, False, "CitlaliEngine.Running")


if __name__ == "__main__":
    # 保留 PowerShell 管線的編碼，將無法表示的字元寫成 Unicode 跳脫序列。
    for stream in (sys.stdout, sys.stderr):
        if stream is not None:
            stream.reconfigure(errors="backslashreplace")
    # 每個螢幕各有一個視窗，讀取自己的版面與輪播設定。
    register_taskbar_application()
    register_installer_mutex()
    app = QApplication(sys.argv)
    apply_settings_theme(app)
    media_root = Path(get_video_base_dir(get_base_dir()))
    app.setWindowIcon(load_settings_icon(media_root))
    settings_path = media_root / "wallpaper_settings.json"
    # Windows 上的 EXE 預設嵌入桌面。直接執行 .py 時用 --attach 測試嵌入。
    # --windowed 優先，強制以一般視窗顯示。
    should_attach = (
        sys.platform == "win32"
        and (getattr(sys, 'frozen', False) or has_flag("--attach"))
        and not has_flag("--windowed")
    )
    try:
        open_settings = has_flag("--settings")
        first_setup = open_settings and not settings_path.exists()
        configs, assignments, enabled, video_limit = load_settings(settings_path, MONITOR_CONFIGS)
        if open_settings and (not first_setup or not QSystemTrayIcon.isSystemTrayAvailable()):
            if first_setup:
                app.setQuitOnLastWindowClosed(False)
            result = make_settings_dialog(settings_path, configs, assignments, media_root, enabled, video_limit).exec()
            if result == QDialog.Accepted:
                register_startup_task()
            if not first_setup or result != QDialog.Accepted:
                sys.exit(0)
            configs, assignments, enabled, video_limit = load_settings(settings_path, MONITOR_CONFIGS)
            first_setup = False
        if has_flag("--trace-media") and sys.stderr is not None:
            faulthandler.dump_traceback_later(12, repeat=True)
            app.aboutToQuit.connect(faulthandler.cancel_dump_traceback_later)
        session = WallpaperSession(app, configs, assignments, settings_path, should_attach, enabled,
                                   waiting_for_first_save=first_setup, video_limit=video_limit)
        signal.signal(signal.SIGINT, session.request_exit)
        if first_setup:
            QTimer.singleShot(0, session.open_settings)
    except (OSError, TypeError, ValueError) as error:
        QMessageBox.critical(None, "桌布設定錯誤", str(error))
        sys.exit(1)

    # 進入 Qt 事件迴圈，處理畫面更新、影片事件和視窗關閉。
    sys.exit(app.exec())
    # python My_wallpaper.py --all-monitors --attach #Terminal測試code
