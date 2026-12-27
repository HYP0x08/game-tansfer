// The picture chosen as the game starts (picture.c), with a made-up engine and AppKit as in Unity's Mac player
// (test_il2cpp.PehostRuntimeTests). No window is shown: the test answers the question in place of the player, and keeps
// the app's preferences itself. Built with pehost's runtime sources and AppKit. Prints "N checks, F failed".
#include <setjmp.h>
#include <stdio.h>
#include <unistd.h>

static jmp_buf left;
#define _exit(code) longjmp(left, 1)
#include "picture.c"

#define BOOL objc_bool  // not Windows's
#include <objc/message.h>
#include <objc/runtime.h>
#undef BOOL

void ph_dll_notify(DWORD reason) { (void)reason; }  // lib.c's: no DLL is loaded here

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

// ---- the engine ------------------------------------------------------------------------------------------------------
typedef struct {
    const char *pipeline;  // its class
    float other, scale;
    int32_t filter;
} asset_object;
static char domain, assembly, image, manager, render_loop, another_method;

uint64_t ph_api(int i, int n, const uint64_t *a) {
    (void)n;
    const char *text = n > 1 ? (const char *)a[1] : NULL;
    switch (i) {
    case API_il2cpp_domain_get: return (uint64_t)&domain;
    case API_il2cpp_domain_assembly_open:
        return a[0] == (uint64_t)&domain && !strcmp(text, "UnityEngine.CoreModule") ? (uint64_t)&assembly : 0;
    case API_il2cpp_assembly_get_image: return a[0] == (uint64_t)&assembly ? (uint64_t)&image : 0;
    case API_il2cpp_class_from_name:
        return a[0] == (uint64_t)&image && !strcmp(text, "UnityEngine.Rendering") &&
                       !strcmp((const char *)a[2], "RenderPipelineManager") ? (uint64_t)&manager : 0;
    case API_il2cpp_class_get_method_from_name:
        return a[0] == (uint64_t)&manager && !strcmp(text, "DoRenderLoop_Internal") && (int)a[2] == -1
                   ? (uint64_t)&render_loop : 0;
    case API_il2cpp_object_get_class: return (uint64_t)((asset_object *)a[0])->pipeline;
    case API_il2cpp_class_get_field_from_name:  // a field is its name; only one pipeline has the two
        return strcmp((const char *)a[0], "universal") ? 0 : a[1];
    case API_il2cpp_field_get_offset:
        return !strcmp((const char *)a[0], "m_RenderScale") ? offsetof(asset_object, scale)
               : !strcmp((const char *)a[0], "m_UpscalingFilter") ? offsetof(asset_object, filter) : 0;
    }
    printf("FAIL: unexpected il2cpp call %d\n", i);
    failed++;
    return 0;
}

static void *texture;  // the player's Camera.targetTexture answers with this
static void *get_target(void *camera) { return (void)camera, texture; }
static void other(void) {}

static void draws(void *asset_, float scale_, int filter, float drawn) {  // one frame, with the game's own settings
    asset_object *asset = asset_;
    void *args[] = {asset};
    asset->scale = scale_, asset->filter = filter;
    CHECK(ph_picture_begin(&render_loop, args), "not taken for the render loop");
    CHECK(asset->scale == drawn && asset->filter == 3, "%g is drawn at %g, filter %d", scale_, asset->scale, asset->filter);
    ph_picture_end();
    CHECK(asset->scale == scale_ && asset->filter == filter, "put back: %g, %d", asset->scale, asset->filter);
}

static void *elsewhere(void *args) { return (void *)(uintptr_t)ph_picture_begin(&render_loop, args); }

