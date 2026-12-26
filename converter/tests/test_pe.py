"""Reading Windows programs, icons and Mac programs."""
import struct
import subprocess
import tempfile
import unittest
from pathlib import Path

from gametransfer import icons, macho, pe

import fixtures


class WindowsProgramTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)

    def write(self, data, name="Game.exe"):
        path = self.tmp / name
        path.write_bytes(data)
        return path

    def test_everything_in_one_program(self):
        texts = {"CompanyName": "Someone", "ProductName": "なつ", "FileVersion": "1.2.0.0"}
        data = fixtures.exe(imports=["KERNEL32.dll", "steam_api64.dll"], version=texts, sections=[("pck", b"GDPC" * 9)],
                            icons=[(16, 32, fixtures.dib(16, 32)), (0, 32, fixtures.png(256))], appended=b"APPENDED")
        with pe.PE(self.write(data)) as program:
            self.assertEqual(program.machine, "x64")
            self.assertEqual(program.imports(), {"kernel32.dll", "steam_api64.dll"})
            self.assertEqual(program.version(), texts)
            self.assertTrue(program.has_section("pck"))
            self.assertEqual(program.data[program.end:], b"APPENDED")
            self.assertEqual(sorted(icons.ico_images(program.icon())), [16, 256])

    def test_32_bit(self):
        with pe.PE(self.write(fixtures.exe(machine=0x14C, version={"ProductName": "Old"}))) as program:
            self.assertEqual((program.machine, program.version()), ("x86", {"ProductName": "Old"}))
            self.assertIsNone(program.icon())

    def test_things_that_are_no_program(self):
        for data in (b"", b"MZ", b"hello" * 50, b"MZ" + bytes(200), fixtures.exe()[:100]):
            self.assertIsNone(pe.opened(self.write(data)), data[:10])
        self.assertIsNone(pe.opened(self.tmp / "missing.exe"))

    def test_damaged_programs_never_raise(self):
        whole = fixtures.exe(imports=["a.dll"], version={"ProductName": "x"}, icons=[(16, 24, fixtures.dib(16, 24))])
        for cut in range(64, len(whole), 37):
            program = pe.opened(self.write(whole[:cut]))
            if program:
                with program:
                    program.imports(), program.version(), program.icon()
        for at in range(64, len(whole), 11):  # and with wrong numbers in it
            broken = bytearray(whole)
            broken[at:at + 4] = b"\xff\xff\xff\x7f"
            program = pe.opened(self.write(bytes(broken)))
            if program:
                with program:
                    program.imports(), program.version(), program.icon()

    def test_bitmaps(self):
        for bits in (1, 4, 8, 24, 32):
            width, height, rgba = icons.bitmap(fixtures.dib(32, bits))
            self.assertEqual((width, height, rgba[:4]), (32, 32, bytes((10, 200, 30, 255))), bits)
            self.assertEqual(rgba[-1], 0, bits)  # the transparent row

    def test_a_mac_icon(self):
        path = self.write(fixtures.exe(icons=[(32, 8, fixtures.dib(32, 8)), (0, 32, fixtures.png(256))]))
        made = icons.from_file(path)
        self.assertEqual((made[:4], struct.unpack(">I", made[4:8])[0]), (b"icns", len(made)))
        out = self.write(made, "a.icns")
        done = subprocess.run(["/usr/bin/sips", "-g", "pixelWidth", str(out)], capture_output=True, text=True)
        self.assertIn("pixelWidth", done.stdout)

    def test_no_icon(self):
        self.assertIsNone(icons.from_file(self.write(fixtures.exe())))
        self.assertIsNone(icons.from_file(self.write(b"nonsense", "x.png")))
        self.assertIsNone(icons.from_file(self.tmp / "missing.ico"))


class MacProgramTests(unittest.TestCase):
    def test_a_universal_program(self):
        parts = macho.slices("/usr/bin/true")
        self.assertIn("x86_64", parts)
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "true"
            self.assertTrue(macho.take("/usr/bin/true", out, "x86_64"))
            self.assertEqual(list(macho.slices(out)), ["x86_64"])
            self.assertFalse(macho.take("/usr/bin/true", out, "ppc"))
        self.assertRegex(macho.minimum_macos("/usr/bin/true"), r"^\d+\.\d+$")

    def test_no_program(self):
        self.assertEqual(macho.slices("/etc/hosts"), {})
        self.assertIsNone(macho.minimum_macos("/etc/hosts"))


if __name__ == "__main__":
    unittest.main()
