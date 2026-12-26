// The pointer's place for scripts (cursor.c): USER32's GetCursorPos and SetCursorPos, found by name and called as the
// game's code does it for a DllImport (test_il2cpp.PehostRuntimeTests). Core Graphics is made up here, so the test
// leaves the Mac's own pointer alone. Built with pehost's runtime sources. Prints "N checks, F failed".
#include "pehost.h"

#include <stdio.h>
#include <string.h>

void ph_dll_notify(DWORD reason) { (void)reason; }  // lib.c's: no DLL is loaded here
extern void ph_cursor_icall(const char *name, void *fn);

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

// ---- Core Graphics, as pehost looks it up: the program's own functions come first ----------------------------------
#define FAKE __attribute__((visibility("default")))
typedef struct {
    double x, y;
} pair;
static pair pointer = {960.25, 540.75};
static int events, released, warps, no_event, warp_error;
static int connected = -1;  // as last set, or -1 since the last warp

FAKE void *CGEventCreate(void *source) { return source || no_event ? NULL : (events++, &pointer); }
FAKE pair CGEventGetLocation(void *event) { return event == &pointer ? pointer : (pair){-1, -1}; }
FAKE void CFRelease(void *event) { released += event == &pointer; }
FAKE int CGWarpMouseCursorPosition(pair to) {
    if (warp_error) return warp_error;
    pointer = to, warps++, connected = -1;
    return 0;
}
FAKE int CGAssociateMouseAndMouseCursorPosition(int with_mouse) { return connected = with_mouse, 0; }

// ---- the game's calls ----------------------------------------------------------------------------------------------
#define NS "@il2cpp_baselib@@"
#define ERROR_STATE "PEAUBaselib_ErrorState@1@@Z"
static void *baselib(const char *name) {
    const ph_export *e = ph_find_export("baselib.dll", name, 0);
    return e ? e->host : NULL;
}

static void *find(const char *name, uint32_t *error) {  // as il2cpp finds a DllImport's function
    intptr_t (*open)(const WCHAR *, uint8_t *) = baselib("?Baselib_DynamicLibrary_OpenUtf16" NS
                                                         "YA?AUBaselib_DynamicLibrary_Handle@1@PEBG" ERROR_STATE);
    void *(*get)(intptr_t, const char *, uint8_t *) = baselib(
        "?Baselib_DynamicLibrary_GetFunction" NS "YAPEAXUBaselib_DynamicLibrary_Handle@1@PEBD" ERROR_STATE);
    static const WCHAR user32[] = {'u', 's', 'e', 'r', '3', '2', '.', 'd', 'l', 'l', 0};
    uint8_t state[48] = {0};
    void *f = get(open(user32, state), name, state);
    memcpy(error, state + 40, 4);
    return f;
}

// Lifted code's call: Windows' registers, whose upper halves mean nothing for an int argument.
static uint32_t call(void *f, uint64_t rcx, uint64_t rdx) {
    static uint64_t stack[64];
    cpu_t c;
    memset(&c, 0, sizeof c);
    c.r[4] = (uint64_t)&stack[32], c.r[1] = rcx, c.r[2] = rdx;
    ((void (*)(cpu_t *))f)(&c);
    CHECK(c.r[4] == (uint64_t)&stack[33], "the return address was not popped");
    return (uint32_t)c.r[0];
}
#define INT(v) (0xabcdef0000000000ull | (uint32_t)(v))

static void *get_pos, *set_pos;
static void expect_place(pair at, int x, int y) {
    int32_t place[4] = {7, 7, 7, 7};
    pointer = at;
    CHECK(call(get_pos, (uint64_t)(place + 1), 0) == 1, "GetCursorPos failed at %g,%g", at.x, at.y);
    CHECK(place[1] == x && place[2] == y, "%g,%g read as %d,%d", at.x, at.y, place[1], place[2]);
    CHECK(place[0] == 7 && place[3] == 7, "wrote past the POINT");
}

