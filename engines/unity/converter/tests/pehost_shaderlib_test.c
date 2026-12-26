// pehost's ready-made shader libraries (shaderlib.c) with a stand-in for Metal: a device class whose
// newLibraryWithSource:options:error: (what the player calls) and newLibraryWithData:error: say which one ran
// (test_il2cpp.PehostRuntimeTests). Arguments: an archive written by gameport/shader_library.py from the sources
// "source 0" to "source <n-1>", whose libraries are "library of source <i> " repeated i + 1 times; then damaged copies,
// which must be left out. pehost opens the archive as the program starts, so the program starts itself again for each.
// Built with pehost's runtime sources and Foundation. Prints "N checks, F failed".
#include <CoreFoundation/CoreFoundation.h>
#include <dispatch/dispatch.h>
#include <objc/message.h>
#include <objc/runtime.h>
#include <pthread.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>

// Not pehost.h: its Windows BOOL is not Objective-C's.
void ph_dll_notify(uint32_t reason) { (void)reason; }  // lib.c's: no DLL is loaded here

#define SOURCES 40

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

// ---- Metal's stand-in ----------------------------------------------------------------------------------------------
// A library is a string: "compiled", or the bytes it was made from.
static _Atomic int compiled;
static bool refuse_data;

static id from_source(id self, SEL cmd, id source, id options, void **error) {
    (void)self, (void)cmd, (void)source, (void)options;
    compiled++;
    if (error) *error = (void *)0x1234;
    return (id)CFRetain(CFSTR("compiled"));
}

static id from_data(id self, SEL cmd, id data, void **error) {
    (void)self, (void)cmd, (void)error;
    if (refuse_data) return NULL;
    const void *bytes;
    size_t size;
    dispatch_data_t map = dispatch_data_create_map((dispatch_data_t)data, &bytes, &size);
    id library = (id)CFStringCreateWithBytes(NULL, bytes, size, kCFStringEncodingUTF8, false);
    dispatch_release(map);
    return library;
}

// MTLCompileOptions, as Unity 2022.3 sets it.
static unsigned long language;
static signed char fast, invariant;
static long optimization, type;
static CFMutableDictionaryRef macros;
static unsigned long get_language(id self, SEL cmd) { return (void)self, (void)cmd, language; }
static signed char get_fast(id self, SEL cmd) { return (void)self, (void)cmd, fast; }
static signed char get_invariant(id self, SEL cmd) { return (void)self, (void)cmd, invariant; }
static long get_optimization(id self, SEL cmd) { return (void)self, (void)cmd, optimization; }
static long get_type(id self, SEL cmd) { return (void)self, (void)cmd, type; }
static id get_macros(id self, SEL cmd) { return (void)self, (void)cmd, (id)macros; }

static void unity_options(void) {
    language = 2 << 16 | 3, fast = invariant = 1, optimization = type = 0;
    if (!macros) macros = CFDictionaryCreateMutable(NULL, 0, &kCFTypeDictionaryKeyCallBacks, &kCFTypeDictionaryValueCallBacks);
    CFDictionaryRemoveAllValues(macros);
    int one = 1, zero = 0;
    CFDictionarySetValue(macros, CFSTR("SUPPORTED"), CFNumberCreate(NULL, kCFNumberIntType, &one));
    CFDictionarySetValue(macros, CFSTR("UNSUPPORTED"), CFNumberCreate(NULL, kCFNumberIntType, &zero));
}

static id device, options;
static id new_object(const char *name, void (*fill)(Class)) {
    Class c = objc_allocateClassPair(objc_getClass("NSObject"), name, 0);
    fill(c);
    objc_registerClassPair(c);
    return class_createInstance(c, 0);
}

static void device_methods(Class c) {
    class_addMethod(c, sel_registerName("newLibraryWithSource:options:error:"), (IMP)from_source, "@@:@@^@");
    class_addMethod(c, sel_registerName("newLibraryWithData:error:"), (IMP)from_data, "@@:@^@");
}

static void options_methods(Class c) {
    class_addMethod(c, sel_registerName("languageVersion"), (IMP)get_language, "Q@:");
    class_addMethod(c, sel_registerName("fastMathEnabled"), (IMP)get_fast, "c@:");
    class_addMethod(c, sel_registerName("preserveInvariance"), (IMP)get_invariant, "c@:");
    class_addMethod(c, sel_registerName("optimizationLevel"), (IMP)get_optimization, "q@:");
    class_addMethod(c, sel_registerName("libraryType"), (IMP)get_type, "q@:");
    class_addMethod(c, sel_registerName("preprocessorMacros"), (IMP)get_macros, "@@:");
}

// pehost asks for the device as it starts (its constructor), before main.
__attribute__((visibility("default"), used)) void *MTLCreateSystemDefaultDevice(void) {
    if (!device) device = new_object("TestDevice", device_methods);
    return device;
}

// ---- as the player ---------------------------------------------------------------------------------------------------
static bool load(const char *source, char *library, size_t size) {  // true: compiled
    CFStringRef s = CFStringCreateWithCString(NULL, source, kCFStringEncodingUTF8);
    int before = compiled;
    void *error = NULL;
    id made = ((id (*)(id, SEL, id, id, void **))objc_msgSend)(
        device, sel_registerName("newLibraryWithSource:options:error:"), (id)s, options, &error);
    CFStringGetCString((CFStringRef)made, library, size, kCFStringEncodingUTF8);
    CFRelease(s), CFRelease(made);
    return !strcmp(library, "compiled") && compiled > before && error == (void *)0x1234;
}

