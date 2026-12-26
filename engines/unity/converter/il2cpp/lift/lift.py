"""Lift a Windows x86-64 DLL to C: python lift.py GameAssembly.dll OUT_DIR [--max-bytes N]

Writes OUT_DIR/lifted.h, lifted_NNN.c (one C function per guest function) and lifted_table.c (entry table, which
entries can be patched on the Rosetta bench, fallback sites), plus lift_report.txt (coverage) and lifted_shards.txt.

The functions are packed into lifted_NNN.c files of at most --max-bytes of C each, so they compile in parallel
in even pieces; a function bigger than that gets a file of its own. lifted_shards.txt has one line per file: its
name, its size and its biggest function's size (bytes), which tell how much memory clang will need for it.
"""
import argparse
import collections
import gc
import glob
import os
import pickle
import re
import sys
import tempfile
import time

import cfg
import pe
import sem

PIECES = 48  # the functions are written in this many parts, each by a process of its own (in_children)


def patchable(prog, fn, targets):
    """True when a 5-byte jmp can replace the entry: >= 5 bytes of this function's code, nothing jumps inside them."""
    entry = fn.entry
    covered = 0
    va = entry
    while covered < 5:
        ins = fn.insns.get(va)
        if ins is None:
            return False
        covered += ins.len
        va = ins.next_ip
    return not any(t in targets for t in range(entry + 1, entry + 5))


def pieces_of(entries, funcs, count):
    """`entries` cut into about `count` runs with about as many instructions each."""
    share = sum(len(funcs[va].insns) for va in entries) / count
    pieces, piece, size = [], [], 0
    for va in entries:
        piece.append(va)
        size += len(funcs[va].insns)
        if size >= share:
            pieces.append(piece)
            piece, size = [], 0
    return pieces + [piece] if piece else pieces


