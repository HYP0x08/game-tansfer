"""Mac programs (Mach-O files): which processors they are for, the macOS they need, and taking out one processor's part.
In Python, because `lipo` and `vtool` are only there with Apple's Command Line Tools."""
import os
import struct

CPUS = {0x0100000C: "arm64", 0x01000007: "x86_64"}
FAT, FAT64, THIN = 0xCAFEBABE, 0xCAFEBABF, 0xFEEDFACF


def slices(path):
    """{"arm64": (offset, size), ...}; empty when it isn't a 64-bit Mach-O file."""
    with open(path, "rb") as f:
        head = f.read(4096)
    if len(head) < 32:
        return {}
    magic, count = struct.unpack_from(">II", head)
    if magic in (FAT, FAT64) and count < 30:  # a Java class file has the same magic
        out, entry = {}, struct.Struct(">IIIII" if magic == FAT else ">IIQQII")
        for i in range(count):
            cpu, _sub, offset, size = entry.unpack_from(head, 8 + i * entry.size)[:4]
            out[CPUS.get(cpu, hex(cpu))] = (offset, size)
        return out
    magic, cpu = struct.unpack_from("<II", head)
    return {CPUS.get(cpu, hex(cpu)): (0, os.path.getsize(path))} if magic == THIN else {}


def take(src, dst, cpu="arm64"):
    """Write only the part for `cpu` to dst, executable. Returns False when the program has none."""
    part = slices(src).get(cpu)
    if not part:
        return False
    offset, left = part
    with open(src, "rb") as f, open(dst, "wb") as out:
        f.seek(offset)
        while left:
            data = f.read(min(left, 1 << 22))
            if not data:
                raise OSError(f"{src} is cut off")
            out.write(data)
            left -= len(data)
    os.chmod(dst, 0o755)
    return True


def minimum_macos(path, cpu=None):
    """The oldest macOS the program runs on ("11.0"), or None."""
    parts = slices(path)
    offset = parts.get(cpu or ("arm64" if "arm64" in parts else next(iter(parts), None)), (None,))[0]
    if offset is None:
        return None
    with open(path, "rb") as f:
        f.seek(offset)
        header = f.read(32)
        commands, size = struct.unpack_from("<II", header, 16)
        data = f.read(min(size, 1 << 20))
    at = 0
    for _ in range(commands):
        if at + 16 > len(data):
            break
        command, length = struct.unpack_from("<II", data, at)
        if command in (0x32, 0x24):  # LC_BUILD_VERSION, LC_VERSION_MIN_MACOSX
            version = struct.unpack_from("<I", data, at + (12 if command == 0x32 else 8))[0]
            return f"{version >> 16}.{version >> 8 & 255}"
        at += max(length, 8)
    return None
