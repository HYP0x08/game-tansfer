"""Tests for the shader objects of every Unity version from 2020.2 on (shaders.convert_shader), for how the Mac player
of a version wants its programs (style.py), and for the list of graphics systems (gfxapi.py). Everything is made up
here, what the translator HLSLcc writes, too.

    cd converter && python3 -m unittest tests.test_shader_layouts
"""
import contextlib
import copy
import os
import re
import signal
import struct
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from gameport import fixups, gfxapi, shaders, style, translate
from gameport import layouts as L
from gameport.blob import VERSION, VERSION_2020, entry_param_bytes, entry_version, split_program
from gameport.compute import CODE_MAGIC, D3D11, convert_compute
from gameport.lz4 import lz4_literals
from gameport.metal import canonical_params, code_header
from gameport.shader_model import Shader
from gameport.style import UNITY_6, Style, StyleError, player_style
from gameport.translate import metal_text
from gameport.typetree import SerializedFile, rewrite_file, write_object
from tests import test_compute
from tests.test_bundle import serialized
from tests.test_compute import dxbc, op
from tests.test_translate import pstr

# Unity's programs in its Mac players of these versions begin like this
UNITY_2020 = Style((44, 4, 56, 0, 0, 0, 0, 0, 5, 15), constant=False, invariant=False, kernel=1)
UNITY_2021_3 = Style((48, 5, 60, 0, 0, 0, 0, 0, 5, -1, 0), constant=False, invariant=False, kernel=1)
UNITY_2021_3_33 = UNITY_2021_3._replace(invariant=True)
UNITY_2022_3 = Style((48, 5, 60, 0, 0, 0, 0, 0, 37, -1, 0), constant=True, invariant=True, kernel=1)

# The first versions with each of the four forms of a shader object
FORMS = {"2020.2.0": UNITY_2020, "2020.3.2": UNITY_2020, "2021.2.0": UNITY_2021_3, "2021.3.10": UNITY_2021_3}

HEAD = """#include <metal_stdlib>
#include <metal_texture>
using namespace metal;

#if !(__HAVE_FMA__)
#define fma(a,b,c) ((a) * (b) + (c))
#endif

"""
REMAP = """#ifndef XLT_REMAP_O
	#define XLT_REMAP_O {0, 1, 2, 3, 4, 5, 6, 7}
#endif
constexpr constant uint xlt_remap_o[] = XLT_REMAP_O;
"""
VERTEX = HEAD + """struct VGlobals_Type
{
    float4 hlslcc_mtx4x4_Turn[4];
};

struct Mtl_VertexIn
{
    float3 POSITION0 [[ attribute(0) ]] ;
    float2 TEXCOORD0 [[ attribute(1) ]] ;
};

struct Mtl_VertexOut
{
    float4 mtl_Position [[ position ]];
    float2 TEXCOORD0 [[ user(TEXCOORD0) ]];
};

vertex Mtl_VertexOut xlatMtlMain(
    constant VGlobals_Type& VGlobals [[ buffer(0) ]],
    Mtl_VertexIn input [[ stage_in ]])
{
    Mtl_VertexOut output;
    output.mtl_Position = VGlobals.hlslcc_mtx4x4_Turn[0] * input.POSITION0.xxxx + VGlobals.hlslcc_mtx4x4_Turn[3];
    output.TEXCOORD0 = input.TEXCOORD0;
    return output;
}
"""
FRAGMENT = HEAD + REMAP + """struct FGlobals_Type
{
    float _Strength;
    float4 _Tint;
};

struct Mtl_FragmentIn
{
    float2 TEXCOORD0 [[ user(TEXCOORD0) ]] ;
};

struct Mtl_FragmentOut
{
    float4 SV_Target0 [[ color(xlt_remap_o[0]) ]];
};

fragment Mtl_FragmentOut xlatMtlMain(
    constant FGlobals_Type& FGlobals [[ buffer(0) ]],
    sampler sampler_Picture [[ sampler (0) ]],
    texture2d<float, access::sample > _Picture [[ texture(0) ]] ,
    Mtl_FragmentIn input [[ stage_in ]])
{
    Mtl_FragmentOut output;
    output.SV_Target0 = _Picture.sample(sampler_Picture, input.TEXCOORD0.xy) * FGlobals._Tint * FGlobals._Strength;
    return output;
}
"""


