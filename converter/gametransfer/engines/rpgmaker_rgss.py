"""RPG Maker XP, VX and VX Ace.

These games are Ruby scripts, data and media for RGSS, RPG Maker's own Windows library (RGSS1, 2 and 3). mkxp-z, a free
reimplementation, plays them on the Mac. The game's files stay as they are, encrypted archives included: mkxp-z opens
those itself. Four small scripts of ours run before the game's: rpgmaker_rgss_compat.rb stands in for some Windows
functions, rpgmaker_rgss_oldruby.rb for the Ruby that the game was written for, rpgmaker_rgss_saves.rb sends everything
the game writes to the save folder, and rpgmaker_rgss_test.rb reports to the test start. docs/rpgmaker-xp-vx-ace.md has
the details, the evidence and the pitfalls.
"""
import json
import os
import re
import shutil
import struct
import subprocess
import zlib
from dataclasses import replace
from functools import lru_cache
from pathlib import Path

from .. import filenames, paths
from .. import saves as save_folders
from ..language import translate
from ..macapp import clone
from ..model import Action, BootSpec, Game, Need, PictureSpec, RunSpec, SaveSpec, ToolError
from ..paths import data_dir, runtimes_dir, shown

ID, NAME, ALSO = "rpgmaker-xp", "RPG Maker XP/VX/VX Ace", ("rpgmaker-vx", "rpgmaker-ace")

VERSION = "2.4.2-a8f9d9e-gt3"  # made by scripts/build_mkxpz.sh, which has the same line
PROGRAM = "bundle_mkxp-z"

# RGSS version: (engine, name, ending of its data files, ending of its encrypted archive)
KINDS = {1: ("rpgmaker-xp", "RPG Maker XP", ".rxdata", ".rgssad"),
         2: ("rpgmaker-vx", "RPG Maker VX", ".rvdata", ".rgss2a"),
         3: ("rpgmaker-ace", "RPG Maker VX Ace", ".rvdata2", ".rgss3a")}

OURS = "game-transfer"  # the folder with our scripts, in the app's Resources
SHIPPED = ("ruby_classic_wrap.rb", "mkxp_wrap.rb", "win32_wrap.rb")  # mkxp-z's own scripts for old games
SCRIPTS = ("compat.rb", "oldruby.rb", "saves.rb", "test.rb")
INSTRUMENTS = "/System/Library/Components/CoreAudio.component/Contents/Resources/gs_instruments.dls"

# Not needed in an app: notes of Finder and Windows, and RPG Maker's library
USELESS = re.compile(r"\.ds_store|thumbs\.db|desktop\.ini|\._.*|rgss\d+\w*\.dll", re.I)
FONTS = (".ttf", ".otf", ".ttc")
SAVE_NAME = re.compile(r".*(save|セーブ|存档|存檔).*\.(rxdata|rvdata2?|sav|save|dat)", re.I)

# Ruby's names for the code pages of Windows' languages
COUNTRIES = {"cp932": "Windows-31J", "gbk": "GBK", "cp950": "CP950", "cp949": "CP949", "cp874": "Windows-874",
             **{f"cp125{n}": f"Windows-125{n}" for n in range(9)}}

# Settings that a game made for mkxp-z may bring in its own mkxp.json. Paths and the like are ours.
OWN_SETTINGS = {
    "defScreenW", "defScreenH", "fixedFramerate", "frameSkip", "syncToRefreshrate", "smoothScaling",
    "smoothScalingDown", "bitmapSmoothScaling", "bitmapSmoothScalingDown", "smoothScalingMipmaps", "bicubicSharpness",
    "xbrzScalingFactor", "enableHires", "textureScalingFactor", "framebufferScalingFactor", "atlasScalingFactor",
    "integerScalingActive", "integerScalingLastMile", "fixedAspectRatio", "winResizable", "solidFonts", "subImageFix",
    "enableBlitting",
    "maxTextureSize", "enableReset", "enableSettings", "midiChorus", "midiReverb", "SESourceCount", "BGMTrackCount",
    "fontSub", "fontScale", "fontKerning", "fontHinting", "fontHeightReporting", "fontOutlineCrop", "bindingNames",
    "useScriptNames"}


