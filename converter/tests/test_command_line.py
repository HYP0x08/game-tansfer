"""The command line as people type it: the launcher and what it prints for them."""
import os
import plistlib
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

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


if __name__ == "__main__":
    unittest.main()
