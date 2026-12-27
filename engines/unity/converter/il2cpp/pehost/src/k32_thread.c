// Threads: CreateThread, thread handles, and SuspendThread/GetThreadContext for the garbage collector's
// stop-the-world.
//
// A thread is stopped with thread_suspend, as the collector in Unity's own Mac builds does it, not with a signal in
// whose handler it waits: a signal breaks off what the thread waits for in the kernel, and CoreAudio's thread never
// recovers from that. The collector stops that thread too once a script has handled sound on it (OnAudioFilterRead;
// NatsunoAto's lip sync), and the first collection after that left 2 to 4% of the sound until the game was restarted.
//
// arm64: DLL code runs as lifted C, with the guest's stack (what its rsp points into) separate from the host stack the
// C runs on. Each thread gets one mapping: guest stack on top, host stack below it, so the range from a suspended
// thread's host sp up to its guest stack top covers both, and the collector, scanning [Rsp, StackBase), sees the
// pointers lifted code holds in host registers (GetThreadContext puts them below that sp) and host frames as well as
// the guest frames.
#include "pehost.h"

#include <errno.h>
#include <mach/mach.h>
#include <pthread.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <unistd.h>

#define CREATE_SUSPENDED 0x4
#define DLL_PROCESS_ATTACH 1
#define DLL_THREAD_ATTACH 2
#define DLL_THREAD_DETACH 3

struct ph_thread {
    ph_handle h;
    pthread_t pt;
    thread_t port;  // 0 until the thread runs
    DWORD tid;
    DWORD WINAPI (*start)(void *);
    void *param;
    DWORD exit_code;
    ph_teb *teb;  // set (with thread_lock held) while the thread can run DLL code, and SuspendThread stop it
    uint64_t stack_lo, stack_hi;
    int suspend_count;
    bool stopped;                 // by thread_suspend
    volatile int start_gate;      // 0: suspended before its first DLL code (CREATE_SUSPENDED), waiting for resume
    semaphore_t resume;
    uint64_t guest_lo, guest_hi;  // arm64: the guest stack (stack_lo/stack_hi span host and guest stacks)
    bool foreign;                 // a thread the DLL did not create (the player's), adopted on its first call
#if PH_NATIVE
    const cpu_t *cpu;             // its guest registers, while teb is set
#endif
    WCHAR *description;
    ph_thread *next;
};

static ph_thread *threads;
static pthread_mutex_t thread_lock = PTHREAD_MUTEX_INITIALIZER;
static DWORD next_tid = 0x100;

// Takes thread_lock, and never waits for it in the kernel: unlocking wakes one of those that wait there. When the
// collector had stopped just that one, nobody woke the others, the collector among them, and the game stood still for
// good.
static void lock_threads(void) {
    while (pthread_mutex_trylock(&thread_lock)) usleep(50);
}
extern void ph_signal_stack(void);
extern void ph_dll_notify(DWORD reason);  // main.c: TLS callbacks + DllMain for thread attach/detach

DWORD ph_thread_id_of(ph_thread *t) { return t->tid; }

// The stack the DLL sees (TEB StackBase/StackLimit).
void ph_thread_stack(ph_thread *t, uint64_t *lo, uint64_t *hi) {
#if PH_NATIVE
    *lo = t->stack_lo, *hi = t->guest_hi;
#else
    *lo = t->stack_lo, *hi = t->stack_hi;
#endif
}

#if PH_NATIVE
#define HOST_STACK (64u << 20)  // lifted C nests one C frame per guest call: generous, and only touched pages count
static bool stack_attr(pthread_attr_t *attr, ph_thread *t, size_t guest_size) {
    size_t page = 0x4000, guard = page;
    guest_size = (guest_size + page - 1) & ~(page - 1);
    uint8_t *m = mmap(NULL, guard + HOST_STACK + guest_size, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANON, -1, 0);
    if (m == MAP_FAILED) return false;
    mprotect(m, guard, PROT_NONE);
    pthread_attr_setstack(attr, m + guard, HOST_STACK);
    t->guest_lo = (uint64_t)m + guard + HOST_STACK;
    t->guest_hi = t->guest_lo + guest_size;
    return true;  // the mapping is not freed: a thread cannot unmap the stack it exits on (few threads; fine for now)
}
#endif
DWORD ph_current_thread_id(void) {
    ph_teb *teb = ph_current_teb();
    return teb && teb->thread ? teb->thread->tid : 0;
}

