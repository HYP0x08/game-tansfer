# The Mac app that comes out

Code: `macapp.py` (bundle, Info.plist, signature), `icons.py`, `macho.py`, `boot.py` (test start), `convert.py` (order of
the steps).

## Order

1. `detect.identify` → backend, `needs` → checklist. Unsupported games stop here, before anything is downloaded.
2. `prepare`: the runtime goes into the cache, `<data folder>/runtimes/<engine>/<version>`.
3. `build` into a hidden folder `.game-transfer-work-<pid>` **in the output folder**: the final step is then a rename on
   the same disk, and a cancelled conversion leaves nothing. What a crash left is removed by a later conversion, after
   an hour: on a disk that two Macs use, the process of the other one can't be seen.
4. Info.plist, icon, `xattr -crs`, `codesign --force --deep --sign -`, `codesign --verify --deep --strict`.
5. Rename to `<Name>.app`, write `<Name>-test-mode/`, protected test start, report.

Nothing that exists is overwritten. Only an earlier report whose app isn't there any more is replaced. Reports are
written under another name first, so a full disk leaves none that is cut off.

Links in the game's folder: a link that is itself something to copy is followed; one inside a copied folder that leads
out of it stops the conversion with a message, because an app with such a link can't be signed. `xattr -crs`, not `-cr`:
the latter follows links and would remove the notes of the user's own files.

## Bundle

- **Name**: the .exe's name, unless it says nothing (`Game.exe`, `RPG_RT.exe`, `nw.exe`); then the title. The title in
  its own script is `CFBundleDisplayName`.
- **Program**: named like the app when that name is plain ASCII, else `Game` (Godot games: `Godot`): `codesign` crashes
  on some letters. In RPG Maker 2000 and 2003 games it is always a script called `start`.
- **Identifier**: `local.gametransfer.<engine>.<title>`, ASCII letters and digits only. A Japanese or Chinese title
  becomes a short hash. Any other character breaks Metal's shader compiler while the game runs: its cache folder is
  named after the identifier.
- **Signature**: ad hoc. Apple Silicon starts no unsigned program. A signature covers the whole bundle, so nothing in
  the app may change afterwards: saves, logs and settings have to go elsewhere. Links that point out of the bundle
  fail `--strict`.
- **Extended attributes** go before signing: the quarantine flag of a download, and Finder's notes, which `codesign`
  rejects ("resource fork, Finder information, or similar detritus not allowed").
- **Icon**: the backend's, else the largest image of the .exe's first icon group. 32×32 icons are enlarged to 256 only.
- **Oldest macOS**: read from the program itself (`LC_BUILD_VERSION`).
- **Copies** are APFS clones (`cp -c`): no time and no extra space when game and app are on the same disk.

An app made on this Mac opens without questions. Sent to another Mac it gets the quarantine flag, and because it isn't
notarized, macOS blocks it the first time (System Settings > Privacy & Security > Open Anyway).

## The protected test start

`boot.py` starts the app once under `sandbox-exec`, with an empty home folder of its own (`HOME`, `CFFIXED_USER_HOME`).
It passes when every marker of the backend's `BootSpec` was seen in the output or logs, nothing matched its failure
patterns, and the game kept running for some seconds. Then the process group is stopped. The output goes through a
pseudo-terminal: into a file or a pipe, small programs would hold it back and lose it.

**What the profile forbids** (`boot.profile_text`; later rules win):

- the internet;
- reading files in the real home, except the app and its test folder;
- writing anywhere but in the test's home folder and macOS's temporary folders: not in the app (that would break its
  signature), not in the test folder itself (a game could change its own protection), not on other disks;
- the folder with the game's real saves, reading too, also where the user moved it to: the link is resolved first;
- opening other apps (`lsopen`): they would run without the protection.

A crash opens no window either. macOS learns of one through ports that programs inherit; `boot.NO_CRASH_WINDOW` gives
them back first, so the crash only ends up in a log (`/Library/Logs/DiagnosticReports`), and our own report says that
the game closed by itself. Tried with programs of the command line; for a game with a window it follows from that.

A game is never test-started without the protection. When macOS refuses the profile (for example inside another
sandbox), the check is "unavailable". Should the real saves change during the test start all the same, another program
did it (the game is being played); the report mentions it.

**Without a window, without sound.** A check never plays a sound: engines get their own switches for that
(`BootSpec.mute_args`, `mute_env`), and the profile of the check also denies macOS's sound services, so nothing can go
wrong. Many engines can start without a window, too (`BootSpec.quiet`):

| Engine | How | What isn't checked then |
|---|---|---|
| RPG Maker XP, VX, VX Ace | SDL's `offscreen` driver; needs nothing from the screen | nothing: the picture is made from memory |
| Godot 4 | `--headless`; needs nothing from the screen | graphics, the picture |
| Godot 3 | no way: a window opens | |
| RPG Maker 2000/2003 | SDL's `dummy` driver; needs nothing from the screen | nothing: the picture is made from memory |
| Unity | game-porter's own test start: a window opens, with sound | |

When a quiet start needs nothing from the screen (`screen=False`), the profile denies the window server as well: macOS
then can't show a window for that process, whatever it does. The other engines are described in their own documents.

**macOS's own window, "Verifying…".** macOS looks through every new program at its first start, and asks Apple about it
over the internet. After about two seconds of that it shows a small window with a progress bar, which can take the
keyboard for a moment. Nothing that we start can prevent it; what helps is to start fewer new programs, and smaller
ones. A converted NW.js game has 400 MB and always takes that long. So its quiet start uses the engine in the cache
(`BootSpec.engine`), which macOS has checked already, with the files of the converted app. The user may see that window
when they open such an app for the first time; that is normal.

`convert --test`: `auto` (the default) tries the quiet start and makes one with a window only when that finds a problem,
or when the engine has no quiet one; `quiet` never shows a window; `window` always does and looks at the first screen;
`off`. `$GAMETRANSFER_TEST` sets it for everything that doesn't say otherwise.

More to know:

- Where the engine can write a picture of its own output (`BootSpec.picture`), a picture with fewer than three colours
  fails. Taking a screenshot instead would need the user's permission for screen recording.
- `sandbox-exec` is marked as deprecated by Apple but works (checked on macOS 26.2).
- Chromium can't start its own sandbox inside another one. NW.js games get `--no-sandbox` **in the test start only**.
- `<Name>-test-mode/Play <Name> in test mode.command` starts the game with the same protection, but with sound and a
  window: there, someone plays it.
- To see what a profile really allows, ask macOS instead of trying it out: `bootstrap_look_up` for a service,
  `sandbox_check` for an operation (`tests/test_pipeline.py`, `ASK`). Neither shows or plays anything.

What a passed test start shows: the engine runs, the game's data loads, the first screen came up. Not tested: gameplay,
controls, saving, later scenes, sound, videos. The report says so, and so should we.
