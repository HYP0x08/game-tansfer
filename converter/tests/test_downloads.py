"""Downloads: whole files and single files out of a zip archive on a server, with everything that goes wrong."""
import errno
import fcntl
import hashlib
import http.server
import io
import os
import re
import socket
import ssl
import tempfile
import threading
import unittest
import urllib.error
import zipfile
from pathlib import Path
from unittest import mock

from gametransfer import pipeline, remotezip
from gametransfer.model import ToolError
from gametransfer.remotezip import RemoteZip, RemoteZipError

BIG = bytes(range(256)) * 4096 + b"the end"  # a little more than is read at a time
OTHER = BIG[::-1]
SUM = hashlib.sha256(BIG).hexdigest()
REST = f"bytes={len(BIG) // 2}-"  # what is asked for after a connection has broken in the middle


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
            if self.server.length:
                self.send_header("Content-Length", str(len(data)))
            self.end_headers()

    def do_GET(self):
        server = self.server
        server.requests.append(self.headers.get("Range"))
        if self.path == "/nonsense":
            self.wfile.write(b"this is no answer\r\n\r\n")
            return
        if self.path.startswith("/chunks"):  # it doesn't say how much it will send
            whole = b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n%x\r\n%s\r\n0\r\n\r\n" % (len(BIG), BIG)
            self.wfile.write(whole[:5000] if self.path.endswith("/broken") else whole)
            return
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
            start += server.shift  # not what was asked for
            self.send_response(206)
            if server.length:
                self.send_header("Content-Range", f"bytes {start}-{end - 1}/{len(data)}")
        else:
            self.send_response(200)
        body = data[start:end]
        self.send_header("Content-Length", str(len(body)))
        for name, value in ("ETag", server.mark), ("Last-Modified", server.date):
            if value:
                self.send_header(name, value)
        self.end_headers()
        if server.breaks and len(body) > 5000:  # the connection breaks in the middle, so many times
            server.breaks -= 1
            body = body[:len(body) // 2]
            if server.next:  # and meanwhile there is another file
                server.files["/file"], server.mark = server.next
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
        self.server.mark, self.server.date, self.server.next = '"1"', None, None
        self.server.shift, self.server.length = 0, True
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
        self.assertEqual(self.server.requests[1], REST)

    def test_a_server_that_cant_be_reached_for_a_while(self):
        """What has arrived isn't thrown away because of that."""
        real, answers = pipeline._open, iter([True, False, False, True])

        def sometimes(*args):
            if next(answers):
                return real(*args)
            raise RemoteZipError("It can't be reached.")
        self.server.breaks = 1
        with mock.patch("gametransfer.pipeline._open", sometimes):
            self.assertEqual(pipeline.fetch(self.base + "/file", self.tmp / "file").read_bytes(), BIG)
        self.assertEqual(self.server.requests, [None, REST])

    def test_a_server_that_has_no_mark_for_the_file(self):
        """Then nothing shows that it still is the same one, unless the checksum is known."""
        day, weak = "Sat, 26 Dec 2026 10:00:00 GMT", 'W/"1"'  # weak: the file is only about the same
        for mark, date, checksum, rest in ((None, None, None, None), (None, None, SUM, REST), (None, day, None, REST),
                                           (weak, None, None, None), (weak, day, None, REST)):
            self.server.mark, self.server.date, self.server.breaks = mark, date, 1
            self.server.requests.clear()
            self.assertEqual(pipeline.fetch(self.base + "/file", self.tmp / "file", checksum).read_bytes(), BIG)
            self.assertEqual(self.server.requests, [None, rest], (mark, date, checksum))

    def test_a_file_that_changes_meanwhile(self):
        """Without a checksum, another mark means another file."""
        for now, checksum, asked in (
                (OTHER, None, [None, REST, None]), (OTHER, hashlib.sha256(OTHER).hexdigest(), [None, REST, None]),
                (BIG, None, [None, REST, None]), (BIG, SUM, [None, REST])):
            self.server.files["/file"], self.server.mark = BIG, '"1"'
            self.server.breaks, self.server.next = 1, (now, '"2"')
            self.server.requests.clear()
            self.assertEqual(pipeline.fetch(self.base + "/file", self.tmp / "file", checksum).read_bytes(), now)
            self.assertEqual(self.server.requests, asked)

    def test_a_server_that_doesnt_say_how_much_it_sends(self):
        """GitHub, for the archives that it makes itself."""
        seen = []
        out = pipeline.fetch(self.base + "/chunks", self.tmp / "file", SUM, lambda *how_much: seen.append(how_much))
        self.assertEqual((out.read_bytes(), seen[-1]), (BIG, (len(BIG), None)))

    def test_a_full_disk(self):
        """Trying again doesn't help."""
        seen = []

        def full(done, total):
            seen.append(done)
            raise OSError(28, "No space left on device")
        for step in (lambda: pipeline.fetch(self.base + "/file", self.tmp / "file", SUM, full),
                     lambda: RemoteZip(self.base + "/zip").fetch("stored.bin", self.tmp / "x", full)):
            seen.clear()
            with self.assertRaises(OSError):
                step()
            self.assertEqual(len(seen), 1)

    def test_a_download_that_was_stopped_is_taken_up_later(self):
        """Only when the checksum is known. Without one, nothing is left."""
        def cancel(done, total):
            raise KeyboardInterrupt
        for checksum, left in ((None, 0), (SUM, 1)):
            with self.assertRaises(KeyboardInterrupt):
                pipeline.fetch(self.base + "/file", self.tmp / "file", checksum, cancel)
            self.assertEqual(len(list(self.tmp.iterdir())), left)
        self.server.requests.clear()
        self.assertEqual(pipeline.fetch(self.base + "/file", self.tmp / "file", SUM).read_bytes(), BIG)
        self.assertRegex(self.server.requests[0], r"bytes=[1-9]\d*-")
        self.assertEqual([p.name for p in self.tmp.iterdir()], ["file"])

    def test_a_part_of_something_else(self):
        """Of an older version of the engine, say, or damaged."""
        old = self.tmp / "file.part"
        old.write_bytes(b"old" * 1000)
        (self.tmp / f"file.{SUM[:16]}.part").write_bytes(b"damaged" * 1000)
        for checksum in (SUM, None):
            self.assertEqual(pipeline.fetch(self.base + "/file", self.tmp / "file", checksum).read_bytes(), BIG)
        self.assertEqual(self.server.requests, ["bytes=7000-", None, None])
        self.assertEqual(sorted(p.name for p in self.tmp.iterdir()), ["file", "file.part"])

    def test_two_conversions_that_need_the_same(self):
        """What the other one is writing isn't touched, not even when it has just finished that."""
        part, done = self.tmp / f"file.{SUM[:16]}.part", self.tmp / "file"
        with open(part, "wb") as other:
            fcntl.flock(other, fcntl.LOCK_EX)
            other.write(b"half")
            other.flush()
            self.assertEqual(pipeline.fetch(self.base + "/file", done, SUM).read_bytes(), BIG)
            self.assertEqual(part.read_bytes(), b"half")
        with mock.patch("gametransfer.pipeline.fcntl.flock", lambda *args: os.replace(part, done)):
            path, out, _keep = pipeline._part(done, SUM)
        with out:
            out.write(b"mine")
        self.assertEqual((done.read_bytes(), path.read_bytes()), (b"half", b"mine"))

    def test_a_server_that_cant_continue(self):
        self.server.breaks, self.server.ranges = 1, False
        self.assertEqual(pipeline.fetch(self.base + "/file", self.tmp / "file").read_bytes(), BIG)

    def test_an_old_part_that_is_too_long(self):
        (self.tmp / f"file.{SUM[:16]}.part").write_bytes(BIG + b"more")
        self.assertEqual(pipeline.fetch(self.base + "/file", self.tmp / "file", SUM).read_bytes(), BIG)

    def test_a_server_that_sends_another_part(self):
        remote = RemoteZip(self.base + "/zip")
        for shift, length in ((1, True), (0, False)):  # the second one doesn't say which part it is
            self.server.shift, self.server.length = shift, length
            with self.assertRaisesRegex(RemoteZipError, "another part of the file"):
                remote.fetch("stored.bin", self.tmp / "x")
            self.server.breaks = 1  # a whole file can be asked for from the beginning
            self.assertEqual(pipeline.fetch(self.base + "/file", self.tmp / "file", SUM).read_bytes(), BIG)
        with self.assertRaisesRegex(RemoteZipError, "doesn't say how big"):
            RemoteZip(self.base + "/zip")

    def test_a_wrong_checksum_leaves_nothing(self):
        for old in (b"", BIG[:1000]):
            (self.tmp / f"file.{'0' * 16}.part").write_bytes(old)
            with self.assertRaisesRegex(RemoteZipError, "checksum"):
                pipeline.fetch(self.base + "/file", self.tmp / "file", "0" * 64)
            self.assertEqual(list(self.tmp.iterdir()), [])

    def test_plain_messages(self):
        context = pipeline.Context(self.tmp / "work", {})
        for url in (self.base + "/missing", "http://127.0.0.1:1/x"):
            with self.assertRaisesRegex(ToolError, "Downloading the engine didn't work"):
                context.download(url, self.tmp / "file", message="Downloading the engine")
        self.assertFalse((self.tmp / "file").exists())
        for path, reason in (("/chunks/broken", "The connection was closed too early."),
                             ("/nonsense", ".*can't be reached.*")):
            with self.assertRaisesRegex(ToolError, f"^Downloading the engine didn't work: {reason}$"):
                context.download(self.base + path, self.tmp / "file", message="Downloading the engine")
        full = OSError(28, "No space left on device", "/x")
        with mock.patch("gametransfer.pipeline.open", side_effect=full, create=True):
            with self.assertRaisesRegex(ToolError, "^Downloading file didn't work: No space left on device$"):
                context.download(self.base + "/file", self.tmp / "file")

    def test_a_server_that_isnt_there(self):
        """Its name is enough for people: not the whole address, nor "[Errno 8] nodename nor servname provided"."""
        offline = "x.y can't be found. Is this Mac connected to the internet?"
        for error, said in ((socket.gaierror(8, "nodename nor servname provided, or not known"), offline),
                            (OSError(errno.ENETUNREACH, "Network is unreachable"), offline),
                            (OSError(errno.EHOSTUNREACH, "No route to host"), offline),
                            (ConnectionRefusedError(errno.ECONNREFUSED, "Connection refused"),
                             "x.y can't be reached: Connection refused"),
                            (socket.timeout("timed out"), "x.y can't be reached: timed out")):
            for raised in (urllib.error.URLError(error), error):
                with mock.patch("urllib.request.urlopen", side_effect=raised), \
                        self.assertRaises(RemoteZipError) as caught:
                    remotezip._open("https://x.y/releases/engine.zip?key=1")
                self.assertEqual(str(caught.exception), said)

    def test_a_python_without_certificates(self):
        """One from python.org has none until the user installs them. Servers are checked nevertheless."""
        bare = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        self.assertEqual(bare.cert_store_stats()["x509_ca"], 0)
        self.addCleanup(remotezip._trusted.cache_clear)
        remotezip._trusted.cache_clear()
        with mock.patch("ssl.create_default_context", return_value=bare):
            with mock.patch("urllib.request.urlopen") as opened:
                remotezip._open("https://127.0.0.1/")
        self.assertIs(opened.call_args[1]["context"], bare)
        self.assertGreater(bare.cert_store_stats()["x509_ca"], 0)
        self.assertEqual((bare.verify_mode, bare.check_hostname), (ssl.CERT_REQUIRED, True))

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
        at = data.index(b"packed.bin") + 40
        data[at:at + 8] = b"\xff" * 8
        data[0] ^= 255
        self.server.files["/zip"] = bytes(data)
        remote = RemoteZip(self.base + "/zip")
        with self.assertRaisesRegex(RemoteZipError, r"^packed.bin arrived damaged \(wrong size or checksum\). Try"):
            remote.fetch("packed.bin", self.tmp / "x")
        with self.assertRaisesRegex(RemoteZipError, "^The archive is damaged at small.txt.$"):
            remote.fetch("small.txt", self.tmp / "x")
        self.assertEqual(list(self.tmp.iterdir()), [])
        self.server.files["/zip"] += b"more"
        with self.assertRaisesRegex(RemoteZipError, "or the file there has changed"):
            remote.fetch("stored.bin", self.tmp / "x")
        for changes in {6: b"\x99"}, {8: b"\0\x08", 46: b"\xff"}:  # needs a newer version; a name that isn't UTF-8
            bad = bytearray(archive())
            entry = bad.index(b"PK\1\2")
            for at, value in changes.items():
                bad[entry + at:entry + at + len(value)] = value
            self.server.files["/zip"] = bytes(bad)
            with self.assertRaisesRegex(RemoteZipError, "is not a readable zip archive"):
                RemoteZip(self.base + "/zip")

    def test_a_connection_that_breaks_while_the_archive_is_read(self):
        remote = RemoteZip(self.base + "/zip")
        for how in ({"side_effect": http.client.IncompleteRead(b"")}, {"return_value": b""},
                    {"side_effect": ConnectionResetError(54, "Connection reset by peer")}):
            with mock.patch("http.client.HTTPResponse.read", **how):
                for step in (lambda: RemoteZip(self.base + "/zip"), lambda: remote.fetch("stored.bin", self.tmp / "x")):
                    with self.assertRaisesRegex(RemoteZipError, "^The connection was closed too early.$"):
                        step()

    def test_another_conversion_gets_the_same_file(self):
        other = self.tmp / "x.part"
        other.write_text("half")
        RemoteZip(self.base + "/zip").fetch("stored.bin", self.tmp / "x")
        self.assertEqual((other.read_text(), (self.tmp / "x").read_bytes()), ("half", BIG))

    def test_no_archive(self):
        with self.assertRaisesRegex(RemoteZipError, "is not a readable zip archive"):
            RemoteZip(self.base + "/file")
        self.server.ranges = False
        with self.assertRaisesRegex(RemoteZipError, "only whole files"):
            RemoteZip(self.base + "/zip")


if __name__ == "__main__":
    unittest.main()
