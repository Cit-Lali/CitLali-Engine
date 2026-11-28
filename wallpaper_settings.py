import json
import os
from math import atan2, degrees
from pathlib import Path, PureWindowsPath
from tempfile import NamedTemporaryFile

from PySide6.QtCore import QEvent, QRectF, QSignalBlocker, QSize, QSizeF, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QCursor, QIcon, QImageReader, QPainter, QPainterPath, QPalette, QPen, QPixmap, QTransform, QValidator, QWheelEvent
from PySide6.QtWidgets import (
    QAbstractSpinBox, QApplication, QCheckBox, QComboBox, QDialog, QDialogButtonBox, QDoubleSpinBox, QFileDialog,
    QFormLayout, QGroupBox,
    QHBoxLayout, QHeaderView, QLabel, QLineEdit, QMenu, QMessageBox, QPushButton,
    QScrollArea, QSizePolicy, QSlider, QSpinBox, QStackedWidget, QTableWidget, QTabBar, QTabWidget, QTextBrowser, QToolButton,
    QVBoxLayout, QWidget,
)


DEFAULT_FADE_MS = {"fade_out_ms": 180, "image_fade_in_ms": 650, "video_fade_in_ms": 180}
DEFAULT_OPTIMIZE_RESOLUTION = True
DEFAULT_BACKGROUND_FIT = "fit"
DEFAULT_VOLUME = 100
DEFAULT_VIDEO_LIMIT = 3
DEFAULT_CONST_ZOOM = 100
MIN_CONST_ZOOM = 25
MAX_CONST_ZOOM = 400
ACTIVE_BOX_TOOLTIP = "輪播框｜依序播放 active 資料夾裡的圖片和影片。"
CONST_BOX_TOOLTIP = "Const 框｜固定播放單檔，或依序輪播指定的圖片或影片資料夾。"
FULLSCREEN_RELEASE_SECONDS = 10
PLAYBACK_START_STEP_MS = 350
SUPPORTED_EXT = ('.mp4', '.webm', '.mov', '.avi', '.mkv')
IMAGE_EXT = ('.jpg', '.jpeg', '.png', '.webp', '.bmp', '.gif', '.tif', '.tiff')
DEFAULT_CONST_SECONDS = 5
CONST_FOLDER_EXTENSIONS = {"images": IMAGE_EXT, "videos": SUPPORTED_EXT}
AUDIO_EXT = (".mp3", ".wav", ".m4a", ".aac", ".flac", ".ogg", ".opus", ".wma", ".aiff", ".aif")
VIDEO_ACTION_OPTIONS = {
    "short_video_action": (("只播一次", "once"), ("循環播放", "loop")),
    "long_video_action": (("計時一到即切換", "cut"), ("延長播放直到影片結束", "finish")),
}
DEFAULT_VIDEO_ACTIONS = {"short_video_action": "loop", "long_video_action": "cut"}


def background_aspect_mode(mode):
    return Qt.KeepAspectRatioByExpanding if mode == "fill" else Qt.KeepAspectRatio


def forward_wheel(event, viewport):
    wheel = QWheelEvent(
        viewport.mapFromGlobal(event.globalPosition()), event.globalPosition(),
        event.pixelDelta(), event.angleDelta(), event.buttons(), event.modifiers(),
        event.phase(), event.inverted(), event.source(), event.pointingDevice(),
    )
    QApplication.sendEvent(viewport, wheel)


