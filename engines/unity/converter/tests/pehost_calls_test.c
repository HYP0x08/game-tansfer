// Calls between the Mac player, pehost and lifted code (lib.c, native.c, native_eh.c), with lifted functions written
// by hand in a made-up DLL (test_il2cpp.PehostRuntimeTests): every function is found by its address and gets its
// arguments, an export that runs on its own leaves its thread's registers and stack alone, and an exception thrown in a
// call the player makes back into the DLL from a Mac function the DLL called (il2cpp_raise_exception at the end of an
// icall) reaches the DLL code that called the Mac function. Built with pehost's runtime sources; lib.c is included for
// its static functions. Prints "N checks, F failed".
#include "lib.c"

#include <sys/wait.h>
#include <unistd.h>

enum { API_ALONE, API_SUM, API_MISSING };  // the il2cpp exports (gen/api_exports.c)
const int ph_api_count = 3;
const char *const ph_api_names[] = {"il2cpp_alone", "il2cpp_sum", "il2cpp_missing"};
uint64_t ph_api_addr[3];

static int checks, failed;
#define CHECK(cond, ...)                                   \
    do {                                                   \
        checks++;                                          \
        if (!(cond)) {                                     \
            failed++;                                      \
            printf("FAIL line %d: ", __LINE__);            \
            printf(__VA_ARGS__);                           \
            printf("\n");                                  \
        }                                                  \
    } while (0)

// ---- the made-up DLL ------------------------------------------------------------------------------------------------
#define SIZE 0x40000u
#define PDATA 0x20000u
#define UNWIND 0x21000u
enum { SUM = 0x30000, THROWS = 0x30100, CATCHES = 0x30200, CATCH_BLOCK = 0x30240, HANDLER = 0x30300, ALONE = 0x30400,
       LAST = SIZE - 1 };
static _Alignas(16384) uint8_t image[SIZE];
#define VA(rva) ((uint64_t)image + (rva))

// call target, returning to ret_rva: as lifted code does it.
static void call(cpu_t *c, uint64_t target, uint32_t ret_rva) {
    c->r[4] -= 8;
    W64(c->r[4], VA(ret_rva));
    lift_call(c, target);
}
static uint64_t import(const char *name) { return (uint64_t)ph_find_export("KERNEL32.dll", name, 0)->addr; }

static int ran;
#define TENS(X) X(1) X(2) X(3) X(4) X(5) X(6) X(7) X(8) X(9)
#define TEN(t) FN(t##0) FN(t##1) FN(t##2) FN(t##3) FN(t##4) FN(t##5) FN(t##6) FN(t##7) FN(t##8) FN(t##9)
#define FN(i) static void f##i(cpu_t *restrict c) { ran = i; ph_gret(c); }  // f10 .. f99
TENS(TEN)
#undef FN
#define NUMBERED 90

static void sum(cpu_t *restrict c) {  // six arguments, two of them on the stack
    uint64_t v = 0;
    for (int i = 0; i < 6; i++) v = v * 10 + ph_garg(c, i);
    for (int i = 0; i < 16; i++)
        if (i != 4) c->r[i] = 0xdead;
    c->r[0] = v;
    ph_gret(c);
}

// Runs on its own: uses its registers, the home space of its caller and as much stack as the lifter allows.
static uint64_t alone_rsp;
static void alone(cpu_t *restrict c) {
    uint64_t v = 7, rsp = alone_rsp = c->r[4];
    for (int i = 0; i < 4; i++) v = v * 10 + ph_garg(c, i);
    for (int i = 0; i < 4; i++) W64(rsp + 8 + 8 * (uint64_t)i, ~0ull);
    memset((void *)(rsp - 512), 0xee, 512);
    for (int i = 0; i < 16; i++)
        if (i != 4) c->r[i] = 0xdead, c->x[i] = (xmm_t){0xdead, 0xdead};
    c->r[0] = v + (c->mxcsr != 0x1f80);
    ph_gret(c);
}

static void throws(cpu_t *restrict c) {
    c->r[4] -= 0x28;
    c->r[3] = 0xbad, c->x[6] = (xmm_t){0xbad, 0xbad};  // not the caller's: the unwinder must not keep these
    c->r[1] = 0xe0000001, c->r[2] = 1, c->r[8] = 0, c->r[9] = 0;
    call(c, import("RaiseException"), THROWS + 0x20);
    c->r[4] += 0x28;
    ph_gret(c);
}

