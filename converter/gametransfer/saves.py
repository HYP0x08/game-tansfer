"""Where a converted game keeps its saves, and keeping them somewhere else.

    python3 -m gametransfer.saves <converted .app or Windows game> [--move-to FOLDER | --default] [--json]

An engine looks for its saves in one folder (SaveSpec.folder, in the app's Info.plist). To keep them elsewhere (another
disk, a synced folder), that folder becomes a link to the new place. That works the same for every engine, needs no
new conversion and leaves the signed app alone.

Saves are never deleted or overwritten. They move along when the new folder has none; otherwise the new folder's saves
are used and the old ones are kept aside under another name. In the folder the user chooses, every game gets a folder
of its own: RPG Maker games all call their saves file1.rpgsave, and two games in one folder would overwrite each other.
"""
import argparse
import fcntl
import filecmp
import json
import os
import shutil
import sys
import time
import unicodedata
from pathlib import Path

from .language import localized, translate
from .model import InputError, TransferError, plain_name
from .paths import expand, shown, unlock

BASE = "~/Library/Application Support/Game Transfer/Saves"
IGNORED = {".DS_Store", ".localized", "Icon\r"}
O_SYMLINK, F_GETPATH = 0x200000, 50  # from macOS's fcntl.h: open a link itself; the path of an open file


def default_folder(game):
    """For engines that can keep saves anywhere: a folder with the app's name."""
    return f"{BASE}/{game.app_name or plain_name(game.title)}"


def files(folder):
    """The files below a folder, without Finder's own."""
    found = []
    for top, _folders, names in os.walk(folder):
        found += [Path(top) / name for name in names if name not in IGNORED]
    return sorted(found)


def marks(folder, home=None):
    """Sizes and times of the save files, to notice a change (the files are not opened)."""
    out = {}
    for file in files(expand(folder, home)):
        try:
            stat = file.stat()
            out[str(file)] = (stat.st_size, stat.st_mtime_ns)
        except OSError:
            out[str(file)] = None
    return out


def look(folder, home=None):
    """What there is now. folder: SaveSpec.folder."""
    place = expand(folder, home)
    linked = place.is_symlink()
    location = Path(os.path.join(place.parent, os.readlink(place))) if linked else place
    exists = location.is_dir()
    return {"folder": str(folder), "location": str(location), "custom": linked, "exists": exists,
            "reachable": exists or not linked, "files": len(files(location)) if exists else 0}


def own_folder(chosen, name):
    """The game's folder inside the one the user chose; the chosen one itself when it already has the game's name."""
    chosen = Path(chosen).expanduser().absolute()
    return chosen if _plain(chosen.name) == _plain(name) else chosen / name


def _plain(name):
    """One form of a name: が may be one character or two, and which one comes depends on the program that gives it (an
    app's arguments always have two). For macOS both are the same file."""
    return unicodedata.normalize("NFC", str(name))


def _aside(folder):
    """Give a folder another name next to where it is; returns that."""
    stamp = time.strftime("%Y-%m-%d %H.%M.%S")
    new = folder.with_name(f"{folder.name} (kept {stamp})")
    number = 2
    while os.path.lexists(new):
        new, number = folder.with_name(f"{folder.name} (kept {stamp}, {number})"), number + 1
    folder.rename(new)
    return new


def _copy(src, dst):
    """Copy a folder's files into an empty or missing folder and compare them; returns how many. Nothing is replaced."""
    copied = files(src)
    for file in copied:
        target = dst / file.relative_to(src)
        if os.path.lexists(target):
            raise TransferError(f"{shown(target)} is in the way.")
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(file, target)
        unlock(target)
        if not filecmp.cmp(file, target, shallow=False):
            raise TransferError(f"{shown(file)} could not be copied correctly.")
    return len(copied)


def _spot(path):
    """Where a path is, spelled as the disk has it (macOS doesn't tell "Saves" from "saves"), whether or not something is
    there yet. The path itself isn't followed when it is a link."""
    rest, flags = [], os.O_RDONLY | O_SYMLINK
    while True:
        try:
            handle = os.open(path, flags)
            break
        except OSError:
            if path == path.parent:
                return _plain(os.path.join(path, *rest))
            path, rest, flags = path.parent, [path.name, *rest], os.O_RDONLY
    try:
        real = fcntl.fcntl(handle, F_GETPATH, bytes(1024)).split(b"\0")[0].decode("utf-8", "surrogateescape")
    finally:
        os.close(handle)
    return _plain(os.path.join(real, *rest))


def _writable(folder):
    """Raise InputError when `folder` can't be made or written to. Leaves nothing behind."""
    there = folder
    while not os.path.lexists(there) and there != there.parent:
        there = there.parent
    probe = there / f".game-transfer-{os.getpid()}"
    try:
        probe.write_bytes(b"")
        probe.unlink()
    except OSError as exc:
        raise InputError(f"Saves can't be kept in {shown(folder)}: {exc.strerror or exc}.") from None


def _answer(folder, home, moved=0, aside=None, message=""):
    return dict(look(folder, home), moved=moved, kept_aside=str(aside) if aside else None, message=message)