def hlslcc(*command):
    """In the place of the translator: writes the Metal source for a vertex or a fragment program."""
    program = Path(command[1]).read_bytes()
    kind = struct.unpack_from("<I", program, program.index(b"SHEX") + 8)[0] >> 16
    picture = "_Mask" if b"_Mask\0" in program else "_Picture"  # as the program's reflection calls it
    Path(command[2]).write_text({0: FRAGMENT.replace("_Picture", picture), 1: VERTEX}[kind])
    return mock.Mock(returncode=0, stderr="")


def parameters(size, variables, picture):
    """The parameter record of a program: $Globals with (name, rows, columns, offset) and perhaps the picture."""
    out = struct.pack("<II", VERSION, 2) + pstr("") + bytes(12)
    out += pstr("$Globals") + struct.pack("<II", size, len(variables))
    for name, rows, columns, offset in variables:
        out += pstr(name) + struct.pack("<6I", 0, rows, columns, rows > 1, 0, offset)
    resources = [pstr("_Picture") + struct.pack("<4I", 0, 0, 0, 2 << 1)] * picture + [
        pstr("$Globals") + struct.pack("<3I", 1, 0, 0)]
    return out + struct.pack("<II", 0, len(resources)) + b"".join(resources)


def program(version, kind, keywords, channels, record):
    """The entry of a Direct3D program. record: its parameters, when they have no entry of their own."""
    out = struct.pack("<6I", version, {1: 15, 0: 17}[kind], 0, 0, 0, 0)
    for names in (keywords[:1], keywords[1:]) if version == VERSION_2020 else (keywords,):
        out += struct.pack("<I", len(names)) + b"".join(map(pstr, names))
    code = bytes(38) + dxbc([op(62, 1)], kind)
    out += struct.pack("<I", len(code)) + code + bytes(-len(code) % 4)
    out += struct.pack("<II", sum(1 << c for c in channels), len(channels))
    return out + b"".join(struct.pack("<2i", c, i) for i, c in enumerate(channels)) + (record or b"\0" * 4)[4:]


