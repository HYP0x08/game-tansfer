"""RPG Maker MV and MZ, and other games made with NW.js.

These games are web pages: scripts, data and media, shown by NW.js (Chromium with Node.js). The Windows files of NW.js
are replaced by its official Apple Silicon build; the game's own files stay as they are. Two small scripts of ours are
put next to them (rpgmaker_mv_page.js, rpgmaker_mv_files.js): they send the saves to the save folder, because the app is
signed and must not change. docs/rpgmaker-mv-mz.md has the details, the evidence and the pitfalls.
"""
import json
import os
import platform
import plistlib
import posixpath
import re
import shlex
import subprocess
import sys
import tempfile
import unicodedata
from dataclasses import replace
from pathlib import Path

from .. import detect, filenames
from .. import saves as save_folders
from ..language import remember, translate
from ..macapp import clone
from ..model import BootSpec, Game, Need, PictureSpec, RunSpec, SaveSpec, Source, ToolError
from ..paths import runtimes_dir
from ..pe import opened

ID, NAME, ALSO = "rpgmaker-mv", "RPG Maker MV/MZ", ("rpgmaker-mz", "nwjs")

VERSION = "0.123.0"  # Chromium 160, Node.js 26
URL = f"https://dl.nwjs.io/v{VERSION}/nwjs-v{VERSION}-osx-arm64.zip"
SHA256 = "ef8cd1a198f3278bb51ed849b18cfdb494cdbf6dbce4976706eee66c5874128e"  # as in SHASUMS256.txt next to it
SIZE = 184_800_586
MACOS = (13, 0)
APP = f"nwjs/{VERSION}/nwjs.app"  # its place in the runtimes cache
QUIET_APP = f"nwjs/{VERSION}/quiet.app"  # the same, without an icon in the Dock: for test starts that show nothing

# Browser duties in nwjs.app's Info.plist. With them every converted game would offer to open web pages, PDFs and
# pictures, and Finder would show NW.js's file types.
BROWSER_KEYS = ("CFBundleDocumentTypes", "CFBundleURLTypes", "UTExportedTypeDeclarations", "UTImportedTypeDeclarations",
                "NSUserActivityTypes", "ASWebAuthenticationSessionWebBrowserSupportCapabilities", "NSAppleScriptEnabled",
                "OSAScriptingDefinition", "NSBonjourServices", "LSHasLocalizedDisplayName", "LSFileQuarantineEnabled")

# Switches for every game. The mock keychain: all NW.js apps share the item "NWJS Safe Storage" in the user's keychain,
# and macOS asks when another app wants it. The others stop requests that Chromium makes to Google by itself.
SWITCHES = ["--autoplay-policy=no-user-gesture-required", "--use-mock-keychain", "--no-first-run",
            "--disable-background-networking", "--disable-component-update",
            "--disable-features=AimServerRequestOnStartupEnabled,DnsOverHttpsUpgrade,MediaRouter,PreconnectToSearch,"
            "SearchEnginePreconnect2"]
# Of the game's own switches only these are kept: the others tune the graphics of old Windows versions or name folders.
KEPT_SWITCHES = re.compile(r"--(mixed-context|enable-node-worker|force-color-profile|js-flags|disable-raf-throttling|"
                           r"disable-background-timer-throttling|disable-renderer-backgrounding|enable-features=NW)")
TEST_SWITCHES = ["--no-sandbox", "--disable-raf-throttling", "--disable-backgrounding-occluded-windows",
                 "--disable-renderer-backgrounding"]
MUTE_SWITCHES = ["--mute-audio", "--disable-audio-output"]  # the second one: no sound device is opened at all
# A test start that shows nothing: Chromium's headless mode. Its windows never get on the screen, while the game takes
# itself for visible and in front.
HEADLESS = ["--headless", "--screen-info={1920x1080}"]

# The Windows files of NW.js 0.12 to 0.123, which are next to the game's own files. Two more have names that a game may
# use as well: credits.html, and the folder "locales" with its own language files.
RUNTIME_FILES = {"debug.log", "icudtl.dat", "nacl_irt_x86_64.nexe", "natives_blob.bin",
                 "nw.pak", "nw_100_percent.pak", "nw_200_percent.pak", "pnacl", "resources.pak", "snapshot_blob.bin",
                 "swiftshader", "v8_context_snapshot.bin", "vk_swiftshader_icd.json"}