# ---- recognising -----------------------------------------------------------------------------------------------------
def inspect(source):
    listed = {p.name.lower(): p for p in source.files()}
    archives = [p for name, p in listed.items() if name.endswith(tuple(kind[3] for kind in KINDS.values()))]
    found = _settings(source, listed)
    if not found and not archives:
        return None
    ini, texts = found or (None, {})
    stem = ini.stem if ini else archives[0].stem
    archive = next((p for p in archives if p.stem.lower() == stem.lower()), archives[0] if archives else None)
    scripts = texts.get("scripts", "").replace("\\", "/").strip("/")
    library = re.search(r"RGSS(\d)\d\d(\w?)", texts.get("library", ""), re.I)
    version = next((v for v, kind in KINDS.items() if scripts.lower().endswith(kind[2])), None) or \
        (int(library.group(1)) if library and int(library.group(1)) in KINDS else None) or \
        next((v for v, kind in KINDS.items() if archive and archive.suffix.lower() == kind[3]), None)
    if version is None:
        return None
    engine, name, ending, _archive = KINDS[version]
    scripts = scripts or f"Data/Scripts{ending}"
    code = source.find(scripts)
    said = lru_cache(None)(lambda: _texts(code) if code else set())
    encoding = _encoding_of(_start_of(ini), said) if ini else None
    texts = dict(_sections(_read_ini(ini, encoding))).get("game", {}) if ini else {}
    programs = [p for p in source.programs() if p.stem.lower() == stem.lower()] or source.programs()
    exe = source.path if source.is_file and source.path.suffix.lower() == ".exe" else programs[0] if programs else None
    title = texts.get("title", "").strip() or None
    evidence = [f"{ini.name} says that it needs {texts['library']}"] if ini and texts.get("library") else []
    evidence += [f"it has {archive.name}"] if archive else [f"it has {scripts}"]
    game = Game(engine=engine, engine_name=name, title=title or source.folder.name, folder=source.folder,
                engine_version=library.group(0).upper() if library else None, exe=exe, support="experimental",
                evidence=evidence)
    game.facts = {"rgss": version, "name": stem, "ini": ini.name if ini else None, "scripts": scripts,
                  "ini_encoding": encoding,
                  "archive": archive.name if archive else None,
                  "rtp": [texts[key] for key in ("rtp", "rtp1", "rtp2", "rtp3") if texts.get(key)],
                  "for_mkxpz": "mkxp.json" in listed}
    game.facts.update(filenames.look(source.folder, said))
    game.facts["name"] = filenames.right_name(stem, game.facts)  # the engine looks for an archive with this name
    game.facts["encoding"] = COUNTRIES.get(encoding) or COUNTRIES.get(game.facts["code_page"])
    if code is None and not archive:
        game.problems.append(f"The game's scripts ({scripts}) are missing, and there is no encrypted archive that "
                             "could have them. Choose the complete game folder.")
    game.facts.update(_look_at_scripts(code) if code else {"scripts_read": False})
    return game


def _settings(source, listed):
    """(path, {key: text}) of the .ini file that belongs to the game: named like its program, usually Game.ini."""
    names = [p.stem.lower() for p in source.programs()] + ["game"]
    names += [Path(name).stem for name in listed if name.endswith(".ini")]
    for name in dict.fromkeys(names):
        path = listed.get(name + ".ini")
        texts = dict(_sections(_read_ini(path))).get("game", {}) if path else {}
        if re.search(r"RGSS\d", texts.get("library", ""), re.I) or \
                re.search(r"\.(rxdata|rvdata2?)$", texts.get("scripts", ""), re.I):
            return path, texts
    return None


def _read_ini(path, encoding=None):
    data = _start_of(path)
    return data.decode(encoding or _encoding_of(data), "replace")


def _start_of(path):
    try:
        with open(path, "rb") as f:
            return f.read(1 << 18)
    except OSError:
        return b""


def _sections(text):
    """[(section in lower case, {key in lower case: value})]. Like Windows, without quotes around a whole value."""
    out = [("", {})]
    for line in text.splitlines():
        line = line.strip()
        if line.startswith("["):
            out.append((line.strip("[]").strip().lower(), {}))
        elif "=" in line and not line.startswith((";", "#")):
            key, value = line.split("=", 1)
            out[-1][1].setdefault(key.strip().lower(), re.sub(r"""\A(["'])(.*)\1\Z""", r"\2", value.strip()))
    return out


