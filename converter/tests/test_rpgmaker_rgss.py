"""RPG Maker XP, VX and VX Ace: games made up here, with scripts of our own. No game files, no network, no engine.

The Ruby scripts that we put into the apps are run by macOS's own Ruby, with stand-ins for mkxp-z's functions. With
GAMETRANSFER_TEST_RUNTIMES (a runtimes cache that has mkxp-z, made by scripts/build_mkxpz.sh) small games are also
converted and really played, with an empty home folder, without a window and without sound."""
import gzip
import json
import os
import plistlib
import re
import shutil
import struct
import subprocess
import tempfile
import unicodedata
import unittest
import zlib
from pathlib import Path
from unittest import mock

import fixtures
from gametransfer import boot, convert, detect, macapp, paths, pipeline, run
from gametransfer.engines import rpgmaker_rgss as rgss
from gametransfer.model import Source, ToolError

RUBY = "/usr/bin/ruby"
RUNTIMES = os.environ.get("GAMETRANSFER_TEST_RUNTIMES")
# RGSS version: (Windows library, ending of the data files, encrypted archive)
KINDS = {1: ("RGSS104E.dll", "rxdata", "Game.rgssad"), 2: ("RGSS202E.dll", "rvdata", "Game.rgss2a"),
         3: ("System\\RGSS301.dll", "rvdata2", "Game.rgss3a")}
PERSIAN = "\u0628\u0627\u0632\u06cc\u200c\u0647\u0627"  # "games": U+200C can't be seen, but for a Mac's disk it counts


# ---- making games ------------------------------------------------------------------------------------------------------
def dump(value):
    """What Ruby's Marshal.dump writes for arrays, whole numbers, bytes (Ruby 1.8's texts) and texts."""
    def number(n):
        if n == 0:
            return b"\0"
        if -124 < n < 123:
            return struct.pack("b", n + 5 if n > 0 else n - 5)
        size = next(s for s in (1, 2, 3, 4) if -(1 << 8 * s) <= n < 1 << 8 * s)
        return struct.pack("b", size if n > 0 else -size) + (n & (1 << 8 * size) - 1).to_bytes(size, "little")

    def part(value):
        if isinstance(value, int):
            return b"i" + number(value)
        if isinstance(value, list):
            return b"[" + number(len(value)) + b"".join(map(part, value))
        data = value if isinstance(value, bytes) else value.encode()
        text = b'"' + number(len(data)) + data
        return text if isinstance(value, bytes) else b"I" + text + number(1) + b":" + number(1) + b"ET"
    return b"\x04\x08" + part(value)


def scripts(**codes):
    """A Scripts file. codes: {name: text or bytes}"""
    packed = {name: zlib.compress(code if isinstance(code, bytes) else code.encode()) for name, code in codes.items()}
    return dump([[1000 + i, name, code] for i, (name, code) in enumerate(packed.items())])


def archive(version, files):
    """The encrypted archive of an RPG Maker, after the public description of its format."""
    def turn(key):
        return (key * 7 + 3) & 0xFFFFFFFF

    def crypt(data, key):
        out = b""
        for at in range(0, len(data), 4):
            out += bytes(a ^ b for a, b in zip(data[at:at + 4], struct.pack("<I", key)))
            key = turn(key)
        return out
    entries = [(name.replace("/", "\\").encode(), data) for name, data in files.items()]
    if version == 3:
        seed = 0x1234
        key = seed * 9 + 3
        at = 12 + sum(16 + len(name) for name, _data in entries) + 4
        table, body = b"", b""
        for i, (name, data) in enumerate(entries, 1):
            table += struct.pack("<4I", (at + len(body)) ^ key, len(data) ^ key, 0x01020304 * i ^ key, len(name) ^ key)
            table += bytes(b ^ key >> 8 * (n % 4) & 255 for n, b in enumerate(name))
            body += crypt(data, 0x01020304 * i)
        return b"RGSSAD\0\x03" + struct.pack("<I", seed) + table + struct.pack("<I", key) + body
    key, out = 0xDEADCAFE, b"RGSSAD\0\x01"
    for name, data in entries:
        out += struct.pack("<I", len(name) ^ key)
        key = turn(key)
        for byte in name:
            out += bytes([byte ^ key & 255])
            key = turn(key)
        out += struct.pack("<I", len(data) ^ key)
        key = turn(key)
        out += crypt(data, key)
    return out


def ini(version, title="A Game", **more):
    library, ending, _archive = KINDS[version]
    lines = ["[Game]", f"Library={library}", f"Scripts=Data\\Scripts.{ending}", f"Title={title}"]
    return "\r\n".join(lines + [f"{key}={value}" for key, value in more.items()]) + "\r\n"


def png(size):
    """A square picture: more red to the right, more green to the bottom."""
    rows = b"".join(b"\0" + bytes(v for x in range(size) for v in (x * 256 // size, y * 256 // size, 99, 255))
                    for y in range(size))
    return b"\x89PNG\r\n\x1a\n" + b"".join(
        struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data)) for kind, data in (
            (b"IHDR", struct.pack(">IIBBBBB", size, size, 8, 6, 0, 0, 0)), (b"IDAT", zlib.compress(rows)), (b"IEND", b"")))


def part(name):
    """One of our scripts that run in front of the game's."""
    return Path(rgss.__file__).with_name(f"rpgmaker_rgss_{name}.rb")


class Games(unittest.TestCase):
    def setUp(self):
        self.temp = Path(os.path.realpath(tempfile.mkdtemp()))
        self.addCleanup(shutil.rmtree, self.temp, ignore_errors=True)
        self.home, self.data = self.temp / "home", self.temp / "data"
        self.home.mkdir()
        env = mock.patch.dict(os.environ, {"HOME": str(self.home), "CFFIXED_USER_HOME": str(self.home),
                                           "GAMETRANSFER_DATA_DIR": str(self.data), "GAMETRANSFER_LANG": "en"})
        env.start()
        self.addCleanup(env.stop)

    def game(self, version=3, name="The Game", settings=None, files=(), packed=False, **codes):
        """A game's folder. settings: its Game.ini, text or bytes; files: {path: bytes}; codes: its scripts."""
        folder = self.temp / name
        ending = KINDS[version][1]
        content = {f"Data/Scripts.{ending}": scripts(**(codes or {"Main": "x = 1"}))}
        settings = ini(version) if settings is None else settings
        outside = {"Game.exe": fixtures.exe(), "Game.ini": settings if isinstance(settings, bytes) else settings.encode()}
        if packed:
            content.update(files)
            outside[KINDS[version][2]] = archive(version, content)
        else:
            outside.update(content)
            outside.update(files)
        for path, data in outside.items():
            path = folder / path
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
        return folder

    def identify(self, path):
        found, backend = detect.identify(path)
        self.assertIs(backend, rgss, found)
        return found

    def runtime(self, runtimes=None):
        """A stand-in for the runtime, normally in the cache: the same files, with a shell script as the program."""
        root = (runtimes or self.data / "runtimes") / "mkxp-z" / rgss.VERSION
        for path, data in {"mkxp-z.app/Contents/MacOS/bundle_mkxp-z": b"#!/bin/sh\necho hello\n",
                           "mkxp-z.app/Contents/Resources/icon.icns": b"icns",
                           "mkxp-z.app/Contents/Info.plist": plistlib.dumps({
                               "CFBundleExecutable": rgss.PROGRAM, "CFBundleIconFile": "icon.icns"}),
                           "stdlib/json.rb": b"# json", "stdlib/arm64-darwin/rbconfig.rb": b"# config",
                           "LICENSE.txt": b"GPL",
                           **{f"scripts/preload/{name}": name.encode() for name in (*rgss.SHIPPED, "kgl2_wrap.rb")}
                           }.items():
            path = root / path
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
        (root / "mkxp-z.app/Contents/MacOS/bundle_mkxp-z").chmod(0o755)
        return root / "mkxp-z.app"

    def contents(self, folder):
        return {str(p.relative_to(folder)): p.read_bytes() for p in folder.rglob("*") if p.is_file()}

    def ruby(self, folder, code, *files, **env):
        """What macOS's own Ruby writes for the code and then the files."""
        done = subprocess.run([RUBY, "-W0", "-e", code + "\n" + "\n".join(f"load {str(f)!r}" for f in files)],
                              cwd=folder, capture_output=True, text=True, timeout=60, env={**os.environ, **env})
        self.assertEqual(done.returncode, 0, done.stderr)
        return done.stdout.splitlines()

    def garbled(self, name, packed=False, change=lambda name: name.encode("cp932").decode("mac_roman"), code="",
                picture=b"fog", music=b"gulls"):
        """A game whose file names a program for unpacking has read in a wrong code page. Its data names the picture, a
        script the music, and the program has the title as its name."""
        folder = self.game(3, name, b"", packed=packed, Main=code + "\nMUSIC = 'Audio/BGM/カモメ'", files={} if packed else {
            "Data/Map001.rvdata2": dump(["霧", 5, [b"title", "もう誰もいない。"]])})
        for path, data in (("Graphics/Pictures/霧.png", picture), ("Audio/BGM/カモメ.mid", music)):
            path = folder / "/".join(map(change, path.split("/")))
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
        (folder / "Game.ini").write_bytes(ini(3, "Game").encode())
        for path in folder.glob("Game.*"):  # the archive has to be called like the program
            path.rename(folder / f"{change('灯台守')}{path.suffix}")
        return folder

    def answered(self):
        """{library: names of the functions that are answered}, as the scripts in ANSWERED noted them."""
        lines = [line.split() for line in (self.home / "answered.txt").read_text().splitlines()]
        return {library.lower(): set(functions) for library, *functions in lines}


# ---- recognising -------------------------------------------------------------------------------------------------------
class RecogniseTests(Games):
    def test_all_three(self):
        for version, name in ((1, "XP"), (2, "VX"), (3, "VX Ace")):
            for packed in (False, True):
                found = self.identify(self.game(version, f"{version}{packed}", packed=packed))
                self.assertEqual((found.engine_name, found.title, found.problems), (f"RPG Maker {name}", "A Game", []))
                self.assertEqual((found.facts["rgss"], found.facts["scripts_read"]), (version, not packed))
                self.assertEqual((found.engine_version, found.exe.name, found.app_name),
                                 (re.search(r"RGSS\d+E?", KINDS[version][0])[0], "Game.exe", "A Game"))
                self.assertEqual(found.support, "experimental")

    def test_title_in_every_encoding(self):
        for title, encoding, letter in (("勇者の試験", "utf-8", ""), ("勇者の試験", "utf-8-sig", ""),
                                        ("勇者の試験", "cp932", "J"), ("冒険の書", "cp932", ""), ("女王の塔", "cp932", ""),
                                        ("冒险与剑", "gbk", "E"), ("女王的游戏", "gbk", ""), ("靈界郵差", "big5", ""),
                                        ("Überraschung", "cp1252", ""), ("용사의 모험", "cp949", "K"),
                                        ("勇者の試験", "utf-16", ""),
                                        # The letter says for which language RPG Maker was made, not the game: many
                                        # Chinese ones were made with the Japanese one
                                        ("カモメ", "cp932", "E"), ("霧", "cp932", "J"), ("紙の船", "cp932", ""),
                                        ("纸船", "gbk", "J"), ("学校", "gbk", "J"), ("學校", "cp950", "J"),
                                        ("안개 등대", "cp949", ""), ("찔레꽃", "cp949", "K"),
                                        ("A Canção", "cp1252", "E"), ("Süße Nüsse", "cp1252", ""),
                                        ("Синий маяк", "cp1251", "E"), ("Тень", "cp1251", ""),
                                        ("Cień księżyca", "cp1250", ""), ("Küçük ışık", "cp1254", "")):
            text = ini(1, title).replace("104E", "104" + letter)
            path = self.game(1, f"{title} {encoding}", text.encode(encoding))
            self.assertEqual(self.identify(path).title, title, encoding)

    def test_the_games_own_texts_tell_its_language(self):
        for title, encoding, text in (("Żółty latawiec", "cp1250", "Dokąd lecą żółte ptaki?"),
                                      ("Küçük ışık", "cp1254", "Çok küçük bir ışık."), ("側邊", "cp950", "從側邊進去。")):
            for version in KINDS:
                folder = self.game(version, f"{title} {version}", ini(version, title).encode(encoding),
                                   {f"Data/Map001.{KINDS[version][1]}": dump([1, ["x", text]])})
                self.assertEqual(self.identify(folder).title, title)
                self.assertEqual((self.identify(folder).facts["encoding"] or "")[-4:], encoding[-4:].replace("p", "P"))
            folder = self.game(1, title, ini(1, title).encode(encoding), Main=f"# {text}\nprint '{text}'")
            self.assertEqual(self.identify(folder).title, title)

    def test_odd_settings_files(self):
        for name, text in (("no line at the end", "[Game]\nLibrary=RGSS301.dll\nTitle=A Game"),
                           ("spaces", " [ Game ] \r\n Library = RGSS301.dll \r\nTitle = A Game\r\n"),
                           ("quotes", '[game]\nLIBRARY="RGSS301.dll"\ntitle="A Game"\n'),
                           ("only the scripts", "[Game]\nScripts=Data\\Scripts.rvdata2\nTitle=A Game\n")):
            found = self.identify(self.game(3, name, text))
            self.assertEqual((found.title, found.facts["scripts"]), ("A Game", "Data/Scripts.rvdata2"), name)

    def test_quotes_in_the_settings_file(self):
        """Windows takes a pair of quotes off when it encloses the whole value."""
        text = ini(3, "{}", RTP='"RPGVXAce"').replace("Data\\Scripts.rvdata2", '"Data\\Scripts.rvdata2"')
        for title, wanted in (('"A Game"', "A Game"), ("'A Game'", "A Game"), ('Story of "Red"', 'Story of "Red"'),
                              ('"Red" is back', '"Red" is back'), ("\"Red'", "\"Red'"), ('""', "quotes")):
            found = self.identify(self.game(3, "quotes", text.format(title)))
            self.assertEqual((found.title, found.problems, found.facts["scripts_read"], found.facts["rtp"]),
                             (wanted, [], True, ["RPGVXAce"]))

    def test_program_with_a_name_of_its_own(self):
        folder = self.game(2, "named", files={"Adventure.exe": fixtures.exe(), "Adventure.ini": ini(2, "Mine").encode()})
        found = self.identify(folder / "Adventure.exe")
        self.assertEqual((found.title, found.facts["name"], found.exe.name), ("Mine", "Adventure", "Adventure.exe"))

    def test_only_the_archive(self):
        folder = self.game(3, packed=True)
        (folder / "Game.ini").unlink()
        found = self.identify(folder)
        self.assertEqual((found.engine, found.title, found.problems), ("rpgmaker-ace", "The Game", []))

    def test_no_scripts(self):
        folder = self.game(1)
        (folder / "Data/Scripts.rxdata").unlink()
        self.assertIn("The game's scripts (Data/Scripts.rxdata) are missing", self.identify(folder).problems[0])

    def test_other_games(self):
        for name, files in (("2000", {"RPG_RT.ini": b"[RPG_RT]\nGameTitle=x\n", "RPG_RT.exe": b"MZ"}),
                            ("other", {"Game.ini": b"[Game]\nTitle=x\n"}), ("odd", {"Game.ini": bytes(range(256))}),
                            ("folder", {"Game.ini/x": b""})):
            for path, data in files.items():
                (self.temp / name / path).parent.mkdir(parents=True, exist_ok=True)
                (self.temp / name / path).write_bytes(data)
            self.assertIsNone(rgss.inspect(Source(self.temp / name)), name)


