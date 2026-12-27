// arm64 GameAssembly.dylib (Route 2A M3b): the Mac UnityPlayer loads this library in place of the Mac build's
// GameAssembly.dylib and calls its il2cpp_* exports (gen/api_exports.c, written by tools/gen_api.py). Each export runs
// the Windows GameAssembly.dll's export of the same name as lifted code; the DLL's machine code never runs.
//
// The DLL is GameAssembly.dll next to this library (PEHOST_DLL overrides). It is mapped, bound and started (DllMain)
// on the first il2cpp_* call, on the player's thread that makes it.
//
// Threads. Every player thread that calls in is adopted on its first call: a TEB, a cpu_t, a thread record the
// collector can suspend. Its guest stack is carved from its own native stack: at the outermost call the guest stack
// takes the next 2 MB (at most half of what is left) below the player's frames, and the lifted code's host frames run
// below that (ph_run_below); a call back into the DLL from Mac code the DLL called carves another one below those
// frames (with_guest_stack). The thread's stack is one range again, as on Windows: the collector scanning a suspended
// thread from its host sp, or the running one from its guest rsp, to the native stack top covers the lifted frames,
// the guest frames and the player's own frames, where the player may hold managed objects.
//
// Exports that run on their own (lift_leaf_rva: they call nothing and read nothing of their thread) need none of that:
// they get registers and a little stack in the frame that calls them (run_leaf). Nearly every Unity call a script makes
// comes back for one (the player stores each object it was passed with il2cpp_gc_wbarrier_set_field), tens of
// thousands of times a frame.
//
//   PEHOST_DLL=path       the Windows DLL (default: GameAssembly.dll beside this library)
//   PEHOST_SYMBOLS=file   symbol map from tools/pdb_symbols.py, for reports
//   PEHOST_TRACE=1        log every stand-in call
#include "pehost.h"

#if PH_LIB
#include <dlfcn.h>
#include <limits.h>
#include <mach-o/dyld.h>
#include <pthread.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>

#include "api_index.h"

#define DLL_PROCESS_ATTACH 1
#define DLL_THREAD_ATTACH 2
#define DLL_THREAD_DETACH 3

extern const int ph_api_count;
extern const char *const ph_api_names[];
extern uint64_t ph_api_addr[];

extern void ph_files_init(void);
extern void ph_vm_register_image(const ph_image *img);
extern void lift_init(void);
extern ph_thread *ph_adopt_thread(void);
extern void ph_foreign_thread_exit(ph_thread *t);
extern ph_teb *ph_thread_teb(ph_thread *t);
extern void ph_icall_register(const char *name, uint64_t fn);
extern void *ph_occlusion_icall(const char *name, void *fn);
extern void ph_cursor_icall(const char *name, void *fn);
extern void *ph_picture_icall(const char *name, void *fn);
extern bool ph_picture_smaller, ph_picture_begin(const void *method, void **args);
extern void ph_picture_choose(void), ph_picture_end(void);

// ---- running guest code on a player thread -------------------------------------------------------------------------
// void ph_run_below(uint64_t gap, void (*fn)(void *arg, uint64_t guest_top), void *arg): calls fn with sp moved gap
// bytes down; the gap (below a 256-byte red zone) is fn's guest stack, guest_top its top.
__asm__(".text\n.globl _ph_run_below\n.p2align 2\n_ph_run_below:\n"
        "  stp x29, x30, [sp, #-16]!\n"
        "  mov x29, sp\n"
        "  sub x9, sp, #256\n"
        "  and x9, x9, #0xfffffffffffffff0\n"
        "  sub x10, sp, x0\n"
        "  and x10, x10, #0xfffffffffffffff0\n"
        "  mov x11, x1\n"
        "  mov sp, x10\n"
        "  mov x0, x2\n"
        "  mov x1, x9\n"
        "  blr x11\n"
        "  mov sp, x29\n"
        "  ldp x29, x30, [sp], #16\n"
        "  ret\n");
