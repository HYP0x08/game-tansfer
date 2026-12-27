"""Names and texts from a PC in another language: which code page they are in, and file names that the program for
unpacking has read in a wrong one. Everything is made up here. (The tests of the RPG Maker backends have whole games with
such names; in test_rpgmaker_2k.py they are games whose data is in a code page, too.)"""
import os
import tempfile
import unicodedata
import unittest
from pathlib import Path

from gametransfer import detect, filenames
from gametransfer.model import Game

TITLES = {
    "cp932": ("霧", "紙の船", "カモメ", "ノート", "ねこ", "灯台守", "青い扉", "Memoの森", "Lighthouse 霧", "薔薇"),
    "gbk": ("雾港", "纸船", "猫", "学校", "蓝色庭院", "雨夜列车", "红狐归家", "BOSS岛"),
    "cp950": ("霧中燈塔", "紙船少年", "學校", "雨傘", "星空郵局"),
    "cp949": ("안개 등대", "종이배", "푸른 문", "새벽 포도", "비"),
    "cp1251": ("Синий маяк", "Тень", "ЛЕС", "Он и я", "Білий кіт", "Год 2100"),
    "cp1252": ("A Canção", "Süße Nüsse", "L’été à Brême", "È tardi", "N° 5", "Épée", "MALDIÇÃO", "¿Qué?", "Año I", "ß")}
# What unpacking programs make of the names in an archive from a Japanese PC. "numbers": Finder on a Chinese Mac
WAYS = ("mac_roman", "cp437", "latin-1", "cp850", "gbk", "numbers")


def garbled(name, read_as="mac_roman"):
    raw = name.encode("cp932")
    if read_as == "numbers":
        return "".join(chr(byte) if byte < 128 else f"\\{byte:03o}" for byte in raw.replace(b"\\", b"\\\\"))
    return raw.decode(read_as)


