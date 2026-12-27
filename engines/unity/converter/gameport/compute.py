"""Convert a D3D11 ComputeShader (class 72) to Metal, the way Unity's own Mac builds store it.

convert_compute(obj, hlslcc, tmp) -> (new object, report entry); the object is None when the shader has no variant for
D3D11 or D3D12 or one of its kernels cannot be translated (it is then left as it is: the Mac player reports the kernel
as missing, as it would without this step).

Layout (decoded from the "unity default resources" of Unity's own Mac players, 2020.2 to 6000.4):
- variants[]: targetRenderer 16 (Metal; D3D11 is 2, D3D12 18, with the same programs), targetLevel 0.
- a kernel's variants: variantMap (keywords -> variant), from Unity 2022.1 on uniqueVariants and variantIndices.
- kernel code: u32 0xdeadcafe, u32 1 or 2 (style.py), u32 20 (source offset), u16 thread group x, y, z, u16 1, then the
  Metal source with its entry point `kernel void computeMain(...)`, NUL-terminated.
- bindPoint: the Metal argument index. Constant buffers and every buffer (read or written) share [[ buffer(n) ]];
  textures read and written share [[ texture(n) ]]. "$Globals" is named "Globals".
- constantBuffers[].params: offsets in the translated Metal struct.
The DXBC programs carry no reflection chunk; it is rebuilt (rdef.py) from the kernel's resource lists, the shader's
constant-buffer layouts and the program's own declarations, as for graphics shaders.
"""
import copy
import os
import shutil
import tempfile
import re
import struct

from . import fixups
from .metal import MetalError, bindings, parse_structs
from .rdef import add_rdef
from .shader_model import kernel_variants
from .style import UNITY_6
from .translate import (DEFAULT_HLSLCC, SVT, TranslateError, inline_sampler_name, program_dxbc, program_tokens,
                        run_hlslcc)

D3D11, D3D12, METAL = 2, 18, 16
CODE_MAGIC, CODE_HEADER_SIZE = 0xDEADCAFE, 20
# D3D10_SB_RESOURCE_DIMENSION (declarations) -> D3D_SRV_DIMENSION (reflection)
SRV_DIM = {1: 1, 2: 2, 3: 4, 4: 6, 5: 8, 6: 9, 7: 3, 8: 5, 9: 7, 10: 10}


def declarations(dxbc):
    """{(kind, register): (a, b)} from the SHEX declarations: typed/uav_typed (dimension, return type token),
    raw/uav_raw, structured/uav_structured (stride), cbuffer (16-byte rows), sampler; and ("threads", 0): x, y, z."""
    toks = program_tokens(dxbc)
    out, i = {}, 2
    while i < len(toks):
        t = toks[i]
        op, length = t & 0x7FF, (t >> 24) & 0x7F
        if op == 0x23:  # customdata: the length is in the next token
            length = toks[i + 1]
        if op in (88, 156):    # dcl_resource / dcl_uav_typed: operand, register, return type
            out[("typed" if op == 88 else "uav_typed", toks[i + 2])] = ((t >> 11) & 0x1F, toks[i + 3])
        elif op in (161, 157):  # dcl_resource_raw / dcl_uav_raw
            out[("raw" if op == 161 else "uav_raw", toks[i + 2])] = (0, 0)
        elif op in (162, 158):  # dcl_resource_structured / dcl_uav_structured: operand, register, stride
            out[("structured" if op == 162 else "uav_structured", toks[i + 2])] = (toks[i + 3], 0)
        elif op == 89:          # dcl_constantbuffer
            out[("cbuffer", toks[i + 2])] = (toks[i + 3], 0)
        elif op == 90:          # dcl_sampler
            out[("sampler", toks[i + 2])] = (0, 0)
        elif op == 155:         # dcl_thread_group x, y, z
            out[("threads", 0)] = (toks[i + 1], toks[i + 2], toks[i + 3])
        if length == 0:
            break
        i += length
    return out


def cb_vars(cb):
    out = []
    for p in cb["params"]:
        v = {"name": p["name"], "offset": p["offset"], "cols": p["colCount"], "array": p["arraySize"],
             "svt": SVT.get(p["type"], 3), "utype": p["type"]}
        if p["rowCount"] > 1:
            v.update(rows=p["rowCount"], matrix=True)
        out.append(v)
    return out