def in_children(work, count, jobs):
    """[work(0), …, work(count - 1)], each in a fork of this process, `jobs` at a time. A child copies the memory it
    touches (Python counts references in the objects themselves), so each does one small part and is gone."""
    results, running, waiting = [None] * count, {}, list(range(count))
    with tempfile.TemporaryDirectory() as tmp:
        while waiting or running:
            while waiting and len(running) < jobs:
                i = waiting.pop(0)
                pid = os.fork()
                if not pid:
                    status = 1
                    try:
                        with open(os.path.join(tmp, str(i)), "wb") as fh:
                            pickle.dump(work(i), fh)
                        status = 0
                    except BaseException:
                        sys.excepthook(*sys.exc_info())
                    finally:
                        sys.stderr.flush()
                        os._exit(status)
                running[pid] = i
            pid, status = os.wait()
            i = running.pop(pid)
            if status:
                for other in running:
                    os.waitpid(other, 0)
                sys.exit(f"part {i + 1} of {count} failed ({status})")
            with open(os.path.join(tmp, str(i)), "rb") as fh:
                results[i] = pickle.load(fh)
    return results


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("dll")
    ap.add_argument("out")
    ap.add_argument("--max-bytes", type=int, default=4_000_000, help="C per file (a bigger function gets its own)")
    ap.add_argument("--jobs", type=int, default=os.cpu_count() or 1, help="processes writing C at the same time")
    args = ap.parse_args()
    gc.disable()  # it finds nothing here, and would go through (and in the children copy) millions of instructions
    t0 = time.time()
    img = pe.load(args.dll)
    prog = cfg.Program(img)
    funcs = prog.find_entries()
    entries = sorted(funcs)
    index_of = {va: i for i, va in enumerate(entries)}
    print(f"{len(entries)} functions, {sum(len(f.insns) for f in funcs.values())} instructions "
          f"({time.time() - t0:.1f} s)")
    targets = set()
    for f in funcs.values():
        targets |= f.leaders
    os.makedirs(args.out, exist_ok=True)
    pieces = pieces_of(entries, funcs, PIECES)

    def lift_piece(number):
        """Writes the C of one piece. Returns its shards (name, bytes, biggest function's bytes), its functions with C
        for all of their instructions, and how often each instruction without C occurs."""
        shards, whole, reasons = [], set(), collections.Counter()

        def write_shard(functions):
            text = '#include "lifted.h"\n' + "".join(functions)
            for line in text.splitlines():
                if line.startswith("  /* ") and " lift_jump_native(c, " in line:
                    reasons[line[5:line.index(" */")]] += 1
            name = f"lifted_{number:02d}{len(shards):03d}.c"
            path = os.path.join(args.out, name)
            old = open(path).read() if os.path.exists(path) else None
            if old != text:  # keep timestamps of unchanged shards (incremental builds)
                with open(path, "w") as fh:
                    fh.write(text)
            shards.append((name, len(text), max(len(f) for f in functions)))

        functions, size = [], 0
        for va in pieces[number]:
            L = sem.Lifter(prog, funcs[va], index_of)
            code = L.emit()
            if not L.fallbacks:
                whole.add(va)
            if functions and size + len(code) > args.max_bytes:
                write_shard(functions)
                functions, size = [], 0
            functions.append(code)
            size += len(code)
        write_shard(functions)
        return shards, whole, reasons

    shards, whole, reasons = [], set(), collections.Counter()
    for piece_shards, piece_whole, piece_reasons in in_children(lift_piece, len(pieces), args.jobs):
        shards += piece_shards
        whole |= piece_whole
        reasons += piece_reasons
    written = {name for name, _, _ in shards}
    for path in glob.glob(os.path.join(args.out, "lifted_*.c")):  # from an earlier run that made more files
        if re.fullmatch(r"lifted_\d+\.c", os.path.basename(path)) and os.path.basename(path) not in written:
            os.remove(path)
    with open(os.path.join(args.out, "lifted_shards.txt"), "w") as fh:
        fh.write("".join(f"{name}\t{size}\t{biggest}\n" for name, size, biggest in shards))
    # Fallback site table: the VA of each unsupported instruction and why.
    sites = []
    for va in entries:
        fn = funcs[va]
        for a, ins in fn.insns.items():
            h = sem.HANDLERS.get(ins.mnemonic)
            if h is None or (ins.has_lock_prefix and ins.mnemonic not in sem.LOCKABLE):
                sites.append((a, sem._fmt.format(ins).split()[0] if ins else "?"))
    exported = {img.base + rva for rva in img.exports.values()}
    leaves = sorted(va for va in exported if va in funcs and sem.leaf_stack(prog, va, whole) is not None)
    with open(os.path.join(args.out, "lifted.h"), "w") as fh:
        fh.write('#include "lift_rt.h"\n')
        for va in entries:
            fh.write(f"void F_{va:x}(cpu_t *restrict c);\n")
    with open(os.path.join(args.out, "lifted_table.c"), "w") as fh:
        fh.write('#include "lifted.h"\n')
        fh.write(f"const uint32_t lift_nfuncs = {len(entries)};\n")
        fh.write("const uint32_t lift_entry_rva[] = {\n")  # sorted; addresses are relative to the load base
        fh.write(",\n".join(f"0x{va - img.base:x}" for va in entries) + "};\n")
        fh.write("const lift_fn lift_entry_fn[] = {\n")
        fh.write(",\n".join(f"F_{va:x}" for va in entries) + "};\n")
        fh.write("const uint8_t lift_entry_patch[] = {\n")
        fh.write(",".join("1" if patchable(prog, funcs[va], targets) else "0" for va in entries) + "};\n")
        fh.write(f"uint8_t lift_on[{len(entries)}] = {{0}};\nuint64_t lift_counts[{len(entries)}] = {{0}};\n")
        fh.write(f"const uint32_t lift_nleaf = {len(leaves)};\nconst uint32_t lift_leaf_rva[] = {{")
        fh.write((",".join(f"0x{va - img.base:x}" for va in leaves) or "0") + "};\n")
        sites.sort()
        fh.write(f"const uint32_t lift_nsites = {len(sites)};\n")
        fh.write("const uint32_t lift_site_rva[] = {" + ",".join(f"0x{a - img.base:x}" for a, _ in sites) + "};\n")
        fh.write("const char *const lift_site_why[] = {" + ",".join(f'"{r}"' for _, r in sites) + "};\n")
    ninsn = sum(len(f.insns) for f in funcs.values())
    report = [f"functions {len(entries)}", f"instructions {ninsn}",
              f"unsupported instruction sites {len(sites)} ({100 * len(sites) / ninsn:.3f}%)",
              f"patchable entries {sum(1 for va in entries if patchable(prog, funcs[va], targets))}",
              f"exports that run on their own {len(leaves)}",
              "top unsupported:"] + [f"  {c:6} {r}" for r, c in reasons.most_common(40)]
    with open(os.path.join(args.out, "lift_report.txt"), "w") as fh:
        fh.write("\n".join(report) + "\n")
    print("\n".join(report[:5]))
    print(f"wrote {len(shards)} files to {args.out} ({time.time() - t0:.1f} s)")


if __name__ == "__main__":
    sys.exit(main())
