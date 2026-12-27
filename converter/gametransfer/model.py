"""What the engine backends and the common pipeline tell each other. See docs/architecture.md for the contract."""
import os
import re
import stat
from dataclasses import dataclass, field
from fnmatch import fnmatchcase
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from .paths import expand, plain, shown

DISKS = Path("/Volumes")  # where each disk that is connected has a folder


class TransferError(Exception):
    """Something that stops the work. The message is meant for the user, and so is `advice`: a list of what helps.
    `detail` is for the report."""
    kind = "conversion"

    def __init__(self, message, detail="", advice=()):
        super().__init__(message)
        self.detail, self.advice = detail, list(advice)


class InputError(TransferError):
    """The chosen file or folder can't be used."""
    kind = "input"


class ToolError(TransferError):
    """Something that has to be on this Mac isn't there (a runtime, a program, the internet)."""
    kind = "tool"


def reason(exc):
    """What went wrong, for people: "Permission denied", not "[Errno 13] Permission denied: '/x/y'". (Python writes a
    name with an apostrophe in double quotes.)"""
    return re.sub(r"^\[Errno \d+\] (.*?)(: ['\"].*)?$", r"\1", str(exc), flags=re.DOTALL)


def not_allowed(where):
    return InputError(f"macOS doesn't allow access to {where}. Allow it in System Settings > Privacy & Security > Files & "
                      "Folders, or, if the files belong to another user, in Finder under File > Get Info > Sharing & "
                      "Permissions.")


def disk_gone(path):
    """The error for a path on a disk that isn't connected, else None. macOS itself only says "Permission denied" when
    something is to be made there: nobody else may add a folder to those of the disks."""
    real = Path(os.path.realpath(path))
    disk = DISKS / real.relative_to(DISKS).parts[0] if DISKS in real.parents else None
    if disk is None or os.path.lexists(disk):
        return None
    return InputError(f"{shown(path)} can't be reached now: there is no disk called {disk.name}. Connect it, or check "
                      "its name.")


class Source:
    """What the user chose: a file (an .exe, a .pck, ...) or the game's folder. Backends only read it. Names are
    compared as macOS does it, and a file that can't be looked at doesn't hide the others."""
    UNINSTALLER = re.compile(r"unins(\d|t)|卸[载載]|アンインスト", re.I)

    def __init__(self, path):
        self.path = expand(path).absolute()
        try:
            self.is_file = stat.S_ISREG(os.stat(self.path).st_mode)
        except (FileNotFoundError, NotADirectoryError):
            raise disk_gone(self.path) or InputError(f"{self.path} doesn't exist.") from None
        except OSError as exc:
            raise self._refused(exc) from None
        self.folder = self.path.parent if self.is_file else self.path  # where the game's other files would be

    def check(self):
        """Raise InputError when the chosen file or folder can't be read. To the methods below it looks empty then."""
        try:
            os.listdir(self.folder)
            if self.is_file:
                open(self.path, "rb").close()
        except OSError as exc:
            raise self._refused(exc) from None

    def _refused(self, exc):
        where = exc.filename or self.path
        if isinstance(exc, PermissionError):
            return not_allowed(where)
        return InputError(f"{where} can't be read: {reason(exc)}.")

    @staticmethod
    def names(folder):
        """The names in a folder, sorted without regard to case; none when it can't be read. macOS's own notes
        (.DS_Store, and ._Game.exe on a disk for Windows) aren't among them."""
        try:
            found = os.listdir(folder)
        except OSError:
            return []
        return sorted((name for name in found if name != ".DS_Store" and not name.startswith("._")), key=str.lower)

    def files(self, pattern="*"):
        """Files directly in the folder, sorted by name without regard to case. The pattern fits in any case."""
        return [self.folder / name for name in self.names(self.folder)
                if fnmatchcase(plain(name).lower(), pattern.lower()) and os.path.isfile(self.folder / name)]

    def programs(self):
        """The .exe files to look at: the chosen one, or all in the folder, without uninstallers if there are others."""
        if self.is_file:
            return [self.path] if self.path.suffix.lower() == ".exe" else []
        found = [p for p in self.files() if p.suffix.lower() == ".exe"]
        return [p for p in found if not self.UNINSTALLER.search(p.name)] or found

    def find(self, *names):
        """The first of these paths (relative to the folder, any case) that exists, or None."""
        for name in names:
            here = self.folder
            for part in Path(name).parts:
                hits = [found for found in self.names(here) if plain(found).lower() == plain(part).lower()]
                if not hits:
                    break
                here = here / hits[0]
            else:
                return here
        return None


@dataclass
class Game:
    """One recognised game."""
    engine: str                     # the backend's ID, e.g. "godot"
    engine_name: str                # for people, e.g. "Godot", "RPG Maker MV"
    title: str                      # the game's own title, any script
    folder: Path                    # the folder with the game's files
    engine_version: Optional[str] = None
    exe: Optional[Path] = None      # its Windows program, when known (icon, version text)
    company: Optional[str] = None
    # Or "supported": a real game was converted, started and played; the backend has to say so itself. "recognized": no
    # backend can convert it.
    support: str = "experimental"
    app_name: Optional[str] = None  # the .app's name without extension; default: made from the exe's name or title
    whole_folder: bool = True       # the game is everything in `folder`; False: only some files of it (a single .exe)
    evidence: List[str] = field(default_factory=list)  # why it was recognised, for people
    problems: List[str] = field(default_factory=list)  # plain reasons why it can't be converted at all
    facts: Dict[str, Any] = field(default_factory=dict)  # the backend's own findings; JSON values, goes in the report


