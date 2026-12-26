"""Ready-made Metal libraries for a converted app, so its shaders aren't compiled while the game is played.

A converted game's shaders are Metal source code. Unity's Mac player compiles a source the first time something is drawn
with it, in the middle of the game (30 ms each on an M4), and macOS forgets the results after a day or two. The shader
check compiles every source at conversion anyway (converter/helpers/metalcheck.m); its results are kept here, and
pehost's shaderlib.c hands them to the player instead of compiling.

The archive, Resources/Data/gameport-shaders.bin (little endian):
  header   "GPSHLIB1", entries, blocks, block size (the biggest, unpacked), macros size, Metal language version
           (major << 16 | minor), flags (1 fast math, 2 invariant positions)
  macros   "NAME=value\\n"..., at least one zero, up to a multiple of 8 bytes
  entries  sorted by key: the first 12 bytes of the source's SHA-256, block, offset in it, size
  blocks   file offset, packed size, size
  data     each block packed on its own (raw deflate); libraries that belong together share a block
"""
import struct
import zlib
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

FILE = "gameport-shaders.bin"
MAGIC = b"GPSHLIB1"
HEADER = struct.Struct("<8s6I")
ENTRY = struct.Struct("<12s3I")
BLOCK = struct.Struct("<Q2I")
FAST_MATH, INVARIANT = 1, 2
BLOCK_SIZE = 256 << 10  # unpacked in about 0.3 ms

# What Unity's Mac player compiles with (read from the running player). A library made with other options is a different
# one, so pehost compares them; for a version that isn't here no archive is made.
PLAYER_OPTIONS = {
    "2022.3": {"language": (2, 3), "invariant": True,
               "macros": {"MSL_HULL_SHADER": 0, "MSL_PRE_HULL_VERTEX_SHADER": 0, "UNITY_SUPPORT_INDIRECT_BUFFERS": 1,
                          "UNITY_SUPPORT_LOD_QUERY": 1, "UNITY_SUPPORT_VARIABLE_RASTERIZATION_RATE": 1}},
}


def player_options(unity):
    """The compile options of this Unity version's Mac player ("2022.3.22f1"), or None when they aren't known."""
    return PLAYER_OPTIONS.get(".".join(str(unity).split(".")[:2]))


def checker_arguments(options, folder):
    """metalcheck's arguments to compile as the player does and write the libraries to `folder`."""
    args = ["--language", "{}.{}".format(*options["language"])] + (["--invariant"] if options["invariant"] else [])
    for name, value in options["macros"].items():
        args += ["--define", f"{name}={value}"]
    return args + ["--libraries", str(folder)]


def pack(folder, keys, out, options, block_size=BLOCK_SIZE):
    """Pack <folder>/<key>.metallib for each key (validate.MetalSources names: the first 24 hex digits of the source's
    SHA-256), in this order, into the archive `out`. A key without a library is left out. Returns {"libraries", "size",
    "unpacked"}."""
    groups, entries, filled = [[]], [], 0
    for key in keys:
        path = Path(folder) / f"{key}.metallib"
        if not path.is_file() or not (size := path.stat().st_size):
            continue
        if filled and filled + size > block_size:
            groups.append([])
            filled = 0
        entries.append((bytes.fromhex(key), len(groups) - 1, filled, size))
        groups[-1].append(path)
        filled += size
    groups = [g for g in groups if g]
    macros = "".join(f"{k}={v}\n" for k, v in options["macros"].items()).encode()
    macros += bytes(8 - len(macros) % 8)
    major, minor = options["language"]
    flags = FAST_MATH | (INVARIANT if options["invariant"] else 0)

    def packed(group):
        raw = b"".join(p.read_bytes() for p in group)
        c = zlib.compressobj(6, zlib.DEFLATED, -15)
        return c.compress(raw) + c.flush(), len(raw)

    table, at = [], HEADER.size + len(macros) + ENTRY.size * len(entries) + BLOCK.size * len(groups)
    with open(out, "wb") as f, ThreadPoolExecutor() as pool:
        f.seek(at)
        for data, size in pool.map(packed, groups):
            table.append(BLOCK.pack(at, len(data), size))
            f.write(data)
            at += len(data)
        sizes = [size for _, _, size in map(BLOCK.unpack, table)]
        f.seek(0)
        f.write(HEADER.pack(MAGIC, len(entries), len(groups), max(sizes, default=0), len(macros), major << 16 | minor,
                            flags))
        f.write(macros + b"".join(ENTRY.pack(*e) for e in sorted(entries)) + b"".join(table))
    return {"libraries": len(entries), "size": at, "unpacked": sum(sizes)}
