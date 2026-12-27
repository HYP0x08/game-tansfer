// A second picture to choose when the game starts: the 3D drawn smaller, then enlarged and sharpened.
//
// On a big screen the graphics chip sets the frame rate, and little else than drawing fewer pixels helps it. NatsunoAto
// at 2560x1440 on an M4, without vertical sync, makes 73 frames a second in one room and 23 in front of the kitchen's
// glass; with the 3D at 75% of the width and height, 102 and 43. Unity's Universal Render Pipeline can do it by itself:
// its settings (the pipeline asset) have a render scale, and AMD's FSR 1.0 to enlarge and sharpen. What is drawn over
// the picture, such as menus and text, keeps the screen's size. Games made for Windows PCs rarely offer it.
//
// It changes the picture, so the player is asked, at every start: the game's own picture, which is the ready answer the
// first time and changes nothing here, or the smaller one; later the last answer is the ready one. Only an app whose
// Info.plist has KEY asks (gameport/picture.py, which looks whether the game has the shaders for it).
//
// The two settings have the new values only while the pipeline draws: the player calls RenderPipelineManager.
// DoRenderLoop_Internal(asset, ...) for that. A game that sets them itself, or keeps what it finds there as its options,
// sees its own. A camera that draws into a texture (a mirror, a small picture inside the big one) keeps its size: that
// costs little, and without post-processing its picture would be enlarged without the sharpening. The pipeline asks each
// camera for its texture just before it reads the size.
//
//   PEHOST_PICTURE=original|smaller   this one, without the question
#include "pehost.h"

#if PH_LIB
#include <dlfcn.h>
#include <pthread.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>

#include "api_index.h"

#define KEY "GamePorterSmallerPicture"  // Info.plist: the size of the smaller picture, 0.75; user defaults: the last answer
#define SCALE 0.75f
#define FSR 3  // UpscalingFilterSelection.FSR

bool ph_picture_smaller;  // the answer
static float scale = SCALE;

// ---- drawing smaller -----------------------------------------------------------------------------------------------
#define IL2CPP(name, ...)                               \
    ph_api(API_il2cpp_##name, PH_NARGS(__VA_ARGS__),    \
           (const uint64_t[]){PH_CAT(PH_MAP, PH_NARGS(__VA_ARGS__))(__VA_ARGS__) 0})

typedef struct {
    float scale;
    int32_t filter;
} size;

static struct {  // while the pipeline draws, on the main thread
    float *scale;     // the asset's m_RenderScale; NULL: not drawing, or the game has set one of the two itself since
    int32_t *filter;  // its m_UpscalingFilter
    size own, smaller, now;
} drawing;

static void use(size to) {
    bool scale_kept = *drawing.scale == drawing.now.scale, filter_kept = *drawing.filter == drawing.now.filter;
    bool both = scale_kept && filter_kept;
    if (!both) to = drawing.own;
    if (scale_kept) *drawing.scale = to.scale;
    if (filter_kept) *drawing.filter = to.filter;
    drawing.now = to;
    if (!both) drawing.scale = NULL;
}

static const void *find_render_loop(void) {
    void *assembly = (void *)IL2CPP(domain_assembly_open, IL2CPP(domain_get), "UnityEngine.CoreModule");
    void *image = assembly ? (void *)IL2CPP(assembly_get_image, assembly) : NULL;
    void *manager = image ? (void *)IL2CPP(class_from_name, image, "UnityEngine.Rendering", "RenderPipelineManager") : NULL;
    return manager ? (void *)IL2CPP(class_get_method_from_name, manager, "DoRenderLoop_Internal", -1) : NULL;
}

// Before the player calls a method of the game's (il2cpp_runtime_invoke), once the smaller picture was chosen. True: the
// pipeline draws now, and ph_picture_end has to follow.
bool ph_picture_begin(const void *method, void **args) {
    static bool looked;
    static const void *render_loop, *asset_class;
    static uint64_t scale_at, filter_at;
    if (!pthread_main_np()) return false;
    if (!looked) looked = true, render_loop = find_render_loop();
    if (method != render_loop || !method || !args || !args[0] || drawing.scale) return false;
    uint8_t *asset = args[0];
    const void *k = (void *)IL2CPP(object_get_class, asset);
    if (k != asset_class) {
        void *s = (void *)IL2CPP(class_get_field_from_name, k, "m_RenderScale");
        void *f = (void *)IL2CPP(class_get_field_from_name, k, "m_UpscalingFilter");
        scale_at = s && f ? IL2CPP(field_get_offset, s) : 0, filter_at = scale_at ? IL2CPP(field_get_offset, f) : 0;
        asset_class = k;
        ph_log(scale_at ? "picture: the 3D is drawn at %.0f%% and enlarged with FSR"
                        : "picture: this render pipeline can't draw at %.0f%%", scale * 100);
    }
    if (!scale_at) return false;
    drawing.scale = (float *)(asset + scale_at), drawing.filter = (int32_t *)(asset + filter_at);
    size own = {*drawing.scale, *drawing.filter};
    drawing.own = drawing.now = own;
    // A game that draws smaller already isn't made smaller than this again.
    float least = own.scale < scale ? own.scale : scale, smaller = own.scale * scale;
    drawing.smaller = (size){smaller > least ? smaller : least, FSR};
    use(drawing.smaller);
    return true;
}

void ph_picture_end(void) {
    if (drawing.scale) use(drawing.own);
    drawing.scale = NULL;
}

static void *(*own_target)(void *camera);  // the player's Camera.targetTexture
static void *target(void *camera) {
    void *texture = own_target(camera);
    if (drawing.scale && pthread_main_np()) use(texture ? drawing.own : drawing.smaller);
    return texture;
}

