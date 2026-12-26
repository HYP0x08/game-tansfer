"""Convert every D3D11 Shader object in a Unity serialized file to Metal (6000.x and 2020.3 layouts).

convert_file(src, dst, tree) -> report entries. With compute_tree (the ComputeShader layout), D3D11 compute shaders
are converted too (compute.py); their report entries name a "compute_shader" instead of a "shader". The input is read only; dst must not exist. Programs that cannot
be translated are dropped and their pass emptied, as Unity's own Mac builds do for passes Metal cannot run.
An optional sink(metal_source, {shader, subshader, pass, stage, keywords}) sees every Metal program that ends up
in the converted file (for the shader check); it does not change what is written.
Inside parallel(), each shader's programs are translated in worker processes (one per core); the result is the
same, in the same order.
"""
import concurrent.futures
import contextlib
import copy
import os
import struct
import tempfile

from .compute import convert_compute
from .lz4 import lz4_block, lz4_literals
from .metal import CHANNEL_SEMANTIC, MetalError, metal_param_record, metal_program_entry
from .shader_model import STAGES, Shader, gpu_platform
from .translate import DEFAULT_HLSLCC, TranslateError, translate_entry
from .typetree import SerializedFile, rewrite_file, write_object

EMPTY_PARAMS = {"m_VectorParams": [], "m_MatrixParams": [], "m_TextureParams": [], "m_BufferParams": [],
                "m_ConstantBuffers": [], "m_ConstantBufferBindings": [], "m_UAVParams": [], "m_Samplers": []}


SEGMENT_SIZE = 8 << 20  # Unity 6000.x splits a shader blob into segments of up to 8 MiB


def pack_entries(entries):
    head = 4 + 12 * len(entries)
    table, body, pos = bytearray(struct.pack("<I", len(entries))), bytearray(), head
    for e in entries:
        table += struct.pack("<III", pos, len(e), 0)
        body += e
        pos += len(e)
    return bytes(table + body)


def pack_segments(entries, limit=SEGMENT_SIZE):
    """The blob as Unity lays it out: one segment (table, then entries) when it fits in `limit`; else, like Unity's
    own large shaders, the entry table alone in segment 0 and the entries in segments 1.. of up to `limit` bytes
    (an entry is never split; a larger one gets a segment of its own)."""
    if 4 + 12 * len(entries) + sum(len(e) for e in entries) <= limit:
        return [pack_entries(entries)]
    table, segs, cur = bytearray(struct.pack("<I", len(entries))), [], bytearray()
    for e in entries:
        if cur and len(cur) + len(e) > limit:
            segs.append(bytes(cur))
            cur = bytearray()
        table += struct.pack("<III", len(cur), len(e), len(segs) + 1)
        cur += e
    segs.append(bytes(cur))
    return [bytes(table)] + segs


def why(exc):
    """reason: TranslateError kind (e.g. spec-failed) or the MetalError text; detail: the TranslateError message."""
    if isinstance(exc, TranslateError):
        return {"reason": exc.kind, **({"detail": str(exc)} if str(exc) else {})}
    return {"reason": str(exc)}


def metal_channels(record, msl, stage):
    """2020.3 keeps the vertex-input map in the program record too: Metal target = 13 + attribute index."""
    if stage != "progVertex":
        return record["m_Channels"]
    import re
    attrs = {n: int(i) for n, i in re.findall(r"(\w+) \[\[ attribute\((\d+)\) \]\]", msl)}
    channels = []
    for ch in record["m_Channels"]["m_Channels"]:
        sem = CHANNEL_SEMANTIC.get(ch["source"])
        idx = attrs.get(sem if sem and sem.startswith("TEXCOORD") else (sem or "") + "0")
        if idx is None:
            raise MetalError(f"vertex channel {ch['source']} has no Metal attribute")
        channels.append({"source": ch["source"], "target": 13 + idx})
    source_map = 0
    for ch in channels:
        source_map |= 1 << ch["source"]
    return {"m_Channels": channels, "m_SourceMap": source_map}


_workers = None  # (process pool, its size) while parallel() is open


@contextlib.contextmanager
def parallel(processes=None):
    """While open, convert_file translates the programs of each shader in `processes` worker processes (default: one
    per core) instead of one after another; what it writes is the same."""
    global _workers
    processes = processes or os.cpu_count() or 4
    pool = concurrent.futures.ProcessPoolExecutor(processes)
    _workers = (pool, processes)
    try:
        yield
    finally:
        _workers = None
        pool.shutdown(cancel_futures=True)