RUNTIME_TYPES = {".exe", ".dll"}
LANGUAGE_FILES = (".pak", ".pak.info")
CREDITS = re.compile(r"<title>Credits</title>.*print-link", re.DOTALL)
RUNTIME_SIGNS = ("nw.dll", "nw.exe", "nw.pak", "nw_100_percent.pak")
PROGRAM_SIGNS = ("nw_elf.dll", "ffmpegsumo.dll")  # DLLs of its program, whatever that is called: from 0.13 on, before
HELPERS = {"nwjc", "notification_helper", "chromedriver", "payload", "crashpad_handler"}
JUNK = {".ds_store", "thumbs.db", "desktop.ini", "__macosx", ".git", ".svn", ".vscode", ".idea"}

CORES = (("js/rpg_core.js", "rpgmaker-mv", "RPG Maker MV"), ("js/rmmz_core.js", "rpgmaker-mz", "RPG Maker MZ"))
PLAYED = ()  # the engines above of which a real game was converted and played here; the others are "experimental"
OURS = "game-transfer"  # the folder with our scripts, and our entry in package.json
# The scripts of the engine and those that start it
MAIN_SCRIPT = re.compile(r"js/((rpg|rmmz)_[^/]*|main|plugins)\.js", re.I)
# The engine's own saves, also those it keeps while it writes new ones. All others are a plugin's.
ENGINE_SAVE = re.compile(r"(global|config|file\d+)\.(rpgsave|rmmzsave)(\.bak|_)?")
# The first versions of MV made the save folder's path of the page's address, without its "www"
SAVES_BESIDE_WWW = re.compile(r"localFileDirectoryPath\s*=\s*function[^}]*location\.pathname")
LOST = "This game's saves can't be reached. Saving and loading won't work until the folder is there again. If it is on " \
       "another disk, connect that disk and start the game again."


# ---- recognising -----------------------------------------------------------------------------------------------------
def inspect(source):
    for root in _roots(source.folder):
        manifest = _package(root)
        page, options = _page(root, manifest)
        if not page:
            continue
        # A launcher or a script of the game's own may come first and lie elsewhere: that doesn't make it another engine
        web, core = next(((web, core) for web in (posixpath.dirname(page), "www", "") for core in CORES
                          if _has(root / web, core[0])), (posixpath.dirname(page), None))
        system = _json(root / web / "data" / "System.json")
        system = system if isinstance(system, dict) else {}
        lost = _lost_script(root, page, web)
        if not (core or lost) and not (manifest and _nwjs_folder(root)):
            continue
        game = _game(source, root, manifest, page, web, core, system)
        game.facts["options"] = options
        if lost:
            game.problems.append(_incomplete(lost))
        return game
    return _around_the_game(source) if _sign(source.folder) else None


def _roots(folder):
    """Folders that may be the game's: the one above when someone chose "www", the chosen one, package.nw in it."""
    if folder.name.lower() == "www" and (folder.parent / "package.json").is_file():
        yield folder.parent
    yield folder
    if (folder / "package.nw").is_dir():
        yield folder / "package.nw"


def _has(folder, name):
    return (folder / name).is_file()


def _sign(folder):
    """A file by which NW.js itself is recognised in this folder, or None."""
    return next((name for name in RUNTIME_SIGNS if _has(folder, name)), None)


def _nwjs_folder(root):
    """Where the Windows version of NW.js is, and so the game's program: among its files or around them, or None."""
    return next((folder for folder in (root, root.parent) if _sign(folder)), None)


def _lost_script(root, page, web):
    """A script of RPG Maker that the page or js/main.js wants and that isn't there, or None. Other games have a
    js/main.js as well, and may do without it."""
    html = re.sub(r"<!--.*?-->", "", _text(root / page, 1 << 18), flags=re.DOTALL)
    wanted = re.findall(r"""<script\b[^>]*\ssrc\s*=\s*["']?(js/(?:rpg_core|rmmz_core|main)\.js)\b""", html, re.I)
    if re.search(r"<base\b", html, re.I):  # its scripts are somewhere else
        wanted = []
    if not (_has(root / web, "data/System.json") or _package(root).get("name") == "rmmz-game"):
        wanted = [name for name in wanted if name != "js/main.js"]
    wanted = [posixpath.join(posixpath.dirname(page), name) for name in wanted]
    code = _text(root / web / "js/main.js", 1 << 18)
    wanted += [posixpath.join(web, name) for name in re.findall(r"""["'](js/rmmz_core\.js)["']""", code)]
    return next((name for name in wanted if not _has(root, name)), None)


