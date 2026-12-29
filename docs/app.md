# The Mac app

Code: `app/GameTransfer/*.swift`. Building, using and testing it: [app/README.md](../app/README.md). What it says to
the converter: [app-protocol.md](app-protocol.md).

## What it is and isn't

A window around `python3 -m gametransfer.preflight | convert | run | saves`. **The app knows nothing about engines.**
It shows what the converter answers, so a new backend needs no change here.

- Decide by `result`, `state`, `status`, `kind` and `id`, never by a text: texts change and come translated.
- A value the app doesn't know (a newer converter) is shown as neutral or left out, never a crash
  (`ui-newer-converter`).
- Never promise more than was checked: a green check only for `evidence: boot-tested`, a plain one for "built, not
  started".
- The game goes to the converter **as it was chosen**. A dropped .exe is not replaced by its folder: many small games
  are one .exe lying among other things.

## Files

| File | What it does |
|---|---|
| `GameTransferApp.swift` | entry point (`--headless`, or the window), menus, closing, quitting and restarting |
| `AppModel.swift` | the state of the window and everything the buttons do |
| `SetupView`, `RunningViews`, `ResultView` | the screens: game and checklist; converting and playing; the result |
| `Converter.swift` | starts Python, reads events, cancels; the converter's folder and environment |
| `PythonFinder.swift` | finds a Python that works |
| `Preflight.swift`, `SavesInfo.swift`, `ConversionResult.swift`, `JSON.swift` | the converter's answers as Swift values |
| `Language.swift` | the language chosen for this app, and the menu for it |
| `Headless.swift` | the same work without a window, for scripts and tests |
| `zh-Hans.lproj/` | the Chinese texts; `en.lproj` is empty on purpose, because the keys are the English texts |
| `make_icon.swift` (in `app/`) | draws the icon; `build_app.sh` runs it when it has changed |

## Screens

`AppModel.screen`: `setup` → `converting` or `playing` → `result`, or back to `setup`.

| The check says | The setup screen shows |
|---|---|
| `support: experimental` | a badge and one sentence |
| `support: recognized`, or a blocking requirement with `kind: engine`, `status: unsupported` | "This game can't be converted" with the reason; no places to choose |
| something blocking with `status: missing` | the checklist with what to do; Convert is off |
| `can_override: true` | a checkbox "Convert anyway, without the missing parts" (`--allow-missing-packages`), off for every new game |
| `can_run: true` and no `blockers` | **Play Now** |
| `requirements[].action` | its instructions, a button for `url` ("Learn More…" for `kind: tool`, else "Download…"), and one to add the downloaded file when it has `accept_extensions`. `label` is the name of that second one, so it says "use" or "add", not "get" |

- **The checklist**: what blocks first, then the warnings, what is ready, and the notes (`status: optional`). One or two
  warnings or notes are shown as they are; three and more fold behind "3 warnings" or "3 notes". Those lines only count:
  they once spoke of Unity's plug-ins and of helpers that a Mac doesn't need, and stood over the silent music and the
  skipped videos of an RPG Maker game. Nobody opens a line that says "not needed".
- **Another game** can't be chosen while one is being converted or played, or its saves are being changed
  (`canChooseGame`): the screen, and what is said at the end, would name the wrong one. The menu item, the buttons (also
  **Convert Another Game**) and a dropped file ask that. `setGame` doesn't: starting over goes through it as well. A
  game chosen on the result screen leads to its own setup screen.
- **Adding a package and changing the saves** wait for each other (`isChangingSetup`), and **Check Again** for both: a
  check follows every new package, and its answer would replace the converter's `message` about the saves.
- **Test-start the Mac app** is the converter's `--test`: in the background (`auto`, the default), with the game's
  window (`window`), or `off`. The default isn't passed on as an option, because an option beats `$GAMETRANSFER_TEST`,
  and the tests need `quiet` in there to count. Settings key: `testStart`; where that is missing, an older `bootTest`
  that was switched off still means off. Only `window` announces a window for sure. When one opens after all, the
  converter's stage message says so.
- **Playing** ends on the setup screen with a line of text. Below it stands what the converter has said meanwhile
  (`warning`), for example which files the game has written beside its program; but not what the row of the saves says as
  well. Only a problem gets the result screen.
- **Cancel**: the app knows that it asked for it, so a game that was cancelled before it started is no error, although
  the converter answers `failed`. A cancel that comes too late changes nothing: the answer is `built`, and the result is
  shown (`ResultCollector`). Unfinished files are only mentioned when there was no answer although the converter had
  reported something. A line on stderr alone isn't that: Python writes some when it is stopped while it still loads.
