"""Godot 3 and 4: the game's pack stays as it is and gets the official Mac program of the same Godot version.

The pack itself is read by godot_pck.py. Why things are done this way, with the differences between the versions and
what was proven how: docs/godot.md.
"""
import glob
import itertools
import json
import os
import re
import shutil
import stat
import struct
import subprocess
import tempfile
import unicodedata
import zipfile
from pathlib import Path

from .. import macapp, macho
from ..beside import Beside
from ..detect import generic, some
from ..godot_pck import FILE_ENCRYPTED, MOST_TEXT, NewerPack, NoPack, Pack, PackError
from ..model import (Action, BootSpec, Game, Need, PictureSpec, RunSpec, SaveSpec, Source, ToolError, TransferError,
                     plain_name, reason)
from ..paths import real_home, runtimes_dir, shown, unlock
from ..pe import opened
from ..pipeline import sha256
from ..remotezip import RemoteZip, RemoteZipError

ID, NAME = "godot", "Godot"
SUPPORT_LEVEL = "experimental"  # until someone has played a converted game, saved and loaded (docs/testing.md)
SUPPORT = "~/Library/Application Support"
TEMPLATES = "https://github.com/godotengine/godot-builds/releases/download/{0}/Godot_v{0}_export_templates.tpz"
# MB to download for the Mac program of each version
SIZES = {(3, 0): 49, (3, 1): 28, (3, 2): 30, (3, 3): 54, (3, 4): 57, (3, 5): 58, (3, 6): 46, (4, 0): 101, (4, 1): 105,
         (4, 2): 95, (4, 3): 103, (4, 4): 116, (4, 5): 126, (4, 6): 126, (4, 7): 123, (4, 8): 118}
# .fat (3.0), .64 (3.1 to 3.6), .universal (4.0 to 4.7), .arm64 beside .x86_64 (4.8)
PROGRAM = re.compile(r"Contents/MacOS/godot_(?:osx|macos)_release\.\w+$")
ROSETTA = Path("/Library/Apple/usr/libexec/oah/libRosettaRuntime")
# "4.6.1.stable.official", "4.2.stable.mono.official", "4.3.rc2.custom_build": every Godot program has it somewhere.
# What comes after the number is looked for first: that is much faster, and Downloads can have 100 big programs.
BUILD = re.compile(rb"\.(stable|rc\d*|beta\d*|alpha\d*|dev\d*)((?:\.(?:mono|double))*)\.([a-z_]\w*)")
NUMBER = re.compile(rb"(?<![\d.])([34])\.(\d+)(?:\.(\d+))?\Z")
BPTC = range(22, 25)  # Image.Format of Godot 3
SPACES = "".join(map(chr, range(33)))  # what the engine's strip_edges() removes
SHARED = {"desktop", "documents", "downloads", "public", "shared", "桌面", "文稿", "下载"}  # everything lies there
# What isn't data of the game: programs for any system and their libraries, and texts for people
PROGRAMS = {".exe", ".dll", ".pdb", ".lnk", ".url", ".bat", ".cmd", ".app", ".dmg", ".sh", ".so", ".x86", ".x86_32",
            ".x86_64", ".arm64", ".apk"}
SAVES = {"save", "saves"}
ABOUT = re.compile(r"(read[ _-]?me|licen[cs]es?|copying|credits|change[ _-]?log|说明|desktop\.ini|thumbs\.db|__macosx)"
                   r"[^.]*(\.\w+)?", re.I)
MOST_BESIDE = 40  # files and folders. A folder that isn't named like the game and has more isn't one game's alone
MOST_LOOKED_AT = 100_000  # files and folders in one that lies beside the game
# A folder for all games: its name says nothing about the game in it, but something about what else is there
COLLECTION = re.compile(r".*games\d*|(my|new|win(dows)?)?([游遊][戏戲]|ゲーム|게임)\d*")
WITH_A_PACK = {".pck", ".exe", ".x86", ".x86_32", ".x86_64", ".arm64"}  # the last four: Godot's programs for Linux
IN_ICLOUD = 0x40000000  # SF_DATALESS from macOS's stat.h: only the name of the file is on this Mac
TITLE = "application/config/name"


# ---- recognising ----------------------------------------------------------------------------------------------------
def inspect(source):
    games = [game for game in (_game(source, exe, pack) for exe, pack in _candidates(source)) if game]
    good = [game for game in games if not game.problems]
    # Beside a program that has its game, a pack without a program is no second game: nothing could start it on Windows.
    good = [game for game in good if game.exe] or good
    # Two versions of one game, too, or its demo; but not one pack for two kinds of processors.
    versions = {game.facts["content"] for game in good if game.exe}
    if len({game.title for game in good}) > 1 or len(versions) > 1:
        names = some(sorted({Path(game.facts["pack"]).name for game in good}), 5)
        good[0].problems.append(f"This folder has more than one game: {names}. Choose one of them.")
    return next(iter(good or games), None)


