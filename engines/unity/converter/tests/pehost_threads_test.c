// How the garbage collector stops threads (SuspendThread, GetThreadContext and ResumeThread in k32_thread.c): threads
// of the player's, and threads the DLL creates, whose code is a lifted function written by hand in a made-up DLL
// (test_il2cpp.PehostRuntimeTests). Above all, a stopped thread's wait in the kernel goes on: CoreAudio's thread never
// recovers if it is broken off. Built with pehost's runtime sources. Prints "N checks, F failed".
#include "pehost.h"

#include <mach/mach.h>
#include <pthread.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>

void ph_dll_notify(DWORD reason) { (void)reason; }  // lib.c's: no DLL is loaded here
extern ph_thread *ph_adopt_thread(void);
extern void ph_foreign_thread_exit(ph_thread *t);
extern bool ph_stack_of(uint64_t addr, uint64_t *low, uint64_t *high);
extern void lift_init(void);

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
#define SOON(cond) ({                                                        \
    int tries = 0;                                                           \
    while (!(cond) && tries++ < 20000) usleep(500); /* 10 s: a busy Mac */   \
    (cond);                                                                  \
})

static HANDLE (*create_thread)(void *, SIZE_T, uint64_t, void *, DWORD, DWORD *);
static DWORD (*suspend)(HANDLE), (*resume)(HANDLE);
static BOOL (*get_context)(HANDLE, uint8_t *), (*close_handle)(HANDLE);
static BOOL (*duplicate)(HANDLE, HANDLE, HANDLE, HANDLE *, DWORD, BOOL, DWORD);
static void *import(const char *name) {
    const ph_export *e = ph_find_export("KERNEL32.dll", name, 0);
    if (!e) printf("FAIL: %s is not exported\n", name), exit(1);
    return e->host;
}

static _Alignas(16) uint8_t ctx[0x4d0];  // CONTEXT
static uint64_t ctx_at(int offset) { return R64(ctx + offset); }

// ---- a thread of the player's, which the DLL knows from its first call on ------------------------------------------
typedef struct {
    void (*run)(void);
    HANDLE h;  // its own, from DuplicateHandle, as the collector gets it
    pthread_t pt;
} player_thread;

static void *player_main(void *p) {
    player_thread *t = p;
    ph_thread *self = ph_adopt_thread();
    HANDLE h = NULL;
    duplicate(PSEUDO_PROCESS, PSEUDO_THREAD, PSEUDO_PROCESS, &h, 0, FALSE, 2);
    __atomic_store_n(&t->h, h, __ATOMIC_RELEASE);
    t->run();
    ph_foreign_thread_exit(self);
    return NULL;
}

static void start(player_thread *t, void (*run)(void)) {
    t->run = run, t->h = NULL;
    pthread_create(&t->pt, NULL, player_main, t);
    if (!SOON(__atomic_load_n(&t->h, __ATOMIC_ACQUIRE))) printf("FAIL: a thread did not start\n"), exit(1);
}

static void finish(player_thread *t) {
    pthread_join(t->pt, NULL);
    close_handle(t->h);
}

static volatile int go;

static semaphore_t never;
static volatile int wait_over;
static volatile kern_return_t waited;
static void waits(void) {
    waited = semaphore_wait(never);
    wait_over = 1;
}

static void a_wait_goes_on(void) {
    player_thread t;
    semaphore_create(mach_task_self(), &never, SYNC_POLICY_FIFO, 0);
    start(&t, waits);
    usleep(20000);
    for (int i = 0; i < 100 && !wait_over; i++) {
        suspend(t.h);
        get_context(t.h, ctx);
        resume(t.h);
    }
    usleep(20000);
    CHECK(!wait_over, "stopping the thread broke off its wait (%s)", mach_error_string(waited));
    semaphore_signal(never);
    finish(&t);
    CHECK(waited == KERN_SUCCESS, "the wait ended with: %s", mach_error_string(waited));
}

static volatile uint64_t turns;
static void counts(void) {
    while (go) turns++;
}

