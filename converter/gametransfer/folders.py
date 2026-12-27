"""Folders with files that must never get lost, a game's saves: looking, comparing, copying and changing places.

A copy is there completely or not at all, whatever happens: it is made under a hidden name beside its place and gets
there in one step (only add() needs one for each file). What was there before gets another name ("Quest (kept
2026-12-26 19.04.12)") and is never overwritten.
"""
import ctypes
import errno
import filecmp
import glob
import hashlib
import os
import re
import shutil
import time
import unicodedata
from contextlib import contextmanager
from pathlib import Path

from . import cancel
from .model import TransferError, reason
from .paths import alive, inside, plain, shown, unlock

IGNORED = {".DS_Store", ".localized", "Icon\r"}  # macOS's own
OURS = ".game-transfer"  # what the names of our own files begin with
# In a save folder: which of the files that came with the game were deleted in it (engines/rpgmaker_rgss_saves.rb). It's
# no save, but it belongs to them: without it, deleted saves are back at the next start.
DELETED = OURS + "-deleted"
# What Godot writes into its save folder by itself, already when a game is only opened, and makes again when it's missing
NOT_SAVES = re.compile(r"logs/[^/]+\.log|(shader_cache|vulkan)/.+", re.I)
IN_ICLOUD = re.compile(r"\.(.+)\.icloud")  # before macOS 14: a small file in place of one that isn't on this Mac
KEPT = re.compile(r" \(kept \d{4}-\d\d-\d\d \d\d\.\d\d\.\d\d(, \d+)?\)$")  # the end of the names of kept_name()
RENAME_SWAP = 2  # from macOS's stdio.h


# ---- looking -------------------------------------------------------------------------------------------------------
def ignored(name):
    return name in IGNORED or name.startswith(("._", OURS))  # "._x": what macOS notes about x on a disk for Windows


def files(folder, strict=False):
    """The files and links below a folder, without macOS's own. strict: a folder that can't be read is an error."""
    found = []
    for top, folders, names in os.walk(folder, onerror=_stop if strict else None):
        names += [name for name in folders if os.path.islink(os.path.join(top, name))]
        found += [Path(top) / name for name in names if not ignored(name)]
    return sorted(found)


def _stop(error):
    raise error


def saved(folder, strict=False):
    """Those that count as saves: no logs, no caches, no links that lead nowhere (a browser's lock)."""
    return [path for path in files(folder, strict) if not NOT_SAVES.fullmatch(path.relative_to(folder).as_posix())
            and (not path.is_symlink() or path.exists())]


def has_caches(folder):
    """Are there files that Godot writes by itself? Then this was a Godot game's save folder."""
    return any(NOT_SAVES.fullmatch(path.relative_to(folder).as_posix()) for path in files(folder))


def names(folder):
    """The saves' paths in the folder, written in one way."""
    return {plain(path.relative_to(folder)).casefold() for path in saved(folder)}


def saved_at(folder):
    """When the newest of the saves was written, for messages: "2026-12-26 19:04". None without saves."""
    times = []
    for path in saved(folder):
        try:
            times.append(path.stat().st_mtime)
        except OSError:
            pass
    return time.strftime("%Y-%m-%d %H:%M", time.localtime(max(times))) if times else None


def marks(folder):
    """Sizes and times of the files, to notice a change (the files are not opened)."""
    out = {}
    for file in files(folder):
        try:
            stat = file.stat()
            out[str(file)] = (stat.st_size, stat.st_mtime_ns)
        except OSError:
            out[str(file)] = None
    return out


def watch(*folders):
    """Returns a function that raises an error when files in these folders changed since now."""
    before = [marks(folder) for folder in folders]

    def check():
        for folder, was in zip(folders, before):
            if marks(folder) != was:
                raise TransferError(f"Something changed the files in {shown(folder)} meanwhile. Close the game, and if "
                                    "the folder is synced, wait until that is done. Then try again.")
    return check


def state(folder, into=""):
    """A text that is the same for two folders with the same saves, whatever a disk does to their names and times. Where
    another file was deleted, it is another one. into: as if they were in a folder with this name."""
    here = saved(folder, strict=True)
    if os.path.lexists(Path(folder) / DELETED):
        here.append(Path(folder) / DELETED)
    return fingerprint((into / path.relative_to(folder), path) for path in here)