# ---- reading scripts ---------------------------------------------------------------------------------------------------
class MarshalTests(unittest.TestCase):
    def test_what_ruby_writes(self):
        for data, value in ((b"i\0", 0), (b"i\x06", 1), (b"i\x7f", 122), (b"i\x01\x7b", 123), (b"i\x02\x2c\x01", 300),
                            (b"i\xfa", -1), (b"i\x80", -123), (b"i\xff\x84", -124), (b"i\xfe\x7f\xff", -129),
                            (b"i\x04\xff\xff\xff\x3f", 2 ** 30 - 1), (b"l+\x07\x00\x00\x00\x40", 2 ** 30),
                            (b"l-\x07\x00\x00\x00\x40", -2 ** 30), (b'"\x08abc', b"abc"),
                            (b'I"\x07\xc3\xa9\x06:\x06ET', "é".encode()),
                            (b'I"\x06a\x06:\x0dencoding"\x0eShift_JIS', b"a"),
                            (b'[\x08"\x06a@\x06i\x07', [b"a", b"a", 2]), (b"[\x070T", [None, True]),
                            (b'[\x07I"\x06a\x06:\x06ETI"\x06b\x06;\0T', [b"a", b"b"])):
            self.assertEqual(rgss.marshal(b"\x04\x08" + data), value, data)
        for value in (0, 5, 122, 123, -123, -124, 65535, -65536, 2 ** 24, [1, ["ä", [b"x" * 500]], -7]):
            wanted = json.loads(json.dumps(value, default=bytes.decode))
            got = rgss.marshal(dump(value))
            self.assertEqual(json.loads(json.dumps(got, default=bytes.decode)), wanted)

    def test_nothing_else_is_read(self):
        for data in (b"o:\x08Foo\0", b"c\x08Foo", b'u:\x08Foo\x06a', b"@\x06", b";\0", b"[\x7f", b"", b'"\xfa',
                     b"[\x06" * 5000):
            with self.assertRaises(rgss.NotReadable):
                rgss.marshal(b"\x04\x08" + data)
        with self.assertRaises(rgss.NotReadable):
            rgss.marshal(b"PK\x03\x04")
        whole = scripts(Main="puts 1", Other="x" * 400)
        for end in range(len(whole)):
            with self.assertRaises(rgss.NotReadable):
                rgss.marshal(whole[:end])


class ScriptReadingTests(Games):
    def look(self, code, **more):
        return self.identify(self.game(3, "look", Main=code, **more)).facts

    def test_what_only_works_on_windows(self):
        facts = self.look("""
            a = Win32API.new('user32', 'GetAsyncKeyState', 'i', 'i')
            b = Win32API.new("user32.dll", "SetWindowPos", "l", "l")
            c = Win32API.new 'kernel32', 'GetPrivateProfileStringA', 'pppplp', 'l'
            d = Win32API.new('System/fmodex', 'FMOD_System_Create', 'p', 'l')
            # e = Win32API.new('gdi32', 'OnlyInAComment', 'p', 'l')
            =begin
            f = Win32API.new('gdi32', 'AlsoInAComment', 'p', 'l')
            =end
            """.replace("            ", ""))
        self.assertEqual((facts["windows_functions"], facts["windows_libraries"]), (["SetWindowPos"], ["System/fmodex"]))
        self.assertFalse(facts["uses_dl"])
        move = "MOVE = Win32API.new('kernel32', 'RtlMoveMemory', 'pii', 'i')\n"
        self.assertEqual(self.look(move + "MOVE.call(data, object_id * 2 + 16, 4)")["windows_functions"], [])
        self.assertEqual(self.look(move + "MOVE.call(data, 0x10001000, 4)")["windows_functions"], ["RtlMoveMemory"])
        for library, function, told in (
                ("user32.DLL", "FindWindow", ""), ("KERNEL32", "GetPrivateProfileIntA", ""),
                ("winmm", "timeGetTime", ""), (r"C:\\WINDOWS\\system32\\user32.dll", "GetFocus", ""),
                ("System/KGL2.klib", "kglLoad", ""), ("user32", "GetTickCount", "functions"),
                ("kernel32", "GetPrivateProfileStringW", "functions"), ("user32", "GetKeyStates", "functions"),
                ("kernel32", "_lopen", "functions"), ("System/bass.DLL", "BASS_Init", "libraries"),
                ("7z.dll", "SevenZip", "libraries")):
            facts = self.look(f'x = Win32API.new("{library}", "{function}", "l", "l")')
            self.assertEqual([facts["windows_functions"], facts["windows_libraries"]],
                             [[function] if told == "functions" else [], [library] if told == "libraries" else []])
            self.assertEqual(facts["uses_lights"], "KGL2" in library)
        self.assertTrue(self.look("require 'dl/import'")["uses_dl"])
        self.assertTrue(self.look("x = DL::CPtr.new(1)")["uses_dl"])
        self.assertFalse(self.look("HDL::X.new; MODEL.new")["uses_dl"])
        place = "x = DL::CPtr.new(DL.malloc(256), 256)"  # works in VX Ace, whose Ruby had it
        self.assertFalse(self.look(place)["uses_dl"])
        self.assertTrue(self.look(place + "\ny = DL::CPtr.new(5)")["uses_dl"])
        self.assertTrue(self.identify(self.game(1, "place", Main=place)).facts["uses_dl"])

    def test_damaged_scripts(self):
        folder = self.game(3)
        (folder / "Data/Scripts.rvdata2").write_bytes(b"nothing useful")
        self.assertFalse(self.identify(folder).facts["scripts_read"])
        (folder / "Data/Scripts.rvdata2").write_bytes(dump([[1, "a", b"not packed"], 5, [2, "b", zlib.compress(b"ok")]]))
        self.assertEqual(self.identify(folder).facts["script_count"], 1)


# ---- the checklist -----------------------------------------------------------------------------------------------------
class NeedsTests(Games):
    def needs(self, folder, config=None):
        return {need.id: need for need in rgss.needs(self.identify(folder), config or {})}

    def test_runtime(self):
        folder = self.game()
        need = self.needs(folder)["mkxp-z"]
        self.assertEqual((need.status, need.blocking, need.overridable, need.action.kind),
                         ("missing", True, False, "tool"))
        self.assertIn(f'scripts/build_mkxpz.sh "{self.data}/runtimes/mkxp-z/{rgss.VERSION}"', need.action.instructions)
        with self.assertRaises(ToolError):
            rgss.prepare(self.identify(folder), pipeline.Context(self.temp))
        app = self.runtime()
        self.assertEqual(self.needs(folder)["mkxp-z"].status, "ready")
        self.assertEqual(rgss.prepare(self.identify(folder), pipeline.Context(self.temp)), app)

    def test_runtime_in_the_standalone_app(self):
        folder, inside = self.game(), self.temp / "GameTransfer.app/Contents/Resources"
        with mock.patch.object(paths, "ROOT", inside):
            self.assertEqual(self.needs(folder)["mkxp-z"].status, "missing")
            app = self.runtime(inside / "runtimes")
            before = self.contents(inside)
            self.assertEqual(self.needs(folder)["mkxp-z"].status, "ready")
            self.assertEqual(rgss.prepare(self.identify(folder), pipeline.Context(self.temp)), app)
            report = convert.convert(folder, self.temp / "out", test="off")
            self.assertEqual(report["result"], "built", report)
            self.assertEqual(self.contents(inside), before)  # it is signed, so nothing in it may change
            cached = self.runtime()  # one in the cache wins: it can be newer
            self.assertEqual(rgss.prepare(self.identify(folder), pipeline.Context(self.temp)), cached)

    def test_standard_package(self):
        folder = self.game(3, settings=ini(3, RTP="RPGVXAce"))
        self.assertEqual(self.needs(folder)["rtp-RPGVXAce"].status, "missing")
        (self.data / "rtp/RPGVXAce/Graphics").mkdir(parents=True)
        self.assertEqual(self.needs(folder)["rtp-RPGVXAce"].status, "ready")
        shutil.rmtree(self.data)
        (self.temp / "mine/Audio").mkdir(parents=True)
        self.assertEqual(self.needs(folder, {"rtp": {"RPGVXAce": str(self.temp / "mine")}})["rtp-RPGVXAce"].status, "ready")
        self.assertEqual(self.needs(self.game(3, "full", ini(3, RTP="RPGVXAce"), {"Graphics/System/Window.png": b""}))
                         ["rtp-RPGVXAce"].status, "warning")
        self.assertEqual(self.needs(self.game(3, "packed", ini(3, RTP="RPGVXAce"), packed=True))["rtp-RPGVXAce"].status,
                         "warning")
        self.assertEqual(self.needs(self.game(1, "xp", ini(1, RTP1="Standard", RTP2="", RTP3="")))["rtp-Standard"].status,
                         "missing")
        self.assertEqual(list(self.needs(self.game(3, "none", ini(3, RTP="")))), ["mkxp-z"])

    def test_where_a_standard_package_can_be(self):
        """Often it was copied with the folders around it, as it comes out of a zip file or from Windows."""
        game, name = self.identify(self.game(3, settings=ini(3, RTP="RPGVXAce"))), "RPGVXAce"
        for place, chosen in ((self.data / f"rtp/{name}/{name}", None), (self.data / f"rtp/RGSS3/{name}", None),
                              (self.data / f"rtp/Enterbrain/RGSS3/{name}", None), (self.home / "Mine", "~/Mine"),
                              (self.home / f"Mine/{name}", "~/Mine"), (self.home / f"Mine/RGSS3/{name}", "~/Mine"),
                              (self.temp / "x", str(self.temp / "x")), (self.data / f"rtp/{name}", "~/nowhere")):
            (place / "Audio").mkdir(parents=True)
            config = {"rtp": {name: chosen}} if chosen else {}
            self.assertEqual(rgss.rtp_folder(name, config), place)
            self.assertEqual({need.id: need.status for need in rgss.needs(game, config)}[f"rtp-{name}"], "ready")
            shutil.rmtree(place)
        (self.data / "rtp/Graphics").mkdir(parents=True)  # of which package?
        for config in ({}, {"rtp": "~/Mine"}, {"rtp": {name: ""}}, {"rtp": {name: "~/nowhere"}}):
            self.assertIsNone(rgss.rtp_folder(name, config))
            self.assertIsNone(rgss.rtp_folder("/nowhere/*", config))

    def test_what_will_not_work(self):
        needs = self.needs(self.game(1, files={"Audio/BGM/a.wma": b"", "Audio/BGM/b.mp3": b"", "Movies/c.avi": b""},
                                     Main="Win32API.new('user32', 'Foo', 'l', 'l'); Win32API.new('my.dll', 'Bar', '', '')\n"
                                          "require 'DL'.downcase\nDL.malloc(1)"))
        self.assertEqual({k: v.status for k, v in needs.items() if k != "mkxp-z"},
                         dict.fromkeys(("windows", "libraries", "dl", "wma", "videos"), "warning"))
        self.assertEqual((needs["windows"].detail, needs["libraries"].files), ("Foo", ["my.dll"]))
        self.assertEqual((needs["wma"].files, needs["videos"].files), (["Audio/BGM/a.wma"], ["Movies/c.avi"]))
        self.assertEqual(self.needs(self.game(2, "packed", packed=True))["scripts"].status, "optional")

    def test_scripts_that_cant_be_read(self):
        folder = self.game(3)
        (folder / "Data/Scripts.rvdata2").write_bytes(b"nothing useful")
        need = self.needs(folder)["scripts"]
        self.assertEqual(need.status, "warning")
        self.assertIn("scripts (Data/Scripts.rvdata2) can't be read", need.summary)
        shutil.copy(self.game(3, "packed", packed=True) / "Game.rgss3a", folder)
        self.assertIn("encrypted archive", self.needs(folder)["scripts"].summary)


