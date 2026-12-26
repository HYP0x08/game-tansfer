// pehost's mouse pointer (cursor.c) with AppKit loaded, as in Unity's Mac player (test_il2cpp.PehostRuntimeTests): an
// NSCursor made from an image of a game's cursor texture is at most 32 points, with its hotspot scaled along; the
// pointer's way to the middle of the window as it is locked isn't reported as a movement; and the player hears of a
// place set by a script. The Mac's own pointer is left alone, and no window is shown. Built with pehost's runtime
// sources and AppKit. Prints "N checks, F failed".
#include <objc/message.h>
#include <objc/runtime.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>

// Not pehost.h: its Windows BOOL is not Objective-C's.
void ph_dll_notify(uint32_t reason) { (void)reason; }  // lib.c's: no DLL is loaded here

typedef struct {
    double x, y;
} pair;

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

static id alloc(const char *cls) {
    return ((id (*)(id, SEL))objc_msgSend)((id)objc_getClass(cls), sel_registerName("alloc"));
}

// [[NSCursor alloc] initWithImage:[[NSImage alloc] initWithSize:size] hotSpot:hot]; *image_size and *hotspot: the
// cursor's own.
static void make_cursor(pair size, pair hot, pair *image_size, pair *hotspot) {
    id image = ((id (*)(id, SEL, pair))objc_msgSend)(alloc("NSImage"), sel_registerName("initWithSize:"), size);
    id cursor = ((id (*)(id, SEL, id, pair))objc_msgSend)(alloc("NSCursor"), sel_registerName("initWithImage:hotSpot:"),
                                                         image, hot);
    id own = ((id (*)(id, SEL))objc_msgSend)(cursor, sel_registerName("image"));
    *image_size = ((pair (*)(id, SEL))objc_msgSend)(own, sel_registerName("size"));
    *hotspot = ((pair (*)(id, SEL))objc_msgSend)(cursor, sel_registerName("hotSpot"));
}

// ---- mouse events ------------------------------------------------------------------------------------------------
extern void *CGEventCreateMouseEvent(void *source, int type, pair place, int button);
extern void *CGEventCreateScrollWheelEvent(void *source, int units, uint32_t wheels, int32_t wheel1, ...);
extern void CGEventSetIntegerValueField(void *event, int field, int64_t value);
extern void CGEventSetTimestamp(void *event, uint64_t ns);
enum { MOVED = 5, RIGHT_DOWN = 3, RIGHT_DRAGGED = 7, DELTA_X = 4, DELTA_Y = 5, WINDOW = 51 };

#define SEND(ret, ...) ((ret (*)(id, SEL, ##__VA_ARGS__))objc_msgSend)

static id from_cg(void *event) {
    return SEND(id, void *)((id)objc_getClass("NSEvent"), sel_registerName("eventWithCGEvent:"), event);
}
// An event of macOS's (window: the one under the pointer), or of the player's (window 0).
static id mouse(int type, double x, double y, int dx, int dy, int window) {
    void *event = CGEventCreateMouseEvent(NULL, type, (pair){x, y}, 0);
    CGEventSetIntegerValueField(event, DELTA_X, dx), CGEventSetIntegerValueField(event, DELTA_Y, dy);
    if (window) CGEventSetIntegerValueField(event, WINDOW, window);
    static uint64_t ns = 1000000000;
    CGEventSetTimestamp(event, ns += 1000000);  // a mouse can report a thousand times a second
    return from_cg(event);
}
static void expect_delta(int line, id event, double x, double y) {
    for (int i = 0; i < 2; i++) {  // the player can have another NSEvent of the same event
        if (i) event = from_cg(SEND(void *)(event, sel_registerName("CGEvent")));
        double dx = SEND(double)(event, sel_registerName("deltaX")), dy = SEND(double)(event, sel_registerName("deltaY"));
        CHECK(dx == x && dy == y, "event of line %d: delta %g,%g instead of %g,%g", line, dx, dy, x, y);
    }
}
#define EXPECT_DELTA(event, x, y) expect_delta(__LINE__, event, x, y)

static void locking(void) {
    EXPECT_DELTA(mouse(MOVED, 1500, 300, 3, -2, 9), 3, -2);
    EXPECT_DELTA(mouse(MOVED, 960, 540, 7, 7, 9), 7, 7);  // free, and just passing the middle

    EXPECT_DELTA(mouse(RIGHT_DOWN, 1500, 300, 0, 0, 0), 0, 0);
    EXPECT_DELTA(mouse(MOVED, 960, 540, 0, 0, 0), 0, 0);  // the player has locked it: its own event
    EXPECT_DELTA(mouse(RIGHT_DRAGGED, 1505, 301, 5, 1, 9), 5, 1);  // still in the queue from before
    EXPECT_DELTA(mouse(RIGHT_DRAGGED, 960, 540, -541, 238, 9), 0, 0);  // the way there, and a movement of 4,-1
    EXPECT_DELTA(mouse(RIGHT_DRAGGED, 960, 540, 4, -1, 9), 4, -1);
    EXPECT_DELTA(mouse(RIGHT_DRAGGED, 960, 540, 600, 0, 9), 600, 0);  // a fast movement is one

    EXPECT_DELTA(mouse(MOVED, 640.0, 360.0, 0, 0, 0), 0, 0);  // locked again, in a window of another size
    EXPECT_DELTA(mouse(MOVED, 960, 540, 2, 0, 9), 2, 0);
    EXPECT_DELTA(mouse(MOVED, 640.4, 359.6, -320, -180, 9), 0, 0);
    EXPECT_DELTA(mouse(MOVED, 640, 360, 1, 1, 9), 1, 1);

    id scroll = from_cg(CGEventCreateScrollWheelEvent(NULL, 1, 1, 3));
    double lines = SEND(double)(scroll, sel_registerName("deltaY"));
    CHECK(lines == 3, "scrolled by %g lines", lines);
}