def _encoding_of(data, said=set):
    """The encoding of an .ini file: UTF-8, or the code page of the language of its Windows, which nothing in the file
    names. said(): the texts in the game's data, which are in Unicode; none when they are encrypted."""
    for mark, encoding in ((b"\xef\xbb\xbf", "utf-8-sig"), (b"\xff\xfe", "utf-16"), (b"\xfe\xff", "utf-16")):
        if data.startswith(mark):
            return encoding
    values = [line.split(b"=", 1)[-1].strip() for line in data.splitlines() if not line.isascii()]
    if filenames.as_utf8(b" ".join(values)) is not None:
        return "utf-8"
    # The last letter of the library's name (RGSS104J) says for which language RPG Maker was made. Only the Korean one
    # is a proof: many Chinese games were made with the Japanese one, and others with the English one.
    if re.search(rb"RGSS\d+K", data, re.I):
        return "cp949"
    return (filenames.code_page_like(b"\n".join(values), said()) or filenames.likely_code_page(values) or
            filenames.european(values)[0] or "cp1252")


# ---- reading the scripts (only to look for what won't work) ----------------------------------------------------------
class NotReadable(Exception):
    pass


def marshal(data):
    """Read data that Ruby's Marshal wrote, as far as script files need it: arrays, numbers, texts. Texts come back as
    bytes. Nothing in the data is ever run; anything else in it raises NotReadable."""
    at, symbols, objects = 2, [], []

    def take(count):
        nonlocal at
        if count < 0 or at + count > len(data):
            raise NotReadable("it ends too early")
        at += count
        return data[at - count:at]

    def number():
        first = struct.unpack("b", take(1))[0]
        if first == 0:
            return 0
        if -5 < first < 5:
            raw = take(abs(first))
            return int.from_bytes(raw, "little") - (0 if first > 0 else 1 << 8 * -first)
        return first - 5 if first > 0 else first + 5

    def value(depth=0):
        kind = take(1)
        if depth > 20:
            raise NotReadable("too deep")
        if kind in b"0TF":
            return {b"0": None, b"T": True, b"F": False}[kind]
        if kind == b"i":
            return number()
        if kind == b":":
            symbols.append(take(number()))
            return symbols[-1]
        if kind == b";":
            return pick(symbols, number())
        if kind == b"@":
            return pick(objects, number())
        if kind == b'"':
            objects.append(take(number()))
            return objects[-1]
        if kind == b"I":  # a value with its encoding
            out = value(depth + 1)
            for _ in range(number()):
                value(depth + 1), value(depth + 1)
            return out
        if kind == b"l":  # a big number
            sign, raw = take(1), take(2 * number())
            objects.append(int.from_bytes(raw, "little") * (-1 if sign == b"-" else 1))
            return objects[-1]
        if kind == b"[":
            out = []
            objects.append(out)
            for _ in range(number()):
                out.append(value(depth + 1))
            return out
        raise NotReadable(f"unexpected {kind!r}")

    def pick(known, index):
        if not 0 <= index < len(known):
            raise NotReadable("a reference that leads nowhere")
        return known[index]
    if data[:2] != b"\x04\x08":
        raise NotReadable("not written by Ruby's Marshal")
    return value()


def read_scripts(path):
    """[(name, source code)] of a Scripts file."""
    out = []
    entries = marshal(Path(path).read_bytes())
    for entry in entries if isinstance(entries, list) else []:
        if isinstance(entry, list) and len(entry) >= 3 and isinstance(entry[1], bytes) and isinstance(entry[2], bytes):
            try:
                code = zlib.decompressobj().decompress(entry[2], 1 << 23)
            except zlib.error:
                continue
            out.append((entry[1].decode("utf-8", "replace"), code.decode("utf-8", "replace")))
    return out


TEXT = re.compile(rb'"([\x06-\x7f])')  # how Ruby's Marshal writes a text of up to 122 bytes: its length, plus 5


def _texts(code):
    """The texts in the game's data and scripts that have more than a to z. The names of its files are among them.
    code: the path of its scripts"""
    out = set()
    for path in _listing(code.parent):
        if path.suffix.lower() == code.suffix.lower() and path.is_file():
            try:
                data = path.read_bytes()
            except OSError:
                continue
            for found in TEXT.finditer(data):
                text = data[found.end():found.end() + found[1][0] - 5]
                if not text.isascii():
                    out.add(text.decode("utf-8", "ignore"))
    try:
        for _name, text in read_scripts(code):
            out.update(re.findall(r"""["']([^"'\n]*[^\x00-\x7f][^"'\n]*)["']""", text))
    except (NotReadable, OSError, RecursionError):
        pass
    return out


