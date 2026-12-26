"""The bridge to the Unity backend, with a stand-in for game-porter that sends the same events."""
import json
import os
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from gametransfer import convert, detect, preflight, python, saves
from gametransfer.engines import unity
from gametransfer.model import Source, ToolError

NEWER_PYTHON = python.find((3, 10))
STAND_IN = '''
import json, os, sys, time
from pathlib import Path
data, out = Path(sys.argv[1]), Path(sys.argv[2])
def say(**event): print(json.dumps(event), flush=True)
mode = (data / "mode").read_text() if (data / "mode").is_file() else "built"
print("a note", file=sys.stderr)
say(event="stage", stage="code", message="Translating", progress=0.5)
if mode == "crash":
    print("Traceback: boom", file=sys.stderr); sys.exit(1)
if mode == "slow":
    (out / ".MyGame-work").mkdir()
    try:
        time.sleep(60)
    except KeyboardInterrupt:
        (out / ".MyGame-work").rmdir()
        say(event="done", result="failed", headline="Conversion cancelled.", message="", app=None, report_md=None,
            report_json=None, evidence=None, attention=False, existing_saves=[], test_mode=None)
        sys.exit(2)
app = out / "MyGame.app/Contents"
(app / "Resources/Data").mkdir(parents=True)
(app / "Resources/Data/app.info").write_text("ACME\\nMy Game\\n")
(app / "Info.plist").write_text("""<?xml version="1.0"?><plist version="1.0"><dict><key>CFBundleName</key>
<string>My Game</string><key>CFBundleIdentifier</key><string>local.gameporting.acme.mygame</string></dict></plist>""")
report = {"profile": {"company": "ACME", "product": "My Game", "unity": "2021.3.5f1"}, "options": sys.argv[3:],
          "bundle_identifier": "local.gameporting.acme.mygame", "summary": {"next_steps": ["Play it."]},
          "validation": {"boot_test": {"wrote_own_folder": mode == "own", "wrote_real_save_locations": [],
                         "own_save_folder": "~/Library/Application Support/local.gameporting.acme.mygame"}}}
(out / "MyGame-report.json").write_text(json.dumps(report))
say(event="done", result="built", headline="ok", message="", app=str(app.parent), report_md=None,
    report_json=str(out / "MyGame-report.json"), evidence="built", attention=False, existing_saves=[], test_mode=None)
'''


class UnityTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(os.path.realpath(tmp.name))
        self.data, self.out = self.tmp / "game/My Game_Data", self.tmp / "out"
        self.data.mkdir(parents=True)
        (self.tmp / "home").mkdir()
        (self.data / "app.info").write_text("ACME\nMy Game\n")
        (self.data / "globalgamemanagers").write_bytes(bytes(48) + b"2021.3.5f1\0" + bytes(99))
        (self.data.parent / "My Game.exe").write_bytes(b"MZ")
        code = self.tmp / "unity/converter/gameport"
        code.mkdir(parents=True)
        (code / "__init__.py").write_text("")
        (code / "convert.py").write_text(STAND_IN)
        (code / "preflight.py").write_text(
            "import json, sys; print(json.dumps({'ok': True, 'can_override': False, 'requirements': [], 'blockers': [],"
            "'missing_packages': [], 'unsupported_packages': [], 'warnings': [], 'args': sys.argv[1:],"
            "'game': {'product': 'My Game', 'company': 'ACME', 'unity': '2021.3.5f1', 'backend': 'mono'}}))")
        self.env = {"HOME": str(self.tmp / "home"), "GAMETRANSFER_UNITY_DIR": str(self.tmp / "unity"),
                    "GAMETRANSFER_DATA_DIR": str(self.tmp / "data"), "GAMETRANSFER_UNITY_PYTHON": sys.executable}
        for patch in (mock.patch.dict(os.environ, self.env),
                      mock.patch("gametransfer.python.find", lambda *versions: sys.executable)):
            patch.start()
            self.addCleanup(patch.stop)
        self.events = []

    def convert(self, mode="built", **options):
        (self.data / "mode").write_text(mode)
        return convert.convert(self.data.parent, self.out, emit=self.events.append, **options)

    def test_recognised(self):
        for chosen in (self.data, self.data.parent, self.data.parent / "My Game.exe", self.tmp / "game"):
            game = unity.inspect(Source(chosen))
            self.assertEqual((game.title, game.company, game.engine_version, game.facts["backend"]),
                             ("My Game", "ACME", "2021.3.5f1", "mono"), chosen)
        (self.data.parent / "GameAssembly.dll").write_bytes(b"")
        self.assertEqual(unity.inspect(Source(self.data.parent)).facts["backend"], "il2cpp")

    def test_an_exe_picks_its_own_data(self):
        other = self.data.parent / "Other_Data"
        other.mkdir()
        (other / "app.info").write_text("ACME\nOther\n")
        (other / "globalgamemanagers").write_bytes(bytes(60))
        (self.data.parent / "Other.exe").write_bytes(b"MZ")
        self.assertEqual(unity.inspect(Source(self.data.parent / "Other.exe")).title, "Other")

    def test_preflight_passes_through(self):
        out = preflight.preflight(self.data.parent)
        self.assertEqual((out["ok"], out["game"]["engine"], out["game"]["unity"]), (True, "unity", "2021.3.5f1"))
        self.assertFalse(out["game"]["can_run"])
        added = preflight.install_package("steam", "/x/y")
        self.assertEqual(added["args"], ["--install-package", "steam", "/x/y", "--json"])

    def test_events_pass_through(self):
        report = self.convert(boot_test=False, allow_missing=True)
        self.assertEqual([e["event"] for e in self.events], ["stage", "stage", "done"])
        self.assertEqual(self.events[1]["stage"], "code")
        self.assertEqual(report["options"], ["--progress-json", "--no-boot-test", "--allow-missing-packages"])
        done = self.events[-1]
        self.assertEqual((done["result"], done["saves"]["folder"]),
                         ("built", "~/Library/Application Support/ACME/My Game"))
        self.assertEqual(done["summary"], {"what_we_did": [], "whats_missing": [], "next_steps": ["Play it."]})

    def test_saves_elsewhere(self):
        disk = self.tmp / "disk"
        disk.mkdir()
        self.convert("own", saves_to=disk)
        now = self.events[-1]["saves"]
        self.assertEqual(now["folder"], "~/Library/Application Support/local.gameporting.acme.mygame")
        self.assertEqual((now["location"], now["custom"]), (str(disk / "MyGame"), True))
        self.assertEqual(saves.of_app(self.out / "MyGame.app")[2], now["folder"])  # found again from the app alone

    def test_where_unity_keeps_saves(self):
        def folder(version):
            return unity.save_folder("C", "P", "local.x", version, self.tmp / "home").rsplit("/", 1)[1]
        self.assertEqual((folder("2021.3.5f1"), folder("6000.0.1f1"), folder("6000.3.1f1")), ("P", "local.x", "P"))
        (self.tmp / "home/Library/Application Support/unity.C.P").mkdir(parents=True)
        self.assertEqual(folder("2019.1.1f1"), "unity.C.P")

    def test_a_crash_of_the_other_process(self):
        with self.assertRaisesRegex(ToolError, "stopped unexpectedly") as caught:
            self.convert("crash")
        self.assertIn("boom", caught.exception.detail)
        self.assertEqual((self.events[-1]["event"], self.events[-1]["result"]), ("done", "failed"))

    @unittest.skipUnless(NEWER_PYTHON, "needs Python 3.10")
    def test_cancelling(self):
        (self.data / "mode").write_text("slow")
        env = dict(os.environ, GAMETRANSFER_UNITY_PYTHON=str(NEWER_PYTHON), PYTHONDONTWRITEBYTECODE="1",
                   PYTHONPATH=str(Path(convert.__file__).parents[1]))
        command = [sys.executable, "-m", "gametransfer.convert", self.data.parent, self.out, "--progress-json"]
        proc = subprocess.Popen(list(map(str, command)), env=env, text=True, stdout=subprocess.PIPE,
                                stderr=subprocess.DEVNULL)
        self.addCleanup(proc.stdout.close)
        work, until = self.out / ".MyGame-work", time.monotonic() + 20
        while not work.is_dir() and proc.poll() is None and time.monotonic() < until:
            time.sleep(0.05)
        proc.send_signal(signal.SIGTERM)
        events = [json.loads(line) for line in proc.stdout]
        self.assertEqual(proc.wait(timeout=20), 2)
        self.assertEqual([e["event"] for e in events].count("done"), 1)
        self.assertEqual((events[-1]["headline"], work.exists()), ("Conversion cancelled.", False))

    def test_the_whole_way_without_python(self):
        with mock.patch("gametransfer.python.find", lambda *versions: None):
            with self.assertRaisesRegex(ToolError, "Python 3.10"):
                self.convert()

    def test_not_a_unity_game(self):
        self.assertIsNone(unity.inspect(Source(self.tmp)))
        self.assertEqual(detect.identify(self.tmp / "game")[1], unity)


if __name__ == "__main__":
    unittest.main()
