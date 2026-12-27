"""Where a converted game keeps its saves, and keeping them somewhere else.

    python3 -m gametransfer.saves <converted .app or Windows game> [--move-to FOLDER | --default | --use FOLDER] [--json]

An engine looks for its saves in one folder (SaveSpec.folder, in the app's Info.plist). To keep them elsewhere (another
disk, a synced folder), that folder becomes a link to the new place. That works the same for every engine, needs no
new conversion and leaves the signed app alone.

Saves are never deleted or overwritten: what gives way gets another name (folders.py). In the folder the user chooses,
every game gets a folder of its own: RPG Maker games all call their saves file1.rpgsave, and two games in one folder
would overwrite each other. The rules, and why they are like that: docs/saves.md.
"""
import ctypes
import fcntl
import hashlib
import json
import os
import re
import shutil
import sys
import traceback
from contextlib import contextmanager
from pathlib import Path

from . import cancel, folders
from .cli import command, launcher, parser, typed
from .folders import IN_ICLOUD, OURS, ignored, saved, saved_at
from .language import any_terminal, print_json, remember, translate
from .model import InputError, TransferError, disk_gone, not_allowed, plain_name, reason
from .paths import expand, inside, plain, same, shown, spot, unlock

UNKNOWN = "This game doesn't say where it keeps its saves, so they can't be kept in another folder."
SUPPORT = "~/Library/Application Support/"
BASE = SUPPORT + "Game Transfer/Saves"
SHARED = {"Godot", "Godot/app_userdata", "Game Transfer", "Game Transfer/Saves"}  # below SUPPORT: not one game's own
OWNERS = OURS + ".json"  # in a folder the user chose: which game each folder in there belongs to
LEFT = BASE + "/.left-behind.json"  # on this Mac: {game: what its saves were like when it went on elsewhere}
# RPG Maker's. MV, MZ, 2000 and 2003 look for these right in the save folder. In XP, VX and VX Ace each game's scripts
# decide how its saves are called and whether they are in a folder of their own ("Saves/Save01.rvdata2")
SCRIPTED = re.compile(r"(save|セーブ|存档|存檔).*\.(rxdata|rvdata2?|sav|save|dat)$", re.I)
SAVE_FILE = re.compile(r"\.(rpgsave|rmmzsave|lsd)$|" + SCRIPTED.pattern, re.I)
SAVE_FOLDER = re.compile(r"saves?([ _-]?(data|files?|games?))?|セーブ(データ)?|存档|存檔", re.I)  # what they call that one
# What games write when somebody only tried them: the volume, the window, the keys. That's no progress
SETTINGS = re.compile(r"(config|setting|option|volume|keybind).*|.*\.(ini|cfg|conf)|mkxp\.json", re.I)
GAME_FILES = (".exe", ".dll", ".pck", ".html", ".app", ".ldb", ".lmt", ".rgssad", ".rgss2a", ".rgss3a")
GAME_FOLDERS = {"data", "graphics", "audio", "js", "img"}  # two of them are a game
# "Ver1.02" at the end of a title. A plain number stays: "Quest 2" is another game than "Quest".
VERSION = re.compile(r"[\s_(\[（【-]*(?<![A-Za-z])v(er(sion)?)?\.?\s*\d+([._]\d+)*[a-z]?[\s)\]）】]*$", re.I)


def default_folder(game):
    """For engines that can keep saves anywhere: a folder with the game's title. The program's name won't do: many games
    call it "Start Game", and two of them would overwrite each other's saves. The title's version number is left out,
    so that a game's next version finds the saves."""
    from .detect import generic
    title = VERSION.sub("", game.title or "")
    return f"{BASE}/{plain_name(title) if not generic(title) else game.app_name or plain_name(game.title)}"


def look(folder, home=None):
    """What there is now. folder: SaveSpec.folder. "problem" says why the saves can't be used, if that is so."""
    place = expand(folder, home)
    linked = os.path.islink(place)
    location = Path(os.path.join(place.parent, os.readlink(place))) if linked else place
    where = shown(location, home)
    out = {"folder": str(folder), "location": str(location), "custom": linked, "exists": True, "reachable": True,
           "readable": True, "files": 0, "problem": None}
    try:
        os.listdir(location)
    except PermissionError:  # macOS keeps programs out of some folders until the user allows it
        return dict(out, readable=False, problem=str(not_allowed(where)))
    except OSError:
        if not linked:
            return dict(out, exists=False)  # the game makes it
        problem = f"The folder with the saves, {where}, isn't there any more. Move it back or give it its old name " \
                  "again, choose it where it is now, or go back to the normal place."
        if not os.path.isdir(location.parent):
            problem = f"The saves are in {where}, which can't be reached now. Connect that disk, or go back to the " \
                      "normal place."
        return dict(out, exists=False, reachable=False, problem=problem)
    return dict(out, files=len(saved(location)))


