// How the garbage collector stops threads (SuspendThread, GetThreadContext and ResumeThread in k32_thread.c): threads
// of the player's, and threads the DLL creates, whose code is a lifted function written by hand in a made-up DLL
// (test_il2cpp.PehostRuntimeTests). Above all, a stopped thread's wait in the kernel goes on: CoreAudio's thread never
// recovers if it is broken off. Built with pehost's runtime sources. Prints "N checks, F failed".
#include "pehost.h"

#include <libproc.h>
#include <mach/mach.h>
#include <malloc/malloc.h>
#include <pthread.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>

void ph_dll_notify(DWORD reason) { (void)reason; }  // lib.c's: no DLL is loaded here
extern ph_thread *ph_adopt_thread(void);
extern void ph_foreign_thread_exit(ph_thread *t);
extern bool ph_stack_of(uint64_t addr, uint64_t *low, uint64_t *high);
extern void ph_for_each_teb(void (*fn)(ph_teb *, void *), void *arg);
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
static void *(*virtual_alloc)(void *, SIZE_T, DWORD, DWORD);
static BOOL (*virtual_free)(void *, SIZE_T, DWORD), (*virtual_protect)(void *, SIZE_T, DWORD, DWORD *);
static SIZE_T (*virtual_query)(const void *, void *, SIZE_T);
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

// What the collector does while the others are stopped: it asks how far their stacks go, and takes memory when its mark
// stack has to grow. They can be stopped in the middle of getting memory themselves, from Windows or from malloc.
static void windows_memory(void) {
    // MEM_COMMIT | MEM_RESERVE; MEM_RELEASE
    while (go) virtual_free(virtual_alloc(NULL, 1 << 16, 0x3000, 4), 0, 0x8000);
}

static volatile int has_locks;
static void all_locks_of_malloc(void) {
    vm_address_t *zones;
    unsigned n;
    malloc_get_all_zones(mach_task_self(), NULL, &zones, &n);
    for (unsigned i = 0; i < n; i++) ((malloc_zone_t *)zones[i])->introspect->force_lock((malloc_zone_t *)zones[i]);
    has_locks = 1;
    while (go) usleep(100);
    for (unsigned i = n; i--;) ((malloc_zone_t *)zones[i])->introspect->force_unlock((malloc_zone_t *)zones[i]);
}

static volatile int rounds;
static void *watches(void *p) {
    for (int at = rounds, same = 0; go; at = rounds) {
        usleep(10000);
        same = at == rounds ? same + 1 : 0;
        if (same < 1000) continue;
        static const char text[] = "FAIL: the collector waits for a thread that it has stopped, for good\n";
        write(STDOUT_FILENO, text, sizeof text - 1);  // printf may need malloc
        _exit(1);
    }
    return p;
}

static void while_they_get_memory(void (*run)(void), int busy, int times) {
    player_thread t[8];
    pthread_t watcher;
    int found = 0, got = 0;
    go = 1, rounds = 0;
    pthread_create(&watcher, NULL, watches, NULL);
    for (int i = 0; i < busy; i++) start(&t[i], run);
    if (run == all_locks_of_malloc)
        while (!has_locks) usleep(100);
    for (; rounds < times; rounds++) {
        for (int i = 0; i < busy; i++) suspend(t[i].h);
        for (int i = 0; i < busy; i++) {
            uint64_t about[6] = {0};  // BaseAddress, AllocationBase, protection, RegionSize, ...
            get_context(t[i].h, ctx);
            found += virtual_query((void *)ctx_at(0x98), about, sizeof about) && ctx_at(0x98) - about[0] < about[3];
        }
        void *p = virtual_alloc(NULL, 1 << 28, 0x3000, 4);
        got += p && virtual_free(p, 0, 0x8000);
        for (int i = 0; i < busy; i++) resume(t[i].h);
    }
    go = 0;
    for (int i = 0; i < busy; i++) finish(&t[i]);
    pthread_join(watcher, NULL);
    CHECK(found == busy * times && got == times, "in %d rounds it found the stacks of %d of %d threads, and memory %d "
          "times", times, found, busy * times, got);
}

// A call that is refused says why, also when the thread was stopped in the middle of it.
static volatile int refusals, odd_reasons;
static void protects_nothing(void) {
    for (; go; refusals++) {
        DWORD before;
        BOOL done = virtual_protect((void *)(7ull << 44), 1 << 16, 4, &before);
        odd_reasons += done || ph_get_last_error() != ERROR_NOT_ENOUGH_MEMORY;
    }
}

static void while_a_call_is_refused(void) {
    player_thread t;
    go = 1;
    start(&t, protects_nothing);
    for (int i = 0; i < 500; i++) {
        usleep(100);
        suspend(t.h);
        resume(t.h);
    }
    go = 0;
    finish(&t);
    CHECK(refusals && !odd_reasons, "%d of %d refusals had an odd reason", odd_reasons, refusals);
}

// The collector stops a thread that waits for pehost's lock, and needs the lock itself to let it go on. Two others have
// it before and after that, as threads that start or end do. The waits only put them into that order.
typedef struct {
    volatile int has_it, let_go;
} lock_holder;
static void hold_on(ph_teb *teb, void *p) {  // with the lock held
    lock_holder *h = p;
    (void)teb;
    h->has_it = 1;
    while (!h->let_go) usleep(100);
}
static void *holds_the_lock(void *p) {
    ph_for_each_teb(hold_on, p);
    return NULL;
}

