// The mouse pointer: its image's size, its place for scripts that read or set it, and locking it without a jump.
//
// Custom cursors (Cursor.SetCursor) at about the size Windows shows them. Windows limits a hardware cursor to its
// system cursor size (32x32 at 100% scaling, by Unity's notes on Cursor; not measured here), so games ship cursor
// textures of any size; Unity's Mac player makes the NSCursor as many points as the texture has pixels, so a 512x512
// cursor texture (NatsunoAto's) covers a large part of the screen. -[NSCursor initWithImage:hotSpot:] is wrapped: an
// image whose longer side is over 32 points is shown with that side at 32 points (its pixels are kept, so it stays
// sharp on Retina screens), and the hotspot is scaled with it. The Objective-C runtime is looked up when the player
// loads the dylib: pehost doesn't link AppKit, and where it isn't loaded (the test programs) nothing is wrapped.
#include "pehost.h"

#include <dlfcn.h>
#include <math.h>
#include <pthread.h>
#include <stdatomic.h>
#include <string.h>

#define CURSOR_POINTS 32.0

typedef struct {
    double x, y;  // NSPoint, NSSize (CGFloat is a double)
} ns_pair;

static void *(*orig_init)(void *self, void *cmd, void *image, ns_pair hotspot);
static void *msg_send, *sel_size, *sel_set_size;

static void *cursor_init(void *self, void *cmd, void *image, ns_pair hotspot) {
    ns_pair size = image ? ((ns_pair (*)(void *, void *))msg_send)(image, sel_size) : (ns_pair){0, 0};
    double longer = size.x > size.y ? size.x : size.y;
    if (longer > CURSOR_POINTS) {
        double k = CURSOR_POINTS / longer;
        ((void (*)(void *, void *, ns_pair))msg_send)(image, sel_set_size, (ns_pair){size.x * k, size.y * k});
        static _Atomic int told;
        if (told++ < 4)
            ph_log("cursor: a %.0fx%.0f point cursor image is shown at %.0fx%.0f points (Windows' cursor size)",
                   size.x, size.y, size.x * k, size.y * k);
        hotspot.x *= k, hotspot.y *= k;
    }
    return orig_init(self, cmd, image, hotspot);
}

__attribute__((constructor)) static void wrap_cursor_init(void) {
    void *(*get_class)(const char *) = dlsym(RTLD_DEFAULT, "objc_getClass");
    void *(*sel)(const char *) = dlsym(RTLD_DEFAULT, "sel_registerName");
    void *(*method)(void *, void *) = dlsym(RTLD_DEFAULT, "class_getInstanceMethod");
    void *(*set_imp)(void *, void *) = dlsym(RTLD_DEFAULT, "method_setImplementation");
    msg_send = dlsym(RTLD_DEFAULT, "objc_msgSend");
    if (!get_class || !sel || !method || !set_imp || !msg_send) return;
    void *cursor = get_class("NSCursor");
    void *init = cursor ? method(cursor, sel("initWithImage:hotSpot:")) : NULL;
    if (!init) return;
    sel_size = sel("size"), sel_set_size = sel("setSize:");
    orig_init = set_imp(init, (void *)cursor_init);
}

// ---- the pointer's place -------------------------------------------------------------------------------------------
// USER32's GetCursorPos and SetCursorPos, which scripts call by name (DllImport). Unity can lock the pointer but not
// move it, so a game that turns the view while a mouse button is held notes the pointer's place before it locks it and
// puts it back afterwards. NatsunoAto does; without the two its scripts stopped halfway through letting go of the view,
// which then always followed the mouse, and held on to "input is off", which made it ignore the button.
//
// Places are Core Graphics' points from the main screen's top left corner, so what one gives the other takes. Windows
// has pixels: on a Retina screen a game that works a place out from Screen.width would be off by the screen's scale.
#define LOCKED 1  // CursorLockMode.Locked
enum { MOVED = 5, LEFT_DRAGGED = 6, RIGHT_DRAGGED = 7, OTHER_DRAGGED = 27 };  // NSEventType

static void *(*cg_event)(void *source);  // Core Graphics', looked up as above
static ns_pair (*cg_location)(void *event);
static int32_t (*cg_warp)(ns_pair place), (*cg_associate)(int with_mouse);
static void (*cf_release)(void *);
static int (*lock_state)(void);  // the player's Cursor.lockState
static void *(*get_class)(const char *), *(*sel)(const char *);

#define SEND(ret, ...) ((ret (*)(void *, void *, ##__VA_ARGS__))msg_send)  // SEND(ret, types...)(object, selector, ...)

// Sees every icall the player registers (lib.c).
void ph_cursor_icall(const char *name, void *fn) {
    static const char get_lock_state[] = "UnityEngine.Cursor::get_lockState";
    size_t n = strcspn(name, "(");  // some versions register the parameter types with the name
    if (n == sizeof get_lock_state - 1 && !memcmp(name, get_lock_state, n)) lock_state = fn;
}

// Windows tells a window at once that the pointer was moved over it. macOS doesn't until the mouse moves, and until
// then the Input System would have the pointer (and the UI a click) in the middle of the window, where the lock had it.
static void tell_player(void) {
    void *app = msg_send && pthread_main_np() ? SEND(void *)(get_class("NSApplication"), sel("sharedApplication")) : NULL;
    void *window = app ? SEND(void *)(app, sel("keyWindow")) : NULL;
    if (!window) return;
    ns_pair at = SEND(ns_pair)(window, sel("mouseLocationOutsideOfEventStream"));
    double now = SEND(double)(SEND(void *)(get_class("NSProcessInfo"), sel("processInfo")), sel("systemUptime"));
    void *event = SEND(void *, unsigned long, ns_pair, unsigned long, double, long, void *, long, long, float)(
        get_class("NSEvent"),
        sel("mouseEventWithType:location:modifierFlags:timestamp:windowNumber:context:eventNumber:clickCount:pressure:"),
        MOVED, at, 0, now, SEND(long)(window, sel("windowNumber")), NULL, 0, 0, 0);
    if (event) SEND(void, void *, signed char)(app, sel("postEvent:atStart:"), event, 0);
}

