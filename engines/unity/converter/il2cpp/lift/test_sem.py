"""The lifter's instruction semantics, checked by running them. In this folder, with the lifter's Python:

    ../../../tools/il2cpp/venv/bin/python -m unittest test_sem

(converter/tests/test_il2cpp.py runs this.) Each case is x86-64 machine code assembled by clang and ending in ret. It
is lifted with sem.Lifter, compiled for arm64 with the product's flags and run from a known state (every register, every
xmm register and a buffer at rdi). The state after it must match values computed here in Python and, when Rosetta is
installed, the same machine code run as x86-64.
"""
import math
import os
import platform
import random
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import types
import unittest
from pathlib import Path

from iced_x86 import Decoder, FlowControl, OpKind

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parents[1]))  # converter/: the product's compiler flags
import cfg  # noqa: E402
import lift  # noqa: E402
import sem  # noqa: E402
from gameport.il2cpp import LIFTED_FLAGS  # noqa: E402

BASE = 0x180000000
MEM = 512
GPR = sem.GPR
U64 = (1 << 64) - 1


def d64(v):
    return struct.unpack("<Q", struct.pack("<d", v))[0]


def f32x4(*v):
    b = struct.pack("<4f", *v)
    return struct.unpack("<2Q", b)


def as_f64(bits):
    return struct.unpack("<d", struct.pack("<Q", bits))[0]


def as_f32x4(lo, hi):
    return struct.unpack("<4f", struct.pack("<2Q", lo, hi))


NAN = 0x7FF8000000000000
NAN_PAYLOAD = 0x7FF8000000000123


FUNCTION_STEP = 0x1000


class Case:
    """x86 code (Intel syntax, without the final ret; or a list of functions, FUNCTION_STEP bytes apart, of which the
    first is run), the start state that differs from the random default, and the expected end state: {"rax": v,
    "xmm2": (lo, hi), "mem": {offset: bytes}}."""

    def __init__(self, name, asm, r=None, x=None, mem=b"", want=None, native=True):
        self.name, self.asm, self.want, self.native = name, asm, want or {}, native
        rng = random.Random(name)
        self.r = [rng.getrandbits(64) for _ in range(16)]
        self.x = [(rng.getrandbits(64), rng.getrandbits(64)) for _ in range(16)]
        for k, v in (r or {}).items():
            self.r[GPR.index(k)] = v & U64
        for k, v in (x or {}).items():
            self.x[k] = v
        self.mem = bytes(mem) + bytes(MEM - len(mem))


def assemble(asm, work):
    """Machine code for Intel-syntax asm: clang's assembler, ELF object, the .text bytes."""
    src, obj = work / "c.s", work / "c.o"
    src.write_text(".intel_syntax noprefix\n" + asm + "\nret\n")
    subprocess.run(["clang", "-target", "x86_64-unknown-linux-gnu", "-c", str(src), "-o", str(obj)], check=True,
                   capture_output=True)
    e = obj.read_bytes()
    shoff, = struct.unpack_from("<Q", e, 0x28)
    shentsize, shnum, shstrndx = struct.unpack_from("<HHH", e, 0x3A)

    def sh(i):
        name, _, _, _, off, size = struct.unpack_from("<IIQQQQ", e, shoff + i * shentsize)
        return name, off, size
    stroff = sh(shstrndx)[1]
    for i in range(shnum):
        name, off, size = sh(i)
        if e[stroff + name:e.index(b"\0", stroff + name)] == b".text":
            return e[off:off + size]
    raise AssertionError("no .text")


class FakeProgram:
    def __init__(self, entries):
        self.base = BASE
        self.entries = set(entries)

    def catches(self, va):
        return False


def function(code, entry):
    fn = cfg.Function(entry)
    fn.leaders.add(entry)
    for ins in Decoder(64, code, ip=entry):
        fn.insns[ins.ip] = ins
        if ins.flow_control in (FlowControl.CONDITIONAL_BRANCH, FlowControl.UNCONDITIONAL_BRANCH) and \
                ins.op0_kind == OpKind.NEAR_BRANCH64:
            fn.leaders.add(ins.near_branch_target)
    return fn


def c_bytes(b):
    return "{" + ",".join(str(x) for x in b) + "}"


def c_state(case):
    r = ",".join(f"0x{v:x}ull" for v in case.r)
    x = ",".join(f"0x{v:x}ull" for pair in case.x for v in pair)
    return f"{{{{{r}}}, {{{x}}}, {c_bytes(case.mem)}}}"


PRELUDE = f"""#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <stdint.h>
#define MEM {MEM}
typedef struct {{ uint64_t r[16]; uint64_t x[32]; uint8_t m[MEM]; }} st_t;
static uint8_t mem[MEM] __attribute__((aligned(64)));
static void dump(int i, const uint64_t *r, const void *x) {{
    uint64_t xs[32];
    memcpy(xs, x, sizeof xs);
    printf("%d", i);
    for (int k = 0; k < 16; k++) printf(" %llx", (unsigned long long)r[k]);
    for (int k = 0; k < 32; k++) printf(" %llx", (unsigned long long)xs[k]);
    printf(" ");
    for (int k = 0; k < MEM; k++) printf("%02x", mem[k]);
    printf("\\n");
}}
"""

