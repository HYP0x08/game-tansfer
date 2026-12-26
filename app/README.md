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
| RPG Maker XP, VX and VX Ace games | need `scripts/build_mkxpz.sh` once | the same, but give the script the folder for the result: the standalone app doesn't look into `tools/`. Its checklist shows the exact one, `~/Library/Application Support/Game Transfer/runtimes/mkxp-z/<version>` |

- **Python is not included.** The Mac needs one that is 3.9 or newer and works; Apple's Command Line Tools bring one.
  Unity games need 3.10 (3.11 when they were made with IL2CPP).
- The app is signed for this Mac only ("ad hoc") and not notarized by Apple. On another Mac, macOS blocks it the first
  time: System Settings > Privacy & Security > Open Anyway.
- After every new build macOS may ask again whether the app may use the Desktop, Documents or Downloads folder, because
  the signature has changed.
- `build_dmg.sh` also packs any other `.app` or `.zip` into a dmg (`--help`). It warns when that is a converted game:
  those contain the game and must stay private.

## Use

1. **Drop the game**: its `.exe` (or `.pck`), or the folder it is in.
2. Read **What this game needs**. What is missing comes first, with what to do about it.
3. **Play Now** starts the game without making anything. Unity games can't be played this way.
4. **Convert to Mac App** makes `<Name>.app` in `~/Applications/Games`, or in the folder you choose. Then the app is
   started once for a few seconds, protected, to see whether it works (the checkbox turns that off).
5. **Game saves** shows where the saves are kept. **Choose Folder…** picks another place, such as another disk or a
   synced folder. The same is possible after converting, with **Move Saves…**, at any time. Existing saves are never
   deleted.

Closing the window doesn't stop a game or a conversion; quitting asks first.

**Language**: English or Simplified Chinese, whichever comes first in macOS's languages. To choose one for this app
only: System Settings > General > Language & Region > Applications, or

```sh
defaults write local.gametransfer.app AppleLanguages '("zh-Hans")'   # back to the system's: defaults delete local.gametransfer.app AppleLanguages
```

## Without a window

```sh
app=app/build/GameTransfer.app/Contents/MacOS/GameTransfer
$app --headless [--saves <folder>] [--no-boot-test] [--allow-missing-packages] <game> <output folder>
$app --headless --play [--saves <folder>] <game>
$app --headless --which-python
```

It prints every event as it arrives, then the result, in English. The exit code is the converter's: 0 built or played, 1
not supported, 2 failed or cancelled; 128 + signal when it had to be forced to stop, 64 for wrong arguments. Ctrl-C
cancels. For daily use there is also the command line tool `./game-transfer`; this mode exists to test what the window
does.

## Tests

```sh
zsh app/tests/run_tests.sh        # about a minute; no window opens, nothing of yours is touched
zsh app/tests/test_build_dmg.sh   # the dmg script, about 40 seconds
GAMETRANSFER_TEST_GAME=<Windows game> zsh app/tests/run_tests.sh   # also converts that game with both kinds of app
```

Pictures of every screen are in `app/build/snapshots/en` and `zh-Hans` afterwards: look at them after changing the
window. [docs/app.md](../docs/app.md#tests) says what is tested and what isn't.