# ---- the app -----------------------------------------------------------------------------------------------------------
class BuildTests(Games):
    def setUp(self):
        super().setUp()
        self.engine = self.runtime()

    def convert(self, folder, **options):
        out = self.temp / "out"
        report = convert.convert(folder, out, test="off", **options)
        self.assertEqual(report["result"], "built", report)
        return Path(report["app"])

    def test_what_gets_into_the_app(self):
        files = {"Graphics/Pictures/a.png": b"png", "Audio/SE/b.ogg": b"ogg", "readme.txt": b"hello", "Fonts/x.ttf": b"",
                 "install me.TTF": b"font", "X.ttf": b"the same again",
                 "System/RGSS301.dll": b"no", "System/keep.dat": b"yes", "Other.exe": b"MZ", "Thumbs.db": b"",
                 "Save01.rvdata2": b"one", "Save02.rvdata2": b"two", "Data/Save_help.rvdata2": b"data",
                 "saves.txt": b"no save"}
        folder = self.game(3, settings=ini(3, "勇者の試験"), files=files)
        before = self.contents(folder)
        app = self.convert(folder)
        self.assertEqual(sorted(self.contents(app / "Contents/Game")), [
            "Audio/SE/b.ogg", "Data/Save_help.rvdata2", "Data/Scripts.rvdata2", "Fonts/install me.TTF", "Fonts/x.ttf",
            "Game.ini", "Graphics/Pictures/a.png", "System/keep.dat", "X.ttf", "install me.TTF", "mkxp.json",
            "readme.txt", "saves.txt"])
        resources = self.contents(app / "Contents/Resources")
        for name in ("ruby_classic_wrap.rb", "compat.rb", "oldruby.rb", "saves.rb", "test.rb", "ruby/json.rb"):
            self.assertIn(f"game-transfer/{name}", resources)
        self.assertEqual(resources["mkxp-z license.txt"], b"GPL")
        saves = self.home / "Library/Application Support/Game Transfer/Saves/勇者の試験"
        self.assertEqual(self.contents(saves), {"Save01.rvdata2": b"one", "Save02.rvdata2": b"two"})
        self.assertEqual(macapp.info(app)["GameTransferSaves"], "~/Library/Application Support/Game Transfer/Saves/勇者の試験")
        subprocess.run(["/usr/bin/codesign", "--verify", "--deep", "--strict", str(app)], check=True)
        self.assertEqual(self.contents(folder), before)

    def test_every_folder_gets_into_the_app(self):
        """Games save in folders of their own and stop when one is missing."""
        folder = self.game(3, files={
            "System/RGSS301.dll": b"no", "Save/.DS_Store": b"", "Save/Deep/Thumbs.db": b"", "Notes/desktop.ini": b"",
            "Audio/BGM/._a.ogg": b"", "Tools.exe/readme.txt": b"a folder", "Data/__MACOSX/._x": b"", "__MACOSX/x": b""})
        (folder / "Empty/Deep").mkdir(parents=True)
        inside = self.convert(folder) / "Contents/Game"
        self.assertEqual(sorted(str(p.relative_to(inside)) for p in inside.rglob("*") if p.is_dir()), [
            "Audio", "Audio/BGM", "Data", "Empty", "Empty/Deep", "Notes", "Save", "Save/Deep", "System", "Tools.exe"])
        self.assertEqual(sorted(self.contents(inside)), [
            "Data/Scripts.rvdata2", "Game.ini", "Tools.exe/readme.txt", "mkxp.json"])

    def test_settings(self):
        (self.data / "rtp/RPGVXAce/Graphics").mkdir(parents=True)
        folder = self.game(3, settings=ini(3, "É 試験 😀", RTP="RPGVXAce"), Main="Win32API.new('KGL2.klib', 'x', '', '')")
        app = self.convert(folder)
        settings = json.loads((app / "Contents/Game/mkxp.json").read_text(encoding="utf-8"))
        ours = "game-transfer/"
        self.assertEqual(settings["preloadScript"], [ours + name for name in (
            "ruby_classic_wrap.rb", "mkxp_wrap.rb", "win32_wrap.rb", "kgl2_wrap.rb", "compat.rb", "oldruby.rb",
            "saves.rb", "test.rb")])
        for name in settings["preloadScript"]:
            self.assertTrue((app / "Contents/Resources" / name).is_file(), name)
        for name in settings["rubyLoadpath"] + settings["RTP"]:
            self.assertTrue((app / "Contents/Game" / name).is_dir(), name)
        self.assertEqual((settings["rgssVersion"], settings["execName"], settings["windowTitle"]), (3, "Game", "É 試験 😀"))
        self.assertEqual(settings["gameTransfer"]["saves"], f"~/Library/Application Support/{settings['dataPathOrg']}/"
                                                            f"{settings['dataPathApp']}")
        for encoding, name in (("gbk", "GBK"), ("cp932", "Windows-31J"), ("utf-8", None)):
            title = {"gbk": "泉之尽头", "cp932": "勇者の試験", "utf-8": "Abc"}[encoding]
            app = self.convert(self.game(3, encoding, ini(3, title).encode(encoding)))
            settings = json.loads((app / "Contents/Game/mkxp.json").read_text(encoding="utf-8"))
            self.assertEqual((settings["windowTitle"], settings["gameTransfer"]["encoding"]), (title, name))
        for packed in (False, True):  # scripts in an encrypted archive may use the library for lights, too
            app = self.convert(self.game(3, f"packed {packed}", ini(3, f"Packed {packed}"), packed=packed))
            settings = json.loads((app / "Contents/Game/mkxp.json").read_text(encoding="utf-8"))
            self.assertEqual("game-transfer/kgl2_wrap.rb" in settings["preloadScript"], packed)

    def names(self, folder):
        return {unicodedata.normalize("NFC", name) for name in self.contents(folder)}

    def test_garbled_names(self):
        folder = self.garbled("game")
        before = self.contents(folder)
        game = self.identify(folder)
        self.assertEqual((game.app_name, game.facts["encoding"]), ("灯台守", "Windows-31J"))
        self.assertEqual({need.id: need.status for need in rgss.needs(game, {})}.get("names"), "optional")
        app = self.convert(folder)
        self.assertEqual(self.names(app / "Contents/Game"), {
            "Audio/BGM/カモメ.mid", "Graphics/Pictures/霧.png", "Data/Map001.rvdata2", "Data/Scripts.rvdata2", "mkxp.json",
            "灯台守.ini"})
        self.assertEqual(self.contents(folder), before)

    def test_data_that_cant_be_read(self):
        """A picture whose name has more than a to z makes the converter read the data. The game is still recognised."""
        folder = self.garbled("game", change=str)
        (folder / "Data/Map002.rvdata2").write_bytes(dump(["霧"]))
        (folder / "Data/Map002.rvdata2").chmod(0)
        self.assertEqual(self.identify(folder).engine_name, "RPG Maker VX Ace")

    def test_garbled_names_in_an_encrypted_game(self):
        """There is nothing to compare them with. These are too few to be sure, so the app has both names."""
        folder = self.garbled("game", packed=True)
        self.assertEqual({need.id: need.status for need in rgss.needs(self.identify(folder), {})}["names"], "warning")
        names = self.names(self.convert(folder) / "Contents/Game")
        self.assertLessEqual({"Audio/BGM/カモメ.mid", "Graphics/Pictures/霧.png", "灯台守.rgss3a", "灯台守.ini"}, names)
        self.assertLessEqual({name for name in self.names(folder) if name.startswith(("Audio", "Graphics"))}, names)

    def test_playing_with_garbled_names(self):
        for name, options in (("open", {}), ("encrypted", {"packed": True}), ("right", {"change": str})):
            folder, work = self.garbled(name, **options), self.temp / f"work {name}"
            work.mkdir()
            before = self.contents(folder)
            started = rgss.run(self.identify(folder), self.engine, self.temp / "saves", work)
            settings = json.loads((Path(started.argv[0]).parents[1] / "Game/mkxp.json").read_text(encoding="utf-8"))
            place = Path(settings["gameTransfer"]["game"])
            self.assertEqual(place == folder, name == "right")  # clones are only needed for other names
            self.assertEqual((settings["RTP"], settings["execName"]), (
                [str(place / "灯台守.rgss3a")] * (name == "encrypted") + [str(place)], "灯台守"))
            self.assertTrue((place / "灯台守.rgss3a").is_file() or name != "encrypted")
            self.assertLessEqual({"Audio/BGM/カモメ.mid", "Graphics/Pictures/霧.png"}, self.names(place))
            self.assertEqual(self.contents(folder), before)

    def test_one_folder_for_the_saves(self):
        """The app, our scripts, the engine and playing without an app: all have the same one, whatever the title is."""
        for title, name in (("Quest Ver1.02", "Hero"), ("Game", "Start"), ("a/b: c?", "Game")):
            folder = self.game(3, f"The {name}", files={
                f"{name}.exe": fixtures.exe(), f"{name}.ini": ini(3, title).encode(), "Save01.rvdata2": b"one"})
            app = self.convert(folder / f"{name}.exe")
            settings = json.loads((app / "Contents/Game/mkxp.json").read_text(encoding="utf-8"))
            place = macapp.info(app)["GameTransferSaves"]
            engine = "/".join(["~/Library/Application Support", settings["dataPathOrg"], settings["dataPathApp"]])
            self.assertEqual([settings["gameTransfer"]["saves"], engine, rgss.saves(self.identify(folder / f"{name}.exe")).folder],
                             [place] * 3)
            self.assertEqual(self.contents(paths.expand(place)), {"Save01.rvdata2": b"one"})

    def test_the_settings_file_is_made_readable(self):
        text = "\ufeff[Extra]\r\nKey=1\r\n[Game]\r\nLibrary=RGSS104J.dll\r\nScripts=Data\\Scripts.rxdata\r\nTitle = 冒険の書" \
               "\r\n[Volume]\r\nBGM=80"
        app = self.convert(self.game(1, settings=text.encode("utf-8")))
        self.assertEqual((app / "Contents/Game/Game.ini").read_text(encoding="utf-8"),
                         "[Game]\nTitle=冒険の書\nScripts=Data/Scripts.rxdata\nLibrary=RGSS104J.dll\n[Extra]\nKey=1\n[Volume]\n"
                         "BGM=80\n")

    def test_a_game_made_for_mkxpz(self):
        own = '{ // settings\n "smoothScaling": 3, "windowTitle": "no", "RTP": ["/somewhere"], "x": "//", /* a */\n' \
              ' "preloadScript": ["Scripts/first.rb", "Scripts/missing.rb"], "subImageFix": true, }'
        app = self.convert(self.game(3, files={"mkxp.json": own.encode(), "Scripts/first.rb": b"# first"}))
        settings = json.loads((app / "Contents/Game/mkxp.json").read_text(encoding="utf-8"))
        self.assertEqual((settings["smoothScaling"], settings["subImageFix"], settings["windowTitle"], settings["RTP"]),
                         (3, True, "A Game", []))
        self.assertEqual(settings["preloadScript"][-2:], ["../Game/Scripts/first.rb", "game-transfer/test.rb"])
        self.assertIs(settings["gameTransfer"]["for_mkxpz"], True)  # its scripts are for this Ruby, not for an old one
        app = self.convert(self.game(3, "Another", ini(3, "Another")))
        settings = json.loads((app / "Contents/Game/mkxp.json").read_text(encoding="utf-8"))
        self.assertIs(settings["gameTransfer"]["for_mkxpz"], False)

    def test_files_that_a_game_made_for_mkxpz_names(self):
        """The engine looks for them from the folder it starts in: that is the game's in the app, but not in `play`."""
        own = {"patches": ["Patches/one", 5, "/elsewhere/two"], "midiSoundFont": "Audio/own.sf2"}
        folder = self.game(3, files={"mkxp.json": json.dumps(own).encode(), "Patches/one/x": b"", "Audio/own.sf2": b""})
        (self.temp / "work").mkdir()
        rgss.run(self.identify(folder), self.engine, self.temp / "saves", self.temp / "work")
        for app, place in (self.convert(folder), ""), (self.temp / "work/A Game.app", f"{folder}/"):
            settings = json.loads((app / "Contents/Game/mkxp.json").read_text(encoding="utf-8"))
            self.assertEqual(settings["patches"], [f"{place}Patches/one", "/elsewhere/two"])
            self.assertEqual(settings["midiSoundFont"], f"{place}Audio/own.sf2")

    def test_garbled_files_that_a_game_made_for_mkxpz_names(self):
        """mkxp.json has the right names. The user's folder doesn't, only the copy in the app or the one for `play`."""
        folder, work = self.garbled("game"), self.temp / "work"
        for name in ("先頭.rb", "音源.sf2", "修正.zip"):
            (folder / name.encode("cp932").decode("mac_roman")).write_bytes(b"# first")
        (folder / "mkxp.json").write_text(json.dumps({
            "preloadScript": ["先頭.rb", "missing.rb"], "midiSoundFont": "音源.sf2", "patches": "修正.zip"}))
        before = self.contents(folder)
        work.mkdir()
        started = rgss.run(self.identify(folder), self.engine, self.temp / "saves", work)
        for app, scripts in (self.convert(folder), "../Game/"), (Path(started.argv[0]).parents[2], f"{work}/game/"):
            settings = json.loads((app / "Contents/Game/mkxp.json").read_text(encoding="utf-8"))
            place = scripts.replace("../Game/", "")
            self.assertEqual(settings["preloadScript"][-2], f"{scripts}先頭.rb")
            self.assertNotIn("missing.rb", str(settings["preloadScript"]))
            self.assertEqual((settings["midiSoundFont"], settings["patches"]), (f"{place}音源.sf2", [f"{place}修正.zip"]))
            for name in (settings["midiSoundFont"], *settings["patches"]):
                self.assertTrue((app / "Contents/Game" / name).is_file(), name)
        self.assertEqual(self.contents(folder), before)

    def test_playing_without_converting(self):
        names = ["Save01.rvdata2", unicodedata.normalize("NFD", "セーブ2.rvdata2")]  # as some programs of a Mac write it
        folder = self.game(3, files={**dict.fromkeys(names, b"one"), "My font.otf": b"font"}, packed=False)
        shutil.copy(folder / "Data/Scripts.rvdata2", folder / "Game.rgss3a")
        before, game, work = self.contents(folder), self.identify(folder), self.temp / "work"
        work.mkdir()
        how = rgss.run(game, self.engine, self.temp / "saves", work)
        app = work / "A Game.app"
        self.assertEqual(how.argv, [str(app / "Contents/MacOS/bundle_mkxp-z")])
        self.assertEqual(sorted(self.contents(app / "Contents/Game")), ["Fonts/My font.otf", "Game.ini", "mkxp.json"])
        settings = json.loads((app / "Contents/Game/mkxp.json").read_text(encoding="utf-8"))
        self.assertEqual(settings["RTP"], [str(folder / "Game.rgss3a"), str(folder)])
        self.assertEqual((settings["gameTransfer"]["saves"], settings["gameTransfer"]["game"]),
                         (str(self.temp / "saves"), str(folder)))
        self.assertEqual(sorted(settings["gameTransfer"]["hidden"]), names)
        for name in settings["preloadScript"] + settings["rubyLoadpath"][:1]:
            self.assertTrue(Path(name).is_absolute() and Path(name).exists(), name)
        self.assertEqual(self.contents(folder), before)

    def test_playing_with_a_downloaded_game_transfer(self):
        """macOS marks downloaded files and may refuse to start a program with that mark. The copy of the engine must
        not have it; the user's files keep theirs, also when a link in the game's folder leads to one."""
        def marked(place):
            done = subprocess.run(["/usr/bin/xattr", "-rs", str(place)], capture_output=True, text=True, check=True)
            return {Path(line.rsplit(": ", 1)[0]).name for line in done.stdout.splitlines() if "quarantine" in line}
        folder, work = self.game(3, files={"My font.otf": b"font"}), self.temp / "work"
        (folder / "Linked.ttf").symlink_to(self.temp / "elsewhere.ttf")
        (self.temp / "elsewhere.ttf").write_bytes(b"font")
        for path in (self.engine, self.engine / "Contents/MacOS/bundle_mkxp-z", folder / "My font.otf",
                     self.temp / "elsewhere.ttf"):
            subprocess.run(["/usr/bin/xattr", "-w", "com.apple.quarantine", "0081;0;Test;", str(path)], check=True)
        work.mkdir()
        rgss.run(self.identify(folder), self.engine, self.temp / "saves", work)
        self.assertEqual(sorted(p.name for p in (work / "A Game.app/Contents/Game/Fonts").iterdir()),
                         ["Linked.ttf", "My font.otf"])
        self.assertEqual(marked(work / "A Game.app"), set())
        self.assertEqual(marked(self.engine), {"mkxp-z.app", "bundle_mkxp-z"})
        self.assertEqual((marked(folder), marked(self.temp / "elsewhere.ttf")), ({"My font.otf"}, {"elsewhere.ttf"}))

    def test_a_test_start_without_window_and_sound(self):
        spec = rgss.boot(self.identify(self.game()))
        self.assertEqual((spec.quiet.screen, spec.quiet.env["SDL_VIDEODRIVER"], spec.quiet.engine), (False, "offscreen", None))
        self.assertNotIn("SDL_VIDEODRIVER", spec.env)
        for start in (spec, spec.quiet):  # the launcher of the test mode has the sound: it uses only env
            self.assertEqual((start.mute_env, start.env["GAME_TRANSFER_TEST"]), ({"ALSOFT_DRIVERS": "null"}, "1"))
            self.assertNotIn("ALSOFT_DRIVERS", start.env)

    def test_what_the_test_start_looks_for(self):
        spec = rgss.boot(self.identify(self.game()))
        watcher = boot.Watcher(spec)
        for line, wanted in (("[game-transfer] running", None), ("[game-transfer] message: hello", None),
                             ("fluidsynth: error: Not a SoundFont file", None),
                             ("[game-transfer] message: Unable to find file Graphics/Titles/001.", "standard package"),
                             ("{0003}:9:in `new': No such file or directory - Graphics/x (Errno::ENOENT)", "standard package"),
                             ("in `play': No such file or directory - Audio/BGM/霧 (Errno::ENOENT)", "garbled its name"),
                             ("Message: Script 'Main' line 3: NameError occurred.", "stopped with an error"),
                             ("Message: Unable to load scripts from 'Data/Scripts.rxdata'", "can't be read")):
            watcher.failed.clear()
            watcher._line(line)
            self.assertEqual(len(watcher.failed), 1 if wanted else 0, line)
            self.assertIn(wanted or "", str(watcher.failed))
        self.assertTrue(watcher.complete)


