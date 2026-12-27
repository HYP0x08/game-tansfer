"""What a converter needs from a Windows program (a PE file): processor, sections, DLLs it uses, icon, version text.
The program is only read, never run. Damaged files raise PEError or give empty answers, nothing else."""
import mmap
import struct
from pathlib import Path

MACHINES = {0x8664: "x64", 0x14C: "x86", 0xAA64: "arm64"}
RT_ICON, RT_GROUP_ICON, RT_VERSION = 3, 14, 16
MOST_IMAGES = 100  # no icon has more; a damaged one can claim thousands
# Limits for programs that were made to keep us busy: a few KB can name the same data millions of times.
MOST_RESOURCES, MOST_BYTES = 5000, 1 << 26  # of one type, all together
LONGEST_NAME = 256  # characters
MOST_SECTIONS = 1000  # normal programs have about ten


class PEError(Exception):
    pass


class PE:
    """Use as a context manager: it keeps the file open (memory-mapped, so its size doesn't matter)."""

    def __init__(self, path):
        self.path = Path(path)
        with open(path, "rb") as f:
            try:
                self.data = mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ)
            except ValueError:
                raise PEError("The file is empty.") from None
        try:
            self._headers()
        except struct.error:
            self.data.close()
            raise PEError("The file is cut off.") from None
        except PEError:
            self.data.close()
            raise

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.data.close()

    def _headers(self):
        d = self.data
        if d[:2] != b"MZ":
            raise PEError("Not a Windows program.")
        pe = struct.unpack_from("<I", d, 0x3C)[0]
        if d[pe:pe + 4] != b"PE\0\0":
            raise PEError("Not a Windows program.")
        machine, sections, _time, _sym, _nsym, optional_size = struct.unpack_from("<HHIIIH", d, pe + 4)
        self.machine = MACHINES.get(machine, hex(machine))
        optional = pe + 24
        directories = optional + (112 if struct.unpack_from("<H", d, optional)[0] == 0x20B else 96)
        count = struct.unpack_from("<I", d, directories - 4)[0]
        self.directories = [struct.unpack_from("<II", d, directories + 8 * i) for i in range(min(count, 16))]
        self.sections = []  # (name, virtual address, virtual size, file offset, file size)
        for i in range(min(sections, MOST_SECTIONS)):
            at = optional + optional_size + 40 * i
            size, address, raw_size, raw = struct.unpack_from("<IIII", d, at + 8)
            self.sections.append((bytes(d[at:at + 8]).rstrip(b"\0").decode("latin-1"), address, size, raw, raw_size))

    def offset(self, address):
        """The file offset of a virtual address (RVA), or None."""
        for _name, start, size, raw, raw_size in self.sections:
            if start <= address < start + max(size, raw_size) and address - start < raw_size:
                return raw + address - start
        return None

    @property
    def end(self):
        """Where the program itself ends; anything after it (a pack, an archive) was appended."""
        return max([raw + size for _n, _a, _v, raw, size in self.sections if raw] or [0])

    def has_section(self, *names):
        return any(s[0].lower() in names for s in self.sections)

    # ---- imports ------------------------------------------------------------------------------------------------
    def imports(self):
        """Names of the DLLs it uses, in lower case."""
        found = set()
        for index, entry, name_at in ((1, 20, 12), (13, 32, 4)):  # import table, delay-load table
            if index >= len(self.directories) or not self.directories[index][0]:
                continue
            at = self.offset(self.directories[index][0])
            for i in range(1024):
                if at is None or at + (i + 1) * entry > len(self.data):
                    break
                name = struct.unpack_from("<I", self.data, at + i * entry + name_at)[0]
                where = self.offset(name) if name else None
                if where is None:
                    break
                end = self.data.find(b"\0", where, where + 260)
                if end > where:  # -1: no file name is that long, so the table is damaged
                    found.add(bytes(self.data[where:end]).decode("latin-1").lower())
        return found

    # ---- resources ----------------------------------------------------------------------------------------------
    def resources(self, kind):
        """[(name or number, data)] of one resource type, in the program's order."""
        out, read, room = [], {}, MOST_BYTES
        for name, where, size in self._places(kind):
            if (where, size) not in read:
                if size > room:
                    continue
                read[where, size], room = bytes(self.data[where:where + size]), room - size
            out.append((name, read[where, size]))
        return out

    def resource_names(self, kind):
        """Their names and numbers alone: the data can be hundreds of MB."""
        return [name for name, _where, _size in self._places(kind)]

    def _places(self, kind):
        """[(name or number, file offset, size)] of the resources of one type."""
        base = self.offset(self.directories[2][0]) if len(self.directories) > 2 and self.directories[2][0] else None
        out, seen = [], 0
        try:
            for number, at, is_folder in self._entries(base, base) if base is not None else ():
                for name, language, deeper in self._entries(base, at) if number == kind and is_folder else ():
                    seen += 1
                    if seen > MOST_RESOURCES:
                        return out
                    leaf = next(iter(self._entries(base, language)), None) if deeper else (0, language, False)
                    if leaf is None or leaf[2]:
                        continue
                    address, size = struct.unpack_from("<II", self.data, leaf[1])
                    where = self.offset(address)
                    if where is not None and where + size <= len(self.data):
                        out.append((name, where, size))
        except struct.error:
            pass
        return out

    def _entries(self, base, at):
        named, numbered = struct.unpack_from("<HH", self.data, at + 12)
        for i in range(min(named + numbered, 4096)):
            name, target = struct.unpack_from("<II", self.data, at + 16 + 8 * i)
            if name & 0x80000000:
                where = base + (name & 0x7FFFFFFF)
                length = min(struct.unpack_from("<H", self.data, where)[0], LONGEST_NAME)
                name = bytes(self.data[where + 2:where + 2 + 2 * length]).decode("utf-16-le", "replace")
            yield name, base + (target & 0x7FFFFFFF), bool(target & 0x80000000)

    def icon(self):
        """The program's icon as the bytes of an .ico file, or None. It is the first icon group, as Explorer shows."""
        groups, images = self.resources(RT_GROUP_ICON), dict(self.resources(RT_ICON))
        for _name, group in groups:
            if len(group) < 6:
                continue
            count, entries, room = struct.unpack_from("<H", group, 4)[0], [], MOST_BYTES
            for i in range(min(count, MOST_IMAGES)):
                if 6 + 14 * (i + 1) > len(group):
                    break
                head, number = group[6 + 14 * i:6 + 14 * i + 8], struct.unpack_from("<H", group, 18 + 14 * i)[0]
                if number in images and len(images[number]) <= room:
                    entries.append((head, images[number]))
                    room -= len(images[number])
            if entries:
                at, out = 6 + 16 * len(entries), struct.pack("<HHH", 0, 1, len(entries))
                for head, image in entries:
                    out += head + struct.pack("<II", len(image), at)
                    at += len(image)
                return out + b"".join(image for _head, image in entries)
        return None

    def version(self):
        """The version resource's texts, e.g. {"ProductName": "...", "FileVersion": "..."}."""
        out = {}
        for _name, data in self.resources(RT_VERSION):
            data = data[:1 << 16]  # its length is a number of 16 bits
            try:
                _version_block(data, 0, len(data), out)
            except struct.error:
                pass
            if out:
                break
        return out


