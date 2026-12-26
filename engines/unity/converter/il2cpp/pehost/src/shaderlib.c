// Ready-made shader libraries. A converted game's shaders are Metal source code, which Unity's Mac player compiles the
// first time something is drawn with them: 30 ms each on an M4, in the middle of the game. NatsunoAto stood still for
// up to 0.4 seconds as the view turned to something new. macOS keeps what it compiled, but not for long: two days
// later the player compiled 391 sources again. A Windows game comes with its shaders compiled.
//
// The converter compiles every source for its shader check anyway, so it keeps the results: an archive in the app
// (gameport/shader_library.py writes it and describes the format). Here the player's -newLibraryWithSource:options:
// error: is wrapped: a source found in the archive, by its hash, gets the library made then. It is the same library the
// compiler would make, so what macOS keeps for it (the graphics chip's code, made per pipeline) stays valid too. When
// anything is different (no archive, another source, other compile options, a macro with another value, a macOS that
// can't read the library), the player's own compile runs as before.
//
//   PEHOST_SHADERS=off     leave the archive out
//   PEHOST_SHADERS=path    use this archive (default: Resources/Data/gameport-shaders.bin in the app)
#include "pehost.h"

#include <CommonCrypto/CommonDigest.h>
#include <dispatch/dispatch.h>
#include <dlfcn.h>
#include <fcntl.h>
#include <limits.h>
#include <pthread.h>
#include <stdatomic.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <sys/stat.h>
#include <unistd.h>

#define ARCHIVE "Contents/Resources/Data/gameport-shaders.bin"
#define KEY_SIZE 12
#define FAST_MATH 1u
#define INVARIANT 2u
#define UTF8 4ul  // NSUTF8StringEncoding, and kCFStringEncodingUTF8 is 0x08000100
#define CF_UTF8 0x08000100u
#define ZLIB 0x205  // COMPRESSION_ZLIB: raw deflate
#define KEPT 8      // unpacked blocks: sources used one after the other are often in the same one

typedef struct {
    char magic[8];
    uint32_t entries, blocks;
    uint32_t block_size;   // the biggest block, unpacked
    uint32_t macros_size;  // "NAME=value\n"..., padded with zeros to a multiple of 8
    uint32_t language;     // MTLLanguageVersion
    uint32_t flags;        // FAST_MATH, INVARIANT
} header;                  // then the macros, the entries sorted by key, the blocks, and their packed bytes
typedef struct {
    uint8_t key[KEY_SIZE];  // the start of the source's SHA-256
    uint32_t block, offset, size;
} entry;
typedef struct {
    uint64_t at;
    uint32_t packed, size;
} block;

static struct {
    const uint8_t *file;
    size_t size;
    const header *head;
    const char *macros;
    const entry *entries;
    const block *blocks;
} archive;

static void *(*own_compile)(void *self, void *cmd, void *source, void *options, void **error);
static void *msg_send, *sel_length, *sel_bytes, *sel_language, *sel_fast, *sel_invariant, *sel_optimization, *sel_type,
    *sel_macros, *sel_data;
static size_t (*decode)(uint8_t *dst, size_t dst_size, const uint8_t *src, size_t src_size, void *scratch, int algorithm);
static long (*cf_count)(const void *dictionary);
static void (*cf_items)(const void *dictionary, const void **keys, const void **values);
static unsigned long (*cf_type)(const void *object), (*cf_string_type)(void), (*cf_number_type)(void);
static unsigned char (*cf_string)(const void *string, char *buf, long size, uint32_t encoding);
static unsigned char (*cf_number)(const void *number, long type, void *value);

#define SEND(ret, ...) ((ret (*)(void *, void *, ##__VA_ARGS__))msg_send)  // SEND(ret, types...)(object, selector, ...)

// ---- the archive ---------------------------------------------------------------------------------------------------

static bool archive_open(const char *path) {
    int fd = open(path, O_RDONLY | O_CLOEXEC);
    if (fd < 0) return false;
    struct stat st;
    const uint8_t *p = !fstat(fd, &st) && st.st_size >= (off_t)sizeof(header)
                           ? mmap(NULL, st.st_size, PROT_READ, MAP_PRIVATE, fd, 0)
                           : MAP_FAILED;
    close(fd);
    if (p == MAP_FAILED) return false;
    const header *h = (const header *)p;
    uint64_t entries = sizeof *h + (uint64_t)h->macros_size, blocks = entries + (uint64_t)h->entries * sizeof(entry);
    if (memcmp(h->magic, "GPSHLIB1", 8) || h->macros_size % 8 || blocks % 8 ||
        blocks + (uint64_t)h->blocks * sizeof(block) > (uint64_t)st.st_size ||
        (h->macros_size && p[entries - 1])) {  // the macros end with a zero
        munmap((void *)p, st.st_size);
        return false;
    }
    archive.file = p, archive.size = st.st_size, archive.head = h;
    archive.macros = h->macros_size ? (const char *)(h + 1) : "";
    archive.entries = (const entry *)(p + entries), archive.blocks = (const block *)(p + blocks);
    return true;
}