def shader(first, vulkan=False):
    """A shader object as the versions from `first` on have it: one pass, with and without the keywords BRIGHT, _ROUND.
    The two variants of the fragment program have the same parameters, like those of the vertex program."""
    old, separate = first < "2021.2", first == "2021.3.10"
    names = [[n, i] for i, n in enumerate(["$Globals", "BRIGHT", "_Picture", "_ROUND", "_Strength", "_Tint", "_Turn"])]
    number = dict(names)
    form = {"m_Name": "Made/Up", "m_SubShaders": []}
    if not old:
        form["m_KeywordNames"] = ["OTHER", "BRIGHT", "_ROUND"]
    records = {1: parameters(64, [("_Turn", 4, 4, 0)], False),
               0: parameters(32, [("_Strength", 1, 1, 0), ("_Tint", 1, 4, 16)], first == "2020.2.0")}
    entries, spirv = [], []
    stages = {}
    for stage, kind, channels in ("progVertex", 1, (0, 4)), ("progFragment", 0, ()):
        subs, places = [], []
        for keywords in [], ["BRIGHT", "_ROUND"]:
            sub = {"m_BlobIndex": len(entries), "m_GpuProgramType": {1: 15, 0: 17}[kind], "m_ShaderRequirements": 1}
            if old:
                sub.update(m_GlobalKeywordIndices=[number[k] for k in keywords[:1]],
                           m_LocalKeywordIndices=[number[k] for k in keywords[1:]])
            else:
                sub["m_KeywordIndices"] = [form["m_KeywordNames"].index(k) for k in keywords]
            if not separate:
                sub["m_ShaderHardwareTier"] = 0
                sub["m_Channels"] = {"m_Channels": [{"source": c, "target": i} for i, c in enumerate(channels)],
                                     "m_SourceMap": sum(1 << c for c in channels)}
            if first == "2020.2.0":
                sub.update(shaders.own_parameters(records[kind], number.__getitem__))
            elif not separate:
                sub["m_Parameters"] = copy.deepcopy(shaders.EMPTY_PARAMS)
            subs.append(sub)
            entries.append(program(VERSION_2020 if old else VERSION, kind, keywords, channels,
                                   None if separate else records[kind]))
            if vulkan:
                subs.append(dict(sub, m_GpuProgramType=25, m_BlobIndex=len(spirv)))
                spirv.append(b"a program for Vulkan")
        if separate:
            places = [len(entries)] * len(subs)
            entries.append(records[kind])
            stages[stage] = {"m_PlayerSubPrograms": [subs], "m_ParameterBlobIndices": [places]}
        else:
            stages[stage] = {"m_SubPrograms": subs}
        if first != "2020.2.0":  # what all variants of the program share
            stages[stage]["m_CommonParameters"] = dict(
                copy.deepcopy(shaders.EMPTY_PARAMS), m_TextureParams=[] if kind else [
                    {"m_NameIndex": number["_Picture"], "m_Index": 0, "m_SamplerIndex": 0, "m_MultiSampled": False,
                     "m_Dim": 2}])
    platforms = [4, 18][:1 + vulkan]
    form["m_SubShaders"].append({"m_Passes": [dict(stages, m_NameIndices=names, m_Platforms=bytes(platforms))]})
    blobs = [shaders.pack_entries(entries)] + [shaders.pack_entries(spirv)] * vulkan
    packed = [lz4_literals(b) for b in blobs]
    return {"m_ParsedForm": form, "platforms": platforms, "compressedBlob": b"".join(packed),
            "offsets": [[0], [len(packed[0])]][:1 + vulkan], "compressedLengths": [[len(p)] for p in packed],
            "decompressedLengths": [[len(b)] for b in blobs]}


# What a Mac program must be told: name -> (type, rows, columns, is a matrix, array size, offset); name -> number
METAL_PARAMETERS = {
    "progVertex": {"cbuffers": {"VGlobals": {"size": 64, "vars": {"_Turn": (0, 4, 4, 1, 0, 0)}}},
                   "bindings": {"VGlobals": 0}, "textures": {}, "buffers": {}},
    "progFragment": {"cbuffers": {"FGlobals": {"size": 32, "vars": {"_Strength": (0, 1, 1, 0, 0, 0),
                                                                    "_Tint": (0, 1, 4, 0, 0, 16)}}},
                     "bindings": {"FGlobals": 0}, "textures": {"_Picture": (0, 0, 4)}, "buffers": {}}}


