"""Whole conversions of made-up games: odd files and titles, and that nothing is left when a conversion doesn't finish.

    python3 -m unittest tests.test_convert

A fake Unity install, with /usr/bin/true as its player, which is put together and signed but never started. Shaders are
only copied.
"""
import contextlib
import errno
import json
import os
import plistlib
import shutil
import signal
import stat
import struct
import subprocess
import sys
import tempfile
import threading
import time
import unicodedata
import unittest
from pathlib import Path
from unittest import mock

import gameport.assemble as asm
import gameport.convert as conv
from gameport import bundle, il2cpp

try:
    from test_assemble import FINDER_INFO, fake_unity
    from test_bundle import BYTE_TREE, serialized, unityfs
    from test_cancel import listening
except ImportError:  # python3 -m unittest tests.test_convert
    from tests.test_assemble import FINDER_INFO, fake_unity
    from tests.test_bundle import BYTE_TREE, serialized, unityfs
    from tests.test_cancel import listening

CODE = "Managed/Assembly-CSharp.dll"
FULL = ("space", "Conversion failed: the disk is full.",
        "There isn't enough free space for the app. Free some, or choose an output folder on another disk.")
RUNNING = ("A conversion of this game into {} is still running, or was stopped before it could clean up. Wait until it "
           "has finished, or choose another output folder.")


def made_up_game(root, title="Demo"):
    """A Mono game's folder; `title` can be bytes."""
    data = root / "Demo_Data"
    (data / "Managed").mkdir(parents=True)
    (data / "app.info").write_bytes(b"Maker\n" + (title if isinstance(title, bytes) else title.encode()))
    (data / "globalgamemanagers").write_bytes(serialized([141]))
    (data / "level0").write_bytes(serialized([1]))
    (data / CODE).write_bytes(b"MZ" + bytes(62))
    return data


def signature(app):
    """What codesign says against the app's signature: nothing."""
    return subprocess.run(["codesign", "--verify", "--deep", "--strict", str(app)], capture_output=True,
                          text=True).stderr


