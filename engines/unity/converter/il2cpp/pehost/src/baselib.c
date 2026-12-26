// baselib.dll: Unity's platform layer as the Windows IL2CPP runtime imports it (the 18 imports seen so far, 2 of them
// data; Unity 2022.3 adds the system semaphores). Built on the same macOS primitives Unity's Mac baselib uses
// (os_sync_wait_on_address, CLOCK_UPTIME_RAW, sched_yield).
#include "pehost.h"

#if defined(__x86_64__)
#include <cpuid.h>
#endif
#include <sched.h>
#include <stdatomic.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>

#define DLL "baselib.dll"
#define NS "@il2cpp_baselib@@"

extern bool ph_futex_wait(volatile uint32_t *addr, uint32_t expected, uint32_t timeout_ms);
extern void ph_futex_wake(volatile uint32_t *addr, bool all);
extern HMODULE ph_module_lookup(const char *name);
extern void *ph_module_proc(HMODULE h, const char *name);

// Baselib_ErrorState: sourceLocation (24 bytes), nativeErrorCode +24, extraInformation +32, code +40 (int32),
// nativeErrorCodeType +44 (u8), extraInformationType +45 (u8).
static void set_error(uint8_t *state, uint32_t code) {
    if (!state) return;
    uint32_t cur;
    memcpy(&cur, state + 40, 4);
    if (cur) return;
    memset(state, 0, 48);
    memcpy(state + 40, &code, 4);
}
#define FailedToOpenDynamicLibrary 0x06000000u
#define FunctionNotFound 0x06000001u

static const double tick_to_ns = 1.0;
PH_REGISTER(DLL, "?Baselib_Timer_TickToNanosecondsConversionFactor" NS "3NB", 0, &tick_to_ns)

static int32_t cpuid_array[4][4];
PH_REGISTER(DLL, "?Detail_Baselib_Cpu_FeatureData_CpuIdArray" NS "3QBUDetail_Baselib_Cpu_FeatureData_CpuId@1@B", 0,
            cpuid_array)

__attribute__((constructor)) static void fill_cpuid(void) {
    unsigned leaves[4] = {0, 1, 7, 0x80000001};
    for (int i = 0; i < 4; i++) {
        unsigned a = 0, b = 0, c = 0, d = 0;
#if PH_X86
        __cpuid_count(leaves[i], 0, a, b, c, d);
#else
        extern void ph_cpuid(uint32_t leaf, uint32_t sub, uint32_t out[4]);  // native.c: what lifted code supports
        uint32_t r[4];
        ph_cpuid(leaves[i], 0, r);
        a = r[0], b = r[1], c = r[2], d = r[3];
#endif
        cpuid_array[i][0] = (int32_t)a, cpuid_array[i][1] = (int32_t)b;
        cpuid_array[i][2] = (int32_t)c, cpuid_array[i][3] = (int32_t)d;
    }
}

WIN_AS(DLL, "?Baselib_Timer_GetHighPrecisionTimerTicks" NS "YA_KXZ", uint64_t, Baselib_Timer_GetHighPrecisionTimerTicks,
       void) {
    return clock_gettime_nsec_np(CLOCK_UPTIME_RAW);
}

WIN_AS(DLL, "?Baselib_Thread_YieldExecution" NS "YAXXZ", void, Baselib_Thread_YieldExecution, void) { sched_yield(); }

WIN_AS(DLL, "?Baselib_Thread_GetCurrentThreadId" NS "YA_JXZ", intptr_t, Baselib_Thread_GetCurrentThreadId, void) {
    return (intptr_t)ph_current_thread_id();
}

WIN_AS(DLL, "?Baselib_SystemFutex_Wait" NS "YAXPEAHHI@Z", void, Baselib_SystemFutex_Wait, int32_t *addr,
       int32_t expected, uint32_t timeout_ms) {
    ph_futex_wait((volatile uint32_t *)addr, (uint32_t)expected, timeout_ms);
}

WIN_AS(DLL, "?Baselib_SystemFutex_Notify" NS "YAXPEAHIW4Baselib_WakeupFallbackStrategy@1@@Z", void,
       Baselib_SystemFutex_Notify, int32_t *addr, uint32_t count, int strategy) {
    (void)strategy;
    ph_futex_wake((volatile uint32_t *)addr, count > 1);
}

// System semaphores (Unity 2022.3's Windows runtime builds its Baselib_Semaphore on them): a token count the waiters
// sleep on with os_sync_wait_on_address. Baselib_SystemSemaphore_Handle is a struct holding one pointer, passed and
// returned like one. CreateInplace leaves the caller's buffer alone: baselib allows a platform to treat it as Create.
typedef struct {
    _Atomic uint32_t tokens;   // what the waiters wait on
    _Atomic uint32_t waiters;  // so Release only wakes when someone sleeps
} system_semaphore;
#define SEMAPHORE_MAX_COUNT 0x7fffffffu  // Baselib_SystemSemaphore_MaxCount: tokens past it are dropped

static bool semaphore_take(system_semaphore *s) {
    uint32_t n = atomic_load(&s->tokens);
    while (n)
        if (atomic_compare_exchange_weak(&s->tokens, &n, n - 1)) return true;
    return false;
}