def kernel_spec(kernel, cbuffers, decl):
    """The reflection spec (rdef.py) of one kernel variant: D3D registers from Unity's resource lists, resource kinds
    and strides from the program's own declarations. Samplers become inline (constexpr) samplers named by state."""
    spec = {"cbuffers": [], "textures": [], "buffers": [], "raw_buffers": [], "uavs": [], "samplers": []}
    for r, ci in zip(kernel["cbs"], kernel["cbVariantIndices"]):
        cb = cbuffers[ci]
        spec["cbuffers"].append({"name": r["name"], "slot": r["bindPoint"], "size": cb["byteSize"], "vars": cb_vars(cb)})
    for r in kernel["textures"] + kernel["inBuffers"]:
        t = r["bindPoint"]
        if ("typed", t) in decl:
            dim, ret = decl[("typed", t)]
            spec["textures"].append({"name": r["name"], "slot": t, "srv_dim": SRV_DIM.get(dim, 4),
                                     "return_type": ret & 15,
                                     "sampler_slot": r["samplerBindPoint"] if 0 <= r["samplerBindPoint"] < 16 else -1})
        elif ("structured", t) in decl:
            spec["buffers"].append({"name": r["name"], "slot": t, "stride": decl[("structured", t)][0]})
        elif ("raw", t) in decl:
            spec["raw_buffers"].append({"name": r["name"], "slot": t})
    for r in kernel["outBuffers"]:
        u = r["bindPoint"]
        if ("uav_typed", u) in decl:
            dim, ret = decl[("uav_typed", u)]
            spec["uavs"].append({"name": r["name"], "slot": u, "kind": "typed", "dim": SRV_DIM.get(dim, 4),
                                 "return_type": ret & 15})
        elif ("uav_structured", u) in decl:
            spec["uavs"].append({"name": r["name"], "slot": u, "kind": "structured",
                                 "stride": decl[("uav_structured", u)][0]})
        elif ("uav_raw", u) in decl:
            spec["uavs"].append({"name": r["name"], "slot": u, "kind": "raw"})
    bound = {t["sampler_slot"] for t in spec["textures"]}
    for s in kernel["builtinSamplers"]:
        if s["bindPoint"] not in bound:
            spec["samplers"].append({"name": inline_sampler_name(s["sampler"], s["bindPoint"]), "slot": s["bindPoint"]})
    return spec


def translate_kernel(dxbc, spec, hlslcc, tmp):
    src, out = os.path.join(tmp, "cs.dxbc"), os.path.join(tmp, "cs.metal")
    with open(src, "wb") as f:
        f.write(add_rdef(dxbc, spec))
    run = run_hlslcc(hlslcc, src, out)
    if run.returncode != 0:
        raise TranslateError("translate-failed", f"exit {run.returncode}: " + " | ".join(
            l for l in run.stderr.splitlines() if l.startswith(("#error", "#fail")))[:300])
    with open(out) as f:
        msl = fixups.fix(f.read())
    if "kernel void computeMain(" not in msl:
        raise TranslateError("translate-failed", "no computeMain in the translated kernel")
    return msl


def metal_name(name):
    return "Globals" if name == "$Globals" else name


def metal_cb(cb, name, structs):
    """The constant buffer as the Metal kernel reads it: parameter offsets in the translated struct."""
    st = structs.get(name + "_Type")
    if st is None:
        raise MetalError(f"constant buffer {name}: no {name}_Type in the translated kernel")
    params = []
    for p in cb["params"]:
        member = ("hlslcc_mtx4x4" + p["name"]) if p["rowCount"] == 4 and p["colCount"] == 4 else p["name"]
        if member not in st["members"]:
            raise MetalError(f"{name}.{member} not in the translated struct")
        params.append(dict(p, offset=st["members"][member], type=1 if p["type"] == 2 else p["type"]))
    size = st["end"] if cb["name"] == "$Globals" else max(cb["byteSize"], st["end"])
    return {"name": name, "byteSize": size, "params": params}


