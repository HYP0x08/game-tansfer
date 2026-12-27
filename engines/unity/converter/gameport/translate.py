"""Translate one D3D11 program of a Unity Shader to Metal source with Unity's HLSLcc.

translate_program(shader, program) -> (Metal source, reflection spec). The per-variant parameter record and
the shared parameters rebuild the D3D reflection chunk Unity strips from shipped shaders (rdef.py); HLSLcc
translates; fixups.py gives the source the conventions of the game's Unity version (style.py) and 4-component fragment
color outputs, which Metal needs.
"""
import os
import shutil
import struct
import subprocess
import tempfile
import time

from . import fixups
from .blob import entry_param_bytes
from .paths import tool_path
from .rdef import add_rdef
from .style import UNITY_6

DEFAULT_HLSLCC = tool_path("GAMEPORT_HLSLCC", "hlslcc_cli", "hlslcc/build/hlslcc_cli")
D3D11_TYPES = {15: "vs40", 16: "vs50", 17: "ps40", 18: "ps50", 19: "gs40", 20: "gs50", 21: "hs50", 22: "ds50"}
# Geometry (19/20) and Hull/Domain tessellation (21/22) stages are not translated to Metal VS/FS.
UNSUPPORTED_STAGES = (19, 20, 21, 22)
SVT = {0: 3, 1: 2, 2: 1, 3: 3, 4: 2, 5: 19}  # Unity ShaderParamType -> D3D_SHADER_VARIABLE_TYPE
SRV_DIM = {2: 4, 3: 8, 4: 9, 5: 5, 6: 10}  # Unity TextureDimension -> D3D_SRV_DIMENSION


TIME_LIMIT = 60  # seconds for one program; it usually takes a few thousandths of one

FILTERS = ("point", "linear", "trilinear")           # Unity FilterMode
WRAPS = ("repeat", "clamp", "mirror", "mirroronce")  # Unity TextureWrapMode


class ParamError(Exception):
    pass


def inline_sampler_name(flags, slot):
    """A name HLSLcc recognizes as an inline sampler (EmitInlineSampler: filter and wrap words in the name), so it
    emits a constexpr Metal sampler, as Unity's own Mac builds have. Unity packs the state as filter (bits 0-1),
    wrap U, V, W (2 bits each) and depth compare (bit 8); anisotropy bits above are not used by HLSLcc."""
    filt = flags & 3
    if filt >= len(FILTERS):
        raise ParamError(f"inline sampler {slot}: filter {filt}")
    u, v, w = (flags >> 2) & 3, (flags >> 4) & 3, (flags >> 6) & 3
    wrap = WRAPS[u] if u == v == w else f"{WRAPS[u]}u_{WRAPS[v]}v_{WRAPS[w]}w"
    return f"gp_{FILTERS[filt]}_{wrap}{'_compare' if flags & 0x100 else ''}_s{slot}"


