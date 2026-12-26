"""Keeping saves somewhere else: nothing may ever get lost or be overwritten."""
import errno
import json
import os
import plistlib
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import unicodedata
import unittest
from pathlib import Path
from unittest import mock

from gametransfer import language, saves
from gametransfer.model import Game, InputError, SaveSpec, TransferError

FOLDER = "~/Library/Application Support/Game Transfer/Saves/Game"


class SavesTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(os.path.realpath(tmp.name))
        self.home, self.other = self.tmp / "home", self.tmp / "disk"
        self.home.mkdir()
        self.other.mkdir()
        self.place = saves.expand(FOLDER, self.home)

    def put(self, folder, **texts):
        for name, text in texts.items():
            path = folder / name.replace("__", "/")
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text)

    def all_texts(self):
        return sorted(p.read_text() for p in self.tmp.rglob("*") if p.is_file() and not p.is_symlink())

    def move(self, to=None, folder=FOLDER, home=None, **options):
        return saves.move(folder, to or self.other, "Game", home or self.home, **options)

    def test_nothing_there_yet(self):
        now = saves.look(FOLDER, self.home)
        self.assertEqual((now["exists"], now["custom"], now["reachable"], now["files"]), (False, False, True, 0))
        self.assertEqual(now["location"], str(self.place))

    def test_saves_move_along_and_the_old_copy_stays(self):
        self.put(self.place, a="one", sub__b="two")
        out = self.move()
        self.assertEqual((out["moved"], out["custom"], out["files"]), (2, True, 2))
        self.assertEqual(out["location"], str(self.other / "Game"))
        self.assertTrue(self.place.is_symlink())
        self.assertEqual((self.place / "sub/b").read_text(), "two")  # the engine's own path still works
        kept = Path(out["kept_aside"])
        self.assertEqual((kept / "a").read_text(), "one")
        self.assertEqual(kept.parent, self.place.parent)

    def test_the_game_writes_through_the_link(self):
        self.assertTrue(self.move()["reachable"])
        (self.place / "new").write_text("x")
        self.assertEqual((self.other / "Game/new").read_text(), "x")

    def test_saves_from_another_mac_are_used_and_the_own_ones_kept(self):
        another = self.tmp / "another Mac"
        self.put(saves.expand(FOLDER, another), a="from another Mac")
        self.move(home=another)
        self.put(self.place, a="old")
        out = self.move()
        self.assertEqual(out["location"], str(self.other / "Game"))
        self.assertEqual((out["moved"], (self.place / "a").read_text()), (0, "from another Mac"))
        self.assertEqual((Path(out["kept_aside"]) / "a").read_text(), "old")

    # ---- whose folder is it? ----------------------------------------------------------------------------------------
    def test_two_games_never_share_a_folder(self):
        self.move()
        out = saves.move(FOLDER.replace("Saves/Game", "Saves/Other"), self.other, "Other", self.home)
        self.assertEqual(out["location"], str(self.other / "Other"))

    def test_two_games_with_the_same_name(self):
        """Many programs are called Game.exe or Start.exe."""
        second = FOLDER.replace("Saves/Game", "Saves/Another game")
        self.put(self.place, file1="of the first")
        self.put(saves.expand(second, self.home), file1="of the second")
        self.move()
        for _ in range(2):  # both ways: the other one's folder is never taken, the own one is found again
            self.assertEqual(self.move(folder=second)["location"], str(self.other / "Game (2)"))
            self.assertEqual(self.move()["location"], str(self.other / "Game"))
            saves.reset(second, self.home)
            saves.reset(FOLDER, self.home)
        self.assertEqual((self.other / "Game/file1").read_text(), "of the first")
        self.assertEqual((self.other / "Game (2)/file1").read_text(), "of the second")
        self.assertEqual(self.move(self.other / "Game", second)["location"], str(self.other / "Game/Game"))

    def test_a_folder_that_isnt_known_is_left_alone(self):
        """It may be the Windows game itself: people have one folder for their games."""
        self.put(self.other / "Game", **{"Game.exe": "MZ", "www__save__file1": "of the Windows version"})
        self.put(self.place, file1="mine")
        out = self.move()
        self.assertEqual(out["location"], str(self.other / "Game (2)"))
        (self.place / "file1").write_text("played on")
        self.assertEqual(sorted(p.name for p in (self.other / "Game").rglob("*")), ["Game.exe", "file1", "save", "www"])
        self.assertEqual((self.other / "Game/www/save/file1").read_text(), "of the Windows version")

    def test_saves_that_were_copied_there_by_hand(self):
        """From another Mac, without the list. Files with the names this game uses tell that they are its saves."""
        for number, (there, mine, taken) in enumerate((
                (("file1.rpgsave", "global.rpgsave"), (), True), (("Save01.lsd",), (), True), (("Save1.rvdata2",), (), True),
                (("Save01.lsd", "RPG_RT.exe", "RPG_RT.ldb"), (), False),  # the Windows game: its saves are in its folder
                (("Save1.rxdata", "Game.ini"), (), False), (("notes.txt",), ("slot.dat",), False),
                (("slot.dat", "options.cfg"), ("slot.dat",), True), (("slot.dat", "Game.exe"), ("slot.dat",), False))):
            disk, folder = self.tmp / f"disk{number}", FOLDER.replace("/Game", f"/{number}/Game")
            self.put(disk / "Game", **{name: "there" for name in there})
            self.put(saves.expand(folder, self.home), **{name: "mine" for name in mine})
            for chosen in (disk, disk / "Game"):
                saves.reset(folder, self.home)
                (disk / saves.OWNERS).unlink(missing_ok=True)
                other = disk / "Game (2)" if chosen == disk else disk / "Game/Game"
                self.assertEqual(self.move(chosen, folder)["location"], str(disk / "Game" if taken else other), there)
            self.assertEqual({(disk / "Game" / name).read_text() for name in there}, {"there"})

    def test_the_windows_games_folder_is_refused(self):
        self.put(self.tmp / "Game", **{"Game.exe": "MZ"})
        for chosen in (self.tmp / "Game", self.tmp / "game", self.tmp / "Game/saves"):
            with self.assertRaisesRegex(InputError, "outside the game's folder"):
                self.move(chosen, avoid=self.tmp / "Game")
        self.assertEqual(self.move(self.tmp, avoid=self.tmp / "Game")["location"], str(self.tmp / "Game (2)"))

    def test_an_empty_folder_with_the_games_name_is_taken_as_it_is(self):
        self.put(self.other / "Game", **{".DS_Store": "Finder's", "._x": "macOS's"})
        self.assertEqual(self.move(self.other / "Game")["location"], str(self.other / "Game"))
        self.assertEqual(self.move(self.other)["location"], str(self.other / "Game"))

    def test_a_disk_with_the_games_name(self):
        with mock.patch("os.path.ismount", lambda path: str(path) == str(self.other / "Game")):
            self.assertEqual(self.move(self.other / "Game")["location"], str(self.other / "Game/Game"))

    def test_the_name_of_the_save_folder(self):
        def name(title, exe=None):
            game = Game("x", "X", title, Path("/Folder"), app_name=exe or title)
            return saves.default_folder(game).rsplit("/", 1)[1]
        self.assertEqual(name("夏の庭", "Game"), "夏の庭")  # not what the program is called
        for title in ("Quest v1.2", "Quest Ver.1.03a", "Quest (version 2)", "Quest_v0.9b"):
            self.assertEqual(name(title), "Quest", title)  # the next version finds the saves
        for title in ("Quest 2", "Quest 1.5", "Rev2", "Solv2"):
            self.assertEqual(name(title), title)
        self.assertEqual(name("RPG_RT", "Dungeon"), "Dungeon")  # a title that says nothing

    def test_moving_on_and_back(self):
        self.put(self.place, a="1")
        self.move()
        third = self.tmp / "third"
        out = self.move(third)
        self.assertEqual((out["location"], out["moved"]), (str(third / "Game"), 1))
        self.assertEqual(out["kept_aside"], str(self.other / "Game"))
        self.assertTrue((self.other / "Game/a").is_file())  # a folder the user chose is never emptied
        back = saves.reset(FOLDER, self.home)
        self.assertEqual((back["custom"], back["moved"], (self.place / "a").read_text()), (False, 1, "1"))
        self.assertFalse(self.place.is_symlink())
        self.assertTrue((third / "Game/a").is_file())

    def test_same_place_again_changes_nothing(self):
        self.put(self.place, a="1")
        self.move()
        before = self.all_texts()
        self.assertIn("already", self.move()["message"])
        self.assertIn("already", self.move(self.other / "Game")["message"])
        self.assertEqual(self.all_texts(), before)

    def test_choosing_the_normal_place_brings_them_back(self):
        self.put(self.place, a="1")
        self.move()
        out = self.move(self.place.parent)
        self.assertEqual((out["custom"], (self.place / "a").read_text()), (False, "1"))

    def test_a_disk_that_is_gone(self):
        self.put(self.place, a="1")
        self.move()
        (self.other / "Game").rename(self.tmp / "unplugged")
        now = saves.look(FOLDER, self.home)
        self.assertEqual((now["reachable"], now["exists"], now["custom"]), (False, False, True))
        with self.assertRaisesRegex(InputError, "can't be reached"):
            self.move(self.tmp / "third")
        out = saves.reset(FOLDER, self.home)
        self.assertEqual((out["moved"], out["exists"]), (0, True))
        self.assertIn("can't be reached", out["message"])
        self.assertEqual((self.tmp / "unplugged/a").read_text(), "1")

    def test_places_that_make_no_sense(self):
        self.put(self.place, a="1")
        for bad in (self.place / "inside", self.home / "Library/X.app/Contents", self.place.parent / "Another game"):
            with self.assertRaises(InputError):
                self.move(bad)
        with self.assertRaisesRegex(TransferError, "File name too long"):
            self.move(self.tmp / "/".join(["long"] * 300))
        (self.tmp / "file").write_text("x")
        with self.assertRaises(InputError):
            self.move(self.tmp / "file")
        for nothing in ("", "  "):
            with self.assertRaisesRegex(InputError, "Choose a folder"):
                saves.move(FOLDER, nothing, "Game", self.home)
        self.assertEqual((self.place / "a").read_text(), "1")
        self.assertFalse(self.place.is_symlink())

    def test_only_a_games_own_folder_can_be_moved(self):
        """What moves is replaced by a link. That must never be a folder that others use, too."""
        support = "~/Library/Application Support"
        for shared in (f"{support}", f"{support}/", f"{support}/Godot", f"{support}/Godot/app_userdata", f"{support}//x",
                       f"{support}/Game Transfer", f"{support}/Game Transfer/Saves", f"{support}/x/../..", "~/Documents",
                       "~", "/tmp/x", f"{support}/./x"):
            for work in (lambda: saves.move(shared, self.other, "Game", self.home), lambda: saves.reset(shared, self.home)):
                with self.assertRaisesRegex(InputError, "isn't its own", msg=shared):
                    work()
        self.assertEqual(list(self.other.iterdir()), [])

    # ---- nothing gets lost, whatever happens ------------------------------------------------------------------------
    def test_a_copy_that_fails_leaves_everything_as_it_was(self):
        self.put(self.place, a="1", b="2")
        with mock.patch("filecmp.cmp", lambda a, b, shallow: Path(a).name != "b"):
            with self.assertRaises(TransferError):
                self.move()
        self.assertFalse(self.place.is_symlink())
        self.assertEqual((self.place / "b").read_text(), "2")
        self.assertEqual(list(self.other.iterdir()), [])

    def stopped(self, action, error=KeyboardInterrupt):
        """Do something that is stopped at the second file."""
        real, count = shutil.copy2, []

        def copy2(src, dst, **options):
            count.append(src)
            if len(count) == 2:
                raise error
            return real(src, dst, **options)
        with mock.patch("shutil.copy2", copy2):
            with self.assertRaises((KeyboardInterrupt, TransferError)) as caught:
                action()
        self.assertEqual(len(count), 2)
        return str(caught.exception)

    def test_an_interrupted_move_or_return_can_be_repeated(self):
        """A copy that isn't complete must never be taken for the saves, now or at the next try."""
        self.put(self.place, a="1", b="2", c="3")
        self.stopped(self.move)
        self.assertEqual(([p.name for p in self.other.iterdir()], saves.look(FOLDER, self.home)["files"]), ([], 3))
        self.assertEqual(self.move()["moved"], 3)
        self.stopped(lambda: saves.reset(FOLDER, self.home))
        now = saves.look(FOLDER, self.home)
        self.assertEqual((now["custom"], now["files"], now["location"]), (True, 3, str(self.other / "Game")))
        self.assertEqual(saves.reset(FOLDER, self.home)["moved"], 3)

    def test_what_a_power_cut_leaves(self):
        """Then nothing tidies up: a half copy stays under its hidden name, which no one takes for the saves."""
        self.put(self.place, a="1", b="2")
        self.put(self.other / ".Game.new-1234", a="1")
        out = self.move()
        self.assertEqual((out["moved"], sorted(p.name for p in self.other.iterdir())), (2, [saves.OWNERS, "Game"]))

    def test_a_full_disk(self):
        self.put(self.place, a="1", b="2")
        said = self.stopped(self.move, OSError(errno.ENOSPC, "No space left on device", "x"))
        self.assertRegex(said, "isn't enough free space")
        self.assertEqual([p.name for p in self.other.iterdir()], [])

    def test_a_link_that_cant_be_made(self):
        self.put(self.place, a="1")
        with mock.patch("os.replace", side_effect=PermissionError(1, "Operation not permitted")):
            with self.assertRaises(PermissionError):
                self.move()
        self.assertEqual([p.name for p in self.place.parent.iterdir()], ["Game"])
        self.assertEqual((self.place / "a").read_text(), "1")
        self.assertEqual(list(self.other.iterdir()), [])  # or the next try would take the copy for older saves
        self.assertEqual(self.move()["moved"], 1)

    def test_saves_that_cant_be_read(self):
        self.put(self.place, a="1", sub__b="2")
        (self.place / "sub").chmod(0)
        self.addCleanup(lambda: [p.chmod(0o755) for p in self.place.parent.rglob("sub")])
        with self.assertRaisesRegex(TransferError, "couldn't be copied"):
            self.move()
        self.assertFalse(self.place.is_symlink())

    def test_a_folder_that_only_finder_looked_at(self):
        """On a disk for Windows macOS keeps a file's attributes in a second file and removes both together."""
        self.put(self.place, a="one")
        pairs = (".DS_Store", ".localized", "Icon\r")
        self.put(self.other / "Game", **{mark + name: "x" for name in pairs for mark in ("", "._")})
        unlink = os.unlink

        def together(path, *, dir_fd=None):
            unlink(path, dir_fd=dir_fd)
            folder, name = os.path.split(path)
            try:
                unlink(os.path.join(folder, "._" + name), dir_fd=dir_fd)
            except FileNotFoundError:
                pass
        with mock.patch("os.unlink", together):
            self.assertEqual(self.move()["moved"], 1)
        self.assertEqual((self.place / "a").read_text(), "one")
        self.assertEqual([p.name for p in (self.other / "Game").iterdir()], ["a"])

    def test_a_file_that_comes_during_the_copy(self):
        """A synced folder can get files at any time. They may be newer saves."""
        self.put(self.place, a="one")
        (self.other / "Game").mkdir()

        def slow(*args, real=saves._copy):
            self.put(self.other / "Game", a="from another Mac")
            return real(*args)
        with mock.patch("gametransfer.saves._copy", slow), self.assertRaisesRegex(TransferError, "couldn't be copied"):
            self.move()
        self.assertEqual((self.other / "Game/a").read_text(), "from another Mac")
        self.assertEqual((self.place / "a").read_text(), "one")
        self.assertFalse(self.place.is_symlink())
        self.assertEqual(self.move()["moved"], 0)  # and the next try uses them
        self.assertEqual(self.all_texts()[:2], ["from another Mac", "one"])

    def test_links_among_the_saves(self):
        """A browser engine keeps some, and one of them leads nowhere while it is closed."""
        self.put(self.place, a="1")
        (self.place / "to a").symlink_to("a")
        (self.place / "SingletonLock").symlink_to("Mac-1234")
        self.assertEqual(self.move()["moved"], 3)
        self.assertEqual((os.readlink(self.place / "to a"), os.readlink(self.place / "SingletonLock")), ("a", "Mac-1234"))
        with mock.patch("pathlib.Path.symlink_to", side_effect=OSError(errno.ENOTSUP, "not supported")):
            draft = self.tmp / "disk for Windows"
            with self.assertRaises(OSError):
                saves._copy(self.other / "Game", draft)  # "to a" is a save
            (self.other / "Game/to a").unlink()
            shutil.rmtree(draft)
            self.assertEqual(saves._copy(self.other / "Game", draft), 1)

    def test_names_with_brackets(self):
        folder = FOLDER.replace("Saves/Game", "Saves/[X] a*b?")
        self.put(saves.expand(folder, self.home), a="1", b="2")
        self.put(self.other, **{".X a1b2.new-77__keep": "another game's"})
        self.assertEqual(saves.move(folder, self.other, "[X] a*b?", self.home)["moved"], 2)
        self.assertTrue((self.other / ".X a1b2.new-77/keep").exists())

    def test_seed_only_into_an_empty_folder(self):
        game = self.tmp / "game"
        self.put(game, file1="windows")
        spec = SaveSpec(FOLDER, seed=[game / "file1", game / "missing"])
        self.assertEqual(saves.seed(spec, self.home), 1)
        (self.place / "file1").write_text("played on")
        self.assertEqual(saves.seed(spec, self.home), 0)
        self.assertEqual((self.place / "file1").read_text(), "played on")

    def test_seed_goes_through_the_link(self):
        self.put(self.tmp / "game", file1="windows")
        self.move()
        saves.seed(SaveSpec(FOLDER, seed=[self.tmp / "game/file1"]), self.home)
        self.assertEqual((self.other / "Game/file1").read_text(), "windows")

    def test_two_ways_to_write_the_same_name(self):
        """macOS doesn't tell が (one character) from が (two), nor "Saves" from "saves"."""
        one, two = "ガイア", unicodedata.normalize("NFD", "ガイア")
        self.assertNotEqual(one, two)
        saves.move(FOLDER, self.other, one, self.home)
        saves.reset(FOLDER, self.home)
        self.put(self.other / one, a="there already")
        out = saves.move(FOLDER, self.other / two, one, self.home)
        self.assertEqual((out["files"], [p.name for p in (self.other / one).iterdir()]), (1, ["a"]))
        folder = FOLDER.replace("/Game", "/" + one)
        self.put(saves.expand(folder, self.home), b="mine")
        for chosen in (saves.expand(folder, self.home) / "x", Path(str(saves.expand(folder, self.home)).swapcase()) / "x"):
            with self.assertRaisesRegex(InputError, "outside the one where"):
                saves.move(folder, unicodedata.normalize("NFD", str(chosen)), one, self.home)

    def test_every_message_in_chinese(self):
        """Messages made of several sentences, as they really come: nothing English may be left but paths."""
        said = []

        def say(out):
            said.append(out["message"])
        say(self.move())                                                     # nothing to move
        say(self.move())                                                     # already there
        say(saves.reset(FOLDER, self.home))
        say(saves.reset(FOLDER, self.home))                                  # already there
        self.put(self.place, a="1")
        say(self.move(self.tmp / "one"))                                     # one file moved
        self.put(self.place, b="2")
        say(self.move(self.tmp / "two"))                                     # several, from a chosen folder
        say(saves.reset(FOLDER, self.home))
        self.move(self.tmp / "three")
        saves.reset(FOLDER, self.home)
        self.put(self.place, c="3")
        say(self.move(self.tmp / "three"))                                   # saves there and here
        shutil.rmtree(self.tmp / "three")
        with self.assertRaises(InputError) as gone:
            self.move(self.tmp / "four")
        said.append(str(gone.exception))
        say(saves.reset(FOLDER, self.home))                                  # the folder is gone
        for text in said:
            chinese = language.translate(text, "zh-Hans")
            left = re.sub(r"(~|/)[\w ./~()-]*", "", chinese.replace(str(self.tmp), ""), flags=re.ASCII)
            self.assertNotRegex(left, r"[A-Za-z]{2,}", text + " -> " + chinese)

    def test_saves_from_a_cd_can_be_written_to(self):
        game = self.tmp / "game"
        self.put(game, file1="from the CD")
        (game / "file1").chmod(0o444)
        os.chflags(game / "file1", stat.UF_IMMUTABLE)
        self.addCleanup(os.chflags, game / "file1", 0)
        saves.seed(SaveSpec(FOLDER, seed=[game / "file1"]), self.home)
        (self.place / "file1").write_text("played on")
        (self.place / "file1").chmod(0o444)
        self.move()
        (self.place / "file1").write_text("and on")
        self.assertEqual((game / "file1").read_text(), "from the CD")

    def test_a_converted_app_names_its_folder(self):
        app = self.tmp / "My Game.app"
        (app / "Contents").mkdir(parents=True)
        entries = {"CFBundleDisplayName": "マイ", "GameTransferSaves": FOLDER}
        (app / "Contents/Info.plist").write_bytes(plistlib.dumps(entries))
        self.assertEqual(saves.of_target(app), ("マイ", "My Game", FOLDER, None))

    def command(self, *args, **env):
        env = dict(os.environ, HOME=str(self.home), PYTHONPATH=str(Path(saves.__file__).parents[1]), **env)
        done = subprocess.run([sys.executable, "-B", "-m", "gametransfer.saves", *map(str, args), "--json"],
                              capture_output=True, cwd=self.tmp, env=env)
        return done.returncode, json.loads(done.stdout.decode("utf-8"))

    def test_the_app_always_gets_an_answer(self):
        app = self.tmp / "Mine.app"
        (app / "Contents").mkdir(parents=True)
        plist = plistlib.dumps({"CFBundleDisplayName": "マイ ♥", "GameTransferSaves": FOLDER})
        for data, args in ((plist[:150], []), (plistlib.dumps(["x"]), []), (plist, ["--move-to", ""]),
                           (plist, ["--move-to", "/System/x"])):
            (app / "Contents/Info.plist").write_bytes(data)
            code, said = self.command(app, *args)
            self.assertEqual((code, said["ok"]), (2, False), said)
            self.assertNotIn("unexpected", said["error"])
        code, said = self.command(app, "--move-to", "~nobody-of-this-name/x")  # then "~" is just a letter
        self.assertEqual((code, said["location"]), (0, str(self.tmp / "~nobody-of-this-name/x/Mine")))
        code, said = self.command(app, "--move-to", self.other, LC_ALL="zh_CN.GB18030", GAMETRANSFER_LANG="zh-Hans")
        self.assertEqual((code, said["game"], said["custom"]), (0, "マイ ♥", True))

    def test_a_terminal_with_another_encoding(self):
        app = self.tmp / "Mine ♥.app"
        (app / "Contents").mkdir(parents=True)
        (app / "Contents/Info.plist").write_bytes(plistlib.dumps({"GameTransferSaves": FOLDER.replace("Game", "♥")}))
        env = dict(os.environ, HOME=str(self.home), PYTHONPATH=str(Path(saves.__file__).parents[1]), LC_ALL="ja_JP.SJIS")
        done = subprocess.run([sys.executable, "-B", "-m", "gametransfer.saves", str(app)], capture_output=True, env=env)
        self.assertEqual((done.returncode, b"/Saves/? (no save files)" in done.stdout), (0, True), done)

    def test_a_unity_app(self):
        app = self.tmp / "U.app"
        self.put(app / "Contents/Resources/Data", **{"app.info": "Company\nProduct"})
        for identifier in ("local.gameporting.company.product", "com.company.product"):
            info = {"CFBundleName": "Product", "CFBundleIdentifier": identifier}
            (app / "Contents/Info.plist").write_bytes(plistlib.dumps(info))
            with mock.patch.dict(os.environ, {"HOME": str(self.home)}):
                if identifier.startswith("local."):
                    self.assertEqual(saves.of_app(app)[2], "~/Library/Application Support/Company/Product")
                else:  # a game's own Mac version: we know nothing about it
                    with self.assertRaisesRegex(InputError, "wasn't made by Game Transfer"):
                        saves.of_app(app)


if __name__ == "__main__":
    unittest.main()