LIFTED_MAIN = """
static uint8_t stack[1 << 16] __attribute__((aligned(16)));
int main(void) {
    static cpu_t c;
    for (int i = 0; i < NC; i++) {
        memset(&c, 0, sizeof c);
        memcpy(c.r, S[i].r, sizeof c.r);
        memcpy(c.x, S[i].x, sizeof c.x);
        memcpy(mem, S[i].m, MEM);
        uint64_t sp = (uint64_t)(uintptr_t)(stack + sizeof stack - 4096);
        c.r[4] = sp;
        c.r[7] = (uint64_t)(uintptr_t)mem;
        W64(sp, 0xdeadull);
        c.mxcsr = 0x1f80;
        F[i](&c);
        if (c.rip != 0xdead || c.r[4] != sp + 8) { printf("BADRET %d\\n", i); return 4; }
        c.r[4] = 0;
        c.r[7] -= (uint64_t)(uintptr_t)mem;
        dump(i, c.r, c.x);
    }
    return 0;
}
"""

STUBS = f"""#include "lift_rt.h"
uint64_t lift_image_base = 0x{BASE:x}ull;
static void escape(const char *how, uint64_t t) {{ printf("ESCAPE %s 0x%llx\\n", how, (unsigned long long)t); exit(3); }}
void lift_call(cpu_t *c, uint64_t t) {{ escape("call", t); }}
void lift_call_native(cpu_t *c, uint64_t t) {{ escape("call_native", t); }}
_Noreturn void lift_jump_native(cpu_t *c, uint64_t t) {{ escape("jump_native", t); exit(3); }}
void lift_tail(cpu_t *c, uint64_t t) {{ escape("tail", t); }}
uint64_t lift_cpuid(cpu_t *c, uint32_t leaf, uint32_t sub) {{ escape("cpuid", leaf); return 0; }}
void lift_eh_continue(cpu_t *c) {{ escape("eh", 0); }}
"""

# x86-64 (Rosetta): load every register from g_regs/g_xmm, call the code, store them back (rsp excepted).
_LOAD = "".join(f" movdqu xmm{i}, [rax + {16 * i}]\n" for i in range(16))
_STORE = "".join(f" movdqu [rax + {16 * i}], xmm{i}\n" for i in range(16))
_GL = "".join(f" mov {GPR[i]}, [rax + {8 * i}]\n" for i in range(1, 16) if i != 4)
_GS = "".join(f" mov [rax + {8 * i}], {GPR[i]}\n" for i in range(1, 16) if i != 4)
NATIVE_MAIN = (r"""
#include <sys/mman.h>
uint64_t g_regs[16], g_xmm[32];
void *g_code;
void run_native(void);
__asm__(".intel_syntax noprefix\n.globl _run_native\n_run_native:\n"
" push rbp\n push rbx\n push r12\n push r13\n push r14\n push r15\n sub rsp, 8\n"
" lea rax, [rip + _g_xmm]\n" LOADX " lea rax, [rip + _g_regs]\n" LOADG " mov rax, [rax]\n"
" call qword ptr [rip + _g_code]\n"
" push rax\n lea rax, [rip + _g_regs]\n" STOREG " pop rcx\n mov [rax], rcx\n"
" lea rax, [rip + _g_xmm]\n" STOREX
" add rsp, 8\n pop r15\n pop r14\n pop r13\n pop r12\n pop rbx\n pop rbp\n ret\n.att_syntax\n");
int main(void) {
    for (int i = 0; i < NC; i++) {
        uint8_t *code = mmap(0, 1 << 16, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANON, -1, 0);
        memcpy(code, CODE[i], CODELEN[i]);
        mprotect(code, 1 << 16, PROT_READ | PROT_EXEC);
        memcpy(g_regs, S[i].r, sizeof g_regs);
        memcpy(g_xmm, S[i].x, sizeof g_xmm);
        memcpy(mem, S[i].m, MEM);
        g_regs[7] = (uint64_t)(uintptr_t)mem;
        g_code = code;
        run_native();
        g_regs[4] = 0;
        g_regs[7] -= (uint64_t)(uintptr_t)mem;
        dump(i, g_regs, g_xmm);
    }
    return 0;
}
""".replace("LOADX", '"' + _LOAD.replace("\n", "\\n") + '"')
               .replace("STOREX", '"' + _STORE.replace("\n", "\\n") + '"')
               .replace("LOADG", '"' + _GL.replace("\n", "\\n") + '"')
               .replace("STOREG", '"' + _GS.replace("\n", "\\n") + '"'))


def parse(out, n):
    res = [None] * n
    for line in out.splitlines():
        f = line.split()
        if not f or not f[0].isdigit():
            raise AssertionError(line)
        i = int(f[0])
        r = [int(v, 16) for v in f[1:17]]
        xs = [int(v, 16) for v in f[17:49]]
        res[i] = {"r": r, "x": [(xs[2 * k], xs[2 * k + 1]) for k in range(16)], "mem": bytes.fromhex(f[49])}
    return res