// Waits up to timeout_ms for a token (UINT32_MAX, 49.7 days: no limit).
static bool semaphore_acquire(system_semaphore *s, uint32_t timeout_ms) {
    uint64_t deadline = clock_gettime_nsec_np(CLOCK_UPTIME_RAW) + (uint64_t)timeout_ms * 1000000ull;
    for (;;) {
        if (semaphore_take(s)) return true;
        uint32_t wait_ms = timeout_ms;
        if (timeout_ms != UINT32_MAX) {
            uint64_t now = clock_gettime_nsec_np(CLOCK_UPTIME_RAW);
            if (now >= deadline) return false;
            wait_ms = (uint32_t)((deadline - now + 999999) / 1000000);
        }
        atomic_fetch_add(&s->waiters, 1);
        ph_futex_wait((volatile uint32_t *)&s->tokens, 0, wait_ms);  // returns at once if a token came meanwhile
        atomic_fetch_sub(&s->waiters, 1);
    }
}

WIN_AS(DLL, "?Baselib_SystemSemaphore_CreateInplace" NS "YA?AUBaselib_SystemSemaphore_Handle@1@PEAX@Z", void *,
       Baselib_SystemSemaphore_CreateInplace, void *data) {
    (void)data;
    system_semaphore *s = calloc(1, sizeof *s);
    if (!s) ph_fatal("baselib: out of memory for a semaphore");
    return s;
}

WIN_AS(DLL, "?Baselib_SystemSemaphore_FreeInplace" NS "YAXUBaselib_SystemSemaphore_Handle@1@@Z", void,
       Baselib_SystemSemaphore_FreeInplace, system_semaphore *s) {
    free(s);
}

WIN_AS(DLL, "?Baselib_SystemSemaphore_Acquire" NS "YAXUBaselib_SystemSemaphore_Handle@1@@Z", void,
       Baselib_SystemSemaphore_Acquire, system_semaphore *s) {
    semaphore_acquire(s, UINT32_MAX);
}

WIN_AS(DLL, "?Baselib_SystemSemaphore_TryAcquire" NS "YA_NUBaselib_SystemSemaphore_Handle@1@@Z", bool,
       Baselib_SystemSemaphore_TryAcquire, system_semaphore *s) {
    return semaphore_take(s);
}

WIN_AS(DLL, "?Baselib_SystemSemaphore_TryTimedAcquire" NS "YA_NUBaselib_SystemSemaphore_Handle@1@I@Z", bool,
       Baselib_SystemSemaphore_TryTimedAcquire, system_semaphore *s, uint32_t timeout_ms) {
    return semaphore_acquire(s, timeout_ms);
}

WIN_AS(DLL, "?Baselib_SystemSemaphore_Release" NS "YAXUBaselib_SystemSemaphore_Handle@1@I@Z", void,
       Baselib_SystemSemaphore_Release, system_semaphore *s, uint32_t count) {
    uint32_t n = atomic_load(&s->tokens), to;
    do to = count > SEMAPHORE_MAX_COUNT - n ? SEMAPHORE_MAX_COUNT : n + count;
    while (!atomic_compare_exchange_weak(&s->tokens, &n, to));
    if (to != n && atomic_load(&s->waiters)) ph_futex_wake((volatile uint32_t *)&s->tokens, to - n > 1);
}

WIN_AS(DLL, "?Baselib_ErrorState_Explain" NS "YAIPEBUBaselib_ErrorState@1@QEADIW4Baselib_ErrorState_ExplainVerbosity@1@@Z",
       uint32_t, Baselib_ErrorState_Explain, const uint8_t *state, char *buf, uint32_t len, int verbosity) {
    (void)verbosity;
    uint32_t code = 0;
    if (state) memcpy(&code, state + 40, 4);
    int n = snprintf(buf, buf ? len : 0, "baselib error 0x%08x (pehost)", code);
    return (uint32_t)n + 1;
}

// Dynamic libraries: GameAssembly itself, the stand-in system DLLs and Steam (steam_api64: the app's Mac
// libsteam_api.dylib, steam.c) can be opened; other Windows plugin DLLs can't.
WIN_AS(DLL, "?Baselib_DynamicLibrary_OpenUtf16" NS "YA?AUBaselib_DynamicLibrary_Handle@1@PEBGPEAUBaselib_ErrorState@1@@Z",
       intptr_t, Baselib_DynamicLibrary_OpenUtf16, const WCHAR *path, uint8_t *state) {
    char *u = ph_utf16_to_utf8(path, -1);
    HMODULE h = path ? ph_module_lookup(u) : ph_fake_exe_base();
    ph_log("baselib: open library %s -> %s", u ? u : "(main program)", h ? "ok" : "not available");
    free(u);
    if (!h) { set_error(state, FailedToOpenDynamicLibrary); return -100; }
    return (intptr_t)h;
}

WIN_AS(DLL, "?Baselib_DynamicLibrary_FromNativeHandle" NS "YA?AUBaselib_DynamicLibrary_Handle@1@_KIPEAUBaselib_ErrorState@1@@Z",
       intptr_t, Baselib_DynamicLibrary_FromNativeHandle, uint64_t handle, uint32_t type, uint8_t *state) {
    (void)type, (void)state;
    return (intptr_t)handle;
}

WIN_AS(DLL, "?Baselib_DynamicLibrary_GetFunction" NS "YAPEAXUBaselib_DynamicLibrary_Handle@1@PEBDPEAUBaselib_ErrorState@1@@Z",
       void *, Baselib_DynamicLibrary_GetFunction, intptr_t handle, const char *name, uint8_t *state) {
    void *f = ph_module_proc((HMODULE)handle, name);
    if (!f) set_error(state, FunctionNotFound);
    return f;
}

WIN_AS(DLL, "?Baselib_DynamicLibrary_Close" NS "YAXUBaselib_DynamicLibrary_Handle@1@@Z", void,
       Baselib_DynamicLibrary_Close, intptr_t handle) {
    (void)handle;
}

#if PH_NATIVE
#include "bridges/baselib.inc"  // generated by tools/gen_bridges.py
#endif