def program_tasks(sh, pf, hlslcc):
    """program_to_metal's task for every D3D11 program of the parsed form pf, in the order convert_shader takes
    their results: (blob entry, separate parameter entry or None, program, 2020.3 channels or None, hlslcc)."""
    entries, tasks = sh.entries[4], []
    for sub in pf["m_SubShaders"]:
        for ps in sub["m_Passes"]:
            names = {i: n for n, i in ps["m_NameIndices"]}
            for stage in STAGES:
                prog = ps.get(stage)
                if not prog:
                    continue
                common = prog["m_CommonParameters"]
                if "m_SubPrograms" in prog and "m_PlayerSubPrograms" not in prog:
                    for sp in prog["m_SubPrograms"]:
                        if gpu_platform(sp["m_GpuProgramType"]) == 4:
                            pr = {"stage": stage, "gpu_type": sp["m_GpuProgramType"], "blob_index": sp["m_BlobIndex"],
                                  "param_index": None, "common": common, "names": names}
                            tasks.append((entries[sp["m_BlobIndex"]], None, pr, sp["m_Channels"], hlslcc))
                    continue
                for subs, pidx in zip(prog["m_PlayerSubPrograms"], prog["m_ParameterBlobIndices"]):
                    for sp, param_index in zip(subs, pidx):
                        if gpu_platform(sp["m_GpuProgramType"]) == 4:
                            pr = {"stage": stage, "gpu_type": sp["m_GpuProgramType"], "blob_index": sp["m_BlobIndex"],
                                  "param_index": param_index, "common": common, "names": names}
                            params = None if param_index is None else entries[param_index]
                            tasks.append((entries[sp["m_BlobIndex"]], params, pr, None, hlslcc))
    return tasks


def program_to_metal(task, tmp=None):
    """One program_tasks task -> (Metal source, parameter record, Metal blob entry, 2020.3 channels or None), or the
    why() of dropping it. Runs in a worker process while parallel() is open."""
    entry, params, pr, channels, hlslcc = task
    stage = pr["stage"]
    try:
        msl, spec = translate_entry(entry, params, pr, hlslcc, tmp)
        record = metal_param_record(msl, spec, stage)
        if channels is None:  # 6000.x: the parameter record is an entry of its own
            return msl, record, metal_program_entry(entry, msl, pr["gpu_type"], stage), None
        # 2020.3: the program entry carries the parameter record and the vertex-input map
        return (msl, record, metal_program_entry(entry, msl, pr["gpu_type"], stage, record),
                metal_channels({"m_Channels": channels}, msl, stage))
    except (TranslateError, MetalError) as exc:
        return why(exc)


