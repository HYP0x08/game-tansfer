"""Unity program blob entries: versions and layout helpers shared by the translator and the Metal writer."""
import struct

VERSION = 202012090        # program and parameter entries from Unity 2021.2 on
VERSION_2020 = 201806140   # program entries until Unity 2021.1


def entry_version(entry):
    return struct.unpack_from("<I", entry, 0)[0]


def split_program(entry):
    """-> (keyword bytes, code, tail) of a Unity program entry. Until Unity 2021.1 it has two keyword lists (global,
    local), then one."""
    p = 24
    for _ in range(2 if entry_version(entry) == VERSION_2020 else 1):
        (nkw,) = struct.unpack_from("<I", entry, p)
        p += 4
        for _ in range(nkw):
            (n,) = struct.unpack_from("<I", entry, p)
            p += 4 + ((n + 3) & ~3)
    keywords = entry[24:p]
    (codelen,) = struct.unpack_from("<I", entry, p)
    code = entry[p + 4:p + 4 + codelen]
    tail = entry[(p + 4 + codelen + 3) & ~3:]
    return keywords, code, tail


def entry_param_bytes(entry):
    """The parameter record after the input map of a program without an entry for it (shader_model.program_lists),
    returned with a version prefix so parse_params/canonical_params can read it like such an entry."""
    _kw, _code, tail = split_program(entry)
    _mask, n = struct.unpack_from("<II", tail, 0)
    return struct.pack("<I", VERSION) + tail[8 + 8 * n:]
