"""Tests for gameport.compute: D3D11 compute shaders to Metal, in the layout of Unity's own Mac builds.

    cd converter && python3 -m unittest tests.test_compute
The end-to-end test needs the HLSLcc translator (converter/helpers/build_hlslcc.sh, or $GAMEPORT_HLSLCC).
"""
import os
import struct
import unittest
from unittest import mock

from gameport import compute as C
from gameport.metal import MetalError
from gameport.translate import DEFAULT_HLSLCC


def op(code, length, extra=0):
    return code | (extra << 11) | (length << 24)


def dxbc(body, kind=5):
    """A DXBC container with empty signatures and a SHEX chunk of shader model 5.0 holding `body` (no reflection chunk,
    as Unity ships them). kind: 0 is a pixel program, 1 a vertex program, 5 a compute program."""
    toks = [kind << 16 | 0x50, len(body) + 2] + body
    chunks = [(b"ISGN", struct.pack("<II", 0, 8)), (b"OSGN", struct.pack("<II", 0, 8)),
              (b"SHEX", struct.pack("<%dI" % len(toks), *toks))]
    head = 32 + 4 * len(chunks)
    out, pos = b"", []
    for tag, data in chunks:
        pos.append(head + len(out))
        out += tag + struct.pack("<I", len(data)) + data
    total = head + len(out)
    return (b"DXBC" + b"\0" * 16 + struct.pack("<III", 1, total, len(chunks)) +
            struct.pack("<%dI" % len(chunks), *pos) + out)


# cb0[1]; StructuredBuffer t0 (stride 16); ByteAddressBuffer t1; RWTexture2D<float4> u0; RWStructuredBuffer u1
# (stride 8); [numthreads(8, 8, 1)]
PROGRAM = dxbc([
    op(89, 4), 0x00208E46, 0, 1,
    op(162, 4), 0x00107000, 0, 16,
    op(161, 3), 0x00107000, 1,
    op(156, 4, 3), 0x0011E000, 0, 0x5555,
    op(158, 4), 0x0011E000, 1, 8,
    op(155, 4), 8, 8, 1,
    op(62, 1),
])


def res(name, bind, tex_dim=-1, sampler=-1):
    return {"name": name, "generatedName": "", "bindPoint": bind, "samplerBindPoint": sampler,
            "texDimension": tex_dim, "resType": 0}


def kernel(code=PROGRAM):
    return {"cbVariantIndices": [0], "cbs": [res("$Globals", 0)], "textures": [],
            "builtinSamplers": [{"sampler": 84, "bindPoint": 0}],
            "inBuffers": [res("_In", 0), res("_Raw", 1)], "outBuffers": [res("_Out", 0, 2), res("_Counts", 1)],
            "code": list(code), "threadGroupSize": [8, 8, 1], "requirements": 0xC441}


CBUFFERS = [{"name": "$Globals", "byteSize": 32, "params": [
    {"name": "_Scale", "type": 0, "offset": 0, "arraySize": 0, "rowCount": 1, "colCount": 3},
    {"name": "_Count", "type": 2, "offset": 12, "arraySize": 0, "rowCount": 1, "colCount": 1},
    {"name": "_Size", "type": 1, "offset": 16, "arraySize": 0, "rowCount": 1, "colCount": 2}]}]


def shader(kernels=None, renderer=C.D3D11):
    return {"m_Name": "Test", "variants": [{
        "targetRenderer": renderer, "targetLevel": 1, "resourcesResolved": True, "constantBuffers": CBUFFERS,
        "kernels": [{"name": "Main", "uniqueVariants": kernels or [kernel()],
                     "variantIndices": [{"first": "", "second": 0}], "globalKeywords": [], "localKeywords": [],
                     "dynamicKeywords": []}]}]}


# What HLSLcc makes of such a kernel: $Globals packed Metal-style, every buffer in one index space, textures in another
MSL = """#include <metal_stdlib>
using namespace metal;
struct Globals_Type
{
    float3 _Scale;
    int _Count;
    int2 _Size;
};

kernel void computeMain(
    constant Globals_Type& Globals [[ buffer(2) ]],
    const device uint *_In [[ buffer(3) ]],
    const device uint *_Raw [[ buffer(4) ]],
    texture2d<float, access::write > _Out [[ texture(0) ]] ,
    device uint *_Counts [[ buffer(0) ]],
    uint3 mtl_ThreadID [[ thread_position_in_grid ]])
{
    return;
}
"""


class Declarations(unittest.TestCase):
    def test_reads_every_resource_kind_and_the_thread_group(self):
        d = C.declarations(PROGRAM)
        self.assertEqual(d[("cbuffer", 0)], (1, 0))
        self.assertEqual(d[("structured", 0)], (16, 0))
        self.assertIn(("raw", 1), d)
        self.assertEqual(d[("uav_typed", 0)], (3, 0x5555))  # Texture2D, float x 4
        self.assertEqual(d[("uav_structured", 1)], (8, 0))
        self.assertEqual(d[("threads", 0)], (8, 8, 1))

    def test_spec_takes_registers_from_unity_and_kinds_from_the_program(self):
        spec = C.kernel_spec(kernel(), CBUFFERS, C.declarations(PROGRAM))
        self.assertEqual([(c["name"], c["slot"], c["size"]) for c in spec["cbuffers"]], [("$Globals", 0, 32)])
        self.assertEqual(spec["buffers"], [{"name": "_In", "slot": 0, "stride": 16}])
        self.assertEqual(spec["raw_buffers"], [{"name": "_Raw", "slot": 1}])
        self.assertEqual(spec["uavs"], [
            {"name": "_Out", "slot": 0, "kind": "typed", "dim": 4, "return_type": 5},
            {"name": "_Counts", "slot": 1, "kind": "structured", "stride": 8}])
        # the sampler state (point, clamp) is written into an inline sampler's name, as for graphics shaders
        self.assertEqual(spec["samplers"], [{"name": "gp_point_clamp_s0", "slot": 0}])


