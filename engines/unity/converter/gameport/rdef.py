#!/usr/bin/env python3
"""Rebuild the D3D11 reflection chunk (RDEF) that Unity strips from shipped shaders.

Usage: python3 -m gameport.rdef <in.dxbc> <spec.json> <out.dxbc>
spec: {"cbuffers": [{"name", "slot", "size", "vars": [{"name", "offset", "cols", "rows"=1, "matrix"=false, "array"=0}]}],
       "textures": [{"name", "slot", "sampler_slot" (-1 = none), "srv_dim" (D3D_SRV_DIMENSION, 4 = 2D)}],
       "samplers": [{"name", "slot"}],  (inline samplers, not tied to a texture)
       "buffers": [{"name", "slot", "stride"}],  (StructuredBuffers: t registers read with ld_structured)
       "raw_buffers": [{"name", "slot"}],  (ByteAddressBuffers: t registers read with ld_raw)
       "uavs": [{"name", "slot", "kind": typed|raw|structured, "dim" (D3D_SRV_DIMENSION), "return_type", "stride"}]}
       (compute shaders: u registers; textures may also give "return_type", 5 = float by default)
The names, offsets and slots come from Unity's own parameter records (common + per-variant).
HLSLcc needs this chunk to name and type constant-buffer reads. The checksum is left as is (HLSLcc ignores it).
"""
import json
import struct
import sys

SIT_CBUFFER, SIT_TEXTURE, SIT_SAMPLER, SIT_STRUCTURED = 0, 2, 3, 5
SIT_UAV_RWTYPED, SIT_UAV_RWSTRUCTURED, SIT_BYTEADDRESS, SIT_UAV_RWBYTEADDRESS = 4, 6, 7, 8
RETURN_FLOAT, RETURN_MIXED, SRV_BUFFER, SRV_BUFFEREX = 5, 6, 1, 11
UAV_TYPES = {"typed": SIT_UAV_RWTYPED, "raw": SIT_UAV_RWBYTEADDRESS, "structured": SIT_UAV_RWSTRUCTURED}
PROGRAM_TYPES = {0: 0xFFFF, 1: 0xFFFE, 5: 0x4353}  # SHEX program type -> RDEF target: pixel, vertex, compute
CT_CBUFFER, CT_RESOURCE_BIND_INFO = 0, 3
SVC_SCALAR, SVC_VECTOR, SVC_MATRIX_COLUMNS, SVC_STRUCT = 0, 1, 3, 5
SVT_VOID, SVT_FLOAT = 0, 3


def var_size(v):
    n = v.get("array", 0)
    if "members" in v:
        return v["struct_size"] * max(n, 1)
    rows, cols = v.get("rows", 1), v["cols"]
    if v.get("matrix", False):  # column-major: one 16-byte register per column
        one, stride = 16 * (cols - 1) + 4 * rows, 16 * cols
    else:
        one, stride = 4 * cols, 16
    return stride * (n - 1) + one if n > 1 else one


def padded(cb):
    """Fill gaps in a named cbuffer so translated Metal structs keep D3D offsets.
    $Globals is left compact: Unity repacks it per variant and sets members by name.
    A Metal float3/int3 occupies 16 bytes, so the 4 bytes HLSL leaves after it are not padded
    (a pad there would push every later member by 16 bytes)."""
    if cb["name"] == "$Globals":
        return cb
    out, pos = [], 0
    ordered = sorted(cb["vars"], key=lambda v: v["offset"]) + [{"name": None, "offset": cb["size"]}]
    for i, v in enumerate(ordered):
        while pos < v["offset"]:
            if pos % 16 == 0 and v["offset"] - pos >= 16:
                n = (v["offset"] - pos) // 16
                out.append({"name": f"_pad{pos}", "offset": pos, "cols": 4, "array": n if n > 1 else 0})
                pos += 16 * n
            else:
                out.append({"name": f"_pad{pos}", "offset": pos, "cols": 1})
                pos += 4
        if v["name"] is None:
            break
        out.append(v)
        pos = v["offset"] + var_size(v)
        if "members" not in v and not v.get("matrix") and v["cols"] == 3 and not v.get("array"):
            pos = max(pos, min(v["offset"] + 16, ordered[i + 1]["offset"]))
    return dict(cb, vars=out)