- **The result screen** takes everything from the `done` event; `report.json` isn't read. A sentence that comes as a
  warning, a check and in the summary is shown once. Next steps that only name the save folder are left out: the row
  "Game saves" shows it, and stays right when the saves are moved from there.
- **Open Game** asks first when `existing_saves` isn't empty, and offers the test mode.
- **Open Game, Play in Test Mode and Show in Finder** first look whether the app is still in its folder (`finishedApp`),
  and say so when it isn't. Otherwise nothing visible happens: what the launcher of the test mode writes, nobody sees.
- **Closing the window** stops nothing. The app stays in the Dock and quits by itself when a game that was played with
  the window closed has ended; after a conversion the window comes back. When neither runs, closing the window quits.
- **Quitting** asks, then closes the game or cancels the conversion, and waits for that (`AppModel.quit`). A change of
  the saves can't be broken off: the app waits for it without a question, and stays when it didn't work, to show why.
  Quitting a second time meanwhile ends the app at once. That is macOS's own rule; the converter then finishes the
  change alone.

## Saves

The row "Game saves" is the same on the setup and the result screen: **Choose Folder…**, and in its menu **Open Folder**,
**Import Saves…** (`--use`) and **Use the Normal Place**. Every choice counts right away: `gametransfer.saves` runs, for the
Windows game before the conversion and for the app after it, and its `message` says what happened. The app remembers no
folder and repeats no rule of `saves.py`: an earlier version only planned a change on the setup screen and passed
`--saves` later, which needed both, and a plan that was forgotten too late undid a later move.

