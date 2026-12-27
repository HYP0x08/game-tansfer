"""Convert every D3D11 Shader object in a Unity serialized file to Metal, for Unity 2020.2 and later.

convert_file(src, dst, tree) -> report entries. The input is read only; dst must not exist.
- `style` says how the game's Mac player wants the programs (style.py).
- With compute_tree (the ComputeShader layout), D3D11 compute shaders are converted too (compute.py); their report
  entries name a "compute_shader" instead of a "shader".
- A shader's programs for other platforms (of a game that can also draw with Vulkan) are left out.
- Programs that cannot be translated are dropped and their pass emptied, as Unity's own Mac builds do for passes Metal
  cannot run.
- An optional sink(metal_source, {shader, subshader, pass, stage, keywords}) sees every Metal program that ends up in
  the converted file (for the shader check); it does not change what is written.
- Inside parallel(), each shader's programs are translated in worker processes (one per core); the result is the same,
  in the same order.
"""
import concurrent.futures
import contextlib
import copy
import multiprocessing
import os
import shutil
import struct
import tempfile
import threading
import time

from . import cancel
from .compute import convert_compute
from .lz4 import lz4_block, lz4_literals
from .metal import CHANNEL_SEMANTIC, MetalError, metal_param_record, metal_program_entry
from .shader_model import STAGES, Shader, gpu_platform, keywords, program_lists
from .style import UNITY_6
from .translate import DEFAULT_HLSLCC, TranslateError, parse_params, translate_entry
from .typetree import SerializedFile, rewrite_file, write_object

D3D11, METAL = 4, 14  # Unity's numbers for shader platforms (D3D12 uses D3D11's programs)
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
    """The vertex-input map in the program's record (only there without separate parameter entries): Metal target = 13 +
    attribute index."""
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
    tmp = pool = None
    try:
        with cancel.later():
            tmp = tempfile.mkdtemp(dir=os.environ.get("TMPDIR"))
            pool = concurrent.futures.ProcessPoolExecutor(processes, initializer=_start_worker, initargs=(tmp,))
            _workers = (pool, processes)
        yield
    finally:
        try:
            _end_workers(pool, tmp)
        except KeyboardInterrupt:  # perhaps before it had begun
            _end_workers(pool, tmp)
            raise


def _end_workers(pool, tmp):
    global _workers
    with cancel.later():
        _workers = None
        over = f"{tmp}-over"
        if tmp:
            with contextlib.suppress(OSError):  # it was renamed before, when this is called again
                os.rename(tmp, over)  # after a cancel: what a worker still has to do fails at once
        if pool:
            pool.shutdown(cancel_futures=True)
        for folder in (tmp, over) if tmp else ():
            shutil.rmtree(folder, ignore_errors=True)


def _start_worker(tmp):
    os.environ["TMPDIR"] = tmp
    threading.Thread(target=_end_with_converter, args=(tmp,), daemon=True).start()


def _end_with_converter(tmp):
    """Without this a worker would wait for ever after a crash or "Force Quit" of the converter."""
    multiprocessing.parent_process().join()
    shutil.rmtree(tmp, ignore_errors=True)  # stops the translator, too
    time.sleep(1)
    os._exit(1)


def program_tasks(sh, pf, hlslcc, style=UNITY_6):
    """program_to_metal's task for every D3D11 program of the parsed form pf, in the order convert_shader takes
    their results: (blob entry, parameter entry or None, program, channels when there is none, hlslcc, style)."""
    entries, tasks = sh.entries[D3D11], []
    for sub in pf["m_SubShaders"]:
        for ps in sub["m_Passes"]:
            names = {i: n for n, i in ps["m_NameIndices"]}
            for stage in STAGES:
                prog = ps.get(stage)
                if not prog:
                    continue
                for subs, pidx in program_lists(prog):
                    for sp, param_index in zip(subs, pidx):
                        if gpu_platform(sp["m_GpuProgramType"]) != D3D11:
                            continue
                        pr = {"stage": stage, "gpu_type": sp["m_GpuProgramType"], "blob_index": sp["m_BlobIndex"],
                              "param_index": param_index, "common": prog.get("m_CommonParameters", {}), "names": names}
                        params, channels = (None, sp["m_Channels"]) if param_index is None else (entries[param_index], None)
                        tasks.append((entries[sp["m_BlobIndex"]], params, pr, channels, hlslcc, style))
    return tasks