def parse_params(b):
    """Unity per-variant parameter record (blob entry). Layout decoded from 6000.3 builds:
    version, ncb, ncb x cbuffer(name, size, nvec, vec[name + 6 u32], nstruct, struct[name, 4 u32, members]),
    nres, nres x (name, kind, kind 0 texture: index sampler (dim << 1 | multisampled) | kind 1 cbuffer: slot arraysize
    | kind 2 structured buffer: slot arraysize | kind 4 inline sampler (unnamed): bindPoint sampler-state).
    Kinds 2 and 4 are the per-variant forms of m_BufferParams and m_Samplers; note kind 4 puts the slot first,
    unlike m_Samplers ({sampler, bindPoint}) (checked against the dcl_sampler / dcl_resource_structured slots).
    vec = (type, rows, cols, is_matrix, array, offset); matrices are vecs with is_matrix 1.
    struct = (name, ?, array, element size, nmembers) + nmembers vec records (instancing arrays).
    The first cbuffer is unnamed (parameters outside any cbuffer)."""
    p = 0

    def u():
        nonlocal p
        (v,) = struct.unpack_from("<I", b, p)
        p += 4
        return v

    def s():
        nonlocal p
        n = u()
        v = b[p:p + n].decode()
        p += (n + 3) & ~3
        return v

    out = {"version": u(), "cbuffers": [], "resources": []}
    for _ in range(u()):
        cb = {"name": s(), "size": u(), "vecs": [], "structs": []}
        for _ in range(u()):
            cb["vecs"].append([s()] + [u() for _ in range(6)])
        for _ in range(u()):
            name, _unk, array, elem_size, nmem = s(), u(), u(), u(), u()
            cb["structs"].append({"name": name, "array": array, "struct_size": elem_size,
                                  "members": [[s()] + [u() for _ in range(6)] for _ in range(nmem)]})
        out["cbuffers"].append(cb)
    for _ in range(u()):
        name, kind = s(), u()
        if kind == 0:
            out["resources"].append((name, "texture", u(), u(), u()))
        elif kind == 1:
            out["resources"].append((name, "cbuffer", u(), u()))
        elif kind == 2:
            out["resources"].append((name, "buffer", u(), u()))
        elif kind == 4:
            out["resources"].append((name, "sampler", u(), u()))
        else:
            raise ParamError(f"resource kind {kind} ({name})")
    if p != len(b):
        raise ParamError(f"parameter record: {len(b) - p} bytes left")
    return out


def vec_var(v):
    name, typ, rows, cols, is_matrix, array, offset = v
    if is_matrix:  # matrices are listed with the vectors: rows/cols set, flag 1
        return {"name": name, "offset": offset, "rows": rows, "cols": cols, "matrix": True, "array": array, "utype": typ}
    return {"name": name, "offset": offset, "cols": cols, "array": array, "svt": SVT.get(typ, 3), "utype": typ}