class SemanticsTest:
    """Mixin: runs CASES (a list of Case) lifted and, when possible, natively."""
    CASES = []

    @classmethod
    def setUpClass(cls):
        if platform.machine() != "arm64" or not shutil.which("clang"):
            raise unittest.SkipTest("needs an Apple Silicon Mac with clang")
        cls.work = Path(tempfile.mkdtemp())
        cases = cls.CASES
        codes, entries, parts, va = [], [], [], BASE
        for case in cases:
            entries.append(va + FUNCTION_STEP)
            codes.append(b"")
            for asm in [case.asm] if isinstance(case.asm, str) else case.asm:
                va += FUNCTION_STEP
                code = assemble(asm, cls.work)
                assert len(code) <= FUNCTION_STEP
                codes[-1] += bytes((va - entries[-1]) - len(codes[-1])) + code
                parts.append((code, va))
        prog = FakeProgram(va for _, va in parts)
        index_of = {va: i for i, (_, va) in enumerate(parts)}
        funcs, cls.fallbacks = [f"void F_{va:x}(cpu_t *restrict c);\n" for _, va in parts], []
        for code, va in parts:
            L = sem.Lifter(prog, function(code, va), index_of)
            funcs.append(L.emit())
            if va in entries:
                cls.fallbacks.append(0)
            cls.fallbacks[-1] += L.fallbacks
        n = len(cases)
        states = "static const st_t S[NC] = {" + ",\n".join(c_state(c) for c in cases) + "};\n"
        head = f"#define NC {n}\n" + PRELUDE + states
        lifted = (head + STUBS + "".join(funcs) +
                  "static const lift_fn F[NC] = {" + ",".join(f"F_{va:x}" for va in entries) + "};\n" + LIFTED_MAIN)
        (cls.work / "lifted.c").write_text(lifted)
        p = subprocess.run(["clang", *LIFTED_FLAGS, "-I", str(HERE / "rt"), str(cls.work / "lifted.c"), "-o",
                            str(cls.work / "lifted")], capture_output=True, text=True)
        if p.returncode:
            raise AssertionError("lifted C does not compile:\n" + p.stderr[-4000:])
        p = subprocess.run([str(cls.work / "lifted")], capture_output=True, text=True, timeout=60)
        if p.returncode:
            raise AssertionError(f"lifted run failed ({p.returncode}):\n{p.stdout[-2000:]}{p.stderr[-2000:]}")
        cls.lifted = parse(p.stdout, n)
        native = (head + "".join(f"static const uint8_t CODE{i}[] = {c_bytes(c)};\n" for i, c in enumerate(codes)) +
                  "static const uint8_t *const CODE[NC] = {" + ",".join(f"CODE{i}" for i in range(n)) + "};\n" +
                  "static const unsigned CODELEN[NC] = {" + ",".join(str(len(c)) for c in codes) + "};\n" +
                  NATIVE_MAIN)
        (cls.work / "native.c").write_text(native)
        cls.native = None
        p = subprocess.run(["clang", "-arch", "x86_64", "-O1", "-w", str(cls.work / "native.c"), "-o",
                            str(cls.work / "native")], capture_output=True, text=True)
        if p.returncode:
            raise AssertionError("native harness does not compile:\n" + p.stderr[-4000:])
        try:
            p = subprocess.run([str(cls.work / "native")], capture_output=True, text=True, timeout=60)
        except OSError:  # no Rosetta: Python expectations only
            return
        if p.returncode == 0:
            cls.native = parse(p.stdout, n)

    @classmethod
    def tearDownClass(cls):
        if getattr(cls, "work", None):
            shutil.rmtree(cls.work, ignore_errors=True)

    def test_every_instruction_is_lifted(self):
        for case, fb in zip(self.CASES, self.fallbacks):
            self.assertEqual(fb, 0, f"{case.name}: {fb} fallbacks")

    def test_results_are_the_expected_values(self):
        for case, got in zip(self.CASES, self.lifted):
            for k, v in case.want.items():
                with self.subTest(case=case.name, what=k):
                    if k == "mem":
                        for off, b in v.items():
                            self.assertEqual(got["mem"][off:off + len(b)].hex(), bytes(b).hex(), f"mem+{off}")
                    elif k.startswith("xmm"):
                        self.assertEqual(tuple(map(hex, got["x"][int(k[3:])])), tuple(map(hex, v)))
                    else:
                        self.assertEqual(hex(got["r"][GPR.index(k)]), hex(v & U64))

    def test_results_match_x86(self):
        if self.native is None:
            self.skipTest("Rosetta is not installed")
        for case, got, want in zip(self.CASES, self.lifted, self.native):
            if not case.native:
                continue
            with self.subTest(case=case.name):
                for k in range(16):
                    self.assertEqual(hex(got["r"][k]), hex(want["r"][k]), GPR[k])
                for k in range(16):
                    self.assertEqual(tuple(map(hex, got["x"][k])), tuple(map(hex, want["x"][k])), f"xmm{k}")
                self.assertEqual(got["mem"].hex(), want["mem"].hex(), "memory")


# ---- SQRTPS / SQRTPD ----
class SqrtTests(SemanticsTest, unittest.TestCase):
    CASES = [
        Case("sqrtpd reg", "sqrtpd xmm0, xmm1", x={1: (d64(4.0), d64(2.25))},
             want={"xmm0": (d64(2.0), d64(1.5)), "xmm1": (d64(4.0), d64(2.25))}),
        Case("sqrtpd specials", "sqrtpd xmm3, xmm3\nsqrtpd xmm4, xmm5",
             x={3: (d64(math.inf), d64(-0.0)), 5: (NAN_PAYLOAD, d64(0.0))},
             want={"xmm3": (d64(math.inf), d64(-0.0)), "xmm4": (NAN_PAYLOAD, 0)}),
        Case("sqrtpd mem", "sqrtpd xmm6, xmmword ptr [rdi + 16]", mem=bytes(16) + struct.pack("<2d", 9.0, 0.25),
             want={"xmm6": (d64(3.0), d64(0.5))}),
        Case("sqrtps reg", "sqrtps xmm0, xmm1", x={1: f32x4(1.0, 4.0, 9.0, 0.25)},
             want={"xmm0": f32x4(1.0, 2.0, 3.0, 0.5)}),
        Case("sqrtps mem", "sqrtps xmm7, xmmword ptr [rdi]", mem=struct.pack("<4f", 16.0, math.inf, -0.0, 2.0),
             want={"xmm7": f32x4(4.0, math.inf, -0.0, math.sqrt(2.0))}),
    ]


