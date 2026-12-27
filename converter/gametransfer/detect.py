"""Which game is it, and which backend converts it? Games are only read, never started.

identify(path) asks every backend. When none knows the game, it names what it is (an engine without a backend, an
installer, a packed file), so that the user gets a reason and not just "unknown". See docs/engine-detection.md.
"""
import os
import re
import struct
import unicodedata
import zipfile
from fnmatch import fnmatchcase
from itertools import islice
from pathlib import Path

from . import engines, filenames
from .language import remember
from .model import Game, InputError, Source, plain_name, plain_text
from .pe import is_old, opened

# Words that say nothing about the game: the program of every RPG Maker game is called Game.exe, that of many Chinese
# ones 开始游戏.exe ("start the game"), and a game that never got a title is 無題. In square brackets: the simplified,
# traditional and Japanese forms.
GENERIC = re.compile(
    r"rpg_rt|easyrpg|application|app|launcher|launch|player|play|games?|start(er)?|run|main|project|untitled|new|my|"
    r"windows|win|release|build|index|electron|www|nw(\.?js)?|exe|(32|64)[ _-]?bit|x(?=32|64|86)|"
    r"rpg|maker|title|no ?name|test|demo|"
    r"[开開]始|[启啟啓起][动動]器?|[运運]行|[执執]行|実行|[进進]入|打[开開]|[游遊][戏戲]|主程[序式]|"
    r"[无無][标標]?[题題]|未命名|新[建規]|新しい|工程|[项項]目|[专專]案|[标標][题題]|[测測][试試]|"
    r"ゲーム|スタート|プレイ|本体|プロジェクト|ツクール|タイトル|テスト|"
    r"게임|시작|실행|플레이|제목 ?없음|새|프로젝트|테스트")
VERSION = re.compile(r"v(er(sion)?)?(?=[ ._]*\d)")
ARCHIVES = {".zip", ".zipx", ".z01", ".rar", ".r00", ".7z", ".001", ".lzh", ".lha", ".cab", ".arj", ".ace", ".alz",
            ".egg", ".sit", ".sitx", ".tar", ".gz", ".tgz", ".bz2", ".tbz", ".xz", ".txz", ".zst",
            ".iso", ".mdf", ".mds", ".nrg", ".cue", ".ccd", ".img", ".dmg"}
SHORTCUTS = {".lnk", ".url"}
ALIAS = re.compile(rb"book\0\0\0\0mark\0\0\0\0")  # how the file of a Finder alias begins, whatever it is called
ESCAPED = re.compile(r"\\(\\|[23][0-7][0-7])")  # what Finder writes for a letter that is no text for it
DEPTH = 3  # how many folders deep a game may be inside the chosen one
MANY = 400  # how many folders are looked at on each of these levels
SHARED = {"desktop", "documents", "downloads", "public", "shared", "桌面", "文稿", "下载"}  # everything lies there
STRAY = {"*.jar", "*.swf", "*.love"}  # files that lie about in Downloads: one belongs to a program with the same name


def generic(name):
    """Does a name say nothing about the game, like "Game_x64 (1)"? A number alone may be a title."""
    rest, words = GENERIC.subn(" ", unicodedata.normalize("NFKC", name or "").lower())
    rest = VERSION.sub(" ", rest)
    return not any(map(str.isalpha, rest)) and (words > 0 or not any(map(str.isdigit, rest)))


def app_name(game):
    """The .app's name: the program's own name when it says something, else the title, else the folder's. When the
    program that unpacked the game has garbled a name, the right one counts, or nothing when that can't be found out."""
    own, folder = (filenames.readable(name, game.facts) for name in (game.exe.stem if game.exe else "", game.folder.name))
    for name in (own, game.title, folder):
        if not generic(name):
            return plain_name(name)
    return plain_name(game.title or game.folder.name)


