"""Make a Mac icon (.icns) from what a Windows game has: .ico, .png, .icns, or the icon inside its .exe."""
import os
import struct
import subprocess
import tempfile
import zlib
from pathlib import Path

from .pe import MOST_IMAGES, opened

PNG = b"\x89PNG\r\n\x1a\n"
SIZES = {16: ["icp4"], 32: ["icp5", "ic11"], 64: ["ic12"], 128: ["ic07"], 256: ["ic08", "ic13"], 512: ["ic09", "ic14"]}


def png(width, height, rgba):
    """A PNG file from RGBA pixels."""
    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))
    rows = b"".join(b"\0" + rgba[y * width * 4:(y + 1) * width * 4] for y in range(height))
    return PNG + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0)) + \
        chunk(b"IDAT", zlib.compress(rows, 9)) + chunk(b"IEND", b"")


def png_size(data):
    return struct.unpack_from(">II", data, 16) if data[:8] == PNG and len(data) > 24 else None


def bitmap(data):
    """(width, height, RGBA) of an icon image in Windows' bitmap form: the picture upside down, then a 1-bit mask."""
    header, width, height, _planes, bits, packed = struct.unpack_from("<IiiHHI", data)
    height = abs(height) // 2
    if header < 40 or packed not in (0, 3) or bits not in (1, 4, 8, 24, 32) or not (0 < width <= 1024 >= height > 0):
        raise ValueError("unknown bitmap")
    used = min(struct.unpack_from("<I", data, 32)[0], 256)  # a damaged image can claim billions of colours
    palette_size = (used or 1 << bits) if bits <= 8 else 0
    palette = [data[header + 4 * i:header + 4 * i + 3][::-1] for i in range(palette_size)]
    at = header + 4 * palette_size
    row, mask_row = (width * bits + 31) // 32 * 4, (width + 31) // 32 * 4
    mask_at = at + row * height
    if mask_at > len(data):
        raise ValueError("cut off")
    has_mask = mask_at + mask_row * height <= len(data)
    alpha_used = bits == 32 and any(data[at + 3:mask_at:4])
    out = bytearray()
    for y in range(height - 1, -1, -1):
        line, mask = data[at + y * row:at + (y + 1) * row], data[mask_at + y * mask_row:mask_at + (y + 1) * mask_row]
        for x in range(width):
            if bits >= 24:
                blue, green, red = line[x * bits // 8:x * bits // 8 + 3]
                colour = bytes((red, green, blue))
            else:
                index = line[x * bits // 8] >> (8 - bits - x * bits % 8) & (1 << bits) - 1
                colour = palette[index] if index < len(palette) else b"\0\0\0"
            hidden = has_mask and mask[x // 8] >> (7 - x % 8) & 1
            out += colour + bytes((line[4 * x + 3] if alpha_used else 0 if hidden else 255,))
    return width, height, bytes(out)


def ico_images(data):
    """{size: PNG file} for the images of an .ico file, for each size the one with the most colours."""
    out, best, seen = {}, {}, set()
    if data[:4] != b"\0\0\1\0" or len(data) < 6:
        return out
    for i in range(min(struct.unpack_from("<H", data, 4)[0], MOST_IMAGES)):
        entry = data[6 + 16 * i:22 + 16 * i]
        if len(entry) < 16:
            break
        bits, size, at = struct.unpack_from("<HII", entry, 6)
        if (size, at) in seen:  # a hundred entries for one large image would take minutes
            continue
        seen.add((size, at))
        image = data[at:at + size]
        try:
            if image[:8] == PNG:
                width, height = png_size(image)
            else:
                width, height, rgba = bitmap(image)
                bits, image = max(bits, struct.unpack_from("<H", image, 14)[0]), png(width, height, rgba)
        except (ValueError, struct.error, IndexError, TypeError):
            continue
        if width == height and bits >= best.get(width, -1):
            out[width], best[width] = image, bits
    return out


def _resized(image, size, folder):
    """The PNG in another size, with macOS's own sips; None when that doesn't work."""
    src, dst = Path(folder) / "in.png", Path(folder) / f"{size}.png"
    src.write_bytes(image)
    done = subprocess.run(["/usr/bin/sips", "-z", str(size), str(size), str(src), "--out", str(dst)],
                          capture_output=True)
    return dst.read_bytes() if done.returncode == 0 and dst.is_file() else None


def icns(images):
    """An .icns file from {size: PNG}, with the usual sizes made from the largest image; None without any image."""
    images = {size: image for size, image in images.items() if size >= 16}
    if not images:
        return None
    largest, parts = max(images), []
    with tempfile.TemporaryDirectory() as folder:
        for size, kinds in SIZES.items():
            if size > 2 * largest and size > 256:
                continue  # enlarging a small icon even further only makes the file bigger
            image = images.get(size) or _resized(images[largest], size, folder)
            if image:
                parts += [kind.encode() + struct.pack(">I", 8 + len(image)) + image for kind in kinds]
    return b"icns" + struct.pack(">I", 8 + sum(map(len, parts))) + b"".join(parts) if parts else None


def from_file(path):
    """An .icns file's bytes from an .icns, .ico, .png or .exe file, or None when there is no usable icon in it."""
    path = Path(path)
    try:
        if path.suffix.lower() == ".exe":
            program = opened(path)
            if not program:
                return None
            with program:
                data = program.icon()
        else:
            data = path.read_bytes() if os.path.getsize(path) < 1 << 25 else None
    except OSError:
        return None
    return from_bytes(data) if data else None


def from_bytes(data):
    if data[:4] == b"icns":
        return data
    if data[:8] == PNG:
        width, height = png_size(data) or (0, 0)
        return icns({width: data}) if width == height else None
    return icns(ico_images(data))
