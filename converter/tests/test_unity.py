"""The bridge to the Unity backend, with a stand-in for game-porter that sends the same events."""
import ast
import io
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

import fixtures
from test_language import template
from gametransfer import cancel, convert, detect, paths, preflight, python, saves
from gametransfer.engines import unity
from gametransfer.language import translate
from gametransfer.model import InputError, Source, ToolError, TransferError

NEWER_PYTHON = python.find((3, 10))
STAND_IN = '''
import json, os, signal, subprocess, sys, time
from pathlib import Path
data, out = Path(sys.argv[1]), Path(sys.argv[2])
def say(**event): print(json.dumps(event), flush=True)
mode = (data / "mode").read_text() if (data / "mode").is_file() else "built"
if mode in ("late", "deaf"):  # everything is finished but for the last words, or it hangs
    signal.signal(signal.SIGINT, signal.SIG_IGN)
    helper = subprocess.Popen(["/bin/sleep", "60"])
    (out / "pids").write_text(f"{os.getpid()} {helper.pid}")
print("a note", file=sys.stderr)
work = out / ".MyGame-work"
try:
    if mode == "slow": work.mkdir()
    print("Unpacking 3 files\\n[1]", flush=True)  # what one of its helper programs says
    say(event="stage", stage="code", message="Translating", progress=0.5)
    if mode in ("slow", "deaf"): time.sleep(60)
    if mode == "steps":
        say(event="stage", stage="code", message="Translating (2 of 3 parts)", progress=0.6)
        note = "Downloading Unity 2021.3.5f1's Mac player, Mac Build Support (Mono), once for this Unity version"
        say(event="stage", stage="tools", message=note, progress=0.1); print(note, file=sys.stderr)
        for text in " (about a minute)", " (1 of 3 parts)", ": less than a minute so far", ": 1 min so far":
            say(event="stage", stage="video", message="Preparing" + text, progress=0.5)
        say(event="stage", stage="boot_test", message="Starting it (a window opens)", progress=0.9)
        say(event="stage", stage="boot_test", message="It has started", progress=0.95)
        for name, step, text in ("shaders", "shader_check", "All work."), ("boot", "boot_test", "It ran."):
            say(event="check", name=name, state="passed", message=text)
            print(f"[{step}] state=passed, message={text}", file=sys.stderr)
        print("warning: Windows-only plug-in not included: Voice.dll. Features that need it are unavailable.\\nwarning: "
              "Compute shader not translated, left for Windows only: Fog. The game reports its kernels as missing on the "
              "Mac.\\nbuilt: MyGame.app", file=sys.stderr)
except KeyboardInterrupt:
    work.rmdir()
    say(event="done", result="failed", headline="Stopped.", message="", app=None, report_md=None,
        report_json=None, evidence=None, attention=False, existing_saves=[], test_mode=None)
    sys.exit(2)
if mode.startswith("failed "):
    say(event="done", result="failed", headline=mode[7:], message="No player found. Try again later.", app=None,
        report_md=None, report_json=None, evidence=None, attention=False, existing_saves=[], test_mode=None)
    sys.exit(2)
if mode == "crash":
    print("Traceback: boom", file=sys.stderr); sys.exit(1)
if mode == "late": time.sleep(0.5)
if mode == "whole": signal.pthread_sigmask(signal.SIG_BLOCK, [signal.SIGINT])  # from here on it's made and reported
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
        for chosen in (self.data, self.data.parent / "My Game.exe", self.data.parent / "Other.exe"):
            self.assertEqual(unity.inspect(Source(chosen)).problems, [], chosen)

    def test_two_games_in_one_folder(self):
        shutil.copytree(self.data, self.data.parent / "Demo_Data")
        game = unity.inspect(Source(self.data.parent))
        self.assertEqual((game.folder / "My Game_Data", game.problems), (self.data, []))  # Demo has no program
        (self.data.parent / "Demo.exe").write_bytes(b"MZ")
        problem = "This folder has more than one game: Demo, My Game. Choose one of them."
        self.assertEqual(preflight.preflight(self.data.parent)["blockers"], [problem])
        self.assertEqual((self.convert()["result"], self.events[-1]["message"]), ("unsupported", problem))
        self.assertFalse((self.out / "MyGame.app").exists())
        for program in ("Demo.exe", "My Game.exe"):
            (self.data.parent / program).unlink()
        self.assertEqual(unity.inspect(Source(self.data.parent)).problems, [problem])

    def test_unitys_chinese_edition(self):
        for version in ("2022.3.2f1c1", "2022.3.2f1"):
            (self.data / "globalgamemanagers").write_bytes(bytes(48) + version.encode() + bytes(9))
            self.assertEqual(unity.inspect(Source(self.data)).engine_version, version)

    def test_a_packed_version_over_a_loose_one(self):
        for pack, version in (b"UnityFS\0\0\0\0\b5.x.x\x002022.3.10f1\0", "2022.3.10f1"), (b"else", "2021.3.5f1"):
            (self.data / "data.unity3d").write_bytes(pack)
            self.assertEqual(unity.inspect(Source(self.data)).engine_version, version)

    def test_what_unitys_folder_looks_like(self):
        """Other engines have a ..._Data folder, too, and other folders may have one of Unity's files."""
        for number, (folder, file, right) in enumerate((
                ("Star_Data", "data.unity3d", True), ("STAR_DATA", "globalgamemanagers", True),
                ("Star_Data", "map.dat", False), ("Backup", "globalgamemanagers", False))):
            data = self.tmp / str(number) / folder
            data.mkdir(parents=True)
            for path in (data / file, data.parent / "Star.exe"):
                path.write_bytes(b"")
                self.assertEqual(bool(unity.inspect(Source(path))), right, path)
            for path in (data, data.parent):
                self.assertEqual(bool(unity.inspect(Source(path))), right, path)

    def test_a_file_next_to_the_game(self):
        """In Downloads, say. Another program must not turn into this game, but a file of Unity's belongs to it."""
        for name, belongs in (("Natsumajo.exe", False), ("Readme.txt", False), ("UnityCrashHandler64.exe", True),
                              ("GameAssembly.dll", True), ("MY GAME.exe", True), ("My Game_Data/app.info", True)):
            path = self.data.parent / name
            path.exists() or path.write_bytes(b"MZ")
            self.assertEqual(bool(unity.inspect(Source(path))), belongs, name)

    def test_preflight_passes_through(self):
        out = preflight.preflight(self.data.parent)
        self.assertEqual((out["ok"], out["game"]["engine"], out["game"]["unity"]), (True, "unity", "2021.3.5f1"))
        self.assertFalse(out["game"]["can_run"])
        added = preflight.install_package("steam", "/x/y")
        self.assertEqual(added["args"], ["--install-package", "steam", "/x/y", "--json"])

    def test_its_helper_programs_are_missing(self):
        """What game-porter says about them is meant for its own folder. And it would only look for them after it got a
        player of up to 700 MB."""
        def need(name, id_, hint):
            action = dict(kind="tool", label="Build It", instructions=hint, url=None, install_dir=None,
                          accept_extensions=[])
            return dict(id=id_, name=name, kind="tool", status="missing", blocking=True, overridable=False, detail=None,
                        summary=f"{name} isn't set up on this Mac.", version_needed=None, files=[], action=action)
        needs = [need("Shader translator (HLSLcc)", "hlslcc", "The shader translator is not built. Run zsh setup.sh "
                      "(or converter/helpers/build_hlslcc.sh) once."),
                 need("IL2CPP code translator", "il2cpp_toolchain", "The IL2CPP code translator isn't set up. Run "
                      "converter/helpers/setup_il2cpp.sh once.")]
        missing = [one["summary"] for one in needs]
        answer = {"ok": False, "can_override": False, "requirements": needs, "blockers": missing, "game": {},
                  "missing_packages": [], "unsupported_packages": [], "warnings": []}
        (self.tmp / "unity/converter/gameport/preflight.py").write_text(f"print({json.dumps(answer)!r})")
        step = preflight.preflight(self.data.parent)["requirements"][0]["action"]["instructions"]
        self.assertRegex(step, "^This app was built without .* run: zsh engines/unity/setup.sh && ")  # it isn't inside
        self.assertRegex(translate(step, "zh-Hans"), "“终端”.*zsh engines/unity/setup.sh && ")
        (self.tmp / "unity/setup.sh").touch()
        checked = preflight.preflight(self.data.parent)
        step = checked["requirements"][0]["action"]["instructions"]
        self.assertIn(f"In Terminal, run: zsh {self.tmp}/unity/setup.sh\n", step + "\n")
        self.assertRegex(translate(step, "zh-Hans"), f"“终端”.*zsh {self.tmp}/unity/setup.sh$")
        self.assertEqual(preflight.readable(checked).count("/unity/setup.sh"), 1)  # what helps with both is said once
        report = self.convert(allow_missing=True)
        self.assertEqual([e["event"] for e in self.events], ["stage", "stage", "done"])
        done = self.events[-1]
        self.assertEqual((report["result"], done["result"]), ("unsupported", "unsupported"))
        self.assertEqual((done["message"], done["summary"]["next_steps"]), (" ".join(missing), [step]))
        self.assertEqual(sorted(os.listdir(self.out)), ["MyGame-report.json", "MyGame-report.md"])

    @unittest.skipUnless(NEWER_PYTHON, "needs Python 3.10")
    def test_what_game_porter_says_about_its_helper_programs(self):
        """The real one: its hints lead to scripts that aren't where it says."""
        code = "import sys; from pathlib import Path; from tests.test_inspect import windows_game; " \
               "windows_game(Path(sys.argv[1]), 22, '2021.3.5f1')"
        subprocess.run([str(NEWER_PYTHON), "-c", code, self.tmp / "real"], check=True, capture_output=True,
                       cwd=paths.ROOT / "engines/unity/converter", env={"PYTHONDONTWRITEBYTECODE": "1"})
        folder = self.tmp / "real/Game"
        settings = self.tmp / "data/unity/local.json"
        settings.parent.mkdir(parents=True)
        settings.write_text('{"unity_download": false}')  # it asks nobody then
        with mock.patch.dict(os.environ, {"GAMETRANSFER_UNITY_DIR": str(paths.ROOT / "engines/unity"),
                                          "GAMEPORT_HLSLCC": "/nowhere", "GAMEPORT_LIFT_PYTHON": "/nowhere"}), \
                mock.patch("gametransfer.python.find", lambda *versions: NEWER_PYTHON):
            for missing in ["hlslcc"], ["hlslcc", "il2cpp_toolchain"]:
                if len(missing) == 2:
                    (folder / "GameAssembly.dll").write_bytes(fixtures.exe(machine=0x8664))
                needs = unity.needs(unity.inspect(Source(folder)), {})
                self.assertEqual([need.id for need in needs], missing)
                for need in needs:
                    self.assertIn("engines/unity/setup.sh", need.action.instructions)
                    self.assertNotIn("helpers/", need.action.instructions)

    def test_events_pass_through(self):
        said = []
        report = self.convert(test="off", allow_missing=True, log=said.append)
        self.assertEqual([e["event"] for e in self.events], ["stage", "stage", "done"])
        self.assertLessEqual({"a note", "Unpacking 3 files", "[1]"}, set(said))
        self.assertEqual(self.events[1]["stage"], "code")
        self.assertEqual(report["options"], ["--progress-json", "--no-boot-test", "--allow-missing-packages"])
        done = self.events[-1]
        self.assertEqual((done["result"], done["saves"]["folder"]),
                         ("built", "~/Library/Application Support/ACME/My Game"))
        self.assertEqual(done["summary"], {"what_we_did": [], "whats_missing": [], "next_steps": ["Play it."]})

    def test_every_step_is_said_on_the_command_line(self):
        """As for the other engines: above all, that a window is going to open. Once, not for each part, and not again
        as game-porter writes it, in English."""
        with redirect_stderr(io.StringIO()) as screen:
            emit, log = convert.on_screen()
            self.convert("steps", log=log)
            self.assertCountEqual(screen.getvalue().splitlines()[1:], [
                "a note", "Unpacking 3 files", "[1]", "Warning: Compute shader not translated, left for Windows only: "
                "Fog. The game reports its kernels as missing on the Mac."])  # no event says this one
            for event in self.events:
                emit(event)
        self.assertEqual(screen.getvalue().splitlines()[5:], [
            "[inspect] Looking at the game", "[code] Translating",
            "[tools] Downloading Unity 2021.3.5f1's Mac player, Mac Build Support (Mono), once for this Unity version",
            "[video] Preparing (about a minute)", "[boot_test] Starting it (a window opens)",
            "[boot_test] It has started", "[boot_test] Graphics effects (passed): All work.",
            "[boot_test] Test start (passed): It ran."])
        what = "Making the Mac video effect with Unity 2021.3.5f1 (once per Unity version, usually a few minutes)"
        for so_far in "less than a minute", "3 min":  # as game-porter writes it (_so_far)
            self.assertNotRegex(translate(f"{what}: {so_far} so far", "zh-Hans"), "minute|min ")

    def test_the_warnings_of_game_porter(self):
        """Its events say most of them in other words; the others get through from its log, translated. When this fails
        after an update of engines/unity, there is a new one: does an event say it (then it belongs into ECHO)?"""
        source = Path(unity.__file__).parents[3] / "engines/unity/converter/gameport/convert.py"
        found = [template(node.args[0]) for node in ast.walk(ast.parse(source.read_text(encoding="utf-8")))
                 if isinstance(node, ast.Call) and ast.unparse(node.func) == "report['warnings'].append"]
        self.assertEqual(len(found), 6)
        for text in found:
            text = text.replace("{}", "x")
            self.assertTrue(unity.ECHO.match(f"warning: {text}") or translate(text, "zh-Hans") != text, text)

    def test_what_happened_to_the_saves_is_said_on_the_command_line(self):
        for number, there in enumerate((False, True)):
            shutil.rmtree(self.out, ignore_errors=True)
            shutil.rmtree(self.tmp / "home/Library", ignore_errors=True)
            disk = self.tmp / f"disk {number}"
            for place in (self.tmp / "home/Library/Application Support/ACME/My Game", disk / "MyGame") if there else ():
                place.mkdir(parents=True)
                (place / f"in {place.name}").write_text("x")
            with redirect_stdout(io.StringIO()) as screen, redirect_stderr(screen), \
                    mock.patch.object(cancel, "on_signals"):
                convert.main([str(self.data.parent), str(self.out), "--saves", str(disk)])
            said = [line for line in screen.getvalue().splitlines() if "The game now" in line]
            self.assertEqual((len(said), said[0].startswith("- ")), (1, there), screen.getvalue())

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
            return unity.save_folder("C", "P", "local.x", version).rsplit("/", 1)[1]
        support = self.tmp / "home/Library/Application Support"
        support.mkdir(parents=True)
        self.assertEqual((folder("2021.3.5f1"), folder("6000.0.1f1"), folder("6000.3.1f1")), ("P", "local.x", "P"))
        (support / "unity.C.P").symlink_to(self.tmp / "gone")  # the user keeps them on a disk that isn't connected now
        self.assertEqual(folder("2019.1.1f1"), "unity.C.P")
        (support / "C/P").mkdir(parents=True)  # of the real Mac game
        self.assertEqual((folder("6000.0.1f1"), folder("6000.3.1f1")), ("local.x", "P"))

    def test_the_folder_before_a_conversion_is_the_same(self):
        game = unity.inspect(Source(self.data))
        self.assertEqual(unity.saves(game).folder, "~/Library/Application Support/ACME/My Game")
        (self.data / "globalgamemanagers").write_bytes(bytes(48) + b"6000.0.61f1\0")
        game = unity.inspect(Source(self.data))
        self.assertEqual(unity.saves(game).folder, "~/Library/Application Support/local.gameporting.acme.mygame")

    @unittest.skipUnless(NEWER_PYTHON, "needs Python 3.10")
    def test_the_names_that_game_porter_gives(self):
        names = [["ACME", "Star"], ["ACME Inc.", "My Game!"], ["会社", "夏の庭"], ["", " "], ["Ünï", "B: C-1"], ["A", ".x/y"],
                 ["A", "..."]]
        code = "import json, sys; from gameport.assemble import app_identity as name; " \
               "print(json.dumps([name(*pair) for pair in json.loads(sys.argv[1])]))"
        done = subprocess.run([str(NEWER_PYTHON), "-c", code, json.dumps(names)], capture_output=True, text=True,
                              cwd=paths.ROOT / "engines/unity/converter", env={"PYTHONDONTWRITEBYTECODE": "1"})
        ours = [[unity._app_name(product), unity._identifier(company, product)] for company, product in names]
        self.assertEqual(ours, json.loads(done.stdout or "[]"), done.stderr)

    def test_a_game_that_doesnt_say_where_its_saves_are(self):
        """A damaged app.info must not lead to the saves of all games, or to the user's documents."""
        (self.tmp / "home/Library/Application Support/local.x").mkdir(parents=True)  # says nothing about the others
        for lines in ("\n\n", "ACME\n\n", "\nStar\n", "ACME", "..\nPreferences\n", "../..\nDocuments\n", ".\n.\n",
                      "A/B\nStar\n", "~\nStar\n", "ACME\n~x\n", "a\0b\nStar\n"):
            (self.data / "app.info").write_text(lines)
            self.assertIsNone(unity.saves(unity.inspect(Source(self.data))), repr(lines))
            company, product = (lines.splitlines() + ["", ""])[:2]
            done = self.report({"wrote_own_folder": False, "wrote_real_save_locations": []}, company, product)
            self.assertIsNone(unity.used_save_folder(done), repr(lines))
        self.assertIsNone(preflight.preflight(self.data.parent)["game"]["saves"])
        with self.assertRaisesRegex(InputError, "doesn't say where it keeps its saves"):
            self.convert(saves_to=self.tmp)
        self.assertEqual(unity.save_folder("", "", "local.x", "6000.0.1f1"), "~/Library/Application Support/local.x")

    def report(self, test, company="ACME", product="Star", version="2021.3.5f1"):
        path = self.tmp / "report.json"
        path.write_text(json.dumps({"profile": {"company": company, "product": product, "unity": version},
                                    "bundle_identifier": "local.x", "validation": {"boot_test": test}}))
        return {"report_json": str(path)}

    def test_what_the_test_start_showed(self):
        support, settings = "~/Library/Application Support", "~/Library/Preferences/unity.ACME.Star.plist"
        for wrote, folder in (([settings, f"{support}/unity.ACME.Star"], "unity.ACME.Star"), ([settings], "ACME/Star"),
                              ([f"{support}/..", f"{support}/", "~/Documents"], "ACME/Star")):
            done = self.report({"wrote_own_folder": False, "wrote_real_save_locations": wrote})
            self.assertEqual(unity.used_save_folder(done), f"{support}/{folder}")
        for own, folder in (("/local.x", "local.x"), ("/../Mail", "ACME/Star"), ("", "ACME/Star")):
            done = self.report({"wrote_own_folder": True, "own_save_folder": support + own})
            self.assertEqual(unity.used_save_folder(done), f"{support}/{folder}")
        for test, names, folder in ((None, {"version": "6000.0.1f1"}, f"{support}/local.x"),
                                    ({}, {"company": None, "product": None}, None)):  # without a test start
            self.assertEqual(unity.used_save_folder(self.report(test, **names)), folder)

    def test_the_real_mac_game_isnt_a_converted_one(self):
        self.convert()
        app = self.out / "MyGame.app"
        self.assertTrue(saves.of_app(app)[2])
        info = app / "Contents/Info.plist"
        info.write_text(info.read_text().replace("local.gameporting.acme", "com.acme"))
        with self.assertRaisesRegex(InputError, "wasn't made by Game Transfer"):
            saves.of_app(app)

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

    def cancel(self, mode, error=KeyboardInterrupt):
        """It is cancelled when it says something for the first time."""
        def emit(event):
            self.events.append(event)
            if event.get("stage") == "code":
                raise error
        (self.data / "mode").write_text(mode)
        return convert.convert(self.data.parent, self.out, emit=emit)

    def test_cancelling_when_the_app_is_finished(self):
        """The app is there, so "cancelled" would be wrong, and the next conversion would find it in its way."""
        def slowly(text, read=json.loads):
            time.sleep(0.5 if '"done"' in text else 0)  # the other process has ended before its last line is read
            return read(text)
        try:
            with mock.patch("json.loads", slowly):
                report = self.cancel("late")
        except KeyboardInterrupt:
            self.fail("cancelled")
        self.assertEqual((report["result"], self.events[-1]["app"]), ("built", str(self.out / "MyGame.app")))
        self.assertEqual(self.events[-1]["saves"]["folder"], "~/Library/Application Support/ACME/My Game")
        self.nothing_runs()

    def test_cancelling_before_every_line(self):
        """The app is there and that is said, or neither. Nothing goes on in either case."""
        (self.data / "mode").write_text("whole")
        game, said, step, came, seen = unity.inspect(Source(self.data)), self.tmp / "said", 0, True, set()

        def action():
            said.write_text("cancelled")
            said.write_text(unity.convert(game, self.out, lambda event: None, lambda text: None)["result"])
        while came:
            step += 1
            shutil.rmtree(self.out, ignore_errors=True)
            self.out.mkdir()
            came = fixtures.stopped(action, step, functions={"_run", "convert", "pass_on", "stop"})
            running = subprocess.run(["pgrep", "-f", str(self.out)], capture_output=True, text=True).stdout
            seen.add((said.read_text(), (self.out / "MyGame-report.json").exists(), running))
        self.assertGreater(step, 30)
        self.assertEqual(seen, {("cancelled", False, ""), ("built", True, "")})

    @unittest.skipUnless(NEWER_PYTHON, "needs Python 3.10")
    def test_cancelling_while_a_package_is_added(self):
        """game-porter gets the time to remove what it has unpacked, also when the app asks a second time."""
        (self.tmp / "unity/converter/gameport/preflight.py").write_text(
            "import os, sys, time\nos.mkdir(sys.argv[3])\ntry: time.sleep(60)\n"
            "except KeyboardInterrupt: time.sleep(1); os.rmdir(sys.argv[3])\n")
        env = dict(os.environ, GAMETRANSFER_UNITY_PYTHON=str(NEWER_PYTHON), PYTHONDONTWRITEBYTECODE="1",
                   PYTHONPATH=str(Path(convert.__file__).parents[1]))
        half, until = self.tmp / "half", time.monotonic() + 20
        proc = subprocess.Popen([sys.executable, "-m", "gametransfer.preflight", "--install-package", "unity_player",
                                 str(half), "--json"], env=env, text=True, stdout=subprocess.PIPE)
        self.addCleanup(proc.stdout.close)
        while not half.is_dir() and proc.poll() is None and time.monotonic() < until:
            time.sleep(0.05)
        for number in signal.SIGINT, signal.SIGTERM:
            proc.send_signal(number)
            time.sleep(0.1)
        self.assertEqual(json.loads(proc.stdout.read()), {"ok": False, "error": "Stopped."})
        self.assertEqual(proc.wait(timeout=20), 2)
        self.assertFalse(half.exists())

    def test_cancelling_when_it_hangs(self):
        with mock.patch("gametransfer.engines.unity.STOP_WITHIN", 0.5), self.assertRaises(KeyboardInterrupt):
            self.cancel("deaf")
        self.assertEqual(self.events[-1]["headline"], "Conversion cancelled.")
        self.nothing_runs()

    def test_something_is_left_running(self):
        """It keeps the pipe open, so that has no end."""
        started = time.monotonic()
        self.assertEqual(self.convert("late")["result"], "built")
        self.assertLess(time.monotonic() - started, 30)
        self.nothing_runs()

    def nothing_runs(self):
        """Neither the other process nor what it has started."""
        for pid in map(int, (self.out / "pids").read_text().split()):
            until = time.monotonic() + 5
            with self.assertRaises(ProcessLookupError, msg=pid):
                while time.monotonic() < until:
                    os.kill(pid, 0)
                    time.sleep(0.05)

    def test_what_went_wrong_is_said_once(self):
        """game-porter's headlines have the first sentence of the message in them."""
        for said, headline in (("Conversion failed: No player found.", "Conversion failed."),
                               ("Conversion failed: something else.", "Conversion failed: something else.")):
            with self.assertRaises(TransferError):
                self.convert("failed " + said)
            self.assertEqual((self.events[-1]["headline"], self.events[-1]["message"]),
                             (headline, "No player found. Try again later."))
            self.assertRegex(translate(headline, "zh-Hans"), "^转换失败")

    def test_nobody_listens_any_more(self):
        """The app that shows the progress has ended. The conversion must not go on unseen."""
        for mode in ("slow", "late"):
            with self.assertRaises(BrokenPipeError, msg=mode):
                self.cancel(mode, BrokenPipeError)
        self.assertFalse((self.out / ".MyGame-work").exists())
        self.nothing_runs()

    def test_the_whole_way_without_python(self):
        with mock.patch("gametransfer.python.find", lambda *versions: None):
            with self.assertRaisesRegex(ToolError, "Python 3.10"):
                self.convert()

    def test_not_a_unity_game(self):
        self.assertIsNone(unity.inspect(Source(self.tmp)))
        self.assertEqual(detect.identify(self.tmp / "game")[1], unity)


if __name__ == "__main__":
    unittest.main()
