"""Per-page scratch space. Only known files under a locked, marked UUID are reclaimed."""

import logging
import msvcrt
import re
import stat
import time
import uuid
from contextlib import contextmanager

from PIL import Image

FILES = {"stage1_input.png", "stage1_crop.png", "stage2_crop.png"}


def ordinary(path):
    return not path.lstat().st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT


def parent(root):
    for name in ("cache", "tasks"):
        root = root / name
        root.mkdir(exist_ok=True)
        if not ordinary(root):
            raise OSError("不允许重解析点 " + str(root))
    return root


def lock(fp):
    fp.seek(0)
    msvcrt.locking(fp.fileno(), msvcrt.LK_NBLCK, 1)


def marker(path):
    return ("ScanImageCrop/2.1/" + path.name).encode()


def clean(path, fp):
    try:
        if not ordinary(path) or any(
            f.name not in FILES | {"owner.lock"} or not ordinary(f) or not f.is_file()
            for f in path.iterdir()
        ):
            return False
        for name in FILES:
            (path / name).unlink(missing_ok=True)
    finally:
        fp.close()
    (path / "owner.lock").unlink()
    path.rmdir()
    return True


def recover_tasks(root):
    for path in parent(root).iterdir():
        try:
            if not re.fullmatch("[0-9a-f]{32}", path.name) or not ordinary(path) or not path.is_dir():
                continue
            owner = path / "owner.lock"
            if not ordinary(owner) or not owner.is_file() or owner.stat().st_nlink != 1:
                continue
            with owner.open("r+b") as fp:
                lock(fp)
                if fp.read(128) == marker(path):
                    clean(path, fp)
        except OSError:
            continue


class TaskCache:
    def __init__(self, root):
        self.root = root
        self.path = None
        self.status = "SKIPPED"
        self.cleanup_ms = 0

    def __enter__(self):
        self.path = parent(self.root) / uuid.uuid4().hex
        self.path.mkdir()
        try:
            self.fp = (self.path / "owner.lock").open("x+b")
            lock(self.fp)
            self.fp.write(marker(self.path))
            self.fp.flush()
        except OSError:
            if hasattr(self, "fp"):
                self.fp.close()
                (self.path / "owner.lock").unlink(missing_ok=True)
            self.path.rmdir()
            raise
        return self

    def save(self, name, image):
        if name not in FILES:
            raise ValueError(name)
        image.info.clear()
        with (self.path / name).open("xb") as fp:
            image.save(fp, "PNG", compress_level=1)

    @contextmanager
    def read(self, name):
        with Image.open(self.path / name) as im:
            im.load()
            yield im

    def __exit__(self, *args):
        start = time.monotonic()
        try:
            self.cleanup()
        finally:
            self.cleanup_ms = round((time.monotonic() - start) * 1000)

    def cleanup(self):
        self.status = "CACHE_CLEANUP_PENDING"
        for delay in (0, 0.05, 0.2):
            try:
                if delay:
                    time.sleep(delay)
                    owner = self.path / "owner.lock"
                    if not ordinary(self.path) or not ordinary(owner):
                        break
                    self.fp = owner.open("r+b")
                    lock(self.fp)
                    if self.fp.read(128) != marker(self.path):
                        self.fp.close()
                        break
                if clean(self.path, self.fp):
                    self.status = "CLEANED"
                    return
                break
            except OSError:
                self.fp.close()
        logging.getLogger(__name__).warning("CACHE_CLEANUP_PENDING %s", self.path.name)
