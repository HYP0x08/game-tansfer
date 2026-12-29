# RPG Maker MV and MZ, and other NW.js games

Code: `converter/gametransfer/engines/rpgmaker_mv.py` (the backend), `rpgmaker_mv_page.js` and `rpgmaker_mv_files.js`
(two scripts that are put next to the game), `converter/tests/test_rpgmaker_mv.py`. Everything below was seen on an
Apple M4 with macOS 26.2 on 2026-12-26; "What was proven, and how" says on which sample.

**Status: experimental.** One real MV project and one real MZ project were converted and started, and a script played the
MZ one: it saved, quit and loaded. Nobody has played one by hand. What is missing is under "To call it supported".

## The idea

An MV or MZ game is a web page: scripts, JSON data, pictures and sound, shown by **NW.js** (Chromium with Node.js). The
Windows folder is that page plus the Windows build of NW.js, whose files lie loose beside it. A conversion is

1. a clone of the official `nwjs.app` for Apple Silicon, without its duties as a web browser;
2. the game's own files, unchanged, in `Contents/Resources/app.nw/`;
3. a new `package.json` and two small scripts of ours, which run before the game's.

Nothing in the game's code is edited. Encrypted pictures and sounds stay encrypted: the engine opens them itself.

## What a game looks like

| | MV | MZ | other NW.js games |
|---|---|---|---|
| Page | `www/index.html` | `index.html` beside `Game.exe` | `main` in `package.json` |
| Sure sign | `js/rpg_core.js` | `js/rmmz_core.js` | `package.json` with a page, and `nw.dll`, `nw.pak`, ... |
| Version | `Utils.RPGMAKER_VERSION` in that file | the same | |
| Title | `gameTitle` in `data/System.json` | the same | `window.title` |
| Saves | `www/save/file1.rpgsave`, `global`, `config`; old versions: `save/` beside `www` | `save/file1.rmmzsave`, ... | anything, often `localStorage` |
| Save format | JSON, `LZString.compressToBase64` | JSON, `pako.deflate` as text | |
| Encrypted | `.rpgmvp`, `.rpgmvo`, `.rpgmvm` | `.png_`, `.ogg_` | |

- **Encryption** (`hasEncryptedImages`/`hasEncryptedAudio` in `System.json`): 16 bytes `RPGMV` 00 00 00 00 03 01 00 00
  00 00 00, then the file with its first 16 bytes XORed with `encryptionKey`. Only a note for us, there is nothing to
  do.
- **Garbled file names** (a .zip from Windows): the names are in `data/*.json` and in the settings of plugins, where
  texts with quotes are inside texts with quotes (`_texts`). They are put right in the copy:
  [file-names.md](file-names.md).
- A copy deployed for web browsers has only the page, with `package.json` inside `www/`. It is converted like the
  others.
- A `package.json` that people edited may have a byte order mark, comments or a comma too many. `_json` accepts all.
- Another page or a script may come first (`main`: a launcher beside `www`, for example). It is still started first, but
  the engine, title and saves are those of the folder with RPG Maker's scripts (`facts["web"]`).
- The start page may have options (`index.html?test`). They are kept.
- The user may choose `Game.exe`, the game's folder, or `www`. All lead to the same game (`_roots`).
- **Other programs in the folder** (a launcher, one for the settings): the app gets its name and icon from NW.js's own
  program (`_program`). That one uses `nw_elf.dll` (NW.js 0.13 on) or `ffmpegsumo.dll` (before), whatever it is called.
  When another one was chosen, the game is still the one whose files lie around it.
- **Not ours**: Electron (`resources/app.asar`), plain web pages, a page that lies outside the game's folder.
- **Impossible**: `evalNWBin`. That is program code compiled for one exact NW.js on one processor. All scripts in `js/`
  are searched for it (`_compiled`): in the page, the engine or `main.js` it is a problem, in a plugin that is switched
  on only a warning. The engine never loads a plugin that `js/plugins.js` doesn't list; when that list can't be read, all
  plugins count. What today's NW.js does with such a file wasn't tried.

**Packed or incomplete.** `inspect` returns these games with a problem that says what to do:

| What is there | What the user is told |
|---|---|
| `package.nw` as a file (a .zip file with another name) | rename it to `package.zip`, open it in Finder, choose the folder `package` that comes out |
| the same .zip file behind the program (`copy /b nw.exe+package.nw Game.exe`) | a line for the Terminal app that takes the files out (`_unpacking`, next table). `ditto` can't read such a program, so Finder may not either (not tried) |
| `main` in `package.json` names a page that isn't there (often all of `www` is missing) | the name of that file; copy the whole game again |
| a `<script>` of the page, or `js/main.js`, wants a script of the engine and that is missing | the same. `js/main.js` itself counts only in RPG Maker's games (`data/System.json`, or the name `rmmz-game`): others have a file of that name, too. A page with `<base>` isn't checked. |

No single program of the Mac unpacks every package behind a program. Tried with made-up ones on macOS 26.2:

| The names in the package | `/usr/bin/unzip` | `/usr/bin/tar` | Python's `zipfile` |
|---|---|---|---|
| only ASCII | right, with a warning and exit code 1 | right | right |
| UTF-8, and the package says that it comes from a Mac, Linux or NTFS | right, with that warning | right | right when marked as UTF-8, otherwise garbled |
| UTF-8, and it says that it comes from DOS, as those of many Windows programs do (GitHub's archives, too) | **stops at the first such name** (exit code 50, "disk full?"), also when marked as UTF-8 | right | the same |
| the code page of a country (GBK, Shift-JIS) | **stops there, too** | leaves these files out | garbled |
| folders with backslashes | right | right | **one file with the whole path as its name** |

So the line uses `tar`, and Python only for names in the code page of a country: `filenames.py` puts right what comes out.
Of 23 kinds of made-up packages this unpacks 21. The other two have such names together with backslashes: none of the
three programs reads those, and the user is then told that the game's files aren't in their folders.

**NW.js's files may also lie beside or above another game**, as its launcher. So these problems are only named when no
other backend knows the folder and none below it has a game (`_around_the_game`). NW.js alone isn't a game: the text for
that is in `detect.SIGNS`.

An unpacked `package.nw` may have any name and can be chosen itself: its program and NW.js's files are then around it
(`_nwjs_folder`). When there are two such folders, the user has to choose. We don't unpack by ourselves yet.

What is copied: everything but the Windows files of NW.js (`_is_nwjs_file`, only when that runtime lies in the game's
folder; a game's own files in `locales/` and its own `credits.html` are kept), saves, `package.json`, and leftovers like
`.DS_Store` and `.git`.

## The engine

NW.js **0.123.0**, `osx-arm64`: Chromium 160.0.8195.45, Node.js 26.12.1, needs macOS 13.

- `https://dl.nwjs.io/v0.123.0/nwjs-v0.123.0-osx-arm64.zip`, 184,800,586 bytes, SHA-256
  `ef8cd1a198f3278bb51ed849b18cfdb494cdbf6dbce4976706eee66c5874128e` (as in `SHASUMS256.txt` in the same folder).
- All versions: `https://nwjs.io/versions.json`. `osx-arm64` exists from 0.77.0 on. The NW.js in MV and MZ games is much
  older, so they always get a newer browser than they were made for.
- It is the "normal" build, without developer tools ("SDK").
- An app has 440 MB, of which the engine is nearly all. As APFS clones, several apps share that space.

`prepare()` puts it into the cache and changes it there, once:

- The browser's duties go out of Info.plist (`BROWSER_KEYS`). With them every converted game would offer to open web
  pages, PDFs and pictures. `AppBuilder.info` can only add entries.
- macOS's mark for downloads is removed, because this copy is started itself (`play`, the quiet test start).
- `quiet.app` is made beside it, for test starts [without a window](#without-a-window). An older cache gets it, too.

Everything is made in a folder with a name of its own and renamed at the end. So two conversions at the same time never
see half a program, and don't delete each other's download.

**To change the version**: `VERSION`, `SHA256`, `SIZE`, `MACOS`; compare the file list of the Windows zip with
`RUNTIME_FILES`; then run the tests with the real engine (they are skipped otherwise):

```sh
GAMETRANSFER_TEST_RUNTIMES=$PWD/tools/runtimes /usr/bin/python3 converter/tests/run.py rpgmaker_mv
```

That test shows no window. But read again how the new version's headless mode hides its windows
([below](#without-a-window)), and expect macOS's window "Verifying…" once, for the new program.

### package.json

| Entry | Why |
|---|---|
| `name` | `Game Transfer/Profiles/<title>`, named like the save folder. NW.js takes it as the folder for browser data below `~/Library/Application Support` (and `Caches`), and as the key for "only one at a time": a second start hands over to the running game and ends. MZ games are all called `rmmz-game` and would share both. |
| `inject_js_start` | our `page.js`, before any script of the game, in every window. When the game has a script of its own here, `page.js` runs that at its end. |
| `window` | the game's own; the title from `System.json`; 816×624 when there is no size; no icon whose file is missing |
| `chromium-args` | the switches below. Of the game's own only `KEPT_SWITCHES` stay: the others tune old Windows graphics, or name folders. |
| `game-transfer` | for our scripts: save folder, page, engine, the game's own start script, the text for "the saves can't be reached" |

| Switch | Why |
|---|---|
| `--autoplay-policy=no-user-gesture-required` | title music without a click |
| `--use-mock-keychain` | all NW.js apps share one keychain item ("NWJS Safe Storage"), and macOS asks when another app wants it. A precaution: the question was never seen here. |
| `--disable-background-networking`, `--disable-component-update`, `--disable-features=...` | By itself Chromium asks dns.google, chrome.cloudflare-dns.com, www.google.com and update.googleapis.com. With all of these: no host at all (`--log-net-log`). |

`--no-sandbox` is for the test start only: Chromium can't start its sandbox inside `sandbox-exec`.

## Saves

They go to `~/Library/Application Support/Game Transfer/Saves/<title>/`, or wherever the link there leads
([saves.md](saves.md), which also says what becomes of the title's version number). The file names stay, so saves can be
carried to and from Windows. Two layers do it:

1. **`page.js`** wraps `StorageManager.localFileDirectoryPath` (MV) and `fileDirectoryPath` (MZ) as soon as the script
   that makes them has run, and again after each later script, because plugins replace them. A folder that a plugin puts
   below the game's own (`save/player2/`) stays, inside the save folder.
2. **`files.js`** changes the paths in Node's `fs`, for plugins that write by themselves: sync, callback, `fs.promises`,
   streams, URLs, Buffers, backslashes, any upper and lower case, `が` as one or two characters.

| What the game asks for | Where it goes |
|---|---|
| `www/save/...`, `save/...` | the save folder |
| anything else inside the game's folder | `<save folder>/Other files/<same path>`. Reading looks there first, then in the game. A shipped file is copied there before it is changed; "deleted" files stay in the game. |
| `/save/...`, `/www/data/...`: a first folder that this Mac doesn't have | as if it were inside the game's folder. Old MV versions make such paths of the page's address, and so do plugins of that time. |
| `%APPDATA%`, `%LOCALAPPDATA%`, `%PROGRAMDATA%` | the save folder |
| `%USERPROFILE%`; `%TEMP%`, `%TMP%` | the home folder; macOS's folder for temporary files |
| any other path | unchanged, but backslashes separate folders everywhere: `%APPDATA%\Studio\1.dat` |

- The app is signed, so this is not a nicety: one changed file and the app is damaged.
- **RPG Maker's browser data** (window place, `localStorage`) is in `Game Transfer/Profiles/<title>`, not with the
  saves.
- **Other NW.js games** may have all their progress in `localStorage` or IndexedDB. Their browser data is therefore in
  the save folder (`Browser data`), and moves with it.
- **Saves that came with the game** are copied in when the save folder has none.
  - **They come from one folder.** MV saves in `www/save`. Its first versions made the path of the page's address and
    save in `save`, beside `www`, and so do newer ones that were packed into one program. `www/save` then often has
    what the author's own tests left. The load screen shows only the slots that `global.rpgsave` lists, so a mixture of
    both hides the player's saves. When `localFileDirectoryPath` in `js/rpg_managers.js` asks for `location.pathname`,
    only `save` counts, also when it is empty; otherwise the folder that was saved last. `SaveSpec.note` says which one
    wasn't taken, and that it can be imported.
  - Files that aren't the engine's own (`ENGINE_SAVE`), such as those of plugins, come from both folders.
  - Only files, no subfolders, which some plugins make for several players. The note names those that have files
    (five at most, and how many more there are).
- **The folder can't be reached** (a disk that isn't connected): the game says so when it starts, and can be played
  without saving. It never makes an empty folder in the place of the link.

**Playing without converting** (`run`): a temporary folder with links to the game's files and our own `package.json`.
Same save folder, nothing copied (only when file names have to be put right are the files cloned). Node resolves links,
so a plugin that uses its own folder (`__dirname`) ends up in the real game; `files.js` therefore knows that folder too
(`original`).

Old games came with Node.js 1 to 9, and newer versions have become stricter. `files.js` lets two habits of that time
work: writing, renaming or deleting without a callback, and writing a number or a list as if it were text.

Not covered:

- Files written by a `main` that is a script, before it opens the first window; Node in worker threads; other programs
  that a game starts. RPG Maker does none of these.
- **Files that the page loads by their address** after a plugin has written them, such as a picture for each save slot
  (`save/slot1.png` as `src`). Node's `fs` finds them in the save folder, the page looks in the app, and RPG Maker stops
  with "Loading Error". No plugin that does this is known.
- **Folders that a plugin works out from the save folder** (`StorageManager.localFileDirectoryPath() + "../data"`): the
  answer is the real save folder, and the game isn't beside it.
- **A file of the game that the game itself has changed** stays the changed one in the game's next version, too.
- Other things that Node.js has dropped since then, such as `crypto.createCipher`.

## Speed

Old MV versions and some plugins make **one step per screen refresh** and expect 60. On a 120 Hz display they would run
at double speed. A version number doesn't tell, because plugins change it, so `page.js` counts the steps
(`Input.update` and `TouchInput.update` run once in each; a plugin may have replaced one of them, so the larger number
counts). More than 66 in a second, twice in a row: from then on `requestAnimationFrame` answers 60 times a
second. Games that go by the clock (MV 1.6.1; MZ 1.0.0 and 1.8.0, read in their code) are left alone. The refreshes are
limited and not the steps, so a plugin that fast-forwards isn't slowed down more than on a 60 Hz display.

## The test start

With `GAME_TRANSFER_TEST` (only `boot.py` sets it: `1`, or `quiet` for a start without a window) `page.js` writes to
stdout:

```
[game-transfer] page /www/index.html
[game-transfer] scene Scene_Title                     any scene after Scene_Boot: passed (other NW.js games: the page)
[game-transfer] error Loading Error Failed to load: ...    the engine's own error box: failed
[game-transfer] script error ...                      only a note, games live with some of these
[game-transfer] message: ...                          without a window: the text of an alert(), confirm() or prompt()
[game-transfer] picture of 132682 bytes               the largest of one picture per second
```

In a normal start it writes nothing and takes no picture. The script runs in every window: in RPG Maker's games only the
one with the engine is pictured, in others the picture with the most in it is kept. These messages of Chromium are
harmless: `dock_plist is not an NSDictionary`, `SetApplicationIsDaemon`, `Cannot open '.../app.nw'` (in `run` and
without a window), `Buffer() is deprecated`.

### Without a window

The start that is tried first (`_quiet`) uses **Chromium's headless mode**: the same engine and the same files of the
converted app. The game notices next to nothing: its page is visible and has the focus (MZ stands still without it), the
clock makes 60 steps a second, videos play to their end. Only `navigator.userAgent` says "HeadlessChrome" (read in the
source). Pictures of the page come out, so the check of the first screen works as well.

| What | Why |
|---|---|
| `--headless` | NW.js makes its windows, but they never get on the screen: Chromium replaces the functions of `NSWindow` that would bring them there, and only pretends that they are visible, in front or full screen (`native_widget_mac_nswindow_headless.mm`). They are windows for macOS all the same, so NW.js needs the window server, and `screen` stays True: the profile doesn't protect against a window here, Chromium does. |
| `quiet.app` in the cache is started, with the converted app's `app.nw` as argument | no icon in the Dock, and nothing new for macOS to check: see below |
| `--user-data-dir=...` | the folder that NW.js takes by itself. Without the switch the headless mode asks for the game's name before `package.json` was read, and crashes. |
| `--screen-info={1920x1080}` | the game would see a screen of 800×600 |
| `--mute-audio`, `--disable-audio-output` | no sound device is opened. The clock of an `AudioContext` runs all the same. |
| `keepQuiet()` in `page.js` | what the headless mode leaves open does nothing: Dock entry, kiosk mode, icons in the menu bar (`nw.Tray`), global keys, notifications. `alert`, `confirm` and `prompt` answer at once: nobody could click them away. |

**Games without a quiet start**: `kiosk` or `show_in_taskbar: false` in `package.json`, or a script as `main`. NW.js
does what they ask for before `page.js` runs. The `package.json` that RPG Maker writes has none of these.

**What it doesn't prove.** The app's own copy of NW.js isn't started, only its signature is checked
(`codesign --verify --deep --strict`). Its files come from the same cache, but the app has another Info.plist, another
name and a new signature, and macOS checks it when the user opens it for the first time. Nor does it show the window
itself: its size and place, full screen, the menu. For all that the app has to be opened, which shows a window. A
failure isn't final either: `--test auto` then starts the app itself, with a window.

**No icon in the Dock.** macOS decides that by the Info.plist of the .app whose path is started, before the program
runs. The headless mode makes NW.js a program in the background, but only 28 ms after its start, and `nwjs.app` had its
icon in the Dock for half a second. `quiet.app` has the same Info.plist plus `LSBackgroundOnly`, and in place of the
program **a link** to that of `nwjs.app`. NW.js follows the link to its other files; therefore a test start may read the
whole folder of the two (`boot.ENGINE`).

**A link and not a copy, and not the converted app**, because macOS checks every new program at its first start: it asks
Apple about it and looks through its files. When that takes more than two seconds, it opens a window at the end
("Verifying…") and closes it 10 to 50 ms later. In that time the window has the keyboard. Counted in macOS's log over
four hours of our tests, with 76 of these windows (47 of them could be matched to a check):

| The check took | Checks | With a window |
|---|---|---|
| less than 1.95 s | 2926 | 0 |
| 1.95 to 2.05 s | 5 | 3 |
| 2.05 to 2.5 s | 19 | 15 |
| 2.5 to 3 s | 11 | 8 |
| more than 3 s | 44 | 21 |

A program with NW.js has 400 MB; its check takes 1.8 to 4.8 s, and 23 of 32 showed the window. A valid signature doesn't
help. But macOS remembers what it has checked: `nwjs.app` in the cache was checked at its first start and never again in
more than ten later ones, neither through the link. Every copy, also an APFS clone, is a new program. So on a Mac this
happens once for the cache, and once for each converted app when its user opens it.

**To see whether something was shown**, without a look at the screen (then others would have seen it, too):

```sh
/usr/bin/log show --last 10m --style compact --predicate '(process == "Dock" AND eventMessage CONTAINS "Inserting tile")
  OR (process == "launchservicesd" AND (eventMessage CONTAINS "CHECKIN" OR eventMessage CONTAINS "SETFRONT"))
  OR (process == "syspolicyd" AND eventMessage CONTAINS "GK performScan")
  OR (process == "CoreServicesUIAgent" AND eventMessage CONTAINS "ProgressForInfo")'
```

An icon in the Dock; a program that became an app; one that came to the front; a check of a new program; the window
"Verifying…". `CGWindowListCopyWindowInfo` (on-screen windows only) tells the same for windows while a program runs.

## Media and add-ons

| Plays (tried) | Doesn't |
|---|---|
| WebM with VP8, VP9, AV1 and Vorbis or Opus; Ogg, MP3, FLAC, WAV; MP4 with H.264 that is silent or has MP3 sound | **AAC**: `.m4a`, and nearly every `.mp4` |

RPG Maker uses `.webm` and `.ogg` by itself on computers. MP4 files without such a copy beside them are named in the
checklist. Also named, never blocking: `.node`, `.dll` and `.exe` files of plugins, and Steam (Greenworks). Nothing is
put in their place: what a plugin does without its file is up to the plugin.

## Pitfalls

- **MZ refuses to start below `/private/var`** ("Please move the Game.app to a different folder."). Its check is meant
  for apps that macOS runs from a random place, but temporary folders are there too, so `run` failed. Our saves don't
  depend on the app's place: `Main.prototype.isPathRandomized` answers false.
- **`canPlayType("audio/mp4")` says yes, and then AAC fails** with `DECODER_ERROR_NOT_SUPPORTED`. Only playing tells.
- **`node-main` changes `process.mainModule`**, from which both engines make the save folder. `inject_js_start` doesn't.
- **`HOME` alone doesn't isolate a test.** NW.js asks the system for the home folder: set `CFFIXED_USER_HOME` as well.
  Without it the browser data of test games landed in the real Library.
- **An app that is started with another home leaves an empty `<identifier>.plist` in the real `~/Library/Preferences`**,
  with `open` and also when its program is started directly (a system service writes the file). The protected test start
  prevents it, and so does the test-mode launcher, as long as `$HOME` is the real one. In a test that changes `HOME`,
  the launcher guards the wrong folder and the file appears. Delete it by hand after such tests.
- **The first picture may be black**: the title fades in. One picture per second, the largest PNG is kept.
- **`"position": "center"` makes the page 32 points too high** (816×656). MZ corrects its window itself in `Scene_Boot`.
- **MV calls the Mac's menu "Game"** unless there is a menu already; other games would say "nwjs". `page.js` makes one
  with the title.
- **`dl.nwjs.io` answers with a redirect** to another host. Follow it, the checksum decides.
- **`LSUIElement` in Info.plist breaks NW.js**: it takes itself for one of its helper programs then (read in the source,
  not tried). `LSBackgroundOnly` keeps it out of the Dock and works.
- **The profile can't keep NW.js out of the Dock.** Without `com.apple.coreservices.launchservicesd` it ends at once.
- **`が` is one character or two** in a file's name, depending on the disk or archive it came from. APFS finds the file
  either way, but texts differ: `files.js` compares paths in one form (NFC).

## What was proven, and how

There was no RPG Maker game on this Mac.

**A project by someone else**: `MikanHako1024/RpgMaker-is-you` from GitHub (MIT, MV 1.6.1, with plugins), laid out like
a deployed Windows game. The Mac app's live test (`app/`) converted it: the test start passed, and the picture shows the
first map with its Chinese message window. It also ran without converting for 10 seconds, and its two saves were moved
to another folder and back. Nobody played it.

**An MZ project by someone else**: `unacro/rpgmaker-mz-demo` from GitHub (MZ 1.8.0), on 2026-12-27, all of it without a
window and without sound. `convert --test quiet`: the test start passed, and the picture shows the game's first screen. So
MZ's own engine runs. Then a script of ours pressed the keys and looked into the engine after each step: new game,
walking, menu, save, quit; start again, load, save over it, load once more. Place, gold, steps, volume and a text with
Chinese and Japanese letters came back the same. The save files were in the save folder, and the app's signature was
valid afterwards.

The other samples were made for these tests, with code, pictures and sounds of our own:

**MV sample**: the real engine, from the MIT-licensed core script (`github.com/rpgtkoolmv/corescript`, "community-1.3b",
which calls itself 1.6.1), with a small game around it: title with music, two maps, message, battle, menu, 22 ways to
use a file. Laid out like a deployed Windows game, encrypted and not. Converted, then opened through LaunchServices
(`open`) and played by a plugin of ours with artificial key presses:

- title, sound without a click (level measured), walking, message, battle, menu, videos;
- save on the save screen, quit, start again, load; the same through a link to another folder;
- all 22 ways to use a file are redirected; app unchanged, signature valid; plugins that replace the folder; F5
  (reload);
- played without converting: the game's folder is the same byte for byte, and the saves are shared;
- 165 Hz display: 60 steps a second; a one-step-per-refresh version is limited to 60;
- titles and folders with Japanese letters, quotes, `%`, `#`, `&`; read-only and quarantined files; second start;
- broken games (missing picture, missing plugin, syntax error): the test start fails and has the engine's message.

**MZ stand-in**: MZ's core isn't freely licensed. This is a page of our own with MZ's layout, file names and function
names. It proves: recognised, starts (also below `/private/var`), window size, saves with MZ's backup and rename, test
start, and that what MZ 1.8.0's code asks of a browser works in the app, tried one by one: streamed `fetch`,
WebAssembly, `FontFace`, IndexedDB, pictures and videos from Blobs, workers, WebGL, `new Function`.

**Other NW.js games**: a sample of our own: `localStorage`, IndexedDB and files survive a restart and a move of the
saves.

**Test starts without a window** (`convert --test quiet`), of samples of our own. A second program asked macOS about
every 6 ms (0.13 s at the longest) for windows on the screen, the app in front, icons in the Dock and sound, and macOS's
log was read afterwards. Nothing was shown, nothing was played, and macOS checked no program anew:

- the MV sample: passed; the picture is its complete title screen;
- the MV sample without its title picture: failed, with the engine's message ("Loading Error Failed to load: ...");
- a page that goes on only while it has the focus, as MZ does: passed, 60 steps a second, a video plays to its end. It
  then called everything that could be noticed: show, focus, attention, full screen, maximize, kiosk mode, Dock entry,
  menu bar icon, notification, global key, message boxes, second windows;
- the other NW.js game: passed; its data is written, a video plays to its end;
- the test with the real engine (`RealEngineTests`), whose game has a start script and an icon that doesn't exist;
- a page beside `www` that leads to the one in it, in MV's layout: passed, and the save was in the save folder.

**Only recognised, not started**: `ShrLeeKNsword/strange_sea_before` (MZ 1.0.0, encrypted) from GitHub. Of all three
projects only `package.json` and the saves would be left out. Their licenses may not cover RPG Maker's own files.

**Not tested**: opening `package.zip` in Finder (`ditto` did it in the test); a script as `main`; old plugins of real
games (their habits were imitated); a real game played by a person; an encrypted MZ game; MZ with a window and with sound;
MV before 1.6.1 (its save path and speed were only imitated); full screen; gamepads; a real keyboard; Steam games; an
app sent to another Mac; macOS versions before 26.

### The MV sample, to make it again

It isn't in the repository, and its scripts were throwaway tools.

- **Engine**: each list of the core script (`rpg_core.json`, `rpg_managers.json`, ...) names the parts of one
  `www/js/rpg_*.js`, to be joined in that order. `js/main.js`, `js/libs/`, `template/index.html` and
  `template/fonts/gamefont.css` are copied; that .css wants a font named `fonts/mplus-1m-regular.ttf`, any one will do.
- **Data**: `System`, `MapInfos`, `Map001` and all the lists (`Actors` to `Tilesets`), one or two entries in each and
  `null` as the first; pictures and sounds from a script.
- **Player**: a plugin in `js/plugins.js` that gets its steps from an environment variable. It waits for the scene
  (`SceneManager._scene`), walks with `Input._currentState.right = true`, sends `KeyboardEvent`s, writes what it sees to
  `process.stdout`, and ends with `SceneManager.exit()`.
- **Windows side**: `package.json` and small files with the names of NW.js's own beside `www/`.
- **A start like in Finder, but with an own home and with the output in a file.** It shows a window and plays sound:
  only when the user has said yes to it.

```sh
: > /tmp/log; open -n -g --env HOME=$H --env CFFIXED_USER_HOME=$H --env MY_STEPS=... --stdout /tmp/log --stderr /tmp/log "<app>"
```

## To call it supported

1. `./game-transfer convert --test quiet <game> output`: the test start and the picture have to pass.
2. The user, or with the user's yes (it shows a window and plays sound): open the app in Finder. Title music, a map, a
   battle, a video; save, quit, load. Full screen (F4) and a gamepad.
3. The same for `./game-transfer play <game>`: it finds the same saves.
4. Add the engine to `PLAYED` in `rpgmaker_mv.py` and to the table in README.md. MV and MZ separately.
