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
import errno
import filecmp
import glob
import json
import os
import re
import shutil
import sys
import time
import traceback
from pathlib import Path

from .language import any_terminal, print_json, translate
from .model import InputError, TransferError, plain_name
from .paths import expand, inside, plain, same, shown, spot, unlock

UNKNOWN = "This game doesn't say where it keeps its saves, so they can't be kept in another folder."
SUPPORT = "~/Library/Application Support/"
BASE = SUPPORT + "Game Transfer/Saves"
SHARED = {"Godot", "Godot/app_userdata", "Game Transfer", "Game Transfer/Saves"}  # below SUPPORT: not one game's own
OWNERS = ".game-transfer.json"  # in a folder the user chose: which game each folder in there belongs to
IGNORED = {".DS_Store", ".localized", "Icon\r", OWNERS}
SAVE_FILE = re.compile(r"\.(rpgsave|rmmzsave|lsd)$|^save.*\.(rxdata|rvdata2?)$", re.I)  # RPG Maker's
GAME_FILES = (".exe", ".dll", ".pck", ".html", ".app", ".ini", ".ldb", ".lmt", ".rgssad", ".rgss2a", ".rgss3a")
# "Ver1.02" at the end of a title. A plain number stays: "Quest 2" is another game than "Quest".
VERSION = re.compile(r"[\s_(\[（【-]*(?<![A-Za-z])v(er(sion)?)?\.?\s*\d+([._]\d+)*[a-z]?[\s)\]）】]*$", re.I)


def default_folder(game):
    """For engines that can keep saves anywhere: a folder with the game's title. The program's name won't do: many games
    call it "Start Game", and two of them would overwrite each other's saves. The title's version number is left out,
    so that a game's next version finds the saves."""
    from .detect import generic
    title = VERSION.sub("", game.title or "")
    return f"{BASE}/{plain_name(title) if not generic(title) else game.app_name or plain_name(game.title)}"


def _ignored(name):
    return name in IGNORED or name.startswith("._")  # "._*": what macOS notes about a file on a disk for Windows


def files(folder, strict=False):
    """The files and links below a folder, without macOS's own. strict: a folder that can't be read is an error."""
    found = []
    for top, folders, names in os.walk(folder, onerror=_stop if strict else None):
        names += [name for name in folders if os.path.islink(os.path.join(top, name))]
        found += [Path(top) / name for name in names if not _ignored(name)]
    return sorted(found)


def _stop(error):
    raise error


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


# ---- choosing the folder -------------------------------------------------------------------------------------------
def own_folder(chosen, name, folder, current=None):
    """The game's folder inside the one the user chose, or that one itself when it is this game's already. Another
    game with the same name (folder, SaveSpec.folder, tells them apart) keeps its folder. So does everything that
    move() didn't put there, which may be the Windows game itself, unless it looks like saves of this game (current:
    where they are now)."""
    def free(place, owners):
        owner = owners.get(_key(place.name))
        return owner == folder or owner is None and (not _used(place) or _from_another_mac(place, current))
    if _key(chosen.name) == _key(name) and not os.path.ismount(chosen) and free(chosen, _owners(chosen.parent)):
        return chosen
    owners, new, number = _owners(chosen), chosen / name, 2
    while not free(new, owners):
        new, number = chosen / f"{name} ({number})", number + 1
    return new


def _key(name):
    return plain(name).casefold()


def _used(place):
    """Is there anything? A folder that can't be read counts."""
    try:
        return os.path.lexists(place) and any(not _ignored(name) for name in os.listdir(place))
    except OSError:
        return True


def _from_another_mac(place, current):
    """Someone copied saves there by hand: files called like RPG Maker's, or like the ones this game has now. Older RPG
    Makers keep them in the game's folder, so there must not be a game."""
    def names(folder):
        try:
            return {name.lower() for name in os.listdir(folder) if not _ignored(name)}
        except (OSError, TypeError):
            return set()
    there = names(place)
    same_names = {name for name in there & names(current) if os.path.isfile(os.path.join(current, name))}
    return not any(name.endswith(GAME_FILES) for name in there) and \
        (bool(same_names) or any(map(SAVE_FILE.search, there)))


