"""Take one file out of a zip archive on a web server, without downloading the archive.

Godot's export templates come as one archive of up to 1.4 GB for all platforms; the Mac part is about 0.1 GB of it. A
zip file's directory is at its end, so with HTTP range requests a few KB show where each member is, and one more request
gets just that member. Its length and CRC-32 are checked against the directory.
"""
import errno
import functools
import http.client
import io
import os
import re
import socket
import ssl
import struct
import urllib.error
import urllib.parse
import urllib.request
import zipfile
import zlib

AGENT = "game-transfer"
CHUNK = 1 << 20
CERTIFICATES = "/etc/ssl/cert.pem"  # macOS's own list of the authorities that vouch for web servers
OFFLINE = (errno.ENETDOWN, errno.ENETUNREACH, errno.EHOSTDOWN, errno.EHOSTUNREACH)


class RemoteZipError(Exception):
    """The archive can't be read this way (message is meant for the user)."""


class WrongPart(RemoteZipError):
    """The server doesn't have the part of the file that was asked for."""


@functools.lru_cache(maxsize=None)
def _trusted():
    """What a server's certificate is checked with. A Python from python.org has no authorities of its own."""
    context = ssl.create_default_context()
    if not context.cert_store_stats()["x509_ca"] and os.path.isfile(CERTIFICATES):
        context.load_verify_locations(CERTIFICATES)
    return context


def _open(url, headers=None, method="GET", timeout=60):
    request = urllib.request.Request(url, headers={"User-Agent": AGENT, **(headers or {})}, method=method)
    try:
        return urllib.request.urlopen(request, timeout=timeout, context=_trusted())
    except urllib.error.HTTPError as exc:
        exc.close()
        kind = WrongPart if exc.code == 416 else RemoteZipError
        raise kind(f"The server answered {exc.code} for {url}") from None
    except (urllib.error.URLError, http.client.HTTPException, OSError) as exc:
        host, why = urllib.parse.urlsplit(url).netloc, getattr(exc, "reason", exc)
        if isinstance(why, socket.gaierror) or getattr(why, "errno", None) in OFFLINE:
            raise RemoteZipError(f"{host} can't be found. Is this Mac connected to the internet?") from None
        raise RemoteZipError(f"{host} can't be reached: {getattr(why, 'strerror', None) or why}") from None


def _read(answer, size):
    """The next bytes of an answer; none at its end."""
    try:
        return answer.read(size)
    except (http.client.HTTPException, OSError):
        raise RemoteZipError("The connection was closed too early.") from None


def _mark(answer):
    """What a server gives to tell this version of a file from others, if it does."""
    mark = answer.headers.get("ETag")
    return mark if mark and not mark.startswith("W/") else answer.headers.get("Last-Modified")


def _whole_size(answer, start, size=None, mark=None):
    """The size of the whole file, from an answer with the part of it that begins at `start`. size, mark: what the file
    had until now."""
    said = re.match(r"bytes (\d+)-\d+/(\d+)$", answer.headers.get("Content-Range") or "")
    if not said or int(said.group(1)) != start or size and int(said.group(2)) != size or mark and _mark(answer) != mark:
        raise WrongPart("The server sent another part of the file than the one that was asked for, or the file there "
                        "has changed.")
    return int(said.group(2))