extern void ph_run_below(uint64_t gap, void (*fn)(void *, uint64_t), void *arg);

#define GUEST_STACK_MAX (2u << 20)
#define NESTED_GUEST_STACK_MAX (1u << 20)
#define HOST_RESERVE (256u << 10)  // left for the lifted frames at least

static pthread_key_t exit_key;

static uint64_t sp_now(void) {
    uint64_t sp;
    __asm__ volatile("mov %0, sp" : "=r"(sp));
    return sp;
}

// caller_rsp: the guest rsp before a further guest stack was carved for the job (0: not carved, or no guest frames).
typedef void (*job_fn)(ph_native *t, void *arg, uint64_t caller_rsp);
typedef struct {
    ph_native *t;
    job_fn fn;
    void *arg;
    uint64_t caller_rsp;
} job;

static void run_job(void *p, uint64_t guest_top) {
    job *j = p;
    j->t->cpu.r[4] = guest_top;
    j->fn(j->t, j->arg, j->caller_rsp);
}

// Runs fn where it can call DLL code (GCALL): on a guest stack carved from the thread's native stack below its
// current frames. At a player thread's outermost call that takes the next 2 MB (at most half of what is left) below
// the player's frames. A nested call (Mac code the DLL called, such as JsonUtility parsing in an icall, calling back
// into the DLL), and any call on a thread the DLL created, carves a further guest stack below the Mac frames in
// between (at most 1 MB, a quarter of what is left). The collector scans the running thread from its guest rsp up to
// the stack top (TEB StackBase): with the new guest stack below them, that range covers the Mac frames, which hold
// the managed objects they are building; with the guest rsp still above them they were not scanned, so objects only
// they held were collected and their memory reused while the Mac code went on filling them.
// An exception can leave a nested call for the DLL code that made the Mac call (il2cpp_raise_exception, which the
// player's icalls end with to throw): fn passes caller_rsp on for the unwinder to find that code, and the call around
// it sets entries back.
static void with_guest_stack(ph_native *t, job_fn fn, void *arg) {
    int depth = t->entries++;
    uint64_t lo = t->stack_lo, sp = sp_now(), room = sp > lo ? sp - lo : 0;
    if (!depth && t->foreign) {
        uint64_t gap = room / 2 < GUEST_STACK_MAX ? room / 2 : GUEST_STACK_MAX;
        if (room < gap + HOST_RESERVE)
            ph_fatal("player thread has %llu KB of stack left: too little to run DLL code",
                     (unsigned long long)(room >> 10));
        job j = {t, fn, arg, 0};
        ph_run_below(gap, run_job, &j);
    } else {
        uint64_t gap = room / 4 < NESTED_GUEST_STACK_MAX ? room / 4 : NESTED_GUEST_STACK_MAX, guest_rsp = t->cpu.r[4];
        // below the current guest rsp only: on a thread the DLL created, the first call runs on its own guest stack
        if (lo && room >= gap + HOST_RESERVE && sp - gap < guest_rsp) {
            job j = {t, fn, arg, guest_rsp};
            ph_run_below(gap, run_job, &j);
            t->cpu.r[4] = guest_rsp;
        } else {
            fn(t, arg, 0);
        }
    }
    t->entries = depth;
}

typedef struct {
    lift_fn code;  // NULL: look it up
    uint64_t fn;
    int n;
    const uint64_t *args;
    uint64_t ret;
} entry;

static void call_body(ph_native *t, void *p, uint64_t caller_rsp) {
    entry *e = p;
    e->ret = ph_guest_call_ex(t, e->code, e->fn, e->n, e->args, NULL, caller_rsp);
}

static ph_native *adopted(void);

// Calls DLL code from the player.
static uint64_t enter(lift_fn code, uint64_t fn, int n, const uint64_t *args) {
    ph_native *t = ph_native_self();
    entry e = {code, fn, n, args, 0};
    with_guest_stack(t ? t : adopted(), call_body, &e);
    return e.ret;
}

