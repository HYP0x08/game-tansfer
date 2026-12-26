# RPG Maker MV and MZ, and other NW.js games

Code: `converter/gametransfer/engines/rpgmaker_mv.py` (the backend), `rpgmaker_mv_page.js` and `rpgmaker_mv_files.js`
(two scripts that are put next to the game), `converter/tests/test_rpgmaker_mv.py`. Everything below was seen on an
Apple M4 with macOS 26.2 on 2026-12-26; "What was proven, and how" says on which sample.

**Status: experimental.** One real MV project was converted and started, no MZ game yet, and nobody has played one. What
is missing is under "To call it supported".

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
| Saves | `www/save/file1.rpgsave`, `global`, `config` | `save/file1.rmmzsave`, ... | anything, often `localStorage` |
| Save format | JSON, `LZString.compressToBase64` | JSON, `pako.deflate` as text | |
| Encrypted | `.rpgmvp`, `.rpgmvo`, `.rpgmvm` | `.png_`, `.ogg_` | |

- **Encryption** (`hasEncryptedImages`/`hasEncryptedAudio` in `System.json`): 16 bytes `RPGMV` 00 00 00 00 03 01 00 00
  00 00 00, then the file with its first 16 bytes XORed with `encryptionKey`. Only a note for us, there is nothing to
  do.
- A copy deployed for web browsers has only the page, with `package.json` inside `www/`. It is converted like the
  others.
- A `package.json` that people edited may have a byte order mark or a comma too many. `_json` accepts both.
- The start page may have options (`index.html?test`). They are kept.
- The user may choose `Game.exe`, the game's folder, or `www`. All lead to the same game (`_roots`).
- **Not ours**: Electron (`resources/app.asar`), plain web pages, a page that lies outside the game's folder.
- **Impossible**: `evalNWBin`. That is program code compiled for one exact NW.js on one processor.

What is copied: everything but the Windows files of NW.js (`RUNTIME_FILES`, `RUNTIME_TYPES`, only when that runtime lies
in the game's folder), saves, `package.json`, and leftovers like `.DS_Store` and `.git`.

## The engine

NW.js **0.123.0**, `osx-arm64`: Chromium 160.0.8195.45, Node.js 26.12.1, needs macOS 13.

- `https://dl.nwjs.io/v0.123.0/nwjs-v0.123.0-osx-arm64.zip`, 184,800,586 bytes, SHA-256
  `ef8cd1a198f3278bb51ed849b18cfdb494cdbf6dbce4976706eee66c5874128e` (as in `SHASUMS256.txt` in the same folder).
- All versions: `https://nwjs.io/versions.json`. `osx-arm64` exists from 0.77.0 on. The NW.js in MV and MZ games is much
  older, so they always get a newer browser than they were made for.
- It is the "normal" build, without developer tools ("SDK").
- An app has 440 MB, of which the engine is nearly all. As APFS clones, several apps share that space.

`prepare()` takes the browser's duties out of Info.plist (`BROWSER_KEYS`). With them every converted game would offer to
open web pages, PDFs and pictures. `AppBuilder.info` can only add entries, so it happens once, in the cache.

**To change the version**: `VERSION`, `SHA256`, `SIZE`, `MACOS`; compare the file list of the Windows zip with
`RUNTIME_FILES`; then run the tests with the real engine (they are skipped otherwise):

```sh
GAMETRANSFER_TEST_RUNTIMES=$PWD/tools/runtimes /usr/bin/python3 converter/tests/run.py rpgmaker_mv
```

### package.json

| Entry | Why |
|---|---|
| `name` | `Game Transfer/Profiles/<app>`. NW.js takes it as the folder for browser data below `~/Library/Application Support` (and `Caches`), and as the key for "only one at a time": a second start hands over to the running game and ends. MZ games are all called `rmmz-game` and would share both. |
| `inject_js_start` | our `page.js`, before any script of the game, in every window |
| `window` | the game's own; the title from `System.json`; 816×624 when there is no size |
| `chromium-args` | the switches below. Of the game's own only `KEPT_SWITCHES` stay: the others tune old Windows graphics, or name folders. |
| `game-transfer` | for our scripts: save folder, page, engine, the text for "the saves can't be reached" |

| Switch | Why |
|---|---|
| `--autoplay-policy=no-user-gesture-required` | title music without a click |
| `--use-mock-keychain` | all NW.js apps share one keychain item ("NWJS Safe Storage"), and macOS asks when another app wants it. A precaution: the question was never seen here. |
| `--disable-background-networking`, `--disable-component-update`, `--disable-features=...` | By itself Chromium asks dns.google, chrome.cloudflare-dns.com, www.google.com and update.googleapis.com. With all of these: no host at all (`--log-net-log`). |

`--no-sandbox` is for the test start only: Chromium can't start its sandbox inside `sandbox-exec`.

## Saves

They go to `~/Library/Application Support/Game Transfer/Saves/<app name>/`, or wherever the link there leads
([saves.md](saves.md)). The file names stay, so saves can be carried to and from Windows. Two layers do it:

1. **`page.js`** wraps `StorageManager.localFileDirectoryPath` (MV) and `fileDirectoryPath` (MZ) as soon as the script
   that makes them has run, and again after each later script, because plugins replace them. A folder that a plugin puts
   below the game's own (`save/player2/`) stays, inside the save folder.
2. **`files.js`** changes the paths in Node's `fs`, for plugins that write by themselves: sync, callback, `fs.promises`,
   streams, URLs, Buffers, backslashes, any upper and lower case, `が` as one or two characters.

| What the game asks for | Where it goes |
|---|---|
| `www/save/...`, `save/...`, `/save/...` (old MV versions) | the save folder |
| anything else inside the game's folder | `<save folder>/Other files/<same path>`. Reading looks there first, then in the game. A shipped file is copied there before it is changed; "deleted" files stay in the game. |
| `%APPDATA%`, `%LOCALAPPDATA%` | the save folder |
| any other path | unchanged |

- The app is signed, so this is not a nicety: one changed file and the app is damaged.
- **RPG Maker's browser data** (window place, `localStorage`) is in `Game Transfer/Profiles/<app>`, not with the saves.
- **Other NW.js games** may have all their progress in `localStorage` or IndexedDB. Their browser data is therefore in
  the save folder (`Browser data`), and moves with it.
- **Saves that came with the game** are copied in when the save folder has none. Only files, no subfolders.
- **The folder can't be reached** (a disk that isn't connected): the game says so when it starts, and can be played
  without saving. It never makes an empty folder in the place of the link.

