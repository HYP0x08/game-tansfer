"""Keeping saves somewhere else: nothing may ever get lost or be overwritten."""
import os
import plistlib
import re
import shutil
import stat
import tempfile
import unicodedata
import unittest
from pathlib import Path
from unittest import mock

from gametransfer import language, saves
from gametransfer.model import InputError, SaveSpec, TransferError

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

    def move(self, to=None):
        return saves.move(FOLDER, to or self.other, "Game", self.home)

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

    def test_saves_in_the_new_folder_are_used_and_the_old_ones_kept(self):
        self.put(self.place, a="old")
        self.put(self.other / "Game", a="from another Mac")
        out = self.move()
        self.assertEqual((out["moved"], (self.place / "a").read_text()), (0, "from another Mac"))
        self.assertEqual((Path(out["kept_aside"]) / "a").read_text(), "old")

    def test_two_games_never_share_a_folder(self):
        self.move()
        two = FOLDER.replace("Saves/Game", "Saves/Other")
        out = saves.move(two, self.other, "Other", self.home)
        self.assertEqual(out["location"], str(self.other / "Other"))

    def test_a_folder_with_the_games_name_is_taken_as_it_is(self):
        self.put(self.other / "Game", a="x")
        self.assertEqual(self.move(self.other / "Game")["location"], str(self.other / "Game"))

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
        for bad in (self.place / "inside", self.home / "Library/X.app/Contents"):
            with self.assertRaises(InputError):
                self.move(bad)
        (self.tmp / "file").write_text("x")
        with self.assertRaises(InputError):
            self.move(self.tmp / "file")
        self.assertEqual((self.place / "a").read_text(), "1")
        self.assertFalse(self.place.is_symlink())

    def test_a_copy_that_fails_leaves_everything_as_it_was(self):
        self.put(self.place, a="1", b="2")
        real = saves.filecmp.cmp
        saves.filecmp.cmp = lambda a, b, shallow: Path(a).name != "b"
        try:
            with self.assertRaises(TransferError):
                self.move()
        finally:
            saves.filecmp.cmp = real
        self.assertFalse(self.place.is_symlink())
        self.assertEqual((self.place / "b").read_text(), "2")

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
        self.put(self.other / one, a="there already")
        out = saves.move(FOLDER, self.other / two, one, self.home)
        self.assertEqual((out["files"], [p.name for p in (self.other / one).iterdir()]), (1, ["a"]))
        folder = FOLDER.replace("/Game", "/" + one)
        self.put(saves.expand(folder, self.home), b="mine")
        for chosen in (saves.expand(folder, self.home) / "x", Path(str(saves.expand(folder, self.home)).swapcase()) / "x"):
            with self.assertRaisesRegex(InputError, "outside the one"):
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
        self.put(self.tmp / "three/Game", c="3")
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
        self.assertEqual(saves.of_target(app), ("マイ", "My Game", FOLDER))

    def test_a_unity_app(self):
        app = self.tmp / "U.app"
        self.put(app / "Contents/Resources/Data", **{"app.info": "Company\nProduct"})
        (app / "Contents/Info.plist").write_bytes(plistlib.dumps({"CFBundleName": "Product"}))
        with mock.patch.dict(os.environ, {"HOME": str(self.home)}):
            self.assertEqual(saves.of_app(app)[2], "~/Library/Application Support/Company/Product")


if __name__ == "__main__":
    unittest.main()
