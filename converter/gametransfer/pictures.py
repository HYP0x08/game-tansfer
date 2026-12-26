"""Is there something on a picture? Reads PNG files without any library."""
import struct
import zlib


def count_colours(png, rows=48, columns=64):
    """How many different colours a grid of points on an 8-bit PNG has, or None when it can't be read."""
    try:
        if png[:8] != b"\x89PNG\r\n\x1a\n":
            return None
        width, height, depth, kind, _c, _f, interlace = struct.unpack_from(">IIBBBBB", png, 16)
        size = {0: 1, 2: 3, 3: 1, 4: 2, 6: 4}[kind]
        if depth != 8 or interlace:
            return None
        at, data = 8, b""
        while at < len(png):
            length, name = struct.unpack_from(">I4s", png, at)
            data += png[at + 8:at + 8 + length] if name == b"IDAT" else b""
            at += 12 + length
        raw, row, stride, seen = zlib.decompress(data), bytearray(width * size), width * size, set()
        wanted = {height * i // rows for i in range(rows)}
        for y in range(height):
            start = y * (stride + 1)
            row = _unfilter(raw[start], bytearray(raw[start + 1:start + 1 + stride]), row, size)
            if y in wanted:
                for i in range(columns):
                    x = width * i // columns * size
                    seen.add(bytes(row[x:x + min(size, 3)]))
        return len(seen)
    except (KeyError, IndexError, struct.error, zlib.error):
        return None


def _unfilter(kind, line, above, size):
    if kind == 1:
        for i in range(size, len(line)):
            line[i] = (line[i] + line[i - size]) & 255
    elif kind == 2:
        line = bytearray((a + b) & 255 for a, b in zip(line, above))
    elif kind == 3:
        for i in range(len(line)):
            line[i] = (line[i] + ((line[i - size] if i >= size else 0) + above[i] >> 1)) & 255
    elif kind == 4:
        for i in range(len(line)):
            a, b, c = (line[i - size], above[i], above[i - size]) if i >= size else (0, above[i], 0)
            p = a + b - c
            pa, pb, pc = abs(p - a), abs(p - b), abs(p - c)
            line[i] = (line[i] + (a if pa <= pb and pa <= pc else b if pb <= pc else c)) & 255
    return line