// try { engine_call(); return 1; } catch (...) { return 7; }
static int handled;
static uint64_t seen_rbx, seen_xmm6;
static void engine_call(cpu_t *c);
static void catches(cpu_t *restrict c) {
    const uint64_t entry_rsp = c->r[4];
    LIFT_RESUME_POINT();
    c->r[4] -= 0x28;
    c->r[3] = 0x5151, c->x[6] = (xmm_t){0x6161, 0};
    call(c, (uint64_t)engine_call, CATCHES + 0x20);
    c->r[4] += 0x28;
    c->r[0] = 1;
    LIFT_LEAVE_FRAME();
    ph_gret(c);
}
static void catch_block(cpu_t *restrict c) {
    seen_rbx = c->r[3], seen_xmm6 = c->x[6][0];
    c->r[4] += 0x28;
    c->r[0] = 7;
    ph_gret(c);
}

// catches' language handler (record, frame, context, dispatcher context): it takes every exception.
static void handler(cpu_t *restrict c) {
    uint64_t rec = c->r[1], frame = c->r[2], ctx = c->r[8];
    if (R32(rec + 4) & 2) {  // unwinding: nothing to clean up
        c->r[0] = 1;
        ph_gret(c);
        return;
    }
    handled++;
    c->r[4] -= 0x38;
    c->r[1] = frame, c->r[2] = VA(CATCH_BLOCK), c->r[8] = rec, c->r[9] = 0;
    W64(c->r[4] + 0x20, ctx);
    W64(c->r[4] + 0x28, 0);
    call(c, import("RtlUnwindEx"), HANDLER + 0x20);  // does not return
}

const uint32_t lift_nfuncs = NUMBERED + 7;
uint32_t lift_entry_rva[NUMBERED + 7] = {0};  // = {0}: else the linker takes lift_weak.c's empty one
#define FN(i) f##i,
const lift_fn lift_entry_fn[NUMBERED + 7] = {TENS(TEN) sum, throws, catches, catch_block, handler, alone, f10};
const uint32_t lift_nleaf = 3, lift_leaf_rva[3] = {0x1000, ALONE, LAST};

static void unwind_info(int i, uint32_t begin, uint32_t end, int stack, uint32_t handler_rva) {
    uint32_t info = UNWIND + 16 * (uint32_t)i, entry[3] = {begin, end, info};
    memcpy(image + PDATA + 12 * i, entry, sizeof entry);
    uint8_t *u = image + info;
    u[0] = handler_rva ? 1 | 3 << 3 : 1;  // version 1; exception and termination handler
    u[1] = 4, u[2] = 1;                   // prolog bytes, unwind codes
    u[4] = 4, u[5] = (uint8_t)((stack / 8 - 1) << 4 | 2);  // sub rsp, stack
    memcpy(u + 8, &handler_rva, 4);
    ph_game.pdata_size = 12 * (uint32_t)(i + 1);
}

static void build_dll(void) {
    uint32_t rva = 0x1000;
    for (int k = 0; k < NUMBERED; k++) {  // some crowded together, some one to 256 bytes, some far apart
        lift_entry_rva[k] = rva;
        rva += k % 30 < 20 ? 3 : k % 30 < 25 ? 0x100 : 0x1f7d;
    }
    static const uint32_t rest[] = {SUM, THROWS, CATCHES, CATCH_BLOCK, HANDLER, ALONE, LAST};
    memcpy(lift_entry_rva + NUMBERED, rest, sizeof rest);
    ph_game.base = image, ph_game.size = SIZE, ph_game.path = "/Game/GameAssembly.dll", ph_game.pdata_rva = PDATA;
    unwind_info(0, THROWS, THROWS + 0x80, 0x28, 0);
    unwind_info(1, CATCHES, CATCHES + 0x80, 0x28, HANDLER);
    unwind_info(2, HANDLER, HANDLER + 0x80, 0x38, 0);
}

// ---- the player ------------------------------------------------------------------------------------------------------
static uint64_t player_calls;  // which DLL function the Mac function calls back
static void engine_call(cpu_t *c) {
    cpu_t before = *c;
    static const uint64_t args[] = {6, 5, 4, 3, 2, 1};
    uint64_t v = enter(NULL, player_calls, 6, args);
    CHECK(v == 654321, "the call back into the DLL returned %llu", (unsigned long long)v);
    CHECK(!memcmp(before.r, c->r, sizeof c->r) && !memcmp(before.x, c->x, sizeof c->x), "registers changed by it");
    v = ph_api(API_ALONE, 4, args);
    CHECK(v == 76543, "the export that runs on its own returned %llu", (unsigned long long)v);
    CHECK(!memcmp(&before, c, sizeof *c), "it changed the thread's registers or calls");
    ph_gret(c);
}
PH_REGISTER_RAW("pehost", "engine_call", engine_call)