// ---- SetCursorPos ----------------------------------------------------------------------------------------------------
#define FAKE __attribute__((visibility("default")))  // found before Core Graphics' own
static pair pointer = {-1, -1};
FAKE int CGWarpMouseCursorPosition(pair to) { return pointer = to, 0; }
FAKE int CGAssociateMouseAndMouseCursorPosition(int with_mouse) { return (void)with_mouse, 0; }

typedef struct {
    const char *dll, *name;
    int ordinal;
    void *addr, *host;
} ph_export;
extern const ph_export *ph_find_export(const char *dll, const char *name, int ordinal);
extern void ph_cursor_icall(const char *name, void *fn);

static id key_window, posted;
static int posts, at_start = -1, state;
static id app_key_window(id self, SEL cmd) { return (void)self, (void)cmd, key_window; }
static void app_post(id self, SEL cmd, id event, bool start) {
    (void)self, (void)cmd;
    posted = SEND(id)(event, sel_registerName("retain")), posts++, at_start = start;
}
static pair window_pointer(id self, SEL cmd) { return (void)self, (void)cmd, (pair){12.5, 34}; }
static long window_number(id self, SEL cmd) { return (void)self, (void)cmd, 4321; }
static int lock_state(void) { return state; }

static void placing(void) {
    Class app = objc_allocateClassPair(objc_getClass("NSApplication"), "TestApplication", 0);
    class_addMethod(app, sel_registerName("keyWindow"), (IMP)app_key_window, "@@:");
    class_addMethod(app, sel_registerName("postEvent:atStart:"), (IMP)app_post, "v@:@B");
    objc_registerClassPair(app);
    SEND(id)((id)app, sel_registerName("sharedApplication"));
    Class window = objc_allocateClassPair(objc_getClass("NSObject"), "TestWindow", 0);
    class_addMethod(window, sel_registerName("mouseLocationOutsideOfEventStream"), (IMP)window_pointer, "{CGPoint=dd}@:");
    class_addMethod(window, sel_registerName("windowNumber"), (IMP)window_number, "q@:");
    objc_registerClassPair(window);

    const ph_export *e = ph_find_export("USER32.dll", "SetCursorPos", 0);
    CHECK(e, "no SetCursorPos");
    if (!e) return;
    int (*set)(int, int) = e->host;
    CHECK(set(5, 6) && pointer.x == 5 && pointer.y == 6 && !posts, "no window: %g,%g, %d events", pointer.x, pointer.y, posts);
    key_window = SEND(id)((id)window, sel_registerName("new"));
    CHECK(set(500, 400) && pointer.x == 500 && pointer.y == 400, "set to %g,%g", pointer.x, pointer.y);
    CHECK(posts == 1 && at_start == 0, "%d events, at start %d", posts, at_start);
    if (!posted) return;
    pair at = SEND(pair)(posted, sel_registerName("locationInWindow"));
    CHECK(SEND(long)(posted, sel_registerName("type")) == MOVED && at.x == 12.5 && at.y == 34, "event at %g,%g", at.x, at.y);
    CHECK(SEND(long)(posted, sel_registerName("windowNumber")) == 4321, "for another window");
    double time = SEND(double)(posted, sel_registerName("timestamp"));
    CHECK(time > 0, "event of time %g", time);
    EXPECT_DELTA(posted, 0, 0);

    ph_cursor_icall("UnityEngine.Cursor::get_lockState", (void *)lock_state);
    state = 1;
    CHECK(set(10, 10) && pointer.x == 500 && posts == 1, "while locked: %g, %d events", pointer.x, posts);
}

int main(void) {
    pair size, hot;
    make_cursor((pair){512, 512}, (pair){0, 0}, &size, &hot);  // NatsunoAto's
    CHECK(size.x == 32 && size.y == 32, "512x512 -> %gx%g", size.x, size.y);
    CHECK(hot.x == 0 && hot.y == 0, "hotspot 0,0 -> %g,%g", hot.x, hot.y);

    make_cursor((pair){128, 64}, (pair){64, 32}, &size, &hot);  // the longer side sets the scale
    CHECK(size.x == 32 && size.y == 16, "128x64 -> %gx%g", size.x, size.y);
    CHECK(hot.x == 16 && hot.y == 8, "hotspot 64,32 -> %g,%g", hot.x, hot.y);

    make_cursor((pair){24, 24}, (pair){3, 5}, &size, &hot);  // small cursors stay as they are
    CHECK(size.x == 24 && size.y == 24, "24x24 -> %gx%g", size.x, size.y);
    CHECK(hot.x == 3 && hot.y == 5, "hotspot 3,5 -> %g,%g", hot.x, hot.y);

    make_cursor((pair){32, 32}, (pair){31, 31}, &size, &hot);
    CHECK(size.x == 32 && size.y == 32 && hot.x == 31 && hot.y == 31, "32x32 -> %gx%g, hotspot %g,%g", size.x,
          size.y, hot.x, hot.y);

    locking();
    placing();

    printf("%d checks, %d failed\n", checks, failed);
    return failed != 0;
}