def _incomplete(name):
    return f"The game can't start without its file {name}, which is missing. This copy is incomplete: copy or unpack " \
           "the whole game again."


def _around_the_game(source):
    """NW.js's files without a page. They may lie around the game (package.nw, unpacked, has any name) or beside one of
    another engine, as its launcher. Only when there is no other game here, something is missing."""
    others = [backend for backend in detect.engines.backends() if backend.__name__ != __name__]
    if any(backend.inspect(source) for backend in others):
        return None
    inner = detect._inner(source.folder)[0]
    games = [game for _source, game, backend in inner if backend not in others]
    if len(inner) > 1 and games and source.is_file:  # when a folder was chosen, detect says so
        names = detect.some([str(place.folder.relative_to(source.folder)) for place, *_more in inner], 5)
        games[0].problems = [f"This folder has more than one game: {names}. Choose one of them."]
    if games and (len(inner) == 1 or source.is_file):
        return games[0]
    return None if inner else _without_a_page(source)


def _without_a_page(source):
    """NW.js without the game's first page: a Game whose problem says where that is, or None."""
    folder, manifest = source.folder, _package(source.folder)
    page = _main(manifest)[0]
    page = None if page and page.startswith("..") else page  # nothing around the game is any of our business
    start = page or "www/index.html"
    game = _game(source, folder, manifest, start, posixpath.dirname(start), None, {})
    game.facts["options"], game.evidence = "", [f"it has {_sign(folder)}"]
    closed = game.exe and detect._closed(game.exe, detect._program(game.exe))
    packed = folder / "package.nw"
    if packed.is_file() and "package.json" in detect._zipped(packed):
        problem = "The game's files are packed in package.nw, which is a .zip file with another name. In Finder, " \
                  "change its name to package.zip and confirm the change. Then open it with a double click. That " \
                  "makes a folder called package. Choose that folder here."
    elif packed.is_file():
        problem = "The game's files are in package.nw, and this file is damaged. Copy or download the game again."
    elif game.exe and "package.json" in detect._zipped(game.exe):
        line = _unpacking(game.exe, folder / "package")
        problem = f"The game's files are packed inside {game.exe.name}. The Mac's Terminal app can take them out: " \
                  "open it, paste the line that follows and press Return. That makes a folder called package. Choose " \
                  f"that folder here. The line: {line}"
    elif closed:
        problem = closed[2]
    elif page:
        problem = _incomplete(page)
    else:
        return None  # NW.js alone is no game: it may lie beside one. detect.SIGNS has a text for it
    game.problems = [problem]
    return game


def _unpacking(program, folder):
    """A line for Terminal that unpacks the .zip file behind a program. ditto can't read such a file, and unzip stops at
    the first name with a letter like 主 or é. tar can do it, unless names are in the code page of a country. Python
    makes other letters of those, which filenames.py puts right."""
    def in_a_code_page(name):
        try:
            name.encode("cp437").decode("utf-8")  # zipfile takes every name for cp437 that isn't marked as UTF-8
        except ValueError as exc:
            return isinstance(exc, UnicodeDecodeError)
    program, folder = str(program), str(folder)
    if any(map(in_a_code_page, detect._zipped(program))):
        commands = [[sys.executable or "/usr/bin/python3", "-I", "-m", "zipfile", "-e", program, folder]]
    else:
        commands = [["mkdir", "-p", folder], ["/usr/bin/tar", "-xf", program, "-C", folder]]
    return " && ".join(map(shlex.join, commands))


def _json(path):
    """A JSON file's content, or None. Windows editors leave a byte order mark, people comments and a last comma."""
    try:
        text = path.read_bytes().decode("utf-8-sig")
    except (OSError, ValueError):
        return None
    for unwanted in (None, r"//[^\n]*|/\*.*?\*/", r",(?=\s*[}\]])"):
        if unwanted:  # but not in the texts
            text = re.sub(r'("(?:[^"\\]|\\.)*")|' + unwanted, lambda found: found[1] or "", text, flags=re.DOTALL)
        try:
            return json.loads(text)
        except ValueError:
            continue
    return None