static const entry *archive_find(const uint8_t *key) {
    uint32_t lo = 0, hi = archive.head->entries;
    while (lo < hi) {
        uint32_t mid = lo + (hi - lo) / 2;
        int order = memcmp(archive.entries[mid].key, key, KEY_SIZE);
        if (!order) return &archive.entries[mid];
        if (order < 0) lo = mid + 1;
        else hi = mid;
    }
    return NULL;
}

// The entry's library in memory of its own (free it), or NULL. The player's job threads ask for dozens at once, so blocks
// are unpacked outside the lock.
static uint8_t *archive_read(const entry *e) {
    static struct {
        uint32_t block;
        uint64_t used;
        uint8_t *bytes;
    } kept[KEPT];
    static uint64_t clock;
    static pthread_mutex_t lock = PTHREAD_MUTEX_INITIALIZER;
    if (e->block >= archive.head->blocks) return NULL;
    const block *b = &archive.blocks[e->block];
    if (!e->size || b->at > archive.size || b->packed > archive.size - b->at || b->size > archive.head->block_size ||
        e->offset > b->size || e->size > b->size - e->offset)
        return NULL;
    uint8_t *out = malloc(e->size);
    if (!out) return NULL;
    bool found = false;
    pthread_mutex_lock(&lock);
    for (int i = 0; i < KEPT && !found; i++)
        if (kept[i].bytes && kept[i].block == e->block) {
            memcpy(out, kept[i].bytes + e->offset, e->size);
            kept[i].used = ++clock;
            found = true;
        }
    pthread_mutex_unlock(&lock);
    if (found) return out;
    uint8_t *bytes = malloc(b->size);
    if (!bytes || decode(bytes, b->size, archive.file + b->at, b->packed, NULL, ZLIB) != b->size) {
        free(bytes), free(out);
        return NULL;
    }
    memcpy(out, bytes + e->offset, e->size);
    pthread_mutex_lock(&lock);
    int k = 0;
    for (int i = 1; i < KEPT; i++)
        if (kept[i].used < kept[k].used) k = i;
    uint8_t *oldest = kept[k].bytes;
    kept[k].block = e->block, kept[k].used = ++clock, kept[k].bytes = bytes;
    pthread_mutex_unlock(&lock);
    free(oldest);
    return out;
}

// ---- the player's compile ------------------------------------------------------------------------------------------

// The macro's value in the archive as text, or NULL.
static const char *archive_macro(const char *name, size_t *size) {
    size_t n = strlen(name);
    for (const char *line = archive.macros; *line; line += strcspn(line, "\n"), line += *line != 0)
        if (!strncmp(line, name, n) && line[n] == '=') {
            *size = strcspn(line + n + 1, "\n");
            return line + n + 1;
        }
    return NULL;
}

// Every macro the source mentions has the value the archive was made with.
static bool macros_match(const void *macros, const char *source) {
    long n = macros ? cf_count(macros) : 0;
    if (!n) return true;
    if (n > 64) return false;
    const void *names[64], *values[64];
    cf_items(macros, names, values);
    for (long i = 0; i < n; i++) {
        char name[256], value[256];
        long long number;
        if (!cf_string(names[i], name, sizeof name, CF_UTF8)) return false;
        if (!strstr(source, name)) continue;
        if (cf_type(values[i]) == cf_string_type()) {
            if (!cf_string(values[i], value, sizeof value, CF_UTF8)) return false;
        } else if (cf_type(values[i]) == cf_number_type() && cf_number(values[i], 11 /* long long */, &number)) {
            snprintf(value, sizeof value, "%lld", number);
        } else {
            return false;
        }
        size_t size;
        const char *made = archive_macro(name, &size);
        if (!made || strlen(value) != size || memcmp(made, value, size)) return false;
    }
    return true;
}

