"""Read Godot's pack files and the project settings in them. Packs are only read; write() makes a new file.

A pack is a .pck file, or it is appended to the game's .exe. Its header says format and engine version; its directory
lists every file with place, size and MD5. What the four formats count their places from (docs/godot.md):

    format  engine      a file's place                       in an .exe counted from
    1       3.x         its own offset                       the start of the .exe
    2       4.0 to 4.2  the header's file base + its offset  the start of the .exe
    2       4.3, 4.4    the same, with the flag RELATIVE     the start of the pack
    3, 4    4.5 on      the same                             the start of the pack

So a pack of the first two kinds can't just be cut out of the .exe: write() corrects its places.
"""
import hashlib
import mmap
import os
import re
import struct
from collections import namedtuple
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from .pe import opened

MAGIC = b"GDPC"
ENCRYPTED, RELATIVE = 1, 2                             # flags of a pack: its directory is encrypted; see above
FILE_ENCRYPTED, FILE_REMOVED, FILE_DELTA = 1, 2, 4     # flags of a file in it
NEWEST_FORMAT = 4
CHUNK = 1 << 22

Entry = namedtuple("Entry", "name offset size md5 flags")  # offset: counted from the start of the whole file on disk


class PackError(Exception):
    """A pack that can't be read: damaged, cut off, or of a newer kind."""


class NoPack(PackError):
    """There is no pack in this file."""


class NewerPack(PackError):
    """A pack of a Godot version that came out after this program. Its version is in the message."""