def _package(root):
    """The game's package.json, or {}. Copies for web browsers have it in "www", where its paths start."""
    for place in (root, root / "www"):
        found = _json(place / "package.json")
        if isinstance(found, dict):
            return found if place == root else {k: v for k, v in found.items() if k != "main"}
    return {}


def _page(root, manifest):
    """(the game's first page relative to root, what the game puts behind it): ("www/index.html", "?mode=1")."""
    for name, options in (_main(manifest), ("www/index.html", ""), ("index.html", "")):
        if name and not name.startswith("..") and (root / name).is_file():
            return name, options
    return None, ""


def _main(manifest):
    """What package.json names as the first page, in two parts as above; (None, "") for none or one on the internet."""
    main = manifest.get("main")
    if not isinstance(main, str) or not main or "://" in main:
        return None, ""
    path, options = re.match(r"([^?#]*)(.*)", main, re.DOTALL).groups()
    return posixpath.normpath(path.replace("\\", "/").lstrip("/")), options


def _game(source, root, manifest, page, web, core, system):
    """page: the first one; web: the folder with the game itself. Both are relative to root."""
    window = manifest.get("window") if isinstance(manifest.get("window"), dict) else {}
    texts = [system.get("gameTitle"), window.get("title"), manifest.get("product_string")]
    title = next((t.strip() for t in texts if isinstance(t, str) and t.strip()), None)
    exe = _program(source, root)
    file, engine, name = core or (None, "nwjs", "NW.js")
    version = None
    if file:
        code = _text(root / web / file, 1 << 22)
        found = re.search(r"RPGMAKER_VERSION\s*=\s*[\"']([\d.]+)", code)
        version = found.group(1) if found else None
    if not title:  # the folder with everything, not "package"
        title = exe.stem if exe and not detect.generic(exe.stem) else (_nwjs_folder(root) or root).name
    game = Game(engine=engine, engine_name=name, title=title, folder=root,
                engine_version=version, exe=exe, support="supported" if engine in PLAYED else "experimental",
                evidence=[f"it has {posixpath.join(web, file)}" if file else f"package.json starts {page} with NW.js"])
    game.facts = {"page": page, "web": web, "window": [window.get("width"), window.get("height")],
                  "encrypted": bool(system.get("hasEncryptedImages") or system.get("hasEncryptedAudio")),
                  "runtime_here": bool(_sign(root)),
                  "windows_switches": manifest.get("chromium-args"),
                  **filenames.look(root, lambda: _texts(root / web))}
    whole, game.facts["compiled"] = _compiled(root, page, web)
    if whole:
        game.problems.append("The game's program code was compiled for one exact Windows version of NW.js. No Mac version "
                             "can run it.")
    return game


def _compiled(root, page, web):
    """Scripts that load program code for one exact NW.js: (those without which there is no game, others)."""
    scripts = [Path(top, name) for top, _folders, names in os.walk(root / web / "js") for name in names
               if name.lower().endswith(".js")]
    found = [path.relative_to(root).as_posix() for path in [root / page, *sorted(scripts)]
             if "evalNWBin" in _text(path, 1 << 24)]
    used, plugins = _plugins_used(root / web), posixpath.join(web, "js/plugins/")
    whole = [name for name in found if name == page or MAIN_SCRIPT.fullmatch(posixpath.relpath(name, web or "."))]
    return whole, [name for name in found if name not in whole and (
        used is None or not name.startswith(plugins) or _same(name[len(plugins):-3]) in used)]


def _same(name):
    """A name as macOS compares it."""
    return unicodedata.normalize("NFC", name).lower()


def _plugins_used(web):
    """The names of the plugins that are switched on in js/plugins.js: "var $plugins = [{...}, ...];". The engine loads
    no others. None when the list can't be read."""
    text = _text(web / "js/plugins.js", 1 << 24)
    try:
        entries = json.loads(text[text.index("["):text.rindex("]") + 1])
        return {_same(entry["name"]) for entry in entries if entry["status"]}
    except (ValueError, KeyError, TypeError):  # somebody has written it by hand
        return None