class _Ranges(io.RawIOBase):
    """The archive as a seekable file: every read is one range request (wrap it in a BufferedReader)."""

    def __init__(self, url):
        self.start, self.position = url, 0
        self._find()

    def _find(self):
        with _open(self.start, method="HEAD") as answer:
            self.url, self.size = answer.geturl(), int(answer.headers.get("Content-Length") or 0)
        if not self.size:
            raise RemoteZipError(f"The server doesn't say how big {self.start} is.")

    def seekable(self):
        return True

    def readable(self):
        return True

    def tell(self):
        return self.position

    def seek(self, offset, whence=os.SEEK_SET):
        self.position = {os.SEEK_SET: 0, os.SEEK_CUR: self.position, os.SEEK_END: self.size}[whence] + offset
        return self.position

    def readinto(self, buffer):
        if self.position >= self.size or not len(buffer):
            return 0
        with self.request(self.position, min(self.position + len(buffer), self.size)) as answer:
            data = _read(answer, len(buffer))
        if not data:
            raise RemoteZipError("The connection was closed too early.")
        buffer[:len(data)] = data
        self.position += len(data)
        return len(data)

    def request(self, start, end):
        """The answer for bytes start..end-1."""
        wanted = {"Range": f"bytes={start}-{end - 1}"}
        try:
            answer = _open(self.url, wanted)
        except RemoteZipError:
            self._find()  # GitHub leads to a signed link that is valid for a while only: ask for a new one
            answer = _open(self.url, wanted)
        try:
            if answer.status != 206:
                raise RemoteZipError("The server sends only whole files, not parts of them.")
            _whole_size(answer, start, self.size)
        except RemoteZipError:
            answer.close()
            raise
        return answer


class RemoteZip:
    def __init__(self, url):
        self.source = _Ranges(url)
        try:
            with zipfile.ZipFile(io.BufferedReader(self.source, 1 << 16)) as archive:
                self.members = {info.filename: info for info in archive.infolist()}
        except (zipfile.BadZipFile, struct.error, ValueError, NotImplementedError) as exc:
            raise RemoteZipError(f"{url} is not a readable zip archive: {exc}") from None

    def fetch(self, name, dst, progress=None, retries=4):
        """Write member `name` to the file dst (through a file of this process next to it, as another conversion may be
        getting the same). progress(done, total) counts downloaded bytes. A connection that breaks is taken up where it
        stopped."""
        info, damaged = self.members[name], f"{name} arrived damaged (wrong size or checksum). Try again."
        if info.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
            raise RemoteZipError(f"{name} is packed in a way that isn't supported ({info.compress_type}).")
        with self.source.request(info.header_offset, info.header_offset + 30) as answer:
            header = _read(answer, 30)
        if len(header) < 30:
            raise RemoteZipError("The connection was closed too early.")
        if header[:4] != b"PK\3\4":
            raise RemoteZipError(f"The archive is damaged at {name}.")
        name_length, extra_length = struct.unpack_from("<HH", header, 26)  # may differ from the directory's
        start = info.header_offset + 30 + name_length + extra_length
        unpack = zlib.decompressobj(-15) if info.compress_type == zipfile.ZIP_DEFLATED else None
        done = written = crc = 0
        part = f"{dst}.{os.getpid()}.part"
        os.makedirs(os.path.dirname(part) or ".", exist_ok=True)
        try:
            with open(part, "wb") as out:
                while done < info.compress_size:
                    try:
                        with self.source.request(start + done, start + info.compress_size) as answer:
                            while done < info.compress_size:
                                data = _read(answer, min(CHUNK, info.compress_size - done))
                                if not data:
                                    raise RemoteZipError("The connection was closed too early.")
                                done += len(data)
                                data = unpack.decompress(data) if unpack else data
                                out.write(data)
                                written, crc = written + len(data), zlib.crc32(data, crc)
                                if progress:
                                    progress(done, info.compress_size)
                    except (RemoteZipError, OSError) as exc:
                        if isinstance(exc, OSError) and exc.errno == 28 or not retries:  # 28: the disk is full
                            raise
                        retries -= 1
                if unpack:
                    data = unpack.flush()
                    out.write(data)
                    written, crc = written + len(data), zlib.crc32(data, crc)
            if written != info.file_size or crc != info.CRC:
                raise RemoteZipError(damaged)
            os.replace(part, dst)
        except zlib.error:
            raise RemoteZipError(damaged) from None
        finally:
            if os.path.exists(part):
                os.unlink(part)
        return dst