class Pack:
    """The pack in a .pck or .exe file. Use as a context manager: it keeps the file open (memory-mapped, so its size
    doesn't matter). Raises NoPack, PackError or OSError.

    start, end   where it is in the file; embedded: it is inside another file
    linkable     the engine finds the pack in this very file when the file is given to it under the name <app>.pck
    version      (major, minor, patch) of the engine that made it
    entries      {name without "res://": Entry}; empty when the directory is encrypted
    """

    def __init__(self, path):
        self.path = Path(path)
        with open(path, "rb") as f:
            try:
                self.data = mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ)
            except ValueError:
                raise NoPack("The file is empty.") from None
        try:
            place = _locate(self.data, self.path)
            if place is None:
                raise NoPack("There is no Godot pack in this file.")
            self.start, self.end, self.linkable = place
            self._read()
        except (struct.error, OverflowError):  # a place behind the end, or behind the end of everything
            self.data.close()
            raise PackError("The pack is cut off, or its list of files is damaged.") from None
        except PackError:
            self.data.close()
            raise

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.data.close()

    @property
    def embedded(self):
        return self.start > 0

    # ---- header and directory ---------------------------------------------------------------------------------------
    def _read(self):
        data, at = self.data, self.start
        self.format, major, minor, patch = struct.unpack_from("<4I", data, at + 4)
        self.version = major, minor, patch
        self.flags = self.base = 0
        self.entries, self._places = {}, []  # _places: where in the file the offsets stand that write() has to correct
        if self.format > NEWEST_FORMAT:
            if self.format < 100 and 4 <= major < 10:
                raise NewerPack(f"{major}.{minor}")
            raise PackError("The pack's header is damaged.")
        if self.format >= 2:
            self.flags, self.base = struct.unpack_from("<IQ", data, at + 20)
        self.encrypted = bool(self.flags & ENCRYPTED)
        self.relative = self.format >= 3 or bool(self.flags & RELATIVE)
        origin = self.base + (self.start if self.relative else 0)
        if self.format >= 3:  # the directory is behind the files
            at += struct.unpack_from("<Q", data, at + 32)[0]
        else:
            at += 20 + (12 if self.format == 2 else 0) + 64
        count = struct.unpack_from("<I", data, at)[0]
        if self.encrypted:
            return
        tail = 36 if self.format >= 2 else 32
        if count * (4 + tail) > self.end - at:
            raise PackError("The pack's list of files is damaged.")
        at += 4
        for _ in range(count):
            length = struct.unpack_from("<I", data, at)[0]
            at += 4
            if length > self.end - at:
                raise PackError("The pack's list of files is damaged.")
            name = data[at:at + length].rstrip(b"\0").decode("utf-8", "replace")
            at += length
            offset, size, md5 = struct.unpack_from("<QQ16s", data, at)
            flags = struct.unpack_from("<I", data, at + 32)[0] if self.format >= 2 else 0
            if self.format == 1:
                self._places.append(at)
            at += tail
            if name.startswith("res://"):
                name = name[6:]
            entry = Entry(name, origin + offset, size, md5, flags)
            if not flags & FILE_REMOVED and (entry.offset < self.start or entry.offset + size > self.end):
                raise PackError("The pack is cut off, or its list of files is damaged.")
            self.entries[name] = entry

    # ---- the files in it --------------------------------------------------------------------------------------------
    def __contains__(self, name):
        return name in self.entries

    def names(self, *endings):
        """The names with one of these endings (any case), or all, sorted."""
        return sorted(n for n in self.entries if not endings or n.lower().endswith(endings))

    def read(self, name, size=None):
        """The bytes of a file in the pack (or only its first `size`), None when it isn't there or is encrypted."""
        entry = self.entries.get(name)
        if entry is None or entry.flags & (FILE_ENCRYPTED | FILE_REMOVED):
            return None
        return self.data[entry.offset:entry.offset + (entry.size if size is None else min(size, entry.size))]

    def text(self, name):
        data = self.read(name)
        return None if data is None else data.decode("utf-8", "replace")

    def settings(self):
        """The project's Settings, or None when this pack has none that can be read (then it isn't a game's own). As the
        engine does, the text file is taken when the other one is missing: somebody has packed the game again."""
        data = self.read("project.binary")
        if data is None:
            data = self.read("project.godot", MOST_TEXT)
            return Settings(data, self.version[0]) if data else None
        return Settings(data, self.version[0]) if data[:4] == b"ECFG" else None

    def path_of(self, path):
        """A "res://..." or "uid://..." path as names in `entries` are written, whether or not that file is there.
        None for an unknown uid."""
        path = self._by_uid(path) if path.startswith("uid://") else path
        return path and (path[6:] if path.startswith("res://") else path.lstrip("/"))

    def resolve(self, path):
        """The name of the file the engine loads for a "res://..." or "uid://..." path: exported scenes and imported
        pictures are stored under another name. None when it isn't in the pack."""
        name = self.path_of(path)
        for ending in (".remap", ".import") if name else ():
            for target in re.findall(r'^path(?:\.[\w.]+)?="res://(.*)"', self.text(name + ending) or "", re.M):
                if target in self.entries:
                    return target
        return name if name in self.entries else None

    def _by_uid(self, uid):
        """The "res://..." path of a "uid://..." one, from the table that Godot 4 puts into each export."""
        wanted, table = _uid_number(uid), self.read(".godot/uid_cache.bin")
        if wanted is None or not table:
            return None
        try:
            at = 4
            for _ in range(struct.unpack_from("<I", table)[0]):
                number, length = struct.unpack_from("<QI", table, at)
                at += 12 + length
                if number == wanted:
                    return table[at - length:at].decode("utf-8", "replace")
        except struct.error:
            pass
        return None

    # ---- the pack as a file -----------------------------------------------------------------------------------------
    @property
    def movable(self):
        """Whether the bytes of the pack can be cut out as they are."""
        return self.relative or not self.start

    def write(self, dst, progress=None):
        """Write the pack as a .pck file of its own. progress(done, total) in bytes. Not for encrypted packs."""
        if self.encrypted:
            raise PackError("The pack is encrypted.")
        total, done = self.end - self.start, 0
        with open(self.path, "rb") as src, open(dst, "wb") as out:
            src.seek(self.start)
            while done < total:
                data = src.read(min(CHUNK, total - done))
                if not data:
                    raise PackError("The pack is cut off.")
                out.write(data)
                done += len(data)
                if progress:
                    progress(done, total)
            if not self.movable:
                for place in self._places if self.format == 1 else [self.start + 24]:
                    out.seek(place - self.start)
                    out.write(struct.pack("<Q", struct.unpack_from("<Q", self.data, place)[0] - self.start))

    def damaged(self, progress=None, threads=None):
        """The names of the files whose content doesn't fit the MD5 in the directory. progress(done, total) in bytes.
        Files without a usable MD5 (encrypted ones, and those of packs made by Godot 3's PCKPacker) aren't checked."""
        todo = sorted((e for e in self.entries.values() if any(e.md5) and not e.flags), key=lambda e: e.offset)
        total, done, bad = sum(e.size for e in todo), 0, []
        with open(self.path, "rb") as f, ThreadPoolExecutor(threads or min(8, os.cpu_count() or 2)) as pool:
            def check(part):
                return sum(e.size for e in part), [e.name for e in part if _md5(f.fileno(), e) != e.md5]
            for size, names in pool.map(check, _parts(todo, max(CHUNK, total // 200))):
                done += size
                bad += names
                if progress and total:
                    progress(done, total)
        return bad

    def fingerprint(self):
        """The same for two packs with the same files in them."""
        return hashlib.md5(repr(sorted((e.name, e.size, e.md5) for e in self.entries.values())).encode()).hexdigest()

    def checkable(self):
        """How many files damaged() can check."""
        return sum(1 for e in self.entries.values() if any(e.md5) and not e.flags)


def _parts(entries, size):
    """The entries in groups of about `size` bytes."""
    part, room = [], size
    for entry in entries:
        part.append(entry)
        room -= entry.size
        if room <= 0:
            yield part
            part, room = [], size
    if part:
        yield part


def _md5(handle, entry):
    digest, at, left = hashlib.md5(), entry.offset, entry.size
    while left:
        data = os.pread(handle, min(left, CHUNK), at)
        if not data:
            break
        digest.update(data)
        at, left = at + len(data), left - len(data)
    return digest.digest()


# ---- finding the pack in a file -------------------------------------------------------------------------------------
def _locate(data, path):
    """(start, end, linkable) of the pack, or None."""
    if data[:4] == MAGIC:
        return 0, len(data), True
    place = _before(data, len(data))
    if place:
        return (*place, True)
    # A program that was signed after the export has the signature behind the pack. Godot 3.6 and 4 then find the pack
    # through the program's "pck" section, but only in the running program itself, not in a file given as its .pck.
    program = opened(path)
    if not program:
        return None
    with program:
        for name, _address, _virtual, raw, size in program.sections:
            if name == "pck" and raw:
                place = _before(data, raw + size)
                if place:
                    return (*place, False)
                start = data.find(MAGIC, raw, raw + 12)  # the pack begins on the next 8-byte border
                if start >= 0:
                    return start, min(raw + size, len(data)), False
        signature = program.directories[4][0] if len(program.directories) > 4 else 0
        for end in range(signature, max(signature - 8, 0), -1):  # behind up to 7 filling bytes
            place = _before(data, end)
            if place:
                return (*place, False)
    return None


def _before(data, end):
    """(start, end) of an appended pack: it is followed by its size (8 bytes) and the magic word."""
    if end < 32 or end > len(data) or data[end - 4:end] != MAGIC:
        return None
    size = struct.unpack_from("<Q", data, end - 12)[0]
    start = end - 12 - size
    return (start, end - 12) if start >= 0 and size >= 24 and data[start:start + 4] == MAGIC else None


def _uid_number(uid):
    """The number behind "uid://...": base 34, with the letters a to y and the digits 0 to 8."""
    number = 0
    for char in uid[6:]:
        if "a" <= char <= "z":
            value = ord(char) - 97
        elif "0" <= char <= "9":
            value = ord(char) - 48 + 25
        else:
            return None
        number = number * 34 + value
    return number & 0x7FFFFFFFFFFFFFFF if uid[6:] else None


# ---- project settings -----------------------------------------------------------------------------------------------
NIL, BOOL, INT, FLOAT, STRING = range(5)
STRING_NAME, STRINGS_3, STRINGS_4 = 21, 23, 34  # Variant's type numbers differ from 5 on between Godot 3 and 4
# What OS.has_feature() says yes to in the Mac's release templates; settings can have other values for each of these.
FEATURES_3 = {"OSX", "pc", "release", "standalone", "64"}
FEATURES_4 = {"macos", "pc", "template", "template_release", "release", "single", "64", "system_fonts"}
# The types of the settings that the converter asks for. In a damaged project, or one edited by hand, anything may stand
# there. Settings that aren't in this list are only asked whether they are on.
TEXT, NUMBER, LIST = (str, int, float), (int, float), (list,)
TYPES = {**{f"application/config/{key}": TEXT for key in ("name", "custom_user_dir_name", "icon", "macos_native_icon",
                                                          "windows_native_icon")},
         **{f"display/window/size/{key}": NUMBER for key in ("mode", "viewport_width", "viewport_height",
                                                             "window_width_override", "window_height_override")},
         **dict.fromkeys(("application/run/main_scene", "display/window/stretch/mode",
                          "rendering/renderer/rendering_method", "rendering/quality/driver/driver_name"), TEXT),
         "application/config/features": LIST}


# In project.godot and override.cfg: a [section], or a setting with its value. A text can have several lines
# (its name with the spaces behind it). No pattern may try a long line again and again: a file can be made for that.
LINE = re.compile(r'^\[([^\]\n]+)\]|^([^\s=\[;"][^\n=]*)=[ \t]*("(?:[^"\\]|\\.)*"|[^\n]*)', re.M | re.S)
QUOTED = re.compile(r'"((?:[^"\\]|\\.?)*)("|\Z)', re.S)  # one without an end is found once, not from each \" in it
MOST_TEXT = 1 << 20  # bytes of such a file. A project's settings are some KB
ESCAPES = {"n": "\n", "t": "\t", "r": "\r", "b": "\b", "f": "\f"}


class Settings:
    """project.binary, or the same as a text (project.godot): the project's settings that differ from the engine's
    defaults. `values` has them as stored; get() answers as the engine does on this Mac, where "name.macos" goes before
    "name". Simple values, texts and lists of texts are read; other types (colours, key bindings, ...) are left out."""

    def __init__(self, data, major, cpu="arm64"):
        self.major, self.values = major, {}
        try:
            if data[:4] == b"ECFG":
                self._read(data)
            else:
                self.add(data)
        except struct.error:
            pass  # cut off: what was read until there is used
        custom = self.values.get("_custom_features")
        custom = custom.split(",") if isinstance(custom, str) else custom if isinstance(custom, list) else ()
        self.custom = [c.strip() for c in custom if c.strip()]
        self.features = (FEATURES_4 if major >= 4 else FEATURES_3) | {cpu} | set(self.custom)
        if major >= 4:
            self.features |= {"arm"} if cpu == "arm64" else {"x86"}

    def _read(self, data):
        at = 8
        for _ in range(struct.unpack_from("<I", data, 4)[0]):
            length = struct.unpack_from("<I", data, at)[0]
            key = data[at + 4:at + 4 + length].rstrip(b"\0").decode("utf-8", "replace")
            at += 4 + length
            length = struct.unpack_from("<I", data, at)[0]
            value = _variant(data[at + 4:at + 4 + length], self.major)
            at += 4 + length
            if value is not None:
                self.values[key] = value

    def add(self, text):
        """The settings of a text file. They win over those that are here already, as override.cfg does."""
        section = ""
        for found in LINE.finditer(text.decode("utf-8", "replace")):
            if found[1]:
                section = found[1].strip() + "/"
            else:
                value = _value(found[3].strip())
                if value is not None:
                    self.values[section + found[2].rstrip()] = value

    def get(self, key, default=None):
        """A setting as the Mac engine sees it. With several matching variants ("name.macos", "name.release"), Godot 4
        takes the first, Godot 3 the last. A number becomes a text where one is expected; anything else of another type
        counts as not there."""
        found = [k for k in self.values if k.startswith(key + ".")
                 and any(part.strip() in self.features for part in k[len(key) + 1:].split("."))]
        value, types = self.values.get(found[0 if self.major >= 4 else -1] if found else key), TYPES.get(key)
        if value is None or types and not isinstance(value, types):
            return default
        return str(value) if types is TEXT else value


def _value(text):
    """The value of a setting in a text file, for the same types as _variant()."""
    texts = [re.sub(r"\\(u[0-9a-fA-F]{4}|.)", lambda m: chr(int(m[1][1:], 16)) if len(m[1]) > 1 else
                    ESCAPES.get(m[1], m[1]), one, flags=re.S) for one, end in QUOTED.findall(text) if end]
    if text.startswith(('"', '&"')) and texts:
        return texts[0]
    if re.match(r"(Packed|Pool)StringArray\(", text):
        return texts
    if re.fullmatch(r"-?\d{1,20}(\.\d{1,30})?", text):
        return float(text) if "." in text else int(text)
    return {"true": True, "false": False}.get(text)


def _variant(data, major):
    """The value of an encoded Variant when it is a simple one, a text or a list of texts, else None."""
    if len(data) < 4:
        return None
    kind = struct.unpack_from("<I", data)[0]
    wide, kind = kind >> 16 & 1, kind & 0xFFFF
    try:
        if kind == BOOL:
            return bool(struct.unpack_from("<I", data, 4)[0])
        if kind == INT:
            return struct.unpack_from("<q" if wide else "<i", data, 4)[0]
        if kind == FLOAT:
            return struct.unpack_from("<d" if wide else "<f", data, 4)[0]
        if kind == STRING or kind == STRING_NAME and major >= 4:
            return _string(data, 4)[0]
        if kind == (STRINGS_4 if major >= 4 else STRINGS_3):
            out, at = [], 8
            for _ in range(struct.unpack_from("<I", data, 4)[0]):
                text, at = _string(data, at)
                out.append(text)
            return out
    except struct.error:
        pass
    return None


def _string(data, at):
    length = struct.unpack_from("<I", data, at)[0]
    text = data[at + 4:at + 4 + length].rstrip(b"\0").decode("utf-8", "replace")
    return text, at + 4 + length + (-length % 4)