static void functions_are_found(void) {
    for (uint32_t k = 0; k < NUMBERED; k++) {
        ran = 0;
        enter(NULL, VA(lift_entry_rva[k]), 0, NULL);
        CHECK(ran == (int)k + 10, "rva 0x%x ran function %d, not %u", lift_entry_rva[k], ran, k + 10);
    }
    ran = 0;
    enter(NULL, VA(LAST), 0, NULL);
    CHECK(ran == 10, "the function at the image's last byte");
    static const uint64_t args[] = {1, 2, 3, 4, 5, 6};
    CHECK(enter(NULL, VA(SUM), 6, args) == 123456, "six arguments");
}

// ---- the il2cpp exports ----------------------------------------------------------------------------------------------
static uint64_t in_this_frame(const uint64_t *args) {
    uint64_t v = ph_api(API_ALONE, 4, args), here = (uint64_t)__builtin_frame_address(0);
    CHECK(alone_rsp < here && alone_rsp > here - (64 << 10), "not on the stack of the call: 0x%llx, 0x%llx",
          (unsigned long long)alone_rsp, (unsigned long long)here);
    return v;
}

static void *on_another_thread(void *args) {  // one that never called the DLL before
    uint64_t v = in_this_frame(args);
    CHECK(v == 71234, "on another thread: %llu", (unsigned long long)v);
    CHECK(!ph_native_self(), "the thread was adopted for it");
    CHECK(ph_api(API_SUM, 6, args) == 123456, "another export on that thread");
    CHECK(ph_native_self() != NULL, "the thread was not adopted for an export that needs it");
    return NULL;
}

static void nothing(void) {}

static void exports(void) {
    static uint64_t args[] = {1, 2, 3, 4, 5, 6};
    pthread_once(&once, nothing);  // the DLL is mapped: not by lib_init
    pthread_key_create(&exit_key, NULL);
    ph_api_addr[API_ALONE] = VA(ALONE), ph_api_addr[API_SUM] = VA(SUM);
    apis = find_apis();
    CHECK(apis[API_ALONE].leaf && !apis[API_SUM].leaf && !apis[API_MISSING].leaf, "which exports run on their own");
    cpu_t before = *ph_cpu_self();
    CHECK(in_this_frame(args) == 71234, "its arguments");
    CHECK(!memcmp(&before, ph_cpu_self(), sizeof before), "it changed the thread's registers or calls");
    CHECK(ph_api(API_SUM, 6, args) == 123456, "an export that needs its thread");
    pthread_t other;
    pthread_create(&other, NULL, on_another_thread, args);
    pthread_join(other, NULL);

    ph_trace = 1;
    free(apis);
    apis = find_apis();
    CHECK(!apis[API_ALONE].leaf, "with PEHOST_TRACE every call goes the logged way");
    freopen("/dev/null", "w", stderr);
    CHECK(ph_api(API_ALONE, 4, args) == 71234, "that way");
    ph_trace = 0;
    free(apis);
    apis = find_apis();
}

static void no_function_there(uint32_t rva) {
    fflush(stdout);
    pid_t pid = fork();
    if (!pid) {
        freopen("/dev/null", "w", stderr);
        enter(NULL, VA(rva), 0, NULL);
        _exit(0);
    }
    int status = 0;
    waitpid(pid, &status, 0);
    CHECK(WIFEXITED(status) && WEXITSTATUS(status) == 71, "rva 0x%x: status 0x%x, not a report and exit", rva, status);
}

static void calls_from_mac_functions(void) {
    player_calls = VA(SUM);
    CHECK(enter(NULL, VA(CATCHES), 0, NULL) == 1, "a Mac function that calls back returns");

    player_calls = VA(THROWS);
    int wrong = 0;
    for (int i = 0; i < 200; i++) wrong += enter(NULL, VA(CATCHES), 0, NULL) != 7;  // more than the nested calls pehost allows
    CHECK(!wrong && handled == 200, "%d of 200 exceptions not caught, handler ran %d times", wrong, handled);
    CHECK(seen_rbx == 0x5151 && seen_xmm6 == 0x6161, "the catch block's registers: rbx 0x%llx xmm6 0x%llx",
          (unsigned long long)seen_rbx, (unsigned long long)seen_xmm6);
    ph_native *t = ph_native_self();
    CHECK(!t->entries && !t->ncalls && !t->cpu.bridge_depth && !t->cpu.frames, "calls left open: %d, %d, stand-ins %llu",
          t->entries, t->ncalls, (unsigned long long)t->cpu.bridge_depth);
}

int main(void) {
    build_dll();
    ph_teb_global_init();
    lift_init();
    ph_adopt_thread();
    functions_are_found();
    no_function_there(0);                          // before the first
    no_function_there(lift_entry_rva[0] + 1);      // between two of them
    no_function_there(lift_entry_rva[29] + 0x90);  // 256 bytes without any
    no_function_there(LAST - 1);
    exports();
    calls_from_mac_functions();
    printf("%d checks, %d failed\n", checks, failed);
    return failed != 0;
}