def _owners(chosen):
    """{name of a folder in there: the SaveSpec.folder of its game}, as _remember() wrote it."""
    try:
        found = json.loads((chosen / OWNERS).read_text(encoding="utf-8"))
        return found if isinstance(found, dict) else {}
    except (OSError, ValueError):
        return {}


def _remember(new, folder):
    owners, listed = dict(_owners(new.parent), **{_key(new.name): folder}), new.parent / OWNERS
    draft = listed.with_name(f"{OWNERS}-{os.getpid()}")
    try:
        draft.write_text(json.dumps(owners, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
        os.replace(draft, listed)
    except OSError:  # then this folder can only be recognised by the link that leads to it
        draft.unlink(missing_ok=True)


def _place(folder, home=None):
    """SaveSpec.folder on this Mac. A link takes its place when the saves move, so it has to be one game's own."""
    inner = folder[len(SUPPORT):]
    if not folder.startswith(SUPPORT) or inner in SHARED or any(part in ("", ".", "..") for part in inner.split("/")):
        raise InputError("The saves of this game can't be moved: it keeps them in a folder that isn't its own.")
    return expand(folder, home)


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


def check(folder, chosen, name, home=None, avoid=None):
    """Raise InputError when the saves can't be kept in `chosen`. avoid: the folder of the Windows game. Returns (the
    game's own folder in it, what there is now)."""
    if not str(chosen).strip():
        raise InputError("Choose a folder for the saves.")
    chosen, place, now = expand(chosen).absolute(), _place(folder, home), look(folder, home)
    old = Path(now["location"])
    if spot(chosen) in (spot(place), spot(place.parent)):
        return place, now
    if not now["reachable"]:
        raise InputError(f"The saves are in {shown(old, home)}, which can't be reached now. Connect that disk first, "
                         "or go back to the normal place.")
    if now["custom"] and (same(old, chosen) or same(old.parent, chosen)):
        return old, now
    if any(part.lower().endswith(".app") for part in chosen.parts):
        raise InputError("Choose a folder outside of apps: an app must not change after it was signed.")
    try:
        new = own_folder(chosen, name, folder, old)
    except OSError as exc:
        raise InputError(f"Saves can't be kept in {shown(chosen)}: {exc.strerror or exc}.") from None
    if inside(new, place) or inside(place, new) or inside(new, expand(SUPPORT + "Game Transfer", home)):
        raise InputError("Choose a folder outside the one where the games normally keep their saves.")
    if avoid and inside(new, avoid):
        raise InputError("Choose a folder for the saves outside the game's folder: that one is only read, never "
                         "changed.")
    _writable(new)
    return new, now


# ---- moving --------------------------------------------------------------------------------------------------------
def _fill(folder, copy):
    """Make a folder that is missing or empty: copy(a hidden folder next to it) fills that one, which then gets the
    name. So the folder is there with everything in it or not at all, whatever happens. Returns what copy() does."""
    draft = folder.with_name(f".{folder.name}.new-")
    for left in glob.glob(glob.escape(str(draft)) + "*"):  # by a copy that a crash or a power cut ended
        shutil.rmtree(left, ignore_errors=True)
    draft = Path(f"{draft}{os.getpid()}")
    try:
        folder.parent.mkdir(parents=True, exist_ok=True)
        draft.mkdir()
        done = copy(draft)
        if folder.is_dir():
            _clear(folder)
        draft.rename(folder)
        return done
    except OSError as exc:
        if exc.errno == errno.ENOSPC:
            raise TransferError(f"There isn't enough free space for the saves in {shown(folder.parent)}.") from None
        raise TransferError(f"The saves couldn't be copied: {exc.strerror or exc}"
                            + (f" ({shown(exc.filename)})." if exc.filename else ".")) from None
    finally:
        shutil.rmtree(draft, ignore_errors=True)


def _clear(folder):
    """Remove a folder without files, or with only macOS's own. When something else is in it (a synced folder can get
    files at any time), it stays, and that is an error."""
    for top, _folders, names in os.walk(folder, topdown=False, onerror=_stop):
        for name in filter(_ignored, names):
            try:
                os.unlink(os.path.join(top, name))
            except FileNotFoundError:  # on a disk for Windows "._x" goes together with x
                pass
        os.rmdir(top)


def _copy(src, dst):
    """Copy everything in a folder and compare it. Returns how many files."""
    count = 0
    for top, folders, names in os.walk(src, onerror=_stop):
        here = dst / Path(top).relative_to(src)
        here.mkdir(exist_ok=True)
        for name in names + [name for name in folders if os.path.islink(os.path.join(top, name))]:
            file, target = Path(top) / name, here / name
            if _ignored(name):
                continue
            count += 1
            if file.is_symlink():
                try:
                    target.symlink_to(os.readlink(file))
                except OSError:
                    if file.exists():
                        raise
                    count -= 1  # a disk for Windows has no links. This one leads nowhere: a browser's lock
                continue
            shutil.copy2(file, target)
            unlock(target)
            if not filecmp.cmp(file, target, shallow=False):
                raise TransferError(f"{shown(file)} could not be copied correctly.")
    return count


def _aside(folder):
    """Give a folder another name next to where it is; returns that."""
    stamp = time.strftime("%Y-%m-%d %H.%M.%S")
    new = folder.with_name(f"{folder.name} (kept {stamp})")
    number = 2
    while os.path.lexists(new):
        new, number = folder.with_name(f"{folder.name} (kept {stamp}, {number})"), number + 1
    folder.rename(new)
    return new


def _link(place, target):
    """Put a link to `target` at `place`. A folder with files there gets another name, which is returned. When something
    goes wrong, everything is as before."""
    link, aside = place.with_name(f".{place.name}.link-{os.getpid()}"), None
    place.parent.mkdir(parents=True, exist_ok=True)
    try:
        link.symlink_to(target, target_is_directory=True)
        if place.is_dir() and not place.is_symlink():
            if files(place, strict=True):
                aside = _aside(place)
            else:
                _clear(place)
        os.replace(link, place)
        return aside
    except BaseException:
        if aside and not os.path.lexists(place):
            aside.rename(place)
        raise
    finally:
        if link.is_symlink():
            link.unlink()


def _answer(folder, home, moved=0, aside=None, message=""):
    return dict(look(folder, home), moved=moved, kept_aside=str(aside) if aside else None, message=message)


def move(folder, chosen, name, home=None, avoid=None):
    """Keep the saves in the game's own folder inside `chosen` from now on."""
    new, now = check(folder, chosen, name, home, avoid)
    place, old = _place(folder, home), Path(now["location"])
    if spot(place) == spot(new):
        return reset(folder, home)
    if same(new, old):
        return _answer(folder, home, message=f"The saves already are in {shown(old, home)}.")
    there = len(files(new))  # this game's saves from before, e.g. from another Mac: they are used from now on
    if there:
        moved = 0
    elif now["files"]:
        moved = _fill(new, lambda draft: _copy(old, draft))
    else:
        moved = 0
        new.mkdir(parents=True, exist_ok=True)  # a game can't make a folder through a link that leads nowhere
    try:
        aside = _link(place, new)
    except BaseException:
        if moved:
            shutil.rmtree(new, ignore_errors=True)  # the copy made just now, or the next try would take it for older saves
        raise
    _remember(new, folder)
    aside = aside or (old if now["files"] else None)
    if there:
        message = f"The game now uses the {amount(there)} already in {shown(new, home)}."
        if aside:
            message += f" Its saves until now were kept in {shown(aside, home)}."
    else:
        message = f"The game now keeps its saves in {shown(new, home)}."
        if moved:
            message += f" {amount(moved)} moved there; the old copy is still in {shown(aside, home)}."
    return _answer(folder, home, moved, aside, message)


def reset(folder, home=None):
    """Bring the saves back to the normal place."""
    place, now = _place(folder, home), look(folder, home)
    if not now["custom"]:
        return _answer(folder, home, message=f"The saves already are in the normal place, {shown(place, home)}.")
    old, link, moved = Path(now["location"]), place.with_name(f".{place.name}.link-{os.getpid()}"), 0
    place.rename(link)
    try:
        moved = _fill(place, lambda draft: _copy(old, draft) if now["reachable"] else 0)
    except BaseException:
        link.rename(place)
        raise
    link.unlink()
    message = f"The game keeps its saves in the normal place again, {shown(place, home)}."
    if moved:
        message += f" {amount(moved)} copied back; the folder {shown(old, home)} is still there."
    elif not now["reachable"]:
        message += f" The folder {shown(old, home)} can't be reached now, so no saves were copied back."
    return _answer(folder, home, moved, old if moved or not now["reachable"] else None, message)


def seed(spec, home=None):
    """Copy saves that came with the Windows game into the save folder, if that has none yet. Returns how many."""
    now = look(spec.folder, home)
    sources = [Path(p) for p in spec.seed if Path(p).is_file()]
    if not sources or now["files"] or not now["reachable"]:
        return 0

    def copy(draft):
        for source in sources:
            shutil.copy2(source, draft / source.name)
            unlock(draft / source.name)
        return len(sources)
    return _fill(Path(now["location"]), copy)


def amount(count):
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
    """(title, app name, SaveSpec.folder, the folder of the Windows game or None)"""
    path = expand(path).absolute()
    if path.suffix == ".app" and path.is_dir():
        return (*of_app(path), None)
    from . import detect
    game, backend = detect.identify(path)
    if backend is None or game.problems:
        raise InputError(f"{game.engine_name} games can't be converted yet, so there is no save folder."
                         if backend is None else game.problems[0])
    spec = backend.saves(game)
    if spec is None:
        raise InputError(UNKNOWN)
    return game.title, game.app_name, spec.folder, game.folder if game.whole_folder else None


def main(argv=None):
    ap = argparse.ArgumentParser(prog="gametransfer.saves", description="Show or change where a game keeps its saves.")
    ap.add_argument("target", help="a converted .app, or the Windows game")
    where = ap.add_mutually_exclusive_group()
    where.add_argument("--move-to", metavar="FOLDER", help="keep the saves in this folder from now on")
    where.add_argument("--default", action="store_true", help="bring the saves back to the normal place")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)
    any_terminal()
    try:
        title, name, folder, windows = of_target(args.target)
        if args.move_to is not None:
            out = move(folder, args.move_to, name, avoid=windows)
        elif args.default:
            out = reset(folder)
        else:
            out = _answer(folder, None)
            out["message"] = ("" if out["reachable"] else "The folder with the saves can't be reached now. ") + \
                f"The game's save folder is {shown(out['location'])} ({amount(out['files'])})."
        out = dict(ok=True, game=title, **out)
    except TransferError as exc:
        out = {"ok": False, "error": str(exc)}
    except Exception as exc:  # whatever it is, the app has to get an answer
        traceback.print_exc()
        out = {"ok": False, "error": f"Something unexpected went wrong: {type(exc).__name__}: {exc}"}
    if args.json:
        print_json(out)
    else:
        print(translate(out.get("message") or out.get("error")), file=sys.stdout if out["ok"] else sys.stderr)
    return 0 if out["ok"] else 2


if __name__ == "__main__":
    sys.exit(main())
