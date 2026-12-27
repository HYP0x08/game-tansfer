"""What a backend can use while it works: progress, notes, downloads (Context in docs/architecture.md)."""
import fcntl
import hashlib
import os
import time
from pathlib import Path

from .language import translate
from .model import ToolError, reason
from .paths import runtimes_dir
from .remotezip import CHUNK, RemoteZipError, WrongPart, _mark, _open, _read, _whole_size


def sha256(path):
    digest = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(CHUNK), b""):
            digest.update(chunk)
    return digest.hexdigest()


def fetch(url, dst, checksum=None, progress=None, retries=4):
    """Download url to the file dst. progress(done, total or None). Raises RemoteZipError or OSError.

    A connection that breaks is taken up where it stopped, but only when it is certain to be the same file: because the
    checksum will show it, or because the server still has the same mark for it (ETag). With a checksum even a later
    call does that, so what has arrived stays in dst.<checksum>.part when this one fails or is cancelled."""
    dst = Path(dst)
    dst.parent.mkdir(parents=True, exist_ok=True)
    part, out, keep = _part(dst, checksum)
    with out:
        done, mark, pieces = out.tell(), None, False
        try:
            while True:
                try:
                    with _open(url, {"Range": f"bytes={done}-"} if done else None) as answer:
                        if answer.status == 206:
                            total, pieces = _whole_size(answer, done, mark=mark), True
                        else:  # all of it
                            length = answer.headers.get("Content-Length") or ""
                            done, total, pieces = 0, int(length) if length.isdigit() else None, False
                        mark = None if checksum else _mark(answer)
                        _cut(out, done)
                        for data in iter(lambda: _read(answer, CHUNK), b""):
                            out.write(data)
                            done += len(data)
                            if progress:
                                progress(done, total)
                    if total is not None and done != total:
                        raise RemoteZipError("The connection was closed too early.")
                except (RemoteZipError, OSError) as exc:
                    if not retries or getattr(exc, "errno", None) == 28:  # 28: the disk is full
                        raise
                    if isinstance(exc, WrongPart) or not (checksum or mark):
                        done = 0
                    retries -= 1
                    time.sleep(1)
                    continue
                out.flush()
                if not checksum or sha256(part) == checksum:
                    os.replace(part, dst)
                    return dst
                _cut(out, 0)
                if not pieces:
                    raise RemoteZipError(f"{url} arrived damaged, or the file there has changed (wrong checksum).")
                done = 0  # the pieces weren't of the same file
        finally:
            if part.exists() and not (keep and out.tell()):
                part.unlink()


def _part(dst, checksum):
    """(path, open file, whether to keep it) for what arrives. With a checksum it is what an earlier call has left,
    unless another conversion is just writing to that."""
    if checksum:
        path = Path(f"{dst}.{checksum[:16]}.part")
        out = open(path, "ab")
        try:
            fcntl.flock(out, fcntl.LOCK_EX | fcntl.LOCK_NB)
            if _is_open(path, out):  # else the other one has finished it since it was opened here
                return path, out, True
        except OSError:
            pass
        out.close()
    path = Path(f"{dst}.{os.getpid()}.part")
    return path, open(path, "wb"), False


def _is_open(path, out):
    try:
        return os.path.samestat(os.stat(path), os.fstat(out.fileno()))
    except FileNotFoundError:
        return False


def _cut(out, size):
    out.seek(size)
    out.truncate()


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
            self.log(translate(self._message))
        self._last = (self._message, progress)
        self._emit({"event": "stage", "stage": self._step, "message": self._message, "progress": round(progress, 3)})

    def log(self, text):
        self._log(f"[{self._step}] {text}")

    def warn(self, text):
        if text not in self.warnings:
            self.warnings.append(text)
            self.log(translate(f"Warning: {text}"))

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
            raise ToolError(f"{message} didn't work: {reason(exc)}") from None