// The il2cpp exports, once the DLL runs.
typedef struct {
    lift_fn code;  // NULL: the DLL does not export it
    bool leaf;     // it runs on its own
} api_entry;
static api_entry *apis;

__attribute__((cold, noinline)) static _Noreturn void leaf_lost(lift_fn code) {
    int i = 0;
    while (i < ph_api_count && apis[i].code != code) i++;
    ph_fatal("%s did not return", i < ph_api_count ? ph_api_names[i] : "an export");
}

// Runs an export that runs on its own: with registers and a stack in this frame, whatever the thread is doing. The
// collector finds its arguments there if it suspends the thread in between, like anything on the player's stack.
#define LEAF_STACK 1024  // more than the lifter lets them use (LEAF_STACK in lift/sem.py)
#define LEAF_ARGS 4      // those in registers
__attribute__((noinline, no_stack_protector))
static uint64_t run_leaf(lift_fn code, int n, const uint64_t *args) {
    _Alignas(16) uint64_t stack[LEAF_STACK / 8 + 1 + 4];    // the return address, and room for the arguments above it
    _Alignas(16) uint8_t regs[offsetof(cpu_t, shadow_sp)];  // as much of a cpu_t as they use
    cpu_t *c = (cpu_t *)regs;
    uint64_t *rsp = stack + LEAF_STACK / 8 - 1;  // as after a call: 8 below a multiple of 16
    rsp[0] = PH_GUEST_RETURN;
    switch (n) {
    case 4: c->r[9] = args[3];  // fall through
    case 3: c->r[8] = args[2];  // fall through
    case 2: c->r[2] = args[1];  // fall through
    case 1: c->r[1] = args[0];  // fall through
    default: break;
    }
    c->r[4] = (uint64_t)rsp;
    c->mxcsr = 0x1f80;
    code(c);
    if (__builtin_expect(c->rip != PH_GUEST_RETURN || c->r[4] != (uint64_t)(rsp + 1), 0)) leaf_lost(code);
    return c->r[0];
}

// ---- startup -------------------------------------------------------------------------------------------------------
static pthread_once_t once = PTHREAD_ONCE_INIT;
static bool attached;
static char dll_path[PATH_MAX], exe_path[PATH_MAX];

typedef BOOL WINAPI (*dll_entry)(void *, DWORD, void *);

void ph_dll_notify(DWORD reason) {
    if (!attached) return;
    enter(NULL, (uint64_t)(ph_game.base + ph_game.entry_rva), 3,
          (const uint64_t[]){(uint64_t)ph_game.base, reason, 0});
}

// A player thread ends: DllMain(THREAD_DETACH), then the FLS callbacks, as Windows does. il2cpp learns of the exit
// from them (a thread it attached signals its exit event, which il2cpp_shutdown waits for). This library's
// thread-locals may already be freed (dyld's destructor can run first): the TEB comes from the key's value.
static void thread_exit_body(ph_native *t, void *p, uint64_t caller_rsp) {
    (void)t, (void)caller_rsp;
    ph_dll_notify(DLL_THREAD_DETACH);
    ph_foreign_thread_exit(p);  // FLS callbacks, then the TEB is gone
}

static void on_thread_exit(void *p) {
    ph_thread *t = p;
    extern void ph_set_current_teb(ph_teb *teb);
    ph_set_current_teb(ph_thread_teb(t));
    ph_native *native = ph_native_self();
    with_guest_stack(native, thread_exit_body, t);
    ph_native_free(native);
}

// A player thread's first call.
static ph_native *adopted(void) {
    pthread_setspecific(exit_key, ph_adopt_thread());
    ph_dll_notify(DLL_THREAD_ATTACH);  // after DllMain(PROCESS_ATTACH): not for the first thread
    return ph_native_self();
}