def _texts(web):
    """The texts in the game's data, settings and scripts that have more than a to z. The names of its files are among
    them. (Plugins keep texts with quotes in texts with quotes: "[\\"...\\"]".)"""
    for top, _folders, names in os.walk(web):
        for name in names:
            if name.lower().endswith((".json", ".js", ".html", ".css")):
                try:
                    data = Path(top, name).read_bytes()
                except OSError:  # it is missed by the game, not here
                    continue
                for quote in (b'"', b"'") if not name.lower().endswith(".json") else (b'"',):
                    for text in data.split(quote):
                        if not text.isascii() and len(text) < 500:
                            yield text.rstrip(b"\\").decode("utf-8", "ignore")


def _program(source, root):
    """The game's own program, from which the app may get its name and icon. A launcher or a program for the settings
    may lie beside it, and may be the chosen one."""
    def order(exe):
        return not _is_nwjs(exe), not os.path.samefile(exe, source.path), exe.name.lower() != "game.exe"
    programs = Source(_nwjs_folder(root) or (root if root == source.folder.parent else source.folder)).programs()
    return min((p for p in programs if p.stem.lower() not in HELPERS), key=order, default=None)


def _is_nwjs(exe):
    program = opened(exe)
    if not program:
        return False
    with program:
        return not program.imports().isdisjoint(PROGRAM_SIGNS)


def _text(path, limit):
    try:
        with open(path, "rb") as f:
            return f.read(limit).decode("utf-8", "replace")
    except OSError:
        return ""


# ---- the checklist ---------------------------------------------------------------------------------------------------
def needs(game, config):
    out = []
    here = platform.mac_ver()[0]
    if here and tuple(int(n) for n in (here.split(".") + ["0"])[:2]) < MACOS:
        out.append(Need("macos", "macOS", "engine", "unsupported",
                        f"The Mac version of NW.js {VERSION} needs macOS {MACOS[0]} or newer; this Mac has {here}."))
    ready = (runtimes_dir() / APP).is_dir()
    out.append(Need("nwjs", f"NW.js {VERSION} for Mac", "engine", "ready",
                    "The Mac version of the game's engine is ready." if ready else
                    f"The Mac version of the game's engine will be downloaded once ({SIZE / 1e6:.0f} MB).",
                    version_needed=VERSION))
    windows_only = _windows_only(game)
    steam = [f for f in windows_only if re.search(r"greenworks|steam", f, re.I)]
    others = [f for f in windows_only if f not in steam]
    if steam:
        out.append(Need("steam", "Steam", "plugin", "warning",
                        "The game uses Steam through a Windows file. Achievements and other Steam features won't work on "
                        "the Mac.", files=steam[:20]))
    if others:
        out.append(Need("native", "Windows add-ons", "plugin", "warning",
                        "The game brings a program file that only works on Windows. What it is for won't work on the Mac."
                        if len(others) == 1 else f"The game brings {len(others)} program files that only work on Windows. "
                        "What they are for won't work on the Mac.", files=others[:20]))
    if game.facts["compiled"]:
        out.append(Need("compiled", "Compiled program code", "plugin", "warning",
                        "A plugin's program code was compiled for one exact Windows version of NW.js. What it is for "
                        "won't work on the Mac, and the game may stop there.", files=game.facts["compiled"][:20]))
    skipped = _mp4_only(game)
    if skipped:
        out.append(Need("aac", "MP4 files", "plugin", "warning",
                        "The game has MP4 videos or sounds. Most of these have AAC sound, which NW.js can't play: they "
                        "will be skipped.", files=skipped[:20]))
    return out + filenames.need(game.facts)


def _mp4_only(game):
    """MP4 files without a copy in another format beside them. NW.js can't play AAC sound (nor can the one for Windows,
    unless the game brings another ffmpeg.dll). RPG Maker itself uses .webm and .ogg, but plugins may not."""
    found = []
    for top, _folders, names in os.walk(game.folder / game.facts["web"]):
        others = {n.rsplit(".", 1)[0].lower() for n in names if re.search(r"\.(webm|ogg|rpgmvo|ogg_|mp3|wav)$", n, re.I)}
        for name in names:
            stem, _dot, kind = name.lower().rpartition(".")
            if kind in ("mp4", "m4v", "m4a", "aac") and stem not in others:
                found.append((Path(top) / name).relative_to(game.folder).as_posix())
    return sorted(found)