def program_to_metal(task, tmp=None):
    """One program_tasks task -> (Metal source, parameter record, Metal blob entry, channels or None), or the why() of
    dropping it. Runs in a worker process while parallel() is open."""
    entry, params, pr, channels, hlslcc, style = task
    stage, together = pr["stage"], params is None  # the parameters are in the program's entry
    try:
        msl, spec = translate_entry(entry, params, pr, hlslcc, tmp, style)
        record = metal_param_record(msl, spec, stage)
        return (msl, record,
                metal_program_entry(entry, msl, pr["gpu_type"], stage, record if together else None, style),
                metal_channels({"m_Channels": channels}, msl, stage) if together else None)
    except (TranslateError, MetalError) as exc:
        return why(exc)


def translate_all(tasks, tmp):
    """program_to_metal of every task, in order: in the worker processes while parallel() is open."""
    if _workers is None or len(tasks) < 2:
        return [program_to_metal(t, tmp) for t in tasks]
    pool, processes = _workers
    size = max(1, min(32, len(tasks) // (4 * processes)))
    # Ctrl-C reaches every program in the Terminal window. If a worker ended of it, the pool could wait for the others
    # for good. They are started in here, so they don't hear of it; parallel() ends them.
    with cancel.later():
        parts = [pool.submit(_programs_to_metal, tasks[at:at + size]) for at in range(0, len(tasks), size)]
        while concurrent.futures.wait(parts, timeout=0.2).not_done and not cancel.asked():
            pass
    return [result for part in parts for result in part.result()]


def _programs_to_metal(tasks):
    return [program_to_metal(task) for task in tasks]


def own_parameters(record, number):
    """A parameter record as the lists of a program's own record: Unity 2020.2 to 2020.3.1 and 2021.1.0 keep the same
    twice. number(name): the name's number in the pass."""
    parsed, own = parse_params(record), copy.deepcopy(EMPTY_PARAMS)

    def variables(listed, vectors, matrices):
        for name, kind, rows, cols, is_matrix, array, offset in listed:
            v = {"m_NameIndex": number(name), "m_Index": offset, "m_ArraySize": array, "m_Type": kind}
            if is_matrix:
                matrices.append(dict(v, m_RowCount=rows))
            else:
                vectors.append(dict(v, m_Dim=cols))

    for cb in parsed["cbuffers"]:
        if not cb["name"]:
            continue
        new = {"m_NameIndex": number(cb["name"]), "m_MatrixParams": [], "m_VectorParams": [], "m_StructParams": [],
               "m_Size": cb["size"]}
        variables(cb["vecs"], new["m_VectorParams"], new["m_MatrixParams"])
        for st in cb["structs"]:
            struct_ = {"m_NameIndex": number(st["name"]), "m_Index": 0, "m_ArraySize": st["array"],
                       "m_StructSize": st["struct_size"], "m_VectorMembers": [], "m_MatrixMembers": []}
            variables(st["members"], struct_["m_VectorMembers"], struct_["m_MatrixMembers"])
            new["m_StructParams"].append(struct_)
        own["m_ConstantBuffers"].append(new)
    for name, kind, *values in parsed["resources"]:
        if kind == "texture":
            index, sampler, packed = values
            own["m_TextureParams"].append({
                "m_NameIndex": number(name), "m_Index": index, "m_MultiSampled": bool(packed & 1), "m_Dim": packed >> 1,
                "m_SamplerIndex": sampler - (1 << 32) if sampler >= 1 << 31 else sampler})
        else:  # constant buffers and structured buffers
            own["m_ConstantBufferBindings" if kind == "cbuffer" else "m_BufferParams"].append(
                {"m_NameIndex": number(name), "m_Index": values[0], "m_ArraySize": 1})
    return own


def convert_shader(obj, hlslcc, tmp, report, sink=None, style=UNITY_6):
    sh = Shader(obj)
    if D3D11 not in sh.platforms or METAL in sh.platforms:
        report.append({"shader": sh.name, "result": "skipped", "platforms": sh.platforms})
        return None
    d3d_entries = sh.entries[D3D11]
    metal_entries = list(d3d_entries)  # unreferenced entries keep their bytes
    new = copy.deepcopy(obj)
    pf = new["m_ParsedForm"]
    results = iter(translate_all(program_tasks(sh, pf, hlslcc, style), tmp))  # taken below in the same order
    made = {}   # place of a Direct3D entry -> the Metal entry that takes it
    extra = {}  # other Metal entries for such a place -> their places behind all of those
    dropped = []

    def place(index, entry):
        """Where this Metal entry for the Direct3D one at `index` goes. Unity stores the same entry only once, but
        programs can share their Direct3D code and differ for Metal: names, inline samplers and the members of
        constant buffers aren't in that code."""
        if made.setdefault(index, entry) == entry:
            return index
        return extra.setdefault(entry, len(d3d_entries) + len(extra))

    for si, sub in enumerate(pf["m_SubShaders"]):
        for pi, ps in enumerate(sub["m_Passes"]):
            numbers = dict(ps["m_NameIndices"])
            names = {i: n for n, i in numbers.items()}
            kept = []  # (Metal source, where) of this pass, for the sink

            def number(name):
                return numbers.setdefault(name, len(numbers))

            if isinstance(ps.get("m_Platforms"), (bytes, bytearray)):
                # until Unity 2022.3 each pass lists the platforms it was compiled for
                ps["m_Platforms"] = bytes(METAL for b in ps["m_Platforms"] if b == D3D11)
            for stage in STAGES:
                prog = ps.get(stage)
                if not prog:
                    continue
                new_subs, new_pidx = [], []
                for subs, pidx in program_lists(prog):
                    keep_s, keep_p = [], []
                    for sp, param_index in zip(subs, pidx):
                        if gpu_platform(sp["m_GpuProgramType"]) != D3D11:
                            continue
                        kw = keywords(sp, pf.get("m_KeywordNames"), names)
                        result = next(results)
                        if isinstance(result, dict):
                            dropped.append({"subshader": si, "pass": pi, "stage": stage, "keywords": kw, **result})
                            continue
                        msl, record, entry, channels = result
                        kept.append((msl, {"shader": sh.name, "subshader": si, "pass": pi, "stage": stage,
                                           "keywords": kw}))
                        sp = dict(sp, m_GpuProgramType=23 if stage == "progVertex" else 24,
                                  m_BlobIndex=place(sp["m_BlobIndex"], entry))
                        if param_index is None:  # the entry has the parameters, too
                            sp["m_Channels"] = channels
                            if "m_Parameters" in sp:
                                sp["m_Parameters"] = copy.deepcopy(EMPTY_PARAMS)
                            else:
                                sp.update(own_parameters(record, number))
                        else:
                            param_index = place(param_index, record)
                        keep_s.append(sp)
                        keep_p.append(param_index)
                    new_subs.append(keep_s)
                    new_pidx.append(keep_p)
                set_programs(prog, new_subs, new_pidx)
                if "m_CommonParameters" in prog:
                    prog["m_CommonParameters"] = copy.deepcopy(EMPTY_PARAMS)
            if len(numbers) != len(names):
                ps["m_NameIndices"] = sorted(numbers.items(), key=lambda pair: pair[0].encode("utf-8", "surrogateescape"))
            if any(d["pass"] == pi and d.get("subshader") == si for d in dropped):
                # Like Unity's own Mac build: a pass with a stage Metal cannot run gets no programs at all,
                # so the player skips this subshader and uses the next one (or the fallback).
                for stage in STAGES:
                    prog = ps.get(stage)
                    if prog:
                        none = [[] for _ in program_lists(prog)]
                        set_programs(prog, none, none)
            elif sink:
                for msl, where in kept:
                    sink(msl, where)
    if next(results, None) is not None:
        raise AssertionError(f"{sh.name}: program_tasks found more programs than convert_shader took")
    for index, entry in made.items():
        metal_entries[index] = entry
    blob, offsets, clens, dlens = bytearray(), [], [], []
    for raw in pack_segments([*metal_entries, *extra]):
        packed = lz4_literals(raw)
        assert lz4_block(packed, len(raw)) == raw
        offsets.append(len(blob))
        clens.append(len(packed))
        dlens.append(len(raw))
        blob += packed
    new["platforms"] = [METAL]
    new["offsets"] = [offsets]
    new["compressedLengths"] = [clens]
    new["decompressedLengths"] = [dlens]
    new["compressedBlob"] = bytes(blob)
    report.append({"shader": sh.name, "result": "converted", "dropped": dropped, "split_entries": len(extra)})
    return new


def set_programs(prog, lists, parameters):
    """Put these program lists in the place of what program_lists() gives."""
    if "m_PlayerSubPrograms" in prog:
        prog["m_PlayerSubPrograms"], prog["m_ParameterBlobIndices"] = lists, [list(p) for p in parameters]
    else:
        prog["m_SubPrograms"], = lists


def convert_file(src, dst, tree, hlslcc=DEFAULT_HLSLCC, sink=None, compute_tree=None, style=UNITY_6):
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
                    new, entry = convert_compute(sf.read_object(pid, compute_tree), hlslcc, tmp, sink, style)
                    report.append(dict(entry, path_id=pid))
                    if new is not None:
                        replacements[pid] = write_object(new, compute_tree, sf.e)
                    continue
                if o["class_id"] != 48:
                    continue
                new = convert_shader(sf.read_object(pid, tree), hlslcc, tmp, report, sink, style)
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