class Files(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.tmp = Path(os.path.realpath(folder.name))

    def put(self, folder, names):
        for name in names:
            path = self.tmp / folder / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(name, encoding="utf-8")
        return self.tmp / folder

    def names(self, folder):
        return {unicodedata.normalize("NFC", p.relative_to(folder).as_posix()) for p in folder.rglob("*") if p.is_file()}


# ---- texts -----------------------------------------------------------------------------------------------------------
class TextTests(unittest.TestCase):
    def test_short_titles(self):
        for codec, titles in TITLES.items():
            for title in titles:
                raw = title.encode(codec)
                self.assertEqual(filenames.title(raw, filenames.likely_code_page([raw])), title, codec)
                self.assertEqual(filenames.title(title.encode(), None), title)

    def test_texts_of_a_game(self):
        """A few texts in English or with a foreign word don't matter, and one language isn't taken for another."""
        english = [b"Turn switch N\xb0 5 on", b"caf\xe9 au lait", b"\x93Hello,\x94 she said.", b"Where am I?", b"\xa9 2003"]
        for codec, titles in TITLES.items():
            texts = [title.encode(codec) for title in titles] * 3
            self.assertEqual(filenames.likely_code_page(texts + english), None if codec == "cp1252" else codec)
        western = [title.encode("cp1252") for title in TITLES["cp1252"][:3]]
        self.assertIsNone(filenames.likely_code_page(western + [TITLES["gbk"][0].encode("gbk")]))
        for texts in ([], ["Işık".encode("cp1254")], ["في البيت".encode("cp1256")]):
            self.assertIsNone(filenames.likely_code_page(texts))

    def test_compared_with_the_games_own_texts(self):
        for title, codec, texts in (("Żółty latawiec", "cp1250", ["Dokąd lecą żółte ptaki?", "Są już nad łąką."]),
                                    ("Příliš starý dům", "cp1250", ["Dům je příliš starý.", "Šli jsme dál."]),
                                    ("Küçük ışık", "cp1254", ["Işık nerede?", "Çok küçük bir ışık."]),
                                    ("Το φως", "cp1253", ["Πού είναι το φως;"]), ("側邊", "cp950", ["從側邊進去。", "這裡"]),
                                    ("包括", "gbk", ["包括这个。"]), ("가", "cp949", ["어디로 가?"])):
            self.assertEqual(filenames.code_page_like(title.encode(codec), texts), codec, title)
        # a translated game that has kept its title
        self.assertIsNone(filenames.code_page_like("カモメ".encode("cp932"), ["这里是哪里？", "雾很大。"]))
        self.assertIsNone(filenames.code_page_like("カモメ".encode("cp932"), []))
        self.assertIsNone(filenames.code_page_like("カモメ".encode("cp932"), ["儌"]))  # one of three, read as Chinese

    def test_utf8(self):
        for text in ("Épée", "Синий маяк", "Το φως", "霧", "안개", "plain", ""):
            self.assertEqual(filenames.as_utf8(text.encode()), text)
            self.assertEqual(filenames.as_utf8(text.encode("utf-8-sig")), text)
        self.assertEqual("学校".encode("gbk").decode("utf-8"), "ѧУ")  # letters that no language has side by side
        self.assertIsNone(filenames.as_utf8("学校".encode("gbk")))
        self.assertIsNone(filenames.as_utf8("Épée".encode(), "gbk"))  # the texts of this game are Chinese
        self.assertIsNone(filenames.as_utf8("霧".encode("cp932")))


# ---- file names ------------------------------------------------------------------------------------------------------
class NameTests(Files):
    NAMES = ("霧", "灯台守", "紙の船2", "カモメ", "青い扉", "ねこ_a")

    def look(self, names, texts=()):
        return filenames.look(self.put("game", [f"Pictures/{name}.png" for name in names]), lambda: texts)

    def test_names_that_the_data_has(self):
        texts = ["Graphics/Pictures/霧.png", "灯台守", "紙の船2", "もう誰もいない。"]
        for way in WAYS:
            facts = self.look([garbled(name, way) for name in self.NAMES], texts)
            self.assertEqual((facts["code_page"], facts["names_garbled"]), ("cp932", True), way)
            self.assertEqual([filenames.right_name(garbled(name, way), facts) for name in self.NAMES], list(self.NAMES), way)
            self.assertEqual(filenames.need(facts)[0].status, "optional")
            self.tmp.joinpath("game").rename(self.tmp / way)
        for number, text in enumerate(("霧", "Graphics/Pictures/霧.png", "Graphics\\Pictures\\霧")):  # one is enough
            facts = self.look([garbled("霧")], [text])
            self.assertEqual((facts["names_garbled"], filenames.right_name(garbled("霧") + ".png", facts)), (True, "霧.png"))
            self.tmp.joinpath("game").rename(self.tmp / str(number))

    def test_names_alone(self):
        """The data is encrypted. Many names tell enough by themselves; with a few, the files get both names."""
        for way in WAYS:
            facts = self.look([garbled(name, way) for name in self.NAMES])
            self.assertEqual((facts["code_page"], facts["names_garbled"], facts["names_unclear"]), ("cp932", True, []), way)
            self.assertEqual([filenames.right_name(garbled(name, way), facts) for name in self.NAMES], list(self.NAMES), way)
            self.tmp.joinpath("game").rename(self.tmp / way)
        few = [garbled("霧"), garbled("カモメ")]
        facts = self.look([*few, "title"])
        self.assertEqual((facts["names_garbled"], facts["names_unclear"]), (False, sorted(few)))
        need, = filenames.need(facts)
        self.assertEqual((need.status, need.files), ("warning", sorted(few)))
        filenames.put_right(self.tmp / "game", facts)
        self.assertEqual(self.names(self.tmp / "game/Pictures"),
                         {f"{name}.png" for name in (*few, "霧", "カモメ", "title")})

    def test_names_that_are_right(self):
        for number, names in enumerate((
                self.NAMES, TITLES["gbk"], TITLES["cp950"], TITLES["cp949"], TITLES["cp1251"], ("Tür", "Öl", "é"),
                ("Coração", "Árvore"), ("Żółty", "Łąka"), ("Işık", "Gök"), ("Φως",), ("אור",), ("a", "b"))):
            for step, texts in enumerate(([], names[:1], names)):
                facts = self.look(names, texts)
                self.assertEqual((facts["names_garbled"], facts["names_unclear"]), (False, []), names)
                self.assertEqual([filenames.right_name(name, facts) for name in names], list(names))
                self.assertEqual((filenames.need(facts), filenames.wrong(facts)), ([], False))
                self.tmp.joinpath("game").rename(self.tmp / f"{number}.{step}")

    def test_one_that_looks_like_another(self):
        """Most names are the ones in the data, so that is no garbled game, even if one that isn't there would be one of
        the data's names in some other code page."""
        other = garbled("霧", "gbk")
        facts = self.look([*self.NAMES[1:], other], [*self.NAMES])
        self.assertEqual((facts["names_garbled"], filenames.right_name(other, facts)), (False, other))
        self.tmp.joinpath("game").rename(self.tmp / "first")
        others = {garbled(name, "latin-1") for name in (*self.NAMES, *TITLES["cp932"][:-1])}  # the game may know them so
        facts = self.look(["Café", *others], ["Café"])
        self.assertEqual((facts["names_garbled"], facts["names_unclear"]), (False, []))

    def test_the_data_is_only_read_when_needed(self):
        folder = self.put("game", ["Pictures/title.png", "readme.txt"])
        filenames.look(folder, lambda: self.fail("the data was read"))

    def test_folders_and_names_that_are_there_already(self):
        name, inside = garbled("霧"), garbled("カモメ")
        folder = self.put("game", [f"Pictures/{name}/{inside}.png", f"{inside}.png", "カモメ.png"])
        facts = filenames.look(folder, lambda: ["霧", "灯台守"])
        filenames.put_right(folder, facts)
        self.assertEqual(self.names(folder), {"Pictures/霧/カモメ.png", f"{inside}.png", "カモメ.png"})
        self.assertEqual((folder / "カモメ.png").read_text(encoding="utf-8"), "カモメ.png")  # not overwritten
        filenames.put_right(folder, {})  # a game of an engine that doesn't look at names

    def test_names_for_people(self):
        facts = self.look([garbled(name) for name in self.NAMES])
        self.assertEqual(filenames.readable(garbled("灯台守"), facts), "灯台守")
        for name in ("灯台守", "我的游戏", "안개", "Туман", "Coração", "Noël", "Niño", "Smørrebrød", "Città", "Ćma", "Dům", "Tűz",
                     "Çocuk", "Işık", "Game", ""):
            self.assertEqual(filenames.readable(name, facts), name)
        self.assertEqual(filenames.readable(garbled("灯台守"), {}), "")  # garbled, but nobody knows how


# ---- the whole way ---------------------------------------------------------------------------------------------------
class AppNameTests(unittest.TestCase):
    def test_a_garbled_program_or_folder(self):
        facts = {"code_page": "cp932", "names_read_as": "mac_roman", "settled": {}}

        def name(exe, title, folder, facts):
            game = Game("x", "X", title, Path("/") / folder, exe=exe and Path(exe), facts=facts)
            return detect.app_name(game)
        self.assertEqual(name(garbled("灯台守") + ".exe", "Fog Tale", "folder", facts), "灯台守")
        self.assertEqual(name(garbled("灯台守") + ".exe", "Fog Tale", "folder", {}), "Fog Tale")
        self.assertEqual(name("Game.exe", "Game", garbled("灯台守"), facts), "灯台守")
        self.assertEqual(name("Game.exe", "Game", "我的游戏", {**facts, "names_read_as": "gbk"}), "我的游戏")


if __name__ == "__main__":
    unittest.main()