WIN("USER32.dll", BOOL, GetCursorPos, int32_t *place) {
    void *event = place && cg_event && cg_location && cf_release ? cg_event(NULL) : NULL;
    if (!event) return FALSE;
    ns_pair p = cg_location(event);  // a new event has the pointer's current place
    cf_release(event);
    place[0] = (int32_t)floor(p.x), place[1] = (int32_t)floor(p.y);
    return TRUE;
}

WIN("USER32.dll", BOOL, SetCursorPos, int x, int y) {
    if (!cg_warp || !cg_associate) return FALSE;
    if (lock_state && lock_state() == LOCKED) return TRUE;  // stays in the middle of the window, where the player has it
    if (cg_warp((ns_pair){x, y})) return FALSE;
    cg_associate(1);  // or the pointer stands still for the next quarter of a second (266 ms on macOS 26.2)
    tell_player();
    return TRUE;
}

// ---- locking the pointer isn't a movement --------------------------------------------------------------------------
// Unity's Mac player locks the pointer by moving it to the middle of the window, and macOS counts the way there as part
// of the next movement it reports. On Windows the player reads the mouse itself. A game that locks the pointer while a
// button is held, to turn the view, turned it at each press by the pointer's distance from the middle (NatsunoAto: 413
// points, 5 degrees). For the Input class the player passes over that movement (ScreenManagerOSX::
// ShouldDiscardMouseDelta), for the Input System it doesn't.
//
// Once the pointer is there the player makes a mouse event of its own for that place, outside any window
// (UpdateMousePositionToCenter, 2022.3). The first of macOS's events from the same place is the one with the way in it:
// it is reported as no movement. -[NSEvent deltaX] and -deltaY, which the player asks, are wrapped.
static double (*own_delta_x)(void *self, void *cmd), (*own_delta_y)(void *self, void *cmd);
static void *sel_type, *sel_window_number, *sel_cg_event, *sel_timestamp;

static bool is_way_to_middle(void *event) {  // on the main thread, where the player gets its events
    static ns_pair middle;
    static bool expected;  // the player has moved the pointer there; no event from there yet
    static double way_time = -1;  // of the last such event
    unsigned long type = SEND(unsigned long)(event, sel_type);
    if (type != MOVED && type != LEFT_DRAGGED && type != RIGHT_DRAGGED && type != OTHER_DRAGGED) return false;
    bool players = type == MOVED && SEND(long)(event, sel_window_number) == 0;
    double time = SEND(double)(event, sel_timestamp);
    // Asked again: both deltas are, more than once, and of another NSEvent when AppKit made one for the key window.
    if (!players && time == way_time) return true;
    void *cg = players || expected ? SEND(void *)(event, sel_cg_event) : NULL;
    if (!cg) return false;
    ns_pair at = cg_location(cg);
    if (players) {
        middle = at, expected = true;
        return false;
    }
    if (fabs(at.x - middle.x) >= 1 || fabs(at.y - middle.y) >= 1) return false;  // from before the pointer was moved
    expected = false, way_time = time;
    return true;
}
static double delta_x(void *self, void *cmd) { return is_way_to_middle(self) ? 0 : own_delta_x(self, cmd); }
static double delta_y(void *self, void *cmd) { return is_way_to_middle(self) ? 0 : own_delta_y(self, cmd); }

__attribute__((constructor)) static void find_pointer_calls(void) {
    cg_event = dlsym(RTLD_DEFAULT, "CGEventCreate");
    cg_location = dlsym(RTLD_DEFAULT, "CGEventGetLocation");
    cg_warp = dlsym(RTLD_DEFAULT, "CGWarpMouseCursorPosition");
    cg_associate = dlsym(RTLD_DEFAULT, "CGAssociateMouseAndMouseCursorPosition");
    cf_release = dlsym(RTLD_DEFAULT, "CFRelease");

    get_class = dlsym(RTLD_DEFAULT, "objc_getClass"), sel = dlsym(RTLD_DEFAULT, "sel_registerName");
    void *(*get_method)(void *, void *) = dlsym(RTLD_DEFAULT, "class_getInstanceMethod");
    void *(*set_imp)(void *, void *) = dlsym(RTLD_DEFAULT, "method_setImplementation");
    void *send = dlsym(RTLD_DEFAULT, "objc_msgSend"), *event = get_class && sel ? get_class("NSEvent") : NULL;
    if (!event || !get_method || !set_imp || !send || !cg_location) return;
    msg_send = send;
    sel_type = sel("type"), sel_window_number = sel("windowNumber"), sel_cg_event = sel("CGEvent");
    sel_timestamp = sel("timestamp");
    void *x = get_method(event, sel("deltaX")), *y = get_method(event, sel("deltaY"));
    if (!x || !y) return;
    own_delta_x = set_imp(x, (void *)delta_x), own_delta_y = set_imp(y, (void *)delta_y);
}

#if PH_NATIVE
#include "bridges/cursor.inc"  // generated by tools/gen_bridges.py
#endif