class Forms(unittest.TestCase):
    def setUp(self):
        patch = mock.patch.object(translate, "run_hlslcc", hlslcc)
        patch.start()
        self.addCleanup(patch.stop)

    def convert(self, obj, look, **options):
        with tempfile.TemporaryDirectory() as tmp:
            report = []
            return shaders.convert_shader(obj, "hlslcc", tmp, report, style=look, **options), report

    def test_programs_of_every_form(self):
        for first, look in FORMS.items():
            for vulkan in False, True:
                with self.subTest(first=first, vulkan=vulkan):
                    obj, seen = shader(first, vulkan), []
                    before = copy.deepcopy(obj)
                    new, report = self.convert(obj, look, sink=lambda msl, where: seen.append((msl, where)))
                    self.assertEqual(obj, before)
                    self.assertEqual(report, [{"shader": "Made/Up", "result": "converted", "dropped": [],
                                               "split_entries": 0}])
                    self.assertEqual(new["platforms"], [14])
                    passes = new["m_ParsedForm"]["m_SubShaders"][0]["m_Passes"]
                    self.assertEqual(passes[0]["m_Platforms"], bytes([14]))
                    sh = Shader(new)
                    programs = list(sh.programs())
                    self.assertEqual([(p["platform"], p["stage"], p["gpu_type"], p["keywords"]) for p in programs], [
                        (14, stage, kind, keywords) for stage, kind in (("progVertex", 23), ("progFragment", 24))
                        for keywords in ([], ["BRIGHT", "_ROUND"])])
                    for p, (msl, where) in zip(programs, seen, strict=True):
                        entry = sh.entries[14][p["blob_index"]]
                        self.assertEqual(entry_version(entry), VERSION_2020 if first < "2021.2" else VERSION)
                        self.assertEqual(entry[4:24], struct.pack("<5I", p["gpu_type"], 0, 0, 0, 0))
                        d3d = Shader(obj).entries[4][p["blob_index"]]
                        self.assertEqual(split_program(entry)[0], split_program(d3d)[0])  # the keywords
                        self.assertEqual(metal_text(entry), msl)
                        self.assertEqual(where, {"shader": "Made/Up", "subshader": 0, "pass": 0, "stage": p["stage"],
                                                 "keywords": p["keywords"]})
                        # its vertex channels: position and texture coordinate, from Metal's attributes 0 and 1
                        channels = (0x11, 2, 0, 13, 4, 14) if p["stage"] == "progVertex" else (0, 0)
                        tail = split_program(entry)[2]
                        self.assertEqual(struct.unpack_from(f"<{len(channels)}i", tail), channels)
                        separate = first == "2021.3.10"
                        self.assertEqual(p["param_index"] is None, not separate)
                        self.assertEqual(len(tail) == 4 * len(channels), separate)
                        told = sh.entries[14][p["param_index"]] if separate else entry_param_bytes(entry)
                        self.assertEqual(canonical_params(told), METAL_PARAMETERS[p["stage"]])
                        self.assertEqual(p["common"], {} if first == "2020.2.0" else shaders.EMPTY_PARAMS)
                    if first in ("2020.3.2", "2021.2.0"):
                        for stage in "progVertex", "progFragment":
                            for sub in passes[0][stage]["m_SubPrograms"]:
                                self.assertEqual(sub["m_Parameters"], shaders.EMPTY_PARAMS)

    def test_the_lists_in_a_program_s_own_record(self):
        """Until Unity 2020.3.1, and in 2021.1.0, the player goes by these, not by what follows the program."""
        new, _report = self.convert(shader("2020.2.0"), UNITY_2020)
        ps = new["m_ParsedForm"]["m_SubShaders"][0]["m_Passes"][0]
        listed = [n for n, _number in ps["m_NameIndices"]]
        self.assertEqual(listed, sorted(listed))  # the player looks a name up in the sorted list
        number = dict(ps["m_NameIndices"])
        self.assertEqual(number, {"$Globals": 0, "BRIGHT": 1, "_Picture": 2, "_ROUND": 3, "_Strength": 4, "_Tint": 5,
                                  "_Turn": 6, "VGlobals": 7, "FGlobals": 8})
        for sub in ps["progFragment"]["m_SubPrograms"]:
            self.assertEqual(sub["m_TextureParams"], [{"m_NameIndex": 2, "m_Index": 0, "m_SamplerIndex": 0,
                                                       "m_MultiSampled": False, "m_Dim": 2}])
            self.assertEqual(sub["m_ConstantBufferBindings"], [{"m_NameIndex": 8, "m_Index": 0, "m_ArraySize": 1}])
            buffer, = sub["m_ConstantBuffers"]
            self.assertEqual((buffer["m_NameIndex"], buffer["m_Size"]), (8, 32))
            self.assertEqual([(v["m_NameIndex"], v["m_Index"], v["m_Dim"]) for v in buffer["m_VectorParams"]],
                             [(4, 0, 1), (5, 16, 4)])
        for sub in ps["progVertex"]["m_SubPrograms"]:
            self.assertEqual(sub["m_Channels"], {"m_SourceMap": 0x11, "m_Channels": [
                {"source": 0, "target": 13}, {"source": 4, "target": 14}]})
            matrix, = sub["m_ConstantBuffers"][0]["m_MatrixParams"]
            self.assertEqual((matrix["m_NameIndex"], matrix["m_RowCount"], matrix["m_Index"]), (6, 4, 0))

    def test_programs_that_share_their_direct3d_code(self):
        """A second and a third pass read _Mask as the first one reads _Picture. That name isn't in the code (in the
        first form it is behind it), so Unity stores one entry for all three."""
        for first, look in list(FORMS.items())[1:]:
            with self.subTest(first=first):
                obj, separate = shader(first), first == "2021.3.10"
                passes = obj["m_ParsedForm"]["m_SubShaders"][0]["m_Passes"]
                passes += [dict(copy.deepcopy(passes[0]), m_NameIndices=[
                    ["_Mask" if n == "_Picture" else n, i] for n, i in passes[0]["m_NameIndices"]]) for _ in range(2)]
                new, report = self.convert(obj, look)
                sh, places = Shader(new), {}
                for p in sh.programs():
                    places.setdefault((p["stage"], p["pass"]), []).append((p["blob_index"], p["param_index"]))
                    if p["stage"] == "progFragment":
                        entry = sh.entries[14][p["blob_index"]]
                        told = sh.entries[14][p["param_index"]] if separate else entry_param_bytes(entry)
                        name = "_Mask" if p["pass"] else "_Picture"
                        self.assertIn(f" {name} [[ texture(0) ]]", metal_text(entry))
                        self.assertEqual(list(canonical_params(told)["textures"]), [name])
                for stage, other in (("progVertex", 0), ("progFragment", 1)):  # what is the same is there once
                    self.assertEqual(places[stage, 2], places[stage, other])
                self.assertEqual(len(sh.entries[14]), len(Shader(obj).entries[4]) + report[0]["split_entries"])
                self.assertEqual(report[0]["split_entries"], 3 if separate else 2)

    def test_a_pass_that_metal_cannot_run_is_emptied(self):
        def refuses(*command):
            done = hlslcc(*command)
            if "vertex " in Path(command[2]).read_text():
                done = mock.Mock(returncode=1, stderr="#error no\n")
            return done
        for first, look in FORMS.items():
            seen = []
            with self.subTest(first=first), mock.patch.object(translate, "run_hlslcc", refuses):
                new, report = self.convert(shader(first), look, sink=lambda *program: seen.append(program))
                self.assertEqual([(d["stage"], d["keywords"], d["reason"]) for d in report[0]["dropped"]],
                                 [("progVertex", k, "translate-failed") for k in ([], ["BRIGHT", "_ROUND"])])
                self.assertEqual((list(Shader(new).programs()), seen), ([], []))
                for stage in "progVertex", "progFragment":
                    lists = new["m_ParsedForm"]["m_SubShaders"][0]["m_Passes"][0][stage]
                    lists.pop("m_CommonParameters", None)
                    self.assertEqual(lists, {"m_PlayerSubPrograms": [[]], "m_ParameterBlobIndices": [[]]}
                                     if first == "2021.3.10" else {"m_SubPrograms": []})

    def test_shaders_without_direct3d_programs_stay(self):
        obj = shader("2021.3.10")
        for platforms in [18], [14], [4, 14]:
            new, report = self.convert(dict(obj, platforms=platforms, **{
                k: obj[k] * len(platforms) for k in ("offsets", "compressedLengths", "decompressedLengths")}), UNITY_6)
            self.assertIsNone(new)
            self.assertEqual(report, [{"shader": "Made/Up", "result": "skipped", "platforms": platforms}])