static bool named(const char *name, const char *wanted) {
    size_t n = strcspn(name, "(");  // some versions register the parameter types with the name
    return n == strlen(wanted) && !memcmp(name, wanted, n);
}

// Sees every icall the player registers (lib.c), before the question is asked: the function to register for it. Unity 6
// has the second name: it takes the camera's engine object and returns a handle for the texture, or 0.
void *ph_picture_icall(const char *name, void *fn) {
    if (!named(name, "UnityEngine.Camera::get_targetTexture") &&
        !named(name, "UnityEngine.Camera::get_targetTexture_Injected")) return fn;
    own_target = fn;
    return (void *)target;
}

// ---- the question --------------------------------------------------------------------------------------------------
// AppKit is looked up as in cursor.c. The player waits here, in the main thread's first call for the game's code: its own
// window and its input come later, and it leaves events alone until then (it once had a window of its own at this point,
// for the screen's resolution).
#define SEND(ret, ...) ((ret (*)(void *, void *, ##__VA_ARGS__))msg_send)  // SEND(ret, types...)(object, selector, ...)
static void *msg_send, *(*get_class)(const char *), *(*sel)(const char *);

static void *text(const char *s) {
    return SEND(void *, const char *)(get_class("NSString"), sel("stringWithUTF8String:"), s);
}

typedef struct {
    const char *title, *about, *own, *smaller, *quit;
} words;
static const words english = {
    "Which picture?",
    "Original: as the game draws it.\n\n"
    "Smoother: the 3D is drawn at %ld%% of the size, then enlarged and sharpened, for more frames per second. Menus and "
    "text drawn over it stay as they are.",
    "Original", "Smoother", "Quit"};
static const words chinese = {
    "这次用哪种画面？",
    "原版画质：和原来的游戏一样。\n\n"
    "流畅优先：3D 画面按 %ld%% 的尺寸绘制，再放大并锐化，帧数更高。叠在画面上的菜单和文字不受影响。",
    "原版画质", "流畅优先", "退出"};

static const words *spoken(void) {
    void *languages = SEND(void *)(get_class("NSLocale"), sel("preferredLanguages"));
    void *first = SEND(void *)(languages, sel("firstObject"));
    const char *code = first ? SEND(const char *)(first, sel("UTF8String")) : NULL;
    return code && !strncmp(code, "zh", 2) ? &chinese : &english;
}

enum { FIRST_BUTTON = 1000 };  // NSAlertFirstButtonReturn
static void ask(void) {
    const words *w = spoken();
    void *key = text(KEY), *defaults = SEND(void *)(get_class("NSUserDefaults"), sel("standardUserDefaults"));
    bool last = SEND(signed char, void *)(defaults, sel("boolForKey:"), key);
    void *alert = SEND(void *)(SEND(void *)(get_class("NSAlert"), sel("alloc")), sel("init"));
    void *about = SEND(void *, void *, ...)(get_class("NSString"), sel("stringWithFormat:"), text(w->about),
                                            (long)(scale * 100 + 0.5f));
    SEND(void, void *)(alert, sel("setMessageText:"), text(w->title));
    SEND(void, void *)(alert, sel("setInformativeText:"), about);
    void *own = SEND(void *, void *)(alert, sel("addButtonWithTitle:"), text(w->own));
    void *smaller = SEND(void *, void *)(alert, sel("addButtonWithTitle:"), text(w->smaller));
    void *quit = SEND(void *, void *)(alert, sel("addButtonWithTitle:"), text(w->quit));
    // Return takes the last answer; the buttons stay where they are.
    SEND(void, void *)(last ? own : smaller, sel("setKeyEquivalent:"), text(""));
    SEND(void, void *)(last ? smaller : own, sel("setKeyEquivalent:"), text("\r"));
    SEND(void, void *)(quit, sel("setKeyEquivalent:"), text("\033"));
    SEND(void, signed char)(SEND(void *)(get_class("NSApplication"), sel("sharedApplication")),
                            sel("activateIgnoringOtherApps:"), 1);
    long answer = SEND(long)(alert, sel("runModal")) - FIRST_BUTTON;
    if (answer == 2) _exit(0);  // nothing has been started yet
    ph_picture_smaller = answer == 1;
    if (ph_picture_smaller != last) SEND(void, signed char, void *)(defaults, sel("setBool:forKey:"), ph_picture_smaller, key);
    SEND(void)(alert, sel("release"));
}

// As the player starts the game's code (il2cpp_init).
void ph_picture_choose(void) {
    const char *set = getenv("PEHOST_PICTURE");
    if (set) {
        ph_picture_smaller = !strcmp(set, "smaller");
        return;
    }
    get_class = dlsym(RTLD_DEFAULT, "objc_getClass"), sel = dlsym(RTLD_DEFAULT, "sel_registerName");
    msg_send = dlsym(RTLD_DEFAULT, "objc_msgSend");
    void **app = dlsym(RTLD_DEFAULT, "NSApp");
    if (!get_class || !sel || !msg_send || !app || !*app || !pthread_main_np()) return;
    void *size = SEND(void *, void *)(SEND(void *)(get_class("NSBundle"), sel("mainBundle")),
                                      sel("objectForInfoDictionaryKey:"), text(KEY));
    float wanted = size ? SEND(float)(size, sel("floatValue")) : 0;
    if (!(wanted > 0 && wanted < 1)) return;
    scale = wanted;
    if (SEND(long)(*app, sel("activationPolicy")) == 0) ask();  // else it has no windows, and nobody could answer
}
#endif  // PH_LIB