def _version_block(data, at, end, out, depth=0):
    """One block of VS_VERSIONINFO: length, value length, type, name, value, inner blocks, each on a 4-byte border."""
    length, value_length, is_text = struct.unpack_from("<HHH", data, at)
    end = min(end, at + length) if length else end
    stop = at + 6
    while data[stop:stop + 2] not in (b"\0\0", b""):
        stop += 2
        if stop - at > 2 * LONGEST_NAME:
            raise struct.error("a name without an end")
    name = data[at + 6:stop].decode("utf-16-le", "replace")
    value = (stop + 2 + 3) & ~3
    if depth == 3:  # StringFileInfo > language > this text
        text = data[value:min(end, value + 2 * value_length)] if is_text else data[value:value + value_length]
        out.setdefault(name, text.decode("utf-16-le", "replace").split("\0")[0].strip())
        return end
    if depth and name == "VarFileInfo":
        return end
    inner = (value + (0 if depth else value_length) + 3) & ~3
    while inner + 6 <= end and depth < 3:
        following = _version_block(data, inner, end, out, depth + 1)
        if following <= inner:
            break
        inner = (following + 3) & ~3
    return end


def is_old(path):
    """Is it a program for MS-DOS or Windows 3.1? Those begin like today's."""
    try:
        with open(path, "rb") as f:
            head = f.read(64)
            if head[:2] != b"MZ" or len(head) < 64:
                return False
            f.seek(struct.unpack_from("<I", head, 0x3C)[0])  # where a newer kind of program really begins
            return f.read(2) in (b"NE", b"LE", b"LX") or struct.unpack_from("<H", head, 0x18)[0] < 0x40
    except OSError:
        return False


def opened(path):
    """PE(path), or None when it can't be read as a Windows program."""
    try:
        return PE(path)
    except (PEError, OSError):
        return None