static bool right(int i, const char *library) {
    char want[64];
    int n = snprintf(want, sizeof want, "library of source %d ", i);
    if (strlen(library) != (size_t)n * (i + 1)) return false;
    for (int k = 0; k <= i; k++)
        if (memcmp(library + k * n, want, n)) return false;
    return true;
}

static void *many(void *arg) {
    long wrong = 0;
    char source[32], library[2048];
    for (unsigned k = 0, x = (unsigned)(uintptr_t)arg * 7919; k < 4000; k++) {
        int i = (x = x * 1103515245 + 12345) / 65536 % SOURCES;
        snprintf(source, sizeof source, "source %d", i);
        if (load(source, library, sizeof library) || !right(i, library)) wrong++;
    }
    return (void *)wrong;
}

static void good_archive(void) {
    char source[64], library[2048];
    for (int i = 0; i < SOURCES; i++) {
        snprintf(source, sizeof source, "source %d", i);
        CHECK(!load(source, library, sizeof library) && right(i, library), "%s: %.60s", source, library);
    }
    CHECK(load("source 40", library, sizeof library), "an unknown source: %.60s", library);
    CHECK(load("", library, sizeof library), "an empty source: %.60s", library);

    language = 3 << 16;
    CHECK(load("source 1", library, sizeof library), "another language version: %.60s", library);
    unity_options(), fast = 0;
    CHECK(load("source 1", library, sizeof library), "no fast math: %.60s", library);
    unity_options(), invariant = 0;
    CHECK(load("source 1", library, sizeof library), "no invariance: %.60s", library);
    unity_options(), optimization = 1;
    CHECK(load("source 1", library, sizeof library), "for size: %.60s", library);
    unity_options(), type = 1;
    CHECK(load("source 1", library, sizeof library), "a dynamic library: %.60s", library);

    // a macro counts when the source mentions it
    int two = 2;
    unity_options(), CFDictionarySetValue(macros, CFSTR("SUPPORTED"), CFNumberCreate(NULL, kCFNumberIntType, &two));
    CHECK(!load("source 1", library, sizeof library) && right(1, library), "a macro it doesn't use: %.60s", library);
    CHECK(load("uses SUPPORTED", library, sizeof library), "another value of its macro: %.60s", library);
    unity_options();
    CHECK(!load("uses SUPPORTED", library, sizeof library) && !strcmp(library, "with the macro"), "its macro: %.60s", library);
    CFDictionarySetValue(macros, CFSTR("SUPPORTED"), CFSTR("1"));
    CHECK(!load("uses SUPPORTED", library, sizeof library), "its macro as text: %.60s", library);
    CFDictionarySetValue(macros, CFSTR("SUPPORTED"), CFSTR("10"));
    CHECK(load("uses SUPPORTED", library, sizeof library), "a longer value: %.60s", library);
    unity_options(), CFDictionarySetValue(macros, CFSTR("uses"), CFSTR("1"));
    CHECK(load("uses SUPPORTED", library, sizeof library), "a macro the archive doesn't know: %.60s", library);
    unity_options();

    refuse_data = true;
    CHECK(load("source 1", library, sizeof library), "macOS refuses the library: %.60s", library);
    refuse_data = false;

    pthread_t threads[8];
    long wrong = 0;
    for (long t = 0; t < 8; t++) pthread_create(&threads[t], NULL, many, (void *)(t + 1));
    for (int t = 0; t < 8; t++) {
        void *w;
        pthread_join(threads[t], &w);
        wrong += (long)w;
    }
    CHECK(!wrong, "%ld wrong libraries on 8 threads", wrong);
}

static void damaged_archive(const char *path) {
    char source[64], library[2048];
    int right_or_compiled = 0;
    for (int i = 0; i < SOURCES; i++) {
        snprintf(source, sizeof source, "source %d", i);
        right_or_compiled += load(source, library, sizeof library) || right(i, library);
    }
    CHECK(right_or_compiled == SOURCES, "%s: %d of %d sources", path, right_or_compiled, SOURCES);
    CHECK(compiled > 0, "%s: nothing was compiled", path);
}

int main(int argc, char **argv) {
    const char *step = getenv("STEP");
    int k = step ? atoi(step) : 0;
    char text[64];
    if (k) {
        sscanf(getenv("SO_FAR"), "%d %d", &checks, &failed);
        MTLCreateSystemDefaultDevice();
        options = new_object("TestOptions", options_methods);
        unity_options();
        if (k == 1) good_archive();
        else damaged_archive(argv[k]);
    }
    if (++k == argc) {
        printf("%d checks, %d failed\n", checks, failed);
        return failed != 0;
    }
    fflush(stdout);
    setenv("PEHOST_SHADERS", argv[k], 1);
    snprintf(text, sizeof text, "%d", k), setenv("STEP", text, 1);
    snprintf(text, sizeof text, "%d %d", checks, failed), setenv("SO_FAR", text, 1);
    execv(argv[0], argv);
    return 1;
}
