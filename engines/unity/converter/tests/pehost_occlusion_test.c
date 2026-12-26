// pehost's frame settings while the game's window is covered (occlusion.c), with AppKit loaded as in Unity's Mac
// player (test_il2cpp.PehostRuntimeTests). The window is never shown, and the test sets its occlusion state; the
// notification goes through the real notification center to a delegate like the player's. Built with pehost's runtime sources and AppKit. Prints
// "N checks, F failed".
#include <CoreFoundation/CoreFoundation.h>
#include <objc/message.h>
#include <objc/runtime.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>

// Not pehost.h: its Windows BOOL is not Objective-C's.
void ph_dll_notify(uint32_t reason) { (void)reason; }  // lib.c's: no DLL is loaded here
extern void *ph_occlusion_icall(const char *name, void *fn);
extern const CFStringRef NSWindowDidChangeOcclusionStateNotification;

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

// The player's settings and icalls.
static int vsync = 2, target = -1;
static int own_get_vsync(void) { return vsync; }
static int own_get_target(void) { return target; }
static void own_set_vsync(int v) { vsync = v; }
static void own_set_target(int v) { target = v; }
static void other(void) {}

typedef struct {
    double x, y, w, h;
} rect;

static id window;
static unsigned long state = 2;  // visible
static unsigned long window_state(id self, SEL cmd) { return (void)self, (void)cmd, state | 0x2000; }  // AppKit sets other bits too

// The player's delegate: what it was told last (-1: nothing yet), and the settings at that moment.
static int told = -1, told_vsync;
static void player_told(id self, SEL cmd, id note) {
    (void)self, (void)cmd;
    id w = ((id (*)(id, SEL))objc_msgSend)(note, sel_registerName("object"));
    told = (((unsigned long (*)(id, SEL))objc_msgSend)(w, sel_registerName("occlusionState")) & 2) != 0;
    told_vsync = vsync;
}

static void show(int visible) {
    state = visible ? 2 : 0;
    told = -1;
    CFNotificationCenterPostNotification(CFNotificationCenterGetLocalCenter(), NSWindowDidChangeOcclusionStateNotification,
                                         window, NULL, true);
}

int main(void) {
    ((id (*)(id, SEL))objc_msgSend)((id)objc_getClass("NSApplication"), sel_registerName("sharedApplication"));
    Class cls = objc_allocateClassPair(objc_getClass("NSWindow"), "TestWindow", 0);
    class_addMethod(cls, sel_registerName("occlusionState"), (IMP)window_state, "Q@:");
    objc_registerClassPair(cls);
    window = ((id (*)(id, SEL))objc_msgSend)((id)cls, sel_registerName("alloc"));
    window = ((id (*)(id, SEL, rect, unsigned long, unsigned long, bool))objc_msgSend)(
        window, sel_registerName("initWithContentRect:styleMask:backing:defer:"), (rect){0, 0, 64, 64}, 0, 2, true);
    cls = objc_allocateClassPair(objc_getClass("NSObject"), "TestDelegate", 0);
    class_addMethod(cls, sel_registerName("windowDidChangeOcclusionState:"), (IMP)player_told, "v@:@");
    objc_registerClassPair(cls);
    for (int i = 0; i < 2; i++)  // twice, as a player that makes its window again does
        ((void (*)(id, SEL, id))objc_msgSend)(window, sel_registerName("setDelegate:"),
                                              ((id (*)(id, SEL))objc_msgSend)((id)cls, sel_registerName("new")));

    show(0);  // before the player registered its icalls: it is told, as without pehost
    CHECK(told == 0, "told %d", told);
    show(1);
    CHECK(told == 1, "told %d", told);

    int (*get_vsync)(void) = ph_occlusion_icall("UnityEngine.QualitySettings::get_vSyncCount", (void *)own_get_vsync);
    void (*set_vsync)(int) = ph_occlusion_icall("UnityEngine.QualitySettings::set_vSyncCount(System.Int32)", (void *)own_set_vsync);
    int (*get_target)(void) = ph_occlusion_icall("UnityEngine.Application::get_targetFrameRate()", (void *)own_get_target);
    void (*set_target)(int) = ph_occlusion_icall("UnityEngine.Application::set_targetFrameRate", (void *)own_set_target);
    CHECK(ph_occlusion_icall("UnityEngine.Application::get_targetFrameRateX", (void *)other) == (void *)other, "wrapped");
    CHECK(ph_occlusion_icall("UnityEngine.Application::Quit", (void *)other) == (void *)other, "Quit wrapped");

    set_vsync(1), set_target(30);
    CHECK(vsync == 1 && target == 30 && get_vsync() == 1 && get_target() == 30, "visible: %d %d", vsync, target);
    set_vsync(2), set_target(-1);

    show(0);
    CHECK(vsync == 0 && target == 60, "covered: vsync %d, target %d", vsync, target);
    CHECK(told == -1, "covered: the player was told (%d)", told);
    CHECK(get_vsync() == 2 && get_target() == -1, "the game reads %d %d", get_vsync(), get_target());
    show(0);  // again: the limits are not taken for the game's settings
    CHECK(get_vsync() == 2 && get_target() == -1, "the game reads %d %d", get_vsync(), get_target());
    show(1);
    CHECK(vsync == 2 && target == -1, "visible again: vsync %d, target %d", vsync, target);
    CHECK(told == 1 && told_vsync == 0, "visible again: told %d at vsync %d", told, told_vsync);

    show(0);  // the game changes both while covered
    set_vsync(1), set_target(120);
    CHECK(vsync == 0 && target == 60, "covered: vsync %d, target %d", vsync, target);
    CHECK(get_vsync() == 1 && get_target() == 120, "the game reads %d %d", get_vsync(), get_target());
    set_vsync(0);  // now it wants no vertical sync: its own frame rate counts
    CHECK(vsync == 0 && target == 120, "covered, no vsync: vsync %d, target %d", vsync, target);
    show(1);
    CHECK(vsync == 0 && target == 120, "visible again: vsync %d, target %d", vsync, target);

    show(0);  // a game without vertical sync is left alone
    CHECK(vsync == 0 && target == 120, "covered, no vsync: vsync %d, target %d", vsync, target);
    show(1);

    set_vsync(2), set_target(-1);
    show(0);
    vsync = 1;  // QualitySettings.SetQualityLevel applies the level's
    show(1);
    CHECK(vsync == 1 && target == -1, "after a quality change: vsync %d, target %d", vsync, target);

    printf("%d checks, %d failed\n", checks, failed);
    return failed != 0;
}
