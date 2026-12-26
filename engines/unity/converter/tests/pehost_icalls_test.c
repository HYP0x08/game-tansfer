// The engine functions the DLL calls (foreign.c): each gets the arguments the DLL passed, in Apple's calling
// convention, and the DLL gets the result (test_il2cpp.PehostRuntimeTests). Every function is called with its signature
// both through libffi and the way plan() chose. Built with pehost's runtime sources; foreign.c is included for its
// static functions. Prints "N checks, F failed".
#include "foreign.c"

void ph_dll_notify(DWORD reason) { (void)reason; }  // no DLL here (lib.c)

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

// ---- the engine's functions -------------------------------------------------------------------------------------------
static char got[1024];  // the arguments the last function got
static size_t len;
static void note(const char *fmt, ...) {
    va_list ap;
    va_start(ap, fmt);
    len += (size_t)vsnprintf(got + len, sizeof got - len, fmt, ap);
    va_end(ap);
}
#define P(v) note("%llx ", (unsigned long long)(uint64_t)(v));
#define I(v) note("%d ", (int)(v));
#define F(v) note("%a ", (double)(v));

typedef struct { float x, y, z; } vec3;
typedef struct { int32_t a, b; } pair;

static void f_none(void) { note("called"); }
static void *f_p_p(void *a) { P(a) return (char *)a + 1; }
static int32_t f_pi_i(void *a, int32_t b) { P(a) I(b) return b - 1; }
static bool f_pb_b(void *a, bool b) { P(a) I(b) return !b; }
static uint16_t f_ch_ch(uint16_t a, uint8_t b) { I(a) I(b) return (uint16_t)(a + 1); }
static int8_t f_sb_sb(int8_t a, int16_t b) { I(a) I(b) return (int8_t)(a - 1); }
static int16_t f_pppp_s(void *a, void *b, void *c, void *d) { P(a) P(b) P(c) P(d) return -5; }
static uint32_t f_u_u(uint32_t a) { P(a) return ~a; }
static uint64_t f_u64(uint64_t a, int64_t b) { P(a) P(b) return a ^ (uint64_t)b; }
static float f_p_f(void *a) { P(a) return -1.25f; }
static double f_p_d(void *a) { P(a) return 1e300; }
static float f_f_f(float a) { F(a) return a * 2; }
static void f_pf(void *a, float b) { P(a) F(b) }
static double f_mixed(void *a, float b, int32_t c, double d) { P(a) F(b) I(c) F(d) return d + c; }
static void f_ffffffi(float a, float b, float c, float d, float e, float f, int32_t g) {
    F(a) F(b) F(c) F(d) F(e) F(f) I(g)
}
static int32_t f_ten(void *a, int32_t b, void *c, bool d, int32_t e, void *f, uint8_t g, int32_t h, bool i, bool j,
                     int16_t k, void *l, int32_t m) {
    P(a) I(b) P(c) I(d) I(e) P(f) I(g) I(h) I(i) I(j) I(k) P(l) I(m)
    return 77;
}
static int32_t f_populate(void *a, void *b, void *c, int32_t d, int32_t e, float f, float g, int32_t h, bool i, bool j,
                          int32_t k, int32_t l, int32_t m, int32_t n, bool o, float p, float q, float r, float s,
                          bool t, void *u, void *v) {
    P(a) P(b) P(c) I(d) I(e) F(f) F(g) I(h) I(i) I(j) I(k) I(l) I(m) I(n) I(o) F(p) F(q) F(r) F(s) I(t) P(u) P(v)
    return -9;
}
static float f_floats(double a, float b, float c, float d, float e, float f, float g, double h, float i, float j,
                      double k, void *l, float m) {
    F(a) F(b) F(c) F(d) F(e) F(f) F(g) F(h) F(i) F(j) F(k) P(l) F(m)
    return m;
}
static vec3 f_struct(vec3 a, pair b, int32_t c) {
    F(a.x) F(a.y) F(a.z) I(b.a) I(b.b) I(c)
    return (vec3){a.z, a.y, a.x};
}
static void f_raises_depth(void *a) {
    P(a)
    CHECK(ph_cpu_self()->bridge_depth == 1, "not counted as a call from the DLL");
}

// ---- their signatures ------------------------------------------------------------------------------------------------
// p pointer, i int, u uint, b bool, y byte, c char, a sbyte, s short, l long, f float, d double, v void;
// V vec3 (by reference), W pair (in a register).
static ffi_type *vec3_fields[] = {&ffi_type_float, &ffi_type_float, &ffi_type_float, NULL};
static ffi_type *pair_fields[] = {&ffi_type_sint32, &ffi_type_sint32, NULL};
static ffi_type vec3_type = {0, 0, FFI_TYPE_STRUCT, vec3_fields}, pair_type = {0, 0, FFI_TYPE_STRUCT, pair_fields};

