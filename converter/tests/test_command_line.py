"""The command line as people type it: the launcher and what it prints for them."""
import io
import os
import plistlib
import shutil
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr
from pathlib import Path
from unittest import mock

import fixtures
from gametransfer import cli

LAUNCHER = Path(__file__).resolve().parents[2] / "game-transfer"


class CommandCase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(os.path.realpath(tmp.name))
        self.home = self.tmp / "home"
        self.home.mkdir()
        self.env = {"HOME": str(self.home), "CFFIXED_USER_HOME": str(self.home), "GAMETRANSFER_LANG": "en",
                    "GAMETRANSFER_DATA_DIR": str(self.tmp / "data"), "GAMETRANSFER_PYTHON": sys.executable,
                    "GAMETRANSFER_TEST": "off", "PATH": "/usr/bin:/bin:/usr/sbin:/sbin", "LC_ALL": "en_US.UTF-8"}

    def type(self, *command, cwd=None, **env):
        """The command in a process of its own: (exit code, what is on the screen)."""
        done = subprocess.run([str(word) for word in command], cwd=cwd or self.tmp, env={**self.env, **env}, text=True,
                              encoding="utf-8", stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        return done.returncode, done.stdout

    def app(self, name):
        """A converted app with saves, one of them kept from earlier."""
        folder = f"Library/Application Support/Game Transfer/Saves/{name}"
        for place, text in ((folder, "now"), (f"{folder} (kept 2026-01-02 03.04.05)", "before")):
            (self.home / place).mkdir(parents=True)
            (self.home / place / "file1.rpgsave").write_text(text)
        app = self.tmp / f"{name}.app"
        (app / "Contents").mkdir(parents=True)
        (app / "Contents/Info.plist").write_bytes(plistlib.dumps({"GameTransferSaves": f"~/{folder}"}))
        return app, self.home / folder / "file1.rpgsave"


class LauncherTests(CommandCase):
    def test_a_printed_command_can_be_pasted(self):
        """In the folder that somebody is in, however the program was called."""
        app, save = self.app("Tom's \"Quest\" $1 冒险")
        links = self.tmp / "my links"
        links.mkdir()
        (links / "game-transfer").symlink_to(LAUNCHER)
        for number, (command, cwd, path) in enumerate((
                (["./game-transfer"], LAUNCHER.parent, ""), ([LAUNCHER], None, ""),
                (["/bin/zsh", "game-transfer"], LAUNCHER.parent, ""), (["my links/game-transfer"], None, ""),
                (["/usr/bin/env", "game-transfer"], None, f"{links}:"))):
            path = {"PATH": path + self.env["PATH"]}
            code, said = self.type(*command, "saves", app, cwd=cwd, **path)
            self.assertEqual(code, 0, said)
            line = said.splitlines()[-1].split("To go on with other saves: ")[1]
            code, said = self.type("/bin/zsh", "-f", "-c", line, cwd=cwd, **path)
            self.assertEqual((code, save.read_text()), (0, "before" if number % 2 == 0 else "now"), f"{line}\n{said}")


    def test_the_saves_of_the_program_that_was_chosen(self):
        """A folder can have two programs with saves of their own, such as a game and its translation. The command that
        is printed is about the chosen one. It works without the launcher, too: so the app starts the
        converter."""
        game, mac = self.tmp / "Two in one", self.home / "Library/Application Support/Game Transfer/Saves/Hero CN"
        (game / "Data").mkdir(parents=True)
        for program, title in ("Game", "Hero"), ("Hero CN", "Hero CN"):
            (game / f"{program}.exe").write_bytes(fixtures.exe())
            (game / f"{program}.ini").write_text(f"[Game]\nTitle={title}\nLibrary=System\\RGSS301.dll\n"
                                                 "Scripts=Data\\Scripts.rvdata2\n")
        for path, text in (game / "Data/Scripts.rvdata2", "x"), (game / "Save01.rvdata2", "windows"):
            path.write_text(text)
        module = [sys.executable, "-B", "-m", "gametransfer.preflight"]
        for command, more in ([LAUNCHER, "check"], {}), (module, {"PYTHONPATH": str(LAUNCHER.parent / "converter")}):
            mac.mkdir(parents=True, exist_ok=True)
            (mac / "Save01.rvdata2").write_text("mac")
            said = self.type(*command, "Two in one/Hero CN.exe", **more)[1]
            line = next(line for line in said.splitlines() if "To go on with the saves" in line).split("Hero CN: ")[1]
            code, said = self.type("/bin/zsh", "-f", "-c", line)
            self.assertEqual((code, (mac / "Save01.rvdata2").read_text()), (0, "windows"), f"{line}\n{said}")
            self.assertFalse((mac.parent / "Hero").exists())
            for folder in mac.parent.iterdir():
                shutil.rmtree(folder) if folder.is_dir() else folder.unlink()


class SlipTests(CommandCase):
    """What somebody hears who types a command that can't be understood."""

    def said(self, *words, language="en"):
        screen = io.StringIO()
        with redirect_stderr(screen), mock.patch.dict(os.environ, {**self.env, "GAMETRANSFER_LANG": language}), \
                self.assertRaises(SystemExit) as end:
            cli.main([str(word) for word in words])
        usage, sentence = screen.getvalue().splitlines()
        self.assertEqual((end.exception.code, usage.split("<")[0]), (2, f"usage: game-transfer {words[0]} "), usage)
        return sentence

    def test_a_path_without_quotes(self):
        game = self.tmp / "Sea and Sky"
        (game / "Day One").mkdir(parents=True)
        for command in ("check", "play", "convert", "saves"):
            self.assertEqual(self.said(command, *str(game).split()),
                             "This is too much: Sky. A path with spaces needs quotes around it."
                             if command == "convert" else
                             "This is too much: and Sky. A path with spaces needs quotes around it.")
            self.assertRegex(self.said(command, *str(game).split(), language="zh-Hans"), "^多出来的内容：.*Sky。.*引号")
        self.assertEqual(self.said("saves", game, "--move-to", "/My", "Disk"),
                         "This is too much: Disk. A path with spaces needs quotes around it.")
        # a dash in the name
        self.assertEqual(self.said("play", *"Quest - The Game".split()),
                         "This is too much: - The Game. A path with spaces needs quotes around it.")
        for command, words in ("check", "Quest -Sub Title-"), ("convert", "Quest -Sub Title-"), ("saves", "Quest -Sub"):
            self.assertEqual(self.said(command, *words.split()),
                             "There is no option -Sub. A path with spaces needs quotes around it.")
            self.assertEqual(self.said(command, *words.split(), language="zh-Hans"),
                             "没有 -Sub 这个选项。路径里有空格时，要用引号把它括起来。")
        # one space, so the rest could be the folder for the app
        self.assertEqual(self.said("convert", self.tmp / "Sea and Sky/Day", "One", "--test", "off"),
                         "This is too much: One. A path with spaces needs quotes around it.")

    def test_nothing_was_given(self):
        for command in ("check", "play", "convert", "saves"):
            for options in ([], ["--json"] if command in ("check", "saves") else ["--progress-json"]):
                self.assertRegex(self.said(command, *options), "^Say which game: its .* or .*\\.$")
                self.assertRegex(self.said(command, *options, language="zh-Hans"), "^请写上.*。$")

    def test_an_option_that_doesnt_exist(self):
        for command in ("check", "play", "convert", "saves"):
            for words in (["--tset"], ["--tset", "off"], ["x", "--tset"]):
                self.assertEqual(self.said(command, *words), "There is no option --tset.")
        self.assertEqual(self.said("convert", "x", "--tset", "off", "y"), "There is no option --tset.")
        self.assertEqual(self.said("check", "--jsn", "x", language="zh-Hans"), "没有 --jsn 这个选项。")

    def test_without_an_output_folder(self):
        """The app, here only a report, comes into the folder that somebody is in."""
        game = self.tmp / "Hero"
        game.mkdir()
        (game / "data.win").write_bytes(b"")
        for number, (words, place) in enumerate((
                ([game], "."), ([game, "--test", "off"], "."), (["--test=off", game, "there"], "there"),
                ([game, "--test", "off", "there"], "there"))):
            here = self.tmp / str(number)
            here.mkdir()
            code, said = self.type(LAUNCHER, "convert", *words, cwd=here)
            self.assertEqual((code, (here / place / "Hero-report.md").is_file()), (1, True), said)


if __name__ == "__main__":
    unittest.main()