# Translates the programs of a shader <how many> times in four workers, then does something else for a minute.
AT_WORK = """import sys, time
from gameport import cancel, shaders
from tests.test_shader_layouts import shader
cancel.listen()
obj = shader("2021.3.10")
tasks = shaders.program_tasks(shaders.Shader(obj), obj["m_ParsedForm"], sys.argv[1])
with shaders.parallel(4):
    shaders.translate_all(tasks * int(sys.argv[2]), None)
    print("translated", flush=True)
    time.sleep(60)
"""


class Workers(unittest.TestCase):
    MOMENTS = ("they have nothing to do", 4, 0.1), ("they are at work", 200, 0.1), ("a translation doesn't end", 4, 60)

    @contextlib.contextmanager
    def at_work(self, times, takes):
        """(the converter's process, a file that gets a byte for every program, the folder for temporary files)"""
        with tempfile.TemporaryDirectory() as tmp:
            begun, translator, work = Path(tmp, "begun"), Path(tmp, "hlslcc"), Path(tmp, "work")
            translator.write_text(f"#!/bin/sh\necho >> '{begun}'\nsleep {takes}\nexit 1\n")
            translator.chmod(0o755)
            work.mkdir()
            run = subprocess.Popen([sys.executable, "-B", "-c", AT_WORK, str(translator), str(times)],
                                   cwd=Path(__file__).parents[1], env=dict(os.environ, TMPDIR=str(work)), text=True,
                                   stdout=subprocess.PIPE, stderr=subprocess.PIPE, start_new_session=True)
            try:
                while not begun.exists() and run.poll() is None:
                    time.sleep(0.01)
                yield run, begun, work
            finally:
                with contextlib.suppress(ProcessLookupError, PermissionError):  # as it should be
                    os.killpg(run.pid, signal.SIGKILL)
                run.communicate()

    def test_ctrl_c(self):
        """It reaches every program in the Terminal window. A worker that ended of it could keep the pool waiting."""
        for moment, times, takes in self.MOMENTS:
            with self.subTest(moment), self.at_work(times, takes) as (run, begun, work):
                if moment == "they have nothing to do":
                    self.assertEqual(run.stdout.readline(), "translated\n")
                before = begun.stat().st_size
                os.killpg(run.pid, signal.SIGINT)
                said = run.communicate(timeout=20)[1]
                self.assertEqual((said.count("Traceback"), said.split()[-1]), (1, "KeyboardInterrupt"), said)
                self.assertLess(begun.stat().st_size - before, 150)  # of 800; they don't finish the 288 they have
                self.assertEqual(os.listdir(work), [])

    def test_a_crash_of_the_converter(self):
        """Its workers end with it."""
        for moment, times, takes in self.MOMENTS:
            with self.subTest(moment), self.at_work(times, takes) as (run, _begun, work):
                if moment == "they have nothing to do":
                    self.assertEqual(run.stdout.readline(), "translated\n")
                run.kill()
                run.communicate(timeout=20)  # until the last of them has ended
                self.assertEqual(os.listdir(work), [])