void ph_for_each_teb(void (*fn)(ph_teb *, void *), void *arg) {
    lock_threads();
    for (ph_thread *t = threads; t; t = t->next)
        if (t->teb) fn(t->teb, arg);
    pthread_mutex_unlock(&thread_lock);
}

bool ph_stack_of(uint64_t addr, uint64_t *low, uint64_t *high) {
    bool found = false;
    lock_threads();
    for (ph_thread *t = threads; t; t = t->next)
        if (addr >= t->stack_lo && addr < t->stack_hi) {
            *low = t->stack_lo, *high = t->stack_hi;
            found = true;
            break;
        }
    pthread_mutex_unlock(&thread_lock);
    return found;
}

static void thread_close(ph_handle *h) {
    ph_thread *t = (ph_thread *)h;
    lock_threads();
    for (ph_thread **pp = &threads; *pp; pp = &(*pp)->next)
        if (*pp == t) { *pp = t->next; break; }
    pthread_mutex_unlock(&thread_lock);
    semaphore_destroy(mach_task_self(), t->resume);
    if (t->port) mach_port_deallocate(mach_task_self(), t->port);
    free(t->description);
    free(t);
}

static ph_thread *thread_new(void) {
    ph_thread *t = calloc(1, sizeof *t);
    t->h.kind = H_THREAD;
    t->h.close = thread_close;
    semaphore_create(mach_task_self(), &t->resume, SYNC_POLICY_FIFO, 0);
    lock_threads();
    t->tid = next_tid;
    next_tid += 4;
    t->next = threads;
    threads = t;
    pthread_mutex_unlock(&thread_lock);
    return t;
}

// The calling thread has all that DLL code needs, and SuspendThread can stop it.
static void thread_ready(ph_thread *t) {
    ph_teb *teb = ph_thread_attach(t);
#if PH_NATIVE
    t->cpu = ph_cpu_self();
#endif
    lock_threads();
    t->port = mach_thread_self();  // given back in thread_close: until then no other thread gets the name
    t->teb = teb;
    pthread_mutex_unlock(&thread_lock);
}

// The calling thread has run its last DLL code: nothing stops it any more, and its TEB and guest registers can go.
void ph_thread_over(ph_thread *t) {
    lock_threads();
    t->teb = NULL;
    pthread_mutex_unlock(&thread_lock);
}

// A thread pehost did not start (GameAssembly.dylib: the player's threads), on its first call into the DLL. The TEB's
// stack is the thread's native stack, which also holds its guest stack (lib.c).
ph_thread *ph_adopt_thread(void) {
    ph_thread *t = thread_new();
    ph_ref(&t->h);  // the running thread's own reference (given back by ph_foreign_thread_exit)
    t->start_gate = 1;
    t->foreign = true;
    t->pt = pthread_self();
    t->stack_hi = (uint64_t)pthread_get_stackaddr_np(t->pt);
    t->stack_lo = t->stack_hi - pthread_get_stacksize_np(t->pt);
    t->guest_lo = t->stack_lo, t->guest_hi = t->stack_hi;
    thread_ready(t);
    return t;
}

bool ph_thread_is_foreign(ph_thread *t) { return t->foreign; }
void ph_thread_native_stack(ph_thread *t, uint64_t *lo, uint64_t *hi) { *lo = t->stack_lo, *hi = t->stack_hi; }

ph_teb *ph_thread_teb(ph_thread *t) { return t->teb; }

// The thread's last act (lib.c): FLS callbacks; its TEB freed.
void ph_foreign_thread_exit(ph_thread *t) {
    ph_thread_detach();
    ph_unref(&t->h);
}