# ---- our Ruby scripts --------------------------------------------------------------------------------------------------
# What mkxp-z provides, just enough for an ordinary Ruby to run our scripts.
STAND_INS = r'''
Encoding.default_external = Encoding.default_internal = "UTF-8"
require "json"
require "zlib"
CFG = JSON.parse(ENV["CFG_TEXT"])
module System
  MOUNTS, LOG = CFG["patches"] + ["."] + CFG["RTP"], []
  FOUND, READ = File.method(:exist?), File.method(:binread)  # as they were before our script changed them
  class << self
    attr_accessor :reloads
    def data_directory(*) ENV["HOME"] + "/wrong/" end
    def puts(*texts) LOG.concat(texts) end
    def mount(path, at = nil, reload = true) MOUNTS << path end
    def unmount(path, reload = true) MOUNTS.delete(path) or raise "#{path} isn't mounted" end
    def reload_cache; self.reloads = reloads.to_i + 1 end
    def desensitize(name) name.sub(/\Adata\//, "Data/") end
    def find(name)
      MOUNTS.map { |m| File.join(m, name) }.find { |file| FOUND.call(file) } or raise(Errno::ENOENT, name)
    end
  end
end
module Kernel
  def load_data(name, raw = false) Marshal.load(System::READ.call(System.find(name))) end
  def save_data(object, name) IO.method(:binwrite).unbind.bind(IO).call(name, Marshal.dump(object)) end
  def msgbox(*texts) $stdout.puts("box: #{texts.join}") end
  module_function :load_data, :save_data, :msgbox
end
class RGSSError < StandardError; end
class SDLError < Exception; end
class Bitmap
  attr_reader :width
  KNOWN = Dir.glob("Graphics/**/*")  # like mkxp-z's list of files, which it makes at the start
  def initialize(name)
    raise Errno::ENOENT, name unless KNOWN.include?(name) || System.reloads.to_i > 1
    @width = System::READ.call(System.find(name))[16, 4].unpack("N")[0]
  end
end
class Picture < Bitmap
  attr_reader :height
  attr_writer :raw_data
  ALL = []
  def raw_data; @raw_data.dup end
  def initialize(width, height, data)
    @width, @height, @raw_data = width, height, data
    ALL << self
  end
  def object_id; 8 * (ALL.index(self) + 1) end  # small numbers, as in mkxp-z's Ruby
end
def ObjectSpace._id2ref(id) id > 0 && Picture::ALL[id / 8 - 1] or raise(RangeError) end
module Graphics
  class << self
    attr_accessor :show_cursor, :display_width, :display_height
  end
end
module Audio
  def self.setup_midi; puts "sound font: #{File.file?(CFG["midiSoundFont"])}" end
end
module Win32API_Impl  # win32_wrap.rb's
  module User32
    class ShowCursor
      def initialize; @cursor_count = 0 end
      def call(args) raise "the old one" end
    end
  end
end
class Win32API
  def initialize(library, function, *) Win32API_Impl.const_get(library.capitalize).const_get(function) end
end
KEYS = {}
def common_keystate(key) KEYS[key] ? 1 : 0 end
def hold(key, down = true) KEYS[key] = down end
'''
# The files of the game that the checks below are made in, besides its scripts
FILES = {"Texts/hello.txt": b"hello\r\n", "Texts/log.txt": b"one\n", "Texts/r.txt": b"ready", "System/k.txt": b"keep",
         "System/note.txt": b"note", "System/cut.txt": b"cut it", "System/a.rb": b"$loaded = ['a']",
         "System/b.rb": b"$loaded << 'b'", "Graphics/Pictures/back.png": png(8), "Save09.rvdata2": b"old",
         "Data/Test.rvdata2": dump(5), "Data/quest.txt": b"name=Slime\r\nitem=1\r\n",
         "Data/quest.dat": b"name=Slime\r\nitem=1\r\n", "Data/packed.txt": b"a\rb\r\nc", "Data/wide.txt": b"a\0\r\n\0",
         "Data/packed.gz": gzip.compress(b"packed"), "Movies/bad.png": b"no picture", "Movies/Old.wmv": b"0&\xb2u",
         "Movies/both.avi": b"RIFF", "Movies/Both.OGV": b"OggS\0\2\n\x80theora", "Movies/both/x": b"",
         "Movies/sound.ogv": b"OggS\0\2\1vorbis", "Movies/empty.ogv": b""}
FILES.update((unicodedata.normalize("NFD", name), data) for name, data in (  # as some programs of a Mac write names
    ("ガ/ガ1.txt", b"one"), ("ガ/각É.txt", b"two"), ("Graphics/Pictures/ガ.png", png(8)), ("Movies/ガ.avi", b"RIFF"),
    ("セーブ9.rvdata2", b"old")))
