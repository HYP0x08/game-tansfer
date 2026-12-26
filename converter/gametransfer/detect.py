"""Which game is it, and which backend converts it? Games are only read, never started.

identify(path) asks every backend. When none knows the game, it names what it is (an engine without a backend, an
installer, a packed file), so that the user gets a reason and not just "unknown". See docs/engine-detection.md.
"""
import struct
import zipfile
from pathlib import Path

from . import engines
from .model import Game, InputError, Source, plain_name, plain_text
from .pe import opened

# names that say nothing about the game: every RPG Maker game's program is called one of these
GENERIC = {"game", "rpg_rt", "nw", "player", "launcher", "start", "main", "app", "application", "project", "project1",
           "untitled", "windows", "win", "win32", "win64", "x64", "www", "release", "build", "index", "electron",
           "easyrpg", "play", "run"}
ARCHIVES = {".zip", ".rar", ".7z", ".lzh", ".lha", ".gz", ".tar", ".xz", ".cab", ".iso", ".001"}
DEPTH = 3  # how many folders deep a game may be inside the chosen one


def generic(name):
    return not name or name.strip().lower() in GENERIC


def app_name(game):
    """The .app's name: the program's own name when it says something, else the title, else the folder's."""
    for name in (game.exe.stem if game.exe else "", game.title, game.folder.name):
        if not generic(name):
            return plain_name(name)
    return plain_name(game.title or game.folder.name)


def identify(path):
    """(Game, backend module). The backend is None for a game that is only recognised; its `problems` say why.
    Raises InputError when the path can't be a game at all."""
    source = Source(path)
    if source.path.suffix.lower() == ".app" and not source.is_file:
        raise InputError("This is a Mac app already. Choose the Windows game: its .exe file or its folder.")
    if source.is_file and source.path.suffix.lower() in ARCHIVES:
        raise InputError(f"{source.path.name} is an archive. Unpack it first, then choose the game's folder.")
    found = _ask(source)
    if not found and not source.is_file:  # an unpacked archive often has the game one or two folders deeper
        inner = _inner(source.folder)
        if len(inner) > 1:
            raise InputError("This folder has more than one game: " + ", ".join(
                str(s.folder.relative_to(source.folder)) for s, _g, _b in inner[:5]) + ". Choose one of them.")
        found = inner[0][1:] if inner else None
    if not found:
        found = recognise(_only_folder(source)), None
    game, backend = found
    game.title = plain_text(game.title) or game.folder.name
    game.app_name = plain_name(game.app_name) if game.app_name else app_name(game)
    return game, backend


def _ask(source):
    for backend in engines.backends():
        game = backend.inspect(source)
        if game:
            return game, backend
    return None


def _inner(folder):
    """[(source, game, backend)] of the games in the folder's subfolders, down to the first level that has any."""
    level = [folder]
    for _ in range(DEPTH):
        level = [p for f in level for p in _folders(f)][:40]
        found = [(source, *hit) for source in map(Source, level) for hit in [_ask(source)] if hit]
        if found:
            return found
    return []


def _only_folder(source):
    """An unpacked archive often is a folder in a folder: go in as long as there is nothing else."""
    for _ in range(DEPTH):
        inner = _folders(source.folder)
        if source.is_file or len(inner) != 1 or source.files() and not _match_any(inner[0]):
            break
        if source.programs() or _match_any(source.folder):
            break
        source = Source(inner[0])
    return source


def _match_any(folder):
    return any(_match(folder, pattern) for _engine, _name, patterns, _advice in SIGNS for pattern in patterns)


def _folders(folder):
    try:
        return sorted(p for p in folder.iterdir() if p.is_dir() and not p.is_symlink() and p.suffix.lower() != ".app"
                      and not p.name.startswith((".", "__MACOSX")))
    except OSError:
        return []


# ---- games no backend converts -------------------------------------------------------------------------------------
# (engine id, name, files or folders of which one is enough, advice). Patterns are relative to the game's folder.
SIGNS = [
    ("gamemaker", "GameMaker", ["data.win"], None),
    ("renpy", "Ren'Py", ["renpy", "game/*.rpa", "game/*.rpyc", "lib/py3-windows-x86_64"],
     "Many Ren'Py games are also published for the Mac; look for a “Mac” download first."),
    ("kirikiri", "KiriKiri", ["*.xp3"], None),
    ("wolf-rpg", "Wolf RPG Editor", ["Data.wolf", "Data/BasicData.wolf", "Data/BasicData/Game.dat"], None),
    ("srpg-studio", "SRPG Studio", ["data.dts", "runtime.rts"], None),
    ("nscripter", "NScripter", ["nscript.dat", "arc.nsa"], None),
    ("unreal", "Unreal Engine", ["Engine/Binaries/Win64", "*/Content/Paks/*.pak"], None),
    ("love", "LÖVE", ["love.dll", "*.love"], None),
    ("xna", "XNA, MonoGame or FNA", ["FNA.dll", "MonoGame.Framework*.dll", "Microsoft.Xna.Framework*.dll"], None),
    ("cocos2d", "Cocos2d-x", ["libcocos2d.dll"], None),
    ("fusion", "Clickteam Fusion", ["mmfs2.dll", "Modules/mmfs2.dll"], None),
    ("air", "Adobe AIR", ["META-INF/AIR/application.xml"], None),
    ("dxlib", "DX Library", ["*.dxa", "DxLib*.dll"], None),
    ("electron", "Electron", ["resources/app.asar", "resources/app/package.json"], None),
    ("nwjs", "NW.js", ["nw.dll", "package.nw"], None),
    ("flash", "Flash", ["*.swf"], None),
    ("java", "Java", ["*.jar"], None),
]
PACKERS = {".enigma1": "Enigma Virtual Box", ".enigma2": "Enigma Virtual Box", ".mpress1": "MPRESS", "upx0": "UPX",
           ".vmp0": "VMProtect", ".themida": "Themida", ".aspack": "ASPack"}