static void it_stands_still(void) {
    player_thread t;
    go = 1;
    start(&t, counts);
    CHECK(SOON(turns), "the thread does not run");
    CHECK(!get_context(t.h, ctx), "the registers of a running thread");
    DWORD n = suspend(t.h);
    uint64_t at = turns;
    usleep(5000);
    CHECK(n == 0 && turns == at, "SuspendThread returned %u, and the thread runs on", n);
    CHECK(suspend(t.h) == 1 && resume(t.h) == 2, "stopped a second time");
    usleep(5000);
    CHECK(turns == at, "one ResumeThread for two SuspendThreads let it run");
    CHECK(resume(t.h) == 1 && SOON(turns != at), "it does not go on");
    CHECK(resume(t.h) == 0, "ResumeThread on a running thread");
    go = 0;
    finish(&t);
}

// int hold(volatile int state[2]): keeps values that are nowhere in memory in registers (x19: VALUE(19); v8:
// VALUE(108) and VALUE(208)), and others in the 128 bytes below sp, which a function may use as they are. Says so in
// state[1]; when state[0] is 0, returns how many of those below sp have changed.
#define VALUE(n) (0x5afeull << 48 | (uint64_t)(n))
#define IN_X(n) "  movz x" #n ", #0x5afe, lsl #48\n  movk x" #n ", #" #n "\n"
#define IN_V(n, half, value) "  movz x9, #0x5afe, lsl #48\n  movk x9, #" #value "\n  mov v" #n ".d[" #half "], x9\n"
__asm__(".text\n.p2align 2\n_hold:\n"
        "  stp x29, x30, [sp, #-64]!\n"
        "  stp x19, x28, [sp, #16]\n"
        "  stp d8, d15, [sp, #32]\n" IN_X(1) IN_X(8) IN_X(17) IN_X(19) IN_X(28)  //
        IN_V(0, 0, 100) IN_V(8, 0, 108) IN_V(8, 1, 208) IN_V(31, 1, 231)         //
        "  mov x9, #0\n"
        "  sub x10, sp, #128\n"
        "1:\n  str x10, [x10]\n"  // each of them: its own address
        "  add x10, x10, #8\n"
        "  cmp sp, x10\n"
        "  b.hi 1b\n"
        "  mov w11, #1\n"
        "  str w11, [x0, #4]\n"
        "2:\n  ldr w11, [x0]\n"
        "  cbnz w11, 2b\n"
        "  mov w0, #0\n"
        "  sub x10, sp, #128\n"
        "3:\n  ldr x11, [x10]\n"
        "  cmp x11, x10\n"
        "  cinc w0, w0, ne\n"
        "  add x10, x10, #8\n"
        "  cmp sp, x10\n"
        "  b.hi 3b\n"
        "  ldp d8, d15, [sp, #32]\n"
        "  ldp x19, x28, [sp, #16]\n"
        "  ldp x29, x30, [sp], #64\n"
        "  ret\n");
extern int hold(volatile int state[2]);

static volatile int holding[2];
static int changed;
static uint64_t stack_top;
static void holds(void) {
    stack_top = (uint64_t)pthread_get_stackaddr_np(pthread_self());
    cpu_t *c = ph_cpu_self();
    for (int i = 0; i < 16; i++) c->r[i] = 0x1000 + (uint64_t)i, c->x[i] = (xmm_t){0x2000 + (uint64_t)i, 0x3000};
    c->rip = 0x4000;
    changed = hold(holding);
}

static void the_collector_finds_its_registers(void) {
    player_thread t;
    holding[0] = 1;
    start(&t, holds);
    CHECK(SOON(holding[1]), "the thread does not run");
    suspend(t.h);
    memset(ctx, 0xff, sizeof ctx);
    BOOL ok = get_context(t.h, ctx);
    uint64_t rsp = ctx_at(0x98);
    CHECK(ok && rsp < stack_top && rsp > stack_top - (64 << 10) && rsp % 16 == 0, "Rsp 0x%llx, the stack's top 0x%llx",
          (unsigned long long)rsp, (unsigned long long)stack_top);
    static const int values[] = {1, 8, 17, 19, 28, 100, 108, 208, 231};
    for (size_t i = 0; ok && i < sizeof values / sizeof *values; i++) {
        uint64_t at = rsp;
        while (at < stack_top && R64(at) != VALUE(values[i])) at += 8;
        CHECK(at < stack_top, "the value in register %d is not on the stack from Rsp on", values[i]);
    }
    for (int i = 0; i < 16; i++)
        CHECK((i == 4 || ctx_at(0x78 + 8 * i) == 0x1000 + (uint64_t)i) &&
                  ctx_at(0x1a0 + 16 * i) == 0x2000 + (uint64_t)i && ctx_at(0x1a8 + 16 * i) == 0x3000,
              "guest registers %d: 0x%llx, 0x%llx", i, (unsigned long long)ctx_at(0x78 + 8 * i),
              (unsigned long long)ctx_at(0x1a0 + 16 * i));
    CHECK(ctx_at(0xf8) == 0x4000, "Rip 0x%llx", (unsigned long long)ctx_at(0xf8));
    CHECK(R32(ctx + 0x30) == 0xffffffff, "ContextFlags, which the caller sets");
    resume(t.h);
    holding[0] = 0;
    finish(&t);
    CHECK(!changed, "%d of 16 values below its sp changed", changed);
}