# ---- CMPPS / CMPPD / CMPSS / CMPSD ----
PREDS = ["eq", "lt", "le", "unord", "neq", "nlt", "nle", "ord"]


def pred(p, a, b):
    un = math.isnan(a) or math.isnan(b)
    return [a == b, a < b, a <= b, un, not a == b, not a < b, not a <= b, not un][p]


def packed_case(name, single, xa, xb):
    """cmp<p>ps/pd for every predicate, xmm0 against xmm1, into xmm2..xmm9; also one memory form into xmm10."""
    s = "ps" if single else "pd"
    asm = "\n".join(f"movaps xmm{2 + p}, xmm0\ncmp{PREDS[p]}{s} xmm{2 + p}, xmm1" for p in range(8))
    asm += f"\nmovaps xmm10, xmm0\ncmpnle{s} xmm10, xmmword ptr [rdi]"
    mem = struct.pack("<2Q", *xb)
    want = {}
    for p in range(8):
        if single:
            la, lb = as_f32x4(*xa), as_f32x4(*xb)
            lanes = [0xFFFFFFFF if pred(p, a, b) else 0 for a, b in zip(la, lb)]
            v = (lanes[0] | lanes[1] << 32, lanes[2] | lanes[3] << 32)
        else:
            v = tuple(U64 if pred(p, as_f64(a), as_f64(b)) else 0 for a, b in zip(xa, xb))
        want[f"xmm{2 + p}"] = v
    want["xmm10"] = want["xmm8"]  # nle
    return Case(name, asm, x={0: xa, 1: xb}, mem=mem, want=want)


def scalar_case(name, single, xa, xb):
    """cmp<p>ss/sd: only lane 0 changes; the destination's upper lanes (random bits here) stay."""
    s = "ss" if single else "sd"
    size = "dword" if single else "qword"
    asm = "\n".join(f"movaps xmm{2 + p}, xmm0\ncmp{PREDS[p]}{s} xmm{2 + p}, xmm1" for p in range(8))
    asm += f"\nmovaps xmm10, xmm0\ncmpnlt{s} xmm10, {size} ptr [rdi]\nmovaps xmm11, xmm0\ncmple{s} xmm11, {size} ptr [rdi]"
    mem = struct.pack("<2Q", *xb)
    want = {}
    for p in range(8):
        if single:
            a, b = as_f32x4(*xa)[0], as_f32x4(*xb)[0]
            v = ((xa[0] & ~0xFFFFFFFF) | (0xFFFFFFFF if pred(p, a, b) else 0), xa[1])
        else:
            v = (U64 if pred(p, as_f64(xa[0]), as_f64(xb[0])) else 0, xa[1])
        want[f"xmm{2 + p}"] = v
    want["xmm10"], want["xmm11"] = want["xmm7"], want["xmm4"]
    return Case(name, asm, x={0: xa, 1: xb}, mem=mem, want=want)


def f32_lo(v, upper):
    return (upper & ~0xFFFFFFFF) | struct.unpack("<I", struct.pack("<f", v))[0]


class CompareTests(SemanticsTest, unittest.TestCase):
    nan = math.nan
    CASES = [
        packed_case("cmppd eq/gt", False, (d64(1.0), d64(2.0)), (d64(1.0), d64(1.0))),
        packed_case("cmppd lt/unordered", False, (d64(1.0), NAN), (d64(2.0), d64(1.0))),
        packed_case("cmppd nan/eq", False, (NAN_PAYLOAD, d64(-0.0)), (NAN, d64(0.0))),
        packed_case("cmpps", True, f32x4(1.0, 2.0, 3.0, math.nan), f32x4(1.0, 1.0, 4.0, 0.0)),
        packed_case("cmpps nan/zero/inf", True, f32x4(0.0, -0.0, math.inf, 1.0), f32x4(math.nan, 0.0, math.inf, math.nan)),
        scalar_case("cmpsd lt", False, (d64(1.0), 0x0123456789ABCDEF), (d64(2.0), d64(0.0))),
        scalar_case("cmpsd eq", False, (d64(3.0), 0xFEDCBA9876543210), (d64(3.0), d64(9.0))),
        scalar_case("cmpsd gt", False, (d64(5.0), 0x1111111122222222), (d64(-5.0), NAN)),
        scalar_case("cmpsd nan", False, (NAN, 0x3333333344444444), (d64(1.0), d64(1.0))),
        scalar_case("cmpss lt", True, (f32_lo(1.0, 0xAAAAAAAABBBBBBBB), 0xCCCCCCCCDDDDDDDD), f32x4(2.0, 0, 0, 0)),
        scalar_case("cmpss eq", True, (f32_lo(-0.0, 0x5555555566666666), 0x7777777788888888), f32x4(0.0, 1, 2, 3)),
        scalar_case("cmpss nan", True, (f32_lo(1.0, 0x9999999900000000), 0x12345678), f32x4(math.nan, 0, 0, 0)),
    ]


