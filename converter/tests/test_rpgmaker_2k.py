"""RPG Maker 2000/2003 with small games made up here: databases, maps, a Windows program and an installer in their real
formats. No game files, no network. With GAMETRANSFER_TEST_RUNTIMES (a runtimes cache that has EasyRPG Player) one game
is also converted and started for real, with an empty home folder, without a window and sound."""
import functools
import io
import lzma
import os
import plistlib
import random
import re
import shutil
import struct
import subprocess
import tempfile
import time
import unittest
import zipfile
import zlib
from pathlib import Path
from unittest import mock

import fixtures
from test_filenames import LINES
from gametransfer import boot, convert, detect, filenames, macapp, pipeline, saves
from gametransfer.engines import rpgmaker_2k as rm
from gametransfer.language import translate
from gametransfer.model import InputError, Source, ToolError, TransferError

RUNTIMES = os.environ.get("GAMETRANSFER_TEST_RUNTIMES")
JAPANESE = {0x72: "はじめから", 0x73: "つづきから", 0x75: "おわる", 0x7B: "レベル", 0x98: "はい", 0x99: "いいえ"}
CHINESE = {0x72: "新的游戏", 0x73: "继续游戏", 0x75: "结束游戏", 0x7B: "等级", 0x84: "攻击力", 0x98: "是", 0x99: "否"}
TAIWANESE = {0x72: "新的遊戲", 0x73: "繼續遊戲", 0x75: "結束遊戲", 0x7B: "等級", 0x84: "攻擊力", 0x98: "是", 0x99: "否"}
NAMES = ("タイトル", "ＢＧＭ１", "表～能力―", "未使用")
ENGLISH = {0x72: "New Game", 0x73: "Continue", 0x75: "Quit"}
TALK = {"cp932": ("ここはどこ……？", "「誰もいないようだ」", "扉には鍵がかかっている。", "もう朝か。急がないと。"),
        "gbk": ("这里是哪里……？", "“好像没有人。”", "门上了锁，打不开。", "天亮了，得快点走。"),
        "cp950": ("這裡是哪裡……？", "「好像沒有人。」", "門上了鎖，打不開。", "天亮了，得快點走。"),
        "cp949": ("여기는 어디지……?", "「아무도 없는 것 같다…」", "문이 잠겨 있다…", "벌써 아침인가? 서두르자~")}

# What people say in a game that was translated into English, as make() takes it together with Japanese names
TRANSLATED = [line.encode("cp1252").decode("latin-1")
              for line in ("Who’s there?", "I don’t know…", "“Hello, Anna.”") * 4]


# ---- making games ---------------------------------------------------------------------------------------------------
def number(n):
    out = [n & 127]
    while n > 127:
        n >>= 7
        out.append(n & 127 | 128)
    return bytes(reversed(out))


def group(entries):
    return b"".join(number(k) + number(len(v)) + v for k, v in sorted(entries.items())) + b"\0"


def many(groups):
    return number(len(groups)) + b"".join(number(i) + group(g) for i, g in enumerate(groups, 1))


def file(header, content):
    return number(len(header)) + header.encode() + content


def make(folder, maker=2000, title=b"A Test", complete=b"1", terms=None, code_page="cp1252",
         names=("title", "system", "world", "unused"), have=("title", "system", "world"), exe=b"MZ", shown=(), said=(),
         music=None):
    """A game's folder. names: what its database calls the title picture, the system picture, the chipset of its only
    map, and one that no map uses; have: those of them that are there as files, or "all"; shown: pictures that only an
    event on the map names; said: what people say there; music: what the list of maps names for the only one."""
    folder.mkdir(parents=True)
    raw = [name.encode(code_page) for name in names]
    system = {0x11: raw[0], 0x13: raw[1], 0x16: number(1), 0x17: number(1), 0x1F: group({1: b"(OFF)"})}
    if maker == 2003:
        system[0x0A] = number(2003)
    (folder / "RPG_RT.ldb").write_bytes(file("LcfDataBase", group({
        0x0B: many([{0x01: b"Anna"}]), 0x14: many([{0x01: b"a", 0x02: raw[2]}, {0x01: b"b", 0x02: raw[3]}]),
        0x15: group({k: v.encode(code_page) for k, v in (terms or {0x72: "New Game"}).items()}), 0x16: group(system)})))
    first = {0x01: b"First", 0x04: number(1)}
    if music:
        first.update({0x0B: number(2), 0x0C: group({1: music.encode(code_page)})})
        (folder / "Music").mkdir()
        (folder / "Music" / f"{music}.mid").write_bytes(b"MThd")
    places = number(2) + number(0) + group({0x01: b"Top"}) + number(1) + group(first)
    start = group({0x01: number(1), 0x02: number(5), 0x03: number(5)})
    (folder / "RPG_RT.lmt").write_bytes(file("LcfMapTree", places + bytes([2, 0, 1, 1]) + start))
    shows = b"".join(number(11110) + b"\0" + number(len(raw)) + raw + number(14) + bytes(14)
                     for raw in (name.encode(code_page) for name in shown))
    shows += b"".join(number(20110 if i % 2 else 10110) + b"\0" + number(len(raw)) + raw + b"\0"
                      for i, raw in enumerate(text.encode(code_page) for text in said)) + bytes(4)
    event = {0x01: b"E", 0x05: many([{0x33: number(len(shows)), 0x34: shows}])}
    (folder / "Map0001.lmu").write_bytes(file("LcfMapUnit", group({1: number(1), 2: number(20), 3: number(15),
                                                                   0x51: many([event] if shown or said else [])})))
    if title is not None:
        (folder / "RPG_RT.ini").write_bytes(b"[RPG_RT]\r\nGameTitle=" + title + b"\r\nMapEditMode=2\r\nFullPackageFlag="
                                            + complete + b"\r\n")
    if exe:
        (folder / "RPG_RT.exe").write_bytes(exe)
    for place, name, size in zip(("Title", "System", "ChipSet", "ChipSet"), names,
                                 ((320, 240), (160, 80), (480, 256), (480, 256))):
        (folder / place).mkdir(exist_ok=True)
        if have == "all" or name in have:
            (folder / place / f"{name}.png").write_bytes(picture(*size))
    for name in shown:
        (folder / "Picture").mkdir(exist_ok=True)
        (folder / "Picture" / f"{name}.png").write_bytes(picture(8, 8))
    return folder


def numbers(raw):
    """How Finder writes a name that is no text for it."""
    return "".join("\\\\" if b == 92 else chr(b) if b < 127 else f"\\{b:03o}" for b in raw)


