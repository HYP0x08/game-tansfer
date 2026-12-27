"""The common pipeline from the game to the app, with a made-up engine whose "runtime" is a shell script. It really
signs the app and starts it under the protection. Nothing here shows a window or plays a sound."""
import errno
import io
import itertools
import json
import os
import plistlib
import re
import shutil
import signal
import stat
import struct
import subprocess
import sys
import tempfile
import time
import types
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

from gametransfer import boot, cancel, convert, detect, engines, macapp, preflight, report as reports, run, saves
from gametransfer.model import (Action, BootSpec, Game, InputError, Need, PictureSpec, RunSpec, SaveSpec, ToolError,
                                TransferError, plain_name, plain_text, reason)

import fixtures
import test_godot
import test_rpgmaker_2k
import test_rpgmaker_mv
import test_rpgmaker_rgss

NAP = f"sleep 45.{os.getpid():06}"  # of this test run alone: another one can be going on
SCRIPT = """#!/bin/sh
echo "engine ready"
mkdir -p "$HOME/Library/Application Support/Game Transfer/Saves/Fake Game"
echo new > "$HOME/Library/Application Support/Game Transfer/Saves/Fake Game/save1"
cat "{secret}" 2>&1 || echo "secret is safe"
/usr/bin/curl -m 3 -s http://127.0.0.1:9/ ; echo "curl $?"
{body}
"""


# A program that asks macOS what it may do here. It shows and plays nothing.
ASK = """
import ctypes, os
lib = ctypes.CDLL(None)
port = ctypes.c_uint.in_dll(lib, "bootstrap_port")
lib.bootstrap_look_up.argtypes = [ctypes.c_uint, ctypes.c_char_p, ctypes.POINTER(ctypes.c_uint)]
lib.sandbox_check.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int]
def service(name):
    denied = lib.bootstrap_look_up(port, name, ctypes.byref(ctypes.c_uint())) == 1100
    return "denied" if denied else "allowed"
def crash_ports():  # through which macOS would learn of a crash, and open a window about it
    list_, number = ctypes.c_uint * 32, ctypes.c_uint(32)
    ports = list_()
    asked = lib.task_get_exception_ports(ctypes.c_uint.in_dll(lib, "mach_task_self_"), 1 << 10 | 1 << 11 | 1 << 13,
                                         list_(), ctypes.byref(number), ports, list_(), list_())
    return "unknown" if asked else "some" if any(ports[:number.value]) else "none"
print("answers:", "other-apps=" + ("denied" if lib.sandbox_check(os.getpid(), b"lsopen", 0) else "allowed"),
      "sound=" + service(b"com.apple.audio.audiohald"), "beep=" + service(b"com.apple.audio.SystemSoundServer-OSX"),
      "screen=" + service(b"com.apple.windowserver.active"), "crash-ports=" + crash_ports(), flush=True)
"""

# A converter in a process of its own: <folders for Python> <module> <what the engine is like> <arguments>
CHILD = """
import sys, time
sys.path[:0] = sys.argv.pop(1).split("|")
from importlib import import_module
from unittest import mock
import test_pipeline
module, engine = import_module("gametransfer." + sys.argv.pop(1)), test_pipeline.FakeEngine()
engine.__dict__.update(eval(sys.argv.pop(1)))
with mock.patch("gametransfer.engines.backends", lambda: [engine]), test_pipeline.scripts_through_sh():
    sys.exit(module.main())
"""


def scripts_through_sh():
    """macOS checks every new program at its first start, and shows a window of its own when that takes long. So test
    starts give the stand-ins for engines, which are shell scripts, to /bin/sh instead of starting them."""
    def is_script(word):
        if not word.startswith("/") or not os.path.isfile(word):
            return False
        with open(word, "rb") as file:
            return file.read(2) == b"#!"

    def start(self, argv, **options):
        return real(self, [part for word in argv for part in (["/bin/sh", word] if is_script(word) else [word])], **options)
    real = boot.Output.start
    return mock.patch("gametransfer.boot.Output.start", start)


class Terminal(io.StringIO):
    """What somebody sees in Terminal: the lines on the screen each time that something was written."""

    def __init__(self):
        super().__init__()
        self.seen = []

    def isatty(self):
        return True

    def write(self, text):
        super().write(text)
        lines = [""]
        for line in self.getvalue().split("\n"):
            for part in line.split("\r"):  # from the beginning of the line again, over what is there
                lines[-1] = part + lines[-1][len(part):]
            lines.append("")
        self.seen.append([line.rstrip() for line in lines[:-1]])
        return len(text)