def fingerprint(named):
    """The same for single files: [(name, path)]."""
    total = hashlib.sha256()
    for name, path in sorted((plain(name), path) for name, path in named):
        content = hashlib.sha256()
        with open(path, "rb") if path.is_file() else open(os.devnull, "rb") as file:  # a link may lead to a folder
            for block in iter(lambda: file.read(1 << 20), b""):
                content.update(block)
        total.update(f"{name}\0{content.hexdigest()}\n".encode("utf-8", "surrogateescape"))
    return total.hexdigest()


def all_here(folder):
    """Raise an error when some of the files are only in iCloud so far. The game wouldn't find them."""
    for path in files(folder):
        away = IN_ICLOUD.fullmatch(path.name)
        if away:
            raise TransferError(f"The save file {away[1]} is still in iCloud. Open {shown(path.parent)} in Finder, click "
                                "the cloud beside the file, and try again when it has arrived.")


def too_big(folder, size=2 << 30, count=20000):
    """Is that more than a game's saves can be? Stops looking as soon as that is clear."""
    for top, _folders, names_here in os.walk(folder):
        for name in names_here:
            count, size = count - 1, size - os.lstat(os.path.join(top, name)).st_size
            if count < 0 or size < 0:
                return True
    return False


# ---- removing and renaming -----------------------------------------------------------------------------------------
def _either(work, path, *rest):
    """Do something with a file or folder whose name may have been written in another way. On exFAT and FAT disks macOS 26
    lists ガ as two characters, but deletes (exFAT) or renames (FAT) a file only by the name as it was written."""
    path = Path(path)
    for form in (None, "NFC", "NFD"):
        try:
            return work(path if form is None else path.with_name(unicodedata.normalize(form, path.name)), *rest)
        except FileNotFoundError as exc:
            error = exc
    raise error


def remove(path):
    """Delete a file, a link or a folder with everything in it, as far as that is possible. For copies and drafts of our
    own. Links are never followed."""
    if os.path.isdir(path) and not os.path.islink(path):
        for top, folders_here, names_here in os.walk(path, topdown=False):
            for name in names_here + folders_here:
                inner = Path(top) / name
                _try(os.rmdir if os.path.isdir(inner) and not os.path.islink(inner) else os.unlink, inner)
        _try(os.rmdir, path)
    elif os.path.lexists(path):
        _try(os.unlink, path)


def _try(work, path):
    try:
        _either(work, path)
    except OSError:  # on a disk for Windows "._x" goes together with x
        pass


# ---- copying -------------------------------------------------------------------------------------------------------
def copy(src, dst):
    """Copy everything in a folder and compare it. Returns how many saves that were. The names are written as games do
    it (ガ as one character), whatever the disk made of them: see _either()."""
    all_here(src)
    for top, folders_here, names_here in os.walk(src, onerror=_stop):
        here = dst / plain(Path(top).relative_to(src))
        here.mkdir(exist_ok=True)
        for name in names_here + [name for name in folders_here if os.path.islink(os.path.join(top, name))]:
            if not ignored(name) or name == DELETED and here == dst:
                _copy_one(Path(top) / name, here / plain(name))
    return len(saved(dst))


def _copy_one(file, target):
    if file.is_symlink():
        try:
            target.symlink_to(os.readlink(file))
        except OSError:
            if file.exists():
                raise
        return  # a disk for Windows has no links. The one left out leads nowhere: a browser's lock
    shutil.copy2(file, target)
    unlock(target)
    if not filecmp.cmp(file, target, shallow=False):
        raise TransferError(f"{shown(file)} could not be copied correctly.")


@contextmanager
def explained(folder):
    """macOS's errors as messages for people. folder: where the saves were to go."""
    try:
        yield
    except OSError as exc:
        if exc.errno in (errno.ENOSPC, errno.EDQUOT):
            at = Path(exc.filename2 or exc.filename or folder)  # it may be the other disk: the link needs some space, too
            full = folder.parent if inside(at, folder.parent) else at.parent
            raise TransferError(f"There isn't enough free space for the saves in {shown(full)}.") from None
        raise TransferError(f"The saves couldn't be copied: {reason(exc)}"
                            + (f" ({shown(exc.filename)})." if exc.filename else ".")) from None


@contextmanager
def draft(folder):
    """A new hidden folder beside `folder`, for what is to take its place. It goes at the end, if it's still there."""
    new = _hidden(folder, "new")
    with explained(folder):
        try:
            folder.parent.mkdir(parents=True, exist_ok=True)
            new.mkdir()
            yield new
        finally:
            remove(new)


