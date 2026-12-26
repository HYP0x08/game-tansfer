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
| `GameTransferApp.swift` | entry point (`--headless`, or the window), menus, closing and quitting |
| `AppModel.swift` | the state of the window and everything the buttons do |
| `SetupView`, `RunningViews`, `ResultView` | the screens: game and checklist; converting and playing; the result |
| `Converter.swift` | starts Python, reads events, cancels; the converter's folder and environment |
| `PythonFinder.swift` | finds a Python that works |
| `Preflight.swift`, `SavesInfo.swift`, `ConversionResult.swift`, `JSON.swift` | the converter's answers as Swift values |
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
| `requirements[].action` | its instructions, a button for `url` ("Learn More…" for `kind: tool`, else "Download…"), and one to add the downloaded file when it has `accept_extensions` |

- **Playing** ends on the setup screen with a line of text. Only a problem gets the result screen.
- **The result screen** takes everything from the `done` event; `report.json` isn't read. A sentence that comes as a
  warning, a check and in the summary is shown once. Next steps that only name the save folder are left out: the row
  "Game saves" shows it, and stays right when the saves are moved from there.
- **Open Game** asks first when `existing_saves` isn't empty, and offers the test mode.
- **Closing the window** stops nothing. The app stays in the Dock and quits by itself when a game that was played with
  the window closed has ended; after a conversion the window comes back. **Quitting** asks, then closes the game or
  cancels the conversion, and waits for that.

## Saves

The setup screen only **plans**: a chosen folder is remembered for this game (settings key `savesFolders`, by
`game.saves.folder`, so a game's .exe and its folder are the same game) and passed as `--saves` with the next
conversion or game. Once the converter has used it, the plan is forgotten and the converter's own answers tell the
place. Without that, a later move would be undone by the next conversion (`ui-saves-later-move-stays`).

On the result screen, and for **Use Default** when the saves are elsewhere already, `gametransfer.saves` runs at once
and its `message` says what happened to the saves.

`SavesInfo.folder(for:in:)` repeats one rule of `saves.py` (`own_folder`), only to show a plan: in the chosen folder
every game gets a folder of its own.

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
| `GAMETRANSFER_DATA_DIR` | the converter's downloads and settings |
| `GAMETRANSFER_PYTHONS` | Pythons to try instead, separated by colons |
| `GAMETRANSFER_DEFAULTS` | a settings file instead of the user's: a path without `.plist` |
| `GAMETRANSFER_BUILD_DIR` | where `build_app.sh` and `build_dmg.sh` put their results |

## Languages

Write the English sentence in the code; SwiftUI and `String(localized:)` look it up. Then add the Chinese one to
`zh-Hans.lproj/Localizable.strings`. `run_tests.sh` compiles the texts out of the code and fails when one is missing
or not used any more (`texts-zh-Hans`). Use the words of the converter's translations: 存档, 转换, 试运行, 测试模式.

Texts from the converter are shown with `Text(verbatim:)`. They arrive translated, because every command gets
`GAMETRANSFER_LANG`; one without a translation stays English. Names in the checklist and engine names stay English.

## Tests

`app/tests/run_tests.sh` runs all of this at the same time, each part with its own home folder and settings:

| Part | What it shows |
|---|---|
| headless runs with the stand-in converter (`tests/stub_converter`) | arguments, environment, events as they happen, results, exit codes, cancelling, a broken first Python |
| `tests/UISnapshots.swift` | the window's model through every kind of answer; every screen as a picture, without opening a window |
| the same with the real converter | the app understands what the real one says, and really moves saves and back |
| texts, Command Line Tools | every text has a translation; it compiles without Xcode |
| the standalone app, moved to another folder | complete, signed, no path of this Mac in it, still signed after running; the Unity part answers |
| `GAMETRANSFER_TEST_GAME=<game>` | a real conversion with both kinds of app, without the test start |

The stand-in's modes are listed at the top of `stub_converter/gametransfer/convert.py`, `preflight.py` and `run.py`.
When the protocol changes, change the stand-in in the same step.

**Not covered by the script**, because it would open windows: the real window. On 2026-12-26 it was driven from inside
its own process, on macOS 26.2:

- with the real converter, `Natsumajo.exe` (Godot) and an open-source RPG Maker MV game: check, Play Now, Stop, convert
  with the test start, move the saves and back, test mode;
- with the stand-in: a file and a folder dropped on it (with a made-up pasteboard), closing it while a game or a
  conversion runs, opening it again from the Dock, the question before quitting, the window in Chinese.

Not tried yet: a hand on the mouse, the open panels, Open Game, games of RPG Maker MZ, XP, VX, VX Ace and Unity in the
window, another Mac, macOS 13 to 15, an account without Homebrew.

## Pitfalls

**Building**

- **No `@State`, `#Preview`, `@Observable`, `@Entry`.** They are macros in current SDKs, and their plug-in only comes
  with Xcode. With the Command Line Tools the app wouldn't compile. State is in `AppModel` (`@Published`).
- **`-module-cache-path` must be absolute**, or swiftc reports system modules as defined twice.
- **`swiftc -emit-localized-strings` needs `-c`.** With `-typecheck` it writes nothing and says nothing.
- **`Text("a" + "b")` isn't translated**: that is a String, not a key. The same goes for a String variable.

**Processes**

- **Homebrew's Python can be broken** while its version looks fine (agent.md, "Python"). Try the imports.
- **`/usr/bin/python3` can be a stand-in** that opens an installer window. `xcode-select -p` may also name a folder
  that is gone, so look for the program itself.
- **`Process` passes arguments in decomposed form (NFD)**: `ゲ` arrives as two characters. It names the same file but
  isn't the same text. Python code that compares names has to normalize them first.
- **Read stdout and stderr on threads of their own.** `FileHandle.bytes` runs all reads one after another: events then
  wait for the next line on stderr.
- **A `__pycache__` in the app breaks its signature.** `PYTHONDONTWRITEBYTECODE=1` belongs in the environment of
  everything that runs Python in there. In tests, `env -i` drops it again unless it is named after it.

**macOS**

- **A plain argument on the command line is opened as a document**, and then SwiftUI doesn't show the window. Tests of
  the window pass what they need in environment variables.
- **`UserDefaults.standard` ignores `$HOME` and `CFFIXED_USER_HOME`.** A test that uses it writes into the user's
  settings; `UserDefaults(suiteName: "<absolute path>")` is a file of its own. AppKit itself saves the window's
  position there: give a test app that opens a real window its own bundle identifier, and call
  `window.setFrameAutosaveName("")` first.
- **`NSHomeDirectory()` leaves out `/private`**: compare it with `/var/...`, not `/private/var/...`.
- **NSOpenPanel and `.bundle`**: `UTType(filenameExtension: "bundle")` alone is a made-up type that no real bundle
  has. Ask for the type that conforms to `.package` as well.
- **Pictures of views need a background**, or dark mode draws white on nothing.
- **An ad hoc signature changes with every build.** macOS then asks again for access to Desktop, Documents and
  Downloads.