CALL = re.compile(r"""Win32API\s*\.\s*new\s*\(?\s*(["'])([^"'\n]+)\1\s*,\s*(["'])(\w+)\3""")
SYSTEM = {"user32", "kernel32", "gdi32", "winmm", "shell32", "advapi32", "msvcrt", "comdlg32", "comctl32", "ole32",
          "wininet", "winhttp", "ws2_32", "wsock32", "ntdll", "imm32", "gdiplus", "msimg32", "dinput8", "xinput1_3",
          "xinput9_1_0", "urlmon", "psapi", "crypt32", "version", "winspool.drv", "wsock32"}
# What mkxp-z's win32_wrap.rb and our compat.rb answer: the names of their classes. A test compares them.
ANSWERED = {
    "user32": {"Keybd_event", "GetKeyState", "GetAsyncKeyState", "GetKeyboardState", "ShowCursor", "GetCursorPos",
               "GetClientRect", "ScreenToClient", "FindWindowA", "FindWindowExA", "GetActiveWindow",
               "GetForegroundWindow", "GetFocus", "GetSystemMetrics"},
    "kernel32": {"GetPrivateProfileStringA", "GetPrivateProfileIntA", "WritePrivateProfileStringA", "CopyFileA",
                 "RtlMoveMemory", "MultiByteToWideChar", "WideCharToMultiByte", "GetTickCount", "Sleep"},
    "shell32": {"SHGetFolderPathA", "SHGetSpecialFolderPathA", "SHGetFolderPathW", "SHGetSpecialFolderPathW"},
    "winmm": {"TimeGetTime"}}
PICTURE_MEMORY = re.compile(r"(object_id|__id__)\s*\*\s*2\s*\+\s*16")  # the only use of RtlMoveMemory that works
PLACE = re.compile(r"\bDL::CPtr\s*\.\s*new\s*\(?\s*DL\s*\.\s*malloc\b")  # the only use of DL that works, in VX Ace
LIGHTS = "kgl2.klib"  # a library that VX Ace games bring for light and shadow. mkxp-z's kgl2_wrap.rb stands in for it


def _look_at_scripts(path):
    try:
        scripts = read_scripts(path)
    except (NotReadable, OSError, RecursionError):
        return {"scripts_read": False}
    calls, libraries, dl, lights = set(), set(), False, False
    for _name, code in scripts:
        code = re.sub(r"^=begin\b.*?^=end\b|^\s*#.*?$", "", code, flags=re.M | re.S)
        for _quote, library, _quote2, function in CALL.findall(code):
            name = re.split(r"[\\/]+", library)[-1].lower()
            name = name[:-4] if name.endswith(".dll") else name
            if name == LIGHTS:
                lights = True
            elif name not in SYSTEM:
                libraries.add(library)
            elif not _answered(name, function) or function == "RtlMoveMemory" and not PICTURE_MEMORY.search(code):
                calls.add(function)
        code = PLACE.sub("", code) if path.suffix.lower() == ".rvdata2" else code
        dl = dl or bool(re.search(r"^\s*require\s*\(?\s*[\"'](dl|fiddle)\b|\bDL(::|\.)\w", code, re.M))
    return {"scripts_read": bool(scripts), "script_count": len(scripts), "windows_functions": sorted(calls),
            "windows_libraries": sorted(libraries), "uses_dl": dl, "uses_lights": lights}


def _answered(library, function):
    """Whether a function of Windows is answered, by the rules of compat.rb (Win32API_Impl.answer)."""
    name = function[0].upper() + function[1:]
    return bool({name, name + "A"} & ANSWERED.get(library, set()))