static void *ready_made(void *device, void *source, void *options) {
    const header *h = archive.head;
    unsigned long language = SEND(unsigned long)(options, sel_language);
    uint32_t flags = (SEND(signed char)(options, sel_fast) ? FAST_MATH : 0) |
                     (SEND(signed char)(options, sel_invariant) ? INVARIANT : 0);
    if (language != h->language || flags != h->flags || SEND(long)(options, sel_optimization) ||
        SEND(long)(options, sel_type)) {
        static _Atomic int told;
        if (!told++)
            ph_log("shaders: the player compiles with other options (Metal %lu.%lu, fast math %u, invariant %u) than "
                   "the ready-made libraries, so they aren't used", language >> 16, language & 0xffff,
                   flags & FAST_MATH, (flags & INVARIANT) / INVARIANT);
        return NULL;
    }
    size_t size = SEND(unsigned long, unsigned long)(source, sel_length, UTF8);
    char *text = malloc(size + 1);
    void *library = NULL;
    if (text && SEND(signed char, char *, unsigned long, unsigned long)(source, sel_bytes, text, size + 1, UTF8)) {
        uint8_t hash[CC_SHA256_DIGEST_LENGTH];
        CC_SHA256(text, (CC_LONG)size, hash);
        const entry *e = archive_find(hash);
        uint8_t *bytes = e && macros_match(SEND(void *)(options, sel_macros), text) ? archive_read(e) : NULL;
        if (bytes) {
            dispatch_data_t data = dispatch_data_create(bytes, e->size, NULL, DISPATCH_DATA_DESTRUCTOR_FREE);
            void *why = NULL;
            library = SEND(void *, void *, void **)(device, sel_data, (void *)data, &why);
            dispatch_release(data);
            static _Atomic int told;
            if (!library && !told++) ph_log("shaders: macOS can't read a ready-made library, so the player compiles it");
        }
    }
    free(text);
    return library;
}

static void *compile(void *self, void *cmd, void *source, void *options, void **error) {
    void *library = source && options ? ready_made(self, source, options) : NULL;
    return library ? library : own_compile(self, cmd, source, options, error);
}

static bool archive_path(char *path, size_t size) {
    const char *env = getenv("PEHOST_SHADERS");
    if (env && *env) {
        snprintf(path, size, "%s", env);
        return strcmp(env, "off") != 0;
    }
    Dl_info info;  // <app>/Contents/Frameworks/GameAssembly.dylib
    char self[PATH_MAX];
    if (!dladdr((void *)archive_path, &info) || !realpath(info.dli_fname, self)) return false;
    char *contents = NULL;
    for (char *next = strstr(self, "/Contents/"); next; next = strstr(next + 1, "/Contents/")) contents = next;
    if (!contents) return false;
    return snprintf(path, size, "%.*s/%s", (int)(contents - self), self, ARCHIVE) < (int)size;
}

// Metal and Core Foundation are looked up as AppKit is in cursor.c: where the player hasn't loaded them, nothing happens.
__attribute__((constructor)) static void wrap_compile(void) {
    char path[PATH_MAX];
    void *(*sel)(const char *) = dlsym(RTLD_DEFAULT, "sel_registerName");
    void *(*get_method)(void *, void *) = dlsym(RTLD_DEFAULT, "class_getInstanceMethod");
    void *(*get_imp)(void *) = dlsym(RTLD_DEFAULT, "method_getImplementation");
    void *(*set_imp)(void *, void *) = dlsym(RTLD_DEFAULT, "method_setImplementation");
    void *(*class_of)(void *) = dlsym(RTLD_DEFAULT, "object_getClass");
    void *(*default_device)(void) = dlsym(RTLD_DEFAULT, "MTLCreateSystemDefaultDevice");
    msg_send = dlsym(RTLD_DEFAULT, "objc_msgSend");
    cf_count = dlsym(RTLD_DEFAULT, "CFDictionaryGetCount");
    cf_items = dlsym(RTLD_DEFAULT, "CFDictionaryGetKeysAndValues");
    cf_type = dlsym(RTLD_DEFAULT, "CFGetTypeID");
    cf_string_type = dlsym(RTLD_DEFAULT, "CFStringGetTypeID");
    cf_number_type = dlsym(RTLD_DEFAULT, "CFNumberGetTypeID");
    cf_string = dlsym(RTLD_DEFAULT, "CFStringGetCString");
    cf_number = dlsym(RTLD_DEFAULT, "CFNumberGetValue");
    if (!sel || !get_method || !get_imp || !set_imp || !class_of || !default_device || !msg_send || !cf_count ||
        !cf_items || !cf_type || !cf_string_type || !cf_number_type || !cf_string || !cf_number ||
        !archive_path(path, sizeof path))
        return;
    void *zlib = dlopen("/usr/lib/libcompression.dylib", RTLD_LAZY);
    decode = zlib ? dlsym(zlib, "compression_decode_buffer") : NULL;
    if (!decode || !archive_open(path)) return;
    void *device = default_device();
    void *method = device ? get_method(class_of(device), sel("newLibraryWithSource:options:error:")) : NULL;
    if (!method) return;
    sel_length = sel("lengthOfBytesUsingEncoding:"), sel_bytes = sel("getCString:maxLength:encoding:");
    sel_language = sel("languageVersion"), sel_fast = sel("fastMathEnabled"), sel_invariant = sel("preserveInvariance");
    sel_optimization = sel("optimizationLevel"), sel_type = sel("libraryType"), sel_macros = sel("preprocessorMacros");
    sel_data = sel("newLibraryWithData:error:");
    own_compile = get_imp(method);  // before the change: another thread may compile already
    set_imp(method, (void *)compile);
    ph_log("shaders: %u ready-made libraries", archive.head->entries);
}