// ---- threads the DLL creates ----------------------------------------------------------------------------------------
enum { START = 0x1000, SIZE = 0x4000 };
static _Alignas(16384) uint8_t image[SIZE];
static volatile int ran;
static void short_lived(cpu_t *restrict c) {
    __atomic_add_fetch(&ran, (int)ph_garg(c, 0), __ATOMIC_SEQ_CST);
    c->r[0] = 0;
    ph_gret(c);
}
const uint32_t lift_nfuncs = 1, lift_entry_rva[1] = {START};
const lift_fn lift_entry_fn[1] = {short_lived};
static HANDLE new_thread(DWORD flags) {
    return create_thread(NULL, 0, (uint64_t)image + START, (void *)1, flags, NULL);
}

static void before_its_first_code(void) {
    HANDLE h = new_thread(4);  // CREATE_SUSPENDED
    CHECK(suspend(h) == 1 && resume(h) == 2, "a thread created stopped");
    usleep(20000);
    CHECK(!ran, "it ran");
    CHECK(resume(h) == 1 && SOON(ran == 1), "it does not run");
    close_handle(h);

    int early = 0, late = 0;  // stopped at any point of its way to its first code, or after it
    for (int i = 0; i < 200; i++) {
        ran = 0;
        h = new_thread(0);
        usleep((useconds_t)(i % 50));
        suspend(h);
        int before = ran;
        get_context(h, ctx);
        usleep(300);
        early += ran != before;
        resume(h);
        late += !SOON(ran == 1);
        close_handle(h);
    }
    CHECK(!early && !late, "of 200 threads %d ran while they were stopped, %d not at all", early, late);
}

static void takes_locks(void) {  // pehost's own, which SuspendThread and ResumeThread take too
    uint64_t lo, hi;
    while (go) {
        ph_stack_of((uint64_t)&lo, &lo, &hi);
        HANDLE h = NULL;
        duplicate(PSEUDO_PROCESS, PSEUDO_THREAD, PSEUDO_PROCESS, &h, 0, FALSE, 2);
        close_handle(h);
    }
}

static void whatever_they_are_doing(void) {
    enum { BUSY = 4 };
    player_thread t[BUSY];
    go = 1;
    for (int i = 0; i < BUSY; i++) start(&t[i], takes_locks);
    for (int round = 0; round < 3000; round++) {
        for (int i = 0; i < BUSY; i++) suspend(t[i].h);
        for (int i = 0; i < BUSY; i++) get_context(t[i].h, ctx);
        for (int i = 0; i < BUSY; i++) resume(t[i].h);
    }
    go = 0;
    for (int i = 0; i < BUSY; i++) finish(&t[i]);

    ran = 0;
    for (int i = 0; i < 100; i++) {  // while they start, run and end
        HANDLE h = new_thread(0);
        for (int k = 0; k < 60; k++) {
            suspend(h);
            get_context(h, ctx);
            resume(h);
        }
        close_handle(h);
    }
    CHECK(SOON(ran == 100), "%d of 100 threads ran", ran);
}

int main(void) {
    setvbuf(stdout, NULL, _IOLBF, 0);
    ph_game.base = image, ph_game.size = SIZE, ph_game.path = "/Game/GameAssembly.dll";
    ph_teb_global_init();
    lift_init();
    ph_adopt_thread();
    create_thread = import("CreateThread"), duplicate = import("DuplicateHandle"), close_handle = import("CloseHandle");
    suspend = import("SuspendThread"), resume = import("ResumeThread"), get_context = import("GetThreadContext");
    a_wait_goes_on();
    it_stands_still();
    the_collector_finds_its_registers();
    before_its_first_code();
    whatever_they_are_doing();
    printf("%d checks, %d failed\n", checks, failed);
    return failed != 0;
}