class Looks(unittest.TestCase):
    def header(self, look, targets=(0,)):
        source = "".join(f"float4 SV_Target{i} [[ color(xlt_remap_o[{i}]) ]];" for i in targets)
        code = code_header(look, source)
        self.assertEqual(code[:4], style.MAGIC)
        self.assertTrue(code.endswith(b"xlatMtlMain\0"))
        return struct.unpack(f"<{len(code) // 4 - 4}i", code[4:-12])

    def test_the_header_before_the_source(self):
        self.assertEqual(self.header(UNITY_6), UNITY_6.header)
        self.assertEqual(self.header(UNITY_6, range(4)), UNITY_6.header)
        for targets, mask in ((), 15), ([0], 15), ([0, 1], 0xFF), ([0, 2], 0xF0F), (range(4), 0xFFFF), (range(8), -1):
            self.assertEqual(self.header(UNITY_2020, targets)[-1], mask)
        self.assertEqual(self.header(UNITY_2021_3, range(4)), UNITY_2021_3.header)

    def test_color_outputs_and_positions(self):
        old = fixups.fix(FRAGMENT, UNITY_2021_3)
        self.assertEqual(old, FRAGMENT.replace(HEAD[HEAD.index("\n#if"):], ""))  # with the macro, which it sets
        new = fixups.fix(FRAGMENT, UNITY_2022_3)
        self.assertEqual(new, fixups.fix(FRAGMENT))
        self.assertNotIn("XLT_REMAP_O", new)
        self.assertIn("constant uint32_t rp_output_remap_mask [[ function_constant(1) ]];\n"
                      "constant const uint rp_output_remap_0 = (rp_output_remap_mask >> 0) & 0xF;\n"
                      "struct FGlobals_Type", new)
        self.assertIn("float4 SV_Target0 [[ color(rp_output_remap_0) ]];", new)
        for look in UNITY_2020, UNITY_2021_3, UNITY_2021_3_33, UNITY_2022_3, UNITY_6:
            position = re.search(r"mtl_Position \[\[ (.*?) \]\]", fixups.fix(VERTEX, look)).group(1)
            self.assertEqual(position, "position, invariant" if look.invariant else "position")
            self.assertEqual("function_constant" in fixups.fix(FRAGMENT, look), look.constant)
            self.assertNotIn("__HAVE_FMA__", fixups.fix(VERTEX, look))


