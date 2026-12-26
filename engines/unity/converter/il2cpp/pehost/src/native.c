// Native runtime for lifted code (arm64, Route 2A M2): the DLL's machine code never runs, only its lifted C.
//
// Each thread has a ph_native with the guest registers (pointer at TEB_CPU in its TEB) and a guest stack
// (k32_thread.c). Lifted functions call each other directly; everything else goes through dispatch(): another lifted
// function, a stand-in's bridge (bridges/*.inc) or a Mac function (foreign.c), an import trap, or a report and exit
// (there is no machine code to fall back to). pehost calls DLL code with GCALL -> ph_guest_call. Exceptions: native_eh.c.
#include "pehost.h"

#if PH_NATIVE
#include <dlfcn.h>
#include <mach-o/getsect.h>
#include <mach-o/ldsyms.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/ucontext.h>
#include <unistd.h>

#define TEB_CPU 0x1f00  // ph_native pointer, in TEB space the real TEB does not use
#define GUEST_RETURN PH_GUEST_RETURN

extern const char __dso_handle;
extern const uint32_t lift_nfuncs;
extern const uint32_t lift_entry_rva[];
extern const lift_fn lift_entry_fn[];
uint64_t lift_image_base;

extern bool ph_stack_of(uint64_t addr, uint64_t *low, uint64_t *high);
extern bool ph_thread_is_foreign(ph_thread *t);  // k32_thread.c
extern void ph_thread_native_stack(ph_thread *t, uint64_t *lo, uint64_t *hi);

// Guest calls in progress on a thread, for the exception unwinder: the sentinel return address on the guest stack
// stands for pehost frames, and the record says which guest frame lies beyond them (the DLL code that called the
// stand-in that made this call), or that none does (pehost's own top-level call).
#define CTX_SIZE 0x4d0
#define MAX_GUEST_CALLS 64
typedef struct ph_guest_call {
    uint64_t slot;  // where the sentinel return address is
    bool top;
    // The DLL code that called the stand-in: its registers, which ph_guest_call_ex keeps while the call runs, and where
    // its return address is. ctx is made from them when an exception asks (r is NULL then, or if ctx was given): only
    // few calls see one, and making it each time took longer than most of the functions called.
    const uint64_t *r;
    const xmm_t *x;
    uint64_t rsp;
    uint32_t mxcsr;
    _Alignas(16) uint8_t ctx[CTX_SIZE];
} guest_call;

// ---- per-thread state ----------------------------------------------------------------------------------------------
void lift_thread_attach(ph_teb *teb) {
    ph_native *t = calloc(1, sizeof *t);
    uint64_t stack_hi;
    ph_thread_native_stack(teb->thread, &t->stack_lo, &stack_hi);
    t->foreign = ph_thread_is_foreign(teb->thread);
    t->calls = calloc(MAX_GUEST_CALLS, sizeof *t->calls);
    cpu_t *c = &t->cpu;
    uint64_t top;
    memcpy(&top, teb->raw + 0x08, 8);  // TEB StackBase: the top of this thread's guest stack
    c->r[4] = (top - 0x100) & ~15ull;
    c->teb = (uint64_t)teb->raw;
    c->rflags = 0x202;
    c->mxcsr = 0x1f80;
    memcpy(teb->raw + TEB_CPU, &t, sizeof t);
}

ph_native *ph_native_self(void) {
    ph_teb *teb = ph_current_teb();
    ph_native *t = NULL;
    if (teb) memcpy(&t, teb->raw + TEB_CPU, sizeof t);
    return t;
}

cpu_t *ph_cpu_self(void) { return (cpu_t *)ph_native_self(); }

void ph_native_free(ph_native *t) {
    if (!t) return;
    free(t->calls);
    free(t);
}