class FakeEngine(types.SimpleNamespace):
    """A backend as in docs/architecture.md."""
    ID, NAME = "fake", "Fake Engine"

    def __init__(self, **options):
        super().__init__(body='echo "title shown"; exec sleep 30', needs_=[], markers=[
            ("engine", "engine ready", "the engine started"), ("title", "title shown", "the title screen came up")],
            fail=None, problems=[], seed=[], note=None, picture=None, during=None, secret="/dev/null", timeout=20, quiet=None,
            more=[], slow=0, play='cp "$GAME/fake.dat" "$SAVES/played"; echo hi', **options)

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
        time.sleep(self.slow)
        return "runtime"

    def build(self, game, runtime, app, ctx):
        app.write(app.macos / app.executable, SCRIPT.format(body=self.body, secret=self.secret), 0o755)
        app.copy(game.folder / "fake.dat", "Resources/fake.dat")
        for name in self.more:
            app.copy(game.folder / name, f"Resources/{name}")
        if self.during:
            self.during()

    def saves(self, game):
        return SaveSpec(saves.default_folder(game), seed=self.seed, note=self.note)

    def boot(self, game):
        return BootSpec(markers=self.markers, failures=[("fatal:", "the engine gave up")], timeout=self.timeout,
                        watch=0.5, picture=self.picture, quiet=self.quiet)

    def run(self, game, runtime, folder, work):
        return RunSpec(["/bin/sh", "-c", self.play], {"GAME": str(game.folder), "SAVES": str(folder)}, str(work))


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
        for patch in (mock.patch("gametransfer.engines.backends", lambda: [self.engine]), scripts_through_sh(),
                      mock.patch.dict(os.environ, {"HOME": str(self.home),
                                                   "GAMETRANSFER_DATA_DIR": str(self.tmp / "data"),
                                                   "GAMETRANSFER_TEST": ""})):  # run.py says "quiet" there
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

    def in_a_process(self, module, engine, args, when, signum, **options):
        """Run a command and send it a signal at the first event for which when(event) is true. (events, exit code)"""
        proc = subprocess.Popen([sys.executable, "-B", "-c", CHILD, "|".join(sys.path), module, repr(engine),
                                 str(self.game), *args, "--progress-json"], stdout=subprocess.PIPE,
                                stderr=subprocess.DEVNULL, **options)
        events, sent = [], False
        for line in proc.stdout:
            events.append(json.loads(line))
            if not sent and when(events[-1]):
                proc.send_signal(signum)
                sent = True
        proc.stdout.close()
        self.assertTrue(sent, events)
        self.assertEqual([e["event"] for e in events].count("done"), 1, events)
        self.assertEqual(events[-1]["event"], "done")
        return events, proc.wait()

    def running(self, what):
        return subprocess.run(["/usr/bin/pgrep", "-f", what], capture_output=True, text=True).stdout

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
        self.engine.body = f'(exec {NAP}) & echo "title shown"; exec {NAP}'
        self.convert()
        self.assertEqual(self.running(NAP), "")

    # ---- without a window -------------------------------------------------------------------------------------------
    def starts(self):
        """How the app was started for the test, from what it wrote."""
        return [e["message"] for e in self.events if e["event"] == "stage" and "est start" in e["message"]
                or e["event"] == "stage" and "est-starting" in e["message"]]

    def test_a_quiet_start_is_enough_when_it_works(self):
        self.engine.quiet = BootSpec(["quietly"], markers=self.engine.markers, watch=0.5, screen=False)
        self.engine.body = 'echo "title shown: $*"; exec sleep 30'
        self.engine.picture = PictureSpec("pic*.png")
        report = self.convert()
        self.assertEqual(self.starts(), ["Test-starting the game (without a window or sound)"])
        self.assertEqual((self.done()["evidence"], self.done()["attention"]), ("boot-tested", False))
        self.assertEqual((report["checks"]["boot"]["window"], report["checks"]["boot"]["seen"]["title"]),
                         (False, "title shown: quietly"))
        self.assertEqual(self.check("picture")["state"], "skipped")

    def test_a_problem_without_a_window_is_checked_with_one(self):
        """An engine without a window can stumble over just that: a game that asks how large its window is, for one."""
        self.engine.quiet = BootSpec(["quietly"], markers=self.engine.markers, watch=0.5, screen=False,
                                     failures=[("fatal:", "the engine gave up")])
        self.engine.body = '[ "$1" = quietly ] && echo "fatal: no window" || echo "title shown"; exec sleep 30'
        report = self.convert()
        self.assertEqual(len(self.starts()), 2)
        boot_ = report["checks"]["boot"]
        self.assertEqual((boot_["state"], boot_["window"], [b["state"] for b in boot_["other_starts"]]),
                         ("passed", True, ["failed"]))
        self.assertEqual([e["state"] for e in self.events if e["event"] == "check"], ["passed"])
        for sure, test in ((False, "quiet"), (True, "auto")):
            shutil.rmtree(self.out)
            self.engine.quiet.sure = sure
            self.convert(test=test)
            self.assertEqual((len(self.starts()), self.check("boot")["state"]), (1, "failed"))

    def test_the_kind_of_test_start_can_be_chosen(self):
        self.convert(test="quiet")  # an engine that can't do it
        self.assertEqual((self.check("boot")["state"], self.done()["evidence"]), ("skipped", "built"))
        self.assertIn("without showing a window", self.check("boot")["message"])
        shutil.rmtree(self.out)
        self.engine.quiet = BootSpec(["quietly"], markers=self.engine.markers, watch=0.5, screen=False)
        for environment, option, windows in (({}, "window", [True]), ({"GAMETRANSFER_TEST": "quiet"}, None, [False]),
                                             ({"GAMETRANSFER_TEST": "quiet"}, "window", [True])):
            with mock.patch.dict(os.environ, environment):
                report = self.convert(test=option)
            self.assertEqual([report["checks"]["boot"]["window"]], windows)
            shutil.rmtree(self.out)
        with self.assertRaisesRegex(InputError, "but not loud"):
            self.convert(test="loud")

    def test_a_quiet_start_can_use_the_engine_in_the_cache(self):
        """In the user's home folder, where a game may read nothing else, and may write nothing at all."""
        cache = self.tmp / "data/runtimes/fake/1.0"
        engine, quiet = cache / "Engine.app/Contents", cache / "Quiet.app/Contents"  # the second one only has a link
        for contents in (engine, quiet):
            (contents / "MacOS").mkdir(parents=True)
            (contents / "Info.plist").write_bytes(plistlib.dumps({"CFBundleExecutable": "engine"}))
        (engine / "words").write_text("the engine's own file")
        program = engine / "MacOS/engine"
        (quiet / "MacOS/engine").symlink_to("../../../Engine.app/Contents/MacOS/engine")
        program.write_text("""#!/bin/sh
cd "$(dirname "$0")/../../../Engine.app/Contents" && cat words; echo
for file in "$1/Contents/Resources/fake.dat" "$2"; do cat "$file"; echo; done
for file in words new "$1/Contents/Resources/fake.dat"; do echo broken > "$file" && echo "WROTE $file"; done
echo "engine ready"; echo "title shown"; exec sleep 30
""")
        program.chmod(0o755)
        (self.tmp / "private").write_text("something of the user's")
        self.engine.body = 'echo "the app\'s own program"; ' + self.engine.body
        self.engine.quiet = BootSpec(["{app}", str(self.tmp / "private")], markers=self.engine.markers, watch=0.5,
                                     screen=False, engine="fake/1.0/Quiet.app")
        with mock.patch("gametransfer.boot.real_home", lambda: self.tmp):
            report = self.convert()
        said = Path(report["checks"]["boot"]["console"]).read_text()
        self.assertEqual((report["checks"]["boot"]["state"], report["checks"]["boot"]["window"]), ("passed", False), said)
        for text, there in (("the engine's own file", True), ("data", True), ("something of the user's", False),
                            ("WROTE", False), ("the app's own program", False)):
            self.assertEqual(any(line.startswith(text) for line in said.splitlines()), there, (text, said))
        self.assertEqual(sorted(p.name for p in engine.iterdir()), ["Info.plist", "MacOS", "words"])

    def test_the_engine_is_gone_from_the_cache(self):
        self.engine.quiet = BootSpec(markers=self.engine.markers, watch=0.5, screen=False, engine="fake/1.0/Engine.app")
        report = self.convert(test="quiet")
        self.assertEqual((report["checks"]["boot"]["state"], self.done()["evidence"]), ("unavailable", "built"))
        self.assertTrue(Path(report["app"]).is_dir())

    def test_what_macos_keeps_from_a_test_start(self):
        """Asks macOS only, and neither shows nor plays anything."""
        (self.game / "ask.py").write_text(ASK)
        self.engine.more, self.before = ["ask.py"], self.contents(self.game)
        self.engine.body = f"""{sys.executable} -I -B "$(dirname "$0")/../Resources/ask.py"; echo "title shown"; sleep 30"""
        self.engine.quiet = BootSpec(markers=self.engine.markers, watch=0.5, screen=False)
        for test, screen in (("window", "allowed"), ("quiet", "denied")):
            report = self.convert(test=test)
            console = Path(report["checks"]["boot"]["console"]).read_text().split()
            self.assertEqual(console[console.index("answers:") + 1:][:5], [
                "other-apps=denied", "sound=denied", "beep=denied", f"screen={screen}", "crash-ports=none"])
            shutil.rmtree(self.out)

    # ---- the protection ---------------------------------------------------------------------------------------------
    def test_a_game_that_attacks(self):
        """It goes for the saves (kept on another disk), its own app, its protection and other files on the disk."""
        disk = self.tmp / "disk"
        disk.mkdir()
        run.play(self.game, disk)
        save = disk / "Fake Game/played"
        targets = {"save": save, "app": '$(dirname "$0")/../Resources/fake.dat', "profile": "$HOME/../../protect-saves.sb",
                   "launcher": "$HOME/../../Play Fake Game in test mode.command", "other": disk / "other",
                   "profile in test mode": "$HOME/../protect-saves.sb",
                   "launcher in test mode": "$HOME/../Play Fake Game in test mode.command"}
        self.engine.body = f'cat "{save}" && echo "READ the save"\n' + "\n".join(
            f'[ -e "{path}" ] && echo broken > "{path}" && echo "WROTE {name}"' for name, path in targets.items())
        self.engine.body += '\necho x > "$HOME/own" && echo "its own home is fine"\necho "title shown"; sleep 3'
        (disk / "other").write_text("someone's")
        real = boot.profile_text
        # Everything here is in macOS's temporary folder, where games may write. `strict` pretends that it isn't
        for strict, reached in ((True, []), (False, ["WROTE other"])):
            with mock.patch("gametransfer.boot.profile_text", lambda title: (_strict if strict else str)(real(title))):
                report = self.convert()
            subprocess.run([report["test_mode"]], capture_output=True, timeout=30)
            for log in (Path(report["checks"]["boot"]["console"]),
                        next((Path(report["test_mode"]).parent / "logs").iterdir())):
                said = log.read_text()
                self.assertIn("its own home is fine", said)
                self.assertEqual([line for line in said.splitlines() if line.startswith(("READ", "WROTE"))], reached, said)
            self.assertEqual(save.read_text(), "data")
            self.assertFalse(report["checks"]["boot"]["real_saves_changed"])
            verify = subprocess.run(["/usr/bin/codesign", "--verify", "--deep", "--strict", report["app"]])
            self.assertEqual(verify.returncode, 0)
            shutil.rmtree(self.out)

    def test_saves_that_change_meanwhile(self):
        """The game can't do that, so it is no fault of the app, but the user should know."""
        folder = saves.expand("~/Library/Application Support/Game Transfer/Saves/Fake Game")
        folder.mkdir(parents=True)
        real = boot.Protected.start

        def start(place, *args):
            real(place, *args)
            (folder / "file1").write_text("the user plays an older copy")
        with mock.patch("gametransfer.boot.Protected.start", start):
            self.convert()
        self.assertEqual(self.check("boot")["state"], "passed")
        self.assertTrue(any("changed during the test start" in w for w in self.done()["summary"]["whats_missing"]))

    def test_everything_a_game_wrote_arrives(self):
        """A program that ends at once: macOS forgets what it wrote if no one has read it by then."""
        real = os.read

        def slow(handle, size):
            time.sleep(0.05)
            return real(handle, size)
        with mock.patch("gametransfer.boot.os.read", slow):
            for _ in range(20):
                got = bytearray()
                out = boot.Output(got.extend)
                out.start(["/bin/sh", "-c", "echo fatal: no data; exit 1"])
                out.proc.wait(10)
                out.stop()
                self.assertEqual(bytes(got), b"fatal: no data\n")

    def test_without_the_test_start(self):
        self.convert(test="off")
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
        self.assertEqual(saves.of_target(self.out / "Fake Game.app")[1:], ("Fake Game", now["folder"], None))
        self.assertEqual(saves.of_target(self.game)[2:], (now["folder"], self.game))
        self.assertIn(f"The app uses the 1 save file already in {disk}/Fake Game.", self.done()["summary"]["next_steps"][0])

    def test_saves_of_the_windows_game_that_arent_used(self):
        """There are others already. Every command says so, and how to use them."""
        (self.game / "save9").write_text("from Windows")
        self.before = self.contents(self.game)
        self.engine.seed = [self.game / "save9"]
        folder = saves.expand("~/Library/Application Support/Game Transfer/Saves/Fake Game")
        folder.mkdir(parents=True)
        (folder / "save1").write_text("mine")
        text = "The saves of the Windows game (1 save file) aren't used"
        program = self.game / "Game.exe"  # not its folder: that may have another program with saves of its own
        way = f" saves '{program}' --use '{self.game}'"
        checked = preflight.preflight(program)
        now = checked["game"]["saves"]
        self.assertEqual((now["files"], now["other_saves"]), (1, str(self.game)))
        self.assertEqual(now["message"].partition(",")[0], text)
        with mock.patch.dict(os.environ, {"GAMETRANSFER_LANG": "en"}):
            self.assertRegex(preflight.readable(checked, program), f"(?s){re.escape(text)}.*{re.escape(way)}\n")
        convert.convert(program, self.out, emit=self.events.append, test="off")
        done = self.done()
        self.assertEqual((done["saves"]["files"], done["saves"]["other_saves"]), (1, str(self.game)))
        self.assertEqual([said.partition(",")[0] for said in done["summary"]["whats_missing"]], [text])
        self.assertTrue(done["summary"]["next_steps"][1].endswith(way), done["summary"])
        self.assertIn(way, Path(done["report_md"]).read_text())
        self.assertEqual([e["message"].partition(",")[0] for e in self.events if e["event"] == "warning"], [text])
        said = []
        self.events.clear()
        run.play(program, emit=self.events.append, log=said.append)
        self.assertEqual([e["message"].partition(",")[0] for e in self.events if e["event"] == "warning"], [text])
        self.assertTrue(any(line.endswith(way) for line in said), said)
        self.assertEqual(sorted(os.listdir(folder)), ["played", "save1"])

    def test_saves_that_are_there_already(self):
        """The user is told when the app will use other saves than those it had until now."""
        disk, folder = self.tmp / "disk", saves.expand("~/Library/Application Support/Game Transfer/Saves/Fake Game")
        disk.mkdir()
        folder.mkdir(parents=True)
        (folder / "a").write_text("from another Mac")
        run.play(self.game, disk)
        saves.reset("~/Library/Application Support/Game Transfer/Saves/Fake Game")
        for place, text in ((folder, "played on here"), (disk / "Fake Game", "played on there")):
            (place / "a").write_text(text)
        self.convert(saves_to=disk, test="off")
        self.assertTrue(any("The game now uses the 2 save files already in" in w for w in self.done()["summary"]["whats_missing"]))

    def test_what_the_report_says_about_saves(self):
        for more, said in (({"files": 2}, "The app uses the 2 save files already in /x/A. "),
                           ({"files": 0}, "Saves are kept in /x/A. "),
                           ({"files": 0, "problem": "The disk is gone."}, "The disk is gone.")):
            report = {"result": "built", "saves": {"location": "/x/A", "problem": None, **more}}
            self.assertEqual(reports.summary(report)["next_steps"][0].partition("That")[0], said)

    def test_saves_in_the_windows_games_folder(self):
        for chosen in (self.game, self.game / "saves"):
            with self.assertRaisesRegex(InputError, "outside the game's folder"):
                self.convert(saves_to=chosen)
            with self.assertRaisesRegex(InputError, "outside the game's folder"):
                run.play(self.game, chosen)

    def test_a_save_folder_that_cant_be_used_stops_at_once(self):
        with self.assertRaises(InputError):
            self.convert(saves_to="/System/nowhere")
        self.assertEqual((self.done()["result"], self.left()), ("failed", []))

    # ---- not built --------------------------------------------------------------------------------------------------
    def test_nothing_is_overwritten(self):
        self.convert(test="off")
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
        self.assertEqual(self.convert(test="off")["result"], "built")

    def test_which_reports_may_be_replaced(self):
        self.convert(test="off")
        shutil.move(str(self.out / "Fake Game.app"), str(self.tmp / "Fake Game.app"))  # the user moved the app away
        with self.assertRaisesRegex(FileExistsError, "test-mode exists already"):
            self.convert(test="off")
        shutil.rmtree(self.out / "Fake Game-test-mode")
        self.assertEqual(self.convert(test="off")["result"], "built")
        shutil.rmtree(self.out)
        self.out.mkdir()
        for name in ("Fake Game-report.json", "Fake Game-report.md"):
            (self.out / name).write_text('{"result": "the user\'s own"}')
            with self.assertRaisesRegex(FileExistsError, "exists already"):
                self.convert(test="off")
            (self.out / name).write_text("")  # what a full disk can leave
        self.assertEqual(self.convert(test="off")["result"], "built")

    def test_a_full_disk(self):
        """Copying a game of thousands of files must not give a message with a line for each."""
        real = subprocess.run

        def full(command, **options):
            if command[0] == "/bin/cp":
                return subprocess.CompletedProcess(command, 1, b"", said)
            return real(command, **options)
        errors = shutil.Error([(f"/a/{i}", f"/b/{i}", "[Errno 5] Input/output error") for i in range(3000)])
        for said, error, expected, kind in ((b"cp: x: No space left on device\n", None, "enough free space", "space"),
                                            (b"cp: x: whatever\n", errors, "/a/0 couldn't be copied", "conversion")):
            (self.game / "folder").mkdir(exist_ok=True)
            (self.game / "folder/x").write_text("x")
            self.before = self.contents(self.game)
            self.engine.more = ["folder"]
            with mock.patch("gametransfer.macapp.subprocess.run", full), \
                    mock.patch("gametransfer.macapp.shutil.copytree", side_effect=error), \
                    mock.patch("gametransfer.macapp.shutil.copy2"), mock.patch("gametransfer.macapp.unlock"):
                with self.assertRaises((OSError, TransferError)):
                    self.convert(test="off")
            done = self.done()
            self.assertIn(expected, done["message"])
            self.assertLess(len(done["message"] + done["headline"]), 500)
            self.assertEqual(json.loads(Path(done["report_json"]).read_text())["error"]["kind"], kind)

    def test_a_disk_that_is_too_full_for_signing(self):
        """codesign writes a program anew, and speaks of an "internal error" when there is no room for that."""
        real, usage = subprocess.run, shutil.disk_usage("/")

        def codesign(command, **options):
            if command[0] == "/usr/bin/codesign":
                return subprocess.CompletedProcess(command, 1, "", "x: internal error in Code Signing subsystem")
            return real(command, **options)
        (self.game / "program").write_bytes(struct.pack("<II", 0xFEEDFACF, 0x0100000C) + bytes(3 << 20))
        self.engine.more, self.before = ["program"], self.contents(self.game)
        for free, said, kind in ((6 << 20, "enough free space", "space"), (8 << 20, "could not sign", "tool")):
            with mock.patch("gametransfer.macapp.subprocess.run", codesign), \
                    mock.patch("gametransfer.macapp.shutil.disk_usage", return_value=usage._replace(free=free)):
                with self.assertRaises((OSError, TransferError)):
                    self.convert(test="off")
            done = self.done()
            self.assertIn(said, done["message"])
            self.assertEqual(json.loads(Path(done["report_json"]).read_text())["error"]["kind"], kind)

    def test_errors_of_macos_in_plain_words(self):
        for exc, said in ((PermissionError(13, "Permission denied", "/x/y: z"), "Permission denied"),
                          ("[Errno 13] Permission denied: '/x/y: z'", "Permission denied"),
                          ("[Errno 5] Input/output error", "Input/output error"),
                          (ValueError("The file [Errno 5] is: 'x'"), "The file [Errno 5] is: 'x'")):
            self.assertEqual(reason(exc), said)
        # Python writes a name with an apostrophe in other quotes, and two names when something is moved
        for names in (("/Tom's Disk/x",), ("/Tom's Disk/x", None, "/Tom's Disk/y"), ("/a", None, "/Tom's Disk/y")):
            exc = PermissionError(13, "Permission denied", *names)
            self.assertEqual([reason(exc), reason(str(exc))], ["Permission denied"] * 2)

    def test_nobody_listens_when_everything_is_in_place(self):
        """Then the report must not say that it failed."""
        real, self.events = self.events, mock.Mock()
        for number, stage in enumerate(("report", "assemble")):
            def emit(event):
                if event.get("stage") == stage or real and real[-1].get("stage") == stage:
                    real.append(event)
                    raise BrokenPipeError(errno.EPIPE, "Broken pipe")
            out = self.tmp / f"out{number}"
            if stage == "report":
                self.assertEqual(convert.convert(self.game, out, test="off", emit=emit)["result"], "built")
            else:
                self.assertRaises(BrokenPipeError, convert.convert, self.game, out, test="off", emit=emit)
            report = json.loads((out / "Fake Game-report.json").read_text())
            self.assertEqual((report["result"], (out / "Fake Game.app").exists()),
                             ("built", True) if stage == "report" else ("failed", False))

    def test_an_output_folder_with_a_very_long_path(self):
        """No link can be made there either, but it's not the disk's fault."""
        inside, length = self.tmp, 1021 - len(f"/{convert.WORK}{os.getpid()}")  # the work folder still fits in 1023
        while len(str(inside)) < length:
            inside = inside / ("x" * min(200, length - len(str(inside)) - 1))
        with self.assertRaisesRegex(InputError, "^The output folder can't be used: File name too long.$"):
            convert.convert(self.game, inside, test="off")

    def test_what_went_wrong_is_said_once(self):
        """The headline says that it failed, the message why."""
        for exc, headline, message in (
                (ToolError("No Mac program. Try later.", "x"), "Conversion failed.", "No Mac program. Try later."),
                (PermissionError(errno.EACCES, "Permission denied", str(Path.home() / "Games/x")), "Conversion failed.",
                 "~/Games/x can't be used: Permission denied."),
                (OSError("something"), "Conversion failed.", "something"),
                (KeyError("x"), "Conversion failed: something unexpected went wrong.", "KeyError: 'x'")):
            self.assertEqual(convert.explain(exc)[1:], (headline, message))

    def test_a_report_is_written_as_a_whole(self):
        with mock.patch("gametransfer.report.text", side_effect=OSError(errno.ENOSPC, "No space left on device")):
            self.assertEqual(self.convert(test="off")["result"], "built")
        self.assertEqual(self.left(), ["Fake Game-test-mode", "Fake Game.app"])

    def test_cancelling_leaves_nothing(self):
        def cancel():
            raise KeyboardInterrupt
        self.engine.during = cancel
        with self.assertRaises(KeyboardInterrupt):
            self.convert()
        self.assertEqual((self.done()["headline"], self.left()), ("Conversion cancelled.", []))

    def test_cancelling_before_any_line(self):
        """Everything is there or nothing: the app, what was made on the way, the saves' new place."""
        disk, place, results = self.tmp / "disk", self.home / "Library/Application Support/Game Transfer/Saves", set()
        (self.game / "save9").write_text("from Windows")
        self.engine.seed, self.before = [self.game / "save9"], self.contents(self.game)
        with mock.patch("gametransfer.macapp.sign"):  # it takes long
            for step in itertools.count(1):
                disk.mkdir()
                came = fixtures.stopped(lambda: self.convert(test="off", saves_to=disk), step, functions={
                    "convert", "_remove", "_saves", "_moved", "check", "_writable", "move", "connect", "_write", "seed"})
                found = len(self.left()), sorted(str(p.relative_to(disk)) for p in disk.rglob("*")), \
                    os.path.lexists(place / "Fake Game")
                self.assertIn(found, ((0, [], False),
                                      (4, [".game-transfer.json", "Fake Game", "Fake Game/save9"], True)), step)
                results.add(found[0])
                for folder in (self.out, disk, self.home / "Library"):
                    shutil.rmtree(folder, ignore_errors=True)
                if not came:
                    break
        self.assertEqual(results, {0, 4})
        self.assertGreater(step, 100)

    def test_a_cancel_that_has_to_wait(self):
        before = {number: signal.getsignal(number) for number in cancel.SIGNALS}
        self.addCleanup(lambda: [signal.signal(*pair) for pair in before.items()])
        done = []

        def work(last, number=signal.SIGTERM):
            done.clear()
            with cancel.later(last):
                with cancel.later():
                    signal.raise_signal(number)
                done.append("this")
            done.append("more")
        cancel.on_signals()
        self.assertRaises(KeyboardInterrupt, work, False)
        self.assertEqual(done, ["this"])
        signal.raise_signal(signal.SIGTERM)  # there is only one: the clean-up goes on
        cancel.on_signals()
        work(True)
        signal.raise_signal(signal.SIGTERM)
        self.assertEqual(done, ["this", "more"])
        signal.signal(signal.SIGINT, signal.default_int_handler)  # used as a function, Ctrl-C is the caller's
        self.assertRaises(KeyboardInterrupt, work, True, signal.SIGINT)

    def test_cancelling_play_before_any_line(self):
        nap = NAP.replace("45.", "0.44")
        temporary, self.engine.play = self.tmp / "temporary", f"exec {nap}"
        for step in itertools.count(1):
            temporary.mkdir()
            with mock.patch("tempfile.tempdir", str(temporary)):
                came = fixtures.stopped(lambda: run.play(self.game), step, functions={"play", "start", "stop"})
            self.assertEqual((list(temporary.iterdir()), self.running(nap)), ([], ""), step)
            temporary.rmdir()
            if not came:
                break
        self.assertGreater(step, 40)

    def test_cancelling_during_the_test_start(self):
        with mock.patch("gametransfer.boot.boot_test", side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                self.convert()
        self.assertEqual(self.left(), [])

    def test_cancelling_at_the_very_end(self):
        """Either everything is there and reported, or nothing is left. (The app's Cancel button can be that late.)"""
        for number in range(5):
            events, code = self.in_a_process("convert", {}, [str(self.out), "--test", "off"],
                                             lambda e: e.get("stage") == "report", signal.SIGINT)
            built = events[-1]["result"] == "built"
            self.assertEqual((code, len(self.left())), (0, 4) if built else (2, 0), events[-1])
            shutil.rmtree(self.out, ignore_errors=True)

    def test_a_terminal_window_that_is_closed(self):
        """The game is stopped and everything tidied up, as with Ctrl-C."""
        events, code = self.in_a_process("convert", {"body": f"exec {NAP}"}, [str(self.out), "--test", "window"],
                                         lambda e: "est-starting" in e.get("message", ""), signal.SIGHUP)
        self.assertEqual((events[-1]["headline"], code, self.left()), ("Conversion cancelled.", 2, []))
        disk = self.tmp / "disk"
        disk.mkdir()
        for options in ([], ["--saves", str(disk)]):
            events, code = self.in_a_process("run", {"play": f"exec {NAP}"}, options,
                                             lambda e: e["event"] == "playing", signal.SIGHUP)
            self.assertEqual((events[-1]["headline"], code), ("The game was closed.", 0))
            self.assertEqual(self.running(NAP), "")
        self.assertIn("Fake Game", os.listdir(disk))

    def test_nohup(self):
        events, code = self.in_a_process(
            "convert", {}, [str(self.out), "--test", "off"], lambda e: e.get("message") == "Getting it", signal.SIGHUP,
            preexec_fn=lambda: signal.signal(signal.SIGHUP, signal.SIG_IGN))
        self.assertEqual((events[-1]["result"], code), ("built", 0))

    def test_work_folders_left_by_a_crash(self):
        self.out.mkdir()
        dead, alive, young = [self.out / f"{convert.WORK}{pid}" for pid in (999999, os.getppid(), 999998)]
        for folder in (dead, alive, young):  # young: another Mac could be at work on this disk
            folder.mkdir()
            if folder is not young:
                os.utime(folder, (time.time() - 7200,) * 2)
        self.convert(test="off")
        self.assertEqual([f.exists() for f in (dead, alive, young)], [False, True, True])

    def test_not_supported(self):
        self.engine.problems = ["It is encrypted."]
        self.assertEqual(self.convert()["result"], "unsupported")
        done = self.done()
        self.assertEqual((done["result"], done["message"], done["app"]), ("unsupported", "It is encrypted.", None))
        out = preflight.preflight(self.game)
        self.assertEqual((out["ok"], out["can_override"], out["blockers"]), (False, False, ["It is encrypted."]))
        self.assertFalse(out["game"]["can_run"])

    def typed(self, module, *args, screen=None, language="en"):
        """One of the commands as in Terminal: (exit code, the lines on the screen)."""
        screen = screen or io.StringIO()
        with redirect_stdout(screen), redirect_stderr(screen), mock.patch.object(cancel, "on_signals"), \
                mock.patch.dict(os.environ, {"GAMETRANSFER_LANG": language, "GAMETRANSFER_COMMAND": "~/gt"}):
            code = module.main([str(arg) for arg in args])
        return code, screen.getvalue().splitlines()

    def test_the_steps_for_what_is_missing(self):
        """What to do is said wherever something is missing: in the list, by both commands, and in the report."""
        steps = ["Copy the folder X to ~/rtp.", "More about this: https://x.invalid/rtp"]
        self.engine.needs_ = [Need("rtp", "Pictures", "package", "missing", "The package X isn't here.", action=Action(
            "fake-rtp", "Add It…", steps[0], url="https://x.invalid/rtp", accept_extensions=["zip"]))]
        without = "Can be converted without the parts above (--allow-missing-packages)."
        code, said = self.typed(preflight, self.game)
        self.assertEqual((code, said[1:5], said[-1]), (1, [
            "  [missing] Pictures: The package X isn't here.", *["      " + step for step in steps],
            "      To add the file: '~/gt' check --install-package fake-rtp FILE"], without))
        code, said = self.typed(convert, self.game, self.out)
        self.assertEqual((code, said[-4:]), (2, ["Not converted: The package X isn't here.",
                                                 *["- " + step for step in steps], without]))
        self.assertIn(f"- {steps[0]}\n- {steps[1]}\n", (self.out / "Fake Game-report.md").read_text())
        with self.assertRaises(TransferError):
            self.convert()
        self.assertEqual((self.done()["message"], self.done()["summary"]["next_steps"]),
                         ("The package X isn't here.", steps))
        code, said = self.typed(run, self.game)  # it may do without
        self.assertEqual((code, said[1:4]), (0, ["The package X isn't here.", *steps]))
        report = self.convert(allow_missing=True, test="off")
        self.assertEqual(report["summary"]["next_steps"][1:3], steps)

    def test_the_steps_for_what_it_cant_do_without(self):
        """Then all that is missing is said at once. For playing, only what stops it."""
        def need(id_, kind, status, text, step=None):
            return Need(id_, id_.title(), kind, status, text, action=step and Action("tool", "Do It", step))
        self.engine.needs_ = [need("engine", "engine", "missing", "It has to be built.", "Run x.sh."),
                              need("sound", "plugin", "unsupported", "There is no sound."),
                              need("pictures", "package", "missing", "The package isn't here.", "Copy it."),
                              need("rosetta", "tool", "ready", "It is here.", "Install it.")]
        code, said = self.typed(preflight, self.game)
        self.assertEqual((code, said[1:7], said[-1]), (1, [
            "  [missing] Engine: It has to be built.", "      Run x.sh.", "  [not possible] Sound: There is no sound.",
            "  [missing] Pictures: The package isn't here.", "      Copy it.", "  [ok] Rosetta: It is here."],
            "Can't be converted."))
        texts = ["It has to be built.", "The package isn't here.", "There is no sound."]
        code, said = self.typed(convert, self.game, self.out)
        self.assertEqual((code, said[-6:]), (1, ["Fake Game can't be converted.",
                                                 *["- " + text for text in (*texts, "Run x.sh.", "Copy it.")]]))
        self.convert()
        self.assertEqual((self.done()["message"], self.done()["summary"]["next_steps"]),
                         (" ".join(texts), ["Run x.sh.", "Copy it."]))
        self.assertEqual(self.typed(run, self.game), (1, ["[inspect] Looking at the game", "It has to be built.",
                                                          "- Run x.sh."]))

    def test_how_far_it_is(self):
        """That is one line below the messages, only in Terminal, and gone at the end. A download says nothing else."""
        for module, args, number in (
                (convert, [self.game, self.out, "--test", "off"], "24%"), (run, [self.game], "49%")):
            code, said = self.typed(module, *args)
            self.assertEqual((code, [line for line in said if "%" in line]), (0, []))
            shutil.rmtree(self.out)
            screen = Terminal()
            self.assertEqual(self.typed(module, *args, screen=screen)[0], 0)
            self.assertEqual(screen.seen[-1], [*said, ""])
            self.assertIn(["[tools] Getting it", number], [lines[-2:] for lines in screen.seen])

    def test_what_is_said_in_chinese(self):
        """Line by line on the command line. The app's details have the same, from the events and from the log."""
        (self.game / "saved").write_text("1")
        self.before = self.contents(self.game)
        self.engine.seed, self.engine.note = [self.game / "saved"], "The game was closed."
        _code, said = self.typed(convert, self.game, self.out, "--test", "off", language="zh-Hans")
        self.assertEqual(said[:-3], [
            "[inspect] 正在识别游戏", "[inspect] Fake Game: Fake Engine 1.0 (里面有 fake.dat)",
            "[tools] 正在准备 Fake Engine 的 Mac 版引擎", "[tools] 正在获取", "[assemble] 正在组装 Mac App",
            "[assemble] 正在为这台 Mac 签名", "[boot_test] 跳过试运行", "[boot_test] 试运行 (已跳过): 已关闭试运行。",
            "[boot_test] 已复制 Windows 版游戏自带的存档。", "[boot_test] 注意：游戏已关闭。", "[report] 正在写报告"])
        shutil.rmtree(self.out)
        with redirect_stderr(io.StringIO()) as log, mock.patch.object(convert, "json_events", lambda: self.events.append), \
                mock.patch.object(cancel, "on_signals"), mock.patch.dict(os.environ, {"GAMETRANSFER_LANG": "zh-Hans"}):
            convert.main([str(self.game), str(self.out), "--test", "off", "--progress-json"])
        self.assertEqual(log.getvalue().splitlines(), [  # nothing that the events say
            "[inspect] Fake Game: Fake Engine 1.0 (里面有 fake.dat)"])
        self.assertEqual([e["message"] for e in self.events if e["event"] == "warning"], [self.engine.note])

    def test_nothing_is_said_twice(self):
        """Other saves are used, and the game stops at once: on the command line, and in the app's details, which have the
        events and the log."""
        self.engine.play = "echo oh; echo no; exit 3"
        mine = saves.expand(saves.BASE + "/Fake Game")
        for number, (module, *args) in enumerate(2 * [(convert, "--test", "off"), (run,)]):
            shutil.rmtree(mine.parent, ignore_errors=True)
            shutil.rmtree(self.out, ignore_errors=True)
            for place in mine, self.tmp / f"{number}/Fake Game":
                place.mkdir(parents=True)
                (place / f"in {place.parent.name}").write_text("x")
            args = [self.game, *([self.out] if module is convert else []), *args, "--saves", self.tmp / str(number)]
            if number > 1:
                self.events.clear()
                with mock.patch.object(convert, "json_events", lambda: self.events.append):
                    said = self.typed(module, *args, "--progress-json")[1]
                self.assertEqual([e["message"][:12] for e in self.events if e["event"] == "warning"], ["The game now"])
                self.assertNotIn("The game now", "".join(said))
            else:
                said = self.typed(module, *args)[1]
                self.assertEqual(len([line for line in said if line.startswith("[") and "The game now" in line]), 1, said)
                if module is run:
                    self.assertEqual(said[-3:], ["oh", "no", "The game closed right after it was started."])

    def test_which_engine_a_package_is_for(self):
        self.engine.PACKAGES = ("fake-sounds",)
        self.engine.install_package = lambda kind, path: {"ok": True, "kind": kind}
        other = types.SimpleNamespace(PACKAGES=("x",), install_package=lambda kind, path: self.fail("asked the wrong one"))
        with mock.patch("gametransfer.engines.backends", lambda: [other, self.engine]):
            self.assertTrue(preflight.install_package("fake-sounds", "x.zip")["ok"])
            with self.assertRaisesRegex(InputError, "needs a package called y"):
                preflight.install_package("y", "x.zip")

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
        report = self.convert(allow_missing=True, test="off")
        self.assertEqual(report["result"], "built")
        self.assertIn("The plugin has no Mac version.", report["summary"]["whats_missing"])

    def test_the_game_folder_is_no_output_folder(self):
        (self.tmp / "link").symlink_to(self.game)
        for folder in (self.game, self.game / "apps", self.tmp / "X.app/Contents", self.tmp / "the game/apps",
                       self.tmp / "link/apps"):
            with self.assertRaises(InputError):
                convert.convert(self.game, folder, emit=self.events.append)
            self.assertFalse((self.game / "apps").exists())
        unknown = self.tmp / "Unknown"
        unknown.mkdir()
        (unknown / "data.win").write_bytes(b"FORM")
        (unknown / "Hero.exe").write_bytes(fixtures.exe())
        with self.assertRaises(InputError):
            convert.convert(unknown, unknown / "apps", emit=self.events.append)
        self.assertEqual(sorted(p.name for p in unknown.iterdir()), ["Hero.exe", "data.win"])

    def test_a_disk_that_isnt_connected(self):
        disks = self.tmp / "Volumes"
        disks.mkdir()
        disks.chmod(0o555)
        self.addCleanup(disks.chmod, 0o755)
        text = "can't be reached now: there is no disk called USB. Connect it, or check its name."
        with mock.patch("gametransfer.model.DISKS", disks):
            with self.assertRaisesRegex(InputError, re.escape(f"{disks}/USB/Games {text}")):
                convert.convert(self.game, disks / "USB/Games", emit=self.events.append)
            self.assertIn(text, self.done()["message"])
            with self.assertRaisesRegex(InputError, re.escape(f"{disks}/USB/Game.exe {text}")):
                preflight.preflight(disks / "USB/Game.exe")

    def test_links_in_the_games_folder(self):
        """People move big folders to another disk and leave a link. What is there belongs to them and isn't touched."""
        far = self.tmp / "big disk/movies"
        far.mkdir(parents=True)
        (far / "intro.mp4").write_text("a movie")
        note = ["/usr/bin/xattr", "-w", "com.apple.metadata:kMDItemFinderComment", "mine", str(far / "intro.mp4")]
        subprocess.run(note, check=True)
        (self.game / "movies").symlink_to(far)
        (self.game / "one.mp4").symlink_to(far / "intro.mp4")
        self.before = self.contents(self.game)
        self.engine.more = ["movies", "one.mp4"]
        app = Path(self.convert(test="off")["app"])
        for name in ("movies/intro.mp4", "one.mp4"):
            self.assertEqual((app / "Contents/Resources" / name).read_text(), "a movie")
        self.assertFalse((app / "Contents/Resources/movies").is_symlink())
        kept = subprocess.run(["/usr/bin/xattr", str(far / "intro.mp4")], capture_output=True, text=True).stdout
        self.assertIn("FinderComment", kept)
        (app / "Contents/Resources/again.mp4").symlink_to(far / "intro.mp4")
        with self.assertRaises(ToolError):
            macapp.sign(app)
        self.assertEqual(subprocess.run(["/usr/bin/xattr", str(far / "intro.mp4")], capture_output=True, text=True).stdout, kept)
        shutil.rmtree(self.out)
        (self.game / "data").mkdir()
        (self.game / "data/inner").symlink_to(far)
        self.engine.more = ["data"]
        self.before = self.contents(self.game)
        with self.assertRaisesRegex(TransferError, "a link to another place: inner leads to"):
            self.convert(test="off")

    def test_a_report_that_cant_be_written_doesnt_spoil_the_app(self):
        with mock.patch("gametransfer.report.write", side_effect=OSError(28, "No space left on device")):
            self.convert(test="off")
        done = self.done()
        self.assertEqual((done["result"], done["report_md"], Path(done["app"]).is_dir()), ("built", None, True))

    # ---- the rest ---------------------------------------------------------------------------------------------------
    def test_play(self):
        code, lines, _seconds = run.play(self.game, emit=self.events.append)
        self.assertEqual((code, lines), (0, ["hi"]))
        self.assertEqual(self.events[-1]["event"], "playing")
        folder = self.home / "Library/Application Support/Game Transfer/Saves/Fake Game"
        self.assertEqual((folder / "played").read_text(), "data")

    def test_what_there_is_to_know_about_the_saves(self):
        """Said when the game starts without saves of its own or gets some from Windows, not each time it is played."""
        (self.game / "save9").write_text("from Windows")
        self.before = self.contents(self.game)
        self.engine.note, folder = "Those in www/save weren't taken.", saves.expand(saves.BASE + "/Fake Game")
        for seed, there, expected in (([], None, 1), ([], "played", 0), ([self.game / "save9"], "config.ini", 1)):
            shutil.rmtree(folder, ignore_errors=True)
            if there:
                folder.mkdir()
                (folder / there).write_text("x")
            self.engine.seed, said = seed, []
            self.events.clear()
            run.play(self.game, emit=self.events.append, log=said.append)
            told = [e["message"] for e in self.events if e["event"] == "warning"]
            self.assertEqual((told, said.count(self.engine.note)), ([self.engine.note] * expected, 0), there)

    def test_playing_is_stopped_with_everything_it_started(self):
        self.engine.run = lambda *a: RunSpec(["/bin/sh", "-c", f"(exec {NAP}) & echo on; exec {NAP}"])
        code, lines, _seconds = run.play(self.game, limit=1)
        self.assertEqual((code, lines), (None, ["on"]))
        self.assertEqual(self.running(NAP), "")

    def test_how_long_a_game_ran(self):
        """The first start gets the engine, which can take minutes. That a game broke at once has to be noticed then, too."""
        self.engine.slow, self.engine.play = 1.5, "exit 134"
        code, _lines, seconds = run.play(self.game)
        self.assertEqual((code, seconds < 1), (134, True))

    def test_cancelling_before_the_game_starts(self):
        events, code = self.in_a_process("run", {"slow": 20}, [], lambda e: e.get("message") == "Getting it",
                                         signal.SIGTERM)
        self.assertEqual((events[-1]["result"], events[-1]["headline"], code),
                         ("failed", "Cancelled before the game was started.", 2))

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
        self.assertEqual(plain_text("Star \ud83c \x07 of"), "Star of")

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
                app = Path(self.convert(test="off")["app"])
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
        app = Path(self.convert(test="off")["app"])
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
            with self.assertRaisesRegex(InputError, "it has no links"):
                self.convert()
        self.assertEqual([n for n in self.left() if "report" not in n], [])

    def test_identifiers_are_plain_ascii(self):
        for title in ("なつまじょ", "Ünder", "A B", "", "🎮"):
            self.assertRegex(macapp.identifier("rpgmaker-mv", title), r"^local\.gametransfer\.rpgmakermv\.[a-z0-9]+$")
        self.assertNotEqual(macapp.identifier("x", "なつ"), macapp.identifier("x", "はる"))


class BackendTests(unittest.TestCase):
    """What holds for the backends of all engines, with a made-up game of each."""

    def test_no_engine_says_supported_yet(self):
        """That means: a real game was converted, started and played (README.md). A new backend has to say it itself."""
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(os.path.realpath(tmp))
            test_rpgmaker_mv.mv_game(tmp / "mv")
            test_rpgmaker_mv.mz_game(tmp / "mz")
            test_rpgmaker_mv.nw_game(tmp / "nw")
            for maker in (2000, 2003):
                test_rpgmaker_2k.make(tmp / str(maker), maker)
            for version, (_library, ending, _archive) in test_rpgmaker_rgss.KINDS.items():
                test_rpgmaker_mv.put(tmp / f"rgss{version}", {
                    "Game.exe": fixtures.exe(), "Game.ini": test_rpgmaker_rgss.ini(version),
                    f"Data/Scripts.{ending}": test_rpgmaker_rgss.scripts(Main="x = 1")})
            (tmp / "Summer.exe").write_bytes(test_godot.embedded(test_godot.game()))
            test_rpgmaker_mv.put(tmp / "unity", {"Star_Data/globalgamemanagers": "2021.3.5f1", "Star.exe": b"MZ"})
            games = [detect.identify(path)[0] for path in sorted(tmp.iterdir())]
        engines_ = {id_ for backend in engines.backends() for id_ in (backend.ID, *getattr(backend, "ALSO", ()))}
        self.assertEqual({game.engine: game.support for game in games}, dict.fromkeys(engines_, "experimental"))
        self.assertEqual(Game("new", "New Engine", "A Game", Path("/")).support, "experimental")


def _strict(profile):
    """The protection without the exception for macOS's temporary folders, where everything is in these tests."""
    out = profile.replace('(subpath "/private/var/folders") (subpath "/private/var/tmp") (subpath "/private/tmp")', "")
    assert out != profile
    return out


def _gradient():
    from gametransfer.icons import png
    return png(64, 64, b"".join(bytes((x * 4, y * 4, 0, 255)) for y in range(64) for x in range(64)))


if __name__ == "__main__":
    unittest.main()