# ---- CLC / STC / CMC: the fused flags of the previous cmp/test must not be used after them ----
class CarryTests(SemanticsTest, unittest.TestCase):
    CASES = [
        Case("clc after cmp", "mov eax, 1\ncmp eax, 2\nclc\nsetb cl\nsetae dl\njb 1f\nmov r8d, 7\n1:",
             r={"rcx": 0x1100, "rdx": 0x2200, "r8": 0},
             want={"rcx": 0x1100, "rdx": 0x2201, "r8": 7}),
        Case("stc after test", "test eax, eax\nstc\nsetb cl\nsetae dl\ncmovb r9, r10\nmov r11d, 1\nadc r11d, 0",
             r={"rcx": 0, "rdx": 0, "r9": 1, "r10": 2},
             want={"rcx": 1, "rdx": 0, "r9": 2, "r11": 2}),
        Case("stc after xor", "xor eax, eax\nstc\njae 1f\nmov ebx, 5\n1:\nsbb rsi, rsi", r={"rbx": 0},
             want={"rbx": 5, "rsi": U64}),
        Case("cmc", "mov eax, 1\ncmp eax, 2\ncmc\nsetb cl\ncmc\nsetb dl\nmov r8d, 5\nadc r8d, 0\nclc\ncmc\nsbb r9, r9",
             r={"rcx": 0, "rdx": 0}, want={"rcx": 0, "rdx": 1, "r8": 6, "r9": U64}),
        Case("clc keeps zf", "cmp eax, eax\nclc\nsete cl\nsetbe dl", r={"rcx": 0, "rdx": 0},
             want={"rcx": 1, "rdx": 1}),
    ]


# ---- RCL / RCR ----
def rc_ref(op, n, val, cf, count):
    """Intel's pseudocode, bit by bit: (value, cf, of or None when undefined)."""
    m = (1 << n) - 1
    c = count & (0x3F if n == 64 else 0x1F)
    if c == 0:
        return val & m, cf, None
    tc = c % (n + 1) if n < 32 else c
    v = val & m
    of = None
    if op == "rcr" and c == 1:
        of = (v >> (n - 1)) ^ cf
    for _ in range(tc):
        if op == "rcl":
            v, cf = ((v << 1) | cf) & m, v >> (n - 1)
        else:
            v, cf = (v >> 1) | (cf << (n - 1)), v & 1
    if op == "rcl" and c == 1:
        of = (v >> (n - 1)) ^ cf
    return v, cf, of


REG = {8: "al", 16: "ax", 32: "eax", 64: "rax"}
PTR = {8: "byte", 16: "word", 32: "dword", 64: "qword"}
IMM_COUNTS = [1, 2, 7, 8, 9, 16, 17, 31, 33, 63, 65, 32, 64]
CL_COUNTS = [1, 3, 8, 9, 16, 17, 18, 31, 33, 40, 63, 65, 255, 0, 32, 64]


def rc_case(op, n, memory):
    """One rcl/rcr per count (immediate, then cl), each from its own value and carry, stored with CF (and OF where
    the count is 1) to the buffer. 32-bit register forms show the zero-extension through rax, also for count 0."""
    rng = random.Random(f"{op}{n}{memory}")
    lines, want = [], {}
    counts = [(c, False) for c in IMM_COUNTS] + [(c, True) for c in CL_COUNTS]
    if memory:
        counts = counts[::3]
    for j, (count, dyn) in enumerate(counts):
        o = 16 * j
        val, cf = rng.getrandbits(64), j & 1
        dst = f"{PTR[n]} ptr [rdi + {o}]" if memory else REG[n]
        src = "cl" if dyn else str(count)
        lines += [f"mov rax, 0x{val:x}"]
        if memory:
            lines += [f"mov [rdi + {o}], rax"]
        if dyn:
            lines += [f"mov cl, {count}"]
        lines += ["stc" if cf else "clc", f"{op} {dst}, {src}", f"setb byte ptr [rdi + {o + 8}]"]
        v, cf2, of = rc_ref(op, n, val, cf, count)
        if n == 64 or memory:
            full = v
        elif n == 32:
            full = v  # a 32-bit register is written, upper half cleared, even when the count is 0
        else:
            full = (val & ~((1 << n) - 1)) | v
        if memory:
            want[o] = struct.pack("<Q", (val & ~((1 << n) - 1)) | v if n < 64 else v)
        else:
            lines += [f"mov [rdi + {o}], rax"]
            want[o] = struct.pack("<Q", full)
        want[o + 8] = bytes([cf2])
        if of is not None:
            lines += [f"seto byte ptr [rdi + {o + 9}]"]
            want[o + 9] = bytes([of])
    return Case(f"{op} {n}{' mem' if memory else ''}", "\n".join(lines), mem=bytes(MEM), want={"mem": want})


class RotateThroughCarryTests(SemanticsTest, unittest.TestCase):
    CASES = [rc_case(op, n, mem) for op in ("rcl", "rcr") for n in (8, 16, 32, 64) for mem in (False, True)] + [
        Case("rcr after cmp", "mov eax, 1\ncmp eax, 2\nmov edx, 0x10\nrcr edx, 1\nsetb cl",
             r={"rcx": 0, "rdx": 0xFFFFFFFF00000000}, want={"rdx": 0x80000008, "rcx": 0}),
        Case("rcl after test", "test eax, eax\nmov edx, 0x80000000\nrcl edx, 1\nsetb cl\njb 1f\nmov ebx, 3\n1:",
             r={"rcx": 0, "rbx": 0}, want={"rdx": 0, "rcx": 1, "rbx": 0}),
    ]