**Playing without converting** (`run`): a temporary folder with links to the game's files and our own `package.json`.
Same save folder, nothing copied. Node resolves links, so a plugin that uses its own folder (`__dirname`) ends up in the
real game; `files.js` therefore knows that folder too (`original`).

Not covered: files written by a `main` that is a script, before it opens the first window; Node in worker threads; other
programs that a game starts. RPG Maker does none of these.

## Speed

Old MV versions and some plugins make **one step per screen refresh** and expect 60. On a 120 Hz display they would run
at double speed. A version number doesn't tell, because plugins change it, so `page.js` counts the steps (`Input.update`
runs once in each). More than 66 in a second, twice in a row: from then on `requestAnimationFrame` answers 60 times a
second. Games that go by the clock (MV 1.6.1; MZ 1.0.0 and 1.8.0, read in their code) are left alone. The refreshes are
limited and not the steps, so a plugin that fast-forwards isn't slowed down more than on a 60 Hz display.

## The test start

With `GAME_TRANSFER_TEST=1` (only `boot.py` sets it) `page.js` writes to stdout:

```
[game-transfer] page /www/index.html
[game-transfer] scene Scene_Title                     any scene after Scene_Boot: passed (other NW.js games: the page)
[game-transfer] error Loading Error Failed to load: ...    the engine's own error box: failed
[game-transfer] script error ...                      only a note, games live with some of these
[game-transfer] picture of 132682 bytes               the largest of one picture per second
```

In a normal start it writes nothing and takes no picture. These messages of Chromium are harmless:
`dock_plist is not an NSDictionary`, `SetApplicationIsDaemon`, `Cannot open '.../app.nw'` (only in `run`),
`Buffer() is deprecated`.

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
- **`が` is one character or two** in a file's name, depending on the disk or archive it came from. APFS finds the file
  either way, but texts differ: `files.js` compares paths in one form (NFC).

## What was proven, and how

There was no RPG Maker game on this Mac.

**A project by someone else**: `MikanHako1024/RpgMaker-is-you` from GitHub (MIT, MV 1.6.1, with plugins), laid out like
a deployed Windows game. The Mac app's live test (`app/`) converted it: the test start passed, and the picture shows the
first map with its Chinese message window. It also ran without converting for 10 seconds, and its two saves were moved
to another folder and back. Nobody played it.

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
WebAssembly, `FontFace`, IndexedDB, pictures and videos from Blobs, workers, WebGL, `new Function`. It does **not**
prove that MZ's engine runs.

**Other NW.js games**: a sample of our own: `localStorage`, IndexedDB and files survive a restart and a move of the
saves.

**Only recognised, not started**: `ShrLeeKNsword/strange_sea_before` (MZ 1.0.0, encrypted) and `unacro/rpgmaker-mz-demo`
(MZ 1.8.0), both from GitHub. Of all three projects only `package.json` and the saves would be left out. Their licenses
may not cover RPG Maker's own files.

**Not tested**: a real game played by a person; MZ's engine; MV before 1.6.1 (its save path and speed were only
imitated); full screen; gamepads; a real keyboard; Steam games; an app sent to another Mac; macOS versions before 26.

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
- **A start like in Finder, but with an own home and with the output in a file**:

```sh
: > /tmp/log; open -n -g --env HOME=$H --env CFFIXED_USER_HOME=$H --env MY_STEPS=... --stdout /tmp/log --stderr /tmp/log "<app>"
```

## To call it supported

1. `./game-transfer convert <game> output`: the test start and the picture have to pass.
2. Open the app in Finder. Title music, a map, a battle, a video; save, quit, load. Full screen (F4) and a gamepad.
3. `./game-transfer play <game>` finds the same saves.
4. Add the engine to `PLAYED` in `rpgmaker_mv.py` and to the table in README.md. MV and MZ separately.