// ---- describing guest and host addresses ---------------------------------------------------------------------------
// A host pc: "F_18012abcd+0x40 = il2cpp::vm::Foo+0x0 (rva ...)" inside a lifted function, else the Mac symbol.
static const char *host_symbol(uint64_t pc, char *buf, size_t len) {
    Dl_info info;
    if (!dladdr((void *)pc, &info) || !info.dli_sname) {
        snprintf(buf, len, "0x%llx", (unsigned long long)pc);
        return buf;
    }
    uint64_t off = pc - (uint64_t)info.dli_saddr;
    unsigned long long va;
    if (sscanf(info.dli_sname, "F_%llx", &va) == 1) {
        char g[384];
        snprintf(buf, len, "%s+0x%llx = %s", info.dli_sname, (unsigned long long)off,
                 ph_symbolize(lift_image_base + (va - ph_game.preferred), g, sizeof g));
    } else {
        snprintf(buf, len, "%s+0x%llx", info.dli_sname, (unsigned long long)off);
    }
    return buf;
}

// The lifted functions active on this thread (host frame-pointer chain), innermost first.
static void host_frames(uint64_t pc, uint64_t lr, uint64_t fp) {
    char buf[512];
    fprintf(stderr, "  host frames (lifted functions are guest frames):\n");
    fprintf(stderr, "    pc %s\n", host_symbol(pc, buf, sizeof buf));
    if (lr) fprintf(stderr, "    lr %s\n", host_symbol(lr, buf, sizeof buf));
    uint64_t lo, hi;
    bool known = ph_stack_of(fp, &lo, &hi);
    for (int n = 0; n < 64 && fp && !(fp & 7); n++) {
        if (known && (fp < lo || fp >= hi)) break;
        uint64_t next = ((uint64_t *)fp)[0], ret = ((uint64_t *)fp)[1];
        if (!ret) break;
        fprintf(stderr, "    #%-2d %s\n", n, host_symbol(ret, buf, sizeof buf));
        if (next <= fp) break;
        fp = next;
    }
}

static void guest_registers(const cpu_t *c) {
    if (!c) return;
    const uint64_t *r = c->r;
    fprintf(stderr,
            "  guest registers (as last synced):\n"
            "    rax %016llx rcx %016llx rdx %016llx rbx %016llx\n    rsp %016llx rbp %016llx rsi %016llx rdi %016llx\n"
            "    r8  %016llx r9  %016llx r10 %016llx r11 %016llx\n    r12 %016llx r13 %016llx r14 %016llx r15 %016llx\n",
            r[0], r[1], r[2], r[3], r[4], r[5], r[6], r[7], r[8], r[9], r[10], r[11], r[12], r[13], r[14], r[15]);
}

void ph_native_backtrace(cpu_t *c) {
    host_frames((uint64_t)__builtin_return_address(0), 0, (uint64_t)__builtin_frame_address(0));
    guest_registers(c);
    if (c) ph_print_backtrace(c->rip, c->r[4], c->r[5]);
}

void ph_native_crash_report(void *uctx) {
    ucontext_t *uc = uctx;
    _STRUCT_ARM_THREAD_STATE64 *ss = &uc->uc_mcontext->__ss;
    char buf[512];
    fprintf(stderr, "  host pc %s\n", host_symbol(ss->__pc, buf, sizeof buf));
    fprintf(stderr, "  x0 %016llx x1 %016llx x2 %016llx x3 %016llx sp %016llx\n", ss->__x[0], ss->__x[1], ss->__x[2],
            ss->__x[3], ss->__sp);
    host_frames(ss->__pc, ss->__lr, ss->__fp);
    cpu_t *c = ph_cpu_self();
    guest_registers(c);
    if (c) ph_print_backtrace(c->rip, c->r[4], c->r[5]);
}

_Noreturn void ph_native_stop(cpu_t *c, const char *fmt, ...) __attribute__((format(printf, 2, 3)));
#define stop ph_native_stop
_Noreturn void ph_native_stop(cpu_t *c, const char *fmt, ...) {
    va_list ap;
    va_start(ap, fmt);
    fprintf(stderr, "[pehost] STOP: ");
    vfprintf(stderr, fmt, ap);
    fputc('\n', stderr);
    va_end(ap);
    ph_native_backtrace(c);
    fflush(stderr);
    _exit(71);
}