def _candidates(source):
    """[(program or None, a pack beside it or None)]"""
    def beside(*names):
        return next((p for p in map(source.find, names) if p and p.is_file()), None)
    if source.is_file and source.path.suffix.lower() == ".pck":
        name = source.path.stem  # Game.pck and Game.exe.pck belong to Game.exe
        return [(beside(name if name.lower().endswith(".exe") else name + ".exe"), source.path)]
    pairs = []
    for exe in source.programs():
        if exe.name.lower().endswith(".console.exe"):  # only shows the messages of the real program beside it
            exe = beside(exe.name[:-12] + ".exe") or exe
        if all(exe != other for other, _pack in pairs):
            pairs.append((exe, beside(exe.stem + ".pck", exe.name + ".pck")))
    if not source.is_file:
        used = {pack for _exe, pack in pairs}
        pairs += [(None, p) for p in source.files() if p.suffix.lower() == ".pck" and p not in used]
    return pairs


def _game(source, exe, beside):
    """The Game of one program and pack; None when it isn't Godot's."""
    for path in filter(None, (exe, beside)):  # the engine, too, looks into its program first
        try:
            with Pack(path) as pack:
                return _read(source, exe, pack)
        except NoPack:
            continue
        except NewerPack as exc:
            return _unusable(source, exe, path, f"This game was made with Godot {exc}. That version is newer than this "
                                                "version of Game Transfer, which doesn't know it yet.")
        except PackError as exc:
            problem = f"The game's data can't be read: {exc} Download the game again, or choose another copy of it."
            return _unusable(source, exe, path, problem)
        except OSError:
            continue
    about = _program(exe) if exe else {}
    if about.get("godot") and (beside or about["data"]):
        name = beside.name if beside else exe.name
        return _unusable(source, exe, exe, f"The game's data in {name} can't be read. The file is damaged or not "
                                           "complete, or the game's makers have changed the format. Download the game "
                                           "again; if that doesn't help, it can't be converted.")
    if about.get("godot"):
        return _unusable(source, exe, exe, f"This is a Godot program without the game's data. {exe.stem}.pck has to be "
                                           "in the same folder.")
    return None


def _unusable(source, exe, path, problem):
    return Game(ID, NAME, path.stem, source.folder, exe=exe, support=SUPPORT_LEVEL, whole_folder=False,
                problems=[problem], evidence=[f"{path.name} is made with Godot"], facts={"pack": str(path)})


def _program(exe):
    """What the Windows program tells about itself and the engine in it."""
    program = opened(exe)
    if not program:
        return {}
    with program:
        texts, data = program.version(), len(program.data) - program.end  # what is behind the program
        found = _build(program)
        for name, _address, _virtual, _raw, size in program.sections:
            data = size if name == "pck" and size > 4096 else data
        signature = program.directories[4][1] if len(program.directories) > 4 else 0
        out = {"title": texts.get("ProductName"), "company": texts.get("CompanyName"), "data": data - signature > 4096,
               "steam": any(name.startswith("steam_api") for name in program.imports()),
               "godot": program.has_section("pck") or "Godot Engine" in texts.values() or bool(found)}
        if found:
            (major, minor, patch), (status, editions, build) = (part.groups() for part in found)
            out.update(version=[int(major), int(minor), int(patch or 0)], status=status.decode(), build=build.decode(),
                       mono=b"mono" in editions, double=b"double" in editions)
        return out


def _build(program):
    """The engine's version in a program: what NUMBER and BUILD find, or None."""
    for name, _address, _virtual, raw, size in program.sections:
        for rest in BUILD.finditer(program.data, raw, raw + size) if name in (".rdata", ".data") else ():
            number = NUMBER.search(program.data[max(raw, rest.start() - 16):rest.start()])
            if number:
                return number, rest
    return None


def _read(source, exe, pack):
    about = _program(exe) if exe else {}
    version = about.get("version") or list(pack.version)
    status = about.get("status") or "stable"
    if not re.search(r"\d", status):
        status = "stable"  # "rc" without a number is a build made between two releases: take the release
    number = ".".join(map(str, version if version[2] else version[:2]))
    settings, label = _settings(source, pack), number if status == "stable" else f"{number} {status}"
    get = settings.get if settings else lambda key, default=None: default
    own = [about.get("title"), exe.stem if exe else None, pack.path.stem]
    title = get(TITLE) or next((n for n in own if n and n != "Godot Engine"), pack.path.stem)
    company = about.get("company") if about.get("company") != "Godot Engine" else None
    names = pack.names()
    facts = {"pack": str(pack.path), "embedded": pack.embedded, "linkable": pack.linkable, "format": pack.format,
             "files": len(names), "bytes": pack.end - pack.start, "content": pack.fingerprint(), "version": version,
             "template": f"{number}-{status}",
             "build": about.get("build"), "steam": bool(about.get("steam")), "default_icon": own[0] == "Godot Engine"}
    game = Game(ID, NAME, title, source.folder, label, exe, company, SUPPORT_LEVEL, whole_folder=False, facts=facts)
    game.evidence.append(f"{pack.path.name} holds a pack of Godot {label}"
                         + (f" with {len(names):,} files" if names else ""))
    game.problems += _problems(pack, settings, names, version, about)
    if not game.problems:
        facts.update(_project(pack, settings, names, version), add_ons=_add_ons(source, pack, names),
                     **_beside(source.folder, exe, pack, title, facts["content"]), own_name=_own_name(title, own[1:]))
    return game


