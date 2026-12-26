# The Mac app that comes out

Code: `macapp.py` (bundle, Info.plist, signature), `icons.py`, `macho.py`, `boot.py` (test start), `convert.py` (order of
the steps).

## Order

1. `detect.identify` → backend, `needs` → checklist. Unsupported games stop here, before anything is downloaded.
2. `prepare`: the runtime goes into the cache, `<data folder>/runtimes/<engine>/<version>`.
3. `build` into a hidden folder `.game-transfer-work-<pid>` **in the output folder**: the final step is then a rename on
   the same disk, and a cancelled conversion leaves nothing. Folders of converters that no longer run are removed.
4. Info.plist, icon, `xattr -cr`, `codesign --force --deep --sign -`, `codesign --verify --deep --strict`.
5. Rename to `<Name>.app`, write `<Name>-test-mode/`, protected test start, report.

Nothing that exists is overwritten. Only the reports of an earlier try that made no app are replaced.

## Bundle

- **Name**: the .exe's name, unless it says nothing (`Game.exe`, `RPG_RT.exe`, `nw.exe`); then the title. The title in
  its own script is `CFBundleDisplayName`.
- **Program**: named like the app when that name is plain ASCII, else `Game`: `codesign` crashes on some letters.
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

`boot.py` starts the app once under `sandbox-exec`: no internet, no reading of files in the real home except the app and
its test folder, no writing there except in the test folder, no access to the game's real saves, and an empty home folder
(`HOME`, `CFFIXED_USER_HOME`). It passes when every marker of the backend's `BootSpec` was seen in the output or logs,
nothing matched its failure patterns, and the game kept running for some seconds. Then the process group is stopped.
The output goes through a pseudo-terminal: into a file or a pipe, small programs would hold it back and lose it.

- A game is never test-started without the protection. When macOS refuses the profile (for example inside another
  sandbox), the check is "unavailable".
- Where the engine can write a picture of its own output (`BootSpec.picture`), a picture with fewer than three colours
  fails. Taking a screenshot instead would need the user's permission for screen recording.
- `sandbox-exec` is marked as deprecated by Apple but works (checked on macOS 26.2).
- Chromium can't start its own sandbox inside another one. NW.js games get `--no-sandbox` **in the test start only**.
- `<Name>-test-mode/Play <Name> in test mode.command` starts the game with the same protection.

What a passed test start shows: the engine runs, the game's data loads, the first screen came up. Not tested: gameplay,
controls, saving, later scenes, sound, videos. The report says so, and so should we.