# ---- the checklist ---------------------------------------------------------------------------------------------------
def needs(game, config):
    out = [_runtime_need()]
    out += [need for need in map(lambda name: _rtp_need(game, name, config), _rtp_names(game)) if need]
    facts = game.facts
    if not facts["scripts_read"] and facts["archive"]:
        out.append(Need("scripts", "Scripts", "plugin", "optional",
                        "The game's scripts are in its encrypted archive, so they weren't checked for parts that only "
                        "work on Windows."))
    elif not facts["scripts_read"]:
        out.append(Need("scripts", "Scripts", "plugin", "warning",
                        f"The file with the game's scripts ({facts['scripts']}) can't be read, so it wasn't checked "
                        "for parts that only work on Windows. If it is damaged, the game won't start."))
    if facts.get("windows_functions"):
        out.append(Need("windows", "Windows functions", "plugin", "warning",
                        "The game uses functions of Windows that have no Mac version. It is told that they did "
                        "nothing, so small extras (window handling, for example) may be missing.",
                        detail=", ".join(facts["windows_functions"][:20])))
    if facts.get("windows_libraries"):
        out.append(Need("libraries", "Windows libraries", "plugin", "warning",
                        "The game brings program files that only work on Windows. What they are for won't work on the "
                        "Mac.", files=facts["windows_libraries"][:20]))
    if facts.get("uses_dl"):
        out.append(Need("dl", "Windows memory access", "plugin", "warning",
                        "The game reaches directly into the memory of its Windows program (DL). It will probably stop "
                        "with an error when it gets to that part."))
    media = _media(game)
    if media["music"]:
        out.append(Need("wma", "Windows Media", "plugin", "warning",
                        "Some of the game's music is in the format Windows Media (WMA) and stays silent on the Mac.",
                        files=media["music"][:20]))
    if media["videos"]:
        out.append(Need("videos", "Videos", "plugin", "warning",
                        "Some of the game's videos are in a format that can't be played on the Mac and are skipped.",
                        files=media["videos"][:20]))
    return out + filenames.need(facts)


def _runtime_need():
    if _app(runtimes_dir()):
        return Need("mkxp-z", "mkxp-z for Mac", "engine", "ready", "The Mac version of the game's engine is ready.",
                    version_needed=VERSION)
    folder = _places(runtimes_dir())[0]
    return Need("mkxp-z", "mkxp-z for Mac", "engine", "missing",
                "The Mac version of the game's engine (mkxp-z) isn't on this Mac yet. There is no ready-made download "
                "that works, so it has to be built once.", version_needed=VERSION,
                action=Action("tool", "Build mkxp-z",
                              "In Terminal, go to the folder with Game Transfer's source code and run: "
                              f'scripts/build_mkxpz.sh "{folder}". It needs Xcode, cmake and ninja, downloads the '
                              "source code and puts the result into that folder. If you have a finished copy, put it "
                              "there.",
                              url="https://github.com/mkxp-z/mkxp-z", install_dir=str(folder)))


def _rtp_names(game):
    return [name for name in dict.fromkeys(game.facts["rtp"]) if name.lower() not in ("none", "null")]


def rtp_folder(name, config):
    """Where a standard package (RTP) is on this Mac, or None. Its place is <data folder>/rtp/<name>, maybe with one or
    two folders around it: it comes out of a zip file or from Windows that way (Enterbrain/RGSS3/<name>)."""
    chosen = (config or {}).get("rtp")
    chosen = chosen.get(name) if isinstance(chosen, dict) else None
    folders = [paths.expand(chosen)] if chosen else []
    for place in folders + [data_dir() / "rtp"]:
        folders += [around / name for around in (place, *sorted(place.glob("*")), *sorted(place.glob("*/*")))]
    return next((f for f in folders if any((f / part).is_dir() for part in ("Graphics", "Audio"))), None)


def _rtp_need(game, name, config):
    """RTP: pictures and music that come with RPG Maker. Games may leave them out and use the player's copy."""
    if rtp_folder(name, config):
        return Need(f"rtp-{name}", f"RTP {name}", "package", "ready",
                    f"RPG Maker's standard package {name} is here and will be put into the app.")
    parts = ["Graphics/Windowskins"] if game.facts["rgss"] == 1 else ["Graphics/System"]
    complete = any(p.is_file() for part in parts for p in _in(game.folder, part))
    known = complete or not game.facts["archive"]
    action = Action("tool", "Add the standard package",
                    f"On a Windows PC with this game, look for the folder {name} in C:\\Program Files (x86)\\Common "
                    f"Files\\Enterbrain, and copy it to {shown(data_dir() / 'rtp')}. RPG Maker's makers offer the "
                    "package (RTP) as a free download for Windows.", install_dir=str(data_dir() / "rtp" / name))
    if known and not complete:
        return Need(f"rtp-{name}", f"RTP {name}", "package", "missing",
                    f"The game needs RPG Maker's standard package {name} with pictures and music. It isn't in the "
                    "game's folder.", action=action)
    return Need(f"rtp-{name}", f"RTP {name}", "package", "warning",
                f"The game may use files from RPG Maker's standard package {name}, which isn't here. If it stops "
                "because of a missing picture or sound, add the package and convert it again.", action=action)