@functools.lru_cache(None)
def picture(width, height):
    """A PNG with a palette, as these games have them, in many colours."""
    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))
    rows = b"".join(b"\0" + bytes((x // 3 + y // 5) % 251 for x in range(width)) for y in range(height))
    palette = b"".join(bytes((i, 255 - i, i * 7 % 256)) for i in range(256))
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 3, 0, 0, 0)) + \
        chunk(b"PLTE", palette) + chunk(b"IDAT", zlib.compress(rows)) + chunk(b"IEND", b"")


ENGINE = fixtures.program({"XYZ": {"LOGO1": b"XYZ1"}, 2: {"EXFONT": b"BM"}})


def installer(files, product="RPG MAKER 2000 Runtime Package"):
    """An installer as NSIS 2 makes them: {(folder or None, name): content}. A folder of None is a temporary one."""
    def packed(data):
        settings = [{"id": lzma.FILTER_LZMA1, "dict_size": 1 << 16, "lc": 3, "lp": 0, "pb": 2}]
        data = b"\x5d" + struct.pack("<I", 1 << 16) + lzma.compress(data, lzma.FORMAT_RAW, filters=settings)
        return struct.pack("<I", 0x80000000 | len(data)) + data
    commands, texts, content = b"", b"\0" + product.encode() + b"\0", b""

    def text(raw):
        nonlocal texts
        texts += raw + b"\0"
        return len(texts) - len(raw) - 1
    for (folder, name), data in files.items():
        place = b"\xfd\x9f\x80\\" + folder.encode() if folder else b"\xfd\x9a\x80"  # the program's folder, or another
        commands += struct.pack("<7I", 11, text(place), 1, 0, 0, 0, 0)
        commands += struct.pack("<7I", 20, 0, text(name.encode("cp1252")), len(content), 0, 0, 0)
        content += packed(data) if len(content) % 2 else struct.pack("<I", len(data)) + data  # small ones aren't packed
    at = 4 + 8 * 8
    blocks = [(0, 0), (0, 0), (at, 2 * len(files)), (at + len(commands), 0), (at + len(commands) + len(texts), 1)]
    header = struct.pack("<I", 0) + b"".join(struct.pack("<II", *b) for b in blocks + [(0, 0)] * 3) + commands + texts
    return b"MZ" + bytes(514) + b"\xef\xbe\xad\xdeNullsoftInst" + bytes(8) + packed(header) + content


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(os.path.realpath(tmp.name))
        self.home = self.tmp / "home"
        self.home.mkdir()
        self.support = self.home / "Library/Application Support/Game Transfer"
        patch = mock.patch.dict(os.environ, {"HOME": str(self.home), "GAMETRANSFER_DATA_DIR": str(self.tmp / "data"),
                                             "GAMETRANSFER_LANG": "en"})
        patch.start()
        self.addCleanup(patch.stop)

    def make(self, name="game", **options):
        return make(self.tmp / name, **options)

    def look(self, path=None, **options):
        game = rm.inspect(Source(path or self.make(**options)))
        if game:
            game.app_name = "The App"
        return game

    def needs(self, game):
        return {need.id: need for need in rm.needs(game, {})}

    def place(self, game, kind="Saves"):
        """The folder for the game's saves, or the one for its settings ("Profiles")."""
        return self.home / saves.default_folder(game)[2:].replace("/Saves/", f"/{kind}/")

    def files(self, folder):
        return sorted(str(p.relative_to(folder)) for p in folder.rglob("*") if p.is_file())


class RecognisingTests(Base):
    def test_which_maker(self):
        for maker in (2000, 2003):
            game = self.look(name=str(maker), maker=maker)
            self.assertEqual((game.engine, game.engine_name, game.title, game.problems),
                             (f"rpgmaker-{maker}", f"RPG Maker {maker}", "A Test", []))
            self.assertIn(game.engine, (rm.ID, *rm.ALSO))

    def test_through_the_common_detection(self):
        game, backend = detect.identify(self.make())
        self.assertEqual((game.title, game.app_name, backend.ID), ("A Test", "A Test", "rpgmaker-2000"))

    def test_any_case(self):
        folder = self.make(exe=fixtures.exe(version={"FileVersion": "1, 0, 9, 1"}))
        for path in list(folder.iterdir()):
            path.rename(folder / path.name.upper())
        game = self.look(folder)
        self.assertEqual((game.title, game.engine_version), ("A Test", "1.0.9.1"))
        self.assertEqual(game.facts["missing"], ["ChipSet/unused"])

    def test_a_copy_that_is_not_complete(self):
        folder = self.make()
        kept = {name: (folder / name).read_bytes() for name in ("RPG_RT.lmt", "RPG_RT.ldb", "Map0001.lmu")}
        for name in kept:
            (folder / name).unlink()
            game = self.look(folder)
            self.assertEqual((game.title, len(game.problems)), ("A Test", 1), name)
            self.assertIn(name, game.problems[0])
            self.assertIn("isn't complete", game.problems[0])
            (folder / name).write_bytes(kept[name])
        self.assertEqual(self.look(folder).problems, [])
        start = group({0x01: number(1), 0x02: number(5), 0x03: number(5)})
        self.assertTrue(kept["RPG_RT.lmt"].endswith(start))
        (folder / "RPG_RT.lmt").write_bytes(kept["RPG_RT.lmt"][:-len(start)] + group({0x01: number(7)}))
        self.assertIn("Map0007.lmu", self.look(folder).problems[0], "a map that isn't even in the list")
        for name in ("Map0001.lmu", "RPG_RT.ldb"):
            folder = self.make(f"without the end of {name}", said=("A long story.",))
            whole = (folder / name).read_bytes()
            for size in (6, 12, 20):
                (folder / name).write_bytes(whole[:-size])
                self.assertEqual(len(self.look(folder).problems), 1, (name, size))

    def test_only_the_engine(self):
        folder, program = self.tmp / "Alone", fixtures.exe(machine=0x14C)
        folder.mkdir()
        self.assertIsNone(rm.inspect(Source(folder)))
        (folder / "RPG_RT.exe").write_bytes(ENGINE)
        for chosen in (folder, folder / "RPG_RT.exe"):
            self.assertIn("only the engine", self.look(chosen).problems[0])
        (folder / "Other.exe").write_bytes(program)
        self.assertIsNone(rm.inspect(Source(folder / "Other.exe")), "the user chose another program")
        (folder / "RPG_RT.exe").write_bytes(fixtures.exe(machine=0x14C, sections=[(".enigma1", bytes(16))]))
        self.assertIsNone(rm.inspect(Source(folder)), "the whole game may be in there")
        (folder / "RPG_RT.exe").rename(folder / "Play.exe")
        (folder / "Play.exe").write_bytes(ENGINE)
        self.assertIn("only the engine", self.look(folder / "Play.exe").problems[0])

    def test_maps_that_are_not_there(self):
        folder = self.make()
        self.assertNotIn("maps", self.needs(self.look(folder)))
        tree, first = (folder / "RPG_RT.lmt").read_bytes(), (folder / "Map0001.lmu").read_bytes()
        more = [number(n) + group({0x01: b"?", 0x04: number(kind)}) for n, kind in ((2, 1), (3, 1), (4, 2), (5, 1))]
        (folder / "RPG_RT.lmt").write_bytes(tree.replace(number(10) + b"LcfMapTree" + number(2) + number(0) + group(
            {0x01: b"Top"}), number(10) + b"LcfMapTree" + number(6) + number(0) + group({0x01: b"Top"}) + b"".join(more)))
        (folder / "MAP0003.LMU").write_bytes(first)
        (folder / "Map0005.lmu").write_bytes(bytes(len(first)))  # a download that didn't come to its end
        game = self.look(folder)
        need = self.needs(game)["maps"]
        self.assertEqual((game.problems, need.status, need.files), ([], "warning", ["Map0002.lmu", "Map0005.lmu"]))
        self.assertIn("(2 of 4)", need.summary, "number 4 is only a part of a map")

    def test_titles(self):
        for i, (title, raw, code_page) in enumerate((
                ("ソフト～能力", None, "cp932"), ("测试游戏：繁花", None, "gbk"), ("測試遊戲：繁花", None, "cp950"),
                ("테스트 게임", None, "cp949"), ("Тестовая игра", None, "cp1251"), ("Übergrößenträger", None, "cp1252"),
                ("ゆめの中", "ゆめの中".encode("utf-8"), None), ("ゆめの中", "ゆめの中".encode("utf-8-sig"), None))):
            game = self.look(name=str(i), title=raw or title.encode(code_page))
            self.assertEqual(game.title, title)
            self.assertIsNone(game.facts["encoding"], "nothing proves it, so the player finds out itself")

    def test_the_texts_tell_a_short_title(self):
        self.assertEqual(self.look(title="夢2kki".encode("cp932"), terms=JAPANESE, code_page="cp932").title, "夢2kki")

    def test_the_words_of_the_menu_are_english(self):
        """The player looks at the menu and takes such a game for a Western one: everything that people say in it would
        be unreadable. So it is told the code page when there is enough text."""
        english = ("N\xb0 5: where am I?", "She said: \x93caf\xe9\x94.") * 20
        for title, code_page in (("森", "cp932"), ("鬼", "cp932"), ("雾中梦", "gbk"), ("学校", "gbk"), ("夢", "cp950"),
                                 ("歸來", "cp950"), ("꿈", "cp949"), ("마왕", "cp949")):
            folder = self.make(title, title=title.encode(code_page), terms=ENGLISH, code_page=code_page,
                               said=TALK[code_page] * 3)
            game = self.look(folder)
            self.assertEqual((game.title, game.facts["encoding"]), (title, rm.CODE_PAGES[code_page]))
            shows = b"".join(number(10110) + b"\0" + number(len(raw)) + raw + b"\0"
                             for raw in (text.encode("latin-1") for text in english)) + bytes(4)
            event = {0x01: b"E", 0x05: many([{0x33: number(len(shows)), 0x34: shows}])}
            (folder / "Map0002.lmu").write_bytes(file("LcfMapUnit", group({0x51: many([event])})))
            self.assertEqual(self.look(folder).facts["encoding"], rm.CODE_PAGES[code_page], "among English ones")

    def test_what_people_say(self):
        """In the events of maps and in those that all maps share. Other data can look like such a command."""
        def says(command, text, end=b"\0"):
            return number(command) + b"\0" + number(len(text)) + text + end
        first, second = "……誰？".encode("cp932"), "森だ。".encode("cp932")
        events = says(10110, first) + says(11110, first) + says(20110, second) + says(10110, b"Hi") + says(
            10110, second, b"\5") + number(10110) + b"\0\x7f" + first
        self.assertEqual(list(rm._spoken(events)), [first, second])
        folder = self.make(title="森".encode("cp932"), terms=ENGLISH)
        self.assertIsNone(self.look(folder).facts["encoding"])
        data, shows = (folder / "RPG_RT.ldb").read_bytes(), says(10110, first) * 20 + bytes(4)
        (folder / "RPG_RT.ldb").write_bytes(data[:-1] + number(0x19) + number(len(shows)) + shows + b"\0")
        self.assertEqual(self.look(folder).facts["encoding"], rm.CODE_PAGES["cp932"])

    def test_a_title_and_nothing_else(self):
        """Neither words of the menu nor anything that people say, nor a file name with more than a to z."""
        for code_page, titles in {"cp932": ("霧の灯台", "魔女と時計塔"), "gbk": ("勇者与猫", "公主与雪", "月光灯塔", "学校"),
                                  "cp950": ("霧中燈塔", "紙船少年"), "cp949": ("종이배 소년", "마왕"),
                                  "cp1251": ("Тень", "Бумажный кораблик", "ЛЕС")}.items():
            for title in titles:
                folder = self.make(title, title=title.encode(code_page), names=("a", "b", "c", "d"), terms=ENGLISH)
                self.assertEqual(self.look(folder).title, title)

    def test_not_enough_text(self):
        game = self.look(title="森".encode("cp932"), terms=ENGLISH, code_page="cp932", said=TALK["cp932"])
        self.assertEqual((game.title, game.facts["code_page"], game.facts["encoding"]), ("森", "cp932", None))
        western = ["Übermut tut selten gut", "Où est-elle allée ?", "Öl", "\xb0\xb0\xb0"] * 40
        game = self.look(name="western", title="Öl".encode("cp1252"), said=western)
        self.assertEqual((game.title, game.facts["code_page"], game.facts["encoding"]), ("Öl", None, None))

    def test_no_title(self):
        self.assertEqual(self.look(self.make("The Folder", title=None)).title, "The Folder")

    def test_damaged_and_encrypted(self):
        folder = self.make()
        data = (folder / "RPG_RT.ldb").read_bytes()
        for broken in (b"", data[:20], data[:12] + bytes(range(64, 128))):
            (folder / "RPG_RT.ldb").write_bytes(broken)
            game = self.look(folder)
            self.assertEqual((game.title, len(game.problems)), ("A Test", 1), broken)
        for name in ("RPG_RT.ldb", "RPG_RT.lmt"):
            (folder / name).unlink()
        (folder / "RPG_RT.rs1").write_bytes(b"?")
        self.assertIn("encrypted", self.look(folder).problems[0])

    def test_any_damage(self):
        """Wherever a file ends or has other bytes: a game, with or without a problem, and no error."""
        folder = self.make(names=NAMES, code_page="cp932", have="all", terms=JAPANESE, said=TALK["cp932"], shown=("絵",))
        order = random.Random(5)
        for name in ("RPG_RT.ldb", "RPG_RT.lmt", "Map0001.lmu"):
            data = (folder / name).read_bytes()
            for i in range(0, len(data), 1 + len(data) // 120):
                changed = bytearray(data)
                changed[i] = order.randrange(256)
                for broken in (data[:i], data[:i] + bytes(len(data) - i), bytes(changed)):
                    (folder / name).write_bytes(broken)
                    self.assertLess(len(self.look(folder).problems), 2, (name, i))
            (folder / name).write_bytes(data)
        self.assertEqual(self.look(folder).problems, [])

    def test_a_long_number(self):
        folder, started = self.make(), time.monotonic()
        (folder / "RPG_RT.ldb").write_bytes(b"\xff" * 1_000_000)
        self.assertEqual(len(self.look(folder).problems), 1)
        self.assertLess(time.monotonic() - started, 2)

    def test_a_database_that_cant_be_read(self):
        folder = self.make()
        (folder / "RPG_RT.ldb").chmod(0)
        self.assertEqual(self.look(folder).problems, ["RPG_RT.ldb can't be read: Permission denied."])

    def test_a_renamed_engine(self):
        folder = self.make(exe=None)
        (folder / "Config.exe").write_bytes(fixtures.exe(machine=0x14C))
        self.assertEqual(self.look(folder).exe.name, "Config.exe", "the only one")
        (folder / "Play.exe").write_bytes(ENGINE)
        self.assertEqual(self.look(folder).exe.name, "Play.exe")
        self.assertEqual(self.look(folder / "Config.exe").exe.name, "Play.exe")
        (folder / "Play2.exe").write_bytes(fixtures.program({2: {"EXFONT": b"BM"}}))
        self.assertEqual(self.look(folder / "Play2.exe").exe.name, "Play2.exe", "the user chose this one")
        (folder / "RPG_RT.exe").write_bytes(b"MZ")
        self.assertEqual(self.look(folder).exe.name, "RPG_RT.exe")


class FileNameTests(Base):
    """File names that a program for unpacking has read in the wrong code page."""

    def check(self, change, garbled=True, names=NAMES, code_page="cp932", terms=JAPANESE, zipped=None, **more):
        """change: what became of a file's name. Is the game recognised, and are the names right again in the app?
        zipped: the code page of the names in the archive, if it isn't the one of the game's data"""
        folder = self.make(f"game {len(list(self.tmp.iterdir()))}", names=names, have="all", code_page=code_page,
                           terms=terms, **more)
        right = self.files(folder)
        for path in [*folder.rglob("*.png"), *folder.rglob("*.mid")]:
            path.rename(path.parent / change(path.name))
        before, game = self.files(folder), self.look(folder)
        self.assertEqual((game.facts["code_page"], game.facts["encoding"]),
                         (zipped or code_page, rm.CODE_PAGES[code_page]))
        self.assertEqual((game.facts["names_garbled"], game.facts["missing"]), (garbled, []), before)
        self.assertEqual("names" in self.needs(game), garbled)
        copy = self.tmp / f"copy of {folder.name}"
        rm._copy(game, copy)
        self.assertEqual((self.files(copy), self.files(folder)), (right, before))

    def test_right_names_stay(self):
        def same(name):
            return name
        self.check(same, garbled=False)
        self.check(same, garbled=False, names=("系统", "Ω", "标题～1", "奴"), code_page="gbk", terms=CHINESE)
        self.check(same, garbled=False, names=("Tür", "Öl", "Straße", "é"), code_page="cp1252", terms=None)
        self.check(same, garbled=False, names=("Игра", "Ящик", "Лес", "ж"), code_page="cp1251", terms=None)

    def test_read_as_western_text(self):
        for wrong in ("mac_roman", "cp437", "latin-1", "cp850", "cp852", "cp866"):
            self.check(lambda name: name.encode("cp932").decode(wrong))
        # Windows-1252 has no character for five values, and some programs use control characters for them
        self.check(lambda name: "".join(bytes([b]).decode("cp1252", "ignore") or chr(b) for b in name.encode("cp932")),
                   names=("主人公", "戦闘", "森", "村人"))
        for terms in (CHINESE, ENGLISH):
            self.check(lambda name: name.encode("gbk").decode("mac_roman"), names=("标题", "系统二", "世界", "龍"),
                       code_page="gbk", terms=terms)

    def test_finder_takes_some_names_for_utf_8(self):
        def finder(name):
            raw = name.encode("gbk")
            try:
                return raw.decode("utf-8")
            except UnicodeDecodeError:
                return raw.decode("mac_roman")
        names = ("标题画面", "系统", "酶", "世界")
        self.assertEqual([finder(name) for name in names[1:3]], ["ϵͳ", "ø"])
        self.check(finder, names=names, code_page="gbk", terms=CHINESE)
        names = ("标题画面", "系统", "学校", "世界")
        self.assertEqual([finder(name) for name in names[1:3]], ["ϵͳ", "ѧУ"])
        self.check(lambda name: finder(name) if name[:2] in names[1:3] else name, names=names, code_page="gbk",
                   terms=CHINESE)

    def test_finder_on_a_chinese_mac(self):
        def finder(name):
            raw = name.encode("cp932")
            if name == "ＢＧＭ１.png":  # it has a character for each of these bytes; the other names are no text for it
                return raw.decode("latin-1").replace("\x82", "\uf881")
            return numbers(raw)
        self.assertEqual(finder("表.png"), "\\225\\\\.png")
        self.check(finder)

    def test_a_game_from_taiwan_on_a_chinese_mac(self):
        """Finder takes 標題 for other characters, and loses a part of 題. The game's data still has it."""
        def finder(name):
            raw = name.encode("cp950")
            try:
                return filenames.lossy(raw).decode("gb2312")
            except UnicodeDecodeError:
                return numbers(raw)
        self.assertEqual([finder(name) for name in ("標題", "開場", "系統")], ["夹媚", "洱初", "\\250t\\262\\316"])
        for names, shown in ((("標題", "系統", "開場", "武器"), ("少女", "森林")), (("系統", "武器", "a", "b"), ("標題", "開場"))):
            self.check(finder, names=names, code_page="cp950", terms=TAIWANESE, shown=shown)

    def test_names_that_could_be_two(self):
        def finder(name):
            try:
                return name.encode("gbk").decode("utf-8")
            except UnicodeDecodeError:
                return name
        names = ("标题", "危", "世界", "奴")
        self.assertEqual([finder(name) for name in names], ["标题", "Σ", "世界", "ū"])
        self.check(finder, names=names, code_page="gbk", terms=CHINESE)
        self.check(lambda name: name, garbled=False, names=("标题", "Σ", "世界", "ū"), code_page="gbk", terms=CHINESE)

    def test_pictures_that_only_an_event_names(self):
        shown = ("立ち絵", "夕焼け", "とても長い名前のついた一枚の絵で全部で三十二バイト以上")
        self.check(lambda name: name, garbled=False, names=("a", "b", "c", "d"), shown=shown)
        self.check(lambda name: name.encode("cp932").decode("mac_roman"), names=("a", "b", "c", "d"), shown=shown)

    def test_finder_on_a_mac_in_the_game_s_language(self):
        self.check(lambda name: name.replace("～", "〜").replace("―", "—"))
        for names, code_page, terms in ((("标题…", "系统", "雨夜～", "世界"), "gbk", CHINESE),
                                        (("標題…", "系統", "開場", "武器"), "cp950", TAIWANESE)):
            self.check(lambda name: name.replace("…", "⋯").replace("～", "〜"), names=names, code_page=code_page,
                       terms=terms)

    def test_zipped_by_windows_in_europe(self):
        """There it writes the names in DOS's code page, which isn't the one of the game's data."""
        for dos, code_page, names in (("cp850", "cp1252", ("Höhle", "Mädchen", "Tür", "Öl")),
                                      ("cp852", "cp1250", ("wieża", "łąka", "noc", "góra")),
                                      ("cp866", "cp1251", ("Пещера", "Лес", "Дом", "Ящик"))):
            # ó has the same byte in 437 and 852, so góra comes out right by itself; in German that is so for all
            for read_as in ("mac_roman", dos, *(("cp437",) if dos != "cp850" else ())):
                self.check(lambda name: name.encode(dos).decode(read_as), read_as != dos, names=names,
                           code_page=code_page, zipped=dos if read_as != dos else None, terms=None,
                           said=LINES.get(code_page, ("Кто здесь?", "Никого не видно.", "Дверь заперта.")))

    def test_letters_that_several_code_pages_have(self):
        """The bytes of á and ö are the same in several. The texts tell which one it is."""
        for code_page, names in (("cp1250", ("góra", "król", "a", "b")), ("cp1254", ("köy", "gökyüzü", "a", "b")),
                                 ("cp1252", ("Höhle", "Öl", "a", "b"))):
            self.check(lambda name: name, garbled=False, names=names, code_page=code_page, terms=None,
                       said=LINES[code_page])
        self.assertEqual(rm.CODE_PAGES["cp1254"], "ibm-5350_P100-1998")
        game = self.look(names=("góra", "król", "a", "b"), have="all", code_page="cp1250", said=LINES["cp1250"][:1])
        self.assertEqual((game.facts["encoding"], game.facts["names_garbled"]), (None, False), "too little to tell")

    def test_letters_that_only_the_names_tell(self):
        """ă and â in these texts could be ã and â in another language as well. But the names have an ă."""
        said = ("Fata stă la poartă.", "Bună seara.", "O noapte lungă.", "Am o carte nouă.", "Vreau apă.", "E adâncă.",
                "Lampa e stinsă.", "Sunt obosită.", "Uite o fereastră.", "Afară plouă.")
        self.assertEqual(filenames.european([line.encode("cp1250") for line in said]), ("cp1252", False))
        self.check(lambda name: name, garbled=False, names=("pădure", "casă", "grădină", "noapte"), code_page="cp1250",
                   terms=None, said=said)

    def test_names_with_a_backslash(self):
        """The second byte of ソ, 表, 能 and 予 is one. That doesn't make a folder of what is before it."""
        folder = self.make(names=NAMES, have="all", code_page="cp932", terms=JAPANESE)
        for name in ("操作表.txt", "ソフト.txt", "能力.txt", "予告.txt"):
            (folder / name.encode("cp932").decode("mac_roman")).write_text("")
        for path in list(folder.rglob("*.png")):
            path.rename(path.parent / path.name.encode("cp932").decode("mac_roman"))
        self.assertEqual(sum("\\" in path.name for path in folder.iterdir()), 4)
        self.assertTrue(detect.identify(folder)[0].facts["names_garbled"])
        for name in ("Picture\\a.png", "Picture\\b.png", "Sound\\c.wav"):  # these do
            (folder / name).write_text("")
        with self.assertRaisesRegex(InputError, "aren't in their folders"):
            detect.identify(folder)

    def test_music_that_only_the_list_of_maps_names(self):
        self.check(lambda name: name.encode("cp932").decode("mac_roman"), names=("a", "b", "c", "d"), music="町のテーマ")

    def test_a_translated_game_whose_files_have_their_first_names(self):
        """With English texts the player looks for what they are on an English PC, control characters and all."""
        first = ("森の塔", "主人公～1", "基本", "タイトル")
        names = [name.encode("cp932").decode("latin-1") for name in first]
        folder = self.make(names=names, have="all", code_page="latin-1", said=TRANSLATED)
        for wrong, right in zip(names, first):
            path = next(folder.rglob(f"{wrong}.png"))
            path.rename(path.parent / f"{right}.png")
        game = self.look(folder)
        self.assertEqual((game.facts["encoding"], game.facts["missing"], game.facts["names_left"]),
                         (rm.CODE_PAGES["cp1252"], [], []))
        self.assertIn("The game was translated", self.needs(game)["names"].summary)
        rm._copy(game, self.tmp / "copy")
        self.assertEqual({Path(name).stem for name in self.files(self.tmp / "copy") if name.endswith(".png")},
                         {"\x90X‚Ì“ƒ", "Žå\x90lŒö\x81`1", "Šî–{", "ƒ^ƒCƒgƒ‹"})

    def test_a_translated_game_with_the_half_of_a_character_that_is_a_backslash(self):
        """能, 表, ソ and 十 have one. The player looks for what is after it in a folder with the name before it."""
        first = ("能力表", "表ソフト", "十字架", "ソフト")
        names = [name.encode("cp932").decode("latin-1") for name in first]
        for read_as, message in (("cp932", "The game was translated"), ("mac_roman", "has garbled some")):
            folder = self.make(read_as, names=names, have="all", code_page="latin-1", said=TRANSLATED)
            for path in list(folder.rglob("*.png")):
                path.rename(path.parent / (path.stem.encode("latin-1").decode(read_as) + ".png"))
            for name in ("操作表.txt", "ソフト.txt", "能力.txt", "予告.txt"):  # they don't look like lost folders
                (folder / name.encode("cp932").decode(read_as)).write_text("")
            game, _backend = detect.identify(folder)
            self.assertEqual((game.facts["encoding"], game.facts["missing"]), (rm.CODE_PAGES["cp1252"], []))
            self.assertIn(message, self.needs(game)["names"].summary)
            rm._copy(game, self.tmp / f"copy {read_as}")
            self.assertEqual({name for name in self.files(self.tmp / f"copy {read_as}") if name.endswith(".png")},
                             {"Title/”/—Í•.png", "System/•/ƒ/ƒtƒg.png", "ChipSet/\x8f/Žš‰Ë.png", "ChipSet/ƒ/ƒtƒg.png"})
            (folder / "Title" / f"{first[0].encode('cp932').decode(read_as)}.png").unlink()
            self.assertEqual(len(self.look(folder).facts["missing"]), 1)

    def test_the_code_page_that_the_game_names_itself(self):
        folder = self.make(names=NAMES, have="all", code_page="cp932")
        with open(folder / "RPG_RT.ini", "ab") as file:
            file.write(b"[EasyRPG]\r\nEncoding=932\r\n")
        for path in list(folder.rglob("*.png")):
            path.rename(path.parent / path.name.encode("cp932").decode("mac_roman"))
        game = self.look(folder)
        self.assertEqual((game.facts["code_page"], game.facts["encoding"], game.facts["missing"]), ("cp932", None, []))

    def test_a_code_page_that_only_the_game_s_settings_tell(self):
        """The player reads a number below [EasyRPG] itself. Nothing else counts for it, so then it has to be told."""
        for number, (line, code_page, encoding) in enumerate((
                (b"[EasyRPG]\r\nEncoding=936\r\n", "gbk", None), (b"[easyrpg]\r\nencoding = 936\r\n", "gbk", None),
                (b"[EasyRPG]\r\nEncoding=1253\r\n", "cp932", None), (b"[EasyRPG]\r\nEncoding=\r\n", "cp932", "cp932"),
                (b"[EasyRPG]\r\nEncoding=auto\r\n", "cp932", "cp932"), (b"Encoding=936\r\n", "cp932", "cp932"),
                (b"[EasyRPG]\r\n[Other]\r\nEncoding=936\r\n", "cp932", "cp932"))):
            folder = self.make(str(number), names=("a", "b", "c", "d"), terms=ENGLISH, code_page="cp932",
                               said=TALK["cp932"] * 3)
            with open(folder / "RPG_RT.ini", "ab") as file:
                file.write(line)
            facts = self.look(folder).facts
            self.assertEqual((facts["code_page"], facts["encoding"]),
                             (code_page, encoding and rm.CODE_PAGES[encoding]), line)

    def test_names_that_nobody_can_put_right(self):
        folder = self.make(names=NAMES, have="all", code_page="cp932", terms=JAPANESE)
        (folder / "Title" / "タイトル.png").rename(folder / "Title" / r"\377\376.png")
        need = self.needs(self.look(folder))["names"]
        self.assertEqual((need.status, need.files), ("warning", [r"\377\376"]))

    def test_unpacked_on_a_chinese_pc(self):
        def on_that_pc(name):
            return name.encode("cp932").decode("gbk")
        names = ("タイトル", "システム", "基本", "未使用")
        self.check(on_that_pc, names=names)
        self.check(on_that_pc, names=names, terms=ENGLISH, said=TALK["cp932"], title="ゆめ".encode("cp932"))
        self.check(on_that_pc, names=names, terms=ENGLISH, title="霧の灯台".encode("cp932"))

    def test_a_name_leads_to_no_other_folder(self):
        """Finder writes numbers only for bytes from 128 up. A crafted archive could have them for a slash."""
        for name in (r"\212\212\057..\057..\057evil", r"\212\212\000evil"):
            right = filenames.right_name(name, {"code_page": "cp932", "names_read_as": "cp932", "settled": {}})
            self.assertNotRegex(right, "[/\0]")

    def test_translated_games(self):
        """English texts with Japanese names; Chinese texts with names as a Chinese PC shows the Japanese ones."""
        self.check(lambda name: name, garbled=False, terms={0x72: "New Game", 0x73: "Continue", 0x75: "Quit"})
        names = tuple(name.encode("cp932").decode("gbk") for name in ("タイトル", "システム", "基本", "未使用"))
        self.check(lambda name: name, garbled=False, names=names, code_page="gbk", terms=CHINESE)

    def test_other_folders_and_the_game_s_name(self):
        def wrong(name):
            return name.encode("cp932").decode("mac_roman")
        folder = self.make(names=NAMES, have="all", code_page="cp932", terms=JAPANESE, title=None)
        for path in list(folder.rglob("*.png")):
            path.rename(path.parent / wrong(path.name))
        (folder / wrong("素材")).mkdir()
        (folder / wrong("素材") / wrong("説明")).write_text("")
        game = self.look(folder.rename(folder.parent / wrong("夢の中")))
        rm._copy(game, self.tmp / "copy")
        self.assertEqual(game.title, "夢の中")
        self.assertIn("素材/説明", self.files(self.tmp / "copy"))


class NeedsTests(Base):
    def test_when_the_rtp_is_needed(self):
        for i, (complete, have, needed) in enumerate((
                (b"1", ("title", "system", "world"), False), (b"1", ("title", "system", "unused"), True),
                (b"0", ("title", "system", "world"), True), (b"0", "all", False))):
            game = self.look(name=str(i), complete=complete, have=have)
            self.assertEqual(game.facts["needs_rtp"], needed, (complete, have))
            self.assertEqual("rtp" in self.needs(game), needed)
            self.assertEqual(self.needs(game)["easyrpg"].status, "ready")

    def test_the_original_rtp(self):
        game = self.look(have=(), maker=2003)
        need = self.needs(game)["rtp"]
        self.assertEqual((need.status, need.blocking), ("warning", False))
        self.assertEqual(need.files, ["ChipSet/world", "System/system", "Title/title", "ChipSet/unused"])
        self.assertEqual((need.action.kind, need.action.url), (rm.PACKAGES[1], rm.ORIGINAL_RTP_PAGE))
        Path(os.path.expanduser(need.action.install_dir)).mkdir(parents=True)
        self.assertEqual(self.needs(game)["rtp"].status, "ready")

    def test_files_named_by_the_database_and_the_maps(self):
        def sound(name):
            return group({1: name})
        found = rm._names({
            0x0B: many([{0x03: b"hero", 0x0F: b"face"}]), 0x0C: many([{0x10: sound(b"spell")}]),
            0x0E: many([{0x02: b"slime"}]),
            0x10: many([{0x04: b"field", 0x0F: sound(b"steps"), 0x15: b"front", 0x1F: b"back"}]),
            0x13: many([{0x02: b"cut", 0x06: many([{0x02: sound(b"hit")}])}, {0x02: b"big", 0x03: b"\1"}]),
            0x14: many([{0x02: b"world"}]),
            0x20: many([{0x0A: many([{0x02: b"pose"}, {0x02: b"no", 0x04: b"\1"}]), 0x0B: many([{0x02: b"sword"}])}]),
            0x16: group({0x0B: b"boat", 0x11: b"title", 0x12: b"over", 0x13: b"system", 0x14: b"system2",
                         0x1F: sound(b"theme"), 0x20: sound(b"(OFF)"), 0x29: sound(b"cursor")})},
            [{0x0B: b"\2", 0x0C: sound(b"town"), 0x15: b"\2", 0x16: b"cave"}, {0x0C: sound(b"the parent's")}],
            [{0x1F: b"\1", 0x20: b"sky"}, {0x20: b"no"}], 2003)
        self.assertEqual(sorted(f"{place}/{name.decode()}" for place, name in found), sorted((
            "CharSet/hero FaceSet/face Sound/spell Monster/slime Backdrop/field Sound/steps Frame/front Frame/back "
            "Battle/cut Sound/hit Battle2/big ChipSet/world BattleCharSet/pose BattleWeapon/sword CharSet/boat "
            "Title/title GameOver/over System/system System2/system2 Music/theme Sound/cursor Music/town "
            "Backdrop/cave Panorama/sky").split()))

    def test_a_file_in_another_folder(self):
        folder = self.make(names=("../Picture/Night", "system", "world", "world"), have=("system", "world"))
        self.assertTrue(self.look(folder).facts["needs_rtp"])
        (folder / "PICTURE").mkdir()
        (folder / "PICTURE/night.png").write_bytes(b"")
        self.assertFalse(self.look(folder).facts["needs_rtp"])

    def test_the_free_rtp_in_chinese(self):
        """Before and after it was downloaded."""
        game = self.look(have=())
        for there in (False, True):
            with mock.patch.object(rm, "_rtp", lambda runtimes: self.tmp if there else self.tmp / "no"):
                said = self.needs(game)["rtp"].summary
            self.assertEqual("downloaded once (11 MB)" in said, not there)
            self.assertNotRegex(translate(said, "zh-Hans").replace("RPG Maker", "").replace("App", "").replace(
                "MB", ""), "[A-Za-z]")

    def test_patches(self):
        folder = self.make()
        self.assertEqual(set(self.needs(self.look(folder))), {"easyrpg"})
        for files, expected in (
                (["Harmony.dll", "ultimate_rt_eb.dll"], {}), (["accord.dll"], {"maniacs": "warning"}),
                (["Destiny.dll"], {"destiny": "unsupported"}), (["dynloader.dll"], {"dynrpg": "warning"}),
                (["dynloader.dll", "DynPlugins/DynParams.dll"], {"dynrpg": "warning"}),
                (["dynloader.dll", "DynPlugins/other.dll"], {"dynrpg": "unsupported"}),
                (["Movie/a.avi"], {"videos": "warning"}), (["steam_api.dll"], {"libraries": "optional"})):
            for name in files:
                (folder / name).parent.mkdir(exist_ok=True)
                (folder / name).write_bytes(b"")
            needs = self.needs(self.look(folder))
            self.assertEqual({k: v.status for k, v in needs.items() if k != "easyrpg"}, expected, files)
            self.assertFalse(any(need.blocking and not need.overridable for need in needs.values()))
            for name in files:
                (folder / name).unlink()


class RuntimeTests(Base):
    """What prepare() makes of a download. The made-up player isn't signed, so its check is what fails here."""

    def context(self, files):
        def download(url, dst, checksum=None, message=None):
            self.asked.append((url, checksum))
            with zipfile.ZipFile(dst, "w") as z:
                for name, content in files.items():
                    z.writestr(name, content)
        self.asked = []
        context = pipeline.Context(self.tmp, {})
        context.download = download
        return context

    def test_the_free_rtp(self):
        context = self.context({f"RTP-{rm.RTP_COMMIT}/CharSet/a.png": "a", f"RTP-{rm.RTP_COMMIT}/AUTHORS.md": "b"})
        with mock.patch.object(rm, "_player", lambda runtimes: self.tmp):
            for _again in range(2):
                runtime = rm.prepare(self.look(self.tmp / "game" if _again else self.make(have=())), context)
                self.assertEqual(self.files(runtime["rtp"]), ["AUTHORS.md", "CharSet/a.png"])
            self.assertEqual(self.asked, [(rm.RTP_URL, rm.RTP_SHA256)])
            self.assertEqual([p.name for p in runtime["rtp"].parent.iterdir()], [runtime["rtp"].name])
            self.assertIsNone(rm.prepare(self.look(self.make("complete")), context)["rtp"])

    def test_a_player_that_somebody_else_has_signed(self):
        info = {"CFBundleExecutable": "EasyRPG Player", "CFBundleShortVersionString": rm.VERSION,
                "CFBundleIdentifier": "org.easyrpg.player"}
        context = self.context({"EasyRPG Player.app/Contents/Info.plist": plistlib.dumps(info),
                                "EasyRPG Player.app/Contents/MacOS/EasyRPG Player": "#!/bin/sh"})
        with self.assertRaisesRegex(ToolError, "signature"):
            rm.prepare(self.look(), context)
        self.assertEqual(self.asked, [(rm.URL, None)])
        self.assertEqual(self.files(self.tmp / "data"), [])


class OriginalRtpTests(Base):
    FILES = {(None, "helper.dll"): b"MZ", ("CharSet", "Höld1.png"): b"one" * 99, ("Music", "Town.mid"): b"two" * 999,
             ("Sound", "../../evil"): b"no"}

    def setUp(self):
        super().setUp()
        self.download = self.tmp / "setup.exe"
        self.download.write_bytes(installer(self.FILES))
        self.target = self.support / "RTP/2000"

    def test_unpacked(self):
        out = rm.install_package("rpgmaker-2000-rtp", self.download)
        self.assertEqual((out["ok"], out["source"], out["installed_to"]), (True, "setup.exe", str(self.target)))
        self.assertEqual(self.files(self.target), ["CharSet/Höld1.png", "Music/Town.mid"])
        self.assertEqual((self.target / "Music/Town.mid").read_bytes(), b"two" * 999)
        self.assertEqual([p.name for p in self.target.parent.iterdir()], ["2000"])
        self.assertEqual(self.needs(self.look(have=()))["rtp"].status, "ready")

    def test_in_a_zip(self):
        self.download.write_bytes(installer(self.FILES, "RPG MAKER 2003 Runtime Package"))
        with zipfile.ZipFile(self.tmp / "setup.zip", "w") as z:
            z.write(self.download, "RTP/setup.EXE")
        rm.install_package("rpgmaker-2003-rtp", self.tmp / "setup.zip")
        self.assertEqual(len(self.files(self.support / "RTP/2003")), 2)

    def test_files_that_are_there_stay(self):
        (self.target / "Music").mkdir(parents=True)
        (self.target / "Music/Town.mid").write_text("mine")
        rm.install_package("rpgmaker-2000-rtp", self.download)
        self.assertEqual(self.files(self.target), ["CharSet/Höld1.png", "Music/Town.mid"])
        self.assertEqual((self.target / "Music/Town.mid").read_text(), "mine")

    def test_something_else(self):
        good, empty = self.download.read_bytes(), io.BytesIO()
        zipfile.ZipFile(empty, "w").close()
        for name, data in (("x.exe", b"MZ"), ("x.exe", good[:-900]), ("x.exe", good[:600]), ("x.zip", empty.getvalue()),
                           ("x.exe", installer(self.FILES, "RPG MAKER 2003 Runtime Package")), ("x.zip", b"PK\3\4"),
                           ("x.exe", installer({(None, "a"): b""}))):
            (self.tmp / name).write_bytes(data)
            with self.assertRaisesRegex(InputError, "isn't the official RTP installer for RPG Maker 2000"):
                rm.install_package("rpgmaker-2000-rtp", self.tmp / name)
            self.assertEqual(self.files(self.home), [])
            self.assertFalse(self.target.exists())


class BuildTests(Base):
    PLAYER = '#!/bin/sh\npwd > "$HOME/got"\nfor a in "$@"; do printf "%s\\n" "$a" >> "$HOME/got"; done\n'

    def setUp(self):
        super().setUp()
        contents = self.tmp / "EasyRPG Player.app/Contents"
        (contents / "MacOS").mkdir(parents=True)
        (contents / "MacOS/EasyRPG Player").write_text(self.PLAYER)
        (contents / "MacOS/EasyRPG Player").chmod(0o755)
        (contents / "Info.plist").write_bytes(plistlib.dumps({"CFBundleExecutable": "EasyRPG Player"}))
        (contents / "CodeResources").write_text("")
        self.runtime = {"player": contents.parent, "rtp": None}

    def build(self, game):
        app = macapp.AppBuilder(self.tmp / "out" / f"{game.app_name}.app", game.app_name, game.title, "local.test")
        rm.build(game, self.runtime, app, pipeline.Context(self.tmp, {}))
        app.finish()
        return app

    def start(self, app, *args, change=lambda script: script):
        """Run the app's program (through /bin/sh: macOS checks a new program at its first start, and shows a window when
        that takes long). Returns its exit code, and the player's folder and arguments."""
        script, got = app.macos / app.executable, self.home / "got"
        script.write_text(change(script.read_text(encoding="utf-8")), encoding="utf-8")
        got.unlink(missing_ok=True)
        done = subprocess.run(["/bin/sh", str(script), *args], cwd="/", env={"HOME": str(self.home)},
                              capture_output=True, text=True)
        self.assertEqual((done.stdout, done.stderr), ("", ""))
        return done.returncode, got.read_text(encoding="utf-8").splitlines() if got.exists() else None

    def test_the_app(self):
        folder = self.make(have=(), maker=2003, exe=None)
        for name in ("Play.exe", "Setup.exe", "helper.dll", "accord.dll", "Save01.lsd", "Save01.dyn", "readme.txt",
                     "Thumbs.db", "run.bat", "Font/Font.fon"):
            (folder / name).parent.mkdir(exist_ok=True)
            (folder / name).write_bytes(ENGINE if name == "Play.exe" else b"?")
        (folder / "readme.txt").chmod(0o444)
        self.runtime["rtp"] = self.tmp / "free rtp"
        self.runtime["rtp"].mkdir()
        game = self.look(folder)
        app = self.build(game)
        self.assertEqual(self.files(app.resources / "game"), [
            "Font/Font.fon", "Map0001.lmu", "RPG_RT.exe", "RPG_RT.ini", "RPG_RT.ldb", "RPG_RT.lmt", "accord.dll",
            "readme.txt"])
        self.assertTrue(os.access(app.resources / "game/readme.txt", os.W_OK))
        self.assertEqual(self.files(app.macos), ["The App", "start"])
        self.assertFalse((app.contents / "CodeResources").exists())
        info = macapp.info(app.path)
        self.assertEqual((info["CFBundleExecutable"], info["LSMinimumSystemVersion"], info["LSArchitecturePriority"]),
                         ("start", "11.0", ["arm64", "x86_64"]))
        about = (app.resources / "About.txt").read_text(encoding="utf-8")
        self.assertIn("General Public License", about)
        self.assertIn("Creative Commons", about)
        code, got = self.start(app, "--more")
        self.assertEqual((code, got[0]), (0, str(app.resources)))
        self.assertEqual(got[1:], [
            "--project-path", "game", "--save-path", str(self.place(game)), "--config-path",
            str(self.place(game, "Profiles")), "--log-file",
            f"{self.home}/Library/Logs/Game Transfer/{self.place(game).name}.log", "--no-log-color", "--rtp-path",
            f"{self.support}/RTP/2003:rtp", "--more"])

    def test_links(self):
        """The folder may have links to files elsewhere (a big folder on another disk). In an app they can't be."""
        folder, outside = self.make(), self.tmp / "elsewhere"
        (outside / "Sound").mkdir(parents=True)
        (outside / "Sound/a.wav").write_text("a")
        (folder / "Music").mkdir()
        (folder / "Sound").symlink_to(outside / "Sound")
        (folder / "Music/b.wav").symlink_to("../Title/title.png")
        app = self.build(self.look(folder))
        self.assertEqual((app.resources / "game/Sound/a.wav").read_text(), "a")
        self.assertTrue((app.resources / "game/Music/b.wav").exists())
        shutil.rmtree(app.path)
        (folder / "Music/c.wav").symlink_to(outside / "Sound/a.wav")
        with self.assertRaisesRegex(TransferError, r"link to another place: Music/c\.wav leads to .*elsewhere/Sound/a\."):
            self.build(self.look(folder))

    def test_the_check_shows_and_plays_nothing(self):
        """The common test start with a program that says what the player says. Whoever plays in test mode gets a window
        and sound."""
        game = self.look()
        (game.folder / "first.png").write_bytes(picture(64, 48))
        (self.runtime["player"] / "Contents/MacOS/EasyRPG Player").write_text("""#!/bin/sh
echo "got $SDL_VIDEO_DRIVER $SDL_AUDIO_DRIVER $*"
echo "[2026-12-26 14:02:38] Debug: Engine configured as: 2k=true 2k3=false MajorUpdated=true Eng=true"
echo "[2026-12-26 14:02:39] Debug: Resolution changed to 320x240"
case "$*" in *--replay-input*) exec cp game/first.png "$4/screenshot_0.png" ;; esac
exec sleep 60
""")
        app, spec, folder, tests = self.build(game).path, rm.boot(game), rm.saves(game).folder, self.tmp / "out/tests"
        tests.mkdir()
        play = boot.write_test_mode(tests, app, game.title, spec, folder).read_text(encoding="utf-8")
        self.assertIn('"$exe" "--no-pause-focus-lost" >', play)
        self.assertNotIn("dummy", play)
        spec.quiet.watch = 0
        with boot.Protected(app, tests, spec.quiet, folder) as place:
            started, first = boot.boot_test(place), boot.picture_test(place)
        self.assertEqual((started["state"], first["state"]), ("passed", "passed"), (started, first))
        for name, more in (("console.txt", ""), ("picture.txt", "--replay-input title.replay ")):
            said = (tests / "boot-test" / name).read_text(encoding="utf-8").splitlines()[0]
            self.assertTrue(said.startswith("got dummy dummy --project-path game --save-path "), said)
            self.assertTrue(said.endswith(f" --no-pause-focus-lost {more}--no-audio"), said)

    def test_the_player_s_settings_are_kept(self):
        game = self.look()
        app, config = self.build(game), self.place(game, "Profiles") / "config.ini"
        self.start(app)
        self.assertEqual(config.read_text(), rm.SETTINGS)
        config.write_text("changed")
        self.start(app)
        self.assertEqual(config.read_text(), "changed")

    def test_odd_names(self):
        for i, name in enumerate(("Bob's \"App\" $HOME `id` $(id) & 100% \\ ~ ;", "It's ソフト $HOME `id`")):
            game = self.look(name=str(i), names=NAMES, have="all", code_page="cp932", terms=JAPANESE)
            game.app_name = game.title = name
            code, got = self.start(self.build(game))
            self.assertEqual((code, got[4]), (0, str(self.place(game))))
            self.assertIn("$HOME `id`", got[4])
            self.assertEqual(got[-2:], ["--encoding", "ibm-943_P15A-2003"])
            self.assertTrue(Path(got[4]).is_dir())

    def test_the_folder_with_the_saves_is_gone(self):
        game = self.look(title="It's \"夢\" $HOME".encode("cp932"), terms=JAPANESE, code_page="cp932")
        app = self.build(game)
        (self.home / "alert").write_text(self.PLAYER)
        (self.home / "alert").chmod(0o755)
        link, elsewhere = self.place(game), self.home / "other disk/saves"
        link.parent.mkdir(parents=True)
        link.symlink_to(elsewhere)
        code, got = self.start(app, change=lambda script: script.replace("/usr/bin/osascript", '"$HOME/alert"'))
        self.assertEqual((code, got[-3:]), (1, ["", str(elsewhere), "It's \"夢\" $HOME"]))
        self.assertIn("connect the disk", got[-4])
        self.assertFalse(elsewhere.parent.exists() or (self.support / "Profiles").exists())
        elsewhere.mkdir(parents=True)
        self.assertEqual(self.start(app)[0], 0)
        elsewhere.chmod(0o500)
        self.addCleanup(elsewhere.chmod, 0o700)
        self.assertEqual(self.start(app)[0], 1)


class PlayingTests(Base):
    def test_saves(self):
        folder = self.make()
        for name in ("Save02.lsd", "save01.LSD", "Save01.dyn", "Save.lgs", "Saved.txt"):
            (folder / name).write_text("")
        game = self.look(folder)
        spec = rm.saves(game)
        self.assertEqual(spec.folder, saves.default_folder(game))
        self.assertEqual({p.name.lower() for p in spec.seed}, {"save.lgs", "save01.dyn", "save01.lsd", "save02.lsd"})

    def test_the_messages_of_a_start(self):
        spec = rm.boot(self.look())
        started = ["[2026-12-26 14:02:38] Debug: Engine configured as: 2k=true 2k3=false MajorUpdated=true Eng=true",
                   "[2026-12-26 14:02:39] Debug: Resolution changed to 320x240"]
        for key, pattern, _text in spec.markers:
            self.assertTrue(any(re.search(pattern, line) for line in started), key)
        self.assertTrue(re.search(spec.failures[0][0], "Error: Couldn't find a database"))
        self.assertFalse(any(re.search(spec.failures[0][0], line) for line in started))

    def test_playing_without_converting(self):
        folder = self.make(exe=None, have=())
        (folder / "Play.exe").write_bytes(ENGINE)
        before, runtime = self.files(folder), {"player": Path("/P.app"), "rtp": Path("/rtp")}
        game = self.look(folder)
        argv = rm.run(game, runtime, "/saves", self.tmp / "work").argv
        self.assertEqual(argv[:5], ["/P.app/Contents/MacOS/EasyRPG Player", "--project-path", str(folder),
                                    "--save-path", "/saves"])
        self.assertEqual(argv[-2:], ["--engine-path", "Play.exe"])
        self.assertIn(f"{self.support}/RTP/2000:/rtp", argv)
        self.assertEqual((self.place(game, "Profiles") / "config.ini").read_text(), rm.SETTINGS)
        self.assertEqual(self.files(folder), before)

    def test_playing_with_garbled_names(self):
        folder = self.make(names=NAMES, have="all", code_page="cp932", terms=JAPANESE)
        right = self.files(folder)
        for path in list(folder.rglob("*.png")):
            path.rename(path.parent / path.name.encode("cp932").decode("cp437"))
        before = self.files(folder)
        argv = rm.run(self.look(folder), {"player": Path("/P.app"), "rtp": None}, "/saves", self.tmp / "work").argv
        self.assertEqual(argv[2], str(self.tmp / "work/game"))
        self.assertEqual((self.files(self.tmp / "work/game"), self.files(folder)), (right, before))


@unittest.skipUnless(RUNTIMES and rm._player(RUNTIMES).is_dir(), "GAMETRANSFER_TEST_RUNTIMES has no EasyRPG Player")
class RealPlayerTests(Base):
    def test_convert_and_start(self):
        """The whole way with the real player: it finds the pictures, whose names were garbled, and draws them. It shows
        no window and plays no sound."""
        folder = self.make(names=NAMES, have="all", code_page="cp932", terms=JAPANESE, exe=None,
                           title="夢の～ゲーム".encode("cp932"))
        for path in list(folder.rglob("*.png")):
            path.rename(path.parent / path.name.encode("cp932").decode("mac_roman"))
        (self.tmp / "data").mkdir()
        (self.tmp / "data/runtimes").symlink_to(RUNTIMES)
        events = []
        convert.convert(folder, self.tmp / "out", test="quiet", emit=events.append)
        self.assertEqual((events[-1]["result"], events[-1]["evidence"]), ("built", "boot-tested"), events[-1])
        self.assertEqual([e["state"] for e in events if e["event"] == "check" and e["name"] == "picture"], ["passed"])
        log = next((self.tmp / "out").glob("*-test-mode/boot-test/console.txt")).read_text(encoding="utf-8")
        self.assertIn("Loading game 夢の～ゲーム", log)
        self.assertNotIn("Image not found", log)

    def test_names_in_a_translated_game(self):
        """It finds the pictures under the names that a Western PC makes of Japanese ones: in a folder where the half of
        a character is a backslash."""
        first = ("能力表", "表ソフト", "基本", "タイトル")  # 能, 表 and ソ have the byte of a backslash
        folder = self.make(names=[name.encode("cp932").decode("latin-1") for name in first], have="all",
                           code_page="latin-1", said=TRANSLATED, exe=None)
        for path in list(folder.rglob("*.png")):
            path.rename(path.parent / f"{path.stem.encode('latin-1').decode('cp932')}.png")
        (self.tmp / "data").mkdir()
        (self.tmp / "data/runtimes").symlink_to(RUNTIMES)
        events = []
        convert.convert(folder, self.tmp / "out", test="quiet", emit=events.append)
        self.assertEqual((events[-1]["result"], events[-1]["evidence"]), ("built", "boot-tested"), events[-1])
        log = next((self.tmp / "out").glob("*-test-mode/boot-test/console.txt")).read_text(encoding="utf-8")
        self.assertIn("--encoding ibm-5348_P100-1997", log)
        self.assertNotRegex(log, "Image not found|Cannot find: (Title|System)")


if __name__ == "__main__":
    unittest.main()