def identify(path):
    """(Game, backend module). The backend is None for a game that is only recognised; its `problems` say why.
    Raises InputError when the path can't be a game at all."""
    source, complete = Source(path), True
    if source.path.suffix.lower() == ".app" and not source.is_file:
        raise InputError("This is a Mac app already. Choose the Windows game: its .exe file or its folder.")
    if source.is_file and source.path.suffix.lower() in ARCHIVES:
        raise InputError(f"{source.path.name} is an archive. Unpack it first, then choose the game's folder.")
    if source.is_file and source.path.suffix.lower() == ".msi":
        raise InputError(f"{source.path.name} is an installer, not the game itself. Install it on Windows, then choose "
                         "the folder with the installed game.")
    found = _ask(source)
    if not found or found[0].problems:
        source.check()
    if not found and not source.is_file:  # an unpacked archive often has the game one or two folders deeper
        inner, complete = _inner(source.folder)
        if len(inner) > 1:
            names = some([str(s.folder.relative_to(source.folder)) for s, _g, _b in inner], 5)
            raise InputError(f"This folder has more than one game: {names}. Choose one of them.")
        found = inner[0][1:] if inner else None
    if not source.is_file or found and found[0].whole_folder or "\\" in source.path.name:
        _check_folders(*(found[0].folder, found[0].facts) if found else (source.folder, {}))
    if not found:
        try:
            found = recognise(_only_folder(source)), None
        except InputError:
            if complete:
                raise
            raise InputError("This folder has too many folders to look through. Choose the game's own "
                             "folder.") from None
    game, backend = found
    game.title = plain_text(game.title)
    if game.title in ("", game.folder.name):
        game.title = filenames.readable(game.folder.name, game.facts) or game.folder.name
    game.app_name = plain_name(game.app_name) if game.app_name else app_name(game)
    remember(game.title, game.app_name, game.folder, game.exe)
    return game, backend


def some(names, most=3):
    """The first of these names, for a message: "a, b, c and 7 more"."""
    remember(*names[:most])
    return ", ".join(names[:most]) + (f" and {len(names) - most} more" if len(names) > most else "")


def _check_folders(folder, facts):
    """Some programs for Windows write "www\\data\\Map001.json" into an archive. Finder makes one file of that, right in
    the game's folder. (A game that was played on this Mac before may have left one or two such files.) In a garbled
    name it can be the half of a character: 表 is ï\\ there."""
    wrong = [name for name in Source.names(folder) if "\\" in ESCAPED.sub("", filenames.place(name, facts))]
    wrong = [name for name in wrong if not os.path.isdir(folder / name.split("\\")[0])]
    if len(wrong) > 2:
        raise InputError(f"The files of this game aren't in their folders: one is called {wrong[0]}. The program that "
                         "unpacked the game can't read this kind of archive. Unpack it again with another program, for "
                         "example The Unarchiver.")


def game_at(folder):
    """(game, backend) of the game whose files are directly in this folder, or None."""
    return _ask(Source(folder)) if os.path.isdir(folder) else None


def inside_a_game(folder):
    """Is this folder a Windows game's, or in one (www/save)? One that only has a single .exe isn't, and neither is the
    folder for downloads when a Godot game lies there. Where a link leads counts, not what it is called."""
    folder = Path(os.path.realpath(folder))
    for place in (folder, *list(folder.parents)[:2]):
        hit = game_at(place)
        if hit and (hit[0].whole_folder or place.name.lower() not in SHARED and
                    any(name.lower().endswith(".pck") for name in Source.names(place))):
            return True
    return False


def _ask(source):
    """(game, backend) or None. A chosen program that is a whole game itself isn't the one whose files lie around it."""
    around = None
    for backend in engines.backends():
        try:
            game = backend.inspect(source)
        except PermissionError:  # the user is told when it is the chosen folder (Source.check)
            continue
        if game and not (source.is_file and game.whole_folder):
            return game, backend
        around = around or game and (game, backend)
    return around