class MetalKernel(unittest.TestCase):
    def test_code_has_unitys_header_and_ends_with_nul(self):
        code = C.kernel_code("kernel void computeMain() {}", [64, 2, 1])
        self.assertEqual(struct.unpack_from("<3I4H", code), (0xDEADCAFE, 2, 20, 64, 2, 1, 1))
        self.assertEqual(code[20:], b"kernel void computeMain() {}\0")

    def test_bind_points_are_metal_argument_indices(self):
        out_cbs = []
        k = C.metal_kernel(kernel(), CBUFFERS, MSL, out_cbs)
        self.assertEqual([(r["name"], r["bindPoint"]) for r in k["cbs"]], [("Globals", 2)])
        self.assertEqual([(r["name"], r["bindPoint"]) for r in k["inBuffers"]], [("_In", 3), ("_Raw", 4)])
        self.assertEqual([(r["name"], r["bindPoint"]) for r in k["outBuffers"]], [("_Out", 0), ("_Counts", 0)])
        self.assertEqual(k["builtinSamplers"], [])
        self.assertEqual(k["requirements"], 0xC441)
        self.assertEqual(bytes(k["code"][20:-1]).decode(), MSL)

    def test_constant_buffer_offsets_follow_the_metal_struct(self):
        out_cbs = []
        C.metal_kernel(kernel(), CBUFFERS, MSL, out_cbs)
        self.assertEqual(len(out_cbs), 1)
        cb = out_cbs[0]
        self.assertEqual(cb["name"], "Globals")
        # D3D packs _Count into the float3's register (offset 12); a Metal float3 takes 16 bytes, so it moves to 16
        self.assertEqual([(p["name"], p["offset"], p["type"]) for p in cb["params"]],
                         [("_Scale", 0, 0), ("_Count", 16, 1), ("_Size", 24, 1)])  # bool is an int in Metal
        self.assertEqual(cb["byteSize"], 32)

    def test_equal_constant_buffers_are_shared(self):
        out_cbs = []
        a = C.metal_kernel(kernel(), CBUFFERS, MSL, out_cbs)
        b = C.metal_kernel(kernel(), CBUFFERS, MSL, out_cbs)
        self.assertEqual((a["cbVariantIndices"], b["cbVariantIndices"], len(out_cbs)), ([0], [0], 1))

    def test_missing_member_is_an_error(self):
        with self.assertRaises(MetalError):
            C.metal_kernel(kernel(), CBUFFERS, MSL.replace("    int2 _Size;\n", ""), [])


class Convert(unittest.TestCase):
    def test_metal_only_or_other_platforms_are_skipped(self):
        both = shader()
        both["variants"] += shader(renderer=C.METAL)["variants"]
        for obj in shader(renderer=17), both:
            new, entry = C.convert_compute(obj)
            self.assertIsNone(new)
            self.assertEqual(entry["result"], "skipped")

    def test_a_game_that_was_built_for_direct3d_12_alone(self):
        """Its programs are those that Direct3D 11 gets. When a shader has them twice, one is enough."""
        twice = shader(renderer=C.D3D12)
        twice["variants"] += shader()["variants"]
        with mock.patch.object(C, "translate_kernel", return_value=MSL):
            converted = C.convert_compute(shader())[0]
            self.assertEqual(converted["variants"][0]["targetRenderer"], C.METAL)
            self.assertEqual(C.convert_compute(shader(renderer=C.D3D12))[0], converted)
            self.assertEqual(C.convert_compute(twice)[0]["variants"], [twice["variants"][0], *converted["variants"]])

    def test_a_kernel_that_cannot_be_read_leaves_the_shader_as_it_is(self):
        for code, reason in (b"not a program", "no-dxbc"), (PROGRAM.replace(b"SHEX", b"DXIL"), "no-shex"):
            new, entry = C.convert_compute(shader([kernel(code=code)]), hlslcc="/nonexistent")
            self.assertIsNone(new)
            self.assertEqual((entry["result"], entry["kernel"], entry["reason"]), ("failed", "Main", reason))

    @unittest.skipUnless(os.access(DEFAULT_HLSLCC, os.X_OK), "needs the HLSLcc translator (build_hlslcc.sh)")
    def test_translates_with_hlslcc(self):
        seen = []
        new, entry = C.convert_compute(shader(), DEFAULT_HLSLCC, sink=lambda m, w: seen.append(w))
        self.assertEqual(entry, {"compute_shader": "Test", "result": "converted", "kernels": 1})
        v = new["variants"][0]
        self.assertEqual((v["targetRenderer"], v["targetLevel"]), (C.METAL, 0))
        k = v["kernels"][0]["uniqueVariants"][0]
        code = bytes(k["code"])
        self.assertEqual(struct.unpack_from("<3I4H", code), (0xDEADCAFE, 2, 20, 8, 8, 1, 1))
        self.assertIn(b"kernel void computeMain(", code)
        self.assertEqual([r["name"] for r in k["cbs"]], ["Globals"])
        self.assertEqual(seen, [{"shader": "Test", "kernel": "Main", "stage": "compute", "keywords": []}])
        self.assertEqual(shader()["variants"][0]["targetRenderer"], C.D3D11)  # the input is not changed


if __name__ == "__main__":
    unittest.main()
