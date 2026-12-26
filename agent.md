# 通用游戏转换器

Pitfalls met while building this project, in English: what happened, why, and what to do. Read the section you are about
to work on. Add new ones here as soon as they cost you time. Rules that must never be broken are in `CLAUDE.md`; how
things work is in `docs/`.

## Recognising games

- **The first game was not what it was thought to be.** `Natsumajo.exe` was called an RPG Maker game; it is Godot 4.6.1
  (the .exe has a section `pck` and ends with `GDPC`). Look at the files before choosing a route.
- **One big .exe can be a whole game.** Godot appends its pack to the program; Enigma Virtual Box packs RPG Maker games
  into one file. An .exe alone is a valid input, and so is a folder.

## Godot

- **The pack must be named like the program**: `Contents/Resources/<executable name>.pck`. The official 4.6 release
  template has no `--main-pack`, `--path` or `--script`, so nothing else can point to it.
- **`override.cfg`** is read from `Contents/Resources` and `Contents/MacOS`, not from beside the .app.
- **Black textures on Apple Silicon are BPTC in Godot 3, not S3TC.** Image formats 22 to 24 in files named `.s3tc.stex`
  come out black in 3.6 (GLES3 on macOS has no BPTC). S3TC works, and Godot 4 shows both. An early test here said the
  opposite because the test project's setting was inverted: check what a sample really contains.
- **Embedded packs of 4.0 to 4.2 have no "relative offsets" flag**: file offsets may count from the start of the .exe.
  Cutting the pack out of the .exe without fixing them gives a pack that opens and then fails to load files.
- **Template version = game version, exactly**, and `.mono` templates for C# games. arm64 templates exist from 3.3 on
  (3.3-stable was downloaded and started); older ones are Intel programs and need Rosetta.
- **Fetch one file, not the whole template archive.** The archives have 0.6 to 1.2 GB; `remotezip.py` reads only
  `macos.zip` out of them with HTTP ranges.

## Mac apps

- **Nothing may change inside a signed app.** Saves, logs and settings go elsewhere, or macOS refuses to start the app the
  next time.
- **Bundle identifiers must be ASCII.** With Japanese or Chinese letters in it, Metal's shader compiler fails while the
  game runs ("could not build module"), because its cache folder is named after the identifier.
- **The program in `Contents/MacOS` needs an ASCII name.** `codesign --deep` crashes (its stack overflows, exit code -10,
  the only message is "replacing existing signature") when it is called `ゲーム`, `é` or `한`: letters that macOS splits
  into a letter and a mark. The split form signs, but then Godot 3.6 crashes at its start. `AppBuilder` calls the program
  `Game` in such cases. The .app itself may have any name.
- **Files from a CD are read-only, and Finder can lock files; a copy keeps both.** Then the app can't be signed again or
  deleted, and the game can't write to such a save. `macapp.clone` and `saves.py` unlock every copy (`paths.unlock`).
- **An exFAT or FAT disk can't hold apps**: no symbolic links. `convert.py` tests for that before the long work.
- **Run `xattr -cr` before `codesign`**, or Finder's notes make it fail with "resource fork, Finder information, or
  similar detritus not allowed".
- **`lipo`, `git`, `clang` and `python3` in `/usr/bin` are stubs** that open an installer when Apple's Command Line Tools
  are missing. Don't call them during a conversion; `macho.py` slices universal programs in Python.
- **A link that leads nowhere blocks `mkdir`.** When saves are moved to another folder, create that folder together with
  the link, or the engine can't save.

## The test start

- **Small programs hold their messages back.** C's `stdout` is only written every 4 KB when it goes to a file or a pipe,
  and SIGTERM throws the rest away: a game that ran well looked as if it had never started. `boot.py` gives the game a
  pseudo-terminal, so every line comes at once (and removes the colour codes that some engines then add).
- **Chromium can't start its sandbox inside ours.** NW.js games get `--no-sandbox` in the test start, and only there.
- **The protection hides the folder a game was started from.** Then `getcwd` fails, and with it NW.js's scripts. The test
  start and the test mode launcher change into the isolated home folder first.
- **An app without Info.plist may still start from the command line.** A script that wrote no plist, because plistlib
  could not be imported, went unnoticed until the app was opened with `open`. Test through LaunchServices too.

## The Mac app (Swift)

The full list is in `docs/app.md`, "Pitfalls". Those that cost the most time:

- **`Process` passes arguments in decomposed Unicode (NFD)**: `ゲ` arrives as two characters. It is the same file for
  macOS but not the same text for Python. `saves.py` compares paths as the disk spells them (`_spot`).
- **No `@State`, `#Preview`, `@Observable`**: they are macros whose plug-in only comes with Xcode, so the app wouldn't
  compile with Apple's Command Line Tools alone.
- **`UserDefaults.standard` ignores `$HOME`.** A test that uses it changes the user's real settings.
- **Read a process's stdout and stderr on threads of their own.** `FileHandle.bytes` makes one wait for the other.

## Texts and translations

- **A placeholder must not swallow the next sentence.** "{} moved there; the old copy is still in {}." also matched the
  sentence before it. `language.py` first tries every sentence by itself and allows more in a placeholder only when that
  gives nothing ("Dr. X is now a Mac app.").

## Python

- **Homebrew's python3 can be broken on this macOS.** 3.15.0 and 3.13.18 fail with `import plistlib`: their `pyexpat`
  wants `XML_SetAllocTrackerActivationThreshold`, which macOS's libexpat doesn't have. `python3.11` and
  `/usr/bin/python3` (3.9) work. Choose a Python by trying the imports, never by its version number (`python.py`).
- **Code must run on Python 3.9**: no `match`, no `X | Y` types at run time, no `zip(strict=)`.
- **`io.BufferedReader(raw)` closes `raw` when it is garbage-collected.** A temporary one closed our download stream.
- **`PYTHONDONTWRITEBYTECODE=1` for everything that runs from inside an app**: a `__pycache__` breaks its signature.

## macOS shell

- `xargs -I` cuts off at 255 bytes; use a helper script. There is no `timeout`: `perl -e 'alarm N; exec @ARGV'`.
  `cat -A` doesn't exist. In zsh an unmatched glob ends the command.
- The sandbox profile needs real paths: `/tmp` and `/var` are links to `/private/...`.

## Game Porter import

- Tests of `engines/unity` that wait for a process (`test_cancel_...`) fail when many test modules run at once and pass
  alone. `test_preflight` has one assertion that is out of date upstream.
- `engines/unity` holds the last **commit** of game-porter. Uncommitted work there (as of 2026-12-26: picture.py,
  picture.c, thread suspension) isn't included. Commit it there, then run `scripts/update_unity.sh`.

## Downloads

- `https://dl.nwjs.io/versions.json` is gone (404); the list is `https://nwjs.io/versions.json`.
- mkxp-z publishes no releases, only CI artifacts that need a GitHub login. We build a tagged version ourselves.
- GitHub redirects release files to signed links that expire. Resolve the link again before each retry.