def build_spec(prog, variant):
    names = prog["names"]
    common = prog["common"]
    if common.get("m_UAVParams"):
        raise ParamError("unsupported m_UAVParams")
    for key in ("m_VectorParams", "m_MatrixParams"):
        if common.get(key):
            raise ParamError(f"global {key} outside cbuffers")
    cbs = {}

    def cb(name, size):
        c = cbs.setdefault(name, {"name": name, "size": size, "vars": {}, "slot": None})
        c["size"] = max(c["size"], size)
        return c

    for c in common.get("m_ConstantBuffers", []):
        if c.get("m_StructParams"):
            raise ParamError("struct params")
        e = cb(names[c["m_NameIndex"]], c["m_Size"])
        for v in c["m_VectorParams"]:
            e["vars"][names[v["m_NameIndex"]]] = {"name": names[v["m_NameIndex"]], "offset": v["m_Index"], "cols": v["m_Dim"],
                                                  "array": v["m_ArraySize"], "svt": SVT.get(v["m_Type"], 3), "utype": v["m_Type"]}
        for m in c["m_MatrixParams"]:
            e["vars"][names[m["m_NameIndex"]]] = {"name": names[m["m_NameIndex"]], "offset": m["m_Index"], "rows": m["m_RowCount"],
                                                  "cols": m["m_RowCount"], "matrix": True, "array": m["m_ArraySize"], "utype": m["m_Type"]}
    for c in variant["cbuffers"]:
        if not c["name"]:
            if c["vecs"] or c["structs"]:
                raise ParamError("variant params outside cbuffers")
            continue
        e = cb(c["name"], c["size"])
        for v in c["vecs"]:
            e["vars"][v[0]] = vec_var(v)
        for st in c["structs"]:
            members = [vec_var(m) for m in st["members"]]
            # the struct's own offset in its cbuffer is not recorded; instancing structs start at 0
            e["vars"][st["name"]] = {"name": st["name"], "offset": 0, "array": st["array"],
                                    "struct_size": st["struct_size"], "members": members}
    for bnd in common.get("m_ConstantBufferBindings", []):
        cb(names[bnd["m_NameIndex"]], 0)["slot"] = bnd["m_Index"]
    textures, buffers = [], []
    for b in common.get("m_BufferParams", []):
        buffers.append({"name": names[b["m_NameIndex"]], "slot": b["m_Index"], "array_size": b["m_ArraySize"]})
    inline = [(sm["bindPoint"], sm["sampler"]) for sm in common.get("m_Samplers", [])]
    for t in common.get("m_TextureParams", []):
        ms = t["m_MultiSampled"] and t["m_Dim"] == 2
        textures.append({"name": names[t["m_NameIndex"]], "slot": t["m_Index"],
                         "sampler_slot": t["m_SamplerIndex"] if 0 <= t["m_SamplerIndex"] < 16 else -1,
                         "srv_dim": 6 if ms else SRV_DIM.get(t["m_Dim"], 4), "unity_dim": t["m_Dim"],
                         "multisampled": bool(t["m_MultiSampled"])})
    for r in variant["resources"]:
        if r[1] == "cbuffer":
            cb(r[0], 0)["slot"] = r[2]
        elif r[1] == "buffer":
            buffers.append({"name": r[0], "slot": r[2], "array_size": r[3]})
        elif r[1] == "sampler":
            inline.append((r[2], r[3]))
        else:
            name, _, index, sampler, packed = r
            dim, multisampled = packed >> 1, packed & 1  # variant records store (TextureDimension << 1) | MS
            srv = 6 if (multisampled and dim == 2) else SRV_DIM.get(dim, 4)
            textures.append({"name": name, "slot": index, "sampler_slot": sampler if sampler < 16 else -1,
                             "srv_dim": srv, "unity_dim": dim, "multisampled": bool(multisampled),
                             "from_variant": True})
    bound = {t["sampler_slot"] for t in textures}
    samplers = []
    for slot, flags in inline:
        if slot not in bound:
            samplers.append({"name": inline_sampler_name(flags, slot), "slot": slot})
            bound.add(slot)
    out = []
    for c in cbs.values():
        if c["slot"] is None:
            continue  # declared but not bound by this program
        c["vars"] = sorted(c["vars"].values(), key=lambda v: v["offset"])
        out.append(c)
    return {"cbuffers": sorted(out, key=lambda c: c["slot"]), "textures": textures, "samplers": samplers,
            "buffers": buffers}


def structured_strides(tokens):
    """{t register: element stride} from the dcl_resource_structured declarations (D3D10_SB opcode 162) in SHEX, with
    None for a ByteAddressBuffer (dcl_resource_raw, 161), which has none.
    Unity's parameter records do not carry the stride; HLSLcc reads it from the reflection chunk."""
    out, i = {}, 2
    while i < len(tokens):
        op, length = tokens[i] & 0x7FF, (tokens[i] >> 24) & 0x7F
        if op == 0x23:  # customdata: the length is in the next token
            length = tokens[i + 1]
        if op == 162:  # dcl_resource_structured tN, stride: operand token, register, stride
            out[tokens[i + 2]] = tokens[i + 3]
        elif op == 161:  # dcl_resource_raw tN: operand token, register
            out[tokens[i + 2]] = None
        if length == 0:
            break
        i += length
    return out


class TranslateError(Exception):
    def __init__(self, kind, message=""):
        super().__init__(message)
        self.kind = kind


def program_dxbc(entry):
    d = entry.find(b"DXBC")
    if d < 0:
        raise TranslateError("no-dxbc")
    return entry[d:d + struct.unpack_from("<I", entry, d + 24)[0]]