def build_rdef(spec, program_type, major):
    cbs = [padded(cb) for cb in spec.get("cbuffers", [])]
    # fxc lists a structured buffer twice: a resource binding and a same-named RESOURCE_BIND_INFO "cbuffer"
    # whose size is the element stride; HLSLcc takes the stride for dcl_resource_structured from the latter.
    sbufs = [b for b in spec.get("buffers", []) if b.get("stride")]
    uavs = spec.get("uavs", [])
    texs = spec.get("textures", [])
    bindings = []
    for t in texs:
        if t.get("sampler_slot", -1) >= 0:
            bindings.append((t.get("sampler_name", "sampler" + t["name"]), SIT_SAMPLER, 0, 0, 0, t["sampler_slot"], 1, 0))
    for sm in spec.get("samplers", []):  # inline samplers: their state is in the name (translate.inline_sampler_name)
        bindings.append((sm["name"], SIT_SAMPLER, 0, 0, 0, sm["slot"], 1, 0))
    for t in texs:
        bindings.append((t["name"], SIT_TEXTURE, t.get("return_type", RETURN_FLOAT), t.get("srv_dim", 4), 0xFFFFFFFF,
                         t["slot"], 1, 0x0C))
    for b in sbufs:
        bindings.append((b["name"], SIT_STRUCTURED, RETURN_MIXED, SRV_BUFFER, b["stride"], b["slot"], 1, 0))
    for b in spec.get("raw_buffers", []):
        bindings.append((b["name"], SIT_BYTEADDRESS, RETURN_MIXED, SRV_BUFFEREX, 0, b["slot"], 1, 0))
    for u in uavs:
        typed = u["kind"] == "typed"
        bindings.append((u["name"], UAV_TYPES[u["kind"]], u.get("return_type", RETURN_FLOAT) if typed else RETURN_MIXED,
                         u.get("dim", 4) if typed else (SRV_BUFFER if u["kind"] == "structured" else SRV_BUFFEREX),
                         0xFFFFFFFF if typed else u.get("stride", 0), u["slot"], 1, 0x0C if typed else 0))
    for cb in cbs:
        bindings.append((cb["name"], SIT_CBUFFER, 0, 0, 0, cb["slot"], 1, 0))
    cbs = cbs + [{"name": b["name"], "size": b["stride"], "vars": [], "type": CT_RESOURCE_BIND_INFO}
                 for b in sbufs + [u for u in uavs if u["kind"] == "structured"]]
    var_stride = 40 if major >= 5 else 24  # SM5 adds texture/sampler start+size
    bind_off = 7 * 4
    cb_off = bind_off + 32 * len(bindings)
    var_off = cb_off + 24 * len(cbs)
    type_off = var_off + var_stride * sum(len(cb["vars"]) for cb in cbs)

    types = bytearray()  # type records and struct member lists, placed at type_off
    name_patches = []    # (absolute position, string); positions inside `types` are made absolute later

    def add_type(v):
        """Append a D3D11_SHADER_TYPE_DESC (+ member list for structs); return its chunk offset."""
        here = len(types)
        if "members" in v:
            # fxc lists members by offset, and HLSLcc takes a struct's size from its last member: that size divides
            # the index of an instancing array. Unity's records list vectors before matrices, so the struct
            # {float4x4 @0, float4x4 @64, float @128} would come out 128 bytes long instead of 144.
            ms = sorted(v["members"], key=lambda m: m["offset"])
            types.extend(struct.pack("<6HI", SVC_STRUCT, SVT_VOID, 1, v["struct_size"] // 4, v.get("array", 0), len(ms), 0))
            list_at = len(types)
            struct.pack_into("<I", types, here + 12, type_off + list_at)
            types.extend(b"\0" * 12 * len(ms))
            for k, m in enumerate(ms):
                t = add_type(m)
                struct.pack_into("<3I", types, list_at + 12 * k, 0, t, m["offset"])
                name_patches.append((type_off + list_at + 12 * k, m["name"]))
        else:
            rows, cols = v.get("rows", 1), v["cols"]
            cls = SVC_MATRIX_COLUMNS if v.get("matrix") else (SVC_SCALAR if cols == 1 else SVC_VECTOR)
            types.extend(struct.pack("<6HI", cls, v.get("svt", SVT_FLOAT), rows, cols, v.get("array", 0), 0, 0))
        return type_off + here

    out_bind = bytearray()
    for k, b in enumerate(bindings):
        out_bind += struct.pack("<8I", 0, *b[1:])
        name_patches.append((bind_off + 32 * k, b[0]))
    out_cb, out_var = bytearray(), bytearray()
    vi = 0
    for k, cb in enumerate(cbs):
        name_patches.append((cb_off + 24 * k, cb["name"]))
        out_cb += struct.pack("<6I", 0, len(cb["vars"]), var_off + var_stride * vi, cb["size"], 0,
                              cb.get("type", CT_CBUFFER))
        for v in cb["vars"]:
            name_patches.append((var_off + var_stride * vi, v["name"]))
            out_var += struct.pack("<6I", 0, v["offset"], var_size(v), 2, add_type(v), 0)
            if major >= 5:
                out_var += struct.pack("<4I", 0xFFFFFFFF, 0, 0xFFFFFFFF, 0)
            vi += 1
    body = bytearray(struct.pack("<7I", len(cbs), cb_off, len(bindings), bind_off,
                                 (program_type << 16) | (major << 8), 0x100, 0))
    body += out_bind + out_cb + out_var + types
    str_off = len(body)
    strings, seen = bytearray(), {}
    for pos, name in name_patches:
        if name not in seen:
            seen[name] = len(strings)
            strings.extend(name.encode() + b"\0")
        struct.pack_into("<I", body, pos, str_off + seen[name])
    body += strings
    while len(body) % 4:
        body.append(0)
    return bytes(body)


def main():
    src = open(sys.argv[1], "rb").read()
    spec = json.load(open(sys.argv[2]))
    open(sys.argv[3], "wb").write(add_rdef(src, spec))


def add_rdef(src, spec):
    count = struct.unpack_from("<I", src, 28)[0]
    offs = struct.unpack_from("<%dI" % count, src, 32)
    chunks = []
    shdr_type = major = None
    for o in offs:
        tag = src[o:o + 4]
        size = struct.unpack_from("<I", src, o + 4)[0]
        chunks.append((tag, src[o + 8:o + 8 + size]))
        if tag in (b"SHDR", b"SHEX"):
            version = struct.unpack_from("<I", src, o + 8)[0]
            shdr_type, major = version >> 16, (version >> 4) & 0xF  # type: 0 pixel, 1 vertex, 5 compute
    program_type = PROGRAM_TYPES.get(shdr_type, 0xFFFE)
    chunks = [(b"RDEF", build_rdef(spec, program_type, major))] + [c for c in chunks if c[0] != b"RDEF"]
    head = 32 + 4 * len(chunks)
    out = bytearray()
    positions = []
    for tag, data in chunks:
        positions.append(head + len(out))
        out += tag + struct.pack("<I", len(data)) + data
    total = head + len(out)
    container = bytearray(src[:20]) + struct.pack("<III", 1, total, len(chunks))
    container += struct.pack("<%dI" % len(chunks), *positions) + out
    struct.pack_into("<I", container, 24, total)
    return bytes(container)


if __name__ == "__main__":
    main()
