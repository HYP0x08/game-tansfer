"""What a backend can use while it works: progress, notes, downloads (Context in docs/architecture.md)."""
import hashlib
import os
import time
from pathlib import Path

from .model import ToolError
from .paths import runtimes_dir
from .remotezip import CHUNK, RemoteZipError, _open


def sha256(path):
    digest = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(CHUNK), b""):
            digest.update(chunk)
    return digest.hexdigest()


def fetch(url, dst, checksum=None, progress=None, retries=4):
    """Download url to the file dst (through dst.part, which a later try takes up again when the server allows it).
    progress(done, total or None). Raises RemoteZipError or OSError."""
    dst, part = Path(dst), Path(f"{dst}.part")
    dst.parent.mkdir(parents=True, exist_ok=True)
    while True:
        done = part.stat().st_size if part.exists() else 0
        try:
            with _open(url, {"Range": f"bytes={done}-"} if done else None) as answer:
                if answer.status != 206:
                    done = 0  # the server starts from the beginning
                length = answer.headers.get("Content-Length")
                total = done + int(length) if length else None
                with open(part, "ab" if done else "wb") as out:
                    while True:
                        data = answer.read(CHUNK)
                        if not data:
                            break
                        out.write(data)
                        done += len(data)
                        if progress:
                            progress(done, total)
            if total is None or done == total:
                break
            raise RemoteZipError("The connection was closed too early.")
        except (RemoteZipError, OSError) as exc:
            if "answered 416" in str(exc):  # nothing left to send, or a part of something else
                part.unlink()
            if not retries or getattr(exc, "errno", None) == 28:  # 28: the disk is full
                raise
            retries -= 1
            time.sleep(1)
    if checksum and sha256(part) != checksum:
        part.unlink()
        raise RemoteZipError(f"{url} arrived damaged, or the file there has changed (wrong checksum).")
    os.replace(part, dst)
    return dst


class Context:
    """One conversion or start. emit(event) receives the --progress-json events."""

    def __init__(self, work, config=None, emit=None, log=None, runtimes=None):
        self.work = Path(work)
        self.config = config if config is not None else {}
        self.runtimes = Path(runtimes) if runtimes else runtimes_dir()
        self.warnings = []
        self._emit, self._log = emit or (lambda event: None), log or (lambda text: None)
        self._step, self._from, self._to, self._message, self._last = "tools", 0.0, 1.0, "", (None, -1.0)

    def step(self, name, start, end, message):
        """The pipeline's: the next step, and its share of the progress bar."""
        self._step, self._from, self._to = name, start, end
        self.stage(message, 0)

    def stage(self, message=None, fraction=0.0):
        """What is happening now, and how much of this step is done (0 to 1)."""
        self._message = message or self._message
        progress = self._from + (self._to - self._from) * min(max(fraction, 0.0), 1.0)
        text, last = self._last
        if self._message == text and progress - last < 0.004:
            return
        if self._message != text:
            self.log(self._message)
        self._last = (self._message, progress)
        self._emit({"event": "stage", "stage": self._step, "message": self._message, "progress": round(progress, 3)})

    def log(self, text):
        self._log(f"[{self._step}] {text}")

    def warn(self, text):
        if text not in self.warnings:
            self.warnings.append(text)
            self.log("Warning: " + text)

    def progress(self, message):
        """A progress(done, total) function for downloads: "<message> (12 of 184 MB)"."""
        def report(done, total):
            if total:
                self.stage(f"{message} ({total / 1e6:,.0f} MB)", done / total)
        return report

    def download(self, url, dst, sha256=None, message=None):
        """Download url to the file dst, checked. Raises ToolError with a plain message."""
        message = message or f"Downloading {Path(dst).name}"
        self.stage(message, 0)
        try:
            return fetch(url, dst, sha256, self.progress(message))
        except (RemoteZipError, OSError) as exc:
            raise ToolError(f"{message} didn't work: {exc}") from None