def _settings(source, pack):
    """The project's settings with those of an override.cfg beside the program, which win. Also the save folder and the
    title can be in there. A project can switch that off (from Godot 4.6 on)."""
    settings, override = pack.settings(), source.find("override.cfg")
    if settings and override and not settings.get("application/config/disable_project_settings_override"):
        try:
            if override.is_file() and override.stat().st_size < MOST_TEXT:
                settings.add(override.read_bytes())
        except OSError:
            pass
    return settings


def _beside(folder, exe, pack, title, content):
    """The names of what lies next to the game, because a game can read anything that is beside its program:
    beside      what surely belongs to it: settings that the engine reads there, more packs (an add-on, a translation)
    around      what else is there, when the folder is this game's own
    left_out    the same when it isn't, or when that can't be told: who knows what the user keeps there
    unreadable  what can't be copied: a link that leads nowhere, or a file that macOS doesn't let us read. In a folder
                that is taken along also a link that leads out of it: who knows how much is there
    In a folder like Downloads nothing is said about the rest, and nothing else is opened."""
    names, shared, mine = Source.names(folder), folder.name.lower() in SHARED, pack.settings().get(TITLE)
    programs = {name.lower() for name in names if name.lower().endswith(".exe") and folder / name != exe}
    out, more, foreign, second, unsure = {"beside": [], "unreadable": []}, [], [], False, False
    for name in names:
        path, low, kind = folder / name, name.lower(), Path(name).suffix.lower()
        if path in (exe, pack.path) or low.startswith(".") or ABOUT.fullmatch(low) or \
                shared and kind != ".pck" and low != "override.cfg":
            continue
        other = _pack_in(path)
        if other and other[1] == content:  # the same game again: another download, or for another processor
            continue
        ours = bool(other and other[0] and other[0] == mine)
        if kind in PROGRAMS:
            if other:
                second = second or kind == ".exe" or not ours
            elif kind == ".exe" and not low.endswith(".console.exe") and not Source.UNINSTALLER.search(name):
                unsure = True  # a helper program, or a game of another kind
        elif not _readable(path):
            out["unreadable"].append(name)
        elif kind == ".pck" and programs & {low[:-4], low[:-4] + ".exe"}:
            second = second or bool(other)
            foreign.append(name)  # that program's, also when nothing can be read in it
        elif low == "override.cfg" and path.is_file() or other and (other[0] is None or ours):
            out["beside"].append(name)
        else:
            more.append(name)
            unsure = unsure or bool(other)  # an add-on that was made as a project of its own; or another game's pack
    if shared:
        return dict(out, around=[], left_out=[], unreadable=[])
    own = not second and (_named(folder.name, title, pack.path.stem, exe.stem if exe else "") or not (
        unsure or not generic(folder.name) or COLLECTION.fullmatch(_letters(folder.name)) or len(more) > MOST_BESIDE
        or any(name.lower().endswith((".exe", ".pck")) for inner in more for name in Source.names(folder / inner))))
    if own:
        out["unreadable"] += [f"{name}/{path}" for name in more for path in _not_taken(folder / name)]
    return dict(out, around=more if own else [], left_out=foreign if own else sorted(more + foreign, key=names.index))


def _readable(path):
    return (os.path.isfile(path) or os.path.isdir(path)) and \
        os.access(path, os.R_OK | (os.X_OK if os.path.isdir(path) else 0))


def _not_taken(folder):
    """What can't be copied in a folder beside the game: its paths there, for the checklist and for the copy."""
    top = Path(os.path.realpath(folder))

    def leads_out(path):  # also the full name of something in the folder: the copy has another one
        return os.path.islink(path) and (os.path.isabs(os.readlink(path)) or top not in Path(
            os.path.normpath(os.path.join(os.path.dirname(path), os.readlink(path)))).parents)
    inside = (os.path.join(here, name) for here, folders, names in os.walk(top) for name in folders + names)
    return sorted(os.path.relpath(path, top) for path in itertools.islice(inside, MOST_LOOKED_AT)
                  if not _readable(path) or leads_out(path))


