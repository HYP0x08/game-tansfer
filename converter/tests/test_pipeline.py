"""The common pipeline from the game to the app, with a made-up engine whose "runtime" is a shell script. It really
signs the app and starts it under the protection."""
import json
import os
import plistlib
import shutil
import stat
import subprocess
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

from gametransfer import boot, convert, detect, macapp, preflight, run, saves
from gametransfer.model import (BootSpec, Game, InputError, Need, PictureSpec, RunSpec, SaveSpec, ToolError,
                                plain_name)

import fixtures

SCRIPT = """#!/bin/sh
echo "engine ready"
mkdir -p "$HOME/Library/Application Support/Game Transfer/Saves/Fake Game"
echo new > "$HOME/Library/Application Support/Game Transfer/Saves/Fake Game/save1"
cat "{secret}" 2>&1 || echo "secret is safe"
/usr/bin/curl -m 3 -s http://127.0.0.1:9/ ; echo "curl $?"
{body}
"""


class FakeEngine(types.SimpleNamespace):
    """A backend as in docs/architecture.md."""
    ID, NAME = "fake", "Fake Engine"

    def __init__(self, **options):
        super().__init__(body='echo "title shown"; exec sleep 30', needs_=[], markers=[
            ("engine", "engine ready", "the engine started"), ("title", "title shown", "the title screen came up")],
            fail=None, problems=[], seed=[], picture=None, during=None, secret="/dev/null", timeout=20, **options)

    def inspect(self, source):
        data = source.find("fake.dat")
        return data and Game("fake", "Fake Engine", "Fake Game", source.folder, "1.0", problems=self.problems,
                             exe=(source.programs() + [None])[0], evidence=["it has fake.dat"])

    def needs(self, game, config):
        return self.needs_

    def prepare(self, game, ctx):
        if self.fail:
            raise self.fail
        ctx.stage("Getting it", 0.5)
        return "runtime"

    def build(self, game, runtime, app, ctx):
        app.write(app.macos / app.executable, SCRIPT.format(body=self.body, secret=self.secret), 0o755)
        app.copy(game.folder / "fake.dat", "Resources/fake.dat")
        if self.during:
            self.during()

    def saves(self, game):
        return SaveSpec(saves.default_folder(game), seed=self.seed)

    def boot(self, game):
        return BootSpec(markers=self.markers, failures=[("fatal:", "the engine gave up")], timeout=self.timeout,
                        watch=0.5, picture=self.picture)

    def run(self, game, runtime, folder, work):
        return RunSpec(["/bin/sh", "-c", f'cp "{game.folder}/fake.dat" "{folder}/played"; echo hi'], {}, str(work))


class PipelineTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(os.path.realpath(tmp.name))
        self.home, self.out = self.tmp / "home", self.tmp / "out"
        self.home.mkdir()
        self.game = self.tmp / "The Game"
        self.game.mkdir()
        (self.game / "fake.dat").write_text("data")
        (self.game / "Game.exe").write_bytes(fixtures.exe(icons=[(0, 32, fixtures.png(256))]))
        self.engine, self.events = FakeEngine(), []
        for patch in (mock.patch("gametransfer.engines.backends", lambda: [self.engine]),
                      mock.patch.dict(os.environ, {"HOME": str(self.home),
                                                   "GAMETRANSFER_DATA_DIR": str(self.tmp / "data")})):
            patch.start()
            self.addCleanup(patch.stop)
        self.before = self.contents(self.game)
        self.addCleanup(lambda: self.assertEqual(self.contents(self.game), self.before))  # the game is only read

    def contents(self, folder):
        return {p: p.read_bytes() for p in folder.rglob("*") if p.is_file()} if folder.is_dir() else {}

    def convert(self, **options):
        self.events.clear()
        return convert.convert(self.game, self.out, emit=self.events.append, **options)

    def done(self):
        self.assertEqual([e["event"] for e in self.events].count("done"), 1)
        self.assertEqual(self.events[-1]["event"], "done")
        return self.events[-1]

    def check(self, name):
        return next(e for e in self.events if e["event"] == "check" and e["name"] == name)

    def left(self):
        return sorted(p.name for p in self.out.iterdir()) if self.out.is_dir() else []

    # ---- built ------------------------------------------------------------------------------------------------------
    def test_a_whole_conversion(self):
        self.engine.secret = str(boot.real_home() / ".zshrc")
        report = self.convert()
        done, app = self.done(), self.out / "Fake Game.app"
        self.assertEqual((done["result"], done["evidence"], done["attention"]), ("built", "boot-tested", False), done)
        self.assertEqual(self.left(), ["Fake Game-report.json", "Fake Game-report.md", "Fake Game-test-mode",
                                       "Fake Game.app"])
        info = macapp.info(app)
        self.assertEqual((info["CFBundleDisplayName"], info["CFBundleExecutable"], info["CFBundleIconFile"]),
                         ("Fake Game", "Fake Game", "AppIcon"))
        self.assertEqual(info["CFBundleIdentifier"], "local.gametransfer.fake.fakegame")
        verify = subprocess.run(["/usr/bin/codesign", "--verify", "--deep", "--strict", str(app)], capture_output=True)
        self.assertEqual(verify.returncode, 0, verify.stderr)
        self.assertEqual((app / "Contents/Resources/fake.dat").read_text(), "data")
        progress = [e["progress"] for e in self.events if e["event"] == "stage"]
        self.assertEqual(progress, sorted(progress))
        self.assertEqual(done["summary"]["what_we_did"], report["summary"]["what_we_did"])
        self.assertEqual(json.loads(Path(done["report_json"]).read_text())["result"], "built")
        self.assertIn("title screen", Path(done["report_md"]).read_text())
        # the protection: saved in the isolated home, no internet, the user's files can't be read
        test = report["checks"]["boot"]
        self.assertEqual(test["saved"], ["Library/Application Support/Game Transfer/Saves/Fake Game/save1"])
        console = Path(test["console"]).read_text()
        self.assertIn("curl 7", console)
        if (boot.real_home() / ".zshrc").is_file():
            self.assertIn("secret is safe", console)
        self.assertFalse(saves.look(report["saves"]["folder"])["exists"])

    def test_the_launcher_of_the_test_mode(self):
        self.engine.body = 'echo "title shown"; echo "in $(/bin/pwd -P)"; sleep 2'
        report = self.convert()
        launcher = Path(report["test_mode"])
        moved = self.tmp / "moved here"
        shutil.move(str(self.out), str(moved))
        done = subprocess.run([str(moved / launcher.relative_to(self.out))], capture_output=True, text=True, timeout=30,
                              cwd=boot.real_home(), env=dict(os.environ, HOME=str(boot.real_home())))  # as Finder does
        self.assertIn("exit code 0", done.stdout, done.stderr)
        log = next((moved / "Fake Game-test-mode/logs").iterdir()).read_text()
        self.assertIn("title shown", log)
        self.assertIn(f"in {moved}/Fake Game-test-mode/home", log)
        self.assertTrue(list((moved / "Fake Game-test-mode/home").rglob("save1")))

    def test_a_check_that_fails_still_gives_an_app(self):
        for body, words in (("exit 3", "closed by itself"),
                            ('echo "at sandbox/mac/x.cc"; echo "fatal: no"; sleep 30',
                             "the engine gave up. It says: \u201cfatal: no\u201d."),
                            ("sleep 30", "Not seen: the title screen came up")):
            self.engine.body, self.engine.timeout = body, 5 if body == "sleep 30" else 20
            self.convert()
            done = self.done()
            self.assertEqual((done["result"], done["evidence"], done["attention"]), ("built", "built", True), body)
            self.assertEqual(self.check("boot")["state"], "failed")
            self.assertIn(words, self.check("boot")["message"])
            self.assertNotIn("protection may be", self.check("boot")["message"])
            shutil.rmtree(self.out)

    def test_a_program_that_holds_its_messages_back(self):
        # Perl, like C, writes a line at once only to a terminal; what it holds back is lost when it is stopped
        self.engine.body = "exec /usr/bin/perl -e 'print qq(\\e[1;31mtitle\\e[0m shown\\n); sleep 30'"
        self.engine.timeout = 5
        report = self.convert()
        self.assertEqual(self.check("boot")["state"], "passed", report["checks"]["boot"])
        self.assertEqual(report["checks"]["boot"]["seen"]["title"], "title shown")

    def test_nothing_started_here_keeps_running(self):
        self.engine.body = f'(exec sleep 47.11) & echo "title shown"; exec sleep 47.11'
        self.convert()
        running = subprocess.run(["/usr/bin/pgrep", "-f", "sleep 47.11"], capture_output=True, text=True).stdout
        self.assertEqual(running, "")

    def test_without_the_test_start(self):
        self.convert(boot_test=False)
        self.assertEqual((self.done()["evidence"], self.check("boot")["state"]), ("built", "skipped"))

    def test_the_picture(self):
        picture = self.tmp / "p.png"
        for colours, state in ((fixtures.png(64), "failed"), (_gradient(), "passed")):
            picture.write_bytes(colours)
            self.engine.picture = PictureSpec("pic*.png")
            self.engine.body = f'cp "{picture}" "$HOME/pic1.png"; echo "title shown"; exec sleep 30'
            self.convert()
            self.assertEqual(self.check("picture")["state"], state)
            shutil.rmtree(self.out)

    # ---- saves ------------------------------------------------------------------------------------------------------
    def test_saves_where_the_user_wants_them(self):
        disk = self.tmp / "disk"
        disk.mkdir()
        (self.game / "save9").write_text("from Windows")
        self.before = self.contents(self.game)
        self.engine.seed = [self.game / "save9"]
        self.convert(saves_to=disk)
        now = self.done()["saves"]
        self.assertIn("now keeps its saves in", now["message"])
        self.assertEqual((now["location"], now["custom"], now["files"]), (str(disk / "Fake Game"), True, 1))
        self.assertEqual((disk / "Fake Game/save9").read_text(), "from Windows")
        self.assertEqual(saves.of_target(self.out / "Fake Game.app")[1:], ("Fake Game", now["folder"]))
        self.assertEqual(saves.of_target(self.game)[2], now["folder"])

    def test_a_save_folder_that_cant_be_used_stops_at_once(self):
        with self.assertRaises(InputError):
            self.convert(saves_to="/System/nowhere")
        self.assertEqual((self.done()["result"], self.left()), ("failed", []))

    # ---- not built --------------------------------------------------------------------------------------------------
    def test_nothing_is_overwritten(self):
        self.convert(boot_test=False)
        marker = self.out / "Fake Game.app/Contents/PkgInfo"
        before = marker.stat().st_mtime_ns
        with self.assertRaises(FileExistsError):
            self.convert()
        self.assertIn("exists already", self.done()["message"])
        self.assertEqual(marker.stat().st_mtime_ns, before)

    def test_a_failure_leaves_only_a_report_which_the_next_try_replaces(self):
        self.engine.fail = ToolError("The download didn't work.", "details")
        with self.assertRaises(ToolError):
            self.convert()
        self.assertEqual(self.done()["message"], "The download didn't work.")
        self.assertEqual(self.left(), ["Fake Game-report.json", "Fake Game-report.md"])
        self.engine.fail = None
        self.assertEqual(self.convert(boot_test=False)["result"], "built")

    def test_cancelling_leaves_nothing(self):
        def cancel():
            raise KeyboardInterrupt
        self.engine.during = cancel
        with self.assertRaises(KeyboardInterrupt):
            self.convert()
        self.assertEqual((self.done()["headline"], self.left()), ("Conversion cancelled.", []))

    def test_cancelling_during_the_test_start(self):
        with mock.patch("gametransfer.boot.boot_test", side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                self.convert()
        self.assertEqual(self.left(), [])

    def test_work_folders_left_by_a_crash(self):
        self.out.mkdir()
        dead, alive = self.out / f"{convert.WORK}999999", self.out / f"{convert.WORK}{os.getppid()}"
        dead.mkdir()
        alive.mkdir()
        self.convert(boot_test=False)
        self.assertFalse(dead.exists())
        self.assertTrue(alive.exists())

    def test_not_supported(self):
        self.engine.problems = ["It is encrypted."]
        self.assertEqual(self.convert()["result"], "unsupported")
        done = self.done()
        self.assertEqual((done["result"], done["message"], done["app"]), ("unsupported", "It is encrypted.", None))
        out = preflight.preflight(self.game)
        self.assertEqual((out["ok"], out["can_override"], out["blockers"]), (False, False, ["It is encrypted."]))
        self.assertFalse(out["game"]["can_run"])

    def test_an_intel_mac(self):
        answer = subprocess.CompletedProcess([], 1, "", "unknown oid")
        with mock.patch("gametransfer.preflight.subprocess.run", lambda *a, **k: answer):
            for start in (lambda: preflight.preflight(self.game), self.convert, lambda: run.play(self.game)):
                with self.assertRaisesRegex(InputError, "Apple chip"):
                    start()

    def test_a_part_without_a_mac_version(self):
        self.engine.needs_ = [Need("x", "Plugin", "plugin", "unsupported", "The plugin has no Mac version.")]
        self.assertEqual(self.convert()["result"], "unsupported")
        self.assertTrue(preflight.preflight(self.game)["can_override"])
        report = self.convert(allow_missing=True, boot_test=False)
        self.assertEqual(report["result"], "built")
        self.assertIn("The plugin has no Mac version.", report["summary"]["whats_missing"])

    def test_the_game_folder_is_no_output_folder(self):
        for folder in (self.game, self.game / "apps", self.tmp / "X.app/Contents"):
            with self.assertRaises(InputError):
                convert.convert(self.game, folder, emit=self.events.append)
            self.assertFalse((self.game / "apps").exists())

    def test_a_report_that_cant_be_written_doesnt_spoil_the_app(self):
        with mock.patch("gametransfer.report.write", side_effect=OSError(28, "No space left on device")):
            self.convert(boot_test=False)
        done = self.done()
        self.assertEqual((done["result"], done["report_md"], Path(done["app"]).is_dir()), ("built", None, True))

    # ---- the rest ---------------------------------------------------------------------------------------------------
    def test_play(self):
        code, lines = run.play(self.game, emit=self.events.append)
        self.assertEqual((code, lines), (0, ["hi"]))
        self.assertEqual(self.events[-1]["event"], "playing")
        folder = self.home / "Library/Application Support/Game Transfer/Saves/Fake Game"
        self.assertEqual((folder / "played").read_text(), "data")

    def test_playing_is_stopped_with_everything_it_started(self):
        self.engine.run = lambda *a: RunSpec(["/bin/sh", "-c", "(exec sleep 46.22) & echo on; exec sleep 46.22"])
        code, lines = run.play(self.game, limit=1)
        self.assertEqual((code, lines), (None, ["on"]))
        running = subprocess.run(["/usr/bin/pgrep", "-f", "sleep 46.22"], capture_output=True, text=True).stdout
        self.assertEqual(running, "")

    def test_a_folder_in_a_folder_of_an_unknown_kind(self):
        (self.game / "fake.dat").rename(self.tmp / "fake.dat")
        inner = self.tmp / "Outer/Inner"
        inner.mkdir(parents=True)
        (inner / "data.win").write_bytes(b"FORM")
        (inner / "Hero.exe").write_bytes(fixtures.exe(version={"ProductName": "Hero of X"}))
        game, backend = detect.identify(self.tmp / "Outer")
        self.assertEqual((game.engine, game.title, backend), ("gamemaker", "Hero of X", None))
        (self.tmp / "fake.dat").rename(self.game / "fake.dat")

    def test_a_game_deeper_in_the_folder(self):
        game, backend = detect.identify(self.tmp)
        self.assertEqual((game.folder, backend), (self.game, self.engine))

    def test_names(self):
        def name(exe, title, folder="Folder"):
            return detect.app_name(Game("x", "X", title, Path("/") / folder, exe=exe and Path(exe)))
        self.assertEqual(name("Natsumajo.exe", "なつまじょ"), "Natsumajo")
        self.assertEqual(name("Game.exe", "夏の魔女"), "夏の魔女")
        self.assertEqual(name("RPG_RT.exe", "game"), "Folder")
        self.assertEqual(name(None, "a/b: c"), "a b c")
        self.assertEqual(name(None, "Game", "www"), "Game")

    def test_names_that_dont_work_as_file_names(self):
        for text, name in (("Wh*t? <A|B>", "Wht AB"), ("a\x00b\tc", "a b c"), ("...", "Game"), (" .x. ", "x"),
                           ("長" * 100, "長" * 66)):
            self.assertEqual(plain_name(text), name)

    def call_it(self, title, app_name):
        real = self.engine.inspect

        def inspect(source):
            game = real(source)
            if game:
                game.title, game.app_name = title, app_name
            return game
        self.engine.inspect = inspect

    def test_a_name_that_codesign_crashes_on(self):
        for name in ("がぎぐ", "Café", "한국어"):  # each has letters that are a letter and a mark for macOS
            with self.subTest(name):
                self.call_it(name, name)
                app = Path(self.convert(boot_test=False)["app"])
                self.assertEqual((app.name, macapp.info(app)["CFBundleDisplayName"]), (name + ".app", name))
                self.assertEqual([p.name for p in (app / "Contents/MacOS").iterdir()], ["Game"])

    def test_an_app_made_from_another_one(self):
        first = macapp.AppBuilder(self.tmp / "engine.app", "engine", "Engine", "local.engine")
        first.info["EngineKey"] = "kept"
        first.write("MacOS/engine", "#!/bin/sh\n")
        first.finish()
        for number, (name, program) in enumerate({"My Game": "My Game", "ゲーム": "Game"}.items()):
            app = macapp.AppBuilder(self.tmp / f"{number}.app", name, name, "local.game")
            app.start_from(first.path)
            app.finish()
            macapp.sign(app.path)
            info = macapp.info(app.path)
            self.assertEqual((info["CFBundleExecutable"], info["EngineKey"], info["CFBundleName"],
                              info["CFBundleIdentifier"]), (program, "kept", name, "local.game"))
            self.assertEqual([p.name for p in app.macos.iterdir()], [program])

    def test_locked_and_read_only_files(self):
        data = self.game / "fake.dat"
        data.chmod(0o444)
        os.chflags(data, stat.UF_IMMUTABLE)  # "Locked" in Finder
        self.addCleanup(os.chflags, data, 0)
        app = Path(self.convert(boot_test=False)["app"])
        shutil.rmtree(app)
        self.assertTrue(data.stat().st_flags & stat.UF_IMMUTABLE)
        copy = self.tmp / "copy"
        macapp.clone(self.game, copy)
        (copy / "fake.dat").write_text("changed")

    def test_a_title_with_everything_in_it(self):
        self.engine.body = 'echo "title shown"; sleep 2'
        self.call_it("It's `5` $HOME\x00 \\ (100%)", "It's `5` $HOME (100%)")
        report = self.convert()
        self.assertEqual(self.check("boot")["state"], "passed")
        self.assertEqual(macapp.info(report["app"])["CFBundleDisplayName"], "It's `5` $HOME \\ (100%)")
        done = subprocess.run([report["test_mode"]], capture_output=True, text=True, timeout=30,
                              env=dict(os.environ, HOME=str(boot.real_home())))
        self.assertIn("exit code 0", done.stdout, done.stderr)

    def test_a_disk_for_windows(self):
        with mock.patch("pathlib.Path.symlink_to", side_effect=OSError(45, "Operation not supported")):
            with self.assertRaisesRegex(InputError, "exFAT"):
                self.convert()
        self.assertEqual([n for n in self.left() if "report" not in n], [])

    def test_identifiers_are_plain_ascii(self):
        for title in ("なつまじょ", "Ünder", "A B", "", "🎮"):
            self.assertRegex(macapp.identifier("rpgmaker-mv", title), r"^local\.gametransfer\.rpgmakermv\.[a-z0-9]+$")
        self.assertNotEqual(macapp.identifier("x", "なつ"), macapp.identifier("x", "はる"))


def _gradient():
    from gametransfer.icons import png
    return png(64, 64, b"".join(bytes((x * 4, y * 4, 0, 255)) for y in range(64) for x in range(64)))


if __name__ == "__main__":
    unittest.main()
