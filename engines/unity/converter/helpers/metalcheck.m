// metalcheck: compile translated Metal shader sources with this Mac's Metal compiler, the same runtime source
// compile Unity's Metal player does. Used by gameport's shader check (converter/gameport/validate.py).
//
//   metalcheck --probe   prints {"device": "<GPU name>", "window_server": true|false}, exit 0;
//                        exit 3 when there is no Metal device
//   metalcheck <dir> [<option>...]
//                        compiles every *.metal file in <dir> concurrently and prints one JSON line per file
//                        as soon as it is done: {"file": "<name>", "ok": true} or
//                        {"file": "<name>", "ok": false, "error": "<first 600 characters of the compiler log>"}
//     --language <n>.<m>       Metal language version (default: this Mac's newest)
//     --invariant              keep [[invariant]] positions invariant
//     --define <NAME>=<value>  preprocessor macro; may be repeated
//     --part <i>/<n>           only every n-th file, from the i-th (0 to n - 1): macOS gives each program 2 compiler
//                              processes, so several metalcheck side by side use more cores
//     --libraries <folder>     also writes each compiled library to <folder>/<name>.metallib (shader_library.py packs
//                              them) and adds "library": true to its line
// Exit codes: 0 done (also when files fail to compile), 2 usage or unreadable folder, 3 no Metal device.
// Build: converter/helpers/build_metalcheck.sh (Command Line Tools only).
#import <CoreGraphics/CoreGraphics.h>
#import <Foundation/Foundation.h>
#import <Metal/Metal.h>
#include <stdio.h>

static id<MTLDevice> find_device(void) {
    // Command-line tools must link CoreGraphics for a default device; fall back to the device list.
    id<MTLDevice> device = MTLCreateSystemDefaultDevice();
    if (!device) device = MTLCopyAllDevices().firstObject;
    return device;
}

// One JSON object per line; lines from different threads never interleave.
static void print_line(NSDictionary *object) {
    NSData *data = [NSJSONSerialization dataWithJSONObject:object
                                                   options:NSJSONWritingWithoutEscapingSlashes
                                                     error:nil];
    flockfile(stdout);
    fwrite(data.bytes, 1, data.length, stdout);
    fputc('\n', stdout);
    fflush(stdout);
    funlockfile(stdout);
}

// Metal's own writer for a compiled library (macOS 13 to 26). Not in the public headers, so it is looked up first.
@protocol LibraryWriter
- (BOOL)serializeToURL:(NSURL *)url error:(NSError **)error;
@end

static BOOL write_library(id<MTLLibrary> library, NSString *path) {
    if (![library respondsToSelector:@selector(serializeToURL:error:)]) return NO;
    return [(id<LibraryWriter>)library serializeToURL:[NSURL fileURLWithPath:path] error:nil];
}

static int usage(void) {
    fprintf(stderr, "usage: metalcheck --probe | metalcheck <folder with .metal files> [--language <n>.<m>] "
                    "[--invariant] [--define <NAME>=<value>]... [--part <i>/<n>] [--libraries <folder>]\n");
    return 2;
}

int main(int argc, const char *argv[]) {
    @autoreleasepool {
        if (argc < 2) return usage();
        MTLCompileOptions *options = [MTLCompileOptions new];
        NSMutableDictionary<NSString *, NSObject *> *macros = [NSMutableDictionary new];
        NSString *libraries = nil;
        unsigned part = 0, parts = 1;
        for (int i = 2; i < argc; i++) {
            const char *value = i + 1 < argc ? argv[i + 1] : NULL;
            unsigned major, minor;
            if (!strcmp(argv[i], "--invariant")) {
                options.preserveInvariance = YES;
                continue;
            }
            if (!value) return usage();
            if (!strcmp(argv[i], "--language") && sscanf(value, "%u.%u", &major, &minor) == 2) {
                options.languageVersion = (MTLLanguageVersion)(major << 16 | minor);
            } else if (!strcmp(argv[i], "--define") && strchr(value, '=')) {
                NSString *name = [[NSString alloc] initWithBytes:value length:strcspn(value, "=")
                                                        encoding:NSUTF8StringEncoding];
                macros[name] = [NSString stringWithUTF8String:strchr(value, '=') + 1];
            } else if (!strcmp(argv[i], "--part") && sscanf(value, "%u/%u", &part, &parts) == 2 && part < parts) {
            } else if (!strcmp(argv[i], "--libraries")) {
                libraries = [NSString stringWithUTF8String:value];
            } else {
                return usage();
            }
            i++;
        }
        if (macros.count) options.preprocessorMacros = macros;
        id<MTLDevice> device = find_device();
        if (!device) {
            fprintf(stderr, "no Metal device found (MTLCreateSystemDefaultDevice and MTLCopyAllDevices returned none)\n");
            return 3;
        }
        if (strcmp(argv[1], "--probe") == 0) {
            // A GUI (window server) session exists when the session dictionary does; a game needs one for its window.
            CFDictionaryRef session = CGSessionCopyCurrentDictionary();
            if (session) CFRelease(session);
            print_line(@{@"device": device.name ?: @"", @"window_server": @(session != NULL)});
            return 0;
        }
        NSString *dir = [NSString stringWithUTF8String:argv[1]];
        NSError *listError = nil;
        NSArray<NSString *> *names = [[NSFileManager defaultManager] contentsOfDirectoryAtPath:dir error:&listError];
        if (!names) {
            fprintf(stderr, "cannot read %s: %s\n", argv[1], listError.localizedDescription.UTF8String);
            return 2;
        }
        NSArray<NSString *> *files = [[names filteredArrayUsingPredicate:
                                       [NSPredicate predicateWithFormat:@"SELF ENDSWITH '.metal'"]]
                                      sortedArrayUsingSelector:@selector(compare:)];
        size_t mine = files.count > part ? (files.count - part - 1) / parts + 1 : 0;
        dispatch_apply(mine, DISPATCH_APPLY_AUTO, ^(size_t i) {
            @autoreleasepool {
                NSString *name = files[part + i * parts];
                NSString *path = [dir stringByAppendingPathComponent:name];
                NSError *error = nil;
                NSString *source = [NSString stringWithContentsOfFile:path encoding:NSUTF8StringEncoding error:&error];
                id<MTLLibrary> library = nil;
                if (source) {
                    error = nil;
                    library = [device newLibraryWithSource:source options:options error:&error];
                }
                if (library) {
                    NSString *out = [[libraries stringByAppendingPathComponent:name.stringByDeletingPathExtension]
                                     stringByAppendingPathExtension:@"metallib"];
                    if (libraries && write_library(library, out))
                        print_line(@{@"file": name, @"ok": @YES, @"library": @YES});
                    else
                        print_line(@{@"file": name, @"ok": @YES});
                } else {
                    NSString *message = error.localizedDescription ?: @"unknown error";
                    if (message.length > 600) message = [message substringToIndex:600];
                    print_line(@{@"file": name, @"ok": @NO, @"error": message});
                }
            }
        });
    }
    return 0;
}