def _pack_in(path):
    """(title or None, fingerprint) of the pack in another file, or None. Only files that can have one are opened, and
    none that is only in iCloud so far: macOS would fetch it, and a whole Desktop can be there."""
    try:
        about = os.stat(path)
        if path.suffix.lower() not in WITH_A_PACK or not stat.S_ISREG(about.st_mode) or about.st_flags & IN_ICLOUD:
            return None
        with Pack(path) as other:
            settings = other.settings()
            return settings and settings.get(TITLE, ""), other.fingerprint()
    except (PackError, OSError):
        return None


def _named(folder, title, *programs):
    """Has the folder the game's name? One name may be in the other ("Hero 1.2 (win)"), but not when it says nothing."""
    if _letters(folder) and _letters(folder) == _letters(title):
        return True
    return not generic(folder) and any(_one_in_the_other(name, folder) for name in (title, *programs)
                                       if not generic(name))


def _one_in_the_other(one, two):
    (short, _), (long, text) = sorted(((_letters(name), name) for name in (one, two)), key=lambda pair: len(pair[0]))
    if len(short) < (3 if short.isascii() else 2):  # "Go" is in many names: there it has to be the first word
        return short == long or short in re.findall(r"[^\W_]+", unicodedata.normalize("NFKC", text).lower())[:1]
    return short in long


def _own_name(title, others):
    """What to call a folder so that _named() knows it."""
    return plain_name(next((name for name in (title, *others) if name and not generic(name)), title))


def _letters(name):
    return "".join(filter(str.isalnum, unicodedata.normalize("NFKC", name).lower()))


def _problems(pack, settings, names, version, about):
    """Why this game can't be converted at all."""
    if version[0] < 3:
        return ["This game was made with Godot 2, which has no version for today's Macs."]
    if pack.encrypted or any(e.flags & FILE_ENCRYPTED for e in pack.entries.values()) or \
            any(name.endswith(".gde") for name in names):
        return ["The makers of this game have encrypted its files. Only their own version of the engine can open them, "
                "and Game Transfer doesn't get around that."]
    if not settings:
        return ["This pack has no game in it, only extra files for one. Choose the game's own .exe or .pck file."]
    sharp = version[0] >= 4 or about.get("mono")  # another Godot 3 game may have a .cs file that nothing uses
    if any(name.startswith(".mono/") or name.endswith(".cs") and sharp for name in names) or \
            "C#" in (settings.get("application/config/features") or ()):
        return ["This game uses Godot's .NET edition (C#). Game Transfer can't convert those yet."]
    if about.get("double"):
        return ["This game was made with a special build of Godot (double precision) that has no official Mac version."]
    return []


def _project(pack, settings, names, version):
    """What building, saving, checking and playing need to know about the project."""
    get, new = settings.get, version[0] >= 4
    main = get("application/run/main_scene") or ""

    def icon(key):
        name = pack.path_of(get(f"application/config/{key}") or "")
        return [name] if name in pack else []
    return {
        "main_scene": [f"res://{n}" for n in dict.fromkeys([pack.path_of(main), pack.resolve(main)]) if n],
        "renderer": get("rendering/renderer/rendering_method", "forward_plus") if new else
        get("rendering/quality/driver/driver_name", "GLES3"),
        "user_folder": user_folder(get, version),
        "icons": icon("macos_native_icon") + icon("windows_native_icon"),  # made for a program, ...
        "picture": icon("icon"),  # ... and the project's picture, often the engine's own
        "every_pixel": _every_pixel(get, new),
        "microphone": bool(get("audio/driver/enable_input" if new else "audio/enable_audio_input", False)),
        "messages": not get("application/run/disable_stdout", False),
        "header": bool(get("application/run/print_header", True)),
        "black_pictures": 0 if new else sum(1 for name in names if _is_bptc(pack, name)),
    }


def _every_pixel(get, new):
    """Whether the game should draw with every pixel of a Retina display. Godot 4 then takes window sizes for real
    pixels: a window has a quarter of the area it has on Windows, and texts get tiny. So only games that fill the screen
    and enlarge their picture do that, and those whose window would be too large for a Mac's screen otherwise."""
    if not get("display/window/dpi/allow_hidpi", new):
        return False

    def size(side, default):
        return get(f"display/window/size/window_{side}_override") or get(f"display/window/size/viewport_{side}") or default
    fills = (get("display/window/size/mode") or 0) >= 2  # maximized or one of the two kinds of full screen
    enlarges = get("display/window/stretch/mode", "disabled") != "disabled"
    return not new or fills and enlarges or size("width", 1152) > 1440 or size("height", 648) > 860


