"""Downloads: whole files and single files out of a zip archive on a server, with everything that goes wrong."""
import hashlib
import http.server
import io
import os
import re
import tempfile
import threading
import unittest
import zipfile
from pathlib import Path
from unittest import mock

from gametransfer import pipeline
from gametransfer.model import ToolError
from gametransfer.remotezip import RemoteZip, RemoteZipError

BIG = bytes(range(256)) * 4096  # 1 MB


def archive():
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as z:
        z.writestr("small.txt", "hello")
        z.writestr("stored.bin", BIG, zipfile.ZIP_STORED)
        z.writestr("packed.bin", BIG, zipfile.ZIP_DEFLATED)
        z.writestr("folder/bz.bin", BIG, zipfile.ZIP_BZIP2)
    return out.getvalue()


class Handler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def data(self):
        """The file that is asked for; None when the answer was sent already."""
        path, _, ticket = self.path.partition("?")
        if path == "/moved":
            self.send_response(302)
            self.send_header("Location", "/file")
            self.end_headers()
        elif path == "/signed":  # leads to a link that works three times
            self.server.tickets += 1
            self.server.uses = 0
            self.send_response(302)
            self.send_header("Location", f"/zip?{self.server.tickets}")
            self.end_headers()
        elif path not in self.server.files:
            self.send_error(404)
        elif ticket and (int(ticket) != self.server.tickets or self.server.uses >= 3):
            self.send_error(403)
        else:
            self.server.uses += 1
            return self.server.files[path]
        return None

    def do_HEAD(self):
        data = self.data()
        if data is not None:
            self.send_response(200)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()

    def do_GET(self):
        server = self.server
        server.requests.append(self.headers.get("Range"))
        data = self.data()
        if data is None:
            return
        wanted = re.match(r"bytes=(\d*)-(\d*)$", self.headers.get("Range") or "")
        start, end = 0, len(data)
        if wanted and server.ranges:
            if wanted.group(1):
                start, end = int(wanted.group(1)), min(int(wanted.group(2) or end) + 1, end)
            else:
                start = max(0, len(data) - int(wanted.group(2)))
            if start >= len(data):
                self.send_error(416)
                return
            self.send_response(206)
            self.send_header("Content-Range", f"bytes {start}-{end - 1}/{len(data)}")
        else:
            self.send_response(200)
        body = data[start:end]
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if server.breaks and len(body) > 5000:  # the connection breaks in the middle, so many times
            server.breaks -= 1
            body = body[:len(body) // 2]
        try:
            self.wfile.write(body)
        except OSError:
            pass


class DownloadTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.files, self.server.ranges = {"/file": BIG, "/zip": archive()}, True
        self.server.breaks, self.server.requests, self.server.tickets, self.server.uses = 0, [], 0, 0
        threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.base = f"http://127.0.0.1:{self.server.server_port}"
        for patch in (mock.patch("time.sleep"), mock.patch.dict(os.environ, {"no_proxy": "*"})):
            patch.start()
            self.addCleanup(patch.stop)

    # ---- whole files
    def test_a_file(self):
        seen = []
        out = pipeline.fetch(self.base + "/moved", self.tmp / "new/file", hashlib.sha256(BIG).hexdigest(),
                             lambda done, total: seen.append((done, total)))
        self.assertEqual((out.read_bytes(), seen[-1]), (BIG, (len(BIG), len(BIG))))
        self.assertEqual([p.name for p in out.parent.iterdir()], ["file"])

    def test_a_broken_connection_is_taken_up_again(self):
        self.server.breaks = 3
        self.assertEqual(pipeline.fetch(self.base + "/file", self.tmp / "file").read_bytes(), BIG)
        self.assertEqual(self.server.requests[1], f"bytes={len(BIG) // 2}-")

    def test_a_server_that_cant_continue(self):
        self.server.breaks, self.server.ranges = 1, False
        self.assertEqual(pipeline.fetch(self.base + "/file", self.tmp / "file").read_bytes(), BIG)

    def test_an_old_part_that_is_too_long(self):
        (self.tmp / "file.part").write_bytes(BIG + b"more")
        self.assertEqual(pipeline.fetch(self.base + "/file", self.tmp / "file").read_bytes(), BIG)

    def test_a_wrong_checksum_leaves_nothing(self):
        with self.assertRaisesRegex(RemoteZipError, "checksum"):
            pipeline.fetch(self.base + "/file", self.tmp / "file", "0" * 64)
        self.assertEqual(list(self.tmp.iterdir()), [])

    def test_plain_messages(self):
        context = pipeline.Context(self.tmp / "work", {})
        for url in (self.base + "/missing", "http://127.0.0.1:1/x"):
            with self.assertRaisesRegex(ToolError, "Downloading the engine didn't work"):
                context.download(url, self.tmp / "file", message="Downloading the engine")
        self.assertFalse((self.tmp / "file").exists())

    # ---- one file of an archive
    def test_files_out_of_an_archive(self):
        remote = RemoteZip(self.base + "/zip")
        self.assertIn("folder/bz.bin", remote.members)
        for name in ("stored.bin", "packed.bin"):
            self.server.breaks = 2
            out = self.tmp / "a/b" / name
            remote.fetch(name, out)
            self.assertEqual(out.read_bytes(), BIG, name)
        self.assertEqual(sorted(p.name for p in (self.tmp / "a/b").iterdir()), ["packed.bin", "stored.bin"])
        with self.assertRaisesRegex(RemoteZipError, "isn't supported"):
            remote.fetch("folder/bz.bin", self.tmp / "x")

    def test_a_link_that_is_valid_for_a_while_only(self):
        remote = RemoteZip(self.base + "/signed")
        for i in range(4):
            remote.fetch("stored.bin", self.tmp / "x")
        self.assertEqual((self.tmp / "x").read_bytes(), BIG)
        self.assertGreater(self.server.tickets, 1)

    def test_an_archive_that_is_damaged(self):
        data = bytearray(self.server.files["/zip"])
        at = data.index(b"stored.bin") + 5000
        data[at] ^= 255
        self.server.files["/zip"] = bytes(data)
        with self.assertRaisesRegex(RemoteZipError, "damaged"):
            RemoteZip(self.base + "/zip").fetch("stored.bin", self.tmp / "x")
        self.assertEqual(list(self.tmp.iterdir()), [])

    def test_no_archive(self):
        with self.assertRaises(RemoteZipError):
            RemoteZip(self.base + "/file")
        self.server.ranges = False
        with self.assertRaises(RemoteZipError):
            RemoteZip(self.base + "/zip")


if __name__ == "__main__":
    unittest.main()