CHECK = r'''
def check(name)
  result = begin
    yield
  rescue StandardError, ScriptError => e
    "#{e.class}: #{e.message} #{e.backtrace.first(3)}"
  end
  puts(result == true ? "ok   #{name}" : "FAIL #{name}: #{result.inspect}")
end
def fails(error)
  yield
  false
rescue error
  true
end
'''
CHECKS = r'''
GAME, HOME = GameTransfer::GAME, ENV["HOME"]
SAVED = lambda { |name| System::FOUND.call(File.join(GameTransfer::HERE, name)) }  # is it really in the save folder?
OURS = lambda { |name| System::READ.call(File.join(GAME, name)) }                  # the game's own file, unchanged?
WINDOWS = lambda { |library, function, *values| Win32API.new(library, function, "", "l").call(*values) }

check("the save folder is the current one") do
  Dir.pwd == GameTransfer::HERE && System::MOUNTS == [GameTransfer::HERE, GameTransfer::START, GAME].uniq
end
check("a save") { File.open("Save01.rvdata2", "wb") { |f| Marshal.dump([1], f) }; SAVED["Save01.rvdata2"] }
check("loading it") { File.open("Save01.rvdata2", "rb") { |f| Marshal.load(f) } == [1] }
check("save_data") { save_data({ 1 => 2 }, "Data/Mine.rvdata2"); load_data("Data/Mine.rvdata2") == { 1 => 2 } }
check("save_data's place") { SAVED["Data/Mine.rvdata2"] }
check("load_data of the game's file") { load_data("Data/Test.rvdata2") == 5 && Kernel.load_data("data/Test.rvdata2") == 5 }
check("load_data with a full path") { load_data(Dir.pwd + "/Data/Test.rvdata2") == 5 }
check("reading the game's file") { File.read("Texts/hello.txt") == "hello\n" && IO.readlines("Texts/log.txt").one? }
check("with a backslash") { File.binread("Texts\\hello.txt") == "hello\r\n" && File.file?(".\\Texts\\hello.txt") }
check("Kernel#open") { open("Texts/hello.txt", "rb") { |f| f.read } == "hello\r\n" }
QUEST = "Data/quest.txt"
check("lines of a text end as on Windows") do
  [File.read(QUEST), File.read(QUEST, :encoding => "UTF-8"), File.read(QUEST, :mode => "r"), File.open(QUEST).read,
   File.open(QUEST, "r") { |f| f.read }, open(QUEST, "r:UTF-8") { |f| f.read }, File.new(QUEST, :mode => "r").read,
   IO.readlines(QUEST).join, File.foreach(QUEST).to_a.join].uniq == ["name=Slime\nitem=1\n"] &&
    File.open(QUEST) { |f| [f.gets, f.pos, f.read(4), f.getc, f.eof?] } == ["name=Slime\n", 12, "item", "=", false]
end
check("bytes, and files that aren't texts, stay as they are") do
  [File.binread(QUEST), File.open(QUEST, "rb") { |f| f.read }, File.open(QUEST, "r", :binmode => true) { |f| f.read },
   File.read(QUEST, :mode => "rb"), File.open(QUEST, "r+") { |f| f.read }, File.read("Data/quest.dat"),
   File.open(QUEST, "r", :universal_newline => false) { |f| f.read }, File.open(QUEST, :newline => :lf) { |f| f.read },
   File.open("Data/quest.dat").read].all? { |found| found.b == OURS[QUEST] }
end
check("data in files that are named like texts") do
  ["\x04\b{\x06:\vvolumei\r", "a\rb\r\nc", "a\r\nb", "\r\0\n\0", (0..255).to_a.pack("C*")].all? do |data|
    File.open("volume.ini", "w") { |f| f.write(data.b) }  # .b: as Marshal, Zlib and pack make it
    File.write("volume.cfg", data.b)
    [File.open("volume.ini", "r") { |f| f.read }, File.open("volume.ini").read, File.read("volume.cfg"),
     IO.readlines("volume.cfg").join].all? { |found| found.b == data.b }
  end && %w[Data/packed.txt Data/wide.txt].all? { |n| File.read(n).b == OURS[n] }
end
check("whatever a game writes gets there as it is") do
  data, sign = Marshal.dump([200, 40_000]) + "\r\n\xFF".b, "\xB3\xC7".dup.force_encoding("GBK")
  ways = ["w", "a", "w+", "a+", "r+", File::WRONLY | File::CREAT, File::RDWR | File::CREAT].map do |mode|
    File.binwrite("bytes.dat", "")
    File.open("bytes.dat", mode) { |f| f.write(data); f << sign; f.print("é") }
    File.binread("bytes.dat") == data + sign.b + "é".b
  end
  File.binwrite("bytes.dat", "1234")
  File.write("bytes.dat", data, 2)
  back = File.open("bytes.txt", "w+") { |f| f.write("é"); f.rewind; f.read }
  ways.all? && File.binread("bytes.dat") == "12" + data && [back, back.encoding] == ["é", Encoding::UTF_8]
end
check("unless it says what it wants") do
  File.open("bytes.txt", "w:GBK") { |f| f.write("é") }
  File.open("wide.txt", "w", :encoding => "UTF-16LE") { |f| f.write("é") }
  read = File.open("bytes.txt", "wb+") { |f| f.write("é"); f.rewind; f.read.encoding }
  File.binread("wide.txt") == "\xE9\0".b && read == Encoding::BINARY &&
    File.open("bytes.txt", "w+:GBK") { |f| f.write("é"); f.rewind; f.read } == "é"
end
check("adding to the game's file") do
  File.open("Texts/log.txt", "a") { |f| f.puts("two") }
  File.read("Texts/log.txt") == "one\ntwo\n" && OURS["Texts/log.txt"] == "one\n" && SAVED["Texts/log.txt"]
end
check("the same with a full path") { File.read(GAME + "/Texts/log.txt") == "one\ntwo\n" }
check("changing the game's file") do
  File.open("Texts/r.txt", "r+") { |f| f.write("J") }
  File.read("Texts/r.txt") == "Jeady" && OURS["Texts/r.txt"] == "ready"
end
check("changing it at a position") { File.binwrite("System/k.txt", "XX", 1); File.read("System/k.txt") == "kXXp" }
check("cutting it") do
  File.truncate("System/cut.txt", 3)
  File.read("System/cut.txt") == "cut" && OURS["System/cut.txt"] == "cut it"
end
check("a number as mode") do
  File.open("n.txt", File::WRONLY | File::CREAT | File::TRUNC) { |f| f.write("n") }
  File.open("n.txt", File::RDONLY) { |f| f.read } == "n" && SAVED["n.txt"]
end
check("options") do
  File.open("Texts/log.txt", :mode => "rb") { |f| f.read }.size == 8 &&
    File.read("Texts/hello.txt", :encoding => "UTF-8").encoding == Encoding::UTF_8
end
check("write") { File.write("Texts/w.txt", "w") == 1 && IO.binwrite("w2.txt", "w2") == 2 && SAVED["Texts/w.txt"] }
check("what is there") do
  %w[Texts/hello.txt Game.ini n.txt].all? { |n| File.exist?(n) && FileTest.exist?(n) } && !File.exist?("nope") &&
    File.directory?("Graphics") && Dir.exist?("Graphics") && File.size("Game.ini") > 5 && File.size?("nope").nil? &&
    File.mtime("Game.ini").is_a?(Time) && File.writable?("Game.ini") && !File.writable?("nope") &&
    File.exists?("Game.ini") && File.readable?("Game.ini") && !File.zero?("Game.ini") && File.stat("Game.ini").size > 5
end
check("a missing file") do
  begin
    File.open("nope.txt")
  rescue Errno::ENOENT => e
    e.message.include?("nope.txt") && !e.message.include?(GAME)
  end
end
check("glob") { Dir.glob("Save*.rvdata2") == ["Save01.rvdata2"] && Dir.glob("*.RVDATA2") == ["Save01.rvdata2"] }
check("glob in both places") { Dir.glob("Texts/*.txt") == %w[hello log r w].map { |n| "Texts/#{n}.txt" } }
check("glob in other ways") do
  found = []
  Dir.glob("Texts/[hl]*.{txt,dat}") { |name| found << name }
  found == %w[Texts/hello.txt Texts/log.txt] && Dir["Texts/h*", "Game.i*"].size == 2 &&
    Dir.glob(Dir.pwd + "/Texts/h*") == [Dir.pwd + "/Texts/hello.txt"] && Dir.glob("h*", :base => "Texts") == ["hello.txt"]
end
check("entries of both places") do
  Dir.entries("Texts").sort == %w[. .. hello.txt log.txt r.txt w.txt] && Dir.children("Texts").size == 4 &&
    Dir.foreach("Texts").to_a.size == 6 && Dir.each_child("Texts").to_a.size == 4 &&
    Dir.open("Graphics") { |d| d.children } == ["Pictures"] && Dir.new("Graphics").entries.size == 3
end
check("names that a program of a Mac has written") do
  seen = lambda { [Dir.entries("ガ").sort, Dir.glob("ガ/ガ*.TXT"), Dir.glob("*", :base => "ガ").size, File.exist?("ガ/ガ1.txt")] }
  before = seen.call
  File.delete("ガ/ガ1.txt")
  before == [%w[. .. ガ1.txt 각É.txt], ["ガ/ガ1.txt"], 2, true] && seen.call == [%w[. .. 각É.txt], [], 1, false]
end
check("a folder that is opened") do
  folder, names = Dir.new("Texts"), Dir.entries("Texts")
  read = names.map { folder.read }
  read == names && folder.read.nil? && folder.each { |name| read << name }.equal?(folder) && read == names * 2 &&
    folder.read.nil? && folder.rewind.read == names[0] && (place = folder.pos) && folder.read == names[1] &&
    folder.seek(place).read == names[1] && (folder.pos = place) && folder.tell == place && folder.read == names[1] &&
    folder.each_child.to_a == names - %w[. ..] && folder.children == names - %w[. ..] && folder.close.nil? &&
    Dir.open("Texts") { |d| d.map { |name| name } } == names && Dir.open("Texts").each {}.read.nil?
end
check("a folder somewhere else") do
  File.binwrite(HOME + "/one.txt", "x")
  [Dir.new(HOME).to_a, Dir.open(HOME) { |d| d.children }, Dir.entries(HOME)].all? { |names| names.include?("one.txt") } &&
    Dir.glob(HOME + "/one.*") == [HOME + "/one.txt"]
end
check("a missing folder") do
  fails(Errno::ENOENT) { Dir.entries("nope") } && fails(Errno::ENOENT) { Dir.new("nope") } &&
    fails(Errno::ENOENT) { Dir.open("nope") { |d| d.read } }
end
check("other ways to open a file") do
  File::Stat.new("Data/quest.dat").size == 20 && fails(Errno::ENOENT) { File::Stat.new("nope") } &&
    IO.for_fd(IO.sysopen("Data/quest.dat", "rb")).read(4) == "name" && !SAVED["Data/quest.dat"] &&
    IO.sysopen("Data/quest.dat", File::WRONLY).is_a?(Integer) && SAVED["Data/quest.dat"]
end
check("packed files") do
  packed, reader = "Data/packed.gz", Zlib::GzipReader
  before = [reader.open(packed) { |f| f.read }, reader.open(packed, :external_encoding => "UTF-8").read]
  Zlib::GzipWriter.open(packed, 9) { |f| f.write("mine") }
  before == %w[packed packed] && reader.open(packed).read == "mine" && OURS[packed].bytesize > 20 && SAVED[packed]
end
check("mkdir, rmdir") do
  Dir.mkdir("Shots")
  made = SAVED["Shots"] && Dir.empty?("Shots")
  Dir.rmdir("Shots")
  made && !Dir.exist?("Shots")
end
check("a folder in the game's folder") do
  Dir.mkdir("Graphics/New")
  SAVED["Graphics/New"] && !System::FOUND.call(GAME + "/Graphics/New")
end
check("deleting") do
  File.delete("n.txt") == 1 && !File.exist?("n.txt") && fails(Errno::ENOENT) { File.unlink("n.txt") }
end
check("deleting the game's file") do
  File.delete("Texts/hello.txt")
  !File.exist?("Texts/hello.txt") && !Dir.entries("Texts").include?("hello.txt") && Dir.glob("Texts/h*").empty? &&
    OURS["Texts/hello.txt"] == "hello\r\n"
end
check("listing what is gone, in other ways") do
  %w[./Texts/h* Texts/./h* Graphics/../Texts/h* ./Save09*].all? { |names| (Dir.glob(names) | Dir[names]).empty? } &&
    Dir.glob("./h*", :base => "Texts").empty? && Dir.glob("./Texts/l*") == ["./Texts/log.txt"] && Dir.glob("../*").any?
end
check("writing it again") { File.write("Texts/hello.txt", "new"); File.read("Texts/hello.txt") == "new" }
check("renaming") { File.rename("w2.txt", "w3.txt"); !File.exist?("w2.txt") && File.read("w3.txt") == "w2" }
check("renaming the game's file") do
  File.rename("System/note.txt", "System/note2.txt")
  File.read("System/note2.txt") == "note" && !File.exist?("System/note.txt") && OURS["System/note.txt"] == "note"
end
check("saves that Game Transfer has copied") do
  !File.exist?("Save09.rvdata2") && OURS["Save09.rvdata2"] == "old" && Dir.glob("Save09*").empty? &&
    fails(Errno::ENOENT) { load_data("Save09.rvdata2") }
end
check("a full path into the game's folder") do
  File.write(GAME + "/x.txt", "x")
  SAVED["x.txt"] && File.read(GAME + "/x.txt") == "x"
end
check("a file somewhere else") { File.write(HOME + "/other.txt", "o"); System::FOUND.call(HOME + "/other.txt") }
check("chdir") do
  Dir.chdir("Graphics") { File.write("c.txt", "c"); File.exist?("Pictures/back.png") } && SAVED["Graphics/c.txt"]
end
check("copy_stream") { IO.copy_stream("Game.ini", "copy.ini"); File.binread("copy.ini") == File.binread("Game.ini") }
check("scripts in files") { load("System/a.rb"); require("./System/b.rb"); $loaded == %w[a b] }
check("a picture that the game wrote") do
  IO.copy_stream("Graphics/Pictures/back.png", "Graphics/shot.png")
  Bitmap.new("Graphics/shot.png").width == 8
end
check("a picture with a full path") { Bitmap.new(Dir.pwd + "/Graphics/Pictures/back.png").width == 8 }
check("Windows' folder for settings") do
  File.write(ENV["APPDATA"] + "\\\u5192.dat", "s")
  SAVED["Windows/AppData/Roaming/\u5192.dat"] && File.exist?(ENV.fetch("APPDATA").b + "\\\u5192.dat".b)
end
check("asking Windows for its folders") do
  documents, settings, desktop, short = "\0" * 260, "\0" * 260, "\0" * 260, "\0" * 30
  Dir.rmdir(ENV["USERPROFILE"] + "/Desktop")
  WINDOWS["shell32.dll", "SHGetFolderPath", 0, 5, 0, 0, documents] == 0 &&
    WINDOWS["shell32", "SHGetSpecialFolderPathA", 0, settings, 0x801A, 1] == 1 &&
    WINDOWS["shell32", "SHGetSpecialFolderPath", 0, desktop, 0x10, 0] == 1 &&
    WINDOWS["shell32", "SHGetFolderPathA", 0, 5, 0, 0, short] == 0 && WINDOWS["shell32", "SHGetFolderPath", 0] == 0 &&
    documents.delete("\0") == ENV["USERPROFILE"] + "/Documents" && settings.delete("\0") == ENV["APPDATA"] &&
    [documents, settings, desktop, short].all? { |folder| File.directory?(folder.delete("\0")) }
end
check("the same in Unicode") do
  documents, settings, short = "\0" * 520, "\0" * 520, "\0" * 60
  read = lambda { |buffer| buffer.dup.force_encoding("UTF-16LE").encode("UTF-8").delete("\0") }
  WINDOWS["shell32", "SHGetFolderPathW", 0, 5, 0, 0, documents] == 0 &&
    WINDOWS["shell32", "SHGetSpecialFolderPathW", 0, settings, 0x1A, 1] == 1 &&
    WINDOWS["shell32", "SHGetFolderPathW", 0, 5, 0, 0, short] == 0 && read[short] == "Windows/Documents" &&
    [read[documents], read[settings]] == [ENV["USERPROFILE"] + "/Documents", ENV["APPDATA"]]
end
check("the user's folders in Windows") do
  ["Documents", "My Documents", "Saved Games", "Desktop"].all? do |name|
    Dir.mkdir(ENV["USERPROFILE"] + "\\#{name}\\My Game")
    File.write(ENV["USERPROFILE"] + "/#{name}/My Game/Save1.dat", "s") && SAVED["Windows/#{name}/My Game/Save1.dat"]
  end
end
check("the user's name is nobody's") { "Hello " + ENV["USERNAME"] == "Hello Player" }
check("Windows' names in any case") { [ENV["AppData"], ENV.fetch("UserName")] == [ENV["APPDATA"], "Player"] }
check("Windows' folders, asked for in other ways") do
  place, names = GameTransfer::SAVES + "/Windows/AppData/Roaming", %w[APPDATA AppData]
  File.delete(ENV["APPDATA"] + "/\u5192.dat")
  Dir.rmdir(place)
  found = [ENV.values_at("AppData", "none", "USERNAME"), SAVED["Windows/AppData/Roaming"]]
  Dir.rmdir(place)
  asked = %w[has_key? key? include? member?].map { |ask| [*names, "none"].map { |name| ENV.send(ask, name) } }
  asked.uniq == [[true, true, false]] &&
    found == [[place, nil, "Player"], true] && [ENV.to_h, ENV.to_hash].all? { |all| all["APPDATA"] + "/\u5192" } &&
    ENV.to_h { |name, value| [name, value + "\u5192"] }["APPDATA"] == place + "\u5192" && File.directory?(place)
end
check("a variable that the game sets itself") do
  ENV["USERNAME"] = "Hero"
  [ENV["UserName"], ENV.fetch("USERNAME"), ENV["USERNAME"] = "Player"] == %w[Hero Hero Player]
end
check("other folders of Windows") do
  folders = %w[LOCALAPPDATA TEMP Tmp SystemRoot windir].map { |name| ENV[name] }
  folders.all? { |folder| File.directory?(folder) && folder.start_with?(ENV["USERPROFILE"] + "/") } &&
    File.write(ENV["SystemRoot"] + "\\Fonts\\one.ttf", "font") == 4 && ENV["none"].nil? && ENV.fetch("none", 1) == 1
end
check("names without an encoding, or in that of the game's country") do
  File.write("\u5192\u9669.txt".b, "1")
  found = Dir.glob("\u5192*.txt".b)
  found == ["\u5192\u9669.txt"] && found[0].encoding == Encoding::UTF_8 &&
    File.read("\u5192\u9669.txt".encode("GBK").b) == "1" &&
    File.exist?((Dir.pwd + "/\u5192\u9669.txt").b) && !File.exist?("\xFF\x81.txt") && !File.exist?("no\\\xFF".b)
end
check("mkxp-z's folder for settings") { System.data_directory == GameTransfer::SAVES + "/" }
check("texts of nothing, true and false can be changed, as in old Ruby") do
  [nil, true, false].map { |value| value.to_s << "!" } == %w[! true! false!] && [nil.to_s, true.to_s] == ["", "true"]
end
check("an error names the game's script first, not our function where it showed") do
  ours, own = [-> { File.open("nope.txt") }, -> { raise "its own" }].map do |code|
    begin
      code.call
    rescue StandardError => e
      e.backtrace
    end
  end
  [ours, own].all? { |lines| lines[0].start_with?("#{__FILE__}:") } && ours[-1].include?("saves.rb:") &&
    !own[-1].include?("saves.rb:") && RuntimeError.new.backtrace.nil?
end

check("a library in every spelling") do
  ["user32", "USER32", "User32.dll", "user32.DLL", "C:\\Windows\\System32\\user32.dll", "./user32.dll"].all? do |name|
    WINDOWS[name, "GetActiveWindow"] == 42
  end
end
check("a function in every spelling") do
  WINDOWS["kernel32", "GetPrivateProfileInt", "Game", "none", 7, "./Game.ini"] == 7 &&
    WINDOWS["kernel32", "GetPrivateProfileIntW", "Game", "none", 7, "./Game.ini"] == 0 &&
    WINDOWS["winmm", "timeGetTime"] > 0 && Win32API.new("user32.dll".freeze, "getFocus".freeze, "", "l").Call == 42
end
check("what nobody answers") do
  names = [["System/fmodex", "FMOD_System_Create"], ["System\\fmodex.dll", "x"], ["xaudio2-9.dll", "x"], ["", "x"],
           ["7z.dll", "x"], ["user32", ""], ["kernel32", "_lopen"], ["user32", "String"], ["\u65E5.dll", "\u672C"]]
  2.times.all? { names.all? { |library, function| WINDOWS[library, function, "\0" * 900, 1] == 0 } } &&
    System::LOG.grep(/\A\[Win32API\] \[System\/fmodex:FMOD_System_Create\] \["\\u0000/).map(&:size) == [200] &&
    System::LOG.grep(/_lopen|7z/).size == 2
end
check("keys") do
  space, now = 0x20, Win32API.new("user32", "GetAsyncKeyState", "i", "i")
  answers = [false, true, true, false, true].map do |down|
    hold(space, down)
    [WINDOWS["user32", "GetKeyState", space], now.call(space)]
  end
  answers == [[0, 0], [-128, 0x8001], [-128, 0x8000], [0, 0], [-128, 0x8001]] && now.call(0x41) == 0
end
check("the mouse pointer: how often it was shown") do
  two = [Win32API.new("user32", "ShowCursor", "i", "i"), Win32API.new("user32", "ShowCursor", "i", "i")]
  two[0].call(1) == 1 && two[1].call(0) == 0 && two[1].call(0) == -1 && two[0].call(0) == -2 && two[1].call(1) == -1
end

READ, WRITE, NUMBER = %w[GetPrivateProfileString WritePrivateProfileString GetPrivateProfileInt].map do |name|
  Win32API_Impl.answer("kernel32", name)
end
def setting(section, key, default = "", size = 40)
  buffer = "\0" * size
  buffer.byteslice(0, READ.call([section, key, default, buffer, size, ".\\Game.ini\0"]))
end
check("reading a settings file") do
  setting("GAME", "title").b == OURS["Game.ini"][/^Title=(.*)\r/n, 1] && setting("Game", "none", "abcdef", 4) == "abc"
end
check("writing it") do
  WRITE.call(["Opt", "Vol", "80", "./Game.ini"]) == 1 && WRITE.call(["Opt", "Vol", "90", "./Game.ini"]) == 1 &&
    WRITE.call(["Game", "New", "1", "./Game.ini"]) == 1 && NUMBER.call(["Opt", "Vol", 5, "./Game.ini"]) == 90 &&
    File.read("Game.ini").b == OURS["Game.ini"].gsub("\r\n", "\n") + "New=1\n[Opt]\nVol=90\n" && SAVED["Game.ini"]
end
check("odd arguments") do
  setting(0, 0, "x") == "x" && READ.call(["Game", "Title", 0, 0, 0, nil]) == 0 && WRITE.call([nil, 0, 0, nil]) == 0 &&
    NUMBER.call([nil, "x", 7, 0]) == 7
end
COPY = Win32API_Impl.answer("kernel32", "CopyFile")
check("copying a save") do
  File.binwrite("Save02.rvdata2", "2")
  COPY.call(["Save02.rvdata2\0", ".\\Save03.rvdata2", 0]) == 1 && File.binread("Save03.rvdata2") == "2" &&
    SAVED["Save03.rvdata2"] && COPY.call(["Save01.rvdata2", "Save03.rvdata2", 1]) == 0 &&
    COPY.call(["nope", "x", 0]) == 0 && COPY.call([nil, 0, 0]) == 0
end

MOVE = Win32API_Impl.answer("kernel32", "RtlMoveMemory")
def points_of(picture)  # how scripts for Windows find a picture's points
  [8, 16, 0].inject(picture.object_id * 2 + 16) do |address, step|
    pointer = "\0" * 4
    MOVE.call([pointer, address, 4])
    pointer.unpack("L")[0] + step
  end
end
PICTURE = Picture.new(2, 3, (0...24).to_a.pack("C*"))
ON_WINDOWS = [18, 17, 16, 19, 22, 21, 20, 23, 10, 9, 8, 11, 14, 13, 12, 15, 2, 1, 0, 3, 6, 5, 4, 7].pack("C*")
check("a picture's points in memory") do
  all, some = "\0" * 24, "\0" * 5
  MOVE.call([all, points_of(PICTURE), 24]) == 24 && all.b == ON_WINDOWS && all.encoding == Encoding::UTF_8 &&
    MOVE.call([some, points_of(PICTURE) + 6, 5]) == 5 && some.b == ON_WINDOWS[6, 5]
end
check("putting them into another picture") do
  other = Picture.new(2, 3, "\0".b * 24)
  MOVE.call([points_of(other), ON_WINDOWS, 24])
  whole = other.raw_data == PICTURE.raw_data
  MOVE.call([points_of(other) + 8, "\xFF\xFE\xFD\xFC".b, 4])
  whole && other.raw_data.bytes[8, 4] == [0xFD, 0xFE, 0xFF, 0xFC] && other.raw_data[12, 12] == PICTURE.raw_data[12, 12] &&
    points_of(PICTURE) != points_of(other)
end
check("memory that isn't a picture") do
  text = "same"
  [0, 5, 0x10000003, 0x7FFFFFFF, -4, nil].all? { |address| MOVE.call([text, address, 4]) == 0 } && text == "same" &&
    MOVE.call([4000, "x", 1]) == 0 && MOVE.call([text, points_of(PICTURE) + 24, 4]) == 0 && MOVE.call([text, "ab", 9]) == 2
end

WIDE, NARROW = %w[MultiByteToWideChar WideCharToMultiByte].map { |name| Win32API_Impl.answer("kernel32", name) }
def converted(text, from, to)  # by way of UTF-16; every step first asks how long the answer is
  wide = "\0" * (2 * WIDE.call([from, 0, text, -1, nil, 0]))
  WIDE.call([from, 0, text, -1, wide, wide.size / 2])
  answer = "\0" * NARROW.call([to, 0, wide, -1, nil, 0, nil, nil])
  NARROW.call([to, 0, wide, -1, answer, answer.size, nil, nil])
  answer
end
check("text in the encoding of the game's country") { converted("\u5B58\u6863".encode("GBK"), 0, 65001) == "\u5B58\u6863\0" }
check("text that is UTF-8 already") { converted("\u30BB\u30FC\u30D6", 0, 65001) == "\u30BB\u30FC\u30D6\0" }
check("text for Windows is UTF-8, too") { converted("Save \u00E9", 65001, 0) == "Save \u00E9\0" }
check("a certain encoding") do
  converted("\u30BB", 65001, 932).b == "\x83\x5A\0".b && converted("\x83\x5A".b, 932, 65001) == "\u30BB\0"
end
check("a part of a text") do
  WIDE.call([65001, 0, "abc", 2, wide = "\0" * 4, 2]) == 2 && wide.b == "a\0b\0".b && WIDE.call([0, 0, 0, -1, nil, 0]) == 0
end
'''
# A game that extends every function that our scripts have changed: with alias, as two of its scripts would, with a
# module in front, and with one that it includes, whose functions stay behind the old ones.
EXTENDED = r'''
NAMES, USED = [], {}
FILE = %w[exist? exists? file? directory? readable? writable? size size? zero? mtime stat]
ANY = %w[read binread readlines foreach write binwrite copy_stream sysopen]
{ File => %w[initialize], File.singleton_class => FILE + ANY + %w[open new delete unlink rename truncate],
  FileTest.singleton_class => FILE, File::Stat => %w[initialize], IO.singleton_class => ANY, Bitmap => %w[initialize],
  Zlib::GzipReader.singleton_class => %w[open], Zlib::GzipWriter.singleton_class => %w[open],
  Dir => %w[initialize each read children each_child rewind tell pos seek pos=],
  Dir.singleton_class => %w[open new glob [] entries children foreach each_child exist? empty? mkdir chdir rmdir],
  ENV.singleton_class => %w[[] fetch has_key? key? include? member? values_at to_h to_hash],
  Kernel => %w[load_data save_data load require] }.each do |place, names|
  names = names.select { |name| place.method_defined?(name) || place.private_method_defined?(name) }
  NAMES.concat(names)
  names.product(%w[one another]) do |name, script|
    before = "#{script}_#{name}"
    place.send(:alias_method, before, name)
    place.send(:define_method, name) { |*args, &block| USED[name] = true; __send__(before, *args, &block) }
  end
  place.send(:prepend, Module.new do
    names.each do |name|
      define_method(name) do |*args, **options, &block|
        options.empty? ? super(*args, &block) : super(*args, **options, &block)
      end
    end
  end)
  place.send(:include, Module.new { names.each { |name| define_method(name) { |*| raise "#{name}: never" } } })
end
'''
# The screen as rpgmaker_rgss_test.rb needs it, and a game that extends Graphics.update as very many do
SCREEN = r'''
$stderr = $stdout
Colour = Struct.new(:red, :green, :blue)
class Screen
  def width; 640 end
  def height; 480 end
  def get_pixel(x, y) Colour.new(x, y, 0) end
  def to_file(name) File.binwrite(name, "a picture") end
  def dispose; end
end
module Graphics
  class << self
    attr_accessor :frames
    def update; self.frames = frames.to_i + 1 end
    def snap_to_bitmap; Screen.new end
  end
end
'''
ITS_OWN_UPDATE = r'''
class << Graphics
  alias mouse_update update
  def update; mouse_update; $calls = $calls.to_i + 1 end
end
class << Graphics
  alias full_screen_update update
  def update; full_screen_update; $calls += 1 end
  prepend(Module.new { def update; super; $calls += 1 end })
end
3.times { Graphics.update }
puts "#{Graphics.frames} frames, #{$calls} calls"
'''
A_MESSAGE = r'''
print("caf\xE9 is in", "another encoding\n")
puts "the game goes on"
'''


