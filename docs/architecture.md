# Architecture

One tool, one contract, one backend per engine.

```
 app/ (SwiftUI)          game-transfer (command line)
        \                   /
   gametransfer.preflight / .convert / .run / .saves     converter/gametransfer/   (common pipeline)
                   |
          detect.identify()  -> which backend
                   |
   engines/godot.py  rpgmaker_mv.py  rpgmaker_rgss.py  rpgmaker_2k.py  unity.py
                                                                          |
                                                      engines/unity/ (imported game-porter, run as a subprocess)
```

The idea behind every route is the **runtime swap**: keep the game's own data as it is and replace the Windows program
by the Mac build of the same engine. Nothing is emulated.

## Rules for all code

- `converter/gametransfer` runs on **Python 3.9 or newer with the standard library only** (no `match`, no `X | Y`
  types at run time, no `zip(strict=)`). The Unity backend needs 3.10 (3.11 for IL2CPP) and runs in its own process.
- The user's game is **only read**, never changed. Nothing that exists is overwritten or deleted, saves least of all.
- Never get around copy protection: encrypted Godot packs are reported, keys are never looked for. Encrypted files
  that an engine opens by itself (RPG Maker's) are left as they are.
- Messages are plain English for someone who isn't a developer. Say what is proven and what isn't.
- Programs that every Mac has may be called by full path: `/usr/bin/codesign`, `/usr/bin/xattr`, `/usr/bin/sips`,
  `/usr/bin/sandbox-exec`, `/bin/cp`, `/usr/bin/open`. `lipo`, `git`, `clang`, `python3` in `/usr/bin` are only stubs
  without Apple's Command Line Tools: don't depend on them at conversion time.

## The backend contract

A backend is a module in `converter/gametransfer/engines/`, listed in `engines/__init__.py`. The types are in
`model.py`. All paths are `pathlib.Path`.

| Function | What it does |
|---|---|
| `ID`, `NAME` | constants, e.g. `"rpgmaker-mv"`, `"RPG Maker MV/MZ"` |
| `inspect(source) -> Game or None` | Recognise the game. Reads only, about a second at most, never raises for foreign or damaged files (returns None, or a Game with `problems`). |
| `needs(game, config) -> [Need]` | The checklist: the runtime (ready, or "will be downloaded", with its size when known) and everything without a Mac version. Must work offline. |
| `prepare(game, ctx) -> runtime` | Get the runtime into the cache (`ctx.runtimes / "<engine>" / "<version>"`), checked and ready to copy. Returns whatever `build` and `run` want. |
| `build(game, runtime, app, ctx)` | Fill `app` (an `AppBuilder`, below). Not signed yet, not at its final place. |
| `saves(game) -> SaveSpec` | The one folder with the Mac app's saves. None when the game doesn't say where it is (Unity only). |
| `boot(game) -> BootSpec` | How the protected test start knows that the game runs. |
| `run(game, runtime, saves_folder, work) -> RunSpec` | Optional: play the Windows game as it is. `work` is an empty temporary folder. The game must not be able to write to the user's files: give it clones, not links (links only when the backend itself keeps every write away from them, as `files.js` does for RPG Maker MV/MZ). `RunSpec.after` is called once the game has ended, also after a cancel, and may return a warning (Godot: [godot.md](godot.md), "Playing without converting"). |
| `PACKAGES`, `install_package(kind, path)` | Optional: the kinds of files that the user can add by hand (`Need.action.kind`), and what is done with one. |

Things that are easy to miss:

- `Game.whole_folder` says whether the game is everything in its folder (RPG Maker) or only some files of it (a single
  Godot .exe in Downloads). The output folder may not be inside a game's own folder.
- `Game.app_name` may stay None: `detect.py` fills it in before the other functions are called.
- `Game.support` is "experimental" until the backend says "supported" itself. That means: a real game was converted,
  started and played (`docs/testing.md`), not only that its tests pass. The app warns of an experimental engine.
- `Need.action` says what to do about something that is missing. `check`, `convert`, `run` and the report show it
  (`preflight.steps`), so its text has to help without the app's buttons, too: what to get, and where to put it.
- `BootSpec.picture` lets an engine write a picture of its first screen, which is then checked for being empty.
- `BootSpec.quiet` is a second `BootSpec`: the same start without a window. It is tried first, and a normal one is only
  made when it finds a problem (`sure`: not even then). `mute_args` and `mute_env` make every check silent; they must
  not be in `args`, or the test mode would be silent, too. With `engine` (a path in the runtimes cache) the engine's own
  `.app` is started with the converted game's files, in place of the app's copy of it. `docs/mac-app.md` has the details.
- Programs that unpack old archives garble file names. An engine whose games name their files in their data calls
  `filenames.look()` in `inspect`, `need()` in `needs`, and `put_right()` for the copy in `build` and `run`:
  [file-names.md](file-names.md).
- A backend that does everything itself (Unity) has `preflight(game)` and `convert(game, output, emit, log, ...)`
  instead of `prepare`, `build` and `boot`. Its `needs()` only has what a conversion must not begin without. The first
  message of each of its stages is said on the command line as well (`convert._delegated`), so a test start with a
  window has to be announced by the first message of a stage.

`ctx` (a `Context` from `pipeline.py`) has: `config` (dict), `runtimes` (Path of the cache), `work` (temporary folder on
the output's volume), `stage(message, fraction)` (progress of the current step, 0 to 1), `log(text)`, `warn(text)`
(goes into the report), and `download(url, dst, sha256=None, message=None)` (with progress, resume and checksum).

`app` (an `AppBuilder` from `macapp.py`) has:

- `contents`, `macos`, `resources`, `frameworks`: Paths inside the bundle (the folders exist).
- `name`: the app's name; `identifier`: its bundle identifier; `title`: the game's title.
- `start_from(template_app)`: clone an existing `.app` (nwjs.app, EasyRPG Player.app) as the base. Its Info.plist
  becomes the base of `info`, and its program is renamed to `executable`.
- `info`: dict of Info.plist entries. Identity, version, category and minimum system are filled in by the pipeline
  unless the backend sets them.
- `executable`: name of the program in `Contents/MacOS`: the app's name, or `Game` when that isn't plain ASCII
  (codesign crashes on some letters). Always use this, never `name`, for the program's path.
- `copy(src, dst)`: APFS clone of a file or a whole folder, without locks and write protection;
  `write(dst, data, mode=None)`: text or bytes.
- `icon(images_or_path)`: offer an icon (`.icns`, `.ico`, `.png` or `.exe`); the first usable one wins, then the
  Windows program's own, then the template's.

After `build` the pipeline writes Info.plist, clears extended attributes, signs ad hoc and moves the app into place.
The app is signed, so **nothing in it may change when the game runs**.

## Saves

Every backend names exactly one folder (`SaveSpec.folder`). Runtimes that can keep saves anywhere use
`saves.default_folder(game)`: `~/Library/Application Support/Game Transfer/Saves/<title>`. Engines with a fixed place
(Godot, Unity) name that.

The user can keep the saves anywhere (another disk, a synced folder): `saves.py` then moves them there and leaves a
**link** at `SaveSpec.folder`. So this works the same for every engine, can be changed at any time without converting
again, and doesn't touch the signed app. Backends must therefore follow a link there and must not replace the folder.
The rules are in [saves.md](saves.md). Whatever copies or replaces files that belong to the user goes through
`folders.py`: complete or not at all, and nothing that was there is lost.

## Languages

The code speaks English. `language.py` translates on the way out with `languages/zh-Hans.json` (`zh-Hans.engines.json` for
what the backends say, `zh-Hans.unity.json` for game-porter). Write a new message as one plain English sentence, add its
translation, and run `tests/run.py language`: it collects the texts from the source and names those without an entry
(`languages/not-shown.txt` lists the texts that people never see). The JSON report stays English, for bug reports.

## The command line

`game-transfer` (zsh) finds a Python that works and starts `cli.py`, which hands over to the same modules that the app
calls. What only makes sense in a terminal is printed by their `main()` or `readable()`, not sent in an event:

- The option for converting without a missing part, and how to add a package. The app has buttons for both.
- Commands to be pasted (`cli.command`). The launcher says in `$GAMETRANSFER_COMMAND` how it was called; without it
  (the app starts the converter itself) it is the launcher's whole path. The standalone app has no launcher, so there
  the text names the app's button (`saves.instead`). One of them is in the report as well, and so in `next_steps`: how
  to use the saves of the Windows game after all. The app leaves out each step that names the save folder, because it
  has a row for the saves.
- What is wrong with a command (`cli.typed`). argparse only speaks English and names what is left over. So what people
  get wrong most is looked for here: a path with spaces but without quotes ("Quest - The Game", too), and no game at
  all. That is why argparse is told that the game is optional, and why every parser has a `usage` of its own. The help
  of the options is English.
- How far it is (`convert.on_screen`): the percentage of the `stage` events, in one line that is written anew each time.
  Only when stderr is a terminal, and not with `--progress-json`.

## Events and exit codes

`convert --progress-json` and `preflight --json` speak the protocol of game-porter (docs/unity.md), so one app window
serves all engines. Exit codes: 0 built, 1 not supported, 2 failed or cancelled.

A cancel (Ctrl-C, SIGTERM, a closed Terminal window) raises `KeyboardInterrupt` once (`cancel.py`). From the moment
everything is in place, or while things are being tidied up, no cancel is accepted any more (`cancel.no_more`): the result
that is reported is the one that is on the disk. `cancel.later` lets one wait until some steps that belong together are
done. Code that starts a program uses `boot.Output`, which can't lose it when a cancel comes at the wrong moment.