def _usable(now):
    """Raise InputError when the present saves can't be used: then nothing is moved."""
    if now["problem"]:
        raise InputError(now["problem"])


# ---- choosing the folder -------------------------------------------------------------------------------------------
def own_folder(chosen, name, now):
    """The game's folder inside the one the user chose, or that one itself when it is this game's already. now: what
    look() found; its "folder" tells games with the same name apart. A folder of another game is never used, and nothing
    is put into it. Neither is one that isn't known, which may be the Windows game itself, unless it looks like saves of
    this game."""
    folder = now["folder"]

    def free(place):
        owner = _owner(place)
        return not _holds_others(place, folder) and (_key(owner) == _key(folder) if owner else
                                                     not _used(place) or _looks_like_saves(place, now))
    top = chosen
    for place in (chosen, *chosen.parents):
        owner = _owner(place)
        if owner and _key(owner) == _key(folder) and free(place):
            return place  # this game's, or something in it
        if owner:
            top = place.parent
    owners = _owners(top)
    listed = [place for place in _folders(top) if _key(place.name) in owners and _key(owners[_key(place.name)]) ==
              _key(folder) and free(place)] if owners else []  # the folder may have any name
    if listed:
        return min(listed, key=lambda place: (not saved(place), _key(place.name) != _key(name)))
    beside = _owners(top.parent)
    if not now["reachable"] or any(_key(beside[one]) == _key(folder) and not (top.parent / one).exists() for one in beside):
        for place in (top, top / Path(now["location"]).name):  # the lost folder: moved here, or under another name
            if not os.path.ismount(place) and _used(place) and _looks_like_saves(place, now) and free(place):
                return place
    if _key(top.name) == _key(name) and not os.path.ismount(top) and free(top):
        return top
    new, number = top / name, 2
    while not free(new):
        new, number = top / f"{name} ({number})", number + 1
    return new


def _key(name):
    return plain(name).casefold()


def _folders(top):
    try:
        return [top / name for name in sorted(os.listdir(top)) if os.path.isdir(top / name)]
    except OSError:
        return []


def _used(place):
    """Is there anything? A folder that can't be read counts."""
    try:
        return os.path.lexists(place) and any(not ignored(name) for name in os.listdir(place))
    except OSError:
        return True


def _looks_like_saves(place, now):
    """Someone copied or moved saves there by hand: files called like RPG Maker's or like the ones this game has now,
    Godot's logs or caches, or a folder called like the one that is missing now. RPG Makers older than MV keep the saves
    in the game's folder, so there must not be a game."""
    def names(folder):
        try:
            return {IN_ICLOUD.sub(r"\1", plain(name).lower()) for name in os.listdir(folder) if not ignored(name)}
        except OSError:
            return set()
    there, current = names(place), Path(now["location"])
    known = {name for name in there & names(current) if os.path.isfile(current / name)}
    lost = not now["reachable"] and _key(current.name) == _key(place.name)
    return not _has_a_game(there) and (lost or bool(known) or any(_called(SAVE_FILE, name, now) for name in there) or
                                       bool(there & {"logs", "shader_cache"}) and folders.has_caches(place))


def _called(pattern, name, now):
    """Is a file called like RPG Maker's saves? "save1.dat" only says so for a game that can be one of these."""
    return bool(pattern.search(plain(name))) and (
        _known_names(now) or not name.lower().endswith((".sav", ".save", ".dat")))


def _known_names(now):
    """Is it known how this game's saves are called? The other engines, which have a place of their own, leave that to
    the game."""
    return _key(now["folder"]).startswith(_key(BASE) + "/")


def _has_a_game(names):
    return any(name.endswith(GAME_FILES) for name in names) or len(GAME_FOLDERS & set(names)) > 1


def _owners(chosen):
    """{name of a folder in there: the SaveSpec.folder of its game}, as _remember() wrote it."""
    return {_key(name): folder for name, folder in _read(chosen / OWNERS).items() if isinstance(folder, str)}


def _owner(place):
    """Whose folder is it, as far as the list beside it says?"""
    return _owners(place.parent).get(_key(place.name))