def metal_kernel(kernel, cbuffers, msl, out_cbs, style=UNITY_6):
    """The kernel variant with Metal code and argument indices; its constant buffers are appended to out_cbs
    (shared with other kernels when equal) and cbVariantIndices point there."""
    buffers, textures, samplers = bindings(msl)
    structs = parse_structs(msl)
    new = dict(kernel)
    cbs, indices = [], []
    for r, ci in zip(kernel["cbs"], kernel["cbVariantIndices"]):
        name = metal_name(r["name"])
        if name not in buffers:
            continue  # declared but unused after translation
        cb = metal_cb(cbuffers[ci], name, structs)
        if cb not in out_cbs:
            out_cbs.append(cb)
        indices.append(out_cbs.index(cb))
        cbs.append(dict(r, name=name, bindPoint=buffers[name]))

    def placed(res):
        out = []
        for r in res:
            n = r["name"]
            if n in textures:
                sampler = samplers.get("sampler" + n, -1) if r["samplerBindPoint"] >= 0 else -1
                out.append(dict(r, bindPoint=textures[n], samplerBindPoint=sampler))
            elif n in buffers:
                out.append(dict(r, bindPoint=buffers[n]))
        return out

    new.update(cbs=cbs, cbVariantIndices=indices, textures=placed(kernel["textures"]),
               inBuffers=placed(kernel["inBuffers"]), outBuffers=placed(kernel["outBuffers"]),
               builtinSamplers=[], code=list(kernel_code(msl, kernel["threadGroupSize"], style)))
    return new


def kernel_code(msl, threads, style=UNITY_6):
    x, y, z = (list(threads) + [1, 1, 1])[:3]
    return struct.pack("<3I4H", CODE_MAGIC, style.kernel, CODE_HEADER_SIZE, x, y, z, 1) + msl.encode() + b"\0"


def convert_compute(obj, hlslcc=DEFAULT_HLSLCC, tmp=None, sink=None, style=UNITY_6):
    name = obj["m_Name"]
    renderers = [v["targetRenderer"] for v in obj["variants"]]
    source = next((r for r in (D3D11, D3D12) if r in renderers), None)
    if source is None or METAL in renderers:
        return None, {"compute_shader": name, "result": "skipped", "renderers": renderers}
    owned_tmp = tmp is None
    tmp = tmp or tempfile.mkdtemp(dir=os.environ.get("TMPDIR"))
    try:
        return _convert(obj, name, source, hlslcc, tmp, sink, style)
    finally:
        if owned_tmp:
            shutil.rmtree(tmp, ignore_errors=True)


def _convert(obj, name, source, hlslcc, tmp, sink, style):
    new = copy.deepcopy(obj)
    kernels = 0
    for variant in new["variants"]:
        if variant["targetRenderer"] != source:
            continue
        out_cbs = []
        for kp in variant["kernels"]:
            variants, converted = kernel_variants(kp), []
            for ki, (chosen_by, k) in enumerate(variants):
                try:
                    dxbc = program_dxbc(bytes(k["code"]))
                    spec = kernel_spec(k, variant["constantBuffers"], declarations(dxbc))
                    msl = translate_kernel(dxbc, spec, hlslcc, tmp)
                    converted.append(metal_kernel(k, variant["constantBuffers"], msl, out_cbs, style))
                except (TranslateError, MetalError, KeyError, struct.error) as exc:
                    reason = exc.kind if isinstance(exc, TranslateError) else type(exc).__name__
                    return None, {"compute_shader": name, "result": "failed", "kernel": kp["name"], "variant": ki,
                                  "reason": reason, "detail": str(exc)[:300]}
                if sink:
                    sink(msl, {"shader": name, "kernel": kp["name"], "stage": "compute",
                               "keywords": (chosen_by or "").split()})
                kernels += 1
            if "variantMap" in kp:
                kp["variantMap"] = [(chosen_by, k) for (chosen_by, _), k in zip(variants, converted)]
            else:
                kp["uniqueVariants"] = converted
        variant.update(targetRenderer=METAL, targetLevel=0, constantBuffers=out_cbs)
    return new, {"compute_shader": name, "result": "converted", "kernels": kernels}