- `problem` (the disk isn't connected, ...) stands in place of the number of files.
- `reachable: false` switches **Open Folder** off: there is nothing to open, and the game won't make the folder either.
  **Check Again** appears below it (`gametransfer.saves` without a change), for when the disk is back. With any other
  `problem` Open Folder stays on and gives the folder to Finder, which may open what this app isn't allowed to read.
- **Open Folder** says "The game makes it when it saves for the first time" only about the normal place. A chosen folder
  that isn't there any more was there at the last check: the converter is asked again, and its `problem` is shown.
- `other_saves` adds the button **Use the Other Saves Instead**, unless there is a `problem`: then the converter refuses
  that. Its answer names the ones that gave way, so the same button leads back.

## Running the converter

- **Python**: `PythonFinder` tries `python3` and `python3.19` down to `3.9` in `/opt/homebrew/bin` and
  `/usr/local/bin`, then `/usr/bin/python3`, the last only when `xcode-select -p` names a folder that really has a
  Python. "Works" means: 3.9 or newer and `import plistlib, ssl, zlib, ctypes` succeeds. The first one that works is
  used until the app quits. `GameTransfer --headless --which-python` lists what was tried and why it failed.
- **Folder**: `$GAMETRANSFER_CONVERTER_PATH`, else `Contents/Resources/converter` (standalone app), else the path in
  Info.plist (development build), else a `converter/` near the app.
- **Environment**: a fixed `PATH`, no inherited `PYTHON*`, unbuffered UTF-8, no `__pycache__`, `GAMETRANSFER_LANG`,
  and `GAMETRANSFER_DATA_DIR` for the standalone app unless it is set. `GAMEPORT_DATA_DIR` is left to
  `engines/unity.py`.
- **Cancel** sends SIGINT, so that Python can clean up, and SIGTERM after five seconds. Foundation starts the
  converter in its own process group: Ctrl-C in a terminal only reaches the app, which passes it on.
- **Default output folder**: `~/Applications/Games`. It needs no password, Spotlight finds the games, and there is no
  space in it: some Unity versions can't play videos from a path with one. The converter creates it.

| Variable | For |
|---|---|
| `GAMETRANSFER_CONVERTER_PATH` | another converter folder (the tests' stand-in) |
| `GAMETRANSFER_DATA_DIR` | the converter's downloads and settings; `build_app.sh --bundle` takes mkxp-z from there |
| `GAMETRANSFER_PYTHONS` | Pythons to try instead, separated by colons |
| `GAMETRANSFER_DEFAULTS` | a settings file instead of the user's: a path without `.plist` |
| `GAMETRANSFER_TEST` | passed on to the converter, for when the setting is the default. `quiet`: a test start never opens a window |
| `GAMETRANSFER_BUILD_DIR` | where `build_app.sh` and `build_dmg.sh` put their results |

## The standalone app

`build_app.sh --bundle` puts these into `Contents/Resources`, laid out like a checkout, because the converter finds
everything from its own place (`paths.ROOT`):

| Where | What |
|---|---|
| `converter/gametransfer/` | the converter |
| `engines/unity/` | the Unity backend with its `LICENSE` and `THIRD_PARTY_NOTICES.txt`; its helper programs are in `bin/`, iced-x86 in `pydeps/` |
| `runtimes/mkxp-z/<version>/` | everything `scripts/build_mkxpz.sh` made, also `LICENSE.txt` and `BUILD.txt` (its source code and what we changed). The version is `VERSION` in `engines/rpgmaker_rgss.py` |
| `LICENSE.txt` | the GPL 3.0. The development build has it as well, and the About window names it |

- mkxp-z and iced-x86 may be missing: the build prints a note, and the app does without. Half an mkxp-z stops the build,
  because the app would call that engine ready.
- Every program is signed first, the app last. From then on nothing in it may change: the converter only reads there,
  and downloads and settings go to `~/Library/Application Support/Game Transfer`.
- `build_dmg.sh` puts `LICENSE.txt` next to the app and refuses a Game Transfer without one. With mkxp-z inside it says
  what has to go along when the dmg is passed on ([licenses.md](licenses.md)).

## Languages

Write the English sentence in the code; SwiftUI and `String(localized:)` look it up. Then add the Chinese one to
`zh-Hans.lproj/Localizable.strings`. `run_tests.sh` compiles the texts out of the code and fails when one is missing
or not used any more (`texts-zh-Hans`). Use the words of the converter's translations: 存档, 转换, 试运行, 测试模式.

Texts from the converter are shown with `Text(verbatim:)`. They arrive translated, the names in the checklist as well,
because every command gets the window's language as `GAMETRANSFER_LANG`; one without a translation stays English. Names
such as Godot, RPG Maker VX Ace or mkxp-z are the same in every language.

**Game Transfer > Language** writes the entry `AppleLanguages` into the app's own settings; System Default removes it.
macOS's System Settings change the same entry. macOS reads it only when an app starts, so the window, and with it the
converter's messages, stay as they are until then. The app says so at once, in the language that was chosen. **Restart
Now** opens the app a second time and then quits the first, which stays when that fails. It is offered only while
nothing runs that it would break off (`canRestart`).

## Tests

`app/tests/run_tests.sh` runs all of this at the same time, each part with its own home folder and settings:

| Part | What it shows |
|---|---|
| headless runs with the stand-in converter (`tests/stub_converter`) | arguments, environment, events as they happen, results, exit codes, cancelling, a broken first Python |
| `tests/UISnapshots.swift` | the window's model through every kind of answer; the menus, the questions, and buttons as VoiceOver reads them; every screen as a picture, without opening a window |
| the same with `--quit` | AppKit quits, with the app's own delegate, and waits for a change of the saves first |
| the same with the real converter | the app understands what the real one says, and really moves saves and back |
| texts, Command Line Tools | every text has a translation; it compiles without Xcode |
| the standalone app, moved to another folder | complete with all licenses, signed, no path of this Mac in it, still signed after running; the Unity part answers; a VX Ace game (made up) is converted with the mkxp-z inside (made up, too) |
| builds without mkxp-z and with half of one | a note and an app that works; no app |
| `GAMETRANSFER_TEST_GAME=<game>` | a real conversion with both kinds of app, without the test start |

The stand-in's modes are listed at the top of `stub_converter/gametransfer/convert.py`, `preflight.py`, `run.py` and
`saves.py`. When the protocol changes, change the stand-in in the same step. At the end, nothing that was started may
still be running (`nothing-left-running`).

`app/tests/test_build_dmg.sh` tests the dmg script on its own.

On 2026-12-28 a standalone app with the real mkxp-z inside (`gt3`) was moved into a folder with a Chinese and a Persian
name and spaces, and started with `--headless` and an empty home folder. It converted a real game for RPG Maker VX Ace
into another such folder, and its test start passed (without a window). An app that was built earlier that day had done
the same with a game for MZ. The apps are signed and have no path of this Mac in them.

### No window, no sound

The user's rule for every test: nothing may show up on the screen, and nothing may be heard. The scripts keep to it like
this, and new tests have to:

- Views and alerts are drawn into pictures and never put on the screen. The bundle that does it is `LSBackgroundOnly`.
- The app asks every question through `AppModel.ask`, shows every open panel through `pick`, and opens things only
  through `open` and `showFile`. The tests replace all four (`quiet`), and what they don't expect fails the test.
- The stand-in's game is `/bin/sleep`, and its test mode launcher only writes a line into a file.
- Every program gets `GAMETRANSFER_TEST=quiet`, and real conversions get `--no-boot-test` on top of that.
- Dmgs are attached with `-nobrowse`.

**The real window is therefore not covered. Open it only after asking the user**; until then say "not tested". On
2026-12-26, before that rule, it was driven from inside its own process, on macOS 26.2:

- with the real converter, `Natsumajo.exe` (Godot) and an open-source RPG Maker MV game: check, Play Now, Stop, convert
  with the test start, move the saves and back, test mode;
- with the stand-in: a file and a folder dropped on it (with a made-up pasteboard), closing it while a game or a
  conversion runs, opening it again from the Dock, the question before quitting, the window in Chinese.

Not tried yet: a test start of a real game since there are three kinds of it (`auto` and `window` have only been given
to the stand-in so far), its pop-up button, the menu Language and Restart Now in the real app, Choose Game… in the menu
bar while something runs, quitting while the saves are being moved, the About window, a hand on the mouse, the open
panels, Open Game, games of RPG Maker MZ, XP, VX, VX Ace and Unity in the window, another Mac, macOS 13 to 15, an
account without Homebrew.

## Pitfalls

**Building**

- **No `@State`, `#Preview`, `@Observable`, `@Entry`.** They are macros in current SDKs, and their plug-in only comes
  with Xcode. With the Command Line Tools the app wouldn't compile. State is in `AppModel` (`@Published`).
- **`-module-cache-path` must be absolute**, or swiftc reports system modules as defined twice.
- **`swiftc -emit-localized-strings` needs `-c`.** With `-typecheck` it writes nothing and says nothing.
- **`Text("a" + "b")` isn't translated**: that is a String, not a key. The same goes for a String variable.
- **A `@Published` property with a default value calls its `didSet` when `init` sets it**, and then stores a setting
  that nobody chose. Declare it without a default: then `init` only gives it its first value.
- **A button right in the App's `body` (`.commands`) stays on, whatever `.disabled` says**: nothing there observes the
  model. A small view with `@ObservedObject` does (`ChooseGameButton`, `LanguageMenu`).

**Processes**

- **Homebrew's Python can be broken** while its version looks fine (agent.md, "Python"). Try the imports.
- **`/usr/bin/python3` can be a stand-in** that opens an installer window. `xcode-select -p` may also name a folder
  that is gone, so look for the program itself.
- **`Process` passes arguments in decomposed form (NFD)**: `ゲ` arrives as two characters. It names the same file but
  isn't the same text. Python code that compares names has to normalize them first.
- **Call `converter.run(job)` before the `Task` that reads its events, not in it.** That call begins the job; a cancel
  that came before the task had begun was lost. The window said "Stopping…", and the conversion went on.
- **Read stdout and stderr on threads of their own.** `FileHandle.bytes` runs all reads one after another: events then
  wait for the next line on stderr.
- **A `__pycache__` in the app breaks its signature.** `PYTHONDONTWRITEBYTECODE=1` belongs in the environment of
  everything that runs Python in there. In tests, `env -i` drops it again unless it is named after it.

**macOS**

- **A plain argument on the command line is opened as a document**, and then SwiftUI doesn't show the window. Tests of
  the window pass what they need in environment variables.
- **`UserDefaults.standard` ignores `$HOME`, `CFFIXED_USER_HOME` and `__CFPREFERENCES_AVOID_DAEMON`.** A test that uses
  it writes into the user's settings; `UserDefaults(suiteName: "<absolute path>")` is a file of its own. AppKit itself
  saves the window's position there: give a test app that opens a real window its own bundle identifier, and call
  `window.setFrameAutosaveName("")` first.
- **`NSApp.terminate` hangs in a block of the main queue or a main-actor `Task`** when the app has to wait before it
  quits (`.terminateLater`). AppKit waits inside of the call, the main queue does nothing else until its block is over,
  and so the reply never comes. A key, a click and `perform(_:with:afterDelay:)` don't come through that queue.
- **Looking up `AppleLanguages` always finds something**: without an entry of the app's own it goes on to the system's
  languages. `persistentDomain(forName:)` has the app's own entry, or nothing.
- **A menu can be tested without a window**: `NSHostingMenu(rootView:)` (macOS 14.4) makes the NSMenu. To choose an
  item, send its `action` to its `target`: `performActionForItem(at:)` does nothing unless an app is running.
- **So can the texts and buttons of a view**, as VoiceOver reads them (`Reading` in `UISnapshots.swift`). An
  `NSHostingView` only has `accessibilityChildren` once `accessibilityEnhancedUserInterface` is set on the
  `NSApplication`, which VoiceOver does. Ask the children by key (`value(forKey:)`): cast to `NSAccessibilityProtocol`
  they give no role. What is in a `Menu` isn't among them.
- **`NSHomeDirectory()` leaves out `/private`**: compare it with `/var/...`, not `/private/var/...`.
- **NSOpenPanel and `.bundle`**: `UTType(filenameExtension: "bundle")` alone is a made-up type that no real bundle
  has. Ask for the type that conforms to `.package` as well.
- **Pictures of views need a background**, or dark mode draws white on nothing.
- **An ad hoc signature changes with every build.** macOS then asks again for access to Desktop, Documents and
  Downloads.
