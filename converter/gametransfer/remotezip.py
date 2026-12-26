"""Take one file out of a zip archive on a web server, without downloading the archive.

Godot's export templates come as one archive of up to 1.4 GB for all platforms; the Mac part is about 0.1 GB of it. A
zip file's directory is at its end, so with HTTP range requests a few KB show where each member is, and one more request
gets just that member. Its length and CRC-32 are checked against the directory.
"""
import io
import os
import struct
import urllib.error
import urllib.request
import zipfile
import zlib

AGENT = "game-transfer"
CHUNK = 1 << 20


class RemoteZipError(Exception):
    """The archive can't be read this way (message is meant for the user)."""


def _open(url, headers=None, method="GET", timeout=60):
    request = urllib.request.Request(url, headers={"User-Agent": AGENT, **(headers or {})}, method=method)
    try:
        return urllib.request.urlopen(request, timeout=timeout)
    except urllib.error.HTTPError as exc:
        exc.close()
        raise RemoteZipError(f"The server answered {exc.code} for {url}") from None
    except (urllib.error.URLError, OSError) as exc:
        raise RemoteZipError(f"{url} can't be reached: {getattr(exc, 'reason', exc)}") from None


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
            data = answer.read(len(buffer))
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
        if answer.status != 206:
            answer.close()
            raise RemoteZipError("The server sends only whole files, not parts of them.")
        return answer


class RemoteZip:
    def __init__(self, url):
        self.source = _Ranges(url)
        try:
            with zipfile.ZipFile(io.BufferedReader(self.source, 1 << 16)) as archive:
                self.members = {info.filename: info for info in archive.infolist()}
        except (zipfile.BadZipFile, struct.error) as exc:
            raise RemoteZipError(f"{url} is not a readable zip archive: {exc}") from None

    def fetch(self, name, dst, progress=None, retries=4):
        """Write member `name` to the file dst (through dst.part). progress(done, total) counts downloaded bytes.
        A connection that breaks is taken up where it stopped."""
        info = self.members[name]
        if info.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
            raise RemoteZipError(f"{name} is packed in a way that isn't supported ({info.compress_type}).")
        with self.source.request(info.header_offset, info.header_offset + 30) as answer:
            header = answer.read(30)
        if len(header) < 30 or header[:4] != b"PK\3\4":
            raise RemoteZipError(f"The archive is damaged at {name}.")
        name_length, extra_length = struct.unpack_from("<HH", header, 26)  # may differ from the directory's
        start = info.header_offset + 30 + name_length + extra_length
        unpack = zlib.decompressobj(-15) if info.compress_type == zipfile.ZIP_DEFLATED else None
        done = written = crc = 0
        part = f"{dst}.part"
        os.makedirs(os.path.dirname(part) or ".", exist_ok=True)
        try:
            with open(part, "wb") as out:
                while done < info.compress_size:
                    try:
                        with self.source.request(start + done, start + info.compress_size) as answer:
                            while done < info.compress_size:
                                data = answer.read(min(CHUNK, info.compress_size - done))
                                if not data:
                                    raise RemoteZipError("the connection was closed too early")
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
                raise RemoteZipError(f"{name} arrived damaged (wrong size or checksum). Try again.")
            os.replace(part, dst)
        finally:
            if os.path.exists(part):
                os.unlink(part)
        return dst