# ---- LAHF / SAHF ----
def sub_flags(a, b, n=64):
    m = (1 << n) - 1
    r = (a - b) & m
    cf, zf, sf = int((a & m) < (b & m)), int(r == 0), r >> (n - 1)
    pf = int(bin(r & 0xFF).count("1") % 2 == 0)
    return sf << 7 | zf << 6 | pf << 2 | 2 | cf


LAHF_PAIRS = [(1, 2), (2, 2), (2, 1), (0x80, 1), (0, 1), (5, 0x8000000000000000), (0xFF, 0xFC)]


class LahfSahfTests(SemanticsTest, unittest.TestCase):
    CASES = [
        # AF is not kept by the lifter: mask it out (bit 4).
        Case("lahf after cmp", "\n".join(f"mov rcx, {a}\nmov rdx, {b}\ncmp rcx, rdx\nlahf\nand ah, 0xef\n"
                                         f"mov [rdi + {8 * j}], rax" for j, (a, b) in enumerate(LAHF_PAIRS)),
             r={"rax": 0x1122334455667788},
             want={"mem": {8 * j: struct.pack("<Q", 0x1122334455660088 | sub_flags(a, b) << 8)
                           for j, (a, b) in enumerate(LAHF_PAIRS)}}),
        Case("lahf after logic and ucomisd", "xor ecx, ecx\nlahf\nand ah, 0xef\nmov ebx, eax\nucomisd xmm0, xmm1\nlahf\n"
             "and ah, 0xef\nmov edx, eax\nucomisd xmm1, xmm2\nlahf\nand ah, 0xef",
             r={"rax": 0}, x={0: (NAN, 0), 1: (d64(1.0), 0), 2: (d64(2.0), 0)},
             want={"rbx": 0x4600, "rdx": 0x4700, "rax": 0x0300}),
        Case("sahf replaces fused flags", "cmp eax, eax\nmov ah, 0\nsahf\nsete cl\nsetb dl\nsets bl\nsetp r8b\n"
             "mov ah, 0xd5\nsahf\nsete r9b\nsetb r10b\nsets r11b\nsetp r12b\nmov r13d, 1\nadc r13d, 0",
             r={"rcx": 0, "rdx": 0, "rbx": 0, "r8": 0, "r9": 0, "r10": 0, "r11": 0, "r12": 0},
             want={"rcx": 0, "rdx": 0, "rbx": 0, "r8": 0, "r9": 1, "r10": 1, "r11": 1, "r12": 1, "r13": 2}),
        Case("sahf after xor", "xor eax, eax\nmov ah, 1\nsahf\nsetb cl\njae 1f\nmov esi, 4\n1:\nmov ah, 0x40\nsahf\n"
             "setne dl", r={"rcx": 0, "rdx": 0, "rsi": 0}, want={"rcx": 1, "rsi": 4, "rdx": 0}),
        Case("sahf keeps of", "mov eax, 0x7fffffff\nadd eax, 1\nmov ah, 0\nsahf\nseto cl\nsetl dl",
             r={"rcx": 0, "rdx": 0}, want={"rcx": 1, "rdx": 1}),
    ]


# ---- the lifter's address formatting ----
class AddressTests(SemanticsTest, unittest.TestCase):
    CASES = [
        Case("lea below the image base", "lea rax, [rip - 0x2000]", want={"rax": BASE + 0x1000 + 7 - 0x2000},
             native=False),  # natively the code is elsewhere
        Case("negative displacement", "mov rax, 0x1000\nlea rax, [rax - 0x10]", want={"rax": 0xFF0}),
    ]

    def test_va_below_the_image_base_is_negative_offset(self):
        L = sem.Lifter(FakeProgram([]), cfg.Function(BASE), {})
        self.assertEqual(L.va(BASE + 0x20), "(IMG + 0x20ull)")
        self.assertEqual(L.va(BASE - 0x10), "(IMG - 0x10ull)")
        self.assertNotIn("0x-", L.va(BASE - 0x123456))

    def test_hx_masks_to_64_bits(self):
        self.assertEqual(sem.hx(-1), "0xffffffffffffffffull")
        self.assertEqual(sem.hx(-0x10), "0xfffffffffffffff0ull")
        self.assertEqual(sem.hx(0x1234), "0x1234ull")


# ---- registers across calls ----
# test rcx,rcx; je L; call callee; ret; L: xor eax,eax; ret -- the caller writes eax on one path only and never reads
# it, so the value the callee returns in rax has to survive SYNC_IN/SYNC_OUT around the call and the ret.
CALLER, CALLEE = BASE + 0x1000, BASE + 0x2000


def _call_pair():
    rel = CALLEE - (CALLER + 0xA)
    caller = bytes([0x48, 0x85, 0xC9, 0x74, 0x06, 0xE8]) + struct.pack("<i", rel) + bytes([0xC3, 0x31, 0xC0, 0xC3])
    callee = bytes([0xB8, 0x20, 0x00, 0x00, 0x00, 0xC3])  # mov eax, 32; ret
    prog = FakeProgram([CALLER, CALLEE])
    index_of = {CALLER: 0, CALLEE: 1}
    return [sem.Lifter(prog, function(code, va), index_of) for code, va in ((caller, CALLER), (callee, CALLEE))]


