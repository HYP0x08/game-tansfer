"""Godot: packs made up here in every format, alone and in an .exe, as Godot's own exporters write them. No game files,
no network, no engine. With GAMETRANSFER_TEST_RUNTIMES (a runtimes cache that has Godot 4.6.1) the real engine plays a
game made up here. GAMETRANSFER_TEST_GODOT_GAME names a real game to read as well; with both it is started for some
seconds. Without a window, without sound and with an empty home folder."""
import hashlib
import io
import os
import re
import shutil
import stat
import struct
import subprocess
import tempfile
import time
import unittest
import zipfile
from pathlib import Path
from unittest import mock

import fixtures
from gametransfer import boot, detect, language, macapp, paths, pipeline, run
from gametransfer.engines import godot
from gametransfer.godot_pck import (ENCRYPTED, FILE_ENCRYPTED, FILE_REMOVED, RELATIVE, NewerPack, NoPack, Pack,
                                    TYPES, PackError, Settings)
from gametransfer.model import InputError, Source, ToolError
from gametransfer.remotezip import RemoteZipError

# (engine version, pack format, pack flags): what the official exporters write into an .exe
KINDS = [((3, 0, 6), 1, 0), ((3, 6, 3), 1, 0), ((4, 0, 4), 2, 0), ((4, 2, 2), 2, 0), ((4, 3, 0), 2, RELATIVE),
         ((4, 4, 1), 2, RELATIVE), ((4, 5, 2), 3, RELATIVE), ((4, 6, 1), 3, RELATIVE), ((4, 8, 0), 4, RELATIVE)]


# ---- making packs ---------------------------------------------------------------------------------------------------
def variant(value, major):
    def text(s):
        data = s.encode()
        return struct.pack("<I", len(data)) + data + bytes(-len(data) % 4)
    if isinstance(value, bool):
        return struct.pack("<II", 1, value)
    if isinstance(value, int):
        return struct.pack("<Ii", 2, value)
    if isinstance(value, float):
        return struct.pack("<I", 3 | 1 << 16) + struct.pack("<d", value)
    if isinstance(value, str):
        return struct.pack("<I", 4) + text(value)
    return struct.pack("<II", 34 if major >= 4 else 23, len(value)) + b"".join(map(text, value))


def project(values, major=4):
    out = b"ECFG" + struct.pack("<I", len(values))
    for key, value in values.items():
        key, value = key.encode(), variant(value, major)
        out += struct.pack("<I", len(key)) + key + struct.pack("<I", len(value)) + value
    return out


def pack(files, kind=KINDS[-2], at=0, file_flags=(), pack_flags=0, md5=None):
    """A pack that begins at byte `at` of the file it is in. file_flags: {name: flags}."""
    version, number, flags = kind
    flags, file_flags = flags | pack_flags, dict(file_flags)
    head = b"GDPC" + struct.pack("<4I", number, *version)
    places, body = [], b""
    for data in files.values():
        body += bytes(-len(body) % 32)
        places.append(len(body))
        body += data

    def directory(base):
        out = struct.pack("<I", len(files))
        for (name, data), place in zip(files.items(), places):
            path = (name if number >= 3 else "res://" + name).encode()
            path += bytes(-len(path) % 4)  # the length counts the filling as well
            out += struct.pack("<I", len(path)) + path + struct.pack("<QQ", base + place, len(data))
            out += md5 or hashlib.md5(data).digest()
            out += struct.pack("<I", file_flags.get(name, 0)) if number >= 2 else b""
        return out
    length = len(directory(0))
    if number == 1:
        start = (84 + length + 31) // 32 * 32
        return (head + bytes(64) + directory(at + start)).ljust(start, b"\0") + body
    if number == 2:
        start = (96 + length + 31) // 32 * 32
        base = start if flags & RELATIVE else at + start
        return (head + struct.pack("<IQ", flags, base) + bytes(64) + directory(0)).ljust(start, b"\0") + body
    body += bytes(-len(body) % 32)
    return (head + struct.pack("<IQQ", flags, 128, 128 + len(body)) + bytes(64)).ljust(128, b"\0") + body + directory(0)


def embedded(files, kind=KINDS[-2], program=None, signature=b"", **more):
    """An .exe with the pack behind it, as "Embed PCK" makes it; signature: the program was signed after that."""
    exe = program or fixtures.exe(sections=[("pck", bytes(8))])
    exe += bytes(-len(exe) % 8)
    made = pack(files, kind, at=len(exe), **more)
    made += bytes(-(len(made) + 12) % 8)
    whole = exe + made + struct.pack("<Q", len(made)) + b"GDPC"
    if signature:
        whole += bytes(-len(whole) % 8)
        at = struct.unpack_from("<I", whole, 0x3C)[0] + 24 + 112 + 4 * 8  # the fifth directory: certificates
        whole = whole[:at] + struct.pack("<II", len(whole), len(signature)) + whole[at + 8:] + signature
    return whole


def game(kind=KINDS[-2], more=(), **files):
    """The files of a small game. more: further project settings; files: name with __ for / and ___ for . """
    major = kind[0][0]
    values = {"application/config/name": "Small: game", "application/run/main_scene": "res://main.tscn"}
    values.update(more)
    out = {"main.tscn.remap": b'[remap]\n\npath="res://.godot/exported/1/export-ab-main.scn"\n',
           ".godot/exported/1/export-ab-main.scn": b"RSRC" + bytes(100), "project.binary": project(values, major)}
    out.update({name.replace("___", ".").replace("__", "/"): data for name, data in files.items()})
    return out


class Files(unittest.TestCase):
    def setUp(self):
        self.temp = Path(os.path.realpath(tempfile.mkdtemp()))
        self.addCleanup(shutil.rmtree, self.temp, ignore_errors=True)
        cache = mock.patch.dict(os.environ, {"GAMETRANSFER_DATA_DIR": str(self.temp / "data"),
                                             "HOME": str(self.temp / "home")})
        cache.start()
        self.addCleanup(cache.stop)

    def file(self, name, data):
        path = self.temp / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        return path

    def identify(self, path):
        found, backend = detect.identify(path)
        self.assertIs(backend, godot)
        return found

    def problem(self, path):
        found = self.identify(path)
        self.assertEqual(len(found.problems), 1, found.problems)
        return found.problems[0]