static ffi_type *type_of(char t, uint8_t *cls, uint32_t *size) {
    *cls = C_INT, *size = 8;
    switch (t) {
    case 'v': *cls = C_VOID, *size = 0; return &ffi_type_void;
    case 'i': *size = 4; return &ffi_type_sint32;
    case 'u': *size = 4; return &ffi_type_uint32;
    case 'b': case 'y': *size = 1; return &ffi_type_uint8;
    case 'a': *size = 1; return &ffi_type_sint8;
    case 'c': *size = 2; return &ffi_type_uint16;
    case 's': *size = 2; return &ffi_type_sint16;
    case 'l': return &ffi_type_sint64;
    case 'f': *cls = C_F32, *size = 4; return &ffi_type_float;
    case 'd': *cls = C_F64; return &ffi_type_double;
    case 'V': *cls = C_STRUCT, *size = 12; return &vec3_type;
    case 'W': *cls = C_STRUCT, *size = 8; return &pair_type;
    default: return &ffi_type_pointer;
    }
}

static sig *signature(const char *params, char ret) {
    sig *s = calloc(1, sizeof *s);
    s->name = params;
    for (; params[s->n]; s->n++) s->atypes[s->n] = type_of(params[s->n], &s->cls[s->n], &s->size[s->n]);
    s->rtype = type_of(ret, &s->rcls, &s->rsize);
    s->sret = s->rcls == C_STRUCT && !win_by_value(s->rsize);
    CHECK(ffi_prep_cif(&s->cif, FFI_DEFAULT_ABI, (unsigned)s->n, s->rtype, s->atypes) == FFI_OK, "cif %s", s->name);
    return s;
}

// ---- the DLL's side --------------------------------------------------------------------------------------------------
static _Alignas(16) uint64_t stack[256];
static uint64_t values[MAX_PARAMS];

// Calls fn as compiled Windows code does: the unused part of each register or stack slot holds something else.
static void from_dll(void (*run)(cpu_t *, const target *), uint64_t fn, const sig *s) {
    static const int regs[4] = {1, 2, 8, 9};
    cpu_t *c = ph_cpu_self();
    memset(stack, 0xa5, sizeof stack);
    for (int i = 0; i < 16; i++) c->r[i] = 0xa5a5a5a5a5a5a5a5, c->x[i] = (xmm_t){0xa5a5a5a5a5a5a5a5, 0xa5a5a5a5a5a5a5a5};
    uint64_t *rsp = stack + 99;
    rsp[0] = 0x1234;
    c->r[4] = (uint64_t)rsp;
    static vec3 result;
    int slot = 0;
    if (s->sret) c->r[regs[slot++]] = (uint64_t)&result;
    for (int i = 0; i < s->n; i++, slot++) {
        uint64_t v = 0xa5a5a5a5a5a5a5a5;
        memcpy(&v, &values[i], s->cls[i] == C_STRUCT && !win_by_value(s->size[i]) ? 8 : s->size[i]);
        if (slot >= 4) rsp[1 + slot] = v;
        else if (s->cls[i] == C_F32 || s->cls[i] == C_F64) c->x[slot][0] = v;
        else c->r[regs[slot]] = v;
    }
    len = 0;
    target t = {.run = run, .fn = fn, .sig = s};
    run(c, &t);
    CHECK(c->rip == 0x1234 && c->r[4] == (uint64_t)(rsp + 1), "%s: did not return", s->name);
    CHECK(!c->bridge_depth, "%s: still counted as running", s->name);
    if (s->sret) note("-> %a %a %a", result.x, result.y, result.z);
    else if (s->rcls == C_F32 || s->rcls == C_F64)
        note("-> %llx %llx", (unsigned long long)c->x[0][0], (unsigned long long)c->x[0][1]);
    else if (s->rcls == C_INT) note("-> %llx", (unsigned long long)(c->r[0] & (s->rsize == 8 ? ~0ull : (1ull << 8 * s->rsize) - 1)));
}

static uint64_t f32(float f) {
    uint64_t v = 0;
    memcpy(&v, &f, 4);
    return v;
}
static uint64_t f64(double d) {
    uint64_t v;
    memcpy(&v, &d, 8);
    return v;
}

static void check(void *fn, const char *params, char ret, void (*want)(cpu_t *, const target *), const char *text) {
    sig *s = signature(params, ret);
    void (*run)(cpu_t *, const target *) = plan(s);
    CHECK(run == want, "%s: not the way to call it", params);
    from_dll(call_ffi, (uint64_t)fn, s);
    CHECK(!strcmp(got, text), "%s through libffi:\n  %s\n  %s expected", params, got, text);
    from_dll(run, (uint64_t)fn, s);
    CHECK(!strcmp(got, text), "%s:\n  %s\n  %s expected", params, got, text);
    free(s);
}
#define CALL(fn, params, ret, how, text, ...)          \
    do {                                               \
        uint64_t args_[MAX_PARAMS] = {__VA_ARGS__};    \
        memcpy(values, args_, sizeof values);          \
        check((void *)fn, params, ret, how, text);     \
    } while (0)