def translate_all(tasks, tmp):
    """program_to_metal of every task, in order: in the worker processes while parallel() is open."""
    if _workers is None or len(tasks) < 2:
        return [program_to_metal(t, tmp) for t in tasks]
    pool, processes = _workers
    return list(pool.map(program_to_metal, tasks, chunksize=max(1, min(32, len(tasks) // (4 * processes)))))


def convert_programs_2020(prog, stage, si, pi, names, metal_entries, dropped, results, kept):
    """Unity 2020.3: m_SubPrograms is one flat list; each blob entry carries code + input map + parameters.
    Translated programs are appended to kept as (Metal source, where)."""
    keep = []
    for sp in prog["m_SubPrograms"]:
        if gpu_platform(sp["m_GpuProgramType"]) != 4:
            continue
        kw = [names[i] for i in sp["m_GlobalKeywordIndices"] + sp["m_LocalKeywordIndices"]]
        result = next(results)
        if isinstance(result, dict):
            dropped.append({"subshader": si, "pass": pi, "stage": stage, "keywords": kw, **result})
            continue
        msl, _record, entry, channels = result
        metal_entries[sp["m_BlobIndex"]] = entry
        kept.append((msl, {"shader": sh.name, "subshader": si, "pass": pi, "stage": stage, "keywords": kw}))
        keep.append(dict(sp, m_GpuProgramType=23 if stage == "progVertex" else 24, m_Channels=channels,
                         m_Parameters=copy.deepcopy(EMPTY_PARAMS)))
    prog["m_SubPrograms"] = keep
    prog["m_CommonParameters"] = copy.deepcopy(EMPTY_PARAMS)


def convert_shader(obj, hlslcc, tmp, report, sink=None):
    sh = Shader(obj)
    if sh.platforms != [4]:
        report.append({"shader": sh.name, "result": "skipped", "platforms": sh.platforms})
        return None
    d3d_entries = sh.entries[4]
    metal_entries = list(d3d_entries)  # unreferenced entries keep their bytes
    new = copy.deepcopy(obj)
    pf = new["m_ParsedForm"]
    results = iter(translate_all(program_tasks(sh, pf, hlslcc), tmp))  # taken below in the same order
    params_by_index = {}  # D3D param index -> Metal record (when all sharers agree)
    extra = []            # records that had to be split off
    dropped = []
    for si, sub in enumerate(pf["m_SubShaders"]):
        for pi, ps in enumerate(sub["m_Passes"]):
            names = {i: n for n, i in ps["m_NameIndices"]}
            kept = []  # (Metal source, where) of this pass, for the sink
            if isinstance(ps.get("m_Platforms"), (bytes, bytearray)):
                # 2020.3: each pass lists the shader platforms it was compiled for (4 = d3d11, 14 = metal)
                ps["m_Platforms"] = bytes(14 if b == 4 else b for b in ps["m_Platforms"])
            for stage in STAGES:
                prog = ps.get(stage)
                if not prog:
                    continue
                if "m_SubPrograms" in prog and "m_PlayerSubPrograms" not in prog:
                    convert_programs_2020(prog, stage, si, pi, names, metal_entries, dropped, results, kept)
                    continue
                new_subs, new_pidx = [], []
                for group, (subs, pidx) in enumerate(zip(prog["m_PlayerSubPrograms"], prog["m_ParameterBlobIndices"])):
                    keep_s, keep_p = [], []
                    for sp, param_index in zip(subs, pidx):
                        if gpu_platform(sp["m_GpuProgramType"]) != 4:
                            continue
                        kw = [pf["m_KeywordNames"][i] for i in sp["m_KeywordIndices"]]
                        result = next(results)
                        if isinstance(result, dict):
                            dropped.append({"subshader": si, "pass": pi, "stage": stage, "keywords": kw, **result})
                            continue
                        msl, record, entry, _channels = result
                        metal_entries[sp["m_BlobIndex"]] = entry
                        kept.append((msl, {"shader": sh.name, "subshader": si, "pass": pi, "stage": stage,
                                           "keywords": kw}))
                        if params_by_index.setdefault(param_index, record) == record:
                            idx = param_index
                        else:
                            idx = len(d3d_entries) + len(extra)
                            extra.append(record)
                        sp = dict(sp, m_GpuProgramType=23 if stage == "progVertex" else 24)
                        keep_s.append(sp)
                        keep_p.append(idx)
                    new_subs.append(keep_s)
                    new_pidx.append(keep_p)
                prog["m_PlayerSubPrograms"] = new_subs
                prog["m_ParameterBlobIndices"] = new_pidx
                prog["m_CommonParameters"] = copy.deepcopy(EMPTY_PARAMS)
            if any(d["pass"] == pi and d.get("subshader") == si for d in dropped):
                # Like Unity's own Mac build: a pass with a stage Metal cannot run gets no programs at all,
                # so the player skips this subshader and uses the next one (or the fallback).
                for stage in STAGES:
                    prog = ps.get(stage)
                    if prog and "m_PlayerSubPrograms" in prog:
                        prog["m_PlayerSubPrograms"] = [[] for _ in prog["m_PlayerSubPrograms"]]
                        prog["m_ParameterBlobIndices"] = [[] for _ in prog["m_ParameterBlobIndices"]]
                    elif prog:
                        prog["m_SubPrograms"] = []
            elif sink:
                for msl, where in kept:
                    sink(msl, where)
    if next(results, None) is not None:
        raise AssertionError(f"{sh.name}: program_tasks found more programs than convert_shader took")
    for idx, record in params_by_index.items():
        metal_entries[idx] = record
    blob, offsets, clens, dlens = bytearray(), [], [], []
    for raw in pack_segments(metal_entries + extra):
        packed = lz4_literals(raw)
        assert lz4_block(packed, len(raw)) == raw
        offsets.append(len(blob))
        clens.append(len(packed))
        dlens.append(len(raw))
        blob += packed
    new["platforms"] = [14]
    new["offsets"] = [offsets]
    new["compressedLengths"] = [clens]
    new["decompressedLengths"] = [dlens]
    new["compressedBlob"] = bytes(blob)
    report.append({"shader": sh.name, "result": "converted", "dropped": dropped, "split_params": len(extra)})
    return new


def convert_file(src, dst, tree, hlslcc=DEFAULT_HLSLCC, sink=None, compute_tree=None):
    """Rewrite one serialized file with every D3D11 shader converted; returns the per-shader report.
    sink(metal_source, where) is called for every Metal program kept in the output (see the module notes).
    compute_tree: also convert the file's compute shaders (none are touched without it)."""
    if os.path.exists(dst):
        raise FileExistsError(dst)
    sf = SerializedFile(src)
    report, replacements = [], {}
    try:
        with tempfile.TemporaryDirectory(dir=os.environ.get("TMPDIR")) as tmp:
            for pid, o in sorted(sf.objects.items()):
                if o["class_id"] == 72 and compute_tree is not None:
                    new, entry = convert_compute(sf.read_object(pid, compute_tree), hlslcc, tmp, sink)
                    report.append(dict(entry, path_id=pid))
                    if new is not None:
                        replacements[pid] = write_object(new, compute_tree, sf.e)
                    continue
                if o["class_id"] != 48:
                    continue
                new = convert_shader(sf.read_object(pid, tree), hlslcc, tmp, report, sink)
                if new is not None:
                    Shader(new)  # the new blob must decompress and split again
                    replacements[pid] = write_object(new, tree, sf.e)
                    report[-1]["path_id"] = pid
        os.makedirs(os.path.dirname(dst) or ".", exist_ok=True)
        rewrite_file(sf, replacements, dst)
    finally:
        sf.data.close()
    out = SerializedFile(dst)
    try:
        for pid in replacements:
            if out.objects[pid]["class_id"] == 72:
                out.read_object(pid, compute_tree)
            else:
                Shader(out.read_object(pid, tree))  # the written file must parse
    finally:
        out.data.close()
    return report