def _inner(folder):
    """([(source, game, backend)] of the games in the folder's subfolders, down to the first level that has any;
    whether every folder was looked at)"""
    level, complete = [folder], True
    for _ in range(DEPTH):
        level = list(islice((p for f in level for p in _folders(f)), MANY + 1))
        complete = complete and len(level) <= MANY
        found = [(source, *hit) for source in map(Source, level[:MANY]) for hit in [_ask(source)] if hit]
        if found:
            return found, True
    return [], complete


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
    return [p for p in map(folder.joinpath, Source.names(folder)) if os.path.isdir(p) and not os.path.islink(p)
            and p.suffix.lower() != ".app" and not p.name.startswith((".", "__MACOSX"))]


# ---- games no backend converts -------------------------------------------------------------------------------------
# (engine id, name, files or folders of which one is enough, advice). Patterns are relative to the game's folder and fit
# in any case.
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
    ("nwjs", "NW.js", ["nw.dll", "package.nw"],
     "Only those can be converted whose package.json names a page in the game's own folder. If that file is missing "
     "here, copy or unpack the whole game again."),
    ("flash", "Flash", ["*.swf"], None),
    ("java", "Java", ["*.jar"], None),
]
PACKERS = {".enigma1": "Enigma Virtual Box", ".enigma2": "Enigma Virtual Box", ".mpress1": "MPRESS", "upx0": "UPX",
           ".vmp0": "VMProtect", ".themida": "Themida", ".aspack": "ASPack"}
INSTALLERS = [(b"Inno Setup Setup Data", "Inno Setup"), (b"Nullsoft.NSIS.exehead", "NSIS"), (b"NullsoftInst", "NSIS"),
              (b"InstallShield", "InstallShield")]
XP3 = b"XP3\r\n \n\x1a\x8bg\x01"
# What stands behind the program in a self-extracting archive: 7-Zip (often after its settings), RAR, LZH, CAB
UNPACKS_ITSELF = re.compile(rb"7z\xbc\xaf\x27\x1c|Rar!\x1a\x07|\A..-lh[0-9a-z]-|\AMSCF\0\0\0\0", re.S)


def recognise(source):
    """A Game that can't be converted (support "recognized"), with the plain reason in `problems`."""
    if source.is_file and _is_shortcut(source.path):
        raise InputError(f"{source.path.name} only leads to the game. Choose the game's own .exe file.")
    programs = [(p, _program(p)) for p in source.programs()[:20]]
    exe, looked = min(programs, key=lambda p: (not p[1], bool(_closed(*p))), default=(None, {}))
    title = looked.get("title") or (exe.stem if exe and not generic(exe.stem) else source.folder.name)

    def game(engine, name, problem, evidence=(), whole=not source.is_file):
        return Game(engine=engine, engine_name=name, title=title, folder=source.folder, exe=exe, support="recognized",
                    whole_folder=whole, problems=[problem], evidence=list(evidence), company=looked.get("company"))

    closed, signs = _closed(exe, looked), SIGNS
    if source.is_file:  # what the chosen program is counts more than the files around it
        if closed:
            return game(*closed)
        signs = sorted(SIGNS, key=lambda sign: sign[0] != looked.get("engine"))
    for engine, name, patterns, advice in signs:
        pattern, hit = next(((p, hit) for p in patterns for hit in [_sign(source, p)] if hit), ("*", None))
        if hit is None and engine == looked.get("engine"):
            hit = exe
        if hit is not None:  # a file with any name, like *.xp3, may have nothing to do with a chosen program
            return game(engine, name, f"This is a game made with {name}. Game Transfer can't convert those yet."
                        + (f" {advice}" if advice else ""), [f"it has {hit.relative_to(source.folder)}"],
                        not source.is_file or not pattern.startswith("*"))
    if closed:
        return game(*closed)
    if exe is None:
        packed = [p.name for p in source.files() if p.suffix.lower() in ARCHIVES and not source.is_file]
        raise InputError(f"There is only an archive here ({packed[0]}). Unpack it first, then choose the game's folder."
                         if packed else
                         "No Windows game was found here. Choose the game's .exe file or the folder it is in.")
    if not looked and is_old(exe):
        raise InputError(f"{exe.name} is a program for MS-DOS or Windows 3.1. Game Transfer can't convert those. DOSBox "
                         "can play many of them.")
    if not looked:
        raise InputError(f"{exe.name} is not a Windows program, or it is damaged.")
    if looked["cut"]:
        return game("unknown", "an unknown engine", f"{exe.name} isn't complete, so its engine can't be recognised. "
                                                    "Download the game again.")
    packer = f" It is packed with {looked['packer']}, which hides what is inside." if looked.get("packer") else ""
    return game("unknown", "an unknown engine",
                f"The engine {exe.name} was made with wasn't recognised, so it can't be converted.{packer}"
                + (" If the game has more files than this one, choose its whole folder." if source.is_file else ""))