@unittest.skipUnless(os.access(RUBY, os.X_OK), "this macOS has no Ruby of its own")
class ScriptTests(Games):
    def play(self, checks, saves="~/Library/Application Support/Game Transfer/Saves/T", date=10 ** 9, sounds="/x"):
        """Run our scripts in a game's folder and then the checks. date: of the game's files; sounds: a sound font."""
        folder = self.temp / "game"
        for path, data in {**FILES, "Game.ini": b"[Game]\r\nTitle=T\r\n"}.items():
            (folder / path).parent.mkdir(parents=True, exist_ok=True)
            (folder / path).write_bytes(data)
            os.utime(folder / path, (date, date))
        before = self.contents(folder)
        settings = {"execName": "Game", "rgssVersion": 3, "patches": [], "RTP": [], "midiSoundFont": sounds,
                    "gameTransfer": {"saves": saves, "unreachable": "Not there: {}", "encoding": "GBK",
                                     "hidden": ["Save09.rvdata2", unicodedata.normalize("NFD", "セーブ9.rvdata2")]}}
        (self.temp / "checks.rb").write_text(CHECK + checks, encoding="utf-8")
        start = "RGSS_VERSION = '3.0.1'\n$RGSS_SCRIPTS = [[1, 'x', '', \"# caf\\xE9, in another encoding\"]]\n"
        start += STAND_INS
        lines = self.ruby(folder, start, part("compat"), part("oldruby"), part("saves"),
                          self.temp / "checks.rb",
                          CFG_TEXT=json.dumps(settings), USERNAME="the user of this Mac")
        self.assertEqual(self.contents(folder), before)  # the game's folder is only read
        return lines

    def test_files_go_to_the_save_folder(self):
        lines = self.play(CHECKS)
        self.assertEqual(len(lines), CHECKS.count("\ncheck("))  # they all ran
        self.assertEqual([line for line in lines if not line.startswith("ok")], [])

    def test_games_that_extend_the_same_functions(self):
        lines = self.play(EXTENDED + CHECKS + 'puts "not used: #{NAMES.uniq - USED.keys}"')
        self.assertEqual([line for line in lines if not line.startswith("ok")], ["not used: []"])

    def test_a_test_start_of_a_game_that_extends_update(self):
        (self.temp / "game.rb").write_text(ITS_OWN_UPDATE)
        for test in ("", "1"):
            lines = self.ruby(self.temp, SCREEN, part("test"), self.temp / "game.rb",
                              **({"GAME_TRANSFER_TEST": test} if test else {}))
            self.assertEqual(lines, ["[game-transfer] first frame", "[game-transfer] running"] * len(test) + [
                "3 frames, 9 calls"])

    def test_what_the_checklist_knows(self):
        """A function that is answered must be in ANSWERED, or the checklist speaks of missing extras."""
        self.play(ANSWERED)
        theirs = {"Keybd_event", "GetKeyboardState", "GetCursorPos", "GetClientRect", "ScreenToClient", "FindWindowA"}
        known = {**rgss.ANSWERED, "user32": rgss.ANSWERED["user32"] - theirs}  # those are in win32_wrap.rb
        self.assertEqual(self.answered(), known)

    def test_messages_in_a_test_start(self):
        (self.temp / "game.rb").write_text(A_MESSAGE)
        lines = self.ruby(self.temp, SCREEN, part("test"), self.temp / "game.rb", GAME_TRANSFER_TEST="1")
        self.assertEqual(lines, ["[game-transfer] message: caf\ufffd is in another encoding ", "the game goes on"])

    def test_save_folder_that_is_a_link(self):
        place = self.home / "Library/Application Support/Game Transfer/Saves/T"
        place.parent.mkdir(parents=True)
        (self.temp / "elsewhere").mkdir()
        place.symlink_to(self.temp / "elsewhere")
        lines = self.play(CHECKS)
        self.assertEqual([line for line in lines if not line.startswith("ok")], [])
        self.assertTrue(place.is_symlink() and (self.temp / "elsewhere/Save01.rvdata2").is_file())

    def test_folders_of_windows_that_nobody_needs(self):
        self.assertEqual(self.play("puts ENV['USERNAME'], File.exist?('Windows')"), ["Player", "false"])

    def test_save_folder_that_is_gone(self):
        place = self.home / "Library/Application Support/Game Transfer/Saves/T"
        place.parent.mkdir(parents=True)
        place.symlink_to(self.temp / "not there")
        self.assertEqual(self.play("puts 'the game started'"), [f"box: Not there: {place}"])
        self.assertFalse((self.temp / "not there").exists())

    def test_a_sound_font_that_the_game_brings(self):
        """The engine looks for it in the current folder, so it has to read it before that is the save folder."""
        self.assertEqual(self.play("puts 'game'", sounds="Texts/hello.txt"), ["sound font: true", "game"])
        self.assertEqual(self.play("puts 'game'"), ["game"])  # macOS's own can be read later, when it is needed

    def test_deleted_files_stay_deleted(self):
        ask = 'puts File.exist?("System/note.txt"), Dir.glob("Texts/[l-r]*").size'
        self.assertEqual(self.play('File.delete("System/note.txt"); File.rename("Texts/r.txt", "new.txt")'), [])
        self.assertEqual(self.play(ask), ["false", "1"])  # the next start
        self.assertEqual(self.play(ask, date=1_100_000_000), ["true", "2"])  # files of a new version of the game


