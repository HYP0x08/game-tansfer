"""Names and texts from a PC in another language: which code page they are in, and file names that the program for
unpacking has read in a wrong one. Everything is made up here. (The tests of the RPG Maker backends have whole games with
such names; in test_rpgmaker_2k.py they are games whose data is in a code page, too.)"""
import os
import shutil
import tempfile
import time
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
WAYS = ("mac_roman", "cp437", "latin-1", "cp850", "gbk", "numbers", "mac_cyrillic", "mac_latin2", "mac_greek")
# Texts in languages of Europe whose code pages have the same bytes for other letters
LINES = {"cp1252": ("Ich höre nichts.", "Die Tür ist zu.", "Schöne Grüße!", "Es wird früh hell.", "Das Mädchen fehlt.",
                    "Über den Fluß?", "Wir müssen zurück."),
         "cp1250": ("Nikogo nie widać.", "Drzwi są zamknięte.", "Już świta.", "Nic więcej nie pamiętam.", "Zgubiliśmy się.",
                    "Tu jest łąka."),
         "cp1254": ("Kimse görünmüyor.", "Kapı kilitli, açılmıyor.", "Güneş doğuyor.", "Işık söndü, çok karanlık.")}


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

    def test_languages_of_europe(self):
        for codec, lines in LINES.items():
            texts = [line.encode(codec) for line in lines]
            self.assertEqual(filenames.european(texts), (codec, True))
            self.assertEqual(filenames.european(texts[:1])[1], False)  # too little to be sure
        self.assertEqual(filenames.european([b"Where am I?", b"\x93Here.\x94 \xa9 2003"]), (None, False))
        for title, codec in (("Żółty latawiec", "cp1250"), ("Küçük ışık", "cp1254"), ("Příliš starý dům", "cp1250")):
            self.assertEqual(filenames.title(title.encode(codec), None), title)
        quotes = [b"Don\x92t go!", b"\x93Hello, Anna.\x94", b"I\x92m lost\x85"] * 4
        self.assertEqual((filenames.mostly_western(quotes), filenames.mostly_western(quotes[:9])), (True, False))
        self.assertFalse(filenames.mostly_western(quotes[:8] + [title.encode("cp932") for title in TITLES["cp932"]]))

    def test_a_very_long_line(self):
        """Game.ini can have one, when it is damaged. The time must not grow with the square of its length."""
        line, start = b"key=" + b"x7" * 30_000 + b"\xe9", time.monotonic()
        self.assertIsNone(filenames.likely_code_page([line]))
        self.assertLess(time.monotonic() - start, 5)
        self.assertEqual(filenames.likely_code_page([b"HP" + "回復の薬を飲んだ".encode("cp932") * 50]), "cp932")

    def test_a_translated_game_with_its_first_title(self):
        for title in ("カモメ", "ゆめの話", "ドラゴンの塔"):
            self.assertEqual(filenames.title(title.encode("cp932"), "gbk"), title)
        for title in TITLES["gbk"]:
            self.assertEqual(filenames.title(title.encode("gbk"), "gbk"), title)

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
        """The data is encrypted. A guess can be wrong, so it takes no name away: the files have both. The checklist has a
        warning only when the names are too few to be sure."""
        for way in WAYS:
            facts = self.look([garbled(name, way) for name in self.NAMES])
            self.assertEqual((facts["code_page"], facts["names_garbled"], facts["names_unclear"]), ("cp932", True, []), way)
            self.assertEqual([filenames.right_name(garbled(name, way), facts) for name in self.NAMES], list(self.NAMES), way)
            filenames.put_right(self.tmp / "game", facts)
            self.assertEqual(self.names(self.tmp / "game/Pictures"),
                             {f"{one}.png" for name in self.NAMES for one in (name, garbled(name, way))}, way)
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
                ("Coração", "Árvore"), ("Żółty", "Łąka"), ("Işık", "Gök"), ("Φως",), ("אור",), ("a", "b"),
                # with signs that no country has for itself
                ("ボス①", "ボス②", "フィールド①", "フィールド②", "タイトル"), ("ボスⅠ", "ボスⅡ", "ダンジョンⅠ", "ダンジョンⅡ"),
                ("ときめき♥", "どきどき♥", "ワクワク♥"), ("전투①", "전투②", "마을🏠"), ("森林♥", "城镇🎵", "战斗①"),
                ("Стоги½", "Курортные²"), ("「霧」", "止ま·", "ねこ™"))):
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

    def test_a_mac_in_the_game_s_own_language(self):
        """It takes a few signs for others, and writes numbers for what it doesn't know. One such name is enough to find
        that out, and all others stay as they are."""
        for codec, right, wrong, others in (
                ("cp932", "霧の夜～終章―", "霧の夜〜終章—", ["カモメ", "背景_01"]),
                ("cp932", "霧②", "霧㈪", ["カモメ", "背景_01"]),
                ("gbk", "雨夜～然后…", "雨夜〜然后⋯", ["主角", "表情_01", "天空_1"]),
                ("gbk", "戦闘", r"\221\351\352L", ["主角", "表情_01", "天空_1"]),
                ("cp950", "雨‧夜…", "雨·夜⋯", ["主角", "背景_01"]),
                ("cp949", "집∼밤―", "집〜밤—", ["안개", "배경_01"])):
            facts = self.look([wrong, *others], [right, others[0]])
            self.assertEqual((facts["code_page"], facts["names_read_as"], facts["names_garbled"]), (codec, codec, True), right)
            self.assertEqual([filenames.right_name(name, facts) for name in (wrong, *others)], [right, *others])
            facts = filenames.look(self.tmp / "game", list)  # the data is encrypted
            self.assertEqual((facts["names_garbled"], facts["names_unclear"]), (False, [wrong]))
            shutil.rmtree(self.tmp / "game")

    def test_single_characters_prove_nothing(self):
        """RPG Maker's script for typing a name has every kana as a text. In GBK 五 and 六 have the bytes of き and せ in Big5."""
        names = ["五", "六", "森林", "背景_01"]
        facts = self.look(names, ["森林", *"あいうえおかきくけこさしすせそ"])
        self.assertEqual([filenames.right_name(name, facts) for name in names], names)

    def test_music_from_japan_in_a_chinese_game(self):
        names = [*TITLES["gbk"], "蓝天", "城镇", "カモメ", "オープニング"]
        facts = self.look([name.encode("gbk").decode("mac_roman") for name in names])
        self.assertEqual([filenames.right_name(name.encode("gbk").decode("mac_roman"), facts) for name in names], names)
        self.assertEqual((facts["code_page"], facts["names_garbled"]), ("gbk", True))

    def test_right_names_in_two_languages(self):
        """The data is encrypted. Music with Japanese names doesn't make garbled ones of the others."""
        kana = ["オープニング", "ボスバトル", "フィールド", "エンディング"]
        for number, names in enumerate((
                ["제목", "전투", "마을", "던전", "엔딩", "숲속", *kana[:3]], ["주인공", "보물상자", "대장간", *kana, "せき", "おわり"],
                ["呜呜", "嘟嘟", "甩皮", "嗡嗡", "嘻嘻", "ハブ", *kana], ["Лес", "Пещера", "Дом", "森の塔", "夕焼け", *kana[:2]],
                ["Модные", "Плетёные", "Энтропия", *kana])):
            facts = self.look(names)
            self.assertEqual((facts["names_garbled"], facts["names_unclear"]), (False, []), names)
            self.tmp.joinpath("game").rename(self.tmp / str(number))
        # and garbled ones are put right
        for codec, names in (("cp949", ["제목", "전투", "마을", "バトル", "せき"]),
                             ("gbk", ["雾港", "纸船", "蓝天", "蓝色庭院", "雨夜列车", "バトル", "せき", "ゆめ"])):
            wrong = [name.encode(codec).decode("mac_roman") for name in names]
            facts = self.look(wrong)
            self.assertEqual([filenames.right_name(name, facts) for name in wrong], names)
            shutil.rmtree(self.tmp / "game")

    def test_korean_names_on_a_chinese_computer(self):
        """There they consist of everyday Chinese characters."""
        for read_as in ("gbk", "cp950"):
            wrong = {name.encode("cp949").decode(read_as): name for name in TITLES["cp949"]}
            facts = self.look(wrong)
            self.assertEqual({name: filenames.right_name(name, facts) for name in wrong}, wrong)
            self.tmp.joinpath("game").rename(self.tmp / read_as)

    def test_names_that_have_lost_something(self):
        """Finder in Simplified Chinese does that to names from Taiwan. Programs on a Chinese PC don't."""
        def finder(raw):
            try:
                return filenames.lossy(raw).decode("gb2312")
            except UnicodeDecodeError:
                return "".join(chr(byte) if byte < 128 else f"\\{byte:03o}" for byte in raw)
        for change, sure, names in (
                (finder, False, ("標題", "系統", "開場", "武器", "森林", "夜晚", "廢墟")),
                (lambda raw: raw.decode("gbk"), True, ("標題", "歸途", "開場", "廢墟", "獨白", "驚嚇"))):
            facts = self.look([change(name.encode("cp950")) for name in names])
            self.assertEqual((facts["code_page"], facts["names_garbled"], bool(facts["names_unclear"])),
                             ("cp950", sure, not sure))
            shutil.rmtree(self.tmp / "game")

    def test_zipped_by_windows_in_europe(self):
        """It writes the names in DOS's code page."""
        for dos, names in (("cp850", ("Höhle", "Mädchen")), ("cp852", ("Łąka", "Wieża")), ("cp866", ("Пещера", "Лес"))):
            wrong = [name.encode(dos).decode("mac_roman") for name in names]
            facts = self.look(wrong, names)
            self.assertEqual([filenames.right_name(name, facts) for name in wrong], list(names))
            shutil.rmtree(self.tmp / "game")

    def test_characters_that_a_code_page_has_twice(self):
        """Japan's has some of its rarer ones twice. Korea's has 있 and 268 others for different readings: the two are only
        told apart as long as the name isn't normalised. What stands for no character becomes a private one."""
        for name in ("新名称", "仅显示", "历史", "机关"):
            facts = {"code_page": "gbk", "names_read_as": "cp932"}
            self.assertEqual(filenames.right_name(name.encode("gbk").decode("cp932"), facts), name)
        wrong = "音乐".encode("gbk").decode("cp949")
        self.assertNotEqual(unicodedata.normalize("NFC", wrong), wrong)
        self.assertEqual(filenames.right_name(wrong, {"code_page": "gbk", "names_read_as": "cp949"}), "音乐")
        facts = {"code_page": "cp949", "names_read_as": "cp932"}  # it could be 빗쥼ヘ as well
        self.assertEqual(filenames.right_name("빗질해".encode("cp949").decode("cp932"), facts), "빗질해")
        for name in ("商店", "声音"):  # a Mac in Korean has a private character for the first one
            raw = name.encode("gbk")
            wrong = chr(0xE000 + raw[1] - 0xA1) + raw[2:].decode("cp949")
            self.assertEqual(filenames.right_name(wrong, {"code_page": "gbk", "names_read_as": "cp949"}), name)
        self.assertEqual(filenames.as_bytes("\ue000\ue0bc\x81", "cp932", False), [b"\xf0\x40\xf1\x40\x81"])
        self.assertEqual(filenames.right_name(unicodedata.normalize("NFD", "ガ"), {}), unicodedata.normalize("NFD", "ガ"))
        self.assertEqual(filenames.composed(unicodedata.normalize("NFD", "ガÖ")), "ガÖ")

    def test_names_that_nobody_can_put_right(self):
        """The checklist says so, whatever became of the others."""
        lost = garbled("灯台守", "cp437")
        for names, texts, left in (([garbled(name) for name in self.NAMES] + [lost], self.NAMES, [lost]),
                                   (["カモメ", r"\377\376"], ["カモメ"], [r"\377\376"]), ([r"\377\376"], [], [r"\377\376"])):
            facts = self.look(names, texts)
            need, = filenames.need(facts)
            self.assertEqual((facts["names_left"], need.status, need.files), (left, "warning", left))
            self.assertIn("not all of them can be put right", need.summary)
            shutil.rmtree(self.tmp / "game")

    def test_never_a_way_into_another_folder(self):
        for name in ("a¥b", r"a\057b", r"a\000b", r"\212\057"):  # ¥ is \\ on a Mac in Japanese
            for codec in ("cp932", "gbk"):
                right = filenames.right_name(name, {"code_page": codec, "names_read_as": "cp932"})
                self.assertNotRegex(right.replace(name, ""), r"[\\/\0]")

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

    def test_halves_that_are_folders(self):
        """In a translated game a backslash can be the half of a Japanese character. What it makes stays in the copy."""
        facts = {"code_page": "cp1252", "names_read_as": "cp1252", "names_garbled": True, "halves": True}
        for name, right in (("”\\—Í•\\.png", "”/—Í•.png"),
                            ("•\\.png", "•.png"), ("Picture\\a.png", "Picture\\a.png"),
                            ("•\\..\\..\\a", "•/..\\..\\a"), ("•\\..•\\a", "•/..•/a"), ("•\\..", "•\\.."), ("2.•\\", "2.•")):
            self.assertEqual(filenames.place(name, facts), right)
            self.assertEqual(filenames.place(name, {**facts, "halves": False}), name)
        folder = self.put("game", ["Title/”\\a.png", "Title/•\\b.png", "Title/ƒ\\c.png", "Title/•"])
        (self.tmp / "elsewhere").mkdir()
        (folder / "Title/ƒ").symlink_to(self.tmp / "elsewhere")
        filenames.put_right(folder, facts)
        self.assertEqual(self.names(folder), {"Title/”/a.png", "Title/•\\b.png", "Title/ƒ\\c.png", "Title/•"})
        self.assertEqual(list((self.tmp / "elsewhere").iterdir()), [])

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