int main(void) {
    extern ph_thread *ph_adopt_thread(void);
    ph_teb_global_init();
    ph_adopt_thread();
    CALL(f_none, "", 'v', call_short, "called", 0);
    CALL(f_p_p, "p", 'p', call_short, "123456789abcdef -> 123456789abcdf0", 0x123456789abcdef);
    CALL(f_pi_i, "pi", 'i', call_short, "1000 -7 -> fffffff8", 0x1000, (uint32_t)-7);
    CALL(f_pb_b, "pb", 'b', call_short, "1000 1 -> 0", 0x1000, 1);
    CALL(f_pb_b, "pb", 'b', call_short, "1000 0 -> 1", 0x1000, 0);
    CALL(f_ch_ch, "cy", 'c', call_short, "65535 200 -> 0", 0xffff, 200);
    CALL(f_sb_sb, "as", 'a', call_direct, "-3 -300 -> fc", (uint8_t)-3, (uint16_t)-300);
    CALL(f_pppp_s, "pppp", 's', call_direct, "1 2 3 4 -> fffb", 1, 2, 3, 4);
    CALL(f_u_u, "u", 'u', call_short, "fffffff0 -> f", 0xfffffff0);
    CALL(f_u64, "ll", 'l', call_short, "ffffffffffffffff 1 -> fffffffffffffffe", ~0ull, 1);
    CALL(f_p_f, "p", 'f', call_short, "9 -> bfa00000 0", 9);
    CALL(f_p_d, "p", 'd', call_short, "9 -> 7e37e43c8800759c 0", 9);
    CALL(f_f_f, "f", 'f', call_direct, "0x1.8p+0 -> 40400000 0", f32(1.5f));
    CALL(f_pf, "pf", 'v', call_direct, "9 0x1.8p+0 ", 9, f32(1.5f));
    CALL(f_mixed, "pfid", 'd', call_direct, "9 0x1.8p+0 -2 0x1p+3 -> 4018000000000000 0", 9, f32(1.5f), (uint32_t)-2,
         f64(8));
    CALL(f_ffffffi, "ffffffi", 'v', call_direct, "0x1p+0 0x1p+1 0x1.8p+1 0x1p+2 0x1.4p+2 0x1.8p+2 7 ", f32(1), f32(2),
         f32(3), f32(4), f32(5), f32(6), 7);
    CALL(f_ten, "pipbipyibbspi", 'i', call_direct, "a -1 b 1 2 c 255 3 1 0 -4 d 5 -> 4d", 10, (uint32_t)-1, 11, 1, 2, 12,
         255, 3, 1, 0, (uint16_t)-4, 13, 5);
    CALL(f_populate, "pppiiffibbiiiibffffbpp", 'i', call_direct,
         "a b c 1 2 0x1p+0 0x1p+1 3 1 0 4 5 6 7 1 0x1.8p+1 0x1p+2 0x1.4p+2 0x1.8p+2 0 d e -> fffffff7", 10, 11, 12, 1, 2,
         f32(1), f32(2), 3, 1, 0, 4, 5, 6, 7, 1, f32(3), f32(4), f32(5), f32(6), 0, 13, 14);
    CALL(f_floats, "dffffffdffdpf", 'f', call_direct,
         "0x1p+0 0x1p+1 0x1.8p+1 0x1p+2 0x1.4p+2 0x1.8p+2 0x1.cp+2 0x1p+3 0x1.2p+3 0x1.4p+3 0x1.6p+3 f 0x1.8p+3 -> "
         "41400000 0",
         f64(1), f32(2), f32(3), f32(4), f32(5), f32(6), f32(7), f64(8), f32(9), f32(10), f64(11), 15, f32(12));
    vec3 v = {1, 2, 3};
    pair p = {-1, 2};
    uint64_t w;
    memcpy(&w, &p, 8);
    CALL(f_struct, "VWi", 'V', call_ffi, "0x1p+0 0x1p+1 0x1.8p+1 -1 2 3 -> 0x1.8p+1 0x1p+1 0x1p+0", (uint64_t)&v, w, 3);
    CALL(f_raises_depth, "p", 'v', call_short, "9 ", 9);

    sig *s = signature("pp", 'v');  // a path by reference: libffi's way makes the copy with the Mac's separators
    s->path[1] = P_SPAN;
    CHECK(plan(s) == call_ffi, "a path parameter");
    printf("%d checks, %d failed\n", checks, failed);
    return failed != 0;
}
