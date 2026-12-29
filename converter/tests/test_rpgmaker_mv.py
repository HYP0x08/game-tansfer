"""RPG Maker MV/MZ and other NW.js games: recognising them, the app's contents, the saves, and the two scripts that are put
into the app (run by Node.js when this Mac has it). Everything is made up here. RealEngineTests starts the real NW.js and
is skipped unless $GAMETRANSFER_TEST_RUNTIMES names a runtimes cache: run it after changing NW.js's version."""
import hashlib
import io
import json
import os
import plistlib
import re
import shutil
import subprocess
import tempfile
import types
import unittest
import zipfile
from pathlib import Path
from unittest import mock

from gametransfer import convert, detect, filenames, language, macapp, preflight, saves
from gametransfer.engines import rpgmaker_mv as mv
from gametransfer.model import InputError, Source, ToolError

import fixtures
import test_pipeline

NODE = shutil.which("node") or next((p for p in ("/opt/homebrew/bin/node", "/usr/local/bin/node")
                                     if os.path.exists(p)), None)
RUNTIMES = os.environ.get("GAMETRANSFER_TEST_RUNTIMES")
WINDOWS = ("nw.dll", "node.dll", "ffmpeg.dll", "nw_100_percent.pak", "icudtl.dat", "locales/en-US.pak",
           "locales/ja.pak.info", "swiftshader/libEGL.dll", "notification_helper.exe")
WINDOWS = {**{name: b"MZ" for name in WINDOWS},  # NW.js's own files beside a deployed game
           "credits.html": '<html>\n<title>Credits</title>\n<a id="print-link" href="#" hidden>Print</a>'}
SAVES = "Library/Application Support/Game Transfer/Saves"
# How rpg_managers.js finds the save folder, in our own words: the first versions of MV by the page's address
OLD_SAVE_FOLDER = """StorageManager.localFileDirectoryPath = function() {
    return decodeURIComponent(window.location.pathname.replace(/(\\/www|)\\/[^\\/]*$/, '/save/'));
};"""
NEW_SAVE_FOLDER = """StorageManager.localFileDirectoryPath = function() {
    return require('path').join(require('path').dirname(process.mainModule.filename), 'save/');
};
var page = window.location.pathname;"""


def put(folder, files):
    for name, content in files.items():
        path = Path(folder) / name
        path.parent.mkdir(parents=True, exist_ok=True)
        content = json.dumps(content, ensure_ascii=False) if isinstance(content, (dict, list)) else content
        path.write_bytes(content if isinstance(content, bytes) else content.encode("utf-8"))
    return Path(folder)


def mv_game(folder, title="さくらの冒険", **more):
    """Laid out as MV's editor does it for Windows: the page and its files in www/."""
    return put(folder, {
        **WINDOWS, "Game.exe": fixtures.exe(), "package.json": {
            "name": "KADOKAWA/RMMV", "main": "www/index.html", "js-flags": "--expose-gc",
            "chromium-args": "--ignore-gpu-blacklist --user-data-dir=C:\\x --force-color-profile=srgb",
            "window": {"title": "", "width": 1280, "height": 720, "icon": "www/icon/icon.png"}},
        "www/index.html": "<html>", "www/js/rpg_core.js": 'Utils.RPGMAKER_VERSION = "1.6.2";',
        "www/data/System.json": {"gameTitle": title, "hasEncryptedImages": True}, "www/img/titles1/A.rpgmvp": b"RPGMV",
        "www/icon/icon.png": fixtures.png(64), "www/save/file1.rpgsave": "one", "www/save/global.rpgsave": "all",
        "www/.DS_Store": b"x", **more})


def mz_game(folder, title="星のかけら", **more):
    """MZ has everything beside Game.exe."""
    return put(folder, {
        **WINDOWS, "Game.exe": fixtures.exe(), "index.html": '<script src="js/main.js"></script>',
        "package.json": {"name": "rmmz-game", "main": "index.html", "window": {"title": title, "position": "center"}},
        "js/rmmz_core.js": 'Utils.RPGMAKER_NAME = "MZ";\nUtils.RPGMAKER_VERSION = "1.8.0";', "js/main.js": "",
        "data/System.json": {"gameTitle": title}, "save/file2.rmmzsave": "two", **more})


def nw_game(folder, **more):
    return put(folder, {"nw.dll": b"MZ", "Tower.exe": fixtures.exe(), "game/index.html": "<html>", "package.json": {
        "name": "tower", "main": "game/index.html?mode=1", "window": {"title": "Pocket Tower"}}, **more})


def snapshot(folder):
    return {p.relative_to(folder).as_posix(): (p.stat().st_size, p.stat().st_mtime_ns, p.stat().st_mode)
            for p in sorted(Path(folder).rglob("*"))}