def _windows_only(game):
    """Windows programs and add-ons among the game's own files (not NW.js's), relative to its folder."""
    found = []
    for top, folders, names in os.walk(game.folder):
        inside = Path(top) != game.folder
        folders[:] = [f for f in folders if inside or f.lower() not in RUNTIME_FILES]
        for name in names:
            if name.lower().endswith((".node", ".dll", ".exe")) and (inside or name.lower().endswith(".node")
                                                                     or not game.facts.get("runtime_here")):
                found.append((Path(top) / name).relative_to(game.folder).as_posix())
    return sorted(f for f in found if not game.exe or game.folder / f != game.exe)


# ---- the runtime -----------------------------------------------------------------------------------------------------
def prepare(game, ctx):
    """NW.js in the cache; returns the path of nwjs.app. Another conversion may be doing the same at the same time, so
    everything is made in a folder of its own and gets its place when it is finished."""
    for name, make in ((APP, _nwjs_app), (QUIET_APP, _quiet_app)):
        app = ctx.runtimes / name
        if app.is_dir():
            continue
        app.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix=".unpack-", dir=app.parent) as folder:
            made = make(Path(folder), ctx)
            try:
                made.rename(app)
            except OSError:
                if not app.is_dir():  # otherwise the other one was faster
                    raise
    return ctx.runtimes / APP


def _nwjs_app(folder, ctx):
    name = URL.rsplit("/", 1)[1]
    shared, archive = ctx.runtimes / "nwjs" / name, folder / name
    while not archive.exists():
        # Under the same name every time, so that a download that was broken off goes on where it stopped. Then it gets
        # a place of its own, where no other conversion deletes it.
        ctx.download(URL, shared, SHA256, "Downloading NW.js for Mac")
        try:
            shared.rename(archive)
        except FileNotFoundError:  # the other one has just taken it
            pass
    ctx.stage("Unpacking NW.js", 0.95)
    done = subprocess.run(["/usr/bin/ditto", "-x", "-k", str(archive), str(folder)], capture_output=True, text=True)
    app = folder / f"nwjs-v{VERSION}-osx-arm64/nwjs.app"
    if done.returncode or not (app / "Contents/MacOS/nwjs").is_file():
        raise ToolError("NW.js could not be unpacked. Is the disk full?", done.stderr[-2000:])
    _write_info(app, {k: v for k, v in _info(app).items() if k not in BROWSER_KEYS})
    # This one is started, too (`run`, `boot`). macOS's mark for downloads could keep it from that.
    subprocess.run(["/usr/bin/xattr", "-crs", str(app)], capture_output=True)
    return app


def _quiet_app(folder, ctx):
    """Whether a program gets an icon in the Dock is decided by the .app whose path was started. So this is one with an
    Info.plist and a link to nwjs.app's program. A copy would be a new program of 400 MB, which macOS would have to
    check at its first start, and it shows a window when that takes long."""
    app = folder / "quiet.app"
    (app / "Contents/MacOS").mkdir(parents=True)
    (app / "Contents/MacOS/nwjs").symlink_to("../../../nwjs.app/Contents/MacOS/nwjs")
    _write_info(app, dict(_info(ctx.runtimes / APP), LSBackgroundOnly=True))
    return app


def _info(app):
    with open(app / "Contents/Info.plist", "rb") as f:
        return plistlib.load(f)


def _write_info(app, info):
    (app / "Contents/Info.plist").write_bytes(plistlib.dumps(info))


# ---- building --------------------------------------------------------------------------------------------------------
def build(game, runtime, app, ctx):
    app.start_from(runtime)
    target = app.resources / "app.nw"
    files = _own_files(game)
    for i, (src, name) in enumerate(files):
        ctx.stage("Copying the game", i / len(files))
        app.copy(src, target / name)
    filenames.put_right(target, game.facts)
    app.write(target / "package.json", _manifest(game, _profile(game), save_folders.default_folder(game)))
    for name, script in _scripts():
        app.write(target / OURS / name, script)
    for name in _icons(game):
        app.icon(name)