def program_tokens(dxbc):
    """The tokens of the program's code (SHEX or SHDR). A program for shader model 6, which only Direct3D 12 runs, has
    none: the same container holds DXIL then, which HLSLcc can't read."""
    count = struct.unpack_from("<I", dxbc, 28)[0]
    for off in struct.unpack_from("<%dI" % count, dxbc, 32):
        if dxbc[off:off + 4] in (b"SHEX", b"SHDR"):
            size = struct.unpack_from("<I", dxbc, off + 4)[0]
            return struct.unpack_from("<%dI" % (size // 4), dxbc, off + 8)
    raise TranslateError("no-shex")


def run_hlslcc(hlslcc, source, output):
    """The translator's run, or TranslateError: with some damaged programs it never ends. It is stopped at once when the
    source is gone, because the conversion was cancelled (shaders.parallel)."""
    with subprocess.Popen([hlslcc, source, output, "20000"], text=True, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE) as run:
        try:
            end = time.monotonic() + TIME_LIMIT
            while time.monotonic() < end and os.path.exists(source):
                try:
                    said = run.communicate(timeout=0.5)
                    return subprocess.CompletedProcess(run.args, run.returncode, *said)
                except subprocess.TimeoutExpired:
                    pass
        finally:
            run.kill()  # does nothing when it has ended
    raise TranslateError("translate-failed", f"stopped after {TIME_LIMIT} seconds")


def translate_program(sh, pr, hlslcc=DEFAULT_HLSLCC, tmp=None, style=UNITY_6):
    """D3D11 program -> (Metal source, reflection spec). Raises TranslateError."""
    if pr["gpu_type"] in UNSUPPORTED_STAGES:
        raise TranslateError("unsupported-stage")
    params = None if pr["param_index"] is None else sh.entries[4][pr["param_index"]]
    return translate_entry(sh.entries[4][pr["blob_index"]], params, pr, hlslcc, tmp, style)


def translate_entry(entry, params, pr, hlslcc=DEFAULT_HLSLCC, tmp=None, style=UNITY_6):
    """translate_program for the program's blob entry and its per-variant parameter record: a separate blob entry, or
    None when it is the tail of the program entry (shader_model.program_lists). Needs no Shader, so it can run in
    another process (shaders.parallel)."""
    if pr["gpu_type"] in UNSUPPORTED_STAGES:
        raise TranslateError("unsupported-stage")
    dxbc = program_dxbc(entry)
    tokens = program_tokens(dxbc)
    try:
        spec = build_spec(pr, parse_params(entry_param_bytes(entry) if params is None else params))
        strides = structured_strides(tokens) if spec["buffers"] else {}
        for b in spec["buffers"]:
            b["stride"] = strides.get(b["slot"], 0)
        spec["raw_buffers"] = [b for b in spec["buffers"] if b["stride"] is None]
    except (ParamError, KeyError, struct.error, UnicodeDecodeError) as exc:
        raise TranslateError("spec-failed", str(exc))
    owned_tmp = tmp is None
    tmp = tmp or tempfile.mkdtemp(dir=os.environ.get("TMPDIR"))
    try:
        src, raw = os.path.join(tmp, "in.dxbc"), os.path.join(tmp, "out.metal")
        with open(src, "wb") as f:
            f.write(add_rdef(dxbc, spec))
        run = run_hlslcc(hlslcc, src, raw)
        if run.returncode != 0 and pr["gpu_type"] in (19, 20):
            raise TranslateError("unsupported-stage")  # geometry shaders: Metal has none; Unity's Mac build drops them
        if run.returncode != 0:
            raise TranslateError("translate-failed", f"exit {run.returncode}: " + " | ".join(
                l for l in run.stderr.splitlines() if l.startswith(("#error", "#fail")))[:300])
        with open(raw) as f:
            msl = f.read()
        return fixups.widen_color_outputs(fixups.fix(msl, style)), spec
    finally:
        if owned_tmp:
            shutil.rmtree(tmp, ignore_errors=True)


def metal_text(entry):
    """Unity Metal program: u32 code length, then 0xf00dcafe header (magic, header size, ?, source offset),
    entry-point name, source. The source ends at code length; binary data follows."""
    m = entry.find(b"\xfe\xca\x0d\xf0")
    if m < 4:
        return None
    code_len = struct.unpack_from("<I", entry, m - 4)[0]
    src_off = struct.unpack_from("<I", entry, m + 12)[0]
    return entry[m + src_off:m + code_len].rstrip(b"\0").decode("utf-8", "replace")