def user_folder(get, version):
    """The engine's user:// folder below ~/Library/Application Support: OS.get_user_data_dir() of each version."""
    name = _safe_name(get("application/config/name") or "", version)
    if not name:
        return "Godot/app_userdata/[unnamed project]"
    if get("application/config/use_custom_user_dir", False):
        return _safe_name(get("application/config/custom_user_dir_name") or "", version, paths=True) or name
    return f"Godot/app_userdata/{name}"


def _safe_name(name, version, paths=False):
    """OS.get_safe_dir_name() of each version. paths: the name may have several folders."""
    name = name.strip(SPACES)
    if paths:
        name = name.replace("\\", "/")
        if version >= [4, 5]:
            name = name.replace("//", "/")
    elif version[0] >= 4:
        name = {".": "dot", "..": "twodots"}.get(name, name)
    for bad in [*':*?"<>|', *([".."] if paths else ["/", "\\"])]:
        name = name.replace(bad, "-")
    return name.rstrip(".") if version >= [4, 3] else name


def _add_ons(source, pack, names):
    """The native add-ons that the Windows game uses: {"name", "file": its .dll, "there": that is beside the .exe,
    "mac": there is a Mac version somewhere}. A Windows game never comes with the Mac's library."""
    out = []
    for name in names:
        if name.lower().endswith((".gdextension", ".gdnlib")):
            text = pack.text(name) or ""
            files = [f.rsplit("/", 1)[-1] for f in re.findall(r'^windows[.\w]*\s*=\s*"([^"]+)"', text, re.M | re.I)]
            if files:  # one for each processor, and those for testing in the editor, which no game comes with
                there = next(filter(source.find, files), None)
                file = there or next((f for f in files if "debug" not in f.lower()), files[0])
                out.append({"name": Path(name).stem, "file": file, "there": bool(there),
                            "mac": bool(re.search(r'^(macos|osx)[.\w]*\s*=\s*"[^"]+"', text, re.M | re.I))})
    return out


def _is_bptc(pack, name):
    """Whether a Godot 3 texture is stored in the one format that Godot 3 can't show on a Mac."""
    at = 16 if name.endswith(".stex") else 20 if name.endswith((".texarr", ".tex3d")) else None
    head = pack.read(name, 24) if at else b""
    return len(head) == 24 and struct.unpack_from("<I", head, at)[0] & 0xFFFFF in BPTC


# ---- the checklist --------------------------------------------------------------------------------------------------
def needs(game, config):
    facts, version = game.facts, game.engine_version
    if _ready(runtimes_dir() / ID / facts["template"]) or _editors_copy(facts):
        text = f"The Mac version of Godot {version} is on this Mac already."
    else:
        text = f"The Mac version of Godot {version} will be downloaded once (about {_size(facts)} MB)."
    out = [Need("engine", f"Godot {version}", "engine", "ready", text, version_needed=version)]
    if _cpu(facts) == "x86_64":
        there = ROSETTA.exists()
        out.append(Need("rosetta", "Rosetta", "tool", "ready" if there else "missing", (
            f"Godot {version} is older than Apple's own processors, so the game runs through Rosetta. "
            + ("It is on this Mac already." if there else "Install it first.")), action=None if there else Action(
                "tool", "Install Rosetta", "Open the Terminal app, enter softwareupdate --install-rosetta and confirm. "
                "Then check the game again.", "https://support.apple.com/102527")))
    if facts["steam"]:
        out.append(Need("steam", "Steam", "plugin", "unsupported",
                        "The game was made with a special Godot that has Steam built in (GodotSteam). The normal Mac "
                        "version doesn't have that part: the game may not start, and Steam's features are missing."))
    elif facts["build"] not in (None, "official"):
        out.append(Need("build", "Special build", "engine", "warning",
                        "The game was made with its own build of Godot. The normal Mac version is used instead, so "
                        "something that was changed or added there may be missing."))
    for add_on in facts["add_ons"]:
        name, file = add_on["name"], add_on["file"]
        if add_on["there"]:
            out.append(Need(f"add-on-{name}", name, "plugin", "unsupported",
                            f"The add-on {name} is a Windows library ({file}) without its Mac version. The game can be "
                            "converted without it, but what it does will be missing, and the game may not start.",
                            "The add-on's makers also have a version for the Mac." if add_on["mac"] else None))
        else:
            out.append(Need(f"add-on-{name}", name, "plugin", "warning",
                            f"This copy of the game comes without {file}, the Windows library of its add-on {name}. So "
                            "what the add-on does is missing on Windows, too."))
    files = _names(game, game.app_name or "")[1]
    if files:
        out.append(Need("files", "Other files", "package", "ready", "What lies next to the game is put into the app, "
                        f"too, in case the game reads it: {some(files)}.", files=files))
    if facts["left_out"]:
        out.append(Need("left-out", "Other files", "package", "warning",
                        f"Other files next to the game aren't put into the app: {some(facts['left_out'])}. They may "
                        "have nothing to do with it. If the game needs them, make a new folder called "
                        f"“{facts['own_name']}”, put only the game and its files into it, these too, and choose that "
                        "folder.", files=facts["left_out"]))
    for kept in _saves_beside(game)[:1]:
        out.append(Need("saves-beside", "Saves", "package", "warning",
                        f"There is a folder called {kept} next to the game. If the game keeps its saves there, the Mac "
                        "app can't keep them: what is in an app must not change. Play the game without converting it "
                        "then, and its saves stay."))
    if facts["unreadable"]:
        out.append(Need("unreadable", "Other files", "package", "warning",
                        "The game has to do without some of the files next to it, because they can't be read or are "
                        f"links to another place: {some(facts['unreadable'])}. If it needs them, put the files "
                        "themselves there.", files=facts["unreadable"]))
    if facts["black_pictures"]:
        out.append(Need("bptc", "Pictures", "engine", "warning",
                        f"{facts['black_pictures']} of the game's pictures are stored in a format (BPTC) that Godot 3 "
                        "can't show on a Mac. They will be black."))
    return out


