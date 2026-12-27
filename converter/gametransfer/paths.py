"""Where things are. The converter runs from two places with the same layout below converter/:

- a checkout: <repo>/converter/gametransfer, the Unity backend in <repo>/engines/unity, downloads in <repo>/tools/;
- the standalone app: GameTransfer.app/Contents/Resources/converter/gametransfer. The app is signed and may be
  read-only, so downloads and settings are in ~/Library/Application Support/Game Transfer.

$GAMETRANSFER_DATA_DIR names another folder for downloads and settings. Everything is looked up when it is called.
"""
import fcntl
import json
import os
import pwd
import stat
import subprocess
import unicodedata
from pathlib import Path

from .language import remember

CONVERTER = Path(__file__).resolve().parents[1]
ROOT = CONVERTER.parent  # the checkout, or the standalone app's Contents/Resources
O_SYMLINK, F_GETPATH = 0x200000, 50  # from macOS's fcntl.h: open a link itself; the path of an open file


def real_home():
    """The user's home folder from the user database, not $HOME (tests and test starts change that)."""
    return Path(os.path.realpath(pwd.getpwuid(os.getuid()).pw_dir))


def expand(folder, home=None):
    """"~/..." as a path below `home` (default: $HOME, as every Mac program sees it)."""
    text = str(folder)
    remember(text)
    if text == "~" or text.startswith("~/"):
        return Path(home or os.environ.get("HOME") or real_home()) / text[2:]
    return Path(text)


def shown(path, home=None):
    """A path as messages show it: with ~ for the home folder."""
    path, home = Path(path), Path(home or os.environ.get("HOME") or real_home())
    remember(path)
    try:
        return "~/" + path.relative_to(home).as_posix()
    except ValueError:
        return str(path)


def plain(name):
    """One form of a name: が may be one character or two, and which one comes depends on the program that gives it (an
    app's arguments always have two). For macOS both are the same file."""
    return unicodedata.normalize("NFC", str(name))


def spot(path):
    """Where a path is, spelled as the disk has it (macOS doesn't tell "Saves" from "saves"), whether or not something is
    there yet. The path itself isn't followed when it is a link."""
    path, rest, flags = Path(path), [], os.O_RDONLY | O_SYMLINK
    while True:
        try:
            handle = os.open(path, flags)
            break
        except OSError:
            if path == path.parent:
                return plain(os.path.join(path, *rest))
            path, rest, flags = path.parent, [path.name, *rest], os.O_RDONLY
    try:
        real = fcntl.fcntl(handle, F_GETPATH, bytes(1024)).split(b"\0")[0].decode("utf-8", "surrogateescape")
    finally:
        os.close(handle)
    return plain(os.path.join(real, *rest))


def same(one, two):
    """Do both paths lead to the same place? Also through links."""
    return spot(one) == spot(two) or spot(os.path.realpath(one)) == spot(os.path.realpath(two))


def inside(path, folder):
    """Is the path this folder, or something in it? Links are followed."""
    path, folder = spot(os.path.realpath(path)), spot(os.path.realpath(folder))
    return path == folder or path.startswith(folder.rstrip("/") + "/")


def unlock(copy):
    """Files from a CD are read-only, and Finder can lock files. A copy of one must be neither: an app has to be signed
    and may be deleted, and a game writes to its saves. Never use this on the user's own files."""
    state = os.lstat(copy)
    if stat.S_ISDIR(state.st_mode) or state.st_flags & stat.UF_IMMUTABLE or not state.st_mode & stat.S_IWUSR:
        subprocess.run(["/usr/bin/chflags", "-R", "nouchg", str(copy)], capture_output=True)
        subprocess.run(["/bin/chmod", "-R", "u+rwX", str(copy)], capture_output=True)


def alive(pid):
    """Is there a process with this number?"""
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        pass
    return True


def data_dir():
    value = os.environ.get("GAMETRANSFER_DATA_DIR", "").strip()
    if value:
        return Path(value).expanduser().absolute()
    if any(part.endswith(".app") for part in ROOT.parts):
        return real_home() / "Library/Application Support/Game Transfer"
    return ROOT / "tools"


def runtimes_dir():
    """The cache of downloaded Mac engines. It can be deleted at any time."""
    return data_dir() / "runtimes"


def unity_dir():
    """The imported game-porter (engines/unity)."""
    return Path(os.environ.get("GAMETRANSFER_UNITY_DIR") or ROOT / "engines" / "unity")


def load_config(path=None):
    """The settings: <data folder>/settings.json, or {} when there is none."""
    from .model import InputError
    path = Path(path) if path else data_dir() / "settings.json"
    try:
        found = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
    except ValueError:
        found = None
    if not isinstance(found, dict):
        raise InputError(f"The settings file {shown(path)} is damaged. Repair it, or delete it to start afresh.")
    return found
