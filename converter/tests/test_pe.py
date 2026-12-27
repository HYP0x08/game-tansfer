"""Reading Windows programs, icons and Mac programs."""
import struct
import subprocess
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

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

    def test_images_that_claim_too_many_colours(self):
        """A damaged one can say billions, and going through them would take hours."""
        image = bytearray(fixtures.dib(32, 8))
        image[40 + 255 * 4:] = bytes((30, 200, 10, 0)) + b"\xff" * 32 * 32 + bytes(4 * 32)  # drawn in the last of the 256
        for colours in (1000, 0xFFFFFFFF):
            struct.pack_into("<I", image, 32, colours)
            self.assertEqual(icons.bitmap(bytes(image))[2][:4], bytes((10, 200, 30, 255)), colours)

    def test_icons_that_claim_too_many_images(self):
        image, head = fixtures.png(16), struct.pack("<HHH", 0, 1, 5000)
        entry = struct.pack("<BBBBHHI", 16, 16, 0, 0, 1, 32, len(image))
        with mock.patch("gametransfer.icons.png_size", wraps=icons.png_size) as looked:
            found = icons.ico_images(head + (entry + struct.pack("<I", 80006)) * 5000 + image)
        self.assertEqual((sorted(found), looked.call_count), ([16], 1))
        group = head + (entry + struct.pack("<H", 1)) * 5000
        program = pe.PE(self.write(fixtures.exe()))
        with program, mock.patch.object(program, "resources", {pe.RT_GROUP_ICON: [(1, group)],
                                                               pe.RT_ICON: [(1, image)]}.get):
            self.assertLess(len(program.icon()), 101 * (len(image) + 16))

    def test_an_icon_file_that_is_cut_off(self):
        whole = struct.pack("<HHH", 0, 1, 1) + struct.pack("<BBBBHHII", 16, 16, 0, 0, 1, 32, 99, 22) + fixtures.png(16)
        for length in range(30):
            self.assertIsNone(icons.from_file(self.write(whole[:length], "a.ico")), length)

    def test_a_version_text_that_is_made_to_take_long(self):
        """Names without an end: twice the size took four times as long, minutes for 64 KB."""
        names = {f"Name{i}": "text " * 20 for i in range(200)}
        with pe.PE(self.write(fixtures.exe(version=names))) as program:
            self.assertEqual(program.version(), {name: text.strip() for name, text in names.items()})
        started = time.monotonic()
        block = struct.pack("<HHH", 0, 0, 0) + "V\0".encode("utf-16-le")
        with pe.PE(self.write(fixtures.program({16: {1: block + b"\1\0" * 30000}}))) as program:
            self.assertEqual(program.version(), {})
        self.assertLess(time.monotonic() - started, 5)

    def test_resources_that_name_the_same_data_again_and_again(self):
        """100 KB, of which each type and each name leads to the same 60 KB: a million times, that is 60 GB."""
        count, piece = 1000, 60_000
        head, size = struct.pack("<IIHHHH", 0, 0, 0, 0, 0, count), 16 + 8 * count
        section = head + struct.pack("<II", 3, 0x80000000 | size) * count + head + \
            struct.pack("<II", 1, 2 * size) * count + struct.pack("<IIII", 0x2000 + 2 * size + 16, piece, 0, 0) + bytes(piece)
        whole = bytearray(fixtures.exe(machine=0x14C, sections=[(".rsrc", section)]))
        struct.pack_into("<II", whole, 200, 0x2000, len(section))
        with pe.PE(self.write(bytes(whole))) as program, mock.patch.object(pe, "MOST_BYTES", 100_000):
            found = program.resources(3)
            self.assertEqual((len(found), len({id(data) for _name, data in found})), (pe.MOST_RESOURCES, 1))
            self.assertEqual(program.resource_names(3), [1] * pe.MOST_RESOURCES)
        many = {number: bytes([number]) * 40_000 for number in range(1, 6)}  # different ones: until it is too much
        with pe.PE(self.write(fixtures.program({3: many}))) as program:
            self.assertEqual(dict(program.resources(3)), many)
            with mock.patch.object(pe, "MOST_BYTES", 100_000):
                self.assertEqual([number for number, _data in program.resources(3)], [1, 2])

    def test_a_dll_name_without_an_end(self):
        """What follows it, up to the end of the file, isn't part of the name."""
        with pe.PE(self.write(fixtures.exe(imports=["a.dll", "x" * 300, "b.dll"], appended=b"y" * 999))) as program:
            self.assertEqual(program.imports(), {"a.dll", "b.dll"})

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