def _in(folder, part):
    for name in Path(part).parts:
        folder = next((p for p in _listing(folder) if p.name.lower() == name.lower()), None)
        if folder is None:
            return []
    return _listing(folder)


def _listing(folder):
    try:
        return sorted(folder.iterdir())
    except OSError:
        return []


def _media(game):
    out = {"music": [], "videos": []}
    for key, part, endings in (("music", "Audio", (".wma", ".asf")),
                               ("videos", "Movies", (".avi", ".mpg", ".mpeg", ".wmv", ".mp4", ".mov"))):
        for top in [p for p in _listing(game.folder) if p.name.lower() == part.lower()]:
            for folder, _folders, names in os.walk(top):
                out[key] += [(Path(folder) / n).relative_to(game.folder).as_posix() for n in sorted(names)
                             if n.lower().endswith(endings)]
    return out


# ---- the runtime -----------------------------------------------------------------------------------------------------
def _places(runtimes):
    """The folders where a finished mkxp-z can be: in the cache, or in the standalone app, which brings one along. The
    app is signed, so that one is only read."""
    return [Path(folder) / "mkxp-z" / VERSION for folder in (runtimes, paths.ROOT / "runtimes")]


def _app(runtimes):
    """mkxp-z.app with its scripts and Ruby's library beside it (scripts/build_mkxpz.sh), or None."""
    return next((place / "mkxp-z.app" for place in _places(runtimes) if (place / "mkxp-z.app").is_dir()), None)


def prepare(game, ctx):
    """The path of mkxp-z.app. It can't be downloaded (docs/rpgmaker-xp-vx-ace.md, "The runtime")."""
    app = _app(ctx.runtimes)
    if app is None:
        raise ToolError(_runtime_need().summary)
    return app


# ---- building --------------------------------------------------------------------------------------------------------
def build(game, runtime, app, ctx):
    app.start_from(runtime)
    files = _own_files(game)
    for i, (src, name) in enumerate(files):
        ctx.stage("Copying the game", i / len(files))
        app.copy(src, f"Game/{name}")
    _tidy(app.contents / "Game")
    for font in _fonts(game):
        app.copy(font, f"Game/Fonts/{font.name}")
    filenames.put_right(app.contents / "Game", game.facts)
    packages = []
    for name in _rtp_names(game):
        folder = rtp_folder(name, ctx.config)
        if folder:
            app.copy(folder, f"Resources/{OURS}/rtp/{name}")
            packages.append(f"../Resources/{OURS}/rtp/{name}")
    ours, folder = app.resources / OURS, app.contents / "Game"
    for name, data in _scripts(runtime, game, folder):
        app.write(ours / name, data)
    app.copy(Path(runtime).parent / "stdlib", ours / "ruby")
    app.copy(Path(runtime).parent / "LICENSE.txt", app.resources / "mkxp-z license.txt")
    own = [f"../Game/{name}" for name in _own_preloads(game, folder)]
    app.write("Game/mkxp.json", _config(game, save_folders.default_folder(game), OURS, own, f"../Resources/{OURS}/ruby",
                                        packages, folder))
    app.write(f"Game/{game.facts['name']}.ini", _ini(game))
    for picture in ("icon.png", "icon.ico"):
        if (game.folder / picture).is_file():
            app.icon(game.folder / picture)


def _own_files(game):
    """[(path, its name)] of the game's own files and folders beside the program: all but Windows programs, the saves,
    and the two files that we write ourselves."""
    seeds = set(_saves_here(game))
    return [(path, path.name) for path in _listing(game.folder) if path.is_dir() or not (
        path in seeds or path.name == game.facts["ini"] or path.name.lower() == "mkxp.json"
        or path.suffix.lower() == ".exe")]


def _tidy(folder):
    """Take useless files out of the app's copy of the game. Their folders stay, also when nothing else was in them:
    games save in folders of their own and stop when one is missing."""
    for top, folders, names in os.walk(folder):
        for name in filter(USELESS.fullmatch, names):
            os.unlink(os.path.join(top, name))
        for name in [name for name in folders if name.lower() == "__macosx"]:  # what a zip file from a Mac brings
            shutil.rmtree(os.path.join(top, name))
            folders.remove(name)


