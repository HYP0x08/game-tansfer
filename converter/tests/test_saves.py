"""Keeping saves somewhere else: nothing may ever get lost or be overwritten."""
import errno
import io
import itertools
import json
import os
import plistlib
import re
import shlex
import shutil
import stat
import subprocess
import sys
import tempfile
import unicodedata
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

import fixtures
import test_godot
import test_rpgmaker_mv
from gametransfer import cancel, detect, folders, language, saves
from gametransfer.engines import rpgmaker_rgss
from gametransfer.model import Game, InputError, SaveSpec, TransferError

FOLDER = "~/Library/Application Support/Game Transfer/Saves/Game"


class SavesCase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(os.path.realpath(tmp.name))
        self.home, self.other = self.tmp / "home", self.tmp / "disk"
        if os.environ.get("GAMETRANSFER_TEST_DISK"):  # a real disk with another format, see docs/testing.md
            self.other = Path(tempfile.mkdtemp(dir=os.path.realpath(os.environ["GAMETRANSFER_TEST_DISK"]))) / "disk"
            self.addCleanup(folders.remove, self.other.parent)
        self.home.mkdir()
        self.other.mkdir()
        self.place = saves.expand(FOLDER, self.home)

    def put(self, folder, **texts):
        for name, text in texts.items():
            path = folder / name.replace("__", "/")
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text)

    def play(self, folder=FOLDER, home=None, **texts):
        """The game writes saves into the folder it knows."""
        self.put(saves.expand(folder, home or self.home), **texts)

    def loaded(self, folder=FOLDER, home=None):
        """What the game finds there."""
        place = saves.expand(folder, home or self.home)
        return {p.relative_to(place).as_posix(): p.read_text() for p in folders.saved(place)}

    def all_texts(self):
        return sorted(p.read_text() for p in self.all_files() if p.is_file() and not p.is_symlink()
                      and p.name not in (saves.OWNERS, ".left-behind.json"))

    def all_files(self):
        return [p for top in {self.tmp, self.other.parent} for p in top.rglob("*")]

    def move(self, to=None, folder=FOLDER, home=None, **options):
        return saves.move(folder, to or self.other, "Game", home or self.home, **options)

    def everything(self):
        """Of the files and links."""
        return {str(p): p.lstat().st_mtime_ns for p in self.all_files() if p.is_symlink() or not p.is_dir()}