def _own_files(game):
    """[(path, path relative to the game's folder)] of the game's own files and folders: everything but the Windows
    files of NW.js, the saves and package.json. The folder with the page is taken apart, because the saves are in it."""
    web = game.facts["web"]
    out = []

    def add(folder, prefix):
        for path in sorted(folder.iterdir()):
            name, low = prefix + path.name, path.name.lower()
            if low in JUNK or low.startswith("._") or low == "save" and path.is_dir():
                continue
            if not prefix and low in ("package.json", OURS):
                continue
            if game.facts["runtime_here"] and _is_nwjs_file(path, prefix):
                continue
            if web == name or web.startswith(name + "/") or name.lower() == "locales" and path.is_dir():
                add(path, name + "/")
            else:
                out.append((path, name))
    add(game.folder, "")
    return out


def _is_nwjs_file(path, prefix):
    """prefix: "" for what lies beside Game.exe, "locales/" for what is in that folder."""
    low = path.name.lower()
    if prefix.lower() == "locales/":
        return low.endswith(LANGUAGE_FILES)
    if low == "credits.html":
        return bool(CREDITS.search(_text(path, 1 << 16)))
    return not prefix and (low in RUNTIME_FILES or path.suffix.lower() in RUNTIME_TYPES)


def _scripts():
    here = Path(__file__).parent
    return [(name, (here / f"rpgmaker_mv_{name}").read_text(encoding="utf-8")) for name in ("page.js", "files.js")]


def _profile(game):
    """NW.js keeps its browser data (settings, localStorage) in ~/Library/Application Support/<"name" in package.json>,
    and lets only one game with the same name run. RPG Maker games write save files; for other games the browser data
    may be all the saves they have, so it is put into the save folder."""
    folder = save_folders.default_folder(game).split("/Application Support/", 1)[1]
    return folder + "/Browser data" if game.engine == "nwjs" else folder.replace("/Saves/", "/Profiles/", 1)


def _manifest(game, profile, saves, **more):
    """package.json for the current NW.js, made from the game's own. The entry "game-transfer" is for our scripts."""
    out = dict(_package(game.folder))
    window = dict(out["window"]) if isinstance(out.get("window"), dict) else {}
    window["title"] = game.title
    window.setdefault("width", 816)
    window.setdefault("height", 624)
    if not isinstance(window.get("icon"), str) or not (game.folder / window["icon"]).is_file():
        window.pop("icon", None)  # today's NW.js may not start then
    switches = [s for s in str(out.get("chromium-args") or "").split() if KEPT_SWITCHES.match(s)]
    for key in ("product_string", "single-instance", "crash_report_url", "chromium-args"):
        out.pop(key, None)
    out.update({"name": profile, "main": game.facts["page"] + game.facts["options"], "window": window,
                "inject_js_start": f"{OURS}/page.js", "chromium-args": " ".join(SWITCHES + switches),
                OURS: dict(more, engine=game.engine, saves=saves, web=game.facts["web"], lost=translate(LOST),
                           start=out.get("inject_js_start"))})
    return json.dumps(out, ensure_ascii=False, indent=2) + "\n"


def _icons(game):
    window = _package(game.folder).get("window")
    named = window.get("icon") if isinstance(window, dict) else None
    names = [named] if isinstance(named, str) and named else []
    names.append(posixpath.join(game.facts["web"], "icon/icon.png"))
    return [game.folder / name for name in names if (game.folder / name).is_file()]


