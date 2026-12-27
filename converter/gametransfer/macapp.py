"""Build a Mac app: its folders, Info.plist, icon and signature. Backends fill an AppBuilder (docs/architecture.md)."""
import errno
import hashlib
import os
import plistlib
import shutil
import subprocess
from pathlib import Path

from . import icons, macho
from .model import ToolError, TransferError, reason
from .paths import shown, unlock

SAVES_KEY = "GameTransferSaves"    # Info.plist: the folder this app keeps its saves in ("~/...")
ENGINE_KEY = "GameTransferEngine"  # Info.plist: "<engine id> <version>"


def clone(src, dst):
    """Copy a file or a folder as an APFS clone when possible: instant, and it takes no extra space on the same disk."""
    src, dst = Path(src), Path(dst)
    dst.parent.mkdir(parents=True, exist_ok=True)
    done = subprocess.run(["/bin/cp", "-Rc", str(src), str(dst)], capture_output=True, env={"LC_ALL": "C"})
    if done.returncode:
        if b"No space left on device" in done.stderr:
            raise OSError(errno.ENOSPC, os.strerror(errno.ENOSPC), str(dst))
        try:
            if src.is_dir():
                shutil.rmtree(dst, ignore_errors=True)
                shutil.copytree(src, dst, symlinks=True)
            else:
                shutil.copy2(src, dst)
        except shutil.Error as exc:  # one line for every file, which can be thousands
            path, _copy, why = exc.args[0][0]
            if any(os.strerror(errno.ENOSPC) in str(line[2]) for line in exc.args[0]):
                raise OSError(errno.ENOSPC, os.strerror(errno.ENOSPC), str(dst)) from None
            raise TransferError(f"{shown(path)} couldn't be copied: {reason(why)}", str(exc)[:5000]) from None
    unlock(dst)


def own_links(folder):
    """Raise TransferError when a link in this folder of the app leads out of it: an app with one can't be signed, nor
    given away."""
    for top, folders, names in os.walk(folder):
        for name in folders + names:
            link = os.path.join(top, name)
            if os.path.islink(link):
                where = os.path.normpath(os.path.join(top, os.readlink(link)))
                if Path(folder) not in Path(where).parents:
                    raise TransferError(f"The game's folder has a link to another place: "
                                        f"{Path(link).relative_to(folder)} leads to {os.readlink(link)}. Put the files "
                                        "themselves there, then convert again.")


def _part(text):
    """One component of a bundle identifier. Only ASCII letters and digits are allowed; anything else breaks Metal's
    shader compiler when the game runs (its cache folder is named after the identifier). A name with other characters
    keeps what it has of those and gets a short hash, so that two such games don't get the same identifier."""
    text = text.strip()
    plain = "".join(c for c in text.lower() if c.isascii() and c.isalnum())
    if plain and plain == "".join(c for c in text.lower() if c.isalnum()):
        return plain[:60]
    return (plain[:40] or "x") + hashlib.sha1(text.encode("utf-8", "surrogatepass")).hexdigest()[:8]


def identifier(engine, name):
    return f"local.gametransfer.{_part(engine.replace('-', ''))}.{_part(name)}"