def _saves_beside(game):
    return [name for name in game.facts["around"] + game.facts["left_out"]
            if name.lower() in SAVES and (game.folder / name).is_dir()]


def _size(facts):
    return SIZES.get(tuple(facts["version"][:2]), 120)


def _cpu(facts):
    return "arm64" if facts["version"] >= [3, 3] else "x86_64"


# ---- the Mac program ------------------------------------------------------------------------------------------------
def _ready(folder, checked=False):
    """Is the runtime in the cache complete? checked: also compare its checksum."""
    try:
        about, program = json.loads((folder / "runtime.json").read_text(encoding="utf-8")), folder / "godot"
        return program.stat().st_size == about["size"] and (not checked or sha256(program) == about["sha256"])
    except (OSError, ValueError, KeyError):
        return False


def _editors_copy(facts):
    """The export templates of a Godot editor on this Mac, or None: they are the same files."""
    folder, (number, status) = real_home() / "Library/Application Support/Godot", facts["template"].split("-")
    places = ("export_templates", "macos.zip") if facts["version"][0] >= 4 else ("templates", "osx.zip")
    path = folder / places[0] / f"{number}.{status}" / places[1]
    try:
        return path if zipfile.is_zipfile(path) else None
    except OSError:
        return None


def prepare(game, ctx):
    """The folder with the Mac program of the game's Godot version: godot, icon.icns, runtime.json."""
    facts, folder = game.facts, ctx.runtimes / ID / game.facts["template"]
    if _ready(folder, checked=True):
        return folder
    archive = _editors_copy(facts)
    origin = str(archive)
    if not archive:
        archive = ctx.work / "godot-template.zip"
        message = f"Downloading the Mac version of Godot {game.engine_version}"
        origin = _download(facts["template"], archive, message, ctx)
    ctx.stage(f"Unpacking the Mac version of Godot {game.engine_version}", 0.95)
    _unpack(archive, folder, origin, _cpu(facts), ctx)
    return folder


def _download(template, dst, message, ctx):
    """Only the Mac's part of the export templates, which are for all platforms together (up to 1.4 GB). Returns where
    it came from."""
    ctx.stage(message, 0)
    for release in _releases(template):
        url = TEMPLATES.format(release)
        try:
            remote = RemoteZip(url)
            member = next((name for name in remote.members if name.endswith(("/macos.zip", "/osx.zip"))), None)
            if not member:
                raise RemoteZipError("the official files of this version have no Mac program.")
            remote.fetch(member, dst, ctx.progress(message))
            return url
        except (RemoteZipError, OSError) as exc:
            if "answered 404" not in str(exc):
                raise ToolError(f"{message} didn't work: {reason(exc)}", url) from None
            ctx.log(f"There is no official Godot {release}.")
    raise ToolError("There is no official Mac version of the Godot build this game was made with.",
                    TEMPLATES.format(template))


def _releases(template):
    """The release that is wanted, then the older ones of the same minor version. A build that somebody made after 4.3
    calls itself 4.3.1, which may never have come out. An engine opens the packs of all patches of its minor version."""
    number, status = template.split("-")
    major, minor, *patch = number.split(".")
    older = range(int(patch[0]) - 1, -1, -1) if patch and status == "stable" else ()
    return [template, *(f"{major}.{minor}{f'.{i}' if i else ''}-{status}" for i in older)]