# ---- godot_pck.py ---------------------------------------------------------------------------------------------------
class PackTests(Files):
    FILES = game(a__B___TXT="ä".encode() * 5000, empty=b"")

    def test_every_format_alone_and_in_a_program(self):
        for kind in KINDS:
            alone, exe = self.file("a.pck", pack(self.FILES, kind)), self.file("a.exe", embedded(self.FILES, kind))
            for path in (alone, exe):
                with self.subTest(kind=kind, file=path.name), Pack(path) as found:
                    self.assertEqual((found.version, found.format, found.embedded), (kind[0], kind[1], path == exe))
                    self.assertEqual({n: found.read(n) for n in found.names()}, self.FILES)
                    self.assertEqual((found.damaged(), found.checkable(), found.linkable), ([], len(self.FILES), True))
                    self.assertEqual(found.names(".txt", ".scn"), [".godot/exported/1/export-ab-main.scn", "a/B.TXT"])
                    self.assertEqual(found.settings().get("application/config/name"), "Small: game")
                    self.assertEqual(found.resolve("res://main.tscn"), ".godot/exported/1/export-ab-main.scn")
                    self.assertEqual(found.read("a/B.TXT", 4), "ää".encode())
                    self.assertIsNone(found.read("nothing"))

    def test_taking_a_pack_out_of_a_program(self):
        """It has to be the pack the engine would have written as a file of its own: also its places are the same."""
        for kind in KINDS:
            with self.subTest(kind=kind):
                exe, out, steps = self.file("a.exe", embedded(self.FILES, kind)), self.temp / "out.pck", []
                with Pack(exe) as found:
                    found.write(out, lambda done, total: steps.append((done, total)))
                    plain = bytes(found.data[found.start:found.end])
                self.assertEqual(out.read_bytes().rstrip(b"\0"), pack(self.FILES, kind).rstrip(b"\0"))
                self.assertEqual(out.read_bytes() == plain, kind[0] >= (4, 3))  # older ones can't just be cut out
                self.assertEqual(steps[-1], (len(plain), len(plain)))

    def test_a_program_that_was_signed_after_the_export(self):
        for size in (1, 2, 3):  # behind the pack there may be some filling
            files = dict(self.FILES, last=b"x" * size)
            for kind in (KINDS[1], KINDS[7]):
                with Pack(self.file("a.exe", embedded(files, kind, signature=b"certificate" * 9))) as found:
                    self.assertEqual({n: found.read(n) for n in found.names()}, files)
                    self.assertFalse(found.linkable)  # the engine looks for the pack at the very end of a file

    def test_damage(self):
        exe = embedded(self.FILES)
        at = exe.index("ä".encode() * 100)
        with Pack(self.file("a.exe", exe[:at] + b"?" + exe[at + 1:])) as found:
            self.assertEqual(found.damaged(threads=2), ["a/B.TXT"])
        with Pack(self.file("a.pck", pack(self.FILES, md5=bytes(16)))) as found:  # as Godot 3's PCKPacker does
            self.assertEqual((found.damaged(), found.checkable()), ([], 0))

    def test_not_a_pack(self):
        whole = pack(self.FILES)
        for name, data, error in (("a.exe", fixtures.exe(), NoPack), ("a.pck", b"AKPK" + bytes(99), NoPack),
                                  ("b.pck", b"", NoPack), ("c.pck", whole[:300], PackError),
                                  ("d.pck", whole[:25], PackError), ("e.pck", whole[:-9], PackError),
                                  ("f.pck", b"GDPC" + struct.pack("<4I", 1 << 30, 5, 0, 0) + bytes(99), PackError),
                                  ("g.pck", b"GDPC" + struct.pack("<4I", 9, 5, 0, 0) + bytes(99), NewerPack)):
            with self.subTest(name), self.assertRaises(PackError) as caught:
                Pack(self.file(name, data))
            self.assertIs(type(caught.exception), error)

    def test_files_that_cant_be_read(self):
        flags = {"a/B.TXT": FILE_ENCRYPTED, "empty": FILE_REMOVED}
        with Pack(self.file("a.pck", pack(self.FILES, file_flags=flags))) as found:
            self.assertEqual([found.read("a/B.TXT"), found.read("empty")], [None, None])
            self.assertEqual(found.damaged(), [])
        with Pack(self.file("a.pck", pack({}, pack_flags=ENCRYPTED))) as found:
            self.assertEqual((found.encrypted, found.names(), found.settings()), (True, [], None))
            with self.assertRaises(PackError):
                found.write(self.temp / "out.pck")

    def test_uid_of_the_main_scene(self):
        uid, path = "uid://c5tt0cv6w1b2h", b"res://main.tscn"
        number = 0
        for char in uid[6:]:
            number = number * 34 + (ord(char) - 97 if char >= "a" else ord(char) - 48 + 25)
        table = struct.pack("<I", 2) + struct.pack("<QI", 7, 1) + b"x" + struct.pack("<QI", number, len(path)) + path
        with Pack(self.file("a.pck", pack(game(___godot__uid_cache___bin=table)))) as found:
            self.assertEqual(found.path_of(uid), "main.tscn")
            self.assertEqual(found.resolve(uid), ".godot/exported/1/export-ab-main.scn")
            self.assertEqual([found.resolve("uid://a"), found.resolve("uid://!"), found.resolve("")], [None] * 3)

    def test_settings(self):
        values = {"_custom_features": "product, demo", "a": True, "b": -5, "c": 1.5, "d": "とう", "e": ["x", "yy"],
                  "s": "plain", "s.windows": "no", "s.macos": "first", "s.demo": "last"}
        for major, chosen in ((4, "first"), (3, "last")):
            found = Settings(project(values, major), major)
            self.assertEqual([found.get(k) for k in "abcde"], [True, -5, 1.5, "とう", ["x", "yy"]])
            self.assertEqual((found.custom, found.get("s"), found.get("t", 7)), (["product", "demo"], chosen, 7))
        self.assertEqual(Settings(project(values)[:-9], 4).get("s.macos"), "first")  # cut off: what is there is used

    def test_settings_in_a_text_file(self):
        """The engine reads project.godot when project.binary is missing: a game that somebody has packed again."""
        text = ('; a comment\nconfig_version=5\n\n[application]\n\nconfig/name="Say \\"hi\\"\\n\\u3068"\n'
                'config/description="two\nlines=3 [x]\n"\nrun/main_scene="res://main.tscn"\n'
                'config/features=PackedStringArray("4.6", "C#")\nconfig/use_custom_user_dir=true\nboot/minimum=-1.5\n'
                '[display]\nwindow/size/mode=3\nwindow/stretch/mode=&"canvas_items"\nwindow/x=Vector2(1, 2)\n'
                '[input]\nup={\n"deadzone": 0.5,\n"events": [Object(InputEventKey,"device":-1)\n]\n}\nlast=7\n').encode()
        files = {"main.tscn": b"[gd_scene]", "project.godot": text}
        with Pack(self.file("a.pck", pack(files))) as found:
            self.assertEqual(found.settings().values, {
                "config_version": 5, "application/config/name": 'Say "hi"\nと', "application/run/main_scene":
                "res://main.tscn", "application/config/description": "two\nlines=3 [x]\n", "application/boot/minimum": -1.5,
                "application/config/features": ["4.6", "C#"], "application/config/use_custom_user_dir": True,
                "display/window/size/mode": 3, "display/window/stretch/mode": "canvas_items", "input/last": 7})
        files["project.godot"] = text.replace(b', "C#"', b"")
        game_, both = self.identify(self.file("a.pck", pack(files))), dict(game(), **{"project.godot": text})
        self.assertEqual((game_.problems, game_.facts["main_scene"]), ([], ["res://main.tscn"]))
        self.assertEqual(self.identify(self.file("a.pck", pack(both))).title, "Small: game", "that one goes first")

    def test_settings_that_are_made_to_take_long(self):
        """Twice the size took four times as long, 20 seconds for 120 KB."""
        half, started = 200000, time.monotonic()
        for text in (b"a" + b" " * half, b'a="' + b'\\"' * half, b'a=PackedStringArray("' + b'\\"' * half,
                     b'a=x"' + b'\\"' * half + b"\\", b"a=" + b"9" * half, b'a="\n' * (half // 4)):
            Settings(text + b"\nlast=7\n", 4)
        self.assertLess(time.monotonic() - started, 5)
        for size, wanted in ((1000, "Late"), (1 << 20, None)):  # and no more than that is looked at
            text = b"[application]\n;" + b"x" * size + b'\nconfig/name="Late"\n'
            with Pack(self.file("a.pck", pack({"project.godot": text}))) as found:
                self.assertEqual(found.settings().get("application/config/name"), wanted)

    def test_settings_beside_the_program(self):
        """override.cfg can name another save folder. Seen with the engine: docs/godot.md."""
        exe = self.file("Hero/Hero.exe", embedded(game()))
        self.file("Hero/more.pck", pack(game()))  # has this game's title as its makers wrote it
        self.file("Hero/override.cfg", b'[application]\nconfig/name="Other"\nconfig/use_custom_user_dir=true\n'
                                       b'config/custom_user_dir_name="Studio/Own"\n')
        found = self.identify(exe)
        self.assertEqual((found.title, godot.saves(found).folder), ("Other", "~/Library/Application Support/Studio/Own"))
        off = {"application/config/disable_project_settings_override": True}
        self.assertEqual(self.identify(self.file("Hero/Hero.exe", embedded(game(more=off)))).title, "Small: game")

    def test_settings_of_another_type(self):
        """A damaged project, or one edited by hand: every setting that is asked for, with a value of every kind."""
        asked = {"_custom_features", *TYPES, "application/config/use_custom_user_dir", "application/run/print_header",
                 "application/run/disable_stdout", "display/window/dpi/allow_hidpi", "audio/driver/enable_input"}
        beside = self.file("a/fine.exe", embedded(game())).with_name("odd.pck")
        for kind in (KINDS[1], KINDS[7]):
            for key in sorted(asked):
                for value in (7, 1.5, True, "text", ["a", "b"]):
                    more = {"application/config/use_custom_user_dir": True, key: value}
                    with self.subTest(key, value=value):
                        beside.write_bytes(pack(game(kind, more=more), kind))
                        found = self.identify(beside)
                        self.assertEqual(found.problems, [])
                        self.assertTrue(godot.boot(found) and godot.saves(found) and godot.needs(found, {}))
                        self.assertEqual(self.identify(beside.with_name("fine.exe")).problems, [])
        number = Settings(project({"application/config/name": 2048, "application/run/main_scene": ["x"]}), 4)
        self.assertEqual((number.get("application/config/name"), number.get("application/run/main_scene", "none")),
                         ("2048", "none"))


# ---- recognising ----------------------------------------------------------------------------------------------------
class RecogniseTests(Files):
    def test_the_ways_a_game_can_come(self):
        whole, only_program = embedded(game()), fixtures.exe(sections=[("pck", bytes(8))])
        one = self.file("one/Small.exe", whole)
        self.file("one/readme.txt", b"")
        two = self.file("two/Small.exe", only_program)
        beside = self.file("two/Small.pck", pack(game()))
        wrapper = self.file("two/Small.console.exe", fixtures.exe())
        self.file("two/libfoo.dll", b"")
        three = self.file("three/data.pck", pack(game()))
        for path, exe, data in ((one, one, one), (one.parent, one, one), (two, two, beside), (beside, two, beside),
                                (two.parent, two, beside), (wrapper, two, beside), (three, None, three),
                                (three.parent, None, three)):
            with self.subTest(str(path.relative_to(self.temp))):
                found = self.identify(path)
                self.assertEqual((found.exe, found.facts["pack"], found.problems), (exe, str(data), []))
                self.assertEqual((found.title, found.engine_version, found.support),
                                 ("Small: game", "4.6.1", "experimental"))
                self.assertEqual(found.app_name, "Small" if exe else "Small game")
                self.assertFalse(found.whole_folder)  # a single .exe may lie among other downloads

    def test_not_godot(self):
        for name, data in (("a/Game.exe", fixtures.exe()), ("b/music.pck", b"AKPK" + bytes(99)), ("c/Game.exe", b"")):
            self.assertIsNone(godot.inspect(Source(self.file(name, data))), name)

    def test_what_the_program_tells(self):
        for text, version, template, build in (
                (b"v4.6.1.stable.official\0", "4.6.1", "4.6.1-stable", "official"),
                (b"\x004.3.rc2.custom_build\0", "4.3 rc2", "4.3-rc2", "custom_build"),
                (b"\x004.2.rc.custom_build\0", "4.2", "4.2-stable", "custom_build"),  # made between two releases
                (b"\x003.5.3.stable.mono.official\0", "3.5.3", "3.5.3-stable", "official")):
            exe = fixtures.exe(sections=[(".rdata", b"1.2.3.stable.x " + text), ("pck", bytes(8))],
                               imports=["KERNEL32.dll", "steam_api64.dll"],
                               version={"ProductName": "Small", "CompanyName": "Me"})
            found = self.identify(self.file("a.exe", embedded(game(), program=exe)))
            self.assertEqual((found.engine_version, found.facts["template"], found.facts["build"], found.facts["steam"],
                              found.company), (version, template, build, True, "Me"))

    def test_numbers_that_are_not_the_engine_s(self):
        """Only the one of 3 or 4 that belongs to the words behind it. A folder with many big programs takes no time."""
        for text in (b"13.4.5.stable.official\0", b"5.1.stable.official\0", b"4.6.1 .stable.official\0",
                     b"4.stable.official\0", b"4.6.1.stable\0", b"node.stable.sort\0"):
            exe = self.file("other.exe", fixtures.exe(sections=[(".rdata", b"4.6.1\0" + text)]))
            self.assertIsNone(godot.inspect(Source(exe)), text)
        exe = self.file("engine.exe", fixtures.exe(sections=[(".rdata", b"4.6.1.stable.official\0")]))
        self.assertIn("without the game's data", self.problem(exe))
        big, started = fixtures.exe(sections=[(".rdata", b"3.1415926 4.25 " * 4_000_000)]), time.monotonic()
        self.assertIsNone(godot.inspect(Source(self.file("big.exe", big))))
        self.assertLess(time.monotonic() - started, 1.5, "60 MB")

    def test_title_without_a_name_in_the_project(self):
        files = game(more={"application/config/name": ""})
        for product, title in (("Real title", "Real title"), ("Godot Engine", "my_game")):
            exe = fixtures.exe(sections=[("pck", bytes(8))], version={"ProductName": product})
            found = self.identify(self.file("my_game.exe", embedded(files, program=exe)))
            self.assertEqual(found.title, title)
            self.assertEqual(godot.saves(found).folder[-34:], "/Godot/app_userdata/[unnamed project]"[-34:])
        self.assertEqual(self.identify(self.file("Godot Engine.pck", pack(files))).title, "Godot Engine")

    def test_games_that_cant_be_converted(self):
        old, new = KINDS[1], KINDS[7]
        cases = [
            ("encrypted", pack({}, pack_flags=ENCRYPTED)),
            ("encrypted", pack(game(a___gd=b"x"), file_flags={"a.gd": FILE_ENCRYPTED})),
            ("encrypted", pack(game(old, a___gde=b"x"), old)),
            ("C#", pack(game(a___cs=b"\n"), new)),
            ("C#", pack(game(more={"application/config/features": ["4.2", "C#"]}), new)),
            ("C#", pack(game(old, ___mono__assemblies__Release__a___dll=b"x"), old)),
            ("Godot 2", pack(game(old), ((2, 1, 6), 0, 0))),
            ("only extra files", pack({"a.txt": b"x"})),
            ("can't be read", pack(game())[:-9]),
            ("can't be read", b"GDPC" + struct.pack("<4I", 1 << 30, 4, 9, 0) + bytes(99)),
            ("Godot 4.9. That version is newer", b"GDPC" + struct.pack("<4I", 5, 4, 9, 0) + bytes(99)),
        ]
        for word, data in cases:
            with self.subTest(word):
                self.assertIn(word, self.problem(self.file("a.pck", data)))
        mono, stray = b"\x003.5.3.stable.mono.official\0", game(old, notes___cs=b"\n")
        for text, files, problems in ((mono, stray, 1), (mono, game(old), 0),  # the .NET edition, but no C# in the game
                                      (b"\x003.5.3.stable.official\0", stray, 0)):
            program = fixtures.exe(sections=[(".rdata", text), ("pck", bytes(8))])
            found = self.identify(self.file("a.exe", embedded(files, old, program=program)))
            self.assertEqual(["C#" in problem for problem in found.problems], [True] * problems, text)
        self.assertIn("Alone.pck", self.problem(self.file("x/Alone.exe", fixtures.exe(sections=[("pck", b"")]))))
        self.assertIn("double precision", self.problem(self.file("a.exe", embedded(game(), program=fixtures.exe(
            sections=[(".rdata", b"\x004.6.1.stable.double.custom_build\0")])))))

    def test_a_pack_that_is_no_pack(self):
        """An empty one, one of zeros (a download that didn't come to its end), a web page, a format of the makers' own:
        the user learns that the file is the problem and not that it is missing."""
        program, whole = fixtures.exe(sections=[("pck", b"")]), pack(game(a___txt=bytes(9000)))
        for data in (b"", bytes(5000), b"<!DOCTYPE html>", b"HERO" + whole[4:]):
            exe = self.file("x/Hero.exe", program)
            self.file("x/Hero.pck", data)
            self.assertRegex(self.problem(exe), r"data in Hero\.pck can't be read\. .* Download the game again")
        inside = embedded(game(a___txt=bytes(9000)), program=program).replace(b"GDPC", b"HERO")
        self.assertIn("data in Own.exe can't be read", self.problem(self.file("y/Own.exe", inside)))
        section = fixtures.exe(sections=[(".rdata", b"4.6.1.stable.official\0"), ("pck", b"HERO" + bytes(9000))])
        self.assertIn("data in Within.exe can't be read", self.problem(self.file("y/Within.exe", section)))
        signed = embedded({}, program=program, signature=bytes(9000)).replace(b"GDPC", b"HERO")
        self.assertIn("Signed.pck has to be", self.problem(self.file("z/Signed.exe", signed)), "nothing but a signature")

    def test_a_damaged_directory(self):
        """Also as an extra pack beside a game that is fine, and in a folder next to it."""
        whole = bytearray(pack(game()))
        whole[32:40] = b"\xff" * 8
        self.assertIn("can't be read", self.problem(self.file("b/a.pck", bytes(whole))))
        fine = self.file("a/a.exe", embedded(game()))
        with self.assertRaisesRegex(InputError, "more than one game: a, b"):
            self.identify(self.temp)
        self.file("a/more.pck", bytes(whole))
        self.assertEqual(self.identify(fine).facts["beside"], [])

    def test_versions_of_one_game(self):
        for name, text in (("g/Hero 1.0.exe", b"old"), ("g/Hero 1.1.exe", b"newer")):
            self.file(name, embedded(game(version___txt=text)))
        self.assertIn("Hero 1.0.exe, Hero 1.1.exe", self.problem(self.temp / "g"))
        self.assertEqual(self.identify(self.temp / "g/Hero 1.1.exe").problems, [])
        for name in ("h/Hero x86", "h/Hero x64"):  # one game for two kinds of processors
            self.file(name + ".exe", fixtures.exe(sections=[("pck", b"")]))
            self.file(name + ".pck", pack(game()))
        self.file("h/fix.pck", pack(game(fix___txt=b"more")))  # a pack with everything that a project has
        self.assertEqual(self.identify(self.temp / "h").problems, [])

    def test_folder_with_more_than_one(self):
        self.file("a.exe", embedded(game()))
        self.file("extra.pck", pack({"a.txt": b"x"}))
        self.assertEqual(self.identify(self.temp).problems, [])  # an extra pack isn't a second game
        self.file("b.exe", embedded(game(more={"application/config/name": "Other"})))
        self.assertIn("a.exe, b.exe", self.problem(self.temp))
        self.assertEqual(self.identify(self.temp / "b.exe").title, "Other")
        for name in ("One", "Two"):
            self.file(f"packs/{name}.pck", pack(game(more={"application/config/name": name})))
        self.assertIn("One.pck, Two.pck", self.problem(self.temp / "packs"))

    def test_facts_from_the_project(self):
        def facts(kind, **more):
            return self.identify(self.file("a.pck", pack(game(kind, more={k.replace("__", "/"): v for k, v in
                                                                         more.items()}), kind))).facts
        old, new = facts(KINDS[1]), facts(KINDS[7])
        self.assertEqual((old["renderer"], new["renderer"]), ("GLES3", "forward_plus"))
        self.assertEqual(new["main_scene"], ["res://main.tscn", "res://.godot/exported/1/export-ab-main.scn"])
        self.assertFalse(old["microphone"] or new["microphone"])
        self.assertTrue(facts(KINDS[1], audio__enable_audio_input=True)["microphone"])
        self.assertTrue(facts(KINDS[7], audio__driver__enable_input=True)["microphone"])
        sharp, size, stretch = "every_pixel", "display__window__size__", "display__window__stretch__mode"
        self.assertFalse(old[sharp] or new[sharp])
        self.assertTrue(facts(KINDS[1], display__window__dpi__allow_hidpi=True)[sharp])  # chosen by its makers
        for more, wanted in (({size + "mode": 3}, False), ({size + "mode": 3, stretch: "canvas_items"}, True),
                             ({stretch: "canvas_items"}, False), ({size + "viewport_width": 1920}, True),
                             ({size + "viewport_height": 1080, "display__window__dpi__allow_hidpi": False}, False),
                             ({size + "viewport_width": 1920, size + "window_width_override": 1280}, False)):
            self.assertEqual(facts(KINDS[7], **more)[sharp], wanted, more)


# ---- the checklist --------------------------------------------------------------------------------------------------
class NeedsTests(Files):
    def needs(self, files, kind=KINDS[7], program=None):
        found = self.identify(self.file("a.exe", embedded(files, kind, program=program)))
        with mock.patch.object(godot, "_editors_copy", lambda facts: None):
            return {need.id: need for need in godot.needs(found, {})}

    def test_the_mac_program(self):
        needs = self.needs(game())
        self.assertEqual(list(needs), ["engine"])
        self.assertIn("downloaded once (about 126 MB)", needs["engine"].summary)
        self.assertFalse(needs["engine"].blocking)
        self.file("data/runtimes/godot/4.6.1-stable/godot", b"1234")
        self.file("data/runtimes/godot/4.6.1-stable/runtime.json", b'{"size": 4, "sha256": "x"}')
        self.assertIn("on this Mac already", self.needs(game())["engine"].summary)
        self.file("data/runtimes/godot/4.6.1-stable/godot", b"123")  # cut off
        self.assertIn("downloaded", self.needs(game())["engine"].summary)

    def test_rosetta(self):
        for kind, wanted in ((((3, 2, 3), 1, 0), True), (((3, 3, 0), 1, 0), False)):
            for there in (True, False):
                with mock.patch.object(godot, "ROSETTA", self.temp if there else self.temp / "nothing"):
                    need = self.needs(game(kind), kind).get("rosetta")
                self.assertEqual(bool(need), wanted)
                if need:
                    self.assertEqual((need.status, need.overridable, bool(need.action)),
                                     ("ready", False, False) if there else ("missing", False, True))

    def test_parts_without_a_mac_version(self):
        text = (b'[configuration]\nentry_symbol = "x"\n\n[libraries]\nwindows.debug.x86_64 = "res://steam.debug.dll"\n'
                b'windows.release.x86_64 = "res://bin/steam.dll"\nmacos.release = "res://bin/steam.framework"\n')
        mac_only = b'[libraries]\n\nmacos.release = "res://bin/x.framework"\n'
        for name in ("Steam.dll", "lab.dll"):
            self.file(name, b"")
        needs = self.needs(game(addons__steam___gdextension=text, b___gdextension=mac_only))
        self.assertEqual(list(needs), ["engine", "add-on-steam"])
        need = needs["add-on-steam"]
        self.assertTrue(need.blocking and need.overridable)
        self.assertIn("steam.dll", need.summary)
        self.assertTrue(need.detail)
        old = b'[general]\n\nsingleton=false\n\n[entry]\n\nWindows.64="res://bin/x64/lab.dll"\nX11.64="res://lab.so"\n'
        needs = self.needs(game(KINDS[1], lab___gdnlib=old), KINDS[1])
        self.assertEqual((list(needs), needs["add-on-lab"].detail), (["engine", "add-on-lab"], None))
        (self.temp / "lab.dll").unlink()  # a download without the library: the game does without it on Windows, too
        need = self.needs(game(KINDS[1], lab___gdnlib=old), KINDS[1])["add-on-lab"]
        self.assertEqual((need.status, need.blocking), ("warning", False))
        (self.temp / "Steam.dll").unlink()
        need = self.needs(game(addons__steam___gdextension=text))["add-on-steam"]
        self.assertIn("without steam.dll", need.summary)

    def test_special_builds(self):
        def program(text, *dlls):
            return fixtures.exe(sections=[(".rdata", text)], imports=dlls)
        needs = self.needs(game(), program=program(b"\x004.6.1.stable.custom_build\0", "steam_api64.dll"))
        self.assertEqual((list(needs), needs["steam"].status), (["engine", "steam"], "unsupported"))
        needs = self.needs(game(), program=program(b"\x004.6.1.stable.custom_build\0"))
        self.assertEqual((list(needs), needs["build"].status), (["engine", "build"], "warning"))
        self.assertEqual(list(self.needs(game(), program=program(b"\x004.6.1.stable.official\0"))), ["engine"])

    def test_pictures_that_godot_3_shows_black(self):
        def texture(number):
            return b"GDST" + struct.pack("<4H", 4, 0, 4, 0) + struct.pack("<II", 3, number | 1 << 20) + bytes(32)
        layers = b"GDAT" + struct.pack("<6I", 4, 4, 2, 0, 24, 2) + bytes(32)
        files = game(KINDS[1], a___stex=texture(22), b___stex=texture(19), c___stex=texture(0), d___texarr=layers)
        self.assertIn("2 of the game's pictures", self.needs(files, KINDS[1])["bptc"].summary)
        self.assertNotIn("bptc", self.needs(files))  # Godot 4 unpacks them where the Mac can't show them


# ---- saves ----------------------------------------------------------------------------------------------------------
class SavesTests(unittest.TestCase):
    def folder(self, version, name, custom=None):
        values = {"application/config/name": name}
        if custom is not None:
            values.update({"application/config/use_custom_user_dir": True,
                           "application/config/custom_user_dir_name": custom})
        return godot.user_folder(lambda key, default=None: values.get(key, default), version)

    def test_names(self):
        """OS.get_safe_dir_name() and OS.get_user_data_dir() in the source of each version (docs/godot.md)."""
        ways = [([3, 6, 3], "A/B\\C: x?*|<>\" ", "A-B-C- x------"), ([4, 2, 2], " A/B\\C.", "A-B-C."),
                ([4, 3, 0], " A/B\\C.", "A-B-C"), ([3, 6, 3], "..", ".."), ([4, 6, 1], "..", "twodots"),
                ([4, 6, 1], ".", "dot"), ([4, 6, 1], "\u3000とう\u3000", "\u3000とう\u3000"),
                ([4, 6, 1], "...", "[unnamed project]"), ([4, 6, 1], "", "[unnamed project]")]
        for version, name, wanted in ways:
            self.assertEqual(self.folder(version, name), f"Godot/app_userdata/{wanted}", (version, name))

    def test_folder_of_its_own(self):
        for version, custom, wanted in (([4, 6, 1], "Studio\\Game", "Studio/Game"), ([4, 6, 1], "", "Name"),
                                        ([4, 6, 1], "a//b/../c.", "a/b/-/c"), ([4, 2, 2], "a//b.", "a//b."),
                                        ([3, 6, 3], "Studio/Ga:me", "Studio/Ga-me")):
            self.assertEqual(self.folder(version, "Name", custom), wanted)


# ---- the test start -------------------------------------------------------------------------------------------------
class BootTests(Files):
    # what the engines really wrote on an Apple M4 with --verbose (docs/godot.md)
    GL3, GL4 = "OpenGL ES 3.0 Renderer: Apple M4", \
        "OpenGL API 4.1 Metal - 90.5 - Compatibility - Using Device: Apple - Apple M4"
    SEEN = {
        KINDS[0]: (GL3, "load resource: res://main.tscn"),
        KINDS[1]: ("Godot Engine v3.6.3.stable.official.a3378686f - https://godotengine.org", GL3,
                   "Loading resource: res://main.tscn"),
        KINDS[7]: ("Godot Engine v4.6.1.stable.official.14d19694e - https://godotengine.org",
                   "Metal 4.0 - Forward+ - Using Device #0: Apple - Apple M4 (Apple9)",
                   "Loading resource: res://.godot/exported/1/export-ab-main.scn"),
        KINDS[3]: ("Godot Engine v4.2.2.stable.official.15073afe3 - https://godotengine.org",
                   "Vulkan API 1.2.231 - Forward+ - Using Vulkan Device #0: Apple - Apple M4"),
    }

    def spec(self, kind, **more):
        return godot.boot(self.identify(self.file("a.pck", pack(game(kind, more={k.replace("__", "/"): v for k, v in
                                                                                 more.items()}), kind))))

    def test_markers(self):
        for kind, lines in self.SEEN.items():
            spec, first = self.spec(kind), 0 if lines[0].startswith("Godot Engine") else 1
            self.assertEqual([[key for key, regex, _text in spec.markers if re.search(regex, line)] for line in lines],
                             [["engine"], ["graphics"], ["scene"]][first:first + len(lines)], kind)
            self.assertEqual(len(spec.markers), len(lines))
            for line in (*lines, self.GL4, "ERROR: Could not load global script cache."):
                self.assertFalse(any(re.search(regex, line) for regex, _text in spec.failures), line)
        self.assertRegex(self.GL4, self.spec(KINDS[7]).markers[1][1])

    def test_time_for_the_first_start(self):
        gl = self.spec(KINDS[7], rendering__renderer__rendering_method="gl_compatibility")
        self.assertEqual([self.spec(KINDS[7]).timeout, gl.timeout, self.spec(KINDS[1]).timeout], [180, 60, 60])

    def test_a_start_without_a_window_or_sound(self):
        for kind in KINDS:
            spec, major = self.spec(kind), kind[0][0]
            self.assertEqual(spec.mute_args, ["--audio-driver", "Dummy"], kind)
            self.assertNotIn("Dummy", spec.args)  # or test mode would be silent, too
            self.assertEqual(bool(spec.quiet), major >= 4, kind)
            if spec.quiet:
                self.assertEqual((spec.quiet.args, spec.quiet.screen, spec.quiet.picture, spec.quiet.sure),
                                 (["--verbose", "--headless"], False, None, False))
                self.assertEqual([m for m in spec.markers if m not in spec.quiet.markers],
                                 [m for m in spec.markers if m[0] == "graphics"])

    def test_a_quiet_game(self):
        """A project can turn the messages off; then nothing is waited for."""
        self.assertEqual(self.spec(KINDS[7], application__run__disable_stdout=True).markers, [])
        self.assertEqual([m[0] for m in self.spec(KINDS[7], application__run__print_header=False).markers], ["scene"])

    def test_failures(self):
        spec = self.spec(KINDS[7])
        for line in ("ERROR: Failed loading scene: res://main.tscn.",
                     "Error: Couldn't load project data at path \".\". Is the .pck file missing?",
                     "ERROR: Pack version unsupported: 4."):
            self.assertTrue(any(re.search(regex, line) for regex, _text in spec.failures), line)

    def test_picture(self):
        self.assertIsNone(self.spec(KINDS[1]).picture)
        picture = self.spec(KINDS[7], application__config__name="A [x]").picture
        home, folder = self.temp / "home", "home/Library/Application Support/Godot/app_userdata/A [x]/game-transfer"
        made = [self.file(folder + end, b"") for end in ("00000000.png", "00000059.png", ".wav")]
        self.assertEqual(sorted(home.glob(picture.files)), sorted(made))
        self.assertEqual(sorted(home.glob(picture.files))[-1], made[1])  # the last picture, not the sound
        self.assertNotIn("--quit-after", self.spec(KINDS[2]).picture.args)  # Godot 4.0 doesn't know it


# ---- the Mac program ------------------------------------------------------------------------------------------------
class FakeTemplates:
    """Stands for the archive on the server. macOS's own /usr/bin/true, a universal program, plays the engine."""
    def __init__(self, url):
        FakeTemplates.asked.append(url)
        self.members = {"templates/windows.zip": None, "templates/" + self.name: None}

    def fetch(self, name, dst, progress=None):
        with zipfile.ZipFile(dst, "w") as z:
            z.writestr("osx_template.app/Contents/MacOS/godot_osx_debug.fat", b"no")
            for program in (self.program, *self.others):
                z.write("/usr/bin/true", program)
            z.writestr("osx_template.app/Contents/Resources/icon.icns", b"icns1234")
        progress(1, 1)


class ProgramTests(Files):
    def setUp(self):
        super().setUp()
        FakeTemplates.asked, FakeTemplates.name, FakeTemplates.others = [], "macos.zip", []
        FakeTemplates.program = "macos_template.app/Contents/MacOS/godot_macos_release.universal"
        self.ctx = pipeline.Context(self.file("work/x", b"").parent)
        for name, value in (("RemoteZip", FakeTemplates), ("_editors_copy", lambda facts: None)):
            patch = mock.patch.object(godot, name, value)
            patch.start()
            self.addCleanup(patch.stop)

    def game(self, kind=KINDS[7]):
        return self.identify(self.file("a.exe", embedded(game(kind), kind)))

    def test_first_time_and_later(self):
        folder = godot.prepare(self.game(), self.ctx)
        self.assertEqual(folder, self.temp / "data/runtimes/godot/4.6.1-stable")
        self.assertEqual(sorted(p.name for p in folder.iterdir()), ["godot", "icon.icns", "runtime.json"])
        self.assertEqual(subprocess.run(["/usr/bin/codesign", "--verify", folder / "godot"]).returncode, 0)
        self.assertEqual(list(godot.macho.slices(folder / "godot")), ["arm64"])
        self.assertTrue(FakeTemplates.asked[0].endswith("/4.6.1-stable/Godot_v4.6.1-stable_export_templates.tpz"))
        self.assertEqual(godot.prepare(self.game(), self.ctx), folder)
        self.assertEqual(len(FakeTemplates.asked), 1)
        data = (folder / "godot").read_bytes()
        (folder / "godot").write_bytes(data[:-1] + b"?")  # damaged later: fetched again
        godot.prepare(self.game(), self.ctx)
        self.assertEqual(((folder / "godot").read_bytes(), len(FakeTemplates.asked)), (data, 2))
        self.assertEqual([p.name for p in folder.parent.iterdir()], ["4.6.1-stable"])

    def test_the_oldest_versions(self):
        FakeTemplates.name, FakeTemplates.program = "osx.zip", "osx_template.app/Contents/MacOS/godot_osx_release.fat"
        kind = KINDS[0]
        folder = godot.prepare(self.game(kind), self.ctx)
        self.assertEqual((folder.name, list(godot.macho.slices(folder / "godot"))), ("3.0.6-stable", ["x86_64"]))

    def test_a_program_for_each_processor(self):
        """As in Godot 4.8, whatever their order in the archive."""
        first = "macos_template.app/Contents/MacOS/godot_macos_release"
        FakeTemplates.program, FakeTemplates.others = f"{first}.x86_64", [f"{first}.arm64"]
        folder = godot.prepare(self.game(KINDS[8]), self.ctx)
        self.assertIn('"member": "' + first + '.arm64"', (folder / "runtime.json").read_text())

    def test_what_can_go_wrong(self):
        def failing(text):
            def zip_of(url):
                raise RemoteZipError(text)
            return mock.patch.object(godot, "RemoteZip", zip_of)
        for text, message in (("The server answered 404 for x", "no official Mac version"),
                              ("x can't be reached: nothing there", "didn't work: x can't be reached")):
            with failing(text), self.assertRaises(ToolError) as caught:
                godot.prepare(self.game(), self.ctx)
            self.assertIn(message, str(caught.exception))
        FakeTemplates.program = "macos_template.app/Contents/MacOS/something_else"
        with self.assertRaises(ToolError):
            godot.prepare(self.game(), self.ctx)
        self.assertEqual(list((self.temp / "data/runtimes/godot").iterdir()), [])  # nothing half-done stays

    def test_a_version_that_never_came_out(self):
        """A build made after 4.3 says 4.3.1. The nearest older release is taken, and it isn't looked for again."""
        def missing(*names):
            def zip_of(url):
                if any(f"/{name}-stable/" in url for name in names):
                    raise RemoteZipError(f"The server answered 404 for {url}")
                return FakeTemplates(url)
            return mock.patch.object(godot, "RemoteZip", zip_of)
        program = fixtures.exe(sections=[(".rdata", b"\x004.4.3.rc.custom_build\\0"), ("pck", bytes(8))])
        found = self.identify(self.file("a.exe", embedded(game(KINDS[5]), KINDS[5], program=program)))
        with missing("4.4.3", "4.4.2"):
            for _ in range(2):
                self.assertEqual(godot.prepare(found, self.ctx).name, "4.4.3-stable")
        self.assertEqual([url.split("/")[-2] for url in FakeTemplates.asked], ["4.4.1-stable"])
        shutil.rmtree(self.temp / "data")
        with missing("4.4.3", "4.4.2", "4.4.1", "4.4"), self.assertRaisesRegex(ToolError, "no official Mac version"):
            godot.prepare(found, self.ctx)
        self.assertEqual(godot._releases("4.3.1-stable"), ["4.3.1-stable", "4.3-stable"])
        self.assertEqual([godot._releases(one) for one in ("4.3-stable", "4.3.1-rc2")], [["4.3-stable"], ["4.3.1-rc2"]])

    def test_the_editors_copy(self):
        FakeTemplates("").fetch("macos.zip", self.temp / "macos.zip", lambda done, total: None)
        with mock.patch.object(godot, "_editors_copy", lambda facts: self.temp / "macos.zip"):
            FakeTemplates.asked = []
            self.assertTrue((godot.prepare(self.game(), self.ctx) / "godot").is_file())
        self.assertEqual(FakeTemplates.asked, [])


# ---- the app --------------------------------------------------------------------------------------------------------
class BuildTests(Files):
    def setUp(self):
        super().setUp()
        self.runtime = self.file("runtime/godot", b"#!/bin/sh\necho engine\n").parent
        self.file("runtime/icon.icns", b"icns-of-the-engine")
        self.ctx = pipeline.Context(self.temp)

    def build(self, path, name="Small"):
        found = self.identify(path)
        app = macapp.AppBuilder(self.temp / "out.app", name, found.title, "x.y")
        godot.build(found, self.runtime, app, self.ctx)
        app.finish(extra_icons=[found.exe] if found.exe else [])
        return app

    def test_app(self):
        for kind in (KINDS[1], KINDS[7]):
            files = game(kind, more={"display/window/dpi/allow_hidpi": True, "audio/driver/enable_input": True,
                                     "display/window/size/viewport_width": 1920})
            app = self.build(self.file("g/a.exe", embedded(files, kind)), name="Ver. 1.2")
            made = sorted(p.relative_to(app.contents).as_posix() for p in app.contents.rglob("*") if p.is_file())
            self.assertEqual(made, ["Info.plist", "MacOS/Ver- 1-2", "PkgInfo", "Resources/Ver- 1-2.pck"])
            with Pack(app.resources / "Ver- 1-2.pck") as found:
                self.assertEqual({n: found.read(n) for n in found.names()}, files)
                self.assertFalse(found.embedded)
            info = macapp.info(app.path)
            self.assertEqual((info["CFBundleExecutable"], info["NSHighResolutionCapable"]), ("Ver- 1-2", True))
            self.assertEqual("NSMicrophoneUsageDescription" in info, kind == KINDS[7])
            shutil.rmtree(app.path)
        self.assertEqual(self.ctx.warnings, [])

    def test_a_name_that_programs_cant_have(self):
        """codesign crashes on a program called "é", Godot 3 on one called "e" with a separate mark."""
        app = self.build(self.file("a.exe", embedded(game())), name="Caf\u00e9 1.2")
        self.assertEqual((app.executable, (app.resources / "Godot.pck").is_file()), ("Godot", True))

    def test_files_beside_the_program(self):
        exe, more = self.file("g/a.exe", embedded(game())), pack({"new.txt": b"x"})
        self.file("g/override.cfg", b"[display]\n")
        self.file("g/more.pck", more)
        self.file("g/other.pck", pack(game(more={"application/config/name": "Another game"})))
        self.file("g/story.json", b"{}")
        app = self.build(exe)
        self.assertEqual(sorted(p.name for p in app.resources.iterdir()), ["Small.pck", "more.pck", "override.cfg"])
        for name, data in (("override.cfg", b"[display]\n"), ("more.pck", more)):
            self.assertEqual((app.macos / name).read_bytes(), data)
            self.assertEqual(os.readlink(app.macos / name), f"../Resources/{name}")
        work = self.temp / "work"
        work.mkdir()
        how = godot.run(self.identify(exe), self.runtime, self.temp / "saves", work)
        self.assertEqual(Path(how.argv[0]).with_name("more.pck").read_bytes(), more)
        for path in work.rglob("*"):  # a game may write there, and the user's files must not change
            self.assertFalse(path.is_symlink() and work not in path.resolve().parents, path)

    def test_everything_else_in_the_game_s_folder(self):
        """A game can read what lies beside its program: OS.get_executable_path()."""
        def beside(folder, exe="Hero.exe"):
            facts = self.identify(self.temp / folder / exe).facts
            return facts["around"], facts["left_out"]
        for name, data in (("Hero.exe", embedded(game())), ("Hero.console.exe", fixtures.exe()), ("music.pck", b"AKPK"),
                           ("data/story.json", b"{}"), ("voices.zip", b"PK"), ("README.txt", b""), ("steam.dll", b""),
                           ("License_en.md", b""), (".hidden", b""), ("Hero.x86_64", b"\x7fELF"), ("Hero", b"?"),
                           ("unins000.exe", fixtures.exe())):
            self.file("Hero 1.2 (win)/" + name, data)
        names = ["data", "Hero", "music.pck", "voices.zip"]
        self.assertEqual(beside("Hero 1.2 (win)"), (names, []))
        exe = self.temp / "Hero 1.2 (win)/Hero.exe"
        app = self.build(exe, name="Hero")
        self.assertEqual((app.macos / "data/story.json").read_bytes(), b"{}")
        self.assertEqual({p.name: os.readlink(p) for p in app.macos.iterdir() if p.is_symlink()},
                         {name: f"../Resources/{name}" for name in names if name != "Hero"})
        macapp.sign(app.path)
        done = subprocess.run(["/usr/bin/codesign", "--verify", "--deep", "--strict", app.path], capture_output=True)
        self.assertEqual((done.returncode, done.stderr), (0, b""))
        work = self.temp / "work"
        work.mkdir()
        how = godot.run(self.identify(exe), self.runtime, self.temp / "saves", work)
        self.assertEqual((Path(how.argv[0]).parent / "data/story.json").read_bytes(), b"{}")
        for folder, wanted in (("Windows", (names, [])), ("My games", ([], names)), ("Stuff", ([], names)),
                               ("Downloads", ([], []))):
            (self.temp / "Hero 1.2 (win)").rename(self.temp / folder)
            self.assertEqual(beside(folder), wanted, folder)
            found = self.identify(self.temp / folder / "Hero.exe")
            said = [(need.status, need.files) for need in godot.needs(found, {}) if need.name == "Other files"]
            self.assertEqual(said, [("ready", [name for name in names if name != "Hero"])] if wanted[0] else  # the file
                             [("warning", names)] if wanted[1] else [], folder)
            (self.temp / folder).rename(self.temp / "Hero 1.2 (win)")

    def test_a_folder_with_the_game_s_name_is_its_own(self):
        """Also with a helper program, the same game again, an add-on or many files in it. Only a second game changes
        that. In a folder with a name that says nothing, all of them do."""
        def made(folder):
            for name, data in (("Hero.exe", embedded(game())), ("voices/a.ogg", b"a")):
                self.file(f"{folder}/{name}", data)

        def beside(folder):
            self.assertEqual(self.identify(self.temp / folder).problems, [], "the folder is chosen")
            both = [self.identify(path).facts for path in (self.temp / folder, self.temp / folder / "Hero.exe")]
            self.assertEqual(*([facts["around"], facts["left_out"]] for facts in both))
            return both[0]["around"], both[0]["left_out"]
        other, linux = pack(game(more={"application/config/name": "Another"})), fixtures.exe()
        for what, name, data, more, unsure in (
                ("a helper", "crashpad_handler.exe", fixtures.exe(), [], True),
                ("the same game", "Hero (1).exe", embedded(game()), [], False),
                ("the same game for Linux", "Hero.x86_64", embedded(game(a___txt=b"x"), program=linux), [], False),
                ("an add-on of its own", "dlc1.pck", other, ["dlc1.pck"], True)):
            for folder in ("Hero", "Game"):
                made(folder)
                names, extra = sorted([*more, "voices"]), self.file(f"{folder}/{name}", data)
                with self.subTest(what, folder=folder):
                    self.assertEqual(beside(folder), ([], names) if folder == "Game" and unsure else (names, []))
                extra.unlink()
        names = [f"{i:02}.ogg" for i in range(41)]
        for name in names:
            self.file(f"Hero/{name}", b"")
            self.file(f"Game/{name}", b"")
        self.assertEqual((beside("Hero"), beside("Game")), (([*names, "voices"], []), ([], [*names, "voices"])))

    def test_a_second_game_in_the_folder(self):
        """Nobody knows whose the other files are, so none are taken, and the checklist says which."""
        secret = {"application/config/name": "Secret"}
        encrypted = pack(game(more=secret), file_flags=dict.fromkeys(game(), FILE_ENCRYPTED))
        newer, program = game(version___txt=b"2"), fixtures.exe(sections=[("pck", b"")])
        for what, files, wanted in (
                ("in one file", {"Secret.exe": embedded(game(more=secret))}, []),
                ("another version", {"Hero 2.exe": embedded(newer)}, []),
                ("another version, in two files", {"Hero 2.exe": program, "Hero 2.pck": pack(newer)}, ["Hero 2.pck"]),
                ("for Linux", {"Secret.x86_64": embedded(game(more=secret))}, []),
                ("with an encrypted list", {"Secret.exe": program, "Secret.pck": pack({}, pack_flags=ENCRYPTED)},
                 ["Secret.pck"]),
                ("with encrypted files", {"Secret.exe": program, "Secret.exe.pck": encrypted}, ["Secret.exe.pck"])):
            for folder in ("Hero", "Downloads"):
                shutil.rmtree(self.temp / "Hero", ignore_errors=True)
                shutil.rmtree(self.temp / "Downloads", ignore_errors=True)
                for name, data in {"voices/a.ogg": b"a", **files}.items():
                    self.file(f"{folder}/{name}", data)
                facts = self.identify(self.file(f"{folder}/Hero.exe", embedded(game()))).facts
                with self.subTest(what, folder=folder):
                    self.assertEqual((facts["beside"], facts["around"], facts["left_out"]),
                                     ([], [], [*wanted, "voices"] if folder == "Hero" else []))

    def test_a_folder_for_all_games(self):
        """Its name says nothing about this game, but what lies there may be anybody's."""
        for folder in ("Games", "My Games", "Windows Games", "游戏", "遊戲", "ゲーム", "게임"):
            self.file(f"{folder}/diary.docx", b"")
            found = self.identify(self.file(f"{folder}/Hero.exe", embedded(game())))
            self.assertEqual((found.facts["around"], found.facts["left_out"]), ([], ["diary.docx"]), folder)
        for name, wanted in (("Other/Other.exe", []), ("Other/data.pck", []), ("levels/1.txt", ["levels"])):
            shutil.rmtree(self.temp / "New", ignore_errors=True)
            self.file(f"New/{name}", b"")
            facts = self.identify(self.file("New/Hero.exe", embedded(game()))).facts
            self.assertEqual(facts["around"], wanted, "a folder with a program is another game's")
        titled = {"application/config/name": "Hungry games"}
        self.file("Hungry Games/a.txt", b"")
        found = self.identify(self.file("Hungry Games/Game.exe", embedded(game(more=titled))))
        self.assertEqual(found.facts["around"], ["a.txt"], "but this is the game's name")

    def test_the_game_s_name_and_the_folder_s(self):
        for title, folder, program, same in (
                ("归途", "归途", "Godot", True), ("归途", "归途 v1.2", "Godot", True), ("夜", "夜", "Godot", True),
                ("归途", "旅途", "Godot", False), ("归途", "归途", "归途", True), ("夜", "夜晚的照片", "Godot", False),
                ("Go", "Go", "Go", True), ("Go", "Go v1.2 (win)", "x", True), ("Go", "Good old things", "Go", False),
                ("Hero", "My Hero 2", "x", True), ("夏の庭", "Hero (2)", "Hero", True), ("夏の庭", "Hero", "x", False),
                ("Game", "Game stuff", "Game", False), ("New Game Project", "New Game Project", "Game", True),
                ("Winter", "win", "x", False), ("Hero: One?", "Hero One", "x", True)):
            self.assertEqual(godot._named(folder, title, program), same, (title, folder, program))

    def test_the_advice_works(self):
        """When somebody does what the checklist says, the files that were left out are in the app."""
        def needs(chosen):
            found = self.identify(chosen)
            found.app_name = "Hero"
            return found, {need.id: need for need in godot.needs(found, {})}
        second = {"Secret.exe": embedded(game(more={"application/config/name": "Secret"}))}
        for number, (folder, title, exe, more) in enumerate((
                ("夏日花园", "Hero", "Hero.exe", {}), ("Hero", "Hero", "Hero.exe", second),
                ("Game", "归途", "Game.exe", {f"{i}.txt": b"" for i in range(41)}), ("Games", "Go", "Game.exe", {}),
                ("Win", "Hero: One?", "a.exe", {"vcredist_x64.exe": fixtures.exe()}),
                ("Game", "New Game Project", "Game.exe", {"setup.exe": fixtures.exe()}))):
            files = {exe: embedded(game(more={"application/config/name": title})), "voices/a.ogg": b"a",
                     "Read me. First.dat": b"b", **more}
            for name, data in files.items():
                self.file(f"{number}/{folder}/{name}", data)
            with self.subTest(folder, title=title):
                found, said = needs(self.temp / f"{number}/{folder}/{exe}")
                self.assertEqual((said["left-out"].status, "files" in said), ("warning", False))
                self.assertIn("voices", said["left-out"].files)
                name = re.search("a new folder called “(.*)”, put only the game and its", said["left-out"].summary)[1]
                for file in (exe, *said["left-out"].files):
                    (self.temp / f"new/{number}/{name}").mkdir(parents=True, exist_ok=True)
                    (self.temp / f"{number}/{folder}/{file}").rename(self.temp / f"new/{number}/{name}/{file}")
                found, after = needs(self.temp / f"new/{number}/{name}")
                self.assertEqual((after["files"].status, after["files"].files, "left-out" in after),
                                 ("ready", said["left-out"].files, False))
        chinese = language.translate(said["left-out"].summary, "zh-Hans")
        self.assertRegex(chinese, "^游戏旁边的其他文件不会放进 App：Read me. First.dat, voices。.*“New Game Project”.*。$")
        self.assertNotIn("the game", chinese)

    def test_saves_beside_the_program(self):
        for name, warned in (("saves/1.sav", 1), ("Save/1.sav", 1), ("save", 0), ("saved/1.sav", 0)):
            for folder in ("Hero", "Stuff", "Downloads"):
                self.file(f"{name}/{folder}/{name}", b"")
                found = self.identify(self.file(f"{name}/{folder}/Hero.exe", embedded(game())))
                said = [need.status for need in godot.needs(found, {}) if "keeps its saves there" in need.summary]
                self.assertEqual(said, ["warning"] * warned if folder != "Downloads" else [], (folder, name))

    def test_what_is_opened_beside_the_game(self):
        """Not every film on the Desktop: macOS would fetch those that are only in iCloud."""
        hero = self.file("Stuff/Hero.exe", embedded(game()))
        for name in ("film.mp4", "letter.docx", "noname", "a.zip", "b.exe", "c.pck", "d.x86_64", "e.app/x"):
            self.file(f"Stuff/{name}", b"x")
        os.mkfifo(self.temp / "Stuff/pipe.pck")
        os.mkfifo(self.temp / "Stuff/pipe")
        (self.temp / "Stuff/link").symlink_to("/nowhere/x")
        away = self.file("Stuff/away.exe", b"x")
        os.chflags(away, stat.UF_HIDDEN)  # stands for macOS's own mark, which only macOS can set
        for folder, wanted in (("Stuff", ["b.exe", "c.pck", "d.x86_64"]), ("Downloads", ["c.pck"])):
            hero.parent.rename(self.temp / folder)
            hero = self.temp / folder / "Hero.exe"
            with mock.patch.object(godot, "IN_ICLOUD", stat.UF_HIDDEN), \
                    mock.patch.object(godot, "Pack", wraps=Pack) as opened:
                facts = self.identify(hero).facts
            self.assertEqual([call[0][0].name for call in opened.call_args_list], ["Hero.exe", *wanted])
            self.assertEqual(facts["unreadable"], ["link", "pipe", "pipe.pck"] if folder == "Stuff" else [])

    def test_files_that_cant_be_read_beside_the_game(self):
        """They are left out, and the checklist says so. Before, they stopped the whole conversion."""
        exe = self.file("Hero/Hero.exe", embedded(game()))
        (self.temp / "Hero/latest").symlink_to("/nowhere/x")
        closed = self.file("Hero/closed.txt", b"x")
        closed.chmod(0)
        self.file("Hero/open.txt", b"x")
        found = self.identify(exe)
        said = {need.id: need for need in godot.needs(found, {})}
        self.assertEqual((said["files"].files, said["unreadable"].files, said["unreadable"].status),
                         (["open.txt"], ["closed.txt", "latest"], "warning"))
        self.assertTrue((self.build(exe).macos / "open.txt").is_file())

    def test_what_cant_be_copied_in_a_folder_beside_the_game(self):
        """The same in a folder that is taken along: the check knows what the copy will leave out."""
        exe, voices = self.file("Hero/Hero.exe", embedded(game())), self.temp / "Hero/voices"
        for name in ("a", "more/b", "more/closed", "locked/c", "elsewhere/d"):
            self.file(f"Hero/voices/{name}" if name[0] != "e" else name, b"x")
        for name, to in (("dead", "/nowhere/x"), ("more/out", "../../../elsewhere"), ("full", str(voices / "a")),
                         ("same", "more/b")):
            (voices / name).symlink_to(to)
        (voices / "more/closed").chmod(0)
        (voices / "locked").chmod(0)
        self.addCleanup((voices / "locked").chmod, 0o755)
        said = {need.id: need for need in godot.needs(self.identify(exe), {})}
        bad = [f"voices/{name}" for name in ("dead", "full", "locked", "more/closed", "more/out")]
        self.assertEqual((said["files"].files, said["unreadable"].status, said["unreadable"].files),
                         (["voices"], "warning", bad))
        self.assertRegex(language.translate(said["unreadable"].summary, "zh-Hans"), "^游戏旁边.*：voices/dead, .*。$")
        app = self.build(exe)
        self.assertEqual(sorted(p.relative_to(app.resources).as_posix() for p in (app.resources / "voices").rglob("*")),
                         ["voices/a", "voices/more", "voices/more/b", "voices/same"])
        macapp.sign(app.path)

    def test_a_pack_of_another_program(self):
        """Also when nobody can tell what is in it. The rest of the game's own folder is taken along."""
        exe, secret = self.file("Hero/Hero.exe", embedded(game())), pack(game())
        self.file("Hero/Secret.exe", fixtures.exe(sections=[("pck", b"")]))
        self.file("Hero/voices/a", b"a")
        for what, data in (("newer", b"GDPC" + struct.pack("<4I", 9, 5, 0, 0) + bytes(99)), ("cut off", secret[:200]),
                           ("a format of its makers", b"XXXX" + bytes(5000))):
            self.file("Hero/Secret.pck", data)
            facts = self.identify(exe).facts
            self.assertEqual((facts["beside"], facts["around"], facts["left_out"]),
                             ([], ["voices"], ["Secret.pck"]), what)
        self.file("Hero/more.pck", pack({"a.txt": b"x"}))
        found = self.identify(exe)
        said = {need.id: need for need in godot.needs(found, {})}
        self.assertIn("put only the game and its files into it, these too,", said["left-out"].summary)
        for name in ("Hero.exe", *said["files"].files, *said["left-out"].files):  # what the sentence says
            (self.temp / "new" / found.facts["own_name"]).mkdir(parents=True, exist_ok=True)
            (self.temp / "Hero" / name).rename(self.temp / "new" / found.facts["own_name"] / name)
        after = {need.id: need.files for need in godot.needs(self.identify(self.temp / "new"), {})}
        self.assertEqual((sorted(after["files"]), "left-out" in after), (["Secret.pck", "more.pck", "voices"], False))

    def test_the_game_s_program_for_linux(self):
        """The checklist names what gets into the app. A program without an ending only stays out when the app's own has
        that name."""
        for name, wanted in (("Hero", []), ("归途", ["归途"])):
            exe = self.file(f"{name}/{name}.exe", embedded(game(more={"application/config/name": name})))
            self.file(f"{name}/{name}", b"\x7fELF")
            found, app = self.identify(exe), self.build(exe, name=name)
            said = [need.files for need in godot.needs(found, {}) if need.id == "files"]
            self.assertEqual(said, [wanted] if wanted else [], "and there is no line without a name")
            self.assertEqual([path.name for path in app.resources.iterdir() if path.suffix != ".pck"], wanted)
            shutil.rmtree(app.path)

    def test_names_that_the_program_would_have(self):
        """The app's program, and the pack that is named after it, get another name than what the game brings."""
        for name, program in (("Hero/a.txt", "Godot"), ("Hero.pck", "Godot"), ("hero", "Hero")):
            exe = self.file("Hero/Hero.exe", embedded(game()))
            self.file(f"Hero/{name}", pack({"a.txt": b"x"}))
            app = self.build(exe, name="Hero")
            self.assertEqual((app.executable, (app.resources / f"{program}.pck").is_file()), (program, True), name)
            there = app.macos / name
            self.assertEqual(there.read_bytes()[:4] == b"GDPC", name != "hero", name)
            shutil.rmtree(app.path)
            shutil.rmtree(exe.parent)

    def test_damaged_files_are_a_warning(self):
        data = embedded(game(a___txt=b"0123456789"))
        self.build(self.file("a.exe", data.replace(b"0123456789", b"0123456780")))
        self.assertEqual(len(self.ctx.warnings), 1)
        self.assertIn("1 of the game's 4 files", self.ctx.warnings[0])

    def test_a_bad_copy_is_an_error(self):
        def bad_disk(pack_, dst, progress=None):
            whole(pack_, dst, progress)
            dst.write_bytes(dst.read_bytes().replace(b"0123456789", b"012345678?"))
        whole = Pack.write
        with mock.patch.object(Pack, "write", bad_disk), self.assertRaises(godot.TransferError):
            self.build(self.file("a.exe", embedded(game(a___txt=b"0123456789"))))

    def test_icons(self):
        """The first of: the project's Mac icon, its Windows icon, the .exe's (unless it is Godot's own), the project's
        picture, the .exe's in any case, the engine's when there is no .exe."""
        red, green, blue = (fixtures.png(64, (*colour, 255)) for colour in ((255, 0, 0), (0, 255, 0), (0, 0, 255)))
        both = {"application/config/icon": "res://p.png", "application/config/windows_native_icon": "res://w.png"}

        def icon(product, settings, alone=False, **files):
            exe = fixtures.exe(sections=[("pck", bytes(8))], icons=[(64, 32, green)], version={"ProductName": product})
            files = game(more=settings, **files)
            app = self.build(self.file("alone.pck", pack(files)) if alone else
                             self.file("a.exe", embedded(files, program=exe)))
            data = (app.resources / "AppIcon.icns").read_bytes()
            shutil.rmtree(app.path)
            return next((name for name, png in (("red", red), ("green", green), ("blue", blue)) if png in data), data)
        self.assertEqual(icon("Mine", both, p___png=red, w___png=blue), "blue")
        self.assertEqual(icon("Mine", {"application/config/icon": "res://p.png"}, p___png=red), "green")
        self.assertEqual(icon("Godot Engine", {"application/config/icon": "res://p.png"}, p___png=red), "red")
        self.assertEqual(icon("Godot Engine", {}), "green")
        self.assertEqual(icon("", {}, alone=True), b"icns-of-the-engine")

    def test_playing_without_converting(self):
        for signature in (b"", b"certificate"):
            work = self.temp / f"work{len(signature)}"
            work.mkdir()
            exe = self.file("a.exe", embedded(game(), signature=signature))
            found = self.identify(exe)
            how = godot.run(found, self.runtime, self.temp / "saves", work)
            self.assertEqual(subprocess.run(how.argv, capture_output=True).stdout, b"engine\n")
            data = Path(how.argv[0]).parents[1] / "Resources/a.pck"
            self.assertFalse(data.is_symlink())  # a game that writes to its own pack doesn't change the user's
            with Pack(data) as copy:  # the whole .exe, where the engine can use it
                self.assertEqual((copy.damaged(), copy.embedded), ([], not signature))


# ---- the real engine ------------------------------------------------------------------------------------------------
RUNTIMES = os.environ.get("GAMETRANSFER_TEST_RUNTIMES")
# A game that keeps its progress beside its program, as some do on Windows
KEEPER = b"""extends Node

func _ready():
\tvar here = OS.get_executable_path().get_base_dir()
\tvar level = FileAccess.get_file_as_string(here + "/progress.txt")
\tprint("LEVEL ", level.length(), " GIFT ", FileAccess.file_exists(here + "/gift.txt"))
\tFileAccess.open(here + "/progress.txt", FileAccess.WRITE).store_string(level + "x")
\tFileAccess.open(here + "/maps/1.txt", FileAccess.WRITE).store_string("changed")
\tDirAccess.remove_absolute(here + "/gift.txt")
\tFileAccess.open("user://slot1", FileAccess.WRITE).store_string("saved")
\tget_tree().quit()
"""
SCENE = b"""[gd_scene load_steps=2 format=3]
[ext_resource type="Script" path="res://main.gd" id="1"]
[node name="Main" type="Node"]
script = ExtResource("1")
"""


def unseen(folder, play=godot.run):
    """In place of godot.run: a game that is played has no protection. Here macOS keeps it from the screen and the sound
    system, and the engine doesn't ask for them."""
    def run_quietly(*args):
        how, profile, nowhere = play(*args), folder / "protection.sb", folder / "nowhere"
        profile.write_text(boot.profile_text("a test") + boot.NO_SOUND + boot.NO_SCREEN)
        how.argv = boot.sandboxed(profile, paths.real_home(), nowhere, nowhere, nowhere) + how.argv
        how.argv += ["--headless", "--audio-driver", "Dummy"]
        return how
    return mock.patch.object(godot, "run", run_quietly)


@unittest.skipUnless(RUNTIMES and list(Path(RUNTIMES).glob("godot/4.6.1-stable*")), "GAMETRANSFER_TEST_RUNTIMES has no "
                                                                                    "Godot 4.6.1")
class RealEngineTests(Files):
    """Nothing here may open a window or play a sound: somebody may be using this Mac."""
    def test_a_game_that_writes_beside_its_program(self):
        (self.temp / "data").mkdir()
        (self.temp / "data/runtimes").symlink_to(Path(RUNTIMES).resolve())
        files = {"main.tscn": SCENE, "main.gd": KEEPER, "project.binary": project({
            "application/config/name": "Keeper", "application/run/main_scene": "res://main.tscn"})}
        folder = self.file("Keeper/Keeper.exe", embedded(files, KINDS[-2])).parent
        self.file("Keeper/maps/1.txt", b"map")
        self.file("Keeper/gift.txt", b"gift")
        before = {path: path.read_bytes() for path in folder.rglob("*") if path.is_file()}
        for level in (0, 1):
            events = []
            with unseen(self.temp):
                code, lines, _seconds = run.play(folder, emit=events.append, limit=40)
            said = [line for line in lines if line.startswith("LEVEL")]
            self.assertEqual((code, said), (0, [f"LEVEL {level} GIFT {str(not level).lower()}"]), lines)
            self.assertIn("beside its program: ", events[-1]["message"])
        support = self.temp / "home/Library/Application Support"
        kept = support / "Game Transfer/Beside the program/Keeper"
        self.assertEqual([(kept / name).read_text() for name in ("progress.txt", "maps/1.txt")], ["xx", "changed"])
        self.assertEqual((support / "Godot/app_userdata/Keeper/slot1").read_text(), "saved")
        self.assertEqual({path: path.read_bytes() for path in folder.rglob("*") if path.is_file()}, before)


# ---- a real game ----------------------------------------------------------------------------------------------------
@unittest.skipUnless(os.environ.get("GAMETRANSFER_TEST_GODOT_GAME"), "GAMETRANSFER_TEST_GODOT_GAME names no game")
class RealGameTests(unittest.TestCase):
    def setUp(self):
        self.path = Path(os.environ["GAMETRANSFER_TEST_GODOT_GAME"]).expanduser()

    def test_read(self):
        found, backend = detect.identify(self.path)
        self.assertIs(backend, godot)
        self.assertEqual(found.problems, [])
        with Pack(found.facts["pack"]) as whole:
            self.assertGreater(whole.checkable(), 10)
            self.assertEqual(whole.damaged(), [])
            self.assertIsNotNone(whole.resolve(whole.settings().get("application/run/main_scene")))

    @unittest.skipUnless(RUNTIMES, "GAMETRANSFER_TEST_RUNTIMES names no cache")
    def test_play(self):
        about = os.stat(self.path)
        with tempfile.TemporaryDirectory() as home:
            env = {"HOME": home, "CFFIXED_USER_HOME": home}
            real = pipeline.Context.__init__

            def with_cache(ctx, *args, **more):
                real(ctx, *args, **dict(more, runtimes=RUNTIMES))
            with mock.patch.dict(os.environ, env), mock.patch.object(pipeline.Context, "__init__", with_cache), \
                    unseen(Path(os.path.realpath(home))):
                code, lines, _seconds = run.play(self.path, limit=8)
        self.assertTrue(code is None and any("Godot Engine v" in line for line in lines), (code, lines[-5:]))
        self.assertEqual((os.stat(self.path).st_mtime_ns, os.stat(self.path).st_size), (about.st_mtime_ns, about.st_size))


if __name__ == "__main__":
    unittest.main()