def _fonts(game):
    """Fonts beside the program, which players are asked to install in Windows. mkxp-z only looks in Fonts."""
    there = {p.name.lower() for p in _in(game.folder, "Fonts")}
    return [p for p in _listing(game.folder)
            if p.suffix.lower() in FONTS and p.is_file() and p.name.lower() not in there]


def _scripts(runtime, game, folder):
    """[(name in our folder, content)] of the scripts that run before the game's. folder: see _own_preloads."""
    here, theirs = Path(__file__).parent, Path(runtime).parent / "scripts" / "preload"
    own = {Path(name).name.lower() for name in _own_preloads(game, folder)}
    out = [(name, (theirs / name).read_bytes()) for name in _shipped(game) if name not in own]
    return out + [(name, (here / f"rpgmaker_rgss_{name}").read_bytes()) for name in SCRIPTS]


def _shipped(game):
    lights = game.facts.get("uses_lights", True)  # scripts in an encrypted archive may use it, too
    return SHIPPED + (("kgl2_wrap.rb",) if lights else ())


def _mkxp_json(game):
    """The settings that a game made for mkxp-z brings along, or {}. The file may have comments."""
    if not game.facts["for_mkxpz"]:
        return {}
    try:
        path = next(p for p in _listing(game.folder) if p.name.lower() == "mkxp.json")
        text = path.read_text(encoding="utf-8-sig")
        text = re.sub(r'("(?:\\.|[^"\\])*")|//[^\n]*|/\*.*?\*/', lambda m: m.group(1) or "", text, flags=re.S)
        found = json.loads(re.sub(r",(\s*[}\]])", r"\1", text))
        return found if isinstance(found, dict) else {}
    except (OSError, ValueError, StopIteration):
        return {}


def _names(value):
    """A setting of mkxp-z that can be one text or a list of them."""
    values = value if isinstance(value, list) else [value]
    return [name for name in values if isinstance(name, str)]


def _own_preloads(game, folder):
    """Scripts of the game that its own mkxp.json wants to run first. folder: the game's files with their right names;
    in the user's folder they may still be garbled."""
    return [name for name in _names(_mkxp_json(game).get("preloadScript")) if (folder / name).is_file()]


def _config(game, saves, ours, own_scripts, ruby, packages, folder, elsewhere=False):
    """mkxp.json. saves: the save folder; ours, own_scripts, ruby, packages: paths as mkxp-z finds them from the folder
    that this file is in; folder: the game's files with their right names; elsewhere: that isn't the folder of this
    file."""
    facts, settings = game.facts, _mkxp_json(game)
    out = {key: value for key, value in settings.items() if key in OWN_SETTINGS}
    place, name = save_folders.default_folder(game).split("/Application Support/", 1)[1].rsplit("/", 1)
    names = [n for n, _data in ((n, None) for n in _shipped(game)) if n not in {Path(s).name for s in own_scripts}]
    sounds = settings.get("midiSoundFont")
    if not (isinstance(sounds, str) and (folder / sounds).is_file()):
        sounds = INSTRUMENTS
    # What the game's own settings name is found from the folder that mkxp-z starts in.
    here = Path(folder if elsewhere else "")
    out.update({
        "rgssVersion": facts["rgss"], "execName": facts["name"], "windowTitle": game.title,
        "dataPathOrg": place, "dataPathApp": name,  # where mkxp-z keeps the player's keys: the same folder
        "preloadScript": [f"{ours}/{n}" for n in (*names, *SCRIPTS[:-1])] + own_scripts + [f"{ours}/{SCRIPTS[-1]}"],
        "rubyLoadpath": [ruby, f"{ruby}/arm64-darwin"], "RTP": packages, "midiSoundFont": str(here / sounds),
        "patches": [str(here / name) for name in _names(settings.get("patches"))],
    })
    out["gameTransfer"] = {
        "saves": str(saves), "encoding": facts["encoding"], "for_mkxpz": facts["for_mkxpz"],
        "unreachable": translate("The folder with this game's saves can't be used: {}. If it is on another disk, "
                                 "connect that disk and start the game again."),
        "hidden": [p.name for p in _saves_here(game)] if elsewhere else []}
    if elsewhere:
        out["gameTransfer"]["game"] = str(folder)
    return json.dumps(out, ensure_ascii=False, indent=2) + "\n"