static api_entry *find_apis(void) {
    api_entry *list = calloc((size_t)ph_api_count + 1, sizeof *list);
    for (int i = 0; i < ph_api_count; i++) {
        if (!ph_api_addr[i]) continue;
        list[i].code = ph_lifted_at(ph_api_addr[i]);
        uint32_t rva = (uint32_t)(ph_api_addr[i] - (uint64_t)ph_game.base), lo = 0, hi = lift_nleaf;
        while (lo < hi) {
            uint32_t mid = (lo + hi) / 2;
            if (lift_leaf_rva[mid] < rva) lo = mid + 1;
            else hi = mid;
        }
        list[i].leaf = !ph_trace && list[i].code && lo < lift_nleaf && lift_leaf_rva[lo] == rva;
    }
    return list;
}

static void lib_init(void) {
    setvbuf(stderr, NULL, _IOLBF, 0);
    ph_trace = getenv("PEHOST_TRACE") != NULL;
    uint32_t size = sizeof exe_path;
    char raw[PATH_MAX];
    if (!_NSGetExecutablePath(raw, &size) && realpath(raw, exe_path)) ph_exe_path = exe_path;
    const char *dll = getenv("PEHOST_DLL");
    if (!dll) {
        Dl_info info;
        if (!dladdr((void *)lib_init, &info)) ph_fatal("cannot find GameAssembly.dylib's own path");
        snprintf(dll_path, sizeof dll_path, "%s", info.dli_fname);
        char *slash = strrchr(dll_path, '/');
        snprintf(slash ? slash + 1 : dll_path, sizeof dll_path - (size_t)(slash ? slash + 1 - dll_path : 0),
                 "GameAssembly.dll");
        dll = dll_path;
    }
    pthread_key_create(&exit_key, on_thread_exit);
    double t0 = clock_gettime_nsec_np(CLOCK_UPTIME_RAW) / 1e6;
    ph_crash_install();
    ph_files_init();
    ph_teb_global_init();
    ph_symbols_load(getenv("PEHOST_SYMBOLS"));
    if (!ph_load_pe(dll, &ph_game)) ph_fatal("cannot load %s", dll);
    ph_vm_register_image(&ph_game);
    lift_init();
    int missing = 0;
    for (int i = 0; i < ph_api_count; i++)
        if (!(ph_api_addr[i] = (uint64_t)ph_pe_export(&ph_game, ph_api_names[i]))) missing++;
    pthread_setspecific(exit_key, ph_adopt_thread());
    ph_log("GameAssembly.dylib: %s, %d of %d il2cpp exports (%d missing); DllMain(PROCESS_ATTACH)", dll,
           ph_api_count - missing, ph_api_count, missing);
    BOOL ok = (BOOL)enter(NULL, (uint64_t)(ph_game.base + ph_game.entry_rva), 3,
                          (const uint64_t[]){(uint64_t)ph_game.base, DLL_PROCESS_ATTACH, 0});
    if (!ok) ph_fatal("DllMain(PROCESS_ATTACH) returned 0");
    attached = true;
    __atomic_store_n(&apis, find_apis(), __ATOMIC_RELEASE);
    ph_log("DllMain returned %d (%.0f ms)", ok, clock_gettime_nsec_np(CLOCK_UPTIME_RAW) / 1e6 - t0);
}

uint64_t ph_api(int i, int n, const uint64_t *args) {
    const api_entry *list = __atomic_load_n(&apis, __ATOMIC_ACQUIRE);
    if (__builtin_expect(!list, 0)) {
        pthread_once(&once, lib_init);
        list = apis;
    }
    if (list[i].leaf && n <= LEAF_ARGS) return run_leaf(list[i].code, n, args);
    if (!ph_api_addr[i]) ph_fatal("the player called %s: GameAssembly.dll does not export it", ph_api_names[i]);
    if (ph_trace) ph_log("api %s(0x%llx, 0x%llx)", ph_api_names[i], n > 0 ? (unsigned long long)args[0] : 0,
                         n > 1 ? (unsigned long long)args[1] : 0);
    return enter(list[i].code, ph_api_addr[i], n, args);
}