def draw_rotation_arrow(painter, bounds, color, *, clockwise=False, width=2.5):
    painter.save()
    painter.setRenderHint(QPainter.Antialiasing)
    painter.translate(bounds.x(), bounds.y())
    painter.scale(bounds.width() / 24, bounds.height() / 24)
    if clockwise:
        painter.translate(24, 0)
        painter.scale(-1, 1)
    path = QPainterPath()
    path.moveTo(19, 15)
    path.cubicTo(18, 7, 10, 5, 5, 12)
    path.moveTo(4, 7)
    path.lineTo(5, 12)
    path.lineTo(10, 11)
    painter.setBrush(Qt.NoBrush)
    painter.setPen(QPen(color, width, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
    painter.drawPath(path)
    painter.restore()


def media_folder(media_root, main, override, kind):
    if override:
        return Path(media_root) / override
    if main is None:
        return None
    subfolder = Path(main) / kind
    if kind == "active" and not subfolder.is_dir():
        return main
    return subfolder


def scan_media(folder, extensions):
    if folder is None:
        return []
    try:
        with os.scandir(folder) as entries:
            return sorted(
                entry.path for entry in entries
                if entry.name.lower().endswith(extensions) and entry.is_file()
            )
    except (FileNotFoundError, NotADirectoryError, PermissionError):
        return []


def background_files(source):
    if source is not None and Path(source).is_file():
        return [os.fspath(source)] if Path(source).suffix.lower() in IMAGE_EXT + SUPPORTED_EXT else []
    return scan_media(source, IMAGE_EXT + SUPPORTED_EXT)


def bypass_flags(config):
    flags = config.get("box_bypass", [])
    if not isinstance(flags, list) or any(type(flag) is not bool for flag in flags):
        raise ValueError("Invalid box bypass settings.")
    return flags


def enabled_box_indices(config, count):
    flags = bypass_flags(config)
    return [index for index in range(count) if index >= len(flags) or not flags[index]]


def video_capacity_usage(media_root, config, main):
    bg = media_folder(media_root, main, config.get("bg_folder"), "bg")
    background = int(any(path.lower().endswith(SUPPORTED_EXT) for path in background_files(bg)))
    count = config.get("box_count")
    if count is None:
        count = len(config.get("boxes") or ())
    files = const_files(config, allow_empty=True)[:count]
    folder = Path(main) / "const" if main else None
    const = 0
    indices = enabled_box_indices(config, count)
    active = 0
    for index in indices:
        name = files[index] if index < len(files) else None
        active += int(name is None)
        path = const_file_path(folder, name)
        kind, _ = const_folder_settings(config, index)
        if path is not None and (
            (kind == "videos" and scan_media(path, SUPPORTED_EXT))
            or (kind == "file" and path.suffix.lower() in SUPPORTED_EXT and path.is_file())
        ):
            const += 1
    return background, const, active


def const_is_video(filename, mode):
    return bool(filename and (mode == "videos" or (mode == "file" and filename.lower().endswith(SUPPORTED_EXT))))


def const_audio_settings(config, index):
    flags = config.get("box_const_audio", [])
    volumes = config.get("box_const_volumes", [])
    if not isinstance(flags, list) or not isinstance(volumes, list):
        raise ValueError("Const audio settings must be lists.")
    default_enabled = (config.get("box_count") == 1 and config.get("box_audio", False))
    enabled = flags[index] if index < len(flags) else bool(default_enabled)
    legacy_volume = config.get("box_volume", DEFAULT_VOLUME) if default_enabled else DEFAULT_VOLUME
    volume = volumes[index] if index < len(volumes) else legacy_volume
    if type(enabled) is not bool or type(volume) is not int or not 0 <= volume <= 100:
        raise ValueError("Invalid Const audio setting.")
    return enabled, volume


def const_folder_settings(config, index):
    modes = config.get("box_const_modes", [])
    times = config.get("box_const_seconds", [])
    if not isinstance(modes, list) or not isinstance(times, list):
        raise ValueError("Const folder settings must be lists.")
    mode = modes[index] if index < len(modes) else "file"
    seconds = times[index] if index < len(times) else DEFAULT_CONST_SECONDS
    if mode not in ("file", "images", "videos"):
        raise ValueError("Invalid Const source type.")
    minimum = 0 if mode == "videos" else 0.001
    if type(seconds) not in (int, float) or not minimum <= seconds <= 2147483.647:
        raise ValueError("Invalid Const interval.")
    return mode, max(1, seconds) if mode == "images" else seconds


def picker_start(path, fallback, *, directory=False):
    if path.is_file():
        return path.parent if directory else path
    if path.is_dir():
        return path
    return next((parent for parent in path.parents if parent.is_dir()), fallback)


def const_files(config, *, allow_empty=False):
    files = config.get("box_const_files", [])
    bypass = bypass_flags(config)
    if not isinstance(files, list) or any(
        name is not None and not (name == "" and (allow_empty or (index < len(bypass) and bypass[index]))) and (
            not isinstance(name, str)
            or (const_folder_settings(config, index)[0] == "file"
                and not name.lower().endswith(IMAGE_EXT + SUPPORTED_EXT))
            or (not Path(name).is_absolute() and PureWindowsPath(name).name != name)
        )
        for index, name in enumerate(files)
    ):
        raise ValueError("Const 框需要使用支援的素材檔名或完整路徑。")
    return files


def const_file_path(folder, name):
    if not name:
        return None
    path = Path(name)
    if path.is_absolute():
        return path
    return Path(folder) / name if folder is not None else None


def is_const_image(name):
    return bool(name and name.lower().endswith(IMAGE_EXT))


def const_rotations(config):
    angles = config.get("box_const_rotations", [])
    if not isinstance(angles, list) or any(type(angle) is not int or not 0 <= angle < 360 for angle in angles):
        raise ValueError("Const 圖片角度必須在 0 到 359 度之間。")
    return angles


def const_zooms(config):
    zooms = config.get("box_const_zooms", [])
    if not isinstance(zooms, list) or any(
        type(zoom) is not int or not MIN_CONST_ZOOM <= zoom <= MAX_CONST_ZOOM for zoom in zooms
    ):
        raise ValueError(f"Const 圖片縮放必須在 {MIN_CONST_ZOOM}% 到 {MAX_CONST_ZOOM}% 之間。")
    return zooms


def load_settings_icon(media_root):
    return QIcon(str(media_root / "settings-icon.png"))


def apply_settings_theme(app):
    hints = app.styleHints()
    if hasattr(hints, "setColorScheme"):
        hints.setColorScheme(Qt.ColorScheme.Dark)
    if app.palette().color(QPalette.Window).lightness() < 128:
        return

    # 平台無法切換到深色時，以 Qt 樣式和明確色盤維持對比。
    app.setStyle("Fusion")
    palette = app.palette()
    colors = {
        QPalette.Window: "#25232a",
        QPalette.Base: "#1e1c23",
        QPalette.AlternateBase: "#2d2933",
        QPalette.Button: "#35313c",
        QPalette.WindowText: "#f4eef8",
        QPalette.Text: "#f4eef8",
        QPalette.ButtonText: "#f4eef8",
        QPalette.ToolTipBase: "#35313c",
        QPalette.ToolTipText: "#f4eef8",
        QPalette.PlaceholderText: "#b4acbd",
        QPalette.Highlight: "#d7b7f1",
        QPalette.HighlightedText: "#2e173e",
    }
    for role, color in colors.items():
        palette.setColor(role, QColor(color))
    for role in (QPalette.WindowText, QPalette.Text, QPalette.ButtonText):
        palette.setColor(QPalette.Disabled, role, QColor("#a6a0ae"))
    app.setPalette(palette)


def load_settings(path, defaults):
    try:
        with path.open(encoding="utf-8") as stream:
            saved = json.load(stream)
    except FileNotFoundError:
        return defaults.copy(), {}, True, None
    if not isinstance(saved, dict) or not isinstance(saved.get("monitors"), dict):
        raise ValueError("設定檔需要包含 monitors 物件。")
    configs = {}
    for key, config in saved["monitors"].items():
        if not key.isdecimal() or int(key) < 1 or not isinstance(config, dict):
            raise ValueError(f"螢幕設定格式錯誤：{key}")
        number = int(key)
        configs[number] = {**defaults.get(number, {}), **config}
    assignments = saved.get("display_profiles", {})
    if not isinstance(assignments, dict) or any(
        type(profile) is not int or profile < 0 for profile in assignments.values()
    ):
        raise ValueError("螢幕桌布配對格式錯誤。")
    enabled = saved.get("wallpaper_enabled", True)
    if type(enabled) is not bool:
        raise ValueError("桌布開關格式錯誤。")
    video_limit = saved.get("video_limit")
    if video_limit is not None and (type(video_limit) is not int or not 1 <= video_limit <= 999):
        raise ValueError("同時播放的影片上限須介於 1 到 999。")
    return configs or defaults.copy(), assignments, enabled, video_limit


def save_settings(path, configs, assignments, enabled=None, video_limit=None):
    if configs is None:
        try:
            with path.open(encoding="utf-8") as stream:
                document = json.load(stream)
        except FileNotFoundError:
            document = {"monitors": {}}
    else:
        document = {"monitors": configs}
    document["display_profiles"] = assignments
    if enabled is not None:
        document["wallpaper_enabled"] = enabled
        document["video_limit"] = video_limit
    # 寫完暫存檔才替換原設定，避免中途寫入失敗而留下半份 JSON。
    temporary = None
    try:
        with NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent,
                                prefix=".wallpaper-", delete=False) as stream:
            temporary = Path(stream.name)
            json.dump(document, stream, ensure_ascii=False, indent=2)
            stream.write("\n")
        os.replace(temporary, path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


class LayerHeader(QHeaderView):
    bypass_requested = Signal(int)

    def __init__(self, parent):
        super().__init__(Qt.Vertical, parent)
        self.drag_section = -1
        self.drag_y = None
        self.hover_y = None
        self.scroll_bar = parent.verticalScrollBar()
        self.scroll_timer = QTimer(self)
        self.scroll_timer.setInterval(120)
        self.scroll_timer.timeout.connect(self.scroll_drag)
        self.viewport().setMouseTracking(True)

    def mousePressEvent(self, event):
        y = event.position().y()
        section = self.logicalIndexAt(int(y))
        if event.button() == Qt.LeftButton and section >= 0:
            self.drag_section = section
            self.moved_since_press = False
            self.press_y = y
            self.grab_offset = y - self.sectionViewportPosition(section)
            self.drag_number = self.visualIndex(section) + 1
            self.sectionClicked.emit(section)
            self.viewport().setCursor(Qt.ClosedHandCursor)
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        y = event.position().y()
        if self.drag_section < 0 or not event.buttons() & Qt.LeftButton:
            self.hover_y = int(y)
            self.viewport().update()
            section = self.logicalIndexAt(int(y))
            if section >= 0:
                self.viewport().setCursor(Qt.ClosedHandCursor)
            else:
                self.viewport().unsetCursor()
            super().mouseMoveEvent(event)
            return
        if self.drag_y is None and abs(y - self.press_y) < QApplication.startDragDistance():
            return

        self.moved_since_press = True
        self.drag_y = y
        self.move_dragged_section()
        if self.drag_scroll_direction():
            if not self.scroll_timer.isActive():
                self.scroll_timer.start()
        else:
            self.scroll_timer.stop()
        event.accept()

    def drag_scroll_direction(self):
        edge = 12
        if self.drag_y < edge and self.scroll_bar.value() > self.scroll_bar.minimum():
            return -1
        if (self.drag_y >= self.viewport().height() - edge
                and self.scroll_bar.value() < self.scroll_bar.maximum()):
            return 1
        return 0

    def scroll_drag(self):
        direction = self.drag_scroll_direction()
        if direction:
            self.scroll_bar.setValue(self.scroll_bar.value() + direction * self.scroll_bar.singleStep())
            self.move_dragged_section()
        else:
            self.scroll_timer.stop()

    def move_dragged_section(self):
        height = self.viewport().height()
        center = self.drag_y - self.grab_offset + self.sectionSize(self.drag_section) / 2
        center = max(0, min(center, height - 1))
        visual = self.visualIndex(self.drag_section)
        destination = visual
        other = self.logicalIndexAt(int(center))
        if other >= 0:
            index = self.visualIndex(other)
            midpoint = self.sectionViewportPosition(other) + self.sectionSize(other) / 2
            if (index < visual and center < midpoint) or (index > visual and center >= midpoint):
                destination = index
            elif index != visual:
                destination = index + (1 if index < visual else -1)
        else:
            last = self.logicalIndex(self.count() - 1)
            if center >= self.sectionViewportPosition(last) + self.sectionSize(last):
                destination = self.count() - 1
        if destination != visual:
            self.moveSection(visual, destination)
        self.viewport().update()

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.LeftButton and self.drag_section >= 0:
            section = self.drag_section
            clicked = not self.moved_since_press and self.logicalIndexAt(int(event.position().y())) == section
            self.scroll_timer.stop()
            self.drag_section = -1
            self.drag_y = None
            if clicked:
                self.bypass_requested.emit(section)
            self.viewport().update()
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def viewportEvent(self, event):
        if event.type() == QEvent.Leave:
            self.hover_y = None
            self.viewport().unsetCursor()
            self.viewport().update()
        return super().viewportEvent(event)

    def paintSection(self, painter, rect, logical_index):
        if (self.drag_y is not None or self.hover_y is None
                or self.logicalIndexAt(self.hover_y) != logical_index):
            super().paintSection(painter, rect, logical_index)
            return
        painter.save()
        painter.setRenderHint(QPainter.Antialiasing)
        painter.setPen(Qt.NoPen)
        painter.setBrush(QColor("#e8ddfa"))
        painter.drawRoundedRect(rect.adjusted(2, 2, -2, -2), 4, 4)
        painter.setPen(QColor("#382251"))
        painter.drawText(rect, Qt.AlignCenter, str(self.visualIndex(logical_index) + 1))
        painter.restore()

    def paintEvent(self, event):
        super().paintEvent(event)
        if self.drag_y is None:
            return
        painter = QPainter(self.viewport())
        painter.setRenderHint(QPainter.Antialiasing)
        height = self.sectionSize(self.drag_section)
        width = self.viewport().width()
        top = self.sectionViewportPosition(self.drag_section)
        pink = QColor("#f472b6")
        painter.setPen(QPen(pink, 2))
        painter.drawLine(0, top + height - 1, width, top + height - 1)
        y = max(0, min(self.drag_y - self.grab_offset, self.viewport().height() - height))
        badge = QRectF(2, y + 1, width - 4, height - 2)
        painter.setPen(Qt.NoPen)
        painter.setBrush(pink)
        painter.drawRoundedRect(badge, 4, 4)
        painter.setPen(QColor("#500724"))
        painter.drawText(badge, Qt.AlignCenter, str(self.drag_number))
        painter.end()


class LayoutPreview(QWidget):
    box_clicked = Signal(int)
    box_dragged = Signal(int, float, float)
    box_nudged = Signal(int, int, int)
    box_resized = Signal(int, float, float, float)
    box_rotated = Signal(int, int)
    box_zoomed = Signal(int, int)

    def __init__(self, screen_size):
        super().__init__()
        self.background_pixmap = QPixmap()
        self.const_images = {}
        self.const_angles = {}
        self.const_zooms = {}
        self.background_fit = DEFAULT_BACKGROUND_FIT
        self.background_video = False
        self.screen_size = screen_size
        self.rects = []
        self.bypassed = set()
        self.selected = -1
        self.drag = None
        self.wheel_box = None
        self.rotation_cursor = None
        self.setMinimumWidth(320)
        self.setFixedHeight(240)
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.ClickFocus)

    def screen_area(self):
        available = self.rect().adjusted(4, 4, -4, -4)
        scale = min(available.width() / self.screen_size.width(),
                    available.height() / self.screen_size.height())
        display = QRectF(available.x(), available.y(), self.screen_size.width() * scale,
                         self.screen_size.height() * scale)
        display.moveCenter(QRectF(available).center())
        return display, scale

    def visible_boxes(self, display, scale):
        # 後面的列疊在前面，與實際桌布的顯示順序相同。
        for index, rect in enumerate(self.rects):
            if index in self.bypassed:
                continue
            box = QRectF(display.x() + rect.x() * scale, display.y() + rect.y() * scale,
                         rect.width() * scale, rect.height() * scale)
            badge = QRectF(box.left() + 2, max(box.top() + 2, box.bottom() - 19), 18, 17)
            yield index, box, badge

    def box_at(self, position):
        display, scale = self.screen_area()
        if display.contains(position):
            for index, box, _ in reversed(list(self.visible_boxes(display, scale))):
                if box.contains(position):
                    if index in self.const_angles and self.rotation_handle(box).contains(position):
                        return index, "rotate", box
                    mode = "resize" if self.resize_handle(box).contains(position) else "move"
                    return index, mode, box
        return None

    def update_hover_cursor(self, position):
        hit = self.box_at(position)
        if hit is None:
            self.unsetCursor()
        else:
            self.setCursor(self.drag_cursor(hit[1]))

    def drag_cursor(self, mode):
        if mode != "rotate":
            return Qt.SizeFDiagCursor if mode == "resize" else Qt.ClosedHandCursor
        if self.rotation_cursor is None:
            pixmap = QPixmap(28, 28)
            pixmap.fill(Qt.transparent)
            painter = QPainter(pixmap)
            painter.setRenderHint(QPainter.Antialiasing)
            font = self.font()
            font.setPixelSize(23)
            glyph = QPainterPath()
            glyph.addText(0, 0, font, "↻")
            glyph.translate(QRectF(pixmap.rect()).center() - glyph.boundingRect().center())
            painter.setPen(QPen(QColor("#ffffff"), 0.8, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
            painter.setBrush(QColor("#ffffff"))
            painter.drawPath(glyph)
            painter.end()
            self.rotation_cursor = QCursor(pixmap, 14, 14)
        return self.rotation_cursor

    def mousePressEvent(self, event):
        hit = self.box_at(event.position()) if event.button() == Qt.LeftButton else None
        if event.button() == Qt.LeftButton:
            self.wheel_box = hit[0] if hit is not None else None
        if hit is not None:
            index, mode, box = hit
            self.setFocus(Qt.MouseFocusReason)
            self.drag = (index, event.position(), self.rects[index], mode, box.center(),
                         self.const_angles.get(index, 0))
            self.setCursor(self.drag_cursor(mode))
            self.box_clicked.emit(index)
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        if self.drag is None or not event.buttons() & Qt.LeftButton:
            self.update_hover_cursor(event.position())
            super().mouseMoveEvent(event)
            return

        index, start, rect, mode, center, initial_angle = self.drag
        if index >= len(self.rects):
            return
        if mode == "rotate":
            start_vector = start - center
            current_vector = event.position() - center
            if current_vector.manhattanLength() > 2:
                turn = degrees(atan2(current_vector.y(), current_vector.x())
                               - atan2(start_vector.y(), start_vector.x()))
                self.box_rotated.emit(index, round(initial_angle + turn) % 360)
            event.accept()
            return
        _, scale = self.screen_area()
        delta = (event.position() - start) / scale
        width, height = self.screen_size.width(), self.screen_size.height()
        if mode == "resize":
            short_edge = min(width, height)
            max_side = min(short_edge, width - rect.x(), height - rect.y())
            side = min(max_side, max(min(0.01 * short_edge, max_side),
                                     rect.width() + (delta.x() + delta.y()) / 2))
            self.setCursor(Qt.SizeFDiagCursor)
            self.box_resized.emit(index, rect.x() * 100 / width, rect.y() * 100 / height,
                                  side / short_edge)
        else:
            x = min(max(0, rect.x() + delta.x()), max(0, width - rect.width()))
            y = min(max(0, rect.y() + delta.y()), max(0, height - rect.height()))
            self.setCursor(Qt.ClosedHandCursor)
            self.box_dragged.emit(index, x * 100 / width, y * 100 / height)
        event.accept()

    def keyPressEvent(self, event):
        directions = {Qt.Key_Left: (-1, 0), Qt.Key_Right: (1, 0),
                      Qt.Key_Up: (0, -1), Qt.Key_Down: (0, 1)}
        direction = directions.get(event.key())
        if (direction is None or event.modifiers() != Qt.NoModifier
                or self.drag is not None or self.selected in self.bypassed
                or not 0 <= self.selected < len(self.rects)):
            super().keyPressEvent(event)
            return
        step = max(1, round(min(self.screen_size.width(), self.screen_size.height()) / 200))
        dx, dy = direction
        self.box_nudged.emit(self.selected, dx * step, dy * step)
        event.accept()

    def wheelEvent(self, event):
        hit = self.box_at(event.position())
        delta = event.angleDelta().y() or event.pixelDelta().y()
        if (hit is not None and hit[0] == self.wheel_box
                and hit[0] in self.const_zooms and delta):
            index = hit[0]
            step = max(1, round(abs(delta) / 120)) * (10 if delta > 0 else -10)
            zoom = min(MAX_CONST_ZOOM, max(MIN_CONST_ZOOM, self.const_zooms[index] + step))
            self.box_zoomed.emit(index, zoom)
            event.accept()
            return
        super().wheelEvent(event)

    def focusOutEvent(self, event):
        self.wheel_box = None
        super().focusOutEvent(event)

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.LeftButton and self.drag is not None:
            self.drag = None
            self.update_hover_cursor(event.position())
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def leaveEvent(self, event):
        if self.drag is None:
            self.wheel_box = None
            self.unsetCursor()
        super().leaveEvent(event)

    @staticmethod
    def resize_handle(box):
        side = min(9.0, box.width() * 0.35)
        return QRectF(box.right() - side, box.bottom() - side, side, side)

    @staticmethod
    def rotation_handle(box):
        side = min(18.0, box.width() * 0.4)
        return QRectF(box.right() - side, box.top(), side, side)

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        display, scale = self.screen_area()
        painter.setPen(QColor("#79639c"))
        painter.setBrush(QColor("#251b39"))
        painter.drawRoundedRect(display, 3, 3)
        painter.setClipRect(display)
        if not self.background_pixmap.isNull():
            pixmap = self.background_pixmap
            size = pixmap.size().scaled(display.size().toSize(), background_aspect_mode(self.background_fit))
            target = QRectF(0, 0, size.width(), size.height())
            target.moveCenter(display.center())
            painter.setRenderHint(QPainter.SmoothPixmapTransform)
            painter.drawPixmap(target, pixmap, QRectF(pixmap.rect()))
        elif self.background_video:
            painter.setPen(QColor("#e8ddfa"))
            painter.drawText(display, Qt.AlignCenter, "影片背景")

        for index, box, badge in self.visible_boxes(display, scale):
            selected = index == self.selected
            color = QColor("#f472b6" if selected else "#b89cf4")
            painter.setPen(QPen(color, 2 if selected else 1))
            # 不透明底色把後方方框的邊線與控制點一併蓋住。
            painter.setBrush(QColor("#60324e" if selected else "#45336a"))
            painter.drawRect(box)

            # 編號放在每個框的左下角。
            painter.save()
            painter.setClipRect(box, Qt.IntersectClip)
            image = self.const_images.get(index)
            if image is not None and not image.isNull():
                size = QSizeF(image.size()).scaled(box.size(), Qt.KeepAspectRatio) * (
                    self.const_zooms[index] / DEFAULT_CONST_ZOOM
                )
                target = QRectF(0, 0, size.width(), size.height())
                target.moveCenter(box.center())
                painter.drawPixmap(target, image, QRectF(image.rect()))
            painter.setPen(Qt.NoPen)
            painter.setBrush(color)
            painter.drawRoundedRect(badge, 3, 3)
            painter.setPen(QColor("#251b39"))
            painter.drawText(badge, Qt.AlignCenter, str(index + 1))
            painter.setPen(Qt.NoPen)
            painter.setBrush(color)
            painter.drawRect(self.resize_handle(box))
            if index in self.const_angles:
                handle = self.rotation_handle(box)
                painter.drawRoundedRect(handle, 3, 3)
                painter.setPen(QColor("#251b39"))
                painter.drawText(handle, Qt.AlignCenter, "↻")
            painter.restore()
        painter.end()


class RotationButton(QToolButton):
    def __init__(self, clockwise):
        super().__init__()
        self.setIconSize(QSize(16, 16))
        self.clockwise = clockwise
        self.selected = None
        self.set_selected(False)

    def set_selected(self, selected):
        if selected == self.selected:
            return
        self.selected = selected
        color = QColor("#500724") if selected else self.palette().color(QPalette.ButtonText)
        pixmap = QPixmap(self.iconSize())
        pixmap.fill(Qt.transparent)
        painter = QPainter(pixmap)
        draw_rotation_arrow(painter, QRectF(pixmap.rect()), color, clockwise=self.clockwise)
        painter.end()
        self.setIcon(QIcon(pixmap))


POSITION_BUTTON_STYLE = (
    "QToolButton { border: none; background: transparent; color: #c4a7f5; font-weight: bold; }"
    "QToolButton:hover { color: #e8ddfa; }"
)


class ConstPathButton(QToolButton):
    def __init__(self, path, parent):
        super().__init__(parent)
        self.path = path
        self.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
        self.setToolTip(path or "File")
        self.setAccessibleName(path or "File")
        self.update_label()

    def update_label(self):
        if self.path:
            width = max(0, self.width() - 24)
            text = self.fontMetrics().elidedText(self.path, Qt.ElideMiddle, width)
        else:
            text = "File"
        self.setText(text.replace("&", "&&"))

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.update_label()


class CoordinateField(QDoubleSpinBox):
    def textFromValue(self, value):
        # Keep the stored precision when displaying older coordinates.
        return self.locale().toString(value, "f", 1)


class FullPlayHint(QLabel):
    def __init__(self, parent):
        super().__init__(parent)
        self.setAttribute(Qt.WA_TransparentForMouseEvents)
        self.setStyleSheet("QLabel { color: #f5efff; background: #392c4d; padding: 5px 8px; border-radius: 4px; }")
        self.timer = QTimer(self)
        self.timer.setSingleShot(True)
        self.timer.timeout.connect(self.hide)

    def display_at(self, position, message):
        self.setText(message)
        area = self.parentWidget().rect()
        point = self.parentWidget().mapFromGlobal(position)
        self.adjustSize()
        x = max(0, min(point.x(), area.width() - self.width()))
        y = max(0, point.y() - self.height() - 8)
        self.move(x, y)
        self.show()
        self.raise_()
        self.timer.start(3000)


class SecondsField(QDoubleSpinBox):
    def __init__(self, *, click_hint=""):
        super().__init__()
        self.click_hint = click_hint
        if click_hint:
            self.lineEdit().installEventFilter(self)

    def below_minimum(self, text):
        number = text.removeprefix(self.prefix()).removesuffix(self.suffix()).strip()
        value, valid = self.locale().toDouble(number)
        return valid and value < self.minimum()

    def validate(self, text, position):
        state, text, position = super().validate(text, position)
        if self.minimum() == 1 and state != QValidator.Acceptable and self.below_minimum(text):
            state = QValidator.Intermediate
        return state, text, position

    def fixup(self, text):
        if self.minimum() == 1 and self.below_minimum(text):
            return self.prefix() + self.textFromValue(self.minimum()) + self.suffix()
        return super().fixup(text)

    def show_click_hint(self, event):
        if self.click_hint and event.button() == Qt.LeftButton:
            window = self.window()
            hint = window.findChild(FullPlayHint)
            if hint is None:
                hint = FullPlayHint(window)
            hint.display_at(event.globalPosition().toPoint(), self.click_hint)

    def eventFilter(self, watched, event):
        if watched is self.lineEdit() and event.type() == QEvent.MouseButtonPress:
            self.show_click_hint(event)
        return super().eventFilter(watched, event)

    def mousePressEvent(self, event):
        super().mousePressEvent(event)
        self.show_click_hint(event)

    def textFromValue(self, value):
        text = super().textFromValue(value)
        decimal = self.locale().decimalPoint()
        if decimal in text:
            text = text.rstrip(self.locale().zeroDigit()).removesuffix(decimal)
        return text


class MonitorSettings(QWidget):
    values_changed = Signal()
    display_toggled = Signal(str, bool)
    display_preview_requested = Signal(str)

    def __init__(self, config, media_root, screen_size, preview_geometry, *, displays=()):
        super().__init__()
        self.config = config
        self.media_root = media_root
        self.preview_geometry = preview_geometry
        layout = QHBoxLayout(self)
        layout.setSpacing(18)
        settings_column = QVBoxLayout()
        settings_column.setSpacing(8)
        layout.addLayout(settings_column, 8)

        def settings_form(title=None):
            form = QFormLayout()
            form.setHorizontalSpacing(10)
            form.setVerticalSpacing(7)
            if title is None:
                settings_column.addLayout(form)
            else:
                group = QGroupBox(title)
                group.setStyleSheet("""
                    QGroupBox { border: 1px solid #e8ddfa; border-radius: 5px; margin-top: 0.75em; }
                    QGroupBox::title { color: #e8ddfa; subcontrol-origin: margin; left: 8px; padding: 0 4px; }
                """)
                form.setVerticalSpacing(5)
                form.setContentsMargins(8, 4, 8, 4)
                group.setLayout(form)
                settings_column.addWidget(group)
            return form

        form = settings_form()
        self.custom_set_name = QCheckBox("自訂 Set 名稱")
        self.custom_set_name.setChecked(config.get("custom_set_name", False))
        self.set_name = QLineEdit(config.get("set_name", ""))
        self.set_name.setPlaceholderText("輸入 Set 名稱")
        self.set_name.setEnabled(self.custom_set_name.isChecked())
        self.custom_set_name.toggled.connect(self.set_name.setEnabled)
        form.addRow(self.custom_set_name, self.set_name)
        self.folder = self.folder_field(form, "素材資料夾", config.get("folder", ""), "選擇素材資料夾")

        background_form = settings_form("背景")
        self.bg_folder = self.folder_field(background_form, "指定 Background", config.get("bg_folder", ""),
                                           "取代素材資料夾內的 bg 資料夾", allow_file=True)
        self.background_fit = QComboBox()
        self.background_fit.addItem("完整顯示", "fit")
        self.background_fit.addItem("填滿螢幕", "fill")
        self.background_fit.setToolTip("完整顯示可能留邊，填滿螢幕可能裁切。")
        self.background_fit.setCurrentIndex(max(0, self.background_fit.findData(
            config.get("background_fit", DEFAULT_BACKGROUND_FIT)
        )))
        background_form.addRow("顯示方式", self.background_fit)
        self.background = self.number(config.get("bg_seconds", 30), minimum=0.001)
        background_form.addRow("停留秒數", self.background)
        self.external_audio = QLineEdit(config.get("external_audio", ""))
        self.external_audio.setReadOnly(True)
        self.external_audio.setPlaceholderText("可選擇音訊檔循環播放")
        self.external_audio_enabled = QCheckBox("播放")
        self.external_audio_enabled.setChecked(bool(self.external_audio.text()) and config.get("external_audio_enabled", True))
        audio_browse = QPushButton("瀏覽…")
        audio_browse.clicked.connect(self.choose_external_audio)
        self.clear_external_audio = QToolButton()
        self.clear_external_audio.setText("×")
        self.clear_external_audio.setToolTip("移除外部音效")
        self.clear_external_audio.setAccessibleName("移除外部音效")
        self.clear_external_audio.clicked.connect(self.external_audio.clear)
        audio_row = QHBoxLayout()
        audio_row.addWidget(self.external_audio_enabled)
        audio_row.addWidget(self.external_audio)
        audio_row.addWidget(audio_browse)
        audio_row.addWidget(self.clear_external_audio)
        background_form.addRow("外部音效", audio_row)
        self.background_audio = QCheckBox("播放背景影片聲音")
        self.background_audio.setChecked(config.get("background_audio", False) and not self.external_audio_enabled.isChecked())
        background_form.addRow("聲音", self.background_audio)
        self.background_volume = self.add_volume_control(
            background_form, "背景音量", config.get("background_volume", DEFAULT_VOLUME)
        )
        self.update_background_audio_controls()

        form = settings_form("小視窗")
        self.active_folder = self.folder_field(form, "指定 Active", config.get("active_folder", ""),
                                               "取代素材資料夾內的 active 資料夾")
        self.image = self.number(config.get("box_image_seconds", 5), minimum=1, click_hint="最少 1 秒")
        self.video = self.number(config.get("box_video_seconds") or 0, click_hint="設 0 為完整播放")
        self.video.setToolTip("影片秒數加上淡出時間是長短片分界。填 0 時，所有影片都只播一次。")

        self.resolution = QComboBox()
        self.resolution.addItem("依播放框大小最佳化（建議）", True)
        self.resolution.addItem("使用原始解析度", False)
        self.resolution.setCurrentIndex(
            self.resolution.findData(config.get("optimize_resolution", DEFAULT_OPTIMIZE_RESOLUTION))
        )
        self.resolution.setToolTip(
            "適用於小視窗的圖片與影片。首次播放影片時會建立低解析度副本，以減輕記憶體、GPU 負擔。"
        )
        form.addRow("解析度", self.resolution)
        self.rounded_corners = QCheckBox("圖片與影片使用圓角")
        self.rounded_corners.setChecked(config.get("rounded_corners", False))
        form.addRow("外觀", self.rounded_corners)
        self.box_audio = QCheckBox("播放 Active 影片聲音")
        self.box_audio.setToolTip("只有一個 Active 框時可開啟。")
        self.box_audio.setChecked(config.get("box_audio", False) and not (
            self.background_audio.isChecked() or self.external_audio_enabled.isChecked()
        ))
        form.addRow("聲音", self.box_audio)
        self.box_volume = self.add_volume_control(form, "小視窗音量", config.get("box_volume", DEFAULT_VOLUME))

        form.addRow("圖片秒數", self.image)
        form.addRow("影片秒數", self.video)
        self.video_actions = {}
        self.video_labels = {}
        for key, options in VIDEO_ACTION_OPTIONS.items():
            choice = QComboBox()
            for label, value in options:
                choice.addItem(label, value)
            choice.setCurrentIndex(choice.findData(config.get(key, DEFAULT_VIDEO_ACTIONS[key])))
            self.video_actions[key] = choice
            label = QLabel()
            self.video_labels[key] = label
            form.addRow(label, choice)
        self.video.valueChanged.connect(self.update_video_labels)

        fade_row = QHBoxLayout()
        fade_row.setSpacing(6)
        self.fade_fields = {}
        for key, label in (("fade_out_ms", "淡出"), ("image_fade_in_ms", "圖片淡入"),
                           ("video_fade_in_ms", "影片淡入")):
            column = QVBoxLayout()
            column.setSpacing(4)
            field = QSpinBox()
            field.setMinimumWidth(72)
            field.setRange(0, 2147483647)
            field.setSpecialValueText("關閉")
            field.setValue(config.get(key, DEFAULT_FADE_MS[key]))
            column.addWidget(QLabel(label))
            column.addWidget(field)
            fade_row.addLayout(column)
            self.fade_fields[key] = field
        form.addRow("轉場（毫秒）", fade_row)
        self.fade_fields["fade_out_ms"].valueChanged.connect(self.update_video_labels)
        self.update_video_labels()
        settings_column.addStretch()

        rects = config.get("boxes", [])
        rects = rects[:config.get("box_count", len(rects))]
        # 舊設定使用共用邊長或原版面，開啟時換算成各框自己的邊長。
        legacy_bounds = preview_geometry({"boxes": [(0, 0)]}, screen_size)[0]
        legacy_size = min(1, legacy_bounds.width() / min(screen_size.width(), screen_size.height()))
        self.box_sizes = []
        self.box_bypass = []
        self.box_files = []
        self.box_modes = []
        self.box_const_audio = []
        self.box_const_volumes = []
        self.const_audio_controls = {}
        self.request_audio_switch = self.switch_local_audio
        self.box_seconds = []
        self.box_rotations = []
        self.box_zooms = []
        self.const_thumbnails = {}
        self.rotated_thumbnails = {}

        self.positions = QTableWidget(0, 4)
        self.positions.setHorizontalHeaderLabels(["距左（%）", "距上（%）", "類型", ""])
        header = self.positions.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.Stretch)
        header.setSectionResizeMode(1, QHeaderView.Stretch)
        header.setSectionResizeMode(2, QHeaderView.Fixed)
        header.resizeSection(2, 224)
        header.setSectionResizeMode(3, QHeaderView.ResizeToContents)
        row_header = LayerHeader(self.positions)
        self.positions.setVerticalHeader(row_header)
        row_header.setMinimumWidth(26)
        row_header.setDefaultAlignment(Qt.AlignCenter)
        row_header.setSectionResizeMode(QHeaderView.Fixed)
        row_header.setSectionsMovable(True)
        row_header.setFirstSectionMovable(True)
        row_header.setToolTip("點一下框號切換略過，上下拖曳調整重疊順序。")
        self.positions.setCornerButtonEnabled(False)
        self.position_fields = {}
        self.selected_row = -1
        files = const_files(config, allow_empty=True)
        rotations = const_rotations(config)
        zooms = const_zooms(config)
        bypass = bypass_flags(config)
        for row, (left, top, *size) in enumerate(rects):
            self.add_position(left, top, config.get("box_size") or (size[0] if size else legacy_size),
                              files[row] if row < len(files) else None,
                              rotations[row] if row < len(rotations) else 0,
                              zooms[row] if row < len(zooms) else DEFAULT_CONST_ZOOM,
                              *const_folder_settings(config, row), *const_audio_settings(config, row),
                              bypassed=row < len(bypass) and bypass[row])
        self.preview = LayoutPreview(screen_size)
        preview_column = QVBoxLayout()
        preview_column.setSpacing(6)
        self.preview.background_fit = self.background_fit.currentData()
        self.background_fit.currentIndexChanged.connect(self.update_background_fit)
        self.display_checks = {}
        self.display_labels = {}
        self.display_preview_buttons = {}
        if displays:
            screen_list = QWidget()
            screen_layout = QVBoxLayout(screen_list)
            screen_layout.setContentsMargins(0, 0, 0, 0)
            screen_layout.setSpacing(4)
            visible_height = 0
            for index, (name, _, key, resolution) in enumerate(displays):
                label = f"{name}（{resolution.width()} × {resolution.height()}）"
                choice = QCheckBox()
                choice.setAccessibleName(label)
                choice.setToolTip(label)
                choice.toggled.connect(lambda checked, key=key: self.display_toggled.emit(key, checked))
                self.display_checks[key] = choice
                name_button = QPushButton(label.replace("&", "&&"))
                name_button.setFlat(True)
                name_button.setFocusPolicy(Qt.NoFocus)
                name_button.setToolTip(label)
                name_button.setMaximumWidth(name_button.sizeHint().width())
                name_button.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
                name_button.clicked.connect(choice.click)
                self.display_labels[key] = name_button
                preview_button = QToolButton()
                preview_button.setStyleSheet("QToolButton:disabled { color: #e8ddfa; }")
                preview_button.setText("當前預覽")
                preview_button.setFixedWidth(preview_button.sizeHint().width())
                preview_button.clicked.connect(lambda _checked=False, key=key: self.display_preview_requested.emit(key))
                self.display_preview_buttons[key] = preview_button
                row = QWidget()
                row_layout = QHBoxLayout(row)
                row_layout.setContentsMargins(0, 0, 0, 0)
                row_layout.setSpacing(4)
                row_layout.addWidget(choice)
                row_layout.addWidget(name_button, 1)
                row_layout.addWidget(preview_button)
                row_layout.addStretch()
                row.setFixedHeight(row.sizeHint().height())
                screen_layout.addWidget(row)
                if index < 2:
                    visible_height += row.height() + (screen_layout.spacing() if index else 0)
            scroll = QScrollArea()
            scroll.setAccessibleName("螢幕配對")
            scroll.setFrameShape(QScrollArea.NoFrame)
            scroll.setWidgetResizable(True)
            scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
            scroll.setFixedHeight(visible_height)
            scroll.setWidget(screen_list)
            preview_column.addWidget(scroll)
        preview_column.addWidget(self.preview)
        self.add_button = QToolButton(self.positions)
        self.add_button.setText("+")
        self.add_button.setStyleSheet(POSITION_BUTTON_STYLE)
        self.add_button.setToolTip("新增 Active 框")
        self.add_button.setAccessibleName("新增 Active 框")
        self.add_button.clicked.connect(self.add_box)
        header.geometriesChanged.connect(self.position_add_button)
        self.positions.verticalHeader().geometriesChanged.connect(self.position_add_button)
        self.positions.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Ignored)
        preview_column.addWidget(self.positions, 1)
        preview_column.addStretch()
        layout.addLayout(preview_column, 9)

        self.preview.box_clicked.connect(lambda index: self.select_position(row_header.logicalIndex(index)))
        self.preview.box_dragged.connect(self.move_position)
        self.preview.box_nudged.connect(self.nudge_position)
        self.preview.box_resized.connect(self.resize_position)
        self.preview.box_rotated.connect(self.rotate_preview_box)
        self.preview.box_zoomed.connect(self.zoom_preview_box)
        self.positions.currentCellChanged.connect(self.select_position)
        row_header.sectionClicked.connect(self.select_position)
        row_header.bypass_requested.connect(self.toggle_bypass)
        row_header.sectionMoved.connect(self.update_layer_order)
        self.update_position_table()
        self.position_add_button()
        self.select_position(0 if self.box_sizes else -1)
        self.preview_bg_timer = QTimer(self)
        self.preview_bg_timer.setSingleShot(True)
        self.preview_bg_timer.setInterval(200)
        self.preview_bg_timer.timeout.connect(self.refresh_preview_background)
        self.preview_bg_timer.timeout.connect(self.refresh_preview)
        for field in (self.set_name, self.folder, self.bg_folder, self.active_folder):
            field.textChanged.connect(self.values_changed)
        self.custom_set_name.toggled.connect(self.values_changed)
        for choice in (self.background_audio, self.box_audio, self.external_audio_enabled):
            choice.toggled.connect(lambda checked, choice=choice: self.update_audio_choice(choice, checked))
        self.external_audio.textChanged.connect(self.external_audio_changed)
        self.background_volume.valueChanged.connect(self.values_changed)
        self.box_volume.valueChanged.connect(self.values_changed)
        self.folder.textChanged.connect(lambda: self.preview_bg_timer.start())
        self.bg_folder.textChanged.connect(lambda: self.preview_bg_timer.start())
        self.refresh_preview_background()
        self.resolution.currentIndexChanged.connect(self.values_changed)
        self.rounded_corners.toggled.connect(self.values_changed)
        for field in (self.background, self.image, self.video, *self.fade_fields.values()):
            field.valueChanged.connect(self.values_changed)
        for choice in self.video_actions.values():
            choice.currentIndexChanged.connect(self.values_changed)

    def position_add_button(self):
        horizontal = self.positions.horizontalHeader().geometry()
        vertical = self.positions.verticalHeader().geometry()
        self.add_button.setGeometry(vertical.x(), horizontal.y(), vertical.width(), horizontal.height())
        self.add_button.raise_()

    def eventFilter(self, watched, event):
        if event.type() == QEvent.Wheel and watched in self.position_fields:
            forward_wheel(event, self.positions.viewport())
            return True
        if event.type() in (QEvent.FocusIn, QEvent.MouseButtonPress) and watched in self.position_fields:
            self.select_position(self.position_fields[watched])
        return super().eventFilter(watched, event)

    def select_position(self, row, *_):
        count = len(self.box_sizes)
        if not (0 <= row < count or (row == -1 and count == 0)):
            return
        previous = self.selected_row
        self.selected_row = row
        selected_style = "QDoubleSpinBox, QSpinBox, QLineEdit, QToolButton { background: #fce7f3; color: #500724; }"
        for index in {previous, row}:
            if not 0 <= index < count:
                continue
            highlight = index == row and not self.box_bypass[index]
            for column in range(3):
                field = self.positions.cellWidget(index, column)
                field.setStyleSheet(selected_style if highlight else "")
                if column == 2:
                    for button in field.findChildren(RotationButton):
                        button.set_selected(highlight)
        self.refresh_preview()

    def add_position(self, left, top, size, filename=None, rotation=0, zoom=DEFAULT_CONST_ZOOM,
                     mode="file", seconds=DEFAULT_CONST_SECONDS, audio=False, volume=DEFAULT_VOLUME, *, bypassed=False):
        row = len(self.box_sizes)
        self.box_sizes.append(size)
        self.box_bypass.append(bypassed)
        self.box_files.append(filename)
        self.box_modes.append(mode)
        self.box_const_audio.append(audio and const_is_video(filename, mode))
        self.box_const_volumes.append(volume)
        self.box_seconds.append(seconds)
        rotates = mode == "images" or is_const_image(filename)
        self.box_rotations.append(rotation if rotates else 0)
        self.box_zooms.append(zoom if rotates else DEFAULT_CONST_ZOOM)
        self.positions.insertRow(row)
        for column, value in enumerate((left, top)):
            field = CoordinateField()
            field.setDecimals(3)
            field.setRange(0, 100)
            field.setSingleStep(0.1)
            field.setValue(round(value * 100, 9))
            self.positions.setCellWidget(row, column, field)
            for editor in (field, field.findChild(QLineEdit)):
                editor.setFocusPolicy(Qt.StrongFocus)
                self.position_fields[editor] = row
                editor.installEventFilter(self)
            field.valueChanged.connect(self.refresh_preview)

        self.update_box_type_cell(row)
        remove = QToolButton()
        remove.setText("×")
        remove.setStyleSheet(POSITION_BUTTON_STYLE)
        remove.setToolTip("刪除播放框")
        remove.setAccessibleName("刪除播放框")
        self.position_fields[remove] = row
        remove.clicked.connect(lambda checked=False, button=remove: self.remove_box(button))
        self.positions.setCellWidget(row, 3, remove)
        self.apply_bypass_row(row)

    def apply_bypass_row(self, row):
        locked = self.box_bypass[row]
        for column in range(3):
            self.positions.cellWidget(row, column).setEnabled(not locked)

    def toggle_bypass(self, row):
        checked = not self.box_bypass[row]
        controls = self.const_audio_controls.get(row)
        if not checked and controls and controls[0].isChecked() and not self.request_audio_switch(controls[0]):
            return
        self.box_bypass[row] = checked
        self.apply_bypass_row(row)
        self.update_position_table()
        self.select_position(row)

    def update_box_type_cell(self, row):
        self.const_audio_controls.pop(row, None)
        previous = self.positions.cellWidget(row, 2)
        if previous is not None:
            for control in previous.findChildren(QWidget):
                self.position_fields.pop(control, None)
        filename = self.box_files[row]
        mode = self.box_modes[row]
        show_rotation = mode == "images" or is_const_image(filename)
        cell = QWidget()
        content = QVBoxLayout(cell)
        content.setContentsMargins(0, 0, 0, 0)
        content.setSpacing(1)
        buttons = QHBoxLayout()
        content.addLayout(buttons)
        buttons.setContentsMargins(0, 0, 0, 0)
        buttons.setSpacing(2)
        toggle = QToolButton(cell)
        toggle.setText("Const" if filename is not None else "Active")
        toggle.setToolTip(
            f"{CONST_BOX_TOOLTIP}\n點擊可切換為 Active。" if filename is not None
            else f"{ACTIVE_BOX_TOOLTIP}\n點擊可切換為 Const。"
        )
        self.position_fields[toggle] = row
        toggle.clicked.connect(lambda: self.toggle_box_type(toggle))
        buttons.addWidget(toggle)
        if filename is None:
            buttons.addStretch()
        else:
            source = ConstPathButton(filename, cell)
            menu = QMenu(source)
            for title, kind in (
                ("單一圖片、GIF 或影片", "file"), ("圖片、gif資料夾", "images"), ("影片資料夾", "videos")
            ):
                action = menu.addAction(title)
                action.triggered.connect(lambda checked=False, kind=kind: self.change_const_file(row, kind))
            source.setMenu(menu)
            source.setPopupMode(QToolButton.InstantPopup)
            buttons.addWidget(source, 1)
        if show_rotation or mode != "file":
            details = QHBoxLayout()
            details.setSpacing(2)
            content.addLayout(details)
            if mode != "file":
                title = "間隔"
                details.addWidget(QLabel(title))
                interval = self.number(self.box_seconds[row], minimum=1 if mode == "images" else 0,
                                       click_hint="最少 1 秒" if mode == "images" else "設 0 為完整播放")
                interval.setButtonSymbols(QSpinBox.NoButtons)
                if mode == "videos":
                    interval.setFixedWidth(56)
                else:
                    interval.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
                    interval.setMinimumWidth(48)
                interval.setSuffix(" 秒")
                interval.setToolTip("單張圖片顯示秒數" if mode == "images" else "每支影片播放秒數。填 0 播放完整影片。")
                interval.setAccessibleName(title)
                interval.valueChanged.connect(lambda value, control=interval: self.change_const_interval(control, value))
                self.position_fields[interval] = row
                interval.installEventFilter(self)
                line = interval.lineEdit()
                self.position_fields[line] = row
                line.installEventFilter(self)
                details.addWidget(interval, 0 if mode == "videos" else 1)
            if show_rotation:
                for angle, tip in ((-1, "逆時針旋轉 1°"), (1, "順時針旋轉 1°")):
                    rotate = RotationButton(clockwise=angle > 0)
                    rotate.setObjectName("constRotation")
                    rotate.setToolTip(tip)
                    rotate.setAccessibleName(tip)
                    rotate.setFixedWidth(22)
                    self.position_fields[rotate] = row
                    rotate.clicked.connect(lambda _checked=False, button=rotate, angle=angle:
                                           self.rotate_const_box(button, angle))
                    details.addWidget(rotate)
                degrees_field = QSpinBox()
                degrees_field.setObjectName("constRotation")
                degrees_field.setAccessibleName("Const 圖片角度")
                degrees_field.setRange(0, 359)
                degrees_field.setFixedWidth(degrees_field.fontMetrics().horizontalAdvance("359") + 24)
                degrees_field.setWrapping(True)
                degrees_field.setSuffix("°")
                degrees_field.setAlignment(Qt.AlignCenter)
                degrees_field.setButtonSymbols(QSpinBox.NoButtons)
                degrees_field.setValue(self.box_rotations[row])
                for control in (degrees_field, degrees_field.findChild(QLineEdit)):
                    control.setFocusPolicy(Qt.StrongFocus)
                    self.position_fields[control] = row
                    control.installEventFilter(self)
                degrees_field.valueChanged.connect(lambda angle, control=degrees_field:
                                                   self.set_const_rotation(self.position_fields[control], angle))
                details.insertWidget(details.count() - 1, degrees_field)
                if mode == "file":
                    details.addStretch()
        if const_is_video(filename, mode):
            if mode == "videos":
                audio_row = details
            else:
                audio_row = QHBoxLayout()
                content.addLayout(audio_row)
            enabled = QCheckBox("聲音", cell)
            enabled.setChecked(self.box_const_audio[row])
            enabled.toggled.connect(lambda checked, choice=enabled: self.update_audio_choice(choice, checked))
            audio_row.addWidget(enabled)
            slider = self.volume_slider(audio_row, "Const 音量", self.box_const_volumes[row])
            slider.setEnabled(enabled.isChecked())
            slider.valueChanged.connect(lambda value, control=slider: self.change_const_volume(control, value))
            self.position_fields[enabled] = self.position_fields[slider] = row
            enabled.installEventFilter(self)
            slider.installEventFilter(self)
            self.const_audio_controls[row] = (enabled, slider)
        self.positions.setCellWidget(row, 2, cell)

    def change_const_volume(self, slider, value):
        self.box_const_volumes[self.position_fields[slider]] = value
        self.values_changed.emit()

    def choose_const_file(self, row, kind):
        selected_folder = self.folder.text().strip()
        folder = self.media_root / selected_folder / "const" if selected_folder else self.media_root
        filename = self.box_files[row]
        current = const_file_path(folder, filename)
        initial = picker_start(current or folder, self.media_root, directory=kind != "file")
        if kind == "file":
            patterns = " ".join(f"*{extension}" for extension in IMAGE_EXT + SUPPORTED_EXT)
            selected, _ = QFileDialog.getOpenFileName(self, "選擇 Const 素材", str(initial), f"素材 ({patterns})")
        else:
            title = "選擇圖片、gif資料夾" if kind == "images" else "選擇影片資料夾"
            selected = QFileDialog.getExistingDirectory(self, title, str(initial))
        if not selected:
            return None
        path = Path(selected)
        if kind == "file":
            valid = path.is_file() and path.suffix.lower() in IMAGE_EXT + SUPPORTED_EXT
        else:
            valid = bool(scan_media(path, CONST_FOLDER_EXTENSIONS[kind]))
        if not valid:
            QMessageBox.warning(self, "無法選擇素材", "所選位置沒有符合類型的素材。")
            return None
        return str(path.resolve())

    def toggle_box_type(self, button):
        row = self.position_fields[button]
        if self.box_files[row] is None:
            filename = ""
        else:
            answer = QMessageBox.question(
                self, "切換播放框類型", "確定要將這個 Const 框切換為 Active 嗎？",
                QMessageBox.Yes | QMessageBox.No, QMessageBox.No,
            )
            if answer != QMessageBox.Yes:
                return
            filename = None
        self.box_files[row] = filename
        self.box_modes[row] = "file"
        self.box_const_audio[row] = False
        self.box_seconds[row] = DEFAULT_CONST_SECONDS
        self.box_rotations[row] = 0
        self.box_zooms[row] = DEFAULT_CONST_ZOOM
        self.update_box_type_cell(row)
        self.update_position_table()
        self.select_position(row)

    def change_const_file(self, row, kind):
        filename = self.choose_const_file(row, kind)
        if filename:
            if self.box_files[row] != filename or self.box_modes[row] != kind:
                if kind != "images" and not (kind == "file" and is_const_image(filename)):
                    self.box_rotations[row] = 0
                self.box_zooms[row] = DEFAULT_CONST_ZOOM
            self.box_files[row] = filename
            self.box_modes[row] = kind
            if not const_is_video(filename, kind):
                self.box_const_audio[row] = False
            if kind == "images":
                self.box_seconds[row] = max(1, self.box_seconds[row])
            elif kind == "file" and self.box_seconds[row] == 0:
                self.box_seconds[row] = DEFAULT_CONST_SECONDS
            self.update_box_type_cell(row)
            self.update_position_table()
            self.select_position(row)

    def change_const_interval(self, control, value):
        self.box_seconds[self.position_fields[control]] = value
        self.values_changed.emit()

    def rotate_const_box(self, button, angle):
        row = self.position_fields[button]
        self.set_const_rotation(row, (self.box_rotations[row] + angle) % 360)

    def rotate_preview_box(self, index, angle):
        self.set_const_rotation(self.positions.verticalHeader().logicalIndex(index), angle)

    def set_const_rotation(self, row, angle):
        if not 0 <= row < len(self.box_rotations) or self.box_rotations[row] == angle:
            return
        self.box_rotations[row] = angle
        field = self.positions.cellWidget(row, 2).findChild(QSpinBox, "constRotation")
        with QSignalBlocker(field):
            field.setValue(angle)
        if self.selected_row == row:
            self.refresh_preview()
        else:
            self.select_position(row)

    def zoom_preview_box(self, index, zoom):
        row = self.positions.verticalHeader().logicalIndex(index)
        if not 0 <= row < len(self.box_zooms) or self.box_zooms[row] == zoom:
            return
        self.box_zooms[row] = zoom
        self.select_position(row)

    def add_box(self):
        width, height = self.preview.screen_size.width(), self.preview.screen_size.height()
        size = 0.25
        side = min(width, height) * size
        row = len(self.box_sizes)
        with QSignalBlocker(self.positions), QSignalBlocker(self.positions.verticalHeader()):
            self.add_position((width - side) / (2 * width),
                              (height - side) / (2 * height), size)
        self.update_position_table()
        self.select_position(row)
        self.positions.scrollTo(self.positions.model().index(row, 0))

    def remove_box(self, button):
        row = self.position_fields[button]
        header = self.positions.verticalHeader()
        visual = header.visualIndex(row)
        selected = self.selected_row
        self.position_fields = {
            field: index - (index > row)
            for field, index in self.position_fields.items() if index != row
        }
        self.const_audio_controls = {
            index - (index > row): controls
            for index, controls in self.const_audio_controls.items() if index != row
        }
        with QSignalBlocker(self.positions), QSignalBlocker(header):
            del self.box_sizes[row]
            del self.box_bypass[row]
            del self.box_files[row]
            del self.box_modes[row]
            del self.box_const_audio[row]
            del self.box_const_volumes[row]
            del self.box_seconds[row]
            del self.box_rotations[row]
            del self.box_zooms[row]
            self.positions.removeRow(row)
        self.selected_row = -1 if selected == row else selected - (selected > row)
        self.update_position_table()
        if selected == row:
            self.select_position(header.logicalIndex(min(visual, len(self.box_sizes) - 1)))
        else:
            self.select_position(self.selected_row)

    def audio_choices(self):
        yield self.background_audio, "背景影片"
        yield self.box_audio, "Active 影片"
        yield self.external_audio_enabled, f"外部音效（{Path(self.external_audio.text()).name}）"
        for row, (choice, _) in self.const_audio_controls.items():
            if self.box_bypass[row]:
                continue
            index = self.positions.verticalHeader().visualIndex(row) + 1
            yield choice, f"Const 框 {index}（{Path(self.box_files[row]).name}）"

    def switch_local_audio(self, choice):
        current = [(button, name) for button, name in self.audio_choices()
                   if button is not choice and button.isChecked()]
        return self.confirm_audio_switch(current)

    def confirm_audio_switch(self, current):
        if not current:
            return True
        sources = "\n".join(f"• {name}" for _, name in current)
        if QMessageBox.question(
            self, "切換音效",
            f"目前有以下聲音啟用中：\n{sources}\n\n是否關閉上述聲音，並啟用剛選的聲音？",
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No,
        ) != QMessageBox.Yes:
            return False
        for button, _ in current:
            button.setChecked(False)
        return True

    def update_audio_choice(self, choice, checked):
        if checked and not self.request_audio_switch(choice):
            with QSignalBlocker(choice):
                choice.setChecked(False)
            checked = False
        if choice in self.position_fields:
            row = self.position_fields[choice]
            self.box_const_audio[row] = checked
            self.const_audio_controls[row][1].setEnabled(checked)
        self.update_background_audio_controls()
        self.box_volume.setEnabled(self.box_audio.isChecked())
        self.values_changed.emit()

    @staticmethod
    def add_volume_control(form, name, value):
        row = QHBoxLayout()
        slider = MonitorSettings.volume_slider(row, name, value)
        form.addRow("音量", row)
        return slider

    @staticmethod
    def volume_slider(row, name, value):
        slider = QSlider(Qt.Horizontal)
        slider.setAccessibleName(name)
        slider.setRange(0, 100)
        slider.setValue(value)
        label = QLabel(f"{slider.value()}%")
        label.setMinimumWidth(label.fontMetrics().horizontalAdvance("100%"))
        slider.valueChanged.connect(lambda volume: label.setText(f"{volume}%"))
        row.addWidget(slider, 1)
        row.addWidget(label)
        return slider

    def update_background_audio_controls(self):
        external = bool(self.external_audio.text())
        self.external_audio_enabled.setEnabled(external)
        self.clear_external_audio.setEnabled(external)
        self.background_volume.setEnabled(self.external_audio_enabled.isChecked() or self.background_audio.isChecked())

    def choose_external_audio(self):
        initial = picker_start(self.media_root / (self.external_audio.text() or self.folder.text().strip()), self.media_root)
        patterns = " ".join(f"*{extension}" for extension in AUDIO_EXT)
        selected, _ = QFileDialog.getOpenFileName(self, "選擇外部音效", str(initial), f"音訊 ({patterns})")
        if not selected:
            return
        path = Path(selected)
        if not path.is_file() or path.suffix.lower() not in AUDIO_EXT:
            QMessageBox.warning(self, "無法使用音效", "請選擇支援的音訊檔。")
            return
        if not self.request_audio_switch(self.external_audio_enabled):
            return
        self.external_audio.setText(str(path))
        with QSignalBlocker(self.external_audio_enabled):
            self.external_audio_enabled.setChecked(True)
        self.external_audio_changed(str(path))

    def external_audio_changed(self, path):
        if not path:
            self.external_audio_enabled.setChecked(False)
        self.update_background_audio_controls()
        self.values_changed.emit()

    def update_position_table(self):
        row_count = self.positions.rowCount()
        active_count = sum(name is None and not locked for name, locked in zip(self.box_files, self.box_bypass))
        self.box_audio.setEnabled(active_count == 1)
        if active_count != 1:
            with QSignalBlocker(self.box_audio):
                self.box_audio.setChecked(False)
        self.box_volume.setEnabled(self.box_audio.isChecked())
        vertical = self.positions.verticalHeader()
        default_height = vertical.defaultSectionSize()
        for row in range(row_count):
            cell = self.positions.cellWidget(row, 2)
            self.positions.setRowHeight(row, max(default_height, cell.sizeHint().height() + 2))
        visible_heights = [self.positions.rowHeight(vertical.logicalIndex(i)) for i in range(min(row_count, 5))]
        header_height = self.positions.horizontalHeader().sizeHint().height()
        frame_height = header_height + 2 * self.positions.frameWidth()
        self.positions.setMinimumHeight(frame_height + sum(visible_heights[:2]))
        self.positions.setMaximumHeight(frame_height + sum(visible_heights))
        # Row changes block header signals while the selection and indices are updated.
        self.positions.updateGeometries()
        self.update_layer_order()

    def update_layer_order(self, *_):
        header = self.positions.verticalHeader()
        self.positions.setVerticalHeaderLabels(
            [str(header.visualIndex(row) + 1) for row in range(len(self.box_sizes))]
        )
        self.refresh_preview()

    def move_position(self, index, left_percent, top_percent):
        row = self.positions.verticalHeader().logicalIndex(index)
        left = self.positions.cellWidget(row, 0)
        top = self.positions.cellWidget(row, 1)
        with QSignalBlocker(left), QSignalBlocker(top):
            left.setValue(left_percent)
            top.setValue(top_percent)
        self.refresh_preview()

    def resize_position(self, index, left_percent, top_percent, size):
        row = self.positions.verticalHeader().logicalIndex(index)
        self.box_sizes[row] = size
        self.move_position(index, left_percent, top_percent)

    def nudge_position(self, index, dx, dy):
        row = self.positions.verticalHeader().logicalIndex(index)
        rect = self.preview.rects[index]
        screen = self.preview.screen_size
        column, delta, start, extent, size = (
            (0, dx, rect.x(), screen.width(), rect.width()) if dx
            else (1, dy, rect.y(), screen.height(), rect.height())
        )
        coordinate = min(max(0, start + delta), max(0, extent - size))
        self.positions.cellWidget(row, column).setValue(coordinate * 100 / extent)

    def refresh_preview(self):
        selected = self.positions.verticalHeader().visualIndex(self.selected_row)
        self.preview.selected = selected
        values = self.values()
        self.preview.rects = self.preview_geometry(values, self.preview.screen_size)
        self.preview.bypassed = set(range(len(self.preview.rects))) - set(enabled_box_indices(values, len(self.preview.rects)))
        self.update_const_thumbnails(values)
        self.preview.update()
        self.values_changed.emit()

    def update_const_thumbnails(self, values):
        main = values["folder"]
        folder = self.media_root / main / "const" if main else None
        thumbnails = {}
        rotated = {}
        self.preview.const_images = {}
        self.preview.const_angles = {}
        self.preview.const_zooms = {}
        rotations = values["box_const_rotations"]
        zooms = values["box_const_zooms"]
        for index, name in enumerate(values["box_const_files"]):
            if index in self.preview.bypassed:
                continue
            kind, _ = const_folder_settings(values, index)
            path = const_file_path(folder, name)
            if kind == "images":
                images = scan_media(path, IMAGE_EXT)
                path = Path(images[0]) if images else None
            elif not is_const_image(name):
                continue
            if path is None:
                continue
            angle = rotations[index] if rotations else 0
            self.preview.const_angles[index] = angle
            self.preview.const_zooms[index] = zooms[index] if zooms else DEFAULT_CONST_ZOOM
            pixmap = self.const_thumbnails.get(path)
            if pixmap is None:
                reader = QImageReader(str(path))
                reader.setAutoTransform(True)
                size = reader.size()
                if size.isValid():
                    reader.setScaledSize(size.scaled(QSize(192, 192), Qt.KeepAspectRatio).boundedTo(size))
                pixmap = QPixmap.fromImage(reader.read())
            thumbnails[path] = pixmap
            if angle:
                key = path, angle
                transformed = self.rotated_thumbnails.get(key)
                if transformed is None:
                    transformed = pixmap.transformed(QTransform().rotate(angle), Qt.SmoothTransformation)
                rotated[key] = pixmap = transformed
            self.preview.const_images[index] = pixmap
        self.const_thumbnails = thumbnails
        self.rotated_thumbnails = rotated

    @staticmethod
    def number(value, *, minimum=0, maximum=2147483.647, click_hint=""):
        field = SecondsField(click_hint=click_hint)
        field.setDecimals(3)
        field.setRange(minimum, maximum)
        field.setValue(value)
        return field

    def folder_field(self, form, label, value, placeholder, *, allow_file=False):
        field = QLineEdit(value)
        field.setPlaceholderText(placeholder)
        browse = QPushButton("瀏覽…")
        if allow_file:
            menu = QMenu(browse)
            menu.addAction("選擇資料夾…", lambda: self.choose_folder(field))
            menu.addAction("選擇圖片或影片…", lambda: self.choose_folder(field, file=True))
            browse.setMenu(menu)
        else:
            browse.clicked.connect(lambda: self.choose_folder(field))
        row = QHBoxLayout()
        row.addWidget(field)
        row.addWidget(browse)
        form.addRow(label, row)
        return field

    def choose_folder(self, field, *, file=False):
        initial = picker_start(self.media_root / (field.text().strip() or self.folder.text().strip()),
                               self.media_root, directory=not file)
        if file:
            patterns = " ".join(f"*{ext}" for ext in IMAGE_EXT + SUPPORTED_EXT)
            selected, _ = QFileDialog.getOpenFileName(
                self, "選擇背景圖片或影片", str(initial), f"背景素材 ({patterns})"
            )
        else:
            if initial.is_file():
                initial = initial.parent
            selected = QFileDialog.getExistingDirectory(self, "選擇素材資料夾", str(initial))
        if selected:
            path = Path(selected)
            field.setText(str(path.relative_to(self.media_root)) if path.is_relative_to(self.media_root)
                          else str(path))

    def update_background_fit(self):
        self.preview.background_fit = self.background_fit.currentData()
        self.preview.update()
        self.values_changed.emit()

    def refresh_preview_background(self):
        main = self.folder.text().strip()
        folder = media_folder(self.media_root, self.media_root / main if main else None,
                              self.bg_folder.text().strip(), "bg")
        self.preview.background_pixmap = QPixmap()
        files = background_files(folder)
        self.preview.background_video = any(path.lower().endswith(SUPPORTED_EXT) for path in files)
        for path in files:
            if not path.lower().endswith(IMAGE_EXT):
                continue
            reader = QImageReader(path)
            size = reader.size()
            if size.isValid():
                reader.setScaledSize(size.scaled(self.preview.size(), Qt.KeepAspectRatio).boundedTo(size))
            image = reader.read()
            if not image.isNull():
                self.preview.background_pixmap = QPixmap.fromImage(image)
                break
        self.preview.update()

    def update_video_labels(self):
        seconds = self.video.value()
        boundary = seconds + self.fade_fields["fade_out_ms"].value() / 1000 if seconds else 0
        self.video_labels["short_video_action"].setText(f"小於 {boundary:g} 秒者")
        long_label = self.video_labels["long_video_action"]
        long_label.setText(f"超過 {boundary:g} 秒者")
        long_label.setToolTip("片長等於分界秒數時，也使用這組設定。")
        for choice in self.video_actions.values():
            choice.setEnabled(seconds > 0)

    def values(self):
        boxes = []
        files = []
        rotations = []
        zooms = []
        modes = []
        intervals = []
        const_audio = []
        const_volumes = []
        bypass = []
        header = self.positions.verticalHeader()
        for index in range(len(self.box_sizes)):
            row = header.logicalIndex(index)
            left, top = (self.positions.cellWidget(row, column).value() / 100 for column in range(2))
            boxes.append([left, top, self.box_sizes[row]])
            files.append(self.box_files[row])
            rotations.append(self.box_rotations[row])
            zooms.append(self.box_zooms[row])
            modes.append(self.box_modes[row])
            intervals.append(self.box_seconds[row])
            const_audio.append(self.box_const_audio[row])
            const_volumes.append(self.box_const_volumes[row])
            bypass.append(self.box_bypass[row])
        return {
            **self.config,
            "custom_set_name": self.custom_set_name.isChecked(),
            "set_name": self.set_name.text().strip(),
            "folder": self.folder.text().strip(),
            "bg_folder": self.bg_folder.text().strip(),
            "background_fit": self.background_fit.currentData(),
            "active_folder": self.active_folder.text().strip(),
            "bg_seconds": self.background.value(),
            "background_audio": self.background_audio.isChecked(),
            "external_audio": self.external_audio.text(),
            "external_audio_enabled": self.external_audio_enabled.isChecked(),
            "background_volume": self.background_volume.value(),
            "box_audio": self.box_audio.isChecked(),
            "box_volume": self.box_volume.value(),
            "box_image_seconds": self.image.value(),
            "box_video_seconds": self.video.value() or None,
            "optimize_resolution": self.resolution.currentData(),
            "rounded_corners": self.rounded_corners.isChecked(),
            **{key: choice.currentData() for key, choice in self.video_actions.items()},
            "box_count": len(boxes),
            "box_bypass": bypass if any(bypass) else [],
            "box_size": None,
            "boxes": boxes,
            "box_const_files": files if any(name is not None for name in files) else [],
            "box_const_audio": const_audio if any(const_audio) else [],
            "box_const_volumes": const_volumes if any(v != DEFAULT_VOLUME for v in const_volumes) else [],
            "box_const_modes": modes if any(mode != "file" for mode in modes) else [],
            "box_const_seconds": intervals if any(mode != "file" for mode in modes) else [],
            "box_const_rotations": rotations if any(rotations) else [],
            "box_const_zooms": zooms if any(zoom != DEFAULT_CONST_ZOOM for zoom in zooms) else [],
            **{key: field.value() for key, field in self.fade_fields.items()},
        }


class SettingsDialog(QDialog):
    def __init__(self, path, configs, displays, assignments, media_root, default_config, validate, preview_geometry,
                 *, wallpaper_enabled=True, initial_display_key=None, video_limit=None):
        super().__init__()
        self.path = path
        self.setWindowFlag(Qt.WindowMinMaxButtonsHint, True)
        self.validate = validate
        self.displays = displays
        self.media_root = media_root
        self.default_config = default_config
        self.preview_geometry = preview_geometry
        self.assignments = assignments.copy()
        self.assignment_changes = {}
        self.backup_path = None
        self.setWindowTitle("CitLali Engine")
        icon = load_settings_icon(media_root)
        if not icon.isNull():
            self.setWindowIcon(icon)
        layout = QVBoxLayout(self)
        global_row = QHBoxLayout()
        global_row.addWidget(QLabel("目前使用的桌布"))
        self.wallpaper_mode = QComboBox()
        self.wallpaper_mode.addItem("CitLali Engine 桌布", True)
        self.wallpaper_mode.addItem("Windows 桌布", False)
        self.wallpaper_mode.setCurrentIndex(self.wallpaper_mode.findData(wallpaper_enabled))
        self.disable_value_wheel(self.wallpaper_mode)
        global_row.addWidget(self.wallpaper_mode)
        self.help_dialog = None
        help_button = QToolButton()
        help_button.setText("?")
        help_button.setStyleSheet(POSITION_BUTTON_STYLE + "QToolButton { font-size: 16px; }")
        help_button.setAccessibleName("說明與資源管理")
        help_button.setToolTip("開啟操作說明與資源管理")
        help_button.clicked.connect(self.open_help)
        global_row.addWidget(help_button)
        global_row.addStretch()
        self.set_actions = QStackedWidget()
        self.set_actions.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Preferred)
        global_row.addWidget(self.set_actions)
        layout.addLayout(global_row)
        limit_row = QHBoxLayout()
        self.limit_videos = QCheckBox("限制同時播放的影片數")
        self.limit_videos.setChecked(video_limit is not None)
        self.video_limit = QSpinBox()
        self.video_limit.setRange(1, 999)
        self.video_limit.setValue(video_limit or DEFAULT_VIDEO_LIMIT)
        self.video_limit.setSuffix(" 支")
        self.video_limit.setEnabled(video_limit is not None)
        self.disable_value_wheel(self.video_limit)
        self.video_capacity = QLabel()
        limit_row.addWidget(self.limit_videos)
        limit_row.addWidget(self.video_limit)
        limit_row.addWidget(self.video_capacity, 1)
        layout.addLayout(limit_row)
        self.capacity_timer = QTimer(self)
        self.capacity_timer.setSingleShot(True)
        self.capacity_timer.setInterval(200)
        self.capacity_timer.timeout.connect(self.update_video_capacity)
        self.limit_videos.toggled.connect(self.update_video_capacity)
        self.video_limit.valueChanged.connect(self.update_video_capacity)
        self.wallpaper_mode.currentIndexChanged.connect(self.update_video_capacity)
        self.tabs = QTabWidget()
        self.tabs.currentChanged.connect(self.set_actions.setCurrentIndex)
        bar = self.tabs.tabBar()
        bar.setExpanding(False)
        self.editors = {}
        self.set_origins = {}
        self.preview_display_keys = {}
        initial_configs = configs or {1: {}}
        for number in sorted(initial_configs):
            self.add_set_tab(number, initial_configs[number])

        add_index = self.tabs.addTab(QWidget(), "")
        self.tabs.setTabEnabled(add_index, False)
        plus = QToolButton(bar)
        plus.setText("+")
        plus.setToolTip("新增 Set")
        plus.setAccessibleName("新增 Set")
        plus.clicked.connect(self.add_set)
        bar.setTabButton(add_index, QTabBar.RightSide, plus)
        initial_set = self.assignments.get(initial_display_key)
        if initial_set in self.editors:
            self.tabs.setCurrentIndex(list(self.editors).index(initial_set))
            self.select_preview_display(initial_set, initial_display_key)
        layout.addWidget(self.tabs, 1)
        self.update_video_capacity()
        screen = QApplication.screenAt(QCursor.pos()) or QApplication.primaryScreen()
        available = screen.availableGeometry() if screen is not None else None
        buttons = QDialogButtonBox()
        buttons.addButton("儲存", QDialogButtonBox.AcceptRole)
        buttons.addButton("取消", QDialogButtonBox.RejectRole)
        buttons.accepted.connect(self.save)
        buttons.rejected.connect(self.reject)
        footer = QHBoxLayout()
        for title, action in (("匯入", self.import_settings), ("匯出", self.export_settings)):
            button = QPushButton(title)
            button.setAutoDefault(False)
            button.clicked.connect(action)
            footer.addWidget(button)
        footer.addStretch()
        footer.addWidget(buttons)
        layout.addLayout(footer)
        editor_height = max(editor.minimumSizeHint().height() for editor in self.editors.values())
        surrounding_height = self.sizeHint().height() - self.tabs.sizeHint().height()
        preferred_height = max(680, editor_height + surrounding_height + bar.sizeHint().height() + 8)
        if available is None:
            self.resize(911, preferred_height)
        else:
            self.resize(min(911, available.width() - 24), min(preferred_height, available.height() - 48))
            self.move(available.adjusted(0, 0, 0, -32).center() - self.rect().center())
        self.saved_form_state = self.form_state()

    def form_state(self):
        configs = {number: editor.values() for number, editor in self.editors.items()}
        limit = self.video_limit.value() if self.limit_videos.isChecked() else None
        return configs, self.assignments.copy(), self.wallpaper_mode.currentData(), limit

    def export_settings(self):
        filename, _ = QFileDialog.getSaveFileName(
            self, "匯出設定", str(self.backup_path or (Path.home() / "CitlaliEngine-settings.json")), "JSON (*.json)")
        if not filename:
            return
        path = Path(filename)
        if path.suffix.lower() != ".json":
            path = path.with_suffix(".json")
        try:
            if path.resolve() == self.path.resolve():
                raise ValueError("請另選備份檔名，避免覆蓋正在使用的設定檔。")
            configs, assignments, enabled, limit = self.form_state()
            for config in configs.values():
                const_files(config)
            save_settings(path, configs, assignments, enabled, limit)
        except (OSError, ValueError) as error:
            QMessageBox.warning(self, "無法匯出設定", str(error))
            return
        self.backup_path = path
        QMessageBox.information(self, "設定已匯出", str(path))

    def import_settings(self):
        filename, _ = QFileDialog.getOpenFileName(self, "匯入設定", str(self.backup_path or Path.home()), "JSON (*.json)")
        if not filename:
            return
        prepared = {}
        try:
            configs, assignments, enabled, limit = load_settings(Path(filename), {})
            if not configs or any(number and number not in configs for number in assignments.values()):
                raise ValueError("備份檔缺少有效的 Set 或螢幕配對。")
            for number, config in sorted(configs.items()):
                const_files(config)
                prepared[number] = MonitorSettings(
                    {**self.default_config, **config}, self.media_root, QSize(1920, 1080),
                    self.preview_geometry, displays=self.displays)
        except (OSError, TypeError, ValueError, OverflowError, IndexError, KeyError) as error:
            for editor in prepared.values():
                editor.deleteLater()
            QMessageBox.warning(self, "無法匯入設定", str(error))
            return

        if self.form_state() != self.saved_form_state and QMessageBox.question(
            self, "取代目前變更", "匯入會取代尚未儲存的變更。確定要繼續嗎？",
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No,
        ) != QMessageBox.Yes:
            for editor in prepared.values():
                editor.deleteLater()
            return

        self.backup_path = Path(filename)
        previous_keys = self.assignments.keys() | {key for _, _, key, _ in self.displays}
        self.assignments = {**dict.fromkeys(previous_keys, 0), **assignments}
        self.assignment_changes = self.assignments.copy()
        for index in reversed(range(len(self.editors))):
            page = self.tabs.widget(index)
            actions = self.set_actions.widget(index)
            self.tabs.removeTab(index)
            self.set_actions.removeWidget(actions)
            page.deleteLater()
            actions.deleteLater()
        self.editors.clear()
        self.set_origins.clear()
        self.preview_display_keys.clear()
        for number, editor in prepared.items():
            self.add_set_tab(number, configs[number], prepared_editor=editor)
        self.tabs.setCurrentIndex(0)
        self.set_actions.setCurrentIndex(0)
        self.wallpaper_mode.setCurrentIndex(self.wallpaper_mode.findData(enabled))
        self.limit_videos.setChecked(limit is not None)
        self.video_limit.setValue(limit or DEFAULT_VIDEO_LIMIT)
        self.update_video_capacity()

    def closeEvent(self, event):
        if self.form_state() != self.saved_form_state:
            answer = QMessageBox.question(
                self, "尚未儲存變更",
                "設定有尚未儲存的變更，確定要關閉嗎？",
                QMessageBox.Yes | QMessageBox.No, QMessageBox.No,
            )
            if answer != QMessageBox.Yes:
                event.ignore()
                return
        super().closeEvent(event)

    def open_help(self):
        if self.help_dialog is None:
            self.help_dialog = QDialog(self)
            self.help_dialog.setWindowTitle("說明與資源管理")
            layout = QVBoxLayout(self.help_dialog)
            help_tabs = QTabWidget()
            self.add_help_tab(help_tabs, "操作說明", f"""
                <ul>
                  <li><span class="setting-name">&nbsp;目前使用的桌布&nbsp;</span>　選
                  <span class="setting-name">&nbsp;Windows 桌布&nbsp;</span> 並儲存即可恢復原桌布。
                  選擇會保留到下次登入。若已設定開機啟動，程式仍會在系統匣待命。</li>
                  <li><span class="setting-name">&nbsp;限制同時播放的影片數&nbsp;</span>　所有已配對螢幕共用此上限。
                  每個有影片的背景預留一個名額，每個 Const 影片框也預留一個。
                  Active 影片滿額時會依順序找下一張可用圖片，並把該螢幕加入影片名額佇列。
                  名額空出後，排在前面的螢幕會從暫播圖片提早淡出並接上影片。
                  沒有可用圖片時，會保留目前畫面並稍後重試。</li>
                  <li><b>Set</b>　點分頁旁的「＋」可用預設參數新增 Set。
                  點分頁的「×」可刪除 Set，需確認並儲存才會套用。
                  按<span class="setting-name">&nbsp;回復預設&nbsp;</span>可載入目前 Set 的預設值，
                  並保留素材路徑。修改設定前，可按<span class="setting-name">&nbsp;返回&nbsp;</span>還原回復預設前的內容。
                  按「儲存」才會套用。</li>
                  <li><span class="setting-name">&nbsp;自訂 Set 名稱&nbsp;</span>　勾選後可為分頁命名。
                  取消勾選時會顯示素材資料夾的名稱。</li>
                  <li><span class="setting-name">&nbsp;素材資料夾&nbsp;</span>　<code>bg</code> 放輪播背景圖片和影片；
                  <code>active</code> 放依序播放的圖片、影片；
                  <code>const</code> 放固定圖層的素材，GIF 和影片會循環播放。</li>
                  <li><span class="setting-name">&nbsp;指定 Background&nbsp;</span>　可選資料夾來依序輪播圖片、影片，
                  或選單一圖片固定顯示、單一影片循環播放。留空時使用素材資料夾下的 <code>bg</code>。
                  預覽顯示第一張可讀圖片。只有影片時，預覽會標示「影片背景」。</li>
                  <li><span class="setting-name">&nbsp;顯示方式&nbsp;</span>　完整顯示會保留整個畫面，可能留邊。
                  填滿螢幕會鋪滿畫面，可能裁切超出螢幕的部分。</li>
                  <li>背景的<span class="setting-name">&nbsp;停留秒數&nbsp;</span>設定輪播時每張背景圖的顯示時間。
                  資料夾輪播中的背景影片也會循環到指定秒數再切換。</li>
                  <li><b>影片聲音</b>　背景、Active、Const 影片和外部音效共用一個聲音名額。
                  開啟另一個來源時，會先詢問是否關閉目前的聲音。只有一個 Active 框時可以開啟 Active 聲音。</li>
                  <li><b>外部音效</b>　啟用後會循環播放，關閉聲音時仍保留已選檔案。
                  背景區的音量可調整外部音效或背景影片聲音。</li>
                  <li><span class="setting-name">&nbsp;指定 Active&nbsp;</span>　填寫時優先使用指定路徑，留空則沿用素材資料夾。</li>
                  <li>小視窗的<span class="setting-name">&nbsp;解析度&nbsp;</span>與
                  <span class="setting-name">&nbsp;外觀&nbsp;</span>　最佳化會依播放框大小縮減素材解析度，
                  以降低播放負擔。可勾選圓角套用到播放框內的圖片和影片。</li>
                  <li><span class="setting-name">&nbsp;圖片秒數&nbsp;</span>　設定 Active 框圖片的顯示時間。</li>
                  <li><span class="setting-name">&nbsp;影片秒數&nbsp;</span>　設定秒數加上淡出時間是長短片的分界，
                  可分別指定長片和短片的播放方式。填 0 時，Active 框的影片會完整播放一次。</li>
                  <li><span class="setting-name">&nbsp;轉場（毫秒）&nbsp;</span>　分別設定 Active 框的
                  <span class="setting-name">&nbsp;淡出&nbsp;</span>
                  <span class="setting-name">&nbsp;圖片淡入&nbsp;</span>
                  <span class="setting-name">&nbsp;影片淡入&nbsp;</span> 時間，
                  單位為毫秒，填 0 可關閉該效果。</li>
                  <li><b>新增播放框</b>　點座標表左上角的「＋」會新增 Active 框。
                  點類型欄的 Active 可切換為 Const，再按「File」選素材。點 Const 可確認切回 Active。
                  Active 框會從 <code>active</code> 依序輪播。Const 框可以直接選任意位置的素材，
                  也可選圖片或影片資料夾，並設定圖片或影片時長。影片填 0 會完整播完，轉場沿用同一個 Set 的設定。
                  點該列的檔名按鈕可更換 Const 素材。
                  靜態圖片可拖曳預覽框右上角的 ↻ 旋轉，也可輸入角度或用 ↶、↷ 微調。
                  點選圖片框後，可在框內用滾輪縮放圖片。</li>
                  <li><b>螢幕配對</b>　在預覽上方勾選要使用目前 Set 的螢幕。
                  每台螢幕可配對一個 Set，更換配對前會先確認。
                  取消配對並儲存後，該螢幕會顯示 Windows 桌布。
                  同一個 Set 配對多台螢幕時，可按「預覽」切換畫面。</li>
                  <li><b>播放框位置和順序</b>　拖曳預覽框可移動，拖右下角可縮放。
                  點選預覽框後可用方向鍵微調位置。
                  在座標表上下拖曳編號可調整重疊順序，越下面的列越靠前。
                  點一下框號可鎖定該列並隱藏圖層，再點一次恢復。
                  畫面最多顯示五列，空間不足時可用滾輪捲動座標表。</li>
                  <li><b>套用設定</b>　按 <span class="setting-name">&nbsp;儲存&nbsp;</span> 後，正在執行的新版桌布會自動套用。</li>
                  <li><b>全螢幕遮蔽</b>　偵測到遮蔽時立即靜音。同一螢幕被全螢幕視窗連續遮蔽約
                  {FULLSCREEN_RELEASE_SECONDS} 秒後，保留目前的背景畫面並暫停背景播放，
                  同時釋放播放框的圖片和影片資源。遮蔽解除後會恢復播放。</li>
                </ul>
            """)
            self.add_help_tab(help_tabs, "資源管理", f"""
                <ul>
                  <li>小視窗的<span class="setting-name">&nbsp;解析度&nbsp;</span>選擇依播放框大小最佳化時，
                  圖片會在讀取時縮小，影片會建立低解析度副本。相近尺寸的框可共用同一份影片副本。
                  先前的測試中，記憶體約由 800 MB 降至 600 MB（減少約 25%），GPU 峰值約由
                  70% 降至 45%（降低約 35%）。實際用量會隨素材和播放框而異。</li>
                  <li><b>背景轉檔</b>　影片副本依序在背景產生，並限制轉檔執行緒。
                  Active 框會保留目前素材，等新副本就緒才切換。啟用小視窗聲音時，
                  最佳化副本會保留來自原始影片的音軌。</li>
                  <li><b>磁碟快取</b>　保留目前各螢幕使用的 Active 來源，以及目前使用的 Const 影片來源。
                  切換來源後會清理閒置來源的副本。目前使用的來源可保留不同尺寸的副本，快取沒有總容量上限。</li>
                  <li><b>全螢幕遮蔽</b>　偵測到遮蔽時立即靜音。同一螢幕被連續遮蔽約 {FULLSCREEN_RELEASE_SECONDS} 秒後，
                  保留目前的背景畫面、暫停背景播放，並釋放播放框的圖片與影片資源。解除遮蔽後恢復播放。</li>
                  <li><b>開啟 Settings</b>　調整設定期間會繼續播放。
                  儲存後如果需要重建播放器，程式會逐一釋放受影響的播放框，再套用新版面。</li>
                  <li><b>分批啟動</b>　重新載入版面會先釋放舊播放器，再每隔
                  {PLAYBACK_START_STEP_MS} 毫秒交錯啟動播放框，減少同時解碼的負載尖峰。</li>
                  <li><span class="setting-name">&nbsp;Windows 桌布&nbsp;</span>　切換後會關閉專案的桌布視窗，
                  釋放播放資源，系統匣仍可用來切回 CitLali Engine 桌布。</li>
                </ul>
            """)
            layout.addWidget(help_tabs, 1)
            buttons = QDialogButtonBox()
            buttons.addButton("關閉", QDialogButtonBox.RejectRole)
            buttons.rejected.connect(self.help_dialog.reject)
            layout.addWidget(buttons)
            available = self.screen().availableGeometry()
            self.help_dialog.resize(min(680, available.width() - 32), min(520, available.height() - 48))
        self.help_dialog.open()

    @staticmethod
    def add_help_tab(tabs, title, html):
        panel = QTextBrowser()
        panel.setAccessibleName(title)
        panel.document().setDefaultStyleSheet(
            ".setting-name { background-color: #e8ddfa; color: #382251; font-weight: bold; }"
        )
        panel.setHtml(html)
        tabs.addTab(panel, title)

    def disable_value_wheel(self, control):
        control.installEventFilter(self)
        editor = control.findChild(QLineEdit)
        if editor is not None:
            editor.installEventFilter(self)

    def eventFilter(self, watched, event):
        if event.type() == QEvent.Wheel:
            page = self.tabs.currentWidget()
            if isinstance(page, QScrollArea):
                forward_wheel(event, page.viewport())
            return True
        return super().eventFilter(watched, event)

    @staticmethod
    def profile_label(number, folder, custom_name=None):
        label = f"Set {number}"
        name = PureWindowsPath(folder.strip()).name if custom_name is None else custom_name.strip()
        return f"{label}-{name}" if name else label

    def editor_label(self, number, editor):
        name = editor.set_name.text() if editor.custom_set_name.isChecked() else None
        return self.profile_label(number, editor.folder.text(), name)

    def preview_display(self, number):
        paired = {key: size for _, size, key, _ in self.displays if self.assignments.get(key) == number}
        key = self.preview_display_keys.get(number)
        if key not in paired:
            key = next(iter(paired), None)
        return key, paired.get(key, QSize(1920, 1080))

    def select_preview_display(self, number, key):
        if self.assignments.get(key) == number:
            self.preview_display_keys[number] = key
            self.update_display_checks(number, self.editors[number])

    def add_set(self):
        number = max(self.editors) + 1
        origin = self.tabs.currentWidget()
        index = self.add_set_tab(number, {})
        self.set_origins[self.tabs.widget(index)] = origin
        self.tabs.setCurrentIndex(index)

    def remove_set(self, number, page):
        if len(self.editors) == 1:
            QMessageBox.information(self, "無法刪除 Set", "請至少保留一個 Set。")
            return
        replacement = min(self.editors.keys() - {number})
        index = self.tabs.indexOf(page)
        name = self.tabs.tabText(index)
        result = QMessageBox.question(
            self, "刪除 Set",
            f"確定要刪除 {name} 嗎？使用這組設定的螢幕會改用 Set {replacement}。按「儲存」後生效。",
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No,
        )
        if result != QMessageBox.Yes:
            return
        selected = self.tabs.currentWidget()
        origin = self.set_origins.pop(page, None)
        if selected is page:
            selected = origin if origin is not None and self.tabs.indexOf(origin) >= 0 else None
        for other, previous in self.set_origins.items():
            if previous is page:
                self.set_origins[other] = origin
        del self.editors[number]
        self.preview_display_keys.pop(number, None)
        self.tabs.removeTab(index)
        actions = self.set_actions.widget(index)
        self.set_actions.removeWidget(actions)
        actions.deleteLater()
        if selected is not None and 0 <= self.tabs.indexOf(selected) < len(self.editors):
            self.tabs.setCurrentWidget(selected)
        else:
            self.tabs.setCurrentIndex(max(0, index - 1))
        self.set_actions.setCurrentIndex(self.tabs.currentIndex())
        page.deleteLater()
        changes = {key: replacement for key, profile in self.assignments.items() if profile == number}
        self.update_assignments(changes)

    def add_set_tab(self, number, config, *, prepared_editor=None):
        page = QScrollArea()
        page.setFrameShape(QScrollArea.NoFrame)
        page.setWidgetResizable(True)
        page.setAccessibleName(f"Set {number}")
        content = QWidget()
        page.setWidget(content)
        layout = QVBoxLayout(content)
        layout.setContentsMargins(0, 0, 0, 0)
        actions_panel = QWidget()
        actions = QHBoxLayout(actions_panel)
        actions.setContentsMargins(0, 0, 0, 0)
        reset = QPushButton("回復預設")
        undo = QPushButton("返回")
        undo.setToolTip("還原按下回復預設前的設定")
        undo.setEnabled(False)
        actions.addWidget(reset)
        actions.addWidget(undo)
        index = self.tabs.insertTab(len(self.editors), page, self.profile_label(number, ""))
        self.set_actions.insertWidget(index, actions_panel)
        close = QToolButton(self.tabs.tabBar())
        close.setText("×")
        close.setAutoRaise(True)
        close.setToolTip(f"刪除 Set {number}")
        close.clicked.connect(lambda: self.remove_set(number, page))
        self.tabs.tabBar().setTabButton(index, QTabBar.RightSide, close)
        previous_values = None
        restored_values = None

        def invalidate_undo():
            nonlocal previous_values
            if previous_values is not None and self.editors[number].values() != restored_values:
                previous_values = None
                undo.setEnabled(False)

        def show_editor(values, editor=None):
            previous = self.editors.get(number)
            if editor is None:
                _, size = self.preview_display(number)
                editor = MonitorSettings(values, self.media_root, size, self.preview_geometry,
                                         displays=self.displays)
            for control in editor.findChildren(QWidget):
                if (isinstance(control, (QAbstractSpinBox, QComboBox, QSlider))
                        and not editor.positions.isAncestorOf(control)):
                    self.disable_value_wheel(control)
            self.update_display_checks(number, editor)
            editor.display_toggled.connect(lambda key, checked: self.toggle_display_assignment(number, key, checked))
            editor.display_preview_requested.connect(lambda key: self.select_preview_display(number, key))
            if previous is not None:
                layout.removeWidget(previous)
                previous.hide()
                previous.deleteLater()
            layout.addWidget(editor)
            self.editors[number] = editor
            editor.request_audio_switch = self.switch_audio
            def update_label():
                self.tabs.setTabText(self.tabs.indexOf(page), self.editor_label(number, editor))

            update_label()
            editor.folder.textChanged.connect(update_label)
            editor.set_name.textChanged.connect(update_label)
            editor.custom_set_name.toggled.connect(update_label)
            editor.values_changed.connect(invalidate_undo)
            editor.values_changed.connect(lambda: self.capacity_timer.start())
            self.capacity_timer.start()

        def restore_defaults():
            nonlocal previous_values, restored_values
            if previous_values is not None:
                return
            previous_values = self.editors[number].values()
            preserved_keys = ("folder", "bg_folder", "active_folder", "custom_set_name", "set_name")
            show_editor({**self.default_config, **{key: previous_values[key] for key in preserved_keys}})
            restored_values = self.editors[number].values()
            undo.setEnabled(True)

        def undo_restore():
            nonlocal previous_values
            if previous_values is not None:
                show_editor(previous_values)
                previous_values = None
                undo.setEnabled(False)

        show_editor({**self.default_config, **config}, prepared_editor)
        reset.clicked.connect(restore_defaults)
        undo.clicked.connect(undo_restore)
        return index

    def toggle_display_assignment(self, number, key, checked):
        previous = self.assignments.get(key, 0)
        if checked and previous and previous != number:
            current_name = self.editor_label(previous, self.editors[previous])
            target_name = self.editor_label(number, self.editors[number])
            result = QMessageBox.question(
                self, "更換螢幕配對",
                f"這台螢幕已配對至 {current_name}。確定要改用 {target_name} 嗎？",
                QMessageBox.Yes | QMessageBox.No, QMessageBox.No,
            )
            if result != QMessageBox.Yes:
                self.update_display_checks(number, self.editors[number])
                return
        self.update_assignments({key: number if checked else 0})

    def update_display_checks(self, number, editor):
        preview_key, size = self.preview_display(number)
        self.preview_display_keys[number] = preview_key
        for key, choice in editor.display_checks.items():
            paired = self.assignments.get(key) == number
            current = key == preview_key
            with QSignalBlocker(choice):
                choice.setChecked(paired)
            style = "text-align: left; padding: 1px 4px; border: none;"
            if current:
                style += " background: #e8ddfa; color: #382251; border-radius: 3px;"
            editor.display_labels[key].setStyleSheet(f"QPushButton {{ {style} }}")
            button = editor.display_preview_buttons[key]
            button.setVisible(paired)
            button.setText("當前預覽" if current else "預覽")
            button.setEnabled(not current)
        editor.preview.screen_size = size
        editor.refresh_preview()

    def update_assignments(self, changes):
        self.assignments.update(changes)
        self.assignment_changes.update(changes)
        self.capacity_timer.start()
        for number, editor in self.editors.items():
            self.update_display_checks(number, editor)

    def switch_audio(self, choice):
        current = [(button, f"{self.editor_label(number, editor)} · {name}")
                   for number, editor in self.editors.items()
                   for button, name in editor.audio_choices()
                   if button is not choice and button.isChecked()]
        editor = next(item for item in self.editors.values() if item.isAncestorOf(choice))
        return editor.confirm_audio_switch(current)

    def video_capacity_counts(self, configs, assignments):
        backgrounds = const = active = 0
        for _, _, key, _ in self.displays:
            config = configs.get(assignments.get(key))
            if config is None:
                continue
            main = self.media_root / config["folder"] if config["folder"] else None
            bg_count, const_count, active_count = video_capacity_usage(self.media_root, config, main)
            backgrounds += bg_count
            const += const_count
            active += active_count
        return backgrounds, const, active

    def update_video_capacity(self):
        enabled = self.limit_videos.isChecked()
        self.video_limit.setEnabled(enabled)
        self.video_capacity.setToolTip("")
        if not enabled:
            self.video_capacity.clear()
            return
        if not self.wallpaper_mode.currentData():
            self.video_capacity.setText("Windows 桌布")
            return
        configs = {number: editor.values() for number, editor in self.editors.items()}
        backgrounds, const, active = self.video_capacity_counts(configs, self.assignments)
        limit = self.video_limit.value()
        remaining = max(0, limit - backgrounds - const)
        summary = (f"背景 {backgrounds} · Const {const} · "
                   f'<span style="background-color:#e8ddfa;color:#382251;">&nbsp;Active 可用 {remaining}&nbsp;</span>')
        details = f"背景預留 {backgrounds} 支，Const 預留 {const} 支。Active 共 {active} 框，可同時播放 {remaining} 支影片。"
        if backgrounds + const > limit:
            summary += '｜<span style="color:#f87171;">超額</span>'
            details += "\n背景和 Const 的影片名額超過上限。調整後才能儲存。"
        elif active and not remaining:
            summary += '｜<span style="color:#f87171;">僅圖片</span>'
            details += "\nActive 只能播放圖片。"
        elif active > remaining:
            details += "\nActive 滿額時會改播下一張圖片。"
        self.video_capacity.setText(summary)
        self.video_capacity.setToolTip(details)

    def save(self):
        state = self.form_state()
        configs, current_assignments, enabled, video_limit = state
        try:
            missing = []
            for number, config in configs.items():
                files = const_files(config, allow_empty=True)
                for index in enabled_box_indices(config, len(files)):
                    if files[index] == "":
                        label = self.editor_label(number, self.editors[number])
                        missing.append(f"{label} 的第 {index + 1} 個框")
            if missing:
                raise ValueError("以下 Const 框尚未選擇素材：\n" + "\n".join(missing))
            if enabled:
                self.validate(configs)
            # 保留設定視窗開啟後才接上的螢幕配對。
            _, assignments, _, _ = load_settings(self.path, {})
            assignments = {**current_assignments, **assignments, **self.assignment_changes}
            fallback = min(configs)
            assignments = {key: number if number == 0 or number in configs else fallback
                           for key, number in assignments.items()}
            if enabled:
                audio_sources = []
                for name, _, key, _ in self.displays:
                    number = assignments.get(key)
                    editor = self.editors.get(number)
                    if editor is not None:
                        profile = self.editor_label(number, editor)
                        audio_sources.extend(f"• {name}（{profile}）· {source}"
                                             for button, source in editor.audio_choices() if button.isChecked())
                if len(audio_sources) > 1:
                    source_list = "\n".join(audio_sources)
                    QMessageBox.warning(
                        self, "多個來源啟用了聲音",
                        f"以下來源已啟用聲音：\n{source_list}\n\n"
                        "同一時間只允許一個聲音來源。請調整聲音設定或螢幕配對後再儲存。",
                    )
                    return
                if video_limit is not None:
                    backgrounds, const, active = self.video_capacity_counts(configs, assignments)
                    reserved = backgrounds + const
                    if reserved > video_limit:
                        QMessageBox.warning(
                            self, "影片名額超額",
                            f"背景和 Const 合計需預留 {reserved} 支影片，目前上限為 {video_limit} 支。\n"
                            "請提高上限或減少背景與 Const 影片後再儲存。",
                        )
                        return
                    if reserved == video_limit and active:
                        result = QMessageBox.question(
                            self, "Active 僅能播放圖片",
                            "背景和 Const 已用完影片名額，Active 框只能播放圖片。要繼續儲存嗎？",
                            QMessageBox.Yes | QMessageBox.No, QMessageBox.No,
                        )
                        if result != QMessageBox.Yes:
                            return
            unpaired = [name for name, _, key, _ in self.displays if not assignments.get(key)]
            if enabled and unpaired:
                screen_list = "\n".join(f"• {name}" for name in unpaired)
                result = QMessageBox.question(
                    self, "尚有螢幕未指定 Set",
                    f"以下螢幕尚未指定 Set：\n{screen_list}\n\n"
                    "繼續儲存後，這些螢幕會顯示 Windows 桌布。確定要儲存嗎？",
                    QMessageBox.Yes | QMessageBox.No, QMessageBox.No,
                )
                if result != QMessageBox.Yes:
                    return
            save_settings(self.path, configs, assignments, enabled, video_limit)
        except (OSError, ValueError) as error:
            QMessageBox.warning(self, "無法儲存設定", str(error))
            return
        self.saved_form_state = state
        self.accept()