static void drawing_smaller(void) {
    asset_object asset = {"universal", 5, 1, 0}, foreign = {"high definition", 5, 1, 0};
    void *args[] = {&asset}, *foreign_args[] = {&foreign}, *none[] = {NULL};
    CHECK(!ph_picture_begin(&another_method, args) && asset.scale == 1, "another method");
    CHECK(!ph_picture_begin(&render_loop, none), "without a render pipeline");
    CHECK(!ph_picture_begin(&render_loop, foreign_args) && foreign.scale == 1, "another render pipeline");
    draws(&asset, 1, 0, 0.75f);
    draws(&asset, 2, 1, 1.5f);
    draws(&asset, 0.8f, 0, 0.75f);  // already smaller: no smaller than 0.75
    draws(&asset, 0.5f, 2, 0.5f);
    CHECK(asset.other == 5, "another field changed");
    pthread_t thread;
    void *began;
    pthread_create(&thread, NULL, elsewhere, args);
    pthread_join(thread, &began);
    CHECK(!began, "a call on another thread is not the frame");

    // Cameras that draw into a texture keep the size: the pipeline asks for it before it reads the settings.
    CHECK(ph_picture_icall("UnityEngine.Camera::get_targetTextureX", (void *)other) == (void *)other, "wrapped");
    CHECK(ph_picture_icall("UnityEngine.Camera::get_target", (void *)other) == (void *)other, "wrapped");
    void *(*target_texture)(void *) = ph_picture_icall("UnityEngine.Camera::get_targetTexture()", (void *)get_target);
    CHECK((void *)target_texture != (void *)get_target, "not wrapped");
    CHECK(ph_picture_icall("UnityEngine.Camera::get_targetTexture", (void *)get_target) == (void *)target_texture,
          "without parameter types");
    CHECK(ph_picture_icall("UnityEngine.Camera::get_targetTexture_Injected(System.IntPtr)", (void *)get_target) ==
          (void *)target_texture, "Unity 6's name");
    CHECK(ph_picture_icall("UnityEngine.Camera::get_targetTexture_InjectedX", (void *)other) == (void *)other, "wrapped");
    asset.scale = 1, asset.filter = 1, texture = &domain;
    CHECK(target_texture(NULL) == &domain && asset.scale == 1, "outside a frame");
    ph_picture_begin(&render_loop, args);
    CHECK(target_texture(NULL) == &domain && asset.scale == 1 && asset.filter == 1, "a texture: %g", asset.scale);
    texture = NULL;
    CHECK(!target_texture(NULL) && asset.scale == 0.75f && asset.filter == 3, "then the screen: %g", asset.scale);
    texture = &domain, target_texture(NULL);
    ph_picture_end();
    CHECK(asset.scale == 1 && asset.filter == 1, "put back: %g, %d", asset.scale, asset.filter);

    // What the game sets in the middle of a frame stays, and the other setting is its own again.
    ph_picture_begin(&render_loop, args);
    asset.scale = 0.6f;
    texture = NULL, target_texture(NULL);
    CHECK(asset.scale == 0.6f && asset.filter == 1, "the game's own size: %g, %d", asset.scale, asset.filter);
    target_texture(NULL);
    ph_picture_end();
    CHECK(asset.scale == 0.6f && asset.filter == 1, "after the frame: %g, %d", asset.scale, asset.filter);
    ph_picture_begin(&render_loop, args);
    asset.filter = 2;
    ph_picture_end();
    CHECK(asset.scale == 0.6f && asset.filter == 2, "the game's own filter: %g, %d", asset.scale, asset.filter);
    draws(&asset, 1, 0, 0.75f);  // and the next frame is drawn smaller again
}

// ---- the question ----------------------------------------------------------------------------------------------------
#define OBJ(ret, ...) ((ret (*)(id, SEL, ##__VA_ARGS__))objc_msgSend)
static float size_in_info = 0.75f;  // Info.plist (0: not there)
static long policy, answer;         // the app's activation policy; the button pressed
static bool last;                   // the preference
static int asked, saved, activated;
static char title[200], about[600], keys[4][4], buttons[4][40];