class CallTests(unittest.TestCase):
    def test_sync_in_reloads_every_register_that_is_stored(self):
        caller, _ = _call_pair()
        text = caller.emit()
        reloaded = set(re.findall(r"\b(\w+) = c->r\[\d+\]", re.search(r"#define SYNC_IN\(\) (.*)", text).group(1)))
        stored = set(re.findall(r"c->r\[\d+\] = (\w+)", text))
        self.assertIn("rax", stored)
        self.assertLessEqual(stored, reloaded)

    def test_result_of_the_call_is_returned(self):
        if platform.machine() != "arm64" or not shutil.which("clang"):
            self.skipTest("needs an Apple Silicon Mac with clang")
        work = Path(tempfile.mkdtemp())
        try:
            caller, callee = _call_pair()
            src = (STUBS + callee.emit() + caller.emit() +
                   """
static uint8_t stack[1 << 16] __attribute__((aligned(16)));
int main(void) {
    static cpu_t c;
    uint64_t sp = (uint64_t)(uintptr_t)(stack + sizeof stack - 4096);
    c.r[0] = 0x1234; c.r[1] = 1; c.r[4] = sp;
    W64(sp, 0xdeadull);
    F_%x(&c);
    printf("%%llx %%llx\\n", (unsigned long long)c.r[0], (unsigned long long)c.rip);
    return 0;
}
""" % CALLER)
            (work / "call.c").write_text("#include <stdio.h>\n#include <stdlib.h>\n" + src)
            p = subprocess.run(["clang", *LIFTED_FLAGS, "-I", str(HERE / "rt"), str(work / "call.c"), "-o",
                                str(work / "call")], capture_output=True, text=True)
            self.assertEqual(p.returncode, 0, p.stderr[-4000:])
            p = subprocess.run([str(work / "call")], capture_output=True, text=True, timeout=60)
            self.assertEqual(p.stdout.split(), ["20", "dead"], p.stdout + p.stderr)
        finally:
            shutil.rmtree(work, ignore_errors=True)


# ---- registers across calls, jumps and loops ----
# Programs of several functions calling each other, with the registers they change chosen at random: every register has
# to arrive in the function called, and back in the caller, as on x86 (which registers the C stores and loads around a
# call is worked out from what was changed on the ways there).
class Program:
    """Functions made of random blocks. Each block changes a few registers, then calls or jumps to a later function, or
    jumps within this one: on (sometimes depending on a register) or, a few times, back."""
    FUNCTIONS = 5
    PLAIN = [r for r in GPR if r not in ("rsp", "rdi", "rbp")]  # rdi: the buffer, rbp: counts the jumps back

    def __init__(self, seed):
        rng = random.Random(seed)
        self.asm = [self.function(rng, k) for k in range(self.FUNCTIONS)]

    def change(self, rng):
        a, b = rng.choice(self.PLAIN), rng.choice(self.PLAIN)
        x, y = rng.randrange(16), rng.randrange(16)
        return rng.choice([
            f"mov {a}, {rng.getrandbits(31)}", f"lea {a}, [{a} + {b} * 2 + {rng.getrandbits(12)}]", f"xor {a}, {b}",
            f"imul {a}, {b}, {rng.getrandbits(10) | 1}", f"mov {sub(a, 32)}, {sub(b, 32)}",
            f"mov {sub(a, 8)}, {sub(b, 8)}", f"xchg {a}, {b}", f"push {a}\n pop {b}",
            f"mov [rdi + {8 * rng.randrange(32)}], {a}", f"mov {a}, [rdi + {8 * rng.randrange(32)}]",
            f"movq xmm{x}, {a}", f"movq {a}, xmm{x}", f"paddq xmm{x}, xmm{y}", f"movaps xmm{x}, xmm{y}",
            f"movups [rdi + {16 * rng.randrange(16)}], xmm{x}"])

    def function(self, rng, k):
        def later(opcode):  # call or jump to a later function
            to = rng.randrange(k + 1, self.FUNCTIONS) - k
            return f" .byte {opcode}\n .long {to * FUNCTION_STEP} - (. - start) - 4"
        last, blocks = k + 1 == self.FUNCTIONS, rng.randrange(3, 9)
        out = ["start:", " push rbp", f" mov ebp, {rng.randrange(2, 5)}"]
        for i in range(blocks):
            out.append(f"b{i}:")
            out += [" " + self.change(rng) for _ in range(rng.randrange(5))]
            way, ahead = rng.random(), rng.randrange(i + 1, blocks + 1)
            depends = f" test {sub(rng.choice(self.PLAIN), 8)}, {1 << rng.randrange(3)}"
            if way < 0.5 and not last:
                out.append(later("0xe8"))
            elif way < 0.6 and not last:  # jnz; if not taken, no more jumps back
                out += [" pop rbp", depends, later("0x0f, 0x85"), " push rbp", " xor ebp, ebp"]
            elif way < 0.75:
                out += [depends, f" jnz b{ahead}"]
            elif way < 0.8:
                out.append(f" jmp b{ahead}")
            elif i and way < 0.95:
                out += [" dec ebp", f" jg b{rng.randrange(i)}"]
        out += [f"b{blocks}:", " pop rbp"]
        if not last and rng.random() < 0.3:
            out.append(later("0xe9"))
        return "\n".join(out)


def sub(reg, bits):
    """The low 32 or 8 bits of a 64-bit register."""
    if reg[1:].isdigit():
        return reg + {32: "d", 8: "b"}[bits]
    return "e" + reg[1:] if bits == 32 else {"rax": "al", "rbx": "bl", "rcx": "cl", "rdx": "dl", "rsi": "sil"}[reg]


