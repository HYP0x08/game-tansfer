"""A Godot game that writes beside its program, played without converting it. The engine is a shell script. Whatever it
does, the user's folder stays as it was, and the next start finds what the game has written."""
import hashlib
import itertools
import json
import os
import shutil
from pathlib import Path
from unittest import mock

import fixtures
import test_godot
from gametransfer import beside, detect, language, run
from gametransfer.engines import godot
from test_godot import embedded, game, pack
from test_pipeline import scripts_through_sh

KEPT = "home/Library/Application Support/Game Transfer/Beside the program"


class PlayTests(test_godot.Files):
    def setUp(self):
        super().setUp()
        self.game, self.place, self.events = self.temp / "Hero", self.temp / KEPT / "Small game", []
        for name, data in (("Hero.exe", embedded(game())), ("settings.cfg", b"volume=10"), ("saves/1.sav", b"level 1"),
                           ("more.pck", pack({"a.txt": b"x"}))):
            self.file(f"Hero/{name}", data)
        through = scripts_through_sh()
        through.start()
        self.addCleanup(through.stop)
        before = self.contents(self.game)
        self.addCleanup(lambda: self.assertEqual(self.contents(self.game), before, "the user's own files"))

    def contents(self, folder):
        return {path.relative_to(folder).as_posix(): (path.read_bytes(), path.stat().st_mtime_ns)
                for path in folder.rglob("*") if path.is_file()}

    def kept(self):
        return {name: data.decode() for name, (data, _time) in self.contents(self.place).items()}

    def engine(self, body):
        """here: the folder of the program."""
        script = f'#!/bin/sh\nhere="${{0%/*}}"\n{body}\n'.encode()
        self.file("data/runtimes/godot/4.6.1-stable/godot", script)
        self.file("data/runtimes/godot/4.6.1-stable/icon.icns", b"icns")
        self.file("data/runtimes/godot/4.6.1-stable/runtime.json", json.dumps(
            {"size": len(script), "sha256": hashlib.sha256(script).hexdigest()}).encode())

    def play(self, body, folder=None):
        """What the game writes, and the warnings."""
        self.engine(body)
        self.events.clear()
        code, lines, _seconds = run.play(folder or self.game, config={}, emit=self.events.append, limit=20)
        self.assertEqual(code, 0, lines)
        return " ".join(" ".join(lines).split()), [event["message"] for event in self.events if event["event"] == "warning"]

    def test_what_a_game_can_do_beside_its_program(self):
        """Each at two starts: the second one has to find what the first one did."""
        for what, act, first, second, kept in (
                ("nothing", 'cat "$here/settings.cfg"', "volume=10", "volume=10", None),
                ("reads and makes something for a moment", 'echo 1 > "$here/x"; rm "$here/x"', "", "", None),
                ("overwrites", 'cat "$here/settings.cfg"; echo volume=3 > "$here/settings.cfg"', "volume=10", "volume=3",
                 ["settings.cfg"]),
                ("overwrites in one step", 'cat "$here/settings.cfg"; echo volume=3 > "$here/new"; '
                 'mv -f "$here/new" "$here/settings.cfg"', "volume=10", "volume=3", ["settings.cfg"]),
                ("goes on", 'cat "$here/saves/1.sav"; echo level 9 > "$here/saves/1.sav"', "level 1", "level 9",
                 ["saves/1.sav"]),
                ("adds", 'ls "$here/saves"; echo 2 > "$here/saves/2.sav"', "1.sav", "1.sav 2.sav", ["saves/2.sav"]),
                ("deletes in a folder", 'ls "$here/saves"; rm -f "$here/saves/1.sav"', "1.sav", "", ["saves/1.sav"]),
                ("deletes", 'ls "$here" | grep cfg; rm -f "$here/settings.cfg"', "settings.cfg", "", ["settings.cfg"]),
                ("deletes a folder", 'cat "$here"/saves/* || true; rm -rf "$here/saves" "$here/../Resources/saves"',
                 "level 1", r"cat: .*No such file or directory", ["saves/1.sav"]),
                ("deletes the link to a folder", 'cat "$here"/saves/* || true; rm -f "$here/saves"; mkdir "$here/saves"; '
                 'echo 2 > "$here/saves/2.sav"', "level 1", "2", ["saves/1.sav, saves/2.sav"]),
                ("makes a file", 'cat "$here/save.dat" || true; echo level 9 > "$here/save.dat"',
                 r"cat: .*No such file or directory", "level 9", ["save.dat"]),
                ("makes a folder", 'cat "$here/maps/a/1" || true; mkdir -p "$here/maps/a"; echo a > "$here/maps/a/1"',
                 r"cat: .*No such file or directory", "a", ["maps/a/1"]),
                ("works in the folder of its program", "cat own.cfg || true; echo 1 > own.cfg",
                 r"cat: .*No such file or directory", "1", ["own.cfg"]),
                ("works in Resources", 'cd "$here/../Resources"; cat own.cfg || true; echo 1 > own.cfg',
                 r"cat: .*No such file or directory", "1", ["own.cfg"]),
                ("writes to its packs", 'echo x > "$here/../Resources/Hero.pck"; echo x >> "$here/more.pck"', "", "",
                 ["more.pck"])):
            shutil.rmtree(self.place, ignore_errors=True)
            with self.subTest(what):
                (one, said), (two, _said) = self.play(act), self.play(act)
                self.assertRegex(one, f"^{first}$")
                self.assertRegex(two, f"^{second}$")
                self.assertEqual(len(said), 1 if kept else 0)
                self.assertEqual(self.place.is_dir(), bool(kept))
                for name in kept or ():
                    self.assertIn(f"beside its program: {name}. Your own copy of the game stays as it was. The changes are "
                                  "kept in ~/Library/Application Support/Game Transfer/Beside the program/Small game,",
                                  said[0])
        self.assertRegex(language.translate(said[0], "zh-Hans"), "^游戏在它的程序旁边.*：more.pck。.*/Small game.*。$")

    def test_a_start_that_changes_nothing_says_nothing(self):
        self.play('echo volume=3 > "$here/settings.cfg"; rm "$here/saves/1.sav"')
        before = self.contents(self.place)
        self.assertEqual(self.play('cat "$here/settings.cfg"; ls "$here/saves"'), ("volume=3", []))
        self.assertEqual(self.contents(self.place), before)
        self.play('echo back > "$here/saves/1.sav"')  # deleted once, and now there again
        self.assertEqual(self.play('cat "$here/saves/1.sav"'), ("back", []))

    def test_a_file_where_a_folder_was(self):
        """And the other way round: by the game itself, or because its next version brings the other one. The game's own
        files give way, and it can be played."""
        both = '"$here/data" "$here/../Resources/data"'
        for what, first, then, brings, wanted in (
                ("a file for a folder of the game", f'rm -rf {both}; echo x > "$here/data"', "", None, "x"),
                ("a folder for a file of the game", f'rm -f {both}; mkdir "$here/data"; echo x > "$here/data/1"', "",
                 None, "x"),
                ("a file for a folder it has made", 'mkdir -p "$here/data/a"; echo 1 > "$here/data/a/1"',
                 f'rm -rf {both}; echo x > "$here/data"', None, "x"),
                ("a folder for a file it has made", 'echo 1 > "$here/data"',
                 f'rm -f {both}; mkdir -p "$here/data/a"; echo x > "$here/data/a/1"', None, "x"),
                ("a folder in the next version", 'echo x > "$here/data"', "", "data/a.txt", "x"),
                ("a file in the next version", 'mkdir -p "$here/data/a"; echo x > "$here/data/a/1"', "", "data", "x")):
            shutil.rmtree(self.place, ignore_errors=True)
            folder = self.temp / what / "Hero"
            self.file(f"{what}/Hero/Hero.exe", embedded(game()))
            if "of the game" in what:
                self.file(f"{what}/Hero/" + ("data/b/a.txt" if "for a folder" in what else "data"), b"old")
            with self.subTest(what):
                self.assertEqual(len(self.play(first, folder)[1]), 1)
                if brings:
                    self.file(f"{what}/Hero/{brings}", b"new")
                self.play(then, folder)
                for _start in range(2):
                    self.assertEqual(self.play('cat $(find "$here/../Resources/data" -type f)', folder), (wanted, []))

    def test_saves_in_a_folder_with_another_name(self):
        """Nothing else there is taken along, but the checklist says that playing keeps the saves. Later the user does
        what it says about the folder's name, and the game goes on."""
        self.file("Garden/Hero.exe", embedded(game()))
        self.file("Garden/diary.docx", b"")
        self.file("Garden/saves/1.sav", b"level 1")
        (self.temp / "Garden/saves/lock").symlink_to("/nowhere/x")
        found = detect.identify(self.temp / "Garden")[0]
        self.assertEqual(found.facts["left_out"], ["diary.docx", "saves"])
        self.assertTrue(any("its saves stay" in need.summary for need in godot.needs(found, {})))
        act = 'ls "$here" | grep diary; cat "$here/saves/1.sav"; echo level 9 > "$here/saves/1.sav"'
        self.assertEqual([self.play(act, self.temp / "Garden")[0] for _ in range(2)], ["level 1", "level 9"])
        new = self.temp / "new" / found.facts["own_name"]
        shutil.copytree(self.temp / "Garden", new, symlinks=True)
        self.assertEqual(self.play('cat "$here/saves/1.sav"', new), ("level 9", []))

    def test_files_that_the_game_has_to_do_without(self):
        """They don't stop it, and there is a word about them."""
        self.file("Other/Hero/Hero.exe", embedded(game()))
        self.file("Other/Hero/voices/a", b"a")
        (self.temp / "Other/Hero/voices/l").symlink_to("/nowhere/x")
        self.engine('ls "$here/voices/"')
        said = []
        self.assertEqual(run.play(self.temp / "Other/Hero", config={}, log=said.append, limit=20)[:2], (0, ["a"]))
        self.assertEqual(len([line for line in said if "voices/l" in line]), 1, said)

    def test_playing_twice_at_the_same_time(self):
        """Each window of the game only keeps what it has changed itself."""
        found = detect.identify(self.game)[0]
        self.engine("")
        apps = []
        for number in range(3):
            work = self.temp / f"work{number}"
            work.mkdir()
            if number < 2:
                apps.append(godot.run(found, self.temp / "data/runtimes/godot/4.6.1-stable", None, work))
        one, two = (Path(how.cwd) for how in apps)
        (one / "a.dat").write_text("a")
        (one / "saves/1.sav").unlink()
        (one / "settings.cfg").write_text("volume=1")
        (two / "saves/2.sav").write_text("2")
        (two / "settings.cfg").write_text("volume=22")
        self.assertIn("a.dat, saves/1.sav, settings.cfg.", apps[0].after())
        self.assertIn("saves/2.sav, settings.cfg.", apps[1].after())
        last = Path(godot.run(found, self.temp / "data/runtimes/godot/4.6.1-stable", None, work).cwd)
        self.assertEqual(((last / "a.dat").read_text(), os.listdir(last / "saves"), (last / "settings.cfg").read_text()),
                         ("a", ["2.sav"], "volume=22"))

    def test_a_cancel_at_any_moment(self):
        """The app's Stop button. Whatever the game has written until then is kept, and the temporary app goes."""
        temporary, ran, count = self.temp / "temporary", self.temp / "ran", 0
        self.engine(f'echo level 2 > "$here/save.dat"; echo > "{ran}"')
        for step in itertools.count(1):
            temporary.mkdir()
            with mock.patch("tempfile.tempdir", str(temporary)):
                came = fixtures.stopped(lambda: run.play(self.game, config={}), step, functions={"play", "keep"})
            self.assertEqual(list(temporary.iterdir()), [], step)
            if ran.exists():
                self.assertEqual(self.kept(), {"save.dat": "level 2\n"}, step)
                count += 1
                ran.unlink()
            shutil.rmtree(self.place, ignore_errors=True)
            temporary.rmdir()
            if not came:
                break
        self.assertGreater(count, 20)

    def test_a_home_on_another_disk(self):
        real = os.replace

        def replace(src, dst):
            if self.place in Path(dst).parents and self.place not in Path(src).parents:
                raise OSError(18, "Cross-device link")
            real(src, dst)
        with mock.patch("gametransfer.beside.os.replace", replace):
            self.play('echo 1 > "$here/a"; echo 2 > "$here/saves/1.sav"')
        self.assertEqual(self.kept(), {"a": "1\n", "saves/1.sav": "2\n"})

    def test_when_it_cant_be_kept(self):
        self.file(KEPT, b"a file is in the way")
        _lines, said = self.play('echo 1 > "$here/a"')
        self.assertRegex(said[0], "beside its program couldn't be kept: ")
        self.assertNotRegex(language.translate(said[0], "zh-Hans"), "[a-z]{3}")

    def test_when_it_cant_be_read_after_the_game(self):
        """For example a folder that the game has locked."""
        real, looks = beside.Beside._files, []

        def files(self):
            looks.append(1)
            if len(looks) > 1:
                raise PermissionError(13, "Permission denied")
            return real(self)
        with mock.patch.object(beside.Beside, "_files", files):
            _lines, said = self.play('echo 1 > "$here/a"')
        self.assertRegex(said[0], "beside its program couldn't be kept: ")
        self.assertFalse(self.place.exists())

    def test_the_names_of_other_versions(self):
        """The next version of a game goes on with these files, as with its saves. Another game doesn't."""
        for title, same in (("Quest v1.2", True), ("Quest", True), ("Quest 2", False)):
            exe = self.file(f"{title}/a.exe", embedded(game(more={"application/config/name": title})))
            found, work = detect.identify(exe)[0], self.temp / f"work {title}"
            work.mkdir()
            app = godot.macapp.AppBuilder(work / "a.app", "a", title, "x.y")
            self.assertEqual(beside.Beside(app, found, []).place.name == "Quest", same, title)