# ---- the real engine ---------------------------------------------------------------------------------------------------
GAME = r'''
def say(text)
  $stderr.puts "game: #{text}"
  $stderr.flush
end

OUT = Win32API.new("kernel32", "RtlMoveMemory", "pii", "i")
IN = Win32API.new("kernel32", "RtlMoveMemory", "ipi", "i")
def points_of(picture)  # how scripts for Windows find a picture's points
  [8, 16, 0].inject(picture.object_id * 2 + 16) do |address, step|
    pointer = "\0" * 4
    OUT.call(pointer, address, 4)
    pointer.unpack("L")[0] + step
  end
end

class << Graphics  # as very many games do
  alias say_update update
  def update; say_update; $frames = $frames.to_i + 1 end
end

def play
  save = Dir.glob("Save*").sort[0]
  count = save ? File.open(save, "rb") { |f| Marshal.load(f) } : 0
  File.open("Save1.dat", "wb") { |f| Marshal.dump(count + 1, f) }
  save_data("\u5973\u738b", "Other.dat")
  File.open("Backup/Save1.dat", "wb") { |f| f.write("1") }
  say "folder #{Dir.pwd}"
  say "played #{count} times before, #{load_data("Other.dat")}, #{load_data("Data/Own.dat")}"
  Audio.bgm_play("Audio/BGM/theme", 1, 100)
  picture, text = Sprite.new, Sprite.new
  picture.bitmap = Bitmap.new("graphics/pictures/BACK")
  from, to, size = picture.bitmap, Bitmap.new(64, 64), 4 * 64 * 64
  points = "rgba" * (64 * 64)
  OUT.call(points, points_of(from), size)
  IN.call(points_of(to), points, size)
  same = [[0, 0], [5, 9], [63, 1], [63, 63]].all? { |x, y| to.get_pixel(x, y) == from.get_pixel(x, y) }
  say "points #{points.unpack("C4").join(",")} #{same}"
  say "lights #{Win32API.new("System/KGL2.klib", "kglVersion", "v", "l").call}"
  text.bitmap = Bitmap.new(400, 60)
  text.bitmap.font.size = 32
  text.bitmap.draw_text(0, 0, 400, 60, "\u6e38\u620f \u5192\u967a", 1)
  frames = ENV["FRAMES"].to_i
  1.upto(frames > 0 ? frames : 100_000) { Graphics.update }
  say "the end after #{$frames} frames"
end
'''
# The functions that are answered, a line for each library
ANSWERED = r'''
File.open(ENV["HOME"] + "/answered.txt", "w") do |file|
  Win32API_Impl.constants.each do |library|
    place = Win32API_Impl.const_get(library)
    names = place.constants.select { |name| Class === place.const_get(name) }
    file.puts([library, *names].join(" ")) unless names.empty?
  end
end
'''
# Runs before our own scripts: what CHECKS otherwise gets from the stand-ins.
IN_THE_ENGINE = r'''
module System
  MOUNTS, LOG = CFG["patches"].to_a + ["."] + CFG["RTP"].to_a, []
  FOUND, READ = File.method(:exist?), File.method(:binread)
  singleton_class.prepend(Module.new do
    def mount(path, *rest) super; MOUNTS << path end
    def unmount(path, *rest) super; MOUNTS.delete(path) end
    def puts(*texts) super; LOG.concat(texts) end
  end)
end
def hold(_key, down = true)  # the space bar
  $win32KeyStates = Array.new(512, false)
  $win32KeyStates[Scancodes::SDL[:SPACE]] = down
end
class Picture < Bitmap
  def initialize(width, height, data)
    super(width, height)
    self.raw_data = data
  end
end
$stdout = File.open(ENV["HOME"] + "/checks.txt", "w")
$stdout.sync = true
'''
FIRST_START = r'''
check("saves that came with the game, deleted") do
  %w[Save09 セーブ9].all? { |save| File.binread(save + ".rvdata2") == "old" && File.delete(save + ".rvdata2") == 1 }
end
check("fonts: only the game's and the built-in one") { Font.exist?("Andale Mono") && !Font.exist?("Helvetica") }
check("the size of the window, for the mouse") do
  window = Win32API.new("user32", "FindWindow", "pp", "l").call("RGSS Player", 0)
  Win32API.new("user32", "GetClientRect", "lp", "l").call(window, size = "\0" * 16) == 1 &&
    size.unpack("l4") == [0, 0, Graphics.width, Graphics.height]
end
check("the game's window, looked for one after the other") do
  find = Win32API.new("user32", "FindWindowEx", "llpp", "l")
  first = find.call(0, 0, "RGSS Player", 0)
  first != 0 && find.call(0, first, "RGSS Player", 0) == 0 && find.call(0, 0, "Notepad", 0) == 0
end
check("anything is yes, except nil and false") do
  sprite, window, view, font = Sprite.new, Window.new, Viewport.new(0, 0, 9, 9), Font.new
  sprite.visible, sprite.mirror, window.active, window.pause, view.visible, font.bold = 0, [3], "x", 5, nil, 1
  Font.default_italic = 7
  seen = [sprite.visible, sprite.mirror, window.active, window.pause, view.visible, font.bold, Font.default_italic]
  Font.default_italic = nil
  wrong = begin; sprite.x = "a"; rescue TypeError; "an error"; end
  seen == [true, true, true, true, false, true, true] && Font.default_italic == false && wrong == "an error"
end
check("no name of a sound or picture doesn't end the program") do
  [-> { Audio.se_play("", 80) }, -> { Audio.bgm_play("") }, -> { Bitmap.new("") }, -> { Graphics.play_movie("") },
   -> { Audio.me_play("Audio/none") }, -> { Bitmap.new("none") }, -> { Graphics.play_movie("Movies/none") }]
    .map { |code| begin; code.call; rescue Errno::ENOENT => e; e.message[/none/]; end } == [nil] * 4 + ["none"] * 3
end
check("a damaged picture is an error that a game can catch") do
  begin; Bitmap.new("Movies/bad"); rescue => e; e.class == RGSSError && e.message[/bad/] == "bad"; end
end
check("a picture whose name a program of a Mac has written") { Bitmap.new("Graphics/Pictures/ガ").width == 8 }
check("a video that would never begin is left out") do
  played = []
  Graphics.singleton_class.class_eval do
    alias_method :engine_play, :game_transfer_play_movie
    define_method(:game_transfer_play_movie) { |*given| played << given }
  end
  names = ["Movies/old", "Movies/OLD.wmv", "Movies/sound.ogv", "Movies/empty", "Movies/ガ", "Movies\\both", "Movies/both.ogv"]
  [*names, GameTransfer::GAME + "/Movies/Both.ogv", "Movies/none"].each { |name| Graphics.play_movie(name, 80) }
  Graphics.singleton_class.class_eval { alias_method :game_transfer_play_movie, :engine_play }
  played == [["Movies/Both.OGV", 80]] * 3 + [["Movies/none", 80]] && Graphics.play_movie("Movies/old").nil? &&
    fails(TypeError) { Graphics.play_movie(5) }
end
check("a sound that a script has written, and music that begins at nil") do
  head = ["RIFF", 836, "WAVEfmt ", 16, 1, 1, 8000, 8000, 1, 8, "data", 800].pack("a4Va8VvvVVvva4V")
  Dir.mkdir("Audio") unless File.directory?("Audio")
  File.open("Audio/new.wav", "wb") { |file| file.write(head + "\x80" * 800) }
  given = []
  Audio.singleton_class.class_eval do
    alias_method :engine_play, :game_transfer_bgm_play
    define_method(:game_transfer_bgm_play) { |*rest| given << rest.drop(1); engine_play(*rest) }
  end
  [[80], [80, 100], [80, 100, nil], [80, 100, 3]].each { |rest| Audio.bgm_play("Audio/new.wav", *rest) }
  Audio.se_play("Audio/new", 80, 100).nil? && given.uniq == [[80], [80, 100], [80, 100, 0], [80, 100, 3]]
end
check("a new scene is shown") do
  before = [Graphics.frame_count, GC.stat(:major_gc_count)]
  Graphics.freeze
  Graphics.transition(9)
  9.times { Graphics.transition(0) }
  Graphics.frame_count - before[0] == 9 && GC.stat(:major_gc_count) - before[1] < 5  # not every time
end
def scene  # a new one, as games show it. (Forgotten things are looked for once in a second.)
  Graphics.freeze
  GameTransfer.instance_variable_set(:@tidied, 0)
  Graphics.transition(0)
  Graphics.update
end
def pictures(kind = Sprite) ObjectSpace.each_object(kind).count { |thing| !thing.disposed? } end
def forget(times)
  times.times do
    view = Viewport.new(0, 0, 50, 50)
    [Sprite, Plane].each { |kind| 3.times { kind.new(view).bitmap = Bitmap.new(8, 8) } }
    view.dispose if times == 7
  end
  nil
end
check("what a script has forgotten vanishes") do
  before = [pictures, pictures(Plane)]
  forget(30)
  there = pictures
  30.times { scene; forget(2) }
  forget(7)
  5.times { scene }
  there > before[0] + 60 && pictures < before[0] + 20 && pictures(Plane) < before[1] + 20
end
XP = CFG["rgssVersion"].to_i == 1
def kept(view) XP || GameTransfer::VIEWPORTS.key?(view) end
check("a viewport that is disposed of before what is in it") do
  view = Viewport.new(0, 0, 50, 50)
  sprite = Sprite.new(view)
  sprite.bitmap = Bitmap.new(8, 8)
  view.dispose
  view.dispose
  4.times { scene }
  there = kept(view) && (XP || !view.game_transfer_disposed? && !view.visible && sprite.viewport.equal?(view))
  sprite.dispose
  scene
  there && view.disposed? && (XP || view.game_transfer_disposed? && !kept(view)) && view.dispose.nil?
end
check("viewports are kept as long as something is in them") do
  empty, used = Viewport.new(0, 0, 9, 9), Viewport.new(0, 0, 9, 9)
  plane = Plane.new(used)
  seen = [kept(empty) && kept(used)]
  2.times { scene }
  seen << (kept(empty) && kept(used))
  4.times { scene }
  seen << (XP || !kept(empty) && !empty.disposed? && kept(used) && !plane.disposed?)
  Window.new.viewport = empty unless XP  # after a long time
  window = Sprite.new(empty)
  scene
  seen << (kept(empty) && !window.disposed?)
  700.times { Viewport.new(0, 0, 9, 9).dispose }  # in one scene
  seen << (XP || GameTransfer::VIEWPORTS.size.between?(2, 600))
  seen == [true] * 5 || seen
end
def key(number) Win32API.new("user32", "GetAsyncKeyState", "i", "i").call(number) end
def counted(place, name)  # what a function of ours does, and how often it is called
  calls, code = 0, GameTransfer.const_get(name)
  GameTransfer.send(:remove_const, name)
  GameTransfer.const_set(name, lambda { |*given| calls += 1; yield(code, *given) })
  -> { calls.tap { calls = 0 } }
end
check("keys for a script with its own Input.update") do
  looks = counted(GameTransfer, :LOOK) { |code| code.call }
  seen = [[false, 0x20], [true, 0x20], [true, 1]].map do |own, number|
    Input.update
    9.times { Input.update unless own; key(number); Graphics.update }
    looks.call
  end
  seen == [0, 6, 6] || seen
end
check("the buttons of the mouse are asked for as such") do
  asked = []
  counted(GameTransfer, :PRESSED) { |_code, button| asked << button; button == Input::MOUSERIGHT }
  seen = [key(1), key(2) != 0, key(4), asked]
  seen == [0, true, 0, [Input::MOUSELEFT, Input::MOUSERIGHT, Input::MOUSEMIDDLE]] || seen
end
check("mkxp-z looks at the keys in Input.update") do
  calls = 0
  Input.singleton_class.class_eval do
    alias_method :engine_update, :game_transfer_update
    define_method(:game_transfer_update) { |*rest| calls += 1; engine_update(*rest) }
  end
  Input.update
  calls == 1
end
'''
SECOND_START = r'''
check("what was deleted") do
  %w[Save09.rvdata2 セーブ9.rvdata2 System/note.txt].none? { |name| File.exist?(name) || Dir.glob("**/*").include?(name) } &&
    Dir.glob("System/note*") == ["System/note2.txt"] && Dir.children("ガ") == ["각É.txt"]
end
check("what was written") { load_data("Data/Mine.rvdata2") == { 1 => 2 } && File.read("Texts/log.txt") == "one\ntwo\n" }
check("a picture that was written") { Bitmap.new("Graphics/shot").width == 8 }
check("the player's own settings") { CFG["smoothScaling"] == 3 && CFG["windowTitle"].size == 4 }
'''
# One character in another encoding does no harm, neither on Windows nor here
MAIN = {1: b"# caf\xe9\ncase 1\nwhen 1: play\nend", 2: b"play  # caf\xe9", 3: b"# caf\xe9\nrgss_main { play }"}
MIDI = b"MThd" + struct.pack(">IHHH", 6, 0, 1, 96) + b"MTrk" + struct.pack(">I", 12) + b"\0\x90\x3c\x40\x60\x80\x3c\0\0\xff\x2f\0"


