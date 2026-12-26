// pehost's baselib system semaphores called as Unity 2022.3's Windows IL2CPP runtime calls them
// (test_il2cpp.PehostRuntimeTests). Built with pehost's runtime sources. Prints "N checks, F failed".
#include "pehost.h"

#include <pthread.h>
#include <sched.h>
#include <stdatomic.h>
#include <stdio.h>
#include <string.h>
#include <time.h>

void ph_dll_notify(DWORD reason) { (void)reason; }  // lib.c's: no DLL is loaded here

#define NS "@il2cpp_baselib@@"
typedef void *(*create_fn)(void *);
typedef void (*handle_fn)(void *);
typedef bool (*try_fn)(void *);
typedef bool (*timed_fn)(void *, uint32_t);
typedef void (*release_fn)(void *, uint32_t);
static create_fn create;
static handle_fn acquire, free_inplace;
static try_fn try_acquire;
static timed_fn timed_acquire;
static release_fn release;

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

static void *host(const char *name) {
    const ph_export *e = ph_find_export("baselib.dll", name, 0);
    if (!e) { printf("FAIL: %s is not exported\n", name); failed++; return NULL; }
    return e->host;
}

static uint64_t now_ms(void) { return clock_gettime_nsec_np(CLOCK_UPTIME_RAW) / 1000000; }

// Producers release PER_PRODUCER tokens one or a few at a time; consumers take them with each of the three acquires.
#define PRODUCERS 4
#define CONSUMERS 4
#define PER_PRODUCER 20000
static void *sem;
static _Atomic int taken, stop;

static void *producer(void *arg) {
    (void)arg;
    for (int i = 0; i < PER_PRODUCER;) {
        uint32_t n = (uint32_t)(i % 3 == 0 ? 3 : 1);
        if (i + (int)n > PER_PRODUCER) n = 1;
        release(sem, n);
        i += (int)n;
    }
    return NULL;
}

static void *consumer(void *arg) {
    int kind = (int)(intptr_t)arg % 3;
    while (!atomic_load(&stop)) {
        bool got = kind == 0 ? (acquire(sem), true) : kind == 1 ? try_acquire(sem) : timed_acquire(sem, 5);
        if (got && atomic_fetch_add(&taken, 1) + 1 == PRODUCERS * PER_PRODUCER) atomic_store(&stop, 1);
    }
    return NULL;
}

int main(void) {
    create = (create_fn)host("?Baselib_SystemSemaphore_CreateInplace" NS
                             "YA?AUBaselib_SystemSemaphore_Handle@1@PEAX@Z");
    free_inplace = (handle_fn)host("?Baselib_SystemSemaphore_FreeInplace" NS "YAXUBaselib_SystemSemaphore_Handle@1@@Z");
    acquire = (handle_fn)host("?Baselib_SystemSemaphore_Acquire" NS "YAXUBaselib_SystemSemaphore_Handle@1@@Z");
    try_acquire = (try_fn)host("?Baselib_SystemSemaphore_TryAcquire" NS "YA_NUBaselib_SystemSemaphore_Handle@1@@Z");
    timed_acquire = (timed_fn)host("?Baselib_SystemSemaphore_TryTimedAcquire" NS
                                   "YA_NUBaselib_SystemSemaphore_Handle@1@I@Z");
    release = (release_fn)host("?Baselib_SystemSemaphore_Release" NS "YAXUBaselib_SystemSemaphore_Handle@1@I@Z");
    if (failed) { printf("%d checks, %d failed\n", checks, failed); return 1; }

    // The caller's buffer (Baselib_SystemSemaphore_PlatformSize bytes) is left as it was.
    uint8_t data[64];
    memset(data, 0xab, sizeof data);
    void *s = create(data);
    CHECK(s != NULL, "CreateInplace returned NULL");
    bool untouched = true;
    for (size_t i = 0; i < sizeof data; i++) untouched &= data[i] == 0xab;
    CHECK(untouched, "CreateInplace wrote into the caller's buffer");

    CHECK(!try_acquire(s), "a new semaphore has a token");
    CHECK(!timed_acquire(s, 0), "TryTimedAcquire(0) on an empty semaphore succeeded");
    uint64_t t = now_ms();
    CHECK(!timed_acquire(s, 60), "TryTimedAcquire(60) on an empty semaphore succeeded");
    uint64_t waited = now_ms() - t;
    CHECK(waited >= 55 && waited < 1000, "TryTimedAcquire(60) took %llu ms", (unsigned long long)waited);

    release(s, 2);
    CHECK(try_acquire(s), "first of 2 tokens");
    CHECK(timed_acquire(s, 0), "second of 2 tokens");
    CHECK(!try_acquire(s), "a third token after Release(2)");
    release(s, 1);
    acquire(s);  // returns at once
    CHECK(!try_acquire(s), "a token left after Acquire");

    // Tokens past Baselib_SystemSemaphore_MaxCount (INT32_MAX) are dropped.
    release(s, 0x7fffffffu);
    release(s, 5);
    int n = 0;
    while (n < 3 && try_acquire(s)) n++;
    CHECK(n == 3, "only %d tokens after Release(MaxCount)", n);
    free_inplace(s);

    // A waiter sleeping in Acquire is woken by Release from another thread.
    sem = create(data);
    pthread_t threads[PRODUCERS + CONSUMERS];
    for (int i = 0; i < CONSUMERS; i++) pthread_create(&threads[i], NULL, consumer, (void *)(intptr_t)i);
    for (int i = 0; i < PRODUCERS; i++) pthread_create(&threads[CONSUMERS + i], NULL, producer, NULL);
    for (int i = 0; i < PRODUCERS; i++) pthread_join(threads[CONSUMERS + i], NULL);
    t = now_ms();
    while (!atomic_load(&stop) && now_ms() - t < 10000) sched_yield();
    int total = PRODUCERS * PER_PRODUCER, before = atomic_load(&taken);
    CHECK(atomic_load(&stop) && before == total, "consumers took %d of %d tokens", before, total);
    atomic_store(&stop, 1);
    release(sem, CONSUMERS);  // let Acquire waiters out
    for (int i = 0; i < CONSUMERS; i++) pthread_join(threads[i], NULL);
    int left = 0;
    while (try_acquire(sem)) left++;
    CHECK(atomic_load(&taken) - before + left == CONSUMERS, "%d extra tokens taken, %d left of %d",
          atomic_load(&taken) - before, left, CONSUMERS);
    free_inplace(sem);

    printf("%d checks, %d failed\n", checks, failed);
    return failed != 0;
}