static void thread_register_self(ph_thread *t) {
    t->pt = pthread_self();
    t->stack_hi = (uint64_t)pthread_get_stackaddr_np(t->pt);
    t->stack_lo = t->stack_hi - pthread_get_stacksize_np(t->pt);
#if PH_NATIVE
    if (t->guest_hi != t->stack_hi + (t->guest_hi - t->guest_lo)) ph_fatal("thread stack layout");
    t->stack_hi = t->guest_hi;
#endif
    thread_ready(t);
    ph_signal_stack();
}

// The process's first thread: x86_64 runs fn on the main thread; arm64 runs it on a new thread with the stack layout
// above (guest stack of guest_size) and waits for it.
static void *(*main_fn)(void *);
static void *main_thread_start(void *arg) {
    ph_thread *t = arg;
    thread_register_self(t);
    return main_fn(NULL);
}

void ph_run_main_thread(void *(*fn)(void *), size_t guest_size) {
    ph_thread *t = thread_new();
    ph_ref(&t->h);  // never given back
    t->start_gate = 1;
    main_fn = fn;
#if PH_NATIVE
    pthread_attr_t attr;
    pthread_attr_init(&attr);
    if (!stack_attr(&attr, t, guest_size)) ph_fatal("cannot allocate the main thread's stacks");
    pthread_t pt;
    if (pthread_create(&pt, &attr, main_thread_start, t)) ph_fatal("cannot start the main thread");
    pthread_attr_destroy(&attr);
    pthread_join(pt, NULL);
#else
    (void)guest_size;
    main_thread_start(t);
#endif
}

static void *thread_main(void *arg) {
    ph_thread *t = arg;
    thread_register_self(t);
    while (!__atomic_load_n(&t->start_gate, __ATOMIC_ACQUIRE)) semaphore_wait(t->resume);
    ph_dll_notify(DLL_THREAD_ATTACH);
    t->exit_code = GCALL(t->start, t->param);
    ph_dll_notify(DLL_THREAD_DETACH);
#if PH_NATIVE
    ph_native *native = ph_native_self();
    ph_thread_detach();
    ph_native_free(native);
#else
    ph_thread_detach();
#endif
    ph_unref(&t->h);
    return NULL;
}

WIN("KERNEL32.dll", HANDLE, CreateThread, void *sa, SIZE_T stack, DWORD WINAPI (*start)(void *), void *param,
    DWORD flags, DWORD *tid) {
    (void)sa;
    ph_thread *t = thread_new();
    t->start = start;
    t->param = param;
    HANDLE h = ph_handle_new(&t->h);
    ph_ref(&t->h);  // the running thread's own reference
    if (flags & CREATE_SUSPENDED) t->suspend_count = 1;
    else t->start_gate = 1;
    if (tid) *tid = t->tid;
    pthread_attr_t attr;
    pthread_attr_init(&attr);
    pthread_attr_setdetachstate(&attr, PTHREAD_CREATE_DETACHED);
    size_t size = stack < (1 << 20) ? (1 << 20) : (stack + 0xfff) & ~(size_t)0xfff;
#if PH_NATIVE
    int err = stack_attr(&attr, t, size) ? pthread_create(&t->pt, &attr, thread_main, t) : ENOMEM;
#else
    pthread_attr_setstacksize(&attr, size);
    int err = pthread_create(&t->pt, &attr, thread_main, t);
#endif
    pthread_attr_destroy(&attr);
    TRACE("CreateThread(start=%p, flags=0x%x) -> tid 0x%x", (void *)start, flags, t->tid);
    if (err) {
        ph_unref(&t->h);  // it never ran
        ph_handle_close(h);
        ph_set_last_error(ERROR_NOT_ENOUGH_MEMORY);
        return NULL;
    }
    return h;
}

static ph_thread *current_thread(void) { return ph_current_teb()->thread; }

static ph_thread *thread_from(HANDLE h) {
    if (h == PSEUDO_THREAD) return current_thread();
    return (ph_thread *)ph_handle_get(h, H_THREAD);
}