class RegistersAcrossCallsTests(SemanticsTest, unittest.TestCase):
    PROGRAMS = [Program(seed) for seed in range(60)]
    CASES = [Case(f"program {i}", program.asm, mem=bytes(range(256)))
             for i, program in enumerate(PROGRAMS)]


# ---- functions that run on their own ----
class LeafTests(unittest.TestCase):
    """Which exports pehost may run without a thread of the DLL's and with little stack (sem.leaf_stack)."""
    BARRIER = "mov [rcx], rdx\n mov rax, rcx\n shr rax, 12\n mov byte ptr [r8 + rax], 1"

    def stack(self, *asm, catches=()):
        """leaf_stack of the first of these functions."""
        if not shutil.which("clang"):
            self.skipTest("needs clang")
        work = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, work, ignore_errors=True)
        entries = [BASE + FUNCTION_STEP * (i + 1) for i in range(len(asm))]
        prog = FakeProgram(entries)
        prog.catches = lambda va: va in [entries[i] for i in catches]
        prog.functions = {}
        for va, text in zip(entries, asm):
            fn = prog.functions[va] = function(assemble(text, work), va)
            for ins in fn.insns.values():
                if ins.flow_control == FlowControl.INDIRECT_BRANCH:
                    fn.unresolved.append(ins.ip)
                elif ins.op_count and ins.op0_kind == OpKind.NEAR_BRANCH64 and ins.near_branch_target not in fn.insns:
                    to = fn.calls if ins.flow_control == FlowControl.CALL else fn.tail_targets
                    to.add(ins.near_branch_target)
        index_of = {va: i for i, va in enumerate(entries)}
        whole = set()
        for va in entries:
            lifter = sem.Lifter(prog, prog.functions[va], index_of)
            lifter.emit()
            if not lifter.fallbacks:
                whole.add(va)
        return sem.leaf_stack(prog, entries[0], whole)

    @staticmethod
    def far(opcode, functions=1):
        """A jump or call at the start of a function, to the one that many functions on."""
        return f".byte {opcode}\n .long {FUNCTION_STEP * functions} - 5"

    def test_functions_that_run_on_their_own(self):
        self.assertEqual(self.stack(self.BARRIER), 0)
        self.assertEqual(self.stack("push rbx\n sub rsp, 0x20\n mov [rsp + 0x30], rcx\n mov rbx, rdx\n"
                                    "mov rax, rbx\n add rsp, 0x20\n pop rbx"), 0x28)
        self.assertEqual(self.stack("push rbx\n push rdi\n pop rdi\n pop rbx\n" + ".p2align 4"), 16)
        self.assertEqual(self.stack(f"sub rsp, {sem.LEAF_STACK}\n add rsp, {sem.LEAF_STACK}"), sem.LEAF_STACK)

    def test_what_a_function_jumps_to_counts_too(self):
        self.assertEqual(self.stack(self.far("0xe9"), "push rbx\n pop rbx"), 8)
        self.assertEqual(self.stack(self.far("0xe9"), self.far("0xe9"), self.BARRIER), 0)
        self.assertIsNone(self.stack(self.far("0xe9"), self.far("0xe8"), self.BARRIER))
        self.assertIsNone(self.stack(self.far("0xe9"), self.far("0xe9", -1)))  # in circles
        self.assertIsNone(self.stack(self.far("0xe9", 5)))  # not a function of the DLL

    def test_functions_that_need_more(self):
        for asm in (self.far("0xe8"),                              # calls
                    "call qword ptr [rcx]", "jmp rax",
                    "mov rax, gs:[0x30]",                          # its thread
                    "cpuid", "ud2", "int3",
                    "mov rsp, rcx", "lea rsp, [rsp - 8]", "sub rsp, rax", "xchg rax, rsp",
                    f"sub rsp, {sem.LEAF_STACK}\n push rax"):     # too much stack
            with self.subTest(asm=asm):
                self.assertIsNone(self.stack(asm, self.BARRIER))
        self.assertIsNone(self.stack(self.BARRIER, catches=[0]))


# ---- writing the C in several processes (lift.py) ----
class PiecesTests(unittest.TestCase):
    def test_pieces_hold_every_function_once_and_in_order(self):
        rng = random.Random(5)
        for functions, count in ((1000, 48), (48, 48), (5, 48), (1, 48), (0, 48)):
            entries = list(range(functions))
            funcs = {va: types.SimpleNamespace(insns=range(rng.choice([1, 5, 40, 3000]))) for va in entries}
            pieces = lift.pieces_of(entries, funcs, count)
            self.assertEqual([va for piece in pieces for va in piece], entries)
            self.assertTrue(all(pieces))
            self.assertLessEqual(len(pieces), count + 1)

    def test_results_come_back_in_order(self):
        pids = lift.in_children(lambda i: (i, os.getpid(), "x" * 100_000 * i), 9, 4)
        self.assertEqual([i for i, _, _ in pids], list(range(9)))
        self.assertEqual([len(text) for _, _, text in pids], [100_000 * i for i in range(9)])
        self.assertEqual(len({pid for _, pid, _ in pids} - {os.getpid()}), 9)

    def test_a_failing_part_stops_the_translation(self):
        def work(i):
            if i == 3:
                os.dup2(os.open(os.devnull, os.O_WRONLY), 2)  # its traceback isn't this test's
                raise ValueError("no")
        with self.assertRaisesRegex(SystemExit, "part 4 of 8 failed"):
            lift.in_children(work, 8, 3)
        with self.assertRaises(ChildProcessError):  # no child is left behind
            os.wait()


if __name__ == "__main__":
    unittest.main()
