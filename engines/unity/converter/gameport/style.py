"""How the Mac player of a Unity version wants its Metal programs.

That changed several times from Unity 2020.2 to 6000.4, also within 2021.3 and 2022.3. So it isn't looked up by version:
it is read from the programs that Unity itself put into the player the game gets, in "unity default resources". What
differs:

- the header before a program's source (metal.py): its size, its version (4 to 7), flags and a mask;
- where a fragment program learns which color output goes to which target: from the macro XLT_REMAP_O, set when the player
  compiles the source, or (2022.3, 2023.2 and later) from function constant 1. An older player never sets a constant, and
  Metal makes no pipeline from a program that waits for one: nothing would be drawn;
- whether vertex positions are [[ invariant ]] (late 2021.3 and 2022.2 versions, 2022.3, 2023.2 and later);
- the version in the header of a compute kernel (compute.py), 1 or 2.
"""
import struct
from pathlib import Path
from typing import NamedTuple

from .bundle import COMPUTE_SHADER, READ_ERRORS, SHADER
from .shader_model import Shader, kernel_variants
from .typetree import SerializedFile

METAL = 14                 # the shader platform; a compute shader's variants name the renderer instead
METAL_RENDERER = 16
MAGIC = b"\xfe\xca\x0d\xf0"  # 0xf00dcafe, before the header of a program's code
FILE = "unity default resources"


class Style(NamedTuple):
    header: tuple  # of a program's code, after the magic number
    constant: bool  # color outputs are numbered by function constant 1, else by the macro XLT_REMAP_O
    invariant: bool  # vertex positions are [[ position, invariant ]]
    kernel: int  # the version in the header of a compute kernel's code


UNITY_6 = Style((48, 7, 60, 0, 0, 0, 0, 0, 37, -1, 0), constant=True, invariant=True, kernel=2)


class StyleError(Exception):
    pass


def player_style(player, shader_tree, compute_tree=None):
    """The Style of the programs that came with `player`, a UnityPlayer.app."""
    resources = Path(player) / "Contents/Resources"
    path = next((p for p in (resources / FILE, resources / "Data/Resources" / FILE) if p.is_file()), None)
    if path is None:
        raise StyleError(f"{player} has no {FILE}")
    fragment = vertex = None  # one program of each kind, as (header, source); all of a kind are alike
    kernel = UNITY_6.kernel
    try:
        file = SerializedFile(path)
        try:
            for pid, o in file.objects.items():
                if o["class_id"] == SHADER and not (fragment and vertex):
                    for entry in Shader(file.read_object(pid, shader_tree)).entries.get(METAL, ()):
                        at = entry.find(MAGIC)
                        if at >= 0:
                            size, = struct.unpack_from("<i", entry, at + 4)
                            program = struct.unpack_from(f"<{size // 4 - 1}i", entry, at + 4), entry[at + size:]
                            if b"\nfragment " in program[1]:
                                fragment = program
                            elif b"\nvertex " in program[1]:
                                vertex = program
                elif o["class_id"] == COMPUTE_SHADER and compute_tree is not None:
                    codes = [k["code"] for v in file.read_object(pid, compute_tree)["variants"]
                             if v["targetRenderer"] == METAL_RENDERER
                             for parent in v["kernels"] for _keywords, k in kernel_variants(parent)]
                    if codes:
                        _magic, kernel = struct.unpack_from("<2I", bytes(codes[0]))
        finally:
            file.data.close()
    except (*READ_ERRORS, KeyError) as exc:
        raise StyleError(f"{path}: {type(exc).__name__}: {exc}") from exc
    if not (fragment and vertex):
        raise StyleError(f"{path} has no Metal programs")
    return Style(fragment[0], constant=b"function_constant(1)" in fragment[1],
                 invariant=b"[[ position, invariant ]]" in vertex[1], kernel=kernel)