class Engine(Games):
    """Nothing here may open a window or play a sound: somebody may be using this Mac."""
    def setUp(self):
        super().setUp()
        self.data.mkdir()
        (self.data / "runtimes").symlink_to(Path(RUNTIMES).absolute())
        if not rgss._app(self.data / "runtimes"):
            self.skipTest(f"that cache has no mkxp-z {rgss.VERSION}")

    def unseen(self, *args, play=rgss.run):
        """A game that is played has no protection. Here macOS keeps it from the screen and the sound system, too."""
        how, profile, nowhere = play(*args), self.temp / "protection.sb", self.temp / "nowhere"
        profile.write_text(boot.profile_text("a test") + boot.NO_SOUND + boot.NO_SCREEN)
        how.argv = boot.sandboxed(profile, paths.real_home(), Path(RUNTIMES).resolve(), nowhere, nowhere) + how.argv
        how.env = {"SDL_VIDEODRIVER": "offscreen", "ALSOFT_DRIVERS": "null"}
        return how


@unittest.skipUnless(RUNTIMES, "GAMETRANSFER_TEST_RUNTIMES names no cache")
class EngineTests(Engine):
    def real_game(self, version, title, packed=False):
        files = {"Data/Own.dat": dump("own"), "Audio/BGM/theme.mid": MIDI, "Graphics/Pictures/Back.png": png(64)}
        if not packed:  # a patch, as games made for mkxp-z may have
            files.update({"mkxp.json": b'{"patches": ["Patch"]}', "Patch/Data/Own.dat": dump("own"),
                          "Data/Own.dat": dump("without the patch")})
        folder = self.game(version, f"{title} {version}", ini(version, title), packed=packed, Game=GAME,
                           Main=MAIN[version], files=files)
        (folder / "Backup").mkdir()  # the game saves there, too
        (folder / "Backup/.DS_Store").write_bytes(b"")
        return folder

    def test_converted_games(self):
        for version, title, packed in ((1, "冒険の書", False), (2, "Émile 😀", True), (3, "勇者の試験", True)):
            folder = self.real_game(version, title, packed)
            before = self.contents(folder)
            report = convert.convert(folder, self.temp / "out", test="quiet")
            self.assertEqual({k: v["state"] for k, v in report["checks"].items()}, {"boot": "passed", "picture": "passed"},
                             json.dumps(report["checks"], indent=1, ensure_ascii=False))
            console = Path(report["checks"]["boot"]["console"]).read_text(encoding="utf-8", errors="replace")
            self.assertRegex(console, "game: folder .*/Library/Application Support/Game Transfer/Saves/" + re.escape(title))
            self.assertIn("game: played 0 times before, 女王, own", console)
            self.assertIn("game: points 99,252,0,255 true", console)  # blue, green, red, alpha of the lowest line
            self.assertIn("game: lights 200", console)  # answered in encrypted games, too
            self.assertIn("ANGLE Metal Renderer", console)
            subprocess.run(["/usr/bin/codesign", "--verify", "--deep", "--strict", report["app"]], check=True)
            self.assertEqual(self.contents(folder), before)

    def test_played_as_it_is(self):
        folder = self.real_game(3, "女王の塔 😀")
        before = self.contents(folder)
        with mock.patch.dict(os.environ, FRAMES="30"), mock.patch.object(rgss, "run", self.unseen):
            for count in range(2):
                code, lines, _seconds = run.play(folder, limit=30, saves_to=self.temp / "elsewhere" if count else None)
                self.assertEqual(code, 0, lines)
                self.assertIn(f"game: played {count} times before, 女王, own", [line.strip() for line in lines])
                self.assertIn("game: the end after 30 frames", [line.strip() for line in lines])
        self.assertTrue((self.temp / "elsewhere/女王の塔 😀/Save1.dat").is_file())
        self.assertEqual(self.contents(folder), before)

    def test_files_and_windows_functions(self):
        """What ScriptTests checks with stand-ins, in the engine itself, and what is left of it at the next start."""
        font, checks = Path("/System/Library/Fonts/Supplemental/Andale Mono.ttf").read_bytes(), self.temp / "checks.rb"

        def prepared(*args, known=rgss._scripts):
            (name, data), *rest = known(*args)
            return [(name, IN_THE_ENGINE.encode() + data), *rest]
        for version, title, more in ((1, "女王与塔", ""), (3, "冒险与剑", ""), (3, "冒险与塔", EXTENDED)):
            folder = self.game(version, title, ini(version, title).encode("gbk"), {**FILES, "A font.ttf": font},
                               Main='load ENV["CHECKS"]')
            before = self.contents(folder)
            for code in (ANSWERED + FIRST_START + more + CHECKS, SECOND_START):
                checks.write_text(CHECK + code, encoding="utf-8")
                with mock.patch.dict(os.environ, CHECKS=str(checks), USERNAME="the user of this Mac"), \
                        mock.patch.object(rgss, "run", self.unseen), mock.patch.object(rgss, "_scripts", prepared):
                    _code, console, _seconds = run.play(folder, limit=60)
                self.assertIn(f"RGSS version {version} ", console[0])
                lines = (self.home / "checks.txt").read_text(encoding="utf-8").splitlines()
                self.assertEqual([line for line in lines if not line.startswith("ok")], [], "\n".join(console + lines))
                self.assertEqual(len(lines), code.count("\ncheck("), console)  # they all ran
                self.assertEqual(self.answered(), rgss.ANSWERED)
                left_out = [line for line in console if line.startswith("[game-transfer] video Movies/")]
                self.assertEqual(len([line for line in left_out if "left out" in line]), 6 * (code != SECOND_START))
                (self.home / f"Library/Application Support/Game Transfer/Saves/{title}/mkxp.json").write_text(
                    '{"smoothScaling": 3}', encoding="utf-8")
            self.assertEqual(self.contents(folder), before)

    def test_letters_with_marks(self):
        """ガ, É and 각 are one character in scripts and archives. A file on a Mac may have two or three for them.
        𠮷 has four bytes: with one such name mkxp-z's own way of putting letters together never came to an end. É is é
        for Windows, as A is a. And Ruby left characters out of paths that can't be seen, as in the last name."""
        names = ("ガ", "É à Г", "각", "𠮷", PERSIAN)
        code = f"found = {json.dumps(names, ensure_ascii=False)}" + '''.map do |name|
  Audio.bgm_play("Audio/BGM/" + name, 80, 100)
  pictures = %w[Pictures Titles Titles/ガ].map { |folder| Bitmap.new("Graphics/#{folder}/#{name}").width }
  pictures << Bitmap.new("Graphics/TITLES/#{name.swapcase}").width
  pictures + [name, name.swapcase].map { |data| load_data("Data/#{data}.x") }
end
$stderr.puts "game: #{found.inspect}"
30.times { Graphics.update }'''
        for version, packed in ((1, False), (1, True), (3, False), (3, True)):
            files = {f"Graphics/Pictures/{name}.png": png(8) for name in names}
            for name in names:
                others = {f"Graphics/Titles/{name}.png": png(8), f"Graphics/Titles/ガ/{name}.png": png(8),
                          f"Data/{name}.x": dump(5)}
                files.update((unicodedata.normalize("NFC" if packed else "NFD", path), others[path]) for path in others)
            folder = self.game(version, f"{PERSIAN} {version} {packed}", ini(version, "ガ"), files, packed, Main=code)
            for name in names:
                path = folder / unicodedata.normalize("NFD", f"Audio/BGM/{name}.mid")
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(MIDI)
            for path in folder.glob("Game.*"):
                path.rename(folder / f"{unicodedata.normalize('NFD', 'ガ')}{path.suffix}")
            with mock.patch.object(rgss, "run", self.unseen):
                _code, lines, _seconds = run.play(folder, limit=30)
            self.assertIn(f"game: {[[8, 8, 8, 8, 5, 5]] * 5}", [line.strip() for line in lines], "\n".join(lines))
            self.assertEqual([line for line in lines if "Unable to open" in line], [])

    def test_garbled_names(self):
        code = '''Audio.bgm_play("Audio/BGM/カモメ", 80, 100)
fog = Sprite.new
fog.bitmap = Bitmap.new("Graphics/Pictures/霧")
$stderr.puts "game: #{fog.bitmap.width}"
rgss_main { (ENV["FRAMES"] || 99999).to_i.times { Graphics.update } }'''
        for packed in (False, True):
            folder = self.garbled(f"packed {packed}", packed, code=code, picture=png(64), music=MIDI)
            check = convert.convert(folder, self.temp / f"{PERSIAN} {packed}", test="quiet")["checks"]["boot"]
            self.assertEqual(check["state"], "passed", check)
            self.assertIn("game: 64", Path(check["console"]).read_text(encoding="utf-8", errors="replace"))
            with mock.patch.dict(os.environ, FRAMES="30"), mock.patch.object(rgss, "run", self.unseen):
                _code, lines, _seconds = run.play(folder, limit=30)
            self.assertIn("game: 64", [line.strip() for line in lines])

    def test_a_script_with_an_error(self):
        """The message names the script and the line of the game, also when the error shows in a function of ours."""
        for i, code in enumerate(("nothing_like_this", "File.open('nothing like this')")):
            game = self.game(3, f"Game {i}", Main=f"rgss_main {{\n{code} }}")
            check = convert.convert(game, self.temp / f"out {i}", test="quiet")["checks"]["boot"]
            self.assertEqual((check["state"], check["errors"][0]["meaning"]),
                             ("failed", "one of its scripts stopped with an error"))
            self.assertIn("Script 'Main' line 2: ", check["errors"][0]["line"])


if __name__ == "__main__":
    unittest.main()