static const char *utf8(id string) { return OBJ(const char *)(string, sel_registerName("UTF8String")); }
static void replace(Class cls, const char *name, void *to) {
    method_setImplementation(class_getInstanceMethod(cls, sel_registerName(name)), (IMP)to);
}
static bool our_key(id key) { return !strcmp(utf8(key), "GamePorterSmallerPicture"); }
static id info_key(id self, SEL cmd, id key) {
    (void)self, (void)cmd;
    return our_key(key) && size_in_info
               ? OBJ(id, float)((id)objc_getClass("NSNumber"), sel_registerName("numberWithFloat:"), size_in_info) : NULL;
}
static signed char (*own_bool_for)(id, SEL, id);
static signed char bool_for(id self, SEL cmd, id key) { return our_key(key) ? last : own_bool_for(self, cmd, key); }
static void (*own_set_bool)(id, SEL, signed char, id);
static void set_bool(id self, SEL cmd, signed char value, id key) {
    if (our_key(key)) last = value, saved++;
    else own_set_bool(self, cmd, value, key);
}
static long activation_policy(id self, SEL cmd) { return (void)self, (void)cmd, policy; }
static void activate(id self, SEL cmd, signed char others) { (void)self, (void)cmd, (void)others, activated++; }
static long run_modal(id self, SEL cmd) {  // in place of the player
    (void)cmd;
    asked++;
    snprintf(title, sizeof title, "%s", utf8(OBJ(id)(self, sel_registerName("messageText"))));
    snprintf(about, sizeof about, "%s", utf8(OBJ(id)(self, sel_registerName("informativeText"))));
    id list = OBJ(id)(self, sel_registerName("buttons"));
    unsigned long n = OBJ(unsigned long)(list, sel_registerName("count"));
    CHECK(n == 3, "%lu buttons", n);
    for (unsigned long i = 0; i < n && i < 4; i++) {
        id button = OBJ(id, unsigned long)(list, sel_registerName("objectAtIndex:"), i);
        snprintf(buttons[i], sizeof buttons[i], "%s", utf8(OBJ(id)(button, sel_registerName("title"))));
        snprintf(keys[i], sizeof keys[i], "%s", utf8(OBJ(id)(button, sel_registerName("keyEquivalent"))));
    }
    return 1000 + answer;
}

static bool choose(void) {  // false: the player chose to quit
    ph_picture_smaller = false, asked = saved = activated = 0;
    if (setjmp(left)) return false;
    ph_picture_choose();
    return true;
}

static void question(void) {
    ph_picture_choose();
    CHECK(!ph_picture_smaller, "before there is an app");
    replace(objc_getClass("NSBundle"), "objectForInfoDictionaryKey:", info_key);
    Class defaults = objc_getClass("NSUserDefaults");
    own_bool_for = (void *)method_getImplementation(class_getInstanceMethod(defaults, sel_registerName("boolForKey:")));
    own_set_bool = (void *)method_getImplementation(class_getInstanceMethod(defaults, sel_registerName("setBool:forKey:")));
    replace(defaults, "boolForKey:", bool_for);
    replace(defaults, "setBool:forKey:", set_bool);
    replace(objc_getClass("NSApplication"), "activationPolicy", activation_policy);
    replace(objc_getClass("NSApplication"), "activateIgnoringOtherApps:", activate);
    replace(objc_getClass("NSAlert"), "runModal", run_modal);
    OBJ(id)((id)objc_getClass("NSApplication"), sel_registerName("sharedApplication"));

    CHECK(choose() && asked == 1 && activated == 1 && !ph_picture_smaller, "the first time: asked %d", asked);
    CHECK(!strcmp(keys[0], "\r") && !keys[1][0] && !strcmp(keys[2], "\033"), "Return takes the game's own picture");
    CHECK(!saved, "nothing to remember");
    CHECK(title[0] && strstr(about, buttons[0]) && strstr(about, buttons[1]) && strstr(about, "75%") && buttons[2][0],
          "the words: %s / %s / %s / %s / %s", title, about, buttons[0], buttons[1], buttons[2]);
    answer = 1;
    CHECK(choose() && ph_picture_smaller && saved == 1 && last, "the smaller one, remembered (%d)", saved);
    CHECK(choose() && ph_picture_smaller && !saved, "again");
    CHECK(!keys[0][0] && !strcmp(keys[1], "\r"), "Return takes the last answer");
    answer = 2;
    CHECK(!choose() && !ph_picture_smaller && last, "quitting keeps the last answer");
    answer = 0;
    CHECK(choose() && !ph_picture_smaller && saved == 1 && !last, "back to the game's own");

    answer = 1;
    size_in_info = 0;
    CHECK(choose() && !asked && !ph_picture_smaller, "an app without the key asks nothing");
    size_in_info = 0.6f;
    CHECK(choose() && asked && strstr(about, "60%"), "another size: %s", about);
    draws(&(asset_object){"universal", 0, 1, 0}, 1, 0, 0.6f);
    policy = 2;
    CHECK(choose() && !asked && !ph_picture_smaller, "an app without windows asks nothing");
    setenv("PEHOST_PICTURE", "smaller", 1);
    CHECK(choose() && !asked && ph_picture_smaller, "answered by the environment: smaller");
    setenv("PEHOST_PICTURE", "original", 1);
    policy = 0;
    CHECK(choose() && !asked && !ph_picture_smaller, "answered by the environment: original");
}

int main(void) {
    drawing_smaller();
    question();
    printf("%d checks, %d failed\n", checks, failed);
    return failed != 0;
}