// ---- bridges (stand-ins the DLL calls) ------------------------------------------------------------------------------
// Every registered function export (code in __TEXT,__text; data exports are elsewhere) is a bridge. Returns how many.
static size_t bridges_init(void) {
    unsigned long size = 0, tsize = 0;
    const struct mach_header_64 *self = (const struct mach_header_64 *)&__dso_handle;  // this program or library
    const ph_export *e = (const ph_export *)getsectiondata(self, "__DATA", "ph_exports", &size);
    uint64_t text = (uint64_t)getsectiondata(self, "__TEXT", "__text", &tsize);
    size_t n = 0;
    for (size_t i = 0; i < size / sizeof *e; i++)
        if ((uint64_t)e[i].addr >= text && (uint64_t)e[i].addr < text + tsize)
            ph_foreign_standin((uint64_t)e[i].addr, e[i].name ? e[i].name : "#ordinal"), n++;
    return n;
}

// ---- dispatch ------------------------------------------------------------------------------------------------------
// page_first[p]: the first lifted function at or after the image's p-th 256 bytes, so finding one looks at a few, not
// at 18 of 185,000 spread over the table: every virtual call, interface call and delegate of the scripts comes here.
static uint32_t *page_first;

static void find_init(void) {
    uint32_t pages = (uint32_t)(ph_game.size >> 8) + 1, k = 0;
    page_first = malloc(pages * sizeof *page_first);
    for (uint32_t p = 0; p < pages; p++) {
        while (k < lift_nfuncs && lift_entry_rva[k] >> 8 < p) k++;
        page_first[p] = k;
    }
}

static int64_t find(uint64_t va) {
    uint64_t rva = va - lift_image_base;
    if (rva >= ph_game.size) return -1;
    for (uint32_t k = page_first[rva >> 8]; k < lift_nfuncs && lift_entry_rva[k] <= rva; k++)
        if (lift_entry_rva[k] == rva) return k;
    return -1;
}

lift_fn ph_lifted_at(uint64_t va) {
    int64_t k = find(va);
    return k < 0 ? NULL : lift_entry_fn[k];
}

__attribute__((noinline, cold)) _Noreturn static void nothing_there(cpu_t *c, uint64_t target) {
    char buf[256];
    stop(c, "call to %s: %s", ph_symbolize(target, buf, sizeof buf),
         ph_in_image(&ph_game, target) ? "DLL code the lifter did not find as a function" : "not code pehost knows");
}

// Run the code at target with the guest state in c, as a call whose return address is already on the guest stack.
static inline void dispatch(cpu_t *c, uint64_t target) {
    int64_t k = find(target);
    if (k >= 0) lift_entry_fn[k](c);
    else if (!ph_foreign_call(c, target)) nothing_there(c, target);
}

void ph_dispatch(cpu_t *c, uint64_t target) { dispatch(c, target); }
void lift_call(cpu_t *c, uint64_t target) { dispatch(c, target); }
void lift_call_native(cpu_t *c, uint64_t target) { dispatch(c, target); }  // every function is lifted here
void lift_tail(cpu_t *c, uint64_t target) { dispatch(c, target); }        // our return address is already on top

_Noreturn void lift_jump_native(cpu_t *c, uint64_t target) {
    char buf[256];
    const uint8_t *p = (const uint8_t *)target;
    if (ph_in_image(&ph_game, target) && p[0] == 0xcd && p[1] == 0x29)
        stop(c, "__fastfail(%llu) at %s (Windows fail-fast)", (unsigned long long)c->r[1],
             ph_symbolize(target, buf, sizeof buf));
    if (ph_in_image(&ph_game, target) && p[0] == 0xcc) stop(c, "int3 at %s", ph_symbolize(target, buf, sizeof buf));
    stop(c, "lifted code cannot continue at %s (an instruction without semantics, or a jump into a function)",
         ph_symbolize(target, buf, sizeof buf));
}

// After an exception: continue at c->rip (a continuation the lifter made an entry) with the restored registers, from
// the lifted function whose resume point the unwinder chose; the continuation's ret ends that function's call.
void lift_eh_continue(cpu_t *c) {
    if (find(c->rip) < 0) {
        char buf[256];
        stop(c, "resume after an exception at %s: not a lifted entry (exception metadata the lifter did not read)",
             ph_symbolize(c->rip, buf, sizeof buf));
    }
    dispatch(c, c->rip);
}

