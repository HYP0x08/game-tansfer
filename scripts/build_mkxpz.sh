#!/bin/bash
# Build mkxp-z, the free engine that plays RPG Maker XP, VX and VX Ace games, for Apple Silicon Macs. All sources are
# pinned.
#
#   scripts/build_mkxpz.sh [<output folder> [<work folder>]]
#
# Output (default: the converter's own cache, tools/runtimes/mkxp-z/<version>):
#   mkxp-z.app/  stdlib/ (Ruby's standard library)  scripts/ (mkxp-z's compatibility scripts)  LICENSE.txt  BUILD.txt
#   build_mkxpz.sh (this script: the GPL wants it to go along with the program)
# The work folder (default: a temporary one, removed at the end) needs about 2.5 GB. A second run with the same work
# folder goes on where the first one stopped.
#
# Needs Xcode (not only its Command Line Tools: mkxp-z compiles its settings window with ibtool), cmake and ninja.
# meson and bison are fetched and used from the work folder; nothing is installed on this Mac.
#
# Why not the project's own builds: they crash at the start (docs/rpgmaker-xp-vx-ace.md, "The runtime").
set -euo pipefail

VERSION=2.4.2-a8f9d9e-gt3                             # VERSION in engines/rpgmaker_rgss.py has to be the same
COMMIT=a8f9d9ee331034b7778d0f6c3a5603de8b87388f       # branch "dev" of 2026-11-22, 1100 commits after tag v2.4.2
REPO=https://github.com/mkxp-z/mkxp-z.git
SDL_IMAGE=d3c6d5963dbe438bcae0e2b6f3d7cfea23d02829    # tag release-2.6.3; the one dependency mkxp-z doesn't pin by hash
MESON=1.9.2                                           # the last one for Python 3.9, which macOS's own python3 is
MESON_SHA=3499b59bb23982496e01e57b4103ac2f826f9c3a3f59e507a0a832487fe55e3d
BISON=3.8.2                                           # macOS has 2.3, too old for Ruby's grammar
BISON_SHA=9bba0214ccf7f1079c5d59210045227bcf619519840ebfa80cd3849cff5a5bf2
JOBS=${JOBS:-6}

say() { printf '\n== %s\n' "$*"; }
fail() { printf 'Not built: %s\n' "$*" >&2; exit 1; }

