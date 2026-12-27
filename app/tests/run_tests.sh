#!/bin/zsh
# Tests for the Mac app: the headless mode and the window's model against the stand-in converter (stub_converter/), the
# screens as pictures, the real converter's answers, and the standalone app, copied away from this checkout.
#   zsh app/tests/run_tests.sh                                          about a minute
#   GAMETRANSFER_TEST_GAME=<Windows game> zsh app/tests/run_tests.sh    also converts that game for real, with both kinds
#                                                                       of app but without its test start
# No window is opened and no sound is played: whoever runs this goes on working meanwhile. Keep it that way (no test start,
# no game, no "open"). Everything has its own home folder and settings: the user's stay as they are. The apps are built in
# a temporary folder; only the pictures go to app/build/snapshots/.
# Parts of this script come from Game Porter: MIT License, Copyright (c) 2026 Game Porter Contributors
# (engines/unity/LICENSE).
set -u
setopt no_bg_nice  # background jobs are not re-niced (not permitted in some sandboxes)

here=${0:A:h}
app=${here:h}
repo=${app:h}
stub=$here/stub_converter
work=$(mktemp -d "${TMPDIR:-/tmp}/gametransfer-tests.XXXXXX") || exit 1
work=${work:A}
home=${work#/private}/home  # as macOS names it: NSHomeDirectory() leaves /private out
pictures=$app/build/snapshots
bin=$work/dev/GameTransfer.app/Contents/MacOS/GameTransfer
game="$work/Windows Games/Stub Game.exe"
mkdir -p $home "${game:h}" $pictures/{en,zh-Hans} $work/empty
print "not really a program" > $game
failures=0

# Every program is started with this environment and nothing else. "quiet": whatever a converter may test-start in here, it
# shows no window and plays no sound. That only counts as long as the app isn't told anything else (--test).
clean=(env -i HOME=$home CFFIXED_USER_HOME=$home TMPDIR=${TMPDIR:-/tmp} GAMETRANSFER_TEST=quiet)
real_data=(GAMETRANSFER_DATA_DIR=${GAMETRANSFER_DATA_DIR:-$work/data})  # the real converter's downloads and settings

# ---- Running things ------------------------------------------------------------------------------------------------------
# keep <name> <command>...: its output goes to $work/<name>.log, its exit code to $work/<name>.code, its pid to .pid
keep() {
  "${@:2}" > $work/$1.log 2>&1 &
  print $! > $work/$1.pid
  wait $!
  print $? > $work/$1.code
}

# run <name> [variable=value]... -- <headless argument>...: the app without a window, against the stand-in converter
run() {
  local name=$1
  local -a variables=()
  shift
  while [[ $1 != -- ]]; do variables+=($1); shift; done
  shift
  mkdir -p $work/stub-$name
  keep $name $clean GAMETRANSFER_CONVERTER_PATH=$stub GAMETRANSFER_STUB_DIR=$work/stub-$name $variables \
    $bin --headless "$@" &
}

# stop <name> <text> <signal>: sends the signal once the text is in the log. SIGINT is what the Cancel button does.
stop() {
  {
    repeat 400; do grep -qF -- "$2" $work/$1.log 2> /dev/null && break; sleep 0.05; done
    kill -$3 $(<$work/$1.pid)
  } &
}

# ---- Judging -----------------------------------------------------------------------------------------------------------------
result() {  # result <name> <ok: 1 or 0> [note]
  if (( $2 )); then print -r -- "PASS $1${3:+ ($3)}"
  else print -r -- "FAIL $1${3:+ ($3)}"; failures=$(( failures + 1 )); fi
}

# expect <name> <exit code> [+text | -text]...: +text must be in the log, -text must not
expect() {
  local name=$1 want=$2 ok=1 text code
  shift 2
  code=$(cat $work/$name.code 2> /dev/null)
  [[ $code == $want ]] || { print "  exit code ${code:-none}, expected $want"; ok=0; }
  for text in "$@"; do
    if [[ $text == +* ]]; then
      grep -qF -- "${text#+}" $work/$name.log || { print -r -- "  missing: ${text#+}"; ok=0; }
    else
      grep -qF -- "${text#-}" $work/$name.log && { print -r -- "  unexpected: ${text#-}"; ok=0; }
    fi
  done
  result $name $ok
  (( ok )) || print "  log: $work/$name.log"
}

# called <name> <text>...: each text is in what the stand-in noted about its calls (JSON, one line per call)
called() {
  local name=$1 ok=1 text
  shift
  for text in "$@"; do
    grep -qF -- "$text" $work/stub-$name/calls.jsonl 2> /dev/null || { print -r -- "  not in calls.jsonl: $text"; ok=0; }
  done
  result $name-call $ok
}

seconds() { awk -v text="$2" 'index($0, text) {print $1 + 0; exit}' $work/$1.log }  # when the text was reported

# check <name> <command>...: passes when the command succeeds
check() {
  if "${@:2}" > $work/$1.log 2>&1; then result $1 1; else result $1 0; sed 's/^/  /' $work/$1.log | tail -15; fi
}

# ---- Building, and what can run as soon as its part is built --------------------------------------------------------------------
compile() {
  swiftc -target arm64-apple-macos13.0 -module-cache-path ${${TMPDIR:-/tmp}:A}/gametransfer-swift-cache "$@"
}

headless_tests() {
  keep build-dev env GAMETRANSFER_BUILD_DIR=$work/dev zsh $app/build_app.sh
  [[ $(<$work/build-dev.code) == 0 ]] || return

  print -l '#!/bin/sh' 'echo 3.15.0' \
    'echo "ImportError: dlopen(pyexpat.so): Symbol not found: _XML_SetAllocTrackerActivationThreshold" >&2' 'exit 1' > $work/broken-python
  chmod +x $work/broken-python
  local tricky="$work/Windows Games/夏の 物語 & Co. #1/ゲーム.exe"
  mkdir -p "${tricky:h}"
  print "not really a program" > $tricky

  run built -- $game $work/out-built
  run quiet GAMETRANSFER_STUB=quiet -- $game $work/out-quiet
  run no-summary GAMETRANSFER_STUB=no-summary -- $game $work/out-no-summary
  run background GAMETRANSFER_STUB=boot-tested -- $game $work/out-background
  run boot-tested GAMETRANSFER_STUB=boot-tested PYTHONPATH=/nowhere PYTHONHOME=/nowhere GAMETRANSFER_LANG=zh-Hans -- \
    --test window $game $work/out-boot-tested
  run check-failed GAMETRANSFER_STUB=check-failed -- $game $work/out-check-failed
  run existing-saves GAMETRANSFER_STUB=existing-saves -- $game $work/out-existing-saves
  run options GAMETRANSFER_STUB=boot-tested -- --saves $work/saves --no-boot-test --allow-missing-packages $game $work/out-options
  run folder -- $work/empty $work/out-folder
  run tricky-name -- $tricky $work/out-tricky-name
  run unsupported GAMETRANSFER_STUB=unsupported -- $game $work/out-unsupported
  run failed GAMETRANSFER_STUB=failed -- $game $work/out-failed
  run crash GAMETRANSFER_STUB=crash -- $game $work/out-crash
  run cancel GAMETRANSFER_STUB=slow -- $game $work/out-cancel
  stop cancel '[inspect] working' INT
  run cancel-forced GAMETRANSFER_STUB=stubborn -- $game $work/out-cancel-forced
  stop cancel-forced '[inspect] working' TERM
  run cancel-late GAMETRANSFER_STUB=late -- $game $work/out-cancel-late
  stop cancel-late 'stage    report' INT

  run play -- --play $game
  run play-saves -- --play --saves $work/saves $game
  run play-stop GAMETRANSFER_RUN_STUB=long -- --play $game
  stop play-stop 'playing  pid' INT
  run play-cancel GAMETRANSFER_RUN_STUB=slow -- --play $game
  stop play-cancel 'stage    tools' TERM
  run play-failed GAMETRANSFER_RUN_STUB=failed -- --play $game
  run play-unsupported GAMETRANSFER_RUN_STUB=unsupported -- --play $game
  run play-crash GAMETRANSFER_RUN_STUB=crash -- --play $game

  # The first Python that works is used, whatever its version says.
  keep which-python $clean $bin --headless --which-python &
  local python=$($clean $bin --headless --which-python | sed -n 's/^python //p')
  run python-second GAMETRANSFER_PYTHONS=/nowhere/python3:$work/broken-python:$python -- $game $work/out-python-second
  run python-broken GAMETRANSFER_PYTHONS=$work/broken-python -- $game $work/out-python-broken
  run python-none GAMETRANSFER_PYTHONS=/nowhere/python3 -- $game $work/out-python-none

  run no-converter GAMETRANSFER_CONVERTER_PATH=$work/nowhere -- $game $work/out
  run usage -- only-one-argument
  run usage-option -- --no-such-option $game $work/out
  run usage-play -- --play $game $work/out
  run usage-test -- --test sometimes $game $work/out

  # The converter of this checkout, found through the development build's Info.plist.
  local real=($clean $real_data $bin --headless)
  keep real-no-game $real $work/empty $work/out-real &
  keep real-not-a-program $real $game $work/out-real &
  keep real-play $real --play $game &
  if [[ -n ${GAMETRANSFER_TEST_GAME:-} ]]; then
    keep real-game $real --no-boot-test --saves $work/saves-real ${GAMETRANSFER_TEST_GAME:A} $work/out-real-game &
  fi
  wait
}

screen_tests() {
  local bundle=$work/ui/UISnapshots.app/Contents language
  mkdir -p $bundle/{MacOS,Resources}
  cp -R $app/GameTransfer/*.lproj $bundle/Resources/
  plutil -create xml1 $bundle/Info.plist
  plutil -insert CFBundleExecutable -string UISnapshots $bundle/Info.plist
  plutil -insert CFBundleIdentifier -string local.gametransfer.uisnapshots $bundle/Info.plist
  plutil -insert CFBundleDevelopmentRegion -string en $bundle/Info.plist
  plutil -insert LSBackgroundOnly -bool true $bundle/Info.plist  # not even an icon in the Dock
  grep -v '^@main$' $app/GameTransfer/GameTransferApp.swift > $work/ui/GameTransferApp.swift  # the tests have their own
  keep build-screens compile -parse-as-library -o $bundle/MacOS/UISnapshots \
    $app/GameTransfer/{JSON,PythonFinder,Preflight,SavesInfo,Converter,ConversionResult,Language,AppModel,SetupView,RunningViews,ResultView,Headless}.swift \
    $work/ui/GameTransferApp.swift $here/UISnapshots.swift
  [[ $(<$work/build-screens.code) == 0 ]] || return

  # snapshots <name> [variable=value]... -- <argument>...
  snapshots() {
    local name=$1
    local -a variables=()
    shift
    while [[ $1 != -- ]]; do variables+=($1); shift; done
    shift
    mkdir -p $work/$name $work/stub-$name $home-$name
    keep $name $clean HOME=$home-$name CFFIXED_USER_HOME=$home-$name GAMETRANSFER_STUB_DIR=$work/stub-$name $variables \
      $bundle/MacOS/UISnapshots "$@" &
  }
  snapshots screens GAMETRANSFER_CONVERTER_PATH=$stub -- $game $work/screens $pictures/en -AppleLanguages '(en)'
  snapshots screens-zh-Hans GAMETRANSFER_CONVERTER_PATH=$stub -- --pictures $game $work/screens-zh-Hans $pictures/zh-Hans \
    -AppleLanguages '(zh-Hans)'
  snapshots quit GAMETRANSFER_CONVERTER_PATH=$stub GAMETRANSFER_DEFAULTS=$work/quit/settings -- --quit $game \
    $work/quit $pictures/en -AppleLanguages '(en)'

  # A made-up RPG Maker MV game, a made-up app of it that keeps its saves where the converter would put them, and an RPG
  # Maker 2000 game without the pictures that came with RPG Maker, by the converter's own test helper.
  for language in en zh-Hans; do
    local made="$work/real-screens-$language/Made-Up Quest" converted="$work/real-screens-$language/Made-Up Quest.app"
    mkdir -p $made/www/{js,data} $converted/Contents
    print '<html></html>' > $made/www/index.html
    print 'Utils.RPGMAKER_NAME = "MV"; Utils.RPGMAKER_VERSION = "1.6.1";' > $made/www/js/rpg_core.js
    print '{"gameTitle": "Made-Up Quest"}' > $made/www/data/System.json
    print '{"name": "", "main": "www/index.html"}' > $made/package.json
    print "not really a program" > $made/Game.exe
    plutil -create xml1 $converted/Contents/Info.plist
    plutil -insert GameTransferSaves -string "~/Library/Application Support/Game Transfer/Saves/Made-Up Quest" $converted/Contents/Info.plist
    (cd $repo/converter/tests && PYTHONPATH=.. PYTHONDONTWRITEBYTECODE=1 /usr/bin/python3 -c 'import sys
from pathlib import Path
from test_rpgmaker_2k import make
make(Path(sys.argv[1]), title=b"Needs Pictures", complete=b"0", have=("title",))' "${made:h}/Needs Pictures")
    snapshots real-screens-$language GAMETRANSFER_CONVERTER_PATH=$repo/converter $real_data -- --real $made/Game.exe \
      $work/real-screens-$language $converted -AppleLanguages "($language)"
  done
  wait
}

texts_test() {
  mkdir -p $work/texts
  cd $work/texts
  keep build-texts compile -parse-as-library -Onone -c -module-name GameTransfer -emit-localized-strings \
    -emit-localized-strings-path $work/texts $app/GameTransfer/*.swift
}

# Apple's Command Line Tools without Xcode: some SwiftUI macros (@State, #Preview) can't be compiled there.
tools_test() {
  if [[ -x /Library/Developer/CommandLineTools/usr/bin/swiftc ]]; then
    export DEVELOPER_DIR=/Library/Developer/CommandLineTools
    keep build-command-line-tools compile -parse-as-library -module-name GameTransfer -typecheck $app/GameTransfer/*.swift
  fi
}

# A made-up mkxp-z, as scripts/build_mkxpz.sh leaves it in the converter's cache, and a made-up RPG Maker VX Ace game with
# an empty list of scripts. Neither is ever started.
mkxpz=runtimes/mkxp-z/$(sed -n 's/^VERSION = "\([^"]*\)".*/\1/p' $repo/converter/gametransfer/engines/rpgmaker_rgss.py)
ace="$work/Windows Games/Made-Up Ace"
make_up() {
  local folder=$work/made-up/$mkxpz
  mkdir -p $folder/{mkxp-z.app/Contents/MacOS,stdlib,scripts/preload} $work/half/${mkxpz:h} $ace/Data
  cp /usr/bin/true $folder/mkxp-z.app/Contents/MacOS/bundle_mkxp-z
  plutil -create xml1 $folder/mkxp-z.app/Contents/Info.plist
  plutil -insert CFBundleExecutable -string bundle_mkxp-z $folder/mkxp-z.app/Contents/Info.plist
  plutil -insert CFBundleIdentifier -string local.gametransfer.test.mkxpz $folder/mkxp-z.app/Contents/Info.plist
  print "# made up" | tee $folder/stdlib/json.rb $folder/scripts/preload/{ruby_classic,mkxp,win32}_wrap.rb > /dev/null
  print "a made-up license" > $folder/LICENSE.txt
  cp -R $folder $work/half/$mkxpz  # everything but BUILD.txt
  print "a made-up origin" > $folder/BUILD.txt
  print -n '\x04\x08[\x00' > $ace/Data/Scripts.rvdata2
  print -l '[Game]' 'Library=System\\RGSS301.dll' 'Scripts=Data\\Scripts.rvdata2' 'Title=Made-Up Ace' > $ace/Game.ini
  print "not really a program" > $ace/Game.exe
}

# The standalone app takes these helper programs of the Unity part along. In a fresh checkout nobody has built them yet.
helpers=($repo/engines/unity/tools/{hlslcc/build/hlslcc_cli,metalcheck/metalcheck,launcher/gameport-launcher,soundloops/soundloops}(N*))

standalone_tests() {
  (( ${#helpers} == 4 )) || return
  make_up
  keep build-without-mkxpz env GAMETRANSFER_BUILD_DIR=$work/without GAMETRANSFER_DATA_DIR=$work/empty zsh $app/build_app.sh --bundle &
  keep build-half-mkxpz env GAMETRANSFER_BUILD_DIR=$work/half GAMETRANSFER_DATA_DIR=$work/half zsh $app/build_app.sh --bundle &
  keep build-standalone env GAMETRANSFER_BUILD_DIR=$work/standalone GAMETRANSFER_DATA_DIR=$work/made-up zsh $app/build_app.sh --bundle
  [[ $(<$work/build-standalone.code) == 0 ]] || { wait; return }
  moved="$work/Some Folder/GameTransfer.app"
  mkdir -p ${moved:h}
  ditto $work/standalone/GameTransfer.app $moved
  cd /
  keep standalone-real $clean $real_data $moved/Contents/MacOS/GameTransfer --headless $work/empty $work/out-standalone &
  # Without anything in the converter's cache: the engine can only come out of the app.
  keep standalone-ace $clean GAMETRANSFER_DATA_DIR=$work/no-data $moved/Contents/MacOS/GameTransfer --headless --no-boot-test $ace \
    $work/out-standalone-ace &
  if [[ -n ${GAMETRANSFER_TEST_GAME:-} ]]; then
    # With a home of its own: real-game converts the same game at the same time and moves its saves.
    keep standalone-game $clean HOME=$home-game CFFIXED_USER_HOME=$home-game $real_data $moved/Contents/MacOS/GameTransfer --headless \
      --no-boot-test ${GAMETRANSFER_TEST_GAME:A} $work/out-standalone-game &
  fi

  # The same app with the stand-in inside, to see what the converter in there is given.
  local swapped="$work/Other Folder/GameTransfer.app" variables=(GAMETRANSFER_STUB_DIR=$work/stub-standalone)
  mkdir -p ${swapped:h} $work/stub-standalone
  ditto $moved $swapped
  rm -rf $swapped/Contents/Resources/converter/gametransfer
  cp -R $stub/gametransfer $swapped/Contents/Resources/converter/
  rm -rf $swapped/Contents/Resources/converter/gametransfer/__pycache__
  codesign --force --sign - $swapped 2> /dev/null
  keep standalone $clean $variables $swapped/Contents/MacOS/GameTransfer --headless $game $work/out-standalone-stub
  keep standalone-own-data $clean $variables GAMETRANSFER_DATA_DIR=$work/own $swapped/Contents/MacOS/GameTransfer \
    --headless --play $game &
  wait
  keep standalone-swapped-signature codesign --verify --deep --strict $swapped
}

headless_tests &
screen_tests &
texts_test &
tools_test &
standalone_tests &
wait

# ---- The headless mode ---------------------------------------------------------------------------------------------------------
expect build-dev 0
expect built 0 '+stage    inspect 0% Looking at the game' '+log      this line is not JSON' '+log      {"event": "heartbeat"}' \
  '+stderr   [tools] working' '+stage    assemble 50% Putting the Mac app together – “quoted” ✓' \
  '+warning  Windows-only plug-in not included: steam_api64.dll.' '+done     built:' '+exited   code 0' '+result   built' \
  '+headline Stub Game was built as a Mac app, not tested yet.' '+  - Recognised the game: Godot 4.6.1.' '+  - The Steam overlay' \
  '+  - Open the app and play.' "+app      $work/out-built/Stub Game.app" "+report   $work/out-built/Stub Game-report.md" \
  '-check    ' '-evidence ' '-checks:' '-test mode ' '-saves    '
called built "\"module\": \"convert\", \"argv\": [\"$game\", \"$work/out-built\", \"--progress-json\"], \"cwd\": \"$stub\""
result said-once $(( $(grep -cF -- '  - The Steam overlay' $work/built.log) == 1 ))

# Events have to arrive while the converter runs, not all at its end (the stand-in never flushes its output) …
first=$(seconds built 'stage    inspect') last=$(seconds built 'done     built')
result streaming $(( last - first > 0.4 )) "first stage at ${first}s, done at ${last}s"
# … also when it writes nothing to stderr.
first=$(seconds quiet 'stage    inspect') last=$(seconds quiet 'stage    assemble')
result streaming-quiet $(( last - first > 0.8 )) "first stage at ${first}s, third at ${last}s"

expect no-summary 0 '+headline The Mac app was made' '-what was done:' '+what to know:'
expect background 0 '+stage    boot_test 90% Test-starting the game (without a window or sound)' '-a window opens' \
  '+check    picture skipped: The test start showed no window' '+evidence boot-tested' '+  - – picture skipped:' '-needs attention'
called background "\"argv\": [\"$game\", \"$work/out-background\", \"--progress-json\"]" '"GAMETRANSFER_TEST": "quiet"'
expect boot-tested 0 '+Test-starting the game (a window opens for a few seconds)' '-without a window' \
  '+check    boot passed: The game started.' '+check    picture passed: The game draws its first screen.' \
  '+headline Stub Game is now a Mac app.' '+evidence boot-tested' '+  - ✓ boot passed: The game started.' \
  "+test mode $work/out-boot-tested/Stub Game-test-mode/Play Stub Game in test mode.command" '-needs attention' '-existing saves:' \
  '-stub test mode ran' '+saves    '
called boot-tested '"PATH": "/usr/bin:/bin:/usr/sbin:/sbin"' '"PYTHONUNBUFFERED": "1"' '"PYTHONIOENCODING": "utf-8"' \
  '"PYTHONDONTWRITEBYTECODE": "1"' '"PYTHONNOUSERSITE": "1"' '"GAMETRANSFER_LANG": "en"'
result environment $(( ! $(grep -c 'PYTHONPATH\|PYTHONHOME\|GAMETRANSFER_DATA_DIR' $work/stub-boot-tested/calls.jsonl) )) "nothing else from outside"
expect check-failed 0 '+check    boot failed: The game closed by itself' '+evidence built – needs attention: a check failed' \
  '+headline Stub Game is now a Mac app, but a check found a problem.' '+  - ⚠ boot failed: The game closed by itself'
expect existing-saves 0 '+evidence built' '-needs attention' '+  - – boot unavailable: macOS didn'\''t allow' '+existing saves:' \
  '+  - ~/Library/Application Support/Stub Co/Stub Game' '+  - ~/Library/Preferences/unity.Stub Co.Stub Game.plist' '+test mode '
expect options 0 '+check    boot skipped: The test start was turned off.' '-check    boot passed' "+saves    $work/saves/Stub Game (chosen)"
called options "\"argv\": [\"$game\", \"$work/out-options\", \"--saves\", \"$work/saves\", \"--test\", \"off\", \"--allow-missing-packages\", \"--progress-json\"]"
expect folder 0
called folder "\"argv\": [\"$work/empty\", \"$work/out-folder\", \"--progress-json\"]"
expect tricky-name 0
called tricky-name "\"argv\": [\"$work/Windows Games/夏の 物語 & Co. #1/ゲーム.exe\", "
expect unsupported 1 '+result   unsupported' "+headline Stub Game can't be converted." \
  "+message  This is a game made with GameMaker. Game Transfer can't convert those yet." '+  - Check back after an update.' '+report   ' '-app      '
expect failed 2 '+result   failed' '+headline Conversion failed: the disk is full.' "+message  There isn't enough free space for the app." \
  '+stderr   ValueError: stub failure' '-report   ' '-app      '
expect crash 1 '+result   failed' '+headline The conversion stopped unexpectedly' '+stderr   RuntimeError: stub crash' '+exited   code 1'
expect cancel 130 '+exited   code 130 (cancelled)' '+result   cancelled' '+stderr   KeyboardInterrupt' '-stage    tools'
expect cancel-forced 143 '+exited   code 143 (cancelled)' '+result   cancelled'  # ignores SIGINT, so it gets SIGTERM after 5 s
expect cancel-late 0 '+exited   code 0 (cancelled)' '+result   built' "+app      $work/out-cancel-late/Stub Game.app" '-result   cancelled'

running() { kill -0 $(sed -n 's/.*"pid": \([0-9]*\).*/\1/p' $work/stub-$1/calls.jsonl | tail -1) 2> /dev/null }
for name in cancel cancel-forced play-stop play-cancel; do
  if running $name; then result $name-ended 0 "the converter is still running"; else result $name-ended 1; fi
done

expect play 0 '+stage    tools 40% Getting the Mac version of Godot (62 MB)' '+playing  pid ' '+done     played: The game has ended.' '+result   played'
called play "\"module\": \"run\", \"argv\": [\"$game\", \"--progress-json\"]"
expect play-saves 0 '+result   played'
called play-saves "\"argv\": [\"$game\", \"--saves\", \"$work/saves\", \"--progress-json\"]"
expect play-stop 0 '+playing  pid ' '+exited   code 0 (cancelled)' '+result   cancelled' '+headline The game was closed.'
if kill -0 $(<$work/stub-play-stop/game.pid) 2> /dev/null; then result play-stop-game 0 "the game is still running"
else result play-stop-game 1 "the game is closed too"; fi
expect play-cancel 2 '-playing  pid' '+result   cancelled' '+headline Cancelled before the game was started.' '-result   failed'
expect play-failed 2 '+result   failed' '+headline The game closed right after it was started.' "+message  ERROR: Couldn't open the game's data."
expect play-unsupported 1 '+result   unsupported' "+headline This game can't be played this way." "+message  The game's data is encrypted."
expect play-crash 1 '+result   failed' '+headline Playing stopped unexpectedly'

expect which-python 0 '+python /'
expect python-second 0 '+result   built'
called python-second "\"python\": \"$(sed -n 's/^works .*(\(.*\))$/\1/p' $work/which-python.log | head -1)\""
expect python-broken 2 "+headline The conversion couldn't start" "+none on this Mac works" "+$work/broken-python (3.15.0)"
expect python-none 2 '+this Mac has none'
expect no-converter 2 "+headline The conversion couldn't start" "+$work/nowhere"
expect usage 64 '+usage: GameTransfer --headless'
expect usage-option 64 '+usage: GameTransfer --headless'
expect usage-play 64 '+usage: GameTransfer --headless'
expect usage-test 64 '+usage: GameTransfer --headless'

# ---- The window --------------------------------------------------------------------------------------------------------------------
expect build-screens 0
for name in screens screens-zh-Hans real-screens-en real-screens-zh-Hans quit; do
  [[ -f $work/$name.log ]] && grep -v '^PASS' $work/$name.log
  case $name in
    screens*) note="pictures in $pictures/${${name#screens-}/screens/en}" ;;
    real-*) note="with the real converter" ;;
    quit) note="with AppKit's own quitting" ;;
  esac
  result $name $(( $(cat $work/$name.code 2> /dev/null || print 1) == 0 )) \
    "$(grep -c '^PASS' $work/$name.log 2> /dev/null) checks, $note"
done
expect build-texts 0
check texts-zh-Hans $(sed -n 's/^python //p' $work/which-python.log) $here/strings.py $work/texts $app/GameTransfer/zh-Hans.lproj/Localizable.strings
if [[ -f $work/build-command-line-tools.code ]]; then expect build-command-line-tools 0
else print "SKIP build-command-line-tools (Apple's Command Line Tools aren't installed)"; fi

# ---- The converter of this checkout ----------------------------------------------------------------------------------------------------
expect real-no-game 2 '+result   failed' '+No Windows game was found here.'
expect real-not-a-program 2 '+result   failed' '+Stub Game.exe is not a Windows program, or it is damaged.'
expect real-play 2 '+result   failed' '+Stub Game.exe is not a Windows program, or it is damaged.'

# ---- The standalone app ------------------------------------------------------------------------------------------------------------------
if (( ${#helpers} == 4 )); then
  expect build-standalone 0 '-Note: mkxp-z'
  expect build-without-mkxpz 0 "+Note: mkxp-z isn't built"
  check standalone-without-mkxpz test ! -e $work/without/GameTransfer.app/Contents/Resources/runtimes
  expect build-half-mkxpz 1 "+mkxp-z isn't complete, BUILD.txt is missing"
else
  print "SKIP everything about the standalone app (it needs the helper programs of the Unity part: zsh engines/unity/setup.sh)"
fi
if [[ $(cat $work/build-standalone.code 2> /dev/null) == 0 ]]; then
  standalone=$work/standalone/GameTransfer.app
  moved="$work/Some Folder/GameTransfer.app"
  no_outside_paths() {  # nothing in the app names this checkout or the home folder it was built in
    if plutil -extract GameTransferConverterPath raw $standalone/Contents/Info.plist > /dev/null 2>&1; then
      print "GameTransferConverterPath is set"; return 1
    fi
    ! grep -rlF -e $repo -e "$HOME/" $standalone
  }
  no_leftovers() { [[ -z $(find $1 \( -name __pycache__ -o -name '*.pyc' -o -name .DS_Store -o -name local.json \) -print) ]] }
  is_complete() {
    local file
    local -a changed=()  # somebody may work on the converter while the tests run: those files can't be compared
    for file in ${(f)"$(find $repo/converter/gametransfer -type f -newer $work/build-standalone.pid)"}; do changed+=(-x ${file:t}); done
    for file in converter/gametransfer/{convert,preflight,run,saves}.py converter/gametransfer/languages/zh-Hans.json \
        engines/unity/{LICENSE,THIRD_PARTY_NOTICES.txt} engines/unity/converter/gameport/convert.py \
        engines/unity/bin/{hlslcc_cli,metalcheck,gameport-launcher,soundloops} AppIcon.icns zh-Hans.lproj/InfoPlist.strings \
        $mkxpz/{LICENSE,BUILD}.txt; do
      [[ -s $standalone/Contents/Resources/$file ]] || { print "missing: $file"; return 1; }
    done
    cmp $repo/LICENSE $standalone/Contents/Resources/LICENSE.txt || return 1  # the GPL: Game Transfer's own
    diff $repo/engines/unity/LICENSE $standalone/Contents/Resources/engines/unity/LICENSE || return 1  # MIT: game-porter's
    diff -r -x _CodeSignature -x bundle_mkxp-z $work/made-up/$mkxpz $standalone/Contents/Resources/$mkxpz || return 1
    [[ -x $standalone/Contents/Resources/$mkxpz/mkxp-z.app/Contents/MacOS/bundle_mkxp-z ]] || return 1
    diff -r -x __pycache__ -x '*.pyc' -x '.*' $changed $repo/converter/gametransfer $standalone/Contents/Resources/converter/gametransfer
  }
  check standalone-signature codesign --verify --deep --strict $standalone
  check standalone-no-outside-paths no_outside_paths
  check standalone-no-leftovers no_leftovers $standalone
  check standalone-complete is_complete
  check standalone-mkxpz-signature codesign --verify --deep --strict $moved/Contents/Resources/$mkxpz/mkxp-z.app
  expect standalone-ace 0 '+Recognised the game: RPG Maker VX Ace' '+result   built' '+check    boot skipped' '-stderr   Traceback'
  check standalone-ace-engine cmp $work/made-up/$mkxpz/LICENSE.txt "$work/out-standalone-ace/Made-Up Ace.app/Contents/Resources/mkxp-z license.txt"

  expect standalone-real 2 '+result   failed' '+No Windows game was found here.'
  expect standalone 0 '+result   built'
  called standalone "\"cwd\": \"$work/Other Folder/GameTransfer.app/Contents/Resources/converter\"" \
    "\"GAMETRANSFER_DATA_DIR\": \"$home/Library/Application Support/Game Transfer\""
  expect standalone-own-data 0
  grep -qF "\"GAMETRANSFER_DATA_DIR\": \"$work/own\"" $work/stub-standalone/calls.jsonl
  result standalone-own-data-folder $(( ! $? )) "a folder that is set already wins"
  expect standalone-swapped-signature 0  # running it changed nothing inside: a __pycache__ would break the signature

  # The Unity part, inside the moved app: it finds its helper programs there, and answers through the whole chain.
  unity_python=$(cd $repo/converter && $clean PATH=/usr/bin:/bin PYTHONDONTWRITEBYTECODE=1 \
    $(sed -n 's/^python //p' $work/which-python.log) -c 'from gametransfer import python; print(python.find((3, 11), (3, 10)) or "")')
  if [[ -n $unity_python ]]; then
    inside=$moved/Contents/Resources/engines/unity
    tools_inside() {
      cd $inside/converter && $clean PATH=/usr/bin:/bin:/usr/sbin:/sbin PYTHONDONTWRITEBYTECODE=1 GAMEPORT_DATA_DIR=$work/data/unity \
        $unity_python - $inside <<'PYTHON'
import subprocess, sys
from pathlib import Path
from gameport import il2cpp, sound_loops, tools, validate, video_shader
inside = Path(sys.argv[1]).resolve()
found = {"hlslcc": tools.find_hlslcc(), "metalcheck": validate.find_metalcheck(), "launcher": tools.find_launcher(),
         "soundloops": sound_loops.find_tool(), "lift": il2cpp.LIFT / "lift.py", "pehost": il2cpp.PEHOST / "src/pe.c",
         "video shader project": video_shader.TEMPLATE / "Packages/manifest.json"}
if (inside / "pydeps").is_dir():
    found["iced-x86"] = il2cpp.bundled_pydeps()
for name, path in found.items():
    print(name, path)
    assert path and Path(path).exists() and Path(path).resolve().is_relative_to(inside), name
usage = subprocess.run([found["hlslcc"]], capture_output=True, text=True)
assert usage.returncode == 2 and "usage: hlslcc_cli" in usage.stderr, usage
PYTHON
    }
    check standalone-unity-tools tools_inside
    # A tiny Windows game of a Unity version that doesn't exist, made by game-porter's own test helper.
    (cd $repo/engines/unity/converter && PYTHONDONTWRITEBYTECODE=1 $unity_python -c 'import sys
from pathlib import Path
from tests.test_inspect import windows_game
windows_game(Path(sys.argv[1]), 22, "2022.3.999f1")' $work/unity) > $work/unity-game.log 2>&1
    (cd / && keep standalone-unity $clean $real_data $moved/Contents/MacOS/GameTransfer --headless --no-boot-test $work/unity/Game $work/out-unity)
    expect standalone-unity 2 "+stage    tools 10% Finding Unity 2022.3.999f1's Mac player" '+Unity 2022.3.999f1, Mono scripting'
  else
    print "SKIP standalone-unity (it needs Python 3.10 or newer)"
  fi
  check standalone-still-signed codesign --verify --deep --strict $moved
  check standalone-still-clean no_leftovers $moved
fi

# ---- A real game, when there is one ---------------------------------------------------------------------------------------------------------
if [[ -n ${GAMETRANSFER_TEST_GAME:-} ]]; then
  # The save folder is named once, in its own line, whether the converter writes it as an absolute path or with "~". Below
  # it is what happened to the saves, when --saves was given.
  expect real-game 0 '+result   built' '+app      ' '+check    boot skipped' '+  - Recognised the game: ' "+saves    $work/saves-real/" \
    '+The game now keeps its saves in' '-Saves are kept in'
  (( ${#helpers} == 4 )) && expect standalone-game 0 '+result   built' '+app      ' '+check    boot skipped' \
    "+saves    $home-game/Library/" '-Saves are kept in'
else
  print "SKIP real-game, standalone-game (no Windows game here; name one with GAMETRANSFER_TEST_GAME=<game>)"
fi

# ---- The end -----------------------------------------------------------------------------------------------------------------------------------
left=$(pgrep -fl -- $work)
result nothing-left-running $(( ! ${#left} )) $left

print
if (( failures )); then
  print "$failures test(s) failed. Logs: $work"
  exit 1
fi
print "All tests passed."
rm -rf $work