static void ctx_from_cpu(uint8_t *ctx, const uint64_t *r, const xmm_t *x, uint32_t mxcsr) {
    memset(ctx, 0, CTX_SIZE);
    W32(ctx + 0x30, 0x10000f);
    W32(ctx + 0x34, mxcsr);
    W16(ctx + 0x38, 0x33);
    W16(ctx + 0x42, 0x2b);
    W32(ctx + 0x44, 0x202);
    memcpy(ctx + 0x78, r, 16 * 8);
    W32(ctx + 0x100 + 0x18, mxcsr);
    memcpy(ctx + 0x1a0, x, 16 * 16);
}

// The context of the guest frame beyond the pehost frames whose sentinel is at slot; NULL at a top-level call.
const uint8_t *ph_guest_frame_beyond(uint64_t slot) {
    ph_native *t = ph_native_self();
    int i = t->ncalls - 1;
    while (i >= 0 && t->calls[i].slot != slot) i--;
    if (i < 0 || t->calls[i].top) return NULL;
    guest_call *g = &t->calls[i];
    if (g->r) {  // as if the stand-in had returned
        ctx_from_cpu(g->ctx, g->r, g->x, g->mxcsr);
        W64(g->ctx + 0xf8, R64(g->rsp));
        W64(g->ctx + 0x78 + 8 * 4, g->rsp + 8);
        g->r = NULL;
    }
    return g->ctx;
}

// An exception resumes at guest rsp: the guest calls below it are gone.
void ph_drop_guest_calls_below(uint64_t rsp) {
    ph_native *t = ph_native_self();
    while (t->ncalls && t->calls[t->ncalls - 1].slot < rsp) t->ncalls--;
}

__attribute__((noinline, cold)) _Noreturn static void bad_return(cpu_t *c, uint64_t fn, uint64_t rsp) {
    char buf[256];
    stop(c, "GCALL(%s) returned to 0x%llx with rsp 0x%llx (expected 0x%llx)", ph_symbolize(fn, buf, sizeof buf),
         (unsigned long long)c->rip, (unsigned long long)c->r[4], (unsigned long long)rsp);
}

// pehost calling DLL code: arguments in rcx/rdx/r8/r9 and above the home space, a return address that ends the call.
uint64_t ph_guest_call_ex(ph_native *t, lift_fn code, uint64_t fn, int nargs, const uint64_t *args,
                          const uint8_t *beyond, uint64_t caller_rsp) {
    cpu_t *c = &t->cpu;
    uint64_t saved_r[16], saved_rip = c->rip;
    xmm_t saved_x[16];
    memcpy(saved_r, c->r, sizeof saved_r);
    memcpy(saved_x, c->x, sizeof saved_x);
    if (t->ncalls == MAX_GUEST_CALLS) stop(c, "guest calls nested too deeply");
    guest_call *g = &t->calls[t->ncalls];
    g->top = !beyond && !c->bridge_depth;
    g->r = beyond ? NULL : saved_r, g->x = saved_x, g->mxcsr = c->mxcsr;
    g->rsp = caller_rsp ? caller_rsp : saved_r[4];
    if (beyond) memcpy(g->ctx, beyond, CTX_SIZE);
    uint64_t rsp = (c->r[4] - 8 * (uint64_t)(nargs > 4 ? nargs : 4)) & ~15ull;
    for (int i = 4; i < nargs; i++) W64(rsp + 8 * (uint64_t)i, args[i]);
    static const int regs[4] = {1, 2, 8, 9};
    for (int i = 0; i < nargs && i < 4; i++) c->r[regs[i]] = args[i];
    rsp -= 8;
    W64(rsp, GUEST_RETURN);
    c->r[4] = rsp;
    g->slot = rsp;
    t->ncalls++;
    if (code) code(c);
    else dispatch(c, fn);
    t->ncalls--;
    if (c->rip != GUEST_RETURN || c->r[4] != rsp + 8) bad_return(c, fn, rsp + 8);
    uint64_t ret = c->r[0];
    memcpy(c->r, saved_r, sizeof saved_r);
    memcpy(c->x, saved_x, sizeof saved_x);
    c->rip = saved_rip;
    return ret;
}