root=$(cd "$(dirname "$0")/.." && pwd)
out=${1:-$root/tools/runtimes/mkxp-z/$VERSION}
[[ $out = /* ]] || out=$PWD/$out
[[ ! -e $out/mkxp-z.app ]] || fail "$out/mkxp-z.app exists already. Move it away first."
if [[ -n ${2:-} ]]; then
  mkdir -p "$2"; work=$(cd "$2" && pwd -P)
else
  work=$(mktemp -d "${TMPDIR:-/tmp}/mkxpz-build.XXXXXX"); work=$(cd "$work" && pwd -P)
  trap 'rm -rf "$work"' EXIT
fi
[[ $work != *[[:space:]]* ]] || fail "the work folder's path has a space in it, which Ruby's build can't handle."
[[ $work != /private/tmp/* ]] || fail "the work folder can't be below /tmp: cmake calls that /tmp, meson /private/tmp."

[[ $(uname -m) = arm64 ]] || fail "this needs a Mac with Apple Silicon."
/usr/bin/xcrun --find ibtool >/dev/null 2>&1 || fail "Xcode is needed (the Command Line Tools alone have no ibtool)."
bin=$work/bin; mkdir -p "$bin" "$work/downloads"
for tool in cmake ninja; do
  found=$(command -v "$tool") || fail "$tool is needed (from Homebrew or MacPorts)."
  ln -sf "$found" "$bin/$tool"
done
# Only macOS's own programs besides these two: nothing from Homebrew or MacPorts may end up in the result.
export PATH=$bin:/usr/bin:/bin:/usr/sbin:/sbin
unset CPATH C_INCLUDE_PATH CPLUS_INCLUDE_PATH LIBRARY_PATH PKG_CONFIG_PATH CMAKE_PREFIX_PATH CFLAGS CXXFLAGS LDFLAGS \
  SDKROOT MACOSX_DEPLOYMENT_TARGET RUBYOPT RUBYLIB PYTHONPATH 2>/dev/null || true
export LC_ALL=en_US.UTF-8

fetch() {  # url sha256 file
  if [[ ! -f $3 ]] || [[ $(shasum -a 256 "$3" | cut -d' ' -f1) != "$2" ]]; then
    curl -fsSL --retry 3 -o "$3.part" "$1"
    [[ $(shasum -a 256 "$3.part" | cut -d' ' -f1) = "$2" ]] || fail "$1 isn't the expected file (wrong checksum)."
    mv "$3.part" "$3"
  fi
}

say "Tools: meson $MESON, bison $BISON"
fetch "https://github.com/mesonbuild/meson/releases/download/$MESON/meson-$MESON.tar.gz" $MESON_SHA \
  "$work/downloads/meson.tar.gz"
[[ -d $work/meson-$MESON ]] || tar -xzf "$work/downloads/meson.tar.gz" -C "$work"
printf '#!/bin/sh\nexec /usr/bin/python3 "%s/meson-%s/meson.py" "$@"\n' "$work" "$MESON" > "$bin/meson"
chmod +x "$bin/meson"
if [[ ! -x $work/bison/bin/bison ]]; then
  fetch "https://ftpmirror.gnu.org/bison/bison-$BISON.tar.xz" $BISON_SHA "$work/downloads/bison.tar.xz"
  tar -xJf "$work/downloads/bison.tar.xz" -C "$work"
  (cd "$work/bison-$BISON" && ./configure --prefix="$work/bison" --disable-nls && make -j"$JOBS" && make install) \
    > "$work/bison.log" 2>&1 || { tail -30 "$work/bison.log"; fail "bison."; }
  rm -rf "$work/bison-$BISON"
fi
ln -sf "$work/bison/bin/bison" "$bin/bison"

say "Source: mkxp-z ${COMMIT:0:7}"
src=$work/mkxp-z
if [[ ! -d $src/.git ]]; then
  git init -q "$src"
  git -C "$src" remote add origin "$REPO"
fi
if [[ $(git -C "$src" rev-parse -q --verify HEAD || true) != "$COMMIT" ]]; then
  git -C "$src" fetch -q --depth 1 origin "$COMMIT"
  git -C "$src" checkout -q FETCH_HEAD
fi
[[ $(git -C "$src" rev-parse HEAD) = "$COMMIT" ]] || fail "the source isn't at the expected commit."

# Our only changes to the source, all checked. The document mentioned above has the whole story of each.
change() {  # file, expression for perl, text that must be there once afterwards
  [[ $1 != subprojects/* || -e $src/$1.orig ]] || cp "$src/$1" "$src/$1.orig"  # git doesn't know these
  grep -qF -- "$3" "$src/$1" || /usr/bin/perl -0pi -e "$2" "$src/$1"
  [[ $(grep -cF -- "$3" "$src/$1") = 1 ]] || fail "$1 isn't as expected."
}
# mkxp-z refuses to start when the game is below ~/Downloads, which is where many people keep them. The check protects
# games that lie next to the program; ours are inside the app, which can always read its own files.
from='#ifdef __APPLE__(\n    \{\n        std::string downloadsPath)'
change src/main.cpp "s|$from|#if 0 // Game Transfer: the game is inside the app\$1|" '#if 0 // Game Transfer:'
# MIDI music needs a file with instruments. macOS has one, in the format DLS. mkxp-z's synthesizer can read that, but
# the support for it is switched off.
change src/meson.build "s|'enable-native-dls': false|'enable-native-dls': true|" "'enable-native-dls': true"
# mkxp.json is read in the Mac's old default encoding, then once more in a guessed one. Ours is UTF-8.
change src/filesystem/filesystemImplApple.mm \
  's|(stringWithContentsOfFile: PATHTONS\(path\))\]|$1 encoding: NSUTF8StringEncoding error: nil]|' \
  'PATHTONS(path) encoding: NSUTF8StringEncoding error: nil]'
change src/config.cpp 's|json::parse5\(Encoding::convertString\(cfg\)\)|json::parse5(cfg)|' 'json::parse5(cfg)'
# Below /private (where macOS has its temporary folders) no file is found: one side of a comparison lacks "/private".
from='(\n +)(nspath = \[nspath stringByReplacingOccurrencesOfString:)pwd( withString:@""\];)'
to='$1$2pwd$3$1if ([pwd hasPrefix:@"/private/"]) $2\[pwd substringFromIndex:8]$3'
change src/filesystem/filesystemImplApple.mm "s|$from|$to|" '[pwd substringFromIndex:8]'
# No picture or sound with a letter like ダ, é or 한 in its name was ever found: macOS's functions for paths take such
# letters apart (タ and ゛), and the engine compared that with the names in the game's folder or archive. Now it compares
# names with every letter in one piece, whatever program has unpacked the game. Small and capital ones are the same, as
# on Windows, also for é and É or г and Г, not only for a to z. Files are opened with the name that they have. mkxp-z's
# own way of putting letters together (toNFC) never came to an end when a name had an emoji in it.
cat > "$src/src/filesystem/composed.h" <<'HEADER'
// Game Transfer: a name with every letter in one piece, as Windows writes it. lower: in small letters, for comparing.
// Characters that are only another form of one (U+F900 and others) stay as they are: macOS never takes them apart.
#pragma once
#include <string>

std::string composed(const std::string &name, bool lower = false);

#ifdef __OBJC__  // only in filesystemImplApple.mm: a Rect is in Apple's headers and in mkxp-z's
#include <CoreFoundation/CoreFoundation.h>

std::string composed(const std::string &given, bool lower) {
  std::string name(given);
  bool ascii = true;
  for (char &byte : name) {
    ascii = ascii && !(byte & 128);
    if (lower && byte >= 'A' && byte <= 'Z')
      byte += 'a' - 'A';
  }
  CFStringRef text = ascii ? nullptr : CFStringCreateWithBytes(
    nullptr, reinterpret_cast<const UInt8 *>(name.data()), name.size(), kCFStringEncodingUTF8, false);
  if (!text)  // nothing more to do, or no UTF-8
    return name;
  auto stays = [text](CFIndex at) {
    UniChar unit = CFStringGetCharacterAtIndex(text, at);
    return (unit >= 0x2000 && unit < 0x3000) || (unit >= 0xF900 && unit < 0xFB00) || unit == 0xD87E ||
      (at && CFStringGetCharacterAtIndex(text, at - 1) == 0xD87E);  // U+2F800 to 2FBFF are two units each
  };
  CFMutableStringRef out = CFStringCreateMutable(nullptr, 0);
  for (CFIndex from = 0, to, size = CFStringGetLength(text); from < size; from = to) {
    for (to = from + 1; to < size && stays(to) == stays(from);)
      ++to;
    CFStringRef part = CFStringCreateWithSubstring(nullptr, text, CFRangeMake(from, to - from));
    CFMutableStringRef piece = CFStringCreateMutableCopy(nullptr, 0, part);
    if (!stays(from))
      CFStringNormalize(piece, kCFStringNormalizationFormC);
    CFStringAppend(out, piece);
    CFRelease(piece);
    CFRelease(part);
  }
  if (lower) {
    CFStringLowercase(out, nullptr);  // the last letter of a Greek word gets a form of its own
    CFStringFindAndReplace(out, CFSTR("\u03c2"), CFSTR("\u03c3"), CFRangeMake(0, CFStringGetLength(out)), 0);
  }
  std::string better(CFStringGetMaximumSizeForEncoding(CFStringGetLength(out), kCFStringEncodingUTF8) + 1, '\0');
  bool done = CFStringGetCString(out, &better[0], better.size(), kCFStringEncodingUTF8);
  CFRelease(out);
  CFRelease(text);
  return done ? std::string(better.c_str()) : name;
}
#endif
HEADER
git -C "$src" add -N src/filesystem/composed.h  # for BUILD.txt
change src/filesystem/filesystemImplApple.mm 's|(#import "filesystemImpl.h"\n)|$1#import "composed.h"\n|' \
  '#import "composed.h"'
change src/filesystem/filesystemImplApple.mm 's|std::string\((NSTOPATH\(nspath\))\)|composed($1)|' \
  'composed(NSTOPATH(nspath))'
names=src/filesystem/filesystem.cpp
change $names 's|(#include "filesystem.h"\n)|$1#include "composed.h"\n|' '#include "composed.h"'
change $names 's|(static void strTolower\(std::string &str\) \{\n).*?\n\}|$1  str = composed(str, true);\n}|s' \
  'str = composed(str, true);'
change $names 's|data\.toNFC\(fullPath\);|// Game Transfer: done by strTolower|' '// Game Transfer: done by strTolower'
from='( +)(std::string filename_nm = normalize\(filename, false, false\);\n)'
change $names "s|$from|\$1\$2\$1if (p->havePathCache)\n\$1  strTolower(filename_nm);\n|" 'strTolower(filename_nm);'
from='    \n  std::transform\(fn_lower\.begin.*?\n  \}\);\n'
change $names "s|$from|  strTolower(fn_lower);\n|s" 'strTolower(fn_lower);'
from='(  const char \*fullPath;\n\n  if \(data\.stopSearching\)\n    return PHYSFS_ENUM_STOP;\n)'
to='$1\n  std::string piece;  // without its list of all files, the engine sees the names as the disk has them\n'
to+='  if (!data.pathTrans)\n    filename = (piece = composed(filename)).c_str();\n'
change $names "s|$from|$to|" 'filename = (piece = composed(filename)).c_str();'
# Errors are only shown in a window. A test start, where nobody sees that, has to find them in the output.
change binding/binding-mri.cpp \
  's|(static void showMsg\(const std::string &msg\) \{\n)|$1    Debug() << "Message:" << msg;\n|' \
  'Debug() << "Message:" << msg;'
# A test start that nobody sees: SDL has a driver without windows, "offscreen". It is switched on below, and here
# everything that would show or need a window without it.
cat > "$src/src/offscreen.h" <<'HEADER'
// Game Transfer: with SDL_VIDEODRIVER=offscreen (a test start) the game has no window, and macOS keeps the program from
// the screen. So nothing else may open a window or ask for the screen.
#pragma once
#include <SDL.h>
#include <csignal>
#include <cstring>
#include <initializer_list>
#include <unistd.h>

inline bool offscreen() {
  const char *driver = SDL_GetHint(SDL_HINT_VIDEODRIVER);
  return driver && std::strcmp(driver, "offscreen") == 0;
}

// When a program crashes, macOS shows a window. It doesn't when the program ends by itself.
inline void crashWithoutWindow() {
  for (int number : {SIGABRT, SIGBUS, SIGFPE, SIGILL, SIGSEGV, SIGSYS, SIGTRAP})
    std::signal(number, [](int signal) { _exit(128 + signal); });
}

#define SDL_ShowSimpleMessageBox(...) (offscreen() ? 0 : SDL_ShowSimpleMessageBox(__VA_ARGS__))
#define initTouchBar(...) (offscreen() ? void() : initTouchBar(__VA_ARGS__))
#define updateTouchBarFPSDisplay(...) (offscreen() ? void() : updateTouchBarFPSDisplay(__VA_ARGS__))
#define openSettingsWindow() (offscreen() ? void() : openSettingsWindow())
HEADER
git -C "$src" add -N src/offscreen.h  # for BUILD.txt
for file in src/main.cpp src/eventthread.cpp; do
  change $file 's|(#include "TouchBar.h"\n)|$1#include "offscreen.h"\n|' '#include "offscreen.h"'
done
change src/main.cpp 's|(\nint main\(int argc, char \*argv\[\]\) \{\n)|$1    if (offscreen()) crashWithoutWindow();\n|' \
  'if (offscreen()) crashWithoutWindow();'
change src/main.cpp 's|mkxp_sys::getScalingFactor\(\), conf|offscreen() ? 1 : mkxp_sys::getScalingFactor(), conf|' \
  'offscreen() ? 1 : mkxp_sys::getScalingFactor(), conf'

say "Setting up the build (downloads about 150 MB of sources, each checked against mkxp-z's own list of checksums)"
# As mkxp-z's own builds (macos/meson-arm64.txt, .github/workflows/autobuild.yml), but:
# - macOS's own iconv. With the GNU one that mkxp-z would link, every game crashes at "Loading path cache...", because
#   only Apple's knows the encoding "utf-8-mac" (https://github.com/mkxp-z/mkxp-z/issues/396);
# - a built-in font with Chinese and Japanese characters, for games that use fonts of Windows. The normal one has none;
# - ANGLE, which draws with Metal, has to be there: when something for it is missing, it is left out without an error,
#   and mkxp-z uses Apple's old OpenGL, where the picture is wrong after the window's size has changed. Without its
#   Vulkan part, which macOS can't use, and then also without X11, which its build file would take for present;
# - SDL's driver without windows, for test starts;
# - no ccache, no link-time optimization.
options=(-Diconv_system=enabled -Dcjk_fallback_font=true
  -Dangle=enabled -Dangle_metal=enabled -Dangle_vulkan=disabled -Dangle:x11=disabled
  -Dsdl2:use_video_offscreen=enabled)
cat > "$work/arm64.txt" <<'CROSS'
[constants]
target = ['--target=arm64-apple-macos11.0']

[binaries]
c = ['clang'] + target
cpp = ['clang++'] + target
objc = ['clang'] + target
objcpp = ['clang++'] + target
ibtool = 'ibtool'
ar = 'ar'
strip = 'strip'
cmake = 'cmake'

[host_machine]
system = 'darwin'
cpu_family = 'aarch64'
cpu = 'aarch64'
endian = 'little'

[cmake]
CMAKE_IGNORE_PREFIX_PATH = ['/opt/local', '/opt/homebrew', '/usr/local']
CROSS
export MESON_PACKAGE_CACHE_DIR=$work/downloads
settings="$(cat "$work/arm64.txt") ${options[*]}"
if [[ ! -f $work/build/build.ninja || $(cat "$work/build/settings.txt" 2>/dev/null) != "$settings" ]]; then
  rm -rf "$work/build"
  (cd "$src" && meson setup --prefix "$work/artifact" --cross-file "$work/arm64.txt" --buildtype release -Dstrip=true \
    "${options[@]}" "$work/build")
  printf '%s\n' "$settings" > "$work/build/settings.txt"
fi
[[ $(git -C "$src/subprojects/sdl2_image" rev-parse HEAD) = "$SDL_IMAGE" ]] ||
  fail "SDL_image isn't at the expected commit."
# The driver without windows asks for a list of graphics cards, which ANGLE doesn't have. SDL's others take the default.
offscreen=subprojects/SDL2-2.28.1/src/video/offscreen/SDL_offscreenopengles.c
change $offscreen 's|SDL_EGL_LoadLibraryOnly\(_this, path\)|SDL_EGL_LoadLibrary(_this, path, EGL_DEFAULT_DISPLAY, 0)|' \
  'SDL_EGL_LoadLibrary(_this, path, EGL_DEFAULT_DISPLAY, 0)'
change $offscreen 's|ret = SDL_EGL_InitializeOffscreen\(_this, 0\);|_this->egl_data->is_offscreen = SDL_TRUE;|' \
  '_this->egl_data->is_offscreen = SDL_TRUE;'
# Ruby leaves some characters out of a path that can't be seen (U+200C, as in بازی‌ها, Persian for games, and U+200D in
# many emojis), because the old disks of a Mac ignored them. Today's don't: a game in such a folder didn't start.
paths=subprojects/ruby-3_1_3/file.c
change $paths 's|int n = (ignored_char_p\(s, fend, enc\);)|int n = 0 && $1|' \
  'int n = 0 && ignored_char_p(s, fend, enc);'
if grep -qE '/opt/(local|homebrew)/(lib|include)|/usr/local/(lib|include)' "$work/build/build.ninja"; then
  rm -rf "$work/build"
  fail "the build would use libraries of Homebrew or MacPorts."
fi

say "Building (this takes a while)"
ninja -C "$work/build" -j"$JOBS"
rm -rf "$work/artifact"
meson install -C "$work/build" --no-rebuild --tags mkxp-z-bundle

say "Checking the result"
app=$work/artifact/mkxp-z.app
mv "$work/artifact/mkxp-z.aarch64.app" "$app"
program=$app/Contents/MacOS/bundle_mkxp-z
[[ $(lipo -archs "$program") = arm64 ]] || fail "the program isn't for arm64."
if otool -L "$program" | tail -n +2 | grep -vE '^[[:space:]]+(/usr/lib/|/System/Library/)'; then
  fail "the program needs the libraries above, which other Macs don't have."
fi
LC_ALL=C grep -q 'ANGLE Metal Renderer' "$program" || fail "ANGLE isn't in the program."
LC_ALL=C grep -q 'SDL offscreen video driver' "$program" || fail "SDL's driver without windows isn't in the program."
# Ruby's error messages have the work folder's path in them, which may contain the user's name, and all of this gets
# into every converted game. The text put there instead has the same length, so nothing in the program moves.
filler=$(printf '%s' "$work" | tr -c / x)
(grep -rlF -e "$work" "$work/artifact" || true) | while IFS= read -r file; do
  /usr/bin/perl -pi -e "s|\Q$work\E|$filler|g" "$file"
done
if grep -rlF -e "$work" -e "$HOME/" "$work/artifact"; then
  fail "the files above have names of folders on this Mac in them."
fi
# The libraries in it have licenses of their own, which want their texts to go along.
cat >> "$work/artifact/LICENSE.txt" <<'INFO'


mkxp-z contains the libraries below, under their own licenses, and the font WenQuanYi Micro Hei (Apache License, version
2.0: the text of OpenSSL's license).
INFO
(cd "$src/subprojects" && { ls freetype-*/docs/FTL.TXT sdl2_image/external/jpeg/README
  find -- */ sdl2_image/external/*/ -maxdepth 1 -type f ! -name '*.build' ! -name '*.ja' \( -iname 'licen[cs]e*' \
    -o -iname 'copying*' -o -iname 'copyright*' -o -iname 'notice*' -o -iname 'patents*' -o -name LEGAL \)
  } | tr -s / | LC_ALL=C sort -u | while IFS= read -r name; do
    printf '\n\n==== %s\n\n' "$name"
    cat "$name"
  done
) >> "$work/artifact/LICENSE.txt"
[[ $(grep -c '^==== ' "$work/artifact/LICENSE.txt") -ge 30 ]] || fail "the texts of the libraries' licenses are missing."
cat > "$work/artifact/BUILD.txt" <<INFO
mkxp-z $VERSION, built by Game Transfer (scripts/build_mkxpz.sh) on $(date -u +%Y-%m-%d) for arm64, macOS 11 or newer
Source: $REPO, commit $COMMIT, and the dependencies its subprojects/*.wrap files name
Built with ${options[*]}
Changed in the source:
$({ git -C "$src" diff --unified=0
  for file in $offscreen $paths; do diff -u0 --label a --label "b/$file" "$src/$file.orig" "$src/$file" || true; done
} | grep -E '^(\+\+\+ b/|[-+][^-+])' | sed 's/^/  /')
Compiler: $(clang --version | head -1)
License: GNU GPL, version 3, because it contains OpenSSL (LICENSE.txt)
INFO
cp "$root/scripts/build_mkxpz.sh" "$work/artifact/"
codesign --force --sign - "$app" 2>/dev/null
mkdir -p "$out"
for item in mkxp-z.app stdlib scripts LICENSE.txt BUILD.txt build_mkxpz.sh; do
  cp -Rc "$work/artifact/$item" "$out/" 2>/dev/null || cp -R "$work/artifact/$item" "$out/"
done
say "Done: $out"
cat "$out/BUILD.txt"