def _ini(game):
    """The game's .ini file as mkxp-z can read it: UTF-8 without a byte order mark, "\\n" at the end of every line. The
    game's scripts may keep settings of their own in it, so everything else stays."""
    path = game.folder / game.facts["ini"] if game.facts["ini"] else None
    lines = ["[Game]", f"Title={game.title}", f"Scripts={game.facts['scripts']}"]
    inside = False
    rest = []
    for line in _read_ini(path, game.facts["ini_encoding"]).splitlines() if path else []:
        if line.strip().startswith("["):
            inside = line.strip().strip("[]").strip().lower() == "game"
            if inside:
                continue
        if inside and line.split("=")[0].strip().lower() not in ("title", "scripts", ""):
            lines.append(line.strip())
        elif not inside and line.strip():
            rest.append(line.strip())
    return "\n".join(lines + rest) + "\n"


# ---- saves, test start, playing --------------------------------------------------------------------------------------
def _saves_here(game):
    """Save files next to the Windows game, where all these games put them. The game's own data is in Data."""
    return [p for p in _listing(game.folder) if p.is_file() and SAVE_NAME.fullmatch(filenames.composed(p.name))]


def saves(game):
    return SaveSpec(save_folders.default_folder(game), seed=_saves_here(game), windows="the game's folder")


def boot(game):
    spec = BootSpec(
        env={"GAME_TRANSFER_TEST": "1"},
        markers=[("running", r"\[game-transfer\] running", "its scripts run and draw the first screen")],
        failures=[  # "Message:": what mkxp-z shows in a window when it has to stop
            # All names in the standard packages are plain a to z
            (r" - (Graphics|Audio|Data|Fonts)/.*[^\x00-\x7f]",
             "it can't find one of its files; the program that unpacked the game may have garbled its name"),
            (r"\[game-transfer\] message: Unable to find file|No such file .* - (Graphics|Audio|Data|Fonts)/[\x00-\x7f]*$",
             "it can't find one of its files; it may need RPG Maker's standard package (RTP)"),
            (r"^Message: Script '", "one of its scripts stopped with an error"),
            (r"\[game-transfer\] error", "its save folder can't be used"),
            (r"^Message: (?!Script ')|^Failed to mount", "its scripts or its encrypted archive can't be read")],
        timeout=60, picture=PictureSpec(files="game-transfer-picture.png"),
        mute_env={"ALSOFT_DRIVERS": "null"})  # OpenAL's silent output. When it finds none at all, mkxp-z stops
    # SDL's driver without a window, which our build of mkxp-z has for this. The picture comes from the engine's memory.
    spec.quiet = replace(spec, env={**spec.env, "SDL_VIDEODRIVER": "offscreen"}, screen=False)
    return spec


def run(game, runtime, saves_folder, work):
    """A copy of mkxp-z whose start folder has only our two files. The game's folder comes in as one more place to look
    for files, as RPG Maker's standard packages do, so nothing is written there."""
    from ..paths import load_config
    app = Path(work) / f"{game.app_name}.app"
    clone(runtime, app)
    start, ours = app / "Contents/Game", app / "Contents/Resources" / OURS
    start.mkdir()
    ours.mkdir()
    for font in _fonts(game):
        clone(font, start / "Fonts" / font.name)
    folder = game.folder
    if filenames.wrong(game.facts):
        folder = Path(work) / "game"
        for src, name in _own_files(game):
            clone(src, folder / name)
        filenames.put_right(folder, game.facts)
    for name, data in _scripts(runtime, game, folder):
        (ours / name).write_bytes(data)
    archive = game.facts["archive"]
    places = [str(folder / filenames.right_name(archive, game.facts))] if archive else []
    places.append(str(folder))
    places += [str(folder) for folder in (rtp_folder(name, load_config()) for name in _rtp_names(game)) if folder]
    own = [str(folder / name) for name in _own_preloads(game, folder)]
    (start / "mkxp.json").write_text(
        _config(game, saves_folder, str(ours), own, str(Path(runtime).parent / "stdlib"), places, folder,
                elsewhere=True),
        encoding="utf-8")
    (start / f"{game.facts['name']}.ini").write_text(_ini(game), encoding="utf-8")
    # When Game Transfer was downloaded, its files have macOS's mark for that, the copy has it too, and macOS may refuse
    # to start it. (-s: not the files that links lead to, which are the user's.)
    subprocess.run(["/usr/bin/xattr", "-crs", str(app)], capture_output=True)
    return RunSpec([str(app / "Contents/MacOS" / PROGRAM)], cwd=str(work))