class Case(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(os.path.realpath(tmp.name))
        (self.tmp / "home").mkdir()
        env = mock.patch.dict(os.environ, {"HOME": str(self.tmp / "home"), "GAMETRANSFER_LANG": "en",
                                           "GAMETRANSFER_DATA_DIR": str(self.tmp / "data")})
        env.start()
        self.addCleanup(env.stop)

    def game(self, make=mv_game, name="game", **options):
        return detect.identify(make(self.tmp / name, **options))[0]


class RecognisingTests(Case):
    def test_mv(self):
        game = self.game()
        self.assertEqual((game.engine, game.engine_name, game.engine_version, game.title, game.exe.name),
                         ("rpgmaker-mv", "RPG Maker MV", "1.6.2", "さくらの冒険", "Game.exe"))
        self.assertEqual((game.app_name, game.problems), ("さくらの冒険", []))
        self.assertEqual({k: game.facts[k] for k in ("page", "window", "encrypted", "runtime_here")},
                         {"page": "www/index.html", "window": [1280, 720], "encrypted": True, "runtime_here": True})

    def test_mz(self):
        game = self.game(mz_game)
        self.assertEqual((game.engine, game.engine_name, game.engine_version, game.title),
                         ("rpgmaker-mz", "RPG Maker MZ", "1.8.0", "星のかけら"))
        self.assertFalse(game.facts["encrypted"])

    def test_the_program_or_the_www_folder_was_chosen(self):
        folder = mv_game(self.tmp / "game")
        for chosen in (folder / "Game.exe", folder / "www"):
            game = mv.inspect(Source(chosen))
            self.assertEqual((game.folder, game.exe.name, game.facts["runtime_here"], game.facts["page"]),
                             (folder, "Game.exe", True, "www/index.html"), chosen)

    def test_other_programs_beside_the_game(self):
        """A launcher, one for the settings: the app gets its name and icon from the game's own program."""
        other, new, old = fixtures.exe(), fixtures.exe(imports=["nw_elf.dll"]), fixtures.exe(imports=["ffmpegsumo.dll"])
        for number, (programs, chosen, own, app) in enumerate((
                ({"Config.exe": other, "Sakura.exe": new}, "", "Sakura.exe", "Sakura"),
                ({"Config.exe": other, "Sakura.exe": old}, "Config.exe", "Sakura.exe", "Sakura"),
                ({"Config.exe": other, "Game.exe": new}, "Config.exe", "Game.exe", "さくらの冒険"),
                ({"nw.exe": new, "Sakura.exe": new}, "nw.exe", "nw.exe", "さくらの冒険"),
                ({"Config.exe": other, "Game.exe": other}, "", "Game.exe", "さくらの冒険"),  # it can't be told here
                ({"Config.exe": other, "Sakura.exe": other}, "Sakura.exe", "Sakura.exe", "Sakura"))):
            folder = mv_game(self.tmp / str(number))
            (folder / "Game.exe").unlink()
            game, backend = detect.identify(put(folder, programs) / chosen)
            self.assertEqual((backend, game.exe.name, game.app_name, game.title), (mv, own, app, "さくらの冒険"),
                             f"{', '.join(programs)}; chosen: {chosen or 'the folder'}")

    def test_only_the_web_files(self):
        folder = put(self.tmp / "Moon Tale", {"index.html": "", "js/rpg_core.js": "", "data/System.json": "{broken"})
        game = mv.inspect(Source(folder))
        self.assertEqual((game.engine, game.engine_version, game.title, game.exe, game.facts["runtime_here"]),
                         ("rpgmaker-mv", None, "Moon Tale", None, False))
        # a copy for web browsers has package.json (with the window's size) in "www"
        put(self.tmp / "web/www", {"index.html": "", "js/rpg_core.js": "", "package.json": {
            "main": "index.html", "window": {"title": "Web Tale", "width": 1024}}})
        game = mv.inspect(Source(self.tmp / "web"))
        self.assertEqual((game.title, game.facts["page"], game.facts["window"][0]), ("Web Tale", "www/index.html", 1024))

    def test_json_as_people_leave_it(self):
        folder = mv_game(self.tmp / "game", **{
            "package.json": b"\xef\xbb\xbf" + b'{"main": "www\\\\index.html", "window": {"width": 640,},}'})
        game = mv.inspect(Source(folder))
        self.assertEqual((game.facts["page"], game.facts["window"][0]), ("www/index.html", 640))

        folder = put(self.tmp / "game", {"package.json": """{ // the start
            "main": "www/index.html", /* "main": "none.html",
            */ "window": {"title": "a // b /* c */ \\\" ,}", "width": 800, // "width": 1,
            }, }"""})
        self.assertEqual(mv._json(folder / "package.json"), {
            "main": "www/index.html", "window": {"title": 'a // b /* c */ " ,}', "width": 800}})

    def test_a_first_page_of_the_games_own(self):
        """A launcher or a script beside www, which opens the game itself: it's an RPG Maker game all the same."""
        for number, first in enumerate(("launcher.html?a=1", "main.js", "start/launcher.html")):
            game = self.game(name=str(number), **{
                "package.json": {"main": first}, first.partition("?")[0]: "<script src='js/main.js'>", "js/main.js": "",
                "start/js/main.js": "", "www/movies/A.mp4": b""})
            self.assertEqual((game.engine, game.title, game.engine_version, game.problems, game.facts["page"]),
                             ("rpgmaker-mv", "さくらの冒険", "1.6.2", [], first.partition("?")[0]))
            self.assertEqual([path.parent.name for path in mv.saves(game).seed], ["save", "save"])
            own = dict((name, path) for path, name in mv._own_files(game))
            self.assertLessEqual({first.partition("?")[0].split("/")[0], "www/index.html"}, set(own))
            self.assertNotIn("www", own)  # its saves would be in there
            self.assertIn("aac", [need.id for need in mv.needs(game, {})])
            self.assertEqual(mv._icons(game), [game.folder / "www/icon/icon.png"])
            package = json.loads(mv._manifest(game, "profile", "~/saves"))
            self.assertEqual((package["main"], package["game-transfer"]["web"]), (first, "www"))

    def test_other_nwjs_games(self):
        game = self.game(nw_game)
        self.assertEqual((game.engine, game.title, game.app_name, game.support, game.facts["page"], game.facts["options"]),
                         ("nwjs", "Pocket Tower", "Tower", "experimental", "game/index.html", "?mode=1"))
        put(self.tmp / "packed", {"nw.dll": b"", "Fun.exe": fixtures.exe(), "package.nw/index.html": "",
                                  "package.nw/package.json": {"main": "index.html"}})
        game = mv.inspect(Source(self.tmp / "packed"))
        self.assertEqual((game.engine, game.folder.name, game.title, game.facts["runtime_here"]),
                         ("nwjs", "package.nw", "Fun", False))

    def test_not_ours(self):
        put(self.tmp, {"index.html": ""})  # outside of the folders below
        for name, files in {"a web page": {"index.html": "", "js/app.js": ""},
                            "Node.js, no window": {"package.json": {"main": "index.js"}, "index.js": ""},
                            "Electron": {"package.json": {"main": "index.html"}, "index.html": "", "ffmpeg.dll": b""},
                            "outside": {"nw.dll": b"", "package.json": {"main": "../index.html"}},
                            "a page elsewhere": {"nw.dll": b"", "package.json": {"main": "https://example.com/a.html"}},
                            "damaged": {"nw.dll": b"", "package.json": "[1, 2", "index.html": ""}, "empty": {}}.items():
            (self.tmp / name).mkdir()
            self.assertIsNone(mv.inspect(Source(put(self.tmp / name, files))), name)

    def told(self, path):
        """The problem with a game that can't be converted; everything that is asked about any game gets an answer."""
        out = preflight.preflight(path)
        game, backend = detect.identify(path)
        backend.saves(game), backend.needs(game, {})
        self.assertEqual((backend, out["ok"], out["blockers"]), (mv, False, game.problems))
        for text in game.problems:
            self.assertNotRegex(language.translate(text, "zh-Hans"), " (the|is|are) ")
        return " ".join(game.problems)

    def test_a_game_in_one_file(self):
        """Doing what the text says leads to the game, whether the new folder is chosen or the one around it."""
        own = {"mv": put(self.tmp / "own", {"package.json": {"main": "www/index.html"}, "www/index.html": "<html>",
                                            "www/js/rpg_core.js": "", "www/data/System.json": {"gameTitle": "夜の庭"},
                                            "www/img/霧が.png": "fog"}),
               "other": put(self.tmp / "other", {"package.json": {"main": "index.html"}, "index.html": "<html>"})}
        for name, folder in own.items():
            shutil.make_archive(str(self.tmp / name), "zip", folder)
            packed, title = (self.tmp / f"{name}.zip").read_bytes(), "夜の庭" if name == "mv" else f"Dr. Fog's {name}"
            game = put(self.tmp / "1" / f"Dr. Fog's {name}", {
                **WINDOWS, "Game.exe": fixtures.exe(), "package.nw": packed})
            for chosen in (game, game / "Game.exe", game / "package.nw"):
                self.assertIn("change its name to package.zip", self.told(chosen))
            (game / "package.nw").rename(game / "package.zip")  # what Finder does then
            subprocess.run(["/usr/bin/ditto", "-x", "-k", game / "package.zip", game / "package"], check=True)
            self.check_unpacked(game, title)
            inside = put(self.tmp / "2" / f"Dr. Fog's {name}", {**WINDOWS, "Game.exe": fixtures.exe(appended=packed)})
            line = self.told(inside).partition("The line: ")[2]
            done = subprocess.run(["/bin/sh", "-c", line], capture_output=True, text=True, cwd=self.tmp)
            self.assertEqual((done.returncode, done.stdout + done.stderr), (0, ""))
            self.check_unpacked(inside, title)
            for file in filter(Path.is_file, folder.rglob("*")):  # every one, also those with other letters than a to z
                self.assertEqual((inside / "package" / file.relative_to(folder)).read_bytes(), file.read_bytes())
        (game / "package.zip").rename(game / "package.nw")
        self.check_unpacked(game, title)  # also with the packed file still there
        shutil.rmtree(game / "package")
        put(game, {"package.nw": packed[:-30], "package.json": {"main": "../other/index.html"}})
        self.assertIn("this file is damaged", self.told(game))
        self.assertEqual(detect.identify(game)[0].facts["web"], "www")  # nothing outside of it is looked through

    def test_names_in_a_game_in_one_file(self):
        """The line has to bring out every file, however the names are written: in UTF-8 without saying so, with the
        backslashes of some Windows programs, or in the code page of a country (the conversion puts those right)."""
        class Entry(zipfile.ZipInfo):
            def _encodeFilenameFlags(self):
                return self.filename.encode(self.comment.decode()), 0

        for number, (code_page, slash, name) in enumerate((("utf-8", "/", "主角の家"), ("ascii", "\\", "home"),
                                                           ("gbk", "/", "战斗开始"), ("cp932", "/", "表紙の絵"))):
            files = {"package.json": {"main": "www/index.html"}, "www/index.html": "", "www/js/rpg_core.js": "",
                     "www/data/System.json": {"gameTitle": "A", "title1Name": name}, f"www/img/titles1/{name}.png": "x"}
            packed = io.BytesIO()
            with zipfile.ZipFile(packed, "w") as z:
                for path, content in files.items():
                    entry = Entry(path.replace("/", slash))
                    entry.comment = code_page.encode()
                    z.writestr(entry, content if isinstance(content, str) else json.dumps(content, ensure_ascii=False))
            folder = put(self.tmp / f"{number} it's", {**WINDOWS, "Game.exe": fixtures.exe(appended=packed.getvalue())})
            line = self.told(folder).partition("The line: ")[2]
            done = subprocess.run(["/bin/sh", "-c", line], capture_output=True, text=True, cwd=self.tmp)
            self.assertEqual((done.returncode, done.stdout + done.stderr), (0, ""))
            game = detect.identify(folder)[0]
            found = {filenames.right_name(str(file.relative_to(game.folder)), game.facts)
                     for file in game.folder.rglob("*") if file.is_file()}
            self.assertEqual(found, set(files))

    def check_unpacked(self, folder, title):
        for chosen in (folder, folder / "package"):
            game, backend = detect.identify(chosen)
            self.assertEqual((backend, game.problems, game.folder, game.title, game.app_name, game.exe),
                             (mv, [], folder / "package", title, title, folder / "Game.exe"))
            self.assertEqual({name.split("/")[0] for _path, name in mv._own_files(game)},
                             {"www"} if title == "夜の庭" else {"index.html"})

    def test_incomplete_copies(self):
        mv_page = '<!-- <script src="js/main.js"> --><script src="js/rpg_core.js">'
        mz_page = "<script src='js/main.js'>"
        engine = {"js/main.js": 'const scriptUrls = ["js/rmmz_core.js"];'}
        for number, (make, files, gone, name) in enumerate((
                (mv_game, {}, "www", "www/index.html"), (mz_game, {}, "index.html", "index.html"),
                (nw_game, {}, "game", "game/index.html"),
                (mv_game, {"www/index.html": mv_page}, "www/js", "www/js/rpg_core.js"),
                (mz_game, {"index.html": mz_page}, "js", "js/main.js"),
                (mz_game, {"index.html": mz_page, **engine}, "js/rmmz_core.js", "js/rmmz_core.js"))):
            folder = make(self.tmp / str(number), **files)
            self.assertEqual(detect.identify(folder)[0].problems, [])
            shutil.rmtree(folder / gone) if (folder / gone).is_dir() else (folder / gone).unlink()
            for chosen in (folder, next(folder.glob("*[er].exe"))):
                self.assertIn(f"can't start without its file {name}, which", self.told(chosen))
        put(self.tmp / "web", {"index.html": mv_page})  # a copy without NW.js
        self.assertIn("js/rpg_core.js", self.told(self.tmp / "web"))
        put(self.tmp / "box", {**WINDOWS, "Game.exe": fixtures.exe(sections=[(".enigma1", b"x")])})
        self.assertIn("with Enigma Virtual Box", self.told(self.tmp / "box"))

    def test_pages_that_do_without_the_script(self):
        """Many games that weren't made with RPG Maker have a js/main.js, too."""
        for number, (page, files) in enumerate((
                ('<script>\n// load("js/main.js")\n</script><script src="app.js"></script>', {}),
                ('<base href="app/"><script src="js/main.js"></script>', {"game/app/js/main.js": ""}),
                ('<script src="js/main.js"></script>', {"game/js/plugins.js": ""}))):
            game = self.game(nw_game, name=str(number), **{"game/index.html": page, **files})
            self.assertEqual(game.problems, [], page)
        # with the engine's data, or the name that MZ gives every game, it is one of RPG Maker's
        for name, files in (("data", {"game/data/System.json": {}}),
                            ("name", {"package.json": {"name": "rmmz-game", "main": "game/index.html"}})):
            folder = nw_game(self.tmp / name, **{"game/index.html": page, **files})
            self.assertIn("without its file game/js/main.js, which", self.told(folder))

    def test_nwjs_files_around_another_game(self):
        """A launcher made with NW.js beside a game or above it: what counts is the game."""
        ace = {"Game.exe": fixtures.exe(), "Game.rgss3a": b"RGSSAD\0\3", "Game.ini":
               "[Game]\r\nLibrary=System\\RGSS301.dll\r\nScripts=Data\\Scripts.rvdata2\r\nTitle=Night Garden\r\n"}
        below = {f"Game/{name}": content for name, content in ace.items()}
        launcher = {"launcher/package.json": {"main": "index.html"}, "launcher/index.html": ""}
        chapter = {"games/One/index.html": "", "games/One/js/rpg_core.js": ""}
        lost = {"package.json": {"main": "missing.html"}}
        for number, (files, engine, folder) in enumerate((
                ({**WINDOWS, **ace}, "rpgmaker-ace", ""), ({**WINDOWS, **ace, **lost}, "rpgmaker-ace", ""),
                ({**WINDOWS, **ace, **launcher}, "rpgmaker-ace", ""), ({**WINDOWS, **below}, "rpgmaker-ace", "Game"),
                ({**WINDOWS, **below, **lost}, "rpgmaker-ace", "Game"),
                ({**WINDOWS, **chapter}, "rpgmaker-mv", "games/One"),
                ({**{f"nwjs/{name}": b"MZ" for name in WINDOWS}, **below}, "rpgmaker-ace", "Game"))):
            top = put(self.tmp / str(number), files)
            game, _backend = detect.identify(top)
            self.assertEqual((game.engine, game.folder, game.problems), (engine, top / folder, []), sorted(files))

    def test_two_games_beside_one_nwjs(self):
        for one, two in (("Chapter 1", "Chapter 2"), ("package", "package 2")):
            top = put(self.tmp / one, {**WINDOWS, "nw.exe": fixtures.exe()})
            for name in (one, two):
                put(top / name, {"package.json": {"main": "www/index.html"}, "www/index.html": "",
                                 "www/js/rpg_core.js": ""})
            text = f"This folder has more than one game: {one}, {two}. Choose one of them."
            with self.assertRaisesRegex(InputError, text):
                detect.identify(top)
            self.assertEqual(self.told(top / "nw.exe"), text)
            self.assertEqual(detect.identify(top / two)[0].problems, [])
        for number in range(6):  # not all of them are named
            put(top / f"part {number}", {"package.json": {"main": "www/index.html"}, "www/index.html": "",
                                         "www/js/rpg_core.js": ""})
        self.assertRegex(self.told(top / "nw.exe"), "game: package, package 2, part 0, .*, part 2 and 3 more. Choose")

    def test_other_nwjs_games_that_cant_be_converted(self):
        for name, files in (("page", {"package.json": {"main": "http://example.com"}}), ("only the engine", {})):
            folder = put(self.tmp / name, {**WINDOWS, "Game.exe": fixtures.exe(), **files})
            game, backend = detect.identify(folder)
            self.assertIsNone(backend)
            self.assertRegex(game.problems[0], "those yet. Only those .* package.json .* copy or unpack the whole game")
            self.assertNotRegex(language.translate(game.problems[0], "zh-Hans"), "Only|yet|copy")

    def test_compiled_code(self):
        """Without the engine's own scripts there is no game; without one plugin there may be."""
        load, plugins = "nw.Window.get().evalNWBin(null, 'x.bin')", [{"name": "on", "status": True},
                                                                     {"name": "sub/off", "status": False},
                                                                     {"name": "ガ", "status": True}]
        for number, (files, whole, named) in enumerate((
                ({"www/index.html": f"<script>{load}</script>"}, True, []), ({"www/js/main.js": load}, True, []),
                ({"www/js/rpg_core.js": load}, True, []), ({"www/js/plugins.js": load}, True, []),
                ({"www/js/plugins/on.js": load, "www/js/plugins/sub/off.js": load}, False, ["www/js/plugins/on.js"]),
                ({"www/js/plugins/on.js": "", "www/js/libs/a.js": load}, False, ["www/js/libs/a.js"]),
                ({"www/js/plugins/On.js": load, "www/js/plugins/カ\u3099.js": load}, False,  # as the Mac may write them
                 ["www/js/plugins/On.js", "www/js/plugins/カ\u3099.js"]),
                ({"www/js/plugins/sub/off.js": load, "www/js/plugins/not in the list.js": load}, False, []))):
            files = {"www/js/plugins.js": f"var $plugins =\n{json.dumps(plugins)};\n", **files}
            game = self.game(name=str(number), **files)
            self.assertEqual(["No Mac version" in text for text in game.problems], [True] * whole, files)
            needs = [need for need in mv.needs(game, {}) if need.id == "compiled"]
            self.assertEqual([(need.status, need.files) for need in needs], [("warning", named)] * bool(named), files)
        game = self.game(mz_game, name="mz", **{"js/plugins/on.js": load, "js/plugins.js": "// nothing"})
        self.assertEqual((game.problems, game.facts["compiled"]), ([], ["js/plugins/on.js"]))
        self.assertTrue(self.game(mz_game, name="mz 2", **{"js/rmmz_managers.js": load}).problems)


class ChecklistTests(Case):
    def test_the_engine(self):
        need, = mv.needs(self.game(), {})
        self.assertEqual((need.id, need.status), ("nwjs", "ready"))
        self.assertIn("downloaded once (185 MB)", need.summary)
        (self.tmp / "data/runtimes" / mv.APP).mkdir(parents=True)
        self.assertNotIn("downloaded", mv.needs(self.game(), {})[0].summary)

    def test_an_old_mac(self):
        for version, blocked in (("12.7.6", True), ("13.0", False), ("26.2", False), ("", False)):
            with mock.patch("platform.mac_ver", lambda v=version: (v, ("", "", ""), "arm64")):
                self.assertEqual([n.blocking for n in mv.needs(self.game(), {})], [True, False] if blocked else [False],
                                 version)

    def test_files_that_only_work_on_windows(self):
        game = self.game(**{"greenworks.js": "", "www/js/plugins/greenworks-win64.node": b"", "steam_api.dll": b"",
                            "www/lib/helper.dll": b"", "www/lib/tool.exe": b"", "www/movies/A.mp4": b"",
                            "www/movies/B.mp4": b"", "www/movies/B.webm": b"", "www/audio/bgm/C.m4a": b"",
                            "www/audio/bgm/C.ogg": b""})
        needs = {n.id: n for n in mv.needs(game, {})}
        self.assertEqual({k: (n.status, n.blocking, n.files) for k, n in needs.items() if k != "nwjs"}, {
            "steam": ("warning", False, ["www/js/plugins/greenworks-win64.node"]),
            "native": ("warning", False, ["www/lib/helper.dll", "www/lib/tool.exe"]),
            "aac": ("warning", False, ["www/movies/A.mp4"])})


class RuntimeCase(Case):
    """With a small archive in the place of the real NW.js."""

    def setUp(self):
        super().setUp()
        top = f"nwjs-v{mv.VERSION}-osx-arm64/"
        plist = plistlib.dumps({"CFBundleExecutable": "nwjs", "CFBundleURLTypes": [1], "CFBundleDocumentTypes": [1],
                                "LSFileQuarantineEnabled": True, "LSMinimumSystemVersion": "13.0"})
        self.zip = self.tmp / "source.zip"
        with zipfile.ZipFile(self.zip, "w") as z:
            z.writestr(top + "nwjs.app/Contents/Info.plist", plist)
            program = zipfile.ZipInfo(top + "nwjs.app/Contents/MacOS/nwjs")
            program.external_attr = 0o100755 << 16
            z.writestr(program, "#!/bin/sh\nexec sleep 1\n")
        patch = mock.patch.object(mv, "SHA256", hashlib.sha256(self.zip.read_bytes()).hexdigest())
        patch.start()
        self.addCleanup(patch.stop)
        self.downloads = []
        self.ctx = types.SimpleNamespace(runtimes=self.tmp / "data/runtimes", download=self.download,
                                         stage=lambda *a: None)

    def download(self, url, dst, checksum, message):
        self.downloads.append((url, checksum))
        shutil.copy(self.zip, dst)
        subprocess.run(["/usr/bin/xattr", "-w", "com.apple.quarantine", "0081;0;Safari;", str(dst)], check=True)


class RuntimeTests(RuntimeCase):
    def test_prepare(self):
        app = mv.prepare(None, self.ctx)
        self.assertEqual(self.downloads, [(mv.URL, mv.SHA256)])
        self.assertTrue(os.access(app / "Contents/MacOS/nwjs", os.X_OK))
        info = plistlib.loads((app / "Contents/Info.plist").read_bytes())
        self.assertEqual(info, {"CFBundleExecutable": "nwjs", "LSMinimumSystemVersion": "13.0"})
        self.check_the_cache()
        self.assertEqual(mv.prepare(None, self.ctx), app)
        self.assertEqual(len(self.downloads), 1)

    def check_the_cache(self):
        """Nothing is left there but the two apps. The second one, for test starts, has no icon in the Dock and nothing
        that macOS would check anew: it only has a link to the program of the first."""
        app, quiet = self.ctx.runtimes / mv.APP / "Contents", self.ctx.runtimes / mv.QUIET_APP / "Contents"
        self.assertEqual({p for p in (self.ctx.runtimes / "nwjs").rglob("*") if p.is_symlink() or p.is_file()},
                         {contents / name for contents in (app, quiet) for name in ("Info.plist", "MacOS/nwjs")})
        self.assertEqual(plistlib.loads((quiet / "Info.plist").read_bytes()),
                         dict(plistlib.loads((app / "Info.plist").read_bytes()), LSBackgroundOnly=True))
        self.assertFalse(os.readlink(quiet / "MacOS/nwjs").startswith("/"))  # it stays right when the cache is moved
        self.assertTrue(os.path.samefile(quiet / "MacOS/nwjs", app / "MacOS/nwjs"))

    def test_half_a_cache(self):
        for missing, downloads in ((mv.QUIET_APP, 1), (mv.APP, 2)):  # an earlier version made only one of them
            mv.prepare(None, self.ctx)
            shutil.rmtree(self.ctx.runtimes / missing)
            mv.prepare(None, self.ctx)
            self.check_the_cache()
            self.assertEqual(len(self.downloads), downloads, missing)

    def test_the_mark_for_downloads(self):
        """macOS might not start a program with it. Unpacking passes it on to every file."""
        app = mv.prepare(None, self.ctx)
        marks = subprocess.run(["/usr/bin/xattr", "-r", str(app)], capture_output=True, text=True, check=True).stdout
        self.assertNotIn("quarantine", marks)

    def test_two_conversions_at_the_same_time(self):
        """The other one takes the archive as soon as it is there, and has finished before this one."""
        app, quiet = self.ctx.runtimes / mv.APP, self.ctx.runtimes / mv.QUIET_APP
        other = types.SimpleNamespace(**vars(self.ctx))

        def download(url, dst, *more):
            self.download(url, dst, *more)
            if len(self.downloads) == 1:
                mv.prepare(None, other)
                (app / "Contents/of the other one").touch()
                shutil.rmtree(quiet)
        self.ctx.download = download

        def load(file, real=plistlib.load):
            info = real(file)
            if Path(file.name).parent.parent == app:  # this one is just making quiet.app
                self.assertFalse(quiet.exists())  # not half of it
                (quiet / "Contents/of the other one").mkdir(parents=True)
            return info
        with mock.patch.object(plistlib, "load", load):
            self.assertEqual(mv.prepare(None, self.ctx), app)
        self.assertEqual(len(self.downloads), 3)
        self.assertTrue((app / "Contents/of the other one").exists())
        self.assertEqual(os.listdir(quiet / "Contents"), ["of the other one"])
        self.assertEqual(os.listdir(self.ctx.runtimes / "nwjs"), [mv.VERSION])
        self.assertEqual(sorted(os.listdir(app.parent)), ["nwjs.app", "quiet.app"])

    def test_an_archive_that_is_something_else(self):
        self.zip.write_bytes(b"not a zip")
        with self.assertRaises(ToolError):
            mv.prepare(None, self.ctx)
        self.assertFalse((self.ctx.runtimes / mv.APP).exists())

    def test_the_addresses(self):
        self.assertRegex(mv.URL, rf"^https://dl\.nwjs\.io/v{re.escape(mv.VERSION)}/nwjs-v[\d.]+-osx-arm64\.zip$")


class AppTests(RuntimeCase):
    """What build() and run() make of a game."""

    def build(self, game):
        runtime = mv.prepare(game, self.ctx)
        app = macapp.AppBuilder(self.tmp / "out" / f"{game.app_name}.app", game.app_name, game.title,
                                macapp.identifier(game.engine, game.title))
        mv.build(game, runtime, app, self.ctx)
        app.finish()
        macapp.sign(app.path)
        return app.path / "Contents"

    def contents(self, app):
        inside = app / "Resources/app.nw"
        return sorted(p.relative_to(inside).as_posix() for p in inside.rglob("*") if p.is_file())

    def test_mv(self):
        before = snapshot(mv_game(self.tmp / "game", title="ドラゴンが"))
        game = detect.identify(self.tmp / "game")[0]
        app = self.build(game)
        self.assertEqual(self.contents(app), [
            "game-transfer/files.js", "game-transfer/page.js", "package.json", "www/data/System.json", "www/icon/icon.png",
            "www/img/titles1/A.rpgmvp", "www/index.html", "www/js/rpg_core.js"])
        self.assertEqual(snapshot(self.tmp / "game"), before)
        package = json.loads((app / "Resources/app.nw/package.json").read_text(encoding="utf-8"))
        self.assertEqual((package["name"], package["main"]), ("Game Transfer/Profiles/ドラゴンが", "www/index.html"))
        self.assertEqual(package["window"], {"title": "ドラゴンが", "width": 1280, "height": 720,
                                             "icon": "www/icon/icon.png"})
        self.assertEqual(package["game-transfer"]["saves"], f"~/{SAVES}/ドラゴンが")
        self.assertTrue((app / "Resources/app.nw" / package["inject_js_start"]).is_file())
        switches = package["chromium-args"].split()
        self.assertEqual(switches, mv.SWITCHES + ["--force-color-profile=srgb"])  # not those for old Windows versions
        self.assertNotIn("--no-sandbox", switches)  # only in the test start
        info = plistlib.loads((app / "Info.plist").read_bytes())
        self.assertEqual((info["CFBundleName"], info["CFBundleIconFile"]), ("ドラゴンが", "AppIcon"))
        self.assertFalse(set(info) & set(mv.BROWSER_KEYS))

    def test_mz_and_files_from_a_cd(self):
        folder = mz_game(self.tmp / "game", **{".git/config": "", "movies/a.webm": b"x"})
        for path in sorted(folder.rglob("*"), reverse=True):
            os.chmod(path, 0o555 if path.is_dir() else 0o444)
        self.addCleanup(subprocess.run, ["/bin/chmod", "-R", "u+w", str(self.tmp)])
        app = self.build(detect.identify(folder)[0])
        self.assertEqual(self.contents(app), ["data/System.json", "game-transfer/files.js", "game-transfer/page.js",
                                              "index.html", "js/main.js", "js/rmmz_core.js", "movies/a.webm",
                                              "package.json"])
        self.assertTrue(os.access(app / "Resources/app.nw/movies/a.webm", os.W_OK))
        package = json.loads((app / "Resources/app.nw/package.json").read_text(encoding="utf-8"))
        self.assertEqual((package["window"]["width"], package["window"]["height"]), (816, 624))

    def test_names_that_nwjs_uses_as_well(self):
        """A game's own texts in "locales", beside those of NW.js, and its own page credits.html."""
        own = {"locales/ja.json": "ja", "locales/en/ui.json": "en", "locales/en/x.pak": "own", "credits.html": "Thanks!"}
        for number, make in enumerate((mz_game, nw_game)):
            game = self.game(make, name=str(number), **{"locales/fr.pak": b"MZ", **own})
            work = self.tmp / f"work {number}"
            work.mkdir()
            app = self.build(game)
            mv.run(game, self.tmp / "nwjs.app", self.tmp / "my saves", work)
            for place in (app / "Resources/app.nw", work):
                self.assertEqual({name: (place / name).read_text() for name in own}, own)
                self.assertEqual(sorted(os.listdir(place / "locales")), ["en", "ja.json"])

    def test_what_a_game_asks_of_nwjs(self):
        """A start script of its own, which runs after ours, and an icon that may not be there."""
        for icon, kept in (("www/icon/icon.png", True), ("icon.png", False), (5, False)):
            game = self.game(name=str(icon)[:4], **{"package.json": {
                "main": "www/index.html", "inject_js_start": "www/js/first.js", "window": {"icon": icon}}})
            package = json.loads(mv._manifest(game, "profile", "~/saves"))
            self.assertEqual((package["inject_js_start"], package["game-transfer"]["start"]),
                             ("game-transfer/page.js", "www/js/first.js"))
            self.assertEqual("icon" in package["window"], kept, icon)

    def test_other_nwjs_game(self):
        game = self.game(nw_game, **{"save/settings.json": "{}"})
        app = self.build(game)
        package = json.loads((app / "Resources/app.nw/package.json").read_text(encoding="utf-8"))
        self.assertEqual(package["main"], "game/index.html?mode=1")
        # its browser data may be all the saves it has
        self.assertEqual(package["name"], "Game Transfer/Saves/Pocket Tower/Browser data")
        self.assertEqual(self.contents(app), ["game-transfer/files.js", "game-transfer/page.js", "game/index.html",
                                              "package.json"])
        spec = mv.saves(game)
        self.assertEqual((spec.folder, [p.name for p in spec.seed]), (f"~/{SAVES}/Pocket Tower", ["settings.json"]))
        self.assertIn("browser data", spec.note)

    def test_playing_without_converting(self):
        folder = mv_game(self.tmp / "game")
        before, work = snapshot(folder), self.tmp / "work"
        work.mkdir()
        spec = mv.run(detect.identify(folder)[0], self.tmp / "nwjs.app", self.tmp / "my saves", work)
        self.assertEqual(spec.argv, [str(self.tmp / "nwjs.app/Contents/MacOS/nwjs"), str(work)])
        self.assertTrue((work / "www/index.html").is_symlink() and (work / "www/data/System.json").is_file())
        self.assertFalse((work / "www").is_symlink() or (work / "www/save").exists() or (work / "nw.dll").exists())
        package = json.loads((work / "package.json").read_text(encoding="utf-8"))
        self.assertEqual((package["game-transfer"]["saves"], package["game-transfer"]["original"]),
                         (str(self.tmp / "my saves"), str(folder)))
        shutil.rmtree(work)  # as the pipeline does afterwards
        self.assertEqual(snapshot(folder), before)

    def test_data_that_cant_be_read(self):
        """A picture whose name has more than a to z makes the converter read the data. The game is still recognised."""
        folder = mv_game(self.tmp / "game", **{"www/img/pictures/霧.rpgmvp": "fog", "www/data/Map001.json": {}})
        (folder / "www/data/Map002.json").symlink_to("not there")
        (folder / "www/data/Map001.json").chmod(0)
        self.assertEqual(detect.identify(folder)[0].engine_name, "RPG Maker MV")

    def test_garbled_names(self):
        """A program for unpacking has read the file names in a wrong code page. A map names the picture, a plugin's
        settings the music, and a script the face."""
        files = {"www/img/pictures/霧.rpgmvp": "fog", "www/audio/bgm/カモメ.rpgmvo": "gulls", "www/img/faces/灯台守.rpgmvp": "face"}
        for name, change in (("garbled", lambda name: name.encode("cp932").decode("mac_roman")), ("right", str)):
            folder = mv_game(self.tmp / name, **{
                "www/data/Map001.json": {"events": [{"code": 231, "parameters": [1, "霧", 0]}]},
                "www/js/plugins.js": r'var $plugins = [{"parameters": {"List": "[\"{\\\"Name\\\":\\\"カモメ\\\"}\"]"}}];',
                "www/js/plugins/a.js": "load('img/faces/灯台守.png');",
                **{"/".join(map(change, path.split("/"))): data for path, data in files.items()}})
            before, work = snapshot(folder), self.tmp / f"work {name}"
            work.mkdir()
            self.assertLessEqual({"霧", "カモメ", "img/faces/灯台守.png"}, set(mv._texts(folder / "www")))
            game = detect.identify(folder)[0]
            self.assertEqual("names" in [need.id for need in mv.needs(game, {})], name == "garbled")
            app = self.build(game)
            mv.run(game, self.tmp / "nwjs.app", self.tmp / "my saves", work)
            for place in (app / "Resources/app.nw", work):
                self.assertEqual({path: (place / path).read_text() for path in files}, files, name)
            self.assertEqual(snapshot(folder), before)
            shutil.rmtree(self.tmp / "out")
        folder = put(self.tmp / "紙の船".encode("cp932").decode("mac_roman"), {  # a game without a title
            "index.html": "", "js/rpg_core.js": "", "data/Map001.json": ["霧"],
            f"img/pictures/{'霧'.encode('cp932').decode('mac_roman')}.png": ""})
        self.assertEqual(detect.identify(folder)[0].title, "紙の船")

    def saves_of(self, old=False, times=(("www/save", 1), ("save", 2)), **files):
        """({name of a save: the folder it was taken from}, SaveSpec, game). times: when a folder was saved last."""
        game = self.game(name=f"game {len(os.listdir(self.tmp))}", **{
            "www/js/rpg_managers.js": OLD_SAVE_FOLDER if old else NEW_SAVE_FOLDER, **files})
        for folder, when in times:
            for path in (game.folder / folder).rglob("*"):
                os.utime(path, (when * 1000, when * 1000))
        spec = mv.saves(game)
        return {path.name: path.parent.relative_to(game.folder).as_posix() for path in spec.seed}, spec, game

    def test_saves_in_two_folders(self):
        """They are never mixed: global.rpgsave of the one doesn't list the saves of the other."""
        beside = {"save/file1.rpgsave": "", "save/file2.rpgsave": "", "save/global.rpgsave": ""}
        inside = {"www/save": ["file1.rpgsave", "global.rpgsave"]}  # mv_game has these
        for old, files, times, found, note in (
                (False, {}, (1, 2), inside, None),
                (False, beside, (2, 1), inside, "Those in www/save were saved last, so the ones in save weren't"),
                (False, beside, (1, 2), {"save": ["file1.rpgsave", "file2.rpgsave", "global.rpgsave"]},
                 "Those in save were saved last, so the ones in www/save weren't"),
                (False, {"save/slots.json": "", "save/file1.rpgsave.bak": ""}, (2, 1),
                 dict(inside, save=["slots.json"]),
                 "Those in www/save were saved last"),  # a plugin's file is no part of the engine's list
                # the first versions of MV save beside www. What is in www is the author's, also when nobody has played
                (True, beside, (2, 1), {"save": ["file1.rpgsave", "file2.rpgsave", "global.rpgsave"]},
                 "The saves in www/save weren't taken: .* keeps its saves in save, .* import the folder www/save"),
                (True, {"www/save/slots.json": ""}, (2, 1), {"www/save": ["slots.json"]}, "www/save weren't taken")):
            seed, spec, _game = self.saves_of(old, zip(("www/save", "save"), times), **files)
            self.assertEqual(seed, {name: folder for folder, names in found.items() for name in names}, (old, files))
            self.assertRegex(spec.note or "None", note or "^None$")
            place = "save" if old or "save" in found and len(found) == 1 else "www\\save"
            self.assertEqual((spec.folder, spec.windows), (f"~/{SAVES}/さくらの冒険", f"{place} in the game's folder"))

    def test_the_other_saves_can_be_imported(self):
        """As the note says."""
        for old, other in ((True, "www/save"), (False, "save")):
            times = ("www/save", 2), ("save", 1)
            _seed, spec, game = self.saves_of(old, times, **{"save/file1.rpgsave": "beside"})
            self.assertIn(f"import the folder {other}.", spec.note)
            now = saves.use(spec.folder, game.folder / other)
            self.assertEqual((Path(now["location"]) / "file1.rpgsave").read_text(), "one" if old else "beside")

    def test_folders_among_the_saves(self):
        """A plugin keeps saves for several players. Only files are copied, so the user is told."""
        seed, spec, _game = self.saves_of(**{"www/save/player2/a/file1.rpgsave": "", "www/save/empty/.DS_Store": "",
                                      "save/auto/x.json": ""})
        self.assertEqual(set(seed), {"file1.rpgsave", "global.rpgsave"})
        self.assertIn("which weren't copied: www/save/player2, save/auto. If", spec.note)
        with mock.patch.dict(os.environ, {"GAMETRANSFER_LANG": "zh-Hans"}):
            self.assertIn("没有一起复制：www/save/player2", language.translate(spec.note))
        spec = mv.saves(self.game(nw_game, **{"save/player2/x": ""}))
        self.assertRegex(spec.note, "browser data.*save/player2")

    def test_the_note_about_many_folders(self):
        """It has several sentences, and a folder's name may look like the end of one."""
        folders = {f"www/save/Dr. {name}/file1.rpgsave": "" for name in "ABCDEFG"}
        _seed, spec, _game = self.saves_of(**{"save/file1.rpgsave": "", **folders})
        self.assertIn("www/save/Dr. E. Not named here: 2 more. If", spec.note)
        chinese = language.translate(spec.note, "zh-Hans")
        self.assertRegex(chinese, "请导入文件夹 www/save。.*www/save/Dr. E。另外还有 2 个")
        self.assertNotRegex(chinese, " (the|weren't|more) ")

    def test_what_the_test_start_looks_for(self):
        spec = mv.boot(self.game())
        marker, failure = spec.markers[0][1], spec.failures[0][0]
        for line, reached, failed in (("[game-transfer] page /www/index.html", False, False),
                                      ("[game-transfer] scene Scene_Boot", False, False),
                                      ("[game-transfer] scene Scene_Title", True, False),
                                      ("[game-transfer] scene Scene_BootLogo", True, False),
                                      ("[game-transfer] error Loading Error", False, True),
                                      ("[game-transfer] script error Uncaught x", False, False)):
            self.assertEqual((bool(re.search(marker, line)), bool(re.search(failure, line))), (reached, failed), line)
        self.assertIn("--no-sandbox", spec.args)  # Chromium can't start its own inside the test start's
        self.assertFalse([a for a in spec.args if "audio" in a or a in mv.HEADLESS])  # the test mode is for playing

    def test_a_test_start_without_a_window(self):
        """The whole way, with a script in NW.js's place in the cache. It says how it was started."""
        folder = mv_game(self.tmp / "game", **{"www/icon/icon.png": test_pipeline._gradient()})  # the picture, too
        runtime = mv.prepare(None, self.ctx)
        (runtime / "Contents/MacOS/nwjs").write_text("""#!/bin/sh
echo "started: $0 $*"
[ "$GAME_TRANSFER_TEST" = quiet ] && [ -f "$1/package.json" ] && echo "[game-transfer] scene Scene_Title"
cp "$1/www/icon/icon.png" "$HOME/game-transfer-picture.png"
exec sleep 30
""")

        def boot(game, real=mv.boot):
            spec = real(game)
            spec.quiet.watch = 0.5
            return spec
        with mock.patch.object(mv, "boot", boot), test_pipeline.scripts_through_sh():
            report = convert.convert(folder, self.tmp / "out", test="quiet")
        check = report["checks"]["boot"]
        self.assertEqual((check["state"], check["window"], report["checks"]["picture"]["state"]),
                         ("passed", False, "passed"), report["checks"])
        started = next(line for line in Path(check["console"]).read_text().splitlines() if line.startswith("started: "))
        self.assertEqual(started.split(" --"), [
            f"started: {runtime.parent}/quiet.app/Contents/MacOS/nwjs {report['app']}/Contents/Resources/app.nw",
            "no-sandbox", "disable-raf-throttling", "disable-backgrounding-occluded-windows",
            "disable-renderer-backgrounding", "headless", "screen-info={1920x1080}",
            # the folder that NW.js would take by itself. In the headless mode it crashes without this switch
            "user-data-dir=Library/Application Support/Game Transfer/Profiles/さくらの冒険", "mute-audio",
            "disable-audio-output"])

    def test_games_that_could_show_up_all_the_same(self):
        for number, (page, window, quiet) in enumerate((
                ("game/index.html", {"fullscreen": True, "show": False}, True), ("game/start.JS", {}, False),
                ("game/index.html", {"kiosk": True}, False), ("game/index.html", {"show_in_taskbar": False}, False),
                ("game/index.html", "none", True))):
            game = mv.inspect(Source(nw_game(self.tmp / str(number), **{
                "game/start.JS": "", "package.json": {"main": page, "window": window}})))
            self.assertEqual(bool(mv.boot(game).quiet), quiet, (page, window))


FILES_TEST = r"""
const fs = require('fs'), path = require('path'), url = require('url');
const [script, game, saves, original] = process.argv.slice(2), r = {};
fs.mkdirSync(saves, {recursive: true});
const files = require(script);
files.install(game, 'www', saves, original);
process.chdir(game);
const web = path.join(game, 'www'), text = f => fs.readFileSync(f, 'utf8');
(async () => {
    fs.writeFileSync(path.join(web, 'save', 'a.txt'), 'engine');
    fs.writeFileSync('www\\save\\b.txt', 'windows');
    fs.writeFileSync('SAVE/c.txt', 'beside www');
    fs.writeFileSync('/save/d.txt', 'old version');
    fs.writeFileSync(url.pathToFileURL(path.join(web, 'save/e.txt')), 'address');
    fs.writeFileSync(Buffer.from(path.join(web, 'save/f.txt')), 'bytes');
    fs.writeFileSync(path.join(web, 'save', '\u30b2.txt').normalize('NFD'), 'two forms');
    r.list = fs.readdirSync('www/save').map(n => n.normalize('NFC')).sort();
    r.read = [text('www/save/a.txt'), text(path.join(process.cwd(), 'save', 'b.txt')), fs.existsSync('www/save/none')];
    await fs.promises.writeFile('www/save/g.txt', 'promise');
    await new Promise(done => fs.appendFile('www/save/g.txt', ' callback', done));
    await fs.promises.rename('www/save/g.txt', 'www/save/h.txt');
    r.renamed = [fs.existsSync('www/save/g.txt'), text('www/save/h.txt')];
    fs.unlinkSync('www/save/h.txt');
    const fd = fs.openSync('www/save/i.bin', 'w');
    fs.writeSync(fd, 'abc');
    fs.closeSync(fd);
    await new Promise(done => fs.createWriteStream('www/save/j.txt').end('stream', done));

    // files that came with the game
    fs.appendFileSync('www/data/Items.json', ' more');
    r.items = text('www/data/Items.json');
    fs.writeFileSync('www/data/Notes.json', 'new');
    r.data = fs.readdirSync('www/data').sort();
    r.types = fs.readdirSync('www/data', {withFileTypes: true}).every(e => e.isFile());
    r.callback = await new Promise(done => fs.readdir('www/data', (e, l) => done([e, l.length])));
    fs.unlinkSync('www/data/Map.json');
    r.deleted = fs.existsSync('www/data/Map.json');
    fs.renameSync('www/data/Map.json', 'www/data/Map2.json');
    r.moved = [text('www/data/Map2.json'), fs.existsSync('www/data/Map.json')];
    fs.mkdirSync('shots');
    fs.writeFileSync('shots/1.txt', 'shot');
    fs.linkSync('www/data/Map.json', 'www/data/Map3.json');
    fs.appendFileSync('www/data/Map3.json', ' changed');
    try { fs.writeFileSync('nowhere/x.txt', ''); r.nowhere = 'written'; } catch (e) { r.nowhere = e.code; }

    // as with the old Node.js: no callback, and anything can be written
    const quietly = done => new Promise(next => { done(); setTimeout(next, 200); });
    await quietly(() => {
        fs.mkdir('www/save/old');
        fs.writeFile('www/save/number.txt', 5);
        fs.appendFile('www/save/list.txt', [1, 'two'], undefined);
        fs.appendFile('www/save/bytes.txt', '');
        fs.unlink('www/save/a.txt', null);
        fs.unlink('www/data/Items.json');  // the copy that was changed
    });
    await quietly(() => { fs.rename('www/save/list.txt', 'www/save/renamed.txt'); });
    r.nothing = [['unlink', undefined], ['mkdir', null], ['rename', undefined, undefined]].map(([name, ...args]) => {
        try { fs[name](...args); } catch (e) { return e.code; }  // it must end, and with an error
    });
    fs.writeFileSync('www/save/nothing.txt');
    fs.writeFileSync('www/save/bytes.txt', new Uint8Array([111, 107]));
    await fs.promises.writeFile('www/save/parts.txt', ['a', 'b']);  // a newer way: one part after the other
    r.old = [fs.statSync('www/save/old').isDirectory(), fs.existsSync('www/save/a.txt'), text('www/data/Items.json')];

    // from the page's address, as old MV versions and their plugins do it
    r.address = [text('/www/data/Map.json'), fs.existsSync('/save/d.txt')];
    fs.mkdirSync('/captures/');
    fs.writeFileSync('/captures/1.txt', 'capture');

    // Windows' folders, put together with backslashes
    fs.mkdirSync(saves + '\\Studio');
    fs.writeFileSync(saves + '\\Studio\\deep.txt', 'env');
    fs.writeFileSync(path.join(saves, 'Studio\\joined.txt'), 'env and join');
    fs.writeFileSync(path.dirname(saves) + '\\beside.txt', 'home folder');
    r.windows = [text(saves + '/Studio/deep.txt'), text(path.join(path.dirname(saves), 'beside.txt'))];

    // paths outside of the game
    const outside = path.join(path.dirname(saves), 'outside.txt');
    fs.writeFileSync(outside, 'x');
    r.outside = [text(outside), files.own(outside), files.own(path.join(web, 'save'))];
    if (original) { fs.writeFileSync(path.join(original, 'www/save/k.txt'), 'module folder'); }
    console.log(JSON.stringify(r));
})().catch(e => { console.error(e); process.exit(1); });
"""


@unittest.skipUnless(NODE, "Node.js isn't on this Mac")
class FileScriptTests(Case):
    """rpgmaker_mv_files.js: nothing is written into the game, whatever function a game uses."""

    def play(self, game, original=""):
        (self.tmp / "test.js").write_text(FILES_TEST, encoding="utf-8")
        saves = self.tmp / "saves"
        done = subprocess.run([NODE, str(self.tmp / "test.js"), str(Path(mv.__file__).parent / "rpgmaker_mv_files.js"),
                               str(game), str(saves)] + ([str(original)] if original else []),
                              capture_output=True, text=True, timeout=60)
        self.assertEqual(done.returncode, 0, done.stderr)
        return json.loads(done.stdout), {p.relative_to(saves).as_posix(): p.read_text(encoding="utf-8")
                                         for p in saves.rglob("*") if p.is_file()}

    def check(self, answers, written, more=()):
        names = ["a.txt", "b.txt", "c.txt", "d.txt", "e.txt", "f.txt", "ゲ.txt"]
        self.assertEqual(answers["list"], names)
        self.assertEqual(answers["read"], ["engine", "windows", False])
        self.assertEqual(answers["renamed"], [False, "promise callback"])
        self.assertEqual(answers["items"], "items more")
        self.assertEqual((answers["data"], answers["types"], answers["callback"]),
                         (["Items.json", "Map.json", "Notes.json"], True, [None, 3]))
        self.assertEqual((answers["deleted"], answers["moved"]), (True, ["map", True]))
        self.assertEqual(answers["nowhere"], "ENOENT")
        self.assertEqual(answers["old"], [True, False, "items"])
        self.assertEqual(answers["nothing"], ["ERR_INVALID_ARG_TYPE"] * 3)
        self.assertEqual((answers["address"], answers["windows"]), (["map", True], ["env", "home folder"]))
        self.assertEqual(answers["outside"], ["x", None, str(self.tmp / "saves")])
        self.assertEqual({k: v for k, v in written.items() if not k.startswith("Other files/")}, dict({
            "b.txt": "windows", "c.txt": "beside www", "d.txt": "old version", "e.txt": "address",
            "f.txt": "bytes", "ゲ.txt": "two forms", "i.bin": "abc", "j.txt": "stream",
            "number.txt": "5", "renamed.txt": "1,two", "nothing.txt": "undefined", "bytes.txt": "ok", "parts.txt": "ab",
            "Studio/deep.txt": "env", "Studio/joined.txt": "env and join"}, **dict(more)))
        self.assertEqual({k: v for k, v in written.items() if k.startswith("Other files/")}, {
            "Other files/www/data/Notes.json": "new", "Other files/captures/1.txt": "capture",
            "Other files/www/data/Map2.json": "map", "Other files/www/data/Map3.json": "map changed",
            "Other files/shots/1.txt": "shot"})

    def test_in_the_app(self):
        game = put(self.tmp / "ドラゴン.app/Contents/Resources/app.nw", {
            "www/index.html": "", "www/data/Items.json": "items", "www/data/Map.json": "map"})
        os.chmod(game / "www/data/Items.json", 0o444)
        before = snapshot(game)
        self.check(*self.play(game))
        self.assertEqual(snapshot(game), before)

    def test_links_to_the_game(self):
        """run(): a module's own folder is the real one, behind the link."""
        original = put(self.tmp / "game", {"www/data/Items.json": "items", "www/data/Map.json": "map"})
        (self.tmp / "work/www").mkdir(parents=True)
        (self.tmp / "work/www/data").symlink_to(original / "www/data")
        before = snapshot(original)
        self.check(*self.play(self.tmp / "work", original), more={"k.txt": "module folder"})
        self.assertEqual(snapshot(original), before)

    def test_the_save_folder_is_a_link(self):
        (self.tmp / "other disk").mkdir()
        (self.tmp / "saves").symlink_to(self.tmp / "other disk")
        game = put(self.tmp / "game", {"www/data/Items.json": "items", "www/data/Map.json": "map"})
        self.check(*self.play(game))
        self.assertTrue((self.tmp / "saves").is_symlink())
        self.assertEqual((self.tmp / "other disk/b.txt").read_text(), "windows")


PAGE_TEST = r"""
const fs = require('fs'), path = require('path'), vm = require('vm');
const [script, app, scenario] = process.argv.slice(2);
const manifest = JSON.parse(fs.readFileSync(path.join(app, 'package.json'), 'utf8'));
const listeners = {}, timers = [], frames = [], r = {alerts: []};
const seen = [];  // what the person at the Mac would notice
let now = 0;
const listen = (name, f) => (listeners[name] = listeners[name] || []).push(f);
const fire = (name, event) => (listeners[name] || []).forEach(f => f(event || {}));
const does = name => function (...args) { seen.push([name, ...args]); };
class NWWindow { capturePage(f) { f(Buffer.from('picture')); } }  // made as in NW.js's newwin.js
['setShowInTaskbar', 'enterKioskMode', 'toggleKioskMode'].forEach(name => { NWWindow.prototype[name] = does(name); });
Object.defineProperty(NWWindow.prototype, 'isKioskMode', {get: () => false, set: does('isKioskMode')});
const gameWindow = new NWWindow();
global.window = global;
const documentElement = {appendChild: script => vm.runInThisContext(script.textContent)};
Object.assign(global, {
    require, nw: {__dirname: app, App: {manifest, registerGlobalHotKey: key => nw.Shortcut.registerGlobalHotKey(key)},
                  Menu: function () { this.createMacBuiltin = name => { r.menu = name; }; },
                  Shortcut: {registerGlobalHotKey: does('hot key')}, Tray: does('tray'),
                  Window: {get: () => gameWindow, open: does('open')}},
    Notification: does('notification'), confirm: does('confirm'), prompt: does('prompt'),
    document: {addEventListener: (n, f) => listen('document ' + n, f), getElementById: id => global.box && box[id] || null},
    location: {pathname: '/www/index.html'}, addEventListener: listen, alert: text => r.alerts.push(text),
    setInterval: (f, ms) => timers.push({f, ms, on: true}), clearInterval: id => { timers[id - 1].on = false; },
    requestAnimationFrame: f => frames.push(f), cancelAnimationFrame: id => { frames[id - 1] = null; }
});
Object.assign(document, {documentElement, createElement: () => ({remove() {}})});
Object.defineProperty(global, 'performance', {value: {now: () => now}, configurable: true});
const originalFrame = requestAnimationFrame;
const scriptRan = () => fire('document load', {target: {tagName: 'SCRIPT'}});
const tick = ms => timers.filter(t => t.on && t.ms === ms).forEach(t => t.f());
process.mainModule = {filename: path.join(app, 'www/index.html')};
vm.runInThisContext(fs.readFileSync(script, 'utf8'), {filename: 'page.js'});

function play(perSecond) {
    for (let i = 0; i < perSecond; i++) { Input.update(); TouchInput.update(); }  // both in each step
    now += 1000;
    tick(1000);
}

function replaced(name) {  // by a plugin that doesn't call the old one
    global.Input = {update() {}};
    global.TouchInput = {update() {}};
    scriptRan();
    global[name].update = () => {};
    scriptRan();
    play(60); play(60);
    r.normal = requestAnimationFrame === originalFrame;
    play(120); play(120);
    r.limited = requestAnimationFrame !== originalFrame;
}

const scenarios = {
    saves() {
        global.StorageManager = {
            localFileDirectoryPath: () => path.join(path.dirname(process.mainModule.filename), 'save/'),
            fileDirectoryPath: () => path.join(path.dirname(process.mainModule.filename), 'save/'),
            canMakeWwwSaveDirectory: () => false};
        scriptRan();
        r.engine = [StorageManager.localFileDirectoryPath(), StorageManager.fileDirectoryPath()];
        const first = StorageManager.fileDirectoryPath;
        scriptRan();
        r.once = StorageManager.fileDirectoryPath === first;
        r.can = StorageManager.canMakeWwwSaveDirectory();
        const old = StorageManager.localFileDirectoryPath;
        StorageManager.localFileDirectoryPath = () => path.join(old(), 'player2/');  // a plugin
        scriptRan();
        r.plugin = StorageManager.localFileDirectoryPath();
        StorageManager.localFileDirectoryPath = () => path.join(process.env.NO_SUCH_NAME, 'x');
        fire('load');
        r.windows = StorageManager.localFileDirectoryPath();
        StorageManager.localFileDirectoryPath = () => '/Library/Preferences/My Game/';
        scriptRan();
        r.elsewhere = StorageManager.localFileDirectoryPath();
        StorageManager.localFileDirectoryPath = () => process.env.APPDATA + '\\Studio\\';
        scriptRan();
        r.backslashes = StorageManager.localFileDirectoryPath();
        r.env = 'APPDATA LOCALAPPDATA PROGRAMDATA USERNAME USERPROFILE TEMP TMP'.split(' ').map(n => process.env[n]);
        r.places = [require('os').homedir(), require('os').tmpdir()];
    },
    randomized() {
        vm.runInThisContext("class Main { isPathRandomized() { return true; } }; const main = new Main();");
        scriptRan();
        r.randomized = vm.runInThisContext('main.isPathRandomized()');
    },
    speed() {
        let updates = 0;
        global.TouchInput = {update() {}};
        global.Input = {update: () => { updates++; }};
        scriptRan();
        play(60); play(75); play(61);  // once too fast can be a hiccup
        r.normal = requestAnimationFrame === originalFrame;
        play(165); play(165);
        r.limited = requestAnimationFrame !== originalFrame;
        r.updates = updates;
        // now a display with 165 refreshes in a second, and a game that asks for each
        let calls = 0, others = 0;
        const game = () => { calls++; requestAnimationFrame(game); }, other = () => { others++; requestAnimationFrame(other); };
        requestAnimationFrame(game);
        requestAnimationFrame(other);
        const cancelled = requestAnimationFrame(() => { r.cancelled = 'called'; });
        for (let i = 1, at = 0; i <= 1650; i++) {
            const due = frames.map((f, k) => [f, k]).slice(at);
            at = frames.length;
            if (i === 1) { cancelAnimationFrame(cancelled); }
            due.forEach(([f, k]) => { if (frames[k]) { frames[k] = null; f(5000 + i * 1000 / 165); } });
        }
        r.perSecond = [Math.round(calls / 10), Math.round(others / 10)];
    },
    noInput() { replaced('Input'); },
    noTouchInput() { replaced('TouchInput'); },
    lost() { fire('load'); r.link = fs.lstatSync(manifest['game-transfer'].saves).isSymbolicLink(); },
    test() {
        global.SceneManager = {_scene: null, _sceneStarted: false};
        class Scene_Boot {} class Scene_Title {} class Scene_Left {}
        class Scene_Map { isStarted() { return this.on; } }  // as in MZ
        fire('load');
        SceneManager._scene = new Scene_Boot(); SceneManager._sceneStarted = true; tick(100);
        tick(1000);
        SceneManager._scene = new Scene_Left(); SceneManager._sceneStarted = false; tick(100);  // never on the screen
        SceneManager._scene = new Scene_Title(); tick(100);
        SceneManager._sceneStarted = true; tick(100); tick(100);
        tick(1000); tick(1000);
        SceneManager._scene = new Scene_Map(); tick(100);
        global.box = {ErrorPrinter: {innerText: 'Loading Error\n\nFailed to load: img/x.png'}}; tick(100); tick(100);
        fire('error', {message: 'Uncaught x', filename: 'a.js', lineno: 3});
    },
    own() { r.own = global.seenFirst; },
    window() { fire('load'); tick(100); tick(1000); },  // one without the engine
    noisy() {  // a game that tries everything
        const win = nw.Window.get(), tray = new nw.Tray({title: 'My Game'});
        win.setShowInTaskbar(true); win.enterKioskMode(); win.toggleKioskMode(); win.isKioskMode = true;
        nw.Window.open('b.html', {show_in_taskbar: false, width: 300}); nw.Window.open('c.html');
        const note = new Notification('Hello', {body: 'x'});
        nw.App.registerGlobalHotKey({key: 'F5'});
        alert('Hello\nplayer'); r.answers = [confirm('Really?'), prompt('Your name?', 'Sakura'), prompt('And yours?')];
        if (process.env.GAME_TRANSFER_TEST === 'quiet') {  // what else a game does with these
            tray.on('click', () => {}); tray.menu = null; tray.remove(); note.onclick = null; note.close();
            r.answers.push(Notification.permission, win.isKioskMode);
        }
        r.seen = seen;
    }
};
scenarios[scenario]();
console.log(JSON.stringify(r));
"""


@unittest.skipUnless(NODE, "Node.js isn't on this Mac")
class PageScriptTests(Case):
    """rpgmaker_mv_page.js, in a page made of stand-ins."""

    def page(self, scenario, testing="", saves=None, engine="rpgmaker-mv", start=None):
        saves = saves or self.tmp / "saves"
        app = put(self.tmp / "app", {"www/index.html": "", "package.json": {
            "window": {"title": "My Game"}, "game-transfer": {"saves": str(saves), "web": "www",
                                                              "engine": engine, "lost": "Lost saves.", "start": start}},
            **{f"game-transfer/{name}": text for name, text in mv._scripts()}})
        (self.tmp / "test.js").write_text(PAGE_TEST, encoding="utf-8")
        env = {k: v for k, v in os.environ.items() if k not in (
            "APPDATA", "LOCALAPPDATA", "PROGRAMDATA", "USERNAME", "USERPROFILE", "TEMP", "TMP")}
        env.update({"GAME_TRANSFER_TEST": testing} if testing else {}, USER="sakura")
        done = subprocess.run([NODE, str(self.tmp / "test.js"), str(app / "game-transfer/page.js"), str(app), scenario],
                              capture_output=True, text=True, timeout=60, env=env)
        self.assertEqual(done.returncode, 0, done.stderr)
        *messages, answers = done.stdout.splitlines()
        return json.loads(answers), messages

    def test_the_save_folder(self):
        r, messages = self.page("saves")
        saves = str(self.tmp / "saves")
        self.assertEqual((r["engine"], r["once"], r["can"]), ([saves + "/"] * 2, True, True))
        self.assertEqual((r["plugin"], r["windows"], r["elsewhere"]), (saves + "/player2/", saves + "/", saves + "/"))
        self.assertEqual(r["backslashes"], saves + "/Studio/")
        home, temporary = r["places"]
        self.assertEqual(r["env"], [saves, saves, saves, "sakura", home, temporary, temporary])
        self.assertEqual((r["menu"], r["alerts"], messages), ("My Game", [], []))  # silent in a normal start
        self.assertTrue((self.tmp / "saves").is_dir())

    def test_a_save_folder_that_is_gone(self):
        (self.tmp / "saves").symlink_to("/Volumes/No Such Disk/saves")
        r, _messages = self.page("lost")
        self.assertEqual((r["alerts"], r["link"]), (["Lost saves.\n\n/Volumes/No Such Disk/saves"], True))

    def test_mz_in_a_temporary_folder(self):
        self.assertIs(self.page("randomized")[0]["randomized"], False)

    def test_the_speed(self):
        r, messages = self.page("speed")
        self.assertEqual((r["normal"], r["limited"], r["updates"]), (True, True, 60 + 75 + 61 + 165 + 165))
        self.assertEqual((r["perSecond"], r.get("cancelled"), messages), ([60, 60], None, []))

    def test_the_speed_with_plugins(self):
        for scenario in ("noInput", "noTouchInput"):
            r, _messages = self.page(scenario)
            self.assertEqual((r["normal"], r["limited"]), (True, True), scenario)

    def test_a_start_script_of_the_games_own(self):
        """It finds what ours has prepared, and in a test start nothing that would show up."""
        put(self.tmp / "app", {"www/first.js": "var seenFirst = [process.env.APPDATA, confirm('Really?')];"})
        for testing, answer, said in (("", None, []), ("quiet", True, ["[game-transfer] message: Really?"])):
            r, messages = self.page("own", testing=testing, start="www/first.js")
            self.assertEqual((r["own"], messages), ([str(self.tmp / "saves"), answer], said))
        r, messages = self.page("own", testing="1", start="www/none.js")
        self.assertRegex(messages[0], "script error www/none.js: Error: ENOENT")

    def test_what_the_test_start_reports(self):
        r, messages = self.page("test", testing="1")
        self.assertEqual(messages, ["[game-transfer] " + m for m in (
            "page /www/index.html", "scene Scene_Boot", "scene Scene_Title", "picture of 7 bytes",
            "error Loading Error Failed to load: img/x.png", "script error Uncaught x (a.js:3)")])
        self.assertEqual((self.tmp / "home/game-transfer-picture.png").read_bytes(), b"picture")

    def test_whose_picture_it_is(self):
        """Our script runs in every window. A second one of an RPG Maker game must not take the place of what the engine
        draws; other games have no scenes, there the picture with the most in it is kept."""
        page, picture = "[game-transfer] page /www/index.html", "[game-transfer] picture of 7 bytes"
        self.assertEqual(self.page("window", testing="1")[1], [page])
        self.assertEqual(self.page("window", testing="1", engine="nwjs")[1], [page, picture])
        put(self.tmp / "home", {"game-transfer-picture.png": b"more in it"})
        self.assertEqual(self.page("window", testing="1", engine="nwjs")[1], [page])
        self.assertEqual((self.tmp / "home/game-transfer-picture.png").read_bytes(), b"more in it")

    def test_a_start_without_a_window(self):
        r, messages = self.page("noisy", testing="quiet")
        self.assertEqual(r["seen"], [["open", "b.html", {"show_in_taskbar": True, "width": 300}], ["open", "c.html"]])
        self.assertEqual((r["alerts"], r["answers"]), ([], [True, "Sakura", "", "denied", True]))
        self.assertEqual(messages, ["[game-transfer] message: " + m for m in
                                    ("Hello player", "Really?", "Your name?", "And yours?")])

    def test_other_starts_leave_the_game_alone(self):
        for testing in ("", "1"):  # also in test mode, where someone plays
            r, messages = self.page("noisy", testing=testing)
            self.assertEqual([s[0] for s in r["seen"]], [
                "tray", "setShowInTaskbar", "enterKioskMode", "toggleKioskMode", "isKioskMode", "open", "open",
                "notification", "hot key", "confirm", "prompt", "prompt"])
            self.assertEqual((r["seen"][5][2], r["alerts"], messages),
                             ({"show_in_taskbar": False, "width": 300}, ["Hello\nplayer"], []))


GAME = r"""
document.title = "Small game";
document.body.innerHTML = '<canvas id="c" width="816" height="624"></canvas>';
const g = document.getElementById("c").getContext("2d");
["#204060", "#fc0", "#4f8", "#f48", "#fff"].forEach((c, i) => { g.fillStyle = c; g.fillRect(i * 100, i * 90, 300, 200); });
function Utils() {}
Utils.RPGMAKER_VERSION = "1.8.0";
function Input() {}
Input.update = function () {};
function StorageManager() {}
StorageManager.fileDirectoryPath = () => require("path").join(require("path").dirname(process.mainModule.filename), "save/");
function SceneManager() {}
class Scene_Title { isStarted() { return true; } }
window.addEventListener("load", () => {
    const fs = require("fs"), folder = StorageManager.fileDirectoryPath();
    fs.mkdirSync(folder, {recursive: true});
    fs.writeFileSync(folder + "file1.rmmzsave_", "saved");
    fs.renameSync(folder + "file1.rmmzsave_", folder + "file1.rmmzsave");
    fs.writeFileSync("note.txt", fs.readFileSync("data/System.json", "utf8"));
    SceneManager._scene = new Scene_Title();
});
"""


@unittest.skipUnless(RUNTIMES and Path(RUNTIMES, mv.APP).is_dir(), "no real NW.js named by $GAMETRANSFER_TEST_RUNTIMES")
class RealEngineTests(Case):
    def test_convert_and_start(self):
        """The whole way with the real NW.js: our scripts run first, saves leave the app, the picture isn't empty."""
        put(self.tmp / "data", {}).mkdir()
        (self.tmp / "data/runtimes").symlink_to(RUNTIMES)
        own = "\nrequire('fs').writeFileSync('started.txt', START);"  # by a start script of the game's own
        folder = mz_game(self.tmp / "game", title="ゲームが", **{
            "js/rmmz_core.js": GAME + own, "js/main.js": "", "js/start.js": "const START = 'first';",
            "package.json": {"main": "index.html", "inject_js_start": "js/start.js", "window": {"icon": "none.png"}},
            "index.html": '<body><script src="js/rmmz_core.js"></script>'})
        report = convert.convert(folder, self.tmp / "out", test="quiet")
        self.assertEqual({k: c["state"] for k, c in report["checks"].items()}, {"boot": "passed", "picture": "passed"},
                         report["checks"])
        self.assertEqual(sorted(p.rsplit("/", 1)[1] for p in report["checks"]["boot"]["saved"]),
                         ["file1.rmmzsave", "note.txt", "started.txt"])
        self.assertNotIn("not replaced: ", Path(report["checks"]["boot"]["console"]).read_text())  # by keepQuiet()
        subprocess.run(["/usr/bin/codesign", "--verify", "--deep", "--strict", report["app"]], check=True)


if __name__ == "__main__":
    unittest.main()
