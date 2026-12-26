// Game time while the game's window is covered (another app full screen or in front, Cmd-H, minimized). With vertical
// sync on, Unity's Mac player takes a frame's time from the display link. While the window can't be seen it doesn't
// wait for the display, and the time it reads stays the last one shown, so it adds one refresh interval per frame
// instead (Unity 2022.3, GfxDeviceMetal::WaitForLastPresentationAndGetTimestamp). On a 165 Hz screen, at the 42 frames
// a second a covered NatsunoAto makes, game time ran at a quarter of its speed: movies, which follow game time, played
// their sound in pieces, and time jumped when the window came back.
// Without vertical sync the player uses the system's clock. So while the window is covered, vertical sync is off and
// the frame rate is limited instead; the game's own settings return with the window. A game that reads or sets them
// meanwhile (to save its options, say) sees its own values. Both go through the player's icalls, wrapped as it
// registers them (lib.c).
//
// The player is not told that its window is covered. A frame it prepared just before then waits for the display link
// to mark it shown, which the display link doesn't do for a window it knows to be covered: the main thread waited for
// that frame forever (NatsunoAto's title screen stopped within 25 times of being covered). Without vertical sync no
// frame waits for the display link, so the player has no other use for the news. Its window's delegate gets them; the
// method is wrapped when the window gets its delegate. AppKit is looked up as in cursor.c.
#include "pehost.h"

#include <dlfcn.h>
#include <string.h>

#define COVERED_FPS 60
#define VISIBLE 2ul  // NSWindowOcclusionStateVisible

static int (*get_vsync)(void), (*get_target)(void);  // the player's
static void (*set_vsync)(int), (*set_target)(int);
static bool covered;
static int game_vsync, game_target;  // while covered: what the game set
// All of this runs on the main thread: the player's icalls check for it, and AppKit posts window notifications there.

static void apply(void) {
    bool limit = covered && game_vsync > 0;
    set_target(limit ? COVERED_FPS : game_target);
    set_vsync(limit ? 0 : game_vsync);
}

static void cover(bool now) {
    if (now == covered) return;
    if (now) {
        game_vsync = get_vsync(), game_target = get_target();
    } else if (game_vsync > 0 && get_vsync() != 0) {
        game_vsync = get_vsync();  // changed past the wrappers: the quality level sets it too
    }
    covered = now;
    apply();
    static int told;
    if (game_vsync > 0 && told++ < 4)
        ph_log("window %s", now ? "covered: vertical sync off, so game time keeps its speed" : "visible: vertical sync back on");
}

static int covered_get_vsync(void) { return covered ? game_vsync : get_vsync(); }
static int covered_get_target(void) { return covered ? game_target : get_target(); }

static void covered_set_vsync(int count) {
    if (!covered) {
        set_vsync(count);
        return;
    }
    game_vsync = count;
    apply();
}

static void covered_set_target(int fps) {
    if (!covered) {
        set_target(fps);
        return;
    }
    game_target = fps;
    apply();
}

// The function to register for an icall of the player's: its own, or a wrapper.
void *ph_occlusion_icall(const char *name, void *fn) {
    const struct {
        const char *name;
        void **own, *wrapper;
    } wrapped[] = {
        {"UnityEngine.QualitySettings::get_vSyncCount", (void **)&get_vsync, (void *)covered_get_vsync},
        {"UnityEngine.QualitySettings::set_vSyncCount", (void **)&set_vsync, (void *)covered_set_vsync},
        {"UnityEngine.Application::get_targetFrameRate", (void **)&get_target, (void *)covered_get_target},
        {"UnityEngine.Application::set_targetFrameRate", (void **)&set_target, (void *)covered_set_target},
    };
    size_t n = strcspn(name, "(");  // some versions register the parameter types with the name
    for (size_t i = 0; i < sizeof wrapped / sizeof *wrapped; i++)
        if (strlen(wrapped[i].name) == n && !memcmp(name, wrapped[i].name, n)) {
            *wrapped[i].own = fn;
            return wrapped[i].wrapper;
        }
    return fn;
}

static void *msg_send, *sel_object, *sel_state, *sel_changed;
static void *(*get_method)(void *cls, void *sel), *(*set_imp)(void *method, void *imp), *(*class_of)(void *object);
static void (*own_changed)(void *self, void *cmd, void *note);
static void (*own_set_delegate)(void *self, void *cmd, void *delegate);

// The player's -windowDidChangeOcclusionState:
static void occlusion_changed(void *self, void *cmd, void *note) {
    void *window = ((void *(*)(void *, void *))msg_send)(note, sel_object);
    bool visible = ((unsigned long (*)(void *, void *))msg_send)(window, sel_state) & VISIBLE;
    if (visible || !get_vsync || !get_target || !set_vsync || !set_target) own_changed(self, cmd, note);
    else cover(true);
    if (visible) cover(false);
}

static void set_delegate(void *self, void *cmd, void *delegate) {
    void *changed = delegate && !own_changed ? get_method(class_of(delegate), sel_changed) : NULL;
    if (changed) own_changed = set_imp(changed, (void *)occlusion_changed);
    own_set_delegate(self, cmd, delegate);
}

__attribute__((constructor)) static void wrap_set_delegate(void) {
    void *(*get_class)(const char *) = dlsym(RTLD_DEFAULT, "objc_getClass");
    void *(*sel)(const char *) = dlsym(RTLD_DEFAULT, "sel_registerName");
    get_method = dlsym(RTLD_DEFAULT, "class_getInstanceMethod");
    set_imp = dlsym(RTLD_DEFAULT, "method_setImplementation");
    class_of = dlsym(RTLD_DEFAULT, "object_getClass");
    msg_send = dlsym(RTLD_DEFAULT, "objc_msgSend");
    if (!get_class || !sel || !get_method || !set_imp || !class_of || !msg_send) return;
    void *window = get_class("NSWindow");
    void *method = window ? get_method(window, sel("setDelegate:")) : NULL;
    if (!method) return;
    sel_object = sel("object"), sel_state = sel("occlusionState"), sel_changed = sel("windowDidChangeOcclusionState:");
    own_set_delegate = set_imp(method, (void *)set_delegate);
}
