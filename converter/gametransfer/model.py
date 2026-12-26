"""What the engine backends and the common pipeline tell each other. See docs/architecture.md for the contract."""
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple


class TransferError(Exception):
    """Something that stops the work. The message is meant for the user; `detail` is for the report."""
    kind = "conversion"

    def __init__(self, message, detail=""):
        super().__init__(message)
        self.detail = detail


class InputError(TransferError):
    """The chosen file or folder can't be used."""
    kind = "input"


class ToolError(TransferError):
    """Something that has to be on this Mac isn't there (a runtime, a program, the internet)."""
    kind = "tool"


class Source:
    """What the user chose: a file (an .exe, a .pck, ...) or the game's folder. Backends only read it."""

    def __init__(self, path):
        self.path = Path(path).expanduser().absolute()
        if not self.path.exists():
            raise InputError(f"{self.path} doesn't exist.")
        self.is_file = self.path.is_file()
        self.folder = self.path.parent if self.is_file else self.path  # where the game's other files would be
        self._pe = {}

    def files(self, pattern="*"):
        """Files directly in the folder, sorted by name without regard to case."""
        try:
            found = [p for p in self.folder.glob(pattern) if p.is_file() and not p.name.startswith("._")]
        except OSError:
            return []
        return sorted(found, key=lambda p: p.name.lower())

    def programs(self):
        """The .exe files to look at: the chosen one, or all in the folder."""
        if self.is_file:
            return [self.path] if self.path.suffix.lower() == ".exe" else []
        return [p for p in self.files() if p.suffix.lower() == ".exe"]

    def find(self, *names):
        """The first of these paths (relative to the folder, any case) that exists, or None."""
        for name in names:
            here = self.folder
            for part in Path(name).parts:
                try:
                    here = next(p for p in here.iterdir() if p.name.lower() == part.lower())
                except (StopIteration, OSError):
                    break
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
    support: str = "supported"      # "supported", "experimental" or "recognized" (no backend can convert it)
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
    seed: List[Path] = field(default_factory=list)  # saves that came with the Windows game: copied into an empty folder
    windows: Optional[str] = None   # where the Windows version keeps them, for people
    note: Optional[str] = None      # something the user should know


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


@dataclass
class RunSpec:
    """How to play the Windows game as it is, without making an app."""
    argv: List[str]
    env: Dict[str, str] = field(default_factory=dict)
    cwd: Optional[str] = None


def plain_text(text):
    """A title without control characters (Info.plist can't have them) and double spaces."""
    return re.sub(r"\s+", " ", re.sub(r"[\x00-\x1f\x7f]+", " ", text or "")).strip()


def plain_name(text, fallback="Game"):
    """A file name for the app: nothing that a Mac or a Windows disk doesn't allow (saves may be kept on one), and at
    most 200 bytes, so that "Play <name> in test mode.command" fits as well."""
    name = plain_text(re.sub(r'[*?"<>|]+', "", re.sub(r"[/:\\]+", " ", text or ""))).strip(" .")
    return name.encode("utf-8")[:200].decode("utf-8", "ignore").rstrip(" .") or fallback