class AppBuilder:
    """An .app being put together in a work folder."""

    def __init__(self, path, name, title, bundle_identifier):
        self.path, self.name, self.title, self.identifier = Path(path), name, title, bundle_identifier
        self.contents = self.path / "Contents"
        # The program in Contents/MacOS. codesign crashes when it is called "é" or "が", so only a plain name will do.
        self.executable, self.info, self._icons = name if name.isascii() else "Game", {}, []
        self._base = {}
        self.contents.mkdir(parents=True)

    def _folder(self, name):
        folder = self.contents / name
        folder.mkdir(exist_ok=True)
        return folder

    @property
    def macos(self):
        return self._folder("MacOS")

    @property
    def resources(self):
        return self._folder("Resources")

    @property
    def frameworks(self):
        return self._folder("Frameworks")

    def _inside(self, dst):
        dst = Path(dst)
        dst = dst if dst.is_absolute() else self.contents / dst
        if self.path not in dst.parents:
            raise ValueError(f"{dst} is not inside the app")
        return dst

    def start_from(self, template):
        """Begin with a copy of an existing app, whose program gets this app's name. Only before anything else was put
        into this one."""
        if any(p for p in self.path.rglob("*") if p.is_file()):
            raise ValueError("The app already has files.")
        shutil.rmtree(self.path)
        clone(template, self.path)
        with open(self.contents / "Info.plist", "rb") as f:
            self._base = plistlib.load(f)
        (self.macos / self._base["CFBundleExecutable"]).rename(self.macos / self.executable)

    def copy(self, src, dst):
        """Copy a file or a folder of the game (or of its engine) into the app."""
        dst, src = self._inside(dst), Path(os.path.realpath(src))
        if dst.exists():
            raise FileExistsError(dst)
        clone(src, dst)
        own_links(dst)
        return dst

    def write(self, dst, data, mode=None):
        dst = self._inside(dst)
        dst.parent.mkdir(parents=True, exist_ok=True)
        dst.write_bytes(data.encode("utf-8") if isinstance(data, str) else data)
        if mode is not None:
            os.chmod(dst, mode)
        return dst

    def icon(self, source):
        """Offer an icon: a path (.icns, .ico, .png, .exe) or such a file's bytes. The first usable one is taken."""
        self._icons.append(source)

    def finish(self, version="1.0", extra_icons=()):
        """Write the icon and Info.plist. `info` wins over everything but the program's name."""
        program = self.macos / self.executable
        if not program.is_file():
            raise TransferError("The app has no program to start.", str(program))
        os.chmod(program, 0o755)
        info = dict(self._base)
        info.update({
            "CFBundleDevelopmentRegion": info.get("CFBundleDevelopmentRegion", "en"),
            "CFBundleDisplayName": self.title,
            "CFBundleIdentifier": self.identifier,
            "CFBundleInfoDictionaryVersion": "6.0",
            "CFBundleName": self.title,
            "CFBundlePackageType": "APPL",
            "CFBundleShortVersionString": version,
            "CFBundleVersion": version,
            "LSApplicationCategoryType": "public.app-category.games",
            "NSHighResolutionCapable": info.get("NSHighResolutionCapable", True),
            "NSPrincipalClass": info.get("NSPrincipalClass", "NSApplication"),
        })
        minimum = macho.minimum_macos(program)
        if minimum and "LSMinimumSystemVersion" not in self._base:
            info["LSMinimumSystemVersion"] = minimum
        for source in [*self._icons, *extra_icons]:
            made = icons.from_bytes(source) if isinstance(source, bytes) else icons.from_file(source)
            if made:
                self.write("Resources/AppIcon.icns", made)
                info["CFBundleIconFile"] = "AppIcon"
                info.pop("CFBundleIconName", None)  # an icon in the template's asset catalog would win
                break
        info.update(self.info)
        info["CFBundleExecutable"] = self.executable
        self.write("Info.plist", plistlib.dumps(info))
        self.write("PkgInfo", "APPL????")


def sign(app):
    """Sign ad hoc, which Apple Silicon needs to start a program. Extended attributes go first: a download's
    quarantine flag, and Finder's own notes such as a colour tag, which codesign rejects. (-s: links aren't followed.)"""
    subprocess.run(["/usr/bin/xattr", "-crs", str(app)], capture_output=True)
    for command in (["--force", "--deep", "--sign", "-"], ["--verify", "--deep", "--strict"]):
        done = subprocess.run(["/usr/bin/codesign", *command, str(app)], capture_output=True, text=True)
        if done.returncode:
            # codesign writes every program anew. When there is no space for that, it only speaks of an "internal error"
            programs = [f for f in Path(app).rglob("*") if f.is_file() and not f.is_symlink() and macho.slices(f)]
            if shutil.disk_usage(app).free < max((f.stat().st_size for f in programs), default=0) + (4 << 20):
                raise OSError(errno.ENOSPC, os.strerror(errno.ENOSPC), str(app))
            raise ToolError("macOS could not sign the app.", done.stderr.strip()[-2000:])


def info(app):
    """An app's Info.plist, or {}."""
    try:
        with open(Path(app) / "Contents/Info.plist", "rb") as f:
            found = plistlib.load(f)
        return found if isinstance(found, dict) else {}
    except Exception:  # damaged files raise all kinds of errors
        return {}


def program(app):
    """The path of an app's main program."""
    return Path(app) / "Contents/MacOS" / info(app).get("CFBundleExecutable", Path(app).stem)