def check(folder, chosen, name, home=None):
    """Raise InputError when the saves can't be kept in `chosen`. Returns (their folder in it, what there is now)."""
    place, new, now = expand(folder, home), own_folder(chosen, name), look(folder, home)
    normal, target = _spot(place), _spot(new)
    if normal == target or _same(new, now["location"]):
        return new, now
    if normal.startswith(target + "/") or target.startswith(normal + "/"):
        raise InputError("Choose a folder outside the one where the game normally keeps its saves.")
    if any(part.endswith(".app") for part in new.parts):
        raise InputError("Choose a folder outside of apps: an app must not change after it was signed.")
    if now["custom"] and not now["reachable"]:
        raise InputError(f"The saves are in {shown(now['location'], home)}, which can't be reached now. Connect that "
                         "disk first, or go back to the normal place.")
    _writable(new)
    return new, now


def _same(one, two):
    return _spot(Path(one)) == _spot(Path(two)) or \
        _spot(Path(os.path.realpath(one))) == _spot(Path(os.path.realpath(two)))


def move(folder, chosen, name, home=None):
    """Keep the saves in the game's own folder inside `chosen` from now on."""
    new, now = check(folder, chosen, name, home)
    place, old = expand(folder, home), Path(now["location"])
    if _spot(place) == _spot(new):
        return reset(folder, home)
    if _same(new, old):
        return _answer(folder, home, message=f"The saves already are in {shown(old, home)}.")
    new.mkdir(parents=True, exist_ok=True)  # a game can't make a folder through a link that leads nowhere
    moved, aside = 0, None
    if files(new):  # saves from before, e.g. from another Mac: these are used from now on
        if now["files"]:
            aside = old if now["custom"] else _aside(place)
        message = f"The game now uses the {_n(len(files(new)))} already in {shown(new, home)}."
        if aside:
            message += f" Its saves until now were kept in {shown(aside, home)}."
    else:
        moved = _copy(old, new) if now["files"] else 0
        if moved:
            aside = old if now["custom"] else _aside(place)
        message = f"The game now keeps its saves in {shown(new, home)}."
        if moved:
            message += f" {_n(moved)} moved there; the old copy is still in {shown(aside, home)}."
    if place.is_symlink():
        place.unlink()  # only the link
    elif place.is_dir():
        _aside(place) if files(place) else shutil.rmtree(place)  # empty, or only Finder's own files
    place.parent.mkdir(parents=True, exist_ok=True)
    place.symlink_to(new, target_is_directory=True)
    return _answer(folder, home, moved, aside, message)


def reset(folder, home=None):
    """Bring the saves back to the normal place."""
    place, now = expand(folder, home), look(folder, home)
    if not now["custom"]:
        return _answer(folder, home, message=f"The saves already are in the normal place, {shown(place, home)}.")
    old, fresh = Path(now["location"]), place.with_name(f".{place.name}.new-{os.getpid()}")
    moved = 0
    try:
        fresh.mkdir(parents=True)
        if now["reachable"]:
            moved = _copy(old, fresh)
        place.unlink()  # only the link
        fresh.rename(place)
    except BaseException:
        shutil.rmtree(fresh, ignore_errors=True)  # copies made just now
        raise
    message = f"The game keeps its saves in the normal place again, {shown(place, home)}."
    if moved:
        message += f" {_n(moved)} copied back; the folder {shown(old, home)} is still there."
    elif not now["reachable"]:
        message += f" The folder {shown(old, home)} can't be reached now, so no saves were copied back."
    return _answer(folder, home, moved, old if moved or not now["reachable"] else None, message)


def seed(spec, home=None):
    """Copy saves that came with the Windows game into the save folder, if that has none yet. Returns how many."""
    now = look(spec.folder, home)
    sources = [Path(p) for p in spec.seed if Path(p).is_file()]
    if not sources or now["files"] or not now["reachable"]:
        return 0
    folder = Path(now["location"])
    folder.mkdir(parents=True, exist_ok=True)
    for source in sources:
        if not (folder / source.name).exists():
            shutil.copy2(source, folder / source.name)
            unlock(folder / source.name)
    return len(sources)


def _n(count):
    return "no save files" if not count else "1 save file" if count == 1 else f"{count:,} save files"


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
    return info.get("CFBundleDisplayName") or info.get("CFBundleName") or app.stem, app.stem, folder


def of_target(path):
    path = Path(path).expanduser().absolute()
    if path.suffix == ".app" and path.is_dir():
        return of_app(path)
    from . import detect
    game, backend = detect.identify(path)
    if backend is None:
        raise InputError(f"{game.engine_name} games can't be converted yet, so there is no save folder.")
    return game.title, game.app_name, backend.saves(game).folder


def main(argv=None):
    ap = argparse.ArgumentParser(prog="gametransfer.saves", description="Show or change where a game keeps its saves.")
    ap.add_argument("target", help="a converted .app, or the Windows game")
    where = ap.add_mutually_exclusive_group()
    where.add_argument("--move-to", metavar="FOLDER", help="keep the saves in this folder from now on")
    where.add_argument("--default", action="store_true", help="bring the saves back to the normal place")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)
    try:
        title, name, folder = of_target(args.target)
        if args.move_to:
            out = move(folder, args.move_to, name)
        elif args.default:
            out = reset(folder)
        else:
            out = _answer(folder, None)
            out["message"] = ("" if out["reachable"] else "The folder with the saves can't be reached now. ") + \
                f"The game's save folder is {shown(out['location'])} ({_n(out['files'])})."
        out = dict(ok=True, game=title, **out)
    except (TransferError, OSError) as exc:
        out = {"ok": False, "error": str(exc)}
    if args.json:
        print(json.dumps(localized(out), ensure_ascii=False))
    else:
        print(translate(out.get("message") or out.get("error")), file=sys.stdout if out["ok"] else sys.stderr)
    return 0 if out["ok"] else 2


if __name__ == "__main__":
    sys.exit(main())