WIN("KERNEL32.dll", HANDLE, GetCurrentThread, void) { return PSEUDO_THREAD; }
WIN("KERNEL32.dll", DWORD, GetCurrentThreadId, void) { return ph_current_thread_id(); }
WIN("KERNEL32.dll", HANDLE, GetCurrentProcess, void) { return PSEUDO_PROCESS; }
WIN("KERNEL32.dll", DWORD, GetCurrentProcessId, void) { return (DWORD)getpid(); }
WIN("KERNEL32.dll", BOOL, SetThreadPriority, HANDLE h, int priority) { (void)h, (void)priority; return TRUE; }
WIN("KERNEL32.dll", int, GetThreadPriority, HANDLE h) { (void)h; return 0; }

WIN("KERNEL32.dll", HRESULT, SetThreadDescription, HANDLE h, LPCWSTR name) {
    ph_thread *t = thread_from(h);
    if (!t) return E_FAIL;
    size_t n = ph_wcslen(name);
    WCHAR *copy = malloc((n + 1) * 2);
    memcpy(copy, name, (n + 1) * 2);
    free(t->description);
    t->description = copy;
    if (t == current_thread()) {
        char *u = ph_utf16_to_utf8(name, -1);
        pthread_setname_np(u);
        free(u);
    }
    return 0;
}

WIN("KERNEL32.dll", HRESULT, GetThreadDescription, HANDLE h, WCHAR **out) {
    ph_thread *t = thread_from(h);
    if (!t) return E_FAIL;
    size_t n = t->description ? ph_wcslen(t->description) : 0;
    *out = calloc(n + 1, 2);  // freed by LocalFree (free)
    if (n) memcpy(*out, t->description, n * 2);
    return 0;
}

WIN("KERNEL32.dll", BOOL, DuplicateHandle, HANDLE src_proc, HANDLE src, HANDLE dst_proc, HANDLE *dst, DWORD access,
    BOOL inherit, DWORD options) {
    (void)src_proc, (void)dst_proc, (void)access, (void)inherit;
    HANDLE out;
    if (src == PSEUDO_THREAD) {
        ph_thread *t = current_thread();
        out = ph_handle_new(&t->h);
    } else if (src == PSEUDO_PROCESS) {
        out = PSEUDO_PROCESS;
    } else {
        out = ph_handle_dup(src);
        if (!out) return FALSE;
        if (options & 1) ph_handle_close(src);  // DUPLICATE_CLOSE_SOURCE
    }
    if (dst) *dst = out;
    return TRUE;
}

WIN("KERNEL32.dll", BOOL, CloseHandle, HANDLE h) {
    if (h == PSEUDO_PROCESS || h == PSEUDO_THREAD) return TRUE;
    return ph_handle_close(h);
}

// ---- suspension ----------------------------------------------------------------------------------------------------
WIN("KERNEL32.dll", DWORD, SuspendThread, HANDLE h) {
    ph_thread *t = thread_from(h);
    if (!t) return (DWORD)-1;
    if (t == current_thread()) ph_fatal("SuspendThread on the current thread is not supported");
    kern_return_t err = KERN_SUCCESS;
    lock_threads();  // held until it has stopped: so no stopped thread holds it
    int prev = t->suspend_count++;
    if (prev == 0 && t->teb) {
        for (;;) {
            do err = thread_suspend(t->port);
            while (err == KERN_ABORTED);
            t->teb->stop_here = !err && t->teb->in_lock;
            if (!t->teb->stop_here) break;
            thread_resume(t->port);  // it goes on until it is out of the lock (ph_unlock)
            usleep(20);
        }
        t->stopped = !err;
    } else if (prev == 0 && !t->port) {
        t->start_gate = 0;  // it is still on its way to its first DLL code
    }
    pthread_mutex_unlock(&thread_lock);
    if (err) ph_log("SuspendThread: thread_suspend failed: %s", mach_error_string(err));
    return (DWORD)prev;
}