@unittest.skipUnless(shutil.which("codesign"), "needs macOS")
class WholeConversions(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp()).resolve()
        self.addCleanup(self.clean_up)
        self.unity, self.out = fake_unity(self.root), self.root / "out"

    def clean_up(self):
        subprocess.run(["chflags", "-R", "nouchg", str(self.root)], capture_output=True)
        shutil.rmtree(self.root, ignore_errors=True)

    def convert(self, data, before=lambda: None, after=lambda: None, **replaced):
        """The "done" event. `before` it is received and `after` that, these are called. `replaced`: more of
        gameport.convert's names, and what stands in for them."""
        def patch_graphics_api(src, dst, _tree):
            shutil.copyfile(src, dst)
            return [2], [16]
        def progress(event):
            last = event["event"] == "done" and "done" not in [e["event"] for e in events]
            if last:
                before()
            events.append(event)
            if last:
                after()
        self.raised = None
        events, checks = [], {name: {"state": "skipped", "message": ""} for name in ("shader_check", "boot_test")}
        with mock.patch.multiple(conv, **{
                "find_unity": lambda *_: self.unity, "find_layouts": mock.Mock(), "find_hlslcc": mock.Mock(),
                "verify_layouts": mock.Mock(return_value=1), "player_style": mock.Mock(),
                "patch_graphics_api": patch_graphics_api, **replaced}), \
                mock.patch.object(conv.validate, "validate", return_value=checks):
            try:
                conv.convert(data, self.out, config={}, log=lambda *_: None, progress=progress, shader_check=False,
                             boot_test=False)
            except (Exception, KeyboardInterrupt) as exc:
                self.raised = exc
        self.assertEqual([e["event"] for e in events].count("done"), 1)
        return events[-1]

    def left(self):
        return sorted(os.listdir(self.out))

    def test_unity_without_its_mac_player(self):
        """What people can do when nothing may be downloaded. Unity Hub doesn't have the Chinese edition."""
        data, inspect, version = made_up_game(self.root / "game"), conv.inspect, "2022.3.2f1"
        site = "from Unity's Chinese website (unity.cn/releases)."
        for chinese, backend, missing, how in (
                ("", "mono", "player", f"In Unity Hub, remove Unity {version} and install it again."),
                ("", "il2cpp", "Build Support (IL2CPP)", f"Add 'Mac Build Support (IL2CPP)' to Unity {version} in "
                                                         "Unity Hub."),
                ("c1", "mono", "player", f"Install it again {site}"),
                ("c1", "il2cpp", "player", f"Install it again with Mac Build Support (IL2CPP) {site}")):
            done = self.convert(data, downloads_allowed=lambda _: False, inspect=lambda game: dict(
                inspect(game), backend=backend, unity=version + chinese, game_assembly="GameAssembly.dll"),
                Template=mock.Mock(side_effect=conv.TemplateError("x")))
            self.assertEqual(done["message"], f"Unity {version}{chinese} is installed but its Mac {missing} is missing "
                                              f"(x). {how}")

    # ---- games that are a little odd
    def test_read_only_and_locked_files(self):
        """Nothing in the game changes, and the app's own copies can be signed and removed."""
        data = made_up_game(self.root / "game")
        for name, mode in ((CODE, 0o444), ("level0", 0o644), ("app.info", 0o400)):
            for mark in (["-w", "com.apple.quarantine", "0081;00000000;Safari;"],
                         ["-wx", "com.apple.FinderInfo", FINDER_INFO]):
                subprocess.run(["xattr", *mark, str(data / name)], check=True)
            (data / name).chmod(mode)
        os.chflags(data / "level0", stat.UF_IMMUTABLE)

        def look():
            return {p.name: (p.stat().st_mode, p.stat().st_flags, p.stat().st_mtime_ns, p.read_bytes())
                    for p in data.rglob("*") if p.is_file()}
        before = look()
        done = self.convert(data)
        self.assertEqual((done["result"], done["message"]), ("built", ""))
        self.assertEqual(signature(self.out / "Demo.app"), "")
        self.assertEqual(look(), before)
        for name in (CODE, "level0", "app.info"):
            copy = (self.out / "Demo.app/Contents/Resources/Data" / name).stat()
            self.assertEqual((bool(copy.st_mode & stat.S_IWUSR), copy.st_flags & stat.UF_IMMUTABLE), (True, 0), name)

    def test_a_packed_version_over_a_loose_one(self):
        """Unity opens the globalgamemanagers in data.unity3d, so that is the one that must ask for Metal."""
        data = made_up_game(self.root / "game")
        (data / "data.unity3d").write_bytes(unityfs([("globalgamemanagers", 4, serialized([141]))]))

        def patch_graphics_api(src, dst, _tree):
            Path(dst).write_bytes(Path(src).read_bytes() + b"Metal")
            return [2], [16]
        self.assertEqual(self.convert(data, patch_graphics_api=patch_graphics_api)["result"], "built")
        made = self.out / "Demo.app/Contents/Resources/Data"
        inside = Path(bundle.extract_node(made / "data.unity3d", "globalgamemanagers", self.root / "inside"))
        self.assertEqual([p.read_bytes().endswith(b"Metal") for p in (inside, made / "globalgamemanagers")],
                         [True, False])

    def test_a_copy_without_clones_is_writable_too(self):
        data = made_up_game(self.root / "game")
        (data / CODE).chmod(0o444)
        with mock.patch.object(asm.subprocess, "run", return_value=mock.Mock(returncode=1)):
            asm.clone_copy(data / CODE, self.root / "copy")
        self.assertEqual(stat.S_IMODE((self.root / "copy").stat().st_mode), 0o644)

    def test_titles_that_are_no_file_names(self):
        for title, app, program in (
                ("Half/Life: Demo", "HalfLifeDemo.app", "Half-Life: Demo"), (".hidden", "hidden.app", ".hidden"),
                ("夏 / 冬", "夏冬.app", "夏 - 冬"), ("冬".encode("shift_jis"), "~.app", "~"), ("..", "Game.app", "Game"),
                ("ゲーム: 1", "ゲーム1.app", "Game"), ("Été", "Été.app", "Game"), ("한", "한.app", "Game"),
                (unicodedata.normalize("NFD", "が"), "か.app", "Game")):
            with self.subTest(title=title):
                shutil.rmtree(self.out, ignore_errors=True)
                data = made_up_game(self.root / f"game {app}", title)
                shown = title if isinstance(title, str) else title.decode("utf-8", "replace")
                program = program.replace("~", shown)
                app = app.replace("~", "".join(c for c in shown if c.isalnum()) or "Game")
                done = self.convert(data)
                self.assertEqual((done["result"], done["app"]), ("built", str(self.out / app)), done["message"])
                info = plistlib.loads((self.out / app / "Contents/Info.plist").read_bytes())
                self.assertEqual((info["CFBundleName"], info["CFBundleExecutable"]), (shown, program))
                self.assertTrue(os.access(self.out / app / "Contents/MacOS" / program, os.X_OK))
                self.assertEqual(signature(self.out / app), "")

    def test_a_title_that_is_no_text(self):
        for title in (bytes(8), b"Demo\0", "Demo".encode("utf-16")):
            message = self.convert(made_up_game(self.root / f"game {title}", title))["message"]
            self.assertEqual(message, "The game data has no readable app.info (company and product name).")

    # ---- a disk without space
    def test_a_full_disk_is_named(self):
        data = made_up_game(self.root / "game")
        no_space = OSError(errno.ENOSPC, os.strerror(errno.ENOSPC), "/x/level0")
        for error in (no_space, shutil.Error([("/unity/a", "/x/a", str(no_space))]),
                      il2cpp.BuildError("The game's code could not be compiled.", "error: 'No space left on device'")):
            done = self.convert(data, assemble=mock.Mock(side_effect=error))
            self.assertEqual((done["headline"], done["message"]), FULL[1:])
            self.assertEqual(self.left(), ["Demo-report.json", "Demo-report.md"])
            self.assertEqual(json.loads((self.out / "Demo-report.json").read_text())["error"]["kind"], "space")

    def test_when_the_app_cannot_be_signed(self):
        """codesign doesn't say that the disk is full: the free space does."""
        data, run = made_up_game(self.root / "game"), subprocess.run

        def refused(command, **options):
            if command[0] != "codesign":
                return run(command, **options)
            return subprocess.CompletedProcess(command, 1, "", "Demo.app: internal error in Code Signing subsystem")
        for free, expected in ((3 << 20, FULL[1:]), (3 << 30, ("Conversion failed: macOS could not sign the app.",
                                                              "macOS could not sign the app."))):
            with mock.patch.object(asm.subprocess, "run", refused), \
                    mock.patch.object(asm.shutil, "disk_usage", return_value=mock.Mock(free=free)):
                done = self.convert(data)
            self.assertEqual((done["result"], done["headline"], done["message"]), ("failed", *expected))
            self.assertEqual(self.left(), ["Demo-report.json", "Demo-report.md"])
        self.assertIn("internal error", json.loads((self.out / "Demo-report.json").read_text())["error"]["tool_output"])

    def test_half_a_report_is_not_in_the_way(self):
        data = made_up_game(self.root / "game")

        def half(_report, report_json, _report_md):
            report_json.write_text('{"summ')
            raise OSError(errno.ENOSPC, os.strerror(errno.ENOSPC), str(report_json))
        done = self.convert(data, write_reports=half)
        self.assertEqual((done["headline"], done["message"], done["report_json"]), (*FULL[1:], None))
        self.assertEqual(self.left(), [])
        self.assertEqual(self.convert(data)["result"], "built")

    # ---- graphics effects that can't be converted
    def test_an_asset_bundle_of_another_unity(self):
        """Or a damaged one: the game may do without it, so the app is built, and the report names it."""
        data = made_up_game(self.root / "game")
        (data / "StreamingAssets").mkdir()
        for name, content in (("old.bundle", unityfs([("CAB-1", 4, serialized([48], fmt=21))])),
                              ("other.bundle", unityfs([("CAB-1", 4, serialized([48], payload=80))])),
                              ("damaged.bundle", unityfs([("CAB-1", 4, serialized([48], payload=9000))]))):
            (data / "StreamingAssets" / name).write_bytes(content)
        with bundle.Bundle(data / "StreamingAssets/damaged.bundle") as b, \
                open(data / "StreamingAssets/damaged.bundle", "r+b") as f:
            _start, _whole, place, size, _flags = b.blocks[-1]
            f.seek(place)
            f.write(b"\xff" * size)
        done = self.convert(data, find_layouts=lambda *_, **__: mock.Mock(release_tree=lambda cid: BYTE_TREE))
        self.assertEqual((done["result"], done["message"]), ("built", ""))
        self.assertIn("can't be read: damaged.bundle, old.bundle, other.bundle. They are damaged, encrypted or from "
                      "another version of Unity.", (self.out / "Demo-report.md").read_text())
        for name in "damaged.bundle", "old.bundle", "other.bundle":  # as they are
            self.assertEqual((self.out / "Demo.app/Contents/Resources/Data/StreamingAssets" / name).read_bytes(),
                             (data / "StreamingAssets" / name).read_bytes())

    def test_a_damaged_shader_names_its_file(self):
        data = made_up_game(self.root / "game")
        (data / "sharedassets0.assets").write_bytes(serialized([48], payload=80))
        layouts = mock.Mock(release_tree=lambda cid: BYTE_TREE)
        done = self.convert(data, find_layouts=lambda *_, **__: layouts, verify_layouts=mock.Mock(return_value=1))
        self.assertEqual(done["message"], "The graphics effects in the game's file sharedassets0.assets can't be read. "
                         "If that file is damaged, unpack or download the game again. Otherwise the converter doesn't "
                         "know them yet.")
        for odd in KeyError("x"), IndexError("x"), OverflowError("x"), ValueError("x"), struct.error("x"):
            again = self.convert(data, convert_file=mock.Mock(side_effect=odd))
            self.assertEqual(again["message"], done["message"], repr(odd))
        done = self.convert(data, find_layouts=lambda *_, **__: layouts, verify_layouts=conv.verify_layouts)
        self.assertEqual(done["message"], "The object layouts from the Unity install don't match this game's "
                         "sharedassets0.assets. If that file is damaged, unpack or download the game again.")
        self.assertIn("type tree consumed 64 of 80", json.loads((self.out / "Demo-report.json").read_text())
                      ["error"]["tool_output"])

    def test_effects_that_are_only_named(self):
        """Even an object with nothing in it, which has no name."""
        data, left = made_up_game(self.root / "game"), [
            {"shader": "", "result": "skipped", "platforms": []},
            {"shader": "Made/Up", "result": "skipped", "platforms": [18]},
            {"compute_shader": "Blur", "result": "skipped", "renderers": [21]}]
        (data / "sharedassets0.assets").write_bytes(serialized([48]))

        def convert_file(src, dst, *_, **__):
            shutil.copyfile(src, dst)
            return left
        self.assertEqual(self.convert(data, convert_file=convert_file)["result"], "built")
        step, = (s for s in json.loads((self.out / "Demo-report.json").read_text())["steps"] if s["name"] == "shaders")
        self.assertEqual(step["without_direct3d_names"], ["", "Made/Up", "Blur"])

    def test_a_player_whose_shaders_cannot_be_read(self):
        done = self.convert(made_up_game(self.root / "game"),
                            player_style=mock.Mock(side_effect=conv.StyleError("made up")))
        self.assertEqual(done["message"], "The Mac player of Unity 6000.0.62f1 isn't complete: its own graphics "
                                          "effects can't be read.")
        self.assertEqual(json.loads((self.out / "Demo-report.json").read_text())["error"]["tool_output"], "made up")

    # ---- conversions that don't finish
    def test_only_a_whole_app_gets_to_its_place(self):
        data, seen = made_up_game(self.root / "game"), []
        with mock.patch.object(asm, "sign", side_effect=lambda app: seen.append((app.name, self.left()))):
            self.assertEqual(self.convert(data)["result"], "built")
        self.assertEqual(seen, [("Demo.app", [".Demo-work"])])
        self.assertEqual(self.left(), ["Demo-report.json", "Demo-report.md", "Demo-test-mode", "Demo.app"])

    def test_a_cancel_leaves_nothing(self):
        """Not even when a copy is still running, which Python doesn't know of if the cancel came as it was started."""
        data, writers = made_up_game(self.root / "game"), []

        def cancelled(_data, _template, app, *_, **__):
            def straggler():
                end = time.monotonic() + 0.3
                while time.monotonic() < end:
                    try:
                        (app / f"{time.monotonic_ns()}").write_bytes(b"scene")
                    except OSError:  # its folder is gone
                        break
            app.mkdir()
            for i in range(300):  # it takes a while to remove them
                (app / str(i)).touch()
            writers.append(threading.Thread(target=straggler))
            writers[0].start()
            raise KeyboardInterrupt
        done = self.convert(data, assemble=cancelled)
        writers[0].join()
        self.assertEqual((done["headline"], self.left()), ("Conversion cancelled.", []))

    def test_a_cancel_right_after_something_was_made(self):
        """It is removed, too."""
        data, mkdir, rename = made_up_game(self.root / "game"), Path.mkdir, Path.rename
        for made in (self.out / name for name in (".Demo-work", "Demo.app", "Demo-test-mode")):
            def then_cancelled(act):
                def acting(path, *where, **how):
                    act(path, *where, **how)
                    if made in (path, *where):
                        os.kill(os.getpid(), signal.SIGINT)
                return acting
            with self.subTest(made=made.name), listening(), \
                    mock.patch.multiple(Path, mkdir=then_cancelled(mkdir), rename=then_cancelled(rename)):
                self.assertEqual((self.convert(data)["headline"], self.left()), ("Conversion cancelled.", []))

    def test_a_cancel_that_turns_into_something_else(self):
        """It can come in the middle of Python's own library: then there is another error, or none."""
        data = made_up_game(self.root / "game")

        def error(*_, **__):
            try:
                os.kill(os.getpid(), signal.SIGINT)
            except KeyboardInterrupt:
                raise RuntimeError("cannot release un-acquired lock")

        def none(*parts, **how):
            with contextlib.suppress(KeyboardInterrupt):
                os.kill(os.getpid(), signal.SIGINT)
            return asm.assemble(*parts, **how)
        for stands_in in error, none:
            with self.subTest(stands_in.__name__), listening():
                done = self.convert(data, assemble=stands_in)
                self.assertEqual((done["headline"], type(self.raised), self.left()),
                                 ("Conversion cancelled.", KeyboardInterrupt, []))

    def test_a_cancel_while_the_report_is_written(self):
        """The app is ready then. But whoever cancels doesn't look for one, and is told that there is none."""
        data = made_up_game(self.root / "game")

        def cancelled(report, report_json, _report_md):
            report_json.write_text(json.dumps(report, default=str))
            raise KeyboardInterrupt
        done = self.convert(data, write_reports=cancelled)
        self.assertEqual((done["result"], done["headline"], self.left()), ("failed", "Conversion cancelled.", []))

    def test_a_second_cancel_while_the_first_cleans_up(self):
        """The Mac app sends SIGTERM after SIGINT when it is closed, or when the clean-up takes long. A first cancel can
        also come during the clean-up after an error."""
        data, remove, calls = made_up_game(self.root / "game"), conv._remove, []

        def removing(paths):
            calls.append(list(paths))
            if self.out / "Demo.app" in calls[-1] and len(calls) < 4:
                (self.out / "Demo.app/Contents/Info.plist").unlink(missing_ok=True)
                raise KeyboardInterrupt
            remove(calls[-1])
        for error, headline, left in (
                (KeyboardInterrupt, "Conversion cancelled.", []),
                (ValueError("x"), "Conversion failed: something unexpected went wrong.", [])):
            calls.clear()
            with mock.patch.object(conv, "_remove", removing):
                done = self.convert(data, write_reports=mock.Mock(side_effect=error))
            self.assertEqual((len(calls) > 3, done["result"], done["headline"], self.left()),
                             (True, "failed", headline, left))

    def test_a_cancel_with_the_last_event(self):
        """The conversion is over then: there is one such event, and what it names stays."""
        def cancelled():
            raise KeyboardInterrupt
        data, reports = made_up_game(self.root / "game"), ["Demo-report.json", "Demo-report.md"]
        for error, result, left in ((None, "built", [*reports, "Demo-test-mode", "Demo.app"]),
                                    (ValueError("made up"), "failed", reports)):
            for cancel, raised in (({"before": lambda: signal.raise_signal(signal.SIGINT)}, type(error)),
                                   ({"after": cancelled}, type(error) if error else KeyboardInterrupt)):
                shutil.rmtree(self.out, ignore_errors=True)
                done = self.convert(data, **cancel, assemble=mock.Mock(side_effect=error, wraps=conv.assemble))
                self.assertEqual((done["result"], type(self.raised), self.left()), (result, raised, left))

    def test_what_a_crash_left_is_not_in_the_way(self):
        data = made_up_game(self.root / "game")
        (self.out / ".Demo-work/Demo.app/Contents").mkdir(parents=True)
        (self.out / ".Demo-work/level0").write_bytes(b"half a sce")
        (self.out / ".Demo-work/link").symlink_to(self.root / "game")
        work, lock = conv._work_folder(self.out, "Demo")
        self.assertEqual(os.listdir(work), [])
        os.close(lock)  # as after a crash
        self.assertTrue((data / "level0").is_file())
        with mock.patch.object(conv, "_remove"):
            self.convert(data, assemble=mock.Mock(side_effect=ValueError))
        self.assertIn(".Demo-work", self.left())  # it couldn't be removed, but nobody has it
        self.assertEqual(self.convert(data)["result"], "built")
        self.assertNotIn(".Demo-work", self.left())

    def test_another_conversion_into_the_same_folder(self):
        """It has the work folder for as long as it runs, however it ends."""
        data, work = made_up_game(self.root / "game"), self.out / ".Demo-work"
        other = subprocess.Popen([
            sys.executable, "-B", "-c", "import pathlib, sys, time\nfrom gameport import convert\n"
            "work, lock = convert._work_folder(pathlib.Path(sys.argv[1]), 'Demo')\n"
            "(work / 'level0').write_bytes(b'scene')\nprint('ready', flush=True)\ntime.sleep(60)", str(self.out)],
            cwd=Path(conv.__file__).parents[1], stdout=subprocess.PIPE, text=True)
        self.addCleanup(other.stdout.close)
        self.addCleanup(other.wait)
        self.addCleanup(other.kill)
        self.out.mkdir()
        self.assertEqual(other.stdout.readline(), "ready\n")
        done = self.convert(data)
        self.assertEqual((done["result"], done["message"], done["report_md"]),
                         ("failed", RUNNING.format(self.out), None))
        self.assertEqual((self.left(), os.listdir(work)), ([".Demo-work"], ["level0"]))
        other.send_signal(signal.SIGKILL)
        other.wait()
        self.assertEqual(self.convert(data)["result"], "built")

    def test_a_disk_without_locks(self):
        data = made_up_game(self.root / "game")
        with mock.patch.object(conv.fcntl, "flock", side_effect=OSError(errno.ENOTSUP, "not supported")):
            self.assertEqual(self.convert(data)["result"], "built")
            shutil.rmtree(self.out)
            (self.out / ".Demo-work").mkdir(parents=True)  # nobody can tell whose it is
            self.assertEqual(self.convert(data)["message"], RUNNING.format(self.out))
            self.assertEqual(self.left(), [".Demo-work"])

    def test_an_app_that_is_there_stays(self):
        data = made_up_game(self.root / "game")
        (self.out / "Demo.app").mkdir(parents=True)
        (self.out / "Demo.app/mine").write_text("x")
        self.assertIn("Demo.app already exists; choose another", self.convert(data)["message"])

        def late(_data, _template, app, *_, **__):  # it came while the game was being converted
            app.mkdir()
            (self.out / "Demo.app").mkdir()
            (self.out / "Demo.app/mine").write_text("x")
            return {"files": {}, "bundle_identifier": "x"}
        shutil.rmtree(self.out)
        self.assertIn("Demo.app already exists; choose another", self.convert(data, assemble=late)["message"])
        self.assertEqual((self.left(), os.listdir(self.out / "Demo.app")), (["Demo.app"], ["mine"]))

    def test_a_link_to_an_app_that_is_away_stays(self):
        data = made_up_game(self.root / "game")
        self.out.mkdir()
        away = self.root / "a disk that isn't attached/Demo.app"
        (self.out / "Demo.app").symlink_to(away)
        tools = mock.Mock()
        self.assertIn("Demo.app already exists; choose another", self.convert(data, find_hlslcc=tools)["message"])
        self.assertEqual((self.left(), tools.called), (["Demo.app"], False))  # that shows before anything is converted

        def late(_data, _template, app, *_, **__):
            app.mkdir()
            (self.out / "Demo.app").symlink_to(away)
        (self.out / "Demo.app").unlink()
        self.assertIn("Demo.app already exists; choose another", self.convert(data, assemble=late)["message"])
        self.assertEqual(self.left(), ["Demo.app"])

    def test_the_report_of_an_app_that_came_meanwhile(self):
        data = made_up_game(self.root / "game")

        def meanwhile(*_):  # another conversion finishes while this one is at its tools
            self.assertEqual(self.convert(data)["result"], "built")
            raise conv.ConversionError("made up")

        def result():
            return json.loads((self.out / "Demo-report.json").read_text())["result"]
        self.assertEqual(self.convert(data, verify_layouts=meanwhile)["result"], "failed")
        self.assertEqual(result(), "built")
        shutil.rmtree(self.out)
        # this one can't be converted, which shows only then
        (data / "Plugins").mkdir()
        (data / "Plugins/AkSoundEngine.dll").write_bytes(b"MZ")
        other = made_up_game(self.root / "another")
        done = self.convert(data, verify_layouts=lambda *_: self.convert(other))
        self.assertIn("Demo.app already exists; choose another", done["message"])
        self.assertEqual(result(), "built")
        shutil.rmtree(self.out)
        self.assertEqual(self.convert(data)["result"], "unsupported")
        self.assertEqual(result(), "unsupported")
        shutil.rmtree(data / "Plugins")
        shutil.rmtree(self.out)
        # its own app is finished, then writing the reports fails, and the app can't be removed: they say "failed"
        written = mock.Mock(side_effect=[ValueError("made up"), mock.DEFAULT], wraps=conv.write_reports)
        with mock.patch.object(conv, "_remove"):
            self.assertEqual(self.convert(data, write_reports=written)["result"], "failed")
        self.assertTrue((self.out / "Demo.app").exists())
        self.assertEqual(result(), "failed")


if __name__ == "__main__":
    unittest.main()
