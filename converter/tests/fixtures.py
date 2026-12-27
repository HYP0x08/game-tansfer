"""Made-up Windows programs for the tests. No file of a real game is ever part of this project."""
import atexit
import os
import signal
import struct
import sys
import zlib

from gametransfer import cancel

CHANGES = {"os.rename", "os.remove", "os.mkdir", "os.rmdir", "os.symlink", "ctypes.dlsym", "shutil.copyfile"}


def stopped(action, step, killed=False, functions=()):
    """Do something in a process of its own that ends at the given step: like a power cut (killed), or with the signal of
    the app's Cancel button. Steps are the changes of the disk, or the lines that the functions with these names run.
    Returns whether it came that far."""
    pid = os.fork()
    if not pid:
        count = [0]

        def here():
            count[0] += 1
            if count[0] == step:
                if killed:
                    os._exit(9)
                signal.raise_signal(signal.SIGTERM)

        def trace(frame, event, _arg):
            if frame.f_code.co_name in functions and "gametransfer" in frame.f_code.co_filename:
                if event == "line":
                    here()
                return trace
        atexit._clear()  # what the tests' own process wants to tidy up at its end
        try:
            cancel.on_signals()
            if functions:
                sys.settrace(trace)
            else:
                sys.addaudithook(lambda event, _args: here() if event in CHANGES else None)
            action()
        except BaseException:
            pass
        finally:
            sys.settrace(None)
            cancel.no_more()
            atexit._run_exitfuncs()
            os._exit(9 if count[0] >= step else 0)
    return os.waitpid(pid, 0)[1] != 0


def png(size, colour=(200, 40, 40, 255)):
    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))
    rows = (b"\0" + bytes(colour) * size) * size
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", size, size, 8, 6, 0, 0, 0)) + \
        chunk(b"IDAT", zlib.compress(rows)) + chunk(b"IEND", b"")


def dib(size, bits, rgb=(10, 200, 30)):
    """An icon image in Windows' bitmap form: one colour, its first row of pixels (the lowest) transparent."""
    r, g, b = rgb
    header = struct.pack("<IiiHHIIiiII", 40, size, size * 2, 1, bits, 0, 0, 0, 0, 0, 0)
    row = (size * bits + 31) // 32 * 4
    if bits == 32:
        pixels = b"".join(bytes((b, g, r, 0 if y == 0 else 255)) * size for y in range(size))
        palette = b""
    elif bits == 24:
        pixels, palette = (bytes((b, g, r)) * size).ljust(row, b"\0") * size, b""
    else:  # every pixel has colour 1
        palette = b"\0\0\0\0" + bytes((b, g, r, 0)) + bytes(4 * ((1 << bits) - 2))
        value = {8: 1, 4: 0x11, 1: 0xFF}[bits]
        pixels = bytes([value]) * row * size
    mask_row = (size + 31) // 32 * 4
    return header + palette + pixels + b"\xff" * mask_row + bytes(mask_row * (size - 1))


def version_resource(texts, language="040904b0"):
    def block(key, value=b"", inner=b"", is_text=0, value_length=None):
        head = key.encode("utf-16-le") + b"\0\0"
        head += bytes(-(6 + len(head)) % 4)
        body = head + value
        if inner:
            body += bytes(-(6 + len(body)) % 4) + inner
        length = len(value) if value_length is None else value_length
        return struct.pack("<HHH", 6 + len(body), length, is_text) + body

    def joined(blocks):
        out = b""
        for b in blocks:
            out += bytes(-len(out) % 4) + b
        return out
    strings = joined([block(k, (v + "\0").encode("utf-16-le"), is_text=1, value_length=len(v) + 1)
                      for k, v in texts.items()])
    table = block(language, inner=strings, is_text=1)
    return block("VS_VERSION_INFO", bytes(52), joined([block("StringFileInfo", inner=table, is_text=1)]))