def fill(folder, make, unchanged=lambda: None):
    """Put a new folder in the place of `folder`: make(a hidden one beside it) fills that. unchanged: what watch()
    returned. Returns (what make() does, the new name of a folder with files that was there before)."""
    with draft(folder) as new:
        done = make(new)
        unchanged()
        return done, replace(new, folder)


def add(folder, make):
    """Put files into a folder, beside what is there: make(a hidden one beside it) fills that. Their names must be free.
    Returns what make() does."""
    with draft(folder) as new:
        done = make(new)
        with cancel.later():
            if not os.path.isdir(folder) or not os.listdir(folder):
                replace(new, folder)
            else:
                for name in os.listdir(new):
                    _either(os.rename, new / name, folder / plain(name))
        return done


# ---- changing places -----------------------------------------------------------------------------------------------
def _hidden(place, kind):
    """A name for a moment, beside `place`. What a crash or a power cut left under such names is removed: copies that
    weren't complete, and links."""
    start = f".{place.name}.{kind}-"
    for left in glob.glob(glob.escape(str(place.with_name(start))) + "*"):
        pid = left.rsplit("-", 1)[1]
        if pid.isdigit() and (int(pid) == os.getpid() or not alive(int(pid))):
            remove(left)
    return place.with_name(f"{start}{os.getpid()}")


def kept_name(folder):
    """A free name beside a folder that gives way."""
    stamp = time.strftime("%Y-%m-%d %H.%M.%S")
    new, number = folder.with_name(f"{folder.name} (kept {stamp})"), 2
    while os.path.lexists(new):
        new, number = folder.with_name(f"{folder.name} (kept {stamp}, {number})"), number + 1
    return new


def kept(folder):
    """The folders beside this one that gave way to it, the latest first."""
    found = glob.glob(glob.escape(str(folder)) + " (kept *)")
    return [Path(path) for path in sorted(found, reverse=True) if KEPT.search(path) and os.path.isdir(path)]


def replace(new, place):
    """Give `new`, a folder or a link, the name `place`, in one step where the disk can do that. A folder with files that
    is there gets another name, which is returned. When that fails, everything is as before."""
    with cancel.later():
        if not os.path.lexists(place):
            _either(os.rename, new, place)
        elif not place.is_symlink():
            aside = kept_name(place)
            _exchange(new, place, aside)
            try:
                if not saved(aside, strict=True):
                    clear(aside)
                    return None
            except OSError:  # it has something else that isn't ours to remove
                pass
            return aside
        elif new.is_symlink():
            os.replace(new, place)
        else:
            link = _hidden(place, "link")
            _exchange(new, place, link)
            os.unlink(link)


def _exchange(new, place, aside):
    """What is at `place` gets the name `aside`, and `new` the name `place`."""
    _either(os.rename, new, aside)  # for a moment: so one step gives both their names, and there never is nothing
    if _swap(aside, place):
        return
    _either(os.rename, aside, new)
    _either(os.rename, place, aside)
    try:
        _either(os.rename, new, place)
    except BaseException:
        _either(os.rename, aside, place)
        raise


def _swap(one, two):
    """Let two files, folders or links change their names. False: this disk can't do that (only APFS can)."""
    return ctypes.CDLL(None).renamex_np(os.fsencode(one), os.fsencode(two), RENAME_SWAP) == 0


def link(place, target):
    """Put a link to `target` in the place of `place`. Returns the new name of a folder with files that was there."""
    new = _hidden(place, "link")
    place.parent.mkdir(parents=True, exist_ok=True)
    try:
        new.symlink_to(target, target_is_directory=True)
        return replace(new, place)
    finally:
        if new.is_symlink():
            new.unlink()


def put_back(folder, aside):
    """Undo fill(): the copy that was made just now goes, and what was there before is there again."""
    with cancel.later():
        gone = _hidden(folder, "new")
        _either(os.rename, folder, gone)
        if aside:
            _either(os.rename, aside, folder)
        remove(gone)


def clear(folder):
    """Remove a folder without saves. When something else is in it (a synced folder can get files at any time), it stays,
    and that is an error."""
    for top, _folders, names_here in os.walk(folder, topdown=False, onerror=_stop):
        for name in names_here:
            path = Path(top) / name
            if ignored(name) or NOT_SAVES.fullmatch(path.relative_to(folder).as_posix()):
                _try(os.unlink, path)
        _either(os.rmdir, top)