def _closed(exe, looked):
    """(engine, name, problem) of a program that keeps the whole game inside itself, else None."""
    if looked.get("installer"):
        return "installer", f"an installer ({looked['installer']})", (
            f"{exe.name} is an installer, not the game itself. Install or unpack it on Windows (or with a tool "
            "such as innoextract), then choose the folder with the installed game.")
    if looked.get("archive"):
        return "archive", "a self-extracting archive", (
            f"{exe.name} is a self-extracting archive, not the game itself. Unpack it first, with The Unarchiver for "
            "example or by opening it on Windows, then choose the game's folder.")
    if looked.get("packer") == "Enigma Virtual Box":
        return "packed", "a packed program (Enigma Virtual Box)", (
            f"{exe.name} has the whole game packed into one file with Enigma Virtual Box, so its engine can't "
            "be seen. Choose the unpacked game: a folder with the .exe and its data files.")
    return None


def _is_shortcut(path):
    if path.suffix.lower() in SHORTCUTS:
        return True
    try:
        with open(path, "rb") as f:
            return bool(ALIAS.match(f.read(16)))
    except OSError:
        return False


def _sign(source, pattern):
    """What shows the engine. Beside a chosen file there may be files of other games, so one with any name only counts
    when it is the chosen file itself, or when the chosen program can't well be without it."""
    if source.is_file and pattern.startswith("*") and source.path.suffix.lower() != ".exe":
        return source.path if fnmatchcase(source.path.name.lower(), pattern.lower()) else None
    if source.is_file and pattern in STRAY:
        return source.find(source.path.stem + pattern[1:])
    return _match(source.folder, pattern)


def _match(folder, pattern):
    """The first file or folder that fits the pattern, or None."""
    first, _, rest = pattern.lower().partition("/")
    for name in Source.names(folder):
        if fnmatchcase(name.lower(), first):
            hit = _match(folder / name, rest) if rest else folder / name
            if hit:
                return hit
    return None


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
        out["cut"] = end > len(program.data) + 4096  # packers may round the size of the last section up
        tail = program.data[end:end + (1 << 16)]
        out["installer"] = next((tool for sign, tool in INSTALLERS if sign in head or sign in tail), None)
        out["archive"] = bool(UNPACKS_ITSELF.search(tail)) or "CABINET" in program.resource_names(10) or any(
            name.lower().endswith(".exe") for name in _zipped(exe))
        if XP3 in tail or program.data.find(XP3, 0, 1 << 24) >= 0:
            out["engine"] = "kirikiri"
        elif any(name.startswith("love") for name in program.imports()) or "main.lua" in _zipped(exe):
            out["engine"] = "love"
        return out


def _zipped(path):
    """The names in the zip file at the end of the program, if there is one."""
    try:
        with zipfile.ZipFile(path) as z:
            return z.namelist()
    except (zipfile.BadZipFile, OSError, struct.error, ValueError, NotImplementedError):
        return []