# ---- saves, test start, playing --------------------------------------------------------------------------------------
def saves(game):
    """In www/save, or in "save" beside www: there the first versions of MV keep them, and also newer ones that were
    packed into one program. The other folder often has what the author's own tests left. The engine's saves belong
    together, because global.rpgsave lists the others, so they come from one folder. Those of plugins come from both."""
    web = game.facts["web"]
    places = {name: _save_files(game.folder / name) for name in dict.fromkeys((posixpath.join(web, "save"), "save"))}
    taken, *others = sorted(places, key=lambda name: _last_saved(places[name]), reverse=True)
    old = others and SAVES_BESIDE_WWW.search(_text(game.folder / web / "js/rpg_managers.js", 1 << 22))
    if old and taken != "save":
        taken, others = "save", [taken]
    seed, notes = dict(places[taken]), []
    for other in others:
        seed.update((name, path) for name, path in places[other].items()
                    if name not in seed and not ENGINE_SAVE.fullmatch(name))
        if _last_saved(places[other]) and old:
            notes.append(f"The saves in {other} weren't taken: this game's version of RPG Maker keeps its saves in "
                         f"{taken}, so they are probably the author's. If they are yours, import the folder {other}.")
        elif _last_saved(places[other]):
            notes.append(f"This game has saves in two folders. Those in {taken} were saved last, so the ones in "
                         f"{other} weren't taken. If those are yours, import the folder {other}.")
    inner = [f"{name}/{folder}" for name in places for folder in _folders_with_files(game.folder / name)]
    remember(*places, *inner)
    if inner:
        notes.append(f"The game's save folder has other folders in it, which weren't copied: {', '.join(inner[:5])}.")
        if len(inner) > 5:
            notes.append(f"Not named here: {len(inner) - 5} more.")
        notes.append("If your saves are in there, copy these folders into the save folder of the Mac app yourself.")
    windows = taken.replace("/", "\\") + " in the game's folder"
    if game.engine == "nwjs":
        windows = "%LOCALAPPDATA% or the game's folder"
        notes.insert(0, "This game may keep its saves in its browser data. The save folder has all of it, so it holds "
                        "more than saves.")
    return SaveSpec(save_folders.default_folder(game), seed=list(seed.values()), windows=windows,
                    note=" ".join(notes) or None)


def _save_files(folder):
    """{name in small letters: path} of the files in a save folder"""
    return {path.name.lower(): path for path in (sorted(folder.iterdir()) if folder.is_dir() else [])
            if path.is_file() and path.name.lower() not in JUNK and not path.name.startswith(".")}


def _last_saved(files):
    """When the engine wrote the last one of its own saves among these files; 0 when it has none there."""
    return max((path.stat().st_mtime for name, path in files.items() if ENGINE_SAVE.fullmatch(name)), default=0)


def _folders_with_files(folder):
    return [inner.name for inner in (sorted(folder.iterdir()) if folder.is_dir() else [])
            if inner.name.lower() not in JUNK and any(_save_files(Path(place)) for place, *_more in os.walk(inner))]


def boot(game):
    markers = [("page", r"\[game-transfer\] page ", "its first page was opened")]
    if game.engine != "nwjs":
        markers = [("scene", r"\[game-transfer\] scene (?!Scene_Boot\b)", "it reached its first screen")]
    spec = BootSpec(args=list(TEST_SWITCHES), env={"GAME_TRANSFER_TEST": "1"}, markers=markers,
                    failures=[(r"\[game-transfer\] error ", "it stopped with an error message")],
                    picture=PictureSpec(files="game-transfer-picture.png"), mute_args=list(MUTE_SWITCHES))
    spec.quiet = _quiet(game, spec)
    return spec


def _quiet(game, spec):
    """The same start in Chromium's headless mode, with the NW.js in the cache. None for games that could get an icon in
    the Dock or come to the front all the same, because NW.js does what they ask for before our script runs."""
    window = _package(game.folder).get("window")
    window = window if isinstance(window, dict) else {}
    if game.facts["page"].lower().endswith(".js") or window.get("kiosk") or window.get("show_in_taskbar") is False:
        return None
    # The last one is where NW.js keeps its data anyway (from the home folder, in which it is started). Without this
    # switch the headless mode asks for the game's name before package.json was read, and crashes.
    args = ["{app}/Contents/Resources/app.nw", *spec.args, *HEADLESS,
            f"--user-data-dir=Library/Application Support/{_profile(game)}"]
    return replace(spec, args=args, env={"GAME_TRANSFER_TEST": "quiet"}, engine=QUIET_APP)


def run(game, runtime, saves_folder, work):
    """A folder with links to the game's files and our package.json: nothing is written to the game, and nothing copied
    unless its files need other names."""
    work = Path(work)
    for src, name in _own_files(game):
        (work / name).parent.mkdir(parents=True, exist_ok=True)
        (clone if filenames.wrong(game.facts) else os.symlink)(src, work / name)
    filenames.put_right(work, game.facts)
    (work / OURS).mkdir()
    for name, script in _scripts():
        (work / OURS / name).write_text(script, encoding="utf-8")
    (work / "package.json").write_text(_manifest(game, _profile(game), str(saves_folder), original=str(game.folder)),
                                       encoding="utf-8")
    return RunSpec([str(Path(runtime) / "Contents/MacOS/nwjs"), str(work)])