@dataclass
class Action:
    """What the user can do about something that is missing."""
    kind: str                       # "tool", or a package kind that install_package() takes
    label: str
    instructions: str
    url: Optional[str] = None
    install_dir: Optional[str] = None
    accept_extensions: List[str] = field(default_factory=list)


@dataclass
class Need:
    """One line of the checklist before converting."""
    id: str                         # unique within one game
    name: str
    kind: str                       # "engine", "tool", "package" or "plugin"
    status: str                     # "ready", "missing", "unsupported", "warning" or "optional"
    summary: str                    # plain language
    detail: Optional[str] = None
    version_needed: Optional[str] = None
    files: List[str] = field(default_factory=list)
    action: Optional[Action] = None

    @property
    def blocking(self):
        return self.status in ("missing", "unsupported")

    @property
    def overridable(self):          # --allow-missing-packages converts without it
        return self.kind in ("package", "plugin")

    def as_json(self):
        out = {k: v for k, v in self.__dict__.items() if k != "action"}
        out.update(blocking=self.blocking, overridable=self.overridable,
                   action=dict(self.action.__dict__) if self.action else None)
        return out


@dataclass
class SaveSpec:
    """Where the Mac app keeps its saves. The app must read and write them in `folder` and nowhere else, create the
    folder when it is missing, and work when it is a link to another folder: that is how the user moves the saves."""
    folder: str                     # starts with "~/"
    seed: List[Path] = field(default_factory=list)  # saves that came with the Windows game: copied when there are none
    windows: Optional[str] = None   # where the Windows version keeps them, for people
    note: Optional[str] = None      # something the user should know: said after converting and at the first `play`


@dataclass
class PictureSpec:
    """How the engine itself can write a PNG picture of what it draws. (Taking a picture of the screen instead would
    need the user's permission for screen recording.)"""
    files: str                      # glob pattern relative to the home folder; the last one in name order is looked at
    args: Optional[List[str]] = None  # for a second, short start that makes it; None: made during the test start
    env: Dict[str, str] = field(default_factory=dict)
    timeout: float = 40             # seconds the second start may take; it is stopped then


@dataclass
class BootSpec:
    """How to test-start the converted app, and how to see from its messages that it works."""
    args: List[str] = field(default_factory=list)
    env: Dict[str, str] = field(default_factory=dict)
    # (key, regular expression, what it shows): each has to match a line of the output or of the log files
    markers: List[Tuple[str, str, str]] = field(default_factory=list)
    failures: List[Tuple[str, str]] = field(default_factory=list)  # (regular expression, what it means): a crash
    log_files: List[str] = field(default_factory=list)  # further logs, glob patterns relative to the home folder
    timeout: float = 60             # seconds until every marker must have been seen
    watch: float = 6                # seconds it must keep running after that
    picture: Optional[PictureSpec] = None  # optional: check that the first screen isn't empty
    # What has to be added so that the check plays no sound. (In test mode the player wants to hear something.)
    mute_args: List[str] = field(default_factory=list)
    mute_env: Dict[str, str] = field(default_factory=dict)
    # The same start without showing anything, if the engine can do that. It is tried first.
    quiet: Optional["BootSpec"] = None
    # Only in `quiet`:
    screen: bool = True             # False: it needs nothing from the screen, not even a hidden window; macOS checks that
    # The engine's .app in the cache (its path in there). It is started in place of the app's own program, a copy of it:
    # macOS checks every new program at its first start, and shows a window when that takes long. It may also read what
    # lies next to it. "{app}" in the arguments stands for the app.
    engine: Optional[str] = None
    sure: bool = False              # a problem that it finds is one with a window, too: no second start is needed


@dataclass
class RunSpec:
    """How to play the Windows game as it is, without making an app."""
    argv: List[str]
    env: Dict[str, str] = field(default_factory=dict)
    cwd: Optional[str] = None
    after: Any = None  # a function that is called once the game has ended. It returns a text for the user, or None


def plain_text(text):
    """A title without control characters and halves of emoji (Info.plist can't have them), and without double spaces."""
    return re.sub(r"\s+", " ", re.sub(r"[\x00-\x1f\x7f\ud800-\udfff]+", " ", text or "")).strip()


def plain_name(text, fallback="Game"):
    """A file name for the app: nothing that a Mac or a Windows disk doesn't allow (saves may be kept on one), and at
    most 200 bytes, so that "Play <name> in test mode.command" fits as well."""
    name = plain_text(re.sub(r'[*?"<>|]+', "", re.sub(r"[/:\\]+", " ", text or ""))).strip(" .")
    return name.encode("utf-8")[:200].decode("utf-8", "ignore").rstrip(" .") or fallback