static int state;
static int lock_state(void) { return state; }
static int other(void) { return 1; }

int main(void) {
    static uint8_t image[1];
    ph_game.base = image, ph_game.path = "/Game/GameAssembly.dll";  // no DLL is loaded: names are compared with its own
    uint32_t error;
    get_pos = find("GetCursorPos", &error);
    CHECK(get_pos && !error, "GetCursorPos not found (0x%x)", error);
    set_pos = find("SetCursorPos", &error);
    CHECK(set_pos && !error, "SetCursorPos not found (0x%x)", error);
    CHECK(!find("NoSuchFunction", &error) && error == 0x06000001, "a function that isn't there: 0x%x", error);
    if (!get_pos || !set_pos) return printf("%d checks, %d failed\n", checks, failed), 1;

    expect_place((pair){960.25, 540.75}, 960, 540);
    expect_place((pair){0, 0}, 0, 0);
    expect_place((pair){-1200.5, -0.25}, -1201, -1);  // on a screen to the left of the main one, and above it
    CHECK(events == 3 && released == 3, "%d events made, %d released", events, released);

    int32_t place[2] = {7, 7};
    CHECK(!call(get_pos, 0, 0), "GetCursorPos(NULL)");
    no_event = 1;
    CHECK(!call(get_pos, (uint64_t)place, 0) && place[0] == 7 && place[1] == 7, "no event: %d,%d", place[0], place[1]);
    no_event = 0;

    CHECK(call(set_pos, INT(300), INT(200)) == 1, "SetCursorPos failed");
    CHECK(pointer.x == 300 && pointer.y == 200, "moved to %g,%g", pointer.x, pointer.y);
    CHECK(connected == 1, "the mouse doesn't move the pointer after SetCursorPos (%d)", connected);
    CHECK(call(set_pos, INT(-1201), INT(-1)) == 1 && pointer.x == -1201 && pointer.y == -1, "moved to %g,%g",
          pointer.x, pointer.y);
    warp_error = 1001;  // kCGErrorIllegalArgument
    CHECK(!call(set_pos, INT(5), INT(5)), "SetCursorPos succeeded though Core Graphics refused");
    warp_error = 0;

    // A game that locks the pointer while a button is held: before the lock it notes the place, after it puts it back.
    ph_cursor_icall("UnityEngine.Cursor::get_lockState", (void *)lock_state);
    ph_cursor_icall("UnityEngine.Cursor::get_lockStates", (void *)other);  // not the one
    ph_cursor_icall("UnityEngine.Cursor::get_visible", (void *)other);
    pointer = (pair){1400.5, 300.25};
    CHECK(call(get_pos, (uint64_t)place, 0) == 1, "GetCursorPos failed");
    state = 1, pointer = (pair){960, 540}, connected = 0;  // the player locks: middle of the window, mouse disconnected
    warps = 0;
    CHECK(call(set_pos, INT(10), INT(10)) == 1, "SetCursorPos failed while the pointer is locked");
    CHECK(!warps && connected == 0 && pointer.x == 960, "SetCursorPos undid the lock (%d warps, %d)", warps, connected);
    state = 0, connected = 1;  // and lets go
    CHECK(call(set_pos, INT(place[0]), INT(place[1])) == 1 && warps == 1 && connected == 1, "%d warps, %d", warps,
          connected);
    CHECK(pointer.x == 1400 && pointer.y == 300, "put back at %g,%g", pointer.x, pointer.y);

    static int (*const typed)(void) = other;  // a version that registers names with their parameters
    ph_cursor_icall("UnityEngine.Cursor::get_lockState()", (void *)typed);
    warps = 0;
    CHECK(call(set_pos, INT(10), INT(10)) == 1 && !warps, "get_lockState() not recognized");

    printf("%d checks, %d failed\n", checks, failed);
    return failed != 0;
}