def exe(machine=0x8664, sections=(), imports=(), icons=None, version=None, appended=b""):
    """A small PE file. sections: [(name, data)]; icons: [(size, bits, image)]; version: {"ProductName": ...}."""
    is64 = machine in (0x8664, 0xAA64)
    parts, address = [(b".text", b"\xc3" * 16)], 0x1000
    placed, directories = [], [(0, 0)] * 16

    def place(name, data):
        nonlocal address
        placed.append((name, address, data))
        start, address = address, address + max(0x1000, (len(data) + 0xFFF) // 0x1000 * 0x1000)
        return start
    for name, data in parts:
        place(name, data)
    if imports:
        at = address
        table, names = b"", b""
        names_at = at + 20 * (len(imports) + 1)
        for dll in imports:
            table += struct.pack("<IIIII", 0, 0, 0, names_at + len(names), 0)
            names += dll.encode() + b"\0"
        directories[1] = (place(b".idata", table + bytes(20) + names), 20 * (len(imports) + 1))
    resources = {}
    if icons:
        resources[3] = {i + 1: image for i, (_s, _b, image) in enumerate(icons)}
        group = struct.pack("<HHH", 0, 1, len(icons)) + b"".join(
            struct.pack("<BBBBHHIH", size & 255, size & 255, 0, 0, 1, bits, len(image), i + 1)
            for i, (size, bits, image) in enumerate(icons))
        resources[14] = {1: group}
    if version:
        resources[16] = {1: version_resource(version)}
    if resources:
        directories[2] = (place(b".rsrc", _resources(resources, address)), 1)
    for name, data in sections:
        place(name.encode(), data)
    count = len(placed)
    optional = struct.pack("<H", 0x20B if is64 else 0x10B) + bytes((108 if is64 else 92) - 2) + struct.pack("<I", 16)
    optional += b"".join(struct.pack("<II", *d) for d in directories)
    head = b"MZ" + bytes(58) + struct.pack("<I", 64) + b"PE\0\0"
    head += struct.pack("<HHIIIHH", machine, count, 0, 0, 0, len(optional), 2) + optional
    raw = (len(head) + 40 * count + 511) // 512 * 512
    table, body = b"", b""
    for name, start, data in placed:
        padded = data + bytes(-len(data) % 512)
        table += name.ljust(8, b"\0") + struct.pack("<IIII", len(data), start, len(padded), raw + len(body)) + \
            bytes(12) + struct.pack("<I", 0x40000040)
        body += padded
    return (head + table).ljust(raw, b"\0") + body + appended


def program(tree):
    """A Windows program with resources, {type: {name: data}} by number or name."""
    leaves = sum(map(len, tree.values()))
    names_at = 16 + 8 * len(tree)
    languages_at = names_at + 16 * len(tree) + 8 * leaves
    entries_at = languages_at + 24 * leaves
    rest = b""

    def put(data):
        nonlocal rest
        rest += data + bytes(-len(data) % 4)
        return entries_at + 16 * leaves + len(rest) - len(data) - (-len(data) % 4)

    def folder(items):
        out = struct.pack("<IIHHHH", 0, 0, 0, 0, *(sum(isinstance(n, kind) for n, _to in items) for kind in (str, int)))
        for name, to in items:
            if isinstance(name, str):
                name = 0x80000000 | put(struct.pack("<H", len(name)) + name.encode("utf-16-le"))
            out += struct.pack("<II", name, to)
        return out
    first, second, third, entries = [], b"", b"", b""
    for kind, items in tree.items():
        first.append((kind, 0x80000000 | names_at + len(second)))
        level = []
        for name, data in items.items():
            level.append((name, 0x80000000 | languages_at + len(third)))
            third += folder([(1033, entries_at + len(entries))])
            entries += struct.pack("<IIII", 0x2000 + put(data), len(data), 0, 0)
        second += folder(level)
    section = folder(first) + second + third + entries + rest
    out = bytearray(exe(machine=0x14C, sections=[(".rsrc", section)]))
    struct.pack_into("<II", out, 200, 0x2000, len(section))  # where the resources are
    return bytes(out)


def _resources(tree, address):
    """The .rsrc section for {type: {number: data}}, one language each."""
    folders, entries, blobs = b"", b"", b""
    size = 16 + 8 * len(tree) + sum(16 + 8 * len(v) for v in tree.values()) + 24 * sum(map(len, tree.values()))
    leaf_at = size
    data_at = size + 16 * sum(map(len, tree.values()))
    level2 = 16 + 8 * len(tree)
    level3 = level2 + sum(16 + 8 * len(v) for v in tree.values())
    top, second, third = struct.pack("<IIHHHH", 0, 0, 0, 0, 0, len(tree)), b"", b""
    for kind, items in sorted(tree.items()):
        top += struct.pack("<II", kind, 0x80000000 | level2 + len(second))
        second += struct.pack("<IIHHHH", 0, 0, 0, 0, 0, len(items))
        for number, data in sorted(items.items()):
            second += struct.pack("<II", number, 0x80000000 | level3 + len(third))
            third += struct.pack("<IIHHHH", 0, 0, 0, 0, 0, 1) + struct.pack("<II", 1033, leaf_at + len(entries))
            entries += struct.pack("<IIII", address + data_at + len(blobs), len(data), 0, 0)
            blobs += data + bytes(-len(data) % 4)
    folders = top + second + third
    assert len(folders) == size
    return folders + entries + blobs
