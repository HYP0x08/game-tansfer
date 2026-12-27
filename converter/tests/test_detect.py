"""Which game is it? Names, folders, and programs that aren't the game. All files are made up."""
import io
import os
import struct
import tempfile
import types
import unicodedata
import unittest
import zipfile
from pathlib import Path
from unittest import mock

from gametransfer import detect, language
from gametransfer.engines import rpgmaker_mv, unity
from gametransfer.model import Game, InputError, Source

import fixtures

SETUP = fixtures.exe(appended=b"Inno Setup Setup Data (6.2.0)")
PACKED = fixtures.exe(sections=[(".enigma1", b"packed")])


class Files(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(os.path.realpath(tmp.name))

    def file(self, name, data=b""):
        path = self.tmp / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        return path

    def unity(self, name="Star", folder="."):
        self.file(f"{folder}/{name}_Data/globalgamemanagers", b"2021.3.5f1")
        self.file(f"{folder}/{name}_Data/app.info", f"ACME\n{name}\n".encode())
        return self.file(f"{folder}/{name}.exe", fixtures.exe())

    def closed(self, path):
        """Nobody may read it until the test ends."""
        self.addCleanup(os.chmod, path, 0o700)
        os.chmod(path, 0)


class NameTests(unittest.TestCase):
    def test_names_that_say_nothing(self):
        for name in ("开始游戏", "游戏", "启动游戏", "开始", "启动", "ゲーム", "ゲーム開始", "スタート", "게임", "game_x64", "game64",
                     "game32", "game-win", "game_win64", "play game", "start game", "RPG_RT", "nw", "Project1", "win32",
                     "x64", "EasyRPG", "開始遊戲", "遊戲啟動器", "进入游戏", "ＧＡＭＥ", "ｹﾞｰﾑ", "Game_v1.02 (2)", "MyGame",
                     "Game-Windows-64bit", "nw.js", "", None, "!?", unicodedata.normalize("NFD", "ゲーム"),
                     "無題", "无题", "無標題", "无标题", "未命名", "新建工程", "新規プロジェクト", "新しいプロジェクト", "プロジェクト1",
                     "RPGツクール2000", "RPG", "RPG Maker", "テスト", "Test 2", "测试", "새 프로젝트", "제목 없음", "제목없음",
                     "专案1", "标题"):
            self.assertTrue(detect.generic(name), name)
        for name in ("2048", "Winter", "Apple", "Playground", "游戏人生", "Game Dev Story", "Restart", "ゲームセンター",
                     "Exit", "Mystery", "Ⅶ", "v2", "Newton", "夏", "Natsumajo", "Contest", "Demon", "新世界", "测试员",
                     "問題", "题", "새벽", "RPG Hero", "無"):
            self.assertFalse(detect.generic(name), name)

    def test_the_apps_name(self):
        def name(exe, title, folder="Folder"):
            return detect.app_name(Game("x", "X", title, Path("/") / folder, exe=exe and Path(exe)))
        self.assertEqual(name("Natsumajo.exe", "夏の庭"), "Natsumajo")
        self.assertEqual(name("开始游戏.exe", "夏の庭"), "夏の庭")
        self.assertEqual(name("Game_x64.exe", "Project1", "夏の庭 v1.2"), "夏の庭 v1.2")
        self.assertEqual(name("Game.exe", "???"), "Folder")  # nothing of it is left in a file name
        self.assertEqual(name("Game.exe", 'Day/Night: "Two"?'), "Day Night Two")
        self.assertEqual(name("Game.exe", "ゲーム", "www"), "ゲーム")

    def test_names_in_any_case_and_form(self):
        """An exFAT disk and the Mac app give が as two characters, most Windows programs write it as one."""
        with tempfile.TemporaryDirectory() as tmp:
            one, two = (unicodedata.normalize(form, "ガイド") for form in ("NFC", "NFD"))
            for made, asked in ((one, two), (two, one)):
                folder = Path(tmp) / str(made == one)
                (folder / "Data").mkdir(parents=True)
                (folder / "Data" / f"{made}.PCK").write_text("")
                (folder / f"{made}.exe").write_text("")
                source = Source(folder)
                self.assertEqual(source.find("x", f"data/{asked}.pck"), folder / "Data" / f"{made}.PCK")
                self.assertEqual(source.files(f"{one}.EXE"), [folder / f"{made}.exe"])
                self.assertIsNone(source.find(f"data/{asked}.pck/x"))


class ProgramTests(Files):
    """Which program is it, when several lie in a folder?"""

    def test_signs_in_any_case(self):
        engines = {"DATA.WIN": "gamemaker", "Data.XP3": "kirikiri", "GAME/A.RPA": "renpy",
                   "Resources/App.asar": "electron", "hero/content/PAKS/x.PAK": "unreal"}
        for number, (name, engine) in enumerate(engines.items()):
            self.file(f"{number}/{name}")
            game, backend = detect.identify(self.tmp / str(number))
            self.assertEqual((game.engine, game.support, backend), (engine, "recognized", None), name)
        self.file("notes/._data.xp3")  # what macOS writes next to a file on a disk for Windows
        with self.assertRaisesRegex(InputError, "No Windows game"):
            detect.identify(self.tmp / "notes")

    def test_the_game_counts_more_than_an_installer_next_to_it(self):
        for number, other in enumerate((SETUP, PACKED)):
            self.file(f"{number}/a.exe", other)
            self.file(f"{number}/data.win")
            game, _ = detect.identify(self.tmp / str(number))
            self.assertEqual((game.engine, game.whole_folder), ("gamemaker", True))
            game, _ = detect.identify(self.tmp / str(number) / "a.exe")  # but this one was chosen
            self.assertEqual((game.engine, game.whole_folder), (("installer", "packed")[number], False))
        self.file("2/a.exe", SETUP)
        self.assertEqual(detect.identify(self.tmp / "2")[0].engine, "installer")
        self.file("2/Hero.exe", fixtures.exe(version={"ProductName": "Hero's Tale"}))
        game, _ = detect.identify(self.tmp / "2")
        self.assertEqual((game.engine, game.title, game.exe.name), ("unknown", "Hero's Tale", "Hero.exe"))

    def test_a_program_that_is_damaged(self):
        self.file("a.exe", b"")
        self.file("b.exe", fixtures.exe())
        self.assertEqual(detect.identify(self.tmp)[0].exe.name, "b.exe")

    def test_a_program_that_is_packed(self):
        hero = self.file("Hero.exe", fixtures.exe(sections=[("UPX0", b"packed")]))
        self.assertRegex(detect.identify(hero)[0].problems[0], "wasn't recognised.* It is packed with UPX, which hides")

    def test_archives_that_unpack_themselves(self):
        """They look like the game: Hero.exe."""
        zipped = io.BytesIO()
        with zipfile.ZipFile(zipped, "w") as z:
            z.writestr("Hero/Hero.exe", b"MZ")
        settings = b";!@Install@!UTF-8!\nTitle=\"Hero\"\n;!@InstallEnd@!"
        for i, behind in enumerate((settings + b"7z\xbc\xaf\x27\x1c", b"Rar!\x1a\x07\0", b"\x24\x5a-lh5-", b"MSCF" + bytes(9),
                                    zipped.getvalue())):
            chosen = self.file(f"{i}/Hero.exe", fixtures.exe(appended=behind + bytes(99 if i < 4 else 0)))
            for path in (chosen, chosen.parent):
                game = detect.identify(path)[0]
                self.assertEqual((game.engine, game.support), ("archive", "recognized"), i)
                self.assertIn("Hero.exe is a self-extracting archive", game.problems[0])
        express = self.file("express/Hero.exe", fixtures.program({10: {"CABINET": b"MSCF"}, 16: {1: b""}}))
        self.assertEqual(detect.identify(express)[0].engine, "archive")
        for behind in (b"text -lh5- Rar", b"x" * 99 + b"MSCF\0\0\0\0"):
            self.assertEqual(detect.identify(self.file("x/Hero.exe", fixtures.exe(appended=behind)))[0].engine, "unknown")

    def test_old_programs(self):
        newer = [(kind.decode(), b"MZ" + bytes(22) + b"\x40\0" + bytes(34) + struct.pack("<I", 64) + kind + bytes(99))
                 for kind in (b"NE", b"LE", b"LX")]
        for name, data in (("dos", b"MZ" + bytes(400)), *newer):
            with self.assertRaisesRegex(InputError, "Hero.exe is a program for MS-DOS or Windows 3.1.*DOSBox"):
                detect.identify(self.file(f"{name}/Hero.exe", data))
        cut_off = b"MZ" + bytes(22) + b"\x40\0" + bytes(34) + struct.pack("<I", 0x100) + bytes(30)
        for data in (cut_off, b"MZ", b"", b"<html>" + bytes(99)):
            with self.assertRaisesRegex(InputError, "is not a Windows program, or it is damaged"):
                detect.identify(self.file("Hero.exe", data))

    def test_uninstallers(self):
        for number, name in enumerate(("unins000.exe", "Uninstall.exe", "UNINST.EXE", "卸载.exe", "アンインストール.exe")):
            uninstaller = self.file(f"{number}/{name}", SETUP)
            self.assertEqual(Source(self.tmp / str(number)).programs(), [uninstaller])
            game = self.file(f"{number}/夏.exe", fixtures.exe())
            self.assertEqual(Source(self.tmp / str(number)).programs(), [game], name)
            self.assertEqual(Source(uninstaller).programs(), [uninstaller])  # this one was chosen
        self.file("5/Zoo.exe")
        self.assertEqual(Source(self.file("5/Uninspired.exe").parent).programs()[0].name, "Uninspired.exe")

    def test_a_chosen_program_among_other_files(self):
        """Downloads, for example: the rest of the folder isn't part of it, and may be chosen as the output folder."""
        hero = self.file("Hero.exe", fixtures.exe())
        game, _ = detect.identify(hero)
        self.assertEqual((game.engine, game.title, game.whole_folder), ("unknown", "Hero", False))
        self.assertTrue(detect.identify(self.tmp)[0].whole_folder)
        self.file("Data.xp3")
        game, _ = detect.identify(hero)
        self.assertEqual((game.engine, game.whole_folder), ("kirikiri", False))
        self.file("data.win")
        self.assertTrue(detect.identify(hero)[0].whole_folder)
        self.file("Hero.exe", fixtures.exe(imports=["love.dll"]))
        self.assertEqual((detect.identify(hero)[0].engine, detect.identify(self.tmp)[0].engine), ("love", "gamemaker"))

    def test_files_that_lie_about(self):
        """In Downloads, for example. They say nothing about a chosen file, unless they have its name."""
        def engine(name):
            return detect.identify(self.tmp / name)[0].engine
        for name in ("clip.swf", "mod.jar", "other.love", "photos.zip", "tax.pdf"):
            self.file(name)
        for name in ("Hero.exe", "Blocks.exe", "Balls.exe"):
            self.file(name, fixtures.exe())
        self.file("Blocks.JAR")
        self.file("Balls.love")
        self.assertEqual([engine(name) for name in ("Hero.exe", "Blocks.exe", "Balls.exe", "clip.swf", "mod.jar")],
                         ["unknown", "java", "love", "flash", "java"])
        with self.assertRaisesRegex(InputError, "^No Windows game was found here"):  # and nothing about photos.zip
            detect.identify(self.tmp / "tax.pdf")
        self.file("Unreal/Hero/Content/Paks/Hero.pak")
        self.file("Unreal/Hero.exe", fixtures.exe())
        self.assertEqual(engine("Unreal/Hero.exe"), "unreal")

    def test_shortcuts(self):
        """The answer is about the shortcut and not about what else lies there."""
        self.file("data.win")
        alias = b"book\0\0\0\0mark\0\0\0\0" + bytes(99)
        for name, data in (("Hero.lnk", b"L\0\0\0"), ("Hero.URL", b"[InternetShortcut]"), ("Hero.exe", alias),
                           ("Hero alias", alias)):
            with self.assertRaisesRegex(InputError, f"^{name} only leads to the game. Choose the game's own .exe"):
                detect.identify(self.file(name, data))

    def test_advice_that_fits(self):
        """"Choose its whole folder" is for somebody who has chosen a file."""
        hero = self.file("Hero/Hero.exe", fixtures.exe(sections=[(".text", b"x" * 400_000)]))
        for chosen in (hero, hero.parent):
            said = detect.identify(chosen)[0].problems[0]
            self.assertIn("wasn't recognised", said)
            self.assertEqual("choose its whole folder" in said, chosen == hero)
        whole = hero.read_bytes()
        hero.write_bytes(whole[:20_000])  # the download broke off
        for chosen in (hero, hero.parent):
            self.assertRegex(detect.identify(chosen)[0].problems[0], r"^Hero.exe isn't complete, .* Download the game ag")
        hero.write_bytes(whole[:-100])
        self.assertIn("wasn't recognised", detect.identify(hero)[0].problems[0], "a size that was rounded up")

    def test_a_program_that_is_a_game_itself(self):
        """An engine whose files lie around a chosen program doesn't get it when all of the game is in that program."""
        def engine(name, whole):
            return types.SimpleNamespace(ID=name, inspect=lambda source: Game(name, name, name, source.folder,
                                                                              whole_folder=whole))
        folder, single = engine("folder", True), engine("single", False)
        chosen = self.file("Hero.exe", fixtures.exe())
        for backends in ([folder, single], [single, folder]):
            with mock.patch("gametransfer.engines.backends", lambda: backends):
                self.assertIs(detect.identify(chosen)[1], single)
                self.assertIs(detect.identify(self.tmp)[1], backends[0])
        with mock.patch("gametransfer.engines.backends", lambda: [folder]):
            self.assertIs(detect.identify(chosen)[1], folder)


class FolderTests(Files):
    def test_what_isnt_a_game_yet(self):
        """The answer says what to do."""
        for name, data in (("Star.app/Contents/Info.plist", b""), ("star.ZIP", b"PK"), ("packed/star.7z", b"7z"),
                           ("damaged/Hero.exe", b"MZ"), ("notes/Readme.txt", b""), ("setup.MSI", b""),
                           ("hero.alz", b""), ("hero.part1.z01", b"")):
            self.file(name, data)
        for name in ("a", "b"):
            self.unity(folder=f"two/{name}/Star")
        for name, answer in (("gone.exe", "gone.exe doesn't exist"), ("star.ZIP/x", "ZIP/x doesn't exist"),
                             ("Star.app", "Mac app already"), ("star.ZIP", "star.ZIP is an archive. Unpack it first"),
                             ("packed", r"only an archive here \(star.7z\)"), ("two", "more than one game: a/Star, b/St"),
                             ("hero.alz", "is an archive"), ("hero.part1.z01", "is an archive"),
                             ("setup.MSI", "setup.MSI is an installer.* Install it on Windows"),
                             ("damaged", "Hero.exe is not a Windows program"), ("notes", "No Windows game was found"),
                             ("notes/Readme.txt", "No Windows game was found")):
            with self.assertRaisesRegex(InputError, answer):
                detect.identify(self.tmp / name)
        self.assertIs(detect.identify(self.file("star.exe/Star_Data/data.unity3d").parents[1])[1], unity)

    def test_a_folder_with_many_games(self):
        for number in range(12):
            self.unity(folder=f"{number:02}. A Game")
        with self.assertRaisesRegex(InputError, r"game: 00\. A Game, .*, 04\. A Game and 7 more\. Choose one") as caught:
            detect.identify(self.tmp)
        self.assertRegex(language.translate(str(caught.exception), "zh-Hans"),
                         r"^这个文件夹里有多个游戏：00\. A Game, .*, 04\. A Game，另外还有 7 个。请选择其中一个。$")

    def test_files_that_lost_their_folders(self):
        """An archive from Windows with "\\" between the names. Finder makes a file called "Star_Data\\app.info"."""
        def lost(folder, names):
            for name in names:
                self.file(f"{folder}/{name}", fixtures.exe() if name.endswith(".exe") else b"")
        lost("a", ("Star.exe", "Star_Data\\app.info", "Star_Data\\level0", "Star_Data\\level1"))
        lost("b", ("Star\\Star.exe", "Star\\Data\\x", "Star\\Data\\y"))
        lost("c", ("RPG_RT.exe", "RPG_RT.ldb", "RPG_RT.lmt", "ChipSet\\a.png", "Music\\a.mid", "Music\\b.mid"))
        for chosen in ("a", "b", "b/Star\\Star.exe", "c", "c/RPG_RT.exe"):
            with self.assertRaisesRegex(InputError, r"aren't in their folders: one is called .*\\.* again with another"):
                detect.identify(self.tmp / chosen)
        self.unity(folder="d")
        lost("d", ("Save\\1.sav", "Save\\2.sav"))  # written by a game that ran on this Mac: too few to say something
        lost("d", ("Star_Data\\1", "Star_Data\\2", "Star_Data\\3"))  # the folder is there
        lost("d", ("\\203^\\203C\\203g\\\\.txt", "\\212\\356.txt", "a\\\\b.txt"))  # names that Finder couldn't read
        self.assertIs(detect.identify(self.tmp / "d")[1], unity)
        lost("e", ("Other.exe", "Star\\1", "Star\\2", "Star\\3"))
        self.assertEqual(detect.identify(self.tmp / "e/Other.exe")[0].engine, "unknown", "another program was chosen")

    def test_which_folders_are_looked_through(self):
        """Not those of macOS or in an app, and no links: they may lead anywhere, even back."""
        for name in (".Trash", "__MACOSX", "Star.app"):
            self.unity(folder=name)
        away = self.unity(folder="away/a").parents[1]
        (self.tmp / "game").mkdir()
        (self.tmp / "game/link").symlink_to(away)
        with self.assertRaisesRegex(InputError, "No Windows game was found"):
            detect.identify(self.tmp / "game")
        self.assertEqual(detect.identify(self.tmp)[0].folder, away / "a")

    def test_a_folder_with_many_folders(self):
        for number in range(60):
            (self.tmp / f"{number:02}").mkdir()
        for name, folder in ("Star", "59/Star"), ("Moon", "58"):  # the one that isn't as deep comes first
            self.unity(name, folder)
            self.assertEqual(detect.identify(self.tmp)[0].title, name)
        with mock.patch("gametransfer.detect.MANY", 50):
            with self.assertRaisesRegex(InputError, "too many folders to look through"):
                detect.identify(self.tmp)
            self.file("data.win")  # but what can be told is told
            self.assertEqual(detect.identify(self.tmp)[0].engine, "gamemaker")

    def test_a_folder_that_finder_has_opened(self):
        self.file("Outer/.DS_Store")
        self.file("Outer/Inner/Hero.exe", fixtures.exe())
        self.assertEqual(detect.identify(self.tmp / "Outer")[0].exe.name, "Hero.exe")

    def test_one_file_that_cant_be_looked_at(self):
        """It must not hide the others: a link into a folder of another user, or to a disk that isn't there."""
        self.unity()
        self.file("data/map.XP3")
        away = self.file("away/inner/x").parent
        (self.tmp / "0").symlink_to(away)
        (self.tmp / "1").symlink_to(self.tmp / "gone")
        self.closed(away.parent)
        source = Source(self.tmp)
        self.assertEqual([p.name for p in source.files()], ["Star.exe"])
        self.assertEqual(source.find("DATA/map.xp3"), self.tmp / "data/map.XP3")
        self.assertIs(detect.identify(self.tmp)[1], unity)
        self.assertEqual([p.name for p in detect._folders(self.tmp)], ["away", "data", "Star_Data"])
        self.assertEqual(detect._match(self.tmp, "*/*.xp3"), self.tmp / "data/map.XP3")
        inner = self.file("outer/a/x").parent  # and one that can't even be searched, among the folders to look through
        self.closed(inner)
        self.unity(folder="outer/b")
        self.assertIs(detect.identify(self.tmp / "outer")[1], unity)

    def test_what_macos_doesnt_let_us_read(self):
        """It looks empty then, but "no game was found" would be wrong."""
        inner = self.file("Game/Star/Star.exe", fixtures.exe()).parent
        self.closed(inner)
        for chosen in (inner, inner / "Star.exe"):
            with self.assertRaisesRegex(InputError, f"macOS doesn't allow access to {inner}.*System Settings"):
                detect.identify(chosen)
        with self.assertRaisesRegex(InputError, "No Windows game was found"):  # the chosen folder itself can be read
            detect.identify(inner.parent)
        chosen = self.file("Hero.exe", fixtures.exe())
        self.closed(chosen)
        with self.assertRaisesRegex(InputError, f"macOS doesn't allow access to {chosen}"):
            detect.identify(chosen)
        with mock.patch("os.listdir", side_effect=OSError(5, "Input/output error", "/x")):
            with self.assertRaisesRegex(InputError, "^/x can't be read: Input/output error.$"):
                detect.identify(inner.parent)

    def test_a_game_file_that_cant_be_seen(self):
        """A backend finds something missing, because the folder can't be listed."""
        chosen = self.file("Game/Hero.exe", fixtures.exe())
        problem = types.SimpleNamespace(inspect=lambda source: Game("x", "X", "X", source.folder, whole_folder=False,
                                                                    problems=["Hero.pck is missing."]))
        refused = PermissionError(1, "Operation not permitted", str(chosen.parent))
        with mock.patch("gametransfer.engines.backends", lambda: [problem]):
            self.assertEqual(detect.identify(chosen)[0].problems, ["Hero.pck is missing."])
            with mock.patch("os.listdir", side_effect=refused), self.assertRaisesRegex(InputError, "System Settings"):
                detect.identify(chosen)

    def test_a_name_that_begins_with_a_tilde(self):
        self.file("~Hero.exe", fixtures.exe())
        before = os.getcwd()
        self.addCleanup(os.chdir, before)
        os.chdir(self.tmp)
        self.assertEqual(detect.identify("~Hero.exe")[0].app_name, "~Hero")
        with mock.patch.dict(os.environ, {"HOME": str(self.tmp)}):
            self.assertEqual(Source("~/~Hero.exe").path, self.tmp / "~Hero.exe")

    def test_the_order_of_the_real_backends(self):
        """RPG Maker MV's files in a folder, and a chosen program with its own Unity data next to it."""
        star = self.unity()
        self.file("www/js/rpg_core.js", b"Utils.RPGMAKER_VERSION = '1.6.2'")
        self.file("www/index.html", b"<html>")
        self.assertIs(detect.identify(star)[1], unity)
        self.assertIs(detect.identify(self.file("Game.exe", fixtures.exe()))[1], rpgmaker_mv)


if __name__ == "__main__":
    unittest.main()