class SavesTests(SavesCase):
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
        for chosen in (self.other, self.other, self.other / "Game"):
            # both ways: the other one's folder is never taken, nothing is put into it, and the own one is found again
            out = self.move(chosen, second)
            self.assertEqual((out["location"], out["other_saves"]), (str(self.other / "Game (2)"), None))
            self.assertEqual(self.move()["location"], str(self.other / "Game"))
            saves.reset(second, self.home)
            saves.reset(FOLDER, self.home)
        self.assertEqual((self.other / "Game/file1").read_text(), "of the first")
        self.assertEqual((self.other / "Game (2)/file1").read_text(), "of the second")
        self.assertEqual(self.move(self.other / "Game (2)/deeper/inside")["location"], str(self.other / "Game"))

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
                (("Save01.lsd", "RPG_RT.exe", "RPG_RT.ldb"), (), None),  # the Windows game: its saves are in its folder
                (("Save1.rxdata", "Game.ini"), (), True),  # the game's settings, which it writes there itself
                (("Save1.rxdata", "Game.ini", "Data/x", "Graphics/x"), (), False), (("notes.txt",), ("slot.dat",), False),
                (("slot.dat", "options.cfg"), ("slot.dat",), True), (("slot.dat", "Game.exe"), ("slot.dat",), False),
                (("savegame.dat", "shader_cache/x"), (), True), (("savegame.dat", "logs/godot.log"), (), True),  # Godot
                (("savegame.dat", "logs/x"), (), False))):
            disk, folder = self.tmp / f"disk{number}", FOLDER.replace("/Game", f"/{number}/Game")
            self.put(disk / "Game", **{name: "there" for name in there})
            self.put(saves.expand(folder, self.home), **{name: "mine" for name in mine})
            for chosen in (disk, disk / "Game"):
                saves.reset(folder, self.home)
                (disk / saves.OWNERS).unlink(missing_ok=True)
                if taken is None and chosen != disk:
                    with self.assertRaisesRegex(InputError, "outside the game's folder"):
                        self.move(chosen, folder)
                    continue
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
        self.other.rename(self.other.parent / "unplugged")
        now = saves.look(FOLDER, self.home)
        self.assertEqual((now["reachable"], now["exists"], now["custom"]), (False, False, True))
        with self.assertRaisesRegex(InputError, "can't be reached"):
            self.move(self.tmp / "third")
        out = saves.reset(FOLDER, self.home)
        self.assertEqual((out["moved"], out["exists"], out["files"]), (0, True, 0))
        self.assertIn("can't be reached", out["message"])
        self.assertEqual((self.other.parent / "unplugged/Game/a").read_text(), "1")
        # what was kept on this Mac when the saves went to that disk is the best there is now
        self.assertIn(f"is in {saves.shown(out['other_saves'], self.home)}.", out["message"])
        saves.use(FOLDER, out["other_saves"], self.home)
        self.assertEqual(self.loaded(), {"a": "1"})

    def test_places_that_make_no_sense(self):
        self.put(self.place, a="1")
        (self.home / "Library/X.app/Contents").mkdir(parents=True)
        (self.home / "link").symlink_to("Library/X.app/Contents")
        for bad in (self.place / "inside", self.home / "Library/X.app/Contents", self.place.parent / "Another game",
                    self.home / "link"):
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

    def stopped_while_copying(self, action, error=KeyboardInterrupt):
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
        self.stopped_while_copying(self.move)
        self.assertEqual((list(self.other.iterdir()), saves.look(FOLDER, self.home)["files"]), ([], 3))
        self.assertEqual(self.move()["moved"], 3)
        self.stopped_while_copying(lambda: saves.reset(FOLDER, self.home))
        now = saves.look(FOLDER, self.home)
        self.assertEqual((now["custom"], now["files"], now["location"]), (True, 3, str(self.other / "Game")))
        self.assertEqual(saves.reset(FOLDER, self.home)["moved"], 3)

    def test_what_a_power_cut_leaves(self):
        """Then nothing tidies up: a half copy stays under its hidden name, which no one takes for the saves."""
        self.put(self.place, a="1", b="2")
        self.put(self.other / ".Game.new-1234", a="1", deep__deeper__b="2")
        (self.other / ".Game.new-1234/deep/link").symlink_to(self.place)
        self.put(self.other / ".Game.new-1", a="another program, which runs, is making it")
        out = self.move()
        self.assertEqual((out["moved"], sorted(p.name for p in self.other.iterdir())),
                         (2, [".Game.new-1", saves.OWNERS, "Game"]))
        self.assertEqual(self.loaded(), {"a": "1", "b": "2"})
        (self.tmp / "to the saves").symlink_to(self.other / "Game")
        folders.remove(self.tmp / "to the saves")  # only the link
        self.assertEqual((self.loaded(), os.path.lexists(self.tmp / "to the saves")), ({"a": "1", "b": "2"}, False))

    def test_a_full_disk(self):
        self.put(self.place, a="1", b="2")
        full = OSError(errno.ENOSPC, "No space left on device", "x", None, str(self.other / ".Game.new-1/b"))
        said = self.stopped_while_copying(self.move, full)
        self.assertRegex(said, f"isn't enough free space for the saves in {self.other}.$")
        self.assertEqual([p.name for p in self.other.iterdir()], [])

    def test_the_macs_own_disk_is_full(self):
        """A good reason to move saves away. The link needs some space, too."""
        self.put(self.place, a="1")
        full = OSError(errno.ENOSPC, "No space left on device", "x", None, str(self.place.parent / ".Game.link-1"))
        with mock.patch.object(Path, "symlink_to", side_effect=full), \
                self.assertRaisesRegex(TransferError, "isn't enough free space for the saves in .*/Game Transfer/Saves.$"):
            self.move()
        self.assertEqual(self.loaded(), {"a": "1"})

    def test_names_that_a_disk_lists_in_another_way(self):
        """exFAT and FAT in macOS 26: ガ is listed as two characters, but only found under one of the two spellings."""
        both = [unicodedata.normalize(form, "/x/ガ") for form in ("NFC", "NFD")]
        for stored in both:
            for listed in both:
                done = []

                def work(path, *rest):
                    if str(path) != stored:
                        raise FileNotFoundError(errno.ENOENT, "No such file or directory", str(path))
                    done.append((str(path), *rest))
                folders._either(work, listed, "to")
                self.assertEqual(done, [(stored, "to")])
        with self.assertRaises(FileNotFoundError):
            folders._either(os.unlink, self.tmp / "not there")

    def test_a_link_that_cant_be_made(self):
        self.put(self.place, a="1")
        self.put(self.other / "Game", a="0", sub__b="other ones")
        with mock.patch("os.symlink", side_effect=PermissionError(1, "Operation not permitted")), \
                mock.patch("pathlib.Path.symlink_to", side_effect=PermissionError(1, "Operation not permitted")):
            self.put(self.place, c="1", sub__b="mine")
            with self.assertRaisesRegex(TransferError, "Operation not permitted"):
                saves.move(FOLDER, self.other, "Game", self.home)
        self.assertEqual(sorted(p.name for p in self.place.parent.iterdir()), [".left-behind.json", "Game"])
        self.assertEqual(self.loaded(), {"a": "1", "c": "1", "sub/b": "mine"})
        # the copy is gone again, or the next try would take it for older saves
        self.assertEqual({p.name for p in self.other.iterdir()} - {saves.OWNERS}, {"Game"})
        self.assertEqual((self.other / "Game/sub/b").read_text(), "other ones")
        self.assertEqual(self.move()["moved"], 3)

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
        self.assertEqual(sorted(p.name for p in self.other.iterdir()), [saves.OWNERS, "Game"])  # none was kept

    def test_a_file_that_comes_during_the_copy(self):
        """A synced folder can get files at any time. They may be newer saves."""
        self.put(self.place, a="one")
        (self.other / "Game").mkdir()

        def slow(*args, real=folders.copy):
            self.put(self.other / "Game", a="from another Mac")
            return real(*args)
        with mock.patch("gametransfer.folders.copy", slow), self.assertRaisesRegex(TransferError, "Something changed"):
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
        self.put(self.tmp / "elsewhere", b="2")
        (self.place / "to a folder").symlink_to(self.tmp / "elsewhere")
        self.assertEqual(self.move()["moved"], 3)
        self.assertEqual((os.readlink(self.place / "to a"), os.readlink(self.place / "SingletonLock")), ("a", "Mac-1234"))
        (self.other / "Game/to a folder").unlink()
        with mock.patch("pathlib.Path.symlink_to", side_effect=OSError(errno.ENOTSUP, "not supported")):
            draft = self.tmp / "disk for Windows"
            with self.assertRaises(OSError):
                folders.copy(self.other / "Game", draft)  # "to a" is a save
            (self.other / "Game/to a").unlink()
            shutil.rmtree(draft)
            self.assertEqual(folders.copy(self.other / "Game", draft), 1)

    def test_a_folder_with_something_that_is_no_save(self):
        """It isn't used, but it isn't ours to delete, either."""
        self.place.mkdir(parents=True)
        (self.place / "SingletonLock").symlink_to("Mac-1234")
        self.assertEqual((self.move()["moved"], self.place.is_symlink()), (0, True))
        self.assertEqual([os.readlink(path / "SingletonLock") for path in folders.kept(self.place)], ["Mac-1234"])
        self.put(self.tmp / "synced", **{".DS_Store": "x", "logs__godot.log": "x", "logs__new": "came just now"})
        with self.assertRaises(OSError):
            folders.clear(self.tmp / "synced")
        self.assertEqual([p.name for p in folders.files(self.tmp / "synced")], ["new"])

    def test_the_last_rename_fails(self):
        """On a disk that needs two of them: what was there is there again."""
        self.play(a="1")
        real, failed = os.rename, []

        def rename(new, name):
            if str(name) == str(self.place) and ".link-" in str(new):
                failed.append(new)
                raise PermissionError(errno.EPERM, "Operation not permitted", str(new), None, str(name))
            real(new, name)
        with mock.patch("os.rename", rename), mock.patch("gametransfer.folders._swap", lambda one, two: False):
            with self.assertRaisesRegex(TransferError, "Operation not permitted"):
                self.move()
        self.assertEqual((len(failed), self.loaded(), self.place.is_symlink()), (1, {"a": "1"}, False))
        self.assertEqual([p.name for p in self.place.parent.iterdir() if p.name != ".left-behind.json"], ["Game"])
        self.assertEqual(folders.saved(self.other), [])

    def test_names_with_brackets(self):
        folder = FOLDER.replace("Saves/Game", "Saves/[X] a*b?")
        self.put(saves.expand(folder, self.home), a="1", b="2")
        self.put(self.other, **{".X a1b2.new-77__keep": "another game's"})
        self.assertEqual(saves.move(folder, self.other, "[X] a*b?", self.home)["moved"], 2)
        self.assertTrue((self.other / ".X a1b2.new-77/keep").exists())
        self.assertEqual(len(folders.kept(saves.expand(folder, self.home))), 1)

    # ---- both places have saves -------------------------------------------------------------------------------------
    def test_there_and_back_again(self):
        """The progress made in between is what counts, not the old copy in a folder that was used before."""
        self.play(a="chapter 1")
        self.move()
        for chapter in ("chapter 2", "chapter 3"):
            saves.reset(FOLDER, self.home)
            self.play(a=chapter)
            out = self.move()
            self.assertEqual((out["moved"], self.loaded()), (1, {"a": chapter}))
            self.assertRegex(out["message"], r"The other saves there, last saved \d{4}-\d\d-\d\d \d\d:\d\d, were kept in ")
            self.assertEqual(Path(out["other_saves"]).parent, self.other)  # the old copy has another name now
        self.assertEqual([(p / "a").read_text() for p in folders.kept(self.other / "Game")], ["chapter 2", "chapter 1"])
        out = self.move(self.tmp / "third")
        self.play(a="chapter 4")
        self.assertEqual((self.move()["moved"], self.loaded()), (1, {"a": "chapter 4"}))
        self.play(a="chapter 5")  # there, not here: it's what came back that was played on
        saves.reset(FOLDER, self.home)
        self.play(a="chapter 6")
        self.assertEqual((self.move()["moved"], self.loaded()), (1, {"a": "chapter 6"}))
        saves.reset(FOLDER, self.home)
        backup = self.tmp / "backup"
        self.put(backup / "Game", a="chapter 7")
        saves.use(FOLDER, backup / "Game", self.home)
        self.play(a="chapter 8")
        self.assertEqual((self.move(backup)["moved"], self.loaded()), (1, {"a": "chapter 8"}))

    def test_there_somebody_played_on_as_well(self):
        """On another Mac, in the synced folder: nobody can tell which are right. It's the ones in the chosen folder, the
        user hears of it and can take the others."""
        self.play(a="chapter 1")
        self.move()
        saves.reset(FOLDER, self.home)
        self.play(a="chapter 2, here")
        self.put(self.other / "Game", a="chapter 2, there")
        out = self.move()
        self.assertEqual((out["moved"], self.loaded()), (0, {"a": "chapter 2, there"}))
        self.assertEqual((Path(out["other_saves"]) / "a").read_text(), "chapter 2, here")
        self.assertRegex(out["message"], r"already in .*, last saved .* until now, last saved .*, were kept in ")
        out = saves.use(FOLDER, out["other_saves"], self.home)
        self.assertEqual((out["location"], self.loaded()), (str(self.other / "Game"), {"a": "chapter 2, here"}))
        out = saves.use(FOLDER, out["other_saves"], self.home)  # and back
        self.assertEqual((out["moved"], self.loaded()), (1, {"a": "chapter 2, there"}))
        self.assertEqual({"chapter 1", "chapter 2, here", "chapter 2, there"}, set(self.all_texts()))

    def test_more_files_arent_always_the_later_ones(self):
        """Only when nothing of the others is missing among them."""
        self.play(a="1", b="2", c="3")
        self.put(self.other / "Game", **{"a": "1", "b.rpgsave": "played on"})
        out = self.move()
        self.assertEqual((out["moved"], self.loaded()), (0, {"a": "1", "b.rpgsave": "played on"}))

    def test_a_mac_where_the_game_was_only_opened(self):
        """Godot games write their settings, a log and a cache of the graphics when they are opened."""
        folder = "~/Library/Application Support/Godot/app_userdata/Night"
        opened = {"config__json": "{}"}, {"logs__godot.log": "log", "shader_cache__a__1.cache": "cache"}
        progress = {"config__json": "{volume}", "saves__slot1": "40 hours"}
        for number, first in enumerate(opened):
            for new_mac_first in (True, False):
                disk = self.tmp / f"sync {number} {new_mac_first}"
                macs = {name: self.tmp / f"{name} {number} {new_mac_first}" for name in ("new", "old")}
                self.play(folder, macs["old"], **progress)
                self.play(folder, macs["new"], **first)
                for mac in ("new", "old") if new_mac_first else ("old", "new"):
                    out = saves.move(folder, disk, "Night", macs[mac])
                for home in macs.values():
                    self.assertEqual(self.loaded(folder, home), {"config/json": "{volume}", "saves/slot1": "40 hours"})
                self.assertEqual(out["files"], 2)  # logs and caches don't count

    def test_the_same_saves_in_both_places(self):
        self.play(a="1", b="2")
        self.move()
        saves.reset(FOLDER, self.home)
        self.play(**{"logs__godot.log": "the game was opened"})
        out = self.move()
        self.assertEqual((out["moved"], out["other_saves"], self.loaded()), (0, None, {"a": "1", "b": "2"}))
        self.assertIn("The same ones were there already", out["message"])
        self.assertEqual(folders.kept(self.other / "Game"), [])

    def test_the_same_content_under_another_name(self):
        """The first of three places to save in, or the third?"""
        self.play(**{"file1.rpgsave": "1"})
        self.put(self.other / "Game", **{"file3.rpgsave": "1"})
        out = self.move()
        self.assertEqual((self.loaded(), Path(out["other_saves"]).name[:11]), ({"file3.rpgsave": "1"}, "Game (kept "))

    # ---- what the game deleted --------------------------------------------------------------------------------------
    def note(self, text):
        """In the save folder: a file that came with the game was deleted in it (engines/rpgmaker_rgss_saves.rb)."""
        self.play(**{folders.DELETED: text})

    def noted(self, folder=None):
        file = (folder or self.place) / folders.DELETED
        return file.read_text() if file.exists() else None

    def test_deleted_saves_stay_deleted(self):
        """The list of them goes wherever the saves go. It's no save itself."""
        script = Path(saves.__file__).with_name("engines") / "rpgmaker_rgss_saves.rb"
        self.assertIn(f'DELETED = "{folders.DELETED}"', script.read_text(encoding="utf-8"))
        self.play(**{"Saves__Save03": "mine"})
        self.note("1 Saves/Save01\n")
        out = self.move()
        self.assertEqual((out["moved"], out["files"], self.noted(self.other / "Game")), (1, 1, "1 Saves/Save01\n"))
        self.assertEqual(self.noted(Path(out["kept_aside"])), "1 Saves/Save01\n")
        self.note("1 Saves/Save01\n2 Saves/Save02\n")
        out = saves.reset(FOLDER, self.home)
        self.assertEqual((out["moved"], out["files"], self.noted()), (1, 1, "1 Saves/Save01\n2 Saves/Save02\n"))
        # both places have the same saves, but there none of the deleted ones was deleted yet
        self.note("2 Saves/Save02\n1 Saves/Save01\n3 Saves/Save04\n")
        self.move()
        self.assertEqual(self.noted(), "2 Saves/Save02\n1 Saves/Save01\n3 Saves/Save04\n")

    def test_deleted_saves_without_any_other(self):
        """The player deleted all that came with the game: that's all there is to take along."""
        self.note("1 Saves/Save01\n")
        out = self.move()
        self.assertEqual((out["moved"], out["files"], out["kept_aside"]), (0, 0, None))
        self.assertEqual(self.noted(), "1 Saves/Save01\n")
        self.assertEqual(out["message"], f"The game now keeps its saves in {self.other / 'Game'}.")
        saves.reset(FOLDER, self.home)
        self.assertEqual(self.noted(), "1 Saves/Save01\n")

    def test_deleted_saves_and_other_ones(self):
        """The list belongs to the saves that it lies beside. With older ones, what was deleted later is back."""
        self.play(Save03="mine")
        kept = Path(self.move()["kept_aside"])
        self.note("1 Saves/Save01\n")
        with_list = Path(saves.use(FOLDER, kept, self.home)["kept_aside"])
        self.assertEqual((self.noted(), self.loaded()), (None, {"Save03": "mine"}))
        saves.use(FOLDER, with_list, self.home)
        self.assertEqual((self.noted(), self.loaded()), ("1 Saves/Save01\n", {"Save03": "mine"}))
        self.assertIn("are the same", saves.use(FOLDER, with_list, self.home)["message"])
        # saves from another Mac are used: with their own list, not with that of the present ones
        self.put(self.tmp / "synced/Game", **{"Save05.rvdata2": "there"})
        self.move(self.tmp / "synced")
        self.assertEqual((self.noted(), self.loaded()), (None, {"Save05.rvdata2": "there"}))

    # ---- other saves ------------------------------------------------------------------------------------------------
    def test_going_on_with_other_saves(self):
        self.play(a="now")
        self.move()
        backup, game = self.tmp / "backup", self.tmp / "Windows game"
        self.put(backup, a="last week", sub__b="too")
        out = saves.use(FOLDER, backup, self.home)
        self.assertEqual((out["moved"], self.loaded()), (2, {"a": "last week", "sub/b": "too"}))
        self.assertEqual((Path(out["other_saves"]) / "a").read_text(), "now")
        self.assertEqual((out["location"], (backup / "a").read_text()), (str(self.other / "Game"), "last week"))
        self.assertIn("are the same as the present ones", saves.use(FOLDER, backup, self.home)["message"])
        # the Windows game, chosen itself or its folder with the saves: only the saves are taken
        self.put(game, **{"www__js__rpg_core.js": "Utils.RPGMAKER_VERSION = '1.6.1';", "www__index.html": "", "Game.exe": "MZ",
                          "www__data__System.json": "{}", "package.json": '{"main": "www/index.html"}',
                          "www__save__file1.rpgsave": "from Windows", "www__save__global.rpgsave": "x"})
        for chosen in (game, game / "www/save"):
            self.assertEqual(saves.use(FOLDER, chosen, self.home)["files"], 2, chosen)
            self.assertEqual(self.loaded(), {"file1.rpgsave": "from Windows", "global.rpgsave": "x"})
            saves.use(FOLDER, backup, self.home)

    def test_a_kept_folder_that_is_chosen(self):
        """Whoever chooses that wants the saves in it, and no folder in there."""
        self.play(a="1")
        self.move()
        self.play(a="2")
        for kept in folders.kept(self.place):
            out = self.move(kept)
            self.assertEqual((out["location"], self.loaded()), (str(self.other / "Game"), {"a": "1"}))
        self.assertEqual([p.name for p in kept.iterdir()], ["a"])

    def test_what_cant_be_used(self):
        self.play(a="now")
        self.move()
        (self.tmp / "empty/sub").mkdir(parents=True)
        self.put(self.tmp / "only opened", logs__x="", **{"logs__godot.log": "log"})
        (self.tmp / "only opened/logs/x").unlink()
        self.put(self.tmp / "program", **{"Setup.exe": "MZ", "a": "1"})
        self.put(self.tmp / "file", a="1")
        big = self.tmp / "big"
        big.mkdir()
        with open(big / "film", "wb") as film:
            film.truncate(3 << 30)  # takes no space
        before = self.everything()
        for source, why in (("", "Choose the folder"), (self.tmp / "empty", "There are no saves"),
                            (self.tmp / "only opened", "There are no saves"), (self.tmp / "missing", "isn't a folder"),
                            (self.tmp / "file/a", "isn't a folder"), (self.tmp / "program", "more than saves"),
                            (big, "more than saves"), (self.other, "present saves are in"),
                            (self.other / "Game", "present saves are in"), (self.place, "present saves are in")):
            with self.assertRaisesRegex(InputError, why, msg=str(source)):
                saves.use(FOLDER, source, self.home)
        self.assertEqual((self.everything(), self.loaded()), (before, {"a": "now"}))

    def test_the_folder_above_a_game(self):
        """The one that was unpacked: "check" and "convert" take it as well. Only the game's saves are wanted."""
        above, folder = self.tmp / "PC/Download", FOLDER.replace("Saves/Game", "Saves/Quest")
        test_rpgmaker_mv.mv_game(above / "v1/Quest 1.0", title="Quest", **{"www/save/global.rpgsave": "from Windows"})
        self.put(above, **{"read me.txt": "Hello"})
        game, backend = detect.identify(above)
        self.assertEqual(backend.saves(game).folder, folder)
        self.play(folder, **{"file1.rpgsave": "now", "file2.rpgsave": "now"})
        out = saves.use(folder, above, self.home)
        self.assertEqual(out["moved"], 2)
        self.assertEqual(self.loaded(folder), {"file1.rpgsave": "one", "global.rpgsave": "from Windows"})
        self.assertIn("/v1/Quest 1.0.", out["message"])
        # those of another game, or one of two versions, have to be chosen themselves
        self.assertRefused(above, FOLDER, "v1/Quest 1.0/www/save.")
        shutil.rmtree(above / "v1/Quest 1.0/www/save")
        test_rpgmaker_mv.mv_game(above / "v1/Quest 0.9", title="Quest")
        shutil.rmtree(above / "v1/Quest 0.9/www/save")
        for chosen in above, above / "v1/Quest 1.0":  # nobody is sent into a folder where there are none
            for wanted in folder, FOLDER:
                with self.assertRaisesRegex(InputError, f"^There are no saves in {re.escape(str(chosen))}.$"):
                    saves.use(wanted, chosen, self.home)
        self.put(above / "v1/Quest 0.9/www/save", **{"file1.rpgsave": "one"})
        self.assertRefused(above.parent, folder, "Download/v1/Quest 0.9/www/save.")
        # it was unpacked wrongly: another game's damage doesn't matter here
        self.put(above / "v1/Quest 0.9", **{f"x\\{name}": "" for name in "abc"})
        self.assertRefused(above, folder, "v1/Quest 0.9/www/save.")

    def test_saves_beside_a_game(self):
        """They are right in the chosen folder, and a copy of the game is in there, too: with saves, without, or another
        game. Those in the folder itself are meant, and nothing else gets into the save folder."""
        chosen, folder = self.tmp / "PC", FOLDER.replace("Saves/Game", "Saves/Quest")
        mine = {"file1.rpgsave": "mine", "file2.rpgsave": "mine"}
        test_rpgmaker_mv.mv_game(chosen / "Quest 1.0", title="Quest")
        self.put(chosen, **mine, **{"read me.txt": "Hello", "Save01.lsd": "another engine's"})
        out = saves.use(folder, chosen, self.home)
        self.assertEqual((out["moved"], self.loaded(folder)), (2, mine))
        self.assertIn(f"the 2 save files from {chosen}.", out["message"])
        (chosen / "Save01.lsd").unlink()
        shutil.rmtree(chosen / "Quest 1.0/www/save")
        for wanted in folder, FOLDER:
            self.play(wanted, **{"file1.rpgsave": "now", "file3.rpgsave": "now"})
            saves.use(wanted, chosen, self.home)
            self.assertEqual(self.loaded(wanted), mine)
        # the game in there has none, but a backup beside it does
        (chosen / "backup").mkdir()
        for name in mine:
            (chosen / name).rename(chosen / "backup" / name)
        self.assertRefused(chosen, folder, "backup.")
        # nobody knows how the saves of other engines are called: then it isn't said that there are none
        godot = FOLDER.replace("Game Transfer/Saves/Game", "Godot/app_userdata/Hero")
        self.put(chosen, **{"slot.dat": "1"})
        shutil.rmtree(chosen / "backup")
        with self.assertRaisesRegex(InputError, "has more than saves in it"):
            saves.use(godot, chosen, self.home)

    def assertRefused(self, source, folder, named):
        """Nothing changes, and the message names the folders to choose."""
        before = self.everything()
        with self.assertRaises(InputError) as refused:
            saves.use(folder, source, self.home)
        self.assertEqual(str(refused.exception).split("Choose the right one: ")[1:], [named])
        self.assertRegex(language.translate(str(refused.exception), "zh-Hans"),
                         f"^存档不在 {re.escape(str(source))} 里.*：{re.escape(named[:-1])}。$")
        self.assertEqual(self.everything(), before)

    def test_the_folder_above_some_backups(self):
        """Each has the files where the game looks for them, the folder around them hasn't."""
        disk = self.tmp / "USB"
        self.put(disk, **{"notes.txt": "x", "2026-11. first__file1.rpgsave": "old", "2026-12__file1.rpgsave": "new"})
        for present in {}, {"file1.rpgsave": "now"}, {"file9.rpgsave": "now"}:
            self.play(**present)
            self.assertRefused(disk, FOLDER, "2026-11. first, 2026-12.")
        saves.use(FOLDER, disk / "2026-12", self.home)
        self.assertEqual(self.loaded(), {"file1.rpgsave": "new"})
        # of any engine: what Godot writes by itself, or files called like the present ones
        godot = FOLDER.replace("Game Transfer/Saves/Game", "Godot/app_userdata/Hero")
        self.put(self.tmp / "logs", **{"May__slot.dat": "1", "May__logs__godot.log": "x", "June__slot.dat": "2"})
        self.assertRefused(self.tmp / "logs", godot, "May.")
        self.play(godot, **{"slot.dat": "now"})
        self.assertRefused(self.tmp / "logs", godot, "June, May.")

    def test_saves_that_are_always_in_a_folder(self):
        """Some games have one for every player, or "Saves". Then the folder around that is the right one."""
        one, two = {"Saves__Save01.rvdata2": "1"}, {"Saves__Save02.rvdata2": "2"}
        self.play(**one)
        backup = self.tmp / "old/backup"
        shutil.copytree(self.place, backup)
        self.move()
        self.play(**two)
        self.assertRefused(backup.parent, FOLDER, "backup.")
        self.assertEqual(saves.use(FOLDER, backup, self.home)["files"], 1)
        saves.reset(FOLDER, self.home)
        # nothing to compare with: one that gave way, one that was this game's folder
        for source in folders.kept(self.other / "Game")[0], self.other / "Game":
            shutil.rmtree(self.place)
            self.assertEqual(saves.use(FOLDER, source, self.home)["files"], 2 if source.name != "Game" else 1)

    def scripted_game(self, **files):
        """The folder of a VX Ace game: its scripts choose the names of its saves, and a folder for them."""
        game = self.tmp / "PC/Hero"
        self.put(game, **{"Game.ini": "[Game]\nTitle=Hero\nLibrary=System\\RGSS301.dll\nScripts=Data\\Scripts.rvdata2\n",
                          "Data/Scripts.rvdata2": "x"}, **files)
        (game / "Game.exe").write_bytes(fixtures.exe())
        self.assertEqual(detect.identify(game)[0].engine, "rpgmaker-ace")
        return game

    def test_names_that_scripts_choose(self):
        """The folder above two backups is refused, whatever such a game calls its saves (rpgmaker_rgss.SAVE_NAME)."""
        for number, name in enumerate(("存档01.rvdata2", "存檔1.rxdata", unicodedata.normalize("NFD", "セーブ1.rvdata"),
                                       "MySave.rvdata2", "Save1.sav", "game.save.dat", "autosave.save")):
            self.assertTrue(rpgmaker_rgss.SAVE_NAME.fullmatch(unicodedata.normalize("NFC", name)), name)
            disk = self.tmp / f"USB{number}"
            self.put(disk, **{f"2026-11__{name}": "old", f"2026-12__{name}": "new"})
            self.assertRefused(disk, FOLDER, "2026-11, 2026-12.")
            saves.use(FOLDER, disk / "2026-12", self.home)
            self.assertEqual(list(self.loaded().values()), ["new"])
            shutil.rmtree(self.place)
        # a Unity game may well have a folder for every player
        unity = FOLDER.replace("Game Transfer/Saves/Game", "com.maker.game")
        self.put(self.tmp / "backup", **{"Anna/save.dat": "1"})
        saves.use(unity, self.tmp / "backup", self.home)
        self.assertEqual(self.loaded(unity), {"Anna/save.dat": "1"})

    def test_a_folder_called_saves(self):
        """The game's scripts may look in "Saves". When its present saves don't tell, both can be right: what the user
        chooses is done, and the message says what else to try. That works, too."""
        backup = self.tmp / "backup"
        self.put(backup, **{"Saves/Save01.rvdata2": "1"})
        for chosen, there, hint in ((backup, "Saves/Save01.rvdata2", "choose the folder Saves in there instead"),
                                    (backup / "Saves", "Save01.rvdata2", "put the folder Saves into an empty one"),
                                    (backup, "Saves/Save01.rvdata2", "choose the folder Saves in there instead")):
            out = saves.use(FOLDER, chosen, self.home)
            self.assertEqual(self.loaded(), {there: "1"})
            self.assertIn(f"If the game doesn't find them, {hint}", out["message"])
            self.assertChinese(out["message"].replace("folder Saves", "folder X"))
            self.play(**{"volume.cfg": "3"})  # the game was opened, and found none
        # MV has no such folder: this one is its own "www/save"
        self.put(self.tmp / "USB", **{"save/file1.rpgsave": "1"})
        shutil.rmtree(self.place)
        self.assertRefused(self.tmp / "USB", FOLDER, "save.")

    def test_the_present_saves_tell_where_the_game_looks(self):
        backup = self.tmp / "backup"
        self.put(backup, **{"Saves/Save01.rvdata2": "1", "Hero/Save01.rvdata2": "2"})
        for chosen in backup, backup / "Saves":  # another slot than the present one
            shutil.rmtree(self.place, ignore_errors=True)
            self.play(**{"Saves/Save02.rvdata2": "now"})
            out = saves.use(FOLDER, chosen, self.home)
            self.assertEqual(self.loaded()["Saves/Save01.rvdata2"], "1")
            self.assertNotIn("If the game", out["message"])
        self.assertEqual(self.loaded(), {"Saves/Save01.rvdata2": "1"})
        self.assertIn("are the same", saves.use(FOLDER, backup / "Saves", self.home)["message"])
        shutil.rmtree(self.place)
        self.play(**{"Save02.rvdata2": "now"})
        self.assertRefused(backup, FOLDER, "Hero, Saves.")
        self.assertNotIn("If the game", saves.use(FOLDER, backup / "Saves", self.home)["message"])
        self.assertEqual(self.loaded(), {"Save01.rvdata2": "1"})

    def test_a_windows_game_with_a_folder_called_saves(self):
        """There it is certain where the game looks."""
        game = self.scripted_game(**{"Saves/Save01.rvdata2": "windows"})
        folder = FOLDER.replace("Saves/Game", "Saves/Hero")
        for chosen in game, game / "Saves", game.parent / "Hero":
            out = saves.use(folder, chosen, self.home)
            self.assertEqual(self.loaded(folder), {"Saves/Save01.rvdata2": "windows"})
            self.assertNotIn("If the game", out["message"])
            shutil.rmtree(saves.expand(folder, self.home))
        self.put(game, **{"Save02.rvdata2": "beside the program"})  # then "Saves" is something of the user's
        saves.use(folder, game, self.home)
        self.assertEqual(self.loaded(folder), {"Save02.rvdata2": "beside the program"})

    def test_a_folder_with_the_games_name_that_isnt_known(self):
        """Saves that somebody copied there, or something else? It isn't used, but the user hears of it. A game is no
        question."""
        self.put(self.other / "Game", **{"slot.dat": "copied by hand"})
        out = self.move()
        self.assertEqual((out["location"], out["other_saves"]), (str(self.other / "Game (2)"), str(self.other / "Game")))
        self.assertIn("They aren't used", out["message"])
        saves.use(FOLDER, out["other_saves"], self.home)
        self.assertEqual(self.loaded(), {"slot.dat": "copied by hand"})
        self.put(self.tmp / "x/Game", **{"Game.exe": "MZ"})
        self.assertEqual(self.move(self.tmp / "x")["other_saves"], None)

    def test_saves_in_the_chosen_folder_itself(self):
        """The folder "save" of a Windows game, copied to this Mac: the game gets its own folder in it, but the user
        hears that there are saves."""
        chosen = self.tmp / "save"
        self.put(chosen, **{"file1.rpgsave": "from Windows"})
        out = self.move(chosen)
        self.assertEqual((out["location"], out["files"], out["other_saves"]), (str(chosen / "Game"), 0, str(chosen)))
        self.assertIn("They aren't used", out["message"])
        self.move(self.other)
        saves.use(FOLDER, chosen, self.home)
        self.assertEqual(self.loaded(), {"file1.rpgsave": "from Windows"})

    # ---- the list ---------------------------------------------------------------------------------------------------
    def test_the_game_is_found_under_any_name(self):
        self.play(a="1")
        saves.move(FOLDER, self.other, "Game", self.home)
        another = self.tmp / "another Mac"
        for chosen in (self.other, self.other / "Game", self.other / "Game/sub"):
            out = saves.move(FOLDER, chosen, "Game v1.1", another)  # the app has another name there
            self.assertEqual((out["location"], self.loaded(home=another)), (str(self.other / "Game"), {"a": "1"}), chosen)
            shutil.rmtree(another)

    def test_a_folder_that_got_another_name(self):
        self.play(**{"file1.rpgsave": "1"})
        self.move()
        (self.other / "Game").rename(self.other / "My game")
        self.put(self.other / "Documents", **{"letter.txt": "x"})
        for wrong in (self.other, self.other / "Documents", self.tmp / "elsewhere"):
            with self.assertRaisesRegex(InputError, "isn't there any more. Move it back"):
                self.move(wrong)
        for _ in range(2):
            out = self.move(self.other / "My game")
            self.assertEqual((out["location"], self.loaded()), (str(self.other / "My game"), {"file1.rpgsave": "1"}))
            self.assertEqual(out["other_saves"], None)
            (self.other / saves.OWNERS).write_text(json.dumps({"game": FOLDER}))  # as it was before
            saves.reset(FOLDER, self.home)  # now only the list tells that a folder is missing
        self.move(self.other / "My game")
        shutil.move(self.other / "My game", self.tmp / "moved/My game")
        self.assertEqual(self.move(self.tmp / "moved")["location"], str(self.tmp / "moved/My game"))

    def test_a_lost_folder_with_files_that_say_nothing(self):
        """Its name is all that tells whose it is."""
        self.play(**{"slot.dat": "1"})
        self.move()
        (self.tmp / "moved").mkdir()
        shutil.move(self.other / "Game", self.tmp / "moved/Game")
        self.put(self.tmp / "moved/Other", **{"slot.dat": "x"})
        self.assertEqual(self.move(self.tmp / "moved")["location"], str(self.tmp / "moved/Game"))
        self.assertEqual(self.loaded(), {"slot.dat": "1"})

    def test_two_folders_for_this_game_in_the_list(self):
        """The ones with saves come first, then the one with the game's name."""
        (self.other / "A").mkdir()
        self.put(self.other / "B", a="1")
        (self.other / saves.OWNERS).write_text(json.dumps({name: FOLDER for name in ("A", "B", "Game")}))
        self.assertEqual(self.move()["location"], str(self.other / "B"))
        saves.reset(FOLDER, self.home)
        self.put(self.other / "Game", a="2")
        self.assertEqual(self.move()["location"], str(self.other / "Game"))

    def test_the_list_from_a_disk_that_writes_names_differently(self):
        one, two = "~/Library/Application Support/Game Transfer/Saves/ガイア", "ガイア"
        self.play(one, a="1")
        saves.move(one, self.other, two, self.home)
        listed = self.other / saves.OWNERS
        listed.write_text(unicodedata.normalize("NFD", listed.read_text(encoding="utf-8")), encoding="utf-8")
        out = saves.move(one, self.other, two, self.tmp / "another Mac")
        self.assertEqual((unicodedata.normalize("NFC", out["location"]), out["files"]), (str(self.other / two), 1))

    def test_a_damaged_list(self):
        self.play(a="1")
        self.move()
        for text in ("[1]", "{", '{"game": 5, "x": null}'):
            (self.other / saves.OWNERS).write_text(text)
            self.assertIn("already", self.move()["message"])
            self.assertEqual(self.move(self.other, FOLDER + " 2")["location"], str(self.other / "Game (2)"))
            saves.reset(FOLDER + " 2", self.home)
            shutil.rmtree(self.other / "Game (2)")

    def test_no_game_inside_another_games_folder(self):
        """Even while that one is empty. Its folder would go away together with the other game's older saves."""
        second = FOLDER.replace("/Game", "/Winter")
        self.assertEqual(self.move()["files"], 0)
        out = saves.move(second, self.other / "Game", "Winter", self.home)
        self.assertEqual(out["location"], str(self.other / "Winter"))
        # an older version did that: such a folder is left alone
        shutil.rmtree(self.other)
        self.put(self.other / "Game", **{saves.OWNERS: json.dumps({"winter": second})})
        (self.other / "Game/Winter").mkdir()
        self.put(self.other, **{saves.OWNERS: json.dumps({"game": FOLDER})})
        shutil.rmtree(self.home)
        self.play(a="1")
        for chosen in (self.other, self.other / "Game"):
            self.assertEqual(self.move(chosen)["location"], str(self.other / "Game (2)"))
        self.assertTrue((self.other / "Game/Winter").is_dir())

    # ---- places that aren't good ------------------------------------------------------------------------------------
    def test_a_windows_games_folder(self):
        """Also of an app, which doesn't know where its Windows game is. One .exe among other files is no such folder."""
        game, downloads = self.tmp / "Quest", self.tmp / "Downloads"
        self.put(game, **{"RPG_RT.exe": "MZ", "RPG_RT.ldb": "x", "RPG_RT.lmt": "x", "Save01.lsd": "x", "Music__a.mid": "x"})
        self.put(downloads, **{"Setup.exe": "MZ", "letter.txt": "x"})
        godot = self.tmp / "Night"
        godot.mkdir()
        (godot / "Night.exe").write_bytes(fixtures.exe())
        (godot / "Night.pck").write_bytes(test_godot.pack(test_godot.game()))
        links = self.tmp / "links"  # what counts is where they lead, not what they are called
        links.mkdir()
        for name, place in (("Downloads", godot), ("Music", game / "Music"), ("Mine", downloads)):
            (links / name).symlink_to(place)
        before = self.everything()
        for chosen in (game, game / "Music", game / "Music/new", godot, links / "Downloads", links / "Music"):
            with self.assertRaisesRegex(InputError, "outside the game's folder"):
                self.move(chosen)
        self.assertEqual(self.everything(), before)
        for name in ("Night.exe", "Night.pck"):
            (godot / name).rename(downloads / name)
        self.assertEqual(self.move(downloads)["location"], str(downloads / "Game"))
        self.assertEqual(self.move(downloads / "Saves")["location"], str(downloads / "Saves/Game"))
        self.assertEqual(self.move(links / "Mine/More")["location"], str(links / "Mine/More/Game"))

    def test_the_present_folder(self):
        self.play(a="1")
        self.move()
        (self.other / "Game/sub").mkdir()
        for list_there in (True, False):
            for chosen in (self.other, self.other / "Game", self.other / "Game/sub", self.place / "sub"):
                self.assertIn("already are in", self.move(chosen)["message"], chosen)
            (self.other / saves.OWNERS).unlink(missing_ok=True)

    def test_two_dots(self):
        self.play(a="1")
        (self.tmp / "deep/er").mkdir(parents=True)
        (self.tmp / "way").symlink_to("deep/er")
        out = self.move(f"{self.tmp}/way/../saves")  # behind the link that is in "deep"
        self.assertEqual(out["location"], str(self.tmp / "deep/saves/Game"))

    def test_a_disk_that_isnt_connected(self):
        """macOS itself only says "Permission denied": nobody else may make a folder beside the disks."""
        disks, link = self.tmp / "Volumes", self.tmp / "link"
        (disks / "USB").mkdir(parents=True)
        disks.chmod(0o555)
        self.addCleanup(disks.chmod, 0o755)
        link.symlink_to(disks / "Disk No. 1/Saves")
        with mock.patch("gametransfer.model.DISKS", disks):
            for chosen in disks / "Disk No. 1/Saves", link:
                for action in self.move, lambda folder: saves.use(FOLDER, folder, self.home):
                    with self.assertRaises(InputError) as refused:
                        action(chosen)
                    where, text = f"{chosen}/Game" if action == self.move else str(chosen), str(refused.exception)
                    self.assertEqual(text, f"{where} can't be reached now: there is no disk called Disk No. 1. Connect "
                                           "it, or check its name.")
                    self.assertEqual(language.translate(text, "zh-Hans"),
                                     f"现在访问不到 {where}：没有名为“Disk No. 1”的磁盘。请接上它，或检查名字有没有写对。")
            with self.assertRaisesRegex(InputError, "isn't a folder that can be read"):
                saves.use(FOLDER, disks / "USB/missing", self.home)
            with self.assertRaisesRegex(InputError, "can't be kept in .*Permission denied"):
                (disks / "USB").chmod(0o555)
                self.addCleanup((disks / "USB").chmod, 0o755)
                self.move(disks / "USB")

    def test_folders_that_macos_doesnt_open(self):
        self.play(a="1", sub__b="2")
        self.move()
        for closed in (self.other / "Game", self.other / "Game/sub"):
            closed.chmod(0)
            self.addCleanup(lambda closed=closed: os.path.lexists(closed) and closed.chmod(0o755))
            if os.access(closed, os.R_OK):
                self.skipTest("this disk knows no permissions")
            before = self.everything()
            if closed.name == "Game":
                now = saves.look(FOLDER, self.home)
                self.assertEqual((now["reachable"], now["readable"], now["files"]), (True, False, 0))
                self.assertIn("macOS doesn't allow access to", now["problem"])
                self.put(self.tmp / "windows", a="x")
                seeds = SaveSpec(FOLDER, seed=[self.tmp / "windows/a"])
                self.assertEqual(saves.seed(seeds, self.home), 0)
                (self.tmp / "windows/a").unlink()
            for work in (lambda: self.move(self.tmp / "third"), lambda: saves.reset(FOLDER, self.home),
                         lambda: saves.move(FOLDER, self.other, "Game", self.tmp / "another Mac"),
                         lambda: saves.use(FOLDER, self.other / "Game", self.tmp / "another Mac")):
                with self.assertRaisesRegex(TransferError, "Permission denied|macOS doesn't allow access"):
                    work()
            self.assertEqual(self.everything(), before)
            closed.chmod(0o755)
        self.assertEqual(self.loaded(), {"a": "1", "sub/b": "2"})

    def test_saves_that_are_still_in_icloud(self):
        """Before macOS 14 such a file has another name, and a game would think that there are no saves."""
        self.put(self.other / "Game", **{".file1.rpgsave.icloud": "bplist"})
        with self.assertRaisesRegex(TransferError, "file1.rpgsave is still in iCloud"):
            self.move()
        self.assertFalse(self.place.is_symlink())

    # ---- the game is open -------------------------------------------------------------------------------------------
    def test_an_open_game(self):
        def app(name, folder):
            path = self.tmp / name
            (path / "Contents").mkdir(parents=True)
            (path / "Contents/Info.plist").write_bytes(plistlib.dumps({"GameTransferSaves": folder}))
            return path
        mine, copy, other = app("Mine.app", FOLDER), app("else/Game.app", FOLDER), app("x/Game.app", FOLDER + " 2")
        self.assertIn(os.path.realpath("/bin/sleep"), self.running(["/bin/sleep", "20"]))
        for running, target, refused in ((mine, mine, True), (copy, None, True), (other, None, False), (mine, copy, False)):
            with mock.patch("gametransfer.saves._programs", lambda: ["/sbin/launchd", f"{running}/Contents/MacOS/x"]):
                if refused:
                    with self.assertRaisesRegex(InputError, f"^{running.name} is open"):
                        saves.refuse_when_open(FOLDER, "Game", target)
                else:
                    saves.refuse_when_open(FOLDER, "Game", target)

    def test_a_game_that_is_played_without_an_app(self):
        with mock.patch.dict(os.environ, {"HOME": str(self.home)}):
            saves.refuse_when_open(FOLDER, "Game")
            for _ in range(2):
                with saves.playing(FOLDER), saves.playing(FOLDER):  # twice at the same time is no problem
                    saves.refuse_when_open(FOLDER + " 2", "Game")
                    with self.assertRaisesRegex(InputError, "The game is open"):
                        saves.refuse_when_open(FOLDER, "Game")
                saves.refuse_when_open(FOLDER, "Game")

    def running(self, argv):
        proc = subprocess.Popen(argv)
        try:
            return saves._programs()
        finally:
            proc.kill()
            proc.wait()

    def test_the_game_saves_while_its_saves_move(self):
        self.play(a="1", b="2")
        for change in (self.move, lambda: saves.reset(FOLDER, self.home), lambda: saves.use(FOLDER, self.tmp / "x", self.home)):
            self.put(self.tmp / "x", c="3")

            def slow(*args, real=folders.copy):
                done = real(*args)
                self.play(a="newer")
                return done
            before = self.loaded()
            with mock.patch("gametransfer.folders.copy", slow), self.assertRaisesRegex(TransferError, "Something changed"):
                change()
            self.assertEqual(self.loaded(), dict(before, a="newer"))
            self.play(a="1")
            self.move()

    # ---- stopped at any moment --------------------------------------------------------------------------------------
    def test_stopped_at_any_moment(self):
        """Whatever is stopped when: the game finds all its saves, nothing is lost, and the next try works."""
        new, one, two = {"a": "chapter 9", "sub/b": "2"}, self.tmp / "one", self.tmp / "two"

        def ready(start):
            for path in (self.home, one, two):
                shutil.rmtree(path, ignore_errors=True)
                path.mkdir()
            self.play(a="chapter 1", sub__b="2")
            for step in start:
                step()
            self.play(a="chapter 9")
        there, back = lambda: saves.move(FOLDER, one, "Game", self.home), lambda: saves.reset(FOLDER, self.home)
        for name, start, action in (
                ("to a folder", [], there), ("on to the next", [there], lambda: saves.move(FOLDER, two, "Game", self.home)),
                ("back", [there], back), ("to a folder with an older copy", [there, back], there),
                ("other saves", [], lambda: saves.use(FOLDER, self.other, self.home))):
            self.put(self.other, **{"a": "other", "sub__b": "ones"})
            ready(start)
            action()
            done = self.loaded(), saves.look(FOLDER, self.home)["location"]
            for how in ("killed", "cancelled"):
                for step in itertools.count(1):
                    ready(start)
                    if not fixtures.stopped(action, step, how == "killed"):
                        break
                    where = f"{name}, {how} at change {step}"
                    self.assertLessEqual({"chapter 9", "2"}, set(self.all_texts()), where)
                    if not os.path.lexists(self.place) and how == "killed" and not self.one_step:
                        continue  # such a disk can't put a folder in the place of a link without a moment in between
                    self.assertIn(self.loaded(), (new, done[0]), where)
                    if how == "cancelled":
                        self.assertEqual([str(p) for p in self.all_files() if p.name.startswith(".Game.")], [], where)
                    if saves.look(FOLDER, self.home)["location"] != done[1] or self.loaded() != done[0]:
                        action()
                    self.assertEqual((self.loaded(), saves.look(FOLDER, self.home)["location"]), done, where)
                self.assertGreater(step, 8, name)

    one_step = True

    # ---- saves of the Windows game, commands ---------------------------------------------------------------------------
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

    def windows_game(self, *names):
        """(the folder of a game with these saves, the SaveSpec that belongs to it)"""
        game = self.tmp / "PC/Tom's Game"
        test_rpgmaker_mv.mv_game(game)
        shutil.rmtree(game / "www/save")
        self.put(game / "www/save", **dict.fromkeys(names, "windows"))
        return game, SaveSpec(FOLDER, seed=[game / "www/save" / name for name in names])

    def test_seeds_beside_settings(self):
        """The game was only tried before. What it wrote then stays, and it goes on from the saves from Windows."""
        game, spec = self.windows_game("file1.rpgsave", "global.rpgsave")
        settings = {"volume.cfg": "3", "keybindings.mkxp3": "x", "config.rpgsave": "y", "Windows/AppData/a.INI": "z"}
        self.play(**settings)
        self.note("1 Saves/Save01\n")
        self.assertEqual((saves.left_out(spec, game, self.home), saves.seed(spec, self.home)), ({}, 2))
        self.assertEqual(self.loaded(), dict(settings, **{"file1.rpgsave": "windows", "global.rpgsave": "windows"}))
        self.assertEqual((self.noted(), folders.kept(self.place)), ("1 Saves/Save01\n", []))
        # nothing to say later, when the game has gone on from them
        self.play(**{"file1.rpgsave": "played on", "file2.rpgsave": "new"})
        self.assertEqual((saves.seed(spec, self.home), saves.left_out(spec, game, self.home)), (0, {}))

    def test_seeds_that_arent_used(self):
        """There are saves, or files that may be some, or one of the names is taken. Nothing changes, but the user hears
        of it and gets the command for using them."""
        game, spec = self.windows_game("file1.rpgsave", "config.rpgsave")
        for name in "file2.rpgsave", "slot.dat", "config.rpgsave":
            shutil.rmtree(self.place, ignore_errors=True)
            self.play(**{name: "mine"})
            self.assertEqual((saves.seed(spec, self.home), self.loaded()), (0, {name: "mine"}))
            left = saves.left_out(spec, game, self.home)
            self.assertEqual(left["other_saves"], str(game))
            self.assertEqual(left["message"], "The saves of the Windows game (2 save files) aren't used, because the "
                                              "save folder has files already.")
            self.assertChinese(left["message"])
            way = saves.instead(left, saves.look(FOLDER, self.home), game / "Game.exe")
            command = way.split(f"instead of those in {self.place}: ")[1]
            self.assertEqual(shlex.split(command)[1:], ["saves", str(game / "Game.exe"), "--use", str(game)])
            self.assertEqual(language.translate(way, "zh-Hans"),
                             f"如果想改用 Windows 版游戏里的存档，而不是 {self.place} 里的：{command}")
            with mock.patch.object(saves, "launcher", lambda: None):  # the standalone app has no command line
                way = saves.instead(left, saves.look(FOLDER, self.home), game / "Game.exe")
            self.assertIn(f"{self.place}, choose Import Saves in the app and then the folder {game}.", way)
            self.assertRegex(language.translate(way, "zh-Hans"), f"“导入存档”，再选择文件夹 {re.escape(str(game))}。$")
        saves.use(FOLDER, left["other_saves"], self.home)
        self.assertEqual(self.loaded(), {"file1.rpgsave": "windows", "config.rpgsave": "windows"})
        self.play(**{"file1.rpgsave": "played on"})
        self.assertEqual(saves.left_out(spec, game, self.home), {})
        # somebody played on in Windows, too, and copied that here
        self.put(game / "www/save", **{"file1.rpgsave": "later"})
        self.assertEqual((saves.seed(spec, self.home), saves.left_out(spec, game, self.home)), (0, left))

    def test_a_power_cut_while_seeds_get_there(self):
        """Beside settings they get there one by one. The next time brings the rest."""
        texts, came, partly = {"volume.cfg": "3"}, True, 0
        for step in itertools.count(1):
            shutil.rmtree(self.home)
            game, spec = self.windows_game("file1.rpgsave", "file2.rpgsave", "global.rpgsave")
            texts.update({path.name: "windows" for path in spec.seed})
            self.play(**{"volume.cfg": "3"})
            came = fixtures.stopped(lambda: saves.seed(spec, self.home), step, killed=True)
            partly += 1 < len(self.loaded()) < 4
            self.assertEqual(saves.left_out(spec, game, self.home), {}, step)
            saves.seed(spec, self.home)
            self.assertEqual(self.loaded(), texts, step)
            if not came:
                break
        self.assertGreater(partly, 1)
        # but what the player deletes later stays deleted, and nothing is mixed with saves of the Mac game
        (self.place / "file2.rpgsave").unlink()
        self.assertEqual((saves.seed(spec, self.home), saves.left_out(spec, game, self.home)), (0, {}))
        shutil.rmtree(self.home)
        for name, text in ("file1.rpgsave", "mine"), ("file9.rpgsave", "windows"):
            shutil.rmtree(self.place, ignore_errors=True)
            self.play(**{"file2.rpgsave": "windows", name: text})
            self.assertEqual((saves.seed(spec, self.home), len(self.loaded())), (0, 2))

    def test_seeds_that_are_there_already(self):
        """Somebody copied them there by hand, or an older version of this program did."""
        game, spec = self.windows_game("file1.rpgsave")
        self.play(**{"file1.rpgsave": "windows", "file2.rpgsave": "new"})
        self.assertEqual((saves.left_out(spec, game, self.home), saves.seed(spec, self.home)), ({}, 0))
        self.play(**{"file1.rpgsave": "played on"})
        self.assertEqual(saves.left_out(spec, game, self.home), {})

    def test_seeds_that_cant_be_read(self):
        game, spec = self.windows_game("file1.rpgsave")
        self.play(**{"file1.rpgsave": "mine"})
        spec.seed[0].chmod(0)
        self.addCleanup(spec.seed[0].chmod, 0o644)
        self.assertEqual((saves.seed(spec, self.home), self.loaded()), (0, {"file1.rpgsave": "mine"}))
        self.assertEqual(saves.left_out(spec, game, self.home)["other_saves"], str(game))
        with self.assertRaisesRegex(TransferError, "couldn't be copied: Permission denied"):
            saves.use(FOLDER, game, self.home)
        self.assertEqual(self.loaded(), {"file1.rpgsave": "mine"})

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

    def assertChinese(self, text):
        chinese = language.translate(text, "zh-Hans")
        left = re.sub(r"(~|/)[\w ./~(),-]*", "", chinese.replace(str(self.tmp), ""), flags=re.ASCII)
        self.assertNotRegex(re.sub("Mac|iCloud|Windows", "", left), r"[A-Za-z]{2,}", text + " -> " + chinese)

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
            self.assertChinese(text)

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

    def main(self, *args):
        """The program, in this process: (exit code, its answer)."""
        out = io.TextIOWrapper(io.BytesIO(), encoding="utf-8")
        with mock.patch.dict(os.environ, {"HOME": str(self.home)}), mock.patch.object(sys, "stdout", out), \
                mock.patch.object(cancel, "on_signals"):
            code = saves.main([*map(str, args), "--json"])
        out.flush()
        return code, json.loads(out.buffer.getvalue().decode("utf-8"))

    def test_the_program(self):
        app = self.tmp / "Mine.app"
        (app / "Contents").mkdir(parents=True)
        (app / "Contents/Info.plist").write_bytes(plistlib.dumps({"GameTransferSaves": FOLDER}))
        self.play(a="1")
        self.put(self.tmp / "backup", a="2")
        changes = (["--move-to", self.other], ["--use", self.tmp / "backup"], ["--default"])
        with mock.patch.dict(os.environ, {"HOME": str(self.home)}), saves.playing(FOLDER):
            self.assertEqual(self.main(app)[0], 0)
            for change in changes:
                code, said = self.main(app, *change)
                self.assertEqual((code, said), (2, {"ok": False, "error": "The game is open. Close it first, so that "
                                                                         "nothing it saves gets lost."}))
        self.assertEqual(self.loaded(), {"a": "1"})
        for change, where, found in zip(changes, (self.other / "Mine", self.other / "Mine", self.place), "122"):
            code, said = self.main(app, *change)
            self.assertEqual((code, said["location"], self.loaded()), (0, str(where), {"a": found}), said)
        with mock.patch.object(saves, "move", side_effect=KeyboardInterrupt):
            code, said = self.main(app, "--move-to", self.other)
        self.assertEqual((code, said["error"][:49]), (2, "Stopped. The game's save folder is ~/Library/Appl"), said)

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


class OtherDisksTests(SavesTests):
    """The same on disks that can't let two folders change their names in one step (HFS+, exFAT, servers)."""
    one_step = False

    def setUp(self):
        super().setUp()
        patch = mock.patch("gametransfer.folders._swap", lambda one, two: False)
        patch.start()
        self.addCleanup(patch.stop)


if __name__ == "__main__":
    unittest.main()
