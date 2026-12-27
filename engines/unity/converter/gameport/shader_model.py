#!/usr/bin/env python3
"""Parsed view of a Unity Shader object: per-platform blob entries and program records.

    sh = load_shader(path, path_id, layouts)
    sh.platforms            # e.g. [4]
    sh.entries[platform]    # list of bytes, one per blob entry (programs and parameter records)
    sh.programs()           # yields dicts: pass/stage/keywords/gpu type/blob index/parameter index/common params
"""
import struct

from .lz4 import lz4_block
from .typetree import SerializedFile

STAGES = ["progVertex", "progFragment", "progGeometry", "progHull", "progDomain", "progRayTracing"]
# All platforms' programs share one list; the GPU program type says which platform blob an index refers to.
D3D11_GPU_TYPES = set(range(13, 23))
METAL_GPU_TYPES = {23, 24}


def gpu_platform(gpu_type):
    if gpu_type in D3D11_GPU_TYPES:
        return 4
    if gpu_type in METAL_GPU_TYPES:
        return 14
    return None


def program_lists(prog):
    """The programs of a stage as [(their records, the blob entry with each one's parameters)], a pair for each
    hardware tier. Unity 2020.2 to 2021.3.9 and 2022.1.0 to 2022.1.12 have one list for all, and no entries with
    parameters (None): there they follow the code in the program's own entry."""
    if "m_PlayerSubPrograms" in prog:
        return list(zip(prog["m_PlayerSubPrograms"], prog["m_ParameterBlobIndices"]))
    return [(prog["m_SubPrograms"], [None] * len(prog["m_SubPrograms"]))]


def keywords(record, pool, names):
    """The keywords of a program, from the shader's list of them (pool), or until Unity 2021.1 from its pass's names."""
    if "m_KeywordIndices" in record:
        return [pool[i] for i in record["m_KeywordIndices"]]
    return [names[i] for i in record["m_GlobalKeywordIndices"] + record["m_LocalKeywordIndices"]]


def kernel_variants(kernel):
    """[(its keywords in one string, or None for a variant that no keywords choose, the variant)] of a compute shader's
    kernel. From Unity 2022.1 on, variants that are the same are there only once."""
    if "variantMap" in kernel:
        return list(kernel["variantMap"])
    first = {}
    for pair in kernel["variantIndices"]:
        first.setdefault(pair["second"], pair["first"])
    return [(first.get(i), variant) for i, variant in enumerate(kernel["uniqueVariants"])]


class Shader:
    def __init__(self, obj):
        self.obj = obj
        self.pf = obj["m_ParsedForm"]
        self.name = self.pf["m_Name"]
        self.platforms = obj["platforms"]
        self.entries = {}
        blob = obj["compressedBlob"]
        for k, plat in enumerate(self.platforms):
            segs = []
            for s in range(len(obj["offsets"][k])):
                o, c, d = obj["offsets"][k][s], obj["compressedLengths"][k][s], obj["decompressedLengths"][k][s]
                segs.append(lz4_block(blob[o:o + c], d))
            # segment 0 starts with the entry table: count, then (offset, length, segment) per entry. A large blob
            # (Unity 6000.x) has the table alone in segment 0 and the entries in segments 1.. of up to 8 MiB each.
            raw = segs[0]
            (count,) = struct.unpack_from("<I", raw, 0)
            ents = [struct.unpack_from("<III", raw, 4 + 12 * i) for i in range(count)]
            self.entries[plat] = [segs[s][o:o + n] for o, n, s in ents]

    def programs(self):
        pool = self.pf.get("m_KeywordNames")
        for si, sub in enumerate(self.pf["m_SubShaders"]):
            for pi, ps in enumerate(sub["m_Passes"]):
                names = {i: n for n, i in ps["m_NameIndices"]}
                for stage in STAGES:
                    prog = ps.get(stage)
                    if not prog:
                        continue
                    for group, (subs, pidx) in enumerate(program_lists(prog)):
                        for sp, param_index in zip(subs, pidx):
                            yield {"subshader": si, "pass": pi, "stage": stage, "group": group,
                                   "platform": gpu_platform(sp["m_GpuProgramType"]),
                                   "keywords": keywords(sp, pool, names),
                                   "gpu_type": sp["m_GpuProgramType"], "blob_index": sp["m_BlobIndex"],
                                   "param_index": param_index, "common": prog.get("m_CommonParameters", {}),
                                   "names": names}


def load_shader(path, path_id, layouts):
    sf = SerializedFile(path)
    return Shader(sf.read_object(path_id, layouts.release_tree(48)))