INSTALLERS = [(b"Inno Setup Setup Data", "Inno Setup"), (b"Nullsoft.NSIS.exehead", "NSIS"), (b"NullsoftInst", "NSIS"),
              (b"InstallShield", "InstallShield")]
XP3 = b"XP3\r\n \n\x1a\x8bg\x01"


def recognise(source):
    """A Game that can't be converted (support "recognized"), with the plain reason in `problems`."""
    programs = source.programs()
    exe = source.path if source.is_file and source.path.suffix.lower() == ".exe" else programs[0] if programs else None
    looked = _program(exe) if exe else {}
    title = looked.get("title") or (exe.stem if exe and not generic(exe.stem) else source.folder.name)

    def game(engine, name, problem, evidence=()):
        return Game(engine=engine, engine_name=name, title=title, folder=source.folder, exe=exe, support="recognized",
                    problems=[problem], evidence=list(evidence), company=looked.get("company"))

    if looked.get("installer"):
        return game("installer", f"an installer ({looked['installer']})",
                    f"{exe.name} is an installer, not the game itself. Install or unpack it on Windows (or with a tool "
                    "such as innoextract), then choose the folder with the installed game.")
    if looked.get("packer") == "Enigma Virtual Box":
        return game("packed", "a packed program (Enigma Virtual Box)",
                    f"{exe.name} has the whole game packed into one file with Enigma Virtual Box, so its engine can't "
                    "be seen. Choose the unpacked game: a folder with the .exe and its data files.")
    for engine, name, patterns, advice in SIGNS:
        hit = next((p for pattern in patterns for p in _match(source.folder, pattern)), None)
        if hit is None and engine == looked.get("engine"):
            hit = exe
        if hit is not None:
            return game(engine, name, f"This is a game made with {name}. Game Transfer can't convert those yet."
                        + (f" {advice}" if advice else ""), [f"it has {hit.relative_to(source.folder)}"])
    if exe is None:
        packed = [p.name for p in source.files() if p.suffix.lower() in ARCHIVES]
        raise InputError(f"There is only an archive here ({packed[0]}). Unpack it first, then choose the game's folder."
                         if packed else
                         "No Windows game was found here. Choose the game's .exe file or the folder it is in.")
    if not looked:
        raise InputError(f"{exe.name} is not a Windows program, or it is damaged.")
    packer = f" It is packed with {looked['packer']}, which hides what is inside." if looked.get("packer") else ""
    return game("unknown", "an unknown engine",
                f"The engine {exe.name} was made with wasn't recognised, so it can't be converted.{packer} If the game "
                "has more files than this one, choose its whole folder.")


def _match(folder, pattern):
    try:
        return sorted(folder.glob(pattern))[:1]
    except OSError:
        return []


def _program(exe):
    """What the program itself tells: title, company, packer, installer, engine. Empty when it isn't one."""
    program = opened(exe)
    if not program:
        return {}
    with program:
        version, out = program.version(), {"machine": program.machine}
        name = version.get("ProductName") or version.get("FileDescription")
        out["title"] = None if generic(name) else name
        out["company"] = version.get("CompanyName")
        out["packer"] = next((PACKERS[s[0].lower()] for s in program.sections if s[0].lower() in PACKERS), None)
        head, end = program.data[:1 << 20], program.end
        tail = program.data[end:end + (1 << 16)]
        out["installer"] = next((tool for sign, tool in INSTALLERS if sign in head or sign in tail), None)
        if XP3 in tail or program.data.find(XP3, 0, 1 << 24) >= 0:
            out["engine"] = "kirikiri"
        elif any(name.startswith("love") for name in program.imports()) or _zip_has(exe, "main.lua"):
            out["engine"] = "love"
        return out


def _zip_has(path, name):
    """Is there a zip file at the end of the program with this file in it?"""
    try:
        with zipfile.ZipFile(path) as z:
            return name in z.namelist()
    except (zipfile.BadZipFile, OSError, struct.error, ValueError, NotImplementedError):
        return False
