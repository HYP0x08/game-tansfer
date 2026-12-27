#!/usr/bin/env python3
"""Rewrite public-HLSLcc (2020) Metal output into the conventions seen in the Unity version's own Mac player (style.py).

Usage: python3 -m gameport.fixups <in.metal> <out.metal>   (the conventions of Unity 6)
- Fragment output remap, where the style has it: macro table XLT_REMAP_O -> function constant rp_output_remap_mask
  (index 1).
- Vertex position gets [[ position, invariant ]], where the style has it.
- The fma fallback macro is dropped (from Unity 2021.1 on there is none; Apple GPUs have fma).
Also works around a 2020 HLSLcc bug: 16-bit integer vectors assigned through a 32-bit constructor,
e.g. `u_xlatu16_4.xzw = uint3(...)`, which Metal rejects; the constructor is made 16-bit (`ushort3`).
widen_color_outputs (every Unity version): fragment color outputs get 4 components, as Metal needs.
"""
import re
import sys

from .style import UNITY_6


def fix(src, style=UNITY_6):
    src = src.replace("\n#if !(__HAVE_FMA__)\n#define fma(a,b,c) ((a) * (b) + (c))\n#endif\n\n", "")
    if style.constant:
        used = sorted({int(n) for n in re.findall(r"color\(xlt_remap_o\[(\d+)\]\)", src)})
        remap = "constant uint32_t rp_output_remap_mask [[ function_constant(1) ]];\n" + "".join(
            f"constant const uint rp_output_remap_{n} = (rp_output_remap_mask >> {4 * n}) & 0xF;\n" for n in used)
        src = src.replace("#ifndef XLT_REMAP_O\n\t#define XLT_REMAP_O {0, 1, 2, 3, 4, 5, 6, 7}\n#endif\n"
                          "constexpr constant uint xlt_remap_o[] = XLT_REMAP_O;\n", remap)
        src = re.sub(r"color\(xlt_remap_o\[(\d+)\]\)", r"color(rp_output_remap_\1)", src)
    if style.invariant:
        # only the vertex output struct member; a fragment's [[ position ]] input parameter must stay as is
        src = re.sub(r"(struct Mtl_VertexOut\n\{.*?)\[\[ position \]\]", r"\1[[ position, invariant ]]", src, count=1,
                     flags=re.S)
    src = re.sub(r"^(\s*u_xlatu16_\d+(?:\.[xyzw]+)?\s*=\s*)uint([234])\(", r"\1ushort\2(", src, flags=re.M)
    src = re.sub(r"^(\s*u_xlati16_\d+(?:\.[xyzw]+)?\s*=\s*)int([234])\(", r"\1short\2(", src, flags=re.M)
    return src


OUT_STRUCT = re.compile(r"struct Mtl_FragmentOut\n\{\n(.*?)\n\};", re.S)
NARROW_COLOR = re.compile(r"^(\s*)(float|half|int|uint|short|ushort)([23]?)(\s+)(\w+)(\s*\[\[\s*color\()", re.M)


def widen_color_outputs(src):
    """Give every fragment color output 4 components. D3D lets a shader write a float3 (or float) into an RGBA
    target; Metal refuses to build such a pipeline ("fragment shader color output does not have enough components
    for the pixel format"), e.g. URP's GaussianDepthOfField prefilter (float3 into RGBA16Float). The program still
    writes the components it wrote (output.X becomes output.X.xyz); the others are 0, alpha 1."""
    m = OUT_STRUCT.search(src)
    if not m or "Mtl_FragmentOut output;" not in src:
        return src
    widened = {}

    def widen(member):
        indent, base, n, space, name, rest = member.groups()
        widened[name] = (base, int(n or 1))
        return f"{indent}{base}4{space}{name}{rest}"

    body = NARROW_COLOR.sub(widen, m.group(1))
    if not widened:
        return src
    src = src[:m.start(1)] + body + src[m.end(1):]
    for name, (base, n) in widened.items():
        src = re.sub(rf"\boutput\.{name}\b(?!\.)", f"output.{name}.{'xyzw'[:n]}", src)
    defaults = "".join(f"\n    output.{name} = {base}4(0, 0, 0, 1);" for name, (base, n) in widened.items())
    return re.sub(r"(\n\s*Mtl_FragmentOut output;)", lambda d: d.group(1) + defaults, src, count=1)


if __name__ == "__main__":
    open(sys.argv[2], "w").write(fix(open(sys.argv[1]).read()))