uint64_t ph_guest_call(uint64_t fn, int nargs, const uint64_t *args) {
    ph_native *t = ph_native_self();
    if (!t) ph_fatal("GCALL(0x%llx) on a thread without guest state", (unsigned long long)fn);
    return ph_guest_call_ex(t, NULL, fn, nargs, args, NULL, 0);
}

// ---- CPUID: what the lifted code supports (SSE2/SSE3, POPCNT, CMPXCHG16B; no AVX, no x87 transcendental use) ------
void ph_cpuid(uint32_t leaf, uint32_t sub, uint32_t out[4]) {  // eax ebx ecx edx
    (void)sub;
    static const char brand[48] = "pehost lifted x86-64 on Apple arm64";
    memset(out, 0, 16);
    switch (leaf) {
    case 0: out[0] = 1, out[1] = 0x756e6547, out[3] = 0x49656e69, out[2] = 0x6c65746e; break;  // "GenuineIntel"
    case 1:
        out[0] = 0x000906ea;                                          // family 6
        out[1] = 0x00010800;                                          // CLFLUSH 64 bytes, 1 logical processor
        out[2] = 1u << 0 | 1u << 13 | 1u << 23;                       // SSE3, CMPXCHG16B, POPCNT
        out[3] = 1u << 0 | 1u << 4 | 1u << 8 | 1u << 15 | 1u << 19 |  // FPU TSC CX8 CMOV CLFSH
                 1u << 23 | 1u << 24 | 1u << 25 | 1u << 26;           // MMX FXSR SSE SSE2
        break;
    case 0x80000000: out[0] = 0x80000004; break;
    case 0x80000001: out[2] = 1u << 0, out[3] = 1u << 11 | 1u << 20 | 1u << 29; break;  // LAHF; SYSCALL NX LM
    case 0x80000002: case 0x80000003: case 0x80000004: memcpy(out, brand + 16 * (leaf - 0x80000002), 16); break;
    default: break;
    }
}

uint64_t lift_cpuid(cpu_t *c, uint32_t leaf, uint32_t sub) {
    uint32_t r[4];
    ph_cpuid(leaf, sub, r);
    c->r[1] = r[2];
    c->r[2] = r[3];
    return r[0] | (uint64_t)r[1] << 32;
}

// ---- stand-ins that work on the guest state ------------------------------------------------------------------------
// RtlCaptureContext(CONTEXT *): the caller's registers; Rip = return address, Rsp = the caller's rsp after the return.
static void raw_RtlCaptureContext(cpu_t *c) {
    uint8_t *ctx = (uint8_t *)c->r[1];
    uint64_t ret = R64(c->r[4]), rsp = c->r[4] + 8;
    memset(ctx + 0x30, 0, 0x4d0 - 0x30);
    W32(ctx + 0x30, 0x10000f);
    W32(ctx + 0x34, c->mxcsr);
    W16(ctx + 0x38, 0x33);
    W16(ctx + 0x42, 0x2b);
    W32(ctx + 0x44, 0x202);
    for (int i = 0; i < 16; i++) W64(ctx + 0x78 + 8 * i, c->r[i]);
    W64(ctx + 0x78 + 8 * 4, rsp);
    W64(ctx + 0xf8, ret);
    W32(ctx + 0x100 + 0x18, c->mxcsr);  // FltSave.MxCsr
    memcpy(ctx + 0x1a0, c->x, sizeof c->x);
    ph_gret(c);
}
PH_REGISTER_RAW("KERNEL32.dll", "RtlCaptureContext", raw_RtlCaptureContext)


// ---- start ---------------------------------------------------------------------------------------------------------
void lift_init(void) {
    if (!lift_nfuncs) ph_fatal("no lifted code linked in (lift/lift.py writes it)");
    lift_image_base = (uint64_t)ph_game.base;
    find_init();
    size_t bridges = bridges_init();
    ph_log("lift: %u lifted functions, %zu stand-in bridges, image at %p", lift_nfuncs, bridges, (void *)ph_game.base);
}

void lift_report(void) {}  // the bench's count of the lifted functions that ran (lift_host.c)
#endif  // PH_NATIVE