WIN("KERNEL32.dll", DWORD, ResumeThread, HANDLE h) {
    ph_thread *t = thread_from(h);
    if (!t) return (DWORD)-1;
    lock_threads();
    int prev = t->suspend_count;
    if (prev > 0) t->suspend_count--;
    if (prev == 1 && t->stopped) {
        t->stopped = false;
        thread_resume(t->port);
    } else if (prev == 1 && !t->start_gate) {
        __atomic_store_n(&t->start_gate, 1, __ATOMIC_RELEASE);
        semaphore_signal(t->resume);
    }
    pthread_mutex_unlock(&thread_lock);
    return (DWORD)prev;
}

static void get_state(ph_thread *t, thread_state_flavor_t flavor, void *state, mach_msg_type_number_t count) {
    kern_return_t err;
    do err = thread_get_state(t->port, flavor, state, &count);
    while (err == KERN_ABORTED);
    if (err) ph_fatal("thread_get_state failed: %s", mach_error_string(err));
}

// The registers of a stopped thread, as a CONTEXT.
static void stopped_context(ph_thread *t, uint8_t *ctx) {
#if PH_NATIVE
    // The guest registers as last synced to cpu_t, and Rsp = where the host registers now lie: on the thread's own
    // stack, below its sp and the 128 bytes there that a function may use as they are. All its frames lie between them
    // and the guest stack above (see the top of this file).
    struct { arm_thread_state64_t x; arm_neon_state64_t v; } host;
    get_state(t, ARM_THREAD_STATE64, &host.x, ARM_THREAD_STATE64_COUNT);
    get_state(t, ARM_NEON_STATE64, &host.v, ARM_NEON_STATE64_COUNT);
    uint64_t below = (arm_thread_state64_get_sp(host.x) - 128 - sizeof host) & ~15ull;
    memcpy((void *)below, &host, sizeof host);
    memcpy(ctx + 0x78, t->cpu->r, 8 * 16);
    memcpy(ctx + 0x78 + 8 * 4, &below, 8);
    memcpy(ctx + 0xf8, &t->cpu->rip, 8);
    memcpy(ctx + 0x1a0, t->cpu->x, 16 * 16);
#else
    x86_thread_state64_t ss;
    x86_float_state64_t fs;
    get_state(t, x86_THREAD_STATE64, &ss, x86_THREAD_STATE64_COUNT);
    get_state(t, x86_FLOAT_STATE64, &fs, x86_FLOAT_STATE64_COUNT);
    uint64_t regs[16] = {ss.__rax, ss.__rcx, ss.__rdx, ss.__rbx, ss.__rsp, ss.__rbp, ss.__rsi, ss.__rdi,
                         ss.__r8,  ss.__r9,  ss.__r10, ss.__r11, ss.__r12, ss.__r13, ss.__r14, ss.__r15};
    memcpy(ctx + 0x78, regs, sizeof regs);
    memcpy(ctx + 0xf8, &ss.__rip, 8);
    uint32_t eflags = (uint32_t)ss.__rflags;
    memcpy(ctx + 0x44, &eflags, 4);
    memcpy(ctx + 0x100, &fs.__fpu_fcw, 512);  // FXSAVE area: XMM registers at +0xa0 -> CONTEXT 0x1a0
    memcpy(ctx + 0x34, &fs.__fpu_mxcsr, 4);
#endif
}

WIN("KERNEL32.dll", BOOL, GetThreadContext, HANDLE h, uint8_t *ctx) {
    ph_thread *t = thread_from(h);
    if (!t) return FALSE;
    if (t == current_thread()) ph_fatal("GetThreadContext on the current thread is not supported");
    if (!t->suspend_count) { ph_set_last_error(ERROR_INVALID_PARAMETER); return FALSE; }
    memset(ctx + 0x34, 0, 0x4d0 - 0x34);  // all from MxCsr on; before it: ContextFlags, the caller's
    if (t->stopped) stopped_context(t, ctx);  // else it runs no DLL code: not yet, or no more
    return TRUE;
}

#if PH_NATIVE
#include "bridges/k32_thread.inc"  // generated by tools/gen_bridges.py
#endif