static lock_holder first, second;
static player_thread game;
static void creates_a_thread(void) {
    while (!go) usleep(100);
    close_handle(new_thread(0));
}

static volatile int collected;
static void collects(void) {
    while (!first.has_it) usleep(100);
    suspend(game.h);
    get_context(game.h, ctx);
    while (!second.has_it) usleep(100);
    resume(game.h);
    collected = 1;
}

static void waiting_for_the_lock(void) {
    enum { A_MOMENT = 50000 };
    player_thread collector;
    pthread_t one, two;
    go = 0;
    start(&game, creates_a_thread);
    start(&collector, collects);
    pthread_create(&one, NULL, holds_the_lock, &first);
    while (!first.has_it) usleep(100);
    usleep(A_MOMENT);  // now the collector waits for the lock,
    pthread_create(&two, NULL, holds_the_lock, &second);
    usleep(A_MOMENT);  // then the second of the others,
    go = 1;
    usleep(A_MOMENT);  // then the game's thread
    first.let_go = 1;
    usleep(A_MOMENT);
    second.let_go = 1;
    bool went_on = SOON(collected);
    CHECK(went_on, "the collector waits for the lock for good");
    uint64_t lo, hi;
    if (!went_on) ph_stack_of(0, &lo, &hi);  // which wakes the next one
    pthread_join(one, NULL);
    pthread_join(two, NULL);
    finish(&collector);
    finish(&game);
}

// ---- a thread's record goes with its last reference ----------------------------------------------------------------
// Each record has a semaphore of its own, so one that stays shows among the process's port names.
static int port_names(void) {
    mach_port_name_array_t names;
    mach_port_type_array_t types;
    mach_msg_type_number_t n = 0, n_types = 0;
    if (mach_port_names(mach_task_self(), &names, &n, &types, &n_types)) return -1;
    vm_deallocate(mach_task_self(), (vm_address_t)names, n * sizeof *names);
    vm_deallocate(mach_task_self(), (vm_address_t)types, n_types * sizeof *types);
    return (int)n;
}

// Every other thread is gone, and the names of its ports with it: only a moment after its last code and pthread_join.
static bool alone(void) {
    struct proc_taskinfo info;
    return proc_pidinfo(getpid(), PROC_PIDTASKINFO, 0, &info, sizeof info) == sizeof info && info.pti_threadnum == 1;
}

enum { LAPS = 50000 };
static HANDLE theirs;
static int lap;
static void *comes_and_goes(void *p) {  // as if a new thread of the player's called into the DLL and ended, each time
    for (int i = 1; i <= LAPS; i++) {
        ph_thread *self = ph_adopt_thread();
        HANDLE h = NULL;
        duplicate(PSEUDO_PROCESS, PSEUDO_THREAD, PSEUDO_PROCESS, &h, 0, FALSE, 2);
        __atomic_store_n(&theirs, h, __ATOMIC_RELEASE);
        while (__atomic_load_n(&lap, __ATOMIC_ACQUIRE) < i) {}
        ph_foreign_thread_exit(self);
    }
    return p;
}

static void no_record_stays(void) {
    pthread_t pt;
    CHECK(SOON(alone()), "threads of the tests before still run");
    int before = port_names();
    pthread_create(&pt, NULL, comes_and_goes, NULL);
    for (int i = 1; i <= LAPS; i++) {
        HANDLE h;
        while (!(h = __atomic_exchange_n(&theirs, NULL, __ATOMIC_ACQ_REL))) {}
        __atomic_store_n(&lap, i, __ATOMIC_RELEASE);
        for (volatile int k = 0; k < i % 200; k++) {}  // its last handle is closed at any point of its way out
        close_handle(h);
    }
    pthread_join(pt, NULL);
    CHECK(SOON(alone()), "the thread still runs");
    int left = port_names() - before;
    CHECK(left == 0, "the records of %d of %d ended threads of the player's are left", left, LAPS);

    for (int i = 0; i < 200; i++) close_handle(new_thread(0));
    CHECK(SOON(port_names() == before), "the records of %d of 200 ended threads of the DLL's are left",
          port_names() - before);
    HANDLE none = create_thread(NULL, 1ull << 60, (uint64_t)image + START, NULL, 0, NULL);  // no room for its stack
    CHECK(!none && ph_get_last_error() == ERROR_NOT_ENOUGH_MEMORY, "a thread with a stack of 2^60 bytes");
    CHECK(port_names() == before, "the record of a thread that never ran is left");
}

int main(void) {
    setvbuf(stdout, NULL, _IOLBF, 0);
    ph_game.base = image, ph_game.size = SIZE, ph_game.path = "/Game/GameAssembly.dll";
    ph_teb_global_init();
    lift_init();
    ph_adopt_thread();
    create_thread = import("CreateThread"), duplicate = import("DuplicateHandle"), close_handle = import("CloseHandle");
    suspend = import("SuspendThread"), resume = import("ResumeThread"), get_context = import("GetThreadContext");
    virtual_alloc = import("VirtualAlloc"), virtual_free = import("VirtualFree");
    virtual_query = import("VirtualQuery"), virtual_protect = import("VirtualProtect");
    a_wait_goes_on();
    it_stands_still();
    the_collector_finds_its_registers();
    before_its_first_code();
    whatever_they_are_doing();
    while_they_get_memory(windows_memory, 6, 1000);
    while_they_get_memory(all_locks_of_malloc, 1, 1);
    while_a_call_is_refused();
    waiting_for_the_lock();
    no_record_stays();
    printf("%d checks, %d failed\n", checks, failed);
    return failed != 0;
}
