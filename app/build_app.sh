#!/bin/zsh
# Builds app/build/GameTransfer.app from app/GameTransfer/ (no Xcode project needed, only Apple's Command Line Tools).
#   zsh app/build_app.sh            development build: the app runs the converter in this checkout
#   zsh app/build_app.sh --bundle   standalone app: the converter and the Unity part are inside, so it works anywhere,
#                                   without this checkout
# $GAMETRANSFER_BUILD_DIR names another folder than app/build/ (the tests use that). app/build/ is git-ignored.
# Parts of this script come from Game Porter: MIT License, Copyright (c) 2026 Game Porter Contributors
# (engines/unity/LICENSE).
set -euo pipefail

usage="usage: zsh app/build_app.sh [--bundle]"
bundle=0
case ${1:-} in
  "") ;;
  --bundle) bundle=1 ;;
  -h|--help) echo "$usage"; exit 0 ;;
  *) echo "$usage" >&2; exit 64 ;;
esac
(( $# <= 1 )) || { echo "$usage" >&2; exit 64; }

here=${0:A:h}
repo=${here:h}
unity=$repo/engines/unity
build=${GAMETRANSFER_BUILD_DIR:-$here/build}
mkdir -p "$build"
build=${build:A}
app=$build/GameTransfer.app
# Absolute, or swiftc reports system modules as "defined in both"; and writable, also in sandboxed shells.
cache=${${TMPDIR:-/tmp}:A}/gametransfer-swift-cache

die() { echo "build_app.sh: $*" >&2; exit 1; }

# What the Unity part needs beside its Python code. game-porter's setup.sh builds these; they are only copied here.
helpers=($unity/tools/{hlslcc/build/hlslcc_cli,metalcheck/metalcheck,launcher/gameport-launcher,soundloops/soundloops})
if (( bundle )); then
  for helper in $helpers; do
    [[ -x $helper ]] || die "a helper program of the Unity part is missing: $helper
Run zsh engines/unity/setup.sh once, then build again."
  done
fi

compile() { swiftc -target arm64-apple-macos13.0 -module-cache-path "$cache" "$@" }

mkdir -p "$cache"
if [[ ! -f $build/AppIcon.icns || $build/AppIcon.icns -ot $here/make_icon.swift ]]; then
  compile -o "$build/make_icon" "$here/make_icon.swift"
  rm -rf "$build/AppIcon.iconset"
  "$build/make_icon" "$build/AppIcon.iconset"
  iconutil -c icns -o "$build/AppIcon.icns" "$build/AppIcon.iconset"
  rm -rf "$build/AppIcon.iconset" "$build/make_icon"
fi

compile -parse-as-library -O -o "$build/GameTransfer.new" "$here"/GameTransfer/*.swift  # an earlier app stays if this fails

rm -rf "$app"
resources=$app/Contents/Resources
mkdir -p "$app/Contents/MacOS" "$resources"
mv "$build/GameTransfer.new" "$app/Contents/MacOS/GameTransfer"
cp "$build/AppIcon.icns" "$resources/"
for language in "$here"/GameTransfer/*.lproj; do
  mkdir "$resources/${language:t}"
  cp "$language"/*.strings "$resources/${language:t}/"
done

version=$(sed -n 's/^__version__ = "\(.*\)"$/\1/p' "$repo/converter/gametransfer/__init__.py")
[[ -n $version ]] || die "no __version__ in converter/gametransfer/__init__.py"
plist=$app/Contents/Info.plist
cat > "$plist" <<'PLIST'
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
	<key>CFBundleExecutable</key>
	<string>GameTransfer</string>
	<key>CFBundleIdentifier</key>
	<string>local.gametransfer.app</string>
	<key>CFBundleName</key>
	<string>Game Transfer</string>
	<key>CFBundleDisplayName</key>
	<string>Game Transfer</string>
	<key>CFBundlePackageType</key>
	<string>APPL</string>
	<key>CFBundleIconFile</key>
	<string>AppIcon</string>
	<key>CFBundleDevelopmentRegion</key>
	<string>en</string>
	<key>CFBundleLocalizations</key>
	<array>
		<string>en</string>
		<string>zh-Hans</string>
	</array>
	<key>LSApplicationCategoryType</key>
	<string>public.app-category.utilities</string>
	<key>LSMinimumSystemVersion</key>
	<string>13.0</string>
	<key>NSHighResolutionCapable</key>
	<true/>
	<key>NSPrincipalClass</key>
	<string>NSApplication</string>
</dict>
</plist>
PLIST
plutil -insert CFBundleShortVersionString -string "$version" "$plist"
plutil -insert CFBundleVersion -string "$version" "$plist"
# macOS asks before a program reads these places, and shows this sentence (Chinese: zh-Hans.lproj/InfoPlist.strings).
for place in DesktopFolder DocumentsFolder DownloadsFolder RemovableVolumes NetworkVolumes; do
  plutil -insert "NS${place}UsageDescription" \
    -string "Game Transfer reads the game you choose, and puts the Mac app and its saves where you want them." "$plist"
done
if (( ! bundle )); then
  # With plutil, so any character in the path is escaped correctly.
  plutil -insert GameTransferConverterPath -string "$repo/converter" "$plist"
fi
plutil -lint -s "$plist"

if (( bundle )); then
  # copy_clean <source folder> <destination folder> [rsync options]: without caches and Finder files
  copy_clean() {
    mkdir -p "$2"
    rsync -a --exclude __pycache__ --exclude '*.pyc' --exclude .DS_Store --exclude .claude "${@:3}" "$1/" "$2/"
  }
  copy_clean "$repo/converter/gametransfer" "$resources/converter/gametransfer"

  # The Unity part has the same layout as in game-porter's own standalone app: bin/ and pydeps/ beside converter/.
  inside=$resources/engines/unity
  copy_clean "$unity/converter/gameport" "$inside/converter/gameport"
  copy_clean "$unity/converter/il2cpp/lift" "$inside/converter/il2cpp/lift" --exclude test_sem.py
  copy_clean "$unity/converter/il2cpp/pehost/src" "$inside/converter/il2cpp/pehost/src"
  copy_clean "$unity/converter/il2cpp/pehost/tools" "$inside/converter/il2cpp/pehost/tools"
  copy_clean "$unity/converter/video-shader-project/Assets" "$inside/converter/video-shader-project/Assets"
  copy_clean "$unity/converter/video-shader-project/Packages" "$inside/converter/video-shader-project/Packages"
  mkdir -p "$inside/bin"
  cp $helpers "$inside/bin/"
  cp "$unity/LICENSE" "$unity/THIRD_PARTY_NOTICES.txt" "$inside/"

  # iced-x86, the disassembler for IL2CPP games. It works with any Python from 3.11 on.
  iced=("$unity"/tools/il2cpp/venv/lib/python*/site-packages/iced_x86(N/))
  if (( ${#iced} )); then
    copy_clean "$iced[1]" "$inside/pydeps/iced_x86"
    for info in "${iced[1]:h}"/iced_x86-*.dist-info(N/); do  # its version and license
      copy_clean "$info" "$inside/pydeps/${info:t}" --exclude direct_url.json --exclude RECORD
    done
  else
    echo "Note: iced-x86 isn't set up (zsh engines/unity/setup.sh), so this app can't convert Unity's IL2CPP games." >&2
  fi

  # Inside out: every program in the app, then the app itself.
  for binary in "$inside"/bin/*(.) "$inside"/pydeps/iced_x86/*.so(N.); do
    codesign --force --sign - "$binary" 2> /dev/null
  done
fi

xattr -cr "$app"
codesign --force --sign - "$app" 2> /dev/null
codesign --verify --deep --strict "$app"
(( bundle )) && kind=standalone || kind=development
echo "Built $app ($kind, version $version)"
