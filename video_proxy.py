import hashlib
import os
import re
import shutil
from functools import lru_cache
from pathlib import Path

from PySide6.QtCore import QLockFile, QObject, QProcess, QStandardPaths, QTimer
from PySide6.QtWidgets import QApplication


SCOPE_NAME = re.compile(r"source-[0-9a-f]{64}")
PROXY_NAME = re.compile(r"[0-9a-f]{64}(?:\.\d+\.partial)?\.mp4")


@lru_cache(maxsize=1)
def find_ffmpeg():
    try:
        from imageio_ffmpeg import get_ffmpeg_exe
        return get_ffmpeg_exe()
    except (ImportError, OSError, RuntimeError):
        return shutil.which("ffmpeg")


def video_proxy_cache():
    app = QApplication.instance()
    if not hasattr(app, "citlali_proxies"):
        root = QStandardPaths.writableLocation(QStandardPaths.GenericCacheLocation)
        app.citlali_proxies = VideoProxyCache(Path(root) / "CitlaliEngine" / "videos", app)
        app.aboutToQuit.connect(app.citlali_proxies.shutdown)
    return app.citlali_proxies


class VideoProxyCache(QObject):
    def __init__(self, folder, parent=None):
        super().__init__(parent)
        self.folder = folder
        self.ffmpeg = find_ffmpeg()
        self.jobs = {}
        self.failed = set()
        self.active = None
        self.cancelled = False
        self.retained_scopes = None
        self.scope_locks = {}
        self.prune_timer = QTimer(self)
        self.prune_timer.setSingleShot(True)
        self.prune_timer.timeout.connect(self.prune)
        self.process = QProcess(self)
        self.process.setStandardOutputFile(QProcess.nullDevice())
        self.process.setStandardErrorFile(QProcess.nullDevice())
        self.process.finished.connect(self.finish)
        self.process.errorOccurred.connect(self.process_error)

    @staticmethod
    def scope_name(folder):
        normalized = os.path.normcase(os.path.realpath(folder))
        return "source-" + hashlib.sha256(os.fsencode(normalized)).hexdigest()

    def lock_scope(self, scope):
        lock = QLockFile(str(self.folder / f"{scope}.lock"))
        lock.setStaleLockTime(0)
        return lock if lock.tryLock(0) else None

    def set_active_folders(self, folders):
        scopes = {self.scope_name(folder) for folder in folders if folder is not None}
        if scopes == self.retained_scopes:
            return
        self.retained_scopes = scopes
        for scope in self.scope_locks.keys() - scopes:
            self.scope_locks.pop(scope).unlock()
        if scopes:
            try:
                self.folder.mkdir(parents=True, exist_ok=True)
            except OSError:
                return
            for scope in scopes - self.scope_locks.keys():
                lock = self.lock_scope(scope)
                if lock is not None:
                    self.scope_locks[scope] = lock
        self.prune_timer.start(500)

    def prune(self):
        if self.retained_scopes is None:
            return
        try:
            entries = list(self.folder.iterdir())
        except OSError:
            return
        retry = False
        for entry in entries:
            if PROXY_NAME.fullmatch(entry.name):
                # 舊版副本沒有來源索引，第一次清理後會依照目前的路徑重建。
                try:
                    entry.unlink(missing_ok=True)
                except OSError:
                    retry = True
            elif (SCOPE_NAME.fullmatch(entry.name) and entry.name not in self.retained_scopes
                  and not entry.is_symlink() and entry.is_dir()):
                if (self.active is not None
                        and self.jobs[self.active][2].parent == entry):
                    retry = True
                    continue
                lock = self.lock_scope(entry.name)
                if lock is None:
                    retry = True
                    continue
                try:
                    for item in entry.iterdir():
                        if PROXY_NAME.fullmatch(item.name):
                            item.unlink(missing_ok=True)
                    if not any(entry.iterdir()):
                        entry.rmdir()
                except OSError:
                    retry = True
                finally:
                    lock.unlock()
        if retry:
            self.prune_timer.start(10_000)

    def request(self, owner, source, size, ready, *, with_audio=False):
        if not self.ffmpeg or size < 2:
            return source
        # 相近的框共用一個副本。以實際像素計算，高 DPI 下也保留足夠解析度。
        side = ((size + 127) // 128) * 128
        try:
            stat = os.stat(source)
            identity = f"v1:{os.path.normcase(os.path.realpath(source))}:{stat.st_size}:{stat.st_mtime_ns}:{side}"
            if with_audio:
                identity += ":audio"
            key = hashlib.sha256(identity.encode("utf-8")).hexdigest()
            scope = self.scope_name(Path(source).parent)
            if self.retained_scopes is not None and scope not in self.retained_scopes:
                return source
            directory = self.folder / scope
            self.folder.mkdir(parents=True, exist_ok=True)
            if scope not in self.scope_locks:
                lock = self.lock_scope(scope)
                if lock is None:
                    return source
                self.scope_locks[scope] = lock
            destination = directory / f"{key}.mp4"
            if destination.is_file():
                return str(destination)
            if key in self.failed:
                return source
            directory.mkdir(exist_ok=True)
        except OSError:
            return source
        job = self.jobs.setdefault(key, (source, side, destination, with_audio, {}))
        job[4][owner] = ready
        QTimer.singleShot(0, self, self.start_next)
        return None

    def cancel(self, owner):
        for key, (_, _, _, _, waiting) in list(self.jobs.items()):
            waiting.pop(owner, None)
            if waiting:
                continue
            if key == self.active:
                self.cancelled = True
                self.process.kill()
            else:
                del self.jobs[key]

    def temporary_path(self, destination):
        return destination.with_suffix(f".{os.getpid()}.partial.mp4")

    def start_next(self):
        if self.active is not None or not self.jobs:
            return
        self.active = next(iter(self.jobs))
        self.cancelled = False
        source, side, destination, with_audio, _ = self.jobs[self.active]
        if destination.is_file():
            self.finish(0)
            return
        # 有聲副本沿用來源的第一條音軌，和最佳化影像一起播放。
        audio = ["-map", "0:a:0?", "-c:a", "aac"] if with_audio else ["-an"]
        scale = (f"scale='min(iw,{side})':'min(ih,{side})':"
                 "force_original_aspect_ratio=decrease:force_divisible_by=2")
        arguments = [
            "-nostdin", "-loglevel", "error", "-y", "-threads", "2", "-i", source,
            "-map", "0:V:0", *audio, "-sn", "-dn", "-filter_threads", "1",
            "-vf", scale, "-c:v", "libx264", "-threads", "2", "-preset", "veryfast",
            "-crf", "20", "-pix_fmt", "yuv420p", str(self.temporary_path(destination)),
        ]
        self.process.start(self.ffmpeg, arguments)

    def process_error(self, error):
        if error == QProcess.FailedToStart:
            self.finish(1)

    def finish(self, exit_code, *_):
        key, self.active = self.active, None
        if key is None:
            return
        source, _, destination, _, waiting = self.jobs[key]
        temporary = self.temporary_path(destination)
        if self.cancelled and waiting:
            try:
                temporary.unlink(missing_ok=True)
            except OSError:
                pass
            QTimer.singleShot(0, self, self.start_next)
            return
        del self.jobs[key]
        result = source
        try:
            if exit_code == 0 and temporary.is_file():
                os.replace(temporary, destination)
            if destination.is_file():
                result = str(destination)
            elif not self.cancelled:
                self.failed.add(key)
            temporary.unlink(missing_ok=True)
        except OSError:
            self.failed.add(key)
        for callback in waiting.values():
            callback(result)
        QTimer.singleShot(0, self, self.start_next)

    def shutdown(self):
        self.prune_timer.stop()
        for _, _, _, _, waiting in self.jobs.values():
            waiting.clear()
        if self.process.state() != QProcess.NotRunning:
            self.cancelled = True
            self.process.kill()
            self.process.waitForFinished(1500)
        self.active = None
        self.jobs.clear()
        for lock in self.scope_locks.values():
            lock.unlock()
        self.scope_locks.clear()