// ---- exports written by hand -----------------------------------------------------------------------------------------
// Paths: il2cpp's Windows code joins and splits them with '\', so hand it "Z:\a\b" (the file stand-ins map it back).
static char *win_path(const char *mac) {
    if (!mac) return NULL;
    WCHAR *w = ph_mac_to_win_path(mac);
    char *u = ph_utf16_to_utf8(w, -1);
    free(w);
    return u;
}

static void path_api(int i, const char *path) {
    char *w = win_path(path);
    ph_api(i, 1, (const uint64_t[]){(uint64_t)w});
    free(w);  // il2cpp copies it
}

PH_EXPORT void il2cpp_set_data_dir(const char *p) { path_api(API_il2cpp_set_data_dir, p); }
PH_EXPORT void il2cpp_set_config_dir(const char *p) { path_api(API_il2cpp_set_config_dir, p); }
PH_EXPORT void il2cpp_set_temp_dir(const char *p) { path_api(API_il2cpp_set_temp_dir, p); }
PH_EXPORT void il2cpp_set_config(const char *exe) { path_api(API_il2cpp_set_config, exe); }

// The arguments stay as given (the game parses them; the file stand-ins accept Mac paths); basedir is a path.
PH_EXPORT void il2cpp_set_commandline_arguments(int argc, const char *const argv[], const char *basedir) {
    char *w = win_path(basedir);
    ph_api(API_il2cpp_set_commandline_arguments, 3, (const uint64_t[]){(uint64_t)argc, (uint64_t)argv, (uint64_t)w});
    free(w);
}

// The picture is chosen before the game's code starts (picture.c).
PH_EXPORT int il2cpp_init(const char *domain) {
    ph_picture_choose();
    return (int)ph_api(API_il2cpp_init, 1, (const uint64_t[]){(uint64_t)domain});
}

// The player calls a method of the game's: with the smaller picture, the one that draws is prepared (picture.c).
PH_EXPORT void *il2cpp_runtime_invoke(const void *method, void *obj, void **args, void **exception) {
    bool drawing = __builtin_expect(ph_picture_smaller, 0) && ph_picture_begin(method, args);
    void *result = (void *)ph_api(API_il2cpp_runtime_invoke, 4, (const uint64_t[]){
        (uint64_t)method, (uint64_t)obj, (uint64_t)args, (uint64_t)exception});
    if (drawing) ph_picture_end();
    return result;
}

// The player registers its icalls (Mac functions): remembered by address, so a call from DLL code can be translated
// from the Windows calling convention with the method's signature (foreign.c). A few are wrapped (occlusion.c,
// picture.c), one is called from here too (cursor.c).
PH_EXPORT void il2cpp_add_internal_call(const char *name, void *fn) {
    pthread_once(&once, lib_init);
    fn = ph_picture_icall(name, ph_occlusion_icall(name, fn));
    ph_cursor_icall(name, fn);
    ph_icall_register(name, (uint64_t)fn);
    ph_api(API_il2cpp_add_internal_call, 2, (const uint64_t[]){(uint64_t)name, (uint64_t)fn});
}

// Mac's Il2CppNativeChar is UTF-8 (char*), Windows's is UTF-16 (WCHAR*). Forwarding the player's callback directly
// truncates UTF-16 library names at byte 1 and returns UTF-8 bytes that GameAssembly.dll reads as UTF-16; passing
// NULL leaves the Windows library name intact for Baselib_DynamicLibrary_OpenUtf16.
PH_EXPORT void il2cpp_set_find_plugin_callback(void *method) {
    (void)method;
    ph_api(API_il2cpp_set_find_plugin_callback, 1, (const uint64_t[]){0});
}
#endif  // PH_LIB
