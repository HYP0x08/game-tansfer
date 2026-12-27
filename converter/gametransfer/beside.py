"""What a game writes beside its program, when it is played without converting it.

On Windows a game can keep its settings, its players' levels or its progress beside its program. Here that program is in
an app in the temporary folder, with clones of the game's files beside it. So the user's own files are never written to,
but the app is deleted after the game. What the game has written, changed or deleted there therefore goes into a folder
of its own, and is put back at the next start. A game that writes nothing there, the normal case, leaves nothing behind.
"""
import errno
import fcntl
import json
import os
import shutil
from contextlib import contextmanager
from pathlib import Path

from . import folders, macapp
from .detect import some
from .model import reason
from .paths import expand, shown
from .saves import default_folder

BASE = "~/Library/Application Support/Game Transfer/Beside the program"


class Beside:
    """For an AppBuilder that has the game's files in Resources, with links to them in MacOS (engines/godot.py). For the
    game both are one folder: some versions of an engine work in the one, some in the other. own: names in there that
    are the app's and not the game's."""

    def __init__(self, app, game, own):
        self.resources, self.macos, self.game = app.resources, app.macos, game.folder
        self.own = {name.lower() for name in own}
        self.place = expand(BASE) / Path(default_folder(game)).name  # two games with one title share their saves, too
        self.links = {path.name for path in self.macos.iterdir() if path.is_symlink()}
        if self.place.is_dir():
            self._put_back(app.path.with_name("kept"))
        self.before = self._files()

    def _files(self):
        """{path: (size, time, where it is)}"""
        out = {}
        for top in (self.resources, self.macos):
            for file in folders.files(top):
                path = file.relative_to(top)
                name = path.parts[0]
                replaced = top == self.resources and name in self.links and not (self.macos / name).is_symlink()
                if not file.is_symlink() and not replaced and name.lower() not in self.own:
                    about = file.stat()
                    out[path.as_posix()] = about.st_size, about.st_mtime_ns, file
        return out

    def _put_back(self, copy):
        with _alone(self.place):
            macapp.clone(self.place, copy)
        deleted = _deleted(copy)
        for path in [path for path in self._files() if path in deleted]:
            folders.remove(self.resources / path)
            folders.remove(self.macos / path)
        for file in folders.files(copy):
            path = file.relative_to(copy)
            if path.parts[0].lower() not in self.own:
                _make_room(self.resources, path)
                (self.resources / path).parent.mkdir(parents=True, exist_ok=True)
                os.replace(file, self.resources / path)
                if not os.path.lexists(self.macos / path.parts[0]):
                    (self.macos / path.parts[0]).symlink_to(f"../Resources/{path.parts[0]}")
                    self.links.add(path.parts[0])
        shutil.rmtree(copy, ignore_errors=True)

    def keep(self):
        """After the game. Returns what the user has to know, or None. Another window of the game may do that at the same
        time: only the files that this one has changed are touched, each in one step."""
        try:
            now = self._files()
            new = [path for path in now if now[path][:2] != self.before.get(path, ())[:2]]
            gone = [path for path in self.before if path not in now]
            if not new and not gone:
                return None
            self.place.mkdir(parents=True, exist_ok=True)
            with _alone(self.place):
                deleted = _deleted(self.place) - set(new) | {path for path in gone if os.path.lexists(self.game / path)}
                for path in gone:
                    folders.remove(self.place / path)
                for path in new:
                    _make_room(self.place, Path(path))
                    _move(now[path][2], self.place / path)
                if deleted != _deleted(self.place):
                    _move(self._list(deleted), self.place / folders.DELETED)
        except OSError as exc:
            return f"What the game has written beside its program couldn't be kept: {reason(exc)}."
        return (f"The game has written, changed or deleted files beside its program: {some(sorted(new + gone))}. Your "
                f"own copy of the game stays as it was. The changes are kept in {shown(self.place)}, and the game finds "
                "them again the next time you play it this way.")

    def _list(self, deleted):
        file = self.resources / folders.DELETED
        file.write_text(json.dumps(sorted(deleted), ensure_ascii=False), encoding="utf-8")
        return file


def _deleted(place):
    """The files that came with the game and that it has deleted."""
    try:
        return set(json.loads((place / folders.DELETED).read_text(encoding="utf-8")))
    except (OSError, ValueError, TypeError):
        return set()


def _make_room(top, path):
    """Before a file gets to this place: a folder with its name goes, and so does a file with the name of one of its
    folders. The game has made one of the other, or its next version has."""
    for folder in reversed(path.parents):
        if not (top / folder).is_dir():
            folders.remove(top / folder)
    if (top / path).is_dir():
        folders.remove(top / path)


def _move(file, target):
    """In one step, also when the user's home is on another disk than the temporary folder."""
    target.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.replace(file, target)
    except OSError as exc:
        if exc.errno != errno.EXDEV:
            raise
        draft = target.with_name(f"{folders.OURS}-{os.getpid()}")
        try:
            shutil.copy2(file, draft)
            os.replace(draft, target)
        finally:
            folders.remove(draft)


@contextmanager
def _alone(place):
    """Only one program at a time. macOS forgets the lock by itself when a program ends."""
    handle = os.open(place, os.O_RDONLY)
    try:
        fcntl.flock(handle, fcntl.LOCK_EX)
        yield
    finally:
        os.close(handle)
