# Game Transfer: the Mac app

A window around the converter in [`converter/`](../converter/gametransfer). Drop a Windows game on it. It says which
engine the game was made with and what is needed, then plays the game right away or makes a Mac app of it. How it is
built inside, and what went wrong on the way: [docs/app.md](../docs/app.md).

It grew out of Game Porter's app (`engines/unity/app`, MIT License). The files that contain parts of it say so in their
first lines.

## Build

```sh
zsh app/build_app.sh            # app/build/GameTransfer.app, which runs the converter of this checkout
zsh app/build_app.sh --bundle   # the standalone app: everything is inside, it works without this checkout
zsh app/build_dmg.sh            # app/build/GameTransfer.dmg with the standalone app
```

This needs Apple's Command Line Tools (`xcode-select --install`), not Xcode. The app is for Macs with an Apple chip and
macOS 13 or newer.

| | Development build | Standalone app (`--bundle`) |
|---|---|---|
| Converter | `converter/` of this checkout, so a change there counts at once | a copy inside the app |
| Downloads and settings of the converter | `tools/` | `~/Library/Application Support/Game Transfer/` |
| Unity games | need `zsh engines/unity/setup.sh` once | the same, before the app is built |
| RPG Maker XP, VX and VX Ace games | need `scripts/build_mkxpz.sh` once: it builds mkxp-z, the engine that plays them | the same, before the app is built. Without it the build prints a note, and the app's checklist says how to add it later |

- **Python is not included.** The Mac needs one that is 3.9 or newer and works; Apple's Command Line Tools bring one.
  Unity games need 3.10 (3.11 when they were made with IL2CPP).
- The app is signed for this Mac only ("ad hoc") and not notarized by Apple. On another Mac, macOS blocks it the first
  time: System Settings > Privacy & Security > Open Anyway.
- After every new build macOS may ask again whether the app may use the Desktop, Documents or Downloads folder, because
  the signature has changed.
- **License**: GNU GPL 3.0. The text is in the app (`Contents/Resources/LICENSE.txt`) and next to it in the dmg, and
  the About window names it. When mkxp-z is inside, whoever passes the app on has to pass on mkxp-z's exact source code
  and build script as well: [docs/licenses.md](../docs/licenses.md).
- `build_dmg.sh` also packs any other `.app` or `.zip` into a dmg (`--help`). It warns when that is a converted game:
  those contain the game and must stay private.

## Use

1. **Drop the game**: its `.exe` (or `.pck`), or the folder it is in.
2. Read **What this game needs**. What is missing comes first, with what to do about it.
3. **Play Now** starts the game without making anything. Unity games can't be played this way.
4. **Convert to Mac App** makes `<Name>.app` in `~/Applications/Games`, or in the folder you choose. Then the app is
   started once, protected, to see whether it works. That happens in the background, without a window or sound; only
   when it finds a problem, or the engine can't do it that way, a window opens for a few seconds. **Test-start the Mac
   app** can also be set to always use the window, which checks the first screen too, or turned off.
5. **Game saves** shows where the saves are kept, before and after converting. **Choose Folder…** moves them to another
   place, such as another disk or a synced folder. The menu beside it opens the folder, brings the saves back to the
   normal place, and with **Import Saves…** the game goes on with others: those of the Windows game, a backup, or ones
   that were kept earlier. Existing saves are never deleted.

Closing the window doesn't stop a game or a conversion; quitting asks first. While saves are being moved, the app waits
for that before it quits. The next game can be chosen when all of that is over.

**Language**: in the menu Game Transfer > Language, choose System Default, English or 简体中文. It counts from the next
time the app is opened; when nothing is running, the app offers to restart at once. The converter's messages follow.
System Settings > General > Language & Region > Applications changes the same setting.

## Without a window

```sh
app=app/build/GameTransfer.app/Contents/MacOS/GameTransfer
$app --headless [--saves <folder>] [--test auto|window|off] [--allow-missing-packages] <game> <output folder>
$app --headless --play [--saves <folder>] <game>
$app --headless --which-python
```

It prints every event as it arrives, then the result, in English. The exit code is the converter's: 0 built or played, 1
not supported, 2 failed or cancelled; 128 + signal when it had to be forced to stop, 64 for wrong arguments. Ctrl-C
cancels. `--test` is the setting **Test-start the Mac app**; `--no-boot-test` means `--test off`. With `auto`, the
default, `GAMETRANSFER_TEST=quiet` in the environment makes sure that a test start never opens a window. For daily use
there is also the command line tool `./game-transfer`; this mode exists to test what the window does.

## Tests

```sh
zsh app/tests/run_tests.sh        # about a minute; nothing of yours is touched
zsh app/tests/test_build_dmg.sh   # the dmg script, about a minute
GAMETRANSFER_TEST_GAME=<Windows game> zsh app/tests/run_tests.sh   # also converts that game with both kinds of app
```

Without the helper programs of the Unity part (`zsh engines/unity/setup.sh`) the tests of the standalone app are skipped.

**Tests show no window and play no sound**, not even for a second: somebody is working on this Mac. Both scripts keep to
that. What can't be tested this way (the app's real window, a test start, a running game) is only done after asking the
user. Until then it counts as not tested.

Pictures of every screen are in `app/build/snapshots/en` and `zh-Hans` afterwards: look at them after changing the
window. [docs/app.md](../docs/app.md#tests) says what is tested and what isn't.