NUMBER, BYTE = L._prim("data", "unsigned int", 4), L._prim("data", "UInt8", 1)
SHADER_TREE = L._node("Base", "Shader", [
    L._node("m_ParsedForm", "SerializedShader", [L._string("m_Name")]), L._vector("platforms", NUMBER),
    *(L._vector(name, L._vector("data", NUMBER)) for name in ("offsets", "compressedLengths", "decompressedLengths")),
    L._vector("compressedBlob", BYTE)])
KERNELS = L._node("data", "ComputeShaderKernelParent", [
    L._vector("uniqueVariants", L._node("data", "ComputeShaderKernel", [L._vector("code", BYTE)])),
    L._vector("variantIndices", L._node("data", "pair", [L._string("first"), L._prim("second", "unsigned int", 4)]))])
COMPUTE_TREE = L._node("Base", "ComputeShader", [L._vector("variants", L._node("data", "ComputeShaderVariant", [
    L._prim("targetRenderer", "int", 4), L._vector("kernels", KERNELS)]))])


class Player(unittest.TestCase):
    """style.player_style, with a made-up "unity default resources" in a made-up UnityPlayer.app."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.app = Path(tmp.name) / "UnityPlayer.app"
        self.resources = self.app / "Contents/Resources"
        self.resources.mkdir(parents=True)

    def write(self, look, sources=(VERTEX, FRAGMENT), platform=14, folder="", renderer=16):
        entries = [b"parameters, without a program"] + [
            struct.pack("<6I", VERSION, 23 + i, 0, 0, 0, 0) + bytes(8) + code_header(look, fixups.fix(msl, look)) +
            fixups.fix(msl, look).encode() for i, msl in enumerate(sources)]
        blob = shaders.pack_entries(entries)
        packed = lz4_literals(blob)
        shader_ = {"m_ParsedForm": {"m_Name": "Hidden/Made/Up"}, "platforms": [platform], "offsets": [[0]],
                   "compressedLengths": [[len(packed)]], "decompressedLengths": [[len(blob)]], "compressedBlob": packed}
        kernel = struct.pack("<3I4H", CODE_MAGIC, look.kernel, 20, 8, 8, 1, 1) + b"kernel void computeMain() {}\0"
        compute = {"variants": [{"targetRenderer": r, "kernels": [{
            "uniqueVariants": [{"code": code}], "variantIndices": [{"first": "", "second": 0}]}]}
            for r, code in ((D3D11, b"DXBC, not for a Mac"), (renderer, kernel))]}
        made = self.app.parent / "made"
        made.write_bytes(serialized([48, 72]))
        path = self.resources / folder / style.FILE
        path.parent.mkdir(parents=True, exist_ok=True)
        file = SerializedFile(made)
        rewrite_file(file, {1: write_object(shader_, SHADER_TREE), 2: write_object(compute, COMPUTE_TREE)}, path)
        file.data.close()
        return path

    def test_it_is_read_from_the_player_s_own_programs(self):
        for look in UNITY_2020, UNITY_2021_3, UNITY_2021_3_33, UNITY_2022_3, UNITY_6:
            self.write(look)
            self.assertEqual(player_style(self.app, SHADER_TREE, COMPUTE_TREE), look)
        self.write(UNITY_2020)  # without the layout of compute shaders none is converted
        self.assertEqual(player_style(self.app, SHADER_TREE), UNITY_2020._replace(kernel=2))

    def test_its_place_in_a_player_that_is_put_together_already(self):
        self.write(UNITY_2022_3, folder="Data/Resources")
        self.assertEqual(player_style(self.app, SHADER_TREE, COMPUTE_TREE), UNITY_2022_3)

    def test_a_player_that_is_not_complete(self):
        with self.assertRaisesRegex(StyleError, "has no unity default resources"):
            player_style(self.app, SHADER_TREE)
        for options in {"platform": 4}, {"sources": (VERTEX,)}, {"sources": (VERTEX, VERTEX)}:
            self.write(UNITY_6, **options)
            with self.assertRaisesRegex(StyleError, "has no Metal programs"):
                player_style(self.app, SHADER_TREE, COMPUTE_TREE)
        path = self.write(UNITY_6)
        whole = path.read_bytes()
        for damaged in b"", b"nothing", whole[:len(whole) // 2], whole[:200], b"\0" * len(whole):
            path.write_bytes(damaged)
            with self.assertRaises(StyleError):
                player_style(self.app, SHADER_TREE, COMPUTE_TREE)


class Kernels(unittest.TestCase):
    def test_kernels_until_unity_2021(self):
        """They list every variant with its keywords; later versions list the different ones, and which one is whose."""
        obj, seen = test_compute.shader(), []
        parent = obj["variants"][0]["kernels"][0]
        variants = [("", test_compute.kernel()), ("BRIGHT _ROUND", test_compute.kernel())]
        del parent["variantIndices"], parent["uniqueVariants"]
        parent["variantMap"] = variants
        with mock.patch("gameport.compute.translate_kernel", return_value=test_compute.MSL):
            new, entry = convert_compute(obj, "hlslcc", sink=lambda msl, where: seen.append(where["keywords"]),
                                         style=UNITY_2020)
        self.assertEqual(entry, {"compute_shader": "Test", "result": "converted", "kernels": 2})
        self.assertEqual(seen, [[], ["BRIGHT", "_ROUND"]])
        parent = new["variants"][0]["kernels"][0]
        self.assertEqual([keywords for keywords, _kernel in parent["variantMap"]], ["", "BRIGHT _ROUND"])
        self.assertNotIn("uniqueVariants", parent)
        for _keywords, kernel in parent["variantMap"]:
            self.assertEqual(struct.unpack_from("<3I4H", bytes(kernel["code"])), (CODE_MAGIC, 1, 20, 8, 8, 1, 1))
        self.assertEqual(obj["variants"][0]["kernels"][0]["variantMap"], variants)


SETTINGS_TREE = L._node("Base", "BuildSettings", [
    L._string("m_Version"), L._vector("m_GraphicsAPIs", L._prim("data", "int", 4))])


class GraphicsSystems(unittest.TestCase):
    def patch(self, apis):
        with tempfile.TemporaryDirectory() as tmp:
            made, src, dst = Path(tmp, "made"), Path(tmp, "globalgamemanagers"), Path(tmp, "converted")
            made.write_bytes(serialized([141]))
            file = SerializedFile(made)
            settings = {"m_Version": "2021.3.0f1", "m_GraphicsAPIs": apis}
            rewrite_file(file, {1: write_object(settings, SETTINGS_TREE)}, src)
            file.data.close()
            result = gfxapi.patch_graphics_api(src, dst, SETTINGS_TREE)
            file = SerializedFile(dst)
            self.assertEqual(file.read_object(1, SETTINGS_TREE)["m_GraphicsAPIs"], result[1])
            file.data.close()
            return result

    def test_metal_takes_the_first_place(self):
        for before, after in (([2], [16]), ([18, 2], [16, 2]), ([18], [16]), ([21, 2], [16, 2]),
                              ([2, 21, 17], [16, 21, 17])):
            self.assertEqual(self.patch(before), (before, after))

    def test_a_game_without_direct3d(self):
        for apis, names in (([21], "Vulkan"), ([21, 17], "Vulkan and OpenGL"), ([99], "graphics system 99"),
                            ([], "nothing")):
            with self.assertRaises(gfxapi.GraphicsApiError) as caught:
                self.patch(apis)
            self.assertEqual(str(caught.exception), f"This game draws with {names} only. The converter can translate "
                                                    "only graphics effects that were made for Direct3D.")


if __name__ == "__main__":
    unittest.main()