def _unpack(archive, folder, origin, cpu, ctx):
    """Take the release program (one processor's part) and the icon out of macos.zip, into the cache. It appears there
    complete or not at all."""
    new, whole = folder.with_name(f".{folder.name}-{os.getpid()}"), ctx.work / "godot-universal"
    try:
        new.mkdir(parents=True)
        with zipfile.ZipFile(archive) as z:
            programs = [name for name in z.namelist() if PROGRAM.search(name)]
            program = next((name for name in programs if name.endswith(cpu)), next(iter(programs), None))
            icon = next((name for name in z.namelist() if name.endswith("Contents/Resources/icon.icns")), None)
            if program:
                with z.open(program) as src, open(whole, "wb") as dst:
                    shutil.copyfileobj(src, dst, 1 << 20)
            if icon:
                (new / "icon.icns").write_bytes(z.read(icon))
        if not program or not macho.take(whole, new / "godot", cpu):
            raise ToolError("The official Mac version of Godot isn't built as expected.", f"{origin}: no {cpu} program")
        macapp.sign(new / "godot")  # Apple Silicon starts nothing unsigned
        (new / "runtime.json").write_text(json.dumps({
            "origin": origin, "member": program, "cpu": cpu, "size": (new / "godot").stat().st_size,
            "sha256": sha256(new / "godot")}, indent=1) + "\n", encoding="utf-8")
        shutil.rmtree(folder, ignore_errors=True)  # an incomplete or damaged one
        os.replace(new, folder)
    except zipfile.BadZipFile:
        raise ToolError("The Mac version of Godot arrived damaged. Try again.", origin) from None
    finally:
        shutil.rmtree(new, ignore_errors=True)
        whole.unlink(missing_ok=True)


# ---- the app --------------------------------------------------------------------------------------------------------
def build(game, runtime, app, ctx):
    pack = _assemble(game, runtime, app)
    ctx.stage("Copying the game's files", 0.1)
    with Pack(game.facts["pack"]) as source:
        if source.embedded:
            source.write(pack, lambda done, total: ctx.stage(None, 0.1 + 0.5 * done / total))
        else:
            app.copy(source.path, pack)
        ctx.stage("Checking the game's files", 0.6)
        with Pack(pack) as copy:
            bad = copy.damaged(lambda done, total: ctx.stage(None, 0.6 + 0.4 * done / total))
        if bad and len(source.damaged()) < len(bad):
            raise TransferError("The game's files weren't copied correctly. Check the disk and try again.",
                                ", ".join(bad[:20]))
    if bad:
        ctx.warn(f"{len(bad)} of the game's {game.facts['files']} files are damaged or were changed after the game was "
                 "made. If something is missing in the game, download it again.")
        ctx.log("Files that don't fit their checksum: " + ", ".join(bad[:50]))


def _names(game, app_name, more=()):
    """(the name of the program in the app, the names of what lies beside the game that get into the app with it)"""
    names = [*game.facts["beside"], *game.facts["around"], *more]
    # A plain name (macapp.py), and not the usual "Game": the game may have another pack that is called Game.pck. A
    # folder or a pack beside the game keeps its name, so the program and its pack may not be called like one.
    taken = {name.lower() for name in names if name.lower().endswith(".pck") or (game.folder / name).is_dir()}
    program = next(name for name in (app_name.replace(".", "-"), NAME, *(f"{NAME}-{i}" for i in range(2, 99)))
                   if name.isascii() and not {name.lower(), f"{name}.pck".lower()} & taken)
    return program, [name for name in names if name.lower() != program.lower()]  # a file: the game's program for Linux


def _assemble(game, runtime, app, more=()):
    """Everything in the app but the pack. Returns where that has to be: the engine looks for a file named like its
    program, without the last extension. So the program's name has no dots. more: other names beside the game that are
    to be in the app."""
    facts = game.facts
    app.executable, names = _names(game, app.name, more)
    app.copy(runtime / "godot", f"MacOS/{app.executable}")
    pack = app.resources / f"{app.executable}.pck"
    for name in names:
        # The game looks for them beside its program (some versions in Resources). They are only links there: codesign
        # keeps the signature of a data file in MacOS in extended attributes, where it is easily lost.
        _copy(app, game.folder / name, app.resources / name)
        (app.macos / name).symlink_to(f"../Resources/{name}")
    app.info["NSHighResolutionCapable"] = facts["every_pixel"]
    if facts["microphone"]:
        app.info["NSMicrophoneUsageDescription"] = "The game uses the microphone."
    with Pack(facts["pack"]) as source:
        for name in facts["icons"]:
            app.icon(_picture(source, name))
        if game.exe and not facts["default_icon"]:
            app.icon(game.exe)
        for name in facts["picture"]:
            app.icon(_picture(source, name))
    app.icon(game.exe or runtime / "icon.icns")
    return pack


def _copy(app, src, dst):
    """app.copy(), but without what can't be copied. It is an ordinary copy then: a clone is always the whole folder."""
    without, top = _not_taken(src), os.path.realpath(src)
    if not without:
        app.copy(src, dst)
        return
    try:
        shutil.copytree(top, dst, symlinks=True, ignore=lambda here, names: [
            name for name in names if os.path.relpath(os.path.join(here, name), top) in without])
    except shutil.Error as exc:  # one line for every file
        path, _copy_of_it, why = exc.args[0][0]
        raise TransferError(f"{shown(path)} couldn't be copied: {reason(why)}", str(exc)[:5000]) from None
    unlock(dst)
    macapp.own_links(dst)