def _holds_others(place, folder):
    """Do other games have their folders in this one? Then it must not become one game's own."""
    owners = _owners(place)
    return bool(owners) and any(_key(owners.get(_key(inner.name), folder)) != _key(folder) for inner in _folders(place))


def _remember(new, folder):
    """In the chosen folder: whose folder this is. (When that can't be written, only the link that leads there tells.)"""
    _write(new.parent / OWNERS, dict(_owners(new.parent), **{_key(new.name): folder}))


def _read(file):
    try:
        found = json.loads(file.read_text(encoding="utf-8"))
        return found if isinstance(found, dict) else {}
    except (OSError, ValueError):
        return {}


def _write(file, content):
    draft = file.with_name(f"{file.name}-{os.getpid()}")
    with cancel.later():
        try:
            file.parent.mkdir(parents=True, exist_ok=True)
            draft.write_text(json.dumps(content, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
            os.replace(draft, file)
        except OSError:
            try:
                draft.unlink()
            except OSError:
                pass


def _place(folder, home=None):
    """SaveSpec.folder on this Mac. A link takes its place when the saves move, so it has to be one game's own."""
    inner = folder[len(SUPPORT):]
    if not folder.startswith(SUPPORT) or inner in SHARED or any(part in ("", ".", "..") for part in inner.split("/")):
        raise InputError("The saves of this game can't be moved: it keeps them in a folder that isn't its own.")
    return expand(folder, home)


def _absolute(path):
    """The path as it can stand in a link. (".." can't just be taken out: behind a link it leads somewhere else.)"""
    path = expand(path).absolute()
    return Path(os.path.realpath(path)) if ".." in path.parts else path


def _writable(folder):
    """Raise InputError when `folder` can't be made or written to. Leaves nothing behind."""
    there = folder
    while not os.path.lexists(there) and there != there.parent:
        there = there.parent
    probe = there / f"{OURS}-{os.getpid()}"
    try:
        with cancel.later():
            probe.write_bytes(b"")
            probe.unlink()
    except OSError as exc:
        raise disk_gone(folder) or InputError(f"Saves can't be kept in {shown(folder)}: {reason(exc)}.") from None


def _is_kept(chosen):
    """Is this one of the folders that gave way? Whoever chooses it wants the saves in it."""
    chosen = _absolute(chosen)
    return bool(folders.KEPT.search(chosen.name)) and os.path.isdir(chosen) and bool(saved(chosen))


def check(folder, chosen, name, home=None, avoid=None):
    """Raise InputError when the saves can't be kept in `chosen`. avoid: the folder of the Windows game. Returns (the
    game's own folder in it, what there is now)."""
    from . import detect
    if not str(chosen).strip():
        raise InputError("Choose a folder for the saves.")
    chosen, place, now = _absolute(chosen), _place(folder, home), look(folder, home)
    old = Path(now["location"])
    if _is_kept(chosen):  # move() goes on with a copy of them
        _usable(now)
        return old, now
    if spot(chosen) in (spot(place), spot(place.parent)):
        return place, now
    if now["custom"] and now["reachable"] and (same(old.parent, chosen) or inside(chosen, old)):
        return old, now
    if any(part.lower().endswith(".app") for part in (*chosen.parts, *Path(os.path.realpath(chosen)).parts)):
        raise InputError("Choose a folder outside of apps: an app must not change after it was signed.")
    try:
        new = own_folder(chosen, name, now)
    except OSError as exc:
        raise InputError(f"Saves can't be kept in {shown(chosen)}: {reason(exc)}.") from None
    if avoid and inside(new, avoid) or detect.inside_a_game(chosen):
        raise InputError("Choose a folder for the saves outside the game's folder: that one is only read, never "
                         "changed.")
    if inside(new, expand(SUPPORT, home)) or inside(expand(SUPPORT, home), new):
        raise InputError("Choose a folder outside the one where the games normally keep their saves.")
    if now["reachable"] or not saved(new):  # with saves there: the lost folder was found again
        _usable(now)
    _writable(new)
    try:
        saved(new, strict=os.path.isdir(new))
    except OSError:
        raise not_allowed(shown(new, home)) from None
    folders.all_here(new)
    return new, now


def _which(folder, old, new, home=None):
    """What becomes of the saves in `old` when the game uses the folder `new` from now on? "go": they go there. "stay":
    there are others, which are used instead. "same": the same ones are there. "none": there are no saves at all."""
    mine, theirs = folders.names(old), folders.names(new)
    if not mine or not theirs:  # when the player deleted all of them, that is taken along
        return "stay" if theirs else "go" if mine or os.path.lexists(old / folders.DELETED) else "none"
    there = folders.state(new)
    if there == folders.state(old):
        return "same"
    # Those that this Mac left there itself have been played on since. And when a game was only opened on one Mac, its
    # folder has less files than the one with the progress. In all other cases the user has chosen the ones over there
    return "go" if there in _left(folder, home) or mine > theirs else "stay"


def _left(folder, home=None):
    return _read(expand(LEFT, home)).get(_key(folder), [])


def _leave(folder, state, home=None):
    """Note what some saves are like (folders.state), because the game goes on with a copy of them. When they are found
    again one day, and still are like that, the later ones count."""
    left, states = _read(expand(LEFT, home)), _left(folder, home)
    left[_key(folder)] = [one for one in states if one != state][-49:] + [state]
    _write(expand(LEFT, home), left)


# ---- changing it ---------------------------------------------------------------------------------------------------
def _answer(folder, home, moved=0, aside=None, other=None, message=""):
    """moved: how many saves were copied. aside: where the ones until now are. other: saves that differ from the present
    ones and could be used instead (use())."""
    return dict(look(folder, home), moved=moved, kept_aside=str(aside) if aside else None,
                other_saves=str(other) if other else None, message=message)


def move(folder, chosen, name, home=None, avoid=None, last=False):
    """Keep the saves in the game's own folder inside `chosen` from now on. last: the caller's work is done with that, so
    a cancel that comes later is too late."""
    new, now = check(folder, chosen, name, home, avoid)
    if _is_kept(chosen):
        return use(folder, chosen, home)
    place, old, where = _place(folder, home), Path(now["location"]), shown(new, home)
    if spot(place) == spot(new):
        return reset(folder, home)
    if same(new, old):
        return _answer(folder, home, message=f"The saves already are in {where}.")

    def connect():
        _remember(new, folder)
        return folders.link(place, new)
    copied, other = 0, None
    with folders.explained(new):
        unchanged = folders.watch(old, new)
        which = _which(folder, old, new, home)
        if which in ("go", "same"):
            _leave(folder, folders.state(old), home)
        if which == "go":
            with folders.draft(new) as draft:
                copied = folders.copy(old, draft)
                unchanged()
                with cancel.later(last):  # it's done completely or not at all
                    other = folders.replace(draft, new)
                    try:
                        aside = connect()
                    except BaseException:
                        folders.put_back(new, other)
                        raise
        else:
            with cancel.later(last):
                new.mkdir(parents=True, exist_ok=True)  # a game can't make a folder through a link that leads nowhere
                aside = connect()
    aside = aside or (old if now["files"] else None)
    message = f"The game now keeps its saves in {where}."
    if copied:
        message += f" {amount(copied)} moved there; the old copy is still in {shown(aside, home)}."
        if other:
            message += f" The other saves there, last saved {saved_at(other)}, were kept in {shown(other, home)}."
    elif which == "same":
        message += f" The same ones were there already; the old copy is still in {shown(aside, home)}."
    elif which == "stay":
        message = f"The game now uses the {amount(len(saved(new)))} already in {where}, last saved {saved_at(new)}."
        if aside:
            other = aside
            message += f" Its saves until now, last saved {saved_at(aside)}, were kept in {shown(aside, home)}."
    if not other and which in ("go", "none"):
        other = _others_there(_absolute(chosen), new, name, look(folder, home))
        if other:
            message += f" There may be saves of this game in {shown(other, home)}, too. They aren't used."
    return _answer(folder, home, copied, aside, other, message)


def _others_there(chosen, new, name, now):
    """A folder that isn't used because it's not clear whose it is: the chosen one itself, or one with the game's name."""
    for place in (chosen, new.parent / name):
        if not same(place, new) and not _owner(place) and saved(place) and not _has_a_game(
                {one.lower() for one in os.listdir(place)}) and (place != chosen or _looks_like_saves(place, now)):
            return place
    return None


def reset(folder, home=None):
    """Bring the saves back to the normal place."""
    place, now = _place(folder, home), look(folder, home)
    old, where, copied, other = Path(now["location"]), shown(place, home), 0, None
    if not now["custom"]:
        return _answer(folder, home, message=f"The saves already are in the normal place, {where}.")
    message = f"The game keeps its saves in the normal place again, {where}."
    with folders.explained(place):
        if now["reachable"]:
            _usable(now)
            unchanged = folders.watch(old)
            _leave(folder, folders.state(old), home)
            copied, _nothing = folders.fill(place, lambda draft: folders.copy(old, draft), unchanged)
        else:
            folders.fill(place, lambda draft: 0)
            other = next(iter(folders.kept(place)), None)
    if copied:
        message += f" {amount(copied)} copied back; the folder {shown(old, home)} is still there."
    elif not now["reachable"]:
        message += f" The folder {shown(old, home)} can't be reached now, so no saves were copied back."
        if other:
            message += f" The latest copy on this Mac, last saved {saved_at(other)}, is in {shown(other, home)}."
    return _answer(folder, home, copied, old if copied or not now["reachable"] else None, other, message)


def use(folder, source, home=None):
    """Go on with other saves: ones that were kept, those of the Windows game, a backup. A copy of them takes the place of
    the present ones, which are kept as well."""
    if not str(source).strip():
        raise InputError("Choose the folder with the saves.")
    source, now = _absolute(source), look(folder, home)
    _place(folder, home)
    _usable(now)
    old = Path(now["location"])
    if inside(source, old) or inside(old, source):
        raise InputError(f"The present saves are in {shown(old, home)}. Choose the folder with the other ones itself.")
    source, sources, into, doubt = _saves_in(source, now, home)
    where = shown(source, home)

    def copy(draft):
        (draft / into).mkdir(exist_ok=True)
        return folders.copy(source, draft / into) if sources is None else _copy_files(sources, draft)
    with folders.explained(old):
        if sources is None and now["files"] and folders.state(source, into) == folders.state(old):
            return _answer(folder, home, message=f"The saves in {where} are the same as the present ones.")
        unchanged, when = folders.watch(source, old), saved_at(source) if sources is None else None
        copied, aside = folders.fill(old, copy, unchanged)
        _leave(folder, folders.state(source, into) if sources is None else _fingerprint(sources), home)
        if doubt:
            _leave(_doubtful(folder), folders.fingerprint(_scripts_saves(source, now)), home)
    message = f"The game now uses the {amount(copied)} from {where}."
    if when:
        message = f"The game now uses the {amount(copied)} from {where}, last saved {when}."
    if aside and saved(aside):
        message += f" Its saves until now, last saved {saved_at(aside)}, were kept in {shown(aside, home)}."
    return _answer(folder, home, copied, aside, aside, message + doubt)


def _saves_in(source, now, home):
    """(the folder with the saves, the files to take from there or None for all of them, the folder in the save folder
    where they belong or "", what to say when that isn't certain). It is the chosen folder, or the one in it that has
    this game: people choose what they unpacked."""
    from . import detect
    where, into, doubt = shown(source, home), "", ""
    try:
        names = {name.lower() for name in os.listdir(source)}
    except PermissionError:
        raise not_allowed(where) from None
    except OSError:
        raise disk_gone(source) or InputError(f"{where} isn't a folder that can be read.") from None
    whole = _is_kept(source) or _key(_owner(source) or "") == _key(now["folder"])  # it was the save folder itself
    found = detect.game_at(source)
    inner = [] if found or whole else _games_in(source)
    mine = [hit for hit in inner if _key(_folder_of(*hit)) == _key(now["folder"])]
    beside = _beside(source, now, mine) if inner else []
    if len(mine) == 1 and not beside and _came_with(*mine[0]):
        found = mine[0]
    if found:  # the older RPG Makers keep the saves among the game's own files
        source, sources = found[0].folder, _came_with(*found)
        own = [] if sources else _own_save_folders(source, now)
        if len(own) == 1:
            source, sources, into = own[0], None, own[0].name
    elif beside:
        sources = beside
    else:
        fitting = {""} if whole else _save_folders_in(source, now, home)
        # with a game in there, all of it can't be taken. And what other engines' saves are called isn't known
        mixed = inner and ("" in fitting or not fitting and not _known_names(now))
        if mixed or _has_a_game(names) or folders.too_big(source):
            raise InputError(f"{where} has more than saves in it. Choose the folder that only has the saves.")
        better = sorted(fitting) or [str(hit[0].folder.relative_to(source)) for hit in inner if _came_with(*hit)]
        if better and "" not in better:
            remember(*better)
            raise InputError(f"The saves aren't in {where} itself, but in a folder in it. Choose the right one: "
                             f"{', '.join(better[:5])}.")
        sources = None if saved(source) and not inner else []
        if sources is None and not whole:
            into, doubt = _depth(source, now, home)
    if sources == []:
        raise InputError(f"There are no saves in {where}.")
    return source, sources, into, doubt


def _games_in(source):
    """[(game, backend)] in the folders of this one, with the names that they have when they are chosen themselves."""
    from . import detect
    out = []
    for _source, game, _backend in detect._inner(source)[0]:
        try:
            out.append(detect.identify(game.folder))
        except InputError:  # it was unpacked wrongly, for example
            out.append((game, None))
    return out


def _folder_of(game, backend):
    spec = backend.saves(game) if backend and not game.problems else None
    return spec.folder if spec else ""


def _came_with(game, backend):
    """The saves among the files of a Windows game."""
    spec = backend.saves(game) if backend else None
    return spec.seed if spec else []


def _beside(source, now, mine):
    """The save files right in a folder that has games as well. mine: this game, if it's there; it may show which of
    RPG Maker's names are the right ones."""
    kinds = {path.suffix.lower() for hit in mine for path in _came_with(*hit)}
    return [source / name for name in sorted(os.listdir(source))
            if not ignored(name) and _called(SAVE_FILE, name, now) and os.path.isfile(source / name) and
            (not kinds or os.path.splitext(name)[1].lower() in kinds)]


def _own_save_folders(place, now):
    """The folders in there that are called "Saves" and have saves that a game's scripts can have put there."""
    return [folder for folder in _folders(place)
            if SAVE_FOLDER.fullmatch(plain(folder.name)) and _scripted(folder, now)]


def _scripted(folder, now):
    return any(path.parent == folder for _name, path in _scripts_saves(folder, now))


def _scripts_saves(folder, now):
    """[(name, path)] of the saves that a game's scripts can have put there."""
    return [(path.relative_to(folder), path) for path in saved(folder) if _called(SCRIPTED, path.name, now)]


def _doubtful(folder):
    """The name in LEFT for copies of which nobody knew whether the game finds them."""
    return f"{folder}/?"


def _within(now, home):
    """In which folders of the save folder this game's scripts put its saves ("": right in it). Empty when that isn't
    known: there are none, or only a copy that may be in the wrong place, and the game never saved over it."""
    files = _scripts_saves(Path(now["location"]), now)
    try:
        if files and folders.fingerprint(files) in _left(_doubtful(now["folder"]), home):
            return set()
    except OSError:  # they stay, whatever they are
        pass
    return {_key(name.as_posix()).rpartition("/")[0] for name, _path in files}


def _depth(source, now, home):
    """Do saves from this folder belong right into the save folder, or into one in it that is called "Saves" as well?
    Returns (its name or "", what to say when nothing tells)."""
    from . import detect
    name, within, below = source.name, _within(now, home), _own_save_folders(source, now)
    if not _scripted(source, now):
        if within or not below:
            return "", ""
        remember(below[0].name)
        return "", f" If the game doesn't find them, choose the folder {below[0].name} in there instead."
    if not SAVE_FOLDER.fullmatch(plain(name)) or within and within != {_key(name)}:
        return "", ""
    around = detect.game_at(source.parent)  # the Windows game: beside its program there are none?
    if within or around and not _came_with(*around):
        return name, ""
    if around:
        return "", ""
    remember(name)
    return "", f" If the game doesn't find them, put the folder {name} into an empty one and choose that one instead."


def _save_folders_in(source, now, home):
    """The folders in there (relative paths; "" is `source` itself) that have files where this game looks for its saves:
    called like the present ones, like RPG Maker's or like those that Godot writes."""
    present, within, found = folders.names(Path(now["location"])), _within(now, home), set()

    def fits(name):
        folder, _, file = name.rpartition("/")
        return name in present or folders.NOT_SAVES.fullmatch(name) or _called(SAVE_FILE, file, now) and (
            not folder or bool(SCRIPTED.search(file)) and
            (folder in within if within else bool(SAVE_FOLDER.fullmatch(folder))))
    for path in folders.files(source):
        parts = path.relative_to(source).parts
        for level in range(len(parts)):
            if fits(_key("/".join(parts[level:]))):
                found.add("/".join(parts[:level]))
                break
    return found


def _copy_files(sources, draft):
    for source in sources:
        shutil.copy2(source, draft / source.name)
        unlock(draft / source.name)
    return len(sources)


def _fingerprint(files):
    """Like folders.state(), for single files. None when they can't be read."""
    try:
        return folders.fingerprint((path.name, path) for path in files)
    except OSError:
        return None


# ---- those that came with the Windows game -------------------------------------------------------------------------
def seed(spec, home=None):
    """Copy saves that came with the Windows game into the save folder, if that has none yet. Returns how many."""
    sources, now = _seeds(spec), look(spec.folder, home)
    place, missing = Path(now["location"]), _to_copy(sources, now, home)
    if not missing and not _are_there(sources, place):
        return 0
    with cancel.later():
        if missing:
            folders.add(place, lambda draft: _copy_files(missing, draft))
        _leave(spec.folder, _fingerprint(sources), home)
    return len(missing)


def _seeds(spec):
    return [Path(path) for path in spec.seed if Path(path).is_file()]


def _to_copy(sources, now, home):
    """Those of the saves that can be copied beside what is there. Settings are no saves. But no file is ever replaced,
    not even one of these. When a crash or a power cut came while they got there one by one, the rest follows. (If all
    were there once, the player has deleted some.)"""
    place = Path(now["location"])
    there = [source for source in sources if os.path.lexists(place / source.name)]
    if not now["reachable"] or not now["readable"] or there and (
            not _are_there(there, place) or _fingerprint(sources) in _left(now["folder"], home)):
        return []
    others = set(saved(place)) - {place / source.name for source in there}
    return [source for source in sources if source not in there] if all(
        SETTINGS.fullmatch(path.name) for path in others) else []


def _are_there(sources, place):
    copies = [place / source.name for source in sources]
    there = _fingerprint(copies) if copies and all(map(os.path.isfile, copies)) else None
    return there is not None and there == _fingerprint(sources)


def left_out(spec, game, home=None):
    """The saves of the Windows game when they weren't copied, because there were others, and the Mac game never went on
    from them: without a word they would seem to be lost. {} or, as in _answer(), "message" and "other_saves".
    game: its folder."""
    sources, now = _seeds(spec), look(spec.folder, home)
    if not sources or now["problem"] or _to_copy(sources, now, home) or _are_there(sources, Path(now["location"])) or \
            _fingerprint(sources) in _left(spec.folder, home):
        return {}
    return {"other_saves": str(game), "message": f"The saves of the Windows game ({amount(len(sources))}) aren't used, "
                                                 "because the save folder has files already."}


def instead(left, now, chosen):
    """What to do about left_out(), as a text. now: what look() found. chosen: what the user chose as the game. In its
    folder there may be another program with saves of its own."""
    where, game = shown(now["location"]), left["other_saves"]
    if not launcher():
        return f"To go on with the saves of the Windows game instead of those in {where}, choose Import Saves in the " \
               f"app and then the folder {shown(game)}."
    way = command("saves", chosen, "--use", game)
    return f"To go on with the saves of the Windows game instead of those in {where}: {way}"


def amount(count):
    return "no save files" if not count else "1 save file" if count == 1 else f"{count:,} save files"


def described(now):
    """What look() found, in words."""
    where, count = shown(now["location"]), amount(now["files"])
    if now["problem"] or not now["files"]:
        return now["problem"] or f"The game's save folder is {where} ({count})."
    return f"The game's save folder is {where} ({count}, last saved {saved_at(now['location'])})."


# ---- is the game open? ---------------------------------------------------------------------------------------------
def refuse_when_open(folder, name, app=None):
    """Raise InputError when the game is open: what it saves while its saves move would end up in the old place. That is
    this app, another one with the game's name and save folder, or the Windows game itself (playing())."""
    try:
        with open(_flag(folder)) as flag:
            fcntl.flock(flag, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        raise InputError("The game is open. Close it first, so that nothing it saves gets lost.") from None
    except OSError:  # it was never played like that
        pass
    for bundle in sorted({path.split(".app/Contents/")[0] + ".app" for path in _programs() if ".app/Contents/" in path}):
        if app and same(bundle, app) or _key(Path(bundle).stem) == _key(name) and _uses(bundle, folder):
            raise InputError(f"{Path(bundle).name} is open. Close the game first, so that nothing it saves gets lost.")


@contextmanager
def playing(folder):
    """While a game is played without an app of its own. macOS forgets the mark by itself when the program ends."""
    flag = None
    try:
        _flag(folder).parent.mkdir(parents=True, exist_ok=True)
        flag = open(_flag(folder), "w")
        fcntl.flock(flag, fcntl.LOCK_SH)
    except OSError:
        pass
    try:
        yield
    finally:
        if flag:
            flag.close()


def _flag(folder):
    return expand(f"{BASE}/.open-{hashlib.sha256(_key(folder).encode()).hexdigest()[:16]}")


def _programs():
    """The paths of all programs that run now."""
    system, out = ctypes.CDLL(None), []
    pids = (ctypes.c_int * (system.proc_listallpids(None, 0) + 100))()
    count, path = system.proc_listallpids(pids, ctypes.sizeof(pids)), ctypes.create_string_buffer(4096)
    for pid in pids[:count]:
        if system.proc_pidpath(pid, path, len(path)) > 0:
            out.append(os.fsdecode(path.value))
    return out


def _uses(app, folder):
    try:
        return _key(of_app(app)[2]) == _key(folder)
    except (TransferError, OSError):
        return False


# ---- finding out which folder it is --------------------------------------------------------------------------------
def of_app(app):
    """(title, app name, SaveSpec.folder) of a converted app."""
    from . import macapp
    app, info = Path(app), macapp.info(app)
    folder = info.get(macapp.SAVES_KEY)
    unity = app / "Contents/Resources/Data/app.info"  # made by the Unity backend, which doesn't write that entry
    if not folder and unity.is_file():
        from .engines.unity import app_save_folder
        folder = app_save_folder(app, info)
    if not folder:
        raise InputError(f"{app.name} wasn't made by Game Transfer, so its save folder isn't known.")
    title = info.get("CFBundleDisplayName") or info.get("CFBundleName") or app.stem
    remember(title, app.stem)
    return title, app.stem, folder


def of_target(path):
    """(title, app name, SaveSpec.folder, the folder of the Windows game or None)"""
    path = expand(path).absolute()
    if path.suffix == ".app" and path.is_dir():
        return (*of_app(path), None)
    from . import detect
    game, backend = detect.identify(path)
    if backend is None or game.problems:
        raise InputError("This game can't be converted yet, so there is no save folder."
                         if backend is None else game.problems[0])
    spec = backend.saves(game)
    if spec is None:
        raise InputError(UNKNOWN)
    return game.title, game.app_name, spec.folder, game.folder if game.whole_folder else None


def main(argv=None):
    ap = parser("saves", "<app or game>", "Show or change where a game keeps its saves.")
    ap.add_argument("game", nargs="?", help="a converted .app, or the Windows game")
    where = ap.add_mutually_exclusive_group()
    where.add_argument("--move-to", metavar="FOLDER", help="keep the saves in this folder from now on")
    where.add_argument("--default", action="store_true", help="bring the saves back to the normal place")
    where.add_argument("--use", metavar="FOLDER", help="go on with a copy of the saves in this folder: some that were "
                       "kept, the Windows game's, a backup. The present ones are kept")
    ap.add_argument("--json", action="store_true")
    args = typed(ap, argv, "Say which game: its Mac app or the Windows game.")
    any_terminal()
    cancel.on_signals()
    folder = None
    try:
        title, name, folder, windows = of_target(args.game)
        if args.move_to is not None or args.default or args.use is not None:
            refuse_when_open(folder, name, expand(args.game).absolute())
        if args.move_to is not None:
            out = move(folder, args.move_to, name, avoid=windows)
        elif args.default:
            out = reset(folder)
        elif args.use is not None:
            out = use(folder, args.use)
        else:
            out = _answer(folder, None)
            out["message"] = described(out)
        out = dict(ok=True, game=title, **out)
    except TransferError as exc:
        out = {"ok": False, "error": str(exc)}
    except KeyboardInterrupt:  # it was done completely or not at all
        out = {"ok": False, "error": "Stopped." + (f" {described(look(folder))}" if folder else "")}
    except Exception as exc:  # whatever it is, the app has to get an answer
        traceback.print_exc()
        out = {"ok": False, "error": f"Something unexpected went wrong: {type(exc).__name__}: {exc}"}
    cancel.no_more()
    if args.json:
        print_json(out)
    else:
        print(translate(out.get("message") or out.get("error")), file=sys.stdout if out["ok"] else sys.stderr)
        for line in _advice(out, args) if out["ok"] else ():
            print(line)
    return 0 if out["ok"] else 2


def _advice(out, args):
    """For the command line: how to go on with other saves."""
    others = [out["other_saves"]] if out["other_saves"] else []
    if args.move_to is None and not args.default and args.use is None:
        others = [path for place in {expand(out["folder"]), Path(out["location"])} for path in folders.kept(place)]
        for path in others:
            yield translate(f"Kept: {shown(path)} ({amount(len(saved(path)))}, last saved {saved_at(path) or '-'}).")
    if others:
        yield translate("To go on with other saves:") + f" {command('saves', args.game, '--use', others[0])}"


if __name__ == "__main__":
    sys.exit(main())