def _picture(pack, name):
    """An icon file from the pack; other kinds than .icns, .ico and .png are turned into a .png."""
    data = pack.read(name) or b""
    if name.lower().endswith((".icns", ".ico", ".png")):
        return data
    with tempfile.TemporaryDirectory() as folder:
        src, dst = Path(folder) / f"in{Path(name).suffix}", Path(folder) / "out.png"
        src.write_bytes(data)
        size = ["-z", "1024", "1024"] if name.lower().endswith(".svg") else []
        subprocess.run(["/usr/bin/sips", "-s", "format", "png", *size, src, "--out", dst], capture_output=True)
        return dst.read_bytes() if dst.is_file() else b""


def saves(game):
    folder = game.facts["user_folder"]
    return SaveSpec(f"{SUPPORT}/{folder}", windows="%APPDATA%\\" + folder.replace("/", "\\"))


# ---- the test start -------------------------------------------------------------------------------------------------
FAILURES = [
    (r"Failed loading scene: |Couldn't load (the )?main scene", "the first scene can't be loaded"),
    (r"Can't run project: no main scene", "the game has no first scene"),
    (r"Couldn't load project data at path|No main pack|Can't open encrypted pack", "the engine doesn't find the game"),
    (r"Pack version unsupported|Pack created with a newer version", "the engine is too old for this game"),
    (r"handle_crash: Program crashed", "the engine crashed"),
]


def boot(game):
    """With --verbose the engine writes what it starts and, in most versions, the name of every file it loads."""
    facts, minor, markers = game.facts, tuple(game.facts["version"][:2]), []
    if facts["messages"] and facts["header"]:
        if minor > (3, 0):
            markers.append(("engine", r"Godot Engine v\d", "the engine started"))
        markers.append(("graphics", r"^OpenGL ES \d\.\d Renderer: |Using (\w+ )?Device( #\d+)?: ", "it can draw"))
    if facts["messages"] and facts["main_scene"] and not (4, 0) <= minor <= (4, 3):
        names = "|".join(re.escape(name) for name in facts["main_scene"])
        markers.append(("scene", rf"^\s*[Ll]oad(ing)? resource: .*({names})", "the first scene was loaded"))
    # At an app's first start macOS translates its graphics programs for this Mac: 20 seconds on an M4, 54 when it was
    # busy. It keeps the result, so the player doesn't wait for it again.
    slow = minor >= (4, 0) and facts["renderer"] != "gl_compatibility"
    spec = BootSpec(["--verbose"], markers=markers, failures=FAILURES, timeout=180 if slow else 60,
                    picture=_picture_spec(facts, minor), mute_args=["--audio-driver", "Dummy"])
    if minor >= (4, 0):  # everything runs but the graphics, so there is nothing to see and no word about them
        spec.quiet = BootSpec(["--verbose", "--headless"], markers=[m for m in markers if m[0] != "graphics"],
                              failures=FAILURES, screen=False)
    return spec


def _picture_spec(facts, minor):
    """Godot 4 can write what it draws as a film of PNG pictures: 12 seconds of the game, 5 pictures for each."""
    if minor < (4, 0):
        return None
    args = ["--write-movie", "user://game-transfer.png", "--fixed-fps", "5", "--windowed", "--resolution", "1280x720"]
    folder = glob.escape(f"{SUPPORT[2:]}/{facts['user_folder']}")
    return PictureSpec(f"{folder}/game-transfer*", args + (["--quit-after", "60"] if minor > (4, 0) else []),
                       timeout=40 if minor > (4, 0) else 12)


# ---- playing without converting -------------------------------------------------------------------------------------
def run(game, runtime, saves_folder, work):
    """An app in the temporary folder with clones of the pack, or of the .exe with the pack in it, and of what lies
    beside it. The engine finds a pack at the end of any file. No links: a game may write to what is beside its program.
    A folder with saves is there in any case: the checklist promises that, and without it the game would begin anew."""
    app = macapp.AppBuilder(work / f"{game.app_name}.app", game.app_name, game.title, macapp.identifier(ID, game.title))
    pack = _assemble(game, runtime, app, [name for name in _saves_beside(game) if name in game.facts["left_out"]])
    if game.facts["linkable"]:
        app.copy(game.facts["pack"], pack)
    else:
        with Pack(game.facts["pack"]) as source:
            source.write(pack)
    app.finish()
    beside = Beside(app, game, [pack.name, app.executable, "AppIcon.icns"])
    return RunSpec([str(macapp.program(app.path))], cwd=str(app.macos), after=beside.keep)
